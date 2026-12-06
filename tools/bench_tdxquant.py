# -*- coding: utf-8 -*-
r"""tools/bench_tdxquant.py — TdxQuant（通达信官方量化接口）测速 / 齐全度对比

目的（业主 2026-12-01：「作为备用源，如果下载速度及数据齐全，可以升为主要的数据下载源」）
  用**同一台机器、同一时点**把 TQ 与仓内现有源摆在一起量：谁快、谁全、谁准。
  结论写进 `docs/tdxquant接入_20261201.md`，本工具负责**可复跑**地产生证据。

测什么
  TQ 侧：探活 / 股票列表 / 全市场最新日 K 线（8 字段）/ 基础信息 / 更多信息 / 快照 /
         板块 587 个 + 全量成份股 / 除权因子
  基线侧：腾讯 qt.gtimg.cn（`data/incremental_daily_astock.fetch_all`，workers=2 chunk=200）
  齐全度：TQ 最新日覆盖的代码 vs `bars.db::daily_bar` 最新日（adjust='none'）的代码
  准确性：抽样 40 只（沪/深/创业/科创/北交所）逐字段比对 close/volume/amount

用法
  python tools/bench_tdxquant.py --json                      # 全量（约 2~3 分钟）
  python tools/bench_tdxquant.py --skip-tencent              # 不跑腾讯基线
  python tools/bench_tdxquant.py --sample 200                # 只用 200 只做小样本冒烟
输出
  output/tdxquant_bench_<YYYYmmdd_HHMMSS>.json + 控制台 Markdown 表 + 归档 md
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

OUTDIR = BASE / "output"


def _timed(fn, *a, **kw):
    t0 = time.perf_counter()
    try:
        v = fn(*a, **kw)
        return v, round(time.perf_counter() - t0, 3), None
    except Exception as e:                              # noqa: BLE001
        return None, round(time.perf_counter() - t0, 3), f"{type(e).__name__}: {str(e)[:200]}"


def _stock_codes_from_db(db: Path):
    """bars.db 最新日（adjust='none'）的个股代码集合。"""
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            mx = con.execute("SELECT MAX(date) FROM daily_bar WHERE adjust='none'").fetchone()[0]
            codes = {r[0] for r in con.execute(
                "SELECT DISTINCT code FROM daily_bar WHERE date=? AND adjust='none'", (mx,))}
        finally:
            con.close()
        return mx, codes
    except Exception:
        return None, set()


def main() -> int:
    ap = argparse.ArgumentParser(description="TdxQuant 测速/齐全度对比")
    ap.add_argument("--sample", type=int, default=0, help="只测前 N 只（冒烟）")
    ap.add_argument("--skip-tencent", action="store_true", help="不跑腾讯基线")
    ap.add_argument("--json", action="store_true", help="把结果写 JSON + Markdown")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    from data import tdxquant_source as tq

    R = {"at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "sample": args.sample,
         "tq": {}, "tencent": {}, "coverage": {}, "accuracy": {}}

    def say(msg):
        if not args.quiet:
            print(msg, flush=True)

    # ---- 探活
    ok, sec, err = _timed(tq.available, True)
    R["tq"]["available"] = {"ok": bool(ok), "sec": sec, "err": err,
                            "why": tq.state().get("why", ""),
                            "version": tq.state().get("version", {})}
    say(f"TQ 探活: {'[OK]' if ok else '[NO]'} {sec}s {tq.state().get('why', '')}")
    if not ok:
        say("TQ 不可用 → 只跑基线（如有）")
        codes = []
    else:
        codes, sec, err = _timed(tq.stock_list)
        codes = codes or []
        R["tq"]["stock_list"] = {"n": len(codes), "sec": sec, "err": err}
        say(f"TQ 股票列表: {len(codes)} 只 {sec}s")
    if args.sample:
        codes = codes[:args.sample]

    if ok and codes:
        # ---- 全市场最新日 K 线（8 字段）
        rows_n = 0
        for i in range(2):
            df, sec, err = _timed(tq.daily_bars, codes, 1)
            n = 0 if df is None else len(df)
            rows_n = n
            R["tq"][f"daily_bars_all_{i + 1}"] = {"rows": n, "sec": sec, "err": err}
            say(f"TQ 日线全市场(第{i + 1}次): {n} 行 {sec}s {'ERR ' + err if err else ''}")

        # ---- 基础信息 / 更多信息 / 快照
        mi, sec, err = _timed(tq.more_infos, codes)
        R["tq"]["more_infos"] = {"rows": 0 if mi is None else len(mi),
                                 "cols": 0 if mi is None else mi.shape[1], "sec": sec, "err": err}
        say(f"TQ 更多信息: {0 if mi is None else mi.shape} {sec}s")
        si, sec, err = _timed(tq.stock_infos, codes)
        R["tq"]["stock_infos"] = {"rows": 0 if si is None else len(si),
                                  "cols": 0 if si is None else si.shape[1], "sec": sec, "err": err}
        say(f"TQ 基础信息: {0 if si is None else si.shape} {sec}s")
        sn, sec, err = _timed(tq.snapshots, codes)
        R["tq"]["snapshots"] = {"rows": 0 if sn is None else len(sn),
                                "cols": 0 if sn is None else sn.shape[1], "sec": sec, "err": err}
        say(f"TQ 快照: {0 if sn is None else sn.shape} {sec}s")

        # ---- 板块 + 全量成份股
        secs, sec, err = _timed(tq.sectors)
        secs = secs or []
        members, t0 = {}, time.perf_counter()
        for s in secs:
            m = tq.sector_stocks(s)
            if m:
                members[s] = m
        R["tq"]["sectors"] = {"n_sectors": len(secs), "n_with_members": len(members),
                              "member_rows": sum(len(v) for v in members.values()),
                              "sec": round(time.perf_counter() - t0, 3), "err": err}
        say(f"TQ 板块: {len(secs)} 个 / 有成份 {len(members)} / 成份行 "
            f"{sum(len(v) for v in members.values())} · {R['tq']['sectors']['sec']}s")

        # ---- 除权因子（抽样 50）
        div_ok, t0 = 0, time.perf_counter()
        for c in codes[:50]:
            if tq.divid_factors(c) is not None:
                div_ok += 1
        R["tq"]["divid_factors_50"] = {"ok": div_ok, "sec": round(time.perf_counter() - t0, 3)}
        say(f"TQ 除权因子(50 只): 有事件 {div_ok} · {R['tq']['divid_factors_50']['sec']}s")

        # ---- 齐全度 vs bars.db（小样本模式下不判"齐全度"，避免把样本外代码算成缺口）
        db = BASE / "data" / "cache" / "bars.db"
        mx, db_codes = _stock_codes_from_db(db)
        tq_codes = set()
        if not args.sample:
            df = tq.daily_bars(codes, 1)
            tq_codes = set(df["code"]) if df is not None else set()
            R["coverage"] = {"db_date": mx, "db_codes": len(db_codes),
                             "tq_codes": len(tq_codes),
                             "only_db": len(db_codes - tq_codes),
                             "only_tq": len(tq_codes - db_codes)}
            say(f"齐全度: bars.db {mx} {len(db_codes)} 只 / TQ {len(tq_codes)} 只 / "
                f"仅库内 {len(db_codes - tq_codes)} / 仅 TQ {len(tq_codes - db_codes)}")
        else:
            say("齐全度: 小样本模式跳过（--sample 下只测速度/单票准确性）")

        # ---- 准确性抽样 40 只（跨市场）
        picks = []
        for pref in ("600", "000", "300", "688", "920", "83"):
            picks += [c for c in codes if c.startswith(pref)][:7]
        picks = sorted(set(picks))[:40]
        if picks and mx:
            tqdf = tq.daily_bars(picks, 1)
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            dbmap = {}
            for c in picks:
                r = con.execute("SELECT open,high,low,close,volume,amount FROM daily_bar "
                                "WHERE code=? AND date=? AND adjust='none'", (c, mx)).fetchone()
                if r:
                    dbmap[c] = r
            con.close()
            bad, checked = [], 0
            if tqdf is not None:
                m = tqdf[tqdf.date == mx].set_index("code")
                for c in picks:
                    if c not in dbmap or c not in m.index:
                        continue
                    checked += 1
                    dbc, dbv, dba = dbmap[c][3], dbmap[c][4], dbmap[c][5]
                    r = m.loc[c]
                    if (abs(float(r["close"]) - float(dbc)) > 0.011
                            or (dbv and abs(float(r["volume"]) / float(dbv) - 1) > 0.005)
                            or (dba and abs(float(r["amount"]) / float(dba) - 1) > 0.005)):
                        bad.append(c)
            R["accuracy"] = {"date": mx, "checked": checked, "bad": len(bad), "bad_codes": bad}
            say(f"准确性: 抽样 {checked} 只 · 与库内不一致 {len(bad)}")

    # ---- 腾讯基线
    if not args.skip_tencent:
        try:
            from data.incremental_daily_astock import build_rows, fetch_all
            uni = codes or []
            if not uni:
                con = sqlite3.connect(f"file:{BASE / 'data' / 'cache' / 'stock_basic.db'}?mode=ro",
                                      uri=True)
                uni = [r[0] for r in con.execute("SELECT code FROM stock_basic")]
                con.close()
            if args.sample:
                uni = uni[:args.sample]
            res, sec, err = _timed(fetch_all, uni, 2, 200)
            quotes = res[0] if isinstance(res, tuple) and res else (res or {})
            failed = res[1] if isinstance(res, tuple) and len(res) > 1 else []
            n = len(quotes or {})
            R["tencent"] = {"codes": len(uni), "hit": n, "failed_chunks": len(failed or []),
                            "sec": sec, "err": err}
            say(f"腾讯基线: 请求 {len(uni)} 只 / 命中 {n} 只 / {sec}s")
        except Exception as e:                          # noqa: BLE001
            R["tencent"] = {"err": f"{type(e).__name__}: {str(e)[:200]}"}
            say(f"腾讯基线失败: {R['tencent']['err']}")

    # ---- 输出
    if args.json or True:
        OUTDIR.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        jp = OUTDIR / f"tdxquant_bench_{ts}.json"
        jp.write_text(json.dumps(R, ensure_ascii=False, indent=2), encoding="utf-8")
        say(f"\n结果 → {jp}")

    # Markdown 摘要
    lines = [f"# TdxQuant 测速 / 齐全度（{R['at']}）", "",
             "| 项目 | 结果 | 耗时 |", "|---|---|---|"]
    for k, v in R["tq"].items():
        if isinstance(v, dict):
            desc = ", ".join(f"{kk}={vv}" for kk, vv in v.items()
                             if kk not in ("sec", "err") and vv not in (None, "", [], {}))
            lines.append(f"| TQ {k} | {desc} | {v.get('sec', '')}s |")
    if R.get("tencent"):
        t = R["tencent"]
        lines.append(f"| 腾讯基线 | 请求 {t.get('codes')} / 命中 {t.get('hit')} | {t.get('sec')}s |")
    if R.get("coverage"):
        c = R["coverage"]
        lines.append(f"| 齐全度 | 库内 {c.get('db_codes')} / TQ {c.get('tq_codes')} / "
                     f"仅库内 {c.get('only_db')} / 仅 TQ {c.get('only_tq')} | |")
    if R.get("accuracy"):
        a = R["accuracy"]
        lines.append(f"| 准确性 | 抽样 {a.get('checked')} / 不一致 {a.get('bad')} | |")
    md = "\n".join(lines)
    if args.json:
        mp = OUTDIR / f"tdxquant_bench_{ts}.md"
        mp.write_text(md + "\n", encoding="utf-8")
        say(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
