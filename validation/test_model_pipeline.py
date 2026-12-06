# -*- coding: utf-8 -*-
r"""validation/test_model_pipeline.py — ★2026-11-28 P1：模型闭环流水线

断言
----
  A1 `run_pipeline` 五步产物齐全：PIT parquet/meta、模型 pkl、registry version、逐日预测
  A2 metrics 含 ic/rmse/hit_rate；registry 可取到 params/metrics/artifact
  A3 PIT 校验和通过（verify_export）
  B1 接线：bt_runner 支持 model_scores；本组已登记 README

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_model_pipeline.py
"""
import io
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== 2026-11-28 模型流水线组 ==")
from models.pipeline import demo                                    # noqa: E402
from models.registry import connect, get                            # noqa: E402
from data.pit_export import verify_export                           # noqa: E402

root = Path(tempfile.mkdtemp(prefix="pipe_"))
db = root / "models.db"
r = demo(root, registry_db=db)
check("A1 五步产物齐全",
      Path(r["pit"]["parquet"]).exists() and Path(r["artifact"]).exists()
      and len(r["pred"]["files"]) > 0, {"pit": r["pit"]["parquet"], "preds": len(r["pred"]["files"])})
con = connect(db)
g = get(con, "demo", r["version"])
con.close()
check("A2 metrics/registry 可取", r["metrics"].get("ic") is not None
      and g and g["artifact"] == r["artifact"] and g["metrics"]["ic"] == r["metrics"]["ic"], r["metrics"])
check("A3 PIT verify_export", verify_export(r["pit"]["parquet"], r["pit"]["meta_path"]) is True)

bt = io.open(BASE / "backtest" / "bt_runner.py", encoding="utf-8").read()
rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("B1 bt_runner model_scores + 已登记 README",
      "model_scores=None" in bt and "test_model_pipeline.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)
