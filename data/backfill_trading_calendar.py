# -*- coding: utf-8 -*-
"""data/backfill_trading_calendar.py — 交易日历回补（★两条来源，分工与优先级见下）★2026-10-02 / 2026-10-04

来源一：`--source bars`（默认；2026-10-02 起就有）—— 从 **bars.db 上证综指派生**
  · 某日"是交易日" = 该日上证综指在 bars.db 有行（指数每个交易日必有一行，停牌不适用于指数）；
  · 为保证 1990-1999 早期也有（当时指数行存在、个股极少），额外要求"全市场当日行数 ≥ 1"，
    不做人为阈值（避免把真实交易日判成非交易日）；
  · 表结构只有 `(date TEXT, is_trading_day INTEGER)` → 幂等：`INSERT OR REPLACE`；
  · ★**结构上只能判过去**：末行 = 最近一个 **已收盘** 交易日（2026-10-04 实测 = `20260930`）。
    之后的日期（含国庆 2026-10-01~10-07）它**永远补不出来** —— 这正是旧
    `monitor/hours.py:78 weekday_fallback`（只认周内）把 10-01/10-02 判成交易日的根因。

来源二：`--source official`（★2026-10-04 E 组新增）—— 深交所官方**排定表**（含未来）
  · 取数：`data/trade_calendar.py::official_schedule(force=True, years=(今年, 明年))`
    → `data/adata_source.py::official_trade_calendar()`（adata `stock.info.trade_calendar()`，
    深交所 `szse.cn/api/.../monthList`；实测 **365 行 / 2026-01-01~2026-12-31 / 242 个交易日 / 2.04s**；
    实测 2026-10-01~10-07 `trade_status=0`、**2026-10-08=1（复市首日）**、2026-12-28~31=1）；
  · ★**优先级**（单日判定的唯一口径在 `data/trade_calendar.py`）：
      ① 离线 `trading_calendar` 命中 → 用它（历史权威：由真实成交派生）；
      ② 未命中且官方排定表覆盖 → 用它（未来排定）；
      ③ 都不行 → `unknown`（如实说"不知道"，**绝不**回退 `weekday()<5`）。
    两条来源**互补不冲突**：bars 派生的管过去，官方排定表管未来。
  · ★两点纪律（写死在代码里，不靠人记）：
      ① **只新增/覆盖未来排定日**：`date <= 受保护历史边界` 的行**一律不动**。
         边界 = `trading_calendar` 的 `MAX(date)`（2026-10-04 实测 `20260930`，**动态派生**而不是
         写死日期——它会随 bars.db 派生推进，AGENTS「会变的东西不写死」）；
         dry-run 打印 `将新增 N 行 / 将覆盖 M 行 / 受保护历史 K 行`；M>0 必须显式
         `--allow-overwrite` 才写（否则拒绝并逐条列出差异）；
      ② 目标表可选：`--into main`（= `trading_calendar`，任务书原话）/ `--into official`
         （= `trading_calendar_official`，**新独立表**）。
         ★`--source official` **默认 dry-run**，写库必须显式 `--apply`，写前自动备份目标库
         （SQLite 在线备份 API，兼容 deck 正在读）。

★★为什么 `--into main` 有风险（实测证据，勿跳过）
------------------------------------------------
一旦 `trading_calendar` 里出现未来行，仓内 **3 处**查询会把"最近已收盘交易日"读成**未来日**：
  · `data/cnequity_source.py:132-133` `SELECT DISTINCT date FROM trading_calendar ORDER BY date DESC LIMIT 5`
    （★**连 `is_trading_day` 都不过滤**；它是全仓 `as_of` 的"最近已收盘交易日"唯一实现，
    被 `fetch_index_valuation` / `fetch_consensus_snap` / `fetch_block_trade` /
    `fetch_trading_status` / `fetch_futures_official` 复用）；
  · `data/fetch_hithink_pools.py:256` `SELECT MAX(date) FROM trading_calendar WHERE is_trading_day=1`；
  · `data/fetch_hithink_futures.py:255` 同款 `MAX(date)`。
⇒ 这三处都不在本次修复的写入范围内 ⇒ **先给这 3 处加 `date<=今天` 上界，再 `--into main --apply`**；
  在那之前请用 `--into official`（新表零副作用：今天没有任何调用方读它）。
  本脚本在 `--into main` 时**每次都会打印**这条警告（含 file:line），不让人踩第二次。

用法：
    python data/backfill_trading_calendar.py --dry-run                    # 来源一（bars）演练
    python data/backfill_trading_calendar.py                              # 来源一 落库（1990-12-19 → 今）
    python data/backfill_trading_calendar.py --source official            # 来源二 演练（默认 dry-run）
    python data/backfill_trading_calendar.py --source official --into official --apply   # 写独立表（推荐）
    python data/backfill_trading_calendar.py --source official --apply --db <temp.db>    # 临时库自测
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:                     # 允许 `python data/backfill_trading_calendar.py`
    sys.path.insert(0, str(BASE))

BARS = BASE / "data" / "cache" / "bars.db"
DB = BASE / "data" / "cache" / "sector.db"
SOURCE = "derived:bars.db/SH.000001"

#: 任务书要求**必须**保护的边界（历史行由 bars.db 真实成交派生）；实际边界取
#: `max(该常量, trading_calendar 的 MAX(date))` —— 见 `history_cutoff()` 的说明。
HISTORY_CUTOFF_FLOOR = "20260930"

#: 目标表映射（`--into`）
TABLES = {"main": "trading_calendar", "official": "trading_calendar_official"}

#: `--into main` 必打印的风险证据（file:line 已在仓内实测确认）
FUTURE_ROW_RISK = (
    "  · data/cnequity_source.py:132-133  SELECT DISTINCT date FROM trading_calendar "
    "ORDER BY date DESC LIMIT 5（★不过滤 is_trading_day ⇒ as_of 会被读成未来日）",
    "  · data/fetch_hithink_pools.py:256   SELECT MAX(date) FROM trading_calendar WHERE is_trading_day=1",
    "  · data/fetch_hithink_futures.py:255 同款 MAX(date) WHERE is_trading_day=1",
)


def _p(msg: str) -> None:
    print(msg, flush=True)


def _ro(db):
    """只读连接（★D1 约定：走 `data/ro_connect.connect_ro`，不手写 `immutable=1`）。"""
    from data.ro_connect import connect_ro
    return connect_ro(db, timeout=30)


def _table_names(con) -> set:
    return {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _table_rows(db, table) -> dict:
    """目标表现有行 `{date: bool}`；库/表不存在 → `{}`。"""
    if not db.exists():
        return {}
    try:
        con = _ro(db)
        try:
            if table not in _table_names(con):
                return {}
            return {str(r[0]): bool(r[1]) for r in
                    con.execute("SELECT date, is_trading_day FROM %s" % table)}
        finally:
            con.close()
    except Exception:                                                          # noqa: BLE001
        return {}


def history_cutoff(db=DB) -> str:
    """受保护历史边界 = `max(20260930, trading_calendar 的 MAX(date))`。

    ★为什么动态派生：`20260930` 只是**今天**的边界（bars.db 派生到哪算哪），写死它会随派生推进而过期
    （AGENTS：会变的东西不写死）；取 `MAX(date)` 同时满足任务书"不得改动 20260930 及之前的行"。
    """
    rows = _table_rows(db, TABLES["main"])
    mx = max(rows) if rows else ""
    return max(HISTORY_CUTOFF_FLOOR, mx)


def coverage(db=DB) -> dict:
    """`trading_calendar` 现状（只读；库不存在 → 全 None）。"""
    if not db.exists():
        return {"rows": 0, "trading_days": None, "min": None, "max": None,
                "rows_before_2016": 0}
    con = _ro(db)
    try:
        n, t, mn, mx = con.execute("SELECT COUNT(*), SUM(is_trading_day), MIN(date), MAX(date) "
                                   "FROM %s" % TABLES["main"]).fetchone()
        pre = con.execute("SELECT COUNT(*) FROM %s WHERE date<'20160104'"
                          % TABLES["main"]).fetchone()[0]
        return {"rows": n, "trading_days": t, "min": mn, "max": mx, "rows_before_2016": pre}
    finally:
        con.close()


# ---------------------------------------------------------------------------
# 来源一：bars.db 派生（原逻辑保留，只把只读连接换成 D1 的 connect_ro）
# ---------------------------------------------------------------------------
#: ★2026-11-16：个股覆盖判据阈值（当日 `adjust='qfq'` 去重只数 ≥ 此值 ⇒ 判交易日）。
#:   为什么必须加这条：原实现**只认 `bars.db` 的上证综指**（`code='SH.000001'`），而指数序列实测
#:   ① 缺 2026-10-08（当日个股 5,550 只有数据、指数 0 行）⇒ 那天被判成**非交易日**；
#:   ② 末行只到 2026-11-12（个股已到 11-13+）⇒ 派生日历天然落后。
#:   实测正常交易日个股 5,55x 只、节假日 0 只 ⇒ 阈值 1000 有 5 倍余量，不会把节假日判成交易日。
DEFAULT_MIN_CODES = 1000
#: 个股覆盖判据的回看窗口（天）。见 `_trade_days()` 的性能说明：全历史 GROUP BY 在云盘上 >5 分钟。
COVER_WINDOW_DAYS = 400


def _min_codes() -> int:
    """阈值可配：`config/params.yaml → data.trade_calendar.calendar_min_codes`（缺省 1000）。"""
    try:
        import yaml
        cfg = yaml.safe_load((BASE / "config" / "params.yaml").read_text(encoding="utf-8")) or {}
        v = ((cfg.get("data") or {}).get("trade_calendar") or {}).get("calendar_min_codes")
        return int(v) if v else DEFAULT_MIN_CODES
    except Exception:                                                  # noqa: BLE001
        return DEFAULT_MIN_CODES


def _trade_days(b) -> list:
    """交易日集合 = 指数有行 ∪ 个股覆盖 ≥ 阈值（近端）→ 排序后的 8 位日期。

    ★并集而不是替换：早期（1990 年代）个股覆盖少，指数才是唯一证据；近年个股覆盖稳，
      指数序列反而可能缺口/滞后 ⇒ 两条证据互补，任一成立即判交易日。

    ★性能：个股覆盖判据**只查最近 `COVER_WINDOW_DAYS` 天**。全历史 `GROUP BY date` 要扫
      3,900 万行，在云盘上实测 >5 分钟（2026-11-16 卡在这里）——而「指数序列缺口」正是近端
      现象（实测 2026-10-08 个股 5,550 只、指数 0 行），历史上指数是全的，不需要这条判据。
    """
    idx = {str(r[0]).replace("-", "")[:8] for r in b.execute(
        "SELECT DISTINCT date FROM daily_bar WHERE code='SH.000001'")}
    try:
        mx = str(b.execute("SELECT MAX(date) FROM daily_bar").fetchone()[0])
    except Exception:                                                    # noqa: BLE001
        mx = None
    stk = set()
    if mx:
        cutoff = (datetime.strptime(mx[:10], "%Y-%m-%d") - timedelta(days=COVER_WINDOW_DAYS)
                  ).strftime("%Y-%m-%d")
        mc = _min_codes()
        stk = {str(r[0])[:10].replace("-", "")[:8] for r in b.execute(
            "SELECT date FROM daily_bar WHERE adjust='qfq' AND date >= ? GROUP BY date "
            "HAVING COUNT(DISTINCT code) >= ?", (cutoff, mc))}
    return sorted(idx | stk)


def _run_bars(db: Path, dry_run: bool) -> int:
    _p("[来源一] bars.db 派生（上证综指 ∪ 个股覆盖≥%d 只；只能判过去，末行 = 最近已收盘交易日）"
       % _min_codes())
    _p("[现状] " + json.dumps(coverage(db), ensure_ascii=False))

    b = _ro(BARS)
    try:
        # ★bars.db 的日期是 'YYYY-MM-DD'，而 trading_calendar 用 'YYYYMMDD'（既有行实测如此）→ 统一成 8 位
        days = _trade_days(b)
    finally:
        b.close()
    rows = [(d, 1) for d in days]
    _p("[计划] 从 bars.db 派生 %d 个交易日（%s → %s）"
       % (len(rows), days[0] if days else "-", days[-1] if days else "-"))
    if dry_run:
        _p("[dry-run] 未写库")
        return 0

    con = sqlite3.connect(str(db), timeout=180)
    try:
        con.execute("PRAGMA busy_timeout=180000")
        con.executemany("INSERT OR REPLACE INTO %s (date, is_trading_day) VALUES (?,?)"
                        % TABLES["main"], rows)
        con.commit()
        # 非交易日补 0：把区间内缺失的日历日也补上（便于直接查"某天是不是交易日"）
        d0 = date(int(days[0][:4]), int(days[0][4:6]), int(days[0][6:]))
        d1 = date(int(days[-1][:4]), int(days[-1][4:6]), int(days[-1][6:]))
        have = {d for d, _ in rows}
        miss, promoted = [], []
        cur = d0
        while cur <= d1:
            s = cur.strftime("%Y%m%d")
            if s not in have:
                # ★2026-11-16：缺失日**不能一律补 0** —— 11-13 是交易日，只是 bars 当天只落了
                #   774 只（< 覆盖阈值）⇒ 被当成"休市"写进 0，`trade_calendar` 从此判它非交易日
                #   （守卫 F3b/F4 直接抓到 20261113 不一致）。这里问一次**官方离线排定表**：
                #   官方说交易日 ⇒ 补 1；官方没覆盖（历史）⇒ 维持 0（与既有行为一致）。
                verdict = None
                try:
                    from data import trade_calendar as _tc
                    verdict, _basis = _tc.official_lookup(s)
                except Exception:                                      # noqa: BLE001
                    verdict = None
                if verdict:
                    promoted.append((s, 1))
                else:
                    miss.append((s, 0))
            cur += timedelta(days=1)
        if promoted:
            con.executemany("INSERT OR REPLACE INTO %s (date, is_trading_day) VALUES (?,?)"
                            % TABLES["main"], promoted)
            con.commit()
            _p("[官方排定表] 补 %d 个「bars 缺口但在官方交易日历里是交易日」的日期：%s"
               % (len(promoted), ", ".join(d for d, _ in promoted[:8])))
        if miss:
            con.executemany("INSERT OR REPLACE INTO %s (date, is_trading_day) VALUES (?,?)"
                            % TABLES["main"], miss)
            con.commit()
        _p("[写入] 交易日 %d 行 + 官方补判 %d 行 + 非交易日 %d 行"
           % (len(rows), len(promoted), len(miss)))
    finally:
        con.close()

    _p("[补全后] " + json.dumps(coverage(db), ensure_ascii=False))
    return 0


# ---------------------------------------------------------------------------
# 来源二：官方排定表（默认 dry-run；写库要 --apply；只碰未来行）
# ---------------------------------------------------------------------------
def plan_official(db: Path, table: str, rows: dict) -> dict:
    """官方排定表 vs 目标表现状 → 计划（纯比对，不改库）。"""
    cutoff = history_cutoff(db)
    have = _table_rows(db, table)
    new, overwrite, same, guarded = [], [], 0, 0
    for d8 in sorted(rows):
        flag = bool(rows[d8])
        if d8 <= cutoff:                       # ★受保护历史：一律不动
            guarded += 1
            continue
        cur = have.get(d8)
        if cur is None:
            new.append((d8, int(flag)))
        elif cur != flag:
            overwrite.append((d8, cur, flag))
        else:
            same += 1
    return {"table": table, "cutoff": cutoff, "new": new, "overwrite": overwrite,
            "same": same, "guarded": guarded, "have": len(have)}


def _backup(db: Path) -> Path:
    """写前备份（SQLite **在线备份 API**，不会读到撕裂页；deck 正在读也安全）。"""
    dest_dir = db.parent / "backups"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / ("%s.bak-%s" % (db.name, time.strftime("%Y%m%d_%H%M%S")))
    src = sqlite3.connect("file:%s?mode=ro" % db.as_posix(), uri=True, timeout=60)
    try:
        dst = sqlite3.connect(str(dest))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    return dest


def _run_official(db: Path, table: str, args) -> int:
    from data import trade_calendar as tc

    _p("[来源二] 深交所官方排定表（含未来）；通道 = %s" % (tc.source() or "（无离线源）"))
    years = (date.today().year, date.today().year + 1)
    rows = tc.official_schedule(force=True, years=years)
    if not rows:
        _p("[失败] 官方排定表取不到（网络不通 / 包不可用 / 离线文件为空）→ **不做任何写入**，返回 1")
        return 1
    ks = sorted(rows)
    _p("[排定表] %d 行 / %s~%s / 其中交易日 %d 天"
       % (len(rows), ks[0], ks[-1], sum(1 for v in rows.values() if v)))

    if args.into == "main":
        _p("[警告] --into main（往 trading_calendar 写**未来行**）有已知副作用，先看这三处再决定：")
        for line in FUTURE_ROW_RISK:
            _p(line)
        _p("        改用安全路径：--into official（写独立表 trading_calendar_official，零副作用）")

    plan = plan_official(db, table, rows)
    _p("[计划] table=%s 受保护历史边界=%s | 将新增 %d 行 / 将覆盖 %d 行 / 已一致 %d 行 / 受保护历史(<=%s) %d 行"
       % (table, plan["cutoff"], len(plan["new"]), len(plan["overwrite"]), plan["same"],
          plan["cutoff"], plan["guarded"]))
    if plan["overwrite"]:
        _p("[覆盖明细] 未来排定日与库内值不一致（逐条列出，写库需 --allow-overwrite）：")
        for d8, old, new in plan["overwrite"][:20]:
            _p("    %s: 库内 is_trading_day=%d → 排定表 %d" % (d8, old, new))
    if plan["new"]:
        _p("[新增明细] 前 5 行 = %s%s"
           % (plan["new"][:5], " …" if len(plan["new"]) > 5 else ""))

    if args.dry_run or not args.apply:
        _p("[dry-run] 未写库（★来源二默认 dry-run：要写必须显式 --apply）")
        return 0
    if plan["overwrite"] and not args.allow_overwrite:
        _p("[拒绝] 有 %d 行会覆盖未来排定值且未给 --allow-overwrite → 不写（如实失败，不静默覆盖）"
           % len(plan["overwrite"]))
        return 2
    if not plan["new"] and not (plan["overwrite"] and args.allow_overwrite):
        _p("[跳过] 无新增行 → 不写库")
        return 0

    if not args.no_backup:
        dest = _backup(db)
        _p("[备份] %s" % dest)

    con = sqlite3.connect(str(db), timeout=180)
    written: list = []
    try:
        con.execute("PRAGMA busy_timeout=180000")
        con.execute("CREATE TABLE IF NOT EXISTS %s (date TEXT, is_trading_day INTEGER)" % table)
        con.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_%s_date ON %s(date)" % (table, table))
        written = list(plan["new"])
        if plan["overwrite"] and args.allow_overwrite:
            written += [(d8, int(new)) for d8, _old, new in plan["overwrite"]]
        con.executemany("INSERT OR REPLACE INTO %s (date, is_trading_day) VALUES (?,?)" % table,
                        written)
        con.commit()
        _p("[写入] 新增 %d 行 + 覆盖 %d 行 → %s（历史行 0 行被改）"
           % (len(plan["new"]), len(written) - len(plan["new"]), table))
    finally:
        con.close()

    after = _table_rows(db, table)
    bad = [d8 for d8, flag in written if after.get(d8) != bool(flag)]
    _p("[校验] %s 现有 %d 行 / min=%s / max=%s / 写后与排定表不一致 %d 行"
       % (table, len(after), min(after) if after else "-", max(after) if after else "-", len(bad)))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(
        description="交易日历回补（来源一=bars.db 派生「只判过去」/ 来源二=深交所官方排定表「含未来」）")
    ap.add_argument("--dry-run", action="store_true", help="只演练不写库")
    ap.add_argument("--source", choices=("bars", "official"), default="bars",
                    help="bars=从 bars.db 上证综指派生（默认）；official=官方排定表（默认 dry-run，写库要 --apply）")
    ap.add_argument("--into", choices=("main", "official"), default="main",
                    help="目标表：main=trading_calendar（任务书原话，★有已知副作用）/ "
                         "official=trading_calendar_official（独立表，零副作用）")
    ap.add_argument("--apply", action="store_true",
                    help="★来源二写库必须显式给（不给就只演练）")
    ap.add_argument("--allow-overwrite", action="store_true",
                    help="允许覆盖未来排定日的既有值（默认拒绝并逐条列出）")
    ap.add_argument("--no-backup", action="store_true", help="★不要用：跳过写前备份")
    ap.add_argument("--db", default="", help="目标 sector.db（默认 data/cache/sector.db；自测传临时库副本）")
    args = ap.parse_args()

    db = Path(args.db) if args.db else DB
    if args.source == "bars":
        if args.into != "main":
            _p("[说明] 来源一（bars 派生）固定写 trading_calendar（2000 年以来的既有行为），--into 被忽略")
        return _run_bars(db, args.dry_run)
    return _run_official(db, TABLES[args.into], args)


if __name__ == "__main__":
    raise SystemExit(main())
