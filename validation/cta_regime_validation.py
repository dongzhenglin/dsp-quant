# -*- coding: utf-8 -*-
"""validation/cta_regime_validation.py v3 — 低频 CTA 化验证（择时过滤 turn_low），矩阵化
命题：小资金单股偏 CTA → 大波段择时（HS300 MA6/12 金叉死叉 ±1% 死区）管仓位，
看 turn_low top20 全历史回撤/夏普是否改善。
T+1：月末收盘出信号 → 次月从信号日 close 起持有（close 等权日收益累计 ×（1-现金档位））。"""
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent          # 项目根（不再依赖 CWD）
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# ★外部因子池 core/ 是**供应商交付件**（不在本仓库；config/params.yaml 未设 factor_pool.dir
#   → 默认即仓库根 data/factorpool/，与 data/refresh_after_data.py 口径一致）。
#   缺件时显式声明缺口并以退出码 3 退出（= 环境缺口），不留裸 ModuleNotFoundError。
FP = BASE / "data" / "factorpool"
_FP_NEED = ("core/run_pool.py", "core/factors.py")     # 本脚本实际导入的交付模块
_FP_LACK = [r for r in _FP_NEED if not (FP / r).is_file()]
if _FP_LACK:
    print("=" * 78, file=sys.stderr)
    print("[GAP] 环境缺口（非代码缺陷）：外部因子池 core 包未交付/不完整", file=sys.stderr)
    print("  缺什么：%s（期望目录 %s）" % ("、".join(_FP_LACK), FP / "core"), file=sys.stderr)
    print("  现状　：%s 下只有 %s" % (FP, sorted(p.name for p in FP.iterdir()) if FP.is_dir()
                                     else "（无该目录）"), file=sys.stderr)
    print("  从哪来：core/ 由因子池供应商交付（外部交付件，不在本仓库；开源包只含代码 + 取数脚本）",
          file=sys.stderr)
    print("  怎么修：把供应商交付的 core/ 放到 %s 后重跑本脚本" % (FP / "core"), file=sys.stderr)
    print("  影响　：本脚本不产出任何择时/回撤结论（缺口如实声明，不得用假数据替代）", file=sys.stderr)
    print("  退出码：3 = 环境缺口（区别于 1 = 断言/运行失败）", file=sys.stderr)
    print("=" * 78, file=sys.stderr)
    sys.exit(3)
sys.path.insert(0, str(FP))

import numpy as np
import pandas as pd
try:
    from core import run_pool as rp
    import core.factors as _f
except ImportError as e:   # core/ 在但导入失败（交付不完整/损坏）→ 同样按环境缺口显式退出，不裸崩
    print(f"[GAP] 环境缺口：{FP / 'core'} 存在但导入失败（{e}）→ 该交付件不可用/不完整，"
          f"请联系因子池供应商补齐后重跑本脚本。退出码 3（环境缺口）。", file=sys.stderr, flush=True)
    sys.exit(3)

t0 = time.time()
print("[cta] 加载面板 + HS300...", flush=True)
panel = rp.load_panel()
turn_low = -_f.factor_turnover(panel, window=40).reindex(panel.index)   # ★40日 与核查基线对齐

h = pd.read_parquet(BASE / "output" / "hs300_monthly.parquet")
hs_m = h["close"].copy() if "close" in h.columns else h.iloc[:, 0].copy()
if not isinstance(hs_m.index, pd.DatetimeIndex):
    hs_m.index = pd.to_datetime(hs_m.index)
hs_m = hs_m.sort_index().resample("ME").last()
ma6 = hs_m.rolling(6).mean()
ma12 = hs_m.rolling(12).mean()
ratio = ma6 / ma12 - 1

def regime_cash(r):
    if pd.isna(r): return 0.5
    if r > 0.01: return 0.0
    if r < -0.01: return 1.0
    return 0.5

cash = ratio.map(regime_cash)
cash_map = {ts.strftime("%Y-%m"): float(cash[ts]) for ts in cash.index}
print(f"  月度档位: 满仓 {(cash==0).sum()} / 半仓 {(cash==0.5).sum()} / 现金 {(cash==1).sum()}", flush=True)

# ---- 矩阵化：date × code ----
px = panel["close"].unstack("code")                      # date × code
tl = turn_low.unstack("code")                            # date × code（turn_low 值）
px.columns = [str(c) for c in px.columns]
tl.columns = [str(c) for c in tl.columns]
dates = [str(d) for d in px.index]
months = sorted(set(d[:7] for d in dates))

TOP_N = 20
nav, nav_series = 1.0, []
for i, ym in enumerate(months[:-1]):
    sig = [d for d in dates if d[:7] == ym][-1]          # 月末信号日
    tl_row = tl.loc[sig].dropna()
    if len(tl_row) < TOP_N * 2:
        continue
    codes = list(tl_row.nlargest(TOP_N).index)
    next_ym = months[i + 1]
    win = [sig] + [d for d in dates if d[:7] == next_ym]  # 含信号日 → pct_change 即 T+1
    sub = px.loc[win, codes]
    chg = sub.pct_change()
    valid = (sub.shift(1).notna() & sub.notna()).sum(axis=1)  # 同日双收盘代码数
    day_ret = chg.mean(axis=1)
    ok = day_ret[valid >= 5]
    if len(ok) == 0:
        continue
    r = float(np.prod(1 + ok.values) - 1)   # ★月内复利：prod(1+日收益)-1（原均值口径低估~21x）
    c = cash_map.get(ym, 0.5)
    nav *= (1 + r * (1 - c))
    nav_series.append((next_ym, nav))

nav_df = pd.DataFrame(nav_series, columns=["ym", "nav"])
ret = nav_df["nav"].pct_change().dropna()
years = max(len(ret) / 12, 1e-9)
ann = (nav_df["nav"].iloc[-1]) ** (1 / years) - 1
sharpe = ret.mean() / ret.std() * np.sqrt(12) if ret.std() else 0
mdd = (nav_df["nav"] / nav_df["nav"].cummax() - 1).min()

print(f"\n[cta] 低频 CTA 化（择时过滤 turn_low 40日 top20 · 面板 turn 覆盖 2019+ {nav_df['ym'].iloc[0]}~{nav_df['ym'].iloc[-1]}）:", flush=True)
print(f"  期末净值 {nav_df['nav'].iloc[-1]:.2f} ｜ 年化 {ann*100:+.2f}% ｜ 最大回撤 {mdd*100:.1f}% ｜ 夏普 {sharpe:+.2f}", flush=True)
print(f"  对照（无择时）turn_low 40日 top20 · 2019+: 年化 +15.96% / 回撤 -8.8% / 夏普 1.11", flush=True)
print(f"  ⚠全历史对照已作废（turn 2019前缺失→NaN 噪声；因子池《研究_MA20择时真实数据重验》2026-08-15 正式作废）", flush=True)
print(f"  对照（等权基准 · 2019+ 因子池口径）: 年化 +11.9% / 回撤 -25.7% / 夏普 0.59", flush=True)

# 分年度（自然年 1-12 月复利）
# ★R9 基期修复：原分母取"年内首个净值点"（= 1 月末净值，已含 1 月收益）→ 每年 1 月收益被丢掉。
#   正确基期 = 上一年最后一个净值点；首年用初始净值 1.0（nav 起点）。
nav_df["year"] = nav_df["ym"].str[:4]
nav_df["prev_nav"] = nav_df["nav"].shift(1).fillna(1.0)
per_year = {}
for y, g in nav_df.groupby("year"):
    per_year[y] = (g["nav"].iloc[-1] / g["prev_nav"].iloc[0] - 1) * 100
print("[cta] 分年度收益(%):", " ".join(f"{k}:{v:+.1f}" for k, v in sorted(per_year.items())), flush=True)
print(f"[cta] 完成 {time.time()-t0:.0f}s", flush=True)
