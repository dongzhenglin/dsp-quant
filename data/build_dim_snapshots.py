# -*- coding: utf-8 -*-
"""data/build_dim_snapshots.py —— 成分/行业维度表的**按日快照累积** ★2026-10-03 新增

要解决的实测问题（审计 2026-10-03）
----------------------------------
`sector.db::index_weight`（2,800 行）、`sector.db::sector_member`（79,228 行）、
`instrument.db::instrument`（5,567 行 × 152 列）**都没有日期列、没有主键**。
把「今天的成分」套到历史上做回测 = **生存偏差 + 成分前视**。审计把这条列为 P0。

为什么必须先建累积、而不是先改消费者
------------------------------------
这些表是**每日覆盖**的快照（`sector_member` 由 `scripts/build_ths_sector_pool.py` /
`scripts/build_sector_pool.py` 产出并整表替换）。所以：

  · 今天之前的历史成分**已经丢失、不可回补** —— 没有任何上游会给「2018 年的沪深300
    成分」这种历史口径；
  · 因此**每拖一天就永久少一天**。指数估值（`index_valuation`）就是这么丢掉了
    8.5 个月（2026-01-21~2026-10-01），事后完全无法弥补。

所以本脚本**只做加法**：把当前快照按 `asof` 另存到**新的快照表**，不改动原表结构、
不改变任何既有消费者的行为。等历史攒起来之后，再去把消费者切到 as-of 查询
（那时 `data/industry_asof.py` 已经给了行业侧的先例与工具）。

产出（新表，均在原库内，不动原表）
----------------------------------
  sector.db::index_weight_snapshot   PK(asof, index_code, code)
  sector.db::sector_member_snapshot  PK(asof, sector_code, code)
  instrument.db::instrument_snapshot PK(asof, Symbol)   ← 只存历史敏感的列，不存全 152 列

`asof` 取**当天日期**（本地），代表「这一天该表的成分是这样的」。

用法
----
  python data/build_dim_snapshots.py                # 累积今天的快照（幂等）
  python data/build_dim_snapshots.py --status       # 看攒了多少天
  python data/build_dim_snapshots.py --dry-run      # 只看会写什么
  python data/build_dim_snapshots.py --asof 2026-10-03   # 指定日期（补录用）
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
CACHE = BASE / "data" / "cache"

# (库文件, 原表, 快照表, 主键列, 要复制的列或 None=全部)
SNAPSHOTS: tuple[tuple[str, str, str, tuple[str, ...], tuple[str, ...] | None], ...] = (
    ("sector.db", "index_weight", "index_weight_snapshot",
     ("index_code", "code"), None),
    ("sector.db", "sector_member", "sector_member_snapshot",
     ("sector_code", "code"), None),
    # instrument 有 152 列，逐日全存会迅速膨胀（5,567 × 152 × 365）。
    # 只保留**历史敏感**的那些：ST/指数归属/两融/沪港通/退市 + 市值 + 快照日。
    ("instrument.db", "instrument", "instrument_snapshot",
     ("Symbol",),
     ("Symbol", "IsSTGP", "BelongHS300", "BelongRZRQ", "BelongHSGT", "IsQuitGP",
      "Zsz", "Ltsz", "HqDate", "StaticPE_TTM", "PB_MRQ")),
)


def _conn(db: str, write: bool = False) -> sqlite3.Connection:
    p = CACHE / db
    if write:
        con = sqlite3.connect(str(p), timeout=60)
        con.execute("PRAGMA busy_timeout=60000")
        return con
    return sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True, timeout=30)


def _cols(con, table: str) -> list[str]:
    return [r[1] for r in con.execute(f'PRAGMA table_info("{table}")')]


def _exists(con, name: str) -> bool:
    return con.execute("SELECT COUNT(*) FROM sqlite_master WHERE name=?", (name,)).fetchone()[0] > 0


def snapshot(asof: str, dry: bool, out=print) -> int:
    rc = 0
    for db, src, dst, keys, cols in SNAPSHOTS:
        p = CACHE / db
        if not p.exists():
            out(f"  !! 缺库 {db}，跳过 {src}")
            continue
        con = _conn(db, write=not dry)
        try:
            if not _exists(con, src):
                out(f"  !! 缺表 {db}::{src}，跳过")
                rc = 1
                continue
            src_cols = _cols(con, src)
            use = list(cols) if cols else src_cols
            missing = [c for c in use if c not in src_cols]
            if missing:
                out(f"  !! {src} 缺列 {missing}，跳过")
                rc = 1
                continue
            n_src = con.execute(f'SELECT COUNT(*) FROM "{src}"').fetchone()[0]
            if dry:
                out(f"  [dry] {db}::{src} {n_src} 行 → {dst}(asof={asof}) "
                    f"列={use if cols else f'{len(src_cols)} 列全量'}")
                continue
            # 建表：asof + 源列（类型交给 SQLite 动态）
            collist = ", ".join(f'"{c}"' for c in use)
            createlist = ", ".join(f'"{c}"' for c in use + ["asof"])
            con.execute(f'CREATE TABLE IF NOT EXISTS "{dst}" AS '
                        f'SELECT {collist}, CAST(NULL AS TEXT) AS asof FROM "{src}" WHERE 0')
            # 补 asof 列（若表已存在但建表时漏了）
            if "asof" not in _cols(con, dst):
                con.execute(f'ALTER TABLE "{dst}" ADD COLUMN asof TEXT')
            # 唯一索引 ⇒ 幂等：同一天重跑只覆盖，不重复
            idx = f"ux_{dst}_pk"
            con.execute(f'CREATE UNIQUE INDEX IF NOT EXISTS {idx} ON "{dst}"'
                        f'({", ".join(use + ["asof"])})')
            t0 = time.time()
            con.execute(f'DELETE FROM "{dst}" WHERE asof=?', (asof,))
            con.execute(f'INSERT INTO "{dst}" ({collist}, asof) '
                        f'SELECT {collist}, ? FROM "{src}"', (asof,))
            con.commit()
            n_dst = con.execute(f'SELECT COUNT(*) FROM "{dst}"').fetchone()[0]
            n_day = con.execute(f'SELECT COUNT(*) FROM "{dst}" WHERE asof=?', (asof,)).fetchone()[0]
            ok = "✓" if n_day == n_src else "✗ 行数不符"
            out(f"  {ok} {db}::{dst} asof={asof} 写入 {n_day} 行（源 {n_src}，"
                f"累计 {n_dst}）{time.time()-t0:.1f}s")
            if n_day != n_src:
                rc = 1
        except Exception as e:
            out(f"  !! {db}::{src} 失败：{type(e).__name__}: {str(e)[:120]}")
            rc = 1
        finally:
            con.close()
    return rc


def status(out=print) -> int:
    out(f"{'快照表':34s} {'天数':>5s} {'行数':>10s} {'最早':>12s} {'最新':>12s}")
    out("-" * 84)
    for db, src, dst, keys, cols in SNAPSHOTS:
        p = CACHE / db
        if not p.exists():
            out(f"{db}::{dst:28s} 库缺失")
            continue
        try:
            con = _conn(db)
            if not _exists(con, dst):
                out(f"{db}::{dst:28s} {'—':>5s}  未建")
                con.close()
                continue
            n, days, lo, hi = con.execute(
                f'SELECT COUNT(*), COUNT(DISTINCT asof), MIN(asof), MAX(asof) FROM "{dst}"'
            ).fetchone()
            con.close()
            out(f"{db}::{dst:28s} {days or 0:5d} {n or 0:10d} {str(lo or '—'):>12s} {str(hi or '—'):>12s}")
        except Exception as e:
            out(f"{db}::{dst:28s} 读取失败 {e}")
    # 缺口提示：快照的时间连续性
    out("")
    for db, src, dst, keys, cols in SNAPSHOTS:
        p = CACHE / db
        if not p.exists():
            continue
        try:
            con = _conn(db)
            if not _exists(con, dst):
                con.close()
                continue
            rows = [r[0] for r in con.execute(
                f'SELECT DISTINCT asof FROM "{dst}" ORDER BY asof')]
            con.close()
            if len(rows) >= 2:
                from datetime import date as _d
                gaps = []
                for a, b in zip(rows, rows[1:]):
                    try:
                        da = _d.fromisoformat(a)
                        db_ = _d.fromisoformat(b)
                    except Exception:
                        continue
                    if (db_ - da).days > 1:
                        gaps.append(f"{a}→{b}")
                if gaps:
                    out(f"  ⚠ {dst} 有 {len(gaps)} 处日期断档：{gaps[:5]}")
        except Exception:
            pass
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="成分/行业维度按日快照累积")
    ap.add_argument("--asof", default=None, help="快照日期（默认今天）")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--status", action="store_true")
    args = ap.parse_args(argv)
    if args.status:
        return status()
    asof = args.asof or datetime.now().strftime("%Y-%m-%d")
    print(f"[dim-snapshot] asof={asof} {'(dry-run)' if args.dry_run else ''}")
    return snapshot(asof, args.dry_run)


if __name__ == "__main__":
    raise SystemExit(main())
