# -*- coding: utf-8 -*-
r"""scripts/round_slot.py — ★R162：轮次编号「占用检查」（并行会话共用编号时防撞车）

用法：
    .venv\Scripts\python.exe -B -X utf8 scripts\round_slot.py          # 列最近占用 + 下一个空闲编号
    .venv\Scripts\python.exe -B -X utf8 scripts\round_slot.py 162      # 检查 162：rc=0 空闲 / rc=1 已被占用

为什么（R161 撞车实录）：并行会话可能用**同一个 R 编号**（R160 被另一行动者占用）⇒
★**归档前先跑一次**：谁占了、内容是什么（读四件套首行摘要），再决定用哪个编号。
"""
import io
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
FILES = ("agents_r%d.md", "docs_r%d.md", "rollback_r%d.md", "REPORT.md")


def rounds():
    out = []
    for p in (BASE / "_tmp").glob("audit_r*"):
        m = re.fullmatch(r"audit_r(\d+)", p.name)
        if m and p.is_dir():
            out.append(int(m.group(1)))
    return sorted(out)


def occupied(n):
    d = BASE / "_tmp" / ("audit_r%d" % n)
    if not d.is_dir():
        return []
    return [f % n if "%d" in f else f for f in FILES if (d / (f % n if "%d" in f else f)).exists()]


def head(n, name):
    p = BASE / "_tmp" / ("audit_r%d" % n) / name
    if not p.exists():
        return ""
    try:
        for l in io.open(p, encoding="utf-8-sig", errors="ignore").read().splitlines():
            l = l.strip()
            if l and not l.startswith("---"):
                return l[:110]
    except Exception:
        return ""
    return ""


def main(argv):
    rs = rounds()
    nxt = (max(rs) + 1) if rs else 1
    if argv and argv[0].isdigit():
        n = int(argv[0])
        occ = occupied(n)
        if occ:
            print("★R%d 已被占用（%d 个文件）：%s" % (n, len(occ), occ))
            print("   首行：" + head(n, "REPORT.md"))
            return 1
        print("R%d 空闲（可用）｜当前最大编号 = R%d" % (n, max(rs) if rs else 0))
        return 0
    print("审计目录 = %d 个（R%d ~ R%d）｜★下一个空闲编号 = R%d" % (len(rs), rs[0], rs[-1], nxt))
    for n in rs[-3:]:
        print("   R%-4d 文件 %d 个 ｜ %s" % (n, len(occupied(n)), head(n, "REPORT.md")))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))