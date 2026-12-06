# -*- coding: utf-8 -*-
r"""data/forward_data_readiness.py — 前向数据就绪体检（2026-12-04）

只回答：**还差多少天/多少截面，才能做第一轮 IC**。
  · `tick_dist`：单笔金额分布，前向；要求 ≥60 个交易日、每日 ≥50 只；
  · `etf_option_iv`：ETF 期权 IV，前向；要求 ≥60 个交易日、4 个标的；
  · 不生成因子，不预测；数据不够就明确写 `accumulating`。

输出：`output/forward_data_readiness.json` + 控制台。
"""
from __future__ import annotations

import json
import sqlite3
import sys
from datetime import date, datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from data.cache import CACHE_DIR as _CACHE_DIR          # noqa: E402

TICK = _CACHE_DIR / "tick_dist.db"
ETF = _CACHE_DIR / "etf_option_iv.db"
CAL = _CACHE_DIR / "sector.db"
OUT = BASE / "output" / "forward_data_readiness.json"
MIN_DAYS = 60
MIN_TICK_CODES = 100


def _q(db: Path, sql: str):
    con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def _future_trade_date(start: str, n: int) -> str | None:
    """从 start 之后数 n 个交易日（sector.db::trading_calendar 的 date 是 YYYYMMDD）。"""
    if not CAL.exists():
        return None
    s = str(start).replace("-", "")[:8]
    try:
        rows = _q(CAL, "SELECT date FROM trading_calendar WHERE is_trading_day=1 "
                       f"AND date>'{s}' ORDER BY date LIMIT {int(n)}")
    except Exception:
        return None
    if len(rows) < n:
        # 交易日历只到当前日 ⇒ 用工作日投影（近似；报告里标注 projected）
        try:
            d = date.fromisoformat(str(start)[:10])
        except Exception:
            return None
        cnt = 0
        while cnt < n:
            d = date.fromordinal(d.toordinal() + 1)
            if d.weekday() < 5:
                cnt += 1
        return d.isoformat() + "（工作日投影）"
    d = str(rows[-1][0])[:8]
    return f"{d[:4]}-{d[4:6]}-{d[6:8]}"


def build() -> dict:
    out = {"generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "thresholds": {"min_days": MIN_DAYS, "min_tick_codes": MIN_TICK_CODES},
           "tick_dist": {}, "etf_option_iv": {}}
    if TICK.exists():
        n, days, codes, first, last = _q(TICK, "SELECT COUNT(*), COUNT(DISTINCT date), "
                                              "COUNT(DISTINCT code), MIN(date), MAX(date) "
                                              "FROM tick_dist_daily")[0]
        per_day = _q(TICK, "SELECT date, COUNT(DISTINCT code) FROM tick_dist_daily "
                           "GROUP BY date ORDER BY date")
        min_codes = min((r[1] for r in per_day), default=0)
        ready = bool(days >= MIN_DAYS and min_codes >= MIN_TICK_CODES)
        out["tick_dist"] = {"rows": n, "days": days, "codes": codes, "min_codes_per_day": min_codes,
                            "first": first, "last": last, "ready": ready,
                            "status": "ready" if ready else "accumulating",
                            "eligible_date": _future_trade_date(str(first)[:10], MIN_DAYS) if not ready else str(last)[:10]}
    else:
        out["tick_dist"] = {"ready": False, "status": "missing"}
    if ETF.exists():
        n, days, u, first, last = _q(ETF, "SELECT COUNT(*), COUNT(DISTINCT date), "
                                          "COUNT(DISTINCT underlying), MIN(date), MAX(date) "
                                          "FROM etf_option_iv")[0]
        ready = bool(days >= MIN_DAYS and u >= 4)
        out["etf_option_iv"] = {"rows": n, "days": days, "underlyings": u,
                                "first": first, "last": last, "ready": ready,
                                "status": "ready" if ready else "accumulating",
                                "eligible_date": _future_trade_date(str(first)[:10], MIN_DAYS) if not ready else str(last)[:10]}
    else:
        out["etf_option_iv"] = {"ready": False, "status": "missing"}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


def main() -> int:
    r = build()
    for k in ("tick_dist", "etf_option_iv"):
        x = r[k]
        print(f"{k}: {x.get('status')} | days={x.get('days')} codes/underlyings="
              f"{x.get('codes', x.get('underlyings'))} min/day={x.get('min_codes_per_day')} "
              f"eligible={x.get('eligible_date')}")
    print(f"rows={r['tick_dist'].get('rows', 0) + r['etf_option_iv'].get('rows', 0)}")
    print(f"  {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
