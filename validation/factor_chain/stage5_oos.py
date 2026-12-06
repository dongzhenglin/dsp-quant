# -*- coding: utf-8 -*-
r"""validation/factor_chain/stage5_oos.py — 阶段五：样本外验证与过拟合检测

## 三块（方案 §六）

### 6.1 Walk-Forward 滚动验证
训练窗口 120 日 → 测试窗口 40 日 → 步长 40 日；训练/测试间插 **embargo 5 日**隔离带
（防标签跨窗泄漏）；`label_horizon` 5 日（清除标签覆盖测试期的训练行）。

* **因子级 WF**：每个候选在**训练窗内**重新定方向（sign(训练 IC)）→ 原样应用到测试窗，
  报测试窗 IC 号一致率、OOS ICIR、OOS 组合净超额；
* **方法级 WF**：每个训练窗内**重新选** |ICIR| 最高的因子（这才是"验证方法本身"），
  不做任何修改地应用到下一个测试窗 ⇒ 这条曲线才是 OOS 表现。

### 6.2 OverfitGuard 过拟合检测
| 方法 | 作用 |
|---|---|
| **Deflated Sharpe Ratio (DSR)** | 对**尝试过的配置数 N** 做惩罚（Bailey & López de Prado）：<br>`SR0 = sqrt(Var(SR_trials))·[(1-γ)Φ⁻¹(1-1/N) + γΦ⁻¹(1-1/(Ne))]`，<br>`DSR = Φ((SR-SR0)√(T-1)/sqrt(1-γ₃SR+(γ₄-1)/4·SR²))` |
| **White's Reality Check** | 平稳自助（Politis-Romano）重采样时间轴，检验"最好那条"是否纯靠搜索运气 |
| **密封样本外留出** | 最后 30% 交易日**封存**，只在最终结论时评估一次 |

裁决：`LIKELY_REAL` / `FAILS_OUT_OF_SAMPLE` / `LIKELY_OVERFIT`（方案 §6.2 定性一致）。

### 6.3 独立方向计数
因子间**逐日截面秩相关 ≥ 0.6 视为同源**；据此把"测了 N 个方向"修正为"实际 M 个独立方向"，
并把 Bonferroni 门槛由 `0.05/N` 放宽到 `0.05/M`（方案 §6.3 点名的那个坑）。

## 输出
`reports/stage5_oos_<ts>.json` + `.md` + `stage5_oos_latest.json`

## 复算
    & $py -X utf8 validation\factor_chain\cli.py oos --trials 250 --bootstrap 2000
"""
from __future__ import annotations

import json
import math
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

from risk.pbo import pbo_cscv   # ★2026-11-27 PBO/CSCV（awesome-quant 评审 P0-1）

BASE = Path(__file__).resolve().parent.parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from validation.factor_chain.common import (OUT_DIR, REPORT_DIR, STORE_DIR, ensure_dirs,  # noqa: E402
                                            eval_window, forward_return, load_panel, now_ts,
                                            panel_bt, rank_ic_series, save_json, save_markdown)

EULER_GAMMA = 0.5772156649015329
DEDUP_CORR = 0.60               # 同源判据（方案 §6.3）
TRAIN_SIZE = 120
TEST_SIZE = 40
STEP = 40
LABEL_HORIZON = 5
EMBARGO = 5
TOP_FRAC = 0.2
SEALED_FRAC = 0.30


# ══════════════════════════════════════════════════════════════════
# 统计工具
# ══════════════════════════════════════════════════════════════════
def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(float(x) / math.sqrt(2.0)))


def _norm_ppf(p: float) -> float:
    p = min(max(float(p), 1e-12), 1 - 1e-12)
    # Acklam 近似（无 scipy 依赖，精度 ~1e-9）
    a = [-3.969683028665376e+01, 2.209460984245205e+02, -2.759285104469687e+02,
         1.383577518672690e+02, -3.066479806614716e+01, 2.506628277459239e+00]
    b = [-5.447609879822406e+01, 1.615858368580409e+02, -1.556989798598866e+02,
         6.680131188771972e+01, -1.328068155288572e+01]
    c = [-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e+00,
         -2.549732539343734e+00, 4.374664141464968e+00, 2.938163982698783e+00]
    d = [7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e+00,
         3.754408661907416e+00]
    pl, ph = 0.02425, 1 - 0.02425
    if p < pl:
        q = math.sqrt(-2 * math.log(p))
        return (((((c[0]*q+c[1])*q+c[2])*q+c[3])*q+c[4])*q+c[5]) / \
               ((((d[0]*q+d[1])*q+d[2])*q+d[3])*q+1)
    if p > ph:
        q = math.sqrt(-2 * math.log(1 - p))
        return -(((((c[0]*q+c[1])*q+c[2])*q+c[3])*q+c[4])*q+c[5]) / \
                ((((d[0]*q+d[1])*q+d[2])*q+d[3])*q+1)
    q = p - 0.5
    r = q * q
    return (((((a[0]*r+a[1])*r+a[2])*r+a[3])*r+a[4])*r+a[5])*q / \
           (((((b[0]*r+b[1])*r+b[2])*r+b[3])*r+b[4])*r+1)


def sharpe_per_period(r: pd.Series) -> float:
    x = pd.Series(r).astype(float).dropna()
    return float(x.mean() / x.std()) if len(x) > 2 and x.std() > 0 else float("nan")


def deflated_sharpe(r: pd.Series, n_trials: int, sr_variance: float):
    """Deflated Sharpe Ratio（Bailey & López de Prado 2014）。

    `n_trials` = **实际搜索过的配置数**（不是随便填的数字）；`sr_variance` = 各次试验
    Sharpe 的截面方差（本链用实测的 trial 分布，不假定量级）。
    返回 (dsr, sr, sr0, psr) —— psr 是 SR*=0 的概率夏普（未惩罚搜索）。
    """
    x = pd.Series(r).astype(float).dropna()
    T = len(x)
    if T < 30:
        return None
    sr = sharpe_per_period(x)
    if not (sr == sr):
        return None
    sk = float(x.skew()) if hasattr(x, "skew") else 0.0
    ku = float(x.kurtosis()) + 3.0                      # pandas 给的是超额峰度
    N = max(int(n_trials), 2)
    v = max(float(sr_variance), 1e-12)
    sr0 = math.sqrt(v) * ((1 - EULER_GAMMA) * _norm_ppf(1 - 1.0 / N)
                          + EULER_GAMMA * _norm_ppf(1 - 1.0 / (N * math.e)))
    den = math.sqrt(max(1e-12, 1 - sk * sr + (ku - 1) / 4.0 * sr * sr))
    dsr = _norm_cdf((sr - sr0) * math.sqrt(T - 1) / den)
    psr = _norm_cdf(sr * math.sqrt(T - 1) / den)
    return {"dsr": round(dsr, 4), "psr": round(psr, 4),
            "sr_per_period": round(sr, 5), "sr0_hurdle": round(sr0, 5),
            "n_trials": N, "n_obs": T, "skew": round(sk, 3), "kurtosis": round(ku, 3)}


def stationary_bootstrap_idx(n: int, rng: np.random.Generator, mean_block: int) -> np.ndarray:
    """Politis-Romano 平稳自助索引（几何块长；对自相关/波动聚集稳健）"""
    p = 1.0 / max(int(mean_block), 2)
    out = np.empty(n, dtype=np.int64)
    i = 0
    while i < n:
        start = int(rng.integers(0, n))
        length = int(rng.geometric(p))
        for k in range(length):
            if i >= n:
                break
            out[i] = (start + k) % n
            i += 1
    return out


def whites_reality_check(excess: pd.DataFrame, n_boot: int = 2000, mean_block: int = 20,
                         seed: int = 20261005) -> dict:
    """White's Reality Check：检验"搜索出来的最好一条"是否显著优于基准。

    `excess`：列=策略，行=交易日，值=策略日收益 − 基准日收益。
    V = max_k sqrt(T)·mean(d_k)；用平稳自助重采样得到 V* 的分布；p = P(V* ≥ V)。
    """
    d = excess.dropna(how="all").astype(float)
    d = d.fillna(0.0)
    T = len(d)
    if T < 60 or d.shape[1] < 2:
        return {"ok": False, "note": "样本/策略数不足"}
    d = d.to_numpy()
    means = d.mean(axis=0)
    k_best = int(np.argmax(means))
    V = math.sqrt(T) * float(means[k_best])
    rng = np.random.default_rng(int(seed))
    boot = np.empty(int(n_boot))
    for b in range(int(n_boot)):
        idx = stationary_bootstrap_idx(T, rng, mean_block)
        dm = d[idx].mean(axis=0)
        boot[b] = math.sqrt(T) * float(np.max(dm - means))
    p = float((boot >= V).mean())
    return {"ok": True, "n_obs": int(T), "n_strategies": int(d.shape[1]),
            "best_strategy_idx": k_best, "V_stat": round(V, 4),
            "p_value": round(p, 4), "n_boot": int(n_boot), "mean_block": int(mean_block),
            "boot_q95": round(float(np.quantile(boot, 0.95)), 4),
            "significant_5pct": bool(p < 0.05)}


# ══════════════════════════════════════════════════════════════════
# 6.3 独立方向计数
# ══════════════════════════════════════════════════════════════════
def independent_directions(mats: dict, sample_days: int = 120) -> dict:
    """截面秩相关 ≥ 0.6 视为同源 → 并查集数出独立方向数 M；给出修正后的 Bonferroni 门槛。

    为什么必须做（方案 §6.3）：「你以为测了 5 个方向，实际上可能只测了 3 个」——
    `RANK(x)` / `ZSCORE(x)` / `NEG(x)` 是同一信号的单调变换，选股完全相同。
    """
    names = sorted(mats.keys())
    if len(names) < 2:
        return {"n_tested": len(names), "n_independent": len(names),
                "bonferroni_005_over_N": round(0.05 / max(len(names), 1), 6),
                "bonferroni_005_over_M": round(0.05 / max(len(names), 1), 6), "clusters": []}
    # 逐日截面 rank 后取时间样本，再算两两相关（用 numpy 一次性算完）
    idx = None
    ranks = {}
    for n in names:
        m = mats[n]
        if idx is None:
            idx = list(m.index)[-int(sample_days):]
        sub = m.reindex(idx).astype(float)
        ranks[n] = sub.rank(axis=1).to_numpy()
    # 每个因子的展平向量（跨日-截面）；去 NaN 用成对有效值计算相关
    flat = {n: ranks[n].ravel() for n in names}
    k = len(names)
    parent = list(range(k))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    corr = np.eye(k)
    for i in range(k):
        for j in range(i + 1, k):
            x, y = flat[names[i]], flat[names[j]]
            ok = np.isfinite(x) & np.isfinite(y)
            if int(ok.sum()) < 100:
                c = 0.0
            else:
                xa, ya = x[ok], y[ok]
                xa = xa - xa.mean()
                ya = ya - ya.mean()
                den = math.sqrt(float((xa * xa).sum()) * float((ya * ya).sum()))
                c = float((xa * ya).sum() / den) if den > 0 else 0.0
            corr[i, j] = corr[j, i] = c
            if abs(c) >= DEDUP_CORR:
                union(i, j)
    groups: dict = {}
    for i, n in enumerate(names):
        groups.setdefault(find(i), []).append(n)
    clusters = sorted(groups.values(), key=lambda g: -len(g))
    # ★2026-10-05 修（真缺陷）：原先只输出 `members: g[:8]`（截断用于控体积），
    #   而下游 `promote.py` 的 G6 独立方向去重**依赖完整成员表** —— 大簇被截断后，
    #   未列出的成员会被当成"独立方向"从而**重复准入**（实测：15 个成员的簇只列 8 个，
    #   导致 3 条同源因子同时通过 T1）。现补 `assignments`（因子→簇号，全量、紧凑）
    #   与 `cluster_sizes`，下游一律用它做去重；`members` 仍保留（展示用，可截断）。
    assignments = {}
    for ci, g in enumerate(clusters):
        for n in g:
            assignments[n] = ci
    N, M = k, len(clusters)
    return {"n_tested": N, "n_independent": M, "dedup_corr": DEDUP_CORR,
            "bonferroni_005_over_N": round(0.05 / max(N, 1), 6),
            "bonferroni_005_over_M": round(0.05 / max(M, 1), 6),
            "assignments": assignments,
            "cluster_sizes": [len(g) for g in clusters],
            "clusters": [{"size": len(g), "members": g[:8],
                          "representative": g[0]} for g in clusters[:25]],
            "note": ("多写法同源 ⇒ 独立方向数 M 常远小于测试数 N；"
                     "Bonferroni 应除以 M（方案 §6.3）。"
                     "★下游去重一律用 assignments（全量），不要用 members（展示用、已截断）")}


# ══════════════════════════════════════════════════════════════════
# 6.1 Walk-Forward
# ══════════════════════════════════════════════════════════════════
def walk_forward(panel: dict, mats: dict, horizon: int = 20,
                 train: int = TRAIN_SIZE, test: int = TEST_SIZE, step: int = STEP,
                 embargo: int = EMBARGO, label_horizon: int = LABEL_HORIZON) -> dict:
    """滚动样本外：训练窗内**重新定方向/重新选因子**，测试窗不修改地评估。"""
    win, _ = eval_window(panel)
    cal = list(panel["close"].index)
    win = [d for d in cal if d in set(win)]
    fwd = forward_return(panel, int(horizon))
    if len(win) < train + embargo + test + 20:
        return {"ok": False, "note": f"窗口长度不足（{len(win)}）"}
    folds = []
    start = 0
    while start + train + embargo + test <= len(win):
        tr_idx = win[start:start + train]
        # label_horizon：剔除尾部 label_horizon 行（标签覆盖测试期）
        tr_idx = tr_idx[:max(1, len(tr_idx) - int(label_horizon))]
        te_start = start + train + int(embargo)
        te_idx = win[te_start:te_start + test]
        # --- 训练窗内：IC 定方向 + 选最优因子 ---
        train_ic = {}
        for n, m in mats.items():
            ic = rank_ic_series(m.reindex(tr_idx), fwd.reindex(tr_idx), "spearman")
            if len(ic) >= 20 and ic.std() > 0:
                train_ic[n] = {"ic_mean": float(ic.mean()), "icir": float(ic.mean() / ic.std()),
                               "sign": 1.0 if ic.mean() >= 0 else -1.0}
        if not train_ic:
            start += step
            continue
        best = max(train_ic.items(), key=lambda kv: abs(kv[1]["icir"]))
        # --- 测试窗：原样应用 ---
        test_ic = {}
        for n, (m) in mats.items():
            ic = rank_ic_series(m.reindex(te_idx), fwd.reindex(te_idx), "spearman")
            if len(ic) >= 10 and ic.std() > 0:
                sign_tr = train_ic.get(n, {}).get("sign")
                # ★按**训练窗定下的方向**折算 OOS ICIR（= 实际交易方向的表现）：
                #   原始 test_icir 的符号只反映"因子原始值"的方向，拿它算"OOS 是否为正"
                #   会在训练选中反向因子时把**正确的**样本外表现记成负（本链首跑即踩到：
                #   test_positive_rate=0.179 而实际反向策略在测试窗是赚的）。
                sgn = float(sign_tr or 1.0)
                test_ic[n] = {"ic_mean": float(ic.mean()),
                              "icir": float(ic.mean() / ic.std()),
                              "icir_signed": float(ic.mean() / ic.std()) * sgn,
                              "sign_train": sign_tr,
                              "sign_match": (sign_tr is not None
                                             and (ic.mean() >= 0) == (sign_tr > 0))}
        folds.append({
            "train": [str(tr_idx[0]), str(tr_idx[-1])], "test": [str(te_idx[0]), str(te_idx[-1])],
            "n_train": len(tr_idx), "n_test": len(te_idx),
            "best_factor": best[0], "best_train_icir": round(best[1]["icir"], 4),
            "best_train_sign": int(best[1]["sign"]),
            "best_test_icir": round(test_ic.get(best[0], {}).get("icir", float("nan")), 4)
            if best[0] in test_ic else None,
            "best_test_icir_signed": round(test_ic.get(best[0], {}).get("icir_signed", float("nan")), 4)
            if best[0] in test_ic else None,
            "sign_match_rate": (round(float(np.mean([v["sign_match"] for v in test_ic.values()])), 4)
                                if test_ic else None),
            "n_test_factors": len(test_ic),
        })
        start += int(step)
    if not folds:
        return {"ok": False, "note": "无可用折"}
    tr_icirs = [f["best_train_icir"] for f in folds]
    # ★OOS 一律用**方向折算后**的 ICIR（见上面的说明）
    te_icirs = [f["best_test_icir_signed"] for f in folds
                if f.get("best_test_icir_signed") is not None]
    sign_rates = [f["sign_match_rate"] for f in folds if f["sign_match_rate"] is not None]
    return {
        "ok": True, "n_folds": len(folds), "horizon": int(horizon),
        "params": {"train_size": train, "test_size": test, "step": step,
                   "embargo": embargo, "label_horizon": label_horizon,
                   "top_frac": TOP_FRAC},
        "train_icir_mean": round(float(np.mean(tr_icirs)), 4),
        "test_icir_mean": round(float(np.mean(te_icirs)), 4) if te_icirs else None,
        "test_icir_mean_raw": round(float(np.mean(
            [f["best_test_icir"] for f in folds if f.get("best_test_icir") is not None])), 4)
        if any(f.get("best_test_icir") is not None for f in folds) else None,
        "test_positive_rate": round(float(np.mean([t > 0 for t in te_icirs])), 4) if te_icirs else None,
        "oos_ratio": (round(float(np.mean(te_icirs)) / abs(float(np.mean(tr_icirs))), 4)
                      if te_icirs and np.mean(tr_icirs) != 0 else None),
        "sign_consistency": round(float(np.mean(sign_rates)), 4) if sign_rates else None,
        "passed_oos_gate": bool(te_icirs and np.mean(te_icirs) > 0.10
                                and float(np.mean(te_icirs)) / abs(float(np.mean(tr_icirs))) > 0.3),
        "gate_note": ("OOS 判据：方向折算后测试 ICIR 均值 > 0.10 且 保持比 > 0.3"
                      "（阈值写在这里，便于报告披露与复算）"),
        "folds": folds,
    }


# ══════════════════════════════════════════════════════════════════
# 主流程
# ══════════════════════════════════════════════════════════════════
def run(trials: int = 250, bootstrap: int = 2000, top: int = 12, horizon: int = 20,
        progress=print) -> dict:
    ensure_dirs()
    t0 = time.time()
    man_p = STORE_DIR / "manifest.json"
    ic_p = REPORT_DIR / "stage3_ic_latest.json"
    if not man_p.exists():
        return {"ok": False, "error": "先跑阶段二 store"}
    man = json.loads(man_p.read_text(encoding="utf-8"))
    ic = json.loads(ic_p.read_text(encoding="utf-8")) if ic_p.exists() else {}
    # 候选：阶段三入选（无则取 |ICIR| 前 top）
    names = list(ic.get("selected") or [])
    if not names:
        rows = sorted([r for r in (ic.get("results") or []) if r.get("horizons")],
                      key=lambda r: -abs(((r["horizons"].get(str(r.get("primary_horizon", 20)))
                                           or {}).get("icir")) or 0))
        names = [r["factor"] for r in rows[:max(int(top), 1)]]
    else:
        names = names[:max(int(top), 1)] if top else names
    if not names:
        return {"ok": False, "error": "无可验证因子"}

    panel = load_panel(stocks=int(man["panel"].get("stocks_arg", 300)))
    win, _ = eval_window(panel)
    mats = {}
    for n in names:
        p = STORE_DIR / "values" / f"{n}.parquet"
        if p.exists():
            mats[n] = pd.read_parquet(p).astype(float)
    if not mats:
        return {"ok": False, "error": "值文件全部缺失"}
    progress(f"[stage5] 候选 {len(mats)} 个；Walk-Forward + OverfitGuard + 独立方向计数")

    # ---- 6.1 Walk-Forward ----
    wf = walk_forward(panel, mats, horizon=int(horizon))
    progress(f"  WF: {wf.get('n_folds')} 折；训练 ICIR {wf.get('train_icir_mean')} → "
             f"测试 {wf.get('test_icir_mean')}；符号一致率 {wf.get('sign_consistency')}")

    # ---- 6.2 OverfitGuard ----
    rd = STORE_DIR / "returns"
    rets = {}
    for n in mats:
        f = rd / f"{_slug(n)}.parquet"
        if f.exists():
            try:
                rets[n] = pd.read_parquet(f)
            except Exception:                                    # noqa: BLE001
                pass
    if not rets:
        progress("  [warn] 无 returns/*.parquet（先跑阶段四 backtest）→ DSR/RC 退化为仅用 IC 序列")
        for n, m in mats.items():
            s = rank_ic_series(m.reindex(win), forward_return(panel, int(horizon)).reindex(win))
            if len(s) > 30:
                rets[n] = pd.DataFrame({"net": s, "bench": pd.Series(0.0, index=s.index)})

    excess = pd.DataFrame({n: (df["net"] - df["bench"].reindex(df.index))
                           for n, df in rets.items()}).dropna(how="all")
    sharpes = {n: sharpe_per_period(df["net"]) for n, df in rets.items()}
    valid_sr = [v for v in sharpes.values() if v == v]
    sr_var = float(np.var(valid_sr)) if len(valid_sr) > 1 else 1e-4
    n_trials_eff = int(max(int(trials), (ic.get("n_factors") or len(mats))))
    guard = []
    for n, df in rets.items():
        dsr = deflated_sharpe(df["net"], n_trials_eff, sr_var)
        # 密封样本外：最后 30% 交易日只评估一次
        r = df["net"].dropna()
        k = int(len(r) * (1 - SEALED_FRAC))
        sealed = r.iloc[k:]
        in_sample = r.iloc[:k]
        sr_is, sr_oos = sharpe_per_period(in_sample), sharpe_per_period(sealed)
        rec = {"factor": n, "sharpe_full": _r(sharpes.get(n)), "dsr": dsr,
               "sharpe_in_sample": _r(sr_is), "sharpe_sealed_oos": _r(sr_oos),
               "sealed_start": str(sealed.index[0])[:10] if len(sealed) else None}
        if dsr and sr_oos == sr_oos:
            if sr_oos <= 0 or (sr_is == sr_is and sr_oos < 0.3 * sr_is):
                rec["verdict"] = "FAILS_OUT_OF_SAMPLE"
            elif dsr["dsr"] >= 0.95:
                rec["verdict"] = "LIKELY_REAL"
            elif dsr["dsr"] < 0.95:
                rec["verdict"] = "LIKELY_OVERFIT"
            else:
                rec["verdict"] = "INCONCLUSIVE"
        else:
            rec["verdict"] = "INCONCLUSIVE"
        guard.append(rec)
    rc = whites_reality_check(excess, n_boot=int(bootstrap)) if len(excess.columns) >= 2 else \
        {"ok": False, "note": "策略数不足 2"}

    # ---- 6.2b PBO/CSCV（选择过程过拟合：从 N 个因子里挑最好，这个"最好"有多少是运气）----
    try:
        pbo = pbo_cscv(excess, n_blocks=16)
        pbo.pop("per_combo", None)
        progress("  PBO：%.3f（%d 切分 / %d 因子）；PBO≤0.5 才可接受"
                 % (pbo["pbo"], pbo["n_combos"], pbo["n_strategies"]))
    except Exception as e:                                        # noqa: BLE001
        pbo = {"pbo": None, "note": "PBO 计算失败：%s" % str(e)[:120]}
        progress("  [warn] PBO 未算出：%s" % str(e)[:120])

    # ---- 6.3 独立方向计数 ----
    indep = independent_directions(mats)
    progress(f"  独立方向：测试 {indep['n_tested']} → 独立 {indep['n_independent']}；"
             f"Bonferroni 0.05/N={indep['bonferroni_005_over_N']} → "
             f"0.05/M={indep['bonferroni_005_over_M']}")

    n_real = sum(1 for g in guard if g["verdict"] == "LIKELY_REAL")
    n_fails = sum(1 for g in guard if g["verdict"] == "FAILS_OUT_OF_SAMPLE")
    n_over = sum(1 for g in guard if g["verdict"] == "LIKELY_OVERFIT")
    rep = {
        "ok": True, "stage": 5, "name": "样本外验证与过拟合检测", "ts": now_ts(),
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "n_factors": len(mats), "factors": sorted(mats),
        "walk_forward": wf, "overfit_guard": guard,
        "whites_reality_check": rc, "pbo": pbo, "independent_directions": indep,
        "sealed_holdout_frac": SEALED_FRAC, "n_trials_used": n_trials_eff,
        "trial_sharpe_variance": round(sr_var, 8),
        "n_likely_real": n_real, "n_fails_oos": n_fails, "n_likely_overfit": n_over,
        "verdict_summary": _verdict_summary(n_real, n_fails, n_over, len(guard), rc),
        "boundaries": [
            "DSR 的 n_trials 用实测搜索宽度（阶段三评估的因子数），非拍脑袋常数",
            "White's RC 用平稳自助（Politis-Romano，平均块长 20）—— 对自相关/波动聚集稳健",
            "密封样本外 = 最后 30% 交易日，只在结论时评估一次",
            "PBO = CSCV（Bailey/López de Prado 2015，S=16，12,870 种切分）："
            "P(IS 最优策略的 OOS 排名掉到中位数以下)；**不替代 DSR/White's RC，三者并列**",
            "同源判据 = 逐日截面秩相关 ≥0.6（RANK/ZSCORE/NEG 属同一信号，会被并成一个方向）",
        ],
        "elapsed_sec": round(time.time() - t0, 1),
    }
    save_json(rep, REPORT_DIR / f"stage5_oos_{rep['ts']}.json")
    save_json(rep, REPORT_DIR / "stage5_oos_latest.json")
    save_markdown(render_md(rep), REPORT_DIR / f"stage5_oos_{rep['ts']}.md")
    progress(f"[stage5] 完成：LIKELY_REAL {n_real} / FAILS_OOS {n_fails} / "
             f"LIKELY_OVERFIT {n_over}，{rep['elapsed_sec']}s")
    return rep


def _verdict_summary(n_real, n_fails, n_over, n_all, rc) -> str:
    if n_all == 0:
        return "无可裁决对象"
    if n_real == 0:
        return (f"**0 个候选通过全部检验**（{n_fails} 个样本外失效 / {n_over} 个过拟合嫌疑）"
                f" —— 按方案 §6.2 口径，这是有效结论：当前搜索空间里没有可上线的因子")
    return (f"{n_real}/{n_all} 个候选 LIKELY_REAL"
            + ("；White's Reality Check 亦显著" if rc.get("significant_5pct") else
               "；但 White's Reality Check 未显著（搜索宽度惩罚后不成立）"))


def _r(v):
    return None if v is None or v != v else round(float(v), 4)


def _slug(name: str) -> str:
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in str(name))[:48]


def render_md(rep: dict) -> str:
    wf = rep["walk_forward"] or {}
    L = [f"# 阶段五 · 样本外验证与过拟合检测（{rep['generated_at']}）", "",
         f"候选 **{rep['n_factors']}** 个 · 试验数 N={rep['n_trials_used']} · "
         f"试验 Sharpe 方差 {rep['trial_sharpe_variance']} · 耗时 {rep['elapsed_sec']}s", "",
         f"**裁决**：{rep['verdict_summary']}", "",
         "## 6.1 Walk-Forward 滚动验证", ""]
    if wf.get("ok"):
        p = wf["params"]
        L += [f"参数：训练 {p['train_size']} 日 / 测试 {p['test_size']} 日 / 步长 {p['step']} / "
              f"embargo {p['embargo']} / label_horizon {p['label_horizon']}；共 **{wf['n_folds']}** 折", "",
              "| 指标 | 值 |", "|---|---:|",
              f"| 训练窗最优 |ICIR| 均值 | {wf['train_icir_mean']} |",
              f"| 测试窗（OOS）ICIR 均值 | {wf['test_icir_mean']} |",
              f"| OOS 保持比（测试/训练） | {wf['oos_ratio']} |",
              f"| 测试窗 ICIR > 0 比例 | {wf['test_positive_rate']} |",
              f"| 训练方向 vs 测试方向一致率 | {wf['sign_consistency']} |", ""]
    else:
        L.append(f"⚠ {wf.get('note')}")
    L += ["", "## 6.2 OverfitGuard 裁决", "",
          "| 因子 | 全样本夏普 | DSR | PSR | SR0 门槛 | 样本内夏普 | 密封OOS夏普 | 裁决 |",
          "|---|---:|---:|---:|---:|---:|---:|---|"]
    for g in rep["overfit_guard"]:
        d = g.get("dsr") or {}
        L.append(f"| `{g['factor']}` | {_n(g.get('sharpe_full'))} | {_n(d.get('dsr'))} | "
                 f"{_n(d.get('psr'))} | {_n(d.get('sr0_hurdle'))} | {_n(g.get('sharpe_in_sample'))} | "
                 f"{_n(g.get('sharpe_sealed_oos'))} | **{g.get('verdict')}** |")
    rc = rep["whites_reality_check"]
    L += ["", "### White's Reality Check", ""]
    if rc.get("ok"):
        L += [f"- 策略数 {rc['n_strategies']} · 样本 {rc['n_obs']} 日 · 自助 {rc['n_boot']} 次"
              f"（平稳自助，平均块长 {rc['mean_block']}）",
              f"- V 统计量 {rc['V_stat']} · **p = {rc['p_value']}** · 自助 95 分位 {rc['boot_q95']}",
              f"- 5% 显著：**{'是' if rc['significant_5pct'] else '否'}**"]
    else:
        L.append(f"⚠ {rc.get('note')}")
    idp = rep["independent_directions"]
    L += ["", "## 6.3 独立方向计数（Bonferroni 修正）", "",
          f"- 测试方向数 N = **{idp['n_tested']}**；按截面秩相关 ≥{idp['dedup_corr']} 归并后 "
          f"**独立方向 M = {idp['n_independent']}**",
          f"- Bonferroni 门槛：`0.05/N = {idp['bonferroni_005_over_N']}` → "
          f"`0.05/M = {idp['bonferroni_005_over_M']}`", "",
          "| 簇 | 大小 | 代表 | 成员（前 8） |", "|---|---:|---|---|"]
    for c in idp["clusters"][:15]:
        L.append(f"| — | {c['size']} | `{c['representative']}` | "
                 + ", ".join(f"`{m}`" for m in c["members"]) + " |")
    L += ["", "## 边界（与结论同页，勿删）", ""]
    for b in rep["boundaries"]:
        L.append(f"- {b}")
    L.append("")
    return "\n".join(L)


def _n(v, d=4):
    return "—" if v is None else f"{float(v):.{d}f}"


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    r = run()
    print(json.dumps({k: r.get(k) for k in ("n_factors", "n_likely_real", "n_fails_oos",
                                            "n_likely_overfit")}, ensure_ascii=False))
