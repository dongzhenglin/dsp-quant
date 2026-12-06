"""Time-series and statistical tests for quantitative research.

Promoted verbatim-in-behaviour from the ``quant-statistics`` skill, where these
eleven routines existed only as markdown the LLM retyped on every run. One
implementation, pinned by tests, is now importable::

    from quantlab.core.timeseries import adf_test, cointegration_test

Optional dependencies, and why most of them are gone
----------------------------------------------------
Neither ``statsmodels`` nor ``arch`` is installed in the production quant
environment (only ``numpy``, ``pandas``, ``scipy``, ``scikit-learn`` are), so
this module was re-based on numpy/scipy wherever the statistical definition
allowed it. **Importing this module never fails, and no function silently
returns a fake number.**

Implemented directly with numpy/scipy -- no optional backend needed:

  * :func:`adf_test` -- OLS ADF with a constant, AIC lag selection, and
    MacKinnon (1994/2010) response-surface p-values and critical values.
  * :func:`cointegration_test` -- Engle-Granger two-step, MacKinnon
    cointegration (N = 2) tables.
  * :func:`compute_half_life`, :func:`fit_ornstein_uhlenbeck`,
    :func:`find_hedge_ratio` -- two-column OLS.
  * :func:`granger_test` -- SSR F-test.
  * :func:`heteroscedasticity_test`, :func:`autocorrelation_test`,
    :func:`vif_test` -- auxiliary-regression LM tests.
  * :func:`bootstrap_statistic`, :func:`bootstrap_sharpe` -- pure numpy.

Still genuinely dependent on an absent backend.  These keep their upstream
signature and raise :class:`RuntimeError` -- ``"需要 <package>：pip install
<package>"`` -- **only when called**, never at import:

  * ``arch`` -- :func:`fit_garch` (GARCH(1,1) MLE).
  * ``statsmodels`` -- :func:`fit_markov_regime` (Hamilton filter + EM for a
    Markov-switching regression; re-implementing the MLE here would change the
    estimator, so it is refused rather than approximated).

Related, deliberately not merged
--------------------------------
``backtest.validation.bootstrap_sharpe_ci`` also bootstraps a Sharpe ratio, but
it consumes an *equity curve* (it calls ``pct_change`` itself) and returns
backtest-report keys (``observed_sharpe``/``prob_positive``). :func:`bootstrap_sharpe`
here consumes a *return series* and returns the generic bootstrap envelope. They
are different call contracts; neither wraps the other.
"""
# 移植自 HKUDS/Vibe-Trading (MIT) — agent/src/quantlib/timeseries.py @ 2026-12-06

from __future__ import annotations

import contextlib
import importlib
import io
from typing import Any, Callable

import numpy as np
import pandas as pd
from scipy.stats import chi2, f, norm

__all__ = [
    "adf_test",
    "cointegration_test",
    "find_hedge_ratio",
    "compute_half_life",
    "fit_ornstein_uhlenbeck",
    "granger_test",
    "fit_garch",
    "fit_markov_regime",
    "heteroscedasticity_test",
    "autocorrelation_test",
    "vif_test",
    "bootstrap_statistic",
    "bootstrap_sharpe",
]

# Durbin-Watson conventional reading points. A DW of 2 means no first-order
# autocorrelation; these are the textbook bands either side of it.
_DW_POSITIVE_BELOW = 1.5
_DW_NEGATIVE_ABOVE = 2.5


# --- numeric core -----------------------------------------------------------
# Everything in this section is plain numpy/scipy.  It exists because the
# production venv has no statsmodels/arch (see the module docstring): the
# routines that only ever needed an OLS fit are implemented here directly, so
# they run without an optional dependency instead of raising.


def _ols(endog: Any, exog_with_const: Any) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Least-squares fit returning ``(coefficients, residuals, (X'X)^-1)``.

    A pseudo-inverse is used rather than a plain inverse so a collinear design
    (a constant column passed in twice, a flat regressor) yields the
    minimum-norm coefficient vector instead of a ``LinAlgError``.  For a
    full-rank design the two agree bit for bit in the fitted values.

    Args:
        endog: Dependent variable, shape ``(n,)``.
        exog_with_const: Design matrix of shape ``(n, k)``.

    Returns:
        ``(beta, resid, xtx_inv)`` -- coefficients ``(k,)``, residuals ``(n,)``
        and the ``(k, k)`` covariance scale factor, intercept first.
    """
    y = np.asarray(endog, dtype=float).ravel()
    X = np.asarray(exog_with_const, dtype=float)
    if X.ndim == 1:
        X = X[:, None]
    xtx_inv = np.linalg.pinv(X.T @ X)
    beta = xtx_inv @ (X.T @ y)
    resid = y - X @ beta
    return beta, resid, xtx_inv


def _with_const(column: np.ndarray) -> np.ndarray:
    """Return ``[1, column]`` as a 2-D design matrix."""
    values = np.asarray(column, dtype=float).ravel()
    return np.column_stack([np.ones(values.size), values])


def _require(module_path: str, package: str, feature: str) -> Any:
    """Import an optional backend module or raise an actionable RuntimeError.

    The import happens here, never at module import time, so a missing optional
    backend can never break ``import quantlab.core.timeseries``.

    Args:
        module_path: Dotted module to import, e.g. ``"statsmodels.tsa.stattools"``.
        package: Distribution name the user must install, e.g. ``"statsmodels"``.
        feature: Human-readable name of the calling feature, used in the message.

    Returns:
        The imported module object.

    Raises:
        RuntimeError: If the module is unavailable. The message starts with the
            exact Chinese install hint ``需要 <package>：pip install <package>``
            and names the calling feature, so the failure is actionable and
            never silent.
    """
    try:
        return importlib.import_module(module_path)
    except ImportError as exc:  # pragma: no cover - exercised via monkeypatch
        raise RuntimeError(
            f"需要 {package}：pip install {package}"
            f"（{feature} 依赖 {module_path}，当前环境未安装；其余函数不受影响）"
        ) from exc


# --- MacKinnon (1994/2010) response surfaces --------------------------------
# Coefficients are quoted verbatim from MacKinnon (1994) tables 1/5/6 (p-value
# surfaces) and MacKinnon (2010) table 1 (finite-sample critical values), as
# published in the statsmodels `adfvalues` module.  They are printed here rather
# than imported so that no optional dependency is needed to evaluate them.

# Left-tail / right-tail switch points of the tau distribution, by lag-adjusted
# N-1 index (N = 1 for the plain ADF test, N > 1 for cointegration).
_TAU_STAR = {
    "nc": [-1.04, -1.53, -2.68, -3.09, -3.07, -3.77],
    "c": [-1.61, -2.62, -3.13, -3.47, -3.78, -3.93],
}
_TAU_MIN = {
    "nc": [-19.04, -19.62, -21.21, -23.25, -21.63, -25.74],
    "c": [-18.83, -18.86, -23.48, -28.07, -25.96, -23.27],
}
_TAU_MAX = {
    "nc": [np.inf, 1.51, 0.86, 0.88, 1.05, 1.24],
    "c": [2.74, 0.92, 0.55, 0.61, 0.79, 1.0],
}

_SCALE_SMALL = np.array([1.0, 1.0, 1e-2])
_SCALE_LARGE = np.array([1.0, 1e-1, 1e-1, 1e-2])

# p in ~[.005, .150]: p = norm.cdf(d0 + d1*stat + d2*stat^2)
_TAU_SMALLP = {
    "nc": np.array(
        [
            [0.6344, 1.2378, 3.2496],
            [1.9129, 1.3857, 3.5322],
            [2.7648, 1.4502, 3.4186],
            [3.4336, 1.4835, 3.19],
            [4.0999, 1.5533, 3.59],
            [4.5388, 1.5344, 2.9807],
        ]
    )
    * _SCALE_SMALL,
    "c": np.array(
        [
            [2.1659, 1.4412, 3.8269],
            [2.92, 1.5012, 3.9796],
            [3.4699, 1.4856, 3.164],
            [3.9673, 1.4777, 2.6315],
            [4.5509, 1.5338, 2.9545],
            [5.1399, 1.6036, 3.4445],
        ]
    )
    * _SCALE_SMALL,
}
# p in ~[.150, .985]: p = norm.cdf(d0 + d1*stat + d2*stat^2 + d3*stat^3)
_TAU_LARGEP = {
    "nc": np.array(
        [
            [0.4797, 9.3557, -0.6999, 3.3066],
            [1.5578, 8.558, -2.083, -3.3549],
            [2.2268, 6.8093, -3.2362, -5.4448],
            [2.7654, 6.4502, -3.0811, -4.4946],
            [3.2684, 6.8051, -2.6778, -3.4972],
            [3.7268, 7.167, -2.3648, -2.8288],
        ]
    )
    * _SCALE_LARGE,
    "c": np.array(
        [
            [1.7339, 9.3202, -1.2745, -1.0368],
            [2.1945, 6.4695, -2.9198, -4.2377],
            [2.5893, 4.5168, -3.6529, -5.0074],
            [3.0387, 4.5452, -3.3666, -4.1921],
            [3.5049, 5.2098, -2.9158, -3.3468],
            [3.9489, 5.8933, -2.5359, -2.721],
        ]
    )
    * _SCALE_LARGE,
}

# MacKinnon (2010) table 1: tau_<regression>_2010[N-1] rows are the 1%/5%/10%
# critical values as [c0, c1, c2, c3] with crit = c0 + c1/T + c2/T^2 + c3/T^3.
# Only the two cases this module actually reports are carried: N = 1 for the
# ADF test, N = 1..12 for a constant-included cointegrating regression.
_TAU_C_2010 = np.array(
    [
        [[-3.43035, -6.5393, -16.786, -79.433], [-2.86154, -2.8903, -4.234, -40.040], [-2.56677, -1.5384, -2.809, 0.0]],
        [[-3.89644, -10.9519, -33.527, 0.0], [-3.33613, -6.1101, -6.823, 0.0], [-3.04445, -4.2412, -2.720, 0.0]],
        [[-4.29374, -14.4354, -33.195, 47.433], [-3.74066, -8.5632, -10.852, 27.982], [-3.45218, -6.2143, -3.718, 0.0]],
        [[-4.64332, -18.1031, -37.972, 0.0], [-4.09600, -11.2349, -11.175, 0.0], [-3.81020, -8.3931, -4.137, 0.0]],
        [[-4.95756, -21.8883, -45.142, 0.0], [-4.41519, -14.0405, -12.575, 0.0], [-4.13157, -10.7417, -3.784, 0.0]],
        [[-5.24568, -25.6688, -57.737, 88.639], [-4.70693, -16.9178, -17.492, 60.007], [-4.42501, -13.1875, -5.104, 27.877]],
        [[-5.51233, -29.5760, -69.398, 164.295], [-4.97684, -19.9021, -22.045, 110.761], [-4.69648, -15.7315, -5.104, 27.877]],
        [[-5.76202, -33.5258, -82.189, 256.289], [-5.22924, -23.0023, -24.646, 144.479], [-4.95007, -18.3959, -7.344, 94.872]],
        [[-5.99742, -37.6572, -87.365, 248.316], [-5.46697, -26.2057, -26.627, 176.382], [-5.18897, -21.1377, -9.484, 172.704]],
        [[-6.22103, -41.7154, -102.680, 389.33], [-5.69244, -29.4521, -30.994, 251.016], [-5.41533, -24.0006, -7.514, 163.049]],
        [[-6.43377, -46.0084, -106.809, 352.752], [-5.90714, -32.8336, -30.275, 249.994], [-5.63086, -26.9693, -4.083, 151.427]],
        [[-6.63790, -50.2095, -124.156, 579.622], [-6.11279, -36.2681, -32.505, 314.802], [-5.83724, -29.9864, -2.686, 184.116]],
    ]
)
_TAU_NC_2010 = np.array(
    [
        [[-2.56574, -2.2358, -3.627, 0.0], [-1.94100, -0.2686, -3.365, 31.223], [-1.61682, 0.2656, -2.714, 25.364]],
    ]
)
_MACKINNON_TABLES = {"c": _TAU_C_2010, "nc": _TAU_NC_2010}


def _mackinnon_p(teststat: float, regression: str = "c", N: int = 1) -> float:
    """MacKinnon (1994) response-surface p-value for a tau statistic.

    Args:
        teststat: The ``t``-ratio on the level (or lagged-residual) coefficient.
        regression: ``"c"`` (constant, no trend) or ``"nc"`` (no constant).
        N: Number of I(1) series; 1 for the ADF test, 2 for a bivariate
            Engle-Granger cointegration test.

    Returns:
        The one-sided left-tail p-value, clipped to ``[0, 1]``.
    """
    if regression not in _MACKINNON_TABLES:
        raise ValueError(f"regression must be 'c' or 'nc', got {regression!r}")
    index = N - 1
    if not 0 <= index < len(_TAU_STAR[regression]):
        raise ValueError(f"N must be between 1 and {len(_TAU_STAR[regression])}, got {N}")

    if teststat > _TAU_MAX[regression][index]:
        return 1.0
    if teststat < _TAU_MIN[regression][index]:
        return 0.0
    table = _TAU_SMALLP if teststat <= _TAU_STAR[regression][index] else _TAU_LARGEP
    coefficients = table[regression][index]
    # polyval wants highest power first, hence the reversal.
    fitted = float(np.polyval(coefficients[::-1], teststat))
    return float(np.clip(norm.cdf(fitted), 0.0, 1.0))


def _mackinnon_critical(regression: str = "c", N: int = 1, nobs: float = np.inf) -> dict[str, float]:
    """MacKinnon (2010) finite-sample critical values for tau.

    Args:
        regression: ``"c"`` (constant, no trend) or ``"nc"`` (no constant).
        N: Number of I(1) series (1 for the ADF test).
        nobs: Effective sample size. ``inf`` returns the asymptotic values.

    Returns:
        Dict mapping ``'1%'``/``'5%'``/``'10%'`` to critical values.
    """
    table = _MACKINNON_TABLES[regression]
    index = N - 1
    if not 0 <= index < table.shape[0]:
        raise ValueError(f"N must be between 1 and {table.shape[0]}, got {N}")
    levels = ("1%", "5%", "10%")
    if not np.isfinite(nobs):
        return {level: float(table[index, j, 0]) for j, level in enumerate(levels)}
    return {
        level: float(np.polyval(table[index, j, ::-1], 1.0 / float(nobs)))
        for j, level in enumerate(levels)
    }


# --- ADF regression ---------------------------------------------------------
#: Default maximum lag order: statsmodels' ``ceil(12 * (n/100) ** 0.25)`` rule,
#: capped at ``n // 2 - 1`` so the regression keeps at least one free degree of
#: freedom per parameter.
_ADF_LAG_FACTOR = 12.0


def _adf_maxlag(nobs: int) -> int:
    """Return the default maximum ADF lag order for ``nobs`` observations."""
    if nobs < 4:
        return 0
    return int(min(np.ceil(_ADF_LAG_FACTOR * (nobs / 100.0) ** 0.25), nobs // 2 - 1))


def _adf_regression(y: np.ndarray, lags: int, regression: str) -> dict[str, Any]:
    """Fit one ADF regression at a fixed lag order.

    The regression is ``Δy_t = a + ρ·y_{t-1} + Σ γ_i·Δy_{t-i} + ε_t`` for
    ``i = 1..lags``; ``regression="c"`` includes ``a``, ``"n"`` omits it.

    Args:
        y: Level series (already free of NaN), shape ``(T,)``.
        lags: Number of lagged differences to include.
        regression: ``"c"`` (constant) or ``"n"`` (no constant).

    Returns:
        Dict with ``tstat``, ``nobs``, ``ssr``, ``nparams``, ``aic``, ``bic``.
    """
    dy = np.diff(y)
    rows = np.arange(lags, dy.size)  # dy index used as the left-hand side
    endog = dy[rows]
    columns = []
    if regression == "c":
        columns.append(np.ones(rows.size))
    elif regression == "ct":
        columns.append(np.ones(rows.size))
        columns.append(rows.astype(float) + 1.0)
    elif regression != "n":
        raise ValueError(f"regression must be 'c', 'ct' or 'n', got {regression!r}")
    columns.append(y[rows])
    level_column = len(columns) - 1
    for lag in range(1, lags + 1):
        columns.append(dy[rows - lag])
    design = np.column_stack(columns)

    beta, resid, xtx_inv = _ols(endog, design)
    n = endog.size
    k = design.shape[1]
    dof = max(n - k, 1)
    ssr = float(resid @ resid)
    sigma_squared = ssr / dof
    variance = sigma_squared * xtx_inv[level_column, level_column]
    tstat = float(beta[level_column] / np.sqrt(variance)) if variance > 0 else float("nan")
    log_likelihood = -0.5 * n * (np.log(2.0 * np.pi) + np.log(max(ssr, 1e-300) / n) + 1.0)
    return {
        "tstat": tstat,
        "nobs": n,
        "ssr": ssr,
        "nparams": k,
        "aic": float(-2.0 * log_likelihood + 2.0 * k),
        "bic": float(-2.0 * log_likelihood + np.log(n) * k),
    }


def _adf_core(y: np.ndarray, regression: str = "c", maxlag: int | None = None, autolag: str = "AIC") -> dict[str, Any]:
    """Run the ADF regression with AIC/BIC lag selection or a fixed lag.

    Args:
        y: Level series, NaN-free, shape ``(T,)``.
        regression: ``"c"``, ``"ct"`` or ``"n"``.
        maxlag: Highest lag order searched (default: the statsmodels rule).
        autolag: ``"AIC"``, ``"BIC"`` or ``None`` to keep ``maxlag`` fixed.

    Returns:
        Dict with ``tstat``, ``lags_used``, ``nobs``, ``icbest``.
    """
    if y.size < 4:
        raise ValueError(f"ADF needs at least 4 observations, got {y.size}")
    if autolag is None:
        chosen = 0 if maxlag is None else int(maxlag)
        fit = _adf_regression(y, chosen, regression)
        return {"tstat": fit["tstat"], "lags_used": chosen, "nobs": fit["nobs"], "icbest": float("nan")}

    key = autolag.lower()
    if key not in ("aic", "bic"):
        raise ValueError(f"autolag must be 'AIC', 'BIC' or None, got {autolag!r}")
    highest = _adf_maxlag(y.size) if maxlag is None else int(maxlag)
    highest = max(highest, 0)

    best: dict[str, Any] | None = None
    for lag in range(highest + 1):
        fit = _adf_regression(y, lag, regression)
        if not np.isfinite(fit["tstat"]):
            continue
        if best is None or fit[key] < best[key]:
            best = {**fit, "lags_used": lag}
            best["icbest"] = fit[key]
    if best is None:
        raise ValueError("ADF regression is singular at every lag order; the series is degenerate")
    return best


def adf_test(series: pd.Series, significance: float = 0.05) -> dict:
    """Augmented Dickey-Fuller unit-root (stationarity) test.

    H0 = a unit root exists (non-stationary); H1 = stationary. Regressing
    non-stationary series on each other produces spurious regression, so this is
    the gate before any level-on-level model.

    **Implementation note.** This is a numpy/scipy OLS implementation, not a
    ``statsmodels`` wrapper -- ``statsmodels`` is not installed in the production
    environment. The regression is the textbook ADF with a constant and no
    deterministic trend (``regression="c"``)::

        Δy_t = a + ρ·y_{t-1} + Σ_{i=1..p} γ_i·Δy_{t-i} + ε_t

    and the reported statistic is the ``t``-ratio on ``ρ``. **Lag rule**: the
    lag order ``p`` is selected by AIC over ``p = 0..p_max`` where
    ``p_max = ceil(12·(n/100)^0.25)`` capped at ``n//2 - 1`` -- the same rule
    ``statsmodels.adfuller(autolag="AIC")`` uses. The p-value and the critical
    values come from MacKinnon's response surfaces (1994 tables 1/5/6 for the
    p-value; MacKinnon 2010 table 1 for the finite-sample critical values), so
    the numbers are directly comparable to ``statsmodels``/``R`` output rather
    than being an approximation invented here.

    Args:
        series: Time series to test. NaNs are dropped.
        significance: Significance level for the ``is_stationary`` verdict.

    Returns:
        Dict with keys ``adf_statistic`` (float), ``p_value`` (float),
        ``lags_used`` (int), ``is_stationary`` (bool) and ``critical_values``
        (dict mapping ``'1%'``/``'5%'``/``'10%'`` to floats).

    Raises:
        ValueError: If fewer than 4 non-NaN observations remain, or the
            regression is singular at every lag order.
    """
    clean = pd.Series(series, dtype=float).dropna()
    if len(clean) < 4:
        raise ValueError(f"adf_test needs at least 4 non-NaN observations, got {len(clean)}")

    fit = _adf_core(clean.to_numpy(dtype=float), regression="c", maxlag=None, autolag="AIC")
    p_value = _mackinnon_p(fit["tstat"], regression="c", N=1)
    return {
        "adf_statistic": float(fit["tstat"]),
        "p_value": float(p_value),
        "lags_used": int(fit["lags_used"]),
        "is_stationary": bool(p_value < significance),
        "critical_values": _mackinnon_critical("c", N=1, nobs=fit["nobs"]),
    }


def cointegration_test(y: pd.Series, x: pd.Series, significance: float = 0.05) -> dict:
    """Engle-Granger two-step cointegration test.

    H0 = no cointegrating relationship. Two individually non-stationary series
    are cointegrated when some linear combination of them is stationary, which
    is the statistical premise of pair trading.

    **Implementation note.** numpy/scipy, matching ``statsmodels.coint`` with
    ``trend="c"``: step 1 regresses ``y`` on ``[1, x]`` by OLS, step 2 runs the
    ADF regression on the residual with **no** constant and AIC lag selection,
    and the resulting tau is referred to MacKinnon's *cointegration* tables
    (``N = 2``) -- not the plain ADF ones, whose critical values are far too
    lenient for a residual series.

    Args:
        y: First price series.
        x: Second price series, same length as ``y``.
        significance: Significance level for the ``is_cointegrated`` verdict.

    Returns:
        Dict with keys ``test_statistic`` (float), ``p_value`` (float),
        ``is_cointegrated`` (bool), ``hedge_ratio`` (float, the step-1 slope) and
        ``critical_values`` (dict mapping ``'1%'``/``'5%'``/``'10%'`` to floats).

    Raises:
        ValueError: If the two series differ in length, carry different
            indices, or leave fewer than 4 aligned observations. Two
            same-length series with different indices would otherwise be joined
            *positionally* and could report a spurious cointegration, so the
            mismatch is refused rather than guessed -- the same contract
            :func:`find_hedge_ratio` enforces, since the pair workflow runs both
            on the same two legs.
    """
    y_ser = pd.Series(y, dtype=float)
    x_ser = pd.Series(x, dtype=float)
    if len(y_ser) != len(x_ser):
        raise ValueError(f"cointegration_test needs equal-length series, got {len(y_ser)} and {len(x_ser)}")
    if not y_ser.index.equals(x_ser.index):
        raise ValueError("cointegration_test needs y and x sharing one index")

    frame = pd.concat({"y": y_ser, "x": x_ser}, axis=1).dropna()
    if len(frame) < 5:
        raise ValueError(f"cointegration_test needs at least 5 aligned observations, got {len(frame)}")

    beta, resid, _ = _ols(frame["y"].to_numpy(dtype=float), _with_const(frame["x"].to_numpy(dtype=float)))
    fit = _adf_core(resid, regression="n", maxlag=None, autolag="AIC")
    p_value = _mackinnon_p(fit["tstat"], regression="c", N=2)
    return {
        "test_statistic": float(fit["tstat"]),
        "p_value": float(p_value),
        "is_cointegrated": bool(p_value < significance),
        "hedge_ratio": float(beta[1]),
        "critical_values": _mackinnon_critical("c", N=2, nobs=max(fit["nobs"], 2)),
    }


def compute_half_life(spread: pd.Series) -> float:
    """Estimate mean-reversion half-life of a spread by delta regression.

    Regresses ``ΔS_t`` on ``S_{t-1}`` (Ornstein-Uhlenbeck discretisation) and
    reports ``-ln(2) / b``, the time for a deviation to decay by half.

    The fit is a two-column OLS, so it needs no optional backend.

    Args:
        spread: Spread series, in observation order.

    Returns:
        Half-life in observation periods. Returns ``inf`` when the estimated
        reversion coefficient is non-negative, i.e. the series does not revert.

    Raises:
        ValueError: If fewer than 3 usable lag/delta pairs remain, or the spread
            never moves. A flat regressor is refused rather than fitted: the
            design would collapse to one effective column and the slope would be
            a numerical artefact of a singular system.
    """
    series = pd.Series(spread, dtype=float)
    lagged = series.shift(1)
    delta = series - lagged
    # Align on the index where BOTH the level and its delta exist; dropping each
    # side independently would silently mis-pair rows around interior NaNs.
    frame = pd.concat({"delta": delta, "lag": lagged}, axis=1).dropna()
    if len(frame) < 3:
        raise ValueError(f"compute_half_life needs at least 3 lag/delta pairs, got {len(frame)}")
    if frame["lag"].std(ddof=0) == 0:
        raise ValueError("compute_half_life needs a spread that varies; this one is constant")

    params, _, _ = _ols(frame["delta"].to_numpy(dtype=float), _with_const(frame["lag"].to_numpy(dtype=float)))
    reversion = float(params[1])
    if reversion >= 0:
        return float("inf")
    return float(-np.log(2) / reversion)


def fit_ornstein_uhlenbeck(series: pd.Series, dt: float = 1.0) -> dict:
    """Fit an Ornstein-Uhlenbeck (OU) mean-reverting process by exact discrete MLE.

    The continuous-time OU process is:
        dX_t = θ(μ - X_t)dt + σ dW_t

    Under discrete sampling with interval ``dt``, this maps to an exact AR(1) model:
        X_{t+1} = a + b X_t + ε_t,   ε_t ~ N(0, σ_ε^2)

    where:
        b = exp(-θ dt)  =>  θ = -ln(b) / dt
        a = μ(1 - b)    =>  μ = a / (1 - b)
        σ_ε^2 = σ^2 / (2θ) * (1 - exp(-2θ dt)) = σ^2 / (2θ) * (1 - b^2)
        σ = sqrt(2θ * σ_ε^2 / (1 - b^2))
        Half-life = ln(2) / θ
        Stationary Variance = σ^2 / (2θ) = σ_ε^2 / (1 - b^2)

    The discrete AR(1) step is a two-column OLS, so no optional backend is
    needed.

    Args:
        series: Spread or asset price/level time series.
        dt: Sampling time step in desired units (e.g. 1.0 for daily, 1/252 for annualised).
            Must be strictly positive.

    Returns:
        Dict with keys:
            * ``theta`` (float): Mean-reversion rate θ.
            * ``mu`` (float): Long-term equilibrium mean μ.
            * ``sigma`` (float): Continuous diffusion volatility σ.
            * ``half_life`` (float): Mean-reversion half-life (in time units).
            * ``stationary_variance`` (float): Long-run stationary variance.
            * ``stationary_std`` (float): Long-run stationary standard deviation.
            * ``ar1_a`` (float): Discrete AR(1) intercept a.
            * ``ar1_b`` (float): Discrete AR(1) slope b.
            * ``residual_std`` (float): Discrete error standard deviation σ_ε.
            * ``is_mean_reverting`` (bool): True if 0 < b < 1 (reverting).

    Raises:
        ValueError: If ``dt <= 0``, fewer than 3 valid lag pairs remain, or series is constant.
    """
    if dt <= 0:
        raise ValueError(f"dt must be strictly positive, got {dt}")

    s = pd.Series(series, dtype=float)
    if not np.isfinite(s.dropna().values).all():
        raise ValueError("series contains non-finite values")

    lagged = s.shift(1)
    frame = pd.concat({"curr": s, "lag": lagged}, axis=1).dropna()
    if len(frame) < 3:
        raise ValueError(f"fit_ornstein_uhlenbeck needs at least 3 lag pairs, got {len(frame)}")
    if frame["lag"].std(ddof=0) == 0:
        raise ValueError("fit_ornstein_uhlenbeck needs a series that varies; this one is constant")

    params, _, _ = _ols(frame["curr"].to_numpy(dtype=float), _with_const(frame["lag"].to_numpy(dtype=float)))
    a = float(params[0])
    b = float(params[1])

    residuals = frame["curr"] - (a + b * frame["lag"])
    n = len(frame)
    dof = max(1, n - 2)
    sigma_eps_sq = float(np.sum(residuals**2) / dof)
    sigma_eps = float(np.sqrt(sigma_eps_sq))

    if 0.0 < b < 1.0:
        theta = float(-np.log(b) / dt)
        mu = float(a / (1.0 - b))
        half_life = float(np.log(2.0) / theta)
        one_minus_b2 = float(1.0 - b**2)
        stat_var = float(sigma_eps_sq / one_minus_b2)
        stat_std = float(np.sqrt(stat_var))
        sigma = float(np.sqrt(2.0 * theta * stat_var))
        is_reverting = True
    else:
        theta = 0.0 if b >= 1.0 else float("nan")
        mu = float("nan") if b == 1.0 else float(a / (1.0 - b))
        half_life = float("inf")
        stat_var = float("inf")
        stat_std = float("inf")
        sigma = float("nan")
        is_reverting = False

    return {
        "theta": theta,
        "mu": mu,
        "sigma": sigma,
        "half_life": half_life,
        "stationary_variance": stat_var,
        "stationary_std": stat_std,
        "ar1_a": a,
        "ar1_b": b,
        "residual_std": sigma_eps,
        "is_mean_reverting": is_reverting,
    }


def find_hedge_ratio(y: pd.Series, x: pd.Series) -> dict:
    """Fit the pair-trading hedge ratio ``y = α + β·x + ε``.

    The tradeable spread is ``y - β·x``; its mean and standard deviation define
    the z-score used to enter and exit, and its half-life says how long a round
    trip should take.

    Args:
        y: Dependent price series.
        x: Independent (hedging) price series, same length as ``y``.

    Returns:
        Dict with keys ``hedge_ratio`` (β, float), ``intercept`` (α, float),
        ``spread_mean`` (float), ``spread_std`` (float, sample ddof=1) and
        ``half_life`` (float, in observation periods).

    Raises:
        ValueError: If the series differ in length, carry different indices,
            fewer than 3 aligned non-NaN observations remain, or ``x`` is
            constant. A flat hedging leg is refused rather than fitted: the
            design would collapse to one effective column and β would be a
            numerical artefact of a singular system.
    """
    y_ser = pd.Series(y, dtype=float)
    x_ser = pd.Series(x, dtype=float)
    if len(y_ser) != len(x_ser) or not y_ser.index.equals(x_ser.index):
        raise ValueError("find_hedge_ratio needs y and x sharing one index")
    frame = pd.concat({"y": y_ser, "x": x_ser}, axis=1).dropna()
    if len(frame) < 3:
        raise ValueError(f"find_hedge_ratio needs at least 3 aligned observations, got {len(frame)}")
    if frame["x"].std(ddof=0) == 0:
        raise ValueError("find_hedge_ratio needs an x that varies; this one is constant")

    params, _, _ = _ols(frame["y"].to_numpy(dtype=float), _with_const(frame["x"].to_numpy(dtype=float)))
    intercept, beta = float(params[0]), float(params[1])
    spread = frame["y"] - beta * frame["x"]

    return {
        "hedge_ratio": beta,
        "intercept": intercept,
        "spread_mean": float(spread.mean()),
        "spread_std": float(spread.std()),
        "half_life": compute_half_life(spread),
    }


def granger_test(data: pd.DataFrame, x_col: str, y_col: str, max_lag: int = 5) -> dict:
    """Test whether ``x`` Granger-causes ``y``.

    Granger causality is predictive, not structural: it asks only whether past
    ``x`` improves the forecast of ``y`` beyond ``y``'s own past. It is not
    evidence of a causal mechanism.

    **Implementation note.** numpy/scipy, reproducing the SSR ``F`` test that
    ``statsmodels.grangercausalitytests`` reports as ``ssr_ftest``: for each lag
    order ``p``, the unrestricted regression puts ``y`` on a constant, ``p`` own
    lags and ``p`` lags of ``x``, the restricted one drops the ``x`` lags, and
    ``F = ((SSR_r - SSR_u)/p) / (SSR_u/(n - 2p - 1))`` on ``(p, n - 2p - 1)``
    degrees of freedom.

    Args:
        data: Frame containing both columns.
        x_col: Name of the candidate predictor column.
        y_col: Name of the predicted column.
        max_lag: Maximum lag order to test; every lag from 1 to this is reported.

    Returns:
        Dict mapping lag (int, 1..``max_lag``) to the SSR F-test p-value (float).
        A small p-value rejects "x does not Granger-cause y".

    Raises:
        KeyError: If either column is missing from ``data``.
        ValueError: If ``max_lag`` is below 1, if ``x_col`` and ``y_col`` are
            the same column, or if the sample is too short for ``max_lag``.
            Testing a series against itself hands the regression a duplicated
            column, where the F-test trivially fails to reject and every p-value
            comes back 1.0 -- an answer that looks like a finding.
    """
    if x_col == y_col:
        raise ValueError(
            f"x_col and y_col must differ; both are {x_col!r}. A series cannot "
            "Granger-cause itself and the test returns p=1.0 regardless."
        )
    if max_lag < 1:
        raise ValueError(f"granger_test needs max_lag >= 1, got {max_lag}")
    missing = [c for c in (y_col, x_col) if c not in data.columns]
    if missing:
        raise KeyError(f"granger_test: column(s) not in data: {missing}")

    frame = data[[y_col, x_col]].dropna()
    y = frame[y_col].to_numpy(dtype=float)
    x = frame[x_col].to_numpy(dtype=float)
    if y.size <= 2 * max_lag + 2:
        raise ValueError(
            f"granger_test needs more than {2 * max_lag + 2} observations for max_lag={max_lag}, "
            f"got {y.size}"
        )

    def _lag_block(values: np.ndarray, rows: np.ndarray, lags: int) -> list[np.ndarray]:
        return [values[rows - lag] for lag in range(1, lags + 1)]

    results: dict[int, float] = {}
    for lag in range(1, max_lag + 1):
        rows = np.arange(lag, y.size)
        restricted = [np.ones(rows.size), *_lag_block(y, rows, lag)]
        unrestricted = [*restricted, *_lag_block(x, rows, lag)]
        _, resid_r, _ = _ols(y[rows], np.column_stack(restricted))
        _, resid_u, _ = _ols(y[rows], np.column_stack(unrestricted))
        ssr_r = float(resid_r @ resid_r)
        ssr_u = float(resid_u @ resid_u)
        dof = rows.size - (2 * lag + 1)
        if ssr_u <= 0 or dof <= 0:
            results[lag] = float("nan")
            continue
        f_stat = ((ssr_r - ssr_u) / lag) / (ssr_u / dof)
        results[lag] = float(f.sf(max(f_stat, 0.0), lag, dof))
    return results


def fit_garch(returns: pd.Series, horizon: int = 5) -> dict:
    """Fit a GARCH(1,1) model and forecast forward volatility.

    Model: ``r_t = μ + ε_t`` with ``σ²_t = ω + α·ε²_{t-1} + β·σ²_{t-1}``.
    ``α + β`` is volatility persistence (typically 0.95-0.99 in equities).

    Args:
        returns: Daily return series as *fractions* (0.01 = 1%). Scaled to
            percent internally, which is what ``arch`` optimises well on.
        horizon: Number of days ahead to forecast.

    Returns:
        Dict with keys ``omega``, ``alpha``, ``beta``, ``persistence``,
        ``long_run_vol``, ``current_vol`` (all float, volatilities as daily
        fractions), ``forecast_vol`` (numpy array of length ``horizon``, daily
        fractions), ``horizon`` (int), ``aic`` and ``bic`` (float).
        ``long_run_vol`` is ``nan`` when persistence >= 1 (no finite
        unconditional variance).

    Raises:
        RuntimeError: If ``arch`` is not installed (message carries the exact
            ``pip install`` command).
        ValueError: If ``horizon`` is below 1.
    """
    arch_mod = _require("arch", "arch", "fit_garch")
    if horizon < 1:
        raise ValueError(f"fit_garch needs horizon >= 1, got {horizon}")

    model = arch_mod.arch_model(
        pd.Series(returns, dtype=float).dropna() * 100,
        vol="Garch",
        p=1,
        q=1,
        mean="Constant",
        dist="normal",
    )
    result = model.fit(disp="off")

    omega = float(result.params["omega"])
    alpha = float(result.params["alpha[1]"])
    beta = float(result.params["beta[1]"])
    persistence = alpha + beta

    # `conditional_volatility` is already a standard deviation (in percent);
    # the skill's markdown took sqrt of it again, which is dimensionally wrong.
    current_vol = float(np.asarray(result.conditional_volatility, dtype=float)[-1]) / 100
    forecast = result.forecast(horizon=horizon, reindex=False)
    forecast_vol = np.sqrt(np.asarray(forecast.variance.values, dtype=float)[-1, :]) / 100

    return {
        "omega": omega,
        "alpha": alpha,
        "beta": beta,
        "persistence": persistence,
        "long_run_vol": float(np.sqrt(omega / (1 - persistence)) / 100) if persistence < 1 else float("nan"),
        "current_vol": current_vol,
        "forecast_vol": forecast_vol,
        "horizon": horizon,
        "aic": float(result.aic),
        "bic": float(result.bic),
    }


def fit_markov_regime(
    returns: pd.Series,
    n_regimes: int = 2,
    switching_variance: bool = True,
) -> dict:
    """Fit a Markov regime-switching model and label the current regime.

    A GARCH model says how volatile tomorrow is. This says *which state the
    market is in* and how likely it is to stay there, which is the question a
    regime section of a risk report is actually asking. The states are latent:
    they are inferred from the return series, never labelled by hand.

    Two implementation choices matter and neither is cosmetic.

    **Regimes are relabelled by volatility, ascending.** The EM fit returns
    states in an arbitrary order, so the same data can come back as "regime 0 is
    calm" on one run and "regime 0 is turbulent" on the next. That is the
    classic label-switching problem, and left alone it makes every downstream
    number non-reproducible. Here regime 0 is always the calmest and the last is
    always the most turbulent, with the transition matrix and the smoothed
    probabilities permuted to match.

    **The transition matrix is returned row-stochastic**: ``transition[i][j]`` is
    ``P(regime j tomorrow | regime i today)`` and every row sums to 1.
    ``statsmodels`` returns the transpose of this, and reading it the wrong way
    round silently swaps the two regimes' persistence.

    Args:
        returns: Return series as *fractions* (0.01 = 1%). Scaled to percent
            internally for optimiser stability and converted back on the way
            out, so every reported mean and volatility is a fraction again.
        n_regimes: Number of latent states, at least 2. Three is occasionally
            defensible (calm / normal / crisis); beyond that the states stop
            being interpretable and the fit stops being stable.
        switching_variance: Let volatility differ across regimes. Leaving this
            False fits regimes that differ only in mean return, which for asset
            returns is nearly always the wrong model -- regimes in markets are a
            volatility phenomenon first.

    Returns:
        Dict with keys ``n_regimes`` (int), ``regime_means`` and ``regime_vols``
        (numpy arrays, ascending volatility, daily fractions),
        ``transition_matrix`` (2-D numpy array, row-stochastic),
        ``expected_durations`` (numpy array, ``1 / (1 - p_ii)`` in periods),
        ``smoothed_probabilities`` (DataFrame on the input index, one column per
        regime), ``current_regime`` (int) and ``current_regime_probability``
        (float) for the last observation, ``converged`` (bool), and ``llf``,
        ``aic``, ``bic`` (float).

    Raises:
        RuntimeError: If ``statsmodels`` is not installed (message carries the
            exact ``pip install`` command).
        ValueError: If ``n_regimes`` is below 2, or fewer than 50 finite
            observations survive -- an EM fit on a shorter series produces
            regimes that are numerically fine and substantively meaningless.
    """
    markov = _require(
        "statsmodels.tsa.regime_switching.markov_regression",
        "statsmodels",
        "fit_markov_regime",
    )
    if n_regimes < 2:
        raise ValueError(f"n_regimes must be at least 2, got {n_regimes}")

    series = pd.Series(returns, dtype=float).dropna()
    if series.size < 50:
        raise ValueError(
            f"fit_markov_regime needs at least 50 finite observations, got {series.size}"
        )

    # Passed as a Series, not an array: statsmodels only names the fitted
    # parameters (``const[k]``, ``sigma2[k]``) when the input is pandas, and
    # positional unpacking of that vector would silently break if the package
    # ever reorders it.
    model = markov.MarkovRegression(
        series * 100,
        k_regimes=n_regimes,
        trend="c",
        switching_variance=switching_variance,
    )
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        result = model.fit()

    means = np.array(
        [float(result.params[f"const[{k}]"]) / 100 for k in range(n_regimes)]
    )
    if switching_variance:
        variances = np.array([float(result.params[f"sigma2[{k}]"]) for k in range(n_regimes)])
    else:
        variances = np.full(n_regimes, float(result.params["sigma2"]))
    vols = np.sqrt(np.maximum(variances, 0.0)) / 100

    # Canonical order: calmest regime first. Everything below is permuted to it.
    order = np.argsort(vols, kind="stable")

    # statsmodels gives P(to i | from j); transpose to the conventional
    # P(from i | to j) reading, then permute rows and columns together.
    raw_transition = np.asarray(result.regime_transition, dtype=float)
    if raw_transition.ndim == 3:
        raw_transition = raw_transition[:, :, 0]
    transition = raw_transition.T[np.ix_(order, order)]

    diagonal = np.clip(np.diag(transition), None, 1.0 - 1e-12)
    expected_durations = 1.0 / (1.0 - diagonal)

    smoothed = np.asarray(result.smoothed_marginal_probabilities, dtype=float)
    if smoothed.ndim == 1:
        smoothed = smoothed.reshape(-1, 1)
    smoothed = smoothed[:, order]
    smoothed_frame = pd.DataFrame(
        smoothed, index=series.index, columns=[f"regime_{k}" for k in range(n_regimes)]
    )

    last_row = smoothed[-1]
    current_regime = int(np.argmax(last_row))

    return {
        "n_regimes": n_regimes,
        "regime_means": means[order],
        "regime_vols": vols[order],
        "transition_matrix": transition,
        "expected_durations": expected_durations,
        "smoothed_probabilities": smoothed_frame,
        "current_regime": current_regime,
        "current_regime_probability": float(last_row[current_regime]),
        "converged": bool(result.mle_retvals.get("converged", False)),
        "llf": float(result.llf),
        "aic": float(result.aic),
        "bic": float(result.bic),
    }



def heteroscedasticity_test(model_result: Any, significance: float = 0.05) -> dict:
    """Test regression residuals for heteroskedasticity (White and Breusch-Pagan).

    H0 = homoskedasticity. Financial residuals are almost always
    heteroskedastic, so the practical answer is usually HAC standard errors
    rather than dropping the model.

    **Implementation note.** numpy/scipy, so any fitted object exposing
    ``.resid`` and ``.model.exog`` works -- including the fitted objects of the
    OLS in :func:`_ols`, not only a ``statsmodels`` result. Both statistics are
    Lagrange-multiplier ``n·R²`` values from an auxiliary regression of the
    squared residual:

    * ``white_p``: auxiliary design ``[1, X, X², pairwise X_i·X_j]`` (constant
      columns dropped from the auxiliary part), ``χ²`` with ``k`` degrees of
      freedom equal to the number of non-constant auxiliary regressors.
    * ``bp_p``: auxiliary design ``[1, X]`` (studentised / Koenker variant),
      ``χ²`` with ``k - 1`` degrees of freedom.

    Args:
        model_result: A fitted regression result exposing ``.resid`` and
            ``.model.exog``.
        significance: Significance level for the verdict and the advice string.

    Returns:
        Dict with keys ``white_p`` (float), ``bp_p`` (float),
        ``has_heteroscedasticity`` (bool) and ``fix`` (str advice). ``fix``
        tracks ``has_heteroscedasticity``, so the verdict and the advice can
        never contradict each other.

    Raises:
        ValueError: If the design has no columns, the residual is empty, or the
            two have different lengths.
    """
    residuals = np.asarray(getattr(model_result, "resid", None), dtype=float).ravel()
    design = np.asarray(model_result.model.exog, dtype=float)
    if design.ndim == 1:
        design = design[:, None]
    if design.shape[1] == 0:
        raise ValueError("heteroscedasticity_test needs at least one regressor")
    if residuals.size != design.shape[0] or residuals.size < 3:
        raise ValueError(
            "heteroscedasticity_test needs residuals and exog of equal length, "
            f"got {residuals.size} and {design.shape[0]}"
        )

    squared = residuals**2
    nobs = squared.size

    # Breusch-Pagan (studentised): squared residual on the same regressors.
    _, resid_bp, _ = _ols(squared, design)
    r2_bp = 1.0 - float(resid_bp @ resid_bp) / float(((squared - squared.mean()) ** 2).sum())
    bp_df = max(design.shape[1] - 1, 1)
    bp_p = float(chi2.sf(max(nobs * r2_bp, 0.0), bp_df))

    # White: add squares and cross-products of every non-constant column.
    constant_mask = np.array([np.ptp(column) == 0 for column in design.T])
    raw = design[:, ~constant_mask]
    blocks = [design]
    if raw.shape[1] > 0:
        blocks.append(raw**2)
        cross = [raw[:, i] * raw[:, j] for i in range(raw.shape[1]) for j in range(i + 1, raw.shape[1])]
        if cross:
            blocks.append(np.column_stack(cross))
    auxiliary = np.column_stack(blocks)
    _, resid_white, _ = _ols(squared, auxiliary)
    r2_white = 1.0 - float(resid_white @ resid_white) / float(((squared - squared.mean()) ** 2).sum())
    white_df = auxiliary.shape[1] - int(constant_mask.sum())
    white_df = max(white_df, 1)
    white_p = float(chi2.sf(max(nobs * r2_white, 0.0), white_df))

    # Either test rejecting is enough to act on. Keying the advice off `white_p`
    # alone -- as the skill's markdown did -- returns "No adjustment needed"
    # alongside `has_heteroscedasticity: True` whenever only BP rejects.
    has_het = bool(white_p < significance or bp_p < significance)
    return {
        "white_p": white_p,
        "bp_p": bp_p,
        "has_heteroscedasticity": has_het,
        "fix": (
            "Use HAC standard errors (Newey-West) or WLS"
            if has_het
            else "No adjustment needed"
        ),
    }


def autocorrelation_test(residuals: pd.Series, lags: int = 10, significance: float = 0.05) -> dict:
    """Test residuals for serial correlation (Durbin-Watson and Ljung-Box).

    H0 = no autocorrelation. Durbin-Watson sees only lag 1; Ljung-Box tests the
    joint hypothesis across all lags up to ``lags``.

    **Implementation note.** numpy/scipy: ``durbin_watson`` is
    ``Σ(ε_t - ε_{t-1})² / Σε_t²`` and the Ljung-Box statistic is
    ``Q_k = n(n+2)·Σ_{i=1..k} r_i²/(n-i)`` on the demeaned series, with
    ``p_k = 1 - χ²_k.cdf(Q_k)``. That is the same definition ``statsmodels``
    uses, without the dependency.

    Caveat, measured not assumed: ``has_autocorrelation`` is ``any(p < significance)``
    over ``lags`` p-values, so it is a family of tests, not one. On pure white
    noise it fires about 13% of the time at ``lags=10`` versus about 2% at
    ``lags=1`` (120 seeds, n=1500). Read a lone flag at high ``lags`` as a prompt
    to look at ``ljung_box_p`` per lag, not as a 5%-level rejection.

    Args:
        residuals: Residual series to test.
        lags: Highest lag included in the Ljung-Box test.
        significance: Significance level for the ``has_autocorrelation`` verdict.

    Returns:
        Dict with keys ``durbin_watson`` (float), ``dw_interpretation`` (str,
        one of ``'positive autocorrelation'`` / ``'no autocorrelation'`` /
        ``'negative autocorrelation'``), ``ljung_box_p`` (numpy array of
        p-values, one per lag), ``has_autocorrelation`` (bool) and ``fix`` (str).

    Raises:
        ValueError: If ``lags`` is below 1, or ``lags`` is not smaller than the
            number of observations.
    """
    if lags < 1:
        raise ValueError(f"autocorrelation_test needs lags >= 1, got {lags}")

    clean = pd.Series(residuals, dtype=float).dropna()
    if lags >= clean.size:
        raise ValueError(
            f"lags must be < the number of observations; got lags={lags} "
            f"for {clean.size} observations"
        )

    values = clean.to_numpy(dtype=float)
    nobs = values.size
    centred = values - values.mean()
    denominator = float(centred @ centred)
    dw = float(np.sum(np.diff(values) ** 2) / np.sum(values**2)) if np.any(values) else 0.0

    raw = float(centred @ centred)
    acf = np.array(
        [float(centred[k:] @ centred[:-k]) / raw if raw > 0 else 0.0 for k in range(1, lags + 1)]
    )
    multipliers = np.arange(1, lags + 1, dtype=float)
    q_stats = nobs * (nobs + 2) * np.cumsum(acf**2 / (nobs - multipliers))
    lb_p = chi2.sf(q_stats, multipliers)

    if dw < _DW_POSITIVE_BELOW:
        interpretation = "positive autocorrelation"
    elif dw < _DW_NEGATIVE_ABOVE:
        interpretation = "no autocorrelation"
    else:
        interpretation = "negative autocorrelation"

    return {
        "durbin_watson": dw,
        "dw_interpretation": interpretation,
        "ljung_box_p": np.asarray(lb_p, dtype=float),
        "has_autocorrelation": bool(np.any(lb_p < significance)),
        "fix": "Use Newey-West standard errors or include lag terms",
    }


def vif_test(
    X: pd.DataFrame,
    severe_threshold: float = 10.0,
    watch_threshold: float = 5.0,
) -> pd.DataFrame:
    """Score each regressor's variance inflation factor for multicollinearity.

    VIF measures how much a coefficient's variance is inflated by correlation
    with the other regressors. Include a constant column if the model has one --
    VIF is otherwise distorted by the un-centred means.

    **Implementation note.** numpy: ``VIF_i = 1/(1 - R²_i)`` where ``R²_i`` is
    the centred R² of an OLS of column ``i`` on the *other* columns exactly as
    supplied (a constant column, if present, is used as a regressor and is not
    re-added). That is the definition ``statsmodels``'
    ``variance_inflation_factor`` implements.

    Args:
        X: Design matrix, one column per feature. Must contain no NaN or inf.
        severe_threshold: VIF strictly above which collinearity is flagged
            severe. A VIF exactly on the threshold is not flagged.
        watch_threshold: VIF strictly above which collinearity is flagged as
            worth watching. A VIF exactly on the threshold is not flagged.

    Returns:
        DataFrame with one row per column of ``X`` and columns ``feature``
        (str), ``VIF`` (float) and ``concern`` (str, one of ``'severe'`` /
        ``'watch'`` / ``'normal'``).

    Raises:
        ValueError: If ``X`` has no columns, or contains non-finite values.
    """
    if X.shape[1] == 0:
        raise ValueError("vif_test needs at least one column")

    values = np.asarray(X, dtype=float)
    if not np.isfinite(values).all():
        raise ValueError("vif_test needs a design matrix with no NaN or inf")

    vifs: list[float] = []
    for i in range(values.shape[1]):
        target = values[:, i]
        others = np.delete(values, i, axis=1)
        if others.shape[1] == 0:
            # A lone regressor cannot be collinear with anything.
            vifs.append(1.0)
            continue
        _, resid, _ = _ols(target, others)
        total = float(((target - target.mean()) ** 2).sum())
        r_squared = 1.0 - float(resid @ resid) / total if total > 0 else 1.0
        if r_squared >= 1.0:
            vifs.append(float("inf"))
        else:
            vifs.append(float(1.0 / (1.0 - r_squared)))

    return pd.DataFrame(
        {
            "feature": list(X.columns),
            "VIF": vifs,
            "concern": [
                "severe" if v > severe_threshold else "watch" if v > watch_threshold else "normal"
                for v in vifs
            ],
        }
    )


def bootstrap_statistic(
    data: np.ndarray,
    statistic_func: Callable[[np.ndarray], float],
    n_bootstrap: int = 10000,
    confidence: float = 0.95,
    seed: int | None = None,
) -> dict:
    """Percentile-bootstrap confidence interval for an arbitrary statistic.

    Resamples ``data`` with replacement ``n_bootstrap`` times, recomputes the
    statistic on each resample, and reads the confidence interval off the
    resulting distribution. Makes no distributional assumption, which matters
    because financial returns are fat-tailed.

    Args:
        data: One-dimensional sample of observations.
        statistic_func: Callable mapping a resample to a scalar, e.g. ``np.mean``.
        n_bootstrap: Number of bootstrap resamples.
        confidence: Confidence level in (0, 1), e.g. 0.95 for a 95% interval.
        seed: Seed for the random generator; pass an int for reproducible output.

    Returns:
        Dict with keys ``point_estimate``, ``bootstrap_mean``, ``bootstrap_std``,
        ``ci_lower``, ``ci_upper`` (all float) and ``confidence`` (float, echoed).

    Raises:
        ValueError: If ``data`` is empty, ``n_bootstrap`` is below 1, or
            ``confidence`` is not strictly inside (0, 1).
    """
    sample = np.asarray(data, dtype=float).ravel()
    if sample.size == 0:
        raise ValueError("bootstrap_statistic needs a non-empty sample")
    if n_bootstrap < 1:
        raise ValueError(f"bootstrap_statistic needs n_bootstrap >= 1, got {n_bootstrap}")
    if not 0.0 < confidence < 1.0:
        raise ValueError(f"bootstrap_statistic needs confidence in (0, 1), got {confidence}")

    rng = np.random.default_rng(seed)
    n = sample.size
    # Resample one draw at a time. Materialising the whole (n_bootstrap, n)
    # index matrix would be ~160MB at the default 10000 draws over 2000 bars.
    bootstrap_stats = np.empty(n_bootstrap, dtype=float)
    for i in range(n_bootstrap):
        bootstrap_stats[i] = float(statistic_func(sample[rng.integers(0, n, size=n)]))

    alpha = 1 - confidence
    return {
        "point_estimate": float(statistic_func(sample)),
        "bootstrap_mean": float(np.mean(bootstrap_stats)),
        "bootstrap_std": float(np.std(bootstrap_stats)),
        "ci_lower": float(np.percentile(bootstrap_stats, alpha / 2 * 100)),
        "ci_upper": float(np.percentile(bootstrap_stats, (1 - alpha / 2) * 100)),
        "confidence": confidence,
    }


def bootstrap_sharpe(
    returns: pd.Series,
    n_bootstrap: int = 10000,
    confidence: float = 0.95,
    periods_per_year: int = 252,
    seed: int | None = None,
    ddof: int = 1,
) -> dict:
    """Bootstrap a confidence interval for an annualised Sharpe ratio.

    A point Sharpe with no interval is not evidence: an interval that straddles
    zero means the strategy is statistically indistinguishable from noise.

    Convention, stated because it differs from this repo's other Sharpe: the
    denominator defaults to the *sample* standard deviation (``ddof=1``).
    ``backtest.validation._sharpe`` uses the population one (``ddof=0``), so the
    two report Sharpes a factor ``sqrt(n / (n - 1))`` apart on identical data --
    about 0.2% over one year of daily bars. Neither is wrong, but comparing
    their numbers digit for digit is. Pass ``ddof=0`` to reconcile with the
    backtest engine's figure rather than eyeballing the gap.

    Args:
        returns: Periodic return series as fractions (not an equity curve).
        n_bootstrap: Number of bootstrap resamples.
        confidence: Confidence level in (0, 1).
        periods_per_year: Annualisation factor, e.g. 252 for daily bars.
        seed: Seed for the random generator; pass an int for reproducible output.
        ddof: Delta degrees of freedom for the standard deviation. 1 (default)
            is the sample estimator; 0 matches ``backtest.validation._sharpe``.

    Returns:
        The :func:`bootstrap_statistic` dict, plus ``is_significant`` (bool) --
        ``True`` when the whole interval sits above zero.

    Raises:
        ValueError: If the return series is empty or the bootstrap arguments are
            out of range (propagated from :func:`bootstrap_statistic`).
    """
    def sharpe(sample: np.ndarray) -> float:
        std = float(np.std(sample, ddof=ddof)) if sample.size > ddof else 0.0
        if std == 0.0:
            return 0.0
        return float(np.mean(sample) / std * np.sqrt(periods_per_year))

    result = bootstrap_statistic(
        np.asarray(pd.Series(returns, dtype=float).dropna(), dtype=float),
        sharpe,
        n_bootstrap=n_bootstrap,
        confidence=confidence,
        seed=seed,
    )
    result["is_significant"] = bool(result["ci_lower"] > 0)
    return result
