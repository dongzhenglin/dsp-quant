# -*- coding: utf-8 -*-
r"""strategy/ownership_confirm.py — 股东户数确认（PIT，2026-12-04）

数据：`gdhs_full.db::gdhs`（2013-03-31 起；`ann_date` 公告日 PIT）。
因子证据：
  · 快筛（2026-12-04，900 池）：`gdhs_chg_pct_q` 20d ICIR 0.359 / 60d 0.538、
    `gdhs_concentration_2q` 0.244 / 0.407、覆盖 95.6%~96.0%；
  · **九步复核（同日晚，`validation/gdhs_nine_step.py`）：两条都 ❌**——
    `gdhs_chg_pct_q` 组合层净超额 −0.002pp/期、年化 1.9%、夏普 0.195、最差年 2023 −8.68pp；
    `gdhs_concentration_2q` 2025 ICIR 翻转、最差年 −13.18pp。

定位：**只观察/披露，不硬过滤、不改分数、不进 C0 排序**；九步未过 ⇒ **不是选股依据**。
边界：季频、公告日 PIT；最新一期可能滞后 1~4 个月；没有数据 = None，不填 0。
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from data.cache import CACHE_DIR as _CACHE_DIR          # noqa: E402
from data.ro_connect import connect_ro                 # noqa: E402

DB = _CACHE_DIR / "gdhs_full.db"


def _code6(code) -> str:
    c = str(code or "").strip().upper()
    for pre in ("SH.", "SZ.", "BJ."):
        if c.startswith(pre):
            c = c[3:]
    return c.split(".")[0].zfill(6) if c else ""


def load_holder(codes, date: str, db_path=None) -> dict:
    """返回 {code6: {holder_chg_pct, holder_chg_q, holder_concentration_2q, ann_date}}。"""
    cs = sorted({_code6(c) for c in (codes or []) if c})
    if not cs or not date:
        return {}
    p = Path(db_path or DB)
    if not p.exists():
        return {}
    ph = ",".join("?" * len(cs))
    con = connect_ro(p, timeout=30)
    try:
        rows = con.execute(
            f"SELECT code, period, ann_date, holder_num, holder_chg_pct FROM gdhs "
            f"WHERE code IN ({ph}) AND ann_date IS NOT NULL AND ann_date<=? "
            f"ORDER BY code, period, ann_date", (*cs, str(date)[:10])).fetchall()
    finally:
        con.close()
    by = {}
    for code, period, ann, hn, chg in rows:
        by.setdefault(_code6(code), []).append((str(period), str(ann)[:10], hn, chg))
    out = {}
    for c6, recs in by.items():
        recs.sort(key=lambda x: (x[0], x[1]))
        latest = recs[-1]
        hn2 = recs[-3][2] if len(recs) >= 3 else None
        try:
            chg2 = 1.0 - float(latest[2]) / float(hn2) if hn2 else None
        except Exception:
            chg2 = None
        try:
            chg_q = -float(latest[3]) if latest[3] is not None else None
        except Exception:
            chg_q = None
        out[c6] = {"holder_chg_pct": latest[3], "holder_chg_q": chg_q,
                   "holder_concentration_2q": chg2, "ann_date": latest[1]}
    return out


def annotate(items, date: str, db_path=None) -> list:
    """给候选加 holder_chg_q / holder_concentration_2q / holder_confirm（原地+返回）。"""
    items = [x for x in (items or []) if isinstance(x, dict) and x.get("code")]
    if not items:
        return items
    h = load_holder([x.get("code") for x in items], date, db_path)
    for it in items:
        c6 = _code6(it.get("code"))
        r = h.get(c6) or {}
        it["holder_chg_q"] = r.get("holder_chg_q")
        it["holder_concentration_2q"] = r.get("holder_concentration_2q")
        it["holder_asof"] = r.get("ann_date")
        it["holder_confirm"] = bool(
            (r.get("holder_chg_q") or 0) > 0 and (r.get("holder_concentration_2q") or 0) > 0)
    return items


def main() -> int:
    import argparse, json
    from datetime import datetime
    ap = argparse.ArgumentParser()
    ap.add_argument("--codes", default="")
    ap.add_argument("--date", default=None)
    args = ap.parse_args()
    date = args.date or datetime.now().strftime("%Y-%m-%d")
    codes = [c.strip() for c in args.codes.split(",") if c.strip()]
    if not codes:
        print("请传 --codes；示例：--codes 600519,000001")
        return 0
    print(json.dumps(load_holder(codes, date), ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
