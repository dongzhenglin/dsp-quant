# -*- coding: utf-8 -*-
r"""models/trainer.py — 防泄漏 Walk-Forward 训练器（sklearn）

═══ 为什么（2026-11-28，Qbot 评审 P0-3）═══
Qbot 的 LSTM 示例 `train_test_split` 随机切分 + 单次拟合；本仓有因子 walk-forward，
但模型训练没有通用"按日期切分 + purge/embargo + 逐折指标"的壳。
本模块：`walk_forward_train(df, feature_cols, label="y", model_factory=..., ...)`
  · 用 `data.ml_dataset.date_splits` 按**日期**切分（训练/测试留 purge+embargo）；
  · 每折 fit→predict→`evaluate`（Spearman IC / RMSE / 方向命中率）；
  · 最后全量 fit 一个模型，返回折指标、均值与模型本身；
  · `save_model/load_model`（joblib），与 `models/registry.py` 配合登记指标。
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def evaluate(y_true, y_pred) -> dict:
    y = np.asarray(y_true, float)
    p = np.asarray(y_pred, float)
    m = np.isfinite(y) & np.isfinite(p)
    y, p = y[m], p[m]
    if len(y) < 3:
        return {"n": int(len(y)), "ic": 0.0, "rmse": 0.0, "hit_rate": 0.0}
    try:
        from scipy.stats import spearmanr
        ic = float(spearmanr(y, p).statistic)
    except Exception:                                            # noqa: BLE001
        ic = float(np.corrcoef(np.argsort(np.argsort(y)), np.argsort(np.argsort(p)))[0, 1])
    if not np.isfinite(ic):
        ic = 0.0
    rmse = float(np.sqrt(np.mean((y - p) ** 2)))
    hit = float(np.mean(np.sign(y) == np.sign(p)))
    return {"n": int(len(y)), "ic": round(ic, 6), "rmse": round(rmse, 8), "hit_rate": round(hit, 6)}


def _default_model():
    from sklearn.linear_model import Ridge
    return Ridge(alpha=1.0)


def walk_forward_train(df: pd.DataFrame, feature_cols, label: str = "y",
                       model_factory=None, n_splits: int = 5,
                       purge_days: int = 3, embargo_days: int = 3) -> dict:
    from data.ml_dataset import date_splits

    cols = [str(c) for c in feature_cols]
    if not cols:
        raise ValueError("feature_cols 为空")
    d = df.dropna(subset=cols + [label]).copy()
    if len(d) < 30:
        raise ValueError("样本太少：%d" % len(d))
    dates = sorted(d["date"].unique().tolist())
    folds = []
    for tr_dates, te_dates in date_splits(dates, n_splits, purge_days, embargo_days):
        tr = d[d["date"].isin(tr_dates)]
        te = d[d["date"].isin(te_dates)]
        if len(tr) < 10 or len(te) < 3:
            continue
        model = (model_factory or _default_model)()
        model.fit(tr[cols].to_numpy(float), tr[label].to_numpy(float))
        ev = evaluate(te[label].to_numpy(float), model.predict(te[cols].to_numpy(float)))
        ev["train_dates"] = len(tr_dates)
        ev["test_dates"] = len(te_dates)
        folds.append(ev)
    if not folds:
        raise ValueError("没有有效折（样本/日期不足）")
    means = {k: round(float(np.mean([f[k] for f in folds])), 6)
             for k in ("ic", "rmse", "hit_rate")}
    final = (model_factory or _default_model)()
    final.fit(d[cols].to_numpy(float), d[label].to_numpy(float))
    return {"folds": folds, "mean": means, "n_folds": len(folds), "n_rows": int(len(d)),
            "features": cols, "model": final}


def save_model(model, path) -> str:
    import joblib
    from pathlib import Path
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(model, str(p))
    return str(p)


def load_model(path):
    import joblib
    return joblib.load(str(path))
