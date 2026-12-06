# -*- coding: utf-8 -*-
r"""risk/atr_stops.py — ATR 止损/止盈/移动保护（借鉴 abu 的 ATR 卖出因子）

═══ 为什么（2026-11-28，abu 评审 P0-1）═══
abu 的 `AbuFactorAtrNStop` / `AbuFactorCloseAtrNStop` / `AbuFactorPreAtrNStop` 用
**ATR（真实波幅）** 而不是固定百分比做止盈止损：
  · n 倍 ATR 止盈/止损（相对买入价）；
  · 利润保护：买入后最高收盘价回撤 > n×ATR ⇒ 止盈；
  · 单日跌幅 > n×ATR ⇒ 风险止损。
本仓 `risk/take_profit_check.py` 只有固定百分比规则；ATR 能随波动自适应（高波动票不会被小回撤扫出）。
本模块**纯函数**、EOD 收盘确认（A 股 T+1，次日卖），默认 `use_atr=False` 不影响现有链路。

用法：
    bars = df[["date","open","high","low","close"]]  # 升序
    atr_stop_signals(bars, entry_price=10.0, entry_date="2026-01-05")
"""
from __future__ import annotations

import numpy as np
import pandas as pd

DEFAULTS = {
    "n_atr": 14,          # ATR 窗口
    "stop_loss_n": 2.0,   # 止损 = entry - n*ATR
    "stop_win_n": 3.0,    # 止盈 = entry + n*ATR
    "trail_n": 3.0,       # 利润保护：峰值回撤 > n*ATR
    "day_drop_n": 1.5,    # 单日跌幅 > n*ATR
    "min_atr": 1e-9,
}


def true_range(bars: pd.DataFrame) -> pd.Series:
    high = bars["high"].astype(float)
    low = bars["low"].astype(float)
    close = bars["close"].astype(float)
    prev = close.shift(1)
    return pd.concat([(high - low), (high - prev).abs(), (low - prev).abs()], axis=1).max(axis=1)


def atr(bars: pd.DataFrame, n: int = 14, method: str = "wilder") -> pd.Series:
    tr = true_range(bars)
    if method == "sma":
        return tr.rolling(int(n), min_periods=1).mean()
    # Wilder：首值 SMA，其后递推（用 ewm alpha=1/n 近似，等价于递推）
    return tr.ewm(alpha=1.0 / max(1, int(n)), adjust=False, min_periods=1).mean()


def atr_stop_signals(bars: pd.DataFrame, entry_price: float, entry_date=None,
                     cfg: dict | None = None) -> list:
    """返回 [{"type","msg","atr","close"}, ...]；无信号返回 []。"""
    c = dict(DEFAULTS)
    if cfg:
        c.update({k: v for k, v in cfg.items() if v is not None})
    b = pd.DataFrame(bars).sort_values("date").reset_index(drop=True)
    if len(b) < 2 or "close" not in b:
        return []
    a = atr(b, int(c["n_atr"]))
    if entry_date is not None:
        idx = b.index[b["date"].astype(str).str[:10] == str(entry_date)[:10]]
        start = int(idx[0]) if len(idx) else 0
    else:
        start = 0
    close = float(b["close"].iloc[-1])
    prev_close = float(b["close"].iloc[-2])
    atr_now = float(a.iloc[-1] or 0.0)
    atr_entry = float(a.iloc[start] or atr_now or 0.0)
    if atr_now < c["min_atr"] or atr_entry < c["min_atr"]:
        return []
    peak = float(b["close"].iloc[start:].max())
    ep = float(entry_price)
    out = []
    if close <= ep - float(c["stop_loss_n"]) * atr_entry:
        out.append({"type": "atr_stop_loss", "atr": round(atr_entry, 6), "close": close,
                    "msg": "ATR 止损：收盘 %.2f ≤ 买入 %.2f - %.1f×ATR(%.2f)"
                           % (close, ep, c["stop_loss_n"], atr_entry)})
    if prev_close - close > float(c["day_drop_n"]) * atr_now:
        out.append({"type": "atr_day_drop", "atr": round(atr_now, 6), "close": close,
                    "msg": "ATR 单日风险：跌幅 %.2f > %.1f×ATR(%.2f)"
                           % (prev_close - close, c["day_drop_n"], atr_now)})
    if (peak - ep) > atr_entry and (peak - close) > float(c["trail_n"]) * atr_now:
        out.append({"type": "atr_trailing", "atr": round(atr_now, 6), "close": close,
                    "msg": "ATR 利润保护：峰值 %.2f 回撤 %.2f > %.1f×ATR(%.2f)"
                           % (peak, peak - close, c["trail_n"], atr_now)})
    if close >= ep + float(c["stop_win_n"]) * atr_entry:
        out.append({"type": "atr_stop_win", "atr": round(atr_entry, 6), "close": close,
                    "msg": "ATR 止盈：收盘 %.2f ≥ 买入 %.2f + %.1f×ATR(%.2f)"
                           % (close, ep, c["stop_win_n"], atr_entry)})
    return out
