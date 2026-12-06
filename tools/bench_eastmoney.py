# -*- coding: utf-8 -*-
r"""tools/bench_eastmoney.py — 东方财富端点测速 / 齐全度 / 准确性（★2026-12-01）

目的（业主：「将东方财富数据接到各类数据下载功能中，作为备用源，如果下载速度及数据齐全，
可以升为主要的数据下载源」）⇒ 用同一时点把东财各端点摆在一起量，结论写进
`docs/eastmoney接入_20261201.md`。

用法
  python tools/bench_eastmoney.py --json
  python tools/bench_eastmoney.py --skip-live        # 只看配置/端点矩阵
输出
  output/eastmoney_bench_<ts>.{json,md}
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
OUTDIR = BASE / "output"


def _timed(fn, *a, **kw):
    t0 = time.perf_counter()
    try:
        v = fn(*a, **kw)
        return v, round(time.perf_counter() - t0, 3), None
    except Exception as e:                              # noqa: BLE001
        return None, round(time.perf_counter() - t0, 3), f"{type(e).__name__}: {str(e)[:160]}"


def main() -> int:
    ap = argparse.ArgumentParser(description="东财端点测速")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--skip-live", action="store_true")
    a = ap.parse_args()
    from data import eastmoney_source as em
    R = {"at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "probe": {}, "bench": {}, "accuracy": {}}
    print = lambda *x: None  # noqa: E731  # 静默：统一用 say
    def say(msg):
        sys.stdout.write(msg + "\n")
        sys.stdout.flush()

    p, sec, err = _timed(em.probe, True)
    R["probe"] = {"sec": sec, "err": err, **({} if p is None else {
        "ipv4": p.get("ipv4"), "checked": p.get("checked"), "why": p.get("why")})}
    say("端点矩阵: " + json.dumps(R["probe"].get("checked") or {}, ensure_ascii=False))
    if a.skip_live:
        return 0

    codes = ["600519.SH", "000001.SZ", "300750.SZ", "688981.SH", "920000.BJ"]
    # 批量快照
    q, sec, err = _timed(em.quotes, codes)
    R["bench"]["quotes_5"] = {"rows": 0 if q is None else len(q), "sec": sec, "err": err}
    say("quotes(5): %s %.2fs %s" % (0 if q is None else len(q), sec, err or ""))
    # kline 1/60/300 根（600519）
    for n in (1, 60, 300):
        k, sec, err = _timed(em.kline, "600519.SH", n, "none")
        R["bench"][f"kline_{n}"] = {"rows": 0 if k is None else len(k), "sec": sec,
                                    "err": err,
                                    "dktotal": None if k is None else k.attrs.get("dktotal")}
        say("kline(%d): %s %.2fs dktotal=%s" % (n, 0 if k is None else len(k), sec,
                                                None if k is None else k.attrs.get("dktotal")))
    # 资金流
    f, sec, err = _timed(em.fflow, "600519.SH", 5)
    R["bench"]["fflow_5"] = {"rows": 0 if f is None else len(f), "sec": sec, "err": err}
    say("fflow(5): %s %.2fs %s" % (0 if f is None else len(f), sec, err or ""))
    # 报表：龙虎榜单日 + 解禁
    r, sec, err = _timed(em.report, "RPT_DAILYBILLBOARD_DETAILS", "ALL",
                         "(TRADE_DATE='2026-12-01')", "TRADE_DATE", "-1", 500, 1)
    R["bench"]["report_lhb_1d"] = {"rows": 0 if not r else len(r.get("rows") or []), "sec": sec,
                                   "err": err}
    say("report LHB 2026-12-01: %s %.2fs" % (0 if not r else len(r.get("rows") or []), sec))
    r2, sec, err = _timed(em.report, "RPT_LIFT_STAGE", "ALL", "", "FREE_DATE", "-1", 100, 1)
    R["bench"]["report_lift_100"] = {"rows": 0 if not r2 else len(r2.get("rows") or []),
                                     "sec": sec, "err": err}
    say("report 解禁100: %s %.2fs" % (0 if not r2 else len(r2.get("rows") or []), sec))

    # 准确性：kline 最新一根 vs bars.db 2026-12-01
    db = BASE / "data" / "cache" / "bars.db"
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        checked = bad = 0
        for c in codes:
            k = em.kline(c, 1, "none")
            if k is None or k.empty:
                continue
            row = con.execute("SELECT close,volume,amount FROM daily_bar WHERE code=? AND date=? AND adjust='none'",
                              (c, k.iloc[-1]["date"])).fetchone()
            if not row:
                continue
            checked += 1
            close = float(k.iloc[-1]["close"])
            vol = float(k.iloc[-1]["volume"]) * 100.0
            amt = float(k.iloc[-1]["amount"])
            if (abs(close - row[0]) > 0.011 or (row[1] and abs(vol / row[1] - 1) > 0.01)
                    or (row[2] and abs(amt / row[2] - 1) > 0.01)):
                bad += 1
        con.close()
        R["accuracy"] = {"checked": checked, "bad": bad, "date": "2026-12-01"}
        say("准确性: 抽查 %d 只 / 不一致 %d" % (checked, bad))
    except Exception as e:                              # noqa: BLE001
        R["accuracy"] = {"err": str(e)[:120]}

    OUTDIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    jp = OUTDIR / f"eastmoney_bench_{ts}.json"
    jp.write_text(json.dumps(R, ensure_ascii=False, indent=2), encoding="utf-8")
    say("结果 → %s" % jp)
    return 0


if __name__ == "__main__":
    sys.exit(main())
