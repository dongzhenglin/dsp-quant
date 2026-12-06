# -*- coding: utf-8 -*-
r"""validation/factor_chain/stage4_backtest.py — 阶段四：全量数据回测

## 做什么（方案 §五）
对阶段三入选的因子（以及指定的工厂候选）跑**组合层 T+1 全量回测**：

* **执行口径**：信号日 t 收盘选股 → **t+1 开盘买入**（`bt_runner._period_backtest`）；
  一字板涨停（open≈high）**买不进剔除**；跌停封死（open≈low）卖不出、出场顺延；
* **成本**：佣金万2.6（双边）+ 印花税 0.05%（卖出）+ 滑点 0.1%（`COST` 单边，按实际调仓次数摊销）；
* **基准**：全市场等权（`closes.pct_change().mean(axis=1)`）；
* **偏离成本**：每期净超额 = 策略期收益 − 基准期收益（唯一裁决口径，与九步链/工厂同源）；
* **归档**：`output/backtest_archive/bt_factorchain_<factor>_<ts>.json`（前端 /backtest 可见），
  分类 `category="因子链"`，含净值/回撤/指标/口径披露；
* **结论分级**：`bt_report.grade_verdict`（✅有效 = 年化>0 且夏普>0.5 / 🟡观察 / ❌无效）。

★**方向**：按阶段三的 IC 符号定向（`score = 因子值 × sign(IC)`），**并如实披露**
  "定向用了全样本 IC" —— 这是标准做法但含样本内信息；阶段五的 Walk-Forward
  会在**训练窗口内重新选方向**，那才是无泄漏的检验。

## 复算
    & $py -X utf8 validation\factor_chain\cli.py backtest --topn 20 --rebalance 20
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from backtest.bt_report import archive, compute_metrics, grade_verdict   # noqa: E402
from validation.factor_chain.common import (COST_ONE_WAY, OUT_DIR, REPORT_DIR, STORE_DIR,  # noqa: E402
                                            ensure_dirs, eval_window, load_panel, now_ts,
                                            panel_bt, save_json, save_markdown)

DEFAULT_TOPN = 20
DEFAULT_REBALANCE = 20


def combo_run(panel: dict, score: pd.DataFrame, topn: int, rebalance: int,
              start: str) -> dict:
    """组合层 T+1 单因子回测（复用九步链 `_engine`，不复制代码 ⇒ 口径不分叉）"""
    from validation.levistock_nine_step import _engine
    return _engine(panel["close"], panel["open"], panel["high"], panel["low"],
                   score, int(topn), int(rebalance), str(start))


def _annual_by_year(net: pd.Series, bench: pd.Series) -> dict:
    out = {}
    yrs = pd.Index([str(d)[:4] for d in net.index])
    for y, g in net.groupby(yrs):
        b = bench.reindex(g.index)
        out[str(y)] = {"excess_pp": round(float((1 + g).prod() - (1 + b).prod()) * 100, 3),
                       "net_pp": round(float((1 + g).prod() - 1) * 100, 3), "n": int(len(g))}
    return out


def _capacity(panel: dict, score: pd.DataFrame, topn: int, rebalance: int,
              warmup: int = 60) -> dict:
    """容量/可交易性：入选股在买入日"一字板买不进"占比（≤0.35 为过）"""
    closes, opens, highs = panel["close"], panel["open"], panel["high"]
    locked = n_pick = 0
    for pos in range(warmup, len(closes.index) - 1, int(rebalance)):
        sc = score.iloc[pos].dropna()
        if len(sc) < topn:
            continue
        picks = sc.nlargest(topn).index
        bo = opens.iloc[pos + 1].reindex(picks)
        bh = highs.iloc[pos + 1].reindex(picks)
        m = bo.notna() & bh.notna()
        locked += int((bo[m] >= bh[m] - 1e-9).sum())
        n_pick += int(m.sum())
    return {"picks": n_pick, "unbuyable": locked,
            "unbuyable_ratio": round(locked / n_pick, 4) if n_pick else None}


def _tie_ratio(score: pd.DataFrame, topn: int, step: int, warmup: int = 60) -> float:
    from factors.factory.panel import tie_ratio
    return tie_ratio(score, topn, step=step, warmup=warmup)


def run(topn: int = DEFAULT_TOPN, rebalance: int = DEFAULT_REBALANCE,
        names: list | None = None, list_only: bool = False, dry_run: bool = False,
        progress=print) -> dict:
    ensure_dirs()
    t0 = time.time()
    man_p = STORE_DIR / "manifest.json"
    ic_p = REPORT_DIR / "stage3_ic_latest.json"
    if not man_p.exists():
        return {"ok": False, "error": "先跑阶段二 store"}
    man = json.loads(man_p.read_text(encoding="utf-8"))
    ic = json.loads(ic_p.read_text(encoding="utf-8")) if ic_p.exists() else {}
    if names:
        todo = list(names)
    else:
        todo = list(ic.get("selected") or [])
    if not todo:
        return {"ok": False, "error": "无可回测因子（阶段三无入选，或 --names 未给）"}

    panel = load_panel(stocks=int(man["panel"].get("stocks_arg", 300)))
    win, b_start = eval_window(panel)
    pbt = {k: v.loc[win] for k, v in panel_bt(panel).items()}
    progress(f"[stage4] 面板窗口 {win[0]} ~ {win[-1]}（{len(win)} 日）；组合层买入自 {b_start}；"
             f"调仓 {rebalance} 日 / Top{topn}")

    icmap = {r["factor"]: r for r in (ic.get("results") or [])}
    rows = []
    for i, name in enumerate(todo, 1):
        p = STORE_DIR / "values" / f"{name}.parquet"
        if not p.exists():
            rows.append({"factor": name, "ok": False, "error": "值文件缺失"})
            continue
        m = pd.read_parquet(p).astype(float).loc[win]
        st = icmap.get(name) or {}
        hp = (st.get("horizons") or {}).get(str(st.get("primary_horizon", 20))) or {}
        sign = 1.0 if (hp.get("ic_mean") or 0) >= 0 else -1.0
        score = m * sign
        eng = combo_run(pbt, score, int(topn), int(rebalance), b_start)
        if not eng:
            rows.append({"factor": name, "ok": False, "error": "引擎返回空（样本不足）"})
            continue
        net, bench = eng["net"], eng["bench"]
        met = compute_metrics(net)
        mbench = compute_metrics(bench)
        verdict = grade_verdict(met)
        cap = _capacity(pbt, score, int(topn), int(rebalance))
        tie = _tie_ratio(score, int(topn), int(rebalance))
        by_year = _annual_by_year(net, bench)
        rec = {
            "factor": name, "ok": True, "source": (man["factors"].get(name) or {}).get("source", ""),
            "readable": (man["factors"].get(name) or {}).get("readable", ""),
            "direction_sign": int(sign), "topn": int(topn), "rebalance": int(rebalance),
            "window": [str(win[0]), str(win[-1])],
            "metrics": {k: (round(float(v), 6) if isinstance(v, (int, float)) else v)
                        for k, v in met.items()},
            "bench_metrics": {k: (round(float(v), 6) if isinstance(v, (int, float)) else v)
                              for k, v in mbench.items()},
            "excess_per_period_pp": round(float(eng["excess_per_period"]) * 100, 4),
            "excess_total_pp": round(float(eng["excess_total"]) * 100, 3),
            "n_rebalances": int(eng["n_reb"]),
            "by_year": by_year,
            "capacity": cap,
            "tie_ratio": round(float(tie), 3) if tie == tie else None,
            "degenerate": bool(tie == tie and tie > 3.0),
            "verdict": verdict,
        }
        rows.append(rec)
        # ★落盘逐日净值：阶段五（Deflated Sharpe / White's Reality Check）要按"试验"并用
        #   真实日收益序列做自助抽样 —— 不落盘就只能重跑组合层，代价高且结论可能分叉。
        try:
            rd = STORE_DIR / "returns"
            rd.mkdir(parents=True, exist_ok=True)
            pd.DataFrame({"net": net, "bench": bench.reindex(net.index)}).to_parquet(
                rd / f"{_slug(name)}.parquet", compression="zstd")
        except Exception as e:                                   # noqa: BLE001
            rec["returns_error"] = f"{type(e).__name__}: {e}"[:150]
        progress(f"  [{i}/{len(todo)}] {name:<18} 年化 {met['annual_return']*100:+6.2f}% "
                 f"夏普 {met['sharpe']:+.2f} 回撤 {met['max_drawdown']*100:+6.1f}% "
                 f"净超额/期 {rec['excess_per_period_pp']:+.3f}pp → {verdict}")
        if list_only or dry_run:
            continue
        # 归档（前端 /backtest 历史记录可见）
        try:
            archive(net, params={"name": f"因子链 · {name}", "factor": name,
                                 "topn": topn, "rebalance": rebalance,
                                 "direction_sign": int(sign), "window": rec["window"]},
                    metrics=met, benchmark=bench,
                    name=f"factorchain_{_slug(name)}", category="因子链",
                    factors=[name], verdict=verdict, save_html=False)
        except Exception as e:                                   # noqa: BLE001
            rec["archive_error"] = f"{type(e).__name__}: {e}"[:150]

    ok_rows = [r for r in rows if r.get("ok")]
    n_valid = sum(1 for r in ok_rows if r["verdict"] == "有效")
    n_obs = sum(1 for r in ok_rows if r["verdict"] == "观察")
    n_inv = sum(1 for r in ok_rows if r["verdict"] == "无效")
    rep = {
        "ok": bool(ok_rows), "stage": 4, "name": "全量数据回测", "ts": now_ts(),
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "topn": int(topn), "rebalance": int(rebalance),
        "combo_buy_from": b_start, "window": [str(win[0]), str(win[-1])],
        "n": len(rows), "n_valid": n_valid, "n_observe": n_obs, "n_invalid": n_inv,
        "cost_one_way": COST_ONE_WAY,
        "ranked": sorted([_slim(r) for r in ok_rows],
                         key=lambda r: -(r.get("sharpe") or -9)),
        "results": rows,
        "boundaries": [
            "T+1 开盘执行 / 一字板买不进剔除 / 跌停封死不卖 / 成本按实际调仓次数摊销",
            "基准 = 全市场等权（非沪深300）",
            "方向按阶段三 IC 符号定向（含全样本信息）—— 无泄漏检验见阶段五 Walk-Forward",
            "股票池 2020-12 流通市值（含事后信息，非 point-in-time）",
            "并列比 > 3 ⇒ 组合层数字不构成证据（退化成按代码序取前 N）",
        ],
        "elapsed_sec": round(time.time() - t0, 1),
    }
    save_json(rep, REPORT_DIR / f"stage4_backtest_{rep['ts']}.json")
    save_json(rep, REPORT_DIR / "stage4_backtest_latest.json")
    save_markdown(render_md(rep), REPORT_DIR / f"stage4_backtest_{rep['ts']}.md")
    progress(f"[stage4] 完成：{len(ok_rows)} 个回测，✅{n_valid} / 🟡{n_obs} / ❌{n_inv}，"
             f"{rep['elapsed_sec']}s")
    return rep


def _slug(name: str) -> str:
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in str(name))[:48]


def _slim(r: dict) -> dict:
    m = r.get("metrics") or {}
    return {"factor": r["factor"], "source": r.get("source"), "verdict": r.get("verdict"),
            "annual_return": m.get("annual_return"), "sharpe": m.get("sharpe"),
            "max_drawdown": m.get("max_drawdown"), "calmar": m.get("calmar"),
            "win_rate": m.get("win_rate"), "final_nav": m.get("final_nav"),
            "excess_per_period_pp": r.get("excess_per_period_pp"),
            "excess_total_pp": r.get("excess_total_pp"),
            "unbuyable_ratio": (r.get("capacity") or {}).get("unbuyable_ratio"),
            "tie_ratio": r.get("tie_ratio"), "degenerate": r.get("degenerate"),
            "n_rebalances": r.get("n_rebalances"), "direction_sign": r.get("direction_sign"),
            "by_year": r.get("by_year")}


def render_md(rep: dict) -> str:
    L = [f"# 阶段四 · 全量数据回测（{rep['generated_at']}）", "",
         f"窗口 **{rep['window'][0]} ~ {rep['window'][1]}**（组合层买入自 {rep['combo_buy_from']}）· "
         f"调仓 **{rep['rebalance']} 交易日** · Top**{rep['topn']}** · "
         f"单边成本 {rep['cost_one_way']*100:.2f}%", "",
         f"✅ 有效 **{rep['n_valid']}** / 🟡 观察 **{rep['n_observe']}** / ❌ 无效 "
         f"**{rep['n_invalid']}** / 共 {rep['n']}；耗时 {rep['elapsed_sec']}s", "",
         "## 分级结果（按夏普排序）", "",
         "| 因子 | 来源 | 年化 | 夏普 | 回撤 | 卡玛 | 胜率 | 期末净值 | 净超额/期 | 一字板不可买 | 并列比 | 判定 |",
         "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|:--:|"]
    for r in rep["ranked"]:
        L.append(f"| `{r['factor']}` | {r['source']} | {_p(r['annual_return'])} | {_n(r['sharpe'],2)} | "
                 f"{_p(r['max_drawdown'])} | {_n(r['calmar'],2)} | {_p(r['win_rate'])} | "
                 f"{_n(r['final_nav'],3)} | {_n(r['excess_per_period_pp'],3)}pp | "
                 f"{_p(r['unbuyable_ratio'])} | {_n(r['tie_ratio'],2)} | {r['verdict']} |")
    L += ["", "## 分年度净超额（pp）", "",
          "| 因子 | " + " | ".join(sorted({y for r in rep["ranked"] for y in (r.get("by_year") or {})}))
          + " |",
          "|---|" + "---:|" * len({y for r in rep["ranked"] for y in (r.get("by_year") or {})})]
    years = sorted({y for r in rep["ranked"] for y in (r.get("by_year") or {})})
    for r in rep["ranked"]:
        by = r.get("by_year") or {}
        L.append(f"| `{r['factor']}` | " + " | ".join(
            _n((by.get(y) or {}).get("excess_pp"), 2) for y in years) + " |")
    L += ["", "## 口径与边界（与结论同页，勿删）", ""]
    for b in rep["boundaries"]:
        L.append(f"- {b}")
    L.append("")
    return "\n".join(L)


def _p(v):
    return "—" if v is None else f"{float(v)*100:+.2f}%"


def _n(v, d=3):
    return "—" if v is None else f"{float(v):.{d}f}"


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    r = run()
    print(json.dumps({k: r.get(k) for k in ("n", "n_valid", "n_observe", "n_invalid")},
                     ensure_ascii=False))
