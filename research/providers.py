# -*- coding: utf-8 -*-
r"""research/providers.py — 研究模块的生产数据适配器（breadth/sentiment 缓存 + bars.db + 行业资金流）

═══ 为什么（2026-11-30，收口）═══
`research/daily_review.py` / `event_study.py` 之前只有 provider 注入、没接生产库。
本模块提供两个默认 adapter：
  · `daily_provider(date)` → `daily_review.build_review` 可直接用；
  · `event_study_db(code, events)` → 从 bars.db 取个股 + 沪深300（`SH.000300`）算多窗口超额。

口径（缺就缺，不补 0）：
  · 宽度/涨停：优先 `data/cache/breadth/market_snapshot_ext_<YYYYMMDD>.json`、
    `data/cache/sentiment/market_emotion_temp_<YYYYMMDD>.json`；缺文件 ⇒ 该键不出现；
  · 涨跌家数/成交额/跌停：`bars.db::daily_bar`（adjust=none，pct_chg 口径）；
  · 5/20 日收益：`SH.000300` 收盘；
  · 行业资金流入 Top：`moneyflow_board.db::mf_sector_daily`（该日无数据 ⇒ 缺口）。
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pandas as pd

BASE = Path(__file__).resolve().parent.parent
CACHE = BASE / "data" / "cache"


def _json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:                                            # noqa: BLE001
        return {}


def _ro(db: Path):
    con = sqlite3.connect("file:%s?mode=ro" % str(db).replace("\\", "/"), uri=True, timeout=10)
    con.execute("PRAGMA busy_timeout=10000")
    return con


def _bars_close(code: str, n: int = 40) -> pd.Series:
    con = _ro(CACHE / "bars.db")
    try:
        rows = con.execute("SELECT date, close FROM daily_bar WHERE code=? AND adjust='none' "
                           "ORDER BY date DESC LIMIT ?", (code, n)).fetchall()
    finally:
        con.close()
    s = pd.Series({str(d): float(c) for d, c in reversed(rows)})
    return s


def daily_provider(date: str) -> dict:
    d = str(date)[:10]
    ymd = d.replace("-", "")
    out = {"date": d}
    b = _json(CACHE / "breadth" / ("market_snapshot_ext_%s.json" % ymd))
    if b:
        if b.get("n_up") is not None:
            out["up_count"] = int(b["n_up"])
        if b.get("n_total") is not None:
            out["n_total"] = int(b["n_total"])
    s = _json(CACHE / "sentiment" / ("market_emotion_temp_%s.json" % ymd))
    if s:
        if s.get("n_limit") is not None:
            out["limit_up"] = int(s["n_limit"])
        out["sentiment_temp"] = s.get("temp")
        out["sentiment_zone"] = s.get("zone")
    # bars：涨跌家数/成交额/跌停/指数收益
    con = _ro(CACHE / "bars.db")
    try:
        row = con.execute(
            "SELECT COUNT(*), SUM(CASE WHEN pct_chg>0 THEN 1 ELSE 0 END), "
            "SUM(CASE WHEN pct_chg<0 THEN 1 ELSE 0 END), "
            "SUM(CASE WHEN pct_chg<=-9.8 THEN 1 ELSE 0 END), SUM(amount) "
            "FROM daily_bar WHERE date=? AND adjust='none' AND close>0", (d,)).fetchone()
        if row and row[0]:
            out["n_total"] = int(row[0])
            out["up_count"] = int(row[1] or 0)
            out["down_count"] = int(row[2] or 0)
            out["limit_down"] = int(row[3] or 0)
            if row[4]:
                out["amount_yi"] = round(float(row[4]) / 1e8, 2)
    finally:
        con.close()
    idx = _bars_close("SH.000300", 40)
    if len(idx) >= 21:
        out["ret5"] = round(float(idx.iloc[-1] / idx.iloc[-6] - 1), 6)
        out["ret20"] = round(float(idx.iloc[-1] / idx.iloc[-21] - 1), 6)
    # 行业资金流入 Top
    try:
        mc = _ro(CACHE / "moneyflow_board.db")
        try:
            rows = mc.execute("SELECT name, main_net FROM mf_sector_daily WHERE date=? AND level='l1' "
                              "ORDER BY main_net DESC LIMIT 5", (d,)).fetchall()
        finally:
            mc.close()
        if rows:
            out["inflow_top"] = [r[0] for r in rows]
    except Exception:                                            # noqa: BLE001
        pass
    return out


def make_daily_review(date: str) -> dict:
    from research.daily_review import build_review
    return build_review(date, daily_provider)


def event_study_db(code: str, events, index_code: str = "SH.000300", n: int = 400) -> dict:
    from research.event_study import event_study
    con = _ro(CACHE / "bars.db")
    try:
        rows = con.execute("SELECT date, close FROM daily_bar WHERE code=? AND adjust='qfq' "
                           "ORDER BY date DESC LIMIT ?", (code, n)).fetchall()
    finally:
        con.close()
    if not rows:
        raise ValueError("bars.db 无 %s 的 qfq 行情" % code)
    bars = pd.DataFrame(list(reversed(rows)), columns=["date", "close"])
    idx = _bars_close(index_code, n)
    return event_study(events, bars, idx)
