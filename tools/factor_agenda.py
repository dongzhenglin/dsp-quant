# -*- coding: utf-8 -*-
"""tools/factor_agenda.py — 因子研究议程 CLI（★R712）

    .venv\\Scripts\\python.exe -X utf8 tools\\factor_agenda.py check
    .venv\\Scripts\\python.exe -X utf8 tools\\factor_agenda.py allocate --n 120 [--json]
    .venv\\Scripts\\python.exe -X utf8 tools\\factor_agenda.py progress [--json]
    .venv\\Scripts\\python.exe -X utf8 tools\\factor_agenda.py suggest
    .venv\\Scripts\\python.exe -X utf8 tools\\factor_agenda.py prompt --n 20 --out-dir _factory_tmp\\agenda

退出码：0 = 正常；1 = 校验错误；2 = 环境不可用。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from factors import agenda as ag_mod                                    # noqa: E402
from factors import memory as mem_mod                                   # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="factor-agenda", description="因子研究议程（方向/配额/产出）")
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("check", help="校验议程（配置缺失/配额/假设/状态）")
    p.add_argument("--path", default="")

    p = sub.add_parser("allocate", help="按配额分配本轮生成名额")
    p.add_argument("--n", type=int, default=120)
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("progress", help="按方向汇总经验记忆里的产出")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("suggest", help="给出暂停/换赛道建议（只读）")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("prompt", help="为每个方向各出一份 LLM 提示词（含历史经验）")
    p.add_argument("--n", type=int, default=20, help="每个方向要多少条")
    p.add_argument("--out-dir", default="_factory_tmp/agenda")
    p.add_argument("--only", default="", help="只出某个方向（如 D01）")

    args = ap.parse_args(argv)
    if not getattr(args, "cmd", None):
        ap.print_help()
        return 0

    ag = ag_mod.load(getattr(args, "path", "") or None)
    for w in ag.get("warnings") or []:
        print(f"[warn] {w}")
    errs = ag_mod.validate(ag)
    if errs:
        print(f"✗ 议程校验失败（{len(errs)} 条）：")
        for e in errs:
            print("  - " + e)
        return 1

    if args.cmd == "check":
        print(f"✓ 议程通过：{len(ag['directions'])} 个方向 / active "
              f"{len(ag_mod.active_directions(ag))}（{Path(str(ag['source'])).name}）")
        return 0

    if args.cmd == "allocate":
        alloc = ag_mod.allocate(ag, args.n)
        if args.json:
            print(json.dumps({"n": args.n, "allocate": alloc,
                              "weights": ag_mod.normalize_quota(ag)}, ensure_ascii=False, indent=1))
        else:
            print(ag_mod.render_plan(ag, alloc), end="")
        return 0

    if args.cmd == "progress":
        prog = ag_mod.progress(ag, mem_mod.load())
        if args.json:
            print(json.dumps(prog, ensure_ascii=False, indent=1))
        else:
            print(ag_mod.render_plan(ag, ag_mod.allocate(ag, 0), prog), end="")
        return 0

    if args.cmd == "suggest":
        prog = ag_mod.progress(ag, mem_mod.load())
        sug = ag_mod.suggestions(ag, prog)
        if args.json:
            print(json.dumps(sug, ensure_ascii=False, indent=1))
        elif not sug:
            print("✓ 无需调整：没有方向触发暂停/换赛道判据")
        else:
            for s in sug:
                print(f"- {s['direction']}：{s['action']} —— {s['reason']}")
        return 0

    if args.cmd == "prompt":
        from factors.factory.generator import build_llm_prompt
        from factors.factory.vocab import load_vocab
        v = load_vocab()
        out = Path(args.out_dir)
        out.mkdir(parents=True, exist_ok=True)
        n_written = 0
        for d in ag_mod.active_directions(ag):
            did = str(d.get("id"))
            if args.only and did != args.only:
                continue
            theme = f"{did} {d.get('name')}｜{d.get('hypothesis')}"
            txt = build_llm_prompt(v, n=args.n, theme=theme)
            blk = mem_mod.prompt_block(direction=did)
            if blk:
                txt += "\n\n" + blk
            fp = out / f"{did}_prompt.txt"
            fp.write_text(txt, encoding="utf-8", newline="\n")
            n_written += 1
            print(f"  {did} → {fp}（{len(txt)} 字符）")
        print(f"✓ 已写 {n_written} 份方向提示词到 {out}")
        return 0
    return 2


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                                 # noqa: BLE001
        pass
    sys.exit(main())
