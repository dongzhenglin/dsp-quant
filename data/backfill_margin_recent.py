# -*- coding: utf-8 -*-
"""data/backfill_margin_recent.py  两融市场级 2013+ 补齐（东财逐票明细  分页上限规避）

背景（2026-09-15）：data/build_margin_market.py 用单次分页（pageSize=500）拉整月，
  但东财 datacenter 单查询**最多返回 100 页 = 50000 行**2023+ 单月明细已超 5 万行，
  于是被静默截断（表现为「每月恰好 50000 行」），导致 2024-2026 大量月份缺失/不完整。
  典型症状：2023-05 / 2023-07 / 2024-05 等月只入库 12~14 天。

本脚本：把「月」拆成「上下半月 + 单日」并递归细分（任一层若返回行数 == 上限即拆分），
  彻底规避 50000 行/100 页上限；写库走与主脚本相同的聚合口径（INSERT OR REPLACE 幂等）。

用法：
  python data/backfill_margin_recent.py --since 2023-01-01            # 全量补齐（断点续传）
  python data/backfill_margin_recent.py --since 2024-01-01 --workers 8
  python data/backfill_margin_recent.py --verify                      # 只体检（不发请求）
"""
import argparse, json, os, sqlite3, sys, threading, time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
from pathlib import Path

import requests

BASE = Path(__file__).resolve().parent.parent

if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))
try:                                     # ★R732：东财 IPv6 黑洞 ⇒ 进程级只走 IPv4
    from data.net_ipv4 import ensure_ipv4 as _ensure_ipv4
    _ensure_ipv4()
except Exception:
    pass
DB = BASE / "data" / "cache" / "rzrq_full.db"
LOG = BASE / "logs" / "backfill_margin_recent.log"
REPORT = BASE / "report" / "backfill_margin_recent.json"
URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
RN = "RPTA_WEB_RZRQ_GGMX"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
PAGE = 500
CAP = 100           # 东财单查询最多 100 页
SUMS = [("RZYE", "fin_balance"), ("RZMRE", "fin_buy"), ("RQYL", "short_volume"),
        ("RQYE", "short_amount"), ("RQMCL", "short_sell_volume"), ("RZRQYE", "total_balance")]
DDL = """CREATE TABLE IF NOT EXISTS margin_market (
    date TEXT NOT NULL, market TEXT NOT NULL, fin_balance REAL, fin_buy REAL,
    short_volume REAL, short_amount REAL, short_sell_volume REAL,
    total_balance REAL, source TEXT, updated_at TEXT, PRIMARY KEY (date, market))"""
_WLOCK = threading.Lock()


def log(msg):
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def session():
    s = requests.Session()
    s.headers.update({"User-Agent": UA, "Referer": "https://data.eastmoney.com/"})
    return s


def get_page(ses, filt, page, page_size=PAGE, timeout=30):
    for attempt in range(3):
        try:
            r = ses.get(URL, params={"reportName": RN, "columns": "ALL", "pageSize": str(page_size),
                                     "pageNumber": str(page), "sortColumns": "DATE,SCODE",
                                     "sortTypes": "-1,1", "filter": filt}, timeout=timeout)
            j = r.json()
            res = j.get("result") or {}
            return res.get("data") or [], res.get("pages") or 0
        except Exception:
            if attempt >= 2:
                raise
            time.sleep(1.5 * (attempt + 1))
    return [], 0


def fetch_span(ses, lo, hi, depth=0):
    """拉 [lo,hi]（按月/半月/日递归）；返回明细行列表"""
    filt = f"(DATE>='{lo}')(DATE<='{hi}')"
    rows = []
    page = 1
    while True:
        data, pages = get_page(ses, filt, page)
        if not data:
            break
        rows.extend(data)
        if page >= pages:
            break
        if page >= CAP:
            break
        page += 1
    # 达到上限  需拆分：月(半月2)，半月(逐日)，日(半日)
    if len(rows) >= CAP * PAGE:
        if depth >= 4:
            log(f"  [WARN] {lo}~{hi} 达上限 50000 行且已到最深拆分，保留前 5 万行")
            return rows
        d0 = datetime.strptime(lo, "%Y-%m-%d").date()
        d1 = datetime.strptime(hi, "%Y-%m-%d").date()
        if d0 == d1:
            return rows
        mid = d0 + (d1 - d0) / 2
        mid = date(mid.year, mid.month, mid.day)
        left_hi = min(mid, d1)
        right_lo = min(mid + timedelta(days=1), d1)
        rows = []
        if d0 <= left_hi:
            rows.extend(fetch_span(ses, d0.isoformat(), left_hi.isoformat(), depth + 1))
        if right_lo <= d1:
            rows.extend(fetch_span(ses, right_lo.isoformat(), d1.isoformat(), depth + 1))
    return rows


def agg(rows, stamp):
    from collections import defaultdict
    acc = defaultdict(lambda: [0.0] * len(SUMS))
    for r in rows:
        raw = str(r.get("DATE") or "")
        d = "".join(ch for ch in raw if ch.isdigit())[:8]      # '2026-09-11' / '2026.09.11'  '20260911'
        mk = r.get("MARKET") or ""
        if len(d) != 8:
            continue
        mk_n = "SSE" if "沪" in mk else ("SZSE" if "深" in mk else ("BJSE" if "北" in mk else mk))
        a = acc[(d, mk_n)]
        for i, (col, _) in enumerate(SUMS):
            v = r.get(col)
            if v is not None:
                a[i] += float(v)
    return [(d, mk, a[0], a[1], a[2], a[3], a[4], a[5], "eastmoney", stamp)
            for (d, mk), a in acc.items()]


def write(rows):
    with _WLOCK:
        for attempt in range(6):
            try:
                con = sqlite3.connect(str(DB), timeout=180)
                con.execute("PRAGMA busy_timeout=180000")
                con.execute(DDL)
                con.executemany("INSERT OR REPLACE INTO margin_market VALUES (?,?,?,?,?,?,?,?,?,?)", rows)
                con.commit()
                con.close()
                return len(rows)
            except sqlite3.OperationalError as e:
                if "locked" in str(e).lower() and attempt < 5:
                    time.sleep(1.0 * (attempt + 1))
                    continue
                raise
    return 0


def day_task(ses, d):
    lo = hi = d
    rows = fetch_span(ses, lo, hi)
    return d, rows


def month_days(m):
    y, mm = int(m[:4]), int(m[5:7])
    d0 = date(y, mm, 1)
    d1 = date(y + 1, 1, 1) if mm == 12 else date(y, mm + 1, 1)
    return (d1 - timedelta(days=1))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2023-01-01")
    ap.add_argument("--until", default=None)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--verify", action="store_true")
    args = ap.parse_args()

    until = args.until or datetime.now().strftime("%Y-%m-%d")
    con = sqlite3.connect(f"file:{DB.as_posix()}?mode=ro", uri=True, timeout=30)
    have = {r[0]: r[1] for r in con.execute(
        "SELECT substr(date,1,7) m, COUNT(DISTINCT date) FROM margin_market GROUP BY m")}
    done_pairs = set()   # 已完成 (date, market) 对，用于断点续传（只补缺的市场行）
    for d, mk, n in con.execute("SELECT date, market, COUNT(*) FROM margin_market GROUP BY date, market"):
        done_pairs.add((str(d), mk))
    # 某日「完整的市场集合」= 最近 5 个交易日内出现过的 market 集合
    recent = [r[0] for r in con.execute("SELECT DISTINCT date FROM margin_market ORDER BY date DESC LIMIT 5")]
    want_mk = set()
    for d in recent:
        for (dd, mk) in done_pairs:
            if dd == d:
                want_mk.add(mk)
    con.close()
    # 逐日粒度：日历日序列（跳过周末；东财无数据的节假日自然为空）
    cur = datetime.strptime(args.since, "%Y-%m-%d").date()
    end = datetime.strptime(until, "%Y-%m-%d").date()
    days = []
    while cur <= end:
        if cur.weekday() < 5:
            days.append(cur.isoformat())
        cur += timedelta(days=1)
    # 跳过「该月已完整」（已入库 >= 15 个交易日）的日
    todo = []
    for d in days:
        if d[:7] >= until[:7]:
            todo.append(d)                                   # 当月：恒刷新
        elif have.get(d[:7], 0) < 15:
            todo.append(d)                                   # 月度不完整
        elif want_mk and not all((d, mk) in done_pairs for mk in want_mk):
            todo.append(d)                                   # 缺市场行（如缺 SZSE/北证）
    log(f"两融补齐（逐日） 起={args.since} 止={until} 工作日月数={len(days)} 待取={len(todo)} workers={args.workers}")
    if args.verify:
        print(json.dumps({"months_have": have, "todo_days": len(todo)}, ensure_ascii=False, indent=1))
        return 0
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ok = fail = nrows = 0
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(day_task, session(), d): d for d in todo}
        batch = []
        for fut in as_completed(futs):
            d, rows = fut.result()
            if rows:
                batch.extend(agg(rows, stamp))
                ok += 1
                nrows += len(rows)
            else:
                fail += 1
            if len(batch) >= 60:
                write(batch)
                batch = []
                sp = (ok + fail) / max(1e-9, time.time() - t0)
                log(f"  [进度] {ok + fail}/{len(todo)} 有数据{ok} 空{fail} 累计明细{nrows} "
                    f"速率{sp:.1f}日/s 剩余约{(len(todo) - ok - fail) / max(0.1, sp) / 60:.0f}分钟")
        if batch:
            write(batch)
    con = sqlite3.connect(f"file:{DB.as_posix()}?mode=ro", uri=True, timeout=30)
    cov = con.execute("SELECT COUNT(*), COUNT(DISTINCT date), MIN(date), MAX(date) FROM margin_market").fetchone()
    bad = con.execute("""SELECT substr(date,1,7) m, COUNT(DISTINCT date) FROM margin_market
        WHERE date>='2023-01-01' GROUP BY m HAVING COUNT(DISTINCT date) < 15""").fetchall()
    con.close()
    rep = {"ts": stamp, "since": args.since, "until": until, "days_todo": len(todo),
           "days_with_data": ok, "days_empty": fail, "detail_rows": nrows,
           "coverage": cov, "months_lt15days": bad,
           "elapsed_min": round((time.time() - t0) / 60, 1)}
    REPORT.parent.mkdir(exist_ok=True)
    REPORT.write_text(json.dumps(rep, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    log(f"完成 {ok}/{len(todo)} 明细{nrows} 覆盖{cov} 少于15日的月份 {bad}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
