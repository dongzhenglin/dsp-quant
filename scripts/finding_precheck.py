# -*- coding: utf-8 -*-
r"""scripts/finding_precheck.py — ★R130：「动手前先检索」（R129 纪律的落地工具）

用法：
    .venv\Scripts\python.exe -B -X utf8 scripts\finding_precheck.py 关键词 [关键词2 ...]

做什么：把关键词在**已有登记**里找一遍（docs/ + 数据源软件/config/ + 回退手册），
        按文件汇总命中行（file:line）⇒ **在声称「新发现」之前先看别人写过没有**。

为什么（R129 实测教训）：R127 把 `hot_rank_hithink_history` 的日历日 `as_of` 当成「新发现/风险」，
而 `docs/数据源补全_hithink_20261004.md` **§6.3** 早在 4 天前就登记为「`as_of` 唯一豁免」并给了硬理由
（按交易日派生会让 PK 撞车**静默丢行**）⇒ ★**检索一次就能避免把设计决定误报成缺陷**。

退出码：0 = 有命中（先读它们）；1 = 无命中（可以往下做「新发现」的验证）。
"""
import io
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
SR = BASE.parent / "数据源软件"
ROOTS = [BASE / "docs", SR / "config", BASE / "_tmp" / "rollback", BASE / "AGENTS.md", BASE / "validation"]  # ★R149：+守卫目录


def files():
    for r in ROOTS:
        if r.is_file():
            yield r
        elif r.is_dir():
            for ext in ("*.md", "*.yaml", "*.py"):   # ★R149：守卫是 .py
                for p in r.rglob(ext):
                    yield p


def main(argv):
    if not argv:
        print(__doc__)
        return 2
    hits = {}
    for p in files():
        try:
            lines = io.open(p, encoding="utf-8-sig", errors="ignore").read().splitlines()
        except Exception:
            continue
        for i, l in enumerate(lines):
            if all(k in l for k in argv):
                hits.setdefault(str(p.relative_to(BASE.parent)), []).append((i + 1, l.strip()[:150]))
    print("== 检索先行：%s ==" % " + ".join(argv))
    if not hits:
        print("  未见登记 ⇒ 可以往下做验证（但仍需给复算命令与实测数字）")
        return 1
    for f in sorted(hits, key=lambda k: -len(hits[k])):
        print("  %s（%d 处）" % (f, len(hits[f])))
        for n, t in hits[f][:3]:
            print("     :%d  %s" % (n, t))
    print("  ⇒ ★先读上面这些再动手（R129：豁免 ≠ 风险）")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))