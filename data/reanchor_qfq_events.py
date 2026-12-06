# -*- coding: utf-8 -*-
r"""data/reanchor_qfq_events.py — A 方案：按**除权事件**把存量 qfq 序列重锚到一致基准

═══ 问题（2026-11-21 实测）═══
`bars.db::daily_bar(adjust='qfq')` = 厂商快照（锚定取数日）+ 日增量原始价，混存 ⇒ 除权日台阶：
2026 年 4,454 个可核对除权事件里 144 个（3.2%）的 close 比值与交易所 `pct_chg` 差 >0.5pp，
最大 −33.02pp（送转股）。B 方案（`data/price_basis.py`）在读取层修复；本脚本把因子**落到库里**。

═══ 算法（顺序很重要）═══
对每只 code，按**除权日升序**处理事件：
    k = preclose(除权日) / close(除权日前一交易日，**当前存量值**)
    UPDATE ... SET open*=k, high*=k, low*=k, close*=k, preclose*=k
      WHERE code=? AND adjust='qfq' AND date < 除权日
**为什么升序 & 只按当前值算 k**：事件 e 的缩放只作用于 `date < e` 的行；后一个事件的前一交易日
在 e 之后，不被 e 的缩放影响 ⇒ 每个 k 只需用"当时的存量值"算一次，链式相乘即得每行的累计因子
（= 标准前复权重建）。**幂等**：修完再跑，k≈1 ⇒ 0 行被改（守卫 G4 钉住）。
**可回退**：每次落库写 `qfq_reanchor.db::reanchor_log(code, ex_date, k, ...)`，
`--rollback` 按 1/k 反向乘回（浮点误差 ~1e-15 相对；不复制 8GB 库）。

═══ 口径纪律 ═══
· 只动 `adjust='qfq'` 的 **OHLC + preclose**；不动 volume/amount/turn/pct_chg（量/额/比率与基准无关）。
· 不动 `adjust='hfq'` / `'none'`。
· 不动 `bar_meta`（行数不变）。
· 只处理 `--since` 之后的事件（默认 2018-01-01：日线 qfq 2019 起才完整，早于窗口的事件不影响 2019+ 收益）。

═══ 用法 ═══
    python data/reanchor_qfq_events.py --status
    python data/reanchor_qfq_events.py --dry-run              # 只算不改（默认）
    python data/reanchor_qfq_events.py --apply                # 落库（写事务按 200 只/批提交）
    python data/reanchor_qfq_events.py --apply --since-days 90   # ★R658 日链用：滚动 90 天窗口
    python data/reanchor_qfq_events.py --apply --codes 000001.SZ,600519.SH
    python data/reanchor_qfq_events.py --rollback --round 20261121T1830
退出码：0 正常 / 2 有缺口但已处理 / 3 参数错 / 4 写库失败
"""
from __future__ import annotations

import argparse
import bisect
import collections
import sqlite3
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.cache import CACHE_DIR, DEFAULT_DB        # noqa: E402
from data.price_basis import event_factor           # noqa: E402

DIV_DB = CACHE_DIR / "stock_dividend.db"
INCR_DB = CACHE_DIR / "bars_incr.db"
LEDGER = CACHE_DIR / "qfq_reanchor.db"
BARS = DEFAULT_DB

SINCE_DEFAULT = "2018-01-01"
K_MIN, K_MAX = 0.05, 20.0        # 超出视为数据异常（不猜），跳过并计数
BATCH = 200                      # 每 N 只提交一次（限制 WAL 增长）
UPSERT_COLS = ("open", "high", "low", "close", "preclose")


# ────────────────────────────── 台账 ──────────────────────────────
def _ledger(con=None):
    con = con or sqlite3.connect(str(LEDGER), timeout=30)
    con.execute("""CREATE TABLE IF NOT EXISTS reanchor_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        round TEXT NOT NULL, code TEXT NOT NULL, ex_date TEXT NOT NULL,
        k REAL NOT NULL, prev_date TEXT, prev_close REAL,
        applied_at TEXT NOT NULL)""")
    con.execute("""CREATE INDEX IF NOT EXISTS idx_reanchor_code_date
                   ON reanchor_log(code, ex_date)""")
    con.commit()
    return con


def _round_id():
    return datetime.now().strftime("%Y%m%dT%H%M%S")


# ────────────────────────────── 计划 ──────────────────────────────
def load_events(since: str, codes=None):
    """[(raw_code, ex_date, preclose_hint)]，按日期升序"""
    con = sqlite3.connect(str(DIV_DB), timeout=30)
    con.row_factory = sqlite3.Row
    sql = ("SELECT code, date, fenhong, songzhuangu, peigu FROM dividend "
           "WHERE category=1 AND date>=?")
    args = [since]
    if codes:
        # dividend.code 多为无后缀（如 000001），调用方可能传 000001.SZ ⇒ 两种写法都查
        bare = [c.split(".")[0] for c in codes]
        keys = sorted(set(bare) | {c for c in codes if "." in c})
        sql += " AND code IN (%s)" % ",".join("?" * len(keys))
        args += keys
    sql += " ORDER BY date, code"
    rows = [dict(r) for r in con.execute(sql, args)]
    con.close()
    return rows


def resolve_codes(bar_con, raw_codes):
    """dividend.code（可能无后缀）→ bars.db 里真实存在的 code（带后缀）"""
    out = {}
    for rc in sorted(set(raw_codes)):
        if "." in rc:
            out[rc] = rc
            continue
        cands = [rc + ".SZ", rc + ".SH", rc + ".BJ"]
        hit = bar_con.execute(
            "SELECT code FROM daily_bar WHERE code IN (%s) AND adjust='qfq' LIMIT 1"
            % ",".join("?" * len(cands)), cands).fetchone()
        out[rc] = hit[0] if hit else None
    return out


def plan_for_code(dates, close, preclose, events):
    """单只 code 的事件计划 → (items, skipped)

    items: [{ex_date, k, prev_date, prev_close}]（**升序**，只含 k≠1 的）
    skipped: [(ex_date, 原因)]
    """
    items, skipped = [], []
    for ev in events:
        ex = ev["date"]
        i = bisect.bisect_left(dates, ex)
        if i <= 0:
            skipped.append((ex, "无前一交易日行"))
            continue
        if i >= len(dates) or dates[i] != ex:
            skipped.append((ex, "除权日无 qfq 行"))
            continue
        pc = preclose[i]
        if pc is None or pc <= 0:
            skipped.append((ex, "除权日 preclose 缺失"))
            continue
        prev_close = close[i - 1]
        k = event_factor(prev_close, pc)
        if k == 1.0:
            continue
        if not (K_MIN <= k <= K_MAX):
            skipped.append((ex, "因子越界 k=%.6g" % k))
            continue
        items.append({"ex_date": ex, "k": k, "prev_date": dates[i - 1],
                      "prev_close": prev_close})
    return items, skipped


def case_sql(items, invert=False):
    """生成 `CASE WHEN date < ex THEN Π k ... END` 表达式（invert=True 时 k→1/k）"""
    ks = [(it["ex_date"], (1.0 / it["k"]) if invert else it["k"]) for it in items]
    parts, tail = [], 1.0
    for ex, k in reversed(ks):
        tail *= k
        parts.append((ex, tail))
    parts.reverse()
    expr = "CASE " + " ".join("WHEN date < '%s' THEN %.17g" % p for p in parts) + \
           " ELSE 1.0 END"
    return expr


def apply_items(con, led, code, items, round_id, invert=False):
    """对单只 code 执行一次 UPDATE（全部事件一条 CASE），并写台账（**台账走 led 连接**）"""
    expr = case_sql(items, invert=invert)
    sets = ", ".join("%s=%s*%s" % (c, c, expr) for c in UPSERT_COLS)
    con.execute("UPDATE daily_bar SET %s WHERE code=? AND adjust='qfq'" % sets, (code,))
    if not invert:
        # ★R393：同一批事件同时写进因子表（C 方案契约），使"重锚"与"因子表"永不脱节。
        #   失败只告警（台账仍是权威，可 --seed-from-ledger 补写），不影响本次行情修复。
        try:
            from data.adjustment_factors import save_factors
            save_factors([(code, it["ex_date"], it["k"]) for it in items],
                         version=round_id, source="reanchor")
        except Exception as e:
            print("   [warn] 因子表写入失败（台账仍可补）：%s" % str(e)[:70])
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        led.executemany(
            "INSERT INTO reanchor_log(round, code, ex_date, k, prev_date, prev_close, applied_at) "
            "VALUES (?,?,?,?,?,?,?)",
            [(round_id, code, it["ex_date"], it["k"], it["prev_date"],
              it["prev_close"], now) for it in items])


# ────────────────────────────── 主流程 ──────────────────────────────
def run(since, apply, codes_filter, rollback_round, limit, rollback_codes=None):
    t0 = time.time()
    bar = sqlite3.connect(str(BARS), timeout=180)
    bar.execute("PRAGMA busy_timeout=180000")
    led = _ledger()

    if rollback_round:
        sql_rb = ("SELECT code, ex_date, k, prev_date, prev_close FROM reanchor_log "
                  "WHERE round=?")
        args_rb = [rollback_round]
        if rollback_codes:
            sql_rb += " AND code IN (%s)" % ",".join("?" * len(rollback_codes))
            args_rb += list(rollback_codes)
        sql_rb += " ORDER BY code, ex_date"
        rows = led.execute(sql_rb, args_rb).fetchall()
        if not rows:
            print("!! 台账里没有 round=%s 的记录" % rollback_round)
            return 3
        by_code = {}
        for code, ex, k, pd_, pc in rows:
            by_code.setdefault(code, []).append({"ex_date": ex, "k": k, "prev_date": pd_,
                                                 "prev_close": pc})
        print("== 回退 round=%s：%d 只 / %d 个事件 ==" % (rollback_round, len(by_code), len(rows)))
        n = 0
        for code, items in by_code.items():
            apply_items(bar, led, code, items, rollback_round, invert=True)
            n += 1
        bar.commit()
        if rollback_codes:
            led.execute("DELETE FROM reanchor_log WHERE round=? AND code IN (%s)"
                        % ",".join("?" * len(rollback_codes)),
                        [rollback_round] + list(rollback_codes))
        else:
            led.execute("DELETE FROM reanchor_log WHERE round=?", (rollback_round,))
        led.commit()
        print("✓ 已回退 %d 只（按 1/k 乘回，台账已删）" % n)
        return 0

    events = load_events(since, codes_filter)
    if not events:
        print("无除权事件（since=%s）" % since)
        return 0
    cmap = resolve_codes(bar, [e["code"] for e in events])
    by_code = {}
    for e in events:
        code = cmap.get(e["code"])
        if code:
            by_code.setdefault(code, []).append(e)

    todo, n_skip, n_ev = [], 0, 0
    skip_reasons = collections.Counter()
    print("== 扫描 %d 只（since=%s，事件 %d 个）==" % (len(by_code), since, len(events)))
    for code, evs in by_code.items():
        evs.sort(key=lambda x: x["date"])
        rows = bar.execute(
            "SELECT date, close, preclose FROM daily_bar WHERE code=? AND adjust='qfq' "
            "ORDER BY date", (code,)).fetchall()
        if not rows:
            continue
        dates = [r[0] for r in rows]
        close = [r[1] for r in rows]
        preclose = [r[2] for r in rows]
        items, skipped = plan_for_code(dates, close, preclose, evs)
        n_skip += len(skipped)
        for _d, _why in skipped:
            skip_reasons[_why.split(" k=")[0]] += 1
        n_ev += len(items)
        if items:
            todo.append((code, items, len(rows)))
    todo.sort(key=lambda x: x[0])
    if limit:
        todo = todo[:limit]

    n_rows = sum(x[2] for x in todo)
    print("  待重锚：%d 只 / %d 个事件 / 涉及行上界 %d / 跳过 %d"
          % (len(todo), n_ev, n_rows, n_skip))
    if skip_reasons:
        print("  跳过原因：%s" % dict(skip_reasons.most_common(5)))
    if not todo:
        print("✓ 已一致（k 全为 1）→ 无需改动")
        return 0

    # 前 5 只明细，便于人工核对
    for code, items, nr in todo[:5]:
        print("  · %-11s %d 事件 首=%s k=%.6f 末=%s k=%.6f 行=%d"
              % (code, len(items), items[0]["ex_date"], items[0]["k"],
                 items[-1]["ex_date"], items[-1]["k"], nr))

    if not apply:
        print("\n[dry-run] 未写库。确认后加 --apply 落库（写事务 %d 只/批，台账 %s）" % (BATCH, LEDGER.name))
        return 0

    round_id = _round_id()
    print("\n== 落库 round=%s（%d 只，%d 只/批提交）==" % (round_id, len(todo), BATCH))
    done = 0
    try:
        for code, items, _nr in todo:
            apply_items(bar, led, code, items, round_id)
            done += 1
            if done % BATCH == 0:
                bar.commit()
                led.commit()
                print("  … %d/%d（%.0fs）" % (done, len(todo), time.time() - t0), flush=True)
        bar.commit()
        led.commit()
    except Exception as e:
        bar.rollback()
        led.rollback()
        print("!! 写库失败（已回滚本批未提交部分）：%s: %s" % (type(e).__name__, e))
        print("   已完成并提交 %d 只；回退命令：--rollback --round %s" % (done, round_id))
        return 4
    try:
        bar.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except Exception:
        pass
    print("✓ 完成：%d 只 / %d 事件 / %.1fs / round=%s"
          % (len(todo), n_ev, time.time() - t0, round_id))
    print("  回退：python data/reanchor_qfq_events.py --rollback --round %s" % round_id)
    return 0


def status():
    led = _ledger()
    n, = led.execute("SELECT COUNT(*) FROM reanchor_log").fetchone()
    print("台账 %s：%d 条事件记录" % (LEDGER.name, n))
    for r in led.execute("""SELECT round, COUNT(*) n, COUNT(DISTINCT code) c,
                                   MIN(applied_at), MAX(applied_at)
                            FROM reanchor_log GROUP BY round ORDER BY round DESC LIMIT 5"""):
        print("  round=%s events=%d codes=%d %s ~ %s" % r)
    if n == 0:
        print("  （空：尚未落库）")


def main():
    ap = argparse.ArgumentParser(description="按除权事件重锚存量 qfq（A 方案）")
    ap.add_argument("--since", default=SINCE_DEFAULT)
    # ★R658：日链调用用「今天 − N 天」，不必在调度配置里写死绝对日期（写死就再也覆盖不到新事件）
    ap.add_argument("--since-days", type=int, default=None,
                    help="以今天回溯 N 天作为 since（优先于 --since；日链用 --since-days 90）")
    ap.add_argument("--apply", action="store_true", help="真正写库（默认只 dry-run）")
    ap.add_argument("--dry-run", action="store_true", help="显式 dry-run（默认行为）")
    ap.add_argument("--codes", default=None, help="逗号分隔，只处理这些（带后缀或纯代码）")
    ap.add_argument("--limit", type=int, default=None, help="只处理前 N 只（试跑）")
    ap.add_argument("--rollback", action="store_true")
    ap.add_argument("--round", default=None, help="配合 --rollback：要回退的 round id")
    ap.add_argument("--status", action="store_true")
    a = ap.parse_args()
    since = a.since
    if a.since_days is not None:
        since = (datetime.now() - timedelta(days=int(a.since_days))).strftime("%Y-%m-%d")
    if a.status:
        status()
        return 0
    if a.rollback:
        if not a.round:
            print("!! --rollback 需要 --round <id>（--status 可查）")
            return 3
        rb_codes = [c.strip().upper() for c in a.codes.split(",")] if a.codes else None
        return run(since, False, None, a.round, None, rb_codes)
    codes = [c.strip().upper() for c in a.codes.split(",")] if a.codes else None
    return run(since, bool(a.apply), codes, None, a.limit)


if __name__ == "__main__":
    raise SystemExit(main())
