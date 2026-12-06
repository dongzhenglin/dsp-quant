# -*- coding: utf-8 -*-
r"""tools/bench_gm.py — 东财掘金终端（GM3）数据能力普查 + 测速/准确性（★2026-12-01 R733）

用法
  python tools/bench_gm.py --json              # 普查 + 测速（约 10s）
  python tools/bench_gm.py --survey-only       # 只跑函数权限普查
输出
  output/gm_survey_<ts>.json  /  output/gm_bench_<ts>.json
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
OUT = BASE / "output"


def _timed(fn, *a, **kw):
    t0 = time.perf_counter()
    try:
        v = fn(*a, **kw)
        return v, round(time.perf_counter() - t0, 3), None
    except Exception as e:                              # noqa: BLE001
        return None, round(time.perf_counter() - t0, 3), f"{type(e).__name__}: {str(e)[:160]}"


def main() -> int:
    ap = argparse.ArgumentParser(description="GM3 能力普查/测速")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--survey-only", action="store_true")
    a = ap.parse_args()
    from data import gm_source as gm
    say = lambda m: sys.stdout.write(m + "\n")  # noqa: E731
    R = {"at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    OUT.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")

    ok, sec, err = _timed(gm.available, True)
    R["available"] = {"ok": bool(ok), "sec": sec, "err": err, "state": gm.health()}
    say("available: %s %.1fs %s" % (ok, sec or 0, (err or "")))

    sv, sec, err = _timed(gm.survey)
    R["survey"] = {"sec": sec, "err": err, "detail": sv or {}}
    say("survey %d 项 %.1fs" % (len(sv or {}), sec or 0))
    for k, v in (sv or {}).items():
        st = v.get("status") if isinstance(v, dict) else v
        say("  %-28s %s" % (k, st))
    if a.json or True:
        (OUT / f"gm_survey_{ts}.json").write_text(
            json.dumps({"at": R["at"], "detail": sv}, ensure_ascii=False, indent=1), encoding="utf-8")
    if a.survey_only:
        return 0

    # 代码表
    ins, sec, err = _timed(gm.instruments)
    R["instruments"] = {"rows": 0 if ins is None else len(ins), "sec": sec, "err": err,
                        "cols": [] if ins is None else list(ins.columns)}
    say("instruments: %s 行 %.2fs" % (0 if ins is None else len(ins), sec or 0))
    codes = [] if ins is None else [c for c in ins["symbol"].tolist()
                                    if c.endswith((".SH", ".SZ", ".BJ"))]

    # 测速
    for n in (1, 60, 300):
        sub = codes[:n] or ["600519.SH"]
        h, sec, err = _timed(gm.history, sub, "2026-12-01", "2026-12-01")
        R[f"history_{n}"] = {"rows": 0 if h is None else len(h), "sec": sec, "err": err,
                             "est_5600_s": round((sec or 0) / max(1, n) * 5600, 1)}
        say("history %d 只: %s 行 %.2fs（外推全市场 %.0fs）" % (
            n, 0 if h is None else len(h), sec or 0, (sec or 0) / max(1, n) * 5600))
    c, sec, err = _timed(gm.current, (codes[:300] or ["600519.SH"]))
    R["current_300"] = {"rows": 0 if c is None else len(c), "sec": sec, "err": err}
    say("current 300: %s 行 %.2fs" % (0 if c is None else len(c), sec or 0))

    # 准确性：40 只 × 当日
    db = BASE / "data" / "cache" / "bars.db"
    sub = codes[:40] or ["600519.SH", "000001.SZ"]
    h, sec, err = _timed(gm.history, sub, "2026-12-01", "2026-12-01")
    checked = bad = 0
    if h is not None:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        for r in h.itertuples(index=False):
            row = con.execute("SELECT close,volume,amount FROM daily_bar WHERE code=? AND date=? AND adjust='none'",
                              (r.symbol, r.date)).fetchone()
            if not row:
                continue
            checked += 1
            if (abs(float(r.close) - row[0]) > 0.011
                    or (row[1] and abs(float(r.volume) / row[1] - 1) > 0.005)
                    or (row[2] and abs(float(r.amount) / row[2] - 1) > 0.005)):
                bad += 1
        con.close()
    R["accuracy"] = {"checked": checked, "bad": bad, "sec": sec}
    say("准确性: 抽查 %d 只 / 不一致 %d" % (checked, bad))

    (OUT / f"gm_bench_{ts}.json").write_text(json.dumps(R, ensure_ascii=False, indent=2,
                                                        default=str), encoding="utf-8")
    say("结果 → %s" % (OUT / f"gm_bench_{ts}.json"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
