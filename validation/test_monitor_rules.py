# -*- coding: utf-8 -*-
r"""validation/test_monitor_rules.py — 监控规则守卫"""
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


import data.monitor_rules as M  # noqa: E402


def t1():
    assert M.validate("pct > 3 and vol_ratio5 > 1.5")["ok"] is True
    assert M.validate("__import__('os').system('x')")["ok"] is False
    assert M.validate("a.b > 1")["ok"] is False


def t2():
    r = M.evaluate(120)
    assert r["ok"] and r["rules"] >= 3 and "hits" in r


def main() -> int:
    for n, fn in (("T1 表达式白名单", t1), ("T2 规则求值", t2)):
        check(n, fn)
    print(f"\\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
