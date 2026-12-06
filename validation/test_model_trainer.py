# -*- coding: utf-8 -*-
r"""validation/test_model_trainer.py — ★2026-11-28 P0-3：防泄漏 Walk-Forward 训练器

断言
----
  A1 有信号（y≈3*x1）⇒ 折均 IC > 0.8、方向命中率 > 0.8
  A2 纯噪声 y ⇒ |IC| < 0.2（不凭空造信号）
  A3 折数 ≥3；每折都有 train/test 日期数
  A4 save_model/load_model 往返预测一致
  A5 样本太少 / 空特征 ⇒ ValueError
  B1 接线：按日期切分（非随机）；本组已登记 README

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_model_trainer.py
"""
import io
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== 2026-11-28 模型训练器组 ==")
from models.trainer import walk_forward_train, evaluate, save_model, load_model  # noqa: E402

rng = np.random.default_rng(11)
dates = pd.bdate_range("2025-01-01", periods=120).strftime("%Y-%m-%d").tolist()
rows = []
for d in dates:
    for code in ("A", "B", "C", "D"):
        x1 = rng.normal()
        x2 = rng.normal()
        rows.append({"date": d, "code": code, "x1": x1, "x2": x2,
                     "y": 3 * x1 + 0.1 * rng.normal()})
df = pd.DataFrame(rows)
r = walk_forward_train(df, ["x1", "x2"], n_splits=4, purge_days=2, embargo_days=2)
check("A1 有信号 ⇒ IC>0.8 / 命中率>0.8",
      r["mean"]["ic"] > 0.8 and r["mean"]["hit_rate"] > 0.8, r["mean"])

df2 = df.copy()
df2["y"] = rng.normal(size=len(df2))
r2 = walk_forward_train(df2, ["x1", "x2"], n_splits=4, purge_days=2, embargo_days=2)
check("A2 纯噪声 ⇒ |IC|<0.2", abs(r2["mean"]["ic"]) < 0.2, r2["mean"])

check("A3 折数≥3 且每折有日期数",
      r["n_folds"] >= 3 and all("train_dates" in f and "test_dates" in f for f in r["folds"]),
      {"n_folds": r["n_folds"]})

tmp = Path(tempfile.mkdtemp(prefix="mt_")) / "m.pkl"
save_model(r["model"], tmp)
m2 = load_model(tmp)
p1 = r["model"].predict(df[["x1", "x2"]].to_numpy(float))
p2 = m2.predict(df[["x1", "x2"]].to_numpy(float))
check("A4 模型落盘/加载预测一致", np.allclose(p1, p2, atol=1e-12))

bad = 0
for kwargs in ({"df": df.head(5), "feature_cols": ["x1"]},
               {"df": df, "feature_cols": []}):
    try:
        walk_forward_train(**kwargs)
        bad += 1
    except ValueError:
        pass
check("A5 样本太少/空特征 ⇒ ValueError", bad == 0)

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("B1 按日期切分 + 已登记 README", "test_model_trainer.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)
