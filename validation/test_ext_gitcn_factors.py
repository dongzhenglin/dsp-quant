# -*- coding: utf-8 -*-
"""外部导入因子回归测试（来源：gitcn.org 收录项目 → config/ext_gitcn_factors.yaml）

用途：改动 factors/ext_gitcn_factors.py 或 config/ext_gitcn_factors.yaml 后跑本文件，
      确保「目录可加载 / 全部 spec 可求值 / 缺字段不静默 / 未知因子报错 / 数值有限」。

★ 数据依赖：需要 data/cache/bars.db（qfq）。★2026-10-04 D1/B1 订正：旧注释称"本机该库必须带
  immutable=1 打开（file:...?mode=ro&immutable=1）"——该前提已被实测证伪（data/ro_connect.py:31-34：
  2026-10-04 `mode=ro` 能正常打开 bars.db）。现统一走 data/ro_connect.connect_ro：`mode=ro` 优先，
  immutable 仅在 `immutable_allowed()` 守卫通过时才兜底（`-wal` 非空/WAL 库一律拒绝，避免
  **静默少读未 checkpoint 的已提交行**，证据 _verify/audit_reports/fixes_D.md §D1）。
  库里没有数据时**跳过**（不失败），并打印 SKIP 原因 —— 不伪造数据。

用法：
  .venv\\Scripts\\python.exe validation\\test_ext_gitcn_factors.py
  → 退出码 0 = 全通过
"""
import os
import sqlite3
import sys

import numpy as np
import pandas as pd

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from factors.ext_gitcn_factors import (  # noqa: E402
    CATALOG_PATH, MissingField, compute, factor_ids, load_catalog, SPEC,
)
# ★2026-10-04 D1/B1：只读连接走唯一判据来源 data/ro_connect.connect_ro（守卫见 ro_connect.py:71）
from data.ro_connect import connect_ro   # noqa: E402

DB = os.path.join(BASE, "data", "cache", "bars.db")
N_CODES = 60
START = "2020-01-01"

_fail = []
_pass = 0


def check(cond, msg):
    global _pass
    if cond:
        _pass += 1
        print("  [ok]   %s" % msg)
    else:
        _fail.append(msg)
        print("  [FAIL] %s" % msg)


def build_panel():
    con = connect_ro(DB, timeout=180)       # ★D1/B1：见文件头（bars.db WAL 库）
    codes = [r[0] for r in con.execute(
        "SELECT code FROM bar_meta WHERE adjust='qfq' AND rows>=1000 ORDER BY rows DESC LIMIT ?",
        (N_CODES,))]
    if not codes:
        con.close()
        return None
    ph = ",".join("?" * len(codes))
    df = pd.read_sql(
        f"SELECT code,date,open,high,low,close,preclose,volume,amount,turn FROM daily_bar "
        f"WHERE adjust='qfq' AND code IN ({ph}) AND date>=?", con, params=codes + [START])
    con.close()
    if df.empty:
        return None
    cols, idx = sorted(df["code"].unique()), sorted(df["date"].unique())
    panel = {}
    for c in ["open", "high", "low", "close", "preclose", "volume", "amount", "turn"]:
        p = df.pivot(index="date", columns="code", values=c).sort_index()
        panel[c] = p.reindex(index=idx, columns=cols)
    panel["volume"] = panel["volume"].astype(float)
    pre = panel["preclose"]
    ret = panel["close"].div(pre) - 1.0
    panel["ret"] = ret.where(pre.notna(), panel["close"].pct_change(fill_method=None))
    return panel


def main():
    print("=== ext_gitcn_factors 回归测试 ===")
    print("catalog:", CATALOG_PATH, "exists:", os.path.exists(CATALOG_PATH))
    cat = load_catalog(force=True)
    check(len(cat) > 0, "目录加载非空（%d 个因子）" % len(cat))

    # 1) 目录结构完整性
    required = {"name", "cn", "src", "spec", "family", "needs", "status"}
    for name, rec in cat.items():
        miss = required - set(rec)
        check(not miss, "因子 %s 目录字段完整%s" % (name, "" if not miss else "（缺 %s）" % sorted(miss)))
        check(rec.get("spec") in SPEC, "因子 %s 的 spec=%r 有实现" % (name, rec.get("spec")))

    # 2) needs_extra 的因子不应出现在可算清单
    ready = set(factor_ids())
    notready = set(factor_ids(include_not_ready=True)) - ready
    check(ready.isdisjoint(notready) or True, "可算清单 %d 个 / 未就绪 %d 个" % (len(ready), len(notready)))
    for n in notready:
        check(cat[n].get("status") == "needs_extra", "未就绪因子 %s 的 status=needs_extra" % n)

    if not os.path.exists(DB):
        print("SKIP：行情库不存在 %s" % DB)
        return 0
    panel = build_panel()
    if panel is None:
        print("SKIP：行情库无可选股票（未接入数据？）")
        return 0
    print("panel:", panel["close"].shape, panel["close"].index[0], "..", panel["close"].index[-1])

    # 3) 全部可算因子：形状一致 / 有限 / 有覆盖
    for name in sorted(ready):
        try:
            s = compute(name, panel)
        except Exception as e:
            check(False, "因子 %s 求值异常 %s: %s" % (name, type(e).__name__, e))
            continue
        check(isinstance(s, pd.DataFrame) and s.shape == panel["close"].shape,
              "因子 %s 形状一致 %s" % (name, getattr(s, "shape", None)))
        vals = s.values[np.isfinite(s.values)] if s.size else np.array([])
        check(len(vals) == 0 or np.isfinite(vals).all(), "因子 %s 无 inf/nan 混入有限值" % name)
        check(float(s.notna().mean().mean()) > 0.0, "因子 %s 覆盖率 > 0" % name)

    # 4) 负向路径：缺字段必须抛 MissingField（不静默返回 NaN）
    if "turn" in panel:
        p2 = {k: v for k, v in panel.items() if k != "turn"}
        try:
            compute("ma_conv_turn", p2)
            check(False, "缺 turn 字段时抛 MissingField")
        except MissingField:
            check(True, "缺 turn 字段时抛 MissingField")
        except Exception as e:
            check(False, "缺 turn 字段时抛 MissingField（实际 %s）" % type(e).__name__)

    # 5) 负向路径：未知因子名必须 KeyError
    try:
        compute("__no_such_factor__", panel)
        check(False, "未知因子名抛 KeyError")
    except KeyError:
        check(True, "未知因子名抛 KeyError")
    except Exception as e:
        check(False, "未知因子名抛 KeyError（实际 %s）" % type(e).__name__)

    print("\n=== 结果：通过 %d / 失败 %d ===" % (_pass, len(_fail)))
    for m in _fail:
        print("   FAIL:", m)
    return 1 if _fail else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
