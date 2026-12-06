# -*- coding: utf-8 -*-
r"""validation/test_quantlab_fundamental.py — ★2026-12-06 财务/估值宽表（PIT）守卫

为什么有这一组
--------------
`fundamental` zoo 的 21 个 alpha 消费的是**算好的列**（`fund:roe`、`val:pb`…），
而 DSHQuant 的财务数据是**报表行**（累计/单季、元、带公告日）。中间那层「行 → 宽表」
一旦口径错，所有基本面因子都会**静默错**，而且错得很像真的：

* 把 **YTD 累计**当单季相加 ⇒ TTM 翻倍（实测 600519 CFO 由 92B 变 226B）；
* 用**报告期**而不是**公告日**当可用日 ⇒ 前视（年报 4 月才披露，1 月就用上了）；
* 把「累计同比」当「单季同比」⇒ 成长因子方向反。

所以本组不测公式，只钉**三个口径**与**一个接线**：PIT 可见性、累计/单季判定、
跨源一致性，以及「20 个 alpha 真的都测到了」。

断言
----
  A1 20 个 `fund:*`/`val:*` 列在真实面板上覆盖率 ≥95%（缺失靠 NaN，不填 0）
  A2 ★PIT：600519 2024 年报营收 174.14B **只在 2025-04-03（公告日）当天及之后可见**；
     2025-04-02 仍是三季报 TTM（<170B）
  A3 ★累计/单季判定：合成「累计」序列必须被识别并差分回单季（往返恒等）；
     合成「单季」序列不得被误判（反证）
  A4 跨源一致性：`pb_mrq × 归母权益 ≈ close × 总股本`（600519，比值 ∈ [0.8, 1.3]；
     偏差来自 pb 用「全部权益/全部股本」口径，已如实登记）
  A5 fundamental zoo 真跑：**20/20 可测、0 跳过**，随机对照开启
  A6 反证：空面板 attach 不抛；指数代码（无财报）→ NaN 而不是 0
  A7 只读：一轮 load 前后 `finance_ts.db` / `finance_ext.db` / `valuation.db`
     的 mtime+size 不变

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_quantlab_fundamental.py
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
BASE = Path(__file__).resolve().parent.parent

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== 2026-12-06 quantlab 财务/估值宽表（PIT） ==")

from quantlab.adapters import data as D  # noqa: E402
from quantlab.adapters import fundamental as F  # noqa: E402

# A1 —— 覆盖率
_panel = D.load_panel(n=30, start="2023-01-01", end="2025-12-31")
_t0 = time.time()
F.attach(_panel)
_keys = [k for k in _panel if k.startswith(("fund:", "val:"))]
_cov = {}
for k in _keys:
    _cov[k] = round(float(np.isfinite(_panel[k].to_numpy(dtype=float)).mean()), 4)
_low = {k: v for k, v in _cov.items() if v < 0.95}
check("A1 20 列覆盖率 ≥95%%（%.1fs attach）" % (time.time() - _t0),
      len(_keys) == 20 and not _low,
      "keys=%d low=%s sector=%s" % (len(_keys), _low or "none", "sector" in _panel))

# A2 —— PIT 可见性（600519 年报）
_p = F.load_fundamental_panel(["600519.SH"], "2024-10-01", "2025-06-30")
_rev = _p["fund:revenue"]["600519.SH"].dropna()


def _at(series, d):
    s = series[series.index <= d]
    return float(s.iloc[-1]) if len(s) else float("nan")


_v_0402 = _at(_rev, "2025-04-02") / 1e9
_v_0403 = _at(_rev, "2025-04-03") / 1e9
check("A2 ★PIT：2024 年报（174.14B）只在 2025-04-03 之后可见",
      _v_0402 < 170.0 and abs(_v_0403 - 174.144) < 1.0,
      "2025-04-02=%.2fB  2025-04-03=%.2fB（FY2024=174.14B）" % (_v_0402, _v_0403))

# A3 —— 累计/单季判定（往返 + 反证）
_idx = pd.to_datetime(["2024-03-31", "2024-06-30", "2024-09-30", "2024-12-31",
                       "2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31"],
                      format="%Y-%m-%d")
_single = pd.Series([10.0, 12.0, 11.0, 15.0, 9.0, 13.0, 12.0, 16.0], index=_idx)
_cum = _single.groupby(_idx.year).cumsum()
_ok_cum = F.is_cumulative(_cum) is True and F.is_cumulative(_single) is False
_back = F._dequarter(_cum)
_round = bool(np.allclose(_back.to_numpy(dtype=float), _single.to_numpy(dtype=float), equal_nan=True))
check("A3 ★累计/单季判定：累计被识别并还原、单季不误判",
      _ok_cum and _round,
      "is_cum(cum)=%s is_cum(single)=%s round_trip=%s" % (
          F.is_cumulative(_cum), F.is_cumulative(_single), _round))

# A4 —— 跨源一致性（pb × 权益 vs 收盘 × 股本）
_px = D.read_panel(["600519.SH"], "2024-10-01", "2024-12-31", fields=("close",))["close"]
_val = F.load_valuation_panel(["600519.SH"], "2024-10-01", "2024-12-31")
_ratios = []
for d in ("2024-10-28", "2024-12-02", "2024-12-31"):
    try:
        eq = float(_p["fund:total_equity"]["600519.SH"].loc[d])
        sh = float(_p["fund:shares_diluted"]["600519.SH"].loc[d])
        pb = float(_val["val:pb"]["600519.SH"].loc[d])
        cl = float(_px["600519.SH"].loc[d])
        _ratios.append((pb * eq) / (cl * sh))
    except Exception:  # noqa: BLE001
        pass
_ok4 = bool(_ratios) and all(0.8 <= r <= 1.3 for r in _ratios)
check("A4 跨源一致性：pb×权益 ≈ close×股本（0.8~1.3）",
      _ok4, "ratios=%s（偏差来自 pb 用全部权益/股本口径）" % [round(r, 3) for r in _ratios])

# A5 —— fundamental zoo 真跑
from quantlab.adapters import factor_bench as fb  # noqa: E402

_t0 = time.time()
_res = fb.run_zoo_bench("fundamental", n=40, start="2023-01-01", end="2025-12-31",
                        horizon=5, top=5, n_random_seeds=2)
_sum = fb.bench_summary(_res, top_k=5)
check("A5 fundamental zoo：20/20 可测、0 跳过（%.1fs）" % (time.time() - _t0),
      _sum.get("status") == "ok" and _sum.get("n_alphas_tested") == 20
      and int(_sum.get("n_skipped") or 0) == 0 and _sum.get("random_control") is True,
      "tested=%s skipped=%s counts=%s" % (_sum.get("n_alphas_tested"),
                                          _sum.get("n_skipped"), _sum.get("counts")))

# A6 —— 反证：空面板 / 无财报代码
try:
    _empty = F.attach({"close": pd.DataFrame()})
    _ok_empty = isinstance(_empty, dict)
except Exception as exc:  # noqa: BLE001
    _ok_empty = False
    print("   attach(empty) raised", type(exc).__name__, exc)
_idxp = F.load_fundamental_panel(["SH.000300"], "2024-01-01", "2024-12-31")
_idx_nan = all(v.to_numpy(dtype=float)[np.isfinite(v.to_numpy(dtype=float))].size == 0
               for v in _idxp.values()) if _idxp else True
check("A6 反证：空面板不抛、指数代码（无财报）→ NaN 不填 0",
      _ok_empty and _idx_nan,
      "empty_ok=%s index_fund_nan=%s" % (_ok_empty, _idx_nan))

# A7 —— 只读
_before = {}
for db in (F.FIN_TS_DB, F.FIN_DB, F.VAL_DB):
    if db.is_file():
        st = db.stat()
        _before[str(db)] = (st.st_mtime_ns, st.st_size)
F.load_fundamental_panel(["600519.SH", "000001.SZ"], "2024-01-01", "2024-06-30")
F.load_valuation_panel(["600519.SH"], "2024-01-01", "2024-06-30")
_after = {}
for db in (F.FIN_TS_DB, F.FIN_DB, F.VAL_DB):
    if db.is_file():
        st = db.stat()
        _after[str(db)] = (st.st_mtime_ns, st.st_size)
check("A7 只读：三个财务/估值库 mtime+size 不变",
      _before == _after, "unchanged=%s" % (_before == _after))

# A8 —— 存活表已覆盖 5/5 库（若已归档）
try:
    _sv = fb.latest_survival()
    _tot = _sv.get("total") or {}
    _ok8 = _sv.get("ok") and int(_tot.get("n_zoos_ok") or 0) == int(_tot.get("n_zoos") or -1) == 5
    _d8 = "zoos_ok=%s/%s tested=%s" % (_tot.get("n_zoos_ok"), _tot.get("n_zoos"), _tot.get("tested"))
except Exception as exc:  # noqa: BLE001
    _ok8, _d8 = False, "%s: %s" % (type(exc).__name__, exc)
check("A8 存活表覆盖 5/5 库", _ok8, _d8)

# A9 —— ★毛利口径：累计→差分→TTM，且与「毛利率×TTM营收」在总量上一致
_p9 = F.load_fundamental_panel(["600519.SH", "000001.SZ"], "2024-06-01", "2025-06-30")
_gp = _p9["fund:gross_profitability"]
_mao = float(_gp["600519.SH"].dropna().iloc[-1])
_bank = _gp["000001.SZ"].dropna()
_ok_mao = 0.45 <= _mao <= 0.60
_ok_bank = _bank.empty          # 银行毛利率=0 ⇒ 不可用（NaN），不填 0
# 两法一致性：30 只样本、同一交易日，中位相对差 ≤5%
_codes30 = D.universe(n=30, asof="2025-12-31")
_p30 = F.load_fundamental_panel(_codes30, "2024-06-01", "2025-06-30")
_gp30 = _p30["fund:gross_profitability"]
_rev30 = _p30["fund:revenue"]
_ta30 = _p30["fund:total_assets"]
import sqlite3 as _sq  # noqa: E402

_con = _sq.connect("file:%s?mode=ro" % F.FIN_DB.as_posix(), uri=True)
_gm = {r[0]: r[1] for r in _con.execute(
    "select code,gross_margin from pershare_index where m_timetag='20241231'") if r[0] in set(_codes30)}
_rel = []
for _c in _codes30:
    try:
        g = float(_gp30[_c].loc["2025-03-31"]); rv = float(_rev30[_c].loc["2025-03-31"])
        ta = float(_ta30[_c].loc["2025-03-31"]); m = _gm.get(_c)
        if not (np.isfinite(g) and np.isfinite(rv) and np.isfinite(ta) and m):
            continue
        old = (m / 100.0) * rv / ta
        if old:
            _rel.append(abs(g - old) / abs(old))
    except Exception:  # noqa: BLE001
        continue
_med = float(np.median(_rel)) if _rel else 9.9
check("A9 ★毛利口径：茅台 0.45~0.60 / 银行 NaN / 与旧代理中位差 ≤5%",
      _ok_mao and _ok_bank and _med <= 0.05,
      "茅台 gp=%.4f bank_nan=%s n=%d median_rel=%.2f%%" % (
          _mao, _ok_bank, len(_rel), 100 * _med))

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)
