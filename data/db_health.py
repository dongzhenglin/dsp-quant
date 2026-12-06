# -*- coding: utf-8 -*-
r"""data/db_health.py — 写库失败的三分法（锁 / 坏库 / 环境）+ 先备份再动手

═══ 为什么有这一层（2026-11-21，借鉴 khQuant `duckdb_storage/wal_repair.py:92`）═══
现状 `data/sync_astock_data.py:105 write_retry` 只认「locked/busy」并**盲退避 40 次**：
对「库真坏（`database disk image is malformed`）」「文件是云盘占位（`disk I/O error` / `Errno 22`）」
重试 40 次既无意义、又把真因埋进日志。khQuant 的做法是先分类：
    占用 → 不修，等人退；环境（权限/磁盘满/内存/版本）→ 不碰文件；损坏（白名单）→ 先备份再修；
    没认出来的 → 不修（"为防误删数据"）。
本模块把同一套判据落到 SQLite：
* `classify(exc)`      → kind ∈ lock / corrupt / env / unknown（+ 是否可重试 + 处置建议）
* `quick_check(path)`  → ok / malformed / unreadable / missing（**证据**，不猜）
* `backup_sidecars()`  → 只备份 `-wal/-shm` + 记录主库 size/mtime（主库 8 GB，不整份复制）
* `guard_write()`      → `write_retry` 的替代品：锁→退避；坏库/环境→**一次就说清**并抛 `DbHealthError`

═══ 边界（不可违反）═══
1. **绝不自动删主库/自动重建空库**：本模块只备份 sidecar、只读诊断；删/重建必须人来做。
2. **删 WAL 会丢未 checkpoint 的已提交数据** ⇒ 本模块**不删**任何文件（khQuant 的"删 WAL"是它的
   DuckDB 场景；我们 8 GB 单库 + WAL 的风险收益比不同）。
3. 备份只在 `corrupt` 且调用方显式允许时发生；备份失败 ⇒ 抛出，不继续。

用法：
    from data.db_health import classify, diagnose, guard_write
    guard_write(con, _flush, db_path=MONEYFLOW_DB, log_fn=log)

CLI：``python data/db_health.py --check data/cache/bars.db``
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import time
from datetime import datetime
from pathlib import Path

__all__ = ["DbHealthError", "backup_sidecars", "classify", "db_path_of", "diagnose",
           "guard_write", "quick_check", "selftest"]

LOCK = "lock"
CORRUPT = "corrupt"
ENV = "env"
UNKNOWN = "unknown"

#: 锁冲突（唯一"该等"的一类）
_LOCK_MARKERS = ("database is locked", "database table is locked", "database schema is locked",
                 "busy", "locked")

#: 真·坏库白名单（khQuant 同款思路：只修真坏，且先备份）
_CORRUPT_MARKERS = ("database disk image is malformed", "file is not a database",
                    "not a valid database", "database corruption", "database page corruption",
                    "malformed", "corrupt", "checksum", "serialization error")

#: 环境类（碰文件只会二次伤害）
_ENV_MARKERS = (
    ("disk i/o error", "云盘占位/IO 错误（先看 data/cloud_placeholders.py 的判定）"),
    ("errno 22", "云盘占位（文件被云端改成占位符）"),
    ("winerror 426", "云盘操作超时/占位"),
    ("cloud file provider", "云盘客户端未运行"),
    ("unable to open database file", "路径不存在/无权限"),
    ("permission denied", "无权限"),
    ("disk full", "磁盘满"),
    ("database or disk is full", "磁盘满"),
    ("readonly database", "库是只读的（不要用只读连接写）"),
    ("out of memory", "内存不足"),
)


class DbHealthError(RuntimeError):
    """写库失败的**已分类**异常：`kind` 可直接被判据使用，`detail` 给运维看。"""

    def __init__(self, kind, reason, detail=None):
        self.kind = kind
        self.reason = reason
        self.detail = detail or {}
        super().__init__("[db_health:%s] %s" % (kind, reason))


def _text(exc) -> str:
    return ("%s: %s" % (type(exc).__name__, exc)).lower()


def classify(exc) -> dict:
    """异常 → {kind, retriable, reason, hint}。判据顺序：锁 → 坏库 → 环境 → 未识别。"""
    t = _text(exc)
    if any(m in t for m in _LOCK_MARKERS) and "malformed" not in t:
        return {"kind": LOCK, "retriable": True, "reason": "被别的进程持有写锁",
                "hint": "退避重试（本类唯一该等的）"}
    if any(m in t for m in _CORRUPT_MARKERS):
        return {"kind": CORRUPT, "retriable": False, "reason": "库文件损坏",
                "hint": "先备份 -wal/-shm 并跑 quick_check；不要盲目重试"}
    for marker, hint in _ENV_MARKERS:
        if marker in t:
            return {"kind": ENV, "retriable": False, "reason": hint, "hint": "不碰文件，先修环境"}
    return {"kind": UNKNOWN, "retriable": False, "reason": "未识别的错误（为防误删数据不修）",
            "hint": "保留现场，人工判断"}


def db_path_of(con) -> str | None:
    """从 sqlite3 连接取主库文件路径（用于诊断/备份定位）"""
    try:
        for row in con.execute("PRAGMA database_list"):
            if str(row[1]) == "main" and row[2]:
                return str(row[2])
    except Exception:
        pass
    return None


def quick_check(path, timeout=15) -> dict:
    """只读体检：返回 {status, detail}；status ∈ ok / malformed / unreadable / missing。"""
    p = Path(path)
    if not p.exists():
        return {"status": "missing", "detail": "文件不存在"}
    try:
        con = sqlite3.connect("file:%s?mode=ro" % p.as_posix(), uri=True, timeout=timeout)
    except sqlite3.Error as e:
        return {"status": "unreadable", "detail": str(e)}
    try:
        row = con.execute("PRAGMA quick_check(1)").fetchone()
        val = str(row[0]) if row else "unknown"
        return {"status": "ok" if val.lower() == "ok" else "malformed", "detail": val}
    except (sqlite3.DatabaseError, OSError) as e:
        c = classify(e)
        status = "malformed" if c["kind"] == CORRUPT else "unreadable"
        return {"status": status, "detail": str(e)}
    finally:
        try:
            con.close()
        except Exception:
            pass


def backup_sidecars(path, dest_dir=None) -> dict:
    """把 `-wal/-shm/-journal` 复制一份，并记录主库 size/mtime；**主库不复制**（8 GB）。

    返回 {dir, files:[{src,dst,bytes,ok}], db:{size,mtime}, ok}
    """
    p = Path(path)
    dest = Path(dest_dir) if dest_dir else (p.parent / "_db_backup" /
                                            datetime.now().strftime("%Y%m%d_%H%M%S"))
    dest.mkdir(parents=True, exist_ok=True)
    files = []
    for suf in ("-wal", "-shm", "-journal"):
        src = Path(str(p) + suf)
        if not src.exists():
            continue
        dst = dest / src.name
        shutil.copy2(src, dst)
        ok = dst.stat().st_size == src.stat().st_size
        files.append({"src": str(src), "dst": str(dst), "bytes": src.stat().st_size, "ok": ok})
    db = {"size": p.stat().st_size if p.exists() else 0,
          "mtime": p.stat().st_mtime if p.exists() else 0}
    meta = {"db": str(p), "db_size": db["size"], "db_mtime": db["mtime"],
            "files": files, "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    (dest / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1),
                                    encoding="utf-8")
    return {"dir": str(dest), "files": files, "db": db,
            "ok": all(f["ok"] for f in files)}


def diagnose(exc, db_path=None, allow_backup=True) -> dict:
    """分类 + （必要时）只读体检 + （损坏且允许时）备份 sidecar。**不修、不删。**"""
    c = classify(exc)
    out = dict(c)
    out["error"] = "%s: %s" % (type(exc).__name__, exc)
    if db_path:
        out["db"] = str(db_path)
        if c["kind"] in (CORRUPT, UNKNOWN):
            out["quick_check"] = quick_check(db_path)
            if c["kind"] == CORRUPT and allow_backup:
                try:
                    out["backup"] = backup_sidecars(db_path)
                except Exception as e:                      # 备份失败必须暴露
                    out["backup"] = {"ok": False, "error": str(e)}
    return out


def guard_write(con, fn, tries=40, base=0.5, cap=15.0, db_path=None,
                allow_backup=True, log_fn=None) -> int:
    """`write_retry` 的替代品：锁→退避；坏库/环境→**一次就说清**（抛 DbHealthError）。

    返回实际尝试次数（成功时）。与 `sync_astock_data.write_retry` 的行为差异：
    · 非锁类错误**不再重试 40 次**，而是立刻分类抛出（避免把真因埋掉、也避免二次伤害）；
    · 坏库会附上 `quick_check` 结论与 sidecar 备份路径（`detail`）。
    """
    delay = base
    attempts = 0
    for i in range(max(1, int(tries))):
        attempts += 1
        try:
            fn()
            return attempts
        except (sqlite3.OperationalError, sqlite3.DatabaseError, OSError) as e:
            c = classify(e)
            if c["kind"] == LOCK and i < tries - 1:
                try:
                    con.rollback()          # 重入前必须清掉半截事务，否则一直撞同一个锁
                except Exception:
                    pass
                if log_fn:
                    log_fn("    [db] 写锁被占（%s）⇒ %.1fs 后重试（第 %d/%d 次）"
                           % (e, delay, i + 1, tries))
                time.sleep(delay)
                delay = min(delay * 2, cap)
                continue
            info = diagnose(e, db_path, allow_backup=allow_backup)
            raise DbHealthError(info["kind"], info["reason"], info) from e
    # 理论不可达（循环末次必抛）
    raise DbHealthError(LOCK, "重试耗尽", {"attempts": attempts})


def selftest() -> list:
    import tempfile

    out = []

    def chk(name, ok, detail=""):
        out.append((name, bool(ok), detail))

    chk("① 锁 → lock/可重试",
        classify(sqlite3.OperationalError("database is locked"))["kind"] == LOCK
        and classify(sqlite3.OperationalError("database is locked"))["retriable"])
    chk("② malformed → corrupt/不可重试",
        classify(sqlite3.DatabaseError("database disk image is malformed"))["kind"] == CORRUPT)
    chk("③ 云盘占位 → env",
        classify(OSError(22, "disk I/O error"))["kind"] == ENV)
    chk("④ 未识别 → unknown（不修）",
        classify(ValueError("boom"))["kind"] == UNKNOWN)

    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        good = td / "good.db"
        c = sqlite3.connect(good); c.execute("CREATE TABLE t (a)"); c.execute("INSERT INTO t VALUES (1)")
        c.commit(); c.close()
        chk("⑤ 好库 quick_check=ok", quick_check(good)["status"] == "ok", quick_check(good))

        bad = td / "bad.db"
        bad.write_bytes(b"not a sqlite file at all" * 10)
        chk("⑥ 垃圾文件 quick_check=malformed", quick_check(bad)["status"] == "malformed",
            quick_check(bad))

        Path(str(good) + "-wal").write_bytes(b"x" * 128)
        b = backup_sidecars(good)
        chk("⑦ sidecar 备份且大小一致", b["ok"] and len(b["files"]) == 1, b["files"])
        chk("⑧ 备份目录有 meta.json", (Path(b["dir"]) / "meta.json").exists())

        # ⑨ guard_write：两次锁后成功 ⇒ 尝试 3 次
        con = sqlite3.connect(":memory:")
        state = {"n": 0}

        def flaky():
            state["n"] += 1
            if state["n"] < 3:
                raise sqlite3.OperationalError("database is locked")
            con.execute("SELECT 1")
        n = guard_write(con, flaky, tries=5, base=0.001, cap=0.002)
        chk("⑨ 锁退避两次后成功 ⇒ attempts=3", n == 3 and state["n"] == 3, n)

        # ⑩ guard_write：坏库 ⇒ 立刻抛 DbHealthError（attempts 只 1 次）
        state2 = {"n": 0}

        def broken():
            state2["n"] += 1
            raise sqlite3.DatabaseError("database disk image is malformed")
        try:
            guard_write(con, broken, tries=40, base=0.001, db_path=bad)
            chk("⑩ 坏库立即抛 DbHealthError", False, "未抛出")
        except DbHealthError as e:
            chk("⑩ 坏库立即抛 DbHealthError（不盲退避 40 次）",
                e.kind == CORRUPT and state2["n"] == 1 and e.detail.get("quick_check", {}).get("status") == "malformed",
                {"attempts": state2["n"], "qc": e.detail.get("quick_check")})
        con.close()
    return out


def _main() -> int:
    import argparse
    ap = argparse.ArgumentParser(description="SQLite 写库失败三分法 / 只读体检")
    ap.add_argument("--check", default=None, help="只读体检某个 .db")
    a = ap.parse_args()
    if a.check:
        print(json.dumps(quick_check(a.check), ensure_ascii=False))
        return 0
    tests = selftest()
    bad = 0
    for name, ok, detail in tests:
        print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))
        bad += 0 if ok else 1
    print("PASS %d / FAIL %d" % (len(tests) - bad, bad))
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(_main())
