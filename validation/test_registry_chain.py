# -*- coding: utf-8 -*-
r"""validation/test_registry_chain.py — 「入口链」完整性（R276 建，固化 R275 的六判据）。

背景：三份总表（scripts / config / validation 的 README）必须能**从唯一自动加载的文件**
  （AGENTS.md）或文档总索引（docs/README.md）**直达**，否则"总表存在但没人找得到"。

判据：
  · A0 纯函数反证：has_path 命中判是 / 不含判否 / 空文本判否；
  · B1~B3 三个目标文件存在；
  · B4 第 1 跳：AGENTS.md 直接含三者路径（或正斜杠写法）；
  · B5 第 2 跳：docs/README.md 含 `../<路径>` 相对写法。

运行：& .\.venv\Scripts\python.exe -B -X utf8 validation\test_registry_chain.py
r"""
import ast
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
AGENTS = BASE / "AGENTS.md"
DOCS_RM = BASE / "docs" / "README.md"
TARGETS = ["scripts/README.md", "config/README.md", "validation/README.md"]
PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def has_path(text, path):
    r"""文本中是否出现该路径（接受 Windows 反斜杠与 posix 正斜杠两种写法）。"""
    try:
        t = str(text)
        return (path in t) or (path.replace("/", chr(92)) in t)
    except Exception:
        return False


def read(p):
    try:
        return p.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return ""


def main():
    print("== A0 组：判据自检 ==")
    check("A0.1 反证：命中必须判是", has_path("见 scripts/README.md 一节", "scripts/README.md") is True)
    check("A0.2 反证：不含必须判否", has_path("无关文本", "scripts/README.md") is False)
    check("A0.3 反证：空文本必须判否", has_path("", "scripts/README.md") is False)
    print("== B 组：入口链 ==")
    a, d = read(AGENTS), read(DOCS_RM)
    for t in TARGETS:
        check("B1 存在：" + t, (BASE / t).exists())
    hit1 = [t for t in TARGETS if has_path(a, t)]
    check("B4 第 1 跳：AGENTS.md 直接含三份总表路径", len(hit1) == len(TARGETS),
          "%d/%d 命中；缺=%s" % (len(hit1), len(TARGETS), [t for t in TARGETS if t not in hit1]))
    hit2 = [t for t in TARGETS if has_path(d, "../" + t)]
    check("B5 第 2 跳：docs/README.md 含 ../ 相对路径", len(hit2) == len(TARGETS),
          "%d/%d 命中；缺=%s" % (len(hit2), len(TARGETS), [t for t in TARGETS if t not in hit2]))
    # ★R277：套件条数（AST 权威）必须与 validation/README.md 的声明数一致
    sp = BASE / "validation" / "test_stress_suites.py"
    cnt = None
    try:
        for node in ast.walk(ast.parse(sp.read_text(encoding="utf-8-sig"))):
            if isinstance(node, ast.Assign):
                for tg in node.targets:
                    if isinstance(tg, ast.Name) and tg.id == "SUITES":
                        cnt = len(node.value.elts)
    except Exception:
        cnt = None
    m = re.search(r"套件实际\s*(\d+)\s*条", read(BASE / "validation" / "README.md"))
    declared = int(m.group(1)) if m else None
    check("B6 套件条数：README 声明 == AST 实测（★防计数漂移）",
          (cnt is not None) and (cnt == declared),
          "AST %s / README 声明 %s" % (cnt, declared))
    # ★R280：docs/README.md 的每个 .md 链接都必须可达（★反向体检：防死链）
    dtext = read(DOCS_RM)
    links = sorted(set(re.findall(r"\]\(([^)]+\.md)\)", dtext)))
    dead = []
    for l in links:
        tgt = (DOCS_RM.parent / l).resolve()
        if not tgt.exists():
            dead.append(l)
    check("B7 docs/README.md 链接全部可达（★含 ../ 跨目录）", len(links) > 0 and not dead,
          "链接 %d 个 ｜ 死链 %d %s" % (len(links), len(dead), dead[:4]))
    print()
    print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
    for f in FAILS:
        print("  - " + f)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())