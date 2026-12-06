# -*- coding: utf-8 -*-
r"""validation/test_factor_audit.py — 因子体检守卫（T1/T2/T3）"""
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


import data.factor_audit as A  # noqa: E402
import tempfile
from pathlib import Path as _P

TEST_DIR = _P(tempfile.mkdtemp(prefix="dsh_factor_test_"))
A.REGISTRY = TEST_DIR / "factor_registry.json"
A.RULES = TEST_DIR / "factor_rules.yaml"



def t1():
    h = A.health(A._codes(80), 200)
    assert h["ok"] and h["factors"], h
    for f, v in h["factors"].items():
        assert "coverage" in v, f


def t2():
    e = A.evaluate(A._codes(120), 300)
    assert e["ok"] and e["dates"] >= 20, e.get("dates")
    assert e["factors"]["mcap"]["h5"]["ic"] is not None


def t3():
    p = A.purify(A._codes(120), 300)
    assert p["ok"] and A.REGISTRY.exists()
    assert A.RULES.exists()


def main() -> int:
    for n, fn in (("T1 体检", t1), ("T2 评测", t2), ("T3 净化产物", t3)):
        check(n, fn)
    print(f"\\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
