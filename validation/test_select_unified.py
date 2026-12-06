# -*- coding: utf-8 -*-
r"""validation/test_select_unified.py — 多源选股统一层守卫（T1/T2/T3）"""
from __future__ import annotations
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
PASS, FAIL = [], []


def check(name, fn):
    try:
        fn(); PASS.append(name); print("PASS ", name)
    except Exception as e:  # noqa: BLE001
        FAIL.append((name, e)); print("FAIL ", name, type(e).__name__, e)


import data.select_unified as U  # noqa: E402


def t1():
    src = U.collect()
    assert len(src) >= 8, len(src)
    for k, v in src.items():
        assert isinstance(v, dict) and v, k


def t2():
    d = U.build(10)
    assert d["ok"] is True
    assert len(d["picks"]) <= 10
    for r in d["picks"]:
        assert r["votes"] >= 2
        assert r["sources"] and len(r["sources"]) == r["votes"]


def t3():
    d = U.build(5)
    md = U.to_md(d)
    assert "多端选股统一报告" in md
    assert "精选" in md


def main() -> int:
    for n, fn in (("T1 多源采集", t1), ("T2 投票过滤", t2), ("T3 报告渲染", t3)):
        check(n, fn)
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
