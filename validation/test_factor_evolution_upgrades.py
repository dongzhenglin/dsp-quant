# -*- coding: utf-8 -*-
"""validation/test_factor_evolution_upgrades.py — ★R709（2026-11-28）因子工厂四项升级的守卫

覆盖（对照 `docs/借鉴_AlphaGPT_20261128.md` 的 P1~P4）

  A 组（单元 + 反证）
    A1  stable rank 口径（恒等/秩1/零矩阵/单列）
    A2  信号两两相关（同一条=1.0、独立≈0）
    A3  token 结构多样性（同族 → unique_ratio 低）
    A4  assess：同族精英必判坍塌；正交精英必不判；**反证**（改阈值即翻转）
    A5  assess 样本不足不报警（min_n）
    A6  pick_orthogonal：与精英同一条必被拒；不足不硬凑
    A7  advantage 是单调变换 ⇒ **同代排序不变**（诚实条款，不是"提升选择"）
    A8  select_elites 同族配额（同族只留一条 + 不足回填）
    A9  multitask **默认关闭 ⇒ reward 逐字不变**（历史可复现）
    A10 multitask：某期限反向 ⇒ 罚分；都同向 ⇒ 加分（方向敏感性）
    A11 multitask 硬门槛：任一期限 |ICIR| 不达标 ⇒ gate 不过
    A12 ★classify 与 vm.validate **判定一致**（随机 3000 条对拍；防"同一判据两份实现"）
    A13 classify 能区分四类错因（unknown / underflow / overflow / length）
    A14 retry_prompt 含逐条错因；merge_rounds 跨轮去重
  B 组（接线 / 端到端，合成面板，不碰生产库）
    B1 evolve 开启 diversity ⇒ history 每代有 diversity 体检 + 汇总块
    B2 evolve 关闭 diversity ⇒ 不做体检、不注入（回退旧行为）
    B3 evolve 开 multitask ⇒ 候选带 horizon_icir（配置的每个期限都在）
    B4 静态接线：pipeline 写 rep["engine"]["diversity"] / rep["multitask"]；cli 有 --diversity/--multitask/llm-loop
  C 组（配置 / 登记）
    C1 config/factor_factory.yaml 与 .example 都含 search.diversity 且键集一致
    C2 multitask 在 yaml/.example 都默认 enabled: false（历史口径不变）
    C3 本文件已登记进 validation/README.md；文档已登记进 docs/README.md

用法：.venv\\Scripts\\python.exe -B -X utf8 validation\\test_factor_evolution_upgrades.py
"""
import random
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import numpy as np
import pandas as pd
import yaml

import factors.factory.diversity as D
import factors.factory.generator as G
import factors.factory.llm_loop as L
import factors.factory.multitask as M
from factors.factory.features import build_features
from factors.factory.ops import OP_REGISTRY
from factors.factory.panel import rank
from factors.factory.reward import evaluate_candidate, stage_a_reward
from factors.factory.selftest import synth_panel
from factors.factory.vm import sample, validate

PASS, FAIL = [], []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))


class Stub:
    """最小词表/配置桩（避免加载真配置的 60 特征 × 全量面板；语义与真 Vocab 同）"""

    def __init__(self, feats, ops, diversity=None, gates=None):
        self.features = {k: {"cn": k, "family": "x"} for k in feats}
        self.feature_names = frozenset(feats)
        self.ops = ops
        self.domain = {"topn": 5, "rebalance": 5, "ic_horizon": 5, "holdout_year": "2026"}
        self.search = {"population": 12, "generations": 2, "max_len": 7, "elite_frac": 0.25,
                       "crossover_rate": 0.3, "leaf_bias": 0.6, "seed": 7,
                       "diversity": (diversity if diversity is not None else
                                     {"enabled": True, "top_k": 6, "inject_n": 2,
                                      "signal_corr_max": 0.8, "stable_rank_min": 3.0,
                                      "unique_ratio_min": 0.6, "min_n": 3,
                                      "inject_ortho_max": 0.3, "nan_fill": 0.5,
                                      "elite_dedup": True, "elite_jaccard_max": 0.8})}
        self.gates = {"min_coverage": 0.0, "icir_gate": 0.001, "dedup_gate": 0.95,
                      "ortho_gate": 0.3, "excess_gate": 0.003, "excess_gate_pp": 0.3,
                      "keep_gate": 0.7, "worst_year_floor_pp": 0.0, "hac_lag": 5}
        self.anchors = ("reversal", "lowvol")
        if gates:
            self.gates.update(gates)


def _panel(n_stocks=40, n_days=260, seed=11):
    return synth_panel(n_days=n_days, n_stocks=n_stocks, seed=seed)


def _feats(panel, names):
    mats, _ = build_features(panel, names)
    return mats


def main():
    print("== 因子工厂四项升级守卫（R709） ==")

    # ---------------- A 组 ----------------
    ident = np.eye(4)
    rank1 = np.ones((6, 4))
    check("A1 stable rank 口径（恒等=4 / 秩1=1 / 零=0 / 单列=1）",
           abs(D.stable_rank(ident) - 4.0) < 1e-9 and abs(D.stable_rank(rank1) - 1.0) < 1e-9
           and D.stable_rank(np.zeros((5, 3))) == 0.0 and abs(D.stable_rank(np.ones((5, 1))) - 1.0) < 1e-9,
           f"ident={D.stable_rank(ident)} rank1={D.stable_rank(rank1)} "
           f"zero={D.stable_rank(np.zeros((5,3)))}")

    rng = np.random.default_rng(0)
    idx = pd.date_range("2022-01-03", periods=40, freq="B")
    cols = [f"S{i}" for i in range(30)]
    a = pd.DataFrame(rng.normal(size=(40, 30)), index=idx, columns=cols)
    b = pd.DataFrame(rng.normal(size=(40, 30)), index=idx, columns=cols)
    sc_same = D.signal_corr([rank(a), rank(a)])
    sc_ind = D.signal_corr([rank(a), rank(b)])
    check("A2 信号两两相关（同一条=1.0 / 独立≈0）",
           abs(sc_same["mean_abs"] - 1.0) < 1e-6 and sc_ind["mean_abs"] < 0.2,
           f"same={sc_same['mean_abs']} indep={sc_ind['mean_abs']}")

    td = D.token_diversity([["ret1", "MA20", "SUB"]] * 4, canonical_ids=["x"] * 4)
    check("A3 token 结构多样性（同族 ⇒ unique_ratio=0.25、Jaccard=1.0）",
           td["unique_ratio"] == 0.25 and td["jaccard_mean"] == 1.0,
           f"unique={td['unique_ratio']} jac={td['jaccard_mean']}")

    same_mats = [a.copy() for _ in range(4)]
    diff_mats = [a, b,
                 pd.DataFrame(rng.normal(size=(40, 30)), index=idx, columns=cols),
                 pd.DataFrame(rng.normal(size=(40, 30)), index=idx, columns=cols)]
    # ★合成数据只有 40 行 ⇒ 有限样本下 4 条独立列 stable rank 约 2.3（真实数据 383k 行时才趋于 4.0），
    #   所以这里把 stable_rank_min 设成 2.0：本组要验的是**判据逻辑**，不是有限样本偏差。
    _cfg = {"signal_corr_max": 0.8, "stable_rank_min": 2.0, "unique_ratio_min": 0.6, "min_n": 3}
    dv_same = D.assess(same_mats, [["x"]] * 4, canonical_ids=["c1"] * 4, cfg=_cfg)
    dv_diff = D.assess(diff_mats, [["x", "ADD"], ["y", "SUB"], ["z", "MUL"], ["w", "DIV"]],
                       canonical_ids=["c1", "c2", "c3", "c4"], cfg=_cfg)
    # 反证：把阈值放到"必然通过"⇒ 同族也不再判坍塌（证明判据真的在起作用，不是恒真）
    dv_loose = D.assess(same_mats, [["x"]] * 4, canonical_ids=["c1"] * 4,
                        cfg={"signal_corr_max": 1.5, "stable_rank_min": 0.5,
                             "unique_ratio_min": 0.1, "min_n": 3})
    check("A4 assess 同族必判坍塌 / 正交不判 / 反证（放阈值即翻转）",
           dv_same["collapse"] and not dv_diff["collapse"] and not dv_loose["collapse"],
           f"same={dv_same['collapse']}{dv_same['reasons'][:1]} diff={dv_diff['collapse']} "
           f"loose={dv_loose['collapse']}")

    dv_short = D.assess(same_mats[:2], [["x"], ["x"]], cfg={"min_n": 3})
    check("A5 assess 样本不足不报警（min_n=3）",
           (not dv_short["collapse"]) and "min_n" in str(dv_short.get("note")),
           f"note={dv_short.get('note')}")

    feats = {"ret1": a, "ret5": a * 2, "lowvol20": b}
    fwd_dummy = pd.DataFrame(1.0, index=a.index, columns=a.columns)
    base_ranks = [rank(a)]
    take_dup, diag_dup = D.pick_orthogonal([["ret1"]], base_ranks, feats, fwd_dummy,
                                           ortho_max=0.3, n=2, ops=OP_REGISTRY)
    take_ind, diag_ind = D.pick_orthogonal([["lowvol20"]], base_ranks, feats, fwd_dummy,
                                           ortho_max=0.3, n=2, ops=OP_REGISTRY)
    check("A6 pick_orthogonal（同一条必拒 / 独立可收 / 不足不硬凑）",
           len(take_dup) == 0 and len(take_ind) == 1 and len(diag_dup) == 1,
           f"dup={len(take_dup)} ind={len(take_ind)} diag={diag_dup}")

    recs = [{"reward_a": r} for r in (0.1, 0.5, 0.9, 0.3)]
    adv = G._advantage(recs)
    order_adv = sorted(recs, key=lambda r: -r["reward_a"])
    normed = [{"reward_a": (r["reward_a"] - adv["mean"]) / adv["std"]} for r in recs]
    order_norm = sorted(normed, key=lambda r: -r["reward_a"])
    expect_best = round((0.9 - adv["mean"]) / adv["std"], 3)
    idx_adv = [recs.index(r) for r in order_adv]
    idx_norm = [normed.index(n) for n in order_norm]
    check("A7 advantage 是单调变换 ⇒ 同代排序不变（诚实条款）",
           [r["reward_a"] for r in order_adv] == sorted([r["reward_a"] for r in recs], reverse=True)
           and idx_adv == idx_norm and abs(adv["best_adv"] - expect_best) < 1e-3,
           f"mean={adv['mean']} std={adv['std']} best_adv={adv['best_adv']} "
           f"expect={expect_best} 排序一致={idx_adv == idx_norm}")

    fam = [{"tokens": ["ret1", "MA20", "SUB"], "reward_a": 0.9, "canonical_id": "c1"},
           {"tokens": ["ret1", "MA20", "SUB", "ADD", "x"], "reward_a": 0.8, "canonical_id": "c1"},
           {"tokens": ["ret5", "MUL"], "reward_a": 0.7, "canonical_id": "c2"},
           {"tokens": ["lowvol20"], "reward_a": 0.6, "canonical_id": "c3"},
           {"tokens": ["ret1", "ABS"], "reward_a": 0.5, "canonical_id": "c4"}]
    elites, info = G.select_elites(fam, 3, jac_max=0.8, dedup=True)
    cids = [e.get("canonical_id") for e in elites]
    check("A8 select_elites 同族配额（同 canonical 只留一条 + 回填）",
           len(elites) == 3 and len(set(cids)) == 3 and info["mode"] == "same_family_quota",
           f"elites={cids} info={info}")

    m_on = {"multitask": {"enabled": True, "reward_mt": 0.4}}
    m_off = {"multitask": {"enabled": False, "reward_mt": 0.4}}
    base = {"ok": True, "icir": 0.5, "t": 3.0, "max_abs_corr": 0.1, "degenerate": False}
    r_off = stage_a_reward({**base, **m_off}, {"dedup_gate": 0.5})
    r_none = stage_a_reward(dict(base), {"dedup_gate": 0.5})
    check("A9 multitask 默认关闭 ⇒ reward 逐字不变（历史可复现）",
           abs(r_off - r_none) < 1e-12 and abs(stage_a_reward({**base, **m_on}, {"dedup_gate": 0.5})
                                               - r_none - 0.4) < 1e-9,
           f"off={r_off:.4f} none={r_none:.4f}")

    cfg_mt = {"enabled": True, "horizons": [5, 20], "weight": 0.5, "consistency_share": 1.0}
    h_bad = {"5": {"icir": 0.4, "icir_aligned": -0.4}, "20": {"icir": 0.4, "icir_aligned": 0.4}}
    h_good = {"5": {"icir": 0.4, "icir_aligned": 0.4}, "20": {"icir": 0.4, "icir_aligned": 0.4}}
    s_bad, s_good = M.score(h_bad, cfg_mt), M.score(h_good, cfg_mt)
    check("A10 multitask 方向敏感性（某期限反向 ⇒ 罚分）",
           s_bad["reward_mt"] < s_good["reward_mt"] - 0.2 and s_good["reward_mt"] > 0,
           f"bad={s_bad['reward_mt']} good={s_good['reward_mt']}")

    ok_gate, _ = M.gate_ok(h_good, {**cfg_mt, "min_horizon_icir_gate": 0.3})
    bad_gate, why = M.gate_ok({"5": {"icir": 0.1, "icir_aligned": 0.1},
                               "20": {"icir": 0.4, "icir_aligned": 0.4}},
                              {**cfg_mt, "min_horizon_icir_gate": 0.3})
    check("A11 multitask 硬门槛（任一期限不达标即不过）",
           ok_gate and not bad_gate and "期限 ICIR" in (why or ""), f"why={why}")

    # A12 ★判定一致性对拍（防同一判据两份实现）
    panel = _panel()
    mats = _feats(panel, ["ret1", "ret5", "ret20", "lowvol20", "turn1", "turn_ma20",
                          "hl_range", "bias20"])
    fs = frozenset(mats)
    rng2 = random.Random(20261128)
    bad_list = [["ret1", "NO_SUCH"], ["ADD", "ADD"], ["ret1", "ret1", "ADD"],
                ["SUB", "ret1"], ["ret1"] * 12, [], ["ret1", "MA20"]]
    forms = []
    for _ in range(3000):
        t = sample(rng2, fs, OP_REGISTRY, max_len=7, leaf_bias=0.55)
        if t:
            forms.append(t)
    forms += bad_list
    mism = [t for t in forms
            if L.classify(t, fs, OP_REGISTRY)["ok"] != validate(t, fs, OP_REGISTRY)]
    check("A12 classify 与 vm.validate 判定一致（3007 条对拍）",
           not mism, f"不一致 {len(mism)} 条：{mism[:3]}")

    k_unk = L.classify(["ret1", "NO_SUCH"], fs, OP_REGISTRY)["kind"]
    k_und = L.classify(["SUB", "ret1"], fs, OP_REGISTRY)["kind"]
    k_ovf = L.classify(["ret1", "ret5"], fs, OP_REGISTRY)["kind"]
    k_len = L.classify(["ret1"] * 12, fs, OP_REGISTRY, max_len=8)["kind"]
    check("A13 classify 四类错因可区分",
           (k_unk, k_und, k_ovf, k_len) == ("unknown_token", "arity_underflow",
                                            "arity_overflow", "length"),
           f"{k_unk}/{k_und}/{k_ovf}/{k_len}")

    rep = L.validate_round([{"tokens": ["ret1", "ret5", "SUB"]},
                            {"tokens": ["ret1", "NO_SUCH"]}],
                           Stub(list(fs), OP_REGISTRY))
    prompt = L.retry_prompt(Stub(list(fs), OP_REGISTRY), {"failures": rep["failures"]}, n=5)
    merged = L.merge_rounds([rep, L.validate_round([{"tokens": ["ret1", "ret5", "SUB"]}],
                                                   Stub(list(fs), OP_REGISTRY))])
    check("A14 retry_prompt 含逐条错因 / merge_rounds 跨轮去重",
           "NO_SUCH" in prompt and "unknown_token" in prompt and merged["n"] == 1
           and rep["by_kind"].get("unknown_token") == 1,
           f"merged={merged['n']} by_kind={rep['by_kind']}")

    # ---------------- B 组（端到端，合成面板） ----------------
    close = panel["close"]
    fwd = close.shift(-5) / close - 1.0
    anchors = {"reversal": rank(-close.shift(5) / close),
               "lowvol": rank(-close.pct_change().rolling(10, min_periods=5).std())}
    ops_stub = {k: OP_REGISTRY[k] for k in ("ADD", "SUB", "MUL", "DIV", "NEG", "ABS", "MA20")}
    feats_names = list(mats)

    v_on = Stub(feats_names, ops_stub)
    res_on = G.evolve(v_on, mats, fwd, anchors, logger=None)
    gens = res_on["history"]
    has_dv = all("diversity" in h for h in gens)
    has_elite = all("elite_selection" in h for h in gens)
    check("B1 evolve 开启 diversity ⇒ 每代有体检 + 汇总块",
           has_dv and has_elite and res_on["diversity"]["enabled"]
           and res_on["diversity"]["config"]["top_k"] >= 2,
           f"gens={len(gens)} "
           f"sr={[h.get('diversity', {}).get('stable_rank') for h in gens]} "
           f"inj={res_on['diversity']['injected_total']}")

    v_off = Stub(feats_names, ops_stub, diversity={"enabled": False})
    res_off = G.evolve(v_off, mats, fwd, anchors, logger=None)
    no_dv = all("diversity" not in h for h in res_off["history"])
    check("B2 evolve 关闭 diversity ⇒ 不体检、不注入（回退旧行为）",
           no_dv and res_off["diversity"]["injected_total"] == 0
           and res_off["diversity"]["enabled"] is False,
           f"gens={len(res_off['history'])} inj={res_off['diversity']['injected_total']}")

    fwd_ranks = {"5": rank(close.shift(-5) / close - 1.0),
                 "10": rank(close.shift(-10) / close - 1.0),
                 "20": rank(close.shift(-20) / close - 1.0)}
    v_mt = Stub(feats_names, ops_stub, diversity={"enabled": False})
    mt_cfg = {"enabled": True, "horizons": [5, 10, 20], "weight": 0.5,
              "consistency_share": 0.5}
    res_mt = G.evolve(v_mt, mats, fwd, anchors, logger=None, fwd_ranks=fwd_ranks, mt=mt_cfg)
    with_h = [c for c in res_mt["candidates"]
              if set((c.get("horizon_icir") or {}).keys()) == {"5", "10", "20"}]
    mt_flags = [bool((c.get("multitask") or {}).get("enabled")) for c in res_mt["candidates"]]
    check("B3 evolve 开 multitask ⇒ 候选带 horizon_icir（配置的三个期限都在）",
           len(with_h) == len(res_mt["candidates"]) and all(mt_flags)
           and len(res_mt["candidates"]) > 0,
           f"候选 {len(res_mt['candidates'])} 条带 horizon 的 {len(with_h)} 条")

    pipe_src = (BASE / "factors" / "factory" / "pipeline.py").read_text(encoding="utf-8")
    cli_src = (BASE / "factors" / "factory" / "cli.py").read_text(encoding="utf-8")
    wiring = (('"diversity": res.get("diversity")' in pipe_src.replace("'", '"'))
              and ('"multitask": {"config": _mtc' in pipe_src)
              and ("--diversity" in cli_src) and ("--multitask" in cli_src)
              and ("llm-loop" in cli_src) and ("llm_validation" in pipe_src))
    check("B4 静态接线（归档 diversity/multitask + CLI 开关 + llm-loop 子命令）", wiring,
          f"pipeline={('diversity' in pipe_src)} cli={('--diversity' in cli_src)}")

    # ---------------- C 组（配置 / 登记） ----------------
    y = yaml.safe_load((BASE / "config" / "factor_factory.yaml").read_text(encoding="utf-8"))
    ye = yaml.safe_load((BASE / "config" / "factor_factory.yaml.example")
                        .read_text(encoding="utf-8"))
    dv_keys = set((y.get("search") or {}).get("diversity") or {})
    dve_keys = set((ye.get("search") or {}).get("diversity") or {})
    check("C1 yaml 与 .example 都有 search.diversity 且键集一致",
           bool(dv_keys) and dv_keys == dve_keys
           and {"enabled", "inject_n", "stable_rank_min", "elite_dedup"} <= dv_keys,
           f"yaml={len(dv_keys)} example={len(dve_keys)} 差={sorted(dv_keys ^ dve_keys)}")

    mt_keys = set(y.get("multitask") or {})
    mte_keys = set(ye.get("multitask") or {})
    check("C2 multitask 两份配置都在且**默认关闭**（历史口径不变）",
           bool(mt_keys) and mt_keys == mte_keys
           and (y["multitask"].get("enabled") is False)
           and (ye["multitask"].get("enabled") is False),
           f"yaml.enabled={y.get('multitask', {}).get('enabled')} "
           f"keys={len(mt_keys)}/{len(mte_keys)}")

    vreadme = BASE / "validation" / "README.md"
    docsreadme = BASE / "docs" / "README.md"
    self_reg = vreadme.exists() and "test_factor_evolution_upgrades.py" in \
        vreadme.read_text(encoding="utf-8")
    doc_name = "借鉴_AlphaGPT_20261128.md"
    doc_reg = docsreadme.exists() and doc_name in docsreadme.read_text(encoding="utf-8")
    check("C3 本守卫与文档已登记（validation/README.md + docs/README.md）",
           self_reg and doc_reg, f"guard={self_reg} doc={doc_reg}")

    n = len(PASS) + len(FAIL)
    print(f"\n== {len(PASS)}/{n} PASS ==")
    return 0 if not FAIL else 1


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                                 # noqa: BLE001
        pass
    sys.exit(main())
