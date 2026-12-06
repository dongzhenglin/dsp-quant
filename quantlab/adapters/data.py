# -*- coding: utf-8 -*-
"""DSHQuant 数据桥：把 bars.db / sector.db 读成 quantlab 需要的宽表面板。

口径（不得违反，见 `DSHQuant/docs/数据边界全量明细.md`）：
* 价格默认 **qfq**，收益一律由**同一复权口径的 close** 派生
  （`close.pct_change(fill_method=None)`），**不使用**面板里现成的 `ret`
  （`factors/factory/panel.py` 的 `ret` 是 `close/preclose-1`，而 `preclose` 未复权，
   在 `price_basis=factors` 下与 qfq close 不同源，逐日收益率会出现假跳空）。
* 本模块只读：`sqlite3` 以 `mode=ro` 打开，不建表、不写库。
* 不可回补边界：bars.db 当前覆盖到最后一个已收盘交易日；`trading_calendar` 从 1990-12-19 起。

对外接口（供 `quantlab.adapters.backtest` / `quantlab.adapters.factor_bench` / deck API 调用）：

    trading_days(start, end)                 -> list[str]
    read_panel(codes, start, end, adjust)    -> dict[str, pd.DataFrame]
    universe(n, asof, lookback)              -> list[str]   # PIT，不看未来
    load_panel(codes=None, n=300, ...)       -> dict          # quantlab panel（含 returns/vwap/_meta）
    returns(close)                           -> pd.DataFrame
    forward_returns(close, horizon)          -> pd.DataFrame
    benchmark_returns(name, start, end)      -> pd.Series
    single_bars(code, start, end)            -> pd.DataFrame
"""

from __future__ import annotations

import sqlite3
from functools import lru_cache
from pathlib import Path
from typing import Iterable, Sequence

import numpy as np
import pandas as pd

# ── 路径（由本文件位置推导，不写死盘符） ───────────────────────────────────────
REPO_ROOT = Path(__file__).resolve().parents[2]
CACHE_DIR = REPO_ROOT / "data" / "cache"
BARS_DB = CACHE_DIR / "bars.db"
SECTOR_DB = CACHE_DIR / "sector.db"

PRICE_FIELDS = ("open", "high", "low", "close")
VOLUME_FIELDS = ("volume", "amount", "turn")
ALL_FIELDS = PRICE_FIELDS + VOLUME_FIELDS

#: 指数在 bars.db 里是 `SH.000300` 这种前缀形式（不是 `000300.SH`）。
BENCHMARKS = {
    "hs300": "SH.000300",
    "zz500": "SH.000905",
    "zz1000": "SH.000852",
    "sz50": "SH.000016",
    "sse": "SH.000001",
    "szse": "SZ.399001",
    "chinext": "SZ.399006",
    "star": "SH.000688",
}

DEFAULT_BENCHMARK = "hs300"

__all__ = [
    "REPO_ROOT", "CACHE_DIR", "BARS_DB", "SECTOR_DB", "BENCHMARKS", "DEFAULT_BENCHMARK",
    "trading_days", "read_panel", "universe", "load_panel", "returns",
    "forward_returns", "benchmark_returns", "single_bars", "db_available",
]


def db_available(path: Path = BARS_DB) -> bool:
    """数据库存在且不是云盘占位符（占位文件通常 0 字节或不可读）。"""
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def _connect(path: Path) -> sqlite3.Connection:
    if not db_available(path):
        raise FileNotFoundError(f"数据库不可用：{path}")
    con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=60)
    con.row_factory = sqlite3.Row
    return con


def _norm_codes(codes: Iterable[str]) -> tuple[str, ...]:
    out: list[str] = []
    seen: set[str] = set()
    for c in codes:
        s = str(c).strip().upper()
        if not s or s in seen:
            continue
        seen.add(s)
        out.append(s)
    return tuple(out)


# ── 交易日历 ─────────────────────────────────────────────────────────────────


@lru_cache(maxsize=8)
def trading_days(start: str = "20100101", end: str = "20991231") -> tuple[str, ...]:
    """交易日列表（`YYYY-MM-DD`，升序）。

    唯一真源优先 `sector.db::trading_calendar`（`YYYYMMDD` 整型文本），
    缺失时回落到 bars.db 的 `distinct date`。
    """
    s = str(start).replace("-", "")
    e = str(end).replace("-", "")
    if db_available(SECTOR_DB):
        try:
            with _connect(SECTOR_DB) as con:
                rows = con.execute(
                    "SELECT DISTINCT date FROM trading_calendar "
                    "WHERE is_trading_day=1 AND date>=? AND date<=? ORDER BY date",
                    (s, e),
                ).fetchall()
            days = [str(r[0]) for r in rows if r[0]]
            if days:
                return tuple(f"{d[:4]}-{d[4:6]}-{d[6:8]}" for d in days)
        except sqlite3.Error:
            pass
    with _connect(BARS_DB) as con:
        rows = con.execute(
            "SELECT DISTINCT date FROM daily_bar WHERE adjust='qfq' AND date>=? AND date<=? ORDER BY date",
            (f"{s[:4]}-{s[4:6]}-{s[6:8]}", f"{e[:4]}-{e[4:6]}-{e[6:8]}"),
        ).fetchall()
    return tuple(str(r[0]) for r in rows)


# ── 宽表面板 ─────────────────────────────────────────────────────────────────


def read_panel(
    codes: Sequence[str],
    start: str,
    end: str,
    adjust: str = "qfq",
    fields: Sequence[str] = ALL_FIELDS,
) -> dict[str, pd.DataFrame]:
    """按代码批量读日线，返回 `{字段: 宽表(index=date, columns=code)}`。

    一次 SQL 取全会话，pivot 成宽表；缺失的 (code,date) 不补值（由调用方决定
    ffill，**不得**在收益链上 ffill）。
    """
    cs = _norm_codes(codes)
    if not cs:
        return {}
    want = [f for f in fields if f in ALL_FIELDS]
    cols = ", ".join(want)
    placeholders = ",".join("?" * len(cs))
    sql = (
        f"SELECT code, date, {cols} FROM daily_bar "
        f"WHERE adjust=? AND date>=? AND date<=? AND code IN ({placeholders})"
    )
    with _connect(BARS_DB) as con:
        rows = con.execute(sql, [adjust, str(start), str(end), *cs]).fetchall()
    if not rows:
        return {f: pd.DataFrame() for f in want}
    df = pd.DataFrame(rows, columns=["code", "date", *want])
    out: dict[str, pd.DataFrame] = {}
    for f in want:
        wide = df.pivot_table(index="date", columns="code", values=f, aggfunc="last")
        wide.index = wide.index.astype(str)
        wide = wide.sort_index()
        out[f] = wide
    return out


def returns(close: pd.DataFrame) -> pd.DataFrame:
    """同一复权口径的逐日简单收益（首日 NaN）。"""
    if close is None or close.empty:
        return pd.DataFrame()
    return close.pct_change(fill_method=None)


def forward_returns(close: pd.DataFrame, horizon: int = 1) -> pd.DataFrame:
    """前瞻 h 日收益 `close[t+h]/close[t]-1`（最后 h 行为 NaN，天然无前视）。"""
    if close is None or close.empty:
        return pd.DataFrame()
    h = int(horizon)
    if h <= 0:
        raise ValueError("horizon 必须为正整数")
    return close.shift(-h) / close - 1.0


def universe(
    n: int = 300,
    asof: str | None = None,
    lookback: int = 60,
    min_days: int = 40,
    adjust: str = "qfq",
) -> list[str]:
    """PIT 股票池：截至 `asof`（含）最近 `lookback` 个交易日成交额中位数前 n。

    * **不看未来**：只用 `date<=asof` 的数据。
    * 剔除窗口内有效交易日 < `min_days` 的代码（次新/停牌）。
    * 仅剔除指数前缀代码（`SH.`/`SZ.`/`BJ.` 开头）与北交所保留。
    """
    all_days = trading_days("20150101", str(asof or "20991231").replace("-", ""))
    if not all_days:
        return []
    last = all_days[-1] if asof is None else str(asof)
    idx = [i for i, d in enumerate(all_days) if d <= last]
    if not idx:
        return []
    window = all_days[max(0, idx[-1] - int(lookback) + 1): idx[-1] + 1]
    sql = (
        "SELECT code, COUNT(*) AS n, AVG(amount) AS amt FROM daily_bar "
        "WHERE adjust=? AND date>=? AND date<=? AND amount>0 "
        "AND code NOT LIKE 'SH.%' AND code NOT LIKE 'SZ.%' AND code NOT LIKE 'BJ.%' "
        "GROUP BY code HAVING n>=? ORDER BY amt DESC LIMIT ?"
    )
    with _connect(BARS_DB) as con:
        rows = con.execute(sql, [adjust, window[0], window[-1], int(min_days), int(n)]).fetchall()
    return [str(r["code"]) for r in rows]


def load_panel(
    codes: Sequence[str] | None = None,
    n: int = 300,
    start: str = "2021-01-01",
    end: str | None = None,
    adjust: str = "qfq",
    asof: str | None = None,
    ffill: bool = True,
) -> dict:
    """构建 quantlab 面板：宽表字段 + `returns` + `_meta`。

    `ffill=True` 只用于**因子计算**（停牌日沿用前值）；收益/前瞻收益由调用方
    从 `close` 现算，且 `returns()` 不 ffill 价格本身。
    """
    end = end or trading_days("20150101", "20991231")[-1]
    cs = list(codes) if codes else universe(n=n, asof=asof or end)
    raw = read_panel(cs, start, end, adjust=adjust)
    if not raw or raw.get("close") is None or raw["close"].empty:
        return {"_meta": {"codes": [], "start": start, "end": end, "adjust": adjust,
                          "source": "bars.db", "error": "no bars"}}
    panel: dict = {}
    for f, df in raw.items():
        panel[f] = df.ffill() if ffill else df
    close = panel["close"]
    if {"amount", "volume"}.issubset(panel):
        vol = panel["volume"].replace(0.0, np.nan)
        panel["vwap"] = panel["amount"] / vol
    panel["returns"] = close.pct_change(fill_method=None)
    panel["_meta"] = {
        "codes": list(close.columns),
        "start": str(close.index[0]),
        "end": str(close.index[-1]),
        "n_days": int(len(close)),
        "adjust": adjust,
        "source": "bars.db",
        "universe": "explicit" if codes else f"amount_top{n}",
        "asof": asof or end,
        "return_basis": "close.pct_change(qfq)",
    }
    return panel


def is_index_code(code: str) -> bool:
    """指数代码在 bars.db 里是 `SH.000300` / `SZ.399001` / `BJ.899050` 前缀形式。"""
    s = str(code).upper()
    return s.startswith(("SH.", "SZ.", "BJ."))


def benchmark_returns(
    name: str = DEFAULT_BENCHMARK,
    start: str = "2021-01-01",
    end: str | None = None,
    adjust: str = "none",
) -> pd.Series:
    """基准指数逐日收益（默认沪深300 = `SH.000300`）。

    **指数不复权**：bars.db 里指数只在 `adjust='none'` 下有完整历史
    （`qfq/hfq` 只有 4 行占位），因此这里默认 `adjust="none"`。
    实测可用基准：`hs300/sh.000300` 2002-01-04 起、`zz500` 2005 起、
    `zz1000` 2005 起、`sse/sh000001` 1990 起，均到 2026-12-04。
    """
    code = BENCHMARKS.get(str(name).lower(), str(name))
    end = end or trading_days("20150101", "20991231")[-1]
    p = read_panel([code], start, end, adjust=adjust, fields=("close",))
    close = p.get("close")
    if close is None or close.empty or code not in close.columns:
        return pd.Series(dtype=float, name=name)
    s = close[code].astype(float)
    s.name = str(name)
    return s.pct_change(fill_method=None)


def single_bars(code: str, start: str = "2020-01-01", end: str | None = None,
                adjust: str = "qfq") -> pd.DataFrame:
    """单只股票长表（index=date）。用于单标的诊断。"""
    end = end or trading_days("20150101", "20991231")[-1]
    p = read_panel([code], start, end, adjust=adjust)
    close = p.get("close")
    if close is None or close.empty or code not in close.columns:
        return pd.DataFrame()
    out = pd.DataFrame({f: p[f][code] for f in ALL_FIELDS if f in p and code in p[f].columns})
    out.index.name = "date"
    out["ret"] = out["close"].pct_change(fill_method=None)
    return out
