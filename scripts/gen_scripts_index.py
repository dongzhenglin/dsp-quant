# -*- coding: utf-8 -*-
r"""scripts/gen_scripts_index.py — 生成 scripts/README.md（脚本总表，R267 建；R271 排污染；R272 澄清口径）。

用法：python scripts/gen_scripts_index.py [--apply]   # 默认 dry-run；幂等（不写时间戳）。
r"""
import argparse
import io
import re
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
SD = BASE / "scripts"
OUT = SD / "README.md"


def doc_line(p):
    r"""取首个非空、非 shebang/coding/import 的行作为用途说明。"""
    try:
        for line in p.read_text(encoding="utf-8", errors="ignore").splitlines()[:16]:
            t = line.strip()
            if not t or t.startswith("#!") or "coding" in t:
                continue
            t = t.strip(chr(34) + chr(39)).strip()
            if t.startswith("import ") or t.startswith("from ") or t.startswith("#"):
                continue
            t = re.sub(r"^scripts/[A-Za-z0-9_]+\.py\s*—\s*", "", t)
            return t[:78]
    except Exception:
        pass
    return ""


def referenced(name):
    r"""该文件名是否出现在**非流水** docs/*.md 或 AGENTS.md（★R271：排除改造完成记录类流水文档）。"""
    docs = [p for p in (BASE / "docs").glob("*.md")
            if not p.name.startswith("改造完成记录")]
    docs.append(BASE / "AGENTS.md")
    for d in docs:
        try:
            if name in d.read_text(encoding="utf-8", errors="ignore"):
                return True
        except Exception:
            pass
    return False


def build():
    rows, noref = [], []
    files = sorted(SD.glob("*.py"))
    for p in files:
        r = referenced(p.name)
        if not r:
            noref.append(p.name)
        kb = str(p.stat().st_size // 1024 + 1)
        rows.append("| `" + p.name + "` | " + kb + " KB | " + ("是" if r else "★**否**") + " | "
                    + (doc_line(p) or "（无 docstring）") + " |")
    note = ("★**注意**：未被引用 **不等于** 无法发现 —— 本表已由 `AGENTS.md` 的「脚本总索引」指向，"
            "任何会话都能从这里看到全部脚本；被引用只表示某份说明/指引文档主动提到过它（更强的可发现性信号）。")
    blk = ["# scripts/ 脚本总表（★自动生成，勿手改；生成器 scripts/gen_scripts_index.py）",
           "",
           "★**用途**取自每个脚本的首行 docstring。",
           "★**被文档引用**= 该文件名出现在**非流水的 `docs/*.md`** 或 `AGENTS.md` 里"
           "（★`docs/改造完成记录_*.md` 属流水，**不计** —— R271 修的自身污染）。",
           note,
           "",
           "**统计（生成时）**：脚本 %d 个 ｜ 被文档引用 %d ｜ ★**未被引用 %d**" % (len(files), len(files) - len(noref), len(noref)),
           "",
           "| 脚本 | 体积 | 被文档引用 | 用途（首行 docstring） |",
           "|---|---|---|---|"]
    blk.extend(rows)
    if noref:
        blk.append("")
        blk.append("★**未被非流水文档引用的脚本**（★仍可通过本表发现；建议补 docstring 或加使用指引）："
                   + ", ".join("`" + n + "`" for n in noref))
    return chr(10).join(blk) + chr(10), len(files), len(noref)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    txt, n, m = build()
    old = io.open(OUT, encoding="utf-8").read() if OUT.exists() else ""
    print("脚本 %d 个 ｜ 未引用 %d ｜ 与原内容相同 = %s" % (n, m, txt == old))
    if a.apply:
        io.open(OUT, "w", encoding="utf-8", newline="").write(txt)
        print("已写回 " + str(OUT))


if __name__ == "__main__":
    main()