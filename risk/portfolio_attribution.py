# -*- coding: utf-8 -*-
r"""risk/portfolio_attribution.py — 组合绩效归因（Brinson-Fachler + Carino 多期链接）★2026-10-04 新增

## 回答的问题
「这段区间的主动收益，是**行业配置**赚的、还是**行业内选股**赚的？」
`validation/factory_robustness.py:404` 自述未做项之一就是 **Brinson 归因（行业内选股 vs 行业配置拆分）**
——本模块把它补上，并同时给出**实盘持仓**与**回测/工厂候选组合**两种入口。

## 方法论来源（★许可声明：只借鉴公开方法论公式，未拷贝上游代码）
* 上游：`quantskills/skill-portfolio-attribution`（<https://github.com/quantskills/skill-portfolio-attribution>，
  **GPL-3.0-only**）的 `references/methodology.md` —— Brinson-Fachler 单期三项分解 + Carino 几何链接。
* 学术：Brinson & Fachler (1985)；Brinson, Hood & Beebower (1986)；Carino (1999)。
* ★**本文件是独立复现**：本仓许可证为 **MIT**，上游为 **GPL-3.0-only** ⇒ 直接把上游源码搬进来会造成许可冲突。
  故本实现只采用其**公开方法论公式与边界约定**（数学公式不受版权保护），代码结构、命名、报告模板
  全部按本仓惯例重写。上游的自检用例思路（恒等式/零主动/纯配置/纯选股/链接恒等）由本模块
  `selftest()` 自行实现，见 `run_selftest()`。

## 口径（与主系统严格同源，勿改）
1. **执行口径 = T+1 开盘 + 一字板过滤 + 跌停封死不可卖出场顺延**：组合权重直接取
   `backtest/bt_runner.py::_period_backtest` 的持仓矩阵（复用其 `_mark_holds` / `_limit_down_locked`），
   日收益取 `_holds_to_returns` **逐字**同口径（买入日 `close/open-1`，其余日 `close.pct_change()`，
   非持有日置空、缺收益按 0）。
   ★`--strategy/--tokens/--score-file` 模式下**内建同源校验**：本模块重算的日收益序列必须与
   `_period_backtest` 实测输出逐日一致（`max|Δ| ≤ 1e-12`），否则直接报错——防止两条链口径**悄悄分叉**。
   ★同仓另有一版 `close/preclose−1`（`factors/factory/panel.py`），与 `pct_change()` 实测
   **12/1539 天不同**（`--audit-return-defs`）⇒ 本模块只认引擎那一版。
2. **行业口径 = PIT 申万（`data/industry_asof.py`，`sw_industry.db::sw_industry_history`）**：
   按 `asof` 当日**生效**的行业（`start_date <= asof` 取最新；`--industry-by update` 可改用下发日，
   更严格 PIT）。★这比上游的「静态行业分类」更强：**无行业前视**。上游申万只发**行业代码**不发中文名
   （见 `sw_industry.db::_lineage`）⇒ 报告默认打印**代码**，名称可由 `config/attribution.yaml`
   的 `industry_names` 覆盖（缺省为空，**不臆造名称**）。
3. **基准口径**（两种，`--benchmark`，都必须显式选，避免"基准不明"）：
   * `universe`（默认）：**每个交易日**对"当日有有效收益的全体池成员"等权 —— 与主系统验证链
     的等权基准同理，回答"你的持仓 vs 池子等权"。
   * `held_union`：对"本区间内**曾被持有过**的股票"等权（上游默认口径）——回答
     "你的择时/主动权重 vs 一直等权持有这同一批股"。
   * ★**不支持**「沪深300」：本机 `sector.db::index_weight_snapshot` 只有**单个时点**成分权重
     （非 PIT），拿它回套历史 = 成分前视；指数成分收益重建另有停牌/分红噪声 ⇒ 宁可不做（见 §边界）。
4. **现金**：回测口径恒满仓（Σwp = 1）。实盘 `logs/portfolio.json` **不记总资产与现金** ⇒
   实盘模式只归因**已建仓的等权部分**（Σwp = 1 over 该期持仓），**不含现金拖累**（上游建议记 `CASH` 行）。
5. **成本**：归因基于**毛收益**（与 `_period_backtest` 同源）。成本在验证链里是"每期常数摊销"
   （`COST×2×调仓次数/天数`），属区间级常数、**不改变行业间相对贡献**，故不分摊到行业 —— 因此本报告的
   「区间主动收益」= **毛主动收益**，与净超额（`excess_per_period`）差一个常数成本项，两者**不可混引**。

## 恒等式（fail-closed：算不平就报错，不出报告）
* 单期：`Σ_行业 (配置+选股+交互) ≡ Rp − Rb`（浮点容差 `identity_tol`）
* 多期：`Σ_行业 (Carino 缩放后的三项) ≡ Rp_cum − Rb_cum`（区间几何累计）
* 权重：每个归因期 `Σwp = Σwb = 1`（偏离 > `weight_sum_tol` 直接报错，**不静默归一化**）

## 用法
    <venv>\Scripts\python.exe -X utf8 risk\portfolio_attribution.py --selftest
    # 回测/锚点组合（池内低换手锚点，20 日调仓 Top20）
    <venv>\Scripts\python.exe -X utf8 risk\portfolio_attribution.py --strategy turn_low20 --stocks 300
    # 因子工厂候选（公式 token → 打分 → 归因）
    <venv>\Scripts\python.exe -X utf8 risk\portfolio_attribution.py --tokens '["ret5","ZSCORE","ret60","ZSCORE","SUB"]'
    # 实盘持仓
    <venv>\Scripts\python.exe -X utf8 risk\portfolio_attribution.py --portfolio logs\portfolio_20261004_162922.json
    # 口径审计（同仓两版日收益定义差多少天）
    <venv>\Scripts\python.exe -X utf8 risk\portfolio_attribution.py --audit-return-defs
输出：`output/attribution/attribution_<ts>.json` + `研究_组合归因_<ts>.md`（终端同时打印文本报告）。

## 边界与未做（必须与结论同页）
1. 期内交易、手续费、冲击成本**未建模**（与上游 v1 同）；按每期给定权重再平衡假设；
2. `--stocks` 池 = `bt_runner._load_pool`（**2020-12 单月流通市值 top N×3**）⇒ **选池含事后信息**，
   这是主系统既有口径（`factors/factory/panel.py` 头注已声明），归因结论的适用范围同该池；
3. 行业标签为**单个来源**（申万官方 xls 的变迁史），未做双源对拍；无标签股票归入 `未分类`（报告给出占比）；
4. 未做因子归因（上游的横截面回归面板）：本模块只做行业面板 —— 因子面板需要因子暴露表，
   与本仓 `data/factorpool/` 的暴露口径尚未对齐，留待下一步（不做半成品）；
5. 未做 HTML 自包含报告（本仓 Web 端已有 deck；本模块先交付归档 + API 友好的 JSON）。
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import numpy as np                                          # noqa: E402
import pandas as pd                                         # noqa: E402

from data.industry_asof import normalize_code              # noqa: E402
from data.ro_connect import connect_ro                     # noqa: E402

# 控制台默认 GBK：`✅/—` 等字符直接 print 会 UnicodeEncodeError（惯例同本仓其它 CLI）
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

CACHE_DIR = BASE / "data" / "cache"
OUT_DIR = BASE / "output" / "attribution"
CFG_NAME = "attribution.yaml"

# 上游同名常量（值取自上游 methodology/SKILL 的输入校验契约，见文件头许可声明）
EFFECT_COLS = ["allocation", "selection", "interaction"]
DEFAULT_WEIGHT_SUM_TOL = 1e-4      # 每期权重加总允许偏离 1 的幅度
DEFAULT_IDENTITY_TOL = 1e-8        # 归因恒等式残差容忍度
DEFAULT_MAX_ABS_RETURN = 0.21      # 日收益合理性阈值：A股主板 ±10%/创业科创 ±20%
FALLBACK_SECTOR = "未分类"

__all__ = [
    "kappa", "carino_scales", "brinson_single_period", "brinson_multi_period",
    "industry_matrix", "engine_hold_matrix", "engine_daily_returns",
    "portfolio_weights_from_json", "benchmark_weights", "build_long_panel",
    "validate_panel", "verify_engine_same_source", "audit_return_definitions",
    "run_attribution", "render_text", "render_md", "run_selftest",
    "load_config", "DEFAULT_CFG",
]


# ══════════════════════════════════════════════════════════════════
# 0. 配置（动态化铁律：会变的东西放 config/*.yaml，代码只读取分发）
# ══════════════════════════════════════════════════════════════════
DEFAULT_CFG = {
    "defaults": {
        "stocks": 300, "topn": 20, "rebalance": 20, "start": "2020-07-01",
        "benchmark": "universe", "industry_level": "l1", "industry_by": "start",
        "fallback_sector": FALLBACK_SECTOR,
    },
    "guards": {
        "weight_sum_tol": DEFAULT_WEIGHT_SUM_TOL,
        "identity_tol": DEFAULT_IDENTITY_TOL,
        "max_abs_return": DEFAULT_MAX_ABS_RETURN,
    },
    "output": {"dir": "output/attribution", "keep_daily": False},
    "industry_names": {},
}


def _cfg_path(name: str = CFG_NAME) -> Path | None:
    """config/<name> 优先，缺失回退 <name>.example（开源包只随包发 .example）。"""
    p = BASE / "config" / name
    if p.is_file():
        return p
    q = BASE / "config" / (name + ".example")
    return q if q.is_file() else None


def load_config(path: str | Path | None = None) -> tuple[dict, str]:
    """读配置 → (cfg, err)。缺文件/缺 pyyaml/语法错都只降级回 DEFAULT_CFG，不抛异常。"""
    p = Path(path) if path else _cfg_path()
    if not p or not Path(p).is_file():
        return json.loads(json.dumps(DEFAULT_CFG)), "config/%s（含 .example）不存在 → 用内置缺省" % CFG_NAME
    try:
        import yaml
    except Exception as e:                                    # pragma: no cover
        return json.loads(json.dumps(DEFAULT_CFG)), "pyyaml 未安装（%s）→ 用内置缺省" % str(e)[:60]
    try:
        raw = yaml.safe_load(Path(p).read_text(encoding="utf-8")) or {}
    except Exception as e:
        return json.loads(json.dumps(DEFAULT_CFG)), "解析 %s 失败：%s → 用内置缺省" % (p.name, str(e)[:120])
    if not isinstance(raw, dict):
        return json.loads(json.dumps(DEFAULT_CFG)), "%s 顶层不是 mapping → 用内置缺省" % p.name
    cfg = json.loads(json.dumps(DEFAULT_CFG))
    for k, v in raw.items():
        if isinstance(v, dict) and isinstance(cfg.get(k), dict):
            cfg[k].update(v)
        else:
            cfg[k] = v
    return cfg, ""


# ══════════════════════════════════════════════════════════════════
# 1. 纯数学核心（无 IO，可独立单测）
# ══════════════════════════════════════════════════════════════════
def kappa(a: float, b: float) -> float:
    """Carino 链接系数 k(a,b) = (ln(1+a) − ln(1+b)) / (a − b)；a==b 时取极限 1/(1+a)。

    a/b 为同一期的组合/基准收益。a、b > −1（收益不能小于 −100%）。
    """
    a, b = float(a), float(b)
    if not (a > -1.0 and b > -1.0):
        raise ValueError(f"Carino 系数要求收益 > −100%%，收到 a={a} b={b}")
    if abs(a - b) < 1e-12:
        return 1.0 / (1.0 + a)
    return (math.log1p(a) - math.log1p(b)) / (a - b)


def carino_scales(period_ret: dict) -> tuple[dict, float, float]:
    """{期: (Rp, Rb)} → (逐期缩放系数, 区间几何 Rp_cum, 区间几何 Rb_cum)。

    缩放后逐期主动收益之和 **恒等于** 区间几何主动收益 `Rp_cum − Rb_cum`（Carino 1999）：
    Σ_t (Rp_t − Rb_t)·k_t / K = [ln(1+Rp_cum) − ln(1+Rb_cum)] / K = Rp_cum − Rb_cum。
    """
    if not period_ret:
        raise ValueError("period_ret 为空")
    rp = np.array([float(period_ret[d][0]) for d in period_ret], dtype=float)
    rb = np.array([float(period_ret[d][1]) for d in period_ret], dtype=float)
    if (rp <= -1.0).any() or (rb <= -1.0).any():
        raise ValueError("存在 ≤ −100% 的期收益，Carino 链接不适用（请检查数据）")
    rp_cum = float(np.prod(1.0 + rp) - 1.0)
    rb_cum = float(np.prod(1.0 + rb) - 1.0)
    K = kappa(rp_cum, rb_cum)
    scales = {d: kappa(*period_ret[d]) / K for d in period_ret}
    return scales, rp_cum, rb_cum


def brinson_single_period(g: pd.DataFrame, identity_tol: float = DEFAULT_IDENTITY_TOL):
    """单期 Brinson-Fachler 归因。

    `g`：单个归因期的面板，列 `[sector, wp, wb, ret]`（一行 = 一只股票在该期的权重与收益）。

    分解（Brinson-Fachler 1985；配置项**减去基准整体收益**，行业轮动语境的标准口径）：
        配置 = (wp_ind − wb_ind) × (rb_ind − Rb)
        选股 = wb_ind × (rp_ind − rb_ind)
        交互 = (wp_ind − wb_ind) × (rp_ind − rb_ind)

    ★**口径声明**：QuantSkills 生态里有两套互不兼容写法 —— `skill-portfolio-attribution`
    三项**分列**（本函数采用），`skill-performance-attribution` 把**交互并入选股**
    （`selection = Σ w_p,i(r_p,i − r_b,i)`）。两套各自自洽、**混用必破坏恒等式**；
    要与后者对齐只需把本函数的 `selection + interaction` 相加（无需改代码）。

    边界约定（与上游 methodology.md §1 逐条一致）：
    * 组合在某行业无持仓（wp_ind=0）→ 该行业 `rp := rb`，选股/交互自然为 0；
    * 基准在某行业无权重（wb_ind=0）→ `rb := rp`，超额全部计入配置项；
    * 两边权重均为 0 → 收益率记 0，三项恒为 0（避免 `0 × NaN = NaN` 混进报告）。

    返回 `(行业明细 DataFrame, Rp, Rb)`；恒等式不成立直接 `AssertionError`（fail-closed）。
    """
    need = {"sector", "wp", "wb", "ret"}
    missing = need - set(g.columns)
    if missing:
        raise ValueError(f"单期面板缺列：{sorted(missing)}")
    if g.empty:
        raise ValueError("单期面板为空")

    grp = g.groupby("sector", sort=True)
    wp = grp["wp"].sum()
    wb = grp["wb"].sum()
    rp = (g["wp"] * g["ret"]).groupby(g["sector"]).sum() / wp.replace(0.0, np.nan)
    rb = (g["wb"] * g["ret"]).groupby(g["sector"]).sum() / wb.replace(0.0, np.nan)
    rp = rp.fillna(rb).fillna(0.0)          # wp=0 → 用 rb；两边皆 0 → 0
    rb = rb.fillna(rp).fillna(0.0)          # wb=0 → 用 rp；两边皆 0 → 0

    Rp = float((g["wp"] * g["ret"]).sum())
    Rb = float((g["wb"] * g["ret"]).sum())
    out = pd.DataFrame({
        "wp": wp, "wb": wb, "rp": rp, "rb": rb,
        "allocation": (wp - wb) * (rb - Rb),
        "selection": wb * (rp - rb),
        "interaction": (wp - wb) * (rp - rb),
    })
    out["total"] = out[EFFECT_COLS].sum(axis=1)

    if out[EFFECT_COLS].isna().any().any():
        raise AssertionError("单期归因出现 NaN 效应（检查权重/收益输入）")
    residual = float(out["total"].sum() - (Rp - Rb))
    if abs(residual) > identity_tol:
        raise AssertionError(f"单期归因恒等式失效：各项加总 − 主动收益 = {residual:.3e}")
    return out, Rp, Rb


def brinson_multi_period(panel: pd.DataFrame, identity_tol: float = DEFAULT_IDENTITY_TOL):
    """逐期 Brinson-Fachler + Carino 几何链接 → 跨期可加的行业归因。

    `panel` 列：`[date, sector, wp, wb, ret]`（长表，`date` 为归因期，通常一天一期）。
    返回 dict：`linked`（行业×效应，已链接）/ `periods`（逐期 Rp/Rb/主动收益/缩放系数）/
    `Rp_total` / `Rb_total` / `residual` / `n_periods`。
    """
    need = {"date", "sector", "wp", "wb", "ret"}
    missing = need - set(panel.columns)
    if missing:
        raise ValueError(f"多期面板缺列：{sorted(missing)}")
    if panel.empty:
        raise ValueError("多期面板为空")

    period_ret: dict = {}
    for date, g in panel.groupby("date", sort=True):
        period_ret[date] = (float((g["wp"] * g["ret"]).sum()),
                            float((g["wb"] * g["ret"]).sum()))
    scales, rp_cum, rb_cum = carino_scales(period_ret)

    scaled, rows = [], []
    for date, g in panel.groupby("date", sort=True):
        eff, Rp, Rb = brinson_single_period(g, identity_tol=identity_tol)
        scaled.append(eff[EFFECT_COLS + ["total"]] * scales[date])
        rows.append({"date": date, "Rp": Rp, "Rb": Rb, "active": Rp - Rb,
                     "carino_k": kappa(Rp, Rb), "scale": scales[date]})
    linked = pd.concat(scaled).groupby(level=0).sum()

    # 区间平均权重（先按日汇总到行业、再跨期取均值）便于阅读
    avg_w = (panel.groupby(["date", "sector"])[["wp", "wb"]]
             .sum().groupby("sector").mean())
    linked = avg_w.join(linked, how="right").fillna(0.0).sort_values("total", ascending=False)

    residual = float(linked["total"].sum() - (rp_cum - rb_cum))
    # 容差随期数放大：浮点误差按期数线性累积（与上游同处理）
    tol = identity_tol * max(1, len(period_ret))
    if abs(residual) > tol:
        raise AssertionError(
            f"多期链接恒等式失效：Σ链接效应 − 区间主动收益 = {residual:.3e}（容差 {tol:.1e}）")
    return {"linked": linked, "periods": pd.DataFrame(rows).sort_values("date"),
            "Rp_total": rp_cum, "Rb_total": rb_cum, "residual": residual,
            "n_periods": len(period_ret), "tolerance": tol}


# ══════════════════════════════════════════════════════════════════
# 2. 数据适配层（本仓：PIT 申万行业 / 回测持仓 / 实盘持仓）
# ══════════════════════════════════════════════════════════════════
_SW_DB = CACHE_DIR / "sw_industry.db"
_SW_TABLE = "sw_industry_history"


def industry_matrix(dates, codes, level: str = "l1", by: str = "start") -> tuple:
    """PIT 行业矩阵（dates × codes）：每格 = 该日**生效**的行业标签。

    口径与 `data/industry_asof.py` 完全一致（同一张表、同一 `start_date <= asof` 取最新语义、
    同一 `normalize_code` 做键归一），但**向量化**：全表 12,925 行一次读入，按 code 用
    `searchsorted` 定位每条 panel 日期所属的行业区间 —— 逐日调 `industry_asof()` 会因
    `lru_cache(maxsize=32)` 在 1,500 个交易日上**全部未命中**（等价全表扫描 1,500 次）。

    ★**列名 = 调用方传入的代码原样**（不改成 6 位裸码）：面板列是 `600519.SH` 这类带后缀格式，
    若这里输出裸码，`reindex(columns=...)` 会**静默全落空**（实测：整池被归入 `未分类`、
    配置/交互恒为 0）——归一化只用于查表键，不外泄到返回值。

    返回 `(标签矩阵 DataFrame, coverage dict)`；`by="update"` 改用下发日（更严格 PIT）。
    """
    col = "update_date" if str(by) == "update" else "start_date"
    dates = [str(d) for d in dates]
    labels_in = [str(c) for c in codes]                      # 原样保留（可重复则首个胜出）
    seen, cols = set(), []
    for c in labels_in:
        if c not in seen:
            seen.add(c)
            cols.append(c)
    out = pd.DataFrame(index=dates, columns=cols, dtype=object)

    if not _SW_DB.exists():
        return out, {"err": f"{_SW_DB.name} 不存在", "n_codes": len(cols)}
    con = connect_ro(_SW_DB, timeout=30)
    try:
        rows = con.execute(
            f'SELECT code,{col},l1_code,l2_code,industry_code FROM "{_SW_TABLE}" '
            f'WHERE {col} IS NOT NULL AND {col}<>"" ORDER BY code,{col}').fetchall()
    finally:
        con.close()

    keys = {"l1": 2, "l2": 3, "industry": 4}
    ki = keys.get(str(level), 2)
    per_code: dict = {}
    for r in rows:
        per_code.setdefault(normalize_code(r[0]), []).append((str(r[1]), r[ki]))

    d_arr = np.array(dates, dtype="U10")
    hit = 0
    for c in cols:
        recs = per_code.get(normalize_code(c))
        if not recs:
            continue
        starts = np.array([x[0] for x in recs], dtype="U10")
        labels = np.array([x[1] if x[1] is not None else "" for x in recs], dtype=object)
        idx = np.searchsorted(starts, d_arr, side="right") - 1
        vals = np.where(idx >= 0, labels[np.clip(idx, 0, len(labels) - 1)], "").astype(object)
        vals[idx < 0] = None                      # 该日之前尚无行业记录 → 缺标签
        out[c] = vals
        hit += 1
    cov = {
        "asof_dates": [dates[0], dates[-1]] if dates else [],
        "n_codes": len(cols),
        "n_codes_with_history": hit,
        "code_coverage": round(hit / max(len(cols), 1), 4),
        "by": "update" if str(by) == "update" else "start",
        "level": str(level),
        "source": f"{_SW_DB.name}::{_SW_TABLE}",
    }
    return out, cov


def engine_hold_matrix(panel: dict, score: pd.DataFrame, topn: int, rebalance=20,
                       warmup: int = 60):
    """复刻 `bt_runner._period_backtest` 的持仓矩阵（T+1 开盘买入 + 一字板过滤 + 跌停顺延）。

    返回 `(hold, entry, info)`：`hold/entry` 为 dates×codes 的 bool/float 矩阵；
    `info` 含调仓次数、入选数、**一字板不可买剔除数**（供报告披露）。

    ★与 `bt_runner` 的唯一差别是"记录持仓"而不是"直接算收益"——买入/卖出判定复用其
    `_mark_holds` / `_limit_down_locked`，因此口径不会分叉（并有 `verify_engine_same_source` 兜底）。
    """
    from backtest.bt_runner import _limit_down_locked, _mark_holds

    closes, opens, highs = panel["close"], panel["open"], panel["high"]
    lows = panel.get("low")
    cols_pos = {c: i for i, c in enumerate(closes.columns)}
    last_pos = len(closes.index) - 1
    locked_arr = (_limit_down_locked(opens, lows).to_numpy() if lows is not None else None)
    hold = pd.DataFrame(0.0, index=closes.index, columns=closes.columns)
    entry = pd.DataFrame(False, index=closes.index, columns=closes.columns)

    if not isinstance(rebalance, int):
        raise ValueError("engine_hold_matrix 目前只支持整数交易日调仓（与工厂链一致）")
    positions = list(range(int(warmup), len(closes.index), int(rebalance)))
    if positions and positions[-1] < len(closes.index) - 1:
        positions.append(len(closes.index) - 1)

    n_reb = n_pick = n_unbuyable = 0
    for i, pos in enumerate(positions[:-1]):
        nxt_pos = positions[i + 1]
        sc = score.iloc[pos].dropna()
        if len(sc) < topn:
            continue
        picks = sc.nlargest(topn).index.tolist()
        buy_pos = pos + 1
        if buy_pos > nxt_pos:
            continue
        bo = opens.iloc[buy_pos].reindex(picks)
        bh = highs.iloc[buy_pos].reindex(picks)
        buyable = bo[(bo < bh - 1e-9)].index
        n_reb += 1
        n_pick += len(buyable)
        n_unbuyable += int(len(picks) - len(buyable))
        if len(buyable) < 1:
            continue
        _mark_holds(hold, entry, locked_arr, cols_pos, buyable, buy_pos, nxt_pos, last_pos)
    info = {"n_rebalance": n_reb, "n_picks_buyable": n_pick,
            "n_picks_unbuyable": n_unbuyable, "rebalance": int(rebalance),
            "warmup": int(warmup), "topn": int(topn)}
    return hold, entry, info


def engine_daily_returns(panel: dict, hold: pd.DataFrame, entry: pd.DataFrame) -> pd.DataFrame:
    """与 `bt_runner._holds_to_returns` **逐字同口径**的个股日收益矩阵。

    买入日（entry）= `close/open − 1`；其余日 = `close.pct_change()`（**注意不是** `close/preclose−1`）；
    **非持有日置空**（同主引擎 `.where(hold>0)`），缺收益按 0 计。

    ★为什么不用 `preclose`：`factors/factory/panel.py` 的面板另有一版
    `ret = close/preclose − 1`，本机实测两版在 **1,539 个交易日里有 12 天不同**
    （组合日收益最大差 1.23e-3，见 `_qskills/dbg_samesource.py` 复算）——归因必须与
    **产出组合收益的那个引擎**同源，故选 `pct_change()`；两条链是否一致由
    `verify_engine_same_source()` 逐日钉死（实测 max|Δ| = 0）。
    """
    closes, opens = panel["close"], panel["open"]
    contrib = closes.pct_change().where(hold > 0)
    contrib = contrib.mask(entry, closes / opens - 1.0)
    return contrib.fillna(0.0)


def verify_engine_same_source(panel: dict, score: pd.DataFrame, topn: int, rebalance=20,
                              tol: float = 1e-12) -> dict:
    """★同源校验：本模块复刻的日收益序列 vs `bt_runner._period_backtest` 实测输出。

    两条链必须**逐日相等**；不等即说明口径已分叉（例如 bt_runner 改了买入/卖出规则），
    此时直接报错而不是给出一个"看着对"的归因。实测本项目 max|Δ| = 0（1,539 个交易日）。
    """
    from backtest.bt_runner import _period_backtest

    hold, entry, _info = engine_hold_matrix(panel, score, topn, rebalance)
    ret = engine_daily_returns(panel, hold, entry)
    n = hold.sum(axis=1)
    mine = (ret.sum(axis=1) / n.replace(0, np.nan)).fillna(0.0)
    theirs = _period_backtest(panel["close"], panel["open"], panel["high"], score,
                              topn, rebalance=rebalance, lows=panel.get("low"))
    theirs = theirs.reindex(mine.index).fillna(0.0)
    diff = float((mine - theirs).abs().max())
    if diff > tol:
        raise AssertionError(
            f"引擎同源校验失败：本模块与 _period_backtest 日收益最大差 {diff:.3e} > {tol:.1e}"
            "（口径已分叉，拒绝出归因报告）")
    return {"max_abs_diff": diff, "tol": tol, "n_days": int(len(mine)), "same_source": True}


def audit_return_definitions(panel: dict, score: pd.DataFrame, topn: int, rebalance=20,
                             tol: float = 1e-12) -> dict:
    """口径审计：**`close/preclose − 1` 与 `close.pct_change()` 在组合层差多少天**。

    为什么需要它：本仓同一份面板存在**两版日收益定义** ——
      · `backtest/bt_runner.py::_holds_to_returns`  → `closes.pct_change()`（组合引擎用）
      · `factors/factory/panel.py::load_panel`     → `ret = close/preclose − 1`（工厂链用）
    两者在停牌/复权衔接/首日等情形下**不必然相等**；若归因用了 A 版、回测用了 B 版，
    两条链的数字会悄悄分叉（本仓明确警告过"口径漂移是量化里最难查的 bug"）。
    本函数把差异**如实量化并打印**（不判对错，只给事实），供报告口径章节引用。

    返回 `{n_days, n_days_differ, max_abs_diff, worst_date, by_definition}`。
    """
    closes, opens = panel["close"], panel["open"]
    hold, entry, _info = engine_hold_matrix(panel, score, topn, rebalance)
    n = hold.sum(axis=1).replace(0, np.nan)

    a = closes.pct_change().where(hold > 0)
    a = a.mask(entry, closes / opens - 1.0).fillna(0.0)
    ser_a = (a.sum(axis=1) / n).fillna(0.0)

    pre = panel.get("preclose")
    if pre is None:
        return {"err": "面板无 preclose 列，无法比较两版收益定义"}
    b = (closes / pre - 1.0).replace([np.inf, -np.inf], np.nan).where(hold > 0)
    b = b.mask(entry, closes / opens - 1.0).fillna(0.0)
    ser_b = (b.sum(axis=1) / n).fillna(0.0)

    d = (ser_a - ser_b).abs()
    diff_days = d[d > tol]
    return {
        "n_days": int(len(d)),
        "n_days_differ": int(len(diff_days)),
        "max_abs_diff": float(d.max()) if len(d) else 0.0,
        "worst_date": str(d.idxmax()) if len(d) else None,
        "by_definition": {"bt_runner": "close.pct_change()", "factory_panel": "close/preclose - 1"},
        "differ_dates": [str(x) for x in diff_days.index.tolist()],
    }


def portfolio_weights_from_json(path: str | Path) -> tuple:
    """实盘持仓（`logs/portfolio_*.json`）→ 每日等权持仓矩阵（dates × codes）。

    ★**只算"真持仓"**：`status='holding'` + `status='exit'`（退出日之前持有）。
    **`over_limit` 必须排除** —— `strategy/portfolio.py` 的状态机语义是「超 5 只纪律拒绝
    （**保留记录但不入持仓**）」，页面的持仓计数（`status()`）也只数 `holding`：
    把它当成持仓会让归因凭空多出一只**从没买过**的股票（本轮实测踩到：`600177 雅戈尔`
    over_limit 却进了归因表、占 1/6 权重）。排除项在 `meta["excluded"]` 里如实列出。

    退出日：取 `exit.date`（`portfolio.sell()` 记录的真实卖出日；实测 `exit.price` 恒为空、
    无法反推，故只用日期）。

    返回 `(wp, meta)`；`wp` 每行加总为 1（无持仓日为空行，从面板中剔除）。
    """
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"持仓文件不存在：{p}")
    d = json.loads(p.read_text(encoding="utf-8"))
    pos = [x for x in (d.get("positions") or []) if isinstance(x, dict)]
    if not pos:
        raise ValueError(f"{p.name} 无 positions —— 无法归因")

    spans, skipped, excluded = [], [], []
    for x in pos:
        code = str(x.get("code") or "").strip()
        start = str(x.get("entry_date") or "")[:10]
        st = str(x.get("status") or "")
        if not code or not start:
            skipped.append({"code": code, "why": "缺 code/entry_date"})
            continue
        if st not in ("holding", "exit"):
            excluded.append({"code": code, "status": st,
                             "why": "非真持仓（如 over_limit=≤5 纪律拒绝，保留记录但不入持仓）"})
            continue
        end = ""
        if st == "exit":
            ex = x.get("exit") or {}
            end = str(ex.get("date") or "")[:10]
        spans.append((code, start, end, st))

    if not spans:
        raise ValueError("无可用持仓区间（全部缺 entry_date 或全部非真持仓）")
    dates = sorted({s for _c, s, _e, _st in spans})
    last = max([e for _c, _s, e, _st in spans if e] or dates)   # 区间末 = 最晚的退出日（无退出则=入场日）
    all_dates = pd.date_range(min(dates), last, freq="D").strftime("%Y-%m-%d").tolist()
    # 只保留交易日（用 bars.db 日历裁剪，避免周末/停牌日造出 0 收益期）
    cal = _trading_days(min(dates), last)
    use = [d for d in all_dates if d in cal] or all_dates

    codes = sorted({c for c, _s, _e, _st in spans})
    hold = pd.DataFrame(0.0, index=use, columns=codes)
    for code, start, end, _st in spans:
        stop = end or use[-1]
        m = (hold.index >= start) & (hold.index <= stop)
        hold.loc[m, code] = np.maximum(hold.loc[m, code].to_numpy(), 1.0)
    wp = hold.div(hold.sum(axis=1).replace(0, np.nan), axis=0).dropna(how="all")
    wp = wp.fillna(0.0)
    meta = {"source": str(p), "n_positions": len(pos), "n_codes": len(codes),
            "n_days": int(len(wp)), "start": str(wp.index[0]), "end": str(wp.index[-1]),
            "skipped": skipped, "excluded": excluded,
            "status_of": {c: st for c, _s, _e, st in spans}}
    return wp, meta


def _trading_days(start: str, end: str) -> set:
    """bars.db 交易日集合（只读；缺库则返回空集 → 调用方回退自然日）。"""
    try:
        con = connect_ro(CACHE_DIR / "bars.db", timeout=30)
        try:
            rows = con.execute("SELECT DISTINCT date FROM daily_bar WHERE date>=? AND date<=?",
                               (start, end)).fetchall()
        finally:
            con.close()
        return {str(r[0]) for r in rows}
    except Exception:
        return set()


def _load_close_matrix(codes, start: str, end: str) -> tuple:
    """宽表收盘价（dates × codes，前复权 qfq）+ 数据覆盖信息。

    只读 `data/cache.py::DailyCache`（全仓唯一取数接口）；**缺数据的代码如实记录**，
    不做任何填充冒充（`AGENTS.md` 数据边界）。
    """
    from data.cache import DailyCache
    batch = DailyCache().get_daily_batch(list(codes), start=str(start), end=str(end),
                                        adjust="qfq", fields=["close"])
    cols, missing = {}, []
    for c in codes:
        df = batch.get(c)
        if df is None or not len(df):
            missing.append(str(c))
            continue
        cols[str(c)] = pd.to_numeric(df.set_index("date")["close"], errors="coerce")
    if not cols:
        raise ValueError("全部代码在 bars.db 均无收盘价 —— 无法归因")
    close = pd.DataFrame(cols)
    close.index = close.index.astype(str)
    close = close.sort_index()
    info = {"source": "bars.db::daily_bar", "adjust": "qfq", "n_codes": len(list(codes)),
            "n_loaded": len(cols), "n_missing": len(missing), "missing": missing[:20],
            "start": str(close.index[0]), "end": str(close.index[-1]), "n_days": int(len(close))}
    return close, info


def benchmark_weights(wp: pd.DataFrame, valid: pd.DataFrame, mode: str = "universe"):
    """基准权重矩阵（与 wp 同形）。

    * `universe`：每个归因期对"当日有有效收益的全体池成员"等权；
    * `held_union`：对"本区间内曾被持有过（wp>0）的股票"等权（上游默认口径）。
      若某成员当日无有效收益 → 剔除后重新归一（该日仍 Σwb = 1，恒等式不受影响）。
    """
    mode = str(mode)
    if mode == "universe":
        base = valid.astype(float)
    elif mode == "held_union":
        held = (wp > 0).any(axis=0)
        base = valid.loc[:, held].astype(float)
    else:
        raise ValueError(f"不支持 --benchmark {mode}（可选 universe / held_union）")
    s = base.sum(axis=1)
    wb = base.div(s.replace(0, np.nan), axis=0)
    # ★列必须与 wp 完全对齐：`held_union` 模式下基准只覆盖"曾持有过"的代码，
    #   直接返回会让下游 `wb[c]` 对未持有代码 KeyError（构造期就炸，不是静默错）。
    wb = wb.reindex(index=wp.index, columns=wp.columns).fillna(0.0)
    return wb, {"mode": mode, "n_names_by_day_mean": float(s.mean())}


def build_long_panel(wp: pd.DataFrame, wb: pd.DataFrame, ret: pd.DataFrame,
                     sector: pd.DataFrame, fallback: str = FALLBACK_SECTOR):
    """宽表 → 归因长表 `[date, symbol, sector, wp, wb, ret]`（只保留 wp>0 或 wb>0 的行）。

    `sector` 为 PIT 行业矩阵（dates × codes）与 wp 同形；缺失标签归入 `fallback`（报告会给出占比）。
    """
    idx = wp.index.intersection(wb.index).intersection(ret.index).intersection(sector.index)
    cols = wp.columns.intersection(wb.columns).intersection(ret.columns)
    if len(idx) == 0 or len(cols) == 0:
        raise ValueError("权重/收益/行业矩阵无公共日期或代码")
    ws, wbs = wp.loc[idx, cols], wb.loc[idx, cols]
    rs = ret.loc[idx, cols]
    sec = sector.reindex(index=idx, columns=cols)
    # 缺标签（NaN/None/空串）→ fallback 桶：保证每个持仓股都落在某个行业里，Σ行业权重恒为 1
    sec = sec.mask(sec.isna() | sec.eq(""), fallback)
    keep = (ws > 0) | (wbs > 0)
    out = pd.DataFrame({
        "date": np.repeat(idx.to_numpy(), len(cols)),
        "symbol": np.tile(cols.to_numpy(), len(idx)),
        "sector": sec.to_numpy().ravel(),
        "wp": ws.to_numpy().ravel(),
        "wb": wbs.to_numpy().ravel(),
        "ret": rs.to_numpy().ravel(),
    })
    out["keep"] = keep.to_numpy().ravel()
    out = out[out["keep"]].drop(columns=["keep"]).reset_index(drop=True)
    out["date"] = out["date"].astype(str)
    n_unmapped = int((sec.astype(str).to_numpy().ravel() == fallback).sum())
    n_cells = int(sec.size)
    return out, {"n_rows": int(len(out)), "n_days": int(len(idx)), "n_symbols": int(len(cols)),
                 "fallback_sector": fallback,
                 "fallback_cell_share": round(n_unmapped / max(n_cells, 1), 6)}


def validate_panel(panel: pd.DataFrame, weight_sum_tol: float, max_abs_return: float):
    """输入校验（不符合就报错/告警，**不静默处理**）—— 与上游输入契约同思路。

    返回 `(warnings, checks)`；错误直接抛异常（重复主键 / 权重不加总 / 收益非法）。
    """
    if panel.duplicated(["date", "symbol"]).any():
        n = int(panel.duplicated(["date", "symbol"]).sum())
        raise AssertionError(f"面板存在重复 (date, symbol) 主键 {n} 行 —— 会导致重复计权，拒绝归因")
    for col in ("wp", "wb"):
        s = panel.groupby("date")[col].sum()
        bad = s[(s - 1.0).abs() > weight_sum_tol]
        if len(bad):
            raise AssertionError(
                f"{col} 每日加总偏离 1 超过 {weight_sum_tol:g}：{len(bad)} 期，"
                f"最差 {float((bad - 1.0).abs().max()):.3e}（不静默归一化）")
    warns, checks = [], {}
    bad_ret = panel["ret"].abs() > max_abs_return
    checks["n_rows"] = int(len(panel))
    checks["n_days"] = int(panel["date"].nunique())
    checks["n_sectors"] = int(panel["sector"].nunique())
    if int(bad_ret.sum()):
        n = int(bad_ret.sum())
        warns.append(f"{n} 行 |日收益| > {max_abs_return:.0%}（A股单日涨跌幅一般 ≤20%，"
                     f"多为未复权/停牌复牌/异常数据，需核对收益口径）")
        checks["n_extreme_return_rows"] = n
        checks["max_abs_return_observed"] = float(panel["ret"].abs().max())
    return warns, checks


# ══════════════════════════════════════════════════════════════════
# 3. 主流程
# ══════════════════════════════════════════════════════════════════
def run_attribution(score: pd.DataFrame = None, panel: dict = None, wp: pd.DataFrame = None,
                    benchmark: str = "universe", topn: int = 20, rebalance: int = 20,
                    stocks: int = 300, start: str = "2020-07-01", level: str = "l1",
                    by: str = "start", cfg: dict = None, label: str = "",
                    weights_meta: dict = None) -> dict:
    """端到端归因：构造权重/收益/行业 → 长表 → 校验 → Brinson-Fachler + Carino → 报告数据。

    两条入口：
    * `wp` 给定（每日等权持仓矩阵，来自实盘 json）→ **实盘持仓组合**；基准 `universe` 时
      把 `bt_runner._load_pool` 的池成员一并纳入基准（否则"自己对自己"，主动权重恒 0、
      三项效应全 0 —— 那才是真正的错）；
    * `score` 给定（配合 `panel`，缺省自动 `factors.factory.panel.load_panel`）→ **回测/工厂候选组合**。
    """
    cfg = cfg or load_config()[0]
    g = cfg.get("guards", {})
    w_tol = float(g.get("weight_sum_tol", DEFAULT_WEIGHT_SUM_TOL))
    i_tol = float(g.get("identity_tol", DEFAULT_IDENTITY_TOL))
    r_cap = float(g.get("max_abs_return", DEFAULT_MAX_ABS_RETURN))
    fallback = str(cfg.get("defaults", {}).get("fallback_sector", FALLBACK_SECTOR))
    t0 = time.time()
    checks, warns, extra = {}, [], {}

    if wp is not None:                                        # ── 实盘/外部持仓入口
        mode = "portfolio"
        wp_raw = wp.copy()
        held = [str(c) for c in wp_raw.columns]
        if str(benchmark) == "universe":
            from backtest.bt_runner import _load_pool
            codes = sorted(set(held) | {str(c) for c in _load_pool(int(stocks))})
        else:
            codes = sorted(set(held))
        close, pinfo = _load_close_matrix(codes, str(wp_raw.index[0]), str(wp_raw.index[-1]))
        extra["prices"] = pinfo
        dropped = [c for c in held if c not in close.columns]
        kept = [c for c in held if c in close.columns]
        if not kept:
            raise ValueError("持仓股在 bars.db 全部无收盘价 —— 无法归因")
        if dropped:
            warns.append(f"{len(dropped)} 只持仓股在 bars.db 无收盘价，已剔除并重新归一：{dropped[:8]}")
        extra["portfolio_dropped"] = dropped
        idx = close.index.intersection(pd.Index([str(d) for d in wp_raw.index]))
        if len(idx) == 0:
            raise ValueError("持仓区间与 bars.db 交易日无交集")
        W = wp_raw.reindex(index=idx, columns=kept).fillna(0.0)
        W = W.div(W.sum(axis=1).replace(0, np.nan), axis=0).fillna(0.0)
        wp = W.reindex(index=idx, columns=codes).fillna(0.0)
        cidx = close.loc[idx].reindex(columns=codes)
        ret = cidx.pct_change().replace([np.inf, -np.inf], np.nan).fillna(0.0)
        valid = cidx.notna() & (cidx > 0)
    else:                                                     # ── 回测/工厂候选入口
        if panel is None:
            from factors.factory.panel import load_panel
            panel = load_panel(stocks=int(stocks))
        if score is None:
            raise ValueError("score 与 wp 至少给一个")
        mode = "engine"
        extra["engine_same_source"] = verify_engine_same_source(panel, score, int(topn), int(rebalance))
        hold, entry, info = engine_hold_matrix(panel, score, int(topn), int(rebalance))
        extra["engine"] = info
        ret = engine_daily_returns(panel, hold, entry)
        n = hold.sum(axis=1)
        keep_days = n[n > 0].index
        if len(keep_days) == 0:
            raise ValueError("持仓矩阵全 0（无任何买入）—— 检查 topn/调仓/一字板过滤")
        wp = hold.div(hold.sum(axis=1).replace(0, np.nan), axis=0).loc[keep_days].fillna(0.0)
        ret = ret.loc[keep_days]
        pre = panel.get("preclose")
        px = panel["close"]
        valid = (px.notna() & (px > 0)) if pre is None else (
            px.notna() & (px > 0) & pre.notna() & (pre > 0))
        valid = valid.loc[keep_days]
        codes = list(wp.columns)

    wb, extra["benchmark"] = benchmark_weights(wp, valid, benchmark)

    # 行业（PIT 申万）：只对"至少在一边有权重"的代码取标签，减少无用计算
    live_codes = [c for c in codes if bool((wp[c] > 0).any() or (wb[c] > 0).any())]
    sec, cov = industry_matrix(list(wp.index), live_codes, level=level, by=by)
    extra["industry"] = cov

    wp_sum = wp.sum(axis=1)
    bad = wp_sum[(wp_sum - 1.0).abs() > w_tol]
    if len(bad):
        raise AssertionError(f"组合权重加总偏离 1 超容差：{len(bad)} 期（最差 "
                             f"{float((bad - 1.0).abs().max()):.3e}）")

    long, lmeta = build_long_panel(wp, wb, ret, sec, fallback=fallback)
    long = long[long["date"].astype(str) >= str(start)]
    if long.empty:
        raise ValueError(f"start={start} 之后无归因期")
    lmeta["n_days_after_start"] = int(long["date"].nunique())
    extra["panel"] = lmeta
    if mode == "engine":
        meta = panel.get("__meta__") or {}
        lmeta["pool"] = meta.get("pool")
        lmeta["panel_meta"] = {k: v for k, v in meta.items() if k != "codes"}

    w_warns, w_checks = validate_panel(long, w_tol, r_cap)
    warns += w_warns
    checks.update(w_checks)

    res = brinson_multi_period(long, identity_tol=i_tol)
    rep = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "label": label or (weights_meta or {}).get("label") or mode,
        "mode": mode,
        "params": {"topn": int(topn), "rebalance": int(rebalance), "stocks": int(stocks),
                   "start": str(start), "benchmark": str(benchmark), "industry_level": level,
                   "industry_by": by, "fallback_sector": fallback},
        "window": {"start": str(long["date"].min()), "end": str(long["date"].max()),
                   "n_periods": int(res["n_periods"])},
        "headline": {
            "Rp_total": res["Rp_total"], "Rb_total": res["Rb_total"],
            "active_total": res["Rp_total"] - res["Rb_total"],
            "allocation": float(res["linked"]["allocation"].sum()),
            "selection": float(res["linked"]["selection"].sum()),
            "interaction": float(res["linked"]["interaction"].sum()),
            "identity_residual": res["residual"], "identity_tolerance": res["tolerance"],
        },
        "industries": _industries_payload(res["linked"], cfg),
        "periods": res["periods"].to_dict("records"),
        "checks": checks, "warnings": warns, "extra": extra,
        "source": {"method": "Brinson-Fachler (1985) + Carino (1999)",
                   "methodology_ref": "quantskills/skill-portfolio-attribution "
                                      "(GPL-3.0-only, references/methodology.md) —— 仅借鉴公开公式",
                   "module": "risk/portfolio_attribution.py",
                   "venue": str(BASE)},
        "elapsed_s": round(time.time() - t0, 3),
    }
    if weights_meta:
        rep["weights_meta"] = weights_meta
    if _keep_daily(cfg):
        rep["daily"] = long.to_dict("records")
    return rep


def _keep_daily(cfg: dict) -> bool:
    return bool((cfg.get("output") or {}).get("keep_daily", False))


def _industries_payload(linked: pd.DataFrame, cfg: dict) -> list:
    """行业归因表 → JSON 友好结构（含可选中文名，来自 config.industry_names）。"""
    names = cfg.get("industry_names") or {}
    rows = []
    for sec, r in linked.iterrows():
        rows.append({
            "sector": str(sec), "name": str(names.get(str(sec)) or ""),
            "wp_mean": round(float(r.get("wp", 0.0)), 6),
            "wb_mean": round(float(r.get("wb", 0.0)), 6),
            "allocation": float(r["allocation"]), "selection": float(r["selection"]),
            "interaction": float(r["interaction"]), "total": float(r["total"]),
        })
    return rows


# ══════════════════════════════════════════════════════════════════
# 4. 报告层
# ══════════════════════════════════════════════════════════════════
def _pct(x) -> str:
    try:
        return f"{float(x) * 100:+.3f}%"
    except Exception:
        return "—"


def render_text(rep: dict) -> str:
    """终端文本报告（对齐上游的"先给结论、再给行业表、最后给口径"顺序）。"""
    h = rep["headline"]
    L = ["=" * 78,
         f"组合绩效归因（Brinson-Fachler + Carino）   {rep['label']}   {rep['generated_at']}",
         "=" * 78,
         f"区间：{rep['window']['start']} ~ {rep['window']['end']}  "
         f"（{rep['window']['n_periods']} 期）  基准：{rep['params']['benchmark']}",
         f"组合累计 {_pct(h['Rp_total'])}   基准累计 {_pct(h['Rb_total'])}   "
         f"主动 {_pct(h['active_total'])}",
         "-" * 78,
         f"配置效应 {_pct(h['allocation'])}   选股效应 {_pct(h['selection'])}   "
         f"交互效应 {_pct(h['interaction'])}",
         f"恒等式残差 {h['identity_residual']:.3e}（容差 {h['identity_tolerance']:.1e}）",
         "-" * 78,
         f"{'行业':<8}{'名称':<10}{'平均wp':>9}{'平均wb':>9}{'配置':>10}{'选股':>10}{'交互':>10}{'合计':>10}"]
    for r in rep["industries"][:15]:
        L.append(f"{r['sector']:<8}{(r['name'] or '—'):<10}{r['wp_mean']:>9.3f}{r['wb_mean']:>9.3f}"
                 f"{_pct(r['allocation']):>10}{_pct(r['selection']):>10}"
                 f"{_pct(r['interaction']):>10}{_pct(r['total']):>10}")
    L.append("-" * 78)
    e = rep["extra"]
    if e.get("engine"):
        L.append(f"调仓 {e['engine']['n_rebalance']} 次 · 入选 {e['engine']['n_picks_buyable']} 只次 · "
                 f"一字板不可买剔除 {e['engine']['n_picks_unbuyable']} 只次")
    if e.get("industry"):
        L.append(f"行业口径 {e['industry'].get('level')} / by={e['industry'].get('by')} · "
                 f"代码覆盖 {e['industry'].get('code_coverage')}")
    for w in rep["warnings"]:
        L.append(f"[WARN] {w}")
    L.append("=" * 78)
    return "\n".join(L)


def render_md(rep: dict) -> str:
    """Markdown 研究报告（同本仓 `研究_*.md` 惯例：结论 + 表 + 口径/边界 + 复跑命令）。"""
    h = rep["headline"]
    e, p = rep["extra"], rep["params"]
    L = [f"# 组合归因（Brinson-Fachler + Carino）· {rep['label']}", "",
         f"> 生成：`risk/portfolio_attribution.py` · {rep['generated_at']} · "
         f"区间 **{rep['window']['start']} ~ {rep['window']['end']}**（{rep['window']['n_periods']} 期）",
         "",
         "## 一、结论（链接后，跨期可加）", "",
         "| 项 | 值 |", "|---|---:|",
         f"| 组合累计收益 Rp | **{_pct(h['Rp_total'])}** |",
         f"| 基准累计收益 Rb | **{_pct(h['Rb_total'])}** |",
         f"| 区间主动收益 | **{_pct(h['active_total'])}** |",
         f"| 配置效应（行业轮动） | {_pct(h['allocation'])} |",
         f"| 选股效应（行业内选股） | {_pct(h['selection'])} |",
         f"| 交互效应 | {_pct(h['interaction'])} |",
         f"| 恒等式残差 | {h['identity_residual']:.3e}（容差 {h['identity_tolerance']:.1e}） |",
         "",
         f"**怎么读**：配置为正 = 超配了跑赢基准的行业/低配了跑输的行业；选股为正 = 行业内部挑的股票赢了"
         f"该行业基准；交互是「主动权重 × 主动选股」的二阶项，显著大说明押注集中。",
         "",
         "## 二、行业归因（链接后）", "",
         "| 行业 | 名称 | 平均 wp | 平均 wb | 配置 | 选股 | 交互 | 合计 |",
         "|---|---|---:|---:|---:|---:|---:|---:|"]
    for r in rep["industries"]:
        L.append(f"| `{r['sector']}` | {r['name'] or '—'} | {r['wp_mean']:.3f} | {r['wb_mean']:.3f} | "
                 f"{_pct(r['allocation'])} | {_pct(r['selection'])} | {_pct(r['interaction'])} | "
                 f"**{_pct(r['total'])}** |")
    L += ["", "## 三、参数与口径", "",
          f"- 参数：topn={p['topn']} · rebalance={p['rebalance']} 交易日 · stocks={p['stocks']} · "
          f"start={p['start']} · 基准 `{p['benchmark']}` · 行业 `{p['industry_level']}`/by=`{p['industry_by']}`"]
    if rep["mode"] == "engine":
        L.append(f"- 执行口径：**T+1 开盘买入 + 一字板过滤 + 跌停封死出场顺延**，与 "
                 f"`backtest/bt_runner._period_backtest` **逐日同源**（同源校验 max|Δ| = "
                 f"{e.get('engine_same_source', {}).get('max_abs_diff')}，天数 "
                 f"{e.get('engine_same_source', {}).get('n_days')}）")
    else:
        L.append("- 执行口径：**实盘持仓**（`logs/portfolio_*.json` 的状态机 + `bars.db` 前复权日线）；"
                 "**不经过回测引擎**（成交由实盘决定），故无「同源校验」一项；"
                 "`over_limit`（≤5 纪律拒绝、从未买入）**已排除**，见下方持仓元信息")
    L.append(
          f"- 收益口径：日收益 = 买入/换仓日 `close/open−1`、其余 `close.pct_change()`（前复权 qfq），"
          f"缺收益按 0 —— 与主引擎 `_holds_to_returns` **逐字一致**；"
          f"★注意 `factors/factory/panel.py` 另有一版 `close/preclose−1`，两版实测 **12/1539 天不同**"
          f"（`--audit-return-defs` 可复算），本模块只认引擎那一版")
    L.append(
          f"- 行业口径：**PIT 申万**（`sw_industry.db::sw_industry_history`，按生效日取当日行业，**无前视**）；"
          f"代码覆盖 {e.get('industry', {}).get('code_coverage')}；无标签归入 `{p['fallback_sector']}`"
          f"（占比 {e.get('panel', {}).get('fallback_cell_share')}）")
    L.append("")
    if e.get("engine"):
        L.append(f"- 组合构造：{e['engine']}（一字板不可买 = 选到但买不进，已从持仓中剔除）")
    if e.get("benchmark"):
        L.append(f"- 基准构造：{e['benchmark']}")
    if e.get("industry"):
        L.append(f"- 行业来源：{e['industry']}")
    if e.get("weights_meta"):
        L.append(f"- 实盘持仓：{e['weights_meta']}")
    L += ["", "## 四、未通过/未做（必须与结论同页）", ""]
    L += [f"- （本模块文件头 §边界与未做：期内交易/成本未建模、选池含事后信息、未做因子面板归因、"
          f"实盘模式不含现金拖累、基准不含沪深300——原因见文件头）"]
    if rep["warnings"]:
        L += ["", "### 本次运行的告警", ""] + [f"- {w}" for w in rep["warnings"]]
    L += ["", "## 五、复跑命令", "", "```bash", _rerun_cmd(rep), "```", ""]
    return "\n".join(L)


def _rerun_cmd(rep: dict) -> str:
    p = rep["params"]
    py = r".venv\Scripts\python.exe"
    base = f"{py} -X utf8 risk\\portfolio_attribution.py"
    entry = (rep.get("params") or {}).get("entry") or {}
    if rep["mode"] == "engine":
        head = (f"--strategy {entry.get('strategy')}" if entry.get("strategy")
                else (f"--tokens \"{entry.get('tokens')}\"" if entry.get("tokens")
                      else f"--score-file \"{entry.get('score_file')}\""))
        return (f"{base} {head} --stocks {p['stocks']} --topn {p['topn']} "
                f"--rebalance {p['rebalance']} --start {p['start']} --benchmark {p['benchmark']}")
    src = (rep.get("weights_meta") or {}).get("source", "<持仓 json>")
    return f"{base} --portfolio \"{src}\" --benchmark {p['benchmark']} --start {p['start']}"


# ══════════════════════════════════════════════════════════════════
# 5. 自检（恒等式与护栏；思路同上游 validate.py，代码为本仓自行实现）
# ══════════════════════════════════════════════════════════════════
def _synth_panel(n_sym=40, n_day=60, n_sec=5, seed=7):
    """合成数据 → (长表面板, 符号→行业, 每日 (Rp,Rb))。"""
    rng = np.random.default_rng(seed)
    syms = [f"{i:06d}" for i in range(n_sym)]
    secs = {s: f"S{i % n_sec}" for i, s in enumerate(syms)}
    dates = pd.date_range("2024-01-01", periods=n_day, freq="B").strftime("%Y-%m-%d").tolist()
    rows = []
    for d in dates:
        wp = rng.dirichlet(np.ones(n_sym))
        wb = rng.dirichlet(np.ones(n_sym))
        ret = rng.normal(0.0005, 0.02, n_sym)
        for i, s in enumerate(syms):
            rows.append({"date": d, "symbol": s, "sector": secs[s],
                         "wp": float(wp[i]), "wb": float(wb[i]), "ret": float(ret[i])})
    return pd.DataFrame(rows)


def run_selftest(verbose: bool = True) -> int:
    """13 项恒等式/护栏自检 → 通过数（`--selftest` 与 `validation/test_portfolio_attribution.py` 共用）。"""
    ok = []
    fails = []

    def check(name, cond, detail=""):
        (ok if cond else fails).append(name)
        if verbose:
            print(("  [OK]   " if cond else "  [FAIL] ") + name + (("  " + str(detail)) if detail else ""))

    p = _synth_panel()

    # 1) 单期恒等式
    d0 = p[p["date"] == p["date"].iloc[0]]
    eff, Rp, Rb = brinson_single_period(d0)
    check("1 单期恒等式 Σ三项 == Rp−Rb",
          abs(float(eff["total"].sum()) - (Rp - Rb)) < 1e-12,
          f"res={float(eff['total'].sum()) - (Rp - Rb):.2e}")

    # 2) 零主动组合：wp == wb → 三项全 0
    z = d0.copy()
    z["wp"] = z["wb"]
    eff0, Rp0, Rb0 = brinson_single_period(z)
    check("2 零主动组合三项全 0", float(eff0[EFFECT_COLS].abs().to_numpy().max()) < 1e-15)

    # 3) 纯配置：行业权重不同但行业内选股与基准完全一致
    a = d0.copy()
    # 构造：wp 与 wb 在每个行业内等比例缩放（同一行业内部相对权重相同 → rp_ind == rb_ind）
    scale = {"S0": 1.8, "S1": 0.6, "S2": 1.0, "S3": 1.2, "S4": 0.4}
    a["wp"] = [w * scale[s] for w, s in zip(a["wb"], a["sector"])]
    a["wp"] = a["wp"] / a["wp"].sum()
    effa, Rpa, Rba = brinson_single_period(a)
    check("3 纯配置组合选股+交互 ≈ 0",
          abs(float(effa["selection"].sum())) < 1e-12 and abs(float(effa["interaction"].sum())) < 1e-12,
          f"sel={float(effa['selection'].sum()):.2e} int={float(effa['interaction'].sum()):.2e}")

    # 4) 纯选股：每个行业的组合权重 == 基准权重（wp_ind == wb_ind），但行业内部分布不同
    b = d0.copy()
    rng = np.random.default_rng(3)
    u = rng.random(len(b)) + 0.05
    ind_wb = b.groupby("sector")["wb"].transform("sum").to_numpy()
    sec_u = pd.Series(u).groupby(b["sector"].to_numpy()).transform("sum").to_numpy()
    b["wp"] = ind_wb * u / sec_u
    b["wp"] = b["wp"] / b["wp"].sum()
    effb, Rpb, Rbb = brinson_single_period(b)
    check("4 行业权重相同 → 配置/交互 ≈ 0 且选股 ≠ 0（纯选股）",
          abs(float(effb["allocation"].sum())) < 1e-12
          and abs(float(effb["interaction"].sum())) < 1e-12
          and abs(float(effb["selection"].sum())) > 1e-9,
          f"alloc={float(effb['allocation'].sum()):.2e} int={float(effb['interaction'].sum()):.2e} "
          f"sel={float(effb['selection'].sum()):.2e}")

    # 5) Carino 链接恒等式（多期）
    res = brinson_multi_period(p)
    check("5 Carino 多期链接恒等式",
          abs(res["residual"]) <= res["tolerance"] + 1e-18,
          f"res={res['residual']:.2e} 主动={res['Rp_total'] - res['Rb_total']:.6f}")

    # 6) 链接后行业合计 ≡ 区间主动收益（逐项加总一致）
    check("6 链接后面板合计 == Σ行业合计",
          abs(float(res["linked"]["total"].sum()) - (res["Rp_total"] - res["Rb_total"]))
          <= res["tolerance"] + 1e-18)

    # 7) kappa 极限：a == b → 1/(1+a)
    check("7 kappa(a,a) 极限 = 1/(1+a)", abs(kappa(0.03, 0.03) - 1.0 / 1.03) < 1e-15)

    # 8) 零权重行业不产生 NaN
    c = d0.copy()
    c.loc[c["sector"] == "S0", "wp"] = 0.0
    c["wp"] = c["wp"] / c["wp"].sum()
    effc, _Rp, _Rb = brinson_single_period(c)
    check("8 零权重行业无 NaN", not effc[EFFECT_COLS].isna().any().any()
          and not np.isnan(float(effc["total"].sum())))

    # 9) 权重守卫：加总不为 1 → 报错
    bad = d0.copy()
    bad["wp"] = bad["wp"] * 0.9
    try:
        validate_panel(bad, DEFAULT_WEIGHT_SUM_TOL, DEFAULT_MAX_ABS_RETURN)
        check("9 权重加总守卫（应报错）", False)
    except AssertionError as ex:
        check("9 权重加总守卫（应报错）", "加总偏离" in str(ex))

    # 10) 重复主键守卫
    dup = pd.concat([d0, d0.iloc[[0]]], ignore_index=True)
    try:
        validate_panel(dup, DEFAULT_WEIGHT_SUM_TOL, DEFAULT_MAX_ABS_RETURN)
        check("10 重复主键守卫（应报错）", False)
    except AssertionError as ex:
        check("10 重复主键守卫（应报错）", "重复" in str(ex))

    # 11) 收益合理性告警
    w = d0.copy()
    w.loc[w.index[0], "ret"] = 0.55
    warns, _chk = validate_panel(w, DEFAULT_WEIGHT_SUM_TOL, DEFAULT_MAX_ABS_RETURN)
    check("11 |收益|>21% 触发告警", len(warns) == 1, warns[:1])

    # 12) 单期恒等式在极端单行业配置下仍成立（解析解：配置 = wp−wb 倍的行业超额）
    x = d0.copy()
    x["wp"] = 0.0
    x.loc[x["sector"] == "S0", "wp"] = x.loc[x["sector"] == "S0", "wb"] / \
        x.loc[x["sector"] == "S0", "wb"].sum()
    effx, Rpx, Rbx = brinson_single_period(x)
    check("12 单行业极端配置恒等式", abs(float(effx["total"].sum()) - (Rpx - Rbx)) < 1e-12)

    # 13) 行业缺失 → fallback 桶，且加权仍为 1（build_long_panel 的 fallback 路径）
    sec = pd.DataFrame({"a": ["S0", None], "b": ["S1", ""]},
                       index=["2024-01-01", "2024-01-02"])
    wp2 = pd.DataFrame({"a": [0.5, 0.3], "b": [0.5, 0.7]}, index=sec.index)
    ret2 = pd.DataFrame({"a": [0.01, 0.02], "b": [0.0, -0.01]}, index=sec.index)
    long2, lm = build_long_panel(wp2, wp2.copy(), ret2, sec, fallback="未分类")
    check("13 行业缺失 → fallback 且权重守恒",
          set(long2["sector"]) == {"S0", "S1", "未分类"} and lm["n_rows"] == 4,
          f"sectors={sorted(set(long2['sector']))} rows={lm['n_rows']}")

    if verbose:
        print(f"\n自检：{len(ok)}/{len(ok) + len(fails)} 通过" + (f"；FAIL={fails}" if fails else ""))
    return 0 if not fails else 1


# ══════════════════════════════════════════════════════════════════
# 6. CLI
# ══════════════════════════════════════════════════════════════════
def _score_from_tokens(panel: dict, tokens: list) -> pd.DataFrame:
    """工厂公式 token → 打分矩阵（复用工厂 features/vm，口径与工厂链完全一致）。"""
    from factors.factory.features import build_features
    from factors.factory.vm import execute
    feats, failed = build_features(panel, None)
    if failed:
        print(f"[warn] {len(failed)} 个特征不可用：{sorted(failed)[:8]}", file=sys.stderr)
    r = execute(list(tokens), feats, feats)
    if not r.get("ok"):
        raise ValueError(f"token 求值失败（{r.get('kind')}）：{r.get('error')}")
    return r["matrix"]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="组合绩效归因（Brinson-Fachler + Carino）")
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--strategy", default="turn_low20",
                     help="池内锚点因子作打分（turn_low20/turn_low60/reversal20/lowvol20/amihud20/turn_std20）")
    src.add_argument("--tokens", default="", help='工厂公式 token（JSON 数组），如 \'["ret5","ZSCORE","ret60","ZSCORE","SUB"]\'')
    src.add_argument("--portfolio", default="", help="实盘持仓 json（logs/portfolio_*.json）")
    ap.add_argument("--score-file", default="", help="外部打分矩阵 parquet/csv（index=日期, columns=代码）")
    ap.add_argument("--benchmark", default="", help="universe（默认）| held_union")
    ap.add_argument("--topn", type=int, default=0)
    ap.add_argument("--rebalance", type=int, default=0)
    ap.add_argument("--stocks", type=int, default=0)
    ap.add_argument("--start", default="")
    ap.add_argument("--industry-level", default="", choices=("", "l1", "l2", "industry"))
    ap.add_argument("--industry-by", default="", choices=("", "start", "update"))
    ap.add_argument("--label", default="")
    ap.add_argument("--config", default="")
    ap.add_argument("--out", default="")
    ap.add_argument("--no-write", action="store_true", help="只打印，不落盘")
    ap.add_argument("--audit-return-defs", action="store_true",
                    help="口径审计：两版日收益定义（pct_change vs close/preclose−1）在组合层差多少天")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args(argv)

    if a.selftest:
        return run_selftest()

    if a.audit_return_defs:
        from factors.factory.panel import build_anchors, load_panel
        pnl = load_panel(stocks=int(a.stocks or 300))
        sc = build_anchors(pnl)["turn_low20"]
        r = audit_return_definitions(pnl, sc, int(a.topn or 20), int(a.rebalance or 20))
        print(json.dumps(r, ensure_ascii=False, indent=1))
        return 0 if not r.get("err") else 2

    cfg, cfg_err = load_config(a.config or None)
    if cfg_err:
        print(f"[warn] {cfg_err}", file=sys.stderr)
    d = cfg["defaults"]
    benchmark = a.benchmark or d["benchmark"]
    topn = a.topn or int(d["topn"])
    rebalance = a.rebalance or int(d["rebalance"])
    stocks = a.stocks or int(d["stocks"])
    start = a.start or str(d["start"])
    level = a.industry_level or str(d["industry_level"])
    by = a.industry_by or str(d["industry_by"])

    label = a.label
    entry: dict = {}
    if a.portfolio:
        wp, meta = portfolio_weights_from_json(a.portfolio)
        meta["label"] = f"实盘持仓 {Path(a.portfolio).name}"
        entry = {"portfolio": str(a.portfolio)}
        rep = run_attribution(wp=wp, benchmark=benchmark, start=start, level=level, by=by,
                              stocks=stocks, cfg=cfg, label=label or meta["label"],
                              weights_meta=meta)
    else:
        from factors.factory.panel import build_anchors, load_panel
        panel = load_panel(stocks=stocks)
        if a.tokens:
            tokens = json.loads(a.tokens)
            score = _score_from_tokens(panel, tokens)
            label = label or "工厂候选 " + "|".join(map(str, tokens))
            entry = {"tokens": a.tokens}
        elif a.score_file:
            f = Path(a.score_file)
            score = (pd.read_parquet(f) if f.suffix == ".parquet"
                     else pd.read_csv(f, index_col=0))
            score.index = score.index.astype(str)
            label = label or f"外部打分 {f.name}"
            entry = {"score_file": str(f)}
        else:
            anchors = build_anchors(panel)
            if a.strategy not in anchors:
                raise SystemExit(f"--strategy 需为 {sorted(anchors)} 之一")
            score = anchors[a.strategy]
            label = label or f"锚点组合 {a.strategy}"
            entry = {"strategy": a.strategy}
        rep = run_attribution(score=score, panel=panel, benchmark=benchmark, topn=topn,
                              rebalance=rebalance, stocks=stocks, start=start, level=level,
                              by=by, cfg=cfg, label=label)
    rep["params"]["entry"] = entry

    print(render_text(rep))
    if not a.no_write:
        out_dir = Path(a.out) if a.out else (BASE / str(cfg["output"]["dir"]))
        out_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        jp = out_dir / f"attribution_{ts}.json"
        mp = out_dir / f"研究_组合归因_{ts}.md"
        jp.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
        mp.write_text(render_md(rep), encoding="utf-8")
        print(f"\n[归档] {jp}\n[报告] {mp}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
