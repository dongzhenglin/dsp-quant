"""Correlation-regime timeline: edge density + hysteresis over time.

Implements Mode 1 of the ``correlation-regime`` skill on top of the same
price data the /correlation endpoint uses: rolling pairwise correlations are
reduced to an edge-density scalar per bar, the density series is smoothed
with a trailing (causal) window, and a two-threshold hysteresis state
machine labels each bar FUSED or not. Used by the /correlation/regime API
endpoint. Descriptive risk context — not a trading signal.

移植说明
--------
纯计算（``compute_edge_density`` / ``detect_regimes`` / ``_aligned_returns`` /
``_fused_episodes`` / 时间线装配）与取数彻底分离：``_fetch_price_series`` 已删除，
``compute_regime_timeline`` 只接受**注入的价格帧** ``price_series``（由
``quantlab.adapters`` 或调用方提供），不再自己按日期区间联网取数，也不再依赖
``datetime.now()``——同样的输入必然得到同样的输出（可复现）。
"""

# 移植自 HKUDS/Vibe-Trading (MIT) — agent/backtest/regime.py @ 2026-12-06

from __future__ import annotations

import logging
from typing import Dict, Optional

import numpy as np
import pandas as pd

from quantlab.analysis.correlation import _close_series

logger = logging.getLogger(__name__)


def compute_edge_density(
    returns: pd.DataFrame,
    corr_window: int = 60,
    edge_threshold: float = 0.5,
) -> pd.Series:
    """Reduce rolling correlation matrices to an edge-density series.

    Edge density is the fraction of distinct asset pairs whose rolling
    |correlation| clears ``edge_threshold`` — a scalar "how fused is the
    market" gauge in [0, 1].

    Args:
        returns: Multi-asset return matrix, columns are symbols
        corr_window: Rolling window length (bars) for pairwise correlation
        edge_threshold: |ρ| level at which a pair counts as an "edge"

    Returns:
        Edge-density series aligned to ``returns.index`` (NaN during warmup)
    """
    n_assets = returns.shape[1]
    n_pairs = n_assets * (n_assets - 1) // 2
    if n_pairs == 0:
        return pd.Series(np.nan, index=returns.index)
    upper_mask = np.triu(np.ones((n_assets, n_assets), dtype=bool), k=1)

    density = pd.Series(np.nan, index=returns.index)
    for i in range(corr_window, len(returns) + 1):
        corr = returns.iloc[i - corr_window:i].corr().abs().to_numpy()
        pair_corr = corr[upper_mask]
        # Undefined pairs (e.g. a constant asset) are missing evidence, not
        # non-edges. Keep density unknown until the whole basket is measurable.
        if np.isfinite(pair_corr).all():
            density.iloc[i - 1] = float((pair_corr >= edge_threshold).sum()) / n_pairs
    return density


def detect_regimes(
    density: pd.Series,
    smooth_window: int = 5,
    enter_threshold: float = 0.65,
    exit_threshold: float = 0.45,
) -> pd.DataFrame:
    """Hysteresis (Schmitt-trigger) regime state machine on smoothed density.

    The market is FUSED once smoothed density reaches ``enter_threshold`` and
    stays FUSED until it falls back to ``exit_threshold``. The dead band
    between the two thresholds is what suppresses chatter.

    Args:
        density: Edge-density series from :func:`compute_edge_density`
        smooth_window: Trailing smoothing window (causal; never centered)
        enter_threshold: Density level that opens a FUSED regime
        exit_threshold: Density level that closes it (must be < enter_threshold)

    Returns:
        DataFrame with columns ``density``, ``smoothed``, ``fused`` (0/1)
    """
    if exit_threshold >= enter_threshold:
        raise ValueError("exit_threshold must be below enter_threshold")

    # Trailing mean = causal. A centered window here silently reads the future.
    # Do not let older observations supply a value for an unknown current bar.
    smoothed = density.rolling(smooth_window, min_periods=1).mean().where(density.notna())

    fused = False
    states = np.zeros(len(smoothed), dtype=int)
    for i, value in enumerate(smoothed.to_numpy()):
        if np.isnan(value):
            states[i] = int(fused)
            continue
        if not fused and value >= enter_threshold:
            fused = True
        elif fused and value <= exit_threshold:
            fused = False
        states[i] = int(fused)

    return pd.DataFrame(
        {"density": density, "smoothed": smoothed, "fused": states},
        index=density.index,
    )


def _aligned_returns(price_series: Dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Build a date-aligned daily-returns frame (one column per code).

    Mirrors the alignment in ``_rolling_correlation_matrix``: indexes are
    normalized to midnight so cross-market assets (e.g. crypto at UTC
    midnight vs US equity at EDT midnight) share dates, then inner-joined.
    ``fill_method=None`` is explicit because under the project's
    pandas>=2,<3 pin the ``pct_change`` default forward-fills missing
    prices, silently manufacturing 0% returns.
    """
    close_frames = []
    for code in sorted(price_series):
        ts = _close_series(code, price_series[code])
        ts.index = ts.index.tz_localize(None).normalize()
        ts.name = code
        close_frames.append(ts)

    aligned = (
        pd.concat(close_frames, axis=1, join="inner")
        .pct_change(fill_method=None)
        .dropna()
    )
    if aligned.empty:
        raise ValueError("No overlapping return data between assets")
    return aligned


def _fused_episodes(dates: list[str], fused: list[int]) -> list[Dict[str, Optional[str]]]:
    """Contiguous FUSED intervals within the returned window.

    ``end`` is the last date observed FUSED, or None while the final bar is
    still FUSED (episode ongoing).
    """
    episodes: list[Dict[str, Optional[str]]] = []
    start: Optional[str] = None
    last_fused: Optional[str] = None
    for date, state in zip(dates, fused):
        if state:
            if start is None:
                start = date
            last_fused = date
        elif start is not None:
            episodes.append({"start": start, "end": last_fused})
            start = None
    if start is not None:
        episodes.append({"start": start, "end": None})
    return episodes


def compute_regime_timeline(
    codes: list[str],
    days: int = 90,
    corr_window: int = 60,
    edge_threshold: float = 0.5,
    smooth_window: int = 5,
    enter_threshold: float = 0.65,
    exit_threshold: float = 0.45,
    *,
    price_series: Dict[str, pd.DataFrame] | None = None,
) -> Dict[str, object]:
    """Assemble the correlation-regime timeline from injected price frames.

    Args:
        codes: Asset codes, as for :func:`compute_correlation_matrix`. Used to
            label and order the basket; every code must appear in
            ``price_series``.
        days: Number of trailing timeline bars to return.
        corr_window: Rolling window (bars) for pairwise correlation.
        edge_threshold: |ρ| level at which a pair counts as an "edge".
        smooth_window: Trailing smoothing window (bars) for the density series.
        enter_threshold: Smoothed density that opens a FUSED regime.
        exit_threshold: Smoothed density that closes it (must be below
            ``enter_threshold``).
        price_series: Mapping of code → OHLCV frame with a ``close`` column.
            **Required**: this layer never fetches data (see module docstring);
            callers get frames from ``quantlab.adapters``.

    Returns:
        Dict with keys: labels, dates, density, smoothed, fused, episodes,
        params. ``density``/``smoothed`` use None for warmup bars; ``fused``
        is 0/1 per bar; ``episodes`` lists FUSED intervals with ``end=None``
        while the final bar is still FUSED.

    Raises:
        ValueError: On a non-inverted threshold pair, no/fewer than two usable
            price frames, or no overlapping return observations.
    """
    if exit_threshold >= enter_threshold:
        raise ValueError("exit_threshold must be below enter_threshold")

    if price_series is None:
        raise ValueError(
            "price_series is required: quantlab.analysis performs no data fetching; "
            "supply frames from quantlab.adapters (e.g. bars.db / panel)"
        )
    missing = [code for code in codes if code not in price_series]
    if missing:
        raise ValueError(f"no price frame supplied for: {sorted(missing)}")

    # The caller's bar window replaces the upstream calendar-day fetch buffer:
    # each returned bar needs a full ``corr_window`` of history behind it, so the
    # caller is expected to hand over ``days + corr_window`` (or more) bars.
    if len(price_series) < 2:
        raise ValueError(
            f"Need price data for at least 2 assets. "
            f"Supplied: {list(price_series.keys())}"
        )

    returns = _aligned_returns(price_series)
    density = compute_edge_density(
        returns, corr_window=corr_window, edge_threshold=edge_threshold
    )
    regimes = detect_regimes(
        density,
        smooth_window=smooth_window,
        enter_threshold=enter_threshold,
        exit_threshold=exit_threshold,
    )
    # Trim to the requested window only after the state machine has run, so
    # the regime state at the window's first bar reflects the full history.
    if len(regimes) > days:
        regimes = regimes.iloc[-days:]

    dates = [d.strftime("%Y-%m-%d") for d in regimes.index]
    density_out = [
        None if np.isnan(v) else round(float(v), 4) for v in regimes["density"]
    ]
    smoothed_out = [
        None if np.isnan(v) else round(float(v), 4) for v in regimes["smoothed"]
    ]
    fused_out = [int(v) for v in regimes["fused"]]

    return {
        "labels": list(returns.columns),
        "dates": dates,
        "density": density_out,
        "smoothed": smoothed_out,
        "fused": fused_out,
        "episodes": _fused_episodes(dates, fused_out),
        "params": {
            "days": days,
            "corr_window": corr_window,
            "edge_threshold": edge_threshold,
            "smooth_window": smooth_window,
            "enter_threshold": enter_threshold,
            "exit_threshold": exit_threshold,
        },
    }
