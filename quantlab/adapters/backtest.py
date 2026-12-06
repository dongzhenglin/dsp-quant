# -*- coding: utf-8 -*-
"""DSHQuant 回测深度体检适配层。

输入是**主引擎既有产出**（`backtest/bt_runner.run_backtest` 或
`output/backtest_archive/latest_*.json` 的 `returns` 序列），本模块不改撮合、
不改成本、不重跑引擎，只把 `quantlab.analysis` / `quantlab.core` 的诊断能力
挂上去：

    metrics          完整绩效指标（omega/tail/skew/kurt/tracking_error/beta…）
    drawdown         回撤区间（peak/trough/recovery/duration，最深的 5 段 + 未收复段）
    tail             历史 VaR/CVaR、Ulcer/Pain
    bootstrap        Sharpe 的自助法置信区间
    walk_forward     滚动窗口（样本内/样本外分段）
    monte_carlo      交易重排的蒙特卡洛（**需要逐笔交易**，缺交易时明确跳过）
    deflated_sharpe  多重检验校正后的 Sharpe（需要诚实记录搜索次数 n_trials）
    regime           市场状态时间线（需要基准价格，可选）

数据边界（不可越过）
--------------------
* 成本、成交、涨跌停、T+1 全部来自主引擎；本模块**不重算**。
* 收益序列的口径由归档文件决定（主引擎：`returns` 为日收益，`benchmark` 为基准日收益）。
* 缺数据一律**显式不可用**（`available: false` + `reason`），不返回 0 冒充健康。
"""

from __future__ import annotations

import json
import math
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd

from quantlab.adapters import data as _data

REPO_ROOT = _data.REPO_ROOT
ARCHIVE_DIR = REPO_ROOT / "output" / "backtest_archive"
OUT_DIR = REPO_ROOT / "output" / "quantlab"

__all__ = [
    "ARCHIVE_DIR", "OUT_DIR", "list_archives", "load_archive", "equity_curve",
    "deep_check", "deep_check_archive", "risk_xray_basket", "pbo_across",
]

#: 归档里的 `returns`/`benchmark` 是**日收益**，与主引擎 `_annual_factor` 一致。
DEFAULT_BARS_PER_YEAR = 252


# ── 归档读写 ────────────────────────────────────────────────────────────────


def list_archives() -> dict[str, Any]:
    """列出 `output/backtest_archive` 的 latest/history（只读，不建目录）。"""
    if not ARCHIVE_DIR.is_dir():
        return {"latest": [], "history": []}
    latest = []
    for p in sorted(ARCHIVE_DIR.glob("latest_*.json")):
        try:
            payload = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        latest.append({
            "key": payload.get("key") or p.stem.removeprefix("latest_"),
            "name": payload.get("name"),
            "strategy": payload.get("strategy"),
            "params": payload.get("params"),
            "generated_at": payload.get("generated_at"),
            "file": p.name,
            "n_returns": len(payload.get("returns") or []),
            "metrics": payload.get("metrics"),
        })
    history = [
        {"file": p.name, "mtime": datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="seconds")}
        for p in sorted(ARCHIVE_DIR.glob("*.json"), key=lambda q: q.stat().st_mtime, reverse=True)
        if not p.name.startswith("latest_")
    ][:50]
    return {"latest": latest, "history": history}


def load_archive(key_or_path: str) -> dict[str, Any]:
    """按 key（`latest_<key>.json`）或路径读归档。"""
    p = Path(key_or_path)
    if not p.is_file():
        cand = ARCHIVE_DIR / f"latest_{key_or_path}.json"
        if not cand.is_file():
            raise FileNotFoundError(f"归档不存在：{key_or_path}（尝试过 {p} 与 {cand}）")
        p = cand
    return json.loads(p.read_text(encoding="utf-8"))


def split_series(entries: Sequence[Any] | None) -> tuple[list[str] | None, list[float] | None]:
    """归档里的序列元素可能是 `{"date","ret"}` 或裸浮点数，统一成 (dates, rets)。

    DSHQuant `bt_report.archive()` 写的是 `[{"date": "2021-01-04", "ret": 0.0135}, …]`；
    Vibe 风格的调用方可能直接给浮点数组。两种都接受。
    """
    if not entries:
        return None, None
    first = entries[0]
    if isinstance(first, Mapping):
        dates = [str(e.get("date"))[:10] for e in entries]
        rets = [float(e.get("ret")) for e in entries]
        return dates, rets
    return None, [float(x) for x in entries]


def equity_curve(returns: Sequence[float], dates: Sequence[str] | None = None,
                 initial_cash: float = 1.0) -> pd.Series:
    """由日收益序列重建净值曲线（`initial_cash * prod(1+r)`）。

    索引优先用显式 `dates`；否则按 A 股交易日历从末端对齐（长度不足时退回整数索引，
    并在 `deep_check` 的 `inputs.index_source` 里标注）。
    """
    r = pd.Series(list(returns), dtype="float64")
    nav = float(initial_cash) * (1.0 + r.fillna(0.0)).cumprod()
    if dates is not None and len(dates) == len(nav):
        idx = [str(d)[:10] for d in dates]
        nav.index = pd.Index(idx, name="date")
        return nav.astype(float)
    return nav.astype(float)


# ── 主检查 ──────────────────────────────────────────────────────────────────


def deep_check(
    returns: Sequence[float],
    benchmark: Sequence[float] | None = None,
    dates: Sequence[str] | None = None,
    *,
    trades: Sequence[Any] | None = None,
    initial_cash: float = 1.0,
    bars_per_year: int | None = DEFAULT_BARS_PER_YEAR,
    n_bootstrap: int = 1000,
    n_simulations: int = 1000,
    n_trials: int = 1,
    trial_sharpe_std: float = 0.05,
    n_windows: int = 5,
    seed: int = 42,
    regime_prices: Mapping[str, pd.DataFrame] | None = None,
    label: str = "",
) -> dict[str, Any]:
    """对一条收益序列跑全套体检。返回严格 JSON 安全的 dict。"""
    t0 = time.time()
    if returns is None or len(returns) == 0:
        return {"ok": False, "error": "空收益序列", "label": label}

    from quantlab.analysis.metrics import calc_metrics
    from quantlab.analysis.validation import (bootstrap_sharpe_ci, monte_carlo_test,
                                              walk_forward_analysis)
    from quantlab.analysis.drawdowns import describe_drawdown_episodes
    from quantlab.core.risk import max_drawdown_analysis

    r = pd.Series(list(returns), dtype="float64")
    index_source = "explicit"
    if dates is not None and len(dates) == len(r):
        idx = [str(d)[:10] for d in dates]
        index_source = "explicit"
    else:
        days = _data.trading_days("20150101", "20991231")
        if len(days) >= len(r):
            idx = list(days[-len(r):])
            index_source = "trading_calendar_aligned_tail"
        else:
            idx = [str(i) for i in range(len(r))]
            index_source = "integer"
    r.index = pd.Index(idx, name="date")
    nav = float(initial_cash) * (1.0 + r.fillna(0.0)).cumprod()

    bench_ret = None
    if benchmark is not None and len(benchmark) == len(r):
        bench_ret = pd.Series(list(benchmark), dtype="float64", index=r.index)

    trade_list = list(trades or [])
    bpy = int(bars_per_year) if bars_per_year else None

    out: dict[str, Any] = {
        "ok": True,
        "label": label,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "inputs": {
            "n_bars": int(len(r)),
            "start": str(r.index[0]),
            "end": str(r.index[-1]),
            "initial_cash": float(initial_cash),
            "bars_per_year": bpy,
            "index_source": index_source,
            "benchmark": bench_ret is not None,
            "trades": len(trade_list),
        },
    }

    # 1) 指标
    try:
        out["metrics"] = _jsonable(calc_metrics(nav, trade_list, float(initial_cash),
                                                bpy if bpy else None, bench_ret))
    except Exception as exc:  # noqa: BLE001
        out["metrics"] = {"available": False, "reason": f"{type(exc).__name__}: {exc}"}

    # 2) 回撤区间 + 摘要
    try:
        episodes = describe_drawdown_episodes(nav, initial_label="start", complete=True)
        out["drawdown"] = {
            "available": True,
            "episodes": _jsonable(episodes),
            "summary": _jsonable(max_drawdown_analysis(nav)),
        }
    except Exception as exc:  # noqa: BLE001
        out["drawdown"] = {"available": False, "reason": f"{type(exc).__name__}: {exc}"}

    # 3) 尾部风险
    try:
        from quantlab.core.risk import historical_cvar, historical_var, pain_index, ulcer_index

        rr = r.dropna().to_numpy()
        out["tail"] = {
            "available": True,
            "var_95": float(historical_var(rr, 0.95)),
            "var_99": float(historical_var(rr, 0.99)),
            "cvar_95": float(historical_cvar(rr, 0.95)),
            "cvar_99": float(historical_cvar(rr, 0.99)),
            "ulcer_index": float(ulcer_index(nav)),
            "pain_index": float(pain_index(nav)),
            "note": "VaR/CVaR 为**正数=亏损**的历史分位数口径（日频，未年化）",
        }
    except Exception as exc:  # noqa: BLE001
        out["tail"] = {"available": False, "reason": f"{type(exc).__name__}: {exc}"}

    # 4) 自助法
    try:
        out["bootstrap"] = _jsonable(bootstrap_sharpe_ci(nav, n_bootstrap=int(n_bootstrap),
                                                        bars_per_year=bpy or DEFAULT_BARS_PER_YEAR,
                                                        seed=int(seed),
                                                        initial_capital=float(initial_cash)))
    except Exception as exc:  # noqa: BLE001
        out["bootstrap"] = {"available": False, "reason": f"{type(exc).__name__}: {exc}"}

    # 5) 滚动窗口
    try:
        out["walk_forward"] = _jsonable(walk_forward_analysis(
            nav, trade_list, n_windows=int(n_windows),
            bars_per_year=bpy or DEFAULT_BARS_PER_YEAR,
            initial_capital=float(initial_cash)))
    except Exception as exc:  # noqa: BLE001
        out["walk_forward"] = {"available": False, "reason": f"{type(exc).__name__}: {exc}"}

    # 6) 蒙特卡洛（需要逐笔交易）
    if trade_list:
        try:
            out["monte_carlo"] = _jsonable(monte_carlo_test(
                trade_list, float(initial_cash), n_simulations=int(n_simulations),
                seed=int(seed), bars_per_year=bpy or DEFAULT_BARS_PER_YEAR))
        except Exception as exc:  # noqa: BLE001
            out["monte_carlo"] = {"available": False, "reason": f"{type(exc).__name__}: {exc}"}
    else:
        out["monte_carlo"] = {
            "available": False,
            "reason": "归档只存日收益、没有逐笔交易；蒙卡需要 trades（用 run_and_deep_check 走主引擎可拿到）",
        }

    # 7) 多重检验（DSR）
    try:
        from quantlab.core.multipletesting import deflated_sharpe_ratio, sharpe_ratio

        rr = r.dropna().to_numpy()
        sr = float(sharpe_ratio(rr))
        s = pd.Series(rr)
        excess_kurt = float(s.kurt()) if len(rr) >= 4 else 0.0
        if not math.isfinite(excess_kurt):
            excess_kurt = 0.0
        d = deflated_sharpe_ratio(
            observed_sharpe=sr, n_trials=max(1, int(n_trials)), n_observations=len(rr),
            trial_sharpe_std=float(trial_sharpe_std),
            skew=float(s.skew()) if len(rr) >= 3 and math.isfinite(float(s.skew())) else 0.0,
            kurtosis=excess_kurt + 3.0,  # 上游要**非超额**峰度
        )
        out["deflated_sharpe"] = _jsonable(d)
        out["deflated_sharpe"]["sharpe_per_bar"] = sr
        out["deflated_sharpe"]["note"] = (
            "per-observation Sharpe；n_trials 必须如实填搜索过的策略/参数组合数，"
            "填 1 等于不校正")
    except Exception as exc:  # noqa: BLE001
        out["deflated_sharpe"] = {"available": False, "reason": f"{type(exc).__name__}: {exc}"}

    # 8) 市场状态（需要 ≥2 个标的的价格面板：相关性 regime 是横截面概念）
    if regime_prices:
        try:
            from quantlab.analysis.regime import compute_regime_timeline

            frames = {str(k): v for k, v in dict(regime_prices).items()}
            n_days = min(len(v) for v in frames.values()) if frames else 0
            tl = compute_regime_timeline(list(frames), days=int(n_days),
                                         price_series=frames)
            out["regime"] = _jsonable(tl)
        except Exception as exc:  # noqa: BLE001
            out["regime"] = {"available": False, "reason": f"{type(exc).__name__}: {exc}"}
    else:
        out["regime"] = {
            "available": False,
            "reason": "市场状态时间线是横截面概念，需要 ≥2 个标的的价格面板；"
                      "传 regime_prices={'hs300': df, 'zz500': df} 才会计算",
        }

    out["elapsed_s"] = round(time.time() - t0, 2)
    return _jsonable(out)


def deep_check_archive(
    key: str,
    *,
    write: bool = True,
    n_trials: int = 1,
    out_dir: Path | str | None = None,
) -> dict[str, Any]:
    """对 `output/backtest_archive/latest_<key>.json` 跑体检，可落盘留档。"""
    payload = load_archive(key)
    dates, rets = split_series(payload.get("returns"))
    _, bench = split_series(payload.get("benchmark"))
    out = deep_check(rets or [], bench, dates=dates, trades=None,
                     label=payload.get("key") or key, n_trials=n_trials)
    out["archive"] = {
        "key": payload.get("key"),
        "name": payload.get("name"),
        "title": payload.get("title"),
        "strategy": payload.get("strategy"),
        "category": payload.get("category"),
        "verdict": payload.get("verdict"),
        "factors": payload.get("factors"),
        "params": payload.get("params"),
        "generated_at": payload.get("generated_at"),
        "caveats": payload.get("caveats"),
        "engine_metrics": payload.get("metrics"),
    }
    if write and out.get("ok"):
        d = Path(out_dir) if out_dir else OUT_DIR
        d.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        safe = str(payload.get("key") or key).replace("/", "_").replace("\\", "_")
        p = d / f"deepcheck_{safe}_{stamp}.json"
        p.write_text(json.dumps(out, ensure_ascii=False, indent=1, allow_nan=False), encoding="utf-8")
        out["written_to"] = str(p)
    return out


def risk_xray_basket(
    weights: Mapping[str, float],
    start: str = "2021-01-01",
    end: str | None = None,
    *,
    periods_per_year: int = 252,
    write: bool = False,
) -> dict[str, Any]:
    """对**给定权重篮子**做风险透视（回撤区间 + 逐标的波动贡献 + 相关性）。

    `weights` 例：`{"600519.SH": 0.2, "000001.SZ": 0.2, ...}`。
    数据取 bars.db qfq 收盘；只用篮子里的标的。
    """
    codes = [c for c, w in weights.items() if abs(float(w)) > 0.0]
    if not codes:
        return {"ok": False, "error": "权重全为 0"}
    panel = _data.read_panel(codes, start, end or _data.trading_days("20150101", "20991231")[-1],
                             fields=("close",))
    closes = panel.get("close")
    if closes is None or closes.empty:
        return {"ok": False, "error": "无收盘价数据"}
    from quantlab.analysis.risk_xray import compute_risk_xray

    try:
        rep = compute_risk_xray(closes, {k: float(v) for k, v in weights.items()},
                                periods_per_year=periods_per_year)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    out = {"ok": True, "weights": dict(weights), "report": _jsonable(rep),
           "inputs": {"codes": codes, "start": str(closes.index[0]), "end": str(closes.index[-1]),
                      "periods_per_year": periods_per_year}}
    if write:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        p = OUT_DIR / f"riskxray_{stamp}.json"
        p.write_text(json.dumps(out, ensure_ascii=False, indent=1, allow_nan=False), encoding="utf-8")
        out["written_to"] = str(p)
    return out


def regime_timeline(
    names: Sequence[str] = ("hs300", "zz500", "zz1000"),
    start: str = "2022-01-01",
    end: str | None = None,
    *,
    corr_window: int = 60,
    edge_threshold: float = 0.5,
) -> dict[str, Any]:
    """用**指数**（bars.db，不复权）跑市场状态时间线（相关性 regime）。

    这是横截面概念：至少两个指数才有意义。实测可用：`hs300`(SH.000300)、
    `zz500`(SH.000905)、`zz1000`(SH.000852)。
    """
    end = end or _data.trading_days("20150101", "20991231")[-1]
    frames: dict[str, pd.DataFrame] = {}
    used: list[str] = []
    for nm in names:
        s = _data.benchmark_returns(nm, start, end)
        if s is None or len(s) < max(80, corr_window + 20):
            continue
        frames[str(nm)] = pd.DataFrame(
            {"close": (1.0 + s.fillna(0.0)).cumprod().to_numpy()},
            index=pd.to_datetime(s.index),
        )
        frames[str(nm)].index.name = "trade_date"
        used.append(str(nm))
    if len(frames) < 2:
        return {"available": False,
                "reason": f"可用指数不足 2 个（实际 {used}）",
                "requested": list(names)}
    from quantlab.analysis.regime import compute_regime_timeline

    out = compute_regime_timeline(used, days=min(len(f) for f in frames.values()),
                                  corr_window=int(corr_window),
                                  edge_threshold=float(edge_threshold),
                                  price_series=frames)
    res = _jsonable(out)
    res["inputs"] = {"names": used, "start": start, "end": end,
                     "source": "bars.db(adjust=none)"}
    return res


def pbo_across(returns_by_name: Mapping[str, Sequence[float]], n_blocks: int = 16) -> dict[str, Any]:
    """多策略 PBO（CSCV）：把一组策略的日收益矩阵交给 `risk/pbo` 同源算法。

    注意：本项目 `risk/pbo.py` 已有 `pbo_cscv`；这里用 `quantlab.core` 的实现，
    两者口径一致（都是 CSCV），可互为交叉验证。
    """
    if len(returns_by_name) < 2:
        return {"ok": False, "error": "PBO 至少需要 2 个策略"}
    lens = [len(v) for v in returns_by_name.values()]
    n = min(lens)
    mat = pd.DataFrame({k: list(v)[:n] for k, v in returns_by_name.items()})
    from quantlab.core.multipletesting import probability_of_backtest_overfitting

    res = probability_of_backtest_overfitting(mat, n_blocks=n_blocks)
    return _jsonable({"ok": True, "pbo": res, "n_obs": n, "n_strategies": mat.shape[1]})


# ── JSON 安全 ───────────────────────────────────────────────────────────────


def _jsonable(obj: Any) -> Any:
    if isinstance(obj, Mapping):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, (pd.DataFrame, pd.Series)):
        return _jsonable(obj.to_dict())
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    if isinstance(obj, (np.floating, float)):
        f = float(obj)
        return f if math.isfinite(f) else None
    if isinstance(obj, (str, int, bool)) or obj is None:
        return obj
    # dataclass / 带 as_dict 的结果对象（core/analysis 返回的 *Result）
    if hasattr(obj, "__dataclass_fields__"):
        import dataclasses

        return _jsonable(dataclasses.asdict(obj))
    if hasattr(obj, "as_dict") and callable(obj.as_dict):
        return _jsonable(obj.as_dict())
    if hasattr(obj, "__dict__"):
        return _jsonable({k: v for k, v in vars(obj).items() if not k.startswith("_")})
    return str(obj)
