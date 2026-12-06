# -*- coding: utf-8 -*-
r"""validation/test_ledger_counts.py — ★R95 组：账本「总数」的**快守卫**（慢检查走手工命令）

为什么拆成快/慢两半（本轮实测教训）
-------------------------------
★R95 实测：`MAX(rowid)` **不能**当作 `COUNT(*)` 的快速代理 —— `moneyflow_daily` MAX(rowid)=**84,100,117** vs COUNT(*)=**14,989,142**；
`minute_1m` 128,193,491 vs 126,945,971；`daily_bar` 45,603,577 vs 39,225,099 ⇒ rowid **稀疏**（upsert/替换/删除都会留洞）。
而 `COUNT(*)` 在 1.27 亿行表上要**分钟级** ⇒ 不能进固定回归（R77 纪律：**慢检查与快守卫分开**）。

本组（快，0.1 秒）：①反证判据可判别；②钉住**已实测核对过**的账本数字（R94/R95 实测：三表全部 `COUNT(*)` 相等）；
③把**慢检查命令**打印出来（含期望值），供每周/大改后手工跑。

慢检查（手工）：
    .venv\Scripts\python.exe -B -X utf8 validation\test_ledger_counts.py --slow
用法：.venv\Scripts\python.exe -B -X utf8 validation\test_ledger_counts.py
"""
import io
import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
SR = BASE.parent / "数据源软件"
PASSES, FAILS = [], []
TOL = 50000
# (db, table, 账本数字, 是否登记在 dshquant_map.yaml)；数字均已 R94/R95 用 COUNT(*) 核对
REG = [
    ("moneyflow.db", "moneyflow_daily", "14,989,142", False),
    ("minute.db", "minute_1m", "126,945,971", True),
    ("bars.db", "daily_bar", "39,225,099", True),
]


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def verdict(ledger, actual, tol=TOL):
    d = actual - ledger
    if d < 0:
        return False, "账本多报 %d 行" % (-d)
    if d > tol:
        return False, "账本落后 %d 行（容差 %d）" % (d, tol)
    return True, "落后 %d 行（≤ %d）" % (d, tol)


SLOW = "--slow" in sys.argv
print("== R95 组：账本总数（%s）==" % ("慢检查 COUNT(*)" if SLOW else "快守卫"))
print("-- A 反证 --")
check("A1 ★合成「账本 > 实测」必须被检出", verdict(100, 90)[0] is False)
check("A2 ★合成「差额在容差内」必须判绿（判据不过严）", verdict(100, 130)[0] is True)
print("-- B 账本数字 --")
_det, _bad = [], []
for _db, _tb, _note, _ in REG:
    _p = BASE / "data" / "cache" / _db
    if not _p.exists():
        _bad.append(_db + "(缺库)")
        continue
    if SLOW:
        _n = int(_note.replace(",", ""))
        _c = sqlite3.connect("file:" + _p.as_posix() + "?mode=ro", uri=True)
        try:
            _a = _c.execute("SELECT COUNT(*) FROM " + _tb).fetchone()[0]
        finally:
            _c.close()
        _ok, _why = verdict(_n, _a)
        _det.append("%s=%s/%s %s" % (_tb, format(_n, ","), format(_a, ","), _why))
        if not _ok:
            _bad.append("%s(%s)" % (_tb, _why))
    else:
        _det.append("%s=%s（已核对）" % (_tb, _note))
check("B1 登记表：账本 ≤ 实测 且 差额 ≤ 容差(%d)" % TOL, not _bad, "；".join(_det) + (("｜不符 " + str(_bad)) if _bad else ""))
_map = SR / "config" / "dshquant_map.yaml"
if _map.exists():
    _t = io.open(_map, encoding="utf-8-sig", errors="ignore").read()
    _want = [n for _, _, n, im in REG if im]
    _miss = [n for n in _want if n not in _t]
    check("B2 ★登记在注册表里的账本数字仍存在（内容挂钩；未登记项不检查）", not _miss,
          "检查 %d 个：%s；缺失=%s" % (len(_want), _want, _miss if _miss else "无"))
else:
    print("  [SKIP] 未找到 dshquant_map.yaml ⇒ 跳过 B2")
if not SLOW:
    print()
    print("★慢检查（需分钟级，建议每周/大改后跑）：")
    print("  .venv\\Scripts\\python.exe -B -X utf8 validation\\test_ledger_counts.py --slow")
    print("  期望：14,989,142 / 126,945,971 / 39,225,099（R94/R95 实测 COUNT(*) 全部相等）")

print()
print("=" * 64)
# ★★R97：**历史起点稳定性** —— 累积表的 `MIN(date)` 是**不可逆事实**（不会因新增数据而变化），
#   而 `MAX(date)` 每天都动。⇒ 用 MIN 做长期断言，最稳。实测：daily_bar 起 1990-12-19、moneyflow_daily 起 2010-03-01。
_STARTS97 = [("bars.db", "daily_bar", "date", "1990-12-19"), ("moneyflow.db", "moneyflow_daily", "date", "2010-03-01")]
_sbad97, _sdet97 = [], []
for _db, _tb, _col, _want in _STARTS97:
    _p = BASE / "data" / "cache" / _db
    if not _p.exists():
        _sbad97.append(_db + "(缺库)")
        continue
    _c = sqlite3.connect("file:" + _p.as_posix() + "?mode=ro", uri=True)
    try:
        _mn = str(_c.execute("SELECT MIN(" + _col + ") FROM " + _tb).fetchone()[0])[:10]
    finally:
        _c.close()
    _sdet97.append("%s 起 %s（声明 %s）" % (_tb, _mn, _want))
    if _mn != _want:
        _sbad97.append("%s(%s != %s)" % (_tb, _mn, _want))
check("B3 ★历史起点不可变：daily_bar / moneyflow_daily 的 MIN(date) == 声明起点", not _sbad97,
      "；".join(_sdet97) + (("｜不符 " + str(_sbad97)) if _sbad97 else ""))
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)