# -*- coding: utf-8 -*-
r"""validation/test_datafeed_probe.py — ★R797 数据下载层加固守卫（Q1-Q6）

病史（2026-12-06 实测）：`datafeed.probe()` 20 条探针**串行无超时**，zzshare 日历单条阻塞
363s、em master 19.2s ⇒ 周末一次「非交易日跳过」的流水线要 78.6s，最坏 10m03s。
本守卫锁住修复后的四条硬性质：

  Q1 代码映射：920xxx 必须判北交所（THS `.BJ`），且与 `data/code_norm` 单一真源同口径
  Q2 探针有上限：慢源（sleep 5）在 budget 内被标 timeout，不拖住整批
  Q3 探针并发：3 个 1s 源在 ≈1s 跑完（串行会 ≥3s）
  Q4 结果缓存：TTL 内第二次 probe 不再调用探针（cached=True）；force=True 强制重探
  Q5 单源失败隔离：一个抛异常的源不影响其它源成功，统计仍两类都记
  Q6 fetch 单源超时：挂死的源按失败降级，下一个源成功返回（不再无限阻塞）

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_datafeed_probe.py
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASS, FAIL = [], []
TMP = Path(tempfile.mkdtemp(prefix="dsh_df_probe_"))


def check(name, fn):
    try:
        fn()
        PASS.append(name)
        print(f"PASS  {name}")
    except Exception as e:  # noqa: BLE001
        FAIL.append((name, e))
        print(f"FAIL  {name}: {type(e).__name__}: {e}")


import data.datafeed as D  # noqa: E402


def _isolate(tag: str) -> None:
    """每个用例独立 stats/cache/decisions，互不污染（也不碰生产 logs/cache）。"""
    d = TMP / tag
    d.mkdir(parents=True, exist_ok=True)
    D.STATS = d / "datafeed_stats.json"
    D.PROBE_CACHE = d / "datafeed_probe.json"
    D.DECISIONS = d / "datafeed_decisions.jsonl"
    D._STATS_MEM.update({"ts": 0.0, "mtime": None, "data": {}})


# ── Q1 代码映射 ─────────────────────────────────────────────────────────
def q1():
    cases = {"920045": "920045.BJ", "830799": "830799.BJ", "430047": "430047.BJ",
             "600519": "600519.SH", "900901": "900901.SH", "510300": "510300.SH",
             "000001": "000001.SZ", "300750": "300750.SZ"}
    for code, want in cases.items():
        got = D._thscode(code)
        assert got == want, (code, got, want)
    from data import code_norm as CN
    for code in cases:
        assert D._thscode(code) == CN.to_suffix(code), (code, D._thscode(code), CN.to_suffix(code))


# ── Q2 探针有上限 ───────────────────────────────────────────────────────
def q2():
    _isolate("q2")
    orig = D.probe_tests

    def slow():
        time.sleep(5)
        return {"rows": 1}

    def fast():
        return {"rows": 1}

    D.probe_tests = lambda: [("bars", "slow", slow), ("quote", "fast", fast)]
    t0 = time.time()
    try:
        r = D.probe(use_cache=False, timeout=0.5, budget=1.0, workers=2)
    finally:
        D.probe_tests = orig
    el = time.time() - t0
    assert el < 2.5, "探针未被预算截断：%.2fs" % el
    by = {x["source"]: x for x in r["results"]}
    assert by["fast"]["ok"] is True, by["fast"]
    assert by["slow"]["ok"] is False and by["slow"].get("timeout") is True, by["slow"]
    assert "TimeoutError" in by["slow"].get("error", ""), by["slow"]


# ── Q3 探针并发 ─────────────────────────────────────────────────────────
def q3():
    _isolate("q3")
    orig = D.probe_tests

    def mk():
        def f():
            time.sleep(1.0)
            return {"rows": 1}
        return f

    D.probe_tests = lambda: [("bars", "a", mk()), ("quote", "b", mk()), ("snapshot", "c", mk())]
    t0 = time.time()
    try:
        r = D.probe(use_cache=False, timeout=3, budget=6, workers=3)
    finally:
        D.probe_tests = orig
    el = time.time() - t0
    assert all(x["ok"] for x in r["results"]), r["results"]
    assert el < 2.2, "3 个 1s 源串行≥3s，实测 %.2fs ⇒ 未并发" % el


# ── Q4 结果缓存 ─────────────────────────────────────────────────────────
def q4():
    _isolate("q4")
    orig = D.probe_tests
    calls = {"n": 0}

    def f():
        calls["n"] += 1
        return {"rows": 1}

    D.probe_tests = lambda: [("bars", "x", f)]
    try:
        a = D.probe(use_cache=False, timeout=2, budget=4, workers=1)
        assert a.get("cached") is False, a.get("cached")
        n1 = calls["n"]
        b = D.probe(timeout=2, budget=4, workers=1)
        assert b.get("cached") is True, "TTL 内应命中缓存"
        assert calls["n"] == n1, ("缓存命中仍调用了探针", n1, calls["n"])
        c = D.probe(use_cache=True, force=True, timeout=2, budget=4, workers=1)
        assert c.get("cached") is False, "force=True 应强制重探"
        assert calls["n"] == n1 + 1, calls["n"]
    finally:
        D.probe_tests = orig


# ── Q5 单源失败隔离 ─────────────────────────────────────────────────────
def q5():
    _isolate("q5")
    orig = D.probe_tests

    def boom():
        raise RuntimeError("boom-xyz")

    def good():
        return {"bars": 3}

    D.probe_tests = lambda: [("bars", "bad", boom), ("bars", "good", good)]
    try:
        r = D.probe(use_cache=False, timeout=2, budget=4, workers=2)
    finally:
        D.probe_tests = orig
    by = {x["source"]: x for x in r["results"]}
    assert by["good"]["ok"] is True and by["bad"]["ok"] is False, by
    assert "boom-xyz" in by["bad"]["error"], by["bad"]
    st = json.loads(D.STATS.read_text(encoding="utf-8"))
    assert st["bars"]["good"]["ok"] == 1, st.get("bars")
    assert st["bars"]["bad"]["fail"] == 1, st.get("bars")


# ── Q6 fetch 单源超时 ───────────────────────────────────────────────────
def q6():
    _isolate("q6")
    orig_caps, orig_invoke, orig_cfg = D.CAPS, D._invoke, D._data_cfg

    def _fake(cap, s, kw):
        if s == "hang":
            time.sleep(5)
        return {"rows": 5, "source": s}

    D.CAPS = {"bars": ["hang", "ok"]}
    D._invoke = _fake
    D._data_cfg = lambda: {"fetch_timeout_sec": 0.5}
    t0 = time.time()
    try:
        r = D.fetch("bars", code="600519", days=10)
    finally:
        D.CAPS, D._invoke, D._data_cfg = orig_caps, orig_invoke, orig_cfg
    el = time.time() - t0
    assert el < 2.5, "fetch 未按单源超时降级：%.2fs" % el
    assert r.get("ok") is True and r.get("source") == "ok", r
    # 失败原因落在统计里（成功返回体只带成功源，不带 attempts）
    st = json.loads(D.STATS.read_text(encoding="utf-8"))
    assert st["bars"]["hang"]["fail"] == 1, st.get("bars")
    assert "TimeoutError" in st["bars"]["hang"]["lastError"], st["bars"]["hang"]


# ── Q7 子集探针不污染共享缓存 ───────────────────────────────────────────
def q7():
    _isolate("q7")
    orig = D.probe_tests

    def f():
        return {"rows": 1}

    D.probe_tests = lambda: [("bars", "x", f), ("quote", "y", f)]
    try:
        a = D.probe(use_cache=False, caps=["bars"], timeout=2, budget=4, workers=1)
        assert not D.PROBE_CACHE.exists(), "子集探针（--caps）不应写共享缓存"
        assert a.get("count") == 1, a.get("count")
        b = D.probe(use_cache=False, timeout=2, budget=4, workers=1)
        assert D.PROBE_CACHE.exists(), "全量探针应写缓存"
        assert b.get("count") == 2, b.get("count")
        # 已有全量缓存时，子集请求仍要真探（不能把全量结果当成本次结果返回）
        c = D.probe(use_cache=True, caps=["bars"], timeout=2, budget=4, workers=1)
        assert c.get("cached") is False and c.get("count") == 1, c.get("count")
    finally:
        D.probe_tests = orig


def main() -> int:
    for name, fn in (("Q1 代码映射(920→BJ)", q1),
                     ("Q2 探针总预算", q2),
                     ("Q3 探针并发", q3),
                     ("Q4 探针缓存", q4),
                     ("Q5 单源失败隔离", q5),
                     ("Q6 fetch 单源超时", q6),
                     ("Q7 子集不污染缓存", q7)):
        check(name, fn)
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
