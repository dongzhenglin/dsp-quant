# -*- coding: utf-8 -*-
r"""models/serve.py — 每日批量推理（模型 → 每日预测落盘）

═══ 为什么（2026-11-28，Qbot 评审 P1-2）═══
训练完的模型要能「按交易日批量打分」并留下可审计产物，否则 Deck/回测/策略各自重复算。
本模块：
  · `predict_frame(model, df, feature_cols)`：df 需含 date/code/特征 → date/code/score；
  · `batch_predict(...)`：逐日写 `output/model_pred/<name>/<YYYY-MM-DD>.parquet` + `_meta.json`
    （模型名/版本/特征/行数/日期/生成时间）；
  · `load_prediction(date, dir)`：读回某日预测。
边界：不训练、不选策略；模型对象由 `models/trainer.py`/joblib 提供。
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pandas as pd

BASE = Path(__file__).resolve().parent.parent
DEFAULT_DIR = BASE / "output" / "model_pred"


def predict_frame(model, df: pd.DataFrame, feature_cols, date_col: str = "date",
                  code_col: str = "code") -> pd.DataFrame:
    cols = [str(c) for c in feature_cols]
    if not cols:
        raise ValueError("feature_cols 为空")
    d = df.dropna(subset=cols).copy()
    if d.empty:
        return pd.DataFrame(columns=[date_col, code_col, "score"])
    d["score"] = model.predict(d[cols].to_numpy(float))
    return d[[date_col, code_col, "score"]].sort_values([date_col, "score"],
                                                        ascending=[True, False]).reset_index(drop=True)


def batch_predict(model, df: pd.DataFrame, feature_cols, out_dir=None, name: str = "model",
                  version: int | str = "", date_col: str = "date", code_col: str = "code") -> dict:
    pred = predict_frame(model, df, feature_cols, date_col, code_col)
    out = Path(out_dir) if out_dir else DEFAULT_DIR
    sub = out / str(name)
    sub.mkdir(parents=True, exist_ok=True)
    files = []
    for d, g in pred.groupby(date_col):
        ds = str(d)[:10]
        p = sub / ("%s.parquet" % ds)
        g.to_parquet(p, index=False)
        files.append(str(p))
    meta = {"model": str(name), "version": version, "features": [str(c) for c in feature_cols],
            "rows": int(len(pred)), "dates": sorted(pred[date_col].astype(str).str[:10].unique().tolist())
            if len(pred) else [], "files": files,
            "created": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    (sub / "_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"dir": str(sub), "meta": meta, "files": files}


def load_prediction(date: str, out_dir=None, name: str = "model") -> pd.DataFrame:
    p = (Path(out_dir) if out_dir else DEFAULT_DIR) / str(name) / ("%s.parquet" % str(date)[:10])
    if not p.exists():
        raise FileNotFoundError("预测不存在：%s" % p)
    return pd.read_parquet(p)

def latest_summary(out_dir=None, top_k: int = 5) -> dict:
    """扫描 output/model_pred/*/_meta.json，返回每个模型的最新日期 TopK（只读，供 Deck 展示）。"""
    root = Path(out_dir) if out_dir else DEFAULT_DIR
    out = []
    if not root.exists():
        return {"models": [], "dir": str(root)}
    for mp in sorted(root.glob("*/_meta.json")):
        try:
            meta = json.loads(mp.read_text(encoding="utf-8"))
            dates = meta.get("dates") or []
            latest = dates[-1] if dates else ""
            top = []
            if latest:
                pq = mp.parent / ("%s.parquet" % latest)
                if pq.exists():
                    df = pd.read_parquet(pq).sort_values("score", ascending=False).head(int(top_k))
                    top = [{"code": str(r["code"]), "score": round(float(r["score"]), 6)}
                           for _, r in df.iterrows()]
            out.append({"name": meta.get("model") or mp.parent.name,
                        "version": meta.get("version"), "rows": meta.get("rows"),
                        "dates": dates, "latest": latest, "top": top})
        except Exception:                                        # noqa: BLE001
            continue
    return {"models": out, "dir": str(root)}

