# -*- coding: utf-8 -*-
r"""risk/position_sizing.py — ATR 风险预算仓位 / 波动率目标仓位

═══ 为什么（2026-11-28，abu 评审 P0-2）═══
abu 的 `AbuCapital`/`AbuUmpMain` 把「仓位」与「风险预算」绑定；本仓 RiskAgent 只管
单笔/集中度/总仓位上限，没有「按波动率决定买多少」。
本模块给两个纯函数：
  · `atr_size(equity, risk_pct, atr, price, atr_n=2, lot=100, max_weight=0.1)`：
    单笔风险 = equity×risk_pct，止损距离 = atr_n×ATR ⇒ 数量 = 风险/距离，再按手数取整与权重上限截断；
  · `vol_target_size(...)`：目标波动 / 资产波动 ⇒ 仓位。
边界：只算数量，不负责撮合/风控拒单（由 OMS/order_rules 负责）。
"""
from __future__ import annotations


def atr_size(equity: float, risk_pct: float, atr_value: float, price: float,
             atr_n: float = 2.0, lot: int = 100, max_weight: float = 0.10) -> int:
    try:
        equity, rp, a, px = float(equity), float(risk_pct), float(atr_value), float(price)
    except (TypeError, ValueError):
        return 0
    if equity <= 0 or rp <= 0 or a <= 0 or px <= 0:
        return 0
    stop_dist = max(1e-9, float(atr_n) * a)
    qty = (equity * rp) / stop_dist
    qty = min(qty, (equity * float(max_weight)) / px)
    lot = max(1, int(lot))
    qty = int(qty // lot) * lot
    return max(0, qty)


def vol_target_size(equity: float, target_vol: float, asset_vol: float, price: float,
                    lot: int = 100, max_weight: float = 0.10) -> int:
    try:
        equity, tv, av, px = float(equity), float(target_vol), float(asset_vol), float(price)
    except (TypeError, ValueError):
        return 0
    if equity <= 0 or tv <= 0 or av <= 0 or px <= 0:
        return 0
    weight = min(float(tv) / float(av), float(max_weight))
    lot = max(1, int(lot))
    return max(0, int((equity * weight / px) // lot) * lot)
