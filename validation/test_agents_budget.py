# -*- coding: utf-8 -*-
r"""validation/test_agents_budget.py — ★R663：`AGENTS.md` 的**体积与结构预算**（防静默截断）

为什么有这一组（R662 实测）
--------------------------
`AGENTS.md` 是本仓的「工作区规则」，由 HARNESS 的 agent-instructions **整文件载入**，
而载入有 **65,536 字节**上限：超了会**静默截断**（尾部整段"消失"，且没有任何报错）。
本仓历史上已经踩过一次 —— 当时的处置是把 70.1 KB 的「数据边界」明细整体迁到
`docs/数据边界全量明细.md`（见 AGENTS.md 里那段"结构变更"说明）。

R662 压缩指针时实测：**57,694 B**，距上限只剩 **7.8 KB**，而"最近一次改造记录"是**累加式**
一段话（单行已 3,026 字符）⇒ 再写几轮就会撞线，**而撞线时尾部"数据边界/工作方式"会静默消失**。

判据：
  A1 反证：合成 70,000 B 文本必须判超限；合成 50,000 B 判通过
  A2 反证：合成单行 4,000 字符的指针必须被判「过长」
  B1 `AGENTS.md` 字节数 < `MAX_BYTES`（60,000，留 5.5 KB 余量）
  B2 「最近一次改造记录」**单行** ≤ `MAX_POINTER_CHARS`（3,500）—— 防单行无限累积
  B3 **尾部完整**：必须同时含 `## 数据边界` 与 `## 工作方式` 两个章节标题（截断会把它们吃掉）
  B4 出声：打印当前字节数 / 余量 / 指针行长度

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_agents_budget.py
"""
import io
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
AGENTS = BASE / "AGENTS.md"
HARNESS_CAP = 65536
MAX_BYTES = 60000
MAX_POINTER_CHARS = 3500
TAIL_SECTIONS = ("## 数据边界", "## 工作方式")

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def budget_problem(text, max_bytes=MAX_BYTES, max_pointer=MAX_POINTER_CHARS):
    """纯函数：返回问题列表（空 = 合规）。"""
    out = []
    n = len((text or "").encode("utf-8"))
    if n >= max_bytes:
        out.append("体积 %d B ≥ 预算 %d B" % (n, max_bytes))
    for line in (text or "").splitlines():
        if line.startswith("★**最近一次改造记录**") and len(line) > max_pointer:
            out.append("指针行 %d 字符 > %d" % (len(line), max_pointer))
    return out


print("== R663 组：AGENTS.md 体积与结构预算 ==")
print("-- A 反证 --")
check("A1 ★反证：70,000 B 必须判超限、50,000 B 必须判通过",
      bool(budget_problem("x" * 70000)) and budget_problem("x" * 50000) == [])
check("A2 ★反证：单行 4,000 字符的指针必须被判过长",
      bool(budget_problem("★**最近一次改造记录**" + "y" * 4000)))

print("-- B 实测 --")
if not AGENTS.exists():
    check("B0 AGENTS.md 存在", False, "文件缺失")
else:
    txt = io.open(AGENTS, encoding="utf-8").read()
    n_bytes = len(txt.encode("utf-8"))
    _pr = budget_problem(txt)
    check("B1 体积 < %d B（HARNESS 上限 %d B）" % (MAX_BYTES, HARNESS_CAP), n_bytes < MAX_BYTES,
          "实测 %d B（上限的 %.1f%%，余量 %d B）" % (n_bytes, n_bytes * 100.0 / HARNESS_CAP,
                                                MAX_BYTES - n_bytes))
    _ptr = [l for l in txt.splitlines() if l.startswith("★**最近一次改造记录**")]
    _plen = len(_ptr[0]) if _ptr else 0
    check("B2 指针单行 ≤ %d 字符（防单行累积）" % MAX_POINTER_CHARS, _plen <= MAX_POINTER_CHARS,
          "实测 %d 字符" % _plen)
    _missing = [h for h in TAIL_SECTIONS if h not in txt]
    check("B3 尾部完整（含 %s）" % " / ".join(TAIL_SECTIONS), not _missing,
          "缺：%s" % (_missing if _missing else "无"))
    check("B4 预算判定与实测一致", not _pr, "问题：%s" % (_pr if _pr else "无"))
    print("  ℹ️ 当前 %d B / 预算 %d B（余 %d B）｜指针 %d 字符 ｜ 行数 %d"
          % (n_bytes, MAX_BYTES, MAX_BYTES - n_bytes, _plen, len(txt.splitlines())))

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
for f in FAILS:
    print("   XX " + f)
sys.exit(1 if FAILS else 0)
