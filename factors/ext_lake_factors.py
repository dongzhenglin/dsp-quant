# -*- coding: utf-8 -*-
"""factors/ext_lake_factors.py — 把 `data/lake/` 的因子数据接入因子引擎（2026-09-17）

背景
----
2026-09-17 的数据迁移把外部宽表落到 `data/lake/`（27.3 GB：l1/l2 因子、features、
derived/valuation|technical_indicators|market_sentiment），但**没有任何消费方** —— 数据
"存下来了却用不上"。本模块补齐「lake → 因子引擎」这一段。

设计（对齐 AGENTS.md：不把列表写死在代码里）
--------------------------------------------
* **因子清单在配置里**：`config/lake_factors.yaml`（含 名称/中文名/方向/定义/依据/来源数据集/源列）。
  改因子不改代码；新增 lake 列后只在 YAML 里加一行即可。
* **方向来自实测**：YAML 的 `direction` 由 `data/migration/p16_direction.py` 实测
  「月末横截面 RankIC vs 未来 20 日收益」的符号决定，`basis` 里留 IC/t/月数证据 ——
  不拍脑袋填方向（与本仓库 DEFAULT_DIRECTION 同纪律）。
* **PIT**：lake 的年/逐票文件本身是**逐日横截面快照**，取面板当日的值即"当时可得"，
  不做 ffill 跨界（当日缺失即 NaN），避免引入前视。
* **缺口显式**：lake 缺数据集 / 缺列 / 该日无值 → NaN，不填充、不外推。

契约（与 factors/ext_market_data_factors.py 一致）
--------------------------------------------------
    FACTORS = {name: {"fn": callable(panel)->DataFrame, "direction": ±1|0, "cn", "def", "basis"}}
    compute(name, panel); note_of(name)

panel 由 `factors.alpha191.engine.build_panel` 产出，`panel["close"]` 为
DataFrame(index=日期, columns=股票代码)。

用法：
    python factors/ext_lake_factors.py        # 自检：打印清单并对样例面板试算
"""
from __future__ import annotations

import functools
import sys
from pathlib import Path
from typing import Callable

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

SPEC_PATH = BASE / "config" / "lake_factors.yaml"

DISCLOSE = "lake 数据源（2026-09-17 迁移；方向为本机实测 RankIC 符号）"


# ─────────────────────────── 配置加载 ───────────────────────────
def _load_spec(path: Path | None = None) -> dict:
    """读 config/lake_factors.yaml → {name: spec}；缺文件/缺依赖返回 {}（不崩主链）。"""
    p = path or SPEC_PATH
    if not p.exists():
        return {}
    try:
        import yaml
        raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}
    items = raw.get("factors") or {}
    out = {}
    for name, meta in items.items():
        if not isinstance(meta, dict):
            continue
        ds, col = meta.get("dataset"), meta.get("column")
        if not ds or not col:
            continue
        out[name] = {
            "dataset": str(ds),
            "column": str(col),
            "direction": int(meta.get("direction") or 0),
            "cn": meta.get("cn") or name,
            "def": meta.get("def") or "",
            "basis": meta.get("basis") or "",
            "dim": meta.get("dim") or "",
        }
    return out


SPEC = _load_spec()


# ─────────────────────────── 数据读取 ───────────────────────────
_MEM: dict = {}


def _lake():
    """延迟导入 lake_reader（避免 import 期把 lake 依赖带进主引擎）。"""
    from data.lake_reader import Lake
    return Lake()


def _panel_key(panel) -> tuple:
    c = panel["close"]
    return (c.shape[0], str(c.index[0])[:10], str(c.index[-1])[:10], len(c.columns))


def _frame(panel, dataset: str, column: str) -> pd.DataFrame:
    """取 {dataset}.{column} → DataFrame(index=面板日期, columns=面板代码)。

    逐日横截面语义：只在**当日**取该列的值（不 ffill），故当日缺失即 NaN。
    """
    key = (_panel_key(panel), dataset, column)
    if key in _MEM:
        return _MEM[key]
    closes = panel["close"]
    index = closes.index
    codes = list(closes.columns)
    # 面板日期 → 'YYYY-MM-DD'
    iso = [str(x)[:10] for x in index]
    years = sorted({s[:4] for s in iso})

    frames = []
    lk = _lake()
    try:
        layout = lk.layout(dataset)
    except Exception:
        out = pd.DataFrame(np.nan, index=index, columns=codes)
        _MEM[key] = out
        return out
    for y in years:
        try:
            if layout == "year":
                df = lk.read(dataset, columns=["code", "date", column], year=int(y))
            else:
                df = lk.read(dataset, columns=["code", "date", column])
        except Exception:
            continue
        if df is None or not len(df) or column not in df.columns:
            continue
        df = df[df["date"].astype(str).str[:4] == y]
        if not len(df):
            continue
        df = df.copy()
        df["date"] = df["date"].astype(str).str.slice(0, 10)
        frames.append(df.pivot_table(index="date", columns="code", values=column, aggfunc="last"))
        if layout != "year":
            break
    if not frames:
        out = pd.DataFrame(np.nan, index=index, columns=codes)
        _MEM[key] = out
        return out
    wide = pd.concat(frames).sort_index()
    wide = wide[~wide.index.duplicated(keep="last")]
    # 对齐面板：日期用 iso 映射（面板索引可能为 Timestamp）
    wide = wide.reindex(index=iso)
    wide.index = index
    wide = wide.reindex(columns=codes)
    wide = wide.astype(float)
    _MEM[key] = wide
    return wide


# ─────────────────────────── 因子实现 ───────────────────────────
def _mk(dataset: str, column: str) -> Callable:
    def fn(p):
        return _frame(p, dataset, column)
    fn.__name__ = f"lake_{column}"
    return fn


def _clear_cache():
    _MEM.clear()


FACTORS: dict = {
    name: {"fn": _mk(meta["dataset"], meta["column"]), "direction": meta["direction"],
           "cn": meta["cn"], "def": meta["def"], "basis": meta["basis"],
           "dataset": meta["dataset"], "column": meta["column"], "dim": meta.get("dim", "")}
    for name, meta in SPEC.items()
}


def compute(name: str, panel: dict) -> pd.DataFrame:
    rec = FACTORS.get(name)
    if not rec:
        raise KeyError(f"非本模块因子: {name}")
    return rec["fn"](panel)


def note_of(name: str) -> str:
    rec = FACTORS.get(name) or {}
    return (f"lake 接入实现 | 来源 {rec.get('dataset', '?')}.{rec.get('column', '?')} | "
            f"定义 {rec.get('def', '')} | 方向 {rec.get('direction')} "
            f"依据：{rec.get('basis', '')} | {DISCLOSE}")


def summary() -> pd.DataFrame:
    rows = [{"因子": n, "中文": r["cn"], "方向": r["direction"],
             "来源": f"{r['dataset']}.{r['column']}"} for n, r in sorted(FACTORS.items())]
    return pd.DataFrame(rows)


# ─────────────────────────── 自检 ───────────────────────────
if __name__ == "__main__":
    import warnings
    warnings.filterwarnings("ignore")
    print(f"配置: {SPEC_PATH}  →  {len(FACTORS)} 个因子")
    if not FACTORS:
        print("（配置为空或缺失：请先运行 data/migration/p16_direction.py 生成配置）")
        sys.exit(0)
    df = summary()
    print(df.to_string(index=False))
    print()
    print("=== 样例面板试算 ===")
    try:
        from factors.alpha191.engine import build_panel
        p = build_panel(sample_n=30, start="2024-01-01")
        print(f"面板 {p['close'].shape[0]} 交易日 × {p['close'].shape[1]} 只")
        for k in list(FACTORS)[:8]:
            try:
                x = FACTORS[k]["fn"](p)
                print(f"  {k:32s} dir={FACTORS[k]['direction']:+d} "
                      f"非空 {int(x.notna().sum().sum()):>7d}  末日样例={x.iloc[-1].dropna().head(2).round(4).to_dict()}")
            except Exception as e:
                print(f"  {k:32s} 失败: {type(e).__name__} {e}")
    except Exception as e:
        print(f"build_panel 不可用: {type(e).__name__} {e}")
