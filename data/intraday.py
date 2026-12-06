# -*- coding: utf-8 -*-
r"""data/intraday.py — 5 分钟线（通达信 .lc5）读取与日内因子

■ 数据
  `vipdoc\<sh|sz|bj>\fzline\<mkt><code>.lc5`：32 字节/条，小端
    date(uint16, (year-2004)*2048 + month*100 + day)  time(uint16, 当日分钟数, 575=09:35)
    open/high/low/close(float32, 元)  amount(float32, 元)  volume(uint32, 股)  reserved(uint32)
  每交易日 48 条（09:35–11:30、13:05–15:00，5 分钟）。

■ 因子（用于「日内回转」日频代理，可回溯 → 可回测）
  dayRet     = close / open - 1
  closePos   = (close - low) / (high - low)        收盘在当日区间的位置（0=最低，1=最高）
  last30     = close / close[-7] - 1               最后 30 分钟涨跌
  first30    = close[6] / open - 1                 开盘 30 分钟涨跌
  vwapDev    = close / vwap - 1                    vwap = Σ(close*vol)/Σvol

■ 用法
  python -X utf8 -m data.intraday --codes 600300 --days 2 --json
"""
from __future__ import annotations

import argparse
import json
import struct
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE = Path(__file__).resolve().parent.parent
TDX_HOME = Path(r"C:\new_tdx64")
REC = struct.Struct("<HHfffffII")
BARS_PER_DAY = 48


def market_of(code: str) -> str:
    c = str(code)[-6:]
    # ★R797：委托 data/code_norm（920xxx 北交所不再被 9→sh 吞掉）
    try:
        from data import code_norm as CN
        ex = str(CN.exchange(c) or "").lower()
        if ex in ("sh", "sz", "bj"):
            return ex
    except Exception:                                     # noqa: BLE001
        pass
    if c.startswith(("92", "4", "8")):
        return "bj"
    if c.startswith(("5", "6", "9")):
        return "sh"
    return "sz"


def lc5_path(code: str, market: Optional[str] = None) -> Path:
    m = market or market_of(code)
    return TDX_HOME / "vipdoc" / m / "fzline" / f"{m}{str(code)[-6:]}.lc5"


def _decode_date(d: int) -> str:
    year = d // 2048 + 2004
    md = d % 2048
    return f"{year:04d}-{md // 100:02d}-{md % 100:02d}"


def read_bars(code: str, days: int = 2, market: Optional[str] = None) -> List[Dict[str, Any]]:
    p = lc5_path(code, market)
    try:
        size = p.stat().st_size
    except OSError:
        return []
    n = size // 32
    take = min(n, days * BARS_PER_DAY)
    out: List[Dict[str, Any]] = []
    try:
        with p.open("rb") as f:
            f.seek((n - take) * 32)
            raw = f.read(take * 32)
    except OSError:
        return []
    for i in range(take):
        d, t, o, h, l, c, amt, vol, _ = REC.unpack_from(raw, i * 32)
        out.append({"date": _decode_date(d), "minute": int(t), "open": float(o), "high": float(h),
                    "low": float(l), "close": float(c), "amount": float(amt), "volume": int(vol)})
    return out


_BY_DATE: Dict[str, Dict[str, List[Dict[str, Any]]]] = {}


def _by_date(code: str, days: int = 70) -> Dict[str, List[Dict[str, Any]]]:
    key = str(code)[-6:]
    if key in _BY_DATE:
        return _BY_DATE[key]
    out: Dict[str, List[Dict[str, Any]]] = {}
    for b in read_bars(code, days=days):
        out.setdefault(b["date"], []).append(b)
    _BY_DATE[key] = out
    return out


def _compute(code: str, bars: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    d = bars
    if len(d) < 12:
        return None
    o, h, l, c = d[0]["open"], max(b["high"] for b in d), min(b["low"] for b in d), d[-1]["close"]
    if o <= 0 or h <= l:
        return None
    vol_sum = sum(b["volume"] for b in d) or 1
    vwap = sum(b["close"] * b["volume"] for b in d) / vol_sum
    return {
        "code": str(code)[-6:], "date": d[0]["date"], "open": round(o, 3), "close": round(c, 3),
        "high": round(h, 3), "low": round(l, 3),
        "dayRet": round((c / o - 1) * 100, 2),
        "closePos": round((c - l) / (h - l), 3),
        "last30": round((c / d[-7]["close"] - 1) * 100, 2) if len(d) >= 7 else None,
        "first30": round((d[6]["close"] / o - 1) * 100, 2) if len(d) >= 7 else None,
        "vwapDev": round((c / vwap - 1) * 100, 2) if vwap > 0 else None,
        "bars": len(d),
    }


def day_factors_at(code: str, date: str) -> Optional[Dict[str, Any]]:
    """指定交易日（YYYY-MM-DD）的日内因子（回测用）。"""
    bars = _by_date(code).get(date)
    return _compute(code, bars) if bars else None


def day_factors(code: str, day_offset: int = 0) -> Optional[Dict[str, Any]]:
    """最新交易日的日内因子；day_offset=1 取前一日（回测用）。"""
    bars = read_bars(code, days=day_offset + 1)
    if not bars:
        return None
    days = sorted({b["date"] for b in bars})
    if len(days) <= day_offset:
        return None
    target = days[-1 - day_offset]
    d = [b for b in bars if b["date"] == target]
    if len(d) < 12:
        return None
    o, h, l, c = d[0]["open"], max(b["high"] for b in d), min(b["low"] for b in d), d[-1]["close"]
    if o <= 0 or h <= l:
        return None
    vol_sum = sum(b["volume"] for b in d) or 1
    vwap = sum(b["close"] * b["volume"] for b in d) / vol_sum
    return {
        "code": str(code)[-6:], "date": target, "open": round(o, 3), "close": round(c, 3),
        "high": round(h, 3), "low": round(l, 3),
        "dayRet": round((c / o - 1) * 100, 2),
        "closePos": round((c - l) / (h - l), 3),
        "last30": round((c / d[-7]["close"] - 1) * 100, 2) if len(d) >= 7 else None,
        "first30": round((d[6]["close"] / o - 1) * 100, 2) if len(d) >= 7 else None,
        "vwapDev": round((c / vwap - 1) * 100, 2) if vwap > 0 else None,
        "bars": len(d),
    }


def intraday_score(f: Dict[str, Any]) -> float:
    """日内回转「次日反弹」候选分：跌得多 + 收盘弱 + 尾盘继续走弱。"""
    if f is None:
        return -1e9
    s = 0.0
    s += max(0.0, -float(f.get("dayRet") or 0)) * 1.0      # 日内跌幅越大越好
    s += (0.5 - float(f.get("closePos") or 0.5)) * 4.0      # 收盘位置越低越好
    s += max(0.0, -float(f.get("last30") or 0)) * 0.5       # 尾盘杀跌
    if (f.get("dayRet") or 0) > 1.0:                        # 当天大涨的不算反转
        s -= 5.0
    return round(s, 4)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="5 分钟线日内因子")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--codes", default="")
    ap.add_argument("--days", type=int, default=1)
    a = ap.parse_args(argv)
    codes = [c.strip() for c in a.codes.replace("，", ",").split(",") if c.strip()]
    out = {}
    for c in codes:
        f = day_factors(c)
        out[c] = {"factors": f, "score": intraday_score(f) if f else None}
    print(json.dumps({"ok": True, "data": out}, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
