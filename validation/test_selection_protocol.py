# -*- coding: utf-8 -*-
r"""validation/test_selection_protocol.py — ★DSH-Select 2.0 选择协议守卫

断言
----
  A 配置：默认 active / 缺失文件 DEFAULT 兜底 / half 可禁止选股
  B Regime：cash 0 / 0.5 / 1.0 / None 四档
  C 持有缓冲：保留 band 内、掉出 band、补足 top_n、band<top_n 自动抬升、明细
  D 通道预算：来源映射、总和≤1、缺席通道重分配、全通道合计
  E 硬排除：ST / Beneish HIGH / 假信号 BLOCK / WARN 保留 / 空候选
  F C0 参考候选可读（无文件也不崩）
  G 本组已登记 validation/README.md

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_selection_protocol.py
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


print("== DSH-Select 2.0 选择协议组 ==")
from strategy.selection_protocol import (                                    # noqa: E402
    load_config, regime_policy, hold_band_select, hold_band_detail,
    channel_of_source, channel_budgets, apply_hard_exclusions, load_turn_low_candidates,
)
from strategy.selection_allocator import (                                   # noqa: E402
    channel_slots, allocate_weights, select_top_n,
)

cfg = load_config()
check("A1 默认配置 active + half 可勾选",
      cfg.get("mode") == "active" and bool(cfg["regime"]["allow_selection_in_half"]), cfg.get("mode"))

cfg_missing = load_config(BASE / "config" / "__no_such_selection__.yaml")
check("A2 缺失配置 → DEFAULT 兜底",
      cfg_missing["hold_band"]["band"] == 35 and cfg_missing["mode"] == "active")

cfg_no_half = load_config()
cfg_no_half["regime"]["allow_selection_in_half"] = False
check("A3 half 可配置为禁止选股", not regime_policy(0.5, cfg_no_half)["allow_select"])

p0 = regime_policy(0.0, cfg)
check("B1 cash=0 → 满仓照选", p0["allow_select"] and abs(p0["position_scale"] - 1.0) < 1e-9,
      p0)
p5 = regime_policy(0.5, cfg)
check("B2 cash=0.5 → half 照选、权重 50%",
      p5["allow_select"] and abs(p5["position_scale"] - 0.5) < 1e-9, p5)
p1 = regime_policy(1.0, cfg)
check("B3 cash=1.0 → 停选、仓位 0", (not p1["allow_select"]) and p1["position_scale"] == 0, p1)
pn = regime_policy(None, cfg)
check("B4 cash=None → 满仓（离线/回测）", pn["allow_select"] and pn["position_scale"] == 1.0, pn)

ranked = [f"{i:06d}.SZ" for i in range(1, 61)]
prev = ["000030.SZ", "000040.SZ"]
sel = hold_band_select(ranked, prev, top_n=20, band=35)
check("C1 缓冲保留 band 内、剔除 band 外",
      "000030.SZ" in sel and "000040.SZ" not in sel, sel[:6])
check("C2 缓冲补足 top_n", len(sel) == 20 and "000001.SZ" in sel, len(sel))
sel2 = hold_band_select(ranked, [], top_n=20, band=10)
check("C3 band<top_n 自动抬到 top_n", len(sel2) == 20, len(sel2))
det = hold_band_detail(ranked, prev, top_n=20, band=35)
check("C4 明细 kept/dropped 正确",
      det["kept"] == ["000030.SZ"] and det["dropped"] == ["000040.SZ"], det)

check("D1 来源 → 通道映射",
      channel_of_source("pitch_long") == "c3_pitch"
      and channel_of_source("turn_low") == "c0_turn_low"
      and channel_of_source("machine_pool") == "c1_orthogonal")
b = channel_budgets(cfg, ["c1_orthogonal", "c3_pitch"])
check("D2 预算总和 ≤1", sum(b.values()) <= 1.0 + 1e-9, b)
check("D3 缺席通道预算重分配", b["c3_pitch"] > 0.2, b)
b2 = channel_budgets(cfg, None)
check("D4 全通道合计 = 0.95（C2=0/C4 关）", abs(sum(b2.values()) - 0.95) < 1e-6, b2)

items = [{"code": "000001.SZ"}, {"code": "000002.SZ"}, {"code": "600000.SH"}]
maps = {"st": {"000001"}, "delisted": set(),
        "beneish": {"000002": {"level": "HIGH"}}, "fake": {}}
kept, exc = apply_hard_exclusions(items, "2026-12-04", cfg, maps=maps)
check("E1 ST + Beneish HIGH 排除",
      [x["code"] for x in kept] == ["600000.SH"] and len(exc) == 2, exc)
maps2 = {"st": set(), "delisted": set(), "beneish": {},
         "fake": {"600000.SH": {"level": "BLOCK"}}}
kept2, exc2 = apply_hard_exclusions([{"code": "600000.SH"}], "2026-12-04", cfg, maps=maps2)
check("E2 假信号 BLOCK 排除",
      not kept2 and exc2 and exc2[0]["reason"] == "FAKE_SIGNAL_BLOCK", exc2)
maps3 = {"st": set(), "delisted": set(), "beneish": {},
         "fake": {"600000.SH": {"level": "WARN"}}}
kept3, _ = apply_hard_exclusions([{"code": "600000.SH"}], "2026-12-04", cfg, maps=maps3)
check("E3 假信号 WARN 保留", len(kept3) == 1)
kept4, exc4 = apply_hard_exclusions([], "2026-12-04", cfg, maps={})
check("E4 空候选不崩", kept4 == [] and exc4 == [])

tl = load_turn_low_candidates(5, "2026-12-03")
check("F1 C0 参考候选（≤5 只，可空）", isinstance(tl, list) and len(tl) <= 5, len(tl))

s20 = channel_slots(cfg, 20)
s5 = channel_slots(cfg, 5)
check("H1 Top20 槽位 14/3/3",
      s20 == {"c0_turn_low": 14, "c1_orthogonal": 3, "c3_pitch": 3}, s20)
check("H2 Top5 槽位 3/1/1",
      s5 == {"c0_turn_low": 3, "c1_orthogonal": 1, "c3_pitch": 1}, s5)
check("H3 槽位合计 ≤ max 且 C3 ≤ 3",
      sum(s20.values()) <= 20 and s20["c3_pitch"] <= 3
      and sum(s5.values()) <= 5, s5)

_items = ([{"code": f"C0{i}", "channel": "c0_turn_low", "score": 100 - i,
            "industry": "X"} for i in range(4)]
          + [{"code": "C10", "channel": "c1_orthogonal", "score": 90, "industry": "Y"},
             {"code": "C11", "channel": "c1_orthogonal", "score": 80, "industry": "Y"}]
          + [{"code": "C30", "channel": "c3_pitch", "score": 95, "industry": "Z"}])
_w = allocate_weights(_items, cfg, invest=0.5)
check("H4 预算权重合计 ≈ invest、C0 总权重 > C1",
      abs(sum(_w.values()) - 0.5) < 2e-3
      and sum(_w[c] for c in ("C00", "C01", "C02", "C03")) > _w["C10"],
      {k: round(v, 4) for k, v in _w.items()})
_w2 = allocate_weights([{"code": "E0", "channel": "c2_event_exclusion", "score": 1},
                        {"code": "C00", "channel": "c0_turn_low", "score": 1}], cfg, 0.5)
check("H4b 预算 0 的通道不占权重",
      abs(_w2.get("E0", 0)) < 1e-12 and _w2.get("C00", 0) <= 0.1001, _w2)
_top = select_top_n(_items, 5, cfg)
_inds = [x.get("industry") for x in _top]
check("H5 Top5 槽位 3/1/1 + 行业上限 ≤2",
      len(_top) == 5
      and sum(1 for x in _top if x["channel"] == "c0_turn_low") >= 1
      and max([_inds.count(i) for i in set(_inds)] or [0]) <= 2,
      [(x["code"], x["channel"], x.get("industry")) for x in _top])
check("H6 空候选 → []", select_top_n([], 5, cfg) == [])

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("G1 本组已登记进 validation/README.md", "test_selection_protocol.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)
