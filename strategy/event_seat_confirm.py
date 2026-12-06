# -*- coding: utf-8 -*-
r"""strategy/event_seat_confirm.py — 事件 + 席位接力确认（2026-12-04）

用途：正向事件（预增 / 中标 / 回购 / 增持）触发后，看**龙虎榜席位是否接力**：
  · 游资净买 >0 或 机构净买 >0 ⇒ `event_seat_confirm=True`
  · 只是**确认/披露**，不是独立买入信号；不硬过滤、不改分数。

边界：
  · 事件来自 `announcement_index` 标题（PIT=`substr(available_at,1,10)`）；
  · 席位来自 `seat_flow.db`（公开代理，数据边界第 95 条）；
  · 没有龙虎榜记录 ≠ 0，`seat_flow=None` 时 confirm=False 并注明 `no_lhb`。

用法：
  from strategy.event_seat_confirm import annotate_events
  items = annotate_events(items, "2026-12-04")
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.cache import CACHE_DIR as _CACHE_DIR          # noqa: E402
from data.ro_connect import connect_ro                 # noqa: E402

ANN_DB = _CACHE_DIR / "announcement.db"
POS = {
    "preincrease": {"kw": ["预增", "业绩预增"], "ex": ["预减", "预亏"]},
    "win_bid": {"kw": ["中标"], "ex": []},
    "buyback": {"kw": ["回购"], "ex": ["不回购"]},
    "increase": {"kw": ["增持"], "ex": ["不增持", "未增持"]},
}


def _code6(code) -> str:
    c = str(code or "").strip().upper()
    for pre in ("SH.", "SZ.", "BJ."):
        if c.startswith(pre):
            c = c[3:]
    return c.split(".")[0].zfill(6) if c else ""


def classify_title(title: str) -> list:
    t = str(title or "")
    out = []
    for name, cfg in POS.items():
        if any(k in t for k in cfg["kw"]) and not any(e in t for e in cfg["ex"]):
            out.append(name)
    return out


def load_positive_events(codes, date: str, window: int = 5, db_path=None) -> dict:
    cs = sorted({_code6(c) for c in (codes or []) if c})
    if not cs or not date:
        return {}
    p = Path(db_path or ANN_DB)
    if not p.exists():
        return {}
    try:
        end = datetime.strptime(str(date)[:10], "%Y-%m-%d")
    except Exception:
        end = datetime.now()
    since = (end - timedelta(days=int(window))).strftime("%Y-%m-%d")
    until = end.strftime("%Y-%m-%d")
    try:
        con = connect_ro(p, timeout=30)
        try:
            ph = ",".join("?" * len(cs))
            rows = con.execute(
                f"SELECT code, substr(available_at,1,10) d, title FROM announcement_index "
                f"WHERE code IN ({ph}) AND substr(available_at,1,10)>=? "
                f"AND substr(available_at,1,10)<=?", (*cs, since, until)).fetchall()
        finally:
            con.close()
    except Exception:
        return {}
    out = {}
    for code, d, title in rows:
        types = classify_title(title)
        if types:
            c6 = _code6(code)
            out.setdefault(c6, [])
            if len(out[c6]) < 6:
                out[c6].append({"type": types[0], "date": str(d)[:10],
                                "title": str(title or "")[:120]})
    return out


def annotate_events(items, date: str, window: int = 5, db_path=None) -> list:
    """给候选加 event_types / event_seat_follow / event_seat_confirm（原地+返回）。"""
    items = [x for x in (items or []) if isinstance(x, dict) and x.get("code")]
    if not items:
        return items
    ev = load_positive_events([x.get("code") for x in items], date, window, db_path)
    for it in items:
        c6 = _code6(it.get("code"))
        hits = ev.get(c6) or []
        it["event_types"] = [h.get("type") for h in hits]
        f = it.get("seat_flow") or {}
        follow = None
        if hits and f:
            if float(f.get("hot_net") or 0) > 0:
                follow = "hot"
            elif float(f.get("inst_net") or 0) > 0:
                follow = "inst"
        it["event_seat_follow"] = follow
        it["event_seat_confirm"] = bool(hits and follow)
        if hits and not f:
            it["event_seat_note"] = "no_lhb"
    return items


def main() -> int:
    import argparse
    import json
    ap = argparse.ArgumentParser()
    ap.add_argument("--codes", default="")
    ap.add_argument("--date", default=None)
    ap.add_argument("--window", type=int, default=5)
    args = ap.parse_args()
    date = args.date or datetime.now().strftime("%Y-%m-%d")
    if not args.codes:
        print("self-test:", classify_title("2026年度业绩预增公告"),
              classify_title("关于重大项目中标的公告"),
              classify_title("关于回购公司股份的公告"),
              classify_title("股东增持计划"))
        return 0
    codes = [c.strip() for c in args.codes.split(",") if c.strip()]
    print(json.dumps(load_positive_events(codes, date, args.window),
                     ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
