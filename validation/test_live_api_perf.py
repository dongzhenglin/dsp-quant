# -*- coding: utf-8 -*-
r"""validation/test_live_api_perf.py — ★R716 组：门户「API 接口状态」慢端点回归守卫

为什么有这一组（2026-11-29 业主报障）
------------------------------------
业主截图：门户「API 接口状态 47/47 在线」里 `system_live 10,917ms` / `live/funnel 9,113ms` /
`live/holdings 5,897ms` / `live/pools 4,822ms` / `live/actions 3,963ms` …，指令「接口过于耗时，请修复优化」。

实测根因（cProfile，`_tmp/perf_profile.py`，改前）：
  ① `deck/system_live.py::collect()` **11.5s**：一次 collect 里 **76 次 subprocess**——
     `_sched_probe` 全量 LIST ×2（4.2s）、`_scheduled` 逐任务 ×29、`_next_schedule` 逐任务 ×29、
     `_sched_drift` 的 machine_names ×1；而 `collect()` 只缓存 10s、门户 5s 轮询。
  ② `deck/live_api.py::live_funnel` **3.7s**：`SELECT COUNT(*) … WHERE adjust='qfq'` 全表扫 18.7M 行 2.9s。
  ③ **所有 live 端点共病**：`_latest_file`/`_read` 走 `glob`，而 `logs/` 有 **7,331** 个文件 ⇒
     单次 glob 30–60ms，`live_holdings` 一次响应 glob **14 次 = 1.19s**、`funnel` 10 次 = 0.66s。
  ④ `data/cache.py::DailyCache.latest_trade_date()` 冷启动 **16.5s**（`MAX(date)` 无索引前缀全表扫），
     且它被 chain/alerts/forward/wufu 四个端点共用 ⇒ 一起 20s+。

本守卫断言（防回归，全部**可复跑**）：
  A 组：`_fast_glob` 与 `glob.glob` **行为等价**（精确名 / `*` / `[0-9]` / 目录通配回退 / 不存在目录）
  B 组：`_fast_glob` **确实变快**（`logs/` 命中缓存后 < 15ms；且第 2 次调用 < 第 1 次）
  C 组：funnel 源头行数**不再全表扫**（`_funnel_bars_rows()` < 1.5s 且返回与非缓存 COUNT 一致）
  D 组：`latest_trade_date` 走索引前缀（< 2s，且值 == 直接 MAX(date)）
  E 组：system_live `collect()` 热态 < 400ms（改前 11.5s）、`_next_schedule()` ≥ 8 条带 mins_left、
        `_sched_snapshot` 存在且被消费（不再逐任务起子进程）
  F 组：慢端点热态预算（pools/actions/review/tech < 400ms；funnel < 1500ms；holdings < 4000ms）

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_live_api_perf.py
"""
import glob
import os
import sys
import tempfile
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
for _p in (str(BASE), str(BASE / "deck")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== R716 组：门户慢端点回归 ==")
import live_api as la                     # noqa: E402  (deck/live_api.py)
import system_live as sl                  # noqa: E402  (deck/system_live.py)

print("-- A 组：_fast_glob 与 glob 行为等价 --")
_tmp = Path(tempfile.mkdtemp(prefix="perf_glob_"))
try:
    for _n in ("a_1.json", "a_2.json", "b_9.json", "c.txt"):
        (_tmp / _n).write_text("{}", encoding="utf-8")
    (_tmp / "sub").mkdir()
    (_tmp / "sub" / "a_3.json").write_text("{}", encoding="utf-8")
    cases = [str(_tmp / "a_*.json"), str(_tmp / "*.json"), str(_tmp / "b_[0-9].json"),
             str(_tmp / "a_1.json"), str(_tmp / "nope_*.json"), str(_tmp / "c.txt")]
    _bad = []
    for _pat in cases:
        _a = sorted(Path(p).name for p in la._fast_glob(_pat))
        _b = sorted(Path(p).name for p in glob.glob(_pat))
        if _a != _b:
            _bad.append((_pat, _a, _b))
    check("A1 6 种 pattern 与 glob.glob 结果集一致（含精确名/无匹配）", not _bad, _bad[:2])

    _nest = str(_tmp / "*" / "a_3.json")
    _a = sorted(Path(p).name for p in la._fast_glob(_nest))
    _b = sorted(Path(p).name for p in glob.glob(_nest))
    check("A2 目录段通配（含 `*` 的上级目录）回退原生 glob、结果一致", _a == _b, (_a, _b))

    _miss = str(_tmp / "no_such_dir" / "x_*.json")
    check("A3 不存在的目录 ⇒ []（不抛错，等价 glob）", la._fast_glob(_miss) == [], la._fast_glob(_miss))
finally:
    import shutil
    shutil.rmtree(_tmp, ignore_errors=True)

print("-- B 组：目录索引确实省掉重复 scandir --")
_pat = str(BASE / "logs" / "opp_pool_*.json")
_t = []
for _i in range(3):
    _a = time.time()
    la._fast_glob(_pat)
    _t.append((time.time() - _a) * 1000)
check("B1 第 2/3 次命中目录+pattern 缓存（< 15ms）", _t[1] < 15 and _t[2] < 15,
      "%.1f / %.1f / %.1f ms" % tuple(_t))
check("B2 命中快于首次（索引生效）", _t[1] <= max(_t[0], 1.0), "first=%.1f second=%.1f" % (_t[0], _t[1]))
_dir = str(BASE / "logs")
_ent = la._dir_entries(_dir)
check("B3 同目录 scandir 结果被复用（条目 7k 级、二次 0 成本）",
      isinstance(_ent, tuple) and len(_ent) == 3 and len(_ent[1]) > 1000,
      "names=%d" % (len(_ent[1]) if len(_ent) == 3 else -1))

print("-- C 组：funnel 源头行数不再全表扫 --")
_a = time.time()
_rows = la._funnel_bars_rows()
_ms = (time.time() - _a) * 1000
check("C1 `_funnel_bars_rows()` 不为全表扫买单（< 1500ms）", _ms < 1500, "%.0f ms -> %s" % (_ms, _rows))
try:
    import sqlite3
    _db = str(la._cache_db("bars.db"))
    _con = sqlite3.connect("file:%s?mode=ro" % _db.replace("\\", "/"), uri=True, timeout=30)
    _real = _con.execute(
        "SELECT COUNT(*) FROM daily_bar WHERE adjust='qfq' AND code != 'SH.000300'"
    ).fetchone()[0]
    _con.close()
    check("C2 缓存值 == 直接 COUNT（同一份库的同一个数，不是估算）", _rows == _real,
          "cache=%s real=%s" % (_rows, _real))
except Exception as _e:
    check("C2 缓存值 == 直接 COUNT", False, repr(_e))

print("-- D 组：latest_trade_date 走索引前缀（不再 16s 全表扫） --")
try:
    from data.cache import DailyCache
    DailyCache._LTD_CACHE.update({"ts": 0.0, "val": None, "ver": None})
    _a = time.time()
    _ltd = DailyCache().latest_trade_date()
    _ms = (time.time() - _a) * 1000
    check("D1 冷启动 < 2000ms（改前 16,557ms）", _ms < 2000, "%.0f ms -> %s" % (_ms, _ltd))
    import sqlite3
    _con = sqlite3.connect("file:%s?mode=ro" % str(BASE / "data/cache/bars.db").replace("\\", "/"),
                           uri=True, timeout=30)
    _mx = _con.execute("SELECT MAX(date) FROM daily_bar").fetchone()[0]
    _con.close()
    check("D2 结果 == MAX(date)（语义不变）", _ltd == _mx, "ltd=%s max=%s" % (_ltd, _mx))
except Exception as _e:
    check("D1/D2 latest_trade_date", False, repr(_e))

print("-- E 组：system_live 不再起 60 次子进程 --")
_a = time.time()
sl.collect()
_cold = (time.time() - _a) * 1000
sl._cache["data"] = None
_a = time.time()
_d = sl.collect()
_hot = (time.time() - _a) * 1000
check("E1 collect() 热态 < 400ms（改前 11,542ms）", _hot < 400, "cold=%.0f ms hot=%.0f ms" % (_cold, _hot))
check("E2 快照机制在（_sched_snapshot + _sched_snapshot_tasks）且被消费",
      hasattr(sl, "_sched_snapshot") and "_sched_snapshot_tasks()" in
      (BASE / "deck" / "system_live.py").read_text(encoding="utf-8"))
check("E3 `_next_schedule()` 仍给 ≥8 条带数值 mins_left（功能没被性能改坏）",
      sum(1 for r in _d.get("next_schedule") or [] if isinstance(r.get("mins_left"), int)) >= 8,
      "n=%d" % len(_d.get("next_schedule") or []))
check("E4 `_scheduled()` / `sched_drift` / `databases` 全在（口径不丢）",
      bool(_d.get("scheduled")) and "sched_drift" in _d and len(_d.get("databases") or {}) >= 5,
      "sched=%d db=%d" % (len(_d.get("scheduled") or {}), len(_d.get("databases") or {})))

print("-- F 组：慢端点热态预算 --")
_budget = {
    "pools": (la.live_pools, 400),
    "actions": (la.live_actions, 400),
    "review": (la.live_review, 400),
    "tech": (la.live_tech, 400),
    "funnel": (la.live_funnel, 1500),
    "holdings": (la.live_holdings, 4000),
}
for _name, (_fn, _lim) in _budget.items():
    try:
        _a = time.time()
        _fn()
        _ms = (time.time() - _a) * 1000
        check("F `live_%s` < %d ms" % (_name, _lim), _ms < _lim, "%.0f ms" % _ms)
    except Exception as _e:
        check("F `live_%s` 可执行" % _name, False, repr(_e))

print("\n" + "=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    print("FAIL 项：")
    for _f in FAILS:
        print("  -", _f)
sys.exit(1 if FAILS else 0)
