# -*- coding: utf-8 -*-
"""validation/cta_sensitivity.py — CTA 择时参数敏感性网格（回测有效性验证）
网格：TOP_N ∈ {10,20,30,40} × 死区阈值 ±band ∈ {0.5%,1%,2%}
问题：'危机开关'结论是否对参数稳健？常态化门控是否在各种参数下都是净损耗？
面板加载一次，矩阵化复利计算（同 cta_regime_validation v3 口径）。"""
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
    print("  影响　：本脚本不产出 output/cta_sensitivity.json（缺口如实声明，不得用假数据替代）",
          file=sys.stderr)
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
print("[sens] 加载面板 + HS300...", flush=True)
panel = rp.load_panel()
turn_low = -_f.factor_turnover(panel, window=40).reindex(panel.index)

h = pd.read_parquet(BASE / "output" / "hs300_monthly.parquet")
hs_m = h["close"].copy() if "close" in h.columns else h.iloc[:, 0].copy()
if not isinstance(hs_m.index, pd.DatetimeIndex):
    hs_m.index = pd.to_datetime(hs_m.index)
hs_m = hs_m.sort_index().resample("ME").last()
ma6 = hs_m.rolling(6).mean()
ma12 = hs_m.rolling(12).mean()
ratio = ma6 / ma12 - 1

px = panel["close"].unstack("code")
tl = turn_low.unstack("code")
px.columns = [str(c) for c in px.columns]
tl.columns = [str(c) for c in tl.columns]
dates = [str(d) for d in px.index]
months = sorted(set(d[:7] for d in dates))
print(f"[sens] 矩阵就绪 {len(months)} 月 {time.time()-t0:.0f}s", flush=True)


def run(top_n: int, band: float, timing: bool = True):
    if timing:
        cash = ratio.map(lambda r: 0.0 if (pd.isna(r) or r > band) else (1.0 if r < -band else 0.5))
    else:
        cash = ratio.map(lambda r: 0.0)   # 无择时对照：同面板/同月频，仅去掉现金档位
    cash_map = {ts.strftime("%Y-%m"): float(cash[ts]) for ts in cash.index}
    nav, nav_series = 1.0, []
    for i, ym in enumerate(months[:-1]):
        sig = [d for d in dates if d[:7] == ym][-1]
        tl_row = tl.loc[sig].dropna()
        if len(tl_row) < top_n * 2:
            continue
        codes = list(tl_row.nlargest(top_n).index)
        next_ym = months[i + 1]
        win = [sig] + [d for d in dates if d[:7] == next_ym]
        sub = px.loc[win, codes]
        chg = sub.pct_change()
        valid = (sub.shift(1).notna() & sub.notna()).sum(axis=1)
        day_ret = chg.mean(axis=1)
        ok = day_ret[valid >= 5]
        if len(ok) == 0:
            continue
        r = float(np.prod(1 + ok.values) - 1)
        c = cash_map.get(ym, 0.5)
        nav *= (1 + r * (1 - c))
        nav_series.append((next_ym, nav))
    df = pd.DataFrame(nav_series, columns=["ym", "nav"])
    ret = df["nav"].pct_change().dropna()
    years = max(len(ret) / 12, 1e-9)
    ann = (df["nav"].iloc[-1]) ** (1 / years) - 1
    sharpe = ret.mean() / ret.std() * np.sqrt(12) if ret.std() else 0
    mdd = (df["nav"] / df["nav"].cummax() - 1).min()
    n_full = sum(1 for v in cash.values if v == 0)
    return {"top_n": top_n, "band": band, "ann": ann, "mdd": mdd, "sharpe": sharpe,
            "nav": df["nav"].iloc[-1], "n_full_cash_months": n_full,
            "timing": bool(timing),   # ★显式择时标记：热力图据此过滤（band 相同无法区分有/无择时行）
            "span": f"{df['ym'].iloc[0]}~{df['ym'].iloc[-1]}"}

print("\n[sens] 敏感性网格（面板 turn 2019+ 口径；对照：无择时 40日 top20 = +15.96%/-8.8%/1.11）", flush=True)
print(f"{'topN':>5} {'band':>6} | {'年化':>8} {'回撤':>8} {'夏普':>6} {'净值':>6} {'满仓月':>6}", flush=True)
rows = []
for top_n in (10, 20, 30, 40):
    for band in (0.005, 0.01, 0.02):
        r = run(top_n, band)
        rows.append(r)
        print(f"{top_n:>5} {band*100:>5.1f}% | {r['ann']*100:>+7.2f}% {r['mdd']*100:>+7.1f}% {r['sharpe']:>+6.2f} {r['nav']:>6.2f} {r['n_full_cash_months']:>6}", flush=True)
print("[sens] 同口径无择时对照（同面板/同月频，cash 恒 0）", flush=True)
for top_n in (10, 20, 40):
    r = run(top_n, 0.01, timing=False)
    rows.append(r)
    print(f"{top_n:>5} {'无择时':>6} | {r['ann']*100:>+7.2f}% {r['mdd']*100:>+7.1f}% {r['sharpe']:>+6.2f} {r['nav']:>6.2f} {'—':>6}", flush=True)

import json
out = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "rows": rows,
       "note": "低频 CTA 择时参数敏感性；无择时对照 +15.96%/-8.8%/1.11（2019+ 因子池审计）"}
with open(BASE / "output" / "cta_sensitivity.json", "w", encoding="utf-8") as f:
    json.dump(out, f, ensure_ascii=False, indent=1)
print(f"[sens] 完成 {time.time()-t0:.0f}s → output/cta_sensitivity.json", flush=True)
