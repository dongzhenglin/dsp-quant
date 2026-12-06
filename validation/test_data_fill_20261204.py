# -*- coding: utf-8 -*-
r"""validation/test_data_fill_20261204.py — ★四类新 alpha 数据补全守卫

断言
----
  A 社交情绪：表存在、行数≥5万、覆盖≥4000 只、日期跨 2024~2026、列齐全
  B 单笔金额分布：表存在、行数≥1、五档笔数合计==n_trades、amt_ratio 在 0.95~1.05
  C 期权 IV：行数≥80万、IV 非空≥70万、中位 IV 在 0.05~1.5、仅 CFE
  D 账户级分类：确认无资产表（不伪造）——只检查说明文档存在
  E 本组已登记 validation/README.md

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_data_fill_20261204.py
"""
import io
import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
CACHE = BASE / "data" / "cache"
sys.path.insert(0, str(BASE))
PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def _q(db, sql):
    con = sqlite3.connect(db)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


print("== 2026-12-04 四类新 alpha 数据补全组 ==")

# A 社交情绪
ss = CACHE / "social_sentiment.db"
if ss.exists():
    cols = [d[1] for d in _q(ss, "pragma table_info(stock_sentiment_daily)")]
    n, mn, mx, nc = _q(ss, "select count(*), min(date), max(date), count(distinct code) "
                          "from stock_sentiment_daily")[0]
    check("A1 社交情绪表存在/行数≥5万/≥4000 只",
          n >= 50000 and nc >= 4000, f"{n} 行 / {nc} 只")
    check("A2 日期跨 2024~2026", str(mn) <= "2024-12-31" and str(mx) >= "2026-12-01",
          f"{mn}~{mx}")
    check("A3 关键列齐全",
          {"date", "code", "ths_rank", "east_rank", "hithink_rank",
           "telegraph_mentions", "limit_pool_cnt"}.issubset(set(cols)), cols)
else:
    check("A0 社交情绪资产存在", False, str(ss))

# B 单笔金额分布
td = CACHE / "tick_dist.db"
if td.exists():
    n = _q(td, "select count(*) from tick_dist_daily")[0][0]
    bad_bucket, bad_ratio = 0, []
    for r in _q(td, "select n_trades, n_lt1w, n_1w_5w, n_5w_20w, n_20w_100w, n_gt100w, amt_ratio "
                    "from tick_dist_daily"):
        if sum(r[1:6]) != r[0]:
            bad_bucket += 1
        if r[6] is not None and not (0.95 <= float(r[6]) <= 1.05):
            bad_ratio.append(r[6])
    check("B1 单笔分布表存在/行数≥1", n >= 1, n)
    check("B2 五档笔数合计 == n_trades", bad_bucket == 0, f"不一致 {bad_bucket} 行")
    check("B3 amt_ratio 在 0.95~1.05", not bad_ratio, bad_ratio[:3])
else:
    check("B0 单笔分布资产存在", False, str(td))

# C 期权 IV
oi = CACHE / "option_iv.db"
if oi.exists():
    n, ok = _q(oi, "select count(*), sum(iv is not null) from option_iv")[0]
    med = _q(oi, "select iv from option_iv where iv is not null order by iv limit 1 offset "
                 "(select count(*)/2 from option_iv where iv is not null)")[0][0]
    und = {r[0] for r in _q(oi, "select distinct underlying from option_iv")}
    check("C1 期权 IV 行数≥80万/非空≥70万", n >= 800000 and (ok or 0) >= 700000, f"{n}/{ok}")
    check("C2 中位 IV 在 0.05~1.5", med is not None and 0.05 <= float(med) <= 1.5, med)
    check("C3 仅 CFE 标的（300/50/1000）",
          und.issubset({"000300.SH", "000016.SH", "000852.SH"}), und)
else:
    check("C0 期权 IV 资产存在", False, str(oi))

# D 账户级分类：无表 = 事实；说明文档必须存在
doc = BASE / "docs" / "数据补全_四类新alpha_20261204.md"
check("D1 账户级分类无资产表（不伪造）",
      not any(p.name.startswith("account_") for p in CACHE.glob("*.db")))
check("D2 说明文档存在", doc.exists(), str(doc))

# E ETF 期权 IV 前向
eo = CACHE / "etf_option_iv.db"
if eo.exists():
    n, ok, nu = _q(eo, "select count(*), sum(iv is not null), count(distinct underlying) "
                        "from etf_option_iv")[0]
    ivs = [r[0] for r in _q(eo, "select iv from etf_option_iv where iv is not null")]
    check("E1 ETF 期权 IV 行数≥100/4 标的/IV 非空≥50",
          n >= 100 and nu == 4 and (ok or 0) >= 50, f"{n}/{ok}/{nu}")
    check("E2 IV 在 0.01~3.0", ivs and min(ivs) >= 0.01 and max(ivs) <= 3.0,
          (min(ivs), max(ivs)) if ivs else None)
else:
    check("E0 ETF 期权 IV 资产存在", False, str(eo))

# F 中登/东财月度账户统计（市场级）
ma = CACHE / "market_accounts.db"
if ma.exists():
    n, mn, mx = _q(ma, "select count(*), min(month), max(month) from monthly_accounts")[0]
    check("F1 月度账户统计 ≥100 行 / 2015~2023",
          n >= 100 and str(mn) <= "2015-12-31" and str(mx) <= "2023-12-31", f"{n}/{mn}~{mx}")
    check("F2 2024+ 无数据（停更，不伪造）",
          _q(ma, "select count(*) from monthly_accounts where month>='2024-01-01'")[0][0] == 0)
else:
    check("F0 月度账户统计资产存在", False, str(ma))

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("G1 本组已登记 validation/README.md", "test_data_fill_20261204.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)
