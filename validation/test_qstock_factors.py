# -*- coding: utf-8 -*-
r"""validation/test_qstock_factors.py — qstock 移植守卫（RPS / 财务打分 / RPS IC）"""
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


import data.qstock_factors as Q  # noqa: E402


def t1():
    r = Q.rps(limit=120)
    assert r["ok"] and r["n"] >= 50, r.get("n")
    assert 0 <= r["top"][0]["rpsScore"] <= 100


def t2():
    f = Q.fin_rank(limit=80, top=5)
    assert f["ok"] and f["n"] >= 20
    assert all(0 <= x["score"] <= 100 for x in f["top"])


def t3():
    ic = Q.rps_ic(limit=120, horizon=5)
    assert ic["ok"] and ic["factors"].get("rps20") is not None, ic


def main() -> int:
    for n, fn in (("T1 RPS 截面", t1), ("T2 财务打分", t2), ("T3 RPS IC", t3)):
        check(n, fn)
    print(f"\\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
