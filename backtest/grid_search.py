# -*- coding: utf-8 -*-
r"""backtest/grid_search.py — 通用网格搜索（参数组合 × 目标函数，并行）

═══ 为什么（2026-11-28，abu 评审 P0-3）═══
abu 的 `GridSearch.grid_search(..., read_cash, score_class, n_jobs=-1)` 把「参数网格→逐组回测→
评分排序」做成通用件；本仓只有消融/权重优化，没有通用网格。
本模块最小实现：
  · `ParameterGrid(param_grid)`：笛卡尔积（list 值）；
  · `grid_search(param_grid, objective, n_jobs=1, top_k=10, constraints=None)`：
    逐组调用 `objective(params)->float`，支持多线程；`constraints(params)->bool` 过滤；
    返回 `{best, top, n, errors}`（按 score 降序，异常组合 score=-inf 并记录）。
边界：objective 里怎么回测由调用方决定；本模块不碰数据/不写库。
"""
from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from itertools import product


class ParameterGrid:
    def __init__(self, param_grid: dict):
        if not isinstance(param_grid, dict) or not param_grid:
            raise ValueError("param_grid 必须是非空 dict")
        self.keys = list(param_grid.keys())
        self.values = [list(v) for v in param_grid.values()]
        if any(len(v) == 0 for v in self.values):
            raise ValueError("param_grid 的值不能为空")
        self._combos = [dict(zip(self.keys, combo)) for combo in product(*self.values)]

    def __iter__(self):
        return iter(self._combos)

    def __len__(self):
        return len(self._combos)

    def __getitem__(self, i):
        return self._combos[i]


def grid_search(param_grid, objective, n_jobs: int = 1, top_k: int = 10,
                constraints=None) -> dict:
    grid = param_grid if isinstance(param_grid, ParameterGrid) else ParameterGrid(param_grid)
    combos = list(grid)
    if not combos:
        raise ValueError("参数网格为空")

    def run(p):
        try:
            if constraints is not None and not constraints(p):
                return {"params": p, "score": None, "skipped": True}
            return {"params": p, "score": float(objective(p)), "skipped": False}
        except Exception as e:                                   # noqa: BLE001
            return {"params": p, "score": float("-inf"), "error": "%s: %s" % (type(e).__name__, e),
                    "skipped": False}

    workers = int(n_jobs) if int(n_jobs) > 0 else (os.cpu_count() or 1)
    if workers <= 1:
        rows = [run(p) for p in combos]
    else:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            rows = list(ex.map(run, combos))
    ranked = sorted([r for r in rows if not r.get("skipped") and r.get("score") is not None],
                    key=lambda r: r["score"], reverse=True)
    errors = [r for r in rows if "error" in r]
    return {"best": ranked[0] if ranked else None, "top": ranked[:max(1, int(top_k))],
            "n": len(ranked), "errors": errors,
            "skipped": sum(1 for r in rows if r.get("skipped"))}


def walk_forward_grid(df, date_col: str, train_dates, param_grid, train_objective,
                      n_jobs: int = 1) -> dict:
    """在给定训练日期上跑网格（供 walk-forward 每折调用）；测试由调用方另做。"""
    sub = df[df[date_col].isin(set(train_dates))]
    return grid_search(param_grid, lambda p: train_objective(sub, p), n_jobs=n_jobs)
