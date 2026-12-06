# -*- coding: utf-8 -*-
r"""data/ml_dataset.py — PIT/防泄漏机器学习数据集构建

═══ 为什么（2026-11-28，Qbot 评审 P0-1）═══
Qbot 的 LSTM 示例用 `train_test_split` 随机切分 + 未来收益标签——时序泄漏的典型反例；
它的 `dump_pit.py` 也还是"TODO 更好的 PIT 数据库"。
本仓已有 PIT 因子/交易日历，缺一个**统一的数据集构建器**把"特征（只含 ≤t）/ 标签（t→t+h）/ 切分"钉死：
  · `forward_returns(close, horizon)`：y_t = close[t+h]/close[t] - 1（**只作标签**）；
  · `build_dataset(features, close, horizon)`：长表 (date, code, y, f_*)；
  · `date_splits(dates, ...)`：按日期切分，训练/测试之间留 purge/embargo（防标签跨窗）。
边界：特征由调用方提供（本模块**不会**把特征 shift 到未来；只校验形状/对齐）。
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def forward_returns(close: pd.DataFrame, horizon: int = 5) -> pd.DataFrame:
    """y_t = close[t+h]/close[t] - 1；最后 h 行为 NaN（不造未来标签）。"""
    c = pd.DataFrame(close).astype(float)
    h = int(horizon)
    if h <= 0:
        raise ValueError("horizon 必须 > 0")
    return c.shift(-h) / c - 1.0


def build_dataset(features: dict, close: pd.DataFrame, horizon: int = 5,
                  min_history: int = 0, dropna: bool = True) -> dict:
    """features: {name: DataFrame(T×N)}；close: DataFrame(T×N)。

    返回 {"df": 长表, "feature_names": [...], "horizon": h, "dates": [...], "codes": [...], "meta": {...}}
    """
    c = pd.DataFrame(close).astype(float).sort_index()
    y = forward_returns(c, horizon)
    if not isinstance(features, dict) or not features:
        raise ValueError("features 必须是 {name: DataFrame}")
    feats = []
    names = []
    for name, f in features.items():
        f = pd.DataFrame(f).astype(float).reindex(index=c.index, columns=c.columns)
        if f.isna().all().all():
            raise ValueError("特征 %s 全空" % name)
        feats.append(f)
        names.append(str(name))
    if min_history:
        # 前 min_history 行只用于预热，不出现在数据集
        keep = c.index[int(min_history):]
        y = y.loc[keep]
        feats = [f.loc[keep] for f in feats]
    # 逐特征 stack 成 (date, code) 索引，再横向拼回
    frames = []
    for name, f in zip(names, feats):
        frames.append(f.stack().rename(name))
    X = pd.concat(frames, axis=1)
    X.index.names = ["date", "code"]
    long = X.reset_index()
    ylong = y.stack().rename("y").reset_index()
    ylong.columns = ["date", "code", "y"]
    df = long.merge(ylong, on=["date", "code"], how="left")
    if dropna:
        df = df.dropna(subset=["y"] + names).reset_index(drop=True)
    df["date"] = pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d")
    df = df.sort_values(["date", "code"]).reset_index(drop=True)
    meta = {"horizon": int(horizon), "min_history": int(min_history),
            "n_rows": int(len(df)), "n_dates": int(df["date"].nunique()) if len(df) else 0,
            "n_codes": int(df["code"].nunique()) if len(df) else 0,
            "features": names,
            "label": "y = close[t+h]/close[t]-1"}
    return {"df": df, "feature_names": names, "horizon": int(horizon),
            "dates": sorted(df["date"].unique().tolist()) if len(df) else [],
            "codes": sorted(df["code"].unique().tolist()) if len(df) else [],
            "meta": meta}


def date_splits(dates, n_splits: int = 5, purge_days: int = 5, embargo_days: int = 5):
    """按**日期**切分（不是样本），返回 [(train_dates, test_dates)]；两侧留 purge/embargo。"""
    ds = sorted(pd.to_datetime(pd.Series(dates)).dt.strftime("%Y-%m-%d").unique().tolist())
    n = len(ds)
    k = int(n_splits)
    if n < k * 2:
        raise ValueError("日期太少：%d < 2*n_splits" % n)
    size = n // k
    out = []
    for i in range(k):
        te0 = i * size
        te1 = n if i == k - 1 else (i + 1) * size
        test = ds[te0:te1]
        lo = max(0, te0 - int(purge_days))
        hi = min(n, te1 + int(embargo_days))
        train = ds[:lo] + ds[hi:]
        if train:
            out.append((train, test))
    return out
