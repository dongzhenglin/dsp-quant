# -*- coding: utf-8 -*-
r"""factors/factory/pipeline.py — 因子工厂主流程（AlphaGPT 闭环 × 本仓验证链）

## 闭环（对应 AlphaGPT 的 生成→求值→打分→反馈）
    生成（generator）→ 求值（vm.execute，三态）→ Stage A 打分（ICIR/覆盖/去重）
      → 反馈（精英保留 + 子树变异/交叉 → 下一代）→ Stage B 裁决（组合层 T+1）
      → 九步门槛 → 归档 + 池登记（**一律 candidate**）

## 九步（与 `validation/levistock_nine_step.py` 同口径；引擎实现**直接复用**，不复制代码）
| # | 步骤 | 门槛 |
|---|---|---|
| 1 | 数据有效性审计（分年覆盖率） | 每年 ≥60% |
| 2 | ICIR 初筛（20 日截面 RankIC） | \|ICIR\|>0.30 且分年不翻转 |
| 3 | 去重闸门（vs 6 个池内锚点） | \|均匀 Spearman\| ≤0.50（0.3~0.5 警示） |
| 4 | **组合层 T+1（唯一裁决）** | 每期净超额 > +0.30pp（对照不具判别力时改用绝对口径） |
| 5 | 分年度 + holdout 2026 | 保持率 ≥70% |
| 6 | 全曲线 w 扫描（与低换手锚点混合） | 平台区 ≥3 个 w 过门槛 |
| 7 | 正交性（vs turn_low） | <0.30 |
| 8 | 容量/可交易性（一字板不可买占比） | ≤0.35 |
| 9 | 归档（JSON+MD+回测归档+池登记） | — |

## 铁律（照抄，勿改）
1. **入池 ≠ 可用**：无论结果多好，池登记一律 `candidate`，**不得**自动 active。
2. **全灭是有效输出**：记录"已覆盖赛道"，换词表再迭代；不要因为一轮 0 通过就怀疑流程。
3. **必须有对照组**：池内已知有效的 `turn_low` 走同一引擎；对照也为负 ⇒ 是**评估管线**问题，
   候选的"淘汰"不可信；对照为正 ⇒ 淘汰是真结论。
4. **退化必须诊断**：并列比 >3 的组合层数字**不构成证据**（会退化成按代码序取前 N）。
5. **边界与结论同页**：股票池由 2020-12 流通市值确定（含事后信息）、IC 用收盘口径、
   组合层用 T+1 开盘口径 —— 全部写进报告。

用法：
    python -X utf8 factors/factory/cli.py run --stocks 200 --population 60 --generations 2
"""
from __future__ import annotations

import copy
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

BASE = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(BASE))

from backtest.bt_report import archive, compute_metrics, grade_verdict      # noqa: E402
from factors.factory import generator as gen                                # noqa: E402
from factors.factory import multitask as _mtmod                             # noqa: E402
from factors.factory import vm as _vm                                       # noqa: E402
from factors.factory.features import build_features                         # noqa: E402
from factors.factory.ops import OP_REGISTRY                                 # noqa: E402
from factors.factory.panel import (build_anchors, coverage_by_year, forward_returns,  # noqa: E402
                                   load_panel, panel_from_bt, rank, tie_ratio, xs_corr)
from factors.factory.reward import HAC_LAG_DEFAULT, IC_ENC, combo_eval                  # noqa: E402
from factors.factory.vocab import load_vocab                                # noqa: E402
from factors.factory.vm import to_prefix                                    # noqa: E402

OUT = BASE / "output" / "factor_factory"
COST = 0.00026 + 0.0005 + 0.001          # 与九步链/主引擎同口径（佣金+印花+滑点，单边）


# ---------------------------------------------------------------- 工具
def _say(logger, msg):
    if logger:
        logger(msg)
    else:
        print(msg)


def _load_low_turn(panel: dict, window: int = 20) -> pd.DataFrame:
    """turn_low 锚点（低换手防御；与九步链 `_anchor_turn_low` 同定义）"""
    return -panel["turn"].reindex(index=panel["close"].index,
                                  columns=panel["close"].columns).rolling(
        window, min_periods=10).mean()


def _engine(panel_bt: dict, score: pd.DataFrame, topn: int, rebalance: int, start: str) -> dict:
    """组合层 T+1 评估（**薄封装**，直接返回九步验证链 `_engine` 的结果字典）。

    ★刻意不自己重算成本/基准：`validation/levistock_nine_step.py::_engine` 已经实现了
      「成本按实际调仓次数摊销 + 全市场等权基准 + 每期净超额」全套口径。
      若在这里复制一份，两条链的数字就会**悄悄分叉**（口径漂移是量化里最难查的 bug）。
      返回键：net / bench / n_reb / periods / excess_per_period / excess_total
    """
    return combo_eval(panel_bt, score, topn, rebalance, start)


def _capacity(panel_bt: dict, score: pd.DataFrame, topn: int, rebalance: int,
              warmup: int = 60) -> dict:
    """容量/可交易性：入选股在买入日"一字板买不进"的占比"""
    closes, opens, highs = panel_bt["close"], panel_bt["open"], panel_bt["high"]
    locked = n_pick = 0
    for pos in range(warmup, len(closes.index) - 1, int(rebalance)):
        sc = score.iloc[pos].dropna()
        if len(sc) < topn:
            continue
        picks = sc.nlargest(topn).index
        bo = opens.iloc[pos + 1].reindex(picks)
        bh = highs.iloc[pos + 1].reindex(picks)
        m = bo.notna() & bh.notna()
        locked += int((bo[m] >= bh[m] - 1e-9).sum())
        n_pick += int(m.sum())
    return {"picks": n_pick, "unbuyable": locked,
            "unbuyable_ratio": round(locked / n_pick, 4) if n_pick else None}


# ---------------------------------------------------------------- 主流程
def run(stocks: int = 300, population: int | None = None, generations: int | None = None,
        engine: str = "", candidates_file: str = "", theme: str = "量股结构",
        topk: int | None = None, end: str = "", logger=None, dry_run: bool = False,
        icir_gate: float | None = None, max_len: int | None = None,
        seed: int | None = None, eval_start: str = "", pool_mode: str = "",
        diversity: str = "", multitask: str = "", no_extras: bool = False,
        direction: str = "", no_memory: bool = False) -> dict:
    """跑一轮因子挖掘。

    `icir_gate` / `max_len`：命令行临时覆盖配置（用于**门槛敏感性实验**，如
      "把 Stage A 的 ICIR 门槛从 0.30 放宽到 0.25，多送几条进组合层"）。
      ★实验报告必须写明用了哪套门槛（不得事后择优而不披露）。
    `pool_mode`：命令行临时覆盖**股票池模式**（空 = 用配置 `domain.pool_mode`，默认 `circ_mv`
      = 2020-12 流通市值口径 ⇒ 历史结论不受影响）。换池（如 `lhb_event` 事件密集池）是**同预算
      对照实验**：★跨池数字只能并列看，不可混算；归档 `panel.pool_mode/pool_stats` 留痕。
    """
    t0 = time.time()
    v = load_vocab()
    v = copy.copy(v)
    v.gates = dict(v.gates)
    v.search = dict(v.search)
    if population:
        v.search["population"] = int(population)
    if generations:
        v.search["generations"] = int(generations)
    if engine:
        v.search["engine"] = str(engine)
    if max_len:
        v.search["max_len"] = int(max_len)
    if icir_gate is not None:
        v.gates["icir_gate"] = float(icir_gate)
    # ★2026-10-05 新增：`seed` 覆盖（用于**多轮同预算对照**：进化 vs 随机、不同种子抽独立样本）。
    #   修复复现性后，同 seed 必然同结果 ⇒ 要抽样本**必须换种子**。
    if seed is not None:
        v.search["seed"] = int(seed)
    # ★2026-10-06 池模式命令行覆盖（空 = 用配置；用途 = **换池同预算对照**，不写回配置文件）
    if str(pool_mode or "").strip():
        v.domain = dict(v.domain)
        v.domain["pool_mode"] = str(pool_mode).strip()
    # ★R709 命令行覆盖（用于**同预算 A/B 对照**：开/关多样性注入、开/关多目标打分）
    if str(diversity or "").strip():
        _dvv = dict(v.search.get("diversity") or {})
        _dvv["enabled"] = str(diversity).strip().lower() in ("on", "1", "true", "yes")
        v.search["diversity"] = _dvv
    s, g = v.search, v.gates
    topk = int(topk or s.get("stage_a_topk", 8))
    rebalance, topn, horizon = int(v.domain["rebalance"]), int(v.domain["topn"]), int(v.domain["ic_horizon"])
    holdout = str(v.domain.get("holdout_year", "2026"))

    # ★R712 研究议程：`--direction D01` 把这一轮挂到某个方向（写进归档/记忆，供产出统计）
    from factors import agenda as _agmod
    _agdoc = _agmod.load()
    _di = str(direction or "").strip()
    _dd = None
    if _di:
        _dd = _agmod.find(_agdoc, _di)
        if not _dd:
            return {"ok": False,
                    "error": f"未知方向 {_di!r}；可用：{[d.get('id') for d in _agdoc.get('directions') or []]}"}
        if _dd.get("status") != "active":
            _say(logger, f"    [warn] 方向 {_di} 状态={_dd.get('status')}（仍执行，但不吃预算配额）")
    else:
        _say(logger, "    [warn] 未指定 --direction ⇒ 本轮归入 (未归属)")
    _say(logger, f"[0] 词表：{v}；引擎 {s['engine']}；种群 {s['population']}×{s['generations']} 代")
    for w in v.warnings:
        _say(logger, f"    [warn] {w}")

    _say(logger, f"[1] 装载面板（stocks={stocks}）…")
    # ★2026-10-06 池模式（配置 `domain.pool_mode`；默认 circ_mv = 历史口径，逐字不变）：
    #   会变的东西进配置，代码只读取与分发；换池分支只在 `panel.load_pool_codes` 里，
    #   回测引擎 `bt_runner._load_pool` 一行未动。
    _pool_mode = str(v.domain.get("pool_mode") or "circ_mv").strip() or "circ_mv"
    _pool_args = (v.domain.get("pool_modes") or {}).get(_pool_mode) or {}
    # ★R709 运维逃逸阀 `--no-extras`：扩展域（两融/龙虎榜/股东户数/估值/资金流…24 个字段）要读
    #   多个外部库；实测在**并发数据任务**（22:00 的 DimSnapshot / 21:55 的 FactorCorr）运行时，
    #   装载阶段可能 >5 分钟不返回 ⇒ 研究/A-B 场景需要一条"只跑 OHLCV+换手词表"的快速通道。
    #   ★关掉它 = 词表收缩（依赖扩展字段的叶子会因缺面板字段被跳过）⇒ 报告必须写明本轮**没覆盖**那些赛道。
    _extras = (() if no_extras else (getattr(v, "extras", ()) or None))
    panel = load_panel(stocks=int(stocks), end=end or None,
                       extras=_extras,
                       pool_mode=_pool_mode, pool_args=_pool_args)
    meta = panel["__meta__"]
    _say(logger, f"    面板 {meta['n_days']} 交易日 × {len(meta['codes'])} 只（{meta['start']} ~ {meta['end']}）")
    _say(logger, f"    池模式 {_pool_mode}：{meta.get('pool')}")
    _ex = meta.get("extras") or {}
    if _ex:
        _say(logger, f"    扩展数据域：装载 {len(_ex.get('loaded', []))} 个 {_ex.get('loaded')}")
        if _ex.get("failed"):
            _say(logger, f"    [warn] 扩展域不可用：{_ex['failed']}")

    _say(logger, f"[2] 构造特征矩阵（{len(v.features)} 个叶子）…")
    feats, failed = build_features(panel, sorted(v.features))
    if failed:
        _say(logger, f"    [warn] {len(failed)} 个特征不可用：{failed}")
    if len(feats) < 3:
        return {"ok": False, "error": f"可用特征仅 {len(feats)} 个，公式空间退化：{failed}"}
    # 词表收缩到"确实可用"的叶子（否则采样会大量命中不可用特征 → 浪费样本）
    v.features = {k: v.features[k] for k in feats if k in v.features}
    v.feature_names = frozenset(v.features)
    _say(logger, f"    可用特征 {len(feats)} 个，算子 {len(v.ops)} 个")

    _say(logger, "[3] 锚点 / 前瞻收益 / 评估窗口…")
    anchors = build_anchors(panel, v.anchors)
    fwd_all = forward_returns(panel, horizon)
    idx = list(panel["close"].index)
    warm = min(260, max(0, len(idx) - 120))          # 交易日热身（覆盖 250 日窗口类特征）
    win = idx[warm:]
    # ★2026-10-06 新增 `eval_start`：**把评估窗口起点显式后移**，用于「窄窗口域」。
    #   为什么需要：`min_coverage=0.60` 是**分年**门槛，而 kph（2024-06 起）、快照类等域在 2020-2023
    #   必然 0 覆盖 ⇒ 永远进不了词表。把评估窗口挪到数据起点之后，这些域才有机会按**它们自己的窗口**评估。
    #   ★口径纪律：**改了评估窗口就必须与"全窗口"的结论分开报**（窗口不同 ⇒ ICIR/超额不可直接比），
    #     且 `gate_set`/归档要写明 `eval_start`（本函数已把它写进 report["window"]）。
    eval_start = str(eval_start or "").strip()
    if eval_start:
        _w = [d for d in idx[warm:] if str(d)[:10] >= eval_start]
        if len(_w) < 120:
            _say(logger, f"    [warn] eval_start={eval_start} 只剩 {len(_w)} 个交易日（<120）⇒ 忽略该覆盖")
        else:
            win = _w
            _say(logger, f"    ★评估窗口被 eval_start 后移至 {str(win[0])[:10]}（原 {str(idx[warm])[:10]}）")
    fwd = fwd_all.loc[win]
    # ★R709 多目标（多期限）联合打分 —— 借自 AlphaGPT `MTPHead`（多头）的**多目标结构**，
    #   路由器改为"等权均值 + 最差期限（带符号）惩罚"（不硬造学习路由器，见 `multitask.py` 模块头）。
    #   ★默认关闭（`multitask.enabled: false`）⇒ 不加算一次 rank、不改 reward ⇒ 历史轮次逐字可复现。
    _mt_cfg = _cfg_block(v.source, "multitask", _mtmod.DEFAULTS)
    if str(multitask or "").strip():
        _mt_cfg = dict(_mt_cfg)
        _mt_cfg["enabled"] = str(multitask).strip().lower() in ("on", "1", "true", "yes")
    _mtc = _mtmod.resolve(_mt_cfg)
    fwd_ranks: dict = {}
    if _mtc["enabled"]:
        _hs = [int(h) for h in _mtc["horizons"]]
        for _h in _hs:
            fwd_ranks[str(_h)] = rank(forward_returns(panel, _h).loc[win])
        _say(logger, f"    ★多目标（多期限）：{_hs} 日各算一次截面 rank（候选复用）⇒ "
                     f"reward_mt 权重 {_mtc['weight']}、一致性占比 {_mtc['consistency_share']}"
                     + (f"、硬门槛 |ICIR|≥{_mtc['min_horizon_icir_gate']}"
                        if _mtc["min_horizon_icir_gate"] is not None else "（不设硬门槛）"))
    else:
        _say(logger, "    ★多目标（多期限）：关闭（multitask.enabled=false）⇒ 判定与历史轮次一致")
    panel_bt = {k: panel[k].loc[win] for k in ("close", "open", "high", "low")}
    b_start = str(win[min(61, len(win) - 1)])[:10]
    _say(logger, f"    评估窗口 {win[0]} ~ {win[-1]}（{len(win)} 交易日；组合层买入自 {b_start}）")

    # ---- 叶子级退化画像（★2026-10-05：把"稀疏事件型叶子"的风险写进归档，别只留在人脑里）----
    #   判据用**工厂自己的** `tie_ratio`（阈值处并列股票数 / topn；>3 ⇒ 该方向组合不可评估 =
    #   `nlargest` 退化成按代码序取前 N），并附**零占比**与**截面不同取值数中位**两个描述量。
    #   实测（48 叶子 / 2020-06~2026-09）：只有 `lhb_cnt20`（11.17）与 `lhb_net_to_amt20`（14.44）判退化，
    #   其余 46 个落在 1.00~1.78（含新接的 `val_*`/`mf_*`/`mgn_*`/`gdhs_chg`，截面取值 253~300）。
    #   ★只**报告**不**拦截**：叶子级拦截会误杀"用组合破并列"的合法式（例 `ADD(lhb_cnt20, RANK(ret20))`），
    #     真正该拦的是**候选级**——`reward.py`/`_stage_b` 已有的 `tie_ratio > 3.0` 判据。
    leaf_deg: dict = {}
    try:
        for _nm, _m in feats.items():
            _w = _m.loc[win]
            _v = _w.notna()
            _tot = int(_v.to_numpy().sum())
            if _tot == 0:
                continue
            _tr = tie_ratio(_w, topn, step=rebalance)
            _nd = _w.apply(lambda r: int(r.dropna().nunique()), axis=1).median()
            leaf_deg[_nm] = {"tie_ratio": (round(float(_tr), 2) if _tr == _tr else None),
                             "zero_share": round(float(((_w == 0) & _v).to_numpy().sum()) / _tot, 4),
                             "median_distinct": int(_nd) if _nd == _nd else None,
                             "degenerate": bool(_tr == _tr and float(_tr) > 3.0)}
        _deg_names = [k for k, x in leaf_deg.items() if x["degenerate"]]
        if _deg_names:
            _say(logger, f"    [warn] 叶子级退化（tie_ratio>3，只报告不拦截）：{_deg_names}")
    except Exception as e:                                            # noqa: BLE001
        _say(logger, f"    [warn] 叶子退化画像计算失败（不影响主流程）：{type(e).__name__}: {e}")
        leaf_deg = {}

    # ---- ★P1（2026-10-06）词表**准入**改在**评估窗口内**判定（规则见 `_window_admission`）----
    _drp, _adm_detail = _window_admission(feats, win,
                                          rule=str(v.domain.get("window_admission") or "all_null"),
                                          min_cov=float(g.get("min_coverage", 0.60)))
    win_filter: dict = {"window": [str(win[0])[:10], str(win[-1])[:10]],
                        "rule": _adm_detail["rule"],
                        "dropped": _drp, "n_before": len(feats), "n_after": len(feats),
                        "below_min_coverage": _adm_detail["below_min_coverage"],
                        "note": ("准入判定改看**评估窗口**（Stage A 的 low_coverage 门槛是分年、"
                                 "且只覆盖评估窗口）⇒ 面板里有值但窗口内不合格的叶子不再白烧预算；"
                                 "★规则可配：all_null（默认，保守）| below_min_coverage（更强，"
                                 "会同时排除可被 JUMP/GATE 补值的叶子 —— 见 probe p1w2）")}
    _drop_names = sorted(_drp)
    for _nm in _drop_names:
        feats.pop(_nm, None)
    if _drop_names:
        v.features = {k: val for k, val in v.features.items() if k in feats}
        v.feature_names = frozenset(v.features)
        win_filter["n_after"] = len(feats)
        _say(logger, f"    ★P1 窗口准入（{win_filter['rule']}）：出词表 {_drop_names}"
                     f"（词表 {win_filter['n_before']} → {win_filter['n_after']}）")
        if len(feats) < 3:
            return {"ok": False, "error": f"窗口准入后可用特征仅 {len(feats)} 个：{_drop_names}"}
    else:
        _say(logger, f"    ★P1 窗口准入（{win_filter['rule']}）：无叶子出词表（词表不变）；"
                     f"窗口内分年覆盖 < 门槛的叶子 {[x['leaf'] for x in _adm_detail['below_min_coverage']]}")

    # ---- ★P2（2026-10-06）零重叶 × 双序列算子：**生成期**禁入（判据/阈值来自配置，叶子由数据判定）----
    #   为什么必须在生成期拦：`CORR20(零重叶, X)` 的覆盖率是**结构性坍塌**（实测 0.0072~0.5413，
    #   零方差窗口占 94%~99%），Stage A 只在**结果**上判 ⇒ 必然 `low_coverage` 淘汰 = 白烧预算。
    #   ★规则装载在 vm（模块级）：生成路径的调用点在 `generator.py`（本轮改动白名单不含该文件），
    #     一处装载即可覆盖 sample/mutate/crossover 三条路径；默认关闭 ⇒ 与历史行为逐位一致。
    _dsa = _cfg_block(v.source, "dual_seq_admission",
                      {"enabled": False, "window_const_share_max": 0.40,
                       "zero_share_nonnull_max": 0.95, "windows": [20, 60],
                       "ops": [], "action": "repair"})
    _zh = _dual_ban_leaves(feats, win, _dsa)
    _dual_names = [o for o in (_dsa.get("ops") or []) if o in v.ops]
    _dsa_prev = _vm.dual_seq_ban()
    _crit = {"window_const_share_max": float(_dsa.get("window_const_share_max", 0.40)),
             "zero_share_nonnull_max": float(_dsa.get("zero_share_nonnull_max", 0.95)),
             "windows": [int(x) for x in (_dsa.get("windows") or [20, 60])],
             "scope": _dsa.get("scope", "operand_subtree")}
    _ban = _vm.set_dual_seq_ban(ops=_dual_names, leaves=list(_zh), enabled=bool(_dsa.get("enabled")),
                                criterion=_crit, action=str(_dsa.get("action", "repair")),
                                source=f"{Path(v.source).name}::dual_seq_admission")
    dual_adm = {**_ban, "leaves_detail": _zh, "n_ops": len(_dual_names),
                "rule": ("禁入判据（**数据判定**，代码无叶子名清单）：① 窗口内恒定（滚动 std=0）格占比 "
                         "≥%.2f（窗口 %s）**或** ② 非空零值占比 ≥%.2f ⇒ 该叶子不得出现在 %s 的"
                         "**操作数子树**内；违规 ⇒ %s"
                         % (_crit["window_const_share_max"], _crit["windows"],
                            _crit["zero_share_nonnull_max"], _dual_names,
                            "换成随机允许叶子（RPN 合法性不变）"
                            if _ban["action"] == "repair" else "整式作废重采")),
                "criterion_why": ("主判据用「窗口内恒定占比」而不是「非空零值占比」：后者是相关物不是原因"
                                  "—— `div_ttm` 非空零值占比仅 0.0933 但 20 日窗口 85.68% 恒定"
                                  "（250 日派息和是阶跃函数）⇒ `CORR20(div_ttm, hl_range)` 分年最低覆盖"
                                  " 0.1182；`insti_cnt` 零值占比 0 但窗口恒定 72.22%（PIT-ffill 季频）"
                                  "⇒ 0.2677。阈值 0.40 由**实测断层**选定：≥0.4448 ⇒ 覆盖 0.5413（塌），"
                                  "≤0.3310 ⇒ 0.6088（不塌）。证据 `_tmp/p23/p23_05_criterion.py`"),
                "why": ("`ts_corr`/`regbeta` 在窗口内一方无方差时**数学上无定义 ⇒ NaN**"
                        "（`factors/alpha191/ops.py::_zero_var_mask`）⇒ 窗口恒定的叶子当操作数时"
                        "覆盖率结构性坍塌（实测 `CORR20(halt_cnt20, hl_range)` 分年最低覆盖 0.0072、"
                        "零方差窗口占 98.74%；非零重叶同类式覆盖 1.0、零方差 0%）"),
                "impact": ("★打开后**同种子抽样的公式串会变**（修复的正是抽样分布）⇒ "
                           "`stage_a.evaluated`/候选集合与历史轮**不可逐条比**")}
    if _zh:
        _say(logger, f"    ★P2 双序列算子准入：禁用叶子 {len(_zh)} 个 "
                     f"{[(k, v['window_const_share']) for k, v in list(_zh.items())[:6]]}…"
                     f" ⇒ 禁入 {_dual_names}（enabled={_ban['enabled']}，action={_ban['action']}）")
    else:
        _say(logger, f"    ★P2 双序列算子准入：本数据无叶子命中判据 {_crit} ⇒ 规则为 no-op")

    # ---- ★P3（2026-10-06）数据质量如实化：死列 / 零重 / 事件零掩码区间 / 等价通道 ----
    _dq = _data_quality(panel, (meta.get("extras") or {}).get("loaded") or [], win,
                        _cfg_block(v.source, "data_quality", {}))
    if _dq.get("enabled"):
        _say(logger, f"    ★P3 数据质量：死列 {_dq['dead_columns']}｜事件零掩码 "
                     f"{_dq['event_zero_mask_fields']}｜等价通道 "
                     f"{[(x['a'], x['b'], x['rank_corr_mean']) for x in _dq['near_duplicate_pairs'][:3]]}")

    # ---- Stage A：生成 + 海选 ----
    llm_doc, llm_validation = [], None
    if candidates_file:
        try:
            llm_doc = gen.load_llm_candidates(candidates_file)
            _say(logger, f"[4] 读入 LLM 候选 {len(llm_doc)} 条（{candidates_file}）")
            # ★R709：LLM 候选**校验-反馈**（旧实现是在 evolve 里静默过滤非法项 ⇒ 调用方收不到理由）
            from factors.factory import llm_loop as _llm
            _lrep = _llm.validate_round(llm_doc, v)
            llm_validation = {"n": _lrep["n"], "n_valid": _lrep["n_valid"],
                              "n_fail": _lrep["n_fail"], "ok_ratio": _lrep["ok_ratio"],
                              "by_kind": _lrep["by_kind"], "max_len": _lrep["max_len"],
                              "note": ("非法项**逐条给出错因**（不再静默丢弃）；"
                                       "用 `cli.py llm-loop --candidates <文件>` 生成带错因的重试提示词")}
            _say(logger, f"    校验：合法 {_lrep['n_valid']}/{_lrep['n']}"
                         f"（非法分类 {_lrep['by_kind'] or '无'}）"
                         + ("；★非法项可用 llm-loop 子命令回灌给生成方" if _lrep["n_fail"] else ""))
            llm_doc = _lrep["valid"]
        except Exception as e:                                        # noqa: BLE001
            _say(logger, f"    [warn] LLM 候选读取失败：{type(e).__name__}: {e}")
    llm_tokens = [d["tokens"] for d in llm_doc]
    eng = str(s["engine"]).lower()
    if eng == "random":
        res = gen.random_baseline(v, feats, fwd, anchors, logger,
                                  fwd_ranks=fwd_ranks or None,
                                  mt=_mt_cfg if _mtc["enabled"] else None)
    else:
        res = gen.evolve(v, feats, fwd, anchors, logger, llm_candidates=llm_tokens or None,
                         fwd_ranks=fwd_ranks or None,
                         mt=_mt_cfg if _mtc["enabled"] else None)
    cands = res["candidates"]
    # ★P2：生成结束即**还原**规则快照（`run()` 可能被同进程反复调用；不留全局副作用）
    _vm.set_dual_seq_ban(ops=_dsa_prev["ops"], leaves=_dsa_prev["leaves"],
                         enabled=_dsa_prev["enabled"], criterion=_dsa_prev.get("criterion"),
                         action=_dsa_prev.get("action", "repair"), source=_dsa_prev.get("source", ""))
    ok = [c for c in cands if c.get("ok")]
    _say(logger, f"[4] 求值完成：{len(cands)} 条去重候选，合法 {len(ok)} 条")

    # ---- 门槛判定（Stage A）----
    icir_pass, a_pass = _stage_a_gates(ok, g)
    _hac_gate = g.get("icir_gate_hac")
    _hac_lag = int(g.get("hac_lag", HAC_LAG_DEFAULT) or HAC_LAG_DEFAULT)
    _say(logger, f"    Stage A 过闸：ICIR {len(icir_pass)} 条"
                 + (f"（HAC 口径 |t_hac|≥{_hac_gate} 后 "
                    f"{sum(1 for c in ok if c['pass_icir_eff'])} 条）" if _hac_gate is not None else "")
                 + f"、去重 {sum(1 for c in ok if c['pass_dedup'])} 条、"
                 f"同时过 + 非退化 {len(a_pass)} 条")

    # ★P1（2026-10-06）Stage B 池选择：**同 canonical_id 只取一条**（规范型去重）。
    #   为什么：旧逻辑 `(a_pass or ok)[:topk]` 会把"同一因子的不同包装"（实测 22/174 是单调包装、
    #   11-token 可化简为 1 个裸叶子）当成多条独立候选送进组合层 ⇒ topk 个名额被同一条占满，
    #   而且归档里会出现"伪复现"（同一因子被登记多次）。规范型去重只影响**进组合层的选谁**，
    #   不影响 Stage A 的通过计数（`pass_*` 仍是旧口径，便于与历史对比）。
    _pool_src = a_pass or ok
    stage_b_pool, _can_seen, _can_dups = [], {}, []
    for c in _pool_src:
        _cid = c.get("canonical_id") or ("|".join(c["tokens"]))
        if _cid in _can_seen:
            _can_dups.append({"tokens": c["tokens"], "readable": c["readable"],
                              "canonical_id": _cid, "same_as": _can_seen[_cid],
                              "icir": c.get("icir")})
            continue
        _can_seen[_cid] = c["readable"]
        stage_b_pool.append(c)
        if len(stage_b_pool) >= topk:
            break
    if _can_dups:
        _say(logger, f"    ★P1 规范型去重：跳过 {len(_can_dups)} 条同 canonical_id 的包装"
                     f"（候选池 {len(_pool_src)} → 进组合层 {len(stage_b_pool)}）")
    if not a_pass:
        _say(logger, "    ★无候选通过 Stage A 全部闸门 → 仍对 reward 前 "
                     f"{len(stage_b_pool)} 条跑组合层（用于诊断与如实报告）")

    # ---- 对照组（管线自证）----
    _say(logger, "[5] 对照组：turn_low（池内已知有效的防守主力）走同一引擎…")
    tl = _load_low_turn(panel).loc[win]
    ctl = _engine(panel_bt, rank(tl).loc[win], topn, rebalance, b_start)
    ctl_m = compute_metrics(ctl["net"]) if ctl else {}
    ctl_excess = round(ctl.get("excess_per_period", 0) * 100, 3) if ctl else None
    ctl_by_year = _by_year(ctl) if ctl else {}
    ctl_worst = min([v["excess_pp"] for v in ctl_by_year.values()], default=None)
    gate_disc = bool(ctl_excess is not None and ctl_excess > float(g["excess_gate_pp"]))
    # ★2026-10-06 新增：**中位数基准**超额（对照专用，随每轮归档披露）。
    #   为什么必须有：等权**均值**基准会被横截面**长尾**拉高，跨窗口比"净超额"会得出相反结论。
    #   实测（短窗 2024-06-25~2026-09-30 / 553 日）：等权均值年化 **+12.61%** 而池内个股收益**中位**年化 **−23.18%**
    #   ⇒ 同一策略（turn_low20/20 日）超额 **−0.683pp（均值口径） vs +2.692pp（中位口径）**；
    #   6 个锚点在短窗**全部**过不了均值口径门槛 ⇒ 那是**基准问题不是策略问题**。
    #   ⇒ 本字段让"缺判别力"这件事**可归因**：若均值口径为负而中位口径为正 ⇒ 是偏度，不是策略差。
    _ret_win = panel["close"].loc[win].pct_change().fillna(0.0)
    bm_med = _ret_win.median(axis=1)

    def _excess_vs(net, bench, step):
        _ii = list(net.index)
        _per = []
        for _i in range(0, len(_ii) - step, step):
            _seg = _ii[_i:_i + step]
            _per.append(float((1 + net.loc[_seg]).prod() - (1 + bench.loc[_seg]).prod()))
        return round(float(np.mean(_per)) * 100, 3) if _per else None

    ctl_excess_med = (_excess_vs(ctl["net"], bm_med.reindex(ctl["net"].index), rebalance)
                      if ctl else None)
    # ★2026-10-06 三态判别力（见 `_stage_b` 内注释）：均值口径不具判别力时，**中位口径**可能仍具判别力
    #   （实测短窗：均值 −0.683pp 但中位 **+2.692pp** > 0.30 门槛）⇒ 此时应保留**相对判据**，
    #   而不是退回证据更弱的绝对口径。★全窗均值口径具判别力 ⇒ 历史轮次结论**不受影响**。
    gate_disc_med = bool((not gate_disc) and ctl_excess_med is not None
                         and ctl_excess_med > float(g["excess_gate_pp"]))
    if gate_disc_med:
        _say(logger, "    ★均值口径不具判别力，但**中位口径具判别力** ⇒ 本轮改用**中位口径相对判据**")
    _say(logger, f"    对照 turn_low：每期净超额 {ctl_excess}pp、年化 {ctl_m.get('annual_return')}、"
                 f"夏普 {ctl_m.get('sharpe')}、分年最差 {ctl_worst}pp "
                 f"⇒ 超额门槛{'具判别力' if gate_disc else '★不具判别力（改用绝对口径）'}")
    _say(logger, f"    ★基准口径对照：等权**均值** {ctl_excess}pp vs 收益**中位数** {ctl_excess_med}pp"
                 f"（差 {round((ctl_excess_med or 0) - (ctl_excess or 0), 3)}pp —— "
                 f"若均值口径为负而中位口径为正 ⇒ 是**横截面偏度**，不是策略差）")

    # ---- Stage B：组合层 T+1（唯一裁决）----
    _say(logger, f"[6] Stage B：组合层 T+1（{len(stage_b_pool)} 条，{rebalance} 日调仓 Top{topn}）…")
    tl_rank_win = rank(tl)
    results, engines = {}, {}
    for c in stage_b_pool:
        rec = dict(c)
        rec = _stage_b(v, panel, panel_bt, feats, rec, win, b_start, tl_rank_win, holdout,
                       rebalance, topn, gate_disc, engines, ctl_excess, ctl_worst, bm_med,
                       gate_disc_med)
        results[rec["tokens_key"]] = rec
        _say(logger, f"    {rec['readable'][:66]:<66} ICIR={rec['icir']} "
                     f"净超额/期={rec['step4']['excess_per_period_pp']}pp → {rec['verdict']}")

    # ---- 归档 ----
    OUT.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    tn = _safe_name(theme)          # ★归档名带 theme（可读 + 降碰撞，见 _reserve_path）
    rep = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "version": 1, "theme": theme,
        # ★R712：研究方向（议程）+ dry-run 标记（经验记忆的 known_bad 只采信 full）
        "direction": _di,
        "dry_run": bool(dry_run),
        "agenda": ({"id": _di, "name": _dd.get("name"),
                    "hypothesis": _dd.get("hypothesis"), "quota": _dd.get("quota"),
                    "status": _dd.get("status"),
                    "source": Path(str(_agdoc.get("source"))).name}
                   if _dd else None),
        "engine": {"name": res["engine"], "llm_seeded": res.get("llm_seeded", 0),
                   "population": s["population"],
                   "generations": s["generations"], "max_len": s["max_len"],
                   "seed": s["seed"], "history": res.get("history", []),
                   # ★R709：多样性坍塌监控（借自 AlphaGPT StableRank/LoRD 的度量与动作机制）
                   #   逐代 `history[].diversity` 含 stable_rank / 两两相关 / canonical 唯一占比 /
                   #   collapse 判据 / 注入条数与逐条诊断；`diversity` 块是全局汇总
                   "diversity": res.get("diversity"),
                   "llm_validation": llm_validation,
                   "note": ("奖励驱动进化搜索（无 torch 环境下的 REINFORCE 替代实现，文法保持；"
                            "非等价复刻）" if res["engine"] in ("evolution", "mixed") else "纯随机基线")},
        # ★R709 多目标（多期限）联合打分：配置快照 + 是否真的生效（★引用 reward_a 必须看这里）
        "multitask": {"config": _mtc, "enabled": bool(_mtc["enabled"]),
                      "n_candidates_with_horizons": sum(
                          1 for c in cands if int((c.get("multitask") or {}).get("n_usable", 0)) > 0),
                      "used_in_reward": bool(_mtc["enabled"] and fwd_ranks),
                      "note": ("借自 AlphaGPT MTPHead 的**多目标结构**，路由器替换为"
                               "「等权均值 + 最差期限（带符号）惩罚」；默认关闭 ⇒ 历史判定口径不变。"
                               "逐条候选的 `horizon_icir` / `multitask` 见 stage_a 记录。")},
        "vocabulary": {"n_features": len(v.features), "n_ops": len(v.ops),
                       "features": sorted(v.features), "failed_features": failed,
                       "warnings": v.warnings, "config": v.source,
                       # ★2026-10-05：扩展数据域（OHLCV/换手之外的新赛道）—— 请求/装载/失败逐条留痕，
                       #   否则"这一轮到底用了哪些数据"在归档里看不出来（披露纪律）
                       "extras": (meta.get("extras") or {"requested": [], "loaded": [],
                                                         "failed": {}, "note": "本轮未启用扩域"}),
                       # ★P1（2026-10-06）：**评估窗口内全空 ⇒ 出词表**的逐条留痕
                       #   （谁被过滤、为什么、过滤前后词表大小；旧版只看整面板 ⇒ 会留着白烧预算的叶子）
                       "window_filter": win_filter,
                       # ★P2（2026-10-06）：零重叶 × 双序列算子的**生成期准入规则**（生效快照）
                       #   （叶子由数据判定、阈值在配置；打开后同种子抽样串会变 ⇒ 与历史轮不可逐条比）
                       "dual_seq_admission": dual_adm,
                       # ★P3（2026-10-06）：数据质量如实化（死列 / 零重 / 事件零掩码区间 / 等价通道）
                       #   判据与阈值在 config::data_quality，代码不写死字段名
                       "data_quality": _dq,
                       # ★P3：算子级口径警示（如 JUMP：覆盖率不是它的质量信号）
                       "operator_caveats": _operator_caveats(
                           [t for c in cands for t in (c.get("tokens") or [])]),
                       # ★叶子级退化画像（只报告不拦截；判据 = 工厂 tie_ratio>3）
                       "leaf_degeneracy": leaf_deg},
        "panel": {"stocks": len(meta["codes"]), "days": meta["n_days"],
                  "start": meta["start"], "end": meta["end"], "adjust": meta["adjust"],
                  "pool": meta["pool"],
                  # ★2026-10-06：池模式与选池统计（换池实验的**归因凭据**：换池后数字变了，
                  #   必须能从归档里看出"换的是哪个池、选出多少事件格"）
                  "pool_mode": meta.get("pool_mode"), "pool_stats": meta.get("pool_stats"),
                  "pool_kept": meta.get("pool_kept")},
        "window": {"eval_start": win[0], "eval_end": win[-1], "n_days": len(win),
                   "combo_buy_from": b_start, "holdout_year": holdout,
                   "ic_horizon": horizon, "rebalance": rebalance, "topn": topn,
                   "cost_per_rebalance": COST * 2,
                   # ★P0-2：日度 IC 序列的**交易日轴**（逐日日期）—— 归档里的 `ic_series`
                   #   按这个顺序对齐（缺失日 = 哨兵），否则 N_eff/HAC 的"间隔"不可复算
                   "index_dates": [str(d)[:10] for d in fwd.index]},
        # ★P0-2 显著性口径说明（引用任何 t 值前先看这里）
        "significance": {
            "t": "旧口径 ICIR*sqrt(n_ic)：把重叠 h 日的日度 IC 当独立观测（保留仅为对比）",
            "t_hac": "Newey-West/Bartlett HAC t = mean/sqrt(gamma0*(1+2*sum w_k*rho_k)/n)",
            "n_eff": "n/(1+2*sum_k (1-k/(K+1))*rho_k)（同一 Bartlett 权重，与 t_hac 自洽）",
            "t_neff": "t*sqrt(n_eff/n)（对拍用；与 t_hac 相差 <0.1%）",
            "hac_lag": _hac_lag,
            "icir_annualized": False,
            "icir_ann_field": "日度 IC 序列 icir*sqrt(252)（只有这个字段是年化）",
            "ic_series_schema": {"enc": IC_ENC, "scale": 1e4, "nan_sentinel": -32768,
                                 "where": ("stage_a.all_valid[].ic_series（**每条算得出 IC 的候选**）＋ "
                                           "stage_a.passed_all/passed_icir[].ic_series（通过者，同一编码）"),
                                 "coverage": ("语法/常量/覆盖率未过的候选在 IC 之前即被淘汰 ⇒ "
                                              "**没有 IC 序列**（其 tokens/原因见 stage_a.reject_examples）"),
                                 "decode": ("factors.factory.reward.decode_ic_series(blob) 或 "
                                            "np.frombuffer(base64.b64decode(blob['b64']),'<i2')/1e4"),
                                 "recompute": ("N_eff/HAC 可用 decode + reward.ic_stats 独立复算"
                                               "（归档里的 ic_stats 是同一套公式的产物）")},
            "gate_used": (f"icir_gate（旧口径）={float(g['icir_gate'])}；"
                          + (f"★并叠加 HAC 门槛 icir_gate_hac=|t_hac|≥{_hac_gate}"
                             if _hac_gate is not None else
                             "HAC 门槛 icir_gate_hac=关闭（默认）⇒ 判定口径与历史一致")),
            # ★P2（2026-10-06）：**实际生效的显著性口径**（引用任何 t 值前先读这一行）
            "gate_basis": ("t_hac（Newey-West/Bartlett，lag=%d）—— 重叠 %d 日 IC 按有效样本计"
                           % (_hac_lag, horizon) if _hac_gate is not None else
                           "t（旧口径 ICIR·√n_ic，把重叠 %d 日 IC 当独立观测）—— "
                           "★与 t_hac 不可混算；每条候选并列存两者" % horizon),
            "gate_basis_kind": ("t_hac" if _hac_gate is not None else "t_legacy"),
            "n_eff_note": ("每条候选并列 `t`/`t_hac`/`n_eff`/`neff_ratio`；"
                           "`t_neff = t·√(n_eff/n)` 用于对拍（与 t_hac 相差 <0.1%）"),
        },
        "control": {"name": "turn_low20（低换手防御；池内已知有效）",
                    "excess_per_period_pp": ctl_excess,
                    # ★基准口径并列披露（见对照块注释）：等权均值 vs 收益中位数
                    "excess_median_bench_pp": ctl_excess_med,
                    "gate_discriminative_median": gate_disc_med,
                    "gate_basis_kind": ("mean" if gate_disc else ("median" if gate_disc_med else "absolute")),
                    "bench_note": ("★跨窗口比'净超额'必须两个口径并列：等权**均值**会被长尾拉高。"
                                   "实测短窗（2024-06-25~）均值口径 −0.683pp 而中位口径 +2.692pp ⇒ "
                                   "缺判别力是**基准**问题。中位口径为负才说明策略真输给'中位个股'"),
                    "annual_return": round(ctl_m.get("annual_return", 0), 4) if ctl_m else None,
                    "sharpe": round(ctl_m.get("sharpe", 0), 3) if ctl_m else None,
                    "worst_year_pp": ctl_worst, "by_year": ctl_by_year,
                    "gate_discriminative": gate_disc,
                    "note": "★管线自证：对照若为负 ⇒ 评估管线可疑，候选淘汰不可信；最差年份用作⑤的对照锚"},
        "gate_set": {"icir_gate": float(g["icir_gate"]), "dedup_gate": float(g["dedup_gate"]),
                     "excess_gate_pp": float(g["excess_gate_pp"]), "keep_gate": float(g["keep_gate"]),
                     "ortho_gate": float(g["ortho_gate"]), "min_coverage": float(g["min_coverage"]),
                     "worst_year_floor_pp": v.gates.get("worst_year_floor_pp"),
                     "worst_year_floor_rule": ("配置常量（候选最差年 ≥ 该值）"
                                               if v.gates.get("worst_year_floor_pp") is not None
                                               else "★锚定对照（null：不得比 turn_low 的最差年更差）"),
                     # ★P0-2：HAC 显著性门槛（默认 None=关闭）
                     "icir_gate_hac": (float(_hac_gate) if _hac_gate is not None else None),
                     "hac_lag": _hac_lag,
                     # ★R709：多目标（多期限）联合打分门槛（默认关闭）
                     "multitask_enabled": bool(_mtc["enabled"]),
                     "multitask_min_horizon_icir_gate": _mtc["min_horizon_icir_gate"],
                     "note": "★报告必须写明本次用的是哪套门槛（--icir-gate 会临时覆盖；"
                             "icir_gate_hac 默认关闭 ⇒ 历史轮次的 ICIR 判定口径不变）"},
        "stage_a": {"evaluated": len(cands), "valid": len(ok),
                    "pass_icir": len(icir_pass),
                    "pass_icir_eff": sum(1 for c in ok if c["pass_icir_eff"]),
                    "pass_dedup": sum(1 for c in ok if c["pass_dedup"]),
                    "pass_all": len(a_pass),
                    "reject_reasons": _reject_stats(cands),
                    # ★P1：淘汰**可归因**——每类给 3 条 tokens（旧版只有计数）
                    # ★P2：`low_coverage` 再带 `culprit_leaves`（哪个字段/ min 覆盖值）/
                    #   `culprit_ops`（结构性来源）/ `zero_var_window_share`（零方差窗口占比）
                    "reject_examples": _reject_examples(
                        cands, k=3, feats=feats, win=win,
                        min_cov=float(g.get("min_coverage", 0.60))),
                    # ★P1：**不再被 [:topk] 截断** —— Stage A 的全部通过者都入档
                    "passed_all": [_slim_a(c) for c in a_pass],
                    "passed_icir": [_slim_a(c) for c in icir_pass],
                    # ★P0-2：**每一条算得出 IC 的候选**都存日度 IC 序列（不止通过者）——
                    #   审计的零模型标定需要**未过门**候选的 IC 自相关（审计 (D) 用的是 n=64 未过门样本），
                    #   只存通过者会让"门槛是不是在选噪声极值"永远无法回答。
                    #   ★注意：IC 序列只对**算出 IC 的候选**存在；语法/常量/覆盖率未过的候选
                    #     在 IC 之前就被淘汰 ⇒ 没有 IC（如实体现在 `reject_examples` 里）。
                    "all_valid": [_slim_a(c) for c in ok],
                    "canonical": _canon_summary(a_pass),
                    "selection": {"topk": topk, "pool_src": len(_pool_src),
                                  "stage_b_selected": len(stage_b_pool),
                                  "canonical_dup_skipped": _can_dups,
                                  "note": ("旧版 `(a_pass or ok)[:topk]` 会把 Stage A 通过者"
                                           "**从归档里丢掉**（实测 60 轮：pass_all=309 / 归档 267、"
                                           "142 条过 ICIR 者不可见）。现在：Stage A 全部通过者入"
                                           "`passed_all`/`passed_icir`（含日度 IC 序列），topk 只限制"
                                           "**进组合层**的条数，且按 canonical_id 去重后选取。")}},
        "top_candidates": [ _slim(c) for c in cands[:40] ],
        "stage_b": results,
        "verdict": _verdict(results, ctl_excess),
    }
    # ---- ★R712 经验记忆（幂等 append-only；dry 运行标注后仍记录，但 known_bad 不采信）----
    _mem_info = {"ok": False, "reason": "disabled（--no-memory）" if no_memory else "skipped"}
    if not no_memory:
        try:
            from factors import memory as _memmod
            _recs = _memmod.records_from_run(rep)
            _mem_info = {"ok": True, **_memmod.append(_recs)}
            _say(logger, f"    ★经验记忆：写入 {_mem_info.get('written')} 条"
                         f"（幂等跳过 {_mem_info.get('skipped')}）→ {_mem_info.get('path')}")
        except Exception as e:                                        # noqa: BLE001
            _mem_info = {"ok": False, "reason": f"{type(e).__name__}: {e}"}
            _say(logger, f"    [warn] 经验记忆写入失败（不影响本轮）：{_mem_info['reason']}")
    rep["memory"] = _mem_info

    _json_name = f"factory_run_{tn}_{ts}.json"
    _md_name = f"研究_因子工厂_{tn}_{ts}.md"
    archived, reg_info = [], []
    if not dry_run:
        # 回测归档（前端 /backtest 可见，category=因子）
        for key, rec in results.items():
            eng = engines.get(key)
            if not eng:
                continue
            v_ = archive(eng["net"], params={"name": f"factory_{rec['name']}Top{topn}",
                                             "strategy": f"factory_{rec['name']}", "topn": topn,
                                             "stocks": len(meta["codes"]),
                                             "start": str(eng["net"].index[0])[:10],
                                             "end": str(eng["net"].index[-1])[:10]},
                         benchmark=eng["bench"], name=f"factory_{rec['name']}_t{topn}",
                         category="因子", factors=[rec["name"]],
                         verdict=grade_verdict(compute_metrics(eng["net"])), save_html=False)
            archived.append(str(v_))
        reg_info = _register(v, results)
    # ★占名放在**写盘前一刻**（旧写法在回测归档前占名 ⇒ 空占位文件在整个归档期间都可见）
    jp = _reserve_path(OUT / _json_name)
    mp = _reserve_path(OUT / _md_name)
    bumped = [n for n, base in ((jp.name, _json_name), (mp.name, _md_name)) if n != base]
    rep["artifacts"] = {"json": str(jp), "md": str(mp), "backtest_archive": archived,
                        "registry": reg_info, "name_bumped": bumped}
    # ★原子落盘（临时文件 → os.replace）：写一半被杀不会留下半截归档；失败时清掉刚占的**空**占位文件
    try:
        _write_atomic(jp, json.dumps(rep, ensure_ascii=False, indent=1))
        _write_atomic(mp, render_md(rep))
    except Exception:
        for _q in (jp, mp):
            if _q.exists() and _q.stat().st_size == 0:
                _q.unlink()
        raise

    n_pass = sum(1 for r in results.values() if r["verdict"].startswith("✅"))
    _say(logger, f"\n[9] 归档 JSON：{jp}")
    _say(logger, f"    归档报告：{mp}")
    if bumped:
        _say(logger, f"    ★归档名避让（同名已存在 ⇒ 已防静默覆盖）：{', '.join(bumped)}")
    _say(logger, f"    回测归档 {len(archived)} 份；池登记：{reg_info}")
    _say(logger, f"    通过 {n_pass}/{len(results)}（全部 candidate，未 active）；用时 {time.time()-t0:.0f}s")
    rep["ok"] = True
    return rep


def _window_admission(feats: dict, win, rule: str = "", min_cov: float = 0.60) -> tuple[dict, dict]:
    """★P1（2026-10-06）词表**准入**改在**评估窗口内**判定 → 返回 `(dropped, detail)`

    ## 为什么
    `features.build_features` 的「全空」判据看**整张面板**；而 Stage A 的覆盖率门槛
    （`reward.py` 分年 `min_coverage`）看**评估窗口**。两者错位时，一个"面板里有值、
    窗口内不合格"的叶子会一直留在词表里被反复采样，而**凡含它的公式必被 low_coverage 淘汰**
    = 白烧采样预算（审计 `_tmp/audit4/审计报告_覆盖率专项.md` P1）。

    ## 两条规则（配置 `domain.window_admission`；★放 domain 而非 gates：`vocab` 会把 gates 的值
    ## 一律 `float()` 化，字符串键会在装配期被静默忽略 —— 与其改 vocab，不如放对位置）
    * `all_null`（**默认**，保守）：窗口内非空格数 = 0 ⇒ 出词表。
      ★与 `build_features` 同式，只把"整面板"换成"评估窗口"；**实测这在本数据上是 no-op**
      （0 个叶子），因此**同种子抽样的公式串与历史完全一致**（复现性不受影响）。
    * `below_min_coverage`（可选，更强）：窗口内**分年最低覆盖 < `min_coverage`** 也出词表。
      ★实测依据（`_tmp/p0/p1w2_coverage_mechanism.py`）：`breadth_beta` 窗口分年覆盖
      = 2021/2022/2023 **0.0**、2024 0.5331、2025 1.0、2026 1.0 ⇒ min=0（整窗并不全空！）；
      400 条采样里覆盖率未过门 31 条（7.75%），其中含该叶子的 13 条里 **10 条被淘汰、3 条仍过门**
      （JUMP/GATE 类算子可在部分格补值）⇒ 这条规则更强、但会连带砍掉被救助的合法式，
      **故不作默认**；用它就必须与历史轮分开报（词表变了 ⇒ 同种子抽样序列也变）。
    ★返回 `dropped`（叶子→原因，调用方负责从 feats/v.features 里 pop）与 `detail`
      （`below_min_coverage` 明细，用于归档留痕与报告）。**本函数不修改入参。**
    """
    rule = str(rule or "all_null").strip().lower()
    min_cov = float(min_cov or 0.60)
    dropped: dict[str, str] = {}
    below: list[dict] = []
    w0, w1 = str(win[0])[:10], str(win[-1])[:10]
    for nm, m in feats.items():
        try:
            mw = m.loc[win]
            cells = int(mw.notna().to_numpy().sum())
            cov = coverage_by_year(mw)
        except Exception:                                            # noqa: BLE001
            continue
        miny = float(min(cov.values())) if cov else 0.0
        if cells == 0:
            dropped[nm] = (f"[{rule}] 评估窗口内全空（{w0} ~ {w1} 非空 0 格；整面板非空 "
                           f"{int(m.notna().to_numpy().sum())} 格）⇒ 含它的公式必被 low_coverage 淘汰")
        elif miny < min_cov:
            below.append({"leaf": nm, "min_year_cov_window": round(miny, 4), "by_year_window": cov,
                          "nonnull_window": cells})
            if rule == "below_min_coverage":
                dropped[nm] = (f"[{rule}] 评估窗口内分年最低覆盖 {miny:.4f} < 门槛 {min_cov} "
                               f"（分年 {cov}）⇒ 裸公式必被 low_coverage 淘汰；"
                               f"★代价：JUMP/GATE 类算子可能补值（实测含它 13 条采样中 3 条仍过门）")
    return dropped, {"below_min_coverage": sorted(below, key=lambda x: x["min_year_cov_window"]),
                     "rule": rule, "min_coverage": min_cov}


def _stage_a_gates(ok: list[dict], g: dict) -> tuple[list[dict], list[dict]]:
    """Stage A 三道闸门（ICIR / 可选 HAC / 去重 / 非退化）→ 就地写 `pass_*`，返回 (icir_pass, a_pass)

    ★P0-2：新增**可选** HAC 门槛 `gates.icir_gate_hac`（**默认 None = 关闭 ⇒ 历史口径逐字不变**）。
      给数字时语义 = `|t_hac| ≥ 该值`（Newey-West/Bartlett HAC，lag=`gates.hac_lag`，默认 20）——
      即把"重叠 h 日 IC 当独立"的旧 t 门槛换成**有效样本**口径。三种判定**并列留档**：
        · `pass_icir`     = 旧口径（|ICIR| > icir_gate 且分年不翻转）—— 与历史轮次可比
        · `pass_icir_hac` = HAC 口径（未开该门槛时为 None = 不适用）
        · `pass_icir_eff` = **实际生效者**（= pass_icir 且 HAC 门槛不为 False）⇒ 决定 pass_stage_a
    ★抽成独立函数是为了**可测**：同一份候选记录可以直接喂进来验证两种口径的分流
      （`_tmp/p0/t3_hac_gate.py`），不必重跑整条流水线。
    """
    hac_gate = g.get("icir_gate_hac")
    for c in ok:
        c["pass_icir"] = bool(c.get("icir") is not None
                              and abs(float(c["icir"])) > float(g["icir_gate"])
                              and not c.get("year_flip"))
        c["pass_icir_hac"] = (bool(c.get("t_hac") is not None
                                   and abs(float(c["t_hac"])) >= float(hac_gate))
                              if hac_gate is not None else None)
        # ★多目标门槛（`multitask.min_horizon_icir_gate`；默认 None ⇒ `mt_gate_ok` 为 None）
        c["pass_icir_eff"] = bool(c["pass_icir"] and c["pass_icir_hac"] is not False
                                  and c.get("mt_gate_ok") is not False)
        c["pass_dedup"] = bool(c.get("max_abs_corr") is not None
                               and abs(float(c["max_abs_corr"])) <= float(g["dedup_gate"]))
        c["pass_ortho_pre"] = True      # 正交性在 Stage B 精确计算
        c["pass_stage_a"] = bool(c["pass_icir_eff"] and c["pass_dedup"] and not c.get("degenerate"))
    return [c for c in ok if c["pass_icir"]], [c for c in ok if c["pass_stage_a"]]


def _stage_b_floor(g: dict, ctl_worst_year) -> tuple[float | None, str, str]:
    """`worst_year_floor_pp` 的**两种语义**（★2026-10-06 P0-3；配置驱动、互斥）

    · 数值（现默认 **0**）⇒ **常量下限**：候选最差年 ≥ 该值。旧默认 `null`（锚定对照）实测太松：
      对照 turn_low 的最差年 = **−10.28pp** ⇒ 5/5 canonical ✅ 在 2025 亏 −0.21~−6.90pp 仍过关
      （`_tmp/audit4/AUDIT4_过拟合专项自查.md` §④ / P9）。
    · `null` ⇒ **保留的锚定能力**：不得比池内已知有效策略（turn_low）的最差年更差。
    ★刻意不做 `min(常量, 对照)`：否则常量 0 会被对照的 −10.28 吃掉，P0-3 的修复就失效
      （旧配置注释里"与对照取更严者"的说法，代码从未实现，已在本函数里写清）。
    返回 `(下限 pp, 判据说明, 来源 config|anchor|none)`。
    """
    floor = g.get("worst_year_floor_pp")
    if floor is not None:
        return float(floor), f"配置常量 worst_year_floor_pp={float(floor):.2f}（候选最差年 ≥ 该值）", "config"
    if ctl_worst_year is not None:
        return (min(0.0, float(ctl_worst_year)),
                "对照锚定（对照最差年 %.2fpp）" % ctl_worst_year, "anchor")
    return None, "无对照数据→跳过该判据", "none"


def _cfg_block(source, key: str, defaults: dict | None = None) -> dict:
    """从**运行配置**（`v.source`）里读一个顶层块（★P2/P3 新增块用）。

    ★为什么在这里读而不是改 `vocab.py`：`vocab.Vocab` 只承载 features/ops/domain/search/gates
      五个键，把新块塞进 `gates` 会被 `float()` 化（字符串键静默丢失）。配置是唯一事实源，
      代码只读取与分发 ⇒ 读原始 YAML 是**最小侵入**且不改变词表语义的做法。
    """
    out = dict(defaults or {})
    try:
        doc = yaml.safe_load(Path(source).read_text(encoding="utf-8")) or {}
        blk = doc.get(key) or {}
        if isinstance(blk, dict):
            out.update({k: v for k, v in blk.items() if v is not None})
    except Exception:                                                # noqa: BLE001 —— 配置缺失不崩
        pass
    return out


def _np_row_pearson(A, B, min_n: int = 20, index=None):
    """numpy 版逐行 Pearson（与 `panel._row_pearson` 同式：先取共同非空、再按行中心化）。

    ★为什么不用 `panel._row_pearson`：数据质量检查要跑 N×(N−1)/2 对（24 字段 = 276 对），
      DataFrame 版每次都要重建对齐/掩码 ⇒ 实测 >10 分钟；numpy 版同一份内存直接算 ⇒ ~秒级。
      两版口径一致（同一公式），差异只在实现路径。
    """
    a = np.asarray(A, dtype=float)
    b = np.asarray(B, dtype=float)
    if a.shape != b.shape:
        raise ValueError("shape mismatch")
    ok = np.isfinite(a) & np.isfinite(b)
    n = ok.sum(axis=1)
    za = np.where(ok, a, 0.0)
    zb = np.where(ok, b, 0.0)
    am = za.mean(axis=1, keepdims=True)
    bm = zb.mean(axis=1, keepdims=True)
    ac = np.where(ok, za - am, 0.0)
    bc = np.where(ok, zb - bm, 0.0)
    den = np.sqrt((ac ** 2).sum(axis=1) * (bc ** 2).sum(axis=1))
    with np.errstate(invalid="ignore", divide="ignore"):
        r = (ac * bc).sum(axis=1) / den
    return np.where(n >= int(min_n), r, np.nan)


def _dual_ban_leaves(feats: dict, win, cfg: dict) -> dict:
    """★P2：按**可配置判据**从数据里判定"禁入双序列算子的叶子"（不硬编码任何叶子名）。

    两条判据（取并集）：
      ① **主判据** `window_const_share_max`：窗口内**恒定**（滚动 std = 0）的格占比 ≥ 阈值。
         为什么它是主判据（实测 `_tmp/p23/p23_05_criterion.py`）：**"非空零值占比"是相关物不是原因**
         —— `div_ttm` 非空零值占比仅 0.0933，但 20 日窗口 **85.68%** 恒定（250 日派息和只在除权日
         变 ⇒ 阶跃函数）⇒ `CORR20(div_ttm, hl_range)` 分年最低覆盖 **0.1182**；`insti_cnt` 零值占比 0，
         窗口恒定 72.22%（PIT-ffill 季频）⇒ 覆盖 **0.2677**。用"零值占比"根本抓不到这一类。
         阈值 0.40 由**实测断层**选定：≥0.4448 ⇒ 覆盖 0.5413（塌）；≤0.3310 ⇒ 0.6088（不塌）。
      ② **附加判据** `zero_share_nonnull_max`：非空格中零值占比 ≥ 阈值（任务书口径，兜底）。
    ★为什么不能用"覆盖率"当判据：覆盖率对"写 0 不写 NaN"的门控（`JUMP`）**零信息**
      （实测 `JUMP(turn1)` 覆盖 1.0、零值占非空 98.1%）。
    """
    t_const = float(cfg.get("window_const_share_max", 0.40))
    t_zero = float(cfg.get("zero_share_nonnull_max", 0.95))
    windows = [int(x) for x in (cfg.get("windows") or [20, 60])]
    out: dict[str, dict] = {}
    for nm, m in (feats or {}).items():
        try:
            mw = m.loc[win]
            v = mw.notna()
            tot = int(v.to_numpy().sum())
            const = {str(n): float((mw.rolling(n, min_periods=1).std() == 0.0).to_numpy().mean())
                     for n in windows}
            cs = max(const.values()) if const else 0.0
            zs = (float(((mw == 0) & v).to_numpy().sum()) / tot) if tot else 0.0
            if cs >= t_const or zs >= t_zero:
                cov = coverage_by_year(mw)
                out[nm] = {"window_const_share": round(cs, 4), "const_by_window": const,
                           "zero_share_nonnull": round(zs, 4),
                           "min_year_cov": round(float(min(cov.values())), 4) if cov else 0.0,
                           "hit": ([f"window_const_share≥{t_const}"] if cs >= t_const else [])
                                  + ([f"zero_share_nonnull≥{t_zero}"] if zs >= t_zero else [])}
        except Exception:                                            # noqa: BLE001
            continue
    return dict(sorted(out.items(), key=lambda kv: -kv[1]["window_const_share"]))


def _data_quality(panel: dict, fields, win, cfg: dict) -> dict:
    """★P3：数据质量如实化 —— 死列 / 零重 / 事件零掩码区间 / 等价通道（全部**实测**）。

    判据与阈值全部来自配置 `data_quality`（代码不写死字段名）。逐条含义见 config 注释。
    """
    if not bool(cfg.get("enabled", True)):
        return {"enabled": False, "note": "配置 data_quality.enabled=false ⇒ 未做检查"}
    min_cov = float(cfg.get("min_year_coverage", 0.60))
    zmax = float(cfg.get("zero_share_nonnull", 0.95))
    emax = float(cfg.get("event_zero_max_nonzero_share", 0.05))
    dmax = float(cfg.get("near_duplicate_abs_corr", 0.999))
    rows, mats = [], {}
    for f in list(fields or []):
        m = panel.get(f)
        if not isinstance(m, pd.DataFrame):
            continue
        mw = m.loc[win]
        v = mw.notna()
        tot = int(v.to_numpy().sum())
        cov = coverage_by_year(mw)
        nz = int(((mw != 0) & v).to_numpy().sum())
        flags = []
        if cov and float(min(cov.values())) < min_cov:
            flags.append("dead_column")
        if tot and (tot - nz) / tot >= zmax:
            flags.append("zero_heavy")
        if tot and nz / tot <= emax:
            flags.append("event_zero_mask")
        first = last = None
        if tot:
            days = mw.notna().any(axis=1)
            d = days[days].index
            first, last = str(d[0])[:10], str(d[-1])[:10]
        # 相邻交易日取值变化的事件数（ffill/PIT 域的"真实更新次数"）
        try:
            n_chg = int((mw.ne(mw.shift(1)) & mw.notna()).to_numpy().sum())
        except Exception:                                            # noqa: BLE001
            n_chg = None
        rows.append({"field": f, "min_year_cov": round(float(min(cov.values())), 4) if cov else None,
                     "by_year": cov, "nonnull_cells": tot,
                     "n_cells_window": int(mw.size),
                     "zero_share_nonnull": round((tot - nz) / tot, 4) if tot else None,
                     "first_nonnull": first, "last_nonnull": last,
                     "mask_interval": [first, last] if tot else None,
                     "n_change_events": n_chg, "flags": flags})
        if tot:
            mats[f] = mw
    # 两两"等价通道"：逐日截面秩相关的时间均值（与去重闸门 `xs_corr` 同口径）
    # ★性能：`rank(axis=1)` 逐字段**只算一次**并缓存；逐对相关用 numpy 行向量实现
    #   （旧写法在 276 对里重复 rank 552 次 ⇒ 实测 >10 分钟；缓存后 ~30 秒）。
    pairs = []
    names = sorted(mats)[: int(cfg.get("pairwise_max_fields", 40) or 40)]
    rk = {f: rank(mats[f]).to_numpy(dtype=float) for f in names}
    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            a, b = mats[names[i]], mats[names[j]]
            try:
                if int((a.notna() & b.notna()).to_numpy().sum()) < 100:
                    continue
                c = _np_row_pearson(rk[names[i]], rk[names[j]],
                                    min_n=20, index=a.index)
                c = c[np.isfinite(c)]
                if not c.size:
                    continue
                mu = float(c.mean())
                if abs(mu) >= dmax:
                    pairs.append({"a": names[i], "b": names[j], "rank_corr_mean": round(mu, 4),
                                  "abs_rank_corr_mean": round(abs(mu), 4), "n_days": int(c.size),
                                  "same_null_mask": bool(
                                      (a.notna().to_numpy() == b.notna().to_numpy()).all())})
            except Exception:                                        # noqa: BLE001
                continue
    pairs.sort(key=lambda x: -x["abs_rank_corr_mean"])
    dead = [r["field"] for r in rows if "dead_column" in r["flags"]]
    zh = [r["field"] for r in rows if "zero_heavy" in r["flags"]]
    ev = [r["field"] for r in rows if "event_zero_mask" in r["flags"]]
    return {"enabled": True, "window": [str(win[0])[:10], str(win[-1])[:10]],
            "criteria": {"min_year_coverage": min_cov, "zero_share_nonnull": zmax,
                         "event_zero_max_nonzero_share": emax,
                         "near_duplicate_abs_corr": dmax,
                         "source": "config/factor_factory.yaml::data_quality"},
            "fields": rows, "dead_columns": dead, "zero_heavy_fields": zh,
            "event_zero_mask_fields": ev, "near_duplicate_pairs": pairs,
            "n_fields": len(rows),
            "note": ("★覆盖率的 1.0 **不代表信息量**：事件零掩码（表内未发生写 0）与 PIT-ffill 都会"
                     "把 0.1%~1.7% 的原生密度放大到 1.0。引用覆盖必须同行看 "
                     "`n_change_events`（真实更新事件数）与 `mask_interval`（事件零掩码区间）。"
                     "★`dead_column` = 窗口内分年最低覆盖 < 门槛（含已登记边界 "
                     "`seat_retail_to_amt`：非空 1,373 格 / 742 天，但**单日最大截面 8 只** ⇒ "
                     "「当日非空 ≥20 只」的有效交易日 **0/1,279**）；"
                     "★`near_duplicate_pairs` = 同一通道的两把尺（`lhb_on` ~ `lhb_amount` = +1.0000），"
                     "**本轮只标注、不改因子值、不删字段**（停用会让 extras 装载清单变化 ⇒ 与历史轮不可比）。")}


def _operator_caveats(ops_used) -> list:
    """★P3：把算子**注册表里声明**的口径警示（`coverage_signal=False`）逐条带进归档/报告。

    例：`JUMP` 写 0 不写 NaN ⇒ 非空覆盖率 1.0 而零值占非空 98.1% ⇒ **覆盖率不是它的质量信号**。
    ★唯一事实源 = `factors/factory/ops.py` 的算子注册表（随实现一起改），报告只做分发。
    """
    out = []
    for o in sorted(set(ops_used or ())):
        rec = OP_REGISTRY.get(o) or {}
        if rec.get("coverage_signal") is False:
            out.append({"op": o, "coverage_signal": False,
                        "note": rec.get("quality_note") or "覆盖率不是该算子输出的质量信号"})
    return out


def _reject_stats(cands: list[dict]) -> dict:
    st: dict[str, int] = {}
    for c in cands:
        k = c.get("status", "?")
        st[k] = st.get(k, 0) + 1
    return dict(sorted(st.items(), key=lambda kv: -kv[1]))


def _leaf_coverage(tokens, feats, win) -> list:
    """式中**每个叶子**在窗口内的分年最低覆盖（升序）—— `low_coverage` 归因的原始证据。

    ★为什么逐叶子算：审计实测 222 次 `low_coverage` **只可还原 8 条公式**，于是
      "为什么这轮覆盖全灭"只能靠重采样猜（`审计报告_覆盖率专项.md` P2）。
    ★★但**叶子覆盖合格 ≠ 候选覆盖合格**：实测 `CORR20(halt_cnt20, hl_range)` 分年最低覆盖
      **0.0072**，而两个叶子的单体覆盖分别 **0.9967 / 1.0000** ⇒ 损耗发生在**算子节点**上。
      因此本函数只给"叶子侧证据"，结论必须由 `_coverage_attribution` 合成（见那里）。
    """
    out = []
    for t in dict.fromkeys(tokens or []):
        m = (feats or {}).get(t)
        if m is None:
            continue
        try:
            cov = coverage_by_year(m.loc[win])
        except Exception:                                            # noqa: BLE001
            continue
        out.append({"leaf": t, "min_year_cov": round(float(min(cov.values())), 4) if cov else 0.0,
                    "by_year": cov})
    out.sort(key=lambda x: x["min_year_cov"])
    return out


def _coverage_attribution(cand: dict, leaf_cov: list, min_cov: float) -> str:
    """★P2：把 `low_coverage` 归因成**数据缺口**还是**算子坍塌**（两条完全不同的修法）。

    · **数据缺口**：式中有叶子自身分年最低覆盖 < 门槛 ⇒ 修法是"把该叶子移出词表/换窗口"
      （`window_admission: below_min_coverage`）。
    · **算子坍塌**：所有叶子都过门槛，但式里含双序列算子且 `zero_var_window_share` 很高
      ⇒ 修法是"零重叶禁入 CORR*/REGBETA20"（`dual_seq_admission`）。
    · 两者都不是 ⇒ `unknown`（需人工看 tokens）。
    """
    bad = [x for x in leaf_cov if x["min_year_cov"] < float(min_cov)]
    zvs = cand.get("zero_var_window_share")
    dops = [t for t in dict.fromkeys(cand.get("tokens") or [])
            if str((OP_REGISTRY.get(t) or {}).get("kind")) == "ts2"]
    if bad:
        return ("数据缺口：叶子 " + "、".join(f"`{x['leaf']}`(min 覆盖 {x['min_year_cov']})"
                                             for x in bad[:3])
                + (f"；另含双序列算子 {dops}（零方差窗口 {zvs}）" if dops and zvs is not None else ""))
    if dops and zvs is not None and float(zvs) >= 0.5:
        return (f"★**算子坍塌**（不是数据缺口）：双序列算子 {dops} × 零重操作数 ⇒ "
                f"零方差窗口占 **{zvs}**（相关/斜率无定义 ⇒ NaN）；"
                f"式中全部叶子自身 min 覆盖 ≥ {min((x['min_year_cov'] for x in leaf_cov), default=1.0)}"
                f"（⇒ 修法是 `dual_seq_admission` 禁入，不是换词表）")
    if dops and zvs is not None:
        return f"含双序列算子 {dops}，零方差窗口占 {zvs}（低于 0.5 ⇒ 非主因）"
    return "unknown（叶子覆盖全合格且无高零方差双序列算子 ⇒ 需人工看 tokens）"


def _reject_examples(cands: list[dict], k: int = 3, feats: dict | None = None, win=None,
                     min_cov: float = 0.60) -> dict:
    """★P1/P2：淘汰**可归因** —— 每类状态给 `k` 条 tokens/可读式/原因 + **归因字段**。

    为什么必须有：旧版 `reject_reasons` 只有计数（实测 222 次 `low_coverage` **只可归因 8 条**），
    于是"为什么这一轮全灭"无法从归档回答，只能靠重采样猜（审计 P2）。
    ★P2 增补（每类通用 + `low_coverage` 专属）：
      · `culprit_ops`            —— 式中的**双序列算子**（覆盖率坍塌的结构性来源）；
      · `leaf_coverage`          —— 式中每个叶子的窗口内分年最低覆盖（升序，原始证据）；
      · `coverage_attribution`   —— ★合成结论：**数据缺口** vs **算子坍塌**（两条不同修法）；
      · `zero_var_window_share`  —— 零方差窗口占比（覆盖率坍塌的直接度量）。
    """
    out: dict[str, list] = {}
    for c in cands:
        st = c.get("status", "?")
        if st == "ok":
            continue
        bucket = out.setdefault(st, [])
        if len(bucket) >= k:
            continue
        item = {"tokens": c.get("tokens"), "readable": c.get("readable"),
                "note": c.get("note", "")}
        if "min_coverage" in c:
            item["min_coverage"] = c["min_coverage"]
        if "coverage" in c:
            item["coverage_by_year"] = c["coverage"]
        toks = c.get("tokens") or []
        dops = [t for t in dict.fromkeys(toks) if str((OP_REGISTRY.get(t) or {}).get("kind")) == "ts2"]
        if dops:
            item["culprit_ops"] = dops
        if feats is not None and win is not None:
            lc = _leaf_coverage(toks, feats, win)
            if lc:
                item["leaf_coverage"] = lc
                item["coverage_attribution"] = _coverage_attribution(c, lc, min_cov)
        for key in ("zero_var_window_share", "pair_low_window_share"):
            if key in c:
                item[key] = c[key]
        bucket.append(item)
    return out


def _slim(c: dict) -> dict:
    keep = ("tokens", "readable", "status", "ok", "icir", "ic_mean", "t", "ic_win_rate",
            "direction", "max_abs_corr", "min_coverage", "tie_ratio", "degenerate",
            "year_flip", "reward_a", "pass_icir", "pass_dedup", "pass_stage_a", "note",
            "mechanism", "theme",
            # ★P0-2 / P1 新增字段（口径与规范型）
            "t_hac", "n_eff", "neff_ratio", "lag1_autocorr", "icir_ann", "icir_annualized",
            "canonical_id", "canonical", "canonical_rank_id", "canonical_n_tokens",
            "canonical_sign", "pass_icir_hac", "pass_icir_eff",
            # ★P2 新增：双序列算子的窗口诊断（零方差窗口占比 = 覆盖率坍塌的直接度量）
            "zero_var_window_share", "pair_low_window_share",
            # ★R709 新增：多目标（多期限）联合打分的逐期限画像 + 门槛结果
            "horizon_icir", "multitask", "mt_gate_ok", "mt_gate_note")
    return {k: c[k] for k in keep if k in c}


def _slim_a(c: dict) -> dict:
    """Stage A 通过者的归档精简记录：**含日度 IC 序列**（可复算 N_eff/HAC）+ 门槛结果 + 失败原因

    ★为什么保留 IC 序列：审计的"是否显著高于噪声"此前**不可识别**（零模型期望在 0.04×~∞ 摆动），
      根因就是归档不存日度 IC 序列（`_tmp/audit4/AUDIT4_过拟合专项自查.md` ①/⑩2）。
      编码为 int16 定点 + base64（≈3.4KB/条），解码见 `significance.ic_series_schema`。
    """
    out = _slim(c)
    for k in ("ic_stats", "ic_series", "canonical_folds", "canonical_evidence", "by_year",
              "coverage", "dedup", "n_ic"):
        if k in c:
            out[k] = c[k]
    out["gate_result"] = {"pass_icir": c.get("pass_icir"), "pass_icir_hac": c.get("pass_icir_hac"),
                          "pass_icir_eff": c.get("pass_icir_eff"), "pass_dedup": c.get("pass_dedup"),
                          "degenerate": c.get("degenerate"), "pass_stage_a": c.get("pass_stage_a")}
    out["reject_reason"] = (None if c.get("pass_stage_a") else _why_not(c))
    return out


def _why_not(c: dict) -> str:
    """没进 Stage B 的**原因**（逐条可读；这是"归档不截断"要换来的东西）"""
    why = []
    if not c.get("pass_icir"):
        why.append(f"ICIR 未过（|{c.get('icir')}| ≤ {c.get('icir_gate_used') or '门槛'}）"
                   if c.get("icir") is not None else "ICIR 不可算")
    if c.get("pass_icir_hac") is False:
        why.append(f"HAC 门槛未过（|t_hac|={c.get('t_hac')}）")
    if c.get("year_flip"):
        why.append("分年 ICIR 翻转")
    if not c.get("pass_dedup"):
        why.append(f"去重未过（max|corr|={c.get('max_abs_corr')}）")
    if c.get("degenerate"):
        why.append(f"组合层并列退化（tie_ratio={c.get('tie_ratio')} > 3）")
    return "；".join(why) or "?"


def _canon_summary(rows: list[dict]) -> dict:
    """规范型汇总（★P1）：通过者里有多少是"同一因子的不同包装" """
    cid: dict[str, list] = {}
    rid: set = set()
    for c in rows:
        cid.setdefault(c.get("canonical_id") or "|".join(c.get("tokens") or []), []).append(c)
        rid.add(c.get("canonical_rank_id") or "|".join(c.get("tokens") or []))
    dups = [{"canonical_id": k, "canonical": v[0].get("canonical"), "n": len(v),
             "examples": [x.get("readable") for x in v[:3]]}
            for k, v in sorted(cid.items(), key=lambda kv: -len(kv[1])) if len(v) > 1]
    folded = [c.get("readable") for c in rows if c.get("canonical_folds")]
    return {"n_pass_all": len(rows), "n_canonical_id": len(cid), "n_canonical_rank_id": len(rid),
            "n_folded": len(folded), "folded_examples": folded[:5], "dup_groups": dups[:8],
            "note": ("canonical_id = 规范型（剥最外层单调算子 + 实测等价的 GATE 折叠）哈希，含方向；"
                     "canonical_rank_id 不含方向（秩等价类）。两者不同 ⇒ 存在单调包装重复。")}


def _by_year(eng: dict) -> dict:
    """逐日净收益/基准 → 分年净超额（pp）"""
    out = {}
    if not eng:
        return out
    net, bench = eng["net"], eng["bench"]
    for y, g in net.groupby(pd.Index([str(d)[:4] for d in net.index])):
        bb = bench.reindex(g.index)
        out[str(y)] = {"excess_pp": round(float((1 + g).prod() - (1 + bb).prod()) * 100, 2),
                       "days": int(len(g))}
    return out


def _stage_b(v, panel, panel_bt, feats, rec, win, b_start, tl_rank, holdout, rebalance,
             topn, gate_disc, engines, ctl_excess=None, ctl_worst_year=None,
             bm_med=None, gate_disc_med=False) -> dict:
    """单条候选的九步（②~⑧ 在 Stage A 已算，这里补 ④~⑧ 组合层侧 + 判定）

    ★`bm_med` = **收益中位数基准**序列（2026-10-06 新增）：等权**均值**基准会被横截面长尾拉高，
      跨窗口比"净超额"会得出相反结论（实测短窗：同一策略 −0.683pp 均值口径 vs **+2.692pp 中位口径**）
      ⇒ 候选级也**并列**报中位口径，写成 `step4.excess_median_pp`。
      ★**判据仍走均值口径**（不改门槛，避免让历史结论失效）——中位口径是**披露与归因**用的。
    """
    from factors.factory.vm import execute
    ex = execute(rec["tokens"], v.feature_names, feats, v.ops)
    f_full = ex["matrix"]
    f = f_full.loc[win]
    direction = int(rec.get("direction") or 1)
    fr = rank(f) * (1 if direction > 0 else -1)
    rec["tokens_key"] = "|".join(rec["tokens"])
    rec["name"] = "fx_" + _slug(rec["tokens"])
    rec["readable_prefix"] = rec.get("readable")

    # 覆盖（窗口内）
    rec["coverage_by_year"] = coverage_by_year(f)
    tr_dir = tie_ratio(fr, topn, step=rebalance)
    tr_opp = tie_ratio(-fr, topn, step=rebalance)

    eng = _engine(panel_bt, fr, topn, rebalance, b_start)
    m = compute_metrics(eng["net"]) if eng else {}
    eng_opp = _engine(panel_bt, -fr, topn, rebalance, b_start)
    deg = bool(tr_dir == tr_dir and tr_dir > 3.0)
    # ★2026-10-06：候选级**中位基准**超额（并列披露；判据不变，仍用均值口径）
    _ex_med = None
    if eng and bm_med is not None:
        _bm = bm_med.reindex(eng["net"].index)
        _ii = list(eng["net"].index)
        _per = []
        for _i in range(0, len(_ii) - rebalance, rebalance):
            _seg = _ii[_i:_i + rebalance]
            _per.append(float((1 + eng["net"].loc[_seg]).prod() - (1 + _bm.loc[_seg]).prod()))
        _ex_med = round(float(np.mean(_per)) * 100, 3) if _per else None
    rec["step4"] = {
        "excess_per_period_pp": round(eng.get("excess_per_period", 0) * 100, 3) if eng else None,
        "excess_total_pp": round(eng.get("excess_total", 0) * 100, 2) if eng else None,
        # ★中位口径（披露用，不参与门槛）：与均值口径差得越多 ⇒ 该窗口横截面偏度越大
        "excess_median_pp": _ex_med,
        "excess_median_gap_pp": (round((_ex_med or 0) - (round(eng.get("excess_per_period", 0) * 100, 3) if eng else 0), 3)
                                 if _ex_med is not None else None),
        "annual_return": round(m.get("annual_return", 0), 4) if m else None,
        "sharpe": round(m.get("sharpe", 0), 3) if m else None,
        "max_drawdown": round(m.get("max_drawdown", 0), 4) if m else None,
        "n_rebalance": eng.get("n_reb") if eng else None,
        "tie_ratio_direction": round(tr_dir, 2) if tr_dir == tr_dir else None,
        "tie_ratio_opposite": round(tr_opp, 2) if tr_opp == tr_opp else None,
        "direction_degenerate": deg,
        "opposite_excess_pp": round(eng_opp.get("excess_per_period", 0) * 100, 3) if eng_opp else None,
        "gate_basis": ("相对：净超额 >0.3pp/期（对照过门槛 ⇒ 具判别力）" if gate_disc else
                       ("★中位口径判据：对**收益中位数**基准的净超额 >0.3pp/期"
                        "（均值口径对照跑输等权、不具判别力，而中位口径对照过门槛 ⇒ 用中位口径当相对判据）"
                        if gate_disc_med else
                        "★绝对口径：年化>0 且 夏普>0.5（两种口径的对照都不具判别力）"))
        + "；★中位口径数字见 excess_median_pp",
    }
    abs_ok = bool((rec["step4"].get("annual_return") or 0) > 0 and (rec["step4"].get("sharpe") or 0) > 0.5)
    # ★2026-10-06 三态判据：① 均值口径具判别力 ⇒ 用均值相对门槛（**历史全窗轮走这条，结论不变**）；
    #   ② 否则若**中位口径**对照过门槛 ⇒ 用中位相对门槛（短窗等偏度窗口：中位对照 +2.69pp 本来是够格的，
    #      此前却退回绝对口径 ⇒ 白白丢掉相对性）；③ 两者都不具判别力 ⇒ 绝对口径兜底。
    if gate_disc:
        rec["step4"]["pass"] = bool(eng and not deg
                                    and eng["excess_per_period"] > float(v.gates["excess_gate"]))
    elif gate_disc_med:
        rec["step4"]["pass"] = bool(eng and not deg and _ex_med is not None
                                    and _ex_med / 100.0 > float(v.gates["excess_gate"]))
    else:
        rec["step4"]["pass"] = bool(eng and not deg and abs_ok)
    rec["absolute_ok"] = abs_ok

    # ⑤ 分年 + holdout
    yearly = _by_year(eng)
    hold = yearly.get(holdout, {}).get("excess_pp")
    ins = [vv["excess_pp"] for y, vv in yearly.items() if y != holdout]
    base = float(np.mean(ins)) if ins else float("nan")
    keep = (hold / base) if (hold is not None and base == base and base > 0) else None
    # ★2026-10-04 补强（第一处门槛缺口）：原判据只看"holdout>0 且保持率≥70%"，
    #   抓不住"**某一年亏成灾难**"——实测反例：`CORR20(GATE(turn_z20,rsi14,MA5(near_high20)),DELAY1(hl_range))`
    #   2025 年净超额 **-10.83pp**（比对照 turn_low 的最差年 -10.28pp 还差），却因 holdout 2026 巨正
    #   使 keep_rate=3.93 过关 ⇒ **regime 依赖被"平均"掩盖**。
    #   判据：候选最差年 **不得比对照（池内已知有效策略）的最差年更差**（对照锚定，不拍脑袋定常数）。
    worst = min([vv["excess_pp"] for vv in yearly.values()], default=None)
    worst_y = min(yearly, key=lambda y: yearly[y]["excess_pp"]) if yearly else None
    floor_eff, floor_basis, floor_src = _stage_b_floor(v.gates, ctl_worst_year)
    worst_ok = bool(worst is not None and (floor_eff is None or worst >= floor_eff))
    rec["step5"] = {"by_year": yearly, "holdout_pp": hold,
                    "in_sample_mean_pp": round(base, 2) if base == base else None,
                    "keep_rate": round(keep, 3) if keep is not None else None,
                    "worst_year": worst_y, "worst_year_pp": worst,
                    "worst_year_floor_pp": (round(floor_eff, 2) if floor_eff is not None else None),
                    "worst_year_basis": floor_basis,
                    "worst_year_source": floor_src,
                    "worst_year_ok": worst_ok,
                    # ★P2：显著性四件套**在 step5 里也并列一份**（与 step2 同源）——
                    #   holdout/分年结论必须和"t 是哪个口径"同页，否则跨节引用会混口径。
                    "significance": {"t": rec.get("t"), "t_hac": rec.get("t_hac"),
                                     "n_eff": rec.get("n_eff"), "neff_ratio": rec.get("neff_ratio"),
                                     "hac_lag": (rec.get("ic_stats") or {}).get("hac_lag"),
                                     "gate_basis_kind": ("t_hac" if rec.get("pass_icir_hac") is not None
                                                         else "t_legacy")},
                    "pass": bool(hold is not None and hold > 0 and worst_ok
                                 and (keep is None or keep >= float(v.gates["keep_gate"])))}

    # ⑥ w 扫描（与低换手锚点混合）
    wscan = {}
    for w in [round(x * 0.1, 1) for x in range(0, 11)]:
        sc = w * fr + (1 - w) * tl_rank
        e = _engine(panel_bt, sc, topn, rebalance, b_start)
        wscan[str(w)] = round(e.get("excess_per_period", 0) * 100, 3) if e else None
    # ★2026-10-04 补强（第二处门槛缺口）：原判据只数"有多少个 w 的净超额 > 门槛" ⇒
    #   **w=0（纯锚点）自己就贡献 1 个点**，于是"候选只是稀释锚点"也能凑够 3 个点过关。
    #   实测反例：GATE 族 w=0.0→0.621（锚点自身）而 w>0 全线下滑（0.396/0.060/0.028…）
    #   ⇒ 那不是"平台区"，是"掺进去就更差"。判据：**存在 w>0 使混合结果优于纯锚点**（真增量）。
    base0 = wscan.get("0.0")
    pos = [vv for k, vv in wscan.items() if vv is not None and float(k) > 0]
    best_pos = max(pos) if pos else None
    plate = [float(k) for k, vv in wscan.items() if vv is not None and vv > float(v.gates["excess_gate_pp"])]
    plate_pos = [k for k in plate if k > 0]
    dilutes = bool(base0 is not None and best_pos is not None and best_pos <= base0)
    rec["step6"] = {"w_excess_pp": wscan, "platform_w": plate, "platform_w_positive": plate_pos,
                    "anchor_w0_pp": base0, "best_positive_w_pp": best_pos,
                    "dilutes_anchor": dilutes,
                    "marginal_gain_pp": (round(best_pos - base0, 3)
                                         if (base0 is not None and best_pos is not None) else None),
                    "pass": bool(len(plate_pos) >= 3
                                 and best_pos is not None and base0 is not None and best_pos > base0)}

    # ⑦ 正交性（vs turn_low）
    ortho = xs_corr(f, -panel["turn"].reindex(index=win, columns=f.columns).rolling(20, min_periods=10).mean())
    rec["step7"] = {"corr_turn_low": round(ortho, 4) if ortho == ortho else None,
                    "pass": bool(ortho == ortho and abs(ortho) < float(v.gates["ortho_gate"]))}

    # ⑧ 容量
    cap = _capacity(panel_bt, fr, topn, rebalance)
    rec["step8"] = {**cap, "pass": bool(cap.get("unbuyable_ratio") is None
                                        or cap["unbuyable_ratio"] <= 0.35)}

    rec["step1"] = {"coverage_by_year": rec["coverage_by_year"],
                    "pass": bool(min(rec["coverage_by_year"].values() or [0]) >= float(v.gates["min_coverage"])),
                    # ★P2（2026-10-06）：覆盖率低的**结构性归因**（仅含 CORR*/REGBETA20 的式有值）
                    "zero_var_window_share": rec.get("zero_var_window_share"),
                    "pair_low_window_share": rec.get("pair_low_window_share"),
                    "low_coverage_attribution": (
                        "★零方差窗口（一方在窗口内恒定 ⇒ 相关/斜率无定义）占 %.2f%%，"
                        "配对不足（纯稀疏）占 %.2f%% ⇒ 覆盖率被**算子×零重序列**吃掉，"
                        "不是数据缺口" % (100 * rec["zero_var_window_share"],
                                          100 * (rec.get("pair_low_window_share") or 0))
                        if rec.get("zero_var_window_share") is not None else None),
                    "note": ("覆盖率=当日非空股票占比的年度均值（窗口内）；"
                             "★覆盖率不是质量信号（事件零掩码/PIT-ffill 会把它抬到 1.0，"
                             "`JUMP` 写 0 不写 NaN 也不掉）⇒ 同行看 data_quality 与 zero_var_window_share")}
    rec["step2"] = {"ic_mean": rec.get("ic_mean"), "icir": rec.get("icir"), "t": rec.get("t"),
                    # ★P0-2：显著性口径并列（引用哪个必须写明）
                    "t_hac": rec.get("t_hac"), "n_eff": rec.get("n_eff"),
                    "neff_ratio": rec.get("neff_ratio"), "lag1_autocorr": rec.get("lag1_autocorr"),
                    "icir_ann": rec.get("icir_ann"), "icir_annualized": False,
                    "hac_lag": (rec.get("ic_stats") or {}).get("hac_lag"),
                    "t_inflation": (rec.get("ic_stats") or {}).get("inflation_t"),
                    "pass_hac_gate": rec.get("pass_icir_hac"),
                    # ★P2（2026-10-06）：**本条的判定用了哪个显著性口径**（与 report.significance 同源）
                    "gate_basis": (f"t_hac（Newey-West lag={rec.get('hac_lag')}）"
                                   if rec.get("pass_icir_hac") is not None else
                                   "t（旧口径 ICIR·√n_ic，把重叠 %d 日 IC 当独立）"
                                   % int(v.domain.get("ic_horizon", 20) or 20)),
                    "gate_basis_kind": ("t_hac" if rec.get("pass_icir_hac") is not None
                                        else "t_legacy"),
                    "ic_win_rate": rec.get("ic_win_rate"), "by_year": rec.get("by_year"),
                    "year_flip": rec.get("year_flip"), "direction": direction,
                    "pass": bool(rec.get("pass_icir_eff", rec.get("pass_icir")))}
    rec["step3"] = {"corr": rec.get("dedup"), "max_abs_corr": rec.get("max_abs_corr"),
                    "pass": bool(rec.get("pass_dedup")),
                    "warn": bool(rec.get("max_abs_corr") is not None
                                 and 0.3 < abs(rec["max_abs_corr"]) <= float(v.gates["dedup_gate"]))}
    # ★P1：规范型（若 Stage B 这条是通过 canonical 去重选出来的，原式与规范型可能不同）
    rec["canonical"] = {"canonical_id": rec.get("canonical_id"), "form": rec.get("canonical"),
                        "tokens": rec.get("canonical_tokens"),
                        "folds": rec.get("canonical_folds"),
                        "n_tokens_before": len(rec.get("tokens") or []),
                        "n_tokens_after": rec.get("canonical_n_tokens")}

    gates_ = {f"step{i}": bool(rec[f"step{i}"]["pass"]) for i in range(1, 9)}
    rec["gates"] = gates_
    rec["verdict"] = ("✅通过（candidate；可进下一步人工评审）" if all(gates_.values())
                      else ("🟡观察（ICIR 达标 + 绝对口径达标，但组合层超额/分年未过）"
                            if (gates_.get("step2") and abs_ok and not deg) else "❌淘汰"))
    engines[rec["tokens_key"]] = eng
    rec.pop("matrix", None)
    return rec


def _slug(tokens) -> str:
    import hashlib
    h = hashlib.sha1("|".join(tokens).encode("utf-8")).hexdigest()[:8]
    return h


def _safe_name(s, maxlen: int = 24) -> str:
    """把 theme 变成**文件名安全**片段（非法字符/空白 → `_`；空串 → `topic`）。"""
    import re
    t = re.sub(r'[\\/:*?"<>|\s]+', "_", str(s or "").strip()).strip("._")
    return (t[:maxlen] or "topic")


def _write_atomic(p: Path, text: str) -> None:
    """★2026-10-06：**原子落盘** —— 先写同目录临时文件，再 `os.replace` 覆盖。

    配合 `_reserve_path`（占名）解决"写一半被杀"：直接 `write_text` 写目标文件时，
    中途失败会留下**半截归档**（可被 UI 当成一轮结果）。临时文件与目标**同目录**（同卷）
    ⇒ `os.replace` 是原子替换；任何异常都会清掉临时文件。
    """
    import os
    tmp = p.with_name(p.name + f".part{os.getpid()}")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, p)
    finally:
        if tmp.exists():
            tmp.unlink()


def _reserve_path(p: Path) -> Path:
    """★2026-10-06：**原子占名**，终止「同秒两轮互相覆盖」的静默丢数据。

    旧写法 `OUT / f"factory_run_{ts}.json"`（秒级时间戳、JSON 名**不含 theme**）在同一秒内的
    两轮会取到**同一路径**，后写覆盖先写；而两轮都打印同一路径、rc=0 ⇒ **归档少文件却无人察觉**
    （实测 3/24 轮被覆盖）。这里先用 `O_CREAT|O_EXCL` 占位再写：并发轮次自动拿到 `-1`/`-2` 后缀，
    **绝不覆盖已有归档**；返回路径进 `rep["artifacts"]`，避让事实写进归档与日志。
    """
    import os
    for i in range(1000):
        c = p if i == 0 else p.with_name(f"{p.stem}-{i}{p.suffix}")
        try:
            os.close(os.open(c, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            return c
        except FileExistsError:
            continue
    return p.with_name(f"{p.stem}-{os.getpid()}{p.suffix}")


def _verdict(results: dict, ctl_excess) -> dict:
    if not results:
        return {"n": 0, "pass": 0, "watch": 0, "reject": 0,
                "conclusion": "无可评估候选（Stage A 全灭：无合法且非退化候选）"}
    n_pass = sum(1 for r in results.values() if r["verdict"].startswith("✅"))
    n_watch = sum(1 for r in results.values() if r["verdict"].startswith("🟡"))
    n_rej = len(results) - n_pass - n_watch
    if n_pass == 0 and n_watch == 0:
        concl = ("本轮 0 入池（全灭也是有效输出）：记录已覆盖赛道，换词表/换赛道再迭代。"
                 + ("" if ctl_excess is None or ctl_excess <= 0.3 else ""))
    elif n_pass == 0:
        concl = f"{n_watch} 条进入 🟡 观察（未过组合层全门槛，不得 active）"
    else:
        concl = f"{n_pass} 条 ✅ 通过全部 8 道门槛（登记 candidate，需人工评审后才可接入）"
    return {"n": len(results), "pass": n_pass, "watch": n_watch, "reject": n_rej,
            "conclusion": concl}


def _register(v, results: dict) -> list[dict]:
    """池登记（**一律 candidate**；AGENTS.md 铁律：不自动 active）"""
    out = []
    try:
        from factors.pool.registry import FactorRegistry
        reg = FactorRegistry()
        for key, rec in results.items():
            created = reg.register(
                name=rec["name"], family="因子工厂", kind="cross_sectional",
                source=f"factors/factory（AlphaGPT 蒸馏公式挖掘；engine={v.search['engine']}）",
                freq="daily", direction=int(rec.get("direction") or 1),
                note=(f"公式 {rec['readable']} ｜ 九步判定 {rec['verdict']} ｜ "
                      f"ICIR={rec['step2']['icir']} 净超额/期={rec['step4']['excess_per_period_pp']}pp ｜ "
                      f"与锚点max|corr|={rec['step3']['max_abs_corr']}"))
            if hasattr(reg, "update_score"):
                # ★P1：日度 IC 序列（int16+base64，~3.4KB/条）只留在归档 JSON 里，
                #   不进池登记表的 detail（登记表是"因子账本"，不是序列仓库）
                reg.update_score(rec["name"], score=rec["step2"]["icir"], status="candidate",
                                 detail={k: val for k, val in rec.items()
                                         if k not in ("gates", "ic_series")})
            out.append({"name": rec["name"], "created": bool(created), "status": "candidate",
                        "verdict": rec["verdict"]})
    except Exception as e:                                            # noqa: BLE001
        out.append({"error": f"{type(e).__name__}: {str(e)[:160]}"})
    return out


# ---------------------------------------------------------------- 报告渲染
def _fmt_culprit(item: dict) -> str:
    """淘汰样例 → 紧凑可读的一行（★P2：把"哪个字段/哪个算子导致"打出来）"""
    parts = []
    if item.get("min_coverage") is not None:
        parts.append(f"min 覆盖 **{item['min_coverage']}**")
    if item.get("coverage_by_year"):
        parts.append(f"分年 {item['coverage_by_year']}")
    if item.get("coverage_attribution"):
        parts.append(item["coverage_attribution"])
    elif item.get("culprit_leaves"):
        parts.append("归因叶子 " + "、".join(
            f"`{x['leaf']}`(min {x['min_year_cov']})" for x in item["culprit_leaves"][:3]))
    if item.get("culprit_ops") and not item.get("coverage_attribution"):
        parts.append(f"结构性算子 {item['culprit_ops']}")
    if item.get("zero_var_window_share") is not None:
        parts.append(f"★零方差窗口占比 **{item['zero_var_window_share']}**"
                     f"（配对不足 {item.get('pair_low_window_share')}）")
    if item.get("leaf_coverage"):
        parts.append("叶子覆盖 " + "、".join(
            f"`{x['leaf']}` {x['min_year_cov']}" for x in item["leaf_coverage"][:3]))
    if item.get("note"):
        parts.append(str(item["note"]))
    return "；".join(parts) or "—"


def _reject_md(ex: dict | None) -> list:
    """淘汰样例 → 报告章节（每类状态一张小表）"""
    if not ex:
        return []
    L = ["- **淘汰样例（可归因，每类至多 3 条）**："]
    for st, rows in ex.items():
        L += ["", f"  **`{st}`**", "",
              "  | 公式（可读） | 归因 |", "  |---|---|"]
        for it in (rows or [])[:3]:
            L.append(f"  | `{str(it.get('readable'))[:110]}` | {_fmt_culprit(it)} |")
    L.append("")
    return L


def render_md(rep: dict) -> str:
    w, ctl = rep["window"], rep["control"]
    # ★2026-10-06：**旧归档（schema 更老）必须仍可渲染** —— 新增字段一律走 .get 兜底，
    #   否则"归档可读性"就被这次改动破坏了（历史 JSON 不许变成读不出来的东西）。
    _sa = rep.get("stage_a") or {}
    _sel = _sa.get("selection") or {}
    _wf = (rep.get("vocabulary") or {}).get("window_filter") or {}
    _sig = rep.get("significance") or {}
    _gs = rep.get("gate_set") or {}
    _floor = _gs.get("worst_year_floor_pp")
    _floor_rule = _gs.get("worst_year_floor_rule") or (
        "配置常量（候选最差年 ≥ 该值）" if _floor is not None else "★锚定对照（旧 schema：null）")
    L = [f"# 研究_因子工厂（AlphaGPT 蒸馏）· {rep['theme']} · {rep['generated_at']}", "",
         "## 一句话结论", "",
         f"{rep['verdict']['conclusion']}（Stage B 评估 {rep['verdict']['n']} 条："
         f"✅{rep['verdict']['pass']} / 🟡{rep['verdict']['watch']} / ❌{rep['verdict']['reject']}）", "",
         "## 口径（结论必须与边界同页）", "",
         f"- 面板：{rep['panel']['stocks']} 只 × {rep['panel']['days']} 交易日 "
         f"（{rep['panel']['start']} ~ {rep['panel']['end']}，{rep['panel']['adjust']}）",
         f"- 评估窗口：**{w['eval_start']} ~ {w['eval_end']}**（{w['n_days']} 交易日）；"
         f"组合层买入自 {w['combo_buy_from']}，{w['rebalance']} 日调仓 Top{w['topn']}，"
         f"成本每次全换仓 {w['cost_per_rebalance']*100:.2f}%",
         f"- IC 口径：收盘 → {w['ic_horizon']} 日后收盘（学术口径）；组合层：T+1 开盘（裁决口径）",
         (f"- ★股票池由 **2020-12 流通市值** 排序确定（含事后信息，主系统既有口径，本链沿用）"
          if rep['panel'].get('pool_mode', 'circ_mv') == 'circ_mv' else
          f"- ★股票池 = **龙虎榜揭视频率池**（`{rep['panel']['pool_mode']}`）：{rep['panel']['pool']}"
          f"；选池统计 {rep['panel'].get('pool_stats')}"
          f"（★**含事后信息**：用**全窗口**揭视频率选池 ⇒ 与市值排序同性质，非 PIT 选池；跨池结论不可外推）"),
         f"- ★对照（管线自证）：{ctl['name']} → 每期净超额 {ctl['excess_per_period_pp']}pp、"
         f"年化 {ctl['annual_return']}、夏普 {ctl['sharpe']}；"
         f"超额门槛{'具判别力' if ctl['gate_discriminative'] else '**不具判别力**（改用绝对口径：年化>0 且夏普>0.5）'}",
         # ★2026-10-06 P0-2：显著性口径必须与结论同页（引用 t 值前先读这三行）
         f"- ★**显著性口径**：ICIR 门槛 = `{_sig.get('gate_used') or ('icir_gate=%s（旧归档无 significance 块）' % _gs.get('icir_gate'))}`；"
         f"日度 IC 序列已入档（`stage_a.passed_*[].ic_series`，encoding={(_sig.get('ic_series_schema') or {}).get('enc', '★旧归档无该字段')}）；"
         f"**`t` = ICIR·√n_ic（旧口径：把重叠 {w['ic_horizon']} 日 IC 当独立，仅用于与历史对比）**，"
         f"`t_hac` = Newey-West/Bartlett（lag={_sig.get('hac_lag', '—')}）= 本报告推荐口径；"
         f"两者比值见每条候选的 `step2.t_inflation`（审计实测旧 t 高估 3.6~3.8×）",
         # ★P2（2026-10-06）：**实际生效口径**单列一行；每条候选并列四件套
         f"- ★**本次判定实际用的显著性口径 = `{_sig.get('gate_basis_kind', 't_legacy')}`**"
         f" —— {_sig.get('gate_basis') or '★旧归档无该字段 ⇒ 按旧 t 口径读'}；"
         f"{_sig.get('n_eff_note') or ''}每条候选的 `step2` 与 `step5.significance` **并列**存"
         f"`t`/`t_hac`/`n_eff`/`neff_ratio`，`step2.gate_basis` 逐条标注本条用了哪个口径",
         (f"- ★**评估窗口准入**：词表 {_wf.get('n_before')} 个叶子中，"
          f"**{len(_wf.get('dropped') or {})} 个在窗口内全空 ⇒ 已出词表**：{list(_wf.get('dropped') or {})}"
          if _wf.get('dropped') else
          f"- ★**评估窗口准入**：无叶子在评估窗口内全空（词表 {rep['vocabulary']['n_features']} 个）"
          + ("" if _wf else "；★旧归档无 window_filter 块 ⇒ 该轮未做窗口准入判定")),
         f"- ★**最差年下限**：`worst_year_floor_pp={_floor}`（{_floor_rule}）；"
         f"ICIR/HAC 判定：`pass_icir`（旧口径）/ `pass_icir_hac` / `pass_icir_eff`（实际生效）= "
         f"{_sa.get('pass_icir')} / {_sa.get('pass_icir_hac', '—')} / "
         f"{_sa.get('pass_icir_eff', _sa.get('pass_icir'))} 条",
         "- ★**候选去重**：规范型 `canonical_id`（剥最外层单调算子 RANK/ZSCORE/TANH/LOG/NEG + "
         "**实测等价**的 GATE 折叠；判据 = 改写后整式逐日截面秩等价，见 `vm.canonical_form`）；"
         "进组合层按 canonical_id 去重（Stage A 通过计数不受影响）",
         "- ★入池纪律：全部登记 `candidate`，未过人工评审不得 active", "",
         "## 引擎与词表", "",
         f"- 引擎：`{rep['engine']['name']}`（种群 {rep['engine']['population']} × "
         f"{rep['engine']['generations']} 代，max_len={rep['engine']['max_len']}，seed={rep['engine']['seed']}）"
         f" — {rep['engine']['note']}",
         f"- 词表：{rep['vocabulary']['n_features']} 个特征叶子 / {rep['vocabulary']['n_ops']} 个算子"
         f"（配置 `{Path(rep['vocabulary']['config']).name}`）", ""]
    if rep["engine"]["history"]:
        L += ["### 迭代历史（奖励驱动闭环的证据）", "",
              "| 代 | 候选 | 合法 | reward 最优 | ICIR 过闸 | 去重过闸 | 当代最优公式 |",
              "|---|---:|---:|---:|---:|---:|---|"]
        for h in rep["engine"]["history"]:
            L.append(f"| {h['gen']} | {h['n']} | {h['n_valid']} | {h['reward_best']} | "
                     f"{h['n_pass_icir']} | {h['n_pass_dedup']} | `{h['best_readable']}` |")
        L.append("")
    L += ["## 海选（Stage A）统计", "",
          f"- 求值 {_sa.get('evaluated')} 条（去重后），合法 {_sa.get('valid')} 条；"
          f"ICIR 过闸 {_sa.get('pass_icir')}、去重过闸 {_sa.get('pass_dedup')}、"
          f"**同时过闸 {_sa.get('pass_all')}**"
          + (f"；★HAC 口径 |t_hac|≥{_gs.get('icir_gate_hac')} 后 {_sa.get('pass_icir_eff')} 条"
             if _gs.get('icir_gate_hac') is not None else
             "（HAC 门槛关闭 ⇒ ICIR 判定口径 = 历史口径）"),
          f"- 淘汰原因分布：{_sa.get('reject_reasons')}",
          *(_reject_md(_sa.get('reject_examples')) if _sa.get('reject_examples') is not None else
            ["- 淘汰样例：★旧归档无 `reject_examples`（该字段 2026-10-06 新增）⇒ 只有计数、不可归因"]),
          # ★P1：不再被 [:topk] 截断（旧版实测丢 142 条过 ICIR 者）
          (f"- ★**归档不截断**：Stage A 全部通过者已入档（`passed_all` {len(_sa.get('passed_all') or [])} 条 / "
           f"`passed_icir` {len(_sa.get('passed_icir') or [])} 条），且**每条算得出 IC 的候选**都有"
           f"日度 IC 序列（`all_valid` {len(_sa.get('all_valid') or [])} 条）；"
           f"进组合层 {_sel.get('stage_b_selected')} 条（topk={_sel.get('topk')}，"
           f"规范型去重跳过 {len(_sel.get('canonical_dup_skipped') or [])} 条包装）"
           if _sel else
           "- ★**归档截断**：★旧归档无 `passed_all`/`passed_icir`（该字段 2026-10-06 新增）⇒ "
           "Stage A 通过者中只有进组合层的那几条可见（实测被 `[:topk]` 静默截掉 42 条）"),
          f"- ★**规范型**：{_sa.get('canonical') or '★旧归档无该块（2026-10-06 新增）'}", ""]
    # ★P2/P3（2026-10-06）：口径如实化章节（词表准入 / 数据质量 / 算子警示）
    _dqa = (rep.get("vocabulary") or {}).get("dual_seq_admission") or {}
    _dq = (rep.get("vocabulary") or {}).get("data_quality") or {}
    _cav = (rep.get("vocabulary") or {}).get("operator_caveats") or []
    L += ["## ★口径如实化（P2/P3，2026-10-06）", ""]
    if _dqa:
        L += [f"- **双序列算子准入（零重/窗口恒定叶禁入 CORR*/REGBETA20）**：`enabled={_dqa.get('enabled')}`、"
              f"禁入算子 {_dqa.get('ops')}、`action={_dqa.get('action')}`",
              f"  - 判据：{_dqa.get('rule')}",
              f"  - ★判据为什么这么定：{_dqa.get('criterion_why')}",
              f"  - 数据判定的禁用叶子（{_dqa.get('n_leaves')} 个）："
              + "、".join(f"`{k}`(窗口恒定 {v['window_const_share']} / 零值占非空 "
                          f"{v['zero_share_nonnull']} / 自身 min 覆盖 {v['min_year_cov']})"
                          for k, v in (_dqa.get('leaves_detail') or {}).items()) if _dqa.get("n_leaves")
              else "  - 本数据无叶子命中判据（规则为 no-op）",
              f"  - 为什么：{_dqa.get('why')}",
              f"  - 影响：{_dqa.get('impact')}"]
    else:
        L.append("- 双序列算子准入：★旧归档无 `dual_seq_admission` 块（2026-10-06 新增）")
    if _dq.get("enabled"):
        L += [f"- **数据质量（窗口 {_dq['window'][0]} ~ {_dq['window'][1]}，判据见配置 `data_quality`）**："
              f"检查 {_dq['n_fields']} 个扩域字段",
              f"  - ★**死列**（分年最低覆盖 < {_dq['criteria']['min_year_coverage']}）："
              + ("、".join(f"`{x}`" for x in _dq["dead_columns"]) or "无"),
              f"  - ★**零重字段**（非空零值占比 ≥ {_dq['criteria']['zero_share_nonnull']}）："
              + ("、".join(f"`{x}`" for x in _dq["zero_heavy_fields"]) or "无"),
              f"  - ★**事件零掩码字段**（非空非零占比 ≤ "
              f"{_dq['criteria']['event_zero_max_nonzero_share']}）："
              + ("、".join(f"`{x}`" for x in _dq["event_zero_mask_fields"]) or "无"),
              "  - ★**等价通道**（逐日截面秩相关时间均值 |ρ| ≥ "
              f"{_dq['criteria']['near_duplicate_abs_corr']}）："
              + ("、".join(f"`{x['a']}`~`{x['b']}` = {x['rank_corr_mean']:+}（{x['n_days']} 日）"
                           for x in _dq["near_duplicate_pairs"]) or "无"), ""]
        L += ["  | 字段 | 分年最低覆盖 | 零值占非空 | 原生更新事件数 | 掩码区间 | 标记 |",
              "  |---|---:|---:|---:|---|---|"]
        for r in _dq["fields"]:
            L.append(f"  | `{r['field']}` | {r['min_year_cov']} | {r['zero_share_nonnull']} | "
                     f"{r['n_change_events']} | {r['mask_interval']} | {r['flags'] or '—'} |")
        L += ["", f"  - 口径注记：{_dq.get('note')}", ""]
    else:
        L.append("- 数据质量：★旧归档无 `data_quality` 块（2026-10-06 新增）")
    if _cav:
        L.append("- ★**算子级口径警示**（覆盖率不可作质量信号）：")
        for c in _cav:
            L.append(f"  - `{c['op']}`：{c['note']}")
    L += ["", "## 组合层裁决（Stage B，唯一裁决）", "",
          "| 公式（可读） | ICIR | t(旧) | t_hac | n_eff | neff 占比 | 口径 | 零方差窗口 | 方向 | 去重max | 净超额/期 | holdout | 正交(turn_low) | 判定 |",
          "|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|---:|---|"]
    for key, r in rep["stage_b"].items():
        S = r["step2"]
        L.append(f"| `{r['readable']}` | {S['icir']} | {S['t']} | "
                 f"{S.get('t_hac')} | {S.get('n_eff')} | {S.get('neff_ratio')} | "
                 f"{S.get('gate_basis_kind', '—')} | {S.get('zero_var_window_share', '—')} | "
                 f"{S['direction']:+d} | {r['step3']['max_abs_corr']} | "
                 f"{r['step4']['excess_per_period_pp']}pp | {r['step5']['holdout_pp']}pp | "
                 f"{r['step7']['corr_turn_low']} | {r['verdict']} |")
    L += ["", "## 逐步明细", ""]
    for key, r in rep["stage_b"].items():
        L += [f"### `{r['name']}` — `{r['readable']}`", "",
              f"- tokens：`{r['tokens']}`" + (f"；机制：{r['mechanism']}" if r.get("mechanism") else ""),
              f"- **① 覆盖率**（分年）：{r['step1']['coverage_by_year']} → {'过' if r['step1']['pass'] else '不过'}"
              + (f"；★**零方差窗口占比 {r['step1'].get('zero_var_window_share')}**"
                 f"（配对不足 {r['step1'].get('pair_low_window_share')}）—— "
                 f"{r['step1'].get('low_coverage_attribution')}"
                 if r['step1'].get('zero_var_window_share') is not None else
                 "；★覆盖率不是质量信号（事件零掩码/PIT-ffill 会把它抬到 1.0，JUMP 写 0 不掉）"),
              f"- **② ICIR**：IC 均值 {r['step2']['ic_mean']} / ICIR {r['step2']['icir']}（**未年化**；"
              f"年化 {r['step2'].get('icir_ann')}） / **t={r['step2']['t']}（旧口径 ICIR·√n_ic）** / "
              f"**t_hac={r['step2'].get('t_hac')}**（Newey-West lag={r['step2'].get('hac_lag')}） / "
              f"**n_eff={r['step2'].get('n_eff')}**（占 n_ic {r['step2'].get('neff_ratio')}） / "
              f"**本条口径 = `{r['step2'].get('gate_basis_kind', 't_legacy')}`** / "
              f"ρ1={r['step2'].get('lag1_autocorr')} / 旧 t 高估 **{r['step2'].get('t_inflation')}×** / "
              f"HAC 门槛过={r['step2'].get('pass_hac_gate')} / 胜率 {r['step2']['ic_win_rate']}；"
              f"分年 {r['step2']['by_year']}；翻转={r['step2']['year_flip']}",
              f"- **②b 规范型**：`{r.get('canonical', {}).get('form')}`"
              f"（canonical_id={r.get('canonical', {}).get('canonical_id')}；"
              f"折叠 {len(r.get('canonical', {}).get('folds') or [])} 次："
              f"{[f.get('rewrite') for f in (r.get('canonical', {}).get('folds') or [])]}）",
              f"- **③ 去重**：{r['step3']['corr']}（max {r['step3']['max_abs_corr']}）"
              f"{'，🟡警示' if r['step3'].get('warn') else ''}",
              f"- **④ 组合层 T+1**：每期净超额 **{r['step4']['excess_per_period_pp']}pp**、"
              f"年化 {r['step4']['annual_return']}、夏普 {r['step4']['sharpe']}、"
              f"回撤 {r['step4']['max_drawdown']}、调仓 {r['step4']['n_rebalance']} 次；"
              f"并列比 {r['step4']['tie_ratio_direction']}（反向 {r['step4']['tie_ratio_opposite']}）"
              f"{'；★**方向组合退化 ⇒ 数字不构成证据**' if r['step4']['direction_degenerate'] else ''}；"
              f"门槛口径：{r['step4']['gate_basis']}",
              f"- **⑤ 分年/holdout**：{r['step5']['by_year']}；holdout {holdout_of(rep)} = "
              f"{r['step5']['holdout_pp']}pp，保持率 {r['step5']['keep_rate']}；"
              f"最差年 {r['step5'].get('worst_year')} = {r['step5'].get('worst_year_pp')}pp"
              f"（判据 {r['step5'].get('worst_year_basis')}，下限 {r['step5'].get('worst_year_floor_pp')}pp）",
              f"- **⑥ w 扫描**：{r['step6']['w_excess_pp']}；平台 w={r['step6']['platform_w']}"
              f"（其中 w>0 的 {r['step6'].get('platform_w_positive')}）；纯锚点 w=0 = "
              f"{r['step6'].get('anchor_w0_pp')}pp vs w>0 最优 {r['step6'].get('best_positive_w_pp')}pp"
              f"（边际 {r['step6'].get('marginal_gain_pp')}pp）"
              + ("；★**只是稀释锚点（掺入即变差）⇒ 判否**" if r['step6'].get('dilutes_anchor') else ""),
              f"- **⑦ 正交性**：与 turn_low 相关 {r['step7']['corr_turn_low']}",
              f"- **⑧ 容量**：入选 {r['step8'].get('picks')} 次、一字板不可买 {r['step8'].get('unbuyable')}"
              f"（{r['step8'].get('unbuyable_ratio')}）",
              f"- **⑨ 判定**：{r['verdict']}；门槛 {r['gates']}", ""]
    L += ["## 边界与未做", "",
          ("1. **股票池含事后信息**：由 2020-12 单月流通市值排序确定（主系统既有口径），"
           "严格意义上不是 point-in-time 选池；跨池结论不可外推；"
           if rep['panel'].get('pool_mode', 'circ_mv') == 'circ_mv' else
           "1. **股票池含事后信息（更强）**：本轮用 `"
           f"{rep['panel']['pool_mode']}` 池 —— 由**全窗口**龙虎榜揭视频率排序确定，"
           "选池用到未来信息，严格意义上不是 point-in-time 选池；换池后的数字**只能同池比较**，"
           "跨池（vs 市值池）结论不可外推；"),
          "2. **Stage A 的 reward 是代理分**（ICIR/t/新颖度的加权），真正的裁决是 Stage B 组合层；"
          "代理分只用于控制生成方向与压海选成本；",
          "3. **生成器不是 REINFORCE 复刻**：本机无 torch，用「奖励驱动进化搜索」替代策略梯度"
          "（同一闭环：生成→求值→打分→反馈），报告与配置里均如实标注；",
          "4. **停牌日沿用前值**（与主引擎一致的 ffill 口径），极端停牌个股的因子值可能失真；",
          "5. **本轮未做**：行业中性化（stock_basic 只有证监会一级，无申万二级）、"
          "容量冲击成本建模、三件套（daily_scores/manifest）接入 —— 需 ✅ 通过后才做。",
          # ★2026-10-06：口径变更必须与结论同页（历史可比性披露）
          "6. ★**2026-10-06 口径变更（P0-2/P0-3/P1）与历史可比性**："
          "① **显著性口径**新增 HAC/Newey-West（`t_hac`/`n_eff`）——旧 `t` 逐字保留，"
          "`icir_gate_hac` 默认关闭 ⇒ ICIR 判定与历史一致；但**引用 `t` 的结论不可与引用 `t_hac` 的混算**。"
          "② **`worst_year_floor_pp` 默认 0**（旧默认 null=锚定对照 −10.28pp）⇒ "
          "**step5 判定变严**，跨这次改动的 ✅ 数**不可直接比**（§⑤ 会列出被新门淘汰的候选）。"
          "③ **词表准入改在评估窗口内**（窗口内全空叶子出词表）⇒ **同种子抽到的公式串会变**，"
          "`stage_a.evaluated` 与历史轮**不可直接比**。"
          "④ **归档不再按 topk 截断**（Stage A 通过者全入档）⇒ 归档条数、可见候选分布与历史轮"
          "**不可直接比**（旧轮次的 267 条是 `[:topk]` 后的子集）。"
          "⑤ **规范型去重**改变了「谁进组合层」⇒ `stage_b` 的成员与历史轮**不可直接比**；"
          "`pass_icir`/`pass_all` 计数仍是旧口径（可比）。",
          # ★2026-10-06 P2/P3
          "7. ★**2026-10-06 P2/P3 口径变更与历史可比性**："
          "① **生成期禁入「零重叶 × 双序列算子」**（`CORR*/REGBETA20`；判据/阈值在 "
          "`dual_seq_admission`，叶子**由数据判定**）⇒ **同种子抽样的公式串变了**，"
          "`stage_a.evaluated`/候选集合与历史轮**不可逐条比**（修复的正是「白烧预算」的分布）。"
          "② `low_coverage` 淘汰改为**可归因**：`reject_examples[].leaf_coverage`（式中每个叶子的"
          "分年最低覆盖）+ `coverage_attribution`（★区分「**数据缺口**」与「**算子坍塌**」两条"
          "完全不同的修法）+ `culprit_ops` + **`zero_var_window_share`**（零方差窗口占比 = "
          "覆盖率坍塌的直接度量）。"
          "③ 归档新增 `vocabulary.data_quality`（死列 / 零重字段 / **事件零掩码区间** / 等价通道）"
          "与 `vocabulary.operator_caveats`（`JUMP`：**覆盖率不可作为其质量信号**）。"
          "④ 每条候选 `step2` 与 `step5.significance` **并列** `t`/`t_hac`/`n_eff`/`neff_ratio`，"
          "并逐条标注 `gate_basis_kind`（旧 `t` / `t_hac`）。"
          "★**因子值、词表、门槛一个都没改**（除生成期准入）；未改 `seat_retail_to_amt`/`lhb_on` 等"
          "字段的装载（停用会让 extras 清单变化 ⇒ 与历史轮 `vocabulary.extras` 不可比）。", "",
          f"（生成：`factors/factory/pipeline.py`；JSON={rep.get('artifacts', {}).get('json', '')}）"]
    return "\n".join(L)


def holdout_of(rep: dict) -> str:
    return str(rep["window"]["holdout_year"])
