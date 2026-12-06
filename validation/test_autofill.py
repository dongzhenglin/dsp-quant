# -*- coding: utf-8 -*-
r"""validation/test_autofill.py — 缺口巡检/任务生成守卫（T1/T2/T3）"""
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


import data.autofill as AF  # noqa: E402


def t1():
    p = AF.plan(100)
    assert p["ok"] and p["checked"] > 0 and "missing" in p


def t2():
    t = AF.gen_tasks()
    assert t["ok"] and (BASE / "config" / "tasks_auto.yaml").exists()
    names = t["added"] + t["skipped"]
    assert any("AutoFillBars" in x for x in names)


def t3():
    r = AF.run(5)
    assert r["ok"] and "filled" in r


def main() -> int:
    for n, fn in (("T1 缺口巡检", t1), ("T2 任务生成", t2), ("T3 限量补全", t3)):
        check(n, fn)
    print(f"\\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
