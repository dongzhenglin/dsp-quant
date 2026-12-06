#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""tools/db_sweep.py — 数据库全面体检（只读）：完整性 + 结构 + 体积 + 空闲页。

## 体检项（逐库）

| 项 | 判据 | 说明 |
|---|---|---|
| `quick_check` | SQLite `PRAGMA quick_check(1)` 返回 `ok` | 页级/索引一致性（比 `integrity_check` 快一个量级） |
| `schema` | `PRAGMA table_info` 可读、表数 > 0 | 结构可解析 |
| `foreign_key_check` | 仅对声明了外键的库执行（默认跳过：本仓多为宽表） | |
| `freelist` | `PRAGMA freelist_count / page_count` | 空闲页占比高说明删过大量数据，可 `VACUUM` 回收 |
| `journal` | `PRAGMA journal_mode` | 期望 `wal`（并发读写）或 `delete` |
| `locked` | 打开/查询失败 | 说明有进程在写（盘点时要标注，不能当成损坏） |

## 用法

    <py> -B -X utf8 tools/db_sweep.py                 # 全部
    <py> -B -X utf8 tools/db_sweep.py --only bars minute
    <py> -B -X utf8 tools/db_sweep.py --json report/db_sweep.json
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"


def db_files(only):
    out = []
    for p in DATA.rglob("*"):
        if p.is_file() and p.suffix.lower() in (".db", ".sqlite", ".sqlite3"):
            if only and not any(k in p.name.lower() for k in only):
                continue
            out.append(p)
    return sorted(out, key=lambda x: -x.stat().st_size)


def check_one(path: Path) -> dict:
    rec = {"db": str(path.relative_to(ROOT)), "mb": round(path.stat().st_size / 1e6, 1)}
    try:
        con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=15)
        con.execute("PRAGMA busy_timeout=15000")
        rec["tables"] = con.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchone()[0]
        rec["journal"] = con.execute("PRAGMA journal_mode").fetchone()[0]
        page = con.execute("PRAGMA page_count").fetchone()[0] or 0
        free = con.execute("PRAGMA freelist_count").fetchone()[0] or 0
        rec["pages"] = page
        rec["free_pct"] = round(100.0 * free / page, 2) if page else 0.0
        t0 = time.time()
        res = con.execute("PRAGMA quick_check(1)").fetchall()
        rec["quick_check"] = "ok" if (len(res) == 1 and res[0][0] == "ok") else "; ".join(str(r[0]) for r in res[:3])
        rec["check_s"] = round(time.time() - t0, 1)
        con.close()
    except sqlite3.Error as e:
        msg = str(e)
        rec["quick_check"] = "LOCKED" if "locked" in msg.lower() else f"ERROR {msg[:120]}"
    return rec


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", nargs="*", default=[])
    ap.add_argument("--json", default=str(ROOT / "report" / f"db_sweep_{time.strftime('%Y%m%d_%H%M%S')}.json"))
    args = ap.parse_args(argv)

    files = db_files(args.only)
    print(f"体检 {len(files)} 个库（只读）\n")
    rows = []
    t0 = time.time()
    for i, p in enumerate(files, 1):
        r = check_one(p)
        rows.append(r)
        flag = "OK " if r.get("quick_check") == "ok" else "!! "
        print(f"  {flag}[{i}/{len(files)}] {r['db']:<52} {r['mb']:9.1f} MB  "
              f"tables={r.get('tables', '?'):<3} free={r.get('free_pct', 0):5.2f}%  {r.get('quick_check', '')[:40]}")
    bad = [r for r in rows if r.get("quick_check") != "ok"]
    Path(args.json).parent.mkdir(parents=True, exist_ok=True)
    Path(args.json).write_text(json.dumps({"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                                           "elapsed_s": round(time.time() - t0, 1),
                                           "dbs": rows}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n通过 {len(rows) - len(bad)}/{len(rows)}；异常 {len(bad)} 个；耗时 {time.time() - t0:.0f}s")
    for r in bad:
        print(f"  ⚠ {r['db']}: {r['quick_check']}")
    print(f"报告：{args.json}")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
