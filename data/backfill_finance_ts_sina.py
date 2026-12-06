# -*- coding: utf-8 -*-
"""data/backfill_finance_ts_sina.py — 财务三表 PIT 回补（新浪源，零 token）→ finance_ts.db

背景（总指挥 2026-09-14：补全 2000-01-01 至今所有需要使用的数据）：
  `finance_ts.db::financials_ts`（Tushare 三表 PIT）**整个库缺失** —— 本机未配置
  `data.tushare_token`，而 6 个消费方（backtest/bt_runner、backtest/backtest_script1、
  risk/stop_monitor、factors/opportunities/stock_check、factors/opportunities/pitch_replay、
  data/subj_quant_stats、data/sector_research）都在读它 → 成长/PB-PE 回放/止损复核全部降级。

路线选择（已实测对比）：
  · Tushare 三表：需 token（本机无，且用户未授权注册）→ 不可行。
  · 同花顺 `stock_financial_debt_ths`：有归母权益（103 个报告期），但**无公告日期** →
    PIT 无法实现（消费方按 ann_date 防前视）。
  · **新浪 `stock_financial_report_sina`（本脚本采用）**：利润表/资产负债表均含
    **公告日期** + **报告日**，历史回溯到 1998 年（103 个报告期），值为元、无 token、不封 IP。
    → 每只 2 次请求（利润表 + 资产负债表），全市场 ≈ 11,000 次请求。

落库口径（对齐消费方实际 SELECT 的列）：
  code(完整代码 000001.SZ) · end_date(报告期 'YYYY-MM-DD') · ann_date(公告日期 'YYYY-MM-DD')
  · total_revenue(营业总收入, 元) · n_income(净利润, 元)
  · total_hldr_eqy_exc_min_int(归属于母公司股东权益合计, 元)
  · total_share(实收资本/股本, 元 ≈ 股；A 股面值多为 1 元，非 1 元面值请按需修正)
  · source='sina'
  注：ann_date 必须存 'YYYY-MM-DD'（消费方 pitch_replay 用字符串比较 ann_date <= 'YYYY-MM-DD 23:59:59'）。

用法：
  python data/backfill_finance_ts_sina.py --dry-run            # 前 5 只看列与取值
  python data/backfill_finance_ts_sina.py --workers 2          # 全量（断点续传）
  python data/backfill_finance_ts_sina.py --codes 600519,000001
  python data/backfill_finance_ts_sina.py --verify             # 与 finance.db 交叉校验
"""
import argparse
import csv
import json
import os
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

for _k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(_k, None)

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

CACHE = BASE / "data" / "cache"
FIN_TS_DB = CACHE / "finance_ts.db"
FIN_DB = CACHE / "finance.db"
STOCK_BASIC_DB = CACHE / "stock_basic.db"
DELISTED_CSV = CACHE / "delisted_list.csv"
LOG_FILE = BASE / "logs" / "backfill_finance_ts.log"
DONE_FILE = BASE / "logs" / "backfill_finance_ts_done.txt"
FAILED_CSV = BASE / "logs" / "backfill_finance_ts_failed.csv"
REPORT = BASE / "report" / "backfill_finance_ts_report.json"

COLS = ["报告日", "公告日期"]
REQ_COLS = {
    "资产负债表": ["归属于母公司股东权益合计", "实收资本(或股本)", "实收资本（或股本）"],
    "利润表": ["营业总收入", "营业收入", "净利润"],
}


def log(msg):
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def ddl(con):
    con.execute("""CREATE TABLE IF NOT EXISTS financials_ts (
        code TEXT, end_date TEXT, ann_date TEXT,
        total_revenue REAL, n_income REAL,
        total_hldr_eqy_exc_min_int REAL, total_share REAL,
        source TEXT, PRIMARY KEY (code, end_date))""")
    con.execute("CREATE INDEX IF NOT EXISTS idx_fin_ts_code ON financials_ts(code)")
    con.commit()


def universe(codes_arg=""):
    out = []
    if codes_arg:
        for t in codes_arg.split(","):
            t = t.strip().upper()
            if not t:
                continue
            c6 = t.split(".")[0]
            mkt = "SH" if c6[0] in "69" else ("BJ" if c6[0] in "48" else "SZ")
            out.append(c6 + "." + mkt)
        return sorted(set(out))
    try:
        con = sqlite3.connect(f"file:{STOCK_BASIC_DB.as_posix()}?mode=ro", uri=True, timeout=20)
        out += [r[0] for r in con.execute("SELECT code FROM stock_basic")]
        con.close()
    except Exception as e:
        log(f"[warn] stock_basic 读取失败: {e}")
    try:
        if DELISTED_CSV.exists():
            with open(DELISTED_CSV, encoding="utf-8-sig") as f:
                for row in csv.DictReader(f):
                    c6 = str(row.get("code") or "").strip().zfill(6)
                    if len(c6) == 6 and c6.isdigit():
                        mkt = "SH" if c6[0] in "69" else ("BJ" if c6[0] in "48" else "SZ")
                        out.append(c6 + "." + mkt)
    except Exception as e:
        log(f"[warn] delisted_list 读取失败: {e}")
    return sorted(set(out))


def to_sina(code):
    c, m = str(code).upper().split(".")
    return ("sh" if m == "SH" else "sz" if m == "SZ" else "bj") + c


def _num(v):
    """新浪返回数值列（元）。脏值 → None（不臆造）"""
    try:
        if v is None:
            return None
        s = str(v).strip().replace(",", "")
        if s in ("", "--", "-", "nan", "None"):
            return None
        return float(s)
    except Exception:
        return None


def _norm_day(v):
    s = "".join(ch for ch in str(v or "") if ch.isdigit())
    if len(s) >= 8:
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return ""


def fetch_one(code, retries=2, delay=0.0):
    """返回 (code, rows, err)；rows = [(end_date, ann_date, total_revenue, n_income, equity, share)]"""
    import akshare as ak
    sym = to_sina(code)
    last = None
    for attempt in range(retries + 1):
        try:
            if delay:
                time.sleep(delay + (hash(code) % 100) / 100.0 * delay * 0.5)   # 抖动限速（新浪对密集请求敏感）
            bs = ak.stock_financial_report_sina(stock=sym, symbol="资产负债表")
            il = ak.stock_financial_report_sina(stock=sym, symbol="利润表")
            if bs is None or il is None or len(bs) == 0:
                return (code, [], "empty")
            bmap = {}
            for _, r in bs.iterrows():
                d = _norm_day(r.get("报告日"))
                if not d:
                    continue
                eq = None
                for c in REQ_COLS["资产负债表"][:1]:
                    if c in bs.columns:
                        eq = _num(r.get(c))
                        break
                sh = None
                for c in REQ_COLS["资产负债表"][1:]:
                    if c in bs.columns:
                        sh = _num(r.get(c))
                        break
                bmap[d] = (eq, sh, _norm_day(r.get("公告日期")))
            rows = []
            for _, r in il.iterrows():
                d = _norm_day(r.get("报告日"))
                if not d:
                    continue
                tr = None
                for c in ("营业总收入", "营业收入"):
                    if c in il.columns:
                        tr = _num(r.get(c))
                        if tr is not None:
                            break
                ni = _num(r.get("净利润")) if "净利润" in il.columns else None
                ann = _norm_day(r.get("公告日期"))
                eq, sh, ann_bs = bmap.get(d, (None, None, ""))
                rows.append((d, ann or ann_bs, tr, ni, eq, sh))
            if not rows:
                return (code, [], "empty")
            return (code, rows, None)
        except Exception as e:
            last = f"{type(e).__name__}:{str(e)[:70]}"
            time.sleep(1.2 * (attempt + 1))
    return (code, [], last)


def store(rows_all):
    con = sqlite3.connect(str(FIN_TS_DB), timeout=60)
    ddl(con)
    data = []
    for code, rows, _err in rows_all:
        for d, ann, tr, ni, eq, sh in rows:
            if not d:
                continue
            data.append((code, d, ann or "", tr, ni, eq, sh, "sina"))
    n = 0
    for attempt in range(4):
        try:
            con.executemany("INSERT OR REPLACE INTO financials_ts VALUES (?,?,?,?,?,?,?,?)", data)
            con.commit()
            n = len(data)
            break
        except sqlite3.OperationalError as e:
            if "locked" in str(e).lower() and attempt < 3:
                time.sleep(1.0 * (attempt + 1))
                continue
            raise
    con.close()
    return n


def verify():
    """与 finance.db（baostock/同花顺口径）交叉校验：同 (code, period) 的 revenue / net_profit"""
    con = sqlite3.connect(f"file:{FIN_TS_DB.as_posix()}?mode=ro", uri=True, timeout=30)
    ts = {(r[0], r[1]): (r[2], r[3]) for r in con.execute(
        "SELECT code, end_date, total_revenue, n_income FROM financials_ts")}
    con.close()
    con = sqlite3.connect(f"file:{FIN_DB.as_posix()}?mode=ro", uri=True, timeout=30)
    fin = {}
    for code, period, rev, np_ in con.execute(
            "SELECT code, period, revenue, net_profit FROM finance_report WHERE period >= '2000-01-01'"):
        fin[(code, str(period)[:10])] = (rev, np_)
    con.close()
    common = set(ts) & set(fin)
    bad_rev = bad_np = 0
    checked = 0
    samples = []
    for k in list(common)[:20000]:
        a, b = ts[k], fin[k]
        if not a[0] or not b[0]:
            continue
        checked += 1
        dev_r = abs(a[0] / b[0] - 1) if b[0] else 0
        if dev_r > 0.02:
            bad_rev += 1
        if a[1] and b[1]:
            dev_n = abs(a[1] / b[1] - 1) if b[1] else 0
            if dev_n > 0.02:
                bad_np += 1
        if len(samples) < 5 and (dev_r > 0.02):
            samples.append((k, a[0], b[0]))
    print(f"交叉校验：共同 (code,period) {len(common):,} 个，抽检 {checked:,}；"
          f"营收偏差>2% {bad_rev}，净利偏差>2% {bad_np}")
    if samples:
        print("  偏差样例（键, 新浪, finance.db）:", samples)
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--delay", type=float, default=0.8,
                    help="每只请求前抖动限速（秒）；与 fetch_minute_sina 并行时请调大（如 1.5）")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--codes", default="")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true", help="忽略已完成记录，全部重取")
    ap.add_argument("--verify", action="store_true")
    args = ap.parse_args()
    if args.verify:
        return verify()

    uni = universe(args.codes)
    done = set()
    if DONE_FILE.exists() and not args.force:
        done = {l.strip() for l in DONE_FILE.read_text(encoding="utf-8").splitlines() if l.strip()}
    todo = [c for c in uni if c not in done]
    if args.limit:
        todo = todo[:args.limit]
    log(f"股票池 {len(uni)} 只；已完成 {len(done)}；本轮待取 {len(todo)}；workers={args.workers}"
        + (" [DRY-RUN]" if args.dry_run else ""))

    if args.dry_run:
        for c in todo[:5]:
            code, rows, err = fetch_one(c)
            log(f"  [dry] {c}: rows={len(rows)} err={err}")
            for r in rows[:2]:
                log(f"        {r}")
        return 0
    if not todo:
        log("无待取代码")
        return 0

    t0 = time.time()
    ok = fail = 0
    rows_total = 0
    fails = []
    buffer = []
    con0 = sqlite3.connect(str(FIN_TS_DB), timeout=60)
    ddl(con0)
    con0.close()
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
        futs = {ex.submit(fetch_one, c, 2, args.delay): c for c in todo}
        for i, fu in enumerate(as_completed(futs), 1):
            code = futs[fu]
            try:
                code, rows, err = fu.result()
            except Exception as e:
                code, rows, err = code, [], f"{type(e).__name__}:{str(e)[:60]}"
            if rows:
                buffer.append((code, rows, None))
                ok += 1
                with open(DONE_FILE, "a", encoding="utf-8") as f:
                    f.write(code + "\n")
            else:
                fail += 1
                fails.append((code, err or "empty"))
            if len(buffer) >= 50 or i == len(todo):
                rows_total += store(buffer)
                buffer = []
            if i % 100 == 0 or i == len(todo):
                el = max(time.time() - t0, 1e-6)
                log(f"[进度] {i}/{len(todo)} 成功{ok} 失败{fail} 入库{rows_total:,} 行 "
                    f"速率{i/el:.2f}只/s 剩余约{(len(todo)-i)/(i/el)/60:.0f}分钟")
    el = (time.time() - t0) / 60
    log(f"== 完成 == 成功 {ok} / 失败 {fail} / 入库 {rows_total:,} 行，耗时 {el:.1f} 分钟")
    if fails:
        with open(FAILED_CSV, "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f); w.writerow(["code", "reason"]); w.writerows(fails)
        log(f"失败清单 → {FAILED_CSV.name}（{len(fails)} 只，前 10: {fails[:10]}）")
    con = sqlite3.connect(f"file:{FIN_TS_DB.as_posix()}?mode=ro", uri=True, timeout=30)
    n_rows = con.execute("SELECT COUNT(*) FROM financials_ts").fetchone()[0]
    n_codes = con.execute("SELECT COUNT(DISTINCT code) FROM financials_ts").fetchone()[0]
    lo, hi = con.execute("SELECT MIN(end_date), MAX(end_date) FROM financials_ts").fetchone()
    con.close()
    REPORT.parent.mkdir(exist_ok=True)
    REPORT.write_text(json.dumps({
        "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "universe": len(uni), "todo": len(todo),
        "ok": ok, "fail": fail, "rows": rows_total, "minutes": round(el, 1),
        "db_rows": n_rows, "db_codes": n_codes, "range": [lo, hi], "failed": fails[:200],
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"库内现状：{n_rows:,} 行 / {n_codes} 只 / {lo} ~ {hi}")
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main())
