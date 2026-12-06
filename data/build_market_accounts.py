# -*- coding: utf-8 -*-
r"""data/build_market_accounts.py — 中登/东财月度投资者账户统计（市场级，2026-12-04）

背景：真正的「账户级投资者分类」无公开日频源（数据边界第 94 条）。
中登月度账户统计只到**市场总量**（新增投资者/期末投资者/A股账户/B股账户），
可用于择时环境，**不用于个股选股**。

数据源现实：
  · 中登官网统计页 `center_tjbg.shtml` 实测 **302 → 首页**（2026-12-04），无稳定结构化端点；
  · 改用现有 akshare `stock_account_statistics_em()`（东财口径）——**2015-04~2023-08**，
    之后上游停更；不伪造 2024+。
  · 口径：新增投资者单位「万户」，期末投资者单位「万户」，沪深总市值「亿元」。

用法：python data/build_market_accounts.py
输出：data/cache/market_accounts.db::monthly_accounts
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pandas as pd

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from data.cache import CACHE_DIR as _CACHE_DIR          # noqa: E402

OUT = _CACHE_DIR / "market_accounts.db"


def build() -> dict:
    import akshare as ak
    df = ak.stock_account_statistics_em()
    df = df.rename(columns={
        "数据日期": "month", "新增投资者-数量": "new_investors_wan",
        "新增投资者-环比": "new_mom", "新增投资者-同比": "new_yoy",
        "期末投资者-总量": "total_investors_wan",
        "期末投资者-A股账户": "a_accounts_wan",
        "期末投资者-B股账户": "b_accounts_wan",
        "沪深总市值": "total_mv_yi", "沪深户均市值": "avg_mv_wan",
        "上证指数-收盘": "sse_close", "上证指数-涨跌幅": "sse_chg_pct",
    })
    con = sqlite3.connect(OUT)
    df.to_sql("monthly_accounts", con, if_exists="replace", index=False)
    con.execute("CREATE INDEX IF NOT EXISTS idx_ma_month ON monthly_accounts(month)")
    con.commit()
    n, mn, mx = con.execute("SELECT COUNT(*), MIN(month), MAX(month) FROM monthly_accounts").fetchone()
    con.close()
    return {"rows": n, "start": mn, "end": mx}


def main() -> int:
    r = build()
    print(f"market_accounts.db: {r['rows']} 行 / {r['start']}~{r['end']}（市场级，非个股）")
    print(f"  {OUT}")
    print(f"rows={r['rows']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
