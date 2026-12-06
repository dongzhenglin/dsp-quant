# -*- coding: utf-8 -*-
r"""factors/factory/reward.py — 因子工厂打分（AlphaGPT 的"reward"在本仓的落地）

## 为什么打分口径是这套（读完再改）
AlphaGPT 的灵魂是「**怎么打分决定挖出什么因子**」。它的原始 reward 是 meme 场景的
净 PnL 组合分；本仓**不能照抄**，因为工作区两条铁律在此：

1. **截面 ICIR 只是门票，组合层 T+1 才是裁决**（8% 转化率实证）——
   所以打分必须**两级**：Stage A 便宜（ICIR/覆盖/去重）做海选，Stage B 昂贵
   （组合层 T+1 净超额）做裁决，只有 top-K 进 Stage B，把海选成本压到最低。
2. **同构因子会霸榜**（历史实证：ICIR 榜首与池内锚点相关 0.78~1.00）——
   所以去重项是**前置惩罚**，不是事后过滤：与锚点相关越高，reward 越低。

## reward 结构

    Stage A（每条候选都算）
        reward_a = 1.0·tanh(|ICIR|/0.35) + 0.5·tanh(|t|/3) + 0.5·novelty
                   − 惩罚（语法/常量/实现异常 −3；覆盖率不足 −2；退化并列 −1；低覆盖 −0.5）
        novelty  = clamp(1 − max_锚点|Spearman|, 0, 1)

    Stage B（仅 top-K）
        reward_b = 组合层**每期净超额(pp)**（主信号）+ 绝对口径(年化>0 且夏普>0.5) 的标记

★ 诚实条款：Stage A 的 reward 只是**代理**（proxy）。任何"挖到的因子好"的结论都必须由
  Stage B + 九步门槛给出，并如实报告"全灭"（全灭是有效输出，不是失败）。

## ★2026-10-06 P0-2【显著性口径修复】—— 读这段再引用任何 t 值
审计实测（`_tmp/audit4/审计报告_覆盖率专项.md` §2b）：原 `t = ICIR·√n_ic` 把 **1,259 个
重叠 20 日前瞻的日度 IC 当独立观测**，而日度 IC 序列强自相关（ffill/事件域 ρ1≈0.95）
⇒ **t 高估 3.6~3.8 倍**（`insti_cnt` −2.93→−0.78、`div_ttm` −4.27→−1.18、`halt_cnt20` 2.02→0.53）。
且**归档不存日度 IC 序列** ⇒ "是否显著高于噪声"不可识别（零模型期望在 0.04×~∞ 摆动）。

本模块现在的口径（**并列披露，不静默替换**）：

| 字段 | 公式 | 用途 |
|---|---|---|
| `t` | `ICIR·√n_ic`（**旧口径，逐字保留**） | 仅供与历史归档对比 |
| `t_hac` | `x̄ / √(γ0·(1+2Σw_kρ_k)/n)`，`γ0=Σ(x−x̄)²/n` | **新口径**：Newey-West(Bartlett, lag=`hac_lag`=20) |
| `n_eff` | `n / (1 + 2Σ_{k=1..K}(1−k/(K+1))·ρ_k)` | 有效独立样本（同一 Bartlett 权重） |
| `t_neff` | `t·√(n_eff/n)` | `n_eff` 口径的等价 t（对拍 `t_hac`） |
| `icir` | `x̄/s`，`s=`样本 std(ddof=1)，**未年化** | 历史口径 |
| `icir_ann` | `icir·√252`，`icir_annualized=True` | 明确标注"年化"的唯一字段 |

★ 日度 IC 序列**每条候选都入归档**（`ic_series`，int16 定点 + base64，`≈3.4KB/条`）⇒
  审计可**独立复算** N_eff/HAC（解码见 `decode_ic_series`；`ic_stats` 里的数字是解码后的同一套公式）。
★ 可选严格门槛 `gates.icir_gate_hac`（**默认关闭 = null**）：给数字时要求 `|t_hac| ≥ 该值`
  才算 `pass_icir`（口径在归档 `gate_set`/报告里明确标注）。默认关闭 ⇒ **历史可复现**。
"""
from __future__ import annotations

import base64
import sys
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(BASE))

from factors.factory.panel import (coverage_by_year, daily_rank_ic, rank, tie_ratio,  # noqa: E402
                                   xs_corr)
from factors.factory import multitask as _mtmod                                     # noqa: E402
from factors.factory.vm import canonical_form, execute, to_prefix                   # noqa: E402

__all__ = ["evaluate_candidate", "stage_a_reward", "combo_eval", "REWARD_W", "PENALTY",
           "ic_stats", "encode_ic_series", "decode_ic_series", "IC_ENC", "HAC_LAG_DEFAULT"]

REWARD_W = {"icir": 1.0, "t": 0.5, "novelty": 0.5}
PENALTY = {"syntax": -3.0, "constant": -3.0, "impl": -3.0,
           "coverage": -2.0, "degenerate": -1.0, "sparse": -0.5}

# ---------------------------------------------------------------- ★P0-2 显著性口径
HAC_LAG_DEFAULT = 20          # Newey-West/Bartlett 滞后阶（默认 = ic_horizon，重叠窗长度）
IC_ENC = "int16b64/1e4"       # 日度 IC 序列归档编码：int16 定点（scale 1e4）+ base64
IC_SCALE = 1e4
IC_NAN = -32768               # int16 哨兵（|IC| ≤ 1 ⇒ 1e4 定点永远不会撞上 -32768）
TRADING_DAYS = 252


def ic_stats(ic: pd.Series, lag: int = HAC_LAG_DEFAULT, horizon: int | None = None) -> dict:
    """日度 IC 序列 → **并列**的显著性口径（★P0-2 的核心；公式见模块头）。

    ★ 为什么必须用 HAC 而不是 `ICIR·√n`：IC 是 20 日**重叠**前瞻收益算出来的，相邻日的 IC
      共享 19/20 的信息 ⇒ 序列强自相关（实测 ffill/事件域 ρ1≈0.95）⇒ 名义 n 严重高估独立样本数。
      Bartlett 核 HAC（Newey-West）是处理这类重叠/自相关的标准做法，且 `n_eff` 与 `t_hac`
      用**同一个** `Σw_kρ_k`，两者必然自洽（`t_neff` 就是对拍用的第三个量）。

    ★ `t_neff = t·√(n_eff/n)` 与 `t_hac` 只差 `√((n−1)/n)`（γ0 用 n 还是 n−1 的差别），
      实测相对差 < 0.1%；两者都存，便于审计独立复核。
    """
    x = np.asarray(pd.Series(ic).dropna(), dtype=float)
    n = int(x.size)
    out = {"n_ic": n, "hac_lag": int(lag), "icir_annualized": False,
           "formula": {"t": "ICIR*sqrt(n_ic)（旧口径，重叠窗视为独立）",
                       "t_hac": "mean/sqrt(gamma0*(1+2*sum_k w_k*rho_k)/n), w_k=1-k/(K+1)（Newey-West/Bartlett）",
                       "n_eff": "n/(1+2*sum_k w_k*rho_k)",
                       "t_neff": "t*sqrt(n_eff/n)",
                       "icir": "mean/std(ddof=1)  未年化",
                       "icir_ann": "icir*sqrt(252)  ★年化"}}
    if n < 4:
        out.update(ic_mean=None, ic_std=None, icir=None, icir_ann=None, t=None, t_hac=None,
                   n_eff=None, t_neff=None, lag1_autocorr=None, sum_rho_bartlett=None,
                   note="IC 样本 <4，显著性口径不可估")
        return out
    mean = float(x.mean())
    sd = float(x.std(ddof=1))
    d = x - mean
    gamma0 = float((d * d).sum()) / n                       # HAC 的 γ0（有偏，与时序文献一致）
    den = float((d * d).sum())
    rho = []
    for k in range(1, int(lag) + 1):
        if k >= n:
            break
        rho.append(float((d[:-k] * d[k:]).sum() / den) if den > 0 else 0.0)
    w = float(sum((1.0 - (i + 1) / (lag + 1)) * r for i, r in enumerate(rho)))
    factor = 1.0 + 2.0 * w
    icir = mean / sd if sd > 0 else None
    t = mean / (sd / np.sqrt(n)) if sd > 0 else None
    n_eff = (n / factor) if factor > 0 else None
    t_hac = (mean / np.sqrt(gamma0 * factor / n)) if (factor > 0 and gamma0 > 0) else None
    t_neff = (t * np.sqrt(n_eff / n)) if (t is not None and n_eff is not None) else None
    out.update(
        ic_mean=round(mean, 6), ic_std=round(sd, 6),
        icir=(round(float(icir), 4) if icir is not None else None),
        icir_ann=(round(float(icir) * np.sqrt(TRADING_DAYS), 3) if icir is not None else None),
        t=(round(float(t), 3) if t is not None else None),
        t_hac=(round(float(t_hac), 3) if t_hac is not None else None),
        t_neff=(round(float(t_neff), 3) if t_neff is not None else None),
        n_eff=(round(float(n_eff), 1) if n_eff is not None else None),
        neff_ratio=(round(float(n_eff) / n, 4) if n_eff is not None else None),
        lag1_autocorr=(round(rho[0], 4) if rho else None),
        sum_rho_bartlett=round(w, 4),
        hac_factor=round(factor, 4),
        inflation_t=(round(float(t / t_hac), 2) if (t and t_hac) else None),
        n_eff_analytic_nh=(round(n / float(horizon), 1) if horizon else None),
        note=("★t 与 t_hac 并列：引用哪个必须写明；t 把重叠窗当独立，实际门槛强度被高估 "
              "√(1+2Σwρ) 倍" if n_eff else ""),
    )
    return out


def encode_ic_series(ic: pd.Series, index: pd.Index | None = None) -> dict:
    """日度 IC 序列 → 紧凑归档编码（int16 定点 ×1e4 + base64，~3.4KB/1259 日）。

    `index`：**评估窗口的完整交易日索引**（传入则把缺失日编成哨兵 `IC_NAN`）——
      保留"哪一天没有 IC"的信息，使 N_eff/HAC 可在**交易日轴**上复算（gap 不被悄悄压缩）。
    """
    s = pd.Series(ic).astype(float)
    if index is not None:
        s = s.reindex(pd.Index(index))
    vals = s.to_numpy(dtype=float)
    finite = np.isfinite(vals)
    # ★顺序很重要（2026-10-06 实测踩坑）：先对**有限值**做定点+限幅，**最后**才盖哨兵。
    #   若把哨兵 −32768 一起 clip 到 −32767，解码端就认不出"这天没有 IC"⇒ 20 个缺日会被
    #   当成 ±3.2767 的假 IC 混进序列（实测：n_ic 应为 1259 却解出 1279 个有限值、
    #   ρ1 0.645→0.928、t_hac −1.62→−1.47）。**修复由 _tmp/p0/p05_ic_recompute.py 独立复算发现**。
    q = np.clip(np.rint(np.nan_to_num(vals) * IC_SCALE), -32767, 32767)
    q = np.where(finite, q, IC_NAN).astype("<i2")
    err = (float(np.max(np.abs(q[finite] / IC_SCALE - vals[finite]))) if finite.any() else None)
    return {"enc": IC_ENC, "n_slots": int(q.size), "n_ic": int(finite.sum()),
            "scale": IC_SCALE, "nan_sentinel": IC_NAN, "quant_err_max": err,
            "index": ("评估窗口交易日顺序（缺失日=哨兵；逐日日期见归档 window.index_dates）"
                      if index is not None else "IC 序列自身顺序（未对齐交易日轴）"),
            "b64": base64.b64encode(q.tobytes()).decode("ascii")}


def decode_ic_series(blob: dict) -> np.ndarray:
    """归档编码 → float 数组（NaN = 哨兵）。★审计独立复算入口（只需 numpy + base64）"""
    q = np.frombuffer(base64.b64decode(blob["b64"]), dtype="<i2").astype(float)
    scale = float(blob.get("scale", IC_SCALE))
    out = q / scale
    return np.where(q == float(blob.get("nan_sentinel", IC_NAN)), np.nan, out)


# ---------------------------------------------------------------- Stage A
def evaluate_candidate(tokens, vocab, feat_mats: dict, fwd: pd.DataFrame,
                       anchors: dict, topn: int = 20, step: int = 20,
                       anchor_min_n: int = 20, anchor_ranks: dict | None = None,
                       fwd_ranks: dict | None = None, mt: dict | None = None) -> dict:
    """单条候选的 Stage A 评估（不碰组合层，便宜）。

    `anchor_ranks`：预计算的锚点截面 rank（`{name: rank(anchor)}`）—— 传入可省掉每条候选
    重复计算锚点 rank 的开销（实测约占单条评估的 40%）。
    `fwd_ranks` / `mt`：★多目标（多期限）联合打分（`multitask.py`；**默认关闭**）。
      `fwd_ranks = {horizon: rank(forward_returns(panel, horizon).loc[win])}` **由流水线预算一次、
      全体候选复用**；`mt` 是配置块（`enabled=True` 才会真正加分）。关闭时本函数行为与历史**逐字一致**。

    返回（无论成败都返回结构化结果，便于如实统计"为什么被淘汰"）：
      {tokens, readable, status, ok, coverage, ic_mean, icir, t, ic_win_rate, by_year,
       year_flip, direction, dedup{anchor: corr}, max_abs_corr, tie_ratio, reward_a, note}
      ★P0-2 新增（仅 `ok=True` 时）：`t_hac` / `n_eff` / `neff_ratio` / `lag1_autocorr` /
        `icir_ann`（年化，`icir_annualized=False` 标明 `icir` 未年化）/ `ic_stats`（全部口径 +
        公式字符串）/ **`ic_series`**（日度 IC 序列的定点+base64 归档编码，可独立复算 N_eff/HAC）。
      ★P1 新增：`canonical_id` / `canonical` / `canonical_tokens` / `canonical_folds`（规范型，
        折叠 = 剥最外层单调算子 + 实测恒真/恒假的 GATE；`canonical_evidence` 为实测依据）。
      ★P2 新增（凡式含 CORR*/REGBETA20）：`zero_var_window_share`（**零方差窗口占比**，
        窗口内一方恒定的格占比 ⇒ 相关系数/回归斜率数学上无定义 ⇒ NaN；这是"零重叶 × 双序列
        算子"覆盖率坍塌的**直接度量**）、`pair_low_window_share`（配对不足占比 = 纯数据稀疏）、
        `dual_window`（逐节点明细）。实测 `CORR20(halt_cnt20, hl_range)`：零方差占比 **98.74%**、
        分年最低覆盖 **0.0072**；同口径非零重叶 `CORR20(hl_range, turn1)`：零方差 **0%**、覆盖 1.0。
    """
    rec: dict = {"tokens": list(tokens), "readable": to_prefix(list(tokens), vocab.ops),
                 "status": "ok", "ok": False}
    # ★P2（2026-10-06）：`diag=True` ⇒ 双序列算子（CORR*/REGBETA20）逐节点附**窗口诊断**
    #   （零方差窗口占比 / 配对不足占比），使"为什么这条式覆盖率低"在**候选级**可见。
    #   ★只诊断不改值；计数只在评估窗口 `fwd.index` 的行上做（掩码在全面板算，保留热身期）。
    ex = execute(tokens, vocab.feature_names, feat_mats, vocab.ops,
                 diag=True, diag_index=getattr(fwd, "index", None))
    if not ex["ok"]:
        rec.update(status=ex["kind"], note=ex.get("error", ""), reward_a=PENALTY.get(ex["kind"], -3.0))
        return rec

    _dw = [d for d in (ex.get("dual_window") or []) if "zero_var_window_share" in d]
    if _dw:
        rec.update(zero_var_window_share=round(max(d["zero_var_window_share"] for d in _dw), 5),
                   pair_low_window_share=round(max(d["pair_low_share"] for d in _dw), 5),
                   dual_window=_dw)

    f = ex["matrix"].reindex(index=fwd.index, columns=fwd.columns).astype(float)
    cov = coverage_by_year(f)
    min_cov = min(cov.values()) if cov else 0.0
    nan_ratio = float(f.isna().to_numpy().mean())
    rec.update(coverage=cov, min_coverage=round(float(min_cov), 4),
               nan_ratio=round(nan_ratio, 4))

    if min_cov < float(vocab.gates.get("min_coverage", 0.6)):
        rec.update(status="low_coverage", ok=False,
                   reward_a=PENALTY["coverage"],
                   note=f"分年最低覆盖率 {min_cov:.3f} < 门槛 {vocab.gates.get('min_coverage')}")
        return rec

    # ---- ② ICIR ----
    ic = daily_rank_ic(f, fwd)
    if len(ic) < 30 or float(ic.std()) <= 0:
        rec.update(status="no_ic", ok=False, reward_a=PENALTY["sparse"], note="有效 IC 样本不足")
        return rec
    icir = float(ic.mean() / ic.std())
    t = float(ic.mean() / (ic.std() / np.sqrt(len(ic))))
    # ★P0-2：显著性口径并列（旧 t 逐字保留；新增 HAC/Newey-West + n_eff）+ **日度 IC 序列入归档**
    _lag = int(vocab.gates.get("hac_lag", HAC_LAG_DEFAULT) or HAC_LAG_DEFAULT)
    stats = ic_stats(ic, lag=_lag, horizon=int(vocab.domain.get("ic_horizon", 20) or 20))
    ic_blob = encode_ic_series(ic, index=fwd.index)
    by_year = {}
    for y, g in ic.groupby(pd.Index([str(d)[:4] for d in ic.index])):
        by_year[str(y)] = {"icir": round(float(g.mean() / g.std()), 3) if g.std() > 0 else None,
                           "n": int(len(g))}
    signs = [v["icir"] for v in by_year.values() if v["icir"] is not None]
    flip = bool(signs and max(signs) > 0 > min(signs))
    direction = 1 if icir >= 0 else -1

    # ---- ③ 去重闸门（前置惩罚）----
    fr_all = rank(f)
    # ★多目标（多期限）联合打分（`multitask.py`；默认关闭 ⇒ 本块不执行任何额外计算）
    _mt_out, _mt_gate_ok, _mt_gate_note = None, None, None
    if fwd_ranks:
        _mtc = _mtmod.resolve(mt)
        _hi = _mtmod.horizon_icirs(fr_all, fwd_ranks, direction=direction,
                                   min_n=anchor_min_n)
        _mt_out = _mtmod.score(_hi, _mtc)
        _mt_out["horizon_icir"] = _hi
        _mt_gate_ok, _mt_gate_note = _mtmod.gate_ok(_hi, _mtc)
    if anchor_ranks is None:
        dedup = {a: xs_corr(f, anchors[a], min_n=anchor_min_n) for a in anchors}
    else:
        dedup = {a: _corr_from_ranks(fr_all, anchor_ranks[a], min_n=anchor_min_n) for a in anchors}
    vals = [abs(v) for v in dedup.values() if v == v]
    max_corr = max(vals) if vals else float("nan")

    # ---- ③b 规范型（★P1：单调包装 + 实测恒真/恒假的 GATE 折叠；只做已实测等价的折叠）----
    can = canonical_form(list(tokens), vocab.feature_names, feat_mats, vocab.ops,
                         ref_rank=fr_all, min_n=anchor_min_n)

    # ---- 退化诊断（稀疏信号 ⇒ 组合层不可评估）----
    fr = fr_all * direction
    tr = tie_ratio(fr, topn, step=step)

    rec.update(
        ok=True, ic_mean=round(float(ic.mean()), 5), icir=round(icir, 4), t=round(t, 3),
        ic_win_rate=round(float((ic > 0).mean()), 4), by_year=by_year, year_flip=flip,
        direction=direction, n_ic=int(len(ic)),
        # ★P0-2 新增（并列披露；`t` 保持旧口径不动）
        t_hac=stats["t_hac"], n_eff=stats["n_eff"], neff_ratio=stats["neff_ratio"],
        lag1_autocorr=stats["lag1_autocorr"], icir_ann=stats["icir_ann"],
        icir_annualized=False, ic_stats=stats, ic_series=ic_blob,
        # ★P1 新增：规范型（canonical_id 用于跨"包装"去重；evidence = 实测依据）
        canonical_id=can["canonical_id"], canonical=can["readable"],
        canonical_tokens=can["tokens"], canonical_rank_id=can["canonical_rank_id"],
        canonical_folds=can["folds"], canonical_n_tokens=can["n_tokens"],
        canonical_sign=can["sign"], canonical_evidence=can["evidence"],
        dedup={k: (round(v, 4) if v == v else None) for k, v in dedup.items()},
        max_abs_corr=round(max_corr, 4) if max_corr == max_corr else None,
        tie_ratio=round(tr, 3) if tr == tr else None,
        degenerate=bool(tr == tr and tr > 3.0),
    )
    if _mt_out is not None:
        rec.update(multitask=_mt_out, mt_gate_ok=_mt_gate_ok, mt_gate_note=_mt_gate_note,
                   horizon_icir=_mt_out.get("horizon_icir"))
    rec["reward_a"] = round(stage_a_reward(rec, vocab.gates), 5)
    return rec


def stage_a_reward(m: dict, gates: dict) -> float:
    """Stage A 奖励（代理分，见模块头；越大约好，量级约 [-3, 2]）

    ★多目标项（`multitask.enabled=true` 时）：把 `reward_mt` 直接加进奖励 —— 它**可以抵消**
      一部分 ICIR 项（某期限反向的公式拿不到满分），这正是旧口径看不见的惩罚。
      默认关闭 ⇒ 历史轮次 reward 逐字不变。
    """
    if not m.get("ok"):
        return float(PENALTY.get(m.get("status"), -3.0))
    icir = float(m.get("icir") or 0.0)
    t = float(m.get("t") or 0.0)
    mc = m.get("max_abs_corr")
    novelty = 1.0 if mc is None else float(np.clip(1.0 - abs(float(mc)), 0.0, 1.0))
    r = (REWARD_W["icir"] * np.tanh(abs(icir) / 0.35)
         + REWARD_W["t"] * np.tanh(abs(t) / 3.0)
         + REWARD_W["novelty"] * novelty)
    _mt = m.get("multitask") or {}
    if _mt.get("enabled"):
        r += float(_mt.get("reward_mt") or 0.0)
    if m.get("degenerate"):
        r += PENALTY["degenerate"]
    if mc is not None and abs(float(mc)) > float(gates.get("dedup_gate", 0.5)):
        r -= 0.5                                   # 同构：不淘汰，但明确不给奖励（反馈给生成器）
    return float(r)


# ---------------------------------------------------------------- Stage B（组合层 T+1）
def _corr_from_ranks(fr: pd.DataFrame, anchor_rank: pd.DataFrame, min_n: int = 20) -> float:
    """已 rank 的两个矩阵 → 逐日 Pearson 均值的快速通道（等价 `xs_corr`，省一次 rank）"""
    from factors.factory.panel import _row_pearson
    c = _row_pearson(fr, anchor_rank, min_n=min_n).dropna()
    return float(c.mean()) if len(c) else float("nan")


def combo_eval(panel_bt: dict, score: pd.DataFrame, topn: int, rebalance: int, start: str,
               cost: float = 0.00026 + 0.0005 + 0.001) -> dict:
    """组合层 T+1 评估 —— **直接复用九步验证链的引擎实现**（不复制代码，口径必然一致）。

    `validation/levistock_nine_step.py::_engine` 已封装：T+1 开盘买入 + 一字板不可买过滤 +
    跌停封死不卖 + 成本摊销（万2.6 佣金 + 0.05% 印花 + 0.1% 滑点，双侧）+ 全市场等权基准。
    """
    from validation.levistock_nine_step import _engine
    return _engine(panel_bt["close"], panel_bt["open"], panel_bt["high"], panel_bt["low"],
                   score, topn, rebalance, start)
