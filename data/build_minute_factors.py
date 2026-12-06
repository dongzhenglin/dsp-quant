# -*- coding: utf-8 -*-
"""data/build_minute_factors.py  分钟因子产物本地生成器（2026-09-14 新增）

背景：决策链「分钟数据」环节检查两份**因子产物**（不是原始分钟数据）：
   data/minute/kline5m_factors.parquet     5 分钟 K 线形态/波动因子
   data/minute/intraday_factors_v2.parquet 1 分钟日内量价因子
本开源包原先**不含生成器**（docs/分钟数据接入说明.md 明示），于是原始分钟数据就绪后
该环节长期停在「待生成」。本模块用**本地已有原始分钟数据**补齐这两份产物。

数据源（逐日择优选源：覆盖数多者优先，同覆盖取 DB）：
  1) data/cache/minute.db  表 minute_5m（近期全市场 5200+ 只满覆盖）/ minute_1m（仅 ~300 只）
  2) data/minute/download/5m_price_zip/YYYY.zip   每日 parquet（2025-2026 约 1900-2070 只）
  3) data/minute/download/1m_price_zip/YYYY.zip   每日 parquet（近期约 1800-2000 只）
  4) data/minute/backfill/{1m,5m}/YYYYMMDD.parquet ★2026-09-15 新增：供应商当日未交付时的
     独立源回填（data/minute_backfill_astock.py 产出，腾讯/新浪/mootdx）。只在**供应商缺席的
     日子**存在 → 与 1)~3) 无重叠，不存在「回填数据覆盖权威数据」的风险。
  5) data/cache/bars.db 的 preclose（PIT：开盘前已知） 供 open_gap / intraday_range 归一

输出（固定文件名，消费者硬依赖）：
  code, date, kline_*（8 因子）+ n_bars_5m
  code, date, intraday_*/open_*/tail_* 等（16 因子）+ n_bars_1m

公式说明（上游私有管道不可得，本实现为**本地明确定义版**；上游产物就位后同名字段可覆盖）：
  基准：preclose 来自 bars.db(qfq)；o0=首根 open，cN=末根 close，hi/lo=当日最高/最低
  1 分钟族：
    open_gap        = o0/preclose - 1                 开盘缺口（缺口动量）
    intraday_range  = (hi-lo)/preclose                日内振幅（FRC 排雷：越大越危险）
    close_to_high   = cN/hi - 1                       收盘相对日内高点（动量族）
    open30_ret      = close@10:00/o0 - 1              开盘 30 分钟收益
    head60_ret      = close@10:30/o0 - 1              首小时收益
    first_half_ret  = close@11:30/o0 - 1              上午收益
    pm_ret          = cN/open@13:01 - 1               下午收益
    close30_ret     = cN/close@14:30 - 1              尾盘 30 分钟收益
    tail60_ret      = cN/close@14:00 - 1              尾盘 60 分钟收益
    open_vol_share  = 09:31-10:00 量/全日量            开盘量占比（低换手族，direction=-1）
    tail_vol_share  = 14:31-15:00 量/全日量            尾盘量占比
    am_pm_ratio     = 上午量/下午量                    情绪透支（FRC 排雷）
    tail_vol_gain   = tail60_ret  tail_vol_share      尾盘放量拉升=诱多（FRC 排雷）
    vshape          = cN/lo - 1                        日内 V 型反转强度（自最低点收复幅度）
    strong_close_quiet_open = (cN/hi)  (1 - open_vol_share)   强收盘 + 静开盘（动量）
    open_vol_30m    = 开盘 30 分钟成交量（原始量，便于复核）
  5 分钟族（形态按经典定义：实体 |c-o|，上影 hi-max(o,c)，下影 min(o,c)-lo）：
    kline_hammer_cnt   锤子线根数（下影2实体 且 上影实体）
    kline_doji_cnt     十字星根数（实体10%(hi-lo)）
    kline_shooting_cnt 射击之星根数（上影2实体 且 下影实体）
    kline_bear_streak  最长连续阴线根数（close<open）
    kline_5m_std       5 分钟收益标准差（FRC 排雷）
    kline_ret_skew     5 分钟收益偏度
    kline_mom_ratio    (1+后半段收益)/(1+前半段收益)，截断 0.1~10
    kline_last_5m      最后一根 5 分钟收益（close/open-1）

用法：
  python data/build_minute_factors.py                 # 最近 60 个交易日（增量合并）
  python data/build_minute_factors.py --days 5        # 日链用（快、幂等）
  python data/build_minute_factors.py --status        # 只看产物状态
"""
import argparse
import glob
import io
import os
import re
import sqlite3
import sys
import zipfile
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import numpy as np
import pandas as pd
from data.ro_connect import connect_ro  # noqa: E402  ★只读连接统一入口（含 -wal/文件头守卫）

try:
    from data.cache import CACHE_DIR as _CACHE_DIR
except Exception:
    _CACHE_DIR = BASE / "data" / "cache"

MINUTE_DIR = _CACHE_DIR.parent / "minute"
ZIP_1M = MINUTE_DIR / "download" / "1m_price_zip"
ZIP_5M = MINUTE_DIR / "download" / "5m_price_zip"
INCR_DIR = MINUTE_DIR / "incr_parquet"
# ★2026-09-15：独立源回填库（供应商当日未交付时由 data/minute_backfill_astock.py 补齐）
BF_1M = MINUTE_DIR / "backfill" / "1m"
BF_5M = MINUTE_DIR / "backfill" / "5m"
MIN_DB = _CACHE_DIR / "minute.db"
BARS_DB = _CACHE_DIR / "bars.db"
TRADING_CAL_DB = _CACHE_DIR / "sector.db"      # 权威交易日历（trading_calendar）所在库
OUT_K5 = MINUTE_DIR / "kline5m_factors.parquet"
OUT_I1 = MINUTE_DIR / "intraday_factors_v2.parquet"
# ★2026-10-03：minute.db「日集合」旁路缓存（性能修复，见 _minute_db_days 的 docstring）
DAY_INDEX_JSON = MINUTE_DIR / "_minute_day_index.json"

K5_FACTORS = ["kline_hammer_cnt", "kline_doji_cnt", "kline_shooting_cnt", "kline_bear_streak",
              "kline_5m_std", "kline_ret_skew", "kline_mom_ratio", "kline_last_5m"]
I1_FACTORS = ["open_gap", "intraday_range", "close_to_high", "open30_ret", "head60_ret",
              "first_half_ret", "pm_ret", "close30_ret", "tail60_ret", "open_vol_share",
              "tail_vol_share", "am_pm_ratio", "tail_vol_gain", "vshape",
              "strong_close_quiet_open", "open_vol_30m"]


def log(msg):
    print("[%s] %s" % (datetime.now().strftime("%H:%M:%S"), msg), flush=True)


# ============================================================
# 原始数据读取
# ============================================================
def _norm(df):
    """统一列名/时间格式/排序（zip 与 DB 同口径）"""
    if df is None or len(df) == 0:
        return pd.DataFrame()
    if "vol" not in df.columns and "volume" in df.columns:
        df = df.rename(columns={"volume": "vol"})
    if "vol" not in df.columns:
        df["vol"] = 0.0
    df["trade_time"] = df["trade_time"].astype(str)
    for c in ("open", "high", "low", "close", "vol"):
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df.dropna(subset=["code", "trade_time", "close"])
    df["code"] = df["code"].astype(str).str.upper()
    return df[["code", "trade_time", "open", "high", "low", "close", "vol"]] \
        .sort_values(["code", "trade_time"]).reset_index(drop=True)


def _zip_day(kind, day8):
    root = ZIP_1M if kind == "1m" else ZIP_5M
    zp = root / (day8[:4] + ".zip")
    if not zp.exists():
        return pd.DataFrame()
    try:
        with zipfile.ZipFile(zp) as z:
            name = day8 + ".parquet"
            if name not in z.namelist():
                return pd.DataFrame()
            return _norm(pd.read_parquet(io.BytesIO(z.read(name))))
    except Exception as e:
        log("  [警告] %s zip %s 读取失败: %s" % (kind, day8, str(e)[:60]))
        return pd.DataFrame()


def _minute_db_days():
    """minute.db 里实际存在的「日集合」：{表名: set('YYYY-MM-DD')}。

    ★2026-10-03 性能修复（原实现每次运行都做两次全表扫描）：
      原 `candidate_days()` 与 `_db_day()` 各自对 `minute.db` 跑
      `SELECT DISTINCT substr(trade_time,1,10)` / `WHERE trade_time LIKE '2026-09-30 %'`。
      `trade_time` **不是任何索引的前导列**（索引是 (code,trade_time)），所以每次都退化成
      全表扫描。本机实测（2026-10-03）：
        · `DISTINCT substr(...) FROM minute_1m`（1.27 亿行）  **186.6 s**
        · `DISTINCT substr(...) FROM minute_5m`（0.39 亿行）  ** 85.2 s**
        · `_db_day()` 的 `LIKE 'YYYY-MM-DD %'` 单次      **1m 173 s / 5m 77 s**
      而 `load_day()` 每天对两个周期各调一次 → **单日 ≈250 s**，12 天就要 50 分钟。

    本函数改为「按 rowid 水位缓存的旁路日索引」：
      · `SELECT MAX(rowid)` 在 rowid 表上是 **O(1)**（实测 0.000 s，走 b-tree 末端）；
      · 把 (表名 → max_rowid) 与当时的日集合写进 `data/minute/_minute_day_index.json`；
      · 命中（max_rowid 未变）→ 直接读缓存，**0 次全表扫描**；
      · 未命中（有新数据 append）→ **只扫新增尾巴** `WHERE rowid > ?` 增量并入，
        再落盘。只有首次（无缓存）才付一次全量扫描。
    返回 `{表名: set(日)}`；任何异常 → 返回空 dict（调用方回退到保守路径，不改变行为）。
    """
    import json as _json
    out = {}
    cache = {}
    if DAY_INDEX_JSON.exists():
        try:
            cache = _json.loads(DAY_INDEX_JSON.read_text(encoding="utf-8")) or {}
        except Exception:
            cache = {}
    if not MIN_DB.exists():
        return out
    changed = False
    try:
        con = connect_ro(MIN_DB, timeout=30)
    except Exception:
        return out
    try:
        for table in ("minute_1m", "minute_5m"):
            try:
                mx = con.execute("SELECT MAX(rowid) FROM %s" % table).fetchone()[0]
            except Exception:
                continue
            if mx is None:
                out[table] = set()
                continue
            ent = cache.get(table) or {}
            days = set(ent.get("days") or [])
            lo = ent.get("max_rowid")
            if lo is not None and int(lo) <= int(mx) and days:
                # 增量：只扫 rowid 水位之后的尾巴
                if int(lo) < int(mx):
                    try:
                        rows = con.execute(
                            "SELECT DISTINCT substr(trade_time,1,10) FROM %s WHERE rowid > ?"
                            % table, (int(lo),)).fetchall()
                        days |= {str(r[0]) for r in rows if r[0]}
                        changed = True
                    except Exception:
                        pass
            else:
                # 首次（无缓存）或水位异常 → 全量扫一次
                rows = con.execute(
                    "SELECT DISTINCT substr(trade_time,1,10) FROM %s" % table).fetchall()
                days = {str(r[0]) for r in rows if r[0]}
                changed = True
            out[table] = days
            cache[table] = {"max_rowid": int(mx), "days": sorted(days)}
    finally:
        con.close()
    if changed:
        try:
            DAY_INDEX_JSON.parent.mkdir(parents=True, exist_ok=True)
            DAY_INDEX_JSON.write_text(_json.dumps(cache, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass
    return out


def _db_day(table, day8, day_set=None):
    """minute.db 单日。

    ★2026-10-03：加「日集合守卫」——该日不在 minute.db 里时**直接返回空，不扫描**。
    原实现对不在库里的日期（如 2026-09-30 之于 minute_5m，其 max 只到 2026-09-16）
    也要付一次全表扫描（实测 5m 77 s）才得出「0 行」。
    """
    if not MIN_DB.exists():
        return pd.DataFrame()
    d_iso = "%s-%s-%s" % (day8[:4], day8[4:6], day8[6:])
    if day_set is not None and d_iso not in day_set:
        return pd.DataFrame()
    try:
        con = connect_ro(MIN_DB, timeout=5)
        df = pd.read_sql_query(
            "SELECT code, trade_time, open, high, low, close, volume AS vol "
            "FROM %s WHERE trade_time LIKE ?" % table, con, params=(d_iso + " %",))
        con.close()
        return _norm(df)
    except Exception:
        return pd.DataFrame()


def _bf_day(kind, day8):
    """★2026-09-15：回填库单日（供应商当日未交付时的独立源补齐）"""
    p = (BF_1M if kind == "1m" else BF_5M) / ("%s.parquet" % day8)
    if not p.exists():
        return pd.DataFrame()
    try:
        return _norm(pd.read_parquet(p))
    except Exception as e:
        log("  [警告] %s 回填 %s 读取失败: %s" % (kind, day8, str(e)[:60]))
        return pd.DataFrame()


_CODE_MAP_CACHE = {}


def _bar_code_map():
    """{6 位代码: '000001.SZ'}（来自 bars.db 的**后缀式**标的清单，进程内缓存）。

    ★用途：各分钟载体的代码写法不一致——供应商 zip 用后缀式 `000001.SZ`、
      `backfill/` 用裸码 `000001`。并集去重若按原字符串比对，同一只票会被当成两个，
      **产生重复计数**（实测 2026-09-03 因子 12,896 行 vs 真实 6,772 只；09-16 也有 781 条重复）。
      故并集前先用本表把裸码归一成后缀式。
    只收 `^\\d{6}\\.(SZ|SH|BJ)$` 形式，跳过 `daily_bar` 里 `SH.000001` 这类指数伪行的前缀式，
      避免把上证指数与平安银行混为一谈。
    """
    if _CODE_MAP_CACHE:
        return _CODE_MAP_CACHE
    m = {}
    try:
        # ★R46：原硬写 immutable（bars.db 是 WAL 库，会静默漏读未 checkpoint 的 -wal）⇒ 统一入口
        con = connect_ro(BARS_DB, timeout=10)
        for (c,) in con.execute("SELECT DISTINCT code FROM daily_bar"):
            c = str(c).upper()
            if len(c) == 9 and c[6] == "." and c[:6].isdigit() and c[7:] in ("SZ", "SH", "BJ"):
                m.setdefault(c[:6], c)
        con.close()
    except Exception:
        pass
    _CODE_MAP_CACHE.update(m)
    return _CODE_MAP_CACHE


def _norm_code(c) -> str:
    c = str(c).upper()
    if "." in c:
        return c
    return _bar_code_map().get(c, c)


def _union_sources(frames):
    """把多源按 (code, trade_time) 去重合并：**先出现的源优先**（权威序 db > zip > backfill）。

    ★2026-10-04 修复「择一取最宽源」造成的覆盖损失：各源的**面板不同**（供应商 zip 是全市场
      但不含北交所；同花顺补的恰好只有北交所/三板）⇒ 只取最宽的那个会**整片丢掉另一源的独有代码**。
      实测：`2026-09-14` zip 5,218 只 与 backfill(同花顺) 1,000 只 **交集为 0**，
      择一取宽 ⇒ 1,000 只北交所代码全部不参与因子（另测 08-03~09-11 每日损失 3~79 只）。
      改为并集后，重复键保留**高优先级源**的行（数值不会被低优先级源改写）。

    ★2026-10-05 修上一步的副作用：去重键改为 **归一化后的 (code, trade_time)**。
      原实现按 `code` 原字符串比对，而各载体写法不同（zip 后缀式 / backfill 裸码）
      ⇒ 同一只票两遍，**重复计数**（实测 09-03：12,896 行 vs 真实 6,772 只）。
      现在先把 code 归一成后缀式（`_norm_code`）、再按归一化键去重，且**输出统一为后缀式**。
    """
    frames = [f for f in frames if f is not None and len(f)]
    if not frames:
        return pd.DataFrame()
    if len(frames) == 1:
        f = frames[0].copy()
        f["code"] = f["code"].map(_norm_code)
        return f
    out = pd.concat(frames, ignore_index=True)
    out["code"] = out["code"].map(_norm_code)
    # 二次归一（数据驱动，无需前缀规则）：同一 6 位代码里既有裸码又有后缀式时，统一取后缀式。
    #   bars.db 映射表只覆盖股票（5,894 个）；基金/债券等不在表里，裸码会残留，
    #   实测 2026-09-03 的 5m 还剩 629 个这种"裸+后缀"并存 ⇒ 用同帧内的后缀式兜底。
    _has_suf = out["code"].str.contains(r"\.", regex=True)
    if not _has_suf.all():
        _suf_map = {c[:6]: c for c in out.loc[_has_suf, "code"].unique()}
        out.loc[~_has_suf, "code"] = out.loc[~_has_suf, "code"].map(
            lambda c: _suf_map.get(c[:6], c))
    # ★2026-10-05：只保留**个股**代码。供应商 zip 里混入了 204 个同花顺内部指数码
    #   （`1A0001.THS` 等，backfill/1m 实测 737,460 行），会一路流进因子产物、把指数当股票算因子。
    #   判据来自 config/data_schema.yaml 的 code_policy（单一事实来源），不在此硬编码。
    try:
        sys.path.insert(0, str(BASE))
        from data.schema_registry import stock_code_regex
        rx = stock_code_regex()
        out = out[out["code"].map(lambda c: bool(rx.match(str(c))))]
    except Exception:
        pass
    # keep="first" + 输入已按权威序排列 ⇒ 高优先级源胜出
    out = out.drop_duplicates(subset=["code", "trade_time"], keep="first")
    return out.sort_values(["code", "trade_time"]).reset_index(drop=True)


def load_day(kind, day8, min_codes, db_days=None):
    """单日分钟数据（DB/zip/回填 **并集**） (df, 源标签)

    ★2026-10-03 两处修复：
      ① **先看文件源，别无条件扫库**：原实现第一行就 `_db_day()`（全表扫描 1m 173 s / 5m 77 s），
         而 zip / 回填库都是「读一个文件」的量级。实测单日因此白付 ≈250 s，12 天要 50 分钟。
      ② **同一日取覆盖最宽的源**（原逻辑 `if n_db >= min_codes and n_db >= n_zp: return db`
         会在「minute.db 只有 781 只、回填库有 5,543 只」时选前者 —— 实测 2026-09-16 5m 就是这样，
         因子样本量被砍到 1/7）。现在按股票数取最大者，同数时按 db > zip > backfill 的权威序。

    ★2026-10-04 再进一步：**由「择一」改为「并集」**。见 `_union_sources` 的 docstring——
      各源面板不同（zip 全市场但不含北交所；同花顺只有北交所/三板），择一会整片丢代码
      （实测 2026-09-14 丢 1,000 只）。并集按权威序去重，数值不被低优先级源改写。
      文件源已达标时依然**完全不碰 minute.db**（性能修复不变）。
    """
    table = "minute_1m" if kind == "1m" else "minute_5m"
    zp = _zip_day(kind, day8)
    bf = _bf_day(kind, day8)
    n_zp = zp["code"].nunique() if len(zp) else 0
    n_bf = bf["code"].nunique() if len(bf) else 0
    # 文件源已达标 → **完全不碰 minute.db**（这是性能修复的关键）
    if max(n_zp, n_bf) >= max(int(min_codes), 1):
        uni = _union_sources([zp, bf])
        n_u = uni["code"].nunique() if len(uni) else 0
        return uni, "zip(%d)+backfill(%d)=%d" % (n_zp, n_bf, n_u)
    db = _db_day(table, day8, (db_days or {}).get(table))
    n_db = db["code"].nunique() if len(db) else 0
    uni = _union_sources([db, zp, bf])
    n_u = uni["code"].nunique() if len(uni) else 0
    if not n_u:
        return pd.DataFrame(), "backfill(0)"
    return uni, "db(%d)+zip(%d)+backfill(%d)=%d" % (n_db, n_zp, n_bf, n_u)


def load_preclose_map(days):
    """一次性取多日 preclose（bars.db qfq） {day8: Series(codepreclose)}

    性能：逐日单查 60 次会各扫一遍库（~2 分钟）；合并成一次 IN 查询  秒级。
    """
    out = {}
    if not days:
        return out
    dl = ["%s-%s-%s" % (d[:4], d[4:6], d[6:]) for d in days]
    try:
        con = connect_ro(BARS_DB, timeout=10)
        q = ("SELECT date, code, preclose FROM daily_bar WHERE adjust='qfq' AND date IN (%s)"
             % ",".join("?" * len(dl)))
        rows = con.execute(q, dl).fetchall()
        con.close()
        for d, code, pre in rows:
            if pre is None:
                continue
            key = str(d).replace("-", "")
            out.setdefault(key, {})[str(code).upper()] = float(pre)
    except Exception:
        pass
    return {k: pd.Series(v) for k, v in out.items()}


def _trading_days_tail(n, latest_td):
    """最近 n 个交易日（优先 sector.db::trading_calendar —— 13,070 行、毫秒级）。

    ★2026-10-03 性能修复：原实现用
      `SELECT DISTINCT date FROM daily_bar WHERE date<=? ORDER BY date DESC LIMIT 120`
      —— `date` 不是任何索引的前导列（索引为 (code,date,adjust)）→ **38,857,311 行全表扫描**，
      实测 **46.3 s**（每次运行都付）。而 `sector.db::trading_calendar` 是本仓库的**权威日历**
      （已实测与 bars.db 的交易日集合 2000+ 双向零差异，见 AGENTS.md），13,070 行、毫秒级。
    取不到日历时回退到原 bars.db 查询（行为不变）。
    """
    try:
        con = connect_ro(TRADING_CAL_DB, timeout=10)
        rows = con.execute(
            "SELECT DISTINCT date FROM trading_calendar WHERE is_trading_day=1 AND date<=? "
            "ORDER BY date DESC LIMIT ?",
            ((latest_td or "99991231").replace("-", ""), int(n))).fetchall()
        con.close()
        if rows:
            return [str(r[0]).replace("-", "")[:8] for r in rows]
    except Exception:
        pass
    try:                                   # 回退：原 bars.db 路径
        con = connect_ro(BARS_DB, timeout=5)
        rows = con.execute(
            "SELECT DISTINCT date FROM daily_bar WHERE date<=? ORDER BY date DESC LIMIT ?",
            (latest_td or "9999-12-31", int(n))).fetchall()
        con.close()
        return [str(r[0]).replace("-", "") for r in rows]
    except Exception:
        return []


def candidate_days(days, latest_td):
    """候选交易日（升序）：交易日历  zip 日  backfill 日  minute.db 日，均 ≤ 最新交易日"""
    out = set()
    # ★2026-10-03：原为 bars.db 全表扫描（46.3 s）→ 改读权威且极小的 trading_calendar
    out.update(_trading_days_tail(max(days * 3, 120), latest_td))
    for root in (ZIP_1M, ZIP_5M, BF_1M, BF_5M):        # ★2026-09-15 含回填库
        for zp in glob.glob(str(root / "*.zip")):
            try:
                with zipfile.ZipFile(zp) as z:
                    out.update(n[:-8] for n in z.namelist() if n.endswith(".parquet"))
            except Exception:
                continue
        for pq in glob.glob(str(root / "*.parquet")):  # 回填库为散 parquet（非 zip）
            out.add(Path(pq).stem)
    if MIN_DB.exists():
        # ★2026-10-03：改用带 rowid 水位缓存的 _minute_db_days()——原实现每次都全表扫描
        #   minute_1m(1.27亿行, 186.6s) + minute_5m(0.39亿行, 85.2s)。
        for _tab, _days in (_minute_db_days() or {}).items():
            out.update(str(d)[:10].replace("-", "") for d in _days)
    ds = sorted((d for d in out if re.fullmatch(r"\d{8}", d)))
    if latest_td:
        lt = str(latest_td).replace("-", "")
        ds = [d for d in ds if d <= lt]
    return ds[-days:]


# ============================================================
# 因子计算
# ============================================================
def _col_at(df, hhmm, col):
    sub = df[df["hhmm"] == hhmm]
    if len(sub) == 0:
        return pd.Series(dtype="float64")
    return sub.groupby("code")[col].last()


def _sum_win(df, lo, hi, col):
    sub = df[(df["hhmm"] >= lo) & (df["hhmm"] <= hi)]
    if len(sub) == 0:
        return pd.Series(dtype="float64")
    return sub.groupby("code")[col].sum()


def factors_1m(df, day8, pre):
    """1 分钟日内量价因子（每 code 一行）"""
    if len(df) == 0:
        return pd.DataFrame()
    df = df.copy()
    df["hhmm"] = df["trade_time"].str[11:16]
    g = df.groupby("code", sort=False)
    out = pd.DataFrame({
        "o0": g["open"].first(), "cN": g["close"].last(),
        "hi": g["high"].max(), "lo": g["low"].min(),
        "vol_total": g["vol"].sum(), "n_bars_1m": g["close"].size(),
    })
    idx = out.index
    _pre = pre.reindex(idx) if pre is not None and len(pre) else pd.Series(index=idx, dtype="float64")
    _pre = _pre.where(_pre > 0).fillna(out["o0"])
    for hh, key, col in (("10:00", "c_1000", "close"), ("10:30", "c_1030", "close"),
                         ("11:30", "c_1130", "close"), ("13:01", "o_1301", "open"),
                         ("14:00", "c_1400", "close"), ("14:30", "c_1430", "close")):
        out[key] = _col_at(df, hh, col).reindex(idx)
    out["o_1301"] = out["o_1301"].fillna(out["c_1130"])
    for k in ("c_1000", "c_1030", "c_1130", "c_1400", "c_1430"):
        out[k] = out[k].fillna(out["cN"])
    v_open = _sum_win(df, "09:31", "10:00", "vol").reindex(idx).fillna(0)
    v_tail = _sum_win(df, "14:31", "15:00", "vol").reindex(idx).fillna(0)
    v_am = _sum_win(df, "09:31", "11:30", "vol").reindex(idx).fillna(0)
    v_pm = _sum_win(df, "13:01", "15:00", "vol").reindex(idx).fillna(0)
    vtot = out["vol_total"].replace(0, np.nan)

    res = pd.DataFrame(index=idx)
    res["open_gap"] = out["o0"] / _pre - 1
    res["intraday_range"] = (out["hi"] - out["lo"]) / _pre
    res["close_to_high"] = out["cN"] / out["hi"] - 1
    res["open30_ret"] = out["c_1000"] / out["o0"] - 1
    res["head60_ret"] = out["c_1030"] / out["o0"] - 1
    res["first_half_ret"] = out["c_1130"] / out["o0"] - 1
    res["pm_ret"] = out["cN"] / out["o_1301"] - 1
    res["close30_ret"] = out["cN"] / out["c_1430"] - 1
    res["tail60_ret"] = out["cN"] / out["c_1400"] - 1
    res["open_vol_share"] = v_open / vtot
    res["tail_vol_share"] = v_tail / vtot
    res["am_pm_ratio"] = v_am / v_pm.replace(0, np.nan)
    res["tail_vol_gain"] = res["tail60_ret"] * res["tail_vol_share"]
    res["vshape"] = out["cN"] / out["lo"].replace(0, np.nan) - 1
    res["strong_close_quiet_open"] = (out["cN"] / out["hi"]) * (1 - res["open_vol_share"].fillna(0))
    res["open_vol_30m"] = v_open
    res["n_bars_1m"] = out["n_bars_1m"]      # 数据质量列（参与最终列选择）
    for c in ("open_gap", "intraday_range", "close_to_high", "open30_ret", "head60_ret",
              "first_half_ret", "pm_ret", "close30_ret", "tail60_ret", "vshape"):
        res[c] = res[c].clip(-0.5, 0.5)
    for c in ("am_pm_ratio", "tail_vol_gain"):
        res[c] = res[c].clip(-20, 20)
    res = res.replace([np.inf, -np.inf], np.nan).round(6)
    res.insert(0, "date", "%s-%s-%s" % (day8[:4], day8[4:6], day8[6:]))
    res.insert(0, "code", res.index)
    return res.reset_index(drop=True)[["code", "date"] + I1_FACTORS + ["n_bars_1m"]]


def _max_bear_streak(flags, codes):
    """每 code 内最长连续 True 段（向量化：遇 False 或换股即重置累加）"""
    b = flags.astype(np.int8).to_numpy()
    new_block = np.r_[True, codes[1:] != codes[:-1]]
    gid = np.cumsum((b == 0) | new_block)
    run = pd.Series(b).groupby(gid).cumsum()
    return run.groupby(codes).max()


def factors_5m(df, day8):
    """5 分钟 K 线形态/波动因子（每 code 一行）"""
    if len(df) == 0:
        return pd.DataFrame()
    df = df.copy()
    body = (df["close"] - df["open"]).abs()
    rng = (df["high"] - df["low"]).replace(0, np.nan)
    up_sh = df["high"] - df[["open", "close"]].max(axis=1)
    dn_sh = df[["open", "close"]].min(axis=1) - df["low"]
    df["_hammer"] = ((dn_sh >= 2 * body) & (up_sh <= body)).astype(np.int8)
    df["_doji"] = (body <= 0.10 * rng).astype(np.int8)
    df["_shooting"] = ((up_sh >= 2 * body) & (dn_sh <= body)).astype(np.int8)
    df["_bear"] = (df["close"] < df["open"])
    df["_ret"] = df.groupby("code")["close"].pct_change()
    g = df.groupby("code", sort=False)
    out = pd.DataFrame({
        "kline_hammer_cnt": g["_hammer"].sum(),
        "kline_doji_cnt": g["_doji"].sum(),
        "kline_shooting_cnt": g["_shooting"].sum(),
        "kline_5m_std": g["_ret"].std(),
        "kline_ret_skew": g["_ret"].skew(),
        "n_bars_5m": g["close"].size(),
    })
    out["kline_bear_streak"] = _max_bear_streak(df["_bear"], df["code"].to_numpy())
    half = (df.groupby("code")["close"].transform("size") // 2).to_numpy()
    idx = df.groupby("code").cumcount().to_numpy()
    first_half = df[idx < half].groupby("code")["close"].agg(
        lambda s: (s.iloc[-1] / s.iloc[0] - 1) if len(s) > 1 else np.nan)
    second_half = df[idx >= half].groupby("code")["close"].agg(
        lambda s: (s.iloc[-1] / s.iloc[0] - 1) if len(s) > 1 else np.nan)
    out["kline_mom_ratio"] = ((1 + second_half.reindex(out.index)) /
                              (1 + first_half.reindex(out.index)))
    out["kline_mom_ratio"] = out["kline_mom_ratio"].replace(
        [np.inf, -np.inf], np.nan).clip(0.1, 10)
    last = g[["open", "close"]].last()
    out["kline_last_5m"] = last["close"] / last["open"] - 1
    out = out.replace([np.inf, -np.inf], np.nan).round(6)
    out.insert(0, "date", "%s-%s-%s" % (day8[:4], day8[4:6], day8[6:]))
    out.insert(0, "code", out.index)
    return out.reset_index(drop=True)[["code", "date"] + K5_FACTORS + ["n_bars_5m"]]


# ============================================================
# 落盘
# ============================================================
def _merge_write(out_path, fresh, keys=("code", "date")):
    """增量合并（同 (code,date) 取新值）+ 按 (date,code) 升序原子写 parquet

    date 必须字符串且升序：决策链 _minute_node 只读**最后一个 row group** 的 date 统计
      取最大内容日期（#358 性能设计），乱序会误报「内容日期滞后」。
    """
    old = pd.DataFrame()
    if out_path.exists():
        try:
            old = pd.read_parquet(out_path)
        except Exception:
            old = pd.DataFrame()
    df = pd.concat([old, fresh], ignore_index=True) if len(old) else fresh
    if len(df) == 0:
        return 0, ""
    df = df.drop_duplicates(subset=list(keys), keep="last")
    df["date"] = df["date"].astype(str)
    df["code"] = df["code"].astype(str)
    df = df.sort_values(["date", "code"]).reset_index(drop=True)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(str(out_path) + ".tmp")
    df.to_parquet(tmp, index=False)
    os.replace(tmp, out_path)          # 原子替换（绕开同名二次写限制）
    return len(df), "%s ~ %s (%d 只)" % (df["date"].min(), df["date"].max(),
                                         df["code"].nunique())


def status():
    for p in (OUT_K5, OUT_I1):
        if not p.exists():
            print("  [缺失] %s" % p.name)
            continue
        try:
            df = pd.read_parquet(p, columns=["code", "date"])
            print("  [就绪] %s: %d 行  %d 只  %s ~ %s  %.0fKB"
                  % (p.name, len(df), df["code"].nunique(), df["date"].min(),
                     df["date"].max(), p.stat().st_size / 1024))
        except Exception as e:
            print("  [损坏] %s: %s" % (p.name, str(e)[:60]))
    n1 = len(glob.glob(str(ZIP_1M / "*.zip")))
    n5 = len(glob.glob(str(ZIP_5M / "*.zip")))
    nin = len(glob.glob(str(INCR_DIR / "*.parquet"))) if INCR_DIR.exists() else 0
    print("  原始分钟数据: %d 个文件（1m zip %d / 5m zip %d / incr %d）" % (n1 + n5 + nin, n1, n5, nin))


def main():
    ap = argparse.ArgumentParser(description="分钟因子产物生成器（kline5m / intraday_v2）")
    ap.add_argument("--days", type=int, default=60, help="回算交易日数（默认 60；日链用 5）")
    ap.add_argument("--min-codes", type=int, default=50, help="单日最少股票数（低于则跳过）")
    ap.add_argument("--status", action="store_true", help="只查看产物状态")
    ap.add_argument("--no-k5", action="store_true", help="不生成 5 分钟因子")
    ap.add_argument("--no-i1", action="store_true", help="不生成 1 分钟因子")
    args = ap.parse_args()

    if args.status:
        status()
        return 0

    latest_td = None
    try:
        from data.cache import DailyCache
        latest_td = str(DailyCache().latest_trade_date() or "")
    except Exception:
        pass
    days = candidate_days(args.days, latest_td)
    if not days:
        log(" 无候选交易日（缺 bars.db / 分钟数据） 跳过")
        return 0
    log("目标：%d 个交易日（%s ~ %s）｜最新交易日 %s"
        % (len(days), days[0], days[-1], latest_td or "未知"))
    pre_map = {} if args.no_i1 else load_preclose_map(days)
    db_days = _minute_db_days()          # 只取一次，供 load_day 的日集合守卫复用

    k5_rows, i1_rows, used = [], [], []
    for i, day8 in enumerate(days):
        src5 = src1 = "-"
        if not args.no_k5:
            d5, src5 = load_day("5m", day8, args.min_codes, db_days)
            if len(d5):
                f5 = factors_5m(d5, day8)
                if len(f5):
                    k5_rows.append(f5)
        if not args.no_i1:
            d1, src1 = load_day("1m", day8, args.min_codes, db_days)
            if len(d1):
                f1 = factors_1m(d1, day8, pre_map.get(day8))
                if len(f1):
                    i1_rows.append(f1)
        used.append("%s: %s/%s" % (day8, src5, src1))
        # ★2026-10-03：原 `(i+1) % 20 == 0` 让 `--days 12` 这种小窗口**全程无任何进度输出**
        #   （被误判成"卡死"）。改为：短窗口逐日打，长窗口每 20 日打。
        if len(days) <= 20 or (i + 1) % 20 == 0:
            log("  进度 %d/%d … %s" % (i + 1, len(days), used[-1]))

    if k5_rows:
        fresh = pd.concat(k5_rows, ignore_index=True)
        n, rng = _merge_write(OUT_K5, fresh)
        log(" %s：本次 %d 行  合并后 %d 行  %s" % (OUT_K5.name, len(fresh), n, rng))
    if i1_rows:
        fresh = pd.concat(i1_rows, ignore_index=True)
        n, rng = _merge_write(OUT_I1, fresh)
        log(" %s：本次 %d 行  合并后 %d 行  %s" % (OUT_I1.name, len(fresh), n, rng))
    if not k5_rows and not i1_rows:
        log(" 无可用分钟数据（跳过）")
    for u in used[-8:]:
        log("    源 %s" % u)
    return 0


if __name__ == "__main__":
    sys.exit(main())
