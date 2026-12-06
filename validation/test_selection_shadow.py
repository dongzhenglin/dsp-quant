# -*- coding: utf-8 -*-
r"""validation/test_selection_shadow.py — ★DSH-Select 2.0 影子盘守卫

断言
----
  A 前瞻收益：等权、覆盖不足返回 None、空候选
  B 差异：清单重叠/独有、Top5 重叠
  C 记录：两套计划落盘 + latest + ledger；同日期覆盖
  D 评估：T+1/5/20 行 + summary；无未来数据不崩
  E 状态：快照数/最近 n
  F 本组已登记 validation/README.md

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_selection_shadow.py
"""
import io
import json
import shutil
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== DSH-Select 2.0 影子盘组 ==")
import strategy.selection_shadow as sh                                         # noqa: E402

r = sh.compute_forward(["A", "B"], {"A": 10, "B": 20}, {"A": 11, "B": 22})
check("A1 等权前瞻收益", r is not None and abs(r - 0.10) < 1e-9, r)
check("A2 覆盖不足 → None",
      sh.compute_forward(["A", "B", "C", "D"], {"A": 10}, {"A": 11}, min_cov=0.5) is None)
check("A3 空候选 → None", sh.compute_forward([], {}, {}) is None)

ref = {"codes": ["A", "B", "C"], "top5": [{"code": "A"}, {"code": "B"}]}
buy = {"codes": ["B", "C", "D"], "top5": [{"code": "B"}, {"code": "D"}]}
d = sh.diff_plans(ref, buy)
check("B1 清单差异", d["overlap"] == ["B", "C"] and d["only_reference"] == ["A"]
      and d["only_buy"] == ["D"], d)
check("B2 Top5 差异", d["top5_overlap"] == ["B"] and d["top5_ref_only"] == ["A"]
      and d["top5_buy_only"] == ["D"], d)

_tmp = Path(tempfile.mkdtemp(prefix="sel_shadow_test_"))
_old_dir, _old_ledger, _old_eval = sh.SHADOW_DIR, sh.LEDGER, sh.EVAL_JSON
sh.SHADOW_DIR = _tmp
sh.LEDGER = _tmp / "ledger.jsonl"
sh.EVAL_JSON = _tmp / "evaluation.json"
_old_run = sh._run_plan
sh._run_plan = lambda plan, date=None, capital=200000: {
    "plan": plan, "date": "2026-12-01", "n_hold": 3 if plan == "reference" else 3,
    "codes": ["A", "B", "C"] if plan == "reference" else ["B", "C", "D"],
    "channels": ["c0_turn_low"] * 3, "weights": {"A": 10, "B": 10, "C": 10},
    "top5": [{"code": "A"}, {"code": "B"}] if plan == "reference" else [{"code": "B"}, {"code": "D"}],
    "budget_enforced": plan == "buy", "slots": {}, "excluded_n": 0, "advice": "",
}
snap = sh.record("2026-12-01")
check("C1 快照落盘", (_tmp / "shadow_20261201.json").exists() and (_tmp / "latest.json").exists())
check("C2 差异写入", len(snap["diff"]["overlap"]) == 2 and len(snap["diff"]["top5_overlap"]) == 1,
      snap["diff"])
check("C3 ledger", (_tmp / "ledger.jsonl").exists()
      and len((_tmp / "ledger.jsonl").read_text(encoding="utf-8").strip().splitlines()) == 1)

_old_cal, _old_price, _old_bench = sh._calendar, sh._prices_at, sh._bench_ret
_dates = [f"2026-12-{i:02d}" for i in range(1, 26)]
sh._calendar = lambda: _dates
sh._prices_at = lambda codes, date: {c: 10.0 if date == "2026-12-01" else 11.0 for c in codes}
sh._bench_ret = lambda a, b: 0.01
ev = sh.evaluate()
check("D1 T+1/5/20 三行", len(ev["rows"]) == 3, len(ev["rows"]))
check("D2 summary 均值为 10%", abs(ev["summary"]["1"]["reference"] - 0.10) < 1e-6,
      ev["summary"])
# 末尾日期快照没有未来数据 → 跳过，不崩
_s2 = dict(snap)
_s2["date"] = "2026-12-25"
(_tmp / "shadow_20261225.json").write_text(json.dumps(_s2, ensure_ascii=False), encoding="utf-8")
check("D3 无未来数据不崩（只跳过）", len(sh.evaluate()["rows"]) == 3,
      len(sh.evaluate()["rows"]))

st = sh.status()
check("E1 状态快照数", st["n_snapshots"] == 2 and st["last"] == "20261225", st)

sh._run_plan, sh.SHADOW_DIR, sh.LEDGER = _old_run, _old_dir, _old_ledger
sh.EVAL_JSON = _old_eval
sh._calendar, sh._prices_at, sh._bench_ret = _old_cal, _old_price, _old_bench
shutil.rmtree(_tmp, ignore_errors=True)

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("F1 本组已登记进 validation/README.md", "test_selection_shadow.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)
