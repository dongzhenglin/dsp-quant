# -*- coding: utf-8 -*-
r"""validation/test_quantlab_factors.py — ★2026-12-06 quantlab/factors 守卫

为什么有这一组
--------------
`quantlab/factors/` 移植自 Vibe-Trading 的 `agent/src/factors/`：**478 个 alpha**
（alpha101 101 / gtja191 191 / qlib158 154 / academic 12 / fundamental 20）
+ 算子层 + alpha 注册表 + **带随机对照的严格 IC 基准**。

随机对照是这一层最值钱的东西：把因子在每个截面内打乱后重算 IC，得到「零信息但
同分布」的基线，`alpha_t = (因子IC均值 − 随机IC均值) 的 t 统计量`，因此能把
「真信号」和「搜索出来的」分开。也正因为如此，这里既钉住**库存量**（少一个样本都
要报），也钉住**无前视**（前瞻收益必须真前瞻）与**纯函数性**（因子层不得触网/触库）。

断言
----
  A1 注册表：478 个 alpha，各库计数与上游一致，failed=0
  A2 selftest 10 条全绿（含 478 个 alpha 全量 compute 扫描、植入信号 vs 噪声分类）
  A3 全部移植文件带 provenance 行，且无 `src.factors` 残留
  A4 反证：未知 alpha 必须报错；缺列 alpha 必须 SkipAlpha（不是静默 0）
  A5 前瞻收益无前视：末 horizon 行全 NaN，且 h=1 等于 close.shift(-1)/close-1
  A6 因子层为纯函数：zoo/base 无网络/数据库 import
  A7 IC 计算：因子=未来收益时 IC≈1，随机收益时 |IC| 小（区分力）

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_quantlab_factors.py
"""
import io
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
BASE = Path(__file__).resolve().parent.parent

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== 2026-12-06 quantlab/factors（478 alpha + 严格 IC 基准） ==")

from quantlab.factors.registry import get_default_registry  # noqa: E402

FZ = BASE / "quantlab" / "factors"

# A1 —— 库存
_reg = get_default_registry()
_counts = {}
for aid in _reg.list():
    a = _reg.get(aid)
    z = getattr(a, "zoo", None) or (a.meta or {}).get("zoo") or "unknown"
    _counts[z] = _counts.get(z, 0) + 1
_total = sum(_counts.values())
_health = _reg.health() if hasattr(_reg, "health") else {}
_expect = {"alpha101": 101, "gtja191": 191, "qlib158": 154, "academic": 12, "fundamental": 20}
check("A1 注册表 478 个 alpha，各库计数与上游一致",
      _total == 478 and _counts == _expect and not (_health.get("errors") or []),
      "total=%d %s health_loaded=%s" % (_total, _counts, _health.get("loaded")))

# A2 —— selftest
from quantlab.factors.selftest import run as f_selftest  # noqa: E402

_r = f_selftest()
_failed = [c for c in _r["cases"] if not c["ok"]]
check("A2 selftest 全绿（%d 条，含 478 alpha 扫描）" % (_r["ok"] + _r["fail"]),
      _r["fail"] == 0 and _r["ok"] >= 8,
      "ok=%d fail=%d %s" % (_r["ok"], _r["fail"], [(c["name"], c["detail"]) for c in _failed][:4]))

# A3 —— provenance + 无 src.factors 残留
_all_py = sorted(FZ.rglob("*.py"))
_miss, _left = [], []
for p in _all_py:
    if p.name in ("__init__.py", "selftest.py", "universes.py", "forward.py"):
        continue
    txt = io.open(p, encoding="utf-8").read()
    if "from src.factors" in txt or "import src.factors" in txt:
        _left.append(p.relative_to(FZ).as_posix())
    if "移植自 HKUDS/Vibe-Trading" not in txt:
        _miss.append(p.relative_to(FZ).as_posix())
check("A3 移植文件带 provenance 且无 src.factors 残留",
      not _miss and not _left, ("missing=%s left=%s" % (_miss[:6], _left[:6])) if (_miss or _left)
      else "%d 个 .py 全带标记" % len(_all_py))

# A4 —— 反证：未知 alpha / 缺列
_err_unknown = _err_missing = None
try:
    _reg.get("definitely_not_an_alpha")
except Exception as exc:  # noqa: BLE001
    _err_unknown = type(exc).__name__
_rng = np.random.default_rng(9)
_idx = pd.date_range("2024-01-01", periods=80, freq="B")
_px = pd.DataFrame(np.exp(np.cumsum(_rng.normal(0, 0.01, (80, 8)), axis=0)) * 10,
                   index=_idx, columns=["S%d" % i for i in range(8)])
_panel_min = {"close": _px}                      # 故意缺 volume/open/vwap
try:
    _reg.compute("gtja191_001", _panel_min)
except Exception as exc:  # noqa: BLE001
    _err_missing = type(exc).__name__
check("A4 反证：未知 alpha 报错 / 缺列 alpha 抛 SkipAlpha",
      _err_unknown is not None and _err_missing == "SkipAlpha",
      "unknown=%s missing_col=%s" % (_err_unknown, _err_missing))

# A5 —— 前瞻收益无前视（h=1 逐行；h>1 按非重叠采样，但出现处必须等于 shift(-h)）
from quantlab.factors.bench import compute_forward_returns  # noqa: E402

_close = _px                                        # 本身就是 close 宽表
_fwd1 = compute_forward_returns({"close": _close}, horizon=1)
_shift1 = _close.shift(-1) / _close - 1.0
_ok_h1 = np.allclose(_fwd1.to_numpy(), _shift1.to_numpy(), equal_nan=True)
_fwd3 = compute_forward_returns({"close": _close}, horizon=3)
_shift3 = _close.shift(-3) / _close - 1.0
_mask = _fwd3.notna()
_ok_h3_values = bool(_mask.to_numpy().any()) and np.allclose(
    _fwd3.to_numpy()[_mask.to_numpy()], _shift3.to_numpy()[_mask.to_numpy()], equal_nan=True)
_tail_nan = bool(np.isnan(_fwd3.to_numpy()[-3:, :]).all())
check("A5 前瞻收益：h=1 等于 shift(-1)；h=3 采样值等于 shift(-3)；末 h 行 NaN",
      _ok_h1 and _ok_h3_values and _tail_nan,
      "h1_exact=%s h3_values=%s tail_nan=%s sampling=%d/%d 行有值" % (
          _ok_h1, _ok_h3_values, _tail_nan, int(_mask.to_numpy().sum()), _fwd3.size))

# A6 —— 纯函数
_imp_re = re.compile(r"^\s*(?:import|from)\s+(requests|urllib|sqlite3|yfinance|data\.|backtest\.)\b", re.M)
_dirty = []
for p in [FZ / "base.py", FZ / "registry.py", FZ / "bench.py", FZ / "analysis.py"] + \
         sorted(FZ.glob("zoo/*/*.py")):
    txt = io.open(p, encoding="utf-8").read()
    if _imp_re.search(txt):
        _dirty.append(p.relative_to(FZ).as_posix())
check("A6 因子层无网络/数据库 import（base/registry/bench/zoo）",
      not _dirty, _dirty[:6] or "clean（%d 文件）" % len(list(FZ.glob("zoo/*/*.py"))))

# A7 —— IC 区分力
from quantlab.factors.analysis import compute_ic_series  # noqa: E402

_ret = _close.pct_change(fill_method=None).shift(-1)
_ic_planted = compute_ic_series(_ret, _ret)
_rng2 = np.random.default_rng(4)
_noise = pd.DataFrame(_rng2.normal(size=_ret.shape), index=_ret.index, columns=_ret.columns)
_ic_noise = compute_ic_series(_noise, _ret)
_m_planted = float(_ic_planted.dropna().mean())
_m_noise = float(_ic_noise.dropna().mean())
check("A7 IC：因子=未来收益 ⇒ IC≈1；随机 ⇒ |IC| 小",
      _m_planted > 0.99 and abs(_m_noise) < 0.10,
      "ic_planted=%.4f ic_noise=%.4f" % (_m_planted, _m_noise))

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)
