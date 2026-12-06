# -*- coding: utf-8 -*-
"""scripts/build_skill_registry.py — 技能 / Agent 注册表快照生成器（★R711）

单向生成链（与 quantskills 同构）：**根声明 → 校验 → 规范化 → 快照**；生成物禁止人工修补。

    .venv\\Scripts\\python.exe -X utf8 scripts\\build_skill_registry.py --check   # 只校验（CI/守卫用）
    .venv\\Scripts\\python.exe -X utf8 scripts\\build_skill_registry.py --write   # 校验+写快照
    .venv\\Scripts\\python.exe -X utf8 scripts\\build_skill_registry.py --json    # 打印快照摘要
    .venv\\Scripts\\python.exe -X utf8 scripts\\build_skill_registry.py --md      # 打印人读版

退出码：0 = 无错误；1 = 有校验错误（**拒绝写快照**，保留上一份完整快照 = 故障安全）；
        2 = 环境/路径不可用。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.skill_registry import (OUT_DIR, build_snapshot, collect_assets,  # noqa: E402
                                 load_taxonomy, render_md, write_snapshot)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="build-skill-registry",
                                 description="技能/Agent 注册表快照生成（★R711）")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--check", action="store_true", help="只校验（不写文件）")
    g.add_argument("--write", action="store_true", help="校验 + 原子写快照")
    g.add_argument("--json", action="store_true", help="打印快照摘要 JSON")
    g.add_argument("--md", action="store_true", help="打印人读版 Markdown")
    ap.add_argument("--out", default="", help="输出目录（空=output/skill_registry）")
    ap.add_argument("--quiet", action="store_true", help="只输出结论行")
    args = ap.parse_args(argv)

    if not (BASE / "assets" / "skills").is_dir():
        print("[FAIL] assets/skills 不存在（不在仓根运行？）")
        return 2
    tax = load_taxonomy()
    for w in tax.get("warnings") or []:
        print(f"[warn] {w}")
    assets = collect_assets()
    snap = build_snapshot(tax, assets)

    if args.json:
        print(json.dumps({k: snap[k] for k in ("snapshot_id", "generated_at", "counts",
                                               "coverage", "gaps", "errors")},
                         ensure_ascii=False, indent=1))
        return 1 if snap["errors"] else 0
    if args.md:
        print(render_md(snap))
        return 1 if snap["errors"] else 0

    out = snap["counts"]
    print(f"资产 {out['assets']}（skill {out['skills']} / agent {out['agents']}）"
          f"｜分类 {len([d for d, v in snap['coverage']['by_domain'].items() if v])}"
          f"/{len(snap['coverage']['by_domain'])}")
    for view, x in snap["coverage"]["by_view"].items():
        print(f"  视图「{view}」：{x['n']} 条")
    if snap["errors"]:
        print(f"\n✗ {len(snap['errors'])} 条校验错误：")
        for e in snap["errors"]:
            print("  - " + e)
        print("\n[拒绝写快照] 修正声明后重跑（故障安全：旧快照保持不变）")
        return 1

    if args.write:
        res = write_snapshot(snap, args.out or None)
        if not res["ok"]:
            print(f"[FAIL] {res['reason']}")
            return 1
        print(f"\n✓ 快照 {res['snapshot_id']} 已写入 {Path(res['written'][0]).parent}")
        for p in res["written"]:
            print("  " + p)
    else:
        print(f"\n✓ 校验通过（未写文件）；快照 id 将是 {snap['snapshot_id']}")
        # 已有快照与本次声明是否一致（漂移提示；不自动改）
        from data.skill_registry import load_snapshot
        old = load_snapshot(args.out or None)
        if old and old.get("snapshot_id") != snap["snapshot_id"]:
            print(f"  ★漂移：磁盘快照 {old.get('snapshot_id')} ≠ 当前声明 {snap['snapshot_id']}"
                  f" ⇒ 需要 --write 重新生成")
        elif old:
            print("  磁盘快照与当前声明一致")
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                              # noqa: BLE001
        pass
    sys.exit(main())
