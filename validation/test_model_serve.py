# -*- coding: utf-8 -*-
r"""validation/test_model_serve.py — ★2026-11-28 P1-2：每日批量推理落盘

断言
----
  A1 `predict_frame`：date/code/score 三列，按日期+分数排序，NaN 特征行被丢弃
  A2 `batch_predict`：逐日写 parquet；meta 含 model/version/features/rows/dates/files
  A3 `load_prediction` 读回某日预测（行数一致）
  B1 本组已登记 README

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_model_serve.py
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


print("== 2026-11-28 批量推理组 ==")
from sklearn.linear_model import Ridge                            # noqa: E402
from models.serve import predict_frame, batch_predict, load_prediction, latest_summary  # noqa: E402

rng = np.random.default_rng(3)
rows = []
for d in ("2026-11-27", "2026-11-28"):
    for code in ("A", "B", "C"):
        x = rng.normal()
        rows.append({"date": d, "code": code, "x1": x, "x2": rng.normal(),
                     "y": 2 * x})
df = pd.DataFrame(rows)
model = Ridge(alpha=1.0).fit(df[["x1", "x2"]].to_numpy(), df["y"].to_numpy())
pf = predict_frame(model, df, ["x1", "x2"])
g = pf[pf["date"] == "2026-11-27"]["score"].tolist()
check("A1 predict_frame 三列/按日降序/NaN 丢弃",
      list(pf.columns) == ["date", "code", "score"] and len(pf) == 6
      and g == sorted(g, reverse=True),
      pf.head(2).to_dict("records"))

out = Path(tempfile.mkdtemp(prefix="serve_"))
r = batch_predict(model, df, ["x1", "x2"], out_dir=out, name="m1", version=7)
check("A2 逐日 parquet + meta",
      len(r["files"]) == 2 and all(Path(f).exists() for f in r["files"])
      and r["meta"]["rows"] == 6 and r["meta"]["version"] == 7
      and r["meta"]["features"] == ["x1", "x2"], r["meta"])

back = load_prediction("2026-11-28", out, "m1")
check("A3 读回某日预测", len(back) == 3 and "score" in back.columns, len(back))

summ = latest_summary(out, top_k=2)
check("A4 latest_summary（Deck 只读）：最新日期 TopK",
      len(summ["models"]) == 1 and summ["models"][0]["latest"] == "2026-11-28"
      and len(summ["models"][0]["top"]) == 2, summ)

deck = io.open(BASE / "deck" / "deck_server.py", encoding="utf-8").read()
rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("B1 已登记 + Deck 只读路由 /api/live/model_pred",
      "test_model_serve.py" in rm and '"/api/live/model_pred"' in deck)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)
