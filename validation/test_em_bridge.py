# -*- coding: utf-8 -*-
r"""validation/test_em_bridge.py — ★2026-12-05 R732：东方财富桥接守卫

为什么需要
----------
`data/em_bridge.py` 要同时面对三种现实：push2 被 WAF 拦、datacenter 可用、掘金要登录。
最容易出的错不是崩溃，而是**把回退源当主源、把"不可用"报成"没数据"、把筛选条件静默忽略**。

断言清单
--------
A 纯逻辑（离线，monkeypatch 数据源）
  A1 screen 的每个过滤条件都真的生效（涨幅/价格/PE/市值/板块）
  A2 screen 的 limit 截断生效
  A3 snapshot 把估值表字段映射成统一结构（code/name/price/pe/pb/mcap/board）
  A4 reports 只接受 balance/income/cashflow，代码必须是 6 位
B 契约（不抛异常 / 明确报错）
  B1 掘金不可用时，gm-* 给出「掘金终端未登录/未启动」而不是空数据
  B2 status 三通道字段齐全（terminal/http/gm/trade）
C 在线（本机实测，失败即暴露环境问题）
  C1 全市场截面 ≥ 5000 行（估值表）
  C2 screen 返回条数 ≤ limit
  C3 终端截图 200KB 量级且窗口存在

用法
  .venv\Scripts\python.exe -B -X utf8 validation\test_em_bridge.py
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
PY = str(BASE / ".venv" / "Scripts" / "python.exe")

PASS, FAIL = [], []


def check(name, fn):
    try:
        fn()
        PASS.append(name)
        print(f"PASS  {name}")
    except Exception as e:  # noqa: BLE001
        FAIL.append((name, e))
        print(f"FAIL  {name}: {type(e).__name__}: {e}")


import data.em_bridge as E  # noqa: E402


FIXTURE = [
    {"code": "600001", "name": "甲", "price": 10.0, "changePct": 5.0, "pe": 20.0, "pb": 2.0, "totalMarketCap": 5e9, "board": "半导体"},
    {"code": "600002", "name": "乙", "price": 3.0, "changePct": -2.0, "pe": 90.0, "pb": 1.0, "totalMarketCap": 2e11, "board": "银行Ⅱ"},
    {"code": "600003", "name": "丙", "price": 30.0, "changePct": 1.0, "pe": None, "pb": None, "totalMarketCap": 1e10, "board": "半导体"},
]


ORIG_SNAPSHOT = E.snapshot


def _patch_snapshot(rows=None):
    E.snapshot = lambda page=1, page_size=100, sort="changePct": {
        "ok": True, "source": "fixture", "tradeDate": "2026-12-04", "total": len(rows or FIXTURE),
        "rows": list(rows or FIXTURE)[:page_size]}


def _restore_snapshot():
    E.snapshot = ORIG_SNAPSHOT


def a1():
    _patch_snapshot()
    try:
        _a1_body()
    finally:
        _restore_snapshot()


def _a1_body():
    def codes(**kw):
        return {x["code"] for x in E.screen(pages=1, **kw)["rows"]}

    assert codes(min_pct=3.0) == {"600001"}, codes(min_pct=3.0)
    assert codes(max_pct=0.0) == {"600002"}, codes(max_pct=0.0)
    # 100 亿门槛：2e11(乙) 与 1e10(丙) 都 ≥ 100 亿
    assert codes(min_mcap_yi=100.0) == {"600002", "600003"}, codes(min_mcap_yi=100.0)
    # PE 为 None 的丙被排除
    assert codes(max_pe=30.0) == {"600001"}, codes(max_pe=30.0)
    assert codes(board="半导体") == {"600001", "600003"}, codes(board="半导体")
    assert codes(min_price=5.0, max_price=20.0) == {"600001"}, codes(min_price=5.0, max_price=20.0)


def a2():
    _patch_snapshot()
    try:
        r = E.screen(min_pct=-100.0, limit=2, pages=1)
        assert r["hits"] == 3 and len(r["rows"]) == 2, r
    finally:
        _restore_snapshot()


def a3():
    def fake_dc(report, **kw):
        if report == "RPT_VALUEANALYSIS_DET" and kw.get("columns") == "TRADE_DATE":
            return {"result": {"data": [{"TRADE_DATE": "2026-12-04 00:00:00"}], "count": 1}}
        return {"result": {"data": [{
            "SECURITY_CODE": "600300", "SECURITY_NAME_ABBR": "维维股份", "CLOSE_PRICE": 2.98,
            "CHANGE_RATE": -3.87, "TOTAL_MARKET_CAP": 5.0e9, "PE_TTM": 30.0, "PB_MRQ": 1.2,
            "BOARD_NAME": "饮料乳品"}], "count": 1}}
    orig_dc, orig_http = E._dc, E._http_json
    E._dc = fake_dc
    E._http_json = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("blocked"))
    try:
        snap = E.snapshot(page_size=1)
        assert snap["source"] == "eastmoney-valuation", snap
        row = snap["rows"][0]
        assert row["code"] == "600300" and row["board"] == "饮料乳品" and row["price"] == 2.98, row
    finally:
        E._dc, E._http_json = orig_dc, orig_http
        _restore_snapshot()


def a4():
    for bad in ("other", "", None):
        try:
            E.reports(bad, "600300")
            raise AssertionError("非法 kind 应当报错")
        except ValueError:
            pass
    try:
        E.reports("balance", "abc")
        raise AssertionError("非法代码应当报错")
    except ValueError:
        pass


def b1():
    try:
        E.gm_bars(["600300"], "2026-12-01", "2026-12-04")
        raise AssertionError("掘金不可用时应报错")
    except RuntimeError as e:
        assert "掘金" in str(e), e


def b2():
    st = E.status()
    for k in ("terminal", "http", "gm", "trade"):
        assert k in st, k
    assert st["terminal"]["exists"] is True
    assert st["trade"]["autoApi"] is False


def c1():
    snap = E.snapshot(page=1, page_size=5)
    assert snap["ok"] and snap["total"] and snap["total"] >= 5000, snap.get("total")
    assert len(snap["rows"]) == 5


def c2():
    r = E.screen(min_pct=-100.0, limit=7, pages=1)
    assert r["ok"] and len(r["rows"]) <= 7, r


def c3():
    out = BASE / "logs" / "em_test_shot.png"
    res = E.window("screenshot", str(out))
    assert res.get("ok"), res
    assert out.exists() and out.stat().st_size > 50_000, out.stat().st_size if out.exists() else "missing"


def main() -> int:
    for name, fn in (("A1 筛选条件", a1), ("A2 limit", a2), ("A3 估值表映射", a3), ("A4 参数校验", a4),
                     ("B1 掘金不可用报错", b1), ("B2 status 结构", b2),
                     ("C1 全市场截面", c1), ("C2 screen 在线", c2), ("C3 终端截图", c3)):
        check(name, fn)
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
