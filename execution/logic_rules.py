# -*- coding: utf-8 -*-
"""
execution/logic_rules.py — 可量化的「逻辑失效」止损规则

背景：`risk/type_stop_rules.py` 的 `logic_fail_rules` 是**文字描述**
（"财务证伪""资金流逆转""量价背离"…），此前只能登记为"待人工复核"。
其中有三条本质上是**价量数据**，可以自动判定，本模块把它们变成机器规则：

    reversal:     「20 日动量重新 <0」        → momentum_negative
    reversal:     「跌破入场前 60 日低点」     → new_low_break
    pv_consensus: 「缩量上涨（量能<5日均 60%）」→ shrink_rally

设计原则：
1. **规则由配置声明，不在代码里写死**（遵守 AGENTS.md：阈值外置）。
   `config/execution.yaml` 的 `logic_rules.rules[]` 决定启用哪些、参数多少、
   对哪些机会类型生效。代码只负责读取与求值。
2. **缺数据不假装**：所需特征取不到 → 该条跳过，并记录原因（可见）。
3. **动作分级**：`sell`（触发卖出）与 `warn`（仅告警，不卖）分开——
   "量价背离"只该预警，不该清仓；这层区分必须显式，不能被一刀切。
4. 仍然不可自动判定的（财务 / 资金流 / 公告类）**继续留在 manual_review**，
   本模块不假装能判。
"""
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import sys
# ★2026-09-25：本机控制台默认 GBK，直接 print emoji 会 UnicodeEncodeError（退出码 1）
#   → 统一强制 UTF-8（惯例同 scripts/install_tasks.py:26-30）；不删 emoji（它们写入 JSON/前端可见文案）。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

logger = logging.getLogger(__name__)

#: 动作：触发即卖出 / 仅告警
ACTION_SELL = "sell"
ACTION_WARN = "warn"

#: 最小人工复核项的文字特征 -> 本模块可自动化的规则 id
#: 用于把 type_stop_rules 里的文字描述与机器规则对上，
#: 对上之后该项从"待人工复核"移出（不重复提示）。
TEXT_HINTS = {
    "momentum_negative": ("动量再转负", "20 日动量", "动量转负"),
    "new_low_break": ("创新低", "跌破入场前", "反转失效"),
    "shrink_rally": ("缩量上涨", "量价背离"),
}

#: 内置缺省规则（config 未提供时使用；全部可被 config 覆盖）
DEFAULT_RULES: List[dict] = [
    {
        "id": "momentum_negative",
        "name": "动量再转负",
        "otypes": ["reversal"],
        "window": 20,
        "action": ACTION_SELL,
        "desc": "N 日动量重新 < 阈值 → 反转逻辑失效",
        "threshold": 0.0,
    },
    {
        "id": "new_low_break",
        "name": "跌破入场前低点",
        "otypes": ["reversal"],
        "window": 60,
        "action": ACTION_SELL,
        "desc": "跌破入场前 N 日最低价（创新低）→ 支撑失效",
    },
    {
        "id": "shrink_rally",
        "name": "缩量上涨",
        "otypes": ["pv_consensus"],
        "window": 5,
        "ratio": 0.6,
        "action": ACTION_WARN,
        "desc": "上涨但量能 < N 日均量的 ratio 倍 → 量价背离（仅预警，不清仓）",
    },
]

#: 需要行情特征的规则（缺特征则跳过并留痕）
_NEEDS_FEATURE = {
    "momentum_negative": ["momentum"],
    "new_low_break": ["lowest_low_before"],
    "shrink_rally": ["volume_ratio", "day_change"],
}


@dataclass
class LogicRuleResult:
    """一条逻辑规则的结果。"""
    rule_id: str
    name: str
    action: str
    triggered: bool = False
    skipped: bool = False
    reason: str = ""
    extra: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"rule_id": self.rule_id, "name": self.name, "action": self.action,
                "triggered": self.triggered, "skipped": self.skipped,
                "reason": self.reason, "extra": self.extra}


def rules_from_config(cfg) -> List[dict]:
    """从配置取规则清单；缺配置用内置缺省。非法项跳过而不是崩溃。"""
    try:
        raw = cfg.dget("logic_rules", "rules", None)
    except Exception:
        raw = None
    if not isinstance(raw, list) or not raw:
        return [dict(r) for r in DEFAULT_RULES]
    out = []
    for r in raw:
        if not isinstance(r, dict) or not r.get("id"):
            continue
        out.append(dict(r))
    return out or [dict(r) for r in DEFAULT_RULES]


def enabled(cfg) -> bool:
    return bool(cfg.dget("logic_rules", "enabled", True))


def rules_for_otype(cfg, otype: str) -> List[dict]:
    """取对某机会类型生效的规则。otypes 为空/缺失 = 对所有类型生效。"""
    out = []
    for r in rules_from_config(cfg):
        ots = r.get("otypes")
        if not ots or not isinstance(ots, list) or (otype or "") in ots:
            out.append(r)
    return out


def auto_text_hints(cfg) -> set:
    """返回已被自动化覆盖的文字特征词集合（供 stop_policy 从 manual_review 里剔除）。"""
    hints = set()
    for r in rules_from_config(cfg):
        for h in TEXT_HINTS.get(str(r.get("id")), ()):
            hints.add(h)
    return hints


def _num(v, default=None):
    try:
        if v is None:
            return default
        x = float(v)
        return x if x == x else default
    except (TypeError, ValueError):
        return default


def evaluate(cfg, otype: str, *, code: str, entry_price: float,
             current_price: float, entry_date: str = "",
             features=None) -> List[LogicRuleResult]:
    """对该标的求值所有适用的可量化逻辑规则。

    参数：
      features : PriceHistory 实例（为 None 则全部规则记 skipped，不静默）
    """
    results: List[LogicRuleResult] = []
    for rule in rules_for_otype(cfg, otype):
        rid = str(rule.get("id"))
        name = str(rule.get("name") or rid)
        action = str(rule.get("action") or ACTION_SELL)
        res = LogicRuleResult(rule_id=rid, name=name, action=action)

        if features is None:
            res.skipped = True
            res.reason = "特征层未启用"
            results.append(res)
            continue

        try:
            if rid == "momentum_negative":
                w = int(rule.get("window", 20) or 20)
                thr = _num(rule.get("threshold"), 0.0)
                mom = features.momentum(code, w)
                if mom is None:
                    res.skipped = True
                    res.reason = "%d 日动量历史不足" % w
                else:
                    res.extra = {"momentum": round(mom, 4), "window": w}
                    if mom < thr:
                        res.triggered = True
                        res.reason = "%d 日动量 %.2f%% < %.2f%%（反转逻辑失效）" % (
                            w, mom * 100, thr * 100)

            elif rid == "new_low_break":
                w = int(rule.get("window", 60) or 60)
                if not entry_date:
                    res.skipped = True
                    res.reason = "缺少入场日期，无法取入场前低点"
                else:
                    low = features.lowest_low_before(code, entry_date, w)
                    if low is None:
                        res.skipped = True
                        res.reason = "入场前 %d 日历史不足" % w
                    else:
                        res.extra = {"pre_entry_low": round(low, 4), "window": w}
                        if current_price < low:
                            res.triggered = True
                            res.reason = "现价 %.2f 跌破入场前 %d 日低点 %.2f（创新低）" % (
                                current_price, w, low)

            elif rid == "shrink_rally":
                w = int(rule.get("window", 5) or 5)
                ratio = _num(rule.get("ratio"), 0.6)
                vr = features.volume_ratio(code, w)
                dc = features.day_change(code)
                if vr is None:
                    res.skipped = True
                    res.reason = "量能历史不足"
                elif dc is None:
                    res.skipped = True
                    res.reason = "缺少昨收，无法判断涨跌"
                else:
                    res.extra = {"volume_ratio": round(vr, 3),
                                 "day_change": round(dc, 4), "window": w}
                    if dc > 0 and vr < ratio:
                        res.triggered = True
                        res.reason = "缩量上涨：日涨幅 %.2f%% 但量能仅为 %d 日均量的 %.0f%%（<%.0f%%）" % (
                            dc * 100, w, vr * 100, ratio * 100)
            else:
                res.skipped = True
                res.reason = "未知规则 id: %s" % rid
        except Exception as exc:
            res.skipped = True
            res.reason = "求值异常: %s: %s" % (type(exc).__name__, exc)
            logger.warning("逻辑规则 %s 求值异常 code=%s: %s", rid, code, exc)

        results.append(res)
    return results


def summarize(results: List[LogicRuleResult]) -> dict:
    """汇总：是否有触发卖出 / 触发预警 / 跳过项（供落库与页面展示）。"""
    sells = [r for r in results if r.triggered and r.action == ACTION_SELL]
    warns = [r for r in results if r.triggered and r.action == ACTION_WARN]
    skips = [r for r in results if r.skipped]
    return {
        "should_sell": bool(sells),
        "sell_reasons": [r.reason for r in sells],
        "warn_reasons": [r.reason for r in warns],
        "skipped": ["%s: %s" % (r.name, r.reason) for r in skips],
        "results": [r.to_dict() for r in results],
    }


def catalog(cfg) -> List[dict]:
    """规则目录（供 /api/live/execution_enums 动态下发，前端不硬编码）。"""
    out = []
    for r in rules_from_config(cfg):
        out.append({
            "id": r.get("id"),
            "name": r.get("name") or r.get("id"),
            "otypes": r.get("otypes") or [],
            "action": r.get("action") or ACTION_SELL,
            "action_cn": "触发卖出" if str(r.get("action")) == ACTION_SELL else "仅告警",
            "desc": r.get("desc") or "",
            "params": {k: v for k, v in r.items()
                       if k not in ("id", "name", "otypes", "action", "desc")},
            "needs": _NEEDS_FEATURE.get(str(r.get("id")), []),
        })
    return out


if __name__ == "__main__":
    import os
    import sys
    from datetime import datetime

    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")

    from execution.config import load_execution_config
    from execution.features import PriceHistory

    cfg = load_execution_config()
    ph = PriceHistory(adjust="none")
    print("=== 可量化逻辑规则自测（真实 bars.db）===")
    for r in catalog(cfg):
        print("  %-18s %-10s %-8s %s" % (r["id"], r["name"], r["action_cn"],
                                         ",".join(r["otypes"]) or "全部"))

    px, dt = ph.last_close_with_date("600519.SH")
    print("\n  600519.SH 现价=%s 日期=%s" % (px, dt))
    print("  20日动量      : %s" % (("%.4f" % ph.momentum("600519.SH", 20))
                                   if ph.momentum("600519.SH", 20) is not None else None))
    print("  入场前60日低点: %s" % (ph.lowest_low_before("600519.SH", "2026-09-01", 60)))
    print("  量能比(5日)   : %s" % (ph.volume_ratio("600519.SH", 5)))
    print("  日涨跌        : %s" % (ph.day_change("600519.SH")))

    # 真实数据上求值
    res = evaluate(cfg, "reversal", code="600519.SH", entry_price=1300.0,
                   current_price=px or 1300.0, entry_date="2026-08-01", features=ph)
    s = summarize(res)
    print("\n  reversal 求值:")
    for r in s["results"]:
        print("    %-18s triggered=%-5s skipped=%-5s %s"
              % (r["rule_id"], r["triggered"], r["skipped"], r["reason"] or "-"))
    assert any(r["rule_id"] == "momentum_negative" for r in s["results"])

    # 关键：无特征必须记 skipped，不能静默通过
    res2 = evaluate(cfg, "reversal", code="600519.SH", entry_price=1300.0,
                    current_price=1300.0, entry_date="2026-08-01", features=None)
    s2 = summarize(res2)
    assert all(r["skipped"] for r in s2["results"]), "无特征时所有规则应记 skipped"
    print("\n  无特征 → 全部 skipped: PASS（不静默通过）")

    # 关键：缺入场日期时，创新低规则必须跳过而不是用当前价瞎判
    res3 = evaluate(cfg, "reversal", code="600519.SH", entry_price=1300.0,
                    current_price=1300.0, entry_date="", features=ph)
    nl = [r for r in summarize(res3)["results"] if r["rule_id"] == "new_low_break"][0]
    assert nl["skipped"] and "入场日期" in nl["reason"], nl
    print("  缺入场日期 → 跳过: PASS（%s）" % nl["reason"])

    print("\n自测 PASS ✅")
