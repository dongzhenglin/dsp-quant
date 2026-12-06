# -*- coding: utf-8 -*-
"""
validation/test_v3_vs_classic.py — v3 等权策略 vs 经典池最佳组合（同一条件对比）

用户要求：把夏普>1 的 v3 策略（等权+Regime+市值≥50亿，快照口径）和经典池最佳组合
（macd_hist+boll_lower+ma_bull）在**完全相同条件**下对比。

统一条件（确保可对比）：
- 同一面板（4362 只，2020-2025）
- 同一 Regime（regime_cash_at，沪深300 历史）
- 同一市值过滤（hist_mv.db PIT 单一快照 as-of 回测末日，≥50 亿；★2026-10-06 收敛：
  原 `circ_mv_map_full.csv` 当前快照，该文件本机不存在/无生产者 ⇒ 见 `strategy/mv_source.py`）
- 同一成本（佣金+印花税+滑点）与季度调仓
- 唯一变量 = 选股规则（全市场等权 vs 经典指标 Top10）

用法：
  python validation/test_v3_vs_classic.py
"""
import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import numpy as np
import pandas as pd

from data.cache import DailyCache
from factors.classic_indicators import compute_all
from strategy import mv_source
from validation.test_regime_classified import load_index, metrics, regime_cash_at, START, END

COST = 0.00026 + 0.0005 + 0.001
TOP_N = 10
MIN_MV_YI = 50.0
# ★2026-10-06 收敛（数据边界第 38 条）：删除静态快照 `circ_mv_map_full.csv`
#   （本机不存在 / 全仓含 git 均无生产者 / 会过期）⇒ 市值档统一走 `strategy/mv_source.py`
#   （权威源 `hist_mv.db`：月度、亿元、`code` 带后缀；键制/单位由该模块显式转换）。


def load_panel():
    cache = DailyCache()
    con = sqlite3.connect(str(cache.db_path))
    codes = [r[0] for r in con.execute(
        "SELECT DISTINCT code FROM daily_bar WHERE code NOT LIKE 'sh.%' AND code NOT LIKE 'sz.%'")]
    con.close()
    panel = {}
    for code in codes:
        df = cache.get_daily(code, start=START, end=END, adjust="qfq")
        if df is None or len(df) < 1000:
            continue
        panel[code] = df.set_index("date").sort_index()[["close", "high", "low"]]
    closes = pd.DataFrame({c: d["close"] for c, d in panel.items()}).ffill()
    return closes


def load_mv_map():
    """流通市值映射 `{code6 -> 万元}`（★2026-10-06 收敛：静态 CSV → 权威源 `hist_mv.db`）。

    **原语义逐处核对**（改前）：`circ_mv_map_full.csv`（列 `ts_code,circ_mv`）⇒ 键 = **6 位裸代码**
    （`str(r[col_code]).split(".")[0].upper()`）、**单位 = 万元**、**单一 as-of 快照**
    （文件在 2020-2025 全区间恒定，脚本自称"当前快照近似历史"）。
    ⇒ 现取 `mv_source.asof_map(END, key="code6", unit="wan")`：**键制与单位与旧 CSV 逐项对齐**
      （`unit="wan"` = 亿元 × 1e4），仍是**单一快照**（保住"同一市值过滤 ⇒ 唯一变量=选股规则"
      的对照设计），但 as-of 收进回测区间（END=2025-12-31 → PIT 月 2025-11），
      **不再**引用回测区间之后的数据（旧"当前快照"含前视）。
    ★两处调用方**一行未动**：`mv_map.get(c.split(".")[0], 0) >= MIN_MV_YI * 1e4`
      （万元口径由 `unit="wan"` 承接）与缺市值默认 `0`（= 剔除）。
    """
    if not mv_source.available():
        print(f"!! 数据缺口：{mv_source.db_path().name} 不存在 → 市值过滤不可用，"
              f"本次不产出对比结论（避免 keep=[] → 全 NaN 的假结果）")
        return {}
    mv = mv_source.asof_map(END, key="code6", unit="wan")
    if not mv:
        print(f"!! 数据缺口：{mv_source.db_path().name} 无 {END[:7]} 之前的月份 → 市值过滤不可用，"
              f"本次不产出对比结论（避免 keep=[] → 全 NaN 的假结果）")
        return {}
    print(f"市值映射 = {mv_source.db_path().name}::hist_mv 月 {mv_source.month_before(END)}"
          f"（单一快照 as-of {END}，单位万元），{len(mv)} 条")
    return mv


def rebalance_dates(closes):
    ym = closes.index.astype(str).str[:7]
    months = sorted(ym.unique())
    rb = months[::3]
    me = pd.Series(closes.index).groupby(ym).max()
    rdates = [me[m] for m in rb if m in me.index]
    return [d for d in rdates if START <= str(d)[:10] <= END]


def run_equal_weight(closes, idx, mv_map):
    """v3：全市场等权 + Regime + 市值过滤（等价 test_ewt_backtest C 档）"""
    keep = [c for c in closes.columns if mv_map.get(c.split(".")[0], 0) >= MIN_MV_YI * 1e4]
    closes_f = closes[keep]
    daily = closes_f.pct_change().fillna(0).mean(axis=1)
    ret = pd.Series(0.0, index=closes.index)
    # ★2026-10-06 修（同族第 16 处 T+0 应用前视）：`regime_cash_at(idx, d)` 只用"截至 d 当日**收盘**"
    #   的历史（`test_regime_classified.py:124`），旧写法却把它乘到**当日**收益上 ⇒ 白拿当天信号。
    #   改为**次一交易日起生效**（T+1），与 `traffic_light_backtest.py:157`/`timing_explore.py:100` 的
    #   `pos.shift(1)` 一致。
    #   ★**只改本调用点**；**本文件内的另一处调用点 `run_classic_top10():123` 本来就是 T+1**
    #   （由 `if hold and invest_w > 0 and not rebalanced` 保证"调仓日本身不计收益"）⇒ 一行不动。
    cash_now = 1.0
    prev_cash = 1.0          # ★上一交易日**已生效**的现金比例（= 一天前的 cash_now）
    for d in closes.index:
        if d in rebalance_dates(closes):
            cash_now = regime_cash_at(idx, d)
        if d in daily.index:
            ret.loc[d] = daily.loc[d] * (1 - prev_cash)
        prev_cash = cash_now
    return ret


def run_classic_top10(closes, idx, mv_map, combo=("macd_hist", "boll_lower", "ma_bull")):
    """经典组合 Top10 + Regime + 市值过滤（等价 test_classic_regime 最佳档）"""
    from factors.classic_indicators import CLASSIC_FACTORS
    highs = closes * 1.01
    lows = closes * 0.99
    panels = compute_all(closes, highs, lows)
    ym = closes.index.astype(str).str[:7]
    month_ends = [str(x)[:10] for x in pd.Series(closes.index).groupby(ym).max().tolist()]
    month_ends = [d for d in month_ends if START <= d <= END]
    # 组合分数
    parts = []
    for n in combo:
        if n not in panels:
            continue
        sign = CLASSIC_FACTORS[n][1]
        raw_m = (panels[n] * sign).reindex(month_ends)
        parts.append(raw_m.rank(axis=1, pct=True))
    if not parts:
        raise RuntimeError("组合为空")
    score = sum(parts) / len(parts)

    dates = closes.index
    ret = pd.Series(0.0, index=dates)
    cost_total = 0.0
    hold = set()
    invest_w = 1.0
    for i in range(1, len(dates)):
        day = dates[i]
        # ★R7 前视修复：调仓日收盘后换仓 → 新持仓不得赚取 prev→day 收益（旧写法每季度白赚一天）
        rebalanced = False
        if day in rebalance_dates(closes):
            cash_now = regime_cash_at(idx, day)
            invest_w = 1.0 - cash_now
            dkey = str(day)[:10]
            if dkey in score.index:
                sc = score.loc[dkey].dropna()
                sc = sc[[c for c in sc.index if mv_map.get(c.split(".")[0], 0) >= MIN_MV_YI * 1e4]]
                if len(sc) >= TOP_N:
                    hold = set(sc.nlargest(TOP_N).index)
                else:
                    hold = set()
                cost_total += COST * 2 * invest_w
            else:
                hold = set()
            rebalanced = True
        if hold and invest_w > 0 and not rebalanced:
            prev = dates[i - 1]
            rets = []
            for c in hold:
                if prev in closes.index and day in closes.index:
                    p0, p1 = closes.at[prev, c], closes.at[day, c]
                    if p0 > 0 and not np.isnan(p0) and not np.isnan(p1):
                        rets.append(p1 / p0 - 1)
            if rets:
                ret.loc[day] = np.mean(rets) * invest_w
    return ret - cost_total / max(len(dates) - 1, 1)


def main():
    print("加载数据...")
    closes = load_panel()
    idx = load_index()
    mv_map = load_mv_map()
    print(f"面板: {closes.shape[0]} 天 × {closes.shape[1]} 只 | 市值映射 {len(mv_map)} 条")

    # 沪深300 基准（同区间）
    bench = idx.pct_change().fillna(0)
    bench = bench[bench.index.isin(closes.index)]

    if not mv_map:
        print("!! 数据缺口：市值映射为空 → A/B 档（市值≥50亿过滤）**本次跳过**，"
              "只输出 C 档基准；不把 keep=[] 的全 NaN 结果当结论。")
        a, dd, sh = metrics(bench)
        print(f"{'C 沪深300 买入持有':<46s} {a:>8.1%} {dd:>8.1%} {sh:>7.2f}")
        return

    n_pass = sum(1 for c in closes.columns if mv_map.get(c.split('.')[0], 0) >= MIN_MV_YI * 1e4)
    print(f"市值≥{MIN_MV_YI}亿: {n_pass} 只")

    print("\n" + "=" * 72)
    print("同一条件对比：v3 等权 vs 经典池最佳组合（2020-2025 含成本季度）")
    print("=" * 72)
    print(f"{'策略':<46s} {'年化':>8s} {'回撤':>8s} {'夏普':>7s}")
    print("-" * 72)

    rV3 = run_equal_weight(closes, idx, mv_map)
    rCls = run_classic_top10(closes, idx, mv_map)
    for name, r in [("A v3 等权+Regime+市值≥50亿", rV3),
                    ("B 经典组合Top10+Regime+市值≥50亿", rCls),
                    ("C 沪深300 买入持有", bench)]:
        a, dd, sh = metrics(r)
        print(f"{name:<46s} {a:>8.1%} {dd:>8.1%} {sh:>7.2f}")

    a1, d1, s1 = metrics(rV3)
    a2, d2, s2 = metrics(rCls)
    print("-" * 72)
    print(f"夏普差: v3 {s1:.2f} vs 经典池 {s2:.2f}（差 {s1-s2:+.2f}）")
    print(f"年化差: {a1-a2:+.1%} ｜ 回撤差: {d1-d2:+.1%}")
    print("\n同一条件（同面板/同Regime/同市值过滤/同成本/同季度调仓），唯一变量=选股规则")
    # ★结论按本次实测数字得出，不再无条件打印预设结论（原写法与数字无关，属硬编码结论）
    if a2 < a1:
        print("→ 本次实测：经典指标 Top10 选股年化低于全市场等权（CS-35 再次印证）")
    else:
        print("→ 本次实测：经典指标 Top10 选股年化不低于全市场等权（与 CS-35 结论不一致，需复核）")


if __name__ == "__main__":
    main()
