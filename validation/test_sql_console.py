# -*- coding: utf-8 -*-
r"""validation/test_sql_console.py — 「数据」页 SQL 查询控制台守卫（★R697，2026-11-27）

背景（业主需求）
----------------
「参照 khQuant 增加 SQL 查询界面，可以通过组合条件随时查看每一个数据库或表的数据。」
落地：`ui_v2/pages/data.html` Tab 9 + `deck/sql_console.py` + `config/sql_console.yaml`，
接口 `/api/live/sql_catalog|sql_tables|sql_table`（GET）与 `sql_query|sql_rows`（POST）。

本守卫钉住四件事（全部可复跑、不碰生产库）
------------------------------------------
A 安全：写语句/多语句/越权路径在**语句层**就被拒绝；行数上限被夹紧。
B 语义：用**临时合成库**逐条对拍 —— 数字绑定（无声明类型列）、前导零代码保持字符串、
        LIKE 通配符转义、BETWEEN/IS NULL/IN、排序分页、DESCRIBE、BLOB 转 JSON 安全值。
C 契约：catalog/tables/table 的字段集稳定（出错也返回同一形状）；运算符词表唯一真源；
        路由与页面接线存在；config 与示例模板一致。
D 超时：递归 CTE 必被中止（progress_handler + interrupt 双保险 —— 裸 `COUNT(*)` 走
        SQLite OP_Count 不进 VM，只有 interrupt 能拦住，本组用 300 ms 上限实测）。

复跑：.\.venv\Scripts\python.exe -B -X utf8 validation\test_sql_console.py
"""
import hashlib
import io
import shutil
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from deck import sql_console as sc  # noqa: E402

PASSES, FAILS = [], []
TMP_DIR = BASE / "_tmp" / "sql_guard"
TMP_DB = TMP_DIR / "probe.db"


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)[:200]) if detail else ""))


def make_probe_db():
    TMP_DIR.mkdir(parents=True, exist_ok=True)
    if TMP_DB.exists():
        TMP_DB.unlink()
    con = sqlite3.connect(str(TMP_DB))
    try:
        # ★name 列**不声明类型**：复现生产里 `PRAGMA table_info` type="" 的列（BLOB 亲和性），
        #   数字绑定 bug 就在这类列上暴露（'>= "1"' 按 INTEGER<TEXT 恒假）。
        con.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, name, v REAL, code TEXT, d TEXT)")
        con.executemany("INSERT INTO t(id,name,v,code,d) VALUES(?,?,?,?,?)", [
            (1, "alpha", 1.5, "000001", "2026-01-01"),
            (2, "beta", 2.5, "000002", "2026-01-02"),
            (3, "Gamma", None, "600000", "2026-01-03"),
            (4, "delta", 10.0, "007", "2026-01-04"),
        ])
        con.execute("CREATE TABLE b(x BLOB, n INTEGER)")
        con.execute("INSERT INTO b VALUES(x'00ff', 7)")
        con.commit()
    finally:
        con.close()


def probe_cfg():
    cfg = sc.load_config()
    cfg["roots"] = [{"path": str(TMP_DIR), "label": "守卫临时库", "recursive": False}]
    cfg["default_db"] = TMP_DB.as_posix()
    lim = dict(cfg["limits"])
    lim.update({"query_timeout_ms": 300, "count_timeout_ms": 300, "meta_timeout_ms": 200})
    cfg["limits"] = lim
    return cfg


def db_id():
    return sc._id_of(TMP_DB)


def call(fn, *a, **k):
    try:
        return fn(*a, **k)
    except sc.SqlConsoleError as e:
        return {"ok": False, "error": e.message, "error_kind": e.kind}


def main() -> int:
    make_probe_db()
    cfg = probe_cfg()
    did = db_id()

    print("== A 组：安全边界（写语句 / 多语句 / 越权路径 / 上限夹紧）==")
    for bad in ("DELETE FROM t", "UPDATE t SET name='x'", "INSERT INTO t(id) VALUES(9)",
                "DROP TABLE t", "ATTACH DATABASE 'x.db' AS x", "PRAGMA journal_mode=WAL"):
        r = call(sc.query, did, bad, cfg=cfg)
        check("A 拒绝写/危险语句：%s" % bad[:28], r.get("ok") is False and r.get("error_kind") == "readonly",
              (r.get("error_kind"), str(r.get("error"))[:50]))
    r = call(sc.query, did, "SELECT 1; DROP TABLE t", cfg=cfg)
    check("A 拒绝多语句（一次只能一条）", r.get("ok") is False and r.get("error_kind") == "bad_request",
          r.get("error_kind"))
    for bad in ("../../Windows/win.ini", "C:/Windows/win.ini", "data/cache/x.txt",
                "data/cache/../x.db"):
        r = call(sc.query, bad, "SELECT 1", cfg=cfg)
        check("A 拒绝越权/非法 db 参数：%s" % bad, r.get("ok") is False
              and r.get("error_kind") in ("bad_request", "not_found"), r.get("error_kind"))
    hard = int(cfg["limits"]["hard_max_rows"])
    r = call(sc.filter_rows, did, "t", limit=999999, cfg=cfg)
    check("A limit 夹紧到硬上限 %d" % hard, r.get("ok") and r.get("limit") == hard, r.get("limit"))
    r = call(sc.query, did, "SELECT 1", limit=999999, cfg=cfg)
    check("A 原始 SQL 的 limit 同样夹紧", r.get("ok") and r.get("limit") == hard, r.get("limit"))

    print("== B 组：语义（临时库逐条对拍）==")
    r = call(sc.query, did, "SELECT * FROM t ORDER BY id", cfg=cfg)
    check("B1 SELECT 全表 4 行", r.get("ok") and r.get("n") == 4 and r.get("columns")[:2] == ["id", "name"],
          (r.get("n"), r.get("columns")))
    r = call(sc.filter_rows, did, "t", where=[{"col": "v", "op": "ge", "value": "2"}], cfg=cfg)
    check("B2 无声明类型数字列：v >= 2 → 2 行（数字绑定）", r.get("ok") and r.get("n") == 2, r.get("n"))
    check("B2b 回显 SQL 里数字**不带引号**", ">= 2" in (r.get("sql") or ""), r.get("sql"))
    r = call(sc.filter_rows, did, "t", where=[{"col": "code", "op": "eq", "value": "000001"}], cfg=cfg)
    check("B3 前导零代码按字符串（000001 精确 1 行）", r.get("ok") and r.get("n") == 1, r.get("n"))
    r = call(sc.filter_rows, did, "t", where=[{"col": "code", "op": "in", "value": "007,600000"}], cfg=cfg)
    check("B3b IN 列表（含前导零）2 行", r.get("ok") and r.get("n") == 2, r.get("n"))
    r = call(sc.filter_rows, did, "t", where=[{"col": "name", "op": "contains", "value": "et"}], cfg=cfg)
    check("B4 contains 走 LIKE 且 1 行（beta）", r.get("ok") and r.get("n") == 1, r.get("n"))
    r = call(sc.filter_rows, did, "t", where=[{"col": "name", "op": "contains", "value": "%"}], cfg=cfg)
    check("B4b LIKE 通配符被转义（字面 % 不匹配任何行）", r.get("ok") and r.get("n") == 0, r.get("n"))
    r = call(sc.filter_rows, did, "t", where=[{"col": "v", "op": "between", "value": "1",
                                               "value2": "5"}], cfg=cfg)
    check("B5 BETWEEN 1..5 → 2 行", r.get("ok") and r.get("n") == 2, r.get("n"))
    r = call(sc.filter_rows, did, "t", where=[{"col": "v", "op": "null"}], cfg=cfg)
    check("B6 IS NULL → 1 行（Gamma）", r.get("ok") and r.get("n") == 1, r.get("n"))
    r = call(sc.filter_rows, did, "t", where=[{"col": "id", "op": "ge", "value": "1"}],
             order_by="id", desc=True, limit=2, offset=0, cfg=cfg)
    check("B7 排序+分页：DESC 前 2 行 = id 4,3", r.get("ok") and [x[0] for x in r.get("rows")] == [4, 3],
          [x[0] for x in (r.get("rows") or [])])
    check("B7b has_more=True", r.get("has_more") is True, r.get("has_more"))
    r2 = call(sc.filter_rows, did, "t", order_by="id", desc=True, limit=2, offset=2, cfg=cfg)
    check("B7c 第二页 = id 2,1", [x[0] for x in (r2.get("rows") or [])] == [2, 1],
          [x[0] for x in (r2.get("rows") or [])])
    r = call(sc.filter_rows, did, "t", where=[{"col": "id", "op": "gt", "value": "1"}],
             order_by="id", dry_run=True, cfg=cfg)
    check("B8 dry_run 只生成 SQL（无行）", r.get("ok") and r.get("dry_run") and not r.get("rows")
          and "WHERE" in (r.get("sql") or ""), r.get("sql"))
    r = call(sc.query, did, "DESCRIBE t", cfg=cfg)
    check("B9 DESCRIBE → PRAGMA table_info 形状（cid/name/type）",
          r.get("ok") and (r.get("columns") or [])[:3] == ["cid", "name", "type"], r.get("columns"))
    r = call(sc.query, did, "SELECT x, n FROM b", cfg=cfg)
    check("B10 BLOB 转 JSON 安全值（0x00ff）", r.get("ok") and r.get("rows") == [["0x00ff", 7]],
          r.get("rows"))
    r = call(sc.query, did, "PRAGMA table_info(t)", cfg=cfg)
    check("B11 只读 PRAGMA 放行", r.get("ok") and r.get("n") == 5, r.get("n"))
    r = call(sc.query, did, "EXPLAIN QUERY PLAN SELECT * FROM t", cfg=cfg)
    check("B11b EXPLAIN QUERY PLAN 放行", r.get("ok") and r.get("n") >= 1, r.get("n"))
    ti = call(sc.table_info, did, "t", cfg=cfg)
    check("B12 table_info：5 列 / 精确 4 行 / max(rowid) 估算 4",
          ti.get("ok") and len(ti.get("columns") or []) == 5 and ti.get("n") == 4
          and ti.get("n_est") == 4, (ti.get("n"), ti.get("n_est")))
    tl = call(sc.tables, did, cfg=cfg)
    check("B12b tables：t/b 两张 + 估算行数", tl.get("ok") and [x["name"] for x in tl["tables"]] == ["b", "t"],
          [x["name"] for x in (tl.get("tables") or [])])

    print("== C 组：契约 / 接线 / 配置 ==")
    cat = call(sc.catalog, cfg=cfg)
    check("C1 catalog 恰好 1 个临时库且字段稳定",
          cat.get("ok") and cat.get("n_db") == 1 and cat["dbs"][0]["id"] == did
          and all(k in cat["dbs"][0] for k in ("id", "name", "dir_label", "size_mb", "mtime")),
          cat.get("n_db"))
    ids = [o["id"] for o in cat.get("ops") or []]
    check("C2 运算符词表：id 唯一且都实现（OPS == _OP_IDS）",
          len(ids) == len(set(ids)) and set(ids) == set(sc._OP_IDS), len(ids))
    check("C2b 每个算子的 nvals ∈ {0,1,2}",
          all(int(o.get("nvals")) in (0, 1, 2) for o in cat.get("ops") or []))
    # 出错也返回稳定字段集（前端/字段体检不因参数缺失而"缺字段"）
    bad = sc.handle_get("/api/live/sql_table", {})
    check("C3 参数缺失时 sql_table 仍回稳定字段（columns/n/n_est…）",
          bad.get("ok") is False and "columns" in bad and "n" in bad and "n_est" in bad
          and "indexes" in bad, sorted(bad.keys())[:8])
    bad2 = sc.handle_get("/api/live/sql_tables", {"db": "data/cache/__nope__.db"})
    check("C3b 库不存在时 sql_tables 仍回 tables=[]", bad2.get("ok") is False
          and bad2.get("tables") == [] and bad2.get("n") == 0, bad2.get("error_kind"))
    srv = io.open(BASE / "deck" / "deck_server.py", encoding="utf-8", errors="ignore").read()
    page = io.open(BASE / "ui_v2" / "pages" / "data.html", encoding="utf-8", errors="ignore").read()
    check("C4 deck_server 接线 5 条路由 + 导入 sql_console",
          all(x in srv for x in ('"/api/live/sql_catalog"', '"/api/live/sql_tables"',
                                  '"/api/live/sql_table"', '"/api/live/sql_query"',
                                  '"/api/live/sql_rows"')) and "from deck import sql_console" in srv)
    check("C4b 页面接线（Tab id=sql / renderSql / 三条 GET 路径前缀 / POST 两条）",
          "id: 'sql'" in page and "function renderSql" in page
          and "/api/live/sql_catalog" in page and "/api/live/sql_tables?db=" in page
          and "/api/live/sql_table?db=" in page and "/api/live/sql_query" in page
          and "/api/live/sql_rows" in page)
    cfgp = BASE / "config" / "sql_console.yaml"
    exp = BASE / "config" / "sql_console.yaml.example"
    check("C5 配置与 .example 都存在且逐字节一致",
          cfgp.exists() and exp.exists()
          and hashlib.sha256(cfgp.read_bytes()).hexdigest() == hashlib.sha256(exp.read_bytes()).hexdigest())
    loaded = sc.load_config()
    check("C5b 配置可读、roots 非空、default_db 是字符串",
          bool(loaded.get("roots")) and isinstance(loaded.get("default_db"), str)
          and not loaded.get("cfg_error"), loaded.get("cfg_error") or len(loaded["roots"]))

    print("== D 组：超时（OP_Count 陷阱）==")
    t0 = time.time()
    r = call(sc.query, did, "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c) "
                            "SELECT count(*) FROM c", cfg=cfg)
    dt = time.time() - t0
    check("D1 递归 CTE 被超时中止且 ≤2s", r.get("ok") is False and r.get("error_kind") == "timeout"
          and dt < 2.0, "%.2fs %s" % (dt, r.get("error_kind")))

    print("== E 组：活体烟雾（Deck 在跑才测，否则如实跳过）==")
    try:
        with urllib.request.urlopen("http://127.0.0.1:8787/api/live/sql_catalog", timeout=20) as resp:
            body = resp.read().decode("utf-8")
        check("E1 线上 sql_catalog 200 且 n_db>=1", resp.status == 200 and '"n_db"' in body,
              len(body))
    except Exception as e:                                             # noqa: BLE001
        print("    (跳过 E 组：Deck 未就绪 %r —— 已出声不静默)" % e)

    print()
    print("=" * 64)
    print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
    if FAILS:
        for f in FAILS:
            print("   XX " + f)
    try:
        shutil.rmtree(TMP_DIR, ignore_errors=True)
    except Exception:
        pass
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
