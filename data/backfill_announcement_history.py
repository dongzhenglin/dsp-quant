# -*- coding: utf-8 -*-
r"""data/backfill_announcement_history.py — 巨潮公告索引**历史深度**回补驱动（★2026-10-04 新增）

为什么需要它
-----------
`data/fetch_announcement_index.py --full`（自 2012-01-01）实测约 **3~7s/日历日**、
2012~2026 共约 **5,350 个日历日** ⇒ 单次跑完是 **6~10 小时级**，且 `--full` 每次固定从 2012 起
（断了就只剩"从头再来"，看不出跑到哪）。

本驱动把它切成**按年、由近及远**的独立子任务：
  · **由近及远** ⇒ 任何时刻库内区间都是 `[某年, 最新]` **连续**的；
  · 每年一次独立调用 ⇒ **可续跑**（已完成的年跳过），断点写 `logs/backfill_announcement_history.json`；
  · PK 是巨潮 `announcement_id` + `INSERT OR REPLACE` ⇒ **幂等**，重跑不产生重复行。

★上游纪律：巨潮单次最多 100 页（3,000 行），第 101 页会**静默重放第 1 页** ⇒ 必须**按天切片**
（`fetch_announcement_index.py` 内部就是按日历日切的，本驱动不改变这一点）。

用法
----
    python data/backfill_announcement_history.py --status
    python data/backfill_announcement_history.py --dry-run
    python data/backfill_announcement_history.py                     # 由近及远补到 2012
    python data/backfill_announcement_history.py --since 2020
    python data/backfill_announcement_history.py --years 2026,2025
    python data/backfill_announcement_history.py --force
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
DB = BASE / "data" / "cache" / "announcement.db"
WRITER = BASE / "data" / "fetch_announcement_index.py"
STATE = BASE / "logs" / "backfill_announcement_history.json"
FULL_START_YEAR = 2012
LAST_YEAR = 2026
LAST_CAL_DAY = "2026-09-30"


def _py() -> str:
    for c in (BASE / ".venv" / "Scripts" / "python.exe", BASE / ".venv" / "bin" / "python"):
        if c.exists():
            return str(c)
    return sys.executable


def _state() -> dict:
    if STATE.exists():
        try:
            return json.loads(STATE.read_text(encoding="utf-8"))
        except Exception:                                        # noqa: BLE001
            pass
    return {"years_done": {}}


def _save(st: dict) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")


def coverage() -> dict:
    if not DB.exists():
        return {"exists": False}
    con = sqlite3.connect("file:%s?mode=ro" % DB.as_posix(), uri=True, timeout=60)
    con.execute("PRAGMA busy_timeout=60000")
    try:
        n, mn, mx = con.execute(
            "SELECT COUNT(*), MIN(ann_date), MAX(ann_date) FROM announcement_index").fetchone()
        years = {str(y): c for y, c in con.execute(
            "SELECT substr(ann_date,1,4) y, COUNT(*) FROM announcement_index GROUP BY y ORDER BY y")}
        return {"rows": n, "min": mn, "max": mx, "years": years}
    except sqlite3.OperationalError as e:
        return {"error": str(e)[:80]}
    finally:
        con.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="巨潮公告索引历史深度回补驱动（复用 fetch_announcement_index.py）")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--since", type=int, default=FULL_START_YEAR)
    ap.add_argument("--years", default="")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--sleep", type=float, default=0.0)
    args = ap.parse_args()

    cov = coverage()
    st = _state()
    if args.status:
        print(json.dumps(cov, ensure_ascii=False, indent=1))
        print("断点：", json.dumps(st.get("years_done", {}), ensure_ascii=False)[:400])
        return 0

    if args.years:
        years = sorted({int(x) for x in args.years.split(",") if x.strip()}, reverse=True)
    else:
        years = list(range(LAST_YEAR, args.since - 1, -1))
    todo = [y for y in years if args.force or str(y) not in (st.get("years_done") or {})]

    print(f"[计划] 由近及远 {years[0]} → {years[-1]}；待跑 {len(todo)} 年：{todo}")
    print(f"[现状] {cov}")
    if args.dry_run:
        return 0
    if not todo:
        print("没有待跑的年份（用 --force 重跑）")
        return 0

    py = _py()
    t_all = time.time()
    for y in todo:
        a, b = f"{y}-01-01", f"{y}-12-31"
        if y == LAST_YEAR:
            b = LAST_CAL_DAY
        print(f"\n===== [{y}] {a} ~ {b} =====", flush=True)
        t0 = time.time()
        cmd = [py, "-X", "utf8", str(WRITER), "--start", a, "--end", b]
        if args.sleep:
            cmd += ["--sleep", str(args.sleep)]
        p = subprocess.run(cmd, cwd=str(BASE), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=6 * 3600)
        log = BASE / "logs" / f"backfill_announcement_{y}.log"
        log.write_text((p.stdout or "") + "\n--- stderr ---\n" + (p.stderr or ""), encoding="utf-8")
        for ln in (p.stdout or "").strip().splitlines()[-5:]:
            print("   ", ln, flush=True)
        ok = p.returncode == 0
        if not ok:
            print(f"   [FAIL] rc={p.returncode} 见 {log}", flush=True)
        st.setdefault("years_done", {})
        if ok:
            st["years_done"][str(y)] = {"ok": True, "seconds": round(time.time() - t0, 1),
                                        "at": dt.datetime.now().isoformat(timespec="seconds"),
                                        "range": [a, b], "log": str(log)}
        _save(st)
    print(f"\n[总耗时] {time.time()-t_all:.0f}s")
    print("[终态]", json.dumps(coverage(), ensure_ascii=False)[:600])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
