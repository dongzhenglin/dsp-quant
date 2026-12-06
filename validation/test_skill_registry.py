# -*- coding: utf-8 -*-
"""validation/test_skill_registry.py — ★R711 技能 / Agent 注册表契约守卫

覆盖（对标 github.com/quantskills/quantskills 的「契约优先 + 仓库声明 + Registry 生成」）

  A 组：契约校验器本身有鉴别力（含反证）
    A1 合法声明通过                        A2 未知字段（闭集）被拒
    A3 category/subcategory 归属不一致被拒  A4 primary_stage ∉ workflow_stages 被拒
    A5 interface.mode 非法 / N-A 缺 reason 被拒
    A6 entrypoint 路径不存在被拒（修好后通过）A7 禁用承诺词被拒
    A8 风险分类（04/05）缺 risk_note 被拒    A9 summary 超长被拒
    A10 缺 license 被拒（治理开关）
  A11 快照 id 决定性（同输入同 id；改一条即变）
    A12★故障安全：有错误时 write_snapshot **拒绝覆盖**（旧快照保持）
    A13 原子写 + registry.md 与 json 同一 snapshot_id
  B 组：真仓现状
    B1 真仓 --check 零错误（20 资产：19 skill + 1 agent）
    B2 七类分类都有资产 + 六个视图都非空（业主口径：数据→因子→回测→风险→交易）
    B3 磁盘快照与当前声明同 id（否则提示 --write；这是"生成物不会悄悄过期"的判据）
    B4 每个资产都有 summary/license/status，且 structured|hybrid 至少 1 个 entrypoint
    B5 agent_manifest.json 与 registry.json 同源（同 snapshot_id、同资产数）
  C 组：接线与登记
    C1 /api/live/skills* 三条路由进白名单且 handler 可调用
    C2 本守卫与文档已登记（validation/README.md + docs/README.md）
    C3 分类学配置与 .example 键集一致

用法：.venv\\Scripts\\python.exe -B -X utf8 validation\\test_skill_registry.py
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import yaml

from data.skill_registry import (build_snapshot, collect_assets, load_snapshot,  # noqa: E402
                                 load_taxonomy, validate_asset, write_snapshot)

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


TAX = load_taxonomy()


def mk(name="t-skill", **over):
    """合成一条资产（默认完全合法；用 over 逐项破坏做反证）"""
    decl = {
        "schema_version": "1.0.0", "project_type": "skill",
        "category": "01", "subcategory": "01.data-connectors",
        "workflow": {"primary_stage": "data-ingestion", "workflow_stages": ["data-ingestion"]},
        "interface": {"mode": "hybrid", "entrypoints": [{"kind": "doc", "path": "README.md"}]},
        "summary_zh": "合成技能摘要（用于守卫反证）", "status": "active",
        "license": "Apache-2.0（本仓）",
    }
    decl.update(over)
    return {"name": name, "project_type": "skill", "path": BASE / "README.md",
            "meta": {}, "body": "", "parse_error": None, "description": "", "decl": decl}


def main() -> int:
    print("== A 组：契约校验器 ==")
    check("A1 合法声明通过", not validate_asset(mk(), TAX), validate_asset(mk(), TAX)[:2])

    bad = mk(**{"note": "x"})                      # 未知字段
    check("A2 未知字段被拒（闭集）", any("未知字段" in e for e in validate_asset(bad, TAX)),
          validate_asset(bad, TAX)[:1])

    e = validate_asset(mk(subcategory="02.factor-generation"), TAX)
    check("A3 category/subcategory 归属不一致被拒", any("不属于 category" in x for x in e), e[:1])

    e = validate_asset(mk(workflow={"primary_stage": "execution",
                                    "workflow_stages": ["data-ingestion"]}), TAX)
    check("A4 primary_stage ∉ workflow_stages 被拒",
          any("必须包含在 workflow_stages" in x for x in e), e[:1])

    e1 = validate_asset(mk(interface={"mode": "magic"}), TAX)
    e2 = validate_asset(mk(interface={"mode": "not-applicable"}, ), TAX)
    e3 = validate_asset(mk(interface={"mode": "not-applicable", "reason": "report-only"}), TAX)
    check("A5 interface.mode 非法 / N-A 缺 reason 被拒（合法 reason 通过）",
          any("interface.mode" in x for x in e1) and any("reason" in x for x in e2) and not e3,
          [e1[:1], e2[:1], e3[:1]])

    e = validate_asset(mk(interface={"mode": "hybrid", "entrypoints": [
        {"kind": "script", "path": "no/such/file.py"}]}), TAX)
    check("A6 entrypoint 路径不存在被拒", any("不存在" in x for x in e), e[:1])

    e = validate_asset(mk(summary_zh="本策略保证收益、稳赚不赔"), TAX)
    check("A7 禁用承诺词被拒", any("禁用承诺词" in x for x in e), e[:1])

    e = validate_asset(mk(category="05", subcategory="05.paper-live",
                          workflow={"primary_stage": "execution",
                                    "workflow_stages": ["execution"]}), TAX)
    check("A8 风险分类（04/05）缺 risk_note 被拒", any("risk_note" in x for x in e), e[:1])

    e = validate_asset(mk(summary_zh="长" * 500), TAX)
    check("A9 summary 超长被拒", any("超过" in x for x in e), e[:1])

    e = validate_asset(mk(license=""), TAX)
    check("A10 缺 license 被拒", any("license" in x for x in e), e[:1])

    a1 = mk("x1")
    s1 = build_snapshot(TAX, [a1])
    s2 = build_snapshot(TAX, [mk("x1")])
    a2 = mk("x1")
    a2["decl"]["summary_zh"] = "改过的摘要（应导致 id 变化）"
    s3 = build_snapshot(TAX, [a2])
    check("A11 快照 id 决定性（同输入同 id / 改一条即变）",
          s1["snapshot_id"] == s2["snapshot_id"] and s1["snapshot_id"] != s3["snapshot_id"],
          f"{s1['snapshot_id']} / {s2['snapshot_id']} / {s3['snapshot_id']}")

    with tempfile.TemporaryDirectory(prefix="skreg_") as td:
        d = Path(td)
        good = build_snapshot(TAX, [mk("ok1")])
        r1 = write_snapshot(good, d)
        before = (d / "registry.json").read_bytes()
        bad_snap = build_snapshot(TAX, [mk("ok1"), mk("bad1", **{"bogus": 1})])
        r2 = write_snapshot(bad_snap, d)
        after = (d / "registry.json").read_bytes()
        check("A12★故障安全：有错误时拒绝覆盖旧快照",
              r1["ok"] and not r2["ok"] and before == after and bad_snap["errors"],
              f"r2={r2['reason']}")

        md = (d / "registry.md").read_text(encoding="utf-8")
        js = json.loads((d / "registry.json").read_text(encoding="utf-8"))
        man = json.loads((d / "agent_manifest.json").read_text(encoding="utf-8"))
        check("A13 原子写 + md/manifest 与 json 同源",
              js["snapshot_id"] in md and man["snapshot_id"] == js["snapshot_id"]
              and len(man["assets"]) == len(js["assets"]),
              f"id={js['snapshot_id']}")

    print("== B 组：真仓现状 ==")
    assets = collect_assets()
    snap = build_snapshot(TAX, assets)
    check("B1 真仓零校验错误", not snap["errors"], snap["errors"][:3] or "无")
    dom = {k: len(v) for k, v in snap["coverage"]["by_domain"].items()}
    views = {k: v["n"] for k, v in snap["coverage"]["by_view"].items()}
    check("B2 七类都有资产 + 六视图非空（数据→因子→回测→风险→交易）",
          all(v > 0 for v in dom.values()) and all(v > 0 for v in views.values()),
          f"domains={dom} views={views}")

    disk = load_snapshot()
    check("B3 磁盘快照与当前声明同 id（生成物不过期）",
          bool(disk) and disk.get("snapshot_id") == snap["snapshot_id"],
          f"disk={(disk or {}).get('snapshot_id')} now={snap['snapshot_id']}"
          + ("" if disk else "（缺快照 ⇒ 跑 --write）"))

    missing = []
    for a in snap["assets"]:
        if not a.get("summary_zh") or not a.get("license") or not a.get("status"):
            missing.append(a["name"])
        if a["interface"]["mode"] in ("structured", "hybrid") and not a["interface"]["entrypoints"]:
            missing.append(a["name"] + "(无入口)")
    check("B4 每个资产有 summary/license/status + 机器接口有 entrypoint",
          not missing, missing[:5] or "无")

    man_p = Path(r"D:\DEEPSEEK\DSHQuant\output\skill_registry\agent_manifest.json")
    ok_man = False
    if man_p.exists():
        man = json.loads(man_p.read_text(encoding="utf-8"))
        ok_man = (man.get("snapshot_id") == snap["snapshot_id"]
                  and len(man.get("assets") or []) == len(snap["assets"]))
    check("B5 agent_manifest 与 registry 同源", ok_man, str(man_p))

    print("== C 组：接线与登记 ==")
    src = (BASE / "deck" / "deck_server.py").read_text(encoding="utf-8", errors="replace")
    try:
        from deck import skill_live
        b = skill_live.live_skills_brief()
        d = skill_live.live_skills_detail("risk-monitor")
        callable_ok = bool(b.get("ok")) and bool(d.get("ok"))
    except Exception as e:                                        # noqa: BLE001
        callable_ok = False
        b, d = {"err": str(e)}, {}
    routes = all(s in src for s in ('"/api/live/skills"', '"/api/live/skills_brief"',
                                    '"/api/live/skills_detail"'))
    check("C1 三条路由进白名单 + handler 可调用", routes and callable_ok,
          f"routes={routes} callable={callable_ok}")

    vreadme = (BASE / "validation" / "README.md").read_text(encoding="utf-8")
    dreadme = (BASE / "docs" / "README.md").read_text(encoding="utf-8")
    doc = "借鉴_QuantSkills_20261128.md"
    check("C2 本守卫与文档已登记", "test_skill_registry.py" in vreadme and doc in dreadme,
          f"guard={'test_skill_registry.py' in vreadme} doc={doc in dreadme}")

    y = yaml.safe_load((BASE / "config" / "skill_taxonomy.yaml").read_text(encoding="utf-8"))
    ye = yaml.safe_load((BASE / "config" / "skill_taxonomy.yaml.example")
                        .read_text(encoding="utf-8"))
    check("C3 分类学配置与 .example 键集一致",
          set(y) == set(ye) and set(y.get("governance") or {}) == set(ye.get("governance") or {}),
          f"diff={sorted(set(y) ^ set(ye))}")

    print()
    print("=" * 64)
    print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
    for f in FAILS:
        print("   XX " + f)
    return 1 if FAILS else 0


if __name__ == "__main__":
    raise SystemExit(main())
