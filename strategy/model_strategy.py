# -*- coding: utf-8 -*-
r"""strategy/model_strategy.py — 模型打分策略（横截面 topN → 目标持仓）

═══ 为什么（2026-11-28，Qbot 评审 P1-1）═══
R706 有了模型训练/注册，但预测还接不回策略；本模块把「模型分数 → topN → 买卖差量」钉成
`CtaTemplate` 子类，回测/模拟盘共用：
  · `select(scores)`：按分数降序、`min_score` 过滤、取 `topn`；
  · `target_weights(scores)`：等权；
  · `rebalance_orders(scores, positions, prices)`：对目标组合与当前持仓做差量，生成 buy/sell 请求；
  · 继承 `CtaTemplate` 的 parameters/variables/持久化（`save_vars/load_vars`）。

用法：
    s = ModelStrategy(topn=5)
    s.engine = paper_gateway
    s.code = "PANEL"                     # 横截面策略，code 仅作标识
    s.rebalance_orders(scores, positions, prices)
"""
from __future__ import annotations

from strategy.template import CtaTemplate


class ModelStrategy(CtaTemplate):
    parameters = ["topn", "min_score", "lot"]
    variables = ["last_date", "n_rebalance"]
    code = "PANEL"

    def __init__(self, engine=None, name: str = "", topn: int = 5,
                 min_score: float = -1e18, lot: int = 100):
        super().__init__(engine=engine, name=name)
        self.topn = int(topn)
        self.min_score = float(min_score)
        self.lot = int(lot)

    def select(self, scores: dict) -> list:
        items = [(str(k), float(v)) for k, v in (scores or {}).items()
                 if v is not None and float(v) >= self.min_score]
        items.sort(key=lambda x: x[1], reverse=True)
        return [k for k, _ in items[:max(0, self.topn)]]

    def target_weights(self, scores: dict) -> dict:
        codes = self.select(scores)
        if not codes:
            return {}
        w = 1.0 / len(codes)
        return {c: w for c in codes}

    def rebalance_orders(self, scores: dict, positions: dict, prices: dict,
                         date: str = "") -> list:
        """positions: {code: qty}；prices: {code: price}；返回 [{code,side,price,qty}]。"""
        targets = self.select(scores)
        held = {str(k): float(v) for k, v in (positions or {}).items() if float(v) > 0}
        orders = []
        for code in targets:
            px = float((prices or {}).get(code) or 0.0)
            if px <= 0:
                continue
            if held.get(code, 0.0) <= 0:
                orders.append({"code": code, "side": "buy", "price": px, "qty": float(self.lot)})
        tset = set(targets)
        for code, qty in held.items():
            if code in tset:
                continue
            px = float((prices or {}).get(code) or 0.0)
            if px > 0 and qty > 0:
                orders.append({"code": code, "side": "sell", "price": px, "qty": qty})
        self.last_date = date or self.last_date
        self.n_rebalance = int(self.n_rebalance or 0) + 1
        return orders
