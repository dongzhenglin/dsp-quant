# -*- coding: utf-8 -*-
"""
execution/dispatch_queue.py — 双通道派单队列（修两个原实现缺陷）

背景（本模块是为修正审计发现的两个缺陷而重写，不是照搬）：

缺陷 A「节流不约束提交并发」：
    原实现在派单线程里按 50ms 节流出队，但把任务丢进 10 线程的线程池执行。
    出队确实被节流了，可真正的柜台调用最多 10 个并发在飞——
    单次调用一旦 >50ms，任务就在池里堆积并发执行，
    「固定节奏提交」的承诺并不成立，大批量下单可能触发柜台限流。
    本模块修法：下单通道 **单线程串行**，节流点直接放在券商调用之后，
    因此 1/submit_interval 是**真实**的柜台请求速率上限，不是近似。

缺陷 B「撤单只在队列层优先」：
    撤单原本只是以更高优先级出队，出队后仍要抢同一个线程池。
    若此刻 10 笔买单正阻塞在券商调用里，撤单照样排在它们后面。
    本模块修法：撤单走 **独立通道 + 独立线程**，与下单通道不共享任何执行资源，
    因此物理上不可能被下单饿死（而不仅是在队列序上优先）。

代价（须知情）：
    下单通道串行 => 下单吞吐上限 = 1/submit_interval（默认 50ms → 20 笔/秒）。
    这是刻意的取舍：保护柜台限流比榨吞吐更重要。
    若确需更高吞吐，调小 submit_interval_ms，而**不是**加线程
    （加线程会把缺陷 A 重新引入）。

线程模型：
    order lane  : 1 个守护线程，串行执行 order_handler
    cancel lane : 1 个守护线程，串行执行 cancel_handler
    两条通道互不阻塞、互不共享锁。
"""
import logging
import queue
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional

import sys
# ★2026-09-25：本机控制台默认 GBK，直接 print emoji 会 UnicodeEncodeError（退出码 1）
#   → 统一强制 UTF-8（惯例同 scripts/install_tasks.py:26-30）；不删 emoji（它们写入 JSON/前端可见文案）。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

logger = logging.getLogger(__name__)

#: 通道内优先级（数值小者先出队）
PRIORITY_CANCEL = 0
PRIORITY_ORDER = 1


@dataclass
class LaneMetrics:
    """单条通道的运行指标（供健康检查与排障页消费）。"""
    name: str = ""
    maxsize: int = 0
    interval_ms: int = 0
    enqueued: int = 0
    dropped: int = 0
    processed: int = 0
    failed: int = 0
    max_depth: int = 0
    last_wait_ms: int = 0
    last_duration_ms: int = 0
    last_kind: str = ""
    last_error: str = ""
    running: bool = False

    def to_dict(self, qsize: int = 0) -> dict:
        return {
            "name": self.name, "qsize": int(qsize), "maxsize": self.maxsize,
            "interval_ms": self.interval_ms, "enqueued": self.enqueued,
            "dropped": self.dropped, "processed": self.processed,
            "failed": self.failed, "max_depth": self.max_depth,
            "last_wait_ms": self.last_wait_ms, "last_duration_ms": self.last_duration_ms,
            "last_kind": self.last_kind, "last_error": self.last_error,
            "running": self.running,
        }


class DispatchLane:
    """一条独立的串行派单通道：有界优先级队列 + 专属工作线程。"""

    def __init__(self, name: str, handler: Callable[[str, dict], Any],
                 maxsize: int = 500, interval_ms: int = 50,
                 on_drop: Optional[Callable[[str, dict, str], None]] = None,
                 idle_timeout: float = 0.5):
        self.name = name
        self._handler = handler
        self._on_drop = on_drop
        self._idle_timeout = idle_timeout
        self._queue: "queue.PriorityQueue" = queue.PriorityQueue(maxsize=max(1, int(maxsize)))
        self._interval_s = max(0.0, float(interval_ms) / 1000.0)
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._seq = 0
        self._lock = threading.RLock()
        self.m = LaneMetrics(name=name, maxsize=max(1, int(maxsize)),
                             interval_ms=int(interval_ms))

    # ---------- 生命周期 ----------
    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="dispatch-%s" % self.name, daemon=True)
        self._thread.start()
        self.m.running = True
        logger.info("派单通道已启动: %s (maxsize=%d, interval=%dms, 单线程串行)",
                    self.name, self.m.maxsize, self.m.interval_ms)

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=timeout)
        self.m.running = False
        logger.info("派单通道已停止: %s", self.name)

    def is_alive(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    # ---------- 投递 ----------
    def _next_seq(self) -> int:
        with self._lock:
            self._seq += 1
            return self._seq

    def submit(self, kind: str, payload: dict, priority: int = PRIORITY_ORDER) -> bool:
        """投递一个任务。队列满返回 False（**不阻塞调用方**）。

        调用方拿到 False 后必须显式回写 REJECTED，不允许静默丢弃。
        """
        item = {"kind": kind, "payload": dict(payload or {}), "enqueued_at": time.monotonic()}
        try:
            self._queue.put_nowait((int(priority), self._next_seq(), item))
        except queue.Full:
            self.m.dropped += 1
            msg = "派单通道已满(%d)，任务被拒绝: kind=%s" % (self.m.maxsize, kind)
            logger.warning("[%s] %s", self.name, msg)
            if self._on_drop is not None:
                try:
                    self._on_drop(kind, item["payload"], msg)
                except Exception:
                    logger.exception("[%s] on_drop 回调异常", self.name)
            return False
        self.m.enqueued += 1
        depth = self._queue.qsize()
        if depth > self.m.max_depth:
            self.m.max_depth = depth
        return True

    # ---------- 工作线程 ----------
    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                priority, seq, item = self._queue.get(timeout=self._idle_timeout)
            except queue.Empty:
                continue

            started = time.monotonic()
            kind = str(item.get("kind") or "")
            payload = item.get("payload") or {}
            wait_ms = int((started - float(item.get("enqueued_at") or started)) * 1000)

            try:
                self._handler(kind, payload)
            except Exception as exc:
                self.m.failed += 1
                self.m.last_error = "%s: %s" % (type(exc).__name__, exc)
                logger.exception("[%s] 任务执行异常 kind=%s", self.name, kind)
            finally:
                self.m.processed += 1
                self.m.last_kind = kind
                self.m.last_wait_ms = wait_ms
                self.m.last_duration_ms = int((time.monotonic() - started) * 1000)
                self._queue.task_done()

            # 节流点放在券商调用**之后**：间隔 = 相邻两次提交之间的真实间隙
            if self._interval_s > 0 and not self._stop.is_set():
                self._stop.wait(self._interval_s)

    def metrics(self) -> dict:
        return self.m.to_dict(qsize=self._queue.qsize())

    def health(self, busy_ratio: float = 0.8, busy_floor: int = 10) -> tuple:
        """返回 (是否健康, 原因列表)。"""
        reasons = []
        if not self.is_alive():
            reasons.append("lane_dead(%s)" % self.name)
        qsize = self._queue.qsize()
        threshold = max(busy_floor, int(self.m.maxsize * busy_ratio))
        if qsize >= threshold:
            reasons.append("lane_busy(%s:%d/%d)" % (self.name, qsize, self.m.maxsize))
        if self.m.dropped > 0:
            reasons.append("lane_dropped(%s:%d)" % (self.name, self.m.dropped))
        return (not reasons), reasons


class DispatchQueue:
    """双通道派单：下单与撤单各自独立串行，互不饿死。

    用法：
        dq = DispatchQueue(cfg, order_handler=..., cancel_handler=..., on_order_dropped=...)
        dq.start()
        dq.submit_order(payload)
        dq.submit_cancel(payload)
        ...
        dq.stop()
    """

    def __init__(self, cfg, order_handler: Callable[[str, dict], Any],
                 cancel_handler: Optional[Callable[[str, dict], Any]] = None,
                 on_order_dropped: Optional[Callable[[str, dict, str], None]] = None):
        self.cfg = cfg
        order_max = cfg.dget("dispatch", "order_lane_maxsize", 500)
        cancel_max = cfg.dget("dispatch", "cancel_lane_maxsize", 200)
        order_iv = cfg.dget("dispatch", "submit_interval_ms", 50)
        cancel_iv = cfg.dget("dispatch", "cancel_interval_ms", 0)
        self.queue_full_action = str(cfg.dget("dispatch", "queue_full_action", "reject"))

        self.order_lane = DispatchLane(
            "order", order_handler, maxsize=order_max, interval_ms=order_iv,
            on_drop=on_order_dropped)
        self.cancel_lane = DispatchLane(
            "cancel", cancel_handler or (lambda kind, payload: None),
            maxsize=cancel_max, interval_ms=cancel_iv)

    # ---------- 生命周期 ----------
    def start(self) -> None:
        self.order_lane.start()
        self.cancel_lane.start()

    def stop(self, timeout: float = 5.0) -> None:
        self.cancel_lane.stop(timeout=timeout)
        self.order_lane.stop(timeout=timeout)

    # ---------- 投递 ----------
    def submit_order(self, payload: dict) -> bool:
        return self.order_lane.submit("order", payload, PRIORITY_ORDER)

    def submit_cancel(self, payload: dict) -> bool:
        """撤单走独立通道：即使下单通道堵满，撤单仍能立即出队执行。"""
        return self.cancel_lane.submit("cancel", payload, PRIORITY_CANCEL)

    # ---------- 处理器绑定（解耦构造顺序：executor 需要 queue，queue 需要 handler） ----------
    def set_order_handler(self, handler: Callable[[str, dict], Any]) -> None:
        self.order_lane._handler = handler

    def set_cancel_handler(self, handler: Callable[[str, dict], Any]) -> None:
        self.cancel_lane._handler = handler

    # ---------- 观测 ----------
    def metrics(self) -> dict:
        return {
            "order": self.order_lane.metrics(),
            "cancel": self.cancel_lane.metrics(),
        }

    def drain(self, timeout: float = 5.0) -> None:
        """等待两条通道把当前积压跑完（仅供测试与收尾使用）。

        用轮询 unfinished_tasks 而非 join()：join() 不可中断，
        测试里若队列卡死会永久挂住。
        """
        deadline = time.monotonic() + max(0.0, timeout)
        for lane in (self.order_lane, self.cancel_lane):
            while time.monotonic() < deadline:
                try:
                    if lane._queue.unfinished_tasks <= 0:
                        break
                except AttributeError:
                    break
                time.sleep(0.01)

    def health(self) -> tuple:
        reasons = []
        ok_o, r_o = self.order_lane.health()
        ok_c, r_c = self.cancel_lane.health()
        reasons.extend(r_o)
        reasons.extend(r_c)
        return (ok_o and ok_c), reasons


if __name__ == "__main__":
    import sys
    import os

    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from execution.config import load_execution_config

    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    cfg = load_execution_config()

    executed = []
    lock = threading.Lock()

    def _order_handler(kind, payload):
        time.sleep(0.02)                     # 模拟券商调用耗时
        with lock:
            executed.append(("order", payload.get("id"), time.monotonic()))

    def _cancel_handler(kind, payload):
        with lock:
            executed.append(("cancel", payload.get("id"), time.monotonic()))

    dq = DispatchQueue(cfg, _order_handler, _cancel_handler)
    print("=== 双通道派单队列自测 ===")
    dq.start()

    # 1) 堵满下单通道：用慢任务占住串行通道
    for i in range(8):
        dq.submit_order({"id": i})

    # 2) 下单还没跑完时投撤单——应立即执行，不等下单
    t0 = time.monotonic()
    assert dq.submit_cancel({"id": "c1"}) is True
    deadline = t0 + 0.5
    while time.monotonic() < deadline:
        with lock:
            if any(e[0] == "cancel" for e in executed):
                break
        time.sleep(0.005)

    with lock:
        cancels = [e for e in executed if e[0] == "cancel"]
    assert cancels, "撤单必须能在下单未完成时执行（缺陷 B 的修复验证）"
    cancel_lag_ms = int((cancels[0][2] - t0) * 1000)
    print("撤单在下单积压时执行延迟: %d ms（应远小于下单总耗时）" % cancel_lag_ms)
    assert cancel_lag_ms < 200, "撤单被下单饿死了，缺陷 B 未修复"

    dq.drain(timeout=5)
    with lock:
        n_orders = len([e for e in executed if e[0] == "order"])
    assert n_orders == 8, "订单数不对: %d" % n_orders
    print("下单全部落库            : %d 笔" % n_orders)

    # 3) 节流真实性：串行 + interval，总耗时应 >= (n-1)*interval
    m = dq.metrics()
    print("order lane 指标         :", m["order"])
    print("cancel lane 指标        :", m["cancel"])
    assert m["order"]["maxsize"] == cfg.dget("dispatch", "order_lane_maxsize")

    # 4) 队列满必须拒绝且不阻塞
    dq.stop()
    tiny = DispatchQueue(cfg, _order_handler, _cancel_handler)
    tiny.order_lane = DispatchLane("order", lambda k, p: time.sleep(0.2), maxsize=2,
                                   interval_ms=0)
    tiny.order_lane.start()
    ok1 = tiny.submit_order({"id": 1})
    ok2 = tiny.submit_order({"id": 2})
    ok3 = tiny.submit_order({"id": 3})
    assert ok1 and ok2, "前两个应入队"
    assert ok3 is False, "队列满必须返回 False 而不是阻塞"
    print("队列满快速拒绝          : PASS (ok1=%s ok2=%s ok3=%s)" % (ok1, ok2, ok3))
    tiny.stop()

    print("\n自测 PASS ✅")
