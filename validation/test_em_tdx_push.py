# -*- coding: utf-8 -*-
r"""validation/test_em_tdx_push.py — ★R735 盘后推送守卫

验证 15:20 推送在**不发网络**的前提下守规矩：
  Q1 消息内容：命中清单 + 上破/下破价 + 板块名 都进正文
  Q2 缺报告：明确 ok=False（不静默成功）
  Q3 dry-run：走 console 通道，delivered≥1，消息文件落盘
  Q4 跳过日：报告 skipped=true → 标题/正文明确写「未执行」

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_em_tdx_push.py
"""
from __future__ import annotations

import json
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


import data.em_tdx_push as P  # noqa: E402

FIXTURE = {
    "ok": True,
    "block": "DSH东财筛选",
    "picks": [
        {"code": "601939", "name": "建设银行", "price": 12.49, "changePct": 3.14, "pe": 9.2, "board": "银行Ⅱ"},
        {"code": "000333", "name": "美的集团", "price": 93.56, "changePct": 3.58, "pe": 15.0, "board": "白色家电"},
    ],
    "steps": {
        "screen": {"ok": True, "scanned": 1500, "hits": 30, "source": "eastmoney-valuation", "tradeDate": "2026-12-04"},
        "block": {"ok": True, "after": 2, "blocks": [
            {"block": "DSH东财筛选", "ok": True, "after": 2},
            {"block": "通达信筛选", "ok": True, "after": 2}]},
        "alerts": {"ok": True, "sent": 2, "total": 2, "detail": [
            {"code": "601939", "upper": 13.11, "lower": 11.87},
            {"code": "000333", "upper": 98.24, "lower": 88.88}]},
    },
}


def q1():
    msg = P.build_message(FIXTURE, 20)
    c = msg["content"]
    assert "601939" in c and "建设银行" in c, c
    assert "13.11" in c and "11.87" in c, c
    assert "DSH东财筛选" in c and "通达信筛选" in c, c
    assert "命中 2 只" in msg["title"], msg["title"]


def q2():
    out = P.run(report="logs/does_not_exist_12345.json")
    assert out["ok"] is False and "报告" in out.get("error", ""), out


def q3():
    out = P.run(channels=["console"], dry_run=True)
    assert out["ok"] is True, out
    assert out["delivered"] >= 1, out.get("delivered")
    mp = Path(out["messagePath"])
    assert mp.exists() and mp.stat().st_size > 0, mp
    assert "DSH 盘后筛选" in mp.read_text(encoding="utf-8")


def q4():
    rep = dict(FIXTURE)
    rep.update({"skipped": True, "why": "非交易日跳过：周末", "picks": []})
    msg = P.build_message(rep, 20)
    assert "未执行" in msg["title"], msg["title"]
    assert "周末" in msg["content"], msg["content"]


def main() -> int:
    for name, fn in (("Q1 消息内容", q1), ("Q2 缺报告报错", q2), ("Q3 dry-run 落盘", q3), ("Q4 跳过日", q4)):
        check(name, fn)
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
