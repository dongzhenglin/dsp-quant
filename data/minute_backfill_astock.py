# -*- coding: utf-8 -*-
"""data/minute_backfill_astock.py — 分钟行情独立回填（★2026-09-15 新增）

════════════════════════════════════════════════════════════════════════
背景（为什么需要这个模块）
════════════════════════════════════════════════════════════════════════
决策链 13 环节里有 5 个环节长期「滞后」于最新交易日，根因**同一个**：
供应商分钟数据（1m_price_zip / 5m_price_zip / incr_parquet）不保证每日交付，
一旦当日未交付，依赖它的环节当日全部停更：

    分钟原始数据缺口
        ├─ 分钟因子产物（kline5m / intraday_v2）→ 决策链「分钟数据」滞后
        └─ 竞价强度信号（auction_strength）    → 决策链「竞价信号」滞后

本模块用**独立数据源**把缺口当天补齐，并落盘到消费者直接读取的回填库，
使上述环节在供应商缺席时仍能当日闭环（自愈，不需要人工干预）。

════════════════════════════════════════════════════════════════════════
数据源（逐级降级，全部零 key；来源写进每行 source 列，可追溯）
════════════════════════════════════════════════════════════════════════
  1) mootdx（通达信 TCP）— a-stock-data §1.1 主源
     实测结论（2026-09-15 本机）：8 台服务器 TCP 可连，但 get_security_bars
     对**全部**周期（日/1m/5m/15m）均返回 0 根 → 本机不可用。
     仍保留为**首选尝试**：换网络/换机器/TDX 恢复后自动生效，无需改代码。
     只做 1 次快速验活（失败即永久跳过本轮，不拖慢整链）。
  2) 腾讯分钟K线 ifzq.gtimg.cn/appstock/app/kline/mkline — a-stock-data 备用源速查
     「K线(分钟)：主源 mootdx → 独立备胎 腾讯（mootdx 一挂时唯一的 5 分钟源）」。
     本机实测主力源：1m 320 根（覆盖最新 1 个完整交易日）、5m 320 根（约 6 个交易日）。
     ★边界（2026-09-15 实测）：mkline **不支持北交所**（bj920982/bj430047 各前缀均 0 根），
       故沪深走腾讯、北交所走新浪。
  3) 新浪 1 分钟（quotes.sina.cn getKLineData，**直连 HTTP，不用 akshare**）
     — 第三备胎 + **北交所唯一可用源**（腾讯 mkline 无北交所）；
     实测 0.3~1.8s/只、volume 单位＝股、时间戳 09:31 起（与供应商首根同口径）。
     ★不用 akshare：其内部 requests 无显式 timeout，本机实测曾整链卡死 >4.5 分钟
       （a-stock-data V3.0 已「彻底移除 akshare 依赖」，原因同此）。
     北交所 5m 源各站均无 → 由本模块用 1m **聚合**（OHLCV 可精确聚合，非估算）。

════════════════════════════════════════════════════════════════════════
口径对齐（写盘前逐根校验过，铁律：跨源必须先对口径再用）
════════════════════════════════════════════════════════════════════════
供应商 zip 与腾讯 mkline 在**同一根 bar 上完全等价**（2026-09-15 实测）：

  5m：供应商 20260914 与腾讯同为 48 根、标签同为 09:35..15:00、
      close 完全一致、重叠窗口量比 = 1.0000
  1m：供应商 20260914 末 79 根与腾讯逐根一致（close 相同、量比 1.0000）、
      标签同为 bar **结束时刻**（09:31 = 09:30~09:31 成交）

两处差异 → 本模块显式归一（不归一就会污染 rolling 口径）：
  ① 腾讯量单位 = **手**，供应商 = **股** → ×100（与日线量 1:1 对齐）
  ② 腾讯 1m 多一根 **09:30 集合竞价根**（241 根/日），供应商无（240 根，首根 09:31）
     → **丢弃 09:30 根**，使回填日与历史各日首根口径一致。
     （auction_strength 取「当日最早一根」为开盘量基准 v30，若混入 09:30
       会让 v30 在回填日与历史日语义不同 → v30_ratio 失真。）

════════════════════════════════════════════════════════════════════════
输出（消费者直接 glob 读取，无需改数据通道）
════════════════════════════════════════════════════════════════════════
  data/minute/backfill/1m/{YYYYMMDD}.parquet   列 = 供应商同构
  data/minute/backfill/5m/{YYYYMMDD}.parquet   code, trade_time, open, high,
                                               low, close, volume, amount, source
  data/minute/backfill/manifest.json           回填台账（来源/只数/根数/时间）

★能力边界（诚实声明，不假装是全历史回填）：
  · 腾讯 m1 仅 320 根 ≈ 最新 1 个完整交易日 → **1m 只能补最近 1 个交易日**
  · 腾讯 m5 仅 320 根 ≈ 约 6 个交易日      → 5m 可补最近数日
  · 不覆盖分时逐笔，不是 Level-2；主源已交付的日子不会被本模块覆盖

用法：
  python data/minute_backfill_astock.py                 # 自动补最近缺口（日链调用）
  python data/minute_backfill_astock.py --status        # 只看台账与缺口
  python data/minute_backfill_astock.py --dry-run       # 只探测不写盘
  python data/minute_backfill_astock.py --days 3        # 最多回看 3 个交易日
  python data/minute_backfill_astock.py --limit 50      # 只补 50 只（调试）
  python data/minute_backfill_astock.py --selftest      # 源自检（含北交所前缀）
"""
import argparse
import json
import os
import socket
import sqlite3
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path

# ★铁律（沿用 auction_sina_backfill.py #409）：网络调用必须设默认超时，
#   否则 socket 挂起会静默卡死整条每日任务（CPU 不动 = 卡死，不是慢）
socket.setdefaulttimeout(25)

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import pandas as pd  # noqa: E402
from data.ro_connect import connect_ro  # noqa: E402
from data.import_contract import Result, compare_parquet  # noqa: E402
from data.minute_contract import classify_day, normalize_legacy_1300  # noqa: E402

# ★清理代理环境变量（本机代理会拦截国内财经接口）
for _k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(_k, None)

try:
    from data.cache import CACHE_DIR as _CACHE_DIR
except Exception:                                          # pragma: no cover
    _CACHE_DIR = BASE / "data" / "cache"

MINUTE_ROOT = _CACHE_DIR.parent / "minute"
ZIP_1M = MINUTE_ROOT / "download" / "1m_price_zip"
ZIP_5M = MINUTE_ROOT / "download" / "5m_price_zip"
INCR_DIR = MINUTE_ROOT / "incr_parquet"
MIN_DB = _CACHE_DIR / "minute.db"
BARS_DB = _CACHE_DIR / "bars.db"
BACKFILL_ROOT = MINUTE_ROOT / "backfill"
BF_1M = BACKFILL_ROOT / "1m"
BF_5M = BACKFILL_ROOT / "5m"
MANIFEST = BACKFILL_ROOT / "manifest.json"
# ★R738：覆盖缓存（避免每次对 52GB 的 minute.db 做全历史 DISTINCT）
COVERAGE_CACHE = MINUTE_ROOT / "_coverage_days.json"
COVERAGE_TTL = 6 * 3600
COVERAGE_WINDOW_DAYS = 60          # 只扫最近 60 天（--days 默认 3，足够）

# 供应商口径
# ★2026-11-21 R392：这两个常数**已不再参与判据**（判完整改用 data/minute_contract.py：
#   1m 240/241、5m 48/49、合法短日量互证、13:00 旧标注）。保留常量只为外部引用不炸，
#   新代码不要再依赖它们。
BARS_1M_MIN = 200        # [deprecated] 旧口径：1m 单日下限
BARS_5M_MIN = 40         # [deprecated] 旧口径：5m 单日下限
MIN_CODES = 50           # 单日最少股票数（低于视为源异常，不写盘）
UA = {"User-Agent": "Mozilla/5.0", "Referer": "https://gu.qq.com/"}
TENCENT_URL = "https://ifzq.gtimg.cn/appstock/app/kline/mkline?param=%s,%s,,320"
SINA_UA = {"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn/"}
SINA_URL = ("https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20_{sym}_1_1023=/"
            "CN_MarketDataService.getKLineData?symbol={sym}&scale=1&ma=no&datalen=1023")


# ★R738：控制台/计划任务可能是 cp936，`▶`/中文会 UnicodeEncodeError（实测 2026-12-04 手跑直接崩）。
#   task_run 会设 PYTHONIOENCODING=utf-8，但独立运行也必须活。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def log(msg):
    print("[%s] %s" % (datetime.now().strftime("%H:%M:%S"), msg), flush=True)


# ============================================================
# 代码口径
# ============================================================
def norm_code(code: str) -> str:
    """任意写法 → 本地标准 `600519.SH`（与 bars.db / 供应商 zip 同口径）"""
    s = str(code).strip().upper()
    if "." in s:
        num, suf = s.split(".", 1)
        suf = {"SH": "SH", "SS": "SH", "SZ": "SZ", "BJ": "BJ"}.get(suf, suf)
        return "%s.%s" % (num.zfill(6), suf)
    return s.zfill(6)


def market_of(code: str) -> str:
    """本地码 → sh / sz / bj（★Q1：收敛到 data/code_norm）"""
    from data.code_norm import to_suffix, exchange   # ★单一事实来源（Q1）
    return (exchange(to_suffix(code)) or "").lower()


def to_source_symbol(code: str) -> str:
    """本地码 → 源站 symbol（bj920982 / sh600519 / sz000001）；★Q1 收敛"""
    from data.code_norm import to_tencent   # ★单一事实来源（Q1）
    return to_tencent(code)


# ============================================================
# 数据源 1：mootdx（通达信 TCP，a-stock-data 主源，首选尝试）
# ============================================================
_MOOTDX_STATE = {"checked": False, "ok": False, "why": "", "from_cache": False}


def mootdx_alive(force: bool = False) -> bool:
    """mootdx 验活（委托 data/tdx_source —— 验活逻辑全仓只有一份，避免两处漂移）。

    ★不能只看 TCP 握手：本机实测 8 台服务器 TCP 全部可连，
      但 get_security_bars 对**所有周期**返回 0 根 → 握手成功 ≠ 能取数。
      tdx_source 内部会真拉一根 K 线并落盘 6h 缓存。
    """
    if _MOOTDX_STATE["checked"] and not force:
        return _MOOTDX_STATE["ok"]
    _MOOTDX_STATE["checked"] = True
    try:
        from data.tdx_source import mootdx_alive as _alive, state as _state
    except Exception as e:
        _MOOTDX_STATE["ok"] = False
        _MOOTDX_STATE["why"] = "tdx_source 导入失败: %s" % str(e)[:60]
        return False
    _MOOTDX_STATE["ok"] = bool(_alive(force=force))
    _MOOTDX_STATE["why"] = _state().get("why", "")
    return _MOOTDX_STATE["ok"]


def fetch_mootdx(code: str, freq1m: bool):
    """mootdx 单股某周期 → DataFrame（已归一为供应商口径）；不可用/无数据返回 None"""
    try:
        from data.tdx_source import kline as _kline, FREQ_1M, FREQ_5M
    except Exception:
        return None
    df = _kline(code, freq=(FREQ_1M if freq1m else FREQ_5M), offset=800, kind="stock")
    if df is None or len(df) == 0:
        return None
    try:
        tcol = "datetime" if "datetime" in df.columns else df.columns[0]
        vcol = "vol" if "vol" in df.columns else "volume"
        return pd.DataFrame({
            "code": norm_code(code),
            "trade_time": pd.to_datetime(df[tcol]).dt.strftime("%Y-%m-%d %H:%M:%S"),
            "open": pd.to_numeric(df["open"], errors="coerce"),
            "high": pd.to_numeric(df["high"], errors="coerce"),
            "low": pd.to_numeric(df["low"], errors="coerce"),
            "close": pd.to_numeric(df["close"], errors="coerce"),
            "volume": pd.to_numeric(df[vcol], errors="coerce") * 100.0,   # 手 → 股
            "amount": None, "source": "mootdx_tdx",
        })
    except Exception:
        return None


# ============================================================
# 数据源 2：腾讯分钟K线（a-stock-data 备用源，本机主力）
# ============================================================
def fetch_tencent(code: str, freq1m: bool, timeout: float = 15):
    """腾讯 mkline 单股 → 供应商口径 DataFrame；无数据返回 None

    返回数组字段： [时间(YYYYMMDDHHMM), 开, 收, 高, 低, 量(手), {}, 换手率基点]
    ★坑：第 7 个字段不是成交额，是换手率基点（a-stock-data 明文警告）→ 不取。
    """
    sym = to_source_symbol(code)
    period = "m1" if freq1m else "m5"
    url = TENCENT_URL % (sym, period)
    last = None
    for _ in (1, 2):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                d = json.loads(r.read().decode("utf-8", "ignore"))
            arr = ((d.get("data") or {}).get(sym) or {}).get(period) or []
            if not arr:
                return None
            ts, o, c, h, l, v = [], [], [], [], [], []
            for x in arr:
                t = str(x[0])
                if len(t) < 12:
                    continue
                ts.append("%s-%s-%s %s:%s:00" % (t[:4], t[4:6], t[6:8], t[8:10], t[10:12]))
                o.append(float(x[1]))
                c.append(float(x[2]))
                h.append(float(x[3]))
                l.append(float(x[4]))
                v.append(float(x[5]) * 100.0)      # 手 → 股（与供应商 1:1）
            if not ts:
                return None
            return pd.DataFrame({
                "code": norm_code(code), "trade_time": ts, "open": o, "high": h,
                "low": l, "close": c, "volume": v, "amount": None, "source": "tencent_mkline",
            })
        except Exception as e:
            last = e
            time.sleep(0.5)
    if last is not None:
        raise last
    return None


# ============================================================
# 数据源 3：新浪 1 分钟（akshare，仅 1m 兜底）
# ============================================================
def resample_5m_from_1m(df: pd.DataFrame) -> pd.DataFrame:
    """1m → 5m 聚合（北交所无 5m 源时用；OHLCV 可精确聚合，非估算）

    ★标签口径与供应商/腾讯 5m 对齐：bar 结束时刻（09:31~09:35 → 标签 09:35）。
      做法：把每根 1m 向上取整到 5 分钟倍数（09:31→09:35、11:30→11:30、13:01→13:05、15:00→15:00），
      恰好得到 48 桶，与供应商 5m 一致。
    """
    if df is None or len(df) == 0:
        return pd.DataFrame()
    d = df.copy()
    t = pd.to_datetime(d["trade_time"])
    # 向上取整到 5 分钟（ceil）：09:31→09:35
    mins = t.dt.hour * 60 + t.dt.minute
    bucket = ((mins + 4) // 5) * 5
    d["_b"] = t.dt.normalize() + pd.to_timedelta(bucket, unit="m")
    g = d.groupby("_b", sort=True)
    out = pd.DataFrame({
        "open": g["open"].first(), "high": g["high"].max(), "low": g["low"].min(),
        "close": g["close"].last(), "volume": g["volume"].sum(),
    }).reset_index()
    out["code"] = d["code"].iloc[0]
    out["trade_time"] = out["_b"].dt.strftime("%Y-%m-%d %H:%M:%S")
    out["amount"] = None
    out["source"] = "derive_5m_from_1m"
    return out[["code", "trade_time", "open", "high", "low", "close", "volume", "amount", "source"]]


def fetch_sina(code: str):
    """新浪 1m（**直连 HTTP，不用 akshare**）→ 供应商口径；仅 1m。

    ★为什么不用 akshare：a-stock-data V3.0 已「彻底移除 akshare 依赖」——
      其内部 requests 调用无显式 timeout、异常路径不可控（本机实测曾整链卡死
      >4.5 分钟）。本模块统一走 urllib + 显式 timeout，符合 #409 铁律
      「网络调用必须设超时，否则静默卡死整个每日任务」。
    ★口径（实测 2026-09-15）：volume 单位 = **股**（600519 15:00 根
      20490 股 × 1272.75 = 26,078,647.5 = 响应 amount，精确吻合），**不要 ×100**；
      时间戳 09:31 起（与供应商首根同口径，无 09:30 竞价根）；
      ★北交所（bj920xxx）在本源有数据（腾讯 mkline 无）。
    ★边界：单日 238 根（供应商 240）——缺 2 分钟，n_bars 由下游质量列留痕。
    """
    sym = to_source_symbol(code)
    url = SINA_URL.format(sym=sym)
    last = None
    for _ in (1, 2):
        try:
            req = urllib.request.Request(url, headers=SINA_UA)
            with urllib.request.urlopen(req, timeout=15) as r:
                raw = r.read().decode("utf-8", "ignore")
            i, j = raw.find("("), raw.rfind(")")
            payload = raw[i + 1:j] if 0 <= i < j else raw
            arr = json.loads(payload)
            if not arr:
                return None
            return pd.DataFrame({
                "code": norm_code(code),
                "trade_time": [str(x.get("day")) for x in arr],
                "open": pd.to_numeric([x.get("open") for x in arr], errors="coerce"),
                "high": pd.to_numeric([x.get("high") for x in arr], errors="coerce"),
                "low": pd.to_numeric([x.get("low") for x in arr], errors="coerce"),
                "close": pd.to_numeric([x.get("close") for x in arr], errors="coerce"),
                "volume": pd.to_numeric([x.get("volume") for x in arr], errors="coerce"),
                "amount": pd.to_numeric([x.get("amount") for x in arr], errors="coerce"),
                "source": "sina_minute",
            })
        except Exception as e:
            last = e
            time.sleep(0.5)
    if last is not None:
        raise last
    return None


# ============================================================
# 归一：源 → 供应商口径（★跨源口径对齐，写盘前唯一入口）
# ============================================================
def canonicalize(df: pd.DataFrame, day8: str, freq1m: bool,
                 daily_volume=None, normalize_legacy: bool = True) -> pd.DataFrame:
    """把任意源的分钟数据裁成「供应商 zip 同构」的**单日**表。

    ① 只保留目标交易日
    ② 1m：丢弃 09:30 集合竞价根（供应商首根为 09:31）→ 两源首根语义一致
    ③ 5m：供应商首根 09:35，与腾讯天然一致，不裁
    ④ **完整日契约**（★2026-11-21，`data/minute_contract.py`）：根数须落在
       {240,241}（1m）/{48,49}（5m），或「根数偏少但分钟量和≈日线量」的**合法短日**；
       其余（缺失/超上限）→ 返回空表（拒绝把「半日窗口」当整日写盘）
    ⑤ 按 trade_time 排序、去重；判定结果挂在 `df.attrs["contract"]`
    """
    if df is None or len(df) == 0:
        return pd.DataFrame()
    d = df.copy()
    d["trade_time"] = d["trade_time"].astype(str)
    d = d[d["trade_time"].str.replace("-", "").str[:8] == day8]
    if len(d) == 0:
        return pd.DataFrame()
    if freq1m:
        hhmm = d["trade_time"].str[11:16]
        d = d[hhmm != "09:30"]                                  # ② 丢竞价根
    d = d.sort_values("trade_time").drop_duplicates(subset=["trade_time"], keep="last")
    if normalize_legacy:                      # ★R393：13:00 → 13:01/13:05（可判定才改）
        d, _norm = normalize_legacy_1300(d, freq1m)
        if _norm["changed"]:
            log("    [口径] %s %s：%s" % (d["code"].iloc[0] if len(d) else "-",
                                         "1m" if freq1m else "5m", _norm["reason"]))
        elif _norm["ambiguous"]:
            log("    [口径][warn] %s %s：%s" % (d["code"].iloc[0] if len(d) else "-",
                                               "1m" if freq1m else "5m", _norm["reason"]))
    st = classify_day(d, freq1m, daily_volume=daily_volume)
    if st["status"] not in ("complete", "complete_legacy", "short_legal"):
        return pd.DataFrame()
    out = d[["code", "trade_time", "open", "high", "low", "close", "volume", "amount", "source"]]
    out.attrs["contract"] = st
    return out


# ============================================================
# 缺口检测
# ============================================================
_ZIP_DAYS_CACHE = {}          # ★供应商 zip 只读不改 → 进程内记忆化（local_minute_days 会调用两次）


def _zip_days(d: Path):
    key = str(d)
    if key in _ZIP_DAYS_CACHE:
        return _ZIP_DAYS_CACHE[key]
    out = set()
    for zp in d.glob("*.zip"):
        try:
            import zipfile
            with zipfile.ZipFile(zp) as z:
                out.update(n[:-8] for n in z.namelist() if n.endswith(".parquet"))
        except Exception:
            continue
    _ZIP_DAYS_CACHE[key] = out
    return out


def _dir_days(d: Path):
    return {p.stem for p in d.glob("*.parquet")} if d.exists() else set()


def local_minute_days(force: bool = False):
    """本地**权威**分钟数据已覆盖的交易日（供应商 zip/incr + minute.db）

    ★R738（2026-12-04）：原实现对 52GB `minute.db` 的 `minute_1m/5m` 做
      `SELECT DISTINCT substr(trade_time,1,10)` **全历史扫描**，实测让任务前 7 分钟
      0 行输出（`task_run` 心跳一直「脚本暂未输出新行」）。现改为：
      ① 只扫**最近 COVERAGE_WINDOW_DAYS 天**（`trade_time` 有索引，range scan 秒级）；
      ② 结果落 `_coverage_days.json` 缓存 6h（`--refresh-coverage` 可强刷）；
      ③ zip/incr 目录每次现扫（快）。
    """
    days = set()
    days |= _zip_days(ZIP_1M)
    days |= _zip_days(ZIP_5M)
    days |= _dir_days(INCR_DIR)
    cache = _read_coverage_cache() if not force else None
    if cache is not None:
        days |= set(cache)
    elif MIN_DB.exists():
        days |= _probe_db_days()
        _write_coverage_cache(days)
    return {d for d in days if len(d) == 8 and d.isdigit()}


def _probe_db_days():
    """minute.db 覆盖日：**走主键 (code, trade_time)** 探针，避免全表/全索引扫描。

    ★R738 实测：对 52GB minute.db 做 `SELECT DISTINCT substr(trade_time,1,10)` 全历史
      要 ~150s（6000 万级 index 条目）；改为主键探针（4 只代表标的 × 最近 60 天）后 <0.1s。
      代价：某日只有“非探针标的”有数据时会漏判（→ 该日被重抓，属安全方向，不会漏补）。
    """
    cutoff = (datetime.now() - timedelta(days=COVERAGE_WINDOW_DAYS)).strftime("%Y-%m-%d")
    days = set()
    try:
        con = connect_ro(MIN_DB, timeout=10)
        for t in ("minute_1m", "minute_5m"):
            for code in ("000001.SZ", "600519.SH", "510300.SH", "000001.SH"):
                try:
                    for r in con.execute(
                            "SELECT DISTINCT substr(trade_time,1,10) FROM %s "
                            "WHERE code=? AND trade_time >= ?" % t, (code, cutoff)):
                        days.add(str(r[0]).replace("-", ""))
                except Exception:
                    continue
        try:
            for s, e in con.execute("SELECT substr(start_time,1,10),substr(end_time,1,10) FROM bar_meta"):
                for x in (s, e):
                    if x:
                        days.add(str(x).replace("-", ""))
        except Exception:
            pass
        if not days:                       # 兜底：至少给最新一天（MAX 走索引，毫秒级）
            r = con.execute("SELECT MAX(trade_time) FROM minute_1m").fetchone()
            if r and r[0]:
                days.add(str(r[0])[:10].replace("-", ""))
        con.close()
    except Exception as e:
        log("  [警告] 探测 minute.db 覆盖失败: %s" % str(e)[:60])
    return days


def _read_coverage_cache():
    try:
        d = json.loads(COVERAGE_CACHE.read_text(encoding="utf-8"))
        if time.time() - float(d.get("ts", 0)) > COVERAGE_TTL:
            return None
        return [x for x in d.get("days", []) if len(str(x)) == 8]
    except Exception:
        return None


def _write_coverage_cache(days):
    try:
        COVERAGE_CACHE.parent.mkdir(parents=True, exist_ok=True)
        COVERAGE_CACHE.write_text(json.dumps(
            {"ts": time.time(), "window_days": COVERAGE_WINDOW_DAYS,
             "days": sorted(str(x) for x in days)},
            ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def covered_by_day():
    """逐日覆盖来源（用于日志诊断）：{day8: 'zip'/'incr'/'db'}"""
    out = {}
    for d in _zip_days(ZIP_1M):
        out.setdefault(d, set()).add("zip1m")
    for d in _zip_days(ZIP_5M):
        out.setdefault(d, set()).add("zip5m")
    for d in _dir_days(INCR_DIR):
        out.setdefault(d, set()).add("incr")
    return out


def trade_days(days_back: int):
    """bars.db 近期交易日（升序）——回填目标候选"""
    try:
        con = connect_ro(BARS_DB, timeout=10)
        rows = con.execute(
            "SELECT DISTINCT date FROM daily_bar WHERE adjust='qfq' ORDER BY date DESC LIMIT ?",
            (days_back,)).fetchall()
        con.close()
        return sorted(str(r[0]).replace("-", "") for r in rows)
    except Exception as e:
        log("  [警告] 读 bars.db 交易日失败: %s" % str(e)[:60])
        return []


def latest_trade_day():
    """最新交易日：bars.db ∪ **源侧探测**（取较新者）

    ★为什么不能只看 bars.db：本模块要能被**独立计划任务**调用（早于日线增量）。
      若 bars.db 还停在昨天，而源侧当天分钟数据已出，只看 bars.db 就会漏掉当天缺口。
      用源侧（腾讯 m1 最新 bar 日期）兜底即可做到与执行顺序无关（自愈）。
    """
    db_day = ""
    try:
        con = connect_ro(BARS_DB, timeout=10)
        r = con.execute("SELECT MAX(date) FROM daily_bar WHERE adjust='qfq'").fetchone()
        con.close()
        db_day = str(r[0]).replace("-", "") if r and r[0] else ""
    except Exception:
        db_day = ""
    src_day = "" if db_day >= datetime.now().strftime("%Y%m%d") else probe_source_latest_day()
    return max(db_day, src_day) if (db_day or src_day) else ""


def probe_source_latest_day():
    """源侧最新交易日（腾讯 m1 最新 bar 日期）——用少量流动性最好的标的探测，秒级

    ★R738：只探 2 只、单次 6s 超时（原 3 只 ×15s×2 次重试最坏 90s，且失败时全落在
      首行日志之前 → 任务页看起来「一直没输出」）。
    """
    best = ""
    for code in ("600519.SH", "000001.SZ"):
        try:
            d = fetch_tencent(code, True, timeout=6)
            if d is None or len(d) == 0:
                continue
            days = d["trade_time"].str.replace("-", "", regex=False).str[:8]
            best = max(best, str(days.max()))
        except Exception:
            continue
    return best


def candidate_days(lt: str, days_back: int):
    """候选交易日：bars.db 最近 N 日 ∪ 源侧最新日 lt（R738 抽出便于守卫）。

    ★为什么必须并 lt：bars.db 日线增量可能还没跑，源侧当天分钟已出；只取 bars.db
      最近 N 日会漏掉当天 ⇒ 永远「待回填 0 日」，任务 0 行（2026-12-04 实测）。
    """
    days = trade_days(max(days_back, 1))
    if lt and lt not in days:
        days = sorted(set(days) | {lt})[-max(days_back, 1):]
    return days


def universe(day8: str):
    """目标交易日的全市场代码（bars.db 当日有行）

    ★当日 bars.db 尚无行时（独立任务早于日线增量）→ 回退用 bars.db 最近一个有行的交易日
      的股票池（一两个交易日内成分变动极小，且缺的少数新股次日自然补齐）。
    """
    d = "%s-%s-%s" % (day8[:4], day8[4:6], day8[6:])
    for q in ("SELECT DISTINCT code FROM daily_bar WHERE date=? AND adjust='qfq'",
              "SELECT DISTINCT code FROM daily_bar WHERE date=(SELECT MAX(date) FROM daily_bar "
              "WHERE adjust='qfq') AND adjust='qfq'"):
        try:
            con = connect_ro(BARS_DB, timeout=15)
            # ★R738：第二条 SQL 没有占位符，原实现无条件传 (d,) → sqlite3 报
            #   "Incorrect number of bindings" 被吞掉 ⇒ 当日无行时**永远**取不到回退股票池
            #   （2026-12-04 实测：最新交易日 12-04、bars.db 只到 12-03 → 池子为空 → 跳过）。
            rows = con.execute(q, (d,)).fetchall() if "?" in q else con.execute(q).fetchall()
            con.close()
            codes = sorted(norm_code(r[0]) for r in rows if r[0])
            if codes:
                return codes
        except Exception:
            continue
    return []


def load_manifest():
    try:
        return json.loads(MANIFEST.read_text(encoding="utf-8"))
    except Exception:
        return {"updated_at": "", "days": {}}


def save_manifest(m):
    m["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    BACKFILL_ROOT.mkdir(parents=True, exist_ok=True)
    tmp = Path(str(MANIFEST) + ".tmp")
    tmp.write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, MANIFEST)          # 原子替换


# ============================================================
# 单日回填
# ============================================================
#: 每个临时分片最多包含的股票数（分片只用于断点续传，**不面向消费者**）
PART_CODES = 500


def _parts_dir(day8, freq1m):
    return BACKFILL_ROOT / "_parts" / ("1m" if freq1m else "5m") / day8


def save_part(day8, freq1m, idx, df):
    d = _parts_dir(day8, freq1m)
    d.mkdir(parents=True, exist_ok=True)
    p = d / ("part-%04d.parquet" % idx)
    tmp = Path(str(p) + ".tmp")
    df.to_parquet(tmp, index=False)
    os.replace(tmp, p)          # 原子替换
    return p


def load_parts(day8, freq1m):
    """→ (合并后的 DataFrame 或 None, 已完成 code 集合)；分片损坏则跳过该片并告警"""
    d = _parts_dir(day8, freq1m)
    if not d.exists():
        return None, set()
    frames = []
    for f in sorted(d.glob("part-*.parquet")):
        try:
            frames.append(pd.read_parquet(f))
        except Exception as e:
            log("    [warn] 续传分片读不了，已跳过：%s（%s）" % (f.name, str(e)[:60]))
    if not frames:
        return None, set()
    df = pd.concat(frames, ignore_index=True).drop_duplicates(
        subset=["code", "trade_time"], keep="last")
    return df, set(df["code"].astype(str))


def clear_parts(day8, freq1m):
    d = _parts_dir(day8, freq1m)
    if not d.exists():
        return
    for f in d.glob("part-*.parquet"):
        try:
            f.unlink()
        except OSError:
            pass
    try:
        d.rmdir()
    except OSError:
        pass


def daily_volumes(day8):
    """当日日线成交量（股）→ {code: volume}；用于「合法短日」的量互证。取不到→{}"""
    d = "%s-%s-%s" % (day8[:4], day8[4:6], day8[6:])
    try:
        con = connect_ro(BARS_DB, timeout=15)
        rows = con.execute(
            "SELECT code, volume FROM daily_bar WHERE date=? AND adjust='qfq'", (d,)).fetchall()
        con.close()
        return {norm_code(r[0]): float(r[1]) for r in rows if r[1]}
    except Exception:
        return {}


def backfill_day(day8: str, freq1m: bool, codes: list, workers: int, dry: bool,
                 resume: bool = False, retry_codes=None):
    """单日单周期回填 → (n_ok, failed_codes, empty_codes, short_codes, src_stat, cstat, cmp)

    ★2026-11-21（借鉴 khQuant incremental 的"库内事实推缺口"）：
      · **失败 ≠ 空返回**：三个源都抛异常才算 failed；源都返回 0 根算 empty（停牌/未发布）；
      · **断点续传**：每 500 只落一个临时分片 `backfill/_parts/<freq>/<day>/`，
        崩溃后 `--resume` 只补缺失；最终仍只写**一个** `<day>.parquet`（消费者零改动）；
      · **失败清单**：failed/empty 代码写进 manifest，`--retry-failed` 只重跑失败项；
      · **同日比对**：已有日文件时用 `import_contract.compare_parquet` 报「一致/差异」，
        重导一遍应得 一致 N / 差异 0。
    """
    out_dir = BF_1M if freq1m else BF_5M
    src_stat = {}
    cstat = {"complete": 0, "complete_legacy": 0, "short_legal": 0}
    frames, failed_codes, empty_codes, short_codes = [], [], [], []

    done_before = set()
    if resume:
        old, done_before = load_parts(day8, freq1m)
        if old is not None and len(old):
            frames.append(old)
            log("    续传：已加载分片 %d 只（本次只补缺失）" % len(done_before))

    if retry_codes is not None:
        want = {norm_code(c) for c in retry_codes}
        codes = [c for c in codes if norm_code(c) in want]
        log("    只重试失败清单：%d 只" % len(codes))
    else:
        codes = [c for c in codes if norm_code(c) not in done_before]

    if not codes:
        log("    没有待抓代码（已全部完成）")

    vols = daily_volumes(day8)
    use_tdx = mootdx_alive()
    if not use_tdx:
        log("    mootdx 不可用（%s）→ 直接用腾讯/新浪备胎" % _MOOTDX_STATE["why"])

    def one(code):
        """→ DataFrame（有效） / None（源都返回空）；源全抛异常则抛出最后一个异常"""
        last_err = []
        errs = 0
        attempts = 0
        is_bj = market_of(code) == "bj"
        vol = vols.get(norm_code(code))
        if not is_bj:
            # 1) mootdx（主源）
            if use_tdx:
                attempts += 1
                try:
                    d = canonicalize(fetch_mootdx(code, freq1m), day8, freq1m, daily_volume=vol)
                    if len(d):
                        return d
                except Exception as e:
                    errs += 1
                    last_err.append(e)
            # 2) 腾讯（备用源，本机主力）
            attempts += 1
            try:
                d = canonicalize(fetch_tencent(code, freq1m), day8, freq1m, daily_volume=vol)
                if len(d):
                    return d
            except Exception as e:
                errs += 1
                last_err.append(e)
        # 3) 新浪 1m（第三备胎 + 北交所唯一源）
        attempts += 1
        try:
            d1 = canonicalize(fetch_sina(code), day8, True, daily_volume=vol)
            if len(d1):
                if freq1m:
                    return d1
                d5 = canonicalize(resample_5m_from_1m(d1), day8, False, daily_volume=vol)
                if len(d5):
                    return d5
        except Exception as e:
            errs += 1
            last_err.append(e)
        if attempts and errs >= attempts:
            raise last_err[-1]
        return None

    t0 = time.time()
    part_idx = len(sorted(_parts_dir(day8, freq1m).glob("part-*.parquet")))         if _parts_dir(day8, freq1m).exists() else 0
    buf = []

    def flush():
        nonlocal part_idx, buf
        if not buf:
            return
        df = pd.concat(buf, ignore_index=True)
        save_part(day8, freq1m, part_idx, df)
        part_idx += 1
        buf = []

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(one, c): c for c in codes}
        done = 0
        for f in as_completed(futs):
            done += 1
            c = futs[f]
            try:
                d = f.result()
            except Exception:
                failed_codes.append(c)          # 源全抛异常 = 失败
                continue
            if d is None or len(d) == 0:
                empty_codes.append(c)           # 源返回 0 根 = 空返回（≠失败）
                continue
            st = d.attrs.get("contract") or {}
            s_status = st.get("status", "")
            if s_status in cstat:
                cstat[s_status] += 1
            if s_status == "short_legal":
                short_codes.append(c)
            frames.append(d)
            buf.append(d)
            s = str(d["source"].iloc[0])
            src_stat[s] = src_stat.get(s, 0) + 1
            if done % 500 == 0:
                log("      进度 %d/%d 成功 %d 失败 %d 空 %d (%.0fs)"
                    % (done, len(codes), sum(1 for _ in frames) - (1 if resume else 0),
                       len(failed_codes), len(empty_codes), time.time() - t0))
                flush()
    flush()

    if not frames:
        log("    无有效数据（失败 %d / 空返回 %d）" % (len(failed_codes), len(empty_codes)))
        return 0, failed_codes, empty_codes, short_codes, src_stat, cstat, {}

    all_df = pd.concat(frames, ignore_index=True).drop_duplicates(
        subset=["code", "trade_time"], keep="last")
    n_codes = int(all_df["code"].nunique())
    n_bars = int(all_df.groupby("code").size().max()) if n_codes else 0
    min_codes = min(MIN_CODES, len(codes)) if codes else MIN_CODES   # ★R738：--limit 调试不误判源异常
    if n_codes < min_codes:
        log("    有效股票数 %d < 阈值 %d → 视为源异常，不写盘" % (n_codes, min_codes))
        return 0, failed_codes, empty_codes, short_codes, src_stat, cstat, {}

    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / ("%s.parquet" % day8)
    cmp = {}
    if retry_codes is not None and p.exists():
        try:
            old = pd.read_parquet(p)
            all_df = pd.concat([old, all_df], ignore_index=True).drop_duplicates(
                subset=["code", "trade_time"], keep="last")
            n_codes = int(all_df["code"].nunique())
        except Exception as e:
            log("    [warn] 合并既有日文件失败（将按本次结果整日重写）：%s" % str(e)[:70])
    if p.exists():
        try:
            cmp = compare_parquet(p, all_df, keys=["code", "trade_time"],
                                  cols=["open", "high", "low", "close", "volume"])
            log("    同日比对：来货 %d / 库内 %d / 一致 %d / 差异 %d"
                % (cmp["incoming"], cmp["stored"], cmp["identical"], cmp["diff"]))
        except Exception as e:
            log("    [warn] 同日比对失败（不影响写入）：%s" % str(e)[:70])
    if dry:
        log("    [dry-run] 将写 %d 只 / 单股最多 %d 根 → %s" % (n_codes, n_bars, out_dir))
        return n_codes, failed_codes, empty_codes, short_codes, src_stat, cstat, cmp

    tmp = Path(str(p) + ".tmp")
    all_df.to_parquet(tmp, index=False)
    os.replace(tmp, p)                  # 原子替换
    clear_parts(day8, freq1m)           # 成功后清理临时分片
    log("    ✓ %s：%d 只 / 单股最多 %d 根 / %.1fMB  (%.0fs)"
        % (p.name, n_codes, n_bars, p.stat().st_size / 1048576, time.time() - t0))
    return n_codes, failed_codes, empty_codes, short_codes, src_stat, cstat, cmp


# ============================================================
# 状态 / 自检
# ============================================================
def status():
    lt = latest_trade_day()
    local = local_minute_days()
    bf1 = _dir_days(BF_1M)
    bf5 = _dir_days(BF_5M)
    print("最新交易日（bars.db）: %s" % (lt or "未知"))
    for name, days in (("1m", bf1), ("5m", bf5)):
        print("回填库 %s: %d 天 %s" % (name, len(days), (sorted(days)[-3:] if days else "-")))
    m = load_manifest()
    if m.get("days"):
        for d in sorted(m["days"])[-3:]:
            print("  台账 %s: %s" % (d, json.dumps(m["days"][d], ensure_ascii=False)))
    print("")
    print("近期交易日覆盖（供应商权威源 ∪ 回填库）：")
    for d in trade_days(8):
        srcs = []
        cd = covered_by_day().get(d, set())
        if "zip1m" in cd:
            srcs.append("zip1m")
        if "zip5m" in cd:
            srcs.append("zip5m")
        if "incr" in cd:
            srcs.append("incr")
        if d in local:
            srcs.append("db")
        if d in bf1:
            srcs.append("bf1m")
        if d in bf5:
            srcs.append("bf5m")
        mark = "✓" if srcs else "✗"
        tag = "最新" if d == lt else ("滞后" if lt and d < lt else "")
        print("   %s %s  %-28s %s" % (mark, d, ",".join(srcs) or "（无分钟数据）", tag))


def selftest():
    print("=== 分钟回填源自检 ===", flush=True)
    lt = latest_trade_day()
    print("最新交易日: %s" % lt, flush=True)
    print("\n[1] mootdx（通达信 TCP，主源）:", flush=True)
    ok = mootdx_alive(force=True)
    print("   可用=%s  %s" % (ok, _MOOTDX_STATE["why"]), flush=True)

    for code in ("600519.SH", "000001.SZ", "920982.BJ", "430047.BJ", "300308.SZ", "510300.SH"):
        for f1 in (True, False):
            tag = "1m" if f1 else "5m"
            try:
                d = fetch_tencent(code, f1)
                if d is None:
                    print("   腾讯 %-11s %s: 无数据" % (code, tag), flush=True)
                    continue
                cd = canonicalize(d, lt, f1) if lt else pd.DataFrame()
                days = sorted(set(d["trade_time"].str.replace("-", "").str[:8]))
                print("   腾讯 %-11s %s: 原始 %d 根 覆盖日 %s → 目标日 %d 根" % (
                    code, tag, len(d), days[-2:], len(cd)), flush=True)
            except Exception as e:
                print("   腾讯 %-11s %s: FAIL %s: %s" % (code, tag, type(e).__name__, str(e)[:70]), flush=True)
    print("\n[2] 新浪 1m（直连 HTTP，兜底 + 北交所唯一源）:", flush=True)
    for code in ("600519.SH", "920982.BJ", "430047.BJ"):
        try:
            d = canonicalize(fetch_sina(code), lt, True)
            raw = fetch_sina(code)
            days = sorted(set(raw["trade_time"].str[:10])) if raw is not None else []
            print("   %-11s 目标日 %d 根  覆盖日 %s" % (code, len(d), days[-2:] if days else "-"), flush=True)
        except Exception as e:
            print("   %-11s FAIL %s: %s" % (code, type(e).__name__, str(e)[:80]), flush=True)
    return 0


# ============================================================
def main():
    ap = argparse.ArgumentParser(description="分钟行情独立回填（a-stock-data 源）")
    ap.add_argument("--days", type=int, default=3, help="最多回看几个交易日（默认 3）")
    ap.add_argument("--limit", type=int, default=None, help="只补前 N 只（调试用）")
    ap.add_argument("--workers", type=int, default=8, help="并发数（默认 8）")
    ap.add_argument("--codes", type=str, default=None, help="逗号分隔代码，只补这些")
    ap.add_argument("--force", action="store_true", help="已有回填文件也重算")
    ap.add_argument("--no-1m", action="store_true")
    ap.add_argument("--no-5m", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--resume", action="store_true",
                    help="断点续传：读临时分片，只补上次没抓到的代码")
    ap.add_argument("--retry-failed", action="store_true",
                    help="只重跑 manifest 里记录的失败代码（不重抓已成功的）")
    ap.add_argument("--reprobe", action="store_true",
                    help="忽略 6h 落盘缓存，强制重新验活 mootdx（换网络/怀疑 TDX 恢复时用）")
    ap.add_argument("--refresh-coverage", action="store_true",
                    help="强制重算 minute.db 覆盖缓存（默认 6h 内直接复用 _coverage_days.json）")
    args = ap.parse_args()

    if args.reprobe:
        try:
            from data.tdx_source import PROBE_CACHE as _PC
            _PC.unlink(missing_ok=True)
        except Exception:
            pass
        mootdx_alive(force=True)
        log("mootdx 重新验活：可用=%s（%s）" % (_MOOTDX_STATE["ok"], _MOOTDX_STATE["why"]))

    if args.status:
        status()
        return 0
    if args.selftest:
        return selftest()

    # ★R738：先把「正在做什么」打出来 —— 原先首行日志在 latest_trade_day/local_minute_days
    #   之后，慢的时候任务页 7 分钟「已输出 0 行」，看起来像卡死。
    log("启动：探测最新交易日（minute.db 只扫最近 %d 日）..." % COVERAGE_WINDOW_DAYS)
    lt = latest_trade_day()
    if not lt:
        log(" 无法确定最新交易日（bars.db 无数据）→ 跳过")
        return 0
    log("最新交易日 %s ｜ 计算候选交易日与本地覆盖..." % lt)
    days = candidate_days(lt, args.days)
    local = local_minute_days(force=args.refresh_coverage)
    bf1, bf5 = _dir_days(BF_1M), _dir_days(BF_5M)

    # 缺口：目标交易日里分钟数据既没被权威源覆盖、也没被回填库覆盖的
    need = []
    for d in days:
        miss = []
        if not args.no_1m and d not in local and d not in bf1:
            miss.append("1m")
        if not args.no_5m and d not in local and d not in bf5:
            miss.append("5m")
        if args.force and not miss:
            miss = [x for x, y in (("1m", args.no_1m), ("5m", args.no_5m)) if not y]
        if miss:
            need.append((d, miss))

    log("最新交易日 %s ｜ 候选 %d 日 ｜ 供应商已覆盖 %d 日 ｜ 待回填 %d 日"
        % (lt, len(days), len(local & set(days)), len(need)))
    if not need:
        log(" 分钟数据已覆盖全部近期交易日（供应商已交付）→ 无需回填")
        # ★2026-10-05：机器可读收尾标记。runner 的 `_NO_WORK_SIGNAL` 已收「无需回填」，
        #   这里再补一行结构化结果，避免将来措辞改动又被判成"可疑 no-op"（那会让整个域
        #   白跑一遍备用源并记 degraded = 数据页黄灯）。
        log("[结果] rows=0 reason=无需回填（近期交易日已被供应商与回填库覆盖）")
        return 0
    log(" 待回填：%s" % ", ".join("%s(%s)" % (d, "+".join(m)) for d, m in need))

    # ★腾讯 1m 仅 320 根（≈1 个完整交易日）→ 只对**最新**交易日做 1m 回填，
    #   更早的日子 1m 源不完整，写进去就是半日脏数据（canonicalize 的根数门槛亦兜底）
    codes_arg = [norm_code(c) for c in args.codes.split(",") if c.strip()] if args.codes else None
    manifest = load_manifest()
    rc = 0
    res = Result(source="minute_backfill", period="+".join(sorted({f for _, fs in need for f in fs})),
                 window=(need[0][0], need[-1][0]))
    bars_identical = bars_diff = 0
    for day8, freqs in need:
        codes = codes_arg or universe(day8)
        if args.limit:
            codes = codes[:args.limit]
        if not codes:
            log("  %s 无股票池（bars.db 当日无行）→ 跳过" % day8)
            continue
        for f in freqs:
            f1 = (f == "1m")
            if f1 and day8 != max(d for d, _ in need) and not codes_arg:
                log("  %s 1m：非最新缺口日（腾讯 1m 仅覆盖最新 1 个完整交易日）→ 跳过" % day8)
                continue
            # ★失败清单驱动：--retry-failed 只跑 manifest 里记的失败代码
            retry_codes = None
            if args.retry_failed:
                prev = (manifest.get("days", {}).get(day8, {}) or {}).get(f) or {}
                retry_codes = prev.get("failed_codes") or []
                if not retry_codes:
                    log("  %s %s：manifest 无失败清单 → 跳过（--retry-failed）" % (day8, f))
                    continue
            log("  ▶ 回填 %s %s（%d 只，并发 %d%s）"
                % (day8, f, len(codes), args.workers,
                   "，续传" if args.resume else ("，重试失败" if retry_codes is not None else "")))
            n_ok, failed_codes, empty_codes, short_codes, src_stat, cstat, cmp = backfill_day(
                day8, f1, codes, args.workers, args.dry_run,
                resume=args.resume, retry_codes=retry_codes)
            if not args.dry_run:
                manifest["days"].setdefault(day8, {})[f] = {
                    "n_codes": n_ok, "n_fail": len(failed_codes),
                    "n_empty": len(empty_codes),
                    "failed_codes": failed_codes[:200],
                    "empty_codes": empty_codes[:200],
                    "short_legal": short_codes[:200],
                    "contract": cstat,
                    "identical_bars": (cmp or {}).get("identical", 0),
                    "diff_bars": (cmp or {}).get("diff", 0),
                    "src": src_stat,
                    "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                }
                save_manifest(manifest)
            res.written += n_ok
            res.add_failed(failed_codes)
            res.add_empty(empty_codes)
            bars_identical += (cmp or {}).get("identical", 0)
            bars_diff += (cmp or {}).get("diff", 0)
            if n_ok < (min(MIN_CODES, len(codes)) if codes else MIN_CODES):
                rc = 1
    if not args.dry_run:
        # 回填完的覆盖情况
        log(" 回填库：1m %d 天 / 5m %d 天" % (len(_dir_days(BF_1M)), len(_dir_days(BF_5M))))
    res.note = ("单位：written/empty/failed 为代码数；identical_bars=%d、diff_bars=%d"
                % (bars_identical, bars_diff))
    log(res.line())
    try:
        res.save(BASE / "logs")
    except Exception as e:
        log("  [warn] 结果 JSON 落盘失败：%s" % str(e)[:60])
    return rc


if __name__ == "__main__":
    sys.exit(main())
