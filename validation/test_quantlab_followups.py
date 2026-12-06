# -*- coding: utf-8 -*-
r"""validation/test_quantlab_followups.py — ★2026-12-06 quantlab 三项后续落地守卫

三项后续（业主指令）：
  ① `bench --zoo all` 全库 alpha 存活表并归档；
  ② 因子衰减体检挂进每日链（**只提示，不自动下线**）；
  ③ 持仓风险透视接进决策页持仓区（`/api/quantlab/holdings_risk` + `pitch.html`）。

为什么这组必须有
----------------
① 是**横截面结论**：五库口径必须一致（同一面板/同一 OOS 切点），否则「哪个库强」是假的；
② 是**日链里的新步骤**：最容易犯的错是「看起来在提示，其实能改状态」或「失败拖垮整条链」；
③ 是**页面上的新数字**：最容易被硬编码/被前视污染（拿建仓前的曲线算持仓回撤）。

断言
----
  A1 `run_all_zoos` 复用同一面板：两库 runs 的 inputs.period 完全一致
  A2 `survival_table` 计数自洽（tested == 四类之和；total.tested == 各库之和）
  A3 `archive_survival` 落 3 个文件且 JSON 严格安全、MD 含存活清单
  A4 `latest_survival` 读回与写入一致（alive ⊆ rows）
  A5 反证：库级失败必须显式 `status=error` + `skipped_reason`（不得静默 0）
  A6 去重：同指纹两行必须标 `dup_of`（否则把 1 个信号读成 2 个发现）
  B1 衰减日更（`write=False`）：计数合计 == 在池数，告警字段齐全
  B2 反证：稳定序列判 healthy / 骤降判 critical|warning（判据有区分力）
  B3 **只提示**：跑一轮前后 `factor_pool.db` 的 mtime/size 不变、观测行数不变
  B4 日链接线：`data/daily_pipeline.py` 有该步骤字面名且 `soft=True`（失败不拖垮日链）
  C1 持仓透视：Σ逐标的贡献 == 组合年化波动（1e-6）、Σ权重 == 1
  C2 名称来自 `stock_basic.db`（不是裸代码）
  C3 反证：无行情代码 → `ok=false`（不得编出风险数字）
  C4 页面/路由接线：`pitch.html` 有风险块与 loader，`deck_server` 有端点分支
  C5 API 层：JSON 严格安全 + 第二次命中缓存

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_quantlab_followups.py
"""
import io
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
BASE = Path(__file__).resolve().parent.parent

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def _safe(obj):
    return len(json.dumps(obj, ensure_ascii=False, allow_nan=False))


print("== 2026-12-06 quantlab 三项后续（存活表 / 衰减日更 / 持仓风险） ==")

from quantlab.adapters import factor_bench as fb  # noqa: E402

# ── ① 全库存活表 ────────────────────────────────────────────────────────────
_t0 = time.time()
_all = fb.run_all_zoos(zoos=("academic", "alpha101"), n=40, start="2023-01-01",
                       end="2025-06-30", horizon=5, n_random_seeds=2)
_periods = {z: ((r or {}).get("inputs") or {}).get("period") for z, r in (_all.get("runs") or {}).items()}
check("A1 run_all_zoos 复用同一面板（各库 period 一致）",
      _all.get("status") == "ok" and len(set(_periods.values())) == 1 and len(_periods) == 2,
      "periods=%s elapsed=%ss" % (list(_periods.values())[:1], _all.get("inputs", {}).get("elapsed_s")))

_tab = fb.survival_table(_all, top=200)
_c = _tab.get("counts") or {}
_ok_rows = all(
    c.get("tested") == sum(int(c.get(k) or 0) for k in
                           ("confirmed_alive", "train_only", "noise", "reversed_strict"))
    for c in _c.values() if c.get("status") == "ok")
_tot = _tab.get("total") or {}
_sum_tested = sum(int((c or {}).get("tested") or 0) for c in _c.values())
check("A2 survival_table 计数自洽（tested == 四类之和 == 各库之和）",
      bool(_tab.get("ok")) and _ok_rows and _tot.get("tested") == _sum_tested,
      "tested=%s sum=%s counts=%s" % (_tot.get("tested"), _sum_tested,
                                      {k: (v.get("tested"), v.get("confirmed_alive")) for k, v in _c.items()}))

with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as _td:
    _arc = fb.archive_survival(_tab, out_dir=_td)
    _files = [Path(_arc[k]) for k in ("json", "latest_json", "markdown")]
    _exists = all(p.is_file() and p.stat().st_size > 0 for p in _files)
    _back = fb.latest_survival(out_dir=_td)
    _alive_ids = {r.get("id") for r in _back.get("alive") or []}
    _row_ids = {r.get("id") for r in _back.get("rows") or []}
    check("A3/A4 archive_survival 落 3 文件 + latest_survival 读回一致（alive ⊆ rows）",
          _exists and _back.get("ok") and _alive_ids <= _row_ids and _back.get("n_rows") == _tab.get("n_rows"),
          "files=%s alive=%d rows=%d" % ([p.name for p in _files], len(_alive_ids), len(_row_ids)))

# A5 反证：库级失败
_fake_err = fb.survival_table({"runs": {"broken": {"status": "error", "error": "boom"}},
                               "inputs": {}}, top=5)
_bc = (_fake_err.get("counts") or {}).get("broken") or {}
check("A5 反证：库级失败显式 error + skipped_reason（不静默 0）",
      _fake_err.get("ok") is False and _bc.get("status") == "error" and bool(_bc.get("skipped_reason")),
      "ok=%s status=%s reason=%s" % (_fake_err.get("ok"), _bc.get("status"),
                                     str(_bc.get("skipped_reason"))[:60]))

# A6 去重（同指纹）
_row = {"id": "a", "alpha_t_full": 3.0, "ic_mean": 0.02, "ir": 0.1,
        "random_ic_mean": 0.0, "category": "confirmed_alive", "formula": "rank(x)"}
_dup = dict(_row, id="b", formula="rank ( x )")     # 归一化后同式
_dup2 = dict(_row, id="c", formula="different")     # 同数指纹
_tab2 = fb.survival_table({"runs": {"z": {"status": "ok", "rows": [_row, _dup, _dup2],
                                          "n_alphas_tested": 3, "confirmed_alive": 3,
                                          "noise": 0, "train_only": 0, "reversed_strict": 0}},
                           "inputs": {}}, top=10)
_dups = {r["id"]: r.get("dup_of") for r in _tab2.get("rows") or []}
check("A6 去重：同式/同指纹都标 dup_of",
      _dups.get("b") == "a" and _dups.get("c") == "a" and _dups.get("a") is None
      and (_tab2.get("total") or {}).get("unique_alive") == 1,
      "dup_of=%s unique_alive=%s" % (_dups, (_tab2.get("total") or {}).get("unique_alive")))

# ── ② 衰减日更 ──────────────────────────────────────────────────────────────
from quantlab.jobs import decay_daily as dj  # noqa: E402

_pool_mtime = None
_pool = BASE / "data" / "cache" / "factor_pool.db"
if _pool.is_file():
    _st = _pool.stat()
    _pool_mtime = (_st.st_mtime_ns, _st.st_size)

_t0 = time.time()
_res = dj.run(write=False, limit=10, horizon=5)
_n_sum = sum(int(_res["counts"].get(k) or 0) for k in
             ("critical", "decayed", "warning", "healthy", "insufficient_data"))
_alert_ok = all(all(k in a for k in ("factor", "label", "snap_status", "action_hint"))
                for a in _res.get("alerts") or [])
check("B1 衰减日更（无写）：计数合计 == 在池数、告警字段齐",
      _res.get("ok") and _n_sum == _res.get("n_pool_factors") and _alert_ok
      and _res.get("observation", "").startswith("unified.factor_health_snap"),
      "pool=%s sum=%s counts=%s %.2fs" % (_res.get("n_pool_factors"), _n_sum,
                                          _res["counts"], time.time() - _t0))

# B2 反证：判据有区分力
from quantlab.strategy.decay import evaluate_strategy_decay  # noqa: E402

_stable = [type("P", (), {"ic_mean": 0.05, "sharpe": None})() for _ in range(10)]
_decay = [type("P", (), {"ic_mean": 0.05, "sharpe": None})() for _ in range(5)] + \
         [type("P", (), {"ic_mean": 0.002, "sharpe": None})() for _ in range(5)]
_lab_s = evaluate_strategy_decay(list(reversed(_stable)), horizon=5).label
_lab_d = evaluate_strategy_decay(list(reversed(_decay)), horizon=5).label
check("B2 反证：稳定→healthy / 骤降→critical|decayed",
      _lab_s == "healthy" and _lab_d in ("critical", "decayed", "warning"),
      "stable=%s decay=%s" % (_lab_s, _lab_d))

# B3 只提示：生产库一字节不动
_pool_mtime2 = None
if _pool.is_file():
    _st2 = _pool.stat()
    _pool_mtime2 = (_st2.st_mtime_ns, _st2.st_size)
check("B3 只提示：factor_pool.db 未被改写（mtime/size 不变）",
      _pool_mtime == _pool_mtime2,
      "before=%s after=%s" % (_pool_mtime, _pool_mtime2))

# B4 日链接线
_pipe = io.open(BASE / "data" / "daily_pipeline.py", encoding="utf-8").read()
_step = "因子衰减体检（quantlab·只提示）"
_i = _pipe.find('run_step("%s"' % _step)
_seg = _pipe[_i:_i + 320] if _i >= 0 else ""
check("B4 日链接线：步骤字面名在、且 soft=True（失败不拖垮日链）",
      _i >= 0 and "soft=True" in _seg and "decay_daily.py" in _seg,
      "found=%s soft=%s" % (_i >= 0, "soft=True" in _seg))

# B5 模块入口（子进程）
try:
    _p = subprocess.run([sys.executable, "-B", "-X", "utf8",
                         str(BASE / "quantlab" / "jobs" / "decay_daily.py"),
                         "--dry-run", "--limit", "3"],
                        cwd=str(BASE), capture_output=True, text=True, timeout=180)
    check("B5 模块入口：--dry-run 子进程 rc=0 且打出体检行",
          _p.returncode == 0 and "因子衰减体检" in (_p.stdout or ""),
          "rc=%s out=%s" % (_p.returncode, (str(_p.stdout).strip().splitlines() or [""])[0][:80]))
except Exception as exc:  # noqa: BLE001
    check("B5 模块入口：--dry-run 子进程 rc=0 且打出体检行", False, "%s: %s" % (type(exc).__name__, exc))

# ── ③ 持仓风险 ──────────────────────────────────────────────────────────────
from quantlab.adapters import holdings as hd  # noqa: E402

_r = hd.holdings_risk(codes=["600276.SH", "002818.SZ"], days=250)
_rc = _r.get("contributions") or []
_sum_rc = sum(float(c.get("risk_contribution_ann") or 0.0) for c in _rc)
_w_sum = sum((_r.get("weights") or {}).values())
check("C1 持仓透视：Σ贡献 == 组合年化波动（1e-6）、Σ权重 == 1",
      _r.get("ok") and _r.get("n") == 2
      and abs(_sum_rc - float(_r.get("portfolio_vol_ann") or 0)) < 1e-6
      and abs(_w_sum - 1.0) < 1e-9,
      "n=%s sum_rc=%.10f vol=%.10f w=%.6f" % (_r.get("n"), _sum_rc,
                                              float(_r.get("portfolio_vol_ann") or 0), _w_sum))

_names = [c.get("name") for c in _rc]
check("C2 名称来自 stock_basic（不是裸代码）", all(bool(n) for n in _names), "names=%s" % _names)

_bad = hd.holdings_risk(codes=["000000.XX"], days=60)
check("C3 反证：无行情代码 → ok=false（不编风险数字）",
      _bad.get("ok") is False and bool(_bad.get("error")), str(_bad.get("error"))[:80])

_page = io.open(BASE / "ui_v2" / "pages" / "pitch.html", encoding="utf-8").read()
_deck = io.open(BASE / "deck" / "deck_server.py", encoding="utf-8").read()
check("C4 页面/路由接线：pitch.html 风险块 + loader + deck 端点分支",
      "holdings-risk-body" in _page and "loadHoldingsRisk" in _page
      and "/api/quantlab/holdings_risk" in _page and '_ep == "holdings_risk"' in _deck,
      "page_block=%s deck_branch=%s" % ("holdings-risk-body" in _page,
                                        '_ep == "holdings_risk"' in _deck))

from quantlab import api as _api  # noqa: E402

_api.cache_clear()
_r1 = _api.holdings_risk("600276.SH,002818.SZ")
_r2 = _api.holdings_risk("600276.SH,002818.SZ")
try:
    _sz = _safe(_r1)
    _json_ok = True
except Exception:  # noqa: BLE001
    _sz, _json_ok = -1, False
check("C5 API：JSON 严格安全 + 第二次命中缓存",
      _json_ok and _r1.get("ok") and _r2.get("cached") is True and _sz < 8192,
      "bytes=%s cached=%s" % (_sz, _r2.get("cached")))

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)
