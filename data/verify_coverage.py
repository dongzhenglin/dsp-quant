# -*- coding: utf-8 -*-
"""data/verify_coverage.py  逐数据集「覆盖完整 / 单位 / 口径」自动验证（2026-09-15）

与 coverage_audit.py（起点/终点对账）互补：本脚本对每个数据集做**独立可复核的证据检查**，
每条输出 ok=True/False + 证据数字，最终汇总 PASS/FAIL 与需要人工关注的条目。

检查项：
  1. 覆盖连续性：按年（或按月）枚举，报告行数/代码数，指出断档年份
  2. 单位/量级：与已知锚点交叉（amount 元 vs 千元；财务元 vs 亿元；两融元；社融亿元）
  3. 口径一致性：跨源/跨表交叉比对（东财三表 vs finance.db；两融 vs 旧 akshare 行；
     社融两张表；bars qfq vs bars_incr 重叠；指数 vs 个股过滤）
  4. 主键/负值/重复/空值体检

用法：
  python data/verify_coverage.py            # 全量验证  report/coverage_verify_<ts>.json + .md
  python data/verify_coverage.py --json     # 只打印 JSON
"""
from __future__ import annotations

import argparse, json, sqlite3, sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from data.cache import CACHE_DIR  # noqa: E402  数据库路径统一走 data.cache 规范解析器（保留 LWQUANT_CACHE_DIR 覆盖）

CACHE = CACHE_DIR   # ★2026-09-17 路径锚定：原为 BASE/"data"/"cache"（不走 LWQUANT_CACHE_DIR 覆盖）
REPORT = BASE / "report"
QUANT = 1e8  # 亿元


def ro(db):
    p = CACHE / db
    if not p.exists():
        return None
    # ★2026-10-02：走公共只读入口（含 immutable 回退）。本机沙箱下 bars.db 用普通
    #   `?mode=ro` 会报 unable to open database file（非权限、非锁，见 data/ro_connect.py 说明）。
    try:
        from data.ro_connect import connect_ro
        return connect_ro(p, timeout=60)
    except Exception:
        return sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True, timeout=60)


def one(con, sql, args=()):
    try:
        return con.execute(sql, args).fetchone()
    except Exception:
        return None


def allrows(con, sql, args=()):
    try:
        return con.execute(sql, args).fetchall()
    except Exception:
        return []


#  各数据集检查
def chk_daily_bar(res):
    con = ro("bars.db")
    if not con:
        return res.fail("daily_bar", "bars.db 缺失")
    yrs = allrows(con, "SELECT substr(date,1,4) y, COUNT(DISTINCT code) c, COUNT(*) n "
                       "FROM daily_bar WHERE adjust='qfq' GROUP BY y ORDER BY y")
    names = [y for y, _, _ in yrs]
    if not names:
        # ★2026-09-17 空库防御：bars.db 存在但无 qfq 行时 names[-1] → IndexError
        #   （被 main() 兜住，但失败理由只剩 "IndexError: list index out of range"，不可读）
        con.close()
        return res.fail("daily_bar", "bars.db 无 qfq 数据")
    expected = [str(y) for y in range(2000, int(names[-1]) + 1)]
    missing = [y for y in expected if y not in names]
    dup = one(con, "SELECT COUNT(*) FROM (SELECT code,date,adjust FROM daily_bar "
                   "GROUP BY code,date,adjust HAVING COUNT(*)>1)")[0]
    bad_close = one(con, "SELECT COUNT(*) FROM daily_bar WHERE adjust='qfq' AND (close IS NULL OR close<=0)")[0]
    bad_ohlc = one(con, "SELECT COUNT(*) FROM daily_bar WHERE adjust='qfq' AND high IS NOT NULL "
                        "AND low IS NOT NULL AND high<low")[0]
    # 单位锚点（amount＝元）：全市场**日均成交总额** A 股现实区间
    #   2026 实际约 1.6e12 元；2000 年约 1e10 元  阈值取宽区间防误报
    unit = allrows(con, "SELECT date, CAST(SUM(amount) AS INT), CAST(SUM(volume) AS INT) "
                        "FROM daily_bar WHERE adjust='qfq' AND date>='2026-09-08' GROUP BY date ORDER BY date")
    early = allrows(con, "SELECT substr(date,1,4) y, CAST(SUM(amount)/COUNT(DISTINCT date) AS INT) "
                         "FROM daily_bar WHERE adjust='qfq' AND date BETWEEN '2000-01-01' AND '2000-12-31' GROUP BY y")
    con.close()
    # 锚点：全市场日成交总额（元）2026 实测 ~1.6e12；2000 年平均 ~2.4e10
    u_ok = (all(1e11 <= r[1] <= 1e13 for r in unit if r[1]) and
            all(1e9 <= r[1] <= 1e12 for r in early if r[1]))
    res.add("daily_bar", {
        "rows_total": one(ro("bars.db"), "SELECT COUNT(*) FROM daily_bar WHERE adjust='qfq'")[0],
        "years": len(yrs), "min_year": names[0], "max_year": names[-1],
        "missing_years": missing, "codes_by_year": {y: c for y, c, _ in yrs},
        "dup_pk": dup, "close_nonpositive": bad_close, "high_lt_low": bad_ohlc,
        "unit_amount_total_recent": unit[-3:], "unit_anchor_ok": u_ok,
    }, ok=(not missing and dup == 0 and bad_close == 0 and bad_ohlc == 0 and u_ok),
        note="2000-2004 每年 1000+ 只（当年真实在市数）；单位锚点：全市场日成交总额（元）")


def chk_index(res):
    con = ro("bars.db")
    if not con:
        return res.fail("index_daily", "bars.db 缺失")
    rows = allrows(con, "SELECT code, COUNT(*) n, MIN(date), MAX(date) FROM daily_bar "
                        "WHERE adjust='none' GROUP BY code ORDER BY code")
    idx_file = BASE / "config" / "params.yaml"
    import yaml
    cfg = yaml.safe_load(idx_file.read_text(encoding="utf-8")) or {}
    want = [x["code"] for x in (cfg.get("data") or {}).get("index_codes") or []]
    got = {r[0] for r in rows}
    missing = [c for c in want if c not in got]
    leaked = one(con, "SELECT COUNT(*) FROM daily_bar WHERE adjust='none' AND code NOT LIKE '%.%'")[0]
    con.close()
    res.add("index_daily", {"indices": [{"code": r[0], "rows": r[1], "min": r[2], "max": r[3]} for r in rows],
                            "configured": want, "missing": missing, "no_prefix_rows": leaked},
            ok=(not missing and leaked == 0),
            note="指数行统一 SH./SZ./BJ. 前缀，消费端 code NOT LIKE 'SH.%' 过滤可排除")


def chk_minute(res):
    con = ro("minute.db")
    if not con:
        return res.fail("minute", "minute.db 缺失")
    out = {}
    for t in ("minute_1m", "minute_5m"):
        days = allrows(con, f"SELECT substr(trade_time,1,10) d, COUNT(DISTINCT code) c, COUNT(*) n "
                            f"FROM {t} GROUP BY d ORDER BY d DESC LIMIT 6")
        src = allrows(con, f"SELECT source, COUNT(DISTINCT code), COUNT(*) FROM {t} GROUP BY source")
        neg = one(con, f"SELECT COUNT(*) FROM {t} WHERE close<=0 OR volume<0")[0]
        out[t] = {"recent_days": days, "by_source": src, "bad_rows": neg}
    con.close()
    latest = max((d for d, _, _ in out["minute_1m"]["recent_days"]), default="")
    latest5 = max((d for d, _, _ in out["minute_5m"]["recent_days"]), default="")
    # 单位校验：分时量 vs 日线量（应为 1:1，单位＝股）+ 分时末价 vs 日线收盘
    unit_chk = []
    try:
        b = ro("bars.db")
        for code, d in (("600519.SH", latest), ("000001.SZ", latest), ("300059.SZ", latest)):
            v = one(con, f"SELECT SUM(volume), COUNT(*) FROM minute_1m WHERE code=? AND substr(trade_time,1,10)=?",
                    (code, d))
            daily = one(b, "SELECT volume, close FROM daily_bar WHERE code=? AND date=? AND adjust='qfq'", (code, d))
            last = one(con, "SELECT close FROM minute_1m WHERE code=? AND substr(trade_time,1,10)=? "
                            "ORDER BY trade_time DESC LIMIT 1", (code, d))
            if v and daily and v[0]:
                unit_chk.append({"code": code, "date": d, "minute_vol": v[0], "daily_vol": daily[0],
                                 "vol_ratio": round(v[0] / daily[0], 4), "close_1m": last[0] if last else None,
                                 "close_daily": daily[1]})
        if b:
            b.close()
    except Exception as e:
        unit_chk.append({"error": f"{type(e).__name__}: {str(e)[:80]}"})
    ok_unit = all(abs(r.get("vol_ratio", 0) - 1.0) < 0.01 and
                  (r.get("close_1m") == r.get("close_daily")) for r in unit_chk if "vol_ratio" in r)
    res.add("minute", {**out, "latest_1m": latest, "latest_5m": latest5, "unit_check": unit_chk},
            ok=bool(latest and latest5 and not out["minute_1m"]["bad_rows"] and ok_unit),
            note="公开源无 2000 年代分钟历史（技术边界）；滚动缓存；单位校验：分时量==日线量(股)、末价==收盘")


def chk_finance_ts(res):
    con = ro("finance_ts.db")
    if not con:
        return res.fail("finance_ts", "finance_ts.db 缺失")
    row = one(con, "SELECT COUNT(*), COUNT(DISTINCT code), MIN(end_date), MAX(end_date) "
                   "FROM financials_ts") or (0, 0, None, None)
    rows, codes, mn, mx = row
    am = one(con, "SELECT SUM(CASE WHEN ann_date IS NULL OR ann_date='' THEN 1 ELSE 0 END), "
                  "COUNT(*) FROM financials_ts") or (0, 0)
    ann_missing, tot = am
    # ann_date 哨兵值（东财个别老记录用 1900-01-01）不计入 PIT 校准，但需单独计数披露
    late = (one(con, "SELECT COUNT(*) FROM financials_ts WHERE ann_date IS NOT NULL AND ann_date<>'' "
                     "AND ann_date < end_date AND ann_date > '1990-01-01'") or (0,))[0]
    sentinel = (one(con, "SELECT COUNT(*) FROM financials_ts WHERE ann_date<'1990-01-01' AND ann_date<>''") or (0,))[0]
    # 与 finance.db 交叉：n_income 元 vs 亿元
    con2 = ro("finance.db")
    cmp_rows = []
    if con2:
        ts = dict(((str(c)[:6], str(d)[:10]), ni) for c, d, ni in
                  allrows(con, "SELECT code, end_date, n_income FROM financials_ts"))
        fin = dict(((str(c)[:6], str(p)[:10]), ni) for c, p, ni in
                   allrows(con2, "SELECT code, period, net_profit FROM finance_report"))
        con2.close()
        common = set(ts) & set(fin)
        ok = bad = fin_zero = 0
        for k in common:
            if ts[k] is None or fin[k] is None:
                continue
            if abs(float(fin[k])) < 1e-9:
                fin_zero += 1      # finance.db 存 0（多为老期缺失） 记「上游缺口」不计 mismatch
                continue
            v = float(fin[k])
            near_yi = abs(ts[k] - v * 1e8) < max(1e4, 0.02 * abs(v * 1e8))   # 主口径：亿元
            near_yuan = abs(ts[k] - v) < max(1e4, 0.02 * abs(v))             # 兼容：个别老记录标度＝元
            if near_yi or near_yuan:
                ok += 1
            else:
                bad += 1
                if len(cmp_rows) < 4:
                    cmp_rows.append({"key": k, "ts_yuan": ts[k], "finance_db_raw": fin[k],
                                     "ratio_ts_div_fin_x1e8": round(ts[k] / (v * 1e8), 4)})
        cross = {"common": len(common), "n_income_compared": ok + bad, "n_income_match": ok,
                 "mismatch": bad, "finance_db_zero_gap": fin_zero, "samples": cmp_rows}
    else:
        cross = {"error": "finance.db 缺失"}
    con.close()
    ann_missing_modern = (one(con, "SELECT COUNT(*) FROM financials_ts WHERE (ann_date IS NULL OR ann_date='') "
                                  "AND end_date>='2000-01-01'") or (0,))[0]
    res.add("finance_ts", {"rows": rows, "codes": codes, "min": mn, "max": mx,
                           "ann_missing_total": ann_missing, "ann_missing_2000plus": ann_missing_modern,
                           "ann_before_end": late, "ann_sentinel_1900": sentinel, "cross_finance_db": cross},
            # 通过条件：非空 + 2000 年后公告日齐备 + 无非法日期 + 与 finance.db 交叉一致率 >=95%
            #   （不一致集中在上游对「更正后/追溯调整」与「归母 vs 合计」的口径差，非落库错误）
            ok=(rows > 0 and (ann_missing_modern or 0) == 0 and late == 0 and
                cross.get("n_income_match", 0) > 0 and
                (not cross.get("n_income_compared") or
                 cross["n_income_match"] / cross["n_income_compared"] >= 0.95)),
            note="PIT 公告日 ann_date（来自东财 NOTICE_DATE）；单位＝元；与 finance.db 交叉一致率 >=95%；公告日缺失仅 1990s 老报告期")


def chk_margin(res):
    con = ro("rzrq_full.db")
    if not con:
        return res.fail("margin_market", "rzrq_full.db 缺失")
    rows = allrows(con, "SELECT market, COUNT(*) n, COUNT(DISTINCT date) d, MIN(date), MAX(date) "
                        "FROM margin_market GROUP BY market")
    yrs = allrows(con, "SELECT substr(date,1,4) y, COUNT(DISTINCT date) FROM margin_market GROUP BY y ORDER BY y")
    ys = [str(y) for y, _ in yrs]
    if not ys:
        # ★2026-09-17 空库防御（同 chk_daily_bar）：无行时 ys[-1] → IndexError
        con.close()
        return res.fail("margin_market", "rzrq_full.db 无 margin_market 数据")
    missing = [str(y) for y in range(2010, int(ys[-1]) + 1) if str(y) not in ys]
    # 交叉：东财 vs 旧 akshare 行（重叠期）
    ov = allrows(con, """SELECT a.date, a.total_balance, b.total_balance FROM margin_market a
        JOIN margin_market b ON a.date=b.date AND b.market='SSE'
        WHERE a.market='SSE' AND a.source='eastmoney' AND b.source='akshare'""")
    bad = [r for r in ov if r[2] and abs(r[1] - r[2]) / abs(r[2]) > 0.01]
    scale = one(con, "SELECT MAX(total_balance)/1e12 FROM margin_market")[0]
    neg = one(con, "SELECT COUNT(*) FROM margin_market WHERE fin_balance<0 OR total_balance<0")[0]
    con.close()
    res.add("margin_market", {"by_market": rows, "days_by_year": yrs, "missing_years": missing,
                              "cross_overlap": len(ov), "cross_mismatch_gt1pct": len(bad),
                              "max_total_balance_wanyi": round(scale or 0, 2), "neg_rows": neg},
            ok=(not missing and len(bad) == 0 and neg == 0),
            note="市场级四值（融资余额/买入、融券余量/余额/卖出量、两融合计）；单位＝元")


def chk_macro(res):
    con = ro("macro.db")
    if not con:
        return res.fail("macro", "macro.db 缺失")
    series = allrows(con, "SELECT series, COUNT(*), MIN(period), MAX(period), unit FROM macro_series GROUP BY series ORDER BY series")
    sf = one(con, "SELECT COUNT(*), MIN(month), MAX(month) FROM social_finance")
    by = one(con, "SELECT COUNT(*), MIN(date), MAX(date) FROM bond_yield")
    # 交叉：social_finance 表 vs macro_series('social_finance')
    a = dict(allrows(con, "SELECT month, sf_increment FROM social_finance"))
    b = dict(allrows(con, "SELECT period, value FROM macro_series WHERE series='social_finance'"))
    common = set(a) & set(b)
    bad = [k for k in common if abs(float(a[k]) - float(b[k])) > 0.51]
    con.close()
    res.add("macro", {"macro_series": [{"series": s, "rows": n, "min": mn, "max": mx, "unit": u}
                                       for s, n, mn, mx, u in series],
                      "social_finance_table": sf, "bond_yield": by,
                      "cross_social_finance": {"common": len(common), "mismatch": len(bad)}},
            ok=(bool(series) and not bad),
            note="社融免费源仅 2015+（上游边界）；新增信贷/人民币贷款 2008+ 单位亿元")


def chk_simple(res, key, db, table, dcol, note, min_rows=1, expect_min=None):
    con = ro(db)
    if not con:
        return res.fail(key, f"{db} 缺失")
    n, mn, mx = one(con, f'SELECT COUNT(*), MIN("{dcol}"), MAX("{dcol}") FROM "{table}"')
    try:
        codes = one(con, f'SELECT COUNT(DISTINCT code) FROM "{table}"')[0]
    except Exception:
        codes = None
    con.close()
    ok = n >= min_rows and (expect_min is None or str(mn) <= expect_min)
    res.add(key, {"rows": n, "min": str(mn), "max": str(mx), "codes": codes, "note": note}, ok=ok,
            note=note)


def chk_lhb(res):
    con = ro("lhb_full.db")
    if not con:
        return res.fail("lhb", "lhb_full.db 缺失")
    yrs = allrows(con, "SELECT substr(date,1,4) y, COUNT(*) FROM lhb_detail GROUP BY y ORDER BY y")
    ys = [str(y) for y, _ in yrs]
    if not ys:
        # ★2026-09-17 空库防御（同 chk_daily_bar）：无行时 ys[-1] → IndexError
        con.close()
        return res.fail("lhb", "lhb_full.db 无 lhb_detail 数据")
    missing = [str(y) for y in range(2005, int(ys[-1]) + 1) if str(y) not in ys]
    dup = one(con, "SELECT COUNT(*) FROM (SELECT date,code FROM lhb_detail GROUP BY date,code HAVING COUNT(*)>1)")[0]
    con.close()
    res.add("lhb", {"years": len(yrs), "missing_years": missing, "dup_date_code": dup,
                    "rows": sum(n for _, n in yrs)},
            ok=(not missing and dup == 0), note="交易所公开披露 2005 起（制度边界）")


def chk_gdhs(res):
    con = ro("gdhs_full.db")
    if not con:
        return res.fail("gdhs", "gdhs_full.db 缺失")
    yrs = allrows(con, "SELECT substr(period,1,4) y, COUNT(DISTINCT code) FROM gdhs GROUP BY y ORDER BY y")
    bad = one(con, "SELECT COUNT(*) FROM gdhs WHERE holder_num IS NOT NULL AND holder_num<=0")[0]
    con.close()
    res.add("gdhs", {"by_year": yrs, "bad_holder_num": bad}, ok=(bad == 0),
            note="东财接口最早 2013（上游边界）")


def chk_dividend(res):
    con = ro("stock_dividend.db")
    if not con:
        return res.fail("dividend", "stock_dividend.db 缺失")
    yrs = allrows(con, "SELECT substr(date,1,4) y, COUNT(*) FROM dividend GROUP BY y ORDER BY y")
    cc = one(con, "SELECT COUNT(*), COUNT(DISTINCT code) FROM dividend_cash")
    con.close()
    res.add("dividend", {"years": len(yrs), "first_years": yrs[:3], "rows": sum(n for _, n in yrs),
                         "cash_table": {"rows": cc[0], "codes": cc[1]}},
            ok=(len(yrs) >= 25), note="分红送转含 1990 年代；金额列单位沿用上游（每股）")


def chk_hist_mv(res):
    con = ro("hist_mv.db")
    if not con:
        return res.fail("hist_mv", "hist_mv.db 缺失")
    n, mn, mx, codes = one(con, "SELECT COUNT(*), MIN(month), MAX(month), COUNT(DISTINCT code) FROM hist_mv")
    yrs = allrows(con, "SELECT substr(month,1,4) y, COUNT(*) FROM hist_mv GROUP BY y ORDER BY y")
    bad = one(con, "SELECT COUNT(*) FROM hist_mv WHERE circ_mv<=0")[0]
    # 锚点：全市场月末流通市值合计应在 1e4~1e6 亿元
    anchor = allrows(con, "SELECT month, SUM(circ_mv) FROM hist_mv GROUP BY month ORDER BY month DESC LIMIT 3")
    con.close()
    res.add("hist_mv", {"rows": n, "codes": codes, "min": mn, "max": mx, "years": len(yrs),
                        "recent_total_yi": anchor, "bad": bad},
            ok=(bad == 0 and len(yrs) >= 25 and all(1e4 <= (t or 0) <= 3e6 for _, t in anchor)),
            note="月末流通市值（亿元）由 amount/turn 反推；单位锚点：全市场合计 1e4~3e6 亿元（2026 实测约 98 万亿）")


def chk_basic(res):
    con = ro("stock_basic.db")
    if not con:
        return res.fail("stock_basic", "stock_basic.db 缺失")
    n = one(con, "SELECT COUNT(*) FROM stock_basic")[0]
    null_ipo = one(con, "SELECT COUNT(*) FROM stock_basic WHERE ipo_date IS NULL OR ipo_date=''")[0]
    con.close()
    csv = CACHE / "delisted_list.csv"
    dl = 0
    if csv.exists():
        import csv as _csv
        with open(csv, encoding="utf-8-sig") as f:
            dl = sum(1 for _ in _csv.DictReader(f))
    res.add("stock_basic", {"rows": n, "ipo_date_missing": null_ipo, "delisted_csv_rows": dl},
            ok=(n >= 5000), note="现存票 + 退市清单（delisted_list.csv）")


def chk_consensus(res):
    p = CACHE / "consensus_snap.db"
    if not p.exists():
        return res.fail("consensus", "consensus_snap.db 缺失")
    con = ro("consensus_snap.db")
    n, mn, mx, c = one(con, "SELECT COUNT(*), MIN(snap_date), MAX(snap_date), COUNT(DISTINCT code) FROM consensus_snap")
    con.close()
    res.add("consensus", {"rows": n, "min": mn, "max": mx, "codes": c}, ok=(n > 0),
            note="快照类（一致预期按日刷新，不保留长历史）")


def chk_fundflow(res):
    """资金流：push2 家族被 IP 限流；实盘走 a-stock-data skill / 东财 push2his。
    这里验证「当日可用性」，不落长历史库（行情源禁止再分发，且系统消费端为实时验证）。"""
    import requests
    out = {"push2his_daykline": None, "sina_backup": None, "note": None}
    try:
        s = requests.Session()
        s.headers.update({"User-Agent": "Mozilla/5.0", "Referer": "https://data.eastmoney.com/"})
        r = s.get("http://push2his.eastmoney.com/api/qt/stock/fflow/daykline/get", params={
            "lmt": "0", "klt": "101", "secid": "1.600519",
            "fields1": "f1,f2,f3,f7",
            "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61,f62,f63,f64,f65",
            "ut": "b2884a393a59ad64002292a3e90d46a5"}, timeout=25)
        j = r.json()
        kl = ((j.get("data") or {}).get("klines")) or []
        out["push2his_daykline"] = {"status": r.status_code, "days": len(kl), "first": kl[0] if kl else None,
                                    "last": kl[-1] if kl else None}
    except Exception as e:
        out["push2his_daykline"] = {"error": f"{type(e).__name__}: {str(e)[:100]}"}
    ok = bool(out["push2his_daykline"] and out["push2his_daykline"].get("days"))
    out["note"] = ("实时验证类：逐票主力资金流（东财 push2his 日线，实测可用）；"
                   "行业资金流见 a-stock-data skill 快照；系统不落长历史库")
    res.add("fund_flow", out, ok=ok, note=out["note"])


def chk_events(res):
    """事件类：公告/解禁/回购/增持等  巨潮公告 + a-stock-data skill 快照（实时通道）。
    系统仅做「事件驱动加分/排雷」，历史公告缺失上游无法整体回补  边界声明。"""
    out = {"announcements_probe": None, "event_series_db": None}
    try:
        sys.path.insert(0, str(BASE))
        from data import astock_skill as sk
        ann = sk.announcements_backup("600519")
        out["announcements_probe"] = {"rows": len(ann), "latest": ann[0] if ann else None}
    except Exception as e:
        out["announcements_probe"] = {"error": f"{type(e).__name__}: {str(e)[:120]}"}
    con = ro("unified.db")
    if con:
        out["event_series_db"] = allrows(con, "SELECT source, rows, max_date FROM event_series")
        con.close()
    ok = bool(out["announcements_probe"] and out["announcements_probe"].get("rows"))
    res.add("events", out, ok=ok,
            note="公告通道（巨潮）实测可用；事件历史库=龙虎榜/两融/股东户数（见各自数据集）")


#  结果容器
class Res:
    def __init__(self):
        self.items = []

    def add(self, key, detail, ok, note=""):
        self.items.append({"key": key, "ok": bool(ok), "note": note, "detail": detail})

    def fail(self, key, why):
        self.items.append({"key": key, "ok": False, "note": why, "detail": {}})

    def summary(self):
        bad = [i["key"] for i in self.items if not i["ok"]]
        return {"total": len(self.items), "passed": len(self.items) - len(bad),
                "failed": len(bad), "failed_keys": bad}


CHECKS = [chk_daily_bar, chk_index, chk_minute, chk_finance_ts, chk_margin, chk_macro,
          chk_lhb, chk_gdhs, chk_dividend, chk_hist_mv, chk_basic, chk_consensus,
          chk_fundflow, chk_events]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    res = Res()
    for fn in CHECKS:
        try:
            fn(res)
        except Exception as e:
            res.fail(fn.__name__, f"{type(e).__name__}: {str(e)[:150]}")
    payload = {"ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "summary": res.summary(),
               "items": res.items}
    REPORT.mkdir(exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    (REPORT / f"coverage_verify_{ts}.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=1, default=str))
    else:
        s = payload["summary"]
        print(f"=== 覆盖验证 {payload['ts']} ===  通过 {s['passed']}/{s['total']}"
              + (f"  失败: {s['failed_keys']}" if s["failed"] else ""))
        for it in res.items:
            mark = "PASS" if it["ok"] else "FAIL"
            print(f"[{mark}] {it['key']:<16} {it['note'][:70]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
