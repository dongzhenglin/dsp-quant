# -*- coding: utf-8 -*-
r"""research/notes.py — 研报库 / 证据台账（每条数字必须能回查到出处或计算）

═══ 为什么（2026-11-30，Vibe-Research 评审 P0-1）═══
Vibe 的硬规矩：报告里**每个数字**要么带 `[E#]`/`[C#]` 出处，要么标 `〔未核实〕`，否则交付前替换并标"不完整"；
它的美股硬测试是「报告数字 142/142 对上出处」。DSH 有验证链/报告，但没有**证据台账**。
本模块（SQLite，默认 `data/cache/research.db`）：
  · `notes`（标题/标的/论点/结论/状态/可信度/正文）；
  · `evidence`（来源/URL/原文片段/asof/类型：disclosed|inference|unverified|refuted）；
  · `calcs`（公式/输入/结果/单位）；
  · `verify_report(note_id, text)`：数字附近没有 `[E#]`/`[C#]` 且未标 `〔未核实〕` ⇒ 列出来；
  · `export_markdown`：正文 + 证据表 + 计算表 + 缺口；
  · `search`：标题/正文/标的模糊查。
"""
from __future__ import annotations

import json
import re
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
DEFAULT_DB = BASE / "data" / "cache" / "research.db"

KINDS = ("disclosed", "inference", "unverified", "refuted")
STATUSES = ("draft", "complete", "incomplete", "archived")
_NUM = re.compile(r"(?<![\w\[])\d[\d,]*\.?\d*%?")
_CITE = re.compile(r"\[(E|C)\d+\]")

DDL = """
CREATE TABLE IF NOT EXISTS notes(
  id TEXT PRIMARY KEY, title TEXT, code TEXT, market TEXT, thesis TEXT,
  status TEXT, confidence TEXT, body TEXT, gaps TEXT, created TEXT, updated TEXT);
CREATE TABLE IF NOT EXISTS evidence(
  id TEXT, note_id TEXT, source TEXT, url TEXT, quote TEXT, asof TEXT, kind TEXT,
  PRIMARY KEY(note_id, id));
CREATE TABLE IF NOT EXISTS calcs(
  id TEXT, note_id TEXT, formula TEXT, inputs TEXT, result REAL, unit TEXT,
  PRIMARY KEY(note_id, id));
CREATE TABLE IF NOT EXISTS conflicts(
  id TEXT, note_id TEXT, metric TEXT, source_a TEXT, value_a REAL,
  source_b TEXT, value_b REAL, delta REAL, asof TEXT,
  PRIMARY KEY(note_id, id));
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


def create_note(con, title: str, code: str = "", market: str = "A", thesis: str = "",
                confidence: str = "inference", body: str = "") -> str:
    if not str(title).strip():
        raise ValueError("title 不能为空")
    if confidence not in KINDS:
        raise ValueError("confidence 必须是 %s" % (KINDS,))
    nid = "N" + uuid.uuid4().hex[:12]
    now = _now()
    con.execute("INSERT INTO notes(id,title,code,market,thesis,status,confidence,body,gaps,created,updated)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (nid, str(title), str(code), str(market), str(thesis), "draft",
                 str(confidence), str(body), "", now, now))
    con.commit()
    return nid


def _next(con, table: str, note_id: str, prefix: str) -> str:
    rows = con.execute("SELECT id FROM %s WHERE note_id=?" % table, (note_id,)).fetchall()
    n = max([int(r[0][1:]) for r in rows if str(r[0])[1:].isdigit()] or [0]) + 1
    return "%s%d" % (prefix, n)


def add_evidence(con, note_id: str, source: str, quote: str = "", url: str = "",
                 asof: str = "", kind: str = "disclosed") -> str:
    _get_note(con, note_id)
    if kind not in KINDS:
        raise ValueError("kind 必须是 %s" % (KINDS,))
    if not str(source).strip():
        raise ValueError("source 不能为空")
    eid = _next(con, "evidence", note_id, "E")
    con.execute("INSERT INTO evidence(id,note_id,source,url,quote,asof,kind) VALUES (?,?,?,?,?,?,?)",
                (eid, note_id, str(source), str(url), str(quote)[:500], str(asof), str(kind)))
    con.commit()
    return eid


def add_calc(con, note_id: str, formula: str, inputs: dict, result: float, unit: str = "") -> str:
    _get_note(con, note_id)
    if not str(formula).strip():
        raise ValueError("formula 不能为空")
    cid = _next(con, "calcs", note_id, "C")
    con.execute("INSERT INTO calcs(id,note_id,formula,inputs,result,unit) VALUES (?,?,?,?,?,?)",
                (cid, note_id, str(formula), json.dumps(inputs or {}, ensure_ascii=False),
                 float(result), str(unit)))
    con.commit()
    return cid


def add_conflict(con, note_id: str, metric: str, source_a: str, value_a: float,
                 source_b: str, value_b: float, asof: str = "") -> str:
    """登记同指标多源不一致（Vibe 的「来源冲突」）。"""
    _get_note(con, note_id)
    if not str(metric).strip():
        raise ValueError("metric 不能为空")
    xid = _next(con, "conflicts", note_id, "X")
    va, vb = float(value_a), float(value_b)
    con.execute("INSERT INTO conflicts(id,note_id,metric,source_a,value_a,source_b,value_b,delta,asof)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (xid, note_id, str(metric), str(source_a), va, str(source_b), vb,
                 abs(va - vb), str(asof)))
    con.commit()
    return xid


def conflicts_of(con, note_id: str) -> list:
    return [{"id": r[0], "metric": r[1], "source_a": r[2], "value_a": r[3],
             "source_b": r[4], "value_b": r[5], "delta": r[6], "asof": r[7]}
            for r in con.execute("SELECT id,metric,source_a,value_a,source_b,value_b,delta,asof "
                                 "FROM conflicts WHERE note_id=? ORDER BY id", (note_id,))]


def _get_note(con, note_id: str) -> dict:
    r = con.execute("SELECT id,title,code,market,thesis,status,confidence,body,gaps,created,updated "
                    "FROM notes WHERE id=?", (note_id,)).fetchone()
    if not r:
        raise KeyError("note 不存在：%s" % note_id)
    keys = ("id", "title", "code", "market", "thesis", "status", "confidence", "body",
            "gaps", "created", "updated")
    return dict(zip(keys, r))


def evidence_of(con, note_id: str) -> list:
    return [{"id": r[0], "source": r[1], "url": r[2], "quote": r[3], "asof": r[4], "kind": r[5]}
            for r in con.execute("SELECT id,source,url,quote,asof,kind FROM evidence "
                                 "WHERE note_id=? ORDER BY id", (note_id,))]


def calcs_of(con, note_id: str) -> list:
    return [{"id": r[0], "formula": r[1], "inputs": json.loads(r[2] or "{}"),
             "result": r[3], "unit": r[4]}
            for r in con.execute("SELECT id,formula,inputs,result,unit FROM calcs "
                                 "WHERE note_id=? ORDER BY id", (note_id,))]


def verify_report(con, note_id: str, text: str) -> dict:
    """数字附近 ±40 字符内必须有 [E#]/[C#]；`〔未核实〕`/日期/编号行豁免。"""
    _get_note(con, note_id)
    uncited = []
    for m in _NUM.finditer(text or ""):
        token = m.group(0)
        line_start = text.rfind("\n", 0, m.start()) + 1
        line = text[line_start:text.find("\n", m.end()) if text.find("\n", m.end()) >= 0 else len(text)]
        if "〔未核实〕" in line or "未核实" in line:
            continue
        win = text[max(0, m.start() - 40): m.end() + 40]
        if _CITE.search(win):
            continue
        # 日期/编号不算（2026-11-30、E12、C3）
        if re.match(r"\d{4}-\d{2}-\d{2}", text[m.start():]):
            continue
        uncited.append(token)
    return {"ok": not uncited, "uncited": uncited[:30], "n_uncited": len(uncited),
            "n_numbers": len(_NUM.findall(text or ""))}


def set_status(con, note_id: str, status: str, body: str = None) -> None:
    if status not in STATUSES:
        raise ValueError("status 必须是 %s" % (STATUSES,))
    _get_note(con, note_id)
    if body is None:
        con.execute("UPDATE notes SET status=?, updated=? WHERE id=?", (status, _now(), note_id))
    else:
        con.execute("UPDATE notes SET status=?, body=?, updated=? WHERE id=?",
                    (status, str(body), _now(), note_id))
    con.commit()


def export_markdown(con, note_id: str) -> str:
    n = _get_note(con, note_id)
    ev = evidence_of(con, note_id)
    cs = calcs_of(con, note_id)
    lines = ["# %s" % n["title"], "",
             "- 标的：`%s`（%s）  状态：%s  可信度：%s" % (n["code"] or "—", n["market"],
                                                     n["status"], n["confidence"]),
             "- 论点：%s" % (n["thesis"] or "—"), ""]
    if n["gaps"]:
        lines += ["## 数据缺口", n["gaps"], ""]
    lines += ["## 正文", n["body"] or "（空）", "", "## 证据", ""]
    lines += ["| ID | 类型 | 来源 | 日期 | 原文 |", "|---|---|---|---|---|"]
    for e in ev:
        lines.append("| %s | %s | %s | %s | %s |" % (e["id"], e["kind"], e["source"],
                                                     e["asof"] or "—", (e["quote"] or "").replace("|", "/")))
    lines += ["", "## 计算", ""]
    lines += ["| ID | 公式 | 结果 | 单位 |", "|---|---|---|---|"]
    for c in cs:
        lines.append("| %s | %s | %s | %s |" % (c["id"], c["formula"], c["result"], c["unit"]))
    xf = conflicts_of(con, note_id)
    if xf:
        lines += ["", "## 来源冲突", "", "| ID | 指标 | 源A | 值A | 源B | 值B | 差 |", "|---|---|---|---|---|---|---|"]
        for x in xf:
            lines.append("| %s | %s | %s | %s | %s | %s | %s |" % (
                x["id"], x["metric"], x["source_a"], x["value_a"], x["source_b"],
                x["value_b"], x["delta"]))
    return "\n".join(lines) + "\n"


def search(con, q: str, limit: int = 20) -> list:
    like = "%" + str(q).replace("%", "") + "%"
    return [{"id": r[0], "title": r[1], "code": r[2], "status": r[3], "updated": r[4]}
            for r in con.execute("SELECT id,title,code,status,updated FROM notes "
                                 "WHERE title LIKE ? OR code LIKE ? OR body LIKE ? "
                                 "ORDER BY updated DESC LIMIT ?", (like, like, like, int(limit)))]
