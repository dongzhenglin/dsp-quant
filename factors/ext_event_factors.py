# -*- coding: utf-8 -*-
"""factors/ext_event_factors.py — 外部契约名的本地同义实现（事件/行业类，2026-09-16）

与 `ext_contract_factors.py`（价量）、`ext_fundamental_factors.py`（基本面）同一目的与纪律：
让**定义明确、本地可算**的事件/行业类外部契约名入池体检。

语义来源（**不臆造**）
--------------------
涨停族语义直接沿用本仓库既有记载（`factors/opportunities/shortterm_hook.py` 的字段注释，
即主系统对供应商契约的理解）：`limit_up_premium`=**昨板今收溢价**（值大=涨停后高开/强势）、
`open_limit_up_fail`=**炸板近似**。行业族用 `data/cache/sector_pool.json`（申万二级映射，
与 `alt_data_factors.f_sector_lag_ret_5` 同源同口径）。

数据源
------
| 用途 | 来源 |
|---|---|
| 日涨跌幅 pct_chg（涨停判定，**未复权**口径） | `data/cache/bars.db::daily_bar`（adjust='qfq' 行的 pct_chg 列，交易所口径） |
| ST 标记（5% 板） | 同上 `is_st` |
| 基准指数收益（残差动量） | `bars.db` 的 `adjust='none'` 指数（SH.000300） |
| 申万二级行业映射 | `data/cache/sector_pool.json::stocks`（6 位码 → 行业） |

涨停阈值（按板块规则，代码前缀判定）
--------------------------------
ST 5% ｜ 创业板 300/301、科创板 688/689 → 20% ｜ 北交所 4xx/8xx/920 → 30% ｜ 其余 10%。
判定用 `pct_chg ≥ 阈值 − 0.3pp` 容差（**近似**；与仓库既有"涨停近似 ≥9.8%"同一做法，已在 note 披露）。

本批**不实现**（留「未体检」，宁标缺口不编造）
--------------------------------------------
`inst_hold` / `inst_hold_chg` / `inst_surv` / `shebao_hold` —— 本机**没有**机构持仓（十大流通股东）、
机构调研、社保持仓数据：`gdhs_full.db` 是股东户数、`lhb_full.db` 是龙虎榜、`consensus_snap.db` 是
分析师一致预期，均非持仓明细；用它们冒充"机构持股比例"属口径造假。机构行为只在本仓库已固化的
`lhb_jg_cnt_20`（龙虎榜机构席位计数）上体现。

纪律：入池状态一律 `candidate`；方向依据写进 note；`本地同义实现（契约名同义，口径待供应商核对）`。
"""
from __future__ import annotations

import json
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent
CACHE = BASE / "data" / "cache"
BARS_DB = CACHE / "bars.db"
SECTOR_JSON = CACHE / "sector_pool.json"

DISCLOSE = "本地同义实现（契约名同义，口径待供应商核对）"
_MEM: dict = {}


def _pkey(panel, tag):
    c = panel["close"]
    return (tag, c.shape[0], str(c.index[0])[:10], str(c.index[-1])[:10], len(c.columns))


def _grid(panel, tag):
    dates = [str(x)[:10] for x in panel["close"].index]
    codes = list(panel["close"].columns)
    return dates, codes, (tag, len(dates), dates[0], dates[-1], len(codes))


def _bars_col(panel, col, adjust="qfq"):
    """从 bars.db 取某列（date × code 网格，6 位码 → 面板全码）"""
    key = _pkey(panel, f"bar_{col}")
    if key in _MEM:
        return _MEM[key]
    dates, codes, _ = _grid(panel, col)
    c6map = {c.split(".")[0]: c for c in codes}
    try:
        # ★2026-10-02 起走只读入口；★2026-10-04 D1/B1 订正过期前提：原括注"本机沙箱下 bars.db
        #   普通 mode=ro 打不开"**已过期**（data/ro_connect.py:31-34 实测可开），且 immutable
        #   现在**必须过 -wal/文件头守卫**（connect_ro → immutable_allowed()）。
        from data.ro_connect import connect_ro
        con = connect_ro(BARS_DB, timeout=60)
        # ★R721（2026-11-29）：**把日期与代码下推到 SQL**。
        #   现场：`limit_up_premium` / `limit_up_vol_ratio` / `open_limit_up_fail` 三个因子
        #   在生命周期任务里连续 600s 超时（11-29 21:35/21:45 实测 601s/602s），根因就是这里——
        #   原 SQL `select date, code, {col} from daily_bar where adjust='qfq'` 是**全表扫
        #   4,562 万行**再在 pandas 里筛 800 只，单列一次要几百秒。
        #   ⇒ 按 `idx_daily_bar(code, adjust, date)` 走 code IN + 日期区间（分块 400 只，
        #     避开 SQLite 变量上限），实测读 800 只 × 面板区间 ≈ 80 万行 ⇒ 秒级。
        _d0, _d1 = dates[0], dates[-1]
        _parts = []
        _codes = [str(c) for c in codes]
        for _i in range(0, len(_codes), 400):
            _chunk = _codes[_i:_i + 400]
            _ph = ",".join("?" * len(_chunk))
            _q = (f"select date, code, {col} from daily_bar "
                  f"where adjust=? and date>=? and date<=? and code in ({_ph})")
            _parts.append(pd.read_sql_query(_q, con, params=[adjust, _d0, _d1] + _chunk))
        con.close()
        df = (pd.concat(_parts, ignore_index=True) if _parts
              else pd.DataFrame(columns=["date", "code", col]))
        df["date"] = pd.to_datetime(df["date"], errors="coerce").dt.strftime("%Y-%m-%d")
        df["c6"] = df["code"].astype(str).str.split(".").str[0].str.zfill(6)
        df = df[df["c6"].isin(c6map)].dropna(subset=["date"])
        df["code"] = df["c6"].map(c6map)
        piv = df.pivot_table(index="date", columns="code", values=col, aggfunc="last")
        out = piv.reindex(index=dates, columns=codes).astype(float)
    except Exception:
        out = pd.DataFrame(np.nan, index=dates, columns=codes)
    _MEM[key] = out
    return out


def _index_ret(panel, code="SH.000300"):
    """基准指数日收益（bars.db adjust='none'）"""
    key = _pkey(panel, "idx")
    if key in _MEM:
        return _MEM[key]
    dates, _, _ = _grid(panel, "idx")
    try:
        con = sqlite3.connect(f"file:{BARS_DB.as_posix()}?mode=ro", uri=True, timeout=60)
        df = pd.read_sql_query(
            "select date, close from daily_bar where adjust='none' and code=?", con, params=(code,))
        con.close()
        df["date"] = pd.to_datetime(df["date"], errors="coerce").dt.strftime("%Y-%m-%d")
        s = df.dropna().set_index("date")["close"].astype(float)
        s = s.reindex(pd.Index(sorted(set(s.index).union(dates)))).ffill().reindex(dates)
    except Exception:
        s = pd.Series(np.nan, index=dates)
    _MEM[key] = s
    return s


def _sector(panel) -> pd.Series:
    """申万二级行业映射（6 位码 → 行业名）"""
    key = _pkey(panel, "sector")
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


def _limit_thr(panel) -> pd.DataFrame:
    """涨停阈值（小数）：ST 5% / 创业板·科创板 20% / 北交所 30% / 其余 10%"""
    codes = list(panel["close"].columns)
    st = _bars_col(panel, "is_st").fillna(0) > 0
    thr = pd.Series(0.10, index=codes, dtype=float)
    for c in codes:
        b = c.split(".")[0]
        if b.startswith(("300", "301", "688", "689")):
            thr[c] = 0.20
        elif b.startswith(("4", "8", "920")):
            thr[c] = 0.30
    m = pd.DataFrame(np.repeat(thr.values[None, :], len(panel["close"]), axis=0),
                     index=[str(x)[:10] for x in panel["close"].index], columns=codes)
    m[st.values] = 0.05                                     # ST 5% 板
    return m


def _limit_up(panel) -> pd.DataFrame:
    """今日涨停（近似：pct_chg ≥ 阈值 − 0.3pp）"""
    return _bars_col(panel, "pct_chg") >= (_limit_thr(panel) * 100 - 0.3)


# ────────────────────────── 事件/涨停族 ──────────────────────────
def f_o2c(p):
    """日内收益 o2c = close/open − 1"""
    o = p["open"].astype(float)
    return p["close"].astype(float) / o.replace(0, np.nan) - 1


def f_limit_up_premium(p):
    """昨板今收溢价（仓库既有语义）：昨日涨停 → 今日 close/昨收 − 1；否则 NaN"""
    lu = _limit_up(p)
    today = p["close"].astype(float) / p["preclose"].astype(float).replace(0, np.nan) - 1
    return today.where(lu.shift(1).fillna(False))


def f_limit_up_vol_ratio(p):
    """涨停日量比：今日涨停 → volume / 前5日均量；否则 NaN（稀疏事件因子，口径同 limit_up_turn 族）"""
    lu = _limit_up(p)
    v = p["volume"].astype(float)
    base = v.rolling(5, min_periods=3).mean().shift(1)
    return (v / base.replace(0, np.nan)).where(lu)


def f_open_limit_up_fail(p):
    """炸板近似（仓库既有语义）：开盘接近涨停 且 收盘未涨停 → 1，否则 0"""
    thr = _limit_thr(p)
    op = p["open"].astype(float) / p["preclose"].astype(float).replace(0, np.nan) - 1
    fail = (op >= thr - 0.005) & (~_limit_up(p))
    return fail.astype(float)


# ────────────────────────── 残差动量 ──────────────────────────
def f_res_alpha21(p):
    """21 日残差动量：个股 21 日累计 − β×基准 21 日累计（β=过去120日 OLS 斜率，日收益口径）

    β 用 E[xy]−E[x]E[y] 直接算（`DataFrame.rolling().cov(Series)` 会按 name 对齐 → 全 NaN 陷阱）。
    """
    close = p["close"].astype(float)
    ret = close.pct_change()
    mkt = _index_ret(p).pct_change()
    m120 = mkt.rolling(120, min_periods=60).mean()
    cov = (ret.mul(mkt, axis=0)).rolling(120, min_periods=60).mean() - \
        ret.rolling(120, min_periods=60).mean().mul(m120, axis=0)
    var = mkt.rolling(120, min_periods=60).var()
    beta = cov.div(var.replace(0, np.nan), axis=0)
    r21 = ret.rolling(21, min_periods=15).sum()
    m21 = mkt.rolling(21, min_periods=15).sum()
    return r21 - beta.mul(m21, axis=0)


# ────────────────────────── 行业族（申万二级，剔除自身） ──────────────────────────
def _sector_agg(panel, member_stat: pd.DataFrame, min_n=3) -> pd.DataFrame:
    """按申万二级聚合（剔除自身）：member_stat(date × code) → 行业均值广播回个股"""
    sec = _sector(panel)
    out = pd.DataFrame(np.nan, index=member_stat.index, columns=member_stat.columns)
    for s, grp in sec.dropna().groupby(sec):
        members = [c for c in grp.index if c in member_stat.columns]
        if len(members) < min_n:
            continue
        sub = member_stat[members]
        cnt = sub.notna().sum(axis=1).values
        tot = sub.sum(axis=1).values
        loo = (tot[:, None] - sub.values) / np.where(cnt[:, None] - 1 <= 0, np.nan, cnt[:, None] - 1)
        out[members] = loo
    return out


def _mkt_mean(mat: pd.DataFrame) -> pd.Series:
    return mat.mean(axis=1)


def _sector_sum(panel, mat: pd.DataFrame, min_n=3) -> pd.DataFrame:
    """按申万二级聚合**行业合计**（剔除自身）：mat(date × code) → 行业合计广播回个股

    与 `_sector_agg`（行业**均值**）同源同口径（同一 `sector_pool.json::stocks` 申万二级映射、
    同样剔除自身、同样 min_n=3），供"行业总额/占比"类因子使用（均值无法还原占比所需的合计）。
    行业缺失或成员 < 3 → 该股 NaN（显式缺口，不猜测行业、不用全市场冒充行业）。
    """
    sec = _sector(panel)
    out = pd.DataFrame(np.nan, index=mat.index, columns=mat.columns)
    for s, grp in sec.dropna().groupby(sec):
        members = [c for c in grp.index if c in mat.columns]
        if len(members) < min_n:
            continue
        sub = mat[members]
        tot = sub.sum(axis=1, min_count=1).values           # 行业合计（同行业非空个股之和）
        loo = tot[:, None] - np.nan_to_num(sub.values)      # 剔除自身
        out[members] = loo
    return out


def f_ind_rs_20(p):
    """行业相对强度：所属行业（剔除自身）20 日收益 − 全市场 20 日收益"""
    ret = p["close"].astype(float).pct_change()
    m20 = ret.rolling(20, min_periods=15).sum()
    return _sector_agg(p, m20) - _mkt_mean(m20).values[:, None]


def f_ind_crowd_60(p):
    """行业拥挤度：行业成交额占全市场比重 ÷ 其 60 日均值 − 1（**真行业聚合**，剔除自身）

    ★2026 审计修复（名实不符）：原实现 `share = amt / amt.sum(axis=1)` 是**个股**成交额占全市场
    比重（无任何行业聚合），却被 `factors/signal_family.py` 记为「行业拥挤度 · 最强行业因子」，
    也与本模块 docstring/`def` 字段声明的"行业成交额占比"不符。
    现按本模块既有行业口径（`sector_pool.json` 申万二级映射 + 剔除自身，与
    `f_ind_rs_20` / `f_ind_moneyflow` / `f_sector_break` **同源同口径**）做真正的行业聚合：
      行业成交额（剔除自身）= Σ 同行业个股 amount − 自身 amount
      share = 行业成交额 / 全市场成交额
      crowd = share ÷ share.rolling(60).mean() − 1
    缺口：无申万二级映射 / 行业内成员 < 3 → 该股 NaN（显式，不用"全市场"冒充行业）。
    """
    amt = p["amount"].astype(float)
    ind_amt = _sector_sum(p, amt)                       # 行业成交额（剔除自身）
    mkt_amt = amt.sum(axis=1, min_count=1)              # 全市场成交额
    share = ind_amt.div(mkt_amt.replace(0, np.nan), axis=0)
    base = share.rolling(60, min_periods=30).mean()
    return share / base.replace(0, np.nan) - 1


def f_ind_moneyflow(p):
    """行业资金流**代理**（本机无逐笔资金流）：行业（剔除自身）成交额 60 日环比 − 全市场同口径

    注：`factors/signal_family.FACTOR_ALIAS` 亦把 ind_moneyflow 按"信号本质代理"处理（→ sentiment）；
    本实现标为代理口径，体检结论只对该代理定义有效。
    """
    amt = p["amount"].astype(float)
    m60 = amt.rolling(60, min_periods=30).mean()
    chg = m60 / m60.shift(60).replace(0, np.nan) - 1
    return _sector_agg(p, chg) - _mkt_mean(chg).values[:, None]


def f_sector_break(p):
    """板块突破：行业等权指数（剔除自身）收盘 ≥ 其过去 60 日最高 → 1，否则 0"""
    ret = p["close"].astype(float).pct_change().fillna(0.0)
    sec_tot = ret.mean(axis=1).fillna(0.0)
    idx_loo = _sector_agg(p, ret)                       # 行业（剔除自身）日收益
    level = (1 + idx_loo.fillna(0.0)).cumprod()
    hi = level.rolling(60, min_periods=30).max().shift(1)
    return (level >= hi).astype(float)


FACTORS = {
    "o2c": {"fn": f_o2c, "direction": -1, "cn": "日内收益(开→收)",
            "def": "close/open-1",
            "basis": "反转族（本仓库：反转族 reversal20/limup_ex/o2c 有效=震荡题材市；A股日内走强次日偏弱）"},
    "limit_up_premium": {"fn": f_limit_up_premium, "direction": 1, "cn": "昨板今收溢价",
                         "def": "昨日涨停 → 今日 close/昨收-1；否则 NaN（**仓库既有语义**，非前视）",
                         "basis": "涨停后强势延续（shortterm_hook 以 rank≥0.85 做 event 加分，方向为正）"},
    "limit_up_vol_ratio": {"fn": f_limit_up_vol_ratio, "direction": -1, "cn": "涨停日量比",
                           "def": "今日涨停 → volume/前5日均量；否则 NaN",
                           "basis": "涨停日放量=封板不实（本仓库实证：涨停日换手低=封得死；稀疏事件口径）"},
    "open_limit_up_fail": {"fn": f_open_limit_up_fail, "direction": -1, "cn": "炸板近似",
                           "def": "开盘≥涨停价附近 且 收盘未涨停 → 1，否则 0（**仓库既有语义**）",
                           "basis": "炸板=封板失败、次日偏弱（shortterm_hook 作为风险维度）"},
    "res_alpha21": {"fn": f_res_alpha21, "direction": -1, "cn": "21日残差动量",
                    "def": "个股21日累计收益 − β×基准21日累计（β=过去120日日收益 OLS）",
                    "basis": "A股动量反向（本仓库 CS-01/CS-03：短期与中期动量均反向）；"
                             "**外部池已裁决 120日动量 Mom120 失效**，本因子仅供体检对照"},
    "ind_rs_20": {"fn": f_ind_rs_20, "direction": -1, "cn": "行业相对强度(20日)",
                  "def": "所属申万二级行业（剔除自身）20日收益 − 全市场20日收益",
                  "basis": "A股行业动量反向；**外部池已裁决「IND 行业层」失效**，本因子供体检对照"},
    "ind_crowd_60": {"fn": f_ind_crowd_60, "direction": -1, "cn": "行业拥挤度(60日)",
                     "def": "**行业**（申万二级，剔除自身）成交额占全市场比重 ÷ 其60日均值 − 1"
                            "（★2026 审计：原实现为个股成交额占比，已改为真行业聚合）",
                     "basis": "拥挤=踩踏风险（本仓库 C3 拥挤度监控同源思想：高分位降权）；"
                              "★实现变更后 ICIR 需重测（旧值 0.455 对应的是个股口径）"},
    "ind_moneyflow": {"fn": f_ind_moneyflow, "direction": 1, "cn": "行业资金流代理(成交额)",
                      "def": "行业（剔除自身）成交额60日环比 − 全市场同口径（**代理口径**：无逐笔资金流数据）",
                      "basis": "资金流入正用；本仓库 FACTOR_ALIAS 亦按代理处理（ind_moneyflow→sentiment）"},
    "sector_break": {"fn": f_sector_break, "direction": -1, "cn": "板块突破",
                     "def": "行业等权指数（剔除自身）≥ 其过去60日最高 → 1，否则 0",
                     "basis": "A股突破多为假突破（本仓库 17 年回测 breakout 胜率 45.5%、负期望）"},
}


def compute(name: str, panel: dict) -> pd.DataFrame:
    rec = FACTORS.get(name)
    if not rec:
        raise KeyError(f"非本模块因子: {name}")
    return rec["fn"](panel)


def note_of(name: str) -> str:
    rec = FACTORS.get(name) or {}
    return (f"外部契约名本地同义实现 | 定义 {rec.get('def', '')} | 方向 {rec.get('direction')} "
            f"依据：{rec.get('basis', '')} | 涨停判定=板块阈值(10/20/30/ST5%)−0.3pp 近似；"
            f"行业=申万二级(剔除自身) | {DISCLOSE}")


if __name__ == "__main__":
    import warnings
    warnings.filterwarnings("ignore")
    sys.path.insert(0, str(BASE))
    from factors.alpha191.engine import build_panel
    p = build_panel(sample_n=120, start="2023-01-01")
    print(f"面板 {p['close'].shape[0]} 交易日 × {p['close'].shape[1]} 只")
    sec = _sector(p)
    print(f"  行业映射覆盖 {int(sec.notna().sum())}/{len(sec)} 只，行业数 {sec.dropna().nunique()}")
    print(f"  涨停阈值样例 {sorted(set(_limit_thr(p).iloc[-1].round(2)))}")
    bad = 0
    for k in FACTORS:
        try:
            df = compute(k, p)
            nn = int(df.notna().sum().sum())
            print(f"  {k:20s} dir={FACTORS[k]['direction']:+d} 非空 {nn:>7d}  末日样例={df.iloc[-1].dropna().head(2).round(3).to_dict()}")
            bad += (nn == 0)
        except Exception as e:
            print(f"  {k:20s} 计算失败: {type(e).__name__} {e}")
            bad += 1
    print("自测", "PASS" if bad == 0 else f"有 {bad} 个异常")
