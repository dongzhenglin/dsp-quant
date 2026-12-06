# -*- coding: utf-8 -*-
r"""财务 / 估值宽表（PIT）—— 让 `fundamental` zoo 的 21 个 alpha 可基准。

为什么需要这一层
----------------
`quantlab/factors/zoo/fundamental/*` 消费的是**已经算好的**列
（`fund:roe`、`fund:accruals`、`val:pb`…），而 DSHQuant 的财务数据是
**报表行**（累计/单季、元、带公告日）。中间这层「行 → 宽表」正是缺的那块。

数据源（全部只读）
------------------
| 来源 | 提供的列 | 口径要点 |
|---|---|---|
| `finance_ts.db::financials_ts` | revenue / net_income / total_equity / total_assets / cfo / shares | **累计（YTD）**、元、`ann_date` 有审计（`financials_ts_anndate_audit`）、`available_at` |
| `finance_ext.db::income` | operating_income（`oper_profit`） | **单季**、元 |
| `finance_ext.db::balance` | cash（`cash_equivalents`） | 时点、元 |
| `finance_ext.db::cashflow` | capex（`cash_pay_acq_const_fiolta`） | **累计（YTD）**、元 |
| `finance_ext.db::pershare_index` | gross_margin（%） | 累计口径比率（覆盖 75,990/76,004） |
| `valuation.db::valuation_daily` | pb_mrq / ps_ttm | 日频 |
| `finance_ext.db::dividend_factors` | dv_ttm | `interest` 是**每 10 股派息（元）**，无公告日 ⇒ 用**除权日**（只会更晚，不前视） |
| `stock_basic.db::stock_basic` | sector（行业） | 静态分类（当前口径，非历史行业） |

**为什么主源用 `financials_ts` 而不是 `finance_ext`**：同一指标两库会差 1~2%
（实测 600519 2024 营收：`financials_ts` FY **174.14B** vs `finance_ext` 四季加总 **170.91B**）。
本仓的契约与审计（`financials_ts_anndate_audit`、`test_contract_freshness`）都建在
`financials_ts` 上，因此**金额与股本以它为准**；`finance_ext` 只补它没有的列
（capex / 现金 / 营业利润 / 毛利率）。

PIT 纪律（本模块的核心）
------------------------
1. **先判定「累计 vs 单季」再求和**：`cashflow` 与 `financials_ts` 是 YTD 累计，
   `income` 是单季。用「同一年内非递减」的检测（≥60% 的年份成立即判累计）自动识别，
   累计序列按年差分回单季。**判错这一条，TTM 会翻倍**（首版把 4 个累计季相加，
   600519 的 CFO TTM 变成 226B，accruals 由 −0.03 变成 −0.26）。
2. **TTM = 最近 4 个已公告单季之和**；可用日 = 这 4 季里**最晚的公告日**（不是报告期）。
   少于 4 季 ⇒ NaN，不拿 3 个季度凑。
3. 同比（asset / earnings / revenue growth）= 与**上一年的同一季**比（间隔 4 期）。
4. 时点值（资产/负债/权益/现金/股本）用它自己的公告日。
5. 映射到交易日用 `merge_asof(backward)`：某日只能看到该日**已公告**的报表。
6. 缺失一律 NaN（`zscore` 会把它排除在当日截面外），**不填 0**。

单位：金额 **元**，股本 **股** ⇒ `close × shares_diluted` 就是元市值，
与 `revenue_ttm`、`cfo_ttm` 同量纲（PS / CFO yield 类 alpha 才算得对）。

已知代理口径（如实标注）
------------------------
* `fund:gross_profitability`：FF 原式是 `(营收 − 营业成本)/总资产`，但
  `income.cost_of_goods_sold` 在本仓只有 **528 / 81,733** 有值（EM 未提供），
  `营业总成本` 及其费用拆项同样只有 0.6% 覆盖 ⇒ 只能用**毛利率**反推毛利：
  在**累计口径**下 `毛利率_cum(%) × 营收_cum = 毛利_cum`（逐期自洽），
  再按年差分回单季、TTM 求和，最后除总资产。
  ★不要写成「毛利率 × **TTM** 营收」——那是把累计比率乘在 TTM 金额上，
  季内毛利率波动大的票会偏（首版就是这么写的，已修）。
  毛利率 ≤0（银行/券商等无营业成本的行业）⇒ 视为不可用（NaN），不填 0。
* `fund:shares_diluted` 用 `financials_ts.total_share`（总股本），缺时回落
  `capital.total_capital`（月度，时点）。
"""

from __future__ import annotations

import sqlite3
from typing import Any, Iterable, Mapping, Sequence

import numpy as np
import pandas as pd

from quantlab.adapters import data as _data

__all__ = [
    "FIN_DB", "FIN_TS_DB", "VAL_DB", "BASIC_DB",
    "FUND_KEYS", "VAL_KEYS",
    "load_fundamental_panel", "load_valuation_panel", "load_sector",
    "attach", "is_cumulative",
]

FIN_DB = _data.CACHE_DIR / "finance_ext.db"
FIN_TS_DB = _data.CACHE_DIR / "finance_ts.db"
VAL_DB = _data.CACHE_DIR / "valuation.db"
BASIC_DB = _data.CACHE_DIR / "stock_basic.db"

FUND_KEYS = (
    "fund:revenue", "fund:net_income", "fund:total_assets", "fund:total_equity",
    "fund:cash", "fund:cfo", "fund:capex", "fund:operating_income",
    "fund:shares_diluted", "fund:roe", "fund:roa", "fund:leverage",
    "fund:gross_profitability", "fund:accruals", "fund:asset_growth",
    "fund:earnings_growth", "fund:revenue_growth",
)
VAL_KEYS = ("val:pb", "val:ps_ttm", "val:dv_ttm")

_QUARTER_ENDS = ("03-31", "06-30", "09-30", "12-31")


# ── 基础设施 ────────────────────────────────────────────────────────────────


def _ro(path) -> sqlite3.Connection:
    if not path.is_file():
        raise FileNotFoundError(str(path))
    con = sqlite3.connect("file:%s?mode=ro" % path.as_posix(), uri=True, timeout=60)
    con.row_factory = sqlite3.Row
    return con


def _chunks(items: Sequence[str], n: int = 400) -> Iterable[list[str]]:
    items = list(items)
    for i in range(0, len(items), n):
        yield items[i:i + n]


def _query(con: sqlite3.Connection, sql_fmt: str, codes: Sequence[str],
           extra: Sequence[Any] = ()) -> pd.DataFrame:
    out = []
    for part in _chunks(codes):
        sql = sql_fmt % ",".join("?" * len(part))
        rows = con.execute(sql, [*part, *extra]).fetchall()
        if rows:
            out.append(pd.DataFrame([dict(r) for r in rows]))
    return pd.concat(out, ignore_index=True) if out else pd.DataFrame()


def _dates(s: Any) -> pd.Series:
    """统一成 `datetime64[us]`。

    ★pandas 3 的 datetime64 默认分辨率是 **µs**，而 `merge_asof` 要求两侧
    dtype **完全一致**（实测 `<M8[us]` vs `<M8[ns]` 直接 MergeError）⇒ 全模块只用一个单位。
    """
    return pd.to_datetime(pd.Series(s).astype(str).str.slice(0, 10),
                          errors="coerce").astype("datetime64[us]")


def _rolling_ann_max(ann: pd.Series, window: int = 4) -> pd.Series:
    """公告日的「最近 window 期里最晚一天」。

    ★pandas 3 的 `Rolling.max()` 不支持 datetime64，而转 int 又踩过「µs 当 ns」
    （2024 年算成 1970 年）⇒ 直接按窗口取最大值（每只票几十期，O(n·w) 可忽略）。
    """
    a = pd.to_datetime(ann, errors="coerce").to_numpy()
    n = len(a)
    out: list[Any] = [pd.NaT] * n
    for i in range(window - 1, n):
        w = a[i - window + 1: i + 1]
        if pd.isna(w).any():
            continue
        out[i] = w.max()
    return pd.Series(out, index=getattr(ann, "index", None), dtype="datetime64[us]")


# ── 累计 → 单季 ─────────────────────────────────────────────────────────────


def is_cumulative(series: pd.Series) -> bool:
    """判定一个季度序列是「YTD 累计」还是「单季」。

    判据：按**会计年度**分组，同一年内值非递减（允许 10% 的噪声步）的年份占比 ≥60%
    ⇒ 累计。单季序列当年会有下降（如 Q1 淡季 / Q4 旺季），不会被误判。
    """
    s = pd.Series(series).dropna()
    if len(s) < 4:
        return False
    years = 0
    cum = 0
    for _, part in s.groupby(s.index.year):
        part = part.sort_index()
        if len(part) < 3:
            continue
        years += 1
        d = part.diff().dropna()
        if len(d) and float((d >= -1e-6).mean()) >= 0.9:
            cum += 1
    return years > 0 and cum / years >= 0.6


def _dequarter(series: pd.Series, cumulative: bool | None = None) -> pd.Series:
    """累计 → 单季（按年度差分；Q1 本身就是单季）。`cumulative=None` 时自动判定。"""
    s = pd.Series(series)
    cum = is_cumulative(s) if cumulative is None else bool(cumulative)
    if not cum:
        return s
    out = s - s.groupby(s.index.year).shift(1)
    first_q = s.index.month == 3
    out[first_q] = s[first_q]
    return out


# ── 单只股票：季度表 → 指标 ────────────────────────────────────────────────


def _assemble_one(code: str, fs: pd.DataFrame | None, bal: pd.DataFrame | None,
                  cf: pd.DataFrame | None, inc: pd.DataFrame | None,
                  cap: pd.DataFrame | None, ps: pd.DataFrame | None,
                  start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame:
    """把 6 张来源合成「季度 × 指标」，算 TTM 与比率，返回 index=报告期的宽表。

    每个指标额外带 `ann_<key>` 列 = 该值**可被看到**的最晚公告日（PIT 用）。
    """

    def _pick(df: pd.DataFrame | None, mapping: Mapping[str, str],
              date_col: str = "m_timetag", ann_col: str = "m_anntime",
              quarter_only: bool = True) -> pd.DataFrame:
        cols = ["period", "ann", *mapping.values()]
        if df is None or df.empty:
            return pd.DataFrame(columns=cols)
        d = df.copy()
        if date_col not in d.columns:
            return pd.DataFrame(columns=cols)
        d["period"] = _dates(d[date_col])
        d["ann"] = _dates(d[ann_col]) if ann_col in d.columns else pd.NaT
        d = d.dropna(subset=["period"])
        if quarter_only:
            d = d[d["period"].dt.strftime("%m-%d").isin(_QUARTER_ENDS)]
        out = pd.DataFrame({"period": d["period"].to_numpy(), "ann": d["ann"].to_numpy()})
        for src, dst in mapping.items():
            out[dst] = (pd.to_numeric(d[src], errors="coerce").to_numpy()
                        if src in d.columns else np.nan)
        return out

    # 主源：financials_ts（累计；ann_date 有审计）
    f = _pick(fs, {"total_revenue": "q_rev", "n_income": "q_ni",
                   "net_cash_operate": "q_cfo", "total_assets": "assets",
                   "total_hldr_eqy_exc_min_int": "equity",
                   "total_share": "shares"},
              date_col="end_date",
              ann_col="available_at" if (fs is not None and "available_at" in fs.columns
                                         and fs["available_at"].notna().any()) else "ann_date")
    # 补充源：finance_ext
    b = _pick(bal, {"cash_equivalents": "cash", "tot_liab": "liab"})
    c = _pick(cf, {"cash_pay_acq_const_fiolta": "q_capex"})
    i2 = _pick(inc, {"oper_profit": "q_oper"})
    gm = _pick(ps, {"gross_margin": "gross_margin"})

    frames = [x for x in (f, b, c, i2, gm) if x is not None and not x.empty]
    if not frames:
        return pd.DataFrame()
    periods = sorted({p for x in frames for p in x["period"]})
    q = pd.DataFrame({"period": pd.to_datetime(periods)})
    for x in frames:
        use = [col for col in ("q_rev", "q_ni", "q_cfo", "assets", "equity", "shares",
                               "cash", "liab", "q_capex", "q_oper", "gross_margin")
               if col in x.columns]
        if not use:
            continue
        agg = x.groupby("period")[use].last()
        q = q.merge(agg, left_on="period", right_index=True, how="left")
    q = q.sort_values("period").drop_duplicates("period").set_index("period")

    # 股本兜底：financials_ts 缺 ⇒ 用 capital（月度时点）贴到季末
    if ("shares" not in q.columns or q["shares"].isna().all()) and cap is not None and not cap.empty:
        kk = pd.DataFrame({"period": _dates(cap["m_timetag"]),
                           "ann_shares": _dates(cap.get("m_anntime")),
                           "shares": pd.to_numeric(cap.get("total_capital"), errors="coerce")})
        kk = kk.dropna(subset=["period"]).sort_values("period")
        q = pd.merge_asof(q.reset_index().sort_values("period"), kk,
                          on="period", direction="backward").set_index("period")

    # ── 毛利：在**去累计之前**用「累计口径」算准，再差分成单季 ────────────────
    # 为什么这么做：`pershare_index.gross_margin` 是**累计（YTD）**比率，
    # 而「毛利率 × TTM 营收」是把累计比率乘在 TTM 金额上 —— 季内毛利率波动大的票会偏。
    # 累计口径下 `毛利率_cum × 营收_cum = 毛利_cum` 是**逐期自洽**的，
    # 再按年差分回单季、TTM 求和，就与「先算单季毛利再求和」等价。
    # 报表直接给营业成本时（`cost_of_goods_sold`，本仓仅 528/81,733 有值）优先用它。
    gp_cum = None
    if "gross_margin" in q.columns and "q_rev" in q.columns:
        gm_cum = pd.to_numeric(q["gross_margin"], errors="coerce") / 100.0
        # 银行/券商等无「营业成本」的行业给 0 或负毛利率 ⇒ 视为不可用（NaN），
        # 否则会被 zscore 当成「最差」而不是「不适用」。
        gm_cum = gm_cum.where(gm_cum > 0)
        gp_cum = gm_cum * pd.to_numeric(q["q_rev"], errors="coerce")
    if "q_cogs" in q.columns and pd.to_numeric(q["q_cogs"], errors="coerce").notna().any():
        gp_cum = (pd.to_numeric(q["q_rev"], errors="coerce")
                  - pd.to_numeric(q["q_cogs"], errors="coerce"))

    # 累计 → 单季（金额流量列；时点列 assets/equity/cash/shares 不动）
    for col in ("q_rev", "q_ni", "q_cfo", "q_capex", "q_oper"):
        if col in q.columns:
            q[col] = _dequarter(q[col]).to_numpy()
    if gp_cum is not None:
        gp_cum = pd.Series(gp_cum, index=q.index)

    # 公告日：每期取参与该值的表里最晚公告日
    anns = []
    for x in frames:
        if "ann" in x.columns:
            a = x.dropna(subset=["ann"]).groupby("period")["ann"].max()
            if len(a):
                anns.append(a)
    if cap is not None and not cap.empty and "ann_shares" in q.columns:
        anns.append(q["ann_shares"].dropna())
    ann_any = (pd.concat(anns, axis=1).max(axis=1).reindex(q.index)
               if anns else pd.Series(index=q.index, dtype="datetime64[us]"))

    out = pd.DataFrame(index=q.index)

    def _ttm(col: str) -> None:
        if col not in q.columns:
            return
        s = pd.to_numeric(q[col], errors="coerce")
        val = s.rolling(4, min_periods=4).sum()
        av = _rolling_ann_max(ann_any, 4)
        key = {"q_rev": "fund:revenue", "q_ni": "fund:net_income", "q_cfo": "fund:cfo",
               "q_capex": "fund:capex", "q_oper": "fund:operating_income"}[col]
        out[key] = val.to_numpy()
        out["ann_" + key] = av.to_numpy()

    for col in ("q_rev", "q_ni", "q_cfo", "q_capex", "q_oper"):
        _ttm(col)

    assets = pd.to_numeric(q["assets"], errors="coerce") if "assets" in q.columns else None
    equity = pd.to_numeric(q["equity"], errors="coerce") if "equity" in q.columns else None

    # 毛利/总资产（FF gross profitability）：单季毛利 TTM 之和 / 总资产
    if assets is not None and gp_cum is not None:
        gp_single = _dequarter(gp_cum)
        gp_ttm = gp_single.rolling(4, min_periods=4).sum()
        if gp_ttm.notna().any():
            out["fund:gross_profitability"] = (gp_ttm / assets).to_numpy()
            out["ann_fund:gross_profitability"] = _rolling_ann_max(ann_any, 4).to_numpy()
            # 中间量留给守卫交叉验证（不进面板）
            out["_gp_ttm"] = gp_ttm.to_numpy()

    for col, key in (("assets", "fund:total_assets"), ("equity", "fund:total_equity"),
                     ("cash", "fund:cash"), ("shares", "fund:shares_diluted")):
        if col in q.columns and pd.to_numeric(q[col], errors="coerce").notna().any():
            out[key] = pd.to_numeric(q[col], errors="coerce").to_numpy()
            out["ann_" + key] = ann_any.to_numpy()

    ni_ttm = out.get("fund:net_income")
    if ni_ttm is not None and assets is not None:
        out["fund:roa"] = (ni_ttm / assets).to_numpy()
        out["ann_fund:roa"] = out.get("ann_fund:net_income", ann_any).to_numpy() \
            if "ann_fund:net_income" in out else ann_any.to_numpy()
    if ni_ttm is not None and equity is not None:
        out["fund:roe"] = (ni_ttm / equity).to_numpy()
        out["ann_fund:roe"] = out.get("ann_fund:net_income", ann_any).to_numpy() \
            if "ann_fund:net_income" in out else ann_any.to_numpy()
    if "liab" in q.columns and equity is not None:
        out["fund:leverage"] = (pd.to_numeric(q["liab"], errors="coerce") / equity).to_numpy()
        out["ann_fund:leverage"] = ann_any.to_numpy()
    if ni_ttm is not None and "fund:cfo" in out and assets is not None:
        out["fund:accruals"] = ((ni_ttm - out["fund:cfo"]) / assets).to_numpy()
        out["ann_fund:accruals"] = _rolling_ann_max(ann_any, 4).to_numpy()

    def _yoy(series: pd.Series | None) -> np.ndarray:
        if series is None:
            return np.full(len(q), np.nan)
        s = pd.to_numeric(series, errors="coerce")
        return (s / s.shift(4) - 1.0).to_numpy()

    out["fund:asset_growth"] = _yoy(assets)
    out["ann_fund:asset_growth"] = ann_any.to_numpy()
    out["fund:earnings_growth"] = _yoy(ni_ttm)
    out["ann_fund:earnings_growth"] = (out["ann_fund:net_income"].to_numpy()
                                       if "ann_fund:net_income" in out else ann_any.to_numpy())
    out["fund:revenue_growth"] = _yoy(out.get("fund:revenue"))
    out["ann_fund:revenue_growth"] = (out["ann_fund:revenue"].to_numpy()
                                      if "ann_fund:revenue" in out else ann_any.to_numpy())

    out = out[(out.index >= start - pd.Timedelta(days=900)) & (out.index <= end)]
    return out


# ── 宽表入口 ────────────────────────────────────────────────────────────────


def load_fundamental_panel(
    codes: Sequence[str],
    start: str,
    end: str | None = None,
    *,
    calendar: Sequence[str] | None = None,
) -> dict[str, pd.DataFrame]:
    """返回 `{fund:xxx: 宽表(index=交易日, columns=code)}`（PIT，单位元/股）。"""
    cs = [str(c).upper() for c in codes if c]
    if not cs:
        return {}
    end_s = end or _data.trading_days("20150101", "20991231")[-1]
    cal = list(calendar) if calendar is not None else list(_data.trading_days(
        str(pd.Timestamp(start).strftime("%Y%m%d")), str(pd.Timestamp(end_s).strftime("%Y%m%d"))))
    if not cal:
        return {}
    t0 = pd.Timestamp(min(cal))
    t1 = pd.Timestamp(max(cal))
    since = (t0 - pd.Timedelta(days=1100)).strftime("%Y%m%d")
    until = pd.Timestamp(end_s).strftime("%Y%m%d") + "9999"

    with _ro(FIN_TS_DB) as con:
        fs = _query(con, "SELECT code,end_date,ann_date,available_at,total_revenue,n_income,"
                         "total_hldr_eqy_exc_min_int,total_share,total_assets,net_cash_operate "
                         "FROM financials_ts WHERE code IN (%s) AND end_date>=? AND end_date<=? "
                         "ORDER BY code,end_date", cs, (since, until))
    with _ro(FIN_DB) as con:
        bal = _query(con, "SELECT code,m_timetag,m_anntime,cash_equivalents,tot_liab FROM balance "
                          "WHERE code IN (%s) AND m_timetag>=? AND m_timetag<=? ORDER BY code,m_timetag",
                     cs, (since, until))
        cf = _query(con, "SELECT code,m_timetag,m_anntime,cash_pay_acq_const_fiolta FROM cashflow "
                         "WHERE code IN (%s) AND m_timetag>=? AND m_timetag<=? ORDER BY code,m_timetag",
                    cs, (since, until))
        inc = _query(con, "SELECT code,m_timetag,m_anntime,oper_profit FROM income "
                          "WHERE code IN (%s) AND m_timetag>=? AND m_timetag<=? ORDER BY code,m_timetag",
                     cs, (since, until))
        ps = _query(con, "SELECT code,m_timetag,m_anntime,gross_margin FROM pershare_index "
                         "WHERE code IN (%s) AND m_timetag>=? AND m_timetag<=? ORDER BY code,m_timetag",
                    cs, (since, until))
        cap = _query(con, "SELECT code,m_timetag,m_anntime,total_capital FROM capital "
                          "WHERE code IN (%s) AND m_timetag>=? AND m_timetag<=? ORDER BY code,m_timetag",
                     cs, (since, until))

    def _by_code(df: pd.DataFrame) -> dict[str, pd.DataFrame]:
        if df is None or df.empty:
            return {}
        return {str(c): g.reset_index(drop=True) for c, g in df.groupby("code")}

    fs_m, bal_m, cf_m, inc_m, ps_m, cap_m = map(_by_code, (fs, bal, cf, inc, ps, cap))
    idx = pd.DatetimeIndex(pd.to_datetime(cal)).astype("datetime64[us]")
    frames: dict[str, pd.DataFrame] = {k: pd.DataFrame(index=idx, columns=cs, dtype=float)
                                       for k in FUND_KEYS}
    for code in cs:
        try:
            one = _assemble_one(code, fs_m.get(code), bal_m.get(code), cf_m.get(code),
                                inc_m.get(code), cap_m.get(code), ps_m.get(code), t0, t1)
        except Exception:  # noqa: BLE001  （单只解析失败不该毁掉整批）
            continue
        if one.empty:
            continue
        for k in FUND_KEYS:
            if k not in one.columns:
                continue
            ann = one.get("ann_" + k)
            s = pd.DataFrame({"ann": pd.to_datetime(ann.values).astype("datetime64[us]"),
                              "v": one[k].values})
            s = s.dropna(subset=["ann"]).sort_values("ann").drop_duplicates("ann", keep="last")
            if s.empty:
                continue
            pos = pd.merge_asof(pd.DataFrame({"d": idx}), s, left_on="d", right_on="ann",
                                direction="backward")
            frames[k][code] = pos["v"].to_numpy()
    for k, f in frames.items():
        f.index = [str(x)[:10] for x in f.index]
    return {k: v for k, v in frames.items() if not v.empty}


# ── 估值 & 行业 ─────────────────────────────────────────────────────────────


def load_valuation_panel(codes: Sequence[str], start: str, end: str | None = None,
                         *, calendar: Sequence[str] | None = None) -> dict[str, pd.DataFrame]:
    """`{val:pb, val:ps_ttm, val:dv_ttm}`（日频；dv 由近 12 个月每 10 股派息 / 10 / 收盘 得到）。"""
    cs = [str(c).upper() for c in codes if c]
    if not cs:
        return {}
    end_s = end or _data.trading_days("20150101", "20991231")[-1]
    cal = list(calendar) if calendar is not None else list(_data.trading_days(
        str(pd.Timestamp(start).strftime("%Y%m%d")), str(pd.Timestamp(end_s).strftime("%Y%m%d"))))
    if not cal:
        return {}
    idx = pd.DatetimeIndex(pd.to_datetime(cal)).astype("datetime64[us]")
    with _ro(VAL_DB) as con:
        raw = _query(con, "SELECT date,code,pb_mrq,ps_ttm,close FROM valuation_daily "
                          "WHERE code IN (%s) AND date>=? AND date<=?",
                     cs, (str(cal[0]), str(cal[-1])))
    out: dict[str, pd.DataFrame] = {
        "val:pb": pd.DataFrame(index=idx, columns=cs, dtype=float),
        "val:ps_ttm": pd.DataFrame(index=idx, columns=cs, dtype=float),
        "val:dv_ttm": pd.DataFrame(index=idx, columns=cs, dtype=float),
    }
    if raw.empty:
        return {}
    raw["dt"] = pd.to_datetime(raw["date"].astype(str).str.slice(0, 10)).astype("datetime64[us]")
    with _ro(FIN_DB) as con:
        div = _query(con, "SELECT code,time,interest FROM dividend_factors "
                          "WHERE code IN (%s) AND type IN ('1','11') AND time>=?",
                     cs, ((idx[0] - pd.Timedelta(days=400)).strftime("%Y-%m-%d"),))
    div_by: dict[str, pd.DataFrame] = {}
    if not div.empty:
        div["dt"] = pd.to_datetime(div["time"].astype(str).str.slice(0, 10)).astype("datetime64[us]")
        div["dps"] = pd.to_numeric(div["interest"], errors="coerce") / 10.0
        div = div.dropna(subset=["dt", "dps"])
        for c, g in div.groupby("code"):
            div_by[str(c)] = g.sort_values("dt")[["dt", "dps"]]
    for code, g in raw.groupby("code"):
        g = g.sort_values("dt").drop_duplicates("dt", keep="last").set_index("dt")
        g = g.reindex(idx)
        out["val:pb"][code] = pd.to_numeric(g["pb_mrq"], errors="coerce").to_numpy()
        out["val:ps_ttm"][code] = pd.to_numeric(g["ps_ttm"], errors="coerce").to_numpy()
        dv = pd.Series(0.0, index=idx)
        dg = div_by.get(str(code))
        if dg is not None and len(dg):
            for _, row in dg.iterrows():
                d0 = row["dt"]
                if d0 < idx[0] - pd.Timedelta(days=365):
                    continue
                mask = (idx >= d0) & (idx < d0 + pd.Timedelta(days=365))
                dv.loc[mask] = dv.loc[mask] + float(row["dps"])
        close = pd.to_numeric(g["close"], errors="coerce")
        out["val:dv_ttm"][code] = (dv / close.replace(0.0, np.nan)).to_numpy()
    for k, f in out.items():
        f.index = [str(x)[:10] for x in f.index]
    return out


def load_sector(codes: Sequence[str], calendar: Sequence[str]) -> pd.DataFrame:
    """行业分组（`stock_basic.industry`，静态口径）→ 宽表(index=交易日, columns=code)。"""
    cs = [str(c).upper() for c in codes if c]
    if not cs or not BASIC_DB.is_file():
        return pd.DataFrame()
    with _ro(BASIC_DB) as con:
        rows = _query(con, "SELECT code,industry FROM stock_basic WHERE code IN (%s)", cs)
    if rows.empty:
        return pd.DataFrame()
    m = {str(r["code"]).upper(): (r["industry"] or "") for r in rows.to_dict("records")}
    idx = pd.DatetimeIndex(pd.to_datetime(list(calendar))).astype("datetime64[us]")
    return pd.DataFrame({c: [m.get(c, "")] * len(idx) for c in cs}, index=idx)


# ── 挂到因子面板 ───────────────────────────────────────────────────────────


def attach(panel: dict[str, Any], *, with_sector: bool = True) -> dict[str, Any]:
    """把 `fund:*` / `val:*`（可选 `sector`）挂进因子面板；不覆盖已有键。"""
    close = panel.get("close")
    if close is None or close.empty:
        return panel
    codes = [str(c) for c in close.columns]
    cal = [str(x)[:10] for x in close.index]
    start, end = cal[0], cal[-1]
    got: dict[str, pd.DataFrame] = {}
    if not all(k in panel for k in FUND_KEYS):
        got.update(load_fundamental_panel(codes, start, end, calendar=cal))
    if not all(k in panel for k in VAL_KEYS):
        got.update(load_valuation_panel(codes, start, end, calendar=cal))
    if with_sector and (panel.get("sector") is None):
        sec = load_sector(codes, cal)
        if not sec.empty:
            got["sector"] = sec
    idx = pd.DatetimeIndex(pd.to_datetime(cal)).astype("datetime64[us]")
    for k, df in got.items():
        if df is None or df.empty:
            continue
        d = df.copy()
        # 本模块的宽表出口统一用字符串日期（与 `data.load_panel` 一致），
        # 对齐前要转回 DatetimeIndex，否则 reindex 会全 NaN（踩过一次）。
        d.index = pd.DatetimeIndex(pd.to_datetime(d.index)).astype("datetime64[us]")
        d = d.reindex(index=idx, columns=codes)
        d.index = close.index
        panel.setdefault(k, d)
    panel["_meta"] = {
        **(panel.get("_meta") or {}),
        "fundamental_source": "financials_ts(累计,ann_date 审计) + finance_ext(单季/capex/cash/oper_profit/"
                              "毛利率) + valuation.db(日频) + dividend_factors(除权日) + stock_basic(行业静态)",
        "fundamental_keys": sorted(k for k in got if k.startswith("fund:")),
        "valuation_keys": sorted(k for k in got if k.startswith("val:")),
        "pit_rule": "先判累计/单季→差分成单季；TTM=最近4个已公告单季；可用日=4季最晚公告日",
        "proxy_notes": ["fund:gross_profitability 用毛利率(%)×营收TTM/总资产（成本列缺失）",
                        "sector 为当前行业分类，非历史行业"],
    }
    return panel
