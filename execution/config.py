# -*- coding: utf-8 -*-
"""
execution/config.py — 执行层配置加载

遵守 AGENTS.md 架构铁律：所有"会变的阈值"放在 config/*.yaml，代码只读取分发。
缺省值与缺失兜底在此集中，缺文件/缺字段一律不崩溃。

用法：
  from execution.config import load_execution_config, load_risk_config
  cfg = load_execution_config()            # config/execution.yaml（缺失则全缺省）
  risk = load_risk_config()                # config/params.yaml 的 risk 段（可能为空 {}）
"""
import copy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional

import sys
# ★2026-09-25：本机控制台默认 GBK，直接 print emoji 会 UnicodeEncodeError（退出码 1）
#   → 统一强制 UTF-8（惯例同 scripts/install_tasks.py:26-30）；不删 emoji（它们写入 JSON/前端可见文案）。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

try:
    import yaml
except ImportError:                                    # pragma: no cover
    yaml = None

#: 仓库根目录（本文件位于 <root>/execution/config.py）
ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"
DEFAULT_CONFIG_PATH = CONFIG_DIR / "execution.yaml"
PARAMS_PATH = CONFIG_DIR / "params.yaml"

#: 全部缺省值。config/execution.yaml 只覆盖其中需要改的项。
DEFAULTS: Dict[str, Any] = {
    "enabled": False,
    "broker": "paper",
    "account": "default",
    "live_confirm_token": "",
    "dispatch": {
        "order_lane_maxsize": 500,
        "cancel_lane_maxsize": 200,
        "submit_interval_ms": 50,
        "cancel_interval_ms": 0,
        "queue_full_action": "reject",
    },
    "order_lifecycle": {
        "pending_cancel_after_seconds": 60,
        "reconcile_interval_seconds": 15,
        "max_cancel_attempts": 5,
    },
    "stop_daemon": {
        "enabled": True,
        "poll_interval_seconds": 5,
        "on_exit_failure": "retry",
        "max_exit_attempts": 5,
        "retry_backoff_seconds": 10,
        "require_entry_price": True,
        "max_price_staleness_days": 7,
    },
    "paper": {
        "initial_cash": 1_000_000,
        "price_adjust": "none",
        "price_source": "bars",
        "enforce_t1": True,
        # 模拟盘账本路径。留空 = 生产 data/cache/paper.db；
        # 指向别的文件即可开一个沙箱模拟盘（试用手工下单不影响真实模拟盘记录）
        "db_path": "",
    },
    "features": {
        "enabled": True,
        "price_adjust": "none",      # ATR/均线用的复权口径（none=不复权，贴近真实成交价）
        "atr_window": 14,            # ATR 窗口（Wilder）
        "ma_fallback_window": 50,    # 未指定移动均线窗口时的默认值
        "cache_ttl_sec": 300,        # 行情缓存 TTL
    },
    # 可量化的「逻辑失效」止损规则。rules 为空则用 execution/logic_rules.DEFAULT_RULES。
    "logic_rules": {
        "enabled": True,
        "rules": [],
    },
    "alerts": {
        "echo_to_stdout": True,
        "max_message_chars": 800,
    },
}

#: 各数值项的合理下限（防呆：负值/零会导致死循环或永远不节流）
_MINIMUMS: Dict[str, Dict[str, int]] = {
    "dispatch": {
        "order_lane_maxsize": 1,
        "cancel_lane_maxsize": 1,
        "submit_interval_ms": 0,
        "cancel_interval_ms": 0,
    },
    "order_lifecycle": {
        "pending_cancel_after_seconds": 1,
        "reconcile_interval_seconds": 1,
        "max_cancel_attempts": 1,
    },
    "stop_daemon": {
        "poll_interval_seconds": 1,
        "max_exit_attempts": 1,
        "retry_backoff_seconds": 0,
        "max_price_staleness_days": 0,
    },
    "paper": {"initial_cash": 1},
    "features": {"atr_window": 2, "ma_fallback_window": 2, "cache_ttl_sec": 0},
    "alerts": {"max_message_chars": 80},
}


def _deep_merge(base: dict, override: dict) -> dict:
    """把 override 深合并进 base 的副本。"""
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _clamp_minimums(cfg: dict) -> dict:
    """数值项按下限夹紧；类型不对则回落到缺省值（不抛错）。"""
    for section, keys in _MINIMUMS.items():
        sec = cfg.get(section)
        if not isinstance(sec, dict):
            continue
        for key, minimum in keys.items():
            raw = sec.get(key, DEFAULTS[section][key])
            try:
                val = int(raw)
            except (TypeError, ValueError):
                val = int(DEFAULTS[section][key])
            sec[key] = max(minimum, val)
    return cfg


@dataclass
class ExecutionConfig:
    """执行层配置。嵌套段用 dget() 读取，缺失一律回落缺省值。"""
    enabled: bool = False
    broker: str = "paper"
    account: str = "default"
    live_confirm_token: str = ""
    dispatch: Dict[str, Any] = field(default_factory=dict)
    order_lifecycle: Dict[str, Any] = field(default_factory=dict)
    stop_daemon: Dict[str, Any] = field(default_factory=dict)
    paper: Dict[str, Any] = field(default_factory=dict)
    features: Dict[str, Any] = field(default_factory=dict)
    logic_rules: Dict[str, Any] = field(default_factory=dict)
    alerts: Dict[str, Any] = field(default_factory=dict)
    raw: Dict[str, Any] = field(default_factory=dict)
    source_path: str = ""

    def dget(self, section: str, key: str, default: Any = None) -> Any:
        sec = getattr(self, section, None)
        if isinstance(sec, dict) and key in sec:
            return sec[key]
        if default is not None:
            return default
        return DEFAULTS.get(section, {}).get(key)

    def to_dict(self) -> dict:
        out = _deep_merge(DEFAULTS, self.raw or {})
        out.update({
            "enabled": self.enabled,
            "broker": self.broker,
            "account": self.account,
            "live_confirm_token": self.live_confirm_token,
        })
        return out


def load_execution_config(path: Optional[str] = None) -> ExecutionConfig:
    """读取执行层配置。文件不存在/解析失败 -> 全部缺省，不崩溃。"""
    p = Path(path) if path else DEFAULT_CONFIG_PATH
    raw: dict = {}
    if p.exists() and yaml is not None:
        try:
            loaded = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            if isinstance(loaded, dict):
                raw = loaded
        except Exception:
            raw = {}

    merged = _clamp_minimums(_deep_merge(DEFAULTS, raw))
    cfg = ExecutionConfig(
        enabled=bool(merged.get("enabled", False)),
        broker=str(merged.get("broker") or "paper"),
        account=str(merged.get("account") or "default"),
        live_confirm_token=str(merged.get("live_confirm_token") or ""),
        dispatch=merged["dispatch"],
        order_lifecycle=merged["order_lifecycle"],
        stop_daemon=merged["stop_daemon"],
        paper=merged["paper"],
        features=merged["features"],
        logic_rules=merged["logic_rules"],
        alerts=merged["alerts"],
        raw=raw,
        source_path=str(p),
    )
    return cfg


def load_risk_config(path: Optional[str] = None) -> dict:
    """读取 config/params.yaml 的 risk 段（供 risk.stop_rules.StopRules 使用）。

    注意：最小版 params.yaml 不含 risk 段属于正常情况——StopRules 自带缺省值，
    因此这里返回空 dict 是可接受的，不视为错误。
    """
    p = Path(path) if path else PARAMS_PATH
    if not p.exists() or yaml is None:
        return {}
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    risk = data.get("risk")
    return risk if isinstance(risk, dict) else {}


if __name__ == "__main__":
    print("=== 配置加载自测 ===")
    cfg = load_execution_config()
    print("配置来源      :", cfg.source_path)
    print("enabled       :", cfg.enabled)
    print("broker        :", cfg.broker)
    print("下单队列上限  :", cfg.dget("dispatch", "order_lane_maxsize"))
    print("提交节流(ms)  :", cfg.dget("dispatch", "submit_interval_ms"))
    print("止损失败策略  :", cfg.dget("stop_daemon", "on_exit_failure"))

    # 缺失文件必须回落缺省而不崩溃
    nf = load_execution_config(path=str(CONFIG_DIR / "__not_exist__.yaml"))
    assert nf.broker == "paper" and nf.enabled is False
    assert nf.dget("dispatch", "submit_interval_ms") == 50

    # 负数/非法值必须被夹紧
    print("risk 段       :", load_risk_config() or "{}（最小配置无 risk 段，正常）")
    print("\n自测 PASS ✅")
