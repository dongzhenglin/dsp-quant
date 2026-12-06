# -*- coding: utf-8 -*-
"""市值分池 × 分类策略验证（M5 阶段，CS-03 + 华泰/中信建投 2025 实证）
假设：右侧突破策略（动量正用）仅在大盘池有效（CS-03 华福）；
     小盘 right 股票动量仍反向 → 降级用反转/防守。

对照：
  A. 统一反转+低波（基线）
  B. 分类无分池（v2.9 现状）
  C. 分类 + 市值分池（right 池仅大盘股用动量正用；小盘 right 并入 left 反转池）
"""
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import warnings
warnings.filterwarnings("ignore")

import numpy as np
import pandas as pd
import sqlite3

from data.cache import DailyCache, CACHE_DIR
from factors.factor_engine import FACTOR_FUNCS
from strategy.stock_state import classify_series
from strategy.breakout_confirm import breakout_filter, turnover_crowded_series
# ★2026-10-06 收敛（数据边界第 38 条）：删除静态快照 `circ_mv_map.csv`
#   （本机不存在/全仓无生产者/会过期）⇒ 市值档统一走 `strategy/mv_source.py`（hist_mv.db PIT 月度）。
from strategy import mv_source

START, END = "2020-01-01", "2025-12-31"
COST = 0.00026 + 0.0005 + 0.001
HARD_STOP = -0.07
HIGH_DD = -0.08
TOP_N = 10


# ★2026-10-06「成本价专批」：`bp`/`hi` 由**信号日收盘**改为**建仓日(T+1)开盘** —— 与成交价**同源**。
#   成交价 = 建仓日首日收益用的同一价（`close[entry]/open[entry]-1`）；open 缺失/≤0 ⇒ 回退**建仓日收盘**
#   （= 首日收益记 0，与 `backtest/bt_runner.py::_holds_to_returns:300-310` /
#   `bt_engine._entry_day_returns` 同一条兜底）；无次一交易日 ⇒ 回退原值（信号日收盘）。
#   ★**只改价格来源**：止损阈值/判据/持仓期数/成本/过滤一行未动。缺口计数见 `_bp_report()`。
_BP_STAT = {"open": 0, "close_fb": 0, "no_entry": 0}


def _bp_t1(d, dates, pos, fallback):
    """建仓成本价 = **建仓日（信号日次一交易日）开盘**；兜底顺序：open → 建仓日收盘（记 0）→ 原值。"""
    if pos + 1 >= len(dates):
        _BP_STAT["no_entry"] += 1
        return float(fallback)
    nd = dates[pos + 1]
    try:
        if nd in d.index:
            o = d.loc[nd, "open"] if "open" in d.columns else np.nan
            if o == o and o > 0:
                _BP_STAT["open"] += 1
                return float(o)
            c = d.loc[nd, "close"]
            if c == c and c > 0:
                _BP_STAT["close_fb"] += 1
                return float(c)
    except Exception:
        pass
    _BP_STAT["no_entry"] += 1
    return float(fallback)


def _bp_report():
    """口径收尾打印（★open 缺失必须计数可见，不静默）。"""
    s = _BP_STAT
    n = s["open"] + s["close_fb"] + s["no_entry"]
    print(f"[成本价口径 bp/hi] 建仓 {n} 次 = 建仓日(T+1)**开盘**价；open 有效 {s['open']}；"
          f"★open 缺失⇒回退建仓日收盘并记 0 {s['close_fb']}（{s['close_fb'] / max(n, 1):.2%}）；"
          f"无建仓日⇒回退信号日收盘 {s['no_entry']}")

def load(limit=200):
    cache = DailyCache()
    con = sqlite3.connect(str(cache.db_path))
    codes = [r[0] for r in con.execute(
        "SELECT DISTINCT code FROM daily_bar WHERE code NOT LIKE 'sh.%' AND code NOT LIKE 'sz.%'")][:limit]
    con.close()
    panel = {}
    for code in codes:
        df = cache.get_daily(code, start=START, end=END, adjust="qfq")
        if df is None or len(df) < 1200:
            continue
        panel[code] = df.set_index("date").sort_index()
    closes = pd.DataFrame({c: d["close"] for c, d in panel.items()}).ffill()
    return panel, closes


def load_mv_map():
    """市值映射 {code6 → 亿元}（★2026-10-06 收敛：权威源 hist_mv.db PIT 月度；原读静态 CSV）。

    本脚本只用它做 CS-03 分池 ⇒ 取 as-of **面板起点**的 PIT 月仅作「有市值可用」的证据打印；
    真正的分池在 `run_classified` 内**逐调仓日**取 PIT（`_mv_pit`）。
    """
    month, raw = mv_source.load_asof(START)
    if not raw:
        print(f"!! 数据缺口：{mv_source.MV_DB.name} 无 {START[:7]} 之前的月份 → 市值分池本次**不生效**"
              f"（不静默等价于'不过滤'；市值分池相关结论本次不可用）")
        return None
    m6 = {str(k).split(".")[0]: v for k, v in raw.items()}
    print(f"市值映射 = {mv_source.MV_DB.name}::hist_mv 月 {month}（PIT < {START[:7]}），"
          f"{len(m6)} 只，单位亿元")
    return m6


def build_scores(closes, direction):
    panels = {}
    for name, sign in direction.items():
        if sign == 0 or name not in FACTOR_FUNCS:
            continue
        raw = closes.apply(lambda c: FACTOR_FUNCS[name](c.astype(float)), axis=0)
        panels[name] = raw * sign
    score = pd.DataFrame(0.0, index=closes.index, columns=closes.columns)
    for name, p in panels.items():
        score = score + p.rank(axis=1, pct=True)
    return score / max(len(panels), 1)


def rebalance_dates(closes_idx):
    ym = closes_idx.astype(str).str[:7]
    months = sorted(ym.unique())
    rb = months[::3]
    month_ends = pd.Series(closes_idx).groupby(ym).max()
    dates = [month_ends[m] for m in rb if m in month_ends.index]
    return [d for d in dates if START <= str(d) <= END]


def run_classified(panel, closes, use_mv_pool=False, mv_map=None, use_breakout_confirm=False):
    """分类策略。use_mv_pool=True 时：right 池仅大盘股用动量正用，小盘 right 并入 left 反转。
    use_breakout_confirm=True 时：right 池要求突破确认（放量非拥挤，CS-25/26）。

    CS-03 市值分池（★2026-10-06 PIT 收敛）：`mv_map` 显式传入 = 静态快照兼容口（不推荐）；
      缺省（None）= **逐调仓日**取该日之前最近完整月的 hist_mv.db 月度市值（PIT，逐月缓存）。
    """
    def_score = build_scores(closes, {"rps_120": -1, "lowvol_60": -1})
    atk_score = build_scores(closes, {"near_high_250": 1, "mom_120": 1})
    def_neutral_score = build_scores(closes, {"lowvol_60": -1})

    states_all = {code: classify_series(d["close"]) for code, d in panel.items()}

    # 预计算突破确认/拥挤度（每只股票每日）
    brk_all = None
    if use_breakout_confirm:
        brk_all = {code: breakout_filter(d) for code, d in panel.items()}

    # 市值分池：中位数为界（★PIT 逐调仓日取数，见下方 _mv_pit）
    mv_static_median = None
    if use_mv_pool and mv_map:
        _sv = [mv_map.get(c.split(".")[0], np.nan) for c in panel]
        _sv = [v for v in _sv if v == v]
        mv_static_median = float(np.median(_sv)) if _sv else None
        print(f"[test_mv_pool_classified] 市值档 = **显式静态快照**口径（mv_median={mv_static_median} 亿）"
              f"—— 不推荐；推荐缺省 None 走逐调仓日 PIT")
    _mv_cache, mv_log, n_demote = {}, [], 0

    def _mv_pit(day):
        """调仓日 → (PIT 月, {code6: 亿元}, 面板中位数)——取数实现见 strategy/mv_source.asof_panel。"""
        key = str(day)[:10]
        if key not in _mv_cache:
            _mv_cache[key] = mv_source.asof_panel(key, panel)
        return _mv_cache[key]

    rdates = rebalance_dates(closes.index)
    dates = closes.index
    n = len(dates)

    left_hold, right_hold, neutral_hold = {}, {}, {}
    w_left, w_right, w_neutral = 0.0, 0.0, 0.0
    cost = 0.0
    daily = []
    new_bought = set()   # ★T+1 开盘口径：上一交易日调仓**新建仓**的标的（仅次日按 open 计首日收益）

    for di in range(1, n):
        day, prev = dates[di], dates[di - 1]
        day_ret = 0.0
        rets = []
        for hold in (left_hold, right_hold, neutral_hold):
            for code in hold:
                d = panel[code]
                if prev in d.index and day in d.index:
                    # ★2026-10-06 T+1 开盘口径（与 backtest/bt_runner.py::_holds_to_returns:300-310 同）：
                    #   调仓日**次日**的首日收益 = close[day]/open[day]-1；旧写法 close[day]/close[prev]-1
                    #   等价于"用信号日收盘价成交" ⇒ 前视。open 缺失/≤0 ⇒ 记 0（= close/close-1，不回退前视）。
                    px0 = d.loc[prev, "close"]
                    if code in new_bought:
                        _o = d.loc[day, "open"] if "open" in d.columns else np.nan
                        px0 = _o if (_o == _o and _o > 0) else d.loc[day, "close"]
                    rets.append(d.loc[day, "close"] / px0 - 1)
        if rets:
            day_ret = np.mean(rets)
        new_bought = set()
        daily.append((w_left + w_right + w_neutral) * day_ret)

        if right_hold:
            to_sell = []
            for code, (bp, hi, bd) in right_hold.items():
                d = panel[code]
                if day not in d.index:
                    continue
                cur = d.loc[day, "close"]
                if pd.isna(cur):
                    continue
                hi2 = max(hi, cur)
                right_hold[code] = (bp, hi2, bd)
                if cur / bp - 1 <= HARD_STOP or cur / hi2 - 1 <= HIGH_DD:
                    to_sell.append(code)
            if to_sell:
                sell_w = len(to_sell) / TOP_N * w_right
                w_right -= sell_w
                cost += COST * sell_w
                for code in to_sell:
                    del right_hold[code]

        if day in rdates and di > 252:
            pos = closes.index.get_loc(day)
            st_day = {code: st.iloc[pos] for code, st in states_all.items() if pos < len(st)}
            left_codes = [c for c, s in st_day.items() if s == "left"]
            right_codes = [c for c, s in st_day.items() if s == "right"]
            neutral_codes = [c for c, s in st_day.items() if s == "neutral"]

            # 市值分池：小盘 right 降级到 left 反转池（★PIT：按**当期可见**市值分档）
            if use_mv_pool:
                if mv_static_median is not None:
                    _mm, _mvmap, mv_median = "静态快照(兼容口)", mv_map, mv_static_median
                else:
                    _mm, _mvmap, mv_median = _mv_pit(day)
                if mv_median is not None:
                    small_right = [c for c in right_codes
                                   if _mvmap.get(c.split(".")[0], np.nan) < mv_median]
                    if small_right:
                        right_codes = [c for c in right_codes if c not in small_right]
                        left_codes = left_codes + small_right
                    n_demote += len(small_right)
                    mv_log.append((str(day)[:10], _mm, mv_median, len(small_right)))

            # 突破确认：right 池仅保留当日放量确认且非拥挤的股票（CS-25/26）
            if use_breakout_confirm and right_codes:
                right_codes = [c for c in right_codes
                               if c in brk_all and pos < len(brk_all[c]) and brk_all[c].iloc[pos]]

            pools = [("left", left_codes), ("right", right_codes), ("neutral", neutral_codes)]
            sizes = {k: max(len(v), 1) for k, v in pools}
            total = sum(sizes.values())
            ws = {k: v / total for k, v in sizes.items()}
            for k in ws:
                ws[k] = max(ws[k], 0.10)
            wsum = sum(ws.values())
            w_left, w_right, w_neutral = ws["left"] / wsum, ws["right"] / wsum, ws["neutral"] / wsum

            def _pick(score_col, codes, w, k_cap):
                hold = {}
                if not codes or w <= 0:
                    return hold
                sc = score_col[codes].dropna()
                if len(sc) >= 1:
                    k = max(1, min(k_cap, len(sc)))
                    for c in sc.nlargest(k).index:
                        if day in panel[c].index:
                            px = panel[c].loc[day, "close"]
                            if not pd.isna(px):
                                # ★成本价 = 建仓日(T+1)开盘（与首日收益同一价）
                                _p = _bp_t1(panel[c], closes.index, pos, px)
                                hold[c] = (float(_p), float(_p), str(day))
                return hold

            left_hold = _pick(def_score.iloc[pos], left_codes, w_left, 6)
            right_hold = _pick(atk_score.iloc[pos], right_codes, w_right, 4)
            neutral_hold = _pick(def_neutral_score.iloc[pos], neutral_codes, w_neutral, 4)
            # 成本按换手摊入（费率口径）：三池权重合计 100% 全额换仓（与第 125 行收益权重同口径），不乘持仓只数
            cost += COST * (w_left + w_right + w_neutral)
            new_bought = set(left_hold) | set(right_hold) | set(neutral_hold)  # ★本日新建仓 ⇒ 次日 T+1 开盘

    ret = pd.Series(daily, index=dates[1:]) - cost / max(n - 1, 1)
    # ★CS-03 口径披露（不静默）
    if use_mv_pool:
        if mv_log:
            print(f"[test_mv_pool_classified] 市值档 CS-03 **生效**（口径="
                  f"{'static_snapshot' if mv_static_median is not None else 'pit_monthly'}，"
                  f"源={mv_source.MV_DB.name}）：调仓日 {len(mv_log)} 个（PIT 月 "
                  f"{mv_log[0][1]}~{mv_log[-1][1]}）/ right→left 降级累计 **{n_demote}** 只")
        else:
            print("[test_mv_pool_classified] 市值档 CS-03 **未生效**：无可用市值月份")
    return ret


def run_unified(panel, closes):
    def_score = build_scores(closes, {"rps_120": -1, "lowvol_60": -1})
    rdates = rebalance_dates(closes.index)
    dates = closes.index
    n = len(dates)
    cash_w = 1.0
    holdings = {}
    cost = 0.0
    daily = []
    new_bought = set()   # ★T+1 开盘口径：上一交易日调仓**新建仓**的标的（仅次日按 open 计首日收益）
    for di in range(1, n):
        day, prev = dates[di], dates[di - 1]
        day_ret = 0.0
        if holdings:
            rets = []
            for code in holdings:
                d = panel[code]
                if prev in d.index and day in d.index:
                    # ★2026-10-06 T+1 开盘口径（与 backtest/bt_runner.py::_holds_to_returns:300-310 同）：
                    #   调仓日**次日**的首日收益 = close[day]/open[day]-1；旧写法 close[day]/close[prev]-1
                    #   等价于"用信号日收盘价成交" ⇒ 前视。open 缺失/≤0 ⇒ 记 0（= close/close-1，不回退前视）。
                    px0 = d.loc[prev, "close"]
                    if code in new_bought:
                        _o = d.loc[day, "open"] if "open" in d.columns else np.nan
                        px0 = _o if (_o == _o and _o > 0) else d.loc[day, "close"]
                    rets.append(d.loc[day, "close"] / px0 - 1)
            if rets:
                day_ret = np.mean(rets)
        new_bought = set()
        daily.append((1 - cash_w) * day_ret)
        if day in rdates and di > 252:
            pos = closes.index.get_loc(day)
            sc = def_score.iloc[pos].dropna()
            if len(sc) >= TOP_N:
                picks = sc.nlargest(TOP_N).index
                holdings = {c: (_bp_t1(panel[c], closes.index, pos, panel[c].loc[day, "close"]),) * 2
                            for c in picks if day in panel[c].index}
                cash_w = 0.0
                # 成本按换手摊入（费率口径）：一期全额换仓 = 100% 权重 × COST
                cost += COST * 1.0
                new_bought = set(holdings)   # ★本日新建仓 ⇒ 次日按 T+1 开盘计首日收益
    ret = pd.Series(daily, index=dates[1:]) - cost / max(n - 1, 1)
    return ret


def metrics(ret):
    eq = (1 + ret).cumprod()
    tot = eq.iloc[-1] - 1
    ann = (1 + tot) ** (252 / max(len(ret), 1)) - 1
    dd = ((eq - eq.cummax()) / eq.cummax()).min()
    sh = ret.mean() / ret.std() * np.sqrt(252) if ret.std() > 0 else 0
    return ann, dd, sh


def main():
    print("加载数据...")
    panel, closes = load()
    # ★2026-10-06：load_mv_map() 只作「权威源可用」证据打印（CS-03 分池已改为逐调仓日 PIT）
    mv_map = load_mv_map()
    print(f"面板: {closes.shape[0]} 天 × {closes.shape[1]} 只 | 市值映射: "
          f"{'OK' if mv_map else '无'} | CS-03 市值档 = PIT 逐调仓日（hist_mv.db）")

    print("\n" + "=" * 60)
    print("市值分池 × 分类策略验证（2020-2025 / 含成本 / 季度）")
    print("=" * 60)
    print(f"{'策略':<30s} {'年化':>8s} {'回撤':>8s} {'夏普':>7s}")
    print("-" * 60)

    r_unified = run_unified(panel, closes)
    r_cls = run_classified(panel, closes, use_mv_pool=False)
    # ★CS-03：不传 mv_map ⇒ 逐调仓日 PIT（传 mv_map 会退化为静态快照兼容口径）
    r_cls_mv = run_classified(panel, closes, use_mv_pool=True)
    r_cls_mv_brk = run_classified(panel, closes, use_mv_pool=True, use_breakout_confirm=True)
    for name, r in [("A 统一反转+低波", r_unified),
                    ("B 分类(无分池)", r_cls),
                    ("C 分类+市值分池", r_cls_mv),
                    ("D C+突破确认+拥挤过滤", r_cls_mv_brk)]:
        ann, dd, sh = metrics(r)
        print(f"{name:<30s} {ann:>8.1%} {dd:>8.1%} {sh:>7.2f}")
    _bp_report()          # ★成本价口径收尾打印（open 缺失计数可见）


if __name__ == "__main__":
    main()
