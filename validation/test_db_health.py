# -*- coding: utf-8 -*-
r"""validation/test_db_health.py — ★R392 组：写库失败三分法（锁 / 坏库 / 环境）

为什么有这一组（2026-11-21，借鉴 khQuant `duckdb_storage/wal_repair.py:92`）
--------------------------------------------------------------------------
`data/sync_astock_data.py:105 write_retry` 原先只认 locked/busy 并**盲退避 40 次**：
遇到 `database disk image is malformed` 或云盘占位（`disk I/O error`/Errno 22）也照样重试 40 次。
本轮新增 `data/db_health.py` 并把 `write_retry` 委托给它：锁→退避；坏库/环境→一次说清。

断言
----
  A1 反证：locked ⇒ kind=lock 且可重试
  A2 反证：malformed ⇒ kind=corrupt 且不可重试
  A3 反证：云盘占位（Errno 22）⇒ kind=env
  A4 反证：未识别 ⇒ kind=unknown（不修）
  B1 锁退避两次后成功 ⇒ attempts=3
  B2 坏库 ⇒ DbHealthError 且**只尝试 1 次**（旧实现会 40 次）
  B3 坏库诊断附 quick_check=malformed + sidecar 备份 ok=True（先备份再动手）
  B4 环境错误 ⇒ 立即抛 env（不碰文件）
  C1 接线：`sync_astock_data.write_retry` 真的走 guard_write（坏库时抛 DbHealthError）
  D1 好库 quick_check=ok；垃圾文件=malformed
  E1 本组已登记进 validation/README.md

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_db_health.py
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


print("== R392 组：写库失败三分法 ==")
print("-- A 分类判据 --")
from data.db_health import (CORRUPT, ENV, LOCK, UNKNOWN, DbHealthError,  # noqa: E402
                            classify, guard_write, quick_check)

c1 = classify(sqlite3.OperationalError("database is locked"))
check("A1 locked ⇒ lock/可重试", c1["kind"] == LOCK and c1["retriable"], c1)
c2 = classify(sqlite3.DatabaseError("database disk image is malformed"))
check("A2 malformed ⇒ corrupt/不可重试", c2["kind"] == CORRUPT and not c2["retriable"], c2)
c3 = classify(OSError(22, "disk I/O error"))
check("A3 云盘占位 ⇒ env", c3["kind"] == ENV, c3)
c4 = classify(ValueError("boom"))
check("A4 未识别 ⇒ unknown（不修）", c4["kind"] == UNKNOWN, c4)

print("-- B 行为 --")
con = sqlite3.connect(":memory:")
state = {"n": 0}


def flaky():
    state["n"] += 1
    if state["n"] < 3:
        raise sqlite3.OperationalError("database is locked")


n = guard_write(con, flaky, tries=5, base=0.001, cap=0.002)
check("B1 锁退避两次后成功 ⇒ attempts=3", n == 3 and state["n"] == 3, n)

with tempfile.TemporaryDirectory() as td:
    td = Path(td)
    bad = td / "bad.db"
    bad.write_bytes(b"not a sqlite file" * 20)
    Path(str(bad) + "-wal").write_bytes(b"w" * 64)
    st2 = {"n": 0}

    def broken():
        st2["n"] += 1
        raise sqlite3.DatabaseError("database disk image is malformed")

    try:
        guard_write(con, broken, tries=40, base=0.001, db_path=bad)
        check("B2 坏库 ⇒ DbHealthError 且只尝试 1 次", False, "未抛出")
    except DbHealthError as e:
        check("B2 坏库 ⇒ DbHealthError 且只尝试 1 次（不盲退避 40 次）",
              e.kind == CORRUPT and st2["n"] == 1, {"attempts": st2["n"]})
        qc = (e.detail or {}).get("quick_check", {})
        bk = (e.detail or {}).get("backup", {})
        check("B3 诊断附 quick_check=malformed + sidecar 备份 ok",
              qc.get("status") == "malformed" and bk.get("ok") is True,
              {"qc": qc, "backup": bk})

    st3 = {"n": 0}

    def ioerr():
        st3["n"] += 1
        raise OSError(22, "disk I/O error")

    try:
        guard_write(con, ioerr, tries=5, base=0.001)
        check("B4 环境错误 ⇒ 立即抛 env", False, "未抛出")
    except DbHealthError as e:
        check("B4 环境错误 ⇒ 立即抛 env（不碰文件）", e.kind == ENV and st3["n"] == 1,
              {"attempts": st3["n"]})

    good = td / "good.db"
    g = sqlite3.connect(good)
    g.execute("CREATE TABLE t (a)")
    g.execute("INSERT INTO t VALUES (1)")
    g.commit(); g.close()
    check("D1 好库 quick_check=ok", quick_check(good)["status"] == "ok", quick_check(good))
    check("D2 垃圾文件 quick_check=malformed", quick_check(bad)["status"] == "malformed",
          quick_check(bad))
con.close()

print("-- C 接线 --")
sys.path.insert(0, str(BASE))
import data.sync_astock_data as S                       # noqa: E402

state2 = {"n": 0}


def broken2():
    state2["n"] += 1
    raise sqlite3.DatabaseError("database disk image is malformed")


c2con = sqlite3.connect(":memory:")
try:
    S.write_retry(c2con, broken2, tries=40)
    check("C1 write_retry 走 guard_write（坏库抛 DbHealthError）", False, "未抛出")
except DbHealthError as e:
    check("C1 write_retry 走 guard_write（坏库抛 DbHealthError，1 次即止）",
          e.kind == CORRUPT and state2["n"] == 1, {"attempts": state2["n"]})
c2con.close()

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("E1 本组已登记进 validation/README.md", "test_db_health.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)
