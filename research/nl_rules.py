# -*- coding: utf-8 -*-
r"""research/nl_rules.py — 自然语言 → 回测规则骨架（只解析/追问，不自动执行）

═══ 为什么（2026-11-30，P2-2）═══
Vibe 的回测支持「自然语言描述规则 → 缺条件继续追问 → 齐了再跑」。本仓回测需手写参数；
本模块先把中文描述**解析成结构化规则**，并明确「缺什么/不支持什么」：
  · 支持：均线交叉、N 日突破、RSI 阈值、止损百分比、持有 N 天、买入持有；
  · 缺阈值（如「RSI 低于」没数字）⇒ 进 `missing` + `questions`，不猜默认值；
  · MACD/KDJ 等 ⇒ `unsupported`（不假装支持）。
输出只是 spec，**不执行回测**；执行仍走 `backtest/bt_runner.py`。
"""
from __future__ import annotations

import re

SUPPORTED = ("ma_cross", "breakout", "rsi", "stop_loss", "hold_days", "buy_hold")
UNSUPPORTED = {"MACD": "macd", "KDJ": "kdj", "布林": "boll", "BOLL": "boll"}


def parse_rule(text: str) -> dict:
    t = str(text or "")
    rules, missing, questions, unsupported = [], [], [], []
    m = re.search(r"(\d+)\s*日均线.*?上穿\s*(\d+)\s*日均线", t)
    if m:
        rules.append({"type": "ma_cross", "fast": int(m.group(1)), "slow": int(m.group(2)),
                      "direction": "up"})
    m = re.search(r"(\d+)\s*日(?:新高|最高)", t)
    if m:
        rules.append({"type": "breakout", "days": int(m.group(1))})
    if "RSI" in t.upper():
        m = re.search(r"RSI\s*(?:低于|小于|<|<=|超卖|高于|大于|>|>=|超买)?\s*(\d+)", t, re.I)
        if m:
            op = "<" if re.search(r"低于|小于|<|超卖", t) else ">"
            rules.append({"type": "rsi", "op": op, "threshold": int(m.group(1))})
        else:
            missing.append("RSI 阈值")
            questions.append("RSI 的门槛是多少（例如 RSI 低于 30 买入）？")
    m = re.search(r"止损\s*(\d+(?:\.\d+)?)\s*%", t)
    if m:
        rules.append({"type": "stop_loss", "pct": float(m.group(1)) / 100.0})
    m = re.search(r"持有\s*(\d+)\s*(天|日|周)", t)
    if m:
        n = int(m.group(1)) * (7 if m.group(2) == "周" else 1)
        rules.append({"type": "hold_days", "days": n})
    if "买入持有" in t:
        rules.append({"type": "buy_hold"})
    for k, v in UNSUPPORTED.items():
        if k.lower() in t.lower() or k in t:
            unsupported.append(v)
    ok = bool(rules) and not missing
    if not rules and not missing and not unsupported:
        missing.append("买入条件")
        questions.append("请说明买入条件（例如 5 日均线上穿 20 日均线 / 突破 20 日新高）")
    return {"ok": ok, "rules": rules, "missing": missing, "questions": questions,
            "unsupported": sorted(set(unsupported)), "raw": t}


def to_spec(text: str) -> dict:
    """回测引擎可消费的最小 spec（未补齐时 `ready=False`，不静默给默认参数）。"""
    p = parse_rule(text)
    return {"ready": p["ok"], "entry": [r for r in p["rules"] if r["type"] in ("ma_cross", "breakout", "rsi")],
            "exit": [r for r in p["rules"] if r["type"] in ("stop_loss", "hold_days")],
            "missing": p["missing"], "unsupported": p["unsupported"], "questions": p["questions"]}
