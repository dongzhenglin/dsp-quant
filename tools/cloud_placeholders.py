# -*- coding: utf-8 -*-
"""tools/cloud_placeholders.py — 云盘占位（dehydrated）文件普查 + 处置建议（★2026-11-17）

为什么需要
----------
华为云盘会把"久未访问"的文件变成**占位文件**（dehydrated）：
  · `exists()` 仍为 True、`stat().st_size` 仍是原大小；
  · 但一读就 `OSError [Errno 22]` / `sqlite3 disk I/O error` / `WinError 426 云操作超时`。
本仓 2026-11 已因此踩过 6 次：`finance.db` / `avg_price.db` / `unified.db` / `tick.db` /
`moneyflow_board.db` / `etf_nt.db`（全部表现为"脚本突然 disk I/O error"），排查成本很高。

判据（与 `data/ro_connect.cloud_placeholder` 同口径）
------------------------------------------------------
`GetFileAttributesW` 命中以下任一位即视为占位：
  · 0x400000 FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS（云分层：读时召回）
  · 0x40000  FILE_ATTRIBUTE_RECALL_ON_OPEN
  · 0x1000   FILE_ATTRIBUTE_OFFLINE

用法
----
    python tools/cloud_placeholders.py                 # 人类可读表
    python tools/cloud_placeholders.py --json          # 机器可读
    python tools/cloud_placeholders.py --root data     # 只扫子目录
    python tools/cloud_placeholders.py --strict        # 有「在役占位」（非 *.dehydrated-*）时 rc=1

分类建议（脚本按文件名给出 `hint`）：
  · `*.dehydrated-*` / `*.corrupt-*` ⇒ 历史留证副本，**不算在役**（保留，云盘恢复后可合并/比对）
  · 数据库（.db）⇒ 先看有没有本地副本/能否重生成；不能就改名让位 + 重建（见 docs 改造记录 11-16/11-17）
  · 日志/JSON ⇒ 多为可重生成或"读不出按空处理"
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
SKIP_DIRS = {".venv", "runtime", "vendor", "node_modules", ".git", "__pycache__", "archive_old",
             "_dup_quarantine"}
FLAGS = {0x400000: "RecallOnDataAccess", 0x40000: "RecallOnOpen", 0x1000: "Offline"}


def attrs(p: Path) -> int:
    try:
        return ctypes.windll.kernel32.GetFileAttributesW(str(p))
    except Exception:                                                # noqa: BLE001
        return -1


def is_placeholder(p: Path) -> bool:
    a = attrs(p)
    return a not in (-1, 0xFFFFFFFF) and bool(a & 0x400000 or a & 0x40000 or a & 0x1000)


def probe(p: Path) -> str:
    """★2026-11-17 增：别只看属性位 —— 属性在、内容其实已缓存的文件是**可读**的。

    返回：
      · "readable"  属性位在，但能读到字节（内容已本地缓存 / 已水合）⇒ 可以合并/比对/删，不是阻塞
      · "unreadable" 真读不出来（OSError / 0 字节）⇒ 才是"等云盘恢复"的那一类
    """
    try:
        with open(p, "rb") as fh:
            b = fh.read(1)
        return "readable" if b else "unreadable"
    except OSError:
        return "unreadable"


def classify(rel: str) -> tuple:
    """→ (in_service: bool, kind: str, hint: str)"""
    name = os.path.basename(rel).lower()
    if ".dehydrated-" in name or ".corrupt-" in name:
        return False, "archive", "历史留证副本：保留；云盘恢复后按需合并/比对，确认无误再删"
    if name.endswith(".db"):
        return True, "db", "在役数据库：优先找本地副本；否则改名让位并重建（或等云盘恢复），别原地读写"
    if name.endswith((".log", ".log.gz")):
        return True, "log", "日志：可重跑生成；不影响业务，可忽略或删除"
    if name.endswith(".json"):
        return True, "json", "JSON 产物：确认生产者后重生成；读取方应容错（按空处理）"
    return True, "file", "其它文件：确认是否有本地副本/可重生成"


def verify_db(p: Path) -> dict:
    """对可读的 .db 做只读体检（表/行数/日期范围），供"合并或删除"前比对。"""
    import sqlite3
    out = {"path": str(p), "ok": False}
    try:
        con = sqlite3.connect("file:%s?mode=ro" % str(p).replace("\\", "/"), uri=True, timeout=20)
    except Exception as e:                                            # noqa: BLE001
        out["error"] = "open: %s" % str(e)[:120]
        return out
    try:
        tabs = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        info = {}
        for t in tabs[:8]:
            try:
                n = con.execute("SELECT COUNT(*) FROM %s" % t).fetchone()[0]
                info[t] = n
            except Exception:                                        # noqa: BLE001
                continue
        out.update({"ok": True, "tables": len(tabs), "rows": info})
    except Exception as e:                                            # noqa: BLE001
        out["error"] = str(e)[:120]
    finally:
        con.close()
    return out


def scan(root: Path):
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for fn in filenames:
            p = Path(dirpath) / fn
            if not is_placeholder(p):
                continue
            try:
                rel = str(p.relative_to(BASE))
            except ValueError:
                rel = str(p)
            try:
                size = p.stat().st_size
            except OSError:
                size = -1
            in_service, kind, hint = classify(rel)
            state = probe(p)
            row = {"path": rel, "size": size, "attrs": hex(attrs(p)),
                   "in_service": in_service, "kind": kind, "state": state, "hint": hint}
            if state == "readable" and rel.lower().endswith(".db"):
                row["db"] = verify_db(p)
            out.append(row)
    out.sort(key=lambda r: (not r["in_service"], r["state"] == "unreadable", -r["size"]))
    return out


def live_counterpart(rel: str) -> str:
    """`x.db.dehydrated-20261117` / `x.db.corrupt-20261116` → `x.db`（现役同名文件）。"""
    name = os.path.basename(rel)
    for marker in (".dehydrated-", ".corrupt-"):
        i = name.lower().find(marker)
        if i > 0:
            return str(Path(rel).with_name(name[:i]))
    return rel


def compare(a: dict) -> dict:
    """★2026-11-17：archive DB 与现役同名库的只读比对（决定"能不能删"）。

    返回 {verdict: 'delete-ok' | 'keep' | 'unreadable' | 'no-live', detail: {...}}
      · delete-ok：archive 可读、现役可读，且 archive 的每个表行数 ≤ 现役（说明现役已覆盖）
      · keep     ：archive 有现役没有的行/表 ⇒ 先按 §11/§10 合并，别删
      · no-live  ：现役同名库不存在 ⇒ 只能当唯一副本保留（或改名恢复）
    """
    import sqlite3
    arc = BASE / a["path"]
    live_rel = live_counterpart(a["path"])
    live = BASE / live_rel
    out = {"archive": a["path"], "live": live_rel,
           "archive_readable": a.get("state") == "readable", "live_exists": live.exists()}
    if not out["archive_readable"]:
        out["verdict"] = "unreadable"
        return out
    if not live.exists():
        out["verdict"] = "no-live"
        return out
    def counts(p):
        con = sqlite3.connect("file:%s?mode=ro" % str(p).replace("\\", "/"), uri=True, timeout=20)
        try:
            tabs = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            return {t: con.execute("SELECT COUNT(*) FROM %s" % t).fetchone()[0] for t in tabs}
        finally:
            con.close()
    try:
        ca, cl = counts(arc), counts(live)
    except Exception as e:                                          # noqa: BLE001
        out["verdict"] = "keep"
        out["error"] = str(e)[:150]
        return out
    out["archive_rows"], out["live_rows"] = ca, cl
    missing = {t: ca[t] - cl.get(t, 0) for t in ca if ca[t] > cl.get(t, 0)}
    out["archive_only_rows"] = missing
    out["verdict"] = "keep" if missing else "delete-ok"
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="云盘占位文件普查")
    ap.add_argument("--root", default="")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--strict", action="store_true", help="存在「在役占位」时返回 1")
    ap.add_argument("--compare", action="store_true", help="对可读的 archive DB 与现役库比对（能否删）")
    ap.add_argument("--purge", action="store_true", help="删掉 verdict=delete-ok 的 archive（先 --compare 复核）")
    ap.add_argument("--yes", action="store_true", help="配合 --purge：不再确认")
    a = ap.parse_args(argv)
    root = (BASE / a.root) if a.root else BASE
    rows = scan(root)
    live = [r for r in rows if r["in_service"]]
    readable = [r for r in rows if r["state"] == "readable"]
    unreadable = [r for r in rows if r["state"] == "unreadable"]

    if a.compare or a.purge:
        verdicts = []
        for r in rows:
            if r["in_service"]:
                continue
            # ★archive 名是 `x.db.dehydrated-YYYYMMDD`，不能只看 endswith(".db")；
            #   用「现役同名文件」判断是不是数据库。
            if not live_counterpart(r["path"]).lower().endswith(".db"):
                continue
            v = compare(r)
            verdicts.append(v)
            print("  %-9s %s" % (v["verdict"], v["archive"]))
            if v.get("archive_only_rows"):
                print("          archive 独有行：%s" % v["archive_only_rows"])
        if a.purge:
            dels = [v for v in verdicts if v["verdict"] == "delete-ok"]
            if not dels:
                print("没有 verdict=delete-ok 的 archive —— 无可删除项（云盘未恢复时属正常）")
                return 0
            if not a.yes:
                print("将删除 %d 个已核对 archive（%s）。确认请加 --yes" % (len(dels), ", ".join(v["archive"] for v in dels)))
                return 0
            for v in dels:
                p = BASE / v["archive"]
                try:
                    p.unlink()
                    print("  已删 %s" % v["archive"])
                except OSError as e:
                    print("  删除失败 %s：%s" % (v["archive"], e))
        return 0

    if a.json:
        print(json.dumps({"root": str(root), "found": len(rows), "in_service": len(live),
                          "readable": len(readable), "unreadable": len(unreadable), "rows": rows},
                         ensure_ascii=False, indent=1))
    else:
        print("云盘占位文件：%d 个（在役 %d · 可读 %d · 真不可读 %d）"
              % (len(rows), len(live), len(readable), len(unreadable)))
        for r in rows:
            tag = "★在役" if r["in_service"] else "  历史"
            st = "可读" if r["state"] == "readable" else "不可读"
            print("  %s  %-9s %-4s %12d  %-6s %s"
                  % (tag, r["attrs"], st, r["size"], r["kind"], r["path"]))
            if r.get("db"):
                db = r["db"]
                print("          DB: %s" % ("ok tables=%s rows=%s" % (db.get("tables"), db.get("rows"))
                                              if db.get("ok") else "open 失败: %s" % db.get("error")))
            print("          → %s" % r["hint"])
        if unreadable:
            print("\n★ 真不可读的占位（需等云盘恢复水合）：%d 个，共 %.2f GB"
                  % (len(unreadable), sum(x["size"] for x in unreadable) / 2 ** 30))
        if readable:
            print("★ 属性位在但**能读**：%d 个，共 %.2f GB —— 可直接合并/比对后删，不算阻塞"
                  % (len(readable), sum(x["size"] for x in readable) / 2 ** 30))
    return 1 if (a.strict and live) else 0


if __name__ == "__main__":
    raise SystemExit(main())
