# -*- coding: utf-8 -*-
"""data/fetch_finance_em.py — ★R354 东财 datacenter 财报批量补拉（两个已死通道的替代源）

## 为什么要有这个脚本（R354 现场）
两个「补下载」通道长期跑不完、永远落 `still_running`，根因不是慢，而是**上游都死了**：
  · `data/fetch_quality.py`（baostock）→ `bs.login()` 返回 **10001011 黑名单用户**
  · `data/fetcher_finance.py`（akshare 同花顺）→ `'NoneType' object has no attribute 'string'`
    （`stock_finance_ths.py:34` 网页结构已变 / 被拦）
两条路都是「逐票一次 HTTP」，全量 5,898 只 ⇒ 40 分钟~5 小时，且一次挂住就静默不动。

## 本脚本怎么替代
东财 datacenter 的 `RPT_F10_FINANCE_MAINFINADATA`（主要财务指标）支持**按报告期批量**：
一次 `pageSize=500` 拿 500 只，全市场一期约 27 页 ⇒ **1~2 分钟**跑完一期，且字段直接就是
`quality` 表要的十列（口径见 `data/data_contract.py:323` unit_contract：roe/gp/np/负债率 = 百分数，
current_ratio / cfo_to_np / cfo_to_or = 倍率）。

    东财字段            → quality 列          → finance_report 列
    ROEJQ               → roe_avg (%)         → roe (/100)
    XSMLL               → gp_margin (%)
    XSJLL               → np_margin (%)
    LD                  → current_ratio
    ZCFZL               → liability_to_asset (%)
    NCO_NETPROFIT       → cfo_to_np
    JYXJLYYSR           → cfo_to_or
    NOTICE_DATE         → pub_date
    TOTALOPERATEREVE    → revenue（亿元）
    PARENTNETPROFIT     → net_profit（亿元）
    EPSJB               → eps
    （cum 差值自算）     → sq_net_profit / sq_net_yoy / sq_revenue / sq_rev_yoy

## ★R356 新增 `--table ts`：financials_ts（财务三表 PIT）也走东财批量
R356 现场：`finance_ts` 水位停在 **2026-06-30**，而东财 Q3（2026-09-30）已有 50 家披露；
旧通道 `data/backfill_finance_ts_em.py` 是**逐票**打法（5,578 只 × 3 表 ≈ 4.6 小时），
根本不适合日更。本脚本的 `ts` 模式走**按报告期全市场批量**：

    RPT_DMSK_FN_INCOME   → total_revenue   = TOTAL_OPERATE_INCOME
    RPT_DMSK_FN_INCOME   → n_income        = PARENT_NETPROFIT
    RPT_DMSK_FN_BALANCE  → total_hldr_eqy_exc_min_int = TOTAL_EQUITY
    RPT_DMSK_FN_BALANCE  → total_assets    = TOTAL_ASSETS
    RPT_DMSK_FN_CASHFLOW → net_cash_operate = NETCASH_OPERATE
    RPT_F10_FINANCE_MAINFINADATA → total_share = TOTAL_SHARE（**股**；DMSK 三表都没有股本字段）
    ann_date = 三表 NOTICE_DATE 的**最早**值（PIT 语义：最早公开可得那一版）

PIT 保护（与 `data/fetch_finance_bulk.py` 同一套规则）：库内没有 → 插入；新公告日**更早** →
覆盖（earlier_version）；公告日相同但值不同 → 覆盖并记台账（value_fix）；新公告日**更晚** →
**不覆盖**（保住最早可得版本，防重述前视），只记台账（restatement）。台账写
`finance_ts.db::financials_ts_revision`。

## 用法
    python data/fetch_finance_em.py                    # 最近 1 个已结束季度，两张表都写
    python data/fetch_finance_em.py --table quality    # 只写 quality
    python data/fetch_finance_em.py --table ts         # 只写 financials_ts（★R356）
    python data/fetch_finance_em.py --quarters-back 2  # 连上一季度一起刷
    python data/fetch_finance_em.py --dry-run          # 只打印将写入多少行，不落库

退出码：0 = 全部页成功；6 = 部分页失败（已写入的保留，重跑幂等覆盖）；7 = 一页也没成（先查网络）
"""
import argparse
import json
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from data.cache import CACHE_DIR  # noqa: E402
from data.finance_calc import expected_period, quarter_end_period  # noqa: E402

FIN_DB = CACHE_DIR / "finance.db"
QD_DB = CACHE_DIR / "finance_quality.db"
TS_DB = CACHE_DIR / "finance_ts.db"
LOG_DIR = BASE / "logs"

API = "https://datacenter-web.eastmoney.com/api/data/v1/get"
REPORT = "RPT_F10_FINANCE_MAINFINADATA"
COLS = ("SECURITY_CODE,SECURITY_NAME_ABBR,REPORT_DATE,NOTICE_DATE,ROEJQ,XSMLL,XSJLL,LD,ZCFZL,"
        "NCO_NETPROFIT,JYXJLYYSR,EPSJB,TOTALOPERATEREVE,PARENTNETPROFIT")
HDR = {"User-Agent": "Mozilla/5.0", "Referer": "https://data.eastmoney.com/"}
PAGE_SIZE = 500

# ★R356：financials_ts 的三个批量报表（字段名已实测，见模块 docstring）
TS_INCOME = ("RPT_DMSK_FN_INCOME",
             "SECURITY_CODE,REPORT_DATE,NOTICE_DATE,TOTAL_OPERATE_INCOME,PARENT_NETPROFIT")
TS_BALANCE = ("RPT_DMSK_FN_BALANCE",
              "SECURITY_CODE,REPORT_DATE,NOTICE_DATE,TOTAL_EQUITY,TOTAL_ASSETS")
TS_CASHFLOW = ("RPT_DMSK_FN_CASHFLOW",
               "SECURITY_CODE,REPORT_DATE,NOTICE_DATE,NETCASH_OPERATE")
TS_SHARE = ("RPT_F10_FINANCE_MAINFINADATA",
            "SECURITY_CODE,REPORT_DATE,NOTICE_DATE,TOTAL_SHARE")
TS_DDL = """CREATE TABLE IF NOT EXISTS financials_ts (
    code TEXT, end_date TEXT, ann_date TEXT,
    total_revenue REAL, n_income REAL,
    total_hldr_eqy_exc_min_int REAL, total_share REAL,
    source TEXT, total_assets REAL, net_cash_operate REAL,
    "ann_date_source" TEXT, "available_at" TEXT, "source_published_at" TEXT,
    "observed_at" TEXT, "revision_id" TEXT, PRIMARY KEY (code, end_date))"""
TS_REV_DDL = """CREATE TABLE IF NOT EXISTS financials_ts_revision (
    code TEXT NOT NULL, end_date TEXT NOT NULL, notice_date TEXT NOT NULL,
    prev_ann_date TEXT, revision_kind TEXT,
    prev_total_revenue REAL, prev_n_income REAL,
    new_total_revenue REAL, new_n_income REAL,
    revenue_changed INTEGER, n_income_changed INTEGER,
    source TEXT, observed_at TEXT,
    PRIMARY KEY (code, end_date, notice_date))"""


def log(msg):
    line = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
    print(line, flush=True)
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with open(LOG_DIR / "fetch_finance_em.log", "a", encoding="utf-8") as f:
            f.write("[" + time.strftime("%Y-%m-%d ") + line[1:] + "\n")
    except OSError:
        pass


# ---------------------------------------------------------------- 归一/映射
def norm_code(code):
    """'000001' → ('000001', '000001.SZ')；非 A 股（B 股/基金等）→ None。

    quality 表用带后缀 code（000001.SZ），finance_report 用裸 6 位 —— 两张表都要。
    """
    c = str(code or "").strip()
    if len(c) != 6 or not c.isdigit() or c[0] not in "03648":
        return None
    if c[0] == "6":
        return c, c + ".SH"
    if c[0] in "03":
        return c, c + ".SZ"
    return c, c + ".BJ"


def _f(v):
    try:
        return float(v) if v is not None and v != "" else None
    except (TypeError, ValueError):
        return None


def load_universe():
    """已入库票池（裸 6 位）。

    东财一期返回 1.3 万行，比 A 股多出**新三板**（4/8 开头，与北交所同前缀）。
    这里定口径：0/3/6 开头（主板/创业板/科创板）一律放行（新上市的自动进来）；
    4/8 开头只在**库内已有**时放行（保住北交所连续性，不把新三板灌进财务表）。
    """
    have = set()
    for db, tbl in ((FIN_DB, "finance_report"), (QD_DB, "quality")):
        if not db.exists():
            continue
        con = sqlite3.connect(str(db))
        try:
            for (c,) in con.execute("SELECT DISTINCT code FROM %s" % tbl):
                have.add(str(c).split(".")[0])
        except sqlite3.Error:
            pass
        finally:
            con.close()
    return have


def keep_code(bare, have):
    """是否把这只票写进财务表（口径见 load_universe）。"""
    return bare[:1] in "036" or bare in have


def _d(v):
    """'2026-06-30 00:00:00' → '2026-06-30'"""
    s = str(v or "")[:10]
    return s if len(s) == 10 else ""


def quality_row(r):
    """东财一行 → quality 表一行（百分数口径，见 data_contract.py unit_contract）。

    ★code 用**裸 6 位**：仓内约定 finance.db / finance_quality.db 都存 6 位
      （`factors/ext_fundamental_factors.py:109`「finance.db / finance_quality.db 用 6 位代码，
       行情面板用 000001.SZ 式 → 建映射回填全码」）。写带后缀会造成同一票同期双行。
    """
    nc = norm_code(r.get("SECURITY_CODE"))
    if not nc:
        return None
    bare, _cf = nc
    period = _d(r.get("REPORT_DATE"))
    if not period:
        return None
    return (bare, period, _f(r.get("ROEJQ")), _f(r.get("XSMLL")), _f(r.get("XSJLL")),
            _f(r.get("LD")), _f(r.get("ZCFZL")), _f(r.get("NCO_NETPROFIT")),
            _f(r.get("JYXJLYYSR")), _d(r.get("NOTICE_DATE")))


def report_row(r):
    """东财一行 → finance_report 累积值部分（sq_* 稍后按库内累积值自算）。

    单位：东财是元 → 表里用**亿元**（与历史 akshare 行一致：600519 2026H1 net=445.17）。
    """
    nc = norm_code(r.get("SECURITY_CODE"))
    if not nc:
        return None
    bare, _cf = nc
    period = _d(r.get("REPORT_DATE"))
    if not period:
        return None
    net = _f(r.get("PARENTNETPROFIT"))
    rev = _f(r.get("TOTALOPERATEREVE"))
    eps = _f(r.get("EPSJB"))
    roe = _f(r.get("ROEJQ"))
    return (bare, period,
            None if net is None else round(net / 1e8, 2),
            None if rev is None else round(rev / 1e8, 2),
            None, None, None, None,
            eps, None if roe is None else round(roe / 100.0, 6),
            "eastmoney")


# ---------------------------------------------------------------- 网络
def em_get(flt, page, report=REPORT, columns=COLS):
    """拉一页。`report`/`columns` 可换（★R356：financials_ts 用三张 RPT_DMSK_FN_* 批量表）。"""
    q = {"reportName": report, "columns": columns, "filter": flt,
         "pageNumber": page, "pageSize": PAGE_SIZE,
         "sortColumns": "SECURITY_CODE" if report == REPORT else "", "sortTypes": 1}
    url = API + "?" + urllib.parse.urlencode(q)
    last = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers=HDR)
            with urllib.request.urlopen(req, timeout=30) as resp:
                j = json.loads(resp.read().decode("utf-8"))
            if not j.get("success"):
                raise RuntimeError("东财返回 success=False: %s" % j.get("message"))
            return j.get("result") or {}
        except Exception as exc:  # noqa: BLE001
            last = exc
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(str(last)[:160])


# ---------------------------------------------------------------- 单季自算
def _prev_period(period):
    """'2026-06-30' → (上一季 '2026-03-31', 上年同季 '2025-06-30')"""
    y, m = int(period[:4]), int(period[5:7])
    q = (m - 1) // 3 + 1
    prev = quarter_end_period(y, q - 1) if q > 1 else None
    return prev, quarter_end_period(y - 1, q)


def fill_single_quarter(con, bare, period):
    """用库内累积值自算单季值写回（Q1 单季 = 累积；其余 = 本期累积 − 上季累积）。"""
    prev, yoy = _prev_period(period)
    rows = {p: (n, r) for p, n, r in con.execute(
        "SELECT period, net_profit, revenue FROM finance_report WHERE code=? AND period IN (?,?,?)",
        (bare, period, prev or "", yoy))}
    cur = rows.get(period)
    if not cur:
        return
    net, rev = cur
    pn, pr = rows.get(prev, (None, None)) if prev else (None, None)
    yn, yr = rows.get(yoy, (None, None))

    def sq(cum, prev_cum, is_q1=False):
        """单季 = 累计 − 上季累计。

        ★R685 修：原实现 `if prev_cum is None: return cum` —— 对 **Q2/Q3/Q4** 这意味着
        「缺上季累计时，把**本期累计**当成单季」，会**静默放大**该季（例：缺 H1 时把 9M 累计写成 Q3 单季）。
        正确语义：**Q1 单季 = 累计**（无需上季）；**Q2+ 缺上季累计 ⇒ 不可知 ⇒ None（不猜）**。
        实测背景：`finance_report` 里 39,927 行「有累计无单季」正是"缺中间期累计"的结构性缺口（可补 0 行），
        这条 fallback 只会在**新写入**时把这类行污染成"看起来有单季"。
        """
        if cum is None:
            return None
        if prev_cum is None:
            return cum if is_q1 else None
        try:
            return round(cum - prev_cum, 2)
        except TypeError:
            return None

    def yoy_of(sq_cur, sq_base):
        if sq_cur is None or sq_base in (None, 0):
            return None
        try:
            return sq_cur / sq_base - 1
        except ZeroDivisionError:
            return None

    _is_q1 = prev is None                      # ★R685：Q1 没有"上季"，单季即累计
    sq_net, sq_rev = sq(net, pn, _is_q1), sq(rev, pr, _is_q1)
    # 上年同季的单季值：它的上一季也要从库里取，才能得到真正的"单季基数"
    yprev, _ = _prev_period(yoy) if yoy else (None, None)
    yn_prev, yr_prev = (None, None)
    if yprev:
        r2 = con.execute("SELECT net_profit, revenue FROM finance_report WHERE code=? AND period=?",
                         (bare, yprev)).fetchone()
        if r2:
            yn_prev, yr_prev = r2
    sq_net_base, sq_rev_base = sq(yn, yn_prev), sq(yr, yr_prev)
    con.execute(
        "UPDATE finance_report SET sq_net_profit=?, sq_net_yoy=?, sq_revenue=?, sq_rev_yoy=? "
        "WHERE code=? AND period=?",
        (sq_net, yoy_of(sq_net, sq_net_base), sq_rev, yoy_of(sq_rev, sq_rev_base), bare, period))


# ---------------------------------------------------------------- financials_ts（★R356）
def _em_all(report, columns, period, max_pages=None):
    """按报告期把一张批量报表的所有页拉完，返回 list[dict]。"""
    flt = "(REPORT_DATE='%s')" % period
    first = em_get(flt, 1, report=report, columns=columns)
    pages = int(first.get("pages") or 1)
    if max_pages:
        pages = min(pages, int(max_pages))
    rows = list(first.get("data") or [])
    for page in range(2, pages + 1):
        try:
            rows.extend((em_get(flt, page, report=report, columns=columns)).get("data") or [])
        except Exception as exc:  # noqa: BLE001
            log("  %s 第 %d/%d 页失败：%s" % (report, page, pages, str(exc)[:100]))
    return rows


def _index_by_code(rows):
    out = {}
    for r in rows:
        nc = norm_code(r.get("SECURITY_CODE"))
        if nc:
            out[nc[0]] = r
    return out


def ts_merge(period, income, balance, cashflow, share):
    """四张表按裸 code 合并 → financials_ts 行（单位=元；total_share=股）。

    返回 [(code 带后缀, end_date, ann_date, revenue, n_income, equity, total_share,
           total_assets, net_cash_operate)]；ann_date = 四表 NOTICE_DATE 的**最早**值（PIT）。
    """
    inc, bal = _index_by_code(income), _index_by_code(balance)
    cfl, shr = _index_by_code(cashflow), _index_by_code(share)
    out = []
    for bare in set(inc) | set(bal) | set(cfl):
        nc = norm_code(bare)
        if not nc:
            continue
        _bare, full = nc
        i, b, c = inc.get(bare) or {}, bal.get(bare) or {}, cfl.get(bare) or {}
        s = shr.get(bare) or {}
        notices = [_d(x.get("NOTICE_DATE")) for x in (i, b, c, s)]
        notices = [x for x in notices if x]
        out.append((full, period, min(notices) if notices else "",
                    _f(i.get("TOTAL_OPERATE_INCOME")), _f(i.get("PARENT_NETPROFIT")),
                    _f(b.get("TOTAL_EQUITY")), _f(s.get("TOTAL_SHARE")),
                    _f(b.get("TOTAL_ASSETS")), _f(c.get("NETCASH_OPERATE"))))
    return out


def ts_upsert(con, row, observed_at, observed_date):
    """PIT 保护写入一行（规则见模块 docstring）。返回 insert/update/skip/ledger_only。"""
    code, end_date, ann, rev, net, eqy, share, assets, cfo = row
    old = con.execute(
        "SELECT ann_date, total_revenue, n_income FROM financials_ts WHERE code=? AND end_date=?",
        (code, end_date)).fetchone()
    if not old:
        con.execute(
            "INSERT INTO financials_ts (code, end_date, ann_date, total_revenue, n_income,"
            " total_hldr_eqy_exc_min_int, total_share, source, total_assets, net_cash_operate,"
            " ann_date_source, available_at, source_published_at, observed_at, revision_id)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (code, end_date, ann, rev, net, eqy, share, "eastmoney", assets, cfo,
             "announcement_direct" if ann else None, ann or None, ann or None,
             observed_at, None))
        return "insert"
    old_ann, old_rev, old_net = old
    old_ann = old_ann or ""
    rev_ch = 1 if (rev is not None and old_rev is not None and abs(rev - old_rev) > 1e-6) else 0
    net_ch = 1 if (net is not None and old_net is not None and abs(net - old_net) > 1e-6) else 0
    kind, action = None, "skip"
    if ann and (not old_ann or ann < old_ann):
        action, kind = "update", "earlier_version"
    elif ann and ann == old_ann and (rev_ch or net_ch):
        action, kind = "update", "value_fix"
    elif ann and old_ann and ann > old_ann:
        action, kind = "ledger_only", "restatement"      # 保住最早可得版本，防重述前视
    if action == "update":
        con.execute(
            "UPDATE financials_ts SET ann_date=?, total_revenue=?, n_income=?,"
            " total_hldr_eqy_exc_min_int=?, total_share=?, total_assets=?, net_cash_operate=?,"
            " source='eastmoney', ann_date_source='announcement_direct', available_at=?,"
            " source_published_at=?, observed_at=?, revision_id=?"
            " WHERE code=? AND end_date=?",
            (ann, rev, net, eqy, share, assets, cfo, ann or None, ann or None,
             observed_at, "%s#%s" % (ann, observed_date), code, end_date))
    if kind:
        con.execute(
            "INSERT OR REPLACE INTO financials_ts_revision (code, end_date, notice_date,"
            " prev_ann_date, revision_kind, prev_total_revenue, prev_n_income,"
            " new_total_revenue, new_n_income, revenue_changed, n_income_changed,"
            " source, observed_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (code, end_date, ann or old_ann, old_ann or None, kind, old_rev, old_net,
             rev, net, rev_ch, net_ch, "eastmoney", observed_at))
    return action


def fetch_period_ts(con, period, dry_run=False, max_pages=None, have=None):
    """拉一个报告期写 financials_ts（三表 + 股本）。返回统计 dict。"""
    have = have or set()
    log("期次 %s：拉三表 + 股本（东财批量）%s"
        % (period, "（dry-run 只统计）" if dry_run else ""))
    parts, n_fail = {}, 0
    for name, (rep, cols) in (("income", TS_INCOME), ("balance", TS_BALANCE),
                              ("cashflow", TS_CASHFLOW), ("share", TS_SHARE)):
        try:
            parts[name] = _em_all(rep, cols, period, max_pages)
        except Exception as exc:  # noqa: BLE001
            n_fail += 1
            parts[name] = []
            log("  %s 失败：%s" % (rep, str(exc)[:120]))
        else:
            log("  %-9s %d 行" % (name, len(parts[name])))
    rows = ts_merge(period, parts["income"], parts["balance"], parts["cashflow"], parts["share"])
    rows = [r for r in rows if keep_code(r[0].split(".")[0], have)]
    if dry_run or not rows:
        return {"period": period, "n_ts": len(rows), "n_fail": n_fail,
                "insert": 0, "update": 0, "skip": 0, "restatement": 0}
    observed_at = time.strftime("%Y-%m-%d %H:%M:%S")
    observed_date = observed_at[:10]
    cnt = {"insert": 0, "update": 0, "skip": 0, "ledger_only": 0}
    for r in rows:
        try:
            cnt[ts_upsert(con, r, observed_at, observed_date)] += 1
        except sqlite3.Error as exc:
            n_fail += 1
            log("  写入失败 %s %s: %s" % (r[0], r[1], str(exc)[:100]))
    con.commit()
    return {"period": period, "n_ts": len(rows), "n_fail": n_fail,
            "insert": cnt["insert"], "update": cnt["update"], "skip": cnt["skip"],
            "restatement": cnt["ledger_only"]}


# ---------------------------------------------------------------- 主流程
def fetch_period(con_fin, con_q, period, table="both", dry_run=False, max_pages=None, have=None):
    """拉一个报告期，写两张表。返回统计 dict。"""
    have = have or set()
    flt = "(REPORT_DATE='%s')" % period
    first = em_get(flt, 1) if not dry_run else em_get(flt, 1)
    pages = int(first.get("pages") or 1)
    total = int(first.get("count") or 0)
    if max_pages:
        pages = min(pages, int(max_pages))
    log("期次 %s：东财 %d 行 / %d 页%s" % (period, total, pages, "（dry-run 只统计）" if dry_run else ""))
    n_q = n_r = n_fail = 0
    codes_written = []
    for page in range(1, pages + 1):
        try:
            res = first if page == 1 else em_get(flt, page)
        except Exception as exc:  # noqa: BLE001
            n_fail += 1
            log("  第 %d/%d 页失败：%s" % (page, pages, str(exc)[:120]))
            continue
        data = res.get("data") or []
        if table in ("both", "quality"):
            qrows = [q for q in (quality_row(r) for r in data)
                     if q and keep_code(str(q[0]).split(".")[0], have)]
            if qrows and not dry_run:
                con_q.executemany(
                    "INSERT OR REPLACE INTO quality VALUES (?,?,?,?,?,?,?,?,?,?)", qrows)
                con_q.commit()
            n_q += len(qrows)
        if table in ("both", "report"):
            rrows = [x for x in (report_row(r) for r in data) if x and keep_code(x[0], have)]
            if rrows and not dry_run:
                con_fin.executemany(
                    "INSERT OR REPLACE INTO finance_report VALUES (?,?,?,?,?,?,?,?,?,?,?)", rrows)
                con_fin.commit()
                codes_written.extend([x[0] for x in rrows])
            n_r += len(rrows)
        if page % 10 == 0:
            log("  进度 %d/%d 页" % (page, pages))
    # 单季值自算（必须在累积值全部入库之后，否则 prev 期还没写进来）
    if table in ("both", "report") and not dry_run and codes_written:
        for bare in dict.fromkeys(codes_written):
            fill_single_quarter(con_fin, bare, period)
        con_fin.commit()
    return {"period": period, "pages": pages, "n_quality": n_q, "n_report": n_r, "n_fail": n_fail}


def _run_ts(periods, args):
    """`--table ts` 的独立流程：只写 finance_ts.db（含 PIT 台账）。"""
    if not TS_DB.exists():
        log("✗ 缺 %s（先跑一次 data/backfill_finance_ts_em.py 建库）" % TS_DB)
        return 7
    con = sqlite3.connect(str(TS_DB), timeout=60)
    con.execute(TS_DDL)
    con.execute(TS_REV_DDL)
    con.commit()
    stats, had_ok, n_fail_all = [], False, 0
    have = load_universe()
    log("票池：库内已有 %d 只（0/3/6 开头一律放行，4/8 开头仅库内已有才写）" % len(have))
    for p in periods:
        try:
            st = fetch_period_ts(con, p, args.dry_run, args.max_pages, have)
        except Exception as exc:  # noqa: BLE001
            log("期次 %s 整期失败：%s" % (p, str(exc)[:160]))
            stats.append({"period": p, "error": str(exc)[:160]})
            n_fail_all += 1
            continue
        stats.append(st)
        n_fail_all += int(st.get("n_fail") or 0)
        if st.get("n_ts"):
            had_ok = True
    for st in stats:
        if "error" in st:
            log("  %s ✗ %s" % (st["period"], st["error"]))
        else:
            log("  %s ✓ financials_ts %d 行（新增 %d / 覆盖 %d / 未变 %d / 重述台账 %d）｜失败 %d"
                % (st["period"], st["n_ts"], st["insert"], st["update"], st["skip"],
                   st["restatement"], st["n_fail"]))
    if not args.dry_run:
        n1 = con.execute("SELECT COUNT(*) FROM financials_ts").fetchone()[0]
        mx = con.execute("SELECT MAX(end_date) FROM financials_ts").fetchone()[0]
        n2 = con.execute("SELECT COUNT(*) FROM financials_ts_revision").fetchone()[0]
        log("库内：financials_ts %d 行（最新期 %s）｜revision 台账 %d 行" % (n1, mx, n2))
    con.close()
    if n_fail_all and not had_ok:
        log("✗ 一行也没写成功 ⇒ 退出码 7（先查网络 / 东财接口）")
        return 7
    if n_fail_all:
        log("◐ 部分页/期次失败 ⇒ 退出码 6（已写入的保留，重跑幂等覆盖）")
        return 6
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--table", choices=["both", "report", "quality", "ts"], default="both")
    ap.add_argument("--quarters-back", type=int, default=1, help="从最近已结束季度往回拉几期（默认 1）")
    ap.add_argument("--periods", default=None, help="逗号分隔指定报告期（如 2026-06-30,2026-03-31）")
    ap.add_argument("--include-running-quarter", action="store_true",
                    help="把进行中的季度也拉（季报陆续披露时用）")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--max-pages", type=int, default=None)
    args = ap.parse_args()

    if args.periods:
        periods = [p.strip() for p in args.periods.split(",") if p.strip()]
    else:
        end = expected_period(include_running=args.include_running_quarter)
        y, m = int(end[:4]), int(end[5:7])
        q = (m - 1) // 3 + 1
        periods = [quarter_end_period(y, q - i) for i in range(max(1, args.quarters_back))]
        periods = [p for p in periods if p]
    log("待拉期次：%s｜表：%s｜落库：%s" % (", ".join(periods), args.table, "否(dry-run)" if args.dry_run else "是"))

    # ★R356：ts 模式只碰 finance_ts.db，不建/不动 finance.db 与 finance_quality.db
    if args.table == "ts":
        return _run_ts(periods, args)

    con_fin = sqlite3.connect(str(FIN_DB))
    con_q = sqlite3.connect(str(QD_DB))
    con_fin.execute("""CREATE TABLE IF NOT EXISTS finance_report (
        code TEXT, period TEXT, net_profit REAL, revenue REAL,
        sq_net_profit REAL, sq_net_yoy REAL, sq_revenue REAL, sq_rev_yoy REAL,
        eps REAL, roe REAL, source TEXT, PRIMARY KEY (code, period))""")
    con_q.execute("""CREATE TABLE IF NOT EXISTS quality (
        code TEXT, period TEXT, roe_avg REAL, gp_margin REAL, np_margin REAL,
        current_ratio REAL, liability_to_asset REAL, cfo_to_np REAL, cfo_to_or REAL,
        pub_date TEXT, PRIMARY KEY(code, period))""")
    con_fin.commit()
    con_q.commit()

    stats, had_ok = [], False
    have = load_universe()
    log("票池：库内已有 %d 只（0/3/6 开头一律放行，4/8 开头仅库内已有才写）" % len(have))
    for p in periods:
        try:
            st = fetch_period(con_fin, con_q, p, args.table, args.dry_run, args.max_pages, have)
        except Exception as exc:  # noqa: BLE001
            log("期次 %s 整期失败：%s" % (p, str(exc)[:160]))
            stats.append({"period": p, "error": str(exc)[:160]})
            continue
        stats.append(st)
        if st.get("n_quality") or st.get("n_report"):
            had_ok = True

    for st in stats:
        if "error" in st:
            log("  %s ✗ %s" % (st["period"], st["error"]))
        else:
            log("  %s ✓ 页 %d｜quality %d 行｜finance_report %d 行｜失败页 %d"
                % (st["period"], st["pages"], st["n_quality"], st["n_report"], st["n_fail"]))
    if not args.dry_run:
        nq = con_q.execute("SELECT COUNT(*) FROM quality").fetchone()[0]
        nr = con_fin.execute("SELECT COUNT(*) FROM finance_report").fetchone()[0]
        log("库内：quality %d 行｜finance_report %d 行" % (nq, nr))
    con_fin.close()
    con_q.close()

    fails = sum(1 for st in stats if st.get("n_fail") or "error" in st)
    if fails and not had_ok:
        log("✗ 一页也没成 ⇒ 退出码 7（先查网络 / 东财接口）")
        return 7
    if fails:
        log("◐ 部分期次/页失败 ⇒ 退出码 6（已写入的保留，重跑幂等覆盖）")
        return 6
    return 0


if __name__ == "__main__":
    sys.exit(main())
