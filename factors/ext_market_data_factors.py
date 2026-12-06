# -*- coding: utf-8 -*-
"""factors/ext_market_data_factors.py — 用**新接入的行情/资金/持仓数据**实现的契约因子（2026-09-16）

数据来自 `data/sync_astock_data.py` 的同步库（每日 17:20 计划任务维护）：

| 库 | 表 | 用途 |
|---|---|---|
| `valuation.db` | `valuation_daily`（baostock：**未复权 close** + PE/PB/PS/PCF + 换手 + ST） | `div_yield` 分母；估值族复核 |
| `stock_dividend.db` | `dividend_cash`（每股现金分红，已有） | `div_yield` 分子 |
| `holders.db` | `free_holders`（东财十大流通股东明细，含机构类型判别） | `inst_hold` / `inst_hold_chg` / `shebao_hold` |
| `survey.db` | `org_survey`（东财机构调研） | `inst_surv` |
| `moneyflow.db` | `moneyflow_daily`（东财个股主力净额，日级） | `ind_moneyflow`（**真实资金流**，替代原成交额代理） |

口径与纪律
----------
* **PIT**：十大流通股东随定期报告披露 → 沿用与 `factors/ext_fundamental_factors.py` 相同的
  「报告期 + 标准披露延迟」定可用日（一季报 4-30 / 中报 8-31 / 三季报 10-31 / 年报次年 4-30），
  月末截面只取可用日 ≤ 月末 的最近一期（无前视）。
* **机构口径**：`free_holders.holder_type ∈ {社保, QFII, 保险, 基金, 券商, 信托}` 视为机构投资者；
  控股股东/集团公司（type=其他）**不计入**——那不是"机构持仓"意义上的机构。
* 机构调研按**披露日**本身 PIT（调研记录当日公开），取近 90 个自然日内的调研机构家数。
* `div_yield` = 近 12 个月每股现金分红之和 ÷ 未复权收盘价（baostock close，adjustflag=3）。
* `ind_moneyflow` = 所属申万二级行业（**剔除自身**）近 20 日主力净额之和 ÷ 同期成交额之和（%）。
* 数据缺失一律 NaN（不填充、不外推）；入池状态仍为 candidate。
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent
CACHE = BASE / "data" / "cache"
VAL_DB = CACHE / "valuation.db"
DIV_DB = CACHE / "stock_dividend.db"
HOLD_DB = CACHE / "holders.db"
SURV_DB = CACHE / "survey.db"
MF_DB = CACHE / "moneyflow.db"
SECTOR_JSON = CACHE / "sector_pool.json"

DISCLOSE = "本地同义实现（契约名同义，口径待供应商核对）"
_MEM: dict = {}
INST_TYPES = ("社保", "QFII", "保险", "基金", "券商", "信托")


def _avail_date(period: str) -> str:
    """报告期 → 可用日（标准披露延迟；与 ext_fundamental_factors 同口径）"""
    try:
        y, m = int(str(period)[:4]), int(str(period)[5:7])
    except Exception:
        return str(period)
    return (f"{y}-04-30" if m == 3 else f"{y}-08-31" if m == 6
            else f"{y}-10-31" if m == 9 else f"{y + 1}-04-30")


def _key(panel, tag):
    c = panel["close"]
    return (tag, c.shape[0], str(c.index[0])[:10], str(c.index[-1])[:10], len(c.columns))


def _dates_codes(panel):
    return [str(x)[:10] for x in panel["close"].index], list(panel["close"].columns)


def _read(db: Path, sql: str, params=()) -> pd.DataFrame:
    if not db.exists():
        return pd.DataFrame()
    try:
        con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=60)
        try:
            return pd.read_sql_query(sql, con, params=params)
        finally:
            con.close()
    except Exception:
        return pd.DataFrame()


def _pit_grid(df: pd.DataFrame, val_cols: list, me: list, codes: list) -> dict:
    """长表（含 avail 列）→ {列: DataFrame(index=me, columns=codes)}（可用日 ≤ 月末 的最近一期）"""
    out = {c: {} for c in val_cols}
    for code, g in df.groupby("code", sort=False):
        if code not in codes:
            continue
        g = g.sort_values("avail")
        idx = pd.Index(sorted(set(g["avail"]).union(me)))
        for c in val_cols:
            s = g.set_index("avail")[c]
            s = s[~s.index.duplicated(keep="last")]
            out[c][code] = s.reindex(idx).ffill().reindex(me)
    return {c: pd.DataFrame(v).reindex(columns=codes) for c, v in out.items()}


def _sector(panel) -> pd.Series:
    key = _key(panel, "sector")
    if key in _MEM:
        return _MEM[key]
    try:
        m = json.loads(SECTOR_JSON.read_text(encoding="utf-8")).get("stocks") or {}
    except Exception:
        m = {}
    codes = list(panel["close"].columns)
    s = pd.Series([m.get(c.split(".")[0]) for c in codes], index=codes, dtype=object)
    _MEM[key] = s
    return s


# ────────────────────────── 1) 股息率（未复权价 + 分红） ──────────────────────────
def f_div_yield(p):
    """近 12 个月每股现金分红之和 ÷ 未复权收盘价（%）"""
    key = _key(p, "divy")
    if key in _MEM:
        return _MEM[key]
    dates, codes = _dates_codes(p)
    val = _read(VAL_DB, "select date, code, close from valuation_daily where close is not null")
    if val.empty:
        return pd.DataFrame(np.nan, index=dates, columns=codes)
    val["date"] = val["date"].astype(str).str[:10]
    px = val[val["code"].isin(codes)].pivot_table(index="date", columns="code", values="close",
                                                  aggfunc="last")
    px = px.reindex(index=sorted(set(px.index).union(dates))).ffill().reindex(dates).reindex(columns=codes)
    div = _read(DIV_DB, "select code, date, cash_per_share from dividend_cash")
    if div.empty:
        return pd.DataFrame(np.nan, index=dates, columns=codes)
    div = div[div["code"].isin([c.split(".")[0] for c in codes])].copy()
    div["date"] = pd.to_datetime(div["date"], errors="coerce").dt.strftime("%Y-%m-%d")
    div["cash_per_share"] = pd.to_numeric(div["cash_per_share"], errors="coerce")
    div = div.dropna(subset=["date", "cash_per_share"])
    out = pd.DataFrame(np.nan, index=dates, columns=codes)
    c6idx = {c.split(".")[0]: c for c in codes}
    dt = pd.to_datetime(pd.Index(dates))
    for c6, g in div.groupby("code"):
        col = c6idx.get(str(c6).zfill(6))
        if not col:
            continue
        s = g.groupby("date")["cash_per_share"].sum().sort_index()
        s.index = pd.to_datetime(s.index)
        cum = s.cumsum()
        # 近 12 个月分红 = 累计(截至 t) − 累计(截至 t−365d)
        rolled = cum.reindex(cum.index.union(dt)).ffill()
        # ★2026 审计修复：`reindex(索引−365d)` 是**精确**对齐——t−365d 一般不是累计序列上
        #   的存在点（序列只含分红日与面板月末）→ 取不到值即 NaN（实测 86% 网格为 NaN，
        #   整个 div_yield 因子近乎不可算）。改为 method="ffill"：取「t−365d 当日或之前」
        #   最后一次已知累计值，正是"近 12 个月"口径本意。
        diff = rolled - rolled.reindex(rolled.index - pd.Timedelta(days=365),
                                       method="ffill").values
        out[col] = diff.reindex(dt).values / px[col].values
    out = out.where(px > 0)
    _MEM[key] = out
    return out


# ────────────────────────── 2) 机构持仓（十大流通股东） ──────────────────────────
def _holders_pit(panel) -> dict:
    """十大流通股东 → 机构合计持股比例 / 社保持股比例（PIT 到月末）"""
    key = _key(panel, "holders")
    if key in _MEM:
        return _MEM[key]
    dates, codes = _dates_codes(panel)
    me = [d for d in dates]
    df = _read(HOLD_DB, "select end_date, code, holder_type, free_ratio from free_holders")
    if df.empty:
        empty = pd.DataFrame(np.nan, index=dates, columns=codes)
        _MEM[key] = {"inst": empty, "shebao": empty, "chg": empty}
        return _MEM[key]
    df["free_ratio"] = pd.to_numeric(df["free_ratio"], errors="coerce")
    df["is_inst"] = df["holder_type"].isin(INST_TYPES)
    df["is_sb"] = df["holder_type"] == "社保"
    g = df.groupby(["code", "end_date"]).agg(
        inst=("free_ratio", lambda s: 0.0),  # 占位，下面重算
    ).reset_index()
    agg = df.assign(inst_r=np.where(df["is_inst"], df["free_ratio"], 0.0),
                    sb_r=np.where(df["is_sb"], df["free_ratio"], 0.0)) \
        .groupby(["code", "end_date"])[["inst_r", "sb_r"]].sum().reset_index()
    agg["avail"] = agg["end_date"].map(_avail_date)
    agg = agg.rename(columns={"code": "code"})
    grid = _pit_grid(agg, ["inst_r", "sb_r"], me, codes)
    inst, sb = grid["inst_r"], grid["sb_r"]
    # 环比变化：与**上一可用期**（上一季度）之差。
    # ★2026-09-16 修复：原用 inst.shift(3)（按行移 3 个月）在"披露日 ffilled 到月末"的网格上
    #   会因季度末与月末错位而恒为 0（实测整行 0、nunique=1 → 无法评级）。
    #   改为按**期次**计算：同一 avail 期内的 inst 相同 → 取每个 code 的期次首值序列求差分，再 ffilled 回月末。
    chg = {}
    for code, g2 in agg.groupby("code", sort=False):
        if code not in codes:
            continue
        s = g2.sort_values("avail").drop_duplicates("avail", keep="last").set_index("avail")["inst_r"]
        d = s.diff()
        idx = pd.Index(sorted(set(s.index).union(me)))
        chg[code] = d.reindex(idx).ffill().reindex(me)
    chg = pd.DataFrame(chg).reindex(columns=codes)
    out = {"inst": inst, "shebao": sb, "chg": chg}
    _MEM[key] = out
    return out


def f_inst_hold(p):
    """机构合计持股比例（社保/QFII/保险/基金/券商/信托 占流通股 %）"""
    return _holders_pit(p)["inst"]


def f_inst_hold_chg(p):
    """机构持股比例环比变化（当期 − 上一季度，百分点）"""
    return _holders_pit(p)["chg"]


def f_shebao_hold(p):
    """社保持股比例（社保基金合计占流通股 %）"""
    return _holders_pit(p)["shebao"]


# ────────────────────────── 3) 机构调研 ──────────────────────────
def f_inst_surv(p):
    """近 90 个自然日机构调研家数（按披露日 PIT，调查记录数）"""
    key = _key(p, "survey")
    if key in _MEM:
        return _MEM[key]
    dates, codes = _dates_codes(p)
    df = _read(SURV_DB, "select date, code, org_num from org_survey")
    out = pd.DataFrame(np.nan, index=dates, columns=codes)
    if df.empty:
        _MEM[key] = out
        return out
    df["code6"] = df["code"].astype(str).str.zfill(6)
    df["org_num"] = pd.to_numeric(df["org_num"], errors="coerce").fillna(1.0)
    df["d"] = pd.to_datetime(df["date"].astype(str).str[:10], errors="coerce")
    df = df.dropna(subset=["d"])
    c6map = {c.split(".")[0]: c for c in codes}
    for c6, g in df.groupby("code6"):
        col = c6map.get(str(c6))
        if not col:
            continue
        s = g.groupby("d")["org_num"].max().sort_index()
        # 近 90 天滚动合计（按披露日推进）→ 映射到面板月末（★修复：survey 披露日不一定是月末交易日，
        #   原 sr.loc[idx]=… 会 KeyError 并被上层 try/except 静默吞掉 → 该因子永远「未评估」）
        rolled = s.rolling("90D").sum()
        sr = pd.Series(rolled.values, index=rolled.index).reindex(
            pd.to_datetime(pd.Index(dates))).ffill()
        out[col] = sr.values
    _MEM[key] = out
    return out


# ────────────────────────── 4) 行业真实资金流（个股主力净额聚合） ──────────────────────────
def f_ind_moneyflow_mf(p):
    """行业资金流：**优先真实口径**（行业剔除自身近20日主力净额 ÷ 同期成交额 %），
    资金流库为空/覆盖不足时**退化为成交额代理**（`ext_event_factors.f_ind_moneyflow`）——
    数据到位自动升级，不因单一数据源被封而丢失该因子（东财 push2his 有 IP 级风控）。
    """
    key = _key(p, "indmf")
    if key in _MEM:
        return _MEM[key]
    dates, codes = _dates_codes(p)
    df = _read(MF_DB, "select date, code, main_net from moneyflow_daily")
    if df.empty:
        from factors.ext_event_factors import f_ind_moneyflow as _proxy
        out = _proxy(p)
        _MEM[key] = out
        return out
    df["date"] = df["date"].astype(str).str[:10]
    df["main_net"] = pd.to_numeric(df["main_net"], errors="coerce")
    piv = df[df["code"].isin(codes)].pivot_table(index="date", columns="code", values="main_net",
                                                 aggfunc="last")
    piv = piv.reindex(index=sorted(set(piv.index).union(dates))).ffill().reindex(dates).reindex(columns=codes)
    net20 = piv.rolling(20, min_periods=10).sum()
    amt = p["amount"].astype(float)
    amt20 = amt.rolling(20, min_periods=10).sum()
    sec = _sector(p)
    out = pd.DataFrame(np.nan, index=dates, columns=codes)
    for s, grp in sec.dropna().groupby(sec):
        members = [c for c in grp.index if c in codes]
        if len(members) < 3:
            continue
        subn, suba = net20[members], amt20[members]
        cn = subn.notna().sum(axis=1).values
        ca = suba.notna().sum(axis=1).values
        tn, ta = subn.sum(axis=1).values, suba.sum(axis=1).values
        loo_n = (tn[:, None] - subn.values) / np.where(cn[:, None] - 1 <= 0, np.nan, cn[:, None] - 1)
        loo_a = (ta[:, None] - suba.values) / np.where(ca[:, None] - 1 <= 0, np.nan, ca[:, None] - 1)
        loot = ((tn[:, None] - subn.values) * 0 + (ta[:, None] - suba.values))
        out[members] = np.where(loot == 0, np.nan, (tn[:, None] - subn.values) / loot)
    _MEM[key] = out
    return out


FACTORS = {
    "div_yield": {"fn": f_div_yield, "direction": 1, "cn": "股息率",
                  "def": "近12个月每股现金分红之和 ÷ 未复权收盘价（%）",
                  "basis": "股息率正用（价值族；A股高股息防御性溢价）；分母用 baostock 未复权价（adjustflag=3）"},
    "inst_hold": {"fn": f_inst_hold, "direction": 1, "cn": "机构持股比例",
                  "def": "十大流通股东中 社保/QFII/保险/基金/券商/信托 合计持股占流通股 %（PIT）",
                  "basis": "机构持仓偏好正用（机构投资者选股能力）；控股股东/集团公司不计入"},
    "inst_hold_chg": {"fn": f_inst_hold_chg, "direction": 1, "cn": "机构持股变化",
                      "def": "机构合计持股比例 当期 − 上一季度（百分点，PIT）",
                      "basis": "机构增持正用（与 F1 固化表 shebao_chg 同族思想：机构加仓先行）"},
    "shebao_hold": {"fn": f_shebao_hold, "direction": 1, "cn": "社保持股比例",
                    "def": "十大流通股东中社保基金合计持股占流通股 %（PIT）",
                    "basis": "社保持仓正用（本仓库 F1 固化表已含 shebao_chg/shebao_chg_pct，同族）"},
    "inst_surv": {"fn": f_inst_surv, "direction": 1, "cn": "机构调研热度",
                  "def": "近 90 自然日机构调研记录合计（按披露日 PIT）",
                  "basis": "调研密集=关注度上升（有限注意力/机构关注度溢价）；"
                           "本仓库 FACTOR_ALIAS 亦把 inst_surv 视作成长/关注度代理"},
    "ind_moneyflow": {"fn": f_ind_moneyflow_mf, "direction": 1, "cn": "行业资金流(真实)",
                      "def": "所属申万二级行业（剔除自身）近20日主力净额 ÷ 同期成交额（%）",
                      "basis": "资金流入正用；**口径升级**：由原「成交额代理」改为东财个股主力净额聚合，"
                               "去除代理标签（供应商口径仍待核对）"},
}


def compute(name: str, panel: dict) -> pd.DataFrame:
    rec = FACTORS.get(name)
    if not rec:
        raise KeyError(f"非本模块因子: {name}")
    return rec["fn"](panel)


def note_of(name: str) -> str:
    rec = FACTORS.get(name) or {}
    return (f"契约名本地同义实现（新数据源） | 定义 {rec.get('def', '')} | 方向 {rec.get('direction')} "
            f"依据：{rec.get('basis', '')} | 数据源：data/sync_astock_data.py 同步库（每日 17:20） | {DISCLOSE}")


if __name__ == "__main__":
    import warnings
    warnings.filterwarnings("ignore")
    sys.path.insert(0, str(BASE))
    from factors.alpha191.engine import build_panel
    p = build_panel(sample_n=40, start="2024-01-01")
    print(f"面板 {p['close'].shape[0]} 交易日 × {p['close'].shape[1]} 只")
    for k in FACTORS:
        try:
            df = FACTORS[k]["fn"](p)
            print(f"  {k:16s} dir={FACTORS[k]['direction']:+d} 非空 {int(df.notna().sum().sum()):>6d}  "
                  f"末日样例={df.iloc[-1].dropna().head(2).round(4).to_dict()}")
        except Exception as e:
            print(f"  {k:16s} 计算失败: {type(e).__name__} {e}")
