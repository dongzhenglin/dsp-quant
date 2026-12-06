# -*- coding: utf-8 -*-
"""tools/backfill_bars_range.py — 按日期区间补齐 bars.db 的 **中间缺口**（腾讯历史 K 线）。

背景（2026-11-21）
-----------------
覆盖热力图上 `日线行情（qfq）` 出现 **2026-11-09 ~ 11-13 整周 5 个红格**（当天 0 行），
而 11-06 与 11-16 都有行 —— 这是"中间缺口"，`data/backfill_qfq_gap.py` 的
「按每票最后一日之后追加」逻辑补不到（每票最后一日已经是 11-20）。

做法
----
1. 在给定区间内**自动找缺口日**：按日统计行数，低于区间最大值的 30% 即视为缺口日；
2. 逐票取腾讯历史 K 线（`--adjust qfq` 用 qfqday，`none` 用 day），只补该票缺失的缺口日；
3. **连续性闸门**：拿缺口前最近一日 / 缺口后最近一日的腾讯收盘与库内收盘比对，相对误差 > 0.5% 的票跳过
   （说明期间有除权导致 qfq 重算，不能直接拼，避免 F-6 型断层）；
4. 只追加、不修改已有行；写入 `source='tencent_gapfill'`。

用法
----
    python tools/backfill_bars_range.py --adjust qfq --start 2026-11-06 --end 2026-11-15 --dry-run
    python tools/backfill_bars_range.py --adjust qfq --start 2026-11-06 --end 2026-11-15 --workers 8
    python tools/backfill_bars_range.py --adjust none --start 2026-10-01 --end 2026-10-12 --workers 4
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
DB = (BASE / "data" / "cache" / "bars.db").as_posix()
TX_HIST = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"
TOL = 0.5  # 连续性容差（%）


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def tx_symbol(code: str) -> str:
    """兼容两种代码格式：600519.SH → sh600519；SH.000001 → sh000001。"""
    code = str(code).strip()
    if "." not in code:
        return "sh" + code
    a, b = code.split(".", 1)
    if a.upper() in ("SH", "SZ", "BJ") and b:
        return a.lower() + b
    return {"SH": "sh", "SZ": "sz", "BJ": "bj"}.get(b.upper(), "sh") + a


def tx_rows(code: str, start: str, end: str, fq: str, retries: int = 2):
    sym = tx_symbol(code)
    url = f"{TX_HIST}?param={sym},day,{start},{end},640,{fq}"
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "https://gu.qq.com/"})
            raw = urllib.request.urlopen(req, timeout=20).read()
            node = json.loads(raw.decode("utf-8")).get("data", {}).get(sym) or {}
            for key in ((f"{fq}day", "day") if fq else ("day",)):
                v = node.get(key)
                if isinstance(v, list) and v:
                    return v
            return []
        except Exception:                                          # noqa: BLE001
            if attempt < retries:
                time.sleep(0.6)
    return None


def sina_rows(code: str, n: int = 260):
    """新浪日 K（原始价，成交量单位=股）→ 按腾讯顺序 [date, open, close, high, low, volume]。

    腾讯历史通道没有北交所 920xxx（实测 343 只全空），这里作兜底。
    """
    code = str(code).strip()
    if "." not in code:
        sym = "sh" + code
    else:
        a, b = code.split(".", 1)
        if a.upper() in ("SH", "SZ", "BJ") and b:
            sym = a.lower() + b
        else:
            sym = {"SH": "sh", "SZ": "sz", "BJ": "bj"}.get(b.upper(), "sh") + a
    url = ("https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
           f"CN_MarketData.getKLineData?symbol={sym}&scale=240&ma=no&datalen={n}")
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA,
                                                       "Referer": "https://finance.sina.com.cn/"})
            raw = urllib.request.urlopen(req, timeout=20).read().decode("utf-8", "replace")
            arr = json.loads(raw)
            out = []
            for x in arr or []:
                out.append([x.get("day"), x.get("open"), x.get("close"),
                            x.get("high"), x.get("low"), x.get("volume")])
            return out
        except Exception:                                          # noqa: BLE001
            if attempt < 2:
                time.sleep(0.6)
    return []


def vmul(code: str) -> float:
    c6 = str(code).split(".")[0]
    return 1.0 if c6.startswith(("688", "689")) else 100.0


def trading_days(start: str, end: str) -> list:
    """用交易日历取区间内交易日（缺失时退回腾讯指数 K 线，再退回库内日期并集）。"""
    try:
        sys.path.insert(0, str(BASE))
        from data import trade_calendar as tc

        return list(tc.trading_days_between(start, end))
    except Exception:                                              # noqa: BLE001
        pass
    try:
        rows = tx_rows("SH.000001", start, end, "")
        if rows:
            return sorted(str(r[0])[:10] for r in rows if len(r) >= 6)
    except Exception:                                              # noqa: BLE001
        pass
    return []


def find_gap_dates(con, adjust: str, start: str, end: str, ratio: float = 0.3):
    rows = con.execute(
        "select date, count(*) from daily_bar where adjust=? and date between ? and ? group by date",
        (adjust, start, end),
    ).fetchall()
    cov = dict(rows)
    # ★2026-11-21：不能只用"库里出现过的日期"找缺口 —— 整天 0 行的日期根本不出现（11-09~11-13 正是如此）。
    #   用交易日历（或腾讯指数 K 线）给出应有的交易日，再按覆盖率挑缺口。
    days = trading_days(start, end) or sorted(cov)
    top = max(cov.values()) if cov else 0
    gaps = [d for d in days if cov.get(d, 0) < max(1, int(top * ratio))]
    return gaps, cov


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="按日期区间补齐 bars.db 中间缺口（腾讯历史 K 线）")
    ap.add_argument("--adjust", default="qfq", choices=["qfq", "none"])
    ap.add_argument("--start", required=True)
    ap.add_argument("--end", required=True)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--gap-ratio", type=float, default=0.3,
                    help="某交易日覆盖率低于区间峰值的这个比例才算缺口日（默认 0.3；补残余缺口可用 0.999）")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-rescale", dest="rescale", action="store_false",
                    help="关闭锚点缩放（默认开启：两侧锚点因子一致时按因子换算 qfq，覆盖除权重算）")
    ap.set_defaults(rescale=True)
    ap.add_argument("--codes", default=None, help="只补这些代码（逗号分隔）")
    a = ap.parse_args(argv)

    con = sqlite3.connect(f"file:{DB}", uri=True, timeout=180)
    con.execute("PRAGMA busy_timeout=180000")
    con.execute("PRAGMA journal_mode=WAL")

    gaps, cov = find_gap_dates(con, a.adjust, a.start, a.end, ratio=a.gap_ratio)
    log(f"区间 {a.start}~{a.end} adjust={a.adjust}：日覆盖 {cov} ⇒ 缺口日 {gaps}")
    if not gaps:
        log("没有缺口日，无需补。")
        con.close()
        return 0

    gset = set(gaps)
    if a.codes:
        codes = [c.strip() for c in a.codes.split(",") if c.strip()]
    else:
        codes = [r[0] for r in con.execute(
            "select distinct code from daily_bar where adjust=? and date between ? and ?",
            (a.adjust, a.start, a.end),
        )]
    if a.limit:
        codes = codes[: a.limit]
    log(f"候选代码 {len(codes)} 只")

    # 每票：已有日期集合 + 缺口前后锚点收盘
    state = {}
    for code in codes:
        have = {r[0] for r in con.execute(
            "select date from daily_bar where code=? and adjust=? and date between ? and ?",
            (code, a.adjust, a.start, a.end),
        )}
        miss = sorted(gset - have)
        if not miss:
            continue
        before = con.execute(
            "select date, close from daily_bar where code=? and adjust=? and date<? order by date desc limit 1",
            (code, a.adjust, a.start),
        ).fetchone()
        after = con.execute(
            "select date, close from daily_bar where code=? and adjust=? and date>? order by date asc limit 1",
            (code, a.adjust, a.end),
        ).fetchone()
        state[code] = {"miss": miss, "before": before, "after": after}
    log(f"确实缺行的代码 {len(state)} 只；开始抓取腾讯历史…")

    fetch_span = (a.start, a.end)
    fq = a.adjust if a.adjust == "qfq" else ""

    def work(code: str):
        st = state[code]
        # 多取 40 天做锚点校验
        from datetime import timedelta
        s0 = (datetime.strptime(a.start, "%Y-%m-%d") - timedelta(days=45)).strftime("%Y-%m-%d")
        e0 = (datetime.strptime(a.end, "%Y-%m-%d") + timedelta(days=45)).strftime("%Y-%m-%d")
        rows = tx_rows(code, s0, e0, fq)
        src_tag = "tencent_gapfill"
        if not rows:
            # ★2026-11-21：北交所 920xxx / 部分新股腾讯历史通道没有数据（实测 343 只 BJ 全空），
            #   改用新浪日 K（CN_MarketData.getKLineData，返回原始价、成交量单位=股）。
            rows = sina_rows(code)
            src_tag = "sina_gapfill"
        if not rows:
            return code, "no-data", 0
        seq = []
        for r in rows:
            if len(r) < 6:
                continue
            try:
                d = str(r[0])[:10]
                o, c, h, l, v = (float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5]))
            except (TypeError, ValueError):
                continue
            if c <= 0:
                continue
            seq.append((d, o, h, l, c, v))
        if not seq:
            return code, "no-rows", 0
        by_date = {x[0]: x for x in seq}
        # 连续性闸门：锚点收盘比对；若两侧锚点的"缩放因子"一致，则按该因子整体换算（qfq 除权重算的正常情形），
        # 只有因子本身互相矛盾（缺口内发生除权）才跳过，避免拼出断层。
        facs = []
        for anchor in (st["before"], st["after"]):
            if not anchor:
                continue
            ad, aclose = str(anchor[0]), float(anchor[1])
            tx = by_date.get(ad)
            if tx and tx[4] > 0 and aclose > 0:
                facs.append(aclose / tx[4])
        if not facs:
            return code, "anchor-mismatch", 0
        if max(facs) / min(facs) - 1.0 > TOL / 100.0:
            return code, "anchor-mismatch", 0
        fac = sum(facs) / len(facs)
        if abs(fac - 1.0) * 100.0 > TOL and not a.rescale:
            return code, "anchor-mismatch", 0
        # 腾讯 volume 单位=手（除 688/689 已是股）；新浪单位=股 ⇒ 乘 1
        vmult = 1.0 if src_tag.startswith("sina") else vmul(code)
        # 组装缺口行（preclose 用腾讯序列里的前一日）
        prev_close = None
        out = []
        for i, x in enumerate(seq):
            d, o, h, l, c, v = x
            if d in gset and d in st["miss"]:
                pc = seq[i - 1][4] if i > 0 else None
                pct = ((c / pc - 1.0) * 100.0) if (pc and pc > 0) else None
                out.append((code, d, o * fac, h * fac, l * fac, c * fac,
                            (pc * fac if pc else None), v * vmult, None, None, pct, None,
                            a.adjust, src_tag))
            prev_close = c
        return code, "ok", out

    stats = {"ok": 0, "no-data": 0, "no-rows": 0, "anchor-mismatch": 0, "error": 0}
    inserted = 0
    done = 0
    t0 = time.time()
    if a.dry_run:
        sample = dict(list(state.items())[:5])
        log(f"[dry] 将补 {len(state)} 只，样例：{ {k: v['miss'] for k, v in sample.items()} }")
        con.close()
        return 0

    with ThreadPoolExecutor(max_workers=max(1, a.workers)) as ex:
        for code, status, rows in ex.map(work, list(state)):
            done += 1
            stats[status] = stats.get(status, 0) + 1
            if status == "ok" and rows:
                con.executemany(
                    "insert into daily_bar (code,date,open,high,low,close,preclose,volume,amount,turn,pct_chg,is_st,adjust,source) "
                    "values (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
                inserted += len(rows)
            if done % 200 == 0:
                con.commit()
                log(f"进度 {done}/{len(state)} · 已写入 {inserted} 行 · {time.time()-t0:.0f}s · {stats}")
    con.commit()
    log(f"完成：写入 {inserted} 行；统计 {stats}；用时 {time.time()-t0:.0f}s")
    # 复核缺口日覆盖
    for d in gaps:
        n = con.execute("select count(*) from daily_bar where adjust=? and date=?", (a.adjust, d)).fetchone()[0]
        log(f"  复核 {d} adjust={a.adjust}: {n} 行")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
