# -*- coding: utf-8 -*-
r"""validation/test_changelog_freshness.py — ★R664：`CHANGELOG.md` 不得落后于逐日改造记录

为什么有这一组（R664 实测）
--------------------------
`CHANGELOG.md` 是**用户可见**的发布日志：`scripts/update.py` / `scripts/build_update.py` 都把它
作为发行物的一部分（`KEEP_ONLY` 里明确保留），用户升级后读的就是它。
但实测：**最后一条停在 2026-11-21**，而 `docs/改造完成记录_*.md` 已经写到 **2026-11-26**
—— 中间 5 天、近 300 轮（R372~R663）的改动**在更新日志里一个字都没有**，
包括那次会让回测数字变化的除权 qfq 修复。

判据（只看**日期**，不比正文 —— 正文该写什么由人判断）：
  最新 CHANGELOG 条目的日期  ≥  最新 `docs/改造完成记录_YYYYMMDD.md` 的日期 − `MAX_LAG_DAYS`
  唯一真源：CHANGELOG 的 `## YYYY-MM-DD` 标题 + docs 的文件名（两者都是机器可读的既有格式）

  A1 反证：合成「落后 10 天」必须被判超期；「落后 1 天」必须通过
  B1 两份源都可读、且都能解析出日期
  B2 落后天数 ≤ `MAX_LAG_DAYS`（默认 3）
  B3 出声：打印两侧最新日期与差值

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_changelog_freshness.py
"""
import io
import re
import sys
from datetime import date
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
CHANGELOG = BASE / "CHANGELOG.md"
DOCS = BASE / "docs"
MAX_LAG_DAYS = 3
_RE_CL = re.compile(r"^##\s+(\d{4})-(\d{2})-(\d{2})", re.M)

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def newest_changelog_date(text):
    ds = [date(int(y), int(m), int(d)) for y, m, d in _RE_CL.findall(text or "")]
    return max(ds) if ds else None


def newest_doc_date(docs_dir):
    ds = []
    for p in (docs_dir or Path(".")).glob("改造完成记录_*.md"):
        m = re.search(r"改造完成记录_(\d{4})(\d{2})(\d{2})\.md$", p.name)
        if m:
            try:
                ds.append(date(int(m.group(1)), int(m.group(2)), int(m.group(3))))
            except ValueError:
                continue
    return max(ds) if ds else None


def lag_days(cl_date, doc_date):
    """CHANGELOG 落后逐日记录多少天（负数 = CHANGELOG 反而更新）。"""
    if cl_date is None or doc_date is None:
        return None
    return (doc_date - cl_date).days


def _dates(text):
    return [date(int(y), int(m), int(d)) for y, m, d in _RE_CL.findall(text or "")]


def _first_date(text):
    ds = _dates(text)
    return ds[0] if ds else None


def _first_is_newest(text):
    ds = _dates(text)
    return bool(ds) and ds[0] == max(ds)


def _out_of_order(text):
    ds = _dates(text)
    return sum(1 for a, b in zip(ds, ds[1:]) if a < b)


print("== R664 组：CHANGELOG 新鲜度 ==")
print("-- A 反证 --")
_d = date(2026, 11, 26)
check("A1 ★反证：落后 10 天必须被判超期、落后 1 天必须通过",
      lag_days(date(2026, 11, 16), _d) == 10 and lag_days(date(2026, 11, 16), _d) > MAX_LAG_DAYS
      and lag_days(date(2026, 11, 25), _d) == 1 and lag_days(date(2026, 11, 25), _d) <= MAX_LAG_DAYS)
check("A2 ★反证：解析器只认 `## YYYY-MM-DD` 标题（正文里的日期不算）",
      newest_changelog_date("## 2026-11-19（三）标题\n正文提到 2026-11-26 不算")
      == date(2026, 11, 19))

print("-- B 实测 --")
_cl_txt = io.open(CHANGELOG, encoding="utf-8").read() if CHANGELOG.is_file() else ""
_cl = newest_changelog_date(_cl_txt)
_doc = newest_doc_date(DOCS)
check("B1 两份源都可读且能解析出日期", _cl is not None and _doc is not None,
      "CHANGELOG 最新=%s ｜ docs 最新=%s" % (_cl, _doc))
if _cl and _doc:
    _lag = lag_days(_cl, _doc)
    check("B2 CHANGELOG 落后逐日记录 ≤ %d 天" % MAX_LAG_DAYS, _lag <= MAX_LAG_DAYS,
          "落后 %d 天（CHANGELOG %s / 记录 %s）｜★处置：在 CHANGELOG.md 顶部补一条 `## %s（周X）…`"
          % (_lag, _cl, _doc, _doc))
    check("B3 首条必须是最新一条（防把新条目追加到文件末尾）",
          _first_is_newest(_cl_txt),
          "首条=%s ｜ 最新=%s" % (_first_date(_cl_txt), _cl))
    # ★出声（不判红）：全文件历史上有 1 处逆序（2026-09-15 → 2026-11-17，属补记遗留）。
    #   只在 B3 上判"首条即最新"，因为**新增条目写错位置**才是会反复发生的那类错误。
    _n_out = _out_of_order(_cl_txt)
    print("  ℹ️ 历史逆序处 = %d（不判红；若新增条目写错位置，B3 会先红）" % _n_out)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
for f in FAILS:
    print("   XX " + f)
sys.exit(1 if FAILS else 0)
