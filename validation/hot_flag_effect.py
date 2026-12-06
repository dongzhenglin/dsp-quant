# -*- coding: utf-8 -*-
"""validation/hot_flag_effect.py — 「热度点名」负面清单的**组合层效果**复算 ★2026-10-04 第十二批

## 为什么单独一个脚本
`validation/levistock_nine_step.py` 回答的是"这些信号**能不能当多头选股因子**"（结论：0/6，不能）。
本脚本回答另一个问题：**把它当负面清单（回避/减配）接到风控层，到底有没有用？**
—— 这是**决定 `config/negative_list.yaml::enable` 默认值**的唯一依据，不能靠"ICIR 显著"就默认改分。

## 三种用法 × 三类策略
* 用法：`base`（不干预）/ `exclude_block`（剔除 BLOCK）/ `derate`（WARN×0.5、BLOCK×0）
* 策略：
  1. **M_动量**：近 20 日涨幅最高 TopN（**热度点名的集中地**——被点名的多是强势股）
  2. **M_点名**：直接按"被点名强度"选股（把负面清单当正向用，**预期为负**，作为证伪对照）
  3. **D_低换手**：本仓主力防守策略 `turn_low`（40 日调仓 / Top20）
* 每个 rebalance 日 t 用**该日为止**的窗口算 flag（T+1 安全：flag 在 t 收盘可知，买在 t+1 开盘）。

## 复算（同一引擎：`bt_runner._period_backtest`，T+1 开盘 + 一字板过滤 + 跌停封死不卖 + 成本）
    <venv>\\Scripts\\python.exe -X utf8 validation\\hot_flag_effect.py
    ... --stocks 300 --topn 20 --rebalance 20
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import numpy as np                                                    # noqa: E402
import pandas as pd                                                   # noqa: E402

from backtest.bt_runner import _get_panel                             # noqa: E402
from backtest.bt_report import compute_metrics                        # noqa: E402
from risk.hot_flag import flag_map, load_config, resolve_as_of, signal_window  # noqa: E402
from validation.levistock_nine_step import (_anchor_turn_low, _engine, _load_anchor_panel,  # noqa: E402
                                            _rank, _tie_ratio)

OUT = BASE / "output" / "factor_pool"


def _rebalance_positions(n: int, rebalance: int) -> list:
    """与 `bt_runner._period_backtest` 的调仓位置保持**逐位一致**（否则用法与引擎不同步）。"""
    pos = list(range(60, n, rebalance))
    if pos and pos[-1] < n - 1:
        pos.append(n - 1)
    return pos


def _apply(score: pd.DataFrame, positions: list, index: pd.Index,
           variant: str, cfg: dict) -> pd.DataFrame:
    """按每个调仓日自己的 flag 改写打分（其余行不动）。"""
    out = score.copy()
    detail = []
    for p in positions[:-1]:
        d = str(index[p])[:10]
        fm = flag_map(d, cfg=cfg)
        if not fm:
            detail.append({"date": d, "flagged": 0})
            continue
        cols = [c for c in out.columns if str(c)[:6] in fm]
        if variant == "exclude_block":
            drop = [c for c in cols if fm[str(c)[:6]]["level"] == "BLOCK"]
            if drop:
                out.loc[index[p], drop] = np.nan          # NaN 不参与 nlargest ⇒ 等价剔除
            detail.append({"date": d, "flagged": len(fm), "excluded": len(drop)})
        elif variant == "derate":
            for c in cols:
                w = 0.0 if fm[str(c)[:6]]["level"] == "BLOCK" else float(cfg.get("derate_weight", 0.5))
                out.loc[index[p], c] = out.loc[index[p], c] * w
            detail.append({"date": d, "flagged": len(fm), "derated": len(cols)})
        else:
            detail.append({"date": d, "flagged": len(fm)})
    return out, detail


def run(args) -> dict:
    cfg_all = load_config(force=True)
    cfg = dict(cfg_all)
    cfg["enable"] = True                                   # 复算时强制开启（生产默认仍是配置值）
    print(f"[0] 负面清单：lookback={cfg['lookback_days']} level={cfg['level']} "
          f"block_on_hits={cfg['block_on_hits']} derate={cfg['derate_weight']} "
          f"sources={cfg['sources']}（生产默认 enable={cfg_all.get('enable')}）")

    end = args.end or ""
    panel = _get_panel(args.stocks, args.start, end or "2026-09-30")
    # ★★**评估窗口必须对齐到 flag 可得窗口**（与九步链同一纪律，否则结论不可信）：
    #   窗口外没有 flag ⇒ 打分全 0/全并列 ⇒ `nlargest` 退化成"按代码序取前 N"。
    #   做法：留 60 个交易日热身（引擎的 warmup），让**第一次调仓正好落在信号窗口起点**。
    sig_start, sig_end = signal_window()
    all_idx = list(panel["close"].index)
    if sig_start:
        before = [d for d in all_idx if str(d)[:10] < sig_start]
        keep_from = max(0, len(before) - 60)          # 热身 60 日
        keep = all_idx[keep_from:]
    else:
        keep = all_idx
    panel = {k: v.loc[keep] for k, v in panel.items()}
    closes, opens, highs, lows = panel["close"], panel["open"], panel["high"], panel["low"]
    ap = _load_anchor_panel(list(closes.columns), args.start, end or "2026-09-30")
    ap = {k: v.loc[keep] for k, v in ap.items()}
    idx = list(closes.index)
    positions = _rebalance_positions(len(idx), args.rebalance)
    start_iso = str(idx[min(61, len(idx) - 1)])[:10]
    print(f"    flag 可得窗口 {sig_start} ~ {sig_end}；评估 {str(idx[positions[0]])[:10]} ~ "
          f"{str(idx[-1])[:10]}（{len(idx)} 日，含 60 日热身）")
    print(f"    面板 {closes.shape[0]} 日 × {closes.shape[1]} 只；调仓 {len(positions) - 1} 次；买自 {start_iso}")

    # 三类策略打分（大=好）
    ret20 = closes / closes.shift(20) - 1.0
    hyp = pd.DataFrame(0.0, index=closes.index, columns=closes.columns)
    for p in positions[:-1]:
        d = str(idx[p])[:10]
        for c in hyp.columns:
            r = flag_map(d, cfg=cfg).get(str(c)[:6])
            if r:
                hyp.loc[idx[p], c] = float(r["hits"])
    strategies = {
        "M_动量20": _rank(ret20),
        "M_点名强度": _rank(hyp),
        "D_低换手": _rank(_anchor_turn_low(panel, ap)),
    }
    reb = {"M_动量20": args.rebalance, "M_点名强度": args.rebalance, "D_低换手": 40}

    rep = {"generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "config": {k: cfg.get(k) for k in ("lookback_days", "level", "min_hits", "derate_weight",
                                              "block_on_hits", "sources")},
           "production_default_enable": bool(cfg_all.get("enable")),
           "params": {"stocks": len(closes.columns), "topn": args.topn, "start": start_iso},
           "variants": {}}

    for sname, sc in strategies.items():
        rep["variants"][sname] = {}
        print(f"\n[{sname}] rebalance={reb[sname]}  top{args.topn}")
        for variant in ("base", "exclude_block", "derate"):
            sc2, detail = _apply(sc, positions, closes.index, variant, cfg)
            tr = _tie_ratio(sc2.loc[idx[positions[0]]:], args.topn) if variant != "base" else \
                _tie_ratio(sc.loc[idx[positions[0]]:], args.topn)
            e = _engine(closes, opens, highs, lows, sc2, args.topn, reb[sname], start_iso)
            m = compute_metrics(e["net"]) if e else {}
            nflag = int(np.mean([d.get("flagged", 0) for d in detail])) if detail else 0
            nact = int(np.mean([d.get("excluded", d.get("derated", 0)) for d in detail])) if detail else 0
            rep["variants"][sname][variant] = {
                "excess_per_period_pp": round(e.get("excess_per_period", 0) * 100, 3) if e else None,
                "annual_return": round(m.get("annual_return", 0), 4) if m else None,
                "sharpe": round(m.get("sharpe", 0), 3) if m else None,
                "max_drawdown": round(m.get("max_drawdown", 0), 4) if m else None,
                "avg_flagged_per_rebalance": nflag, "avg_actioned": nact,
                "tie_ratio": round(tr, 2) if tr == tr else None,
            }
            r = rep["variants"][sname][variant]
            print(f"   {variant:<14} 每期净超额 {r['excess_per_period_pp']:>7}pp  年化 "
                  f"{(r['annual_return'] or 0):>7.2%}  夏普 {r['sharpe']:>6}  回撤 {r['max_drawdown']:>7}  "
                  f"| 均命中 {nflag} 只 / 均动作 {nact} 只")

    # 结论表：Δ(相对 base)
    print("\n=== Δ（相对 base，每期净超额 pp）===")
    summ = {}
    for sname, vs in rep["variants"].items():
        b = vs["base"]["excess_per_period_pp"]
        d1 = round(vs["exclude_block"]["excess_per_period_pp"] - b, 3)
        d2 = round(vs["derate"]["excess_per_period_pp"] - b, 3)
        summ[sname] = {"base": b, "exclude_block_delta": d1, "derate_delta": d2}
        print(f"  {sname:<12} base {b:>7}pp | 剔除BLOCK Δ {d1:>7}pp | 减配 Δ {d2:>7}pp")
    rep["summary"] = summ

    OUT.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    p = OUT / f"hot_flag_effect_{ts}.json"
    p.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n归档：{p}")
    return rep


def main() -> int:
    a = argparse.ArgumentParser(description="热度点名负面清单的组合层效果复算")
    a.add_argument("--stocks", type=int, default=300)
    a.add_argument("--topn", type=int, default=20)
    a.add_argument("--rebalance", type=int, default=20)
    a.add_argument("--start", default="2024-01-01")
    a.add_argument("--end", default="")
    return 0 if run(a.parse_args()) else 2


if __name__ == "__main__":
    sys.exit(main())
