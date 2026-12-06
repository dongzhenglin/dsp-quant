# -*- coding: utf-8 -*-
r"""validation/test_date_format_inventory.py — ★R85 组：日期列**格式并存**的可证伪登记（重做 R83 撤回的守卫）

背景（R83 实测 + 边界第 53/54 条）
-------------------------------
全仓 194 个日期列：**DASHED `YYYY-MM-DD` = 134** / **YYYYMMDD（8 位）= 22** / OTHER 21 / NULL 18。
★**同库内部混用**的 3 个库（最危险：JOIN 就会静默错）：`limit_pool.db`、`rzrq_full.db`、`valuation_derived.db`。

★R83 那次守卫为什么撤回：①登记表按「固定列」实现，与「全表扫描」的原始口径不符 ⇒ 首跑报红；
  ②修它的补丁脚本自身引号语法错 ⇒ 修不动 ⇒ 整块撤回（「宁可撤回，不留半成品守卫」）。
本组重做，判据与原始普查**同口径**（对登记库做有界全表扫描），且**登记表自缩**：
  若哪天某库被归一（不再混用）⇒ 本组报红 ⇒ 必须把该库从登记表删掉（可证伪、自缩）。

断言：
  A1 反证：合成「同库混用」必须被检出
  A2 反证：合成「格式统一」必须**不**被检出（判据不过严）
  B1 登记表自缩：3 个库**仍确实混用**（否则报红并删登记）
  B2 边界文件仍记录第 54 条（durable 记录与守卫挂钩）

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_date_format_inventory.py
"""
import io
import re
import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
Q = chr(34)
PASSES, FAILS = [], []
MIXED = ['limit_pool.db', 'rzrq_full.db', 'valuation_derived.db']


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def cls(v):
    if v is None:
        return "NULL"
    s = str(v)
    if re.fullmatch(r"[0-9]{8}", s):
        return "YYYYMMDD"
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}.*", s):
        return "DASHED"
    return "OTHER"


def kinds_of_pairs(pairs):
    """pairs = [(col, max_value), ...] ⇒ 出现的格式集合（去掉 NULL）"""
    ks = {cls(v) for _, v in pairs}
    ks.discard("NULL")
    return ks


def db_kinds(path):
    """有界全表扫描：每个表的至多 3 个日期列取 MAX ⇒ 格式集合"""
    ks = set()
    c = sqlite3.connect("file:" + Path(path).as_posix() + "?mode=ro", uri=True)
    tabs = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()][:40]
    for t in tabs:
        cols = [r[1] for r in c.execute("PRAGMA table_info(" + Q + t + Q + ")").fetchall()]
        for col in [x for x in cols if re.search(r"date|day", x, re.I)][:3]:
            try:
                v = c.execute("SELECT MAX(" + Q + col + Q + ") FROM " + Q + t + Q).fetchone()[0]
                ks.add(cls(v))
            except Exception:
                pass
    c.close()
    ks.discard("NULL")
    return ks


print("== R85 组：日期列格式并存（可证伪登记）==")
print("-- A 反证 --")
check("A1 合成「同库混用」必须被检出", len(kinds_of_pairs([("a", "20260930"), ("b", "2026-09-30")])) > 1)
check("A2 ★反证：合成「格式统一」必须不被检出（判据不过严）",
      len(kinds_of_pairs([("a", "20260930"), ("b", "20260101")])) == 1)

print("-- B 登记表（自缩）--")
_ok, _bad = [], []
for _dbn in MIXED:
    _p = BASE / "data" / "cache" / _dbn
    if not _p.exists():
        _bad.append(_dbn + "(缺库)")
        continue
    try:
        _ks = db_kinds(_p)
        (_ok if len(_ks) > 1 else _bad).append(_dbn + str(sorted(_ks)))
    except Exception as e:
        _bad.append(_dbn + "(" + str(e)[:30] + ")")
check("B1 ★登记表自缩：3 个「同库混用日期格式」的库仍确实混用（若已归一 ⇒ 报红并删登记）",
      not _bad, "确认混用 %d 个：%s；不符 %s" % (len(_ok), _ok, _bad if _bad else "无"))
_bd = io.open(BASE / "docs" / "数据边界全量明细.md", encoding="utf-8-sig", errors="ignore").read()
check("B2 边界文件仍记录第 54 条（durable 记录与守卫挂钩）", "## 54." in _bd)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)