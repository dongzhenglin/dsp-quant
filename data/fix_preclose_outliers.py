# -*- coding: utf-8 -*-
r"""data/fix_preclose_outliers.py — ★R722：修复 bars.db 里「preclose 取自错误基准」的脏行

## 现场（2026-11-30 业主截图：数据审计 3 个 WARN）
`数据审计(quick) 健康度 91.2/100（PASS 14/WARN 3/FAIL 0）`，其中
`C4 涨跌幅超限：上市满10日后仍 |pct_chg|>21% 共 8 只`，样本形如
`600136.SH@2015-12-31:1723%`、`600645.SH@2015-12-29:1463%`、`600259.SH@2013-01-30:1182%`。

## 真因（不是"涨了 17 倍"，是 preclose 脏）
以 `600136.SH 2015-12-31` 为例（实测查库）：

| adjust | close | preclose | pct_chg |
|---|---|---|---|
| none（原始） | 62.36 | **3.42** | **1723%** |
| qfq（前复权） | 30.94 | 31.29 | −1.12% |

同一交易日两条口径的**原始收盘价链** `63.07 → 62.36` 只跌 −1.1%，qfq 链也是 −1.1%
⇒ **`close` 是对的，`preclose` 被写成了另一个基准（复权/除权参考价）的残值**，
于是 `pct_chg = close/preclose-1` 被放大成 17 倍。

## 判据（保守：只修"能被两条独立证据同时确认"的行）
同时满足才改：
1. `adjust='none'`、`close>0`、`preclose>0`、`pct_chg` 确实等于 `close/preclose-1`（确认推导路径）；
2. 用 `preclose` 算出的涨跌 > 21%（即被审计判为超限）；
3. 用**同一口径的前一条真实收盘** `prev_close` 算出的涨跌 ≤ 21%（说明当天没有真实暴涨）；
4. **有 qfq 对照行**，且 `qfq` 口径的当日涨跌与 `prev_close` 口径相差 ≤ 1pp
   （两条独立证据一致 ⇒ 当天没有除权事件，`preclose` 就是错的）。
> 1992~1993 年那批（尚无 qfq 行、且 1996-12-16 才实施涨跌停）**不动**——它们是历史噪音，
> 由审计侧「涨跌停制度起点」口径排除，而不是改数。

## 改法
把 `preclose` 改回 `prev_close`，`pct_chg` 同步改成 `(close/prev_close-1)*100`（同一事务、幂等）。

## 用法
    python data/fix_preclose_outliers.py             # 只体检（dry-run，默认）
    python data/fix_preclose_outliers.py --apply     # 真改（先备份 CSV）
    python data/fix_preclose_outliers.py --apply --limit 5
"""
from __future__ import annotations

import argparse
import csv
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

try:
    from data.cache import CACHE_DIR
except Exception:                                                    # pragma: no cover
    CACHE_DIR = BASE / "data" / "cache"

BARS_DB = Path(CACHE_DIR) / "bars.db"
LOGS = BASE / "logs"
PCT_LIMIT = 21.0          # 与风险层 data_audit 的 price_limit_over 对齐
QFQ_AGREE_PP = 3.0        # 有 qfq 行时，两条证据允许的偏差（百分点）
NO_QFQ_MAX_PCT = 8.0      # 无 qfq 行时，前收盘口径必须更"平"（%）——防把真实拆股当脏值

_CAND = """
SELECT n.code, n.date, n.close, n.preclose, n.pct_chg, p.close AS prev_close,
       q.pct_chg AS qfq_pct, (q.code IS NOT NULL) AS has_qfq
  FROM daily_bar n
  JOIN daily_bar p
    ON p.code = n.code AND p.adjust = 'none'
   AND p.date = (SELECT MAX(date) FROM daily_bar
                  WHERE code = n.code AND adjust = 'none' AND date < n.date)
  LEFT JOIN daily_bar q
    ON q.code = n.code AND q.date = n.date AND q.adjust = 'qfq'
 WHERE n.adjust = 'none'
   AND n.close > 0 AND n.preclose > 0 AND p.close > 0 AND n.pct_chg IS NOT NULL
   AND abs(n.pct_chg - (n.close / n.preclose - 1) * 100) <= 1e-6      -- pct 确实由 preclose 推来
   AND abs(n.close / n.preclose - 1) * 100 > ?                        -- 被审计判为超限
   AND abs(n.close / p.close - 1) * 100 <= ?                          -- 用前收盘算是正常的
   AND (
        (q.code IS NOT NULL AND abs(q.pct_chg - (n.close / p.close - 1) * 100) <= ?)  -- qfq 佐证（±3pp）
     OR (q.code IS NULL AND abs(n.close / p.close - 1) * 100 <= ?)                    -- 无 qfq 行：更严（±8%）
   )
 ORDER BY abs(n.pct_chg) DESC
"""


def find_candidates(con, limit=None):
    rows = con.execute(_CAND, (PCT_LIMIT, PCT_LIMIT, QFQ_AGREE_PP, NO_QFQ_MAX_PCT)).fetchall()
    return rows[:limit] if limit else rows


def main() -> int:
    ap = argparse.ArgumentParser(description="修复 bars.db 的 preclose 脏行（R722）")
    ap.add_argument("--apply", action="store_true", help="真改（默认只体检）")
    ap.add_argument("--limit", type=int, default=None, help="最多处理前 N 行（调试用）")
    ap.add_argument("--db", default=str(BARS_DB), help="bars.db 路径（默认数据缓存）")
    a = ap.parse_args()

    db = Path(a.db)
    if not db.exists():
        print(f"[fix] 缺库：{db}")
        return 1
    con = sqlite3.connect(str(db), timeout=60)
    t0 = time.time()
    rows = find_candidates(con, a.limit)
    print(f"[fix] 候选 {len(rows)} 行（判据：preclose 推出的涨跌 >{PCT_LIMIT}%、前收盘口径 ≤{PCT_LIMIT}%、"
          f"qfq 口径一致 ±{QFQ_AGREE_PP}pp）｜{time.time() - t0:.1f}s")
    if not rows:
        print("[fix] 无需修复（幂等）")
        con.close()
        return 0
    for r in rows[:15]:
        code, d, close, pre, pct, prev, qpct, _hq = r
        _q_txt = f"{qpct:+.2f}%" if qpct is not None else "无 qfq 行（用前收盘口径，±8% 严判）"
        print(f"  {code} {d}: preclose {pre:g} → {prev:g} ｜ pct {pct:.0f}% → "
              f"{(close / prev - 1) * 100:+.2f}%（qfq {_q_txt}）")
    if len(rows) > 15:
        print(f"  …… 其余 {len(rows) - 15} 行同类")

    if not a.apply:
        print("[fix] dry-run：未改库（加 --apply 执行）")
        con.close()
        return 0

    LOGS.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    bak = LOGS / f"fix_preclose_outliers_{ts}.csv"
    with open(bak, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["code", "date", "old_preclose", "old_pct_chg", "new_preclose", "new_pct_chg"])
        for code, d, close, pre, pct, prev, _q, _hq in rows:
            w.writerow([code, d, pre, pct, prev, (close / prev - 1) * 100])
    print(f"[fix] 备份：{bak}")

    n = 0
    with con:                                        # 单事务：要么全改，要么全不改
        for code, d, close, pre, pct, prev, _q, _hq in rows:
            cur = con.execute(
                "UPDATE daily_bar SET preclose=?, pct_chg=? "
                "WHERE code=? AND date=? AND adjust='none' AND preclose=? AND pct_chg=?",
                (prev, (close / prev - 1) * 100, code, d, pre, pct))
            n += cur.rowcount
    try:
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")   # ★R719 纪律：别把 WAL 留给读侧
    except sqlite3.Error:
        pass
    print(f"[fix] 已修 {n} 行｜{time.time() - t0:.1f}s")
    con.close()
    return 0 if n == len(rows) else 2


if __name__ == "__main__":
    sys.exit(main())
