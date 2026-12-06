"""Adapt the shared drawdown analysis to bounded Risk X-Ray reports.

移植说明
--------
1. ``from src.quantlib.risk import drawdown_distribution_analysis`` 改为**惰性**导入
   ``quantlab.core.risk.drawdown_distribution_analysis``（``core`` 由并行 agent 移植，
   本文件必须能在它落地前单独 import）。core 不可用时退回到本文件内一份**语义等价**
   的本地实现（与上游 quantlib.risk 的区间切分规则逐行一致），保证区间计数/峰谷日期/
   恢复标记不随 core 是否就绪而变。
2. 新增可选参数 ``recovery_rtol``（默认值不变，仍是 ``1e-12``），使"恢复容差"这一
   行为可被显式测试与显式调参；未传时行为与上游完全一致。
"""

# 移植自 HKUDS/Vibe-Trading (MIT) — agent/backtest/risk_xray_drawdowns.py @ 2026-12-06

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

_EPISODE_LIMIT = 5
_RECOVERY_RTOL = 1e-12


def _local_drawdown_distribution_analysis(
    equity: pd.Series | np.ndarray | list[float],
) -> dict[str, Any]:
    """``quantlab.core.risk.drawdown_distribution_analysis`` 的本地等价实现（兜底用）。

    只有在 ``quantlab.core.risk`` 尚未就绪（ImportError 或导入期异常）时才会被调用。
    区间切分规则与上游 quantlib 完全一致：第 i 个观测 >= 当前峰值即视为"回到峰值"，
    若当时处于回撤中则先关闭该区间（``recovery_index``=i）再以 i 为新峰值；序列结束
    仍在回撤中则产出一个 ``recovered=False``、``recovery_index=None`` 的未恢复区间。
    """
    if not isinstance(equity, pd.Series):
        array = np.asarray(equity, dtype=float)
        if array.ndim > 1:
            raise ValueError(f"equity must be 1-D, got shape {array.shape}")
        series = pd.Series(array)
    else:
        series = equity.copy()

    series = series.astype(float)
    series = series[np.isfinite(series.to_numpy())]
    if series.empty:
        raise ValueError("equity contains no finite observation")
    values = series.to_numpy()
    if (values <= 0.0).any():
        raise ValueError("equity must be strictly positive to express drawdown as a fraction")

    n = len(values)
    running_peak = np.maximum.accumulate(values)
    dd = -(values / running_peak - 1.0)
    index = series.index

    episodes: list[dict[str, Any]] = []
    in_drawdown = False
    curr_peak_idx = 0
    curr_trough_idx = 0
    curr_max_depth = 0.0

    for i in range(n):
        if values[i] >= values[curr_peak_idx]:
            if in_drawdown:
                episodes.append(
                    {
                        "peak_index": index[curr_peak_idx],
                        "trough_index": index[curr_trough_idx],
                        "recovery_index": index[i],
                        "max_depth": float(curr_max_depth),
                        "duration": i - curr_peak_idx,
                        "recovered": True,
                    }
                )
                in_drawdown = False
            curr_peak_idx = i
            curr_trough_idx = i
            curr_max_depth = 0.0
        else:
            in_drawdown = True
            depth = dd[i]
            if depth > curr_max_depth:
                curr_max_depth = depth
                curr_trough_idx = i

    if in_drawdown:
        episodes.append(
            {
                "peak_index": index[curr_peak_idx],
                "trough_index": index[curr_trough_idx],
                "recovery_index": None,
                "max_depth": float(curr_max_depth),
                "duration": (n - 1) - curr_peak_idx,
                "recovered": False,
            }
        )

    if episodes:
        max_dd = float(max(e["max_depth"] for e in episodes))
        max_dur = int(max(e["duration"] for e in episodes))
        avg_depth = float(np.mean([e["max_depth"] for e in episodes]))
        completed = [e["duration"] for e in episodes if e["recovered"]]
        avg_dur = float(np.mean(completed)) if completed else 0.0
    else:
        max_dd = 0.0
        max_dur = 0
        avg_depth = 0.0
        avg_dur = 0.0

    return {
        "max_drawdown": max_dd,
        "max_drawdown_duration": max_dur,
        "avg_drawdown_depth": avg_depth,
        "avg_drawdown_duration": avg_dur,
        "ulcer_index": float(np.sqrt(np.mean(dd**2))),
        "pain_index": float(np.mean(dd)),
        "episode_count": len(episodes),
        "episodes": episodes,
    }


def drawdown_distribution_analysis(
    equity: pd.Series | np.ndarray | list[float],
) -> dict[str, Any]:
    """调用 ``quantlab.core.risk`` 的区间分解；core 未落地时用本地等价实现。

    惰性导入的原因：``quantlab/core`` 由另一个 agent 并行移植，本模块（以及
    ``quantlab.analysis.risk_xray``）必须在 core 尚不存在时也能 import 成功。
    返回 dict 的 key 与上游 quantlib 相同（``max_drawdown`` / ``episodes`` / …）。
    """
    try:  # pragma: no cover - 取决于并行移植进度
        from quantlab.core.risk import drawdown_distribution_analysis as _core_impl
    except Exception:  # ImportError 或 core 导入期异常：退回本地实现
        return _local_drawdown_distribution_analysis(equity)
    return _core_impl(equity)


def _label(value: object) -> str | None:
    return None if value is None else str(value)


def describe_drawdown_episodes(
    equity: pd.Series,
    *,
    initial_label: str | None,
    complete: bool,
    recovery_rtol: float = _RECOVERY_RTOL,
) -> dict[str, Any]:
    """Describe historical periods of the constant-weight wealth model.

    Args:
        equity: Compounded wealth after each observed one-bar return.
        initial_label: Observation at which the model starts with wealth 1.
        complete: Whether the shared return observations form an unbroken path.
        recovery_rtol: Relative tolerance within which a value counts as back at
            the running peak (float dust must not delay recovery by a bar).

    Returns:
        Strict-JSON-safe episode metadata. Durations count observed bars, not
        calendar days; missing or unusable paths are unavailable, not zero risk.
    """
    result: dict[str, Any] = {
        "available": True,
        "reason": None,
        "basis": "constant_weight_model",
        "duration_unit": "bars",
        "recovery_rtol": recovery_rtol,
        "total": 0,
        "limit": _EPISODE_LIMIT,
        "items": [],
        "current": None,
    }
    if not complete:
        reason = "missing_return_observations"
    elif equity.empty:
        reason = "empty_path"
    elif not np.isfinite(equity.to_numpy(dtype=float)).all():
        reason = "non_finite_wealth"
    elif (equity <= 0).any():
        reason = "non_positive_wealth"
    else:
        reason = None
    if reason is not None:
        result.update(available=False, reason=reason, total=None)
        return result

    # The shared primitive starts at its first wealth observation. Include the
    # actual model baseline so an initial loss does not disappear from its path.
    # The baseline label is composed on one *object* index: concatenating a
    # string label onto a DatetimeIndex makes pandas 3.0 coerce that label to
    # NaT, which would silently drop the model's start observation (and show a
    # NaT peak for a first-bar loss).
    path = pd.Series(
        np.concatenate(([1.0], equity.to_numpy(dtype=float))),
        index=pd.Index(
            [_label(initial_label), *[str(value) for value in equity.index]],
            dtype=object,
        ),
    )
    # Compounding noise must not delay recovery by an entire bar. Normalize
    # only values within the declared comparison tolerance of a running peak.
    values = path.to_numpy(dtype=float)
    peaks = np.maximum.accumulate(values)
    near_peak = np.isclose(values, peaks, rtol=recovery_rtol, atol=0.0)
    path = pd.Series(np.where(near_peak, peaks, values), index=path.index)
    analysis = drawdown_distribution_analysis(path)
    items = [
        {
            "peak": _label(episode["peak_index"]),
            "trough": _label(episode["trough_index"]),
            "recovery": _label(episode["recovery_index"]),
            "depth": -float(episode["max_depth"]),
            "duration_bars": int(episode["duration"]),
        }
        for episode in analysis["episodes"]
    ]
    result["total"] = len(items)
    if items and not analysis["episodes"][-1]["recovered"]:
        result["current"] = items[-1]
    result["items"] = sorted(items, key=lambda item: item["depth"])[:_EPISODE_LIMIT]
    return result
