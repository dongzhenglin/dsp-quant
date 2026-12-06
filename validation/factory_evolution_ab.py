# -*- coding: utf-8 -*-
r"""validation/factory_evolution_ab.py — ★R709 因子工厂升级的**同预算 A/B 对照**（研究脚本，非断言守卫）

## 它回答什么（只回答这三件事，别拿它当"因子赚钱"的证据）

1. **多样性坍塌监控是否真的在起作用**：同一 seed、同一预算下，
   `diversity.enabled=off`（旧行为：纯奖励精英选择）vs `on`（同族配额 + 坍塌注入）
   —— 精英的**两两平均 |截面相关|**、**有效独立方向数（stable rank）**、**唯一 canonical 占比**怎么变？
2. **多目标（多期限）是否真的改变候选画像**：`multitask.enabled=off` vs `on`，
   候选中"三个期限同向且都有效"的比例、最差期限 ICIR 的分布怎么变？
3. **代价是多少**：壁钟时间、评估条数、合法性/过闸比例有没有被拖坏。

## 铁律（与 `docs/因子工厂_AlphaGPT_20261004.md` 一致）

* **单 seed、小池（默认 40 只）、小预算** ⇒ 只能看**机制是否生效**与**方向性**，
  **不能**用来宣称"因子变好了"（那要 Stage B 组合层 + 九步门槛 + 多轮同预算对照，见文档 §4.11）。
* 两臂**共用同一份面板/特征/前瞻收益**（只加载一次）⇒ 差异来自搜索配置，不来自数据。
* 逐臂独立 `rng`（同 seed）⇒ 初始种群相同，差异来自"这一代之后怎么选/怎么注入"。

## 用法

    .venv\Scripts\python.exe -X utf8 validation\factory_evolution_ab.py --stocks 40 --population 40 --generations 3
    # 产物：output/factor_factory/ab_evolution_<ts>/ab.json + ab.md
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import numpy as np

import factors.factory.diversity as D
from factors.factory import generator as gen
from factors.factory.features import build_features
from factors.factory.panel import (build_anchors, forward_returns, load_panel, rank)
from factors.factory.vocab import load_vocab

__all__ = ["main", "run_arm"]

OUT = BASE / "output" / "factor_factory"


def _gates(v, ok):
    """Stage A 三道门的**只读**汇总（不写回候选；与 pipeline._stage_a_gates 同式）"""
    g = v.gates
    n_icir = sum(1 for c in ok if c.get("icir") is not None
                 and abs(float(c["icir"])) > float(g["icir_gate"]) and not c.get("year_flip"))
    n_dedup = sum(1 for c in ok if c.get("max_abs_corr") is not None
                  and abs(float(c["max_abs_corr"])) <= float(g["dedup_gate"]))
    n_all = sum(1 for c in ok if c.get("icir") is not None
                and abs(float(c["icir"])) > float(g["icir_gate"]) and not c.get("year_flip")
                and c.get("max_abs_corr") is not None
                and abs(float(c["max_abs_corr"])) <= float(g["dedup_gate"])
                and not c.get("degenerate"))
    return {"n_icir": n_icir, "n_dedup": n_dedup, "n_stage_a": n_all}


def _elite_profile(ok, k, feats, fwd, cfg_div):
    """**事后**给任一臂算同一套精英画像（off 臂不跑 assess，这里统一算 ⇒ 可比）"""
    top = ok[:k]
    if not top:
        return {"n": 0}
    mats = D.elite_mats([c["tokens"] for c in top], feats, fwd)
    if len(mats) < 2:
        return {"n": len(mats), "note": "可用信号 <2 条"}
    return D.assess(mats, [c["tokens"] for c in top][:len(mats)],
                    canonical_ids=[c.get("canonical_id") for c in top][:len(mats)],
                    cfg=cfg_div)


def _mt_profile(ok):
    """多期限画像：有 horizon_icir 的候选里，"三期限同向 + 都有效"的占比"""
    hs = [c for c in ok if c.get("horizon_icir")]
    if not hs:
        return {"n": 0}
    n_all_same = 0
    mins, means = [], []
    for c in hs:
        vals = {h: r for h, r in c["horizon_icir"].items() if r.get("icir_aligned") is not None}
        if not vals:
            continue
        signs = [1 if r["icir_aligned"] > 0 else -1 for r in vals.values()]
        if len(set(signs)) == 1 and all(abs(r["icir"]) > 0.1 for r in vals.values()):
            n_all_same += 1
        mins.append(min(abs(r["icir"]) for r in vals.values()))
        means.append(float(np.mean([abs(r["icir"]) for r in vals.values()])))
    return {"n": len(hs), "n_all_same_sign": n_all_same,
            "all_same_share": round(n_all_same / len(hs), 4) if hs else None,
            "min_abs_icir_median": round(float(np.median(mins)), 4) if mins else None,
            "mean_abs_icir_median": round(float(np.median(means)), 4) if means else None}


def _pool_profile(hist_elites, feats, fwd, cfg_div):
    """**运行内真实精英池**的多样性（来自 history.elite_tokens）—— 这才是"同族配额/注入"的作用对象

    ★ 与 `_elite_profile`（事后 top-k by reward）的区别：配额改的是**繁殖用的精英池**，
      不改最终排行榜；只测排行榜会得出"配额没效果"的错误结论（2026-11-28 实测）。
    """
    if not hist_elites:
        return {"n": 0, "note": "history 里无 elite_tokens（旧归档）"}
    mats = D.elite_mats(hist_elites, feats, fwd)
    if len(mats) < 2:
        return {"n": len(mats), "note": "可用信号 <2 条"}
    return D.assess(mats, hist_elites[:len(mats)], cfg=cfg_div)


def run_arm(name, v, feats, fwd, anchors, fwd_ranks, div_cfg, mt_cfg, logger=None,
            measure_horizons=False):
    """跑一臂。

    `measure_horizons=True` 且 `mt_cfg.enabled=False` ⇒ **只测不奖**：
    把多期限 ICIR 算进候选记录（`horizon_icir`），但 `reward_mt` 不加进 reward
    （`stage_a_reward` 只在 `multitask.enabled` 为真时才加，见守卫 A9）。
    ★这是多目标臂的**对照组**：没有它，"三期限同向占比"无从比较。
    """
    t0 = time.time()
    vv = copy.copy(v)
    vv.search = dict(v.search)
    vv.search["diversity"] = dict(div_cfg)
    use_ranks = fwd_ranks if ((mt_cfg or {}).get("enabled") or measure_horizons) else None
    res = gen.evolve(vv, feats, fwd, anchors, logger=logger,
                     fwd_ranks=use_ranks,
                     mt=(mt_cfg if (mt_cfg or {}).get("enabled") else None))
    ok = [c for c in res["candidates"] if c.get("ok")]
    k = int((div_cfg or {}).get("top_k", 12))
    prof = _elite_profile(ok, k, feats, fwd, div_cfg)
    last_elites = (res["history"][-1].get("elite_tokens") if res["history"] else None) or []
    pool_prof = _pool_profile(last_elites, feats, fwd, div_cfg)
    inj = [tuple(t) for h in res["history"] for t in (h.get("injected_tokens") or [])]
    survived = [t for t in inj if t in {tuple(c["tokens"]) for c in ok}]
    return {"arm": name, "elapsed_s": round(time.time() - t0, 1),
            "evaluated": res["evaluated"], "n_valid": len(ok),
            "best_reward": round(float(ok[0]["reward_a"]), 4) if ok else None,
            "mean_reward": round(float(np.mean([c["reward_a"] for c in ok])), 4) if ok else None,
            "gates": _gates(v, ok), "history": res["history"],
            "diversity_block": res.get("diversity"),
            "elite_pool_last": {kk: pool_prof.get(kk) for kk in
                                ("n", "stable_rank", "collapse", "reasons", "signal_corr",
                                 "token", "note")},
            "injected": {"n": len(inj), "survived": len(survived),
                         "survive_rate": round(len(survived) / len(inj), 3) if inj else None},
            "elite_profile": {kk: prof.get(kk) for kk in
                              ("n", "stable_rank", "collapse", "reasons", "signal_corr", "token")},
            "multitask_profile": _mt_profile(ok),
            "candidates": [{"tokens": c["tokens"], "readable": c["readable"],
                            "icir": c.get("icir"), "max_abs_corr": c.get("max_abs_corr"),
                            "canonical_id": c.get("canonical_id"),
                            "horizon_icir": c.get("horizon_icir")} for c in ok[:20]]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="因子工厂升级同预算 A/B（★R709）")
    ap.add_argument("--stocks", type=int, default=40)
    ap.add_argument("--population", type=int, default=40)
    ap.add_argument("--generations", type=int, default=3)
    ap.add_argument("--seed", type=int, default=20261128)
    ap.add_argument("--seeds", nargs="+", type=int, default=None,
                    help="多 seed（每个 seed 各跑全部臂 ⇒ 看方向是否稳定）；给了就忽略 --seed")
    ap.add_argument("--top-k", type=int, default=12, help="精英画像条数")
    ap.add_argument("--end", default="")
    ap.add_argument("--no-extras", action="store_true",
                    help="不装载扩展数据域（并发数据任务下扩展域装载可能 >5 分钟；关掉则词表收缩到 OHLCV+换手）")
    args = ap.parse_args(argv)

    v = load_vocab()
    v = copy.copy(v)
    v.search = dict(v.search)
    v.search.update(population=args.population, generations=args.generations, seed=args.seed)
    div_base = D.resolve((v.search.get("diversity") or {}))
    div_base["top_k"] = max(2, args.top_k)
    mt_base = dict(v.search.get("multitask") or {})
    # multitask 配置在**顶层** YAML（不在 search 里）⇒ 这里直接给缺省 + 覆盖
    mt_base.setdefault("enabled", True)
    mt_base.setdefault("horizons", [5, 20, 60])
    mt_base.setdefault("weight", 0.5)
    mt_base.setdefault("consistency_share", 0.5)

    print(f"[1] 装载面板 stocks={args.stocks} …", flush=True)
    panel = load_panel(stocks=args.stocks, end=args.end or None,
                       extras=(() if args.no_extras else (getattr(v, "extras", ()) or None)),
                       pool_mode=str(v.domain.get("pool_mode") or "circ_mv"),
                       pool_args=(v.domain.get("pool_modes") or {}).get(
                           str(v.domain.get("pool_mode") or "circ_mv")) or {})
    meta = panel["__meta__"]
    print(f"    面板 {meta['n_days']} 交易日 × {len(meta['codes'])} 只（{meta['start']} ~ {meta['end']}）",
          flush=True)

    feats, failed = build_features(panel, sorted(v.features))
    v.features = {k: v.features[k] for k in feats if k in v.features}
    v.feature_names = frozenset(v.features)
    print(f"    可用特征 {len(feats)}（失败 {len(failed)}）", flush=True)

    anchors = build_anchors(panel, v.anchors)
    horizon = int(v.domain["ic_horizon"])
    fwd_all = forward_returns(panel, horizon)
    idx = list(panel["close"].index)
    warm = min(260, max(0, len(idx) - 120))
    win = idx[warm:]
    fwd = fwd_all.loc[win]
    fwd_ranks = {str(h): rank(forward_returns(panel, h).loc[win])
                 for h in (5, 20, 60)}
    print(f"    评估窗口 {win[0]} ~ {win[-1]}（{len(win)} 日）；前瞻收益 rank {list(fwd_ranks)}",
          flush=True)

    # ★注意：配置缺省是**监控开、干预关**（inject_n=0 / elite_dedup=false），
    #   所以"干预臂"必须显式把两个干预打开，否则测的仍是 baseline 轨迹。
    div_on = {**div_base, "enabled": True, "inject_n": 4, "elite_dedup": True}
    arms = [
        ("baseline", {**div_base, "enabled": False}, {**mt_base, "enabled": False}, False),
        ("diversity_intervene", div_on, {**mt_base, "enabled": False}, False),
        ("mt_measure_only", {**div_base, "enabled": False}, {**mt_base, "enabled": False}, True),
        ("multitask_on", {**div_base, "enabled": False}, {**mt_base, "enabled": True}, False),
    ]
    seeds = args.seeds or [args.seed]
    results = []
    for sd in seeds:
        v.search["seed"] = int(sd)
        for nm, dc, mc, measure in arms:
            label = f"s{sd}:{nm}"
            print(f"[2] 臂 {label}：diversity={dc['enabled']} multitask={mc['enabled']}"
                  f"{'（只测不奖）' if measure else ''}", flush=True)
            r = run_arm(nm, v, feats, fwd, anchors, fwd_ranks, dc, mc,
                        logger=lambda m: print("    " + str(m), flush=True),
                        measure_horizons=measure)
            r["seed"] = sd
            r["arm_full"] = label
            results.append(r)
        pp = r["elite_pool_last"] or {}
        ij = r["injected"] or {}
        print(f"    → {r['elapsed_s']}s｜valid {r['n_valid']}/{r['evaluated']}｜"
              f"best {r['best_reward']}｜精英池 stable_rank {pp.get('stable_rank')}｜"
              f"两两|相关| {(pp.get('signal_corr') or {}).get('mean_abs')}｜"
              f"唯一占比 {(pp.get('token') or {}).get('unique_ratio')}｜"
              f"注入/存活 {ij.get('n')}/{ij.get('survived')}", flush=True)

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    d = OUT / f"ab_evolution_{ts}"
    d.mkdir(parents=True, exist_ok=True)

    def _row(r):
        pp = r["elite_pool_last"] or {}
        sc = (pp.get("signal_corr") or {}).get("mean_abs")
        td = (pp.get("token") or {}).get("unique_ratio")
        ij = r["injected"] or {}
        return (f"| {r['arm_full']} | {r['elapsed_s']} | {r['n_valid']}/{r['evaluated']} | "
                f"{r['best_reward']} | {r['gates']['n_stage_a']} | {pp.get('stable_rank')} | "
                f"{sc} | {td} | {pp.get('collapse')} | {ij.get('n', 0)}/{ij.get('survived', 0)} |")

    # 每 seed 的对照 delta（diversity_intervene − baseline；multitask_on − mt_measure_only）
    deltas = []
    for sd in seeds:
        g = {r["arm"]: r for r in results if r["seed"] == sd}
        if "baseline" in g and "diversity_intervene" in g:
            a, b = g["baseline"], g["diversity_intervene"]
            sa = (a["elite_pool_last"].get("signal_corr") or {}).get("mean_abs")
            sb = (b["elite_pool_last"].get("signal_corr") or {}).get("mean_abs")
            deltas.append({"seed": sd, "pair": "diversity_intervene − baseline",
                           "stable_rank": [a["elite_pool_last"].get("stable_rank"),
                                           b["elite_pool_last"].get("stable_rank")],
                           "corr": [sa, sb],
                           "best_reward": [a["best_reward"], b["best_reward"]]})
        if "mt_measure_only" in g and "multitask_on" in g:
            a, b = g["mt_measure_only"], g["multitask_on"]
            deltas.append({"seed": sd, "pair": "multitask_on − mt_measure_only",
                           "same_share": [a["multitask_profile"].get("all_same_share"),
                                          b["multitask_profile"].get("all_same_share")],
                           "min_abs_icir": [a["multitask_profile"].get("min_abs_icir_median"),
                                            b["multitask_profile"].get("min_abs_icir_median")]})

    doc = {"generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "config": {"stocks": args.stocks, "population": args.population,
                      "generations": args.generations, "seeds": seeds,
                      "top_k": args.top_k, "ic_horizon": horizon,
                      "n_features": len(feats), "pool": meta.get("pool"),
                      "no_extras": bool(args.no_extras),
                      "window": [str(win[0])[:10], str(win[-1])[:10]]},
           "arms": results, "deltas": deltas,
           "caveats": ["小池/小预算/2 seed ⇒ 只看机制与方向，不构成盈利能力证据",
                       "同一 seed 的各臂**共用初始种群**（同 rng）⇒ 差异来自搜索配置，不是抽样",
                       "★`best reward` 不可跨 multitask 开关比较（打开 mt 后 reward 定义变了）；"
                       "要比就看 Stage A 过闸数与候选画像",
                       "注入的候选是**对上一代精英**算正交；下一代精英可能变 ⇒ 存活率才是它的效果指标"]}
    (d / "ab.json").write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")

    lines = ["# 因子工厂升级 A/B（R709）", "",
             f"- 时间：{doc['generated_at']}",
             f"- 配置：stocks={args.stocks} population={args.population} "
             f"generations={args.generations} seeds={seeds} top_k={args.top_k}",
             f"- 窗口：{doc['config']['window'][0]} ~ {doc['config']['window'][1]}"
             f"（{len(win)} 交易日）；池 {meta.get('pool')}；可用叶子 {len(feats)}"
             f"{'（★--no-extras：未含扩展赛道）' if args.no_extras else ''}",
             "", "## 一、运行内**真实精英池**（最后一代；配额/注入的作用对象）", "",
             "| 臂 | 壁钟 s | 合法 | best reward | Stage A 过闸 | 精英池 stable_rank "
             "| 精英池两两\\|相关\\| | 唯一占比 | 坍塌 | 注入/存活 |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    lines += [_row(r) for r in results]
    lines += ["", "## 二、对照 delta（逐 seed）", "",
              "| seed | 对照 | 指标 | 旧 | 新 |", "|---|---|---|---|---|"]
    for x in deltas:
        if "stable_rank" in x:
            lines.append(f"| {x['seed']} | {x['pair']} | 精英池 stable_rank | "
                         f"{x['stable_rank'][0]} | {x['stable_rank'][1]} |")
            lines.append(f"| {x['seed']} | {x['pair']} | 精英池两两\\|相关\\| | "
                         f"{x['corr'][0]} | {x['corr'][1]} |")
            lines.append(f"| {x['seed']} | {x['pair']} | best reward | "
                         f"{x['best_reward'][0]} | {x['best_reward'][1]} |")
        else:
            lines.append(f"| {x['seed']} | {x['pair']} | 三期限同向占比 | "
                         f"{x['same_share'][0]} | {x['same_share'][1]} |")
            lines.append(f"| {x['seed']} | {x['pair']} | 最差期限\\|ICIR\\|中位 | "
                         f"{x['min_abs_icir'][0]} | {x['min_abs_icir'][1]} |")
    lines += ["", "## 三、多目标（多期限）画像", "",
              "| 臂 | 有 horizon 的候选 | 三期限同向且\\|ICIR\\|>0.1 占比 | 最差期限\\|ICIR\\|中位 "
              "| 各期限平均\\|ICIR\\|中位 |",
              "|---|---|---|---|---|"]
    for r in results:
        mp = r["multitask_profile"] or {}
        lines.append(f"| {r['arm_full']} | {mp.get('n', 0)} | {mp.get('all_same_share')} | "
                     f"{mp.get('min_abs_icir_median')} | {mp.get('mean_abs_icir_median')} |")
    lines += ["", "## 四、逐代精英池（diversity_intervene 臂）", ""]
    for r in results:
        if r["arm"] != "diversity_intervene":
            continue
        lines.append(f"### seed {r['seed']}")
        for h in r["history"]:
            dv = h.get("diversity") or {}
            lines.append(f"- 第{h['gen']}代：stable_rank {dv.get('stable_rank')}、"
                         f"两两|相关| {(dv.get('signal_corr') or {}).get('mean_abs')}、"
                         f"唯一占比 {(dv.get('token') or {}).get('unique_ratio')}、"
                         f"坍塌 {dv.get('collapse')}、注入 {dv.get('injected')}")
    (d / "ab.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\n[3] 产物：{d / 'ab.json'}\n    报告：{d / 'ab.md'}")
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                                 # noqa: BLE001
        pass
    sys.exit(main())
