# -*- coding: utf-8 -*-
"""monitor/store.py — 盘中监控的落库层（★2026-10-03 新增）

落库位置：`data/cache/monitor.db`（与其它 cache 库同目录；`data/cache/` 已在 .gitignore）。
表：
  operation_plan  每日操作计划（含多情景 JSON）        —— 移植 go-stock `models.DailyOperationPlan`
  plan_alert      计划预警**事件流水**（含被抑制的行）  —— 对应 go-stock 的 alert 去重机制，但留证据
  monitor_state   去重状态 KV（情景"离开区间重进"语义） —— 对应 go-stock `canSendAlert/updatePriceAtAlertReset`
  stock_change    全市场异动事件（东财 push2ex）        —— 移植 go-stock `stock_changes_api.go`

设计取舍（与 go-stock 的两处不同，都是刻意的）：
  1. **幂等**：`stock_change` 主键 `(biz_date, tm, code, change_type)` + `INSERT OR REPLACE`；
     go-stock 只存内存/无主键，重复抓取会重复计。本仓反复强调幂等（见 AGENTS.md 数据边界）。
  2. **抑制也要留证据**：go-stock 的去重是纯内存判断，事后无法回答"为什么这条没推"。
     本表把 `decision ∈ {sent, suppressed}` 一并落库，并在 `reason` 写清抑制原因。

所有函数**不吞异常**：写库失败要抛给调用方（守护进程据此记 error 并不推送），
因为"以为发出去了其实没落库"比失败更难查。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
CST = timezone(timedelta(hours=8))

SCHEMA = """
CREATE TABLE IF NOT EXISTS operation_plan (
  id               INTEGER PRIMARY KEY AUTOINCREMENT,
  created_at       TEXT NOT NULL,
  updated_at       TEXT NOT NULL,
  plan_date        TEXT NOT NULL,             -- 计划开始日 YYYY-MM-DD
  plan_end_date    TEXT NOT NULL DEFAULT '',  -- 空 = 仅当日有效
  code             TEXT NOT NULL,
  name             TEXT NOT NULL DEFAULT '',
  overall_judgment TEXT NOT NULL DEFAULT '',
  scenarios        TEXT NOT NULL DEFAULT '[]',   -- JSON 数组，见 monitor/plan.py 的字段契约
  discipline       TEXT NOT NULL DEFAULT '[]',   -- JSON 数组 [{principle, detail}]
  summary          TEXT NOT NULL DEFAULT '',
  risk_warning     TEXT NOT NULL DEFAULT '',
  status           TEXT NOT NULL DEFAULT 'pending',  -- pending/executing/completed/expired
  remarks          TEXT NOT NULL DEFAULT '',
  enable_alert     INTEGER NOT NULL DEFAULT 0,
  notify_channels  TEXT NOT NULL DEFAULT '[]',   -- JSON 数组，空 = 用 notify.yaml 默认通道
  source           TEXT NOT NULL DEFAULT 'manual' -- manual/ai/scan：谁写的计划
);
CREATE INDEX IF NOT EXISTS idx_plan_date ON operation_plan(plan_date);
CREATE INDEX IF NOT EXISTS idx_plan_code ON operation_plan(code);

CREATE TABLE IF NOT EXISTS plan_alert (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  ts           TEXT NOT NULL,             -- 判定时刻（CST）
  biz_date     TEXT NOT NULL,             -- 交易日 YYYY-MM-DD
  plan_id      INTEGER NOT NULL,
  code         TEXT NOT NULL DEFAULT '',
  scenario_idx INTEGER NOT NULL DEFAULT 0,
  alert_type   TEXT NOT NULL,             -- STOPLOSS / TRIGGER / TARGET1 / TARGET2
  decision     TEXT NOT NULL,             -- sent / suppressed
  reason       TEXT NOT NULL DEFAULT '',
  price        REAL,
  push_ok      INTEGER NOT NULL DEFAULT 0,
  push_detail  TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_alert_plan ON plan_alert(plan_id, scenario_idx, alert_type, biz_date);
CREATE INDEX IF NOT EXISTS idx_alert_ts ON plan_alert(ts);

CREATE TABLE IF NOT EXISTS monitor_state (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL DEFAULT '',
  ts    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS stock_change (
  biz_date    TEXT NOT NULL,
  tm          TEXT NOT NULL,            -- 异动时间 HH:MM:SS
  code        TEXT NOT NULL,
  change_type INTEGER NOT NULL,
  name        TEXT NOT NULL DEFAULT '',
  type_name   TEXT NOT NULL DEFAULT '',
  market      INTEGER,
  price       REAL,
  change_rate REAL,
  volume      INTEGER,
  amount      REAL,
  industry    TEXT NOT NULL DEFAULT '',
  concept     TEXT NOT NULL DEFAULT '',
  fetched_at  TEXT NOT NULL,
  PRIMARY KEY (biz_date, tm, code, change_type)
);
CREATE INDEX IF NOT EXISTS idx_change_date ON stock_change(biz_date, change_type);
CREATE INDEX IF NOT EXISTS idx_change_code ON stock_change(biz_date, code);
"""


def now_str() -> str:
    return datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S")


def db_path() -> Path:
    """监控库路径。优先 data/cache.py 的统一解析（尊重 LWQUANT_CACHE_DIR / params.yaml）。"""
    try:
        from data.cache import CACHE_DIR as _CD
        return Path(_CD) / "monitor.db"
    except Exception:
        import os
        env = os.environ.get("LWQUANT_CACHE_DIR")
        return (Path(env) if env else BASE / "data" / "cache") / "monitor.db"


def connect(path=None, timeout: float = 15.0) -> sqlite3.Connection:
    """写连接（自动建表）。WAL：Deck 服务与守护进程可并发读。"""
    p = Path(path) if path else db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(p), timeout=timeout)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.executescript(SCHEMA)
    return con


# ──────────────────────────────────────────────────────────────
# 操作计划
# ──────────────────────────────────────────────────────────────
PLAN_FIELDS = ("plan_date", "plan_end_date", "code", "name", "overall_judgment", "scenarios",
               "discipline", "summary", "risk_warning", "status", "remarks",
               "enable_alert", "notify_channels", "source")


def save_plan(plan: dict, con: sqlite3.Connection = None) -> dict:
    """新增（id 缺失/为 0）或更新（带 id）一条计划。返回 {'id':.., 'action':'insert'|'update'}。

    入参里 scenarios / discipline / notify_channels 可以是 list（自动 JSON 化）或已是 JSON 字符串。
    """
    own = con is None
    con = con or connect()
    try:
        row = {k: plan.get(k) for k in PLAN_FIELDS}
        for k in ("scenarios", "discipline", "notify_channels"):
            v = row.get(k)
            if isinstance(v, (list, dict)):
                row[k] = json.dumps(v, ensure_ascii=False)
            elif v is None:
                row[k] = "[]" if k != "notify_channels" else "[]"
        if not row.get("plan_date"):
            raise ValueError("plan_date 不能为空")
        code6 = str(row.get("code") or "").strip().split(".")[0]
        if len(code6) != 6:
            raise ValueError(f"code 必须是 6 位股票代码，收到 {row.get('code')!r}")
        row["code"] = code6
        row["enable_alert"] = 1 if plan.get("enable_alert") in (True, 1, "1", "true") else 0
        row["status"] = row.get("status") or "pending"
        row["plan_end_date"] = row.get("plan_end_date") or ""
        row["name"] = row.get("name") or ""
        row["source"] = row.get("source") or "manual"
        ts = now_str()
        pid = int(plan.get("id") or 0)
        if pid:
            exists = con.execute("SELECT 1 FROM operation_plan WHERE id=?", (pid,)).fetchone()
            if not exists:
                raise ValueError(f"计划不存在: id={pid}")
            sets = ", ".join(f"{k}=?" for k in PLAN_FIELDS)
            con.execute(f"UPDATE operation_plan SET {sets}, updated_at=? WHERE id=?",
                        [row[k] for k in PLAN_FIELDS] + [ts, pid])
            con.commit()
            return {"id": pid, "action": "update"}
        cols = ", ".join(PLAN_FIELDS)
        qs = ", ".join("?" for _ in PLAN_FIELDS)
        cur = con.execute(
            f"INSERT INTO operation_plan (created_at, updated_at, {cols}) VALUES (?,?,{qs})",
            [ts, ts] + [row[k] for k in PLAN_FIELDS])
        con.commit()
        return {"id": int(cur.lastrowid), "action": "insert"}
    finally:
        if own:
            con.close()


def _plan_row_to_dict(r: sqlite3.Row) -> dict:
    d = dict(r)
    for k in ("scenarios", "discipline", "notify_channels"):
        try:
            d[k] = json.loads(d.get(k) or "[]")
        except Exception:
            d[k] = []
    d["enable_alert"] = bool(d.get("enable_alert"))
    return d


def list_plans(date: str = None, code: str = None, status: str = None,
               active_on: str = None, limit: int = 200, con: sqlite3.Connection = None) -> list:
    """查询计划。`active_on='YYYY-MM-DD'` 用于"这一天生效"的语义（含跨日计划）。"""
    own = con is None
    con = con or connect()
    try:
        where, args = [], []
        if date:
            where.append("plan_date=?")
            args.append(date)
        if code:
            where.append("code=?")
            args.append(str(code).split(".")[0])
        if status:
            where.append("status=?")
            args.append(status)
        if active_on:
            where.append("(plan_date<=? AND (plan_end_date='' OR plan_end_date>=?))")
            args += [active_on, active_on]
        sql = "SELECT * FROM operation_plan"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY plan_date DESC, id DESC LIMIT ?"
        args.append(int(limit))
        return [_plan_row_to_dict(r) for r in con.execute(sql, args)]
    finally:
        if own:
            con.close()


def get_plan(pid: int, con: sqlite3.Connection = None) -> dict:
    own = con is None
    con = con or connect()
    try:
        r = con.execute("SELECT * FROM operation_plan WHERE id=?", (int(pid),)).fetchone()
        return _plan_row_to_dict(r) if r else None
    finally:
        if own:
            con.close()


def delete_plan(pid: int, con: sqlite3.Connection = None) -> bool:
    own = con is None
    con = con or connect()
    try:
        cur = con.execute("DELETE FROM operation_plan WHERE id=?", (int(pid),))
        con.commit()
        return cur.rowcount > 0
    finally:
        if own:
            con.close()


def set_plan_fields(pid: int, **fields) -> dict:
    """局部更新（status / enable_alert / notify_channels 等）。"""
    allow = {"status", "enable_alert", "notify_channels", "remarks", "plan_end_date"}
    bad = set(fields) - allow
    if bad:
        raise ValueError(f"不允许更新的字段: {sorted(bad)}")
    con = connect()
    try:
        vals = dict(fields)
        if "enable_alert" in vals:
            vals["enable_alert"] = 1 if vals["enable_alert"] in (True, 1, "1", "true") else 0
        if isinstance(vals.get("notify_channels"), (list, dict)):
            vals["notify_channels"] = json.dumps(vals["notify_channels"], ensure_ascii=False)
        sets = ", ".join(f"{k}=?" for k in vals)
        con.execute(f"UPDATE operation_plan SET {sets}, updated_at=? WHERE id=?",
                    list(vals.values()) + [now_str(), int(pid)])
        con.commit()
        return get_plan(pid, con) or {}
    finally:
        con.close()


# ──────────────────────────────────────────────────────────────
# 预警流水与去重状态
# ──────────────────────────────────────────────────────────────
def record_alert(plan_id: int, scenario_idx: int, alert_type: str, decision: str,
                 biz_date: str, code: str = "", reason: str = "", price: float = None,
                 push_ok: bool = False, push_detail: str = "", con: sqlite3.Connection = None) -> int:
    own = con is None
    con = con or connect()
    try:
        cur = con.execute(
            "INSERT INTO plan_alert (ts,biz_date,plan_id,code,scenario_idx,alert_type,decision,"
            "reason,price,push_ok,push_detail) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (now_str(), biz_date, int(plan_id), code, int(scenario_idx), alert_type, decision,
             reason, price, 1 if push_ok else 0, str(push_detail)[:500]))
        con.commit()
        return int(cur.lastrowid)
    finally:
        if own:
            con.close()


def last_sent_ts(plan_id: int, scenario_idx: int, alert_type: str,
                 con: sqlite3.Connection = None) -> str:
    """该 (计划,情景,类型) 最近一次**真正发出**的时间；无记录返回 ''。"""
    own = con is None
    con = con or connect()
    try:
        r = con.execute(
            "SELECT MAX(ts) FROM plan_alert WHERE plan_id=? AND scenario_idx=? AND alert_type=? "
            "AND decision='sent'", (int(plan_id), int(scenario_idx), alert_type)).fetchone()
        return (r[0] or "") if r else ""
    finally:
        if own:
            con.close()


def sent_today(plan_id: int, scenario_idx: int, alert_type: str, biz_date: str,
               con: sqlite3.Connection = None) -> bool:
    own = con is None
    con = con or connect()
    try:
        r = con.execute(
            "SELECT 1 FROM plan_alert WHERE plan_id=? AND scenario_idx=? AND alert_type=? "
            "AND biz_date=? AND decision='sent' LIMIT 1",
            (int(plan_id), int(scenario_idx), alert_type, biz_date)).fetchone()
        return bool(r)
    finally:
        if own:
            con.close()


def state_get(key: str, con: sqlite3.Connection = None) -> str:
    own = con is None
    con = con or connect()
    try:
        r = con.execute("SELECT value FROM monitor_state WHERE key=?", (key,)).fetchone()
        return (r[0] or "") if r else ""
    finally:
        if own:
            con.close()


def state_set(key: str, value, con: sqlite3.Connection = None) -> None:
    own = con is None
    con = con or connect()
    try:
        con.execute("INSERT OR REPLACE INTO monitor_state (key,value,ts) VALUES (?,?,?)",
                    (key, "" if value is None else str(value), now_str()))
        con.commit()
    finally:
        if own:
            con.close()


def recent_alerts(limit: int = 100, biz_date: str = None, decision: str = "sent",
                  con: sqlite3.Connection = None) -> list:
    own = con is None
    con = con or connect()
    try:
        sql = "SELECT * FROM plan_alert"
        args, where = [], []
        if biz_date:
            where.append("biz_date=?")
            args.append(biz_date)
        if decision:
            where.append("decision=?")
            args.append(decision)
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(int(limit))
        return [dict(r) for r in con.execute(sql, args)]
    finally:
        if own:
            con.close()


# ──────────────────────────────────────────────────────────────
# 异动事件
# ──────────────────────────────────────────────────────────────
def save_changes(rows: list, fetched_at: str = None, con: sqlite3.Connection = None) -> dict:
    """幂等写入异动事件。返回 {'inserted': n_new, 'total': n}。

    `inserted` 用 `changes()` 的行数差来算（INSERT OR REPLACE 的 rowcount 不可靠），
    这样"本轮真的新增了几条"是可信的——异动推送全靠它决定推什么。
    """
    own = con is None
    con = con or connect()
    try:
        ts = fetched_at or now_str()
        before = con.execute("SELECT COUNT(*) FROM stock_change").fetchone()[0]
        payload = [(r.get("biz_date"), r.get("tm"), r.get("code"), int(r.get("change_type") or 0),
                    r.get("name") or "", r.get("type_name") or "", r.get("market"),
                    r.get("price"), r.get("change_rate"), r.get("volume"), r.get("amount"),
                    r.get("industry") or "", r.get("concept") or "", ts)
                   for r in rows if r.get("biz_date") and r.get("tm") and r.get("code")]
        if payload:
            con.executemany(
                "INSERT OR REPLACE INTO stock_change (biz_date,tm,code,change_type,name,type_name,"
                "market,price,change_rate,volume,amount,industry,concept,fetched_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", payload)
            con.commit()
        after = con.execute("SELECT COUNT(*) FROM stock_change").fetchone()[0]
        return {"inserted": int(after - before), "total": int(after), "rows": len(payload)}
    finally:
        if own:
            con.close()


def list_changes(biz_date: str = None, codes: list = None, change_types: list = None,
                 limit: int = 500, con: sqlite3.Connection = None) -> list:
    own = con is None
    con = con or connect()
    try:
        where, args = [], []
        if biz_date:
            where.append("biz_date=?")
            args.append(biz_date)
        if codes:
            where.append("code IN (%s)" % ",".join("?" for _ in codes))
            args += [str(c).split(".")[0] for c in codes]
        if change_types:
            where.append("change_type IN (%s)" % ",".join("?" for _ in change_types))
            args += [int(t) for t in change_types]
        sql = "SELECT * FROM stock_change"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY tm DESC, amount DESC LIMIT ?"
        args.append(int(limit))
        return [dict(r) for r in con.execute(sql, args)]
    finally:
        if own:
            con.close()


def latest_change_date(con: sqlite3.Connection = None) -> str:
    own = con is None
    con = con or connect()
    try:
        r = con.execute("SELECT MAX(biz_date) FROM stock_change").fetchone()
        return (r[0] or "") if r else ""
    finally:
        if own:
            con.close()


def purge_changes(keep_days: int = 30, con: sqlite3.Connection = None) -> int:
    """清理 N 天前的异动（异动是事件流，只有近期有复用价值；避免无限增长）。"""
    own = con is None
    con = con or connect()
    try:
        cut = (datetime.now(CST) - timedelta(days=int(keep_days))).strftime("%Y-%m-%d")
        cur = con.execute("DELETE FROM stock_change WHERE biz_date < ?", (cut,))
        con.commit()
        return int(cur.rowcount or 0)
    finally:
        if own:
            con.close()


def stats(con: sqlite3.Connection = None) -> dict:
    own = con is None
    con = con or connect()
    try:
        g = lambda q: con.execute(q).fetchone()[0]
        return {"plans": int(g("SELECT COUNT(*) FROM operation_plan")),
                "plans_alert_on": int(g("SELECT COUNT(*) FROM operation_plan WHERE enable_alert=1")),
                "alerts_sent": int(g("SELECT COUNT(*) FROM plan_alert WHERE decision='sent'")),
                "alerts_suppressed": int(g("SELECT COUNT(*) FROM plan_alert WHERE decision='suppressed'")),
                "changes": int(g("SELECT COUNT(*) FROM stock_change")),
                "changes_latest_date": g("SELECT COALESCE(MAX(biz_date),'') FROM stock_change"),
                "db": str(db_path())}
    finally:
        if own:
            con.close()


if __name__ == "__main__":
    import sys
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    con = connect()
    print("monitor.db:", db_path())
    print("表:", [r[0] for r in con.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")])
    con.close()
    print("统计:", json.dumps(stats(), ensure_ascii=False))
