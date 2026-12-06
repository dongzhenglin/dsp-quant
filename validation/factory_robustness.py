# -*- coding: utf-8 -*-
r"""validation/factory_robustness.py — 因子工厂候选的**参数网格稳健性 + 行业/市值双中性化**

## 回答的问题
因子工厂唯一幸存候选 `CORR20(lowvol20, DELAY1(RANK(ret20)))`（+0.457pp/期、分年 6/6 正、与 turn_low 正交 0.074）
**是不是真的**？还是只是 (调仓 20 日 × Top20) 这一点的巧合 / 行业或市值的暴露？
⇒ 两件事一起做：**参数网格**（调仓 10/20/40 × Top 10/20/30 = 9 格）+ **中性化**（市值 / 行业 / 双中性）。

## 口径（★先读，都是"会改变结论"的）
* **因子**：由 `factors/factory/vm.execute` 求值（与挖矿同一条代码路径、同一份词表）；
  方向取实测 RankIC 符号（**不事后择优**：方向在 Stage A 就由 ICIR 定死了）。
* **市值**：`hist_mv.db::hist_mv`（**月度** circ_mv）→ 每个交易日映射到**当月及之前最近的一个月**
  （保守滞后，不看未来）；池代码 300/300 全覆盖。
* **行业**：★**本仓现状有两个坑，必须写明**：
  1. `stock_basic.db::stock_basic.industry` 列**存在但 100% 为空**（实测 **0/5904** 非空）
     —— AGENTS.md 旧记「stock_basic 只有证监会一级（84 类）」**已过期**（就地更正见报告）；
  2. 可用的是 `sector.db::sector_member`（通达信/同花顺口径）：
     **行业板块(二级)** 池内 **224/300 = 74.7%** 覆盖、51 个行业（一级只 76/300，不用）；
     ★但它**只有当前快照**（`sector_member_snapshot.asof = 2026-10-03` 仅一个时点）
     ⇒ **行业标签是"今天"的分类，不是 PIT**（历史回测里含轻度前视）；结论必须带这条。
* **行业/双中性的"可比基准"**：行业中性只能在**有行业标签的子池**（224 只）上做，而子池本身会改变结果
  ⇒ 因此额外跑一条 **`raw_sub`（同子池、不中性化）**；判断"中性化是否杀掉 alpha"必须拿
  `ind` / `both` 与 `raw_sub` 比，**不能与全池 `raw` 比**（否则分不清"中性化"与"换池"的贡献）。
* **裁决口径**（预注册，避免事后挑格）：
  - 平台区 = **9 格中 ≥7 格**每期净超额 > +0.30pp；
  - 市值中性存活 = size 中性后 ≥0.30pp 且 ≥ 全池 raw 的 **70%**；
  - 行业中性存活 = ind 中性后 ≥0.30pp 且 ≥ raw_sub 的 **70%**；
  - 双中性存活 = both 中性后 ≥0.30pp 且 ≥ raw_sub 的 **70%**；
  - 全过 ⇒ ✅稳健；只过部分 ⇒ 🟡；全不过 ⇒ ❌（脆弱/暴露型）。

## 用法
    <venv>\Scripts\python.exe -X utf8 validation\factory_robustness.py
    <venv>\Scripts\python.exe -X utf8 validation\factory_robustness.py --stocks 300 --tokens '["lowvol20","ret20","RANK","DELAY1","CORR20"]'
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from backtest.bt_report import archive, compute_metrics, grade_verdict      # noqa: E402
from factors.factory.panel import forward_returns, load_panel, rank          # noqa: E402
from factors.factory.vm import execute, to_prefix                            # noqa: E402
from factors.factory.features import build_features                           # noqa: E402
from factors.factory.vocab import load_vocab                                  # noqa: E402

# ★2026-10-04 D1/B1【BLOCKER】：只读连接统一走 data/ro_connect.py::connect_ro（唯一判据来源，
#   守卫 ro_connect.py:71）：`-wal`/`-journal` 非空或库文件头第 18/19 字节=2 ⇒ 拒绝 immutable、
#   回落 mode=ro。理由：`immutable=1` **完全不读 `-wal`** ⇒ 有未 checkpoint 的 WAL 时**静默少读
#   已提交行**（受控实验 1000+500 行只读到 1000 行且不报错；证据 fixes_D.md §D1）。本文件原 2 处
#   硬写 immutable（hist_mv.db 市值 / sector.db 行业）——少读最新月市值或行业快照会改中性化结论。
from data.ro_connect import connect_ro                                        # noqa: E402

OUT = BASE / "output" / "factor_factory"
CACHE = BASE / "data" / "cache"
DEFAULT_TOKENS = ["lowvol20", "ret20", "RANK", "DELAY1", "CORR20"]   # 工厂唯一幸存候选
GRID_REB = (10, 20, 40)
GRID_TOP = (10, 20, 30)
GATE_EXCESS_PP = 0.30
GATE_KEEP_RATIO = 0.70
GATE_PLATFORM = 7          # 9 格里至少几格过门槛


# ---------------------------------------------------------------- 数据
def load_size(panel: dict) -> pd.DataFrame:
    """月度 circ_mv → 日频（当月及之前最近一月，保守滞后；单位元，转对数）"""
    con = connect_ro(CACHE / "hist_mv.db")      # ★D1/B1：见文件头（hist_mv.db）
    mv = pd.read_sql_query("SELECT month, code, circ_mv FROM hist_mv WHERE month>='2020-01'", con)
    con.close()
    mv["ym"] = mv["month"].astype(str).str[:7]
    piv = mv.pivot_table(index="ym", columns="code", values="circ_mv")
    ym = pd.Index([str(d)[:7] for d in panel["close"].index])
    # 每个交易日用"当月"的市值（月度快照；当月无数据→NaN，不用未来月回填）
    size = piv.reindex(ym)
    size.index = panel["close"].index
    size = size.reindex(columns=panel["close"].columns)
    return np.log(size.where(size > 0))


def load_industry(panel: dict, level: str = "行业板块(二级)") -> pd.Series:
    """行业标签（**当前快照**，非 PIT；只有 sector.db 有，stock_basic.industry 实测全空）"""
    con = connect_ro(CACHE / "sector.db")       # ★D1/B1：见文件头（sector.db）
    rows = con.execute("SELECT code, sector_name FROM sector_member WHERE sector_type=?",
                       (level,)).fetchall()
    con.close()
    m = {}
    for c, nm in rows:
        m.setdefault(str(c), str(nm))
    return pd.Series({c: m.get(c) for c in panel["close"].columns}, dtype="object")


# ---------------------------------------------------------------- 中性化
def _resid(y: pd.DataFrame, xs: list[pd.DataFrame], mask: pd.DataFrame = None) -> pd.DataFrame:
    """逐日截面 OLS 残差：y ~ 1 + xs…（mask=False 的格子输出 NaN）

    ★为什么逐日循环：中性化是**截面**操作（每个交易日一个回归），1279 个交易日 × 300 只
      × 几十个回归元 —— numpy lstsq 每次 ~0.1ms，整表 <1s，无需更复杂的向量化。
    ★为什么全程用 numpy 而不是 `df.iloc[i] = …`：pandas 3.x 下 `Series.iloc[i]`
      返回的是**只读视图**（`ValueError: assignment destination is read-only`），
      逐行回写必须走 numpy 缓冲再一次性构造 DataFrame。
    """
    Y = y.to_numpy(dtype=float)
    XS = [x.to_numpy(dtype=float) for x in xs]
    M = mask.to_numpy(dtype=bool) if mask is not None else None
    OUT = np.full(Y.shape, np.nan)
    for i in range(Y.shape[0]):
        yy = Y[i]
        ok = np.isfinite(yy)
        if M is not None:
            ok &= np.nan_to_num(M[i], nan=0.0).astype(bool)
        if int(ok.sum()) < 30:
            continue
        cols = [np.ones(int(ok.sum()))]
        for xa in XS:
            cols.append(xa[i][ok])
        X = np.column_stack(cols)
        okrow = np.isfinite(X).all(axis=1)
        if int(okrow.sum()) < 30:
            continue
        Xs, yv = X[okrow], yy[ok][okrow]
        try:
            beta, *_ = np.linalg.lstsq(Xs, yv, rcond=None)
        except Exception:                                        # noqa: BLE001
            continue
        OUT[i, np.where(ok)[0][okrow]] = yv - Xs @ beta
    return pd.DataFrame(OUT, index=y.index, columns=y.columns)


def build_variants(f_raw: pd.DataFrame, size_log: pd.DataFrame, industry: pd.Series) -> dict:
    """5 个打分变体（全部转成 0-1 截面 rank，越大越"看多"）"""
    r = rank(f_raw)                                     # 全池 rank（与挖矿口径一致）
    ind = industry.reindex(r.columns)
    has_ind = ind.notna()
    ind_mat = pd.DataFrame(np.tile(has_ind.to_numpy(), (len(r.index), 1)),
                           index=r.index, columns=r.columns)
    # 市值 rank（截面），未覆盖处 NaN
    s_r = rank(size_log.where(size_log.notna()))
    # 行业哑变量残差化：把 industry 转成"每个行业一列 one-hot"再交给 _resid
    dummies = []
    for g in sorted(ind.dropna().unique()):
        cols = (ind == g).reindex(r.columns).fillna(False)
        dummies.append(pd.DataFrame(np.tile(cols.to_numpy(), (len(r.index), 1)),
                                    index=r.index, columns=r.columns).astype(float))
    out = {
        "raw": rank(r),                                        # 全池（无 mask）
        # ★子池掩码必须用**同形 DataFrame**（ind_mat）而不是布尔 Series：
        #   `r.where(bool_series, np.nan)` 在本例会**静默全变 NaN**（Series 的 index 是股票代码、
        #   frame 的 index 是日期 ⇒ 对齐失败且不报错），下游表现为"该变体一天都不持仓、
        #   净超额 = 纯成本 -0.394pp" —— 这是本次实测踩到并修掉的坑。
        "raw_sub": rank(r.where(ind_mat, np.nan)),             # 有行业子池、不中性化（可比基准）
        "size": rank(_resid(r, [s_r])),                        # 市值中性（全池）
        "ind": rank(_resid(r, dummies, mask=ind_mat)),         # 行业中性（子池）
        "both": rank(_resid(r, dummies + [s_r], mask=ind_mat)),  # 双中性（子池）
    }
    return out


# ---------------------------------------------------------------- 引擎
def _engine(panel_bt: dict, score: pd.DataFrame, topn: int, rebalance: int, start: str) -> dict:
    from factors.factory.pipeline import _engine as eng
    return eng(panel_bt, score, topn, rebalance, start)


def run_cell(panel_bt: dict, score: pd.DataFrame, topn: int, rebalance: int, start: str) -> dict:
    e = _engine(panel_bt, score, topn, rebalance, start)
    if not e:
        return {}
    m = compute_metrics(e["net"])
    return {"excess_pp": round(e["excess_per_period"] * 100, 3),
            "annual": round(m.get("annual_return", 0), 4),
            "sharpe": round(m.get("sharpe", 0), 3),
            "max_dd": round(m.get("max_drawdown", 0), 4),
            "n_reb": e.get("n_reb")}


def exposure(panel_bt: dict, score: pd.DataFrame, industry: pd.Series, size_log: pd.DataFrame,
             topn: int = 20, rebalance: int = 20, warmup: int = 60) -> dict:
    """持仓暴露审计：入选股的行业集中度 + 市值分位（均值口径）"""
    closes = panel_bt["close"]
    ind = industry.reindex(closes.columns)
    ind_cnt, ind_tot = {}, 0
    sz_pct = []
    for pos in range(warmup, len(closes.index) - 1, int(rebalance)):
        sc = score.iloc[pos].dropna()
        if len(sc) < topn:
            continue
        picks = sc.nlargest(topn).index
        for c in picks:
            g = ind.get(c)
            if isinstance(g, str) and g:
                ind_cnt[g] = ind_cnt.get(g, 0) + 1
        ind_tot += len(picks)
        s = size_log.iloc[pos].reindex(picks).dropna()
        if len(s):
            allv = size_log.iloc[pos].dropna()
            if len(allv) > 20:
                # ★必须用 numpy 比较：两个 Series 索引不同，直接 `<` 会抛
                #   "Can only compare identically-labeled Series objects"
                sz_pct.append(float((allv.to_numpy()[None, :]
                                     < s.to_numpy()[:, None]).mean()))
    top3 = sorted(ind_cnt.items(), key=lambda kv: -kv[1])[:3]
    return {"picks": ind_tot,
            "top3_industry": [[k, v, round(v / max(ind_tot, 1), 4)] for k, v in top3],
            "top3_share": round(sum(v for _, v in top3) / max(ind_tot, 1), 4) if ind_tot else None,
            "size_pct_mean": round(float(np.mean(sz_pct)), 4) if sz_pct else None}


# ---------------------------------------------------------------- 主流程
def run(args) -> dict:
    t0 = time.time()
    tokens = json.loads(args.tokens) if args.tokens else list(DEFAULT_TOKENS)
    print(f"[1] 装载面板（stocks={args.stocks}）…")
    panel = load_panel(stocks=int(args.stocks))
    meta = panel["__meta__"]
    idx = list(panel["close"].index)
    warm = min(260, max(0, len(idx) - 120))
    win = idx[warm:]
    panel_bt = {k: panel[k].loc[win] for k in ("close", "open", "high", "low")}
    b_start = str(win[min(61, len(win) - 1)])[:10]
    print(f"    面板 {meta['n_days']} 日 × {len(meta['codes'])} 只；组合层窗口 {win[0]} ~ {win[-1]}（买入自 {b_start}）")

    print("[2] 求值候选因子（与挖矿同一代码路径）…")
    v = load_vocab()
    feats, failed = build_features(panel, sorted(v.features))
    ex = execute(tokens, v.feature_names, feats, v.ops)
    if not ex["ok"]:
        return {"ok": False, "error": f"求值失败：{ex}"}
    f_raw = ex["matrix"]
    readable = to_prefix(tokens, v.ops)
    print(f"    {readable}")

    # 方向：实测 RankIC 符号（与 Stage A 同一口径，不事后择优）
    fwd = forward_returns(panel, 20).loc[win]
    fw = f_raw.reindex(index=fwd.index, columns=fwd.columns)
    from factors.factory.reward import evaluate_candidate
    anchors = {}
    from factors.factory.panel import build_anchors
    anchors = build_anchors(panel, v.anchors)
    rec = evaluate_candidate(tokens, v, feats, fwd, anchors, topn=20, step=20)
    direction = int(rec.get("direction") or 1)
    f_signed = f_raw * direction
    print(f"    ICIR={rec.get('icir')} → 方向 {direction:+d}（score = rank(因子)×{direction:+d}）")

    print("[3] 市值 / 行业 / 中性化…")
    size_log = load_size(panel)
    industry = load_industry(panel)
    n_ind = int(industry.notna().sum())
    print(f"    市值覆盖 {int(size_log.notna().any().sum())}/{len(meta['codes'])}；"
          f"行业标签覆盖 {n_ind}/{len(meta['codes'])}（{industry.dropna().nunique()} 个行业）")
    variants = build_variants(f_signed, size_log, industry)
    variants_win = {k: vv.loc[win] for k, vv in variants.items()}

    print(f"[4] 参数网格：调仓 {GRID_REB} × Top {GRID_TOP}（{len(GRID_REB)*len(GRID_TOP)} 格 × "
          f"{len(variants_win)} 变体 + 对照）…")
    grid: dict = {}
    for name, sc in variants_win.items():
        grid[name] = {}
        for reb in GRID_REB:
            for topn in GRID_TOP:
                grid[name][f"r{reb}_t{topn}"] = run_cell(panel_bt, sc, topn, reb, b_start)
        vals = [c["excess_pp"] for c in grid[name].values() if c]
        print(f"    {name:<8} 9 格净超额/期: "
              + " ".join(f"{c['excess_pp']:+.3f}" for c in grid[name].values() if c)
              + f"  （中位 {np.median(vals):+.3f}，过门槛 {sum(1 for x in vals if x > GATE_EXCESS_PP)}/9）")

    # 对照（同一网格）
    from factors.factory.pipeline import _load_low_turn
    tl = rank(_load_low_turn(panel, 20).loc[win])
    ctl = {}
    for reb in GRID_REB:
        for topn in GRID_TOP:
            ctl[f"r{reb}_t{topn}"] = run_cell(panel_bt, tl, topn, reb, b_start)
    cvals = [c["excess_pp"] for c in ctl.values() if c]
    print(f"    对照turn_low 9 格: " + " ".join(f"{x:+.3f}" for x in cvals)
          + f"  （中位 {np.median(cvals):+.3f}，过门槛 {sum(1 for x in cvals if x > GATE_EXCESS_PP)}/9）")

    print("[5] 持仓暴露审计（调仓 20 / Top20）…")
    expo = {name: exposure(panel_bt, sc, industry, size_log, topn=20, rebalance=20)
            for name, sc in variants_win.items()}

    # ---- 判定 ----
    def _n_pass(name):
        return sum(1 for c in grid[name].values() if c and c["excess_pp"] > GATE_EXCESS_PP)

    def _med(name):
        vals = [c["excess_pp"] for c in grid[name].values() if c]
        return float(np.median(vals)) if vals else float("nan")

    med = {k: _med(k) for k in grid}
    keep_size = med["size"] / med["raw"] if med["raw"] else float("nan")
    keep_ind = med["ind"] / med["raw_sub"] if med["raw_sub"] else float("nan")
    keep_both = med["both"] / med["raw_sub"] if med["raw_sub"] else float("nan")
    verdict = {
        "platform": {"n_pass_cells": _n_pass("raw"), "of": len(GRID_REB) * len(GRID_TOP),
                     "median_excess_pp": round(med["raw"], 3),
                     "pass": bool(_n_pass("raw") >= GATE_PLATFORM)},
        "size_neutral": {"median_excess_pp": round(med["size"], 3),
                         "keep_ratio": round(keep_size, 3) if keep_size == keep_size else None,
                         "pass": bool(med["size"] > GATE_EXCESS_PP and keep_size >= GATE_KEEP_RATIO)},
        "ind_neutral": {"median_excess_pp": round(med["ind"], 3),
                        "keep_ratio": round(keep_ind, 3) if keep_ind == keep_ind else None,
                        "vs": "raw_sub（同子池基线）",
                        "pass": bool(med["ind"] > GATE_EXCESS_PP and keep_ind >= GATE_KEEP_RATIO)},
        "both_neutral": {"median_excess_pp": round(med["both"], 3),
                         "keep_ratio": round(keep_both, 3) if keep_both == keep_both else None,
                         "vs": "raw_sub（同子池基线）",
                         "pass": bool(med["both"] > GATE_EXCESS_PP and keep_both >= GATE_KEEP_RATIO)},
        "baseline_sub_pool": {"n_stocks_with_industry": n_ind,
                              "median_excess_pp": round(med["raw_sub"], 3),
                              "note": "行业中性只能在有标签子池上做 ⇒ 与它比才可比"},
        "control_turn_low": {"median_excess_pp": round(float(np.median(cvals)), 3),
                             "n_pass_cells": sum(1 for x in cvals if x > GATE_EXCESS_PP)},
    }
    n_ok = sum(1 for k in ("platform", "size_neutral", "ind_neutral", "both_neutral")
               if verdict[k]["pass"])
    verdict["n_pass_dimensions"] = n_ok
    verdict["verdict"] = ("✅稳健（4/4 维度过）" if n_ok == 4 else
                          ("🟡部分稳健（%d/4 维度）" % n_ok if n_ok >= 1 else "❌脆弱（0/4）"))

    rep = {"generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "factor": {"tokens": tokens, "readable": readable, "direction": direction,
                      "stage_a_icir": rec.get("icir"), "stage_a_dedup_max": rec.get("max_abs_corr"),
                      "stage_a_excess_pp_at_r20_t20": (grid["raw"].get("r20_t20") or {}).get("excess_pp")},
           "panel": {"stocks": len(meta["codes"]), "days": meta["n_days"],
                     "eval_window": [win[0], win[-1]], "buy_from": b_start, "adjust": meta["adjust"]},
           "inputs": {"size_source": "hist_mv.db::hist_mv（月度 circ_mv，映射当月，保守滞后）",
                      "industry_source": "sector.db::sector_member（行业板块(二级)，**当前快照、非 PIT**）",
                      "industry_coverage": f"{n_ind}/{len(meta['codes'])}",
                      "stock_basic_industry_note": "stock_basic.industry 实测 **0/5904 非空**（列在但全空）⇒ 不可用",
                      "size_coverage": f"{int(size_log.notna().any().sum())}/{len(meta['codes'])}"},
           "grid": {"rebalance": list(GRID_REB), "topn": list(GRID_TOP),
                    "gate_excess_pp": GATE_EXCESS_PP, "gate_keep_ratio": GATE_KEEP_RATIO,
                    "gate_platform_cells": GATE_PLATFORM},
           "results": grid, "control": ctl, "exposure": expo, "verdict": verdict}
    return rep


def render_md(rep: dict) -> str:
    f, v = rep["factor"], rep["verdict"]
    L = [f"# 研究_因子工厂候选稳健性与双中性化（{rep['generated_at']}）", "",
         "## 一句话结论", "",
         f"- 候选 `{f['readable']}`：**{v['verdict']}**"
         f"（平台 {v['platform']['n_pass_cells']}/9 · 市值中性 "
         f"{'过' if v['size_neutral']['pass'] else '不过'} · 行业中性 "
         f"{'过' if v['ind_neutral']['pass'] else '不过'} · 双中性 "
         f"{'过' if v['both_neutral']['pass'] else '不过'}）",
         f"- 对照 `turn_low` 同网格中位 **{v['control_turn_low']['median_excess_pp']}pp**"
         f"（过门槛 {v['control_turn_low']['n_pass_cells']}/9）", "",
         "## 口径（★都是会改变结论的）", "",
         f"- 面板：{rep['panel']['stocks']} 只 × {rep['panel']['days']} 交易日；"
         f"组合层窗口 **{rep['panel']['eval_window'][0]} ~ {rep['panel']['eval_window'][1]}**，买入自 {rep['panel']['buy_from']}",
         f"- 市值中性：{rep['inputs']['size_source']}（覆盖 {rep['inputs']['size_coverage']}）",
         f"- 行业中性：{rep['inputs']['industry_source']}（覆盖 **{rep['inputs']['industry_coverage']}**）",
         f"- ★`stock_basic.industry` **实测 0/5904 非空**（列在但全空）⇒ 证监会一级口径不可用；",
         "- ★**行业标签是当前快照、不是 PIT**（`sector_member_snapshot` 只有 asof=2026-10-03 一个时点）"
         "⇒ 行业中性结论含**轻度前视**，只能作为「该因子是否靠行业暴露」的**诊断**，不能当实盘证据；",
         "- ★行业中性只能在有标签子池（224 只）上做 ⇒ 与 **`raw_sub`（同子池、不中性化）** 比才可比；",
         "- 方向由 Stage A 的 ICIR 符号定死（不事后择优）；裁决口径预注册（见模块头）。", "",
         "## 参数网格（每期净超额 pp；门槛 +0.30pp）", "",
         "| 变体 | " + " | ".join(f"r{r}t{t}" for r in rep["grid"]["rebalance"] for t in rep["grid"]["topn"]) + " | 中位 | 过门槛 |",
         "|---" + "|---:" * (len(rep["grid"]["rebalance"]) * len(rep["grid"]["topn"]) + 2) + "|"]
    names = list(rep["results"].keys())
    for nm in names:
        cells = rep["results"][nm]
        row = " | ".join(f"{cells[k]['excess_pp']:+.3f}" if cells.get(k) else "—"
                         for k in cells)
        vals = [c["excess_pp"] for c in cells.values() if c]
        L.append(f"| `{nm}` | {row} | {np.median(vals):+.3f} | {sum(1 for x in vals if x > 0.30)}/9 |")
    cvals = [c["excess_pp"] for c in rep["control"].values() if c]
    L.append("| 对照 `turn_low` | " + " | ".join(f"{c['excess_pp']:+.3f}" for c in rep["control"].values() if c)
             + f" | {np.median(cvals):+.3f} | {sum(1 for x in cvals if x > 0.30)}/9 |")
    L += ["", "## 中性化判定", "",
          f"| 维度 | 中位净超额 | 保持率 | 判据 | 结果 |", "|---|---:|---:|---|---|",
          f"| 平台区（全池 raw） | {v['platform']['median_excess_pp']}pp | — | ≥{GATE_PLATFORM}/9 格过门槛 | "
          f"{'✅' if v['platform']['pass'] else '❌'} |",
          f"| 市值中性 | {v['size_neutral']['median_excess_pp']}pp | {v['size_neutral']['keep_ratio']} | "
          f">0.30pp 且 ≥70% raw | {'✅' if v['size_neutral']['pass'] else '❌'} |",
          f"| 行业中性 | {v['ind_neutral']['median_excess_pp']}pp | {v['ind_neutral']['keep_ratio']} | "
          f">0.30pp 且 ≥70% raw_sub | {'✅' if v['ind_neutral']['pass'] else '❌'} |",
          f"| 双中性 | {v['both_neutral']['median_excess_pp']}pp | {v['both_neutral']['keep_ratio']} | "
          f">0.30pp 且 ≥70% raw_sub | {'✅' if v['both_neutral']['pass'] else '❌'} |",
          f"| *子池基线 raw_sub* | {v['baseline_sub_pool']['median_excess_pp']}pp | — | "
          f"{v['baseline_sub_pool']['n_stocks_with_industry']} 只（行业中性可比基准） | — |", "",
          "## 持仓暴露（调仓 20 / Top20）", "",
          "| 变体 | 入选次数 | Top3 行业占比 | 市值分位均值 |", "|---|---:|---:|---:|"]
    for nm, e in rep["exposure"].items():
        L.append(f"| `{nm}` | {e.get('picks')} | {e.get('top3_share')} "
                 f"（{', '.join(str(x[0]) for x in (e.get('top3_industry') or []))}） | {e.get('size_pct_mean')} |")
    L += ["", "## 边界与未做", "",
          "1. 行业标签**非 PIT**（只有一个当前快照）⇒ 行业中性只作诊断；",
          "2. `stock_basic.industry` **全空**（0/5904）⇒ 证监会一级口径**不可用**（旧记录已过期，就地更正）；",
          "3. 市值用**月度** circ_mv 映射当月（保守滞后），非日频市值；",
          "4. 本脚本**只做诊断**，不改变池登记状态（候选仍为 `candidate`）；",
          "5. 未做：容量冲击成本、行业中性后的分年/holdout 复验。",
          "   ★Brinson 归因（行业内选股 vs 行业配置拆分）**已于 2026-10-04 补上**，但是**独立入口**"
          "（`risk/portfolio_attribution.py`，Brinson-Fachler + Carino 链接，PIT 申万行业）——"
          "本脚本**不内联**它，避免两条链口径漂移；报告见 `docs/组合归因_Brinson_Carino_20261004.md`。", "",
          f"（生成：`validation/factory_robustness.py`）"]
    return "\n".join(L)


def main() -> int:
    ap = argparse.ArgumentParser(description="因子工厂候选：参数网格稳健性 + 行业/市值双中性化")
    ap.add_argument("--stocks", type=int, default=300)
    ap.add_argument("--tokens", default="", help='JSON 数组，如 \'["lowvol20","ret20","RANK","DELAY1","CORR20"]\'')
    ap.add_argument("--archive", action="store_true", help="同时把 raw 变体归档到回测结果库")
    args = ap.parse_args()
    rep = run(args)
    if not rep.get("ok", True):
        print("[FAIL]", rep.get("error"))
        return 2
    OUT.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    jp = OUT / f"robustness_{ts}.json"
    mp = OUT / f"研究_因子稳健性与双中性_{ts}.md"
    jp.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    mp.write_text(render_md(rep), encoding="utf-8")
    print(f"\n[6] 归档：{jp}")
    print(f"    报告：{mp}")
    print(f"    判定：{rep['verdict']['verdict']}（{rep['verdict']['n_pass_dimensions']}/4 维度）")
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                            # noqa: BLE001
        pass
    sys.exit(main())
