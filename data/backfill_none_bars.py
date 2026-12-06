# -*- coding: utf-8 -*-
"""data/backfill_none_bars.py — 补 bars.db 的「不复权（adjust='none'）」日线缺口

为什么需要它（2026-09-29 排查结论）
-----------------------------------
`adjust='none'`（不复权）的个股日线来自一次性批量导入（source='quant_data'），到
**2026-09-08 为止**；而每日增量 `data/incremental_daily_astock.py` 只写 `adjust='qfq'`，
且它是「当日快照」式（一次请求 = 当天全市场），**漏掉的交易日无法自愈**。
→ 结果：2026-09-09 起 bars.db 没有个股不复权价，依赖它的下游（平均股价本地口径等）只能算到 09-08。

本脚本按三级优先补缺口（幂等、可断点续跑、绝不覆盖已有 'none' 行）：

  ① **qfq 转存**（默认首选，零网络）：每日增量写入的 qfq 行是**取数当日**的快照，
     而前复权锚定最新日 ⇒ **当日 qfq == 当日原始价**。
     ★已实证：2026-09-01~09-08 与 quant_data 的不复权价逐股一致（784/784）；
       2026-09-09~09-29 与 baostock 不复权（adjustflag=3）逐股一致（781/781 ~ 783/783）。
     转存保留全部字段（含 amount/turn），source 记为 `qfq-asof` 以便追溯。
  ② **腾讯不复权日线历史**（`web.ifzq.gtimg.cn/appstock/app/fqkline/get`，fq 参数留空 = 不复权）：
     实测 0.15s/只、全市场约 14 分钟；与 baostock 不复权 14/14 逐日一致。
     只回 OHLCV + 自算 preclose/pct_chg（该端点不提供 amount/turn），source=`tencent-hist`。
  ③ **baostock**（adjustflag=3，不复权）：兜底（北交所等腾讯无数据的标的）。

用法
----
    python data/backfill_none_bars.py                        # 自动补最近 40 天内所有缺口日
    python data/backfill_none_bars.py --start 2026-09-09 --end 2026-09-29
    python data/backfill_none_bars.py --from qfq --dry-run    # 只看会做什么
    python data/backfill_none_bars.py --only-dates 2026-09-21,2026-09-22
    python data/backfill_none_bars.py --from tdxquant --start ... --end ...   # ★真·不复权（窗口含除权事件时最准）
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import ssl
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

for _k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(_k, None)

from data.cache import DailyCache, CACHE_DIR  # noqa: E402
from data.ro_connect import connect_ro as _connect_ro   # noqa: E402  ★R24：只读连接统一入口（WAL 安全）

CODE_RE = re.compile(r"^\d{6}\.(SH|SZ|BJ)$")
UA = "Mozilla/5.0"
_CTX = ssl.create_default_context()
_CTX.check_hostname = False
_CTX.verify_mode = ssl.CERT_NONE

TX_HIST = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
# 判定某日 'none' 覆盖充分的最小股票数（低于此值视为"完全缺失"）
MIN_COVER = 500
# 欠采样判定：某日股票数 < TOL × 参考样本量（中位数）即视为补过但缺了一批
TOL = 0.97
DEFAULT_LOOKBACK = 40          # 默认回看天数


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


# ★R46：immutable 候选必须过 data/ro_connect.py 守卫（唯一判据来源）；
#   import 失败（脚本目录不在 sys.path 等）时**不做 immutable 尝试**（保守）。
try:
    from data.ro_connect import ro_suffixes as _ro_suffixes
except Exception:                                            # pragma: no cover
    def _ro_suffixes(_db, **_kw):
        return ("?mode=ro", ""), "ro_connect 不可用 ⇒ 不做 immutable 尝试"


def _ro(db: Path) -> sqlite3.Connection:
    uri = Path(db).resolve().as_uri()
    # ★R46：原为硬编码三级回退（绕过 ro_connect 守卫）⇒ 候选改由唯一判据来源给出
    for suffix in _ro_suffixes(db)[0]:
        try:
            con = sqlite3.connect(uri + suffix, uri=True, timeout=30) if suffix else sqlite3.connect(str(db), timeout=30)
            con.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
            return con
        except Exception:
            try:
                con.close()
            except Exception:
                pass
    raise RuntimeError(f"无法只读打开 {db}")


def write_target(cache: DailyCache) -> Path:
    """写库落点（与 data/cache.py 同口径：主库不可写 → 增量库）"""
    if cache.inc_path is None:
        return cache.db_path
    if getattr(cache, "_wprobe_result", None) is None:
        cache._wprobe_result = cache._writable()
    return cache.db_path if cache._wprobe_result else cache.inc_path


def load_codes(sample: int = None) -> list:
    """股票池：stock_basic ＋ bars.db 最近交易日出现过的代码（防新股/清单滞后）"""
    codes = set()
    try:
        con = _ro(CACHE_DIR / "stock_basic.db")
        codes.update(str(r[0]).upper() for r in con.execute("SELECT code FROM stock_basic"))
        con.close()
    except Exception as e:
        log(f"[warn] stock_basic 读取失败: {str(e)[:60]}")
    try:
        con = _ro(CACHE_DIR / "bars.db")
        mx = con.execute("SELECT MAX(date) FROM daily_bar").fetchone()[0]
        codes.update(str(r[0]).upper() for r in con.execute(
            "SELECT DISTINCT code FROM daily_bar WHERE date=?", (mx,)))
        con.close()
    except Exception as e:
        log(f"[warn] bars.db 读取失败: {str(e)[:60]}")
    out = sorted(c for c in codes if CODE_RE.match(c))
    if sample:
        step = max(1, len(out) // sample)
        out = out[::step][:sample]
    return out


def trading_calendar(start: str, end: str) -> list:
    """交易日历：bars.db 已有日期 ∪ valuation.db（baostock）日期 —— 取并集更保险"""
    days = set()
    for db, sql in ((CACHE_DIR / "bars.db",
                     "SELECT DISTINCT date FROM daily_bar WHERE date>=? AND date<=?"),
                    (CACHE_DIR / "valuation.db",
                     "SELECT DISTINCT date FROM valuation_daily WHERE date>=? AND date<=?")):
        if not Path(db).exists():
            continue
        try:
            con = _ro(db)
            days.update(r[0] for r in con.execute(sql, (start, end)))
            con.close()
        except Exception as e:
            log(f"[warn] {db.name} 日历读取失败: {str(e)[:60]}")
    return sorted(days)


def coverage_by_date(dates: list) -> dict:
    """每个交易日 'none' / 'qfq' 的个股覆盖数（合并主库+增量库）"""
    cov = {d: {"none": 0, "qfq": 0} for d in dates}
    paths = [CACHE_DIR / "bars.db"] + sorted(CACHE_DIR.glob("bars_incr*.db"))
    seen = {}
    for p in paths:
        if not Path(p).exists():
            continue
        try:
            con = _ro(p) if p.name == "bars.db" else _connect_ro(str(p), timeout=15)
        except Exception:
            continue
        try:
            for d, adj, n in con.execute(
                    "SELECT date, adjust, COUNT(*) FROM daily_bar "
                    "WHERE adjust IN ('none','qfq') AND close>0 AND date>=? AND date<=? "
                    "GROUP BY date, adjust", (dates[0], dates[-1])):
                seen.setdefault((d, adj), {})[p.name] = n
        except Exception:
            pass
        finally:
            con.close()
    # 合并：取各库最大值（增量库通常更全；取 max 保守）
    merged = {}
    for (d, adj), per in seen.items():
        merged[(d, adj)] = max(per.values())
    for (d, adj), n in merged.items():
        if d in cov:
            cov[d][adj] = n
    return cov


# ══════════════════════════════════════════════════════════════════
# ① qfq → none 转存
# ══════════════════════════════════════════════════════════════════
def copy_qfq_to_none(target: Path, dates: list) -> int:
    """把指定日期的 qfq 行转存为 'none'（当日快照 qfq == 原始价；保留 amount/turn）。
    ★只 INSERT 缺失的 (code,date)，绝不覆盖已有 'none' 行。"""
    con = sqlite3.connect(str(target), timeout=120)
    total = 0
    try:
        for d in dates:
            cur = con.execute(
                "INSERT OR IGNORE INTO daily_bar "
                "(code,date,open,high,low,close,preclose,volume,amount,turn,pct_chg,is_st,adjust,source) "
                "SELECT code,date,open,high,low,close,preclose,volume,amount,turn,pct_chg,is_st,"
                "'none','qfq-asof' FROM daily_bar "
                "WHERE date=? AND adjust='qfq' AND close>0", (d,))
            total += cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
        con.commit()
    finally:
        con.close()
    return total


# ══════════════════════════════════════════════════════════════════
# ② 腾讯不复权日线历史
# ══════════════════════════════════════════════════════════════════
def _tx_symbol(code: str) -> str:
    """任意写法 → 腾讯 symbol（`sh600519` / `sz000001` / `bj920061`）。

    ★2026-10-09 用户报障修复：原实现按 `.` 后缀取市场、**缺后缀时默认 "sh"**
    （`920061` → `sh920061`，腾讯实测无返回）。改走单一事实来源。
    """
    try:
        from data.code_norm import to_tencent as _to_tencent
        sym = _to_tencent(code)
        if sym:
            return sym
    except Exception:
        pass
    c, _, mkt = code.partition(".")
    return {"SH": "sh", "SZ": "sz", "BJ": "bj"}.get(mkt.upper(), "sh") + c


def tx_unadjusted(code: str, start: str, end: str, retries: int = 2):
    """腾讯不复权日线 → [[date, open, close, high, low, volume(手/股)], ...]；失败/无数据 → None"""
    sym = _tx_symbol(code)
    url = f"{TX_HIST}?param={sym},day,{start},{end},640,"
    for _ in range(retries + 1):
        try:
            req = urllib.request.Request(url)
            req.add_header("User-Agent", UA)
            raw = urllib.request.urlopen(req, timeout=20, context=_CTX).read()
            node = json.loads(raw).get("data", {}).get(sym) or {}
            for k in ("day", "qfqday", "hfqday"):
                v = node.get(k)
                if isinstance(v, list) and v:
                    return v
            return None
        except Exception:
            time.sleep(0.8)
    return None


def build_rows_tencent(code: str, start: str, end: str, prev_close: float = None) -> list:
    """腾讯不复权日线 → bars.db 标准行（amount/turn 留空——该端点不提供）"""
    rows = tx_unadjusted(code, start, end)
    if not rows:
        return []
    c6 = code.split(".")[0]
    vmul = 1.0 if c6.startswith(("688", "689")) else 100.0     # ★科创板腾讯已是股，其余为手
    out, last = [], prev_close
    for r in rows:
        if len(r) < 6:
            continue
        try:
            d = str(r[0])[:10]
            o, c, h, l, v = float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5])
        except (TypeError, ValueError):
            continue
        if not (start <= d <= end) or not (c > 0):
            continue
        pc = last
        pct = ((c / pc - 1.0) * 100.0) if (pc and pc > 0) else None
        out.append({"code": code, "date": d, "open": o, "high": h, "low": l, "close": c,
                    "preclose": pc, "volume": v * vmul, "amount": None,
                    "turn": None, "pct_chg": pct, "is_st": 0})
        last = c
    return out


# ══════════════════════════════════════════════════════════════════
# ③ baostock 兜底
# ══════════════════════════════════════════════════════════════════
def fetch_baostock(codes: list, start: str, end: str) -> list:
    """baostock adjustflag=3（不复权）批量取（单连接，串行）"""
    try:
        import baostock as bs
    except Exception as e:
        log(f"[warn] baostock 不可用: {str(e)[:60]}")
        return []
    lg = bs.login()
    if lg.error_code != "0":
        log(f"[warn] baostock 登录失败: {lg.error_msg}")
        return []
    out = []
    try:
        for i, code in enumerate(codes, 1):
            c6, _, mkt = code.partition(".")
            pref = {"SH": "sh.", "SZ": "sz.", "BJ": "bj."}.get(mkt.upper(), "sh.")
            try:
                rs = bs.query_history_k_data_plus(
                    pref + c6, "date,open,high,low,close,volume,amount,turn,pctChg",
                    start_date=start, end_date=end, frequency="d", adjustflag="3")
                last = None
                while rs.error_code == "0" and rs.next():
                    r = rs.get_row_data()
                    try:
                        c = float(r[4])
                    except (TypeError, ValueError):
                        continue
                    if c <= 0:
                        continue
                    def _n(x):
                        try:
                            return float(x)
                        except (TypeError, ValueError):
                            return None
                    out.append({"code": code, "date": r[0], "open": _n(r[1]), "high": _n(r[2]),
                                "low": _n(r[3]), "close": c, "preclose": last,
                                "volume": _n(r[5]), "amount": _n(r[6]), "turn": _n(r[7]),
                                "pct_chg": _n(r[8]), "is_st": 0})
                    last = c
            except Exception:
                continue
            if i % 500 == 0:
                log(f"    baostock {i}/{len(codes)}")
    finally:
        bs.logout()
    return out


# ══════════════════════════════════════════════════════════════════
# ④ 新浪（akshare stock_zh_a_daily，adjust='' = 不复权）兜底 —— 唯一能供北交所的源
# ══════════════════════════════════════════════════════════════════
def fetch_sina_pairs(pairs: dict, only_dates: set, deadline: float | None = None) -> list:
    """pairs: {code: [date, ...]} → 标准行。腾讯不供北交所、baostock 也不支持北交所，
    而新浪支持（实测 920982.BJ 可回 09-21~09-24 不复权 close/volume/turn）。

    ★2026-12-03 R730：`deadline`（`time.time()` 纪元）到点即**停止取数并返回已取到的行**——
    残余补齐是逐只串行的（新浪节流），最坏 5,900 只 × 2s ≈ 3 小时，正是日链 `超时 >4800s` 的来源。
    """
    from data.fetcher_akshare import fetch_daily
    out = []
    codes = sorted(pairs)
    t0 = time.time()
    for i, code in enumerate(codes, 1):
        if deadline is not None and time.time() >= deadline:
            log(f"    [预算] 到达 --max-seconds ⇒ 新浪残余补齐停在第 {i}/{len(codes)} 只"
                f"（已取 {len(out)} 行；下轮从未补齐的 code 继续）")
            break
        ds = sorted(pairs[code])
        if not ds:
            continue
        lo, hi = ds[0], ds[-1]
        # 起点前推 15 天，便于自算 preclose/pct_chg
        ext = (datetime.strptime(lo, "%Y-%m-%d") - timedelta(days=15)).strftime("%Y-%m-%d")
        try:
            df = fetch_daily(code, ext, hi, adjust="", retries=1)
        except Exception:
            continue
        if df is None or df.empty:
            continue
        want = set(ds)
        prev = None
        for _, r in df.iterrows():
            d = str(r["date"])[:10]
            cl = float(r["close"])
            if d in want:
                out.append({"code": code, "date": d, "open": float(r["open"]),
                            "high": float(r["high"]), "low": float(r["low"]), "close": cl,
                            "preclose": prev, "volume": float(r["volume"]),
                            "amount": float(r["amount"]), "turn": float(r["turn"]),
                            "pct_chg": (((cl / prev - 1) * 100) if prev else None), "is_st": 0})
            prev = cl
        if i % 100 == 0 or i == len(codes):
            log(f"    新浪 {i}/{len(codes)} 只 · 行 {len(out)} · {time.time()-t0:.0f}s")
    return out


# ══════════════════════════════════════════════════════════════════
# ⑤ TdxQuant（通达信官方 tqcenter·客户端模式，免 token）—— ★2026-12-01 新增
#    为什么加它：`copy_qfq_to_none` 的前提是「取数当日 qfq == 原始价」，但**只有当日**成立；
#    窗口里若有除权事件，事后 qfq 已被重锚（R391/R393），转存出的 none 会带一个因子偏差。
#    实测 2026-10-08~11-06 窗口：TQ raw 与 qfq 在 200 只样本里 4,289 相同 / 66 不同
#    （300121.SZ 10-08 raw 9.62 vs qfq 9.583 = 0.38% 偏差）⇒ 补 none **必须取真·不复权价**。
#    TQ 一次批量 5,500 只 × 80 根 ≈ 30s，覆盖 99.7%（02 只停牌/退市无 bar），比 eltdx 逐只快 5 倍。
# ══════════════════════════════════════════════════════════════════
def fetch_tdxquant(codes: list, want_dates: list) -> list:
    """TdxQuant 批量取真·不复权日线 → 标准行（不含已存在于库内的个股行）。

    · n 根按「今天 ↔ 窗口最早日」的自然日跨度换算（TQ 的 count 是"最近 N 根"，不是日期区间）；
    · preclose 用**库内前一日收盘**做起点（窗口首日 09-30 仍在库），窗口内逐日链式推进；
    · volume 已是**股**、amount **万元→元**（适配层换算），与 daily_bar 同口径；
    · turn 留 NULL（TQ K 线不带换手）；is_st 由 stock_basic 名称判（拿不到 → NULL）。
    """
    try:
        from data import tdxquant_source as tq   # noqa: PLC0415
    except Exception as e:                        # noqa: BLE001
        log(f"[warn] TdxQuant 导入失败: {str(e)[:80]}")
        return []
    try:
        if not tq.available():
            log(f"[warn] TdxQuant 不可用: {tq.state().get('why', '')}")
            return []
    except Exception as e:                        # noqa: BLE001
        log(f"[warn] TdxQuant 探活异常: {str(e)[:80]}")
        return []
    codes = [c for c in codes if tq.is_stock_code(c)]
    want = sorted(set(want_dates))
    if not codes or not want:
        return []
    span = (datetime.now() - datetime.strptime(want[0], "%Y-%m-%d")).days
    n_bars = max(60, span + 15)
    log(f"⑤ TdxQuant：{len(codes)} 只 × n={n_bars} 根（窗口 {want[0]}~{want[-1]}）")
    t0 = time.time()
    df = tq.daily_bars(codes, n=n_bars, adjust="none")
    if df is None or df.empty:
        log("[warn] TdxQuant 未返回数据")
        return []
    log(f"    取数完成：{len(df)} 行 / {df['code'].nunique()} 只 · {time.time()-t0:.1f}s")

    # 名称（判 ST）与「窗口前一日收盘」（算首日 preclose）+ 库内已有个股行（不覆盖）
    names, base_prev, have = {}, {}, set()
    try:
        con = _ro(CACHE_DIR / "stock_basic.db")
        try:
            names = {str(c).upper(): str(n or "") for c, n in con.execute("SELECT code,name FROM stock_basic")}
        finally:
            con.close()
    except Exception:
        pass
    try:
        con = _ro(CACHE_DIR / "bars.db")
        try:
            q = ("SELECT code, close FROM daily_bar WHERE adjust='none' AND date=("
                 "SELECT MAX(date) FROM daily_bar WHERE adjust='none' AND date<?)", )
            for code, close in con.execute(q[0], (want[0],)):
                if close and float(close) > 0:
                    base_prev[str(code).upper()] = float(close)
            for code, in con.execute(
                    "SELECT code FROM daily_bar WHERE adjust='none' AND close>0 AND date IN (%s)"
                    % ",".join("?" * len(want)), want):
                have.add(str(code).upper())
        finally:
            con.close()
    except Exception as e:                        # noqa: BLE001
        log(f"    [warn] 读库内前收/已有行失败（preclose 可能为空）：{str(e)[:70]}")

    out = []
    for code, g in df.groupby("code", sort=False):
        cu = str(code).upper()
        if not CODE_RE.match(cu):
            continue
        g = g.sort_values("date")
        nm = names.get(cu)
        st = None if nm is None else (1 if ("ST" in nm.upper() or "退" in nm) else 0)
        prev = base_prev.get(cu)
        for r in g.itertuples(index=False):
            d = str(r.date)
            if d in want and cu not in have and float(r.close or 0) > 0:
                cl = float(r.close)
                pct = ((cl / prev - 1.0) * 100.0) if prev else None
                out.append({"code": cu, "date": d, "open": r.open, "high": r.high,
                            "low": r.low, "close": cl, "preclose": prev,
                            "volume": r.volume, "amount": r.amount,
                            "turn": None, "pct_chg": pct, "is_st": st})
            if r.close and float(r.close) > 0:
                prev = float(r.close)
    log(f"    → 待写 {len(out)} 行（跳过库内已有个股行 {len(have)} 只）")
    return out


# ══════════════════════════════════════════════════════════════════
# ⑥ 东方财富 push2his（kline, fqt=0）—— ★2026-12-01 新增
#    东财 kline 是实测最稳的东财端点（0.2~3s/只，含 OHLCV+amount+turn），且能取**真·不复权**；
#    ⚠ 口径：volume = **手** → ×100 成股；amount = 元；turn = %（第 11 列）。
#    ⚠ 必须强制 IPv4（东财 IPv6 边缘黑洞），由 data/eastmoney_source.py 内部处理。
# ══════════════════════════════════════════════════════════════════
def fetch_eastmoney(codes: list, want_dates: list) -> list:
    try:
        from data import eastmoney_source as em   # noqa: PLC0415
    except Exception as e:                        # noqa: BLE001
        log(f"[warn] eastmoney_source 导入失败: {str(e)[:80]}")
        return []
    if not em.available("kline"):
        log("[warn] 东财 kline 端点不可用")
        return []
    want = sorted(set(want_dates))
    codes = [c for c in codes if em.is_stock_code(c)]
    if not codes or not want:
        return []
    span = (datetime.now() - datetime.strptime(want[0], "%Y-%m-%d")).days
    n_bars = max(60, span + 15)
    out, t0 = [], time.time()
    for i, code in enumerate(codes, 1):
        df = em.kline(code, count=n_bars, adjust="none")
        if df is None or df.empty:
            continue
        prev = None
        for r in df.itertuples(index=False):
            d = str(r.date)
            if d in want and float(r.close or 0) > 0:
                cl = float(r.close)
                out.append({"code": code, "date": d, "open": r.open, "high": r.high,
                            "low": r.low, "close": cl, "preclose": prev,
                            "volume": float(r.volume) * 100.0, "amount": r.amount,
                            "turn": r.turn,
                            "pct_chg": (((cl / prev - 1) * 100) if prev else None), "is_st": None})
            if r.close and float(r.close) > 0:
                prev = float(r.close)
        if i % 100 == 0:
            log(f"    东财 {i}/{len(codes)} 只 · 行 {len(out)} · {time.time()-t0:.0f}s")
    return out


# ══════════════════════════════════════════════════════════════════
# ⑦ 东财掘金终端 GM3（本地数据服务）—— ★2026-12-01 新增
#    一次 worker 调用批量取数（实测 300 只 ≈0.5s，全市场 ≈10s）；volume=股、amount=元、
#    自带 pre_close；历史首取走后本地缓存（秒回）。
# ══════════════════════════════════════════════════════════════════
def fetch_gm(codes: list, want_dates: list) -> list:
    try:
        from data import gm_source as gm   # noqa: PLC0415
    except Exception as e:                 # noqa: BLE001
        log(f"[warn] gm_source 导入失败: {str(e)[:80]}")
        return []
    if not gm.available():
        log("[warn] GM3 不可用")
        return []
    want = sorted(set(want_dates))
    codes = [c for c in codes if gm.is_stock_code(c)]
    if not codes or not want:
        return []
    df = gm.history(codes, want[0], want[-1],
                    fields="bob,open,high,low,close,volume,amount,pre_close")
    if df is None or df.empty:
        return []
    want_set = set(want)
    out = []
    for code, g in df.groupby("symbol", sort=False):
        prev = None
        for r in g.sort_values("date").itertuples(index=False):
            d = str(r.date)
            cl = float(r.close or 0)
            if d in want_set and cl > 0:
                pre = prev
                if pre is None:
                    try:
                        pre = float(r.pre_close)
                    except (TypeError, ValueError):
                        pre = None
                out.append({"code": code, "date": d, "open": r.open, "high": r.high,
                            "low": r.low, "close": cl, "preclose": pre,
                            "volume": float(r.volume), "amount": r.amount, "turn": None,
                            "pct_chg": (((cl / pre - 1) * 100) if pre else None), "is_st": None})
            if cl > 0:
                prev = cl
    return out


# ══════════════════════════════════════════════════════════════════
# 写库 + meta
# ══════════════════════════════════════════════════════════════════
def write_rows(cache: DailyCache, rows: list, source: str) -> int:
    if not rows:
        return 0
    df = pd.DataFrame(rows)
    n = cache.put_daily_batch(df, adjust="none", source=source)
    _refresh_none_meta(cache, sorted({r["code"] for r in rows}))
    return n


def _refresh_none_meta(cache: DailyCache, codes: list) -> None:
    """维护 bar_meta 的 'none' 行（put_daily_batch 不写 meta）"""
    target = write_target(cache)
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    con = sqlite3.connect(str(target), timeout=60)
    try:
        for c in codes:
            row = con.execute(
                "SELECT MIN(date), MAX(date), COUNT(*) FROM daily_bar WHERE code=? AND adjust='none'",
                (c,)).fetchone()
            if not row or not row[0]:
                continue
            con.execute(
                "INSERT OR REPLACE INTO bar_meta (code,adjust,start_date,end_date,rows,updated_at) "
                "VALUES (?,'none',?,?,?,?)", (c, row[0], row[1], row[2], ts))
        con.commit()
    finally:
        con.close()


def resolve_gaps(start: str, end: str, only_dates: list) -> tuple:
    """返回 (完全缺失日, 有 qfq 可转存的日期, 需联网取数的日期, 欠采样日, 参考样本量, 参考日)

    ★两级判定：
      · 完全缺失：该日 none 行 < MIN_COVER（500）——从来没补过
      · 欠采样：该日 none 行 ≥ MIN_COVER 但 < TOL × 参考样本量——补过但缺了一批
        （实测：腾讯不供北交所 ⇒ 4 个联网日只有 5220 只，比满覆盖日少 343 只北交所）
    参考样本量＝窗口内有数据日期的 none 行数中位数；参考日＝最新一个达到该水平的交易日
    （残余补齐要以它为基准算"缺了哪些个股"，不能拿欠采样日自己当基准，否则永远算不出缺口）。

    ★纯只读：不构造 DailyCache（它一上来就按读写方式打开 bars.db，
      在写保护/受限环境下会直接抛错），保证 --dry-run 与缺口体检随时可跑。
    """
    dates = only_dates or trading_calendar(start, end)
    cov = coverage_by_date(dates)
    counts = [cov[d]["none"] for d in dates]
    have = sorted(c for c in counts if c >= MIN_COVER)
    ref = have[len(have) // 2] if have else 0
    gaps = [d for d in dates if cov[d]["none"] < MIN_COVER]
    thin = [d for d in dates if MIN_COVER <= cov[d]["none"] < TOL * ref] if ref else []
    from_qfq = [d for d in gaps if cov[d]["qfq"] >= MIN_COVER]
    need_fetch = [d for d in gaps if d not in from_qfq]
    ok_days = [d for d in dates if ref and cov[d]["none"] >= TOL * ref]
    ref_date = ok_days[-1] if ok_days else None
    return gaps, from_qfq, need_fetch, thin, ref, ref_date


def codes_by_date(dates: list) -> dict:
    """{date: set(code)}（调整后为 'none' 且 close>0 的个股）"""
    out = {d: set() for d in dates}
    for p in [CACHE_DIR / "bars.db"] + sorted(CACHE_DIR.glob("bars_incr*.db")):
        if not Path(p).exists():
            continue
        try:
            con = _ro(p) if p.name == "bars.db" else _connect_ro(str(p), timeout=15)
        except Exception:
            continue
        try:
            for d, code in con.execute(
                    "SELECT date, code FROM daily_bar WHERE adjust='none' AND close>0 AND date IN (%s)"
                    % ",".join("?" * len(dates)), dates):
                cu = str(code).upper()
                if CODE_RE.match(cu):
                    out.setdefault(d, set()).add(cu)
        except Exception:
            pass
        finally:
            con.close()
    return out


def residual_pairs(dates: list, got: dict, ref_codes: set) -> dict:
    """相对「满覆盖参考日」的个股集合，欠采样日缺了哪些 → {code: [dates]}"""
    pairs = {}
    for d in dates:
        for c in ref_codes - got.get(d, set()):
            pairs.setdefault(c, []).append(d)
    return pairs


def _closed_end(end: str, now=None, force: bool = False) -> str:
    """★2026-11-30：未收盘前**不得**把今日实时快照写成日线 close。

    · end 早于今天 ⇒ 原样返回；
    · end >= 今天 且 现在 < 15:05 ⇒ 返回「昨天」（仅工作日；节假日多跑一天无副作用，缺数据自然跳过）；
    · force=True 才允许写今天（--force-intraday，仅供显式补录已收盘数据）。
    """
    now = now or datetime.now()
    today = now.strftime("%Y-%m-%d")
    if str(end) < today:
        return str(end)
    if force:
        return str(end)
    if (now.hour, now.minute) < (15, 5):
        return (now - timedelta(days=1)).strftime("%Y-%m-%d")
    return str(end)


def main() -> int:
    ap = argparse.ArgumentParser(description="补 bars.db 的不复权(none)日线缺口")
    ap.add_argument("--start", default=None, help="起 YYYY-MM-DD（缺省＝今 -40 天）")
    ap.add_argument("--end", default=None, help="止 YYYY-MM-DD（缺省＝今天）")
    ap.add_argument("--only-dates", default=None, help="只处理这些日期（逗号分隔）")
    ap.add_argument("--from", dest="src", default="auto",
                    choices=["auto", "qfq", "tencent", "baostock", "tdxquant", "eastmoney", "gm"],
                    help="数据来源：auto＝先 qfq 转存、再腾讯、再 baostock、最后新浪（补北交所）；"
                         "tdxquant＝TdxQuant 客户端批量取**真·不复权**；"
                         "eastmoney＝东财 push2his kline（fqt=0，逐只 0.2~3s，含 amount/turn）；"
                         "gm＝东财掘金终端 GM3（本地服务，批量 ≈10s 全市场，含 pre_close）")
    ap.add_argument("--workers", type=int, default=4, help="腾讯并发（默认 4）")
    ap.add_argument("--sample", type=int, default=None, help="只取 N 只（调试）")
    ap.add_argument("--limit-dates", type=int, default=None, help="只处理前 N 个缺口日")
    # ★2026-12-03 R730：**单轮预算**。用尽即自报 rc=6「部分完成、下轮继续」（本仓跨脚本约定，
    #   daily_pipeline 的 partial_exit / deck 的「部分完成」档都认 6）。为什么要它：40 天窗口 ×
    #   全市场逐只取数最坏可跑数小时，硬超时会让整条日链陪等（2026-12-03 实测白等 74 分钟）。
    ap.add_argument("--max-seconds", type=int, default=0,
                    help="本轮总预算秒数（0=不限）；用尽即 rc=6 部分完成，下轮从未补齐处继续")
    ap.add_argument("--no-thin", action="store_true", help="只补完全缺失日，不做欠采样补齐")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force-intraday", action="store_true",
                    help="允许写今日（默认 15:05 前拒绝，防实时快照被当成收盘价）")
    args = ap.parse_args()

    _t_start = time.time()
    _deadline = (time.time() + float(args.max_seconds)) if args.max_seconds and args.max_seconds > 0 else None

    def _budget_hit() -> bool:
        """本轮预算是否用尽（用尽 ⇒ 后续阶段不再起新的取数，落盘已取到的部分并 rc=6）。"""
        return _deadline is not None and time.time() >= _deadline

    _raw_end = args.end or datetime.now().strftime("%Y-%m-%d")
    end = _closed_end(_raw_end, force=args.force_intraday)
    if end != _raw_end:
        log(f"未到收盘（{datetime.now():%H:%M} < 15:05）⇒ 止日 {_raw_end} 收紧为 {end}（--force-intraday 可覆盖）")
    start = args.start or (datetime.strptime(end, "%Y-%m-%d") - timedelta(days=DEFAULT_LOOKBACK)).strftime("%Y-%m-%d")
    only = [d.strip() for d in args.only_dates.split(",")] if args.only_dates else []

    cache = None
    log(f"缺口扫描 {start} ~ {end}")

    gaps, from_qfq, need_fetch, thin, ref, ref_date = resolve_gaps(start, end, only)
    if args.src == "tdxquant":
        # ★TQ 取的是**真·不复权**价，不依赖 qfq 转存 ⇒ 所有完全缺失日都要联网取
        #   （不能用 resolve_gaps 的 "有 qfq 就可转存" 分类，否则会把窗口塞给 copy_qfq_to_none）
        from_qfq = []
        need_fetch = list(gaps)
    if args.src == "eastmoney":
        # 东财 kline 同样是真·不复权 ⇒ 全部缺口日都走联网取数
        from_qfq = []
        need_fetch = list(gaps)
    if args.src == "gm":
        # GM3 本地服务，batch 一次取全部缺口日
        from_qfq = []
        need_fetch = list(gaps)
    if args.no_thin:
        thin = []
    log(f"交易日 {len(only or trading_calendar(start, end))} 个｜参考样本量(中位) {ref}｜"
        f"完全缺失 {len(gaps)} 日｜欠采样 {len(thin)} 日")
    if gaps:
        log(f"  完全缺失日: {', '.join(gaps)}")
        log(f"    其中有 qfq 可转存: {len(from_qfq)} 个 {from_qfq}")
        log(f"    需联网取数:       {len(need_fetch)} 个 {need_fetch}")
    if thin:
        log(f"  欠采样日: {', '.join(thin)}（已有数据但少于 {TOL:.0%}×参考样本量，将只补缺失的个股）")
    if not gaps and not thin:
        log("无缺口，结束")
        return 0
    if args.limit_dates:
        gaps = gaps[:args.limit_dates]
        from_qfq = [d for d in from_qfq if d in gaps]
        need_fetch = [d for d in need_fetch if d in gaps]
        thin = thin[:args.limit_dates]
        log(f"  --limit-dates={args.limit_dates} → 本次处理 缺失 {gaps}｜欠采样 {thin}")
    if args.dry_run:
        log("dry-run：未写库")
        return 0

    # ★进入写库路径才构造 DailyCache（它会以读写方式打开 bars.db；只读体检不触发）
    cache = DailyCache()
    target = write_target(cache)
    log(f"写库落点 = {target.name}")

    written = 0
    # ① qfq 转存
    if args.src in ("auto", "qfq") and from_qfq:
        if _budget_hit():
            log("  [预算] --max-seconds 已用尽（在 qfq 转存前）⇒ 本轮回 rc=6 部分完成，下轮继续")
            return 6
        n = copy_qfq_to_none(target, from_qfq)
        log(f"① qfq→none 转存 {len(from_qfq)} 个交易日 → 新增 {n} 行")
        written += n
        # 转存后维护 meta
        con = _ro(target)
        cs = [r[0] for r in con.execute(
            "SELECT DISTINCT code FROM daily_bar WHERE adjust='none' AND date IN (%s)"
            % ",".join("?" * len(from_qfq)), from_qfq)]
        con.close()
        _refresh_none_meta(cache, cs)

    # ⑤ TdxQuant（真·不复权，一次批量；★2026-12-01 新增）
    if args.src == "tdxquant" and need_fetch:
        codes = load_codes(args.sample)
        rows = fetch_tdxquant(codes, need_fetch)
        if rows:
            n = write_rows(cache, rows, "tdxquant")
            log(f"⑤ TdxQuant 写库 {n} 行")
            written += n
        else:
            log("[warn] TdxQuant 未产生可写行（客户端未开/缓存无该窗口）")

    # ⑥ 东方财富（逐只 kline，真·不复权；★2026-12-01 新增）
    if args.src == "eastmoney" and need_fetch:
        codes = load_codes(args.sample)
        rows = fetch_eastmoney(codes, need_fetch)
        if rows:
            n = write_rows(cache, rows, "eastmoney")
            log(f"⑥ 东财写库 {n} 行")
            written += n
        else:
            log("[warn] 东财未产生可写行（端点限流/无该窗口数据）")

    # ⑦ 东财掘金终端 GM3（批量真·不复权；★2026-12-01 新增）
    if args.src == "gm" and need_fetch:
        codes = load_codes(args.sample)
        rows = fetch_gm(codes, need_fetch)
        if rows:
            n = write_rows(cache, rows, "gm")
            log(f"⑦ GM3 写库 {n} 行")
            written += n
        else:
            log("[warn] GM3 未产生可写行（终端未开/无该窗口数据）")

    # ② 腾讯不复权历史
    if args.src in ("auto", "tencent") and need_fetch:
        if _budget_hit():
            log("  [预算] --max-seconds 已用尽（在腾讯取数前）⇒ rc=6 部分完成（已写 %d 行），下轮继续" % written)
            return 6
        codes = load_codes(args.sample)
        log(f"② 腾讯不复权日线：{len(codes)} 只 × {len(need_fetch)} 天，workers={args.workers}")
        # 取数范围向前多要 15 天，用于算 preclose/pct_chg；只写目标缺口日
        ext_start = (datetime.strptime(min(need_fetch), "%Y-%m-%d") - timedelta(days=20)).strftime("%Y-%m-%d")
        want = set(need_fetch)
        t0 = time.time()
        all_rows = []
        done = {"n": 0, "hit": 0}

        def _one(code):
            if _budget_hit():
                return []          # 预算用尽 ⇒ 逐个任务快速空转，不再发新请求
            rs = build_rows_tencent(code, ext_start, max(need_fetch))
            return [r for r in rs if r["date"] in want]

        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
            for rs in ex.map(_one, codes):
                done["n"] += 1
                if rs:
                    done["hit"] += 1
                    all_rows.extend(rs)
                if done["n"] % 1000 == 0:
                    log(f"    {done['n']}/{len(codes)} 只 · 命中 {done['hit']} · 行 {len(all_rows)} · {time.time()-t0:.0f}s")
        log(f"    取数完成：{done['n']} 只，{done['hit']} 只有数据，累计 {len(all_rows)} 行，{time.time()-t0:.0f}s")
        _budget_stop = _budget_hit()

        # 北交所等腾讯取不到的标的 → baostock 兜底
        got_codes = {r["code"] for r in all_rows}
        miss = [c for c in codes if c not in got_codes]
        if miss and not _budget_stop:
            log(f"③ 腾讯无数据 {len(miss)} 只 → baostock 兜底（不复权）")
            bs_rows = fetch_baostock(miss, min(need_fetch), max(need_fetch))
            bs_rows = [r for r in bs_rows if r["date"] in want]
            log(f"    baostock 回 {len(bs_rows)} 行")
            if bs_rows:
                n = write_rows(cache, bs_rows, "baostock")
                log(f"    baostock 写库 {n} 行")
                written += n
                got_codes |= {r["code"] for r in bs_rows}

        if all_rows:
            n = write_rows(cache, all_rows, "tencent-hist")
            log(f"    腾讯不复权写库 {n} 行")
            written += n
        if _budget_stop:
            log("  [预算] --max-seconds 用尽（腾讯取数收尾）⇒ rc=6 部分完成，下轮继续")
            return 6

    # ④ 残余补齐（新浪）：对「完全缺失日 + 欠采样日」找出相对最完整日缺失的个股再取一次。
    #   必要性：腾讯不供北交所、baostock 不支持北交所 ⇒ 2026-09-21/22/23/28 只有 5220 只
    #   （比满覆盖日少 343 只北交所）；新浪是唯一能供北交所不复权的源。
    resid_dates = sorted(set(gaps) | set(thin))
    if args.src in ("auto", "baostock") and resid_dates:
        if _budget_hit():
            log("  [预算] --max-seconds 用尽（在残余补齐前）⇒ rc=6 部分完成（已写 %d 行），下轮继续" % written)
            return 6
        got = codes_by_date(resid_dates)
        ref_codes = codes_by_date([ref_date])[ref_date] if ref_date else set()
        if not ref_codes:                    # 窗口内没有满覆盖日 → 退化用目标日并集里最大的
            ref_codes = max(got.values(), key=len) if got else set()
            log(f"  [warn] 窗口内无满覆盖参考日，退化用 {ref_date or '目标日最大集合'}（{len(ref_codes)} 只）为基准")
        pairs = residual_pairs(resid_dates, got, ref_codes)
        log(f"④ 残余补齐：基准日 {ref_date}（{len(ref_codes)} 只）｜{len(resid_dates)} 个交易日共缺 "
            f"{sum(len(v) for v in pairs.values())} 个(code,date)，涉及 {len(pairs)} 只 → 新浪（不复权）")
        if pairs:
            rows4 = fetch_sina_pairs(pairs, set(resid_dates), deadline=_deadline)
            if rows4:
                n = write_rows(cache, rows4, "akshare")
                log(f"    新浪写库 {n} 行")
                written += n
            else:
                log("    新浪未取到数据（该批标的多为已退市/无行情）")
            if _budget_hit():
                log("  [预算] --max-seconds 用尽（残余补齐未跑完）⇒ rc=6 部分完成，下轮继续")
                return 6

    log(f"完成：本次新增/覆盖 'none' 行 {written}")
    # 复核
    g2, _, _, t2, _, _ = resolve_gaps(start, end, only or sorted(set(gaps) | set(thin)) or None)
    log(f"复核：完全缺失 {len(g2)} 日 {g2}｜欠采样 {len(t2)} 日 {t2}")
    return 0 if (not g2 and not t2) else 1


if __name__ == "__main__":
    sys.exit(main())
