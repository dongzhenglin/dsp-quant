# -*- coding: utf-8 -*-
r"""validation/test_schema_conformance.py — ★R77 组：字段规范（单一事实来源）的**可执行契约**（快版）

为什么有这一组（R77 实测）
--------------------------
`config/data_schema.yaml` 被声明为「字段统一**单一事实来源**」（执行层 `data/schema_registry.py`），
但这条声明此前**没有守卫**。R77 全量实测：`--validate` ⇒ **待处理 364 个文件、违规文件 0/364**（**142.7 秒**）⇒ 契约成立。

★**为什么不把全量塞进固定回归**：单是 `--list` 就要 >60 秒（`load_schema()` 会顺带建 code_map 读 bars.db），
`--validate` 更是 143 秒 —— 塞进第九套件会把它从 ~52 秒拖到 3 分钟以上。
⇒ 本组只做**进程内**契约检查（毫秒级，无 IO/无 DB），**全量扫描仍走手工命令**（见文件末）。

断言：
  A1 反证：合成「缺 required 列」⇒ `validate()` 必须报违规（判据有判别力）
  A1b 反证：合规样本 ⇒ **不**报违规（判据不过严）
  B1 规范文件形状：有 version / ≥3 个 schema / ≥4 条路径绑定
  B2 文档仍写着「0 违规」（声明与检查挂钩）

★全量命令（建议每周或大改后跑一次）：
    .venv\Scripts\python.exe -B -X utf8 data\schema_registry.py --validate      # 143 秒，应 0 违规
用法：.venv\Scripts\python.exe -B -X utf8 validation\test_schema_conformance.py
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


print("== R77 组：字段规范可执行契约（快版）==")
print("-- A 反证（进程内，毫秒级）--")
try:
    import pandas as pd
    from data.schema_registry import load_schema, validate
    _spec = load_schema()
    _sch = (_spec.get("schemas") or {}).get("minute_factors") or {}
    _good = pd.DataFrame({"date": ["2026-09-30"], "code": ["000001.SZ"]})
    _bad = pd.DataFrame({"date": ["2026-09-30"]})
    _vbad = validate(_bad, _sch, _spec)
    check("A1 ★反证：合成「缺 required 列」必须被判违规", bool(_vbad), str(_vbad)[:90])
    check("A1b ★反证：合规样本必须不判违规（判据不过严）", not validate(_good, _sch, _spec))
except Exception as e:
    check("A1 ★反证：合成「缺 required 列」必须被判违规", False, str(e)[:110])
    check("A1b ★反证：合规样本必须不判违规（判据不过严）", False, "上一条已失败")

print("-- B 契约形状 --")
try:
    _n_sch = len(_spec.get("schemas") or {})
    _paths = _spec.get("paths") or {}
    _n_bind = sum(len(v) if isinstance(v, list) else 1 for v in _paths.values()) if isinstance(_paths, dict) else len(_paths)
    check("B1 规范文件形状：version / ≥3 schema / ≥4 绑定",
          bool(_spec.get("version")) and _n_sch >= 3 and _n_bind >= 4,
          "version=%s schema=%d 绑定=%d" % (_spec.get("version"), _n_sch, _n_bind))
except Exception as e:
    check("B1 规范文件形状：version / ≥3 schema / ≥4 绑定", False, str(e)[:110])
_doc = io.open(BASE / "docs" / "数据修复作业_20261003.md", encoding="utf-8-sig", errors="ignore").read()
check("B2 文档仍写着「0 违规」（声明与检查挂钩）", "0 违规" in _doc)

print()
print("★全量基线与命令：R77 实测 2026-10-08 —— 待处理 364 个文件 / 违规文件 0/364（142.7 秒）")
print("  .venv\\Scripts\\python.exe -B -X utf8 data\\schema_registry.py --validate")
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)