# -*- coding: utf-8 -*-
r"""scripts/fix_bar_meta_rows.py — ★R683：把 `bars.db::bar_meta` 的 rows/起止日**按真实行数重算**

背景（2026-11-27 实测）
----------------------
`data/cache.py::put_daily`（单只）会维护 `bar_meta`，但**批量路径 `put_daily_batch` 原来不维护** ——
而每日增量走的正是批量路径。后果：

```
bar_meta 行数 = 17,062 ｜ daily_bar 分组 = 17,062（无缺失）
漂移 5,109 条：rows 不符 2,533 条 + 起止日不符 2,576 条
样例：002717.SZ none  meta.rows=2,512 / 实际=2,908（少 396）
```

⇒ `covers()` 与 `MAX(end_date)` 的读者看到的是**缩水的覆盖**（重复拉取；`bulk_loader_akshare`
还把 `MAX(end_date)` 当"已入库最后交易日"，判断偏保守）。R683 已让 `put_daily_batch` 维护 meta
（源头修），本脚本负责**存量**重算。

口径：`rows = COUNT(*)`、`start_date = MIN(date)`、`end_date = MAX(date)`，按 `(code, adjust)`。
安全：默认预演；`--apply` 先 dump 受影响行到 `_tmp/bar_meta_fix_<ts>.json`（可原路还原）。

用法：
    .venv\Scripts\python.exe -B -X utf8 scripts\fix_bar_meta_rows.py            # 预演
    .venv\Scripts\python.exe -B -X utf8 scripts\fix_bar_meta_rows.py --apply    # 落库
退出码：0 正常；1 缺库。
"""
import argparse
import json
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
BARS = BASE / "data" / "cache" / "bars.db"


def main() -> int:
    ap = argparse.ArgumentParser(description="按真实行数重算 bar_meta（rows / 起止日）")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--db", default=None, help="目标库（默认 data/cache/bars.db）")
    a = ap.parse_args()
    db = Path(a.db) if a.db else BARS
    if not db.exists():
        print("!! 缺库：%s" % db)
        return 1
    con = sqlite3.connect(str(db), timeout=600)
    con.execute("PRAGMA busy_timeout=600000")
    try:
        meta = {(r[0], r[1]): (r[2], r[3], r[4]) for r in
                con.execute("SELECT code, adjust, start_date, end_date, rows FROM bar_meta")}
        t0 = time.time()
        real = {(r[0], r[1]): (r[2], r[3], r[4]) for r in con.execute(
            "SELECT code, adjust, MIN(date), MAX(date), COUNT(*) FROM daily_bar GROUP BY code, adjust")}
        print("[扫描] meta %d 条 ｜ daily_bar 分组 %d 条（%.1fs）" % (len(meta), len(real), time.time() - t0))
        todo = []
        for k, (dmin, dmax, n) in real.items():
            old = meta.get(k)
            if old is None or old[2] != n or (old[0] or "") != (dmin or "") or (old[1] or "") != (dmax or ""):
                todo.append((k[0], k[1], old, (dmin, dmax, n)))
        print("[范围] 需重算 %d 条（meta 缺失 %d 条）"
              % (len(todo), sum(1 for t in todo if t[2] is None)))
        for t in sorted(todo, key=lambda x: -abs((x[3][2] or 0) - ((x[2] or (None, None, 0))[2] or 0)))[:6]:
            old = t[2]
            print("   %-12s %-5s 旧 rows=%-7s 新 rows=%-7s ｜ 旧 %s~%s → 新 %s~%s"
                  % (t[0], t[1], (old[2] if old else "无"), t[3][2],
                     (old[0] if old else "-"), (old[1] if old else "-"), t[3][0], t[3][1]))
        if not a.apply:
            print("（预演：加 --apply 落库；落库前 dump 受影响行）")
            return 0
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        dump = BASE / "_tmp" / ("bar_meta_fix_%s.json" % stamp)
        dump.parent.mkdir(parents=True, exist_ok=True)
        dump.write_text(json.dumps([{"code": t[0], "adjust": t[1], "old": t[2], "new": t[3]}
                                    for t in todo], ensure_ascii=False, indent=1), encoding="utf-8")
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        con.executemany(
            "INSERT OR REPLACE INTO bar_meta (code,adjust,start_date,end_date,rows,updated_at) "
            "VALUES (?,?,?,?,?,?)",
            [(t[0], t[1], t[3][0], t[3][1], t[3][2], now) for t in todo])
        con.commit()
        print("✓ 已重算 %d 条（dump: %s）" % (len(todo), dump.relative_to(BASE)))
        left = 0
        for k, (dmin, dmax, n) in real.items():
            cur = con.execute("SELECT start_date, end_date, rows FROM bar_meta WHERE code=? AND adjust=?",
                              k).fetchone()
            if cur is None or cur[2] != n or (cur[0] or "") != (dmin or "") or (cur[1] or "") != (dmax or ""):
                left += 1
        print("复核：仍不一致 %d 条（应为 0）" % left)
        return 0 if left == 0 else 2
    finally:
        con.close()


if __name__ == "__main__":
    raise SystemExit(main())
