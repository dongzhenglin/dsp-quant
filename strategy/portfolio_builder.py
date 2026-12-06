# -*- coding: utf-8 -*-
"""投资组合建立 · 穷尽遴选回测（程序新能力，2026-08-07）
从排名 Top N 中穷举"选 k 只"的所有组合，逐个回测（季度调仓/等权/含成本），
按夏普/年化/回撤排序，输出最佳组合。

方法：
  组合数 C(N,k)。Top15 选 8 = 6435 组合（约 3-5 分钟）；Top 20 选 10 = 18 万（约 30 分钟，可后台）。
  评估 = 复用 bt_engine 简化回测（仅组合内股票、季度调仓、**T+1 开盘成交**、含成本）。

用法：
  python strategy/portfolio_builder.py --topn 15 --k 8 --limit 800
"""
import argparse
import itertools
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from data.ro_connect import connect_ro   # 只读连接统一入口（连接台账 C1）

import warnings
warnings.filterwarnings("ignore")

import numpy as np
import pandas as pd
import sqlite3

from data.cache import DailyCache
from strategy.ranking import rank_market

START, END = "2020-01-01", "2025-12-31"
COST = 0.00026 + 0.0005 + 0.001

#: 建仓首日收益口径（与 backtest/bt_runner.py::_holds_to_returns、backtest/bt_engine.py 同口径）
ENTRY_CALIBER = "T+1 open: close[entry]/open[entry]-1"

#: open 缺口计数（不静默：main() 结束时会打印汇总）
_MISS_OPEN = {"samples": 0, "missing": 0, "warned": False}


def load_close_open(limit=800):
    """一次逐只读取装载 close + open 面板（qfq）→ (closes, opens)

    ★2026-10-06 P0-1：建仓首日改为 T+1 开盘成交 ⇒ 必须拿到 open 列。
    与旧 `load_closes` 是**同一个循环、同一次 get_daily 调用**（只多取一列）⇒
    closes 面板与修复前**逐格相同**（不引入输入差异，前后对比不受加载改动污染）。
    opens 与 closes 同 index/columns，但**不做 ffill**：停牌/缺 bar 日保持 NaN →
    落 `_entry_returns` 兜底（记 0 并计数），不拿陈旧价当成交价。
    """
    cache = DailyCache()
    con = connect_ro(cache.db_path)
    codes = [r[0] for r in con.execute(
        "SELECT DISTINCT code FROM daily_bar WHERE code NOT LIKE 'sh.%' AND code NOT LIKE 'sz.%'")][:limit]
    con.close()
    cp, op = {}, {}
    for code in codes:
        df = cache.get_daily(code, start=START, end=END, adjust="qfq")
        if df is None or len(df) < 1000:
            continue
        d = df.set_index("date").sort_index()
        cp[code] = d["close"]
        if "open" in d.columns:
            op[code] = d["open"]
        else:   # 极端：源无 open 列 → 记 NaN（走兜底+计数，不静默用 close 冒充开盘价）
            op[code] = pd.Series(np.nan, index=d.index)
    closes = pd.DataFrame(cp).ffill()
    opens = pd.DataFrame(op).reindex(index=closes.index, columns=closes.columns)
    return closes, opens


def load_closes(limit=800):
    """兼容旧调用：只要 close 面板（= load_close_open 的第一项，逐格同旧实现）"""
    return load_close_open(limit)[0]


def _entry_returns(sub_arr, op_arr, entry_pos: int, n_codes: int):
    """建仓首日收益（T+1 **开盘**成交）→ (ndarray[n_codes], 缺口数)。

    ★2026-10-06 P0-1（1 日前视修复）：原 `sub.iloc[pos:nxt_pos+1].pct_change().iloc[1:]`
      的段首 = `close[pos+1]/close[pos]-1`，即**以信号日收盘价成交**（信号本身用 close[pos]）
      ⇒ 前视 1 日。改为与 `backtest/bt_runner.py::_holds_to_returns`（:300-310）**逐字同口径**：
          建仓首日收益 = close[entry] / open[entry] - 1   （entry = 信号日次一交易日）
      其余交易日仍为 close/前收-1（未改）。

    入参是两个 **ndarray**（`sub`/`opens` 按 codes 列序转来）——穷举遴选要跑 C(15,8)=6435 次，
    逐期 DataFrame 行切片会让单次回测慢 2.4×（实测 61.6→149.5ms），故走 numpy。

    兜底（open 面板未传 / 缺列 / NaN / ≤0）：该只记 0 = 视作以建仓日**收盘**成交
      （**不含隔夜跳空**，方向保守、不凭空造收益），并累加 `_MISS_OPEN` 计数 + 首次打印警示 ——
      **不静默 fillna(0)**、**不回退**到 `close[pos+1]/close[pos]-1` 的前视口径。
    """
    if op_arr is None:
        _MISS_OPEN["samples"] += n_codes
        _MISS_OPEN["missing"] += n_codes
        if not _MISS_OPEN["warned"]:
            _MISS_OPEN["warned"] = True
            print("!! 未提供 open 面板 → 建仓首日收益全部按 0 计（= 以建仓日收盘成交，不含隔夜跳空）；"
                  "**不回退**到 close[pos+1]/close[pos]-1 的前视口径")
        return np.zeros(n_codes), n_codes
    c_row, o_row = sub_arr[entry_pos], op_arr[entry_pos]
    ok = np.isfinite(o_row) & (o_row > 0) & np.isfinite(c_row)
    miss = int((~ok).sum())
    _MISS_OPEN["samples"] += n_codes
    _MISS_OPEN["missing"] += miss
    if miss and not _MISS_OPEN["warned"]:
        _MISS_OPEN["warned"] = True
        print(f"!! 数据缺口：建仓日 open 缺失/无效（本次 {miss}/{n_codes} 只）→ 这些样本建仓首日收益"
              f"按 0 计（= 以建仓日收盘成交，不含隔夜跳空）；不回退到前视口径")
    return np.where(ok, c_row / np.where(ok, o_row, 1.0) - 1.0, 0.0), miss


def quick_backtest(closes: pd.DataFrame, codes: list, opens: pd.DataFrame = None,
                   return_series: bool = False) -> dict:
    """组合快速回测（季度调仓/等权/T+1 开盘成交/含成本）
    简化：固定组合持有 + 季度再平衡（组合内股票保持等权）

    opens: open 面板（与 closes 同 index/columns）；None → 建仓首日按 0 计并打印警示
    return_series: True → 结果里附日度净收益序列（用于每期/分年口径复核）
    """
    sub = closes[codes].ffill()
    ym = sub.index.astype(str).str[:7]
    months = sorted(ym.unique())
    rb = months[::3]
    month_ends = pd.Series(sub.index).groupby(ym).max()
    rdates = [month_ends[m] for m in rb if m in month_ends.index]
    rdates = [d for d in rdates if START <= str(d) <= END]

    ret = pd.Series(0.0, index=sub.index)
    cost_total = 0.0
    n_rebal = 0
    # 建仓首日走 numpy（穷举遴选要跑成千上万次；opens 只取本组合的列，避免逐期 626 列行切片）
    sub_arr = sub.to_numpy(dtype=float)
    op_arr = None
    if opens is not None:
        if not opens.index.equals(sub.index):        # 行对齐（列由 reindex 兜住缺列→NaN→走兜底）
            opens = opens.reindex(index=sub.index)
        op_arr = opens.reindex(columns=codes).to_numpy(dtype=float)
    for i, me in enumerate(rdates):
        if me not in sub.index:
            continue
        pos = sub.index.get_loc(me)
        nxt = rdates[i + 1] if i + 1 < len(rdates) else sub.index[-1]
        if nxt not in sub.index:
            nxt = sub.index[-1]
        nxt_pos = sub.index.get_loc(nxt)
        # ★2026 审计修复（回测口径 / off-by-one）：原 `sub.iloc[pos+1:nxt_pos+1].pct_change()` 在
        #   切片**内部**算环比 → 段首行无前值 → NaN → fillna(0)，把本应是
        #   close[pos+1]/close[pos]-1 的那一天记成 0 → 每次调仓（季度，7 年≈28 次）都少算一天收益，
        #   系统性低估组合收益、扭曲组合遴选排序。
        # ★2026-10-06 P0-1（1 日前视修复）：上一条改成了 `close[pos+1]/close[pos]-1`，
        #   但那等于「以**信号日收盘**成交」（信号本身用 close[pos]）⇒ 前视 1 日。
        #   现改为 T+1 **开盘**成交，与 bt_runner._holds_to_returns 逐字同口径：
        #   段首（建仓首日）= close[pos+1]/open[pos+1]-1，其余交易日仍 close/前收-1。
        seg = sub.iloc[pos + 1:nxt_pos + 1].pct_change().fillna(0.0)
        if len(seg) == 0:
            continue
        first, _miss = _entry_returns(sub_arr, op_arr, pos + 1, len(codes))
        seg.iloc[0] = first
        ret.loc[seg.index] = seg.mean(axis=1)
        cost_total += COST * len(codes)
        n_rebal += 1

    n_days = len(ret)
    ret_net = ret - cost_total / max(n_days, 1)
    eq = (1 + ret_net).cumprod()
    total = eq.iloc[-1] - 1
    annual = (1 + total) ** (252 / max(n_days, 1)) - 1
    dd = ((eq - eq.cummax()) / eq.cummax()).min()
    sharpe = ret_net.mean() / ret_net.std() * np.sqrt(252) if ret_net.std() > 0 else 0
    out = {"total": total, "annual": annual, "dd": dd, "sharpe": sharpe, "rebal": n_rebal,
           "entry_caliber": ENTRY_CALIBER, "open_panel": opens is not None}
    if return_series:
        out["returns"] = ret_net
    return out


def exhaustive_select(closes, top_codes, k, opens=None, max_combos=20000):
    """穷举 C(N,k) 组合并回测，返回 Top 结果
    max_combos 限制组合数（超出则用随机抽样近似穷举）"""
    n = len(top_codes)
    total_combos = math_comb(n, k)
    use_exhaustive = total_combos <= max_combos

    if use_exhaustive:
        combos = list(itertools.combinations(top_codes, k))
    else:
        rng = np.random.default_rng(42)
        combos = [tuple(rng.choice(top_codes, k, replace=False)) for _ in range(max_combos)]

    print(f"Top{n} 选 {k}: 组合总数 {total_combos:,}（{'穷举' if use_exhaustive else f'随机抽样 {max_combos:,}'}）")

    results = []
    t0 = time.time()
    for i, combo in enumerate(combos):
        r = quick_backtest(closes, list(combo), opens)
        results.append((combo, r))
        if (i + 1) % 1000 == 0:
            el = time.time() - t0
            print(f"  [{i+1}/{len(combos)}] 速率 {i/el:.0f} 组合/s 剩余约 {(len(combos)-i-1)/(i/el):.0f}s")
    results.sort(key=lambda x: x[1]["sharpe"], reverse=True)
    return results, use_exhaustive


def math_comb(n, k):
    from math import comb
    return comb(n, k)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--topn", type=int, default=15, help="候选池容量（排名前 N）")
    ap.add_argument("--k", type=int, default=8, help="组合持股数")
    ap.add_argument("--limit", type=int, default=800, help="全市场样本量")
    ap.add_argument("--asof", default="2025-12-31", help="排名时点")
    args = ap.parse_args()

    print(f"加载数据（limit={args.limit}）...")
    closes, opens = load_close_open(args.limit)
    print(f"面板: {closes.shape[0]} 天 × {closes.shape[1]} 只；建仓首日口径 = {ENTRY_CALIBER}"
          f"（open 面板 NaN {int(opens.isna().to_numpy().sum())} 格）")

    print(f"排名（asof={args.asof}）...")
    rk = rank_market(closes, asof=args.asof)
    top_codes = rk["code"].head(args.topn).tolist()
    print(f"候选池 Top{args.topn}: {top_codes[:5]} ...")

    print(f"\n穷尽遴选：Top{args.topn} 选 {args.k}...")
    results, exhaustive = exhaustive_select(closes, top_codes, args.k, opens=opens)

    print("\n" + "=" * 78)
    print(f"最佳组合排行（{'穷举' if exhaustive else '抽样'} C({args.topn},{args.k})={math_comb(args.topn, args.k):,}）")
    print("=" * 78)
    print(f"{'#':<4s} {'夏普':>6s} {'年化':>8s} {'回撤':>8s} {'组合'}")
    print("-" * 78)
    for i, (combo, r) in enumerate(results[:10]):
        names = " ".join(combo[:4]) + (" ..." if len(combo) > 4 else "")
        print(f"{i+1:<4d} {r['sharpe']:>6.2f} {r['annual']:>8.1%} {r['dd']:>8.1%} {names}")

    # 对照：Top8 单组合 vs 最优组合
    top8 = tuple(top_codes[:args.k])
    best = results[0][0]
    print("\n对照:")
    r_top8 = quick_backtest(closes, list(top8), opens)
    print(f"  简单 Top{args.k}: 夏普 {r_top8['sharpe']:.2f} 年化 {r_top8['annual']:.1%} 回撤 {r_top8['dd']:.1%}")
    print(f"  最优组合:    夏普 {results[0][1]['sharpe']:.2f} 年化 {results[0][1]['annual']:.1%} 回撤 {results[0][1]['dd']:.1%}")
    print(f"  最优组合: {best}")
    # ★P0-1 口径披露（不静默）：open 缺口汇总（逐次调用只取首见警示，这里给全量计数）
    print(f"  建仓首日口径 = {ENTRY_CALIBER}；open 缺口 {_MISS_OPEN['missing']}/"
          f"{_MISS_OPEN['samples']} 个「选股×期」样本按 0 计（= 以建仓日收盘成交，不含隔夜跳空）")

    # 保存结果
    out = BASE / "output"
    out.mkdir(exist_ok=True)
    with open(out / "最佳组合.csv", "w", encoding="utf-8") as f:
        f.write("rank,sharpe,annual,dd,codes\n")
        for i, (combo, r) in enumerate(results[:20]):
            f.write(f"{i+1},{r['sharpe']:.3f},{r['annual']:.4f},{r['dd']:.4f},{' '.join(combo)}\n")
    print(f"\n结果已保存: output/最佳组合.csv（Top20）")


if __name__ == "__main__":
    main()
