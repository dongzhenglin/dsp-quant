# -*- coding: utf-8 -*-
r"""validation/test_import_docs.py — ★2026-11-30 P2-1：研报导入（MD/TXT）

断言
----
  A1 .md 两段 ⇒ 建 note + 每条 evidence（source=文件名、quote=原文）
  A2 .txt 导入 ⇒ chunks/chars 正确
  A3 不支持格式（.xlsx）⇒ ValueError；空文件 ⇒ ValueError
  B1 本组已登记 README

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_import_docs.py
"""
import io
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== 2026-11-30 研报导入组 ==")
from research import notes as N                                  # noqa: E402
from research.import_docs import import_document, extract_text   # noqa: E402

root = Path(tempfile.mkdtemp(prefix="imp_"))
con = N.connect(root / "r.db")
N.init(con)
md = root / "研报.md"
md.write_text("# 标题\n\n第一段：营收增长 20%。\n\n第二段：毛利率提升至 35%。\n", encoding="utf-8")
r = import_document(con, md, chunk_chars=20)
ev = N.evidence_of(con, r["note_id"])
check("A1 MD 导入建 note + evidence",
      r["chunks"] >= 2 and len(ev) == r["chunks"]
      and all(x["source"] == "研报.md" for x in ev) and "营收增长" in "".join(x["quote"] for x in ev),
      {"chunks": r["chunks"], "ev": len(ev)})

txt = root / "a.txt"
txt.write_text("line one\nline two\n", encoding="utf-8")
r2 = import_document(con, txt, title="TXT 测试")
check("A2 TXT 导入 chunks/chars", r2["chunks"] >= 1 and r2["chars"] > 0, r2)

bad = 0
for p in (root / "x.xlsx", root / "empty.md"):
    if p.suffix == ".xlsx":
        p.write_bytes(b"x")
    else:
        p.write_text("   \n", encoding="utf-8")
    try:
        extract_text(p) if p.suffix == ".xlsx" else import_document(con, p)
        bad += 1
    except ValueError:
        pass
check("A3 不支持格式/空文件 ⇒ ValueError", bad == 0)

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("B1 本组已登记进 validation/README.md", "test_import_docs.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)
