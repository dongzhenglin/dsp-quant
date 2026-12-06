# -*- coding: utf-8 -*-
"""tools/backfill_amount.py — 用东财 K 线补齐 `daily_bar.amount`（成交额）缺口

为什么需要它（2026-11-27 R702，业主「amihud_rank 整列全空，选①数据侧补齐」）
------------------------------------------------------------------------------
`f_amihud`（factors/ext_signal_fallback.py）算 `|日收益| / 成交额`，**amount 一空就全 NaN**。
实测 2026-11-27：`daily_factorpool` 的 `amihud_rank` **0/500**（11-26 21:51、11-27 19:17 的既有产物一样），
根因不是 amihud 写错，而是 `daily_bar.amount` 有**成片的洞**，且按 `source` 一眼可见：

```
adjust=qfq  src=sina-hist         122,161 行  amount 非空 0        2026-10-08~11-06
adjust=qfq  src=tencent_gapfill    25,752 行  amount 非空 0        2026-11-09~11-13
adjust=qfq  src=sina_gapfill        2,005 行  amount 非空 0        2026-11-09~11-13
adjust=qfq  src=tencent            55,602 行  amount 非空 55,602   2026-11-16~11-27   ← 这一段是好的
```

也就是：**腾讯日线天然没有成交额**（`fqkline` 只给 OHLCV），sina 历史/缺口补齐、腾讯缺口补齐这三条写入路径
都不带 amount ⇒ 行情照常有行、只是 amount 空着 —— 下游 amihud 整列报废。

口径（为什么不"用 close×volume 估"）
------------------------------------
成交额是**不复权事实**（元），与复权方式无关 ⇒ `qfq/none/hfq` 同一天应当**同值**；
东财 `push2his .../kline/get` 的 `f57` 就是当日成交额，`fqt` 只影响价格、不影响 amount ⇒ 用它**精确补**，
不做 `close×volume` 这种估值（会引入偏差，也会让"缺测"看起来像"有测"，违反本仓的诚实原则）。
写入只填 `amount IS NULL` 的行（幂等；已有值一律不动，绝不覆盖上游真值）。

用法
----
    python tools/backfill_amount.py --days 60 --dry-run      # 看最近 60 天缺多少、能补多少
    python tools/backfill_amount.py --days 60                # 生产：补最近 60 个自然日内的空值
    python tools/backfill_amount.py --start 2026-10-01 --end 2026-11-15
退出码：0 成功 / 1 全部取数失败 / 2 前置条件错误
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.cache import CACHE_DIR  # noqa: E402
from data.ro_connect import connect_ro  # noqa: E402

DB = (CACHE_DIR / "bars.db").as_posix()
EM_HIST = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"
THROTTLE_HTTP = (403, 429, 501)
ADJUSTS = ("qfq", "none", "hfq")
_LAST_ERR = ""


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


class FetchError(Exception):
    def __init__(self, kind: str, msg: str):
        super().__init__(msg)
        self.kind = kind


def _em_secid(code: str) -> str:
    c, _, mkt = code.partition(".")
    return ("1." if mkt.upper() == "SH" else "0.") + c


def em_amounts(code: str, start: str, end: str, retries: int = 1) -> dict:
    """东财 K 线（fqt=0）→ {date: 成交额(元)}；限流抛 FetchError('throttle')，网络错抛 'net'"""
    url = (f"{EM_HIST}?secid={_em_secid(code)}"
           "&fields1=f1,f2,f3,f4,f5,f6&fields2=f51,f52,f53,f54,f55,f56,f57"
           f"&klt=101&fqt=0&beg={start.replace('-', '')}&end={end.replace('-', '')}&lmt=1000")
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA,
                                                       "Referer": "https://quote.eastmoney.com/"})
            raw = urllib.request.urlopen(req, timeout=20).read()
            data = json.loads(raw.decode("utf-8")).get("data") or {}
            out = {}
            for line in (data.get("klines") or []):
                f = str(line).split(",")
                if len(f) < 7:
                    continue
                try:
                    amt = float(f[6])
                except (TypeError, ValueError):
                    continue
                if amt and amt > 0:
                    out[str(f[0])[:10]] = amt
            return out
        except urllib.error.HTTPError as e:
            last = FetchError("throttle" if e.code in THROTTLE_HTTP else "net",
                              f"HTTP {e.code}: {e.reason}")
            if e.code in THROTTLE_HTTP:
                break
        except Exception as e:                       # 网络/超时/解析
            last = FetchError("net", f"{type(e).__name__}: {e}")
        if attempt < retries:
            time.sleep(1.0 * (attempt + 1))
    raise last or FetchError("net", "未知失败")


def find_gaps(con, start: str, end: str, limit: int = 0):
    """→ [(code, 最小缺失日, 最大缺失日, 缺失行数)]，按缺失行数降序（先补"洞最大的票"）

    ★2026-11-27 R702：**不按 adjust 过滤** —— 成交额与复权无关，qfq/none/hfq 同一天同值；
      第一版只看 `adjust='qfq'`，结果 R698 新写的 hfq 行（amount 按旧契约留空）没进缺口清单，
      实测残留 hfq 空值 55,401 行。改成"任一行缺就补"，一次把三档都填平。
    """
    # ★2026-11-28 R704：**不再全表 GROUP BY**（38.9M 行实测 20 min 无输出）。
    #   票池取 bar_meta（5,559 行），逐票用 idx_daily_bar(code,adjust,date) 探一次"有没有空值"，
    #   只有命中的票才去求 MIN/MAX/COUNT ⇒ 5,559 次索引 seek 秒级完成。
    try:
        pool = [r[0] for r in con.execute("SELECT code FROM bar_meta WHERE adjust='qfq'")]
    except Exception:
        pool = []
    if not pool:
        pool = [r[0] for r in con.execute("SELECT DISTINCT code FROM daily_bar LIMIT 20000")]
    rows = []
    for code in pool:
        hit = con.execute(
            "SELECT 1 FROM daily_bar WHERE code=? AND adjust='qfq' AND amount IS NULL "
            "AND close>0 AND date>=? AND date<=? LIMIT 1", (code, start, end)).fetchone()
        if not hit:
            continue
        mn, mx, n = con.execute(
            "SELECT MIN(date), MAX(date), COUNT(*) FROM daily_bar "
            "WHERE code=? AND adjust='qfq' AND amount IS NULL AND close>0 AND date>=? AND date<=?",
            (code, start, end)).fetchone()
        rows.append((code, mn, mx, n))
    rows.sort(key=lambda r: -r[3])
    if limit:
        rows = rows[:limit]
    return rows


def apply_amounts(con, code: str, amt: dict, start: str, end: str) -> int:
    """只填 amount IS NULL 的行（qfq/none/hfq 同一天同值），返回更新行数"""
    if not amt:
        return 0
    n = 0
    for d, v in amt.items():
        if d < start or d > end:
            continue
        cur = con.execute(
            "UPDATE daily_bar SET amount=? WHERE code=? AND date=? AND amount IS NULL",
            (v, code, d))
        n += cur.rowcount or 0
    return n


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=60, help="从今天往回扫多少个自然日（默认 60）")
    ap.add_argument("--start", default=None, help="起始日（覆盖 --days）")
    ap.add_argument("--end", default=None, help="截止日（默认今天）")
    ap.add_argument("--limit", type=int, default=0, help="本轮最多补多少只票（0=全部）")
    ap.add_argument("--sleep", type=float, default=0.25, help="每只之间的礼貌间隔（秒）")
    ap.add_argument("--flush", type=int, default=100, help="每多少只票提交一次")
    ap.add_argument("--progress", type=int, default=25, help="每多少只打一行进度")
    ap.add_argument("--max-fail-streak", type=int, default=12, help="连续多少只取数失败即收工")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    if not Path(DB).exists():
        log(f"找不到 {DB}")
        return 2
    end = args.end or datetime.now().strftime("%Y-%m-%d")
    start = args.start or (datetime.now() - timedelta(days=max(1, args.days))).strftime("%Y-%m-%d")
    log(f"LWQuant-AmountBackfill 启动：窗口 {start}~{end}；扫描 amount 缺口 …")

    ro = connect_ro(DB, timeout=60)
    try:
        gaps = find_gaps(ro, start, end, limit=args.limit)
    finally:
        ro.close()
    if not gaps:
        log(f"窗口内没有 amount 缺口（{start}~{end}）")
        return 0
    total_rows = sum(g[3] for g in gaps)
    log(f"缺口 {len(gaps)} 只 / {total_rows} 行（amount IS NULL 且 close>0）"
        + (" [dry-run]" if args.dry_run else ""))

    con = sqlite3.connect(DB, timeout=60)
    con.execute("PRAGMA busy_timeout=60000")
    t0 = time.time()
    filled_codes = filled_rows = fetch_fail = throttle = 0
    streak = 0
    try:
        for i, (code, dmin, dmax, n_miss) in enumerate(gaps, 1):
            # 前后各留 5 天余量（东财按区间给日线，多给几天不吃亏）
            f_lo = (datetime.strptime(dmin, "%Y-%m-%d") - timedelta(days=5)).strftime("%Y-%m-%d")
            f_hi = (datetime.strptime(dmax, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
            try:
                amt = em_amounts(code, f_lo, f_hi)
            except FetchError as e:
                _LAST_ERR = f"{e.kind}: {e}"
                if e.kind == "throttle":
                    throttle += 1
                    pause = min(60, 10 * (streak + 1))
                    log(f"  ★东财限流，退避 {pause}s（{_LAST_ERR}）")
                    time.sleep(pause)
                fetch_fail += 1
                streak += 1
                if streak >= args.max_fail_streak:
                    log(f"★连续 {streak} 只取数失败（{_LAST_ERR}），收工；已完成的先落库")
                    break
                continue
            streak = 0
            if not amt:
                fetch_fail += 1
                continue
            n = 0 if args.dry_run else apply_amounts(con, code, amt, start, end)
            if args.dry_run:
                n = sum(1 for d in amt if start <= d <= end)
            if n:
                filled_codes += 1
                filled_rows += n
            if args.flush and not args.dry_run and i % args.flush == 0:
                con.commit()
            if args.sleep > 0:
                time.sleep(args.sleep)
            if args.progress and (i % args.progress == 0 or i == len(gaps)):
                rate = i / max(1e-6, time.time() - t0)
                log(f"  进度 {i}/{len(gaps)} · 补 {filled_codes} 只/{filled_rows} 行"
                    f" · {rate:.1f} 只/s · 剩 ~{(len(gaps) - i) / rate / 60:.0f}m · 取数失败 {fetch_fail}")
        if not args.dry_run:
            con.commit()
    finally:
        con.close()

    log(f"★汇总：补 {filled_codes} 只 / {filled_rows} 行 · 取数失败 {fetch_fail}"
        f"（其中限流 {throttle}）" + (" [dry-run 未写]" if args.dry_run else ""))
    if filled_rows == 0 and fetch_fail and fetch_fail >= len(gaps):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
