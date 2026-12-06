# -*- coding: utf-8 -*-
r"""scripts/normalize_code_tables.py — 存量代码列格式归一（★2026-10-09 用户报障修复）。

## 为什么有它

用户报障：「部分表格中存在**前缀+六位代码**的情况，比如 `sz920061`，导致**数据无法下载**，
**程序运行不准确**」。全库实测（67 个 db）后确认：真正"带前缀"的**存量数据**只有
`sentiment_ext.db` 的两列（上游 levistock parquet 原值），而它们没有任何 Python 消费方
⇒ 归一属**数据卫生修复**，风险低。

三层防线（本脚本是第三层）：
  ① 读时归一 —— `data/code_norm.py`（单一事实来源，任意写法 → 后缀式/各源 symbol）；
  ② 写入侧归一 —— `data/fetch_cls_market.py::_secu()`（新数据入库即标准写法）；
  ③ **存量归一 —— 本脚本**（配置 `config/code_normalize_targets.yaml` 驱动）。

## 判据

  · 目标列只来自配置（不在代码里硬编码库/表/列）；
  · 只改**能识别为 A 股代码**的取值（`data/code_norm.to_suffix` 认不出来就原样保留）；
  · 归一后若与既有值**撞车**（同表同 PK 组合会冲突）⇒ 默认 `--apply` 前先报冲突行数（除非 `--force`）；
  · 默认 `--dry-run`（不动数据）；`--status` 只体检；`--apply` 才写。

## 用法

    .\.venv\Scripts\python.exe -X utf8 scripts\normalize_code_tables.py --status
    .\.venv\Scripts\python.exe -X utf8 scripts\normalize_code_tables.py --dry-run
    .\.venv\Scripts\python.exe -X utf8 scripts\normalize_code_tables.py --apply
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

try:
    import yaml
except Exception:                                    # pragma: no cover
    yaml = None

CONF = BASE / "config" / "code_normalize_targets.yaml"


def load_targets(conf: Path = CONF) -> tuple:
    """→ (db_root, targets)；配置缺失返回 (`data/cache`, [])。"""
    if yaml is None or not conf.exists():
        return BASE / "data" / "cache", []
    try:
        spec = yaml.safe_load(conf.read_text(encoding="utf-8")) or {}
    except Exception:
        return BASE / "data" / "cache", []
    root = BASE / str(spec.get("db_root") or "data/cache")
    out = []
    for t in (spec.get("targets") or []):
        if isinstance(t, dict) and t.get("db") and t.get("table") and t.get("column"):
            out.append({"db": str(t["db"]), "table": str(t["table"]), "column": str(t["column"])})
    return root, out


def _norm(v):
    """任意写法 → 本仓标准后缀式；认不出来返回 None（表示"不该动"）。"""
    try:
        from data.code_norm import to_suffix
    except Exception:
        return None
    s = str(v or "").strip()
    if not s:
        return None
    n = to_suffix(s)
    return n if (n and n != s) else None


def _conn(p: Path) -> sqlite3.Connection:
    con = sqlite3.connect("file:%s?mode=ro" % p.as_posix(), uri=True, timeout=60)
    con.execute("PRAGMA busy_timeout=60000")
    return con


def analyze(target: dict, db_root: Path) -> dict:
    """只读分析一列：distinct 取值 → (原值, 归一值) 与冲突计数。"""
    p = db_root / target["db"]
    res = {"db": str(p), "table": target["table"], "column": target["column"],
           "exists": p.exists(), "distinct": 0, "changes": [], "errors": []}
    if not p.exists():
        return res
    con = _conn(p)
    try:
        try:
            rows = con.execute('SELECT "%s", COUNT(*) FROM "%s" GROUP BY 1'
                               % (target["column"], target["table"])).fetchall()
        except sqlite3.Error as e:
            res["errors"].append(str(e))
            return res
        res["distinct"] = len(rows)
        for val, cnt in rows:
            new = _norm(val)
            if new:
                res["changes"].append((val, new, int(cnt)))
    finally:
        con.close()
    return res


def apply_target(target: dict, db_root: Path, force: bool = False) -> dict:
    """执行 UPDATE（逐 distinct 值）；返回 {changed_rows, distinct_changed, conflicts}。"""
    p = db_root / target["db"]
    out = {"changed_rows": 0, "distinct_changed": 0, "conflicts": 0}
    if not p.exists():
        return out
    con = sqlite3.connect(str(p), timeout=180)
    con.execute("PRAGMA busy_timeout=180000")
    try:
        for val, new, cnt in analyze(target, db_root)["changes"]:
            hit = con.execute('SELECT COUNT(*) FROM "%s" WHERE "%s"=?'
                              % (target["table"], target["column"]), (new,)).fetchone()[0]
            if hit and not force:
                out["conflicts"] += int(hit)
                print("    [skip] %r → %r 会与既有 %d 行撞车（--force 可强改）" % (val, new, hit))
                continue
            cur = con.execute('UPDATE "%s" SET "%s"=? WHERE "%s"=?'
                              % (target["table"], target["column"], target["column"]), (new, val))
            n = cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
            out["changed_rows"] += n
            out["distinct_changed"] += 1
            print("    [ok  ] %r → %r ：%d 行" % (val, new, n))
        con.commit()
    finally:
        con.close()
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="存量代码列格式归一（用户报障修复）")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--status", action="store_true", help="只体检（不显示逐值明细）")
    g.add_argument("--dry-run", action="store_true", help="预演（默认）")
    g.add_argument("--apply", action="store_true", help="执行写入")
    ap.add_argument("--force", action="store_true", help="撞车时也强改")
    ap.add_argument("--conf", default=str(CONF))
    a = ap.parse_args(argv)

    db_root, targets = load_targets(Path(a.conf))
    print("== 存量代码列归一 ==")
    print("配置：%s" % a.conf)
    print("库根：%s" % db_root)
    if not targets:
        print("!! 配置里没有 targets ⇒ 无事可做（★跳过不等于验证）")
        return 1
    total_rows = total_vals = total_skip = 0
    print()
    for t in targets:
        r = analyze(t, db_root)
        if not r["exists"]:
            print("-- %s :: %s.%s ：库不存在，跳过" % (t["db"], t["table"], t["column"]))
            continue
        if r["errors"]:
            print("-- %s :: %s.%s ：读取失败 %s" % (t["db"], t["table"], t["column"], r["errors"]))
            continue
        n = sum(c for _, _, c in r["changes"])
        print("-- %s :: %s.%s ：distinct=%d ｜ 待归一 %d 个取值 / %d 行"
              % (t["db"], t["table"], t["column"], r["distinct"], len(r["changes"]), n))
        if a.status:
            for val, new, cnt in r["changes"][:5]:
                print("     · %r → %r （%d 行）" % (val, new, cnt))
            if len(r["changes"]) > 5:
                print("     · … 共 %d 个" % len(r["changes"]))
        total_rows += n
        total_vals += len(r["changes"])
        total_skip += (r["distinct"] - len(r["changes"]))
    print()
    print("汇总：待归一 %d 个取值 / %d 行 ｜ 已标准 %d 个取值" % (total_vals, total_rows, total_skip))
    if not a.apply:
        print("（预演模式，未写数据；加 --apply 执行）")
        return 0
    print()
    print("== 写入 ==")
    done_rows = done_vals = done_conf = 0
    for t in targets:
        o = apply_target(t, db_root, force=a.force)
        done_rows += o["changed_rows"]
        done_vals += o["distinct_changed"]
        done_conf += o["conflicts"]
    print()
    print("完成：改写 %d 个取值 / %d 行 ｜ 撞车跳过 %d 行" % (done_vals, done_rows, done_conf))
    print("复算：.venv\\Scripts\\python.exe -X utf8 scripts\\normalize_code_tables.py --status")
    return 0


if __name__ == "__main__":
    sys.exit(main())
