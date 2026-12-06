# -*- coding: utf-8 -*-
"""
execution/write_api.py — 执行层写操作接口（POST）

⚠️ 这是执行层**唯一**能改变交易状态的入口。设计原则：**fail-closed（默认拒绝）**。

三道闸门（缺一不可）：
  1. **二次确认**：请求体必须带 `confirm`。配置了 `live_confirm_token` 时须完全匹配；
     未配置时须为字面量 `"confirm"`（防误触）。
  2. **执行层开关**：下单/撤单类写操作额外要求 `config/execution.yaml` 的
     `enabled: true`。**默认是 false** —— 没显式打开之前，本接口一律拒绝。
  3. **审计**：每一次尝试（含被拒绝的）都写入 `exec_events`，可回溯。

安全旁路：`dry_run: true` **任何情况下都允许**，只做校验与回显，
不碰券商、不写订单、不下单。用它来确认"我会发什么单出去"。

止损类写操作（register/disarm/enable）不要求 `enabled`（不产生委托），
但仍要求 `confirm` —— 其中 disarm 会**降低保护**，属于高风险操作。

已知取舍：手工单**不走派单队列**（服务进程内直连券商），
因此队列的节流与撤单优先保护对手工单不生效。
手工单本身是低频人工动作，可接受；批量自动单必须走 PlanExecutor + DispatchQueue。
"""
import logging
from typing import Any, Dict, Optional, Tuple

from . import codes
from .broker_base import BrokerError
from .config import load_execution_config, load_risk_config
from .order_types import (SCHEMA_VERSION, OrderSide, OrderStatus, PlanOrder,
                          PriceType, TradePlan)
from .plan_executor import PlanExecutor, new_client_order_id
from .stop_daemon import StopDaemon
from .store import ExecutionStore, now_iso

import sys
# ★2026-09-25：本机控制台默认 GBK，直接 print emoji 会 UnicodeEncodeError（退出码 1）
#   → 统一强制 UTF-8（惯例同 scripts/install_tasks.py:26-30）；不删 emoji（它们写入 JSON/前端可见文案）。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

logger = logging.getLogger(__name__)

#: 未配置 live_confirm_token 时要求的字面确认值
CONFIRM_LITERAL = "confirm"

#: 终态集合（不可撤）
_TERMINAL = {s.value for s in (OrderStatus.FILLED, OrderStatus.CANCELLED,
                               OrderStatus.PARTIAL_CANCELLED, OrderStatus.REJECTED,
                               OrderStatus.EXPIRED)}


def _envelope(**kw) -> dict:
    out = {"ok": True, "schema_version": SCHEMA_VERSION, "ts": now_iso()}
    out.update(kw)
    return out


def _fail(msg: str, code: int = 400, **kw) -> Tuple[dict, int]:
    out = {"ok": False, "schema_version": SCHEMA_VERSION, "ts": now_iso(),
           "error": str(msg)}
    out.update(kw)
    return out, code


def _confirm_ok(cfg, body: Dict[str, Any]) -> Tuple[bool, str]:
    """二次确认校验。"""
    token = str(cfg.live_confirm_token or "").strip()
    got = str((body or {}).get("confirm") or "").strip()
    if token:
        if got == token:
            return True, ""
        return False, "二次确认口令不正确（需匹配 config/execution.yaml 的 live_confirm_token）"
    if got.lower() == CONFIRM_LITERAL:
        return True, ""
    return False, '缺少二次确认：请在请求体带 "confirm": "%s"' % CONFIRM_LITERAL


def _enabled_gate(cfg) -> Tuple[bool, str]:
    if bool(cfg.enabled):
        return True, ""
    return False, ("执行层未开启：config/execution.yaml 的 enabled 为 false，"
                   "下单/撤单一律拒绝。确认要下单请显式改为 true 后重启服务。")


def _make_executor(cfg, store: ExecutionStore):
    """构造执行器（含券商 + 止损守护）。仅在真正写操作时调用。"""
    from .paper_broker import PaperBroker

    broker_name = str(cfg.broker or "paper").lower()
    if broker_name != "paper":
        raise BrokerError("券商适配器 %r 尚未实现（当前仅支持 paper）" % broker_name)
    broker = PaperBroker(cfg, store=store)
    sd = StopDaemon(cfg, store, broker.last_price_with_date,
                    lambda code, qty, reason: _broker_sell(broker, code, qty, reason),
                    load_risk_config())
    ex = PlanExecutor(cfg, store, broker, dispatch=None, stop_daemon=sd)
    return broker, ex, sd


def _broker_sell(broker, code: str, qty: int, reason: str) -> dict:
    """止损卖出适配：把 BrokerOrder 转成 StopDaemon 需要的 {ok,message,order_id}。"""
    from .order_types import OrderRequest
    try:
        bo = broker.place_order(OrderRequest(
            client_order_id=new_client_order_id("stop"),
            code=code, side=OrderSide.SELL.value, qty=int(qty),
            price_type=PriceType.MARKET.value, reason=reason))
        return {"ok": bo.status == OrderStatus.FILLED.value,
                "message": bo.message, "order_id": bo.broker_order_id}
    except BrokerError as exc:
        return {"ok": False, "message": str(exc)}


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------
def _validate_order(body: Dict[str, Any]) -> Tuple[Optional[dict], str]:
    code = str(body.get("code") or "").strip()
    if not codes.is_valid(code):
        return None, "非法股票代码: %r" % code
    side = str(body.get("side") or "").strip().lower()
    if side not in ("buy", "sell"):
        return None, "side 必须为 buy 或 sell"
    try:
        qty = int(body.get("qty") or 0)
    except (TypeError, ValueError):
        return None, "qty 必须为整数"
    if qty <= 0:
        return None, "qty 必须为正"
    if side == "buy" and qty % 100 != 0:
        return None, "A 股买入数量须为 100 的整数倍，实际 %d" % qty
    try:
        pt = int(body.get("price_type", PriceType.MARKET.value))
    except (TypeError, ValueError):
        return None, "price_type 必须为整数"
    if pt not in [p.value for p in PriceType]:
        return None, "price_type 非法: %r（0=限价 1=市价 2=涨停 3=跌停）" % pt
    price = body.get("price")
    if pt == PriceType.LIMIT.value and not price:
        return None, "限价单必须提供 price"
    norm = {
        "code": codes.normalize(code),
        "side": side,
        "qty": qty,
        "price_type": pt,
        "price": float(price) if price not in (None, "") else None,
        "otype": str(body.get("otype") or "").strip(),
        "pivot_price": (float(body["pivot_price"])
                        if body.get("pivot_price") not in (None, "") else None),
        "entry_date": str(body.get("entry_date") or "").strip()[:10],
        "reason": str(body.get("reason") or "手工下单").strip()[:200],
    }
    return norm, ""


# ---------------------------------------------------------------------------
# 端点
# ---------------------------------------------------------------------------
def execution_order(body: Dict[str, Any]) -> Tuple[dict, int]:
    """手工下单。POST /api/execution/order"""
    cfg = load_execution_config()
    store = ExecutionStore()
    body = body or {}
    dry = bool(body.get("dry_run"))

    norm, err = _validate_order(body)
    if err:
        store.log_event("manual_order_invalid", err)
        return _fail(err)

    if dry:
        return _envelope(dry_run=True, would_send=norm,
                         note="dry_run：仅校验与回显，未联系券商、未写订单"), 200

    ok, msg = _confirm_ok(cfg, body)
    if not ok:
        store.log_event("manual_order_rejected", msg)
        return _fail(msg, 403)
    ok, msg = _enabled_gate(cfg)
    if not ok:
        store.log_event("manual_order_blocked", msg)
        return _fail(msg, 403, hint='确认后把 config/execution.yaml 的 enabled 改为 true，'
                                    '或用 dry_run=true 预览')

    plan_id = "manual-%s" % new_client_order_id("p")
    plan = TradePlan(plan_id=plan_id, account=str(cfg.account or "default"),
                     source="manual", otype=norm["otype"], orders=[
                         PlanOrder(code=norm["code"], side=norm["side"], qty=norm["qty"],
                                   price_type=norm["price_type"], price=norm["price"],
                                   reason=norm["reason"],
                                   pivot_price=norm["pivot_price"])])
    try:
        broker, ex, sd = _make_executor(cfg, store)
        report = ex.execute_plan(plan, wait=True, timeout=30.0)
    except BrokerError as exc:
        store.log_event("manual_order_error", str(exc))
        return _fail("券商交互失败: %s" % exc, 502)
    except Exception as exc:
        logger.exception("手工下单异常")
        store.log_event("manual_order_error", "%s: %s" % (type(exc).__name__, exc))
        return _fail("下单失败: %s" % exc, 500)

    store.log_event("manual_order", "plan=%s status=%s" % (plan_id, report.get("status")))
    return _envelope(plan_id=plan_id, status=report.get("status"),
                     orders=report.get("orders"), broker=cfg.broker), 200


def execution_cancel(body: Dict[str, Any]) -> Tuple[dict, int]:
    """手工撤单。POST /api/execution/cancel"""
    cfg = load_execution_config()
    store = ExecutionStore()
    body = body or {}
    dry = bool(body.get("dry_run"))

    cid = str(body.get("client_order_id") or "").strip()
    if not cid:
        return _fail("需要 client_order_id")
    rec = store.get_order(cid)
    if not rec:
        return _fail("未找到订单: %s" % cid, 404)
    status = str(rec.get("status") or "")
    if status in _TERMINAL:
        return _fail("订单已处于终态（%s），不可撤" % status, 409)

    if dry:
        return _envelope(dry_run=True, order=rec,
                         note="dry_run：仅回显，未提交撤单"), 200

    ok, msg = _confirm_ok(cfg, body)
    if not ok:
        store.log_event("manual_cancel_rejected", msg, client_order_id=cid)
        return _fail(msg, 403)
    ok, msg = _enabled_gate(cfg)
    if not ok:
        store.log_event("manual_cancel_blocked", msg, client_order_id=cid)
        return _fail(msg, 403)

    try:
        broker, ex, _sd = _make_executor(cfg, store)
        ex.handle_cancel("cancel", {"client_order_id": cid,
                                    "broker_order_id": rec.get("broker_order_id") or ""})
    except BrokerError as exc:
        store.log_event("manual_cancel_error", str(exc), client_order_id=cid)
        return _fail("撤单失败: %s" % exc, 502)
    except Exception as exc:
        logger.exception("手工撤单异常")
        return _fail("撤单失败: %s" % exc, 500)

    after = store.get_order(cid) or {}
    return _envelope(client_order_id=cid, status=after.get("status"),
                     cancel_attempts=after.get("cancel_attempts"),
                     note="撤单请求已提交；最终状态以对账/回调为准"), 200


def execution_stop_register(body: Dict[str, Any]) -> Tuple[dict, int]:
    """手工注册/更新止损监控。POST /api/execution/stop_register

    不产生委托，故不要求 enabled；但仍需 confirm。
    """
    cfg = load_execution_config()
    store = ExecutionStore()
    body = body or {}
    dry = bool(body.get("dry_run"))

    try:
        code = codes.normalize(str(body.get("code") or ""))
    except codes.CodeFormatError as exc:
        return _fail("非法股票代码: %s (%s)" % (body.get("code"), exc))
    try:
        entry = float(body.get("entry_price") or 0.0)
    except (TypeError, ValueError):
        entry = 0.0
    try:
        qty = int(body.get("qty") or 0)
    except (TypeError, ValueError):
        qty = 0
    if entry <= 0:
        return _fail("entry_price 必须为正（否则所有百分比规则都会失效）")
    if qty <= 0:
        return _fail("qty 必须为正")

    payload = {"code": code, "entry_price": entry, "qty": qty,
               "otype": str(body.get("otype") or "").strip(),
               "pivot_price": (float(body["pivot_price"])
                               if body.get("pivot_price") not in (None, "") else None),
               "entry_date": str(body.get("entry_date") or "").strip()[:10],
               "plan_id": "manual-stop"}
    if dry:
        return _envelope(dry_run=True, would_register=payload), 200

    ok, msg = _confirm_ok(cfg, body)
    if not ok:
        store.log_event("stop_register_rejected", msg, client_order_id="")
        return _fail(msg, 403)

    from .features import PriceHistory
    ph = PriceHistory(adjust=str(cfg.dget("features", "price_adjust", "none") or "none"))
    sd = StopDaemon(cfg, store, ph.last_close_with_date, lambda *a: {"ok": False},
                    load_risk_config(), features=ph)
    r = sd.register(code, entry, qty, otype=payload["otype"] or "",
                    pivot_price=payload["pivot_price"],
                    entry_date=payload["entry_date"], plan_id="manual-stop")
    if not r.get("ok"):
        return _fail(r.get("msg") or "注册失败", 400)
    return _envelope(**r), 200


def execution_stop_disarm(body: Dict[str, Any]) -> Tuple[dict, int]:
    """手工解除止损监控（**降低保护**，高风险）。POST /api/execution/stop_disarm

    校验顺序刻意是「dry_run → 二次确认 → 存在性」：
    **授权必须先于存在性披露**，否则未授权请求可用 404/400 探测出
    某个标的是否挂了止损监控。
    """
    cfg = load_execution_config()
    store = ExecutionStore()
    body = body or {}
    dry = bool(body.get("dry_run"))
    try:
        code = codes.normalize(str(body.get("code") or ""))
    except codes.CodeFormatError as exc:
        return _fail("非法股票代码: %s" % exc)

    if dry:
        return _envelope(dry_run=True, would_disarm=code), 200

    ok, msg = _confirm_ok(cfg, body)
    if not ok:
        store.log_event("stop_disarm_rejected", msg)
        return _fail(msg, 403)

    if not store.get_stop(code):
        return _fail("未找到该标的的止损监控: %s" % code, 404)

    store.set_stop_enabled(code, False, state="manually_disarmed")
    store.log_event("stop_disarm", "手工解除止损监控（该标的已无自动保护）")
    store.raise_alert("warning", "stop_disarmed",
                      "%s 的止损监控已被**手工解除**，该标的当前无自动保护" % code, code=code)
    return _envelope(code=code, enabled=False, state="manually_disarmed"), 200


def execution_stop_enable(body: Dict[str, Any]) -> Tuple[dict, int]:
    """手工恢复止损监控。POST /api/execution/stop_enable（同样先授权后存在性）"""
    cfg = load_execution_config()
    store = ExecutionStore()
    body = body or {}
    dry = bool(body.get("dry_run"))
    try:
        code = codes.normalize(str(body.get("code") or ""))
    except codes.CodeFormatError as exc:
        return _fail("非法股票代码: %s" % exc)
    if dry:
        return _envelope(dry_run=True, would_enable=code), 200
    ok, msg = _confirm_ok(cfg, body)
    if not ok:
        return _fail(msg, 403)
    if not store.get_stop(code):
        return _fail("未找到该标的的止损监控: %s" % code, 404)
    store.set_stop_enabled(code, True, state="watching")
    store.resolve_alerts(code, "stop_disarmed")
    store.log_event("stop_enable", "手工恢复止损监控")
    return _envelope(code=code, enabled=True, state="watching"), 200


#: 路由表：path -> handler（供 deck_server 注册）
ROUTES = {
    "/api/execution/order": execution_order,
    "/api/execution/cancel": execution_cancel,
    "/api/execution/stop_register": execution_stop_register,
    "/api/execution/stop_disarm": execution_stop_disarm,
    "/api/execution/stop_enable": execution_stop_enable,
}


if __name__ == "__main__":
    import json
    import os
    import sys
    import tempfile

    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")

    # 自测必须用临时状态库：本模块的写操作会写 exec_events 审计事件，
    # 用默认路径会污染生产 data/cache/execution.db（上一轮就是这么踩的）。
    _tmp_db = os.path.join(tempfile.gettempdir(), "write_api_selftest.db")
    for _s in ("", "-wal", "-shm"):
        if os.path.exists(_tmp_db + _s):
            os.remove(_tmp_db + _s)
    _RealStore = ExecutionStore
    ExecutionStore = lambda *a, **k: _RealStore(_tmp_db)

    # 所有用例都用**显式注入的配置**，绝不读磁盘上的 enabled ——
    # 否则一旦真实配置被打开，这些"断言必须被拒绝"的用例就会变成真实下单测试
    # （本轮就这么踩到过：enabled 改成 true 后，第 3 项真的发起了下单）。
    _tmp_paper = os.path.join(tempfile.gettempdir(), "write_api_selftest_paper.db")
    for _s in ("", "-wal", "-shm"):
        if os.path.exists(_tmp_paper + _s):
            os.remove(_tmp_paper + _s)
    _RealCfg = load_execution_config

    def _cfg(enabled: bool):
        c = _RealCfg()
        c.enabled = bool(enabled)
        c.paper = dict(c.paper)
        c.paper["db_path"] = _tmp_paper          # 即使走到下单也不会碰生产账本
        return c

    load_execution_config = lambda: _cfg(False)   # 本节全部场景：执行层关闭

    print("=== 写操作 fail-closed 自测（沙箱状态库 + 显式配置）===")
    # 1) dry_run 永远可用（不碰券商）
    d, c = execution_order({"code": "600519", "side": "buy", "qty": 200, "dry_run": True})
    print("  dry_run        :", c, d.get("ok"), d.get("would_send"))
    assert d["ok"] and d["would_send"]["code"] == "600519.SH"

    # 2) 无 confirm 必须拒绝
    d, c = execution_order({"code": "600519", "side": "buy", "qty": 200})
    print("  无 confirm     :", c, d.get("error"))
    assert c == 403 and not d["ok"]

    # 3) 有 confirm 但 enabled=false 必须拒绝（注入的关闭配置）
    d, c = execution_order({"code": "600519", "side": "buy", "qty": 200,
                            "confirm": "confirm"})
    print("  enabled=false  :", c, str(d.get("error"))[:52])
    assert c == 403 and not d["ok"], "enabled=false 时必须拒绝，实际=%s" % d

    # 4) 校验：一手整数倍
    d, c = execution_order({"code": "600519", "side": "buy", "qty": 150, "dry_run": True})
    print("  非一手整数倍   :", c, d.get("error"))
    assert not d["ok"]

    # 5) 止损解除需要 confirm（高风险）
    d, c = execution_stop_disarm({"code": "600519.SH"})
    print("  解除止损无确认 :", c, d.get("error"))
    assert c == 403

    # 6) 未找到监控
    d, c = execution_stop_disarm({"code": "600519.SH", "confirm": "confirm"})
    print("  解除不存在的   :", c, d.get("error"))
    assert c == 404

    # 全部响应必须可序列化
    for fn, b in ((execution_order, {}), (execution_cancel, {}),
                  (execution_stop_register, {}), (execution_stop_disarm, {}),
                  (execution_stop_enable, {})):
        d, _c = fn(b)
        json.dumps(d, ensure_ascii=False, allow_nan=False)
    print("\n  全部响应 JSON 可序列化: PASS")
    print("\n自测 PASS ✅（fail-closed 行为符合预期）")
    for _f in (_tmp_db, _tmp_paper):
        for _s in ("", "-wal", "-shm"):
            if os.path.exists(_f + _s):
                os.remove(_f + _s)
