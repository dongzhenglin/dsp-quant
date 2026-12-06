# -*- coding: utf-8 -*-
r"""validation/test_fee_schedule.py — ★R397 组：成本按「成交日 × 市场」分段

为什么有这一组（2026-11-21，借鉴 khQuant `khTrade.py:512-547`）
----------------------------------------------------------------
回测一直用**一个常数**（佣金万2.6 + 印花税0.05% + 滑点0.1%），但印花税 **2023-08-28 才减半到 0.05%**，
2019~2023 的卖出成本被低估 0.05pp；且旧口径把印花税在买卖**两边都计**。
本轮新增 `data/fee_schedule.py` 并接进 `bt_engine`（direction/classified）与 `bt_runner`。

断言
----
  A1 印花税：2023-08-25 = 0.1%；2023-08-28 = 0.05%
  A2 过户费：沪 2016 = 0.002%、2023 = 0.001%；北 2020 = 0.025%
  A3 往返成本 2019 比 2024 高 ≈ 0.05pp（印花税差）
  A4 2024 往返 = 2×(佣金+滑点+过户费) + 卖出印花税（不再双边计印花）
  B1 接线：bt_engine / bt_runner 引用 fee_schedule；params.yaml 有 cost_model
  B2 口径开关：flat ⇒ bt_engine._round_trip() == COST*2；by_date ⇒ 与 fee 模块一致
  C1 本组已登记进 validation/README.md

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_fee_schedule.py
"""
import io
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== R397 组：成本按成交日分段 ==")
from data import fee_schedule as F                               # noqa: E402

check("A1 印花税 2023-08-25=0.1% / 08-28=0.05%",
      abs(F.stamp_tax("2023-08-25") - 0.001) < 1e-12
      and abs(F.stamp_tax("2023-08-28") - 0.0005) < 1e-12,
      {"pre": F.stamp_tax("2023-08-25"), "post": F.stamp_tax("2023-08-28")})
check("A2 过户费 沪2016=0.002% / 沪2023=0.001% / 北2020=0.025%",
      abs(F.transfer_fee("2016-01-04", "SH") - 0.00002) < 1e-12
      and abs(F.transfer_fee("2023-01-03", "SH") - 0.00001) < 1e-12
      and abs(F.transfer_fee("2020-01-02", "BJ") - 0.00025) < 1e-12)
_old, _new = F.round_trip_cost("2019-06-03", "SH"), F.round_trip_cost("2024-06-03", "SH")
check("A3 2019 往返比 2024 高 ≈0.05pp（印花税差）",
      _old > _new and abs((_old - _new) - 0.0005) <= 3e-5,
      {"2019": round(_old, 6), "2024": round(_new, 6), "diff": round(_old - _new, 6)})
_expect = 2 * (F.COMMISSION + F.SLIPPAGE + 0.00001) + 0.0005
check("A4 2024 往返 = 2×(佣金+滑点+过户费)+卖出印花税（不再双边计印花）",
      abs(_new - _expect) < 1e-9, {"got": round(_new, 6), "expect": round(_expect, 6)})

print("-- B 接线与开关 --")
src_e = io.open(BASE / "backtest" / "bt_engine.py", encoding="utf-8").read()
src_r = io.open(BASE / "backtest" / "bt_runner.py", encoding="utf-8").read()
src_c = io.open(BASE / "config" / "params.yaml", encoding="utf-8").read()
check("B1 bt_engine / bt_runner 引用 fee_schedule，params 有 cost_model",
      "fee_schedule" in src_e and "_round_trip(" in src_e
      and "fee_schedule" in src_r and "_fee.round_trip_cost(" in src_r
      and "cost_model" in src_c)

import backtest.bt_engine as BE                                # noqa: E402


def _rt(model):
    old = BE._COST_MODEL
    BE._COST_MODEL = model
    try:
        return BE._round_trip("2024-06-03")
    finally:
        BE._COST_MODEL = old


check("B2 flat ⇒ 旧常数双倍；by_date ⇒ 与 fee 模块一致",
      abs(_rt("flat") - BE.COST * 2) < 1e-12
      and abs(_rt("by_date") - F.round_trip_cost("2024-06-03", "MIX")) < 1e-12,
      {"flat": round(_rt("flat"), 6), "by_date": round(_rt("by_date"), 6)})

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("C1 本组已登记进 validation/README.md", "test_fee_schedule.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)
