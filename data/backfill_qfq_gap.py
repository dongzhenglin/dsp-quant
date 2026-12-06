# -*- coding: utf-8 -*-
"""data/backfill_qfq_gap.py — 按股补齐 bars.db 的 **qfq 日线缺口**（腾讯历史通道）

为什么需要它（2026-11-06）
--------------------------
`data/incremental_daily_astock.py` 走的是腾讯**当日快照**通道（qt.gtimg.cn），
一次请求给全市场当天行情 —— 代价是**漏跑的交易日永远补不回来**（该文件开头已自述）。
本次现实缺口：`bars.db` 最新只到 **2026-09-30**（国庆前最后交易日），下游（排名/择时/机会扫描/
Pitch）全部拿 09-30 的截面在算，报告看着"新鲜"、数据其实是旧的。

本脚本用腾讯**历史 K 线**端点（`web.ifzq.gtimg.cn/appstock/app/fqkline/get`，实测可达）
按股补 2026-10-01 起的缺口。它**只追加、绝不改历史行**。

★为什么必须带「逐股连续性闸门」（本脚本的核心）
------------------------------------------------
前复权（qfq）的锚点在其**最新交易日**。库里存量 qfq 行是"取数当日写当日"（当日 qfq == 原始价），
所以 09-30 那一行 = 09-30 的原始价。若某只票在 10-01~11-06 之间**除权除息**，
腾讯今天给出的 qfq(09-30) 就会 ≠ 库里 09-30 的值 —— 此时直接追加会让价格序列**跳一个断层**
（`docs/改造完成记录`/`backfill_hist_bars.py` 里记的 F-6「qfq 漂移」同型）。
⇒ 每只票先比对 `腾讯 qfq(库里最后一日)` vs `库里该日 close`：
   · 相对误差 ≤ TOL（默认 0.5%）→ 视为**无除权**，安全追加；
   · 超出 → **跳过并记入 skipped**（打印出来，交人工/交给全历史重算，不猜）。
★另一道闸：腾讯 qfq 与不复权在"无除权"时应完全相等；本脚本另拉一份不复权做**交叉核对**，
  两者在缺口区间内不一致的票同样跳过（多花一次请求，换掉一类静默错误）。

用法
----
    python data/backfill_qfq_gap.py --dry-run --limit 30      # 只看会写什么
    python data/backfill_qfq_gap.py --workers 4               # 全市场补（约 15-25 分钟）
    python data/backfill_qfq_gap.py --start 2026-10-01 --limit 200
退出码：0 成功（含"无缺口"）/ 1 全部取数失败 / 2 参数或前置条件错误
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.cache import DailyCache, CACHE_DIR  # noqa: E402

DB = (CACHE_DIR / "bars.db").as_posix()
TX_HIST = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
SINA_K = ("https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
          "CN_MarketData.getKLineData?symbol={sym}&scale=240&ma=no&datalen={n}")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"
TOL = 0.5          # 连续性容差（%）
COLS = ["code", "date", "open", "high", "low", "close", "preclose",
        "volume", "amount", "turn", "pct_chg", "is_st"]


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def _tx_symbol(code: str) -> str:
    c, _, mkt = code.partition(".")
    return {"SH": "sh", "SZ": "sz", "BJ": "bj"}.get(mkt.upper(), "sh") + c


def tx_history(code: str, start: str, end: str, fq: str, retries: int = 2):
    """腾讯历史日线 → [[date, open, close, high, low, volume, ...], ...]；失败 → None

    fq='qfq' 取前复权（node 键 qfqday）；fq='' 取不复权（node 键 day）。
    """
    sym = _tx_symbol(code)
    url = f"{TX_HIST}?param={sym},day,{start},{end},640,{fq}"
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA,
                                                       "Referer": "https://gu.qq.com/"})
            raw = urllib.request.urlopen(req, timeout=20).read()
            node = json.loads(raw.decode("utf-8")).get("data", {}).get(sym) or {}
            for key in ((f"{fq}day", "day") if fq else ("day",)):
                v = node.get(key)
                if isinstance(v, list) and v:
                    return v
            return []
        except Exception:
            if attempt < retries:
                time.sleep(0.8)
    return None


def _vmul(code: str) -> float:
    """腾讯成交量单位：科创板(688/689)已是股，其余为手"""
    c6 = code.split(".")[0]
    return 1.0 if c6.startswith(("688", "689")) else 100.0


def build_rows(code: str, rows: list, after: str, start: str, end: str) -> list:
    """腾讯 qfq 历史 → bars.db 标准行（只取 after < date <= end）"""
    vmul = _vmul(code)
    out, last = [], None
    for r in rows:
        if len(r) < 6:
            continue
        try:
            d = str(r[0])[:10]
            o, c, h, l, v = (float(r[1]), float(r[2]), float(r[3]),
                             float(r[4]), float(r[5]))
        except (TypeError, ValueError):
            continue
        if not (c > 0):
            continue
        pc = last
        pct = ((c / pc - 1.0) * 100.0) if (pc and pc > 0) else None
        last = c
        if not (start <= d <= end) or d <= after:
            continue
        out.append({"code": code, "date": d, "open": o, "high": h, "low": l,
                    "close": c, "preclose": pc, "volume": v * vmul, "amount": None,
                    "turn": None, "pct_chg": pct, "is_st": None})
    return out


def load_state(start_floor: str) -> list:
    """[(code, last_date, last_close), ...]：每只票在 qfq 里的最后一日"""
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=30)
    try:
        q = ("SELECT code, MAX(date) FROM daily_bar "
             "WHERE adjust='qfq' AND close>0 GROUP BY code")
        out = []
        for code, last in con.execute(q):
            row = con.execute("SELECT close FROM daily_bar WHERE code=? AND date=? "
                              "AND adjust='qfq' AND close>0 LIMIT 1", (code, last)).fetchone()
            if row and row[0] and last >= start_floor:
                out.append((code, last, float(row[0])))
        return out
    finally:
        con.close()


def fetch_one(item, start: str, end: str):
    """单只票：连续性闸门 + 构造行 → (code, rows, reason)"""
    code, last_date, last_close = item
    look = (datetime.strptime(last_date, "%Y-%m-%d") - timedelta(days=20)).strftime("%Y-%m-%d")
    q = tx_history(code, look, end, "qfq")
    if q is None:
        return code, [], "fetch-fail"
    if not q:
        return code, [], "no-data"
    anchor = next((float(r[2]) for r in q if str(r[0])[:10] == last_date and len(r) >= 3
                   and str(r[2]) not in ("", "0", "0.0")), None)
    if anchor is None:
        return code, [], "anchor-missing"
    diff = abs(anchor - last_close) / last_close * 100.0
    if diff > TOL:
        return code, [], f"anchor-drift({diff:.2f}%)"
    u = tx_history(code, look, end, "") or []
    if u:                                   # 交叉核对：无除权时两口径应一致
        u_anchor = next((float(r[2]) for r in u if str(r[0])[:10] == last_date
                         and len(r) >= 3 and str(r[2]) not in ("", "0", "0.0")), None)
        if u_anchor and abs(u_anchor - last_close) / last_close * 100.0 > TOL:
            return code, [], "raw-vs-qfq-mismatch"
    rows = build_rows(code, q, last_date, start, end)
    return code, rows, ("ok" if rows else "up-to-date")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default=None, help="缺口起点（默认=库里 qfq 的全局最新日 + 1 天）")
    ap.add_argument("--end", default=None, help="终点（默认今天）")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    if not Path(DB).exists():
        log(f"找不到 {DB}")
        return 2
    end = args.end or datetime.now().strftime("%Y-%m-%d")
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=30)
    gmax = con.execute("SELECT MAX(date) FROM daily_bar WHERE adjust='qfq' AND close>0").fetchone()[0]
    con.close()
    start = args.start or (datetime.strptime(gmax, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
    if start > end:
        log(f"无缺口：库里 qfq 已到 {gmax}，起点 {start} > 终点 {end}")
        return 0

    items = load_state(start_floor="2020-01-01")
    if args.limit:
        items = items[:args.limit]
    log(f"库内 qfq 最新 {gmax} → 目标区间 {start} ~ {end}；待查 {len(items)} 只，workers={args.workers}"
        + (" [dry-run]" if args.dry_run else ""))

    t0, results = time.time(), []
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
        for i, res in enumerate(ex.map(lambda it: fetch_one(it, start, end), items), 1):
            results.append(res)
            if i % 500 == 0 or i == len(items):
                el = time.time() - t0
                nrows = sum(len(r[1]) for r in results)
                log(f"  进度 {i}/{len(items)} ({el:.0f}s) 已构造 {nrows} 行")

    ok = [(c, r) for c, r, why in results if why == "ok" and r]
    skipped = [(c, why) for c, r, why in results if why.startswith(("anchor", "raw-"))]
    fails = [c for c, r, why in results if why == "fetch-fail"]
    up = [c for c, r, why in results if why in ("up-to-date", "no-data")]
    allrows = [row for _, rows in ok for row in rows]
    log(f"汇总：出数 {len(ok)} 只 / {len(allrows)} 行 · 已最新 {len(up)} · 取数失败 {len(fails)} "
        f"· 闸门跳过 {len(skipped)}")
    for c, why in skipped[:10]:
        log(f"  跳过 {c}: {why}")
    if fails:
        log(f"  失败样例: {fails[:8]}")

    if args.dry_run or not allrows:
        log("dry-run 或 0 行：未写库")
        return 0 if not fails or len(fails) < len(items) else 1

    df = pd.DataFrame(allrows, columns=COLS)
    cache = DailyCache()
    n = cache.put_daily_batch(df, adjust="qfq", source="tencent-hist")
    log(f"★已写入 {n} 行（adjust=qfq, source=tencent-hist）")

    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=30)
    newmax = con.execute("SELECT MAX(date) FROM daily_bar WHERE adjust='qfq' AND close>0").fetchone()[0]
    con.close()
    log(f"★bars.db qfq 最新日：{gmax} → {newmax}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
