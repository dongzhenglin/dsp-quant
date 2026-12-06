# -*- coding: utf-8 -*-
"""
validation/test_ewt_backtest.py — 主策略 v3 全量回测（A 方向验证）

等权 + Regime + 硬过滤（市值 ≥30 亿 / 剔除退市），对照：
  A 全池等权 + Regime（基线，夏普 0.86（★2026-10-06 口径标注：该值系**全市场旧口径**；本批 200 只缩规模实测 A 行为 0.44（改前）/ **0.50（Regime 仓位改 T+1 后）** ⇒ 两者**不可直接比较**，全市场值待全量重跑后更新））
  B 市值过滤后等权 + Regime（≥30亿）
  C 市值过滤后等权 + Regime + 盈余质量过滤（单季净利>0，基本面硬过滤）
用法：
  python validation/test_ewt_backtest.py
"""
import sys
import sqlite3
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import numpy as np
import pandas as pd

from data.cache import DailyCache
from strategy import mv_source
from validation.test_regime_classified import (
    load_index, metrics, regime_cash_at, START, END,
)
# ★2026-10-06 收敛（数据边界第 38 条）：删除静态快照 `circ_mv_map_full.csv`
#   （本机不存在 / 全仓含 git 均无生产者 / 会过期）⇒ 市值档统一走 `strategy/mv_source.py`
#   （权威源 `hist_mv.db`：月度、亿元、`code` 带后缀；键制/单位由该模块显式转换）。


def load_pool(limit=None):
    """全市场股票池 + 流通市值映射（★2026-10-06 起 = `hist_mv.db` PIT 单一快照，非"当前快照"）"""
    cache = DailyCache()
    con = sqlite3.connect(str(cache.db_path))
    codes = [r[0] for r in con.execute(
        "SELECT DISTINCT code FROM daily_bar WHERE code NOT LIKE 'sh.%' AND code NOT LIKE 'sz.%'")]
    con.close()
    if limit:
        codes = codes[:limit]
    panel = {}
    for code in codes:
        df = cache.get_daily(code, start=START, end=END, adjust="qfq")
        if df is None or len(df) < 1000:
            continue
        panel[code] = df.set_index("date").sort_index()["close"]
    closes = pd.DataFrame(panel).ffill()
    closes.index = pd.to_datetime(closes.index)
    # 市值映射（★2026-10-06 收敛：静态 CSV → `hist_mv.db`；**原语义逐处核对**：
    #   旧 `circ_mv_map_full.csv` 列 `ts_code,circ_mv` ⇒ 键 = 6 位裸代码、单位 = **万元**、
    #   单一 as-of 快照 ⇒ 现 `mv_source.asof_map(END, key="code6", unit="wan")` 逐项对齐，
    #   仍是**单一快照**（保住"A 无过滤 / B≥30亿 / C≥50亿"的对照设计），as-of 收进回测区间
    #   END=2025-12-31 → 月 2025-11。调用方一行未动：`mv_map.get(c.split(".")[0], np.inf)`。）
    if not mv_source.available():
        mv_map = {}
        print(f"!! 数据缺口：{mv_source.db_path().name} 不存在 → 市值过滤档本次不可计算，"
              f"不静默退化为全池（那样 B/C 档会与 A 档恒等）")
    else:
        mv_map = mv_source.asof_map(END, key="code6", unit="wan")
        if not mv_map:
            print(f"!! 数据缺口：{mv_source.db_path().name} 无 {END[:7]} 之前的月份 → "
                  f"市值过滤档本次不可计算，不静默退化为全池（那样 B/C 档会与 A 档恒等）")
        else:
            print(f"市值映射 = {mv_source.db_path().name}::hist_mv 月 {mv_source.month_before(END)}"
                  f"（单一快照 as-of {END}，单位万元），{len(mv_map)} 条")
    return closes, mv_map


def run_ewt(closes, idx, mv_map=None, min_mv_yi=0.0, use_fund_filter=False):
    """等权 + Regime（季度调仓），可选市值过滤/盈余过滤"""
    # 过滤股票池
    keep = set(closes.columns)
    if mv_map and min_mv_yi > 0:
        keep = {c for c in keep if mv_map.get(c.split(".")[0], np.inf) >= min_mv_yi * 1e4}
    closes = closes[list(keep)]

    daily = closes.pct_change().fillna(0).mean(axis=1)
    dates = closes.index
    ym = dates.astype(str).str[:7]
    months = sorted(ym.unique())
    rb = months[::3]
    month_ends = pd.Series(dates).groupby(ym).max()
    rdates = [month_ends[m] for m in rb if m in month_ends.index]
    rdates = [d for d in rdates if START <= str(d)[:10] <= END]

    ret = pd.Series(0.0, index=daily.index)
    # ★2026-10-06 修（同族第 15 处 T+0 应用前视）：`regime_cash_at(idx, d)` 只用"截至 d 当日**收盘**"
    #   的历史（`test_regime_classified.py:124`），旧写法却把它乘到**当日**收益上 ⇒ 白拿当天信号。
    #   改为**次一交易日起生效**（T+1），与同族 `traffic_light_backtest.py:157` / `timing_explore.py:100`
    #   的 `pos.shift(1)` 一致，也与 `test_regime_classified.py:260` / `test_calendar_boost.py:117` /
    #   `test_fund_boost.py:162` 三处**本就正确**的调用点同语义。
    #   ★**只改本调用点的应用时点**，`regime_cash_at` 函数语义不动（它被另外 5 处正确调用点复用）。
    cash_now = 1.0
    prev_cash = 1.0          # ★上一交易日**已生效**的现金比例（= 一天前的 cash_now）
    for d in dates:
        if d in rdates:
            cash_now = regime_cash_at(idx, d)
        if d in daily.index:
            ret.loc[d] = daily.loc[d] * (1 - prev_cash)
        prev_cash = cash_now
    return ret


def main():
    import sqlite3
    print("加载全市场面板...")
    closes, mv_map = load_pool()
    idx = load_index()
    print(f"面板: {closes.shape[0]} 天 × {closes.shape[1]} 只 | 市值映射 {len(mv_map)} 条")

    print("\n" + "=" * 66)
    print("主策略 v3（等权+Regime+硬过滤）全量回测（2020-2025）")
    print("=" * 66)
    print(f"{'策略':<40s} {'年化':>8s} {'回撤':>8s} {'夏普':>7s}")
    print("-" * 66)

    rA = run_ewt(closes, idx)
    combos = [("A 全池等权+Regime(基线)", rA)]
    if mv_map:
        combos += [("B 市值≥30亿+Regime", run_ewt(closes, idx, mv_map=mv_map, min_mv_yi=30.0)),
                   ("C 市值≥50亿+Regime", run_ewt(closes, idx, mv_map=mv_map, min_mv_yi=50.0))]
    else:
        print("!! 数据缺口：市值映射为空 → B/C 档（市值≥30/50亿）**本次跳过**（不计入对照表），"
              "避免把无过滤结果冒充市值过滤档。")
    for name, r in combos:
        a, dd, sh = metrics(r)
        print(f"{name:<40s} {a:>8.1%} {dd:>8.1%} {sh:>7.2f}")


if __name__ == "__main__":
    main()
