# -*- coding: utf-8 -*-
r"""scripts/model_predict_daily.py — 每日模型推理（接在收盘后链；无特征/无模型则跳过）

约定：
  · 生产模型：`data/cache/models.db` 里 status='production' 的最新版本；
  · 特征文件：`output/model_features/latest.parquet`（长表 date,code,<features>）；
  · 产物：`output/model_pred/<name>/<date>.parquet` + `_meta.json`；
  · **没有模型或没有特征 ⇒ 打印 skip 并 rc=0**（不把"未配置"当失败，不造数）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(BASE / "data" / "cache" / "models.db"))
    ap.add_argument("--features", default=str(BASE / "output" / "model_features" / "latest.parquet"))
    ap.add_argument("--out", default=str(BASE / "output" / "model_pred"))
    ap.add_argument("--date", default="")
    ap.add_argument("--name", default="")
    a = ap.parse_args()

    from models.registry import connect, init, get, list_models
    from models.serve import batch_predict
    from models.trainer import load_model

    con = connect(a.db)
    init(con)
    prod = [m for m in list_models(con) if m.get("status") == "production"]
    if not prod:
        con.close()
        print("[model_predict_daily] skip: 无 production 模型（先跑 models/pipeline.py）")
        return 0
    name = a.name or prod[-1]["name"]
    meta = get(con, name, prod[-1]["version"])
    con.close()
    if not meta or not meta.get("artifact") or not Path(meta["artifact"]).exists():
        print("[model_predict_daily] skip: 模型产物不存在")
        return 0
    fp = Path(a.features)
    if not fp.exists():
        print("[model_predict_daily] skip: 无特征文件 %s" % fp)
        return 0
    import pandas as pd
    df = pd.read_parquet(fp)
    feats = (meta.get("params") or {}).get("features") or []
    feats = [f for f in feats if f in df.columns]
    if not feats:
        print("[model_predict_daily] skip: 特征列不匹配")
        return 0
    if a.date:
        df = df[df["date"].astype(str).str[:10] == str(a.date)[:10]]
    model = load_model(meta["artifact"])
    r = batch_predict(model, df, feats, out_dir=a.out, name=name, version=meta["version"])
    print(json.dumps({"ok": True, "model": name, "version": meta["version"],
                      "rows": r["meta"]["rows"], "dir": r["dir"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
