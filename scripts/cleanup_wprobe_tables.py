# -*- coding: utf-8 -*-
"""scripts/cleanup_wprobe_tables.py — 清理 `DailyCache._writable()` 在生产库里留下的探针表

★★为什么需要它（2026-10-04 D2【HIGH】）
  `data/cache.py::DailyCache._writable()` 原来用**真写探针**判断可写性：
      CREATE TABLE IF NOT EXISTS _wprobe (x INT); INSERT ...; DELETE ...;
  它**从不 DROP** ⇒ 每次探测都在库里永久留下一个空表，并刷新库文件 mtime
  （D2 报告实测：`data/demo/bars.db` 副本调用后 before=['bar_meta','daily_bar'] →
  after=['_wprobe','bar_meta','daily_bar']，mtime 变化 = True）。
  生产现状（2026-10-04 只读实测）：`bars.db` 与 `bars_incr.db` 的 sqlite_master 里
  **都有 `_wprobe` 表**（0 行）。
  后果：① 任何基于 mtime 的新鲜度判断（health_scan / audit_data_assets）被无意义刷新；
        ② 纯读场景对 8.5 GB 的 bars.db 取写锁、走 journal/WAL 写入路径；
        ③ 库结构里出现"谁都不是"的表，污染结构审计。
  写探针本身已在 cache.py 改为 `BEGIN IMMEDIATE; ROLLBACK`（不建对象、不改 mtime）
  —— 本脚本只负责清**存量**。

★用法（默认 dry-run，绝不写盘）
    python scripts/cleanup_wprobe_tables.py                 # 只列出将删的表（不写）
    python scripts/cleanup_wprobe_tables.py --apply         # 真正删除（先备份）
    python scripts/cleanup_wprobe_tables.py --apply --no-backup
    python scripts/cleanup_wprobe_tables.py --roots cache demo

★安全
  · 只删**名字等于 `_wprobe`**的表（白名单精确匹配，不用 LIKE/前缀），不动任何其它对象；
  · `--apply` 时默认先把该库**整文件复制**到 `backups/wprobe_cleanup/`（含 -wal/-shm 的
    checkpoint 后副本做法见下），再执行 `DROP TABLE "_wprobe"`；
  · 删除前会断言该表**0 行**（有行则拒绝删除并如实报错——那说明它不是探针残留）；
  · 日志明确打印"备份路径 + 删除前后 sqlite_master"。
"""
from __future__ import annotations

import argparse
import shutil
import sqlite3
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

#: 探针表**精确**白名单（不做前缀/模糊匹配 —— 模糊匹配会误删别人的表）
PROBE_TABLES = ("_wprobe",)
DEFAULT_ROOTS = ("cache", "cache_rebuild", "cache_scratch2", "demo")
BACKUP_DIR = BASE / "backups" / "wprobe_cleanup"


def _probe_present(db: Path) -> list[str]:
    """只读查该库里存在哪些白名单探针表（走 ro_connect：mode=ro 优先、immutable 受守卫）。"""
    from data.ro_connect import connect_ro
    con = connect_ro(db, timeout=10)
    try:
        have = {r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        return sorted(have & set(PROBE_TABLES))
    finally:
        con.close()


def _row_count(db: Path, table: str) -> int | None:
    from data.ro_connect import connect_ro
    con = connect_ro(db, timeout=10)
    try:
        return int(con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])
    except sqlite3.Error:
        return None
    finally:
        con.close()


def _backup(db: Path) -> Path:
    """整库备份副本（先 checkpoint，保证 -wal 里的数据进主文件，否则副本会丢数据）。"""
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    dst = BACKUP_DIR / f"{db.parent.name}__{db.name}.{time.strftime('%Y%m%d_%H%M%S')}.bak"
    try:
        con = sqlite3.connect(str(db), timeout=30)
        try:
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            con.close()
    except sqlite3.Error as e:
        print(f"  [警告] checkpoint 失败（{e}）；仍按当前文件副本备份")
    shutil.copy2(db, dst)
    return dst


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="清理生产库里的 _wprobe 探针残留表（默认 dry-run）")
    ap.add_argument("--apply", action="store_true", help="真正 DROP（默认只列出，不写盘）")
    ap.add_argument("--no-backup", action="store_true", help="apply 时不备份（不推荐）")
    ap.add_argument("--roots", nargs="*", default=list(DEFAULT_ROOTS),
                    help=f"扫描哪些数据根（默认 {DEFAULT_ROOTS}）")
    args = ap.parse_args(argv)

    targets: list[tuple[Path, list[str]]] = []
    for root in args.roots:
        d = BASE / "data" / root
        if not d.exists():
            continue
        for db in sorted(d.glob("*.db")):
            try:
                hit = _probe_present(db)
            except Exception as e:
                print(f"  [跳过] {root}/{db.name}: 只读打开失败 {e}")
                continue
            if hit:
                targets.append((db, hit))

    print(f"===== _wprobe 探针残留清理（{'APPLY' if args.apply else 'DRY-RUN 只读'}）=====")
    if not targets:
        print("未发现探针残留表。")
        return 0
    total = 0
    for db, hit in targets:
        for t in hit:
            n = _row_count(db, t)
            total += 1
            print(f"  - {db.parent.name}/{db.name} :: {t}  行数={n}")
    print(f"\n共 {total} 处待清理。")

    if not args.apply:
        print("\n[DRY-RUN] 未修改任何库。要真正删除请加 --apply（会先备份到 "
              f"{BACKUP_DIR.relative_to(BASE)}）。")
        return 0

    for db, hit in targets:
        for t in hit:
            n = _row_count(db, t)
            if n:
                # 有行 ⇒ 它不是空探针残留，拒绝删除（失败必须如实失败）
                print(f"  [拒绝] {db.name}::{t} 有 {n} 行 ⇒ 不是探针残留，请人工确认后再处理")
                continue
            before = None
            if not args.no_backup:
                bak = _backup(db)
                print(f"  [备份] {db.name} -> {bak.relative_to(BASE)}")
            con = sqlite3.connect(str(db), timeout=60)
            try:
                before = sorted(r[0] for r in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"))
                con.execute(f'DROP TABLE IF EXISTS "{t}"')
                con.commit()
                after = sorted(r[0] for r in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"))
            finally:
                con.close()
            print(f"  [已删] {db.parent.name}/{db.name}::{t}\n"
                  f"         before={before}\n         after ={after}")
    print("\n完成。建议复核：python scripts/cleanup_wprobe_tables.py（应报未发现）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
