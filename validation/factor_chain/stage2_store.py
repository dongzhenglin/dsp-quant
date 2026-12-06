# -*- coding: utf-8 -*-
r"""validation/factor_chain/stage2_store.py — 阶段二：因子计算与存储

## 做什么（方案 §三）
1. **重排面板数据**：按 `(datetime, code)` 排序后落盘（`store/panel_sorted.parquet`）；
2. **计算因子并存入 store**：三个来源统一写入 `store/values/<factor>.parquet`
   （index=交易日 str，columns=代码带后缀，float32）；
3. 写 `store/manifest.json`：因子清单 + 来源 + 方向 + 覆盖率 + 失败原因（**不静默丢**）。

## 三个来源（「因子」与「工厂」在这里第一次合流）
| source | 取值 | 数量级 |
|---|---|---|
| `alpha191` | `factors.alpha191.engine.compute` | 191 条（可算者） |
| `factory` | `factors.factory.vm.execute(tokens)` | 池内「因子工厂」候选 21 条 |
| `anchor` | `factors.factory.panel.build_anchors` | 6 条（turn_low20 等，作对照/去重基准） |

## 纪律
* **不做截面 rank 预烤**（时序算子在 (0,1] 上会方差退化）；
* **不 fillna(0)**：不可算处保留 NaN（数据边界铁律 5）；
* 常量因子（截面 std 中位 < 1e-6）**不计入可用因子**，如实登记为 `constant`。

## 复算
    & $py -X utf8 validation\factor_chain\cli.py store --stocks 300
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

from validation.factor_chain.common import (STORE_DIR, alpha191_factors, anchor_factors,  # noqa: E402
                                            ensure_dirs, factory_candidates, factory_factors,
                                            load_panel, now_ts, save_json)

PANEL_FIELDS = ["open", "high", "low", "close", "preclose", "volume", "amount", "turn",
                "vwap", "ret"]
CONST_STD = 1e-6


def _coverage(m: pd.DataFrame) -> dict:
    cov = m.notna().mean(axis=1)
    yr = pd.Index([str(d)[:4] for d in cov.index])
    g = cov.groupby(yr).mean()
    return {str(k): round(float(v), 4) for k, v in g.items()}


def _save_values(mats: dict, meta: dict, progress=None) -> tuple[int, int]:
    d = STORE_DIR / "values"
    d.mkdir(parents=True, exist_ok=True)
    n_ok = n_const = 0
    for i, (name, m) in enumerate(sorted(mats.items()), 1):
        try:
            std = m.std(axis=1)
            med = float(np.nanmedian(std.to_numpy(dtype="float64"))) if std.size else 0.0
        except Exception:                                        # noqa: BLE001
            med = 0.0
        if not (med == med) or med < CONST_STD:
            meta[name].update({"stored": False, "reason": "constant",
                               "row_std_median": None if med != med else round(med, 9)})
            n_const += 1
            continue
        try:
            m.astype("float32").to_parquet(d / f"{name}.parquet", compression="zstd")
            meta[name].update({"stored": True, "coverage": _coverage(m),
                               "row_std_median": round(med, 9)})
            n_ok += 1
        except Exception as e:                                   # noqa: BLE001
            meta[name].update({"stored": False, "reason": f"write: {type(e).__name__}: {e}"[:160]})
        if progress and i % 40 == 0:
            progress(f"  存储 {i}/{len(mats)} …")
    return n_ok, n_const


def run(stocks: int = 300, alpha_limit: int = 0, end: str | None = None,
        write_panel: bool = True, progress=print) -> dict:
    ensure_dirs()
    t0 = time.time()
    progress(f"[stage2] 构建统一面板（stocks={stocks}）…")
    panel = load_panel(stocks=int(stocks), end=end)
    close = panel["close"]
    meta_panel = dict(panel.get("__meta__") or {})
    n_days, n_codes = close.shape
    progress(f"[stage2] 面板 {n_days} 交易日 × {n_codes} 只（{close.index[0]} ~ {close.index[-1]}）")

    meta: dict = {}
    for k, v in meta_panel.items():
        pass

    # ---- ① 面板重排落盘（按 datetime, code 排序）----
    panel_path = None
    if write_panel:
        long = None
        for f in PANEL_FIELDS:
            if f not in panel:
                continue
            s = panel[f].stack()
            s.name = f
            long = s.to_frame() if long is None else long.join(s, how="outer")
        long.index.names = ["date", "code"]
        long = long.sort_index(level=[0, 1]).reset_index()
        p = STORE_DIR / "panel_sorted.parquet"
        long.to_parquet(p, index=False, compression="zstd")
        panel_path = str(p.relative_to(BASE))
        progress(f"[stage2] 面板重排落盘：{panel_path}（{len(long):,} 行，"
                 f"按 (date, code) 排序）")

    # ---- ② alpha191 ----
    progress("[stage2] 计算 alpha191 因子 …")
    a_mats, a_fails = alpha191_factors(panel, limit=alpha_limit, progress=progress)
    for k, v in a_mats.items():
        meta[k] = {"source": "alpha191", "readable": k, "reason": None}
    for k, v in a_fails.items():
        meta[k] = {"source": "alpha191", "stored": False, "reason": f"compute: {v}",
                   "coverage": {}}

    # ---- ③ 工厂公式 ----
    progress("[stage2] 执行工厂候选公式 …")
    f_mats, f_fails, cands = factory_factors(panel)
    cmap = {c["name"]: c for c in cands}
    for k, v in f_mats.items():
        c = cmap.get(k, {})
        meta[k] = {"source": "factory", "readable": c.get("readable", ""),
                   "direction": c.get("direction", 1), "score": c.get("score"),
                   "tokens": c.get("tokens"), "added_at": c.get("added_at", ""),
                   "pool_note": c.get("note", ""), "reason": None}
    for k, v in f_fails.items():
        c = cmap.get(k, {})
        meta[k] = {"source": "factory", "readable": c.get("readable", ""),
                   "tokens": c.get("tokens"), "stored": False,
                   "reason": f"execute: {v}", "coverage": {}}

    # ---- ④ 锚点 ----
    progress("[stage2] 计算池内锚点 …")
    n_mats = anchor_factors(panel)
    for k in n_mats:
        meta[k] = {"source": "anchor", "readable": k, "reason": None}

    all_mats = {}
    all_mats.update(n_mats)
    all_mats.update(a_mats)
    all_mats.update(f_mats)

    # ---- ⑤ 存储 + 常量判定 ----
    n_ok, n_const = _save_values(all_mats, meta, progress=progress)
    for k in a_fails:
        meta[k].setdefault("stored", False)
    for k in f_fails:
        meta[k].setdefault("stored", False)

    store_bytes = 0
    try:
        store_bytes = sum(p.stat().st_size for p in (STORE_DIR / "values").glob("*.parquet"))
    except Exception:                                            # noqa: BLE001
        pass

    n_alpha = sum(1 for v in meta.values() if v.get("source") == "alpha191" and v.get("stored"))
    n_fact = sum(1 for v in meta.values() if v.get("source") == "factory" and v.get("stored"))
    n_anch = sum(1 for v in meta.values() if v.get("source") == "anchor" and v.get("stored"))

    man = {
        "ok": n_ok > 0, "stage": 2, "name": "因子计算与存储", "ts": now_ts(),
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "panel": {"days": int(n_days), "codes": int(n_codes),
                  "start": str(close.index[0]), "end": str(close.index[-1]),
                  "stocks_arg": int(stocks), "pool": meta_panel.get("pool", "circ_mv 2020-12 top"),
                  "adjust": meta_panel.get("adjust", "qfq"),
                  "panel_parquet": panel_path},
        "n_factors": int(n_ok), "n_alpha191": int(n_alpha), "n_factory": int(n_fact),
        "n_anchor": int(n_anch), "n_constant": int(n_const),
        "n_failed": int(len(a_fails) + len(f_fails)),
        "failures": {"alpha191": a_fails, "factory": f_fails},
        "store_bytes": int(store_bytes), "factors": meta,
        "boundaries": [
            "股票池由 2020-12 流通市值排序确定（含事后信息，非 point-in-time）",
            "K 线 <250 根的股票被剔除（次新股/退市边缘）",
            "停牌日沿用前值（ffill，与主引擎一致）",
            "qfq 前复权；IC 用收盘口径，组合层用 T+1 开盘口径",
        ],
        "elapsed_sec": round(time.time() - t0, 1),
    }
    save_json(man, STORE_DIR / "manifest.json")
    save_json(man, STORE_DIR / f"manifest_{man['ts']}.json")
    progress(f"[stage2] 完成：可存因子 {n_ok}（alpha191 {n_alpha} / 工厂 {n_fact} / 锚点 {n_anch}）"
             f"，常量剔除 {n_const}，计算失败 {man['n_failed']}，"
             f"store {store_bytes/1e6:.1f} MB，{man['elapsed_sec']}s")
    return man


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    r = run()
    print(json.dumps({k: r[k] for k in ("n_factors", "n_alpha191", "n_factory",
                                        "n_constant", "store_bytes")}, ensure_ascii=False))
