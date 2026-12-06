# -*- coding: utf-8 -*-
r"""research/event_study.py — 事件回看（相对指数累计超额，多窗口）

═══ 为什么（2026-11-30，Vibe-Research 评审 P1-2）═══
Vibe 的事件回看：事件前 5 日到后 20 日、相对沪深300 的累计超额，按「前5日 / 0–1 / 0–5 / 0–20」
四档给平均、中位数、上涨占比。本模块实现同一口径（provider 注入，避免绑死数据源）：
  · 输入 `events`（日期列表）、`bars`（date/close）、`index`（date→close）；
  · 每个事件按窗口 `(a,b)` 算 `(stock_b/stock_a-1) - (index_b/index_a-1)`；
  · 输出每窗口 n/mean/median/win_rate；事件日缺 bar 或窗口不足 ⇒ 计入 `skipped`，不编造。
"""
from __future__ import annotations

import numpy as np
import pandas as pd

WINDOWS = ((-5, -1), (0, 1), (0, 5), (0, 20))


def event_study(events, bars: pd.DataFrame, index, windows=WINDOWS) -> dict:
    b = pd.DataFrame(bars).sort_values("date").reset_index(drop=True)
    b["date"] = b["date"].astype(str).str[:10]
    ix = pd.Series(index).copy()
    ix.index = [str(x)[:10] for x in ix.index]
    ix = ix.sort_index()
    pos = {d: i for i, d in enumerate(b["date"].tolist())}
    out = {("%d~%d" % (a, z)): [] for a, z in windows}
    skipped = []
    for ev in events or []:
        d = str(ev)[:10]
        if d not in pos:
            skipped.append({"event": d, "why": "事件日无行情"})
            continue
        i = pos[d]
        row = {}
        for a, z in windows:
            if i + a < 0 or i + z >= len(b):
                row = None
                break
            s0, s1 = float(b["close"].iloc[i + a]), float(b["close"].iloc[i + z])
            d0, d1 = b["date"].iloc[i + a], b["date"].iloc[i + z]
            if d0 not in ix.index or d1 not in ix.index or s0 <= 0:
                row = None
                break
            row[(a, z)] = (s1 / s0 - 1.0) - (float(ix[d1]) / float(ix[d0]) - 1.0)
        if row is None:
            skipped.append({"event": d, "why": "窗口行情不足"})
            continue
        for k, v in row.items():
            out["%d~%d" % k].append(round(float(v), 6))
    stats = {}
    for k, vals in out.items():
        arr = np.asarray(vals, float)
        stats[k] = {"n": int(len(arr)),
                    "mean": round(float(arr.mean()), 6) if len(arr) else None,
                    "median": round(float(np.median(arr)), 6) if len(arr) else None,
                    "win_rate": round(float((arr > 0).mean()), 6) if len(arr) else None}
    return {"windows": stats, "skipped": skipped, "n_events": len(events or [])}
