# -*- coding: utf-8 -*-
"""scripts/fix_holder_num_period.py — 回填/修复 finance_ext.db::holder_num 的存量 `period`（F 组 · D8）

★为什么需要这个脚本（2026-10-04 只读实测）
  `data/cache/finance_ext.db::holder_num` 197,017 行里 **191,467 行（97.16%）`period` 为 NULL**，
  而表上**没有 PK/UNIQUE** ⇒ 按 `(code, period)` join 会把这 191,467 行放大约 35×（单键最多 42 行）。
  根因**不是"上游没给"**，而是 writer（`data/migration/m04_finance.py`）**取错列**：
  报告期实际由 `m_timetag`（非空 191,467 行）与 `endDate`（非空 5,550 行）**互补**承载，
  两列**同时非空 = 0 行**；原 writer 只取 `endDate`。
  真键 `(code, endDate, m_timetag)` 的重复组 = **0**，而 `(code, period)` = 5,558 组。
  writer 已由 fix-db-d 修好（回退链 + sha1 `row_key` + PK + 闸门），但**存量行未回填**，
  且迁移源 `D:\\DEEPSEEK\\quant_data\\3_financial_data\\holder_num` **已不存在**
  （实测 `D:\\DEEPSEEK\\quant_data` 已空）⇒ 无法用源 parquet 重建，只能 `UPDATE` 现有行。

★做法（**只填 NULL，绝不覆盖已有值**）
    UPDATE holder_num SET period = COALESCE(m_timetag, endDate)
     WHERE period IS NULL AND COALESCE(m_timetag, endDate) IS NOT NULL
  · 两列都为空的行 **保留 NULL** 并逐条给出原因（**不猜、不 fillna(0)**，AGENTS 数据边界第 5 条）；
  · 回填后仍存在的 `(code, period)` 重合组**不删数据**，只给出结构解释
    （实测：4,420 组，全部 = 同一报告期两个上游版本各出一行：一行有持股数、一行只有 endDate）。

★用法
    python scripts/fix_holder_num_period.py                       # 默认 DRY-RUN（只读，绝不写盘）
    python scripts/fix_holder_num_period.py --apply               # 真回填（前置闸门 + 整库备份）
    python scripts/fix_holder_num_period.py --apply --add-rowkey  # 另补 sha1 row_key + UNIQUE 索引
    python scripts/fix_holder_num_period.py --apply --fix-ann-date       # 另修存量假 ann_date
    python scripts/fix_holder_num_period.py --db <path> [--backup-dir <dir>]   # 演练/测试的临时库

★`--fix-ann-date` 修的是什么（同一个 writer 缺陷的第二处存量）
  `holder_num.declareDate` 实测 5,517 行是 **real**（20251031.0~20260717.0）。原 writer 的
  `norm_date()` 走 `pd.to_datetime(20260425.0)` ⇒ 按**纳秒**解释 ⇒ 得到 1970-01-01，
  于是 PIT 列 `ann_date` 被写成 `'19700101'`（实测 5,517 行）。这不是"顺手改数"：
  `date='19700101'` 会让严格 PIT 逻辑把公告日当成 1970 年（前视/回视都错）。
  ★有闸门：**只更新** `declareDate` 能归一成「合法日历日 且 落在 [20200101, 今天]」的行；
  解析不出的**保持原样**并逐条列出（**不猜、不 fillna(0)**）；只改派生列 `ann_date`，
  **不动**原始列 `m_anntime`（那是上游原值）。

★安全（为什么这样写）
  · DRY-RUN 走 `data.ro_connect.connect_ro`（mode=ro）⇒ **物理上不可能写盘**；
  · `--apply` 前置闸门：① 必需列存在 ② 目标盘剩余空间 ≥ max(--min-free-gb, 库大小+0.2GB)
    ③ 能**立刻**拿到 SQLite 写锁（`BEGIN IMMEDIATE` 成功 = 没有别的写入方正在写；
    这比看 mtime 硬 —— mtime 只能说明"最近被碰过"，锁说明"此刻没人写"）；
  · 备份：先 `PRAGMA wal_checkpoint(TRUNCATE)`（把 -wal 里已提交的行落进主文件，
    否则整文件副本会缺数据 —— 本仓 D1 的教训），再 `shutil.copy2` 整库，并打印 sha256；
  · 回填在**单事务**内完成，且要求 affected rows **精确等于**预测值，否则 ROLLBACK 并如实失败；
  · 收尾 `wal_checkpoint(TRUNCATE)`：让仍硬写 `immutable=1` 的旧读路径也能看到新值
    （本仓多处仍 `?mode=ro&immutable=1`，它**不读**未 checkpoint 的 -wal）。
"""
from __future__ import annotations

import argparse
import hashlib
import shutil
import sqlite3
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

DEFAULT_DB = BASE / "data" / "cache" / "finance_ext.db"
BACKUP_DIR = BASE / "backups" / "holder_num_period"
TABLE = "holder_num"
#: 本脚本依赖的列（缺一个就拒绝运行 —— 失败必须如实失败，而不是"跑完报 OK"）
NEED_COLS = ("code", "period", "m_timetag", "endDate")

#: 回填语句：只动 period IS NULL 的行；两列都空的行**不进 WHERE**（保持 NULL，不猜）
FILL_SQL = (f'UPDATE "{TABLE}" SET period = COALESCE(m_timetag, endDate) '
            f'WHERE period IS NULL AND COALESCE(m_timetag, endDate) IS NOT NULL')
#: 回填后的预期 period 值（用于 dry-run 的**投影**：COALESCE(现值, m_timetag, endDate)）
PROJ = "COALESCE(period, m_timetag, endDate)"
DUP_PROJ_SQL = (f'SELECT COUNT(*) FROM (SELECT code, {PROJ} AS p FROM "{TABLE}" '
                f'GROUP BY 1,2 HAVING COUNT(*)>1)')
DUP_TRUE_KEY_SQL = (f'SELECT COUNT(*) FROM (SELECT code, endDate, m_timetag FROM "{TABLE}" '
                    f'GROUP BY 1,2,3 HAVING COUNT(*)>1)')
#: 假 ann_date 的**精确签名**（norm_date 把 float declareDate 当纳秒的产物）。只认这一个值，
#: 不做模糊匹配/范围匹配 —— 否则可能误改其它恰好是 1970 年形态的合法数据。
ANN_SIGNATURE = "19700101"
#: 合理窗口下限（Lead 口径）：公告日落在 [20200101, 今天] 才允许据 declareDate 回填。
ANN_FLOOR = "20200101"


def _parse_declare_date(v, today: str):
    """`declareDate` → 合法 8 位公告日；解析不出/不在窗口内 ⇒ `(None, 原因)`。

    闸门口径（Lead 2026-10-04）：① 能归一成 8 位数字串 ② 是**合法日历日**（strptime 过得去，
    排除 20260230 这种）③ 落在 `[20200101, 今天]`。任一条不满足 ⇒ 返回 None + 原因，
    **保持原样**（不猜、不 fillna(0)、不做"最近似日期"推断）。
    """
    from datetime import datetime
    if v is None:
        return None, "declareDate 为空"
    if isinstance(v, bool):
        return None, "布尔值"
    if isinstance(v, (int, float)):
        f = float(v)
        if f != int(f):
            return None, f"非整数数值（{f!r}）"
        s = f"{int(f):08d}"
    else:
        s = str(v).strip()
    if len(s) != 8 or not s.isdigit():
        return None, f"非 8 位数字串（{str(v)[:24]!r}）"
    try:
        datetime.strptime(s, "%Y%m%d")
    except ValueError:
        return None, f"不是合法日历日（{s}）"
    if not (ANN_FLOOR <= s <= today):
        return None, f"超出合理窗口 [{ANN_FLOOR}, {today}]（{s}）"
    return s, ""


def ann_scan(con, today: str) -> dict:
    """扫描假 ann_date 存量，并**逐行**判定能不能修（只读）。"""
    rows = list(con.execute(f'SELECT rowid, code, declareDate FROM "{TABLE}" '
                            f'WHERE ann_date = ?', (ANN_SIGNATURE,)))
    fix: dict[str, list[int]] = {}
    bad: list[tuple[int, str, object, str]] = []
    for rid, code, dd in rows:
        v, why = _parse_declare_date(dd, today)
        if v:
            fix.setdefault(v, []).append(rid)
        else:
            bad.append((rid, code, dd, why))
    return {"defect": len(rows), "fix": fix, "bad": bad,
            "fixable": sum(len(v) for v in fix.values())}


def non_trading_days(dates) -> int | None:
    """信息性统计：这些公告日里有几个不是交易日（**不据此改数据**，只供人核查）。"""
    if not dates:
        return None
    try:
        from data.ro_connect import connect_ro
        c = connect_ro(BASE / "data" / "cache" / "sector.db", timeout=10)
        try:
            have = {r[0] for r in c.execute(
                "SELECT date FROM trading_calendar WHERE date >= ? AND date <= ? "
                "AND is_trading_day=1",   # ★日历标志纪律：不滤 flag 会把周末/休市也算成交易日
                (min(dates), max(dates)))}
        finally:
            c.close()
        return sum(1 for d in dates if d not in have)
    except Exception:                                        # noqa: BLE001
        return None


def apply_ann_fix(con, fix: dict) -> int:
    """只更新"能解析"的行（按 rowid 精确定位，不用 LIKE/前缀匹配）。"""
    con.execute("BEGIN IMMEDIATE")
    try:
        n = 0
        for ann, rowids in fix.items():
            for i in range(0, len(rowids), 500):
                batch = rowids[i:i + 500]
                con.executemany(f'UPDATE "{TABLE}" SET ann_date=? WHERE rowid=?',
                                [(ann, r) for r in batch])
                n += len(batch)
        con.commit()
    except Exception:
        try:
            con.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    return n


def scalar(con, sql: str, args=()) -> int:
    return con.execute(sql, args).fetchone()[0]


def metrics(con) -> dict:
    """一次算清"回填前/后"都要用的实测数字（不缓存、不猜）。"""
    m: dict = {}
    m["rows"] = scalar(con, f'SELECT COUNT(*) FROM "{TABLE}"')
    m["period_null"] = scalar(con, f'SELECT COUNT(*) FROM "{TABLE}" WHERE period IS NULL')
    m["fillable"] = scalar(con, f'SELECT COUNT(*) FROM "{TABLE}" '
                                f'WHERE period IS NULL AND COALESCE(m_timetag, endDate) IS NOT NULL')
    m["src_m"] = scalar(con, f'SELECT COUNT(*) FROM "{TABLE}" '
                             f'WHERE period IS NULL AND m_timetag IS NOT NULL')
    m["src_e"] = scalar(con, f'SELECT COUNT(*) FROM "{TABLE}" '
                             f'WHERE period IS NULL AND m_timetag IS NULL AND endDate IS NOT NULL')
    m["undeterminable"] = scalar(con, f'SELECT COUNT(*) FROM "{TABLE}" '
                                      f'WHERE period IS NULL AND COALESCE(m_timetag, endDate) IS NULL')
    # (code,period) 的重合组：回填前 NULL 会自成一堆（SQLite 的 GROUP BY 把 NULL 当相等）
    m["dup_code_period"] = scalar(con, f'SELECT COUNT(*) FROM (SELECT code, period FROM "{TABLE}" '
                                       f'GROUP BY 1,2 HAVING COUNT(*)>1)')
    m["dup_proj"] = scalar(con, DUP_PROJ_SQL)          # 回填后的 (code,period) 重合组（投影）
    m["dup_true_key"] = scalar(con, DUP_TRUE_KEY_SQL)  # 真键 (code,endDate,m_timetag)
    m["non8"] = scalar(con, f"SELECT COUNT(*) FROM \"{TABLE}\" WHERE period IS NOT NULL "
                            f"AND period NOT GLOB '[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]'")
    return m


def undeterminable_rows(con, limit: int = 50) -> list[tuple]:
    """保留 NULL 的行**逐条**给出原因（不合并成一句"无法判定"）。"""
    return list(con.execute(
        f'SELECT rowid, code, endDate, m_timetag, declareDate FROM "{TABLE}" '
        f'WHERE period IS NULL AND COALESCE(m_timetag, endDate) IS NULL LIMIT ?', (limit,)))


def residual_groups(con) -> dict:
    """回填后残留的 (code,period) 重合组是什么结构？（只解释，**绝不**为消重复删数据）"""
    has_holder = bool([1 for d in con.execute(f'PRAGMA table_info("{TABLE}")')
                       if d[1] == "holder_num"])
    hs = "SUM(holder_num IS NULL)" if has_holder else "0"
    rows = list(con.execute(
        f'SELECT COUNT(*), {hs} AS nh FROM "{TABLE}" GROUP BY code, {PROJ} HAVING COUNT(*)>1'))
    out = {"groups": len(rows), "good": 0, "odd": 0, "sizes": {}}
    for n, nh in rows:
        out["sizes"][n] = out["sizes"].get(n, 0) + 1
        # 「正常的双版本行」= 组内**恰好一行**没有持股数（那一行只有 endDate/declareDate）
        if has_holder and n == 2 and nh == 1:
            out["good"] += 1
        elif not has_holder and n == 2:
            out["good"] += 1
        else:
            out["odd"] += 1
    return out


def print_report(m: dict, tag: str) -> None:
    print(f"  [{tag}] 总行数                        {m['rows']:>9,}")
    print(f"  [{tag}] period IS NULL               {m['period_null']:>9,}")
    print(f"  [{tag}] (code,period) 重合组          {m['dup_code_period']:>9,}")
    print(f"  [{tag}] 真键(code,endDate,m_timetag)  {m['dup_true_key']:>9,}  ← 必须 0")
    if m["non8"]:
        print(f"  [{tag}] !! period 非 8 位数字串        {m['non8']:>9,}  ← 需人工核查（本脚本不改格式）")


def file_facts(db: Path) -> None:
    """打印 db / -wal / -shm 的大小与 mtime（"有没有别人在写"的第一手证据）。"""
    print("  文件事实（判断是否有人在写）：")
    for suf in ("", "-wal", "-shm"):
        f = Path(str(db) + suf)
        if not f.exists():
            print(f"    {f.name:<24} <不存在>")
            continue
        st = f.stat()
        print(f"    {f.name:<24} {st.st_size:>12,} B  mtime={time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(st.st_mtime))}")


def preflight(db: Path, min_free_gb: float, timeout: float = 5.0) -> tuple[bool, dict]:
    """--apply 前置闸门：空间 + 写锁。任一不过就**拒绝执行**（不降级、不"尽力而为"）。"""
    info: dict = {}
    size_gb = db.stat().st_size / 2 ** 30
    free_gb = shutil.disk_usage(str(db.parent)).free / 2 ** 30
    need_gb = max(min_free_gb, size_gb + 0.2)   # 备份要再落一份整库 ⇒ 至少留 size+0.2
    info.update(size_gb=size_gb, free_gb=free_gb, need_gb=need_gb)
    ok = free_gb >= need_gb
    print(f"  闸门① 空间: 库 {size_gb:.2f} GB, 盘剩余 {free_gb:.2f} GB, 需要 ≥ {need_gb:.2f} GB  -> "
          f"{'通过' if ok else '拒绝'}")
    wal = Path(str(db) + "-wal")
    if wal.exists() and wal.stat().st_size > 0:
        print(f"  注意: -wal 非空（{wal.stat().st_size:,} B）⇒ 有已提交但未 checkpoint 的行；"
              f"备份前会先 checkpoint(TRUNCATE)")
    # 写锁探测：BEGIN IMMEDIATE 立刻成功 ⇒ 此刻没有别的写入方（比 mtime 判据硬）
    try:
        c = sqlite3.connect(str(db), timeout=timeout)
        try:
            c.execute("BEGIN IMMEDIATE")
            c.execute("ROLLBACK")
        finally:
            c.close()
        info["lock"] = "空闲"
        print("  闸门② 写锁: BEGIN IMMEDIATE 立即成功 ⇒ 此刻没有别的写入方在写  -> 通过")
    except sqlite3.Error as e:
        info["lock"] = repr(e)
        ok = False
        print(f"  闸门② 写锁: 拿不到写锁（{e}）-> 拒绝（可能有别的写入方在写，请稍后重试）")
    return ok, info


def backup(db: Path, backup_dir: Path) -> tuple[Path, int, str]:
    """整库备份（先 checkpoint 再 copy2 + sha256）—— 副本必须**包含 -wal 里的行**。"""
    backup_dir.mkdir(parents=True, exist_ok=True)
    dst = backup_dir / f"{db.name}.{time.strftime('%Y%m%d_%H%M%S')}.bak"
    c = sqlite3.connect(str(db), timeout=120)
    try:
        c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except sqlite3.Error as e:
        print(f"  [警告] checkpoint 失败（{e}）；仍按当前主文件副本备份（**副本可能少 -wal 行**）")
    finally:
        c.close()
    shutil.copy2(db, dst)
    h = hashlib.sha256()
    with open(dst, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return dst, dst.stat().st_size, h.hexdigest()


def apply_fill(con: sqlite3.Connection, expected: int) -> int:
    """单事务回填；affected 与预测不符 ⇒ ROLLBACK（失败必须如实失败，不留半截数据）。"""
    con.execute("BEGIN IMMEDIATE")
    try:
        n = con.execute(FILL_SQL).rowcount
        if n != expected:
            con.execute("ROLLBACK")
            raise RuntimeError(f"affected={n} != 预测 {expected} ⇒ 已 ROLLBACK，未改任何行")
        con.commit()
    except Exception:
        try:
            con.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    return n


def add_rowkey(con: sqlite3.Connection) -> dict:
    """补 `row_key`（业务字段 sha1）+ UNIQUE 索引 —— 回答"回填后能否把 (code,period) 做 PK"。

    为什么**不能**用 UNIQUE(code, period)：回填后实测仍有 4,420 组重合（同一报告期两个上游
    版本各出一行，业务合法）⇒ 该约束会直接建不上，或逼人删数据。真键含可空列（AGENTS 第 9 条
    禁止可空列进 PK）⇒ 用 `sha1(code|endDate|m_timetag)`（先例 `lhb_dept_daily`），
    且与 writer 共用 `data.data_contract.row_key_of`（**同一判据**，不另写一套）。
    """
    from data.data_contract import row_key_of
    cols = [d[1] for d in con.execute(f'PRAGMA table_info("{TABLE}")')]
    created = False
    if "row_key" not in cols:
        con.execute(f'ALTER TABLE "{TABLE}" ADD COLUMN "row_key" TEXT')
        created = True
    todo = list(con.execute(f'SELECT rowid, code, endDate, m_timetag FROM "{TABLE}" '
                            f'WHERE row_key IS NULL'))
    con.execute("BEGIN IMMEDIATE")
    try:
        for i in range(0, len(todo), 5000):
            batch = [(row_key_of(c, e, mt), rid) for rid, c, e, mt in todo[i:i + 5000]]
            con.executemany(f'UPDATE "{TABLE}" SET row_key=? WHERE rowid=?', batch)
        con.commit()
    except Exception:
        con.execute("ROLLBACK")
        raise
    con.execute(f'CREATE UNIQUE INDEX IF NOT EXISTS ux_holder_num_rowkey ON "{TABLE}" (row_key)')
    con.commit()
    res = {
        "column_created": created,
        "filled": len(todo),
        "null_row_key": scalar(con, f'SELECT COUNT(*) FROM "{TABLE}" WHERE row_key IS NULL'),
        "dup_row_key": scalar(con, f'SELECT COUNT(*) FROM (SELECT row_key FROM "{TABLE}" '
                                   f'GROUP BY 1 HAVING COUNT(*)>1)'),
    }
    return res


def checkpoint(con: sqlite3.Connection, db: Path) -> None:
    r = con.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    wal = Path(str(db) + "-wal")
    print(f"  checkpoint(TRUNCATE) -> {r}；-wal 现 {wal.stat().st_size if wal.exists() else 0:,} B"
          f"（0 = immutable=1 的旧读路径也能看到新值）")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="回填 finance_ext.db::holder_num 的存量 period（默认 dry-run，只读）")
    ap.add_argument("--db", default=str(DEFAULT_DB), help=f"目标库（默认 {DEFAULT_DB}）")
    ap.add_argument("--apply", action="store_true", help="真正写入（默认只读 dry-run）")
    ap.add_argument("--add-rowkey", action="store_true",
                    help="额外补 sha1 row_key 列 + UNIQUE 索引（需与 --apply 同用）")
    ap.add_argument("--fix-ann-date", action="store_true",
                    help="额外修存量假 ann_date（'19700101'，pit 列污染；需与 --apply 同用）")
    ap.add_argument("--no-backup", action="store_true", help="apply 时不备份（**不推荐**）")
    ap.add_argument("--backup-dir", default=str(BACKUP_DIR), help=f"备份目录（默认 {BACKUP_DIR}）")
    ap.add_argument("--min-free-gb", type=float, default=1.5, help="apply 前要求的最小剩余空间 GB")
    args = ap.parse_args(argv)

    db = Path(args.db)
    print("=" * 78)
    print(f"holder_num period 回填  [{'APPLY 写入' if args.apply else 'DRY-RUN 只读'}]  {db}")
    print("=" * 78)
    if not db.exists():
        print(f"  [拒绝] 库不存在：{db}")
        return 2
    if args.add_rowkey and not args.apply:
        print("  [拒绝] --add-rowkey 必须与 --apply 同用（它要写 DDL，没有 dry-run 意义）")
        return 2
    if args.fix_ann_date and not args.apply:
        print("  [拒绝] --fix-ann-date 必须与 --apply 同用（dry-run 本来就只报数字）")
        return 2
    today = time.strftime("%Y%m%d")

    from data.ro_connect import connect_ro
    con = connect_ro(db, timeout=30)
    try:
        cols = [d[1] for d in con.execute(f'PRAGMA table_info("{TABLE}")')]
        if not cols:
            print(f"  [拒绝] 表 {TABLE} 不存在（cols={cols}）")
            return 2
        missing = [c for c in NEED_COLS if c not in cols]
        if missing:
            print(f"  [拒绝] 缺列 {missing}（本脚本只认 code/period/m_timetag/endDate 这套结构）")
            return 2
        before = metrics(con)
        print("--- 回填前（实测）---")
        print_report(before, "前")
        print(f"  [前] period IS NULL 由谁供给: m_timetag {before['src_m']:,} 行 / "
              f"endDate(回退) {before['src_e']:,} 行 / 两列都空 {before['undeterminable']:,} 行")
        print("--- 将执行 ---")
        print(f"  {FILL_SQL}")
        print(f"  将更新 {before['fillable']:,} 行；回填后 period IS NULL 应剩 "
              f"{before['undeterminable']:,} 行（两列都空 ⇒ **保留 NULL，不猜**）")
        if before["undeterminable"]:
            print("  保留 NULL 的逐条原因（上限 50 条）：")
            for rid, code, ed, mt, dd in undeterminable_rows(con):
                print(f"    rowid={rid} code={code} endDate={ed!r} m_timetag={mt!r} declareDate={dd!r}"
                      f" ⇒ 报告期两列来源皆空，无法判定（不填 0、不填占位）")
        print(f"  投影: 回填后 (code,period) 重合组 = {before['dup_proj']:,}"
              f"（回填前 {before['dup_code_period']:,}）")
        verdict = ("**不应**建 UNIQUE(code, period)：投影仍有 "
                   f"{before['dup_proj']:,} 组重合（同一报告期两个上游版本各出一行，业务合法）"
                   if before["dup_proj"] else "投影为 0 组，但 period 仍可空 ⇒ 依旧不能进 PK")
        print(f"  ★PK/UNIQUE 结论: {verdict}")
        print("    正确做法: UNIQUE(row_key)，row_key = sha1(code|endDate|m_timetag)"
              "（可空列不进 PK，AGENTS 第 9 条；先例 lhb_dept_daily）"
              + ("" if "row_key" in cols else "；本表当前**无** row_key 列 ⇒ 可用 --add-rowkey 补"))
        # ★④ ann_date 假日期存量（同一个 writer 缺陷的第二处）：**先报数字**，再决定修不修
        if "ann_date" not in cols:
            print("--- 存量假 ann_date：本库无 ann_date 列 ⇒ 跳过 ---")
        else:
            ann = ann_scan(con, today)
            print("--- 存量假 ann_date（同一 writer 缺陷：norm_date 把 float declareDate 当纳秒）---")
            print(f"  ann_date='{ANN_SIGNATURE}' 行数            {ann['defect']:>9,}")
            if ann["defect"]:
                ds = sorted(ann["fix"])
                nt = non_trading_days(ds)
                print(f"    ├ declareDate 可归一成合法 8 位日期  {ann['fixable']:>9,}"
                      f"（窗口 [{ANN_FLOOR}, {today}]"
                      + (f"，日期范围 {ds[0]}..{ds[-1]}" if ds else "") + "）")
                print(f"    └ 解析不出（**保持原样**，不猜）      {len(ann['bad']):>9,}")
                if nt is not None:
                    print(f"    信息性: 上述公告日里非交易日 {nt} 个（**不据此改数据**，只供核查）")
                for rid, code, dd, why in ann["bad"][:50]:
                    print(f"      rowid={rid} code={code} declareDate={dd!r} ⇒ {why}（保持原样）")
                print(f"  --apply --fix-ann-date 将更新 {ann['fixable']:,} 行"
                      f"（只改派生列 ann_date，不动原始列 m_anntime）")
            else:
                print("  无假 ann_date 存量。")
    finally:
        con.close()

    if not args.apply:
        print("\n[DRY-RUN] 未写任何字节（连接是 mode=ro）。要真回填请加 --apply（会先整库备份）。")
        return 0

    print("--- apply 前置闸门 ---")
    file_facts(db)
    ok, _info = preflight(db, args.min_free_gb)
    if not ok:
        print("  [拒绝] 前置闸门未通过，未做任何写入。")
        return 2

    bak = None
    if args.no_backup:
        print("  [警告] --no-backup：跳过备份（无法回滚！）")
    else:
        bak, bsize, bsha = backup(db, Path(args.backup_dir))
        print(f"  备份: {bak}  ({bsize/2**20:.1f} MB, sha256={bsha[:16]}...)")
        print(f"  回滚命令: Copy-Item -LiteralPath '{bak}' -Destination '{db}' -Force")

    con = sqlite3.connect(str(db), timeout=120)
    try:
        expected = scalar(con, f'SELECT COUNT(*) FROM "{TABLE}" '
                               f'WHERE period IS NULL AND COALESCE(m_timetag, endDate) IS NOT NULL')
        n = apply_fill(con, expected)
        print(f"  已回填 {n:,} 行（单事务，affected 与预测一致）")
        if args.add_rowkey:
            rk = add_rowkey(con)
            print(f"  row_key: 新建列={rk['column_created']}, "
                  f"填充 {rk['filled']:,} 行, NULL={rk['null_row_key']}, "
                  f"重复组={rk['dup_row_key']}（必须 0）")
            if rk["null_row_key"] or rk["dup_row_key"]:
                print("  [失败] row_key 有 NULL/重复 ⇒ UNIQUE 约束未真正成立，请人工核查")
                checkpoint(con, db)
                return 1
        ann_before = ann_after = 0
        if "ann_date" in cols:
            ann_before = scalar(con, f'SELECT COUNT(*) FROM "{TABLE}" WHERE ann_date = ?',
                                (ANN_SIGNATURE,))
            if args.fix_ann_date:
                ann = ann_scan(con, today)
                if ann["fix"]:
                    n_ann = apply_ann_fix(con, ann["fix"])
                    print(f"  ann_date: 已修 {n_ann:,} 行"
                          f"（只改可解析的；解析不出的 {len(ann['bad']):,} 行保持原样）")
                else:
                    print(f"  ann_date: 无可修行（可解析 0 / 解析不出 {len(ann['bad']):,}）")
            ann_after = scalar(con, f'SELECT COUNT(*) FROM "{TABLE}" WHERE ann_date = ?',
                               (ANN_SIGNATURE,))
        after = metrics(con)
        print("--- 回填后（实测）---")
        print_report(after, "后")
        res = residual_groups(con)
        print(f"  [后] 残留 (code,period) 重合组 = {res['groups']:,}；组大小分布 {res['sizes']}；"
              f"其中「双版本正常行」= {res['good']:,}，结构异常 = {res['odd']:,}")
        print(f"  [后] 总行数 {after['rows']:,}（回填前 {before['rows']:,}）"
              f" ⇒ {'行数未变，一行业未删' if after['rows'] == before['rows'] else '!! 行数变了，必须核查'}")
        if args.fix_ann_date or ann_before:
            print(f"  [后] ann_date='{ANN_SIGNATURE}' 行数 {ann_after:,}（修复前 {ann_before:,}）")
        checkpoint(con, db)
        bad = (after["period_null"] != before["undeterminable"]) or (after["dup_true_key"] != 0) \
            or (after["rows"] != before["rows"]) or (res["odd"] != 0) \
            or (ann_after > ann_before)
        if bad:
            print("  [失败] 回填后状态与预期不符（见上），请人工核查；备份可用于回滚")
            return 1
        print("\n[完成] period 回填成功；未删除任何行；残留重合组已给出结构解释。")
        print("  复核: SELECT COUNT(*), SUM(period IS NULL) FROM holder_num;")
        return 0
    finally:
        con.close()


if __name__ == "__main__":
    sys.exit(main())
