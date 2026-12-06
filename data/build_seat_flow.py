# -*- coding: utf-8 -*-
r"""data/build_seat_flow.py — 龙虎榜席位行为分类（公开代理，2026-12-04）

背景：真正的「账户级投资者分类」在公开渠道不存在（数据边界第 94 条）。
龙虎榜席位是**最接近的公开代理**：交易所公布当日异动股的前五买卖席位，
席位名携带类型信息（机构专用 / 股通 / 营业部）。本脚本把
`lhb_full.db::lhb_dept_daily` 归并成**股票×日期**的席位分类净买：

  seat_flow_daily(date, code,
    inst_buy/inst_sell/inst_net, north_buy/north_sell/north_net,
    retail_buy/retail_sell/retail_net, hot_buy/hot_sell/hot_net,
    other_buy/other_sell/other_net, total_buy/total_sell/total_net,
    n_seats/n_inst/n_north/n_hot/n_retail, source)

口径：
  · 只保留 `is_real_dept=1` 的营业部行 + `机构专用`（其 is_real_dept=0，但确为席位）；
  · 排除汇总行「自然人 / 中小投资者 / 机构」（它们不是席位，金额是市场级汇总）；
  · 买入额=side='buy' 的 buy；卖出额=side='sell' 的 sell；**不用 net 字段**（机构行 net 可能含双向，重复计）；
  · 类别优先级：机构 > 北向 > 游资（config/seat_tags.yaml 的 23 席位）> 散户（东财/拉萨）> 其他。

用法：python data/build_seat_flow.py
输出：data/cache/seat_flow.db::seat_flow_daily
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from data.cache import CACHE_DIR as _CACHE_DIR          # noqa: E402
from data.ro_connect import connect_ro                 # noqa: E402

LHB = _CACHE_DIR / "lhb_full.db"
OUT = _CACHE_DIR / "seat_flow.db"
CFG = BASE / "config" / "seat_tags.yaml"


def load_tags() -> dict:
    import yaml
    d = yaml.safe_load(CFG.read_text(encoding="utf-8")) or {}
    return d


def classify(name: str, tags: dict | None = None) -> str:
    tags = tags or load_tags()
    n = str(name or "")
    if not n:
        return "other"
    if any(k and k in n for k in (tags.get("institution") or [])):
        return "inst"
    if any(k and k in n for k in (tags.get("northbound") or [])):
        return "north"
    for item in (tags.get("hot_money") or []):
        for seat in (item.get("seats") or []):
            if seat and (seat == n or seat in n or n in seat):
                return "hot"
    if any(k and k in n for k in (tags.get("retail") or [])):
        return "retail"
    return "other"


def build() -> dict:
    tags = load_tags()
    con = connect_ro(LHB, timeout=120)
    try:
        df = pd.read_sql_query(
            "SELECT code, trade_date, dept_name, buy, sell, side, is_real_dept "
            "FROM lhb_dept_daily", con)
    finally:
        con.close()
    df["code"] = df["code"].astype(str).str.zfill(6)
    df["trade_date"] = df["trade_date"].astype(str).str[:10]
    # 汇总行：不在 dept_daily 的真实席位里；机构专用 is_real_dept=0 但要保留
    block = set(tags.get("aggregate_blocklist") or [])
    is_inst = df["dept_name"].astype(str).str.contains("机构专用", regex=False, na=False)
    valid = ((df["is_real_dept"].fillna(0).astype(int) == 1) | is_inst) & ~df["dept_name"].isin(block)
    df = df[valid].copy()
    # 买卖额：side 决定取 buy 还是 sell
    df["b"] = np.where(df["side"].astype(str).str.lower() == "buy", df["buy"].fillna(0), 0.0)
    df["s"] = np.where(df["side"].astype(str).str.lower() == "sell", df["sell"].fillna(0), 0.0)
    # 先按 (date, code, dept) 汇总（同一机构多个席位同名要去重到一条类别贡献）
    seat = df.groupby(["trade_date", "code", "dept_name"], as_index=False)[["b", "s"]].sum()
    seat["cat"] = seat["dept_name"].map(lambda x: classify(x, tags))
    cat = seat.groupby(["trade_date", "code", "cat"], as_index=False)[["b", "s"]].sum()
    cat["net"] = cat["b"] - cat["s"]

    def _pivot(kind: str) -> pd.DataFrame:
        p = cat.pivot_table(index=["trade_date", "code"], columns="cat",
                            values=kind, aggfunc="sum", fill_value=0.0)
        p.columns = [f"{c}_{kind}" for c in p.columns]
        return p

    p_b, p_s, p_n = _pivot("b"), _pivot("s"), _pivot("net")
    out = p_n.join(p_b, how="outer").join(p_s, how="outer").fillna(0.0)
    # 席位数
    cnt = seat.groupby(["trade_date", "code", "cat"])["dept_name"].nunique().unstack(fill_value=0)
    cnt.columns = [f"n_{c}" for c in cnt.columns]
    out = out.join(cnt, how="outer").fillna(0)
    out["n_seats"] = seat.groupby(["trade_date", "code"])["dept_name"].nunique()
    for base in ("inst", "north", "retail", "hot", "other"):
        if f"{base}_b" not in out:
            out[f"{base}_b"] = 0.0
        if f"{base}_s" not in out:
            out[f"{base}_s"] = 0.0
        if f"{base}_net" not in out:
            out[f"{base}_net"] = 0.0
    out["total_buy"] = out[[f"{c}_b" for c in ("inst", "north", "retail", "hot", "other")]].sum(axis=1)
    out["total_sell"] = out[[f"{c}_s" for c in ("inst", "north", "retail", "hot", "other")]].sum(axis=1)
    out["total_net"] = out["total_buy"] - out["total_sell"]
    out = out.reset_index().rename(columns={"trade_date": "date"})
    out["source"] = "lhb_full.db::lhb_dept_daily + config/seat_tags.yaml"
    cols = (["date", "code"] +
            [f"{c}_{k}" for c in ("inst", "north", "retail", "hot", "other") for k in ("buy", "sell", "net")] +
            ["total_buy", "total_sell", "total_net", "n_seats",
             "n_inst", "n_north", "n_retail", "n_hot", "n_other", "source"])
    for c in cols:
        if c not in out:
            out[c] = 0
    out = out[cols].sort_values(["date", "code"])
    con = sqlite3.connect(OUT)
    out.to_sql("seat_flow_daily", con, if_exists="replace", index=False)
    con.execute("CREATE INDEX IF NOT EXISTS idx_sfd_code_date ON seat_flow_daily(code, date)")
    con.commit()
    n = con.execute("SELECT COUNT(*), MIN(date), MAX(date), COUNT(DISTINCT code) FROM seat_flow_daily").fetchone()
    con.close()
    return {"rows": n[0], "start": n[1], "end": n[2], "codes": n[3],
            "cats": cat["cat"].value_counts().to_dict()}


def main() -> int:
    r = build()
    print(f"seat_flow.db: {r['rows']} 行 / {r['codes']} 只 / {r['start']}~{r['end']}")
    print("  类别行数:", r["cats"])
    print(f"  输出: {OUT}")
    print(f"rows={r['rows']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
