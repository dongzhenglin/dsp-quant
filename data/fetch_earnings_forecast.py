# -*- coding: utf-8 -*-
"""data/fetch_earnings_forecast.py — 业绩预告（结构化）落库（★2026-10-04 新增）

补的是什么
==========
DSHQuant 侧业绩预告此前有两条路，但都不好用：
  · `data/fetcher_akshare.py::fetch_yjyg` —— 走 akshare→东财，**接口可用**，但落上游原始列名、
    调用方很少，且依赖 akshare（多一层）；
  · 「数据源软件」`event` 域的 earnings_forecast 分支 —— **只取近 30 天**，并把整行塞进
    `detail` JSON 字符串（前 12 键截断）⇒ **金额上下限 / 同比幅度 / 预告类型全部结构化丢失**。
本源直接打东财 `RPT_PUBLIC_OP_NEWPREDICT`（移植 makcyun/eastmoney_spider 的 `YJBB20_YJYG`），
按**报告期**取全量、逐字段落列。

取数在「数据源软件」，本脚本只读 store 落库：

    D:\\DEEPSEEK\\数据源软件\\数据源软件.cmd fetch earnings_forecast
    → store/earnings_forecast/eastmoney_earnings_forecast.parquet

★★主键纪律：`(report_date, code, predict_finance)` —— **不是** `(report_date, code)`
----------------------------------------------------------------------------------
同一票同一报告期实测有 **最多 7 行**。那不是重复，是 **7 个口径**
（归属于上市公司股东的净利润 / 扣除非经常性损益后的净利润 / 每股收益 / 营业收入 /
扣除后营业收入 / 净利润 / 主营业务收入）。
**按 code 去重会静默丢掉 6/7**（本仓"静默丢行"纪律，故写死在 DDL 的 PK 里）。
实测 2026-06-30：4,826 行 ÷ 1,877 只 ≈ 2.57 个口径/只（不是每只都报 7 个口径）。

★`IS_LATEST` 上游**默认已全为 T**
  仓库当年的 `filter=(IsLatest='T')` 去重语义**上游已内建** ⇒ 本脚本不需要过滤，
  但把 `is_latest` 落列，消费方可自行校验。

列与单位
--------
  · `amount_lower` / `amount_upper` ← PREDICT_AMT_LOWER/UPPER（**元**）
  · `add_amp_lower` / `add_amp_upper` ← ADD_AMP_LOWER/UPPER（同比变动幅度，**百分数**，带符号）
  · `ratio_lower` / `ratio_upper` ← PREDICT_RATIO_LOWER/UPPER
  · `predict_type` ← PREDICT_TYPE（预增/预减/扭亏/首亏…）
  · `content` / `change_reason` ← PREDICT_CONTENT / CHANGE_REASON_EXPLAIN（**白话原文**，可做 LLM 事件面）
  ⚠️`increase_jz` / `forecast_jz` / `hbmean`（← INCREASE_JZ / FORECAST_JZ / PREDICT_HBMEAN）
    上游**无官方说明** ⇒ **原样落列、命名保持降级写法、语义未验证**，不要按名字推断含义。

实测（2026-10-04，报告期 2026-06-30）：4,826 行 / 1,877 只 / 7 个口径。
（不加 A股过滤时上游 `count` 报 4,916，差的 90 行＝三板/B股 —— 台账数字以**实际落库行数**为准。）

⚠️**不是快照、可回补**：按 `report_date` 参数化。

用法
----
    <venv>\\Scripts\\python.exe -X utf8 data\\fetch_earnings_forecast.py --stats
    <venv>\\Scripts\\python.exe -X utf8 data\\fetch_earnings_forecast.py --dry-run
    <venv>\\Scripts\\python.exe -X utf8 data\\fetch_earnings_forecast.py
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

DOMAIN = "earnings_forecast"
DB = BASE / "data" / "cache" / "earnings_forecast.db"
TABLE = "earnings_forecast"

# ★列序必须与 DDL **逐位一致**，也必须与 normalize() 产出的元组**逐位一致**。
#   （2026-10-04 首版这里把 predict_finance 写在 notice_date 之后，而元组里它在 name 之前
#    ⇒ 整行左移一位、`predict_finance` 装进了日期、4826 行被 PK 塌成 1878 行。
#    现已加 `_assert_cols_aligned()` 在写入前同时校验 DDL↔COLS 与 COLS↔元组，防复发。）
COLS = ["report_date", "code", "predict_finance", "name", "market", "notice_date",
        "predict_finance_code", "predict_type", "forecast_state", "is_latest",
        "amount_lower", "amount_upper", "add_amp_lower", "add_amp_upper",
        "ratio_lower", "ratio_upper", "preyear_same_period", "hbmean", "increase_jz",
        "forecast_jz", "content", "change_reason", "source", "updated_at"]

DDL = f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
    report_date          TEXT NOT NULL,
    code                 TEXT NOT NULL,
    predict_finance      TEXT NOT NULL,   -- ★7 个口径之一，必须进 PK
    name                 TEXT,
    market               TEXT,
    notice_date          TEXT,
    predict_finance_code TEXT,
    predict_type         TEXT,
    forecast_state       TEXT,
    is_latest            TEXT,
    amount_lower         REAL,
    amount_upper         REAL,
    add_amp_lower        REAL,
    add_amp_upper        REAL,
    ratio_lower          REAL,
    ratio_upper          REAL,
    preyear_same_period  REAL,
    hbmean               REAL,
    increase_jz          REAL,
    forecast_jz          REAL,
    content              TEXT,
    change_reason        TEXT,
    source               TEXT,
    updated_at           TEXT,
    PRIMARY KEY (report_date, code, predict_finance)
);
CREATE INDEX IF NOT EXISTS idx_fc_notice ON {TABLE}(notice_date);
CREATE INDEX IF NOT EXISTS idx_fc_type ON {TABLE}(predict_type);
CREATE INDEX IF NOT EXISTS idx_fc_code ON {TABLE}(code);
"""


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
    """store 行 → 入库行 + 跳过统计。

    ★`predict_finance` 为空的行**必须跳过**：它在 PK 里，SQLite 的 PRIMARY KEY 对 NULL
      不去重（多行 NULL 会同时存在）⇒ 留着会制造"看着有主键其实没有"的重复行。
      跳过的条数如实统计并在收尾行报出。
    """
    out, skipped = [], {"no_code": 0, "no_report_date": 0, "no_predict_finance": 0,
                        "period_filtered": 0}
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
        pf = _txt(r.get("predict_finance"))
        if not pf:
            skipped["no_predict_finance"] += 1
            continue
        if keep_periods and rd not in keep_periods:
            skipped["period_filtered"] += 1
            continue
        out.append((
            rd, code, pf, _txt(r.get("name")), _txt(r.get("market")),
            _day(r.get("notice_date")), _txt(r.get("predict_finance_code")),
            _txt(r.get("predict_type")), _txt(r.get("forecast_state")),
            _txt(r.get("is_latest")),
            _num(r.get("amount_lower")), _num(r.get("amount_upper")),
            _num(r.get("add_amp_lower")), _num(r.get("add_amp_upper")),
            _num(r.get("ratio_lower")), _num(r.get("ratio_upper")),
            _num(r.get("preyear_same_period")), _num(r.get("hbmean")),
            _num(r.get("increase_jz")), _num(r.get("forecast_jz")),
            _txt(r.get("content")), _txt(r.get("change_reason")),
            _txt(r.get("source")) or "eastmoney", now,
        ))
    return out, skipped


def _table_rows(con: sqlite3.Connection, table: str) -> int:
    try:
        return con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
    except sqlite3.OperationalError:
        return 0


def _ddl_order(con: sqlite3.Connection) -> list:
    """从 SQLite 读回 DDL 里的真实列顺序。"""
    return [r[1] for r in con.execute(f'PRAGMA table_info("{TABLE}")')]


def _assert_cols_aligned(con: sqlite3.Connection, sample: list) -> None:
    """★写入前双重对齐断言（2026-10-04 加，防"静默错列")。

    血证：首版 `COLS` 把 `predict_finance` 排在 `notice_date` 之后、而 normalize 的元组里
    它在 `name` 之前 ⇒ 整行左移一位，`predict_finance` 装进了日期字符串。后果**不报错**：
    4,826 行被 PK `(report_date, code, predict_finance)` 塌成 1,878 行，且"口径分布"显示的
    是一串日期。这一断言同时钉死两件事：
      ① DDL 列顺序 == COLS（防 DDL 与 INSERT 列清单漂移）；
      ② 位置取值语义合理：`notice_date` 是日期、`predict_finance` **不是**日期
         （防元组与 COLS 漂移 —— 这正是本次踩到的那一种）。
    """
    ddl = _ddl_order(con)
    assert ddl == COLS, f"DDL 列序与 COLS 不一致：\n  DDL={ddl}\n  COLS={COLS}"
    i_date, i_pf = COLS.index("notice_date"), COLS.index("predict_finance")
    for r in sample:
        nd = str(r[i_date] or "")
        pf = str(r[i_pf] or "")
        assert nd == "" or (len(nd) == 10 and nd[4] == "-"), \
            f"notice_date 位置不是日期：{nd!r} → 列序漂移？"
        assert not (len(pf) == 10 and pf[4] == "-"), \
            f"predict_finance 位置是日期 {pf!r} → 列序漂移（正是 2026-10-04 那次的症状）"


def upsert(con: sqlite3.Connection, rows: list, dry: bool) -> tuple:
    """幂等写入；返回 (处理行数, 净新增行数)。"""
    if dry or not rows:
        return (len(rows), 0)
    n_before = _table_rows(con, TABLE)
    ph = ",".join("?" * len(COLS))
    con.executemany(f'INSERT OR REPLACE INTO {TABLE} ({",".join(COLS)}) VALUES ({ph})', rows)
    con.commit()
    return (len(rows), _table_rows(con, TABLE) - n_before)


def check_pk_no_null(con: sqlite3.Connection) -> int:
    """回归断言：PK 三列不得有 NULL（有 NULL 就是"假主键"，重复行会静默堆积）。"""
    q = (f"SELECT COUNT(*) FROM {TABLE} WHERE report_date IS NULL OR code IS NULL "
         f"OR predict_finance IS NULL")
    return con.execute(q).fetchone()[0]


def stats() -> None:
    if not DB.exists():
        print(f"库不存在：{DB}")
        return
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        n = con.execute(f'SELECT COUNT(*) FROM "{TABLE}"').fetchone()[0]
        print(f"库  : {DB}")
        print(f"表  : {TABLE}  {n:,} 行")
        print(f"  PK 三列 NULL 行数：{check_pk_no_null(con)}（必须为 0）")
        for r in con.execute(f"SELECT report_date, COUNT(*), COUNT(DISTINCT code), "
                             f"COUNT(DISTINCT predict_finance) FROM {TABLE} "
                             f"GROUP BY report_date ORDER BY report_date"):
            print(f"  报告期 {r[0]}  {r[1]:,} 行 / {r[2]:,} 只 / {r[3]} 个口径")
        print("  --- 口径分布 ---")
        for r in con.execute(f"SELECT predict_finance, COUNT(*) FROM {TABLE} "
                             f"GROUP BY 1 ORDER BY 2 DESC"):
            print(f"    {r[0]:32s} {r[1]:>6,}")
        print("  --- 预告类型分布 ---")
        for r in con.execute(f"SELECT COALESCE(NULLIF(predict_type,''),'(空)'), COUNT(*) "
                             f"FROM {TABLE} GROUP BY 1 ORDER BY 2 DESC LIMIT 12"):
            print(f"    {r[0]:10s} {r[1]:>6,}")
        print("  --- is_latest 取值（应为单一 T）---")
        for r in con.execute(f"SELECT COALESCE(NULLIF(is_latest,''),'(空)'), COUNT(*) "
                             f"FROM {TABLE} GROUP BY 1"):
            print(f"    {r[0]:6s} {r[1]:>6,}")
    finally:
        con.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="业绩预告（结构化）落库（只读数据源软件 store）")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--stats", action="store_true")
    ap.add_argument("--report-date", default="", help="只灌这些报告期（逗号分隔）；缺省＝全部")
    args = ap.parse_args()

    if args.stats:
        stats()
        return 0

    t0 = time.time()
    keep = {s.strip() for s in args.report_date.split(",") if s.strip()}
    print(f"[forecast] 源 : {src.datasource_root()}\\store\\{DOMAIN}")
    try:
        raw = src.load(DOMAIN)
    except src.ReportsUnavailable as e:
        print(f"[forecast] 取不到数：{e}")
        return 2
    rows, skipped = normalize(raw, keep)
    if not rows:
        print(f"[forecast] store 有 {len(raw)} 行但归一化后 0 行（跳过 {skipped}）→ 不写库")
        return 2
    con = _db()
    try:
        con.executescript(DDL)
        con.commit()
        _assert_cols_aligned(con, rows[:200])     # ★防静默错列，写入前必过
        n, new = upsert(con, rows, args.dry_run)
        periods = sorted({r[0] for r in rows})
        metrics = len({r[2] for r in rows})
        codes = len({r[1] for r in rows})
        nulls = check_pk_no_null(con)
        assert nulls == 0, f"PK 三列出现 {nulls} 行 NULL —— 拒绝收工"
        print(f"[forecast] store={len(raw)} 行 → 归一化 {len(rows)} 行（跳过 {skipped}）")
        print(f"[forecast] 报告期 {periods}；{codes:,} 只 / {metrics} 个口径")
        print(f"[结果] 报告期={'|'.join(periods)} 本次"
              f"{'计划写入（dry-run）' if args.dry_run else '写入'} {new} 行"
              f"（处理 {n} 行，含覆盖）耗时 {time.time() - t0:.1f}s")
    finally:
        con.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
