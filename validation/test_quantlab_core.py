# -*- coding: utf-8 -*-
r"""validation/test_quantlab_core.py — ★2026-12-06 quantlab/core 守卫（Vibe-Trading 数学原语移植）

为什么有这一组
--------------
`D:\DEEPSEEK\DSHQuant\quantlab\core\` 是从 HKUDS/Vibe-Trading（MIT）的
`agent/src/quantlib/` 移植来的纯数学层（19 个模块：风险度量、多重检验、交叉验证、
事件研究、因子模型、中性化、多因子组合、Brinsdon 归因、冲击成本、时序、期权、
固收、信用、微观结构、HRP…）。它是后面所有诊断/因子/策略结论的**分子**：
一个符号错误会静默污染全部下游。所以这里既跑模块自带的 34 条数值自检，也钉住
**移植纪律**（provenance 行、无 `src.*` 残留、缺依赖只在调用期降级）。

断言
----
  A1 19 个模块 + selftest 全部 import 成功
  A2 selftest 34 条全绿（数值对拍：BS 价格、VaR、回撤区间、DSR 单调、purged 折、
     带植入 CAR 的事件研究、因子模型系数回收、中性化残差相关性、Brinson 恒等…）
  A3 每个 .py 都带 provenance 行
  A4 反证：BS 价格判据有区分力（正确值过、错值不过）
  A5 反证：DSR 必须随 n_trials 单调下降（相等也判败）
  A6 无 `from src.` / `import src.` 残留；顶层不 import statsmodels/arch/cvxpy
  A7 ADF 在**没有 statsmodels** 的本机可用（随机游走不拒绝、白噪声拒绝）
  A8 缺 arch 时 `fit_garch` 抛 RuntimeError（不是 ImportError），且 import 不受影响

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_quantlab_core.py
"""
import io
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== 2026-12-06 quantlab/core（Vibe-Trading 数学原语） ==")

CORE = BASE / "quantlab" / "core"
MODULES = [
    "attribution", "combination", "copula", "credit", "crossvalidation", "eventstudy",
    "factormodel", "fixedincome", "impact", "microstructure", "multipletesting",
    "neutralization", "options", "portfolio", "risk", "timeseries", "units",
    "var_backtest", "volatility",
]

# A1 —— 全部可导入
bad_import = []
for m in MODULES + ["selftest"]:
    try:
        __import__("quantlab.core.%s" % m)
    except Exception as exc:  # noqa: BLE001
        bad_import.append("%s: %s: %s" % (m, type(exc).__name__, exc))
check("A1 19 模块 + selftest 全部 import", not bad_import, bad_import or "20/20")

# A2 —— 自带数值自检
from quantlab.core.selftest import run as core_selftest  # noqa: E402

_r = core_selftest()
_failed = [c for c in _r["cases"] if not c["ok"]]
check("A2 selftest 全绿（%d 条）" % (_r["ok"] + _r["fail"]),
      _r["fail"] == 0 and _r["ok"] >= 30,
      "ok=%d fail=%d %s" % (_r["ok"], _r["fail"],
                            [(c["name"], c["detail"]) for c in _failed][:4]))

# A3 —— provenance 行（移植文件必须在首个 import 之前；__init__/selftest 为本包新写）
missing_prov, _ported = [], 0
for p in sorted(CORE.glob("*.py")):
    if p.name in ("__init__.py", "selftest.py"):
        continue
    _ported += 1
    txt = io.open(p, encoding="utf-8").read()
    mark = txt.find("移植自 HKUDS/Vibe-Trading")
    first_imp = min([i for i in (txt.find("\nimport "), txt.find("\nfrom ")) if i > 0] or [len(txt)])
    if mark < 0 or mark > first_imp:
        missing_prov.append(p.name)
check("A3 每个移植模块的 provenance 行在首个 import 之前",
      not missing_prov, missing_prov or "%d/%d 移植模块" % (_ported, _ported))

# A4 —— 反证：BS 判据有区分力
from quantlab.core.options import bs_price  # noqa: E402

_good = abs(bs_price(100.0, 100.0, 1.0, 0.05, 0.2, "call") - 10.4506) < 1e-3
_wrong = abs(bs_price(100.0, 100.0, 1.0, 0.05, 0.2, "call") - 11.4506) < 1e-3
check("A4 反证：BS 判据能区分正确/错误价格", _good and not _wrong,
      "good=%s wrong=%s" % (_good, _wrong))

# A5 —— 反证：DSR 单调
from quantlab.core.multipletesting import deflated_sharpe_ratio  # noqa: E402

_d1 = deflated_sharpe_ratio(observed_sharpe=0.10, n_trials=1, n_observations=1000,
                            trial_sharpe_std=0.05)
_d100 = deflated_sharpe_ratio(observed_sharpe=0.10, n_trials=100, n_observations=1000,
                              trial_sharpe_std=0.05)
check("A5 反证：DSR 随 n_trials 单调下降（相等判败）",
      _d100.deflated_sharpe_ratio < _d1.deflated_sharpe_ratio,
      "dsr(1)=%.4f dsr(100)=%.4f" % (_d1.deflated_sharpe_ratio, _d100.deflated_sharpe_ratio))

# A6 —— 无 src.* 残留 / 顶层不 import 重依赖
_src_left, _top_heavy = [], []
for p in sorted(CORE.glob("*.py")):
    txt = io.open(p, encoding="utf-8").read()
    if "from src." in txt or "import src." in txt:
        _src_left.append(p.name)
    for line in txt.splitlines():
        t = line.strip()
        if t.startswith(("import statsmodels", "from statsmodels", "import arch", "import cvxpy")):
            _top_heavy.append("%s: %s" % (p.name, t))
check("A6 无 src.* 残留且顶层不 import statsmodels/arch/cvxpy",
      not _src_left and not _top_heavy, (_src_left + _top_heavy) or "clean")

# A7 —— ADF 在无 statsmodels 环境下可用
import numpy as np  # noqa: E402

from quantlab.core.timeseries import adf_test  # noqa: E402

_rng = np.random.default_rng(7)
_rw = adf_test(__import__("pandas").Series(np.cumsum(_rng.normal(0, 1, 400))), 0.05)
_wn = adf_test(__import__("pandas").Series(_rng.normal(0, 1, 400)), 0.05)
check("A7 ADF（无 statsmodels）：随机游走不拒绝 / 白噪声拒绝",
      (not _rw.get("is_stationary")) and bool(_wn.get("is_stationary")),
      "rw p=%.4f is_stationary=%s | wn p=%.4f is_stationary=%s" % (
          _rw.get("p_value", -1), _rw.get("is_stationary"),
          _wn.get("p_value", -1), _wn.get("is_stationary")))

# A8 —— 缺 arch 只在调用期抛 RuntimeError
from quantlab.core import timeseries as _ts  # noqa: E402

_err = None
try:
    _ts.fit_garch(__import__("pandas").Series(_rng.normal(0, 0.01, 300)))
except RuntimeError as exc:
    _err = "RuntimeError"
except Exception as exc:  # noqa: BLE001
    _err = type(exc).__name__
check("A8 缺 arch：fit_garch 抛 RuntimeError（import 不受影响）", _err == "RuntimeError",
      "raised=%s" % _err)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)
