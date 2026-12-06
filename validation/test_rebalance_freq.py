# -*- coding: utf-8 -*-
"""调仓频率敏感性测试（反转+低波，含成本）"""
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent   # 项目根（不再依赖 CWD，BRIEF2 §4）
sys.path.insert(0, str(BASE))

import numpy as np
import pandas as pd
import sqlite3

from backtest.bt_engine import BtEngine
from factors.factor_engine import FACTOR_FUNCS
from data.cache import CACHE_DIR

eng = BtEngine(topn=10)
con = sqlite3.connect(str(CACHE_DIR / "bars.db"))
codes = [r[0] for r in con.execute("SELECT DISTINCT code FROM daily_bar")][:200]
con.close()
closes = eng.load_panel(codes)
# ★2026-10-06 T+1 开盘口径：建仓首日按**次日开盘**成交 ⇒ 需要 open 面板（与 bt_engine/bt_runner 同源）。
#   `load_opens` 不做 ffill：缺 bar 日的 open 保持 NaN ⇒ 该只首日记 0（不回退前视口径）。
opens = eng.load_opens(list(closes.columns))
if opens is not None:
    opens = opens.reindex(index=closes.index, columns=closes.columns)
print(f"面板: {closes.shape[0]} 天 x {closes.shape[1]} 只")
_n_open = 0 if opens is None else int(opens.isna().sum().sum())
print(f"执行价口径: T+1 open（建仓首日 close[entry]/open[entry]-1）；"
      f"open 面板={'已装载' if opens is not None else '**不可得**'}，缺口 {_n_open} 格"
      + ("（缺口格该只首日记 0，不回退前视口径）" if _n_open else ""))


def _span_years(idx) -> float:
    """区间年数（★2026-10-06 修既有缺陷）：按**实际交易日数** / 252。

    旧写法 `annual = (1+total)**(252/len(ret)) - 1` 把**面板行数**当年数，而
    `eng.load_panel()` 取的是**全部 code 的日期交集** ⇒ 本脚本面板只有 **760 行**，
    却跨越 2020-11-16~2025-06-30（**实际 1,120 个交易日 / 4.44 年**）——
    等于把缺行的日子当成 0 收益 ⇒ 年化被系统性放大（4.44/3.02 = **1.47×**）。
    年数取**交易日历**（`data/cache/sector.db::trading_calendar`，`is_trading_day=1`，唯一权威源）；
    日历不可用 ⇒ 退回行数并**打印标注**（不静默换口径）。
    """
    n_rows = max(len(idx), 1)
    try:
        a = str(idx[0])[:10].replace("-", "")
        b = str(idx[-1])[:10].replace("-", "")
        con = sqlite3.connect(f"file:{CACHE_DIR / 'sector.db'}?mode=ro", uri=True)
        n = con.execute("SELECT COUNT(*) FROM trading_calendar WHERE is_trading_day=1 "
                        "AND date>=? AND date<=?", (a, b)).fetchone()[0]
        con.close()
        if n and n >= n_rows:
            return n / 252.0
    except Exception as e:                                            # noqa: BLE001
        print(f"!! 交易日历不可用（{type(e).__name__}: {e}）→ 年化退回按面板行数（口径已标注）")
    return n_rows / 252.0


SPAN_YEARS = _span_years(closes.index)
print(f"年化基数: 面板 {len(closes)} 行，区间实际交易日 {SPAN_YEARS * 252:.0f} 天 "
      f"= **{SPAN_YEARS:.3f} 年**（旧写法按 {len(closes) / 252:.3f} 年 ⇒ 年化被放大 "
      f"{SPAN_YEARS / (len(closes) / 252):.2f}x）")


def backtest_interval(closes, direction, interval_months=1, cost=0.00026 + 0.0005 + 0.001):
    panels = {}
    for name, sign in direction.items():
        if sign == 0 or name not in FACTOR_FUNCS:
            continue
        raw = closes.apply(lambda c: FACTOR_FUNCS[name](c.astype(float)), axis=0)
        panels[name] = raw * sign
    score = pd.DataFrame(0.0, index=closes.index, columns=closes.columns)
    for name, p in panels.items():
        score = score + p.rank(axis=1, pct=True)
    score = score / len(panels)

    ym = closes.index.astype(str).str[:7]
    months = sorted(ym.unique())
    rebalance_months = months[::interval_months]
    month_ends = pd.Series(closes.index).groupby(ym).max()
    sel_ends = [month_ends[m] for m in rebalance_months if m in month_ends.index]
    sel_ends = [d for d in sel_ends if "2020-01-01" <= d <= "2025-12-31"]

    ret = pd.Series(0.0, index=closes.index)
    cost_total = 0.0
    for i, me in enumerate(sel_ends):
        pos = closes.index.get_loc(me)
        if pos < 120:
            continue
        scores = score.iloc[pos].dropna()
        if len(scores) < 10:
            continue
        picks = scores.nlargest(10).index
        nxt = sel_ends[i + 1] if i + 1 < len(sel_ends) else "2025-12-31"
        nxt_pos = closes.index.get_loc(nxt) if nxt in closes.index else len(closes) - 1
        seg = closes.iloc[pos + 1:nxt_pos + 1].pct_change().fillna(0)
        # ★R8 off-by-one 修复：pct_change 使区间首日收益恒为 0（丢 pos→pos+1）→ 显式补回首日
        if len(seg) and pos + 1 < len(closes):
            # ★2026-10-06 T+1 开盘口径（与 backtest/bt_runner.py::_holds_to_returns:300-310 同）：
            #   建仓首日（= 信号日次一交易日 pos+1）收益 = close[pos+1]/open[pos+1]-1；
            #   旧写法 close[pos+1]/close[pos]-1 等价"用信号日收盘价成交" ⇒ 前视。
            #   open 缺失/≤0 ⇒ 该只记 0（与 bt_engine._entry_day_returns 的兜底逐字同口径）。
            entry = closes.iloc[pos + 1] / closes.iloc[pos] - 1
            if opens is not None:
                o = opens.iloc[pos + 1]
                ok = o.notna() & (o > 0)
                entry = (closes.iloc[pos + 1] / o - 1).where(ok, 0.0)
            seg.iloc[0] = entry.fillna(0).values
        if len(seg) == 0:
            continue
        ret.loc[seg.index] = seg[picks].mean(axis=1)
        cost_total += cost * 2

    ret_net = ret - cost_total / max(len(ret), 1)
    eq = (1 + ret_net).cumprod()
    total = eq.iloc[-1] - 1
    # ★2026-10-06：按**实际交易日数年化**（旧写法 `252/len(ret_net)` 把 760 行面板当成 760 个连续
    #   交易日 = 3.02 年，而区间实际 4.44 年 ⇒ 年化被放大 1.47×）。见 `_span_years`。
    annual = (1 + total) ** (1 / SPAN_YEARS) - 1 if SPAN_YEARS > 0 else 0.0
    dd = ((eq - eq.cummax()) / eq.cummax()).min()
    sh = ret_net.mean() / ret_net.std() * np.sqrt(252) if ret_net.std() > 0 else 0
    return total, annual, dd, sh, cost_total


print()
print("=" * 58)
print("调仓频率敏感性测试（反转+低波, 含成本, 200只/2020-2025）")
print("=" * 58)
print(f"{'调仓频率':<10s} {'年化':>7s} {'回撤':>7s} {'夏普':>6s} {'总成本':>8s}")
print("-" * 58)
direction = {"rps_120": -1, "lowvol_60": -1, "mom_20": -1}
for label, interval in [("月度", 1), ("双月", 2), ("季度", 3), ("半年", 6), ("年度", 12)]:
    t, a, dd, sh, c = backtest_interval(closes, direction, interval)
    print(f"{label:<10s} {a:>7.1%} {dd:>7.1%} {sh:>6.2f} {c:>8.1%}")
