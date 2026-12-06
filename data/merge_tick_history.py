# -*- coding: utf-8 -*-
"""data/merge_tick_history.py — 把「云盘占位恢复后」的 tick 历史库合并进当前 tick.db。

背景（2026-11-17）
------------------
`data/cache/tick.db`（3.82 GB）曾被华为云盘变成**占位文件**（dehydrated：属性 RecallOnDataAccess），
`sqlite3` 直接 `disk I/O error`。当天为了恢复「逐笔」数据，把占位文件改名为
`tick.db.dehydrated-YYYYMMDD` 留证，并新建了一个只含当日数据的 `tick.db`。
**历史没有丢**，只是暂时读不出来。

云盘恢复（文件重新水合）后，用本脚本把历史并回当前库：
  · 只插入当前库**没有的** (code, trade_time) 行 —— 幂等，跑几次结果一样；
  · 默认 dry-run，只报「历史多少行 / 已存在多少 / 将插入多少 / 日期范围」；
  · `--apply` 才写库，且先建 `(code, trade_time)` 索引（否则 2000 万行 LEFT JOIN 会退化成全表扫描）。

用法
----
    python data/merge_tick_history.py                       # dry-run（自动找最新 tick.db.dehydrated-*）
    python data/merge_tick_history.py --apply               # 真合并
    python data/merge_tick_history.py --history data/cache/tick.db.dehydrated-20261117 --apply
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from data.cache import CACHE_DIR  # noqa: E402  库路径统一走 data.cache 规范解析器

DEFAULT_DB = CACHE_DIR / "tick.db"


def _is_cloud(p: Path) -> bool:
    """True = 云盘占位（读不了）。测试可 monkeypatch。"""
    try:
        from data.ro_connect import cloud_placeholder
        return bool(cloud_placeholder(p))
    except Exception:                                                # noqa: BLE001
        return False


def _cols(con: sqlite3.Connection, table: str) -> list:
    return [r[1] for r in con.execute("PRAGMA table_info(%s)" % table)]


def _date_range(con: sqlite3.Connection, table: str) -> tuple:
    try:
        row = con.execute("SELECT MIN(substr(trade_time,1,10)), MAX(substr(trade_time,1,10)) FROM %s" % table).fetchone()
        return (row[0], row[1])
    except sqlite3.Error:
        return (None, None)


def merge(main_path: Path, hist_path: Path, apply: bool = False) -> dict:
    """把 hist 并进 main；返回统计字典。抛 ValueError/OSError 表示前置条件不满足。"""
    main_path, hist_path = Path(main_path), Path(hist_path)
    if not main_path.exists():
        raise FileNotFoundError("当前库不存在：%s" % main_path)
    if not hist_path.exists():
        raise FileNotFoundError("历史库不存在：%s" % hist_path)
    if _is_cloud(hist_path):
        raise ValueError("历史库仍是云盘占位（读不了）：%s —— 等云盘恢复水合后再跑本脚本" % hist_path)

    con = sqlite3.connect(str(main_path), timeout=120)
    try:
        if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='tick'").fetchone():
            raise ValueError("当前库没有 tick 表：%s" % main_path)
        hist = sqlite3.connect(str(hist_path), timeout=60)
        try:
            if not hist.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='tick'").fetchone():
                raise ValueError("历史库没有 tick 表：%s" % hist_path)
            c_main, c_hist = _cols(con, "tick"), _cols(hist, "tick")
            if c_main != c_hist:
                raise ValueError("两边 tick 表结构不同，拒绝合并：\n  当前=%s\n  历史=%s" % (c_main, c_hist))
            hist_rows = hist.execute("SELECT COUNT(*) FROM tick").fetchone()[0]
            hist_range = _date_range(hist, "tick")
            # ★不用 URI（Python 的 ATTACH 对 file: URI 支持不稳，实测 Windows/3.13 报 unable to open）
            #   历史库只读语义靠"我们只 SELECT 它、只 INSERT main"，不改 hist。
            con.execute("ATTACH DATABASE ? AS hist", (str(hist_path),))
            try:
                overlap = con.execute(
                    "SELECT COUNT(*) FROM hist.tick h WHERE EXISTS "
                    "(SELECT 1 FROM main.tick t WHERE t.code=h.code AND t.trade_time=h.trade_time)"
                ).fetchone()[0]
                to_insert = hist_rows - overlap
                main_before = con.execute("SELECT COUNT(*) FROM main.tick").fetchone()[0]
                main_range_before = _date_range(con, "main.tick")
                result = {"hist": str(hist_path), "hist_rows": hist_rows, "hist_range": hist_range,
                          "main_rows_before": main_before, "overlap": overlap, "to_insert": to_insert,
                          "applied": False}
                if apply and to_insert > 0:
                    # ★索引要写成 `CREATE INDEX main.名字 ON tick(...)`；
                    #   `ON main.tick(...)` 是非法 SQL（near "." syntax error，实测）。
                    con.execute("CREATE INDEX IF NOT EXISTS main.idx_tick_code_time ON tick(code, trade_time)")
                    con.execute(
                        "INSERT INTO main.tick SELECT h.* FROM hist.tick h WHERE NOT EXISTS "
                        "(SELECT 1 FROM main.tick t WHERE t.code=h.code AND t.trade_time=h.trade_time)")
                    con.commit()
                    result["main_rows_after"] = con.execute("SELECT COUNT(*) FROM main.tick").fetchone()[0]
                    result["main_range_after"] = _date_range(con, "main.tick")
                    result["applied"] = True
                else:
                    result["main_rows_after"] = main_before
                    result["main_range_after"] = main_range_before
                return result
            finally:
                try:
                    con.execute("DETACH DATABASE hist")
                except sqlite3.Error:
                    pass
        finally:
            hist.close()
    finally:
        con.close()


def _default_history() -> Path:
    cands = sorted(CACHE_DIR.glob("tick.db.dehydrated-*"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not cands:
        raise SystemExit("[merge] 找不到 tick.db.dehydrated-*（历史库不在？用 --history 指定）")
    return cands[0]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="合并 tick 历史库（云盘恢复后）")
    ap.add_argument("--db", default=str(DEFAULT_DB))
    ap.add_argument("--history", default="")
    ap.add_argument("--apply", action="store_true", help="真合并（默认 dry-run）")
    a = ap.parse_args(argv)
    hist = Path(a.history) if a.history else _default_history()
    try:
        r = merge(Path(a.db), hist, apply=a.apply)
    except (OSError, ValueError) as e:
        print("[merge] 拒绝：%s" % e)
        return 2
    print("[merge] 历史库 : %s  %s 行  %s" % (r["hist"], r["hist_rows"], r["hist_range"]))
    print("[merge] 当前库 : %s 行（合并前）  %s" % (r["main_rows_before"], r["main_range_after"] if r["applied"] else "（未写）"))
    print("[merge] 重叠   : %s 行；将插入 %s 行" % (r["overlap"], r["to_insert"]))
    if r["applied"]:
        print("[merge] 已合并 → %s 行  %s" % (r["main_rows_after"], r["main_range_after"]))
    else:
        print("[merge] dry-run：加 --apply 才写库（幂等，可重复跑）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
