# -*- coding: utf-8 -*-
"""DSHQuant 因子基准适配层：真实 A 股面板 → `quantlab.factors` 严格 IC 基准。

职责边界
--------
* 取数：`quantlab.adapters.data`（bars.db 只读）。
* 计算：`quantlab.factors.bench.run_bench_strict`（含**随机对照**：把因子在
  每个截面内打乱后重算 IC，得到零假设基线；`alpha_t` = 因子 IC 均值 − 随机 IC
  均值 的 t 统计量，用以区分「真信号」与「搜索出来的」）。
* 本模块**不写库**、不改决策链、不做入池判断。基准结果只是候选筛选证据，
  入池仍需 `validation/levdstock_nine_step` 五步验收。

口径
----
* 收益：`close(qfq)` 的 `pct_change(fill_method=None)`；前瞻收益
  `close.shift(-h)/close-1`（最后 h 行为 NaN，无前视）。
* 股票池：默认 PIT 成交额前 N（`data.universe`，只用 asof 之前的数据）。
* 复权：qfq（与主引擎一致）；指数不复权（见 `data.benchmark_returns`）。
"""

from __future__ import annotations

import time
from typing import Any, Iterable, Mapping, Sequence

import pandas as pd

from quantlab.adapters import data as _data

__all__ = ["build_factor_panel", "list_zoos", "list_alphas", "run_zoo_bench", "bench_summary"]

#: 基准世界里 A 股对应 `csi300`（metadata_tag=equity_cn）。
DEFAULT_UNIVERSE = "csi300"

#: 各 zoo 的列需求（供取数时一次性把 panel 拉全）。
_EXTRA_KEYS = ("amount", "vwap", "turn", "returns")


def build_factor_panel(
    codes: Sequence[str] | None = None,
    n: int = 300,
    start: str = "2021-01-01",
    end: str | None = None,
    asof: str | None = None,
    adjust: str = "qfq",
) -> dict[str, Any]:
    """构建 alpha zoo 可用的面板（宽表 dict + `_meta`）。

    与 `data.load_panel` 同源，额外保证 `vwap`/`returns` 存在（zoo 的
    `columns_required` 里有 `vwap`，且部分 alpha 直接用 `returns`）。
    """
    panel = _data.load_panel(codes=codes, n=n, start=start, end=end, adjust=adjust, asof=asof)
    if panel.get("close") is None or panel["close"].empty:
        return panel
    if "vwap" not in panel and {"amount", "volume"}.issubset(panel):
        panel["vwap"] = panel["amount"] / panel["volume"].replace(0.0, float("nan"))
    # 上游 bench/alpha 以 DatetimeIndex 对齐做 OOS 日期比较（pandas 3 下 str 索引
    # 与 Timestamp 比较会 TypeError），适配层负责把索引统一成 DatetimeIndex。
    for k, v in list(panel.items()):
        if isinstance(v, pd.DataFrame) and not v.empty:
            try:
                panel[k] = v.set_axis(pd.to_datetime(v.index), axis=0).sort_index()
            except (TypeError, ValueError):
                pass
    meta = panel.get("_meta", {})
    panel["_meta"] = {
        **meta,
        "frequency": "1d",
        "market": "equity_cn",
        "currency": "CNY",
        "timezone": "Asia/Shanghai",
        "index_type": "DatetimeIndex",
    }
    return panel


def list_zoos() -> dict[str, int]:
    """已注册的 alpha 库 → 数量。"""
    reg = _registry()
    out: dict[str, int] = {}
    for aid in reg.list():
        alpha = reg.get(aid)
        zoo = getattr(alpha, "zoo", None) or (alpha.meta or {}).get("zoo") or "unknown"
        out[zoo] = out.get(zoo, 0) + 1
    return dict(sorted(out.items()))


def list_alphas(zoo: str | None = None) -> list[dict[str, Any]]:
    """列出 alpha 元数据（可按 zoo 过滤），供 API/前端动态渲染。"""
    reg = _registry()
    rows = []
    for aid in reg.list():
        alpha = reg.get(aid)
        meta = alpha.meta or {}
        z = getattr(alpha, "zoo", None) or meta.get("zoo") or "unknown"
        if zoo and z != zoo:
            continue
        rows.append({
            "id": meta.get("id") or aid,
            "zoo": z,
            "nickname": meta.get("nickname", "") or "",
            "theme": list(meta.get("theme", ()) or ()),
            "columns_required": list(meta.get("columns_required", ()) or ()),
            "requires_sector": bool(meta.get("requires_sector", False)),
            "min_warmup_bars": int(meta.get("min_warmup_bars", 0) or 0),
            "formula": meta.get("formula_latex", "") or "",
        })
    return rows


def _registry():
    from quantlab.factors.registry import get_default_registry

    return get_default_registry()


def run_zoo_bench(
    zoo: str = "alpha101",
    n: int = 300,
    start: str = "2021-01-01",
    end: str | None = None,
    asof: str | None = None,
    *,
    universe: str = DEFAULT_UNIVERSE,
    horizon: int = 1,
    top: int = 20,
    alpha_ids: Iterable[str] | None = None,
    random_control: bool = True,
    n_random_seeds: int = 5,
    oos_ratio: float | None = 0.7,
    oos_date: str | None = None,
    codes: Sequence[str] | None = None,
) -> dict[str, Any]:
    """在真实 A 股面板上跑某个 alpha 库的严格 IC 基准。

    参数
    ----
    zoo           : `alpha101` / `gtja191` / `qlib158` / `academic` / `fundamental`
    n             : 股票池大小（PIT 成交额前 n），`codes` 给出时以 `codes` 为准
    horizon       : 前瞻收益天数（1 = 次日）
    oos_ratio     : 训练/测试按**时间比例**切分（0.7 = 前 70% 训练）；None 关闭 OOS 门
    oos_date      : 直接给 OOS 起始日期（与 `oos_ratio` 二选一，优先）
    random_control: 是否计算随机对照（强烈建议 True，否则 `alpha_t` 无意义）

    返回
    ----
    bench 原始结果（JSON 安全）+ `inputs` 段（数据区间/池/耗时/口径）。
    """
    t0 = time.time()
    panel = build_factor_panel(codes=codes, n=n, start=start, end=end, asof=asof)
    close = panel.get("close")
    if close is None or close.empty:
        return {"status": "error", "error": "面板为空（bars.db 不可用或无数据）",
                "zoo": zoo, "universe": universe}
    period = "%s..%s" % (str(close.index[0]), str(close.index[-1]))
    fwd = _data.forward_returns(close, horizon=horizon)

    from quantlab.factors.bench import run_bench_strict

    kw: dict[str, Any] = dict(
        random_control=bool(random_control),
        panel=panel,
        forward_returns=fwd,
        n_random_seeds=int(n_random_seeds),
        horizon=int(horizon),
        top=int(top),
    )
    if alpha_ids:
        kw["alpha_ids"] = list(alpha_ids)
    # 上游语义：`oos_split` 与 `training_cutoff` 都是**日期串**且互斥。
    if oos_date:
        kw["oos_split"] = str(oos_date)
    elif oos_ratio is not None:
        frac = float(oos_ratio)
        if not 0.0 < frac < 1.0:
            raise ValueError("oos_ratio 必须在 (0,1) 之间")
        cut = int(len(close) * frac)
        kw["training_cutoff"] = str(close.index[max(0, min(cut, len(close) - 1))])

    res = run_bench_strict(zoo=zoo, universe=universe, period=period, **kw)
    res = _jsonable(res)
    res.setdefault("inputs", {})
    res["inputs"].update({
        "source": "bars.db(qfq)",
        "codes": int(close.shape[1]),
        "bars": int(close.shape[0]),
        "period": period,
        "horizon": int(horizon),
        "return_basis": "close.pct_change(qfq) / forward close.shift(-h)",
        "universe": universe,
        "pool": "amount_top%d" % n if not codes else "explicit",
        "elapsed_s": round(time.time() - t0, 2),
    })
    return res


def bench_summary(res: Mapping[str, Any], top_k: int = 10) -> dict[str, Any]:
    """把 bench 原始结果压成前端/CLI 易读的摘要（不丢关键证据）。

    注意上游计数键是**整数**（`confirmed_alive`/`train_only`/`noise`/
    `reversed_strict`/`alive`/`dead`），明细在 `rows` 里。
    """
    rows = res.get("rows") or []

    def _f(r: Mapping[str, Any]) -> float:
        try:
            return float(r.get("alpha_t_full") if r.get("alpha_t_full") is not None else 0.0)
        except (TypeError, ValueError):
            return 0.0

    ordered = sorted([r for r in rows if isinstance(r, Mapping)], key=_f, reverse=True)
    return {
        "zoo": res.get("zoo"),
        "universe": res.get("universe"),
        "period": res.get("period"),
        "status": res.get("status"),
        "n_alphas_tested": res.get("n_alphas_tested"),
        "n_skipped": res.get("n_skipped"),
        "counts": {
            "confirmed_alive": int(res.get("confirmed_alive") or 0),
            "train_only": int(res.get("train_only") or 0),
            "noise": int(res.get("noise") or 0),
            "reversed_strict": int(res.get("reversed_strict") or 0),
            "alive": int(res.get("alive") or 0),
            "dead": int(res.get("dead") or 0),
        },
        "top": [
            {k: r.get(k) for k in ("id", "alpha_t_full", "alpha_t_train", "alpha_t_test",
                                   "ic_mean", "ir", "random_ic_mean", "ic_count",
                                   "_category", "category", "theme")}
            for r in ordered[: int(top_k)]
        ],
        "by_theme": res.get("by_theme"),
        "random_control": res.get("random_control"),
        "n_random_seeds": res.get("n_random_seeds"),
        "oos_split": res.get("oos_split"),
        "training_cutoff": res.get("training_cutoff"),
        "alpha_t_threshold": res.get("alpha_t_threshold"),
        "inputs": res.get("inputs"),
        "wall_seconds": res.get("wall_seconds"),
        "error": res.get("error"),
    }


_TYPES = (str, int, float, bool, type(None))


def _jsonable(obj: Any) -> Any:
    """把 pandas/numpy 结构转成可 JSON 序列化的对象（不改数值）。"""
    import numpy as np

    if isinstance(obj, Mapping):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, (pd.DataFrame, pd.Series)):
        return _jsonable(obj.to_dict())
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating,)):
        f = float(obj)
        return f if f == f and f not in (float("inf"), float("-inf")) else None
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    if isinstance(obj, _TYPES):
        return obj
    return str(obj)
