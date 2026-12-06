# -*- coding: utf-8 -*-
r"""deck/sql_console.py — 「数据」页 · SQL 查询控制台后端（★R697，2026-11-27）

业主需求（参照 khQuant「数据管理 → SQL查询」）：
  「增加 SQL 查询界面，可以通过组合条件随时查看每一个数据库或表的数据。」

本模块回答四个问题，且**只读、有界、可审计**：
  1. 有哪些库？   → `sql_catalog()`：运行时枚举 config/sql_console.yaml 里 roots 下的 *.db
                     （大小/时间/云盘占位提示），库清单**不写死**。
  2. 库里有哪些表？→ `sql_tables()`：`sqlite_master` 动态枚举 + 每表 `max(rowid)` 估算行数
                     （只在用户展开某个库时才跑，单表 400 ms 上限；不扫全表）。
  3. 表有哪些列？  → `sql_table()`：`PRAGMA table_info/index_list` + 精确 `count(*)`
                     （默认 1.5 s 上限，28.8 GB 的 minute.db 也算不完 ⇒ 如实返回 null 而不是卡死）。
  4. 数据长什么样？→ `sql_query()`（原始 SQL）与 `sql_rows()`（组合条件构建器）。
                     两者都回显**实际执行的 SQL**，条件查询可 `dry_run` 只生成 SQL 不执行。

安全与边界（本仓铁律：前端不直连数据库 / 会变的东西进配置 / 只读连接唯一入口）
  · 连接一律 `data.ro_connect.connect_ro(..., allow_immutable=False)`：
    只读 + **能看见 -wal 里的已提交行**（immutable 会静默少读，见 ro_connect 头注释）；
    另加 `PRAGMA query_only=ON` 双保险。
  · 语句层白名单：只放行 SELECT / WITH / EXPLAIN / VALUES / DESCRIBE / 只读 PRAGMA；
    INSERT/UPDATE/DELETE/DROP/ALTER/CREATE/ATTACH/PRAGMA journal_mode=… 在**执行前**就拒绝
    （不依赖"只读连接会报错"这种事后兜底 —— 报错信息也不该被当成设计）。
  · 有界：行数上限（默认 2,000 / 硬上限 5,000）、单语句超时（默认 5 s，progress_handler 中止）、
    SQL 长度上限、表清单/条件数/IN 值个数上限。任何越界都夹紧或明确报错，不静默。
  · 库范围：只允许 roots 下的 .db；`db` 参数做 `..`/绝对路径/后缀校验，解析后再确认在 root 内
    （防 `/api/live/sql_query?db=../../secret.db` 这类越权读文件）。
  · 错误分型给前端"下一步"：bad_request / not_found / readonly / syntax / timeout / internal。

对外接口（由 deck/deck_server.py 分发；详见各 handler）：
  GET  /api/live/sql_catalog                 → 库清单 + 运算符词表 + 限额
  GET  /api/live/sql_tables?db=<id>          → 表/视图清单 + 行数估算
  GET  /api/live/sql_table?db=<id>&table=<t> → 字段/类型/主键/索引 + 精确行数
  POST /api/live/sql_query  {db, sql, limit} → 执行只读 SQL（或 DESCRIBE <表>）
  POST /api/live/sql_rows   {db, table, where, order_by, desc, limit, offset, dry_run}
"""
from __future__ import annotations

import fnmatch
import math
import re
import sqlite3
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:      # 作为脚本/被 deck_server 以文件方式加载时都能 import data.*
    sys.path.insert(0, str(BASE))
CFG_PATH = BASE / "config" / "sql_console.yaml"

# ────────────────────────────────────────────────────────────────────────────
# 默认（配置缺失时的兜底；与 config/sql_console.yaml.example 同一份口径）
# ────────────────────────────────────────────────────────────────────────────
DEFAULTS = {
    "roots": [
        {"path": "data/cache", "label": "缓存库（主力）", "recursive": False},
        {"path": "data", "label": "项目数据", "recursive": False},
        {"path": "data/demo", "label": "演示库", "recursive": False},
    ],
    "exclude": ["*_bak*", "*backup*", "*-wal", "*-shm", "*journal*"],
    "limits": {
        "max_rows": 2000,
        "hard_max_rows": 5000,
        "query_timeout_ms": 5000,
        "count_timeout_ms": 1500,
        "count_row_limit": 2000000,
        "meta_timeout_ms": 400,
        "max_sql_len": 20000,
        "max_tables": 400,
        "max_conditions": 20,
        "max_in_values": 200,
        "connect_timeout_s": 3.0,
    },
}

# 条件运算符词表（**唯一真源**：前端「条件查询」的下拉、服务端 `_build_where` 的映射、
#   守卫测试都用这一份；新增算子只改这里 + `_build_where`，页面不用改）。
OPS = [
    {"id": "eq", "label": "等于 =", "nvals": 1},
    {"id": "ne", "label": "不等于 ≠", "nvals": 1},
    {"id": "gt", "label": "大于 >", "nvals": 1},
    {"id": "ge", "label": "大于等于 ≥", "nvals": 1},
    {"id": "lt", "label": "小于 <", "nvals": 1},
    {"id": "le", "label": "小于等于 ≤", "nvals": 1},
    {"id": "contains", "label": "包含（LIKE %v%）", "nvals": 1},
    {"id": "starts", "label": "开头是", "nvals": 1},
    {"id": "ends", "label": "结尾是", "nvals": 1},
    {"id": "like", "label": "匹配 LIKE（原样）", "nvals": 1},
    {"id": "in", "label": "在列表中（逗号分隔）", "nvals": 1},
    {"id": "notin", "label": "不在列表中（逗号分隔）", "nvals": 1},
    {"id": "between", "label": "区间（含两端）", "nvals": 2},
    {"id": "null", "label": "为空（IS NULL）", "nvals": 0},
    {"id": "notnull", "label": "不为空（IS NOT NULL）", "nvals": 0},
]
_OP_IDS = {o["id"]: o for o in OPS}

# 只读 PRAGMA 白名单（会返回结果集的元信息类；不接受 journal_mode=… 这类赋值式）
_READONLY_PRAGMAS = {
    "table_info", "table_xinfo", "index_list", "index_info", "index_xinfo",
    "foreign_key_list", "database_list", "collation_list", "function_list",
    "module_list", "pragma_list", "compile_options",
}
_LEADING_COMMENT = re.compile(r"^\s*(?:(?:--[^\n]*\n)|(?:/\*.*?\*/))*\s*", re.S)


class SqlConsoleError(Exception):
    """带分型的控制台异常（不泄内部堆栈；message 直接给用户看）。"""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind
        self.message = message


# ────────────────────────────────────────────────────────────────────────────
# 配置 / 库发现
# ────────────────────────────────────────────────────────────────────────────
def load_config(path=None) -> dict:
    """读 config/sql_console.yaml，缺字段用 DEFAULTS 兜底（配置坏不崩，带 cfg_error 出声）。"""
    p = Path(path) if path else CFG_PATH
    cfg = {
        "roots": [dict(r) for r in DEFAULTS["roots"]],
        "exclude": list(DEFAULTS["exclude"]),
        "limits": dict(DEFAULTS["limits"]),
        "default_db": "",
        "cfg_path": str(p),
        "cfg_error": "",
    }
    try:
        import yaml
        raw = yaml.safe_load(p.read_text(encoding="utf-8")) if p.exists() else None
    except Exception as e:                                             # noqa: BLE001
        raw = None
        cfg["cfg_error"] = "配置读取失败（已用内置默认）：%s: %s" % (type(e).__name__, str(e)[:160])
    if isinstance(raw, dict):
        if isinstance(raw.get("roots"), list) and raw["roots"]:
            roots = []
            for r in raw["roots"]:
                if isinstance(r, str):
                    r = {"path": r}
                if not isinstance(r, dict) or not r.get("path"):
                    continue
                roots.append({"path": str(r["path"]).strip(),
                              "label": str(r.get("label") or r["path"]),
                              "recursive": bool(r.get("recursive"))})
            if roots:
                cfg["roots"] = roots
        if isinstance(raw.get("exclude"), list):
            cfg["exclude"] = [str(x) for x in raw["exclude"] if str(x).strip()]
        if isinstance(raw.get("limits"), dict):
            for k, v in raw["limits"].items():
                if k in DEFAULTS["limits"]:
                    try:
                        cfg["limits"][k] = float(v) if k == "connect_timeout_s" else int(v)
                    except (TypeError, ValueError):
                        pass
        if raw.get("default_db"):
            cfg["default_db"] = str(raw["default_db"]).strip()
    lim = cfg["limits"]
    lim["max_rows"] = max(1, min(int(lim["max_rows"]), int(lim["hard_max_rows"])))
    lim["hard_max_rows"] = max(lim["max_rows"], int(lim["hard_max_rows"]))
    for k in ("query_timeout_ms", "count_timeout_ms", "meta_timeout_ms"):
        lim[k] = max(50, int(lim[k]))
    lim["max_sql_len"] = max(100, int(lim["max_sql_len"]))
    return cfg


def _roots(cfg) -> list:
    """[(Path, label, recursive)]；相对路径锚 BASE（与仓内其他路径口径一致）。"""
    out = []
    for r in cfg.get("roots") or []:
        q = Path(str(r["path"]))
        if not q.is_absolute():
            q = BASE / q
        try:
            q = q.resolve()
        except OSError:
            pass
        out.append((q, str(r.get("label") or q.name), bool(r.get("recursive"))))
    return out


def _id_of(p: Path) -> str:
    """库标识：仓内 → BASE 相对 POSIX；仓外 → 绝对 POSIX。"""
    try:
        return p.resolve().relative_to(BASE.resolve()).as_posix()
    except ValueError:
        return p.resolve().as_posix()


def _excluded(name: str, cfg) -> bool:
    low = name.lower()
    return any(fnmatch.fnmatch(low, pat.lower()) for pat in (cfg.get("exclude") or []))


def _within(p: Path, root: Path) -> bool:
    try:
        p.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _resolve_db(db_id, cfg) -> tuple:
    """把 db 参数解析成受控的真实路径，返回 (Path, label)。越权/不存在都抛分型错误。"""
    s = str(db_id or "").strip()
    if not s:
        raise SqlConsoleError("bad_request", "缺少数据库参数 db：先 GET /api/live/sql_catalog 选一个库")
    if "\x00" in s:
        raise SqlConsoleError("bad_request", "db 参数含非法字符")
    s2 = s.replace("\\", "/")
    if s2.startswith("/") or re.match(r"^[A-Za-z]:", s2):
        cand = Path(s2)
    else:
        if any(part in ("..", "") for part in s2.split("/") if part == ".."):
            raise SqlConsoleError("bad_request", "db 参数不允许包含 ..")
        cand = BASE / s2
    try:
        cand = cand.resolve()
    except OSError as e:
        raise SqlConsoleError("bad_request", "db 路径无法解析：%s" % str(e)[:120])
    if cand.suffix.lower() != ".db":
        raise SqlConsoleError("bad_request", "只允许查询 .db（SQLite）文件：%s" % s2[:160])
    roots = _roots(cfg)
    hit = next((lb for (root, lb, _rec) in roots if _within(cand, root)), None)
    if hit is None:
        raise SqlConsoleError(
            "not_found",
            "该库不在允许的目录内：%s（允许的根：%s；要加目录请改 config/sql_console.yaml 的 roots）"
            % (s2[:160], "、".join(str(r) for (r, _l, _x) in roots)))
    if not cand.exists():
        raise SqlConsoleError("not_found", "数据库不存在：%s" % s2[:160])
    if not cand.is_file():
        raise SqlConsoleError("bad_request", "不是普通文件：%s" % s2[:160])
    return cand, hit


def _db_rows(cfg) -> list:
    """roots 下的 *.db（非递归/递归由配置决定），按 label + 文件名排序；同路径去重。"""
    seen, out = set(), []
    for root, label, rec in _roots(cfg):
        if not root.is_dir():
            continue
        try:
            it = root.rglob("*.db") if rec else root.glob("*.db")
            files = sorted(it, key=lambda p: p.name.lower())
        except OSError:
            continue
        for p in files:
            try:
                rp = p.resolve()
            except OSError:
                continue
            if rp in seen or not rp.is_file():
                continue
            if p.name.startswith("~") or _excluded(p.name, cfg):
                continue
            try:
                st = rp.stat()
            except OSError:
                continue
            if st.st_size <= 0:
                continue
            seen.add(rp)
            out.append({"id": _id_of(rp), "name": p.name, "dir": _id_of(root),
                        "dir_label": label, "path": str(rp),
                        "size_mb": round(st.st_size / 1048576.0, 1),
                        "mtime": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                        "ts": st.st_mtime})
    out.sort(key=lambda d: (d["dir_label"], d["name"].lower()))
    return out


# ────────────────────────────────────────────────────────────────────────────
# 只读连接 / 超时
# ────────────────────────────────────────────────────────────────────────────
def _connect(path: Path, cfg):
    """统一只读入口（★唯一判据来源 data.ro_connect）。

    allow_immutable=False：控制台必须看见 -wal 里的已提交行（immutable 会静默少读）。
    """
    from data.ro_connect import connect_ro
    con = connect_ro(path, timeout=float(cfg["limits"].get("connect_timeout_s") or 3.0),
                     allow_immutable=False)
    try:
        con.execute("PRAGMA query_only=ON")
    except sqlite3.Error:
        pass
    return con


def _set_timeout(con, ms: int):
    """progress_handler 版单语句超时（SQLite 没有 statement_timeout）。"""
    ms = max(1, int(ms))
    end = time.monotonic() + ms / 1000.0

    def _cb():
        return 1 if time.monotonic() > end else 0

    con.set_progress_handler(_cb, 2000)


def _clear_timeout(con):
    try:
        con.set_progress_handler(None, 0)
    except sqlite3.Error:
        pass


def _exec_timed(con, ms: int, fn):
    """限时执行 `fn()`（内含 execute+fetch）。**双保险**：

    · progress_handler：普通全表扫描/排序每 2000 条 VM 指令检查一次，最快中止；
    · `con.interrupt()` 看门狗线程：★`SELECT COUNT(*) FROM 大表` 走 SQLite 的 OP_Count
      （C 层 btree 计数，**根本不进 VM**），progress_handler 一次都不会被调用 ——
      实测 28.8 GB 的 minute.db：`COUNT(*)` 14.9 s 且 cb=0；`COUNT(rowid)`/带 WHERE 才会中止。
      没有看门狗，一条裸 COUNT(*) 就能把 Deck 的请求线程占住十几秒（与"有界"承诺冲突）。
    """
    ms = max(1, int(ms))
    timer = threading.Timer(ms / 1000.0, lambda: _safe_interrupt(con))
    timer.daemon = True
    _set_timeout(con, ms)
    timer.start()
    try:
        return fn()
    finally:
        timer.cancel()
        _clear_timeout(con)


def _safe_interrupt(con):
    try:
        con.interrupt()
    except Exception:                                                  # noqa: BLE001
        pass


def _fetch(con, sql, params, n):
    """执行并取前 n 行（execute 与 fetchmany 都必须包在 _exec_timed 里才算限时）。"""
    cur = con.execute(sql, params)
    cols = [d[0] for d in (cur.description or [])]
    return cols, cur.fetchmany(n)


def _q(ident: str) -> str:
    """SQLite 标识符引用（双引号转义）。"""
    return '"' + str(ident).replace('"', '""') + '"'


def _cv(v):
    """单值 JSON 安全化：BLOB → 文本/0x…；NaN/Inf → None（与 deck_server._json_safe 同口径）。"""
    if isinstance(v, (bytes, bytearray, memoryview)):
        b = bytes(v)
        try:
            return b.decode("utf-8")
        except UnicodeDecodeError:
            return "0x" + b.hex()
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return None
    return v


def _lit(v) -> str:
    """仅用于**回显**的条件 SQL 文本（不执行）：字符串单引号转义。"""
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, (int, float)):
        return repr(v)
    return "'" + str(v).replace("'", "''") + "'"


def _like_escape(v: str) -> str:
    """把 LIKE 的字面量转义（`%`/`_` 不再当通配符；配合 ESCAPE '\\'）。"""
    return str(v).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _clamp_limit(limit, cfg) -> int:
    lim = cfg["limits"]
    try:
        n = int(limit) if limit not in (None, "") else int(lim["max_rows"])
    except (TypeError, ValueError):
        n = int(lim["max_rows"])
    return max(1, min(n, int(lim["hard_max_rows"])))


# ────────────────────────────────────────────────────────────────────────────
# SQL 白名单（语句层）
# ────────────────────────────────────────────────────────────────────────────
def check_sql(sql, cfg) -> str:
    """校验并规范化只读语句；不合法抛 SqlConsoleError。

    允许：SELECT / WITH / EXPLAIN / VALUES / DESCRIBE <表> / 只读 PRAGMA。
    拒绝：任何写/DDL/ATTACH/DETACH/事务控制，以及多语句（sqlite3 也会拒绝，但这里先给可读报错）。
    """
    s = str(sql or "").strip()
    if not s:
        raise SqlConsoleError("bad_request", "SQL 为空：写一条 SELECT 再执行")
    if len(s) > int(cfg["limits"]["max_sql_len"]):
        raise SqlConsoleError("bad_request", "SQL 过长（%d 字符 > 上限 %d）"
                              % (len(s), int(cfg["limits"]["max_sql_len"])))
    body = _LEADING_COMMENT.sub("", s, count=1).strip()
    m = re.match(r"^([A-Za-z_]+)", body)
    kw = (m.group(1).lower() if m else "")
    if kw in ("select", "with", "explain", "values"):
        if kw == "explain":
            # EXPLAIN [QUERY PLAN] <select…> —— 只放行解释查询语句本身
            rest = re.sub(r"^explain\s+(query\s+plan\s+)?", "", body, flags=re.I)
            check_sql(rest, cfg)
        return s
    if kw in ("describe", "desc"):
        mm = re.match(r"^(?:describe|desc)\s+(?:table\s+)?([\w\u4e00-\u9fff.]+)\s*;?\s*$", body, re.I)
        if not mm:
            raise SqlConsoleError("bad_request", "DESCRIBE 用法：DESCRIBE <表名>")
        return 'PRAGMA table_info(%s)' % _q(mm.group(1))
    if kw == "pragma":
        mm = re.match(r"^pragma\s+([a-z_]+)\s*(?:\(([^)]*)\))?\s*;?\s*$", body, re.I)
        if not mm or mm.group(1).lower() not in _READONLY_PRAGMAS:
            raise SqlConsoleError(
                "readonly",
                "只允许只读元信息 PRAGMA（%s）；其它 PRAGMA 可能改库设置，控制台不放行"
                % "、".join(sorted(_READONLY_PRAGMAS)[:6]) + " …")
        return s
    raise SqlConsoleError(
        "readonly",
        "只允许只读查询（SELECT / WITH / EXPLAIN / VALUES / DESCRIBE / 只读 PRAGMA）；"
        "当前语句以「%s」开头 ⇒ 已拒绝。控制台不写入任何库。" % (kw or "?"))


def _map_sql_error(e: Exception, elapsed_ms: float) -> SqlConsoleError:
    msg = str(e) or type(e).__name__
    low = msg.lower()
    if "interrupted" in low:
        return SqlConsoleError("timeout", "查询超时已被中止（%.0f ms）：%s" % (elapsed_ms, msg[:160]))
    if "readonly" in low or "read-only" in low or "attempt to write" in low:
        return SqlConsoleError("readonly", "该连接只读，写操作被拒绝：%s" % msg[:160])
    if "no such table" in low or "no such column" in low:
        return SqlConsoleError("syntax", "对象不存在：%s" % msg[:200])
    if "syntax error" in low or "incomplete input" in low or "unrecognized token" in low:
        return SqlConsoleError("syntax", "SQL 语法错误：%s" % msg[:200])
    if "one statement at a time" in low:
        return SqlConsoleError("bad_request", "一次只能执行一条语句（控制台不放行多语句）：%s" % msg[:160])
    return SqlConsoleError("syntax", "SQL 执行失败：%s" % msg[:200])


# ────────────────────────────────────────────────────────────────────────────
# 1) 库清单
# ────────────────────────────────────────────────────────────────────────────
def catalog(cfg=None) -> dict:
    cfg = cfg or load_config()
    dbs = _db_rows(cfg)
    for d in dbs:
        try:
            from data.ro_connect import cloud_placeholder
            note = cloud_placeholder(d["path"])
        except Exception:                                              # noqa: BLE001
            note = ""
        if note:
            d["note"] = note
        d.pop("ts", None)
        d.pop("path", None)
    roots = []
    for root, label, rec in _roots(cfg):
        roots.append({"path": _id_of(root) if root.is_dir() else str(root),
                      "label": label, "recursive": rec, "exists": root.is_dir()})
    ids = [d["id"] for d in dbs]
    default_db = cfg.get("default_db") or ""
    if default_db not in ids:
        default_db = ids[0] if ids else ""
    return {
        "ok": True,
        "error_kind": "",
        "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "dbs": dbs,
        "n_db": len(dbs),
        "total_mb": round(sum(d["size_mb"] for d in dbs), 1),
        "default_db": default_db,
        "roots": roots,
        "ops": OPS,
        "limits": cfg["limits"],
        "cfg_path": cfg.get("cfg_path"),
        "cfg_error": cfg.get("cfg_error") or "",
        "hint": "库清单来自 config/sql_console.yaml::roots（新增目录改配置即可；不用重启）",
    }


# ────────────────────────────────────────────────────────────────────────────
# 2) 表清单（含 max(rowid) 估算行数）
# ────────────────────────────────────────────────────────────────────────────
def _list_tables(con, cfg) -> list:
    rows = con.execute(
        "SELECT name, type FROM sqlite_master "
        "WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall()
    maxn = int(cfg["limits"]["max_tables"])
    out = []
    for name, kind in rows[:maxn]:
        n_hint = None
        try:
            _set_timeout(con, int(cfg["limits"]["meta_timeout_ms"]))
            v = con.execute('SELECT max(rowid) FROM %s' % _q(name)).fetchone()[0]
            n_hint = int(v) if v is not None else 0
        except sqlite3.Error:
            n_hint = None       # 无 rowid（WITHOUT ROWID / 视图）或超时 ⇒ 如实给 null
        finally:
            _clear_timeout(con)
        out.append({"name": name, "kind": kind, "n_hint": n_hint})
    return out


def tables(db_id, cfg=None) -> dict:
    cfg = cfg or load_config()
    path, label = _resolve_db(db_id, cfg)
    con = _connect(path, cfg)
    try:
        _set_timeout(con, int(cfg["limits"]["query_timeout_ms"]))
        try:
            tlist = _list_tables(con, cfg)
        finally:
            _clear_timeout(con)
    finally:
        con.close()
    return {"ok": True, "error_kind": "", "db": _id_of(path), "name": path.name, "label": label,
            "tables": tlist, "n": len(tlist),
            "truncated": len(tlist) >= int(cfg["limits"]["max_tables"]),
            "n_hint_kind": "max(rowid) 估算；无 rowid 的表/视图为 null"}


# ────────────────────────────────────────────────────────────────────────────
# 3) 表结构 + 精确行数
# ────────────────────────────────────────────────────────────────────────────
def _assert_table(con, table: str) -> str:
    t = str(table or "").strip()
    if not t:
        raise SqlConsoleError("bad_request", "缺少表名（table）")
    row = con.execute(
        "SELECT name FROM sqlite_master WHERE name = ? AND type IN ('table','view')", (t,)).fetchone()
    if not row:
        raise SqlConsoleError("not_found", "表不存在：%s（表清单见 GET /api/live/sql_tables?db=…）" % t[:120])
    return row[0]


def table_info(db_id, table, cfg=None) -> dict:
    cfg = cfg or load_config()
    path, label = _resolve_db(db_id, cfg)
    con = _connect(path, cfg)
    n, timed_out, skipped = None, False, False
    n_est = None
    try:
        t = _assert_table(con, table)
        cols = []
        for cid, name, typ, notnull, dflt, pk in con.execute("PRAGMA table_info(%s)" % _q(t)).fetchall():
            cols.append({"name": name, "type": typ or "", "notnull": bool(notnull),
                         "default": dflt, "pk": bool(pk)})
        idx = []
        try:
            for row in con.execute("PRAGMA index_list(%s)" % _q(t)).fetchall():
                # (seq, name, unique, origin, partial) —— 老版本 SQLite 只有 3 列
                idx.append({"name": row[1], "unique": bool(row[2]),
                            "origin": (row[3] if len(row) > 3 else "")})
        except sqlite3.Error:
            idx = []
        # 行数：先用 max(rowid) 拿估算（O(1)）；估算已超过阈值就不做精确 count ——
        #   否则 minute_1m（1.5 亿行）每点一次表就要付十几秒，用户会以为页面卡死。
        try:
            _set_timeout(con, int(cfg["limits"]["meta_timeout_ms"]))
            v = con.execute('SELECT max(rowid) FROM %s' % _q(t)).fetchone()[0]
            n_est = int(v) if v is not None else None
        except sqlite3.Error:
            n_est = None
        finally:
            _clear_timeout(con)
        limit_rows = int(cfg["limits"].get("count_row_limit") or 0)
        if n_est is not None and n_est == 0:
            n = 0
        elif limit_rows > 0 and n_est is not None and n_est > limit_rows:
            skipped = True
        else:
            try:
                n = int(_exec_timed(con, int(cfg["limits"]["count_timeout_ms"]),
                                    lambda: con.execute('SELECT count(*) FROM %s' % _q(t)).fetchone()[0]))
            except sqlite3.OperationalError as e:
                if "interrupted" in str(e).lower():
                    timed_out = True
                else:
                    n = None
    finally:
        con.close()
    note = ""
    if skipped:
        note = ("表较大（≈%s 行）：未做精确 count(*)，避免扫全表；需要精确数请在 SQL 页执行 "
                "SELECT count(*) FROM %s（受 5 s 超时保护）" % (format(n_est, ","), t))
    elif timed_out:
        note = ("精确行数未在 %d ms 内算完（大表）；可到 SQL 页自行 SELECT count(*)"
                % int(cfg["limits"]["count_timeout_ms"]))
    return {"ok": True, "error_kind": "", "db": _id_of(path), "table": t, "label": label,
            "columns": cols, "indexes": idx, "n": n, "n_est": n_est,
            "n_skipped": skipped, "n_timeout": timed_out,
            "count_timeout_ms": int(cfg["limits"]["count_timeout_ms"]),
            "count_row_limit": int(cfg["limits"].get("count_row_limit") or 0),
            "count_note": note}


# ────────────────────────────────────────────────────────────────────────────
# 4a) 原始 SQL
# ────────────────────────────────────────────────────────────────────────────
def query(db_id, sql, limit=None, cfg=None) -> dict:
    cfg = cfg or load_config()
    path, label = _resolve_db(db_id, cfg)
    stmt = check_sql(sql, cfg)
    lim = _clamp_limit(limit, cfg)
    con = _connect(path, cfg)
    t0 = time.perf_counter()
    try:
        def _do():
            cur = con.execute(stmt)
            c = [d[0] for d in (cur.description or [])]
            r = cur.fetchmany(lim + 1) if c else []
            return c, r
        try:
            cols, raw = _exec_timed(con, int(cfg["limits"]["query_timeout_ms"]), _do)
        except sqlite3.Error as e:
            raise _map_sql_error(e, (time.perf_counter() - t0) * 1000) from None
    finally:
        con.close()
    elapsed = round((time.perf_counter() - t0) * 1000, 1)
    truncated = len(raw) > lim
    rows = [[_cv(v) for v in r] for r in raw[:lim]]
    return {"ok": True, "error_kind": "", "db": _id_of(path), "name": path.name, "label": label,
            "sql": stmt, "columns": cols, "rows": rows, "n": len(rows),
            "limit": lim, "hard_max_rows": int(cfg["limits"]["hard_max_rows"]),
            "truncated": truncated, "has_more": truncated, "offset": 0,
            "elapsed_ms": elapsed,
            "note": ("结果已截断到 %d 行（上限 %d）；请用 WHERE/ORDER BY 缩小范围"
                     % (lim, int(cfg["limits"]["hard_max_rows"]))) if truncated else ""}


# ────────────────────────────────────────────────────────────────────────────
# 4b) 组合条件
# ────────────────────────────────────────────────────────────────────────────
def _column_map(con, table: str) -> dict:
    """{小写列名: {'name': 真实列名, 'type': 声明类型}}（SQLite 列名大小写不敏感）。

    ★为什么带类型：本仓很多表的列**没有声明类型**（PRAGMA type 为空 ⇒ BLOB 亲和性）。
    此时若把用户输入的 "1" 当 TEXT 绑定，`n_pitch >= '1'` 会按 **INTEGER < TEXT** 规则恒为假
    （实测 factor_agg 8 行全查不出来）。`_adapt_value` 按声明类型决定绑定数字还是字符串。
    """
    out = {}
    for row in con.execute("PRAGMA table_info(%s)" % _q(table)).fetchall():
        out[str(row[1]).lower()] = {"name": str(row[1]), "type": str(row[2] or "")}
    return out


_NUM_RE = re.compile(r"^-?(?:0|[1-9]\d*)(?:\.\d+)?$")


def _adapt_value(v, coltype: str):
    """按列声明类型决定绑定值：数字列/无类型列的数字串 → 数字；文本/日期列 → 原样字符串。

    前导零（'000001' / '007'）一律按字符串 —— 股票代码不能被当成 1。
    """
    if isinstance(v, (int, float)) or v is None:
        return v
    s = str(v).strip()
    d = (coltype or "").upper()
    texty = any(t in d for t in ("CHAR", "CLOB", "TEXT", "DATE", "TIME", "BLOB"))
    if not texty and _NUM_RE.match(s):
        try:
            return int(s) if re.match(r"^-?\d+$", s) else float(s)
        except ValueError:
            return v
    return v


def _cond_value(c: dict):
    v = c.get("value")
    if isinstance(v, str):
        v = v.strip()
    return v


def _build_where(where, colmap, cfg) -> tuple:
    """把 [{'col','op','value','value2','conj'}] 构建成 (条件 SQL, 参数, 回显 SQL 片段)。

    返回 (sql_text, params, preview_text)；空条件 → ("", [], "")。
    """
    if where in (None, ""):
        return "", [], ""
    if not isinstance(where, list):
        raise SqlConsoleError("bad_request", "where 必须是数组：[{col,op,value,conj}]")
    if len(where) > int(cfg["limits"]["max_conditions"]):
        raise SqlConsoleError("bad_request", "条件过多（%d > 上限 %d）"
                              % (len(where), int(cfg["limits"]["max_conditions"])))
    parts, params = [], []          # parts = [(conj, frag, preview)]，conj 属于"与上一条的连接词"
    maxin = int(cfg["limits"]["max_in_values"])
    for i, c in enumerate(where):
        if not isinstance(c, dict):
            raise SqlConsoleError("bad_request", "第 %d 个条件不是对象" % (i + 1))
        raw_col = str(c.get("col") or "").strip()
        if not raw_col:
            raise SqlConsoleError("bad_request", "第 %d 个条件缺少列名" % (i + 1))
        meta = colmap.get(raw_col.lower())
        if meta is None:
            raise SqlConsoleError("bad_request", "列不存在：%s（可选：%s…）"
                                  % (raw_col[:60], "、".join([m["name"] for m in list(colmap.values())[:8]])))
        col, ctype = meta["name"], meta.get("type") or ""
        op = str(c.get("op") or "eq").strip().lower()
        if op not in _OP_IDS:
            raise SqlConsoleError("bad_request", "不支持的运算符：%s" % op[:20])
        conj = "OR" if str(c.get("conj") or "AND").upper() == "OR" else "AND"
        qc = _q(col)
        if op in ("null", "notnull"):
            frag = "%s IS %sNULL" % (qc, "" if op == "null" else "NOT ")
            pv = frag
        elif op in ("in", "notin"):
            v = _cond_value(c)
            vals = v if isinstance(v, list) else re.split(r"[,，]", str(v or ""))
            vals = [x.strip() for x in vals if str(x).strip()]
            if not vals:
                raise SqlConsoleError("bad_request", "第 %d 个条件（%s）的值列表为空" % (i + 1, col))
            if len(vals) > maxin:
                raise SqlConsoleError("bad_request", "IN 列表过长（%d > 上限 %d）" % (len(vals), maxin))
            vals = [_adapt_value(x, ctype) for x in vals]
            frag = "%s %sIN (%s)" % (qc, "" if op == "in" else "NOT ",
                                     ", ".join(["?"] * len(vals)))
            params.extend(vals)
            pv = "%s %sIN (%s)" % (qc, "" if op == "in" else "NOT ",
                                   ", ".join(_lit(x) for x in vals))
        elif op == "between":
            v1, v2 = _cond_value(c), c.get("value2")
            if isinstance(v2, str):
                v2 = v2.strip()
            if v1 in (None, "") or v2 in (None, ""):
                raise SqlConsoleError("bad_request", "第 %d 个条件（%s）需要两个值（区间两端）" % (i + 1, col))
            v1a, v2a = _adapt_value(v1, ctype), _adapt_value(v2, ctype)
            frag = "%s BETWEEN ? AND ?" % qc
            params.extend([v1a, v2a])
            pv = "%s BETWEEN %s AND %s" % (qc, _lit(v1a), _lit(v2a))
        else:
            v = _cond_value(c)
            if v in (None, "") and op in ("eq", "ne", "gt", "ge", "lt", "le",
                                          "contains", "starts", "ends", "like"):
                raise SqlConsoleError("bad_request", "第 %d 个条件（%s）缺少值" % (i + 1, col))
            if op == "eq":
                va = _adapt_value(v, ctype)
                frag, params, pv = "%s = ?" % qc, [va], "%s = %s" % (qc, _lit(va))
            elif op == "ne":
                va = _adapt_value(v, ctype)
                frag, params, pv = "%s <> ?" % qc, [va], "%s <> %s" % (qc, _lit(va))
            elif op in ("gt", "ge", "lt", "le"):
                sym = {"gt": ">", "ge": ">=", "lt": "<", "le": "<="}[op]
                va = _adapt_value(v, ctype)
                frag, params, pv = "%s %s ?" % (qc, sym), [va], "%s %s %s" % (qc, sym, _lit(va))
            elif op == "contains":
                frag = "%s LIKE ? ESCAPE '\\'" % qc
                params = ["%" + _like_escape(v) + "%"]
                pv = "%s LIKE %s ESCAPE '\\'" % (qc, _lit(params[0]))
            elif op == "starts":
                frag = "%s LIKE ? ESCAPE '\\'" % qc
                params = [_like_escape(v) + "%"]
                pv = "%s LIKE %s ESCAPE '\\'" % (qc, _lit(params[0]))
            elif op == "ends":
                frag = "%s LIKE ? ESCAPE '\\'" % qc
                params = ["%" + _like_escape(v)]
                pv = "%s LIKE %s ESCAPE '\\'" % (qc, _lit(params[0]))
            else:   # like 原样（允许用户自己写 %）
                frag, params, pv = "%s LIKE ? ESCAPE '\\'" % qc, [v], "%s LIKE %s" % (qc, _lit(v))
        parts.append((conj, frag, pv))
    sql_text = " ".join(("" if i == 0 else (conj + " ")) + frag
                        for i, (conj, frag, _pv) in enumerate(parts))
    preview = " ".join(("" if i == 0 else (conj + " ")) + pv
                       for i, (conj, _frag, pv) in enumerate(parts))
    return sql_text, params, preview


def filter_rows(db_id, table, where=None, order_by=None, desc=False,
                limit=None, offset=0, dry_run=False, cfg=None) -> dict:
    cfg = cfg or load_config()
    path, label = _resolve_db(db_id, cfg)
    lim = _clamp_limit(limit, cfg)
    try:
        off = max(0, int(offset or 0))
    except (TypeError, ValueError):
        off = 0
    if off > 10 ** 9:
        raise SqlConsoleError("bad_request", "offset 过大")
    con = _connect(path, cfg)
    t0 = time.perf_counter()
    try:
        t = _assert_table(con, table)
        colmap = _column_map(con, t)
        cond_sql, params, cond_preview = _build_where(where, colmap, cfg)
        order_sql, order_preview = "", ""
        if order_by:
            oc = colmap.get(str(order_by).strip().lower())
            if oc is None:
                raise SqlConsoleError("bad_request", "排序列不存在：%s" % str(order_by)[:60])
            order_sql = " ORDER BY %s %s" % (_q(oc["name"]), "DESC" if desc else "ASC")
            order_preview = order_sql
        base = "SELECT * FROM %s" % _q(t) + ((" WHERE " + cond_sql) if cond_sql else "")
        preview = "SELECT * FROM %s" % _q(t) + ((" WHERE " + cond_preview) if cond_preview else "")
        preview += order_preview
        preview += (" LIMIT %d OFFSET %d" % (lim, off)) if off else (" LIMIT %d" % lim)
        if dry_run:
            return {"ok": True, "db": _id_of(path), "table": t, "sql": preview,
                    "sql_exec": base + order_sql + " LIMIT ? OFFSET ?",
                    "columns": [m["name"] for m in colmap.values()], "rows": [], "n": 0,
                    "limit": lim, "offset": off, "dry_run": True,
                    "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
                    "truncated": False, "has_more": False}
        sql_exec = base + order_sql + " LIMIT ? OFFSET ?"
        try:
            cols, raw = _exec_timed(
                con, int(cfg["limits"]["query_timeout_ms"]),
                lambda: _fetch(con, sql_exec, list(params) + [lim + 1, off], lim + 1))
        except sqlite3.Error as e:
            raise _map_sql_error(e, (time.perf_counter() - t0) * 1000) from None
    finally:
        con.close()
    elapsed = round((time.perf_counter() - t0) * 1000, 1)
    truncated = len(raw) > lim
    rows = [[_cv(v) for v in r] for r in raw[:lim]]
    return {"ok": True, "error_kind": "", "db": _id_of(path), "table": t, "label": label,
            "sql": preview, "sql_exec": sql_exec, "columns": cols, "rows": rows,
            "n": len(rows), "limit": lim, "offset": off,
            "truncated": truncated, "has_more": truncated,
            "elapsed_ms": elapsed, "dry_run": False,
            "note": ("还有更多行：点「下一页」或把 WHERE 写得更窄"
                     if truncated else "")}


# ────────────────────────────────────────────────────────────────────────────
# HTTP 分发（deck_server.py 只调这两个函数）
# ────────────────────────────────────────────────────────────────────────────
_EMPTY_SHAPE = {
    # 出错也返回**稳定字段集**：前端（与 check_ui_fields 的字段实测）在参数缺失/库不存在时
    # 仍能按同一份契约渲染/校验，不需要到处写 `d.columns || []` 之外的防御。
    "sql_catalog": {"dbs": [], "n_db": 0, "total_mb": 0, "roots": [], "ops": OPS,
                    "default_db": "", "limits": DEFAULTS["limits"], "cfg_error": ""},
    "sql_tables": {"db": "", "name": "", "label": "", "tables": [], "n": 0,
                   "truncated": False, "n_hint_kind": ""},
    "sql_table": {"db": "", "table": "", "label": "", "columns": [], "indexes": [],
                  "n": None, "n_est": None, "n_skipped": False, "n_timeout": False,
                  "count_note": ""},
}


def handle_get(path: str, q: dict) -> dict:
    name = str(path).rstrip("/").rsplit("/", 1)[-1]
    try:
        if name == "sql_catalog":
            return catalog()
        if name == "sql_tables":
            return tables((q or {}).get("db"))
        if name == "sql_table":
            return table_info((q or {}).get("db"), (q or {}).get("table"))
        return {"ok": False, "error": "未知 SQL 控制台接口：%s" % path,
                "error_kind": "not_found"}
    except SqlConsoleError as e:
        d = {"ok": False, "error": e.message, "error_kind": e.kind}
        d.update(_EMPTY_SHAPE.get(name) or {})
        return d
    except Exception as e:                                             # noqa: BLE001
        import traceback
        traceback.print_exc()
        d = {"ok": False, "error": "控制台内部错误：%s: %s" % (type(e).__name__, str(e)[:160]),
             "error_kind": "internal"}
        d.update(_EMPTY_SHAPE.get(name) or {})
        return d


def handle_post(path: str, body: dict) -> dict:
    name = str(path).rstrip("/").rsplit("/", 1)[-1]
    body = body or {}
    try:
        if name == "sql_query":
            return query(body.get("db"), body.get("sql"), body.get("limit"))
        if name == "sql_rows":
            return filter_rows(body.get("db"), body.get("table"),
                               where=body.get("where"), order_by=body.get("order_by"),
                               desc=bool(body.get("desc")), limit=body.get("limit"),
                               offset=body.get("offset"), dry_run=bool(body.get("dry_run")))
        return {"ok": False, "error": "未知 SQL 控制台接口：%s" % path,
                "error_kind": "not_found"}
    except SqlConsoleError as e:
        return {"ok": False, "error": e.message, "error_kind": e.kind}
    except Exception as e:                                             # noqa: BLE001
        import traceback
        traceback.print_exc()
        return {"ok": False, "error": "控制台内部错误：%s: %s" % (type(e).__name__, str(e)[:160]),
                "error_kind": "internal"}


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    cfg = load_config()
    cat = catalog(cfg)
    print("库 %d 个 / 合计 %.1f MB" % (cat["n_db"], cat["total_mb"]))
    for d in cat["dbs"][:8]:
        print("  %-34s %8.1f MB  %s" % (d["id"], d["size_mb"], d["mtime"]))
    if cat["dbs"]:
        t = tables(cat["dbs"][0]["id"])
        print("示例库 %s 表 %d 个" % (t["db"], t["n"]))
        for x in t["tables"][:5]:
            print("  %-24s %s 估算=%s" % (x["name"], x["kind"], x["n_hint"]))
