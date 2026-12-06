# -*- coding: utf-8 -*-
r"""models/qlib_alpha.py — Alpha158 子集因子（不引 Qlib 依赖）

═══ 为什么（2026-11-28，Qbot P2 收口）═══
Qbot 直接拷 Qlib 的 `dump_bin`/Alpha158；本仓不引 Qlib，但需要一套**标准可对照**的
K 线形态/动量因子。这里只实现 Alpha158 中**无歧义**的子集（约 20 个），全部只用 ≤t 数据：
  KMID/KLEN/KUP/KLOW/KSFT（K 线形态）、ROC5/10/20/60（动量）、
  STD5/10/20（波动）、MAX5/10/20、MIN5/10/20（区间）、RSV14（随机指标）。
所有因子在 t 行只依赖 [..t]；调用方负责把因子与 t+h 标签对齐（见 data/ml_dataset）。
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def alpha158_subset(bars: pd.DataFrame) -> pd.DataFrame:
    b = bars.sort_index()
    o, h, l, c = (b[x].astype(float) for x in ("open", "high", "low", "close"))
    out = pd.DataFrame(index=b.index)
    out["KMID"] = (c - o) / o.replace(0, np.nan)
    out["KLEN"] = (h - l) / o.replace(0, np.nan)
    out["KUP"] = (h - pd.concat([o, c], axis=1).max(axis=1)) / o.replace(0, np.nan)
    out["KLOW"] = (pd.concat([o, c], axis=1).min(axis=1) - l) / o.replace(0, np.nan)
    out["KSFT"] = (2 * c - h - l) / o.replace(0, np.nan)
    for n in (5, 10, 20, 60):
        out["ROC%d" % n] = c / c.shift(n) - 1.0
    for n in (5, 10, 20):
        r = c.pct_change()
        out["STD%d" % n] = r.rolling(n, min_periods=n).std()
        out["MAX%d" % n] = c.rolling(n, min_periods=n).max() / c - 1.0
        out["MIN%d" % n] = c.rolling(n, min_periods=n).min() / c - 1.0
    lo14 = l.rolling(14, min_periods=14).min()
    hi14 = h.rolling(14, min_periods=14).max()
    out["RSV14"] = (c - lo14) / (hi14 - lo14).replace(0, np.nan)
    # 量能：VMA10（成交量 / 10 日均量 - 1）
    if "volume" in b:
        v = b["volume"].astype(float)
        out["VMA10"] = v / v.rolling(10, min_periods=10).mean() - 1.0
    return out.dropna(how="all")
