# -*- coding: utf-8 -*-
"""data/fetch_hot_rank.py — 人气/热门榜 + 限售解禁落库（补 DSHQuant 缺口 2，★2026-10-04 新增）

背景（为什么这是个真缺口）
--------------------------
★2026-10-04 实测：DSHQuant 既有 `data/` 下 `grep -ri "人气榜|hot_rank|热门概念|解禁|lifting"` **零命中** ——
本系统**此前没有**「同花顺热股榜 / 东财股吧人气榜 / 同花顺热门概念 / 限售解禁」这四类数据。
它们都是**情绪面/事件面**的高频代理（涨停梯队之外的「散户关注度」与「供给冲击前瞻」），
且 `lifting` 的上游是**同花顺**（`data.10jqka.com.cn/market/xsjj/...`，HTML 表格 + cookie），
**独立于东财** —— 这在以「数据源软件」+ 东财为主的本机里是少见的非东财通道。
统一取数层是 `data/adata_source.py`，本脚本**只负责落库**。

★★ 落库分区的唯一依据：`as_of`，**不能用系统日期**
----------------------------------------------------
这四类数据都是**当日（最近交易日）快照**：漏一天即永久缺口、不可回补。
而本机 2026-10-04 是**国庆休市**（`adata.stock.info.trade_calendar()` 实测 2026-10-01~10-08
`trade_status=0`）——若用系统日期当分区键，数据会被写进 `2026-10-04` 这个**根本不存在的交易日**，
把「同一天的数据」拆成两天的两份，还会让「今天到底抓没抓」变得不可判。
⇒ 一律用 `adata_source.latest_trade_date()`：取「**<= 今天**的最近一个 `trade_status==1` 的行」，
   实测 2026-10-04 → **2026-09-30**。
+ **交叉验证「榜单内容确实是 09-30 的」**（★同日实测，两条独立线吻合）：
   `hot_rank_100_ths` 榜首 002242 九阳股份 `change_pct=10.0352`，
   而 bars.db `daily_bar`（'002242.SZ'，2026-09-30）`pct_chg=10.04`；
   次席 000678 襄阳轴承 9.9829 vs bars.db 9.98 —— 两线一致 ⇒ as_of=2026-09-30 站得住。
⇒ 若交易日历取不到，本脚本**拒绝用系统日期兜底**（宁可退出码 1 并报明原因，也不写错分区）。
   要人工覆盖用 `--as-of YYYY-MM-DD`（显式，且会打印警告）。

产出
----
`data/cache/hot_rank.db`（PK 均含 `as_of` ⇒ **同一天重复跑幂等，不同天累积**）
    `hot_rank_ths`     同花顺热股榜 100（rank/stock_code/change_pct/hot_value/pop_tag/concept_tag）
    `pop_rank_east`    东财股吧人气榜 100（rank/stock_code/price/change/change_pct）★见下「波动」
    `hot_concept_ths`  同花顺热门概念/行业 20（plate_type 1=概念 2=行业）
    `lifting`          限售解禁（同花顺，含**未来**解禁日；volume=股 amount=元 ratio=% price=元）
    `mine_clearance`   通达信扫雷（可选，`--with-mine CODE`）
每行另带 `fetched_at`（本机抓取时刻，用于区分「数据是哪天抓的」与「数据属于哪天」）。

★`pop_rank_east` 是本机**波动项**（不是本脚本的 bug）：该端点内部两跳，第二跳
  `push2.eastmoney.com/api/qt/ulist.np/get` 会 `RemoteDisconnected`（第一跳 `emappdata` 正常 100 行）。
  ★2026-12-01 R732 复核更正：其中**一部分**是 IPv6 黑洞（东财 AAAA 记录 + 本机 IPv6 边缘断连），
  已由 `data/net_ipv4.py` **全局强制 IPv4** 修掉（`data/__init__` 自动安装，`DSQ_FORCE_IPV4=0` 可关）；
  但 `clist/ulist` **列表端点另有独立的长冷却**（实测 IPv4 下连续请求后仍被拒 ≥10min，而 kline/datacenter 正常）。
  ⇒ 取不到时本脚本**如实打印跳过原因并继续**（不做伪兜底、不写空表冒充「当天没人气榜」）。

用法
----
    python data/fetch_hot_rank.py                  # 抓当日快照落库（幂等）
    python data/fetch_hot_rank.py --with-industry   # 概念+行业两张榜（plate_type=2）
    python data/fetch_hot_rank.py --with-mine 600519
    python data/fetch_hot_rank.py --stats
    python data/fetch_hot_rank.py --dry-run
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from data import adata_source as AS                                          # noqa: E402

_DDL = """
CREATE TABLE IF NOT EXISTS hot_rank_ths (
    as_of TEXT NOT NULL, rank INTEGER, stock_code TEXT NOT NULL, short_name TEXT,
    change_pct REAL, hot_value REAL, pop_tag TEXT, concept_tag TEXT, fetched_at TEXT,
    PRIMARY KEY (as_of, stock_code));
CREATE TABLE IF NOT EXISTS pop_rank_east (
    as_of TEXT NOT NULL, rank INTEGER, stock_code TEXT NOT NULL, short_name TEXT,
    price REAL, change REAL, change_pct REAL, fetched_at TEXT,
    PRIMARY KEY (as_of, stock_code));
CREATE TABLE IF NOT EXISTS hot_concept_ths (
    as_of TEXT NOT NULL, plate_type INTEGER NOT NULL, rank INTEGER,
    concept_code TEXT NOT NULL, concept_name TEXT, change_pct REAL, hot_value REAL,
    hot_tag TEXT, fetched_at TEXT,
    PRIMARY KEY (as_of, plate_type, concept_code));
CREATE TABLE IF NOT EXISTS lifting (
    as_of TEXT NOT NULL, stock_code TEXT NOT NULL, short_name TEXT, lift_date TEXT NOT NULL,
    volume REAL, amount REAL, ratio REAL, price REAL, fetched_at TEXT,
    PRIMARY KEY (as_of, stock_code, lift_date));
CREATE TABLE IF NOT EXISTS mine_clearance (
    as_of TEXT NOT NULL, stock_code TEXT NOT NULL, short_name TEXT, score REAL,
    f_type TEXT, s_type TEXT, t_type TEXT, reason TEXT, fetched_at TEXT,
    PRIMARY KEY (as_of, stock_code, f_type, s_type, t_type));
"""

# 表名 → 列（顺序即 INSERT 顺序；as_of 与 fetched_at 由落库方统一注入）
_TABLES = {
    "hot_rank_ths": ["as_of", "rank", "stock_code", "short_name", "change_pct",
                     "hot_value", "pop_tag", "concept_tag", "fetched_at"],
    "pop_rank_east": ["as_of", "rank", "stock_code", "short_name", "price", "change",
                      "change_pct", "fetched_at"],
    "hot_concept_ths": ["as_of", "plate_type", "rank", "concept_code", "concept_name",
                        "change_pct", "hot_value", "hot_tag", "fetched_at"],
    "lifting": ["as_of", "stock_code", "short_name", "lift_date", "volume", "amount",
                "ratio", "price", "fetched_at"],
    "mine_clearance": ["as_of", "stock_code", "short_name", "score", "f_type", "s_type",
                       "t_type", "reason", "fetched_at"],
}


def _db_path() -> Path:
    p = Path(str(AS._cfg().get("hot_db") or "data/cache/hot_rank.db"))
    return p if p.is_absolute() else BASE / p


def _conn() -> sqlite3.Connection:
    p = _db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(p), timeout=120)
    con.execute("PRAGMA busy_timeout=120000")
    con.executescript(_DDL)
    return con


def _write(con: sqlite3.Connection, table: str, df, as_of: str, extra: dict | None = None) -> tuple:
    """**快照式**写入：先删该 as_of 的旧行，再 `INSERT OR REPLACE`；返回 (写入行数, 删掉的旧行数)。

    ★★为什么必须「先删后插」而不是只靠 `INSERT OR REPLACE`（★2026-10-04 实测踩到）：
      PK 是 `(as_of, stock_code)`，同一天重复跑时**只有仍在榜上的票会被覆盖**，
      而**当天掉出榜的票会作为旧行留库** ⇒ 同一天的快照会累积成「多次抓取的并集」。
      实测：修完一个无关 bug 后，同一天跑两次，`hot_rank_ths` 从 100 行变成 **103 行**
      （榜单在两次抓取之间换过 3 只票）。100 行的榜变成 103 行 = 静默的数据污染。
      ⇒ 一个 `as_of` 只应有一份「最近一次成功抓取的完整快照」。
    ★只在**确实拿到了新数据**时才删（取不到 → 调用方直接跳过，绝不清空已有的好数据）。
    ★删除范围限定在同一个 as_of（+ 同一 plate_type），故「不同天累积」语义不变。
    """
    cols = _TABLES[table]
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    scope = {"as_of": as_of}
    for k, v in (extra or {}).items():
        if k in cols:                        # 只把确实入表的固定列纳入快照标识（如 plate_type）
            scope[k] = v
    cond = " AND ".join("%s=?" % k for k in scope)
    old = con.execute("SELECT COUNT(*) FROM %s WHERE %s" % (table, cond),
                      tuple(scope.values())).fetchone()[0]
    con.execute("DELETE FROM %s WHERE %s" % (table, cond), tuple(scope.values()))
    rows = []
    for r in df.itertuples(index=False):
        d = dict(zip(df.columns, r))
        if extra:
            d.update(extra)
        d["as_of"] = as_of
        d["fetched_at"] = now
        rows.append(tuple(d.get(c) for c in cols))
    con.executemany("INSERT OR REPLACE INTO %s (%s) VALUES (%s)"
                    % (table, ",".join(cols), ",".join("?" * len(cols))), rows)
    con.commit()
    return len(rows), old


#: 本次运行的机器可读摘要（`fallback_used` 等），供「数据源软件」等调用方读取；日志里同样有。
LAST_RUN: dict = {}


def _hithink_hot_fallback(as_of: str, dry_run: bool) -> dict:
    """★脆弱主源回落：adata 的**同花顺热股榜**取到 0 行时，改走 hithink-finance 的同花顺热榜/飙升榜。

    为什么是「另一张表」而不是塞进 `hot_rank_ths`：
      两个口径**都叫同花顺**，但**不是同一份数据** —— 实测量级就不同（adata `hot_rank_ths` 100 行 /
      hithink `special_data_hot_stock_list` **30 行**），字段集也不同（hithink 带 `heat`/`rank_change`/
      `rank_trend`，adata 带 `change_pct`/`hot_value`/`pop_tag`/`concept_tag`）。
      混进同一张表 = 同表两口径（AGENTS.md 明令禁止的静默坑）。
      ⇒ 落到 `data/cache/hot_rank.db::hot_rank_hithink_daily` + `skyrocket_hithink_daily`（新表，
        `source='hithink_finance'`），并在这里把 `fallback_used=True` 与原因一并返回。
    失败**不吞**：异常/0 行明细逐条放进 `errors`，由调用方打出来。
    """
    if str(BASE) not in sys.path:
        sys.path.insert(0, str(BASE))
    from data import fetch_hithink_pools as HP                             # noqa: PLC0415
    try:
        r = HP.write_live_lists(as_of=as_of, dry_run=dry_run)
    except Exception as e:                                                # noqa: BLE001
        return {"fallback_used": True, "ok": False, "rows": 0,
                "errors": ["%s %s" % (type(e).__name__, str(e)[:160])]}
    r["ok"] = not r.get("errors")
    r["rows"] = int(r.get("hot", 0)) + int(r.get("skyrocket", 0))
    return r


def stats(con: sqlite3.Connection) -> None:
    print("[统计] 实测时间 %s" % datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    for t in _TABLES:
        try:
            n, days, mn, mx = con.execute(
                "SELECT COUNT(*), COUNT(DISTINCT as_of), MIN(as_of), MAX(as_of) FROM %s" % t
            ).fetchone()
        except sqlite3.OperationalError:
            print("  %s: 表不存在" % t)
            continue
        print("  %s: 行=%d 快照日=%d 区间=%s~%s" % (t, n, days, mn, mx))
    # lifting 的 lift_date 是**未来**解禁日，与 as_of 不同轴，单独列出以免误读
    try:
        a, b = con.execute("SELECT MIN(lift_date), MAX(lift_date) FROM lifting").fetchone()
        print("  lifting.lift_date（解禁日，含未来）=%s ~ %s" % (a, b))
    except sqlite3.OperationalError:
        pass


def main() -> int:
    ap = argparse.ArgumentParser(description="人气/热门榜 + 限售解禁落库（adata → hot_rank.db）")
    ap.add_argument("--stats", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--as-of", default="", help="显式覆盖快照交易日（默认取最近一个 <= 今天的交易日）")
    ap.add_argument("--with-industry", action="store_true", help="同时抓同花顺行业榜 plate_type=2")
    ap.add_argument("--with-mine", default="", help="额外抓通达信扫雷，值=6 位代码")
    ap.add_argument("--no-hithink-fallback", dest="hithink_fallback", action="store_false",
                    help="关闭主源 0 行时回落 hithink 热榜/飙升榜（默认开启）")
    args = ap.parse_args()

    con = _conn()
    try:
        if args.stats:
            stats(con)
            return 0

        if args.as_of:
            as_of = str(args.as_of)[:10]
            print("[警告] 使用 --as-of 显式覆盖 = %s（非从交易日历推导；请自证该日确实是交易日）" % as_of)
        else:
            as_of = AS.latest_trade_date()
            # ★★R613：adata 日历不可用时，**回退到仓库的公共日历入口** data/trade_calendar.py。
            #   起因（2026-11-25 实测）：adata.stock.info.trade_calendar() 返回的不是 JSON
            #   ⇒ JSONDecodeError ⇒ 本脚本连续失败、hot_rank 停在 11-24。
            #   为什么这个回退**不违反**"不能用系统日期"的原则：
            #     trade_calendar.py 自述是「交易日判定的唯一公共入口」，数据源是
            #     data/cache/calendar/official_sse_2026.csv —— **上交所官方排定表**，
            #     实测 is_trading_day(今天)=(True,'official_schedule')、
            #     latest_closed_trade_date()=2026-11-24 ⇒ 比 adata 更权威，且**不是猜测**。
            if not as_of:
                try:
                    from data.trade_calendar import latest_closed_trade_date as _lct
                    as_of = _lct()
                except Exception as _e:
                    print("[警告] 官方日历回退也失败：%s" % str(_e)[:80])
                if as_of:
                    print("[as_of] adata 日历不可用 ⇒ 回退官方日历（data/trade_calendar.py）= %s" % as_of)
            if not as_of:
                print("[失败] 交易日历取不到（adata 与官方日历均不可用）→ 拒绝用系统日期兜底；"
                      "如需强写请显式 --as-of YYYY-MM-DD")
                return 1
            print("[as_of] 最近一个 <= 今天的交易日 = %s（★不用系统日期 %s：休市日会写错分区）"
                  % (as_of, datetime.now().strftime("%Y-%m-%d")))

        # (表名, DataFrame, 额外固定列) —— ★hot_concept_ths 的 plate_type 必须在 PK 里显式给出，
        #   否则 `NOT NULL constraint failed: hot_concept_ths.plate_type`（首次实现实测踩到）
        plan = []      # type: list

        df = None
        primary_err = ""
        try:
            df = AS.hot_rank_ths()
        except Exception as e:                                            # noqa: BLE001
            primary_err = "%s %s" % (type(e).__name__, str(e)[:160])
            print("[取数] hot_rank_ths 主源异常：%s" % primary_err)
        plan.append(("hot_rank_ths", df, None))
        print("[取数] hot_rank_ths: %s" % ((" %d 行" % len(df)) if df is not None else "取不到（None）"))

        # ★脆弱主源回落（adata → hithink-finance）。触发条件：主源取到 0 行或抛异常。
        #   任何一种主源可用时**绝不触发**（零行为变化）；触发时写明 fallback_used=True 与原因。
        fb = {"fallback_used": False, "reason": ""}
        if args.hithink_fallback and (df is None or len(df) == 0):
            reason = ("主源 adata.hot_rank_ths 抛异常：%s" % primary_err) if primary_err else \
                     "主源 adata.hot_rank_ths 返回 0 行"
            print("[回落] fallback_used=True 原因=%s → 改用同花顺官方 hithink-finance 热榜/飙升榜"
                  "（落到**另一张表** hot_rank_hithink_daily/skyrocket_hithink_daily，不混口径）"
                  % reason)
            r = _hithink_hot_fallback(as_of, args.dry_run)
            fb = {"fallback_used": True, "reason": reason, "rows": r.get("rows", 0),
                  "ok": bool(r.get("ok")), "errors": r.get("errors", []),
                  "target": "data/cache/hot_rank.db::hot_rank_hithink_daily,skyrocket_hithink_daily"}
            for e in fb["errors"]:
                print("[回落-失败] %s" % e)
            print("[回落] fallback_used=True 结果 ok=%s rows=%d" % (fb["ok"], fb["rows"]))
        elif df is None or len(df) == 0:
            print("[回落] 未启用（--no-hithink-fallback）→ 主源 0 行时如实记 0，不伪兜底")
        LAST_RUN["fallback_used"] = fb["fallback_used"]
        LAST_RUN["fallback"] = fb

        dfp = AS.pop_rank_east()
        plan.append(("pop_rank_east", dfp, None))
        if dfp is None:
            print("[跳过] pop_rank_east 取不到 —— 上游第二跳 push2.eastmoney.com/api/qt/ulist.np/get "
                  "被拒（列表端点独立长冷却；IPv4 已由 data/net_ipv4.py 全局强制，kline/datacenter 不受影响）；"
                  "**不写空表冒充当天无榜**")
        else:
            print("[取数] pop_rank_east: %d 行" % len(dfp))

        dfc = AS.hot_concept_ths(plate_type=1)
        plan.append(("hot_concept_ths", dfc, {"plate_type": 1}))
        print("[取数] hot_concept_ths(概念,plate_type=1): %s"
              % ((" %d 行" % len(dfc)) if dfc is not None else "取不到（None）"))

        dfl = AS.lifting_last_month()
        plan.append(("lifting", dfl, None))
        if dfl is not None:
            print("[取数] lifting: %d 行 解禁日 %s~%s（**含未来** → 前瞻数据）"
                  % (len(dfl), dfl["lift_date"].min(), dfl["lift_date"].max()))
        else:
            print("[取数] lifting: 取不到（None）")

        dmi = None
        if args.with_mine:
            dmi = AS.mine_clearance(args.with_mine)
            print("[取数] mine_clearance(%s): %s" % (args.with_mine,
                  (" %d 行" % len(dmi)) if dmi is not None else "取不到（None）"))

        if args.dry_run:
            print("[dry-run] 不落库（as_of=%s）" % as_of)
            return 0

        n_all = 0
        for table, d, extra in plan:
            if d is None or len(d) == 0:
                print("[入库] %s as_of=%s → 0 行（上游未取到，已跳过；**不清空已有行**）" % (table, as_of))
                continue
            n, old = _write(con, table, d, as_of, extra=extra)
            n_all += n
            print("[入库] %s%s as_of=%s → %d 行（替换同日旧行 %d 行 ⇒ 快照式，非并集）"
                  % (table, ("(plate_type=%s)" % extra["plate_type"]) if extra else "", as_of, n, old))

        if args.with_industry:
            for pt in (2,):
                di = AS.hot_concept_ths(plate_type=pt)
                if di is None or len(di) == 0:
                    print("[入库] hot_concept_ths(plate_type=%d) as_of=%s → 0 行（取不到）" % (pt, as_of))
                    continue
                n, old = _write(con, "hot_concept_ths", di, as_of, extra={"plate_type": pt})
                n_all += n
                print("[入库] hot_concept_ths(plate_type=%d) as_of=%s → %d 行（替换旧 %d 行）"
                      % (pt, as_of, n, old))

        if dmi is not None and len(dmi) > 0:
            n, old = _write(con, "mine_clearance", dmi, as_of)
            n_all += n
            print("[入库] mine_clearance as_of=%s → %d 行（替换旧 %d 行）" % (as_of, n, old))

        tot = {t: con.execute("SELECT COUNT(*) FROM %s" % t).fetchone()[0] for t in _TABLES}
        print("[结果] as_of=%s rows=%d total=%s db=%s"
              % (as_of, n_all, ",".join("%s:%d" % (t, tot[t]) for t in _TABLES), _db_path()))
        if fb["fallback_used"]:
            print("[结果] fallback_used=True 原因=%s 落到=%s（%d 行，ok=%s）"
                  % (fb["reason"], fb["target"], fb["rows"], fb["ok"]))
        return 0
    finally:
        con.close()


if __name__ == "__main__":
    sys.exit(main())
