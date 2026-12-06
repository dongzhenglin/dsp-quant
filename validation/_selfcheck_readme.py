# -*- coding: utf-8 -*-
"""validation/_selfcheck_readme.py — validation/README.md 自检三查（★R326 固化）

用途：机械校验 `validation/README.md` 的「引用完整性 / 覆盖完整性 / 数字一致性」三项，
把 R325 一次性手工做的检查固化为可一键重跑的工具。

用法：
    python validation/_selfcheck_readme.py

退出码：0 = 三查全过；1 = 有查不合格。

为什么以 `_` 开头：它**不是**套件守卫（不入 `validation/test_*.py` 通配，也不进第九套件），
故意保持"按需运行"（因为它读的是文档、不是产品行为）。
"""
import ast
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
VAL = BASE / "validation"
README = VAL / "README.md"
PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  [OK]   " if ok else "  [XX]   ") + name + (("  [" + str(detail) + "]") if detail else ""), flush=True)


def main():
    if not README.exists():
        print("XX  validation/README.md 不存在"); return 1
    rd = README.read_text(encoding="utf-8")

    print("S1 引用完整性：README 里点名的任何 *.py 都必须真实存在（★R328 扩展：含 `_selfcheck_readme.py` 自身）")
    refs = sorted(set(re.findall(r"`([A-Za-z0-9_]+\.py)`", rd)))
    # ★R719：README 里合法地会点名 **仓内其它目录** 的脚本（`scripts/build_update.py`、`dev_auto.py`、
    #   `scripts/ensure_harness.py`、`data/task_launch.py`、`tools/keep_awake.py` …）—— 判"存在"
    #   必须在「validation/ / 仓库根 / scripts/ / data/ / tools/」几处解析，否则这些条目**永远**假红
    #   （是检查器自己的判据 bug，不是文档错）。判据强度不变：文件名写错照样红。
    _DIRS = (VAL, BASE, BASE / "scripts", BASE / "data", BASE / "tools")
    miss = [f for f in refs if not any((d / f).exists() for d in _DIRS)]
    check("S1a 引用的脚本全部存在（引用 %d 个）" % len(refs), not miss, ("缺失 " + str(miss[:3])) if miss else "")

    print("S2 覆盖完整性：含耗时声明的脚本必须出现在 README")
    heavy = []
    for p in sorted(VAL.glob("test_*.py")):
        head = p.read_text(encoding="utf-8", errors="replace")[:1200]
        if re.search(r"\d+\s*(?:分钟|小时)", head):
            heavy.append(p.name)
    uncov = [f for f in heavy if f not in rd]
    check("S2a 重型脚本全覆盖（检出 %d 个）" % len(heavy), not uncov, ("未覆盖 " + str(uncov[:3])) if uncov else "")

    print("S3 数字一致性：README 声明的套件条数 == AST 实测 SUITES 长度")
    src = (VAL / "test_stress_suites.py").read_text(encoding="utf-8-sig")
    cnt = None
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Assign):
            for tg in node.targets:
                if isinstance(tg, ast.Name) and tg.id == "SUITES":
                    cnt = len(node.value.elts)
    m = re.search(r"套件实际 (\d+) 条", rd)
    check("S3a 条数一致（AST %s vs README %s）" % (cnt, m.group(1) if m else "无"),
          bool(m) and int(m.group(1)) == cnt)

    print("=" * 66)
    print("自检三查：PASS %d / FAIL %d" % (len(PASSES), len(FAILS)), flush=True)
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())