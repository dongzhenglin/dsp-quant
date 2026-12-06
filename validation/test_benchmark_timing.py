# -*- coding: utf-8 -*-
"""
validation/test_benchmark_timing.py — 选股是否创造价值的终极对照

问题：分类策略（★2026-10-06 新口径实测 7.2%/-33.0%/0.46；旧值 M7 3.2%/-19.2%/0.36 系
      建仓首日"信号日收盘成交"的前视口径产物，已作废）vs "全池等权 + Regime 控仓"——
      如果简单等权+择时就能打平甚至超过分类选股，说明选股引擎没创造价值（只有择时在起作用）。

对照：
  A 全池等权（无择时）——小盘 beta 基准
  B 全池等权 + Regime 控仓——择时价值
  C 分类策略（★2026-10-06 新口径实测：7.2%/-33.0%/0.46；见 C_CLASSIFIED 常量与来源注释）
  D 沪深300 买入持有
用法：
  python validation/test_benchmark_timing.py --limit 5205
"""
import argparse
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import numpy as np
import pandas as pd

from validation.test_regime_classified import (
    load_big, load_index, metrics, regime_cash_at, START, END,
)
from data.cache import DailyCache

# ---- C 行「分类策略」常量（★硬编码数字必须带口径/来源/日期，否则下一个人无法判断新旧）----
# 口径 = **T+1 开盘**（建仓首日 `close[entry]/open[entry]-1`，与 `backtest/bt_runner.py:300-310` 同）；
# 实测日 = **2026-10-06**；来源 = `validation/test_regime_classified.py::run_classified(use_regime=False)`
#   （= "A 分类策略(满仓)"）在**本脚本自己的面板** `load_big(limit=200)` = **1455 天 × 200 只** 上跑出：
#     改前（`close[pos+1]/close[pos]-1`）= 8.2% / -32.1% / 0.51
#     改后（T+1 开盘）                = **7.2% / -33.0% / 0.46**   ← 本常量
#   复算命令：`python -B -X utf8 _tmp\fix13\p3_rowc.py 200`（同一 panel 对象上做 A/B）
# ★2026-10-06 复验（B 行 Regime 改 T+1 之后）：**本常量不变**，理由 = C 行走
#   `run_classified(use_regime=False)`，其 `regime_cash_at` 调用被 `if use_regime and idx is not None:`
#   （`test_regime_classified.py:250`）守卫 ⇒ **代码路径上不经过本次改动**；
#   实测（`validation\test_benchmark_timing.py --limit 200`，同面板 1455×200）C 行仍为 7.2%/-33.0%/0.46。
# ★旧值 `3.2%/-19.2%/0.36`（"M7"）作废：无归档、且属前视口径；面板口径与本脚本 A/B/D 行不同
#   （A/B/D 走 `load_big`，C 由上述同面板复算取得 ⇒ 本次已对齐到同一面板）。
C_CLASSIFIED = (0.072, -0.330, 0.46)   # (年化, 回撤, 夏普)


def run_equal_weight(closes, idx, use_regime=False):
    """全池等权组合（季度不换仓，只有 Regime 控制仓位）"""
    daily = closes.pct_change().fillna(0).mean(axis=1)
    dates = closes.index
    n = len(dates)

    # 季度末判定 Regime → 决定下一季度仓位
    ym = dates.astype(str).str[:7]
    months = sorted(ym.unique())
    rb = months[::3]
    month_ends = pd.Series(dates).groupby(ym).max()
    rdates = [month_ends[m] for m in rb if m in month_ends.index]
    rdates = [d for d in rdates if START <= str(d)[:10] <= "2025-12-31"]

    ret = pd.Series(0.0, index=daily.index)
    if not use_regime:
        return daily
    # 逐段：调仓日**收盘后**判定 Regime（`regime_cash_at` 只用"截至 me 当日收盘"的历史，
    #   见 `test_regime_classified.py:124`）。
    # ★2026-10-06 修（同族第 14 处真前视）：仓位必须**次一交易日起生效**（T+1）。
    #   旧写法 `ret.loc[d] = daily.loc[d] * (1 - cash_now)` 把**当日收盘才算出**的仓位乘到
    #   **当日**收益上 = T+0 应用 ⇒ 白拿当天的信号。同族 `validation/traffic_light_backtest.py:157`
    #   与 `validation/timing_explore.py:100` 用的是 `pos.shift(1)`（T+1），本处与它们对齐。
    #   ★**只改调用点的应用时点，不改 `regime_cash_at` 函数**：该函数的语义（"截至 me 收盘"）
    #     被另外 5 处**正确**的 T+1 调用点复用（`test_regime_classified.py:260`、
    #     `test_calendar_boost.py:117`、`test_fund_boost.py:162`、`test_classic_regime.py:56`、
    #     `test_v3_vs_classic.py:123` —— 后两处由 `not rebalanced` 保证调仓日不赚收益），
    #     改函数会把它们整体推成 T+2；`factors/pool/eval_ts.py:123` 的月度序列同样会被多移一格。
    cash_now = 1.0
    prev_cash = 1.0          # ★上一交易日**已生效**的现金比例（= 一天前的 cash_now）
    last_rb = None
    for d in dates:
        if last_rb is not None and d in rdates:
            pass
        if d in rdates:
            cash_now = regime_cash_at(idx, d)
        if d in daily.index:
            ret.loc[d] = daily.loc[d] * (1 - prev_cash)
        prev_cash = cash_now
    return ret


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=5205)
    args = ap.parse_args()

    print(f"加载数据（{args.limit} 只）...")
    panel, closes = load_big(limit=args.limit)
    idx = load_index()
    print(f"面板: {closes.shape[0]} 天 × {closes.shape[1]} 只")

    print("\n" + "=" * 66)
    print("选股价值终极对照（2020-2025 含成本口径近似）")
    print("=" * 66)
    print(f"{'策略':<34s} {'年化':>8s} {'回撤':>8s} {'夏普':>7s}")
    print("-" * 66)

    rA = run_equal_weight(closes, idx, use_regime=False)
    rB = run_equal_weight(closes, idx, use_regime=True)

    # 沪深300
    bench = idx.pct_change().fillna(0)
    bench = bench[bench.index.isin(closes.index)]

    for name, r in [("A 全池等权", rA), ("B 全池等权+Regime", rB),
                    ("C 分类策略(新口径实测)", None), ("D 沪深300", bench)]:
        if r is None:
            _a, _dd, _sh = C_CLASSIFIED
            print(f"{name:<34s} {_a:>8.1%} {_dd:>8.1%} {_sh:>7.2f}")
            continue
        a, dd, sh = metrics(r)
        print(f"{name:<34s} {a:>8.1%} {dd:>8.1%} {sh:>7.2f}")


if __name__ == "__main__":
    main()
