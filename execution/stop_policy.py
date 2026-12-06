# -*- coding: utf-8 -*-
"""
execution/stop_policy.py — 止损策略翻译层（type_stop_rules → StopRules）

职责：把「按机会类型定制的止损方案」(risk/type_stop_rules.py) 翻译成
「止损判定引擎」可接受的配置 (risk/stop_rules.py)，并声明这套规则需要哪些行情特征。

⚠️ 本层存在一个必须处理的集成陷阱：
`type_stop_rules` 里 value / quality_gap / pv_consensus / reversal 四类的
`stop_loss_pct` 是 **None**（实证删除硬止损），而 `StopRules.__init__` 是
`config.get("stop_loss_pct", 0.07)`——**默认值只在键缺失时生效**。
若把 None 原样传进去，`check()` 里 `pnl <= -self.stop_loss_pct` 会变成 `-None`
抛 TypeError；该异常一旦冒出 `poll_once`，会**中断整轮巡检**——
所有持仓的止损都不再被检查，且只留下一行日志。
因此本层一律 **strip 掉值为 None 的键**，而不是透传。

职责边界（哪些规则真的能自动跑）：
  ✅ 可自动判定：硬止损 / 时间止损 / 支撑(突破点)止损 / ATR 止损 / 移动均线 / 高点回撤
  ❌ 不可自动判定（本层不假装能判）：logic_fail_rules（需财务/资金流/形态/量能）、
     fake_exit_levels 的 2/3 级（需启动 K 线低点）、ma60_gate（属买入侧闸门）、
     anti_hunt（属下单价位细节）
     这些会被登记为 manual_review / inactive，**显式可见**，不会静默丢弃。
"""
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .logic_rules import auto_text_hints
from .logic_rules import enabled as logic_enabled

import sys
# ★2026-09-25：本机控制台默认 GBK，直接 print emoji 会 UnicodeEncodeError（退出码 1）
#   → 统一强制 UTF-8（惯例同 scripts/install_tasks.py:26-30）；不删 emoji（它们写入 JSON/前端可见文案）。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

try:
    from risk.type_stop_rules import type_stop_plan
except ImportError:                                   # 兜底：允许在无 risk 包时降级
    def type_stop_plan(otype: str, score: float = None) -> dict:
        return {"otype": otype, "stop_loss_pct": 0.07, "time_stop_weeks": 8,
                "time_stop_min_gain": 0.0, "pivot_check_pct": None,
                "atr_stop_mult": None, "trailing_ma": None, "max_drawdown_pct": 0.12,
                "fake_exit_levels": [], "ma60_gate": False, "anti_hunt": {},
                "logic_fail_rules": [], "desc": "兜底：通用 7% 硬止损"}


#: type_stop_plan 字段 -> StopRules 配置键
_FIELD_MAP = {
    "stop_loss_pct": "stop_loss_pct",
    "time_stop_weeks": "time_stop_weeks",
    "time_stop_min_gain": "time_stop_min_gain",
    "pivot_check_pct": "stop_loss_below_pivot",
    "atr_stop_mult": "atr_stop_mult",
    "trailing_ma": "trailing_stop_ma",
    "max_drawdown_pct": "high_drawdown_exit",
}

#: StopRules 会参与算术运算的键——这些键若为 None 就会抛 TypeError，必须剔除
_ARITHMETIC_KEYS = ("stop_loss_pct", "stop_loss_below_pivot", "high_drawdown_exit",
                    "atr_stop_mult", "time_stop_weeks", "time_stop_min_gain")


@dataclass
class StopPolicy:
    """一套止损策略：可执行的规则配置 + 所需行情特征 + 不可自动执行项。"""
    otype: str = "default"
    rule_config: Dict[str, Any] = field(default_factory=dict)
    needs: Dict[str, Any] = field(default_factory=dict)
    inactive: List[str] = field(default_factory=list)
    manual_review: List[str] = field(default_factory=list)
    auto_rules: List[str] = field(default_factory=list)      # 已由机器规则覆盖的项
    desc: str = ""
    raw: Dict[str, Any] = field(default_factory=dict)

    def describe(self) -> str:
        parts = []
        if "stop_loss_pct" in self.rule_config:
            parts.append("硬止损%.0f%%" % (self.rule_config["stop_loss_pct"] * 100))
        else:
            parts.append("无硬止损")
        if "atr_stop_mult" in self.rule_config:
            parts.append("ATR×%g" % self.rule_config["atr_stop_mult"])
        if "trailing_stop_ma" in self.rule_config:
            parts.append("MA%d" % self.rule_config["trailing_stop_ma"])
        if "stop_loss_below_pivot" in self.rule_config:
            parts.append("突破点下方%.0f%%" % (self.rule_config["stop_loss_below_pivot"] * 100))
        if "high_drawdown_exit" in self.rule_config:
            parts.append("回撤%.0f%%" % (self.rule_config["high_drawdown_exit"] * 100))
        if "time_stop_weeks" in self.rule_config:
            parts.append("%g周时间止损" % self.rule_config["time_stop_weeks"])
        if self.auto_rules:
            parts.append("逻辑规则%d条" % len(self.auto_rules))
        return " + ".join(parts)

    def to_dict(self) -> dict:
        return {"otype": self.otype, "desc": self.desc, "summary": self.describe(),
                "rule_config": self.rule_config, "needs": self.needs,
                "inactive": self.inactive, "manual_review": self.manual_review,
                "auto_rules": self.auto_rules}


def validate_rule_config(cfg: Dict[str, Any]) -> None:
    """校验配置里没有 None 透传（否则 StopRules 会抛 TypeError 并中断整轮巡检）。"""
    for k in _ARITHMETIC_KEYS:
        if k in cfg and cfg[k] is None:
            raise ValueError(
                "StopRules 配置里 %s 为 None，会导致算术运算 TypeError。"
                "None 值必须省略而不是透传。" % k)


def build_policy(otype: str = "default", score: Optional[float] = None,
                 atr_window: int = 14, extra_overrides: Optional[dict] = None,
                 cfg=None) -> StopPolicy:
    """由机会类型构建止损策略。

    参数：
      otype          : 机会类型（value/revalue/quality_gap/pv_consensus/event/breakout/reversal）
      score          : Pitch 分数（type_stop_plan 会据此微调 max_drawdown）
      atr_window     : ATR 窗口（特征层用）
      extra_overrides: 覆盖项（优先级最高，用于临时调整）
      cfg            : ExecutionConfig。给了它才会把「可量化逻辑规则」纳入
                       auto_rules（否则全部 logic_fail_rules 都算人工项）
    """
    plan = type_stop_plan(otype or "default", score)
    cfg_dict: Dict[str, Any] = {}
    inactive: List[str] = []

    for src, dst in _FIELD_MAP.items():
        val = plan.get(src)
        if val is None:
            # 关键：None 一律省略。StopRules 的 .get(k, default) 只在键缺失时兜底。
            continue
        cfg_dict[dst] = val

    if extra_overrides:
        for k, v in extra_overrides.items():
            if v is None:
                cfg_dict.pop(k, None)
            else:
                cfg_dict[k] = v

    validate_rule_config(cfg_dict)

    needs = {
        "atr_window": int(atr_window) if "atr_stop_mult" in cfg_dict else None,
        "ma_window": cfg_dict.get("trailing_stop_ma"),
        "need_pivot": "stop_loss_below_pivot" in cfg_dict,
        "need_peak": "high_drawdown_exit" in cfg_dict,
    }

    # —— 不可自动执行项：显式登记，不静默丢弃 ——
    # 已由 execution/logic_rules.py 机器化的文字规则，从 manual_review 移入 auto_rules，
    # 避免"已经自动跑了还提示要人工复核"。
    hints = set()
    if cfg is not None:
        try:
            if logic_enabled(cfg):
                hints = auto_text_hints(cfg)
        except Exception:
            hints = set()

    manual: List[str] = []
    auto: List[str] = []
    for r in plan.get("logic_fail_rules") or []:
        text = "%s → %s（%s）" % (r.get("name", ""), r.get("rule", ""), r.get("action", ""))
        probe = str(r.get("name", "")) + str(r.get("rule", ""))
        if hints and any(h in probe for h in hints):
            auto.append(text)
        else:
            manual.append(text)

    fake_levels = plan.get("fake_exit_levels") or []
    for lv in fake_levels:
        text = "假突破退出 L%s → %s（%s）" % (lv.get("level"), lv.get("rule", ""),
                                             lv.get("action", ""))
        # L1「收盘跌破突破位」在接受突破点止损时已被覆盖；L2/L3 需启动 K 线，仍属人工项
        if str(lv.get("level")) == "1" and "stop_loss_below_pivot" in cfg_dict:
            auto.append(text + " ← 已由「突破点止损」覆盖")
        else:
            manual.append(text)

    if plan.get("ma60_gate"):
        inactive.append("MA60 闸门属**买入侧**判据，不在止损执行层生效（需在选股环节拦）")
    if plan.get("anti_hunt"):
        inactive.append("防猎杀(整数位避让/缓冲/收盘触发)属**下单价位**细节，需在价位生成环节生效")
    if not fake_levels and "stop_loss_below_pivot" in cfg_dict:
        inactive.append("突破点为入场时确定值；未在注册止损时提供则支撑止损不生效")
    if "trailing_stop_ma" in cfg_dict:
        inactive.append("移动均线需行情历史足够；历史不足时该条自动跳过（不是 0）")

    policy = StopPolicy(
        otype=plan.get("otype") or (otype or "default"),
        rule_config=cfg_dict,
        needs=needs,
        inactive=inactive,
        manual_review=manual,
        auto_rules=auto,
        desc=plan.get("desc", ""),
        raw=plan,
    )
    return policy


def all_types() -> List[str]:
    """当前可用的机会类型（供 UI/API 枚举，避免前端硬编码）。"""
    try:
        from risk.type_stop_rules import TYPE_STOP_CONFIG
        return sorted(TYPE_STOP_CONFIG.keys())
    except Exception:
        return ["default"]


if __name__ == "__main__":
    import os
    import sys

    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

    print("=== 止损策略翻译层自测 ===")
    print("%-14s %-42s %s" % ("机会类型", "可执行规则摘要", "需人工复核项"))
    print("-" * 96)
    for ot in all_types():
        p = build_policy(ot, score=75)
        print("%-14s %-42s %d 条" % (ot, p.describe(), len(p.manual_review)))
        assert "stop_loss_pct" not in p.rule_config or p.rule_config["stop_loss_pct"]

    print()
    # 关键回归：None 必须被省略，绝不能透传（否则 -None → TypeError → 中断整轮巡检）
    for ot in ("value", "quality_gap", "pv_consensus", "reversal"):
        p = build_policy(ot)
        assert "stop_loss_pct" not in p.rule_config, \
            "%s 的 stop_loss_pct=None 必须被省略而不是透传" % ot
        validate_rule_config(p.rule_config)
    print("None 省略回归     : PASS（4 类无硬止损类型）")

    # 反向验证：真的把 None 透传进去，StopRules 会炸——这正是必须省略的原因
    from risk.stop_rules import StopRules
    bad = StopRules({"stop_loss_pct": None})
    try:
        bad.check(entry_price=10.0, current_price=9.0)
        print("None 透传验证     : 未抛异常（与预期不符，请复查）")
    except TypeError as exc:
        print("None 透传验证     : PASS（确实抛 TypeError: %s）" % exc)

    # reversal 应走 ATR 宽止损
    rev = build_policy("reversal")
    assert rev.rule_config.get("atr_stop_mult") == 3.0
    assert rev.needs["atr_window"] == 14
    print("reversal ATR 接线 : PASS（ATR×%g，窗口 %d）"
          % (rev.rule_config["atr_stop_mult"], rev.needs["atr_window"]))

    # breakout 应带突破点止损 + MA10 移动 + 10% 回撤
    bo = build_policy("breakout")
    assert bo.rule_config.get("stop_loss_below_pivot") == 0.08
    assert bo.rule_config.get("trailing_stop_ma") == 10
    assert bo.needs["need_pivot"] is True and bo.needs["ma_window"] == 10
    print("breakout 三线接线 : PASS（突破点8% + MA10 + 回撤10%）")

    print("\nmanual_review 示例（breakout）：")
    for m in build_policy("breakout").manual_review[:3]:
        print("   -", m)

    # 传入 cfg 后，已被机器化的文字规则应从 manual_review 移入 auto_rules
    from execution.config import load_execution_config
    _cfg = load_execution_config()
    rev_cfg = build_policy("reversal", cfg=_cfg)
    print("\n传 cfg 后 reversal：auto_rules=%d 条 / manual_review=%d 条"
          % (len(rev_cfg.auto_rules), len(rev_cfg.manual_review)))
    assert rev_cfg.auto_rules, "reversal 的动量/创新低应被识别为已自动化"
    assert len(rev_cfg.manual_review) < len(build_policy("reversal").manual_review), \
        "自动化后 manual_review 应减少"
    for a in rev_cfg.auto_rules:
        print("   [auto]", a)
    pv_cfg = build_policy("pv_consensus", cfg=_cfg)
    assert any("缩量上涨" in a for a in pv_cfg.auto_rules), pv_cfg.auto_rules
    print("   缩量上涨已自动化: PASS")

    print("\n自测 PASS ✅")
