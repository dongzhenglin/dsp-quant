"""data/audit_data_assets.py — ★D 盘数据资产审计（用户需求 #273，2026-08-13）

盘点 data/cache/ 全部数据资产：
  1. 文件清单（大小 / 最近修改——冷热判断）
  2. 各 SQLite 库的表结构 + **有界行数** + 最新数据日（数据新鲜度）
  3. 重复/冗余检测（同前缀多库：lhb* / finance* / minute* / bars_incr*）
  4. 冷数据候选（>30 天未更新 / 测试残留 / 历史 CSV）

★★2026-10-04 D1+D7 修复（本脚本原先既"会静默读错"、又"会挂死 + 无条件写盘"）★★
  · D1/B1：连接原为硬写 `?mode=ro&immutable=1`。immutable 跳过加锁与变更检测、
    **完全不读 `-wal`** ⇒ 写入方持有未 checkpoint 的 WAL 时静默漏读已提交行
    （受控实验：-wal 32,992 B / 已提交 1500 行 → immutable 读 0 行且不报错）。
    现改走 `data.ro_connect.connect_ro()`（mode=ro 优先；immutable 须过 WAL/热日志守卫）。
  · D7/H8：原为**无超时全表 `COUNT(*)`**（PRIMARY_DBS 含 bars.db / minute.db ⇒
    daily_bar 3,894 万行、minute_1m **1.27 亿行**）。审计报告 §1 的**方法论限制**：
    `sqlite3.set_progress_handler` **无法中断无 WHERE 的 `COUNT(*)`**
    （走 sqlite3BtreeCount C 循环，回调不触发：budget=0.001s 实测仍跑满 0.027s；
    带 WHERE 的对照被正常中断）⇒ 超时保护对这类查询**完全没有生效**
    （实测 minute.db 3 表 150.2 s）。
    现改为**有界估算**：`MAX(rowid)` 上界（O(log n)，读最右叶子）+ sqlite_stat1 估算
    + 「最新一日」计数（有 WHERE，且能被预算中断）；只有**上界 ≤ EXACT_MAX_ROWS** 的小表
    才做精确 `COUNT(*)`。每张表都标注**行数的获取方法**（不许把估算当精确值）。
  · D7/H8：原为**无条件写盘**（report/data_asset_audit_*.json/.md）⇒ 不是只读工具。
    现默认 **dry-run（不写任何文件）**，须显式 `--write` 才落盘。

用法：
    python data/audit_data_assets.py                 # 只读审计（dry-run，不写盘）
    python data/audit_data_assets.py --write         # 落盘 report/data_asset_audit_*
    python data/audit_data_assets.py --dbs bars.db stock_basic.db
    python data/audit_data_assets.py --budget 1.0 --top 15
"""
import argparse
import glob
import json
import os
import sqlite3
import sys
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from data.cache import CACHE_DIR  # noqa: E402  数据库路径统一走 data.cache 规范解析器（保留 LWQUANT_CACHE_DIR 覆盖）
from data.ro_connect import connect_ro  # noqa: E402  ★D1：只读连接统一走守卫过的入口

CACHE = CACHE_DIR   # ★2026-09-17 路径锚定：原为 Path("data/cache")（依赖 CWD）
REPORT = BASE / "report"

# 冷数据阈值：最新修改 > N 天未动视为冷
COLD_DAYS = 30
# 已知主库（重点盘表）
PRIMARY_DBS = ["bars.db", "finance.db", "finance_ts.db", "finance_quality.db",
               "minute.db", "minute_test.db", "hist_mv.db", "lhb_full.db",
               "lhb.db", "lhb2.db", "rzrq_full.db", "gdhs_full.db", "stock_basic.db"]

# ★D7：行数获取策略参数
ROW_BUDGET_S = 2.0        # 单条**有 WHERE** 查询的预算（超预算放弃并如实标注）
EXACT_MAX_ROWS = 2_000_000   # MAX(rowid) 上界 ≤ 此值才做精确 COUNT(*)（小表，秒级）


def _ro(db_path) -> sqlite3.Connection:
    """只读连接（★D1：统一走 ro_connect 守卫，不再硬写 immutable）。"""
    return connect_ro(db_path, timeout=30)


def _timed_fetch(con: sqlite3.Connection, sql: str, params=(), budget: float = ROW_BUDGET_S):
    """带预算的查询 → (rows|None, status)。

    ★只用于**有 WHERE / 有界**的查询。无 WHERE 的 `COUNT(*)` 不受 progress handler 影响
    （见模块头 D7 的方法学说明），绝不能靠它做超时。
    """
    t0 = time.time()
    state = {"hit": False}

    def handler():
        if time.time() - t0 > budget:
            state["hit"] = True
            return 1
        return 0

    try:
        con.set_progress_handler(handler, 20000)
    except Exception:
        pass
    try:
        return con.execute(sql, params).fetchall(), ("timeout" if state["hit"] else "ok")
    except sqlite3.Error as e:
        return None, f"error:{type(e).__name__}:{e}"[:120]
    finally:
        try:
            con.set_progress_handler(None, 20000)
        except Exception:
            pass


def bounded_row_count(con: sqlite3.Connection, table: str, cols: list, budget: float) -> dict:
    """**有界**行数：`MAX(rowid)` 上界 + 可选精确 + 最新一日计数（全部带方法标注）。

    为什么这样：`SELECT COUNT(*)` 无 WHERE 时不可中断（D7 方法学），
    对 1.27 亿行的 minute_1m 是几十秒~几分钟且拖住整条链。
    `MAX(rowid)` 走 b-tree 最右叶子，代价 O(log n)，且天然给出**上界**（rowid 有空洞时偏大，
    故一律标 `max_rowid_upper_bound`，绝不冒充精确值）。
    """
    out = {"rows": None, "row_count_method": "none", "rows_upper_bound": None,
           "rows_latest_day": None, "latest_day": None, "row_count_note": ""}
    # ① MAX(rowid) 上界
    try:
        ub = con.execute(f'SELECT MAX(rowid) FROM "{table}"').fetchone()[0]
        out["rows_upper_bound"] = int(ub) if ub is not None else 0
        out["row_count_method"] = "max_rowid_upper_bound"
    except sqlite3.Error as e:
        out["row_count_note"] = f"MAX(rowid) 不可用（{e}）"

    # ② sqlite_stat1 估算（若曾 ANALYZE）——只作为交叉参考，不覆盖方法名
    try:
        st = con.execute("SELECT stat FROM sqlite_stat1 WHERE tbl=? LIMIT 1", (table,)).fetchone()
        if st and st[0]:
            out["stat1_estimate"] = int(str(st[0]).split()[0])
    except sqlite3.Error:
        pass

    # ③ 小表才精确（上界 ≤ EXACT_MAX_ROWS；大表不做无界 COUNT）
    ub = out["rows_upper_bound"]
    if ub is not None and ub <= EXACT_MAX_ROWS:
        # 仍带预算：小表正常毫秒级；异常慢时如实标 timeout，不假装成功
        rows, stt = _timed_fetch(con, f'SELECT COUNT(*) FROM "{table}"', budget=budget)
        if rows:
            out["rows"] = int(rows[0][0])
            out["row_count_method"] = "exact"
        else:
            out["row_count_note"] += f" exact_count={stt}"

    # ④ 最新一日计数（**有 WHERE**，可被预算中断；同时给出数据新鲜度）
    dcol = next((c for c in ("date", "trade_date", "day", "dt") if c in cols), None)
    if dcol:
        try:
            mx = con.execute(f'SELECT MAX("{dcol}") FROM "{table}"').fetchone()[0]
        except sqlite3.Error:
            mx = None
        out["latest_day"] = mx
        if mx is not None:
            rows, stt = _timed_fetch(
                con, f'SELECT COUNT(*) FROM "{table}" WHERE "{dcol}"=?', (mx,), budget=budget)
            out["rows_latest_day"] = int(rows[0][0]) if rows else None
            if rows is None:
                out["row_count_note"] += f" latest_day_count={stt}"
    return out


def scan_files():
    files = []
    for p in CACHE.iterdir():
        if p.is_file():
            st = p.stat()
            files.append({"name": p.name, "size": st.st_size, "mtime": st.st_mtime,
                          "ext": p.suffix.lower()})
    # 分组统计
    by_ext = defaultdict(lambda: {"n": 0, "size": 0})
    for f in files:
        by_ext[f["ext"]]["n"] += 1
        by_ext[f["ext"]]["size"] += f["size"]
    # 时间戳前缀分组（重复检测：同前缀多个文件）
    by_prefix = defaultdict(list)
    for f in files:
        base = f["name"]
        for sep in ("_2026", "_20260", "_2025"):
            if sep in base:
                base = base.split(sep)[0]
                break
        by_prefix[base].append(f)
    dup_prefixes = {k: v for k, v in by_prefix.items() if len(v) > 1}
    return files, dict(by_ext), dup_prefixes


def scan_db(name: str, budget: float = ROW_BUDGET_S):
    p = CACHE / name
    if not p.exists():
        return None
    try:
        con = _ro(str(p))
        try:
            tables = [r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
            out = {"name": name, "size": p.stat().st_size, "tables": []}
            for t in tables:
                t0 = time.time()
                cols = [r[1] for r in con.execute(f"PRAGMA table_info(\"{t}\")").fetchall()]
                info = bounded_row_count(con, t, cols, budget)
                info["name"] = t
                info["method_secs"] = round(time.time() - t0, 3)
                out["tables"].append(info)
        finally:
            con.close()
        return out
    except Exception as e:
        return {"name": name, "size": p.stat().st_size if p.exists() else 0,
                "error": str(e)[:200], "tables": []}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="D 盘数据资产审计（默认 dry-run：不写盘）")
    ap.add_argument("--write", action="store_true",
                    help="落盘 report/data_asset_audit_*.{json,md}（默认只打印，不写任何文件）")
    ap.add_argument("--dbs", nargs="*", default=None, help="只审计指定库（默认 PRIMARY_DBS）")
    ap.add_argument("--budget", type=float, default=ROW_BUDGET_S, help="单条计数查询预算（秒）")
    ap.add_argument("--top", type=int, default=15, help="冷文件列表条数")
    args = ap.parse_args(argv)

    files, by_ext, dup_prefixes = scan_files()
    now = datetime.now().timestamp()
    # 冷文件（30 天未动 + 非空）
    cold = [f for f in files if now - f["mtime"] > COLD_DAYS * 86400 and f["size"] > 0]

    names = args.dbs if args.dbs else PRIMARY_DBS
    dbs = []
    t_all = time.time()
    for name in names:
        r = scan_db(name, budget=args.budget)
        if r:
            dbs.append(r)
    scan_secs = time.time() - t_all

    # 增量库统计（★D4 同源修正：规范名 bars_incr.db 无下划线，`bars_incr*` 才能覆盖）
    incr = [f for f in files if f["name"].startswith("bars_incr")]
    incr_size = sum(f["size"] for f in incr)

    # 重复库组（前缀聚类）
    dup_groups = {}
    for pre in ("lhb", "finance", "minute", "bars_incr", "rzrq", "gdhs", "hist_mv"):
        grp = [f["name"] for f in files if f["name"].startswith(pre)]
        if len(grp) > 1:
            dup_groups[pre] = grp

    out = {
        "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "total_files": len(files),
        "total_size": sum(f["size"] for f in files),
        "by_ext": by_ext,
        "cold_files": sorted(cold, key=lambda x: -x["size"])[:max(args.top, 30)],
        "incr_dbs": {"n": len(incr), "size": incr_size,
                     "files": sorted(f["name"] for f in incr)},
        "dup_groups": dup_groups,
        "row_count_policy": {
            "exact_max_rows": EXACT_MAX_ROWS, "budget_s": args.budget,
            "why": "无 WHERE 的 COUNT(*) 不被 progress handler 中断（D7 方法学）⇒ 用 MAX(rowid) 上界",
        },
        "scan_secs": round(scan_secs, 2),
        "dbs": dbs,
    }

    def _rows_str(t) -> str:
        if t.get("rows") is not None:
            return f"{t['rows']:,} 行(精确)"
        ub = t.get("rows_upper_bound")
        rl = t.get("rows_latest_day")
        s = f"≤{ub:,} 行(MAX(rowid) 上界)" if ub is not None else "行数未知"
        if rl is not None:
            s += f" | 最新日 {t.get('latest_day')} {rl:,} 行"
        return s

    # 控制台报告
    print(f"===== D 盘数据资产审计 {out['ts']}（{'写入' if args.write else '只读 dry-run，不写盘'}）=====")
    print(f"文件 {out['total_files']} 个 / {out['total_size']/2**30:.2f} GB | "
          f"冷文件候选 {len(out['cold_files'])} | 增量库 {len(incr)} 个 {incr_size/2**20:.0f} MB")
    print(f"库扫描 {len(dbs)} 个，用时 {scan_secs:.2f}s（预算 {args.budget}s/查询）")
    for d in dbs:
        print(f"\n### {d['name']}（{d.get('size', 0)/2**20:.0f} MB）")
        if d.get("error"):
            print(f"  ❌ {d['error']}")
        for t in d["tables"]:
            print(f"  - {t['name']}: {_rows_str(t)} | 方法 {t['row_count_method']}"
                  f" | {t.get('method_secs')}s"
                  + (f" | note {t['row_count_note']}" if t.get("row_count_note") else ""))

    if not args.write:
        print("\n[dry-run] 未写任何文件。要落盘请加 --write。")
        return 0

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    REPORT.mkdir(exist_ok=True)
    jp = REPORT / f"data_asset_audit_{ts}.json"
    jp.write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str), encoding="utf-8")

    lines = [f"# D 盘数据资产审计 {out['ts']}", "",
             f"- 文件总数: {out['total_files']} | 总大小: {out['total_size']/2**30:.2f} GB",
             f"- 冷文件候选（>30 天未动）: {len(out['cold_files'])} 个",
             f"- 增量库: {out['incr_dbs']['n']} 个 {out['incr_dbs']['size']/2**20:.0f} MB",
             f"- ★行数口径: 小表(≤{EXACT_MAX_ROWS:,} 行)精确 `COUNT(*)`；大表只给 "
             f"`MAX(rowid)` 上界 + 最新一日计数（无 WHERE 的 `COUNT(*)` 无法被超时中断）",
             "", "## 重复/冗余库组", ""]
    for pre, grp in dup_groups.items():
        lines.append(f"- **{pre}**: {', '.join(grp)}")
    lines += ["", "## 主库明细", ""]
    for d in dbs:
        lines.append(f"### {d['name']}（{d.get('size',0)/2**20:.0f} MB）")
        if d.get("error"):
            lines.append(f"- ❌ {d['error']}")
        for t in d["tables"]:
            lines.append(f"- {t['name']}: {_rows_str(t)} | 方法 {t['row_count_method']}")
    lines += ["", f"## 冷文件 Top {args.top}", ""]
    for f in out["cold_files"][:args.top]:
        age = (now - f["mtime"]) / 86400
        lines.append(f"- {f['name']}: {f['size']/2**20:.1f} MB | {age:.0f} 天未动")
    mp = REPORT / f"data_asset_audit_{ts}.md"
    mp.write_text("\n".join(lines), encoding="utf-8")
    print(f"\n已写: {jp.name} / {mp.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
