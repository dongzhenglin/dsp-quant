# -*- coding: utf-8 -*-
r"""validation/test_boundary_toc_count.py — ★R67 组：数据边界文件的**自述计数**必须与目录一致

为什么有这一组（R67 实测）
--------------------------
AGENTS.md 规定「新增边界写进 docs/数据边界全量明细.md，并在其 §0 目录加一行」。
该文件 §0 有一句自述「共 **N** 个顶层条目」，而这个 N **历史上漂过**（文件自己留了就地更正记录：原写 35 → 41 → 52）。
R67 实测当前状态：自述 **52** ／ 目录表 **52** 行 ／ 编号 1..52 **无缺号、无重复、无越界** ⇒ 干净。
本组把这份「自述 == 目录」的一致性钉住（下一次加条目忘了改数字，会立刻报红）。

断言：
  A1 反证：合成「自述 3 条、表里 2 行」必须被检出
  B1 自述计数 == 目录表行数（52 == 52）
  B2 编号 1..N 无缺号 / 无重复 / 无越界
  B3 该文件被 AGENTS.md 引用（可达性）

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_boundary_toc_count.py
"""
import io
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def parse(text):
    m = re.search(r"共\s*\*\*(\d+)\*\*\s*个顶层条目", text)
    declared = int(m.group(1)) if m else None
    nums = [int(x) for x in re.findall(r"^\|\s*(\d+)\s*\|", text, re.M)]
    return declared, nums


print("== R67 组：数据边界 §0 自述计数 ==")
print("-- A 反证 --")
_d, _n = parse("共 **3** 个顶层条目\n| 1 | a |\n| 2 | b |")
check("A1 合成「自述 3、表里 2 行」必须被检出", _d == 3 and len(_n) == 2 and _d != len(_n))

F = BASE / "docs" / "数据边界全量明细.md"
TXT = io.open(F, encoding="utf-8-sig", errors="ignore").read() if F.exists() else ""
DEC, NUMS = parse(TXT)
check("B1 自述计数 == 目录表行数", DEC is not None and DEC == len(NUMS),
      "自述=%s 目录行=%s" % (DEC, len(NUMS)))
_missing = [i for i in range(1, (DEC or 0) + 1) if i not in NUMS]
_dups = sorted({i for i in NUMS if NUMS.count(i) > 1})
_over = [i for i in NUMS if DEC and i > DEC]
check("B2 编号 1..N 无缺号 / 无重复 / 无越界", not (_missing or _dups or _over),
      "缺号=%s 重复=%s 越界=%s" % (_missing[:5], _dups[:5], _over[:5]))
_ag = io.open(BASE / "AGENTS.md", encoding="utf-8-sig", errors="ignore").read()
check("B3 该文件被 AGENTS.md 引用（可达性）", "数据边界全量明细.md" in _ag)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)