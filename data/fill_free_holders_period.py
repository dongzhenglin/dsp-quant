# -*- coding: utf-8 -*-
r"""data/fill_free_holders_period.py — 十大流通股东：按报告期**全市场批量**补齐

■ 为什么需要它（2026-12-01 业主「十大流通股东（披露驱动）数据缺失」）
  `LWQuant-AstockSync` 每日只跑 `--universe 800` 只（36 分钟）；`sync_holders` 又把每票
  截到最近 12 期。结果：2026-09-30 报告期只有 **784 只 / 7,843 行**，而 2026-06-30 有
  **5,525 只 / 55,308 行** —— 热度图整行看起来是绿的，但最近一期其实只覆盖 14%。

  东财 datacenter 的 `RPT_F10_EH_FREEHOLDERS` 支持**按 END_DATE 全市场分页**：
      filter=(END_DATE='2026-09-30'), pageSize=1000, pages=57, count=56,559
  一次 57 页约 1 分钟即可把最新报告期补齐，不必逐票 5,500 次。

■ 口径
  · 复用 `data/sync_astock_data.py` 的 `http_get / holder_type / _num`，字段映射与日更一致：
    SECUCODE→code、HOLDER_NAME、HOLD_NUM、FREE_HOLDNUM_RATIO、HOLD_NUM_CHANGE、
    CHANGE_RATIO、HOLDER_RANK；`source='em_f10_freeholders'`。
  · `INSERT OR REPLACE`，主键 `(end_date, code, holder_name)`；不删除其它日期。
  · `--only-missing`：只补该期库里没有的 code（不覆盖已有行）。

■ 用法
  python data/fill_free_holders_period.py --status
  python data/fill_free_holders_period.py --latest --only-missing
  python data/fill_free_holders_period.py --period 2026-09-30 --max-pages 2 --dry-run
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from datetime import date, datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from data.cache import CACHE_DIR                                    # noqa: E402
from data.sync_astock_data import http_get, holder_type, _num       # noqa: E402

DB = CACHE_DIR / "holders.db"
API = "https://datacenter-web.eastmoney.com/api/data/v1/get"
REFERER = "https://emweb.securities.eastmoney.com/"
COLS = ["end_date", "code", "holder_name", "hold_num", "free_ratio", "hold_change",
        "change_ratio", "holder_type", "rank", "source", "updated_at"]


def latest_period(asof: date | None = None) -> str:
    """按披露截止日推最近一期：Q1 4/30、Q2 8/31、Q3 10/31、Q4 次年 4/30。"""
    d = asof or date.today()
    y = d.year
    if (d.month, d.day) >= (10, 31):
        return f"{y}-09-30"
    if (d.month, d.day) >= (8, 31):
        return f"{y}-06-30"
    if (d.month, d.day) >= (4, 30):
        return f"{y}-03-31"
    # 1/1~4/29：上年 Q4 报告尚未到 4/30 披露截止，最近已披露期是上年 Q3
    return f"{y - 1}-09-30"


def _ro():
    return sqlite3.connect("file:%s?mode=ro" % DB.as_posix(), uri=True, timeout=60)


def status(period: str = "") -> dict:
    if not DB.exists():
        return {"ok": False, "error": f"{DB} 不存在"}
    con = _ro()
    try:
        n, codes, mn, mx = con.execute(
            "SELECT COUNT(*), COUNT(DISTINCT code), MIN(end_date), MAX(end_date) FROM free_holders").fetchone()
        if not period:
            period = latest_period()
        pc, pn = con.execute(
            "SELECT COUNT(DISTINCT code), COUNT(*) FROM free_holders WHERE end_date=?",
            (period,)).fetchone()
        total_codes = con.execute("SELECT COUNT(DISTINCT code) FROM free_holders").fetchone()[0]
        return {"ok": True, "rows": n, "codes": codes, "min": mn, "max": mx,
                "period": period, "period_codes": pc, "period_rows": pn,
                "all_codes": total_codes,
                "period_coverage_pct": round(100.0 * pc / max(total_codes, 1), 1)}
    finally:
        con.close()


def existing_codes(period: str) -> set:
    con = _ro()
    try:
        return {str(r[0]) for r in con.execute(
            "SELECT DISTINCT code FROM free_holders WHERE end_date=?", (period,))}
    finally:
        con.close()


def _url(period: str, page: int, page_size: int) -> str:
    # 过滤器里的单引号必须 URL 编码；SECUCODE 排序保证分页稳定
    flt = "(END_DATE%3D%27" + period + "%27)"
    return (API + "?reportName=RPT_F10_EH_FREEHOLDERS&columns=ALL&filter=" + flt +
            f"&pageSize={page_size}&pageNumber={page}"
            "&sortColumns=SECUCODE%2CHOLDER_RANK&sortTypes=1%2C1&source=WEB&client=WEB")


def fill_period(period: str, page_size: int = 1000, only_missing: bool = False,
                max_pages: int = 0, dry_run: bool = False, progress=None) -> dict:
    t0 = time.time()
    exist = existing_codes(period) if only_missing else set()
    con = sqlite3.connect(str(DB), timeout=300)
    con.execute("PRAGMA busy_timeout=300000")
    con.execute("""CREATE TABLE IF NOT EXISTS free_holders (
        end_date TEXT, code TEXT, holder_name TEXT, hold_num REAL, free_ratio REAL,
        hold_change TEXT, change_ratio REAL, holder_type TEXT, rank INTEGER,
        source TEXT, updated_at TEXT, PRIMARY KEY (end_date, code, holder_name))""")
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    total_rows = inserted = skipped = pages = 0
    try:
        page = 1
        while True:
            u = _url(period, page, page_size)
            j = json.loads(http_get(u, REFERER, throttle_em=True))
            res = j.get("result") or {}
            data = res.get("data") or []
            if page == 1:
                total_rows = int(res.get("count") or 0)
            if not data:
                break
            payload = []
            for r in data:
                ed = str(r.get("END_DATE") or "")[:10]
                code = str(r.get("SECUCODE") or "").strip().upper()
                hn = str(r.get("HOLDER_NAME") or "").strip()
                if ed != period or not code or not hn:
                    continue
                if only_missing and code in exist:
                    skipped += 1
                    continue
                payload.append((
                    ed, code, hn, _num(r.get("HOLD_NUM")),
                    _num(r.get("FREE_HOLDNUM_RATIO")), str(r.get("HOLD_NUM_CHANGE") or ""),
                    _num(r.get("CHANGE_RATIO")), holder_type(hn),
                    int(r.get("HOLDER_RANK") or 0), "em_f10_freeholders", now))
            if not dry_run and payload:
                con.executemany(
                    "INSERT OR REPLACE INTO free_holders(" + ",".join(COLS) +
                    ") VALUES (" + ",".join("?" * len(COLS)) + ")", payload)
                con.commit()
                inserted += len(payload)
            pages += 1
            if progress:
                progress(page, res.get("pages") or 0, inserted)
            if max_pages and page >= max_pages:
                break
            if len(data) < page_size:
                break
            page += 1
    finally:
        con.close()
    return {"ok": inserted > 0 or dry_run, "period": period, "pages": pages,
            "api_count": total_rows, "inserted": inserted, "skipped": skipped,
            "existing_codes": len(exist), "dry_run": dry_run,
            "elapsed": round(time.time() - t0, 1)}


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="十大流通股东按报告期全市场批量补齐")
    ap.add_argument("--period", default="", help="YYYY-MM-DD；缺省配合 --latest")
    ap.add_argument("--latest", action="store_true", help="用披露截止日推最近一期")
    ap.add_argument("--only-missing", action="store_true", help="只补该期库里没有的 code")
    ap.add_argument("--page-size", type=int, default=1000)
    ap.add_argument("--max-pages", type=int, default=0, help="调试：只跑前 N 页")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--status", action="store_true")
    a = ap.parse_args()
    period = a.period or (latest_period() if a.latest or not a.period else "")
    if not period:
        period = latest_period()
    if a.status:
        print(json.dumps(status(period), ensure_ascii=False))
        return 0
    r = fill_period(period, page_size=a.page_size, only_missing=a.only_missing,
                    max_pages=a.max_pages, dry_run=a.dry_run,
                    progress=lambda p, t, n: print(f"  [{p}/{t or '?'}] 已入 {n:,} 行", flush=True))
    print(json.dumps(r, ensure_ascii=False))
    if not a.dry_run:
        print(json.dumps(status(period), ensure_ascii=False))
    return 0 if r.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
