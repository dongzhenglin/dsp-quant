# -*- coding: utf-8 -*-
r"""validation/test_moneyflow_idempotent.py — ★R398 组：moneyflow 写入幂等（逐字段比对，只写差异）

为什么有这一组（2026-11-22，借鉴 khQuant `_incoming_rows_unchanged`）
--------------------------------------------------------------------
东财 `lmt=0` 每次返回**全历史**；旧实现每轮把 800 只 × 数千行全部 `INSERT OR REPLACE`
（≈400 万行），既慢又让「重导一遍」无法当核对。本轮 `_mf_diff()` 先按 code 读现有行逐字段比对，
只写差异；全历史同值 ⇒ 0 写入，并输出 `written/identical` 契约行。

断言
----
  A1 完全一致 ⇒ diff 为空 / same=N
  A2 一个数值变化 ⇒ 只有那一行进 diff
  A3 新增日期 ⇒ 进 diff
  A4 source 变化 ⇒ 该 code 全部行进 diff（source 参与比较）
  B1 接线：`sync_moneyflow` 调 `_mf_diff(`，并输出 import_contract 的 `[结果]` 行
  C1 本组已登记进 validation/README.md

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_moneyflow_idempotent.py
"""
import io
import sqlite3
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== R398 组：moneyflow 写入幂等 ==")
import data.sync_astock_data as S                     # noqa: E402

td = Path(tempfile.mkdtemp(prefix="mf_guard_"))
con = sqlite3.connect(td / "mf.db", timeout=30)
S.init_moneyflow(con)

rec = [
    ("2026-11-20", "600519.SH", 1.5e8, -2.0e7, 3.0e7, 4.0e7, 5.0e7, 0.012, 1500.0, 1.2, "em_push2his"),
    ("2026-11-19", "600519.SH", -1.0e8, 1.0e7, -2.0e7, -3.0e7, -4.0e7, -0.010, 1480.0, -0.8, "em_push2his"),
]
now = "2026-11-22 00:00:00"
con.executemany(
    "INSERT INTO moneyflow_daily (date,code,main_net,small_net,mid_net,large_net,xlarge_net,"
    "main_ratio,close,pct,source,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
    [(*r, now) for r in rec])
con.commit()

d1, s1 = S._mf_diff(con, "600519.SH", rec)
check("A1 完全一致 ⇒ diff=0 / same=2", d1 == [] and s1 == 2, {"diff": len(d1), "same": s1})

rec2 = [list(r) for r in rec]
rec2[0][2] = 9.9e8
d2, s2 = S._mf_diff(con, "600519.SH", [tuple(r) for r in rec2])
check("A2 一个数值变化 ⇒ 只有该行进 diff", len(d2) == 1 and d2[0][0] == "2026-11-20"
      and s2 == 1, {"diff": len(d2), "same": s2})

rec3 = [tuple(r) for r in rec] + [
    ("2026-11-21", "600519.SH", 5.0e7, 0, 0, 0, 0, 0.004, 1510.0, 0.7, "em_push2his")]
d3, s3 = S._mf_diff(con, "600519.SH", rec3)
check("A3 新增日期 ⇒ 进 diff", len(d3) == 1 and d3[0][0] == "2026-11-21", {"diff": len(d3)})

rec4 = [(r[0], r[1]) + tuple(r[2:10]) + ("sina_moneyflow",) for r in rec]
d4, s4 = S._mf_diff(con, "600519.SH", rec4)
check("A4 source 变化 ⇒ 全部行进 diff（source 参与比较）",
      len(d4) == 2 and s4 == 0, {"diff": len(d4), "same": s4})
con.close()

src = io.open(BASE / "data" / "sync_astock_data.py", encoding="utf-8").read()
check("B1 sync_moneyflow 调 _mf_diff 并输出 [结果] 契约行",
      "_mf_diff(con, code, rec)" in src and "from data.import_contract import Result" in src
      and "_r.line()" in src)

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("C1 本组已登记进 validation/README.md", "test_moneyflow_idempotent.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)
