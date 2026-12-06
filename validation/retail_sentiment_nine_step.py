# -*- coding: utf-8 -*-
r"""validation/retail_sentiment_nine_step.py — **散户情绪因子族 · 九步入池验证链** ★2026-10-06

## 回答的问题
「散户情绪是横截面收益的反向预测变量」这条母命题拆出的 10 个可计算因子
（见 `factors/retail_sentiment_factors.py` 的机制表 M1/M2/M3/M3b/M4），
**能不能当多头选股因子**？—— 一律走与 `validation/levistock_nine_step.py` **同一套九步**。

## 九步（**引擎实现直接复用** levistock 链，不复制代码 ⇒ 口径必然一致）
| # | 步骤 | 实现 | 门槛 |
|---|---|---|---|
| 1 | 数据有效性审计 | 分年覆盖率 + 有信号天数（PIT 自证见 `_tmp/retail_sent/audit_factors.py`） | 每年覆盖率 ≥60%、样本 ≥60 交易日 |
| 2 | ICIR 初筛 | 日频截面 RankIC(20 日前瞻) → ICIR/胜率/t；分年查翻转 | 绝对值 >0.3 且分年无翻转 |
| **2b** | **非重叠 ICIR（★本链新增）** | 每隔 `nonoverlap_step` 个交易日取 1 个 IC 重算 | 绝对值 >0.3 |
| 3 | 去重闸门 | vs 6 个池内锚点逐日截面 Spearman 均值 | 绝对值 >0.5 淘汰；0.3-0.5 警示 |
| 4 | 组合层 T+1（★唯一裁决） | `bt_runner._period_backtest`（T+1 开盘+一字板过滤+跌停封死）+ 成本 + 等权基准 | 每期净超额 > +0.3pp（对照具判别力时；否则绝对口径） |
| 5 | 分年度 + holdout | 逐年净超额 + holdout=2026 保持率 + 最差年下限（读工厂同一配置） | 保持率 ≥70% 且最差年 ≥ 生效下限 |
| 6 | 全曲线 w 扫描 | w·rank(因子)+(1−w)·rank(低换手锚点)，w=0..1 步进 0.1 | w>0 过门槛点数 ≥3 且存在 w>0 优于纯锚点 |
| 7 | 正交性 | 与 **turn_low** 的逐日截面相关 | <0.3 |
| 8 | 容量/可交易性 | 入选股一字板不可买占比 | ≤0.35 |
| 9 | 归档 | JSON + Markdown → `output/factor_pool/`；登记 `factor_pool.db`（**一律 candidate**） | — |

## ★为什么必须有第 2b 步（不是加戏，是修一个会误导人的统计问题）
股东户数是**季度**数据，按公告日 PIT 对齐后 ffill 到日频 ⇒ 同一个值连续出现约 60 个交易日，
20 日前瞻收益**严重重叠**（相邻 20 天的 IC 几乎同一份样本）⇒ 日频 ICIR 的分母被系统性低估、
**ICIR 被高估**。第 2b 步按 `nonoverlap_step`（配置默认 20）抽取互不重叠的 IC 重算，
t 统计量才可解释。**两条口径都报**，判定用 2b。

## ★纪律（照抄本仓铁律，勿改）
* **入池 ≠ 可用**：登记状态一律 **candidate**，不得自动 active。
* **结论分级**：✅通过 / 🟡观察 / ❌淘汰；**全灭也是有效输出**。
* **数据边界必须与结论同页**：见报告「边界与未做」段。
* **回测范围 ≠ 因子有效范围**：分年覆盖率与分年 ICIR 必须一起看。

## 用法
    <venv>\Scripts\python.exe -X utf8 validation\retail_sentiment_nine_step.py
    <venv>\Scripts\python.exe -X utf8 validation\retail_sentiment_nine_step.py --factors rs_holder_chg_q --stocks 300
    <venv>\Scripts\python.exe -X utf8 validation\retail_sentiment_nine_step.py --dry-run   # 只算不落库
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import numpy as np
import pandas as pd

from backtest.bt_runner import _get_panel, _load_prices
from backtest.bt_report import archive, compute_metrics, grade_verdict
from factors.retail_sentiment_factors import (CFG, CFG_SRC, FACTORS, SOURCE, compute_many,
                                              load_signals)
# ★引擎/锚点/工具**直接复用** levistock 九步链（不复制代码 ⇒ 两条链的判定必然同口径）
from validation.levistock_nine_step import (COST, IC_HORIZON, REBALANCE, TOPN,
                                            _anchor_turn_low, _anchors, _by_year_excess_pp,
                                            _capacity, _daily_rank_ic, _engine, _load_anchor_panel,
                                            _rank, _resolve_worst_year_floor, _stage_b_floor,
                                            _tie_ratio, _xs_corr)

OUT = BASE / "output" / "factor_pool"
BT = chr(0x60)          # 反引号（Markdown 代码跨度）；写成常量以免与源码定界符混淆
GATES = dict(CFG.get("gates") or {})
GATE_ICIR = float(GATES.get("icir", 0.30))
GATE_DEDUP = float(GATES.get("dedup", 0.50))
GATE_EXCESS = float(GATES.get("excess_pp", 0.30)) / 100.0
GATE_ORTHO = float(GATES.get("ortho", 0.30))
GATE_KEEP = float(GATES.get("keep", 0.70))
NONOVERLAP = int(GATES.get("nonoverlap_step", 20))
# 锚点集与 levistock 链同名单（同样的 6 个池内锚点，口径不分叉）
ANCHORS = ("turn_low20", "turn_low60", "reversal20", "lowvol20", "amihud20", "turn_std20")


def _nonoverlap_icir(ic, step):
    """★第 2b 步：按 `step` 抽取**互不重叠**的 IC 子样本，重算 ICIR / t / 胜率。

    为什么必须做：PIT-ffill 后的季度因子在日频上同一取值连续约 60 个交易日，
    20 日前瞻收益高度重叠 ⇒ 日频 ICIR 的分母被低估、ICIR 被高估（本轮实测可差数倍）。
    """
    s = ic.iloc[::max(1, int(step))]
    if len(s) < 8 or float(s.std()) == 0:
        return {"n": int(len(s)), "icir": None, "t": None, "ic_win_rate": None, "pass": False,
                "step": int(step),
                "note": "有效子样本不足（<8）⇒ 不因缺数据判否，但也不能据此判过"}
    icir = float(s.mean() / s.std())
    t = float(s.mean() / (s.std() / np.sqrt(len(s))))
    return {"n": int(len(s)), "ic_mean": round(float(s.mean()), 4),
            "icir": round(icir, 3), "t": round(t, 2),
            "ic_win_rate": round(float((s > 0).mean()), 3), "step": int(step),
            "pass": bool(abs(icir) > GATE_ICIR),
            "note": "每 %d 个交易日取 1 个 IC（互不重叠）" % int(step)}


def _decile_fwd(score, fwd, topn, step=REBALANCE):
    """★step4 附加诊断：**分档 20 日前瞻收益**（不跑引擎、不进判据，只解释"IC 与组合层为何背离"）。

    为什么必须有：本因子族出现系统性的 **ICIR 为正、而 Top20 组合层净超额为负** ——
    这两件事可以同时成立（IC 量的是**整条截面**的单调性，组合层只吃**最极端 20 只**的尾巴）。
    不把分档数字摆出来，就无法区分「信号整体有效但尾部失效」与「信号根本无效」。
    """
    rows = {i: [] for i in range(10)}
    top, allm = [], []
    for pos in range(60, len(score) - 1, max(1, int(step))):
        sc = score.iloc[pos].dropna()
        fr = fwd.iloc[pos].reindex(sc.index).dropna()
        if len(fr) < 50:
            continue
        sc = sc.reindex(fr.index)
        rk = sc.rank(method="first")
        q = (((rk - 1) / len(rk)) * 10).astype(int).clip(0, 9)
        for k in range(10):
            m = (q == k)
            if m.any():
                rows[k].append(float(fr[m].mean()))
        top.append(float(fr[sc.nlargest(min(topn, len(sc))).index].mean()))
        allm.append(float(fr.mean()))
    dec = {str(k + 1): round(float(np.mean(v)) * 100, 3) for k, v in rows.items() if v}
    d = {"by_decile_pp": dec, "n_periods": len(top),
         "top20_mean_20d_pp": round(float(np.mean(top)) * 100, 3) if top else None,
         "all_mean_20d_pp": round(float(np.mean(allm)) * 100, 3) if allm else None}
    if dec.get("10") is not None and dec.get("1") is not None:
        d["d10_minus_d1_pp"] = round(dec["10"] - dec["1"], 3)
    if d["top20_mean_20d_pp"] is not None and d["all_mean_20d_pp"] is not None:
        d["top20_minus_all_pp"] = round(d["top20_mean_20d_pp"] - d["all_mean_20d_pp"], 3)
    d["note"] = ("★与组合层净超额的区别：这里是**20 日前瞻收益**（收盘→收盘，无成本、无 T+1），"
                 "口径与 IC 一致；组合层是 T+1 开盘 + 成本 + 20 交易日调仓。两者背离 ⇒ 需看分档单调性。")
    return d


def _pool_codes(mode, n, skip):
    """★R3（2026-11-28）：把池从「流通市值前 N」扩到**中小盘**。

    为什么必须换池：R1/R2 的面板 = 前 300（大中盘），报告自己写明「散户情绪在微盘可能更强，
    本轮结论不可外推」。R3 用同一把尺子（同一九步链、同一锚点、同一门槛）在
    **2020-12 流通市值排名 skip+1 ~ skip+n** 的股票上重测，池换了但口径不变。

    口径（与 bt_runner._load_pool 同构，只改排名区间）：
      * 截面 = hist_mv month='2020-12' 的流通市值降序；
      * 要求 2020-06-01~2025-12-31 有 ≥1000 个交易日（与默认池一致，保证可比）；
      * ★同样带**幸存者偏差**（2020-12 截面 + 后续仍在交易），报告中如实披露。
    """
    import sqlite3
    from data.ro_connect import connect_ro
    cache = BASE / "data" / "cache"
    con = connect_ro(cache / "hist_mv.db", timeout=60)
    try:
        rows = [r for r in con.execute(
            "SELECT code, circ_mv FROM hist_mv WHERE month='2020-12'").fetchall() if r[1]]
    finally:
        con.close()
    rows.sort(key=lambda r: -r[1])
    picked = [r[0] for r in rows[skip:skip + n]]
    con = connect_ro(cache / "bars.db", timeout=60)
    try:
        ph = ",".join("?" * len(picked))
        ok = set(r[0] for r in con.execute(
            "SELECT code FROM daily_bar WHERE code IN (%s) AND date>='2020-06-01' "
            "AND date<='2025-12-31' GROUP BY code HAVING COUNT(*)>=1000" % ph, picked))
    finally:
        con.close()
    return [c for c in picked if c in ok]


def run(args):
    t0 = time.time()
    names = [n for n in (args.factors.split(",") if args.factors else FACTORS) if n]
    WF = _resolve_worst_year_floor(getattr(args, "worst_year_floor_pp", None))
    print("[0] 最差年下限口径：配置 %s::gates.worst_year_floor_pp = %r；本次 %s"
          % (WF["cfg_path"], WF["cfg_value"], WF["override"]))
    print("[0] 散户情绪配置：%s" % CFG_SRC)
    print("[0] 装载信号（%s）…" % SOURCE)
    sig = load_signals()
    for k, v in (sig.get("errors") or {}).items():
        print("    !! 上游 %s 不可用：%s" % (k, v))

    end = args.end or "2026-09-30"
    pool_mode = getattr(args, "pool", "circ_mv")
    if pool_mode == "circ_mv":
        panel = _get_panel(args.stocks, "2020-06-01", end)
        pool_desc = "流通市值前 %d（2020-12 截面；bt_runner._load_pool）" % args.stocks
    else:
        skip = int(getattr(args, "pool_skip", 300))
        codes = _pool_codes(pool_mode, args.stocks, skip)
        panel = _load_prices(codes, "2020-06-01", end)
        pool_desc = ("流通市值排名 %d~%d（2020-12 截面；★幸存者偏差，见边界）"
                     % (skip + 1, skip + args.stocks))
    print("[0] 装载面板（pool=%s, stocks=%s, start=2020-06-01, end=%s）…"
          % (pool_mode, args.stocks, end))
    closes, opens, highs, lows = panel["close"], panel["open"], panel["high"], panel["low"]
    codes = list(closes.columns)
    print("    面板 %d 交易日 × %d 只；%s ~ %s"
          % (closes.shape[0], len(codes), str(closes.index[0])[:10], str(closes.index[-1])[:10]))

    print("[0] 计算候选因子与锚点…")
    facs = compute_many(panel, sig, names)
    ap = _load_anchor_panel(codes, "2020-06-01", end)
    anchors = _anchors(panel, ap)

    # ★评估窗口：所有上游（holder_num 2016 / gdhs 2013 / seats 2018）都早于面板起点 ⇒
    #   统一取 [max(args.start, 面板起点), end]，**ICIR 与组合层同窗口**（可比、可复算）。
    sig_idx = pd.Index([str(x)[:10] for x in closes.index])
    wmask = (sig_idx >= args.start) & (sig_idx <= end)
    win = list(closes.index[wmask])
    if len(win) < 120:
        print("[FAIL] 评估窗口不足 120 个交易日（%d）⇒ 不跑" % len(win))
        return {"ok": False}
    bw = {"close": closes.loc[win], "open": opens.loc[win], "high": highs.loc[win], "low": lows.loc[win]}
    b_start = str(win[min(61, len(win) - 1)])[:10]
    b_tl = _anchor_turn_low(panel, ap).loc[win]
    print("    评估窗口 %s ~ %s（%d 日；买入自 %s 起）"
          % (str(win[0])[:10], str(win[-1])[:10], len(win), b_start))

    # ---- 对照（管线自证）----
    ctl = _engine(bw["close"], bw["open"], bw["high"], bw["low"], _rank(b_tl), 20, 40, b_start)
    ctl_excess = round(ctl.get("excess_per_period", 0) * 100, 3) if ctl else None
    ctl_excess_med = round(ctl.get("excess_median_per_period", 0) * 100, 3) if ctl else None
    ctl_m = compute_metrics(ctl["net"]) if ctl else {}
    gate_disc = bool(ctl_excess is not None and ctl_excess > GATE_EXCESS * 100)
    print("    [对照] turn_low（40 日调仓/Top20）每期净超额 %spp、年化 %s、夏普 %s ⇒ 超额头寸%s"
          % (ctl_excess, ctl_m.get("annual_return"), ctl_m.get("sharpe"),
             "具判别力" if gate_disc else "★不具判别力（对照自己也不过）→ 改用绝对口径"))
    print("    ★基准口径对照：等权均值 %spp vs 收益中位数 %spp" % (ctl_excess, ctl_excess_med))

    anch_eng = _engine(bw["close"], bw["open"], bw["high"], bw["low"], _rank(b_tl), TOPN, REBALANCE, b_start)
    anch_yearly = _by_year_excess_pp(anch_eng["net"], anch_eng["bench"]) if anch_eng else {}
    anch_worst = min(anch_yearly.values(), default=None)
    floor_eff, floor_basis, floor_src = _stage_b_floor({"worst_year_floor_pp": WF["arg"]}, anch_worst)
    print("    [同口径锚点] turn_low（%d 日调仓/Top%d）分年 %s ⇒ 最差年 %spp；生效下限 = %s（source=%s）"
          % (REBALANCE, TOPN, anch_yearly, anch_worst, floor_basis, floor_src))

    fwd = (closes.shift(-IC_HORIZON) / closes - 1.0).loc[win]

    report = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source": SOURCE, "config": CFG_SRC,
        "pool": {"mode": pool_mode, "desc": pool_desc,
                 "skip": int(getattr(args, "pool_skip", 0)) if pool_mode != "circ_mv" else 0,
                 "n": len(codes)},
        "signal_window": [str(win[0])[:10], str(win[-1])[:10]],
        "panel": {"stocks": len(codes), "days": int(closes.shape[0]),
                  "start": str(closes.index[0])[:10], "end": str(closes.index[-1])[:10]},
        "params": {"rebalance": REBALANCE, "topn": TOPN, "ic_horizon": IC_HORIZON,
                   "cost_per_rebalance": COST * 2, "nonoverlap_step": NONOVERLAP},
        "control": {"name": "turn_low20（低换手防御，池内已知有效；40 日调仓/Top20）",
                    "excess_per_period_pp": ctl_excess, "excess_median_pp": ctl_excess_med,
                    "annual_return": round(ctl_m.get("annual_return", 0), 4) if ctl_m else None,
                    "sharpe": round(ctl_m.get("sharpe", 0), 3) if ctl_m else None,
                    "note": "★管线自证：对照若也为负 ⇒ 评估有问题；对照为正 ⇒ 候选不达标是真结论"},
        "anchor_same_caliber": {"name": "turn_low20（同口径：%d 日调仓/Top%d）" % (REBALANCE, TOPN),
                                "by_year": anch_yearly, "worst_year_pp": anch_worst},
        "gate_set": {"version": "2026-11-28（R3：中小盘池 + M5 中小单资金流 / M6 两融杠杆；闸门阈值未放宽）",
                     "icir": GATE_ICIR, "dedup": GATE_DEDUP, "excess_pp": GATE_EXCESS * 100,
                     "ortho": GATE_ORTHO, "keep": GATE_KEEP, "nonoverlap_step": NONOVERLAP,
                     "worst_year_floor_pp": (round(floor_eff, 2) if floor_eff is not None else None),
                     "worst_year_rule": floor_basis, "worst_year_source": floor_src,
                     "worst_year_config": {"path": WF["cfg_path"], "worst_year_floor_pp": WF["cfg_value"],
                                           "cli_override": WF["override"]}},
        "factors": {},
    }
    _engines = {}

    for name in names:
        f = facs[name].reindex(index=closes.index, columns=closes.columns).astype(float)
        f = f.replace([np.inf, -np.inf], np.nan)
        meta = FACTORS[name]
        rec = {"cn": meta["cn"], "family": meta["family"], "mechanism": meta.get("mechanism"),
               "expect": meta.get("expect")}

        # ---- ① 数据有效性审计 ----
        fw = f.loc[win]
        yr = pd.Index([str(d)[:4] for d in fw.index])
        cov = fw.notna().mean(axis=1).groupby(yr).mean()
        sig_days = int((fw.abs().sum(axis=1) > 0).sum())
        rec["step1"] = {"coverage_by_year": {k: round(float(v), 4) for k, v in cov.items()},
                        "coverage_min": round(float(cov.min()), 4),
                        "days_total": int(len(fw)), "days_with_signal": sig_days,
                        "avg_nunique": round(float(fw.nunique(axis=1).mean()), 1),
                        "pass": bool(len(fw) >= 60 and float(cov.min()) >= 0.60 and sig_days >= 60),
                        "note": "覆盖率=当日非空股票占比；days_with_signal=当日有非零信号的交易日数"}

        # ---- ② ICIR 初筛 ----
        ic = _daily_rank_ic(fw, fwd)
        icir = float(ic.mean() / ic.std()) if len(ic) > 5 and ic.std() > 0 else float("nan")
        tstat = (float(ic.mean() / (ic.std() / np.sqrt(len(ic))))
                 if len(ic) > 5 and ic.std() > 0 else float("nan"))
        by_year = {}
        for y, g in ic.groupby(pd.Index([str(d)[:4] for d in ic.index])):
            by_year[y] = {"icir": round(float(g.mean() / g.std()), 3) if g.std() > 0 else None,
                          "n": int(len(g))}
        signs = [v["icir"] for v in by_year.values() if v["icir"] is not None]
        flip = bool(signs and (max(signs) > 0 > min(signs)))
        direction = 1 if (icir == icir and icir >= 0) else -1
        rec["step2"] = {"ic_mean": round(float(ic.mean()), 4),
                        "icir": round(icir, 3) if icir == icir else None,
                        "t": round(tstat, 2) if tstat == tstat else None,
                        "ic_win_rate": round(float((ic > 0).mean()), 3),
                        "by_year": by_year, "year_flip": flip, "direction": direction,
                        "pass": bool(icir == icir and abs(icir) > GATE_ICIR and not flip)}

        # ---- ②b 非重叠 ICIR（★本链新增门槛）----
        rec["step2b"] = _nonoverlap_icir(ic, NONOVERLAP)

        # ---- ③ 去重闸门 ----
        dedup = {a: _xs_corr(fw, anchors[a].reindex(index=fw.index, columns=fw.columns)) for a in ANCHORS}
        worst = max((abs(v) for v in dedup.values() if v == v), default=float("nan"))
        rec["step3"] = {"corr": {k: (round(v, 3) if v == v else None) for k, v in dedup.items()},
                        "max_abs_corr": round(worst, 3) if worst == worst else None,
                        "pass": bool(worst == worst and worst <= GATE_DEDUP),
                        "warn": bool(worst == worst and 0.3 < worst <= GATE_DEDUP)}

        # ---- ④ 组合层 T+1（★唯一裁决）----
        f_rank = _rank(f)
        fs = f_rank * (1 if direction > 0 else -1)
        fs_w = fs.loc[win]
        tr_dir = _tie_ratio(fs_w, TOPN)
        tr_opp = _tie_ratio(-fs_w, TOPN)
        deg_dir = bool(tr_dir == tr_dir and tr_dir > 3.0)
        eng = _engine(bw["close"], bw["open"], bw["high"], bw["low"], fs_w, TOPN, REBALANCE, b_start)
        m = compute_metrics(eng["net"]) if eng else {}
        eng_opp = _engine(bw["close"], bw["open"], bw["high"], bw["low"], -fs_w, TOPN, REBALANCE, b_start)
        rec["step4"] = {
            "excess_per_period_pp": round(eng.get("excess_per_period", 0) * 100, 3) if eng else None,
            "excess_median_pp": (round(eng.get("excess_median_per_period", 0) * 100, 3) if eng else None),
            "excess_median_gap_pp": (round((eng.get("excess_median_per_period", 0)
                                            - eng.get("excess_per_period", 0)) * 100, 3) if eng else None),
            "excess_total_pp": round(eng.get("excess_total", 0) * 100, 2) if eng else None,
            "annual_return": round(m.get("annual_return", 0), 4) if m else None,
            "sharpe": round(m.get("sharpe", 0), 3) if m else None,
            "max_drawdown": round(m.get("max_drawdown", 0), 4) if m else None,
            "n_rebalance": eng.get("n_reb") if eng else None,
            "tie_ratio_direction": round(tr_dir, 2) if tr_dir == tr_dir else None,
            "tie_ratio_opposite": round(tr_opp, 2) if tr_opp == tr_opp else None,
            "direction_degenerate": deg_dir,
            "opposite_excess_pp": (round(eng_opp.get("excess_per_period", 0) * 100, 3) if eng_opp else None),
            "note": ("★方向一致的组合**退化**（同分并列 ≈ 全市场）⇒ 本因子做多不可评估，"
                     "不拿该数字当证据" if deg_dir else ""),
            "gate_basis": ("相对：组合层净超额 >%.2fpp/期（对照过门槛 ⇒ 具判别力）" % (GATE_EXCESS * 100)
                           if gate_disc else
                           "★绝对口径：年化>0 且 夏普>0.5（等权基准窗口内极强，对照 turn_low 也跑输 "
                           "⇒ 超额门槛不具判别力）"),
            "pass": bool(eng and not deg_dir and (
                eng["excess_per_period"] > GATE_EXCESS if gate_disc
                else (m.get("annual_return", 0) > 0 and m.get("sharpe", 0) > 0.5)))}

        # ---- ④附 分档前瞻收益（★不进判据，只解释 IC 与组合层为何背离）----
        rec["step4"]["decile"] = _decile_fwd(fs_w, fwd, TOPN)

        # ---- ⑤ 分年度 + holdout ----
        yearly = {}
        if eng:
            net, bench = eng["net"], eng["bench"]
            for y, g in net.groupby(pd.Index([str(d)[:4] for d in net.index])):
                bb = bench.reindex(g.index)
                yearly[y] = {"excess_pp": round(float((1 + g).prod() - (1 + bb).prod()) * 100, 2),
                             "days": int(len(g))}
        hold = yearly.get("2026", {}).get("excess_pp")
        insample = [v["excess_pp"] for y, v in yearly.items() if y != "2026"]
        base = float(np.mean(insample)) if insample else float("nan")
        keep = (hold / base) if (hold is not None and base == base and base > 0) else None
        worst = min([v["excess_pp"] for v in yearly.values()], default=None)
        worst_y = min(yearly, key=lambda y: yearly[y]["excess_pp"]) if yearly else None
        worst_ok = bool(worst is not None and (floor_eff is None or worst >= floor_eff))
        rec["step5"] = {"by_year": yearly, "holdout_2026_pp": hold,
                        "in_sample_mean_pp": round(base, 2) if base == base else None,
                        "keep_rate": round(keep, 3) if keep is not None else None,
                        "worst_year": worst_y, "worst_year_pp": worst,
                        "worst_year_floor_pp": (round(floor_eff, 2) if floor_eff is not None else None),
                        "worst_year_basis": floor_basis, "worst_year_source": floor_src,
                        "worst_year_ok": worst_ok,
                        "pass": bool(hold is not None and hold > 0 and worst_ok
                                     and (keep is None or keep >= GATE_KEEP))}

        # ---- ⑥ 全曲线 w 扫描 ----
        wscan = {}
        tl = _rank(b_tl)
        for w in [round(x * 0.1, 1) for x in range(0, 11)]:
            sc = w * fs_w + (1 - w) * tl
            e = _engine(bw["close"], bw["open"], bw["high"], bw["low"], sc, TOPN, REBALANCE, b_start)
            wscan[str(w)] = round(e.get("excess_per_period", 0) * 100, 3) if e else None
        plate = [float(k) for k, v in wscan.items() if v is not None and v > GATE_EXCESS * 100]
        base0 = wscan.get("0.0")
        pos = [v for k, v in wscan.items() if v is not None and float(k) > 0]
        best_pos = max(pos) if pos else None
        plate_pos = [k for k in plate if k > 0]
        dilutes = bool(base0 is not None and best_pos is not None and best_pos <= base0)
        rec["step6"] = {"w_excess_pp": wscan, "platform_w": plate, "platform_w_positive": plate_pos,
                        "anchor_w0_pp": base0, "best_positive_w_pp": best_pos,
                        "dilutes_anchor": dilutes,
                        "marginal_gain_pp": (round(best_pos - base0, 3)
                                             if (base0 is not None and best_pos is not None) else None),
                        "pass": bool(len(plate_pos) >= 3 and best_pos is not None
                                     and base0 is not None and best_pos > base0)}

        # ---- ⑦ 正交性 ----
        ortho = _xs_corr(fw, anchors["turn_low20"].reindex(index=fw.index, columns=fw.columns))
        rec["step7"] = {"corr_turn_low": round(ortho, 3) if ortho == ortho else None,
                        "pass": bool(ortho == ortho and abs(ortho) < GATE_ORTHO)}

        # ---- ⑧ 容量/可交易性 ----
        cap = _capacity(bw["close"], bw["open"], bw["high"], fs_w, TOPN)
        rec["step8"] = dict(cap)
        rec["step8"]["pass"] = bool(cap.get("unbuyable_ratio") is None
                                    or cap["unbuyable_ratio"] <= 0.35)
        rec["_engine"] = eng

        gates = {("step%d" % i): rec["step%d" % i]["pass"] for i in range(1, 9)}
        gates["step2b"] = rec["step2b"]["pass"]
        rec["gates"] = gates
        _deg = rec["step4"].get("direction_degenerate")
        _abs_ok = bool((rec["step4"].get("annual_return") or 0) > 0
                       and (rec["step4"].get("sharpe") or 0) > 0.5)
        rec["verdict"] = ("✅通过（candidate；可进下一步人工评审）" if all(gates.values())
                          else ("🟡观察（ICIR 双口径达标 + 去重/正交干净 + 绝对口径达标，"
                                "但组合层超额或分年未过）"
                                if (gates.get("step2") and gates.get("step2b") and gates.get("step3")
                                    and gates.get("step7") and _abs_ok and not _deg)
                                else "❌淘汰"))
        rec["absolute_ok"] = _abs_ok
        _engines[name] = rec.pop("_engine", None)
        report["factors"][name] = rec
        print("  %-24s ICIR=%s/非重叠 %s 去重max=%s 净超额/期=%spp 正交=%s → %s"
              % (name, rec["step2"]["icir"], rec["step2b"]["icir"], rec["step3"]["max_abs_corr"],
                 rec["step4"]["excess_per_period_pp"], rec["step7"]["corr_turn_low"], rec["verdict"]))

    # ---- ⑨ 归档 ----
    dry = bool(getattr(args, "dry_run", False))
    # ★--out-dir / --archive-dir：缺省仍是仓内规范目录（output/factor_pool、output/backtest_archive），
    #   便于 (a) dry-run 只算不落库、(b) 本机沙箱对 output/ 下的**进程写**有限制时用 _tmp 中转。
    #   ★本机实测（2026-10-06）：output/ 会被**进程级**沙箱拒绝（Windows 文件权限本身正常 ——
    #   `diagnose-windows-sandbox-acl.ps1` 判定 NOT_THIS_CLASS、MY_RIGHTS=[FullControl]），
    #   而**同一路径**用 HARNESS 的文件写工具可以写 ⇒ 属宿主沙箱的进程豁免问题，不是仓内问题。
    out_dir = (Path(args.out_dir) if getattr(args, "out_dir", "")
               else ((BASE / "_tmp" / "retail_sent_dryrun") if dry else OUT))
    arc_dir = Path(args.archive_dir) if getattr(args, "archive_dir", "") else None
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    jp = out_dir / ("retail_sentiment_nine_step_%s.json" % ts)
    mp = out_dir / ("研究_散户情绪量化九步验证_%s.md" % ts)

    archived = []
    for name, rec in report["factors"].items():
        eng = _engines.get(name)
        if not eng or dry:
            continue
        try:
            v = archive(eng["net"], params={"name": "%sTop%d" % (FACTORS[name]["cn"], TOPN),
                                            "strategy": "retail_sent_%s" % name, "topn": TOPN,
                                            "stocks": len(codes),
                                            "start": str(eng["net"].index[0])[:10],
                                            "end": str(eng["net"].index[-1])[:10]},
                        benchmark=eng["bench"], name="retail_sent_%s_t%d" % (name, TOPN),
                        category="因子", factors=[name],
                        verdict=grade_verdict(compute_metrics(eng["net"])), save_html=False,
                        out_dir=arc_dir)
            archived.append(str(v))
        except Exception as e:
            archived.append("archive-ERR %s: %s" % (type(e).__name__, str(e)[:100]))

    def _note_text(nm, rc):
        return " ".join([FACTORS[nm]["logic"], "九步：%s" % rc["verdict"],
                         "ICIR=%s（非重叠 %s，t=%s）" % (rc["step2"]["icir"], rc["step2b"]["icir"],
                                                        rc["step2b"]["t"]),
                         "净超额/期=%spp（★中位口径=%spp，差=%spp；判据走均值口径）"
                         % (rc["step4"]["excess_per_period_pp"], rc["step4"].get("excess_median_pp"),
                            rc["step4"].get("excess_median_gap_pp")),
                         "最差年 %s=%spp（下限 %spp，判据 %s，source=%s）"
                         % (rc["step5"].get("worst_year"), rc["step5"].get("worst_year_pp"),
                            rc["step5"].get("worst_year_floor_pp"), rc["step5"].get("worst_year_basis"),
                            rc["step5"].get("worst_year_source")),
                         "窗口 %s~%s" % (report["signal_window"][0], report["signal_window"][1])])

    reg_info = []
    if dry:
        reg_info.append({"skipped": "dry-run：未写回测归档、未登记因子池"})
    else:
        try:
            from factors.pool.registry import FactorRegistry
            reg = FactorRegistry()
            for name, rec in report["factors"].items():
                created = reg.register(name=name, family=FACTORS[name]["family"], kind="cross_sectional",
                                       source="factors/retail_sentiment_factors.py（散户情绪第十三批）",
                                       freq="daily", direction=int(rec["step2"]["direction"]),
                                       note=_note_text(name, rec))
                if not created:
                    cur = reg.get(name) or {}
                    if cur.get("locked"):
                        reg_info.append({"name": name, "created": False, "note_refresh": "skipped：locked"})
                    else:
                        reg.set_status(name, cur.get("status") or "candidate", note=_note_text(name, rec))
                        reg_info.append({"name": name, "created": False, "note_refresh": "ok"})
                if hasattr(reg, "update_score"):
                    reg.update_score(name, score=rec["step2"]["icir"], status="candidate", detail=rec)
                reg_info.append({"name": name, "created": bool(created), "status": "candidate"})
        except Exception as e:
            reg_info.append({"error": "%s: %s" % (type(e).__name__, str(e)[:120])})

    report["artifacts"] = {"json": str(jp), "md": str(mp), "out_dir": str(out_dir),
                           "archive_dir": (str(arc_dir) if arc_dir else "（默认 output/backtest_archive）"),
                           "backtest_archive": archived, "registry": reg_info}
    jp.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    mp.write_text(_render_md(report), encoding="utf-8")

    n_pass = sum(1 for r in report["factors"].values() if r["verdict"].startswith("✅"))
    print("\n[9] 归档：%s" % jp)
    print("    报告：%s" % mp)
    print("    回测归档 %d 份；池登记 %s" % (len(archived), reg_info))
    print("    通过 %d/%d（全部 candidate，未 active）；用时 %.0fs"
          % (n_pass, len(report["factors"]), time.time() - t0))
    return report


def _render_md(rep):
    w = rep["signal_window"]
    L = ["# 研究_散户情绪量化 · 九步入池验证（%s）" % rep["generated_at"], "",
         "- 来源：%s" % rep["source"],
         "- 配置：%s（席位名单/门槛/因子开关全在配置文件里，代码不硬编码）" % rep["config"],
         "- 评估窗口：**%s ~ %s**（ICIR 与组合层**同窗口**，可比可复算）" % (w[0], w[1]),
         "- 面板：%d 交易日 × %d 只（%s ~ %s）"
         % (rep["panel"]["days"], rep["panel"]["stocks"], rep["panel"]["start"], rep["panel"]["end"]),
         "- 池：**%s**（mode=%s）→ 散户情绪在**中小盘**与**大盘**上分池判定"
         % (rep.get("pool", {}).get("desc", "2020-12 流通市值前 N"),
            rep.get("pool", {}).get("mode", "circ_mv")),
         "- 组合层口径：%d 交易日调仓 / Top%d / 成本 每次全换仓 %.2f%%"
         % (rep["params"]["rebalance"], rep["params"]["topn"], rep["params"]["cost_per_rebalance"] * 100),
         "- ★**对照（管线自证）**：%s → 每期净超额 %spp、年化 %s、夏普 %s"
         % (rep["control"]["name"], rep["control"]["excess_per_period_pp"],
            rep["control"]["annual_return"], rep["control"]["sharpe"]),
         "- ★**同口径锚点**：%s → 分年 %s、最差年 %spp"
         % (rep["anchor_same_caliber"]["name"], rep["anchor_same_caliber"]["by_year"],
            rep["anchor_same_caliber"]["worst_year_pp"]),
         "- ★**门槛集**：%s" % rep.get("gate_set"),
         "- ★**入池纪律**：全部因子登记状态 = candidate（未过决策链审批不得 active）", "",
         "## 结论总表", "",
         "| 因子 | 机制 | 中文 | ICIR | 非重叠ICIR | 方向 | 去重max | 净超额/期 | holdout2026 | 最差年(pp) | 正交(turn_low) | 判定 |",
         "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|"]
    for n, r in rep["factors"].items():
        L.append("| %s%s%s | %s | %s | %s | %s | %+d | %s | %spp | %spp | %s | %s | %s |"
                 % (BT, n, BT, r.get("mechanism"), r["cn"], r["step2"]["icir"],
                    r["step2b"]["icir"], r["step2"]["direction"], r["step3"]["max_abs_corr"],
                    r["step4"]["excess_per_period_pp"], r["step5"]["holdout_2026_pp"],
                    r["step5"].get("worst_year_pp"), r["step7"]["corr_turn_low"], r["verdict"]))
    L += ["", "## 逐步明细", ""]
    for n, r in rep["factors"].items():
        L += ["### %s%s%s — %s（机制 %s）" % (BT, n, BT, r["cn"], r.get("mechanism")), "",
              "- **机制/预期**：%s" % r.get("expect"),
              "- **① 数据审计**：分年覆盖率 %s；最低 %s；有信号日 %s/%s；日均不同取值 %s（%s）"
              % (r["step1"]["coverage_by_year"], r["step1"]["coverage_min"],
                 r["step1"]["days_with_signal"], r["step1"]["days_total"],
                 r["step1"]["avg_nunique"], "过" if r["step1"]["pass"] else "不过"),
              "- **② ICIR**：IC 均值 %s / ICIR %s / t=%s / 胜率 %s；分年 %s；翻转=%s（%s）"
              % (r["step2"]["ic_mean"], r["step2"]["icir"], r["step2"]["t"], r["step2"]["ic_win_rate"],
                 r["step2"]["by_year"], r["step2"]["year_flip"], "过" if r["step2"]["pass"] else "不过"),
              "- **②b 非重叠 ICIR**：%s（n=%s，t=%s，胜率 %s）—— %s ⇒ %s"
              % (r["step2b"]["icir"], r["step2b"]["n"], r["step2b"].get("t"),
                 r["step2b"].get("ic_win_rate"), r["step2b"]["note"],
                 "过" if r["step2b"]["pass"] else "★不过"),
              "- **③ 去重**：与锚点相关 %s（max %s）" % (r["step3"]["corr"], r["step3"]["max_abs_corr"]),
              "- **④ 组合层 T+1**：每期净超额 **%spp**、年化 %s、夏普 %s、回撤 %s、调仓 %s 次；"
              "并列比 方向 %s / 反向 %s%s；门槛依据「%s」"
              % (r["step4"]["excess_per_period_pp"], r["step4"]["annual_return"], r["step4"]["sharpe"],
                 r["step4"]["max_drawdown"], r["step4"]["n_rebalance"],
                 r["step4"]["tie_ratio_direction"], r["step4"]["tie_ratio_opposite"],
                 ("；★**方向一致组合退化** ⇒ 该数字不可作为证据"
                  if r["step4"].get("direction_degenerate") else ""), r["step4"]["gate_basis"]),
              "- **④附 分档前瞻（20日、无成本）**：%s；Top20 均值 %spp vs 全截面均值 %spp"
              "（★IC 与组合层背离时看这里：分档单调 = 信号整体有效但尾部失效）"
              % (r["step4"].get("decile", {}).get("by_decile_pp"),
                 r["step4"].get("decile", {}).get("top20_mean_20d_pp"),
                 r["step4"].get("decile", {}).get("all_mean_20d_pp")),
              "- **⑤ 分年/holdout**：%s；holdout 2026 = %spp，保持率 %s；★最差年 %s = %spp"
              "（判据 %s，下限 %spp ⇒ %s）"
              % (r["step5"]["by_year"], r["step5"]["holdout_2026_pp"], r["step5"]["keep_rate"],
                 r["step5"].get("worst_year"), r["step5"].get("worst_year_pp"),
                 r["step5"].get("worst_year_basis"), r["step5"].get("worst_year_floor_pp"),
                 "过" if r["step5"].get("worst_year_ok") else "★不过"),
              "- **⑥ w 扫描**：%s；平台 w=%s（仅 w>0 计数 %s）；纯锚点 w=0 = %spp vs w>0 最优 %spp（边际 %spp）%s"
              % (r["step6"]["w_excess_pp"], r["step6"]["platform_w"], r["step6"]["platform_w_positive"],
                 r["step6"]["anchor_w0_pp"], r["step6"]["best_positive_w_pp"],
                 r["step6"]["marginal_gain_pp"],
                 "；★只是稀释锚点 ⇒ 判否" if r["step6"].get("dilutes_anchor") else ""),
              "- **⑦ 正交性**：与 turn_low 相关 %s（门槛 <0.3）" % r["step7"]["corr_turn_low"],
              "- **⑧ 容量**：入选 %s 次、一字板不可买 %s（%s）"
              % (r["step8"].get("picks"), r["step8"].get("unbuyable"), r["step8"].get("unbuyable_ratio")),
              "- **⑨ 判定**：%s；门槛 %s" % (r["verdict"], r["gates"]), ""]
    L += ["## 边界与未做（必须与结论同页）", "",
          "1. 面板宇宙 = **%s**（%d 只）；★2020-12 截面 + 要求 2020-06~2025-12 有 ≥1000 日数据 "
          "⇒ 存在**幸存者偏差**，且结论**不可外推到微盘/退市股**。"
          % (rep.get("pool", {}).get("desc", "2020-12 流通市值前 N"), rep.get("pool", {}).get("n", 0)),
          "2. 数据起点：finance_ext.holder_num **2016-03-31**、gdhs **2013-03-31**、"
          "lhb_dept_daily **2018-01-02**、mf_stock_daily **2015-01-05**、margin_stock **2010-03-31**；"
          "评估窗口自 2021-01-01 起 ⇒ 均在覆盖范围内，但 **2015-2016 杠杆牛/熔断段不在样本内**。",
          "3. 股东户数是**季度**数据：日频 IC 序列高度重叠 ⇒ 判定用第 2b 步的**非重叠 ICIR**，"
          "两条口径都已在表中列出。",
          "4. 龙虎榜是**事件域**（历史仅 6,323 只登榜过）⇒ M4 族未上榜写 0，截面大量并列；"
          "tie_ratio_* 退化诊断的读数**本身是结论的一部分**，已逐因子列出。",
          "5. ★**R3 新增两条通道的口径边界（与结论同页）**："
          "① **中小单净额 = −主力净额**（成交对手盘恒等式）—— 本机 `mf_stock_daily` **没有** "
          "small_net/mid_net 列（源侧自述「个股只有主力+特大单两档」），"
          "所以「散户」是**中小单合并口径的代理**，不是账户级散户标识；"
          "`moneyflow.db::moneyflow_daily` 的 small_net 仍 100% NULL（那条路依然是死的）。"
          "② **两融 ≠ 纯散户**：融资盘以散户/游资为主但含机构，融券端在 A 股主要是机构对冲；"
          "③ 两融表 **同 (code,date) 存在完全重复行**，已先 dedup 再求和（不去重会成倍放大）；"
          "④ 日频资金流/两融均**盘后披露**，信号一律 **shift(1)**；"
          "⑤ 成交额分母取自 `mf_stock_daily.amount`（实测约 2% 缺失，留 NaN 不填 0）。",
          "6. 本轮**仍未做**（数据边界内不可做，如实登记）：①股吧/互动易人气榜 —— hot_rank.db "
          "仅 **2026-09-01 起约 2 个月**；②交易所「中小投资者」分类披露 —— lhb_dept_daily 内仅 "
          "**595 只 / 1,678 行**（2020-08-27 起），稀疏到不能做横截面；③股东户数/十大流通股东的"
          "**自然人身份**需要姓名规则判别（本轮未接入）。",
          "", "（生成：validation/retail_sentiment_nine_step.py；JSON=%s）"
          % rep.get("artifacts", {}).get("json", "（见 output/factor_pool/）")]
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser(description="散户情绪因子族九步入池验证链")
    ap.add_argument("--factors", default="", help="逗号分隔（默认全部）")
    ap.add_argument("--stocks", type=int, default=300)
    ap.add_argument("--pool", default="circ_mv", choices=["circ_mv", "small_cap"],
                    help="circ_mv=流通市值前 N（默认，R1/R2 口径）；small_cap=跳过前 --pool-skip 名后取 N 只")
    ap.add_argument("--pool-skip", type=int, default=300, help="small_cap 池跳过的头部数量（默认 300）")
    ap.add_argument("--start", default="2021-01-01")
    ap.add_argument("--end", default="")
    ap.add_argument("--dry-run", action="store_true",
                    help="只算不落库（JSON/MD 写 _tmp/retail_sent_dryrun/）")
    ap.add_argument("--out-dir", default="", help="报告 JSON/MD 目录（缺省 output/factor_pool）")
    ap.add_argument("--archive-dir", default="", help="回测归档目录（缺省 output/backtest_archive）")
    ap.add_argument("--worst-year-floor-pp", default=None, metavar="数值|null|anchor")
    args = ap.parse_args()
    r = run(args)
    return 0 if r.get("factors", r) else 2


if __name__ == "__main__":
    sys.exit(main())
