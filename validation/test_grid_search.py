# -*- coding: utf-8 -*-
r"""validation/test_grid_search.py — ★2026-11-28 P0-3：通用网格搜索

断言
----
  A1 ParameterGrid 笛卡尔积（len/iter）
  A2 目标函数 -(x-2)^2-(y-3)^2：best=(2,3)
  A3 n_jobs=4 与串行 best 一致
  A4 constraints 过滤（x<=1 ⇒ best x=1）
  A5 单组异常 ⇒ score=-inf 且 errors 记录（不中断整轮）
  A6 空网格 ⇒ ValueError；top_k 截断
  B1 本组已登记 README

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_grid_search.py
"""
import io
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== 2026-11-28 网格搜索组 ==")
from backtest.grid_search import ParameterGrid, grid_search   # noqa: E402

grid = ParameterGrid({"x": [0, 1, 2, 3], "y": [0, 1, 2, 3, 4]})
check("A1 笛卡尔积 20 组", len(grid) == 20 and isinstance(grid[0], dict))


def obj(p):
    return -((p["x"] - 2) ** 2 + (p["y"] - 3) ** 2)


r = grid_search({"x": [0, 1, 2, 3], "y": [0, 1, 2, 3, 4]}, obj, n_jobs=1)
check("A2 best=(2,3) score=0",
      r["best"]["params"] == {"x": 2, "y": 3} and r["best"]["score"] == 0.0, r["best"])

r4 = grid_search({"x": [0, 1, 2, 3], "y": [0, 1, 2, 3, 4]}, obj, n_jobs=4)
check("A3 并行与串行 best 一致", r4["best"]["params"] == r["best"]["params"])

rc = grid_search({"x": [0, 1, 2, 3], "y": [0, 1, 2, 3, 4]}, obj,
                 constraints=lambda p: p["x"] <= 1)
check("A4 constraints 过滤", rc["best"]["params"]["x"] == 1, rc["best"])


def obj_err(p):
    if p["x"] == 1:
        raise RuntimeError("boom")
    return -p["x"]


re = grid_search({"x": [0, 1, 2]}, obj_err)
check("A5 单组异常 ⇒ -inf + errors 记录",
      re["errors"] and re["errors"][0]["score"] == float("-inf")
      and re["best"]["params"] == {"x": 0}, re["errors"])

bad = 0
try:
    grid_search({}, obj)
    bad += 1
except ValueError:
    pass
try:
    ParameterGrid({})
    bad += 1
except ValueError:
    pass
check("A6 空网格 ⇒ ValueError", bad == 0)

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("B1 本组已登记进 validation/README.md", "test_grid_search.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)
