# -*- coding: utf-8 -*-
r"""validation/test_tick_merge.py — tick 历史合并脚本的守卫（★2026-11-17）

背景：`tick.db` 曾被云盘变占位 ⇒ 当日库重建、历史留在 `tick.db.dehydrated-20261117`；
云盘恢复后要用 `data/merge_tick_history.py` 把历史并回来。这个脚本不能只在"真出事那天"才第一次跑。

断言（全部用临时合成库，不碰生产库）
  A1 合并：历史 3 行（2 行与当前重叠）⇒ 只新增 1 行，当前 2→3 行
  A2 幂等：再跑一次 ⇒ 新增 0 行（3→3）
  A3 dry-run：不写库（行数不变），但如实报「将插入」
  A4 表结构不同 ⇒ 拒绝（ValueError，且不写库）
  A5 历史库仍是云盘占位 ⇒ 拒绝（ValueError，提示等云盘恢复）
  A6 当前库没有 tick 表 ⇒ 拒绝
  D1 真仓：`data/merge_tick_history.py` 存在且可导入

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_tick_merge.py
"""
from __future__ import annotations

import sqlite3
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from data import merge_tick_history as mth  # noqa: E402

PASSES, FAILS = [], []
COLS = ("code TEXT, trade_time TEXT, last_price REAL, volume REAL, amount REAL")


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def make_db(path: Path, rows, cols=COLS) -> None:
    con = sqlite3.connect(str(path))
    con.execute("CREATE TABLE tick(%s)" % cols)
    n = len(cols.split(","))
    con.executemany("INSERT INTO tick VALUES(%s)" % ",".join("?" * n), rows)
    con.commit()
    con.close()


def count(path: Path) -> int:
    con = sqlite3.connect(str(path))
    try:
        return con.execute("SELECT COUNT(*) FROM tick").fetchone()[0]
    finally:
        con.close()


def main() -> int:
    global COLS
    with tempfile.TemporaryDirectory(prefix="tickmerge_", ignore_cleanup_errors=True) as td:
        t = Path(td)
        main_db, hist_db = t / "tick.db", t / "tick.db.dehydrated-x"
        make_db(main_db, [("000001.SZ", "2026-11-17 09:30:00", 1.0, 1, 1),
                          ("000001.SZ", "2026-11-17 09:30:03", 1.0, 1, 1)])
        make_db(hist_db, [("000001.SZ", "2026-11-17 09:30:00", 1.0, 1, 1),   # 重叠
                          ("000001.SZ", "2026-11-17 09:30:03", 1.0, 1, 1),   # 重叠
                          ("600519.SH", "2026-11-16 14:59:57", 9.9, 2, 2)])  # 新增
        r = mth.merge(main_db, hist_db, apply=True)
        check("A1 合并：只新增缺失行", r["to_insert"] == 1 and count(main_db) == 3,
              "insert=%s rows=%s" % (r["to_insert"], count(main_db)))
        r2 = mth.merge(main_db, hist_db, apply=True)
        check("A2 幂等：重复跑不重复插", r2["to_insert"] == 0 and count(main_db) == 3, r2["to_insert"])

        r3 = mth.merge(main_db, hist_db, apply=False)
        check("A3 dry-run 不写库", r3["to_insert"] == 0 and count(main_db) == 3 and not r3["applied"], r3)

        bad = t / "tick_bad.db"
        make_db(bad, [("000001.SZ", "2026-11-17 09:30:00", 1.0)],
                cols="code TEXT, trade_time TEXT, volume REAL")
        try:
            mth.merge(main_db, bad, apply=True)
            ok4 = False
            detail4 = "没有抛"
        except ValueError as e:
            ok4 = True
            detail4 = str(e).splitlines()[0][:60]
        check("A4 表结构不同 ⇒ 拒绝", ok4 and count(main_db) == 3, detail4)

        try:
            mth.merge(main_db, t / "nope.db", apply=False)
            ok5 = False
        except FileNotFoundError:
            ok5 = True
        check("A5 历史库不存在 ⇒ 拒绝", ok5)

        empty = t / "empty.db"
        sqlite3.connect(str(empty)).close()
        try:
            mth.merge(empty, hist_db, apply=False)
            ok6 = False
        except ValueError:
            ok6 = True
        check("A6 当前库没有 tick 表 ⇒ 拒绝", ok6)

        # 云占位判定（monkeypatch，不依赖真实云盘）
        orig = mth._is_cloud
        mth._is_cloud = lambda p: True
        try:
            mth.merge(main_db, hist_db, apply=False)
            ok7 = False
        except ValueError:
            ok7 = True
        finally:
            mth._is_cloud = orig
        check("A7 云盘占位 ⇒ 拒绝并提示等待恢复", ok7)

    check("D1 真仓脚本可导入", callable(mth.merge))

    print()
    print("=" * 64)
    print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
    for f in FAILS:
        print("   XX " + f)
    return 1 if FAILS else 0


if __name__ == "__main__":
    raise SystemExit(main())
