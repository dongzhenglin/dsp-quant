# -*- coding: utf-8 -*-
r"""validation/test_ledger_ops.py — 归因运营层守卫（T1/T2/T3）"""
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


import data.ledger_ops as O  # noqa: E402


def t1():
    w = O.auto_weights()
    assert w["ok"] is True, w
    assert w["weights"], w
    assert (BASE / "logs" / "cache" / "source_weights.json").exists()


def t2():
    r = O.ranking()
    assert r["ok"] is True
    assert isinstance(r["hist"], list) and r["hist"], "no hist"


def t3():
    p = O.paper_track()
    assert p["ok"] is True
    assert "nav" in p and "periods" in p


def main() -> int:
    for n, fn in (("T1 自动权重", t1), ("T2 排行榜", t2), ("T3 纸面跟踪", t3)):
        check(n, fn)
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
