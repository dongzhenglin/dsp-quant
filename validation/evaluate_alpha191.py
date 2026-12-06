# -*- coding: utf-8 -*-
"""validation/evaluate_alpha191.py — Alpha191 因子批量评估（九步链「测」环节 · 分批断点）

为什么单独一个模块
  validation/factor_evaluator.py 只认 factors.factor_engine.FACTOR_FUNCS（单序列 close_only），
  而 189 个可算 Alpha191 里仅 49 个是 close_only；其余 140 个需要 open/high/low/vwap/amount，
  通用评估器会「未注册，跳过」→ lifecycle 解析不到评分，还会把状态误打成 retired。
  本模块用 factors.alpha191.engine 的全字段面板逐因子计算，复用同一套评分卡，
  **按批次**写回内部因子池注册表（data/cache/factor_pool.db），可随时中断/续跑。

口径
  面板  bars.db qfq，2019-01-01 起（turn 2019+ 可用）；按 bar_meta 完整度取前 --n-codes 只
  标签  月末收盘 → T+20 日收盘收益（与 factor_evaluator 同口径）
  评分  validation.factor_evaluator.score_card：IC40 + 单调20 + 多空20 + 换手10 + 时序10
  方向  按 RankIC 符号写回 registry.direction（+1 正向 / -1 反向）
  状态  score≥65 active / ≥40 candidate / <40 retired（与 lifecycle.evaluate_factor 阈值一致）

批次与断点
  --batch-size 每批因子数（默认 20）；每批写 logs/alpha191_eval_progress.json 并刷新报告
  已评估（score 非空）默认跳过；--force 强制重评；--ids 指定子集

用法
  python validation/evaluate_alpha191.py                        # 全量 189，20/批
  python validation/evaluate_alpha191.py --batch-size 10 --n-codes 600
  python validation/evaluate_alpha191.py --ids alpha191_001,alpha191_002 --force
  python validation/evaluate_alpha191.py --status
"""
from __future__ import annotations

import argparse
import io
import json
import sys
import time
import warnings
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

warnings.filterwarnings("ignore")
# GBK 控制台下 print 中文/符号不崩
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from data.cache import DailyCache                                    # noqa: E402
from factors.pool.registry import FactorRegistry                     # noqa: E402
from factors.alpha191 import engine                                  # noqa: E402
from validation.m3_validate import build_forward_returns, ic_analysis  # noqa: E402
from validation.factor_evaluator import (                            # noqa: E402
    factor_turnover, layered_backtest, score_card, temporal_stability,
)

PROGRESS = BASE / "logs" / "alpha191_eval_progress.json"
START_DEFAULT = "2019-01-01"
HORIZON = 20


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def _month_ends(index) -> list:
    ym = pd.Series(list(index)).astype(str).str[:7]
    return [str(x)[:10] for x in pd.Series(list(index)).groupby(ym).max().tolist()]


def evaluate_one(fid: str, panel: dict, labels: dict, month_ends: list) -> dict:
    """单因子评估 → {score, status, direction, detail}。任何异常都吞掉并标 failed。"""
    f = engine.compute(fid, panel)
    f_m = f.reindex(month_ends)
    panel_f = {code: pd.DataFrame({fid: f_m[code]}) for code in f_m.columns}
    ic_res = ic_analysis(panel_f, labels, fid)
    layer = layered_backtest(panel_f, fid, f_m, labels)
    turnover = factor_turnover(f_m)
    temporal = temporal_stability(ic_res)
    sc = score_card(ic_res, layer, turnover, None, None, temporal, direction=1)
    score = float(sc["score"])
    if ic_res is None:
        score = 0.0
        status = "candidate"
        reason = "IC 样本不足（<6 个月）"
    else:
        status = "active" if score >= 65 else ("candidate" if score >= 40 else "retired")
        reason = sc["verdict"]
    rk = (ic_res or {}).get("rank_ic_mean") or 0.0
    direction = 1 if rk >= 0 else -1
    detail = {
        "scorecard": sc, "ic": ic_res, "layer": layer,
        "turnover": None if (turnover is None or (isinstance(turnover, float) and np.isnan(turnover))) else round(turnover, 4),
        "temporal": temporal, "verdict": sc["verdict"], "reason": reason,
        "engine": "alpha191", "horizon": HORIZON,
        # 顶层冗余键：兼容既有消费方（factor_dash / 净化 / 风控层）按 detail.get("icir120") 读取
        "icir120": (ic_res or {}).get("icir"),
        "rank_ic_mean": (ic_res or {}).get("rank_ic_mean"),
        "ic_win_rate": (ic_res or {}).get("ic_win_rate"),
        "n_months": (ic_res or {}).get("n_months"),
        "ls_t": (layer or {}).get("ls_t"),
    }
    return {"score": round(score, 1), "status": status, "direction": direction, "detail": detail}


def _save_progress(state: dict) -> None:
    state["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        PROGRESS.parent.mkdir(parents=True, exist_ok=True)
        PROGRESS.write_text(json.dumps(state, ensure_ascii=False, default=str), encoding="utf-8")
    except Exception:
        pass


def show_status(reg: FactorRegistry) -> None:
    fs = reg.list_factors()
    ax = [f for f in fs if str(f["name"]).startswith("alpha191_")]
    ev = [f for f in ax if f.get("score") is not None]
    by = {}
    for f in ax:
        by[f["status"]] = by.get(f["status"], 0) + 1
    print(f"Alpha191 注册 {len(ax)} 个 · 已评估 {len(ev)} 个 · 状态分布 {by}")
    if PROGRESS.exists():
        st = json.loads(PROGRESS.read_text(encoding="utf-8"))
        print(f"进度文件：done={len(st.get('done') or [])} failed={len(st.get('failed') or {})} "
              f"updated={st.get('updated_at')}")


def main() -> int:
    ap = argparse.ArgumentParser(description="Alpha191 因子批量评估")
    ap.add_argument("--batch-size", type=int, default=20, help="每批因子数（默认 20）")
    ap.add_argument("--n-codes", type=int, default=800, help="抽样股票数（按 bar_meta 完整度）")
    ap.add_argument("--start", default=START_DEFAULT, help="面板起点（默认 2019-01-01，turn 可用）")
    ap.add_argument("--end", default=None, help="面板终点")
    ap.add_argument("--ids", default=None, help="逗号分隔因子子集（默认全部可算 Alpha191）")
    ap.add_argument("--force", action="store_true", help="已评估因子也重评")
    ap.add_argument("--status", action="store_true", help="只看进度")
    ap.add_argument("--no-report", action="store_true", help="不刷新 report/factor_pool_report.json")
    args = ap.parse_args()

    reg = FactorRegistry()
    if args.status:
        show_status(reg)
        return 0

    if args.ids:
        ids = [x.strip() for x in args.ids.split(",") if x.strip()]
    else:
        ids = engine.factor_ids(computable_only=True)
    if not args.force:
        skip = {f["name"] for f in reg.list_factors() if f.get("score") is not None}
        ids = [i for i in ids if i not in skip]
    if not ids:
        log("没有待评估因子（全部已评估；如需重评加 --force）")
        show_status(reg)
        return 0

    log(f"Alpha191 批量评估：{len(ids)} 个因子 · 批次 {args.batch_size} · 抽样 {args.n_codes} 只 · {args.start}~{args.end or '今'}")

    t0 = time.time()
    panel = engine.build_panel(start=args.start, end=args.end, sample_n=args.n_codes,
                               include_index=True)
    codes = list(panel["close"].columns)
    closes = panel["close"]
    month_ends = _month_ends(closes.index)
    log(f"面板：{closes.shape[0]} 交易日 × {len(codes)} 只 · 月末样本 {len(month_ends)} 个 "
        f"({time.time()-t0:.0f}s)")
    cache = DailyCache()
    labels = build_forward_returns(cache, codes, month_ends, horizon=HORIZON)
    log(f"未来 {HORIZON} 日收益标签：{len(labels)} 只 ({time.time()-t0:.0f}s)")

    state = {"started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
             "n_codes": len(codes), "month_ends": len(month_ends),
             "done": [], "failed": {}, "results": {}}
    if PROGRESS.exists():
        try:
            old = json.loads(PROGRESS.read_text(encoding="utf-8"))
            state["done"] = list(old.get("done") or [])
            state["failed"] = dict(old.get("failed") or {})
            state["results"] = dict(old.get("results") or {})
        except Exception:
            pass

    n_ok = n_fail = 0
    for bi in range(0, len(ids), args.batch_size):
        batch = ids[bi:bi + args.batch_size]
        b0 = time.time()
        for fid in batch:
            try:
                r = evaluate_one(fid, panel, labels, month_ends)
                reg.update_score(fid, r["score"], status=r["status"], detail=r["detail"])
                try:
                    reg.set_direction(fid, r["direction"])
                except Exception:
                    pass
                state["done"].append(fid)
                state["failed"].pop(fid, None)
                state["results"][fid] = {"score": r["score"], "status": r["status"],
                                         "direction": r["direction"],
                                         "verdict": r["detail"].get("verdict")}
                n_ok += 1
                ic = (r["detail"].get("ic") or {})
                log(f"  {fid}: {r['score']:5.1f} {r['status']:<9} {r['detail'].get('verdict','')} "
                    f"| IC={ic.get('rank_ic_mean')} ICIR={ic.get('icir')} n={ic.get('n_months')}")
            except Exception as e:  # noqa: BLE001
                n_fail += 1
                state["failed"][fid] = f"{type(e).__name__}: {str(e)[:120]}"
                log(f"  {fid}: FAIL {state['failed'][fid]}")
        _save_progress(state)
        log(f"批次 {bi//args.batch_size + 1}/{(len(ids)+args.batch_size-1)//args.batch_size} 完成 "
            f"({len(batch)} 个 / {time.time()-b0:.0f}s) · 累计 OK {n_ok} FAIL {n_fail}")

    if not args.no_report:
        try:
            from factors.pool.lifecycle import write_report
            write_report(reg)
        except Exception as e:  # noqa: BLE001
            log(f"报告刷新失败：{str(e)[:80]}")
    log(f"全部完成：成功 {n_ok} / 失败 {n_fail} / 用时 {(time.time()-t0)/60:.1f} 分钟")
    show_status(reg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
