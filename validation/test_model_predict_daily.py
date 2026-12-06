# -*- coding: utf-8 -*-
r"""validation/test_model_predict_daily.py — ★2026-11-28 P1-2：每日推理任务（无模型/特征跳过）

断言
----
  A1 无 production 模型 ⇒ rc=0 + "skip"（不把未配置当失败）
  A2 有 production 模型 + 特征 ⇒ 产出逐日 parquet
  B1 已接收盘后链（after_close_scan 含「模型每日推理」）；本组已登记 README

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_model_predict_daily.py
"""
import io
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
PY = sys.executable
SCRIPT = BASE / "scripts" / "model_predict_daily.py"

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def run(*args):
    r = subprocess.run([PY, "-X", "utf8", str(SCRIPT)] + list(args),
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    return r.returncode, (r.stdout or "") + (r.stderr or "")


print("== 2026-11-28 每日推理组 ==")
root = Path(tempfile.mkdtemp(prefix="mpd_"))
rc, out = run("--db", str(root / "m.db"), "--features", str(root / "f.parquet"),
              "--out", str(root / "o"))
check("A1 无模型 ⇒ rc=0 + skip", rc == 0 and "skip" in out, out.strip()[:80])

# 造模型 + 注册 + 特征
from sklearn.linear_model import Ridge                            # noqa: E402
from models.registry import connect, init, register               # noqa: E402
from models.trainer import save_model                             # noqa: E402

rows = []
for d in ("2026-11-27", "2026-11-28"):
    for c in ("A", "B"):
        rows.append({"date": d, "code": c, "x": float(len(rows))})
feat = pd.DataFrame(rows)
feat.to_parquet(root / "f.parquet", index=False)
m = Ridge().fit(feat[["x"]].values, feat["x"].values * 2)
art = save_model(m, root / "m.pkl")
con = connect(root / "m.db")
init(con)
v = register(con, "m1", params={"features": ["x"]}, metrics={"ic": 0.1}, artifact=art, status="production")
con.close()
rc2, out2 = run("--db", str(root / "m.db"), "--features", str(root / "f.parquet"),
                "--out", str(root / "o"), "--name", "m1")
files = list((root / "o" / "m1").glob("*.parquet")) if (root / "o" / "m1").exists() else []
check("A2 有模型+特征 ⇒ 逐日 parquet", rc2 == 0 and len(files) == 2, {"rc": rc2, "files": len(files), "v": v})

ac = io.open(BASE / "data" / "after_close_scan.py", encoding="utf-8").read()
rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("B1 接收盘后链 + 已登记 README", "模型每日推理" in ac and "test_model_predict_daily.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)
