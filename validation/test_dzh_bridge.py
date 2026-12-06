# -*- coding: utf-8 -*-
"""test_dzh_bridge.py — 大智慧 桥接守卫"""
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

import data.dzh_bridge as M  # noqa: E402

def t1():
    s = M.status()
    assert s['ok'] and s['installExists']
    assert 'ports' in s and 'windows' in s

def t2():
    n = M.block_names(5)
    assert n['ok'] and n['files'] >= 5

def t3():
    m = M.master(5)
    assert m['ok'] and m['rows'] >= 1

def main() -> int:
    for n, fn in (("T1 status", t1), ("T2 names", t2), ("T3 master", t3)):
        check(n, fn)
    print(f'\\n{len(PASS)} passed, {len(FAIL)} failed')
    return 1 if FAIL else 0

if __name__ == "__main__":
    sys.exit(main())
