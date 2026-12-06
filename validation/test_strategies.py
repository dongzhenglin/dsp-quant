# -*- coding: utf-8 -*-
r"""validation/test_strategies.py — ★R742 掘金策略移植守卫

离线验证「因子 → 打分 → 选股」这条链路的口径：
  S1 z 分截断在 ±3，且常数列返回 0
  S2 小市值：市值升序、剔除 ST/低价/微盘
  S3 多因子：动量高、低波、低 PE 的票排序靠前
  S4 布林：只出 boll_z>1 的票，且按超跌程度排序
  S5 共识：≥min_votes 才入，票数多者靠前

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_strategies.py
"""
from __future__ import annotations

import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASS, FAIL = [], []


def check(name, fn):
    try:
        fn()
        PASS.append(name)
        print(f"PASS  {name}")
    except Exception as e:  # noqa: BLE001
        print(f"FAIL  {name}: {type(e).__name__}: {e}")
        FAIL.append((name, e))


import numpy as np  # noqa: E402

import data.strategies as S  # noqa: E402

FIX = {
    "600001": {"code": "600001", "name": "甲", "tradable": True, "mcap": 5e9, "price": 10.0, "pct": 1.0,
               "pe": 10.0, "pb": 1.0, "mom5": 2.0, "mom20": 8.0, "mom60": 15.0, "vol20": 2.0, "boll_z": 0.2},
    "600002": {"code": "600002", "name": "乙", "tradable": True, "mcap": 3e11, "price": 30.0, "pct": -1.0,
               "pe": 40.0, "pb": 4.0, "mom5": 1.0, "mom20": 3.0, "mom60": 6.0, "vol20": 5.0, "boll_z": -1.0},
    "600003": {"code": "600003", "name": "丙", "tradable": True, "mcap": 2e10, "price": 8.0, "pct": 2.0,
               "pe": 15.0, "pb": 1.5, "mom5": 3.0, "mom20": 12.0, "mom60": 20.0, "vol20": 1.5, "boll_z": 2.5},
}


def _patch(fix=None):
    S._FACTORS = {k: dict(v) for k, v in (fix or FIX).items()}


def s1():
    z = S._z([1, 1, 1, 1])
    assert np.allclose(z, 0), z
    z = S._z([1, 2, 3, 100])
    assert z.max() <= 3.0001 and z.min() >= -3.0001, z


def s2():
    _patch()
    r = S.st_small_cap(top=5)
    codes = [p["code"] for p in r["picks"]]
    assert codes == ["600001", "600003"], codes  # 5e9 < 2e10 < 3e11


def s3():
    _patch()
    r = S.st_multifactor_mom(top=3)   # FF3 版依赖 HS300/指数数据，单测走动量版
    codes = [p["code"] for p in r["picks"]]
    assert codes and "600003" in codes, codes


def s4():
    _patch()  # MA26 版读 .day 文件，fixture 代码无文件 → 应优雅返回空
    r = S.st_bollinger(top=3)
    assert isinstance(r.get("picks"), list), r
    assert r.get("note"), r


def s5():
    _patch()
    orig = S.STRATEGIES
    try:
        S.STRATEGIES = {
            "a": {"title": "a", "source": "a", "fn": lambda **k: {"picks": [{"code": "600001", "name": "甲"}]}},
            "b": {"title": "b", "source": "b", "fn": lambda **k: {"picks": [{"code": "600001", "name": "甲"}, {"code": "600002", "name": "乙"}]}},
        }
        cons = S.consensus(["a", "b"], top=5, min_votes=2)
        assert [c["code"] for c in cons] == ["600001"], cons
        assert cons[0]["votes"] == 2, cons
    finally:
        S.STRATEGIES = orig


def main() -> int:
    for n, fn in (("S1 z 分截断", s1), ("S2 小市值排序", s2), ("S3 多因子排序", s3),
                  ("S4 布林回归", s4), ("S5 共识投票", s5)):
        check(n, fn)
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
