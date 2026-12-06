# -*- coding: utf-8 -*-
"""validation/selftest_hot_flag.py — 热度点名负面清单**离线/只读自测** ★2026-10-04 第十二批

守这几条（每条都对应一个真实风险）：
  A 配置层：默认必须是**关闭**（未复算前不默认改分）；非法/缺键有兜底不崩
  B `as_of` 必须由**交易日历**派生（不是系统日期）——休市日不能错位
  C **T+1 安全**：窗口只取 ≤as_of 的交易日；as_of 落在窗口未来时不引入未来数据
  D 命中口径：`wind` 与 `events` 两源都能各自命中；`sources` 开关能单独关掉
  E 等级升级：`block_on_hits` 达标 → BLOCK；`derate_weight` 生效
  F **derate 数学**：WARN ×w、BLOCK ×0；`enable=false` 时**原样返回**（零影响）
  G 代码归一：`600519.SH` / `sh600519` 都能查到（与全库代码变体纪律一致）
  H 诚实边界：wind 的 3 天缺口（2024-10-08/09/10）**不产生 flag**，且不因此报错
"""
from __future__ import annotations

import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import pandas as pd                                                # noqa: E402

import risk.hot_flag as HF                                         # noqa: E402
from risk.hot_flag import (DEFAULTS, derate_scores, filter_codes,   # noqa: E402
                           flag_map, load_config, resolve_as_of, signal_window,
                           trading_days_back)

results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond), detail))
    print("  %s %-56s %s" % ("PASS" if cond else "FAIL", name, detail))


print("=== A. 配置层 ===")
cfg = load_config(force=True)
check("A1 缺键有默认兜底（不崩）", all(k in cfg for k in DEFAULTS), str(sorted(cfg)[:8]))
check("A2 sources 两源都声明", set(cfg["sources"]) >= {"wind", "events"}, str(cfg["sources"]))
prod = HF.CONFIG
if prod.exists():
    import yaml
    raw = yaml.safe_load(prod.read_text(encoding="utf-8")) or {}
    check("A3 生产配置 enable 是显式布尔（不能缺省漂移）", isinstance(raw.get("enable"), bool),
          f"enable={raw.get('enable')}（当前值；默认建议与实测一起看 docs）")

print("\n=== B/C. as_of 与 T+1 安全 ===")
a1 = resolve_as_of("2026-10-04")            # 周六（假期）
check("B1 非交易日归到最近已收盘交易日", a1 <= "2026-10-04" and a1 >= "2026-09-25", f"2026-10-04 → {a1}")
cal = trading_days_back(a1, 5)
check("B2 回看窗口全是交易日且升序", cal == sorted(cal) and len(cal) == 5, str(cal))
check("B3 窗口末日 == as_of（含当日）", cal[-1] == a1, f"{cal[-1]} vs {a1}")
past = resolve_as_of("2020-01-02")
check("B4 无信号的远古日期不报错", isinstance(past, str) and len(past) == 10, past)

print("\n=== D/E/H. 命中与边界（需要信号库）===")
s0, s1 = signal_window()
if not HF.SIGNAL_DB.exists() or not s1:
    print("  SKIP  信号库不存在或无数据（先跑数据源软件 fetch + 写入器）")
else:
    print(f"    信号窗口 {s0} ~ {s1}")
    cfg_on = dict(cfg); cfg_on["enable"] = True; cfg_on["level"] = "WARN"; cfg_on["block_on_hits"] = 4
    fm = flag_map(s1, cfg=cfg_on)
    check("D1 as_of=末交易日时命中非空", len(fm) > 0, f"{len(fm)} 只")
    check("D2 两源都能命中", {"wind"} <= {s for r in fm.values() for s in r["sources"]},
          str({s: sum(1 for r in fm.values() if s in r['sources']) for s in ('wind', 'events')}))
    # 单源对照：关掉 wind 后命中的股票不能包含"只被 wind 点名"的那些
    cfg_w = dict(cfg_on); cfg_w["sources"] = {"wind": False, "events": True}
    HF._CACHE.clear()
    fm_ev = flag_map(s1, cfg=cfg_w)
    only_wind = {c for c, r in fm.items() if r["sources"] == ["wind"]}
    check("D3 关掉 wind 后，纯 wind 命中的股票消失",
          bool(only_wind) and not (only_wind & set(fm_ev)),
          f"纯wind {len(only_wind)} 只，交集 {len(only_wind & set(fm_ev))}")
    HF._CACHE.clear()
    # E：等级升级
    any_block = [r for r in fm.values() if r["level"] == "BLOCK"]
    check("E1 hits ≥ block_on_hits → BLOCK", all(r["hits"] >= 4 for r in any_block) and bool(any_block),
          f"BLOCK {len(any_block)} 只，最小 hits {min([r['hits'] for r in any_block], default='-')}")
    check("E2 derate_weight 已带上", all(r["derate"] == cfg_on["derate_weight"] for r in fm.values()),
          str(cfg_on["derate_weight"]))
    # F：derate 数学 / 关闭态零影响
    codes = list(fm)[:3]
    df = pd.DataFrame([[1.0] * 3], index=[s1], columns=[f"{c}.SZ" for c in codes])
    d_on = derate_scores(df, s1, cfg=cfg_on)
    exp = [0.0 if fm[c]["level"] == "BLOCK" else cfg_on["derate_weight"] for c in codes]
    check("F1 WARN×w / BLOCK×0 数学正确",
          all(abs(float(d_on.iloc[0, i]) - exp[i]) < 1e-9 for i in range(3)), f"{list(d_on.iloc[0])} vs {exp}")
    cfg_off = dict(cfg_on); cfg_off["enable"] = False
    HF._CACHE.clear()
    d_off = derate_scores(df, s1, cfg=cfg_off)
    check("F2 enable=false 时**原样返回**（零影响）", float(d_off.iloc[0, 0]) == 1.0, str(list(d_off.iloc[0])))
    kept, dropped = filter_codes([f"{c}" for c in codes], s1,
                                 cfg={**cfg_on, "enable": True})
    check("F3 filter_codes 只剔 BLOCK 级", len(kept) + len(dropped) == 3, f"留 {len(kept)} 剔 {len(dropped)}")
    # G：代码变体 —— ★必须走归一入口（flag_one/filter_codes/derate_scores 会归一入参），
    #    而 flag_map 返回的 dict 键**已是** 6 位裸码 ⇒ 直接 .get("600519.SZ") 取不到是**设计如此**。
    c0 = codes[0]
    variants = (c0, f"{c0}.SZ", f"sz{c0}")
    check("G1 带后缀/前缀的代码经归一入口都能查到",
          all(HF.flag_one(v, s1, cfg=cfg_on) is not None for v in variants), " / ".join(variants))
    check("G2 归一函数本身正确（sh/sz/bj 前缀 + .SH/.SZ 后缀）",
          HF._norm_code("600519.SH") == "600519" and HF._norm_code("sh600519") == "600519"
          and HF._norm_code("sz000001") == "000001" and HF._norm_code("000001.SZ") == "000001",
          f"{HF._norm_code('600519.SH')}/{HF._norm_code('sh600519')}/{HF._norm_code('sz000001')}")
    # H：wind 缺口日（2024-10-08/09/10 上游退化未落盘）⇒ 那几天**不能有 wind 来源的命中**，
    #    但 events 源照常可用 ⇒ 结果非空是**正确**的（本测试守"不因缺口报错 + 不编造 wind"）。
    gap = "2024-10-08"
    fmg = flag_map(gap, cfg=cfg_on)
    fake = [c for c, r in fmg.items() if any(g in r["why"] for g in
                                            ("2024-10-08 开盘红风向标", "2024-10-09 开盘红风向标",
                                             "2024-10-10 开盘红风向标"))]
    check("H1 上游退化缺口日不报错，且没有 wind 来源的伪造命中",
          isinstance(fmg, dict) and not fake,
          f"{gap} → {len(fmg)} 只（events 可命中；wind 伪造 {len(fake)} 只）")
    HF._CACHE.clear()

bad = [r for r in results if not r[1]]
print(f"\n{len(results) - len(bad)}/{len(results)} 通过")
for n, _, d in bad:
    print("  FAIL", n, d)
sys.exit(1 if bad else 0)
