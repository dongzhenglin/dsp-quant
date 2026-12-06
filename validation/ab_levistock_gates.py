# -*- coding: utf-8 -*-
r"""validation/ab_levistock_gates.py — 九步链**门槛口径 A/B 对拍器**（只读，★2026-10-05 新增）

## 回答的问题
「改了 `levistock_nine_step.py` 的门槛判据后，**哪些判定变了、哪些步骤必须一模一样**？」
——把两份归档 JSON 逐因子、逐 step 对拍，输出**差异清单 + 隔离性检查**。

## 为什么必须有
改门槛口径属于「**改裁决规则**」，最容易出的两种错是：
① 顺手改坏了别的步骤而没人发现（口径漂移）；② 只改了「记录」却以为改了「判定」（自我欺骗）。
⇒ 本器做两件事：**列出 pass 翻转**；并断言 `step1~step4/step7/step8` 的 `pass` **必须逐一相同**
（同一面板、同一窗口、只改 ⑤/⑥ 判据时，这两次运行只应差在这两步上）。**隔离性不成立 = 改动不可归因。**

## 用法
    <venv>\Scripts\python.exe -X utf8 validation\ab_levistock_gates.py [旧.json] [新.json]
    # 缺省：旧 = output/factor_pool/ 里最早的九步归档；新 = _tmp/factor_pool_dryrun/ 里最新的一份
    #   旧：& $py -X utf8 validation\levistock_nine_step.py              （改判据前跑出）
    #   新：& $py -X utf8 validation\levistock_nine_step.py --dry-run    （改判据后跑出，不落库）

## 退出码
    0 = 无判定放宽且隔离性成立；2 = 出现「放宽」或隔离性被破坏（供 CI / 人眼拦截）
"""
from __future__ import annotations

import glob
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
STEPS = [f"step{i}" for i in range(1, 9)]
# 本次口径变更**只**允许影响这两步；其余步骤的 pass 必须逐字相同（隔离性）
TOUCHED = ("step5", "step6")


def _pick(patterns: list[str]) -> Path | None:
    hits: list[Path] = []
    for p in patterns:
        hits += [Path(x) for x in glob.glob(str(BASE / p))]
    return sorted(hits)[-1] if hits else None


def _gates(rec: dict) -> dict:
    return {s: bool(rec.get(s, {}).get("pass")) for s in STEPS}


def main(argv: list[str]) -> int:
    old = Path(argv[0]) if len(argv) > 0 else _pick(["output/factor_pool/levistock_nine_step_*.json"])
    new = Path(argv[1]) if len(argv) > 1 else _pick(["_tmp/factor_pool_dryrun/levistock_nine_step_*.json"])
    if not old or not old.exists():
        print("[FAIL] 找不到旧归档（output/factor_pool/levistock_nine_step_*.json）")
        return 2
    if not new or not new.exists():
        print("[FAIL] 找不到新归档；先跑 `python -X utf8 validation\\levistock_nine_step.py --dry-run`")
        return 2

    A = json.loads(old.read_text(encoding="utf-8"))
    B = json.loads(new.read_text(encoding="utf-8"))
    print(f"旧：{old}")
    print(f"新：{new}")
    print(f"面板  旧 {A['panel']}  新 {B['panel']}")
    print(f"门槛集 旧 {A.get('gate_set', '（无此字段 = 旧口径，未登记门槛集）')}")
    print(f"       新 {B.get('gate_set')}")
    print(f"同口径锚点（新） {B.get('anchor_same_caliber')}")
    print("")

    flips: list[str] = []
    broken: list[str] = []
    for name, ra in A["factors"].items():
        rb = B["factors"].get(name)
        if rb is None:
            broken.append(f"  {name}: 新归档缺该因子")
            continue
        ga, gb = _gates(ra), _gates(rb)
        diff = {s: (ga[s], gb[s]) for s in STEPS if ga[s] != gb[s]}
        iso = {s: v for s, v in diff.items() if s not in TOUCHED}
        if diff:
            flips.append(f"  {name:<18} {diff}")
        if iso:
            broken.append(f"  {name:<18} ★非本次触及的步骤也变了：{iso}")
        s5a, s5b = ra.get("step5", {}), rb.get("step5", {})
        s6a, s6b = ra.get("step6", {}), rb.get("step6", {})
        rest_a = sum(ga[s] for s in STEPS if s not in TOUCHED)
        rest_b = sum(gb[s] for s in STEPS if s not in TOUCHED)
        print(f"{name:<18} 判定 {ra['verdict'][:2]} → {rb['verdict'][:2]}"
              f" | ⑤ {ga['step5']}→{gb['step5']} ⑥ {ga['step6']}→{gb['step6']}"
              f" 其余(step1~4/7/8) {rest_a}/6→{rest_b}/6 过")
        print(f"    ⑤ 最差年旧（无此判据）{s5a.get('worst_year')}={s5a.get('worst_year_pp')}pp"
              f" → 新 {s5b.get('worst_year')}={s5b.get('worst_year_pp')}pp"
              f" / 下限 {s5b.get('worst_year_floor_pp')}pp / worst_ok={s5b.get('worst_year_ok')}"
              f" | 判据 {s5b.get('worst_year_basis')}")
        print(f"    ⑥ 平台旧 {s6a.get('platform_w')} → 新 全 {s6b.get('platform_w')}"
              f" / 仅w>0 {s6b.get('platform_w_positive')}；纯锚点 {s6b.get('anchor_w0_pp')}pp"
              f" vs w>0 最优 {s6b.get('best_positive_w_pp')}pp"
              f"（边际 {s6b.get('marginal_gain_pp')}pp）；dilutes_anchor={s6b.get('dilutes_anchor')}")

    print("")
    n_old = sum(1 for r in A["factors"].values() if r["verdict"].startswith("✅"))
    n_new = sum(1 for r in B["factors"].values() if r["verdict"].startswith("✅"))
    print(f"★通过数（✅）：旧 {n_old}/{len(A['factors'])} → 新 {n_new}/{len(B['factors'])}")
    print(f"★pass 翻转：{len(flips)} 处")
    for f in flips:
        print(f)
    print(f"★隔离性（step1~4/7/8 的 pass 必须全同）：{'成立' if not broken else '★被破坏'}")
    for b in broken:
        print(b)
    print("")
    print("口径变更方向 = **单向收紧**（⑤ 多了「最差年下限」、⑥ 平台只数 w>0 且要求真增量）")
    print("  ⇒ 只应出现 ✅→❌，**不应出现 ❌→✅**；出现后者说明改动方向不对，必须停下复查。")
    worse = [n for n in A["factors"]
             if A["factors"][n]["verdict"].startswith("✅") and not B["factors"][n]["verdict"].startswith("✅")]
    relaxed = [n for n in A["factors"]
               if not A["factors"][n]["verdict"].startswith("✅") and B["factors"][n]["verdict"].startswith("✅")]
    print(f"  实测：✅→❌ {len(worse)} 条 {worse}；❌→✅ {len(relaxed)} 条 {relaxed}（后者应为 0）")
    return 0 if (not broken and not relaxed) else 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
