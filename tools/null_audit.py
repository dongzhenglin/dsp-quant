#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""tools/null_audit.py — 全库空值/NULL 体检（只读，不修改任何数据）。

## 做什么

遍历 `data/**/*.db`（SQLite），对**每张表的每一列**统计：
  · `null`  = 真正的 SQL NULL
  · `empty` = 空字符串（''，只对 TEXT 列统计——这是"看起来有值、实际没值"的常见形态）

一次扫描同时算完（`COUNT(*)` + 每列 `COUNT(col)` + TEXT 列的 `SUM(col='')`），
所以 62 GB 的库也就一遍顺序读。

## 输出

1. `report/null_audit_<ts>.json`：完整明细（库 → 表 → 列 → null/empty/行数）
2. 控制台：按"可疑程度"排序的 TOP 列表（行数够大且有空值的列）

## 用法

    <py> -B -X utf8 tools/null_audit.py                     # 全部库
    <py> -B -X utf8 tools/null_audit.py --only minute bars  # 只扫文件名含关键字的库
    <py> -B -X utf8 tools/null_audit.py --min-rows 1000 --top 60
    <py> -B -X utf8 tools/null_audit.py --skip-schemas       # 跳过 *_snapshot 等快照表

判据说明：本工具**只报数、不判定**。"该列是否必须有值"由数据契约（config/data_schema.yaml、
data_contract.py）决定，空值也可能是合法的（如退市股无当日行情、期权无 IV）。
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
REPORT = ROOT / "report"

SKIP_TABLE_HINTS = ("_bak", "_backup", "sqlite_", "_old", "_dup", "bak_")


def list_dbs(root: Path, only: List[str]) -> List[Path]:
    out = []
    for p in root.rglob("*"):
        if not p.is_file() or p.suffix.lower() not in (".db", ".sqlite", ".sqlite3", ".duckdb"):
            continue
        if only and not any(k.lower() in p.name.lower() for k in only):
            continue
        out.append(p)
    return sorted(out, key=lambda x: x.stat().st_size, reverse=True)


def table_names(con: sqlite3.Connection) -> List[str]:
    rows = con.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    ).fetchall()
    return [r[0] for r in rows if not any(h in r[0].lower() for h in SKIP_TABLE_HINTS)]


def columns(con: sqlite3.Connection, table: str) -> List[tuple]:
    return [(r[1], (r[2] or "").upper()) for r in con.execute(f'PRAGMA table_info("{table}")')]


def audit_table(con: sqlite3.Connection, table: str) -> Dict[str, Any]:
    cols = columns(con, table)
    if not cols:
        return {}
    sel = ["COUNT(*)"]
    aliases = []
    for i, (name, typ) in enumerate(cols):
        sel.append(f'COUNT("{name}")')
        aliases.append(("cnt", name))
        if typ in ("TEXT", "VARCHAR", "CHAR", "CLOB", ""):
            sel.append(f'SUM(CASE WHEN "{name}" = \'\' THEN 1 ELSE 0 END)')
            aliases.append(("empty", name))
    sql = f'SELECT {", ".join(sel)} FROM "{table}"'
    row = con.execute(sql).fetchone()
    if row is None:
        return {}
    total = int(row[0] or 0)
    out: Dict[str, Any] = {"rows": total, "columns": {}}
    idx = 1
    nulls: Dict[str, int] = {}
    empties: Dict[str, int] = {}
    for kind, name in aliases:
        val = row[idx]
        idx += 1
        if kind == "cnt":
            nulls[name] = total - int(val or 0)
        else:
            empties[name] = int(val or 0)
    for name, typ in cols:
        out["columns"][name] = {
            "type": typ,
            "null": nulls.get(name, 0),
            "empty": empties.get(name, 0),
        }
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="全库空值体检（只读）")
    ap.add_argument("--only", nargs="*", default=[], help="只扫文件名含这些关键字的库")
    ap.add_argument("--min-rows", type=int, default=1, help="忽略行数少于此值的表（默认 1）")
    ap.add_argument("--top", type=int, default=50, help="打印多少个可疑列")
    ap.add_argument("--json", default="", help="报告输出路径（默认 report/null_audit_<ts>.json）")
    ap.add_argument("--skip-schemas", action="store_true", help="跳过 *_snapshot / *_log 类表")
    args = ap.parse_args(argv)

    dbs = list_dbs(DATA, args.only)
    print(f"扫描 {len(dbs)} 个库（只读）\n")
    report: Dict[str, Any] = {"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                              "dbs": {}, "errors": []}
    findings: List[Dict[str, Any]] = []
    t_all = time.time()

    for i, db in enumerate(dbs, 1):
        size_mb = db.stat().st_size / 1e6
        t0 = time.time()
        entry: Dict[str, Any] = {"size_mb": round(size_mb, 1), "tables": {}}
        try:
            con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=30)
            con.execute("PRAGMA query_only=1")
            con.execute("PRAGMA busy_timeout=30000")
            for t in table_names(con):
                if args.skip_schemas and ("_snapshot" in t or t.endswith("_log")):
                    continue
                try:
                    info = audit_table(con, t)
                except sqlite3.Error as e:
                    entry["tables"][t] = {"error": str(e)[:120]}
                    continue
                if not info or info["rows"] < args.min_rows:
                    continue
                entry["tables"][t] = info
                for col, st in info["columns"].items():
                    bad = st["null"] + st["empty"]
                    if bad:
                        findings.append({
                            "db": db.name, "table": t, "column": col,
                            "type": st["type"], "rows": info["rows"],
                            "null": st["null"], "empty": st["empty"],
                            "rate": round(bad / info["rows"], 4),
                        })
            con.close()
        except sqlite3.Error as e:
            report["errors"].append({"db": str(db), "error": str(e)[:200]})
            print(f"  [{i}/{len(dbs)}] {db.name:<28} ERROR {str(e)[:60]}")
            continue
        report["dbs"][db.name] = entry
        rows = sum(t.get("rows", 0) for t in entry["tables"].values())
        print(f"  [{i}/{len(dbs)}] {db.name:<28} {size_mb:8.1f} MB  tables={len(entry['tables']):<3} "
              f"rows={rows:<12,} {time.time() - t0:5.1f}s")

    findings.sort(key=lambda f: (-f["rate"], -f["rows"]))
    report["findings"] = findings[:2000]
    report["elapsed_s"] = round(time.time() - t_all, 1)

    dest = Path(args.json) if args.json else REPORT / f"null_audit_{time.strftime('%Y%m%d_%H%M%S')}.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"\n=== 有空的列（按空值率降序，前 {args.top}）===")
    for f in findings[: args.top]:
        print(f"  {f['rate']*100:6.2f}%  {f['db']:<22} {f['table']:<26} {f['column']:<18} "
              f"null={f['null']:<9,} empty={f['empty']:<9,} rows={f['rows']:,}")
    print(f"\n共 {len(findings)} 个（库,表,列）组合含空值；报告 {dest}；耗时 {report['elapsed_s']}s")
    for e in report["errors"]:
        print(f"  ⚠ {e['db']}: {e['error']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
