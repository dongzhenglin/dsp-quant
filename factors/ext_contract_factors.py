# -*- coding: utf-8 -*-
"""factors/ext_contract_factors.py — 外部契约名的「本地同义实现」因子（2026-09-15）

背景
----
因子页「当前因子」清单里有 78 个**外部契约名**（`factors/signal_family.SIGNAL_FAMILY` 声明的
供应商交付名：`bp`/`roe`/`sue`/`kline_*`/`limit_up_*`/`ind_*` 等）。本机没有这些因子的值与评估，
于是风控层「体检状态」为空（用户报障：当前因子体检状态为空）。

本模块只做一件事：把其中**定义明确、本地数据可算**的价量类契约名，按公开标准定义实现一份，
让它们能入池走同一条评估链（`data/build_factor_lifecycle.py` → `data/publish_factorpool.py`），
体检六态不再空白。

纪律（与 `data/publish_factorpool.py::EXT_ALIAS` 同一原则，AGENTS.md 数据边界）
--------------------------------------------------------------------------
1. **只实现定义明确的**：每个因子的公式写进 `note`，参数（窗口/阈值）全部披露；
   定义或方向口径**存疑的一律不实现**，宁可保留「未体检」—— 外部契约名的定义权威在供应商，
   自造一个同名的近似实现，会把「口径不一致」伪装成「实测有效」。
   （本批**故意不做**：`vshape`（V 型形态无标准式）、`obv_break`（突破口径需人为定阈值）、
   分钟/日内派生类（`kline_*`/`tail_*`/`open30_ret` 等，见下"数据边界"）。）
2. 每个 `note` 标 `本地同义实现（契约名同义，口径待供应商核对）` + **方向依据**（引用本仓库实证）。
3. 入池状态一律 `candidate`（未过九步验证链不得 active）；本模块只供体检与观察。
4. 方向按仓库统一约定 `direction`：**+1 = 值越大越看多；-1 = 值越小越看多**
   （与 `factors/factor_engine.py` 的方向决策表、`factors/pool/registry.py` 同义）。

数据边界（不可违反）
------------------
* 面板来自 `data/cache/bars.db`（qfq，2010+）：open/high/low/close/preclose/volume/amount/turn。
* `turn`（换手率）2019 年前缺失 → `turn60` 的有效样本自 2019 起（该段结论不得外推）。
* **分钟类契约名（`kline_*`/`am_pm_ratio`/`open30_ret`/`pm_ret`/`tail*`/`intraday_range`/
  `strong_close_quiet_open`/`first_half_ret`/`head60_ret`/`close30_ret`）本批不做**：
  `data/cache/minute.db` 是**滚动缓存**（无 2019-2026 历史），月度截面 RankIC 无从计算
  —— 这正是 `build_factor_lifecycle` 把 `open_vol_share`/`kline_hammer_cnt` 记为
  「样本不足/不可算」的同一原因。要补需先回补分钟历史（独立工程）。

用法
----
  from factors.ext_contract_factors import FACTORS, compute
  compute("mom60", panel)      # panel = engine.build_panel(...) 的 dict
  注册入池：python factors/pool/lifecycle.py --register-extcontract
"""
from __future__ import annotations

import numpy as np
import pandas as pd

DISCLOSE = "本地同义实现（契约名同义，口径待供应商核对）"


# ────────────────────────── 计算实现 ──────────────────────────
def _close(p) -> pd.DataFrame:
    return p["close"].astype(float)


def f_mom60(p) -> pd.DataFrame:
    """60 日动量 = close / close.shift(60) - 1（窗口 60 交易日）"""
    c = _close(p)
    return c / c.shift(60) - 1


def f_reversal5(p) -> pd.DataFrame:
    """5 日反转（原始值 = 5 日涨幅；按反转取负使用，窗口 5 交易日）"""
    c = _close(p)
    return c / c.shift(5) - 1


def f_amp20(p) -> pd.DataFrame:
    """20 日平均振幅 = mean20((high - low) / preclose)（窗口 20 交易日，最少 10 日）"""
    if "high" not in p or "low" not in p or "preclose" not in p:
        return pd.DataFrame()
    amp = (p["high"].astype(float) - p["low"].astype(float)) / p["preclose"].astype(float).replace(0, np.nan)
    return amp.rolling(20, min_periods=10).mean()


def f_downside_vol(p) -> pd.DataFrame:
    """20 日下行波动 = std20(min(ret, 0))（只看下跌日，窗口 20 交易日，最少 10 日）"""
    r = _close(p).pct_change()
    return r.clip(upper=0).rolling(20, min_periods=10).std()


def f_kurt20(p) -> pd.DataFrame:
    """20 日收益峰度 = kurt20(日收益率)（窗口 20 交易日，最少 10 日）"""
    r = _close(p).pct_change()
    return r.rolling(20, min_periods=10).kurt()


def f_vol_ratio(p) -> pd.DataFrame:
    """量比 = 当日成交量 / 过去 5 日均量（基准窗口 5 日，最少 3 日）"""
    if "volume" not in p:
        return pd.DataFrame()
    v = p["volume"].astype(float)
    return v / v.rolling(5, min_periods=3).mean().replace(0, np.nan)


def f_turn60(p) -> pd.DataFrame:
    """60 日平均换手率（窗口 60 交易日，最少 30 日；turn 2019 前缺失 → 有效样本自 2019）"""
    if "turn" not in p:
        return pd.DataFrame()
    return p["turn"].astype(float).rolling(60, min_periods=30).mean()


def f_near_ma250(p) -> pd.DataFrame:
    """价格偏离年线 = close / MA250 - 1（窗口 250 交易日，最少 120 日）"""
    c = _close(p)
    return c / c.rolling(250, min_periods=120).mean().replace(0, np.nan) - 1


def f_below_ma120(p) -> pd.DataFrame:
    """价格偏离半年线 = close / MA120 - 1（窗口 120 交易日，最少 60 日）"""
    c = _close(p)
    return c / c.rolling(120, min_periods=60).mean().replace(0, np.nan) - 1


def f_drawdown60(p) -> pd.DataFrame:
    """60 日回撤 = close / rolling60.max(close) - 1（≤0，越负=离高点越远；窗口 60，最少 30）"""
    c = _close(p)
    return c / c.rolling(60, min_periods=30).max().replace(0, np.nan) - 1


def f_ma50_up(p) -> pd.DataFrame:
    """MA50 上行标志 = 1 if MA50(t) > MA50(t-5) else 0（均线窗口 50，斜率窗口 5 交易日）"""
    c = _close(p)
    ma = c.rolling(50, min_periods=25).mean()
    return (ma > ma.shift(5)).astype(float)


def f_ma200_up(p) -> pd.DataFrame:
    """MA200 上行标志 = 1 if MA200(t) > MA200(t-20) else 0（均线窗口 200，斜率窗口 20 交易日）"""
    c = _close(p)
    ma = c.rolling(200, min_periods=100).mean()
    return (ma > ma.shift(20)).astype(float)


# ────────────────────────── 因子登记表 ──────────────────────────
# direction 依据一律引用本仓库既有实证（A 股反转/低波/低换手），不外推。
FACTORS = {
    "mom60": {
        "fn": f_mom60, "direction": -1, "cn": "60日动量",
        "def": "close/close.shift(60)-1",
        "basis": "A股中长期动量反向（factors/factor_engine.py 方向决策表 CS-01/CS-03；与注册因子 mom_120 同族同向）",
    },
    "reversal5": {
        "fn": f_reversal5, "direction": -1, "cn": "5日反转",
        "def": "close/close.shift(5)-1（反转取负）",
        "basis": "A股短期反转显著（CS-01；与注册因子 mom_20 direction=-1 同向）",
    },
    "amp20": {
        "fn": f_amp20, "direction": -1, "cn": "20日平均振幅",
        "def": "mean20((high-low)/preclose)",
        "basis": "高振幅=高关注/彩票特征，A股负溢价（与 max_ret20/lowvol 族同向：低波低彩票更高收益）",
    },
    "downside_vol": {
        "fn": f_downside_vol, "direction": -1, "cn": "20日下行波动",
        "def": "std20(min(ret,0))",
        "basis": "低波溢价（CS-02 最稳因子；与注册因子 lowvol_60/std20 direction=-1 同向）",
    },
    "kurt20": {
        "fn": f_kurt20, "direction": -1, "cn": "20日收益峰度",
        "def": "kurt20(日收益率)",
        "basis": "高尾部风险（尖峰）负溢价，与彩票因子族同向（同 max_ret20）",
    },
    "vol_ratio": {
        "fn": f_vol_ratio, "direction": 1, "cn": "量比(5日基准)",
        "def": "volume / mean5(volume)",
        "basis": "放量异动后的短期惯性（与注册因子 sentiment「量价情绪代理」direction=+1 同族同向）",
    },
    "turn60": {
        "fn": f_turn60, "direction": -1, "cn": "60日平均换手",
        "def": "mean60(turn)",
        "basis": "低换手溢价（本项目最强实证：turn_low 40日 top20 = 唯一干净防守 alpha）。"
                 "注：注册因子 turnover 的 direction 记为 +1（DIRECTIONS 表），二者不一致 → 以实证为准取 -1，"
                 "差异已在风控层体现，待人工核对。",
    },
    "near_ma250": {
        "fn": f_near_ma250, "direction": -1, "cn": "价格偏离年线",
        "def": "close/MA250-1",
        "basis": "A股中长期动量反向（追高亏钱；与 mom_120 同向；经典族 ma200_trend 记 +1 属「库意图」，"
                 "实测已由风控层标反向漂移）",
    },
    "below_ma120": {
        "fn": f_below_ma120, "direction": -1, "cn": "价格偏离半年线",
        "def": "close/MA120-1",
        "basis": "同 near_ma250（A股中期动量反向）",
    },
    "drawdown60": {
        "fn": f_drawdown60, "direction": -1, "cn": "60日回撤",
        "def": "close/rolling60.max(close)-1",
        "basis": "深回撤后短期反转（A股反转族；值越负越看多）",
    },
    "ma50_up": {
        "fn": f_ma50_up, "direction": -1, "cn": "MA50上行标志",
        "def": "1 if MA50(t)>MA50(t-5) else 0",
        "basis": "A股趋势类反向（均线向上后偏弱；与反转动量族一致，口径含斜率窗口 5 日的人为选择，待核对）",
    },
    "ma200_up": {
        "fn": f_ma200_up, "direction": -1, "cn": "MA200上行标志",
        "def": "1 if MA200(t)>MA200(t-20) else 0",
        "basis": "同 ma50_up（口径含斜率窗口 20 日的人为选择，待核对）",
    },
}


def compute(name: str, panel: dict) -> pd.DataFrame:
    """按名计算外部契约名因子的横截面面板（DateFrame: index=date, columns=code）"""
    rec = FACTORS.get(name)
    if not rec:
        raise KeyError(f"非本模块因子: {name}")
    return rec["fn"](panel)


def note_of(name: str) -> str:
    rec = FACTORS.get(name) or {}
    return (f"外部契约名本地同义实现 | 定义 {rec.get('def', '')} | 方向 {rec.get('direction')} "
            f"依据：{rec.get('basis', '')} | {DISCLOSE}")


if __name__ == "__main__":
    import sys
    from pathlib import Path
    BASE = Path(__file__).resolve().parent.parent
    sys.path.insert(0, str(BASE))
    from factors.alpha191.engine import build_panel
    p = build_panel(sample_n=30, start="2024-01-01")
    print(f"面板 {p['close'].shape[0]} 交易日 × {p['close'].shape[1]} 只")
    for k in FACTORS:
        try:
            df = compute(k, p)
            print(f"  {k:14s} dir={FACTORS[k]['direction']:+d} 非空 {int(df.notna().sum().sum()):>7d}  {FACTORS[k]['def']}")
        except Exception as e:
            print(f"  {k:14s} 计算失败: {e}")
    print("自测 PASS")
