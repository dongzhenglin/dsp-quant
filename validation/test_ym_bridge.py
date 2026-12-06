# -*- coding: utf-8 -*-
"""test_ym_bridge.py — 益盟 桥接守卫"""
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

import data.ym_bridge as M  # noqa: E402

def t1():
    s = M.status()
    assert s['ok'] and s['installExists']
    assert 'windows' in s

def t2():
    g = M.groups(10)
    assert g['ok'] and g['count'] >= 5

def t3():
    s = M.status()
    assert s['trade']['autoApi'] is False

def main() -> int:
    for n, fn in (("T1 status", t1), ("T2 groups", t2), ("T3 trade边界", t3)):
        check(n, fn)
    print(f'\\n{len(PASS)} passed, {len(FAIL)} failed')
    return 1 if FAIL else 0

if __name__ == "__main__":
    sys.exit(main())
