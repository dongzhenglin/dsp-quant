# -*- coding: utf-8 -*-
r"""strategy/selection_allocator.py — DSH-Select 2.0 / P1：槽位 + 预算权重 + 5 只选择器

定位：把「通道预算」从**披露**升级为**可执行分配**，并解决「20 只候选 vs ≤5 只持仓」的冲突。
不改 `strategy/selection_protocol.py` 的纯函数边界；只消费它的 `channel_budgets`。

三个函数：
  * `channel_slots(cfg, max_candidates)`：按预算把候选位分给 C0/C1/C3
    （预算 60/15/20 → Top20 槽位 14/3/3；Top5 槽位 3/1/1）。
  * `allocate_weights(items, cfg, invest)`：按通道预算分权重，通道内等权，单票 ≤ max_weight。
  * `select_top_n(items, n=5, cfg)`：从候选里确定性选 n 只（槽位 + 分数 + 行业上限）。

纪律：
  * 纯确定性，不调用 AI、不联网、不写库；
  * 只对**已通过硬排除**的候选分配；
  * 预算 0 的通道不占槽位；
  * `c0.mode=reference` 时本模块只用于「5 只建议」披露，不改变买入清单（由 daily_signal 决定）。
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from strategy.selection_protocol import load_config, channel_budgets  # noqa: E402

CHANNELS = ("c0_turn_low", "c1_orthogonal", "c3_pitch")


def _score(it) -> float:
    try:
        return float(it.get("score") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _cap_of(cfg: dict, ch: str, default: int) -> int:
    c = (cfg.get("channels") or {}).get(ch) or {}
    return int(c.get("max_names") or c.get("top_n") or default)


def channel_slots(cfg: dict | None = None, max_candidates: int | None = None) -> dict:
    """按通道预算分配候选位（整数，合计 = min(max_candidates, 各通道上限和)）。

    例：预算 0.60/0.15/0.20、Top20 → C0=14 / C1=3 / C3=3（C3 上限 3）；
        Top5 → C0=3 / C1=1 / C3=1。
    预算 0 / 未启用 / 无上限的通道不占位。
    """
    cfg = cfg or load_config()
    cons = cfg.get("construction") or {}
    max_n = int(max_candidates or cons.get("max_candidates", 20) or 20)
    max_n = max(1, max_n)
    ch = cfg.get("channels") or {}
    enabled = {k: (ch.get(k) or {}) for k in CHANNELS if (ch.get(k) or {}).get("enabled", True)}
    shares = channel_budgets(cfg, list(enabled))
    total = sum(v for v in shares.values() if v > 0)
    if total <= 0:
        return {k: 0 for k in CHANNELS}
    caps = {k: max(0, _cap_of(cfg, k, max_n)) for k in enabled}
    # 至少 1 位给「有预算且有上限」的通道；按预算比例四舍五入，再夹到上限
    slots = {}
    for k in enabled:
        if shares.get(k, 0) <= 0 or caps[k] <= 0:
            slots[k] = 0
            continue
        s = int(round(max_n * shares[k] / total))
        slots[k] = max(1, min(s, caps[k]))
    # 补/减到 max_n：按预算从大到小补，从预算小到大减，且不低于 1
    order = sorted([k for k in enabled if shares.get(k, 0) > 0 and caps[k] > 0],
                   key=lambda k: shares[k], reverse=True)
    while sum(slots.values()) < max_n:
        moved = False
        for k in order:
            if slots[k] < caps[k]:
                slots[k] += 1
                moved = True
                break
        if not moved:
            break
    while sum(slots.values()) > max_n:
        moved = False
        for k in reversed(order):
            if slots[k] > 1:
                slots[k] -= 1
                moved = True
                break
        if not moved:
            break
    return {k: int(slots.get(k, 0)) for k in CHANNELS}


def allocate_weights(items, cfg: dict | None = None, invest: float = 1.0) -> dict:
    """候选 → {code: weight}。

    * 按 `channel_budgets` 的通道预算切分 `invest`；
    * 通道内等权；单票 ≤ `construction.max_weight`（默认 0.10）；
    * 超出单票上限的部分在同通道内再分配；仍超出则留现金（不硬塞）。
    """
    cfg = cfg or load_config()
    items = [x for x in (items or []) if isinstance(x, dict) and x.get("code")]
    if not items:
        return {}
    invest = max(0.0, min(1.0, float(invest or 0.0)))
    if invest <= 0:
        return {str(x["code"]): 0.0 for x in items}
    present = sorted({str(x.get("channel") or "c1_orthogonal") for x in items})
    shares = channel_budgets(cfg, present)
    total = sum(v for v in shares.values() if v > 0)
    if total <= 0:
        return {str(x["code"]): invest / len(items) for x in items}
    cap = float((cfg.get("construction") or {}).get("max_weight", 0.10) or 0.10)
    raw = {}
    for ch in present:
        if float(shares.get(ch, 0) or 0) <= 0:
            continue                      # 预算 0 的通道不占权重（只研究/排雷）
        group = [x for x in items if str(x.get("channel") or "c1_orthogonal") == ch]
        if not group:
            continue
        per = invest * (float(shares.get(ch, 0)) / total) / len(group)
        for x in group:
            raw[str(x["code"])] = per
    w = {c: min(v, cap) for c, v in raw.items()}
    # 被 cap 掉的部分：按「剩余容量」比例补回，保证合计 = invest（无容量则留现金）
    for _ in range(10):
        short = invest - sum(w.values())
        if short <= 1e-12:
            break
        room = {c: cap - w[c] for c in w if w[c] < cap - 1e-12}
        if not room:
            break
        tot_room = sum(room.values())
        add = min(short, tot_room)
        for c, r in room.items():
            w[c] += add * r / tot_room
    return w


def select_top_n(items, n: int = 5, cfg: dict | None = None) -> list:
    """从候选里确定性选 n 只：通道槽位 + 分数降序 + 行业上限。

    返回**新的 dict 列表**（含 `_slot_channel` / `_score`），不修改入参。
    """
    cfg = cfg or load_config()
    n = max(1, int(n or 5))
    items = [x for x in (items or []) if isinstance(x, dict) and x.get("code")]
    if not items:
        return []
    slots = channel_slots(cfg, n)
    # 行业上限：n × construction.industry_cap，至少 1
    icap = float((cfg.get("construction") or {}).get("industry_cap", 0.30) or 0.30)
    max_ind = max(1, int(round(n * icap)))
    picked, seen, ind_cnt = [], set(), {}
    for ch in CHANNELS:
        take = int(slots.get(ch, 0))
        if take <= 0:
            continue
        group = sorted([x for x in items if str(x.get("channel") or "c1_orthogonal") == ch],
                       key=lambda x: (-_score(x), str(x.get("code"))))
        for x in group:
            if take <= 0 or len(picked) >= n:
                break
            code = str(x["code"])
            if code in seen:
                continue
            ind = str(x.get("industry") or "").strip()
            if ind and ind_cnt.get(ind, 0) >= max_ind:
                continue
            y = dict(x)
            y["_slot_channel"] = ch
            y["_score"] = _score(x)
            picked.append(y)
            seen.add(code)
            if ind:
                ind_cnt[ind] = ind_cnt.get(ind, 0) + 1
            take -= 1
    # 槽位没填满 → 从所有未选里按分数补（仍受行业上限）
    if len(picked) < n:
        for x in sorted(items, key=lambda x: (-_score(x), str(x.get("code")))):
            if len(picked) >= n:
                break
            code = str(x["code"])
            if code in seen:
                continue
            ind = str(x.get("industry") or "").strip()
            if ind and ind_cnt.get(ind, 0) >= max_ind:
                continue
            y = dict(x)
            y["_slot_channel"] = str(x.get("channel") or "c1_orthogonal")
            y["_score"] = _score(x)
            picked.append(y)
            seen.add(code)
            if ind:
                ind_cnt[ind] = ind_cnt.get(ind, 0) + 1
    return picked[:n]


def main() -> int:
    import argparse
    import json
    ap = argparse.ArgumentParser(description="DSH-Select 2.0 槽位/权重/5 只选择器")
    ap.add_argument("--n", type=int, default=5)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    cfg = load_config()
    out = {"slots20": channel_slots(cfg, 20), "slots5": channel_slots(cfg, args.n)}
    print(json.dumps(out, ensure_ascii=False, indent=1) if args.json else out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
