# -*- coding: utf-8 -*-
r"""validation/test_event_exclusion.py — ★事件排雷（预亏/减持/解禁）守卫

断言
----
  A 标题分类：预亏/减持命中；不减持/未实施减持/提前终止 不命中
  B 原因优先级：preloss > reduction > lockup
  C 否决：preloss/reduction 命中即剔除，干净候选保留
  D 与 apply_hard_exclusions 集成：EVENT_* 原因 + events 明细
  E 真实数据烟雾（920189 2026-12-03 减持结果；无数据 SKIP 不红）
  F 本组已登记 validation/README.md

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_event_exclusion.py
"""
import io
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
PASSES, FAILS, SKIPS = [], [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def skip(name, detail=""):
    SKIPS.append(name)
    print("  --  " + name + (("  -- " + str(detail)) if detail else ""))


print("== 事件排雷（预亏/减持/解禁）组 ==")
from strategy.event_exclusion import (classify_title, event_reason,          # noqa: E402
                                      apply_event_exclusions, load_event_map)
from strategy.selection_protocol import load_config, apply_hard_exclusions   # noqa: E402

check("A1 预亏命中", classify_title("2026年年度业绩预亏公告") == ["preloss"])
check("A2 减持命中", classify_title("股东拟减持不超过2%股份") == ["reduction"])
check("A3 不减持/未实施/提前终止 不命中",
      classify_title("控股股东承诺不减持") == []
      and classify_title("关于提前终止减持计划暨未实施减持的公告") == [])
check("A4 解禁标题不由 announcement 规则命中（解禁走 lifting 未来窗口）",
      classify_title("限售股解禁上市流通") == [])

check("B1 原因优先级 preloss > reduction",
      event_reason([{"type": "lockup"}, {"type": "reduction"}, {"type": "preloss"}])
      == "EVENT_PRELOSS")
check("B2 无事件 → None", event_reason([]) is None and event_reason(None) is None)

_items = [{"code": "000001.SZ"}, {"code": "000002.SZ"}, {"code": "000003.SZ"}]
_maps = {"000001": [{"type": "preloss"}], "000002": [{"type": "reduction"}]}
_kept, _exc = apply_event_exclusions(_items, "2026-12-04", maps=_maps)
check("C1 preloss/reduction 剔除、干净保留",
      [x["code"] for x in _kept] == ["000003.SZ"] and len(_exc) == 2,
      _exc)
check("C2 排除原因正确",
      {x["code"]: x["reason"] for x in _exc}
      == {"000001.SZ": "EVENT_PRELOSS", "000002.SZ": "EVENT_REDUCTION"})
check("C3 空候选不崩", apply_event_exclusions([], "2026-12-04", maps={}) == ([], []))

_cfg = load_config()
_hx_maps = {"st": set(), "delisted": set(), "beneish": {}, "fake": {},
            "event": {"000001": [{"type": "preloss", "date": "2026-12-03",
                                  "title": "预亏"}]}}
_kept2, _exc2 = apply_hard_exclusions(_items, "2026-12-04", _cfg, maps=_hx_maps)
check("D1 apply_hard_exclusions 集成 EVENT_*",
      [x["code"] for x in _kept2] == ["000002.SZ", "000003.SZ"]
      and _exc2 and _exc2[0]["reason"] == "EVENT_PRELOSS"
      and _exc2[0].get("events"), _exc2)

try:
    _m = load_event_map(["920189", "605060"], "2026-12-04")
    if "920189" in _m and any(h.get("type") == "reduction" for h in _m["920189"]):
        check("E1 真实数据：920189 命中减持", "605060" not in _m, _m.get("920189", [])[:1])
    else:
        skip("E1 真实数据：920189 未命中（数据窗口外/未入库）")
except Exception as e:
    skip("E1 真实数据查询失败", str(e)[:80])

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("F1 本组已登记进 validation/README.md", "test_event_exclusion.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d / SKIP %d" % (len(PASSES), len(FAILS), len(SKIPS)))
sys.exit(0 if not FAILS else 1)
