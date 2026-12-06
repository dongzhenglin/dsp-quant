# -*- coding: utf-8 -*-
r"""scripts/provenance_check.py — ★R132：轮次「出处核查」（另起文件，避免改现有脚本的风险）

用法：
    .venv\Scripts\python.exe -B -X utf8 scripts\provenance_check.py --latest
    .venv\Scripts\python.exe -B -X utf8 scripts\provenance_check.py 131

做什么：读当轮 `_tmp/audit_rNN/agents_rNN.md`，抽出其中**反引号里的标识符**（表名/列名/文件名），
        到 `docs/` 与 `数据源软件/config/` 里查它们**是否早已登记**；
        已登记 ⇒ 打印命中位置（提示：**先读再定性**）；未登记 ⇒ 列为「新发现候选」（需给复算命令+实测数字）。

为什么（R129 实测）：R127 把早被登记为「唯一豁免」的事当成新风险 ⇒ 事后补做这一步就能避免。
"""
import io
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
SR = BASE.parent / "数据源软件"
TICK = re.compile(r"[`\u2018\u2019]([A-Za-z_][A-Za-z0-9_.]{4,})[`\u2018\u2019]")


def load_round(n):
    p = BASE / "_tmp" / ("audit_r%d" % n) / ("agents_r%d.md" % n)
    return io.open(p, encoding="utf-8", errors="ignore").read() if p.exists() else ""


def corpus():
    out = []
    for p in (BASE / "docs").rglob("*.md"):
        out.append(p)
    for p in (SR / "config").rglob("*.yaml"):
        out.append(p)
    return out


def main(argv):
    if "--latest" in argv:
        ns = [int(p.name.split("_r")[-1]) for p in (BASE / "_tmp").glob("audit_r*") if p.name.split("_r")[-1].isdigit()]
        argv = [str(max(ns))] if ns else []
    ns = [int(a) for a in argv if a.isdigit()]
    if not ns:
        print(__doc__)
        return 2
    for n in ns:
        txt = load_round(n)
        toks = sorted(set(TICK.findall(txt)))
        toks = [t for t in toks if ("_" in t or "." in t) and len(t) >= 6]
        print("== R%d 出处核查：抽出标识符 %d 个 ==" % (n, len(toks)))
        hitn, miss = 0, []
        files = corpus()
        for t in toks:
            hs = []
            for p in files:
                try:
                    c = io.open(p, encoding="utf-8-sig", errors="ignore").read()
                except Exception:
                    continue
                if t in c:
                    hs.append(p.relative_to(BASE.parent).as_posix())
            if hs:
                hitn += 1
                print("   ✔ %-34s 已登记 %d 处（首例 %s）" % (t, len(hs), hs[0]))
            else:
                miss.append(t)
        print("   ⇒ 已登记 %d / 新发现候选 %d %s" % (hitn, len(miss), miss[:6]))
        if miss:
            print("   ★候选项需给**复算命令 + 实测数字**，并先跑 scripts\\finding_precheck.py 复核")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))