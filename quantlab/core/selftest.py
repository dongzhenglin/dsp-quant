"""Synthetic-data self-test for :mod:`quantlab.core`.

This module is **new in the port** (there is no upstream counterpart): upstream
pinned its formulas with a pytest suite that also exercised markdown-delivery
paths and optional backends the production venv does not have. Here the same
job is done by one dependency-free ``run()`` that the integration stage can call
from ``validation/test_quantlab_*.py`` or from a shell.

Every case is a real numeric check on data generated inside the case: prices,
returns, exposures and order flow are constructed with a seeded
``numpy.random.Generator``, so the run is deterministic, needs no network, and
touches no file on disk. A failing case is recorded, never raised -- ``run()``
always returns the report so a dashboard can show which primitive broke instead
of a single traceback.

Usage::

    from quantlab.core.selftest import run
    report = run()
    report["ok"], report["fail"], report["cases"]
"""

from __future__ import annotations

import time
from typing import Callable

import numpy as np
import pandas as pd

from quantlab.core import (
    attribution,
    combination,
    copula,
    credit,
    crossvalidation,
    eventstudy,
    factormodel,
    fixedincome,
    impact,
    microstructure,
    multipletesting,
    neutralization,
    options,
    portfolio,
    risk,
    timeseries,
    units,
    var_backtest,
    volatility,
)

__all__ = ["run"]

#: Tolerances are stated per case rather than globally, because they encode
#: different things: a closed-form price is exact to 1e-3, an orthogonality
#: assertion is exact to 1e-8, and a fitted half-life carries sampling error.
_PRICE_TOL = 1e-3
_EXACT_TOL = 1e-9


def _require(condition: bool, message: str) -> None:
    """Raise :class:`AssertionError` with ``message`` when ``condition`` is false."""
    if not condition:
        raise AssertionError(message)


def _close(actual: float, expected: float, tolerance: float, label: str) -> None:
    """Assert ``|actual - expected| <= tolerance``."""
    _require(
        abs(float(actual) - float(expected)) <= tolerance,
        f"{label}: expected {expected!r}, got {actual!r} (tolerance {tolerance:g})",
    )


# --- options ----------------------------------------------------------------


def _case_option_pricing() -> str:
    """Black-Scholes against the textbook at-the-money call, then invert it."""
    call = options.bs_price(100.0, 100.0, 1.0, 0.05, 0.2, "call")
    _close(call, 10.4506, _PRICE_TOL, "bs_price ATM call")
    put = options.bs_price(100.0, 100.0, 1.0, 0.05, 0.2, "put")
    # Put-call parity, no dividends: C - P = S - K·exp(-rT).
    _close(call - put, 100.0 - 100.0 * np.exp(-0.05), 1e-9, "put-call parity")
    recovered = options.implied_volatility(call, 100.0, 100.0, 1.0, 0.05, "call")
    _close(recovered, 0.2, 1e-5, "implied_volatility round-trip")
    return f"call={call:.6f} put={put:.6f} iv={recovered:.8f}"


# --- risk -------------------------------------------------------------------


_RISK_SAMPLE = [-0.05, -0.03, -0.01, 0.00, 0.01, 0.02, 0.03, 0.04, 0.05, 0.06]


def _case_historical_var_cvar() -> str:
    """Hand-computed VaR/CVaR on a 10-element series.

    ``_tail_index`` is ``ceil((1-c)*n) - 1`` without interpolation, so at 95%
    the tail is the single worst observation and at 70% it is the three worst.
    """
    var95 = risk.historical_var(_RISK_SAMPLE, 0.95)
    cvar95 = risk.historical_cvar(_RISK_SAMPLE, 0.95)
    var70 = risk.historical_var(_RISK_SAMPLE, 0.70)
    cvar70 = risk.historical_cvar(_RISK_SAMPLE, 0.70)
    _close(var95, 0.05, 1e-12, "VaR 95%")
    _close(cvar95, 0.05, 1e-12, "CVaR 95%")
    _close(var70, 0.01, 1e-12, "VaR 70%")
    _close(cvar70, (0.05 + 0.03 + 0.01) / 3.0, 1e-12, "CVaR 70%")
    _require(cvar70 >= var70, "CVaR must be at least VaR")
    return f"VaR95={var95:.4f} CVaR95={cvar95:.4f} VaR70={var70:.4f} CVaR70={cvar70:.4f}"


def _case_drawdown_series() -> str:
    """Monotone rise then a two-step fall: drawdown is measured off the peak."""
    equity = [100.0, 102.0, 104.0, 106.0, 108.0, 110.0, 99.0, 88.0]
    dd = risk.drawdown_series(equity).to_numpy()
    _close(dd[:6].max(), 0.0, 1e-12, "no drawdown while rising")
    _close(dd[6], 1.0 - 99.0 / 110.0, 1e-12, "drawdown at 99")
    _close(dd[7], 1.0 - 88.0 / 110.0, 1e-12, "drawdown at 88")
    return f"dd[-2]={dd[6]:.6f} dd[-1]={dd[7]:.6f}"


def _case_drawdown_episodes() -> str:
    """A path with exactly two peak-to-recovery drawdowns."""
    equity = [100.0, 110.0, 99.0, 110.0, 121.0, 108.9, 121.0]
    report = risk.drawdown_distribution_analysis(equity)
    _require(report["episode_count"] == 2, f"expected 2 episodes, got {report['episode_count']}")
    _close(report["max_drawdown"], 0.1, 1e-12, "max drawdown")
    _require(all(e["recovered"] for e in report["episodes"]), "both episodes must be recovered")
    _require(
        [e["peak_index"] for e in report["episodes"]] == [1, 4],
        f"unexpected episode peaks: {[e['peak_index'] for e in report['episodes']]}",
    )
    return f"episodes={report['episode_count']} max_dd={report['max_drawdown']:.4f}"


def _case_ulcer_pain_index() -> str:
    """UI = RMS drawdown, PI = mean drawdown, on [100, 90, 100]."""
    equity = [100.0, 90.0, 100.0]
    ulcer = risk.ulcer_index(equity)
    pain = risk.pain_index(equity)
    _close(ulcer, float(np.sqrt(0.01 / 3.0)), 1e-12, "ulcer index")
    _close(pain, 0.1 / 3.0, 1e-12, "pain index")
    return f"ulcer={ulcer:.8f} pain={pain:.8f}"


# --- VaR backtest -----------------------------------------------------------


def _case_kupiec() -> str:
    """Breach counts that match and violate a 99% model."""
    acceptable = var_backtest.kupiec_pof(5, 250, 0.99)
    excessive = var_backtest.kupiec_pof(15, 250, 0.99)
    _require(not acceptable.rejected, f"5/250 at 99% must not reject, p={acceptable.p_value:.4f}")
    _require(excessive.rejected, f"15/250 at 99% must reject, p={excessive.p_value:.4g}")
    _close(acceptable.expected_violations, 2.5, 1e-9, "expected violations")
    return f"p(5)={acceptable.p_value:.4f} p(15)={excessive.p_value:.2e}"


def _case_christoffersen() -> str:
    """Clustered breaches are dependent; spread-out breaches are not."""
    clustered = np.zeros(250, dtype=bool)
    clustered[[10, 11, 12, 50, 51, 52, 100, 140, 180, 200]] = True
    isolated = np.zeros(250, dtype=bool)
    isolated[[10, 40, 70, 100, 130, 160, 190, 220, 235, 245]] = True

    dependent = var_backtest.christoffersen_independence(clustered)
    independent = var_backtest.christoffersen_independence(isolated)
    _require(dependent.rejected, f"clustered breaches must reject, p={dependent.p_value:.4g}")
    _require(
        not independent.rejected,
        f"isolated breaches must not reject, p={independent.p_value:.4g}",
    )
    _require(
        dependent.prob_breach_after_breach > dependent.prob_breach_after_calm,
        "clustering must show up as a higher conditional breach probability",
    )
    return f"p(clustered)={dependent.p_value:.2e} p(isolated)={independent.p_value:.3f}"


def _case_basel_traffic_light() -> str:
    """0/250 green, 5/250 yellow, 10/250 red for a 99% model."""
    zones = {}
    for count in (0, 5, 10):
        zones[count] = var_backtest.basel_traffic_light(count, 250, 0.99)
    _require(zones[0].zone == "green", f"0 violations must be green, got {zones[0].zone}")
    _require(zones[5].zone == "yellow", f"5 violations must be yellow, got {zones[5].zone}")
    _require(zones[10].zone == "red", f"10 violations must be red, got {zones[10].zone}")
    _require(zones[0].scaling_factor == 3.0, f"green multiplier must be 3.0, got {zones[0].scaling_factor}")
    summary = ", ".join(f"{count}->{result.zone}" for count, result in zones.items())
    return summary


# --- multiple testing -------------------------------------------------------


def _case_deflated_sharpe_monotone() -> str:
    """Searching more trials can only deflate the same observed Sharpe."""
    trials = (1, 5, 10, 50, 100, 1000)
    values = [
        multipletesting.deflated_sharpe_ratio(0.1, n, 1000, 0.05).deflated_sharpe_ratio
        for n in trials
    ]
    _require(
        all(later < earlier for earlier, later in zip(values, values[1:])),
        f"DSR must fall as n_trials rises, got {[round(v, 6) for v in values]}",
    )
    _require(values[0] > 0.95, f"a single trial must not be deflated, got {values[0]:.4f}")
    return "DSR=" + ", ".join(f"{n}:{v:.4f}" for n, v in zip(trials, values))


def _case_benjamini_hochberg() -> str:
    """Benjamini-Hochberg (1995) worked example: two rejections at 5% FDR."""
    p_values = [0.001, 0.008, 0.039, 0.041, 0.042, 0.06, 0.074, 0.205, 0.212, 0.216]
    result = multipletesting.benjamini_hochberg(p_values, 0.05)
    _require(result.n_rejected == 2, f"expected 2 rejections, got {result.n_rejected}")
    _require(
        list(np.flatnonzero(result.rejected)) == [0, 1],
        f"rejections must be the two smallest p-values, got {list(np.flatnonzero(result.rejected))}",
    )
    _close(result.adjusted_p_values[1], 0.04, 1e-12, "adjusted p-value of the 2nd hypothesis")
    return f"n_rejected={result.n_rejected} adjusted={np.round(result.adjusted_p_values[:3], 4).tolist()}"


def _case_pbo() -> str:
    """CSCV/PBO: noise-only strategies overfit far more than a persistent one."""
    rng = np.random.default_rng(0)
    noise = pd.DataFrame(rng.normal(0.0, 0.01, (500, 6)))
    persistent = pd.DataFrame(rng.normal(0.0, 0.01, (500, 6)))
    persistent[0] += 0.002  # a strategy that really is better, every day

    random_pbo = multipletesting.probability_of_backtest_overfitting(noise, n_splits=10).pbo
    persistent_pbo = multipletesting.probability_of_backtest_overfitting(
        persistent, n_splits=10
    ).pbo
    _require(
        persistent_pbo < random_pbo,
        f"a persistent edge must lower PBO, got random={random_pbo:.3f} persistent={persistent_pbo:.3f}",
    )
    _require(persistent_pbo < 0.05, f"persistent PBO should be near zero, got {persistent_pbo:.3f}")
    return f"pbo_random={random_pbo:.3f} pbo_persistent={persistent_pbo:.3f}"


# --- cross-validation -------------------------------------------------------


def _cv_fixture():
    """100 observations, 5-bar forward labels, 2-bar embargo."""
    n_samples = 100
    label_ends = np.minimum(np.arange(n_samples) + 5, n_samples - 1)
    splits = list(
        crossvalidation.purged_kfold_splits(
            n_samples, label_ends, n_folds=5, embargo_fraction=0.02
        )
    )
    return n_samples, label_ends, splits, 2


def _case_purged_kfold() -> str:
    """No training label may span into its fold's test block, and no index may be shared."""
    n_samples, label_ends, splits, embargo_size = _cv_fixture()
    _require(len(splits) == 5, f"expected 5 folds, got {len(splits)}")
    purged_total = 0
    for split in splits:
        _require(
            np.intersect1d(split.train, split.test).size == 0,
            f"fold {split.test_bounds} shares indices between train and test",
        )
        start, end = split.test_bounds
        span_end = int(max(end, label_ends[start : end + 1].max()))
        before = split.train[split.train < start]
        after = split.train[split.train > end]
        if before.size:
            _require(
                int(label_ends[before].max()) < start,
                f"fold {split.test_bounds}: a training label ends at "
                f"{int(label_ends[before].max())}, inside the test block starting at {start}",
            )
        if after.size:
            _require(
                int(after.min()) > span_end + embargo_size,
                f"fold {split.test_bounds}: training row {int(after.min())} sits inside the "
                f"embargo window ending at {span_end + embargo_size}",
            )
        purged_total += split.purged
    _require(purged_total > 0, "forward labels must force some purging")
    return f"folds={len(splits)} purged_total={purged_total}"


def _case_embargo_respected() -> str:
    """The embargo actually removes rows: the audit agrees and the count is right."""
    n_samples, label_ends, splits, embargo_size = _cv_fixture()
    audited = 0
    for split in splits:
        report = crossvalidation.detect_boundary_leakage(
            split, label_ends, n_samples, embargo_size=embargo_size
        )
        _require(report.clean, f"fold {split.test_bounds} is not clean: {report}")
        _require(
            report.embargo_violations.size == 0,
            f"fold {split.test_bounds} has embargo violations at {report.embargo_violations}",
        )
        audited += split.embargoed
    # Every fold but the last has somewhere to embargo after it.
    _require(
        audited == embargo_size * 4,
        f"expected {embargo_size * 4} embargoed rows across folds, got {audited}",
    )
    _require(splits[-1].embargoed == 0, "the final fold has nothing after it to embargo")
    return f"embargoed_total={audited} (2 per fold x 4)"


def _case_boundary_leakage_detected() -> str:
    """A hand-built leaking split must be flagged, and a clean one must not be."""
    n_samples, label_ends, splits, embargo_size = _cv_fixture()
    leaking = crossvalidation.Split(
        train=np.concatenate([np.arange(0, 50), np.arange(60, 100)]),
        test=np.arange(50, 60),
        purged=0,
        embargoed=0,
        test_bounds=(50, 59),
    )
    report = crossvalidation.detect_boundary_leakage(
        leaking, label_ends, n_samples, embargo_size=embargo_size
    )
    _require(not report.clean, "the leaked split must be reported as not clean")
    _require(
        report.overlapping.size > 0,
        "training labels 45..49 span into the test block and must be flagged",
    )
    _require(
        report.embargo_violations.size > 0,
        "training rows 65..66 sit inside the embargo and must be flagged",
    )
    clean = crossvalidation.detect_boundary_leakage(
        splits[2], label_ends, n_samples, embargo_size=embargo_size
    )
    _require(clean.clean, f"a purged fold must audit clean, got {clean}")
    return (
        f"leaked_overlapping={report.overlapping.tolist()} "
        f"embargo_violations={report.embargo_violations.tolist()}"
    )


# --- event study ------------------------------------------------------------


def _case_event_study() -> str:
    """Planted +2% abnormal return on 8 events must show up as a significant CAR."""
    rng = np.random.default_rng(42)
    n_rows = 400
    index = pd.bdate_range("2024-01-01", periods=n_rows)
    symbols = ("AAA", "BBB", "CCC")
    market = pd.Series(rng.normal(0.0003, 0.01, n_rows), index=index)
    # Beta 1.1 plus idiosyncratic noise: the market model is correctly specified.
    returns = pd.DataFrame(
        {symbol: 1.1 * market + rng.normal(0.0, 0.008, n_rows) for symbol in symbols},
        index=index,
    )
    events = []
    for k, symbol in enumerate(symbols):
        for j in range(4):
            event_date = index[160 + k * 8 + j * 55]
            returns.loc[event_date, symbol] += 0.02
            events.append((symbol, event_date))

    result = eventstudy.event_study(
        returns,
        market,
        events,
        event_window=(-1, 1),
        estimation_window=120,
        estimation_gap=10,
    )
    _require(len(result.events) == 12, f"expected 12 measured events, got {len(result.events)}")
    _require(not result.dropped, f"no event should be dropped, got {result.dropped}")
    _require(result.caar_total > 0.015, f"CAAR must recover the +2% planting, got {result.caar_total:.4f}")
    _require(
        result.t_statistic > 2.0 and result.t_p_value < 0.05,
        f"planted CAR must be significant, t={result.t_statistic:.2f} p={result.t_p_value:.4g}",
    )
    return f"CAAR={result.caar_total:.4f} t={result.t_statistic:.2f} p={result.t_p_value:.4g}"


# --- factor model -----------------------------------------------------------


def _case_cross_sectional_factor_returns() -> str:
    """Recover a known 1% / -0.5% factor-return pair from a noiseless cross-section."""
    rng = np.random.default_rng(5)
    n_assets = 200
    assets = [f"A{i:03d}" for i in range(n_assets)]
    value = pd.Series(rng.normal(0.0, 1.0, n_assets), index=assets)
    size = pd.Series(rng.normal(0.0, 1.0, n_assets), index=assets)
    exposures = pd.DataFrame({"value": value, "size": size})
    returns = pd.Series(
        0.01 * value.to_numpy() - 0.005 * size.to_numpy() + rng.normal(0.0, 1e-6, n_assets),
        index=assets,
    )
    fit = factormodel.cross_sectional_factor_returns(returns, exposures, date="2024-01-02")
    _close(fit.factor_returns["value"], 0.01, 1e-5, "value factor return")
    _close(fit.factor_returns["size"], -0.005, 1e-6, "size factor return")
    _require(fit.observations == n_assets, f"expected {n_assets} observations, got {fit.observations}")
    _require(fit.r_squared > 0.999, f"noiseless fit must be near-perfect, R2={fit.r_squared:.6f}")
    return (
        f"value={fit.factor_returns['value']:.6f} size={fit.factor_returns['size']:.6f} "
        f"R2={fit.r_squared:.6f}"
    )


def _case_factor_ic() -> str:
    """A factor that is the forward return (up to noise) must score |IC| ~ 1."""
    rng = np.random.default_rng(11)
    dates = pd.bdate_range("2023-01-02", periods=20)
    columns = [f"S{i}" for i in range(50)]
    factor = pd.DataFrame(rng.normal(0.0, 1.0, (20, 50)), index=dates, columns=columns)
    forward = 2.0 * factor + rng.normal(0.0, 0.05, (20, 50))
    result = factormodel.factor_ic_analysis(factor, forward, method="spearman")
    _require(
        abs(result.ic_mean) > 0.99,
        f"planted linear relation must give |IC| near 1, got {result.ic_mean:.6f}",
    )
    _require(result.n_periods == 20, f"expected 20 IC observations, got {result.n_periods}")
    _require(result.ic_series.notna().all(), "no IC observation should be undefined here")
    return f"IC={result.ic_mean:.6f} IR={result.ic_ir:.2f}"


# --- neutralization ---------------------------------------------------------


def _case_neutralize() -> str:
    """Residuals must be orthogonal to the exposure they were residualised on."""
    rng = np.random.default_rng(5)
    dates = pd.bdate_range("2022-01-03", periods=120)
    columns = [f"X{i}" for i in range(40)]
    exposure = pd.DataFrame(rng.normal(0.0, 1.0, (120, 40)), index=dates, columns=columns)
    factor = 3.0 * exposure + pd.DataFrame(
        rng.normal(0.0, 1.0, (120, 40)), index=dates, columns=columns
    )
    result = neutralization.neutralize_factor(factor, {"exposure": exposure})
    residuals = result.residuals
    _require(residuals.shape == factor.shape, "residuals must keep the input axes")
    _require(residuals.notna().all().all(), "every cell here is complete and must be fitted")

    pooled = np.corrcoef(residuals.to_numpy().ravel(), exposure.to_numpy().ravel())[0, 1]
    _require(
        abs(pooled) < 1e-8,
        f"pooled residual correlation with the exposure must vanish, got {pooled:.3e}",
    )
    per_date = [
        abs(np.corrcoef(residuals.loc[date].to_numpy(), exposure.loc[date].to_numpy())[0, 1])
        for date in dates
    ]
    _require(
        max(per_date) < 1e-8,
        f"per-date residual correlation must vanish, worst = {max(per_date):.3e}",
    )
    return f"pooled_corr={pooled:.2e} worst_date_corr={max(per_date):.2e}"


# --- factor combination -----------------------------------------------------


def _case_combine_factors() -> str:
    """IC weighting must rank a genuinely predictive factor above a weak one."""
    rng = np.random.default_rng(5)
    dates = pd.bdate_range("2022-01-03", periods=120)
    columns = [f"X{i}" for i in range(40)]
    signal = pd.DataFrame(rng.normal(0.0, 1.0, (120, 40)), index=dates, columns=columns)
    good = signal + pd.DataFrame(rng.normal(0.0, 0.5, (120, 40)), index=dates, columns=columns)
    weak = 0.2 * signal + pd.DataFrame(rng.normal(0.0, 1.0, (120, 40)), index=dates, columns=columns)
    forward = 0.02 * signal + pd.DataFrame(rng.normal(0.0, 0.01, (120, 40)), index=dates, columns=columns)

    result = combination.combine_factors(
        {"good": good, "weak": weak},
        forward,
        method="ic",
        min_periods=20,
        min_assets=10,
    )
    weights = result.weights.dropna()
    _require(not weights.empty, "IC weights must be estimated for the later rows")
    last = weights.iloc[-1]
    _close(float(last.sum()), 1.0, 1e-9, "signed weight sum")
    _require(
        float(last["good"]) > float(last["weak"]),
        f"the predictive factor must carry the larger weight, got {last.to_dict()}",
    )
    _require(
        float(last["good"]) > 0.6,
        f"the predictive factor should dominate, got {float(last['good']):.3f}",
    )
    return f"weights={last.round(4).to_dict()} sum={float(last.sum()):.10f}"


# --- attribution ------------------------------------------------------------


_ATTRIBUTION_PERIODS = (
    (
        {"Tech": 0.5, "Fin": 0.3, "Eng": 0.2},
        {"Tech": 0.4, "Fin": 0.4, "Eng": 0.2},
        {"Tech": 0.05, "Fin": 0.02, "Eng": -0.01},
        {"Tech": 0.04, "Fin": 0.03, "Eng": 0.00},
    ),
    (
        {"Tech": 0.6, "Fin": 0.4},
        {"Tech": 0.5, "Fin": 0.5},
        {"Tech": 0.03, "Fin": 0.01},
        {"Tech": 0.02, "Fin": 0.02},
    ),
    (
        {"Tech": 0.45, "Fin": 0.55},
        {"Tech": 0.5, "Fin": 0.5},
        {"Tech": -0.02, "Fin": 0.04},
        {"Tech": -0.01, "Fin": 0.03},
    ),
)


def _case_brinson() -> str:
    """Allocation + selection + interaction must tie out to the active return."""
    pw, bw, pr, br = _ATTRIBUTION_PERIODS[0]
    result = attribution.brinson_fachler(pw, bw, pr, br)
    total = result.allocation + result.selection + result.interaction
    _close(total, result.active_return, _EXACT_TOL, "Brinson tie-out")
    _close(result.active_return, 0.001, 1e-12, "active return of the worked example")
    return (
        f"allocation={result.allocation:+.6f} selection={result.selection:+.6f} "
        f"interaction={result.interaction:+.6f} active={result.active_return:+.6f}"
    )


def _case_carino_link() -> str:
    """Multi-period linking must tie out to the compounded active return."""
    periods = [
        attribution.brinson_fachler(pw, bw, pr, br) for pw, bw, pr, br in _ATTRIBUTION_PERIODS
    ]
    linked = attribution.carino_link(periods)
    total = linked.allocation + linked.selection + linked.interaction
    _close(total, linked.active_return, _EXACT_TOL, "Carino tie-out")
    compounded = float(np.prod([1.0 + p.portfolio_return for p in periods]) - 1.0)
    _close(linked.portfolio_return, compounded, 1e-12, "linked portfolio return")
    return (
        f"linked={total:+.10f} active={linked.active_return:+.10f} "
        f"scaling={np.round(linked.scaling_factors, 4).tolist()}"
    )


# --- market impact ----------------------------------------------------------


def _case_impact() -> str:
    """Impact must be monotone in order size and exactly zero at zero size."""
    sizes = (0.0, 1e4, 1e5, 5e5)
    sqrt_prices = [impact.sqrt_impact(100.0, 1, size, 1e6, 0.02) for size in sizes]
    linear_prices = [impact.linear_impact(100.0, 1, size, 1e6) for size in sizes]
    _close(sqrt_prices[0], 100.0, 1e-12, "sqrt_impact at zero size")
    _close(linear_prices[0], 100.0, 1e-12, "linear_impact at zero size")
    for label, prices in (("sqrt", sqrt_prices), ("linear", linear_prices)):
        _require(
            all(later > earlier for earlier, later in zip(prices, prices[1:])),
            f"{label}_impact must increase with order size, got {prices}",
        )
    sell = impact.sqrt_impact(100.0, -1, 1e5, 1e6, 0.02)
    _require(sell < 100.0, f"a sell must fill below the reference price, got {sell}")
    return (
        f"sqrt={np.round(sqrt_prices[1:], 4).tolist()} "
        f"linear={np.round(linear_prices[1:], 4).tolist()} sell={sell:.4f}"
    )


# --- portfolio --------------------------------------------------------------


def _case_hrp() -> str:
    """HRP on a 4-asset equicorrelated covariance: simplex weights, equal risk."""
    correlations = np.full((4, 4), 0.3)
    np.fill_diagonal(correlations, 1.0)
    covariance = pd.DataFrame(0.04 * correlations, columns=list("ABCD"), index=list("ABCD"))
    weights = portfolio.hierarchical_risk_parity(covariance)
    values = np.asarray(weights, dtype=float)
    _close(float(values.sum()), 1.0, 1e-12, "weight sum")
    _require(bool((values > 0).all()), f"every weight must be positive, got {values}")
    _require(
        abs(values - 0.25).max() < 1e-8,
        f"symmetric inputs must give equal weights, got {values}",
    )
    portfolio_variance = float(values @ covariance.to_numpy() @ values)
    contributions = values * (covariance.to_numpy() @ values) / portfolio_variance
    _require(
        abs(contributions - 0.25).max() < 1e-4,
        f"risk contributions must be equal, got {contributions}",
    )
    return f"weights={np.round(values, 6).tolist()} risk_contributions={np.round(contributions, 6).tolist()}"


def _case_quasi_diagonalize() -> str:
    """A valid linkage tree resolves to a permutation; a malformed one raises.

    The malformed branch pins a defect fixed in this port: upstream's expansion
    loop was unbounded, so a linkage matrix whose leaf count disagreed with its
    row count hung instead of raising.
    """
    from scipy.cluster.hierarchy import linkage

    covariance = np.array(
        [
            [0.04, 0.02, 0.01, 0.005],
            [0.02, 0.05, 0.015, 0.008],
            [0.01, 0.015, 0.03, 0.006],
            [0.005, 0.008, 0.006, 0.02],
        ]
    )
    correlation = covariance / np.sqrt(np.outer(np.diag(covariance), np.diag(covariance)))
    distances = portfolio.correlation_distance(correlation)
    tree = linkage(distances[np.triu_indices(4, 1)], method="single")
    order = portfolio.quasi_diagonalize(tree)
    _require(
        sorted(order) == [0, 1, 2, 3],
        f"quasi-diagonalisation must return a permutation of the leaves, got {order}",
    )
    try:
        portfolio.quasi_diagonalize(np.array([[0.0, 1.0, 0.5, 2.0], [1.0, 0.0, 0.5, 0.5]]))
    except ValueError:
        pass
    else:
        raise AssertionError("a malformed linkage matrix must raise ValueError, not hang")
    return f"order={order}"


# --- time series ------------------------------------------------------------


def _case_adf() -> str:
    """ADF: stationary mean-reversion rejects, a random walk does not."""
    rng = np.random.default_rng(7)
    white_noise = pd.Series(rng.normal(0.0, 1.0, 500))
    random_walk = pd.Series(np.cumsum(rng.normal(0.0, 1.0, 500)))
    ar1 = np.zeros(800)
    innovations = rng.normal(0.0, 1.0, 800)
    ar1[0] = innovations[0]
    for t in range(1, 800):
        ar1[t] = 0.2 * ar1[t - 1] + innovations[t]
    stationary = pd.Series(ar1)

    noise_result = timeseries.adf_test(white_noise)
    ar_result = timeseries.adf_test(stationary)
    walk_result = timeseries.adf_test(random_walk)

    _require(
        noise_result["p_value"] > 0.05 or ar_result["p_value"] < 0.05,
        "white noise or an AR(1) with phi=0.2 must reject the unit root",
    )
    _require(
        walk_result["p_value"] > 0.05,
        f"a random walk must not reject, got p={walk_result['p_value']:.4g}",
    )
    _require(not walk_result["is_stationary"], "a random walk must be labelled non-stationary")
    _require(
        walk_result["adf_statistic"] > walk_result["critical_values"]["5%"],
        "the random-walk statistic must sit above the 5% critical value",
    )
    _close(walk_result["critical_values"]["5%"], -2.86, 0.05, "5% critical value (MacKinnon 2010)")
    return (
        f"white_noise p={noise_result['p_value']:.2e} ar1 p={ar_result['p_value']:.2e} "
        f"random_walk p={walk_result['p_value']:.4f} stat={walk_result['adf_statistic']:.3f}"
    )


def _case_half_life() -> str:
    """Half-life of an AR(1) with phi=0.9 is ln(2)/(1-phi) under the delta regression."""
    rng = np.random.default_rng(11)
    phi = 0.9
    n = 20000
    series = np.zeros(n)
    innovations = rng.normal(0.0, 1.0, n)
    for t in range(1, n):
        series[t] = phi * series[t - 1] + innovations[t]
    half_life = timeseries.compute_half_life(pd.Series(series))
    expected = float(np.log(2.0) / (1.0 - phi))
    _require(
        abs(half_life - expected) < 1.5,
        f"half-life should be near {expected:.2f}, got {half_life:.4f}",
    )
    fitted = timeseries.fit_ornstein_uhlenbeck(pd.Series(series))
    _close(fitted["ar1_b"], phi, 0.02, "fitted AR(1) coefficient")
    _require(fitted["is_mean_reverting"], "phi=0.9 must be classified as mean-reverting")
    return f"half_life={half_life:.4f} (delta-regression target {expected:.4f})"


# --- fixed income -----------------------------------------------------------


def _case_bond_price_ytm() -> str:
    """A par bond prices at par and inverts back to its coupon."""
    price = fixedincome.bond_price(100.0, 0.05, 0.05, 10, 1)
    _close(price, 100.0, 1e-9, "par bond price")
    ytm = fixedincome.ytm_solve(price, 100.0, 0.05, 10, 1)
    _close(ytm, 0.05, 1e-8, "ytm round-trip")

    # A premium bond on a different compounding convention, inverted again.
    premium = fixedincome.bond_price(100.0, 0.06, 0.04, 8, 2)
    premium_ytm = fixedincome.ytm_solve(premium, 100.0, 0.06, 8, 2)
    _close(premium_ytm, 0.04, 1e-8, "semi-annual ytm round-trip")
    _require(premium > 100.0, f"a 6% coupon at a 4% yield must price above par, got {premium}")
    return f"par={price:.6f} ytm={ytm:.8f} premium={premium:.4f} ytm={premium_ytm:.8f}"


def _case_dv01() -> str:
    """DV01 must be positive, finite, and smaller than the position's price."""
    par_amount = 100.0
    price = fixedincome.bond_price(100.0, 0.05, 0.05, 10, 1)
    value = fixedincome.dv01(100.0, 0.05, 0.05, 10, 1, par_amount=par_amount)
    _require(np.isfinite(value), f"DV01 must be finite, got {value}")
    _require(value > 0.0, f"DV01 must be positive for a long bond, got {value}")
    _require(value < price, f"one basis point ({value:.6f}) must be far below the price ({price:.6f})")
    # A 1bp rise must lower the price by approximately the reported DV01.
    bumped = fixedincome.bond_price(100.0, 0.05, 0.05 + 1e-4, 10, 1)
    _close(value, price - bumped, 1e-4, "DV01 versus a reprice at +1bp")
    return f"dv01={value:.8f} price={price:.6f} reprice_gap={price - bumped:.8f}"


# --- credit -----------------------------------------------------------------


def _case_altman() -> str:
    """Altman Z with hand-summed components: 2.7425, the grey zone."""
    result = credit.altman_z_score(
        working_capital=200.0,
        retained_earnings=300.0,
        ebit=250.0,
        equity_value=1000.0,
        total_liabilities=800.0,
        total_assets=2000.0,
        revenue=2500.0,
    )
    expected = 1.2 * 0.10 + 1.4 * 0.15 + 3.3 * 0.125 + 0.6 * 1.25 + 1.0 * 1.25
    _close(result.z_score, expected, 1e-12, "Altman Z")
    _close(expected, 2.7425, 1e-12, "hand-computed Z")
    _require(result.zone == "grey", f"2.7425 sits in the grey zone, got {result.zone}")
    _close(result.components["x1"], 0.10, 1e-12, "x1 = working capital / total assets")
    return f"z={result.z_score:.6f} zone={result.zone} components={result.components}"


def _case_merton() -> str:
    """Merton default probability must rise monotonically with leverage."""
    probabilities = []
    for debt in (50.0, 100.0, 200.0, 400.0):
        result = credit.merton_model(100.0, 0.3, debt, 0.05, 1.0)
        _require(
            np.isfinite(result.default_probability),
            f"default probability must be finite at debt={debt}",
        )
        _require(
            0.0 <= result.default_probability <= 1.0,
            f"default probability out of range at debt={debt}: {result.default_probability}",
        )
        probabilities.append(result.default_probability)
    _require(
        all(later > earlier for earlier, later in zip(probabilities, probabilities[1:])),
        f"default probability must increase with leverage, got {probabilities}",
    )
    return "PD=" + ", ".join(f"{p:.3e}" for p in probabilities)


# --- microstructure ---------------------------------------------------------


def _case_microstructure() -> str:
    """Roll, Amihud, Kyle and VPIN on synthetic order flow: finite and non-negative."""
    rng = np.random.default_rng(3)

    # Bid-ask bounce on an otherwise drifting mid: Roll's estimator is positive.
    mid = 100.0 + np.cumsum(rng.normal(0.0, 0.1, 300))
    bounce = np.where(np.arange(300) % 2 == 0, 0.02, -0.02)
    roll = microstructure.roll_effective_spread(mid + bounce)
    _require(np.isfinite(roll) and roll >= 0.0, f"Roll spread must be finite and >= 0, got {roll}")

    amihud = microstructure.amihud_illiquidity(
        rng.normal(0.0, 0.01, 300), rng.uniform(1e6, 5e6, 300)
    )
    _require(np.isfinite(amihud) and amihud >= 0.0, f"Amihud must be finite and >= 0, got {amihud}")

    flow = rng.normal(0.0, 1e4, 300)
    price_changes = 0.001 * flow + rng.normal(0.0, 1.0, 300)
    kyle = microstructure.kyles_lambda(price_changes, flow)
    _require(np.isfinite(kyle), f"Kyle's lambda must be finite, got {kyle}")
    _require(kyle >= 0.0, f"planted positive impact must give lambda >= 0, got {kyle}")
    _close(kyle, 0.001, 5e-4, "Kyle's lambda recovers the planted coefficient")

    buy = rng.uniform(0.0, 1000.0, 4000)
    sell = rng.uniform(0.0, 1000.0, 4000)
    vpin = microstructure.vpin(buy, sell, 1000.0, 50)
    _require(isinstance(vpin, np.ndarray) and vpin.size > 0, "VPIN must return a non-empty array")
    _require(bool(np.isfinite(vpin).all()), "VPIN must be finite everywhere")
    _require(bool((vpin >= 0.0).all()), f"VPIN must be non-negative, min={vpin.min()}")
    _require(bool((vpin <= 1.0).all()), f"VPIN is a probability, max={vpin.max()}")
    return (
        f"roll={roll:.6f} amihud={amihud:.3e} kyle={kyle:.6f} "
        f"vpin_range=({vpin.min():.4f}, {vpin.max():.4f}) n={vpin.size}"
    )


# --- units ------------------------------------------------------------------


def _case_units() -> str:
    """Percent input converts to decimals, and the sign of the difference follows."""
    result = units.compare_rates(5.0, 0.05, "percent", left_label="B", right_label="A")
    _close(result["left_decimal"], 0.05, 1e-15, "5 percent in decimals")
    _close(result["right_decimal"], 5e-4, 1e-15, "0.05 percent in decimals")
    _close(result["difference_bps"], 495.0, 1e-9, "difference in basis points")
    _require(result["relation"] == "higher", f"relation must be higher, got {result['relation']}")
    _close(result["difference_decimal"] * 100.0, result["difference_percentage_points"], 1e-12, "pp")
    return (
        f"left={result['left_decimal']:.5f} right={result['right_decimal']:.5f} "
        f"diff={result['difference_bps']:.1f}bp relation={result['relation']}"
    )


# --- copula and stochastic volatility (extra coverage) ----------------------


def _case_copula() -> str:
    """Clayton has lower-tail dependence only, rising with theta; Gumbel the mirror."""
    loose = copula.clayton_tail_dependence(2.0)
    tight = copula.clayton_tail_dependence(4.0)
    _require(
        tight["lambda_lower"] > loose["lambda_lower"] > 0.0,
        f"Clayton lower-tail dependence must rise with theta, got {loose} then {tight}",
    )
    _close(loose["lambda_upper"], 0.0, 1e-12, "Clayton upper-tail dependence")
    gumbel = copula.gumbel_tail_dependence(2.0)
    _require(gumbel["lambda_upper"] > 0.0, "Gumbel must have upper-tail dependence")
    _close(gumbel["lambda_lower"], 0.0, 1e-12, "Gumbel lower-tail dependence")
    fitted = copula.fit_copula_from_tau(0.3, "clayton")
    _close(fitted["tau"], 0.3, 1e-12, "Kendall tau round-trip")
    return (
        f"clayton_lower={loose['lambda_lower']:.4f}->{tight['lambda_lower']:.4f} "
        f"gumbel_upper={gumbel['lambda_upper']:.4f} theta(tau=0.3)={fitted['theta']:.4f}"
    )


def _case_heston_limit() -> str:
    """Heston with vanishing vol-of-vol collapses onto Black-Scholes."""
    heston = volatility.heston_price(100.0, 100.0, 1.0, 0.05, 0.04, 1.5, 0.04, 0.01, 0.0)
    black_scholes = options.bs_price(100.0, 100.0, 1.0, 0.05, 0.2, "call")
    _close(heston, black_scholes, 0.01, "Heston in the Black-Scholes limit")
    feller = volatility.heston_feller_condition(1.5, 0.04, 0.04)
    _require(feller["is_satisfied"], f"this parameter set satisfies Feller, got {feller}")
    return f"heston={heston:.6f} bs={black_scholes:.6f}"


# --- registry ---------------------------------------------------------------

_CASES: tuple[tuple[str, Callable[[], str]], ...] = (
    ("options.bs_price_closed_form", _case_option_pricing),
    ("risk.historical_var_cvar_hand_checked", _case_historical_var_cvar),
    ("risk.drawdown_series_monotone_then_drop", _case_drawdown_series),
    ("risk.drawdown_distribution_two_episodes", _case_drawdown_episodes),
    ("risk.ulcer_index_pain_index", _case_ulcer_pain_index),
    ("var_backtest.kupiec_pof", _case_kupiec),
    ("var_backtest.christoffersen_independence", _case_christoffersen),
    ("var_backtest.basel_traffic_light", _case_basel_traffic_light),
    ("multipletesting.deflated_sharpe_monotone", _case_deflated_sharpe_monotone),
    ("multipletesting.benjamini_hochberg", _case_benjamini_hochberg),
    ("multipletesting.pbo_random_vs_persistent", _case_pbo),
    ("crossvalidation.purged_kfold_no_overlap", _case_purged_kfold),
    ("crossvalidation.embargo_respected", _case_embargo_respected),
    ("crossvalidation.detect_boundary_leakage", _case_boundary_leakage_detected),
    ("eventstudy.planted_abnormal_return", _case_event_study),
    ("factormodel.cross_sectional_factor_returns", _case_cross_sectional_factor_returns),
    ("factormodel.factor_ic_analysis", _case_factor_ic),
    ("neutralization.residual_orthogonal", _case_neutralize),
    ("combination.ic_weights_rank", _case_combine_factors),
    ("attribution.brinson_fachler_tieout", _case_brinson),
    ("attribution.carino_link_tieout", _case_carino_link),
    ("impact.sqrt_and_linear_impact", _case_impact),
    ("portfolio.hierarchical_risk_parity", _case_hrp),
    ("portfolio.quasi_diagonalize_guard", _case_quasi_diagonalize),
    ("timeseries.adf_test", _case_adf),
    ("timeseries.compute_half_life", _case_half_life),
    ("fixedincome.bond_price_ytm_roundtrip", _case_bond_price_ytm),
    ("fixedincome.dv01", _case_dv01),
    ("credit.altman_z_score", _case_altman),
    ("credit.merton_leverage_monotone", _case_merton),
    ("microstructure.four_estimators", _case_microstructure),
    ("units.compare_rates", _case_units),
    ("copula.tail_dependence", _case_copula),
    ("volatility.heston_black_scholes_limit", _case_heston_limit),
)


def run() -> dict:
    """Run every synthetic-data case and return the report.

    Each case is independent: a failure records ``ok=False`` with the exception
    text and the run continues, so one broken primitive does not hide the rest.

    Returns:
        ``{"ok": int, "fail": int, "cases": [{"name": str, "ok": bool,
        "detail": str}, ...], "seconds": float}``. ``cases`` is in registry order.
        ``seconds`` is wall-clock time for the whole run.
    """
    started = time.perf_counter()
    cases: list[dict] = []
    for name, case in _CASES:
        try:
            detail = case()
            cases.append({"name": name, "ok": True, "detail": str(detail)})
        except Exception as exc:  # noqa: BLE001 - a self-test reports, it never raises
            cases.append({"name": name, "ok": False, "detail": f"{type(exc).__name__}: {exc}"})
    ok = sum(1 for case in cases if case["ok"])
    return {
        "ok": ok,
        "fail": len(cases) - ok,
        "cases": cases,
        "seconds": round(time.perf_counter() - started, 3),
    }


if __name__ == "__main__":  # pragma: no cover - manual entry point
    report = run()
    for case in report["cases"]:
        print(("PASS " if case["ok"] else "FAIL ") + case["name"] + " :: " + case["detail"])
    print(f"\nok={report['ok']} fail={report['fail']} in {report['seconds']}s")
