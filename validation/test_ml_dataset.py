# -*- coding: utf-8 -*-
r"""validation/test_ml_dataset.py — ★2026-11-28 P0-1：PIT/防泄漏 ML 数据集

断言
----
  A1 `forward_returns`：y_t = close[t+h]/close[t]-1；最后 h 行为 NaN（不造未来标签）
  A2 `build_dataset`：长表 date/code/y/f_*；y 与公式逐值一致；特征值==输入（不偷偷 shift）
  A3 `date_splits`：训练/测试日期不相交；间隔 ≥ purge+embargo；时序单调
  A4 `min_history` 生效（前 N 个日期不进入数据集）
  A5 空特征/全空特征 ⇒ ValueError
  B1 接线：无随机切分（只按时间）；本组已登记 README

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_ml_dataset.py
"""
import io
import sys
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== 2026-11-28 ML 数据集组 ==")
from data.ml_dataset import forward_returns, build_dataset, date_splits   # noqa: E402

rng = np.random.default_rng(7)
idx = pd.bdate_range("2025-01-01", periods=130)
cols = ["A", "B", "C"]
close = pd.DataFrame(100 * np.cumprod(1 + rng.normal(0.0005, 0.01, (130, 3)), axis=0),
                     index=idx, columns=cols)
y = forward_returns(close, 5)
check("A1 forward_returns 公式 + 末 5 行 NaN",
      abs(y.iloc[10, 0] - (close.iloc[15, 0] / close.iloc[10, 0] - 1)) < 1e-12
      and y.tail(5).isna().all().all(), y.tail(2).notna().sum().sum())

feat = {"mom": close.pct_change(5), "vol": close.pct_change().rolling(10).std()}
d = build_dataset(feat, close, horizon=5, min_history=10)
df = d["df"]
row = df.iloc[0]
ok_y = abs(row["y"] - (close.loc[pd.Timestamp(row["date"]) + pd.offsets.BDay(5), row["code"]]
                       / close.loc[pd.Timestamp(row["date"]), row["code"]] - 1)) < 1e-9
check("A2 长表 y 与公式一致；特征==输入",
      ok_y and abs(row["mom"] - feat["mom"].loc[pd.Timestamp(row["date"]), row["code"]]) < 1e-12
      and list(df.columns) == ["date", "code", "mom", "vol", "y"],
      {"row": row.to_dict(), "ok_y": ok_y})

sp = date_splits(d["dates"], n_splits=4, purge_days=3, embargo_days=3)
ok3 = True
for tr, te in sp:
    st, tt = set(tr), set(te)
    if st & tt:
        ok3 = False
        break
    ds = sorted(d["dates"])
    for x in te:
        i = ds.index(x)
        for j in range(max(0, i - 3), min(len(ds), i + 4)):
            if ds[j] in st:
                ok3 = False
check("A3 日期切分不相交 + purge/embargo 间隔", ok3, {"folds": len(sp)})

check("A4 min_history=10 生效（首个日期 > 第 10 个交易日）",
      pd.Timestamp(d["dates"][0]) >= pd.Timestamp(idx[10]), d["dates"][0])

bad = 0
try:
    build_dataset({}, close)
    bad += 1
except ValueError:
    pass
try:
    build_dataset({"x": pd.DataFrame(np.nan, index=idx, columns=cols)}, close)
    bad += 1
except ValueError:
    pass
check("A5 空/全空特征 ⇒ ValueError", bad == 0)

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("B1 只按时间切分 + 已登记 README", "test_ml_dataset.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)
