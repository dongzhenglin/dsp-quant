# -*- coding: utf-8 -*-
r"""data/board_perf.py — 板块涨幅（1 日 / 5 日 / 20 日）+ 全市场板块排名（本地口径）

■ 为什么本地算
  东财 push2/push2his 在本机被 WAF 间歇性断连；通达信客户端也可能没开。
  但 `vipdoc\<sh|sz|bj>\lday\*.day` 是已下载的全市场日线（32 字节/条，小端），
  只要知道「板块 → 成员股」，就能算板块任意窗口涨幅，并给全部行业板块排队。

■ 口径
  - 板块成员：来自东财全市场截面的 `board` 字段（行业板块）
  - 板块 1 日：成员当日涨跌幅均值（截面 changePct）
  - 板块 N 日：成员近 N 个交易日收盘涨幅的均值（.day 文件）
  - 排名：该板块在**全部行业板块**中按 N 日涨幅降序的名次（第 1 名最强）
  - 只统计有数据的成员（停牌/缺文件跳过），返回样本数 n

■ 性能
  只 seek 读文件尾部（N+2 条记录），5,000 只股票 ×2 窗口 ≈ 数秒。
"""
from __future__ import annotations

import struct
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

BASE = Path(__file__).resolve().parent.parent
TDX_HOME = Path(r"C:\new_tdx64")
REC = struct.Struct("<iiiiifii")  # 32 bytes
WINDOWS = (5, 20)


def market_of(code: str) -> str:
    c = str(code)[-6:]
    # ★R797：委托 data/code_norm（唯一代码→市场判据；920xxx 不再被 9→sh 吞掉）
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


def day_file(code: str) -> Path:
    c = str(code)[-6:]
    m = market_of(c)
    return TDX_HOME / "vipdoc" / m / "lday" / f"{m}{c}.day"


def read_days(code: str, n: int = 25) -> List[Dict[str, Any]]:
    """读最近 n 个交易日（只读文件尾部，避免整文件读入）。"""
    p = day_file(code)
    try:
        size = p.stat().st_size
    except OSError:
        return []
    count = size // 32
    if count <= 0:
        return []
    take = min(count, n)
    out: List[Dict[str, Any]] = []
    try:
        with p.open("rb") as f:
            f.seek((count - take) * 32)
            raw = f.read(take * 32)
    except OSError:
        return []
    for i in range(take):
        date, o, h, l, c, amount, vol, _ = REC.unpack_from(raw, i * 32)
        out.append({"date": date, "close": c / 100.0, "volume": vol})
    return out


def _returns(code: str, windows: Sequence[int]) -> Dict[int, Optional[float]]:
    need = max(windows) + 1
    rows = read_days(code, need + 1)
    if len(rows) < 2:
        return {w: None for w in windows}
    last = rows[-1]["close"]
    out: Dict[int, Optional[float]] = {}
    for w in windows:
        if len(rows) >= w + 1 and rows[-(w + 1)]["close"] > 0:
            out[w] = (last / rows[-(w + 1)]["close"] - 1.0) * 100.0
        else:
            out[w] = None
    return out


# 每只股票只算一次（同一轮里被多板块复用）
_CACHE: Dict[str, Dict[int, Optional[float]]] = {}


def stock_returns(code: str, windows: Sequence[int] = WINDOWS) -> Dict[int, Optional[float]]:
    key = str(code)
    if key in _CACHE:
        return _CACHE[key]
    res = _returns(key, tuple(windows))
    _CACHE[key] = res
    return res


def clear_cache() -> None:
    _CACHE.clear()


def board_returns(rows: Iterable[Dict[str, Any]], board: str, windows: Sequence[int] = WINDOWS) -> Dict[str, Any]:
    members = [r for r in rows if str(r.get("board") or "") == board]
    if not members:
        return {"board": board, "day1": None, "n": 0}
    day1_vals = [float(r["changePct"]) for r in members if isinstance(r.get("changePct"), (int, float))]
    out: Dict[str, Any] = {
        "board": board,
        "day1": round(sum(day1_vals) / len(day1_vals), 2) if day1_vals else None,
        "n": len(members),
    }
    for w in windows:
        vals = []
        for r in members:
            v = stock_returns(r.get("code") or "", windows).get(w)
            if v is not None:
                vals.append(v)
        out[f"d{w}"] = round(sum(vals) / len(vals), 2) if vals else None
        out[f"n{w}"] = len(vals)
    return out


def market_ranks(rows: List[Dict[str, Any]], windows: Sequence[int] = WINDOWS) -> Dict[str, Any]:
    """对全市场所有行业板块算涨幅并排名（1 = 最强）。"""
    boards = list(dict.fromkeys([str(r.get("board")) for r in rows if r.get("board")]))
    stats = {b: board_returns(rows, b, windows) for b in boards}
    ranks: Dict[int, Dict[str, int]] = {}
    totals: Dict[int, int] = {}
    for w in windows:
        key = f"d{w}"
        ordered = sorted([b for b in boards if stats[b].get(key) is not None],
                         key=lambda b: stats[b][key], reverse=True)
        ranks[w] = {b: i + 1 for i, b in enumerate(ordered)}
        totals[w] = len(ordered)
    return {"stats": stats, "ranks": ranks, "totals": totals, "boards": boards}


def boards_overview(rows: List[Dict[str, Any]], boards: List[str], days: int = 5,
                    windows: Optional[Sequence[int]] = None) -> List[Dict[str, Any]]:
    """指定板块的涨幅 + 全市场排名（rows 需包含全市场成员，才能算排名）。"""
    wins = tuple(windows or ([5, 20] if days == 5 else [days]))
    mk = market_ranks(rows, wins)
    out: List[Dict[str, Any]] = []
    seen = set()
    for b in boards:
        if not b or b in seen:
            continue
        seen.add(b)
        st = mk["stats"].get(b)
        if not st:
            continue
        item: Dict[str, Any] = {"board": b, "day1": st.get("day1"), "n": st.get("n"),
                                "totalBoards": mk["totals"].get(wins[0], 0)}
        for w in wins:
            item[f"d{w}"] = st.get(f"d{w}")
            item[f"n{w}"] = st.get(f"n{w}")
            item[f"rank{w}"] = mk["ranks"][w].get(b)
        out.append(item)
    return out


# ── R784：本地 .day 缺失时用 datafeed（同花顺/通达信TQ）兜底 ────────────────
_read_days_local = read_days


_FB_MISS: set = set()


def _fallback_days(code: str, n: int) -> List[Dict[str, Any]]:
    """R786：本地 .day 缺失 → datastore（仓 → vipdoc → 网络）补。"""
    c6 = str(code)[-6:]
    if c6 in _FB_MISS:
        return []
    try:
        from data import datastore as DS
        rows = DS.rows(c6, n)   # 只读本地仓/vipdoc，不触发网络补数
        if not rows:
            _FB_MISS.add(c6)
        return rows
    except Exception:
        _FB_MISS.add(c6)
        return []


def read_days(code: str, n: int = 60) -> List[Dict[str, Any]]:  # noqa: F811
    rows = _read_days_local(code, n)
    if rows:
        return rows
    return _fallback_days(code, n)
