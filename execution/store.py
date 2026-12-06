# -*- coding: utf-8 -*-
"""
execution/store.py — 执行层持久化（SQLite）

为什么不用 JSON：订单/计划/止损状态必须能扛住进程崩溃与断电。
JSON 全量重写在崩溃窗口里会丢状态或写坏文件；SQLite 的单条 UPDATE 是原子的。
（审计中发现原实现用 JSON + 内存集合做幂等，重启后幂等失效，此处即为其修正。）

表清单：
  exec_orders  订单生命周期（含撤单/复用尝试次数）
  exec_plans   计划幂等登记（**持久化**，重启后仍生效）
  exec_events  事件流水（审计与排障）
  exec_alerts  告警（止损失败等，**不静默**）
  exec_stops   止损监控状态（含重试与水位）

设计要点：
- 每次操作独立连接 + WAL，避免长事务锁库
- 所有写入是 UPSERT，重复调用安全
- 与策略/风控表分离（独立 execution.db），互不干扰
"""
import json
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import sys
# ★2026-09-25：本机控制台默认 GBK，直接 print emoji 会 UnicodeEncodeError（退出码 1）
#   → 统一强制 UTF-8（惯例同 scripts/install_tasks.py:26-30）；不删 emoji（它们写入 JSON/前端可见文案）。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

#: 执行层数据库（与 paper.db / bars.db 等同级，遵循 data/cache/*.db 约定）
ROOT = Path(__file__).resolve().parent.parent


def _exec_cache_dir() -> Path:
    """缓存目录：优先走 data/cache.py 的规范解析器（保留 LWQUANT_CACHE_DIR 演示模式覆盖），
    不可用时回退仓库标准路径 <repo>/data/cache。
    ★2026-09-25 修复：原先硬编码 ROOT/"data"/"cache" → 演示模式（LWQUANT_CACHE_DIR 指向
    合成数据目录）下其余模块读演示库、执行层仍读写仓库真实账本，同一环境两套数据。"""
    try:
        from data.cache import CACHE_DIR as _CD
        return Path(_CD)
    except Exception:
        return ROOT / "data" / "cache"


DB_PATH = _exec_cache_dir() / "execution.db"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS exec_orders (
    client_order_id  TEXT PRIMARY KEY,
    plan_id          TEXT,
    code             TEXT,
    side             TEXT,
    qty              INTEGER,
    price_type       INTEGER,
    price            REAL,
    status           TEXT,
    filled_qty       INTEGER DEFAULT 0,
    filled_price     REAL    DEFAULT 0,
    broker_order_id  TEXT,
    cancel_attempts  INTEGER DEFAULT 0,
    created_at       TEXT,
    updated_at       TEXT,
    last_error       TEXT,
    execution_meta   TEXT
);
CREATE INDEX IF NOT EXISTS idx_exec_orders_status ON exec_orders (status);
CREATE INDEX IF NOT EXISTS idx_exec_orders_plan   ON exec_orders (plan_id);

CREATE TABLE IF NOT EXISTS exec_plans (
    plan_id      TEXT PRIMARY KEY,
    status       TEXT,
    account      TEXT,
    source       TEXT,
    n_orders     INTEGER DEFAULT 0,
    created_at   TEXT,
    finished_at  TEXT,
    report_json  TEXT
);

CREATE TABLE IF NOT EXISTS exec_events (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    ts               TEXT,
    kind             TEXT,
    client_order_id  TEXT,
    plan_id          TEXT,
    message          TEXT
);
CREATE INDEX IF NOT EXISTS idx_exec_events_ts ON exec_events (ts);

CREATE TABLE IF NOT EXISTS exec_alerts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         TEXT,
    level      TEXT,
    kind       TEXT,
    code       TEXT,
    message    TEXT,
    resolved   INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_exec_alerts_open ON exec_alerts (resolved, ts);

CREATE TABLE IF NOT EXISTS exec_stops (
    code              TEXT PRIMARY KEY,
    account           TEXT,
    entry_price       REAL,
    qty               INTEGER,
    enabled           INTEGER DEFAULT 1,
    state             TEXT,
    peak_price        REAL,
    exit_attempts     INTEGER DEFAULT 0,
    next_retry_at     REAL DEFAULT 0,
    last_error        TEXT,
    plan_id           TEXT,
    otype             TEXT,
    pivot_price       REAL,
    score             REAL,
    entry_date        TEXT,
    last_checked_at   REAL DEFAULT 0,
    last_skip_reason  TEXT,
    created_at        TEXT,
    updated_at        TEXT,
    extra_json        TEXT
);
CREATE INDEX IF NOT EXISTS idx_exec_stops_enabled ON exec_stops (enabled, state);
"""

#: 增量迁移：老库缺失的列在此补齐（SQLite 不支持 ADD COLUMN IF NOT EXISTS，故先查后加）
_STOP_COLUMN_MIGRATIONS = (
    ("otype", "TEXT"),
    ("pivot_price", "REAL"),
    ("score", "REAL"),
    ("entry_date", "TEXT"),
    ("last_checked_at", "REAL DEFAULT 0"),
    ("last_skip_reason", "TEXT"),
)


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


class ExecutionStore:
    """执行层数据访问对象。所有方法线程安全（每次调用独立连接）。"""

    def __init__(self, db_path: Optional[str] = None):
        self.db_path = str(db_path or DB_PATH)
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self.ensure_schema()

    # ---------- 连接 ----------
    @contextmanager
    def _conn(self):
        con = sqlite3.connect(self.db_path, timeout=15.0)
        con.row_factory = sqlite3.Row
        try:
            con.execute("PRAGMA journal_mode=WAL")
            yield con
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()

    def ensure_schema(self) -> None:
        with self._conn() as con:
            con.executescript(_SCHEMA)
            self._migrate(con)

    @staticmethod
    def _migrate(con) -> None:
        """补齐老库缺失的列。幂等：已存在则跳过。"""
        try:
            have = {r[1] for r in con.execute("PRAGMA table_info(exec_stops)")}
        except Exception:
            return
        for col, decl in _STOP_COLUMN_MIGRATIONS:
            if col not in have:
                try:
                    con.execute("ALTER TABLE exec_stops ADD COLUMN %s %s" % (col, decl))
                except Exception:
                    pass

    # ---------- 订单 ----------
    def upsert_order(self, rec: Dict[str, Any]) -> None:
        """写入/更新一笔订单。缺失字段沿用库中已有值（不覆盖成 NULL）。"""
        meta = rec.get("execution_meta")
        if isinstance(meta, (dict, list)):
            meta = json.dumps(meta, ensure_ascii=False)
        row = {
            "client_order_id": rec.get("client_order_id"),
            "plan_id": rec.get("plan_id"),
            "code": rec.get("code"),
            "side": rec.get("side"),
            "qty": rec.get("qty"),
            "price_type": rec.get("price_type"),
            "price": rec.get("price"),
            "status": rec.get("status"),
            "filled_qty": rec.get("filled_qty"),
            "filled_price": rec.get("filled_price"),
            "broker_order_id": rec.get("broker_order_id"),
            "cancel_attempts": rec.get("cancel_attempts"),
            "last_error": rec.get("last_error"),
            "execution_meta": meta,
        }
        with self._conn() as con:
            con.execute(
                """
                INSERT INTO exec_orders
                    (client_order_id, plan_id, code, side, qty, price_type, price,
                     status, filled_qty, filled_price, broker_order_id,
                     cancel_attempts, created_at, updated_at, last_error, execution_meta)
                VALUES (:client_order_id, :plan_id, :code, :side, :qty, :price_type, :price,
                        :status, COALESCE(:filled_qty,0), COALESCE(:filled_price,0),
                        :broker_order_id, COALESCE(:cancel_attempts,0), :created_at, :updated_at,
                        :last_error, :execution_meta)
                ON CONFLICT(client_order_id) DO UPDATE SET
                    status          = COALESCE(excluded.status, exec_orders.status),
                    filled_qty      = COALESCE(excluded.filled_qty, exec_orders.filled_qty),
                    filled_price    = CASE WHEN excluded.filled_price > 0
                                           THEN excluded.filled_price ELSE exec_orders.filled_price END,
                    broker_order_id = COALESCE(NULLIF(excluded.broker_order_id,''),
                                               exec_orders.broker_order_id),
                    cancel_attempts = COALESCE(excluded.cancel_attempts, exec_orders.cancel_attempts),
                    last_error      = COALESCE(excluded.last_error, exec_orders.last_error),
                    execution_meta  = COALESCE(excluded.execution_meta, exec_orders.execution_meta),
                    updated_at      = excluded.updated_at
                """,
                {**row, "created_at": rec.get("created_at") or now_iso(),
                 "updated_at": now_iso()},
            )

    def get_order(self, client_order_id: str) -> Optional[dict]:
        with self._conn() as con:
            r = con.execute("SELECT * FROM exec_orders WHERE client_order_id=?",
                            (client_order_id,)).fetchone()
        return dict(r) if r else None

    def list_orders(self, status: Optional[str] = None, limit: int = 100) -> List[dict]:
        sql = "SELECT * FROM exec_orders"
        args: tuple = ()
        if status:
            sql += " WHERE status=?"
            args = (status,)
        sql += " ORDER BY updated_at DESC LIMIT ?"
        with self._conn() as con:
            rows = con.execute(sql, args + (int(limit),)).fetchall()
        return [dict(r) for r in rows]

    def list_orders_in_statuses(self, statuses: List[str], limit: int = 500) -> List[dict]:
        if not statuses:
            return []
        marks = ",".join("?" for _ in statuses)
        with self._conn() as con:
            rows = con.execute(
                "SELECT * FROM exec_orders WHERE status IN (%s) "
                "ORDER BY created_at ASC LIMIT ?" % marks,
                tuple(statuses) + (int(limit),)).fetchall()
        return [dict(r) for r in rows]

    def bump_cancel_attempts(self, client_order_id: str, err: str = "") -> int:
        """撤单尝试次数 +1，返回新值。"""
        with self._conn() as con:
            con.execute(
                "UPDATE exec_orders SET cancel_attempts = COALESCE(cancel_attempts,0)+1, "
                "updated_at=?, last_error=? WHERE client_order_id=?",
                (now_iso(), err or None, client_order_id))
            r = con.execute("SELECT cancel_attempts FROM exec_orders WHERE client_order_id=?",
                            (client_order_id,)).fetchone()
        return int(r["cancel_attempts"]) if r else 0

    # ---------- 计划（持久化幂等，修正项 C5） ----------
    def register_plan(self, plan_id: str, account: str = "", source: str = "",
                      n_orders: int = 0) -> bool:
        """登记计划。返回 True=首次登记（可执行），False=已存在（重复，必须跳过）。

        这是**持久化**幂等：进程重启后依然生效。
        """
        if not plan_id:
            return False
        with self._conn() as con:
            cur = con.execute(
                "INSERT INTO exec_plans (plan_id, status, account, source, n_orders, created_at) "
                "VALUES (?,?,?,?,?,?) ON CONFLICT(plan_id) DO NOTHING",
                (plan_id, "registered", account, source, int(n_orders), now_iso()))
            return cur.rowcount > 0

    def is_plan_known(self, plan_id: str) -> bool:
        with self._conn() as con:
            r = con.execute("SELECT 1 FROM exec_plans WHERE plan_id=?", (plan_id,)).fetchone()
        return r is not None

    def finish_plan(self, plan_id: str, status: str, report: Optional[dict] = None) -> None:
        with self._conn() as con:
            con.execute(
                "UPDATE exec_plans SET status=?, finished_at=?, report_json=? WHERE plan_id=?",
                (status, now_iso(),
                 json.dumps(report, ensure_ascii=False) if report else None, plan_id))

    def get_plan(self, plan_id: str) -> Optional[dict]:
        with self._conn() as con:
            r = con.execute("SELECT * FROM exec_plans WHERE plan_id=?", (plan_id,)).fetchone()
        return dict(r) if r else None

    # ---------- 事件 / 告警 ----------
    def log_event(self, kind: str, message: str = "", client_order_id: str = "",
                  plan_id: str = "") -> None:
        with self._conn() as con:
            con.execute(
                "INSERT INTO exec_events (ts, kind, client_order_id, plan_id, message) "
                "VALUES (?,?,?,?,?)",
                (now_iso(), kind, client_order_id or None, plan_id or None, message))

    def list_events(self, limit: int = 100) -> List[dict]:
        with self._conn() as con:
            rows = con.execute(
                "SELECT * FROM exec_events ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
        return [dict(r) for r in rows]

    def raise_alert(self, level: str, kind: str, message: str,
                    code: str = "", max_chars: int = 800) -> int:
        """写告警。返回告警 id。超长消息截断，避免把库写爆。"""
        msg = str(message or "")
        if max_chars and len(msg) > max_chars:
            msg = msg[:max_chars] + "…(已截断)"
        with self._conn() as con:
            cur = con.execute(
                "INSERT INTO exec_alerts (ts, level, kind, code, message) VALUES (?,?,?,?,?)",
                (now_iso(), str(level or "warning"), str(kind or ""), code or None, msg))
            return int(cur.lastrowid or 0)

    def list_alerts(self, limit: int = 100, unresolved_only: bool = False) -> List[dict]:
        sql = "SELECT * FROM exec_alerts"
        if unresolved_only:
            sql += " WHERE resolved=0"
        sql += " ORDER BY id DESC LIMIT ?"
        with self._conn() as con:
            rows = con.execute(sql, (int(limit),)).fetchall()
        return [dict(r) for r in rows]

    def resolve_alerts(self, code: str, kind: str = "") -> int:
        sql = "UPDATE exec_alerts SET resolved=1 WHERE code=? AND resolved=0"
        args: tuple = (code,)
        if kind:
            sql += " AND kind=?"
            args = (code, kind)
        with self._conn() as con:
            cur = con.execute(sql, args)
            return int(cur.rowcount or 0)

    # ---------- 止损监控状态 ----------
    def upsert_stop(self, rec: Dict[str, Any]) -> None:
        """写入/更新一条止损监控。

        关键语义（防"静默状态错乱"）：
        - 未显式传 enabled/state 时，**保留库中现有值**，不得回落成默认而
          把「已失效」的监控悄悄重新启用，也不得把 state 重置回 watching。
        - peak_price 只升不降（移动止损水位）。
        - last_error 允许显式清空（成功时传 None 即清）。
        """
        extra = rec.get("extra")
        if isinstance(extra, (dict, list)):
            extra = json.dumps(extra, ensure_ascii=False)

        enabled_param = None
        if "enabled" in rec and rec["enabled"] is not None:
            enabled_param = 1 if rec["enabled"] else 0

        with self._conn() as con:
            con.execute(
                """
                INSERT INTO exec_stops
                    (code, account, entry_price, qty, enabled, state, peak_price,
                     exit_attempts, next_retry_at, last_error, plan_id,
                     otype, pivot_price, score, entry_date,
                     created_at, updated_at, extra_json)
                VALUES (:code,:account,:entry_price,:qty,
                        COALESCE(:enabled,1), COALESCE(:state,'watching'),:peak_price,
                        :exit_attempts,:next_retry_at,:last_error,:plan_id,
                        :otype,:pivot_price,:score,:entry_date,
                        :created_at,:updated_at,:extra_json)
                ON CONFLICT(code) DO UPDATE SET
                    account       = COALESCE(excluded.account, exec_stops.account),
                    entry_price   = COALESCE(excluded.entry_price, exec_stops.entry_price),
                    qty           = COALESCE(excluded.qty, exec_stops.qty),
                    -- 注意：这里必须用**绑定参数**判断"是否显式传值"，
                    -- 不能用 excluded.enabled：INSERT 的 VALUES 已把 NULL 换成
                    -- COALESCE(:enabled,1)=1，excluded 里恒为 1，
                    -- 会把刚被置为 0（已解除监控）的行又改回 1，属静默状态错乱。
                    enabled       = CASE WHEN :enabled IS NULL
                                         THEN exec_stops.enabled ELSE :enabled END,
                    state         = CASE WHEN :state IS NULL
                                         THEN exec_stops.state ELSE :state END,
                    peak_price    = MAX(COALESCE(excluded.peak_price,0),
                                        COALESCE(exec_stops.peak_price,0)),
                    exit_attempts = COALESCE(excluded.exit_attempts, exec_stops.exit_attempts),
                    next_retry_at = COALESCE(excluded.next_retry_at, exec_stops.next_retry_at),
                    last_error    = excluded.last_error,
                    plan_id       = COALESCE(excluded.plan_id, exec_stops.plan_id),
                    -- 机会类型/突破点/分数在注册时确定，局部更新不得清空
                    otype         = COALESCE(excluded.otype, exec_stops.otype),
                    pivot_price   = COALESCE(excluded.pivot_price, exec_stops.pivot_price),
                    score         = COALESCE(excluded.score, exec_stops.score),
                    entry_date    = COALESCE(excluded.entry_date, exec_stops.entry_date),
                    updated_at    = excluded.updated_at,
                    extra_json    = COALESCE(excluded.extra_json, exec_stops.extra_json)
                """,
                {
                    "code": rec.get("code"),
                    "account": rec.get("account"),
                    "entry_price": rec.get("entry_price"),
                    "qty": rec.get("qty"),
                    "enabled": enabled_param,
                    "state": rec.get("state"),
                    "peak_price": rec.get("peak_price"),
                    "exit_attempts": rec.get("exit_attempts"),
                    "next_retry_at": rec.get("next_retry_at"),
                    "last_error": rec.get("last_error"),
                    "plan_id": rec.get("plan_id"),
                    "otype": rec.get("otype"),
                    "pivot_price": rec.get("pivot_price"),
                    "score": rec.get("score"),
                    "entry_date": rec.get("entry_date"),
                    "created_at": rec.get("created_at") or now_iso(),
                    "updated_at": now_iso(),
                    "extra_json": extra,
                },
            )

    def mark_checked(self, code: str, skip_reason: str = "") -> None:
        """记录本轮巡检时间与跳过原因。

        专门的方法（而不是走 upsert_stop）是为了让 skip_reason 能被**显式清空**：
        检查正常时传空串即清除上轮原因。
        """
        with self._conn() as con:
            con.execute(
                "UPDATE exec_stops SET last_checked_at=?, last_skip_reason=?, updated_at=? "
                "WHERE code=?",
                (time.time(), (str(skip_reason) or None), now_iso(), code))

    def set_stop_enabled(self, code: str, enabled: bool, state: Optional[str] = None) -> None:
        """显式启停止损监控（唯一会改动 enabled 的入口，避免隐式副作用）。"""
        with self._conn() as con:
            if state is None:
                con.execute("UPDATE exec_stops SET enabled=?, updated_at=? WHERE code=?",
                            (1 if enabled else 0, now_iso(), code))
            else:
                con.execute(
                    "UPDATE exec_stops SET enabled=?, state=?, updated_at=? WHERE code=?",
                    (1 if enabled else 0, state, now_iso(), code))

    def get_stop(self, code: str) -> Optional[dict]:
        with self._conn() as con:
            r = con.execute("SELECT * FROM exec_stops WHERE code=?", (code,)).fetchone()
        return dict(r) if r else None

    def list_stops(self, enabled_only: bool = True) -> List[dict]:
        sql = "SELECT * FROM exec_stops"
        if enabled_only:
            sql += " WHERE enabled=1"
        sql += " ORDER BY code"
        with self._conn() as con:
            rows = con.execute(sql).fetchall()
        return [dict(r) for r in rows]

    def delete_stop(self, code: str) -> bool:
        with self._conn() as con:
            cur = con.execute("DELETE FROM exec_stops WHERE code=?", (code,))
            return cur.rowcount > 0

    # ---------- 统计 ----------
    def stats(self) -> dict:
        with self._conn() as con:
            def one(sql, args=()):
                return con.execute(sql, args).fetchone()[0]
            return {
                "orders": one("SELECT COUNT(*) FROM exec_orders"),
                "orders_open": one(
                    "SELECT COUNT(*) FROM exec_orders WHERE status NOT IN "
                    "('filled','cancelled','partial_cancelled','rejected','expired')"),
                "plans": one("SELECT COUNT(*) FROM exec_plans"),
                "events": one("SELECT COUNT(*) FROM exec_events"),
                "alerts_open": one("SELECT COUNT(*) FROM exec_alerts WHERE resolved=0"),
                "stops_enabled": one("SELECT COUNT(*) FROM exec_stops WHERE enabled=1"),
                "db_path": self.db_path,
            }


if __name__ == "__main__":
    import tempfile
    import os

    tmp = os.path.join(tempfile.gettempdir(), "exec_store_test.db")
    if os.path.exists(tmp):
        os.remove(tmp)

    st = ExecutionStore(tmp)
    print("=== store 自测 ===")

    # 计划幂等：跨"进程重启"（新实例）依然生效
    assert st.register_plan("plan-1", account="demo", n_orders=2) is True
    assert st.register_plan("plan-1") is False, "重复计划必须被识别"
    st2 = ExecutionStore(tmp)
    assert st2.register_plan("plan-1") is False, "新实例（模拟重启）后幂等仍须生效"
    print("持久化幂等      : PASS（重启后仍识别重复）")

    st.upsert_order({"client_order_id": "cid-1", "code": "600519.SH", "side": "buy",
                     "qty": 100, "status": "submitted", "plan_id": "plan-1"})
    st.upsert_order({"client_order_id": "cid-1", "status": "filled",
                     "filled_qty": 100, "filled_price": 1300.0})
    o = st.get_order("cid-1")
    assert o["status"] == "filled" and o["filled_qty"] == 100
    assert o["code"] == "600519.SH", "局部更新不得把已有字段冲成 NULL"
    print("局部更新保留字段: PASS")

    assert st.bump_cancel_attempts("cid-1", "柜台拒绝") == 1
    assert st.bump_cancel_attempts("cid-1") == 2
    print("撤单尝试计数    : PASS")

    aid = st.raise_alert("error", "stop_exit_failed", "x" * 2000, code="600519.SH", max_chars=100)
    assert aid > 0
    al = st.list_alerts(limit=1)[0]
    assert len(al["message"]) <= 100 + 6, "超长告警必须被截断"
    assert st.resolve_alerts("600519.SH") == 1
    print("告警写入+截断   : PASS")

    st.upsert_stop({"code": "600519.SH", "entry_price": 1300.0, "qty": 100, "peak_price": 1350.0})
    st.upsert_stop({"code": "600519.SH", "peak_price": 1200.0})   # 水位只升不降
    assert st.get_stop("600519.SH")["peak_price"] == 1350.0, "最高价水位不得被下调"
    print("止损水位只升不降: PASS")

    # 回归：置 enabled=0 后再做「不带 enabled 的局部更新」，绝不能被改回 1
    # （这正是止损成功解除监控后的调用序列；曾因 ON CONFLICT 用 excluded.enabled
    #   而 VALUES 已把 NULL 替换为 1，导致刚解除的监控被静默重新启用）
    st.upsert_stop({"code": "BBB.SH", "entry_price": 10.0, "qty": 100, "enabled": True})
    st.set_stop_enabled("BBB.SH", False, state="exited")
    st.upsert_stop({"code": "BBB.SH", "state": "exited", "next_retry_at": 0.0,
                    "last_error": None})
    _bbb = st.get_stop("BBB.SH")
    assert _bbb["enabled"] == 0, "回归：enabled 被静默改回 %r" % _bbb["enabled"]
    assert _bbb["state"] == "exited", "回归：state 被改回 %r" % _bbb["state"]
    print("解除监控不被重启: PASS（回归）")

    print("统计            :", st.stats())
    print("\n自测 PASS ✅")
    os.remove(tmp)
