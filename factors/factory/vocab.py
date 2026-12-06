# -*- coding: utf-8 -*-
r"""factors/factory/vocab.py — 因子工厂词表装配（配置驱动；改词表不改代码）

读 `config/factor_factory.yaml`（缺失回退 `.example`），把「特征叶子 + 算子 + 搜索参数 +
硬门槛」装配成运行时词表 `Vocab`。约定：

* YAML 只做**开关与参数**（哪些特征/算子参与生成、门槛多少），
  实现仍在 `features.py` / `ops.py` 的注册表里 —— 符合 AGENTS.md「配置驱动、代码只分发」；
* YAML 里出现而代码未注册的名字 → **跳过并记录 warning**（不崩、不静默当已启用）；
* 配置缺失 → 全量词表 + 内置默认参数（缺省值合理兜底）。

用法：
    from factors.factory.vocab import load_vocab
    v = load_vocab()
    v.features      # set[str] 参与生成的叶子
    v.ops           # {name: {"arity":..., "fn":...}} 参与生成的算子
    v.search        # 搜索参数（population/generations/...）
    v.gates         # 硬门槛
"""
from __future__ import annotations

import sys
from pathlib import Path

import yaml

BASE = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(BASE))

from factors.factory.features import FEATURE_REGISTRY       # noqa: E402
from factors.factory.ops import OP_REGISTRY                 # noqa: E402

__all__ = ["Vocab", "load_vocab", "CONFIG_PATH", "CONFIG_FALLBACK", "ANCHOR_NAMES"]

CONFIG_PATH = BASE / "config" / "factor_factory.yaml"
CONFIG_FALLBACK = BASE / "config" / "factor_factory.yaml.example"

# 去重/正交锚点（与九步验证链 `validation/levistock_nine_step.py` 的 ANCHORS 同口径，
#   保证"与池内因子的相关性"这个判据在两条链上可比较）
ANCHOR_NAMES = ("turn_low20", "turn_low60", "reversal20", "lowvol20", "amihud20", "turn_std20")

DEFAULTS = {
    "domain": {"stocks": 300, "start": "2020-06-01", "end": "", "rebalance": 20, "topn": 20,
               "ic_horizon": 20, "holdout_year": "2026"},
    "search": {"engine": "evolution", "population": 120, "generations": 4, "max_len": 11,
               "elite_frac": 0.25, "crossover_rate": 0.30, "seed": 20261005, "stage_a_topk": 8,
               "leaf_bias": 0.55, "novelty_penalty": 0.0},
    "gates": {"min_coverage": 0.60, "icir_gate": 0.30, "dedup_gate": 0.50, "ortho_gate": 0.30,
              "excess_gate": 0.0030, "keep_gate": 0.70, "excess_gate_pp": 0.30,
              # ★2026-10-04 补强（实测发现的两个门槛缺口，见 pipeline._stage_b 的 ⑤/⑥）：
              #   worst_year_floor_pp=None ⇒ 判据**锚定对照**（不得比池内有效策略的最差年份更差）
              "worst_year_floor_pp": None},
}


class Vocab:
    """运行时词表（特征/算子/参数/门槛）——不可变约定：装配后不再改。"""

    def __init__(self, features: dict, ops: dict, domain: dict, search: dict, gates: dict,
                 anchors: tuple, warnings: list[str], source: str, extras: tuple = ()):
        self.features = {k: v for k, v in features.items()}
        self.feature_names = frozenset(self.features)
        self.ops = {k: v for k, v in ops.items()}
        self.domain = domain
        self.search = search
        self.gates = gates
        self.anchors = tuple(anchors)
        self.extras = tuple(extras)          # ★扩展数据域（panel 扩展字段名）
        self.warnings = list(warnings)
        self.source = source

    def __repr__(self):
        return (f"<Vocab {len(self.features)} 特征 / {len(self.ops)} 算子 "
                f"/ extras {len(self.extras)} engine={self.search.get('engine')} "
                f"src={Path(self.source).name}>")

    def describe(self) -> dict:
        return {
            "source": self.source,
            "features": {k: {"cn": v["cn"], "family": v["family"]} for k, v in self.features.items()},
            "operators": {k: {"arity": v["arity"], "cn": OP_REGISTRY[k]["cn"]} for k, v in self.ops.items()},
            "domain": self.domain, "search": self.search, "gates": self.gates,
            "anchors": list(self.anchors), "extras": list(self.extras), "warnings": self.warnings,
        }


def _read(path: Path) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def load_vocab(force: bool = False, path: Path | None = None) -> Vocab:
    """读取并装配词表（模块级缓存；force=True 重读）"""
    global _CACHE
    if _CACHE is not None and not force and path is None:
        return _CACHE

    warn: list[str] = []
    p = Path(path) if path else (CONFIG_PATH if CONFIG_PATH.exists() else CONFIG_FALLBACK)
    doc = {}
    if Path(p).exists():
        try:
            doc = _read(Path(p))
        except Exception as e:                                   # noqa: BLE001
            warn.append(f"配置解析失败（回退内置默认）：{type(e).__name__}: {e}")
            doc = {}
    else:
        warn.append(f"未找到配置 {CONFIG_PATH}（也未见 .example）→ 使用全量词表 + 内置默认参数")

    # ---- 算子 ----
    ops_doc = doc.get("operators") or {}
    ops_enabled = ops_doc.get("enabled")
    ops_disabled = set(ops_doc.get("disabled") or [])
    if ops_enabled is None:
        ops = {k: v for k, v in OP_REGISTRY.items() if k not in ops_disabled}
    else:
        ops = {}
        for k in ops_enabled:
            k = str(k).strip().upper()
            if k in OP_REGISTRY and k not in ops_disabled:
                ops[k] = OP_REGISTRY[k]
            else:
                warn.append(f"算子 {k} 未在代码注册表中（或已 disabled）→ 跳过")

    # ---- 特征 ----
    fea_doc = doc.get("features") or {}
    fea_enabled = fea_doc.get("enabled")
    fea_disabled = set(fea_doc.get("disabled") or [])
    if fea_enabled is None:
        feats = {k: v for k, v in FEATURE_REGISTRY.items() if k not in fea_disabled}
    else:
        feats = {}
        for k in fea_enabled:
            k = str(k).strip()
            if k in FEATURE_REGISTRY and k not in fea_disabled:
                feats[k] = FEATURE_REGISTRY[k]
            else:
                warn.append(f"特征 {k} 未在代码注册表中（或已 disabled）→ 跳过")

    if len(feats) < 2:
        warn.append("启用特征 <2 ⇒ 公式空间退化，已回退全量特征")
        feats = dict(FEATURE_REGISTRY)
    if not ops:
        warn.append("无可用算子 ⇒ 已回退全量算子")
        ops = dict(OP_REGISTRY)

    # ---- 参数 / 门槛 ----
    domain = dict(DEFAULTS["domain"])
    domain.update({k: v for k, v in (doc.get("domain") or {}).items() if v is not None})
    search = dict(DEFAULTS["search"])
    search.update({k: v for k, v in (doc.get("search") or {}).items() if v is not None})
    for k in ("population", "generations", "max_len", "stage_a_topk"):
        search[k] = int(search[k])
    for k in ("elite_frac", "crossover_rate", "leaf_bias", "novelty_penalty"):
        search[k] = float(search[k])
    for k in ("stocks", "rebalance", "topn", "ic_horizon"):
        domain[k] = int(domain[k])

    gates = dict(DEFAULTS["gates"])
    for k, v in (doc.get("gates") or {}).items():
        if v is None:
            continue
        try:
            gates[k] = float(v)
        except (TypeError, ValueError):
            warn.append(f"门槛 {k}={v!r} 不是数字 → 已忽略")
    gates["worst_year_floor_pp"] = (float(gates["worst_year_floor_pp"])
                                    if gates.get("worst_year_floor_pp") is not None else None)

    anchors = tuple(doc.get("anchors") or ANCHOR_NAMES)
    unknown = [a for a in anchors if a not in ANCHOR_NAMES]
    if unknown:
        warn.append(f"未知锚点 {unknown} → 已忽略（可用锚点：{list(ANCHOR_NAMES)}）")
        anchors = tuple(a for a in anchors if a in ANCHOR_NAMES) or ANCHOR_NAMES

    # ---- 扩展数据域（★2026-10-05）----
    # ★与 features/ops 的缺省语义**故意不同**：这两个是「缺省=全量」（代码注册表就是全部可能）；
    #   而 extras 缺省 = **不加载任何扩展域** —— 理由：扩展域要读外部库（两融/龙虎榜/股东户数），
    #   若缺省全开，一份**旧配置**复跑出来的结果会与当初不一致（研究系统里"结果不可复现"比
    #   "少一个赛道"严重得多）⇒ 必须**显式启用**。真正的开关仍在配置里（AGENTS.md 全部模块动态化）。
    ex_doc = doc.get("extras") or {}
    ex_enabled = ex_doc.get("enabled")
    ex_disabled = {str(x).strip() for x in (ex_doc.get("disabled") or [])}
    if ex_enabled is None:
        extras: tuple = ()
        if doc:
            warn.append("未配置 extras.enabled ⇒ 扩展数据域不加载（仅 OHLCV+换手；"
                        "要用新赛道请在 config/factor_factory.yaml 显式启用）")
    else:
        extras = tuple(str(k).strip() for k in ex_enabled
                       if str(k).strip() and str(k).strip() not in ex_disabled)
        try:
            from factors.factory.extras import EXTRA_REGISTRY as _EX
            miss = [k for k in extras if k not in _EX]
            if miss:
                warn.append(f"扩展域 {miss} 未在 factors/factory/extras.py 注册 → 跳过")
                extras = tuple(k for k in extras if k in _EX)
        except Exception as e:                                       # noqa: BLE001
            warn.append(f"扩展域注册表不可用（{type(e).__name__}: {e}）→ 本次不加载扩展域")
            extras = ()

    v = Vocab(feats, ops, domain, search, gates, anchors, warn, str(p), extras=extras)
    if path is None:
        _CACHE = v
    return v


_CACHE: Vocab | None = None
