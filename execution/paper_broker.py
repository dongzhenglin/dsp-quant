# -*- coding: utf-8 -*-
"""
execution/paper_broker.py — 模拟盘适配器（把执行层接到既有 PaperAccount 上）

为什么优先做 paper：执行层的状态机/队列/跟踪器/止损守护全部与券商无关，
先用模拟盘把整条链路跑通并验证，等券商权限到位时只需再写一个适配器。
这也是"单一路径"原则的体现：模拟与实盘走同一套执行代码，避免"模拟一套实盘一套"。

设计要点：
- 复用既有 strategy/paper_account.py 的账户与表结构，不另造一套账本
- 价格来源用 data/cache/bars.db（只读），并**显式检测陈旧度**：
  用了过期价格会让止损"该触发却没触发"，属于静默失效，必须告警而非默默继续
- T+1：卖出前校验可卖数量，当日买入部分不可卖（可关闭，见配置 paper.enforce_t1）
- 不可成交过滤（买入侧）：一字板涨停（open≈high）买不进 → 拒单（口径同 backtest/bt_runner.py）
- 不可成交过滤（卖出侧）：跌停封死（open≈low）卖不出 → 拒单（同上，镜像对称同一判据）
- 绝不返回假价格：取不到价就抛 BrokerError，而不是拿 0 当价格
"""
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from . import codes
from .broker_base import BrokerAdapter, BrokerError, BrokerNotReady, CancelResult, Position
from .features import is_stale          # 陈旧度判定统一由 features 提供，避免两处口径漂移
from .order_types import BrokerOrder, OrderRequest, OrderStatus, PriceType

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
    模拟盘读到仓库真实行情）。"""
    try:
        from data.cache import CACHE_DIR as _CD
        return Path(_CD)
    except Exception:
        return ROOT / "data" / "cache"


BARS_DB = _exec_cache_dir() / "bars.db"

#: 价格源未配置日期时，允许的最大陈旧度由配置决定（见 stop_daemon.max_price_staleness_days）

#: 涨跌停不可成交判据的容差——与回测口径同一常量
#: （买入侧 backtest/bt_runner.py `bo < bh - 1e-9`；卖出侧 `LIMIT_BOARD_EPS = 1e-9`）。
LIMIT_BOARD_EPS = 1e-9


def unfillable_reason(bar) -> Optional[str]:
    """当日不可成交的原因（None = 可成交）。**买入侧**：一字板涨停封板。

    ★2026-09-25 补铁律：判据照搬回测口径，不另发明——
      backtest/bt_runner.py `buyable = bo[(bo < bh - 1e-9)].index`
      → 「open ≈ high（涨停一字板封板）」买不进，必须剔除；
      backtest-acceptance SKILL.md:22 同款要求「一字板涨停（open≈high）买不进必须剔除」。
    bar 为 {open, high, ...}；缺 OHLC（如测试用内存价格源）→ None（判定不适用，不阻断）。

    卖出侧（跌停封死卖不出）见本文件 `unsellable_reason`——与之**镜像对称**：同一常量、
    同一表达式（可买 ⇔ open < high - LIMIT_BOARD_EPS；可卖 ⇔ open > low + LIMIT_BOARD_EPS）。
    """
    if not bar:
        return None
    o, h = bar.get("open"), bar.get("high")
    if o is None or h is None:
        return None
    try:
        o, h = float(o), float(h)
    except (TypeError, ValueError):
        return None
    if o >= h - LIMIT_BOARD_EPS:
        return ("一字板涨停封板（open %g ≈ high %g）：全天封板买不进，"
                "按回测口径不可成交（bt_runner open<high-1e-9 才可买）" % (o, h))
    return None


def unsellable_reason(bar) -> Optional[str]:
    """当日不可成交的原因（None = 可成交）。**卖出侧**：跌停封死。

    ★2026-09-25 补铁律：与买入侧 `unfillable_reason` **镜像对称**、同一常量同一写法——
      backtest/bt_runner.py `_limit_down_locked`：可卖 ⇔ `open > low + LIMIT_BOARD_EPS`
      （即 `open <= low + LIMIT_BOARD_EPS` = 跌停封死卖不出）。
      与 bt_runner 的落地方式：回测侧"出场顺延到首个可卖日"，本侧"拒单（REJECTED 终态）"——
      同一价量事实在两种引擎里的自然落地（模拟盘即时成交、无挂单生命周期；回测无挂单概念）。
    bar 为 {open, low, ...}；缺 OHLC（如测试用内存价格源）→ None（判定不适用，不阻断）。

    口径假设（显式声明，未另发明阈值）：只按 `open≈low` 这一价量事实判定，与买入侧同样
    不区分 ST/北交所等不同涨跌幅品种，也不校验"是否真的触及跌停价"。
    """
    if not bar:
        return None
    o, l = bar.get("open"), bar.get("low")
    if o is None or l is None:
        return None
    try:
        o, l = float(o), float(l)
    except (TypeError, ValueError):
        return None
    if o <= l + LIMIT_BOARD_EPS:
        return ("跌停封死（open %g ≈ low %g）：全天封在跌停卖不出，"
                "按回测口径不可成交（bt_runner open>low+1e-9 才可卖）" % (o, l))
    return None


class BarsPriceProvider:
    """从 data/cache/bars.db 读最新收盘价（只读，走 idx_daily_bar 索引）。"""

    _SQL_LATEST = ("SELECT date, open, high, low, close FROM daily_bar "
                   "WHERE code=? AND adjust=? ORDER BY date DESC LIMIT 1")

    def __init__(self, db_path: Optional[str] = None, adjust: str = "none"):
        self.db_path = str(db_path or BARS_DB)
        self.adjust = str(adjust or "none")

    def _latest_row(self, code: str):
        """最新一根日线的原始行 (date, open, high, low, close)；取不到返回 None。"""
        import sqlite3
        if not Path(self.db_path).exists():
            return None
        try:
            key = codes.normalize(code)
        except codes.CodeFormatError:
            return None
        try:
            con = sqlite3.connect("file:%s?mode=ro" % Path(self.db_path).as_posix(), uri=True)
            try:
                # 个股为后缀式；指数形态（前缀式）在 bars.db 里同样存在
                row = con.execute(self._SQL_LATEST, (key, self.adjust)).fetchone()
            finally:
                con.close()
        except Exception as exc:
            logger.warning("读取 bars.db 失败 code=%s: %s", code, exc)
            return None
        return row

    def get(self, code: str) -> Tuple[Optional[float], Optional[str]]:
        """返回 (最新收盘价, 行情日期)。取不到返回 (None, None)。"""
        row = self._latest_row(code)
        if not row:
            return None, None
        date_s, close = row[0], row[4]
        try:
            price = float(close)
        except (TypeError, ValueError):
            return None, None
        return (price if price > 0 else None), (str(date_s) if date_s else None)

    def get_bar(self, code: str) -> Optional[dict]:
        """最新一根日线的 OHLC（涨跌停不可成交判定用，买入/卖出侧共用，与 get() 同行同日）。

        ★2026-09-25：新增。返回 {date, open, high, low, close}；取不到 → None。
        """
        row = self._latest_row(code)
        if not row:
            return None
        out = {"date": str(row[0]) if row[0] else None}
        for k, i in (("open", 1), ("high", 2), ("low", 3), ("close", 4)):
            try:
                out[k] = float(row[i]) if row[i] is not None else None
            except (TypeError, ValueError):
                out[k] = None
        return out


class DictPriceProvider:
    """内存价格源（测试用）。值可为 float，或 (price, date) 元组。

    bars：可选的日线 OHLC 注入（涨跌停不可成交判定的测试用），见 set_bar()。
    """

    def __init__(self, prices: Optional[dict] = None, bars: Optional[dict] = None):
        self.prices = dict(prices or {})
        self.bars = dict(bars or {})

    def set(self, code: str, price, date: Optional[str] = None) -> None:
        self.prices[codes.normalize(code)] = (price, date) if date else price

    def set_bar(self, code: str, o, h, l=None, c=None, date: Optional[str] = None) -> None:
        """注入一根日线（涨跌停不可成交判定用）。未注入的标的 → get_bar 返回 None（不阻断）。"""
        self.bars[codes.normalize(code)] = {"date": date, "open": o, "high": h, "low": l, "close": c}

    def get(self, code: str) -> Tuple[Optional[float], Optional[str]]:
        try:
            key = codes.normalize(code)
        except codes.CodeFormatError:
            return None, None
        v = self.prices.get(key, self.prices.get(code))
        if v is None:
            return None, None
        if isinstance(v, (tuple, list)):
            return v[0], (v[1] if len(v) > 1 else None)
        return float(v), None

    def get_bar(self, code: str) -> Optional[dict]:
        try:
            key = codes.normalize(code)
        except codes.CodeFormatError:
            return None
        b = self.bars.get(key) or self.bars.get(code)
        return dict(b) if b else None


def is_stale(date_str: Optional[str], max_days: int) -> bool:
    """（兼容别名）陈旧度判定已统一到 features.is_stale，此处仅转发。

    历史原因曾在本文件与 stop_daemon 各写一份，口径容易漂移；
    现在 features 是唯一实现，本函数保留以免破坏既有导入。
    """
    from .features import is_stale as _impl
    return _impl(date_str, max_days)


class PaperBroker(BrokerAdapter):
    """模拟盘券商适配器。

    参数：
      cfg      : ExecutionConfig
      store    : ExecutionStore（用于 T+1 判定与订单流水；可传 None 关闭 T+1）
      provider : 价格源，默认按 cfg.paper.price_source 构造
    """

    name = "paper"

    def __init__(self, cfg, store=None, provider=None, account_name: Optional[str] = None,
                 acc_db_path: Optional[str] = None):
        from strategy.paper_account import PaperAccount   # 延迟导入，避免循环依赖

        self.cfg = cfg
        self.store = store
        self.account_name = account_name or cfg.account or "default"
        self.acc_db_path = acc_db_path
        self.enforce_t1 = bool(cfg.dget("paper", "enforce_t1", True))
        self.max_staleness_days = int(cfg.dget("stop_daemon", "max_price_staleness_days", 7) or 0)

        adjust = str(cfg.dget("paper", "price_adjust", "none") or "none")
        if provider is not None:
            self.provider = provider
        else:
            src = str(cfg.dget("paper", "price_source", "bars") or "bars")
            self.provider = BarsPriceProvider(adjust=adjust) if src == "bars" else DictPriceProvider()

        cash = float(cfg.dget("paper", "initial_cash", 1_000_000) or 1_000_000)
        # acc_db_path 供测试注入临时账本；其次看配置 paper.db_path（可开沙箱模拟盘）；
        # 都未指定才用生产 data/cache/paper.db
        resolved_db = acc_db_path or cfg.dget("paper", "db_path", None)
        self.acc = (PaperAccount(self.account_name, cash=cash, db_path=str(resolved_db))
                    if resolved_db else PaperAccount(self.account_name, cash=cash))
        self._today_bought = {}     # {code: qty} 本次运行内当日买入量（T+1 判定用）

    # ---------- 内部 ----------
    def _provider_get(self, code: str) -> Tuple[Optional[float], Optional[str]]:
        res = self.provider.get(code)
        if isinstance(res, (tuple, list)):
            return (res[0], res[1] if len(res) > 1 else None)
        return res, None

    def _bar_get(self, code: str) -> Optional[dict]:
        """取最新日线 OHLC（买入侧一字板 / 卖出侧跌停封死 不可成交判定共用）。

        价格源不提供 OHLC（如内存价格源未注入 bars）→ None，判定不适用（不阻断下单）。
        """
        fn = getattr(self.provider, "get_bar", None)
        if fn is None:
            return None
        try:
            return fn(code)
        except Exception as exc:                       # 判定不应让下单整体崩
            logger.warning("读取 %s 日线 OHLC 失败（涨跌停判定跳过）: %s", code, exc)
            return None

    def _today_bought_qty(self, code: str) -> int:
        """当日已买入数量。优先查 store 的成交流水（跨进程可靠），否则用内存计数。"""
        key = codes.normalize(code)
        if self.store is not None:
            today = datetime.now().strftime("%Y-%m-%d")
            total = 0
            try:
                con_orders = self.store.list_orders(status=OrderStatus.FILLED.value, limit=500)
            except Exception:
                con_orders = []
            for o in con_orders:
                if str(o.get("side")) != "buy":
                    continue
                if str(o.get("code")) != key:
                    continue
                if str(o.get("updated_at") or "")[:10] != today:
                    continue
                total += int(o.get("filled_qty") or 0)
            if total:
                return total
        return int(self._today_bought.get(key, 0))

    # ---------- BrokerAdapter ----------
    def is_ready(self) -> bool:
        return True

    def last_price(self, code: str) -> Optional[float]:
        px, _ = self._provider_get(code)
        return px

    def last_price_with_date(self, code: str):
        return self._provider_get(code)

    def place_order(self, req: OrderRequest) -> BrokerOrder:
        key = codes.normalize(req.code)
        side = str(req.side).lower()
        qty = int(req.qty)
        if qty <= 0:
            raise BrokerError("下单数量必须为正: %s" % qty)
        if side not in ("buy", "sell"):
            raise BrokerError("非法方向: %s" % req.side)

        # 定价：市价/无价 -> 取行情；取不到必须失败，不允许用 0
        px = float(req.price or 0.0)
        px_date = None
        if req.price_type == PriceType.MARKET.value or px <= 0:
            px, px_date = self._provider_get(key)
            if not px or px <= 0:
                raise BrokerError("取不到 %s 的行情价，拒绝以未知价格下单" % key)
            if is_stale(px_date, self.max_staleness_days):
                raise BrokerError(
                    "%s 行情已过期（最新 %s，距今超过 %d 天），拒绝按过期价成交。"
                    "可选修法：①先跑行情日更脚本；"
                    "②改 config/execution.yaml 的 paper.price_adjust"
                    "（bars.db 里 qfq 口径通常比 none 更新更及时）；"
                    "③调大 stop_daemon.max_price_staleness_days（会削弱保护，不推荐）"
                    % (key, px_date, self.max_staleness_days))

        today = datetime.now().strftime("%Y-%m-%d")

        if side == "sell" and self.enforce_t1:
            positions = {p.code: p for p in self.query_positions()}
            pos = positions.get(key)
            avail = max(0, int(pos.available)) if pos else 0
            if qty > avail:
                raise BrokerError(
                    "%s 可卖不足（T+1）：可卖 %d < 委托 %d" % (key, avail, qty))

        if side == "buy":
            # ★2026-09-25 补齐不可成交过滤（原先只有机会层 risk/fake_signal_flags.py 的 FS-4
            #   flag 做剔除，下单层完全不模拟涨跌停 → 模拟盘会成交现实中买不进的一字板，
            #   与回测口径（bt_runner T+1 open + 一字板过滤）不一致）。
            #   处理方式＝拒单（REJECTED，终态）：模拟盘是"即时成交"模型、无挂单生命周期
            #   （cancel_order 已显式声明无挂单），挂起到下一交易日需要新增撮合循环与新状态，
            #   会改动执行层语义；拒单＝本单未成交，与现实中"一字板买不进"一致，且诚实可追溯。
            _bar = self._bar_get(key)
            _why = unfillable_reason(_bar)
            if _why:
                return BrokerOrder(
                    client_order_id=req.client_order_id, broker_order_id="",
                    code=key, side=side, status=OrderStatus.REJECTED.value,
                    requested_qty=qty, filled_qty=0, filled_price=0.0,
                    message=_why,
                    raw={"reject_code": "PAPER_LIMIT_BOARD_UNFILLABLE",
                         "bar": _bar, "price_date": px_date})
            res = self.acc.buy(key, qty, today, close=px, reason=req.reason or "execution-layer")
        else:
            # ★2026-09-25 补卖出侧不可成交过滤（跌停封死 open≈low 卖不出）：与买入侧**镜像对称**，
            #   判据照搬回测口径（bt_runner `open > low + LIMIT_BOARD_EPS` 才可卖，同一常量同一
            #   表达式，见 unsellable_reason ↔ bt_runner._limit_down_locked，改一处必须改两处）。
            #   处理方式同样＝拒单（REJECTED，终态）：模拟盘即时成交、无挂单生命周期
            #   （cancel_order 已显式声明无挂单），与现实中"跌停封死卖不出"一致；上游
            #   （plan_executor/stop_daemon）按"本单未成交"处置（止损会保持监控并退避重试）。
            _bar = self._bar_get(key)
            _why = unsellable_reason(_bar)
            if _why:
                return BrokerOrder(
                    client_order_id=req.client_order_id, broker_order_id="",
                    code=key, side=side, status=OrderStatus.REJECTED.value,
                    requested_qty=qty, filled_qty=0, filled_price=0.0,
                    message=_why,
                    raw={"reject_code": "PAPER_LIMIT_DOWN_UNFILLABLE",
                         "bar": _bar, "price_date": px_date})
            res = self.acc.sell(key, qty, today, close=px, reason=req.reason or "execution-layer")

        if not res.get("ok"):
            # 模拟盘的业务性拒绝（现金不足/持仓不足/重复下单）
            return BrokerOrder(
                client_order_id=req.client_order_id, broker_order_id="",
                code=key, side=side, status=OrderStatus.REJECTED.value,
                requested_qty=qty, message=str(res.get("msg") or "模拟盘拒绝"),
                raw=res)

        filled_qty = int(res.get("qty") or qty)
        if side == "buy":
            self._today_bought[key] = self._today_bought.get(key, 0) + filled_qty

        return BrokerOrder(
            client_order_id=req.client_order_id,
            broker_order_id="paper-%s-%s" % (today.replace("-", ""), req.client_order_id),
            code=key, side=side, status=OrderStatus.FILLED.value,
            filled_qty=filled_qty, filled_price=px, requested_qty=qty,
            message="模拟盘即时成交（收盘价撮合）",
            raw={**res, "price_date": px_date})

    def cancel_order(self, broker_order_id: str, code: str = "") -> CancelResult:
        """模拟盘即时成交，不存在挂单，因此没有可撤委托。

        这里**显式返回 accepted=False** 而不是假装成功——
        假装成功会让上层把一笔已成交的委托误判为"撤单成功"。
        """
        return CancelResult(
            accepted=False,
            message="模拟盘为即时成交，无可撤委托",
            code="PAPER_NO_RESTING_ORDER",
            raw={"broker_order_id": broker_order_id})

    def query_orders(self, code: str = "") -> List[BrokerOrder]:
        """模拟盘无挂单，返回空表（成交订单已由 place_order 直接落库）。"""
        return []

    def query_positions(self) -> List[Position]:
        out = []
        for p in self.acc.positions():
            key = p.get("code") or ""
            qty = int(p.get("qty") or 0)
            avail = qty
            if self.enforce_t1:
                avail = max(0, qty - self._today_bought_qty(key))
            out.append(Position(code=key, qty=qty, available=avail,
                                avg_cost=float(p.get("avg_cost") or 0.0)))
        return out

    def snapshot(self) -> dict:
        return self.acc.snapshot()


if __name__ == "__main__":
    import os
    import sys
    import tempfile

    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from execution.config import load_execution_config

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    cfg = load_execution_config()

    print("=== paper broker 自测（真实 bars.db 行情）===")
    prov = BarsPriceProvider(adjust="none")
    for c in ("600519.SH", "000001.SZ", "300750.SZ"):
        print("  %-12s -> %s" % (c, prov.get(c)))

    px, dt = prov.get("600519.SH")
    assert px and px > 0, "茅台应能取到价"

    # 用临时库做账户，**绝不触碰生产 data/cache/paper.db**
    # （acc_db_path 必须传：否则 PaperBroker 构造时就会往生产库建表并插入账户行）
    tmp = os.path.join(tempfile.gettempdir(), "paper_broker_test.db")
    acc_tmp = os.path.join(tempfile.gettempdir(), "paper_broker_test_acc.db")
    for _f in (tmp, acc_tmp):
        if os.path.exists(_f):
            os.remove(_f)

    from strategy.paper_account import PaperAccount
    pb = PaperBroker(cfg, store=None, provider=DictPriceProvider({"600519.SH": px}),
                     acc_db_path=acc_tmp)
    assert str(pb.acc.db_path) == acc_tmp, "自测必须使用临时账本，不得写生产库"

    o = pb.place_order(OrderRequest(client_order_id="t1", code="600519", side="buy",
                                    qty=100, price_type=PriceType.MARKET.value,
                                    reason="自测买入"))
    print("  买入           :", o.status, o.filled_qty, o.filled_price)
    assert o.status == OrderStatus.FILLED.value

    # T+1：当日买入不可卖
    try:
        pb.place_order(OrderRequest(client_order_id="t2", code="600519", side="sell",
                                    qty=100, price_type=PriceType.MARKET.value))
        raise AssertionError("T+1 未生效：当日买入竟然可卖")
    except BrokerError as exc:
        print("  T+1 拦截        : PASS（%s）" % exc)

    # 无行情必须失败，不得用 0 成交
    try:
        pb.place_order(OrderRequest(client_order_id="t3", code="999999.SZ", side="buy",
                                    qty=100, price_type=PriceType.MARKET.value))
        raise AssertionError("取不到价却成功下单了")
    except BrokerError as exc:
        print("  无价拒绝下单    : PASS（%s）" % exc)

    print("  撤单            :", pb.cancel_order("x").accepted, pb.cancel_order("x").code)
    assert pb.cancel_order("x").accepted is False, "模拟盘不得假装撤单成功"

    # ★2026-09-25 一字板涨停不可成交（口径同 backtest/bt_runner.py 买入侧）
    lb_acc = os.path.join(tempfile.gettempdir(), "paper_broker_test_lb.db")
    if os.path.exists(lb_acc):
        os.remove(lb_acc)
    prov_lb = DictPriceProvider({"600519.SH": px})
    prov_lb.set_bar("600519.SH", o=px, h=px, l=px, c=px)     # 一字板封板（open≈high）
    pb_lb = PaperBroker(cfg, store=None, provider=prov_lb, acc_db_path=lb_acc)
    o_lb = pb_lb.place_order(OrderRequest(client_order_id="lb1", code="600519", side="buy",
                                          qty=100, price_type=PriceType.MARKET.value))
    print("  一字板拒单      :", o_lb.status, "|", o_lb.message)
    assert o_lb.status == OrderStatus.REJECTED.value, "一字板竟然成交了"
    assert o_lb.raw.get("reject_code") == "PAPER_LIMIT_BOARD_UNFILLABLE"

    # 反例：open<high（未封板）→ 正常成交，证明判定不是"一律拒单"
    lb2_acc = os.path.join(tempfile.gettempdir(), "paper_broker_test_lb2.db")
    if os.path.exists(lb2_acc):
        os.remove(lb2_acc)
    prov_ok = DictPriceProvider({"600519.SH": px})
    prov_ok.set_bar("600519.SH", o=px * 0.99, h=px, l=px * 0.98, c=px)
    pb_ok = PaperBroker(cfg, store=None, provider=prov_ok, acc_db_path=lb2_acc)
    o_ok = pb_ok.place_order(OrderRequest(client_order_id="lb2", code="600519", side="buy",
                                          qty=100, price_type=PriceType.MARKET.value))
    print("  非一字板放行    :", o_ok.status)
    assert o_ok.status == OrderStatus.FILLED.value, "非一字板被误拒: %s" % o_ok.message

    # ★2026-09-25 卖出侧跌停封死不可成交（口径同 backtest/bt_runner.py 卖出侧，镜像对称）
    ld_acc = os.path.join(tempfile.gettempdir(), "paper_broker_test_ld.db")
    if os.path.exists(ld_acc):
        os.remove(ld_acc)
    prov_ld = DictPriceProvider({"600519.SH": px})
    prov_ld.set_bar("600519.SH", o=px * 0.9, h=px * 0.9, l=px * 0.9, c=px * 0.9)   # 跌停封死
    pb_ld = PaperBroker(cfg, store=None, provider=prov_ld, acc_db_path=ld_acc)
    pb_ld.acc.buy("600519.SH", 100, "2020-01-02", close=px)     # 建仓（非今日买入 → 可卖）
    o_ld = pb_ld.place_order(OrderRequest(client_order_id="ld1", code="600519", side="sell",
                                          qty=100, price_type=PriceType.MARKET.value))
    print("  跌停封死拒卖    :", o_ld.status, "|", o_ld.message)
    assert o_ld.status == OrderStatus.REJECTED.value, "跌停封死竟然卖出成交了"
    assert o_ld.raw.get("reject_code") == "PAPER_LIMIT_DOWN_UNFILLABLE"

    # 反例：open>low（未封死）→ 正常放行，证明判定不是"一律拒卖"
    ld2_acc = os.path.join(tempfile.gettempdir(), "paper_broker_test_ld2.db")
    if os.path.exists(ld2_acc):
        os.remove(ld2_acc)
    prov_ok2 = DictPriceProvider({"600519.SH": px})
    prov_ok2.set_bar("600519.SH", o=px * 0.99, h=px, l=px * 0.98, c=px)
    pb_ok2 = PaperBroker(cfg, store=None, provider=prov_ok2, acc_db_path=ld2_acc)
    pb_ok2.acc.buy("600519.SH", 100, "2020-01-02", close=px)
    o_ok2 = pb_ok2.place_order(OrderRequest(client_order_id="ld2", code="600519", side="sell",
                                            qty=100, price_type=PriceType.MARKET.value))
    print("  非封死放行      :", o_ok2.status)
    assert o_ok2.status == OrderStatus.FILLED.value, "未封死被误拒: %s" % o_ok2.message

    print("\n自测 PASS ✅")
    for _f in (acc_tmp, lb_acc, lb2_acc, ld_acc, ld2_acc):
        if os.path.exists(_f):
            os.remove(_f)
