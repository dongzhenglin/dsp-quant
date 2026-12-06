# -*- coding: utf-8 -*-
r"""大宗交易**历史深度**回补驱动：把 block_trade_daily 从 2024 往前推到 2015。

为什么需要：`data/fetch_block_trade.py` 的增量语义是「从 MAX(trade_date) 起跑」，
所以**永远不会**去补更早的历史；要长历史必须显式 `--start/--end`。
★按年切分而不是一次性跑 2015-2023：该脚本对每个交易所都有**逐所熔断**
（连续 3 次失败就把该所剔出本 run）——深交所 WAF 会很快触发。
**一年一 run 可让熔断每年轻置**，深市不至于从 2016 年起全程缺席。

实测口径（2026-10-04）：
  · 沪市可回补（2019-06-04 实测可取）；深市 WARN 间歇可用；
  · `--timeout 8`（默认 30s 会把长回补拖成几小时）；
  · PK `(trade_date, symbol, price, volume, amount)` ⇒ 幂等，重跑无副作用。

用法：
    python data/backfill_block_trade_history.py --status
    python data/backfill_block_trade_history.py --dry-run
    python data/backfill_block_trade_history.py                 # 2015→2023（由近及远）
    python data/backfill_block_trade_history.py --since 2020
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
DB = BASE / "data" / "cache" / "block_trade.db"
WRITER = BASE / "data" / "fetch_block_trade.py"
STATE = BASE / "logs" / "backfill_block_trade_history.json"


def _py() -> str:
    for c in (BASE / ".venv" / "Scripts" / "python.exe", BASE / ".venv" / "bin" / "python"):
        if c.exists():
            return str(c)
    return sys.executable


def coverage() -> dict:
    if not DB.exists():
        return {}
    con = sqlite3.connect("file:%s?mode=ro" % DB.as_posix(), uri=True, timeout=60)
    try:
        n, mn, mx = con.execute("SELECT COUNT(*), MIN(trade_date), MAX(trade_date) FROM block_trade_daily").fetchone()
        y = {str(a): [b, c] for a, b, c in con.execute(
            "SELECT substr(trade_date,1,4), COUNT(DISTINCT trade_date), COUNT(*) FROM block_trade_daily GROUP BY 1 ORDER BY 1")}
        return {"rows": n, "min": mn, "max": mx, "by_year": y}
    finally:
        con.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="大宗交易历史深度回补（按年，可续跑）")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--since", type=int, default=2015)
    ap.add_argument("--until", type=int, default=2023)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--timeout", type=float, default=8.0)
    args = ap.parse_args()

    st = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {"years": {}}
    if args.status:
        print(json.dumps(coverage(), ensure_ascii=False, indent=1))
        print("断点：", json.dumps(st.get("years", {}), ensure_ascii=False)[:300])
        return 0

    years = list(range(args.until, args.since - 1, -1))          # 由近及远
    todo = [y for y in years if args.force or str(y) not in st.get("years", {})]
    print(f"[计划] 由近及远 {years[0]} → {years[-1]}；待跑 {len(todo)} 年：{todo}")
    print(f"[现状] {json.dumps(coverage(), ensure_ascii=False)[:300]}")
    if args.dry_run:
        return 0
    if not todo:
        print("没有待跑的年份（--force 可重跑）")
        return 0

    py = _py()
    t0 = time.time()
    for y in todo:
        a, b = f"{y}-01-01", f"{y}-12-31"
        print(f"\n===== [{y}] {a} ~ {b} =====", flush=True)
        t1 = time.time()
        try:
            p = subprocess.run([py, "-X", "utf8", str(WRITER), "--start", a, "--end", b,
                                "--timeout", str(args.timeout)],
                               cwd=str(BASE), capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=4 * 3600)
            tail = ((p.stdout or "") + (p.stderr or "")).strip().splitlines()[-4:]
            for ln in tail:
                print("   ", ln[:200], flush=True)
            rc = p.returncode
        except subprocess.TimeoutExpired:
            print("   [FAIL] 超时", flush=True)
            rc = -1
        # ★rc != 0 多数是 stderr 里的"某所不可用"告警（PowerShell 会把 native stderr 当错误），
        #   判据以"库内该年是否新增交易日"为准，而不是只看退出码。
        api = coverage()["by_year"].get(str(y), [0, 0])
        good = api[0] > 0
        st.setdefault("years", {})
        if good:
            st["years"][str(y)] = {"days": api[0], "rows": api[1], "rc": rc,
                                   "seconds": round(time.time() - t1, 1)}
        STATE.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"   → {y} 库内 {api[0]} 个交易日 / {api[1]} 行（rc={rc}）{'OK' if good else 'FAIL'}", flush=True)
    print(f"\n[总耗时] {time.time()-t0:.0f}s")
    print("[终态]", json.dumps(coverage(), ensure_ascii=False)[:500])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
