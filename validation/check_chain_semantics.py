# -*- coding: utf-8 -*-
"""validation/check_chain_semantics.py — 决策链「持仓/供应商滞后」语义回归自测（2026-10-01）

背景（用户反馈「数据决策链 13 环节 · 最新交易日 2026-09-30 显示有数据滞后」）：
  决策链的「持仓」环节原先只看 logs/portfolio_*.json（**成交驱动**：买卖才写）——
  有持仓但长期无成交时它必然停在最后一次成交日，链上显示 🔴 滞后几百小时，
  用户无法区分「引擎断更」与「组合快照本来就不用天天写」。
  「竞价信号」环节则是上游供应商未交付 1 分钟竞价数据，属 supplier-lag 而非系统断链。

本脚本验证修复后的三种判定（都不改生产数据，只做内存态模拟）：
  ① 空仓          → state=flat、ok=True、不计入断链（summary.flat=1）
  ② 持仓+盯市落后 → ok=False、计入断链（真问题必须如实标红，不许藏）
  ③ 供应商滞后    → state=supplier_lag、不计入断链（summary.supplier_lag≥1）

用法（在仓库根目录）：.venv\\Scripts\\python.exe -X utf8 validation\\check_chain_semantics.py
退出码：0=全部通过；1=有断言失败
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import strategy.portfolio as pf          # noqa: E402
import deck.live_api as la               # noqa: E402


def _chain() -> dict:
    """清掉 120s 缓存，强制重算决策链。"""
    la._chain_cache["data"] = None
    la._chain_cache["ts"] = 0.0
    return la.live_chain()


_IDLE_PIPE = {"running": False, "kind": "", "reason": "", "started_at": "", "elapsed_min": None,
              "step": "", "step_index": None, "steps_total": None, "steps": [], "steps_done": []}


def _isolate_pipeline() -> None:
    """★2026-11-16：把「完整管道运行中」这一外部状态隔离掉。

    本脚本测的是**环节判定语义**（空仓/盯市落后/供应商滞后），而 2026-11-16 起
    `live_chain` 在管道运行期间会把非 ok 环节统一标成 `updating`（不报断链，业主报障的假红）。
    两者叠加时：① 空仓用例会因别的环节滞后而假红；② 「落后的持仓必须标红」用例会被
    updating 豁免。故这里把进度源固定成"未运行"（纯内存，不碰生产状态）。
    """
    la._PIPE_CACHE["data"] = dict(_IDLE_PIPE)
    la._PIPE_CACHE["ts"] = 0.0
    la._pipeline_progress = lambda ttl=20.0: dict(_IDLE_PIPE)


def _pos_node(d: dict) -> dict:
    return next(n for n in d["chain"] if n["name"] == "持仓")


def main() -> int:
    fails = []
    _isolate_pipeline()          # ★见 _isolate_pipeline()：隔离「管道运行中 ⇒ 统一 updating」

    base = _chain()
    print("真实态  :", json.dumps(_pos_node(base), ensure_ascii=False))
    print("真实汇总:", base["summary"]["text"])

    # ① 空仓（盯市产物与组合都为空）
    _orig_read = la._read
    _orig_load = pf._load
    today = base.get("latest_td") or "2026-09-30"

    def _flat_read(pat, *a, **kw):
        if pat == "position_risk_*.json":
            return {"date": today, "n_holdings": 0}
        if pat == "take_profit_signals_*.json":
            return {"ts": today + " 21:00:00", "n_positions": 0}
        return _orig_read(pat, *a, **kw)

    la._read = _flat_read
    pf._load = lambda *a, **kw: {"positions": []}
    try:
        d = _chain()
        n = _pos_node(d)
        print("模拟空仓:", json.dumps(n, ensure_ascii=False))
        print("  汇总  :", d["summary"]["text"])
        if not (n.get("state") == "flat" and n.get("ok") is True):
            fails.append("空仓应判 state=flat 且 ok=True")
        # ★2026-11-16 修正判据：原写法要求 `stale == 0`，等于**顺带要求全系统没有别的断链** ——
        #   实测今晚「分钟数据」因供应商未交付而滞后 ⇒ 空仓语义正确却被判红（假红）。
        #   本用例只关心「持仓环节不得计入断链」，故只断言它不在 stale_nodes 里。
        if "持仓" in (d["summary"].get("stale_nodes") or []):
            fails.append("空仓不应计入断链 stale")
        if d["summary"]["flat"] < 1:
            fails.append("空仓应计入 summary.flat")
    finally:
        la._read = _orig_read
        pf._load = _orig_load

    # ② 有持仓但盯市数据也落后 → 必须如实标红
    def _stale_read(pat, *a, **kw):
        if pat == "position_risk_*.json":
            return {"date": "2026-09-16", "n_holdings": 7}
        if pat == "take_profit_signals_*.json":
            return {"ts": "2026-09-16 19:00:00", "n_positions": 7}
        return _orig_read(pat, *a, **kw)

    la._read = _stale_read
    try:
        d = _chain()
        n = _pos_node(d)
        print("模拟盯市落后:", json.dumps(n, ensure_ascii=False))
        if n.get("ok") is not False:
            fails.append("盯市也落后时必须 ok=False（不得粉饰）")
        if "持仓" not in d["summary"]["stale_nodes"]:
            fails.append("落后的持仓应计入 stale_nodes")
    finally:
        la._read = _orig_read

    # ③ supplier_lag 不计入断链
    d = _chain()
    sup = [x["name"] for x in d["chain"] if x.get("state") == "supplier_lag"]
    print("供应商滞后:", sup, "| 断链:", d["summary"]["stale_nodes"])
    if any(s in d["summary"]["stale_nodes"] for s in sup):
        fails.append("supplier_lag 不应计入断链")

    print("-" * 80)
    if fails:
        print("FAIL：")
        for f in fails:
            print("  ✗", f)
        return 1
    print("PASS：空仓/盯市落后/供应商滞后 三类判定均符合预期")
    return 0


if __name__ == "__main__":
    sys.exit(main())
