# -*- coding: utf-8 -*-
r"""validation/test_datafeed.py — 四端数据源统一层守卫（T1/T2/T3）"""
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


import data.datafeed as D  # noqa: E402


def t1():
    pr = D.probe()
    assert pr["ok"] is True
    oks = [r for r in pr["results"] if r["ok"]]
    assert len(oks) >= 5, [r for r in pr["results"] if not r["ok"]]
    assert pr["order"]["bars"], pr["order"]


def t2():
    r = D.fetch("bars", code="600519", days=10)
    assert r["ok"] is True, r
    assert (r.get("rows") or r.get("bars") or 0) > 0


def t3():
    r = D.fetch("quote", codes=["600519", "000001"])
    assert r["ok"] is True, r
    assert r.get("rows", 0) >= 1
    assert (BASE / "logs" / "cache" / "datafeed_stats.json").exists()


def main() -> int:
    for n, fn in (("T1 四源探测", t1), ("T2 自动取日线", t2), ("T3 自动取快照", t3)):
        check(n, fn)
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
