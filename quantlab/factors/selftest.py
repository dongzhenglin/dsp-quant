# -*- coding: utf-8 -*-
"""quantlab.factors 自检:注册表、478 个 alpha 的导入/计算扫描、算子、IC、严格基准。

用法::

    from quantlab.factors.selftest import run
    report = run()          # {"ok": int, "fail": int, "cases": [{"name","ok","detail"}...]}

契约(``quantlab/PORTING.md`` 第 8 条):模块级 ``run() -> dict`` 对合成数据跑一组
断言,返回 ``{"ok", "fail", "cases"}``;**任何失败都不抛异常**,而是变成
``ok=False`` 的 case,``detail`` 里写清原因(哪个 alpha、哪个数值)。

全部用例只用内存里的合成面板,不联网、不读数据库、不落盘,总耗时 < 60 s。

合成面板刻意**带全部声明列**(``fund:*`` / ``val:*`` / ``mkt_ret`` / ``smb`` /
``hml`` / ``sector`` / ``benchmark_close``),这样"每个 alpha 都能 compute 不报错"
是真结论,而不是靠跳过基本面 zoo 得出的。缺列行为单独用
``data_availability`` 用例验证(``SkipAlpha``,不是崩溃)。
"""
# 移植自 HKUDS/Vibe-Trading (MIT) — 无上游对应文件:按 agent/src/factors/ 契约
# (@ 2026-12-06,见 quantlab/PORTING.md 第 8 条)新写的层自检

from __future__ import annotations

import importlib
import math
import traceback
from typing import Any, Callable

import numpy as np
import pandas as pd

# 声明列 —— 与 ``Registry`` 里 478 个 alpha 的 ``columns_required`` 并集一致。
_FUND_LEVELS = (
    "fund:accruals",
    "fund:asset_growth",
    "fund:capex",
    "fund:cash",
    "fund:cfo",
    "fund:earnings_growth",
    "fund:gross_profitability",
    "fund:leverage",
    "fund:net_income",
    "fund:operating_income",
    "fund:revenue",
    "fund:revenue_growth",
    "fund:roa",
    "fund:roe",
    "fund:shares_diluted",
    "fund:total_assets",
    "fund:total_equity",
)
_RATIO_LEVELS = frozenset(
    {
        "fund:asset_growth",
        "fund:earnings_growth",
        "fund:gross_profitability",
        "fund:leverage",
        "fund:revenue_growth",
        "fund:roa",
        "fund:roe",
    }
)
_VAL_LEVELS = ("val:dv_ttm", "val:pb", "val:ps_ttm")

#: 每个 alpha 的 ``min_warmup_bars`` 上限(实测 253,academic 的 252 日窗口 + 1)。
_LONG_ROWS = 280


# ---------------------------------------------------------------------------
# 合成面板
# ---------------------------------------------------------------------------


def _codes(cols: int) -> list[str]:
    return [f"{600000 + i:06d}.SH" for i in range(cols)]


def _synthetic_panel(rows: int = 60, cols: int = 8, seed: int = 20261206) -> dict[str, Any]:
    """Build a wide synthetic A-share-like panel with every declared key.

    Args:
        rows: Number of trading days (bars).
        cols: Number of instruments in the cross-section.
        seed: RNG seed; the panel is fully deterministic for a given seed.

    Returns:
        ``dict[str, pd.DataFrame]`` (plus the special ``_meta`` dict) where every
        frame has ``index = DatetimeIndex`` and ``columns = codes``.
    """
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2024-01-02", periods=rows)
    codes = _codes(cols)
    idx, cols_axis = dates, codes

    rets = rng.normal(0.0004, 0.018, size=(rows, cols))
    close = 10.0 * np.exp(np.cumsum(rets, axis=0))
    close_df = pd.DataFrame(close, index=idx, columns=cols_axis)

    prev = close_df.shift(1).bfill()
    open_df = prev * (1.0 + rng.normal(0.0, 0.004, size=(rows, cols)))
    body_hi = np.maximum(open_df.to_numpy(), close)
    body_lo = np.minimum(open_df.to_numpy(), close)
    high_df = pd.DataFrame(
        body_hi * (1.0 + np.abs(rng.normal(0.0, 0.006, size=(rows, cols)))),
        index=idx,
        columns=cols_axis,
    )
    low_df = pd.DataFrame(
        body_lo * (1.0 - np.abs(rng.normal(0.0, 0.006, size=(rows, cols)))),
        index=idx,
        columns=cols_axis,
    )
    volume = pd.DataFrame(
        rng.integers(1_000_000, 50_000_000, size=(rows, cols)).astype(float),
        index=idx,
        columns=cols_axis,
    )
    # vwap = amount / volume exactly, so the derived-vwap and explicit-vwap
    # paths agree and neither introduces a silent zero.
    vwap_df = (high_df + low_df + close_df) / 3.0
    amount = volume * vwap_df

    panel: dict[str, Any] = {
        "open": open_df,
        "high": high_df,
        "low": low_df,
        "close": close_df,
        "volume": volume,
        "amount": amount,
        "vwap": vwap_df,
        "returns": close_df.pct_change(fill_method=None),
        # Equal-weight market proxy: the optional benchmark the 3 alphas that
        # read ``benchmark_close`` use instead of their cross-sectional fallback.
        "benchmark_close": pd.DataFrame(
            np.repeat(close_df.mean(axis=1).to_numpy()[:, None], cols, axis=1),
            index=idx,
            columns=cols_axis,
        ),
        # Four label groups, so ``zscore_by_group`` and the sector-neutralised
        # alpha101 variants see >=2 members per group.
        "sector": pd.DataFrame(
            np.tile(np.array(["bank", "tech", "energy", "health"], dtype=object), (rows, 2)),
            index=idx,
            columns=cols_axis,
        ),
    }

    # Factor-mimicking portfolio returns for gtja191_030 (declared extras).
    for name in ("mkt_ret", "smb", "hml"):
        panel[name] = pd.DataFrame(
            rng.normal(0.0, 0.01, size=(rows, cols)), index=idx, columns=cols_axis
        )

    # Fundamental / valuation columns. Levels stay strictly positive (the zoo
    # divides by several of them) and vary by instrument so a cross-section
    # exists; ratios get plausible small positive values.
    drift = 1.0 + np.cumsum(rng.normal(0.0, 0.002, size=rows))[:, None]
    for name in _FUND_LEVELS + _VAL_LEVELS:
        if name in _RATIO_LEVELS:
            base = rng.uniform(0.03, 0.35, size=cols)[None, :]
        elif name == "fund:shares_diluted":
            base = rng.uniform(1e8, 5e9, size=cols)[None, :]
        elif name.startswith("val:"):
            base = rng.uniform(0.5, 12.0, size=cols)[None, :]
        else:
            base = rng.uniform(1e7, 5e9, size=cols)[None, :]
        panel[name] = pd.DataFrame(base * drift, index=idx, columns=cols_axis)

    # ``_meta`` is not a wide frame: it carries universe identity and the
    # field-level availability metadata ``data_availability`` reads.
    panel["_meta"] = {
        "universe": "synthetic",
        "price_sources": ["synthetic"],
        "field_sources": {name: "synthetic" for name in _FUND_LEVELS + _VAL_LEVELS},
        "pit_membership": False,
        "survivorship_bias": True,
    }
    return panel


def _forward_returns(panel: dict[str, Any], horizon: int = 1) -> pd.DataFrame:
    """Next-bar forward returns aligned to the factor row (``t+1`` close)."""
    from quantlab.factors.bench import compute_forward_returns

    return compute_forward_returns(panel, horizon=horizon)


# ---------------------------------------------------------------------------
# case plumbing
# ---------------------------------------------------------------------------


def _case(cases: list[dict[str, Any]], name: str, fn: Callable[[], tuple[bool, str]]) -> None:
    """Run one case; never raise — record ``ok``/``detail`` instead."""
    try:
        ok, detail = fn()
    except Exception as exc:  # noqa: BLE001 — a case failure must not abort the run
        ok = False
        detail = f"{type(exc).__name__}: {exc} | " + traceback.format_exc(limit=2).splitlines()[-1]
    cases.append({"name": name, "ok": bool(ok), "detail": str(detail)})


def _close(a: float, b: float, tol: float = 1e-9) -> bool:
    return abs(float(a) - float(b)) <= tol


def _frame(values: list[list[float]]) -> pd.DataFrame:
    rows = len(values)
    cols = len(values[0])
    return pd.DataFrame(
        values,
        index=pd.bdate_range("2024-01-01", periods=rows),
        columns=[f"S{i}" for i in range(cols)],
        dtype=float,
    )


# ---------------------------------------------------------------------------
# cases: registry
# ---------------------------------------------------------------------------


def _case_registry_counts() -> tuple[bool, str]:
    from quantlab.factors.registry import get_default_registry

    reg = get_default_registry()
    counts = {zoo: len(reg.list(zoo=zoo)) for zoo in ("alpha101", "gtja191", "qlib158", "academic", "fundamental")}
    total = sum(counts.values())
    health = reg.health()
    # Floors are the upstream (Vibe-Trading @ 2026-12-06) inventory, verified
    # module-by-module during the port; the spec's "100 alpha101 / 13 academic"
    # turned out to be 101 / 12 in the actual tree.
    checks = {
        "alpha101": counts["alpha101"] >= 100,
        "gtja191": counts["gtja191"] == 191,
        "qlib158": counts["qlib158"] >= 150,
        "academic": counts["academic"] >= 12,
        "fundamental": counts["fundamental"] >= 19,
        "total": total >= 475,
        "health": health["failed"] == 0,
    }
    ok = all(checks.values())
    detail = (
        f"counts={counts} total={total} loaded={health['loaded']} failed={health['failed']} "
        f"| checks={checks} | spec said alpha101==100 & academic>=13; actual upstream tree has "
        f"101 alpha101 modules and 12 academic modules"
    )
    return ok, detail


def _case_registry_metadata() -> tuple[bool, str]:
    from quantlab.factors.registry import get_default_registry

    reg = get_default_registry()
    alpha = reg.get("alpha101_001")
    meta = alpha.meta
    ok = (
        alpha.zoo == "alpha101"
        and alpha.module_path == "quantlab.factors.zoo.alpha101.alpha_001"
        and meta["id"] == "alpha101_001"
        and meta["columns_required"] == ["close"]
        and isinstance(meta["theme"], list)
    )
    return ok, f"id={alpha.id} zoo={alpha.zoo} module_path={alpha.module_path} meta_keys={sorted(meta)}"


# ---------------------------------------------------------------------------
# cases: import/compute sweep over all registered alphas
# ---------------------------------------------------------------------------


def _alpha_sweep() -> tuple[bool, str]:
    """Import + compute every registered alpha on the 60-bar synthetic panel.

    The literal requirement is "no alpha raises". Alphas whose declared
    ``min_warmup_bars`` exceeds the panel (60 bars) legitimately return all-NaN;
    they are re-run on a 280-bar panel to prove the NaN was history, not a bug.
    """
    from quantlab.factors.registry import get_default_registry

    reg = get_default_registry()
    ids = reg.list()
    panel60 = _synthetic_panel(rows=60)
    shape = panel60["close"].shape

    import_errors: list[str] = []
    compute_errors: list[str] = []
    shape_errors: list[str] = []
    nonempty = 0
    empty_short: list[str] = []

    for aid in ids:
        alpha = reg.get(aid)
        try:
            module = importlib.import_module(alpha.module_path)
        except Exception as exc:  # noqa: BLE001
            import_errors.append(f"{aid}: {type(exc).__name__}: {exc}")
            continue
        compute = getattr(module, "compute", None)
        if compute is None:
            compute_errors.append(f"{aid}: no compute() function")
            continue
        try:
            out = compute(panel60)
        except Exception as exc:  # noqa: BLE001
            compute_errors.append(f"{aid}: {type(exc).__name__}: {exc}")
            continue
        if not isinstance(out, pd.DataFrame) or out.shape != shape:
            shape_errors.append(f"{aid}: {type(out).__name__} {getattr(out, 'shape', None)} != {shape}")
            continue
        warmup = max(0, int(alpha.meta.get("min_warmup_bars", 1)) - 1)
        if out.iloc[warmup:].notna().to_numpy().any():
            nonempty += 1
        else:
            empty_short.append(aid)

    # Give the all-NaN ones a panel longer than their warmup.
    panel_long: dict[str, Any] | None = None
    still_empty: list[str] = []
    lit_up = 0
    for aid in empty_short:
        if panel_long is None:
            panel_long = _synthetic_panel(rows=_LONG_ROWS)
        alpha = reg.get(aid)
        try:
            module = importlib.import_module(alpha.module_path)
            out = module.compute(panel_long)
        except Exception as exc:  # noqa: BLE001
            compute_errors.append(f"{aid}@{_LONG_ROWS}: {type(exc).__name__}: {exc}")
            continue
        warmup = max(0, int(alpha.meta.get("min_warmup_bars", 1)) - 1)
        long_shape = panel_long["close"].shape
        if (
            isinstance(out, pd.DataFrame)
            and out.shape == long_shape
            and out.iloc[warmup:].notna().to_numpy().any()
        ):
            lit_up += 1
        else:
            still_empty.append(aid)

    total = len(ids)
    effective_nonempty = nonempty + lit_up
    ratio_all = effective_nonempty / total if total else 0.0
    ok = (
        total >= 475
        and not import_errors
        and not compute_errors
        and not shape_errors
        and ratio_all >= 0.90
    )
    detail = (
        f"total={total} import_ok={total - len(import_errors)} computed_ok={total - len(import_errors) - len(compute_errors)} "
        f"shape_ok={total - len(import_errors) - len(compute_errors) - len(shape_errors)} "
        f"nonempty_60bars={nonempty} all_nan_60bars={len(empty_short)} lit_up_at_{_LONG_ROWS}bars={lit_up} "
        f"still_empty={len(still_empty)}{':' + ','.join(still_empty) if still_empty else ''} "
        f"nonempty_total={effective_nonempty}/{total} ({ratio_all:.1%}) "
        f"threshold=90% | import_errors={import_errors} compute_errors={compute_errors} shape_errors={shape_errors}"
    )
    return ok, detail


def _case_registry_contract() -> tuple[bool, str]:
    """Registry path: mask/validate/SkipAlpha policy, incl. insufficient history."""
    from quantlab.factors.registry import Registry, RegistryError, SkipAlpha, get_default_registry

    reg = get_default_registry()
    panel = _synthetic_panel(rows=60)
    shape = panel["close"].shape

    out = reg.compute("alpha101_001", panel)
    shape_ok = out.shape == shape

    # A panel missing the fundamental columns must be reported unavailable
    # (SkipAlpha), never crash, and never be faked with NaN.
    reduced = {k: v for k, v in panel.items() if not str(k).startswith(("fund:", "val:"))}
    skip_kind = "none"
    try:
        reg.compute("fund_roe", reduced)
    except SkipAlpha as exc:
        skip_kind = f"SkipAlpha: {exc}"
    except RegistryError as exc:
        skip_kind = f"RegistryError: {exc}"

    # The >95%-NaN policy must surface "insufficient history" rather than a
    # silently shrunk 252-day window (academic_hml needs 253 bars).
    nan_policy = "none"
    try:
        reg.compute("academic_hml", panel)
    except RegistryError as exc:
        nan_policy = str(exc)
    except Exception as exc:  # noqa: BLE001
        nan_policy = f"{type(exc).__name__}: {exc}"

    ok = (
        shape_ok
        and skip_kind.startswith("SkipAlpha")
        and "95% NaN" in nan_policy
    )
    return ok, (
        f"alpha101_001 shape={out.shape} close_shape={shape} | missing-column -> {skip_kind} | "
        f"short-history -> {nan_policy}"
    )


# ---------------------------------------------------------------------------
# cases: operator correctness on hand-checkable data
# ---------------------------------------------------------------------------


def _case_operators() -> tuple[bool, str]:
    from quantlab.factors import base as B

    notes: list[str] = []
    ok = True

    def check(name: str, got: float, want: float, tol: float = 1e-9) -> None:
        nonlocal ok
        good = _close(got, want, tol) and not (isinstance(got, float) and math.isnan(got) != math.isnan(want))
        ok = ok and good
        notes.append(f"{name}: got={got!r} want={want!r} {'ok' if good else 'MISMATCH'}")

    # rank: per-row percentile with average ties.
    df = _frame([[1.0, 2.0, 3.0], [10.0, 10.0, 20.0]])
    r = B.rank(df)
    check("rank[0,0]", r.iloc[0, 0], 1.0 / 3.0)
    check("rank[0,2]", r.iloc[0, 2], 1.0)
    check("rank[1,0](tie)", r.iloc[1, 0], 0.5)
    check("rank[1,2]", r.iloc[1, 2], 1.0)

    # zscore: sample std (ddof=1) per row.
    z = B.zscore(df)
    check("zscore[0,0]", z.iloc[0, 0], -1.0, 1e-12)
    check("zscore[0,1]", z.iloc[0, 1], 0.0, 1e-12)
    check("zscore[0,2]", z.iloc[0, 2], 1.0, 1e-12)

    # ts_mean vs manual rolling mean.
    x = _frame([[1.0], [2.0], [3.0], [4.0], [5.0]])
    tm = B.ts_mean(x, 3)
    manual = x.rolling(3, min_periods=3).mean()
    mean_ok = bool(np.allclose(tm.to_numpy(), manual.to_numpy(), equal_nan=True))
    ok = ok and mean_ok
    notes.append(
        f"ts_mean(x,3) vs manual rolling: {tm.iloc[:, 0].tolist()} "
        f"{'ok' if mean_ok else 'MISMATCH'}"
    )

    # ts_corr of a series with itself == 1 (after the 5-bar warmup).
    w = _frame([[1.0], [2.0], [4.0], [3.0], [7.0], [6.0], [9.0]])
    c = B.ts_corr(w, w, 5)
    corr_tail = c.iloc[4:, 0].dropna().to_numpy()
    corr_ok = corr_tail.size > 0 and np.allclose(corr_tail, 1.0)
    ok = ok and corr_ok
    notes.append(f"ts_corr(x,x,5) tail={corr_tail.tolist()} {'ok' if corr_ok else 'MISMATCH'}")

    # delta at lag 2.
    d = B.delta(x, 2)
    delta_ok = bool(np.allclose(d.iloc[2:, 0].to_numpy(), [2.0, 2.0, 2.0]))
    ok = ok and delta_ok
    notes.append(f"delta(x,2) tail={d.iloc[:, 0].tolist()} {'ok' if delta_ok else 'MISMATCH'}")

    # decay_linear weights: oldest->newest get 1..n normalized, so with
    # [1,2,3] and n=3 the result is (1*1 + 2*2 + 3*3) / 6.
    dl = B.decay_linear(_frame([[1.0], [2.0], [3.0]]), 3)
    want = (1 * 1 + 2 * 2 * 1.0 + 3 * 3) / 6.0
    check("decay_linear[2,0]", dl.iloc[2, 0], want)
    weights = np.arange(1, 4, dtype=float)
    weights /= weights.sum()
    weight_ok = bool(np.allclose(weights, [1 / 6, 2 / 6, 3 / 6]))
    ok = ok and weight_ok
    notes.append(f"decay_linear weights={weights.tolist()} {'ok' if weight_ok else 'MISMATCH'}")

    # safe_div by zero -> NaN (never inf, never a silent 0).
    sd = B.safe_div(_frame([[6.0, 1.0]]), _frame([[0.0, 2.0]]))
    sd_ok = bool(pd.isna(sd.iloc[0, 0])) and _close(sd.iloc[0, 1], 0.5, 1e-12)
    ok = ok and sd_ok
    notes.append(f"safe_div(6/0)={sd.iloc[0, 0]!r} safe_div(1/2)={sd.iloc[0, 1]!r} {'ok' if sd_ok else 'MISMATCH'}")

    # ts_argmax on a known ramp: window [1,2,3] -> 2, window [2,3,0] -> 1.
    ramp = _frame([[1.0], [2.0], [3.0], [0.0]])
    am = B.ts_argmax(ramp, 3)
    arg_ok = bool(np.allclose(am.iloc[2:, 0].to_numpy(), [2.0, 1.0]))
    ok = ok and arg_ok
    notes.append(f"ts_argmax(ramp,3) tail={am.iloc[:, 0].tolist()} want [nan, nan, 2, 1] {'ok' if arg_ok else 'MISMATCH'}")

    return ok, " ; ".join(notes)


# ---------------------------------------------------------------------------
# cases: IC series + group equity
# ---------------------------------------------------------------------------


def _case_ic_and_groups() -> tuple[bool, str]:
    from quantlab.factors.analysis import compute_group_equity, compute_ic_series

    panel = _synthetic_panel(rows=60)
    fwd = _forward_returns(panel, 1)

    # factor == forward return => IC == 1 on every usable date.
    perfect = compute_ic_series(fwd, fwd)
    perfect_mean = float(perfect.mean()) if not perfect.empty else float("nan")
    perfect_ok = (
        not perfect.empty
        and _close(perfect_mean, 1.0, 1e-12)
        and int((perfect.abs() - 1.0).abs().gt(1e-12).sum()) == 0
    )

    # Shuffle the factor row-by-row: the factor->instrument mapping is
    # destroyed, so the mean IC must collapse towards zero.
    rng = np.random.default_rng(0)
    values = fwd.to_numpy(dtype=float, copy=True)
    for i in range(values.shape[0]):
        row = values[i]
        mask = np.isfinite(row)
        if mask.sum() >= 2:
            row[mask] = rng.permutation(row[mask])
            values[i] = row
    shuffled = pd.DataFrame(values, index=fwd.index, columns=fwd.columns)
    noise_ic = compute_ic_series(shuffled, fwd)
    noise_mean = float(noise_ic.mean()) if not noise_ic.empty else float("nan")
    noise_ok = abs(noise_mean) < 0.25 and abs(noise_mean) < abs(perfect_mean)

    # Monotone factor + monotone constant returns => monotone group NAV.
    codes = [f"S{i}" for i in range(8)]
    dates = pd.bdate_range("2024-01-01", periods=12)
    returns = pd.DataFrame(
        np.tile(np.linspace(0.001, 0.008, 8), (12, 1)), index=dates, columns=codes
    )
    factor = pd.DataFrame(np.tile(np.arange(8, dtype=float), (12, 1)), index=dates, columns=codes)
    equity = compute_group_equity(factor, returns, 4)
    finals = [float(equity[f"Group_{i+1}"].iloc[-1]) for i in range(4)]
    monotone_ok = all(finals[i] < finals[i + 1] for i in range(3))

    ok = perfect_ok and noise_ok and monotone_ok
    return ok, (
        f"perfect IC mean={perfect_mean:.12f} n={len(perfect)} | shuffled IC mean={noise_mean:.6f} "
        f"n={len(noise_ic)} (|mean|<0.25) | group equity finals={[round(v, 5) for v in finals]} "
        f"monotone={monotone_ok}"
    )


# ---------------------------------------------------------------------------
# cases: strict bench
# ---------------------------------------------------------------------------


class _MemoryRegistry:
    """Minimal Registry-shaped object so the bench can be driven by synthetic alphas.

    ``run_bench_strict`` only needs ``list(zoo=...)``, ``get(id)`` (``.meta``)
    and ``compute(id, panel)``; this stands in for the zoo so the planted
    alpha and the pure-noise alpha can be bench-mates without writing files.
    """

    def __init__(self, entries: dict[str, dict[str, Any]]) -> None:
        from quantlab.factors.base import Alpha

        self._alphas = {
            aid: Alpha(
                id=aid,
                zoo="selftest",
                module_path=f"quantlab.factors.selftest.{aid}",
                meta={
                    "id": aid,
                    "theme": ["selftest"],
                    "formula_latex": spec["formula"],
                    "columns_required": [],
                    "extras_required": [],
                    "requires_sector": False,
                    "universe": ["equity_cn"],
                    "frequency": ["1D"],
                    "decay_horizon": 0,
                    "min_warmup_bars": 0,
                    "notes": "",
                },
            )
            for aid, spec in entries.items()
        }
        self._fns = {aid: spec["fn"] for aid, spec in entries.items()}

    def list(self, zoo: str | None = None, theme: str | None = None, universe: str | None = None) -> list[str]:
        return sorted(self._alphas)

    def get(self, alpha_id: str):  # noqa: ANN201 - Registry duck type
        return self._alphas[alpha_id]

    def compute(self, alpha_id: str, panel: dict[str, Any]) -> pd.DataFrame:
        return self._fns[alpha_id](panel)

    def health(self) -> dict[str, Any]:
        return {"loaded": len(self._alphas), "failed": 0, "errors": []}


def _case_bench_planted_vs_noise() -> tuple[bool, str]:
    from quantlab.factors.bench import run_bench_strict

    panel = _synthetic_panel(rows=60)
    fwd = _forward_returns(panel, 1)

    def planted(p: dict[str, Any]) -> pd.DataFrame:
        """A genuinely predictive factor: next-bar return + 5% noise."""
        rng = np.random.default_rng(11)
        base = p["close"].pct_change(fill_method=None).shift(-1)
        return base + pd.DataFrame(
            rng.normal(0.0, 0.001, size=base.shape), index=base.index, columns=base.columns
        )

    def noise(p: dict[str, Any]) -> pd.DataFrame:
        """Pure noise with the same envelope (no information by construction)."""
        rng = np.random.default_rng(23)
        return pd.DataFrame(
            rng.standard_normal(p["close"].shape), index=p["close"].index, columns=p["close"].columns
        )

    reg = _MemoryRegistry(
        {
            "selftest_planted": {"fn": planted, "formula": "shift(returns,-1) + noise"},
            "selftest_noise": {"fn": noise, "formula": "standard_normal"},
        }
    )
    result = run_bench_strict(
        "selftest",
        "csi300",
        "2024-2024",
        random_control=True,
        panel=panel,
        forward_returns=fwd,
        registry=reg,
    )
    if result.get("status") != "ok":
        return False, f"status={result.get('status')} error={result.get('error')}"

    rows = {row["id"]: row for row in result["rows"]}
    planted_row = rows["selftest_planted"]
    noise_row = rows["selftest_noise"]

    control_keys = {"random_ic_mean", "alpha_t_full", "alpha_t_train", "alpha_t_test", "ic_count"}
    keys_present = control_keys.issubset(planted_row)
    metric_keys = sorted(planted_row)

    ranked_by_alpha_t = sorted(result["rows"], key=lambda r: r["alpha_t_full"], reverse=True)
    rank_ids = [r["id"] for r in ranked_by_alpha_t]
    planted_above = rank_ids.index("selftest_planted") < rank_ids.index("selftest_noise")
    planted_alive = planted_row["_category"] == "confirmed_alive"
    noise_noise = noise_row["_category"] == "noise"
    t_gap = planted_row["alpha_t_full"] - noise_row["alpha_t_full"]

    ok = keys_present and planted_above and planted_alive and noise_noise and t_gap > 0
    return ok, (
        f"status=ok top-level_keys={sorted(k for k in result if k != 'meta')} | "
        f"row_metric_keys={metric_keys} | planted(ic={planted_row['ic_mean']}, ir={planted_row['ir']}, "
        f"alpha_t={planted_row['alpha_t_full']}, random_ic={planted_row['random_ic_mean']}, "
        f"cat={planted_row['_category']}) | noise(ic={noise_row['ic_mean']}, "
        f"alpha_t={noise_row['alpha_t_full']}, random_ic={noise_row['random_ic_mean']}, "
        f"cat={noise_row['_category']}) | ranking={rank_ids} | categories="
        f"alive={result['confirmed_alive']} train_only={result['train_only']} "
        f"reversed={result['reversed_strict']} noise={result['noise']}"
    )


def _case_bench_real_alpha() -> tuple[bool, str]:
    """The same strict entrypoint against the real registry, one zoo alpha."""
    from quantlab.factors.bench import run_bench_strict

    panel = _synthetic_panel(rows=60)
    result = run_bench_strict(
        "alpha101",
        "csi300",
        "2024-2024",
        random_control=True,
        n_random_seeds=3,
        panel=panel,
        alpha_ids=["alpha101_001"],
    )
    ok = result.get("status") == "ok" and len(result.get("rows", [])) == 1
    row = result["rows"][0] if result.get("rows") else {}
    return ok, (
        f"status={result.get('status')} error={result.get('error')} "
        f"n_alphas_tested={result.get('n_alphas_tested')} row="
        f"{{id={row.get('id')}, ic_mean={row.get('ic_mean')}, alpha_t_full={row.get('alpha_t_full')}, "
        f"random_ic_mean={row.get('random_ic_mean')}, category={row.get('_category')}}} "
        f"wall_seconds={result.get('wall_seconds')}"
    )


def _case_bench_no_panel() -> tuple[bool, str]:
    """Without a panel the bench must return a typed error, never touch the network."""
    from quantlab.factors.bench import run_bench_strict

    result = run_bench_strict("alpha101", "csi300", "2024-2024", random_control=True)
    ok = result.get("status") == "error" and "panel" in str(result.get("error", ""))
    return ok, f"status={result.get('status')} error={result.get('error')}"


# ---------------------------------------------------------------------------
# cases: data availability
# ---------------------------------------------------------------------------


def _case_data_availability() -> tuple[bool, str]:
    from quantlab.factors.data_availability import build_availability_contract
    from quantlab.factors.registry import SkipAlpha, get_default_registry

    reg = get_default_registry()
    panel = _synthetic_panel(rows=60)
    reduced = {k: v for k, v in panel.items() if not str(k).startswith(("fund:", "val:"))}

    # A declared input that the panel lacks must be reported unavailable.
    unavailable = "not-raised"
    try:
        reg.compute("fund_roe", reduced)
    except SkipAlpha as exc:
        unavailable = str(exc)
    except Exception as exc:  # noqa: BLE001
        unavailable = f"{type(exc).__name__}: {exc}"

    contract = build_availability_contract(
        reduced,
        universe="csi300",
        period="2024-2024",
        required_fields=["close", "volume", "val:pb", "fund:roe"],
    )
    fields = {item["field"]: item for item in contract["fields"]}
    val_pb = fields.get("val:pb", {})
    ok = (
        unavailable.startswith("fund_roe")
        and val_pb.get("status") == "failed"
        and val_pb.get("validation", {}).get("present") is False
        and bool(contract["warnings"])
        and contract["schema"] == "alpha-bench.data-availability/v1"
    )
    return ok, (
        f"missing-column -> SkipAlpha={unavailable!r} | contract.schema={contract['schema']} "
        f"adapter={contract['adapter']} val:pb.status={val_pb.get('status')} "
        f"val:pb.validation={val_pb.get('validation')} warnings={contract['warnings']}"
    )


# ---------------------------------------------------------------------------
# entrypoint
# ---------------------------------------------------------------------------


def run() -> dict[str, Any]:
    """Run every self-test case and return the report dict.

    Returns:
        ``{"ok": int, "fail": int, "cases": [{"name", "ok", "detail"}...]}``.
        Never raises: an exploding case becomes ``ok=False``.
    """
    cases: list[dict[str, Any]] = []
    _case(cases, "registry_counts", _case_registry_counts)
    _case(cases, "registry_metadata", _case_registry_metadata)
    _case(cases, "alpha_sweep", _alpha_sweep)
    _case(cases, "registry_contract", _case_registry_contract)
    _case(cases, "operators", _case_operators)
    _case(cases, "ic_and_group_equity", _case_ic_and_groups)
    _case(cases, "bench_planted_vs_noise", _case_bench_planted_vs_noise)
    _case(cases, "bench_real_alpha", _case_bench_real_alpha)
    _case(cases, "bench_requires_panel", _case_bench_no_panel)
    _case(cases, "data_availability", _case_data_availability)

    ok = sum(1 for c in cases if c["ok"])
    fail = len(cases) - ok
    return {"ok": ok, "fail": fail, "cases": cases}


if __name__ == "__main__":  # pragma: no cover — manual invocation
    import json

    report = run()
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    print(f"\nok={report['ok']} fail={report['fail']}")
