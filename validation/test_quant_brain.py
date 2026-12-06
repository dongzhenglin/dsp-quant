# -*- coding: utf-8 -*-
"""validation/test_quant_brain.py — ★R712 量化大脑四件（议程/记忆/反馈/大脑状态）守卫

覆盖（对标 github.com/qusong0627/QuantMind 的 direction_quota / experience_memory / research_pipeline）

  A 组 研究议程 `factors/agenda.py`
    A1 真仓议程通过（6 方向 / active ≤ max_active）
    A2 配额归一化合计 = 1
    A3 allocate 合计 = n 且**确定性**（同输入两次同结果）
    A4 ★反证：重复 id / 未知结构被拒
    A5 ★反证：缺 hypothesis 被拒（方向必须可证伪）
    A6 ★反证：active 超过 max_active 被拒
    A7 progress 统计 runs（不同 run_id）与 Stage A/B 通过数
    A8 ★关键：单轮全灭 → "继续跑"；跨 3 轮全灭 → "paused"（保守判据，防一轮噪声判死）
  B 组 经验记忆 `factors/memory.py`
    B1 幂等：同批写两次，第二次 written=0 / skipped=全部
    B2 ★known_bad 只采信 full 运行（dry 记录不判死）
    B3 records_from_run 能从真实归档转出记录（stage_a/stage_b 都在）
    B4 summary / family_stats / stats_by_direction 计数自洽
    B5 prompt_block 含"已证伪"条目（可回灌 LLM）
  C 组 下一轮计划 `factors/feedback.py`
    C1 淘汰直方图**不含** `ok`（求值成功不是淘汰原因）；含真实闸门原因
    C2 ★单一真源：方向暂停只来自 agenda.suggestions（单轮不出 paused）
    C3 render_md 带"只读建议"声明
  D 组 大脑状态 `deck/brain_live.py`
    D1 五块齐全 + health 计数自洽
    D2 brief 体积小（< 4096 B 序列化）且含 agenda/memory/factory/pool/skills
    D3 单块缺失只降级（块内 ok/hint），不影响整体 ok
  E 组 接线与登记
    E1 pipeline.run 有 direction/no_memory；cli 有 --direction/--no-memory/feedback
    E2 /api/live/brain* 进白名单且 handler 可调用
    E3 本守卫与文档已登记
    E4 config/factor_agenda.yaml 与 .example 键集一致

用法：.venv\\Scripts\\python.exe -B -X utf8 validation\\test_quant_brain.py
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import yaml

from deck import brain_live
from factors import agenda as AG
from factors import feedback as FB
from factors import memory as MEM

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def _rec(direction="D01", run="r1", stage="stage_a", verdict="reject", reason="dedup",
         icir=0.2, canon="c1", mode="full"):
    return {"ts": "2026-11-28 22:00:00", "run_id": run, "run_mode": mode, "direction": direction,
            "stage": stage, "verdict": verdict, "reason": reason, "formula": ["ret20"],
            "readable": "RET20", "canonical_id": canon, "icir": icir, "seed": 1}


def main() -> int:
    print("== A 组：研究议程 ==")
    ag = AG.load()
    errs = AG.validate(ag)
    check("A1 真仓议程通过且 active ≤ max_active",
          not errs and len(AG.active_directions(ag)) <= int(ag["policy"]["max_active"]),
          errs[:2] or f"{len(ag['directions'])} 方向 / active {len(AG.active_directions(ag))}")

    w = AG.normalize_quota(ag)
    check("A2 配额归一化合计=1", abs(sum(w.values()) - 1.0) < 1e-9, round(sum(w.values()), 6))

    a1, a2 = AG.allocate(ag, 60), AG.allocate(ag, 60)
    check("A3 allocate 合计=n 且确定性",
          sum(a1.values()) == 60 and a1 == a2, f"{a1}")

    bad_dup = {"directions": [dict(ag["directions"][0]), dict(ag["directions"][0])],
               "policy": dict(ag["policy"])}
    bad_empty = {"directions": [{"id": "D99", "name": "x", "hypothesis": "", "quota": 0.5}],
                 "policy": dict(ag["policy"])}
    check("A4 ★反证：重复 id / 缺 id 被拒",
          bool(AG.validate(bad_dup)) and bool(AG.validate({"directions": [{"name": "x"}],
                                                           "policy": {}})),
          AG.validate(bad_dup)[:1])

    check("A5 ★反证：缺 hypothesis 被拒", any("hypothesis" in e for e in AG.validate(bad_empty)),
          AG.validate(bad_empty)[:1])

    too_many = {"directions": [{"id": f"D{i:02d}", "name": "x", "hypothesis": "h",
                                "quota": 0.1, "status": "active"} for i in range(1, 8)],
                "policy": {"max_active": 6, "min_quota": 0.05}}
    check("A6 ★反证：active 超 max_active 被拒",
          any("max_active" in e for e in AG.validate(too_many)), AG.validate(too_many)[:1])

    recs = [_rec("D01", "r1", "stage_a", "reject"), _rec("D01", "r1", "stage_a", "pass"),
            _rec("D01", "r2", "stage_a", "reject"), _rec("D01", "r1", "stage_b", "reject")]
    prog = AG.progress(ag, recs)
    check("A7 progress 统计 runs 与通过数",
          prog["D01"]["attempts"] == 4 and prog["D01"]["runs"] == 2
          and prog["D01"]["stage_a_pass"] == 1 and prog["D01"]["stage_b_pass"] == 0,
          prog["D01"])

    # ★夹具要区分"同一轮多条"与"跨轮"：runs 来自 **distinct run_id**，不是记录条数
    one_round = [_rec("D01", "r1", "stage_a", "reject") for _ in range(3)]
    three_round = [_rec("D01", f"r{i}", "stage_a", "reject") for i in range(1, 4) for _ in range(3)]
    s1 = [x for x in AG.suggestions(ag, AG.progress(ag, one_round)) if x["direction"] == "D01"]
    s3 = [x for x in AG.suggestions(ag, AG.progress(ag, three_round)) if x["direction"] == "D01"]
    check("A8 ★单轮→继续跑 / 跨 3 轮→paused",
          s1 and s1[0]["action"] == "继续跑" and s3 and s3[0]["action"] == "paused",
          f"1轮={s1[:1]} 3轮={s3[:1]}")

    print("== B 组：经验记忆 ==")
    with tempfile.TemporaryDirectory(prefix="mem_") as td:
        mp = Path(td) / "e.jsonl"
        r1 = MEM.append([_rec()], path=mp)
        r2 = MEM.append([_rec()], path=mp)
        check("B1 幂等：第二次不重复写",
              r1["written"] == 1 and r2["written"] == 0 and r2["skipped"] == 1,
              f"{r1} / {r2}")

        mp2 = Path(td) / "e2.jsonl"
        MEM.append([_rec(mode="dry")], path=mp2)
        MEM.append([_rec(mode="full", canon="c9")], path=mp2)
        bad = MEM.known_bad(records=MEM.load(mp2))
        check("B2 ★known_bad 只采信 full 运行",
              bad == {"c9"}, bad)

    latest = sorted((BASE / "output" / "factor_factory").glob("factory_run_*.json"),
                    key=lambda p: p.stat().st_mtime)
    if latest:
        rep = json.loads(latest[-1].read_text(encoding="utf-8"))
        rr = MEM.records_from_run(rep)
        has_a = any(r["stage"] == "stage_a" for r in rr)
        has_b = any(r["stage"] == "stage_b" for r in rr) or not (rep.get("stage_b") or {})
        check("B3 records_from_run 能从真实归档转出记录",
              bool(rr) and has_a and has_b and all(r.get("run_id") for r in rr),
              f"{len(rr)} 条 / {latest[-1].name}")
    else:
        check("B3 records_from_run 能从真实归档转出记录", False, "无归档")

    allr = MEM.load()
    sm = MEM.summary(allr)
    fam = MEM.family_stats(allr, top=5)
    sd = MEM.stats_by_direction(allr)
    tot_dir = sum(v["attempts"] for v in sd.values())
    check("B4 summary/family_stats/stats_by_direction 自洽",
          sm["n"] == len(allr) and tot_dir == len(allr) and isinstance(fam, list)
          and sm["by_stage"]["stage_a"] + sm["by_stage"]["stage_b"] == len(allr),
          f"n={sm['n']} 方向合计={tot_dir}")

    txt = MEM.prompt_block(records=allr)
    check("B5 prompt_block 含已证伪条目", txt == "" or "已证伪" in txt,
          (txt.splitlines()[:1] or ["(空)"])[0])

    print("== C 组：下一轮计划 ==")
    rep = json.loads(latest[-1].read_text(encoding="utf-8")) if latest else {
        "stage_a": {"all_valid": [{"ok": True, "pass_dedup": False, "icir": 0.2}],
                    "reject_reasons": {"ok": 5, "dedup": 2}}, "stage_b": {}}
    hist = FB.reject_histogram(rep)
    check("C1 淘汰直方图不含 ok / 含真实原因",
          "ok" not in hist and sum(hist.values()) > 0, hist)

    pl_one = FB.plan(rep, records=one_round, agenda=ag)
    pl_three = FB.plan(rep, records=three_round, agenda=ag)
    paused_one = [a for a in pl_one["actions"] if "paused" in str(a.get("action"))]
    paused_three = [a for a in pl_three["actions"] if "paused" in str(a.get("action"))]
    check("C2 ★单一真源：单轮不出 paused / 跨 3 轮才出",
          not paused_one and bool(paused_three), f"1轮={paused_one} 3轮={paused_three[:1]}")

    md = FB.render_md(pl_one)
    check("C3 render_md 带只读声明", "只读建议" in md and "下一轮" in md, md.splitlines()[0])

    print("== D 组：大脑状态 ==")
    d = brain_live.live_brain()
    blocks = d.get("blocks") or {}
    check("D1 五块齐全 + health 自洽",
          set(blocks) == {"agenda", "memory", "factory", "pool", "skills"}
          and d["health"]["blocks_total"] == 5
          and d["health"]["blocks_ok"] == sum(1 for v in blocks.values() if v.get("ok")),
          d["health"])

    b = brain_live.live_brain_brief()
    size = len(json.dumps(b, ensure_ascii=False).encode("utf-8"))
    check("D2 brief 小体积 + 五块键齐",
          size < 4096 and {"agenda", "memory", "factory", "pool", "skills"} <= set(b),
          f"{size} B")

    # ★反证：故意让 pool 块失败 ⇒ 该块 ok=False + hint，整包仍 ok=True
    _orig = brain_live._pool_counts
    try:
        brain_live._pool_counts = lambda: {"ok": False, "hint": "synthetic-degraded"}
        brain_live._CACHE.update(ts=0.0, data=None)
        d2 = brain_live.live_brain()
        po = (d2.get("blocks") or {}).get("pool") or {}
        ok_deg = (po.get("ok") is False and "hint" in po and d2.get("ok") is True
                  and d2["health"]["blocks_ok"] == 4)
    finally:
        brain_live._pool_counts = _orig
        brain_live._CACHE.update(ts=0.0, data=None)
    check("D3 ★反证：单块失败只降级（ok=False+hint），整包仍 ok", ok_deg, po)

    print("== E 组：接线与登记 ==")
    pipe = (BASE / "factors" / "factory" / "pipeline.py").read_text(encoding="utf-8")
    cli = (BASE / "factors" / "factory" / "cli.py").read_text(encoding="utf-8")
    check("E1 pipeline/cli 接线（direction / no_memory / feedback）",
          "direction: str" in pipe and "no_memory" in pipe
          and "--direction" in cli and "--no-memory" in cli and '"feedback"' in cli,
          "ok")

    src = (BASE / "deck" / "deck_server.py").read_text(encoding="utf-8", errors="replace")
    try:
        ok_handlers = bool(brain_live.live_brain_brief().get("ok") is not None)
    except Exception:                                                 # noqa: BLE001
        ok_handlers = False
    check("E2 /api/live/brain* 白名单 + handler 可调用",
          '"/api/live/brain"' in src and '"/api/live/brain_brief"' in src and ok_handlers,
          "ok")

    vreadme = (BASE / "validation" / "README.md").read_text(encoding="utf-8")
    dreadme = (BASE / "docs" / "README.md").read_text(encoding="utf-8")
    doc = "借鉴_QuantMind_20261128.md"
    check("E3 本守卫与文档已登记",
          "test_quant_brain.py" in vreadme and doc in dreadme,
          f"guard={'test_quant_brain.py' in vreadme} doc={doc in dreadme}")

    y = yaml.safe_load((BASE / "config" / "factor_agenda.yaml").read_text(encoding="utf-8"))
    ye = yaml.safe_load((BASE / "config" / "factor_agenda.yaml.example")
                        .read_text(encoding="utf-8"))
    check("E4 议程配置与 .example 键集一致",
          set(y) == set(ye) and set(y.get("policy") or {}) == set(ye.get("policy") or {}),
          f"diff={sorted(set(y) ^ set(ye))}")

    print()
    print("=" * 64)
    print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
    for f in FAILS:
        print("   XX " + f)
    return 1 if FAILS else 0


if __name__ == "__main__":
    raise SystemExit(main())
