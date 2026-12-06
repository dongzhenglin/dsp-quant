# -*- coding: utf-8 -*-
r"""validation/test_pit_export.py — ★2026-11-28 P1-3：PIT 导出（Parquet + meta + sha256）

断言
----
  A1 `export_pit`：parquet + meta 落盘；meta 含 rows/features/horizon/dates/codes/sha256
  A2 `verify_export`：正常 True
  A3 篡改 parquet ⇒ verify False（防"导出后偷改"）
  A4 空数据集 ⇒ ValueError
  B1 本组已登记 README

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_pit_export.py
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


print("== 2026-11-28 PIT 导出组 ==")
from data.ml_dataset import build_dataset                                   # noqa: E402
from data.pit_export import export_pit, verify_export                       # noqa: E402

rng = np.random.default_rng(5)
idx = pd.bdate_range("2025-01-01", periods=60)
close = pd.DataFrame(100 * np.cumprod(1 + rng.normal(0, 0.01, (60, 2)), axis=0),
                     index=idx, columns=["A", "B"])
ds = build_dataset({"mom": close.pct_change(5)}, close, horizon=5)
out = Path(tempfile.mkdtemp(prefix="pit_"))
r = export_pit(ds, out_dir=out, name="demo")
m = r["meta"]
check("A1 parquet+meta 落盘且字段完整",
      Path(r["parquet"]).exists() and Path(r["meta_path"]).exists()
      and m["rows"] == len(ds["df"]) and m["features"] == ["mom"]
      and m["horizon"] == 5 and len(m["dates"]) == 2 and m["codes"] == 2
      and len(m["sha256"]) == 64, m)

check("A2 verify_export 正常 True", verify_export(r["parquet"], r["meta_path"]) is True)

# 篡改 parquet 末尾字节
with open(r["parquet"], "ab") as f:
    f.write(b"tamper")
check("A3 篡改后 verify False", verify_export(r["parquet"], r["meta_path"]) is False)

bad = 0
try:
    export_pit({"df": pd.DataFrame()}, out_dir=out, name="empty")
    bad += 1
except ValueError:
    pass
check("A4 空数据集 ⇒ ValueError", bad == 0)

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("B1 本组已登记进 validation/README.md", "test_pit_export.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)
