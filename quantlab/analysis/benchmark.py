"""Benchmark reference prices for backtest comparison (pure frame helpers only).

移植说明
--------
上游这个模块同时做两件事：**取数**（``resolve_benchmark`` → loader 回退链 /
yfinance 兜底）和**纯计算**（``BenchmarkResult`` 的买入持有、窗口内收益、
对齐收益序列，以及 ``benchmark_from_prices``）。契约第 5 条要求
``analysis/`` 只接受内存 DataFrame，所以本文件**只保留纯计算部分**：

* 删除 ``resolve_benchmark`` / ``_fetch_benchmark`` / ``_extract_frame`` 以及
  ``backtest.loaders.*``、``backtest.engines._market_hooks``、``yfinance_loader``
  这三个取数依赖；
* 保留 ``MARKET_BENCHMARKS``（市场→默认基准代码的**映射表**，供 adapters 使用）、
  ``BenchmarkResult``、``benchmark_from_prices``、``default_benchmark``（纯符号判定，
  复用 ``correlation.infer_market``）；
* ``bar_returns`` / ``entry_returns`` / ``buy_and_hold_return`` 三个纯函数原样
  从 ``quantlab.analysis.metrics`` 再导出，调用方无需改 import。

取数改由 ``quantlab.adapters`` 把 OHLCV 帧喂给 ``benchmark_from_prices``。
"""

# 移植自 HKUDS/Vibe-Trading (MIT) — agent/backtest/benchmark.py @ 2026-12-06

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

import numpy as np
import pandas as pd

from quantlab.analysis.correlation import infer_market
from quantlab.analysis.metrics import bar_returns, buy_and_hold_return, entry_returns

__all__ = [
    "MARKET_BENCHMARKS",
    "BenchmarkResult",
    "bar_returns",
    "benchmark_from_prices",
    "buy_and_hold_return",
    "default_benchmark",
    "entry_returns",
]

# -------------------------------------------------------------------
# Benchmark map: market type → default ticker
# -------------------------------------------------------------------

MARKET_BENCHMARKS: dict[str, Optional[str]] = {
    "us_equity":  "SPY",
    "hk_equity":  "2828.HK",    # Hang Seng China Enterprises Index ETF
    "ca_equity":  "XIC.TO",     # S&P/TSX Capped Composite ETF
    "br_equity":  "BOVA11.SA",  # iShares Ibovespa ETF
    "a_share":    "000300.SH",  # CSI 300 (China A-share core index)
    "uk_equity": "^FTSE",
    "india_equity": "^NSEI",
    "kr_equity": "^KS11",
    "ar_equity": "^MERV",
    "crypto":     "BTC-USDT",
    "futures":    None,         # no common reference across contracts and venues
    "forex":      None,         # no universal benchmark
}


@dataclass
class BenchmarkResult:
    ticker:     str
    ret_series: pd.Series       # per-bar returns, index = timestamps
    total_ret: Optional[float]  # close-based return over the loaded prices
    close:      pd.Series       # benchmark closes, index = timestamps
    open:       Optional[pd.Series] = None  # benchmark opens, same index

    def input_prices(self) -> pd.DataFrame:
        """Return the exact reference prices used to evaluate this benchmark."""
        prices = self.close.to_frame("close")
        if self.open is not None:
            prices.insert(0, "open", self.open.reindex(prices.index))
        return prices

    def total_return_over(self, dates: pd.DatetimeIndex) -> Optional[float]:
        """Return the buy-and-hold return restricted to ``dates``.

        ``total_ret`` spans everything that was fetched, which is the requested
        ``start_date``..``end_date``. When the run declares a warm-up boundary
        the evaluated window is shorter than that, and grading a strategy over
        the short window against a benchmark measured over the long one is the
        mismatched-window error the warm-up boundary exists to prevent (#1240).

        The position is bought at the open of the first benchmark bar inside
        the window, the price the engine fills the strategy at (see
        ``metrics.entry_returns``), or at that bar's close when it has no
        usable open. Computed as a price relative rather than the compounded
        product of ``ret_series``, which is the only form that stays honest
        once a price series contains a non-positive prior close (#872).

        Args:
            dates: The evaluated bar index.

        Returns:
            The buy-and-hold return over the overlap, or ``None`` when fewer
            than two benchmark closes fall inside it.
        """
        equity = self.normalized_equity_over(dates)
        return float(equity.iloc[-1]) - 1.0 if equity is not None else None

    def normalized_equity_over(self, dates: pd.DatetimeIndex) -> Optional[pd.Series]:
        """Mark one fixed benchmark position against its entry price.

        Keep cash before entry and carry the last close through missing bars.
        Compounding per-bar returns would lose moves after a negative close.
        """
        aligned = self.close.reindex(dates)
        observed = aligned.dropna()
        if len(observed) < 2:
            return None
        entry = self._entry_open(observed.index[0])
        if entry is None:
            entry = float(observed.iloc[0])
        if not (np.isfinite(entry) and entry > 0 and np.isfinite(observed.iloc[-1])):
            return None
        return aligned.ffill().fillna(entry) / entry

    def returns_over(self, dates: pd.DatetimeIndex) -> pd.Series:
        """Per-bar returns of the same position on the evaluated bar index.

        Args:
            dates: The evaluated bar index.

        Returns:
            Returns on ``dates`` whose compounded total equals
            :meth:`total_return_over` while prices are positive.
        """
        close = self.close.reindex(dates)
        opens = self.open.reindex(dates) if self.open is not None else None
        return entry_returns(close, opens, label=f"benchmark {self.ticker}")

    def _entry_open(self, timestamp: Any) -> Optional[float]:
        if self.open is None or timestamp not in self.open.index:
            return None
        value = float(self.open.loc[timestamp])
        return value if np.isfinite(value) and value > 0 else None


def benchmark_from_prices(ticker: str, prices: pd.DataFrame) -> BenchmarkResult | None:
    """Build a benchmark from bars already at the requested interval.

    Args:
        ticker: Benchmark symbol, kept for labelling and ``input_prices``.
        prices: OHLCV frame (``close`` required, ``open`` optional) covering the
            evaluated window. Fetched by the caller, never here.

    Returns:
        A :class:`BenchmarkResult`, or ``None`` when the frame is empty, has no
        ``close`` column, or carries fewer than two usable closes.
    """
    if prices.empty or "close" not in prices.columns:
        return None
    close = prices["close"].dropna()
    if len(close) < 2:
        return None
    opens = prices["open"].reindex(close.index) if "open" in prices.columns else None
    return BenchmarkResult(
        ticker=ticker,
        ret_series=bar_returns(close, label=f"benchmark {ticker}"),
        total_ret=buy_and_hold_return(close),
        close=close,
        open=opens,
    )


def default_benchmark(codes: list[str], source: str | None = None) -> str | None:
    """Select a default benchmark only when all instruments identify one market.

    Args:
        codes: Instruments being evaluated.
        source: Optional data-source name. It no longer changes the classifier
            (upstream used it to treat bare six-digit codes as A-share on the
            Chinese sources); kept so existing call sites keep working.

    Returns:
        The mapped benchmark ticker, or ``None`` for an ambiguous mix, or for a
        market with no common reference (futures / forex).
    """
    del source  # kept for call-compatibility; classification is suffix/digit based
    market = _infer_market(codes)
    return MARKET_BENCHMARKS.get(market) if market else None


def _infer_market(codes: list[str]) -> str | None:
    """Require every code to identify the same market, else ``None``."""
    markets = set()
    for code in codes:
        symbol = str(code).strip().upper()
        if symbol.endswith(".SS") and symbol[:-3].isdigit():
            # Yahoo's Shanghai suffix. Bare six-digit codes are unambiguous.
            symbol = symbol[:-3] + ".SH"
        markets.add(infer_market(symbol))
    return markets.pop() if len(markets) == 1 else None
