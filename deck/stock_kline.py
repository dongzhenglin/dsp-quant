# -*- coding: utf-8 -*-
r"""deck/stock_kline.py — 个股日K线（页面弹窗用）

读 `bars.db::daily_bar`：优先 qfq（前复权，适合看连续K线），不足则回落 none。
返回最近 N 个交易日，升序；字段 d/o/h/l/c/v/pct。只读、不写库。
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
BARS = BASE / "data" / "cache" / "bars.db"
BASIC = BASE / "data" / "cache" / "stock_basic.db"


def _suffix(code6: str) -> str:
    if code6.startswith(("6", "9")):
        return "SH"
    if code6.startswith(("4", "8")) or code6.startswith("92"):
        return "BJ"
    return "SZ"


def _name(code6: str):
    try:
        con = sqlite3.connect("file:%s?mode=ro" % BASIC.as_posix(), uri=True, timeout=10)
        try:
            r = con.execute(
                "SELECT name, industry FROM stock_basic WHERE code LIKE ? LIMIT 1",
                (code6 + ".%",)).fetchone()
            return (str(r[0]), str(r[1] or "")) if r else ("", "")
        finally:
            con.close()
    except Exception:
        return "", ""


def get(code: str, days: int = 180) -> dict:
    import re
    m = re.search(r"(\d{6})", str(code or ""))
    if not m:
        return {"ok": False, "error": "需要 6 位股票代码"}
    c6 = m.group(1)
    n = max(30, min(int(days or 180), 500))
    full = c6 + "." + _suffix(c6)
    if not BARS.exists():
        return {"ok": False, "error": "bars.db 不存在"}
    con = sqlite3.connect("file:%s?mode=ro" % BARS.as_posix(), uri=True, timeout=30)
    try:
        bars = []
        used = ""
        for adj in ("qfq", "none"):
            rows = con.execute(
                "SELECT date,open,high,low,close,volume FROM daily_bar "
                "WHERE code=? AND adjust=? AND close IS NOT NULL ORDER BY date DESC LIMIT ?",
                (full, adj, n)).fetchall()
            if len(rows) >= 20:
                bars = list(reversed(rows))
                used = adj
                break
        if not bars:
            return {"ok": False, "error": f"{full} 无足够日线（qfq/none < 20 根）"}
    finally:
        con.close()
    name, industry = _name(c6)
    out = []
    prev = None
    for d, o, h, l, c, v in bars:
        pct = ((float(c) / float(prev) - 1) * 100) if prev and float(prev) > 0 else None
        out.append({"d": str(d), "o": float(o), "h": float(h), "l": float(l),
                    "c": float(c), "v": float(v or 0),
                    "pct": round(pct, 3) if pct is not None else None})
        prev = c
    return {"ok": True, "code": full, "code6": c6, "name": name, "industry": industry,
            "adjust": used, "days": len(out), "asof": out[-1]["d"],
            "last": out[-1]["c"], "pct": out[-1]["pct"], "bars": out}
