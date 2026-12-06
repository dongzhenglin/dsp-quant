# -*- coding: utf-8 -*-
"""
execution/selftest.py — 执行层端到端自测（回归验证）

运行：
    .venv\\Scripts\\python.exe execution\\selftest.py

覆盖内容：
  1. 代码口径收敛（codes）
  2. 订单状态机（order_state）——含撤单重试边与非法迁移拦截
  3. 配置加载（config）——缺文件回落缺省、负值夹紧
  4. 持久化（store）——**跨"进程重启"的幂等**（修正 C5）
  5. 双通道派单（dispatch_queue）——撤单不被下单饿死（缺陷 B）、
     队列满快速拒绝、下单串行且节流真实生效（缺陷 A）
  6. 模拟盘适配器（paper_broker）——T+1、无价拒绝、撤单不假装成功、
     一字板买不进（open≈high）、跌停封死卖不出（open≈low）
  7. 止损守护（stop_daemon）——失败保持监控+告警（修正 C3）、
     缺成本价拒绝注册（修正 C4）、过期行情不判定
  8. 计划执行（plan_executor）——重复计划拦截、一手校验、先卖后买
  9. 全链路串通（plan → queue → broker → store → 止损注册）

全部使用临时数据库，**不触碰生产 data/cache/paper.db 与 execution.db**。
"""
import logging
import os
import sys
import tempfile
import threading
import time
from datetime import datetime

# ★2026-09-25：本机控制台默认 GBK，直接 print emoji 会 UnicodeEncodeError（退出码 1）
#   → 统一强制 UTF-8（惯例同 scripts/install_tasks.py:26-30）；不删 emoji（它们写入 JSON/前端可见文案）。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # DSHQuant 仓库根

from execution import (BarsPriceProvider, BrokerError, DispatchLane, DispatchQueue,
                       DictPriceProvider, ExecutionStore, IllegalTransition,
                       OrderRequest, OrderStateMachine, OrderStatus, PaperBroker,
                       PlanExecutor, PlanOrder, PriceType, StopDaemon, TradePlan,
                       load_execution_config, load_risk_config)
from execution import codes
from execution.features import PriceHistory
from execution.order_state import ALLOWED_TRANSITIONS
from execution.stop_policy import all_types, build_policy, validate_rule_config

logging.basicConfig(level=logging.ERROR, format="%(levelname)s %(message)s")

_RESULTS = []


def check(name, fn):
    try:
        detail = fn()
        _RESULTS.append((True, name, detail or ""))
        print("  [PASS] %-34s %s" % (name, detail or ""))
    except Exception as exc:
        _RESULTS.append((False, name, str(exc)))
        print("  [FAIL] %-34s %s" % (name, exc))


def section(title):
    print("\n=== %s ===" % title)


TMP = tempfile.gettempdir()
_CREATED = []


# ---------------------------------------------------------------------------
# 生产库防污染哨兵
# 自测必须只用临时库。历史上曾因 PaperBroker 构造时没传 acc_db_path，
# 经由 strategy.paper_account.PaperAccount 往生产 data/cache/paper.db
# 建了 4 张表并插入一行账户——这类"顺手改坏生产数据"必须变成硬失败。
# ---------------------------------------------------------------------------
_PROD_DBS = [os.path.join("data", "cache", "paper.db"),
             os.path.join("data", "cache", "execution.db")]


def _prod_snapshot():
    import sqlite3
    snap = {}
    for rel in _PROD_DBS:
        p = os.path.join(ROOT, rel)
        if not os.path.exists(p):
            snap[rel] = None
            continue
        try:
            con = sqlite3.connect("file:%s?mode=ro" % p.replace("\\", "/"), uri=True)
            rows = [(r[0], con.execute("SELECT COUNT(*) FROM " + r[0]).fetchone()[0])
                    for r in con.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
            con.close()
            snap[rel] = tuple(rows)
        except Exception as exc:
            snap[rel] = "ERR:%s" % exc
    return snap


_PROD_BEFORE = _prod_snapshot()


def _db(name):
    """临时库路径。

    注意：不用 tempfile.mkdtemp() —— 本机沙箱下新建的子目录 sqlite 打不开
    （OperationalError: unable to open database file），
    直接在系统临时目录下用带前缀的文件名即可。
    """
    p = os.path.join(TMP, "exec_selftest_" + name)
    _CREATED.append(p)
    for suffix in ("", "-wal", "-shm"):
        f = p + suffix
        if os.path.exists(f):
            try:
                os.remove(f)
            except OSError:
                pass
    return p


cfg = load_execution_config()

# --------------------------------------------------------------------------
section("1. 代码口径收敛")

check("裸码按深市个股解析", lambda: codes.normalize("000001") == "000001.SZ" or (_ for _ in ()).throw(
    AssertionError("裸 000001 应为 000001.SZ")))
check("指数前缀式保持", lambda: codes.normalize("SH.000001") == "SH.000001" or (_ for _ in ()).throw(
    AssertionError("SH.000001 应保持前缀式")))
check("后缀式归一", lambda: codes.normalize("600519") == "600519.SH" or (_ for _ in ()).throw(
    AssertionError("600519 应为 600519.SH")))
check("前缀/后缀互转", lambda: codes.to_prefix("600519.SH") == "SH.600519" or (_ for _ in ()).throw(
    AssertionError("转换失败")))
check("指数识别", lambda: (codes.is_index_like("SH.000300")
                          and not codes.is_index_like("600519.SH")) or (_ for _ in ()).throw(
    AssertionError("指数识别错误")))
check("非法码拒绝", lambda: (not codes.is_valid("")) and (not codes.is_valid("ABC")) or (_ for _ in ()).throw(
    AssertionError("非法码未被拒")))

# --------------------------------------------------------------------------
section("2. 订单状态机")

sm = OrderStateMachine()


def _sm_retry_edge():
    sm.restore("o1", OrderStatus.SUBMITTED)
    sm.transition("o1", OrderStatus.CANCELLING)
    sm.transition("o1", OrderStatus.CANCEL_FAILED)
    sm.transition("o1", OrderStatus.CANCELLING)      # ← 重试撤单（关键边）
    sm.transition("o1", OrderStatus.CANCELLED)
    assert sm.is_terminal("o1")
    return "SUBMITTED→CANCELLING→CANCEL_FAILED→CANCELLING→CANCELLED"


check("撤单失败可重试", _sm_retry_edge)


def _sm_illegal():
    sm.restore("o2", OrderStatus.FILLED)
    try:
        sm.transition("o2", OrderStatus.SUBMITTED)
    except IllegalTransition:
        return "FILLED→SUBMITTED 被正确拦截"
    raise AssertionError("终态竟然允许回退")


check("终态不可回退", _sm_illegal)


def _sm_idempotent():
    sm.restore("o3", OrderStatus.SUBMITTED)
    sm.transition("o3", OrderStatus.SUBMITTED)       # 券商会重复推送同一状态
    return "同状态重复迁移幂等"


check("重复状态幂等", _sm_idempotent)

# --------------------------------------------------------------------------
section("3. 配置加载")

check("缺文件回落缺省", lambda: load_execution_config(
    path=os.path.join(TMP, "nope.yaml")).dget("dispatch", "submit_interval_ms") == 50
    or (_ for _ in ()).throw(AssertionError("未回落缺省")))
check("risk 段缺失不崩溃", lambda: isinstance(load_risk_config(), dict) or (_ for _ in ()).throw(
    AssertionError("risk 段加载异常")))
check("阈值在配置中非硬编码", lambda: cfg.dget("dispatch", "order_lane_maxsize") is not None
    or (_ for _ in ()).throw(AssertionError("阈值缺失")))

# --------------------------------------------------------------------------
section("4. 持久化（修正 C5：幂等持久化）")

st = ExecutionStore(_db("store.db"))


def _c5():
    assert st.register_plan("P-X", n_orders=1) is True
    assert st.register_plan("P-X") is False
    st2 = ExecutionStore(st.db_path)                 # 模拟进程重启
    assert st2.register_plan("P-X") is False, "重启后幂等失效"
    return "重启后重复计划仍被识别"


check("幂等跨重启生效", _c5)


def _partial_update():
    st.upsert_order({"client_order_id": "c1", "code": "600519.SH",
                     "side": "buy", "qty": 100, "status": "submitted"})
    st.upsert_order({"client_order_id": "c1", "status": "filled", "filled_qty": 100})
    o = st.get_order("c1")
    assert o["code"] == "600519.SH" and o["status"] == "filled"
    return "局部更新不冲掉已有字段"


check("局部更新保留字段", _partial_update)


def _peak_watermark():
    st.upsert_stop({"code": "600519.SH", "entry_price": 1300.0, "peak_price": 1400.0})
    st.upsert_stop({"code": "600519.SH", "peak_price": 1200.0})
    assert st.get_stop("600519.SH")["peak_price"] == 1400.0
    return "移动止损水位只升不降"


check("止损水位只升不降", _peak_watermark)


def _stop_enabled_preserved():
    st.upsert_stop({"code": "AAA.SH", "entry_price": 10.0, "qty": 100, "enabled": True})
    st.set_stop_enabled("AAA.SH", False, state="exited")
    st.upsert_stop({"code": "AAA.SH", "peak_price": 12.0})   # 不带 enabled
    row = st.get_stop("AAA.SH")
    assert row["enabled"] == 0, "局部更新把已失效监控静默重新启用了"
    assert row["state"] == "exited", "state 被重置了"
    return "局部更新不误改 enabled/state"


check("不误改启用状态", _stop_enabled_preserved)

# --------------------------------------------------------------------------
section("5. 双通道派单（修正缺陷 A / B）")

executed = []
_elock = threading.Lock()


def _order_handler(kind, payload):
    time.sleep(0.03)                                  # 模拟券商调用耗时
    with _elock:
        executed.append(("order", payload.get("id"), time.monotonic()))


def _cancel_handler(kind, payload):
    with _elock:
        executed.append(("cancel", payload.get("id"), time.monotonic()))


dq = DispatchQueue(cfg, _order_handler, _cancel_handler)
dq.start()


def _cancel_not_starved():
    executed.clear()
    for i in range(10):
        dq.submit_order({"id": i})
    t0 = time.monotonic()
    dq.submit_cancel({"id": "c1"})
    while time.monotonic() - t0 < 1.0:
        with _elock:
            if any(e[0] == "cancel" for e in executed):
                break
        time.sleep(0.003)
    with _elock:
        cs = [e for e in executed if e[0] == "cancel"]
    assert cs, "撤单未执行"
    lag = int((cs[0][2] - t0) * 1000)
    assert lag < 200, "撤单被下单饿死，延迟 %dms" % lag
    return "下单积压时撤单延迟仅 %dms（独立通道生效）" % lag


check("撤单不被下单饿死", _cancel_not_starved)
dq.drain(timeout=5)


def _serial_throttle():
    """下单串行 + 节流：N 笔总耗时 >= (N-1)*interval。"""
    executed.clear()
    n = 5
    iv = cfg.dget("dispatch", "submit_interval_ms")
    t0 = time.monotonic()
    for i in range(n):
        dq.submit_order({"id": i})
    dq.drain(timeout=10)
    elapsed = time.monotonic() - t0
    floor = (n - 1) * iv / 1000.0
    assert elapsed >= floor * 0.9, "未按节流串行提交：%.3fs < %.3fs" % (elapsed, floor)
    with _elock:
        assert len([e for e in executed if e[0] == "order"]) == n
    return "%d 笔耗时 %.0fms ≥ 下限 %.0fms（串行节流真实生效）" % (n, elapsed * 1000, floor * 1000)


check("下单串行节流真实", _serial_throttle)


def _queue_full_fast_reject():
    lane = DispatchLane("order", lambda k, p: time.sleep(0.25), maxsize=2, interval_ms=0)
    lane.start()
    t0 = time.monotonic()
    r = [lane.submit("order", {"id": i}) for i in range(4)]
    cost = time.monotonic() - t0
    lane.stop()
    assert r[0] and r[1], "前两个应入队"
    assert r[2] is False and r[3] is False, "队列满必须返回 False"
    assert cost < 0.1, "队列满时竟阻塞了调用方（%.3fs）" % cost
    return "满则立即返回 False，调用方零阻塞"


check("队列满快速拒绝", _queue_full_fast_reject)


def _metrics_exposed():
    m = dq.metrics()
    assert "order" in m and "cancel" in m
    assert "dropped" in m["order"] and "max_depth" in m["order"]
    return "透出 %d 项指标/通道" % len(m["order"])


check("派单指标可观测", _metrics_exposed)

# --------------------------------------------------------------------------
section("6. 模拟盘适配器")

prov = DictPriceProvider({"600519.SH": 1300.0})
pb = PaperBroker(cfg, store=st, provider=prov, acc_db_path=_db("acc.db"))


def _t1_guard():
    from execution import OrderRequest
    pb.place_order(OrderRequest(client_order_id="p1", code="600519.SH", side="buy",
                               qty=100, price_type=PriceType.MARKET.value))
    try:
        pb.place_order(OrderRequest(client_order_id="p2", code="600519.SH", side="sell",
                                   qty=100, price_type=PriceType.MARKET.value))
    except BrokerError as exc:
        return "当日买入不可卖（%s）" % str(exc)[:34]
    raise AssertionError("T+1 未生效")


check("T+1 卖出拦截", _t1_guard)


def _no_price_refuse():
    from execution import OrderRequest
    try:
        pb.place_order(OrderRequest(client_order_id="p3", code="999999.SZ", side="buy",
                                   qty=100, price_type=PriceType.MARKET.value))
    except BrokerError:
        return "取不到价即拒绝，不用 0 假装成交"
    raise AssertionError("无价却下单成功了")


check("无行情拒绝下单", _no_price_refuse)


def _cancel_honest():
    r = pb.cancel_order("x")
    assert r.accepted is False and r.code == "PAPER_NO_RESTING_ORDER"
    return "模拟盘不假装撤单成功"


check("撤单语义诚实", _cancel_honest)


def _limit_board_unfillable():
    """★2026-09-25 新增：一字板涨停买不进（口径同 backtest/bt_runner.py:280
    `buyable = bo[(bo < bh - 1e-9)]` 与 backtest-acceptance SKILL.md:22）。"""
    from execution import OrderRequest
    p_lb = DictPriceProvider({"600519.SH": 1300.0})
    p_lb.set_bar("600519.SH", o=1300.0, h=1300.0, l=1300.0, c=1300.0)      # 一字板封板
    b_lb = PaperBroker(cfg, store=None, provider=p_lb, acc_db_path=_db("acc_lb.db"))
    o = b_lb.place_order(OrderRequest(client_order_id="lb1", code="600519.SH", side="buy",
                                     qty=100, price_type=PriceType.MARKET.value))
    assert o.status == OrderStatus.REJECTED.value, "一字板竟然成交: %s" % o.status
    assert o.raw.get("reject_code") == "PAPER_LIMIT_BOARD_UNFILLABLE"
    # 反例：open<high（未封板）→ 放行，证明不是"一律拒单"
    p_ok = DictPriceProvider({"600519.SH": 1300.0})
    p_ok.set_bar("600519.SH", o=1290.0, h=1300.0, l=1285.0, c=1300.0)
    b_ok = PaperBroker(cfg, store=None, provider=p_ok, acc_db_path=_db("acc_lb2.db"))
    o2 = b_ok.place_order(OrderRequest(client_order_id="lb2", code="600519.SH", side="buy",
                                      qty=100, price_type=PriceType.MARKET.value))
    assert o2.status == OrderStatus.FILLED.value, "非一字板被误拒: %s" % o2.message
    return "open≈high 拒单 / open<high 放行（回测同口径）"


check("一字板买不进", _limit_board_unfillable)


def _limit_down_unsellable():
    """★2026-09-25 新增：跌停封死卖不出（口径同 backtest/bt_runner.py 卖出侧
    `_limit_down_locked`：可卖 ⇔ open > low + 1e-9；与 paper_broker.unsellable_reason 逐字对应）。"""
    from execution import OrderRequest
    p_ld = DictPriceProvider({"600519.SH": 1300.0})
    p_ld.set_bar("600519.SH", o=1170.0, h=1170.0, l=1170.0, c=1170.0)      # 跌停封死
    b_ld = PaperBroker(cfg, store=None, provider=p_ld, acc_db_path=_db("acc_ld.db"))
    b_ld.acc.buy("600519.SH", 100, "2020-01-02", close=1300.0)             # 非今日买入 → 可卖
    o = b_ld.place_order(OrderRequest(client_order_id="ld1", code="600519.SH", side="sell",
                                      qty=100, price_type=PriceType.MARKET.value))
    assert o.status == OrderStatus.REJECTED.value, "跌停封死竟然卖出成交: %s" % o.status
    assert o.raw.get("reject_code") == "PAPER_LIMIT_DOWN_UNFILLABLE"
    return "open≈low 拒卖（%s）" % o.message[:26]


check("跌停封死卖不出", _limit_down_unsellable)


def _limit_down_sellable():
    """反例：open>low（未封死，如开盘即当日最低后反弹）→ 正常放行，证明不是"一律拒卖"。"""
    from execution import OrderRequest
    p_ok = DictPriceProvider({"600519.SH": 1300.0})
    p_ok.set_bar("600519.SH", o=1287.0, h=1300.0, l=1274.0, c=1295.0)
    b_ok = PaperBroker(cfg, store=None, provider=p_ok, acc_db_path=_db("acc_ld2.db"))
    b_ok.acc.buy("600519.SH", 100, "2020-01-02", close=1300.0)
    o = b_ok.place_order(OrderRequest(client_order_id="ld2", code="600519.SH", side="sell",
                                      qty=100, price_type=PriceType.MARKET.value))
    assert o.status == OrderStatus.FILLED.value, "未封死被误拒: %s" % o.message
    return "open>low 放行（成交 %d 股 @ %.1f）" % (o.filled_qty, o.filled_price)


check("非跌停封死可卖", _limit_down_sellable)

# --------------------------------------------------------------------------
section("7. 止损守护（修正 C3 / C4）")

stops_store = ExecutionStore(_db("stops.db"))
_prices = {"600519.SH": (1300.0, datetime.now().strftime("%Y-%m-%d"))}
_exits = []


def _price_of(code):
    return _prices.get(code, (None, None))


def _submit_exit(code, qty, reason):
    if _exits and _exits[-1].get("fail"):
        return {"ok": False, "message": "模拟券商拒单"}
    return {"ok": True, "message": "已成交", "order_id": "X1"}


sd = StopDaemon(cfg, stops_store, _price_of, _submit_exit, load_risk_config())


def _c4_missing_entry():
    r = sd.register("600519.SH", 0.0, 100)
    assert r["ok"] is False, "缺 entry_price 必须拒绝注册"
    al = [a for a in stops_store.list_alerts(limit=20) if a["kind"] == "stop_missing_entry"]
    assert al, "缺成本价必须告警"
    return "缺成本价→拒绝注册并告警"


check("C4 缺成本价拒绝", _c4_missing_entry)


def _c3_failure_keeps_monitor():
    stops_store.delete_stop("000001.SZ")
    sd._alerted.clear()
    sd.register("000001.SZ", 12.0, 500)
    _prices["000001.SZ"] = (10.0, datetime.now().strftime("%Y-%m-%d"))   # -16.7% 硬止损
    _exits.clear()
    _exits.append({"fail": True})
    fired = sd.poll_once()
    assert fired and not fired[0]["ok"], "本轮应失败"
    row = stops_store.get_stop("000001.SZ")
    assert row["enabled"] == 1, "卖出失败后监控被关闭了（C3 未修正）"
    assert row["state"] == "retry_pending" and row["exit_attempts"] == 1
    al = [a for a in stops_store.list_alerts(limit=30)
          if a["kind"] == "stop_exit_failed"]
    assert al, "卖出失败未告警（静默失效）"
    return "失败→保持监控+退避重试+告警（state=%s）" % row["state"]


check("C3 失败不静默失效", _c3_failure_keeps_monitor)


def _stale_price_skip():
    stops_store.delete_stop("300750.SZ")
    sd._alerted.clear()
    sd.register("300750.SZ", 200.0, 100)
    _prices["300750.SZ"] = (100.0, "2020-01-01")
    fired = sd.poll_once()
    assert not fired, "过期行情竟被用于止损判定"
    assert any(a["kind"] == "stop_stale_price"
               for a in stops_store.list_alerts(limit=30)), "过期行情未告警"
    return "过期行情跳过判定并告警"


check("过期行情不判定", _stale_price_skip)

# --------------------------------------------------------------------------
section("8. 计划执行（修正 C5）")

st3 = ExecutionStore(_db("plan.db"))
pb3 = PaperBroker(cfg, store=st3, provider=DictPriceProvider({"600519.SH": 1300.0}),
                  acc_db_path=_db("acc3.db"))
ex = PlanExecutor(cfg, st3, pb3, dispatch=None)

_plan = TradePlan(plan_id="P-E2E", source="selftest", orders=[
    PlanOrder(code="600519.SH", side="buy", qty=200, price_type=PriceType.MARKET.value)])


def _dup_guard():
    r1 = ex.execute_plan(_plan)
    assert r1["status"] == "executed", r1
    r2 = ex.execute_plan(_plan)
    assert r2["status"] == "duplicate", "重复计划未拦截: %s" % r2
    ex2 = PlanExecutor(cfg, ExecutionStore(st3.db_path), pb3, dispatch=None)
    r3 = ex2.execute_plan(_plan)
    assert r3["status"] == "duplicate", "重启后幂等失效"
    return "重复计划被拦截，重启后仍生效"


check("C5 计划幂等", _dup_guard)


def _lot_validation():
    bad = TradePlan(plan_id="P-BAD", orders=[
        PlanOrder(code="600519.SH", side="buy", qty=150, price_type=PriceType.MARKET.value)])
    r = ex.execute_plan(bad)
    assert r["status"] == "invalid", r
    return r["message"][:44]


check("买入须一手整数倍", _lot_validation)


def _sell_first():
    """先卖后买：报告里卖单必须排在买单之前。"""
    p = TradePlan(plan_id="P-SF", orders=[
        PlanOrder(code="600519.SH", side="sell", qty=100, price_type=PriceType.MARKET.value),
        PlanOrder(code="000001.SZ", side="buy", qty=100, price_type=PriceType.MARKET.value)])
    r = ex.execute_plan(p)
    sides = [o.get("side") for o in r["orders"]]
    assert sides == ["sell", "buy"], "执行顺序不是先卖后买: %s" % sides
    return "执行顺序=%s（卖单先于买单）" % sides


check("先卖后买顺序", _sell_first)

# --------------------------------------------------------------------------
section("9. 全链路串通（queue → executor → broker → store → 止损）")

st4 = ExecutionStore(_db("e2e.db"))
prices4 = DictPriceProvider({"600519.SH": 1300.0})
pb4 = PaperBroker(cfg, store=st4, provider=prices4, acc_db_path=_db("acc4.db"))


def _submit_exit4(code, qty, reason):
    """适配器：把 BrokerOrder 转成 StopDaemon 需要的 {ok,message,order_id}。"""
    try:
        bo = pb4.place_order(OrderRequest(
            client_order_id="exit-%s-%d" % (code, int(time.time() * 1000)),
            code=code, side="sell", qty=qty,
            price_type=PriceType.MARKET.value, reason=reason))
        return {"ok": bo.status == OrderStatus.FILLED.value,
                "message": bo.message, "order_id": bo.broker_order_id}
    except BrokerError as exc:
        return {"ok": False, "message": str(exc)}


sd4 = StopDaemon(cfg, st4, pb4.last_price_with_date, _submit_exit4, load_risk_config())

dq4 = DispatchQueue(cfg, None, None)
ex4 = PlanExecutor(cfg, st4, pb4, dispatch=dq4, stop_daemon=sd4)
dq4.set_order_handler(ex4.handle_order)
dq4.set_cancel_handler(ex4.handle_cancel)
dq4.start()


def _e2e():
    plan = TradePlan(plan_id="E2E-1", account="e2e", source="selftest",
                     otype="breakout", orders=[
                         PlanOrder(code="600519.SH", side="buy", qty=200,
                                   price_type=PriceType.MARKET.value,
                                   pivot_price=1290.0)])
    rep = ex4.execute_plan(plan, wait=True, timeout=30)
    assert rep["status"] == "executed", rep
    # 买单成交后应自动注册止损监控
    stop = st4.get_stop("600519.SH")
    assert stop is not None, "成交后未自动注册止损监控"
    assert stop["entry_price"] == 1300.0 and stop["qty"] == 200
    # 关键：机会类型与突破点必须贯通到止损侧（否则差异化止损不生效）
    assert stop.get("otype") == "breakout", "otype 未贯通: %r" % stop.get("otype")
    assert stop.get("pivot_price") == 1290.0, "pivot_price 未贯通: %r" % stop.get("pivot_price")
    pos = pb4.query_positions()
    assert any(p.code == "600519.SH" and p.qty == 200 for p in pos), pos
    return "成交+持仓+止损已建（otype=breakout pivot=1290 entry=%.0f qty=%d）" % (
        stop["entry_price"], stop["qty"])


check("全链路成交并挂止损", _e2e)

dq4.stop()

# --------------------------------------------------------------------------
section("10. 行情特征层（ATR / 均线 / 极值）")

ph = PriceHistory(adjust="none")

check("真实行情算 ATR", lambda: ("ATR(14)=%.4f" % ph.atr("600519.SH", 14))
      if (ph.atr("600519.SH", 14) or 0) > 0
      else (_ for _ in ()).throw(AssertionError("ATR 取不到")))

check("真实行情算 MA60", lambda: ("MA60=%.2f" % ph.ma("600519.SH", 60))
      if (ph.ma("600519.SH", 60) or 0) > 0
      else (_ for _ in ()).throw(AssertionError("MA60 取不到")))


def _feat_none_not_zero():
    """取不到必须是 None，不能返回 0 —— 0 会让 ATR 规则把止损价算到入场价本身。"""
    assert ph.last_close_with_date("999999.SZ") == (None, None)
    assert ph.atr("999999.SZ", 14) is None
    assert ph.ma("999999.SZ", 60) is None
    assert ph.ma("600519.SH", 99999) is None, "历史不足必须 None"
    return "无数据/历史不足均返回 None（不返回 0）"


check("取不到返回 None", _feat_none_not_zero)


def _ma_slope():
    sl = ph.ma_slope("600519.SH", 60, lookback=5)
    assert sl is not None, "MA60 斜率应可算（reversal 的 MA60 判据需要）"
    return "MA60 斜率(5日)=%.4f" % sl


check("均线斜率可算", _ma_slope)

# --------------------------------------------------------------------------
section("11. 类型化止损接线（type_stop_rules → StopRules）")


def _none_omission():
    """关键回归：stop_loss_pct=None 必须被省略。

    若原样透传，StopRules 会 `-None` 抛 TypeError；该异常会中断整轮巡检，
    导致所有持仓的止损都不再被检查。四类无硬止损机会类型都会踩到。
    """
    bad_types = []
    for ot in all_types():
        p = build_policy(ot)
        validate_rule_config(p.rule_config)
        if "stop_loss_pct" in p.rule_config and p.rule_config["stop_loss_pct"] is None:
            bad_types.append(ot)
    assert not bad_types, "以下类型把 None 透传了: %s" % bad_types

    # 反向验证：真的透传进去确实会抛
    from risk.stop_rules import StopRules
    try:
        StopRules({"stop_loss_pct": None}).check(entry_price=10.0, current_price=9.0)
        raise AssertionError("None 透传竟然没抛异常，请复查 StopRules 契约")
    except TypeError:
        pass
    return "%d 类全部安全（None 已省略）" % len(all_types())


check("None 省略（防中断）", _none_omission)


def _type_wiring():
    """各类型应接到对应的规则与特征需求上。"""
    rev = build_policy("reversal")
    assert rev.rule_config.get("atr_stop_mult") == 3.0, rev.rule_config
    assert rev.needs["atr_window"], "reversal 应声明需要 ATR"

    bo = build_policy("breakout")
    assert bo.rule_config.get("stop_loss_below_pivot") == 0.08
    assert bo.rule_config.get("trailing_stop_ma") == 10
    assert bo.needs["need_pivot"] and bo.needs["ma_window"] == 10

    ev = build_policy("event")
    assert ev.rule_config.get("stop_loss_pct") == 0.06

    v = build_policy("value")
    assert "stop_loss_pct" not in v.rule_config, "value 类应无硬止损"
    assert v.rule_config.get("time_stop_weeks") == 26
    return "reversal=ATR×3 / breakout=突破点8%+MA10 / event=6% / value=无硬止损"


check("各类型规则接线", _type_wiring)


def _manual_review_visible():
    """不可自动判定的规则必须显式可见，不得静默丢弃。"""
    bo = build_policy("breakout")
    assert len(bo.manual_review) >= 4, "breakout 的逻辑失效/假突破分级应登记为待复核"
    assert any("防猎杀" in s for s in bo.inactive), "breakout 的防猎杀应说明属价位环节"
    # ma60_gate 只出现在 reversal 类型里（属买入侧闸门，不该在止损层生效）
    rev = build_policy("reversal")
    assert rev.raw.get("ma60_gate") is True, "reversal 应带 ma60_gate 标记"
    assert any("MA60" in s or "买入侧" in s for s in rev.inactive), \
        "MA60 闸门应说明属买入侧，实际 inactive=%s" % rev.inactive
    return "breakout %d 条待复核 / reversal 的 MA60 已标注属买入侧" % len(bo.manual_review)


check("不可自动项可见", _manual_review_visible)


# --------------------------------------------------------------------------
section("12. ATR / 均线 / 突破点 实际驱动触发")


class _StubFeatures:
    """可控特征源：让 ATR/均线/极值/价量可确定地注入，便于断言。"""

    def __init__(self, atr=None, ma=None, px=None, date=None,
                 momentum=None, pre_low=None, vol_ratio=None, day_change=None):
        self._atr, self._ma, self._px = atr, ma, px
        self._date = date or datetime.now().strftime("%Y-%m-%d")
        self._mom, self._low = momentum, pre_low
        self._vr, self._dc = vol_ratio, day_change

    def atr(self, code, window):
        return self._atr

    def ma(self, code, window):
        return self._ma

    def last_close_with_date(self, code):
        return self._px, self._date

    def momentum(self, code, window=20):
        return self._mom

    def lowest_low_before(self, code, date, window=60):
        return self._low

    def volume_ratio(self, code, window=5):
        return self._vr

    def day_change(self, code):
        return self._dc


def _atr_drives_exit():
    """reversal 类型：ATR 止损应能真的把单子打出去（此前 ATR 无人供数→永不触发）。"""
    stA = ExecutionStore(_db("atr.db"))
    prices = {"600519.SH": (8.40, datetime.now().strftime("%Y-%m-%d"))}
    exits = []

    def submit(code, qty, reason):
        exits.append((code, qty, reason))
        return {"ok": True, "message": "已成交", "order_id": "A1"}

    sdA = StopDaemon(cfg, stA, lambda c: prices.get(c, (None, None)), submit,
                     load_risk_config(),
                     features=_StubFeatures(atr=0.5, px=8.40))
    r = sdA.register("600519.SH", 10.0, 100, otype="reversal")
    assert r["ok"], r
    assert r["otype"] == "reversal"

    fired = sdA.poll_once()
    # entry 10 - 3×ATR(0.5) = 8.5；现价 8.40 已破
    assert fired and fired[0]["ok"], "ATR 止损未触发: %s" % fired
    assert "ATR" in fired[0].get("message", "") or exits, exits
    assert exits and exits[0][0] == "600519.SH"
    return "ATR×3 止损触发并卖出（ATR=0.5 → 止损价 8.50，现价 8.40）"


check("ATR 驱动止损", _atr_drives_exit)


def _ma_drives_exit():
    """breakout 类型：跌破 MA10 应触发（均线此前无人供数→永不触发）。"""
    stM = ExecutionStore(_db("ma.db"))
    prices = {"600519.SH": (10.50, datetime.now().strftime("%Y-%m-%d"))}

    def submit(code, qty, reason):
        return {"ok": True, "message": "已成交", "order_id": "M1"}

    sdM = StopDaemon(cfg, stM, lambda c: prices.get(c, (None, None)), submit,
                     load_risk_config(),
                     features=_StubFeatures(ma=10.80, px=10.50))
    # 突破点在下方，避免支撑止损先触发——本测只想验证均线这一条
    sdM.register("600519.SH", 10.0, 100, otype="breakout", pivot_price=9.0)
    fired = sdM.poll_once()
    assert fired and fired[0]["ok"], "跌破 MA10 未触发: %s" % fired
    return "跌破 MA10(10.80) 于现价 10.50 触发"


check("均线驱动止损", _ma_drives_exit)


def _pivot_drives_exit():
    """breakout 类型：跌破突破点下方 8% 应触发。"""
    stP = ExecutionStore(_db("pivot.db"))
    prices = {"600519.SH": (10.05, datetime.now().strftime("%Y-%m-%d"))}

    def submit(code, qty, reason):
        return {"ok": True, "message": "已成交", "order_id": "P1"}

    sdP = StopDaemon(cfg, stP, lambda c: prices.get(c, (None, None)), submit,
                     load_risk_config(), features=_StubFeatures(px=10.05))
    # 突破点 11.00，下方 8% = 10.12；现价 10.05 已破
    sdP.register("600519.SH", 10.0, 100, otype="breakout", pivot_price=11.0)
    fired = sdP.poll_once()
    assert fired and fired[0]["ok"], "突破点止损未触发: %s" % fired
    return "突破点 11.00 下方 8%=10.12，现价 10.05 触发"


check("突破点驱动止损", _pivot_drives_exit)


def _missing_pivot_visible():
    """该用突破点却没给——必须显式告警，不能静默少一条保护。"""
    stQ = ExecutionStore(_db("nopivot.db"))
    sdQ = StopDaemon(cfg, stQ, lambda c: (10.0, datetime.now().strftime("%Y-%m-%d")),
                     lambda *a: {"ok": True}, load_risk_config(),
                     features=_StubFeatures(px=10.0))
    sdQ.register("600519.SH", 10.0, 100, otype="breakout")     # 故意不给 pivot
    al = [a for a in stQ.list_alerts(limit=30) if a["kind"] == "stop_missing_pivot"]
    assert al, "缺突破点必须告警"
    return "缺 pivot_price → 告警可见"


check("缺突破点可见", _missing_pivot_visible)


def _feature_missing_visible():
    """ATR 取不到时：该条规则跳过，但必须留痕（不是静默不生效）。"""
    stF = ExecutionStore(_db("featmiss.db"))
    sdF = StopDaemon(cfg, stF, lambda c: (9.80, datetime.now().strftime("%Y-%m-%d")),
                     lambda *a: {"ok": True}, load_risk_config(),
                     features=_StubFeatures(atr=None, px=9.80))
    sdF.register("600519.SH", 10.0, 100, otype="reversal")
    sdF.poll_once()
    row = stF.get_stop("600519.SH")
    assert row.get("last_skip_reason"), "应记录跳过原因"
    al = [a for a in stF.list_alerts(limit=30) if a["kind"] == "stop_feature_missing"]
    assert al, "缺特征必须告警"
    assert sdF.feature_skips >= 1
    return "缺 ATR → 记录跳过原因 + 告警（skips=%d）" % sdF.feature_skips


check("缺特征留痕", _feature_missing_visible)


def _per_position_isolation():
    """一个标的的规则异常，绝不能中断整轮巡检（其余持仓必须照常判定）。

    两个标的必须用**不同 otype**——策略按 otype 缓存，同类型会一起坏，
    就测不出"隔离"了。
    """
    stI = ExecutionStore(_db("iso.db"))
    today = datetime.now().strftime("%Y-%m-%d")
    prices = {"600519.SH": (9.00, today), "000001.SZ": (8.80, today)}

    def submit(code, qty, reason):
        return {"ok": True, "message": "已成交", "order_id": "I1"}

    sdI = StopDaemon(cfg, stI, lambda c: prices.get(c, (None, None)), submit,
                     load_risk_config(), features=_StubFeatures(px=9.0))
    sdI.register("600519.SH", 10.0, 100, otype="reversal")   # 该类型会被注入坏规则
    sdI.register("000001.SZ", 10.0, 100, otype="event")      # 该类型正常，应照常触发

    real_policy = sdI._policy

    def broken_policy(otype="", score=None):
        p = real_policy(otype, score)
        if getattr(p, "otype", "") == "reversal":
            # 故意注入 None（模拟"坏规则配置"），StopRules 会抛 TypeError
            p.rule_config = dict(p.rule_config)
            p.rule_config["stop_loss_pct"] = None
        return p

    sdI._policy_cache.clear()
    sdI._policy = broken_policy

    fired = sdI.poll_once()
    assert sdI.check_errors >= 1, "坏规则应被隔离计数"
    kinds = [a["kind"] for a in stI.list_alerts(limit=50)]
    assert "stop_check_error" in kinds, "坏规则必须告警"
    assert fired, "其余标的的止损必须照常触发（隔离失败）"
    assert fired[0]["code"] == "000001.SZ", "触发的应是未坏的那个标的: %s" % fired
    return "坏规则被隔离并告警；event 类标的仍触发（check_errors=%d, 触发=%d）" \
           % (sdI.check_errors, len(fired))


check("逐标的异常隔离", _per_position_isolation)

# --------------------------------------------------------------------------
section("13. 可量化逻辑规则（价量类，从文字描述变成机器规则）")

from execution import logic_rules


def _logic_catalog():
    cat = logic_rules.catalog(cfg)
    ids = {c["id"] for c in cat}
    assert {"momentum_negative", "new_low_break", "shrink_rally"} <= ids, ids
    for c in cat:
        assert c["action_cn"] in ("触发卖出", "仅告警")
    return "%d 条规则（%s）" % (len(cat), "、".join(sorted(ids)))


check("规则目录动态下发", _logic_catalog)


def _logic_momentum_sell():
    """reversal 的「20 日动量转负」应触发卖出。"""
    stL = ExecutionStore(_db("logic1.db"))
    today = datetime.now().strftime("%Y-%m-%d")
    exits = []

    def submit(code, qty, reason):
        exits.append(reason)
        return {"ok": True, "message": "已成交", "order_id": "L1"}

    sdL = StopDaemon(cfg, stL, lambda c: (10.5, today), submit, load_risk_config(),
                     features=_StubFeatures(px=10.5, momentum=-0.03, pre_low=9.0))
    sdL.register("600519.SH", 10.0, 100, otype="reversal")
    fired = sdL.poll_once()
    assert fired and fired[0]["ok"], "动量转负未触发: %s" % fired
    assert "动量" in exits[0], exits
    return "20日动量 -3% → 触发卖出"


check("动量转负触发卖出", _logic_momentum_sell)


def _logic_new_low_sell():
    """reversal 的「跌破入场前 60 日低点」应触发卖出。"""
    stL = ExecutionStore(_db("logic2.db"))
    today = datetime.now().strftime("%Y-%m-%d")
    exits = []

    def submit(code, qty, reason):
        exits.append(reason)
        return {"ok": True, "message": "已成交", "order_id": "L2"}

    sdL = StopDaemon(cfg, stL, lambda c: (9.00, today), submit, load_risk_config(),
                     features=_StubFeatures(px=9.00, momentum=0.05, pre_low=9.50))
    sdL.register("600519.SH", 10.0, 100, otype="reversal", entry_date="2026-08-01")
    fired = sdL.poll_once()
    assert fired and fired[0]["ok"], "创新低未触发: %s" % fired
    assert "低点" in exits[0], exits
    return "现价 9.00 < 入场前低点 9.50 → 触发卖出"


check("创新低触发卖出", _logic_new_low_sell)


def _logic_shrink_warn_only():
    """pv_consensus 的「缩量上涨」只该预警，**不该清仓**。"""
    stL = ExecutionStore(_db("logic3.db"))
    today = datetime.now().strftime("%Y-%m-%d")
    exits = []

    def submit(code, qty, reason):
        exits.append(reason)
        return {"ok": True, "message": "已成交", "order_id": "L3"}

    sdL = StopDaemon(cfg, stL, lambda c: (11.0, today), submit, load_risk_config(),
                     features=_StubFeatures(px=11.0, vol_ratio=0.4, day_change=0.02))
    sdL.register("600519.SH", 10.0, 100, otype="pv_consensus")
    fired = sdL.poll_once()
    assert not fired, "缩量上涨不该触发卖出，实际: %s" % fired
    assert not exits
    al = [a for a in stL.list_alerts(limit=50) if a["kind"] == "logic_warn"]
    assert al, "缩量上涨必须留下预警告警"
    row = stL.get_stop("600519.SH")
    assert int(row["enabled"]) == 1, "预警不得解除监控"
    return "量能比 40% 上涨 → 仅预警（未卖出，监控保持）"


check("缩量上涨仅预警", _logic_shrink_warn_only)


def _logic_missing_entry_date_skip():
    """缺入场日期时，「创新低」必须跳过而不是用现价瞎判。"""
    stL = ExecutionStore(_db("logic4.db"))
    today = datetime.now().strftime("%Y-%m-%d")
    sdL = StopDaemon(cfg, stL, lambda c: (9.0, today), lambda *a: {"ok": True},
                     load_risk_config(),
                     features=_StubFeatures(px=9.0, momentum=0.05, pre_low=None))
    # 注册时给 entry_date 就能算；这里显式清掉以模拟缺失
    sdL.register("600519.SH", 10.0, 100, otype="reversal")
    stL.upsert_stop({"code": "600519.SH", "entry_date": ""})
    sdL.poll_once()
    row = stL.get_stop("600519.SH")
    skip = str(row.get("last_skip_reason") or "")
    assert "入场日期" in skip or "低点" in skip, "应记录跳过原因，实际=%r" % skip
    return "缺入场日期 → 记录跳过原因"


check("缺入场日期留痕", _logic_missing_entry_date_skip)


def _auto_manual_split():
    """已被自动化的文字规则应从 manual_review 移入 auto_rules。"""
    rev_plain = build_policy("reversal")
    rev_cfg = build_policy("reversal", cfg=cfg)
    assert rev_cfg.auto_rules, "reversal 应有已自动化项"
    assert len(rev_cfg.manual_review) < len(rev_plain.manual_review), \
        "自动化后 manual_review 应减少"
    pv = build_policy("pv_consensus", cfg=cfg)
    assert any("缩量上涨" in a for a in pv.auto_rules), pv.auto_rules
    return "reversal 人工项 %d→%d，auto %d 条" % (
        len(rev_plain.manual_review), len(rev_cfg.manual_review), len(rev_cfg.auto_rules))


check("自动/人工项分离", _auto_manual_split)

# --------------------------------------------------------------------------
section("14. 写操作（fail-closed + 沙箱成功路径）")

import execution.write_api as W
import execution.paper_broker as _PBmod
from execution.store import ExecutionStore as _RealStore

# 整节都在沙箱里跑：把所有 write_api 的 store 与账本、以及券商价格源都指向临时对象。
# （上一轮跑时这里漏了 store，往生产 execution.db 写了 11 条审计事件——
#   防污染哨兵抓到了，此处即为修正。）
_SBX_STORE = _db("wapi_all.db")
_SBX_PAPER = _db("wapi_all_paper.db")

_sbx_cfg = load_execution_config()
_sbx_cfg.enabled = True
_sbx_cfg.paper = dict(_sbx_cfg.paper)
_sbx_cfg.paper["db_path"] = _SBX_PAPER
_sbx_cfg.paper["initial_cash"] = 1_000_000

_ORIG = {
    "cfg": W.load_execution_config,
    "store": W.ExecutionStore,
    "broker": _PBmod.PaperBroker,
}


class _FreshPaperBroker(_PBmod.PaperBroker):
    """注入新鲜行情，使写路径的验证不依赖 bars.db 的数据新鲜度。"""

    def __init__(self, cfg, store=None, **kw):
        kw.setdefault("provider", _PBmod.DictPriceProvider({"600519.SH": 1300.0}))
        super().__init__(cfg, store=store, **kw)


W.load_execution_config = lambda: _sbx_cfg
W.ExecutionStore = lambda *a, **k: _RealStore(_SBX_STORE)
_PBmod.PaperBroker = _FreshPaperBroker
try:
    def _write_gates():
        """三道闸门：dry_run 可用；无确认拒绝；未开启拒绝。"""
        d, c = W.execution_order({"code": "600519", "side": "buy", "qty": 200, "dry_run": True})
        assert d["ok"] and c == 200 and d["would_send"]["code"] == "600519.SH"
        d2, c2 = W.execution_order({"code": "600519", "side": "buy", "qty": 200})
        assert c2 == 403 and not d2["ok"], (c2, d2)
        return "dry_run=200 / 无确认=403"

    check("写操作闸门（沙箱）", _write_gates)

    def _write_enabled_gate():
        """enabled=false 时必须拒绝。

        刻意**不读磁盘配置**：真实配置的 enabled 会随用户使用而变，
        依赖它就等于让「断言被拒」的用例在配置打开后变成真实下单测试
        （本轮已踩到：enabled 改 true 后该用例真的发起了下单）。
        """
        disabled = _ORIG["cfg"]()
        disabled.enabled = False
        disabled.paper = dict(disabled.paper)
        disabled.paper["db_path"] = _SBX_PAPER      # 双保险：即使走到下单也用沙箱账本
        saved = W.load_execution_config
        W.load_execution_config = lambda: disabled
        try:
            d, c = W.execution_order({"code": "600519", "side": "buy", "qty": 200,
                                      "confirm": "confirm"})
        finally:
            W.load_execution_config = saved
        assert c == 403 and not d["ok"], "enabled=false 时必须拒绝下单: %s" % d
        return "enabled=false（注入配置）→ 403"

    check("未开启必须拒绝", _write_enabled_gate)

    def _write_auth_before_existence():
        """授权必须先于存在性披露，否则 404/400 可被用来探测监控是否存在。"""
        d, c = W.execution_stop_disarm({"code": "600519.SH"})          # 无确认
        assert c == 403, "无确认时应返回 403 而不是 404，实际=%s" % c
        d2, c2 = W.execution_stop_disarm({"code": "600519.SH", "confirm": "confirm"})
        assert c2 == 404, "有确认且不存在时才是 404，实际=%s" % c2
        return "无确认→403（不泄露存在性）；有确认→404"

    check("先授权后存在性", _write_auth_before_existence)

    def _write_happy_path_sandbox():
        """沙箱成功路径：真的下一笔买单，验证订单/止损/账本落点。"""
        d, c = W.execution_order({
            "code": "600519", "side": "buy", "qty": 200,
            "confirm": "confirm", "otype": "breakout", "pivot_price": 1200.0,
            "reason": "selftest 沙箱"})
        assert c == 200 and d.get("ok"), (c, d)
        assert d["status"] == "executed", d

        st = _RealStore(_SBX_STORE)
        rows = st.list_orders(limit=10)
        assert rows and rows[0]["status"] == "filled", rows
        assert rows[0]["code"] == "600519.SH"

        stop = st.get_stop("600519.SH")
        assert stop is not None, "成交后未自动挂止损"
        assert stop["otype"] == "breakout" and float(stop["pivot_price"]) == 1200.0
        assert float(stop["entry_price"]) > 0
        assert stop.get("entry_date"), "入场日期应写入（创新低规则依赖）"
        info = "%s entry=%.2f otype=%s pivot=%s" % (
            stop["code"], float(stop["entry_price"]), stop["otype"], stop["pivot_price"])

        # 已成交订单不可撤
        cid = rows[0]["client_order_id"]
        _d2, c2 = W.execution_cancel({"client_order_id": cid, "confirm": "confirm"})
        assert c2 == 409, "终态订单撤单应为 409，实际=%s" % c2

        # 解除止损（降保护）→ 告警 + enabled=0
        d3, c3 = W.execution_stop_disarm({"code": "600519.SH", "confirm": "confirm"})
        assert c3 == 200 and d3["ok"], (c3, d3)
        row = st.get_stop("600519.SH")
        assert row["enabled"] == 0 and row["state"] == "manually_disarmed"
        assert [a for a in st.list_alerts(limit=50) if a["kind"] == "stop_disarmed"], \
            "解除保护必须告警"

        # 恢复
        _d4, c4 = W.execution_stop_enable({"code": "600519.SH", "confirm": "confirm"})
        assert c4 == 200 and st.get_stop("600519.SH")["enabled"] == 1
        return "下单→成交→自动挂止损(%s)→撤单拦截 409→解除告警/恢复" % info

    check("沙箱成功路径全链", _write_happy_path_sandbox)
finally:
    W.load_execution_config = _ORIG["cfg"]
    W.ExecutionStore = _ORIG["store"]
    _PBmod.PaperBroker = _ORIG["broker"]

# --------------------------------------------------------------------------
section("汇总")

# 生产库必须与开跑前完全一致
_PROD_AFTER = _prod_snapshot()
for rel in _PROD_DBS:
    same = _PROD_BEFORE[rel] == _PROD_AFTER[rel]
    check("生产库未被污染: %s" % os.path.basename(rel),
          (lambda r=rel: "未变化" if _PROD_BEFORE[r] == _PROD_AFTER[r]
           else (_ for _ in ()).throw(AssertionError(
               "自测改动了生产库！before=%s after=%s"
               % (_PROD_BEFORE[r], _PROD_AFTER[r])))))

n_pass = sum(1 for ok, _, _ in _RESULTS if ok)
n_fail = len(_RESULTS) - n_pass
print("  通过 %d / %d" % (n_pass, len(_RESULTS)))
if n_fail:
    print("  失败项：")
    for ok, name, detail in _RESULTS:
        if not ok:
            print("    - %s :: %s" % (name, detail))

for _p in _CREATED:
    for suffix in ("", "-wal", "-shm"):
        f = _p + suffix
        if os.path.exists(f):
            try:
                os.remove(f)
            except OSError:
                pass

if n_fail:
    print("\n存在失败项 ❌")
    sys.exit(1)
print("\n全部通过 ✅")
