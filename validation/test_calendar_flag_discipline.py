# -*- coding: utf-8 -*-
r"""validation/test_calendar_flag_discipline.py — ★R116：把 R112→R115 的教训做成守卫

规则（边界第 65 条）：`trading_calendar` 是**日历表 + is_trading_day 标志**（含周末/假日）。
凡 SQL **取日期**（`SELECT [DISTINCT] date`）却**未带 is_trading_day**，且用途属「交易日」语义者 ⇒ 报警。

判据细节（吸收 R113 的教训）：
  · 上下文窗口 **±9 行**（±4 行会漏掉紧邻上一行的 `WHERE is_trading_day=1`）；
  · **flag-first 回退写法**（先试带标志、失败退回）视为合规；
  · 例外表 `EXC` **自缩**：当前为空 —— 任何新命中都必须先修或先解释再登记。

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_calendar_flag_discipline.py
"""
import io
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
PASSES, FAILS = [], []
WIN = 9
EXC = {}          # {相对路径: 理由} —— 自缩：修掉一处就删一行
SELF = "test_calendar_flag_discipline.py"


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def judge(lines, start):
    """给定源码行与命中行号（0 基），返回 True 表示「合规」（带标志或属 flag-first 回退）"""
    win = " ".join(lines[max(0, start - WIN):start + WIN + 1])
    if "is_trading_day" in win:
        return True
    src = chr(10).join(lines)
    if "is_trading_day=1" in src and src.count("trading_calendar") > 1:
        return True          # flag-first 回退（兼容旧库）
    return False


def hits(lines):
    """返回 [行号] —— 取 date 且未带标志的行"""
    out = []
    for i, l in enumerate(lines):
        j = l + " " + (lines[i + 1] if i + 1 < len(lines) else "")
        if not re.search(r"FROM\s+trading_calendar|from trading_calendar|JOIN\s+trading_calendar", j):
            continue
        if not re.search(r"SELECT\s+(DISTINCT\s+)?date", j, re.I):
            continue
        if not judge(lines, i):
            out.append(i + 1)
    return out


print("== R116 组：交易日历标志纪律（边界第 65 条）==")
print("-- A 反证 --")
BAD = ["    rows = c.execute(\"SELECT date FROM trading_calendar WHERE date > ?\")"]
GOOD = ["    rows = c.execute(\"SELECT date FROM trading_calendar WHERE date > ? AND is_trading_day = 1\")"]
FALL = ["    for sql in (\"SELECT DISTINCT date FROM trading_calendar WHERE is_trading_day=1\",",
        "                \"SELECT DISTINCT date FROM trading_calendar\"):"]
check("A1 ★反证：不带标志的取日期必须被检出", hits(BAD) == [1], hits(BAD))
check("A2 ★反证：带标志的同句必须不被检出（判据不过严）", hits(GOOD) == [], hits(GOOD))
check("A3 ★反证：flag-first 回退写法必须被判合规", hits(FALL) == [], hits(FALL))
print("-- B 全仓实测 --")
found = []
for p in sorted(BASE.rglob("*.py")):
    if "_tmp" in p.parts or ".venv" in p.parts or p.name == SELF:
        continue
    try:
        ls = io.open(p, encoding="utf-8", errors="ignore").read().splitlines()
    except Exception:
        continue
    for n in hits(ls):
        found.append("%s:%d" % (p.relative_to(BASE).as_posix(), n))
bad = [f for f in found if f.split(":")[0] not in EXC]
check("B1 全仓：取日期且未带标志的命中 ∈ 例外表（当前例外 %d 条，命中 %d 处）" % (len(EXC), len(found)),
      not bad, ("不符 " + str(bad)) if bad else ("命中 %d 处：%s" % (len(found), found[:4])))
print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)