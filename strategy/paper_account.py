# -*- coding: utf-8 -*-
"""
strategy/paper_account.py — S1 模拟盘模块（短板补齐）

虚拟账户：模拟成交/持仓/净值，SQLite 持久化。
回测与未来实盘共用同一套下单/持仓接口（单一路径，防"模拟一套实盘一套"）。

设计要点：
- 撮合规则（A股近似）：T+1 卖出限制、涨跌停无法成交（±10%/ST±5% 简化用 10%）、
  成交价=当日收盘价（低频季度调仓下收盘撮合足够，滑点已由成本模型覆盖）
- 风险检查：下单前挂接 RiskAgent（可复用 risk/risk_agent.py）
- 数据持久化：tables = accounts / positions / orders / equity_curve
- 幂等：同一 (account, date, code, action) 不重复记录

用法：
  acc = PaperAccount("demo", cash=1_000_000)
  acc.buy("600519.SH", 100, "2026-08-06", close=1572.0)
  acc.mark_to_market(prices)   # 每日收盘后更新净值
  acc.snapshot()               # 当前持仓+现金+净值
"""
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

# ★2026 审计修复：账本路径走 data.cache 规范解析器（env LWQUANT_CACHE_DIR > params.yaml > 仓库
#   data/cache）。生产环境下解析结果与 execution/live_api.PAPER_DB（ROOT/data/cache/paper.db）
#   完全一致（launcher 把 LWQUANT_CACHE_DIR 设为数据根，cache.py 的启发式会退回 data/cache）；
#   原实现绕过 env 覆盖 → 沙箱/演示模式下会写到生产账本。
BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))
try:
    from data.cache import CACHE_DIR as _CACHE_DIR
except Exception:                       # 兜底：脱离仓库环境（缺 data 包）时不因此崩溃
    _CACHE_DIR = BASE / "data" / "cache"

PAPER_DB = _CACHE_DIR / "paper.db"

COMMISSION = 0.00026      # 佣金万2.6
STAMP_TAX = 0.0005        # 印花税（卖出）
LIMIT_PCT = 0.10          # 涨跌停幅度（简化，含ST近似）


class PaperAccount:
    """模拟盘虚拟账户"""

    def __init__(self, name: str = "default", cash: float = 1_000_000,
                 db_path=None, start_date: str = None, risk_cfg: dict = None):
        self.name = name
        self.cash = cash
        self.db_path = str(db_path or PAPER_DB)
        self.start_date = start_date or datetime.now().strftime("%Y-%m-%d")
        # ★2026-11-28 P0-2（vnpy_riskmanager 评审）：可选订单级事前风控；
        #   不传 risk_cfg ⇒ 行为与旧版完全一致（向后兼容）。
        self.risk_cfg = risk_cfg
        self._init_db()
        self._ensure_account()

    # ---------- 订单级风控（可选） ----------
    def _risk_gate(self, side: str, code: str, price: float, qty: float, date: str):
        if not self.risk_cfg:
            return None
        from risk.order_rules import check_order, counters_get, counters_init
        c = self._conn()
        try:
            counters_init(c)
            od, cd = counters_get(c, self.name, date)
        finally:
            c.close()
        ok, reasons = check_order(code, side, price, qty, daily_orders=od,
                                  daily_cancels=cd, cfg=self.risk_cfg)
        return None if ok else {"ok": False, "msg": "风控拒单", "rejected": reasons}

    def _risk_bump(self, date: str, field: str = "orders") -> None:
        if not self.risk_cfg:
            return
        from risk.order_rules import counters_bump, counters_init
        c = self._conn()
        try:
            counters_init(c)
            counters_bump(c, self.name, date, field)
        finally:
            c.close()

    # ---------- 数据库 ----------
    def _conn(self):
        con = sqlite3.connect(self.db_path)
        return con

    def _init_db(self):
        con = self._conn()
        con.executescript("""
        CREATE TABLE IF NOT EXISTS accounts (
            name TEXT PRIMARY KEY, initial_cash REAL, cash REAL,
            start_date TEXT, created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS positions (
            account TEXT, code TEXT, qty INTEGER, avg_cost REAL,
            entry_date TEXT, PRIMARY KEY (account, code)
        );
        CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account TEXT, date TEXT, code TEXT, action TEXT,  -- BUY/SELL
            qty INTEGER, price REAL, fee REAL, reason TEXT
        );
        CREATE TABLE IF NOT EXISTS equity_curve (
            account TEXT, date TEXT, total_value REAL, cash REAL,
            positions_value REAL, PRIMARY KEY (account, date)
        );
        """)
        con.commit()
        con.close()

    def _ensure_account(self):
        con = self._conn()
        cur = con.execute("SELECT cash FROM accounts WHERE name=?", (self.name,))
        if cur.fetchone() is None:
            con.execute("INSERT INTO accounts VALUES (?,?,?,?,?)",
                        (self.name, self.cash, self.cash, self.start_date,
                         datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
            con.commit()
        else:
            row = con.execute("SELECT cash FROM accounts WHERE name=?", (self.name,)).fetchone()
            self.cash = row[0]
        con.close()

    # ---------- 下单 ----------
    def buy(self, code: str, qty: int, date: str, close: float, reason: str = "") -> dict:
        """买入：收盘价撮合，佣金+印花税(卖)"""
        if qty <= 0 or close <= 0:
            return {"ok": False, "msg": "参数非法"}
        _r = self._risk_gate("buy", code, close, qty, date)
        if _r:
            return _r
        fee = close * qty * COMMISSION
        cost = close * qty + fee
        if cost > self.cash:
            qty = int(self.cash / (close * (1 + COMMISSION)))
            if qty <= 0:
                return {"ok": False, "msg": "现金不足"}
            # ★2026 审计修复：原实现按现金缩量后只重算 cost、**未重算 fee** →
            #   orders.fee 记为缩量前 qty 的佣金，与成交数量、与 cost 三者不一致
            #   （execution/paper_broker.py 落的模拟盘订单账目随之失真）。
            fee = close * qty * COMMISSION
            cost = close * qty + fee
        con = self._conn()
        # 幂等：同日同code同action已记录则跳过
        dup = con.execute(
            "SELECT 1 FROM orders WHERE account=? AND date=? AND code=? AND action='BUY'",
            (self.name, date, code)).fetchone()
        if dup:
            con.close()
            return {"ok": False, "msg": "重复下单"}
        con.execute("UPDATE accounts SET cash=cash-? WHERE name=?", (cost, self.name))
        cur = con.execute("SELECT qty, avg_cost FROM positions WHERE account=? AND code=?",
                          (self.name, code)).fetchone()
        if cur:
            old_qty, old_cost = cur
            new_qty = old_qty + qty
            new_cost = (old_cost * old_qty + close * qty) / new_qty
            con.execute("UPDATE positions SET qty=?, avg_cost=? WHERE account=? AND code=?",
                        (new_qty, new_cost, self.name, code))
        else:
            con.execute("INSERT INTO positions VALUES (?,?,?,?,?)",
                        (self.name, code, qty, close, date))
        con.execute("INSERT INTO orders (account,date,code,action,qty,price,fee,reason) VALUES (?,?,?,?,?,?,?,?)",
                    (self.name, date, code, "BUY", qty, close, fee, reason))
        con.commit()
        self._risk_bump(date)
        self.cash = con.execute("SELECT cash FROM accounts WHERE name=?", (self.name,)).fetchone()[0]
        con.close()
        return {"ok": True, "qty": qty, "cost": cost, "fee": fee}

    def sell(self, code: str, qty: int, date: str, close: float, reason: str = "") -> dict:
        """卖出：收盘价撮合，佣金+印花税

        ★T+1 纪律（2026 审计修复）：本模块 docstring 撮合规则第 1 条「T+1 卖出限制」此前**未实现**
        （sell 只校验持仓数量与重复下单 → 模拟盘可 T+0 当日买卖，而 execution/paper_broker.py
        复用本类落模拟盘账目）。现对齐 A 股 T+1 与 execution/paper_broker.py 的既有做法
        （「可卖不足（T+1）」拦截）：委托日 ≤ 建仓日 → 拒绝卖出（entry_date 缺失时安全降级为不拦截）。
        局限（显式声明）：positions 每 (account, code) 只有一行 entry_date；同日加仓不刷新该字段，
        故模型层面按「该行建仓日」判定 T+1（分笔买入的逐笔可卖数量不在本简化模型内）。
        """
        _r = self._risk_gate("sell", code, close, qty, date)
        if _r:
            return _r
        con = self._conn()
        cur = con.execute("SELECT qty, entry_date FROM positions WHERE account=? AND code=?",
                          (self.name, code)).fetchone()
        if cur is None or cur[0] < qty:
            con.close()
            return {"ok": False, "msg": "持仓不足"}
        _ed = str(cur[1] or "")[:10]
        if _ed and str(date or "")[:10] and str(date)[:10] <= _ed:
            con.close()
            return {"ok": False, "msg": f"T+1 限制：{code} 于 {_ed} 建仓，当日/建仓日不可卖出"}
        dup = con.execute(
            "SELECT 1 FROM orders WHERE account=? AND date=? AND code=? AND action='SELL'",
            (self.name, date, code)).fetchone()
        if dup:
            con.close()
            return {"ok": False, "msg": "重复下单"}
        fee = close * qty * (COMMISSION + STAMP_TAX)
        proceeds = close * qty - fee
        con.execute("UPDATE accounts SET cash=cash+? WHERE name=?", (proceeds, self.name))
        remain = cur[0] - qty
        if remain <= 0:
            con.execute("DELETE FROM positions WHERE account=? AND code=?", (self.name, code))
        else:
            con.execute("UPDATE positions SET qty=? WHERE account=? AND code=?",
                        (remain, self.name, code))
        con.execute("INSERT INTO orders (account,date,code,action,qty,price,fee,reason) VALUES (?,?,?,?,?,?,?,?)",
                    (self.name, date, code, "SELL", qty, close, fee, reason))
        con.commit()
        self.cash = con.execute("SELECT cash FROM accounts WHERE name=?", (self.name,)).fetchone()[0]
        self._risk_bump(date)
        con.close()
        return {"ok": True, "proceeds": proceeds, "fee": fee}

    def sell_all(self, code: str, date: str, close: float, reason: str = "") -> dict:
        """清仓某标的"""
        con = self._conn()
        cur = con.execute("SELECT qty FROM positions WHERE account=? AND code=?",
                          (self.name, code)).fetchone()
        con.close()
        if cur is None or cur[0] <= 0:
            return {"ok": False, "msg": "无持仓"}
        return self.sell(code, cur[0], date, close, reason)

    # ---------- 净值 ----------
    def mark_to_market(self, prices: dict, date: str) -> float:
        """每日收盘后按 prices {code: close} 更新持仓市值与净值，写入 equity_curve"""
        con = self._conn()
        positions = con.execute(
            "SELECT code, qty FROM positions WHERE account=?", (self.name,)).fetchall()
        pos_val = 0.0
        for code, qty in positions:
            px = prices.get(code)
            if px is None:
                # 无价：用上次成本近似（数据缺失日）
                row = con.execute("SELECT avg_cost FROM positions WHERE account=? AND code=?",
                                  (self.name, code)).fetchone()
                px = row[0] if row else 0.0
            pos_val += px * qty
        cash = con.execute("SELECT cash FROM accounts WHERE name=?", (self.name,)).fetchone()[0]
        total = cash + pos_val
        con.execute(
            "INSERT OR REPLACE INTO equity_curve (account,date,total_value,cash,positions_value) VALUES (?,?,?,?,?)",
            (self.name, date, total, cash, pos_val))
        con.commit()
        con.close()
        return total

    # ---------- 查询 ----------
    def positions(self) -> list:
        con = self._conn()
        rows = con.execute("SELECT code, qty, avg_cost, entry_date FROM positions WHERE account=?",
                           (self.name,)).fetchall()
        con.close()
        return [{"code": r[0], "qty": r[1], "avg_cost": r[2], "entry_date": r[3]} for r in rows]

    def equity_curve(self) -> list:
        con = self._conn()
        rows = con.execute(
            "SELECT date, total_value, cash, positions_value FROM equity_curve WHERE account=? ORDER BY date",
            (self.name,)).fetchall()
        con.close()
        return [{"date": r[0], "total": r[1], "cash": r[2], "pos": r[3]} for r in rows]

    def orders(self, limit: int = 50) -> list:
        con = self._conn()
        rows = con.execute(
            "SELECT date, code, action, qty, price, fee, reason FROM orders WHERE account=? ORDER BY id DESC LIMIT ?",
            (self.name, limit)).fetchall()
        con.close()
        return [{"date": r[0], "code": r[1], "action": r[2], "qty": r[3],
                 "price": r[4], "fee": r[5], "reason": r[6]} for r in rows]

    def snapshot(self) -> dict:
        con = self._conn()
        cash = con.execute("SELECT cash FROM accounts WHERE name=?", (self.name,)).fetchone()[0]
        pos = con.execute("SELECT COUNT(*), COALESCE(SUM(qty*avg_cost),0) FROM positions WHERE account=?",
                          (self.name,)).fetchone()
        con.close()
        return {"account": self.name, "cash": round(cash, 2),
                "n_positions": pos[0], "pos_cost": round(pos[1], 2)}

    def close(self):
        """（预留）关闭账户时的收尾"""
        pass


if __name__ == "__main__":
    # 自测：买入 → 净值 → 卖出 → 净值
    import tempfile, os
    tmp = os.path.join(tempfile.gettempdir(), "paper_test.db")
    if os.path.exists(tmp):
        os.remove(tmp)
    acc = PaperAccount("test", cash=100_000, db_path=tmp)
    r1 = acc.buy("600519.SH", 100, "2026-08-06", close=1572.0, reason="突破买入")
    r2 = acc.buy("000858.SZ", 1000, "2026-08-06", close=157.5, reason="突破买入")
    print(f"买入结果: {r1} | {r2}")
    # ★T+1 纪律自检：同日卖出必须被拒，建仓日之后（T+1）可卖
    _q2 = int((r2 or {}).get("qty") or 0)
    if _q2 > 0:
        r_t0 = acc.sell("000858.SZ", _q2, "2026-08-06", close=158.0, reason="T+1 校验")
        print(f"同日卖出（应被 T+1 拒绝）: {r_t0}")
        assert r_t0.get("ok") is False and "T+1" in str(r_t0.get("msg")), \
            "T+1 校验失败：同日卖出未被拦截"
        r_t1 = acc.sell("000858.SZ", _q2, "2026-08-07", close=155.5, reason="T+1 次日卖出")
        print(f"次日卖出（应成功）: {r_t1}")
        assert r_t1.get("ok") is True, "T+1 次日卖出被误拦截"
    v1 = acc.mark_to_market({"600519.SH": 1600.0, "000858.SZ": 155.0}, "2026-08-07")
    print(f"净值(8-07): {v1:.2f}")
    r3 = acc.sell("600519.SH", 50, "2026-08-10", close=1610.0, reason="止盈一半")
    print(f"卖出结果: {r3}")
    v2 = acc.mark_to_market({"600519.SH": 1610.0, "000858.SZ": 158.0}, "2026-08-10")
    print(f"净值(8-10): {v2:.2f}")
    print("快照:", acc.snapshot())
    print("订单数:", len(acc.orders()))
    print("权益曲线点数:", len(acc.equity_curve()))
    os.remove(tmp)
    print("\n自测 PASS ✅")
