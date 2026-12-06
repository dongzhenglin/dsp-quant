# -*- coding: utf-8 -*-
r"""validation/test_strategy_manifest.py — ★2026-11-27 P1-1：策略清单 + 就绪检查

断言
----
  A1 合法 manifest 通过（并校验必填/类型）
  A2 缺字段 / warmup 非整数 ⇒ ValueError
  A3 warmup_bars < lookback_days ⇒ ValueError（预热必须覆盖回看）
  A4 snapshot-only 池：回测起点早于 history_from ⇒ 就绪检查报 universeHistoryUnavailable
  A5 预热缺口：逐票报告（不足 warmup 的票数/名字）
  A6 全就绪 ⇒ Readiness.ok=True，无 issues
  B1 接线：bt_runner 有 manifest 参数且调用 ensure_warmup
  B2 本组已登记进 validation/README.md

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_strategy_manifest.py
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


print("== 2026-11-27 策略清单/就绪组 ==")
from strategy.manifest import validate, Manifest                 # noqa: E402
from strategy import readiness as R                              # noqa: E402

good = {"name": "turn_low", "version": "1.0.0", "universe": "A_SHARE_QFQ",
        "warmup_bars": 120, "lookback_days": 60, "params_schema": {"topn": {"type": "int"}}}
m = validate(good)
check("A1 合法 manifest 通过", isinstance(m, Manifest) and m.warmup_bars == 120, m)

bad = 0
for d in ({**good, "name": ""}, {**good, "warmup_bars": "x"}, {**good, "warmup_bars": 30}):
    try:
        validate(d)
        bad += 1
    except ValueError:
        pass
check("A2/A3 缺字段/类型错/warmup<lookback ⇒ ValueError", bad == 0, "未报错 %d" % bad)

r1 = R.check(m, "2026-01-01", {"snapshot_only": True, "history_from": "2026-06-01"})
r2 = R.check(m, "2026-07-01", {"snapshot_only": True, "history_from": "2026-06-01"})
check("A4 snapshot-only 早于快照日 ⇒ universeHistoryUnavailable",
      (not r1.ok) and any("universeHistoryUnavailable" in x for x in r1.issues)
      and r2.ok is True)

short = R.warmup_shortfalls({"600519.SH": ["2026-01-02"] * 3, "000001.SZ": ["2026-01-02"] * 200},
                            "2026-07-01", 60)
check("A5 预热缺口逐票报告", short == [("600519.SH", 3)], short)

r3 = R.check(m, "2026-07-01", None, {"600519.SH": ["2026-01-02"] * 200})
check("A6 全就绪 ⇒ ok 无 issues", r3.ok is True and r3.issues == [])

src = io.open(BASE / "backtest" / "bt_runner.py", encoding="utf-8").read()
check("B1 接线：bt_runner manifest 参数 + ensure_warmup",
      "manifest=None" in src and "_ensure_warmup" in src and "(closes.index, start" in src)

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("B2 本组已登记进 validation/README.md", "test_strategy_manifest.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)
