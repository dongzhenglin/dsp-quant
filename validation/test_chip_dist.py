# -*- coding: utf-8 -*-
"""test_chip_dist.py"""
from __future__ import annotations
import sys
from pathlib import Path
BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
PASS, FAIL = [], []

def check(name, fn):
    try:
        fn(); PASS.append(name); print('PASS ', name)
    except Exception as e:  # noqa: BLE001
        FAIL.append((name, e)); print('FAIL ', name, type(e).__name__, e)

import data.chip_dist as M  # noqa: E402

def t1():
    r = M.latest('600519')
    assert r['ok'], r
    assert 0 <= r['profitRatio'] <= 1

def t2():
    r = M.latest('600519')
    assert r['concentration90'] is not None

def t3():
    r = M.ic_eval(['600519','000001','600036'], step=20, horizon=5)
    assert r['ok']

def main() -> int:
    for n, fn in (("T1 单票筹码", t1), ("T2 集中度", t2), ("T3 IC 结构", t3)):
        check(n, fn)
    print(f'\\n{len(PASS)} passed, {len(FAIL)} failed')
    return 1 if FAIL else 0

if __name__ == "__main__":
    sys.exit(main())
