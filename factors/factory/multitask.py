# -*- coding: utf-8 -*-
r"""factors/factory/multitask.py — 多目标（多期限）联合打分（AlphaGPT MTP 多头的迁移）

## 对标 AlphaGPT 的哪一部分

`model_core/alphagpt.py::MTPHead`（Multi-Task Pooling Head）给生成器装了 **3 个任务头**
（`num_tasks=3`）+ 一个**路由器**（`task_router`：`Linear→ReLU→Linear→softmax` 产出 `task_probs`），
输出是 `Σ_k p_k · head_k(x)`。作者的意图很直接：**别只优化一个目标，让不同任务各自出分、
再按输入自适应加权**。`engine.py` 的 REINFORCE 只回传**一个**标量 reward，所以多头在这里
实际起的是"**把多个目标合成一个可训练标量**"的作用。

本仓的 Stage A reward 是**单目标**：`|ICIR|@ic_horizon=20` 日。这有一个已知后果：
**只对 5 日日收益有预测力、对 20 日反向的公式，和"两个期限都同向"的公式，得分几乎一样**
（因为只用 20 日算 ICIR，5 日的信息完全没进打分）。多期限联合打分要解决的就是这件事。

## 本模块的口径（**如实声明：是迁移，不是复刻**）

| AlphaGPT | 本模块 |
|---|---|
| 3 个任务头（各自一套参数） | 3 个**预测期限** `h ∈ {5,20,60}`，各自算截面 ICIR |
| `task_probs` 路由器（每样本一组权重） | **无学习路由器**：改为「等权均值 + 最差期限惩罚」（权重固定、可解释） |
| 多头输出加权求和 | `reward_mt = w·[(1−c)·mean_h|t_h| + c·min_h t_h]`，并入 Stage A |

★ **为什么不做学习路由器**：路由器要有**训练数据与梯度**才能学；本仓生成器是进化搜索，
  没有反向传播。硬造一个"路由器"只会变成又一组拍脑袋的权重，还会让 reward 不可解释。
  所以这里**只迁移"多目标"这个结构**，权重走配置（`weight` / `consistency_share`），
  并在归档里把三个期限的 ICIR 逐条留痕（可事后复核）。
★ `min_h t_h` 项**带符号**：`t_h = tanh(icir_h·direction / scale)` ⇒ 某期限方向相反时 t_h<0，
  直接扣分。这正是旧口径看不见的东西（20 日单口径下，5 日反向不会被惩罚）。

## 配置（`config/factor_factory.yaml::multitask`，缺省见 DEFAULTS）

    multitask:
      enabled: false            # ★默认关闭 = 历史判定口径逐字不变（可复现优先）
      horizons: [5, 20, 60]
      weight: 0.5               # reward_mt 的权重（加进 Stage A reward）
      consistency_share: 0.5    # 0=只看平均强度；1=只看最差期限（方向一致才给分）
      icir_scale: 0.35          # tanh 的尺度（与 reward.REWARD_W 的 icir 项同尺度）
      min_horizon_icir_gate: null   # 非空 ⇒ 每个期限 |ICIR| 都须 ≥ 该值才算过 ICIR 门（可选）

★ 默认 `enabled: false` 的理由与 `dual_seq_admission` 相反、与 `icir_gate_hac` 相同：
  **判定口径变了就不能与历史轮次混比**。默认关闭 ⇒ 历史结论逐字不变；要用就显式打开，
  且报告/归档 `gate_set.multitask` 会写明本轮用的是哪套。
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(BASE))

from factors.factory.panel import _row_pearson                                # noqa: E402

__all__ = ["DEFAULTS", "resolve", "horizon_icirs", "score", "gate_ok"]

DEFAULTS: dict = {
    "enabled": False,
    "horizons": [5, 20, 60],
    "weight": 0.5,
    "consistency_share": 0.5,
    "icir_scale": 0.35,
    "min_horizon_icir_gate": None,
}


def resolve(cfg: dict | None = None) -> dict:
    """配置 → 完整参数（缺省回退 DEFAULTS；类型强制；非法值不崩、回退缺省）"""
    out = dict(DEFAULTS)
    for k, v in (cfg or {}).items():
        if k in DEFAULTS:
            out[k] = v
    out["enabled"] = bool(out["enabled"])
    try:
        hs = [int(h) for h in (out.get("horizons") or [])]
    except (TypeError, ValueError):
        hs = list(DEFAULTS["horizons"])
    hs = sorted({h for h in hs if h > 0}) or list(DEFAULTS["horizons"])
    out["horizons"] = hs
    for k in ("weight", "consistency_share", "icir_scale"):
        try:
            out[k] = float(out[k])
        except (TypeError, ValueError):
            out[k] = DEFAULTS[k]
    out["consistency_share"] = min(1.0, max(0.0, out["consistency_share"]))
    out["icir_scale"] = out["icir_scale"] if out["icir_scale"] > 0 else DEFAULTS["icir_scale"]
    g = out.get("min_horizon_icir_gate")
    try:
        out["min_horizon_icir_gate"] = (float(g) if g is not None else None)
    except (TypeError, ValueError):
        out["min_horizon_icir_gate"] = None
    return out


def horizon_icirs(fr: pd.DataFrame, fwd_ranks: dict, direction: int = 1,
                  min_n: int = 20) -> dict:
    """逐期限算 **方向对齐后的 ICIR**：`{horizon: {icir, icir_aligned, n_ic}}`

    * `fr`：**已 rank** 的候选因子面板（`panel.rank(f)`）；
    * `fwd_ranks`：`{horizon: 已 rank 的前瞻收益面板}`（**预先算好一次、全体候选复用** —— 这是
      多期限不算太贵的关键：每个候选只多付 `_row_pearson`，不用重算 rank）；
    * `direction`：主期限的 IC 方向（±1）。`icir_aligned = icir · direction` ⇒ 正 = 与主期限同向；
    * 与主口径一致：IC 用**逐日截面**（rank 后 Pearson = Spearman），ICIR = mean/std（未年化）。
    """
    out: dict = {}
    for h, rf in (fwd_ranks or {}).items():
        c = _row_pearson(fr, rf, min_n=min_n).dropna()
        n = int(len(c))
        if n < 4:
            out[str(h)] = {"icir": None, "icir_aligned": None, "n_ic": n}
            continue
        m, s = float(c.mean()), float(c.std(ddof=1))
        icir = (m / s) if s > 0 else None
        out[str(h)] = {"icir": round(float(icir), 4) if icir is not None else None,
                       "icir_aligned": (round(float(icir) * int(direction), 4)
                                        if icir is not None else None),
                       "n_ic": n}
    return out


def score(h: dict, cfg: dict | None = None) -> dict:
    """多期限 ICIR 画像 → 多目标分（`reward_mt` 加进 Stage A reward）

    `reward_mt = weight · [ (1−c)·mean_h tanh(|icir_h|/scale) + c·min_h tanh(icir_aligned_h/scale) ]`
    * 第一项：**广度** —— 各期限都有预测力（不管方向）；
    * 第二项：**一致性** —— 最差的那个期限（**带符号**）也在同方向上，反向的期限直接扣分；
    * 缺值期限不参与（`n_ic` 不足 ⇒ 不进 mean/min，避免"短窗口域"被误判）。
    """
    c = resolve(cfg)
    vals_abs, vals_signed = [], []
    for k, rec in (h or {}).items():
        a = rec.get("icir")
        b = rec.get("icir_aligned")
        if a is None or b is None:
            continue
        vals_abs.append(abs(float(a)))
        vals_signed.append(float(b))
    out = {"enabled": bool(c["enabled"]), "horizons": c["horizons"],
           "n_usable": len(vals_abs), "mean_abs": None, "min_aligned": None,
           "term_breadth": None, "term_consistency": None, "reward_mt": 0.0}
    if not vals_abs:
        out["note"] = "所有期限 IC 样本不足 ⇒ 多目标项为 0（不扣分也不加分）"
        return out
    sc = float(c["icir_scale"])
    tb = float(np.mean([np.tanh(v / sc) for v in vals_abs]))
    tc = float(np.min([np.tanh(v / sc) for v in vals_signed]))
    share = float(c["consistency_share"])
    out.update(mean_abs=round(float(np.mean(vals_abs)), 4),
               min_aligned=round(float(np.min(vals_signed)), 4),
               term_breadth=round(tb, 4), term_consistency=round(tc, 4),
               reward_mt=round(float(c["weight"]) * ((1 - share) * tb + share * tc), 5))
    return out


def gate_ok(h: dict, cfg: dict | None = None) -> tuple[bool, str | None]:
    """可选严格门槛：**每个期限** |ICIR| ≥ `min_horizon_icir_gate`（默认关闭 ⇒ 恒 True）

    ★ 与 `reward.score` 的分工：`score` 影响**排序**（便宜、有梯度感），`gate_ok` 影响**过门**
      （严格、默认关）。打开就会改变"通过/淘汰"的判定 ⇒ 必须与历史轮分行分开报。
    """
    c = resolve(cfg)
    g = c.get("min_horizon_icir_gate")
    if g is None:
        return True, None
    bad = []
    for k, rec in (h or {}).items():
        a = rec.get("icir")
        if a is None or abs(float(a)) < float(g):
            bad.append((k, a))
    if bad:
        return False, f"期限 ICIR 未达 {g}: {bad}"
    return True, None
