# -*- coding: utf-8 -*-
"""data/build_factor_corr.py  内部因子池「相关性矩阵」接入（2026-09-15）

问题
----
因子页「相关性」Tab 读 data/factorpool/output/ui_data/factor_corr_*.json
（原设计是外包交付字段）。内部因子池已入池 215 个，但该文件从未产生 
页面只显示「相关性矩阵数据未就绪：外部 factor_corr 未接入；内部因子池 215 个因子待评估」。

本脚本
------
复用与生命周期同一条评估链（bars.db qfq、月末截面），对**入选因子**逐月末计算
截面 Spearman 秩相关，再取近 N 个月末的均值  相关性矩阵，
写成 UI 数据包（factors/matrix/period/method），因子页自动出热力图。

为什么默认不跑全 215 个
----------------------
前端热力图按 nn 渲染 DOM：215215 = 4.6 万个格子，浏览器会卡死。
默认取「复合真正会用到的」active 因子 + 强因子表交集（~67 个，1.6k 格子）；
需要全量用 `--mode all`（自行承担渲染成本）。

用法
----
  python data/build_factor_corr.py                    # 默认 active + 强因子（约 67 个）
  python data/build_factor_corr.py --mode all         # 全量横截面因子（211，热力图很大）
  python data/build_factor_corr.py --months 36 --n-codes 500
"""
from __future__ import annotations

import argparse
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
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from factors.pool.registry import FactorRegistry                     # noqa: E402
from data.build_factor_lifecycle import _factor_frame, _month_ends    # noqa: E402

OUT_DIR = BASE / "data" / "factorpool" / "output" / "ui_data"
MIN_CODES = 30


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def select_factors(mode: str, max_n: int):
    reg = FactorRegistry()
    allf = [f for f in reg.list_factors() if f.get("kind") != "time_series"]
    picked, seen = [], set()

    def add(f):
        if f and f["name"] not in seen:
            seen.add(f["name"])
            picked.append(f)

    if mode == "active":
        for f in allf:
            if f.get("status") == "active":
                add(f)
        try:
            from factors.risk.strong_factor_table import STRONG_TABLE
            for f in allf:
                if f["name"] in STRONG_TABLE:
                    add(f)
        except Exception:
            pass
    elif mode == "strong":
        try:
            from factors.risk.strong_factor_table import STRONG_TABLE
            for f in allf:
                if f["name"] in STRONG_TABLE:
                    add(f)
        except Exception:
            pass
    else:  # all
        for f in allf:
            add(f)
    if max_n and len(picked) > max_n:
        picked = picked[:max_n]
    return picked


def build(n_codes=800, start="2019-01-01", months=24, mode="active", max_n=64):
    xs = select_factors(mode, max_n)
    log(f"相关性接入：mode={mode} 入选 {len(xs)} 个横截面因子  抽样 {n_codes} 只  近 {months} 个月末")

    from factors.alpha191 import engine
    t0 = time.time()
    panel = engine.build_panel(start=start, end=None, sample_n=n_codes, include_index=True)
    month_ends = _month_ends(panel["close"].index)[-months:]
    log(f"面板：{panel['close'].shape[0]} 交易日  {panel['close'].shape[1]} 只  取 {len(month_ends)} 个月末（{time.time()-t0:.0f}s）")

    frames, names, skipped = {}, [], []
    for f in xs:
        name = f["name"]
        try:
            m = _factor_frame(name, panel)
            if m is None:
                skipped.append({"name": name, "reason": "不可算"})
                continue
            frames[name] = m.astype(float).reindex(month_ends)
            names.append(name)
        except Exception as e:
            skipped.append({"name": name, "reason": str(e)[:100]})
    n = len(names)
    log(f"因子值就绪：{n} 个（跳过 {len(skipped)}） {time.time()-t0:.0f}s")

    acc = np.zeros((n, n), dtype=float)
    cnt = np.zeros((n, n), dtype=float)
    used = 0
    for m in month_ends:
        try:
            df = pd.DataFrame({nm: frames[nm].loc[m] for nm in names})
        except Exception:
            continue
        df = df.dropna(how="all")
        if len(df) < MIN_CODES:
            continue
        cm = df.corr(method="spearman", min_periods=MIN_CODES)
        arr = cm.values
        mask = ~np.isnan(arr)
        if mask.any():
            acc[mask] += arr[mask]
            cnt[mask] += 1
            used += 1
    with np.errstate(invalid="ignore", divide="ignore"):
        mat = np.where(cnt > 0, acc / np.maximum(cnt, 1e-12), np.nan)
    for i in range(n):
        mat[i, i] = 1.0
    matrix = [[None if (v is None or (isinstance(v, float) and np.isnan(v))) else round(float(v), 4)
               for v in row] for row in mat]

    payload = {
        "ok": True, "source": "inrepo_corr",
        "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "factors": names, "matrix": matrix,
        "period": f"近 {used or len(month_ends)} 个月末截面（T+20 收益窗口下因子值）",
        "method": "截面 Spearman 秩相关（逐月计算后取均值）",
        "note": (f"内部因子池 mode={mode} 入选 {n} 个（复合前 |corr|<0.2 才复合）；"
                 f"如需全量用 python data/build_factor_corr.py --mode all"),
        "count": n, "skipped": skipped,
    }
    log(f"完成：{n}{n} 矩阵（有效月 {used}） {time.time()-t0:.0f}s")
    return payload


def write(payload):
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    p = OUT_DIR / f"factor_corr_{datetime.now():%Y%m%d_%H%M%S}.json"
    p.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return p


def main():
    ap = argparse.ArgumentParser(description="内部因子池相关性矩阵接入")
    ap.add_argument("--n-codes", type=int, default=800)
    ap.add_argument("--start", default="2019-01-01")
    ap.add_argument("--months", type=int, default=24)
    ap.add_argument("--mode", choices=["active", "strong", "all"], default="active")
    ap.add_argument("--max-n", type=int, default=64, help="最多入选因子数（0=不限；热力图 n DOM，谨慎放大）")
    args = ap.parse_args()
    payload = build(n_codes=args.n_codes, start=args.start, months=args.months,
                    mode=args.mode, max_n=args.max_n)
    p = write(payload)
    log(f"写入 {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
