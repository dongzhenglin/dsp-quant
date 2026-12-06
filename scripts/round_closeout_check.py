# -*- coding: utf-8 -*-
r"""scripts/round_closeout_check.py — ★R119：轮次收尾自检（防 R116/R117 那类「改了没归档 / 报告引用了不存在的文件」）

用法：
    .venv\Scripts\python.exe -B -X utf8 scripts\round_closeout_check.py 118        # 自检 R118
    .venv\Scripts\python.exe -B -X utf8 scripts\round_closeout_check.py 116 117 118

检查项（rc=0 全过；rc=1 有缺）：
  ① `_tmp/audit_rNN/` 四件套齐全（agents_rNN.md / docs_rNN.md / rollback_rNN.md / REPORT.md）
  ② 轮次标记 `RNN` 出现在 docs/改造完成记录_*.md（最近一份）
  ③ 轮次标记出现在 _tmp/rollback/README.md
  ④ 轮次标记出现在 AGENTS.md（滚动窗口，仅最近数轮 ⇒ 缺失不算错，只提示）
"""
import io
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
FILES = ["agents_r%d.md", "docs_r%d.md", "rollback_r%d.md", "REPORT.md"]


def read(p):
    try:
        return io.open(p, encoding="utf-8", errors="ignore").read()
    except Exception:
        return ""


def check_round(n):
    tag = "R%d" % n
    d = BASE / "_tmp" / ("audit_r%d" % n)
    miss = [f % n if "%d" in f else f for f in FILES if not (d / (f % n if "%d" in f else f)).exists()]
    docs = sorted((BASE / "docs").glob("改造完成记录_*.md"))
    in_docs = any(tag in read(p) for p in docs[-2:]) if docs else False
    in_rb = tag in read(BASE / "_tmp" / "rollback" / "README.md")
    in_agents = tag in read(BASE / "AGENTS.md")
    ok = (not miss) and in_docs and in_rb
    print("  %s %s：四件套 %s ｜ 记录 %s ｜ 回退手册 %s ｜ AGENTS.md %s" % (
        "OK " if ok else "XX ", tag,
        "齐全" if not miss else ("缺 " + str(miss)),
        "有" if in_docs else "★缺", "有" if in_rb else "★缺", "有" if in_agents else "（已滚出窗口）"))
    return ok


def main(argv):
    # ★R120：无参数时自动取「最大的 audit_rNN」⇒ 收工时可直接跑（不必记轮号）
    if "--latest" in argv:
        ns = [int(p.name.split("_r")[-1]) for p in (BASE / "_tmp").glob("audit_r*") if p.name.split("_r")[-1].isdigit()]
        argv = [str(max(ns))] if ns else []
    rounds = [int(a) for a in argv if a.isdigit()]
    if not rounds:
        print("用法：round_closeout_check.py <轮号> [轮号...]")
        return 2
    print("== 轮次收尾自检 ==")
    bad = [n for n in rounds if not check_round(n)]
    print("自检 rc=%d（%d 轮，%d 缺）" % (1 if bad else 0, len(rounds), len(bad)))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
