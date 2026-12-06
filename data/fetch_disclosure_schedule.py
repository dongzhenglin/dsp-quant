# -*- coding: utf-8 -*-
"""data/fetch_disclosure_schedule.py — 财报预约披露时间表落库（★2026-10-04 新增）

补的是什么
==========
DSHQuant **全库此前零覆盖**「财报预约披露时间」（2026-10-04 实测 grep `预约披露`/`APPOIN` 无任何命中）。
这张表是**前视的**（"未来哪天出财报"），与全库其它"回看已发生"的数据语义相反，故单列一表。

取数在「数据源软件」（本仓铁律），本脚本**只读 store 落库**：

    D:\\DEEPSEEK\\数据源软件\\数据源软件.cmd fetch disclosure_schedule
    → store/disclosure_schedule/eastmoney_disclosure_schedule.parquet

口径与列（源：东财 datacenter-web `RPT_PUBLIC_BS_APPOIN`，移植 makcyun/eastmoney_spider）
------------------------------------------------------------------------------------
列映射已用**仓库自带的 2018 快照 CSV 反查确认**
（`eastmoney_spider/table2/预约披露时间表.csv` 表头 `frdate/fcdate/scdate/tcdate/radate`）：

| 本表列 | 上游列 | 含义 |
|---|---|---|
| `first_appoint_date` | FIRST_APPOINT_DATE (frdate) | **首次**预约披露日（变更后**仍保留原始日**） |
| `appoint_publish_date` | APPOINT_PUBLISH_DATE | **当前生效**的预约日（变更后被改写） |
| `first/second/third_change_date` | FIRST/SECOND/THIRD_CHANGE_DATE | 第 1/2/3 次变更后的日期 |
| `actual_publish_date` | ACTUAL_PUBLISH_DATE (radate) | 实际披露日（已披露才有） |
| `appoint_change` | APPOINT_CHANGE | **中文文本** `延后` / `提前`（未变更为空） |
| `appoint_change_days` | APPOINT_CHANGE_DAYS | 变更天数（绝对值） |
| `residual_days` | RESIDUAL_DAYS | 距当前生效预约日的剩余天数 |
| `is_publish` | IS_PUBLISH | 0/1 是否已披露 |

派生列（本脚本按声明口径本地计算，与适配器一致）：
  · `delay_days = appoint_publish_date − first_appoint_date`（**带符号**，正＝净延后）
  · `change_count` = 三个变更日中非空的个数

★★它服务什么（否则这张表会被当成"没用的元数据"）
  ① **PEAD 事件窗口排期**：知道哪天出财报，才能把事件窗口对准公告日；
  ② **披露推迟＝治理/风险信号**：`appoint_change='延后'` 是公司推迟披露的**可观测事实**；
  ③ "距财报披露天数"类事件驱因子的原料（`residual_days`）。

⚠️边界（**不要当历史时间序列用**）
  · `residual_days` 与 `appoint_publish_date` 是**随抓取日刷新的状态量** ⇒ 本表是按 `report_date`
    的**横截面**；重复抓同一报告期会**覆盖刷新**，不累积历史。
    要"某天看到的预约状态"这种真正的时间序列，必须**每日跑并自己存抓拍日**
    （本表未做，如实登记为边界，见 dshquant_map 的 notes）。
  · 变更方向是**上游中文文本**，不是数值码；上游改版需重新对码。

实测（2026-10-04，报告期 2026-09-30）
  5,564 行（A股过滤后；不加过滤 5,572），其中**变更过 21 只**（提前 15 / 延后 6）。

用法
----
    <venv>\\Scripts\\python.exe -X utf8 data\\fetch_disclosure_schedule.py --stats
    <venv>\\Scripts\\python.exe -X utf8 data\\fetch_disclosure_schedule.py --dry-run
    <venv>\\Scripts\\python.exe -X utf8 data\\fetch_disclosure_schedule.py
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

DOMAIN = "disclosure_schedule"
DB = BASE / "data" / "cache" / "disclosure_schedule.db"
TABLE = "disclosure_appointment"

COLS = ["report_date", "code", "name", "market", "report_type", "report_type_name",
        "first_appoint_date", "appoint_publish_date", "first_change_date", "second_change_date",
        "third_change_date", "appoint_change", "appoint_change_days", "actual_publish_date",
        "is_publish", "residual_days", "change_count", "delay_days", "quarter",
        "source", "updated_at"]

DDL = f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
    report_date          TEXT NOT NULL,
    code                 TEXT NOT NULL,
    name                 TEXT,
    market               TEXT,
    report_type          TEXT,
    report_type_name     TEXT,
    first_appoint_date   TEXT,
    appoint_publish_date TEXT,
    first_change_date    TEXT,
    second_change_date   TEXT,
    third_change_date    TEXT,
    appoint_change       TEXT,
    appoint_change_days  REAL,
    actual_publish_date  TEXT,
    is_publish           INTEGER,
    residual_days        REAL,
    change_count         INTEGER,
    delay_days           INTEGER,
    quarter              TEXT,
    source               TEXT,
    updated_at           TEXT,
    PRIMARY KEY (report_date, code)
);
CREATE INDEX IF NOT EXISTS idx_disc_appt_pub ON {TABLE}(appoint_publish_date);
CREATE INDEX IF NOT EXISTS idx_disc_appt_chg ON {TABLE}(appoint_change);
"""


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _db() -> sqlite3.Connection:
    DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(DB))
    con.execute("PRAGMA journal_mode=WAL")
    return con


def _txt(v):
    if v is None:
        return None
    if isinstance(v, float) and v != v:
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


def _int(v):
    f = _num(v)
    return None if f is None else int(f)


def _day(v) -> str:
    s = _txt(v) or ""
    return s[:10] if len(s) >= 10 else ""


def normalize(rows: list, keep_periods: set) -> tuple:
    """store 行 → 入库行 + 跳过统计。

    ★`code` 用 **6 位纯代码**（本表是新表，明确只存一种写法；全库已知 `daily_bar` 是
      `000001.SZ`、`rzrq_stock` 两种并存 —— 新表不再制造第三种混乱）。
    ★PK `(report_date, code)`：同一报告期一只票一行 ⇒ 重复抽取**覆盖刷新**（前视状态量语义）。
    """
    out, skipped = [], {"no_code": 0, "no_report_date": 0, "period_filtered": 0}
    now = _now()
    for r in rows:
        code = _txt(r.get("code6") or r.get("code")) or ""
        code = code.split(".")[0].strip()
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
            rd, code, _txt(r.get("name")), _txt(r.get("market")),
            _txt(r.get("report_type")), _txt(r.get("report_type_name")),
            _day(r.get("first_appoint_date")), _day(r.get("appoint_publish_date")),
            _day(r.get("first_change_date")), _day(r.get("second_change_date")),
            _day(r.get("third_change_date")),
            _txt(r.get("appoint_change")), _num(r.get("appoint_change_days")),
            _day(r.get("actual_publish_date")), _int(r.get("is_publish")),
            _num(r.get("residual_days")), _int(r.get("change_count")),
            _int(r.get("delay_days")), _txt(r.get("quarter")),
            _txt(r.get("source")) or "eastmoney", now,
        ))
    return out, skipped


def _table_rows(con: sqlite3.Connection, table: str) -> int:
    try:
        return con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
    except sqlite3.OperationalError:
        return 0


def upsert(con: sqlite3.Connection, rows: list, dry: bool) -> tuple:
    """幂等写入；返回 (处理行数, 净新增行数)。

    ★净新增必须按**写入前后表行数差**测：`INSERT OR REPLACE` 会把"覆盖"也算进
      `total_changes` ⇒ 重跑一次会显示"又写了 5,564 行"，看着像翻倍（本仓最忌讳的"看起来成功"）。
    """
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
        print(f"表  : {TABLE}  {n:,} 行")
        for r in con.execute(f"SELECT report_date, COUNT(*), COUNT(DISTINCT code), "
                             f"SUM(CASE WHEN change_count>0 THEN 1 ELSE 0 END), "
                             f"SUM(CASE WHEN is_publish=1 THEN 1 ELSE 0 END) "
                             f"FROM {TABLE} GROUP BY report_date ORDER BY report_date"):
            print(f"  报告期 {r[0]}  {r[1]:,} 行 / {r[2]:,} 只 / 变更过 {r[3]} 只 / 已披露 {r[4]} 只")
        print("  --- 变更方向 ---")
        for r in con.execute(f"SELECT COALESCE(NULLIF(appoint_change,''),'(未变更)'), COUNT(*) "
                             f"FROM {TABLE} GROUP BY 1 ORDER BY 2 DESC"):
            print(f"    {r[0]:8s} {r[1]:>6,}")
        print("  --- 最近预约披露日（前 10）---")
        for r in con.execute(f"SELECT appoint_publish_date, COUNT(*) FROM {TABLE} "
                             f"WHERE appoint_publish_date<>'' GROUP BY 1 ORDER BY 1 LIMIT 10"):
            print(f"    {r[0]}  {r[1]:>5,} 只")
    finally:
        con.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="财报预约披露时间表落库（只读数据源软件 store）")
    ap.add_argument("--dry-run", action="store_true", help="只解析不写库")
    ap.add_argument("--stats", action="store_true", help="只看库内现状")
    ap.add_argument("--report-date", default="",
                    help="只灌这些报告期（逗号分隔 YYYY-MM-DD）；缺省＝store 里全部")
    args = ap.parse_args()

    if args.stats:
        stats()
        return 0

    t0 = time.time()
    keep = {s.strip() for s in args.report_date.split(",") if s.strip()}
    print(f"[disclosure] 源 : {src.datasource_root()}\\store\\{DOMAIN}")
    try:
        raw = src.load(DOMAIN)
    except src.ReportsUnavailable as e:
        print(f"[disclosure] 取不到数：{e}")
        return 2
    rows, skipped = normalize(raw, keep)
    if not rows:
        print(f"[disclosure] store 有 {len(raw)} 行但归一化后 0 行（跳过 {skipped}）→ 不写库")
        return 2

    con = _db()
    try:
        con.executescript(DDL)
        con.commit()
        n, new = upsert(con, rows, args.dry_run)
        periods = sorted({r[0] for r in rows})
        changed = sum(1 for r in rows if (r[16] or 0) > 0)
        print(f"[disclosure] store={len(raw)} 行 → 归一化 {len(rows)} 行（跳过 {skipped}）")
        print(f"[disclosure] 报告期 {periods}；其中变更过 {changed} 只")
        # ★收尾行：数字紧跟"行"，供「数据源软件」runner 精确解析本域产出
        print(f"[结果] 报告期={'|'.join(periods)} 本次"
              f"{'计划写入（dry-run）' if args.dry_run else '写入'} {new} 行"
              f"（处理 {n} 行，含覆盖）耗时 {time.time() - t0:.1f}s")
    finally:
        con.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
