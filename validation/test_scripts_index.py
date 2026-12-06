# -*- coding: utf-8 -*-
r"""validation/test_scripts_index.py — scripts/README.md 总表新鲜度（R268 建）。

背景：R267 建 `scripts/README.md`（42 个脚本的总表，含"是否被文档引用"）⇒ 本守卫把"表 == 实际"钉住。

判据：
  · A0 纯函数反证：same_set 相等判是 / 少一个判否 / 多一个判否；
  · B1 scripts/ 下有 *.py；
  · B2 scripts/README.md 存在；
  · B3 表中列出的脚本集合 == 实际 scripts/*.py 集合（★双向）。

运行：& .\.venv\Scripts\python.exe -B -X utf8 validation\test_scripts_index.py
r"""
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
SD = BASE / "scripts"
RM = SD / "README.md"
PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def same_set(a, b):
    r"""纯函数：两个名字集合是否完全相等。"""
    try:
        return set(a) == set(b)
    except Exception:
        return False


def listed_names(text):
    r"""从表里抽取 `名.py`（★只认表格行首列）。"""
    out = []
    for line in text.splitlines():
        m = re.match(r"^\|\s*`([^`]+\.py)`\s*\|", line)
        if m:
            out.append(m.group(1))
    return out


def main():
    print("== A0 组：判据自检 ==")
    check("A0.1 反证：相等必须判是", same_set(["a.py"], ["a.py"]) is True)
    check("A0.2 反证：少一个必须判否", same_set(["a.py"], ["a.py", "b.py"]) is False)
    check("A0.3 反证：多一个必须判否", same_set(["a.py", "b.py"], ["a.py"]) is False)
    print("== B 组：总表 ==")
    if not SD.is_dir():
        print("  !! scripts/ 不存在 ⇒ 仅 A0 有效（★跳过不等于验证）")
        print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
        return 1 if FAILS else 0
    pys = sorted(p.name for p in SD.glob("*.py"))
    check("B1 scripts/ 下有 *.py", len(pys) > 0, "%d 个" % len(pys))
    check("B2 scripts/README.md 存在", RM.exists())
    listed = listed_names(RM.read_text(encoding="utf-8", errors="ignore")) if RM.exists() else []
    check("B3 总表与实际 *.py 完全一致（★新鲜度）", same_set(listed, pys),
          ("表 %d / 实际 %d ｜ 表缺=%s 表多=%s" % (len(listed), len(pys),
            sorted(set(pys) - set(listed))[:4], sorted(set(listed) - set(pys))[:4])))
    print()
    print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
    for f in FAILS:
        print("  - " + f)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())