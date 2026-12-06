# -*- coding: utf-8 -*-
r"""factors/factory/features.py — 因子工厂特征叶子库（公式语言的"词汇表"）

定位：AlphaGPT 公式语言里的**叶子节点**（arity=0）。每个特征是一个「面板 → 矩阵」的
      构造器，输入 `panel: dict[str, DataFrame]`（index=交易日, columns=股票代码），
      输出同形 DataFrame。**算子见 `ops.py`，词表开关见 `config/factor_factory.yaml`。**

★ 特征设计三条纪律：
  1. **原始量纲、不做截面 rank** —— 截面 rank 交给算子 `RANK`/`ZSCORE` 显式表达。
     若把 rank 预烤进特征，时序算子（MA/STD/TSRANK）作用在 (0,1] 区间上会**方差退化**
     （实测教训：rank 后窗口方差退化，时序结构被抹平）。
  2. **不填 0**：不可算处保留 NaN（填 0 会污染截面排序；是否填充由最终打分方决定）。
  3. **不进未来函数**：只用 t 及之前的数据（rolling/shift 全部 `min_periods` 受控）。

特征分族（family）用于报告里的"赛道"归因与多样性控制：
    price(价格形态) / vol(量能) / turn(换手) / liq(流动性) / risk(风险) / size(市值)
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(BASE))

from factors.factory.ops import median_row_std                             # noqa: E402

__all__ = ["FEATURE_REGISTRY", "register_feature", "build_features", "feature_names"]

FEATURE_REGISTRY: dict[str, dict] = {}


def register_feature(name: str, cn: str, family: str, needs: list[str], note: str = ""):
    """注册特征构造器。needs = 需要的面板字段（缺失时该特征整体不可用，不静默编造）"""
    def deco(fn):
        FEATURE_REGISTRY[name] = {"name": name, "fn": fn, "cn": cn, "family": family,
                                  "needs": list(needs), "note": note}
        return fn
    return deco


# ---------------------------------------------------------------- 工具
def _safe_div(a, b):
    """安全除法（0 分母 → NaN，不填 0）。

    ★2026-10-05 修复（**真缺陷**）：原实现是 `a / b` —— 当 `b` 是 **Series**（按日期的市场级序列，
    如 `beta60` 的 `var`）而 `a` 是 **DataFrame** 时，pandas 默认**按列对齐** b 的索引 ⇒ 索引对不上
    ⇒ **整张表全 NaN**。实测 `beta60` 在 1279 日 × 300 只 = 383,700 格里非空 **0** 格，
    却因 `build_features` 的"常量"判据对全 NaN 返回 False 而被当成"可用特征"**持续参与采样**
    （凡含 beta60 的公式必然走到 `low_coverage` 被淘汰 = 纯浪费搜索预算）。
    ⇒ 现在按 `b` 的类型分派：Series 用 `axis=0`（逐行广播），DataFrame 维持原行为。
    """
    if isinstance(b, pd.Series):
        b = b.replace(0.0, np.nan)
        with np.errstate(divide="ignore", invalid="ignore"):
            return a.div(b, axis=0).replace([np.inf, -np.inf], np.nan)
    b = b.replace(0.0, np.nan)
    with np.errstate(divide="ignore", invalid="ignore"):
        return (a / b).replace([np.inf, -np.inf], np.nan)


def _f(x) -> pd.DataFrame:
    return x.astype(float) if isinstance(x, pd.DataFrame) else pd.DataFrame(x).astype(float)


# ---------------------------------------------------------------- 价格形态 price
@register_feature("ret1", "当日收益", "price", ["close", "preclose"], "close/preclose-1")
def _ret1(panel):
    c, p = _f(panel["close"]), _f(panel["preclose"])
    r = _safe_div(c, p) - 1.0
    return r.where(p.notna(), c.pct_change())


@register_feature("ret5", "5日收益", "price", ["close"])
def _ret5(panel):
    return _f(panel["close"]).pct_change(5)


@register_feature("ret20", "20日收益", "price", ["close"])
def _ret20(panel):
    return _f(panel["close"]).pct_change(20)


@register_feature("ret60", "60日收益", "price", ["close"])
def _ret60(panel):
    return _f(panel["close"]).pct_change(60)


@register_feature("bias20", "20日乖离", "price", ["close"])
def _bias20(panel):
    c = _f(panel["close"])
    return _safe_div(c, c.rolling(20, min_periods=15).mean()) - 1.0


@register_feature("near_high20", "距20日高点", "price", ["close"])
def _near_high20(panel):
    c = _f(panel["close"])
    return _safe_div(c, c.rolling(20, min_periods=15).max())


@register_feature("near_high60", "距60日高点", "price", ["close"])
def _near_high60(panel):
    c = _f(panel["close"])
    return _safe_div(c, c.rolling(60, min_periods=40).max())


@register_feature("near_high250", "距250日高点", "price", ["close"])
def _near_high250(panel):
    c = _f(panel["close"])
    return _safe_div(c, c.rolling(250, min_periods=150).max())


@register_feature("price_pos20", "20日价格位置", "price", ["close", "high", "low"])
def _price_pos20(panel):
    c, h, l = _f(panel["close"]), _f(panel["high"]), _f(panel["low"])
    hi = h.rolling(20, min_periods=15).max()
    lo = l.rolling(20, min_periods=15).min()
    return _safe_div(c - lo, hi - lo)


@register_feature("hl_range", "日振幅", "price", ["high", "low", "preclose"])
def _hl_range(panel):
    return _safe_div(_f(panel["high"]) - _f(panel["low"]), _f(panel["preclose"]))


@register_feature("amp20", "20日平均振幅", "price", ["high", "low", "preclose"])
def _amp20(panel):
    return _hl_range(panel).rolling(20, min_periods=15).mean()


@register_feature("body", "实体强度", "price", ["close", "open", "preclose"])
def _body(panel):
    return _safe_div(_f(panel["close"]) - _f(panel["open"]), _f(panel["preclose"]))


@register_feature("upper_shadow", "上影线", "price", ["high", "open", "close", "preclose"])
def _upper_shadow(panel):
    return _safe_div(_f(panel["high"]) - np.maximum(_f(panel["open"]), _f(panel["close"])),
                     _f(panel["preclose"]))


@register_feature("lower_shadow", "下影线", "price", ["low", "open", "close", "preclose"])
def _lower_shadow(panel):
    return _safe_div(np.minimum(_f(panel["open"]), _f(panel["close"])) - _f(panel["low"]),
                     _f(panel["preclose"]))


@register_feature("gap", "跳空", "price", ["open", "preclose"])
def _gap(panel):
    return _safe_div(_f(panel["open"]), _f(panel["preclose"])) - 1.0


@register_feature("vwap_dev", "收盘偏离均价", "price", ["close", "vwap"])
def _vwap_dev(panel):
    return _safe_div(_f(panel["close"]), _f(panel["vwap"])) - 1.0


@register_feature("rsi14", "RSI14", "price", ["close"])
def _rsi14(panel):
    d = _f(panel["close"]).diff()
    up = d.clip(lower=0).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    return 100.0 - 100.0 / (1.0 + _safe_div(up, dn))


# ---------------------------------------------------------------- 量能 vol
@register_feature("vol_ratio20", "量比20", "vol", ["volume"])
def _vol_ratio20(panel):
    v = _f(panel["volume"])
    return _safe_div(v, v.rolling(20, min_periods=15).mean()) - 1.0


@register_feature("amt_ratio20", "额比20", "vol", ["amount"])
def _amt_ratio20(panel):
    a = _f(panel["amount"])
    return _safe_div(a, a.rolling(20, min_periods=15).mean()) - 1.0


@register_feature("up_vol_ratio20", "上涨量占比20", "vol", ["volume", "close"])
def _up_vol_ratio20(panel):
    v, c = _f(panel["volume"]), _f(panel["close"])
    up = v.where(c.pct_change() > 0, 0.0)
    return _safe_div(up.rolling(20, min_periods=15).sum(),
                     v.rolling(20, min_periods=15).sum())


# ---------------------------------------------------------------- 换手 turn
@register_feature("turn1", "当日换手率", "turn", ["turn"])
def _turn1(panel):
    return _f(panel["turn"])


@register_feature("turn_ma5", "5日均换手", "turn", ["turn"])
def _turn_ma5(panel):
    return _f(panel["turn"]).rolling(5, min_periods=4).mean()


@register_feature("turn_ma20", "20日均换手", "turn", ["turn"])
def _turn_ma20(panel):
    return _f(panel["turn"]).rolling(20, min_periods=15).mean()


@register_feature("turn_std20", "20日换手波动", "turn", ["turn"])
def _turn_std20(panel):
    return _f(panel["turn"]).rolling(20, min_periods=15).std()


@register_feature("turn_cv20", "20日换手变异系数", "turn", ["turn"])
def _turn_cv20(panel):
    t = _f(panel["turn"])
    return _safe_div(t.rolling(20, min_periods=15).std(), t.rolling(20, min_periods=15).mean())


@register_feature("turn_accel", "换手加速度", "turn", ["turn"])
def _turn_accel(panel):
    return _safe_div(_turn_ma5(panel), _turn_ma20(panel)) - 1.0


@register_feature("turn_z20", "换手20日时序z", "turn", ["turn"])
def _turn_z20(panel):
    t = _f(panel["turn"])
    return _safe_div(t - t.rolling(20, min_periods=15).mean(),
                     t.rolling(20, min_periods=15).std())


# ---------------------------------------------------------------- 流动性 liq
@register_feature("illiq20", "20日非流动性(Amihud)", "liq", ["close", "amount", "preclose"])
def _illiq20(panel):
    r = _ret1(panel).abs()
    return -_safe_div(r, _f(panel["amount"])).rolling(20, min_periods=15).mean()


@register_feature("amt_log", "成交额对数", "liq", ["amount"])
def _amt_log(panel):
    return np.log1p(_f(panel["amount"]))


# ---------------------------------------------------------------- 风险 risk
@register_feature("lowvol20", "20日低波", "risk", ["close", "preclose"])
def _lowvol20(panel):
    return -_ret1(panel).rolling(20, min_periods=15).std()


@register_feature("lowvol60", "60日低波", "risk", ["close", "preclose"])
def _lowvol60(panel):
    return -_ret1(panel).rolling(60, min_periods=40).std()


@register_feature("skew20", "20日收益偏度", "risk", ["close", "preclose"])
def _skew20(panel):
    return _ret1(panel).rolling(20, min_periods=15).skew()


@register_feature("max_ret20", "20日最大单日收益", "risk", ["close", "preclose"])
def _max_ret20(panel):
    return _ret1(panel).rolling(20, min_periods=15).max()


@register_feature("beta60", "60日市场beta", "risk", ["close", "preclose"])
def _beta60(panel):
    r = _ret1(panel)
    m = r.mean(axis=1)
    rm = r.rolling(60, min_periods=40).mean()
    mm = m.rolling(60, min_periods=40).mean()
    cov = r.sub(rm, axis=0).mul(m - mm, axis=0).rolling(60, min_periods=40).mean()
    var = (m - mm).pow(2).rolling(60, min_periods=40).mean()
    return _safe_div(cov, var)


# ---------------------------------------------------------------- 市值 size
@register_feature("ln_float_mv", "流通市值对数(近似)", "size", ["amount", "turn"])
def _ln_float_mv(panel):
    """流通市值 ≈ 成交额 / (换手率/100)（换手率单位 %）；对数压缩。

    ★口径披露：这是**由成交额与换手率反推**的近似值，与 hist_mv.db 的月度流通市值
      不会逐日一致（口径：本式逐日、hist_mv 月度快照）。用于**搜索期的市值暴露控制**，
      不作为对外交付的市值数据。
    """
    a, t = _f(panel["amount"]), _f(panel["turn"])
    return np.log(_safe_div(a, t / 100.0))


# ================================================================ 扩展数据域（★2026-10-05 新赛道）
# ★口径纪律（三条，写下来免得下次踩）：
#   1. 这些面板字段由 `factors/factory/extras.py` 装载，**PIT 右移已在装载层完成**
#      （日频披露类 `shift=1`；股东户数按 `ann_date` 对齐）⇒ 叶子**不得再 shift**，否则双重滞后；
#   2. 事件型字段（`lhb_*`）的「当日未上榜 = 0」由装载层的**覆盖掩码**保证（表外为 NaN，
#      不会造出"表还没开始就报 0 次"的假 0）；
#   3. 未启用扩域时这些叶子会被 `build_features` 如实报「缺面板字段」并跳过 —— 不崩、不编造。
#   字段清单/来源/单位见 `factors/factory/extras.py`；开关在 `config/factor_factory.yaml::extras`。

@register_feature("mgn_rz_chg5", "融资余额5日变化", "资金", ["mgn_rz_balance"],
                  "两融：融资余额（杠杆存量）5 个交易日变化率")
def _mgn_rz_chg5(panel):
    b = _f(panel["mgn_rz_balance"])
    return _safe_div(b, b.shift(5)) - 1.0


@register_feature("mgn_rz_z20", "融资余额20日时序z", "资金", ["mgn_rz_balance"],
                  "两融：融资余额相对自身 20 日历史的 z（存量异动，去量纲）")
def _mgn_rz_z20(panel):
    b = _f(panel["mgn_rz_balance"])
    return _safe_div(b - b.rolling(20, min_periods=15).mean(),
                     b.rolling(20, min_periods=15).std())


@register_feature("mgn_buy_to_amt", "融资买入占成交额", "资金", ["mgn_rz_buy", "amount"],
                  "两融：当日融资买入额 ÷ 成交额（杠杆增量强度；与余额口径互补）")
def _mgn_buy_to_amt(panel):
    return _safe_div(_f(panel["mgn_rz_buy"]), _f(panel["amount"]))


@register_feature("mgn_net_to_amt", "融资净买入占成交额", "资金", ["mgn_rz_net", "amount"],
                  "两融：当日融资净买入（买入−偿还）÷ 成交额")
def _mgn_net_to_amt(panel):
    return _safe_div(_f(panel["mgn_rz_net"]), _f(panel["amount"]))


@register_feature("mgn_slo_z20", "融券余量20日时序z", "资金", ["mgn_slo_volume"],
                  "两融：融券余量（空头存量）相对自身 20 日历史的 z")
def _mgn_slo_z20(panel):
    v = _f(panel["mgn_slo_volume"])
    return _safe_div(v - v.rolling(20, min_periods=15).mean(),
                     v.rolling(20, min_periods=15).std())


@register_feature("lhb_cnt20", "近20日登榜次数", "资金", ["lhb_on"],
                  "龙虎榜：近 20 个交易日上榜次数（关注度代理；0 = 期间未上榜）")
def _lhb_cnt20(panel):
    return _f(panel["lhb_on"]).rolling(20, min_periods=15).sum()


@register_feature("lhb_net_ratio20", "龙虎榜净买强度20", "资金", ["lhb_net_buy", "lhb_amount"],
                  "龙虎榜：近 20 日净买额 ÷ 榜上成交额（口径同 factors/alt_data_factors.py）。"
                  "★2026-10-05 实测：该式在 300 只大市值池里**分年覆盖率只有 0.039~0.107**"
                  "（未上榜时分子分母同为 0 ⇒ 除出 NaN，而本库禁止填 0）⇒ **默认停用**；"
                  "先例那份能跑，是因为它最后 `.fillna(0.0)` 把「没上榜」写成了 0。"
                  "留给「小市值 / 事件密集池」显式启用。")
def _lhb_net_ratio20(panel):
    nb = _f(panel["lhb_net_buy"]).rolling(20, min_periods=1).sum()
    la = _f(panel["lhb_amount"]).rolling(20, min_periods=1).sum()
    return _safe_div(nb, la)


@register_feature("lhb_net_to_amt20", "龙虎榜净买占成交额20", "资金", ["lhb_net_buy", "amount"],
                  "龙虎榜：近 20 日净买额 ÷ **近 20 日成交额**。分母恒有定义 ⇒ 未上榜自然为 0，"
                  "语义 =「相对自身成交量的净买强度」，去量纲且无 0/0 空洞。"
                  "★与上一条 `lhb_net_ratio20` 的**分母不同**（榜上成交额 vs 全市场成交额），引用勿混")
def _lhb_net_to_amt20(panel):
    nb = _f(panel["lhb_net_buy"]).rolling(20, min_periods=1).sum()
    amt = _f(panel["amount"]).rolling(20, min_periods=15).sum()
    return _safe_div(nb, amt)


@register_feature("gdhs_chg", "股东户数环比(PIT)", "筹码", ["gdhs_chg_pct"],
                  "股东户数环比变动（上游 percent；按公告日 PIT 对齐）。户数下降 = 筹码集中")
def _gdhs_chg(panel):
    return _f(panel["gdhs_chg_pct"])


# ---------------------------------------------------------------- 第四批：机构 / 交易状态 / 分红（★2026-10-06）
# ★口径纪律同前：PIT 与 shift 都在**装载层**做过（机构类按公告日、交易状态/分红 shift=1）⇒ 叶子不再 shift。

@register_feature("insti_cnt", "机构持有家数", "机构", ["hn_insti_count"],
                  "机构持仓：持有该股的机构家数（按公告日 PIT；家数上升 = 机构关注度提升）")
def _insti_cnt(panel):
    return _f(panel["hn_insti_count"])


@register_feature("insti_hold_chg", "机构持股变动(近似1期)", "机构", ["hn_insti_holdings"],
                  "机构持仓：机构合计持股 60 个交易日变化率。★口径披露：本表**无上一期字段**，"
                  "用 **60 交易日 ≈ 1 个季度** 近似「环比」，是近似而非严格上期（引用时须带此说明）")
def _insti_hold_chg(panel):
    v = _f(panel["hn_insti_holdings"])
    return _safe_div(v, v.shift(60)) - 1.0


@register_feature("risk_flag", "风险警示", "交易状态", ["ts_risk_warning"],
                  "交易状态：风险警示（1=*ST/ST 等）。★当状态轴用，别当收益信号单独解读")
def _risk_flag(panel):
    return _f(panel["ts_risk_warning"])


@register_feature("halt_cnt20", "近20日停牌天数", "交易状态", ["ts_is_trading"],
                  "交易状态：近 20 个交易日中「未交易」的天数（停牌/长期停牌代理；流动性风险轴）")
def _halt_cnt20(panel):
    return (1.0 - _f(panel["ts_is_trading"])).rolling(20, min_periods=15).sum()


@register_feature("div_ttm", "近250日每10股派息", "分红", ["div_fenhong"],
                  "分红：近 250 个交易日每 10 股派息合计（税前）＝股息率的**分子**（分母需另配；"
                  "上游单位已核实为元/10 股）")
def _div_ttm(panel):
    return _f(panel["div_fenhong"]).rolling(250, min_periods=60).sum()


# ---------------------------------------------------------------- 第五批：报告期末型（加保守滞后）★2026-10-06
# ★这些域**只有报告期末、没有公告日** ⇒ 装载层已把可用日推后 `report_lag_days`（默认 45 天，配置项）
#   ⇒ 叶子照常直接用，**不再额外 shift**（否则双重滞后）。

@register_feature("insti_ratio", "机构合计持股占比", "机构", ["ih_insti_ratio"],
                  "机构持仓：机构合计持股占流通股 %（按 org_type 求和；可用日 = 期末 + 保守滞后，无前视）")
def _insti_ratio(panel):
    return _f(panel["ih_insti_ratio"])


@register_feature("insti_cnt_all", "机构持有家数(汇总)", "机构", ["ih_insti_cnt"],
                  "机构持仓：各类型机构持有家数之和（关注度/覆盖度；比单一类型更抗噪）")
def _insti_cnt_all(panel):
    return _f(panel["ih_insti_cnt"])


@register_feature("top10_float_ratio", "十大流通股东合计占比", "筹码", ["fh_top10_ratio"],
                  "筹码集中度：十大流通股东合计持股占流通股 %（可用日 = 期末 + 保守滞后）")
def _top10_float_ratio(panel):
    return _f(panel["fh_top10_ratio"])


# ---------------------------------------------------------------- 第六批：窄窗口域（市场级宽度 × 个股 β）★2026-10-06
# ★口径说明：市场级宽度序列**每股同值**，直接当叶子会被判"常量"丢掉 ⇒ 必须**条件暴露**：
#   用个股 β 当暴露维度（先例 `factors/ext_levistock_factors.py::kph_breadth_beta` 的同一理由）。
# ★窗口：宽度自 **2024-06-03** 起 ⇒ 本叶子只在把评估窗口后移（`--eval-start 2024-06-25`）后才有覆盖。

@register_feature("breadth_beta", "宽度动量×β", "宽度", ["mb_rise_ratio", "close", "preclose"],
                  "市场宽度动量（上涨占比 − 其 20 日均值）× 个股 60 日 β。"
                  "★「市场级信号转横截面」的合法做法（条件暴露）；全窗口下 2020-2023 无覆盖。"
                  "★实现注意：β 用**同模块的 `_beta60(panel)`**，不要写进 `needs` —— "
                  "`needs` 只接受**面板字段**（`beta60` 是叶子/特征，不在面板里；写错会被 "
                  "`build_features` 判「缺面板字段」静默跳过，实测踩过）")
def _breadth_beta(panel):
    b = _f(panel["mb_rise_ratio"])
    mom = b - b.rolling(20, min_periods=15).mean()
    return mom.mul(_beta60(panel))


# ---------------------------------------------------------------- 第七批：龙虎榜**席位级**（R2）★2026-10-06
# ★口径纪律同前：业务元组去重、事件零掩码、PIT 右移（shift=1）都在**装载层**（`extras.py` ⑪）完成
#   ⇒ 叶子**不再 shift**、也不再补 0（否则双重滞后/编造）。
# ★★必须先知道的边界（2026-10-06 实测，见 `_tmp/_seat_span_freq.txt`）：池内（2020-12 流通市值 top300）
#   龙虎榜揭视频率 **0.427%**（1,971 个股票日 / 1,539 交易日×300 只），单只股票平均 0.86 次/年
#   ⇒ 比值类字段 99.57% 的格子是 NaN。`seat_retail_z20` 因此**全空不可用**（见该叶子 docstring），
#   这是「数据事实」而不是实现缺陷；席位通道的价值在小市值/事件密集池。

@register_feature("seat_retail_z20", "散户席位净买占比20日z", "资金", ["seat_retail_to_amt"],
                  "龙虎榜席位级：散户席位净买占榜单成交额比的 **20 日时序 z**"
                  "（写法同 `turn_z20`/`mgn_rz_z20`：rolling(20, min_periods=15)，不 shift）。"
                  "★2026-10-06 实测：池内龙虎榜揭视频率仅 0.427%（1,971/461,700 股票日）⇒ "
                  "该比值 99.57% 的格子是 NaN，20 日窗口几乎恒不足 15 个非空 ⇒ 本叶子在 300 只大市值池里"
                  "**全空**，被 `build_features` 判「全空」剔除。要用必须换成小市值/事件密集池"
                  "（或先把评估池改成 LHB 事件股），不要靠 fillna 救它")
def _seat_retail_z20(panel):
    r = _f(panel["seat_retail_to_amt"])
    return _safe_div(r - r.rolling(20, min_periods=15).mean(),
                     r.rolling(20, min_periods=15).std())


@register_feature("seat_retail_net20", "散户席位净买20日累计(稳定化)", "资金", ["seat_retail_net"],
                  "龙虎榜席位级：**散户通道净买额的 20 日累计**，经 `LOG(ABS(x)+1)*SIGN(x)` 稳定化。"
                  "★为什么必须是累计形式（2026-10-06 实测，`_tmp/_seat_leaf_probe.txt`）："
                  "池内散户席位事件只落在 **341/1279 = 26.7%** 的交易日 ⇒ **当日水平**形态有 73% 的行"
                  "截面 std=0，被工厂判「常量」剔除（实测 median_row_std = 0）；累计后覆盖 "
                  "2021:0.8915 / 2022-2026:1.0，median_row_std = 2.0007 ⇒ 存活。"
                  "★这是**规格外的补充叶子**：R2 规格只要求 2 个叶子，但候选 ③④⑥ 需要把"
                  "「散户席位净买」本身当 token，而规格里的 `seat_retail_z20` 实测全空、"
                  "`seat_retail_vs_inst` 已含机构腿 ⇒ 不加本叶子则 ③④⑥ 无法表达")
def _seat_retail_net20(panel):
    x = _f(panel["seat_retail_net"]).rolling(20, min_periods=15).sum()
    return np.log1p(x.abs()) * np.sign(x)


@register_feature("seat_retail_vs_inst", "散户−机构席位净买(稳定化)", "资金",
                  ["seat_retail_net", "seat_inst_net"],
                  "龙虎榜席位级：**散户通道净买 − 机构专用净买**（元），经 "
                  "`LOG(ABS(x)+1)*SIGN(x)` 稳定化（保留符号、压缩量纲；两腿同为事件零语义，"
                  "未上榜日 x=0 ⇒ 叶子=0）。口径 = 「当日上榜资金里，散户与机构谁在买」。"
                  "★0 值占比高（未上榜日），本体上界受 0.427% 揭视频率限制；与 `lhb_cnt20` 同类，"
                  "**别单独当信号**，要与换手/筹码维度组合")
def _seat_retail_vs_inst(panel):
    x = _f(panel["seat_retail_net"]) - _f(panel["seat_inst_net"])
    return np.log1p(x.abs()) * np.sign(x)


# ---------------------------------------------------------------- 第三批：估值 / 资金流（★2026-10-05）
# ★估值为什么用**倒数**而不是直接给 PE：PE 可为负（亏损股），"PE 越小越便宜"在负值区**语义翻转**；
#   1/PE（= EP，盈利收益率）符号自洽（亏损 ⇒ EP<0 ⇒ 排序在最后），是估值因子的标准写法。
#   同理 BP=1/PB、SP=1/PS。三者的分母都不可能为 0 吗？PB≈0 意味着净资产≈0（极少但存在）
#   ⇒ `_safe_div` 已把 0 分母转 NaN（不填 0、不编造）。

@register_feature("val_ep", "盈利收益率EP(1/PE)", "估值", ["val_pe_ttm"],
                  "估值：1/PE(TTM)。★用倒数是为了让负 PE（亏损）落在排序末端，而不是被当成最便宜")
def _val_ep(panel):
    return _safe_div(1.0, _f(panel["val_pe_ttm"]))


@register_feature("val_bp", "账面市值比BP(1/PB)", "估值", ["val_pb_mrq"],
                  "估值：1/PB(MRQ)，账面市值比（Fama-French HML 的标准形式，无量纲）")
def _val_bp(panel):
    return _safe_div(1.0, _f(panel["val_pb_mrq"]))


@register_feature("val_sp", "销售市值比SP(1/PS)", "估值", ["val_ps_ttm"],
                  "估值：1/PS(TTM)。对亏损但高增长的公司比 EP 更稳定（PS 鲜有负值）")
def _val_sp(panel):
    return _safe_div(1.0, _f(panel["val_ps_ttm"]))


@register_feature("mf_main_to_amt", "主力净流入占成交额", "资金流", ["mf_main_net", "amount"],
                  "资金流：当日主力净流入 ÷ 成交额（★不用上游 `main_ratio`：该列历史上混过两种口径，"
                  "见 data_contract；本式分母与面板同源，口径自洽可复算）")
def _mf_main_to_amt(panel):
    return _safe_div(_f(panel["mf_main_net"]), _f(panel["amount"]))


@register_feature("mf_main_to_amt20", "主力净流入占成交额20", "资金流", ["mf_main_net", "amount"],
                  "资金流：近 20 日主力净流入合计 ÷ 近 20 日成交额合计（去量纲、抗单日噪声）")
def _mf_main_to_amt20(panel):
    num = _f(panel["mf_main_net"]).rolling(20, min_periods=15).sum()
    den = _f(panel["amount"]).rolling(20, min_periods=15).sum()
    return _safe_div(num, den)


# ================================================================ 装配
def feature_names(only: list[str] | None = None) -> list[str]:
    return sorted(only) if only else sorted(FEATURE_REGISTRY)


def build_features(panel: dict, names: list[str] | None = None,
                   progress=None) -> tuple[dict, dict]:
    """按需构造特征矩阵 → ({name: DataFrame}, {name: 失败原因})

    ★缺字段的特征**整体跳过并如实记录**，绝不用 0/均值填充冒充可用（AGENTS.md 数据边界）。
    """
    names = names or list(FEATURE_REGISTRY)
    out, failed = {}, {}
    ref = None
    for k, v in panel.items():
        if isinstance(v, pd.DataFrame):
            ref = v
            break
    if ref is None:
        raise ValueError("面板为空")
    for i, nm in enumerate(names, 1):
        rec = FEATURE_REGISTRY.get(nm)
        if rec is None:
            failed[nm] = "未注册"
            continue
        miss = [f for f in rec["needs"] if f not in panel or panel[f] is None]
        if miss:
            failed[nm] = f"缺面板字段 {miss}"
            continue
        try:
            m = rec["fn"](panel)
            m = pd.DataFrame(m, index=ref.index, columns=ref.columns).astype(float)
            m = m.replace([np.inf, -np.inf], np.nan)
            # ★2026-10-05 新增：**全空叶子必须先于"常量"判据被拦下**。
            #   为什么：`median_row_std(m) < 1e-12` 对全 NaN 返回 **False**（NaN 比较恒假）
            #   ⇒ 全 NaN 的叶子会被当成"可用特征"进入词表、被生成器反复采样（实测 `beta60` 383,700 格
            #   非空 0 格却一直在词表里）。凡含它的公式必然 low_coverage 淘汰 = 白烧搜索预算。
            if int(m.notna().to_numpy().sum()) == 0:
                failed[nm] = "全空（面板内无任何非空值）"
                continue
            if median_row_std(m) < 1e-12:
                failed[nm] = "常量（面板内无截面差异）"
                continue
            out[nm] = m
        except Exception as e:                                  # noqa: BLE001 —— 逐特征隔离
            failed[nm] = f"{type(e).__name__}: {e}"
        if progress:
            progress(i, len(names), nm)
    return out, failed
