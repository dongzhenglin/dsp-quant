# -*- coding: utf-8 -*-
"""data/extend_macro_series.py  宏观信用序列补齐（社融/新增信贷/人民币贷款）

背景（2026-09-15 补全 2000-01-01 至今）：
  macro.db 现状：social_finance（社融增量，月，**仅 2015+**）、bond_yield（国债 10Y/2Y，2002+）。
  择时「信贷脉冲」需要 12 个月滚动增量的长历史，而社融免费上游（东财 macro_china_shrzgm）只到 2015。

可用替代与边界（全部实测，非推测）：
   社融增量（口径 2002 起）：免费源仅 2015+  **上游源边界**，审计标注，不臆造
   人民币贷款当月新增：东财 RPT_ECONOMY_RMB_LOAN，**2008-01 起**，单位亿元
   新增信贷（替代信贷脉冲序列）：东财 macro_china_new_financial_credit，**2008-01 起**，单位亿元
     2008+ 的信用脉冲用「新增信贷」长序列，2015+ 另有社融口径可交叉验证

落库：macro.db 新增表 macro_series(series, period, value, unit, source, updated_at)
       series='new_credit'（新增信贷，亿元，2008-01 起）
       series='rmb_loan'（人民币贷款当月新增，亿元，2008-01 起）
       series='social_finance'（社融增量，亿元，2015-01 起，与既有 social_finance 表同源镜像）

用法：python data/extend_macro_series.py            # 补齐并打印覆盖率
      python data/extend_macro_series.py --verify   # 只读数校验（不联网）
"""
import argparse, json, sqlite3, sys, time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent

if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))
try:                                     # ★R732：东财 IPv6 黑洞 ⇒ 进程级只走 IPv4
    from data.net_ipv4 import ensure_ipv4 as _ensure_ipv4
    _ensure_ipv4()
except Exception:
    pass
MACRO = BASE / "data" / "cache" / "macro.db"
REPORT = BASE / "report" / "extend_macro_series.json"

DDL = """CREATE TABLE IF NOT EXISTS macro_series (
    series TEXT NOT NULL, period TEXT NOT NULL, value REAL,
    unit TEXT, source TEXT, updated_at TEXT, PRIMARY KEY (series, period))"""


def _conn():
    con = sqlite3.connect(str(MACRO), timeout=60)
    con.execute(DDL)
    return con


def norm_month(v) -> str:
    s = "".join(ch for ch in str(v or "") if ch.isdigit())
    if len(s) >= 6:
        return s[:6]
    return ""


def fetch_new_credit():
    """新增信贷（东财 cjsj/xzxd，亿元，2008-01 起）"""
    import akshare as ak
    df = ak.macro_china_new_financial_credit()
    out = []
    for _, r in df.iterrows():
        m = norm_month(r.get("月份"))
        if not m:
            continue
        v = r.get("当月")
        if v is None:
            continue
        try:
            out.append((m, float(v)))
        except Exception:
            continue
    return out


def fetch_rmb_loan():
    """人民币贷款当月新增（东财 datacenter RPT_ECONOMY_RMB_LOAN，亿元，2008-01 起）"""
    import requests
    s = requests.Session()
    s.headers.update({"User-Agent": "Mozilla/5.0", "Referer": "https://data.eastmoney.com/"})
    r = s.get("https://datacenter-web.eastmoney.com/api/data/v1/get", params={
        "reportName": "RPT_ECONOMY_RMB_LOAN", "columns": "ALL", "pageSize": "500",
        "sortColumns": "REPORT_DATE", "sortTypes": "-1"}, timeout=30)
    d = (r.json().get("result") or {}).get("data") or []
    out = []
    for x in d:
        m = norm_month(x.get("REPORT_DATE"))
        v = x.get("RMB_LOAN")
        if m and v is not None:
            out.append((m, float(v)))
    return out


def fetch_social_finance():
    """社融增量（东财 macro_china_shrzgm，亿元，2015-01 起）"""
    import akshare as ak
    df = ak.macro_china_shrzgm()
    out = []
    for _, r in df.iterrows():
        m = norm_month(r.get("月份"))
        v = r.get("社会融资规模增量")
        if m and v is not None:
            out.append((m, float(v)))
    return out


def store(rows, series, unit, source):
    con = _conn()
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    con.executemany("INSERT OR REPLACE INTO macro_series VALUES (?,?,?,?,?,?)",
                    [(series, m, v, unit, source, stamp) for m, v in rows])
    con.commit()
    con.close()
    return len(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--verify", action="store_true")
    args = ap.parse_args()

    res = {}
    if not args.verify:
        for name, fn, unit, source in [
            ("new_credit", fetch_new_credit, "亿元", "eastmoney:cjsj/xzxd"),
            ("rmb_loan", fetch_rmb_loan, "亿元", "eastmoney:RPT_ECONOMY_RMB_LOAN"),
            ("social_finance", fetch_social_finance, "亿元", "eastmoney:macro_china_shrzgm"),
        ]:
            try:
                rows = fn()
                n = store(rows, name, unit, source)
                res[name] = {"rows": n, "min": min(r[0] for r in rows) if rows else None,
                             "max": max(r[0] for r in rows) if rows else None}
            except Exception as e:
                res[name] = {"error": f"{type(e).__name__}: {str(e)[:150]}"}
            time.sleep(0.8)

    con = sqlite3.connect(f"file:{MACRO.as_posix()}?mode=ro", uri=True, timeout=30)
    cov = {}
    try:
        for row in con.execute("SELECT series, COUNT(*), MIN(period), MAX(period), unit FROM macro_series "
                               "GROUP BY series ORDER BY series"):
            cov[row[0]] = {"rows": row[1], "min": row[2], "max": row[3], "unit": row[4]}
        # 交叉校验：2015+ 社融两张表一致性
        try:
            a = dict(con.execute("SELECT month, sf_increment FROM social_finance"))
            b = dict(con.execute("SELECT period, value FROM macro_series WHERE series='social_finance'"))
            common = set(a) & set(b)
            bad = [k for k in common if abs(float(a[k]) - float(b[k])) > 0.51]
            cov["_cross_check_social_finance"] = {"common_months": len(common), "mismatch": len(bad)}
        except Exception as e:
            cov["_cross_check_social_finance"] = {"error": str(e)[:100]}
    except Exception as e:
        cov["error"] = str(e)[:200]
    con.close()
    payload = {"ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "writes": res, "coverage": cov}
    REPORT.parent.mkdir(exist_ok=True)
    REPORT.write_text(json.dumps(payload, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
