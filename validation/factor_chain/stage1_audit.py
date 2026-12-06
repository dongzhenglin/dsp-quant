# -*- coding: utf-8 -*-
r"""validation/factor_chain/stage1_audit.py — 阶段一：数据体检（**必须在因子审查之前**）

## 为什么顺序不能反（方案 §二原话）
"先看到漂亮的IC再发现数据有问题，人会倾向于相信前者。" ⇒ 本阶段**先跑**，且结论页
必须与后续 IC/回测结论**同页**引用。

## 五个体检项（方案 §二 点名）
| # | 项 | 判据 | 数据源 |
|---|---|---|---|
| 1 | 退市股覆盖率 | 2019+ 终止上市股在 bars.db 的覆盖率；A股年均退市率应显著高于 0.7% | `data/cache/delisted_list.csv` + `bars.db` |
| 2 | 异常跳空 | 单日 \\|pct_chg\\| **> 35%** 为数据错误（方案口径；另报 21% 供对照） | `bars.db::daily_bar` (qfq) |
| 3 | 停牌标记完整性 | `is_trading` 应完整覆盖；缺失交易日 / 缺失个股给出明细 | `trading_status.db::trading_status_daily` |
| 4 | 时间连续性 | 交易日无异常缺口（官方日历 vs 行情库 distinct date） | `sector.db::trading_calendar` + `bars.db` |
| 5 | ST 标记覆盖 | `is_st` 应完整（非空率）；与 `risk_warning` 对拍 | `bars.db::daily_bar` + `trading_status` |

## 输出
`output/factor_chain/reports/stage1_audit_<ts>.{json,md,html}`（HTML 供人工翻阅）

## 复算
    .venv\Scripts\python.exe -X utf8 validation\factor_chain\cli.py audit
"""
from __future__ import annotations

import csv
import html
import json
import sqlite3
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from validation.factor_chain.common import (REPORT_DIR, ensure_dirs, now_ts,  # noqa: E402
                                            save_json, save_markdown)

CACHE = BASE / "data" / "cache"
BARS = CACHE / "bars.db"
TSTAT = CACHE / "trading_status.db"
SECTOR = CACHE / "sector.db"
DELISTED_CSV = CACHE / "delisted_list.csv"

AUDIT_START = "2010-01-01"          # qfq 起点
GAP_DAYS = 35.0                     # 方案口径：单日涨跌幅 > 35% 视为异常跳空（pct_chg 单位=百分数）
REF_DAYS = 21.0                     # 对照口径（现有 data_audit C4 用 21%）
DELIST_SINCE = "2019-01-01"
ANNUAL_DELIST_FLOOR = 0.007         # 年均退市率下限（方案：0.7%）
SCAN_CHUNK = 2_000_000              # 逐 rowid 顺序扫描块大小（见 _scan_bars_cached）


def _ro(p: Path, timeout: int = 60):
    con = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True, timeout=timeout)
    return con


__all__ = ["run_all", "check_delisted", "check_jumps", "check_suspension", "check_calendar",
           "check_st", "_scan_bars_cached"]


# ──────────────────────────────────────────────── 共享：bars.db 一次顺序扫描
def _scan_bars_cached(progress=print, force: bool = False) -> dict:
    """**一次逐 rowid 顺序扫描**算出全部"需要读列值"的指标（跳空 / is_st）。

    ★为什么不用 `WHERE adjust='qfq' AND pct_chg IS NULL` 这类带非索引列的过滤：
      实测 17.35M 行 qfq 上做 `pct_chg IS NULL` 计数耗时 **300s**（索引只覆盖
      adjust/date/code，取 pct_chg 要按 rowid 回表 = 17M 次随机读）；
      改为按 rowid 分块顺序扫（`WHERE rowid>? AND rowid<=?`）**107s 扫完全表 38.9M 行**
      并在内存里一次算完两个指标。结果按 `max(rowid)` 版本键缓存，数据未变不重扫。
    """
    cache_dir = REPORT_DIR / "_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    cf = cache_dir / "bars_scan.json"
    con = _ro(BARS, timeout=60)
    try:
        maxrid = con.execute("SELECT MAX(rowid) FROM daily_bar").fetchone()[0] or 0
    finally:
        con.close()
    if not force and cf.exists():
        try:
            old = json.loads(cf.read_text(encoding="utf-8"))
            if int(old.get("max_rowid", -1)) == int(maxrid):
                progress(f"[stage1] 复用 bars 扫描缓存（max_rowid={maxrid}）")
                return old
        except Exception:                                        # noqa: BLE001
            pass

    t0 = time.time()
    con = _ro(BARS, timeout=120)
    try:
        con.execute("PRAGMA cache_size=-200000")
        n_qfq = n_pctnull = n_over = n_ref = n_st1 = n_stnull = 0
        n_all = 0
        by_year_qfq: dict = {}
        over_sample: list = []
        lo = 0
        while lo < maxrid:
            rows = con.execute(
                "SELECT adjust,pct_chg,is_st,substr(date,1,4) FROM daily_bar "
                "WHERE rowid>? AND rowid<=?", (lo, lo + SCAN_CHUNK)).fetchall()
            if rows:
                n_all += len(rows)
                a = np.array([r[0] for r in rows], dtype=object)
                pc = np.array([np.nan if r[1] is None else float(r[1]) for r in rows],
                              dtype="float64")
                st = np.array([-1 if r[2] is None else int(r[2]) for r in rows], dtype="int64")
                yr = np.array([str(r[3]) for r in rows], dtype=object)
                m = a == "qfq"
                n = int(m.sum())
                if n:
                    n_qfq += n
                    p, s, y = pc[m], st[m], yr[m]
                    valid = ~np.isnan(p)
                    n_pctnull += int((~valid).sum())
                    ap = np.abs(p[valid])
                    n_over += int((ap > GAP_DAYS).sum())
                    n_ref += int((ap > REF_DAYS).sum())
                    n_st1 += int((s == 1).sum())
                    n_stnull += int((s == -1).sum())
                    for yv in np.unique(y):
                        cy = int((y == yv).sum())
                        nst = int((s[y == yv] == 1).sum())
                        d = by_year_qfq.setdefault(str(yv), [0, 0])
                        d[0] += cy
                        d[1] += nst
            lo += SCAN_CHUNK
    finally:
        con.close()
    out = {"max_rowid": int(maxrid), "rows_all": int(n_all), "rows_qfq": int(n_qfq),
           "pct_chg_null": int(n_pctnull), "over_35pct": int(n_over), "over_21pct": int(n_ref),
           "is_st_1": int(n_st1), "is_st_null": int(n_stnull),
           "by_year": {k: v for k, v in sorted(by_year_qfq.items())},
           "scan_sec": round(time.time() - t0, 1),
           "scanned_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    cf.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    progress(f"[stage1] bars 顺序扫描完成：{n_all:,} 行 / qfq {n_qfq:,} 行 / {out['scan_sec']}s")
    return out


# ──────────────────────────────────────────────── ① 退市股覆盖率
def check_delisted() -> dict:
    t0 = time.time()
    out = {"id": "A1", "name": "退市股覆盖率（生存者偏差）", "status": "PASS", "detail": "",
           "metrics": {}, "suggestion": ""}
    if not DELISTED_CSV.exists():
        out.update(status="FAIL", detail=f"退市名单缺失：{DELISTED_CSV}",
                   suggestion="跑 python data\\fetch_delisted_baidu.py --build-list")
        return out
    with open(DELISTED_CSV, encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    recent, by_year, all_dl = set(), {}, 0
    for r in rows:
        code = str(r.get("code") or "").strip()[:6]
        d = str(r.get("终止上市日期") or "").strip()
        if not code.isdigit():
            continue
        all_dl += 1
        if d:
            by_year[d[:4]] = by_year.get(d[:4], 0) + 1
            if d >= DELIST_SINCE:
                recent.add(code)
    con = _ro(BARS)
    try:
        codes = {str(r[0])[:6] for r in con.execute(
            "SELECT DISTINCT code FROM daily_bar WHERE adjust='qfq'")}
    finally:
        con.close()
    missing = sorted(recent - codes)
    cov = (len(recent) - len(missing)) / len(recent) * 100 if recent else 100.0
    # 年均退市率：近 8 年（2018-2025）退市数 / 当期上市股数（≈5900）
    recent_years = [y for y in by_year if "2018" <= y <= "2025"]
    n_dl_recent = sum(by_year[y] for y in recent_years)
    annual_rate = n_dl_recent / max(len(recent_years), 1) / 5900.0
    out["metrics"] = {"delisted_rows": all_dl, "delisted_since_2019": len(recent),
                      "missing_in_bars": len(missing), "coverage_pct": round(cov, 2),
                      "by_year": dict(sorted(by_year.items())),
                      "annual_delist_rate": round(annual_rate, 4),
                      "annual_rate_floor": ANNUAL_DELIST_FLOOR,
                      "missing_sample": missing[:12], "elapsed_sec": round(time.time() - t0, 1)}
    # 判据分两层（★不把"名单不全"误判成"缓存缺失"——两者处置完全不同）：
    #   ① 覆盖率（缓存是否含已退市股）→ ≥95% PASS，否则 WARN
    #   ② 年均退市率（退市**名单本身**是否完整）→ 低于下限只到 WARN，提示核实名单
    #      （实测：delisted_list.csv 367 行中仅 208 行有「终止上市日期」，早期退市多为
    #       「暂停上市」后平移三板 ⇒ 名单口径本身有缺口，不能据此判缓存 FAIL）
    rate_warn = annual_rate < ANNUAL_DELIST_FLOOR
    out["status"] = "PASS"
    if cov < 95.0:
        out["status"] = "WARN"
    if rate_warn:
        out["status"] = "WARN"
    hits = []
    if cov < 95.0:
        hits.append(f"覆盖率 {cov:.1f}% < 95%")
    if rate_warn:
        hits.append(f"年均退市率 {annual_rate*100:.2f}% < {ANNUAL_DELIST_FLOOR*100:.1f}%"
                    f"（or 退市名单不完整）")
    out["detail"] = (f"退市名单 {all_dl} 只（其中 {all_dl-len(recent)} 只无终止上市日期）；"
                     f"2019+ 终止上市 {len(recent)} 只，bars.db 覆盖 {cov:.1f}%（缺 {len(missing)} 只）；"
                     f"年均退市率 {annual_rate*100:.2f}%（下限 {ANNUAL_DELIST_FLOOR*100:.1f}%）"
                     + ("；⚠ " + "；".join(hits) if hits else ""))
    if missing:
        out["suggestion"] = ("补拉退市股：python data\\fetch_delisted_baidu.py --workers 3；"
                             f"示例缺失 {missing[:8]}")
    elif rate_warn:
        out["suggestion"] = ("退市名单口径可能不全（367 行中 "
                             f"{all_dl-len(recent)} 行无终止上市日期）：如需严格幸存者偏差口径，"
                             "重跑 python data\\fetch_delisted_baidu.py --build-list 刷新名单后复算")
    return out


# ──────────────────────────────────────────────── ② 异常跳空
def check_jumps(progress=print) -> dict:
    t0 = time.time()
    out = {"id": "C4", "name": "异常跳空（单日涨跌幅）", "status": "PASS", "detail": "",
           "metrics": {}, "suggestion": ""}
    sc = _scan_bars_cached(progress=progress)
    n_qfq, n_over = int(sc["rows_qfq"]), int(sc["over_35pct"])
    n_ref, n_null = int(sc["over_21pct"]), int(sc["pct_chg_null"])
    ratio = n_over / n_qfq * 100 if n_qfq else 0.0
    con = _ro(BARS)
    try:
        sample = con.execute(
            "SELECT code,date,printf('%.1f',pct_chg) FROM daily_bar WHERE adjust='qfq' "
            "AND pct_chg IS NOT NULL AND ABS(pct_chg) > ? ORDER BY ABS(pct_chg) DESC LIMIT 12",
            (GAP_DAYS,)).fetchall()
    except Exception:                                            # noqa: BLE001
        sample = []
    finally:
        con.close()
    out["metrics"] = {"rows_qfq": n_qfq, "over_35pct": n_over, "ratio_pct": round(ratio, 6),
                      "over_21pct": n_ref, "pct_chg_null": n_null,
                      "pct_chg_unit": "百分数（3.5 = 3.5%）",
                      "sample": [f"{c}@{d}:{p}%" for c, d, p in sample],
                      "scan_sec": sc.get("scan_sec"),
                      "elapsed_sec": round(time.time() - t0, 1)}
    out["status"] = "PASS" if ratio < 0.01 else ("WARN" if ratio < 0.1 else "FAIL")
    out["detail"] = (f"qfq {n_qfq:,} 行中 |pct_chg|>{GAP_DAYS:.0f}% 仅 {n_over} 行"
                     f"（{ratio:.4f}%）；对照 >{REF_DAYS:.0f}% = {n_ref} 行；"
                     f"pct_chg 缺失 {n_null} 行（{n_null/n_qfq*100:.3f}%）")
    if n_over:
        out["suggestion"] = "逐条核对上述样例（多为北交所/老三板上市首日无涨跌幅限制，非数据错误）"
    return out


# ──────────────────────────────────────────────── ③ 停牌标记完整性
def check_suspension() -> dict:
    t0 = time.time()
    out = {"id": "A6", "name": "停牌标记完整性（is_trading）", "status": "PASS", "detail": "",
           "metrics": {}, "suggestion": ""}
    if not TSTAT.exists():
        out.update(status="FAIL", detail="trading_status.db 缺失")
        return out
    con = _ro(TSTAT, timeout=120)
    try:
        n, nd, ns = con.execute("SELECT COUNT(*), COUNT(DISTINCT trade_date), "
                                "COUNT(DISTINCT symbol) FROM trading_status_daily").fetchone()
        dmin, dmax = con.execute("SELECT MIN(trade_date),MAX(trade_date) "
                                 "FROM trading_status_daily").fetchone()
        n_stop = con.execute("SELECT COUNT(*) FROM trading_status_daily "
                             "WHERE is_trading=0").fetchone()[0]
        n_null = con.execute("SELECT COUNT(*) FROM trading_status_daily "
                             "WHERE is_trading IS NULL").fetchone()[0]
        src = con.execute("SELECT source,COUNT(*) FROM trading_status_daily "
                          "GROUP BY 1 ORDER BY 2 DESC LIMIT 6").fetchall()
    finally:
        con.close()
    stop_ratio = n_stop / n * 100 if n else 0.0
    out["metrics"] = {"rows": n, "n_dates": nd, "n_symbols": ns, "start": dmin, "end": dmax,
                      "is_trading_0": n_stop, "is_trading_0_pct": round(stop_ratio, 3),
                      "is_trading_null": n_null, "sources": [list(x) for x in src],
                      "elapsed_sec": round(time.time() - t0, 1)}
    out["status"] = "PASS" if (n_null == 0 and n_stop > 0) else "WARN"
    out["detail"] = (f"{n:,} 行 / {nd:,} 个交易日 / {ns:,} 只（{dmin}~{dmax}）；"
                     f"停牌标记 is_trading=0 共 {n_stop:,} 行（{stop_ratio:.2f}%）、"
                     f"NULL {n_null} 行")
    if n_stop == 0:
        out["status"] = "FAIL"
        out["suggestion"] = "is_trading 全为 1 ⇒ 停牌未标记，停牌日收益会被错误计入"
    return out


# ──────────────────────────────────────────────── ④ 时间连续性
def check_calendar() -> dict:
    t0 = time.time()
    out = {"id": "B3", "name": "时间连续性（交易日无异常缺口）", "status": "PASS", "detail": "",
           "metrics": {}, "suggestion": ""}
    cal = []
    if SECTOR.exists():
        con = _ro(SECTOR)
        try:
            cal = [r[0] for r in con.execute(
                "SELECT date FROM trading_calendar WHERE is_trading_day=1 ORDER BY date")]
        finally:
            con.close()
    con = _ro(BARS)
    try:
        bars_dates = [r[0] for r in con.execute(
            "SELECT DISTINCT date FROM daily_bar WHERE adjust='qfq' ORDER BY date")]
    finally:
        con.close()
    cal_fmt = [f"{d[:4]}-{d[4:6]}-{d[6:8]}" for d in cal if len(str(d)) == 8]
    cal_set, bar_set = set(cal_fmt), set(bars_dates)
    # 行情库有、日历无（一般是日历覆盖不全，不是缺口）
    extra = sorted(bar_set - cal_set)
    # 日历应交易、行情库完全无（真缺口）——只在行情库时间范围内判定
    if bars_dates:
        in_range = [d for d in cal_fmt if bars_dates[0] <= d <= bars_dates[-1]]
        missing = sorted(set(in_range) - bar_set)
    else:
        in_range, missing = [], []
    # 相邻交易日间隔 > 15 自然日（长假之外）视为异常
    big_gaps = []
    for a, b in zip(bars_dates, bars_dates[1:]):
        try:
            d = (pd.Timestamp(b) - pd.Timestamp(a)).days
        except Exception:                                        # noqa: BLE001
            continue
        if d > 15:
            big_gaps.append({"from": a, "to": b, "days": d})
    out["metrics"] = {"calendar_days": len(cal_fmt), "bars_days": len(bars_dates),
                      "bars_start": bars_dates[0] if bars_dates else None,
                      "bars_end": bars_dates[-1] if bars_dates else None,
                      "missing_in_bars": len(missing), "missing_sample": missing[:12],
                      "in_bars_not_calendar": len(extra), "big_gaps": big_gaps[:8],
                      "elapsed_sec": round(time.time() - t0, 1)}
    out["status"] = "PASS" if (len(missing) == 0 and len(big_gaps) <= 1) else "WARN"
    out["detail"] = (f"官方日历 {len(cal_fmt):,} 个交易日；行情库 {len(bars_dates):,} 日"
                     f"（{bars_dates[0] if bars_dates else '-'}~{bars_dates[-1] if bars_dates else '-'}）；"
                     f"应交易但库内无 {len(missing)} 日；相邻间隔 >15 天 {len(big_gaps)} 处")
    return out


# ──────────────────────────────────────────────── ⑤ ST 标记覆盖
def check_st(progress=print) -> dict:
    t0 = time.time()
    out = {"id": "A7", "name": "ST 标记覆盖（is_st）", "status": "PASS", "detail": "",
           "metrics": {}, "suggestion": ""}
    sc = _scan_bars_cached(progress=progress)
    n, nnull, nst = int(sc["rows_qfq"]), int(sc["is_st_null"]), int(sc["is_st_1"])
    by_year = [[y, v[0], v[1]] for y, v in sorted((sc.get("by_year") or {}).items())]
    null_pct = nnull / n * 100 if n else 0.0
    out["metrics"] = {"rows": n, "is_st_null": nnull, "is_st_null_pct": round(null_pct, 4),
                      "is_st_1": nst,
                      "is_st_1_pct": round(nst / n * 100, 3) if n else 0.0,
                      "by_year": by_year, "scan_sec": sc.get("scan_sec"),
                      "elapsed_sec": round(time.time() - t0, 1)}
    out["status"] = "PASS" if null_pct < 1.0 else ("WARN" if null_pct < 10 else "FAIL")
    out["detail"] = (f"qfq {n:,} 行中 is_st 缺失 {nnull:,} 行（{null_pct:.3f}%）；"
                     f"is_st=1 共 {nst:,} 行（{nst/n*100 if n else 0:.2f}%）")
    if null_pct >= 1.0:
        out["suggestion"] = "跑 python data\\fix_st_flags.py 回填 is_st"
    return out


CHECKS = [check_delisted, check_jumps, check_suspension, check_calendar, check_st]


def run_all(quick: bool = False, force_scan: bool = False) -> dict:
    ensure_dirs()
    t0 = time.time()
    items = []
    for fn in CHECKS:
        t = time.time()
        try:
            if fn is check_jumps or fn is check_st:
                r = fn(progress=print)
            else:
                r = fn()
        except Exception as e:                                   # noqa: BLE001
            r = {"id": fn.__name__, "name": fn.__name__, "status": "FAIL",
                 "detail": f"{type(e).__name__}: {e}"[:300], "metrics": {}, "suggestion": ""}
        r["elapsed_sec"] = round(time.time() - t, 1)
        items.append(r)
        print(f"[stage1] {r['id']:<4} {r['status']:<4} {r['name']} :: {r['detail'][:150]}",
              flush=True)
    npass = sum(1 for i in items if i["status"] == "PASS")
    nwarn = sum(1 for i in items if i["status"] == "WARN")
    nfail = sum(1 for i in items if i["status"] == "FAIL")
    health = round((npass * 100.0 + nwarn * 60.0) / max(len(items), 1), 1)
    rep = {"stage": 1, "name": "数据体检", "ts": now_ts(), "generated_at":
           time.strftime("%Y-%m-%d %H:%M:%S"), "elapsed_sec": round(time.time() - t0, 1),
           "health": health, "n_items": len(items), "n_pass": npass, "n_warn": nwarn,
           "n_fail": nfail, "blocked": nfail > 0, "items": items,
           "thresholds": {"jump_35pct": GAP_DAYS, "jump_ref_21pct": REF_DAYS,
                          "delist_since": DELIST_SINCE, "annual_delist_floor": ANNUAL_DELIST_FLOOR},
           "note": ("体检通过才进入因子审查（方案 §二）。JD: 任一 FAIL ⇒ 后续 IC/回测结论均标注"
                    "「数据未过检」。")}
    ts = rep["ts"]
    save_json(rep, REPORT_DIR / f"stage1_audit_{ts}.json")
    save_markdown(render_md(rep), REPORT_DIR / f"stage1_audit_{ts}.md")
    (REPORT_DIR / f"stage1_audit_{ts}.html").write_text(render_html(rep), encoding="utf-8")
    latest = REPORT_DIR / "stage1_audit_latest.json"
    save_json(rep, latest)
    return rep


def render_md(rep: dict) -> str:
    L = [f"# 阶段一 · 数据体检（{rep['generated_at']}）", "",
         f"**健康度 {rep['health']} / 100** · PASS {rep['n_pass']} / WARN {rep['n_warn']} / "
         f"FAIL {rep['n_fail']} · 耗时 {rep['elapsed_sec']}s", "",
         "> 顺序纪律：体检**先于**因子审查（方案 §二）。任一 FAIL ⇒ 后续 IC/回测结论必须标注",
         "> 「数据未过检」，不得只展示好看的 IC。", "",
         "| # | 项 | 状态 | 实测 |", "|---|---|---|---|"]
    for i in rep["items"]:
        L.append(f"| {i['id']} | {i['name']} | **{i['status']}** | {i['detail']} |")
    L += ["", "## 明细", ""]
    for i in rep["items"]:
        L.append(f"### {i['id']} {i['name']} — {i['status']}")
        L.append("")
        if i.get("suggestion"):
            L.append(f"- 处置建议：{i['suggestion']}")
        L.append(f"- 实测：`{i['detail']}`")
        L.append(f"- 指标：```json\n" + _fmt(i.get("metrics")) + "\n```")
        L.append("")
    return "\n".join(L)


def _fmt(o) -> str:
    import json as _j
    return _j.dumps(o, ensure_ascii=False, indent=1, default=str)


def render_html(rep: dict) -> str:
    def color(s):
        return {"PASS": "#4ade80", "WARN": "#fbbf24", "FAIL": "#f87171"}.get(s, "#a1a1aa")
    rows = "".join(
        f"<tr><td>{html.escape(i['id'])}</td><td>{html.escape(i['name'])}</td>"
        f"<td style='color:{color(i['status'])};font-weight:700'>{i['status']}</td>"
        f"<td>{html.escape(i['detail'])}</td></tr>" for i in rep["items"])
    det = "".join(
        f"<h3>{html.escape(i['id'])} {html.escape(i['name'])} "
        f"<span style='color:{color(i['status'])}'>{i['status']}</span></h3>"
        f"<pre>{html.escape(_fmt(i.get('metrics')))}</pre>" for i in rep["items"])
    return f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8">
<title>阶段一 数据体检 {rep['generated_at']}</title><style>
body{{background:#0b0b0d;color:#e4e4e7;font-family:system-ui,Segoe UI,sans-serif;padding:24px;max-width:1180px;margin:auto}}
table{{border-collapse:collapse;width:100%;margin:12px 0}}th,td{{border:1px solid #2a2a30;padding:8px;font-size:13px;text-align:left}}
th{{background:#16161a;color:#a1a1aa}}pre{{background:#0e0e11;border:1px solid #2a2a30;border-radius:6px;padding:10px;overflow:auto;font-size:12px}}
h1,h3{{font-weight:700}} .kpi{{display:flex;gap:14px;margin:10px 0}}.k{{background:#16161a;border:1px solid #2a2a30;border-radius:8px;padding:10px 14px}}
</style></head><body>
<h1>阶段一 · 数据体检</h1>
<div class="kpi"><div class="k">健康度 <b>{rep['health']}</b></div>
<div class="k">PASS <b>{rep['n_pass']}</b></div><div class="k">WARN <b>{rep['n_warn']}</b></div>
<div class="k">FAIL <b>{rep['n_fail']}</b></div><div class="k">耗时 <b>{rep['elapsed_sec']}s</b></div></div>
<p>体检必须先于因子审查（方案 §二）：先看到漂亮的 IC 再发现数据有问题，人会倾向于相信前者。</p>
<table><tr><th>#</th><th>项</th><th>状态</th><th>实测</th></tr>{rows}</table>
<h2>明细</h2>{det}</body></html>"""


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    r = run_all()
    print(f"\n[stage1] 健康度 {r['health']} | PASS {r['n_pass']} WARN {r['n_warn']} FAIL {r['n_fail']}")
