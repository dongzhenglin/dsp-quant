# -*- coding: utf-8 -*-
"""test_classic_scan.py"""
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

import data.classic_scan as M  # noqa: E402

def t1():
    assert 'parking_apron' in M.PATTERNS and 'turtle' in M.PATTERNS

def t2():
    r = M.scan('backtrace_ma250', ['600519','000001','600036','601318','600900'])
    assert r['ok'] and 'hits' in r

def t3():
    r = M.scan_all_fast(['600519','000001'])
    assert set(r) == set(M.PATTERNS)

def main() -> int:
    for n, fn in (("T1 形态清单", t1), ("T2 扫描结构", t2), ("T3 全形态", t3)):
        check(n, fn)
    print(f'\\n{len(PASS)} passed, {len(FAIL)} failed')
    return 1 if FAIL else 0

if __name__ == "__main__":
    sys.exit(main())
