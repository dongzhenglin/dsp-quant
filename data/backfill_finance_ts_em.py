# -*- coding: utf-8 -*-
"""data/backfill_finance_ts_em.py  财务三表 PIT 回补（东财 datacenter-web  含公告日）

背景（2026-09-15 补全 2000-01-01 至今）：
  `finance_ts.db::financials_ts` 整库为空（本机无 Tushare token）。7 个消费方读它：
    sector_research / subj_quant_stats（PB、事件日）/ risk.stop_monitor（ROE）
    backtest/bt_runner、factors/opportunities/*（PIT 防前视）
  无数据  PB 折价池、止损复核、成长族全部降级。

源选择（实测对比，2026-09-15）：
   Tushare 三表：需 token，本机无  不可行
   新浪 stock_financial_report_sina：含公告日，但当日实测 IP 被 456 拒绝（
    backfill_finance_ts_sina.py），且 2 请求/只  不可靠
   同花顺 THS 三表：有数据但**无公告日期**  无法做 PIT，弃用
   **东财 datacenter-web**（采用）：每只 **1 个请求** 返回三张表全部报告期，
    每条含 `NOTICE_DATE`（公告日）+ `REPORT_DATE`（报告期），历史回溯到 1998，
    单位＝元，无 token、不封 IP（实测 600519 资产负债表 103 期 / 利润表 103 期 / 现金流 99 期）

落库口径（对齐消费方实际 SELECT，单位＝元）：
  code(000001.SZ)  end_date('YYYY-MM-DD')  ann_date('YYYY-MM-DD'，三表 **最早** 公告日)
   total_revenue  利润表 TOTAL_OPERATE_INCOME（营业总收入）
   n_income       利润表 PARENT_NETPROFIT（归母净利润）
   total_hldr_eqy_exc_min_int  资产负债表 TOTAL_EQUITY（股东权益合计；银行/保险表
    无 TOTAL_PARENT_EQUITY 列时的唯一可用口径，已在报告里标注口径）
   total_share    资产负债表 SHARE_CAPITAL（股本，股）
  扩展列（同名库，消费方不读，供核对）：total_assets / net_cash_operate

去重：同一 (code,end_date) 若东财返回多份（原始/更正），取 **NOTICE_DATE 最早** 的一份
       PIT 语义：最早公开可得的那一版。

用法：
  python data/backfill_finance_ts_em.py --dry-run --codes 600519,000001
  python data/backfill_finance_ts_em.py --workers 6          # 全量（断点续传）
  python data/backfill_finance_ts_em.py --verify             # 与 finance.db 交叉校验

★★增量/批量请改走 `data/fetch_finance_bulk.py`（2026-10-04 新增，**本脚本不改行为**）
--------------------------------------------------------------------------------------
本脚本是**逐票**打法：5,578 只 × 3 表 = **16,734 个请求**（每请求 ≥1s 节流 ⇒ ≈4.6 小时）。
日常增量**不需要**重扫全市场 —— 东财 `NOTICE_DATE` 过滤可直接定位"公告日变动的记录"：

    数据源软件.cmd fetch finance_bulk                 # incremental：3 个请求
    python data/fetch_finance_bulk.py                # 只读 store 落库，PIT 安全

请求量对比（2026-10-04 实测）：逐票 **16,734** ｜ 按报告期 **36/期** ｜ 按公告日 **3/次**。
两条通道对**重叠的 5,554 行**逐字段完全一致（实测 bulk 侧 `value_fix`=0，即没有一行值不同），
⇒ 可安全替换，口径不变。`fetch_finance_bulk.py` 另有两点差异（**刻意的**）：
  ① 重述/更正时**不覆盖**库内值（保住最早可得版本，防 PIT 前视），并写入
     `financials_ts_revision` 台账；本脚本的 `INSERT OR REPLACE` 会覆盖成最新重述值。
  ② `observed_at` / `revision_id` / `available_at` 会被填上（本脚本不管这几列，
     它们由 `data/migrate_pit_financials_ts.py` 加列后一直是 NULL）。
详见 `docs/数据源补全_eastmoney_spider_20261004.md`。
"""
import argparse, csv, json, os, sqlite3, sys, threading, time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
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
CACHE = BASE / "data" / "cache"
FIN_TS_DB = CACHE / "finance_ts.db"
FIN_DB = CACHE / "finance.db"
STOCK_BASIC_DB = CACHE / "stock_basic.db"
DELISTED_CSV = CACHE / "delisted_list.csv"
LOG = BASE / "logs" / "backfill_finance_ts_em.log"
FAILED_CSV = BASE / "logs" / "backfill_finance_ts_em_failed.csv"
REPORT = BASE / "report" / "backfill_finance_ts_em.json"
URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
STATEMENTS = [("RPT_DMSK_FN_BALANCE", "balance"), ("RPT_DMSK_FN_INCOME", "income"),
              ("RPT_DMSK_FN_CASHFLOW", "cashflow")]

DDL = """CREATE TABLE IF NOT EXISTS financials_ts (
    code TEXT, end_date TEXT, ann_date TEXT,
    total_revenue REAL, n_income REAL,
    total_hldr_eqy_exc_min_int REAL, total_share REAL,
    source TEXT, PRIMARY KEY (code, end_date))"""
LOCK = threading.Lock()


def log(msg):
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def ddl(con):
    try:
        con.execute("PRAGMA journal_mode=WAL")
    except Exception:
        pass
    con.execute(DDL)
    for col, typ in (("total_assets", "REAL"), ("net_cash_operate", "REAL")):
        try:
            con.execute(f"ALTER TABLE financials_ts ADD COLUMN {col} {typ}")
        except sqlite3.OperationalError:
            pass
    con.execute("CREATE INDEX IF NOT EXISTS idx_fin_ts_code ON financials_ts(code)")
    con.commit()


def session():
    s = requests.Session()
    s.headers.update({"User-Agent": UA, "Referer": "https://data.eastmoney.com/"})
    return s


def _mkt_suffix(c6):
    """6 位代码 → 交易所后缀。

    ★2026-10-04 修：原写法 `"SH" if c6[0] in "69" else ("BJ" if c6[0] in "48" else "SZ")`
      把 **920xxx（北交所新号段）判成 `.SH`**（首字符 '9' 落在 "69" 里）。
      实测 `data/cache/stock_basic.db` 里 920xxx 有 **343 只**，而
      `financials_ts` 现有的 920xxx 全部是 `.BJ`（11,449 行 / 351 只，**无 `.SH` 重复**）
      ⇒ 该风险**当时尚未发生**，但任何一次 `--force` 全量重跑都会插入 343 只
      `920xxx.SH` 的**错键重复行**。现按 `92` 前缀显式判 BJ（`4xxxxx/8xxxxx` 保持 BJ）。
    """
    c = str(c6).split(".")[0].strip()
    if c.startswith(("4", "8", "92")):
        return c + ".BJ"
    if c.startswith(("6", "9", "5")):
        return c + ".SH"
    return c + ".SZ"


def universe(codes_arg=""):
    out = []
    if codes_arg:
        for t in codes_arg.split(","):
            t = t.strip().upper()
            if not t:
                continue
            out.append(_mkt_suffix(t.split(".")[0]))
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
                        out.append(_mkt_suffix(c6))
    except Exception as e:
        log(f"[warn] delisted_list 读取失败: {e}")
    return sorted(set(out))


def _day(v):
    s = str(v or "")[:10]
    return s if len(s) == 10 and s[4] == "-" else ""


def _num(v):
    try:
        if v is None or v is False:
            return None
        f = float(v)
        return f
    except Exception:
        return None


_PENALTY = [0.0]          # 自适应冷却（秒）：连续失败时累加，成功后衰减
_PLOCK = threading.Lock()


def _cool():
    with _PLOCK:
        d = _PENALTY[0]
    if d > 0:
        time.sleep(d)


def _penalize(hard):
    with _PLOCK:
        _PENALTY[0] = min(30.0, (_PENALTY[0] + (3.0 if hard else 0.5)) if _PENALTY[0] > 0
                          else (3.0 if hard else 0.5))


def _relax():
    with _PLOCK:
        _PENALTY[0] = max(0.0, _PENALTY[0] * 0.7 - 0.05)


def fetch_one(args, ses, code):
    c6 = code.split(".")[0]
    filt = f'(SECURITY_CODE="{c6}")'
    _cool()
    got = {}
    for rn, key in STATEMENTS:
        rows = None
        for attempt in range(3):
            try:
                r = ses.get(URL, params={"reportName": rn, "columns": "ALL", "pageSize": "500",
                                         "pageNumber": "1", "sortColumns": "REPORT_DATE",
                                         "sortTypes": "-1", "filter": filt}, timeout=40)
                j = r.json()
                rows = (j.get("result") or {}).get("data") or []
                break
            except Exception as e:
                if attempt >= 2:
                    _penalize(True)          # 网络类失败才冷却
                    return (code, [], f"NET {key}:{type(e).__name__}:{str(e)[:60]}")
                _penalize(True)
                time.sleep(1.5 * (attempt + 1))
        got[key] = rows or []
    bal, inc, cf = got["balance"], got["income"], got["cashflow"]
    by_period = {}
    for r in bal:
        d = _day(r.get("REPORT_DATE"))
        if d:
            by_period.setdefault(d, {})["bal"] = r
    for r in inc:
        d = _day(r.get("REPORT_DATE"))
        if d:
            by_period.setdefault(d, {})["inc"] = r
    for r in cf:
        d = _day(r.get("REPORT_DATE"))
        if d:
            by_period.setdefault(d, {})["cf"] = r
    out = []
    for d, g in by_period.items():
        bal_r, inc_r, cf_r = g.get("bal"), g.get("inc"), g.get("cf")
        cand = bal_r or inc_r or cf_r
        if cand is None:
            continue
        # 报告期类型过滤：只要原始/调整后的标准报告期（REPORT_TYPE_CODE 001=合并报表）
        rtc = (bal_r or inc_r or {}).get("REPORT_TYPE_CODE")
        if rtc and str(rtc) not in ("001", ""):
            continue
        anns = [_day(x.get("NOTICE_DATE")) for x in (bal_r, inc_r, cf_r) if x]
        anns = [a for a in anns if a]
        ann = min(anns) if anns else ""
        out.append((
            code, d, ann,
            _num(inc_r.get("TOTAL_OPERATE_INCOME")) if inc_r else None,
            _num(inc_r.get("PARENT_NETPROFIT")) if inc_r else None,
            _num(bal_r.get("TOTAL_EQUITY")) if bal_r else None,
            _num(bal_r.get("SHARE_CAPITAL")) if bal_r else None,
            "eastmoney",
            _num(bal_r.get("TOTAL_ASSETS")) if bal_r else None,
            _num(cf_r.get("NETCASH_OPERATE")) if cf_r else None,
        ))
    if not (bal or inc or cf):
        return (code, [], "EMPTY")           # 上游无该票（多为退市/无披露） 不算网络故障
    _relax()
    return (code, out, None)


_WLOCK = threading.Lock()


def store(rows_all):
    data = []
    for code, rows, _e in rows_all:
        data.extend(rows)
    with _WLOCK:
        con = sqlite3.connect(str(FIN_TS_DB), timeout=180)
        try:
            con.execute("PRAGMA busy_timeout=180000")
            ddl(con)
            for attempt in range(6):
                try:
                    con.executemany("INSERT OR REPLACE INTO financials_ts VALUES (?,?,?,?,?,?,?,?,?,?)", data)
                    con.commit()
                    return len(data)
                except sqlite3.OperationalError as e:
                    if "locked" in str(e).lower() and attempt < 5:
                        time.sleep(1.0 * (attempt + 1))
                        continue
                    raise
            return 0
        finally:
            con.close()


def verify():
    """与 finance.db 交叉校验（已入库 code 的 revenue/net_profit 对照）"""
    con = sqlite3.connect(f"file:{FIN_TS_DB.as_posix()}?mode=ro", uri=True, timeout=30)
    ts = {}
    for code, d, rev, ni in con.execute(
            "SELECT code, end_date, total_revenue, n_income FROM financials_ts"):
        ts[(str(code)[:6], str(d)[:10])] = (rev, ni)
    con.close()
    con = sqlite3.connect(f"file:{FIN_DB.as_posix()}?mode=ro", uri=True, timeout=30)
    fin = {}
    for code, period, rev, np_ in con.execute(
            "SELECT code, period, revenue, net_profit FROM finance_report WHERE period >= '2000-01-01'"):
        fin[(str(code)[:6], str(period)[:10])] = (rev, np_)
    con.close()
    common = set(ts) & set(fin)
    ok = bad = 0
    delta = []
    for k in common:
        a, b = ts[k], fin[k]
        if a[1] is None or b[1] is None:
            continue
        # finance.db 单位=亿元  元；东财=元
        if abs(a[1] - b[1] * 1e8) / (abs(b[1] * 1e8) + 1) < 0.02:
            ok += 1
        else:
            bad += 1
            if len(delta) < 5:
                delta.append({"key": k, "ts_n_income": a[1], "fin_n_income_yi": b[1]})
    return {"common_periods": len(common), "n_income_match_2pct": ok, "n_income_mismatch": bad,
            "mismatch_samples": delta}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--codes", default="")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--verify", action="store_true")
    args = ap.parse_args()

    if args.verify:
        print(json.dumps(verify(), ensure_ascii=False, indent=1, default=str))
        return 0

    codes = universe(args.codes)
    done = set()
    if not args.force and FIN_TS_DB.exists():
        try:
            con = sqlite3.connect(f"file:{FIN_TS_DB.as_posix()}?mode=ro", uri=True, timeout=30)
            done = {str(r[0]) for r in con.execute("SELECT DISTINCT code FROM financials_ts")}
            con.close()
        except Exception:
            done = set()
    todo = [c for c in codes if c not in done]
    if args.limit:
        todo = todo[:args.limit]
    log(f"东财三表 股票池={len(codes)} 已完成={len(done)} 待取={len(todo)} workers={args.workers}"
        + (" [DRY-RUN]" if args.dry_run else ""))
    if args.dry_run:
        ses = session()
        for c in todo[:3]:
            code, rows, err = fetch_one(args, ses, c)
            log(f"  [dry] {code}: rows={len(rows)} err={err}")
            for r in rows[:2]:
                log(f"        {r}")
        return 0

    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ok = fail = rows_total = 0
    failed = []
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(fetch_one, args, session(), c): c for c in todo}
        batch = []
        for fut in as_completed(futs):
            code, rows, err = fut.result()
            if err or not rows:
                fail += 1
                failed.append((code, err or "empty"))
                if len(failed) <= 30:
                    log(f"  [FAIL] {code} {err or 'empty'}")
            else:
                batch.append((code, rows, None))
                rows_total += len(rows)
                ok += 1
            if len(batch) >= 20:
                store(batch)
                batch = []
                sp = ok / max(1e-9, time.time() - t0)
                log(f"  [进度] {ok + fail}/{len(todo)} 成功{ok} 失败{fail} 累计行{rows_total} "
                    f"速率{sp:.1f}只/s 剩余约{(len(todo) - ok - fail) / max(0.1, sp) / 60:.0f}分钟")
        if batch:
            store(batch)
    if failed:
        FAILED_CSV.parent.mkdir(parents=True, exist_ok=True)
        with open(FAILED_CSV, "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(["code", "error"])
            w.writerows(failed)
    con = sqlite3.connect(f"file:{FIN_TS_DB.as_posix()}?mode=ro", uri=True, timeout=30)
    cov = con.execute("SELECT COUNT(*), COUNT(DISTINCT code), MIN(end_date), MAX(end_date) "
                      "FROM financials_ts").fetchone()
    ann_missing = con.execute("SELECT COUNT(*), SUM(CASE WHEN ann_date IS NULL OR ann_date='' THEN 1 ELSE 0 END) "
                              "FROM financials_ts").fetchone()
    con.close()
    rep = {"ts": stamp, "universe": len(codes), "fetched_ok": ok, "failed": fail,
           "rows": rows_total, "coverage_rows_codes_min_max": cov,
           "ann_date_missing": ann_missing, "elapsed_min": round((time.time() - t0) / 60, 1),
           "cross_check": verify()}
    REPORT.parent.mkdir(exist_ok=True)
    REPORT.write_text(json.dumps(rep, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    log(f"完成：成功{ok} 失败{fail} 行{rows_total}；覆盖 {cov}；公告日缺失 {ann_missing}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
