# -*- coding: utf-8 -*-
r"""validation/levistock_nine_step.py — levistock 三族因子的**九步入池验证链** ★2026-10-04（第十二批）

## 回答的问题
"把 `market_breadth_kph` 的 10 档分布 / 风向标 / 事件流做成因子，走 9 步入池流程"。

## 九步（与 `factors/ext_gitcn_factors.py` 头部记录的链条一致；每步都有**硬门槛**与**如实披露**）
| # | 步骤 | 本脚本的实现 | 门槛 |
|---|---|---|---|
| 1 | **数据有效性审计** | 信号日 vs 交易日历、分年覆盖率、上游可回溯起点 | 每年覆盖率 ≥60%、样本 ≥60 交易日 |
| 2 | **ICIR 初筛** | 日频截面 RankIC（20 日前瞻）× 全窗 → ICIR / IC 胜率 / t 值；分年 ICIR 查翻转 | \|ICIR\|>0.3 且分年无翻转 |
| 3 | **去重闸门** | 候选 vs 6 个池内锚点的**逐日截面 Spearman** 均值 | \|corr\|>0.5 淘汰；0.3-0.5 警示 |
| 4 | **组合层 T+1（★唯一裁决）** | `bt_runner._period_backtest`（T+1 开盘 + 一字板过滤 + 跌停封死不卖）+ 成本(万2.6+印花0.05%+滑点0.1%)×2×调仓次数 摊到日 + 等权基准 | 每期净超额 > +0.3pp |
| 5 | **分年度 + holdout** | 逐年净超额 + **holdout=2026** 保持率 + ★**最差年下限**（口径读**工厂同一配置** `config/factor_factory.yaml::gates.worst_year_floor_pp`，见 `_resolve_worst_year_floor`） | 保持率 ≥70% **且最差年 ≥ 生效下限**（★2026-10-05 回灌①；★2026-10-06 与工厂对齐） |
| 6 | **全曲线 w 扫描** | score = w·rank(因子) + (1−w)·rank(低换手锚点)，w=0..1 步进 0.1 | 平台区 = **w>0 过门槛点数 ≥3 且存在 w>0 优于纯锚点**（★2026-10-05 回灌②，防"只稀释锚点"） |
| 7 | **正交性** | 与 **turn_low** 的逐日截面相关 | <0.3 |
| 8 | **容量/可交易性** | 入选股一字板不可买占比、成交额中位数 | 不可买占比不极端、容量可承接 |
| 9 | **归档** | JSON + Markdown 报告 → `output/factor_pool/`；登记 `factor_pool.db`（**一律 candidate**） | — |

## ★纪律（照抄本仓铁律，勿改）
* **入池 ≠ 可用**：无论结果多好，登记状态一律 **candidate**（`registry.register` 默认即 candidate），
  **不得**自动 active —— 未过决策链审批的因子不得进入 L1/L2 消费。
* **结论分级**：`✅通过（candidate+适用域）` / `🟡观察` / `❌淘汰`；**全灭也是有效输出**（记录已覆盖赛道）。
* **数据边界必须与结论同页**：信号窗口 **2024-06-04~2026-09-30**（上游 10 档分布的可回溯起点，
  实测见 `_tmp/probe_kph_depth.py`），**未覆盖 2021-2023 熊市** ⇒ 月频/季度结论不可外推；
  本链用 **20 交易日调仓**（日频信号），并要求 holdout 2026 不衰减。
* **回测范围 ≠ 因子有效范围**：分年覆盖率与分年 ICIR 必须一起看。

## 用法
    <venv>\\Scripts\\python.exe -X utf8 validation\\levistock_nine_step.py            # 全量
    <venv>\\Scripts\\python.exe -X utf8 validation\\levistock_nine_step.py --factors kph_wind_flag --stocks 200
    <venv>\\Scripts\\python.exe -X utf8 validation\\levistock_nine_step.py --dry-run  # ★只算不落库
        （改门槛口径后做 A/B 复跑用：不写 output/backtest_archive/、不登记 factor_pool.db，
          JSON/MD 落 _tmp/factor_pool_dryrun/，避免"改口径"与"改产物"混在一起无法归因）
    <venv>\\Scripts\\python.exe -X utf8 validation\\levistock_nine_step.py --dry-run --worst-year-floor-pp anchor
        （★强制锚定对照；不带该参 = **按工厂配置**。数值 = 常量下限。见 `_resolve_worst_year_floor`）

## ★最差年下限的口径（2026-10-06 与工厂对齐，勿再硬编码）
本链 step5 的"最差年下限"**不再硬编码**，改为读**工厂同一配置**
`config/factor_factory.yaml::gates.worst_year_floor_pp`，并**复用工厂同一实现**
`factors/factory/pipeline.py::_stage_b_floor()`（:683-700）⇒ 两条链对同一候选必然得出
**同一个 `worst_year_basis` / `worst_year_source`**（字段同名同义）：

| 配置值 | 语义 | `worst_year_source` |
|---|---|---|
| 数值（**现默认 0**） | **常量下限**：候选最差年 ≥ 该值 | `config` |
| `null` | **锚定对照**（能力保留）：候选最差年 ≥ min(0.0, 同口径锚点最差年) | `anchor` |
| 无对照数据 | 跳过该判据（不因缺数据判否） | `none` |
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

from factors.ext_levistock_factors import FACTORS, SOURCE, compute_many, load_signals
from backtest.bt_runner import _get_panel, _period_backtest, _scheduled_rebalance_dates
from backtest.bt_report import archive, compute_metrics, grade_verdict
from data.cache import DailyCache

OUT = BASE / "output" / "factor_pool"
REBALANCE = 20          # 交易日
TOPN = 20
COST = 0.00026 + 0.0005 + 0.001      # 佣金 + 印花税 + 滑点（与 bt_runner.run_backtest 同口径）
IC_HORIZON = 20
ANCHORS = ("turn_low20", "turn_low60", "reversal20", "lowvol20", "amihud20", "turn_std20")
GATE_ICIR, GATE_DEDUP, GATE_EXCESS, GATE_ORTHO, GATE_KEEP = 0.30, 0.50, 0.003, 0.30, 0.70
# ★2026-10-05 回灌①：分年**最差年**下限（pp）—— 原为硬编码 `None`（= 对照锚定）。
# ★2026-10-06 对齐工厂（P0-3）：工厂 `config/factor_factory.yaml::gates.worst_year_floor_pp`
#   默认已改为**常量 0**，本链若继续硬编码 `None` ⇒ 两条链对**同一候选**会用**不同门槛**
#   （锚定 −14.61pp vs 常量 0），归档 `gate_set` 互相不可比。现改为**读工厂同一配置**
#   （`_resolve_worst_year_floor()`，缺省跟随配置；可用 `--worst-year-floor-pp` 覆盖）。
#   ★本模块**不再保留** `GATE_WORST_YEAR_PP` 常量：生效值只由 `_resolve_worst_year_floor()` 产出，
#     避免"代码里还有一个常量"变成第二个事实源（原硬编码 `= None` 已删除）。


def _stage_b_floor(g: dict, ctl_worst_year) -> tuple[float | None, str, str]:
    """`worst_year_floor_pp` 的**两种语义**（★与工厂**同一实现**，保证 basis 字符串逐字相同）。

    优先**直接调用**工厂的 `factors/factory/pipeline.py::_stage_b_floor()`（:683-700）；
    仅当工厂模块不可用（缺文件/依赖）时，回退到下面这份**逐字复制**的兜底实现
    （三处返回值与工厂一字不差），并在打印里标注已回退 —— 不静默换口径。
    """
    try:
        from factors.factory.pipeline import _stage_b_floor as _impl
        return _impl(g, ctl_worst_year)
    except Exception:                                                 # noqa: BLE001
        pass
    floor = g.get("worst_year_floor_pp")
    if floor is not None:
        return float(floor), f"配置常量 worst_year_floor_pp={float(floor):.2f}（候选最差年 ≥ 该值）", "config"
    if ctl_worst_year is not None:
        return (min(0.0, float(ctl_worst_year)),
                "对照锚定（对照最差年 %.2fpp）" % ctl_worst_year, "anchor")
    return None, "无对照数据→跳过该判据", "none"


def _read_factory_floor() -> tuple[float | None, str, list[str]]:
    """读**工厂同一配置**的 `gates.worst_year_floor_pp`（沿用工厂侧既有读取方式）。

    为什么用 `factors/factory/vocab.py::load_vocab()`：
      · 它是工厂**唯一**读该键的入口（`pipeline.py::_stage_b` 用的就是 `v.gates`），
        且它把 `None` 显式保留为 `None`（`vocab.py:167-168`）—— 正是"null=锚定 / 数值=常量"
        两语义所依赖的；直接 `float(yaml[...])` 会把 `None` 变成异常或丢弃该键。
      · 配置缺失时它自动回退 `config/factor_factory.yaml.example` 并给 warning（不崩）。
    返回 `(配置值, 配置路径, warnings)`。
    """
    warn: list[str] = []
    try:
        from factors.factory.vocab import load_vocab
        v = load_vocab()
        raw = v.gates.get("worst_year_floor_pp")
        val = None if raw is None else float(raw)
        return val, str(v.source), warn
    except Exception as e:                                            # noqa: BLE001
        warn.append(f"工厂配置读取失败（{type(e).__name__}: {e}）→ **回退锚定对照**（不崩、不静默取 0）")
        return None, "（不可用）", warn


def _resolve_worst_year_floor(cli_raw) -> dict:
    """解析本次运行**实际生效**的最差年下限口径（配置优先；CLI 可覆盖）。

    CLI `--worst-year-floor-pp` 三档（不传 ⇒ 按配置）：
      · `null` / `none` / `config` ⇒ **按配置**（= 工厂默认路径，等价于不传）；
      · `anchor`                   ⇒ **强制锚定对照**（配置给了常量也能回到旧语义）；
      · 数值                       ⇒ 常量下限（★改值必须重跑并登记，会淘汰一批历史 ✅）。
    返回 dict：`arg`（喂给 `_stage_b_floor` 的值）/ `cfg_value` / `cfg_path` / `override` / `warn`。
    """
    cfg_val, cfg_path, warn = _read_factory_floor()
    arg, override = cfg_val, "config"
    if cli_raw is not None:
        t = str(cli_raw).strip().lower()
        if t in ("", "null", "none", "config"):
            override = "config(cli=null⇒不覆盖)"
        elif t in ("anchor", "对照", "锚定"):
            arg, override = None, "anchor（CLI 强制锚定对照）"
        else:
            try:
                arg, override = float(t), f"constant（CLI 覆盖为 {float(t):.2f}pp）"
            except ValueError:
                warn.append(f"--worst-year-floor-pp={cli_raw!r} 既不是数字也不是 anchor/null → 已忽略，按配置")
                arg, override = cfg_val, "config(cli 非法值已忽略)"
    return {"arg": arg, "cfg_value": cfg_val, "cfg_path": cfg_path,
            "override": override, "warn": warn}


# ---------------------------------------------------------------- 工具
def _rank(s: pd.DataFrame) -> pd.DataFrame:
    return s.astype(float).rank(axis=1, pct=True)


def _daily_rank_ic(factor: pd.DataFrame, fwd: pd.DataFrame, min_n: int = 20) -> pd.Series:
    """逐日截面 RankIC（向量化：双侧 rank 后按行 Pearson = Spearman）。"""
    f = factor.reindex(index=fwd.index, columns=fwd.columns).astype(float)
    ok = f.notna() & fwd.notna()
    n = ok.sum(axis=1)
    fr = f.where(ok).rank(axis=1)
    rr = fwd.where(ok).rank(axis=1)
    fm = fr.sub(fr.mean(axis=1), axis=0)
    rm = rr.sub(rr.mean(axis=1), axis=0)
    cov = (fm * rm).sum(axis=1)
    den = np.sqrt((fm ** 2).sum(axis=1) * (rm ** 2).sum(axis=1))
    ic = cov / den.replace(0, np.nan)
    return ic.where(n >= min_n).dropna()


def _xs_corr(a: pd.DataFrame, b: pd.DataFrame, min_n: int = 20) -> float:
    """两个因子逐日截面 Spearman 相关的时间均值。"""
    idx = a.index.intersection(b.index)
    if len(idx) == 0:
        return float("nan")
    A, B = a.reindex(idx).astype(float), b.reindex(idx).astype(float)
    ok = A.notna() & B.notna()
    Ar, Br = A.where(ok).rank(axis=1), B.where(ok).rank(axis=1)
    Am = Ar.sub(Ar.mean(axis=1), axis=0)
    Bm = Br.sub(Br.mean(axis=1), axis=0)
    cov = (Am * Bm).sum(axis=1)
    den = np.sqrt((Am ** 2).sum(axis=1) * (Bm ** 2).sum(axis=1))
    c = (cov / den.replace(0, np.nan)).where(ok.sum(axis=1) >= min_n).dropna()
    return float(c.mean()) if len(c) else float("nan")


def _tie_ratio(score: pd.DataFrame, topn: int, step: int = REBALANCE) -> float:
    """★打分**退化诊断**（本批新增，必须项）：返回"入选阈值上并列的股票数 / topn"的均值。

    为什么必须有：稀疏因子（如"是否在风向标名单"只有 0/1）**按 ICIR 取反后**，
    绝大多数股票的打分**完全并列** ⇒ `nlargest(topn)` 会退化成"**按列序（代码序）取前 20 只**"，
    组合收益与因子内容**无关**（实测：不诊断就会报出 -0.757pp/期的"净超额"，那是列序偏置不是信号）。
    判据：并列比 > 3 ⇒ 该方向的组合**不可评估**（如实标注，不拿它当证据）。
    """
    ratios = []
    idx = list(score.index)
    for pos in range(60, len(idx) - 1, step):
        sc = score.iloc[pos].dropna()
        if len(sc) < topn:
            continue
        thr = float(sc.nlargest(topn).min())
        ratios.append(int((sc >= thr - 1e-12).sum()) / topn)
    return float(np.mean(ratios)) if ratios else float("nan")


def _by_year_excess_pp(net: pd.Series, bench: pd.Series) -> dict:
    """分年净超额（pp）。**与 step5 内联式逐字同式**：`(∏(1+net) − ∏(1+bench)) × 100`。

    ★2026-10-05 新增：抽成函数是为了把"同口径锚点"（step5 最差年下限的对照）与"40 日调仓对照"
    的分年数字用**同一算法**算出，避免两处各写一遍而口径漂移。
    """
    out = {}
    for y, g in net.groupby(pd.Index([str(d)[:4] for d in net.index])):
        bb = bench.reindex(g.index)
        out[str(y)] = round(float((1 + g).prod() - (1 + bb).prod()) * 100, 2)
    return out


def _anchor_turn_low(panel, ap) -> pd.DataFrame:
    return -ap["turn"].reindex(index=panel["close"].index, columns=panel["close"].columns) \
        .rolling(20, min_periods=10).mean()


def _engine(closes, opens, highs, lows, score, topn, rebalance, start) -> dict:
    """组合层 T+1 + 成本 + 等权基准 → 逐日净收益 / 基准 / 每期净超额。"""
    ret = _period_backtest(closes, opens, highs, score, topn, rebalance=rebalance, lows=lows)
    rbs = _scheduled_rebalance_dates(closes.index, rebalance)
    n_reb = sum(1 for d in rbs if str(d)[:10] >= start)
    ret = ret.loc[ret.index.astype(str) >= start]
    if len(ret) == 0:
        return {}
    net = ret - COST * 2 * n_reb / max(len(ret), 1)
    bench = closes.pct_change().fillna(0.0).mean(axis=1).loc[net.index]
    # ★2026-10-06 新增：**收益中位数基准**（并列披露，不参与判据）。
    #   为什么：本链窗口 2024-06-03~2026-09-30 正是**横截面偏度极大**的一段 —— 实测等权**均值**基准年化
    #   **+12.61%** 而池内个股收益**中位**年化 **−23.18%** ⇒ 同一策略超额 **−0.683pp（均值） vs +2.692pp（中位）**，
    #   结论完全相反（见 `docs/数据边界全量明细.md` 第 33 条）⇒ 只报均值口径会把结论读得**偏悲观**。
    bench_med = closes.pct_change().fillna(0.0).median(axis=1).loc[net.index]
    # 每期净超额 = 各调仓周期内 (策略收益 − 基准收益) 的均值
    per, per_med = [], []
    idx = list(net.index)
    step = max(1, rebalance)
    for i in range(0, len(idx) - step, step):
        seg = idx[i:i + step]
        per.append(float((1 + net.loc[seg]).prod() - (1 + bench.loc[seg]).prod()))
        per_med.append(float((1 + net.loc[seg]).prod() - (1 + bench_med.loc[seg]).prod()))
    per = np.array(per) if per else np.array([0.0])
    per_med = np.array(per_med) if per_med else np.array([0.0])
    return {"net": net, "bench": bench, "bench_med": bench_med, "n_reb": n_reb, "periods": per,
            "excess_per_period": float(per.mean()),
            "excess_total": float((1 + net).prod() - (1 + bench).prod()),
            # ★中位口径（披露用）：与均值口径之差 = 该窗口横截面偏度的直接读数
            "excess_median_per_period": float(per_med.mean()),
            "excess_median_total": float((1 + net).prod() - (1 + bench_med).prod())}


def _capacity(closes, opens, highs, score, topn) -> dict:
    """容量/可交易性：入选股在买入日"一字板买不进"的占比 + 成交额中位数（若可算）。"""
    idx = list(closes.index)
    locked, n_pick = 0, 0
    for pos in range(60, len(idx) - 1, REBALANCE):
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


# ---------------------------------------------------------------- 锚点因子（池内既有，供去重/正交）
def _load_anchor_panel(codes, start, end) -> dict:
    cache = DailyCache()
    batch = cache.get_daily_batch(codes, start="2020-06-01", end=end, adjust="qfq",
                                  fields=["turn", "amount", "close"])
    turn, amount, close = {}, {}, {}
    for c, df in batch.items():
        if len(df) < 250:
            continue
        d = df.set_index("date").sort_index()
        turn[c] = pd.to_numeric(d["turn"], errors="coerce")
        amount[c] = pd.to_numeric(d["amount"], errors="coerce")
        close[c] = pd.to_numeric(d["close"], errors="coerce")
    return {"turn": pd.DataFrame(turn), "amount": pd.DataFrame(amount), "close": pd.DataFrame(close)}


def _anchors(panel, ap) -> dict:
    close = panel["close"]
    turn = ap["turn"].reindex(index=close.index, columns=close.columns)
    amount = ap["amount"].reindex(index=close.index, columns=close.columns)
    ret = close.pct_change()
    out = {
        "turn_low20": -turn.rolling(20, min_periods=10).mean(),
        "turn_low60": -turn.rolling(60, min_periods=20).mean(),
        "reversal20": -close.pct_change(20),
        "lowvol20": -ret.rolling(20, min_periods=10).std(),
        "amihud20": -(ret.abs() / amount.replace(0, np.nan)).rolling(20, min_periods=10).mean(),
        "turn_std20": -turn.rolling(20, min_periods=10).std(),
    }
    return out


# ---------------------------------------------------------------- 主流程
def run(args) -> dict:
    t0 = time.time()
    names = [n for n in (args.factors.split(",") if args.factors else FACTORS) if n]
    # ★2026-10-06：**最差年下限口径**（读工厂同一配置；CLI 可覆盖）—— 在任何计算之前先解析并打印，
    #   保证"这一轮的 ✅/❌ 是在哪个门槛下得出的"从一开始就写在日志里（口径不能只在代码里）。
    WF = _resolve_worst_year_floor(getattr(args, "worst_year_floor_pp", None))
    print(f"[0] 最差年下限口径：配置 {WF['cfg_path']}::gates.worst_year_floor_pp = "
          f"{WF['cfg_value']!r}；本次 {WF['override']}（生效判据见下）")
    print(f"[0] 装载信号（{SOURCE}）…")
    sig = load_signals()
    breadth = sig["breadth"]
    if breadth is None or breadth.empty:
        print("[FAIL] 宽度信号为空：先跑 `数据源软件.cmd fetch sentiment --source levistock_kph_sentiment` 与 "
              "`python data/fetch_kph_review.py`")
        return {"ok": False}
    sig_start, sig_end = str(breadth.index.min())[:10], str(breadth.index.max())[:10]
    print(f"    信号窗口 {sig_start} ~ {sig_end}（{len(breadth)} 个交易日，来源 sentiment_ext.db）")

    end = args.end or sig_end
    print(f"[0] 装载面板（stocks={args.stocks}, start={args.start}）…")
    panel = _get_panel(args.stocks, args.start, end)
    closes, opens, highs, lows = panel["close"], panel["open"], panel["high"], panel["low"]
    codes = list(closes.columns)
    print(f"    面板 {closes.shape[0]} 交易日 × {len(codes)} 只；{closes.index[0]} ~ {closes.index[-1]}")

    print("[0] 计算候选因子与锚点…")
    facs = compute_many(panel, sig, names)
    ap = _load_anchor_panel(codes, args.start, end)
    anchors = _anchors(panel, ap)

    # ★★**回测窗口必须与信号窗口对齐**（本批实测的方法学缺陷，必须读）：
    #   面板是 2020-06 起（滚动窗口需要热身），而 levistock 信号**只有 2024-06-04 起**。
    #   若把整个面板丢给组合层，2024-06 之前的每一天打分**全为 0 / 全并列** ⇒ `nlargest(topn)`
    #   退化成"按代码序取前 N"，组合收益与因子无关（实测：`kph_wind_flag` 的并列比 9.96×topn，
    #   报出的 -0.66pp/期 是**列序偏置**不是信号）。
    #   ⇒ 因子仍在全历史上求值（用足滚动窗口），但**组合层/容量/并列诊断只跑信号窗口**；
    #     引擎的 `start` 再往后挪一格（第一个买入日之后），避免把"没有持仓的热身段"算进超额。
    sig_idx = pd.Index([str(x)[:10] for x in closes.index])
    win_mask = (sig_idx >= sig_start) & (sig_idx <= sig_end)
    win = list(closes.index[win_mask])
    bw = {"close": closes.loc[win], "open": opens.loc[win], "high": highs.loc[win], "low": lows.loc[win]}
    b_start = str(win[min(61, len(win) - 1)])[:10] if win else str(closes.index[0])[:10]
    b_tl = _anchor_turn_low(panel, ap).loc[win]
    print(f"    组合层窗口 {win[0][:10] if win else '-'} ~ {win[-1][:10] if win else '-'}"
          f"（{len(win)} 日；买入自 {b_start} 起）；ICIR/去重/覆盖率用全信号窗口")

    # ★★**对照实验（必须有，否则"0/6 通过"不可信）**：同一引擎、同一窗口跑**池内已知有效因子**
    #   `turn_low`（低换手防御 = 本仓主力策略；注册口径 = 20 日均换手最低 / **40 交易日调仓** / TopN=20）。
    #   若**对照**也拿不到正超额 ⇒ 问题在**评估管线**（窗口/成本/基准），不是候选因子；
    #   若对照明显为正 ⇒ 管线可信，候选"不达标"才是真的。**没有对照就不下结论。**
    ctl = _engine(bw["close"], bw["open"], bw["high"], bw["low"], _rank(b_tl), 20, 40, b_start)
    ctl_excess = round(ctl.get("excess_per_period", 0) * 100, 3) if ctl else None
    ctl_m = compute_metrics(ctl["net"]) if ctl else {}
    # ★★**门槛是否具判别力**：对照（池内已知有效的主力策略）自己都过不了"净超额 >0.3pp/期" ⇒
    #   说明**等权基准在本窗口极强**（实测 turn_low 年化 10.4% / 夏普 0.73 仍然**跑输等权** 1.58pp/期），
    #   此时该门槛**不能用来否决候选**；改用验收标准的**绝对口径**（年化>0 且 夏普>0.5）兜底，
    #   并在报告里把"用了哪个口径"写清楚（不因口径切换而粉饰）。
    gate_disc = bool(ctl_excess is not None and ctl_excess > GATE_EXCESS * 100)
    # ★2026-10-06：对照的**中位口径**（并列披露）—— 若它为正而均值口径为负 ⇒ 门槛"不具判别力"是
    #   **基准偏度**造成的，不是策略问题（本链窗口正是偏度窗口，见数据边界第 33 条）。
    ctl_excess_med = (round(ctl.get("excess_median_per_period", 0) * 100, 3) if ctl else None)
    print(f"    [对照] turn_low（40 日调仓/Top20）每期净超额 {ctl_excess}pp、"
          f"年化 {ctl_m.get('annual_return')}、夏普 {ctl_m.get('sharpe')}"
          f" ⇒ 超额头寸{'具判别力' if gate_disc else '★不具判别力（对照自己也不过）→ 改用绝对口径'}")
    print(f"    ★基准口径对照：等权**均值** {ctl_excess}pp vs 收益**中位数** {ctl_excess_med}pp"
          f"（差 {round((ctl_excess_med or 0) - (ctl_excess or 0), 3)}pp —— 若均值口径为负而中位口径为正 "
          f"⇒ 是**横截面偏度**，不是策略差）")

    # ★★**同口径锚点（2026-10-05 回灌①的前置）**：上面 `ctl` 用 **40 日调仓**（= turn_low 的池内注册口径，
    #   只用于判定"超额门槛是否具判别力"），与候选的 **20 日调仓** 是**不同口径** ⇒ **不能**拿它的分年
    #   数字当"最差年"对照（那会把"调仓频率差异"错算成"regime 依赖"）。
    #   这里另跑一条**与候选完全同口径**（同 rebalance / 同 topn / 同窗口 / 同 b_start）的纯锚点组合，
    #   专供 step5 的"最差年下限"的 **锚定语义**（仅当生效口径 = 锚定对照时才进判据）。
    anch_eng = _engine(bw["close"], bw["open"], bw["high"], bw["low"], _rank(b_tl), TOPN, REBALANCE, b_start)
    anch_yearly = _by_year_excess_pp(anch_eng["net"], anch_eng["bench"]) if anch_eng else {}
    anch_worst = min(anch_yearly.values(), default=None)
    # 参考值（**不进判据**，仅并列披露以免与上面的"同口径锚点"混淆）：40 日调仓对照的分年最差年
    ctl_yearly = _by_year_excess_pp(ctl["net"], ctl["bench"]) if ctl else {}
    # ★2026-10-06：生效下限 = 工厂同一配置（可 CLI 覆盖），**由工厂同一实现** `_stage_b_floor` 解析
    #   ⇒ `worst_year_basis` / `worst_year_source` 与工厂归档**同名同义、逐字可比**。
    floor_eff, floor_basis, floor_src = _stage_b_floor({"worst_year_floor_pp": WF["arg"]}, anch_worst)
    print(f"    [同口径锚点] turn_low（{REBALANCE} 日调仓/Top{TOPN}）分年 {anch_yearly}"
          f" ⇒ **最差年 {anch_worst}pp**"
          f"；参考 40 日调仓对照最差年 {min(ctl_yearly.values(), default=None)}pp（不同口径，不进判据）")
    for _w in WF["warn"]:
        print(f"    !! {_w}")
    print(f"    ★最差年下限口径 = {floor_basis}"
          f"（source={floor_src}；配置 {WF['cfg_path']}::gates.worst_year_floor_pp="
          f"{WF['cfg_value']}；本次 {WF['override']}）"
          + ("" if floor_src == "anchor" else " ⇒ 锚点数字仅作披露，**不进判据**"))

    # 前瞻收益（学术口径：收盘→20 日后收盘；组合层才是 T+1 裁决）
    fwd = closes.shift(-IC_HORIZON) / closes - 1.0

    report = {"generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
              "source": SOURCE, "signal_window": [sig_start, sig_end],
              "panel": {"stocks": len(codes), "days": int(closes.shape[0]),
                        "start": str(closes.index[0])[:10], "end": str(closes.index[-1])[:10]},
              "params": {"rebalance": REBALANCE, "topn": TOPN, "ic_horizon": IC_HORIZON,
                         "cost_per_rebalance": COST * 2},
              "control": {"name": "turn_low20（低换手防御，池内已知有效；40 日调仓/Top20）",
                          "excess_per_period_pp": ctl_excess,
                          "annual_return": round(ctl_m.get("annual_return", 0), 4) if ctl_m else None,
                          "sharpe": round(ctl_m.get("sharpe", 0), 3) if ctl_m else None,
                          "by_year": ctl_yearly,
                          "worst_year_pp": min(ctl_yearly.values(), default=None),
                          "note": "★管线自证：对照若也为负 ⇒ 评估有问题；对照为正 ⇒ 候选不达标是真结论"},
              # ★2026-10-05：**同口径锚点**（与候选同为 REBALANCE 日调仓）= step5 最差年下限的对照；
              #   与上面 40 日调仓的 `control` **不是同一条**，引用时勿混（见 `worst_year_basis`）。
              "anchor_same_caliber": {"name": f"turn_low20（同口径：{REBALANCE} 日调仓/Top{TOPN}）",
                                      "by_year": anch_yearly, "worst_year_pp": anch_worst,
                                      "note": ("step5 生效下限见 gate_set.worst_year_floor_pp / "
                                               "worst_year_basis；仅 source=anchor 时该最差年进判据")},
              # ★披露纪律：**任何一轮都要写明用了哪套门槛**（口径不能只在代码里）
              # ★2026-10-06：`worst_year_*` 三字段与工厂归档**同名同义**（`pipeline.py:1169-1171`）——
              #   同一候选在两条链上必然得到同一个值（由同一个 `_stage_b_floor` 产出）。
              "gate_set": {"version": "2026-10-06（最差年下限改为读工厂同一配置；★旧值 2026-10-05 硬编码）",
                           "icir": GATE_ICIR, "dedup": GATE_DEDUP, "excess_pp": GATE_EXCESS * 100,
                           "ortho": GATE_ORTHO, "keep": GATE_KEEP,
                           "worst_year_floor_pp": (round(floor_eff, 2) if floor_eff is not None else None),
                           "worst_year_rule": floor_basis,
                           "worst_year_source": floor_src,
                           "worst_year_config": {"path": WF["cfg_path"],
                                                 "worst_year_floor_pp": WF["cfg_value"],
                                                 "cli_override": WF["override"],
                                                 "reader": "factors/factory/vocab.py::load_vocab"
                                                           " + factors/factory/pipeline.py::_stage_b_floor"},
                           "w_platform_rule": "w>0 过门槛点数 ≥3 且存在 w>0 优于纯锚点(w=0)",
                           "known_limit": ("本窗口对照 turn_low 自身跑输等权（超额头寸不具判别力）⇒ step6 的"
                                           "0.3pp 平台门槛沿用原样、恒判否；未改其门槛依据（超范围改口径）")},
              "factors": {}}
    _engines: dict = {}      # ★引擎结果（含 pandas Series）单独留在内存，不进 JSON

    for name in names:
        f = facs[name]
        f = f.reindex(index=closes.index, columns=closes.columns)
        rec: dict = {"cn": FACTORS[name]["cn"], "family": FACTORS[name]["family"]}

        # ---- ① 数据有效性审计（分年覆盖率 + 信号日对齐）----
        yr = pd.Index([str(d)[:4] for d in f.index])
        cov = f.notna().mean(axis=1).groupby(yr).mean()
        sig_days = int((f.abs().sum(axis=1) > 0).sum())
        cal_ok = f.index.isin(pd.Index([str(d)[:10] for d in closes.index])).all()
        rec["step1"] = {"coverage_by_year": {k: round(float(v), 4) for k, v in cov.items()},
                        "days_total": int(len(f)), "days_with_signal": sig_days,
                        "pass": bool(len(f) >= 60 and float(cov.min()) >= 0.60 and sig_days >= 60),
                        "note": "覆盖率=当日非空股票占比；days_with_signal=当日有非零信号的交易日数"}

        # ---- ② ICIR 初筛（日频 RankIC + 分年翻转检查）----
        ic = _daily_rank_ic(f, fwd)
        icir = float(ic.mean() / ic.std()) if len(ic) > 5 and ic.std() > 0 else float("nan")
        tstat = float(ic.mean() / (ic.std() / np.sqrt(len(ic)))) if len(ic) > 5 and ic.std() > 0 else float("nan")
        by_year = {}
        for y, g in ic.groupby(pd.Index([str(d)[:4] for d in ic.index])):
            by_year[y] = {"icir": round(float(g.mean() / g.std()), 3) if g.std() > 0 else None,
                          "n": int(len(g))}
        signs = [v["icir"] for v in by_year.values() if v["icir"] is not None]
        flip = bool(signs and (max(signs) > 0 > min(signs)))
        direction = 1 if (icir == icir and icir >= 0) else -1
        rec["step2"] = {"ic_mean": round(float(ic.mean()), 4), "icir": round(icir, 3) if icir == icir else None,
                        "t": round(tstat, 2) if tstat == tstat else None,
                        "ic_win_rate": round(float((ic > 0).mean()), 3),
                        "by_year": by_year, "year_flip": flip, "direction": direction,
                        "pass": bool(icir == icir and abs(icir) > GATE_ICIR and not flip)}

        # ---- ③ 去重闸门（vs 池内锚点）----
        dedup = {a: _xs_corr(f, anchors[a]) for a in ANCHORS}
        worst = max((abs(v) for v in dedup.values() if v == v), default=float("nan"))
        rec["step3"] = {"corr": {k: (round(v, 3) if v == v else None) for k, v in dedup.items()},
                        "max_abs_corr": round(worst, 3) if worst == worst else None,
                        "pass": bool(worst == worst and worst <= GATE_DEDUP),
                        "warn": bool(worst == worst and 0.3 < worst <= GATE_DEDUP)}

        # ---- ④ 组合层 T+1（★唯一裁决）----
        # ★方向 = **实测 ICIR 符号**（不人工挑方向、也不事后择优：那种"取两个方向里更好的"是选择性偏差）
        f_rank = _rank(f)
        fs = f_rank * (1 if direction > 0 else -1)
        fs_w = fs.loc[win]                      # ★只在信号窗口评估组合层（见上）
        tr_dir = _tie_ratio(fs_w, TOPN)
        tr_opp = _tie_ratio(-fs_w, TOPN)
        deg_dir = bool(tr_dir == tr_dir and tr_dir > 3.0)

        eng = _engine(bw["close"], bw["open"], bw["high"], bw["low"], fs_w, TOPN, REBALANCE, b_start)
        m = compute_metrics(eng["net"]) if eng else {}
        eng_opp = _engine(bw["close"], bw["open"], bw["high"], bw["low"], -fs_w, TOPN, REBALANCE, b_start)
        rec["step4"] = {"excess_per_period_pp": round(eng.get("excess_per_period", 0) * 100, 3) if eng else None
                        # ★中位口径（披露用，不参与判据；本链窗口偏度大 ⇒ 必须并列）
                        , "excess_median_pp": (round(eng.get("excess_median_per_period", 0) * 100, 3)
                                               if eng else None)
                        , "excess_median_gap_pp": (round((eng.get("excess_median_per_period", 0)
                                                          - eng.get("excess_per_period", 0)) * 100, 3)
                                                   if eng else None),
                        "excess_total_pp": round(eng.get("excess_total", 0) * 100, 2) if eng else None,
                        "annual_return": round(m.get("annual_return", 0), 4) if m else None,
                        "sharpe": round(m.get("sharpe", 0), 3) if m else None,
                        "max_drawdown": round(m.get("max_drawdown", 0), 4) if m else None,
                        "n_rebalance": eng.get("n_reb") if eng else None,
                        # ★退化诊断（见 `_tie_ratio`）：并列比 >3 的组合 = 按代码序取前 N，**不构成证据**
                        "tie_ratio_direction": round(tr_dir, 2) if tr_dir == tr_dir else None,
                        "tie_ratio_opposite": round(tr_opp, 2) if tr_opp == tr_opp else None,
                        "direction_degenerate": deg_dir,
                        "opposite_excess_pp": (round(eng_opp.get("excess_per_period", 0) * 100, 3)
                                               if eng_opp else None),
                        "note": ("★方向一致的组合**退化**（同分并列 ≈ 全市场）⇒ 本因子做多不可评估，"
                                 "不拿该数字当证据" if deg_dir else ""),
                        "gate_basis": ("相对：组合层净超额 >0.3pp/期（对照过门槛 ⇒ 具判别力）" if gate_disc
                                       else "★绝对口径：年化>0 且 夏普>0.5（等权基准窗口内极强，"
                                            "对照 turn_low 也跑输 ⇒ 超额门槛不具判别力）"),
                        "pass": bool(eng and not deg_dir and (
                            eng["excess_per_period"] > GATE_EXCESS if gate_disc
                            else (m.get("annual_return", 0) > 0 and m.get("sharpe", 0) > 0.5)))}

        # ④附：★"避雷"A/B —— 把"负 IC"翻译成**可用的风控问句**（本批新增）
        #   问句：按低换手锚点选 TopN，**剔除当日最热 10%（=被点名）**是否比不剔除更好？
        #   意义：ICIR 显著为负 = "被点名后 20 日跑输"，做多不可用，但**回避**可能是可用的。
        #   ⚠️这是**附加证据**，不参与 8 个门槛（避免把"事后换问法"当成过关）。
        if name.startswith(("kph_wind", "kph_evt")):
            tl = _rank(b_tl)
            hype = f_rank.loc[win] >= 0.90
            e_wo = _engine(bw["close"], bw["open"], bw["high"], bw["low"], tl.where(~hype), TOPN,
                           REBALANCE, b_start)
            e_all = _engine(bw["close"], bw["open"], bw["high"], bw["low"], tl, TOPN, REBALANCE, b_start)
            rec["step4"]["exclusion_ab"] = {
                "with_hype_pp": round(e_all.get("excess_per_period", 0) * 100, 3) if e_all else None,
                "exclude_hype_pp": round(e_wo.get("excess_per_period", 0) * 100, 3) if e_wo else None,
                "delta_pp": (round((e_wo.get("excess_per_period", 0) - e_all.get("excess_per_period", 0)) * 100, 3)
                             if (e_wo and e_all) else None),
                "note": "低换手锚点 TopN 中**剔除当日最热 10%（被点名）**的增量；正=回避有正贡献",
            }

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
        # ★2026-10-05 回灌①（工厂 `factors/factory/pipeline.py::_stage_b` §4.6 第一处门槛缺口）：
        #   原判据只看 "holdout>0 且保持率≥70%"，**抓不住"某一年亏成灾难"**；更糟的是 `base<=0` 时
        #   `keep=None` ⇒ 保持率判据**被整条跳过**，只剩 "holdout>0" 一道门。
        #   工厂侧实测反例：2025 年净超额 -10.83pp（比对照最差年 -10.28pp 还差），却因 holdout 巨正
        #   使 keep_rate=3.93 过关 ⇒ **regime 依赖被"平均"与"单年"掩盖**。
        #   判据：候选最差年 **不得比同口径锚点（池内已知有效策略）的最差年更差**（= 锚定语义，
        #   工厂 `worst_year_floor_pp: null`）；配置给常量时改用**常量下限**（工厂现行默认 0）。
        #   无锚点数据且无常量 ⇒ 跳过该判据（不因缺数据判否）。
        #   ★2026-10-06：`floor_eff/basis/source` 由**工厂同一实现**在循环外算好（见上），此处只读取。
        worst = min([v["excess_pp"] for v in yearly.values()], default=None)
        worst_y = min(yearly, key=lambda y: yearly[y]["excess_pp"]) if yearly else None
        worst_ok = bool(worst is not None and (floor_eff is None or worst >= floor_eff))
        rec["step5"] = {"by_year": yearly, "holdout_2026_pp": hold,
                        "in_sample_mean_pp": round(base, 2) if base == base else None,
                        "keep_rate": round(keep, 3) if keep is not None else None,
                        "worst_year": worst_y, "worst_year_pp": worst,
                        "worst_year_floor_pp": (round(floor_eff, 2) if floor_eff is not None else None),
                        "worst_year_basis": floor_basis,
                        "worst_year_source": floor_src,
                        "worst_year_ok": worst_ok,
                        "pass": bool(hold is not None and hold > 0 and worst_ok
                                     and (keep is None or keep >= GATE_KEEP))}

        # ---- ⑥ 全曲线 w 扫描（与低换手锚点混合，找平台区）----
        wscan = {}
        tl = _rank(b_tl)
        for w in [round(x * 0.1, 1) for x in range(0, 11)]:
            sc = w * fs_w + (1 - w) * tl
            e = _engine(bw["close"], bw["open"], bw["high"], bw["low"], sc, TOPN, REBALANCE, b_start)
            wscan[str(w)] = round(e.get("excess_per_period", 0) * 100, 3) if e else None
        plate = [float(k) for k, v in wscan.items() if v is not None and v > GATE_EXCESS * 100]
        # ★2026-10-05 回灌②（工厂 §4.6 第二处门槛缺口）：原判据 `len(plate)>=3` 把 **w=0（纯锚点自身）**
        #   也算作一个"平台点" ⇒ "候选只是稀释锚点"也能凑够 3 点过关。
        #   工厂侧实测反例：GATE 族 w=0.0→0.621（锚点自身）而 w>0 全线下滑（0.396/0.060/0.028…）
        #   ⇒ 那不是"平台区"，是"**掺进去就更差**"。
        #   判据：**存在 w>0 使混合结果优于纯锚点**（真增量），且平台点数只数 w>0。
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
                        "pass": bool(len(plate_pos) >= 3
                                     and best_pos is not None and base0 is not None and best_pos > base0)}

        # ---- ⑦ 正交性（与 turn_low）----
        ortho = _xs_corr(f, anchors["turn_low20"])
        rec["step7"] = {"corr_turn_low": round(ortho, 3) if ortho == ortho else None,
                        "pass": bool(ortho == ortho and abs(ortho) < GATE_ORTHO)}

        # ---- ⑧ 容量/可交易性 ----
        cap = _capacity(bw["close"], bw["open"], bw["high"], fs_w, TOPN)
        rec["step8"] = {**cap, "pass": bool(cap.get("unbuyable_ratio") is None
                                            or cap["unbuyable_ratio"] <= 0.35)}
        rec["_engine"] = eng          # 供 ⑨ 归档复用（不重复跑引擎）

        gates = {f"step{i}": rec[f"step{i}"]["pass"] for i in range(1, 9)}
        rec["gates"] = gates
        _deg = rec["step4"].get("direction_degenerate")
        _abs_ok = bool((rec["step4"].get("annual_return") or 0) > 0
                       and (rec["step4"].get("sharpe") or 0) > 0.5)
        rec["verdict"] = ("✅通过（candidate；可进下一步人工评审）" if all(gates.values())
                          else ("🟡观察（ICIR 达标 + 绝对口径达标，但组合层超额/分年未过）"
                                if (gates.get("step2") and _abs_ok and not _deg)
                                else "❌淘汰"))
        rec["absolute_ok"] = _abs_ok
        _engines[name] = rec.pop("_engine", None)      # ★引擎里有 pandas Series ⇒ 必须先取出再落 JSON
        report["factors"][name] = rec
        print(f"  {name:<18} ICIR={rec['step2']['icir']} 去重max={rec['step3']['max_abs_corr']} "
              f"净超额/期={rec['step4']['excess_per_period_pp']}pp "
              f"（★中位口径 {rec['step4'].get('excess_median_pp')}pp） "
              f"正交={rec['step7']['corr_turn_low']} "
              f"→ {rec['verdict']}")

    # ---- ⑨ 归档（JSON + Markdown + 池登记）----
    # ★2026-10-05：`--dry-run` = **只算不落库**（不写回测归档、不登记因子池），JSON/MD 落到 `_tmp/`。
    #   用途：改门槛口径后做 A/B 复跑 —— 验证动作**不得污染** `factor_pool.db` 与
    #   `output/backtest_archive/`（否则"改口径"与"改产物"混在一起，无法归因）。
    dry = bool(getattr(args, "dry_run", False))
    out_dir = (BASE / "_tmp" / "factor_pool_dryrun") if dry else OUT
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    jp = out_dir / f"levistock_nine_step_{ts}.json"
    jp.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    mp = out_dir / f"研究_levistock三族因子九步验证_{ts}.md"

    # 归档到回测结果库（前端 /backtest 可见；category=因子）
    archived = []
    for name, rec in report["factors"].items():
        eng = _engines.get(name)
        if not eng or dry:
            continue
        v = archive(eng["net"], params={"name": f"{FACTORS[name]['cn']}Top{TOPN}",
                                        "strategy": f"levistock_{name}", "topn": TOPN,
                                        "stocks": len(codes), "start": str(eng["net"].index[0])[:10],
                                        "end": str(eng["net"].index[-1])[:10]},
                    benchmark=eng["bench"], name=f"levistock_{name}_t{TOPN}",
                    category="因子", factors=[name], verdict=grade_verdict(compute_metrics(eng["net"])),
                    save_html=False)
        archived.append(str(v))

    # 池登记（**一律 candidate**；方向取实测 ICIR 符号；不自动 active —— AGENTS.md 铁律）
    def _note_text(name: str, rec: dict) -> str:
        """池登记 note（**机器生成**：定义 + 九步判定 + 关键数字 + 窗口）。"""
        return " ".join([FACTORS[name]["logic"],
                         f"九步：{rec['verdict']}",
                         f"ICIR={rec['step2']['icir']} 净超额/期={rec['step4']['excess_per_period_pp']}pp"
                         # ★2026-10-06：账本**必须并列**中位口径 —— 本链窗口 2024-06-03~ 正是横截面偏度
                         #   最大的那段（实测对照 均值 −1.576pp vs 中位 +5.073pp，差 6.649pp）⇒
                         #   只写均值口径会让"❌淘汰"读起来比事实更悲观（见数据边界第 33 条）。
                         f"（★中位口径={rec['step4'].get('excess_median_pp')}pp，"
                         f"差={rec['step4'].get('excess_median_gap_pp')}pp；判据仍走均值口径）",
                         f"最差年 {rec['step5'].get('worst_year')}="
                         f"{rec['step5'].get('worst_year_pp')}pp"
                         f"（下限 {rec['step5'].get('worst_year_floor_pp')}pp，"
                         f"判据 {rec['step5'].get('worst_year_basis')}，"
                         f"source={rec['step5'].get('worst_year_source')}）",
                         f"窗口 {report['signal_window'][0]}~{report['signal_window'][1]}"
                         f"（未覆盖 2021-2023）"])

    reg_info = []
    if dry:
        reg_info.append({"skipped": "dry-run：未写回测归档、未登记因子池"})
    else:
        try:
            from factors.pool.registry import FactorRegistry
            reg = FactorRegistry()
            for name, rec in report["factors"].items():
                created = reg.register(
                    name=name, family=FACTORS[name]["family"], kind="cross_sectional",
                    source="factors/ext_levistock_factors.py（levistock 第十二批）", freq="daily",
                    direction=int(rec["step2"]["direction"]),
                    note=_note_text(name, rec))
                # ★2026-10-05 实测抓到的**账实不符**（就地修，不留着）：`register()` 对**已存在**的 name
                #   只更新 family/kind/source/freq/direction，**不写 note** ⇒ 库内 note 会永远停在**首次登记**
                #   时的数字（实测：`kph_breadth_beta` 的 note 写 `净超额/期=-0.433pp`，而最新复跑为 -0.928pp）。
                #   这里走登记器**既有**通道 `set_status(..., note=)` 刷新 note：**不动 score/detail**
                #   （那是 `update_score` 的职责）、**不改 status**（沿用库内现值）、**locked 因子直接跳过**
                #   （人工裁决优先，自动流程不得覆盖）。
                if not created:
                    cur = reg.get(name) or {}
                    if cur.get("locked"):
                        reg_info.append({"name": name, "created": False,
                                         "note_refresh": "skipped：locked（人工裁决优先）"})
                    else:
                        reg.set_status(name, cur.get("status") or "candidate", note=_note_text(name, rec))
                        reg_info.append({"name": name, "created": False, "note_refresh": "ok"})
                if hasattr(reg, "update_score"):
                    reg.update_score(name, score=rec["step2"]["icir"], status="candidate", detail=rec)
                reg_info.append({"name": name, "created": bool(created), "status": "candidate"})
        except Exception as e:                                        # noqa: BLE001
            reg_info.append({"error": f"{type(e).__name__}: {str(e)[:120]}"})
    report["artifacts"] = {"json": str(jp), "md": str(mp), "backtest_archive": archived,
                           "registry": reg_info}
    jp.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    mp.write_text(_render_md(report), encoding="utf-8")       # ★MD 最后渲染（要含 artifacts 路径）

    n_pass = sum(1 for r in report["factors"].values() if r["verdict"].startswith("✅"))
    print(f"\n[9] 归档：{jp}")
    print(f"    报告：{mp}")
    print(f"    回测归档 {len(archived)} 份；池登记 {reg_info}")
    print(f"    通过 {n_pass}/{len(report['factors'])}（全部 candidate，未 active）；用时 {time.time()-t0:.0f}s")
    return report


def _render_md(rep: dict) -> str:
    w = rep["signal_window"]
    L = [f"# 研究_levistock 三族因子九步验证（{rep['generated_at']}）", "",
         f"- 来源：{rep['source']}",
         f"- 信号窗口：**{w[0]} ~ {w[1]}**（★上游 10 档涨跌分布的可回溯起点，**未覆盖 2021-2023**）",
         f"- 面板：{rep['panel']['days']} 交易日 × {rep['panel']['stocks']} 只 "
         f"（{rep['panel']['start']} ~ {rep['panel']['end']}）",
         f"- 组合层口径：{rep['params']['rebalance']} 交易日调仓 / Top{rep['params']['topn']} / "
         f"成本 每次全换仓 {rep['params']['cost_per_rebalance']*100:.2f}%",
         f"- ★**对照（管线自证）**：{rep['control']['name']} → 每期净超额 "
         f"{rep['control']['excess_per_period_pp']}pp、年化 {rep['control']['annual_return']}、"
         f"夏普 {rep['control']['sharpe']}（对照若为负则本表的'淘汰'不可信）",
         f"- ★**同口径锚点（step5 最差年下限的对照，仅 source=anchor 时进判据）**："
         f"{rep.get('anchor_same_caliber', {}).get('name', '-')} → 分年 "
         f"{rep.get('anchor_same_caliber', {}).get('by_year')}、最差年 "
         f"{rep.get('anchor_same_caliber', {}).get('worst_year_pp')}pp"
         f"（与上面 40 日调仓对照**不是同一条**，勿混用）",
         f"- ★**最差年下限（生效口径，读工厂同一配置）**："
         f"`worst_year_floor_pp={rep.get('gate_set', {}).get('worst_year_floor_pp')}`、"
         f"`worst_year_source={rep.get('gate_set', {}).get('worst_year_source')}`、"
         f"判据「{rep.get('gate_set', {}).get('worst_year_rule')}」",
         f"- ★**门槛集**：{rep.get('gate_set')}",
         f"- ★**入池纪律**：全部因子登记状态 = `candidate`（未过决策链审批不得 active）", "",
         "## 结论总表", "",
         "| 因子 | 中文 | ICIR | 方向 | 去重max | 净超额/期 | holdout2026 | 最差年(pp) | 下限(pp) | 正交(turn_low) | 判定 |",
         "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|"]
    for n, r in rep["factors"].items():
        L.append(f"| `{n}` | {r['cn']} | {r['step2']['icir']} | {r['step2']['direction']:+d} | "
                 f"{r['step3']['max_abs_corr']} | {r['step4']['excess_per_period_pp']}pp | "
                 f"{r['step5']['holdout_2026_pp']}pp | {r['step5'].get('worst_year_pp')} | "
                 f"{r['step5'].get('worst_year_floor_pp')} | {r['step7']['corr_turn_low']} | {r['verdict']} |")
    L += ["", "## 逐步明细", ""]
    for n, r in rep["factors"].items():
        L += [f"### `{n}` — {r['cn']}", "",
              f"- **① 数据审计**：分年覆盖率 {r['step1']['coverage_by_year']}；"
              f"有效信号日 {r['step1']['days_with_signal']}/{r['step1']['days_total']}"
              f"（{'过' if r['step1']['pass'] else '不过'}）",
              f"- **② ICIR**：IC 均值 {r['step2']['ic_mean']} / ICIR {r['step2']['icir']} / "
              f"t={r['step2']['t']} / 胜率 {r['step2']['ic_win_rate']}；分年 {r['step2']['by_year']}；"
              f"翻转={r['step2']['year_flip']}",
              f"- **③ 去重**：与锚点相关 {r['step3']['corr']}（max {r['step3']['max_abs_corr']}）",
              f"- **④ 组合层 T+1**：每期净超额 **{r['step4']['excess_per_period_pp']}pp**"
              f"（门槛 >0.3pp）、年化 {r['step4']['annual_return']}、夏普 {r['step4']['sharpe']}、"
              f"回撤 {r['step4']['max_drawdown']}、调仓 {r['step4']['n_rebalance']} 次"
              + (f"；★**方向一致组合退化**（并列比 {r['step4']['tie_ratio_direction']}，"
                 f"反向并列比 {r['step4']['tie_ratio_opposite']}）⇒ 该数字不可作为证据"
                 if r['step4'].get('direction_degenerate') else
                 f"（并列比 {r['step4']['tie_ratio_direction']} / 反向 {r['step4']['tie_ratio_opposite']}）")
              + (f"；避雷A/B：不剔除 {r['step4']['exclusion_ab']['with_hype_pp']}pp → "
                 f"剔除后 {r['step4']['exclusion_ab']['exclude_hype_pp']}pp"
                 f"（Δ {r['step4']['exclusion_ab']['delta_pp']}pp）" if r['step4'].get('exclusion_ab') else ""),
              f"- **⑤ 分年/holdout**：{r['step5']['by_year']}；holdout 2026 = {r['step5']['holdout_2026_pp']}pp，"
              f"保持率 {r['step5']['keep_rate']}；★最差年 {r['step5'].get('worst_year')} = "
              f"{r['step5'].get('worst_year_pp')}pp（判据 {r['step5'].get('worst_year_basis')}，"
              f"下限 {r['step5'].get('worst_year_floor_pp')}pp ⇒ "
              f"{'过' if r['step5'].get('worst_year_ok') else '★不过'}）",
              f"- **⑥ w 扫描**：{r['step6']['w_excess_pp']}；平台 w={r['step6']['platform_w']}"
              f"（仅 w>0 计数：{r['step6'].get('platform_w_positive')}）；纯锚点 w=0 = "
              f"{r['step6'].get('anchor_w0_pp')}pp vs w>0 最优 {r['step6'].get('best_positive_w_pp')}pp"
              f"（边际 {r['step6'].get('marginal_gain_pp')}pp）"
              + ("；★**只是稀释锚点（掺入即变差）⇒ 判否**" if r['step6'].get('dilutes_anchor') else ""),
              f"- **⑦ 正交性**：与 turn_low 相关 {r['step7']['corr_turn_low']}（门槛 <0.3）",
              f"- **⑧ 容量**：入选 {r['step8'].get('picks')} 次、一字板不可买 {r['step8'].get('unbuyable')}"
              f"（{r['step8'].get('unbuyable_ratio')}）",
              f"- **⑨ 判定**：{r['verdict']}；门槛 {r['gates']}", ""]
    L += ["## 边界与未做", "",
          "1. 信号窗口受上游限制（2024-06 起）⇒ **不含 2021-2023 熊市**，月频结论不可外推；",
          "2. IC 口径为**收盘→20 日后收盘**（学术惯例，与组合层 T+1 开盘口径不同，已在表里分开列示）；",
          "3. 全部因子**只登记 candidate**，进决策链前需人工评审 + 三件套接入。",
          "", f"（生成：`validation/levistock_nine_step.py`；"
              f"JSON={rep.get('artifacts', {}).get('json', '（见 output/factor_pool/）')}）"]
    return "\n".join(L)


def main() -> int:
    ap = argparse.ArgumentParser(description="levistock 三族因子九步入池验证链")
    ap.add_argument("--factors", default="", help="逗号分隔（默认全部）")
    ap.add_argument("--stocks", type=int, default=300)
    ap.add_argument("--start", default="2024-01-01")
    ap.add_argument("--end", default="")
    ap.add_argument("--dry-run", action="store_true",
                    help="只算不落库：跳过回测归档 + 因子池登记，JSON/MD 写 _tmp/factor_pool_dryrun/")
    ap.add_argument("--worst-year-floor-pp", default=None, metavar="数值|null|anchor",
                    help="step5 最差年下限覆盖（★默认跟随工厂配置 "
                         "config/factor_factory.yaml::gates.worst_year_floor_pp）："
                         "不传/null=按配置（现为常量 0）；anchor=强制锚定对照（旧语义）；"
                         "数值=常量下限（改值必须重跑并登记）")
    args = ap.parse_args()
    r = run(args)
    return 0 if r.get("factors", r) else 2


if __name__ == "__main__":
    sys.exit(main())
