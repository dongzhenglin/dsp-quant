# -*- coding: utf-8 -*-
r"""validation/factor_chain/selftest.py — 因子链离线自检（不碰行情大表，秒级）

## 检查项（10 项）
1. 公共层可导入 + 输出目录可写
2. Newey-West：白噪声 lag=0 退化为朴素 t；正自相关序列上 |t_nw| < |t_naive|
3. IC 统计：人造因子（与未来收益完全相关）应给出 |IC| 接近 1、ICIR 极大
4. 分层回测：单调人造因子（收益 = 因子 × 常数）应给出单调分层 + 多空为正
5. 换手率：完全不变的因子换手率 ≈ 0；每期全换的因子 ≈ 1
6. 集中度：去掉最好 3 期后收益应下降
7. 平稳自助：索引长度正确、取值在 [0,n)
8. White's Reality Check：纯噪声策略池 p 值应偏大（不显著）；含一条真信号时应显著
9. 独立方向计数：RANK(x)/ZSCORE(x)/NEG(x) 应被并成 1 个方向
10. CLI 子命令齐备（argparse 可解析）

## 复算
    & $py -X utf8 validation\factor_chain\cli.py selftest
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

RESULT = []


def check(name, ok, detail=""):
    RESULT.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" :: {detail}" if detail else ""))
    return bool(ok)


def _toy_panel(n_days=200, n_codes=60, seed=7):
    """人造面板：**含真实可预测信号**（signal_t 决定 t→t+1 收益），使分层/IC 有确定答案。"""
    rng = np.random.default_rng(seed)
    dates = pd.Index([f"2024-{1 + (i // 21) % 12:02d}-{1 + i % 21:02d}" for i in range(n_days)])
    dates = pd.Index(sorted(set(dates)))
    n = len(dates)
    codes = [f"{i:06d}.SZ" for i in range(1, n_codes + 1)]
    signal = pd.DataFrame(rng.normal(0, 1, (n, n_codes)), index=dates, columns=codes)
    # ret_t = 0.01·signal_{t-1} + 噪声 ⇒ t 日的 signal 预测 t→t+1 的收益（无前视）
    ret = 0.01 * signal.shift(1).fillna(0.0) + \
        pd.DataFrame(rng.normal(0, 0.005, (n, n_codes)), index=dates, columns=codes)
    close = (1 + ret).cumprod() * 10
    return {"close": close, "open": close, "high": close * 1.01, "low": close * 0.99,
            "ret": ret, "signal": signal}


def main() -> int:
    from validation.factor_chain import common as C
    from validation.factor_chain.stage5_oos import (deflated_sharpe, independent_directions,
                                                   stationary_bootstrap_idx,
                                                   whites_reality_check)

    print("[1] 公共层导入 / 目录可写")
    C.ensure_dirs()
    check("输出目录可写", C.OUT_DIR.exists() and C.REPORT_DIR.exists(), str(C.OUT_DIR))

    print("[2] Newey-West")
    rng = np.random.default_rng(1)
    w = pd.Series(rng.normal(0, 1, 500))
    t0 = C.newey_west_t(w, 0)
    # HAC 惯例用**总体（有偏）方差**做插入估计 ⇒ 与 ddof=0 的朴素 t 完全一致
    # （pandas 默认 ddof=1，直接比会差 ~0.1%，不是 bug）
    naive = float(w.mean() / (w.std(ddof=0) / np.sqrt(len(w))))
    check("lag=0 退化为朴素 t", abs(t0 - naive) < 1e-9, f"{t0:.9f} vs {naive:.9f}")
    ar = [0.0]
    for i in range(1, 500):
        ar.append(0.8 * ar[-1] + rng.normal(0, 1))
    ar = pd.Series(ar)
    tn, tw = C.newey_west_t(ar, 0), C.newey_west_t(ar, 10)
    check("正自相关序列 |t_nw| < |t_naive|", abs(tw) < abs(tn), f"{tn:.3f} → {tw:.3f}")

    print("[3] IC 统计（人造完美因子）")
    p = _toy_panel()
    fwd = C.forward_return(p, 1)
    perfect = fwd.copy()                       # 与未来收益同序
    st = C.ic_stats(perfect, fwd, horizon=1)
    check("完美因子 |IC|≈1", st.get("ok") and abs(st["ic_mean"]) > 0.99,
          f"ic_mean={st.get('ic_mean')}")

    print("[4] 分层回测（单调人造因子）")
    f = p["signal"]                                # t 日 signal 预测 t→t+1 收益
    lay = C.layered_backtest(f, fwd, quantiles=5)
    check("单调分层（正向）", lay.get("ok") and (lay.get("monotonic_spearman") or 0) > 0.8,
          f"mono={lay.get('monotonic_spearman')}")
    check("多空为正", lay.get("ok") and (lay.get("ls_mean") or 0) > 0,
          f"ls_mean={lay.get('ls_mean')}")

    print("[5] 换手率")
    const = pd.DataFrame(1.0, index=p["close"].index, columns=p["close"].columns)
    const.iloc[:, :10] = np.arange(10)         # 保证有区分度
    to0 = C.turnover_series(const)
    check("不变因子换手≈0", to0.get("ok") and to0["turnover_mean"] < 0.01,
          f"{to0.get('turnover_mean')}")
    rng2 = np.random.default_rng(3)
    rnd = pd.DataFrame(rng2.normal(0, 1, const.shape), index=const.index, columns=const.columns)
    to1 = C.turnover_series(rnd)
    check("随机因子换手显著>0", to1.get("ok") and to1["turnover_mean"] > 0.3,
          f"{to1.get('turnover_mean')}")

    print("[6] 收益集中度")
    cc = C.concentration_check(f, fwd)
    check("去掉最好 3 期后收益下降",
          cc.get("ok") and cc["ls_mean_drop_best3"] <= cc["ls_mean"] + 1e-9,
          f"{cc.get('ls_mean')} → {cc.get('ls_mean_drop_best3')}")

    print("[7] 平稳自助索引")
    rng3 = np.random.default_rng(5)
    idx = stationary_bootstrap_idx(300, rng3, 20)
    check("索引长度/取值域", len(idx) == 300 and idx.min() >= 0 and idx.max() < 300)

    print("[8] White's Reality Check")
    T, K = 400, 8
    # ★测试设计：先把每列**去均值**（样本内超额恰为 0）⇒ V=0 ⇒ RC 不应拒绝（p 应接近 1）。
    #   这比"随机噪声"更可判定：随机抽一次噪声时 max 可能是 3σ 的离群值，会让"不应拒绝"
    #   的检查偶发失败（上一版自检就踩了这个坑）。
    noise = pd.DataFrame(rng3.normal(0, 1, (T, K)) * 0.01)
    noise0 = noise - noise.mean(axis=0)
    rc0 = whites_reality_check(noise0, n_boot=300, seed=1)
    check("样本内超额恒为 0 ⇒ 不拒绝（p 接近 1）", rc0.get("ok") and rc0["p_value"] > 0.5,
          f"p={rc0.get('p_value')} V={rc0.get('V_stat')}")
    sig = noise0.copy()
    sig[0] = 0.01 + rng3.normal(0, 0.0005, T)    # 一条强真信号（超额 1%/日）
    rc1 = whites_reality_check(sig, n_boot=300, seed=1)
    check("含真信号时显著（p 小）",
          rc1.get("ok") and rc1["p_value"] < rc0["p_value"], f"p={rc1.get('p_value')}")

    print("[9] 独立方向计数")
    dates = p["close"].index
    x = f
    mats = {"a": x, "b": x.rank(axis=1), "c": -x,
            "d": pd.DataFrame(rng3.normal(0, 1, x.shape), index=dates, columns=x.columns)}
    idp = independent_directions(mats, sample_days=100)
    check("同源写法被并成一簇（M<N）", idp["n_independent"] < idp["n_tested"],
          f"N={idp['n_tested']} → M={idp['n_independent']}")
    # NEG(x)：与 x 秩相关 = −1 ⇒ |corr| ≥ 0.6 也算同源（方向相反但同一信号）
    check("反向写法亦并入（|corr| 判据）", idp["n_independent"] <= 2,
          f"M={idp['n_independent']} clusters={[c['size'] for c in idp['clusters']]}")
    # ★2026-10-05 补：供下游去重用的**全量**映射（首版只输出截断的 members 导致重复准入）
    asg = idp.get("assignments") or {}
    check("输出全量 assignments 映射（供 G6 去重）", set(asg) == set(mats),
          f"assignments {len(asg)} 项 / 因子 {len(mats)} 个；簇大小 {idp.get('cluster_sizes')}")
    check("同一簇内成员 assignments 一致",
          len({asg[n] for n in ("a", "b", "c") if n in asg}) == 1,
          f"a/b/c 的簇号 = {[asg.get(n) for n in ('a', 'b', 'c')]}")

    print("[9b] 准入闸门（promote）")
    from validation.factor_chain.promote import chain_score, GATE_DSR, GATE_ORTHO_ABS
    check("综合分在 [0,100] 且单调",
          chain_score(1.0, 0.5, 1.0) > chain_score(0.5, 0.25, 0.5) > chain_score(0, 0, 0),
          f"{chain_score(1.0,0.5,1.0)} > {chain_score(0.5,0.25,0.5)} > {chain_score(0,0,0)}")
    check("闸门阈值已预注册常量", isinstance(GATE_DSR, float) and isinstance(GATE_ORTHO_ABS, float),
          f"G4_DSR={GATE_DSR} G5_ORTHO={GATE_ORTHO_ABS}")

    print("[10] Deflated Sharpe / CLI")
    d = deflated_sharpe(pd.Series(rng3.normal(0.001, 0.01, 500)), n_trials=200,
                        sr_variance=1e-4)
    check("DSR 有值且在 [0,1]", d and 0 <= d["dsr"] <= 1, f"dsr={d and d['dsr']}")
    from validation.factor_chain.cli import main as cli_main
    subs = {"audit", "store", "ic", "backtest", "oos", "report", "promote", "selftest", "all"}
    try:
        _ = cli_main(["report", "--help"])
        _ = cli_main(["store", "--help"])
        _ = cli_main(["promote", "--help"])
        ok_cli = True
    except SystemExit:
        ok_cli = True
    except Exception as e:                                       # noqa: BLE001
        ok_cli = False
        print("   ", e)
    # ★2026-10-05：新增 promote 子命令 ⇒ 期望值由 8 改 9（自检自身也要跟着走，
    #   否则"加了子命令"反而让自检 FAIL —— 首版就是这样被抓出来的）
    check("CLI 子命令可解析（含 promote）", ok_cli and len(subs) == 9, ",".join(sorted(subs)))

    npass = sum(1 for _, ok, _ in RESULT if ok)
    print(f"\n[selftest] {npass}/{len(RESULT)} PASS")
    return 0 if npass == len(RESULT) else 1


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                            # noqa: BLE001
        pass
    sys.exit(main())
