# -*- coding: utf-8 -*-
r"""validation/test_quantlab_adapters.py — ★2026-12-06 quantlab 适配层端到端守卫

为什么有这一组
--------------
前四组（core/analysis/factors/strategy）都只验「合成数据上算得对」。
这一组验的是**接进 DSHQuant 真实数据之后还对不对**，即：
`bars.db` 宽表 → 478 alpha 严格 IC 基准 → 回测归档深度体检 → 篮子风险透视 →
指数 regime。数据边界一旦踩错（复权口径、指数不复权、收益链用错价格），
上面所有数字都会「看起来正常但是错的」，所以这里对每条口径都做**可证伪断言**。

断言
----
  A1 宽表：40 只股票可读，`returns` 恒等于 `close.pct_change(qfq)`
  A2 基准：hs300/zz500/zz1000 都到**最新交易日**（指数走 adjust=none）
  A3 前瞻收益：真实数据末 h 行全 NaN（无前视）
  A4 反证：PIT 股票池随 asof 变化，且**不含指数代码**（SH./SZ./BJ. 前缀）
  A5 真实因子基准：academic 12 个全测、随机对照开启、四类计数自洽
  A6 回测深度体检：`drawdown.total>=1`、DSR 有 survives、`json.dumps(allow_nan=False)` 可过
  A7 篮子风险透视：逐标的贡献之和 == 年化波动（1e-6）
  A8 反证：单指数 regime 必须显式不可用；双指数可用且给出 episodes
  A9 反证：空收益序列必须 `ok=False`（不得安静返回 0）
  A10 只读：`deep_check(write=False)` 前后 `output/quantlab/*.json` 数量不变

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_quantlab_adapters.py
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
BASE = Path(__file__).resolve().parent.parent

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== 2026-12-06 quantlab 适配层（真实 A 股数据端到端） ==")

from quantlab.adapters import backtest as bt  # noqa: E402
from quantlab.adapters import data as dt  # noqa: E402

if not dt.db_available():
    print("  --  bars.db 不可用，跳过（这是数据缺失，不是代码失败）")
    print("=" * 64)
    print("PASS 1 / FAIL 0")
    sys.exit(0)

DAYS = dt.trading_days("20150101", "20991231")
LAST = DAYS[-1]
START = "2023-01-01"
CODE_N = 40

# A1 —— 宽表 + 收益口径
_codes = dt.universe(n=CODE_N, asof=LAST)
_panel = dt.load_panel(codes=_codes, start=START, end=LAST)
_close = _panel.get("close")
_ret = _panel.get("returns")
_manual = _close.pct_change(fill_method=None)
_ret_ok = (_close is not None and not _close.empty
           and _ret.shape == _close.shape
           and bool(((_ret - _manual).abs().max().max()) < 1e-12))
check("A1 宽表：%d 只 / %d 日，returns 恒等 close.pct_change(qfq)" % (
          _close.shape[1] if _close is not None else 0,
          _close.shape[0] if _close is not None else 0),
      _ret_ok and _panel["_meta"]["return_basis"].startswith("close.pct_change"),
      "max|Δ|=%.2e basis=%s" % (
          float((_ret - _manual).abs().max().max()) if _ret_ok else -1,
          _panel["_meta"].get("return_basis")))

# A2 —— 基准新鲜度
_bench = {}
for nm in ("hs300", "zz500", "zz1000"):
    s = dt.benchmark_returns(nm, "2024-01-01", LAST)
    _bench[nm] = (len(s), str(s.index[-1]) if len(s) else None)
_bench_ok = all(v[0] > 400 and v[1] == LAST for v in _bench.values())
check("A2 基准：三只指数都到最新交易日 %s" % LAST, _bench_ok, _bench)

# A3 —— 无前视
_fwd = dt.forward_returns(_close, horizon=5)
_tail = bool(_fwd.iloc[-5:].isna().all().all())
_head_ok = True
try:
    import numpy as np

    a = _close.iloc[5:8].to_numpy()
    b = _fwd.iloc[0:3].to_numpy()
    c = _close.iloc[0:3].to_numpy()
    _head_ok = bool(np.allclose(b, a / c - 1.0, equal_nan=True))
except Exception:  # noqa: BLE001
    _head_ok = False
check("A3 前瞻收益：末 5 行全 NaN + 首行等于 close[+5]/close-1", _tail and _head_ok,
      "tail_nan=%s head_ok=%s" % (_tail, _head_ok))

# A4 —— 反证：PIT 池随时间变化 + 无指数代码
_u1 = dt.universe(n=20, asof="2024-06-28")
_u2 = dt.universe(n=20, asof=LAST)
_idx_like = [c for c in _u1 + _u2 if c.startswith(("SH.", "SZ.", "BJ."))]
check("A4 反证：池随 asof 变化且不含指数代码",
      bool(_u1) and bool(_u2) and _u1 != _u2 and not _idx_like,
      "n1=%d n2=%d overlap=%d idx=%s" % (len(_u1), len(_u2),
                                         len(set(_u1) & set(_u2)), _idx_like[:3]))

# A5 —— 真实因子基准
from quantlab.adapters import factor_bench as fb  # noqa: E402

_res = fb.run_zoo_bench("academic", n=CODE_N, start=START, end=LAST,
                        horizon=5, top=5, n_random_seeds=3)
_sum = fb.bench_summary(_res, top_k=5)
_ct = _sum.get("counts") or {}
_sum_test = sum(int(_ct.get(k) or 0) for k in
                ("confirmed_alive", "train_only", "noise", "reversed_strict"))
_bench_ok = (_sum.get("status") == "ok" and _sum.get("n_alphas_tested") == 12
             and _sum_test == 12 and _sum.get("random_control") is True
             and all(isinstance(r.get("alpha_t_full"), (int, float))
                     for r in _sum.get("top") or []))
check("A5 真实因子基准：academic 12 个全测 + 随机对照 + 四类计数自洽",
      _bench_ok, "status=%s tested=%s counts=%s rc=%s" % (
          _sum.get("status"), _sum.get("n_alphas_tested"), _ct,
          _sum.get("random_control")))

# A6 —— 深度体检（真实归档）
_arch = bt.list_archives()
_key = (_arch["latest"][0]["key"] if _arch.get("latest") else None)
if _key:
    _dc = bt.deep_check_archive(_key, write=False, n_trials=20)
    _dd_total = int(((_dc.get("drawdown") or {}).get("episodes") or {}).get("total") or 0)
    _dsr = _dc.get("deflated_sharpe") or {}
    _safe = True
    try:
        json.dumps(_dc, allow_nan=False)
    except Exception:  # noqa: BLE001
        _safe = False
    _mkeys = len((_dc.get("metrics") or {}))
    check("A6 深度体检：回撤区间>=1 / DSR 有 survives / JSON 严格安全",
          _dc.get("ok") and _dd_total >= 1 and "survives" in _dsr and _safe and _mkeys >= 20,
          "key=%s episodes=%d dsr_survives=%s json_safe=%s metric_keys=%d" % (
              _key, _dd_total, _dsr.get("survives"), _safe, _mkeys))
else:
    check("A6 深度体检：回撤区间>=1 / DSR 有 survives / JSON 严格安全", False,
          "没有 output/backtest_archive/latest_*.json")

# A7 —— 篮子风险透视
_w = {c: 1.0 / 5 for c in _codes[:5]}
_xr = bt.risk_xray_basket(_w, start=START, end=LAST)
_rep = (_xr.get("report") or {})
_rc = _rep.get("risk_contributions") or {}
_rc_sum = sum(float(a.get("risk_contribution") or 0.0) for a in _rc.get("assets") or [])
_vol = float(_rc.get("annualized_volatility") or 0.0)
check("A7 风险透视：逐标的贡献之和 == 年化波动",
      _xr.get("ok") and _rc.get("status") == "ok" and abs(_rc_sum - _vol) < 1e-6,
      "sum=%.10f vol=%.10f" % (_rc_sum, _vol))

# A8 —— 反证：regime 单指数不可用 / 双指数可用
_r1 = bt.regime_timeline(("hs300",), start="2023-01-01", end=LAST)
_r2 = bt.regime_timeline(("hs300", "zz500"), start="2023-01-01", end=LAST)
_r1_off = _r1.get("available") is False and "reason" in _r1
_r2_on = "episodes" in _r2 and len(_r2.get("episodes") or []) >= 1 and _r2.get("labels")
check("A8 反证：单指数 regime 显式不可用 / 双指数给出 episodes",
      _r1_off and bool(_r2_on),
      "single=%s dual_labels=%s episodes=%d" % (
          _r1_off, _r2.get("labels"), len(_r2.get("episodes") or [])))

# A9 —— 反证：空序列必须失败
_empty = bt.deep_check([], None)
check("A9 反证：空收益序列 ok=False（不静默返回 0）",
      _empty.get("ok") is False and _empty.get("error"), _empty.get("error"))

# A10 —— 只读
_qdir = bt.OUT_DIR
_before = len(list(_qdir.glob("*.json"))) if _qdir.is_dir() else 0
if _key:
    bt.deep_check_archive(_key, write=False, n_trials=5)
_after = len(list(_qdir.glob("*.json"))) if _qdir.is_dir() else 0
check("A10 只读：write=False 不落新文件", _before == _after,
      "before=%d after=%d dir=%s" % (_before, _after, _qdir))

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)
