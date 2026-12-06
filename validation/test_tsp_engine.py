# -*- coding: utf-8 -*-
r"""validation/test_tsp_engine.py — TSP 引擎守卫"""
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


import data.tsp_engine as T  # noqa: E402


def t1():
    assert len(T.STRATEGIES) >= 8
    assert "macd_golden" in T.STRATEGIES


def t2():
    r = T.scan("pullback_ma20", 200)
    assert r["ok"] and "hits" in r


def t3():
    r = T.backtest("ma_golden", 100, hold=5)
    assert r["ok"], r


def main() -> int:
    for n, fn in (("T1 策略库", t1), ("T2 扫描", t2), ("T3 回测", t3)):
        check(n, fn)
    print(f"\\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
