# -*- coding: utf-8 -*-
r"""models/pipeline.py — 模型闭环流水线（数据集 → PIT 导出 → 走查训练 → 注册 → 批量推理）

═══ 为什么（2026-11-28，Qbot 评审 P1 收口）═══
R706/R708 的组件各自可用，但「建数据集→导出→训练→注册→推理」还没有**一个入口**；
本模块把五步串起来，产物可审计：
  · `run_pipeline(features, close, name, out_root)`：
      1. `data.ml_dataset.build_dataset`（PIT/防泄漏）；
      2. `data.pit_export.export_pit`（Parquet + meta + sha256）；
      3. `models.trainer.walk_forward_train`（按日期切分 + purge/embargo）；
      4. `models.registry.register`（params/metrics/artifact）；
      5. `models.serve.batch_predict`（逐日 parquet）；
  · CLI `--demo`：合成数据跑通全链（用于自检/演示，不写生产库）；
  · 真实数据：`--features <parquet>` + `--close <parquet>`（长表/宽表约定见 README）。

用法：
    python models/pipeline.py --demo
    python models/pipeline.py --features f.parquet --close c.parquet --name mymodel
"""
from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent


def run_pipeline(features: dict, close: pd.DataFrame, name: str = "demo",
                 out_root=None, horizon: int = 5, n_splits: int = 4,
                 purge_days: int = 3, embargo_days: int = 3, registry_db=None) -> dict:
    from data.ml_dataset import build_dataset
    from data.pit_export import export_pit
    from models.registry import connect as reg_connect, init as reg_init, register
    from models.serve import batch_predict
    from models.trainer import save_model, walk_forward_train

    root = Path(out_root) if out_root else (BASE / "output")
    root.mkdir(parents=True, exist_ok=True)
    ds = build_dataset(features, close, horizon=horizon)
    pit = export_pit(ds, out_dir=root / "pit", name=name)
    tr = walk_forward_train(ds["df"], ds["feature_names"], n_splits=n_splits,
                            purge_days=purge_days, embargo_days=embargo_days)
    artifact = save_model(tr["model"], root / "models" / ("%s.pkl" % name))
    con = reg_connect(registry_db) if registry_db else reg_connect()
    reg_init(con)
    version = register(con, name, params={"horizon": horizon, "n_splits": n_splits,
                                          "purge": purge_days, "embargo": embargo_days},
                       metrics=tr["mean"], artifact=artifact)
    con.close()
    pred = batch_predict(tr["model"], ds["df"], ds["feature_names"],
                         out_dir=root / "model_pred", name=name, version=version)
    return {"dataset": ds["meta"], "pit": pit, "metrics": tr["mean"],
            "version": version, "artifact": artifact, "pred": pred, "root": str(root)}


def demo(out_root=None, registry_db=None) -> dict:
    rng = np.random.default_rng(42)
    idx = pd.bdate_range("2025-01-01", periods=160)
    close = pd.DataFrame(100 * np.cumprod(1 + rng.normal(0, 0.012, (160, 4)), axis=0),
                         index=idx, columns=["A", "B", "C", "D"])
    feat = {"mom": close.pct_change(5), "vol": close.pct_change().rolling(10).std(),
            "rev": -close.pct_change(1)}
    return run_pipeline(feat, close, name="demo", out_root=out_root, registry_db=registry_db)


def main() -> int:
    ap = argparse.ArgumentParser(description="模型闭环流水线")
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--features", default="")
    ap.add_argument("--close", default="")
    ap.add_argument("--name", default="model")
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    if a.demo:
        r = demo(a.out or None)
        print(json.dumps({"metrics": r["metrics"], "version": r["version"],
                          "pred": r["pred"]["dir"]}, ensure_ascii=False))
        return 0
    if not a.features or not a.close:
        print("需要 --demo 或 --features/--close")
        return 2
    # 长表: date,code,<feature...>；close 宽表: index=date, columns=code
    fdf = pd.read_parquet(a.features)
    close = pd.read_parquet(a.close)
    feats = {c: fdf.pivot(index="date", columns="code", values=c)
             for c in fdf.columns if c not in ("date", "code")}
    r = run_pipeline(feats, close, name=a.name, out_root=a.out or None)
    print(json.dumps({"metrics": r["metrics"], "version": r["version"],
                      "pit": r["pit"]["parquet"], "pred": r["pred"]["dir"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
