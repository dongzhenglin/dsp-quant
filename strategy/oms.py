# -*- coding: utf-8 -*-
r"""strategy/oms.py — 订单管理（OMS）：订单状态机 + 成交 + 持仓冻结/可用

═══ 为什么（2026-11-28，vnpy 评审 P0-1）═══
vnpy 的 `OrderData.status/traded` + `OmsEngine.active_orders` + `PositionData.frozen` 是
"可托管模拟盘"的地基；本仓 `paper_account` 是**收盘价立即全成**，orders 表连 status 都没有，
`order_ledger`（R700）只有意图→成交、没有活动委托/冻结。
本模块补三件事（SQLite，默认 `data/cache/oms.db`）：
  · **订单状态机**：`SUBMITTING → NOTTRADED → PARTTRADED → ALLTRADED`，可 `CANCELLED/REJECTED`；
  · **活动委托**：`active_orders()` = 非终态订单（撤单/全成后自动消失）；
  · **持仓冻结/可用**：买入当日 `frozen`（T+1 不可卖），`release_frozen(date)` 次交易日释放；
    `available = qty - frozen`，卖出时校验可用。

用法：
    con = connect(); init(con)
    oid = submit(con, "demo", "turn_low", "600519.SH", "buy", price=10.0, qty=100)
    fill(con, oid, 40, 10.0, fee=1.2)      # PARTTRADED
    fill(con, oid, 60, 10.1, fee=1.8)      # ALLTRADED
    release_frozen(con, "2026-11-29")
"""
from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
DEFAULT_DB = BASE / "data" / "cache" / "oms.db"

SUBMITTING = "SUBMITTING"
NOTTRADED = "NOTTRADED"
PARTTRADED = "PARTTRADED"
ALLTRADED = "ALLTRADED"
CANCELLED = "CANCELLED"
REJECTED = "REJECTED"
ACTIVE = (SUBMITTING, NOTTRADED, PARTTRADED)

DDL = """
CREATE TABLE IF NOT EXISTS orders(
  order_id TEXT PRIMARY KEY, ts TEXT, account TEXT, strategy TEXT, code TEXT,
  side TEXT, price REAL, qty REAL, status TEXT, traded REAL DEFAULT 0,
  reason TEXT, updated TEXT);
CREATE TABLE IF NOT EXISTS fills(
  fill_id TEXT PRIMARY KEY, order_id TEXT, ts TEXT, code TEXT, side TEXT,
  price REAL, qty REAL, fee REAL);
CREATE TABLE IF NOT EXISTS positions(
  account TEXT, code TEXT, qty REAL DEFAULT 0, frozen REAL DEFAULT 0,
  avg_cost REAL DEFAULT 0, last_buy_date TEXT, PRIMARY KEY(account, code));
CREATE INDEX IF NOT EXISTS idx_oms_fills_order ON fills(order_id);
"""


def connect(path=None) -> sqlite3.Connection:
    p = Path(path) if path else DEFAULT_DB
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(p), timeout=30)
    con.execute("PRAGMA busy_timeout=30000")
    return con


def init(con) -> None:
    con.executescript(DDL)
    con.commit()


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _get(con, oid: str):
    row = con.execute("SELECT order_id, account, strategy, code, side, price, qty, status, traded "
                      "FROM orders WHERE order_id=?", (oid,)).fetchone()
    if not row:
        raise KeyError("order 不存在：%s" % oid)
    return row


def submit(con, account: str, strategy: str, code: str, side: str, price: float, qty: float,
           status: str = NOTTRADED) -> str:
    if float(qty) <= 0:
        raise ValueError("qty 必须 > 0")
    side = str(side).lower()
    if side not in ("buy", "sell"):
        raise ValueError("side 必须是 buy/sell")
    oid = "OD" + uuid.uuid4().hex[:16]
    now = _now()
    con.execute("INSERT INTO orders(order_id,ts,account,strategy,code,side,price,qty,status,traded,"
                "reason,updated) VALUES (?,?,?,?,?,?,?,?,?,0,'',?)",
                (oid, now, str(account), str(strategy), str(code), side, float(price), float(qty),
                 str(status), now))
    con.commit()
    return oid


def active_orders(con, account: str | None = None) -> list:
    q = ("SELECT order_id, ts, account, strategy, code, side, price, qty, status, traded "
         "FROM orders WHERE status IN (?,?,?)")
    args = list(ACTIVE)
    if account:
        q += " AND account=?"
        args.append(account)
    q += " ORDER BY ts, order_id"
    return [dict(zip(("order_id", "ts", "account", "strategy", "code", "side", "price",
                      "qty", "status", "traded"), r)) for r in con.execute(q, args)]


def cancel(con, oid: str, reason: str = "user") -> bool:
    row = _get(con, oid)
    if row[7] not in ACTIVE:
        return False
    con.execute("UPDATE orders SET status=?, reason=?, updated=? WHERE order_id=?",
                (CANCELLED, str(reason), _now(), oid))
    con.commit()
    return True


def reject(con, oid: str, reason: str) -> None:
    _get(con, oid)
    con.execute("UPDATE orders SET status=?, reason=?, updated=? WHERE order_id=?",
                (REJECTED, str(reason), _now(), oid))
    con.commit()


def fill(con, oid: str, qty: float, price: float, fee: float = 0.0) -> str:
    row = _get(con, oid)
    oid_, account, strategy, code, side, oprice, oqty, status, traded = row
    if status not in ACTIVE:
        raise ValueError("订单非活动状态，不能成交：%s(%s)" % (oid, status))
    q = float(qty)
    if q <= 0:
        raise ValueError("fill qty 必须 > 0")
    if float(traded) + q > float(oqty) + 1e-9:
        raise ValueError("超量成交：已成交 %s + %s > 委托 %s" % (traded, q, oqty))
    pos = con.execute("SELECT qty, frozen, avg_cost, last_buy_date FROM positions "
                      "WHERE account=? AND code=?", (account, code)).fetchone()
    pq, pf, pac, pdate = pos if pos else (0.0, 0.0, 0.0, None)
    px = float(price)
    if side == "buy":
        new_qty = pq + q
        pac = (pac * pq + px * q) / new_qty if new_qty > 0 else px
        pq, pf, pdate = new_qty, pf + q, _now()[:10]
    else:
        if q > pq - pf + 1e-9:
            raise ValueError("可用不足：可卖 %s < %s" % (pq - pf, q))
        pq -= q
    con.execute("INSERT OR REPLACE INTO positions(account,code,qty,frozen,avg_cost,last_buy_date) "
                "VALUES (?,?,?,?,?,?)", (account, code, pq, pf, pac, pdate))
    fid = "FL" + uuid.uuid4().hex[:16]
    con.execute("INSERT INTO fills(fill_id,order_id,ts,code,side,price,qty,fee) VALUES (?,?,?,?,?,?,?,?)",
                (fid, oid, _now(), code, side, px, q, float(fee or 0.0)))
    total = float(traded) + q
    st = ALLTRADED if total >= float(oqty) - 1e-9 else PARTTRADED
    con.execute("UPDATE orders SET traded=?, status=?, updated=? WHERE order_id=?",
                (total, st, _now(), oid))
    con.commit()
    return fid


def release_frozen(con, date: str) -> int:
    """次交易日释放 T+1 冻结（last_buy_date < date 的持仓）。返回释放的持仓数。"""
    cur = con.execute("UPDATE positions SET frozen=0 WHERE last_buy_date IS NOT NULL "
                      "AND last_buy_date < ?", (str(date)[:10],))
    con.commit()
    return int(cur.rowcount or 0)


def positions(con, account: str) -> list:
    out = []
    for code, qty, frozen, avg_cost, d in con.execute(
            "SELECT code,qty,frozen,avg_cost,last_buy_date FROM positions WHERE account=? ORDER BY code",
            (account,)):
        out.append({"account": account, "code": code, "qty": float(qty), "frozen": float(frozen),
                    "available": float(qty) - float(frozen), "avg_cost": float(avg_cost),
                    "last_buy_date": d})
    return out
