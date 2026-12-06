# -*- coding: utf-8 -*-
"""
execution/plan_executor.py — 调仓计划执行器

职责：把一份「计划」（含若干卖单/买单）安全地送进券商，并回报结果。

关键设计：
1. **持久化幂等（修正 C5）**：计划 id 写入 SQLite，进程重启后依然识别重复。
   原实现用内存 set 记录已执行计划，注释称"重启后可从日志恢复"但并无恢复逻辑，
   重启后同一计划会被重复执行——买入重复下单是真实亏损风险。
2. **先卖后买**：卖单整批执行完才提交买单（卖出回款用于买入）。
3. **经派单队列提交**：不直接调用券商，避免突发下单打满柜台（沿用队列的节流保护）。
4. **买入校验一手整数倍**；卖出允许零股（清仓场景）。
5. 成交后自动注册止损监控（把执行层与止损守护串起来）。

线程模型：买单/卖单由派单通道的单线程串行执行；
execute_plan 通过 Event 等待本计划的订单跑完，可选 wait=False 异步返回。
"""
import logging
import threading
import time
import uuid
from typing import Dict, List, Optional

from . import codes
from .broker_base import BrokerError
from .store import ExecutionStore
from .order_types import (BrokerOrder, OrderRequest, OrderSide, OrderStatus, PlanOrder,
                          PriceType, TradePlan, now_iso)

import sys
# ★2026-09-25：本机控制台默认 GBK，直接 print emoji 会 UnicodeEncodeError（退出码 1）
#   → 统一强制 UTF-8（惯例同 scripts/install_tasks.py:26-30）；不删 emoji（它们写入 JSON/前端可见文案）。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

logger = logging.getLogger(__name__)

LOT = 100


def new_client_order_id(prefix: str = "qm") -> str:
    """生成全局唯一的 client_order_id。"""
    return "%s-%s" % (prefix, uuid.uuid4().hex[:16])


class PlanExecutor:
    """计划执行器。

    参数：
      cfg     : ExecutionConfig
      store   : ExecutionStore
      broker  : BrokerAdapter
      dispatch: DispatchQueue（可为 None，则退化为同步直连券商）
      stop_daemon : StopDaemon（可选，成交后自动注册止损监控）
    """

    def __init__(self, cfg, store: ExecutionStore, broker,
                 dispatch=None, stop_daemon=None):
        self.cfg = cfg
        self.store = store
        self.broker = broker
        self.dispatch = dispatch
        self.stop_daemon = stop_daemon

        self._results: Dict[str, dict] = {}
        self._events: Dict[str, threading.Event] = {}
        self._requests: Dict[str, dict] = {}      # cid -> 下单意图，用于结果兜底
        self._lock = threading.RLock()
        self.allow_live = bool(cfg.enabled)
        self.confirm_token = str(cfg.live_confirm_token or "")

    # ---------- 派单通道处理器（由 DispatchQueue 调用） ----------
    def handle_order(self, kind: str, payload: dict) -> None:
        """执行一笔下单（在派单通道的工作线程里跑）。"""
        cid = str(payload.get("client_order_id") or "")
        try:
            req = OrderRequest(**payload) if not isinstance(payload, OrderRequest) else payload
        except TypeError as exc:
            self._finish(cid, {"ok": False, "status": OrderStatus.REJECTED.value,
                               "message": "订单字段非法: %s" % exc})
            return

        try:
            res: BrokerOrder = self.broker.place_order(req)
            status = str(res.status)
            self.store.upsert_order({
                "client_order_id": req.client_order_id, "plan_id": req.plan_id,
                "code": res.code or req.code, "side": req.side, "qty": req.qty,
                "price_type": req.price_type, "price": req.price,
                "status": status, "filled_qty": res.filled_qty,
                "filled_price": res.filled_price,
                "broker_order_id": res.broker_order_id, "last_error": None,
                "execution_meta": res.raw,
            })
            self.store.log_event("order_result",
                                 "%s %s -> %s" % (req.side, req.code, status),
                                 client_order_id=req.client_order_id, plan_id=req.plan_id)

            # 买单成交 -> 自动挂止损监控（带机会类型与突破点，用差异化止损方案）
            if (status == OrderStatus.FILLED.value and req.side == OrderSide.BUY.value
                    and self.stop_daemon is not None and res.filled_price > 0):
                try:
                    self.stop_daemon.register(
                        res.code or req.code, res.filled_price, res.filled_qty,
                        plan_id=req.plan_id,
                        otype=getattr(req, "otype", "") or "",
                        pivot_price=getattr(req, "pivot_price", None))
                except Exception:
                    logger.exception("成交后注册止损监控失败: %s", req.code)

            self._finish(cid, {"ok": status == OrderStatus.FILLED.value,
                               "status": status, "message": res.message,
                               "code": res.code or req.code, "side": req.side,
                               "qty": req.qty, "filled_qty": res.filled_qty,
                               "filled_price": res.filled_price,
                               "broker_order_id": res.broker_order_id,
                               "client_order_id": req.client_order_id})
        except BrokerError as exc:
            self.store.upsert_order({"client_order_id": cid, "status": OrderStatus.REJECTED.value,
                                     "last_error": str(exc)})
            self.store.log_event("order_error", str(exc), client_order_id=cid)
            # 注意：所有分支的结果字典**形状必须一致**（code/side/qty 齐备），
            # 否则调用方按固定字段取用会 KeyError。
            self._finish(cid, {"ok": False, "status": OrderStatus.REJECTED.value,
                               "message": str(exc), "client_order_id": cid,
                               "code": req.code, "side": req.side, "qty": req.qty,
                               "filled_qty": 0, "filled_price": 0.0,
                               "broker_order_id": ""})
        except Exception as exc:
            logger.exception("下单异常 cid=%s", cid)
            self.store.upsert_order({"client_order_id": cid,
                                     "status": OrderStatus.REJECTED.value,
                                     "last_error": "%s: %s" % (type(exc).__name__, exc)})
            self._finish(cid, {"ok": False, "status": OrderStatus.REJECTED.value,
                               "message": "异常: %s" % exc, "client_order_id": cid,
                               "code": req.code, "side": req.side, "qty": req.qty,
                               "filled_qty": 0, "filled_price": 0.0,
                               "broker_order_id": ""})

    def handle_cancel(self, kind: str, payload: dict) -> None:
        """执行一笔撤单（独立通道，不被下单饿死）。"""
        cid = str(payload.get("client_order_id") or "")
        rec = self.store.get_order(cid) if cid else None
        if not rec:
            self.store.log_event("cancel_unknown", "未知订单", client_order_id=cid)
            return
        broker_oid = str(rec.get("broker_order_id") or payload.get("broker_order_id") or "")
        try:
            res = self.broker.cancel_order(broker_oid, code=str(rec.get("code") or ""))
        except Exception as exc:
            n = self.store.bump_cancel_attempts(cid, str(exc))
            self.store.log_event("cancel_error", "attempt=%d %s" % (n, exc), client_order_id=cid)
            return
        attempts = self.store.bump_cancel_attempts(cid, "" if res.accepted else res.message)
        if res.accepted:
            # 受理不等于已撤：状态转 CANCELLING，终态以对账为准
            self.store.upsert_order({"client_order_id": cid,
                                     "status": OrderStatus.CANCELLING.value})
        self.store.log_event("cancel_result",
                             "accepted=%s attempts=%d %s" % (res.accepted, attempts, res.message),
                             client_order_id=cid)

    # ---------- 等待机制 ----------
    def _finish(self, cid: str, result: dict) -> None:
        with self._lock:
            self._results[cid] = result
            ev = self._events.get(cid)
        if ev is not None:
            ev.set()

    def _wait_for(self, cids: List[str], timeout: float) -> None:
        deadline = time.monotonic() + max(0.0, timeout)
        for cid in cids:
            with self._lock:
                ev = self._events.get(cid)
            if ev is None:
                continue
            ev.wait(max(0.0, deadline - time.monotonic()))

    # ---------- 计划执行 ----------
    def _validate(self, plan: TradePlan) -> Optional[str]:
        if not plan.plan_id:
            return "计划缺少 plan_id"
        if not plan.orders:
            return "计划为空"
        for o in plan.orders:
            if not codes.is_valid(o.code):
                return "非法代码: %r" % (o.code,)
            side = str(o.side).lower()
            if side not in ("buy", "sell"):
                return "非法方向: %r" % (o.side,)
            if int(o.qty or 0) <= 0:
                return "%s 数量非法: %r" % (o.code, o.qty)
            if side == "buy" and int(o.qty) % LOT != 0:
                return "%s 买入数量须为 %d 的整数倍，实际 %d" % (o.code, LOT, int(o.qty))
            if o.price_type not in [p.value for p in PriceType]:
                return "%s 非法价格类型: %r" % (o.code, o.price_type)
        return None

    def execute_plan(self, plan: TradePlan, wait: bool = True,
                     timeout: float = 60.0) -> dict:
        """执行计划。

        返回 {"plan_id","status","orders":[...]} 
        status: executed / partial / rejected / duplicate / invalid
        """
        problem = self._validate(plan)
        if problem:
            self.store.log_event("plan_invalid", problem)
            return {"plan_id": plan.plan_id, "status": "invalid",
                    "message": problem, "orders": []}

        # 持久化幂等：重复计划直接拒绝（重启后依然生效，修正 C5）
        if not self.store.register_plan(plan.plan_id, account=plan.account,
                                        source=plan.source, n_orders=len(plan.orders)):
            self.store.log_event("plan_duplicate", "计划已执行过", plan_id=plan.plan_id)
            return {"plan_id": plan.plan_id, "status": "duplicate",
                    "message": "计划已执行过（持久化幂等，重启后仍生效）", "orders": []}

        if not self.broker.is_ready():
            self.store.finish_plan(plan.plan_id, "broker_not_ready")
            return {"plan_id": plan.plan_id, "status": "rejected",
                    "message": "券商连接不可用", "orders": []}

        sells = [o for o in plan.orders if str(o.side).lower() == "sell"]
        buys = [o for o in plan.orders if str(o.side).lower() == "buy"]

        report_orders: List[dict] = []
        # 先卖后买
        for batch in (sells, buys):
            if not batch:
                continue
            cids = self._submit_batch(batch, plan)
            if wait:
                self._wait_for(cids, timeout=max(1.0, timeout / 2.0))
            for cid in cids:
                with self._lock:
                    r = self._results.get(cid)
                if r is None:
                    # 兜底：结果形状与正常分支保持一致
                    base = self._requests.get(cid, {})
                    r = {"ok": False, "status": OrderStatus.SUBMITTED.value,
                         "message": "等待超时，订单仍在通道中", "client_order_id": cid,
                         "code": base.get("code", ""), "side": base.get("side", ""),
                         "qty": base.get("qty", 0), "filled_qty": 0,
                         "filled_price": 0.0, "broker_order_id": ""}
                report_orders.append(r)

        statuses = [str(o.get("status") or "") for o in report_orders]
        if all(s == OrderStatus.FILLED.value for s in statuses) and statuses:
            overall = "executed"
        elif any(s == OrderStatus.REJECTED.value for s in statuses):
            overall = "partial" if any(s == OrderStatus.FILLED.value for s in statuses) else "rejected"
        elif statuses:
            overall = "submitted"
        else:
            overall = "rejected"

        report = {"plan_id": plan.plan_id, "status": overall,
                  "orders": report_orders, "executed_at": now_iso()}
        self.store.finish_plan(plan.plan_id, overall, report)
        self.store.log_event("plan_done", "status=%s orders=%d" % (overall, len(report_orders)),
                             plan_id=plan.plan_id)
        return report

    def _submit_batch(self, batch: List[PlanOrder], plan: TradePlan) -> List[str]:
        """把一批订单投进派单通道，返回 client_order_id 列表。"""
        cids: List[str] = []
        for o in batch:
            cid = new_client_order_id("plan")
            cids.append(cid)
            with self._lock:
                self._events[cid] = threading.Event()
                self._results.pop(cid, None)

            req = OrderRequest(
                client_order_id=cid, code=codes.normalize(o.code),
                side=str(o.side).lower(), qty=int(o.qty),
                price_type=int(o.price_type), price=o.price,
                reason=o.reason or plan.source or "", plan_id=plan.plan_id,
                otype=plan.otype or "", pivot_price=o.pivot_price)
            with self._lock:
                self._requests[cid] = req.to_dict()

            self.store.upsert_order({
                "client_order_id": cid, "plan_id": plan.plan_id, "code": req.code,
                "side": req.side, "qty": req.qty, "price_type": req.price_type,
                "price": req.price, "status": OrderStatus.PENDING.value})

            if self.dispatch is not None:
                accepted = self.dispatch.submit_order(req.to_dict())
                if not accepted:
                    # 队列满：显式回写 REJECTED，不静默丢弃
                    msg = "派单队列已满，订单被拒绝"
                    self.store.upsert_order({"client_order_id": cid,
                                             "status": OrderStatus.REJECTED.value,
                                             "last_error": msg})
                    self._finish(cid, {"ok": False, "status": OrderStatus.REJECTED.value,
                                       "message": msg, "client_order_id": cid})
            else:
                # 无队列：同步直连（仅测试/低吞吐场景）
                self.handle_order("order", req.to_dict())
        return cids

    # ---------- 对账与超时撤单 ----------
    def reconcile_once(self) -> List[dict]:
        """与券商对账：刷新开放订单状态；超时未终结的发起撤单。"""
        open_statuses = [OrderStatus.SUBMITTED.value, OrderStatus.PARTIAL_FILL.value,
                         OrderStatus.CANCELLING.value, OrderStatus.CANCEL_FAILED.value]
        rows = self.store.list_orders_in_statuses(open_statuses, limit=500)
        if not rows:
            return []

        # 券商侧当日委托（paper 返回空表）
        try:
            broker_orders = {o.broker_order_id: o for o in self.broker.query_orders()}
        except Exception:
            broker_orders = {}

        max_cancel = int(self.cfg.dget("order_lifecycle", "max_cancel_attempts", 5) or 5)
        cancel_after = int(self.cfg.dget("order_lifecycle",
                                        "pending_cancel_after_seconds", 60) or 60)
        actions: List[dict] = []
        now = time.time()

        for rec in rows:
            cid = rec["client_order_id"]
            oid = str(rec.get("broker_order_id") or "")

            if oid and oid in broker_orders:
                bo = broker_orders[oid]
                st = str(bo.status)
                if st != rec.get("status"):
                    cur = str(rec.get("status") or "")
                    # 终态不可回退
                    if cur not in [s.value for s in
                                   (OrderStatus.FILLED, OrderStatus.CANCELLED,
                                    OrderStatus.PARTIAL_CANCELLED, OrderStatus.REJECTED,
                                    OrderStatus.EXPIRED)]:
                        self.store.upsert_order({"client_order_id": cid, "status": st,
                                                 "filled_qty": bo.filled_qty,
                                                 "filled_price": bo.filled_price})
                        actions.append({"client_order_id": cid, "action": "status",
                                        "from": cur, "to": st})
                continue

            # 超时未终结 -> 撤单
            try:
                from datetime import datetime
                created = datetime.strptime(str(rec.get("created_at"))[:19], "%Y-%m-%dT%H:%M:%S")
                age = (datetime.now() - created).total_seconds()
            except Exception:
                continue
            if age < cancel_after:
                continue
            attempts = int(rec.get("cancel_attempts") or 0)
            if attempts >= max_cancel:
                if rec.get("status") != OrderStatus.CANCEL_FAILED.value:
                    self.store.upsert_order({"client_order_id": cid,
                                             "status": OrderStatus.CANCEL_FAILED.value,
                                             "last_error": "撤单尝试已达上限"})
                    self.store.raise_alert(
                        "error", "cancel_exhausted",
                        "订单 %s 撤单尝试达上限(%d)，需人工处理" % (cid, attempts), code=rec.get("code"))
                    actions.append({"client_order_id": cid, "action": "cancel_exhausted"})
                continue

            if self.dispatch is not None:
                ok = self.dispatch.submit_cancel({"client_order_id": cid,
                                                  "broker_order_id": oid})
                actions.append({"client_order_id": cid, "action": "cancel_submitted",
                                "accepted": ok, "age": int(age)})
            else:
                self.handle_cancel("cancel", {"client_order_id": cid})
                actions.append({"client_order_id": cid, "action": "cancel_sync",
                                "age": int(age)})
        return actions


if __name__ == "__main__":
    import os
    import sys
    import tempfile

    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from execution.config import load_execution_config
    from execution.paper_broker import DictPriceProvider, PaperBroker
    from execution.store import ExecutionStore
    from execution.order_types import PlanOrder

    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    cfg = load_execution_config()

    tmp = os.path.join(tempfile.gettempdir(), "plan_exec_test.db")
    acc_db = os.path.join(tempfile.gettempdir(), "plan_exec_acc.db")
    for _f in (tmp, acc_db):
        if os.path.exists(_f):
            os.remove(_f)
    store = ExecutionStore(tmp)
    prov = DictPriceProvider({"600519.SH": 1300.0, "000001.SZ": 11.0})
    # 必须传 acc_db_path：否则构造时就会往生产 data/cache/paper.db 建表并插入账户行
    broker = PaperBroker(cfg, store=store, provider=prov, acc_db_path=acc_db)
    assert str(broker.acc.db_path) == acc_db, "自测必须使用临时账本，不得写生产库"

    ex = PlanExecutor(cfg, store, broker, dispatch=None, stop_daemon=None)

    print("=== 计划执行器自测 ===")
    plan = TradePlan(plan_id="P-1", source="selftest", orders=[
        PlanOrder(code="600519.SH", side="buy", qty=200, price_type=PriceType.MARKET.value),
    ])
    r1 = ex.execute_plan(plan)
    print("首次执行 :", r1["status"], [o["status"] for o in r1["orders"]])
    assert r1["status"] == "executed", r1

    # C5：重复计划必须被持久化幂等拦住
    r2 = ex.execute_plan(plan)
    assert r2["status"] == "duplicate", "重复计划未被拦截: %s" % r2
    print("重复计划 :", r2["status"], "（修正 C5）")

    # 模拟"进程重启"：新 store + 新 executor，同一 plan 仍须识别为重复
    store2 = ExecutionStore(tmp)
    ex2 = PlanExecutor(cfg, store2, broker, dispatch=None)
    r3 = ex2.execute_plan(plan)
    assert r3["status"] == "duplicate", "重启后幂等失效（C5 未修正）"
    print("重启后幂等: ", r3["status"], "（C5 的核心验证）")

    # 一手整数倍校验
    bad = TradePlan(plan_id="P-2", orders=[
        PlanOrder(code="600519.SH", side="buy", qty=150, price_type=PriceType.MARKET.value)])
    r4 = ex2.execute_plan(bad)
    assert r4["status"] == "invalid", r4
    print("一手整数倍:", r4["status"], "|", r4["message"])

    # 先卖后买顺序
    sell_first = TradePlan(plan_id="P-3", orders=[
        PlanOrder(code="600519.SH", side="sell", qty=100, price_type=PriceType.MARKET.value),
        PlanOrder(code="000001.SZ", side="buy", qty=100, price_type=PriceType.MARKET.value)])
    r5 = ex2.execute_plan(sell_first)
    print("先卖后买 :", r5["status"], [(o["side"], o["status"]) for o in r5["orders"]])

    print("\n统计:", store2.stats())
    print("\n自测 PASS ✅")
    for f in (tmp, acc_db):
        if os.path.exists(f):
            os.remove(f)
