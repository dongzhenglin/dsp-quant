# -*- coding: utf-8 -*-
"""factors/factory/ops.py — 因子工厂算子库（AlphaGPT 公式语言的算子实现）

定位：AlphaGPT（github.com/imbue-bit/AlphaGPT）的公式语言由「特征叶子 + 算子内部节点」
      构成逆波兰式（RPN）token 序列，`StackVM` 顺序求值。本文件实现**算子语义**，
      求值见 `vm.py`，叶子见 `features.py`，词表装配见 `vocab.py`。

★ 与 `factors/alpha191/ops.py` 的关系（刻意复用、不重复造轮子）：
  - 时序语义（DELAY/MA/STD/TSRANK/CORR/截面 RANK）**直接调用** `factors.alpha191.ops`，
    保证与主系统 Alpha191 因子引擎**同一套口径**（同一处消歧记录，不会两套语义打架）；
  - 本文件只补 AlphaGPT 特有的结构算子：`DECAY`（衰减叠加）、`MAX3/MIN3`、
    `JUMP`（极端跳变）、`GATE`（条件门控）、`ZSCORE`（截面标准化）、`LOG`（压缩对数）。

★ 三条硬约定（照抄工作区实测铁律，勿改）：
  1. **符号化 token**：算子一律用名字（`MA20`），**禁止数字索引** —— 词表一变索引即错位
     （历史 trial 实证 5/19 误判）。
  2. **三态返回**：求值器必须能区分「语法非法 / 实现异常 / 合法」，见 `vm.py`；
     禁止 `except: return None` 静默吞异常（历史 trial 6 条公式被误杀）。
  3. **不产生 NaN 污染**：除零 → NaN（保留"不可算"语义），±inf 一律清洗为 NaN；
       NaN **不填充 0**（填充会污染截面 rank；填充只在最后打分前由调用方决定）。
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(BASE))

from factors.alpha191 import ops as _a191  # noqa: E402  （复用同一套时序/截面口径）

__all__ = ["OP_REGISTRY", "op_arity", "op_impl", "to_prefix_of", "median_row_std"]

_EPS = 1e-12


def median_row_std(m) -> float:
    """逐日截面标准差的**中位数**（常量因子判据的公共实现）。

    ★为什么用"中位数"而不是"矩阵 std"：预热期整行为 NaN、停牌个股整列为 NaN，
      矩阵级 std 会被这些位置带偏；逐日截面 std 的中位数对空缺更稳健。
    ★为什么吞掉 numpy 的 `Degrees of freedom <= 0` 警告：预热期全 NaN 行是**预期**
      形态（min_periods 未满），不是异常；把它打成 RuntimeWarning 会淹没真正的错误。
    """
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        try:
            arr = m.to_numpy(dtype=float) if hasattr(m, "to_numpy") else np.asarray(m, float)
            return float(np.nanmedian(np.nanstd(arr, axis=1)))
        except Exception:                                        # noqa: BLE001
            return float("nan")


def _clean(x):
    """±inf → NaN（NaN 保留"不可算"，不填 0）"""
    return _a191._clean(x)


def _df(x, ref):
    """标量/序列 → 与 ref 同形的面板（保持逐元素运算方向一致）"""
    if isinstance(x, pd.DataFrame):
        return x
    if isinstance(x, pd.Series):
        return pd.DataFrame(np.tile(np.asarray(x, dtype=float).reshape(-1, 1), (1, ref.shape[1])),
                            index=ref.index, columns=ref.columns)
    return pd.DataFrame(float(x), index=ref.index, columns=ref.columns)


# ============================================================
# 1. 逐元素算子
# ============================================================

def op_add(a, b):
    a, b = _a191._align(a, b)
    return a + b


def op_sub(a, b):
    a, b = _a191._align(a, b)
    return a - b


def op_mul(a, b):
    a, b = _a191._align(a, b)
    return a * b


def op_div(a, b):
    """DIV：带 epsilon 保护的除法（除零 → NaN，不产生 inf）"""
    a, b = _a191._align(a, b)
    with np.errstate(divide="ignore", invalid="ignore"):
        return _clean(a / b.replace(0.0, np.nan))


def op_neg(a):
    return -a


def op_abs(a):
    return _a191.e_abs(a)


def op_sign(a):
    return _a191.e_sign(a)


def op_log(a):
    """LOG(X) = sign(X)·ln(1+|X|)

    ★为什么不用裸 ln：公式搜索会大量产生 `LOG(负值/零)` 的垃圾分支，裸 ln 会在这些分支
      产生 NaN（NaN 一多就变成"常数因子被淘汰"，把"语义错误"伪装成"没信息量"）。
      压缩对数在 |X| 很大时近似 ln|X|（量纲相近），且全域有定义、保号 —— 更适合搜索期。
    """
    x = _a191.e_abs(a)
    return _clean(np.sign(a) * np.log1p(x))


def op_tanh(a):
    return np.tanh(a)


# ============================================================
# 2. 截面算子（逐交易日、跨股票）
# ============================================================

def op_rank(a):
    """RANK(X)：截面百分位（0-1]，与 Alpha191 的 RANK 同口径"""
    return _a191.cs_rank(a)


def op_zscore(a):
    """ZSCORE(X)：截面标准化 (x-均值)/标准差（逐交易日）"""
    if not isinstance(a, pd.DataFrame):
        return a
    m = a.mean(axis=1)
    s = a.std(axis=1).replace(0.0, np.nan)
    return a.sub(m, axis=0).div(s, axis=0)


# ============================================================
# 3. 时序算子（复用 Alpha191 口径；窗口写进算子名，避免字面量 token）
# ============================================================

def _ts(name, window):
    def _f(a):
        return _a191.TS_OPS[name][0](a, window)
    _f.__name__ = f"op_{name.lower()}{window}"
    return _f


def op_decay(a):
    """DECAY(X)：衰减叠加 x + 0.8·lag1 + 0.6·lag2（AlphaGPT 原始算子语义）"""
    return _clean(a + 0.8 * a.shift(1) + 0.6 * a.shift(2))


def op_max3(a):
    """MAX3(X)：max(x, lag1, lag2)（AlphaGPT 原始算子语义；np.maximum 保索引不变）"""
    return np.maximum(np.maximum(a, a.shift(1)), a.shift(2))


def op_min3(a):
    """MIN3(X)：min(x, lag1, lag2)"""
    return np.minimum(np.minimum(a, a.shift(1)), a.shift(2))


def op_jump(a):
    """JUMP(X)：极端跳变门控 —— 当期截面 z 分（20 日时序 z）> 3σ 时保留原值，否则 0

    ★语义说明（AlphaGPT 原算子为 relu(超阈触发)，本仓落成"超阈才通过"的门控）：
      A 股极端量价跳变（一字板/放巨量）往往是**事件**而非连续信号，直接取原值会把
      事件噪声当 alpha；门控后该因子只在"确实发生跳变"的日子保留原值。

    ★★ **覆盖率不可作为 JUMP 的质量信号**（2026-10-06 P3 口径如实化；旧注释写错了）：
      旧注释称"只在跳变日有值 ⇒ 覆盖率低 ⇒ 被 60% 门拦"——**与实现不符**。
      实现是 `a.where(zz > 3.0, 0.0)`：**不满足条件写 0，不写 NaN** ⇒ 非空覆盖率**不掉**。
      实测（`_tmp/p23/p23_03_dataquality.py`，评估窗口 1,279 日 × 300 只）：
        · `JUMP(turn1)`  **非空覆盖 = 1.0000**、**零值占非空 98.1%**（跳变日才非零）；
        · 因此 `gates.min_coverage`（分年非空覆盖 ≥0.60）**拦不住它**——
          "98% 的格是 0"在覆盖率口径里完全不可见。
      真正拦住稀疏 JUMP 式的是**另两条判据**：`vm.execute` 的常量判据（逐日截面 std 中位 <1e-4，
      如 `JUMP(ret20)` 在多数日截面近乎全 0 ⇒ 判 `constant`）与候选级 `tie_ratio>3` 退化判据。
      ⇒ 引用 JUMP 类因子时，**必须看"零值占非空"与有效截面日数**，不能看覆盖率
        （归档 `vocabulary.leaf_degeneracy[leaf].zero_share` 已逐叶打印该列；
         候选级另有 `zero_var_window_share` 说明它进双序列算子后的坍塌程度）。
    """
    z = _a191.ts_std(a, 20)
    m = _a191.ts_mean(a, 20)
    zz = (a - m) / z.replace(0.0, np.nan)
    return _clean(a.where(zz > 3.0, 0.0))


def op_gate(cond, x, y):
    """GATE(cond, x, y)：cond > 0 取 x，否则取 y（AlphaGPT 三参门控）"""
    c = _df(cond, x) if not isinstance(cond, pd.DataFrame) else cond
    x = _df(x, c)
    y = _df(y, c)
    c, x = _a191._align(c, x)
    _, y = _a191._align(c, y)
    return x.where(c > 0, y)


def op_corr20(a, b):
    return _a191.ts_corr(a, b, 20)


def op_corr60(a, b):
    return _a191.ts_corr(a, b, 60)


def op_regbeta20(a, b):
    return _a191.regbeta(a, b, 20)


# ============================================================
# 4. 算子注册表（唯一事实源：arity + 实现 + 中文说明）
#    ★vocab.py 按 config/factor_factory.yaml 的 enabled 列表做**开关**，
#      未在 YAML 里启用的算子不参与生成（改词表 = 改 YAML，不改代码）。
# ============================================================

OP_REGISTRY: dict[str, dict] = {
    # --- 四则 / 逐元素（arity 2）---
    "ADD":  {"arity": 2, "fn": op_add,  "cn": "加",   "kind": "elem"},
    "SUB":  {"arity": 2, "fn": op_sub,  "cn": "减",   "kind": "elem"},
    "MUL":  {"arity": 2, "fn": op_mul,  "cn": "乘",   "kind": "elem"},
    "DIV":  {"arity": 2, "fn": op_div,  "cn": "除(保护)", "kind": "elem"},
    # --- 逐元素（arity 1）---
    "NEG":  {"arity": 1, "fn": op_neg,  "cn": "取负", "kind": "elem"},
    "ABS":  {"arity": 1, "fn": op_abs,  "cn": "绝对值", "kind": "elem"},
    "SIGN": {"arity": 1, "fn": op_sign, "cn": "符号", "kind": "elem"},
    "LOG":  {"arity": 1, "fn": op_log,  "cn": "压缩对数", "kind": "elem"},
    "TANH": {"arity": 1, "fn": op_tanh, "cn": "双曲压缩", "kind": "elem"},
    # --- 截面（arity 1）---
    "RANK":   {"arity": 1, "fn": op_rank,   "cn": "截面百分位", "kind": "cs"},
    "ZSCORE": {"arity": 1, "fn": op_zscore, "cn": "截面标准化", "kind": "cs"},
    # --- 时序：滞后 / 差分（arity 1）---
    "DELAY1":  {"arity": 1, "fn": _ts("DELAY", 1),  "cn": "滞后1日", "kind": "ts"},
    "DELAY5":  {"arity": 1, "fn": _ts("DELAY", 5),  "cn": "滞后5日", "kind": "ts"},
    "DELTA5":  {"arity": 1, "fn": _ts("DELTA", 5),  "cn": "5日差分", "kind": "ts"},
    "DELTA20": {"arity": 1, "fn": _ts("DELTA", 20), "cn": "20日差分", "kind": "ts"},
    # --- 时序：均值 / 波动（arity 1）---
    "MA5":   {"arity": 1, "fn": _ts("MEAN", 5),  "cn": "5日均值", "kind": "ts"},
    "MA20":  {"arity": 1, "fn": _ts("MEAN", 20), "cn": "20日均值", "kind": "ts"},
    "MA60":  {"arity": 1, "fn": _ts("MEAN", 60), "cn": "60日均值", "kind": "ts"},
    "STD20": {"arity": 1, "fn": _ts("STD", 20),  "cn": "20日波动", "kind": "ts"},
    "STD60": {"arity": 1, "fn": _ts("STD", 60),  "cn": "60日波动", "kind": "ts"},
    # --- 时序：排序 / 极值（arity 1）---
    "TSRANK20": {"arity": 1, "fn": _ts("TSRANK", 20), "cn": "20日时序分位", "kind": "ts"},
    "TSRANK60": {"arity": 1, "fn": _ts("TSRANK", 60), "cn": "60日时序分位", "kind": "ts"},
    "DECAY":    {"arity": 1, "fn": op_decay, "cn": "衰减叠加", "kind": "ts"},
    "MAX3":     {"arity": 1, "fn": op_max3,  "cn": "3日最大", "kind": "ts"},
    "MIN3":     {"arity": 1, "fn": op_min3,  "cn": "3日最小", "kind": "ts"},
    "JUMP":     {"arity": 1, "fn": op_jump,  "cn": "极端跳变门控", "kind": "ts",
                 # ★P3（2026-10-06）：算子级口径警示（报告/归档会逐条打印）——
                 #   `coverage_signal=False` = **覆盖率不是该算子输出的质量信号**。
                 "coverage_signal": False,
                 "quality_note": ("JUMP 用 `where(cond, 0.0)` 写 0 **不写 NaN** ⇒ 非空覆盖率不掉"
                                  "（实测 `JUMP(turn1)` 覆盖 1.0、零值占非空 98.1%）。"
                                  "判它稀疏与否要看「零值占非空 / 有效截面日数 / tie_ratio」，"
                                  "不能看覆盖率门。")},
    # --- 双序列时序（arity 2）---
    # ★P2（2026-10-06）：`window` = 该算子的滚动窗口（**唯一事实源**）。
    #   用途：`vm.execute(diag=True)` 按 `kind=="ts2"` + `window` 自动挂"零方差窗口占比"诊断，
    #   因此**新增双序列算子只需在本注册表加一行**（含 window），诊断自动生效、无需改 vm。
    "CORR20":    {"arity": 2, "fn": op_corr20,    "cn": "20日相关", "kind": "ts2", "window": 20},
    "CORR60":    {"arity": 2, "fn": op_corr60,    "cn": "60日相关", "kind": "ts2", "window": 60},
    "REGBETA20": {"arity": 2, "fn": op_regbeta20, "cn": "20日回归斜率", "kind": "ts2", "window": 20},
    # --- 门控（arity 3）---
    "GATE": {"arity": 3, "fn": op_gate, "cn": "条件门控", "kind": "gate"},
}


def op_arity(token: str) -> int | None:
    rec = OP_REGISTRY.get(token)
    return int(rec["arity"]) if rec else None


def op_impl(token: str):
    rec = OP_REGISTRY.get(token)
    return rec["fn"] if rec else None


def to_prefix_of(tokens: list[str]) -> str:
    """RPN token 序列 → 可读前缀式（仅展示用；生成/求值一律用 RPN，禁止混用）"""
    from factors.factory.vm import to_prefix
    return to_prefix(tokens)
