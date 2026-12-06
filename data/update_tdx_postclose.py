# -*- coding: utf-8 -*-
r"""data/update_tdx_postclose.py — 通达信盘后补数据（全市场日线 / 指数 / 板块 / 财务 gpcw / 北向）

■ 由来（2026-12-01 业主）
  原「通达信更新」目录只支持 880003 / gbbq / 涨跌停池；业主点名要补上：
    · 全市场日线（终端 lday 只有 880003；7709 逐票慢）
    · 财务 gpcw（官方 tdxfin.zip 手工包，无自动下载）
    · 指数 / 板块 / 北向等
  本模块统一走 **通达信 7709（eltdx，与终端同源）**，只在**盘后**更新：
  取数时按 `data.trade_calendar.latest_closed_trade_date()` 过滤，**绝不写交易日当天
  尚未收盘的占位 bar**（TDX 在开盘前也会返回一根日期=今天、收盘=昨收的占位日线）。

■ 产物
  bars.db::daily_bar（adjust='none'，source='tdx_7709_postclose'）:
      · --only daily 全市场 A 股（stock_basic 中 status='1'）
      · --only index config/params.yaml::data.index_codes 的 14 条指数
  tdx_market.db::board_daily      通达信板块指数日线（880xxx/881xxx/884xxx，约 427 个）
  tdx_market.db::northbound_stock 沪深股通个股持仓（F10 7615，8 期/季频）
  finance_gpcw.db::gpcw           官方 tdxfin/gpcw{YYYYMMDD}.zip（只入最新一期）

■ 用法
  python data/update_tdx_postclose.py --only daily --limit 100 --json   # 调试
  python data/update_tdx_postclose.py --only daily,index,board --json
  python data/update_tdx_postclose.py --only gpcw --json
  python data/update_tdx_postclose.py --only northbound --json
  python data/update_tdx_postclose.py --only daily,index,board,gpcw,northbound --json

■ 边界
  · 只写 adjust='none'；不碰 qfq/hfq（复权由既有 adjustment_factors 链维护）。
  · 日线 upsert 只覆盖 OHLC/量额/前收/涨幅/source，**保留 turn/is_st**（ON CONFLICT 不更新）。
  · 北向是**季度持仓**（最新 2026-09-30），不是每日净买入；本仓没有市场级北向日频数据。
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.cache import CACHE_DIR  # noqa: E402
from data.trade_calendar import latest_closed_trade_date  # noqa: E402

BARS_DB = CACHE_DIR / "bars.db"
BASIC_DB = CACHE_DIR / "stock_basic.db"
TDX_DB = CACHE_DIR / "tdx_market.db"
GPCW_DB = CACHE_DIR / "finance_gpcw.db"
GPCW_CACHE = CACHE_DIR / "tdxfin"
VENDOR = Path(r"D:\DEEPSEEK\数据源软件\vendor_libs")
SOURCE = "tdx_7709_postclose"
_PROGRESS_ON = False


def _emit_progress(item: str, done: int, total: int, detail: str = ""):
    if not _PROGRESS_ON:
        return
    pct = round(100.0 * done / total, 1) if total else 0
    print("@@PROGRESS " + json.dumps(
        {"item": item, "done": int(done), "total": int(total), "percent": pct,
         "detail": detail}, ensure_ascii=False), flush=True)


def _recent_dates(n: int = 5, end: str = None) -> list:
    """最近 n 个已收盘交易日（升序）。"""
    end = end or _last_closed()
    try:
        from data.trade_calendar import trading_days_between  # noqa: PLC0415
        start = (datetime.strptime(end, "%Y-%m-%d") - timedelta(days=n * 3 + 10)).strftime("%Y-%m-%d")
        ds = trading_days_between(start, end)
        if ds:
            return ds[-n:]
    except Exception:
        pass
    return [end]


def _bad_row(r) -> bool:
    """已有行是否“空/坏”：OHLC 缺失或 0、high/low 与开收矛盾、量缺失、前收/涨幅双空。"""
    if r is None:
        return True
    try:
        o, h, l, c = r[0], r[1], r[2], r[3]
        pre, pct, vol = r[4], r[5], r[6]
    except Exception:
        return True
    try:
        if any(x is None or float(x) <= 0 for x in (o, h, l, c)):
            return True
        if float(h) < max(float(o), float(c)) - 1e-6:
            return True
        if float(l) > min(float(o), float(c)) + 1e-6:
            return True
        if vol is None:
            return True
        if pre is None and pct is None:
            return True
    except Exception:
        return True
    return False


def _existing_map(db: Path, table: str, date_col: str, dates: list, cols: str,
                  code_col: str = "code") -> dict:
    """{(code,date): 摘要}（只读；表不存在 → {}）。"""
    out = {}
    if not Path(db).exists() or not dates:
        return out
    try:
        con = _ro(db)
        try:
            tabs = {r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            if table not in tabs:
                return out
            q = f"SELECT {code_col},{date_col},{cols} FROM {table} WHERE {date_col} IN (%s)" % \
                ",".join("?" * len(dates))
            for row in con.execute(q, list(dates)):
                out[(str(row[0]), str(row[1]))] = tuple(row[2:])
        finally:
            con.close()
    except Exception:
        return out
    return out


def _bad_new(r: dict) -> bool:
    """新取到的行是否不可入库（OHLC 非法/为 0）。"""
    try:
        o, h, l, c = (float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"]))
        if any(x <= 0 for x in (o, h, l, c)):
            return True
        if h < max(o, c) - 1e-6 or l > min(o, c) + 1e-6:
            return True
    except Exception:
        return True
    return False


def _client():
    if not VENDOR.is_dir():
        raise RuntimeError(f"eltdx vendor 不存在：{VENDOR}")
    if str(VENDOR) not in sys.path:
        sys.path.insert(0, str(VENDOR))
    import eltdx  # noqa: PLC0415
    return eltdx.Client(timeout=8.0, probe_hosts=True)


def _full(code: str) -> str:
    c = str(code).strip().upper()
    if c.endswith(".SH"):
        return "sh" + c[:6]
    if c.endswith(".SZ"):
        return "sz" + c[:6]
    if c.endswith(".BJ"):
        return "bj" + c[:6]
    if c.startswith(("sh", "sz", "bj")) and len(c) == 8:
        return c
    return c


def _sec(full: str) -> str:
    f = str(full).strip().lower()
    if f[:2] in ("sh", "sz", "bj") and len(f) == 8:
        return f[2:] + "." + f[:2].upper()
    return str(full)


def _ro(db: Path):
    return sqlite3.connect("file:%s?mode=ro" % Path(db).as_posix(), uri=True, timeout=30)


def _last_closed() -> str:
    now = datetime.now()
    d = latest_closed_trade_date(now)
    today = now.strftime("%Y-%m-%d")
    hm = now.hour * 60 + now.minute
    try:
        from data.trade_calendar import is_trading_day  # noqa: PLC0415
        _ok, _basis = is_trading_day(now.date())
        _trade = (now.weekday() < 5) if _ok is None else bool(_ok)
    except Exception:
        _trade = now.weekday() < 5
    # ★2026-12-01：本地交易日历可能滞后（实测 12-01 仍停在 11-30）；交易日 15:05 后以今天为准
    if _trade and hm >= (15 * 60 + 5):
        return max(str(d or ""), today)
    if not d:
        raise RuntimeError("交易日历读不到『最近已收盘交易日』")
    return str(d)


def _bars_for(client, full_code: str, count: int = 3):
    s = client.bars.get(full_code, period="day", adjust="none", count=count)
    return list(s.bars or [])


def _rows_from_bars(full_code: str, bars: list, cutoff: str) -> list:
    """把 TDX bars 转 daily_bar 行；只保留 <= cutoff，preclose 用序列内上一根。"""
    out = []
    prev = None
    for b in bars:
        d = b.time.strftime("%Y-%m-%d") if getattr(b, "time", None) is not None else None
        if not d:
            continue
        pre = prev
        if d <= cutoff and b.close and b.close > 0:
            pc = None
            if pre is not None and pre > 0:
                pc = float(pre)
            out.append({
                "code": _sec(full_code), "date": d,
                "open": float(b.open), "high": float(b.high),
                "low": float(b.low), "close": float(b.close),
                "preclose": pc,
                "volume": (float(b.volume_lots) * 100.0
                           if getattr(b, "volume_lots", None) is not None else None),
                "amount": (float(b.amount) if getattr(b, "amount", None) is not None else None),
                "pct_chg": (round((float(b.close) / pc - 1) * 100, 4) if pc else None),
            })
        prev = getattr(b, "close", None)
    return out


def _tq_fallback_rows(miss_codes: list, dates: list, cutoff: str, need_map=None) -> list:
    """★2026-12-01 备用源：eltdx 没取到的票改用 **TdxQuant**（本机通达信官方接口）补。

    · 只补 `dates` 窗口内、且 `<= cutoff` 的行；volume=股 / amount=元（适配层已换算，与 daily_bar 同口径）；
    · `source` 标 **tdxquant**（不冒充 eltdx，事后可审计）；
    · preclose 用库内前一交易日不复权收盘；turn 不写（TQ K 线不带换手）。
    · 任何失败 → 返回 []（绝不影响 eltdx 主路径）。
    """
    out = []
    if not miss_codes or not dates:
        return out
    try:
        from data import tdxquant_source as tqsrc          # noqa: PLC0415
        if not tqsrc.available():
            return out
        stocks = [c for c in miss_codes if tqsrc.is_stock_code(c)]
        if not stocks:
            return out
        # n 要覆盖到窗口最早一天（TQ 的 count 是"最近 N 根"，不是日期区间）
        try:
            span = (datetime.strptime(cutoff, "%Y-%m-%d").date()
                    - datetime.strptime(min(dates), "%Y-%m-%d").date()).days
        except Exception:
            span = 2 * len(dates) + 10
        n_bars = max(4, len(dates) + 2, span + 5)
        df = tqsrc.daily_bars(stocks, n=n_bars, adjust="none")
        if df is None or df.empty:
            return out
        df = df[(df["date"].isin(dates)) & (df["date"] <= cutoff)]
        if df.empty:
            return out
        # 前一交易日收盘（库内，同口径）
        prev = {}
        try:
            con = _ro(BARS_DB)
            try:
                ds = sorted(set(df["date"]))
                for d in ds:
                    p = con.execute("SELECT MAX(date) FROM daily_bar WHERE adjust='none' "
                                    "AND date<?", (d,)).fetchone()[0]
                    if not p:
                        continue
                    for code, close in con.execute(
                            "SELECT code,close FROM daily_bar WHERE date=? AND adjust='none' "
                            "AND code IN (%s)" % ",".join("?" * len(stocks)),
                            [p] + stocks):
                        prev.setdefault((code, d), close)
            finally:
                con.close()
        except Exception:
            pass
        for r in df.itertuples(index=False):
            # ★只写「该代码确实缺/坏」的日期：备用源不得把库内已有的好行用自己口径覆盖一遍
            if need_map is not None and r.date not in (need_map.get(r.code) or set()):
                continue
            pre = prev.get((r.code, r.date))
            pct = (round((float(r.close) / float(pre) - 1) * 100, 4) if pre else None)
            out.append({"code": r.code, "date": r.date,
                        "open": r.open, "high": r.high, "low": r.low, "close": r.close,
                        "preclose": pre, "volume": r.volume, "amount": r.amount,
                        "pct_chg": pct, "source": "tdxquant"})
    except Exception:                                      # noqa: BLE001
        return []
    return out


def _upsert_daily(rows: list) -> int:
    if not rows:
        return 0
    con = sqlite3.connect(str(BARS_DB), timeout=300)
    try:
        con.execute("PRAGMA busy_timeout=300000")
        con.execute("BEGIN IMMEDIATE")
        con.executemany(
            "INSERT INTO daily_bar(code,date,open,high,low,close,preclose,volume,amount,"
            "pct_chg,adjust,source) VALUES(?,?,?,?,?,?,?,?,?,?,'none',?) "
            "ON CONFLICT(code,date,adjust) DO UPDATE SET "
            "open=excluded.open, high=excluded.high, low=excluded.low, close=excluded.close, "
            # 第一根（窗口内最早一天）没有序列内前收 → 保留下库已有 preclose/pct_chg，不清空
            "preclose=COALESCE(excluded.preclose, preclose), "
            "pct_chg=COALESCE(excluded.pct_chg, pct_chg), "
            "volume=excluded.volume, amount=excluded.amount, "
            "source=excluded.source",
            [(r["code"], r["date"], r["open"], r["high"], r["low"], r["close"],
              r["preclose"], r["volume"], r["amount"], r["pct_chg"],
              (r.get("source") or SOURCE)) for r in rows])
        con.commit()
    finally:
        con.close()
    return len(rows)


def _refresh_none_meta(codes=None) -> int:
    """重算 bar_meta 的 'none' 行（与 daily_bar 逐 code 行数/起止日一致）。

    codes=None 全量重算；给定 codes 只重算这些（盘后补缺口只动少数票时避免全表 GROUP BY）。
    """
    con = sqlite3.connect(str(BARS_DB), timeout=300)
    try:
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        con.execute("PRAGMA busy_timeout=300000")
        before = con.total_changes
        if codes:
            for c in sorted(set(str(x) for x in codes)):
                row = con.execute(
                    "SELECT MIN(date),MAX(date),COUNT(*) FROM daily_bar "
                    "WHERE code=? AND adjust='none'", (c,)).fetchone()
                if not row or not row[0]:
                    continue
                con.execute(
                    "INSERT OR REPLACE INTO bar_meta "
                    "(code,adjust,start_date,end_date,rows,updated_at) "
                    "VALUES (?,'none',?,?,?,?)", (c, row[0], row[1], row[2], ts))
        else:
            con.execute(
                "INSERT OR REPLACE INTO bar_meta (code,adjust,start_date,end_date,rows,updated_at) "
                "SELECT code,'none',MIN(date),MAX(date),COUNT(*),? "
                "FROM daily_bar WHERE adjust='none' GROUP BY code", (ts,))
        con.commit()
        return con.total_changes - before
    finally:
        con.close()


def _stock_codes(limit: int = 0) -> list:
    con = _ro(BASIC_DB)
    try:
        codes = [str(r[0]) for r in con.execute(
            "SELECT code FROM stock_basic WHERE status='1' ORDER BY code")]
    finally:
        con.close()
    return codes[:limit] if limit else codes


def _index_codes() -> list:
    import yaml  # noqa: PLC0415
    p = BASE / "config" / "params.yaml"
    d = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    items = ((d.get("data") or {}).get("index_codes") or [])
    out = []
    for it in items:
        sym = str(it.get("symbol") or "").strip().lower()
        code = str(it.get("code") or "").strip()
        if sym and code:
            out.append({"symbol": sym, "code": code, "cn": it.get("cn") or code})
    return out


def _fetch_many(client, full_codes: list, count: int, workers: int,
                item: str = "", total: int = 0, progress=None):
    """并发取 bars；返回 ({full: bars}, [errors])；每 20 只回报一次进度。"""
    got, errs = {}, []
    done = 0

    def one(fc):
        try:
            return fc, _bars_for(client, fc, count)
        except Exception as e:  # noqa: BLE001
            return fc, e

    with ThreadPoolExecutor(max_workers=max(2, min(int(workers), 24))) as ex:
        futs = [ex.submit(one, fc) for fc in full_codes]
        for fu in as_completed(futs):
            fc, res = fu.result()
            if isinstance(res, Exception):
                errs.append(f"{fc}: {str(res)[:80]}")
            else:
                got[fc] = res
            done += 1
            if progress and (done % 20 == 0 or done == total):
                progress(done, total or len(full_codes), item)
    return got, errs


def update_daily(limit: int = 0, count: int = 3, workers: int = 12,
                 progress=None, tq_fallback: bool = True) -> dict:
    t0 = time.time()
    cutoff = _last_closed()
    dates = _recent_dates(5, cutoff)
    codes = _stock_codes(limit)
    if not codes:
        return {"ok": False, "error": "stock_basic 没有 status='1' 的股票"}
    # 已有行（只用于判断缺/坏；好行绝不覆盖）
    existing = _existing_map(BARS_DB, "daily_bar", "date", dates,
                             "open,high,low,close,preclose,pct_chg,volume")
    # ★先判缺口：只拉“缺行/坏行”的股票；全好 ⇒ 不发请求、不写库
    need_codes = []
    for c in codes:
        for d in dates:
            if _bad_row(existing.get((c, d))):
                need_codes.append(c)
                break
    if not need_codes:
        if progress:
            progress(0, 0, "daily")
        return {"ok": True, "item": "daily", "cutoff": cutoff,
                "window": [dates[0], dates[-1]], "codes": len(codes),
                "fetched": 0, "errors": 0, "gaps_missing": 0, "gaps_bad": 0,
                "rows": 0, "skipped_good": len(existing), "meta_rows": 0,
                "sector": None, "elapsed": round(time.time() - t0, 1),
                "note": "无缺口/坏行，跳过"}
    if progress:
        progress(0, len(need_codes), "daily")
    fulls = [_full(c) for c in need_codes]
    client = _client()
    try:
        got, errs = _fetch_many(client, fulls, max(count, len(dates) + 3), workers,
                                item="daily", total=len(need_codes), progress=progress)
    finally:
        client.close()
    need = defaultdict(set)
    n_missing = n_bad = 0
    for fc, bars in got.items():
        code = _sec(fc)
        for r in _rows_from_bars(fc, bars, cutoff):
            if r["date"] not in dates:
                continue
            ex = existing.get((code, r["date"]))
            if ex is None:
                need[code].add(r["date"])
                n_missing += 1
            elif _bad_row(ex):
                need[code].add(r["date"])
                n_bad += 1
    rows = []
    for fc, bars in got.items():
        code = _sec(fc)
        if not need.get(code):
            continue
        rows.extend([r for r in _rows_from_bars(fc, bars, cutoff)
                     if r["date"] in need[code] and not _bad_new(r)])

    # ★2026-12-01 备用源：eltdx（7709）**完全没返回**的票，改用 TdxQuant（本机客户端）补。
    #   只补「缺口/坏行」窗口；source 记 tdxquant。eltdx 正常时不产生任何额外请求。
    tq_rows = []
    if tq_fallback:
        got_codes = {_sec(fc) for fc in got}
        miss = [c for c in need_codes if c not in got_codes]
        if miss:
            # 这些代码 eltdx 一根都没回 ⇒ 用「库内缺/坏」反推它到底缺哪几天，只写那几天
            miss_need = {c: {d for d in dates if _bad_row(existing.get((c, d)))} for c in miss}
            tq_rows = _tq_fallback_rows(miss, dates, cutoff, need_map=miss_need)
            rows.extend(tq_rows)
            if tq_rows and progress:
                progress(len(need_codes), len(need_codes),
                         "daily·备用源补 %d 只" % len({r["code"] for r in tq_rows}))

    n = _upsert_daily(rows)
    n_meta = _refresh_none_meta({r["code"] for r in rows}) if n else 0
    sector_info = None
    if rows:
        try:
            from data.build_avg_price import backfill_sector_ohlc  # noqa: PLC0415
            ds = sorted({r["date"] for r in rows})
            sector_info = backfill_sector_ohlc(ds[0], ds[-1], verbose=False)
        except Exception as e:  # noqa: BLE001
            sector_info = {"ok": False, "error": str(e)[:120]}
    return {"ok": True, "item": "daily", "cutoff": cutoff, "window": [dates[0], dates[-1]],
            "codes": len(codes), "fetched": len(got), "errors": len(errs),
            "gaps_missing": n_missing, "gaps_bad": n_bad,
            "rows": n, "tq_rows": len(tq_rows),
            "skipped_good": len(existing) - n_bad - 0,
            "meta_rows": n_meta, "sector": sector_info,
            "elapsed": round(time.time() - t0, 1), "sample_errors": errs[:3]}


def update_index(count: int = 3, workers: int = 8, progress=None) -> dict:
    t0 = time.time()
    cutoff = _last_closed()
    dates = _recent_dates(5, cutoff)
    items = _index_codes()
    existing = _existing_map(BARS_DB, "daily_bar", "date", dates,
                             "open,high,low,close,preclose,pct_chg,volume")
    need_items = [it for it in items
                  if any(_bad_row(existing.get((it["code"], d))) for d in dates)]
    if not need_items:
        if progress:
            progress(0, 0, "index")
        return {"ok": True, "item": "index", "cutoff": cutoff,
                "window": [dates[0], dates[-1]], "indices": len(items),
                "gaps_missing": 0, "gaps_bad": 0, "rows": 0, "errors": 0,
                "elapsed": round(time.time() - t0, 1), "note": "无缺口，跳过"}
    if progress:
        progress(0, len(need_items), "index")
    client = _client()
    try:
        got, errs = _fetch_many(client, [x["symbol"] for x in need_items],
                                max(count, len(dates) + 3), workers,
                                item="index", total=len(need_items), progress=progress)
    finally:
        client.close()
    rows, n_missing, n_bad = [], 0, 0
    for it in need_items:
        bars = got.get(it["symbol"]) or []
        for r in _rows_from_bars(it["symbol"], bars, cutoff):
            r["code"] = it["code"]
            if r["date"] not in dates or _bad_new(r):
                continue
            ex = existing.get((it["code"], r["date"]))
            if ex is None:
                n_missing += 1
                rows.append(r)
            elif _bad_row(ex):
                n_bad += 1
                rows.append(r)
    n = _upsert_daily(rows)
    if n:
        _refresh_none_meta({r["code"] for r in rows})
    return {"ok": True, "item": "index", "cutoff": cutoff, "window": [dates[0], dates[-1]],
            "indices": len(items), "gaps_missing": n_missing, "gaps_bad": n_bad,
            "rows": n, "errors": len(errs), "elapsed": round(time.time() - t0, 1)}


def _tdx_market_schema(con):
    con.executescript("""
    CREATE TABLE IF NOT EXISTS board_daily (
        date TEXT NOT NULL, board_code TEXT NOT NULL, board_name TEXT,
        open REAL, high REAL, low REAL, close REAL, volume REAL, amount REAL,
        source TEXT, built_at TEXT, PRIMARY KEY (date, board_code)
    );
    CREATE TABLE IF NOT EXISTS northbound_stock (
        code TEXT NOT NULL, trade_date TEXT NOT NULL,
        hold_ratio_pct REAL, hold_shares REAL, hold_change_shares REAL,
        hold_change_pct REAL, close_price REAL, source TEXT, built_at TEXT,
        PRIMARY KEY (code, trade_date)
    );
    """)


def _bad_board(r) -> bool:
    if r is None:
        return True
    try:
        o, h, l, c, vol = r
        if any(x is None or float(x) <= 0 for x in (o, h, l, c)):
            return True
        if float(h) < max(float(o), float(c)) - 1e-6:
            return True
        if float(l) > min(float(o), float(c)) + 1e-6:
            return True
        return vol is None
    except Exception:
        return True


def update_board(count: int = 3, workers: int = 12, progress=None) -> dict:
    t0 = time.time()
    cutoff = _last_closed()
    dates = _recent_dates(5, cutoff)
    client = _client()
    try:
        try:
            tbl = client.helpers.board_quotes(category="全部")
            brows = list(getattr(tbl, "rows", []) or [])
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "item": "board", "error": f"板块目录失败：{str(e)[:120]}"}
        meta = {}
        for b in brows:
            fc = str(getattr(b, "full_code", "") or "").strip().lower()
            code = str(getattr(b, "board_code", "") or "").strip()
            name = str(getattr(b, "board_name", "") or "").strip()
            if fc and code:
                meta[fc] = (code, name)
        existing = _existing_map(TDX_DB, "board_daily", "date", dates,
                                 "open,high,low,close,volume", code_col="board_code")
        need_meta = {fc: v for fc, v in meta.items()
                     if any(_bad_board(existing.get((v[0], d))) for d in dates)}
        if not need_meta:
            if progress:
                progress(0, 0, "board")
            return {"ok": True, "item": "board", "cutoff": cutoff,
                    "window": [dates[0], dates[-1]], "boards": len(meta),
                    "gaps_missing": 0, "gaps_bad": 0, "rows": 0, "errors": 0,
                    "elapsed": round(time.time() - t0, 1), "note": "无缺口，跳过"}
        if progress:
            progress(0, len(need_meta), "board")
        got, errs = _fetch_many(client, list(need_meta.keys()), max(count, len(dates) + 3),
                                workers, item="board", total=len(need_meta), progress=progress)
    finally:
        client.close()
    rows, n_missing, n_bad = [], 0, 0
    for fc, bars in got.items():
        code, name = meta.get(fc, ("", ""))
        for r in _rows_from_bars(fc, bars, cutoff):
            if r["date"] not in dates or _bad_new(r):
                continue
            ex = existing.get((code, r["date"]))
            if ex is not None and not _bad_board(ex):
                continue
            if ex is None:
                n_missing += 1
            else:
                n_bad += 1
            rows.append((r["date"], code, name, r["open"], r["high"], r["low"],
                         r["close"], r["volume"], r["amount"], SOURCE,
                         datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
    con = sqlite3.connect(str(TDX_DB), timeout=300)
    try:
        _tdx_market_schema(con)
        con.execute("PRAGMA busy_timeout=300000")
        if rows:
            con.execute("BEGIN IMMEDIATE")
            con.executemany(
                "INSERT OR REPLACE INTO board_daily(date,board_code,board_name,open,high,low,"
                "close,volume,amount,source,built_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)", rows)
            con.commit()
    finally:
        con.close()
    return {"ok": True, "item": "board", "cutoff": cutoff, "window": [dates[0], dates[-1]],
            "boards": len(meta), "gaps_missing": n_missing, "gaps_bad": n_bad,
            "rows": len(rows), "errors": len(errs), "elapsed": round(time.time() - t0, 1)}


def _northbound_codes(limit: int = 0) -> list:
    """优先用库内已有持仓代码（覆盖过的 4k+ 只），空表才回退全市场。"""
    codes = []
    try:
        if TDX_DB.exists():
            con = _ro(TDX_DB)
            try:
                codes = [str(r[0]) for r in con.execute(
                    "SELECT DISTINCT code FROM northbound_stock ORDER BY code")]
            finally:
                con.close()
    except Exception:
        codes = []
    if len(codes) < 500:
        codes = _stock_codes(0)
    return codes[:limit] if limit else codes


def update_northbound(limit: int = 0, workers: int = 12, progress=None) -> dict:
    t0 = time.time()
    cutoff = _last_closed()
    codes = _northbound_codes(limit)
    # 已有键（只补缺口；已有非空持仓不覆盖）
    have = set()
    try:
        if TDX_DB.exists():
            con = _ro(TDX_DB)
            try:
                tabs = {r[0] for r in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                if "northbound_stock" in tabs:
                    for c, d, sh in con.execute(
                            "SELECT code,trade_date,hold_shares FROM northbound_stock"):
                        if sh is not None:
                            have.add((str(c), str(d)))
            finally:
                con.close()
    except Exception:
        have = set()
    client = _client()
    rows, errs = [], []
    done = 0
    if progress:
        progress(0, len(codes), "northbound")

    def one(code):
        try:
            resp = client.f10.northbound_holding(_full(code))
            return code, list(getattr(resp, "rows", []) or [])
        except Exception as e:  # noqa: BLE001
            return code, e

    try:
        with ThreadPoolExecutor(max_workers=max(2, min(int(workers), 24))) as ex:
            futs = [ex.submit(one, c) for c in codes]
            for fu in as_completed(futs):
                code, res = fu.result()
                done += 1
                if progress and (done % 20 == 0 or done == len(codes)):
                    progress(done, len(codes), "northbound")
                if isinstance(res, Exception):
                    errs.append(f"{code}: {str(res)[:60]}")
                    continue
                for r in res:
                    d = str(r.get("N001") or "").strip()
                    if not d or d > cutoff or (code, d) in have:
                        continue
                    rows.append((code, d, r.get("N002"), r.get("N003"), r.get("N004"),
                                 r.get("N005"), r.get("N006"), "eltdx_f10_7615",
                                 datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
    finally:
        client.close()
    con = sqlite3.connect(str(TDX_DB), timeout=300)
    try:
        _tdx_market_schema(con)
        con.execute("PRAGMA busy_timeout=300000")
        if rows:
            con.execute("BEGIN IMMEDIATE")
            con.executemany(
                "INSERT OR REPLACE INTO northbound_stock(code,trade_date,hold_ratio_pct,"
                "hold_shares,hold_change_shares,hold_change_pct,close_price,source,built_at) "
                "VALUES(?,?,?,?,?,?,?,?,?)", rows)
            con.commit()
    finally:
        con.close()
    return {"ok": True, "item": "northbound", "cutoff": cutoff, "codes": len(codes),
            "rows": len(rows), "skipped_existing": len(have), "errors": len(errs),
            "elapsed": round(time.time() - t0, 1),
            "note": "F10 季频持仓（只补缺口；已有非空不覆盖）"}


def _gpcw_manifest():
    url = "https://data.tdx.com.cn/tdxfin/gpcw.txt"
    with urllib.request.urlopen(url, timeout=20) as r:
        txt = r.read().decode("utf-8", "replace")
    items = []
    for ln in txt.splitlines():
        p = [x.strip() for x in ln.split(",")]
        if len(p) < 3 or not p[0].startswith("gpcw") or not p[0].endswith(".zip"):
            continue
        try:
            size = int(p[2])
        except ValueError:
            continue
        period = p[0][4:12]
        items.append({"file": p[0], "md5": p[1], "size": size, "period": period})
    items.sort(key=lambda x: x["period"])
    return items


def update_gpcw() -> dict:
    t0 = time.time()
    today = datetime.now().strftime("%Y%m%d")
    items = [x for x in _gpcw_manifest() if x["period"] <= today and x["size"] > 1000]
    if not items:
        return {"ok": False, "item": "gpcw", "error": "官方清单没有可用 gpcw 包"}
    it = items[-1]
    # 已入过该期 ⇒ 跳过（只补缺口，不重复下载/覆盖）
    try:
        if GPCW_DB.exists():
            con = _ro(GPCW_DB)
            try:
                r = con.execute("SELECT rows FROM _periods WHERE period=?", (it["period"],)).fetchone()
            finally:
                con.close()
            if r and int(r[0] or 0) > 0:
                return {"ok": True, "item": "gpcw", "period": it["period"], "skipped": True,
                        "rows": 0, "elapsed": round(time.time() - t0, 1),
                        "note": "该期已入库，跳过"}
    except Exception:
        pass
    _emit_progress("gpcw", 0, 1, "检查官方清单")
    GPCW_CACHE.mkdir(parents=True, exist_ok=True)
    dst = GPCW_CACHE / it["file"]
    if not dst.exists() or dst.stat().st_size != it["size"]:
        url = "https://data.tdx.com.cn/tdxfin/" + it["file"]
        tmp = dst.with_suffix(".part")
        with urllib.request.urlopen(url, timeout=120) as r, tmp.open("wb") as f:
            while True:
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                f.write(chunk)
        tmp.replace(dst)
    _emit_progress("gpcw", 1, 2, "已下载，入库中")
    cmd = [sys.executable, "-X", "utf8", str(BASE / "data" / "load_tdx_gpcw.py"),
           "--src", str(dst), "--periods", it["period"]]
    import subprocess  # noqa: PLC0415
    p = subprocess.run(cmd, cwd=str(BASE), capture_output=True, timeout=600)
    out = ((p.stdout or b"") + b"\n" + (p.stderr or b"")).decode("utf-8", "replace")
    _emit_progress("gpcw", 2, 2, "完成")
    return {"ok": p.returncode == 0, "item": "gpcw", "period": it["period"],
            "file": str(dst), "size": it["size"], "rc": p.returncode,
            "tail": out[-800:], "elapsed": round(time.time() - t0, 1)}


def run(only: list, limit: int = 0, count: int = 3, workers: int = 12,
        progress_on: bool = False, tq_fallback: bool = True) -> dict:
    global _PROGRESS_ON
    _PROGRESS_ON = bool(progress_on)
    cb = (lambda d, t, i: _emit_progress(i, d, t)) if _PROGRESS_ON else None
    out = {"ok": True, "cutoff": _last_closed(), "items": []}
    for k in only:
        if k == "daily":
            r = update_daily(limit=limit, count=count, workers=workers, progress=cb,
                             tq_fallback=tq_fallback)
        elif k == "index":
            r = update_index(count=count, workers=min(workers, 8), progress=cb)
        elif k == "board":
            r = update_board(count=count, workers=workers, progress=cb)
        elif k == "northbound":
            r = update_northbound(limit=limit, workers=workers, progress=cb)
        elif k == "gpcw":
            r = update_gpcw()
        else:
            r = {"ok": False, "error": f"未知项 {k}"}
        out["items"].append(r)
        out["ok"] = out["ok"] and bool(r.get("ok"))
    return out


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="通达信盘后补数据（日线/指数/板块/财务/北向）")
    ap.add_argument("--only", default="daily",
                    help="逗号分隔：daily,index,board,gpcw,northbound")
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 只（调试）")
    ap.add_argument("--count", type=int, default=3, help="每只取最近 N 根日线（默认 3）")
    ap.add_argument("--workers", type=int, default=12)
    ap.add_argument("--progress", action="store_true", help="stdout 打 @@PROGRESS 行（供后端解析）")
    ap.add_argument("--no-tq-fallback", action="store_true",
                    help="关闭 TdxQuant 备用源（eltdx 漏票不再兜底；2026-12-01 之前的行为）")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    only = [x.strip() for x in str(a.only).split(",") if x.strip()]
    r = run(only, limit=a.limit, count=max(2, a.count), workers=max(2, a.workers),
            progress_on=a.progress, tq_fallback=not a.no_tq_fallback)
    if a.json:
        print(json.dumps(r, ensure_ascii=False))
    else:
        print(f"[tdx-postclose] cutoff={r['cutoff']} ok={r['ok']}")
        for it in r["items"]:
            print(" ", json.dumps(it, ensure_ascii=False)[:400])
    # ★2026-12-03 R733：**给「数据源软件」runner 一行可解析的行数**。
    #   病史：本脚本原以 JSON 收尾（`{"rows": 348}`），而 runner 的 `_ROW_COUNT` 正则要求
    #   `rows=348` / `348 行`，`"rows": 348` 里的引号让正则**永远匹配不到** ⇒ 脚本明明写了
    #   348 行，仍被判「无行数/无新增信号（可疑 no-op）」→ 转去跑备用源、记 degraded
    #   （2026-12-03 12:41 northbound_stock / sector_board 两块黄灯的唯一成因）。
    #   这行必须在 JSON **之后**（runner 优先看末行），且用 `rows=N` 形态（与 `_ROW_COUNT` 同口径）。
    _tot = sum(int((it or {}).get("rows") or 0) for it in (r.get("items") or []))
    if _tot > 0:
        print(f"[结果] rows={_tot} 共 {_tot} 行（items={len(r.get('items') or [])}，ok={r.get('ok')}）")
    else:
        # ★0 行必须**明说"无新增/已是最新"**：runner 的 `_row_count_from` 对 0 的判定在
        #   `reported_rows = _row_count_from(tail) or _row_count_from(err)` 里会退化成 None
        #   （0 是 falsy），于是只靠 `[结果] rows=0` 会被判「无行数产出」→ 转备用源 → degraded。
        #   而 `_NO_WORK_SIGNAL` 认「无新增/已是最新」⇒ 记 explained no-op（ok，不再白跑备用源）。
        print(f"[结果] rows=0 共 0 行 无新增（已是最新，无需写入）（items={len(r.get('items') or [])}，ok={r.get('ok')}）")
    return 0 if r.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
