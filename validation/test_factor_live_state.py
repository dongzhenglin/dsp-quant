# -*- coding: utf-8 -*-
r"""validation/test_factor_live_state.py — ★R397：因子「实战加权」不得静默退化（纯 DB 判据）

为什么需要（R397 动机）：
  `evidence_weights` 里 `live_w`/`min_live_samples` 决定综合分是否真的掺入实盘业绩。
  曾经出现过 `live_w=0.0` ⇒ `live_eff≡0` ⇒ 「综合分」实际等于回测排名，**但页面照旧叫"综合分"**
  （业主原话："实战样本为空 ⇒ 此表的综合分实际等于回测排名"）。修好后**没有守卫**防止再退化。

判据（全部读库，不碰 HTTP ⇒ 套件满载也不会偶发）：
  ★B1：只要**有因子达到 `min_live_samples`**，`live_w` 就必须 > 0（否则实测权重被静默关掉）。
  ★B2：`min_live_samples` 必须是正数（0/负数会让"门槛"失去意义）。
  ★B3：`factor_agg` 里达到门槛的因子数 > 0 时，这些因子的 `t5_avg` 不得全为空（否则「有样本」是假的）。
  ★B4：`backtest_w` 必须 > 0（否则综合分退化成纯实战、与设计不符）。

★自缩：样本不足时 B1 自动不适用（没有因子达门槛），无需改判据。
"""
import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
DB = BASE / "data" / "cache" / "unified.db"
PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def live_required(live_w: float, min_samples: float, n_eligible: int) -> bool:
    """纯函数：有因子过门槛 ⇒ 必须启用实测权重（live_w > 0）。"""
    return not (n_eligible > 0 and live_w <= 0)


print("== R397 组：因子实战加权不得静默退化 ==")
print("-- A 反证 --")
check("A1 ★反证：有样本但 live_w=0 必须判红", live_required(0.0, 20, 3) is False)
check("A2 ★反证：有样本且 live_w>0 必须判绿", live_required(0.4, 20, 3) is True)
check("A3 ★反证：无因子过门槛时 live_w=0 不算错（样本不足属正常）", live_required(0.0, 20, 0) is True)

print("-- B 实测 --")
W, AGG = {}, []
if DB.exists():
    con = sqlite3.connect("file:" + DB.as_posix() + "?mode=ro", uri=True)
    try:
        W = {k: float(v) for k, v in con.execute("SELECT key, value FROM evidence_weights").fetchall()}
        AGG = con.execute("SELECT factor, n_pitch, t5_avg FROM factor_agg").fetchall()
    finally:
        con.close()
else:
    print("  [SKIP] unified.db 不存在")

live_w = float(W.get("live_w", 0.0) or 0.0)
min_n = float(W.get("min_live_samples", 0.0) or 0.0)
bt_w = float(W.get("backtest_w", 0.0) or 0.0)
elig = [r for r in AGG if float(r[1] or 0) >= min_n] if min_n > 0 else []

check("B1 有因子达到 min_live_samples ⇒ live_w 必须 > 0", live_required(live_w, min_n, len(elig)),
      "live_w=%s min_live_samples=%s 达标因子=%d/%d" % (live_w, min_n, len(elig), len(AGG)))
check("B2 min_live_samples 必须是正数（门槛要有意义）", min_n > 0, "min_live_samples=%s" % min_n)
check("B3 达标因子的 t5_avg 不得全为空（否则「有样本」是假的）",
      (not elig) or any(r[2] is not None for r in elig),
      "达标 %d 个，其中有 t5_avg 的 %d 个" % (len(elig), sum(1 for r in elig if r[2] is not None)))
check("B4 backtest_w 必须 > 0（否则退化成纯实战）", bt_w > 0, "backtest_w=%s" % bt_w)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)
