# -*- coding: utf-8 -*-
r"""validation/test_em_tdx_pipeline.py — ★R733 盘后流水线守卫

验证「东财筛选 → 通达信板块 → 预警」这条链在**不连真实环境**时也守规矩：
  P1 force 闸门：--force 时直接放行；返回结构含 forced=True
  P2 dry-run 不写盘：block/alerts/signals 三步都 skipped，但仍产出 picks
  P3 空结果保护：未给 allow_empty 时 ok=False 且 **不调用** block_write
  P4 报告落盘：每次运行都写 logs/em_tdx_pipeline_*.json
  P5 预警市场映射：6/9/5 → 沪(1)、8/4/92 → 京(2)、其余 → 深(0)

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_em_tdx_pipeline.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASS, FAIL = [], []


def check(name, fn):
    try:
        fn()
        PASS.append(name)
        print(f"PASS  {name}")
    except Exception as e:  # noqa: BLE001
        FAIL.append((name, e))
        print(f"FAIL  {name}: {type(e).__name__}: {e}")


import data.em_tdx_pipeline as P  # noqa: E402
import tempfile
from pathlib import Path as _P

TEST_DIR = _P(tempfile.mkdtemp(prefix="dsh_pipe_test_"))
P._report_path = lambda: TEST_DIR / ("em_tdx_pipeline_test_%s.json" % __import__("time").time_ns())


FIXTURE = [
    {"code": "600300", "name": "维维股份", "price": 2.98, "changePct": 5.0, "pe": 20.0, "board": "饮料乳品"},
    {"code": "000001", "name": "平安银行", "price": 12.19, "changePct": 3.5, "pe": 6.0, "board": "银行Ⅱ"},
]

ORIG_SCREEN = P.EM.screen
ORIG_BLOCK = P.TDX.block_write


def _patch(rows=None, empty=False):
    P.EM.screen = lambda **kw: {"ok": True, "scanned": 2, "hits": 0 if empty else len(rows or FIXTURE),
                                "meta": {"source": "fixture", "tradeDate": "2026-12-04"},
                                "rows": [] if empty else list(rows or FIXTURE),
                                "limit": 20}


def _restore():
    P.EM.screen = ORIG_SCREEN
    P.TDX.block_write = ORIG_BLOCK


def p1():
    assert P.is_trading_day(True)["ok"] is True
    assert P.is_trading_day(True)["forced"] is True


def p2():
    _patch()
    called = {"block": 0}
    P.TDX.block_write = lambda *a, **kw: called.__setitem__("block", called["block"] + 1)
    try:
        rep = P.run(force=True, dry_run=True, limit=2)
        assert rep["ok"] is True, rep
        assert len(rep["picks"]) == 2, rep["picks"]
        assert rep["steps"]["block"].get("skipped") == "dry-run"
        assert rep["steps"]["alerts"].get("skipped") == "dry-run"
        # ★R797：dry-run 不做数据维护（探针/补缺口），避免守卫测试打网络
        assert rep["steps"]["datafeed"].get("skipped") == "dry-run", rep["steps"]["datafeed"]
        assert rep["steps"]["autofill"].get("skipped") == "dry-run", rep["steps"]["autofill"]
        assert called["block"] == 0, "dry-run 不应写板块"
    finally:
        _restore()


def p3():
    _patch(empty=True)
    called = {"n": 0}

    def boom(*a, **kw):
        called["n"] += 1
        raise AssertionError("空结果不应写板块")

    P.TDX.block_write = boom
    try:
        rep = P.run(force=True, dry_run=False, allow_empty=False)
        assert rep["ok"] is False, rep
        assert called["n"] == 0, "空结果仍调用了 block_write"
        assert "为空" in rep["steps"]["block"]["error"], rep["steps"]["block"]
    finally:
        _restore()


def p4():
    _patch()
    logs = TEST_DIR
    before = {p.name for p in logs.glob("em_tdx_pipeline_test_*.json")}
    try:
        import contextlib
        import io

        with contextlib.redirect_stdout(io.StringIO()):
            rc = P.main(["--force", "--dry-run", "--json"])
        assert rc == 0, rc
        new = [p for p in logs.glob("em_tdx_pipeline_test_*.json") if p.name not in before]
        assert new, "没有生成报告文件"
        latest = max(new, key=lambda p: p.stat().st_mtime)
        data = json.loads(latest.read_text(encoding="utf-8"))
        assert data["block"] == "DSH东财筛选", data.get("block")
        assert data.get("dryRun") is True, data.get("dryRun")
    finally:
        _restore()


def p5():
    src = Path(P.__file__).read_text(encoding="utf-8")
    assert '"6", "9", "5"' in src and '"8", "4", "92"' in src, "市场映射规则缺失"


def p6():
    """★R797：非交易日 = 设计内跳过（ok=True + skipped，rc=0），且**不跑探针/补数**。"""
    import contextlib
    import io

    orig = P.is_trading_day
    P.is_trading_day = lambda force=False: {"ok": False, "why": "周末"}
    try:
        rep = P.run()
        assert rep["ok"] is True, rep
        assert rep.get("skipped") is True, rep
        assert rep.get("skipReason") == "周末", rep
        assert "datafeed" not in rep["steps"], "闸门前置后不应跑探针：%s" % rep["steps"]
        assert "autofill" not in rep["steps"], "闸门前置后不应跑补数"
        with contextlib.redirect_stdout(io.StringIO()):
            rc = P.main(["--json"])
        assert rc == 0, "非交易日跳过必须是 rc=0（旧实现 rc=1 被台账记成失败），实测 %s" % rc
    finally:
        P.is_trading_day = orig


def p7():
    """★R797：--maintain 在非交易日只做数据维护（探针+补缺口），不选股。"""
    import data.autofill as AF
    import data.datafeed as DF

    hits = {"probe": 0, "plan": 0}
    op, oplan, orun = DF.probe, AF.plan, AF.run

    def _probe(**kw):
        hits["probe"] += 1
        return {"ok": True, "order": {}, "results": [], "cached": True}

    def _plan(n=0):
        hits["plan"] += 1
        return {"ok": True, "checked": 0, "missing": 0}

    DF.probe = _probe
    AF.plan = _plan
    AF.run = lambda *a, **k: {"ok": True, "missing": 0, "filled": 0, "failed": 0}
    orig = P.is_trading_day
    P.is_trading_day = lambda force=False: {"ok": False, "why": "周末"}
    try:
        rep = P.run(maintain=True)
        assert rep.get("skipped") is True, rep
        assert hits == {"probe": 1, "plan": 1}, hits
        assert "picks" not in rep, "非交易日不应选股"
    finally:
        P.is_trading_day = orig
        DF.probe, AF.plan, AF.run = op, oplan, orun


def p8():
    """★R797：台账 skip 识别必须**同时**看到 `skipped:true` 与 `skipReason`，不能误伤子步骤跳过。"""
    from data.task_run import _detect_skip
    assert _detect_skip('{"ok": true, "skipped": true, "skipReason": "周末"}') is True
    assert _detect_skip("非交易日跳过：周末 {\"skipped\": true}") is True
    assert _detect_skip('{"ok": true, "skipped": true, "steps": {"x": 1}}') is False
    assert _detect_skip("普通成功输出") is False
    assert _detect_skip("") is False


def main() -> int:
    for name, fn in (("P1 force 闸门", p1), ("P2 dry-run 不写盘", p2), ("P3 空结果保护", p3),
                     ("P4 报告落盘", p4), ("P5 预警市场映射", p5),
                     ("P6 非交易日跳过=rc0", p6), ("P7 maintain 只补数", p7),
                     ("P8 台账 skip 识别", p8)):
        check(name, fn)
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
