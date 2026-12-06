# -*- coding: utf-8 -*-
r"""data/pit_export.py — PIT 数据集导出（Parquet + meta + 校验和）

═══ 为什么（2026-11-28，Qbot 评审 P1-3）═══
Qbot 抄 Qlib 的二进制/PIT dump；DSH 不引 Qlib 格式，但需要一个**可审计的 ML 训练集导出**：
  · `export_pit(dataset, out_dir, name)`：`data/ml_dataset.build_dataset()` 的产物 →
    `<name>.parquet` + `<name>.meta.json`（特征表、horizon、日期范围、行数、**sha256**、生成时间）；
  · `verify_export(...)`：重算 sha256 与 meta 比对（防"导出后偷偷改数据"）。
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path

import pandas as pd


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def export_pit(dataset: dict, out_dir=None, name: str = "pit") -> dict:
    df = dataset.get("df")
    if not isinstance(df, pd.DataFrame) or df.empty:
        raise ValueError("dataset['df'] 为空")
    out = Path(out_dir) if out_dir else (Path("output") / "pit")
    out.mkdir(parents=True, exist_ok=True)
    pq = out / ("%s.parquet" % name)
    df.to_parquet(pq, index=False)
    meta = {"name": str(name), "rows": int(len(df)),
            "features": [str(c) for c in dataset.get("feature_names") or []],
            "horizon": int(dataset.get("horizon") or 0),
            "dates": [str(df["date"].min())[:10], str(df["date"].max())[:10]],
            "codes": int(df["code"].nunique()),
            "columns": list(df.columns),
            "sha256": _sha256(pq),
            "created": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    mp = out / ("%s.meta.json" % name)
    mp.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"parquet": str(pq), "meta_path": str(mp), "meta": meta}


def verify_export(parquet, meta_path=None) -> bool:
    p = Path(parquet)
    mp = Path(meta_path) if meta_path else p.with_suffix(".meta.json")
    if not p.exists() or not mp.exists():
        return False
    meta = json.loads(mp.read_text(encoding="utf-8"))
    return meta.get("sha256") == _sha256(p) and int(meta.get("rows") or -1) == len(pd.read_parquet(p))
