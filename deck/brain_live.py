# -*- coding: utf-8 -*-
r"""deck/brain_live.py — 量化大脑状态（只读聚合）★R712

## 它是什么 / 不是什么

QuantMind 的"量化大脑"是 `alpha_agent` + `research_pipeline` + `factor_pool*` + `experience_memory`
的一体化研究平台。本仓不重造平台，只把**已经在跑的东西**聚合成一个**单一状态面**，让
Agent/页面不必分别去问 6 个接口：

    GET /api/live/brain          完整状态（议程 / 记忆 / 最近一次工厂 / 因子池 / 技能）
    GET /api/live/brain_brief    首屏摘要（体积小，适合门户卡片与 Agent 首问）

★ **只读聚合**：不改任何状态、不触发任务、不写库。
★ **逐块降级**：任一数据源缺失 ⇒ 该块 `ok=false` + `hint`，其余块照常返回（不整包失败）。
   —— 这是"大脑"和"报表"的区别：报表可以空，大脑必须知道自己哪块瞎了。
"""

from __future__ import annotations

import json
import sqlite3
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from factors import agenda as _agenda                                   # noqa: E402
from factors import memory as _memory                                   # noqa: E402

__all__ = ["live_brain", "live_brain_brief", "CACHE_TTL"]

CACHE_TTL = 60.0
_CACHE: dict = {"ts": 0.0, "data": None}


def _factory_latest() -> dict:
    """最近一次工厂运行（只读归档摘要；文件缺失给 hint）"""
    d = BASE / "output" / "factor_factory"
    files = sorted(d.glob("factory_run_*.json"), key=lambda p: p.stat().st_mtime) if d.exists() else []
    if not files:
        return {"ok": False, "hint": "尚无工厂运行（factors/factory/cli.py run）"}
    p = files[-1]
    try:
        rep = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:                                             # noqa: BLE001
        return {"ok": False, "hint": f"归档解析失败：{type(e).__name__}", "path": str(p)}
    sb = rep.get("stage_b") or {}
    return {"ok": True, "path": str(p), "generated_at": rep.get("generated_at"),
            "theme": rep.get("theme"), "direction": rep.get("direction"),
            "engine": (rep.get("engine") or {}).get("name"),
            "evaluated": (rep.get("stage_a") or {}).get("evaluated"),
            "valid": (rep.get("stage_a") or {}).get("valid"),
            "pass_all": (rep.get("stage_a") or {}).get("pass_all"),
            "stage_b": len(sb),
            "stage_b_pass": sum(1 for r in sb.values()
                                if str(r.get("verdict") or "").startswith("✅")),
            "gate_set": rep.get("gate_set"),
            "diversity": ((rep.get("engine") or {}).get("diversity") or {}),
            "multitask": {"enabled": (rep.get("multitask") or {}).get("enabled"),
                          "used_in_reward": (rep.get("multitask") or {}).get("used_in_reward")}}


def _pool_counts() -> dict:
    """因子池状态计数（只读 SQLite；库不存在给 hint）"""
    p = BASE / "data" / "cache" / "factor_pool.db"
    if not p.exists():
        return {"ok": False, "hint": "factor_pool.db 不存在（尚未建池）"}
    try:
        con = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=3)
        try:
            rows = con.execute("SELECT status, COUNT(*) FROM factors GROUP BY status").fetchall()
        finally:
            con.close()
        by = {str(k): int(v) for k, v in rows}
        return {"ok": True, "path": str(p), "by_status": by, "total": sum(by.values())}
    except Exception as e:                                             # noqa: BLE001
        return {"ok": False, "hint": f"读池失败：{type(e).__name__}: {e}"}


def _skills() -> dict:
    """技能/Agent 注册表摘要（R711 产物；缺失给 hint）"""
    p = BASE / "output" / "skill_registry" / "registry.json"
    if not p.exists():
        return {"ok": False, "hint": "尚无技能注册表（scripts/build_skill_registry.py --write）"}
    try:
        snap = json.loads(p.read_text(encoding="utf-8"))
        return {"ok": True, "snapshot_id": snap.get("snapshot_id"),
                "counts": snap.get("counts"),
                "by_view": {k: v.get("n") for k, v in
                            ((snap.get("coverage") or {}).get("by_view") or {}).items()},
                "errors": len(snap.get("errors") or [])}
    except Exception as e:                                             # noqa: BLE001
        return {"ok": False, "hint": f"注册表解析失败：{type(e).__name__}"}


def _agenda_block() -> dict:
    ag = _agenda.load()
    errs = _agenda.validate(ag)
    prog = _agenda.progress(ag, _memory.load())
    return {"ok": not errs, "source": Path(str(ag.get("source"))).name,
            "n_directions": len(ag.get("directions") or []),
            "n_active": len(_agenda.active_directions(ag)),
            "errors": errs[:5], "warnings": (ag.get("warnings") or [])[:3],
            "quota": _agenda.normalize_quota(ag),
            "progress": prog,
            "suggestions": _agenda.suggestions(ag, prog)}


def live_brain() -> dict:
    """完整量化大脑状态（只读聚合，逐块降级）"""
    now = time.time()
    if _CACHE["data"] is not None and now - _CACHE["ts"] < CACHE_TTL:
        return _CACHE["data"]
    mem = _memory.summary()
    data = {"ok": True, "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
            "blocks": {"agenda": _agenda_block(), "memory": {"ok": mem["n"] > 0, **mem},
                       "factory": _factory_latest(), "pool": _pool_counts(),
                       "skills": _skills()},
            "note": ("只读聚合：agenda(方向/配额/产出) + memory(经验记忆) + factory(最近一轮) + "
                     "pool(因子池状态) + skills(技能注册表)；任一块缺失只降级该块")}
    data["health"] = {"blocks_ok": sum(1 for v in data["blocks"].values() if v.get("ok")),
                      "blocks_total": len(data["blocks"])}
    _CACHE.update(ts=now, data=data)
    return data


def live_brain_brief() -> dict:
    """首屏摘要（门户卡片 / Agent 首问；< 1KB）"""
    d = live_brain()
    b = d["blocks"]
    ag, fa, po, me = b["agenda"], b["factory"], b["pool"], b["memory"]
    return {"ok": bool(d.get("ok")), "ts": d.get("ts"),
            "health": d.get("health"),
            "agenda": {"directions": ag.get("n_directions"), "active": ag.get("n_active"),
                       "errors": len(ag.get("errors") or []),
                       "suggestions": [s.get("direction") + ":" + s.get("action")
                                       for s in (ag.get("suggestions") or [])[:3]]},
            "memory": {"n": me.get("n"), "newest": me.get("newest_ts"),
                       "by_direction": {k: v.get("attempts") for k, v in
                                        (me.get("by_direction") or {}).items()}},
            "factory": {"ok": fa.get("ok"), "dir": fa.get("direction"),
                        "evaluated": fa.get("evaluated"), "pass": fa.get("pass_all"),
                        "stage_b_pass": fa.get("stage_b_pass"), "at": fa.get("generated_at")},
            "pool": {"ok": po.get("ok"), "total": po.get("total"),
                     "by_status": po.get("by_status")},
            "skills": b["skills"]}
