# -*- coding: utf-8 -*-
r"""factors/factory/diversity.py — 搜索多样性坍塌监控 + 自适应注入（LoRD / StableRank 的方法论迁移）

## 为什么要这个模块（对标 AlphaGPT 的哪一部分）

AlphaGPT（github.com/imbue-bit/AlphaGPT）在模型侧有两件"防退化"的东西：

1. `model_core/alphagpt.py::StableRankMonitor` —— 用**稳定秩** stable rank = ‖W‖_F² / σ_max²
   度量参数矩阵的**有效维数**（不是名义维数）。秩坍塌 ⇒ 有效维数掉到 1~2 ⇒ 模型只会背一种模式。
2. `model_core/alphagpt.py::NewtonSchulzLowRankDecay`（LoRD）—— 训练时**主动把参数往低秩方向压**，
   `lord/experiment.py` 用「phase diagram + SVD 谱 + attention 图」证明它改变的是**学习到的算法结构**。

本仓的生成器是**奖励驱动进化搜索**（`.venv` 无 torch，见 `generator.py` 模块头），没有注意力矩阵，
但**有完全相同性质的失效模式**，而且已被实证：

* 本仓审计记录（`docs/因子工厂_AlphaGPT_20261004.md` §4.5、`_tmp/audit4/`）：ICIR 榜首常被**池内
  因子的变形**占领（与锚点相关 0.78~1.00）；`sample` 的合法采样里，同一族结构占比很高；
* 进化的精英池若被同族占满，交叉/变异只在**同一族内**发生 ⇒ 代数增加但**有效搜索方向不增加**
  —— 这就是"种群秩坍塌"，与 LoRD 要治的是同一件事（只不过发生在**公式种群**而不是权重矩阵）。

## 本模块的做法（把"权重矩阵的秩"翻译成"公式种群的秩"）

| AlphaGPT（权重空间） | 本模块（公式/信号空间） |
|---|---|
| 参数矩阵 W 的 stable rank | **精英信号矩阵**（列=候选、行=交易日×个股的截面 rank）的 stable rank |
| 注意力矩阵的秩坍塌 | **精英两两截面相关** > 阈值 ⇒ 有效方向数不涨 |
| LoRD：往低秩方向压（正则） | **反向**：检出坍塌 ⇒ 注入**正交候选**（把种群往"不相关"方向推） |
| 每 100 步监测 stable rank | 每 `check_every` 代监测一次（默认每代） |

★ 方向为什么相反（必须说清，勿写成"复刻 LoRD"）：AlphaGPT 用低秩**抑制过拟合**（它要泛化到样本外
  序列）；本仓要的是**搜索广度**（公式空间极大、每轮预算 480 条），坍塌的代价是"整轮白跑"，
  所以对应动作是**注入正交个体**而不是压秩。**借鉴的是度量（stable rank）与"用度量驱动一个动作"
  这套机制，不是那一条衰减公式。**

## 与既有去重闸门的分工（别重复造轮子）

* `reward.evaluate_candidate` 的去重闸门：**候选 × 池内锚点**（回答"这条因子有没有增量"）；
* 本模块：**候选 × 候选**（回答"这批候选彼此还有没有差别"）。
两者都不做，就会出现"整批候选都正交于锚点、但彼此是同一条"的情况（旧实现只能靠人看报告发现）。

## 配置（`config/factor_factory.yaml::search.diversity`，缺省见 DEFAULTS）

    search:
      diversity:
        enabled: true
        check_every: 1          # 每 N 代检查
        top_k: 12               # 参与诊断的精英条数（信号相关 O(k²)，别开太大）
        signal_corr_max: 0.80   # 精英两两平均 |相关| 上限
        stable_rank_min: 3.0    # 精英信号矩阵有效秩下限（独立方向数）
        unique_ratio_min: 0.60  # 唯一 canonical / 精英数 下限
        inject_n: 4             # 坍塌时注入的新个体数
        inject_ortho_max: 0.30  # 注入个体与精英的最大 |相关| 上限
        nan_fill: 0.5           # 堆叠信号矩阵时把缺失 rank 填成中性值（仅影响 stable rank）

★ **默认 `enabled: true`**（与 `dual_seq_admission` 的"默认关闭"不同）：本模块**不改变采样分布**
  （只改精英选择与注入），同种子抽样的公式串**不变**；关掉它只是少做一次诊断 + 少注入。
  ⇒ 与历史轮次的 `stage_a.evaluated` 仍可对照（差异仅来自精英池变了 ⇒ 后续代的子代不同）。
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(BASE))

from factors.factory.panel import _row_pearson, rank                      # noqa: E402

__all__ = ["DEFAULTS", "resolve", "stable_rank", "stack_signals", "stable_rank_of_signals",
           "signal_corr", "token_diversity", "assess", "elite_mats", "pick_orthogonal"]

DEFAULTS: dict = {
    "enabled": True,
    "check_every": 1,
    "top_k": 12,
    "signal_corr_max": 0.80,
    "stable_rank_min": 3.0,
    "unique_ratio_min": 0.60,
    "inject_n": 4,
    "inject_ortho_max": 0.30,
    "nan_fill": 0.5,
    "min_n": 3,                 # 少于 3 条不判坍塌（样本不足，避免假警报）
}

_INT_KEYS = ("check_every", "top_k", "inject_n", "min_n")
_FLOAT_KEYS = ("signal_corr_max", "stable_rank_min", "unique_ratio_min",
               "inject_ortho_max", "nan_fill")


def resolve(cfg: dict | None = None) -> dict:
    """配置 → 完整参数（缺省回退 DEFAULTS；类型强制；非法值不崩）"""
    out = dict(DEFAULTS)
    for k, v in (cfg or {}).items():
        if k not in DEFAULTS:
            continue
        out[k] = v
    out["enabled"] = bool(out["enabled"])
    for k in _INT_KEYS:
        try:
            out[k] = int(out[k])
        except (TypeError, ValueError):
            out[k] = DEFAULTS[k]
    for k in _FLOAT_KEYS:
        try:
            out[k] = float(out[k])
        except (TypeError, ValueError):
            out[k] = DEFAULTS[k]
    out["check_every"] = max(1, out["check_every"])
    out["top_k"] = max(2, out["top_k"])
    out["inject_n"] = max(0, out["inject_n"])
    return out


# ---------------------------------------------------------------- 秩度量
def stable_rank(mat) -> float:
    """stable rank = ‖M‖_F² / σ_max²（★与 `StableRankMonitor.compute` **同式**）

    * 性质：= Σσ_i² / σ_max²，是**有效维数**的连续度量；全等列 ⇒ 1.0，正交列 ⇒ 列数。
    * 实现：`np.linalg.svd(compute_uv=False)` 只取奇异值，不做完整分解；
      行数远大于列数（交易日×个股 ≫ 候选数）⇒ 代价由列数决定。
    * 全零/空矩阵 ⇒ `0.0`（不是 NaN：调用方要拿它做 `>=` 比较）。
    """
    A = np.asarray(mat, dtype=float)
    if A.ndim != 2 or A.size == 0:
        return 0.0
    A = A[np.isfinite(A).all(axis=1)]
    if A.shape[0] < 1 or A.shape[1] < 1:
        return 0.0
    s = np.linalg.svd(A, compute_uv=False)
    if s.size == 0 or not np.isfinite(s[0]) or s[0] <= 0:
        return 0.0
    return float((s ** 2).sum() / (s[0] ** 2))


def stack_signals(ranks: list[pd.DataFrame], nan_fill: float = 0.5) -> np.ndarray:
    """已 rank 的因子面板列表 → 堆叠矩阵 `(格数, 候选数)`（列=候选，行=日期×个股）

    ★ 为什么先 rank 再堆：不同因子的量纲/分布不可比（`ret20` ~ 0.01 量级、`turn1` ~ 1 量级），
      直接堆叠等于让量纲大的因子独占方差。**逐日截面 rank** 把每条因子变到同一尺度，
      与去重闸门/ICIR 用的是同一套口径（`panel.rank`）。
    ★ 缺失格填 `nan_fill`（默认 0.5 = rank 中位）：只影响数值，不参与任何"因子好坏"结论。
    ★★ **本函数的输出只用于算相关矩阵，不要直接喂 SVD** —— 这是实测踩到的坑，勿删：
      逐日截面 rank 在同一天内对每列都是同一组 {1/n,…,1} 的置换 ⇒ 该天 Σ_列 恒为常数
      ⇒ 原始堆叠矩阵里存在一个**巨大的共模方向**（量级 ∝ √格数），σ_max 吃掉 80%+ 能量。
      实测（4 条**完全独立**的随机因子、40 天 × 30 只）：直接 SVD 的 stable rank = **1.22**（判成坍塌！），
      按行中心化后 ≈ 2.8~3.4，而**先标准化列再取相关矩阵**的 stable rank = **3.45**（最接近"4 条独立信号"）。
      ⇒ 本模块用 `stable_rank_of_signals()`（相关矩阵口径），不用原始矩阵。
    """
    if not ranks:
        return np.zeros((0, 0), dtype=float)
    cols = None
    idx = None
    for r in ranks:
        c = pd.Index(r.columns)
        i = pd.Index(r.index)
        cols = c if cols is None else cols.intersection(c)
        idx = i if idx is None else idx.intersection(i)
    if cols is None or idx is None or len(cols) == 0 or len(idx) == 0:
        return np.zeros((0, 0), dtype=float)
    mat = np.column_stack([
        r.loc[idx, cols].to_numpy(dtype=float).ravel() for r in ranks
    ])
    return np.where(np.isfinite(mat), mat, float(nan_fill))


def stable_rank_of_signals(ranks: list[pd.DataFrame], nan_fill: float = 0.5) -> float:
    """候选信号矩阵的**有效独立方向数**（相关矩阵口径的 stable rank）

    `C = ZᵀZ / n`，`Z` = 逐列标准化后的堆叠矩阵（常数列 → 全 0，不污染）；返回
    `stable_rank(C) = Σλ² / λ_max²`。性质（实测，n=383k 行）：
      · 12 条独立 → **11.79**；6 条 → 5.92；4 条 → 3.96（上界 = 候选数 k）
      · 全部同一条 → **1.0**；2 条同一条 → 1.0
    ⇒ 与"独立方向数"同义，且**与量纲/共模无关**（相关系数对加常数不敏感）。
    """
    M = stack_signals(ranks, nan_fill=nan_fill)
    if M.ndim != 2 or M.size == 0:
        return 0.0
    if M.shape[1] < 2:
        return 1.0 if M.shape[0] > 0 else 0.0
    mu = M.mean(axis=0)
    sd = M.std(axis=0)
    Z = (M - mu) / np.where(sd > 0, sd, np.inf)          # 常数列 → 0（不产生 NaN）
    C = (Z.T @ Z) / max(1, Z.shape[0])
    return stable_rank(C)


def signal_corr(ranks: list[pd.DataFrame], min_n: int = 20) -> dict:
    """两两**逐日截面相关的时间均值**（与去重闸门 `xs_corr` 同式，但复用已 rank 的帧）

    返回 `{pairs, mean_abs, max_abs, matrix, note}`；`matrix[i][j]` 是带符号均值相关。
    ★ 复用 `panel._row_pearson`（不是另写一份 Pearson）：一次 rank 已付过，这里只算对齐+中心化。
    """
    n = len(ranks)
    out = {"pairs": 0, "mean_abs": None, "max_abs": None,
           "matrix": [[None] * n for _ in range(n)],
           "note": "逐日截面相关的时间均值（rank 后 Pearson = Spearman 口径）"}
    if n < 2:
        return out
    vals: list[float] = []
    for i in range(n):
        out["matrix"][i][i] = 1.0
        for j in range(i + 1, n):
            c = _row_pearson(ranks[i], ranks[j], min_n=min_n).dropna()
            v = float(c.mean()) if len(c) else float("nan")
            out["matrix"][i][j] = out["matrix"][j][i] = (round(v, 4) if v == v else None)
            if v == v:
                vals.append(abs(v))
            out["pairs"] += 1
    if vals:
        out["mean_abs"] = round(float(np.mean(vals)), 4)
        out["max_abs"] = round(float(np.max(vals)), 4)
    return out


# ---------------------------------------------------------------- 结构多样性（token 面）
def _jaccard(a, b) -> float:
    sa, sb = set(a), set(b)
    if not sa and not sb:
        return 1.0
    return len(sa & sb) / max(1, len(sa | sb))


def _entropy(vals: list[str]) -> float | None:
    """归一化 Shannon 熵（0=全是一种 token，1=完全均匀）—— 度量"公式用的算子/叶子有多散" """
    if not vals:
        return None
    _, cnt = np.unique(np.asarray(vals, dtype=object).astype(str), return_counts=True)
    p = cnt / cnt.sum()
    h = float(-(p * np.log(p)).sum())
    hmax = math.log(len(p)) if len(p) > 1 else 0.0
    return round(h / hmax, 4) if hmax > 0 else 0.0


def token_diversity(tokens_list: list[list[str]],
                    canonical_ids: list[str] | None = None) -> dict:
    """公式**结构**多样性（不跑数据，纯 token 面）

    * `unique_ratio` = 唯一 canonical 数 / 条数（canonical 由 `vm.canonical_form` 给，
      没有则退化为 token 元组唯一性）—— 度量"这堆公式是不是同一族"；
    * `jaccard_mean` = 两两 token 集合 Jaccard 均值（同族公式的 token 高度重叠）；
    * `leaf_entropy` / `op_entropy` = 叶子/算子使用分布的归一化熵（越低越"只用那两三个算子"）。
    """
    ts = [list(t or []) for t in tokens_list]
    n = len(ts)
    keys = list(canonical_ids or [])
    if len(keys) != n:
        keys = ["|".join(t) for t in ts]
    uniq = len(set(keys))
    jac = None
    if n >= 2:
        vals = [_jaccard(ts[i], ts[j]) for i in range(n) for j in range(i + 1, n)]
        jac = round(float(np.mean(vals)), 4) if vals else None
    # 拆叶子/算子：叶子是 arity=0 的 token（由调用方给的词表无法在这里拿到 ⇒ 用启发式：
    #   全大写且长度>1 的视为算子，其余视为特征。★与 `ops.py` 的注册表命名约定一致
    #   （算子一律全大写；特征一律小写/下划线）——不引入第二份词表副本。
    op_tokens, leaf_tokens = [], []
    for t in ts:
        for tok in t:
            (op_tokens if (tok.isupper() and len(tok) > 1) else leaf_tokens).append(tok)
    return {"n": n, "unique": uniq,
            "unique_ratio": round(uniq / n, 4) if n else None,
            "jaccard_mean": jac,
            "leaf_entropy": _entropy(leaf_tokens),
            "op_entropy": _entropy(op_tokens),
            "note": ("token 面结构多样性（不跑数据）；unique 用 canonical_id（剥单调包装后的规范型），"
                     "因此 `ABS(x)`/`RANK(x)` 与 `x` 会被算作同一条")}


# ---------------------------------------------------------------- 综合评估
def assess(mats: list[pd.DataFrame], tokens_list: list[list[str]],
           canonical_ids: list[str] | None = None, cfg: dict | None = None,
           min_n_corr: int = 20, ranks: list[pd.DataFrame] | None = None) -> dict:
    """精英群体检：结构面 + 信号面 → 是否**坍塌**（及原因）

    参数 `mats` 与 `tokens_list` 必须**一一对应**（同一批候选）。塌不塌的判据三条：
      ① 精英两两平均 |截面相关| > `signal_corr_max`（彼此几乎是同一条因子）；
      ② 精英信号矩阵 stable rank < `stable_rank_min`（有效方向数不足）；
      ③ 唯一 canonical 占比 < `unique_ratio_min`（结构上就是同一族）。
    `ranks`：**可直接复用**的已 rank 面板（调用方若已算过就传进来，省 k 次 rank；
      生成器正是先 rank 一次、再同时用于 `assess` 与 `pick_orthogonal`）。
    ★ 返回的 `collapse` **只是给生成器的动作信号**，不参与任何"因子好坏"的判定（那是 Stage A/B 的事）。
    """
    c = resolve(cfg)
    n = min(len(mats), len(tokens_list))
    mats, tokens_list = mats[:n], tokens_list[:n]
    out: dict = {"enabled": bool(c["enabled"]), "n": n, "collapse": False, "reasons": [],
                 "config": {k: c[k] for k in ("top_k", "signal_corr_max", "stable_rank_min",
                                              "unique_ratio_min", "inject_n",
                                              "inject_ortho_max", "check_every")}}
    td = token_diversity(tokens_list, (canonical_ids[:n] if canonical_ids else None))
    out.update(token=td)
    if n < int(c["min_n"]):
        out["note"] = f"样本 {n} < min_n={c['min_n']} ⇒ 不判坍塌"
        return out

    ranks = [rank(m) for m in mats] if ranks is None else ranks[:n]
    sc = signal_corr(ranks, min_n=min_n_corr)
    sr = stable_rank_of_signals(ranks, nan_fill=float(c["nan_fill"]))
    out.update(signal_corr=sc, stable_rank=round(float(sr), 4),
               stable_rank_basis=("相关矩阵口径（C=ZᵀZ/n，Z=逐列标准化）；"
                                  "上界=候选数；12 条独立实测 11.79、同一族 1.0"))

    if sc["mean_abs"] is not None and sc["mean_abs"] > float(c["signal_corr_max"]):
        out["reasons"].append(
            f"信号同构：精英两两平均 |相关| {sc['mean_abs']} > {c['signal_corr_max']}")
    if sr < float(c["stable_rank_min"]):
        out["reasons"].append(
            f"有效秩不足：stable rank {round(float(sr), 3)} < {c['stable_rank_min']}")
    ur = td.get("unique_ratio")
    if ur is not None and ur < float(c["unique_ratio_min"]):
        out["reasons"].append(
            f"结构同族：唯一 canonical 占比 {ur} < {c['unique_ratio_min']}")
    out["collapse"] = bool(out["reasons"])
    return out


# ---------------------------------------------------------------- 注入
def elite_mats(tokens_list: list[list[str]], feat_mats: dict, fwd: pd.DataFrame,
               ops=None) -> list[pd.DataFrame]:
    """候选 token → 与 `fwd` 对齐的因子面板列表（**已 reindex**，供本模块直接消费）

    求值失败/常量的候选**跳过**（返回列表可能比 tokens 短 ⇒ 调用方须按 `assess` 的 n 对齐；
    实际上注入前只对**通过 Stage A 的精英**调用，失败率极低，且 `assess` 自带 n 截断）。
    """
    from factors.factory.vm import execute
    feats = list(feat_mats.keys())
    out = []
    for t in tokens_list:
        ex = execute(t, feats, feat_mats, ops)
        if not ex.get("ok"):
            continue
        out.append(ex["matrix"].reindex(index=fwd.index, columns=fwd.columns).astype(float))
    return out


def pick_orthogonal(cand_tokens: list[list[str]], base_ranks: list[pd.DataFrame],
                    feat_mats: dict, fwd: pd.DataFrame, ortho_max: float, n: int,
                    ops=None, min_n_corr: int = 20) -> tuple[list[list[str]], list[dict]]:
    """从候选 token 里挑出**与精英最大 |相关| < ortho_max** 的 n 条（注入用）

    * `base_ranks`：精英的**已 rank** 面板（`assess` 内部算过；这里是第二遍用，不重复 rank）；
    * 返回 `(选中 tokens, 逐条诊断)`；诊断含每条候选的 `max_abs_corr`（便于报告"为什么没注入够"）；
    * 不足 n 条 ⇒ **返回实际条数**（不硬凑：硬凑就等于又注入了同族个体，抵消本模块的目的）。
    """
    from factors.factory.vm import execute
    take, diag = [], []
    feats = list(feat_mats.keys())
    for t in cand_tokens:
        if len(take) >= n:
            break
        ex = execute(t, feats, feat_mats, ops)
        if not ex.get("ok"):
            diag.append({"tokens": list(t), "status": ex.get("kind"), "max_abs_corr": None,
                         "accepted": False})
            continue
        m = ex["matrix"].reindex(index=fwd.index, columns=fwd.columns).astype(float)
        r = rank(m)
        best = 0.0
        for br in base_ranks:
            c = _row_pearson(r, br, min_n=min_n_corr).dropna()
            if len(c):
                best = max(best, abs(float(c.mean())))
        ok = best < float(ortho_max)
        diag.append({"tokens": list(t), "status": "ok", "max_abs_corr": round(best, 4),
                     "accepted": bool(ok)})
        if ok:
            take.append(list(t))
    return take, diag
