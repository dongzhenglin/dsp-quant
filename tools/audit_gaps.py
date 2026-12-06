# -*- coding: utf-8 -*-
"""tools/audit_gaps.py — 全库体检：每个 DB / 表「缺哪些数据」的清单（只读）

业主用途（2026-11-28 R706）：「统计所有数据库、数据表，缺哪些数据，以列表形式展示，
缺失的数据类型、数据日期等，以便后续有针对性地补全数据。」

做法
----
1. 枚举 `data/cache/*.db`（跳过 0 字节 / `-bak` 备份），逐库取表（跳过 sqlite 内部表与 FTS 影子表）；
2. 每表**按列名+类型**挑日期列（`trade_time/date/period/month/end_date/ann_date/ts/…`），
   没有日期列的表归为「静态/无时序」，只报行数；
3. 用**交易日历**（`data.trade_calendar`）算「应有交易日 − 实际有行的日」= 缺日，
   并合并成连续区间；非日频（月/季/事件）用「应有期次」对比，只报缺期次个数；
4. 可补性判定：`validation/test_snapshot_gap_registry.py` 里登记的**快照域**（漏一天即永久缺口）
   标 `不可回补`；`config/data_coverage.yaml` 里 `semantics: snapshot` 的也标；其余标 `可回补`；
5. 输出：控制台清单（按缺日数降序）+ `output/report/gap_audit_<ts>.csv/.json` 与 Markdown 摘要。

纪律
----
· 只读连接一律 `data.ro_connect.connect_ro`（WAL 安全）；
· 大表（minute_1m 1.65 亿行 / daily_bar 3,890 万行）**不硬算**：`COUNT(*)` 用 progress_handler 限时 25 s，
  超时就退化成 `MAX(rowid)` 估算并标 `≈`；`COUNT(DISTINCT date)` 只在行数 < 300 万时精确算，否则从
  样本/包络推（标 `~`）——宁可标"估"，不谎报精确值。
· 一切"缺口"都以**交易日历**为准（数据边界第 7 条：as_of 不用系统日期）。
"""
from __future__ import annotations

import argparse
import csv
import json
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.cache import CACHE_DIR  # noqa: E402
from data.ro_connect import connect_ro  # noqa: E402
from data.trade_calendar import trading_days_between  # noqa: E402

REPORT_DIR = BASE / "output" / "report"
CACHE = CACHE_DIR

DATE_COLS = ("trade_time", "date", "trade_date", "day", "period", "month", "end_date",
             "ann_date", "notice_date", "report_date", "ts", "updated_at", "as_of", "dt")
SKIP_TABLES = ("sqlite_", "sqlite_stat")
# ★R706：账本/元数据表不是数据资产 —— 它们的"日期列"是锚点/记账，算缺日只会造假缺口
SKIP_EXACT = ("_nodata", "_units", "_lineage", "_meta", "_state", "_sync_state")
SKIP_PREFIX = ("_meta_", "_bak", "_backup", "_tmp_")
FTS_SUFFIX = ("_data", "_idx", "_content", "_docsize", "_config")


def _tables(con):
    out = []
    for (name,) in con.execute("SELECT name FROM sqlite_master WHERE type='table'"):
        if name.startswith(SKIP_TABLES) or name.endswith(FTS_SUFFIX):
            continue
        if name in SKIP_EXACT or name.startswith(SKIP_PREFIX) or name.endswith(("_bak", "_backup")):
            continue
        out.append(name)
    return sorted(out)


def _cols(con, t):
    return [(r[1], (r[2] or "").upper()) for r in con.execute(f'PRAGMA table_info("{t}")')]


def _pick_date_col(cols):
    names = [c for c, _ in cols]
    for cand in DATE_COLS:
        if cand in names:
            return cand
    return None


def _count(con, t, cap_s=25.0):
    """限时 COUNT(*)；超时退化为 MAX(rowid) 估算。返回 (n, exact)"""
    t0 = time.time()
    try:
        con.set_progress_handler(lambda: 1 if (time.time() - t0) > cap_s else 0, 20000)
        try:
            n = con.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
            return int(n), True
        finally:
            con.set_progress_handler(None, 0)
    except sqlite3.OperationalError as e:
        if "interrupt" not in str(e).lower():
            raise
    try:
        mx = con.execute(f'SELECT MAX(rowid) FROM "{t}"').fetchone()[0]
        return int(mx or 0), False
    except Exception:                                        # noqa: BLE001
        return 0, False


def _range(con, t, dc):
    """(min, max)；日期列可能是 text/int，统一取前 10 位字符比较前先看样本形态"""
    try:
        mn, mx = con.execute(f'SELECT MIN("{dc}"), MAX("{dc}") FROM "{t}"').fetchone()
        return (str(mn) if mn is not None else None, str(mx) if mx is not None else None)
    except Exception:                                        # noqa: BLE001
        return (None, None)


def _norm_day(v):
    """把各种日期写法归一到 YYYY-MM-DD；不是日期返回 None"""
    if v is None:
        return None
    s = str(v).strip()
    if len(s) >= 10 and s[4] in "-/" and s[7] in "-/":
        return s[:10].replace("/", "-")
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    if len(s) >= 6 and s[:4].isdigit() and s[4:6].isdigit():
        return f"{s[:4]}-{s[4:6]}-01"                        # 月频
    return None


def _days(con, t, dc, rows, exact):
    """实际有行的交易日集合；大表按包络/样本估计，返回 (set|None, note)"""
    if not exact or rows > 3_000_000:
        return None, "跳过逐日（行数过大）"
    try:
        days = set()
        for (v,) in con.execute(f'SELECT DISTINCT substr(CAST("{dc}" AS TEXT),1,10) FROM "{t}"'):
            d = _norm_day(v)
            if d:
                days.add(d)
        return days, ""
    except Exception as e:                                   # noqa: BLE001
        return None, f"逐日失败：{type(e).__name__}"


_RE_DATEARG = ("--start", "--end", "--since", "--date", "--as-of", "--asof", "--range", "--days")


def _refill_verdicts() -> dict:
    """db::table → {"cmd": [...], "note": "..."}；来自 config/gap_audit.yaml（页面同一份配置）"""
    out = {}
    try:
        import yaml
        cfg = yaml.safe_load((BASE / "config" / "gap_audit.yaml").read_text(encoding="utf-8")) or {}
        out = dict(cfg.get("refill") or {})
    except Exception:                                        # noqa: BLE001
        pass
    return out



def _writer_caps(writers: list) -> str:
    """看写入器脚本有没有「按日期回补」的参数：有 → 可回补；没有 → 待确认（多为快照域）"""
    for w in writers or []:
        q = Path(str(w)) if str(w).startswith(("data/", "tools/", "scripts/")) else None
        if not q:
            continue
        f = BASE / str(w)
        if not f.exists():
            continue
        try:
            txt = f.read_text(encoding="utf-8", errors="ignore")
        except Exception:                                    # noqa: BLE001
            continue
        hit = [a for a in _RE_DATEARG if f'"{a}"' in txt]
        if hit:
            return "可回补(" + "/".join(sorted(set(hit))) + ")"
    return "待确认(写入器无日期参数)"



def _writer_map():
    """库文件名 → (域 id, 中文名, 写入器脚本列表)；来自 数据源软件/config/dshquant_map.yaml"""
    out = {}
    p = Path(r"D:\DEEPSEEK\数据源软件\config\dshquant_map.yaml")
    try:
        import yaml
        cfg = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        for d in (cfg.get("domains") or []):
            assets = d.get("assets") or []
            writers = d.get("writers") or []
            for a in assets:
                name = Path(str(a)).name
                out.setdefault(name, (d.get("id") or "", d.get("name") or "", writers))
    except Exception:                                        # noqa: BLE001
        pass
    return out



def _snapshot_registry():
    """从守卫里读快照域登记（不可回补）：{table_key: 说明}"""
    out = {}
    p = BASE / "validation" / "test_snapshot_gap_registry.py"
    try:
        txt = p.read_text(encoding="utf-8")
        import re
        for m in re.finditer(r'"([a-z_0-9]+\.db::[a-z_0-9]+)":\s*\(', txt):
            out[m.group(1)] = "快照域（漏一天即永久缺口，登记在守卫里）"
    except Exception:                                        # noqa: BLE001
        pass
    return out


def _coverage_meta():
    """(db::table) → {"granularity","semantics","heat_mode"}；来自 config/data_coverage.yaml"""
    out = {}
    try:
        import yaml
        cfg = yaml.safe_load((BASE / "config" / "data_coverage.yaml").read_text(encoding="utf-8")) or {}
        disp = cfg.get("display") or {}
        for r in (cfg.get("datasets") or []):
            key = f"{r.get('db')}::{r.get('table')}"
            d = disp.get(r.get("key") or "") or {}
            out[key] = {"granularity": d.get("granularity") or "",
                        "semantics": d.get("semantics") or "",
                        "heat_mode": d.get("heat_mode") or ""}
    except Exception:                                        # noqa: BLE001
        pass
    return out


def audit(max_tables=0, tcap=25.0):
    global WM, RV
    WM = _writer_map()
    RV = _refill_verdicts()
    reg = _snapshot_registry()
    meta = _coverage_meta()
    dbs = sorted(p for p in CACHE.glob("*.db") if p.stat().st_size > 0 and "-bak" not in p.name)
    items, errors = [], []
    for db in dbs:
        try:
            con = connect_ro(str(db), timeout=30)
        except Exception as e:                               # noqa: BLE001
            errors.append(f"{db.name}: 打不开 {type(e).__name__}: {str(e)[:60]}")
            continue
        try:
            for t in _tables(con):
                cols = _cols(con, t)
                dc = _pick_date_col(cols)
                rows, exact = _count(con, t, tcap)
                _w = WM.get(db.name) or ("", "", [])
                item = {"db": db.name, "table": t, "domain": _w[1], "writer": (",".join(_w[2])[:80]),
                        "date_col": dc, "rows": rows,
                        "rows_exact": exact, "min": None, "max": None,
                        "present_days": None, "expected_days": None, "missing_days": None,
                        "missing_ranges": "", "granularity": "静态/无时序",
                        "recoverable": "", "note": ""}
                key = f"{db.name}::{t}"
                if not dc:
                    items.append(item)
                    continue
                try:
                    mn, mx = _range(con, t, dc)
                    item["min"], item["max"] = _norm_day(mn), _norm_day(mx)
                except Exception as e:                       # noqa: BLE001
                    item["note"] = f"日期列取值异常：{type(e).__name__}"
                    items.append(item)
                    continue
                days, note = _days(con, t, dc, rows, exact)
                item["note"] = note
                if not item["min"] or not item["max"]:
                    items.append(item)
                    continue
                # 粒度：按月/季/日的表统一用「应有交易日」比；月频表用自然月比
                try:
                    span_days = (datetime.strptime(item["max"], "%Y-%m-%d")
                                 - datetime.strptime(item["min"], "%Y-%m-%d")).days + 1
                except ValueError:
                    item["note"] = f"日期格式异常：min={item['min']} max={item['max']}"
                    items.append(item)
                    continue
                dense = (len(days) / span_days) if days else 0.0
                _mg = (meta.get(key) or {}).get("granularity") or ""
                _ms = (meta.get(key) or {}).get("semantics") or ""
                if _mg.startswith("日"):
                    # ★配置说它是日频就必须按日频核 —— 密度再低也只是"缺得多"，不是"本来就不是日更"
                    item["granularity"] = "日频(配置)"
                elif days and dense >= 0.5:
                    item["granularity"] = "日频"
                elif days and dense >= 0.05:
                    item["granularity"] = "稀疏/事件"
                else:
                    item["granularity"] = "月/季或快照"
                if _ms == "snapshot":
                    item["recoverable"] = "不可回补"
                item["_sem_snapshot"] = (_ms == "snapshot")
                # 缺日：只在「日频 + 拿到逐日集合」时算
                if days is not None and item["granularity"].startswith("日频"):
                    try:
                        cal = set(trading_days_between(item["min"], item["max"], on_unknown="skip"))
                    except Exception:                        # noqa: BLE001
                        cal = set()
                    miss = sorted(d for d in cal if d not in days)
                    item["present_days"] = len(days)
                    item["expected_days"] = len(cal)
                    item["missing_days"] = len(miss)
                    # 合并连续区间
                    ranges, cur = [], []
                    for d in miss:
                        if cur and (datetime.strptime(d, "%Y-%m-%d")
                                    - datetime.strptime(cur[-1], "%Y-%m-%d")).days > 7:
                            ranges.append((cur[0], cur[-1], len(cur)))
                            cur = []
                        cur.append(d)
                    if cur:
                        ranges.append((cur[0], cur[-1], len(cur)))
                    item["missing_ranges"] = "；".join(
                        f"{a}~{b}({n})" if a != b else f"{a}" for a, b, n in ranges[:6])
                    if len(ranges) > 6:
                        item["missing_ranges"] += f" …共 {len(ranges)} 段"
                    _rv = RV.get(key) or {}
                    if _rv and not (_rv.get("cmd") or []):
                        # 配置已实测判定「不可补」（cmd 为空 + note 写原因）⇒ 体检器不再写「可回补」
                        item["recoverable"] = "不可回补(实测)"
                        if _rv.get("note"):
                            item["note"] = (_rv["note"] if not item["note"]
                                            else item["note"] + "；" + _rv["note"])
                    elif key in reg:
                        item["recoverable"] = "不可回补"
                    elif item.get("_sem_snapshot"):
                        item["recoverable"] = "不可回补"
                    elif miss:
                        item["recoverable"] = _writer_caps(_w[2])
                    else:
                        item["recoverable"] = "—"
                    if key in reg:
                        item["note"] = (item["note"] + "；" if item["note"] else "") + reg[key]
                elif _ms == "snapshot":
                    item["recoverable"] = "不可回补"
                items.append(item)
        except Exception as e:                               # noqa: BLE001
            errors.append(f"{db.name}: {type(e).__name__}: {str(e)[:80]}")
        finally:
            con.close()
        if max_tables and len(items) >= max_tables:
            break
    return items, errors


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tcap", type=float, default=25.0, help="单表 COUNT 限时（秒）")
    ap.add_argument("--markdown", default="", help="额外写一份 Markdown 报告到该路径")
    args = ap.parse_args(argv)

    t0 = time.time()
    items, errors = audit(tcap=args.tcap)
    # 内部标记（_sem_snapshot 等）不进清单文件
    for _it in items:
        for _k in [k for k in list(_it) if k.startswith("_")]:
            _it.pop(_k, None)
    with_miss = [x for x in items if (x["missing_days"] or 0) > 0]
    with_miss.sort(key=lambda x: -x["missing_days"])
    snap = [x for x in with_miss if str(x["recoverable"]).startswith("不可回补")]
    fixable = [x for x in with_miss if not str(x["recoverable"]).startswith("不可回补")]

    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    csv_p = REPORT_DIR / f"gap_audit_{ts}.csv"
    json_p = REPORT_DIR / f"gap_audit_{ts}.json"
    with csv_p.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(items[0].keys()) if items else [])
        w.writeheader()
        w.writerows(items)
    json_p.write_text(json.dumps({"ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                                  "dbs": len({x['db'] for x in items}), "tables": len(items),
                                  "items": items, "errors": errors},
                                 ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"=== 全库缺口体检 {datetime.now():%Y-%m-%d %H:%M:%S} ===")
    print(f"扫了 {len({x['db'] for x in items})} 个库 / {len(items)} 张表（{time.time()-t0:.0f}s）"
          f"｜有缺日的表 {len(with_miss)}（可回补 {len(fixable)} / 不可回补 {len(snap)}）")
    if errors:
        print(f"⚠ 未扫成功 {len(errors)} 项：{errors[:3]}")
    print()
    print(f"{'库::表':<44}{'行数':>12}  {'覆盖区间':<24}{'缺':>5}  {'可补性':<8}{'补全入口（writer）':<40}缺失区间（前几段）")
    print("-" * 150)
    for x in with_miss:
        rows_s = (f"{x['rows']:,}" if x["rows_exact"] else f"≈{x['rows']:,}")
        rng = f"{x['min']} ~ {x['max']}"
        flag = "★不可补" if str(x["recoverable"]).startswith("不可回补") else ""
        print(f"{x['db'] + '::' + x['table']:<44}{rows_s:>12}  "
              f"{rng:<24}{x['missing_days']:>5}  {x['recoverable'] or '—':<8}"
              f"{(x.get('writer') or '—')[:38]:<40}{x['missing_ranges']} {flag}")
    if not with_miss:
        print("（无日频缺口）")
    print(f"\n清单已写：{csv_p.name} / {json_p.name}（output/report/）")

    if args.markdown:
        md = [f"# 全库缺口清单（{datetime.now():%Y-%m-%d %H:%M}）", "",
              f"- 库 {len({x['db'] for x in items})} 个 / 表 {len(items)} 张；有缺日 {len(with_miss)} 张"
              f"（可回补 {len(fixable)} / 不可回补 {len(snap)}）", "",
              "| 库::表 | 粒度 | 行数 | 覆盖区间 | 应有交易日 | 缺 | 缺失区间 | 可补性 |",
              "|---|---|---|---|---|---|---|---|"]
        for x in with_miss:
            md.append(f"| {x['db']}::{x['table']} | {x['granularity']} | "
                      f"{x['rows']:,}{'' if x['rows_exact'] else '≈'} | {x['min']} ~ {x['max']} | "
                      f"{x['expected_days']} | {x['missing_days']} | {x['missing_ranges']} | "
                      f"{x['recoverable']} |")
        md += ["", "## 全部表（含无缺日）", "",
               "| 库::表 | 行数 | 覆盖区间 | 缺日 | 可补性 | 备注 |", "|---|---|---|---|---|---|"]
        for x in sorted(items, key=lambda y: (y["db"], y["table"])):
            md.append(f"| {x['db']}::{x['table']} | {x['rows']:,}{'' if x['rows_exact'] else '≈'} | "
                      f"{x['min'] or '—'} ~ {x['max'] or '—'} | {x['missing_days'] if x['missing_days'] is not None else '—'} | "
                      f"{x['recoverable'] or '—'} | {(x['note'] or '').replace('|', '/')} |")
        Path(args.markdown).write_text("\n".join(md) + "\n", encoding="utf-8")
        print(f"Markdown：{args.markdown}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
