# -*- coding: utf-8 -*-
"""
strategy/pool_layers.py — ★三层池架构（2026-08-07，低频交易纪律落地）

用户定调：低频策略 = 很大的观察池 → 很小的决策池 → 交易指令非常严格。

金字塔结构（每层都是真实可查的筛选结果）：
    watch      大观察池：四因子排名 Top N（基本面硬筛 ROE≥5% + 正增长 + 非ST + 行业分散）
        ↓  技术确认（严格，宁缺毋滥）
    candidate  候选池：观察池中技术状态"可介入"（价>MA50 且 距52周高点回撤<25% 且 量比≥0.8）
        ↓  排序 + 行业上限 3 + 资金分档
    decision   决策池：真正可买入清单（小，通常 5-15 只；★DSH-Select 2.0：half 档照选、权重×(1-cash)）

纪律规则：
1. 决策池不足 N 只 → 宁缺毋滥，保留现金，绝不随机补抽（低频策略现金是仓位）
2. ★DSH-Select 2.0（2026-12-04）：half 档（0<cash<1）不再清空决策池，改为
   position_scale=(1-cash)；只有 cash>=exit_at（默认 1.0）才停止新买。
3. 买入需同时满足：基本面（quality/growth）+ 技术确认（trend）+ 择时窗口（regime）三层
4. 决策池内按 score 排序取前 N；★新增 TopN+TopBand 持有缓冲（掉出 band 才卖）
   与硬排除（ST/退市/Beneish HIGH/假信号 BLOCK），配置见 config/selection_protocol.yaml

用法：
    python strategy/pool_layers.py --n 100 --capital 200000
输出：
    output/pool_layers.json {date, watch:[...], candidate:[...], decision:[{...买入清单}], rules}
"""
import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

# ★DSH-Select 2.0（2026-12-04）：Regime 政策 / 持有缓冲 / 硬排除 统一走选择协议
from strategy.selection_protocol import (load_config, regime_policy, hold_band_select,
                                         hold_band_detail, apply_hard_exclusions)

# ★U1-3 写保护免疫（2026-08-10）：固定名被锁 → 时间戳文件名；读取方（daily_signal/
#   dashboard_watch/live_api）glob pool_layers_*.json 取最新
OUT = BASE / "output" / f"pool_layers_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"

# 技术确认阈值（严格；低频策略宁缺毋滥）
CFG_DEF = {
    "above_ma50": True,          # 价格必须站上 MA50（中期趋势向上）
    "max_dist_high52_pct": -20.0,  # 距 52 周高点回撤必须 ≤20%（强势整理，不追高不接飞刀）
    "min_vol_ratio": 0.8,        # 20日均量/60日均量 ≥0.8（维持关注度）
    "industry_cap": 3,           # 决策池每行业最多 3 只（分散）
}


def build_layers(ranking: dict, capital: float = 200_000,
                 decision_cap: int = None, regime_cash: float = None,
                 prev_holdings: list = None, cfg: dict = None) -> dict:
    """ranking_top.json → 三层池（DSH-Select 2.0：半仓不再清空决策池）

    ranking: rank() 输出；regime_cash: 当前择时现金比例
    prev_holdings: 当前持仓代码（用于持有缓冲；None/[] = 无持仓）
    cfg: 选择协议配置（缺省读 config/selection_protocol.yaml）

    与旧版差异（mode=active 时）：
      · cash>=0.5 不再清空决策池，改为 position_scale=(1-cash)（半仓照选）；
      · 决策池改用 TopN+TopBand 缓冲（掉出 band 才卖），减少无谓换手；
      · 决策池前移硬排除（ST/退市/Beneish HIGH/假信号 BLOCK）。
    mode=disabled 时逐字回到旧行为；mode=shadow 只计算/披露、不改决策池。
    """
    cfg = cfg or load_config()
    mode = str(cfg.get("mode") or "active").lower()
    active = bool(cfg.get("enabled", True)) and mode != "disabled"
    shadow = mode == "shadow"

    top = ranking.get("top", []) or []
    watch = top                                            # L1 观察池 = 排名全量
    cand = []
    for t in watch:
        tech = t.get("tech", {}) or {}
        ok = (
            (tech.get("above_ma50") is True) and
            ((tech.get("dist_high52_pct") or -999) >= CFG_DEF["max_dist_high52_pct"]) and
            ((tech.get("vol_ratio_20_60") or 0) >= CFG_DEF["min_vol_ratio"])
        )
        if ok:
            cand.append(t)

    # ★DSH-Select 2.0：硬排除（只否决，不预测收益）——只对候选（通常 ≤30 只）计算
    hx_excluded = []
    if active and not shadow and cand:
        cand, hx_excluded = apply_hard_exclusions(cand, ranking.get("date") or None, cfg)

    # L3 决策池：candidate 按 score 排序 + 行业上限 + Regime 仓位
    cand_sorted = sorted(cand, key=lambda x: x.get("score", 0), reverse=True)
    pol = (regime_policy(regime_cash, cfg) if regime_cash is not None
           else {"allow_select": True, "position_scale": 1.0, "level": "unknown",
                 "cash": None, "reason": "未传 regime_cash（回测/离线）"})
    if not active:
        # 回滚口径：旧行为「现金≥50% 清空」，元数据也按旧口径披露（防自相矛盾）
        _c = float(regime_cash or 0.0)
        pol = {"allow_select": _c < 0.5, "position_scale": max(0.0, 1.0 - _c),
               "level": ("full" if _c <= 0 else ("half" if _c < 1 else "exit")),
               "cash": _c, "reason": "selection_protocol disabled（旧行为）"}

    n_hold = capital_to_n(capital) if capital else min(len(cand_sorted), 10)
    top_n = min(n_hold, int(decision_cap)) if decision_cap else n_hold
    hb = (cfg.get("hold_band") or {})
    band = int(hb.get("band", 35) or 35)
    hb_on = bool(hb.get("enabled", True)) and active and not shadow

    if active and not shadow:
        if not pol["allow_select"]:
            decision = []
        elif hb_on:
            prev = list(prev_holdings or [])
            codes = hold_band_select([t["code"] for t in cand_sorted], prev,
                                     top_n=top_n, band=max(band, top_n),
                                     min_hold_days=int(hb.get("min_hold_days", 0) or 0),
                                     entry_dates=None, date=ranking.get("date"))
            keep = set(codes)
            decision = [t for t in cand_sorted if t["code"] in keep]
        else:
            decision = cand_sorted[:top_n]
        # 粒度回滚：显式打开旧「现金≥50% 清空」语义（默认 false）
        if (bool((cfg.get("regime") or {}).get("clear_decision_at_half", False))
                and regime_cash is not None and float(regime_cash) >= 0.5):
            decision = []
    else:
        # 旧行为（逐字保留）：防守档（现金≥50%）→ 决策池清空
        decision = list(cand_sorted)
        if regime_cash is not None and regime_cash >= 0.5:
            decision = []
        if decision_cap:
            decision = decision[:decision_cap]
        decision = decision[:n_hold] if n_hold else decision

    # 行业上限（决策池每行业最多 N 只；★行业未知时不再制造伪约束）
    final, ind_count = [], {}
    for t in decision:
        ind = str(t.get("industry", "") or "").strip()
        if ind and ind_count.get(ind, 0) >= CFG_DEF["industry_cap"]:
            continue
        final.append(t)
        if ind:
            ind_count[ind] = ind_count.get(ind, 0) + 1
    decision = final
    if decision_cap:
        decision = decision[:decision_cap]
    if top_n:
        decision = decision[:top_n]

    hb_detail = (hold_band_detail([t["code"] for t in cand_sorted], prev_holdings or [],
                                  top_n=top_n, band=max(band, top_n))
                 if hb_on else {})

    return {
        "date": ranking.get("date", ""),
        "capital": capital,
        "regime_cash": regime_cash,
        "position_scale": pol.get("position_scale", 1.0),
        "selection_allowed": pol.get("allow_select", True),
        "n_watch": len(watch),
        "n_candidate": len(cand),
        "n_decision": len(decision),
        "watch": watch,          # 大观察池（全量，供浏览）
        "candidate": cand,       # 技术确认通过（可介入）
        "decision": decision,    # 最终买入清单（严格）
        "hold_band": {"enabled": hb_on, "top_n": top_n,
                      "band": max(band, top_n), "detail": hb_detail},
        "excluded": hx_excluded,
        "protocol": {"mode": mode, "active": active, "shadow": shadow,
                     "regime_level": pol.get("level"), "reason": pol.get("reason")},
        "rules": {
            "watch": "四因子排名 Top N：ROE≥5% + 净利同比>0 + 非ST + 行业上限5",
            "candidate": "技术确认：价>MA50 且 距52周高点回撤≤20% 且 量比≥0.8",
            "decision": ("score 排序 + 每行业≤3 + 资金分档；"
                         + ("半仓照选（权重×(1-cash)）；" if active else "防守档清空；")
                         + ("TopN+缓冲：掉出 band 才卖；" if hb_on else "")
                         + "不足宁缺毋滥不补抽"),
            "evidence": ("2020-2025 逐季实证（23 季）：旧决策池 vs 观察池次季收益 -2.0pp/季、胜率30% "
                         "⇒ 技术确认不提升收益；2026-12 起改为半仓照选 + 持有缓冲 + 硬排除，"
                         "预期主要改善回撤/换手（见 docs/研究_选股协议2.0_20261204.md）"),
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        },
    }


def capital_to_n(capital: float) -> int:
    """资金规模 → 决策池只数上限（低资金更少持仓）"""
    if capital <= 0:
        return 10
    if capital < 100_000:
        return 5
    if capital < 300_000:
        return 10
    if capital < 1_000_000:
        return 15
    return 20


def _load_prev_holdings() -> list:
    """当前真实持仓（holding；不含 over_limit）。失败返回 []，不阻断决策池。"""
    try:
        from strategy.portfolio import positions
        return [p.get("code") for p in positions() if p.get("status") == "holding" and p.get("code")]
    except Exception:
        return []


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=100, help="观察池规模（rank --n）")
    ap.add_argument("--capital", type=float, default=200_000)
    ap.add_argument("--regime-cash", type=float, default=None,
                    help="当前择时现金比例（half 档照选，权重×(1-cash)）")
    ap.add_argument("--band", type=int, default=None, help="持有缓冲带（默认读配置 35）")
    ap.add_argument("--no-hold-band", action="store_true", help="关闭持有缓冲（旧行为）")
    ap.add_argument("--prev-holdings", default=None,
                    help="逗号分隔的当前持仓；缺省从 strategy.portfolio 读")
    args = ap.parse_args()

    from strategy.ranking_v2 import rank
    rk = rank(None, args.n)
    cfg = load_config()
    if args.band is not None:
        cfg["hold_band"]["band"] = int(args.band)
    if args.no_hold_band:
        cfg["hold_band"]["enabled"] = False
    prev = ([c.strip() for c in args.prev_holdings.split(",") if c.strip()]
            if args.prev_holdings else _load_prev_holdings())
    layers = build_layers(rk, capital=args.capital, regime_cash=args.regime_cash,
                          prev_holdings=prev, cfg=cfg)
    OUT.write_text(json.dumps(layers, ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"三层池已生成：{OUT}")
    print(f"  L1 观察池 {layers['n_watch']} 只 → L2 候选池 {layers['n_candidate']} 只 "
          f"→ L3 决策池 {layers['n_decision']} 只（资金 {args.capital:,.0f} 元，"
          f"Regime 现金 {args.regime_cash if args.regime_cash is not None else '—'}，"
          f"仓位比例 {layers.get('position_scale')}）")
    print(f"  持有缓冲 {layers.get('hold_band')}｜硬排除 {len(layers.get('excluded') or [])} 只")
    for t in layers["decision"][:10]:
        tech = t.get("tech", {})
        print(f"    #{t['rank']} {t['code']} {t['name']} 分{t['score']} "
              f"距高点{tech.get('dist_high52_pct')}% 量比{tech.get('vol_ratio_20_60')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
