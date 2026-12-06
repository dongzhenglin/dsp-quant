# -*- coding: utf-8 -*-
r"""risk/pbo.py — CSCV 回测过拟合概率（PBO, Probability of Backtest Overfitting）

═══ 为什么（2026-11-27，awesome-quant 评审 P0-1）═══
本仓已有 `stage5_oos.py::deflated_sharpe()`（单个策略 Sharpe 是否显著）与
`whites_reality_check()`（整族最大 Sharpe 是否显著），但**都不回答**：
「从 N 个候选里挑出 IS 最好的那个，这个『最好』有多少是运气？」——这正是 PBO 回答的问题。
而 `strategy/portfolio_builder.py` 的穷举是 C(15,8)=6,435、C(20,10)=184,756 个组合；
`factors/` 有 Alpha191（189 条）+ 多族外部因子 ⇒ **搜索宽度**必须被审计。

方法（Bailey, Borwein, López de Prado, Zhu 2015, "The Probability of Backtest Overfitting"）：
  1. 把 T×N 收益矩阵（N=候选策略/组合/因子）按时间切成 S 个**连续块**（S 偶数，默认 16）；
  2. 枚举 C(S, S/2) 种「半数块 IS / 其余 OOS」的切分（S=16 ⇒ 12,870 种）；
  3. 每个切分：IS 上选 Sharpe 最大的策略 → 看它在 OOS 的**排名** ω = rank/(N+1)；
  4. λ = logit(ω)；**PBO = P(λ ≤ 0)**（IS 第一名在 OOS 掉到中位数以下的比例）。

判读：PBO 越接近 0.5 越说明"选择过程"接近掷硬币；≤0.5 才勉强可接受，≤0.2 较好。
**边界（必须带）**：CSCV 假设块可交换（A 股有风格切换 ⇒ 结论是"选择偏差诊断"，不是实盘胜率预测）；
PBO 不替代 DSR / White's Reality Check，三者并列使用。

用法：
    python risk/pbo.py --selftest
    python risk/pbo.py --from-parquet <T×N.parquet> [--blocks 16] [--max-combos 20000]
"""
from __future__ import annotations

import argparse
import itertools
import json
import math
import sys
from pathlib import Path

import numpy as np

EPS = 1e-12


def _sharpe_from_stats(sum_, sumsq, n):
    """由块级 sum/sumsq/count 直接算每策略 Sharpe（年化因子可约掉）"""
    n = np.asarray(n, dtype=float)
    mean = sum_ / np.maximum(n, 1.0)[:, None]
    var = (sumsq - n[:, None] * mean ** 2) / np.maximum(n[:, None] - 1.0, 1.0)
    sd = np.sqrt(np.maximum(var, EPS))
    return mean / sd


def pbo_cscv(returns, n_blocks: int = 16, max_combos: int | None = None) -> dict:
    """CSCV PBO 主入口。

    returns: (T, N) 数组 / DataFrame，行=时间、列=候选策略；缺失值按 0 处理（先自行对齐）。
    """
    import pandas as pd

    R = pd.DataFrame(returns).astype(float)
    cols = [str(c) for c in R.columns]
    R = R.fillna(0.0).to_numpy()
    T, N = R.shape
    if N < 2:
        raise ValueError("PBO 需要至少 2 个候选策略（N>=2）；N=1 的显著性请用 DSR")
    S = int(n_blocks)
    if S < 4 or S % 2:
        raise ValueError("n_blocks 必须是 >=4 的偶数（CSCV 对称切分）")
    if T < S * 2:
        raise ValueError("样本太短：T=%d，至少需要 %d 行（S×2）" % (T, S * 2))
    m = T // S
    R = R[: m * S]
    blocks = R.reshape(S, m, N)
    bsum = blocks.sum(axis=1)              # S×N
    bsq = (blocks ** 2).sum(axis=1)        # S×N
    cnt = np.full(S, float(m))
    tot_sum, tot_sq, tot_n = bsum.sum(axis=0), bsq.sum(axis=0), float(m * S)

    combos = list(itertools.combinations(range(S), S // 2))
    if max_combos and len(combos) > max_combos:
        idx = np.linspace(0, len(combos) - 1, int(max_combos)).astype(int)
        combos = [combos[i] for i in idx]
    C = len(combos)
    B = np.zeros((C, S), dtype=float)
    for i, comb in enumerate(combos):
        B[i, list(comb)] = 1.0
    is_sum, is_sq, is_n = B @ bsum, B @ bsq, B @ cnt
    oos_sum, oos_sq, oos_n = tot_sum - is_sum, tot_sq - is_sq, tot_n - is_n

    is_sr = _sharpe_from_stats(is_sum, is_sq, is_n)
    oos_sr = _sharpe_from_stats(oos_sum, oos_sq, oos_n)
    best = np.argmax(is_sr, axis=1)
    rows = np.arange(C)
    best_is = is_sr[rows, best]
    best_oos = oos_sr[rows, best]
    # OOS 排名（1=最差，N=最好；并列取平均）
    lt = (oos_sr < best_oos[:, None]).sum(axis=1)
    eq = (oos_sr == best_oos[:, None]).sum(axis=1)
    rank = 1.0 + lt + 0.5 * (eq - 1)
    omega = rank / (N + 1.0)
    lam = np.log(omega / (1.0 - omega))

    pbo = float(np.mean(lam <= 0.0))
    return {
        "pbo": pbo,
        "n_combos": int(C),
        "n_blocks": S,
        "n_strategies": int(N),
        "n_obs_used": int(m * S),
        "lambda_mean": float(np.mean(lam)),
        "lambda_median": float(np.median(lam)),
        "omega_median": float(np.median(omega)),
        "is_best_oos_rank_median": float(np.median(rank)),
        "is_best_counts": {cols[j]: int((best == j).sum()) for j in np.unique(best)},
        "per_combo": {"lambda": lam.tolist(), "rank": rank.tolist(),
                      "is_best": [cols[j] for j in best]},
    }


def _summary(d: dict) -> str:
    return ("PBO=%.3f（%d 个切分 / %d 策略 / %d 行；λ 中位 %.2f，IS 最优的 OOS 排名中位 %d）"
            % (d["pbo"], d["n_combos"], d["n_strategies"], d["n_obs_used"],
               d["lambda_median"], d["is_best_oos_rank_median"]))


# ------------------------------------------------------------------ selftest

def _synth_noise(T=1200, N=40, seed=7):
    rng = np.random.default_rng(seed)
    return rng.normal(0.0, 0.01, size=(T, N))


def _synth_signal(T=1200, N=40, seed=11, edge=0.0025):
    rng = np.random.default_rng(seed)
    R = rng.normal(0.0, 0.01, size=(T, N))
    R[:, 0] += edge                        # 第 0 列有真实正漂移
    return R


def _selftest() -> int:
    tests = []

    def chk(name, ok, detail=""):
        tests.append((name, bool(ok), detail))

    d_noise = pbo_cscv(_synth_noise(), n_blocks=16)
    chk("A1 全是噪声（N=40）⇒ PBO 应接近 0.5", 0.30 <= d_noise["pbo"] <= 0.70,
        _summary(d_noise))
    d_sig = pbo_cscv(_synth_signal(), n_blocks=16)
    chk("A2 1 条真信号 + 39 噪声 ⇒ PBO 应显著低于 0.5", d_sig["pbo"] < 0.25,
        _summary(d_sig))
    d_same = pbo_cscv(np.tile(np.linspace(-0.01, 0.01, 1200)[:, None], (1, 5)), n_blocks=8)
    chk("A3 所有候选完全相同 ⇒ 不应崩溃、PBO ∈ [0,1]",
        0.0 <= d_same["pbo"] <= 1.0 and d_same["n_combos"] == 70,
        _summary(d_same))
    try:
        pbo_cscv(_synth_noise()[:, :1])
        ok1 = False
    except ValueError:
        ok1 = True
    try:
        pbo_cscv(_synth_noise(), n_blocks=7)
        ok2 = False
    except ValueError:
        ok2 = True
    chk("A4 参数错误必须报错（N=1 / 奇数块）", ok1 and ok2)
    # 可复现：同输入同结果
    d2 = pbo_cscv(_synth_noise(), n_blocks=16)
    chk("A5 同输入结果可复现（确定性）", abs(d2["pbo"] - d_noise["pbo"]) < 1e-12)
    bad = sum(1 for _, ok, _ in tests if not ok)
    for name, ok, detail in tests:
        print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))
    print("PASS %d / FAIL %d" % (len(tests) - bad, bad))
    return 0 if bad == 0 else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="CSCV PBO（回测过拟合概率）")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--from-parquet", default="")
    ap.add_argument("--blocks", type=int, default=16)
    ap.add_argument("--max-combos", type=int, default=None)
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    if a.selftest or not a.from_parquet:
        return _selftest()
    import pandas as pd
    R = pd.read_parquet(a.from_parquet)
    d = pbo_cscv(R, n_blocks=a.blocks, max_combos=a.max_combos)
    d.pop("per_combo", None)
    print(json.dumps(d, ensure_ascii=False, indent=1))
    if a.out:
        Path(a.out).write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
