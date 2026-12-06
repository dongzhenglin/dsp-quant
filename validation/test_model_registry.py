# -*- coding: utf-8 -*-
r"""validation/test_model_registry.py — ★2026-11-28 P0-2：模型注册表

断言
----
  A1 register 自动递增版本（v1/v2）；get(version) 取指定版本、get() 取最新
  A2 promote：目标版本 production，同模型其它版本 archived
  A3 list_models 按 name/version 排序
  A4 gate：指标达标/不达标/缺失字段
  A5 不存在的版本 promote ⇒ False（不静默成功）
  B1 接线：params/metrics/artifact 落库；本组已登记 README

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_model_registry.py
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


print("== 2026-11-28 模型注册表组 ==")
from models import registry as R                               # noqa: E402

con = R.connect(Path(tempfile.mkdtemp(prefix="mr_")) / "models.db")
R.init(con)
v1 = R.register(con, "ridge", params={"alpha": 1.0}, metrics={"ic": 0.02},
                artifact="a.pkl", status="staging")
v2 = R.register(con, "ridge", params={"alpha": 0.5}, metrics={"ic": 0.05, "rmse": 0.03},
                artifact="b.pkl")
check("A1 版本递增 + 取最新/指定版本",
      v1 == 1 and v2 == 2 and R.get(con, "ridge")["version"] == 2
      and R.get(con, "ridge", 1)["params"] == {"alpha": 1.0},
      (v1, v2))

okp = R.promote(con, "ridge", 2)
g2, g1 = R.get(con, "ridge", 2), R.get(con, "ridge", 1)
check("A2 promote：v2 production / v1 archived",
      okp and g2["status"] == "production" and g1["status"] == "archived",
      (g2["status"], g1["status"]))

lm = R.list_models(con, "ridge")
check("A3 list 按版本排序", [x["version"] for x in lm] == [1, 2])

okg, fails = R.gate({"ic": 0.05, "rmse": 0.03}, {"ic": (">=", 0.03), "rmse": ("<=", 0.05)})
badg, badf = R.gate({"ic": 0.01}, {"ic": (">=", 0.03), "rmse": ("<=", 0.05)})
check("A4 gate：达标/不达标/缺失",
      okg is True and badg is False and any("ic" in x for x in badf) and any("rmse" in x for x in badf),
      {"ok": okg, "fails": badf})

check("A5 不存在版本 promote ⇒ False", R.promote(con, "ridge", 99) is False)

check("B1 params/metrics/artifact 落库",
      g2["artifact"] == "b.pkl" and g2["metrics"]["ic"] == 0.05)
rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("B2 本组已登记进 validation/README.md", "test_model_registry.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)
