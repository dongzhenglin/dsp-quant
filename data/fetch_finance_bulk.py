# -*- coding: utf-8 -*-
"""data/fetch_finance_bulk.py — 财务三表**批量通道**落库（★2026-10-04 新增，下载优化落点）

它替代了什么
============
`data/backfill_finance_ts_em.py` 是**逐票**打法：5,578 只 × 3 表 = **16,734 个请求**
（每请求 ≥1s 节流 ⇒ ≈4.6 小时）。本脚本走的是**批量**通道（移植 makcyun/eastmoney_spider 的
"按报告期全市场分页"）：取数在「数据源软件」完成，DSHQuant 只做落库。

    D:\\DEEPSEEK\\数据源软件\\数据源软件.cmd fetch finance_bulk --date 2026-06-30   rem period：整期横截面
    D:\\DEEPSEEK\\数据源软件\\数据源软件.cmd fetch finance_bulk                       rem incremental：公告日增量
    → store/finance_bulk/eastmoney_finance_bulk.parquet            （period，实测 5,578 行）
      store/finance_bulk/eastmoney_finance_bulk_incremental.parquet（incremental，实测 24 行）

请求量对比（2026-10-04 实测口径）：

| 打法 | 请求数 | 覆盖 |
|---|---|---|
| 逐票 `backfill_finance_ts_em.py` | 5,578 × 3 = **16,734** | 全历史（每票全部期次） |
| 批量 `period` | **36 / 期**（5,578 行 ÷ 500 × 3 表） | 全市场单期横截面 |
| 批量 `incremental` | **3**（1 页 × 3 表） | 自 FROM 起公告日变动的记录 |
★口径已对拍：同 (code, report_date) 下批量与逐票**逐字段相同**（600519/2026-06-30，两处一致）。

★★incremental 语义**不是**"只有新期次" —— 实测证据
====================================================
`NOTICE_DATE` 在 `RPT_DMSK_FN_*` 里是**该行记录的最新公告日**。公司做**会计差错更正 /
追溯重述** 或补充更正时，**受影响的全部历史期次**的 `NOTICE_DATE` 会被一并顶到新公告日。
2026-10-04 实测（`NOTICE_DATE>=2026-09-27`，24 行 / 仅 5 只）：
  · `000909 *ST数源` notice=2026-09-28 → 一次性带回 **2019~2026 共 9 期**；
  · `601718 ST际华`   notice=2026-09-29 → 带回 **2017~2020 共 4 期**。
⇒ 两条都是 ST 公司的**整段历史重述**。所以 incremental 的正确表述是：
  **「自 FROM 起公告日发生变化的记录」= 新期次披露 + 旧期次更正/重述**。
  这个"重述"本身是**有价值的风险信号**（财务差错更正的代理变量），本脚本把它**显式落表**，
  不再让它随着 UPDATE 静默消失。

★★与 `data/migrate_pit_financials_ts.py`（2026-10-03）的关系
==========================================================
那份迁移文档**已经查明**：`financials_ts` 的 PK 是 `(code, end_date)` ⇒ **一期只能留一行**，
更正/重述在物理上**不可共存**，库里留的是最新重述值，且**不可检测**；并明确写下
「真正的严格 PIT 需要**从今天起按日累积**每次抓取的事实快照，那是**新建机制**」，
因此 `observed_at` / `revision_id` **显式留 NULL**（不编造）。
本脚本就是那个"新建机制"的第一块：
  · `ann_date_source` = `announcement_direct`（东财 `NOTICE_DATE` 直采，**权威**）；
  · `available_at` = `source_published_at` = `ann_date`（有权威公告日时才填，与迁移脚本口径一致）；
  · `observed_at` = 本次运行的观察时刻（**我们确实观察到了**，所以填）；
  · `revision_id` = `{ann_date}#{observed_date}`（同一期同一公告日，在同一天观察＝同一版本）；
  · **新增 `financials_ts_revision`**：append-only 修订台账，记录"同一期看到了不同的公告日"。

★★PIT 保护规则（**默认保守**，与逐票脚本的 `INSERT OR REPLACE` 不同）
====================================================================
对每条 (code, end_date)：

| 情形 | 动作 | `revision_kind` |
|---|---|---|
| 库里没有 | 插入 | —（新期次） |
| 新公告日 **早于** 库里 `ann_date` | **覆盖**（找到更早的权威版本＝更优 PIT） | `earlier_version` |
| 公告日**相同**、值相同 | 不动 | —（幂等重跑） |
| 公告日**相同**、值不同 | 覆盖值并记台账 | `value_fix` |
| 新公告日 **晚于** 库里 `ann_date` | **不覆盖**（保住最早可得版本，防重述前视），只记台账 | `restatement` |

为什么最后一行**不覆盖**：`financials_ts` 的消费方按 `ann_date <= t` 做 PIT 过滤。
若用重述后的值覆盖，则 t0（重述日之前）查不到该期 ⇒ 不是前视，而是**丢掉当时真实可得的值**；
而重述后的新值也不该在 t0 可见。**保住最早版本 + 台账留痕**同时满足"无前视"与"重述可检测"。
⚠️ 这与 `backfill_finance_ts_em.py --force` 的现存行为（覆盖成最新重述值）**不同** ——
   那条路径的历史遗留状态已在 `migrate_pit_financials_ts.py` 的 docstring 里登记；
   本脚本不改它，只提供不破坏 PIT 的前进路径（用 `--overwrite-restatement` 可切回覆盖语义）。

用法
----
    <venv>\\Scripts\\python.exe -X utf8 data\\fetch_finance_bulk.py --stats
    <venv>\\Scripts\\python.exe -X utf8 data\\fetch_finance_bulk.py --dry-run
    <venv>\\Scripts\\python.exe -X utf8 data\\fetch_finance_bulk.py
    <venv>\\Scripts\\python.exe -X utf8 data\\fetch_finance_bulk.py --overwrite-restatement
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from datetime import date, datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from data import eastmoney_reports_source as src                          # noqa: E402

DOMAIN = "finance_bulk"
DB = BASE / "data" / "cache" / "finance_ts.db"
TABLE = "financials_ts"
REV = "financials_ts_revision"
SOURCE = "eastmoney_bulk"

# financials_ts 的既有列（★按 migrate_pit_financials_ts.py 之后的最新形态；
#   落库只写我们要写的列，**不重建表**，避免动到 332,260 行既有资产）
UPSERT_COLS = ["code", "end_date", "ann_date", "total_revenue", "n_income",
               "total_hldr_eqy_exc_min_int", "total_share", "total_assets",
               "net_cash_operate", "source", "ann_date_source", "available_at",
               "source_published_at", "observed_at", "revision_id"]

REV_DDL = f"""
CREATE TABLE IF NOT EXISTS {REV} (
    code              TEXT NOT NULL,
    end_date          TEXT NOT NULL,
    notice_date       TEXT NOT NULL,   -- 本次看到的公告日
    prev_ann_date     TEXT,            -- 库里原来的公告日
    revision_kind     TEXT,            -- restatement | earlier_version | value_fix
    prev_total_revenue REAL,
    prev_n_income      REAL,
    new_total_revenue  REAL,
    new_n_income       REAL,
    revenue_changed    INTEGER,
    n_income_changed   INTEGER,
    source             TEXT,
    observed_at        TEXT,
    PRIMARY KEY (code, end_date, notice_date)
);
CREATE INDEX IF NOT EXISTS idx_rev_kind ON {REV}(revision_kind);
CREATE INDEX IF NOT EXISTS idx_rev_code ON {REV}(code);
"""


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _db() -> sqlite3.Connection:
    con = sqlite3.connect(str(DB), timeout=120)
    con.execute("PRAGMA busy_timeout=120000")
    con.execute("PRAGMA journal_mode=WAL")
    return con


def _suffix(code6: str) -> str:
    """6 位代码 → `financials_ts` 既有格式（`000001.SZ` / `600519.SH` / `8xxxxx.BJ`）。

    ★容忍各种写法（`sh600519` / `600519.SH` / `600519`）—— store 正常给纯 6 位，
      但跨源拼接时可能带前缀，早剥掉比事后排查便宜。
    """
    s = str(code6).strip().upper()
    for p in ("SH", "SZ", "BJ"):
        if s.startswith(p):
            s = s[len(p):]
    for suf in (".SH", ".SZ", ".BJ"):
        if s.endswith(suf):
            s = s[: -len(suf)]
    c = s.strip(".")
    if c.startswith(("4", "8", "92")):
        return f"{c}.BJ"
    if c.startswith(("6", "9", "5")):
        return f"{c}.SH"
    return f"{c}.SZ"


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


def _eq(a, b) -> bool:
    """数值等值（None==None 视为相同；浮点按相对 1e-9 容差）。"""
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    return abs(a - b) <= 1e-9 * max(1.0, abs(a), abs(b))


def normalize(rows: list) -> tuple:
    """store 行 → 观测记录 + 跳过统计。

    ★同 (code, end_date) 若 store 里出现多行（period 与 incremental 两个文件都含该期），
      取 **NOTICE_DATE 最早** 的一份 —— 与 `backfill_finance_ts_em.py::fetch_one` 的口径**完全一致**
      （"PIT 语义：最早公开可得的那一版"）。
    """
    by_key: dict = {}
    skipped = {"no_code": 0, "no_end_date": 0}
    for r in rows:
        code6 = (_txt(r.get("code6") or r.get("code")) or "").split(".")[0].strip()
        if len(code6) != 6 or not code6.isdigit():
            skipped["no_code"] += 1
            continue
        end = _day(r.get("report_date"))
        if not end:
            skipped["no_end_date"] += 1
            continue
        nd = _day(r.get("notice_date"))
        key = (code6, end)
        cur = by_key.get(key)
        if cur is None or (nd and (not cur["notice_date"] or nd < cur["notice_date"])):
            by_key[key] = {
                "code6": code6, "end_date": end, "notice_date": nd,
                "total_revenue": _num(r.get("total_revenue")),
                "n_income": _num(r.get("n_income")),
                "total_equity": _num(r.get("total_equity")),
                "total_share": _num(r.get("total_share")),
                "total_assets": _num(r.get("total_assets")),
                "net_cash_operate": _num(r.get("net_cash_operate")),
            }
    return list(by_key.values()), skipped


def _existing(con: sqlite3.Connection) -> dict:
    """一次性读出库内既有 (code, end_date) → (ann_date, revenue, n_income)。

    ★按 SQLite 现有行读，**不假设列一定存在**（旧库可能还没跑过 PIT 迁移）。
    """
    cols = {r[1] for r in con.execute(f'PRAGMA table_info("{TABLE}")')}
    if not cols:
        return {}
    sel = ["code", "end_date", "ann_date", "total_revenue", "n_income"]
    out = {}
    for r in con.execute(f'SELECT {",".join(sel)} FROM "{TABLE}"'):
        out[(str(r[0]), str(r[1])[:10])] = (str(r[2] or ""), r[3], r[4])
    return out


def sync(con: sqlite3.Connection, obs: list, dry: bool, overwrite_restatement: bool) -> dict:
    """按 PIT 保护规则同步。返回分项计数。"""
    have_cols = {r[1] for r in con.execute(f'PRAGMA table_info("{TABLE}")')}
    usable = [c for c in UPSERT_COLS if c in have_cols] if have_cols else list(UPSERT_COLS)
    missing = [c for c in UPSERT_COLS if c not in usable]
    existing = _existing(con)
    now, today = _now(), date.today().isoformat()

    ins, upd, skip, rev = [], [], 0, []
    for o in obs:
        code = _suffix(o["code6"])
        nd = o["notice_date"]
        row = (code, o["end_date"], nd or "", o["total_revenue"], o["n_income"],
               o["total_equity"], o["total_share"], o["total_assets"], o["net_cash_operate"],
               SOURCE, "announcement_direct", nd or None, nd or None, now,
               f"{nd or 'unknown'}#{today}")
        prev = existing.get((code, o["end_date"]))
        if prev is None:
            ins.append(row)
            existing[(code, o["end_date"])] = (nd or "", o["total_revenue"], o["n_income"])
            continue
        p_ann, p_rev, p_ni = prev[0] or "", prev[1], prev[2]
        if not nd:                                   # 无公告日的新行：不覆盖已有权威行
            skip += 1
            continue
        if not p_ann:
            # ★库里有这期但**没有公告日**（实测 447 行如此）：本次拿到了权威公告日 ⇒ 补上。
            #   不能落进"公告日相同"分支 —— 那会在值相同时直接 skip，ann_date 永远补不上。
            upd.append(row)
            rev.append((code, o["end_date"], nd, p_ann, "ann_date_filled", p_rev, p_ni,
                        o["total_revenue"], o["n_income"],
                        int(not _eq(p_rev, o["total_revenue"])),
                        int(not _eq(p_ni, o["n_income"])), SOURCE, now))
            existing[(code, o["end_date"])] = (nd, o["total_revenue"], o["n_income"])
        elif nd > p_ann:
            # ★重述/更正：默认**不覆盖**（保住最早可得版本），只记账
            rev.append((code, o["end_date"], nd, p_ann, "restatement", p_rev, p_ni,
                        o["total_revenue"], o["n_income"],
                        int(not _eq(p_rev, o["total_revenue"])),
                        int(not _eq(p_ni, o["n_income"])), SOURCE, now))
            if overwrite_restatement:
                upd.append(row)
                existing[(code, o["end_date"])] = (nd, o["total_revenue"], o["n_income"])
            else:
                skip += 1
        elif nd < p_ann:
            upd.append(row)                           # 更早的权威版本 ⇒ 更优 PIT
            rev.append((code, o["end_date"], nd, p_ann, "earlier_version", p_rev, p_ni,
                        o["total_revenue"], o["n_income"], 0, 0, SOURCE, now))
            existing[(code, o["end_date"])] = (nd, o["total_revenue"], o["n_income"])
        else:                                         # 公告日相同
            if _eq(p_rev, o["total_revenue"]) and _eq(p_ni, o["n_income"]):
                skip += 1                             # 幂等重跑
            else:
                upd.append(row)
                rev.append((code, o["end_date"], nd, p_ann, "value_fix", p_rev, p_ni,
                            o["total_revenue"], o["n_income"], 1, 1, SOURCE, now))
                existing[(code, o["end_date"])] = (nd, o["total_revenue"], o["n_income"])

    res = {"insert": len(ins), "update": len(upd), "skip": skip, "revision": len(rev),
           "missing_cols": missing, "usable_cols": len(usable)}
    if dry:
        return res
    con.executescript(REV_DDL)
    idx = {c: i for i, c in enumerate(UPSERT_COLS)}

    # ★★为什么不用 `INSERT OR REPLACE`（2026-10-04 实测踩到，会**静默毁数据**）：
    #   REPLACE 是"整行替换"——凡本通道**取不到的列**都会被写成 NULL。
    #   实测本批量通道的 `total_share` **恒为 None**（上游 `RPT_DMSK_FN_BALANCE` 的 57 列里
    #   根本没有 `SHARE_CAPITAL`），而库内 600519 的 `total_share=1250081664.0`（来自 gpcw 口径）
    #   ⇒ 一次 REPLACE 就会把全市场 5,578 行的股本**全部抹成 NULL**，且不报错、事后只看到
    #   "total_share 全空"。故改为：
    #     · 库里没有 → `INSERT`（只写本通道有的列）；
    #     · 库里已有 → `UPDATE`，**财务列一律 `COALESCE(?, 列)`**（新值为 NULL 时保留原值），
    #       元数据列（ann_date/source/ann_date_source/available_at/…）直接置新。
    #   副作用：**无法用本脚本把某个财务列清成 NULL**（这是刻意的——上游给不出 ≠ 该清零）。
    VALUE_COLS = ["total_revenue", "n_income", "total_hldr_eqy_exc_min_int", "total_share",
                  "total_assets", "net_cash_operate"]
    insert_cols = usable   # ★按列名取位再落位：消灭"列序漂移"（列清单与元组不一致会静默错列）
    meta_cols = ["ann_date", "source", "ann_date_source", "available_at", "source_published_at",
                 "observed_at", "revision_id"]

    if ins:
        ph = ",".join("?" * len(insert_cols))
        con.executemany(f'INSERT OR IGNORE INTO "{TABLE}" ({",".join(insert_cols)}) '
                        f'VALUES ({ph})', [tuple(r[idx[c]] for c in insert_cols) for r in ins])
    if upd:
        vset = ",".join(f"{c}=COALESCE(?,{c})" for c in VALUE_COLS if c in usable)
        mset = ",".join(f"{c}=?" for c in meta_cols if c in usable)
        sql = f'UPDATE "{TABLE}" SET {vset}{"," if vset and mset else ""}{mset} WHERE code=? AND end_date=?'
        params = []
        for r in upd:
            p = [r[idx[c]] for c in VALUE_COLS if c in usable]
            p += [r[idx[c]] for c in meta_cols if c in usable]
            p += [r[idx["code"]], r[idx["end_date"]]]
            params.append(tuple(p))
        con.executemany(sql, params)
    if rev:
        con.executemany(f'INSERT OR REPLACE INTO {REV} (code, end_date, notice_date, prev_ann_date, '
                        f'revision_kind, prev_total_revenue, prev_n_income, new_total_revenue, '
                        f'new_n_income, revenue_changed, n_income_changed, source, observed_at) '
                        f'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)', rev)
    con.commit()
    return res


def stats() -> None:
    if not DB.exists():
        print(f"库不存在：{DB}")
        return
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        print(f"库  : {DB}")
        for t in (TABLE, REV):
            try:
                n = con.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
            except sqlite3.OperationalError:
                print(f"  {t:26s} （无此表）")
                continue
            print(f"  {t:26s} {n:>9,} 行")
        for r in con.execute(f'SELECT COUNT(*), COUNT(DISTINCT code), MIN(end_date), MAX(end_date) '
                             f'FROM "{TABLE}"'):
            print(f"  覆盖：{r[0]:,} 行 / {r[1]:,} 主体 / {r[2]} ~ {r[3]}")
        try:
            print("  --- 公告日权威性（ann_date_source）---")
            for r in con.execute(f'SELECT COALESCE(NULLIF(ann_date_source,\'\'),\'(空)\'), COUNT(*) '
                                 f'FROM "{TABLE}" GROUP BY 1 ORDER BY 2 DESC LIMIT 8'):
                print(f"    {r[0]:22s} {r[1]:>9,}")
        except sqlite3.OperationalError:
            print("    （无 ann_date_source 列，未跑过 PIT 迁移）")
        try:
            print("  --- 修订台账 financials_ts_revision ---")
            for r in con.execute(f'SELECT revision_kind, COUNT(*), COUNT(DISTINCT code) '
                                 f'FROM {REV} GROUP BY 1 ORDER BY 2 DESC'):
                print(f"    {r[0]:16s} {r[1]:>7,} 条 / {r[2]:>5,} 只")
            print("  --- 重述样例（近 5 条）---")
            for r in con.execute(f'SELECT code, end_date, prev_ann_date, notice_date, '
                                 f'revenue_changed, n_income_changed FROM {REV} '
                                 f'WHERE revision_kind=\'restatement\' ORDER BY notice_date DESC LIMIT 5'):
                print(f"    {r[0]:10s} 报告期 {r[1]}  公告日 {r[2]} → {r[3]}  "
                      f"营收变={r[4]} 净利变={r[5]}")
        except sqlite3.OperationalError:
            pass
    finally:
        con.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="财务三表批量通道落库（只读数据源软件 store）")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--stats", action="store_true")
    ap.add_argument("--overwrite-restatement", action="store_true",
                    help="重述时覆盖库内值（默认不覆盖，保住最早可得版本以防 PIT 前视）")
    args = ap.parse_args()

    if args.stats:
        stats()
        return 0

    if not DB.exists():
        print(f"[bulk] 目标库不存在：{DB}（本脚本只做落库，不初始化 332k 行资产）")
        return 2
    t0 = time.time()
    print(f"[bulk] 源 : {src.datasource_root()}\\store\\{DOMAIN}")
    try:
        raw = src.load(DOMAIN)
    except src.ReportsUnavailable as e:
        print(f"[bulk] 取不到数：{e}")
        return 2
    obs, skipped = normalize(raw)
    if not obs:
        print(f"[bulk] store 有 {len(raw)} 行但归一化后 0 条观测（跳过 {skipped}）→ 不写库")
        return 2
    periods = sorted({o["end_date"] for o in obs})
    con = _db()
    try:
        res = sync(con, obs, args.dry_run, args.overwrite_restatement)
        print(f"[bulk] store={len(raw)} 行 → {len(obs)} 条观测"
              f"（报告期 {len(periods)} 个：{periods[0]}~{periods[-1]}；跳过 {skipped}）")
        print(f"[bulk] 插入 {res['insert']} / 更新 {res['update']} / 跳过 {res['skip']} "
              f"/ 记入修订台账 {res['revision']}")
        if res["missing_cols"]:
            print(f"[bulk] ⚠️ 目标库缺列（未写）：{res['missing_cols']}")
        write_n = res["insert"] + res["update"]
        print(f"[结果] 报告期 {periods[0]}~{periods[-1]} 本次"
              f"{'计划写入（dry-run）' if args.dry_run else '写入'} {write_n} 行"
              f"（台账 {res['revision']} 条）耗时 {time.time() - t0:.1f}s")
    finally:
        con.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
