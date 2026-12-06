# -*- coding: utf-8 -*-
"""市值分组 × 因子有效性检验（M5 阶段，CS-27/28 落地）
采用中银国际《风格制胜3》分组标准（2025.06）+ 华泰四池检验方法：
  五等分组：G1 前20%（大市值）/ G2 20-45% / G3 45-55% / G4 55-80% / G5 后20%（小市值）
在各组内分别检验因子 RankIC，回答：动量/反转/低波/接近高点 在哪组有效（CS-03 大盘动量正？）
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

from data.cache import DailyCache
from factors.factor_engine import FACTOR_FUNCS
from strategy import mv_source

START, END = "2020-01-01", "2025-12-31"
# ★2026-10-06 收敛（数据边界第 38 条）：删除静态快照 `circ_mv_map.csv`（列 `code,mv_yi`）
#   —— 本机不存在 / 全仓含 git 均无生产者 / 会过期 ⇒ 市值档统一走 `strategy/mv_source.py`
#   （权威源 `hist_mv.db`：月度、亿元、`code` 带后缀）。
#   ★**单位陷阱**：本文件旧读的 `circ_mv_map.csv` 是 **亿元**（`mv_yi`），而同批收敛的另外三个
#   脚本读的 `circ_mv_map_full.csv` 是 **万元**（`circ_mv`）⇒ 这里必须用 `unit="yi"`，不是 `"wan"`。

# 中银五等分组边界（市值排名分位）
GROUP_EDGES = [0.0, 0.20, 0.45, 0.55, 0.80, 1.0]
GROUP_NAMES = ["G1大市值", "G2中大", "G3中市值", "G4中小", "G5小市值"]
FACTORS = ["rps_120", "mom_20", "mom_120", "lowvol_60", "near_high_250", "new_high_250"]


def load():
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
        panel[code] = df.set_index("date").sort_index()["close"]
    closes = pd.DataFrame(panel).ffill()
    closes = closes[closes.index >= START]
    return closes


def load_mv(month_end=None):
    """流通市值映射 `{code6 -> 亿元}` 的 **PIT** 取数（★2026-10-06 收敛：静态 CSV → `hist_mv.db`）。

    **原语义逐处核对**（改前）：`circ_mv_map.csv`（列 `code,mv_yi`）⇒ 键 = `code` 前 6 位、
    **单位 = 亿元**、**一次性静态快照**（在 2020-2025 全区间恒定）。缺文件时原实现返回 `{}`，
    由 `main()` 显式声明"不产出任何分组结论"（**不**静默退化为全市场分组）。
    ⇒ 现取 `mv_source.asof_map(month_end, key="code6", unit="yi")` —— 键制与单位与旧 CSV **逐项对齐**。
    ★`month_end=None` = 库内最新月（仅展示用）；PIT 调用一律显式传月末截面日期。
    """
    if not mv_source.available():
        print(f"!! 数据缺口：{mv_source.db_path().name} 不存在 → 市值分组不可用"
              f"（不再 FileNotFoundError 直接崩）")
        return {}
    mv = mv_source.asof_map(month_end, key="code6", unit="yi")
    if not mv:
        print(f"!! 数据缺口：{mv_source.db_path().name} 无 {str(month_end)[:7]} 之前的月份 → "
              f"该截面市值不可用")
    return mv


def pit_grouping(codes, month_end):
    """★2026-10-06（④ PIT 逐月分组）：**单个**月末截面的市值五等分组。

    原实现 = "一次性静态边界 + 一次性 `code_group`"（全区间恒定 ⇒ 隐含前视：用末日市值给
    2020 年的截面分组）；现**每个月末截面各自**用该截面当时可见的 PIT 市值重算分位边界与分组。
    返回 `(code_group 或 None, mv_edges 或 None, 有市值只数)`。
    """
    mv_map = load_mv(month_end)
    mvs = pd.Series([mv_map.get(c.split(".")[0], np.nan) for c in codes]).dropna()
    if len(mvs) < 20:                      # 少于 20 只无法分五组（与原 guard 同精神）
        return None, None, len(mvs)
    q = mvs.quantile([0.20, 0.45, 0.55, 0.80]).tolist()
    edges = [mvs.min(), q[0], q[1], q[2], q[3], mvs.max()]
    return {c: group_of(c, mv_map, edges) for c in codes}, edges, len(mvs)


def group_of(code, mv_map, mv_edges):
    """按流通市值分位返回组号 0-4"""
    mv = mv_map.get(code.split(".")[0], np.nan)
    if pd.isna(mv):
        return None
    for i in range(5):
        if mv_edges[i] <= mv < mv_edges[i + 1]:
            return i
    return 4


def ic_in_group(fvals, fwd_ret):
    """组内某时点截面 RankIC"""
    df = pd.DataFrame({"f": fvals, "r": fwd_ret}).dropna()
    if len(df) < 20:
        return np.nan
    return df["f"].rank().corr(df["r"].rank(), method="spearman")


def main():
    print("加载数据...")
    closes = load()
    if not mv_source.available():
        print(f"!! 数据缺口：{mv_source.db_path().name} 不存在 → 本脚本全部结论均按市值分组得出"
              f" ⇒ 缺市值映射时**不产出任何分组结论**（不静默按全市场出表，也不生成假市值）")
        return
    print(f"面板: {closes.shape[0]} 天 × {closes.shape[1]} 只 | 市值源 = {mv_source.db_path().name}"
          f"::hist_mv（★PIT **逐月末**重算分组，单位亿元，键 6 位裸码）")

    # 因子面板
    print("计算因子面板...")
    fpanels = {}
    for fname in FACTORS:
        fpanels[fname] = closes.apply(lambda c: FACTOR_FUNCS[fname](c.astype(float)), axis=0)

    # 未来 60 日收益标签（中长线口径）
    fwd_ret = closes.shift(-60) / closes - 1

    # 月末截面，分组检验 RankIC
    ym = closes.index.astype(str).str[:7]
    month_ends = pd.Series(closes.index).groupby(ym).max().tolist()
    month_ends = [d for d in month_ends if START <= str(d) <= END]

    results = {f: {g: [] for g in range(5)} for f in FACTORS}
    edges_log, counts_log, n_cut, n_skip = [], [], 0, 0
    for me in month_ends:
        if me not in closes.index:
            continue
        pos = closes.index.get_loc(me)
        if pos < 120:
            continue
        # ★PIT 逐月末重算分组（改前：code_group/mv_edges 在循环外算一次，全区间恒定）
        code_group, mv_edges, n_have = pit_grouping(closes.columns, me)
        if code_group is None:
            n_skip += 1
            continue
        n_cut += 1
        edges_log.append((str(me)[:10], n_have, mv_edges))
        counts_log.append(pd.Series([g for g in code_group.values()
                                     if g is not None]).value_counts().sort_index())
        fwd = fwd_ret.iloc[pos]
        for fname in FACTORS:
            fv = fpanels[fname].iloc[pos]
            for g in range(5):
                codes_g = [c for c in closes.columns if code_group.get(c) == g]
                if not codes_g:
                    continue
                ic = ic_in_group(fv[codes_g], fwd[codes_g])
                if not np.isnan(ic):
                    results[fname][g].append(ic)

    if n_cut == 0:
        print(f"!! 数据缺口：{mv_source.db_path().name} 在 {START}~{END} 内无可用月份 "
              f"→ **不产出任何分组结论**（不静默按全市场出表，也不生成假市值）")
        return
    _e = np.array([[r[2][1], r[2][2], r[2][3], r[2][4]] for r in edges_log])
    _n = [r[1] for r in edges_log]
    print(f"★PIT 分组：{n_cut} 个月末截面**各自重算**边界（跳过 {n_skip} 个无市值截面）")
    print(f"  首/末截面边界(亿): {edges_log[0][0]} {[round(x, 1) for x in edges_log[0][2]]}"
          f"  →  {edges_log[-1][0]} {[round(x, 1) for x in edges_log[-1][2]]}")
    print(f"  q20/q45/q55/q80 跨月区间(亿): q20 {_e[:, 0].min():.1f}~{_e[:, 0].max():.1f} | "
          f"q45 {_e[:, 1].min():.1f}~{_e[:, 1].max():.1f} | q55 {_e[:, 2].min():.1f}~{_e[:, 2].max():.1f} | "
          f"q80 {_e[:, 3].min():.1f}~{_e[:, 3].max():.1f}")
    print(f"  每截面有市值只数: min={min(_n)} / 中位={int(np.median(_n))} / max={max(_n)}"
          f"（面板 {closes.shape[1]} 只）")
    print(f"  各组股票数（跨截面中位）: {dict(pd.concat(counts_log, axis=1).median(axis=1).astype(int))}")

    print("\n" + "=" * 78)
    print(f"市值分组 × 因子 RankIC（月末截面 / 未来60日收益 / {START}~{END}）")
    print("★市值分组口径 = PIT **逐月末**（各截面用该月末可见的 hist_mv 月 < 该月末月；非一次性静态）")
    print("=" * 78)
    print(f"{'因子':<16s} {'G1大市值':>9s} {'G2中大':>9s} {'G3中市值':>9s} {'G4中小':>9s} {'G5小市值':>9s} | 结论")
    print("-" * 78)
    for fname in FACTORS:
        row = []
        for g in range(5):
            ics = results[fname][g]
            row.append(np.mean(ics) if ics else np.nan)
        fmt = " | "
        concl = ""
        best = np.nanargmax([r if not np.isnan(r) else -1 for r in row])
        worst = np.nanargmin([r if not np.isnan(r) else 1 for r in row])
        if not np.isnan(row[0]) and not np.isnan(row[4]):
            if row[0] > 0 and row[4] < 0:
                concl = "★大盘正/小盘负（动量特征）"
            elif row[0] < 0 and row[4] > 0:
                concl = "★小盘正/大盘负（反转特征）"
            else:
                concl = "分组内无显著分化"
        cells = "".join(f"{r:>9.4f}" if not np.isnan(r) else f"{'—':>9s}" for r in row)
        print(f"{fname:<16s} {cells}{fmt}{concl}")

    print("\n★结论: G1 正+G5 负 = 大盘池动量有效；G1 负+G5 正 = 小盘池反转有效")


if __name__ == "__main__":
    main()
