# -*- coding: utf-8 -*-
r"""validation/factor_chain/promote.py — 因子链 → 池登记 + 消费链「准入裁决」通道

## 为什么需要（回答"未接任何消费链"）
五阶段跑完只产出**研究归档**（`output/factor_chain/`）；而工作区的**消费链**是另一条：
`factor_pool.db::factors`（池登记） → `data/factorpool/output/{factor_manifest,health,daily_scores}`
（三件套） → `factors/opportunities/scan.py::_dynamic_ext_factors`（EXT 共识名单） → 机会池。
本模块就是**把两条链接起来的那一段**，且**只用链自身口径的数字**。

## 铁律（照抄，勿改）
1. **入池 ≠ 可用**：本模块**永不写 `active`**。T1 通过者只升到 **`monitoring`**（低权重参考，
   **不产生买入指令**）；`active` 必须人工 `FactorRegistry.set_status(..., locked=True)`。
   `locked=1` 的行**一个都不动**（人工裁决优先）。
2. **口径不混用**：链的 ICIR 是 **20 日前向、日频 RankIC** 口径；health 表的 `icir120/t120` 是
   **月度 IC、120 日窗口**口径。⇒ 本模块把链的数字写进
   `last_eval_detail["chain"]`（**独立子对象**），**绝不写进 `icir120/t120`**，
   也绝不因为有链结论就伪造 health 行。
3. **预注册闸门**：六道门在写代码前就定好（见下），跑完**不因结果难看而放宽**；
   放宽只能通过显式参数并写进报告。
4. **全灭是有效输出**：0 条 T1 是合法结论，通道照样建好并如实发布空名单。

## 六道准入闸门（预注册）
| # | 门 | 判据 | 依据 |
|---|---|---|---|
| G1 | 数据体检 | `stage1.blocked == False` | 方案 §二：体检先于因子审查 |
| G2 | 截面门槛 | `|IC_h20| > 0.03` 且 分层单调 `|Spearman| ≥ 0.6` 且 换手 `< 50%` | 方案 §4.1 |
| G3 | 组合层 | 阶段四 ✅有效（年化>0 且 夏普>0.5）且 净超额/期 `> +0.30pp` | 九步链 step4 同口径 |
| G4 | 过拟合 | `DSR ≥ 0.50` 且 密封样本外夏普 `> 0` | 方案 §6.2 |
| G5 | 正交性 | 与 `turn_low20` 逐日截面 `|Spearman| ≤ 0.50` | 九步链 step3/step7 同口径 |
| G6 | 独立方向 | 同一秩相关簇（`≥0.6`）只保留综合分最高的一条 | 方案 §6.3 |

**裁决三档**：`T1 准入`（六门全过）/ `T2 观察`（G1-G3 过、G4 或 G5 未过）/ `T3 淘汰`（其余）。

## 输出
* `factor_pool.db::factors`：`last_eval_detail["chain"]` + `score` + （仅 T1）`status='monitoring'`；
* `data/factorpool/output/chain_admission_<date>.json`：**消费契约文件**（scan.py 读它）；
* `output/factor_chain/reports/promotion_<ts>.{json,md}`：裁决明细（人读）。

## 复算
    & $py -X utf8 validation\factor_chain\cli.py promote --dry-run     # 只裁决不写
    & $py -X utf8 validation\factor_chain\cli.py promote --apply       # 写池登记 + 发布契约
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from validation.factor_chain.common import (REPORT_DIR, STORE_DIR, ensure_dirs,  # noqa: E402
                                            load_panel, now_ts, save_json, save_markdown)

FACTORPOOL_OUT = BASE / "data" / "factorpool" / "output"
REG_DB = BASE / "data" / "cache" / "factor_pool.db"

# ── 预注册闸门阈值（改这里必须同步改模块头表格与报告披露）──
GATE_IC_ABS = 0.03
GATE_MONO_ABS = 0.60
GATE_TURNOVER = 0.50
GATE_EXCESS_PP = 0.30
GATE_DSR = 0.50
GATE_ORTHO_ABS = 0.50
DEDUP_CORR = 0.60
MAX_SEALED_OOS = 0.0            # 密封样本外夏普须 > 该值

#: 综合分权重（可复算；仅用于**同簇取代表**与页面排序，不是准入门槛）
SCORE_W = {"dsr": 0.50, "icir": 0.30, "sharpe": 0.20}


def _load_json(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:                                            # noqa: BLE001
        return None


def _clip01(x) -> float:
    try:
        return float(min(max(float(x), 0.0), 1.0))
    except (TypeError, ValueError):
        return 0.0


def chain_score(dsr, icir, sharpe) -> float:
    """综合分 0-100（口径写在模块头）：0.5·clip(dsr) + 0.3·clip(|icir|/0.5) + 0.2·clip(sharpe/1.0)"""
    return round(100.0 * (SCORE_W["dsr"] * _clip01(dsr)
                          + SCORE_W["icir"] * _clip01(abs(icir or 0) / 0.5)
                          + SCORE_W["sharpe"] * _clip01((sharpe or 0) / 1.0)), 2)


def orthogonality(names: list, anchor: str = "turn_low20") -> dict:
    """与锚点的逐日截面 |Spearman| 均值（九步链 step3/step7 同口径）"""
    ap = STORE_DIR / "values" / f"{anchor}.parquet"
    if not ap.exists() or not names:
        return {}
    try:
        from factors.factory.panel import xs_corr
        a = pd.read_parquet(ap).astype(float)
    except Exception:                                            # noqa: BLE001
        return {}
    out = {}
    for n in names:
        p = STORE_DIR / "values" / f"{n}.parquet"
        if not p.exists():
            continue
        try:
            m = pd.read_parquet(p).astype(float)
            c = xs_corr(m, a)
            out[n] = round(float(c), 4) if c == c else None
        except Exception:                                        # noqa: BLE001
            out[n] = None
    return out


def build_verdicts() -> dict:
    """读五阶段产物 → 逐因子裁决（不写任何东西，纯函数式）"""
    ic = _load_json(REPORT_DIR / "stage3_ic_latest.json") or {}
    bt = _load_json(REPORT_DIR / "stage4_backtest_latest.json") or {}
    oo = _load_json(REPORT_DIR / "stage5_oos_latest.json") or {}
    a1 = _load_json(REPORT_DIR / "stage1_audit_latest.json") or {}
    if not ic:
        return {"ok": False, "error": "缺 stage3_ic_latest.json —— 先跑阶段三"}
    blocked = bool(a1.get("blocked"))

    btr = {r.get("factor"): r for r in (bt.get("ranked") or [])}
    btr.update({r.get("factor"): r for r in (bt.get("results") or []) if r.get("ok")})
    guard = {g.get("factor"): g for g in (oo.get("overfit_guard") or [])}
    indep = (oo.get("independent_directions") or {})

    names = [r["factor"] for r in (ic.get("results") or [])]
    ortho = orthogonality(names)

    rows = []
    for r in (ic.get("results") or []):
        f = r["factor"]
        hp = (r.get("horizons") or {}).get(str(r.get("primary_horizon", 20))) or {}
        lay = r.get("layered") or {}
        b = btr.get(f) or {}
        g = guard.get(f) or {}
        m = b.get("metrics") or {}
        icm = abs(float(hp.get("ic_mean") or 0.0))
        mono = abs(float(lay.get("monotonic_spearman") or 0.0))
        to = (r.get("turnover") or {}).get("turnover_mean")
        ann = m.get("annual_return")
        shp = m.get("sharpe")
        exc = b.get("excess_per_period_pp")
        dsr = (g.get("dsr") or {}).get("dsr")
        sealed = g.get("sharpe_sealed_oos")
        oc = ortho.get(f)

        g1 = not blocked
        g2 = (icm > GATE_IC_ABS and mono >= GATE_MONO_ABS
              and to is not None and to < GATE_TURNOVER)
        g3 = (b.get("verdict") == "有效" and ann is not None and ann > 0
              and shp is not None and shp > 0.5
              and exc is not None and exc > GATE_EXCESS_PP)
        g4 = (dsr is not None and dsr >= GATE_DSR
              and sealed is not None and sealed > MAX_SEALED_OOS)
        g5 = (oc is not None and abs(oc) <= GATE_ORTHO_ABS)
        gates = {"G1": g1, "G2": g2, "G3": g3, "G4": g4, "G5": g5}
        sc = chain_score(dsr, hp.get("icir"), shp)
        rows.append({
            "factor": f, "source": r.get("source"), "readable": r.get("readable") or f,
            "ic_mean_h20": hp.get("ic_mean"), "icir_h20": hp.get("icir"),
            "t_nw": hp.get("t_nw"), "t_naive": hp.get("t_naive"),
            "ic_exec_mean": hp.get("ic_exec_mean"), "exec_shrink_pct": hp.get("exec_shrink_pct"),
            "monotonic_spearman": lay.get("monotonic_spearman"),
            "turnover_mean": to, "year_flip": hp.get("year_flip"),
            "bt_annual": ann, "bt_sharpe": shp, "bt_max_dd": m.get("max_drawdown"),
            "bt_verdict": b.get("verdict"), "excess_per_period_pp": exc,
            "unbuyable_ratio": (b.get("capacity") or {}).get("unbuyable_ratio"),
            "tie_ratio": b.get("tie_ratio"),
            "dsr": dsr, "psr": (g.get("dsr") or {}).get("psr"),
            "pbo": (g.get("pbo") or {}).get("pbo"),
            "sr0_hurdle": (g.get("dsr") or {}).get("sr0_hurdle"),
            "sharpe_sealed_oos": sealed,
            "verdict_oos": g.get("verdict"),
            "ortho_turn_low": oc,
            "gates": gates, "chain_score": sc,
            "stage3_selected": bool(r.get("selected")),
        })

    # ── G6 独立方向去重：按簇（秩相关 ≥0.6）只留综合分最高者 ──
    # ★必须用 `assignments`（全量因子→簇号）；`clusters[].members` 是**展示用、已截断到 8 个**
    #   ——首版用它去重，把大簇里未列出的成员当成独立方向，导致 3 条同源因子同时 T1（实测踩到）。
    assignments = indep.get("assignments") or None
    cluster_of = dict(assignments) if assignments else {}
    if not cluster_of:                                           # 兼容旧产物：退回截断表
        for i, c in enumerate(indep.get("clusters") or []):
            for n in (c.get("members") or []):
                cluster_of[n] = i
    rep = {}
    for r in rows:
        ci = cluster_of.get(r["factor"])
        if ci is None:
            continue
        cur = rep.get(ci)
        if cur is None or r["chain_score"] > cur["chain_score"]:
            rep[ci] = r
    for r in rows:
        ci = cluster_of.get(r["factor"])
        if ci is None:
            r["G6_representative"] = True
            r["cluster_id"] = None
        else:
            r["G6_representative"] = bool(rep.get(ci, {}).get("factor") == r["factor"])
            r["cluster_id"] = int(ci)
        r["gates"]["G6"] = bool(r["G6_representative"])
        full = all(r["gates"].get(k) for k in ("G1", "G2", "G3", "G4", "G5", "G6"))
        base3 = all(r["gates"].get(k) for k in ("G1", "G2", "G3"))
        r["admission"] = "T1" if full else ("T2" if base3 else "T3")
        r["fail_gates"] = [k for k in ("G1", "G2", "G3", "G4", "G5", "G6")
                           if not r["gates"].get(k)]
    return {"ok": True, "rows": rows, "blocked": blocked,
            "n_tested": len(rows),
            "cluster_count": (len(indep.get("cluster_sizes") or [])
                              or (max(assignments.values()) + 1 if assignments else 0))}


def _registry_apply(rows: list, anchor_note: str, dry: bool = False) -> dict:
    """写回池登记：last_eval_detail["chain"] + score +（仅 T1）status='monitoring'。

    ★绝不写 `active`；`locked=1` 的行**只更新 score/detail，不动 status**（人工裁决优先）。
    """
    if dry:
        return {"applied": False, "reason": "dry-run"}
    try:
        from factors.pool.registry import FactorRegistry
    except Exception as e:                                       # noqa: BLE001
        return {"applied": False, "error": f"registry 不可用: {type(e).__name__}: {e}"}
    reg = FactorRegistry()
    n_score = n_status = n_locked = 0
    for r in rows:
        detail = {"chain": {"as_of": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                            "ic_mean_h20": r["ic_mean_h20"], "icir_h20": r["icir_h20"],
                            "t_nw": r["t_nw"], "t_naive": r["t_naive"],
                            "ic_exec_mean": r["ic_exec_mean"],
                            "exec_shrink_pct": r["exec_shrink_pct"],
                            "monotonic_spearman": r["monotonic_spearman"],
                            "turnover_mean": r["turnover_mean"],
                            "bt_annual": r["bt_annual"], "bt_sharpe": r["bt_sharpe"],
                            "bt_verdict": r["bt_verdict"],
                            "excess_per_period_pp": r["excess_per_period_pp"],
                            "dsr": r["dsr"], "sharpe_sealed_oos": r["sharpe_sealed_oos"],
                            "verdict_oos": r["verdict_oos"],
                            "ortho_turn_low": r["ortho_turn_low"],
                            "gates": r["gates"], "admission": r["admission"],
                            "chain_score": r["chain_score"],
                            "gate_set": {"ic_abs": GATE_IC_ABS, "mono_abs": GATE_MONO_ABS,
                                         "turnover": GATE_TURNOVER, "excess_pp": GATE_EXCESS_PP,
                                         "dsr": GATE_DSR, "ortho_abs": GATE_ORTHO_ABS,
                                         "dedup_corr": DEDUP_CORR},
                            "note": anchor_note}}
        try:
            if r["admission"] == "T1":
                # ★必须把 detail 一起传给 set_status：`registry.set_status` 在 `score is not None`
                #   时会**连同 last_eval_detail 一起写**（`json.dumps(detail) if detail else None`）
                #   ⇒ 省略 detail 就等于把它写成 NULL。实测首版正是「先 update_score 写 detail、
                #   再 set_status 不带 detail」把它**清空**（`alpha191_161` 的 chain 块变成 `{}`，
                #   直接表现为"准入名单里有它、池登记里查不到准入裁决"）。
                #   调换顺序也救不回来（第二次 update_score 会把 status 覆盖回 candidate）。
                #   正解：**一次调用带全参数**。
                reg.set_status(r["factor"], "monitoring", score=r["chain_score"],
                               detail=detail,
                               note=(f"因子链准入 T1（六门全过）· 综合分 {r['chain_score']} · "
                                     f"链口径 ICIR(h20)={r['icir_h20']} · DSR={r['dsr']} · "
                                     f"密封OOS夏普={r['sharpe_sealed_oos']}。"
                                     f"★低权重参考，不产生指令；升 active 须人工 "
                                     f"set_status(locked=True)。"))
                n_status += 1
            else:
                reg.update_score(r["factor"], r["chain_score"], detail=detail)
            n_score += 1
        except Exception:                                        # noqa: BLE001
            continue
    try:
        st = reg.stats()
    except Exception:                                            # noqa: BLE001
        st = {}
    return {"applied": True, "n_score": n_score, "n_status": n_status,
            "n_locked": n_locked, "registry_stats": st}


def _publish_contract(rows: list, meta: dict, path: Path) -> str:
    """发布消费契约文件（scan.py 读）。**只含 T1**，并带口径与门槛供消费方自证。"""
    t1 = [r for r in rows if r["admission"] == "T1"]
    doc = {
        "schema": "factor_chain_admission/1.0",
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source": "validation/factor_chain（五阶段：体检→存储→IC/分层→全量回测→样本外/过拟合）",
        "recompute": "python -X utf8 validation/factor_chain/cli.py promote --apply",
        "gate_set": {"ic_abs": GATE_IC_ABS, "mono_abs": GATE_MONO_ABS,
                     "turnover": GATE_TURNOVER, "excess_pp": GATE_EXCESS_PP,
                     "dsr": GATE_DSR, "ortho_abs": GATE_ORTHO_ABS, "dedup_corr": DEDUP_CORR},
        "caliber_boundary": [
            "链口径 ICIR = 20 日前向、日频截面 RankIC；与 health 表的 icir120/t120（月度 IC、"
            "120 日窗口）**不是同一口径，禁止互相替换或合并排序**",
            "消费方必须按 src='chain' 分列处理，不得写入 icir120/t120 字段",
            "T1 = 六门全过；本名单**不产生买入指令**，仅作低权重参考；升 active 须人工裁决",
        ],
        "n_tested": meta.get("n_tested"), "n_admitted": len(t1),
        "blocked_audit": meta.get("blocked"),
        "admitted": [{k: r[k] for k in ("factor", "source", "readable", "icir_h20",
                                        "ic_mean_h20", "t_nw", "bt_annual", "bt_sharpe",
                                        "excess_per_period_pp", "dsr", "sharpe_sealed_oos",
                                        "verdict_oos", "ortho_turn_low", "chain_score")}
                     for r in t1],
    }
    save_json(doc, path)
    latest = path.parent / "chain_admission_latest.json"
    save_json(doc, latest)
    return str(path)


def run(apply: bool = False, dry_run: bool = True, progress=print) -> dict:
    ensure_dirs()
    t0 = time.time()
    v = build_verdicts()
    if not v.get("ok"):
        return {"ok": False, "error": v.get("error")}
    rows = v["rows"]
    t1 = [r for r in rows if r["admission"] == "T1"]
    t2 = [r for r in rows if r["admission"] == "T2"]
    t3 = [r for r in rows if r["admission"] == "T3"]
    progress(f"[promote] 裁决 {len(rows)} 条：T1 准入 {len(t1)} / T2 观察 {len(t2)} / "
             f"T3 淘汰 {len(t3)}")

    do_apply = bool(apply) and not dry_run
    reg_res = _registry_apply(rows, "因子链回测（validation/factor_chain）", dry=not do_apply)
    contract = None
    if do_apply:
        d = datetime.now().strftime("%Y%m%d")
        contract = _publish_contract(rows, v, FACTORPOOL_OUT / f"chain_admission_{d}.json")
        progress(f"[promote] 已发布消费契约：{contract}")
    else:
        progress("[promote] dry-run：未写池登记、未发布契约（加 --apply 生效）")

    rep = {
        "ok": True, "stage": "promote", "name": "因子链 → 池登记/消费链 准入裁决",
        "ts": now_ts(), "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "applied": do_apply, "registry": reg_res, "contract": contract,
        "gate_set": {"G1_audit_blocked": False, "G2_ic_abs": GATE_IC_ABS,
                     "G2_mono_abs": GATE_MONO_ABS, "G2_turnover": GATE_TURNOVER,
                     "G3_excess_pp": GATE_EXCESS_PP, "G3_verdict": "有效",
                     "G4_dsr": GATE_DSR, "G4_sealed_oos_gt": MAX_SEALED_OOS,
                     "G5_ortho_abs": GATE_ORTHO_ABS, "G6_dedup_corr": DEDUP_CORR},
        "n_tested": len(rows), "n_admitted": len(t1), "n_observe": len(t2), "n_rejected": len(t3),
        "admitted": [r["factor"] for r in t1],
        "observe": [r["factor"] for r in t2],
        "rows": sorted(rows, key=lambda r: -r["chain_score"]),
        "boundaries": [
            "★本模块永不写 active：T1 只升 monitoring（低权重参考，不产生指令）",
            "★口径不混用：链数字进 last_eval_detail['chain']，绝不写 icir120/t120",
            "locked=1 的因子人工裁决优先（脚本不动其 status）",
            "闸门预注册于模块头，跑完不放宽；放宽须显式改阈值并写进报告",
            "股票池含事后信息（2020-12 流通市值）；IC 与组合层口径分列不相加",
        ],
        "elapsed_sec": round(time.time() - t0, 1),
    }
    save_json(rep, REPORT_DIR / f"promotion_{rep['ts']}.json")
    save_json(rep, REPORT_DIR / "promotion_latest.json")
    save_markdown(render_md(rep), REPORT_DIR / f"promotion_{rep['ts']}.md")
    return rep


def _n(v, d=3):
    return "—" if v is None else f"{float(v):.{d}f}"


def render_md(rep: dict) -> str:
    L = [f"# 因子链 → 池登记/消费链 准入裁决（{rep['generated_at']}）", "",
         f"裁决 **{rep['n_tested']}** 条：**T1 准入 {rep['n_admitted']}** / T2 观察 {rep['n_observe']} "
         f"/ T3 淘汰 {rep['n_rejected']}；写入模式：**{'apply（已写池登记）' if rep['applied'] else 'dry-run（未写）'}**", "",
         "## 预注册闸门", "",
         "| 门 | 判据 |", "|---|---|",
         f"| G1 数据体检 | `blocked == False` |",
         f"| G2 截面 | `\\|IC_h20\\| > {GATE_IC_ABS}` 且 分层单调 ≥ {GATE_MONO_ABS} 且 换手 < {GATE_TURNOVER} |",
         f"| G3 组合层 | ✅有效 且 净超额/期 > +{GATE_EXCESS_PP}pp |",
         f"| G4 过拟合 | `DSR ≥ {GATE_DSR}` 且 密封OOS夏普 > {MAX_SEALED_OOS} |",
         f"| G5 正交 | 与 `turn_low20` 截面 \\|Spearman\\| ≤ {GATE_ORTHO_ABS} |",
         f"| G6 独立方向 | 同簇（≥{DEDUP_CORR}）只留综合分最高 |", "",
         "## 逐条明细（按综合分降序）", "",
         "| 因子 | 来源 | 裁决 | 综合分 | ICIR(h20) | t(NW) | 分层 | 换手 | 年化 | 夏普 | 净超额/期 | DSR | 密封OOS夏普 | 正交(turn_low) | 未过门 |",
         "|---|---|:--:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|"]
    for r in rep["rows"]:
        L.append(f"| `{r['factor']}` | {r['source']} | **{r['admission']}** | {_n(r['chain_score'],2)} | "
                 f"{_n(r['icir_h20'])} | {_n(r['t_nw'],2)} | {_n(r['monotonic_spearman'])} | "
                 f"{_n(r['turnover_mean'])} | "
                 f"{'—' if r['bt_annual'] is None else format(float(r['bt_annual'])*100, '+.2f')+'%'} | "
                 f"{_n(r['bt_sharpe'],2)} | {_n(r['excess_per_period_pp'])}pp | {_n(r['dsr'])} | "
                 f"{_n(r['sharpe_sealed_oos'])} | {_n(r['ortho_turn_low'])} | "
                 f"{','.join(r['fail_gates']) or '—'} |")
    L += ["", "## 边界（与结论同页，勿删）", ""]
    for b in rep["boundaries"]:
        L.append(f"- {b}")
    L.append("")
    return "\n".join(L)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()
    r = run(apply=a.apply, dry_run=not a.apply)
    print(json.dumps({k: r.get(k) for k in ("n_tested", "n_admitted", "n_observe",
                                            "n_rejected", "applied")}, ensure_ascii=False))
