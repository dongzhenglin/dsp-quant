# -*- coding: utf-8 -*-
"""tools/brain.py — 量化大脑状态 CLI（★R712；与 /api/live/brain 同源）

    .venv\\Scripts\\python.exe -X utf8 tools\\brain.py              # 首屏摘要（brief）
    .venv\\Scripts\\python.exe -X utf8 tools\\brain.py --full       # 完整状态（含 agenda/memory/factory/pool/skills）
    .venv\\Scripts\\python.exe -X utf8 tools\\brain.py --json       # 机器读

用途：Agent 开口前先"看一眼大脑"——方向配额、经验记忆、最近一轮产出、因子池状态、技能覆盖；
任一数据源缺失只降级该块（`ok=false` + hint），不会整包失败。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from deck import brain_live                                              # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="brain", description="量化大脑状态（只读聚合）")
    ap.add_argument("--full", action="store_true", help="完整状态（默认 brief）")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    d = brain_live.live_brain() if args.full else brain_live.live_brain_brief()
    if args.json:
        print(json.dumps(d, ensure_ascii=False, indent=1))
        return 0
    if not args.full:
        print(f"== 量化大脑摘要 {d.get('ts')} ==（健康 {d.get('health', {}).get('blocks_ok')}/"
              f"{d.get('health', {}).get('blocks_total')} 块可读）")
        a = d.get("agenda") or {}
        print(f"议程：{a.get('directions')} 个方向 / active {a.get('active')}"
              f"；校验错误 {a.get('errors')}")
        for s in a.get("suggestions") or []:
            print(f"  建议 {s}")
        m = d.get("memory") or {}
        print(f"经验记忆：{m.get('n')} 条（最新 {m.get('newest')}）"
              f"；按方向 {m.get('by_direction')}")
        f = d.get("factory") or {}
        print(f"最近一轮：{'ok' if f.get('ok') else '缺'}｜方向 {f.get('dir')}｜"
              f"评估 {f.get('evaluated')} / Stage A 过 {f.get('pass')} / Stage B 过 {f.get('stage_b_pass')}")
        p = d.get("pool") or {}
        print(f"因子池：{'ok' if p.get('ok') else '缺'}｜合计 {p.get('total')}｜{p.get('by_status')}")
        s = d.get("skills") or {}
        print(f"技能注册表：{'ok' if s.get('ok') else '缺'}｜{s.get('counts')}｜快照 {s.get('snapshot_id')}")
        return 0
    b = d.get("blocks") or {}
    print(f"== 量化大脑完整状态 {d.get('ts')} ==")
    for k in ("agenda", "memory", "factory", "pool", "skills"):
        blk = b.get(k) or {}
        print(f"\n[{k}] ok={blk.get('ok')}")
        if not blk.get("ok") and blk.get("hint"):
            print("  hint:", blk["hint"])
            continue
        for kk, vv in blk.items():
            if kk in ("ok", "progress", "top_families", "by_direction"):
                continue
            print(f"  {kk}: {json.dumps(vv, ensure_ascii=False)[:200]}")
        if k == "agenda":
            for did, s_ in (blk.get("progress") or {}).items():
                print(f"  {did}: 尝试 {s_['attempts']} / A过 {s_['stage_a_pass']} / "
                      f"B过 {s_['stage_b_pass']} / best|ICIR| {s_['best_icir']}")
        if k == "memory":
            for f_ in blk.get("top_families") or []:
                print(f"  族 {f_.get('readable')}: {f_['n']} 次 / best {f_.get('best_icir')}")
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                                 # noqa: BLE001
        pass
    sys.exit(main())
