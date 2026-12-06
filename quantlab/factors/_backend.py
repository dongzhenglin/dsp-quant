"""bottleneck 可选加速后端（DSHQuant 移植版：缺 bottleneck 时纯 pandas/numpy 回退）。

上游把 C 编译的移动窗口算子（``move_argmax`` / ``move_argmin``）交给
bottleneck，比 ``pandas.rolling().apply()`` 快 100-350 倍。**DSHQuant 的 venv
没有装 bottleneck，也不允许 pip install**，所以本模块的默认路径就是纯
pandas/numpy 回退：``HAS_BOTTLENECK`` 恒为 False，``bn`` 恒为 None，
``base.py`` 里 ``if HAS_BOTTLENECK:`` 的分支永不进入，走的是上游同款
``rolling(...).apply(..., raw=True)`` 回退实现 —— 结果完全一致，只是慢。

设计约束（相对上游的两处改动，均为去依赖，不改语义）：

1. 上游在这里 ``from src.config.accessor import get_env_config`` 读
   ``VIBE_TRADING_DISABLE_BOTTLENECK`` 开关（会拉起整个上游配置系统）。
   DSHQuant 没有那套配置层，改为直接读同名环境变量：
   ``VIBE_TRADING_DISABLE_BOTTLENECK=1`` 强制走回退路径，
   ``VIBE_TRADING_DISABLE_BOTTLENECK=0``（默认）在装了 bottleneck 的环境里
   自动启用加速。**任何情况下都不会 import 失败**：缺 bottleneck 只是回退。
2. ``HAS_BOTTLENECK`` / ``bn`` 仍然惰性解析（模块级 ``__getattr__``），
   因此 import 本模块不触发任何第三方导入，也没有 import 期 IO。

``bn.move_rank`` 用的是 Spearman 秩相关，和 ``ts_rank`` 的百分位秩不同，
所以 ``ts_rank`` 从一开始就不走 bottleneck（上游注释同样如此），这里继续用
numpy ``sliding_window_view``。
"""
# 移植自 HKUDS/Vibe-Trading (MIT) — agent/src/factors/_backend.py @ 2026-12-06

from __future__ import annotations

import os
from typing import Any

# numpy sliding_window_view — always available (numpy >= 1.20)
from numpy.lib.stride_tricks import sliding_window_view

__all__ = ["HAS_BOTTLENECK", "bn", "sliding_window_view"]

#: 强制关闭 bottleneck 加速的环境变量（上游同名开关的 DSHQuant 替身）。
DISABLE_ENV_VAR = "VIBE_TRADING_DISABLE_BOTTLENECK"

# ---------------------------------------------------------------------------
# Lazy bottleneck initialisation
# ---------------------------------------------------------------------------

_bn_initialised: bool = False
_has_bottleneck: bool = False
_bn_module: Any = None


def _env_disabled() -> bool:
    """Return True when ``VIBE_TRADING_DISABLE_BOTTLENECK`` says to fall back."""
    raw = os.environ.get(DISABLE_ENV_VAR, "")
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _ensure_bottleneck() -> None:
    """Attempt to import bottleneck on first access (never raises).

    The env-var rail is read lazily so a caller can flip it before the first
    factor computation without touching this module's import path. When
    bottleneck is absent — DSHQuant's default — the pandas/numpy fallback in
    :mod:`quantlab.factors.base` is used instead.
    """
    global _bn_initialised, _has_bottleneck, _bn_module  # noqa: PLW0603
    if _bn_initialised:
        return
    _bn_initialised = True
    if _env_disabled():
        return
    try:
        import bottleneck as _bn
    except Exception:  # noqa: BLE001 — any import failure means "fall back"
        return
    _bn_module = _bn
    _has_bottleneck = True


def __getattr__(name: str) -> Any:
    """Lazily resolve ``HAS_BOTTLENECK`` and ``bn`` on first attribute access."""
    if name == "HAS_BOTTLENECK":
        _ensure_bottleneck()
        return _has_bottleneck
    if name == "bn":
        _ensure_bottleneck()
        return _bn_module
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
