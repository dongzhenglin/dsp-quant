# -*- coding: utf-8 -*-
"""tools/backfill_amount_tdx.py — 用**通达信 7709 通道**（本机终端同一批行情主站）补 `daily_bar.amount`

为什么需要它（2026-11-28 R705，业主「通过目前打开的通达信金融终端补全缺失数据，并作为备用补充源」）
------------------------------------------------------------------------------------------------
`tools/backfill_amount.py` 走东财 `push2his`，对**退市/停牌/老代码**常常取不到（实测 1,009 行缺口里
104 只直接被东财判无数据）。而通达信主站对老代码保留得更久，且**不再走东财风控面** ⇒ 作为备用补充源。
实测（同机、2026-11-28）：`eltdx` 直连 **0.06~0.08 s/只**（东财 kline ≈0.33 s/只），且 `amount` 口径与
东财一致（600519 当天 5,849,112,576 vs 东财 5,849,112,431，差 1e-7 相对量级＝上游四舍五入）。

数据来源与口径
--------------
· 客户端的 `eltdx` 包来自**数据源软件**的 `vendor_libs`（本仓不自带，避免重复 vendor）；
  用 `DSQ_VENDOR_LIBS` 环境变量或 `--vendor-libs` 指定目录，缺依赖时**如实报错而不是跳过**。
· 通达信 `volume_lots` 是手、`amount` 是元；**amount 与复权无关**（qfq/none/hfq 同一天同值）⇒
  本工具只填 `amount IS NULL` 的行，三档全填，绝不覆盖已有值。
· `all_pages=True` 让 eltdx 自动翻页（单页上限 800 根），因此**老缺口（2015 年前）也能补到**。

用法
----
    python tools/backfill_amount_tdx.py --dry-run            # 只看缺口与可补行数
    python tools/backfill_amount_tdx.py                      # 生产：补全部 amount 空值
    python tools/backfill_amount_tdx.py --limit 20           # 只补缺得最多的 20 只
    python tools/backfill_amount_tdx.py --codes 000033.SZ,600656.SH
退出码：0 成功（含无缺口）/ 1 全部取数失败 / 2 前置条件错误
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.cache import CACHE_DIR  # noqa: E402
from data.ro_connect import connect_ro  # noqa: E402

DB = (CACHE_DIR / "bars.db").as_posix()
DEFAULT_VENDOR = Path(r"D:\DEEPSEEK\数据源软件\vendor_libs")
MARK = {"SH": "sh", "SZ": "sz", "BJ": "bj"}


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def full_code(code: str) -> str:
    """两种写法都认：`600519.SH`（个股/常规）与 `SZ.399001`（本仓指数行）。"""
    s = str(code).strip().upper()
    if "." in s:
        a, b = s.split(".", 1)
        if a in ("SH", "SZ", "BJ"):
            return MARK[a] + b
        return MARK.get(b, "sz") + a
    return "sz" + s


def load_client(vendor: Path):
    """import eltdx（来自数据源软件的 vendor_libs）；缺依赖直接抛错，不静默跳过。"""
    v = str(vendor)
    if v not in sys.path:
        sys.path.insert(0, v)
    try:
        from eltdx import TdxClient
    except Exception as e:                                        # noqa: BLE001
        raise RuntimeError(f"import eltdx 失败（{vendor}）：{type(e).__name__}: {e}") from e
    os.environ.setdefault("ELTDX_DATA_DIR", str(BASE / "data" / "cache" / "eltdx"))
    return TdxClient()


PAGE = 800          # 通达信单页上限（protocol/constants.MAX_KLINE_PAGE_SIZE）
MAX_PAGES = 12      # 12 × 800 = 9,600 根，足够覆盖 1990 年代至今


def fetch_all_bars(client, full: str) -> list:
    """按 start/count 手动分页取全历史（★不能依赖 `all_pages=True`：本版 eltdx 传它会返回空序列）。"""
    out = []
    for page in range(MAX_PAGES):
        res = client.bars.get([full], period="day", adjust="none",
                              start=page * PAGE, count=PAGE)
        s = (res or {}).get(full) if isinstance(res, dict) else None
        bars = list(getattr(s, "bars", []) or []) if s is not None else []
        if not bars:
            break
        out.extend(bars)
        if len(bars) < PAGE:
            break
    return out



def find_gaps(con, limit: int = 0, codes: list | None = None):
    """→ [(code, 最小缺失日, 最大缺失日, 缺失行数)]；票池取 bar_meta，逐票索引探测（秒级）。"""
    pool = codes or [r[0] for r in con.execute("SELECT code FROM bar_meta WHERE adjust='qfq'")]
    out = []
    for code in pool:
        # ★只认「有成交量、却没成交额」—— 停牌日占位行（volume 为 NULL/0）在上游本来就没有成交额，
        #   按数据边界第 5 条（NULL = 上游没给，禁止 fillna）**必须留 NULL**，填了就是造数据。
        hit = con.execute("SELECT 1 FROM daily_bar WHERE code=? AND adjust='qfq' AND amount IS NULL "
                          "AND close>0 AND volume IS NOT NULL AND volume>0 LIMIT 1", (code,)).fetchone()
        if not hit:
            continue
        mn, mx, n = con.execute(
            "SELECT MIN(date), MAX(date), COUNT(*) FROM daily_bar WHERE code=? AND adjust='qfq' "
            "AND amount IS NULL AND close>0 AND volume IS NOT NULL AND volume>0", (code,)).fetchone()
        out.append((code, mn, mx, n))
    out.sort(key=lambda r: -r[3])
    return out[:limit] if limit else out


def apply_amounts(con, code: str, amt: dict) -> int:
    """只填 amount IS NULL（三档 adjust 同值）"""
    n = 0
    for d, v in amt.items():
        cur = con.execute(
            "UPDATE daily_bar SET amount=? WHERE code=? AND date=? AND amount IS NULL",
            (v, code, d))
        n += cur.rowcount or 0
    return n


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--vendor-libs", default=os.environ.get("DSQ_VENDOR_LIBS") or str(DEFAULT_VENDOR))
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--codes", default="")
    ap.add_argument("--batch", type=int, default=40, help="每请求多少只（eltdx 内部还会再并发）")
    ap.add_argument("--sleep", type=float, default=0.05, help="批间礼貌间隔（秒）")
    ap.add_argument("--progress", type=int, default=20)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    if not Path(DB).exists():
        log(f"找不到 {DB}")
        return 2
    logs = [r[0] for r in []]
    con_ro = connect_ro(DB, timeout=60)
    try:
        want = [c.strip().upper() for c in args.codes.split(",") if c.strip()] or None
        gaps = find_gaps(con_ro, limit=args.limit, codes=want)
    finally:
        con_ro.close()
    if not gaps:
        log("没有 amount 缺口")
        return 0
    total_rows = sum(g[3] for g in gaps)
    log(f"通达信补 amount：缺口 {len(gaps)} 只 / {total_rows} 行" + (" [dry-run]" if args.dry_run else ""))

    client = load_client(Path(args.vendor_libs))
    con = sqlite3.connect(DB, timeout=60)
    con.execute("PRAGMA busy_timeout=60000")
    t0 = time.time()
    done = filled_codes = filled_rows = empty = fail = 0
    try:
        for i in range(0, len(gaps), max(1, args.batch)):
            batch = gaps[i:i + args.batch]
            codes = [g[0] for g in batch]
            for code in codes:
                bars = []
                try:
                    bars = fetch_all_bars(client, full_code(code))
                except Exception as e:                            # noqa: BLE001
                    fail += 1
                    if fail <= 5:
                        log(f"  ★{code} 取数失败：{type(e).__name__}: {str(e)[:80]}")
                if not bars:
                    empty += 1
                    continue
                amt = {}
                for b in bars:
                    t = getattr(b, "time", None)
                    a = getattr(b, "amount", None)
                    if t is not None and a and a > 0:
                        amt[t.strftime("%Y-%m-%d")] = float(a)
                n = 0 if args.dry_run else apply_amounts(con, code, amt)
                if args.dry_run:
                    g = next(x for x in batch if x[0] == code)
                    n = sum(1 for d in amt if g[1] <= d <= g[2])
                if n:
                    filled_codes += 1
                    filled_rows += n
                done += 1
            if not args.dry_run:
                con.commit()
            if args.sleep > 0:
                time.sleep(args.sleep)
            if args.progress and (done % args.progress == 0 or done == len(gaps)):
                _el = max(1e-6, time.time() - t0)
                rate = done / _el
                _eta = f"剩 ~{(len(gaps) - done) / rate / 60:.0f}m" if rate > 0 else "剩 ~?"
                log(f"  进度 {done}/{len(gaps)} · 补 {filled_codes} 只/{filled_rows} 行"
                    f" · {rate:.1f} 只/s · {_eta}"
                    f" · 无数据 {empty} / 失败 {fail}")
        if not args.dry_run:
            con.commit()
    finally:
        con.close()
        try:
            client.close()
        except Exception:                                     # noqa: BLE001
            pass
    log(f"★汇总：补 {filled_codes} 只 / {filled_rows} 行 · 无数据 {empty} · 失败 {fail}"
        + (" [dry-run 未写]" if args.dry_run else ""))
    if filled_rows == 0 and empty + fail >= len(gaps):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
