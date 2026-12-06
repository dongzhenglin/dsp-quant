# -*- coding: utf-8 -*-
r"""validation/test_datastore.py — 本地行情仓守卫（T1/T2/T3）"""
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


import data.datastore as DS  # noqa: E402


def t1():
    r = DS.ensure_bars("600519", 60)
    assert r["ok"] is True, r
    assert (BASE / "logs" / "cache" / "bars" / "600519.json").exists()


def t2():
    rows = DS.rows("600519", 30)
    assert len(rows) >= 10, len(rows)
    assert "close" in rows[-1] and "date" in rows[-1]


def t3():
    need = DS.latest_trade_date()
    assert need > 20000000, need


def main() -> int:
    for n, fn in (("T1 补数入仓", t1), ("T2 行格式", t2), ("T3 最新交易日", t3)):
        check(n, fn)
    print(f"\\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
