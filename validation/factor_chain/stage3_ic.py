# -*- coding: utf-8 -*-
r"""validation/factor_chain/stage3_ic.py — 阶段三：IC 分析与分层回测

## 做什么（方案 §四）
对 `store/manifest.json` 里每个因子、每个前向周期（默认 1/5/10/20 日）计算：

1. **IC 分析**：截面 RankIC（Spearman，主口径）+ Pearson 对照，逐日序列 → IC 均值 / ICIR /
   胜率 / **Newey-West 调整 t**（朴素 t 会系统性高估显著性，方案 §4.3 点名）；
2. **分年度符号一致性**：IC 符号在不同年份翻转 ⇒ 因子存在样本期依赖（`year_flip`）；
3. **分层回测**：10 分位组均收益 + 单调性（Spearman(组序, 组均) ≥0.6 视为单调）；
4. **换手率**：top 分位成分逐期变动率（筛选标准 <50%）；
5. **收益集中度**：去掉最好 3 期后多空收益是否翻负；
6. **可执行口径缩水**：学术 IC（t 收盘→t+h 收盘）vs 可执行口径（**t+1 开盘买入**→t+h 收盘）
   —— 两者之差就是"T+1 交易"带来的缩水（方案 §4.3「可执行口径」）。

## 筛选标准（方案 §4.1）
`|IC 均值| > 0.03` 且 `分层单调` 且 `换手率 < 50%` ⇒ 进入阶段四全量回测；
未过者**不丢弃**，如实登记为淘汰并写明原因（"全灭是有效输出"）。

## 输出
`reports/stage3_ic_<ts>.json` + `.md` + `stage3_ic_latest.json`（供阶段四/五消费）

## 复算
    & $py -X utf8 validation\factor_chain\cli.py ic --horizons 1,5,10,20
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

from validation.factor_chain.common import (GATE_IC_MEAN, GATE_TURNOVER, REPORT_DIR,  # noqa: E402
                                            STORE_DIR, concentration_check, ensure_dirs,
                                            forward_return, ic_stats, layered_backtest,
                                            load_panel, now_ts, rank_ic_series, save_json,
                                            save_markdown, turnover_series)

PRIMARY_H = 20


def tradable_forward(panel: dict, horizon: int) -> pd.DataFrame:
    """**可执行口径**前向收益：t 日收盘出信号 → **t+1 开盘买入** → t+h 日收盘卖出。

    与学术口径（t 收盘→t+h 收盘）之差 = 隔夜跳空 + T+1 执行损耗 ⇒ 报告里单列缩水。
    """
    close, open_ = panel["close"], panel["open"]
    return close.shift(-int(horizon)) / open_.shift(-1) - 1.0


def _load_values(name: str) -> pd.DataFrame | None:
    p = STORE_DIR / "values" / f"{name}.parquet"
    if not p.exists():
        return None
    try:
        return pd.read_parquet(p)
    except Exception:                                            # noqa: BLE001
        return None


def run(horizons=(1, 5, 10, 20), top: int = 60, min_n: int = 20,
        primary_h: int = PRIMARY_H, progress=print) -> dict:
    ensure_dirs()
    t0 = time.time()
    man_p = STORE_DIR / "manifest.json"
    if not man_p.exists():
        return {"ok": False, "error": "store/manifest.json 不存在 —— 先跑阶段二 store"}
    man = json.loads(man_p.read_text(encoding="utf-8"))
    factors = [k for k, v in (man.get("factors") or {}).items() if v.get("stored")]
    if not factors:
        return {"ok": False, "error": "store 内无可用因子"}
    progress(f"[stage3] 待评估因子 {len(factors)} 个 × 周期 {list(horizons)}")

    panel = load_panel(stocks=int(man["panel"].get("stocks_arg", 300)))
    fwd = {int(h): forward_return(panel, int(h)) for h in horizons}
    texec = {int(h): tradable_forward(panel, int(h)) for h in horizons}
    bench = panel["ret"].mean(axis=1)                    # 全市场等权（对照组）

    rows, skipped = [], []
    for i, name in enumerate(sorted(factors), 1):
        m = _load_values(name)
        if m is None or m.empty:
            skipped.append({"factor": name, "reason": "值文件缺失/不可读"})
            continue
        m = m.astype(float)
        rec = {"factor": name, "source": (man["factors"][name] or {}).get("source", ""),
               "readable": (man["factors"][name] or {}).get("readable", ""),
               "pool_direction": (man["factors"][name] or {}).get("direction"),
               "horizons": {}}
        for h in horizons:
            h = int(h)
            st = ic_stats(m, fwd[h], horizon=h)
            if not st.get("ok"):
                rec["horizons"][str(h)] = {"ok": False, "note": st.get("note")}
                continue
            ex = rank_ic_series(m, texec[h], "spearman")
            st["ic_exec_mean"] = round(float(ex.mean()), 5) if len(ex) else None
            st["exec_shrink_pct"] = (
                round((float(ex.mean()) - st["ic_mean"]) / abs(st["ic_mean"]) * 100, 1)
                if len(ex) and st["ic_mean"] else None)
            rec["horizons"][str(h)] = st
        # 分层 + 换手 + 集中度（主周期）
        ph = int(primary_h if primary_h in [int(x) for x in horizons] else list(horizons)[-1])
        rec["layered"] = layered_backtest(m, fwd[ph])
        rec["turnover"] = turnover_series(m)
        rec["concentration"] = concentration_check(m, fwd[ph])
        rec["primary_horizon"] = ph
        hp = rec["horizons"].get(str(ph)) or {}
        icm = abs(hp.get("ic_mean") or 0.0)
        mono = abs((rec["layered"] or {}).get("monotonic_spearman") or 0.0)
        to = (rec["turnover"] or {}).get("turnover_mean")
        g_ic = icm > GATE_IC_MEAN
        g_mono = mono >= 0.6
        g_to = (to is not None and to < GATE_TURNOVER)
        g_flip = not hp.get("year_flip", True)
        rec["gates"] = {"ic_mean_gt_0.03": bool(g_ic), "layered_monotone": bool(g_mono),
                        "turnover_lt_50pct": bool(g_to), "no_year_flip": bool(g_flip)}
        rec["selected"] = bool(g_ic and g_mono and g_to)
        rec["reject_reason"] = None if rec["selected"] else ",".join(
            [k for k, v in rec["gates"].items() if not v])
        rec["rank_score"] = round(abs(hp.get("icir") or 0.0) * mono, 4)
        rows.append(rec)
        if progress and i % 25 == 0:
            progress(f"  IC 评估 {i}/{len(factors)} … {time.time()-t0:.0f}s")

    selected = sorted([r for r in rows if r["selected"]],
                      key=lambda r: -abs((r["horizons"].get(str(r["primary_horizon"])) or {})
                                         .get("icir") or 0.0))
    if top:
        selected = selected[:int(top)]
    rejected = [r for r in rows if not r["selected"]]

    # 工厂候选单独汇总（「因子」页与「工厂」页互链的判据来源）
    factory = [r for r in rows if r["source"] == "factory"]
    anchors = [r for r in rows if r["source"] == "anchor"]

    rep = {
        "ok": True, "stage": 3, "name": "IC 分析与分层回测", "ts": now_ts(),
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "horizons": [int(h) for h in horizons], "primary_horizon": int(primary_h),
        "gates": {"ic_mean_abs_gt": GATE_IC_MEAN, "turnover_lt": GATE_TURNOVER,
                  "monotonic_spearman_ge": 0.6},
        "n_factors": len(rows), "n_selected": len(selected), "n_rejected": len(rejected),
        "n_skipped": len(skipped), "skipped": skipped,
        "selected": [r["factor"] for r in selected],
        "selected_detail": [_slim(r) for r in selected],
        "factory": [_slim(r) for r in factory],
        "anchors": [_slim(r) for r in anchors],
        "rejected_summary": _reject_summary(rejected),
        "results": rows,
        "exec_shrink_note": ("ic_exec_mean = 用 t+1 开盘买入口径重算的 RankIC；"
                             "exec_shrink_pct = 相对学术口径的缩水率（负=缩水）"),
        "elapsed_sec": round(time.time() - t0, 1),
    }
    save_json(rep, REPORT_DIR / f"stage3_ic_{rep['ts']}.json")
    save_json(rep, REPORT_DIR / "stage3_ic_latest.json")
    save_markdown(render_md(rep), REPORT_DIR / f"stage3_ic_{rep['ts']}.md")
    progress(f"[stage3] 完成：{len(rows)} 因子，入选 {len(selected)}，淘汰 {len(rejected)}，"
             f"{rep['elapsed_sec']}s")
    return rep


def _slim(r: dict) -> dict:
    hp = r["horizons"].get(str(r.get("primary_horizon"))) or {}
    lay = r.get("layered") or {}
    return {"factor": r["factor"], "source": r["source"], "readable": r.get("readable", ""),
            "ic_mean": hp.get("ic_mean"), "icir": hp.get("icir"),
            "t_nw": hp.get("t_nw"), "t_naive": hp.get("t_naive"),
            "ic_exec_mean": hp.get("ic_exec_mean"), "exec_shrink_pct": hp.get("exec_shrink_pct"),
            "year_flip": hp.get("year_flip"), "ls_mean": lay.get("ls_mean"),
            "monotonic_spearman": lay.get("monotonic_spearman"),
            "turnover_mean": (r.get("turnover") or {}).get("turnover_mean"),
            "concentration_flip": (r.get("concentration") or {}).get("flips_negative"),
            "gates": r.get("gates"), "selected": r.get("selected")}


def _reject_summary(rejected: list) -> dict:
    out: dict = {}
    for r in rejected:
        for k, v in (r.get("gates") or {}).items():
            if not v:
                out[k] = out.get(k, 0) + 1
    return out


def render_md(rep: dict) -> str:
    H = rep["primary_horizon"]
    L = [f"# 阶段三 · IC 分析与分层回测（{rep['generated_at']}）", "",
         f"评估 **{rep['n_factors']}** 因子（周期 {rep['horizons']}，主周期 {H} 日）；"
         f"入选 **{rep['n_selected']}**、淘汰 **{rep['n_rejected']}**；"
         f"耗时 {rep['elapsed_sec']}s", "",
         f"筛选标准：|IC均值| > {rep['gates']['ic_mean_abs_gt']} 且 分层单调"
         f"（|Spearman| ≥ {rep['gates']['monotonic_spearman_ge']}）且 换手率 < "
         f"{rep['gates']['turnover_lt']*100:.0f}%", "",
         "## 入选因子（阶段四输入）", "",
         "| 因子 | 来源 | IC均值 | ICIR | t(NW) | t(朴素) | 可执行IC | 缩水% | 单调 | 换手 | 多空均值 |",
         "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for r in rep["selected_detail"]:
        L.append(f"| `{r['factor']}` | {r['source']} | {_f(r['ic_mean'],5)} | {_f(r['icir'],3)} | "
                 f"{_f(r['t_nw'],2)} | {_f(r['t_naive'],2)} | {_f(r['ic_exec_mean'],5)} | "
                 f"{_f(r['exec_shrink_pct'],1)} | {_f(r['monotonic_spearman'],3)} | "
                 f"{_f(r['turnover_mean'],3)} | {_f(r['ls_mean'],5)} |")
    L += ["", "## 工厂候选（「工厂」页产出，与「因子」页互链）", "",
          "| 候选 | 公式 | IC均值 | ICIR | t(NW) | 单调 | 换手 | 入选 | 淘汰原因 |",
          "|---|---|---:|---:|---:|---:|---:|---|---|"]
    for r in rep["factory"]:
        L.append(f"| `{r['factor']}` | `{r['readable']}` | {_f(r['ic_mean'],5)} | {_f(r['icir'],3)} | "
                 f"{_f(r['t_nw'],2)} | {_f(r['monotonic_spearman'],3)} | {_f(r['turnover_mean'],3)} | "
                 f"{'✅' if r['selected'] else '❌'} | {_bad(r['gates'])} |")
    L += ["", "## 池内锚点（对照）", "",
          "| 锚点 | IC均值 | ICIR | t(NW) | 单调 | 换手 | 多空均值 |", "|---|---:|---:|---:|---:|---:|---:|"]
    for r in rep["anchors"]:
        L.append(f"| `{r['factor']}` | {_f(r['ic_mean'],5)} | {_f(r['icir'],3)} | {_f(r['t_nw'],2)} | "
                 f"{_f(r['monotonic_spearman'],3)} | {_f(r['turnover_mean'],3)} | {_f(r['ls_mean'],5)} |")
    L += ["", "## 淘汰原因分布", "", "```json",
          json.dumps(rep["rejected_summary"], ensure_ascii=False, indent=1), "```", "",
          "> 口径提示：`ic_exec_mean` 用 **t+1 开盘买入** 口径重算，`exec_shrink_pct` 为相对",
          "> 学术口径（t 收盘→t+h 收盘）的缩水率；两者不可互相替代。", "",
          "> Newey-West 的 `t_nw` 与朴素 `t_naive` 并列 —— 差异即「重叠前向收益带来的",
          "> 显著性高估」。", ""]
    return "\n".join(L)


def _f(v, d=3):
    if v is None or (isinstance(v, float) and v != v):
        return "—"
    try:
        return f"{float(v):.{d}f}"
    except Exception:                                            # noqa: BLE001
        return str(v)


def _bad(g):
    if not g:
        return ""
    return ",".join(k for k, v in g.items() if not v)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    r = run()
    print(json.dumps({k: r.get(k) for k in ("n_factors", "n_selected", "n_rejected")},
                     ensure_ascii=False))
