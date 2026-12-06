# -*- coding: utf-8 -*-
"""data/build_margin_market.py  两融（市场级）全历史重建（东财 datacenter-web 逐票明细聚合）

背景（2026-09-15 补全 2000-01-01 至今）：
  rzrq_full.db::margin_market 现状只有 **SSE 单市场**且缺 **2016-2017 整段**
  （years: 2010-2015  / 2016  / 2017  / 2018-2026 ）。
  上交所/深交所官方接口（query.sse.com.cn / www.szse.cn）本机被 IP 级 URL 过滤拦截，
  akshare 的 stock_margin_sse/stock_margin_szse 同域同样 ConnectionReset。

方案：改用**东财 datacenter-web 不受 WAF 影响的报表** RPTA_WEB_RZRQ_GGMX（逐票明细，
      实测同花顺口径、单位＝元／股，覆盖 2010-05-04 起）按日聚合出市场级四项：
        fin_balance  ΣRZYE（融资余额，元）
        fin_buy      ΣRZMRE（融资买入额，元）
        short_volume  ΣRQYL（融券余量，股）
        short_amount  ΣRQYE（融券余额，元）
        short_sell_volume  ΣRQMCL（融券卖出量，股）
        total_balance  ΣRZRQYE（融资融券余额，元）
      与既有 SSE 行做重叠期交叉校验（fin_balance 偏差 >1% 才告警），证明口径一致后覆盖写入。

口径边界：两融业务 2010-03-31 开闸；东财明细最早 2010-05-04  2010-03-31~05-03 记「上游缺口」。

用法：
  python data/build_margin_market.py --since 2010-03-01            # 全量（断点按月续传）
  python data/build_margin_market.py --since 2016-01-01 --workers 4
  python data/build_margin_market.py --verify                     # 只做重叠期一致性校验
"""
import argparse, json, os, sqlite3, sys, threading, time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime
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
LOG = BASE / "logs" / "build_margin_market.log"
REPORT = BASE / "report" / "build_margin_market.json"
URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
REPORT_NAME = "RPTA_WEB_RZRQ_GGMX"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

DDL = """CREATE TABLE IF NOT EXISTS margin_market (
    date TEXT NOT NULL, market TEXT NOT NULL, fin_balance REAL, fin_buy REAL,
    short_volume REAL, short_amount REAL, short_sell_volume REAL,
    total_balance REAL, source TEXT, updated_at TEXT, PRIMARY KEY (date, market))"""

SUMS = [("RZYE", "fin_balance"), ("RZMRE", "fin_buy"), ("RQYL", "short_volume"),
        ("RQYE", "short_amount"), ("RQMCL", "short_sell_volume"), ("RZRQYE", "total_balance")]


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


def month_spans(since: str, until: str):
    """按自然月切成 [(lo, hi), ...]（左闭右闭，含边界容差 1 天）"""
    y, m = int(since[:4]), int(since[5:7])
    ey, em = int(until[:4]), int(until[5:7])
    # ★末端边界：原用 date(ey, em, 28) 当上界，--until 落在 29~31 日时最后 1~3 天
    #   永远取不到，且 already_done() 见该月已有东财行 → 该月永久跳过（静默缺数）。
    until_d = date(ey, em, int(until[8:10]))
    out = []
    while (y, m) <= (ey, em):
        d0 = date(y, m, 1)
        nm_y, nm_m = (y + 1, 1) if m == 12 else (y, m + 1)
        d1 = date(nm_y, nm_m, 1)
        lo = max(d0, date(int(since[:4]), int(since[5:7]), max(1, int(since[8:10]))))
        hi = min(until_d, d1)
        out.append((lo.isoformat(), hi.isoformat()))
        y, m = nm_y, nm_m
    return out


def fetch_month(args, ses, lo, hi, retries=3):
    """一个月内的全部逐票明细（分页）；带**整月截止时间**，防止上游挂起拖死整批"""
    filt = f"(DATE>='{lo}')(DATE<='{hi}')"
    rows, page = [], 1
    t0 = time.time()
    deadline = t0 + float(os.environ.get('DSHQUANT_MARGIN_MONTH_TIMEOUT', '90'))
    while True:
        if time.time() > deadline:
            raise TimeoutError(f"month {lo}~{hi} page {page} exceeded deadline")
        for attempt in range(retries + 1):
            try:
                r = ses.get(URL, params={
                    "reportName": REPORT_NAME, "columns": "ALL", "pageSize": "500",
                    "pageNumber": str(page), "sortColumns": "DATE,SCODE", "sortTypes": "-1,1",
                    "filter": filt}, timeout=25)
                j = r.json()
                res = j.get("result") or {}
                data = res.get("data") or []
                break
            except Exception as e:
                if attempt >= retries:
                    raise
                time.sleep(2.0 * (attempt + 1))
        if not data:
            break
        rows.extend(data)
        pages = res.get("pages") or 1
        if page >= pages:
            break
        page += 1
    return rows


def agg_rows(rows, stamp):
    acc = defaultdict(lambda: [0.0] * len(SUMS))
    for r in rows:
        raw = str(r.get("DATE") or "")
        d = "".join(ch for ch in raw if ch.isdigit())[:8]       # 兼容 '2026-09-11' 与 '2026.09.11'
        k = (d, r.get("MARKET") or "")
        a = acc[k]
        for i, (col, _) in enumerate(SUMS):
            v = r.get(col)
            if v is not None:
                a[i] += float(v)
    out = []
    for (d, mk), a in acc.items():
        if len(d) != 8:
            continue
        mk_n = "SSE" if "沪" in mk else ("SZSE" if "深" in mk else ("BJSE" if "北" in mk else mk))
        out.append((d, mk_n, a[0], a[1], a[2], a[3], a[4], a[5], "eastmoney", stamp))
    return out


_WLOCK = threading.Lock()          # 进程内串行化写库，避免 12 并发互相抢 SQLite 写锁造成写入 convoy


def write_rows(rows):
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


def already_done(lo, hi):
    """该月是否已有东财行（幂等续传：有则跳过；重新拉取用 --force）"""
    try:
        con = sqlite3.connect(f"file:{DB.as_posix()}?mode=ro", uri=True, timeout=30)
        try:
            n = con.execute("SELECT COUNT(*) FROM margin_market WHERE date BETWEEN ? AND ? "
                            "AND source='eastmoney'", (lo, hi)).fetchone()[0]
            return n > 0
        finally:
            con.close()
    except Exception:
        return False


def verify():
    """重叠期与既有 akshare SSE 行交叉校验（口径一致性）"""
    con = sqlite3.connect(f"file:{DB.as_posix()}?mode=ro", uri=True, timeout=30)
    rows = con.execute("""SELECT a.date, a.fin_balance, b.fin_balance, a.total_balance, b.total_balance
        FROM margin_market a JOIN margin_market b ON a.date=b.date AND b.market='SSE'
        WHERE a.market='SSE' AND a.source='eastmoney' AND b.source='akshare'""").fetchall()
    con.close()
    if not rows:
        return {"overlap": 0}
    def pct(x, y):
        return abs(x - y) / abs(y) if y else 0.0
    bad = [r for r in rows if pct(r[1], r[2]) > 0.01]
    return {"overlap": len(rows), "mismatch_gt_1pct": len(bad),
            "max_dev_pct_fin": round(max(pct(r[1], r[2]) for r in rows) * 100, 4),
            "max_dev_pct_total": round(max(pct(r[3], r[4]) for r in rows) * 100, 4),
            "sample_bad": bad[:3]}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2010-03-31")
    ap.add_argument("--until", default=datetime.now().strftime("%Y-%m-%d"))
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    if args.verify:
        v = verify()
        print(json.dumps(v, ensure_ascii=False, indent=1))
        return 0

    spans = month_spans(args.since, args.until)
    todo = spans if args.force else [s for s in spans if not already_done(*s)]
    log(f"两融市场级重建 起={args.since} 止={args.until} 月数={len(spans)} 待取={len(todo)} workers={args.workers}")
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    done = fail = total = 0
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {}
        for lo, hi in todo:
            futs[ex.submit(fetch_month, args, session(), lo, hi)] = (lo, hi)
        for fut in as_completed(futs):
            lo, hi = futs[fut]
            try:
                rows = fut.result()
                n = write_rows(agg_rows(rows, stamp))
                total += n
                done += 1
                log(f"  [{done}/{len(todo)}] {lo}~{hi} 明细={len(rows)} 聚合行={n} 入库累计={total}")
            except Exception as e:
                fail += 1
                log(f"  [FAIL] {lo}~{hi} {type(e).__name__}: {str(e)[:120]}")
    v = verify()
    con = sqlite3.connect(f"file:{DB.as_posix()}?mode=ro", uri=True, timeout=30)
    cov = con.execute("""SELECT market, COUNT(*), MIN(date), MAX(date),
        SUM(CASE WHEN source='eastmoney' THEN 1 ELSE 0 END) FROM margin_market GROUP BY market""").fetchall()
    yrs = con.execute("""SELECT substr(date,1,4) y, COUNT(DISTINCT date) FROM margin_market
        GROUP BY y ORDER BY y""").fetchall()
    con.close()
    rep = {"ts": stamp, "since": args.since, "until": args.until, "months": len(spans),
           "months_done": done, "months_failed": fail, "rows_written": total,
           "coverage": cov, "days_by_year": yrs, "cross_check": v}
    REPORT.parent.mkdir(exist_ok=True)
    REPORT.write_text(json.dumps(rep, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    log(f"完成：月 {done}/{len(todo)} 失败 {fail}；覆盖 {cov}；交叉校验 {v}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
