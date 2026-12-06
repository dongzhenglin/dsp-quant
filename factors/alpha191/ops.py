# -*- coding: utf-8 -*-
"""factors/alpha191/ops.py — Alpha191 算子库（时序 + 截面，向量化面板运算）

定位：把国泰君安 Alpha191 研报公式语言（GTJA 短周期价量因子语法）的算子，
      实现为 pandas 面板运算（index=交易日, columns=股票代码）。
      本文件只做"算子语义"，不做公式解析（解析见 parser.py，求值见 engine.py）。

★ 语义基准（三条，缺一不可）：
  1. 研报原始公式文字（国泰君安 2017-06《基于短周期价量特征的多因子选股体系》）
  2. 公开复现口径（DolphinDB `gtja191Alpha` 模块 / JoinQuant `jqlib.alpha191`），用于消歧
  3. 本文件显式记录每一处消歧（见 §消歧记录），不猜测、不静默改动

★ 消歧记录（研报未写明、复现实现有分歧处，本库的取值与理由）：
  | 算子 | 本库语义 | 理由 |
  |---|---|---|
  | STD(X,N) | 样本标准差（ddof=1） | pandas/DolphinDB mstd 默认口径；A股因子横截面方差无偏 |
  | TSRANK(X,N) | 窗口内当前值的百分位 = rank_pct ∈ (0,1] | DolphinDB mrank(percent=true)；与截面 RANK 同量纲 |
  | RANK(X) | 截面百分位（同一交易日跨股票） | 研报 RANK 为截面算子（TSRANK 才是时序） |
  | DECAYLINEAR(X,N)/WMA(X,N) | 线性衰减加权：最近值权重 N，最远值权重 1 | 研报"线性衰减加权平均" |
  | SMA(X,N,M) | 中国式 SMA = EWM(alpha=M/N) | 研报通式 Y=(M·X+(N-M)·Y')/N |
  | HIGHDAY/LOWDAY(X,N) | 窗口内极值位置的 1-based 左起序号 ∈ [1,N] | 由 alpha103=(N-(N-1-HIGHDAY))/N·100 反推，等价于"距极值天数" |
  | SUMAC(X,N) | 加权和 Σ i·X_{t-N+i}（最近值权重 N） | 与 DECAYLINEAR 同权、不归一 |
  | MIN/MAX(X, k) | k 为 ≥2 的整数常量 → 时序窗口；k 为 0/1 → 逐元素 | 研报混用两种写法（如 MAX(X,3) 取窗口、MAX(X,0) 取逐元素） |
  | CORR/COVARIANCE(X,Y,N) | 滚动窗口内样本相关/协方差 | 研报 CORR 为时序算子 |
  | REGBETA(X,Y,N) | 滚动 OLS 斜率 β（X 对 Y） | 研报 REGBETA 为回归系数 |
  | REGRESI(X,Y,N) | 滚动 OLS 残差（X 对 Y 回归后取 X 的残差） | 研报 REGRESI 为回归残差 |
  | CORR/COVARIANCE/REGBETA/REGRESI 最小样本 | 窗口 N 为回看跨度，有效配对 ≥ min(N, max(3, ⌈N×0.2⌉)) | FILTER 抽稀后若要求满窗口则恒为 NaN（a149 实测覆盖率 0）；无缺失序列仅影响预热期 |
  | ★CORR/REGBETA **零方差窗口** | **显式 NaN**（`std==0`/`vy==0` ⇒ 相关系数、回归斜率**数学上无定义**） | 原实现靠浮点除零副产物；显式化后"事件型零重序列 × 双序列算子"的覆盖率坍塌可归因（`dual_window_diagnostics`）。实测 `CORR20(halt_cnt20, hl_range)` 分年最低覆盖 **0.0072**、零方差窗口占 **97.50%**（零重叶单体覆盖 0.9967） |
  | MAX(X)/MIN(X)（单参） | 截面最大/最小（同 DolphinDB rowMax/rowMin），广播回面板 | a165/a183 写作 MAX(SUMAC(...)) 未给窗口 |
  | DELAY(X)（单参） | 等价 DELAY(X,1) | GTJA 简写（a190 等） |
  | SELF（自引用） | **不支持** → 目录层列为缺口 | a143 为递归因子，需专用递归求值 |

★ 边界口径（与工作区 AGENTS.md 一致）：
  - 窗口未满 → NaN（min_periods=window，不提前出值，避免前视）
  - 除零/溢出 → NaN（不填充 0，NaN 语义保留"不可算"）
  - 所有算子都要求 index/columns 严格对齐（面板同源）
"""
import numpy as np
import pandas as pd


# ============================================================
# 0. 面板工具
# ============================================================

def _align(x, y):
    """两面板对齐（index/columns 取并集后重排，保证逐元素运算方向一致）"""
    if isinstance(x, pd.DataFrame) and isinstance(y, pd.DataFrame):
        cols = x.columns.union(y.columns)
        idx = x.index.union(y.index)
        return x.reindex(index=idx, columns=cols), y.reindex(index=idx, columns=cols)
    return x, y


def _clean(df):
    """把 ±inf 归为 NaN（除零/溢出不参与后续排序与统计）"""
    if isinstance(df, pd.DataFrame):
        return df.replace([np.inf, -np.inf], np.nan)
    return df


# ============================================================
# 1. 时序算子（逐股票、沿时间轴）
# ============================================================

def ts_delay(x, n):
    """DELAY(X,N)：N 日前值"""
    return x.shift(int(n))


def ts_delta(x, n):
    """DELTA(X,N)：X - DELAY(X,N)"""
    return x - x.shift(int(n))


def ts_sum(x, n):
    """SUM(X,N)：N 日滚动和"""
    return x.rolling(int(n), min_periods=int(n)).sum()


def ts_mean(x, n):
    """MEAN(X,N) / MA(X,N)：N 日滚动均值"""
    return x.rolling(int(n), min_periods=int(n)).mean()


def ts_std(x, n):
    """STD(X,N)：N 日滚动样本标准差（ddof=1）"""
    return x.rolling(int(n), min_periods=int(n)).std()


def ts_min(x, n):
    """TSMIN(X,N)：N 日滚动最小"""
    return x.rolling(int(n), min_periods=int(n)).min()


def ts_max(x, n):
    """TSMAX(X,N)：N 日滚动最大"""
    return x.rolling(int(n), min_periods=int(n)).max()


def ts_prod(x, n):
    """PROD(X,N)：N 日滚动连乘"""
    n = int(n)
    if n <= 0:
        return x
    return np.exp(np.log(x.where(x > 0)).rolling(n, min_periods=n).sum())


def ts_rank(x, n, pct=True):
    """TSRANK(X,N)：窗口内当前值的百分位排名 ∈ (0,1]

    rolling(n).rank(pct=True) 在 t 处给出 x_t 在 [t-N+1, t] 内的百分位 → 正是所需。
    """
    n = int(n)
    return x.rolling(n, min_periods=n).rank(method="average", pct=pct)


def ts_count(cond, n):
    """COUNT(cond,N)：N 日内条件为真的天数（布尔面板 → 0/1 累加）"""
    n = int(n)
    return cond.astype(float).rolling(n, min_periods=n).sum()


def ts_sumif(x, n, cond):
    """SUMIF(X,N,cond)：N 日内 cond 为真的 X 之和（不满足处按缺失，不按 0）"""
    n = int(n)
    return x.where(cond).rolling(n, min_periods=1).sum()


def _min_ok(n, frac=0.2, floor=3):
    """双序列算子（CORR/COVARIANCE/REGBETA/REGRESI）的最小有效样本数

    ★消歧：这类算子会被 FILTER 抽稀（a149：只在指数下跌日回归），若要求满窗口
      （min_periods=N）则 252 日窗口内几乎不可能累积到 N 个有效点 → 因子恒为 NaN
      （实测覆盖率 0）。故按"有效样本计数"口径：

          min_periods = min(N, max(3, ⌈N × 0.2⌉))

      —— 窗口仍是 N 日的**回看跨度**（不改变窗口语义），只是不要求 N 个点全部有效。
      例：N=6→3、N=13→3、N=60→12、N=252→51。对无缺失序列，该口径只在预热期
      多出少量早期取值，尾部口径不变。
    """
    return int(min(int(n), max(int(floor), int(np.ceil(int(n) * frac)))))


def _zero_var_mask(x, y, n, mp):
    """窗口内"一方无方差"的掩码（★P2 2026-10-06）

    配对口径与 `Rolling.corr` 一致：先取 `x & y` **同时非空**，再在同一掩码下算窗口标准差；
    标准差恰为 0 ⇒ 相关系数/回归斜率**数学上无定义** ⇒ 该格必须是 NaN。
    ★`std` 用 `min_periods=1`（只看"有配对就有没有方差"），"配对是否够"另由调用方判。
    """
    ok = x.notna() & y.notna()
    sx = x.where(ok).rolling(int(n), min_periods=1).std()
    sy = y.where(ok).rolling(int(n), min_periods=1).std()
    return (sx == 0.0) | (sy == 0.0)


def ts_corr(x, y, n):
    """CORR(X,Y,N)：N 日滚动相关系数（有效配对 ≥ min(N, max(3,⌈N×0.2⌉))）

    ★**零方差窗口 = NaN**（显式语义，2026-10-06 P2）：窗口内有效配对够、但 **x 或 y 在窗口内
      无方差** ⇒ 相关系数无定义 ⇒ NaN。本库禁止用 0 冒充"不可算"，所以这里**显式**把
      `std == 0` 的格置 NaN，而不是依赖 `Rolling.corr` 的浮点副产物。

    为什么必须显式（实测，`_tmp/p23/p23_01_repro.py`）：这不是"数据缺失"而是**零重序列**
      （事件型/0-1 型字段有 95%+ 的格是 0）与连续序列做滚动相关的**结构性坍塌** ——
      `CORR20(halt_cnt20, hl_range)` 分年最低覆盖 **0.0072**（而 `halt_cnt20` 单体覆盖 0.9967），
      零方差窗口占全部格 **97.50%**；同口径下非零重叶的 `CORR20(hl_range, turn1)` 覆盖 1.0、
      零方差窗口占比 **0.0000**。⇒ "字段覆盖合格 ≠ 候选覆盖合格"。
    披露口径：`dual_window_diagnostics()` 给出零方差窗口/配对不足两个占比，
      `factors.factory.vm.execute(diag=True)` 汇总进候选记录的 `zero_var_window_share`。
    """
    x, y = _align(x, y)
    n = int(n)
    mp = _min_ok(n)
    c = x.rolling(n, min_periods=mp).corr(y)
    try:
        c = c.where(~_zero_var_mask(x, y, n, mp))
    except Exception:                                            # noqa: BLE001 —— 诊断失败不改主语义
        pass
    return _clean(c)


def dual_window_diagnostics(x, y, n, min_periods=None, index=None) -> dict:
    """★P2（2026-10-06）双序列算子的**窗口诊断** —— 让"为什么 CORR/REGBETA 覆盖低"可披露。

    返回：
      · `n_cells`              统计格数（`index` 给定时只数这些**行**；列取 x/y 的交集）
      · `min_periods`          该窗口的"有效配对数"下限（= `_min_ok(n)`）
      · `n_pair_low` / `pair_low_share`        有效配对不足 ⇒ NaN（**数据稀疏**，与算子无关）
      · `n_zero_var` / `zero_var_window_share` 配对够但**一方无方差** ⇒ NaN（★结构性坍塌）
      · `n_defined`            真正算得出的格数

    ★**只诊断、不改求值语义**：`ts_corr`/`regbeta` 的返回值与本函数无关。
    ★`index` 用于把统计口径对齐到**评估窗口**：窗口起点处滚动窗已有热身期历史，
      因此必须在**全面板**上算掩码、只在窗口行上计数（先切片会丢掉热身期 ⇒ 统计失真）。
    """
    x, y = _align(x, y)
    n = int(n)
    mp = int(min_periods) if min_periods else _min_ok(n)
    ok = x.notna() & y.notna()
    n_pair = ok.astype(float).rolling(n, min_periods=1).sum()
    zv = (n_pair >= mp) & _zero_var_mask(x, y, n, mp)
    low = n_pair < mp
    if index is not None:
        keep = pd.Index(x.index).isin(pd.Index(index))
        if isinstance(zv, pd.DataFrame):
            zv, low = zv.loc[keep], low.loc[keep]
        else:
            zv, low = zv[keep], low[keep]
    a_zv, a_low = zv.to_numpy(), low.to_numpy()
    n_cells = int(a_zv.size)
    n_zv, n_low = int(a_zv.sum()), int(a_low.sum())
    return {"n_cells": n_cells, "min_periods": mp, "n_pair_low": n_low, "n_zero_var": n_zv,
            "n_defined": n_cells - n_zv - n_low,
            "zero_var_window_share": round(n_zv / n_cells, 5) if n_cells else None,
            "pair_low_share": round(n_low / n_cells, 5) if n_cells else None,
            "note": ("配对不足 = 数据稀疏；零方差窗口 = 一方在窗口内恒定（零重/0-1 序列）"
                     "⇒ 相关/斜率无定义（NaN）")}


def ts_cov(x, y, n):
    """COVARIANCE(X,Y,N)：N 日滚动样本协方差（有效配对 ≥⌈N/2⌉）"""
    x, y = _align(x, y)
    n = int(n)
    return _clean(x.rolling(n, min_periods=_min_ok(n)).cov(y))


def decay_linear(x, n):
    """DECAYLINEAR(X,N)：线性衰减加权均值（最近权重 N … 最远权重 1，归一）"""
    n = int(n)
    if n <= 1:
        return x.astype(float)
    num, den = 0.0, 0.0
    for i in range(n):                # i=0 → 最远（权重 1）；i=n-1 → 最近（权重 n）
        w = float(i + 1)
        num = num + w * x.shift(n - 1 - i)
        den += w
    return _clean(num / den)


def sumac(x, n):
    """SUMAC(X,N)：加权和 Σ i·X_{t-N+i}（最近值权重 N；与 DECAYLINEAR 同权、不归一）"""
    n = int(n)
    if n <= 1:
        return x.astype(float)
    out = 0.0
    for i in range(n):
        out = out + float(i + 1) * x.shift(n - 1 - i)
    return _clean(out)


def sma_cn(x, n, m):
    """SMA(X,N,M)：中国式移动平均 = EWM(alpha=M/N)，递归 Y=(M·X+(N-M)·Y')/N"""
    return x.ewm(alpha=float(m) / float(n), adjust=False, min_periods=1).mean()


def highday(x, n):
    """HIGHDAY(X,N)：窗口内最大值位置（左起 1-based，∈[1,N]）"""
    n = int(n)
    return x.rolling(n, min_periods=n).apply(lambda v: float(np.argmax(v) + 1), raw=True)


def lowday(x, n):
    """LOWDAY(X,N)：窗口内最小值位置（左起 1-based，∈[1,N]）"""
    n = int(n)
    return x.rolling(n, min_periods=n).apply(lambda v: float(np.argmin(v) + 1), raw=True)


def regbeta(x, y, n):
    """REGBETA(X,Y,N)：滚动 OLS 斜率 β（X 对 Y 回归，有效配对 ≥⌈N/2⌉）

    ★**零方差窗口 = NaN**（显式语义，2026-10-06 P2）：y 在窗口内无方差 ⇒ 斜率无定义。
      原实现 `cov / vy` 在 `vy == 0` 时走浮点除零（NaN 或 ±inf + RuntimeWarning）——
      结果同样是"不可算"，但**语义藏在浮点副产物里**。这里显式 `vy.where(vy != 0)`，
      使"零方差 ⇒ NaN"成为代码里的可见语义（数值结果与原实现一致，见
      `_tmp/p23/p23_02_noop_check.py` 的逐格对拍）。
    """
    x, y = _align(x, y)
    n = int(n)
    mp = _min_ok(n)
    mx = x.rolling(n, min_periods=mp).mean()
    my = y.rolling(n, min_periods=mp).mean()
    cov = (x * y).rolling(n, min_periods=mp).mean() - mx * my     # 总体口径，比值处样本数抵消
    vy = (y * y).rolling(n, min_periods=mp).mean() - my * my
    vy = vy.where(vy != 0.0)                                      # ★零方差 ⇒ 显式 NaN
    return _clean(cov / vy)


def regresi(x, y, n):
    """REGRESI(X,Y,N)：滚动 OLS 残差（X 对 Y 回归，返回当期 X 的残差）"""
    x, y = _align(x, y)
    n = int(n)
    mp = _min_ok(n)
    beta = regbeta(x, y, n)
    mx = x.rolling(n, min_periods=mp).mean()
    my = y.rolling(n, min_periods=mp).mean()
    alpha = mx - beta * my
    return _clean(x - alpha - beta * y)


def regbeta_seq(x, n):
    """REGBETA(X, SEQUENCE(N))：X 对时间序号 1..N 的滚动回归斜率（即线性趋势斜率）"""
    n = int(n)
    t = np.arange(1, n + 1, dtype=float)
    mt = t.mean()
    vt = ((t - mt) ** 2).mean()
    mx = x.rolling(n, min_periods=n).mean()
    # Σ t·x 用 shift 展开（t 与窗口位置一一对应）
    sxt = 0.0
    for i in range(n):
        sxt = sxt + t[i] * x.shift(n - 1 - i)
    return _clean((sxt / n - mx * mt) / vt)


def ts_sequence(x, n):
    """SEQUENCE(N)：时间序号 1..N（仅作为 REGBETA 的回归自变量使用）"""
    n = int(n)
    t = pd.Series(np.arange(1, n + 1, dtype=float))
    return t


# ============================================================
# 2. 截面算子（逐交易日、跨股票）
# ============================================================

def cs_rank(x, pct=True):
    """RANK(X)：截面百分位（同一交易日跨股票升序排名）"""
    if isinstance(x, pd.DataFrame):
        return x.rank(axis=1, method="average", pct=pct)
    return pd.Series(x).rank(method="average", pct=pct)


def cs_max(x):
    """MAX(X)（单参）/ DolphinDB rowMax：逐交易日跨股票取最大，再广播回面板

    ★消歧：研报 a165/a183 写作 MAX(SUMAC(...))/MIN(SUMAC(...)) 未给窗口，
      参照 DolphinDB 可执行实现（rowMax/rowMin）取**截面**最大/最小（非时序累计），
      广播回面板形状以便继续参与运算。
    """
    if not isinstance(x, pd.DataFrame):
        return x
    m = x.max(axis=1)
    return pd.DataFrame(np.repeat(m.values.reshape(-1, 1), x.shape[1], axis=1),
                        index=x.index, columns=x.columns)


def cs_min(x):
    """MIN(X)（单参）/ DolphinDB rowMin：逐交易日跨股票取最小（语义同 cs_max）"""
    if not isinstance(x, pd.DataFrame):
        return x
    m = x.min(axis=1)
    return pd.DataFrame(np.repeat(m.values.reshape(-1, 1), x.shape[1], axis=1),
                        index=x.index, columns=x.columns)


# ============================================================
# 3. 逐元素算子
# ============================================================

def e_min(x, y):
    """MIN(X,Y)：逐元素取小（Y 为序列时）"""
    x, y = _align(x, y)
    return np.minimum(x, y)


def e_max(x, y):
    """MAX(X,Y)：逐元素取大（Y 为序列时）"""
    x, y = _align(x, y)
    return np.maximum(x, y)


def e_log(x):
    """LOG(X)：自然对数（非正值 → NaN）"""
    return np.log(x.where(x > 0)) if isinstance(x, pd.DataFrame) else np.log(x)


def e_abs(x):
    """ABS(X)：绝对值"""
    return x.abs() if isinstance(x, (pd.DataFrame, pd.Series)) else np.abs(x)


def e_sign(x):
    """SIGN(X)：符号"""
    return np.sign(x)


def filter_cond(x, cond):
    """FILTER(X,cond)：cond 为真处保留 X，否则置缺失（回归类算子按有效样本计算）"""
    return x.where(cond)


# ============================================================
# 4. 算子注册表（engine 按名调用；★新增算子只改这里 + 消歧表）
# ============================================================

# 恒取窗口参数的时序算子：{算子名: (实现, 窗口参数在第几个位置, 参数个数)}
TS_OPS = {
    "DELAY":        (ts_delay, 1, 2),
    "DELTA":        (ts_delta, 1, 2),
    "SUM":          (ts_sum, 1, 2),
    "MEAN":         (ts_mean, 1, 2),
    "MA":           (ts_mean, 1, 2),
    "STD":          (ts_std, 1, 2),
    "TSMIN":        (ts_min, 1, 2),
    "TSMAX":        (ts_max, 1, 2),
    "TSRANK":       (ts_rank, 1, 2),
    "PROD":         (ts_prod, 1, 2),
    "COUNT":        (ts_count, 1, 2),
    "SUMIF":        (ts_sumif, 2, 3),      # SUMIF(X, N, cond)
    "CORR":         (ts_corr, 2, 3),
    "COVARIANCE":   (ts_cov, 2, 3),
    "DECAYLINEAR":  (decay_linear, 1, 2),
    "WMA":          (decay_linear, 1, 2),
    "SUMAC":        (sumac, 1, 2),
    "HIGHDAY":      (highday, 1, 2),
    "LOWDAY":       (lowday, 1, 2),
    "REGBETA":      (regbeta, 2, 3),
    "REGRESI":      (regresi, 2, 3),
    "SMA":          (sma_cn, None, 3),     # SMA(X,N,M) 三参，单独处理
    "MAX":          (ts_max, 1, 2),        # ★字面量 ≥2 才走时序，见 engine 判别
    "MIN":          (ts_min, 1, 2),
}

# 逐元素算子（两参）
ELEM_OPS = {
    "MIN": e_min,
    "MAX": e_max,
}

# 逐元素算子（两参，非 MIN/MAX 类别）
BIN_ELEM_OPS = {
    "FILTER": filter_cond,      # FILTER(X, cond)：cond 为真处保留 X，否则置缺失
}

# 单参逐元素算子
UNARY_OPS = {
    "LOG": e_log,
    "ABS": e_abs,
    "SIGN": e_sign,
}

# 单参截面算子（无窗口时使用；语义见 cs_max/cs_min 说明）
CS_UNARY_OPS = {
    "MAX": cs_max,
    "MIN": cs_min,
}

# 截面算子
CS_OPS = {
    "RANK": cs_rank,
}
