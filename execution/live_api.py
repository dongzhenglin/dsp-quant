# -*- coding: utf-8 -*-
"""
execution/live_api.py — 执行层数据通道（供 /api/live/execution* 消费）

遵守 AGENTS.md 与 deck/UI_STANDARD.md：
- UI 是壳、数据是 API：本模块只**读**，不产生交易动作、不启动守护、不下单
- 禁止前端直连数据库：所有数据经此层整理成 JSON 契约
- 枚举动态下发：机会类型 / 各类型止损方案 / 订单状态 由本层给出，前端不硬编码
- schema_version 随响应下发，前端可校验

⚠️ 只读铁律：
本层**绝不实例化 PaperBroker**——它的构造函数会经由 `strategy.paper_account.PaperAccount`
往生产 `data/cache/paper.db` 建表并插入账户行。
持仓一律以 `mode=ro` 打开 paper.db 读取，且表不存在时返回空并显式说明。

响应统一信封：
    {"ok": bool, "schema_version": "1.0", "ts": "...", ...}
任何异常都转成 ok=False + error，绝不抛给 HTTP 层（否则前端只能看到 500）。
"""
import logging
import math
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import load_execution_config, load_risk_config
from .order_types import SCHEMA_VERSION        # 契约版本单一来源
from .store import DB_PATH, ExecutionStore
from .stop_policy import all_types, build_policy

import sys
# ★2026-09-25：本机控制台默认 GBK，直接 print emoji 会 UnicodeEncodeError（退出码 1）
#   → 统一强制 UTF-8（惯例同 scripts/install_tasks.py:26-30）；不删 emoji（它们写入 JSON/前端可见文案）。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent


def _exec_cache_dir() -> Path:
    """缓存目录：优先 data/cache.py 的 CACHE_DIR（保留 LWQUANT_CACHE_DIR 演示模式覆盖），
    不可用时回退 <repo>/data/cache。★2026-09-25 统一口径（原硬编码会让演示模式下
    账本落到仓库真实 data/cache）。注意：config 的 paper.db_path 仍优先于本常量
    （见 _paper_db_path），沙箱账本不受影响。"""
    try:
        from data.cache import CACHE_DIR as _CD
        return Path(_CD)
    except Exception:
        return ROOT / "data" / "cache"


PAPER_DB = _exec_cache_dir() / "paper.db"

_POLICY_CACHE: Dict[str, dict] = {}


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _clean(v: Any) -> Any:
    """把 NaN/Inf 转成 None——JSON 里出现 NaN 会让前端 JSON.parse 失败。"""
    if isinstance(v, float):
        return v if math.isfinite(v) else None
    if isinstance(v, dict):
        return {k: _clean(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_clean(x) for x in v]
    return v


def _envelope(**kw) -> dict:
    out = {"ok": True, "schema_version": SCHEMA_VERSION, "ts": _now()}
    out.update(kw)
    return _clean(out)


def _fail(msg: str, **kw) -> dict:
    out = {"ok": False, "schema_version": SCHEMA_VERSION, "ts": _now(),
           "error": str(msg)}
    out.update(kw)
    return out


def _store() -> ExecutionStore:
    return ExecutionStore()


def policy_of(otype: str, score=None) -> dict:
    """取（并缓存）某机会类型的止损方案摘要。

    必须把 cfg 传进 build_policy，否则「已被机器化的逻辑规则」不会被算进
    auto_rules，页面会把它错报成"待人工复核"。
    """
    key = "%s|%s" % (otype or "", "" if score is None else score)
    if key not in _POLICY_CACHE:
        try:
            cfg = load_execution_config()
        except Exception:
            cfg = None
        p = build_policy(otype or "default", score,
                         atr_window=int((cfg.dget("features", "atr_window", 14)
                                         if cfg else 14) or 14),
                         cfg=cfg)
        _POLICY_CACHE[key] = {
            "otype": p.otype or (otype or "default"),
            "summary": p.describe(),
            "rule_config": p.rule_config,
            "needs": p.needs,
            "manual_review": p.manual_review,
            "auto_rules": p.auto_rules,
            "inactive": p.inactive,
            "desc": p.desc,
        }
    return _POLICY_CACHE[key]


# ---------------------------------------------------------------------------
# 只读读取模拟盘账本（表不存在时返回空，绝不建表）
#
# ⚠️ 路径必须与写入端一致：`PaperBroker` 会按 config 的 `paper.db_path` 选账本
# （沙箱模式），读侧若硬编码生产 paper.db 就会出现「订单成交了、持仓页却是空的」。
# 故这里统一走 _paper_db_path()。
# ---------------------------------------------------------------------------
def _paper_db_path(cfg=None) -> Path:
    """解析模拟盘账本路径：优先 config.paper.db_path，否则生产 paper.db。"""
    try:
        c = cfg if cfg is not None else load_execution_config()
        p = str(c.dget("paper", "db_path", "") or "").strip()
        if p:
            q = Path(p)
            return q if q.is_absolute() else (ROOT / q)
    except Exception:
        pass
    return PAPER_DB


def _paper_positions(account: Optional[str] = None, db_path: Optional[Path] = None) -> tuple:
    """返回 (positions, note)。只读，缺失即空。"""
    db = Path(db_path) if db_path else _paper_db_path()
    if not db.exists():
        return [], "模拟盘账本尚不存在: %s" % db.name
    try:
        con = sqlite3.connect("file:%s?mode=ro" % db.as_posix(), uri=True)
        con.row_factory = sqlite3.Row
        try:
            tabs = {r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            if "positions" not in tabs:
                return [], "模拟盘尚无持仓表（未产生过模拟成交）"
            sql = ("SELECT account, code, qty, avg_cost, entry_date "
                   "FROM positions")
            args: tuple = ()
            if account:
                sql += " WHERE account=?"
                args = (account,)
            rows = [dict(r) for r in con.execute(sql + " ORDER BY code", args)]
        finally:
            con.close()
        return rows, ""
    except Exception as exc:
        logger.warning("读取模拟盘持仓失败: %s", exc)
        return [], "读取模拟盘持仓失败: %s" % exc


def _paper_cash(account: Optional[str] = None, db_path: Optional[Path] = None) -> dict:
    db = Path(db_path) if db_path else _paper_db_path()
    if not db.exists():
        return {}
    try:
        con = sqlite3.connect("file:%s?mode=ro" % db.as_posix(), uri=True)
        con.row_factory = sqlite3.Row
        try:
            tabs = {r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            if "accounts" not in tabs:
                return {}
            sql = "SELECT name, initial_cash, cash, start_date FROM accounts"
            args: tuple = ()
            if account:
                sql += " WHERE name=?"
                args = (account,)
            r = con.execute(sql, args).fetchone()
            return dict(r) if r else {}
        finally:
            con.close()
    except Exception:
        return {}


def _bars_freshness() -> dict:
    """各复权口径的最新交易日（查 bar_meta，一次拿全）。

    为什么要暴露它：若所用口径的行情落后于当前日期，市价单会被陈旧度守护拒绝。
    把这件事在页面上显式化，比等用户下单被拒后再排查要好。
    """
    from .features import BARS_DB, is_stale
    out = {"db": str(BARS_DB), "adjusts": {}, "error": ""}
    if not Path(BARS_DB).exists():
        out["error"] = "行情库不存在: %s" % BARS_DB
        return out
    try:
        con = sqlite3.connect("file:%s?mode=ro" % Path(BARS_DB).as_posix(), uri=True)
        try:
            for adj, end in con.execute(
                    "SELECT adjust, MAX(end_date) FROM bar_meta GROUP BY adjust"):
                out["adjusts"][str(adj)] = str(end or "")
        finally:
            con.close()
    except Exception as exc:
        out["error"] = "读取 bar_meta 失败: %s" % exc
    return out


# ---------------------------------------------------------------------------
# 端点
# ---------------------------------------------------------------------------
def live_execution() -> dict:
    """执行层总览：开关 / 券商 / 节流 / 队列约定 / 止损守护 / 计数。"""
    try:
        cfg = load_execution_config()
        st = _store()
        stats = st.stats()
        alerts_open = st.list_alerts(limit=500, unresolved_only=True)
        stops = st.list_stops(enabled_only=False)

        by_state: Dict[str, int] = {}
        by_otype: Dict[str, int] = {}
        for r in stops:
            by_state[str(r.get("state") or "")] = by_state.get(str(r.get("state") or ""), 0) + 1
            ot = str(r.get("otype") or "-")
            by_otype[ot] = by_otype.get(ot, 0) + 1

        # 安全项：任何一项为"未加固"都要在页面上看得见
        safety = {
            "enabled": bool(cfg.enabled),
            "broker": str(cfg.broker),
            "live_confirm_token_set": bool(str(cfg.live_confirm_token or "").strip()),
            "paper_enforce_t1": bool(cfg.dget("paper", "enforce_t1", True)),
            "features_enabled": bool(cfg.dget("features", "enabled", True)),
            "stop_require_entry": bool(cfg.dget("stop_daemon", "require_entry_price", True)),
            "stop_on_exit_failure": str(cfg.dget("stop_daemon", "on_exit_failure", "retry")),
        }
        paper_db = str(cfg.dget("paper", "db_path", "") or "")
        write_ops = {
            "enabled": bool(cfg.enabled),
            "confirm_required": True,
            "confirm_mode": "token" if str(cfg.live_confirm_token or "").strip() else "literal",
            "paper_sandbox": bool(paper_db),
            "endpoints": ["/api/execution/order", "/api/execution/cancel",
                          "/api/execution/stop_register", "/api/execution/stop_disarm",
                          "/api/execution/stop_enable"],
        }

        # 行情新鲜度：所用口径落后会让市价单被拒，提前显式化
        from .features import is_stale
        freshness = _bars_freshness()
        used_adjust = str(cfg.dget("paper", "price_adjust", "none") or "none")
        used_date = (freshness.get("adjusts") or {}).get(used_adjust, "")
        freshness["used_adjust"] = used_adjust
        freshness["used_date"] = used_date
        freshness["max_staleness_days"] = int(
            cfg.dget("stop_daemon", "max_price_staleness_days", 7) or 0)
        freshness["stale"] = is_stale(used_date, freshness["max_staleness_days"])
        dispatch = {
            "order_lane_maxsize": cfg.dget("dispatch", "order_lane_maxsize"),
            "cancel_lane_maxsize": cfg.dget("dispatch", "cancel_lane_maxsize"),
            "submit_interval_ms": cfg.dget("dispatch", "submit_interval_ms"),
            "cancel_interval_ms": cfg.dget("dispatch", "cancel_interval_ms"),
        }
        lifecycle = {
            "pending_cancel_after_seconds": cfg.dget("order_lifecycle", "pending_cancel_after_seconds"),
            "reconcile_interval_seconds": cfg.dget("order_lifecycle", "reconcile_interval_seconds"),
            "max_cancel_attempts": cfg.dget("order_lifecycle", "max_cancel_attempts"),
        }
        return _envelope(
            config_path=str(cfg.source_path),
            safety=safety, dispatch=dispatch, lifecycle=lifecycle,
            write_ops=write_ops, data_freshness=freshness,
            stats=stats,
            stops={"n": len(stops), "by_state": by_state, "by_otype": by_otype},
            alerts_open=len(alerts_open),
            alerts_critical=sum(1 for a in alerts_open if str(a.get("level")) == "critical"),
        )
    except Exception as exc:
        logger.exception("live_execution 失败")
        return _fail("执行层总览读取失败: %s" % exc)


def live_execution_positions() -> dict:
    """持仓 + 止损监控状态（按标的内连接）。

    这是本页的核心：把「持仓」与「该持仓实际生效的止损规则」并排显示，
    并显式标注哪些规则因缺数据未生效（last_skip_reason）——
    避免"以为有保护其实没有"。
    """
    try:
        cfg = load_execution_config()
        account = str(cfg.account or "default")
        st = _store()
        stops = {str(r.get("code")): r for r in st.list_stops(enabled_only=False)}
        db = _paper_db_path(cfg)
        positions, note = _paper_positions(account, db_path=db)
        cash = _paper_cash(account, db_path=db)

        items: List[dict] = []
        seen = set()
        for p in positions:
            code = str(p.get("code") or "")
            seen.add(code)
            s = stops.get(code) or {}
            pol = policy_of(str(s.get("otype") or "")) if s else None
            qty = int(p.get("qty") or 0)
            cost = float(p.get("avg_cost") or 0.0)
            items.append({
                "code": code,
                "account": p.get("account") or account,
                "qty": qty,
                "avg_cost": cost,
                "entry_date": p.get("entry_date") or "",
                "stop": {
                    "registered": bool(s),
                    "otype": s.get("otype") or "",
                    "entry_price": s.get("entry_price"),
                    "pivot_price": s.get("pivot_price"),
                    "score": s.get("score"),
                    "peak_price": s.get("peak_price"),
                    "state": s.get("state") or ("—" if not s else ""),
                    "enabled": bool(s.get("enabled")) if s else False,
                    "exit_attempts": s.get("exit_attempts") or 0,
                    "last_error": s.get("last_error") or "",
                    "last_skip_reason": s.get("last_skip_reason") or "",
                } if s else {"registered": False},
                "policy": {"summary": pol["summary"],
                           "manual_review": len(pol["manual_review"]),
                           "auto_rules": len(pol.get("auto_rules") or [])} if pol else None,
            })

        # 有止损监控但已无持仓的（例如已清仓但监控残留）——显式列出，不藏
        orphans = []
        for code, s in stops.items():
            if code in seen:
                continue
            if int(s.get("enabled") or 0) != 1:
                continue
            orphans.append({"code": code, "state": s.get("state"),
                            "otype": s.get("otype") or "",
                            "entry_price": s.get("entry_price"),
                            "qty": s.get("qty")})

        items.sort(key=lambda x: x["code"])
        return _envelope(
            account=account, items=items, n=len(items),
            orphans=orphans, orphan_n=len(orphans),
            cash={"initial": cash.get("initial_cash"), "cash": cash.get("cash"),
                  "start_date": cash.get("start_date")},
            paper_db=str(db), note=note,
        )
    except Exception as exc:
        logger.exception("live_execution_positions 失败")
        return _fail("持仓与止损状态读取失败: %s" % exc)


def live_execution_orders(limit: int = 100) -> dict:
    """委托流水（含状态机状态与撤单尝试次数）。"""
    try:
        st = _store()
        rows = st.list_orders(limit=int(limit or 100))
        items = []
        for r in rows:
            items.append({
                "client_order_id": r.get("client_order_id"),
                "plan_id": r.get("plan_id") or "",
                "code": r.get("code") or "",
                "side": r.get("side") or "",
                "qty": r.get("qty"),
                "status": r.get("status") or "",
                "filled_qty": r.get("filled_qty") or 0,
                "filled_price": r.get("filled_price") or 0,
                "broker_order_id": r.get("broker_order_id") or "",
                "cancel_attempts": r.get("cancel_attempts") or 0,
                "last_error": r.get("last_error") or "",
                "created_at": r.get("created_at") or "",
                "updated_at": r.get("updated_at") or "",
            })
        # 状态分布（供页面画概览）
        by_status: Dict[str, int] = {}
        for it in items:
            by_status[it["status"]] = by_status.get(it["status"], 0) + 1
        return _envelope(items=items, n=len(items), by_status=by_status)
    except Exception as exc:
        logger.exception("live_execution_orders 失败")
        return _fail("委托流水读取失败: %s" % exc)


def live_execution_alerts(limit: int = 100) -> dict:
    """告警（未决优先）。critical 必须一眼可见。"""
    try:
        st = _store()
        open_rows = st.list_alerts(limit=int(limit or 100), unresolved_only=True)
        all_rows = st.list_alerts(limit=int(limit or 100), unresolved_only=False)
        by_level: Dict[str, int] = {}
        for a in open_rows:
            lv = str(a.get("level") or "")
            by_level[lv] = by_level.get(lv, 0) + 1
        return _envelope(
            open_items=open_rows, open_n=len(open_rows),
            recent_items=all_rows, recent_n=len(all_rows),
            by_level=by_level,
            critical_n=sum(1 for a in open_rows if str(a.get("level")) == "critical"),
        )
    except Exception as exc:
        logger.exception("live_execution_alerts 失败")
        return _fail("告警读取失败: %s" % exc)


def live_execution_enums() -> dict:
    """枚举动态下发：机会类型 + 各类型止损方案 + 订单/止损状态。

    铁律③：前端不硬编码枚举。新增机会类型只要 risk/type_stop_rules 里加一条，
    本接口自动带出，页面零改动。
    """
    try:
        types = all_types()
        policies = []
        for ot in types:
            p = policy_of(ot)
            policies.append({
                "otype": ot,
                "summary": p["summary"],
                "rule_config": p["rule_config"],
                "manual_review": p["manual_review"],
                "auto_rules": p.get("auto_rules") or [],
                "inactive": p["inactive"],
                "desc": p["desc"],
            })
        from .order_types import OrderStatus, PriceType
        from .stop_daemon import (STATE_EXITED, STATE_EXITING, STATE_NEEDS_MANUAL,
                                  STATE_RETRY_PENDING, STATE_WATCHING)
        from . import logic_rules
        cfg = load_execution_config()
        return _envelope(
            otypes=types,
            policies=policies,
            order_status=[s.value for s in OrderStatus],
            price_types={str(p.value): p.name for p in PriceType},
            stop_states={
                STATE_WATCHING: "监控中",
                STATE_EXITING: "卖出中",
                STATE_RETRY_PENDING: "待重试",
                STATE_EXITED: "已退出",
                STATE_NEEDS_MANUAL: "需人工处理",
            },
            logic_rules=logic_rules.catalog(cfg),
            default_stop_policy=policy_of("")["summary"],
        )
    except Exception as exc:
        logger.exception("live_execution_enums 失败")
        return _fail("枚举下发失败: %s" % exc)


if __name__ == "__main__":
    import json
    import os
    import sys

    sys.path.insert(0, str(ROOT))
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")

    print("=== 执行层数据通道自测（只读）===")
    for name, fn in (("总览", live_execution), ("持仓+止损", live_execution_positions),
                     ("委托", live_execution_orders), ("告警", live_execution_alerts),
                     ("枚举", live_execution_enums)):
        d = fn()
        assert d.get("schema_version") == SCHEMA_VERSION, name
        keys = [k for k in d.keys() if k not in ("ok", "schema_version", "ts")]
        print("  %-10s ok=%s  %s" % (name, d.get("ok"), keys[:6]))
        assert d.get("ok") is True, "%s 失败: %s" % (name, d.get("error"))
        # JSON 必须可序列化（不含 NaN）——否则前端 JSON.parse 会炸
        json.dumps(d, ensure_ascii=False, allow_nan=False)

    ov = live_execution()
    print("\n  安全开关:", ov["safety"])
    print("  派单约定:", ov["dispatch"])
    print("  止损分布:", ov["stops"])
    en = live_execution_enums()
    print("  机会类型 %d 类:" % len(en["otypes"]), en["otypes"])
    print("  默认止损方案:", en["default_stop_policy"])
    pos = live_execution_positions()
    print("  持仓 %d 条 · 孤儿监控 %d 条 · %s" % (pos["n"], pos["orphan_n"], pos.get("note") or "正常"))
    print("\n自测 PASS ✅（全部 JSON 可序列化，无 NaN）")
