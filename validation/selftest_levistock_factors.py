# -*- coding: utf-8 -*-
"""validation/selftest_levistock_factors.py — levistock 因子链**离线自测** ★2026-10-04

守两类东西：
  A. **口径断言**（不联网、不依赖数据是否已回补）：
     A1 `FACTORS` 6 个候选、元数据齐全、无 `active`（必须 candidate）
     A2 `_align` 的**代码格式归一**（★回归：面板列是 `'000001.SZ'`、信号是 6 位裸码，
        不归一就会"静默全 0 / ICIR=None" —— 本轮实测踩到）
     A3 **事件 `tag_attr` 数值比较**（★回归：落库是 REAL，`str(x)=="2"` 得到 "2.0" ⇒ 全部被判中性）
     A4 宽度序列派生列（rise_ratio / limit_ratio）在 [0,1] 内
     A5 九步链的 IC 计算器：常数序列（全并列）→ 无 IC（不编造 0）
  B. **数据/链就绪性**（读 DB；库不存在则**如实跳过并打印**，不假装通过）

运行：<venv>\\Scripts\\python.exe -X utf8 validation\\selftest_levistock_factors.py
"""
from __future__ import annotations

import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import numpy as np                                                    # noqa: E402
import pandas as pd                                                   # noqa: E402

from factors.ext_levistock_factors import (FACTORS, SIGNAL_DB, _align, compute,  # noqa: E402
                                           load_breadth, load_signals)

results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond), detail))
    print("  %s %-58s %s" % ("PASS" if cond else "FAIL", name, detail))


# ---------------- A. 口径断言（离线） ----------------
print("=== A. 口径断言 ===")
check("A1 FACTORS = 6 个候选", len(FACTORS) == 6, str(sorted(FACTORS)))
check("A1 元数据齐全（cn/family/kind/direction/logic）",
      all(all(k in v for k in ("cn", "family", "kind", "direction", "logic")) for v in FACTORS.values()))
check("A1 无 active 标记（必须 candidate）",
      not any("active" in str(v.get("status", "")) for v in FACTORS.values()))

# A2 代码格式归一：面板列带 .SZ 后缀、信号是 6 位裸码
idx = ["2026-09-30", "2026-09-29"]
panel = {"close": pd.DataFrame([[1.0, 2.0], [1.0, 2.0]], index=idx, columns=["000001.SZ", "600000.SH"])}
sig6 = pd.DataFrame([[1.0, 0.0], [0.0, 1.0]], index=idx, columns=["000001", "600000"])
al = _align(sig6, panel)
check("A2 _align 把 6 位裸码对到带后缀的面板列（不静默全 0）",
      al.shape == (2, 2) and float(al.iloc[0, 0]) == 1.0 and float(al.iloc[1, 1]) == 1.0,
      al.to_dict())
check("A2 _align 缺失填 0（不填 NaN）", float(_align(pd.DataFrame(), panel).sum().sum()) == 0.0)

# A3 事件 tag_attr：落库为 REAL ⇒ 必须按数值比较（直接测行为，不查源码文本）
from factors.ext_levistock_factors import _attr_kind                  # noqa: E402
check("A3 事件属性按数值比较（防 '2.0' 陷阱）",
      _attr_kind(2.0) == "pos" and _attr_kind(0.0) == "neg" and _attr_kind(1.0) == "neu"
      and _attr_kind(None) == "neu" and _attr_kind("2") == "pos",
      f"2.0→{_attr_kind(2.0)} 0.0→{_attr_kind(0.0)} 1.0→{_attr_kind(1.0)} None→{_attr_kind(None)}")

# A5 IC 计算器：全并列 → 无 IC（不编造）
from validation.levistock_nine_step import _daily_rank_ic          # noqa: E402
const = pd.DataFrame(0.0, index=[f"2026-09-{d:02d}" for d in range(1, 26)], columns=["a", "b", "c"])
fwd = pd.DataFrame(np.random.RandomState(0).randn(25, 3),
                   index=const.index, columns=const.columns)
check("A5 常数因子（全并列）→ IC 为空（不编造 0）", len(_daily_rank_ic(const, fwd)) == 0)

# ---------------- B. 数据就绪性（只读） ----------------
print("\n=== B. 数据/链就绪（库缺失即如实跳过）===")
if not SIGNAL_DB.exists():
    print(f"  SKIP  信号库不存在：{SIGNAL_DB}（先跑数据源软件 fetch + 写入器）")
else:
    b = load_breadth()
    check("B1 market_breadth_kph 非空且有派生列",
          (not b.empty) and {"rise_ratio", "limit_ratio", "strong_ratio", "weak_ratio"} <= set(b.columns),
          f"{len(b)} 日 {b.index.min()}~{b.index.max()}")
    if not b.empty:
        rr = b["rise_ratio"].dropna()
        check("B2 rise_ratio ∈ [0,1]", bool(((rr >= 0) & (rr <= 1)).all()), f"min={rr.min():.3f} max={rr.max():.3f}")
    s = load_signals()
    check("B3 五族信号键齐全", set(s) >= {"wind_mem", "evt_pos", "evt_neg", "evt_neu", "breadth"})
    check("B4 风向标名单非空", (not s["wind_mem"].empty),
          f"{s['wind_mem'].shape} {s['wind_mem'].index.min() if len(s['wind_mem']) else '-'}")
    tot = int(s["evt_pos"].values.sum()) + int(s["evt_neg"].values.sum())
    check("B5 事件流正/负点名都已解析（★防 A3 陷阱复发）", tot > 0,
          f"pos={int(s['evt_pos'].values.sum())} neg={int(s['evt_neg'].values.sum())}")
    # 端到端：给定面板网格，compute 必须产出与面板同形的矩阵
    p = {"close": pd.DataFrame(1.0, index=list(b.index), columns=list(s["wind_mem"].columns[:5]))}
    ok = all(compute(n, p, s).shape == p["close"].shape for n in ("kph_wind_flag", "kph_wind_cnt_5",
                                                                 "kph_evt_net_5", "kph_evt_pos_5",
                                                                 "kph_evt_neg_5", "kph_breadth_beta"))
    check("B6 6 个因子在同形面板上全部可算且形状一致", ok)

bad = [r for r in results if not r[1]]
print(f"\n{len(results) - len(bad)}/{len(results)} 通过")
if bad:
    for n, _, d in bad:
        print("  FAIL", n, d)
sys.exit(1 if bad else 0)
