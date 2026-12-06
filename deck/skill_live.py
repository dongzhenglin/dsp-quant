# -*- coding: utf-8 -*-
r"""deck/skill_live.py — 技能 / Agent 生态的只读 API（★R711）

三个路由（都是**只读**，且数据全部来自 `output/skill_registry/registry.json` 这份**生成物**）：

    GET /api/live/skills                     全量注册表（含 assets/coverage/gaps/errors）
    GET /api/live/skills_brief               首屏摘要（计数 / 五段视图 / 接口模式 / 缺口计数）
    GET /api/live/skills_detail?name=<名字>  单条资产详情（含声明、入口、来源路径）

★为什么不做"在线编辑/在线生成"：注册表的唯一真源是每个技能自己的根声明（SKILL.md frontmatter），
  生成走 `scripts/build_skill_registry.py --write`（原子替换 + 故障安全）。API 侧写接口只会造出
  第二套真源 —— 与 quantskills 的"生成物禁止人工修补"约束冲突。

★快照缺失时**明确报 ok=false**（不伪造空目录、不缓存负结果）。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.skill_registry import OUT_DIR, brief, load_snapshot          # noqa: E402

__all__ = ["live_skills", "live_skills_brief", "live_skills_detail", "CACHE_TTL"]

CACHE_TTL = 60.0
_CACHE: dict = {"ts": 0.0, "snap": None}


def _snap():
    """快照读取（60s 缓存；磁盘 mtime 变化时 load_snapshot 自己失效）"""
    now = time.time()
    if _CACHE["snap"] is not None and now - _CACHE["ts"] < CACHE_TTL:
        return _CACHE["snap"]
    snap = load_snapshot()
    _CACHE.update(ts=now, snap=snap)
    return snap


def live_skills() -> dict:
    """全量注册表（页面「技能生态」区块用；含 errors/gaps 供如实展示）"""
    snap = _snap()
    if not snap:
        return {"ok": False,
                "error": "尚无注册表快照",
                "hint": "跑 scripts/build_skill_registry.py --write 生成",
                "out_dir": str(OUT_DIR)}
    return {"ok": True, "snapshot_id": snap.get("snapshot_id"),
            "generated_at": snap.get("generated_at"), "schema_version": snap.get("schema_version"),
            "organization": snap.get("organization"),
            "taxonomy": snap.get("taxonomy"), "counts": snap.get("counts"),
            "assets": snap.get("assets"), "coverage": snap.get("coverage"),
            "gaps": snap.get("gaps"), "errors": snap.get("errors"),
            "governance": snap.get("governance"),
            "artifacts": {"registry_json": str(OUT_DIR / "registry.json"),
                          "registry_md": str(OUT_DIR / "registry.md"),
                          "agent_manifest": str(OUT_DIR / "agent_manifest.json")},
            "note": ("只读：唯一真源是各技能 SKILL.md 的 metadata.dshQuant 块；"
                     "改声明后跑 scripts/build_skill_registry.py --write 原子重生成")}


def live_skills_brief() -> dict:
    """首屏摘要（门户/控制页卡片；不含 assets 明细）"""
    b = brief(_snap())
    b["ts"] = time.strftime("%Y-%m-%d %H:%M:%S")
    if b.get("ok"):
        b["out_dir"] = str(OUT_DIR)
    return b


def live_skills_detail(name: str | None = None) -> dict:
    """单条资产详情（名字不区分大小写；未找到给 404 语义的 ok=false）"""
    snap = _snap()
    if not snap:
        return {"ok": False, "error": "尚无注册表快照",
                "hint": "跑 scripts/build_skill_registry.py --write 生成"}
    n = str(name or "").strip().lower()
    if not n:
        return {"ok": False, "error": "缺少 name 参数"}
    for a in snap.get("assets") or []:
        if str(a.get("name", "")).lower() == n:
            return {"ok": True, "snapshot_id": snap.get("snapshot_id"), "asset": a}
    return {"ok": False, "error": f"未找到资产 {name!r}",
            "known": [a.get("name") for a in (snap.get("assets") or [])]}
