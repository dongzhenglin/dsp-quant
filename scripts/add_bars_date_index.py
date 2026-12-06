# -*- coding: utf-8 -*-
"""scripts/add_bars_date_index.py — 给 bars.db 的 daily_bar 补「date 首列」索引（可选永久修复）

为什么需要它
------------
daily_bar 现有索引全部以 code 打头：
    idx_daily_bar(code, adjust, date)   +   PRIMARY KEY(code, date, adjust)
所以**任何按 date 过滤的查询都只能整表扫**（实测 3874 万行 / 7.5GB）：
    SELECT DISTINCT date FROM daily_bar WHERE adjust='qfq' ORDER BY date DESC LIMIT 2   → 8.8s
    SELECT code,date,close FROM daily_bar WHERE adjust='qfq' AND date IN (?,?)          → 9.0s
`data/rank_live.py` 已改为「bar_meta 定交易日 + 按 code 走索引 seek」绕开这两段扫（冷算
15.4s → 0.39s），本脚本是**可选**的结构性修复：给 daily_bar 建 date 首列索引后，全项目
所有「按日切片」的查询都受益，不必各自绕路。

安全设计
--------
* **默认 dry-run**：只打印将执行的 SQL、行数/体积预估与磁盘余量检查，不写库。真建要加 --apply。
* **先测副本**：`--db <副本路径>` 即可对副本验证收益（副本可用 `VACUUM INTO` 生成，见文末）。
* **占用/可写检测**：OS 级 `r+b` 打开 + SQLite `BEGIN IMMEDIATE` 双重探测；不可写就明确报错并
  给出「何时可安全执行」的指引，绝不半途改库。
* **建成后回报**：体积变化（实测）、耗时、以及两条热点 SQL 的 EXPLAIN QUERY PLAN（确认走新索引）。

用法
----
    # 1) dry-run（默认）：看 SQL / 预估体积 / 磁盘余量，不动库
    python scripts/add_bars_date_index.py
    # 2) 对副本实测收益（推荐先做）
    python scripts/add_bars_date_index.py --db D:\\path\\bars_copy.db --apply
    # 3) 确认无误后对主库执行（需先停掉占用 bars.db 的进程）
    python scripts/add_bars_date_index.py --apply
    # 回滚
    python scripts/add_bars_date_index.py --drop --apply

注意：bars.db 在本项目里是**只读主库**（增量写入走 bars_incr_*.db）。本脚本只在显式 --apply 且
   库可写时才建索引；建成后写入路径不受影响（索引由 SQLite 自动维护）。
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from data.cache import CACHE_DIR  # noqa: E402  数据库路径统一走 data.cache（保留 LWQUANT_CACHE_DIR 覆盖）

DEFAULT_DB = CACHE_DIR / "bars.db"
DEFAULT_COLS = "date,adjust"           # 推荐：(date, adjust) —— date 首列，adjust 次列做同日过滤
HOT_SQL = [                            # 建成后应走新索引的两条热点 SQL（rank_live 的旧写法）
    ("最新两个交易日", "SELECT DISTINCT date FROM daily_bar WHERE adjust='qfq' "
                       "ORDER BY date DESC LIMIT 2"),
    ("某日全市场切片", "SELECT code, date, close FROM daily_bar WHERE adjust='qfq' "
                       "AND date IN ('2026-09-24','2026-09-18')"),
]
BYTES_PER_ENTRY = 40                   # 索引条目粗估（date 文本 + adjust + rowid + 页头开销）
HOT_SAVINGS = ("实测（副本，页缓存热）：'DISTINCT date ... LIMIT 2' 10.5s → 0.00s，"
               "'date IN (?,?)' 20.6s → 0.01s；建索引 61s、库体积 +943MB。"
               "（rank_live 冷算 15.4s → 0.4s 是 data/rank_live.py 的 seek 改法达成的，不依赖本索引）")


def _human(n: float) -> str:
    return f"{n / 1e9:.2f}GB" if n >= 1e9 else f"{n / 1e6:.1f}MB"


def probe_writable(db: Path) -> tuple:
    """占用/可写探测 → (ok, reason, 指引)。

    ① OS 级：以 r+b 打开——别的进程若以「无共享写」方式持有文件，这里直接 PermissionError。
    ② SQLite 级：mode=rw 连接 + BEGIN IMMEDIATE——能拿到 RESERVED 锁才说明没有别的写事务在跑。
    """
    if not db.exists():
        return False, f"库文件不存在：{db}", "确认路径，或先跑一次取数流程生成 bars.db。"
    try:
        with open(db, "r+b"):
            pass
    except PermissionError as e:
        return False, f"库文件被其它进程占用（Windows 共享冲突）：{e}", _WHEN_SAFE
    except OSError as e:
        return False, f"库文件不可打开写入：{type(e).__name__}: {e}", _WHEN_SAFE
    try:
        con = sqlite3.connect(f"file:{db}?mode=rw", uri=True, timeout=5)
        try:
            con.execute("BEGIN IMMEDIATE")       # 拿写锁；别的写事务在跑会直接失败
            con.rollback()
        finally:
            con.close()
    except sqlite3.OperationalError as e:
        return False, f"SQLite 写事务探测失败：{e}", _WHEN_SAFE
    return True, "可写", ""


_WHEN_SAFE = (
    "何时可安全执行：① 停掉占用 bars.db 的进程（deck / 取数管线 / dev_auto / 定时任务）；"
    "② 或选在非交易时段（收盘后、当日增量落库完成、无回填任务）；"
    "③ 更稳的做法——先对副本执行（--db <副本>），确认收益后再停服对主库执行。"
)


def _index_info(con, name: str):
    for r in con.execute("PRAGMA index_list(daily_bar)"):
        if r[1] == name:
            cols = [x[2] for x in con.execute(f"PRAGMA index_info({name})")]
            return {"name": name, "cols": cols}
    return None


def _size(db: Path) -> int:
    return db.stat().st_size if db.exists() else 0


def main() -> int:
    ap = argparse.ArgumentParser(description="给 daily_bar 补 date 首列索引（默认 dry-run）")
    ap.add_argument("--db", default=str(DEFAULT_DB), help=f"目标库（默认 {DEFAULT_DB}）")
    ap.add_argument("--apply", action="store_true", help="真的建索引（缺省只 dry-run 打印）")
    ap.add_argument("--drop", action="store_true", help="删除该索引（回滚）")
    ap.add_argument("--cols", default=DEFAULT_COLS, help=f"索引列（默认 {DEFAULT_COLS}）")
    ap.add_argument("--name", default="idx_daily_bar_date", help="索引名（默认 idx_daily_bar_date）")
    ap.add_argument("--analyze", action="store_true", help="建完后顺手 ANALYZE daily_bar（可选）")
    args = ap.parse_args()

    db = Path(args.db).resolve()
    print(f"# daily_bar date 首列索引 {'DROP' if args.drop else 'CREATE'} "
          f"| {time.strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"目标库 : {db}")
    if not db.exists():
        print(f"\n**FAIL：库文件不存在** {db}")
        return 2
    size0 = _size(db)
    print(f"体积   : {_human(size0)}（{size0} 字节）")

    ok, reason, guide = probe_writable(db)
    print(f"可写探测: {'OK' if ok else 'FAIL'} — {reason}")
    if not ok:
        print(f"\n**FAIL：目标库当前不可安全写入，已中止（未做任何修改）。**\n{guide}")
        return 3

    con = sqlite3.connect(f"file:{db}?mode=rw", uri=True, timeout=10)
    cur = con.cursor()
    page_size = cur.execute("PRAGMA page_size").fetchone()[0]
    page_cnt0 = cur.execute("PRAGMA page_count").fetchone()[0]
    print(f"页     : page_size={page_size} page_count={page_cnt0}")

    # 行数：优先用小表 bar_meta 汇总（daily_bar 的 COUNT(*) 要整表扫）
    n_rows, n_src = None, "bar_meta 汇总"
    try:
        n_rows = cur.execute("SELECT SUM(rows) FROM bar_meta").fetchone()[0]
    except Exception:                                          # noqa: BLE001
        n_src = "daily_bar 实测（慢）"
    if not n_rows:
        t = time.perf_counter()
        n_rows = cur.execute("SELECT COUNT(*) FROM daily_bar").fetchone()[0]
        print(f"         （bar_meta 无汇总，改用 COUNT(*) 实测 {time.perf_counter() - t:.1f}s）")
    n_qfq = None
    try:
        n_qfq = cur.execute("SELECT SUM(rows) FROM bar_meta WHERE adjust='qfq'").fetchone()[0]
    except Exception:                                          # noqa: BLE001
        pass
    print(f"行数   : {n_rows:,} 行（来源：{n_src}）；其中 qfq 约 {n_qfq:,} 行" if n_qfq
          else f"行数   : {n_rows:,} 行（来源：{n_src}）")

    info = _index_info(con, args.name)
    sql = (f"DROP INDEX IF EXISTS {args.name}" if args.drop
           else f"CREATE INDEX IF NOT EXISTS {args.name} ON daily_bar({args.cols})")

    print(f"\n将执行 : {sql}")
    print(f"现有同名索引: {info if info else '无'}")

    if not args.drop:
        est = n_rows * BYTES_PER_ENTRY
        free = 0
        try:
            import shutil
            free = shutil.disk_usage(str(db.parent)).free
        except Exception:                                      # noqa: BLE001
            pass
        print(f"体积预估: 索引约 {_human(est)}（≈ {n_rows:,} 行 × {BYTES_PER_ENTRY}B 粗估，"
              f"建成后按实测汇报）；所在盘可用 {_human(free)}")
        if free and free < est * 1.5:
            print(f"          [警告] 可用空间不足预估的 1.5 倍（{_human(est * 1.5)}），"
                  f"SQLite 建索引需要临时空间，建议先清理磁盘再 --apply")
        print(f"预期收益: 所有「按 date 切片」的查询可走索引；{HOT_SAVINGS}")

    if not args.apply:
        print("\n[dry-run] 未做任何修改。确认无误后加 --apply 执行"
              "（先用 --db <副本路径> 验证收益更稳）。")
        con.close()
        return 0

    t = time.perf_counter()
    try:
        cur.execute(sql)
        con.commit()
    except Exception as e:                                     # noqa: BLE001
        con.close()
        print(f"\n**FAIL：执行失败** {type(e).__name__}: {e}\n{_WHEN_SAFE}")
        return 4
    el = time.perf_counter() - t
    if args.analyze:
        try:
            cur.execute("ANALYZE daily_bar")
            con.commit()
        except Exception as e:                                 # noqa: BLE001
            print(f"[warn] ANALYZE 失败（不影响索引）：{e}")
    page_cnt1 = cur.execute("PRAGMA page_count").fetchone()[0]
    print(f"\n完成    : {sql}  用时 {el:.1f}s")
    con.close()
    size1 = _size(db)
    print(f"体积变化: {_human(size0)} → {_human(size1)}（Δ {_human(size1 - size0)}）")
    print(f"页变化  : {page_cnt0} → {page_cnt1}（Δ {page_cnt1 - page_cnt0} 页）")
    if args.drop:
        print("已回滚（索引删除）。")
        return 0

    # 建成后验证：热点 SQL 必须走新索引（否则说明规划器没用上）
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10)
    c = con.cursor()
    print("\n--- 建成后 EXPLAIN QUERY PLAN（应出现新索引名）---")
    bad = 0
    for label, q in HOT_SQL:
        plan = [r[3] for r in c.execute("EXPLAIN QUERY PLAN " + q)]
        used = any(args.name in p for p in plan)
        bad += 0 if used else 1
        print(f"  [{label}] {'[OK] 走新索引' if used else '[!!] 未用新索引'}: {plan}")
    con.close()
    if bad:
        print("  [!!] 有查询没用上新索引——可能是规划器缺统计信息，可加 --analyze 重试；"
              "即便如此索引也不会让查询变慢。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
