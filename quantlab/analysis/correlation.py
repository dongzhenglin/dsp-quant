"""Cross-asset correlation matrix computation.

Computes pairwise Pearson or Spearman correlation of daily returns
over a configurable lookback window.

移植说明
--------
1. **保留**：``infer_market``（纯符号分类）、``_close_series``（价格帧→收盘序列）、
   ``_rolling_correlation_matrix``（相关矩阵数学）、``compute_correlation_matrix`` /
   ``compute_correlation_analysis`` 的**输出结构**。
2. **删除**：``_fetch_price_series``（loader 注册表 / 网络取数）、
   ``_normalize_symbol``（把用户代码转成 loader 符号，属数据层职责）、以及
   ``src.market_data.canonical_fx_pair`` 与 ``backtest.engines._market_hooks``
   的依赖。FX 规范化与市场判定由 ``quantlab.adapters`` 负责。
3. **API 改动**：两个公开入口改为**注入价格帧**——第一个参数从 ``codes: list[str]``
   变成 ``price_series: Mapping[str, DataFrame]``。原因见契约第 5 条：``analysis/``
   只接受内存 DataFrame，不自己取数；同时去掉 ``datetime.now()`` 取数窗口，
   同一输入必然同一输出。
"""

# 移植自 HKUDS/Vibe-Trading (MIT) — agent/backtest/correlation.py @ 2026-12-06

from __future__ import annotations

import logging
import re
from typing import Dict, Literal, Mapping

import numpy as np
import pandas as pd
from scipy.stats import spearmanr

logger = logging.getLogger(__name__)

#: Market keys this module can name. They line up with
#: ``quantlab.analysis.benchmark.MARKET_BENCHMARKS``; anything unrecognised is
#: reported as ``us_equity`` (a bare alphabetic ticker), matching upstream.
_MARKET_SUFFIXES = {
    ".HK": "hk_equity",
    ".SH": "a_share",
    ".SZ": "a_share",
    ".BJ": "a_share",
    ".SS": "a_share",
    ".KS": "kr_equity",
    ".KQ": "kr_equity",
    ".TO": "ca_equity",
    ".V": "ca_equity",
    ".US": "us_equity",
}
_CRYPTO_QUOTES = ("USDT", "USDC", "BTC", "ETH", "BNB", "SOL", "ADA", "DOGE", "USD")
_CRYPTO_RE = re.compile(
    r"(?:[A-Z0-9]{2,}(?:USDT|USDC|BTC|ETH|BNB|SOL|ADA|DOGE)|(?:BTC|ETH|BNB|SOL|ADA|DOGE)USD)"
)
_FUTURES_RE = re.compile(r"^[A-Z]{2,5}=F$")
_FOREX_RE = re.compile(r"^[A-Z]{6}=X$")
_METAL_FX_RE = re.compile(
    r"^(?:XAU|XAG|XPT|XPD|EUR|GBP|JPY|CHF|CAD|AUD|NZD|USD)[A-Z]{3}$"
)


def infer_market(code: str) -> str:
    """Infer a market key from a ticker symbol, without touching the network.

    Resolution order:

    1. Crypto pair spellings (``BTC-USDT``, ``ETH/USD`` …).
    2. Explicit exchange suffix — always authoritative (``.HK``, ``.SH``/
       ``.SZ``/``.BJ``, ``.TO``/``.V``, ``.US``). Bare HK and A-share codes
       are both purely numeric, so the suffix is the only reliable
       disambiguator.
    3. Bare numeric codes by digit length: A-share codes are exactly 6 digits
       (600000, 000001, 300750, 688981, 830799); HK codes are at most 5
       (700, 0700, 9988, 3690). Prefix alone cannot tell them apart — both
       markets use leading 0 and 3.
    4. Yahoo's futures (``GC=F``) / forex (``XAUUSD=X``) notation, then bare
       precious-metal / FX symbols from a small whitelist.
    5. Anything else (alphabetic tickers) is a US equity.

    This is the upstream classifier with its two data-layer dependencies
    (``src.market_data.canonical_fx_pair`` and the engine market hooks) removed;
    the market keys it returns are unchanged.
    """
    code_upper = str(code or "").strip().upper()
    if not code_upper:
        return "us_equity"
    if "/" in code_upper or any(
        code_upper.endswith("-" + quote) for quote in _CRYPTO_QUOTES
    ) or _CRYPTO_RE.fullmatch(code_upper):
        return "crypto"
    for suffix, market in _MARKET_SUFFIXES.items():
        if code_upper.endswith(suffix):
            return market
    if _FUTURES_RE.match(code_upper):
        return "futures"
    if _FOREX_RE.match(code_upper) or _METAL_FX_RE.match(code_upper):
        return "forex"
    if code_upper.isdigit():
        if len(code_upper) == 6:
            return "a_share"
        if len(code_upper) <= 5:
            return "hk_equity"
    return "us_equity"


def _close_series(code: str, df: pd.DataFrame) -> pd.Series:
    """Extract the close-price series from a loader frame, date-indexed and sorted.

    Supports ``trade_date`` as the index name, as a column, or a plain
    DatetimeIndex — the shapes real loaders return.
    """
    if df.empty:
        raise ValueError(f"Price series for '{code}' is empty")
    if "close" not in df.columns and "close" not in df.index.names:
        raise ValueError(f"No 'close' column in price series for '{code}'")
    # Support trade_date as index name, column, or a plain DatetimeIndex.
    if "trade_date" in df.columns:
        ts = df.set_index("trade_date")["close"]
    elif "close" in df.columns and (
        "trade_date" in df.index.names
        or isinstance(df.index, pd.DatetimeIndex)
    ):
        ts = df["close"]
    else:
        raise ValueError(
            f"No trade_date index/column for price series '{code}'"
        )
    return ts.sort_index()


def _rolling_correlation_matrix(
    price_series: Mapping[str, pd.DataFrame],
    window: int,
    method: Literal["pearson", "spearman"],
) -> tuple[list[str], list[list[float | None]]]:
    """Compute correlation matrix for multiple price series.

    Args:
        price_series: Mapping of asset code -> DataFrame with a ``close`` column.
        window: Rolling window size in days.
        method: "pearson" or "spearman".

    Returns:
        (labels, matrix) where labels is the sorted list of codes and matrix
        is a symmetric NxN matrix, with None for undefined off-diagonal pairs.
    """
    if not price_series:
        return [], []

    codes = sorted(price_series.keys())

    # Build a aligned returns DataFrame (row index = date)
    close_frames = []
    closes = {}
    for code, df in price_series.items():
        closes[code] = _close_series(code, df)

    for code in codes:
        ts = closes[code]
        # Normalize to date-only (midnight) so that cross-market assets
        # (e.g. crypto via OKX/CCXT at UTC midnight vs US equity via
        # yfinance at EDT midnight = 04:00 UTC) align correctly.
        ts.index = ts.index.tz_localize(None).normalize()
        ts.name = code
        close_frames.append(ts)

    # Align closes on common dates before differencing, so every column's
    # return spans the same interval (a crypto Sun->Mon return must not be
    # paired with an equity Fri->Mon return). ``fill_method=None`` is explicit
    # because the pandas >= 2 default forward-fills missing prices, which would
    # manufacture 0% returns; pandas 3.0 removed the default entirely.
    aligned = (
        pd.concat(close_frames, axis=1, join="inner")
        .pct_change(fill_method=None)
        .dropna()
    )
    if aligned.empty:
        ranges = {
            code: f"{closes[code].index.min()} .. {closes[code].index.max()}"
            for code in codes
            if len(closes[code]) > 0
        }
        raise ValueError(
            f"No overlapping return data between assets. "
            f"Date ranges: {ranges}"
        )

    # Apply the trailing window — only use the last `window` rows of aligned data
    if len(aligned) > window:
        aligned = aligned.iloc[-window:]

    n = len(aligned)
    if n < 2:
        raise ValueError("Not enough data points to compute correlation")

    labels = codes
    n_assets = len(labels)
    matrix = [[1.0] * n_assets for _ in range(n_assets)]

    for i in range(n_assets):
        for j in range(i + 1, n_assets):
            xi = aligned.iloc[:, i].values
            xj = aligned.iloc[:, j].values
            if method == "spearman":
                corr, _ = spearmanr(xi, xj)
            else:
                corr = np.corrcoef(xi, xj)[0, 1]
            # Undefined pairs (zero-variance leg: halted series, pegged
            # stablecoin, fresh listing) are missing evidence, not a claim of
            # no linear relationship. Publishing them as a real 0.0 silently
            # drags portfolio-level readings ("diversified basket") that an
            # operator may act on — the sibling regime path (regime.py
            # compute_edge_density) already chose the conservative reading,
            # so the two endpoints must agree on what unmeasurable means.
            if np.isnan(corr):
                corr = None
            matrix[i][j] = round(corr, 4) if corr is not None else None
            matrix[j][i] = matrix[i][j]

    return labels, matrix


def compute_correlation_matrix(
    price_series: Mapping[str, pd.DataFrame],
    days: int = 90,
    method: Literal["pearson", "spearman"] = "pearson",
) -> Dict[str, object]:
    """Compute the correlation matrix for an injected basket of price frames.

    Args:
        price_series: Mapping of asset code → OHLCV frame with a ``close``
            column. Frames are supplied by the caller (``quantlab.adapters``);
            this module never fetches.
        days: Lookback window in bars (default 90).
        method: Correlation method.

    Returns:
        Dict with keys: labels, matrix, window, method.

    Raises:
        ValueError: When fewer than two usable frames are supplied, or their
            dates do not overlap.
    """
    if len(price_series) < 2:
        raise ValueError(
            f"Need price data for at least 2 assets. "
            f"Supplied: {list(price_series.keys())}"
        )

    labels, matrix = _rolling_correlation_matrix(price_series, days, method)
    return {
        "labels": labels,
        "matrix": matrix,
        "window": days,
        "method": method,
    }


def compute_correlation_analysis(
    price_series: Mapping[str, pd.DataFrame],
    days: int = 90,
    method: str = "pearson",
    include_regime: bool = False,
) -> dict:
    """Compute independent analysis outputs from one observed price snapshot.

    Args:
        price_series: Mapping of asset code → OHLCV frame with a ``close``
            column (the caller's already-fetched snapshot).
        days: Trailing observation count requested by the user.
        method: Correlation estimator for the static matrix.
        include_regime: Also compute the Pearson-based regime timeline.

    Returns:
        Matrix, optional regime, coverage and independent errors. The shape is
        unchanged from upstream; ``coverage.diagnostics`` is now empty because
        no loader chain is consulted here.
    """
    from quantlab.analysis.regime import _aligned_returns, compute_regime_timeline

    codes = list(price_series.keys())
    missing = [code for code in codes if price_series[code] is None or price_series[code].empty]
    output = {
        "correlation": None,
        "regime": None,
        "errors": {},
        "coverage": {
            "requested": codes,
            "missing": missing,
            "diagnostics": {},
            "observations": 0,
            "first_date": None,
            "last_date": None,
        },
    }
    usable = {code: frame for code, frame in price_series.items() if code not in missing}
    if len(usable) < 2:
        output["errors"]["correlation"] = (
            "Fewer than two assets supplied prices. Check the codes and the "
            "frame you passed in."
        )
        return output
    try:
        aligned = _aligned_returns(usable).iloc[-days:]
        labels, matrix = _rolling_correlation_matrix(usable, days, method)
        output["correlation"] = {
            "labels": labels,
            "matrix": matrix,
            "window": days,
            "method": method,
        }
        output["coverage"].update(
            {
                "observations": len(aligned),
                "first_date": aligned.index[0].strftime("%Y-%m-%d"),
                "last_date": aligned.index[-1].strftime("%Y-%m-%d"),
            }
        )
    except ValueError as exc:
        output["errors"]["correlation"] = str(exc)
    if include_regime:
        try:
            output["regime"] = compute_regime_timeline(
                list(usable), days, price_series=usable
            )
        except ValueError as exc:
            output["errors"]["regime"] = str(exc)
    return output
