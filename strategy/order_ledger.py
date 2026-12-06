# -*- coding: utf-8 -*-
r"""strategy/order_ledger.py — 订单意图 → 成交 → 对账（最小账本）

═══ 为什么（2026-11-27，QuantDinger 评审 P1-3）═══
QuantDinger 有 `execution_streams`（订单意图/成交快照/PNL 对账）；本仓 paper 只记成交，
没有"意图 id → 成交 → 与持仓对账"的链，出了偏差只能翻日志。
本模块给**最小三表**（SQLite，默认 `data/cache/order_ledger.db`）：
    order_intents(id, ts, strategy, code, side, qty, status, note)
    fills(id, intent_id, ts, code, side, qty, price, fee)
    reconcile_runs(ts, intent_id, status, detail)
`reconcile()` 只做"账实是否一致"的硬事实核对（不猜原因）。

用法（库）：
    con = connect(); init(con)
    iid = new_intent(con, "turn_low", "600519.SH", "buy", 100)
    record_fill(con, iid, 100, 10.0, fee=3.0)
    reconcile(con, {"600519.SH": 100})
"""
from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
DEFAULT_DB = BASE / "data" / "cache" / "order_ledger.db"

DDL = """
CREATE TABLE IF NOT EXISTS order_intents(
  id TEXT PRIMARY KEY, ts TEXT, strategy TEXT, code TEXT, side TEXT,
  qty REAL, status TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS fills(
  id TEXT PRIMARY KEY, intent_id TEXT, ts TEXT, code TEXT, side TEXT,
  qty REAL, price REAL, fee REAL);
CREATE TABLE IF NOT EXISTS reconcile_runs(
  ts TEXT, intent_id TEXT, status TEXT, detail TEXT);
CREATE INDEX IF NOT EXISTS idx_fills_intent ON fills(intent_id);
"""


def connect(path=None) -> sqlite3.Connection:
    p = Path(path) if path else DEFAULT_DB
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(p), timeout=30)
    con.execute("PRAGMA busy_timeout=30000")
    return con


def init(con: sqlite3.Connection) -> None:
    con.executescript(DDL)
    con.commit()


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def new_intent(con, strategy: str, code: str, side: str, qty: float, note: str = "") -> str:
    if qty is None or float(qty) <= 0:
        raise ValueError("qty 必须 > 0")
    iid = "OI" + uuid.uuid4().hex[:16]
    con.execute("INSERT INTO order_intents(id,ts,strategy,code,side,qty,status,note) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (iid, _now(), str(strategy), str(code), str(side), float(qty), "open", str(note)))
    con.commit()
    return iid


def filled_qty(con, intent_id: str) -> float:
    return float(con.execute("SELECT COALESCE(SUM(qty),0) FROM fills WHERE intent_id=?",
                             (intent_id,)).fetchone()[0])


def record_fill(con, intent_id: str, qty: float, price: float, fee: float = 0.0) -> str:
    row = con.execute("SELECT code, side, qty FROM order_intents WHERE id=?", (intent_id,)).fetchone()
    if not row:
        raise KeyError("intent 不存在：%s" % intent_id)
    code, side, iq = row
    if qty is None or float(qty) <= 0:
        raise ValueError("fill qty 必须 > 0")
    fid = "FL" + uuid.uuid4().hex[:16]
    con.execute("INSERT INTO fills(id,intent_id,ts,code,side,qty,price,fee) VALUES (?,?,?,?,?,?,?,?)",
                (fid, intent_id, _now(), code, side, float(qty), float(price), float(fee or 0.0)))
    total = filled_qty(con, intent_id)
    status = "filled" if total >= float(iq) - 1e-9 else "partial"
    con.execute("UPDATE order_intents SET status=? WHERE id=?", (status, intent_id))
    con.commit()
    return fid


def reconcile(con, positions: dict, tolerance: float = 1e-6) -> dict:
    """账实对账：intent 的净成交 vs 传入持仓（code→qty）。返回 {ok, issues}。"""
    pos = {str(k): float(v) for k, v in (positions or {}).items()}
    net = {}
    for code, side, q in con.execute("SELECT code, side, qty FROM fills"):
        sign = -1.0 if str(side).lower() in ("sell", "s") else 1.0
        net[code] = net.get(code, 0.0) + sign * float(q)
    issues = []
    for code in sorted(set(net) | set(pos)):
        a, b = net.get(code, 0.0), pos.get(code, 0.0)
        if abs(a - b) > tolerance:
            issues.append({"code": code, "ledger": round(a, 6), "position": round(b, 6),
                           "reason": "position_missing" if a > b else "position_ghost"})
    ok = not issues
    con.execute("INSERT INTO reconcile_runs(ts,intent_id,status,detail) VALUES (?,?,?,?)",
                (_now(), "", "ok" if ok else "mismatch",
                 ";".join("%s(%s)" % (i["code"], i["reason"]) for i in issues)[:500]))
    con.commit()
    return {"ok": ok, "issues": issues}


def pending(con) -> list:
    return [dict(zip(("id", "ts", "strategy", "code", "side", "qty", "status", "note"), r))
            for r in con.execute("SELECT id,ts,strategy,code,side,qty,status,note "
                                 "FROM order_intents WHERE status IN ('open','partial') "
                                 "ORDER BY ts")]
