# -*- coding: utf-8 -*-
"""factors/ext_fundamental_factors.py — 外部契约名的本地同义实现（基本面类，2026-09-15）

与 `factors/ext_contract_factors.py`（价量类）同一目的与同一纪律：让**定义明确、本地可算**的
基本面/估值/质量/成长类外部契约名入池体检，消除「体检状态为空」。

数据源（全部本地、全部 PIT）
--------------------------
| 用途 | 来源 | 关键列 |
|---|---|---|
| 市值（亿元） | `data/cache/hist_mv.db::hist_mv` | month, code, **circ_mv（流通市值，亿元）** |
| 净资产/总资产/经营现金流/营收（元） | `data/cache/finance_ts.db::financials_ts` | end_date, total_hldr_eqy_exc_min_int, total_assets, net_cash_operate |
| 单季净利/单季同比（亿元） | `data/cache/finance.db::finance_report` | period, sq_net_profit, sq_net_yoy |
| 毛利率/ROE/流动比率/负债率/现金利润比 | `data/cache/finance_quality.db::quality` | period, gp_margin, roe_avg, ... |

PIT 口径（**披露，保守**）
------------------------
* 一律用「报告期 + 标准披露延迟」定可用日（与 `factors/fundamental.py::DISCLOSE_LAG` 同口径）：
  一季报 4-30 ／ 中报 8-31 ／ 三季报 10-31 ／ 年报 次年 4-30。
  **不用 `financials_ts.ann_date`**：实测该列存在异常（如 2024-12-31 年报 ann_date 记为 2026-04-17，
  应为 2025-04），直接按它做 PIT 会凭空滞后一年。
* 月末截面取「可用日 ≤ 月末」的最近一期；缺失即 NaN（不填充、不外推）。

单位与派生（全部披露）
--------------------
* 市值口径为**流通市值**（hist_mv 唯一来源；非总市值）。
* 净资产/总资产/现金流 由「元」折「亿元」以与市值同尺。
* 累计→单季：Q1 取累计，Q2/Q3/Q4 取「本期累计 − 上期累计」；TTM = 最近 4 个单季之和。
* 估值分位 pe_pct/pb_pct = 该股自身 pe/pb 的滚动 36 月分位（最少 12 月）。

本批**不实现**（留「未体检」，宁标缺口不编造）
--------------------------------------------
* `div_yield`：需**未复权**股价；`bars.db` 的 `adjust='none'` 仅含指数（SH.000300 等），无个股。
* `value` / `quality` / `growth`：`signal_family.SIGNAL_FAMILY` 里的**信号族占位名**，非具体因子。
* `f_score` 的 P7（无新股发行）/P9（资产周转率）缺字段 → 计 null 不参与（与 `factors/fscore.py` 同）。

纪律：入池状态一律 `candidate`；方向依据写进 note；`本地同义实现（契约名同义，口径待供应商核对）`。
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent
CACHE = BASE / "data" / "cache"
MV_DB = CACHE / "hist_mv.db"
TS_DB = CACHE / "finance_ts.db"
FIN_DB = CACHE / "finance.db"
QUAL_DB = CACHE / "finance_quality.db"

DISCLOSE = "本地同义实现（契约名同义，口径待供应商核对）"
_CACHE = {}


def _month_ends(index) -> list:
    ym = pd.Series(list(index)).astype(str).str[:7]
    return [str(x)[:10] for x in pd.Series(list(index)).groupby(ym).max().tolist()]


def _avail_date(period: str) -> str:
    """报告期 → 数据可用日（标准披露延迟，同 factors/fundamental.py）"""
    try:
        y, m = int(str(period)[:4]), int(str(period)[5:7])
    except Exception:
        return str(period)
    if m == 3:
        return f"{y}-04-30"
    if m == 6:
        return f"{y}-08-31"
    if m == 9:
        return f"{y}-10-31"
    return f"{y + 1}-04-30"


def _q(sql: str, db: Path) -> pd.DataFrame:
    con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=60)
    try:
        return pd.read_sql(sql, con)
    finally:
        con.close()


def _pit(df: pd.DataFrame, cols: list, me: list, codes: list) -> dict:
    """长表（含 avail 列）→ {列名: DataFrame(index=me, columns=codes)}（可用日 ≤ 月末 的最近一期）"""
    out = {c: {} for c in cols}
    for code, g in df.groupby("code", sort=False):
        if code not in codes:
            continue
        g = g.sort_values("avail")
        idx_all = pd.Index(sorted(set(g["avail"]).union(me)))
        for c in cols:
            s = g.set_index("avail")[c]
            s = s[~s.index.duplicated(keep="last")]
            out[c][code] = s.reindex(idx_all).ffill().reindex(me)
    return {c: pd.DataFrame(v).reindex(columns=codes) for c, v in out.items()}


def _ctx(panel: dict) -> dict:
    """构建 PIT 上下文（按 panel 缓存一次；含全部派生量）"""
    codes = list(panel["close"].columns)
    me = _month_ends(panel["close"].index)
    key = (len(me), me[0], me[-1], len(codes), codes[0] if codes else "", codes[-1] if codes else "")
    if key in _CACHE:
        return _CACHE[key]
    # finance.db / finance_quality.db 用 6 位代码，行情面板用 000001.SZ 式 → 建映射回填全码
    c6map = {c.split(".")[0]: c for c in codes}
    s6 = set(c6map)

    # 1) 流通市值（亿元）
    mv = _q("select month, code, circ_mv from hist_mv", MV_DB)
    mv = mv[mv["code"].isin(codes)]
    mv["m"] = mv["month"].astype(str).str[:7]
    me_m = pd.Series(me).str[:7]
    mv = mv[mv["m"].isin(set(me_m))]
    mv_p = mv.pivot_table(index="m", columns="code", values="circ_mv", aggfunc="last")
    mv_p = mv_p.reindex(me_m.values).set_axis(me, axis=0)          # 月末 → 当月市值
    mv_p = mv_p.reindex(columns=codes)

    # 2) 资产负债表/现金流（元 → 亿元）：累计 → 单季 → TTM
    ts = _q("select code, end_date, total_hldr_eqy_exc_min_int as eqy, total_assets as ta, "
            "net_cash_operate as cfo, total_revenue as rev from financials_ts", TS_DB)
    ts = ts[ts["code"].isin(codes)].dropna(subset=["end_date"])
    ts["avail"] = ts["end_date"].map(_avail_date)
    ts["mm"] = ts["end_date"].astype(str).str[5:7]
    ts = ts.sort_values(["code", "end_date"])

    def _qcol(frame, col):
        """累计 → 单季（Q1 即累计；其余为本期累计 − 上期累计）"""
        v = frame[col]
        prev = v.shift(1)
        return np.where(frame["mm"] == "03", v, v - prev)

    ts["q_cfo"] = _qcol(ts, "cfo")
    ts["q_rev"] = _qcol(ts, "rev")
    g = ts.groupby("code", sort=False)
    ts["ttm_cfo"] = g["q_cfo"].transform(lambda s: s.rolling(4, min_periods=4).sum())
    ts["ttm_rev"] = g["q_rev"].transform(lambda s: s.rolling(4, min_periods=4).sum())
    ts["ta_growth"] = g["ta"].transform(lambda s: s / s.shift(4) - 1)
    for c in ("eqy", "ta", "cfo", "ttm_cfo", "ttm_rev", "ta_growth"):
        ts[c] = pd.to_numeric(ts[c], errors="coerce") / (1e8 if c not in ("ta_growth",) else 1.0)
    pit = _pit(ts[["code", "avail", "eqy", "ta", "ttm_cfo", "ttm_rev", "ta_growth"]],
               ["eqy", "ta", "ttm_cfo", "ttm_rev", "ta_growth"], me, codes)

    # 3) 单季净利 / 单季同比（亿元）
    fr = _q("select code, period, sq_net_profit as sq_np, sq_net_yoy as yoy from finance_report", FIN_DB)
    # ★R678：同比列必须经 `finance_units.as_yoy_ratio`（|yoy|>1000 ⇒ None）——
    #   这里 `accel = yoy − yoy_prev`、`pead = where(...)` 会把极值**直接写进因子值**，
    #   不归一就等于把脏值（实测曾有 1e7 级）搬进因子库。
    from data.finance_units import as_yoy_ratio                      # noqa: PLC0415
    fr["yoy"] = fr["yoy"].map(as_yoy_ratio)
    fr["code6"] = fr["code"].astype(str).str.zfill(6)
    fr = fr[fr["code6"].isin(s6)].dropna(subset=["period"])
    fr["avail"] = fr["period"].map(_avail_date)
    fr = fr.sort_values(["code6", "period"])
    fr = fr.drop(columns=["code"]).rename(columns={"code6": "code"})   # 防重复列（否则 groupby 报 not 1-dimensional）
    fr["code"] = fr["code"].map(c6map)                                 # 6 位 → 面板全码（否则与 codes 永不匹配）
    fr = fr.dropna(subset=["code"])
    gf = fr.groupby("code", sort=False)
    fr["ttm_np"] = gf["sq_np"].transform(lambda s: pd.to_numeric(s, errors="coerce").rolling(4, min_periods=4).sum())
    fr["yoy_prev"] = gf["yoy"].transform(lambda s: pd.to_numeric(s, errors="coerce").shift(1))
    fr["sq_prev4"] = gf["sq_np"].transform(lambda s: pd.to_numeric(s, errors="coerce").shift(4))
    fr["sue"] = (pd.to_numeric(fr["sq_np"], errors="coerce") - fr["sq_prev4"]) / fr["sq_prev4"].abs().replace(0, np.nan)
    fr["accel"] = pd.to_numeric(fr["yoy"], errors="coerce") - fr["yoy_prev"]
    _yoy = pd.to_numeric(fr["yoy"], errors="coerce")
    fr["pead"] = np.where(_yoy > fr["yoy_prev"], _yoy, _yoy * 0.5)
    pit.update(_pit(fr[["code", "avail", "sq_np", "yoy", "ttm_np", "sue", "accel", "pead"]],
                    ["sq_np", "yoy", "ttm_np", "sue", "accel", "pead"], me, codes))

    # 4) 质量表（毛利率/ROE/流动比率/负债率/现金利润比）
    ql = _q("select code, period, roe_avg, gp_margin, current_ratio, liability_to_asset, "
            "cfo_to_np from quality", QUAL_DB)
    ql["code"] = ql["code"].astype(str).str.zfill(6).map(c6map)        # 6 位 → 面板全码
    ql = ql.dropna(subset=["code", "period"])
    ql["avail"] = ql["period"].map(_avail_date)
    ql = ql.sort_values(["code", "period"])
    gq = ql.groupby("code", sort=False)
    ql["gp_chg"] = pd.to_numeric(ql["gp_margin"], errors="coerce") - \
        gq["gp_margin"].transform(lambda s: pd.to_numeric(s, errors="coerce").shift(4))
    # F-Score 可得 7 项（P7/P9 缺字段 → 缺项不计分，见下）
    # ★2026 审计修复：原实现 `(A > B).astype(float)` 在 A/B 为 NaN 时恒为 0.0（False），
    #   `.notna()` 又恒为 True → 缺失项被当成"不满足"计入 f_score，且 f_n 恒等于 7，
    #   本模块 docstring 承诺的「可得项 <5 不评级」形同虚设（缺数据的股票被静默判低分）。
    #   改为：任一侧缺失 → NaN（不参与求和/计数），f_score = 可得项之和，f_n = 可得项数。
    def _gt(a, b):
        """a > b；任一侧缺失 → NaN（缺失不当 0 参与评分/计数）"""
        aa = pd.to_numeric(a, errors="coerce")
        bb = b if isinstance(b, pd.Series) else pd.Series(float(b), index=aa.index)
        bb = pd.to_numeric(bb, errors="coerce")
        return (aa > bb).astype(float).where(aa.notna() & bb.notna())

    def _lt(a, b):
        return _gt(b, a)

    def _up(col):
        return _gt(ql[col], gq[col].transform(lambda s: pd.to_numeric(s, errors="coerce").shift(4)))
    _items = [
        _gt(ql["roe_avg"], 0),                                                      # P1 ROA>0（ROE 近似）
        _gt(ql["cfo_to_np"], 0),                                                    # P2 现金流>0
        _up("roe_avg"),                                                             # P3 ROA 改善
        _gt(ql["cfo_to_np"], 1),                                                    # P4 应计<0（现金利润比）
        _lt(ql["liability_to_asset"],
            gq["liability_to_asset"].transform(lambda s: pd.to_numeric(s, errors="coerce").shift(4))),
        _up("current_ratio"),                                                       # P6 流动比率改善
        _up("gp_margin"),                                                           # P8 毛利率改善
    ]
    _items_df = pd.concat(_items, axis=1)
    ql["f_score"] = _items_df.sum(axis=1, min_count=1)          # 可得项之和（缺失跳过）
    ql["f_n"] = _items_df.notna().sum(axis=1).astype(float)     # 可得项数（缺项不计）
    pit.update(_pit(ql[["code", "avail", "gp_margin", "gp_chg", "roe_avg", "f_score", "f_n"]],
                    ["gp_margin", "gp_chg", "roe_avg", "f_score", "f_n"], me, codes))

    ctx = {"me": me, "codes": codes, "mv": mv_p, **pit}
    _CACHE[key] = ctx
    return ctx


# ────────────────────────── 因子计算 ──────────────────────────
def _bp(p):
    c = _ctx(p)
    return c["eqy"] / c["mv"].replace(0, np.nan)


def _pb(p):
    c = _ctx(p)
    return c["mv"] / c["eqy"].replace(0, np.nan)


def _pe(p):
    c = _ctx(p)
    pe = c["mv"] / c["ttm_np"]
    return pe.where(c["ttm_np"] > 0)                      # 亏损股 PE 无意义 → NaN


def _pcf(p):
    c = _ctx(p)
    pcf = c["mv"] / c["ttm_cfo"]
    return pcf.where(c["ttm_cfo"] > 0)


def _pct_rank(mat: pd.DataFrame, win=36, minp=12) -> pd.DataFrame:
    """自身历史滚动分位（窗口 36 月，最少 12 月）"""
    return mat.rolling(win, min_periods=minp).rank(pct=True)


def _pe_pct(p):
    return _pct_rank(_pe(p))


def _pb_pct(p):
    return _pct_rank(_pb(p))


def _roe(p):
    c = _ctx(p)
    return c["ttm_np"] / c["eqy"].replace(0, np.nan)


def _roa(p):
    c = _ctx(p)
    return c["ttm_np"] / c["ta"].replace(0, np.nan)


def _liability(p):
    c = _ctx(p)
    return (c["ta"] - c["eqy"]) / c["ta"].replace(0, np.nan)


def _accruals(p):
    c = _ctx(p)
    return (c["ttm_np"] - c["ttm_cfo"]) / c["ta"].replace(0, np.nan)


def _cfo_health(p):
    c = _ctx(p)
    r = c["ttm_cfo"] / c["ttm_np"]
    return r.where(c["ttm_np"] > 0)


def _asset_growth(p):
    return _ctx(p)["ta_growth"]


def _size(p):
    mv = _ctx(p)["mv"]
    return np.log(mv.where(mv > 0))


def _sue(p):
    return _ctx(p)["sue"]


def _sq_nyoy(p):
    """单季净利同比（finance_report.sq_net_yoy 披露口径）

    ★实测该列与本模块按标准式算的 sue **数值恒等**（同为 (本期单季 − 上年同期)/|上年同期|，
      如 000089 both=2.215、000417 both=-1.041）→ 不重复入池，改由 EXT_ALIAS 归并到 sue。
    """
    return _ctx(p)["yoy"]


def _yoy_accel(p):
    return _ctx(p)["accel"]


def _pead(p):
    return _ctx(p)["pead"]


def _gp_a(p):
    return _ctx(p)["gp_margin"]


def _gross_margin_chg(p):
    return _ctx(p)["gp_chg"]


def _f_score(p):
    c = _ctx(p)
    fs = c["f_score"].copy()
    return fs.where(c["f_n"] >= 5)                        # 可得项 <5 不给分（样本不足）


FACTORS = {
    "bp": {"fn": _bp, "direction": 1, "cn": "账面市值比",
           "def": "归母净资产 / 流通市值（亿元同尺）",
           "basis": "价值因子正用（本项目 17 年回测 value 胜率 62.5%、bp 120日 ICIR 0.685）"},
    "pb": {"fn": _pb, "direction": -1, "cn": "市净率",
           "def": "流通市值 / 归母净资产",
           "basis": "低 PB 溢价（bp 同源反向表述）"},
    "pe": {"fn": _pe, "direction": -1, "cn": "市盈率（TTM）",
           "def": "流通市值 / 近4单季净利之和（亏损股不评级=NaN）",
           "basis": "低 PE 溢价（价值族；亏损股剔除避免符号失真）"},
    "pcf": {"fn": _pcf, "direction": -1, "cn": "市现率（TTM）",
           "def": "流通市值 / 近4单季经营现金流之和（现金流为负不评级）",
           "basis": "低市现率溢价（现金流质量优先，与 cfo_health 互补）"},
    "pe_pct": {"fn": _pe_pct, "direction": -1, "cn": "PE 历史分位",
               "def": "该股自身 PE 的滚动 36 月分位（最少 12 月）",
               "basis": "自身历史分位越低越便宜（相对估值；避免行业绝对水平偏差）"},
    "pb_pct": {"fn": _pb_pct, "direction": -1, "cn": "PB 历史分位",
               "def": "该股自身 PB 的滚动 36 月分位（最少 12 月）",
               "basis": "同 pe_pct"},
    "roe": {"fn": _roe, "direction": 1, "cn": "净资产收益率(TTM)",
            "def": "近4单季净利 / 归母净资产",
            "basis": "盈利质量正用（本项目 quality_gap 胜率 70.4%）"},
    "roa": {"fn": _roa, "direction": 1, "cn": "总资产收益率(TTM)",
            "def": "近4单季净利 / 总资产",
            "basis": "同 roe（资产端口径）"},
    "liability": {"fn": _liability, "direction": -1, "cn": "资产负债率",
                  "def": "(总资产 − 归母净资产) / 总资产",
                  "basis": "高杠杆负溢价（财务风险；F-Score P5 反向同源）"},
    "accruals": {"fn": _accruals, "direction": -1, "cn": "应计利润占比",
                 "def": "(近4单季净利 − 近4单季经营现金流) / 总资产",
                 "basis": "高应计=盈余质量差（Sloan 1996；A股同向）"},
    "cfo_health": {"fn": _cfo_health, "direction": 1, "cn": "现金利润比(TTM)",
                   "def": "近4单季经营现金流 / 近4单季净利",
                   "basis": "现金含量高=盈余质量好（F-Score P4 同源）"},
    "asset_growth": {"fn": _asset_growth, "direction": -1, "cn": "总资产同比增速",
                     "def": "总资产 / 4 期前总资产 − 1",
                     "basis": "资产扩张负溢价（A股资产增长异象）"},
    "size": {"fn": _size, "direction": -1, "cn": "市值对数",
             "def": "ln(流通市值)",
             "basis": "小市值溢价（历史实证）；**外部池已裁决该因子衰减**，本地实现仅供体检对照"},
    "sue": {"fn": _sue, "direction": 1, "cn": "标准化超预期盈余(简版)",
            "def": "(本期单季净利 − 上年同期单季净利) / |上年同期|",
            "basis": "与 factors/fundamental.sue_factor 同式；本项目 sue 120日 ICIR 0.463。"
                     "注：实测与 finance_report.sq_net_yoy 数值恒等 → 契约名 sq_nyoy 经别名归并到本因子"},
    "yoy_accel": {"fn": _yoy_accel, "direction": 1, "cn": "同比加速度",
                  "def": "本期单季同比 − 上期单季同比",
                  "basis": "二阶增速识别加速（CS-31 He2020）"},
    "pead": {"fn": _pead, "direction": 1, "cn": "PEAD 代理",
             "def": "本期同比（若环比加速）否则 ×0.5（同 fundamental.pead_factor）",
             "basis": "盈余公告后漂移；**外部池已裁决 PEAD 失效**，本地实现仅供体检对照"},
    "gp_a": {"fn": _gp_a, "direction": 1, "cn": "毛利率",
             "def": "finance_quality.gp_margin（%）",
             "basis": "高毛利=定价权/护城河（质量族）"},
    "gross_margin_chg": {"fn": _gross_margin_chg, "direction": 1, "cn": "毛利率同比变化",
                         "def": "毛利率 − 4 期前毛利率",
                         "basis": "毛利率改善正用（F-Score P8 同源）"},
    "f_score": {"fn": _f_score, "direction": 1, "cn": "Piotroski F-Score",
                "def": "可得 7 项（P1-P4/P5/P6/P8）之和；可得项 <5 不评级",
                "basis": "Piotroski 2000 年化超额 +7.5%；清华 2022 A股实证以降风险为主（作质量门槛）"},
}


def compute(name: str, panel: dict) -> pd.DataFrame:
    rec = FACTORS.get(name)
    if not rec:
        raise KeyError(f"非本模块因子: {name}")
    return rec["fn"](panel)


def note_of(name: str) -> str:
    rec = FACTORS.get(name) or {}
    return (f"外部契约名本地同义实现 | 定义 {rec.get('def', '')} | 方向 {rec.get('direction')} "
            f"依据：{rec.get('basis', '')} | 市值口径=流通市值；PIT=报告期+标准披露延迟 | {DISCLOSE}")


if __name__ == "__main__":
    import warnings
    warnings.filterwarnings("ignore")
    sys.path.insert(0, str(BASE))
    from factors.alpha191.engine import build_panel
    p = build_panel(sample_n=60, start="2023-01-01")
    print(f"面板 {p['close'].shape[0]} 交易日 × {p['close'].shape[1]} 只")
    bad = 0
    for k in FACTORS:
        try:
            df = compute(k, p)
            nn = int(df.notna().sum().sum())
            print(f"  {k:18s} dir={FACTORS[k]['direction']:+d} 非空 {nn:>7d}  last={df.iloc[-1].dropna().head(2).round(3).to_dict()}")
            bad += (nn == 0)
        except Exception as e:
            print(f"  {k:18s} 计算失败: {e}")
            bad += 1
    print("自测", "PASS" if bad == 0 else f"有 {bad} 个异常")
