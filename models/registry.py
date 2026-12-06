# -*- coding: utf-8 -*-
r"""models/registry.py — 模型注册表（版本 / 指标 / 产物 / 状态）

═══ 为什么（2026-11-28，Qbot 评审 P0-2）═══
Qbot 的 LSTM/RL 训练是"跑完就丢"，没有版本/指标/产物登记；本仓因子有生命周期，
模型还是一片空白。本模块给最小注册表（SQLite，默认 `data/cache/models.db`）：
  · `register(name, params, metrics, artifact, status='staging')` → 自动递增 version；
  · `get(name, version=None)` / `list_models(name=None)`；
  · `promote(name, version)`：该版本置 production，其余 archived；
  · `gate(metrics, thresholds)`：晋升前的硬门槛（如 IC≥0.03、RMSE≤阈值）。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
DEFAULT_DB = BASE / "data" / "cache" / "models.db"

DDL = """
CREATE TABLE IF NOT EXISTS models(
  name TEXT, version INTEGER, params TEXT, metrics TEXT, artifact TEXT,
  status TEXT, created TEXT, PRIMARY KEY(name, version));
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


def register(con, name: str, params: dict | None = None, metrics: dict | None = None,
             artifact: str | None = None, status: str = "staging") -> int:
    name = str(name)
    v = con.execute("SELECT COALESCE(MAX(version),0)+1 FROM models WHERE name=?", (name,)).fetchone()[0]
    con.execute("INSERT INTO models(name,version,params,metrics,artifact,status,created) "
                "VALUES (?,?,?,?,?,?,?)",
                (name, int(v), json.dumps(params or {}, ensure_ascii=False),
                 json.dumps(metrics or {}, ensure_ascii=False), str(artifact or ""), str(status),
                 datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
    con.commit()
    return int(v)


def get(con, name: str, version: int | None = None) -> dict | None:
    if version is None:
        row = con.execute("SELECT name,version,params,metrics,artifact,status,created FROM models "
                          "WHERE name=? ORDER BY version DESC LIMIT 1", (str(name),)).fetchone()
    else:
        row = con.execute("SELECT name,version,params,metrics,artifact,status,created FROM models "
                          "WHERE name=? AND version=?", (str(name), int(version))).fetchone()
    if not row:
        return None
    return {"name": row[0], "version": row[1], "params": json.loads(row[2] or "{}"),
            "metrics": json.loads(row[3] or "{}"), "artifact": row[4], "status": row[5],
            "created": row[6]}


def list_models(con, name: str | None = None) -> list:
    q = "SELECT name,version,params,metrics,artifact,status,created FROM models"
    args = ()
    if name:
        q += " WHERE name=?"
        args = (str(name),)
    q += " ORDER BY name, version"
    return [{"name": r[0], "version": r[1], "metrics": json.loads(r[3] or "{}"),
             "artifact": r[4], "status": r[5], "created": r[6]} for r in con.execute(q, args)]


def promote(con, name: str, version: int) -> bool:
    row = con.execute("SELECT 1 FROM models WHERE name=? AND version=?", (str(name), int(version))).fetchone()
    if not row:
        return False
    con.execute("UPDATE models SET status='archived' WHERE name=?", (str(name),))
    con.execute("UPDATE models SET status='production' WHERE name=? AND version=?",
                (str(name), int(version)))
    con.commit()
    return True


def gate(metrics: dict, thresholds: dict) -> tuple:
    """返回 (ok, fails)；thresholds: {"ic": (">=", 0.03), "rmse": ("<=", 0.05)}"""
    fails = []
    for k, spec in (thresholds or {}).items():
        if k not in (metrics or {}):
            fails.append("%s 缺失" % k)
            continue
        op, th = spec if isinstance(spec, (tuple, list)) else (">=", spec)
        v = metrics[k]
        ok = (v >= th) if op == ">=" else ((v <= th) if op == "<=" else False)
        if not ok:
            fails.append("%s=%s 不满足 %s %s" % (k, v, op, th))
    return (not fails), fails
