# -*- coding: utf-8 -*-
"""data/fetch_earnings_express.py — 业绩快报落库（★2026-10-04 新增）

补的是什么
==========
DSHQuant 侧的业绩快报此前**只有 Tushare 通道，而本机无 token** ⇒ 实际不可得。
本源是**零成本免费替代**（东财 datacenter-web `RPT_FCI_PERFORMANCEE`，
移植 makcyun/eastmoney_spider 的 `YJBB20_YJKB`）。

取数在「数据源软件」，本脚本只读 store 落库：

    D:\\DEEPSEEK\\数据源软件\\数据源软件.cmd fetch earnings_express
    → store/earnings_express/eastmoney_earnings_express.parquet

★★家数天然少，**不要当失败**
  业绩快报是**自愿披露**：实测报告期 2026-06-30 全市场仅 **63 家**（对比同期业绩预告 4,826 行）。
  写成"必须 ≥500 行才算成功"会把每个报告期都判成空。

单位与口径（**元**）
------------------
  · `revenue` ← TOTAL_OPERATE_INCOME（营业总收入）/ `net_profit` ← PARENT_NETPROFIT（归母净利）
  · `revenue_sq` / `net_profit_sq` ← `*_SQ` = **单季度**口径 ⇒ **与累计口径不可混用**
    （H1 的 `revenue` 是半年累计，`revenue_sq` 只是第二季度）
  · `revenue_yoy` ← YSTZ / `net_profit_yoy` ← JLRTBZCL / `net_profit_qoq` ← DJDJLHZ
    ⚠️上游这四个字段码**无官方说明**，按"同比/环比"语义命名；严格口径请用
      `revenue`/`net_profit` 原始列自己算（自测脚本 `tests/selftest_earnings_express.py`
      用同期利润表反算做过抽查）。
  · `roe` ← WEIGHTAVG_ROE（**加权** ROE，与 baostock/东财其它 ROE 来源口径可能不同，勿直接混算）

实测（2026-10-04，报告期 2026-06-30）：63 行 / 63 只；公告日窗口 2026-07-08 ~ 2026-08-24。

⚠️**不是快照、可回补**：按 `report_date` 参数化，任何时候都能重取任一期
（与 `lifting`/`index_valuation` 那种"漏一天即永久缺口"的域**不同**）。

用法
----
    <venv>\\Scripts\\python.exe -X utf8 data\\fetch_earnings_express.py --stats
    <venv>\\Scripts\\python.exe -X utf8 data\\fetch_earnings_express.py --dry-run
    <venv>\\Scripts\\python.exe -X utf8 data\\fetch_earnings_express.py
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from data import eastmoney_reports_source as src                          # noqa: E402

DOMAIN = "earnings_express"
DB = BASE / "data" / "cache" / "earnings_express.db"
TABLE = "earnings_express"

COLS = ["report_date", "code", "name", "market", "notice_date", "eps", "revenue",
        "revenue_sq", "revenue_yoy", "net_profit", "net_profit_sq", "net_profit_yoy",
        "net_profit_qoq", "bvps", "roe", "source", "updated_at"]

DDL = f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
    report_date     TEXT NOT NULL,
    code            TEXT NOT NULL,
    name            TEXT,
    market          TEXT,
    notice_date     TEXT,
    eps             REAL,
    revenue         REAL,
    revenue_sq      REAL,
    revenue_yoy     REAL,
    net_profit      REAL,
    net_profit_sq   REAL,
    net_profit_yoy  REAL,
    net_profit_qoq  REAL,
    bvps            REAL,
    roe             REAL,
    source          TEXT,
    updated_at      TEXT,
    PRIMARY KEY (report_date, code)
);
CREATE INDEX IF NOT EXISTS idx_express_notice ON {TABLE}(notice_date);
"""
UNIT_NOTE = "金额=元；revenue_sq/net_profit_sq=单季度口径（与累计不可混用）；yoy/qoq/roe=百分数"


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _db() -> sqlite3.Connection:
    DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(DB))
    con.execute("PRAGMA journal_mode=WAL")
    return con


def _txt(v):
    if v is None or (isinstance(v, float) and v != v):
        return None
    s = str(v).strip()
    return s or None


def _num(v):
    try:
        if v is None or (isinstance(v, float) and v != v) or v == "":
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def _day(v) -> str:
    s = _txt(v) or ""
    return s[:10] if len(s) >= 10 else ""


def normalize(rows: list, keep_periods: set) -> tuple:
    """store 行 → 入库行 + 跳过统计。`code` 统一 6 位纯代码；PK (report_date, code)。"""
    out, skipped = [], {"no_code": 0, "no_report_date": 0, "period_filtered": 0}
    now = _now()
    for r in rows:
        code = (_txt(r.get("code6") or r.get("code")) or "").split(".")[0].strip()
        if len(code) != 6 or not code.isdigit():
            skipped["no_code"] += 1
            continue
        rd = _day(r.get("report_date"))
        if not rd:
            skipped["no_report_date"] += 1
            continue
        if keep_periods and rd not in keep_periods:
            skipped["period_filtered"] += 1
            continue
        out.append((
            rd, code, _txt(r.get("name")), _txt(r.get("market")), _day(r.get("notice_date")),
            _num(r.get("eps")), _num(r.get("revenue")), _num(r.get("revenue_sq")),
            _num(r.get("revenue_yoy")), _num(r.get("net_profit")), _num(r.get("net_profit_sq")),
            _num(r.get("net_profit_yoy")), _num(r.get("net_profit_qoq")), _num(r.get("bvps")),
            _num(r.get("roe")), _txt(r.get("source")) or "eastmoney", now,
        ))
    return out, skipped


def _table_rows(con: sqlite3.Connection, table: str) -> int:
    try:
        return con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
    except sqlite3.OperationalError:
        return 0


def upsert(con: sqlite3.Connection, rows: list, dry: bool) -> tuple:
    """幂等写入；返回 (处理行数, 净新增行数)——净新增按写入前后表行数差测（REPLACE 的覆盖不算新增）。"""
    if dry or not rows:
        return (len(rows), 0)
    n_before = _table_rows(con, TABLE)
    ph = ",".join("?" * len(COLS))
    con.executemany(f'INSERT OR REPLACE INTO {TABLE} ({",".join(COLS)}) VALUES ({ph})', rows)
    con.commit()
    return (len(rows), _table_rows(con, TABLE) - n_before)


def stats() -> None:
    if not DB.exists():
        print(f"库不存在：{DB}")
        return
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        n = con.execute(f'SELECT COUNT(*) FROM "{TABLE}"').fetchone()[0]
        print(f"库  : {DB}")
        print(f"表  : {TABLE}  {n:,} 行   （口径：{UNIT_NOTE}）")
        for r in con.execute(f"SELECT report_date, COUNT(*), MIN(notice_date), MAX(notice_date), "
                             f"SUM(CASE WHEN revenue IS NOT NULL THEN 1 ELSE 0 END), "
                             f"SUM(CASE WHEN roe IS NOT NULL THEN 1 ELSE 0 END) "
                             f"FROM {TABLE} GROUP BY report_date ORDER BY report_date"):
            print(f"  报告期 {r[0]}  {r[1]:>4,} 家  公告日 {r[2]}~{r[3]}  "
                  f"营收非空 {r[4]}  ROE 非空 {r[5]}")
        print("  --- 样例（按净利降序前 5）---")
        for r in con.execute(f"SELECT code, name, revenue, net_profit, eps, roe FROM {TABLE} "
                             f"WHERE net_profit IS NOT NULL ORDER BY net_profit DESC LIMIT 5"):
            print(f"    {r[0]} {r[1][:8]:10s} 营收={r[2]:>16,.0f} 净利={r[3]:>16,.0f} "
                  f"EPS={r[4]} ROE={r[5]}")
    finally:
        con.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="业绩快报落库（只读数据源软件 store）")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--stats", action="store_true")
    ap.add_argument("--report-date", default="", help="只灌这些报告期（逗号分隔）；缺省＝全部")
    args = ap.parse_args()

    if args.stats:
        stats()
        return 0

    t0 = time.time()
    keep = {s.strip() for s in args.report_date.split(",") if s.strip()}
    print(f"[express] 源 : {src.datasource_root()}\\store\\{DOMAIN}")
    try:
        raw = src.load(DOMAIN)
    except src.ReportsUnavailable as e:
        print(f"[express] 取不到数：{e}")
        return 2
    rows, skipped = normalize(raw, keep)
    if not rows:
        print(f"[express] store 有 {len(raw)} 行但归一化后 0 行（跳过 {skipped}）→ 不写库")
        return 2
    con = _db()
    try:
        con.executescript(DDL)
        con.commit()
        n, new = upsert(con, rows, args.dry_run)
        periods = sorted({r[0] for r in rows})
        print(f"[express] store={len(raw)} 行 → 归一化 {len(rows)} 行（跳过 {skipped}）")
        print(f"[express] 报告期 {periods}（★自愿披露，家数天然少）")
        print(f"[结果] 报告期={'|'.join(periods)} 本次"
              f"{'计划写入（dry-run）' if args.dry_run else '写入'} {new} 行"
              f"（处理 {n} 行，含覆盖）耗时 {time.time() - t0:.1f}s")
    finally:
        con.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
