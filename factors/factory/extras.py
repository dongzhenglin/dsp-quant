# -*- coding: utf-8 -*-
r"""factors/factory/extras.py — 因子工厂**扩展数据面板**（OHLCV/换手之外的新赛道）★2026-10-05

## 定位
把「新数据域」（两融 / 龙虎榜 / 股东户数 / 机构持仓 / …）接成与 `panel.py::load_panel`
**同形**的宽表（index=交易日 str，columns=池内代码），供 `features.py` 的叶子直接消费。
**词表开关在 `config/factor_factory.yaml` 的 `extras.enabled`**；本文件只做注册与分发
（AGENTS.md「全部模块动态化」：会变的东西进配置，代码只读取与分发）。

## 三条硬纪律（与 `features.py` 逐字一致，勿改）
1. **不做截面 rank** —— rank 交给算子 `RANK`/`ZSCORE` 显式表达；
2. **不凭空填 0** —— `NULL` = 上游没给 ⇒ **保留 NaN**。★唯一例外：「**事件型域**的
   "当日未发生"语义」（例：某股当日没上龙虎榜）。此例外**必须同时确认该日该域确有数据覆盖**
   （本模块用「表覆盖区间」判定，见 `_event_zero_semantics`），且必须在 `note` 里写明。
   先例：`factors/alt_data_factors.py::_lhb_grid` 的口径「无龙虎榜 = 0 净买强度，全截面可比」。
3. **不进未来函数** —— 日频披露类（两融/龙虎榜）一律**保守右移 1 个交易日**（`shift=1`：
   当日盘后披露 ⇒ 次日才可用）；带 `ann_date`/`avail_date` 的（股东户数）按**公告日 PIT**
   对齐后 `ffill`（先例：`alt_data_factors.py::_gdhs_pit`）。

## 口径来源（复用既有实现，**不另发明**）
* 两融：单位见 `data/data_contract.py::rzrq_stock.db::margin_stock` —— 金额 **CNY（元）**、
  `slo_volume` 为**股**；★`code` 两种格式并存（`600519.SH` 与 `600519`）⇒ 一律 `substr(code,1,6)`
  归一后再 join；★该表**无 PK/UNIQUE**，同日同码可能多行 ⇒ 取数后按 (date,code) 求和（见 `_agg`）。
* 龙虎榜：`data/cache/lhb_full.db::lhb_detail`（date, code, net_buy, buy_amount, sell_amount,
  lhb_amount；2010-01-04 起，2005-2009 已回补）——SQL 与口径照抄 `_lhb_grid`。
* 股东户数：`data/cache/gdhs_full.db::gdhs`（code, period, ann_date, holder_num,
  holder_num_prev, holder_chg_pct）——PIT 写法照抄 `_gdhs_pit`。

## 用法
    from factors.factory.extras import build_extras, EXTRA_REGISTRY
    ex, failed = build_extras(["mgn_rz_balance", "lhb_net_buy"], codes, cal)
    # failed = {字段: 原因}（缺库/缺表/缺列/全空 ⇒ 如实记录，绝不静默编造）
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(BASE))

from data.ro_connect import connect_ro                          # noqa: E402

__all__ = ["EXTRA_REGISTRY", "register_extra", "build_extras", "extra_names",
           "EXTRA_FIELDS_BY_SOURCE"]

CACHE = BASE / "data" / "cache"

EXTRA_REGISTRY: dict[str, dict] = {}


def register_extra(name: str, cn: str, family: str, unit: str, source: str,
                   shift: int = 1, note: str = ""):
    """注册扩展面板字段。`source` = `库文件::表名`（报告与复算要能追溯到具体库表）。"""
    def deco(fn):
        EXTRA_REGISTRY[name] = {"name": name, "fn": fn, "cn": cn, "family": family,
                                "unit": unit, "source": source, "shift": int(shift),
                                "note": note}
        return fn
    return deco


# ---------------------------------------------------------------- 工具
def _codes6(codes) -> list[str]:
    """池内代码 → 6 位裸码（跨库 join 前必须归一，AGENTS.md 数据边界第 4 条）。"""
    return [str(c).split(".")[0].zfill(6) for c in codes]


def _blank(cal, codes) -> pd.DataFrame:
    return pd.DataFrame(np.nan, index=list(cal), columns=list(codes), dtype=float)


def _num(s) -> pd.Series:
    return pd.to_numeric(s, errors="coerce")


def _agg(df: pd.DataFrame, value="value", how="sum") -> pd.DataFrame:
    """按 (date, code) 聚合后 → 长表（★两融/龙虎榜都可能同日同码多行）。"""
    g = df.groupby(["date", "code"], as_index=False)[value].agg(how)
    return g


def _grid(rows: list[tuple], cal, codes, agg: str = "sum") -> pd.DataFrame:
    """[(date, code6, value)] → 宽表（index=cal, columns=codes；缺失保持 NaN）。

    `agg` 的选择**不是细节**：金额/数量类同日同码多行应 `sum`（两融无 PK/UNIQUE、龙虎榜可多行），
    而**比率类**（估值 PE/PB/PS）同码多源应 `mean` —— 求和会把 19 倍 PE 直接加成 38 倍。
    """
    out = _blank(cal, codes)
    if not rows:
        return out
    df = pd.DataFrame(rows, columns=["date", "code", "value"])
    df["value"] = _num(df["value"])
    df = df.dropna(subset=["date", "code"])
    if df.empty:
        return out
    piv = df.pivot_table(index="date", columns="code", values="value", aggfunc=agg)
    piv = piv.reindex(index=list(cal), columns=_codes6(codes))
    piv.columns = list(codes)
    return piv.astype(float)


def _shift_in_trading_days(df: pd.DataFrame, n: int) -> pd.DataFrame:
    """按**交易日**右移 n 格（保守 PIT：当日盘后披露 ⇒ 次日可用）。"""
    return df.shift(int(n)) if n else df


def _pit_ffill(rows: list[tuple], cal, codes) -> pd.DataFrame:
    """[(ann_date, code6, value)] → 按**公告日**对齐到交易日并 ffill（PIT，先例 `_gdhs_pit`）。

    ★实现要点：索引取「交易日 ∪ 公告日」的并集再 ffill，最后裁回交易日 —— 这样**公告日不是交易日**
    （周末/节假日披露）时，其值从**下一个交易日**起可见，不会前漏也不会后漏。
    """
    out = _blank(cal, codes)
    if not rows:
        return out
    df = pd.DataFrame(rows, columns=["ann_date", "code", "value"])
    df["value"] = _num(df["value"])
    df = df.dropna(subset=["ann_date", "code", "value"])
    if df.empty:
        return out
    df["code"] = df["code"].astype(str).str.zfill(6)
    df = df.sort_values(["code", "ann_date"]).drop_duplicates(["ann_date", "code"], keep="last")
    piv = df.pivot_table(index="ann_date", columns="code", values="value", aggfunc="last")
    piv = piv.reindex(columns=_codes6(codes))
    idx = sorted(set(map(str, cal)) | set(map(str, piv.index)))
    piv = piv.reindex(idx).ffill().reindex(list(cal))
    piv.columns = list(codes)
    return piv.astype(float)


def _table_span(db: Path, table: str, date_col: str = "date") -> tuple[str | None, str | None]:
    """该库表的**覆盖区间**（min/max 日期）—— 事件型域判「当日未发生」是否可写成 0 的依据。"""
    try:
        con = connect_ro(db, timeout=30)
        try:
            r = con.execute(f"SELECT MIN({date_col}), MAX({date_col}) FROM {table}").fetchone()
            return (str(r[0])[:10] if r and r[0] else None, str(r[1])[:10] if r and r[1] else None)
        finally:
            con.close()
    except Exception:                                              # noqa: BLE001
        return (None, None)


def _ro(db: Path):
    return connect_ro(db, timeout=60)


def _pool_in(codes) -> tuple[str, list[str]]:
    """把「只要池内股票」**下推到 SQL**（返回 `?,?,…` 片段与参数）。

    ★为什么必须下推：`valuation_daily` / `moneyflow_daily` 在窗口内各有 **~780 万行**，
    全量拉回再在 pandas 里 `groupby+pivot` 会让一轮工厂的面板装载从 ~150s 涨到 ~500s
    （实测一轮总时长 314s → **846s** 的主因）。下推后只回池内 ~300 只的行（约 1/18）。
    ★注意：`substr(code,1,6)` 是**函数**，用不上 `(code,date)` 索引 —— 但这两张表的查询本就
    按日期范围扫，收益来自「少回 94% 的行」，不在索引。
    """
    c6 = sorted({str(c).split(".")[0].zfill(6) for c in (codes or [])})
    return ",".join("?" * len(c6)), c6


# ================================================================ ① 两融（margin_stock）
# 覆盖：2010-03-31 起（2016 前为回补），日频；金额 CNY、融券量为股。
MGN_DB = CACHE / "rzrq_stock.db"
MGN_SQL = ("SELECT date, substr(code,1,6) AS c6, {col} AS v FROM margin_stock "
           "WHERE date>=? AND date<=? AND {col} IS NOT NULL AND substr(code,1,6) IN ({ph})")


def _margin_col(col: str):
    def _load(codes, cal) -> pd.DataFrame:
        if not cal:
            return _blank(cal, codes)
        ph, c6 = _pool_in(codes)
        con = _ro(MGN_DB)
        try:
            df = pd.read_sql_query(MGN_SQL.format(col=col, ph=ph), con,
                                   params=(str(cal[0]), str(cal[-1]), *c6))
        finally:
            con.close()
        # ★无 PK/UNIQUE ⇒ 同日同码多行时求和（金额列可加；见 data_contract 的 note）
        rows = list(df.groupby(["date", "c6"], as_index=False)["v"].sum().itertuples(
            index=False, name=None))
        return _grid(rows, cal, codes)
    return _load


for _n, _cn, _col, _unit, _family, _note in [
    ("mgn_rz_balance", "融资余额", "finance_balance", "CNY", "资金",
     "两融：融资余额（多头的杠杆存量）。单位 CNY（元）——★2026-10-02 已由万元修正为元"),
    ("mgn_rz_buy", "融资买入额", "finance_buy", "CNY", "资金",
     "两融：当日融资买入额（杠杆增量，比余额更敏感）"),
    ("mgn_rz_net", "融资净买入", "finance_net", "CNY", "资金",
     "两融：融资净买入额（买入−偿还；修复后的列语义，勿按列名直觉推）"),
    ("mgn_slo_volume", "融券余量", "slo_volume", "share", "资金",
     "两融：融券余量（股）——空头存量；与融资余额方向相反"),
]:
    register_extra(_n, _cn, _family, _unit, "rzrq_stock.db::margin_stock", shift=1,
                   note=_note)(_margin_col(_col))


# ================================================================ ② 龙虎榜（lhb_detail）
LHB_DB = CACHE / "lhb_full.db"
_LHB_SPAN = _table_span(LHB_DB, "lhb_detail")


def _mask_event_zero(g: pd.DataFrame, span: tuple | None = None) -> pd.DataFrame:
    """事件型域的「当日未发生 = 0」：**只在该日落在表覆盖区间内**才把 NaN 写成 0。

    为什么必须加这层：`lhb_detail` 覆盖 2010-01-04 起，若把「不在行里」一律当 0，
    就会出现「**表还没开始的日子也报 0 次上榜**」这种编造；反之若一律不写 0，
    「没上榜」这条**真实信息**（绝大多数股票绝大多数日子都没上榜）就丢了。
    ⇒ 折中且可解释：区间内 = 0（真信息），区间外 = NaN（不知道）。
    """
    lo, hi = (span if span is not None else _LHB_SPAN)
    if not lo or not hi:
        return g
    inside = pd.Series([lo <= str(d)[:10] <= hi for d in g.index], index=g.index)
    return g.where(~inside, g.fillna(0.0))


def _lhb_col(col: str):
    def _load(codes, cal) -> pd.DataFrame:
        if not cal:
            return _blank(cal, codes)
        ph, c6 = _pool_in(codes)
        con = _ro(LHB_DB)
        try:
            df = pd.read_sql_query(
                f"SELECT date, substr(code,1,6) AS c6, {col} AS v FROM lhb_detail "
                f"WHERE date>=? AND date<=? AND substr(code,1,6) IN ({ph})",
                con, params=(str(cal[0]), str(cal[-1]), *c6))
        finally:
            con.close()
        df["v"] = _num(df["v"])
        df = df.dropna(subset=["date"])
        rows = list(df.groupby(["date", "c6"], as_index=False)["v"].sum().itertuples(
            index=False, name=None))
        return _mask_event_zero(_grid(rows, cal, codes))
    return _load


for _n, _cn, _col, _note in [
    ("lhb_net_buy", "龙虎榜净买额", "net_buy",
     "龙虎榜：当日净买额（买−卖）。★事件型：当日**未上榜 = 0**（口径与 "
     "factors/alt_data_factors.py::_lhb_grid 一致），仅在该日处于表覆盖区间内才写 0，表外为 NaN"),
    ("lhb_amount", "龙虎榜成交额", "lhb_amount",
     "龙虎榜：当日榜上成交额（买卖总额口径，见 alt_data_factors 同名列）"),
]:
    register_extra(_n, _cn, "资金", "CNY", "lhb_full.db::lhb_detail", shift=1,
                   note=_note)(_lhb_col(_col))


def _lhb_on(codes, cal) -> pd.DataFrame:
    """当日是否登榜（0/1）—— 事件型里**最干净**的叶子：不涉及金额单位。"""
    if not cal:
        return _blank(cal, codes)
    ph, c6 = _pool_in(codes)
    con = _ro(LHB_DB)
    try:
        df = pd.read_sql_query(
            "SELECT date, substr(code,1,6) AS c6, COUNT(*) AS v FROM lhb_detail "
            f"WHERE date>=? AND date<=? AND substr(code,1,6) IN ({ph}) GROUP BY date, c6",
            con, params=(str(cal[0]), str(cal[-1]), *c6))
    finally:
        con.close()
    return _mask_event_zero((_grid(list(df.itertuples(index=False, name=None)), cal, codes) > 0)
                            .astype(float))


register_extra("lhb_on", "当日登榜(0/1)", "资金", "flag", "lhb_full.db::lhb_detail", shift=1,
               note="龙虎榜：当日上榜则 1、未上榜 0（表外 NaN）。计数/占比类叶子用它最稳（无单位风险）")(
    _lhb_on)


# ================================================================ ③ 股东户数（gdhs，按公告日 PIT）
GDHS_DB = CACHE / "gdhs_full.db"


def _gdhs_col(col: str):
    def _load(codes, cal) -> pd.DataFrame:
        if not cal:
            return _blank(cal, codes)
        con = _ro(GDHS_DB)
        try:
            df = pd.read_sql_query(
                f"SELECT ann_date, code AS c6, {col} AS v FROM gdhs "
                "WHERE ann_date<=? AND ann_date IS NOT NULL", con, params=(str(cal[-1]),))
        finally:
            con.close()
        return _pit_ffill(list(df.itertuples(index=False, name=None)), cal, codes)
    return _load


for _n, _cn, _col, _unit, _note in [
    ("gdhs_chg_pct", "股东户数环比", "holder_chg_pct", "percent",
     "股东户数：环比变动（百分点单位=上游 percent）。★按 ann_date PIT 对齐后 ffill，无未来函数"),
    ("gdhs_holder_num", "股东户数", "holder_num", "household",
     "股东户数：绝对户数（须配合 scaling 使用，量纲大）"),
]:
    register_extra(_n, _cn, "筹码", _unit, "gdhs_full.db::gdhs", shift=0,
                   note=_note + "（shift=0：PIT 已按公告日对齐，不再右移）")(_gdhs_col(_col))


# ================================================================ ④ 估值（valuation_daily，日频快照）
# 覆盖：池内 299/300 只、2020-06-01~2026-09-30、7,415,701 行（reach 0.997）；全部列当日非空 5,121/5,121。
# ★单位：pe_ttm / pb_mrq / ps_ttm 均为**倍数**（无量纲）；同日同码多源时取 **mean**（比率不能求和）。
# ★已知口径陷阱：PE/PS 可为**负**（亏损股），负值不能直接当"便宜"⇒ 叶子用 **1/PE（EP）** 表达，
#   符号语义自洽（越负越差）；这也是估值因子的标准做法。
VAL_DB = CACHE / "valuation.db"


def _daily_ratio_col(table: str, col: str, agg: str = "mean"):
    def _load(codes, cal) -> pd.DataFrame:
        if not cal:
            return _blank(cal, codes)
        ph, c6 = _pool_in(codes)
        con = _ro(VAL_DB)
        try:
            df = pd.read_sql_query(
                f"SELECT date, substr(code,1,6) AS c6, {col} AS v FROM {table} "
                f"WHERE date>=? AND date<=? AND {col} IS NOT NULL AND substr(code,1,6) IN ({ph})",
                con, params=(str(cal[0]), str(cal[-1]), *c6))
        finally:
            con.close()
        rows = list(df.groupby(["date", "c6"], as_index=False)["v"].mean().itertuples(
            index=False, name=None))
        return _grid(rows, cal, codes, agg=agg)
    return _load


for _n, _cn, _col, _note in [
    ("val_pe_ttm", "市盈率TTM", "pe_ttm", "估值：PE(TTM)，倍数；★可为负（亏损股）"),
    ("val_pb_mrq", "市净率MRQ", "pb_mrq", "估值：PB(MRQ)，倍数"),
    ("val_ps_ttm", "市销率TTM", "ps_ttm", "估值：PS(TTM)，倍数"),
]:
    register_extra(_n, _cn, "估值", "ratio", "valuation.db::valuation_daily", shift=1,
                   note=_note + "；日频快照 ⇒ 保守 shift=1")(_daily_ratio_col("valuation_daily", _col))


# ================================================================ ⑤ 资金流（moneyflow_daily，日频）
# 覆盖：池内 300/300 只、2020-06-01~2026-09-30、7,805,595 行（reach 1.000）。
# ★单位：main_net / xlarge_net 为 **CNY（元）**（见 data/data_contract.py::moneyflow.db::moneyflow_daily）。
# ★★**故意不使用 `main_ratio` 列**：契约明写"**同一列还混了两个上游**"（新浪给小数、
#   东财 push2his 给百分数且入库前需 /100）⇒ 该列历史上可能混口径。我们**自己算**净流入/成交额，
#   用面板里同源的 `amount` 当分母，彻底绕开这个坑（比率口径自洽、可复算）。
MF_DB = CACHE / "moneyflow.db"


def _mf_col(col: str):
    def _load(codes, cal) -> pd.DataFrame:
        if not cal:
            return _blank(cal, codes)
        ph, c6 = _pool_in(codes)
        con = _ro(MF_DB)
        try:
            df = pd.read_sql_query(
                f"SELECT date, substr(code,1,6) AS c6, {col} AS v FROM moneyflow_daily "
                f"WHERE date>=? AND date<=? AND {col} IS NOT NULL AND substr(code,1,6) IN ({ph})",
                con, params=(str(cal[0]), str(cal[-1]), *c6))
        finally:
            con.close()
        # 金额类：同日同码聚合用 **sum**（若上游给了多行，求和才是当日总量）
        rows = list(df.groupby(["date", "c6"], as_index=False)["v"].sum().itertuples(
            index=False, name=None))
        return _grid(rows, cal, codes, agg="sum")
    return _load


for _n, _cn, _col, _note in [
    ("mf_main_net", "主力净流入", "main_net", "资金流：主力（大单+超大单）净流入，CNY"),
    ("mf_xlarge_net", "超大单净流入", "xlarge_net", "资金流：超大单净流入，CNY（与主力高度相关，作补充）"),
]:
    register_extra(_n, _cn, "资金流", "CNY", "moneyflow.db::moneyflow_daily", shift=1,
                   note=_note + "；日频盘后 ⇒ shift=1")(_mf_col(_col))


# ================================================================ ⑥ 股东户数/机构（finance_ext.db::holder_num）★第四批
# ★为什么用这张表而不是 gdhs：它多了**机构维度**（`institution_count` 机构家数、`institution_holdings` 机构持股数），
#   与 gdhs 的「股东户数环比」是**不同信号**。
# ★★PIT：本表**只有报告期末**（`period`），可用日必须取**公告日** —— 真列是
#   `m_anntime`（97.18% 的 `ann_date` 为 NULL，见数据边界第 32 条），故：
#       avail = COALESCE(m_anntime, replace(ann_date,'-',''))
#   ★另：`(code, period)` 有重复（实测 4,420 组）⇒ 先按 period 取**最新公告**那一行，再做 PIT-ffill。
HN_DB = CACHE / "finance_ext.db"


def _hn_col(val_col: str):
    def _load(codes, cal) -> pd.DataFrame:
        if not cal:
            return _blank(cal, codes)
        con = _ro(HN_DB)
        try:
            df = pd.read_sql_query(
                f"SELECT substr(code,1,6) AS c6, period AS pd_, "
                f"COALESCE(m_anntime, replace(ann_date,'-','')) AS av, {val_col} AS v "
                f"FROM holder_num WHERE {val_col} IS NOT NULL", con)
        finally:
            con.close()
        df["av"] = df["av"].astype(str).str.replace("-", "", regex=False).str.strip()
        df = df[df["av"].str.len() == 8]
        df["av"] = (df["av"].str[:4] + "-" + df["av"].str[4:6] + "-" + df["av"].str[6:8])
        # (code, period) → 取最新公告日的行（同日多行取最后），保证"一行一期"
        df = df.sort_values(["c6", "pd_", "av"]).drop_duplicates(["c6", "pd_"], keep="last")
        rows = list(zip(df["av"], df["c6"], df["v"]))
        return _pit_ffill(rows, cal, codes)          # shift=0：PIT 已按公告日对齐
    return _load


for _n, _cn, _col, _unit, _note in [
    ("hn_insti_count", "机构持有家数", "institution_count", "count",
     "机构持仓：持有该股的机构**家数**（东财口径；★PIT 用公告日 m_anntime/ann_date）"),
    ("hn_insti_holdings", "机构持股数", "institution_holdings", "share",
     "机构持仓：机构合计持股**股数**（量纲大，配 scaling/比值用）"),
]:
    register_extra(_n, _cn, "机构", _unit, "finance_ext.db::holder_num", shift=0,
                   note=_note + "；★本字段落在公告日（非报告期末），故 shift=0")(_hn_col(_col))


# ================================================================ ⑦ 交易状态（trading_status.db::trading_status_daily）★第四批
# 覆盖：2020-06 起 is_trading=0 **21,341 行**、risk_warning=1 **255,996 行**（池内 6,482 交易日全集）。
# ★边界（已在账本登记）：只覆盖**当前在市**标的 ⇒ 退市股的停牌/ST 历史拿不到；当日状态 ⇒ 保守 shift=1。
TS_DB = CACHE / "trading_status.db"


def _ts_col(col: str):
    def _load(codes, cal) -> pd.DataFrame:
        if not cal:
            return _blank(cal, codes)
        ph, c6 = _pool_in(codes)
        con = _ro(TS_DB)
        try:
            df = pd.read_sql_query(
                f"SELECT trade_date AS d, substr(code,1,6) AS c6, MAX({col}) AS v "
                f"FROM trading_status_daily WHERE trade_date>=? AND trade_date<=? "
                f"AND substr(code,1,6) IN ({ph}) GROUP BY d, c6",
                con, params=(str(cal[0]), str(cal[-1]), *c6))
        finally:
            con.close()
        return _grid(list(df.itertuples(index=False, name=None)), cal, codes, agg="max")
    return _load


for _n, _cn, _col, _unit, _note in [
    ("ts_is_trading", "当日是否交易", "is_trading", "flag",
     "交易状态：当日是否正常交易（0=停牌/未交易）。★两源并存时**官方口径优先**（写入器保证）"),
    ("ts_risk_warning", "风险警示", "risk_warning", "flag",
     "交易状态：风险警示标记（1=*ST/ST 等）"),
]:
    register_extra(_n, _cn, "交易状态", _unit, "trading_status.db::trading_status_daily", shift=1,
                   note=_note + "；当日状态 ⇒ 保守 shift=1")(_ts_col(_col))


# ================================================================ ⑧ 分红（stock_dividend.db::dividend）★第四批
# ★单位已核实：`fenhong` = **元 / 10 股（税前）**，不是每股
#   （实测 600519 除权除息日 280.24 / 239.57 / 276.73，全表 max 308.76 = 茅台"每 10 股派 308.76 元"；
#    若按每股派息则 600519 股息率约 24%，不可能）。
# ★事件型：`date` = **除权除息日**（事前已知，故 shift=1 只作保守）。表覆盖 1990-03-01 起 ⇒ 窗口内可写 0。
DVD_DB = CACHE / "stock_dividend.db"
_DVD_SPAN = _table_span(DVD_DB, "dividend")


def _dvd_col(col: str):
    def _load(codes, cal) -> pd.DataFrame:
        if not cal:
            return _blank(cal, codes)
        ph, c6 = _pool_in(codes)
        con = _ro(DVD_DB)
        try:
            df = pd.read_sql_query(
                f"SELECT date AS d, substr(code,1,6) AS c6, SUM({col}) AS v FROM dividend "
                f"WHERE date>=? AND date<=? AND {col} IS NOT NULL AND substr(code,1,6) IN ({ph}) "
                f"GROUP BY d, c6", con, params=(str(cal[0]), str(cal[-1]), *c6))
        finally:
            con.close()
        return _mask_event_zero(_grid(list(df.itertuples(index=False, name=None)), cal, codes),
                               span=_DVD_SPAN)
    return _load


register_extra("div_fenhong", "每股派息(每10股)", "分红", "CNY/10股",
               "stock_dividend.db::dividend", shift=1,
               note="分红：除权除息日的每 10 股派息（税前）。★事件型：当日无分红=0（表覆盖 1990-03 起，表内区间成立）"
               )(_dvd_col("fenhong"))


# ================================================================ ⑨ 只有「报告期末」的域：加**保守滞后**（★2026-10-06 第五批）
# ★问题：`insti_hold.db::insti_hold`（按 org_type 多行/期）与 `holders.db::free_holders`（十大流通股东）
#   **都只有报告期末、没有公告日** ⇒ 把期末当"可用日"就是**前视**（期末当天你不可能知道这期数据）。
# ★解法：可用日 = **期末 + `report_lag_days` 天**（默认 45，**配在 `config/factor_factory.yaml::extras`**，
#   不写死在代码里）。45 天是**保守假设**（定期报告披露期限：季报 1 个月、半年报/年报 2 个月）——
#   宁可晚看到，也不要早看到。
# ★单位已核实：`insti_hold.freeshares_ratio` 与 `free_holders.free_ratio` **都是百分数**（%）；
#   `insti_hold.hould_num` = 该机构类型的**持有家数**（上游拼写错误，＝hold_num）。
# ★聚合：`insti_hold` 同一 (code, report_date) 有**多个 org_type 行**（实测 132,194 组）⇒ 求和；
#   `free_holders` 同一 (code, end_date) 约 10 行（十大流通股东）⇒ 求和得"合计占比"。
IH_DB = CACHE / "insti_hold.db"
FH_DB = CACHE / "holders.db"
_DEFAULT_LAG_DAYS = 45


def report_lag_days() -> int:
    """读配置里的保守滞后天数（缺配置/解析失败 ⇒ 45 天兜底，绝不退化成 0）。"""
    try:
        import yaml
        cfg = BASE / "config" / "factor_factory.yaml"
        if cfg.exists():
            doc = yaml.safe_load(cfg.read_text(encoding="utf-8")) or {}
            v = (doc.get("extras") or {}).get("report_lag_days", _DEFAULT_LAG_DAYS)
            return int(v) if v is not None else _DEFAULT_LAG_DAYS
    except Exception:                                                 # noqa: BLE001
        pass
    return _DEFAULT_LAG_DAYS


def _lagged_period_col(db: Path, table: str, val_col: str, period_col: str,
                       agg: str = "sum", where: str = ""):
    def _load(codes, cal) -> pd.DataFrame:
        if not cal:
            return _blank(cal, codes)
        lag = report_lag_days()
        con = _ro(db)
        try:
            df = pd.read_sql_query(
                f"SELECT substr(code,1,6) AS c6, {period_col} AS pd_, {agg.upper()}({val_col}) AS v "
                f"FROM {table} WHERE {val_col} IS NOT NULL {where} GROUP BY c6, pd_", con)
        finally:
            con.close()
        if df.empty:
            return _blank(cal, codes)
        # 期末 + lag 天 = **可用日**（保守；期末当天不可用）
        avail = pd.to_datetime(df["pd_"].astype(str).str.slice(0, 10), errors="coerce") + pd.Timedelta(days=lag)
        df = df.assign(av=avail.dt.strftime("%Y-%m-%d")).dropna(subset=["av", "v"])
        rows = list(zip(df["av"], df["c6"], df["v"]))
        return _pit_ffill(rows, cal, codes)
    return _load


for _n, _cn, _col, _unit, _note in [
    ("ih_insti_ratio", "机构合计持股占比", "freeshares_ratio", "percent",
     "机构持仓（按 org_type 求和）：机构合计持股占流通股 **%**。"
     "★可用日 = 报告期末 + `report_lag_days`（默认 45）天，非期末当天 ⟹ 无前视"),
    ("ih_insti_cnt", "机构持有家数(汇总)", "hould_num", "count",
     "机构持仓：各机构类型持有家数之和（上游列名 `hould_num` 是拼写错误）。同上前置滞后"),
]:
    register_extra(_n, _cn, "机构", _unit, "insti_hold.db::insti_hold", shift=0,
                   note=_note + "；★同一 (code,期) 多 org_type 行已按 sum 聚合")(_lagged_period_col(
                       IH_DB, "insti_hold", _col, "report_date", agg="sum"))

register_extra("fh_top10_ratio", "十大流通股东合计占比", "筹码", "percent",
               "holders.db::free_holders", shift=0,
               note="十大流通股东合计持股占流通股 **%**（同一 (code,end_date) 约 10 行，按 sum 聚合）。"
                    "★可用日 = 期末 + `report_lag_days`（默认 45）天，非期末当天 ⟹ 无前视"
               )(_lagged_period_col(FH_DB, "free_holders", "free_ratio", "end_date", agg="sum"))


# ================================================================ ⑩ 窄窗口域：市场级宽度（sentiment_ext.db::market_breadth_kph）★第六批
# ★为什么必须配个股维度：这张表是**市场级**（每天一行、无个股维度）⇒ 直接做成叶子会**每股同值**，
#   `build_features` 会判「常量（面板内无截面差异）」而丢掉。先例（`factors/ext_levistock_factors.py`
#   的 `kph_breadth_beta`）的做法是**条件暴露**：市场级序列 × 个股 β ⇒ 横截面差异来自 β。
#   ⇒ 本装载器把市场级序列**广播**到所有列（dense），叶子再做 `beta60 × 宽度动量`。
# ★窗口边界（已在账本登记）：**2024-06-03 起**、快照式域（漏一天即永久缺口）⇒ 全窗口（2020-06 起）
#   分年覆盖率在 2020-2023 恒为 0 ⇒ **必须把评估窗口后移**（`--eval-start`）才可能过门槛。
MB_DB = CACHE / "sentiment_ext.db"


def _mkt_broadcast(expr: str, note: str = ""):
    def _load(codes, cal) -> pd.DataFrame:
        if not cal:
            return _blank(cal, codes)
        con = _ro(MB_DB)
        try:
            df = pd.read_sql_query(f"SELECT as_of AS d, {expr} AS v FROM market_breadth_kph "
                                   "WHERE as_of>=? AND as_of<=? ORDER BY d",
                                   con, params=(str(cal[0]), str(cal[-1])))
        finally:
            con.close()
        s = pd.Series(pd.to_numeric(df["v"], errors="coerce").values,
                      index=[str(x)[:10] for x in df["d"]]).groupby(level=0).last()
        s = s.reindex([str(d)[:10] for d in cal])
        out = pd.DataFrame(np.repeat(s.values[:, None], len(codes), axis=1),
                           index=list(cal), columns=list(codes), dtype=float)
        return out
    return _load


register_extra("mb_rise_ratio", "市场宽度·上涨占比", "宽度", "fraction",
               "sentiment_ext.db::market_breadth_kph", shift=1,
               note="市场级宽度：上涨家数 / (上涨+下跌+平盘)。★**每股同值**（市场级序列广播）⇒ "
                    "**不能单独当叶子**（会被判常量），必须与个股维度组合（如 `beta60 × 宽度动量`）。"
                    "★窗口 **2024-06-03 起**、快照式域 ⇒ 全窗口 2020-2023 覆盖为 0，"
                    "要用必须配 `--eval-start` 把评估窗口后移")(_mkt_broadcast(
                        "CAST(rise_num AS REAL) / NULLIF(rise_num + fall_num + COALESCE(flat_num,0), 0)"))


# ================================================================ ⑪ 龙虎榜**席位级**（lhb_dept_daily）★2026-10-06 第七批（R2）
# 定位：`lhb_detail` 只有**股票级**汇总；本域是**营业部/席位级**明细 ⇒ 能把当日资金拆成
#   「散户通道（东财·拉萨系营业部）」/「机构专用」/「北向（股通）」三类。
# ★★两条必须先懂的数据事实（2026-10-06 实测，脚本 `_tmp/_seat_*.py`，输出 `_tmp/_seat_*.txt`）：
#   1. **side 双边行重复 ⇒ 裸 SUM 是错的**：同一笔披露在 `side='buy'` 与 `side='sell'` 下**各存一份**
#      （`row_key` 不同，`buy/sell/net/dept_name` 完全相同）。全表 1,534,463 行里 746,002 行是双边行，
#      其中 242,704 行能找到 opposite-side 的完全副本 ⇒ 裸 `SUM(buy+sell)` 被抬高 **1.4964 倍**
#      （105.36 万亿 → 70.41 万亿）。本模块统一按
#      **`(trade_date, code, dept_name, buy, sell, net)` 去重**（= SQL `SELECT DISTINCT`）。
#      ★该口径经**股票级真值对拍**选定：池内 2023-2024 的 452 个股票日上，
#        D 口径精确吻合 `lhb_detail.net_buy` **424/452 = 93.81%**（中位比值 1.0000、均值 1.0025、MAE 0.267 亿），
#        而不去重只有 **42.04%**（均值比值 1.6474、MAE 0.910 亿）。
#   2. **榜单是 top-N 排名、不是全量分解**：`trade_id` = 一次上榜披露（distinct 154,356，约 5 买+5 卖 = 10 行）。
#      同一席位（尤其`机构专用`）可在一张榜里出现多行且金额不同 ⇒ 席位级求和**不等于**股票级净买
#      （残差 6.19% 的股票日即此因）。**引用席位级结论时必须带这条**。
# ★★第三条边界（决定本域在大市值池里能不能用）：池内（2020-12 流通市值 top300）龙虎榜**揭视频率极低** ——
#   2020-06-01~2026-09-30 只有 **1,971 个 (date,code)** / (1,539 交易日 × 300 只) = **0.427%**，
#   单只股票平均 **0.86 次/年**。⇒ 事件型字段在 99.57% 的股票日上是 0，比值类字段 99.57% 是 NaN。
# ★关键词规则**写在配置** `extras.seat_rules`（本文件只读、只分发；空关键词会被剔除，绝不退化成 LIKE '%%'）。
SEAT_DB = LHB_DB
SEAT_TABLE = "lhb_dept_daily"
_SEAT_SPAN = _table_span(SEAT_DB, SEAT_TABLE, "trade_date")
# ★兜底默认（先例 `report_lag_days`：宁可多一份与配置同值的兜底，也不要因为少一行 YAML
#   就让整条席位通道静默消失）。**权威来源仍是 config/factor_factory.yaml::extras.seat_rules**。
_DEFAULT_SEAT_RULES = {"retail": ["东方财富", "拉萨"], "institution": ["机构专用"],
                       "northbound": ["股通"]}


def seat_rules() -> dict:
    """读 `config/factor_factory.yaml::extras.seat_rules` 的席位关键词规则（缺配置/解析失败 ⇒ 兜底，不崩）。

    结构 `{"retail": [...], "institution": [...], "northbound": [...]}`；
    匹配语义 = `dept_name LIKE '%kw%'`，同类内 **OR**、类间独立（实测散户关键词与
    `机构专用`/`股通` 的词面交集均为 **0 行**，所以三类天然互斥）。
    """
    rules = {k: list(v) for k, v in _DEFAULT_SEAT_RULES.items()}
    try:
        import yaml
        cfg = BASE / "config" / "factor_factory.yaml"
        if cfg.exists():
            raw = ((yaml.safe_load(cfg.read_text(encoding="utf-8")) or {})
                   .get("extras") or {}).get("seat_rules") or {}
            for k in list(rules):
                v = raw.get(k)
                if isinstance(v, (list, tuple)):
                    rules[k] = [str(x) for x in v]
                elif isinstance(v, str) and v.strip():
                    rules[k] = [v]
    except Exception:                                                 # noqa: BLE001
        pass
    return {k: [w.strip() for w in v if str(w).strip()] for k, v in rules.items()}


def _kw_hit(names: pd.Series, kws: list[str]) -> pd.Series:
    """`dept_name LIKE '%kw%'` 的 OR 并集；**空关键词表 ⇒ 全 False**（绝不退化成"匹配全部"）。"""
    m = pd.Series(False, index=names.index)
    s = names.fillna("").astype(str)
    for kw in kws or []:
        if kw:
            m |= s.str.contains(kw, regex=False)
    return m


_SEAT_CACHE: dict = {}


def _seat_agg(codes, cal) -> pd.DataFrame:
    """席位级 → 每 (date, code) 聚合：`d, c6, retail_net, inst_net, amt`（**已按业务元组去重**）。

    `amt` = 榜单成交额 = Σ(buy+sell)；单边行缺失的那一腿记 0（"当日无买/卖腿"的加性语义），
    两腿都缺（如"深股通投资者"汇总行）⇒ `min_count=1` 让它留 NaN，不编造 0。
    ★3 个字段共用一次查询（模块级缓存，key = 日期范围 + 代码集合），避免同一轮面板装载扫 3 遍库。
    """
    key = (str(cal[0])[:10], str(cal[-1])[:10], tuple(sorted(_codes6(codes))))
    if key in _SEAT_CACHE:
        return _SEAT_CACHE[key]
    ph, c6 = _pool_in(codes)
    con = _ro(SEAT_DB)
    try:
        df = pd.read_sql_query(
            f"SELECT DISTINCT trade_date AS d, substr(code,1,6) AS c6, dept_name, buy, sell, net "
            f"FROM {SEAT_TABLE} WHERE trade_date>=? AND trade_date<=? "
            f"AND substr(code,1,6) IN ({ph})",
            con, params=(str(cal[0])[:10], str(cal[-1])[:10], *c6))
    finally:
        con.close()
    out = pd.DataFrame(columns=["d", "c6", "retail_net", "inst_net", "amt"])
    if not df.empty:
        r = seat_rules()
        df["netv"] = _num(df["net"])
        df["amtv"] = df[["buy", "sell"]].apply(_num).sum(axis=1, min_count=1)
        df["net_r"] = df["netv"].where(_kw_hit(df["dept_name"], r["retail"]), 0.0)
        df["net_i"] = df["netv"].where(_kw_hit(df["dept_name"], r["institution"]), 0.0)
        out = df.groupby(["d", "c6"], as_index=False).agg(
            retail_net=("net_r", "sum"), inst_net=("net_i", "sum"),
            amt=("amtv", lambda s: s.sum(min_count=1)))
    _SEAT_CACHE[key] = out
    return out


def _seat_col(kind: str):
    def _load(codes, cal) -> pd.DataFrame:
        if not cal:
            return _blank(cal, codes)
        agg = _seat_agg(codes, cal)
        if agg is None or agg.empty:
            return _blank(cal, codes)
        tri = lambda c: list(agg[["d", "c6", c]].itertuples(index=False, name=None))  # noqa: E731
        if kind == "retail_to_amt":
            # ★分母 = 该股当日榜单成交额（同表 buy+sell 合计，同一去重口径）；分母 0/缺失 ⇒ NaN
            #   ⇒ **未上榜日 = NaN**（本库禁止 fillna(0)；这正是 lhb_net_ratio20 覆盖率低的原因）。
            num, den = _grid(tri("retail_net"), cal, codes), _grid(tri("amt"), cal, codes)
            with np.errstate(divide="ignore", invalid="ignore"):
                return (num / den.replace(0.0, np.nan)).replace([np.inf, -np.inf], np.nan)
        col = {"retail": "retail_net", "inst": "inst_net"}.get(kind)
        if col is None:
            # ★为什么显式抛错而不是 fallthrough：2026-10-06 实测踩过——注册表里把 kind 写成
            #   "ratio_to_amt"（而分支判的是 "retail_to_amt"）⇒ 静默落到 else 返回 **机构**列，
            #   `seat_retail_to_amt` 的统计量与 `seat_inst_net` 一模一样（覆盖率 1.0）才被发现。
            #   宁可让 `build_extras` 把它记成失败，也不要发一条"名字是散户、值是机构"的字段。
            raise ValueError(f"_seat_col 未知 kind={kind!r}（应为 retail / inst / retail_to_amt）")
        # 事件型：该日落在表覆盖区间（2018-01-02~2026-09-30）内 ⇒「当日无该席位上榜」写 0；
        # 表外留 NaN（与 lhb_net_buy 同一先例，见 `_mask_event_zero`）。评估窗口 2021-06~2026-09 全在区间内。
        return _mask_event_zero(_grid(tri(col), cal, codes), span=_SEAT_SPAN)
    return _load


for _n, _cn, _kind, _unit, _note in [
    ("seat_retail_net", "散户席位净买额", "retail", "CNY",
     "龙虎榜席位级：当日**散户通道席位**（关键词见 `extras.seat_rules.retail`，实测取"
     "东财∪拉萨=197,588 行/12.88%，是最大的非机构席位族）净买入合计（Σnet，元）。"
     "★已按 (trade_date,code,dept_name,buy,sell,net) 去重（side 双边行会重复计入，见本段头注）；"
     "★事件型：当日无散户席位上榜写 0，仅表覆盖区间（2018-01-02 起）内成立，表外 NaN；"
     "★池内揭视频率仅 0.427%（1,971/461,700 股票日）——这是**字段级事实**，不是缺陷"),
    ("seat_inst_net", "机构专用席位净买额", "inst", "CNY",
     "龙虎榜席位级：当日`机构专用`席位净买入合计（Σnet，元；去重口径同 seat_retail_net）。"
     "★机构专用是一类**匿名汇总席位**，同一张榜里可出现多行且金额不同（top-N 排名行）⇒ "
     "其和 ≠ 股票级机构净买；事件型语义同 seat_retail_net"),
    ("seat_retail_to_amt", "散户席位净买占榜单成交额", "retail_to_amt", "ratio",
     "龙虎榜席位级：散户席位净买 ÷ 该股当日**榜单成交额**（同表 `Σ(buy+sell)`，与分子同一去重口径）。"
     "★**分母为 0 或缺失 ⇒ NaN**（不 fillna(0)，遵守本库纪律）⇒ 未上榜日恒 NaN、覆盖率受揭视频率限制"
     "（池内 0.427%）——与已停用的 `lhb_net_ratio20` 同一成因，区别是本式在**当日席位维度**而非 20 日累计"),
]:
    register_extra(_n, _cn, "资金", _unit, "lhb_full.db::lhb_dept_daily", shift=1,
                   note=_note)(_seat_col(_kind))


# ================================================================ 装配
def extra_names(only: list[str] | None = None) -> list[str]:
    return sorted(only) if only else sorted(EXTRA_REGISTRY)


EXTRA_FIELDS_BY_SOURCE: dict[str, list[str]] = {}
for _k, _v in EXTRA_REGISTRY.items():
    EXTRA_FIELDS_BY_SOURCE.setdefault(_v["source"], []).append(_k)


def build_extras(names: list[str] | None = None, codes=None, cal=None,
                 progress=None) -> tuple[dict, dict]:
    """按需构造扩展面板 → ({字段: DataFrame}, {字段: 失败原因})

    ★缺库/缺表/缺列/全空一律**如实记录并跳过**，绝不用 0 或均值填充冒充可用。
    """
    names = list(names) if names else list(EXTRA_REGISTRY)
    out: dict = {}
    failed: dict = {}
    for i, nm in enumerate(names, 1):
        rec = EXTRA_REGISTRY.get(nm)
        if rec is None:
            failed[nm] = "未注册"
            continue
        try:
            m = rec["fn"](list(codes), list(cal))
            m = pd.DataFrame(m).reindex(index=list(cal), columns=list(codes)).astype(float)
            m = m.replace([np.inf, -np.inf], np.nan)
            m = _shift_in_trading_days(m, rec.get("shift", 1))
            if float(m.notna().to_numpy().mean()) <= 0.0:
                failed[nm] = f"全空（{rec['source']} 无可用行？）"
                continue
            out[nm] = m
        except Exception as e:                                      # noqa: BLE001 —— 逐字段隔离
            failed[nm] = f"{type(e).__name__}: {e}"
        if progress:
            progress(i, len(names), nm)
    return out, failed
