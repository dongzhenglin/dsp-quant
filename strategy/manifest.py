# -*- coding: utf-8 -*-
r"""strategy/manifest.py — 策略清单（name/version/universe/warmup/lookback/params_schema）

═══ 为什么（2026-11-27，QuantDinger 评审 P1-1）═══
QuantDinger 的 Strategy API V2 先 `inspect_strategy_v2()` 校验清单，再跑回测/实盘；
本仓的策略是 dict/脚本，没有统一清单 ⇒ "这个策略需要多少预热、覆盖哪个 universe、参数 schema 是什么"
散落在代码里。本模块给出一份**最小、可校验**的清单，`strategy/readiness.py` 据此做就绪检查。

清单格式（YAML/JSON 均可）：
    name: "turn_low"
    version: "1.0.0"
    universe: "A_SHARE_QFQ"          # 标的池标识
    warmup_bars: 60                  # 需要的预热交易日
    lookback_days: 120               # 因子回看窗口
    params_schema: {topn: {type: int, min: 1, max: 50}}
    owner: "quant"
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

REQUIRED = ("name", "version", "universe", "warmup_bars", "lookback_days")


@dataclass
class Manifest:
    name: str
    version: str
    universe: str
    warmup_bars: int
    lookback_days: int
    params_schema: dict = field(default_factory=dict)
    owner: str = ""
    raw: dict = field(default_factory=dict)


def validate(d: dict) -> Manifest:
    if not isinstance(d, dict):
        raise ValueError("manifest 必须是 dict")
    miss = [k for k in REQUIRED if k not in d or d.get(k) in (None, "")]
    if miss:
        raise ValueError("manifest 缺少必填字段：%s" % miss)
    try:
        warm = int(d["warmup_bars"])
        look = int(d["lookback_days"])
    except (TypeError, ValueError):
        raise ValueError("warmup_bars / lookback_days 必须是整数")
    if warm < 0 or look < 0:
        raise ValueError("warmup_bars / lookback_days 不能为负")
    if warm < look:
        # 不是硬错，但通常是配置写反了 —— 明确报出来，不静默
        raise ValueError("warmup_bars(%d) < lookback_days(%d)：预热必须覆盖回看窗口" % (warm, look))
    schema = d.get("params_schema") or {}
    if not isinstance(schema, dict):
        raise ValueError("params_schema 必须是 dict")
    return Manifest(name=str(d["name"]), version=str(d["version"]), universe=str(d["universe"]),
                    warmup_bars=warm, lookback_days=look, params_schema=schema,
                    owner=str(d.get("owner") or ""), raw=dict(d))


def load(path) -> Manifest:
    p = Path(path)
    text = p.read_text(encoding="utf-8")
    d = yaml.safe_load(text) if p.suffix.lower() in (".yaml", ".yml") else json.loads(text)
    return validate(d)
