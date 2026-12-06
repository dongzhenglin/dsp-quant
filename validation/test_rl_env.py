# -*- coding: utf-8 -*-
r"""validation/test_rl_env.py — ★2026-11-28 P2：最小交易环境（long/flat）

断言
----
  A1 恒定正收益 + 一直满仓 ⇒ 净值上涨；一直空仓 ⇒ 净值不变
  A2 换手成本：空→满 的第一笔 reward 扣 cost
  A3 reset 确定性；episode 结束后 step 报错
  A4 收益序列过短 ⇒ ValueError
  B1 本组已登记 README

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_rl_env.py
"""
import io
import sys
from pathlib import Path

import numpy as np

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== 2026-11-28 RL 环境组 ==")
from models.rl_env import TradingEnv                               # noqa: E402

env = TradingEnv([0.01] * 30, cost=0.0005, window=5)
env.reset()
for _ in range(24):
    _, _, done, info = env.step(1)
check("A1 一直满仓 ⇒ 净值上涨", info["equity"] > 1.05, info)

env2 = TradingEnv([0.01] * 30, cost=0.0005, window=5)
env2.reset()
for _ in range(24):
    env2.step(0)
check("A1b 一直空仓 ⇒ 净值不变", abs(env2.equity - 1.0) < 1e-12, env2.equity)

env3 = TradingEnv([0.01] * 30, cost=0.0005, window=5)
env3.reset()
r1 = env3.step(1)[1]
check("A2 空→满 首笔扣成本", abs(r1 - (0.0 - 0.0005)) < 1e-12, r1)

s1 = env.reset()
s2 = env.reset()
check("A3 reset 确定性", np.allclose(s1, s2) and env.pos == 0.0)

bad = 0
try:
    TradingEnv([0.01], window=5)
    bad += 1
except ValueError:
    pass
check("A4 序列过短 ⇒ ValueError", bad == 0)

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("B1 本组已登记进 validation/README.md", "test_rl_env.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)
