# -*- coding: utf-8 -*-
"""tools/pull_from_peer.py — 从**同网另一台机器**只读拉取本机缺失的行，并入本地库（R708）

场景（业主 2026-11-29）：「另一台电脑有对应的系统和数据，请打通两台电脑，把本地缺失的数据迁过来。」

设计原则（按 AGENTS 数据边界执行）
--------------------------------
1. **只补不覆盖**：只用 `INSERT OR IGNORE`；本机已有的行一个字节都不改写（本地可能更新/口径不同）。
2. **只拉缺口**：默认读最新 `output/report/gap_audit_*.json`，按每张表的**缺失区间**去对端取数；
   也可 `--table` 指定、`--since/--until` 覆盖区间。
3. **对端只读**：源库一律 `mode=ro`；若对端有 `-wal`（正在写），先把 `db + -wal + -shm` 拷到
   `_tmp/peer_snapshot/` 再读（否则会漏掉 WAL 里未 checkpoint 的新行）。
4. **结构先对齐**：列集合必须兼容（本机列 ⊆ 对端列或反之取交集），不一致就**跳过并报红**，不硬塞。
5. **可复盘**：每表输出「对端命中 / 实际插入 / 冲突忽略 / 耗时」，最后写
   `output/report/peer_pull_<ts>.json`；`--verify` 再跑一次缺口体检复核。

用法
----
    # 先看要拉什么（不写库）
    python tools/pull_from_peer.py --peer-root '\\\\192.168.31.55\\d$\\DEEPSEEK\\DSHQuant\\data\\cache' --dry-run
    # 真拉（默认只处理缺口清单里的表）
    python tools/pull_from_peer.py --peer-root '...' 
    # 只拉某几张表 / 指定区间
    python tools/pull_from_peer.py --peer-root '...' --table 'lhb_full.db::lhb_dept_daily' --since 2026-10-09 --until 2026-10-19
退出码：0 全部成功（含无缺口）/ 1 有表失败 / 2 前置条件不成立
"""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

CACHE = BASE / "data" / "cache"
SNAP = BASE / "_tmp" / "peer_snapshot"
REPORT = BASE / "output" / "report"

DATE_HINTS = ("trade_date", "trade_time", "date", "as_of", "period", "month", "end_date",
              "ann_date", "notice_date", "report_date", "stat_date", "change_date",
              "publish_date", "asof", "day", "ts", "updated_at")


def log(m):
    print(f"[{datetime.now():%H:%M:%S}] {m}", flush=True)


def ro(p: Path) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True, timeout=30)
    con.row_factory = sqlite3.Row
    return con


def tables(con) -> list:
    return [r[0] for r in con.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]


def cols(con, t) -> list:
    return [r[1] for r in con.execute(f'PRAGMA table_info("{t}")')]


def date_col(con, t) -> str | None:
    have = set(cols(con, t))
    for c in DATE_HINTS:
        if c in have:
            return c
    return None


def peer_db_for(peer_root: Path, db_name: str) -> Path | None:
    p = peer_root / db_name
    return p if p.exists() else None


def snapshot_if_wal(p: Path) -> Path:
    """对端库有 -wal 时先整组拷到本地再读（只读挂载读不到 WAL 里的新行）"""
    wal = Path(str(p) + "-wal")
    if not wal.exists() or wal.stat().st_size == 0:
        return p
    # ★大库不整组拷贝：bars.db/minute.db 动辄 11~45 GB，拷到本地只为读 WAL 不值得
    #   ⇒ 超过 300 MB 就直接只读打开（WAL 里未 checkpoint 的行可能读不到，日志里说清楚）
    if p.stat().st_size > 300 * 1024 * 1024:
        log(f"  对端 {p.name} 有 WAL 但库 {p.stat().st_size/1073741824:.1f}GB 太大 → 直接只读打开"
            f"（WAL 尾部可能读不到，必要时先在对端 checkpoint）")
        return p
    SNAP.mkdir(parents=True, exist_ok=True)
    dst = SNAP / p.name
    for src in (p, wal, Path(str(p) + "-shm")):
        if src.exists():
            shutil.copy2(src, SNAP / src.name)
    log(f"  对端 {p.name} 有 WAL({wal.stat().st_size/1024:.0f}KB) → 已快照到 {dst}")
    return dst


def gap_targets(only=None) -> list:
    """从最新缺口清单取 (db, table, min, max)；无清单返回空"""
    js = sorted(REPORT.glob("gap_audit_*.json"), key=lambda q: q.stat().st_mtime)
    if not js:
        return []
    d = json.loads(js[-1].read_text(encoding="utf-8"))
    out = []
    for it in (d.get("items") or []):
        if not (it.get("missing_days") or 0):
            continue
        key = f"{it.get('db')}::{it.get('table')}"
        if only and key not in only:
            continue
        out.append({"db": it["db"], "table": it["table"], "key": key,
                    "min": it.get("min"), "max": it.get("max"),
                    "ranges": it.get("missing_ranges") or ""})
    return out


def merge_table(local_db: Path, peer_db: Path, table: str, since: str, until: str,
                dry: bool, limit: int = 0) -> dict:
    """把对端 [since, until] 区间里本机没有的行插进来；返回统计"""
    out = {"local": str(local_db), "peer": str(peer_db), "table": table,
           "since": since, "until": until, "peer_rows": 0, "inserted": 0,
           "skipped": 0, "error": "", "seconds": 0.0}
    t0 = time.time()
    src = None
    try:
        src = ro(snapshot_if_wal(peer_db))
        if table not in tables(src):
            out["error"] = "对端没有这张表"
            return out
        dc = date_col(src, table)
        if not dc:
            out["error"] = "对端这张表没有可识别的日期列"
            return out
        pcols = cols(src, table)
        dst = sqlite3.connect(local_db, timeout=60)
        dst.execute("PRAGMA busy_timeout=60000")
        try:
            lcols = cols(dst, table)
            common = [c for c in lcols if c in pcols]
            if not common:
                out["error"] = "列集合不兼容（无交集）"
                return out
            missing_local = [c for c in pcols if c not in lcols]
            if missing_local[:3]:
                out["note"] = "对端多出列（忽略）：" + ",".join(missing_local[:5])
            sql = (f'SELECT {",".join(common)} FROM "{table}" WHERE substr(CAST("{dc}" AS TEXT),1,10) '
                   f'BETWEEN ? AND ?')
            if limit:
                sql += f" LIMIT {int(limit)}"
            rows = src.execute(sql, (since, until)).fetchall()
            out["peer_rows"] = len(rows)
            if dry or not rows:
                return out
            ph = ",".join("?" * len(common))
            ins = f'INSERT OR IGNORE INTO "{table}" ({",".join(common)}) VALUES ({ph})'
            before = dst.total_changes
            dst.executemany(ins, [tuple(r) for r in rows])
            dst.commit()
            out["inserted"] = dst.total_changes - before
            out["skipped"] = len(rows) - out["inserted"]
        finally:
            dst.close()
    except Exception as e:                                    # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {str(e)[:160]}"
    finally:
        if src is not None:
            src.close()
        out["seconds"] = round(time.time() - t0, 2)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--local-root", default="",
                    help="本机 data/cache 目录（默认；测试时可指向沙箱副本）")
    ap.add_argument("--peer-root", required=True,
                    help=r"对端 data/cache 目录（UNC 或本地挂载），如 \\192.168.31.55\d$\DEEPSEEK\DSHQuant\data\cache")
    ap.add_argument("--table", action="append", default=[], help="只处理这些 db::table（可重复）")
    ap.add_argument("--since", default="", help="覆盖缺口起点 YYYY-MM-DD")
    ap.add_argument("--until", default="", help="覆盖缺口终点 YYYY-MM-DD")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int, default=0, help="每表最多取多少行（冒烟）")
    ap.add_argument("--verify", action="store_true", help="拉完跑一次缺口体检复核")
    args = ap.parse_args(argv)

    peer = Path(args.peer_root)
    try:
        if not peer.exists():
            log(f"对端路径不可达：{peer}")
            log("提示：先 `net use \\\\<ip>\\d$ /user:<user> <pwd>` 或给共享目录")
            return 2
    except OSError as e:
        log(f"对端路径访问失败：{e}")
        return 2

    only = set(args.table) if args.table else None
    if args.table:
        targets = []
        for k in args.table:
            db, _, tb = k.partition("::")
            targets.append({"db": db, "table": tb, "key": k, "min": args.since or None,
                            "max": args.until or None, "ranges": ""})
    else:
        targets = gap_targets(only)
        if not targets:
            log("没有缺口清单里的表可拉（或清单为空）；用 --table 显式指定")
            return 0
    log(f"对端 {peer}；待处理 {len(targets)} 张表" + (" [dry-run]" if args.dry_run else ""))

    results, failed = [], 0
    for t in targets:
        _cache = Path(args.local_root) if args.local_root else CACHE
        local_db = _cache / t["db"]
        peer_db = peer_db_for(peer, t["db"])
        if not local_db.exists():
            log(f"  跳过 {t['key']}：本机没有 {t['db']}")
            failed += 1
            continue
        if peer_db is None:
            log(f"  跳过 {t['key']}：对端没有 {t['db']}")
            failed += 1
            continue
        since = args.since or t.get("min")
        until = args.until or t.get("max")
        if not since or not until:
            log(f"  跳过 {t['key']}：拿不到区间（--since/--until）")
            failed += 1
            continue
        r = merge_table(local_db, peer_db, t["table"], since, until, args.dry_run, args.limit)
        results.append(r)
        if r["error"]:
            failed += 1
            log(f"  XX {t['key']} [{since}~{until}] {r['error']}")
        else:
            log(f"  OK {t['key']} [{since}~{until}] 对端 {r['peer_rows']} 行 → 插入 {r['inserted']}"
                f"（忽略 {r['skipped']}）{r['seconds']}s")
        if r.get("note"):
            log(f"     {r['note']}")

    REPORT.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_p = REPORT / f"peer_pull_{ts}.json"
    out_p.write_text(json.dumps({"ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                                 "peer_root": str(peer), "dry_run": args.dry_run,
                                 "results": results}, ensure_ascii=False, indent=1),
                     encoding="utf-8")
    total_ins = sum(r["inserted"] for r in results)
    log(f"★汇总：{len(results)} 张表 / 插入 {total_ins} 行 / 失败 {failed} → {out_p.name}")
    if args.verify and not args.dry_run:
        log("复核：跑缺口体检（tools/audit_gaps.py）…")
        import subprocess
        rc = subprocess.call([sys.executable, str(BASE / "tools" / "audit_gaps.py"),
                              "--markdown", "output/report/gap_audit_latest.md"])
        log(f"体检退出码 {rc}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
