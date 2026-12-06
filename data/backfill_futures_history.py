# -*- coding: utf-8 -*-
r"""data/backfill_futures_history.py — 期货/期权官方日行情**历史深度**回补驱动（★2026-10-04 新增）

为什么需要它
-----------
`data/fetch_futures_official.py --full` 自 2002-01-07 起一次性跑完约 **6,000 个交易日**，
按上游实测约 2~5s/交易日 + 期权表逐日写入 ⇒ **数小时级**。一次性跑完的风险是：
中途断了就只剩"从头再来"（`--full` 每次固定从 2002 起），不知道跑到哪了。

本驱动把长回补切成**按年、由近及远**的独立子任务：
  · **由近及远** ⇒ 任何时刻中断，库内区间都是 `[某年, 最新]` **连续**的（不留中间洞）；
  · 每年一次独立调用 ⇒ **天然可续跑**（已完成的年跳过，`--force` 可重跑某年）；
  · 进度写 `logs/backfill_futures_history.json`（断点状态），日志逐行落盘。

复用既有已审计写入器（不在本文件里重实现取数/建表/单位口径），只做编排与断点。

用法
----
    python data/backfill_futures_history.py --status          # 只看库内现状与断点状态
    python data/backfill_futures_history.py --dry-run         # 只打印计划
    python data/backfill_futures_history.py                   # 由近及远补齐到 2002-01-07
    python data/backfill_futures_history.py --since 2020      # 只补 2020 及之后
    python data/backfill_futures_history.py --years 2025,2024 # 只跑指定年
    python data/backfill_futures_history.py --force           # 忽略断点，重跑计划内的年
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

DB = BASE / "data" / "cache" / "futures.db"
WRITER = BASE / "data" / "fetch_futures_official.py"
STATE = BASE / "logs" / "backfill_futures_history.json"
FULL_START_YEAR = 2002
LAST_TRADING = "2026-09-30"     # 数据日（最近已收盘交易日）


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
    return {"years_done": {}, "note": "由近及远；每年一次独立调用 fetch_futures_official.py"}


def _save(st: dict) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")


def coverage() -> dict:
    """库内现状（只读）。"""
    if not DB.exists():
        return {"exists": False}
    con = sqlite3.connect("file:%s?mode=ro" % DB.as_posix(), uri=True, timeout=60)
    con.execute("PRAGMA busy_timeout=60000")
    out = {}
    try:
        for t in ("futures_bars", "option_bars"):
            try:
                n, mn, mx, ns = con.execute(
                    f'SELECT COUNT(*), MIN(trade_date), MAX(trade_date), COUNT(DISTINCT symbol) FROM "{t}"').fetchone()
                out[t] = {"rows": n, "min": mn, "max": mx, "symbols": ns}
            except sqlite3.OperationalError as e:
                out[t] = {"error": str(e)[:60]}
        try:
            out["years"] = {str(y): c for y, c in con.execute(
                "SELECT substr(trade_date,1,4) y, COUNT(*) FROM futures_bars GROUP BY y ORDER BY y")}
        except sqlite3.OperationalError:
            pass
    finally:
        con.close()
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="期货/期权历史深度回补驱动（复用 fetch_futures_official.py）")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--since", type=int, default=FULL_START_YEAR, help="最早补到哪一年（默认 2002）")
    ap.add_argument("--years", default="", help="只跑这些年份（逗号分隔，覆盖 --since）")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--sleep", type=float, default=0.2)
    args = ap.parse_args()

    cov = coverage()
    st = _state()
    if args.status:
        print(json.dumps(cov, ensure_ascii=False, indent=1))
        print("断点状态：", json.dumps(st.get("years_done", {}), ensure_ascii=False)[:400])
        return 0

    if args.years:
        years = sorted({int(x) for x in args.years.split(",") if x.strip()}, reverse=True)
    else:
        years = list(range(int(LAST_TRADING[:4]), args.since - 1, -1))
    todo = [y for y in years
            if args.force or str(y) not in (st.get("years_done") or {})]

    print(f"[计划] 由近及远 {years[0]} → {years[-1]}；待跑 {len(todo)} 年：{todo}")
    print(f"[现状] futures_bars={cov.get('futures_bars')}")
    print(f"[现状] option_bars={cov.get('option_bars')}")
    if args.dry_run:
        return 0
    if not todo:
        print("没有待跑的年份（用 --force 重跑）")
        return 0

    py = _py()
    t_all = time.time()
    for y in todo:
        a, b = f"{y}-01-01", f"{y}-12-31"
        if y == int(LAST_TRADING[:4]):
            b = LAST_TRADING
        if y == FULL_START_YEAR:
            a = "2002-01-07"
        print(f"\n===== [{y}] {a} ~ {b} =====", flush=True)
        t0 = time.time()
        p = subprocess.run([py, "-X", "utf8", str(WRITER), "--start", a, "--end", b,
                            "--sleep", str(args.sleep)],
                           cwd=str(BASE), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=6 * 3600)
        tail = (p.stdout or "").strip().splitlines()[-6:]
        for ln in tail:
            print("   ", ln, flush=True)
        ok = p.returncode == 0
        if not ok:
            print(f"   [FAIL] rc={p.returncode} stderr={ (p.stderr or '')[:300]}", flush=True)
        st.setdefault("years_done", {})
        st["years_done"][str(y)] = {
            "ok": ok, "rc": p.returncode, "seconds": round(time.time() - t0, 1),
            "at": dt.datetime.now().isoformat(timespec="seconds"),
            "range": [a, b],
        }
        _save(st)
        if not ok:
            print("   已记录失败；修好后重跑同一命令即可续跑（本年不标记完成）", flush=True)
            st["years_done"].pop(str(y), None)
            _save(st)
    print(f"\n[总耗时] {time.time()-t_all:.0f}s")
    print("[终态]", json.dumps(coverage(), ensure_ascii=False)[:600])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
