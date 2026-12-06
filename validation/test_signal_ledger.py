# -*- coding: utf-8 -*-
r"""validation/test_signal_ledger.py — 命中落盘与归因守卫（T1/T2/T3）"""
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


import data.signal_ledger as L  # noqa: E402


def t1():
    r = L.record()
    assert r["ok"] is True
    assert r["sources"] >= 5, r["sources"]
    assert Path(r["path"]).exists()


def t2():
    d = L.evaluate(horizon=5)
    assert d["ok"] is True
    assert "sources" in d and "unified" in d


def t3():
    hist = list(Path(r"D:\DEEPSEEK\DSHQuant\logs\signal_ledger").glob("hist_*.jsonl"))
    if not hist:
        print("      (no hist files, skip attr check)")
        return
    d = L.evaluate(horizon=5)
    names = [r["source"] for r in d["sources"]]
    assert any(n.startswith("HIST:") for n in names), names[:5]


def main() -> int:
    for n, fn in (("T1 落盘", t1), ("T2 归因结构", t2), ("T3 历史归因", t3)):
        check(n, fn)
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
