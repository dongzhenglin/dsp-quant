# -*- coding: utf-8 -*-
r"""data/backfill_raw_eltdx.py — 用「数据源软件」的 eltdx（通达信 7709）补**不复权全历史日线**

═══ 为什么换这条通道 ═══
2016 前不复权价本地只有 `valuation.close`（无 OHLC）；外部 baostock/akshare/东财/腾讯在本机全部受限。
**数据源软件**（`D:\DEEPSEEK\数据源软件`）的 `eltdx_tdx` 适配器本机实测可用；其底层
`eltdx.TdxClient.bars.get(..., adjust="none", all_pages=True)` 能一次拉**上市以来全部不复权日K**
（实测 000001：**8,496 根 / 1.6s**，最早 1993-04-02；2016-01-04 close=11.33 与 bars.none 逐值相等）。

═══ 写入纪律 ═══
· 只写 `adjust='none'`，`INSERT OR IGNORE`（**绝不覆盖已有行**）；source=`eltdx_raw_hist`；
· volume：eltdx `volume_lots`=手 ⇒ ×100 转股；amount 元；preclose 由序列内前收推算；pct 自算；
· 断点：`logs/raw_eltdx_state.json`（done/failed），`--resume` 跳过已完成；
· 只取 `date < --until`（默认 2016-01-01），不碰 2016+。

用法：
    python data/backfill_raw_eltdx.py --list
    python data/backfill_raw_eltdx.py --dry-run --limit 3
    python data/backfill_raw_eltdx.py --resume            # 串行补齐（实测 ~1.6s/只）
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

DS_SOFT = Path(r"D:\DEEPSEEK\数据源软件")
sys.path.insert(0, str(DS_SOFT))
sys.path.insert(0, str(DS_SOFT / "vendor_libs"))
os.environ.setdefault("ELTDX_DATA_DIR", str(DS_SOFT / "state" / "eltdx"))

from data.cache import CACHE_DIR                      # noqa: E402

BARS = CACHE_DIR / "bars.db"
STATE = BASE / "logs" / "raw_eltdx_state.json"
SOURCE = "eltdx_raw_hist"
UNTIL = "2016-01-01"
BATCH = 8


def log(msg):
    print("[%s] %s" % (datetime.now().strftime("%H:%M:%S"), msg), flush=True)


def gap_codes(until=UNTIL):
    con = sqlite3.connect("file:%s?mode=ro" % BARS.as_posix(), uri=True, timeout=30)
    has_qfq = [r[0] for r in con.execute(
        "SELECT code FROM daily_bar WHERE adjust='qfq' AND date<? GROUP BY code", (until,))]
    have_none = {r[0] for r in con.execute(
        "SELECT code FROM daily_bar WHERE adjust='none' AND date<? GROUP BY code HAVING COUNT(*)>=100",
        (until,))}
    con.close()
    return [c for c in has_qfq if c not in have_none]


def load_state():
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        return {"done": [], "failed": [], "updated": ""}


def save_state(st):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    st["updated"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    tmp = Path(str(STATE) + ".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
    tmp.replace(STATE)


def full_code(code: str) -> str:
    c = code.upper()
    num, suf = (c.split(".", 1) + [""])[:2]
    pre = {"SH": "sh", "SZ": "sz", "BJ": "bj"}.get(suf, "sh")
    return "%s%s" % (pre, num.zfill(6))


def norm(code: str) -> str:
    c = str(code).upper()
    if len(c) == 8 and c[:2] in ("SH", "SZ", "BJ"):
        return "%s.%s" % (c[2:], c[:2])
    return c


def series_rows(series, until, code=None):
    """KlineSeries → bars.db 行（只保留 date<until；volume 手→股）。code 由调用方按**请求键**归一
    （eltdx 的 series.code 是裸 6 位，直接写会丢市场后缀 —— 本轮真踩过）。"""
    out = []
    prev = None
    for b in reversed(list(series.bars)):          # 倒序序列 → 时间升序
        d = b.time.strftime("%Y-%m-%d") if getattr(b, "time", None) else ""
        if not d or d >= until:
            continue
        o, h, l, c = b.open, b.high, b.low, b.close
        if c is None or c <= 0:
            continue
        vol = None if getattr(b, "volume_lots", None) is None else float(b.volume_lots) * 100.0
        amt = getattr(b, "amount", None)
        pct = ((c / prev - 1.0) * 100.0) if prev else None
        out.append((code or norm(series.code), d, o, h, l, c, prev, vol,
                    float(amt) if amt is not None else None, None, pct, None, "none", SOURCE))
        prev = c
    return out


def main():
    ap = argparse.ArgumentParser(description="eltdx 补不复权全历史日线")
    ap.add_argument("--until", default=UNTIL)
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--codes", default=None)
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--batch", type=int, default=BATCH)
    a = ap.parse_args()

    codes = [norm(c.strip()) for c in a.codes.split(",")] if a.codes else gap_codes(a.until)
    if a.list:
        print(json.dumps({"gap_codes": len(codes), "until": a.until, "sample": codes[:10]},
                         ensure_ascii=False))
        return 0
    st = load_state() if a.resume else {"done": [], "failed": [], "updated": ""}
    done = set(st.get("done", []))
    codes = [c for c in codes if c not in done]
    if a.limit:
        codes = codes[:a.limit]
    if not codes:
        log("无待补代码（resume 已覆盖）")
        return 0
    log("目标：%d 只（date < %s，不复权，eltdx）" % (len(codes), a.until))
    if a.dry_run:
        log("dry-run：示例 %s" % codes[:5])
        return 0

    from eltdx import TdxClient
    con = sqlite3.connect(str(BARS), timeout=180)
    con.execute("PRAGMA busy_timeout=180000")
    n_rows = 0
    t0 = time.time()
    try:
        with TdxClient(timeout=20.0) as client:
            for i in range(0, len(codes), max(1, a.batch)):
                chunk = codes[i:i + max(1, a.batch)]
                try:
                    res = client.bars.get([full_code(c) for c in chunk], period="day",
                                          adjust="none", all_pages=True, max_pages=60)
                    if not isinstance(res, dict):
                        res = {full_code(chunk[0]): res}
                except Exception as e:                   # noqa: BLE001
                    st.setdefault("failed", []).append({"code": ",".join(chunk),
                                                        "err": str(e)[:120]})
                    log("  [warn] 批次失败 %s：%s" % (chunk[:2], str(e)[:80]))
                    continue
                for k, series in res.items():
                    code = norm(k)
                    try:
                        rows = series_rows(series, a.until, code=code)
                    except Exception as e:               # noqa: BLE001
                        st.setdefault("failed", []).append({"code": code, "err": str(e)[:120]})
                        continue
                    if rows:
                        con.executemany(
                            "INSERT OR IGNORE INTO daily_bar (code,date,open,high,low,close,"
                            "preclose,volume,amount,turn,pct_chg,is_st,adjust,source) "
                            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
                        n_rows += len(rows)
                    done.add(code)
                con.commit()
                st["done"] = sorted(done)
                save_state(st)
                if (i // max(1, a.batch)) % 10 == 0:
                    log("  … %d/%d 只（%d 行，%.0fs）"
                        % (len(done), len(codes), n_rows, time.time() - t0))
        con.commit()
        save_state(st)
    finally:
        con.close()
    log("✓ 完成：%d 只 / %d 行 / %.1fs（failed=%d）"
        % (len(done), n_rows, time.time() - t0, len(st.get("failed", []))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
