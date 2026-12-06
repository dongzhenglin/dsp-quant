# -*- coding: utf-8 -*-
r"""validation/test_config_template_coverage.py — ★R66 组：config/ 下的配置必须有 .example 模板

为什么有这一组（R66 实测）
--------------------------
AGENTS.md 铁律 #3：「**配置模板**：新增配置一律同时提供 `.example` 模板（开源包要求）」。
实测 config/ 下 22 个 .yaml/.json：19 有模板，**3 个缺** —— 逐条甄别后：
  · config/data_schema.yaml                        ⇒ **真缺**（字段单一事实来源，需模板）⇒ R66 已补 .example
  · config/factor_pool_curated.json                ⇒ 由 factor_health_check.py --apply **生成**的产物（非手写配置）
  · config/factor_retire_rollback_20260915_212244.json ⇒ 一次性**回滚快照**（ts/reason 头，非配置）
⇒ 后两条不是「配置」，进下方显式登记表（带理由）。

断言：
  A1 反证：合成「有配置无模板」必须被检出
  B1 config/*.yaml|*.json 每个都有 .example 模板，**除非**在登记表里
  B2 ★防漂移：data_schema.yaml 与它的 .example **顶层键一致**
  B3 ★反证：登记表里不得有「已经不需要」的条目（条目必须真的存在且真的没有模板）

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_config_template_coverage.py
"""
import io
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def has_template(p):
    return any(x.exists() for x in (p.with_name(p.name + ".example"),
                                    p.with_suffix(".example" + p.suffix),
                                    p.with_suffix(".example")))


# ★登记表：**不是配置**因而无需模板的文件（每条带理由）
NOT_CONFIG = {
    "config/factor_pool_curated.json": "由 factor_health_check.py --apply 落盘的**产物**（非手写配置）",
    "config/factor_retire_rollback_20260915_212244.json": "一次性**回滚快照**（ts/reason 头）",
    # ★2026-12-06（quantlab 轮补登）：两份都是**脚本自动生成**的产物，手改会被下次生成覆盖，
    #   给它们配 `.example` 反而误导用户去编辑 ⇒ 按「非配置」登记。
    "config/factor_rules.yaml": "由 data/factor_audit.py **自动生成**（首行注释即写明「自动生成」）",
    "config/tasks_auto.yaml": "由 data/autofill.py gen_tasks **自动生成**的计划任务草案（需管理员并入 tasks.yaml）",
}

print("== R66 组：config 模板覆盖 ==")
print("-- A 反证 --")
check("A1 合成「有配置无模板」必须被检出", (not has_template(BASE / "config" / "不存在的.yaml")) is True)

files = sorted((BASE / "config").glob("*.yaml")) + sorted((BASE / "config").glob("*.yml")) \
    + sorted((BASE / "config").glob("*.json"))
_miss = [str(p.relative_to(BASE)).replace("\\", "/") for p in files
         if ".example" not in p.name and not p.name.startswith("~")]
_miss = [m for m in _miss if not has_template(BASE / m)]
_unreg = [m for m in _miss if m not in NOT_CONFIG]
check("B1 config/*.yaml|*.json 每个都有 .example 模板（除非已登记为非配置）", not _unreg,
      "配置 %d 个；未登记缺模板=%s" % (len(files), _unreg if _unreg else "无"))

import yaml  # noqa: E402
_real = BASE / "config" / "data_schema.yaml"
_ex = BASE / "config" / "data_schema.yaml.example"
if _real.exists() and _ex.exists():
    _k1 = set((yaml.safe_load(io.open(_real, encoding="utf-8-sig").read()) or {}).keys())
    _k2 = set((yaml.safe_load(io.open(_ex, encoding="utf-8-sig").read()) or {}).keys())
    check("B2 ★防漂移：data_schema.yaml 与 .example **顶层键一致**", _k1 == _k2,
          "仅真文件=%s 仅模板=%s" % (sorted(_k1 - _k2), sorted(_k2 - _k1)))
else:
    check("B2 ★防漂移：data_schema.yaml 与 .example 顶层键一致", False, "缺文件")

_stale = [k for k in NOT_CONFIG
          if (BASE / k).exists() and has_template(BASE / k) or not (BASE / k).exists()]
check("B3 ★反证：登记表里没有「已经不需要」的条目", not _stale,
      "问题条目=%s" % (_stale if _stale else "无"))

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)