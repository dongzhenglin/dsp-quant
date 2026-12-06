# -*- coding: utf-8 -*-
"""data/backfill_lhb_pre2010.py  龙虎榜 2005-01-01 ~ 2009-12-31 断点续传回补（2026-09-13 新增）

背景：data/cache/lhb_full.db 表 lhb_detail 原本只有 2010-01-04 起的数据
      （由 data/fetch_events_akshare.py --which lhb --since 2010-01-01 写入）。
      东财接口实测覆盖 2005 起，本脚本把 2005-2009 补齐。

设计约束（与既有实现严格一致，不另创 schema）：
  * 表结构 / 列映射 / 代码规范化 / 单位 / 去重语义 **完全复用** data/fetch_events_akshare.py：
      - DDL 原样照抄（CREATE TABLE IF NOT EXISTS，已存在时是空操作）
      - 列映射：close←收盘价 pct_chg←涨跌幅 turnover_ratio←换手率 lhb_amount←龙虎榜成交额
                buy_amount←龙虎榜买入额 sell_amount←龙虎榜卖出额 net_buy←龙虎榜净买额
                reason←上榜原因[:200] interp←解读[:200] source="akshare"
      - 代码规范化：str(code).split(".")[0].zfill(6) -> 纯 6 位数字（**不加 .SH/.SZ 后缀**，
        与库内 2010+ 的 206173 行格式一致；全库 LENGTH(code)==6）
      - 单位：金额为元、价格为元、涨跌幅/换手率为百分数（原样透传，不做换算）
      - 去重语义：INSERT OR REPLACE + 主键 (date, code)（同一 (date,code) 多条上榜原因时后者覆盖前者）
  * 按月分片（单请求 ≤ 1 个自然月，必然 ≤ 1 个季度），串行单线程
  * 东财限流：每次请求之间 sleep(random.uniform(1.0, 1.5)) 抖动
  * 失败重试 3 次（指数退避 2s / 4s / 8s），即最多 4 次尝试
  * 幂等 + 断点续传：月份已入库（SELECT DISTINCT substr(date,1,7)）则跳过；逐月 commit
  * 无网络 / 接口报错不崩：记日志 + 落失败清单 logs/backfill_lhb_pre2010_failed.csv，继续下一月
  * 清空 HTTP(S)_PROXY 等代理环境变量（本机代理会干扰国内源）

用法（Windows，仓库根 = D:\\DEEPSEEK\\DSHQuant）：
  $env:PYTHONUTF8='1'
  .venv\\Scripts\\python.exe data\\backfill_lhb_pre2010.py --dry-run   # 只打印将拉的月份与覆盖情况，不写库
  .venv\\Scripts\\python.exe data\\backfill_lhb_pre2010.py --status    # 进度
  .venv\\Scripts\\python.exe data\\backfill_lhb_pre2010.py             # 全量回补 2005-01-01~2009-12-31
  .venv\\Scripts\\python.exe data\\backfill_lhb_pre2010.py --force     # 忽略已有月份，强制重拉目标区间

退出码：0 = 全部成功（含「该月无数据」的空月份）；1 = 存在失败月份（见 failed.csv）；2 = 参数/环境错误。
"""
from __future__ import annotations

import argparse
import csv
import os
import random
import sqlite3
import sys
import time
import warnings
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path

warnings.filterwarnings("ignore")

# —— 本机代理会干扰国内源：在任何网络库/akshare 导入前清空 ——
for _k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(_k, None)

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

CACHE = BASE / "data" / "cache"
LOGS = BASE / "logs"
DB_PATH = CACHE / "lhb_full.db"
LOG_PATH = LOGS / "backfill_lhb_pre2010.log"
FAIL_CSV = LOGS / "backfill_lhb_pre2010_failed.csv"

START = "2005-01-01"
END = "2009-12-31"
TABLE = "lhb_detail"
SOURCE_TAG = "akshare"
SLEEP_MIN, SLEEP_MAX = 1.0, 1.5     # 东财限流抖动区间（秒）
RETRIES = 3                          # 失败后重试 3 次 -> 最多 4 次尝试
BACKOFF_BASE = 2.0                   # 指数退避：2s / 4s / 8s

# DDL 原样来自 data/fetch_events_akshare.py:LHB_DDL（不要改，否则与既有库不一致）
LHB_DDL = """CREATE TABLE IF NOT EXISTS lhb_detail (
    date TEXT NOT NULL, code TEXT NOT NULL, name TEXT,
    close REAL, pct_chg REAL, turnover_ratio REAL, lhb_amount REAL,
    buy_amount REAL, sell_amount REAL, net_buy REAL, reason TEXT, interp TEXT,
    source TEXT, updated_at TEXT, PRIMARY KEY (date, code))"""

_LOG_FH = None


# --------------------------------------------------------------------------- 基础工具
@contextmanager
def _no_proxy():
    """请求期间确保代理变量为空（与 fetch_events_akshare.py 同语义）。"""
    keys = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")
    saved = {k: os.environ.get(k) for k in keys}
    for k in keys:
        os.environ.pop(k, None)
    try:
        yield
    finally:
        for k, v in saved.items():
            if v is not None:
                os.environ[k] = v


def _log(msg: str, also_print: bool = True) -> None:
    line = "%s %s" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg)
    if also_print:
        print(line, flush=True)
    global _LOG_FH
    if _LOG_FH is not None:
        _LOG_FH.write(line + "\n")
        _LOG_FH.flush()


def _open_log() -> None:
    global _LOG_FH
    LOGS.mkdir(parents=True, exist_ok=True)
    _LOG_FH = open(LOG_PATH, "a", encoding="utf-8")


def _close_log() -> None:
    global _LOG_FH
    if _LOG_FH is not None:
        _LOG_FH.close()
        _LOG_FH = None


def _f(x):
    """与 fetch_events_akshare.py 一致：不可转 float 或 NaN 一律 None。"""
    try:
        v = float(x)
        return v if v == v else None
    except Exception:
        return None


def _cols(df):
    return {str(c): c for c in df.columns}


def _pick(cols, *keys, default=None):
    for k in keys:
        for name, real in cols.items():
            if k in name:
                return real
    return default


def norm_code(v) -> str:
    """代码规范化：与 fetch_events_akshare.py 完全一致 —— 去后缀 + zfill(6)，输出纯 6 位。"""
    return str(v).split(".")[0].zfill(6)


# --------------------------------------------------------------------------- 月份分片
def month_shards(start=None, end=None):
    """把 [start, end] 切成自然月分片，返回 [(YYYY-MM, YYYYMMDD, YYYYMMDD), ...]。"""
    s = datetime.strptime(start or START, "%Y-%m-%d").date()
    e = datetime.strptime(end or END, "%Y-%m-%d").date()
    if s > e:
        raise ValueError("start 不能晚于 end：%s > %s" % (start or START, end or END))
    out = []
    cur = s.replace(day=1)
    while cur <= e:
        nxt = (cur.replace(day=28) + timedelta(days=4)).replace(day=1)   # 下月 1 号
        last = nxt - timedelta(days=1)
        a = max(cur, s)
        b = min(last, e)
        assert (b - a).days < 92, "单片超过 1 个季度：%s~%s" % (a, b)
        out.append(("%04d-%02d" % (cur.year, cur.month), a.strftime("%Y%m%d"), b.strftime("%Y%m%d")))
        cur = nxt
    return out


def covered_months(con) -> dict:
    """已入库月份 -> 行数。判定口径：SELECT DISTINCT substr(date,1,7)。"""
    try:
        rows = con.execute(
            "SELECT substr(date,1,7) ym, COUNT(*) FROM %s WHERE date IS NOT NULL GROUP BY 1" % TABLE
        ).fetchall()
    except sqlite3.OperationalError:
        return {}
    return {str(r[0]): int(r[1]) for r in rows if r[0]}


def _connect(readonly: bool = False, create: bool = False) -> sqlite3.Connection:
    if readonly:
        if not DB_PATH.exists():
            raise FileNotFoundError("数据库不存在：%s" % DB_PATH)
        con = sqlite3.connect("file:%s?mode=ro" % DB_PATH.as_posix(), uri=True, timeout=60)
    else:
        if create:
            CACHE.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(DB_PATH), timeout=60)
    con.execute("PRAGMA busy_timeout=60000")
    return con


# --------------------------------------------------------------------------- 抓取
def fetch_month(s: str, e: str, month: str):
    """抓取单月原始 DataFrame，失败重试 RETRIES 次（指数退避）。返回 (df, attempts)。"""
    import akshare as ak
    last = None
    for i in range(RETRIES + 1):
        try:
            with _no_proxy():
                df = ak.stock_lhb_detail_em(start_date=s, end_date=e)
            return df, i + 1
        except Exception as ex:                       # 超时 / 连接失败 / 接口报错
            last = ex
            if i < RETRIES:
                wait = BACKOFF_BASE * (2 ** i)
                _log("  [retry] %s 第 %d/%d 次尝试失败：%s —— %.1fs 后重试"
                     % (month, i + 1, RETRIES + 1, str(ex)[:120], wait))
                time.sleep(wait)
    raise RuntimeError(str(last)[:300] if last else "unknown")


def rows_from_df(df):
    """DataFrame -> 待写库行（列映射与 fetch_events_akshare.py 逐字一致）。"""
    c = _cols(df)
    for need in ("代码", "上榜日"):
        if _pick(c, need) is None:
            raise RuntimeError("接口列结构变化，缺少列：%s（实际列=%s）" % (need, list(c)))
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    rows = []
    for _, r in df.iterrows():
        day = str(r[_pick(c, "上榜日", default=list(c)[0])])[:10]
        code = norm_code(r[_pick(c, "代码")])
        rows.append((
            day, code, str(r[_pick(c, "名称")]),
            _f(r.get(_pick(c, "收盘价"))), _f(r.get(_pick(c, "涨跌幅"))),
            _f(r.get(_pick(c, "换手率"))), _f(r.get(_pick(c, "龙虎榜成交额"))),
            _f(r.get(_pick(c, "龙虎榜买入额"))), _f(r.get(_pick(c, "龙虎榜卖出额"))),
            _f(r.get(_pick(c, "龙虎榜净买额"))),
            str(r.get(_pick(c, "上榜原因"), ""))[:200], str(r.get(_pick(c, "解读"), ""))[:200],
            SOURCE_TAG, now))
    return rows


INSERT_SQL = ("INSERT OR REPLACE INTO %s "
              "(date,code,name,close,pct_chg,turnover_ratio,lhb_amount,"
              "buy_amount,sell_amount,net_buy,reason,interp,source,updated_at) "
              "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)" % TABLE)


def write_failures(failures) -> None:
    LOGS.mkdir(parents=True, exist_ok=True)
    with open(FAIL_CSV, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["month", "start_date", "end_date", "attempts", "error", "logged_at"])
        for it in failures:
            w.writerow([it["month"], it["start"], it["end"], it["attempts"],
                        it["error"], it["logged_at"]])


def cmd_status() -> int:
    shards = month_shards()
    con = _connect(readonly=True)
    cov = covered_months(con)
    tot = con.execute("SELECT COUNT(*), MIN(date), MAX(date) FROM %s" % TABLE).fetchone()
    byyear = dict(con.execute(
        "SELECT substr(date,1,4), COUNT(*) FROM %s GROUP BY 1" % TABLE).fetchall())
    tgt = [sh for sh in shards if sh[0] in cov]
    con.close()

    print("== 龙虎榜 pre-2010 回补状态 ==", flush=True)
    print("DB        : %s  (表 %s，主键 (date, code))" % (DB_PATH, TABLE), flush=True)
    print("库内总计  : %d 行  %s ~ %s" % (tot[0], tot[1], tot[2]), flush=True)
    print("目标区间  : %s ~ %s  共 %d 个月" % (START, END, len(shards)), flush=True)
    print("已覆盖    : %d 个月   待回补：%d 个月" % (len(tgt), len(shards) - len(tgt)), flush=True)
    print("-" * 64, flush=True)
    for ym, s, e in shards:
        if ym in cov:
            print("  %s  [已覆盖 %6d 行]   %s~%s" % (ym, cov[ym], s, e), flush=True)
        else:
            print("  %s  [缺失]            %s~%s" % (ym, s, e), flush=True)
    print("-" * 64, flush=True)
    print("2005-2009 各年行数（库内实际）：", flush=True)
    for y in ("2005", "2006", "2007", "2008", "2009"):
        print("  %s: %s" % (y, byyear.get(y, 0)), flush=True)
    return 0


def cmd_dry_run(force: bool = False) -> int:
    shards = month_shards()
    con = _connect(readonly=True)
    cov = covered_months(con)
    con.close()
    todo = [sh for sh in shards if force or sh[0] not in cov]
    print("== DRY-RUN（不写库）==", flush=True)
    print("DB           : %s" % DB_PATH, flush=True)
    print("目标区间     : %s ~ %s（%d 个自然月，单请求 ≤ 1 个季度）" % (START, END, len(shards)), flush=True)
    print("限流         : 串行单线程，请求间隔 %.1f~%.1fs 抖动；失败重试 %d 次（指数退避 %.0fs 起）"
          % (SLEEP_MIN, SLEEP_MAX, RETRIES, BACKOFF_BASE), flush=True)
    print("将请求月份   : %d 个；将跳过（已入库）: %d 个" % (len(todo), len(shards) - len(todo)), flush=True)
    print("-" * 64, flush=True)
    for ym, s, e in shards:
        tag = "已覆盖 %6d 行 -> 跳过" % cov[ym] if (ym in cov and not force) else "将拉取"
        if ym in cov and force:
            tag = "将拉取（--force，覆盖已有 %d 行）" % cov[ym]
        print("  %s  %s~%s  %s" % (ym, s, e, tag), flush=True)
    print("-" * 64, flush=True)
    eta = len(todo) * (1.25 + 1.2)
    print("预计耗时     : 约 %.1f 分钟（按每请求 ~1.2s + 抖动 1.25s 估）" % (eta / 60.0), flush=True)
    print("DRY-RUN 结束：未写入任何数据。", flush=True)
    return 0


def cmd_backfill(force: bool = False) -> int:
    _open_log()
    t_start = time.time()
    shards = month_shards()
    failures = []
    inserted = 0
    empties = []
    skipped = 0
    _log("=" * 78)
    _log("开始龙虎榜回补 目标区间 %s ~ %s（%d 个月）force=%s" % (START, END, len(shards), force))

    try:
        con = _connect(create=True)
        con.execute(LHB_DDL)
        con.commit()
        cov = covered_months(con)
        _log("回补前：库内共 %d 行，%s ~ %s"
             % con.execute("SELECT COUNT(*), MIN(date), MAX(date) FROM %s" % TABLE).fetchone())

        nreq = 0
        for idx, (ym, s, e) in enumerate(shards, 1):
            if ym in cov and not force:
                skipped += 1
                _log("[%2d/%d] [skip]  %s 已入库 %d 行" % (idx, len(shards), ym, cov[ym]))
                continue
            if nreq > 0:
                time.sleep(random.uniform(SLEEP_MIN, SLEEP_MAX))    # 东财限流抖动
            nreq += 1
            t0 = time.time()
            try:
                df, attempts = fetch_month(s, e, ym)
            except Exception as ex:
                err = str(ex)[:300]
                failures.append({"month": ym, "start": s, "end": e, "attempts": RETRIES + 1,
                                 "error": err, "logged_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
                write_failures(failures)
                _log("[%2d/%d] [FAIL] %s %s~%s 重试 %d 次仍失败：%s（已记入 %s）"
                     % (idx, len(shards), ym, s, e, RETRIES, err[:150], FAIL_CSV.name))
                continue

            if df is None or len(df) == 0:
                empties.append(ym)
                _log("[%2d/%d] [empty] %s %s~%s 接口返回 0 行（不写库、不算失败）"
                     % (idx, len(shards), ym, s, e))
                continue

            try:
                rows = rows_from_df(df)
            except Exception as ex:
                failures.append({"month": ym, "start": s, "end": e, "attempts": attempts,
                                 "error": "解析失败: " + str(ex)[:250],
                                 "logged_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
                write_failures(failures)
                _log("[%2d/%d] [FAIL] %s 解析失败：%s" % (idx, len(shards), ym, str(ex)[:150]))
                continue

            uniq = len({(r[0], r[1]) for r in rows})
            con.executemany(INSERT_SQL, rows)
            con.commit()                                   # 逐月落盘 -> 真断点续传
            inserted += uniq
            collapse = len(rows) - uniq
            _log("[%2d/%d] [ok]   %s %s~%s -> 原始 %d 行 / 入库 %d 行%s（%.1fs）"
                 % (idx, len(shards), ym, s, e, len(rows), uniq,
                    "，%d 条同日同码多原因按主键后者覆盖" % collapse if collapse else "",
                    time.time() - t0))

        tot = con.execute("SELECT COUNT(*), MIN(date), MAX(date) FROM %s" % TABLE).fetchone()
        byyear = con.execute(
            "SELECT substr(date,1,4) y, COUNT(*), COUNT(DISTINCT code) FROM %s "
            "WHERE date >= ? AND date <= ? GROUP BY 1 ORDER BY 1" % TABLE, (START, END)).fetchall()
        dup = con.execute(
            "SELECT COUNT(*) FROM (SELECT date,code FROM %s GROUP BY 1,2 HAVING COUNT(*)>1)" % TABLE
        ).fetchone()[0]
        precov = con.execute(
            "SELECT COUNT(*) FROM (SELECT DISTINCT substr(date,1,7) m FROM %s WHERE date < ?)" % TABLE,
            (START,)).fetchone()[0]
        con.close()

        _log("-" * 78)
        _log("本次入库 %d 行；跳过 %d 个月；空月份 %d 个 %s；失败月份 %d 个"
             % (inserted, skipped, len(empties), empties if empties else "", len(failures)))
        _log("回补后：库内共 %d 行 %s ~ %s" % (tot[0], tot[1], tot[2]))
        _log("2005-2009 覆盖：")
        for y, n, nc in byyear:
            _log("  %s: %d 行 / %d 只" % (y, n, nc))
        _log("2010 之前残留月份数（应为 0）：%d" % precov)
        _log("全库主键重复数（应为 0）：%d" % dup)
        _log("耗时 %.1f 秒" % (time.time() - t_start))
        if failures:
            _log("!! 失败月份 %d 个，清单见 %s" % (len(failures), FAIL_CSV))
        else:
            _log("全部月份处理完成，无失败。")
        write_failures(failures)          # 无失败时也落一份表头清单，保证文件存在
    except KeyboardInterrupt:
        _log("!! 收到 Ctrl-C，已提交的月份保持有效（逐月 commit），下次运行自动续传。")
        write_failures(failures)
        _close_log()
        return 1
    _close_log()
    return 1 if failures else 0


def main() -> int:
    global START, END
    ap = argparse.ArgumentParser(description="龙虎榜 2005-2009 回补（复用 lhb_detail 既有 schema）")
    ap.add_argument("--dry-run", action="store_true", help="只打印将拉取的月份与已覆盖情况，不写库")
    ap.add_argument("--status", action="store_true", help="显示进度")
    ap.add_argument("--force", action="store_true", help="忽略已入库月份，强制重拉目标区间")
    ap.add_argument("--start", default=START, help="起始日 YYYY-MM-DD（默认 %s）" % START)
    ap.add_argument("--end", default=END, help="结束日 YYYY-MM-DD（默认 %s）" % END)
    args = ap.parse_args()

    START, END = args.start, args.end
    try:
        month_shards()
    except Exception as ex:
        print("参数错误：%s" % ex, flush=True)
        return 2

    if args.status:
        return cmd_status()
    if args.dry_run:
        return cmd_dry_run(force=args.force)
    return cmd_backfill(force=args.force)


if __name__ == "__main__":
    sys.exit(main())
