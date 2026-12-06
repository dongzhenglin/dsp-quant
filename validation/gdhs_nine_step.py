# -*- coding: utf-8 -*-
r"""validation/gdhs_nine_step.py — 股东户数因子九步入池验证（2026-12-04）

候选：
  · `gdhs_chg_pct_q`（户数环比降幅取负；越大=筹码越集中）
  · `gdhs_concentration_2q`（1 - 本期户数/前两期户数）
数据：`gdhs_full.db::gdhs`（2013+；按 ann_date PIT）。
引擎：**直接复用** `validation/levistock_nine_step.py` 的 `_engine` / 锚点 / 门槛，
      不复制实现 ⇒ T+1/成本/基准口径必然一致。

九步：①覆盖率 ②ICIR ③去重 ④组合层 T+1 ⑤分年+holdout+最差年 ⑥w 扫描 ⑦正交 ⑧容量 ⑨归档。
**不写 factor_pool.db**（研究归档；入池仍需人工评审）。

用法：
  <venv>\Scripts\python.exe -X utf8 validation\gdhs_nine_step.py --stocks 900
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import numpy as np
import pandas as pd

from backtest.bt_runner import _get_panel
from backtest.bt_report import compute_metrics
from factors.alt_data_factors import f_gdhs_chg_pct_q, f_gdhs_concentration_2q
from validation.levistock_nine_step import (
    COST, GATE_DEDUP, GATE_EXCESS, GATE_ICIR, GATE_KEEP, GATE_ORTHO,
    IC_HORIZON, REBALANCE, TOPN, _anchor_turn_low, _anchors, _by_year_excess_pp,
    _capacity, _daily_rank_ic, _engine, _load_anchor_panel, _rank, _resolve_worst_year_floor,
    _stage_b_floor, _xs_corr,
)

OUT = BASE / "output" / "factor_pool"
FACTORS = {
    "gdhs_chg_pct_q": {"cn": "股东户数环比降幅(单期)", "fn": f_gdhs_chg_pct_q, "family": "资金"},
    "gdhs_concentration_2q": {"cn": "股东户数两期集中度", "fn": f_gdhs_concentration_2q, "family": "资金"},
}


def run(args) -> dict:
    WF = _resolve_worst_year_floor(None)
    print(f"[0] 最差年下限：{WF['cfg_path']}::gates.worst_year_floor_pp={WF['cfg_value']!r} "
          f"（本次 {WF['override']}）")
    panel = _get_panel(args.stocks, args.start, args.end)
    closes, opens, highs, lows = panel["close"], panel["open"], panel["high"], panel["low"]
    codes = list(closes.columns)
    print(f"[0] 面板 {closes.shape[0]} 日 × {len(codes)} 只 / {closes.index[0]}~{closes.index[-1]}")

    ap = _load_anchor_panel(codes, args.start, args.end)
    anchors = _anchors(panel, ap)
    b_tl = _anchor_turn_low(panel, ap)
    b_start = str(closes.index[min(250, len(closes) - 2)])[:10]
    ctl = _engine(closes, opens, highs, lows, _rank(b_tl), 20, 40, b_start)
    ctl_m = compute_metrics(ctl["net"]) if ctl else {}
    ctl_ex = round(ctl.get("excess_per_period", 0) * 100, 3) if ctl else None
    gate_disc = bool(ctl_ex is not None and ctl_ex > GATE_EXCESS * 100)
    anch_eng = _engine(closes, opens, highs, lows, _rank(b_tl), TOPN, REBALANCE, b_start)
    anch_y = _by_year_excess_pp(anch_eng["net"], anch_eng["bench"]) if anch_eng else {}
    floor_eff, floor_basis, floor_src = _stage_b_floor({"worst_year_floor_pp": WF["arg"]},
                                                       min(anch_y.values(), default=None))
    print(f"[0] 对照 turn_low(40d/Top20) 超额 {ctl_ex}pp 年化 {ctl_m.get('annual_return')} "
          f"夏普 {ctl_m.get('sharpe')} ⇒ {'相对门槛' if gate_disc else '绝对口径'}")
    print(f"[0] 同口径锚点最差年 {min(anch_y.values(), default=None)}pp；生效下限 {floor_eff} ({floor_basis})")

    fwd = closes.shift(-IC_HORIZON) / closes - 1.0
    rep = {"generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "source": "gdhs_full.db::gdhs", "panel": {"stocks": len(codes), "days": int(closes.shape[0]),
                                                     "start": str(closes.index[0])[:10],
                                                     "end": str(closes.index[-1])[:10]},
           "params": {"rebalance": REBALANCE, "topn": TOPN, "ic_horizon": IC_HORIZON,
                      "cost_per_rebalance": COST * 2},
           "control": {"name": "turn_low20（40 日调仓/Top20）", "excess_per_period_pp": ctl_ex,
                       "annual_return": round(ctl_m.get("annual_return", 0), 4) if ctl_m else None,
                       "sharpe": round(ctl_m.get("sharpe", 0), 3) if ctl_m else None},
           "gate_set": {"icir": GATE_ICIR, "dedup": GATE_DEDUP, "excess_pp": GATE_EXCESS * 100,
                        "ortho": GATE_ORTHO, "keep": GATE_KEEP,
                        "worst_year_floor_pp": floor_eff, "worst_year_basis": floor_basis,
                        "worst_year_source": floor_src},
           "factors": {}}

    for name, meta in FACTORS.items():
        f = meta["fn"](panel).reindex(index=closes.index, columns=closes.columns).astype(float)
        rec = {"cn": meta["cn"], "family": meta["family"]}

        yr = pd.Index([str(d)[:4] for d in f.index])
        cov = f.notna().mean(axis=1).groupby(yr).mean()
        sig_days = int((f.abs().sum(axis=1) > 0).sum())
        rec["step1"] = {"coverage_by_year": {k: round(float(v), 4) for k, v in cov.items()},
                        "days_total": len(f), "days_with_signal": sig_days,
                        "pass": bool(len(f) >= 60 and float(cov.min()) >= 0.60 and sig_days >= 60)}

        ic = _daily_rank_ic(f, fwd)
        icir = float(ic.mean() / ic.std()) if len(ic) > 5 and ic.std() > 0 else float("nan")
        t = float(ic.mean() / (ic.std() / np.sqrt(len(ic)))) if len(ic) > 5 and ic.std() > 0 else float("nan")
        by_y = {}
        for y, g in ic.groupby(pd.Index([str(d)[:4] for d in ic.index])):
            by_y[y] = {"icir": round(float(g.mean() / g.std()), 3) if g.std() > 0 else None, "n": len(g)}
        signs = [v["icir"] for v in by_y.values() if v["icir"] is not None]
        flip = bool(signs and max(signs) > 0 > min(signs))
        direction = 1 if (icir == icir and icir >= 0) else -1
        rec["step2"] = {"ic_mean": round(float(ic.mean()), 4), "icir": round(icir, 3) if icir == icir else None,
                        "t": round(t, 2) if t == t else None, "by_year": by_y,
                        "year_flip": flip, "direction": direction,
                        "pass": bool(icir == icir and abs(icir) > GATE_ICIR and not flip)}

        ded = {a: _xs_corr(f, anchors[a]) for a in anchors}
        worst = max((abs(v) for v in ded.values() if v == v), default=float("nan"))
        rec["step3"] = {"corr": {k: (round(v, 3) if v == v else None) for k, v in ded.items()},
                        "max_abs_corr": round(worst, 3) if worst == worst else None,
                        "pass": bool(worst == worst and worst <= GATE_DEDUP)}

        fr = _rank(f)
        fs = fr * (1 if direction > 0 else -1)
        eng = _engine(closes, opens, highs, lows, fs, TOPN, REBALANCE, b_start)
        m = compute_metrics(eng["net"]) if eng else {}
        rec["step4"] = {"excess_per_period_pp": round(eng.get("excess_per_period", 0) * 100, 3) if eng else None,
                        "excess_median_pp": round(eng.get("excess_median_per_period", 0) * 100, 3) if eng else None,
                        "annual_return": round(m.get("annual_return", 0), 4) if m else None,
                        "sharpe": round(m.get("sharpe", 0), 3) if m else None,
                        "max_drawdown": round(m.get("max_drawdown", 0), 4) if m else None,
                        "n_rebalance": eng.get("n_reb") if eng else None,
                        "pass": bool(eng and (eng["excess_per_period"] > GATE_EXCESS if gate_disc
                                              else (m.get("annual_return", 0) > 0 and m.get("sharpe", 0) > 0.5)))}

        yearly = {}
        if eng:
            for y, g in eng["net"].groupby(pd.Index([str(d)[:4] for d in eng["net"].index])):
                bb = eng["bench"].reindex(g.index)
                yearly[y] = {"excess_pp": round(float((1 + g).prod() - (1 + bb).prod()) * 100, 2),
                             "days": int(len(g))}
        hold = yearly.get("2026", {}).get("excess_pp")
        ins = [v["excess_pp"] for y, v in yearly.items() if y != "2026"]
        base = float(np.mean(ins)) if ins else float("nan")
        keep = (hold / base) if (hold is not None and base == base and base > 0) else None
        worst_y = min(yearly, key=lambda y: yearly[y]["excess_pp"]) if yearly else None
        worst_pp = yearly[worst_y]["excess_pp"] if worst_y else None
        rec["step5"] = {"by_year": yearly, "holdout_2026_pp": hold,
                        "in_sample_mean_pp": round(base, 2) if base == base else None,
                        "keep_rate": round(keep, 3) if keep is not None else None,
                        "worst_year": worst_y, "worst_year_pp": worst_pp,
                        "worst_year_floor_pp": floor_eff, "worst_year_basis": floor_basis,
                        "worst_year_ok": bool(worst_pp is not None and (floor_eff is None or worst_pp >= floor_eff)),
                        "pass": bool(hold is not None and hold > 0
                                     and (floor_eff is None or (worst_pp is not None and worst_pp >= floor_eff))
                                     and (keep is None or keep >= GATE_KEEP))}

        tl = _rank(b_tl)
        wscan = {}
        for w in [round(x * 0.1, 1) for x in range(11)]:
            sc = w * fs + (1 - w) * tl
            e = _engine(closes, opens, highs, lows, sc, TOPN, REBALANCE, b_start)
            wscan[str(w)] = round(e.get("excess_per_period", 0) * 100, 3) if e else None
        plate = [float(k) for k, v in wscan.items() if v is not None and v > GATE_EXCESS * 100]
        pos = [v for k, v in wscan.items() if v is not None and float(k) > 0]
        best_pos = max(pos) if pos else None
        base0 = wscan.get("0.0")
        plate_pos = [k for k in plate if k > 0]
        rec["step6"] = {"w_excess_pp": wscan, "platform_w": plate, "platform_w_positive": plate_pos,
                        "anchor_w0_pp": base0, "best_positive_w_pp": best_pos,
                        "dilutes_anchor": bool(base0 is not None and best_pos is not None and best_pos <= base0),
                        "pass": bool(len(plate_pos) >= 3 and best_pos is not None and base0 is not None
                                     and best_pos > base0)}

        ortho = _xs_corr(f, anchors["turn_low20"])
        rec["step7"] = {"corr_turn_low": round(ortho, 3) if ortho == ortho else None,
                        "pass": bool(ortho == ortho and abs(ortho) < GATE_ORTHO)}

        cap = _capacity(closes, opens, highs, fs, TOPN)
        rec["step8"] = {**cap, "pass": bool(cap.get("unbuyable_ratio") is None
                                            or cap["unbuyable_ratio"] <= 0.35)}

        gates = {f"step{i}": rec[f"step{i}"]["pass"] for i in range(1, 9)}
        rec["gates"] = gates
        abs_ok = bool((rec["step4"].get("annual_return") or 0) > 0 and (rec["step4"].get("sharpe") or 0) > 0.5)
        rec["verdict"] = ("✅通过（candidate；可进人工评审）" if all(gates.values())
                          else ("🟡观察（ICIR 达标 + 绝对口径达标，但组合层/分年未过）"
                                if (gates.get("step2") and abs_ok) else "❌淘汰"))
        rec["absolute_ok"] = abs_ok
        rep["factors"][name] = rec
        print(f"  {name:<24} ICIR={rec['step2']['icir']} 去重={rec['step3']['max_abs_corr']} "
              f"超额/期={rec['step4']['excess_per_period_pp']}pp 年化={rec['step4']['annual_return']} "
              f"夏普={rec['step4']['sharpe']} 正交={rec['step7']['corr_turn_low']} → {rec['verdict']}")

    OUT.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    jp = OUT / f"gdhs_nine_step_{ts}.json"
    jp.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[9] 归档 {jp}")
    return rep


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stocks", type=int, default=900)
    ap.add_argument("--start", default="2020-06-01")
    ap.add_argument("--end", default="2026-12-04")
    args = ap.parse_args()
    run(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
