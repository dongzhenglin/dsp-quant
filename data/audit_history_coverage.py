# -*- coding: utf-8 -*-
"""data/audit_history_coverage.py — 各类型数据的历史覆盖审计（只读，★2026-10-02 补全作业产出）。

用途：
    · 交付"补全前后覆盖对照"的**同一把尺子**（同一脚本跑两次即可对比，不靠手抄）；
    · 日常巡检：某类数据是否落后/主体是否偏少（比"行数涨了"更有意义的判据是**主体数**与**起始日期**）。

被审对象（DSHQuant 本地库；路径与表名见下表，全部只读打开 —— ★不要用 immutable=1：
对正在被写入的库会 torn read 报 `database disk image is malformed`）：

    python data/audit_history_coverage.py            # 全表
    python data/audit_history_coverage.py --json out.json

已知边界（审计结论里会显式标注，避免"看起来补全了就连续完整"）：
    · 两融：上游在日历日 06-30/12-31（工作日）逐票系统性缺行；
    · 两融 2016-2017：加密前主体偏薄（51 只/日 vs 上游 914 只）；
    · 分钟级：上游无 2000 年代历史（滚动缓存）；
    · 逐笔：上游只给最近一个交易日。
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
CACHE = BASE / "data" / "cache"

# (标签, 库文件, 表, 日期列, 主体列, 备注)
TARGETS = [
    ("日线 daily_bar", "bars.db", "daily_bar", "date", "code", "含指数（SH.000001 1990 起）"),
    ("估值 valuation_daily", "valuation.db", "valuation_daily", "date", "code", "baostock PIT"),
    ("分钟 minute_1m", "minute.db", "minute_1m", "trade_time", "code", "滚动缓存"),
    ("分钟 minute_5m", "minute.db", "minute_5m", "trade_time", "code", "滚动缓存"),
    ("逐笔 tick", "tick.db", "tick", "trade_time", "code", "上游仅最近交易日"),
    ("财务 income", "finance_ext.db", "income", "ann_date", "code", "PIT（ann_date）"),
    ("财务 cashflow", "finance_ext.db", "cashflow", "ann_date", "code", "PIT（ann_date）"),
    ("估值(微观) valuation_daily", "valuation.db", "valuation_daily", "date", "code", ""),
    ("龙虎榜 lhb_detail", "lhb_full.db", "lhb_detail", "date", "code", "交易所披露 2005 起"),
    ("资金流 moneyflow_daily", "moneyflow.db", "moneyflow_daily", "date", "code", "新浪源"),
    ("板块资金流 mf_stock_daily", "moneyflow_board.db", "mf_stock_daily", "date", "code", ""),
    ("两融(市场) margin_market", "rzrq_full.db", "margin_market", "date", None, "2010-03-31 起"),
    ("两融(个股) margin_stock", "rzrq_stock.db", "margin_stock", "date", "code", "本次补 2010-2015"),
    ("股东户数 gdhs", "gdhs_full.db", "gdhs", "period", "code", "akshare，2013 起"),
    ("十大流通股东 free_holders", "holders.db", "free_holders", "end_date", "code", "上游可回 2003"),
    ("分红 dividend", "stock_dividend.db", "dividend", "date", "code", ""),
    ("指数 index_daily", "index_daily.db", "index_daily", "date", "code", "另有 bars.db 指数"),
    ("日历 trading_calendar", "sector.db", "trading_calendar", "date", None, "本次补 1990-2015"),
    ("股东数(年) holder_num", "finance_ext.db", "holder_num", "ann_date", "code", ""),
    ("限价池 pool_rows", "limit_pool.db", "pool_rows", "date", "code", "上游仅 ~3 周"),
    ("机构调研 org_survey", "survey.db", "org_survey", "date", None, "上游近期"),
]


def ro(p: Path):
    return sqlite3.connect("file:%s?mode=ro" % p.as_posix(), uri=True, timeout=60)


def one(db: str, tb: str, dcol: str, ccol: str) -> dict:
    p = CACHE / db
    if not p.exists():
        return {"exists": False}
    try:
        con = ro(p)
    except Exception as e:                                            # noqa: BLE001
        return {"exists": True, "error": str(e)[:80]}
    try:
        n = con.execute("SELECT COUNT(*) FROM %s" % tb).fetchone()[0]
        mn, mx = con.execute("SELECT MIN(%s), MAX(%s) FROM %s" % (dcol, dcol, tb)).fetchone()
        subj = con.execute("SELECT COUNT(DISTINCT %s) FROM %s" % (ccol, tb)).fetchone()[0] if ccol else None
        out = {"exists": True, "rows": n, "min": str(mn), "max": str(mx), "subjects": subj,
               "mb": round(p.stat().st_size / 1024 / 1024, 1)}
        # 近 3 年逐年主体数（看"主体是否长期偏少"比行数更有意义）
        try:
            yr = con.execute(
                "SELECT substr(%s,1,4) y, COUNT(DISTINCT %s), COUNT(*) FROM %s "
                "WHERE substr(%s,1,4) >= '2023' GROUP BY y ORDER BY y" % (dcol, ccol, tb, dcol)
            ).fetchall() if ccol else []
            out["by_year"] = {str(a): [b, c] for a, b, c in yr}
        except Exception:                                             # noqa: BLE001
            pass
        return out
    finally:
        con.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="历史覆盖审计（只读）")
    ap.add_argument("--json", default="")
    args = ap.parse_args()
    rep = []
    print("%-30s %-12s %-11s %-22s %s" % ("类型", "行数", "主体", "日期跨度", "库"))
    for label, db, tb, dcol, ccol, note in TARGETS:
        r = one(db, tb, dcol, ccol)
        if not r.get("exists"):
            print("%-30s %-12s %-11s %-22s %s（缺库）" % (label, "-", "-", "-", db))
            rep.append({"label": label, "db": db, "table": tb, "exists": False, "note": note})
            continue
        if r.get("error"):
            print("%-30s %s" % (label, r["error"]))
            rep.append({"label": label, "db": db, "table": tb, "error": r["error"], "note": note})
            continue
        print("%-30s %-12s %-11s %s → %s  %s" % (label, r["rows"], r["subjects"] if r["subjects"] is not None else "-",
                                                 str(r["min"])[:10], str(r["max"])[:10], db))
        rep.append({"label": label, "db": db, "table": tb, **r, "note": note})
    if args.json:
        Path(args.json).write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
        print("\n报告已写入 %s" % args.json)
    print("\n已知边界（不是所有缺口都能补）：")
    print("  · 两融上游在日历日 06-30/12-31（工作日）逐票系统性缺行；2016-2017 主体加密前仅 51 只/日")
    print("  · 分钟级上游无 2000 年代历史（滚动缓存）；逐笔上游仅最近一个交易日")
    print("  · 限价池/机构调研为上游近期限流数据集，无法历史回补")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
