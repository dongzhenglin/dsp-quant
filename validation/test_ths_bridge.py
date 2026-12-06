# -*- coding: utf-8 -*-
r"""validation/test_ths_bridge.py — ★R767 同花顺桥接守卫

T1 status：结构完整（processes/rpc9500/dirs/trade），hexin 在跑时 hexinPids 非空
T2 blocks：远航版 20 个 block_content 文件可解析（blocks>0、stocks>0）
T3 window：info 返回 windows 列表或明确错误
T4 probe：返回 rpc9500 + http 两个键（不要求成功，只要求有诊断）

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_ths_bridge.py
"""
from __future__ import annotations

import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASS, FAIL = [], []


def check(name, fn):
    try:
        fn()
        PASS.append(name)
        print(f"PASS  {name}")
    except Exception as e:  # noqa: BLE001
        FAIL.append((name, e))
        print(f"FAIL  {name}: {type(e).__name__}: {e}")


import data.ths_bridge as T  # noqa: E402


def t1():
    s = T.status()
    assert s["ok"] is True, s
    for k in ("processes", "rpc9500", "dirs", "trade", "hexinPids"):
        assert k in s, k
    assert s["dirs"]["yhExists"] is True
    assert s["trade"]["autoApi"] is False


def t2():
    b = T.blocks(limit=3)
    assert b["ok"] and b["blockFiles"] >= 10, b.get("blockFiles")
    for it in b["items"]:
        assert it["file"].endswith(".ini")
        assert it["blocks"] > 0 and it["stocks"] > 0, it


def t3():
    w = T.window("info")
    assert "windows" in w or w.get("ok") is False, w


def t4():
    p = T.probe()
    assert "rpc9500" in p and "http" in p, p


def t5():
    tb = T.tree_blocks()
    assert len(tb) >= 100, f"tree blocks {len(tb)}"
    named = [b for b in tb if b["count"] >= 50]
    assert named, "no block with >=50 members"
    b = named[0]
    assert all(len(c) == 6 and c.isdigit() for c in b["codes"][:5]), b["codes"][:5]


def t6():
    import data.ths_universe as U
    blocks = U.available()
    assert blocks, "no blocks"
    named = [b for b in blocks if b["name"] == "上证180"]
    assert named, "上证180 missing"
    codes = U.members("上证180")
    assert len(codes) >= 100, len(codes)
    assert all(len(c) == 6 for c in codes[:5])


def main() -> int:
    for n, fn in (("T1 status 结构", t1), ("T2 板块解析", t2), ("T3 窗口枚举", t3), ("T4 探活结构", t4), ("T5 板块树解析", t5), ("T6 股票池约束", t6)):
        check(n, fn)
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
