# -*- coding: utf-8 -*-
r"""strategy/template.py — CTA 策略模板（参数/变量持久化 + target_pos）

═══ 为什么（2026-11-28，vnpy 评审 P1-1）═══
vnpy `CtaTemplate` 用 `parameters`/`variables` 两个类属性，把"可调参数"和"运行时状态"
分开，重启时恢复 variables（entry/peak/inited/trading/pos），策略只写 on_init/on_bar。
DSH 的策略是 dict/函数，重启即丢运行时状态；本模块给一个**最小模板**：
  · `parameters`（类属性名列表）+ `get_parameters()`；
  · `variables`（运行时状态名列表，自动含 inited/trading/pos）+ `get_variables()`；
  · `buy/sell`（走注入的 engine.send_order）+ `target_pos(target, price)`（差分下单）；
  · `save_vars()/load_vars()`：JSON 落 `logs/strategy_vars/<name>.json`，重启恢复。

子类实现 `on_bar(bar)` 即可；engine 需提供 `send_order(req)->order_id`（PaperGateway 即满足）。
"""
from __future__ import annotations

import json
from abc import ABC
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
VAR_DIR = BASE / "logs" / "strategy_vars"


class CtaTemplate(ABC):
    parameters: list = []
    variables: list = []
    code: str = ""

    def __init__(self, engine=None, name: str = ""):
        self.engine = engine
        self.name = str(name or self.__class__.__name__)
        self.inited = False
        self.trading = False
        self.pos = 0.0
        # variables 的副本（避免多实例互相污染），并补齐缺失属性
        self.variables = list(self.variables)
        _defaults = {"inited": False, "trading": False, "pos": 0.0}
        for v in self.variables:
            if not hasattr(self, v):
                setattr(self, v, _defaults.get(v, None))
        for v, dv in _defaults.items():
            if v not in self.variables:
                self.variables.insert(0, v)
            if not hasattr(self, v):
                setattr(self, v, dv)
        for p in self.parameters:
            if not hasattr(self, p):
                setattr(self, p, 0)

    # ---------- 参数/变量 ----------
    def update_setting(self, setting: dict) -> None:
        for k, v in (setting or {}).items():
            if k in self.parameters:
                setattr(self, k, v)

    def get_parameters(self) -> dict:
        return {p: getattr(self, p) for p in self.parameters}

    def get_variables(self) -> dict:
        return {v: getattr(self, v) for v in self.variables}

    # ---------- 生命周期（子类覆写） ----------
    def on_init(self) -> None:
        pass

    def on_start(self) -> None:
        self.trading = True

    def on_stop(self) -> None:
        self.trading = False

    def on_bar(self, bar) -> None:
        pass

    # ---------- 下单 ----------
    def _send(self, side: str, price: float, volume: float) -> list:
        if not self.engine or volume <= 0:
            return []
        req = {"code": self.code, "side": side, "price": float(price), "qty": float(volume)}
        oid = self.engine.send_order(req)
        return [oid] if oid else []

    def buy(self, price: float, volume: float) -> list:
        return self._send("buy", price, volume)

    def sell(self, price: float, volume: float) -> list:
        return self._send("sell", price, volume)

    def target_pos(self, target: float, price: float) -> list:
        """把持仓调到 target（A 股整数股）：delta>0 买、delta<0 卖。"""
        delta = float(target) - float(self.pos or 0.0)
        if delta > 0:
            return self.buy(price, delta)
        if delta < 0:
            return self.sell(price, -delta)
        return []

    def on_trade(self, trade: dict) -> None:
        """默认：按成交方向更新 pos（buy +qty / sell -qty）。"""
        try:
            q = float(trade.get("qty") or 0.0)
            side = str(trade.get("side") or "").lower()
            self.pos = float(self.pos or 0.0) + (q if side == "buy" else -q)
        except Exception:                                        # noqa: BLE001
            pass

    # ---------- 变量持久化 ----------
    def var_path(self, path=None) -> Path:
        return Path(path) if path else (VAR_DIR / ("%s.json" % self.name))

    def save_vars(self, path=None) -> Path:
        p = self.var_path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(self.get_variables(), ensure_ascii=False, indent=1), encoding="utf-8")
        return p

    def load_vars(self, path=None) -> dict:
        p = self.var_path(path)
        if not p.exists():
            return {}
        data = json.loads(p.read_text(encoding="utf-8"))
        for k, v in (data or {}).items():
            if k in self.variables:
                setattr(self, k, v)
        return data
