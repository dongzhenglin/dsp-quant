# -*- coding: utf-8 -*-
"""data/audit_asset_coverage.py — 按「数据资产登记」逐项实测覆盖（起始时间 / 最新时间 / 行数）。

★为什么有它：2026-10-04「全历史缺失数据」补全作业需要一把**可复跑的尺子**，
把「每个数据资产到底从哪天到哪天、多少行、主体多少」变成实测数字，而不是手抄文档。
与 `data/audit_history_coverage.py`（手工维护的被审清单）的分工：
本脚本**从登记表读资产**（`数据源软件/config/dshquant_map.yaml`），登记了什么就实测什么
（符合 AGENTS.md「会变的东西必须放配置，代码只做读取与分发」）⇒ 新增域/资产自动进入体检。

用法：
    python data/audit_asset_coverage.py                    # 全量体检（默认同时输出 JSON）
    python data/audit_asset_coverage.py --only daily_bar,minute_bar
    python data/audit_asset_coverage.py --json logs/asset_coverage.json --md report/asset_coverage.md
    python data/audit_asset_coverage.py --no-count          # 跳过 COUNT(*)（大库更快，只给起止）

口径与纪律：
    · **只读**打开（`mode=ro`）；★不要用 `immutable=1`（对正在写入的库会 torn read）。
    · 日期列**自动探测**（优先精确列名，其次包含 date/day/time/period 的列）；
      一个资产可命中多列时全部列出，避免"取错列得出错起止"。
    · 相对路径按 `dshquant_map.yaml::dshquant_root` 解析（不写死本机绝对路径）。
    · 目录型资产（parquet/zip 等）给**文件数 + mtime 区间 + 文件名里的日期区间**。
    · 任何失败如实记为 error，不猜、不填 0。
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

try:
    import yaml
except Exception:  # noqa: BLE001
    yaml = None

# ★R45：原为「先试硬编码旧根、不存在才回退同级目录」—— 旧根下也可能有**桩文件**命中，
#   故改为**同级目录优先**（确定性解析，不看磁盘碰运气）。
MAP = Path(__file__).resolve().parent.parent.parent / "数据源软件" / "config" / "dshquant_map.yaml"

# 日期列优先级：精确名排前，模糊匹配排后
EXACT = ["date", "trade_date", "trade_time", "end_date", "period", "asof", "as_of",
         "ann_date", "report_date", "snap_date", "stat_date", "month", "dt", "day", "time",
         "start_date", "update_date", "publish_date", "notice_date", "biz_date", "trade_day"]
FUZZ = re.compile(r"(date|_dt$|^dt|time|period|month|day|asof|as_of)", re.I)
DATERE = re.compile(r"(19|20)\d{6}|(19|20)\d{2}-\d{2}-\d{2}")


def resolve(root: Path, rel: str) -> Path:
    s = rel.replace("\\", "/")
    if re.match(r"^[A-Za-z]:", s):
        return Path(s)
    return root / s


def datestr(v) -> str:
    if v is None:
        return ""
    s = str(v)
    if len(s) >= 10 and s[4] == "-":
        return s[:10]
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:]}"
    return s[:19]


def pick_date_cols(cols: list[str]) -> list[str]:
    low = {c.lower(): c for c in cols}
    out = [low[e] for e in EXACT if e in low]
    for c in cols:
        if c in out:
            continue
        if FUZZ.search(c):
            out.append(c)
    return out[:4]


def inspect_db(path: Path, only_table: str | None, do_count: bool) -> list[dict]:
    rows = []
    try:
        con = sqlite3.connect("file:%s?mode=ro" % path.as_posix(), uri=True, timeout=60)
        con.execute("PRAGMA busy_timeout=60000")
    except Exception as e:  # noqa: BLE001
        return [{"table": only_table or "*", "error": f"open: {str(e)[:120]}"}]
    try:
        tabs = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        if only_table:
            tabs = [t for t in tabs if t == only_table]
        for t in tabs:
            rec = {"table": t}
            try:
                cols = [r[1] for r in con.execute('PRAGMA table_info("%s")' % t)]
                rec["cols"] = len(cols)
                dc = pick_date_cols(cols)
                rec["date_cols"] = dc
                if do_count:
                    rec["rows"] = con.execute('SELECT COUNT(*) FROM "%s"' % t).fetchone()[0]
                for c in dc:
                    try:
                        mn, mx, n = con.execute(
                            'SELECT MIN("%s"), MAX("%s"), COUNT(DISTINCT "%s") FROM "%s"' % (c, c, c, t)).fetchone()
                        rec.setdefault("ranges", {})[c] = [datestr(mn), datestr(mx), n]
                    except Exception as e:  # noqa: BLE001
                        rec.setdefault("ranges", {})[c] = ["ERR", str(e)[:60], None]
            except Exception as e:  # noqa: BLE001
                rec["error"] = str(e)[:120]
            rows.append(rec)
    except Exception as e:  # noqa: BLE001
        rows.append({"table": only_table or "*", "error": str(e)[:160]})
    finally:
        con.close()
    return rows


def inspect_dir(path: Path) -> dict:
    if not path.exists():
        return {"exists": False}
    files = [p for p in path.rglob("*") if p.is_file()]
    if not files:
        return {"exists": True, "files": 0}
    mts = sorted(p.stat().st_mtime for p in files)
    days = set()
    for p in files[:20000]:
        for m in DATERE.findall(str(p)):
            d = m[0] if isinstance(m, tuple) else m
            days.add(d.replace("-", ""))
    ds = sorted(days)
    return {"exists": True, "files": len(files),
            "bytes": sum(p.stat().st_size for p in files),
            "mtime_min": datetime.fromtimestamp(mts[0]).strftime("%Y-%m-%d %H:%M"),
            "mtime_max": datetime.fromtimestamp(mts[-1]).strftime("%Y-%m-%d %H:%M"),
            "name_date_min": datestr(ds[0]) if ds else "",
            "name_date_max": datestr(ds[-1]) if ds else ""}


def main() -> int:
    ap = argparse.ArgumentParser(description="按登记表实测数据资产覆盖（只读）")
    ap.add_argument("--only", default="", help="只体检这些数据域（逗号分隔）")
    ap.add_argument("--json", default="")
    ap.add_argument("--md", default="")
    ap.add_argument("--no-count", action="store_true", help="跳过 COUNT(*)（更快）")
    ap.add_argument("--map", default=str(MAP))
    args = ap.parse_args()

    spec = yaml.safe_load(open(args.map, encoding="utf-8"))
    # ★R45：缺省值改为**本仓根**（原硬编码旧根）
    root = Path(spec.get("dshquant_root") or Path(__file__).resolve().parent.parent)
    only = {x.strip() for x in args.only.split(",") if x.strip()}
    out = []
    for dom in spec["domains"]:
        if only and dom["id"] not in only:
            continue
        for a in dom.get("assets") or []:
            a = str(a)
            note = ""
            if "（" in a:            # 形如 sector.db::tbl（说明）
                a, note = a.split("（", 1)
                note = note.rstrip("）")
            if "::" in a:
                rel, tbl = a.split("::", 1)
            else:
                rel, tbl = a, None
            p = resolve(root, rel)
            entry = {"domain": dom["id"], "asset": rel, "table": tbl, "note": note, "path": str(p)}
            if not p.exists():
                entry["error"] = "not found"
            elif p.is_dir():
                entry.update(inspect_dir(p))
            elif p.suffix.lower() in (".db", ".sqlite", ".sqlite3"):
                entry["tables"] = inspect_db(p, tbl, not args.no_count)
                entry["mb"] = round(p.stat().st_size / 1048576, 1)
            else:
                st = p.stat()
                entry.update({"exists": True, "files": 1, "bytes": st.st_size,
                              "mtime_max": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M")})
                days = sorted({(m[0] if isinstance(m, tuple) else m).replace("-", "")
                               for m in DATERE.findall(p.name)})
                entry["name_date_min"] = datestr(days[0]) if days else ""
                entry["name_date_max"] = datestr(days[-1]) if days else ""
            out.append(entry)
            # 进度
            head = f"{dom['id']:>18s} | {rel}"
            if entry.get("error"):
                print(f"{head}  !! {entry['error']}", flush=True)
            elif "tables" in entry:
                for t in entry["tables"]:
                    rg = "; ".join(f"{k}={v[0]}~{v[1]}" for k, v in (t.get("ranges") or {}).items())
                    print(f"{head}::{t.get('table')}  rows={t.get('rows')}  {rg}", flush=True)
            else:
                print(f"{head}  files={entry.get('files')} {entry.get('name_date_min')}~{entry.get('name_date_max')}", flush=True)

    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
        print("\nJSON →", args.json)
    if args.md:
        L = ["# 数据资产覆盖实测（audit_asset_coverage.py）", "",
             f"> 实测时间 {datetime.now():%Y-%m-%d %H:%M}；来源 {args.map}", "",
             "| 域 | 资产 | 表 | 行数 | 起始 | 最新 | 备注 |", "|---|---|---|---|---|---|---|"]
        for e in out:
            if "tables" in e:
                for t in e["tables"]:
                    rg = (t.get("ranges") or {})
                    if rg:
                        k0 = list(rg)[0]
                        mn, mx = rg[k0][0], rg[k0][1]
                    else:
                        mn = mx = "-"
                    L.append(f"| {e['domain']} | {e['asset']} | {t.get('table')} | {t.get('rows')} | {mn} | {mx} | {e.get('note','')} |")
            else:
                L.append(f"| {e['domain']} | {e['asset']} | - | {e.get('files')} 文件 | {e.get('name_date_min') or e.get('mtime_min','')} | {e.get('name_date_max') or e.get('mtime_max','')} | {e.get('error','')} |")
        Path(args.md).parent.mkdir(parents=True, exist_ok=True)
        Path(args.md).write_text("\n".join(L), encoding="utf-8")
        print("MD →", args.md)
    return 0


if __name__ == "__main__":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    raise SystemExit(main())
