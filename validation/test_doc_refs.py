# -*- coding: utf-8 -*-
r"""validation/test_doc_refs.py — ★R68 组：文档里的 docs/*.md 引用不得**悬空**（缺失必须显式标注）

为什么有这一组（R68 实测）
--------------------------
docs/数据边界全量明细.md 里引用了 **26** 个 docs/*.md，其中 **3 个悬空**：
  docs/20_eastmoney_spider整合_20261004.md、docs/22_levistock整合_20261004.md、docs/23_AxData整合_20261004.md
⇒ 边界条目写着「详见 …,」但**那份文档根本不存在** ⇒ 该边界的证据**取不回来**（比孤儿文档更糟：孤儿至少还在）。
★修法（不臆造内容）：把引用**就地标注**为「★R68：该文档缺失」——缺失可见、可追；本组再把它钉住。

断言：
  A1 反证：合成「引用不存在且未标注」必须被检出
  A2 反证：合成「引用不存在但已标注」必须判绿
  B1 数据边界文件里的 docs/*.md 引用：**存在** 或 **已标注缺失**（不含 *、YYYYMMDD 这类占位）
  B2 普查非空（引用数 > 10，否则说明正则坏了）

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_doc_refs.py
"""
import io
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
PASSES, FAILS = [], []
MARK = "★R68：该文档"
PAT = re.compile(r"docs/([^\s()|`\"'<>]+\.md)")


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def bad_refs(text):
    """返回 (悬空且未标注) 的引用名列表"""
    out = []
    for m in PAT.finditer(text):
        name = m.group(1)
        if "*" in name or "YYYY" in name or "NN" in name:
            continue                                  # 占位/通配不算
        tail = text[m.end():m.end() + 40]
        if (BASE / "docs" / name).exists() or MARK in tail:
            continue
        out.append(name)
    return sorted(set(out))


print("== R68 组：docs 引用不得悬空 ==")
print("-- A 反证 --")
check("A1 合成「悬空且未标注」必须被检出", bad_refs("见 docs/不存在.md 。") == ["不存在.md"])
check("A2 ★反证：悬空但已标注 ⇒ 判绿", bad_refs("见 docs/不存在.md（★R68：该文档缺失）") == [])

F = BASE / "docs" / "数据边界全量明细.md"
TXT = io.open(F, encoding="utf-8-sig", errors="ignore").read()
_all = sorted({m.group(1) for m in PAT.finditer(TXT)})
_bad = bad_refs(TXT)
check("B1 边界文件里的 docs/*.md 引用：存在 或 已标注缺失", not _bad,
      "引用 %d 个；悬空未标注=%s" % (len(_all), _bad if _bad else "无"))
check("B2 普查非空（引用 > 10，否则正则坏了）", len(_all) > 10, len(_all))

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)