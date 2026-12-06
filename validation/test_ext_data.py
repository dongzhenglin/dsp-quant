# -*- coding: utf-8 -*-
r"""validation/test_ext_data.py — 外部备用数据源守卫（R791）"""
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


import data.ext_data as X  # noqa: E402
import data.datafeed as DF  # noqa: E402


def t1():
    r = X.quote_tx(["600519", "000001"])
    assert r["rows"] == 2, r["rows"]
    q = r["quotes"][0]
    assert q["code"] == "600519" and q["price"] > 0


def t2():
    r = X.quote_sina(["600519", "000001"])
    assert r["rows"] == 2, r["rows"]
    assert r["quotes"][0]["price"] > 0


def t3():
    r = X.bars_tx("600519", 20)
    assert r["rows"] >= 10
    assert len(r["dates"]) == len(r["close"]) == r["rows"]


def t4():
    r = DF.fetch("quote", codes=["600519"], only=["tx_quote"])
    assert r["ok"] and r["source"] == "tx_quote"
    r2 = DF.fetch("bars", code="600519", days=15, only=["tx_bars"])
    assert r2["ok"] and r2["source"] == "tx_bars"


def main() -> int:
    for n, fn in (("T1 腾讯快照", t1), ("T2 新浪快照", t2), ("T3 腾讯日线", t3), ("T4 备用源接入", t4)):
        check(n, fn)
    print(f"\\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
