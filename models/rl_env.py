# -*- coding: utf-8 -*-
r"""models/rl_env.py — 最小交易环境（long/flat，供 RL/规则策略复用）

═══ 为什么（2026-11-28，Qbot P2 收口）═══
Qbot 的 RL 用 rlkit + BacktraderEnv（依赖重）；本仓不需要那套，但需要一个**可测试**的
最小环境：状态=最近 window 日收益+当前仓位，动作=空仓/满仓，奖励=仓位收益−换手成本。
不依赖 gym；`reset()/step(action)` 即可接任意 RL 库（gym 包装也只是一层 adapter）。
"""
from __future__ import annotations

import numpy as np


class TradingEnv:
    def __init__(self, returns, cost: float = 0.0005, window: int = 5):
        r = np.asarray(returns, dtype=float).ravel()
        if len(r) < int(window) + 2:
            raise ValueError("收益序列太短")
        self.returns = r
        self.cost = float(cost)
        self.window = int(window)
        self.reset()

    def reset(self):
        self.t = self.window
        self.pos = 0.0
        self.equity = 1.0
        self.done = False
        return self._state()

    def _state(self):
        return np.concatenate([self.returns[self.t - self.window:self.t], [self.pos]])

    def step(self, action):
        if self.done:
            raise RuntimeError("episode 已结束，请 reset()")
        target = 1.0 if int(action) == 1 else 0.0
        turnover = abs(target - self.pos)
        reward = self.pos * self.returns[self.t] - self.cost * turnover
        self.equity *= (1.0 + reward)
        self.pos = target
        self.t += 1
        self.done = self.t >= len(self.returns)
        info = {"equity": round(float(self.equity), 8), "pos": self.pos, "t": self.t}
        return self._state(), float(reward), bool(self.done), info
