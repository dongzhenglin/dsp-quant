# -*- coding: utf-8 -*-
"""factors/ext_signal_fallback.py  外部因子池信号因子的本地兜底实现（2026-09-15）

背景（data/verify_factors.py 核实结论）：
  筛选链共识用的 12 个「外部因子池」信号因子（scan.py::EXT_SIGNAL_FACTORS）**本地无实现**、
  外部交付目录 `data/factorpool/output/` 也不存在  动态名单恒为空，只能降级硬编码清单，
  而硬编码清单所需的 `daily_*.csv` 同样缺失  该通道**完全不可用**（静默失效）。
  同时 `factors/signal_family.py` 归类表里有 113 个孤儿名（含这 12 个）。

本模块：把**可由本地 bars.db 计算的 12 个因子**按外包同口径实现为向量化兜底，
使共识通道在外部交付缺失时仍可工作（外部交付到位后仍优先外部 rank，本模块不覆盖）。

口径来源（可复核）：
   因子名/方向：data/cache/factor_pool.db + factors/risk/strong_factor_table.py（icir120/族）
   盈利/流动性定义：沪深 A 股实证惯例 + 本工作区既有定义（factor_engine.calc_lowvol 等）
   与外部 rank 的差异：本模块输出为**归一化后的截面可比原始值**（非 rank），
    消费端若要 rank 请自行截面排名（scan.py 的外部通道是 rank CSV，语义不同，已在文档标注）。

面板约定（与 factors/alpha191/engine.build_panel 一致的 dict[str, DataFrame]）：
  open/high/low/close/preclose/volume/amount/turn/ret 均为 DataFrame(index=日期, columns=代码)

用法：
  from factors.ext_signal_fallback import compute_family, FACTORS, DIRECTIONS
  panel = build_panel(...)      # factors.alpha191.engine.build_panel
  df = compute_family(panel)    #  DataFrame(index=日期, columns=因子名) 每格为截面原始值
"""
from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pandas as pd

EPS = 1e-12

# 因子  方向（+1 值越大越好 / -1 值越小越好）；与 EXT_SIGNAL_FACTORS 对应
DIRECTIONS = {
    "lowvol": -1,          # 60 日收益波动（低波好）
    "std20": -1,           # 20 日收益波动（低波好）
    "max_ret20": -1,       # 20 日最大单日收益（彩票效应：越极端越差）
    "skew20": -1,          # 20 日收益偏度
    "reversal20": -1,      # 20 日累计涨幅（短期反转：涨多了差）
    "turnover": 1,         # 换手率（量价族，外包方向 +1）
    # ★2026 审计修复（direction 与实现相反）：本因子值是**靠近度**（越大 = 越贴近自身 60 日中位），
    #   函数 docstring/注释、因子中文名「换手中位接近度」、消费端（scan.py `turn_mid_prox_rank≥0.75`
    #   作「冷门优质双低」门槛）、因子池体检结论（注册方向 × 实测 ICIR = −0.44 ≤ −0.2
    #   → health_status「反向漂移 · 方向疑似用反」）四者一致指向 +1；
    #   原 −1 会让"取负转正"的消费端专挑偏离中位最远的股票。已定稿为 +1。
    "turn_mid_prox": 1,    # 换手率位于 60 日中位附近的靠近度（**值越大越好**）
    "amihud": 1,           # Amihud 非流动性 |ret|/amount（族内方向由实证给出）
    "sentiment": 1,        # 情绪代理：涨停/连板/龙虎榜机构综合（见 _sentiment）
    "open_prem_20": 1,     # 20 日开盘溢价（open/preclose-1 的 20 日均值，全库 ICIR 最强）
    "open_vol_share": -1,  # 开盘 30 分钟成交量占全天比例（低开盘量族，dir=-1）
    "kline_hammer_cnt": 1, # 5m K 线锤子线计数（质量形态，正）
}
# 数据依赖（供 verify_factors 标注哪些需要 OHLCV/分钟数据）
NEEDS = {
    "lowvol": "close", "std20": "close", "max_ret20": "close", "skew20": "close",
    "reversal20": "close", "turnover": "turn", "turn_mid_prox": "turn",
    "amihud": "close+amount", "sentiment": "close+amount+turn",
    "open_prem_20": "close+preclose", "open_vol_share": "minute_1m",
    "kline_hammer_cnt": "minute_5m",
}
# 本地可算（OHLCV 面板即可）；其余需分钟数据  返回 NaN 列（显式标注，不臆造）
LOCALLY_COMPUTABLE = ["lowvol", "std20", "max_ret20", "skew20", "reversal20", "turnover",
                      "turn_mid_prox", "amihud", "sentiment", "open_prem_20",
                      "open_vol_share", "kline_hammer_cnt"]


def _ret(panel) -> pd.DataFrame:
    if "ret" in panel and panel["ret"] is not None:
        return panel["ret"].astype(float)
    return panel["close"].astype(float).pct_change()


def f_lowvol(panel):
    """60 日收益波动率（年化前标准差）"""
    return _ret(panel).rolling(60, min_periods=40).std()


def f_std20(panel):
    """20 日收益波动率"""
    return _ret(panel).rolling(20, min_periods=15).std()


def f_max_ret20(panel):
    """20 日最大单日收益（彩票因子）"""
    return _ret(panel).rolling(20, min_periods=15).max()


def f_skew20(panel):
    """20 日收益偏度"""
    return _ret(panel).rolling(20, min_periods=15).skew()


def f_reversal20(panel):
    """20 日累计涨幅（短期反转）"""
    c = panel["close"].astype(float)
    return c / c.shift(20) - 1.0


def f_turnover(panel):
    """换手率（turn 列，%）；缺列  NaN"""
    t = panel.get("turn")
    return t.astype(float) if t is not None else pd.DataFrame(index=panel["close"].index)


def f_turn_mid_prox(panel):
    """换手率靠近 60 日中位的程度：1 - |turn - mid60| / (mid60 + eps)

    「低位温和换手」族值越接近 1 表示当前换手越贴近自身 60 日中位（越稳）。

    ★语义定稿（2026 审计，三处口径统一）：**值越大越好** → `DIRECTIONS["turn_mid_prox"] = +1`。
    依据（四处一致）：
      ① 因子中文名「换手中位接近度」与本函数实现（靠近度）本身；
      ② 消费端 `factors/opportunities/scan.py` 以 `turn_mid_prox_rank ≥ 0.75` 作为「冷门优质双低」
         门槛（高 rank = 好；rank 由 publish_factorpool.build_scores 对**原始值**升序百分位得到，
         方向由 manifest.direction 在消费端施加）；
      ③ 因子池生命周期体检：注册方向 × 实测 ICIR120 = −0.44（≤ −0.2）→ health_status
         「反向漂移 · 方向疑似用反，需核对」——即注册的 −1 是反的；
      ④ 同族 `factors/opportunities/backtest_pv_consensus.py` 已按本文档口径重写为同一公式（近中位=好）。
    影响下游：`data/publish_factorpool.py`（manifest direction 与 rank 的消费语义）、
    `factors/pool/registry.py`（注册方向）、`scan.py` 共识名单/取负转正逻辑、机会池 pv_consensus 双低门槛。
    """
    t = panel.get("turn")
    if t is None:
        return pd.DataFrame(index=panel["close"].index)
    t = t.astype(float)
    mid = t.rolling(60, min_periods=30).median()
    return 1.0 - (t - mid).abs() / (mid.abs() + EPS)


def f_amihud(panel):
    """Amihud 非流动性：|日收益| / 成交额（元），再取 20 日均值与 1e9 缩放"""
    amt = panel.get("amount")
    if amt is None:
        return pd.DataFrame(index=panel["close"].index)
    amt = amt.astype(float)
    illiq = _ret(panel).abs() / (amt + EPS)
    return illiq.rolling(20, min_periods=15).mean() * 1e9


def f_sentiment(panel):
    """情绪代理（"ind_moneyflowsentiment" 的本地可算版本）

    本地无行业资金流/涨停池历史库（外部通道），用**量价情绪三合一**近似：
      z(20日换手率) + z(20日 |涨幅| ) - z(距离20日高点)
    仅作共识加分，不做独立买卖依据（口径已在报告标注为「本地代理」）。
    """
    c = panel["close"].astype(float)
    t = panel.get("turn")
    r = _ret(panel)
    z = lambda s: (s - s.rolling(20, min_periods=15).mean()) / (s.rolling(20, min_periods=15).std() + EPS)
    turn_z = z(t.astype(float)) if t is not None else 0.0
    move_z = z(r.abs())
    hi = c.rolling(20, min_periods=15).max()
    near = (c / (hi + EPS)).clip(upper=1.0)
    return turn_z + move_z - near


def f_open_prem_20(panel):
    """20 日开盘溢价均值：(open/preclose - 1) 的 20 日均值"""
    o = panel.get("open")
    pc = panel.get("preclose")
    if o is None or pc is None:
        return pd.DataFrame(index=panel["close"].index)
    prem = o.astype(float) / (pc.astype(float).abs() + EPS) - 1.0
    return prem.rolling(20, min_periods=15).mean()


#  分钟数据通路（open_vol_share / kline_hammer_cnt）
#  ★2026 审计修复：数据库路径走 data.cache 规范解析器（env LWQUANT_CACHE_DIR > params.yaml > 仓库），
#    原 Path(__file__).../data/cache/minute.db 绕过 env 覆盖（演示模式依赖 LWQUANT_CACHE_DIR）。
import sys as _sys  # noqa: E402  脚本方式运行时补引导
_R = Path(__file__).resolve().parent.parent
if str(_R) not in _sys.path:
    _sys.path.insert(0, str(_R))
from data.cache import CACHE_DIR as _CACHE_DIR  # noqa: E402

MINUTE_DB = _CACHE_DIR / "minute.db"
MINUTE_ROOT = Path(__file__).resolve().parent.parent / "data" / "minute"
MINUTE_DOWNLOAD = MINUTE_ROOT / "download"
MINUTE_BACKFILL = MINUTE_ROOT / "backfill"                 # 2026-10-06 MP-4：独立源回填库（供应商未交付日）
MINUTE_DAY_INDEX = MINUTE_ROOT / "_minute_day_index.json"  # 2026-10-06 MP-1：与 data/build_minute_factors.py 共用的「日集合」rowid 水位旁路索引
AGG_DIR = _CACHE_DIR / "minute_agg"                        # 2026-10-06 MP-5：逐日聚合缓存（open_vol_share / kline_hammer_cnt）
_MIN_COLS = ["code", "trade_time", "open", "high", "low", "close", "volume"]
_DB_CHUNK = 300                                            # 单条 SQL 的 code 数上限（IN (...) 逐值走索引）
_AGG_CACHE_ON = os.environ.get("LWQUANT_MINUTE_AGG_CACHE", "1") != "0"   # 关缓存：=0（结果必须逐值一致）
_DB_DAYS_MEM = {}     # 进程内 {表名: set('YYYY-MM-DD')}
_PQ_DAYS_MEM = {}     # 进程内 {freq: set('YYYYMMDD')}


def _db_days(tbl: str) -> set:
    """minute.db 该表实际存在的日集合（'YYYY-MM-DD'）；任何异常 => 空 set（调用方退化）。

    2026-10-06 MP-1 性能修复：原实现每次运行都对 SELECT DISTINCT substr(trade_time,1,10)
      做全表扫描（minute_1m 1.28 亿行 186.6 s / minute_5m 0.39 亿行 85.2 s，见
      data/build_minute_factors.py::_minute_db_days 的实测），根因是 trade_time 不是任何索引的
      前导列（索引是 (code, trade_time)）=> 必然 SCAN。
      本函数复用 build_minute_factors 的 rowid 水位旁路索引缓存（同一 JSON 文件）：
        - SELECT MAX(rowid) 是 O(1)（走 b-tree 末端）；
        - 水位未变 => 直接读缓存（0 次全表扫描）；水位前进 => 只扫 rowid > 水位的尾巴；
        - 无缓存/水位异常 => 全量扫一次并落盘（原子替换）。
    """
    if tbl in _DB_DAYS_MEM:
        return _DB_DAYS_MEM[tbl]
    import json as _json
    import sqlite3
    out = set()
    if not MINUTE_DB.exists():
        _DB_DAYS_MEM[tbl] = out
        return out
    cache = {}
    if MINUTE_DAY_INDEX.exists():
        try:
            cache = _json.loads(MINUTE_DAY_INDEX.read_text(encoding="utf-8")) or {}
        except Exception:
            cache = {}
    changed = False
    try:
        con = sqlite3.connect("file:" + MINUTE_DB.as_posix() + "?mode=ro", uri=True, timeout=30)
    except Exception:
        _DB_DAYS_MEM[tbl] = out
        return out
    try:
        mx = con.execute("SELECT MAX(rowid) FROM " + tbl).fetchone()[0]
        ent = cache.get(tbl) or {}
        days = {str(x) for x in (ent.get("days") or [])}
        lo = ent.get("max_rowid")
        if mx is not None and days and lo is not None and int(lo) <= int(mx):
            if int(lo) < int(mx):
                rows = con.execute(
                    "SELECT DISTINCT substr(trade_time,1,10) FROM " + tbl + " WHERE rowid > ?",
                    (int(lo),)).fetchall()
                days |= {str(r[0]) for r in rows if r[0]}
                changed = True
            out = days
        else:
            rows = con.execute(
                "SELECT DISTINCT substr(trade_time,1,10) FROM " + tbl).fetchall()
            out = {str(r[0]) for r in rows if r[0]}
            changed = True
        if mx is not None:
            cache[tbl] = {"max_rowid": int(mx), "days": sorted(out)}
    except Exception:
        out = set()
    finally:
        try:
            con.close()
        except Exception:
            pass
    if changed and out:
        try:
            MINUTE_DAY_INDEX.parent.mkdir(parents=True, exist_ok=True)
            tmp = MINUTE_DAY_INDEX.with_name("." + MINUTE_DAY_INDEX.name + "." + str(os.getpid()) + ".tmp")
            tmp.write_text(_json.dumps(cache, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, MINUTE_DAY_INDEX)
        except Exception:
            pass
    _DB_DAYS_MEM[tbl] = out
    return out


def _parquet_days(freq: str) -> set:
    """本地单日 parquet 覆盖的日集合（'YYYYMMDD'）= 回填库 backfill/{freq}/*.parquet 并上供应商 {freq}_price_zip/*.zip 成员。

    2026-10-06 MP-3：日可用性判断不再碰 minute.db 全表扫描（见 _db_days）。
    """
    if freq in _PQ_DAYS_MEM:
        return _PQ_DAYS_MEM[freq]
    days = set()
    bf = MINUTE_BACKFILL / freq
    if bf.exists():
        try:
            days |= {p.stem for p in bf.glob("*.parquet")}
        except Exception:
            pass
    zp_dir = MINUTE_DOWNLOAD / (freq + "_price_zip")
    if zp_dir.exists():
        try:
            import zipfile
            for zp in sorted(zp_dir.glob("*.zip")):
                try:
                    with zipfile.ZipFile(zp) as zf:
                        days |= {n[:-8] for n in zf.namelist() if n.endswith(".parquet")}
                except Exception:
                    continue
        except Exception:
            pass
    days = {d for d in days if len(d) == 8 and d.isdigit()}
    _PQ_DAYS_MEM[freq] = days
    return days


def _pq_day(freq: str, d8: str) -> pd.DataFrame:
    """单日 parquet：先回填库（供应商未交付日），再供应商 zip（{freq}_price_zip/YYYY.zip 内 {d8}.parquet）。

    2026-10-06 MP-4（新增通道）：供应商 zip 本机只到 1m/2026-09-14、5m/2026-01-20，
      而 minute.db 也只到 1m/2026-09-14、5m/2026-09-16 => 09-15 起的当日分钟因子在旧实现里
      恒为 NaN。回填库 data/minute/backfill/{freq}/ 由 data/minute_backfill_astock.py 维护
      （与 build_minute_factors.py 同源），覆盖到 2026-09-30。
    """
    p = MINUTE_BACKFILL / freq / (d8 + ".parquet")
    if p.exists():
        try:
            return pd.read_parquet(p)
        except Exception:
            pass
    zp = MINUTE_DOWNLOAD / (freq + "_price_zip") / (d8[:4] + ".zip")
    if zp.exists():
        try:
            import io
            import zipfile
            with zipfile.ZipFile(zp) as zf:
                name = d8 + ".parquet"
                if name in zf.namelist():
                    return pd.read_parquet(io.BytesIO(zf.read(name)))
        except Exception:
            pass
    return pd.DataFrame()


def _read_minute_db(tbl: str, d8: str, keys=None) -> pd.DataFrame:
    """minute.db 单日（'YYYYMMDD'）读取；返回列 code/trade_time/open/high/low/close/volume。

    keys 给出时按主键 (code, trade_time) 逐块索引 seek：
        WHERE code IN (?,?,...) AND trade_time >= ? AND trade_time < ?
        EXPLAIN：SEARCH {tbl} USING INDEX sqlite_autoindex_{tbl}_1 (code=? AND trade_time>? AND trade_time<?)
    旧写法 WHERE substr(trade_time,1,10)=? 让索引完全失效（EXPLAIN = SCAN），
    实测单日 1m 173 s / 5m 77 s（26.8 GB 全表）——这正是 19:50 权威发布与
    LWQuant-FactorLifecycle 卡死数小时的直接原因（2026-10-06 MP-2）。
    keys=None（明确要当日全市场）保留旧写法，语义不变。
    """
    import sqlite3
    from datetime import date, timedelta
    cols = ",".join(_MIN_COLS)
    d_iso = d8[:4] + "-" + d8[4:6] + "-" + d8[6:8]
    try:
        d1 = (date(int(d8[:4]), int(d8[4:6]), int(d8[6:8])) + timedelta(days=1)).isoformat()
    except Exception:
        d1 = "9999-12-31"
    try:
        con = sqlite3.connect("file:" + MINUTE_DB.as_posix() + "?mode=ro", uri=True, timeout=30)
    except Exception:
        return pd.DataFrame()
    try:
        if keys is None:
            return pd.read_sql_query(
                "SELECT " + cols + " FROM " + tbl + " WHERE substr(trade_time,1,10)=?",
                con, params=(d_iso,))
        ks = [str(k) for k in dict.fromkeys(keys)]
        if not ks:
            return pd.DataFrame()
        frames = []
        for i in range(0, len(ks), _DB_CHUNK):
            chunk = ks[i:i + _DB_CHUNK]
            ph = ",".join(["?"] * len(chunk))
            frames.append(pd.read_sql_query(
                "SELECT " + cols + " FROM " + tbl + " WHERE code IN (" + ph + ") "
                "AND trade_time >= ? AND trade_time < ?",
                con, params=tuple(chunk) + (d_iso, d1)))
        return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    except Exception:
        return pd.DataFrame()
    finally:
        try:
            con.close()
        except Exception:
            pass


def _read_minute(freq: str, d: str, keys=None) -> pd.DataFrame:
    """读某交易日分钟数据：minute.db（该日在库）=> 回填库 parquet => 供应商 zip。

    d: 'YYYY-MM-DD' 或 'YYYYMMDD'；返回列 code/trade_time/open/high/low/close/volume
    无数据 => 空 DataFrame（不臆造）。
    keys: 限定股票；给出时 db 走 (code,trade_time) 索引、parquet 读入后同口径过滤
          （旧实现忽略 keys 先读全市场再 reindex，是 1.28 亿行全扫的另一半原因）。

    2026-10-06 MP-2 修复要点：(1) db 按 code 走索引（不再 substr 全扫）；
      (2) 用 _db_days 的日集合守卫（该日不在库 => 直接跳过，不再花 77~173 s 得出 0 行）；
      (3) 新增回填库单日 parquet 通道（补 2026-09-15 起供应商 zip 的空档）。
    """
    d8 = str(d).replace("-", "")
    d_iso = d8[:4] + "-" + d8[4:6] + "-" + d8[6:8]
    tbl = "minute_5m" if freq == "5m" else "minute_1m"
    if MINUTE_DB.exists() and d_iso in _db_days(tbl):
        df = _read_minute_db(tbl, d8, keys)
        if len(df):
            return df
    df = _pq_day(freq, d8)
    if len(df):
        if keys is not None and "code" in df.columns:
            df = df[df["code"].astype(str).isin({str(k) for k in keys})]
        keep = [c for c in _MIN_COLS if c in df.columns]
        if len(df):
            return df[keep] if keep else df
    return pd.DataFrame()


def _minute_days(panel, freq: str) -> list:
    """面板日期 交 本地分钟可用日（回填库/供应商 zip 单日 parquet 并上 minute.db 日集合）。

    2026-10-06 MP-3：三条日集合来源都可廉价枚举（目录/zip 成员列表 + rowid 水位缓存），
      不再执行旧的 SELECT DISTINCT substr(trade_time,1,10) 全表扫描（1m 186.6 s / 5m 85.2 s）。
    """
    days = [str(i)[:10].replace("-", "") for i in panel["close"].index]
    tbl = "minute_5m" if freq == "5m" else "minute_1m"
    have = _parquet_days(freq) | {str(x).replace("-", "") for x in _db_days(tbl)}
    return [d for d in days if d in have]


def _open_vol_share_series(df: pd.DataFrame) -> pd.Series:
    """单日全市场  Series(code  开盘30分钟量占比)：9:31~10:00 成交量 / 全天成交量"""
    if df.empty or "volume" not in df.columns:
        return pd.Series(dtype=float)
    d = df.copy()
    d["hm"] = d["trade_time"].astype(str).str[-8:-3]      # 'HH:MM'
    am = d[(d["hm"] >= "09:31") & (d["hm"] <= "10:00")]
    tot = d.groupby("code")["volume"].sum()
    first = am.groupby("code")["volume"].sum().reindex(tot.index).fillna(0.0)
    out = first / tot.replace(0, np.nan)
    return out.astype(float)


def _hammer_cnt_series(df: pd.DataFrame) -> pd.Series:
    """单日全市场  Series(code  5m 锤子线计数）

    锤子线定义（下影主导的止跌形态）：下影 >= 2实体 且 上影 <= 0.5实体 且 实体 > 0
    """
    if df.empty or not {"open", "high", "low", "close"}.issubset(df.columns):
        return pd.Series(dtype=float)
    d = df.dropna(subset=["open", "high", "low", "close"]).copy()
    body = (d["close"] - d["open"]).abs()
    upper = d["high"] - d[["open", "close"]].max(axis=1)
    lower = d[["open", "close"]].min(axis=1) - d["low"]
    hit = (body > 0) & (lower >= 2.0 * body) & (upper <= 0.5 * body)
    return d.assign(_hit=hit.astype(float)).groupby("code")["_hit"].sum()


def _source_key(freq: str, d8: str) -> str:
    """该日分钟数据的来源指纹（聚合缓存失效用）：db / 回填 parquet / zip 的 大小+纳秒 mtime。"""
    tbl = "minute_5m" if freq == "5m" else "minute_1m"
    d_iso = d8[:4] + "-" + d8[4:6] + "-" + d8[6:8]

    def _st(kind, p):
        try:
            s = p.stat()
            return kind + ":" + str(int(s.st_size)) + ":" + str(int(s.st_mtime_ns))
        except Exception:
            return kind + ":?"

    if MINUTE_DB.exists() and d_iso in _db_days(tbl):
        return _st("db", MINUTE_DB)
    p = MINUTE_BACKFILL / freq / (d8 + ".parquet")
    if p.exists():
        return _st("bf", p)
    zp = MINUTE_DOWNLOAD / (freq + "_price_zip") / (d8[:4] + ".zip")
    if zp.exists():
        return _st("zip", zp)
    return "none"


def _agg_path(name: str) -> Path:
    return AGG_DIR / (name + ".parquet")


def _agg_load(name: str) -> dict:
    """读逐日聚合缓存 => {d8: ({code: value}, 来源指纹)}；文件不存在/损坏 => {}。"""
    p = _agg_path(name)
    if not _AGG_CACHE_ON or not p.exists():
        return {}
    try:
        df = pd.read_parquet(p)
        out = {}
        for day, g in df.groupby("date", sort=False):
            stamp = str(g["src"].iloc[0]) if "src" in g.columns else ""
            out[str(day)] = (dict(zip(g["code"].astype(str), g["value"].astype(float))), stamp)
        return out
    except Exception:
        return {}


def _agg_save_merge(name: str, rows: list) -> None:
    """把本次新算的 rows 合并进缓存（整表原子重写；缓存里同日期旧行被替换）。失败静默（缓存不是正确性依赖）。"""
    if not _AGG_CACHE_ON or not rows:
        return
    days = {r[0] for r in rows}
    try:
        frames = []
        p = _agg_path(name)
        if p.exists():
            try:
                old = pd.read_parquet(p)
                if len(old):
                    frames.append(old[~old["date"].astype(str).isin(days)])
            except Exception:
                pass
        new = pd.DataFrame(rows, columns=["date", "code", "value", "src"])
        new["value"] = pd.to_numeric(new["value"], errors="coerce")
        frames.append(new)
        df = pd.concat(frames, ignore_index=True)
        AGG_DIR.mkdir(parents=True, exist_ok=True)
        tmp = AGG_DIR / ("." + name + "." + str(os.getpid()) + ".tmp")
        df.to_parquet(tmp, index=False)
        os.replace(tmp, p)
    except Exception:
        pass


def _minute_series(name: str, freq: str, d8: str, codes, cache: dict, compute):
    """单日单因子：命中逐日聚合缓存 => 直接返回；否则读分钟数据算。

    返回 (Series(index=code) 或 None, fresh_rows)。fresh_rows = [(d8, code, value, src), ...]
    为该日全部所需 code（含 NaN）的整行，供写回缓存（这样下次即可判定「整日命中」）。
    """
    if codes is not None and cache:
        got = cache.get(d8)
        if got:
            vals, stamp = got
            if set(str(c) for c in codes) <= set(vals) and stamp == _source_key(freq, d8):
                return pd.Series(vals).reindex([str(c) for c in codes]), []
    df = _read_minute(freq, d8, keys=codes)
    if df.empty:
        return None, []
    s = compute(df)
    if s is None or not len(s):
        return None, []
    if codes is None:
        return s, []
    s = s.reindex([str(c) for c in codes])
    src = _source_key(freq, d8)
    rows = [(d8, str(c), (None if pd.isna(v) else float(v)), src) for c, v in s.items()]
    return s, rows


def minute_family(days, codes=None, freq_1m="1m", freq_5m="5m") -> dict:
    """按日聚合分钟数据 => {因子名: DataFrame(index=日期, columns=code)}

    days: 交易日列表（'YYYY-MM-DD'/'YYYYMMDD'）；codes: 限定股票（None=当日全部）
    缺失日/缺失股票 => NaN（显式，不臆造）。

    2026-10-06 MP-5：codes 给出时启用逐日聚合缓存 data/cache/minute_agg/{因子}.parquet
      （列 date/code/value/src；src=_source_key 来源指纹）：
        - 命中（该日所需 code 齐全 + 指纹一致）=> 直接取缓存，不再读分钟数据；
        - 未命中 => 读当日分钟数据算聚合，并把「该日 x 全部 codes」整行（含 NaN）写回；
        - 源数据被更新（指纹变化）=> 该日自动重算；
        - 缓存只影响速度：env LWQUANT_MINUTE_AGG_CACHE=0 关闭后结果必须逐值一致（已实测）。
    """
    use_cache = bool(codes) and _AGG_CACHE_ON
    c1 = _agg_load("open_vol_share") if use_cache else {}
    c5 = _agg_load("kline_hammer_cnt") if use_cache else {}
    ovs_rows, ham_rows, idx = {}, {}, []
    fresh1, fresh5 = [], []
    for d in days:
        d8 = str(d).replace("-", "")
        s1, r1 = _minute_series("open_vol_share", freq_1m, d8, codes, c1, _open_vol_share_series)
        if s1 is not None and len(s1):
            ovs_rows[d8] = s1
            fresh1.extend(r1)
        s5, r5 = _minute_series("kline_hammer_cnt", freq_5m, d8, codes, c5, _hammer_cnt_series)
        if s5 is not None and len(s5):
            ham_rows[d8] = s5
            fresh5.extend(r5)
        if d8 in ovs_rows or d8 in ham_rows:
            idx.append(d8)
    if fresh1:
        _agg_save_merge("open_vol_share", fresh1)
    if fresh5:
        _agg_save_merge("kline_hammer_cnt", fresh5)
    out = {}
    if ovs_rows:
        out["open_vol_share"] = pd.DataFrame(ovs_rows).T.sort_index()
    if ham_rows:
        out["kline_hammer_cnt"] = pd.DataFrame(ham_rows).T.sort_index()
    return out


def f_open_vol_share(panel):
    """开盘 30 分钟成交量占全天比例（minute_1m 逐日聚合；本地无该日  全 NaN）"""
    days = _minute_days(panel, "1m")
    codes = list(panel["close"].columns)
    got = minute_family(days, codes=codes).get("open_vol_share")
    idx = [str(i)[:10].replace("-", "") for i in panel["close"].index]
    if got is None:
        return pd.DataFrame(index=panel["close"].index, columns=codes, dtype=float)
    return got.reindex(idx).set_axis(panel["close"].index, axis=0)


def f_kline_hammer_cnt(panel):
    """5m 锤子线计数（minute_5m 逐日聚合；本地无该日  全 NaN）"""
    days = _minute_days(panel, "5m")
    codes = list(panel["close"].columns)
    got = minute_family(days, codes=codes).get("kline_hammer_cnt")
    idx = [str(i)[:10].replace("-", "") for i in panel["close"].index]
    if got is None:
        return pd.DataFrame(index=panel["close"].index, columns=codes, dtype=float)
    return got.reindex(idx).set_axis(panel["close"].index, axis=0)


FACTORS = {
    "lowvol": f_lowvol, "std20": f_std20, "max_ret20": f_max_ret20, "skew20": f_skew20,
    "reversal20": f_reversal20, "turnover": f_turnover, "turn_mid_prox": f_turn_mid_prox,
    "amihud": f_amihud, "sentiment": f_sentiment, "open_prem_20": f_open_prem_20,
    "open_vol_share": f_open_vol_share, "kline_hammer_cnt": f_kline_hammer_cnt,
}


def compute_one(name: str, panel) -> pd.DataFrame:
    fn = FACTORS.get(name)
    if fn is None:
        raise KeyError(f"ext_signal_fallback 无因子 {name}")
    out = fn(panel)
    return out.astype(float) if isinstance(out, pd.DataFrame) else out


def compute_family(panel, names=None, as_dict=False):
    """批量计算  {因子名: DataFrame(日期股票)}；as_dict=False 时返回等价的长表

    返回 dict 与 factors/alpha191/engine.build_panel 的 panel 约定一致（引擎可直接消费）。
    """
    names = names or LOCALLY_COMPUTABLE
    outs = {}
    for n in names:
        try:
            outs[n] = compute_one(n, panel)
        except Exception:
            outs[n] = None
    outs = {k: v for k, v in outs.items() if v is not None}
    if as_dict:
        return outs
    # 长表：MultiIndex(因子, 股票)
    return pd.concat(outs, axis=1, keys=list(outs.keys())) if outs else pd.DataFrame()


def register_into_registry(force: bool = False):
    """把 12 个因子登记进 factor_pool.db（幂等；用于生命周期/健康体检）"""
    from factors.pool.registry import FactorRegistry
    reg = FactorRegistry()
    cur = {r["name"] for r in reg.list_factors()}
    n = 0
    for name, d in DIRECTIONS.items():
        if name in cur and not force:
            continue
        reg.register(name=name, family="量价", kind="cross_sectional",
                     source=f"factors/ext_signal_fallback.py（本地兜底，needs={NEEDS[name]}）",
                     freq="daily", direction=int(d),
                     note=f"外部因子池信号因子本地兜底；数据依赖={NEEDS[name]}")
        n += 1
    return n


if __name__ == "__main__":
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from factors.alpha191.engine import build_panel
    p = build_panel(sample_n=60, start="2024-01-01")
    fam = compute_family(p, as_dict=True)
    print(f"本地兜底因子：{len(fam)} 个")
    for k, v in fam.items():
        print(f"  {k:<16} shape={v.shape} 非空率={v.notna().mean().mean():.2%}  末值样本={v.iloc[-1].dropna().round(4).head(3).tolist()}")
    print(f"\n注册 {register_into_registry()} 条")
