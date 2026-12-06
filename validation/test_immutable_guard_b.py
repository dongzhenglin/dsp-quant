# -*- coding: utf-8 -*-
"""validation/test_immutable_guard_b.py — G-b 组：immutable=1 治理的受控实验 + 守卫回归

★这个测试证明什么（task-8 / _verify/audit_reports/fixes_D.md §D1【BLOCKER】）
  `?immutable=1` 的语义是"这个文件不会被并发写" ⇒ SQLite **跳过加锁与变更检测**，包括
  **完全不读 `-wal`**。于是当写入方持有一个尚未 checkpoint 的 WAL 时，immutable 连接会
  **静默少读已提交的行**（不报错、不告警）—— G-b 组的 45 处生产读路径原先就是这种写法。

★受控实验（本文件现场构造，全部在 tempfile 里，不碰任何生产库）
  1. 写连接（保持打开）建表 → 写入 1000 行 → `PRAGMA wal_checkpoint(TRUNCATE)`
     ⇒ 这 1000 行落进**主文件**（模拟"表和数据已在主文件"）；
  2. 再写 500 行并 commit ⇒ 这 500 行**只在 `-wal`**（未 checkpoint），主文件仍 1000 行；
  3. 断言：
     ① 旧写法 `mode=ro&immutable=1` 读到 **1000 行**（复现缺陷：少 500 行且不报错）——负面对照；
     ② 本任务统一后的路径 `data.ro_connect.connect_ro` 读到 **1500 行**（全部已提交行）；
     ③ 守卫 `immutable_allowed()` 对"`-wal` 非空"的库**拒绝** immutable 并给出原因；
     ④ 对"纯主文件、无 `-wal`/`-journal`、文件头非 WAL"的库**允许** immutable（不过度拒绝）；
     ⑤ `ro_modes()` 对有 `-wal` 的库只给 `["mode=ro"]`（拒绝时不做 immutable 尝试）。

★生产库只读快照（本文件最后一节）：逐个库打印 `immutable_allowed()`，并断言
  **`-wal` 非空的库必须被拒绝**（如 2026-10-04 实测 `holders.db-wal` = 8.65 MB）。
  只读探测，绝不写任何 .db。

用法：
  .venv\\Scripts\\python.exe -X utf8 validation\\test_immutable_guard_b.py
  → 退出码 0 = 全通过
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from data.ro_connect import connect_ro, immutable_allowed, ro_modes   # noqa: E402

_fail: list[str] = []
_pass = 0


def check(cond, msg):
    global _pass
    if cond:
        _pass += 1
        print("  [ok]   %s" % msg)
    else:
        _fail.append(msg)
        print("  [FAIL] %s" % msg)


def _immutable_count(db: Path) -> int:
    """旧写法（G-b 治理前的硬编码 URI）直接读 —— 仅用于**反面对照**。"""
    uri = "file:%s?mode=ro&immutable=1" % Path(db).as_posix()
    con = sqlite3.connect(uri, uri=True, timeout=10)
    try:
        return con.execute("SELECT COUNT(*) FROM t").fetchone()[0]
    finally:
        con.close()


def _make_wal_db(path: Path, n_main: int = 1000, n_wal: int = 500):
    """构造受控 WAL 库：主文件 n_main 行 + `-wal` 里 n_wal 行已提交；返回**保持打开**的写连接。

    ★为什么必须两阶段（先 checkpoint 再追加）：如果表和全部 1500 行都只在 `-wal` 里，
    immutable 会直接报 `no such table: t`（那是"会报错"的形态，反而不会静默错）；
    D1 的真实故障形态是"表已在主文件、新增行只在 `-wal`" ⇒ **不报错、少读**。
    """
    con = sqlite3.connect(str(path))
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
    con.executemany("INSERT INTO t VALUES (?,?)",
                    [(i, "main-%d" % i) for i in range(1, n_main + 1)])
    con.commit()
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")     # 1000 行落主文件、-wal 清空
    con.executemany("INSERT INTO t VALUES (?,?)",
                    [(i, "wal-%d" % i) for i in range(n_main + 1, n_main + n_wal + 1)])
    con.commit()                                       # 这 500 行只在 -wal（写连接仍开着）
    return con


def _main_file_rows(path: Path) -> int:
    """绕过 WAL，直接数**主文件**里的行数（用 immutable 读＝只看主文件）。"""
    uri = "file:%s?mode=ro&immutable=1" % Path(path).as_posix()
    con = sqlite3.connect(uri, uri=True, timeout=10)
    try:
        return con.execute("SELECT COUNT(*) FROM t").fetchone()[0]
    finally:
        con.close()


def main() -> int:
    print("=== G-b immutable 治理：受控 WAL 实验 + 守卫回归 ===")
    tmp = Path(tempfile.mkdtemp(prefix="dshquant_gb_immutable_"))
    try:
        # ---------------- ① 受控 WAL 库（1000 主 + 500 WAL，写连接保持打开） ----------------
        print("\n[1] 受控 WAL 库：主文件 1000 行 + -wal 500 行已提交（写连接保持打开）")
        db = tmp / "controlled_wal.db"
        writer = _make_wal_db(db, n_main=1000, n_wal=500)
        try:
            wal = Path(str(db) + "-wal")
            wal_sz = wal.stat().st_size if wal.exists() else 0
            check(wal_sz > 0, "-wal 非空（%d B）＝有未 checkpoint 的已提交行" % wal_sz)
            check(_main_file_rows(db) == 1000,
                  "主文件里只有 1000 行（immutable 可见的只有这些）")
            check(writer.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 1500,
                  "写连接看到 1500 行（1000 主 + 500 WAL，全部已提交）")

            # ① 负面对照：旧写法静默少读
            n_imm = _immutable_count(db)
            check(n_imm == 1000,
                  "① 旧写法 mode=ro&immutable=1 **静默**只读到 %d 行（少 %d 行、不报错）"
                  % (n_imm, 1500 - n_imm))

            # ② 本任务统一路径：读到全部
            con = connect_ro(db, timeout=10)
            try:
                n_new = con.execute("SELECT COUNT(*) FROM t").fetchone()[0]
            finally:
                con.close()
            check(n_new == 1500,
                  "② connect_ro（本任务统一路径）读到 %d 行（== 1500，全部已提交行）" % n_new)
            check(n_new - n_imm == 500,
                  "   修复增量 = +%d 行（就是原先被静默漏掉的那 500 行）" % (n_new - n_imm))

            # ③④⑤ 守卫
            ok, why = immutable_allowed(db)
            check(ok is False, "③ 守卫拒绝 immutable：%s" % why[:110])
            check("-wal" in why, "   拒绝原因写明 -wal（可解释，不静默降级）")
            modes, why2 = ro_modes(db)
            check(modes == ["mode=ro"],
                  "⑤ ro_modes() 只给 %s（拒绝时**不做** immutable 尝试）" % modes)
        finally:
            writer.close()

        # ---------------- ② 非 WAL / 无 -wal 的库：守卫应**允许**（不过度拒绝） ----------------
        print("\n[2] 纯主文件库（rollback journal、无 -wal/-journal）：守卫应允许 immutable")
        db2 = tmp / "plain.db"
        c2 = sqlite3.connect(str(db2))
        c2.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
        c2.executemany("INSERT INTO t VALUES (?,?)", [(i, "p-%d" % i) for i in range(1, 11)])
        c2.commit()
        c2.close()
        ok2, why3 = immutable_allowed(db2)
        check(ok2 is True, "④ 允许 immutable：%s" % why3[:110])
        check(ro_modes(db2)[0] == ["mode=ro", "mode=ro&immutable=1"],
              "   能力未全丢：非 WAL 库仍保留 immutable 二级兜底")
        con = connect_ro(db2, timeout=10)
        try:
            check(con.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 10,
                  "connect_ro 在非 WAL 库上读到 10 行（= 全量）")
        finally:
            con.close()

        # ---------------- ③ 生产库只读快照：-wal 非空必须被拒 ----------------
        print("\n[3] 生产库只读快照（不写任何 .db）：-wal 非空 ⇒ 守卫必须拒绝 immutable")
        cache = BASE / "data" / "cache"
        names = ["holders.db", "bars.db", "finance.db", "finance_quality.db", "hist_mv.db",
                 "sector.db", "stock_basic.db", "macro.db", "bars_incr.db", "minute.db"]
        n_seen = 0
        for n in names:
            p = cache / n
            if not p.exists():
                print("  [--]   %-20s 不存在 → 跳过" % n)
                continue
            n_seen += 1
            wal = Path(str(p) + "-wal")
            wal_sz = wal.stat().st_size if wal.exists() else 0
            ok, why = immutable_allowed(p)
            flag = "允许" if ok else "拒绝"
            print("  [..]   %-20s -wal=%-9d %s | %s" % (n, wal_sz, flag, why[:88]))
            if wal_sz > 0:
                check(ok is False,
                      "生产库 %s 的 -wal=%d B 非空 ⇒ 守卫拒绝 immutable（不静默漏读）"
                      % (n, wal_sz))
        check(n_seen > 0, "至少探测到 1 个生产库（实测 %d 个）" % n_seen)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n=== 结果：通过 %d / 失败 %d ===" % (_pass, len(_fail)))
    for m in _fail:
        print("   FAIL:", m)
    return 1 if _fail else 0


if __name__ == "__main__":
    sys.exit(main())
