# -*- coding: utf-8 -*-
r"""data/replay_index_valuation_archive.py — 把 `data/raw_archive/index_valuation` 的历史快照重放进库

═══ 背景（2026-11-26）═══
`index_valuation.db::index_valuation_daily` 在矩阵里 **194 个缺口日**。上游 danjuan 只给**当日快照**，
且任务曾漏注册 ⇒ `2026-01-21~2026-10-01` **永久缺口**（`fetch_index_valuation.py` 文件头已写明）。
但 **`data/raw_archive/index_valuation/source=danjuan/captured_date=*` 从 2026-10-02 起逐日归档了原始响应**
（json 元数据 + gz 正文）——这些就是当时没入库的历史快照，可**无损重放**。

**口径**：as_of 取正文每条记录的 `ts`（毫秒，Asia/Shanghai），**不拿 captured_date 猜**；
只写 `INSERT OR IGNORE`（绝不覆盖已有行），来源标 `danjuan_archive:replay`（与自采/种子区分）；
只写交易日（官方排定表 `is_trading_day=1`）。

用法：
    python data/replay_index_valuation_archive.py --dry-run
    python data/replay_index_valuation_archive.py            # 落库
    python data/replay_index_valuation_archive.py --status
"""
from __future__ import annotations

import argparse
import glob
import gzip
import json
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from data import fetch_index_valuation as F          # noqa: E402
from data.cache import CACHE_DIR                     # noqa: E402

ARCHIVE = BASE / "data" / "raw_archive" / "index_valuation" / "source=danjuan"
DB = CACHE_DIR / "index_valuation.db"
CST = timezone(timedelta(hours=8))
SOURCE = "danjuan_archive:replay"


def as_of_of(items):
    for it in items:
        ts = it.get("ts")
        if isinstance(ts, (int, float)) and ts > 0:
            return datetime.fromtimestamp(ts / 1000.0, CST).strftime("%Y-%m-%d")
    return None


def trading_days():
    con = sqlite3.connect("file:%s?mode=ro" % (CACHE_DIR / "sector.db").as_posix(), uri=True)
    try:
        # ★日期列是 YYYYMMDD 字符串（不是 ISO）——踩过：按 '2026-09-01' 过滤恒为空。
        return {r[0] for r in con.execute(
            "SELECT date FROM trading_calendar WHERE is_trading_day=1 "
            "AND date>='20260901'")}
    finally:
        con.close()


def main():
    ap = argparse.ArgumentParser(description="重放 index_valuation 原始归档")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--status", action="store_true")
    a = ap.parse_args()

    if a.status:
        con = sqlite3.connect("file:%s?mode=ro" % DB.as_posix(), uri=True)
        n, mn, mx = con.execute("SELECT COUNT(*), MIN(date), MAX(date) FROM index_valuation_daily").fetchone()
        print(json.dumps({"rows": n, "min": mn, "max": mx}, ensure_ascii=False))
        con.close()
        return 0

    tr = trading_days()
    gz = sorted(glob.glob(str(ARCHIVE / "captured_date=*" / "*.gz")))
    print("[重放] 归档 %d 个 gz（%s）" % (len(gz), ARCHIVE))
    by_day = {}
    bad = []
    for p in gz:
        try:
            raw = gzip.open(p, "rb").read()
            js = json.loads(raw.decode("utf-8"))
            items = (js.get("data") or {}).get("items") or []
            d = as_of_of(items)
            if not d or len(items) < 30:
                bad.append((p, "as_of 缺失/条目不足(%d)" % len(items)))
                continue
            if d.replace('-', '') not in tr:
                bad.append((p, "as_of=%s 非交易日" % d))
                continue
            by_day.setdefault(d, items)
        except Exception as e:                        # noqa: BLE001
            bad.append((p, str(e)[:60]))
    print("[重放] 可入库 %d 天：%s" % (len(by_day), ", ".join(sorted(by_day)[:8])
                                      + ("…" if len(by_day) > 8 else "")))
    if bad:
        print("[重放] 跳过 %d 个：%s" % (len(bad), bad[:3]))

    if a.dry_run:
        return 0

    con = sqlite3.connect(str(DB), timeout=180)
    con.execute("PRAGMA busy_timeout=180000")
    F.ensure(con)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    n_rows = 0
    for d in sorted(by_day):
        rows = []
        for it in by_day[d]:
            code = (it.get("index_code") or "").strip()
            if not code:
                continue
            rows.append((d, code, it.get("name"),
                         F.TYPE_MAP.get(it.get("ttype"), str(it.get("ttype") or "")),
                         F._num(it.get("pe"), zero_null=True), F._num(it.get("pb"), zero_null=True),
                         F._num(it.get("pe_percentile")), F._num(it.get("pb_percentile")),
                         F._num(it.get("roe"), zero_null=True), F._num(it.get("yeild")),
                         F._num(it.get("peg")),
                         F.EVA_MAP.get(str(it.get("eva_type") or ""), it.get("eva_type")),
                         SOURCE, now))
        cur = con.executemany(
            "INSERT OR IGNORE INTO index_valuation_daily VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
        n_rows += max(cur.rowcount, 0)
    con.commit()
    con.close()
    print("[重放] 写入 %d 行（%d 天；已存在的日期按 IGNORE 跳过）" % (n_rows, len(by_day)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
