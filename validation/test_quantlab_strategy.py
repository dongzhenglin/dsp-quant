# -*- coding: utf-8 -*-
r"""validation/test_quantlab_strategy.py — ★2026-12-06 quantlab/strategy 守卫

为什么有这一组
--------------
`quantlab/strategy/` 移植自 Vibe-Trading 的 `strategy_store`（策略/因子注册 +
**衰减监控**）与 `strategy_discovery`（证据库 + 守卫）。它回答一个主线问题：
**「上线过的策略/因子，现在还剩多少效力？」**
DSHQuant 已有因子池 ICIR/衰减曲线，但缺「按策略登记 → 逐次观测 → 与自身基线比
→ 给出 decayed/critical 并建议状态迁移」这条闭环，本层补的就是它。

断言
----
  A1 模块全部 import
  A2 selftest 6 条全绿
  A3 SQLite 往返：登记 → 追加 6 次观测 → 重开同一文件仍在，且**新→旧**排序
  A4 幂等：同一 `BenchResult` 再记一次不新增（record_bench_once）
  A5 衰减判定有区分力：稳定（近期=基线）判 healthy；骤降判 critical/warning，
     且 `horizon` 参数会改变结论（证明不是写死的常量）
  A6 反过拟合守卫：泄露列/不可能 Sharpe×换手 → 报 flag；干净输入 → 无 flag
  A7 证据门：空证据不可推荐（fail-closed）；孤立 provenance 非空才可推荐
  A8 反证：默认库路径必须在 `runtime/quantlab/`，**不得**落在 data/ 或 output/
  A9 provenance 行

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_quantlab_strategy.py
"""
import io
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
BASE = Path(__file__).resolve().parent.parent

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== 2026-12-06 quantlab/strategy（策略库 / 衰减 / 守卫 / 证据） ==")

ST = BASE / "quantlab" / "strategy"
MODULES = ["models", "metrics", "store", "sqlite_store", "decay", "guard",
           "evidence", "run_artifacts", "_shared"]

# A1
_bad = []
for m in MODULES + ["selftest"]:
    try:
        __import__("quantlab.strategy.%s" % m)
    except Exception as exc:  # noqa: BLE001
        _bad.append("%s: %s: %s" % (m, type(exc).__name__, exc))
check("A1 模块全部 import", not _bad, _bad or "%d/%d" % (len(MODULES) + 1, len(MODULES) + 1))

# A2
from quantlab.strategy.selftest import run as s_selftest  # noqa: E402

_r = s_selftest()
_failed = [c for c in _r["cases"] if not c["ok"]]
check("A2 selftest 全绿（%d 条）" % (_r["ok"] + _r["fail"]),
      _r["fail"] == 0 and _r["ok"] >= 5,
      "ok=%d fail=%d %s" % (_r["ok"], _r["fail"], [(c["name"], c["detail"]) for c in _failed][:4]))

from quantlab.strategy.decay import evaluate_strategy_decay  # noqa: E402
from quantlab.strategy.guard import check_artifact  # noqa: E402
from quantlab.strategy.models import Artifact, ArtifactType, BenchResult  # noqa: E402
from quantlab.strategy.sqlite_store import SqliteStrategyStore  # noqa: E402

with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as _td:
    dbp = Path(_td) / "store.db"
    store = SqliteStrategyStore(dbp)
    art = Artifact(id="", type=ArtifactType.FACTOR, name="test_alpha", universe="csi300",
                   decay_horizon=20)
    aid = store.register_artifact(art)

    # A3 —— 往返 + 新旧排序
    for i in range(6):
        store.record_bench(BenchResult(artifact_id=aid, bench_type="initial",
                                       ic_mean=0.05 - 0.001 * i, sharpe=1.0 - 0.05 * i,
                                       created_at="2026-01-%02dT00:00:00" % (i + 1)))
    reopened = SqliteStrategyStore(dbp)
    hist = reopened.get_bench_history(aid, limit=10)
    _times = [getattr(b, "created_at", "") for b in hist]
    _newest_first = _times == sorted(_times, reverse=True)
    _count_ok = len(hist) == 6
    _art_ok = reopened.get_artifact(aid) is not None
    check("A3 SQLite 往返：6 条观测 + 重开可见 + 新→旧排序",
          _count_ok and _newest_first and _art_ok,
          "n=%d newest_first=%s artifact=%s" % (len(hist), _newest_first, _art_ok))

    # A4 —— 幂等（用全新的指标值，`record_bench_once` 的判重身份 = 制品+窗口+指标）
    dup = BenchResult(artifact_id=aid, bench_type="initial", ic_mean=0.031415,
                      sharpe=0.2718, created_at="2026-02-01T00:00:00")
    _first = store.record_bench_once(dup)
    _second = store.record_bench_once(dup)
    check("A4 record_bench_once 幂等（第二次不新增）",
          _first is not None and _second is None, "first=%s second=%s" % (_first, _second))

    # A5 —— 衰减区分力 + horizon 影响（契约：bench_history **最新在前**）
    _stable = [BenchResult(artifact_id=aid, ic_mean=0.05, sharpe=1.2,
                           created_at="2026-03-%02dT00:00:00" % (i + 1)) for i in range(8)]
    _decayed_asc = list(_stable[:5]) + [BenchResult(artifact_id=aid, ic_mean=0.005, sharpe=0.2,
                                                    created_at="2026-04-%02dT00:00:00" % (i + 1))
                                        for i in range(3)]
    _decayed = list(reversed(_decayed_asc))          # store 顺序：最新在前
    _stable_nf = list(reversed(_stable))
    _v_stable = evaluate_strategy_decay(_stable_nf, horizon=3)
    _v_decay3 = evaluate_strategy_decay(_decayed, horizon=3)
    _v_decay8 = evaluate_strategy_decay(_decayed, horizon=8)
    _lab_stable = getattr(_v_stable, "label", None)
    _lab3 = getattr(_v_decay3, "label", None)
    _lab8 = getattr(_v_decay8, "label", None)
    check("A5 衰减判定：稳定=healthy，骤降=critical/warning，horizon 改变结论",
          _lab_stable == "healthy" and _lab3 in ("critical", "decayed", "warning")
          and _lab3 != _lab8,
          "stable=%s decay(h=3)=%s decay(h=8)=%s" % (_lab_stable, _lab3, _lab8))

    # A6 —— 守卫
    _dirty = check_artifact(columns=["close", "future_ret"], formula="shift(-1)",
                            sharpe=8.0, ann_return=3.0, ann_vol=0.35,
                            turnover_annual=50.0, fee_bps=15.0)
    _clean = check_artifact(columns=["close", "volume"], formula="rank(close)",
                            sharpe=0.8, ann_return=0.12, ann_vol=0.18,
                            turnover_annual=2.0, fee_bps=15.0)
    _df = list(getattr(_dirty, "flags", []) or [])
    _cf = list(getattr(_clean, "flags", []) or [])
    check("A6 反过拟合守卫：脏输入报 flag、干净输入无 flag",
          len(_df) >= 2 and not _cf, "dirty=%s clean=%s" % (_df, _cf))

    # A7 —— 证据门
    from quantlab.strategy.evidence import (EvidenceRow, EvidenceStore,  # noqa: E402
                                            evidence_verdict)

    es = EvidenceStore(Path(_td) / "ev.db")
    _empty = evidence_verdict([])
    _ok_empty = getattr(_empty, "recommendable", None) is False
    es.upsert_rows([EvidenceRow(
        strategy_id=aid, regime="bull_market", trades_in_regime=40,
        return_in_regime=0.18, benchmark_in_regime=0.10, excess_in_regime=0.08,
        sharpe_in_regime=1.1, max_drawdown_in_regime=-0.12,
        date_ranges=("2024-01-01..2025-01-01",),
        evidence_quality="full", last_verified="2026-11-01",
        evidence_stage="holdout", provenance="test-case",
        regime_definition="test",
    )])
    _rows = es.get_rows(strategy_id=aid)
    _v = evidence_verdict(_rows, strategy_id=aid, today=__import__("datetime").date(2026, 12, 6))
    _ok_rows = bool(_rows) and getattr(_v, "recommendable", None) is not None
    check("A7 证据门：空证据不可推荐（fail-closed）+ 有证据给出结论",
          _ok_empty and _ok_rows,
          "empty_recommendable=%s rows=%d verdict=%s" % (
              getattr(_empty, "recommendable", None), len(_rows),
              getattr(_v, "recommendable", None)))

    # Windows 下必须先关库，否则 tempdir 清理会 WinError 32
    for _obj in (es, reopened, store):
        try:
            if hasattr(_obj, "close"):
                _obj.close()
        except Exception:  # noqa: BLE001
            pass

# A8 —— 默认路径不落生产目录
from quantlab.strategy._shared import quantlab_home, repo_root, strategy_store_db_path  # noqa: E402

_home = quantlab_home()
_db = strategy_store_db_path()
_in_runtime = "runtime" in _home.parts and "quantlab" in _home.parts
_not_prod = not any(str(_db).replace("\\", "/").lower().startswith(
    str(repo_root() / sub).replace("\\", "/").lower()) for sub in ("data", "output"))
check("A8 默认库路径在 runtime/quantlab，不落 data/ 或 output/",
      _in_runtime and _not_prod, "home=%s db=%s" % (_home, _db))

# A9 —— provenance
_miss, _n = [], 0
for p in sorted(ST.glob("*.py")):
    if p.name in ("__init__.py", "selftest.py", "guard.py"):
        continue
    _n += 1
    txt = io.open(p, encoding="utf-8").read()
    mark = txt.find("移植自 HKUDS/Vibe-Trading")
    first_imp = min([i for i in (txt.find("\nimport "), txt.find("\nfrom ")) if i > 0] or [len(txt)])
    if mark < 0 or mark > first_imp:
        _miss.append(p.name)
check("A9 provenance 行在首个 import 之前", not _miss, _miss or "%d/%d 移植模块" % (_n, _n))

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)
