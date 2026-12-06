# -*- coding: utf-8 -*-
"""止损线敏感性测试：反转策略下不同硬止损线的表现"""
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import warnings
warnings.filterwarnings("ignore")

import numpy as np
import pandas as pd
import sqlite3

from data.cache import DailyCache
from factors.factor_engine import FACTOR_FUNCS

DIRECTION = {"rps_120": -1, "lowvol_60": -1, "mom_20": -1}
TOP_N = 10
INTERVAL_MONTHS = 3
START, END = "2020-01-01", "2025-12-31"
COST = 0.00026 + 0.0005 + 0.001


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

def main():
    cache = DailyCache()
    con = sqlite3.connect(str(cache.db_path))
    codes = [r[0] for r in con.execute(
        "SELECT DISTINCT code FROM daily_bar WHERE code NOT LIKE 'sh.%' AND code NOT LIKE 'sz.%'")][:200]
    con.close()
    panel = {}
    for code in codes:
        df = cache.get_daily(code, start=START, end=END, adjust="qfq")
        if df is None or len(df) < 1200:
            continue
        panel[code] = df.set_index("date").sort_index()
    closes = pd.DataFrame({c: d["close"] for c, d in panel.items()}).ffill()

    panels = {}
    for name, sign in DIRECTION.items():
        raw = closes.apply(lambda c: FACTOR_FUNCS[name](c.astype(float)), axis=0)
        panels[name] = raw * sign
    score = pd.DataFrame(0.0, index=closes.index, columns=closes.columns)
    for name, p in panels.items():
        score = score + p.rank(axis=1, pct=True)
    score = score / len(panels)

    ym = closes.index.astype(str).str[:7]
    months = sorted(ym.unique())
    rb = months[::INTERVAL_MONTHS]
    month_ends = pd.Series(closes.index).groupby(ym).max()
    rdates = [month_ends[m] for m in rb if m in month_ends.index]
    rdates = [d for d in rdates if START <= str(d) <= END]

    def bt(hard_stop=None):
        n = len(closes)
        dates = closes.index
        cash_w = 1.0
        holdings = {}
        cost = 0.0
        daily = []
        stops = 0
        new_bought = set()   # ★T+1 开盘口径：上一交易日调仓**新建仓**的标的（仅次日按 open 计首日收益）
        for di in range(1, n):
            day, prev = dates[di], dates[di - 1]
            day_ret = 0.0
            if holdings:
                rets = []
                for code in holdings:
                    d = panel[code]
                    if prev in d.index and day in d.index:
                        # ★2026-10-06 T+1 开盘口径（与 bt_runner.py::_holds_to_returns:300-310 同）：
                        #   调仓日**次日**首日收益 = close[day]/open[day]-1；旧写法 close[day]/close[prev]-1
                        #   等价"用信号日收盘价成交" ⇒ 前视。open 缺失/≤0 ⇒ 记 0（不回退前视）。
                        px0 = d.loc[prev, "close"]
                        if code in new_bought:
                            _o = d.loc[day, "open"] if "open" in d.columns else np.nan
                            px0 = _o if (_o == _o and _o > 0) else d.loc[day, "close"]
                        rets.append(d.loc[day, "close"] / px0 - 1)
                if rets:
                    day_ret = np.mean(rets)
            new_bought = set()
            daily.append((1 - cash_w) * day_ret)
            if hard_stop and holdings:
                for code, (bp, hi) in list(holdings.items()):
                    d = panel[code]
                    if day not in d.index:
                        continue
                    cur = d.loc[day, "close"]
                    if pd.isna(cur):
                        continue
                    hi2 = max(hi, cur)
                    holdings[code] = (bp, hi2)
                    if cur / bp - 1 <= hard_stop:
                        del holdings[code]
                        cash_w += 1.0 / TOP_N * (1 - cash_w)
                        cost += COST * (1.0 / TOP_N)
                        stops += 1
            if day in rdates and di > 120:
                pos = closes.index.get_loc(day)
                sc = score.iloc[pos].dropna()
                if len(sc) >= TOP_N:
                    picks = sc.nlargest(TOP_N).index
                    holdings = {c: (_bp_t1(panel[c], closes.index, pos, panel[c].loc[day, "close"]),) * 2
                                for c in picks if day in panel[c].index}
                    cash_w = 0.0
                    # 成本按换手摊入（费率口径）：一期全额换仓 = 100% 权重 × COST（卖出侧同为权重口径）
                    cost += COST * 1.0
                    new_bought = set(holdings)   # ★本日新建仓 ⇒ 次日按 T+1 开盘计首日收益
        ret = pd.Series(daily, index=dates[1:]) - cost / max(n - 1, 1)
        eq = (1 + ret).cumprod()
        tot = eq.iloc[-1] - 1
        ann = (1 + tot) ** (252 / max(n - 1, 1)) - 1
        dd = ((eq - eq.cummax()) / eq.cummax()).min()
        sh = ret.mean() / ret.std() * np.sqrt(252) if ret.std() > 0 else 0
        return ann, dd, sh, stops

    print("=" * 44)
    print("止损线敏感性（反转+低波 / 季度调仓 / 含成本 / 2020-2025）")
    print("=" * 44)
    print(f"{'止损线':<10s} {'年化':>8s} {'回撤':>8s} {'夏普':>7s} {'止损数':>7s}")
    print("-" * 44)
    for label, hs in [("无止损", None), ("-7%", -0.07), ("-10%", -0.10),
                      ("-15%", -0.15), ("-20%", -0.20), ("-25%", -0.25)]:
        a, dd, sh, st = bt(hs)
        print(f"{label:<10s} {a:>8.1%} {dd:>8.1%} {sh:>7.2f} {st:>7d}")
    _bp_report()          # ★成本价口径收尾打印（open 缺失计数可见）


if __name__ == "__main__":
    main()
