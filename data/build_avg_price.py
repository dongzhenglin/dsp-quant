# -*- coding: utf-8 -*-
"""data/build_avg_price.py — 平均股价指数：通达信 880003 展示口径 + 本地自算（行业维度/对照）

■ 展示口径（★2026-11-28 业主指令：替换掉「本地自算·等权算术平均」）
    全A（ALL）页面/接口的**主序列** = **通达信 880003「平均股价」**（外部口径，
    由 data/ingest_tdx_avg_price.py 从通达信金融终端 vipdoc/sh/lday/sh880003.day 解析入库）。
    880003 ≈ 全部有价 A 股（含北交所）不复权收盘价的等权算术平均（2026-11-27 实测 22.13
    vs 本地横截面 22.1317）；终端只提供到 2011-10-19，页面序列即从该日开始。
    ★880003 未接入时**不再回退本地自算**（业主明确「不需要本地自己计算」）→ 接口返回
      ok=false + 接入命令；同花顺 830000 通道保留为兼容。
    历史实现见 docs/平均股价（同花顺830000）.md（830000 亦可作为兼容源）。

■ 行业板块（★2026-11-28 板块日K线）
    avg_price_sector 除收盘 avg_price 外，还落 avg_open/avg_high/avg_low（同一成分域、
    同一流通股本权重的加权价）。由 backfill_sector_ohlc() 按 bars.db 原始 OHLC 重算，
    覆盖 2016-03-31 起；2000~2016 扩展段无 OHLC（NULL，页面画折线）。

■ 本地口径（★2026-09-29 按用户要求改为流通市值加权，本文件为唯一实现）
    平均价(d) = Σ_i [ close_i(d) × 流通股本_i(d) ] / Σ_i [ 流通股本_i(d) ]
              = 全A流通市值(d) / 全A流通股本(d)                 单位：元/股
  即"以每只股票的**流通股本**为权重做加权平均"。★2026-11-28 起它不再参与全A展示，
  仅作**对照列**（series[].v_local）+ **行业板块序列**（avg_price_sector）的唯一实现。
  ★为什么用流通股本而不是总股本：
    · 只有流通盘才真正在二级市场交易、产生成交价；总股本含限售/未流通部分，
      会把权重压在大盘权重股（银行/两桶油等）上，与"市场平均交易价格"的直觉不符；
    · 这也是主流软件的官方口径，便于与外部行情软件对读。
  同时仍计算并留存**总股本加权**版本（列名带 _total），用于对照与审计，不参与展示口径。

■ 数据源（全部本地，无网络；断网可复现）
    价格：bars.db + bars_incr*.db 表 daily_bar，adjust='none'
          ★必须用不复权（原始）价：市值 = 原始价 × 股本，复权价会破坏量纲
          （前复权把历史价按分红送转下调，乘上"当时股本"得到的不是当时真实市值）
    股本：finance_ext.db 表 capital，
          circulating_capital（流通股本，单位＝股）为主口径，
          total_capital（总股本，单位＝股）为对照口径；
          两者都以 m_timetag（股本变动生效日，YYYYMMDD）做 as-of 前向填充：
          某交易日的股本 = 该股 m_timetag ≤ 当日 的最近一条记录

■ 覆盖边界（2026-09-29 实测）
    bars.db 的 adjust='none' 个股原始价自 2016-01-04 起才全市场覆盖
    （2015 及以前该口径只有 2~13 只指数行）；故缺省起点 = 2016-01-01。
    capital 表覆盖 2016-01 起 5559 只（含已退市）；其中流通股本可用 5529 只（2016 年 2817 只），
    与总股本覆盖率基本一致（288148 / 291645 行 >0）。

■ 产出：data/cache/avg_price.db
    avg_price_daily(
        date, avg_price, n_stocks, sum_mv, sum_shares,          -- 主口径：流通市值加权
        avg_price_total, sum_mv_total, sum_shares_total,        -- 对照：总股本加权
        built_at)
      date         TEXT  交易日 YYYY-MM-DD（主键）
      avg_price    REAL  Σ流通市值/Σ流通股本，元/股（页面/接口展示的就是它）
      n_stocks     INT   当日纳入计算的股票数（有价格且有已知流通股本）
      sum_mv       REAL  Σ流通市值，元
      sum_shares   REAL  Σ流通股本，股
      avg_price_*  REAL  同上但为总股本口径（对照/审计）
    avg_price_meta(k, v)  构建元信息（口径/数据源/覆盖范围/裁剪规则/构建时间）

■ 用法
    python data/build_avg_price.py                  # 增量（只补最新已存日之后）
    python data/build_avg_price.py --rebuild        # 全量重算（口径变更后必须）
    python data/build_avg_price.py --start 2016-01-01 --end 2026-09-30
    python data/build_avg_price.py --diag           # 打印逐年覆盖诊断
    python data/build_avg_price.py --weight total   # 主口径改用总股本（缺省 float）
"""
import argparse
import bisect
import calendar
import json
import re
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.cache import CACHE_DIR  # noqa: E402  库路径统一走规范解析器（保留 LWQUANT_CACHE_DIR 覆盖）

OUT_DB = CACHE_DIR / "avg_price.db"
CAP_DB = CACHE_DIR / "finance_ext.db"
# 行业板块成分（★2026-10-01 起「大盘」页默认用**同花顺行业**；申万池保留给行业因子）
#   · ths：data/cache/ths_sector_pool.json —— scripts/build_ths_sector_pool.py 产出
#          881xxx「同花顺行业」90 个（父层）+ 884xxx「同花顺细分行业」230 个（子层）
#   · sw ：data/cache/sector_pool.json     —— scripts/build_sector_pool.py 产出（申万一级/二级）
SECTOR_POOL = CACHE_DIR / "sector_pool.json"
SECTOR_POOL_THS = CACHE_DIR / "ths_sector_pool.json"
SECTOR_POOLS = {"ths": SECTOR_POOL_THS, "sw": SECTOR_POOL}
DEFAULT_SECTOR_SOURCE = "ths"
SECTOR_SOURCE_LABELS = {"ths": "同花顺行业", "sw": "申万行业"}

# 个股代码：600519.SH / 000001.SZ / 830799.BJ（排除 SH.000001 这类指数行）
_CODE_RE = re.compile(r"^\d{6}\.(SH|SZ|BJ)$")

CHUNK = 600   # 每批股票数（SQLite 变量上限 999，留足余量）

# 口径版本：★口径变更必须 +1 —— build() 检测到库内版本更低会自动全量重算，
# 避免新旧口径的行混在一张表里。
#   v2（2026-09-29）：总股本 → 流通股本
#   v3（2026-09-30）：新增多规则列（算术平均 / 中位数），用于对齐同花顺 830000 的算法
SCHEMA_VER = "3"

# 可选库存量表（data/build_avg_price.py 只读这两列）
SHARE_COLS = {"float": "circulating_capital", "total": "total_capital"}

# ★2026-09-30 「A股平均股价」候选计算规则（同花顺 830000 的**算法未公开**，故并列计算、可判定/锁定）：
#   float  = Σ(不复权收盘价 × 流通股本) ÷ Σ流通股本      【市值加权，本库原主口径】
#   total  = Σ(不复权收盘价 × 总股本)   ÷ Σ总股本        【市值加权，对照】
#   simple = Σ收盘价 ÷ 只数                              【等权算术平均】
#   median = 收盘价中位数                                【中位数，抗极值】
# 规则 → avg_price_daily 列名（float 的历史列名就是 avg_price）
RULE_COLS = {
    "float": "avg_price",
    "total": "avg_price_total",
    "simple": "avg_price_simple",
    "median": "avg_price_median",
}
RULE_LABELS = {
    "float": "流通市值加权（Σ流通市值 ÷ Σ流通股本）",
    "total": "总股本加权（Σ总市值 ÷ Σ总股本）",
    "simple": "等权算术平均（Σ收盘价 ÷ 只数）",
    "median": "收盘价中位数",
}
# 展示用短名（页面标题 / 口径名里用，避免标题过长）
RULE_SHORT = {
    "float": "流通市值加权",
    "total": "总股本加权",
    "simple": "等权算术平均",
    "median": "中位数",
}
DEFAULT_RULE = "float"

# ══════════════════════════════════════════════════════════════════════════════
# ★2026-10-06 区间涨跌幅（页面 /market「月度增幅」下方新卡片）
#   预设区间清单**从 config/params.yaml::avg_price.ranges 读**（前端零硬编码）；
#   下面是配置缺失/非法时的缺省清单，与 .example 保持一致。
#   kind 语义：
#     days   往前 n 个交易日（含末位）
#     months 往前 n 个自然月（日超出目标月天数则收敛到该月末，如 09-30 −6 → 03-30）
#     ytd    今年初至今
#     all    全序列（期初**逐板块自算**＝该板块自己序列的第一个有效交易日，因各板块起点不同）
#   自定义区间不在此清单：由接口的 custom 参数单列一列追加在最后。
# ══════════════════════════════════════════════════════════════════════════════
CHANGE_RANGE_KINDS = ("days", "months", "ytd", "all")
DEFAULT_CHANGE_RANGES = [
    {"key": "d5",   "label": "近5日",  "kind": "days",   "n": 5},
    {"key": "d20",  "label": "近1月",  "kind": "days",   "n": 20},
    {"key": "d60",  "label": "近3月",  "kind": "days",   "n": 60},
    {"key": "d120", "label": "近半年", "kind": "days",   "n": 120},
    {"key": "ytd",  "label": "今年",   "kind": "ytd"},
    {"key": "y1",   "label": "近1年",  "kind": "months", "n": 12},
    {"key": "y3",   "label": "近3年",  "kind": "months", "n": 36},
    {"key": "y5",   "label": "近5年",  "kind": "months", "n": 60},
    {"key": "all",  "label": "全部",   "kind": "all"},
]


def _norm_change_ranges(raw) -> list:
    """归一化「区间涨跌幅」预设区间清单：非法项丢弃（不抛异常），空结果回落缺省清单。"""
    out, seen = [], set()
    for it in (raw or []):
        if not isinstance(it, dict):
            continue
        key = str(it.get("key") or "").strip()
        label = str(it.get("label") or "").strip()
        kind = str(it.get("kind") or "days").strip().lower()
        if not key or not label or kind not in CHANGE_RANGE_KINDS or key in seen:
            continue
        rec = {"key": key, "label": label, "kind": kind}
        if kind in ("days", "months"):
            try:
                n = int(it.get("n"))
            except (TypeError, ValueError):
                continue
            if n <= 0:
                continue
            rec["n"] = n
        seen.add(key)
        out.append(rec)
    return out if out else [dict(x) for x in DEFAULT_CHANGE_RANGES]


_SCHEMA = """
CREATE TABLE IF NOT EXISTS avg_price_daily (
    date       TEXT PRIMARY KEY,
    avg_price  REAL NOT NULL,
    n_stocks   INTEGER NOT NULL,
    sum_mv     REAL,
    sum_shares REAL,
    built_at   TEXT
);
CREATE TABLE IF NOT EXISTS avg_price_meta (
    k TEXT PRIMARY KEY,
    v TEXT
);
-- ★行业板块维度：与全A同口径（流通市值加权）的逐日序列，一个 sector 一行一天。
--   level: all=全A / l1=行业父层（同花顺行业 881 / 申万一级）/ l2=行业子层
--          （同花顺细分行业 884 / 申万二级）；sector='ALL' 表示全A（便于统一读取）
CREATE TABLE IF NOT EXISTS avg_price_sector (
    date       TEXT NOT NULL,
    sector     TEXT NOT NULL,
    avg_price  REAL,
    n_stocks   INTEGER,
    sum_mv     REAL,
    sum_shares REAL,
    avg_price_total REAL,
    -- ★2026-11-28 板块日K线：同权重（流通股本）的加权开/高/低（收盘＝avg_price）。
    --   只覆盖 bars.db 有原始 OHLC 的日期（本地段 2016-03-31 起）；更早的扩展段为 NULL。
    avg_open   REAL,
    avg_high   REAL,
    avg_low    REAL,
    built_at   TEXT,
    PRIMARY KEY (date, sector)
);
CREATE INDEX IF NOT EXISTS idx_avg_price_sector ON avg_price_sector (sector, date);
-- 板块清单（供接口动态下发；前端不硬编码任何行业名）
CREATE TABLE IF NOT EXISTS avg_price_sector_meta (
    sector     TEXT PRIMARY KEY,
    level      TEXT,
    name       TEXT,
    parent     TEXT,
    n_members  INTEGER,
    asof       TEXT
);
-- ★2026-11-28 通达信 880003「平均股价」序列（全A 唯一展示口径；由 data/ingest_tdx_avg_price.py
--   从通达信金融终端 vipdoc/sh/lday/sh880003.day 解析入库）；★2026-09-30 同花顺 830000
--   兼容通道保留（表 ths_avg_price，880003 为空时才启用）。
--   历史起点 2011-10-19（终端对 880003 只提供到该日）。
--   本库自算的流通市值加权值保留为对照列（series[].v_local）。
CREATE TABLE IF NOT EXISTS ths_avg_price (
    date   TEXT PRIMARY KEY,
    close  REAL NOT NULL,
    open   REAL, high REAL, low REAL,
    volume REAL, amount REAL,
    src    TEXT,
    built_at TEXT
);
CREATE TABLE IF NOT EXISTS ths_avg_price_meta (k TEXT PRIMARY KEY, v TEXT);
"""

# 老库（口径 v1/v2）升级用：SQLite 支持 ADD COLUMN；缺列时补上，数据由紧随其后的全量重算填满
_MIGRATE_COLS = [
    ("avg_price_total", "REAL"),
    ("sum_mv_total", "REAL"),
    ("sum_shares_total", "REAL"),
    # ★v3（2026-09-30）：多规则列（算术平均 / 中位数），用于对齐同花顺 830000 的算法
    ("avg_price_simple", "REAL"),
    ("avg_price_median", "REAL"),
    # ★2026-10-01：数据段来源（'local'＝bars.db 本地口径 / 'fsd'＝free-stockdb 扩展段；NULL 视为 local）。
    #   为什么需要：扩展段补在本地起点**之前**后，`MIN(date)` 不再等于"本地起点"——
    #   只有按 src 区分，`range_start`、交叉校验、二次扩展的边界才不会被扩展段带偏。
    ("src", "TEXT"),
]


# ══════════════════════════════════════════════════════════════════
# 路径与连接
# ══════════════════════════════════════════════════════════════════
def _bars_paths() -> list:
    """主库 + 最近 3 个增量库（顺序＝优先级：越靠后越新，合并时 keep='last' 即增量覆盖主库）

    ★与 data/cache.py::DailyCache._inc_paths 同口径（含 <100KB 微型残留库过滤、
      只保留最近 3 个），避免"主库只读到旧日、新交易日只在增量库"的漏数据问题。
    """
    paths = [CACHE_DIR / "bars.db"]
    fixed = CACHE_DIR / "bars_incr.db"
    if fixed.exists():
        paths.append(fixed)
    inc = []
    for f in sorted(CACHE_DIR.glob("bars_incr_*.db")):
        p = Path(f)
        try:
            if p != fixed and p.stat().st_size >= 100 * 1024:
                inc.append(p)
        except OSError:
            continue
    paths += inc[-3:]
    return paths


# ★R46：immutable 候选必须过 data/ro_connect.py 守卫（唯一判据来源）；
#   import 失败（脚本目录不在 sys.path 等）时**不做 immutable 尝试**（保守）。
try:
    from data.ro_connect import ro_suffixes as _ro_suffixes
except Exception:                                            # pragma: no cover
    def _ro_suffixes(_db, **_kw):
        return ("?mode=ro", ""), "ro_connect 不可用 ⇒ 不做 immutable 尝试"


def _connect_read(db: Path) -> sqlite3.Connection:
    """以只读方式打开一个库，逐级降级直到成功。

    ★为什么需要降级链（2026-09-29 本机实测）：
      bars.db（7GB）与 finance_ext.db 处于「环境写保护」状态——`sqlite3.connect(path)`
      与 `?mode=ro` 都直接 SQLITE_CANTOPEN（无法建/读 -shm），只有
      `?mode=ro&immutable=1`（"此文件不会变，跳过 WAL 与锁"）能打开；普通小库则三种都行。
      故按「尽可能正确」的顺序逐级尝试：
        ① mode=ro            只读、尊重锁，可安全读正在被写的库（最保守）
        ② mode=ro&immutable  跳过锁（写保护库唯一可用方式）
        ③ 普通连接           兜底
      与 data/cache.py::DailyCache._ro_uri 同口径；本函数只读，不修改任何库。
    """
    uri = Path(db).resolve().as_uri()
    last = None
    for suffix in _ro_suffixes(db)[0]:                     # ★R46：immutable 走守卫
        con = None
        try:
            if suffix:
                con = sqlite3.connect(uri + suffix, uri=True, timeout=30)
            else:
                con = sqlite3.connect(str(db), timeout=30)
            # connect 可能延迟到首次查询才报错 → 探一次真实查询再确认可用
            con.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
            return con
        except Exception as e:
            last = e
            if con is not None:
                try:
                    con.close()
                except Exception:
                    pass
    raise last


def _cfg() -> dict:
    """可选配置 block（config/params.yaml::avg_price）；缺失一律走缺省值，不崩溃。

    display_rule（★2026-09-30）：avg_price_daily 的 4 条规则列里，哪一条作为「本地自算口径」的
      展示值（series[].v / v_local）。候选 float/total/simple/median，缺省 float。
      同花顺 830000 的算法未公开，可先用 data/match_avg_price_rule.py --spot <日期>=<数值> 判定后，
      再把这里（或库里 avg_price_meta.display_rule）锁到命中的规则。
    """
    out = {"start": "2016-01-01", "end": None, "include_bj": True, "weight": "float",
           "display_rule": DEFAULT_RULE, "sector_source": DEFAULT_SECTOR_SOURCE,
           "ranges": [dict(x) for x in DEFAULT_CHANGE_RANGES]}
    try:
        import yaml
        p = BASE / "config" / "params.yaml"
        if p.exists():
            cfg = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            blk = cfg.get("avg_price") or {}
            if blk.get("start"):
                out["start"] = str(blk["start"])
            if blk.get("end"):
                out["end"] = str(blk["end"])
            if blk.get("include_bj") is not None:
                out["include_bj"] = bool(blk["include_bj"])
            if blk.get("weight") in ("float", "total"):
                out["weight"] = str(blk["weight"])
            for k in ("display_rule", "rule"):
                if blk.get(k) in RULE_COLS:
                    out["display_rule"] = str(blk[k])
            # ★2026-10-01 行业真源：ths=同花顺行业（缺省）/ sw=申万行业
            if str(blk.get("sector_source") or "").lower() in SECTOR_POOLS:
                out["sector_source"] = str(blk["sector_source"]).lower()
            # ★2026-10-06 区间涨跌幅卡片的预设区间（页面/接口动态下发，前端零硬编码）
            if blk.get("ranges") is not None:
                out["ranges"] = _norm_change_ranges(blk.get("ranges"))
    except Exception:
        pass
    return out


# ══════════════════════════════════════════════════════════════════
# 股本事件（as-of 前向填充的数据准备）
# ══════════════════════════════════════════════════════════════════
def load_share_events(cap_db: Path = None, include_bj: bool = True,
                      column: str = "circulating_capital") -> dict:
    """读 capital 表某一股本列 → {code: (生效日 int64 升序数组, 股本 float64 数组)}

    column：'circulating_capital'（流通股本，主口径）/ 'total_capital'（总股本，对照口径）。
    同一生效日多条记录（数据源重复行）取最后一条；股本 ≤0 / NULL 丢弃。
    """
    if column not in ("circulating_capital", "total_capital"):
        raise ValueError(f"不支持的股本列: {column!r}")
    cap_db = Path(cap_db or CAP_DB)
    if not cap_db.exists():
        raise RuntimeError(f"股本库不存在：{cap_db}（需先生成 finance_ext.db::capital）")
    con = _connect_read(cap_db)
    try:
        rows = con.execute(
            f"SELECT code, m_timetag, {column} FROM capital "
            f"WHERE {column} IS NOT NULL AND {column} > 0").fetchall()
    finally:
        con.close()

    acc = {}
    for code, tt, tc in rows:
        c = str(code or "").strip().upper()
        if not _CODE_RE.match(c):
            continue
        if not include_bj and c.endswith(".BJ"):
            continue
        try:
            d = int(float(tt))
        except (TypeError, ValueError):
            continue
        if not (19000101 <= d <= 29991231):
            continue
        v = float(tc)
        if not np.isfinite(v) or v <= 0:
            continue
        acc.setdefault(c, {})[d] = v      # 同生效日后者覆盖前者

    out = {}
    for c, m in acc.items():
        keys = sorted(m)
        out[c] = (np.asarray(keys, dtype=np.int64),
                  np.asarray([m[k] for k in keys], dtype=np.float64))
    return out


def shares_asof(events: dict, code: str, dates_int: np.ndarray) -> np.ndarray:
    """某股票在给定交易日（int 数组）的总股本；该日之前无任何股本记录 → 0（=剔除）"""
    ev = events.get(code)
    if ev is None:
        return np.zeros(len(dates_int), dtype=np.float64)
    tt, sh = ev
    pos = np.searchsorted(tt, dates_int, side="right") - 1
    out = np.zeros(len(dates_int), dtype=np.float64)
    ok = pos >= 0
    if ok.any():
        out[ok] = sh[pos[ok]]
    return out


# ══════════════════════════════════════════════════════════════════
# 价格读取
# ══════════════════════════════════════════════════════════════════
def _price_chunk(codes: list, start: str, end: str, since: str) -> pd.DataFrame:
    """一批股票的每日原始 OHLC（多库合并，增量优先）

    ★2026-11-28：补 open/high/low（板块日K线用）；close 仍是主口径。
    """
    frames = []
    for p in _bars_paths():
        if not Path(p).exists():
            continue
        try:
            con = _connect_read(p)
        except Exception:
            continue
        q = ("SELECT code,date,open,high,low,close FROM daily_bar "
             "WHERE adjust='none' AND close > 0 AND code IN (" +
             ",".join("?" * len(codes)) + ")")
        args = list(codes)
        if start:
            q += " AND date >= ?"
            args.append(start)
        if end:
            q += " AND date <= ?"
            args.append(end)
        if since:
            q += " AND date > ?"
            args.append(since)
        try:
            rows = con.execute(q, args).fetchall()
        except Exception:
            rows = []
        finally:
            try:
                con.close()
            except Exception:
                pass
        if rows:
            frames.append(pd.DataFrame(rows, columns=["code", "date", "open", "high",
                                                      "low", "close"]))
    if not frames:
        return None
    df = pd.concat(frames, ignore_index=True)
    # ★主库在前、增量库在后 → keep='last' 即增量（更新的）覆盖主库
    df = df.drop_duplicates(subset=["code", "date"], keep="last")
    for c in ("open", "high", "low", "close"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df.dropna(subset=["close"])


# ══════════════════════════════════════════════════════════════════
# 行业板块维度（真源见 sector_pool_path()：缺省同花顺行业，可切申万）
# ══════════════════════════════════════════════════════════════════
try:
    from data.cache import _infer_ts_code as _to_ts_code   # 与全项目统一的市场后缀推断
except Exception:                                          # pragma: no cover
    def _to_ts_code(code6: str) -> str:
        c = str(code6).strip().upper()
        if "." in c or len(c) != 6 or not c.isdigit():
            return c
        if c[0] == "6" or c[:2] in ("68", "60", "90"):
            return c + ".SH"
        if c[0] in ("0", "2", "3"):
            return c + ".SZ"
        if c[0] in ("4", "8", "9"):
            return c + ".BJ"
        return c


def sector_pool_path(source: str = None) -> tuple:
    """行业真源文件 → (Path, source)。

    优选顺序：显式参数 > config/params.yaml::avg_price.sector_source > 缺省 ths（同花顺行业）。
    所选文件不存在 → 自动退回另一族（缺失不崩溃，只打印一行提示）。
    """
    src = str(source or _cfg().get("sector_source") or DEFAULT_SECTOR_SOURCE).lower()
    if src not in SECTOR_POOLS:
        src = DEFAULT_SECTOR_SOURCE
    p = SECTOR_POOLS[src]
    if p.exists():
        return p, src
    other = "sw" if src == "ths" else "ths"
    if SECTOR_POOLS[other].exists():
        print(f"[avg_price] ⚠ 行业池 {p.name} 不存在 → 退回 {SECTOR_POOLS[other].name}"
              f"（生成同花顺池：python scripts/build_ths_sector_pool.py）", flush=True)
        return SECTOR_POOLS[other], other
    return p, src


def load_sector_map(include_bj: bool = True, source: str = None, pool: Path = None) -> dict:
    """读行业池 → 板块聚合映射（l1＝行业父层 / l2＝细分行业子层）。

    · **同花顺池**（ths_sector_pool.json，★2026-10-01 起「大盘」页缺省真源）：
        l1 = 881xxx「同花顺行业」90 个；l2 = 884xxx「同花顺细分行业」230 个。
        父子归属由 scripts/build_ths_sector_pool.py 按**成分包含关系**反推（同花顺只发布
        代码+名称，不发布父子字段），实测 881121「半导体」= 其 7 个 884 子板块并集（零差）。
    · **申万池**（sector_pool.json，保留给行业因子）：
        l1 = 由 l2 的 parent 聚合出的申万一级；l2 = 申万二级（131 个）。

    返回 {asof, source, label, level_labels, pool_file, l1_list, l2_list, l1_names,
          l1_id, l2_id, n_l1, n_l2, n_members}
      · l1_list: [{code, name, members}]，顺序即 l1_id 序号
      · l2_list: [{code, name, parent, members}]，顺序即 l2_id 序号
      · l1_names: [名]（等价 [x["name"] for x in l1_list]，向后兼容）
    同花顺池的 l1 code 就是官方 881 指数代码（如 881121.TI）；申万池没有一级代码 → 'L1-<名>'。
    ★数据来自数据文件而非代码：行业增删/改名只改该文件，前后端零改动。
    """
    path, src = (Path(pool), source or DEFAULT_SECTOR_SOURCE) if pool else sector_pool_path(source)
    if not Path(path).exists():
        return None
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return None
    secs = d.get("sectors") or []
    if not secs:
        return None
    label = str(d.get("label") or SECTOR_SOURCE_LABELS.get(src, "行业"))
    default_levels = ({"l1": "同花顺行业", "l2": "同花顺细分行业"} if src == "ths"
                      else {"l1": "申万一级行业", "l2": "申万二级行业"})
    level_labels = dict(default_levels)
    for k, v in (d.get("level_labels") or {}).items():
        if v:
            level_labels[str(k)] = str(v)

    # ── 一级：池里显式给了 l1（同花顺有官方代码）就用它，否则按 l2 的 parent 归并 ──
    l1_names, l1_list, l1_members = [], [], {}
    for x in (d.get("l1") or []):
        nm = str(x.get("name") or "").strip()
        if not nm or nm in l1_names:
            continue
        l1_names.append(nm)
        mem = [m for m in (x.get("members") or []) if isinstance(m, str)]
        l1_list.append({"code": str(x.get("code") or _l1_code(nm)), "name": nm, "members": mem})
        l1_members[nm] = mem
    if not l1_list:
        for s in secs:
            p = (s.get("parent") or "未分类").strip()
            if p not in l1_names:
                l1_names.append(p)
        l1_list = [{"code": _l1_code(nm), "name": nm, "members": []} for nm in l1_names]

    l1_id, l2_id = {}, {}
    l2_list = []
    for j, s in enumerate(secs):
        name = str(s.get("name") or "").strip()
        parent = (s.get("parent") or "未分类").strip()
        mem = []
        for c6 in (s.get("members") or []):
            ts = _to_ts_code(c6)
            if not ts or "." not in ts:
                continue
            if not include_bj and ts.endswith(".BJ"):
                continue
            mem.append(ts)
        if not mem:
            continue
        code = str(s.get("code") or f"L2_{j}").strip()
        if parent not in l1_names:               # 池里 parent 未登记 → 兜底建一个一级槽
            l1_names.append(parent)
            l1_list.append({"code": _l1_code(parent), "name": parent, "members": []})
        i1 = l1_names.index(parent)
        for ts in mem:
            l2_id[ts] = len(l2_list)
            l1_id[ts] = i1
        l2_list.append({"code": code, "name": name, "parent": parent, "members": mem})

    # ★一级成员补齐（2026-10-01，同花顺真源必需）：l1 的成分里若**没有任何 l2 覆盖**，
    #   也要能归到一级槽。同花顺实测有 **27 个 881 行业没有对应 884 细分指数**（白酒/中药/
    #   造纸/证券/保险/游戏…，共 870 只股票）——只按 l2 反推 l1 会让这些行业的一级序列整段缺失
    #   （90 个 881 行业里 27 个会整段空、资金页也会少这 27 个行业行）。这里用 setdefault 补，
    #   不覆盖 l2 已定的归属。
    for i1, x in enumerate(l1_list):
        for c6 in (x.get("members") or []):
            ts = _to_ts_code(c6)
            if not ts or "." not in ts:
                continue
            if not include_bj and ts.endswith(".BJ"):
                continue
            l1_id.setdefault(ts, i1)

    return {"asof": str(d.get("asof") or ""), "source": src,
            "label": label, "level_labels": level_labels,
            "pool_file": Path(path).name,
            "l1_list": l1_list, "l2_list": l2_list, "l1_names": l1_names,
            "l1_id": l1_id, "l2_id": l2_id,
            "n_l1": len(l1_names), "n_l2": len(l2_list),
            "n_members": len(set(l1_id) | set(l2_id))}


def _trading_dates(start: str, end: str, since: str) -> list:
    """窗口内有不复权价出现的交易日（升序）。

    ★必须与 `_price_chunk` 用**完全一致的 WHERE**，因为下游用 np.searchsorted 把日期映射成
      稠密数组下标——日期集合若与价格面板不一致就会静默错配（把 A 日的数据算到 B 日头上）。
      调用处另有一道 `dsorted[di] == g_date` 的核对兜底。
    """
    days = set()
    for p in _bars_paths():
        if not Path(p).exists():
            continue
        try:
            con = _connect_read(p)
        except Exception:
            continue
        q = ("SELECT DISTINCT date FROM daily_bar "
             "WHERE adjust='none' AND close > 0")
        args = []
        if start:
            q += " AND date >= ?"
            args.append(start)
        if end:
            q += " AND date <= ?"
            args.append(end)
        if since:
            q += " AND date > ?"
            args.append(since)
        try:
            days.update(r[0] for r in con.execute(q, args))
        except Exception:
            pass
        finally:
            try:
                con.close()
            except Exception:
                pass
    return sorted(days)


# ══════════════════════════════════════════════════════════════════
# 覆盖爬坡期裁剪
# ══════════════════════════════════════════════════════════════════
# 规则：首个满足 n_stocks ≥ _TRIM_RATIO × 其后 _TRIM_WINDOW 个交易日 n_stocks 中位数 的日期
#       即为可用起点，之前的全部丢弃。不写死具体日期——底层原始价若被回补，起点自动前移。
_TRIM_RATIO = 0.90
_TRIM_WINDOW = 60


def _trim_head(rows: list) -> tuple:
    """丢弃覆盖爬坡期的头部数据。

    rows: [(date, v_float, n, mv, sh, v_total, mv_total, sh_total, built_at), ...] 按日期升序
    返回 (保留的 rows, {"dropped": n, "span": "起点~终点"|""})
    """
    if len(rows) < 2:
        return rows, {"dropped": 0, "span": ""}
    ns = np.array([r[2] for r in rows], dtype=np.float64)
    cut = 0
    n = len(ns)
    for i in range(n):
        j = min(n, i + _TRIM_WINDOW)
        ref = float(np.median(ns[i:j]))
        if ref > 0 and ns[i] >= _TRIM_RATIO * ref:
            cut = i
            break
    else:
        cut = n - 1                      # 找不到平台（极端数据）→ 至少保留最后一天
    if cut == 0:
        return rows, {"dropped": 0, "span": ""}
    return rows[cut:], {"dropped": cut,
                        "span": f"{rows[0][0]}~{rows[cut - 1][0]}"}


def _l1_code(name: str) -> str:
    """一级行业没有官方代码下发（sector_pool 只给中文 parent 名）→ 用稳定可读的 'L1-<名>'"""
    return "L1-" + str(name or "").strip()


def _sector_rows(sectors: dict, dates: list, acc_all, acc_l1, acc_l2,
                 built_at: str, cutoff: str = None) -> tuple:
    """稠密板块聚合数组 → avg_price_sector 行 + avg_price_sector_meta 清单行。

    cutoff：只保留 date >= cutoff（★与全A序列同一裁剪起点，保证各板块横向可比）。
    返回 (rows, meta_rows)；rows 列序 = (date, sector, avg_price, n_stocks, sum_mv,
    sum_shares, avg_price_total, built_at)。
    """
    rows, meta = [], []

    def emit(arr, k, d, sector):
        """arr：形状 (nd, 2, 3) 的板块切片，或 None"""
        if arr is None:
            return
        mv, sh, n = arr[k, 0]
        if n <= 0 or sh <= 0:
            return
        mvt, sht, nt = arr[k, 1]
        vt = (mvt / sht) if (nt > 0 and sht > 0) else None
        rows.append((d, sector, mv / sh, int(n), mv, sh, vt, built_at))

    meta.append(("ALL", "all", "全A（全部A股）", "", int(sectors["n_members"]), sectors["asof"]))
    for k, d in enumerate(dates):
        if cutoff and d < cutoff:
            continue
        emit(acc_all, k, d, "ALL")

    for j, name in enumerate(sectors["l1_names"]):
        # ★sector 键：同花顺池 = 官方 881 指数代码（881121.TI）；申万池无一级代码 → 'L1-<名>'
        _l1 = (sectors.get("l1_list") or [])
        _x = _l1[j] if j < len(_l1) else {}
        code = str(_x.get("code") or _l1_code(name))
        mem = len(_x.get("members") or []) or sum(
            len(s["members"]) for s in sectors["l2_list"] if s["parent"] == name)
        meta.append((code, "l1", name, "", int(mem), sectors["asof"]))
        if acc_l1 is None or j >= acc_l1.shape[1]:
            continue
        for k, d in enumerate(dates):
            if cutoff and d < cutoff:
                continue
            emit(acc_l1[:, j, :, :], k, d, code)

    for j, s in enumerate(sectors["l2_list"]):
        meta.append((s["code"], "l2", s["name"], s["parent"], len(s["members"]), sectors["asof"]))
        if acc_l2 is None or j >= acc_l2.shape[1]:
            continue
        for k, d in enumerate(dates):
            if cutoff and d < cutoff:
                continue
            emit(acc_l2[:, j, :, :], k, d, s["code"])

    return rows, meta


# ══════════════════════════════════════════════════════════════════
# 板块日K线：加权开/高/低（2026-11-28）
# ══════════════════════════════════════════════════════════════════
def backfill_sector_ohlc(start: str = "2016-01-01", end: str = None,
                         verbose: bool = True) -> dict:
    """重算 avg_price_sector 的加权开/高/低（与 avg_price 同权重：流通股本）。

    ★为什么不并入主 build 的板块聚合：主 build 只累加 close，为 OHLC 做全量重建会
      把 free-stockdb 扩展段（2000~2016-03-30）一起清空；本函数只 UPDATE 三列，
      按 bars.db `adjust='none'` 的原始 OHLC 重算，覆盖有原始价的日期
      （本地段 2016-03-31 起），扩展段保持 NULL（前端对该段画折线）。
    """
    t0 = time.time()
    _c0 = _open_out()          # 建表/补列（老库没有 avg_open/high/low）
    _c0.close()
    sectors = load_sector_map(include_bj=True)
    if not sectors:
        return {"ok": False, "error": "未找到行业成分池（先跑 scripts/build_ths_sector_pool.py）"}
    ev = load_share_events(include_bj=True, column=SHARE_COLS["float"])
    if not ev:
        return {"ok": False, "error": "capital 表无可用户本记录"}
    codes = sorted(ev)
    dates = _trading_dates(start, end, None)
    if not dates:
        return {"ok": False, "error": f"无交易日（{start}~{end or '最新'}）"}
    nd = len(dates)
    n1, n2 = int(sectors["n_l1"]), int(sectors["n_l2"])
    # 每个槽位：[Σ流通股本, Σ开×股本, Σ高×股本, Σ低×股本, Σ收×股本, 只数]
    a1 = np.zeros((nd, n1, 6), dtype=np.float64) if n1 else None
    a2 = np.zeros((nd, n2, 6), dtype=np.float64) if n2 else None
    l1_id, l2_id = sectors["l1_id"], sectors["l2_id"]
    n_rows = 0
    for i in range(0, len(codes), CHUNK):
        chunk = codes[i:i + CHUNK]
        df = _price_chunk(chunk, start, end, None)
        if df is None or df.empty:
            continue
        n_rows += len(df)
        df = df.sort_values(["code", "date"], kind="stable")
        code_arr = df["code"].to_numpy()
        dint = df["date"].str.replace("-", "", regex=False).astype(np.int64).to_numpy()
        o = df["open"].to_numpy(dtype=np.float64)
        h = df["high"].to_numpy(dtype=np.float64)
        l = df["low"].to_numpy(dtype=np.float64)                   # noqa: E741
        c = df["close"].to_numpy(dtype=np.float64)
        # ★集合必须与 avg_price 的收盘口径**完全一致**：缺开/高/低的个股用收盘兜底
        #   （不剔除，否则分母不同 → close 会落在 [low,high] 之外）。
        o = np.where(np.isfinite(o) & (o > 0), o, c)
        h = np.where(np.isfinite(h) & (h > 0), h, c)
        l = np.where(np.isfinite(l) & (l > 0), l, c)
        sh = np.zeros(len(df), dtype=np.float64)
        bounds = np.flatnonzero(np.r_[True, code_arr[1:] != code_arr[:-1]])
        bounds = np.r_[bounds, len(df)]
        for a, b in zip(bounds[:-1], bounds[1:]):
            sh[a:b] = shares_asof(ev, code_arr[a], dint[a:b])
        good = (c > 0) & (sh > 0)
        if not good.any():
            continue
        g_date = df["date"].to_numpy()[good]
        di = np.searchsorted(dates, g_date)
        ok = (di >= 0) & (di < nd)
        if not ok.all():                                          # 日期不在轴内 → 丢弃（不猜）
            g_date, di = g_date[ok], di[ok]
            idx = np.flatnonzero(good)[ok]
        else:
            idx = np.flatnonzero(good)
        g_w = sh[idx]
        uq, ucnt = np.unique(code_arr, return_counts=True)
        l1u = np.fromiter((l1_id.get(x, -1) for x in uq), dtype=np.int64, count=len(uq))
        l2u = np.fromiter((l2_id.get(x, -1) for x in uq), dtype=np.int64, count=len(uq))
        l1_rows = np.repeat(l1u, ucnt)
        l2_rows = np.repeat(l2u, ucnt)
        for arr, ids, nsec in ((a1, l1_rows, n1), (a2, l2_rows, n2)):
            if arr is None or nsec <= 0:
                continue
            sid = ids[idx].astype(np.int64)
            m = sid >= 0
            if not m.any():
                continue
            key = di[m] * nsec + sid[m]
            w = g_w[m]
            vals = (w, w * o[idx][m], w * h[idx][m], w * l[idx][m],
                    w * c[idx][m], np.ones(len(w), dtype=np.float64))
            for f, val in enumerate(vals):
                arr[:, :, f] += np.bincount(key, weights=val,
                                            minlength=nd * nsec).reshape(nd, nsec)

    def _rows(arr, codes_list):
        out = []
        for j, code in enumerate(codes_list):
            w = arr[:, j, 0]
            for k in np.nonzero(w > 0)[0]:
                k = int(k)
                out.append((round(float(arr[k, j, 4] / w[k]), 6),   # close（修正 partial 行）
                            round(float(arr[k, j, 4]), 2),          # sum_mv
                            round(float(w[k]), 2),                  # sum_shares
                            int(arr[k, j, 5]),                      # n_stocks
                            round(float(arr[k, j, 1] / w[k]), 6),   # open
                            round(float(arr[k, j, 2] / w[k]), 6),   # high
                            round(float(arr[k, j, 3] / w[k]), 6),   # low
                            dates[k], code))
        return out

    updates = []
    if a1 is not None:
        updates += _rows(a1, [str(x.get("code") or _l1_code(x.get("name")))
                              for x in (sectors.get("l1_list") or [])])
    if a2 is not None:
        updates += _rows(a2, [str(x["code"]) for x in (sectors.get("l2_list") or [])])
    built_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    n_upd = 0
    con = sqlite3.connect(str(OUT_DB), timeout=300)
    try:
        for i in range(0, len(updates), 20000):
            before = con.total_changes
            con.executemany(
                "UPDATE avg_price_sector SET avg_price=?,sum_mv=?,sum_shares=?,n_stocks=?,"
                "avg_open=?,avg_high=?,avg_low=? WHERE date=? AND sector=?",
                updates[i:i + 20000])
            n_upd += con.total_changes - before
        meta = {
            "sector_ohlc_built_at": built_at,
            "sector_ohlc_range": f"{dates[0]}~{dates[-1]}",
            "sector_ohlc_rows": str(n_upd),
            "sector_ohlc_note": ("板块开/高/低＝Σ(当日原始 OHLC×流通股本)÷Σ流通股本，"
                                 "与 avg_price 收盘同权重；只覆盖 bars.db 有原始 OHLC 的日期"
                                 "（本地段 2016-03-31 起），2000~2016 扩展段无 OHLC（前端画折线）。"),
        }
        con.executemany("INSERT OR REPLACE INTO avg_price_meta VALUES (?,?)", list(meta.items()))
        con.commit()
    finally:
        con.close()
    out = {"ok": True, "dates": nd, "prices": n_rows, "updated": n_upd,
           "range_start": dates[0], "range_end": dates[-1],
           "elapsed": round(time.time() - t0, 1)}
    if verbose:
        print(f"[avg_price] 板块 OHLC：{dates[0]} ~ {dates[-1]}（{nd} 日）｜"
              f"读取 {n_rows:,} 行｜更新 {n_upd:,} 行｜{out['elapsed']}s", flush=True)
    return out


# ══════════════════════════════════════════════════════════════════
# 构建
# ══════════════════════════════════════════════════════════════════
def _open_out() -> sqlite3.Connection:
    OUT_DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(OUT_DB), timeout=60)
    con.executescript(_SCHEMA)
    # 老库（口径 v1：只有总股本列）→ 补出对照列，随后由全量重算填满
    have = {r[1] for r in con.execute("PRAGMA table_info(avg_price_daily)").fetchall()}
    for col, typ in _MIGRATE_COLS:
        if col not in have:
            con.execute(f"ALTER TABLE avg_price_daily ADD COLUMN {col} {typ}")
    # ★2026-11-28 板块日K线列（老库补列；由 backfill_sector_ohlc 回填）
    have_s = {r[1] for r in con.execute("PRAGMA table_info(avg_price_sector)").fetchall()}
    for col in ("avg_open", "avg_high", "avg_low"):
        if col not in have_s:
            con.execute(f"ALTER TABLE avg_price_sector ADD COLUMN {col} REAL")
    con.commit()
    return con


def _stored_ver(con: sqlite3.Connection) -> str:
    try:
        r = con.execute("SELECT v FROM avg_price_meta WHERE k='schema_ver'").fetchone()
        return str(r[0]) if r and r[0] else ""
    except Exception:
        return ""


def build(start: str = None, end: str = None, rebuild: bool = False,
          include_bj: bool = None, weight: str = None, with_sectors: bool = True,
          display_rule: str = None, sector_source: str = None, verbose: bool = True) -> dict:
    """构建（默认增量：只补已存最新日之后）。

    weight：'float'（流通市值加权，主口径，缺省）/ 'total'（总股本加权）——
            两种口径**都会计算并落库**，weight 只决定哪一列写入主列 avg_price。
    display_rule：'float'/'total'/'simple'/'median' —— 「本地自算口径」展示用哪条规则
            （读侧 load_series 按 avg_price_meta.display_rule 取值；缺省 float）。
            同花顺 830000 的算法未公开，故 4 条规则并列落库，判定工具见 data/match_avg_price_rule.py。
    with_sectors：是否同时构建**行业板块**维度（真源＝同花顺行业 881/884，见
            data/cache/ths_sector_pool.json；可用 config::avg_price.sector_source 切回申万）。
            板块与全A**同一趟循环、同一裁剪起点**，保证横向可比。
    sector_source：'ths'（同花顺行业，缺省）/ 'sw'（申万行业）——显式覆盖 config 配置。
            真源与库内记录不一致时会**自动全量重算**（板块表键集合不同，混表会串行业）。
    返回 {"ok", "rows_written", "range_start", "range_end", "n_dates", ...}。
    """
    cfg = _cfg()
    start = start or cfg["start"]
    end = end or cfg["end"]
    if include_bj is None:
        include_bj = cfg["include_bj"]
    weight = weight or cfg.get("weight") or "float"
    if weight not in SHARE_COLS:
        raise ValueError(f"weight 只能是 float / total，收到 {weight!r}")
    display_rule = display_rule or cfg.get("display_rule") or DEFAULT_RULE
    if display_rule not in RULE_COLS:
        display_rule = DEFAULT_RULE
    t0 = time.time()

    sectors = load_sector_map(include_bj, source=sector_source) if with_sectors else None

    con = _open_out()
    try:
        # ★口径版本不一致（如从总股本改流通股本）→ 强制全量重算，避免新旧口径混表
        if _stored_ver(con) != SCHEMA_VER:
            if con.execute("SELECT COUNT(*) FROM avg_price_daily").fetchone()[0]:
                print(f"[avg_price] 口径版本 {_stored_ver(con) or '未知'} → {SCHEMA_VER}，自动全量重算",
                      flush=True)
            rebuild = True
        # ★2026-10-01 行业真源切换（同花顺 ↔ 申万）：板块键集合不同（881xxx.TI vs L1-<名>），
        #   增量补数会让两族行业行并存、排名串味 → 一检测到变化就整体重算。
        _new_src = (sectors or {}).get("source") or ""
        _old_src = ""
        try:
            _r = con.execute("SELECT v FROM avg_price_meta WHERE k='sector_source_key'").fetchone()
            _old_src = str(_r[0]) if _r and _r[0] else ""
        except Exception:
            _old_src = ""
        if with_sectors and _old_src and _new_src and _old_src != _new_src:
            print(f"[avg_price] 行业真源 {SECTOR_SOURCE_LABELS.get(_old_src, _old_src)} → "
                  f"{SECTOR_SOURCE_LABELS.get(_new_src, _new_src)}，板块维度全量重算", flush=True)
            rebuild = True
        if rebuild:
            # ★2026-10-01：全量重算会连同 free-stockdb 扩展段一起清掉（同表）→ 必须提示重跑
            _had_ext = 0
            try:
                _had_ext = con.execute(
                    "SELECT COUNT(*) FROM avg_price_daily WHERE src='fsd'").fetchone()[0]
            except Exception:  # noqa: BLE001  老库无 src 列
                _had_ext = 0
            con.execute("DELETE FROM avg_price_daily")
            con.execute("DELETE FROM avg_price_sector")
            con.execute("DELETE FROM avg_price_sector_meta")
            con.commit()
            if _had_ext and verbose:
                print(f"[avg_price] ⚠ 已清除 free-stockdb 扩展段 {_had_ext} 行（全量重算同表）→ "
                      f"请重跑：python data/build_avg_price_ext.py --rebuild", flush=True)
        since = None
        row = con.execute("SELECT MAX(date) FROM avg_price_daily").fetchone()
        last_stored = row[0] if row and row[0] else None
        if not rebuild and last_stored:
            since = last_stored
    finally:
        con.close()

    if verbose:
        print(f"[avg_price] 主口径＝{weight}（{SHARE_COLS[weight]}）｜起点 {start}｜终点 {end or '最新'}｜"
              f"{'全量重算' if rebuild else ('增量自 ' + since if since else '首次全量')}｜"
              f"含北交所={'是' if include_bj else '否'}", flush=True)

    ev_f = load_share_events(include_bj=include_bj, column=SHARE_COLS["float"])
    ev_t = load_share_events(include_bj=include_bj, column=SHARE_COLS["total"])
    events = ev_f if weight == "float" else ev_t
    if not events:
        return {"ok": False, "error": "capital 表无可用户本记录"}

    if with_sectors and not sectors:
        print("[avg_price] ⚠ 未找到任何行业成分文件（ths_sector_pool.json / sector_pool.json）"
              "→ 本次跳过板块维度"
              "（生成同花顺池：python scripts/build_ths_sector_pool.py；"
              "生成申万池：python scripts/build_sector_pool.py）", flush=True)
    if with_sectors and sectors and verbose:
        _ll = sectors.get("level_labels") or {}
        print(f"[avg_price] 行业真源：{sectors['label']}（{sectors['pool_file']}）｜"
              f"{_ll.get('l1', '一级')} {sectors['n_l1']} 个 / "
              f"{_ll.get('l2', '二级')} {sectors['n_l2']} 个｜成分 {sectors['n_members']} 只", flush=True)

    codes = sorted(set(ev_f) | set(ev_t))        # ★候选域＝至少有一种股本的股票
    # date -> [sum_mv(主), sum_shares(主), n(主), sum_mv(对照), sum_shares(对照), n(对照)]
    acc = {}
    # ★v3：等权算术平均 / 中位数用——同一成分域（有原始价且有流通股本）的收盘价，按日收集
    #   （日期独立性 ⇒ 增量构建只填新增那几天，内存与耗时都可控）
    close_by_date = {}
    n_price_rows = 0
    sect_on = bool(sectors)          # sectors 为 None 即 with_sectors=False

    # ── 板块聚合（与全A同一趟循环，零额外网络/IO）──────────────────────────
    #   稠密数组 [日期, 板块, 口径slot, (Σ市值, Σ股本, 只数)]；日期索引用 _trading_dates 预取。
    if sect_on:
        _dates = _trading_dates(start, end, since)
        _nd = len(_dates)
        _darr = np.array(_dates, dtype=object)
        _acc_all = np.zeros((_nd, 2, 3), dtype=np.float64)
        _acc_l1 = np.zeros((_nd, sectors["n_l1"], 2, 3), dtype=np.float64) if sectors["n_l1"] else None
        _acc_l2 = np.zeros((_nd, sectors["n_l2"], 2, 3), dtype=np.float64) if sectors["n_l2"] else None
        if verbose:
            _ll = sectors.get("level_labels") or {}
            print(f"[avg_price] 行业板块：{sectors['label']}（{sectors['pool_file']}）｜"
                  f"{_ll.get('l1', '一级')} {sectors['n_l1']} 个 / "
                  f"{_ll.get('l2', '二级')} {sectors['n_l2']} 个｜成分 {sectors['n_members']} 只｜"
                  f"成分快照 {sectors['asof']}｜交易日 {_nd} 个", flush=True)
    else:
        _dates, _nd = [], 0

    for i in range(0, len(codes), CHUNK):
        chunk = codes[i:i + CHUNK]
        df = _price_chunk(chunk, start, end, since)
        if df is None or df.empty:
            continue
        n_price_rows += len(df)
        df = df.sort_values(["code", "date"], kind="stable")
        code_arr = df["code"].to_numpy()
        dint = df["date"].str.replace("-", "", regex=False).astype(np.int64).to_numpy()
        close = df["close"].to_numpy(dtype=np.float64)

        sh_f = np.zeros(len(df), dtype=np.float64)
        sh_t = np.zeros(len(df), dtype=np.float64)
        bounds = np.flatnonzero(np.r_[True, code_arr[1:] != code_arr[:-1]])
        bounds = np.r_[bounds, len(df)]
        for a, b in zip(bounds[:-1], bounds[1:]):
            c = code_arr[a]
            sh_f[a:b] = shares_asof(ev_f, c, dint[a:b])
            sh_t[a:b] = shares_asof(ev_t, c, dint[a:b])

        # 每行 → 行业序号（df 已按 code 排序 ⇒ 用 np.repeat 展开，避免逐行查字典）
        if sect_on:
            uq, ucnt = np.unique(code_arr, return_counts=True)
            _l1u = np.fromiter((sectors["l1_id"].get(c, -1) for c in uq), dtype=np.int64, count=len(uq))
            _l2u = np.fromiter((sectors["l2_id"].get(c, -1) for c in uq), dtype=np.int64, count=len(uq))
            l1_rows = np.repeat(_l1u, ucnt)
            l2_rows = np.repeat(_l2u, ucnt)

        okpx = np.isfinite(close) & (close > 0)
        for slot, shv in ((0, sh_f), (3, sh_t)):
            good = (shv > 0) & okpx
            if not good.any():
                continue
            g_date = df["date"].to_numpy()[good]
            g_w = shv[good]
            g_mv = close[good] * g_w
            uniq, inv = np.unique(g_date, return_inverse=True)
            smv = np.bincount(inv, weights=g_mv)
            ssh = np.bincount(inv, weights=g_w)
            cnt = np.bincount(inv).astype(np.int64)
            for k, d in enumerate(uniq):
                rec = acc.get(d)
                if rec is None:
                    rec = acc[d] = [0.0, 0.0, 0, 0.0, 0.0, 0]
                rec[slot] += float(smv[k])
                rec[slot + 1] += float(ssh[k])
                rec[slot + 2] += int(cnt[k])

            # ★v3：主口径（slot 0）的同一成分域内，按日收集收盘价 → 供等权平均 / 中位数
            #   （用 stable argsort 分组，避免逐日布尔筛选的 O(n×天数)）
            if slot == 0:
                g_close = close[good]
                order = np.argsort(inv, kind="stable")
                inv_s = inv[order]
                gc_s = g_close[order]
                bnd = np.flatnonzero(np.r_[True, inv_s[1:] != inv_s[:-1]])
                bnd = np.r_[bnd, len(inv_s)]
                for a2, b2 in zip(bnd[:-1], bnd[1:]):
                    key = str(uniq[inv_s[a2]])
                    close_by_date.setdefault(key, []).append(gc_s[a2:b2])

            # 板块聚合（slot 0=流通口径，slot 3=总股本口径 → 数组槽位 0/1）
            if sect_on:
                sl = 0 if slot == 0 else 1
                di = np.searchsorted(_dates, g_date)
                if not np.array_equal(_darr[np.minimum(di, max(_nd - 1, 0))], g_date):
                    continue          # 日期集合不一致 → 本批跳过（不猜、不错配）
                _acc_all[:, sl, 0] += np.bincount(di, weights=g_mv, minlength=_nd)
                _acc_all[:, sl, 1] += np.bincount(di, weights=g_w, minlength=_nd)
                _acc_all[:, sl, 2] += np.bincount(di, minlength=_nd)
                for arr, ids, nsec in ((_acc_l1, l1_rows, sectors["n_l1"]),
                                       (_acc_l2, l2_rows, sectors["n_l2"])):
                    if arr is None or nsec <= 0:
                        continue
                    sid = ids[good]
                    m = sid >= 0
                    if not m.any():
                        continue
                    key = di[m] * nsec + sid[m]
                    arr[:, :, sl, 0] += np.bincount(key, weights=g_mv[m], minlength=_nd * nsec).reshape(_nd, nsec)
                    arr[:, :, sl, 1] += np.bincount(key, weights=g_w[m], minlength=_nd * nsec).reshape(_nd, nsec)
                    arr[:, :, sl, 2] += np.bincount(key, minlength=_nd * nsec).reshape(_nd, nsec)

    built_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    raw_rows = []
    for d in sorted(acc):
        mv_f, sh_f, n_f, mv_t, sh_t, n_t = acc[d]
        if n_f <= 0 or sh_f <= 0 or not np.isfinite(mv_f):
            continue                                  # 主口径（流通股本）必须成立才落库
        v_f = mv_f / sh_f
        v_t = (mv_t / sh_t) if (n_t > 0 and sh_t > 0 and np.isfinite(mv_t)) else None
        # ★v3：同一成分域的等权算术平均 / 中位数（同花顺 830000 算法未公开 → 并列计算备判定）
        _cl = close_by_date.get(str(d))
        if _cl:
            _arr = np.concatenate(_cl)
            v_s = float(np.mean(_arr))
            v_m = float(np.median(_arr))
        else:
            v_s = v_m = None
        raw_rows.append((d, v_f, int(n_f), mv_f, sh_f, v_t, mv_t, sh_t, built_at, v_s, v_m))

    # ★砍掉"覆盖爬坡期"的头部（2026-09-29 实测：bars.db 的 quant_data 原始价自 2016-01-04
    #   起只有 14 只，逐月爬升到 2016-03-30 的 531 只，2016-03-31 才跳到 2343 只（当年全市场
    #   约 2900 只）。爬坡期纳入的样本以高价大盘股为主，会把"平均股价"整体抬高
    #   （2016-01-04 算出 23.89 元，2016-03-31 只有 9.49 元——那是覆盖度差异，不是行情）。
    #   ★只在「首次 / 全量重算」时裁剪：增量构建只会追加最新交易日，此时窗口里只有新增的
    #     那几天，「其后 60 日中位数」就等于新值本身 → 首日会被误判成爬坡期而丢掉。
    #     历史头部在首次构建时已经裁过，增量无需（也不该）再裁。
    if since is None:
        rows, trim_info = _trim_head(raw_rows)
    else:
        rows, trim_info = raw_rows, None

    con = _open_out()
    try:
        con.executemany(
            "INSERT OR REPLACE INTO avg_price_daily "
            "(date,avg_price,n_stocks,sum_mv,sum_shares,"
            " avg_price_total,sum_mv_total,sum_shares_total,built_at,"
            " avg_price_simple,avg_price_median,src) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,'local')", rows)
        prev_meta = {}
        if trim_info is None:
            # 增量：沿用上次全量构建记录下的裁剪说明，不把「裁剪 0 天」写回去
            try:
                prev_meta = {str(k): str(v) for k, v in
                             con.execute("SELECT k, v FROM avg_price_meta").fetchall()}
            except Exception:
                prev_meta = {}
        _trim_rule = (f"丢弃首个满足 n_stocks ≥ {_TRIM_RATIO:.0%} × 其后 {_TRIM_WINDOW} 个交易日中位数 "
                      f"的交易日之前的全部数据（覆盖爬坡期）")
        meta = {
            "schema_ver": SCHEMA_VER,
            "metric": "流通市值加权平均价",
            "weight": weight,
            "formula": "sum(close_none * float_shares) / sum(float_shares)"
                       "  【＝全A流通市值 ÷ 全A流通股本】",
            "formula_total_side": "sum(close_none * total_shares) / sum(total_shares)  （对照列 avg_price_total）",
            # ★v3（2026-09-30）多规则：同花顺 830000「A股平均股价」的算法未公开，并列计算 4 条候选规则，
            #   展示口径由 display_rule 决定（load_series 读这一项），判定工具见 data/match_avg_price_rule.py。
            "display_rule": display_rule,
            "display_rule_label": RULE_LABELS.get(display_rule, display_rule),
            "rules": "float/total/simple/median → 列 avg_price / avg_price_total / avg_price_simple / avg_price_median",
            "formula_simple": "sum(close_none) / count(close_none)  （等权算术平均，列 avg_price_simple）",
            "formula_median": "median(close_none)  （中位数，列 avg_price_median）",
            "rule_note": ("★同花顺 830000 的算法未公开：本库对**同一成分域**并列计算 4 条候选规则；"
                          "展示用哪条由 display_rule 控制。可用 "
                          "`python data/match_avg_price_rule.py --spot <日期>=<同花顺读到的数值>` 判定并 --pin 锁定。"),
            "price_source": "bars.db::daily_bar adjust='none' (不复权收盘价)",
            "share_source": "finance_ext.db::capital.circulating_capital (流通股本, 股, 按 m_timetag as-of 前向填充)",
            "share_source_total": "finance_ext.db::capital.total_capital (总股本, 股, 同上)",
            "include_bj": "1" if include_bj else "0",
            "built_at": built_at,
            "last_build_dates": str(len(rows)),
            "trim_rule": _trim_rule if trim_info is not None else prev_meta.get("trim_rule", _trim_rule),
            "trim_dropped_dates": (str(trim_info["dropped"]) if trim_info is not None
                                   else prev_meta.get("trim_dropped_dates", "0")),
            "trim_dropped_span": (trim_info["span"] if trim_info is not None
                                  else prev_meta.get("trim_dropped_span", "")),
            "coverage_note": ("本地对照口径：流通市值加权平均价 = 全A流通市值 ÷ 全A流通股本，"
                              "即以每只股票的流通股本为权重做加权平均（指南针/同花顺「平均股价指数」口径）。"
                              "纳入口径为「当日有不复权收盘价 且 有已知流通股本」的 A 股（含北交所）；"
                              "停牌股与本地缺原始价的股票当日不计入，页面已给出每日纳入股票数。"),
        }
        # ★range_start/end/n_dates 只统计**本地口径段**（src 为空或 'local'）：
        #   扩展段（src='fsd'，见 data/build_avg_price_ext.py）补在本地起点之前，
        #   若把它算进来，"本地起点/裁剪说明"会被整体前移、二次扩展的边界也会算错。
        first = con.execute(
            "SELECT MIN(date), MAX(date), COUNT(*) FROM avg_price_daily "
            "WHERE src IS NULL OR src <> 'fsd'").fetchone()
        meta["range_start"], meta["range_end"], meta["n_dates"] = str(first[0]), str(first[1]), str(first[2])
        _all = con.execute("SELECT MIN(date), MAX(date), COUNT(*) FROM avg_price_daily").fetchone()
        meta["series_range_start"], meta["series_range_end"], meta["series_n_dates"] = (
            str(_all[0]), str(_all[1]), str(_all[2]))
        con.executemany("INSERT OR REPLACE INTO avg_price_meta VALUES (?,?)", list(meta.items()))

        # ── 行业板块序列落库 ────────────────────────────────────────────
        #   ★与全A共用同一个裁剪起点（cutoff = 全A 序列的首日），保证横向可比：
        #     否则各板块各自的覆盖爬坡期不同，同一张图上起点不一致、无法比较。
        n_sect = 0
        if sect_on and _nd:
            cutoff = rows[0][0] if rows else None
            srows, smeta = _sector_rows(sectors, _dates, _acc_all, _acc_l1, _acc_l2,
                                        built_at, cutoff)
            if not rebuild:
                # 增量：srows 本身只含新增日期（_dates 只覆盖 since 之后），直接 REPLACE 即可
                before = con.execute("SELECT COUNT(*) FROM avg_price_sector").fetchone()[0]
                con.executemany(
                    "INSERT OR REPLACE INTO avg_price_sector "
                    "(date,sector,avg_price,n_stocks,sum_mv,sum_shares,avg_price_total,built_at) "
                    "VALUES (?,?,?,?,?,?,?,?)", srows)
                after = con.execute("SELECT COUNT(*) FROM avg_price_sector").fetchone()[0]
                n_sect = after - before
            else:
                con.executemany(
                    "INSERT OR REPLACE INTO avg_price_sector "
                    "(date,sector,avg_price,n_stocks,sum_mv,sum_shares,avg_price_total,built_at) "
                    "VALUES (?,?,?,?,?,?,?,?)", srows)
                n_sect = len(srows)
            con.executemany(
                "INSERT OR REPLACE INTO avg_price_sector_meta "
                "(sector,level,name,parent,n_members,asof) VALUES (?,?,?,?,?,?)", smeta)
            sec_first = con.execute(
                "SELECT MIN(date), MAX(date), COUNT(DISTINCT sector), COUNT(*) "
                "FROM avg_price_sector").fetchone()
            meta2 = {"sector_source": f"{sectors['label']}（{sectors['pool_file']}）",
                     "sector_source_key": sectors.get("source") or "",
                     "sector_level_labels": json.dumps(sectors.get("level_labels") or {},
                                                       ensure_ascii=False),
                     "sector_asof": sectors["asof"] or "",
                     "sector_n_l1": str(sectors["n_l1"]), "sector_n_l2": str(sectors["n_l2"]),
                     "sector_n_members": str(sectors["n_members"]),
                     "sector_range_start": str(sec_first[0]), "sector_range_end": str(sec_first[1]),
                     "sector_n_sectors": str(sec_first[2]), "sector_n_rows": str(sec_first[3]),
                     "sector_note": ("板块序列为**本地自算口径**：Σ(不复权收盘价×流通股本)÷Σ(流通股本)，"
                                     "与本地全A（对照列 series[].v_local）同一趟计算、同一裁剪起点，"
                                     "可直接横向比较。★注意：全A 的**展示值**自 2026-11-28 起改用"
                                     "通达信 880003「平均股价」（外部口径，见 tdx_note / tdx 段），"
                                     "与板块对照时请用 v_local。成分股为**当前**"
                                     f"{sectors['label']}成分回溯快照（见 sector_asof），"
                                     "行业调整不回溯（同花顺只发布当前成分，与本库原申万池同性质）。")}
            con.executemany("INSERT OR REPLACE INTO avg_price_meta VALUES (?,?)", list(meta2.items()))
            meta.update(meta2)
        con.commit()
    finally:
        con.close()

    # ★2026-11-28 板块日K线：本次构建覆盖的交易日补/重算加权开/高/低。
    #   放在 build 事务关闭后单独一趟（只 UPDATE 三列，不碰扩展段）。
    _ohlc_info = None
    if sect_on and _nd:
        try:
            _ohlc_info = backfill_sector_ohlc(_dates[0], _dates[-1], verbose=verbose)
        except Exception as _e:  # noqa: BLE001
            print(f"[avg_price] ⚠ 板块 OHLC 回填失败（K线该段留空）：{str(_e)[:120]}", flush=True)

    # 无新增日（幂等的空跑，如日链在数据未到当日时先跑一遍）→ 汇报库内最后一行，
    # 而不是 "末日 None 元（0 只）"，避免日链日志看起来像失败。
    if rows:
        _r_last = (rows[-1][1], rows[-1][2], rows[-1][5])
    else:
        _r_last = (None, 0, None)
        try:
            con = _connect_read(OUT_DB)
            r = con.execute("SELECT avg_price,n_stocks,avg_price_total FROM avg_price_daily "
                            "ORDER BY date DESC LIMIT 1").fetchone()
            con.close()
            if r:
                _r_last = (r[0], r[1], r[2])
        except Exception:
            pass

    _dropped = trim_info["dropped"] if trim_info is not None else 0
    _span = trim_info["span"] if trim_info is not None else ""
    out = {"ok": True, "rows_written": len(rows), "price_rows": n_price_rows,
           "weight": weight,
           "range_start": meta["range_start"], "range_end": meta["range_end"],
           "n_dates": int(meta["n_dates"]),
           "n_stocks_last": (rows[-1][2] if rows else _r_last[1]),
           "avg_price_last": (round(rows[-1][1], 4) if rows
                              else (round(_r_last[0], 4) if _r_last[0] is not None else None)),
           "avg_price_total_last": (round(rows[-1][5], 4) if rows and rows[-1][5]
                                    else (round(_r_last[2], 4) if _r_last[2] is not None else None)),
           "incremental": since is not None,
           "no_new_dates": not rows,
           "trim_dropped": _dropped, "trim_span": _span,
           "elapsed": round(time.time() - t0, 1)}
    if verbose:
        if _dropped:
            print(f"[avg_price] 覆盖爬坡期已裁剪 {_dropped} 个交易日"
                  f"（{_span}）", flush=True)
        _pre = "无新增交易日（库已最新）｜" if not rows else ""
        print(f"[avg_price] {_pre}写入 {out['rows_written']} 个交易日｜"
              f"库内 {out['n_dates']} 日 {out['range_start']}~{out['range_end']}｜"
              f"末日 {out['avg_price_last']} 元（流通加权，{out['n_stocks_last']} 只）"
              f"｜对照总股本加权 {out['avg_price_total_last']} 元｜"
              f"{out['elapsed']}s", flush=True)
    return out


# ══════════════════════════════════════════════════════════════════
# 读取（API 层唯一入口）
# ══════════════════════════════════════════════════════════════════
def load_series(start: str = None, end: str = None, rule: str = None) -> list:
    """按日升序返回 [{"d","v","n","vt","rule","v_all"}...]；库缺失返回 []。

    rule（★v3 2026-09-30）：展示用哪条规则 —— float/total/simple/median。
      缺省读 avg_price_meta.display_rule（构建时由 config/params.yaml::avg_price.display_rule 写入），
      再缺省 float；旧库缺列时自动退回 avg_price。
      v_all 附带同日 4 条规则的取值（供页面/判定工具直接对照，不额外查库）。
    """
    if not OUT_DB.exists():
        return []
    con = _connect_read(OUT_DB)
    try:
        have = {r[1] for r in con.execute("PRAGMA table_info(avg_price_daily)").fetchall()}
        cols = ["date", "avg_price", "n_stocks"]
        if "avg_price_total" in have:
            cols.append("avg_price_total")
        for c in ("avg_price_simple", "avg_price_median"):
            if c in have:
                cols.append(c)
        if rule is None:
            try:
                r = con.execute("SELECT v FROM avg_price_meta WHERE k='display_rule'").fetchone()
                rule = str(r[0]) if r and r[0] else None
            except Exception:
                rule = None
        rule = rule if rule in RULE_COLS else DEFAULT_RULE
        if RULE_COLS[rule] not in have:
            rule = DEFAULT_RULE
        # 展示列：主列 avg_price 名字特殊（历史列名），其余按 RULE_COLS 取
        show_col = "avg_price" if rule == "float" else RULE_COLS[rule]
        sel = ", ".join(cols)
        q = f"SELECT {sel} FROM avg_price_daily"
        args, where = [], []
        if start:
            where.append("date >= ?")
            args.append(start)
        if end:
            where.append("date <= ?")
            args.append(end)
        if where:
            q += " WHERE " + " AND ".join(where)
        q += " ORDER BY date"
        rows = con.execute(q, args).fetchall()
    except Exception:
        return []
    finally:
        try:
            con.close()
        except Exception:
            pass
    if not rows:
        return []
    idx = {c: i for i, c in enumerate(cols)}
    out = []
    for r in rows:
        def _f(name):
            i = idx.get(name)
            if i is None:
                return None
            v = r[i]
            return float(v) if v is not None else None
        v_show = _f(show_col)
        if v_show is None:                    # 该日该规则缺值（如 simple/median 未算）→ 退回 float 主列
            v_show = _f("avg_price")
            if v_show is None:
                continue
        out.append({
            "d": r[idx["date"]], "v": v_show, "n": int(r[idx["n_stocks"]]),
            "vt": _f("avg_price_total"), "rule": rule,
            # 同日 4 条规则取值（float/total/simple/median），供页面并列展示与口径判定
            "v_all": {"float": _f("avg_price"), "total": _f("avg_price_total"),
                      "simple": _f("avg_price_simple"), "median": _f("avg_price_median")},
        })
    return out


def load_meta() -> dict:
    """构建元信息（口径/来源/时间/覆盖）；库缺失返回 {}"""
    if not OUT_DB.exists():
        return {}
    con = _connect_read(OUT_DB)
    try:
        rows = con.execute("SELECT k, v FROM avg_price_meta").fetchall()
    except Exception:
        return {}
    finally:
        try:
            con.close()
        except Exception:
            pass
    return {str(k): str(v) for k, v in rows}


# ══════════════════════════════════════════════════════════════════
# ★2026-09-30 同花顺 830000「A股平均股价」通道（唯一外部口径）
#   数据来源：同花顺 PC 客户端本地历史文件 → data/ingest_ths_avg_price.py
#   为什么必须走本地文件：830000 属于同花顺客户端内部「统计指数」（市场 URSI），
#   公开行情接口（d.10jqka.com.cn 的 hs_/bk_/zs_ 命名空间）与同花顺官方数据服务
#   （fuyao，4 个指数目录）都不提供它 —— 详见 ingest 脚本头部实测记录。
# ══════════════════════════════════════════════════════════════════
def load_ths_series(start: str = None, end: str = None) -> list:
    """同花顺 830000 逐日序列 [{"d","v","o","h","l","n"(None),"src"}]，升序；未接入 → []"""
    if not OUT_DB.exists():
        return []
    try:
        con = _connect_read(OUT_DB)
    except Exception:
        return []
    try:
        tabs = {r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "ths_avg_price" not in tabs:
            return []
        q = "SELECT date, close, open, high, low FROM ths_avg_price"
        args, where = [], []
        if start:
            where.append("date >= ?")
            args.append(start)
        if end:
            where.append("date <= ?")
            args.append(end)
        if where:
            q += " WHERE " + " AND ".join(where)
        q += " ORDER BY date"
        rows = con.execute(q, args).fetchall()
    except Exception:
        return []
    finally:
        try:
            con.close()
        except Exception:
            pass
    out = []
    for d, c, o, h, l in rows:                       # noqa: E741
        if c is None:
            continue
        out.append({"d": str(d), "v": float(c),
                    "o": (float(o) if o is not None else None),
                    "h": (float(h) if h is not None else None),
                    "l": (float(l) if l is not None else None),
                    "n": None, "src": "ths"})
    return out


def ths_status() -> dict:
    """830000 接入状态（页面/接口口径说明直接用，缺失不崩）"""
    out = {"available": False, "code": "830000", "name": "A股平均股价",
           "market": "URSI", "rows": 0, "range_start": None, "range_end": None,
           "source_file": "", "source_mtime": "", "parser": "", "built_at": ""}
    if not OUT_DB.exists():
        return out
    try:
        con = _connect_read(OUT_DB)
    except Exception:
        return out
    try:
        tabs = {r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "ths_avg_price" not in tabs:
            return out
        n, d0, d1 = con.execute(
            "SELECT COUNT(*), MIN(date), MAX(date) FROM ths_avg_price").fetchone()
        out.update({"available": bool(n), "rows": int(n or 0),
                    "range_start": d0, "range_end": d1})
        if "ths_avg_price_meta" in tabs:
            m = {str(k): str(v) for k, v in
                 con.execute("SELECT k, v FROM ths_avg_price_meta").fetchall()}
            out["code"] = m.get("ths_code") or out["code"]
            out["name"] = m.get("ths_name") or out["name"]
            out["market"] = m.get("ths_market") or out["market"]
            out["source_file"] = m.get("ths_source_file") or ""
            out["source_mtime"] = m.get("ths_source_mtime") or ""
            out["parser"] = m.get("ths_parser") or ""
            out["built_at"] = m.get("ths_built_at") or ""
    except Exception:
        return out
    finally:
        try:
            con.close()
        except Exception:
            pass
    return out


# ══════════════════════════════════════════════════════════════════
# ★2026-11-28 通达信 880003「平均股价」通道（全A 唯一展示口径）
#   数据来源：通达信金融终端 `vipdoc/sh/lday/sh880003.day` → data/ingest_tdx_avg_price.py。
#   为什么不再本地自算：业主 2026-11-28 明确「不需要本地自己计算」；实测 880003 收盘
#   = 全部有价 A 股（含北交所）不复权收盘价的等权算术平均（2026-11-27：22.13 vs 22.1317），
#   而本地 avg_price_simple 要求「当日有已知流通股本」（5,518 只 vs 5,562 只），系统性偏低。
#   历史起点：2011-10-19（终端对 880003 只提供到这一天）。
# ══════════════════════════════════════════════════════════════════
def load_tdx_series(start: str = None, end: str = None) -> list:
    """通达信 880003 逐日序列 [{"d","v","o","h","l","n"(None),"src"}]，升序；未接入 → []"""
    if not OUT_DB.exists():
        return []
    try:
        con = _connect_read(OUT_DB)
    except Exception:
        return []
    try:
        tabs = {r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "tdx_avg_price" not in tabs:
            return []
        q = "SELECT date, close, open, high, low FROM tdx_avg_price"
        args, where = [], []
        if start:
            where.append("date >= ?")
            args.append(start)
        if end:
            where.append("date <= ?")
            args.append(end)
        if where:
            q += " WHERE " + " AND ".join(where)
        q += " ORDER BY date"
        rows = con.execute(q, args).fetchall()
    except Exception:
        return []
    finally:
        try:
            con.close()
        except Exception:
            pass
    out = []
    for d, c, o, h, l in rows:                       # noqa: E741
        if c is None:
            continue
        out.append({"d": str(d), "v": float(c),
                    "o": (float(o) if o is not None else None),
                    "h": (float(h) if h is not None else None),
                    "l": (float(l) if l is not None else None),
                    "n": None, "src": "tdx"})
    return out


def tdx_status() -> dict:
    """880003 接入状态（页面/接口口径说明直接用，缺失不崩）"""
    out = {"available": False, "code": "880003", "name": "平均股价",
           "market": "SH", "rows": 0, "range_start": None, "range_end": None,
           "source_file": "", "source_mtime": "", "parser": "", "built_at": "",
           # ★2026-11-30 一键更新（7709）状态：最近更新时刻/模式/最新值
           "last_update": "", "last_mode": "", "last_date": "", "last_close": None,
           "live_source": "", "snapshot_at": ""}
    if not OUT_DB.exists():
        return out
    try:
        con = _connect_read(OUT_DB)
    except Exception:
        return out
    try:
        tabs = {r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "tdx_avg_price" not in tabs:
            return out
        n, d0, d1 = con.execute(
            "SELECT COUNT(*), MIN(date), MAX(date) FROM tdx_avg_price").fetchone()
        out.update({"available": bool(n), "rows": int(n or 0),
                    "range_start": d0, "range_end": d1})
        if "tdx_avg_price_meta" in tabs:
            m = {str(k): str(v) for k, v in
                 con.execute("SELECT k, v FROM tdx_avg_price_meta").fetchall()}
            out["code"] = m.get("tdx_code") or out["code"]
            out["name"] = m.get("tdx_name") or out["name"]
            out["market"] = m.get("tdx_market") or out["market"]
            out["source_file"] = m.get("tdx_source_file") or ""
            out["source_mtime"] = m.get("tdx_source_mtime") or ""
            out["parser"] = m.get("tdx_parser") or ""
            out["built_at"] = m.get("tdx_built_at") or ""
            out["last_update"] = m.get("tdx_last_update") or ""
            out["last_mode"] = m.get("tdx_last_mode") or ""
            out["last_date"] = m.get("tdx_last_date") or ""
            out["last_close"] = (float(m["tdx_last_close"])
                                 if str(m.get("tdx_last_close") or "").strip()
                                 not in ("", "None") else None)
            out["live_source"] = m.get("tdx_live_source") or ""
            out["snapshot_at"] = m.get("tdx_last_snapshot") or ""
    except Exception:
        return out
    finally:
        try:
            con.close()
        except Exception:
            pass
    return out


def _merge_tdx_series(local: list, tdx: list) -> list:
    """通达信 880003 → 展示序列（**只保留 880003 覆盖的交易日**，不再拼接本地自算段）。

    · v       展示值 = 880003 收盘
    · v_local 同日本地自算值（display_rule，缺省 simple）——**仅作对照/校验**，不参与展示
    · n       当日**本地**纳入股票数（880003 不公布成分数；仅当本地同日有行时给出）
    · vt      同日本地总股本加权值（对照口径）
    ★不再回落到本地自算：880003 未覆盖的日期（2011-10-19 之前）直接不出现在序列里。
    """
    lm = {s["d"]: s for s in local or []}
    out = []
    for t in tdx or []:
        d = t["d"]
        l = lm.get(d)                                   # noqa: E741
        out.append({"d": d, "v": float(t["v"]),
                    "n": (int(l["n"]) if l else None),
                    "vt": (l.get("vt") if l else None),
                    "v_local": (round(float(l["v"]), 6) if l else None),
                    "o": t.get("o"), "h": t.get("h"), "l": t.get("l"),
                    "src": "tdx"})
    return out


def _merge_ths_series(local: list, ths: list) -> list:
    """本地口径 ∪ 同花顺 830000（同花顺优先）→ 展示序列。

    · v       展示值：有 830000 用 830000 收盘，否则用本地流通市值加权值（src 标注来源）
    · v_local 同日本地流通市值加权值（仅当两源都有值时给出，供页面/校验对照）
    · n       当日**本地**纳入股票数（同花顺不公布成分数；830000 独有日 → None）
    · vt      同日本地总股本加权值（对照口径）
    """
    lm = {s["d"]: s for s in local or []}
    tm = {s["d"]: s for s in ths or []}
    out = []
    for d in sorted(set(lm) | set(tm)):
        l = lm.get(d)                                   # noqa: E741
        t = tm.get(d)
        if t is not None:
            out.append({"d": d, "v": float(t["v"]),
                        "n": (int(l["n"]) if l else None),
                        "vt": (l.get("vt") if l else None),
                        "v_local": (round(float(l["v"]), 6) if l else None),
                        "o": t.get("o"), "h": t.get("h"), "l": t.get("l"),
                        "src": "ths"})
        else:
            out.append({"d": d, "v": float(l["v"]), "n": int(l["n"]), "vt": l.get("vt"),
                        "v_local": None, "o": None, "h": None, "l": None, "src": "local"})
    return out


def _cov_stats(vals: list) -> dict:
    """覆盖统计（忽略 None：同花顺独有日没有本地纳入数）"""
    v = sorted(x for x in vals if x is not None)
    if not v:
        return {"n_min": None, "n_max": None, "n_median": None, "n_last": None, "n_days": 0}
    return {"n_min": v[0], "n_max": v[-1], "n_median": v[len(v) // 2],
            "n_last": v[-1], "n_days": len(v)}


def ths_diff_stats(series: list, src: str = "ths") -> dict:
    """外部口径（ths=830000 / tdx=880003）与本地自算值的逐日对照统计（元 / %）"""
    pairs = [(s["d"], float(s["v"]), float(s["v_local"]))
             for s in series or []
             if s.get("src") == src and s.get("v_local") is not None]
    if not pairs:
        return {"n": 0}
    diffs = [t - l for _, t, l in pairs]                # noqa: E741
    pcts = [(t / l - 1) * 100 for _, t, l in pairs if l]
    ad = sorted(abs(x) for x in diffs)
    ap = sorted(abs(x) for x in pcts)
    n = len(diffs)
    return {
        "n": n,
        "diff_mean": round(sum(diffs) / n, 6),
        "diff_abs_mean": round(sum(ad) / n, 6),
        "diff_abs_max": round(ad[-1], 6),
        "diff_pct_mean": round(sum(pcts) / len(pcts), 4) if pcts else None,
        "diff_pct_abs_mean": round(sum(ap) / len(ap), 4) if ap else None,
        "diff_pct_abs_max": round(ap[-1], 4) if ap else None,
        "matched_start": pairs[0][0], "matched_end": pairs[-1][0],
        "last_ths": round(pairs[-1][1], 4), "last_local": round(pairs[-1][2], 4),
        "last_diff": round(pairs[-1][1] - pairs[-1][2], 4),
        "last_diff_pct": round((pairs[-1][1] / pairs[-1][2] - 1) * 100, 4) if pairs[-1][2] else None,
    }



# ══════════════════════════════════════════════════════════════════
# 行业板块读取（接口层）
# ══════════════════════════════════════════════════════════════════
def load_sectors() -> list:
    """板块清单（动态下发，前端不硬编码任何行业名）。

    返回 [{"sector","level","name","parent","n_members","asof","n_dates"}]，
    按 全A → 一级 → 二级 排序；附 each 板块的可用交易日数（前端可显示）。
    """
    if not OUT_DB.exists():
        return []
    con = _connect_read(OUT_DB)
    try:
        rows = con.execute(
            "SELECT m.sector, m.level, m.name, m.parent, m.n_members, m.asof, "
            "       (SELECT COUNT(*) FROM avg_price_sector s WHERE s.sector=m.sector) "
            "FROM avg_price_sector_meta m").fetchall()
    except Exception:
        return []
    finally:
        try:
            con.close()
        except Exception:
            pass
    order = {"all": 0, "l1": 1, "l2": 2}
    out = [{"sector": r[0], "level": r[1] or "", "name": r[2] or r[0],
            "parent": r[3] or "", "n_members": r[4], "asof": r[5] or "",
            "n_dates": int(r[6] or 0)} for r in rows]
    out.sort(key=lambda x: (order.get(x["level"], 9), x["parent"], x["name"]))
    # ★2026-11-28 全A 展示名随数据源走：通达信 880003 优先（业主指定，不再本地自算）；
    #   830000 仅作兼容保留；两者都未接入时用**本地自算**口径名（含 display_rule 短名）。
    _tdx = tdx_status()
    _st = ths_status()
    _r = (load_meta().get("display_rule") or DEFAULT_RULE)
    if _tdx.get("available"):
        _nm = f"{_tdx.get('name') or 'A股平均股价'}（通达信 {_tdx.get('code') or '880003'}）"
    elif _st.get("available"):
        _nm = f"{_st.get('name') or 'A股平均股价'}（同花顺 {_st.get('code') or '830000'}）"
    else:
        _nm = f"A股平均股价（本地自算·{RULE_SHORT.get(_r, _r)}）"
    for x in out:
        if x["sector"] == "ALL":
            x["name"] = _nm
            x["tdx"] = bool(_tdx.get("available"))
            x["ths"] = bool(_st.get("available"))
            x["local_rule"] = _r
            # ★2026-11-28 全A 的交易日数以 880003 序列为准（avg_price_sector 的 ALL 行是本地口径）
            if _tdx.get("available") and _tdx.get("rows"):
                x["n_dates"] = int(_tdx["rows"])
    return out


def load_sector_series(sector: str, start: str = None, end: str = None) -> list:
    """某板块的逐日序列；与 load_series 同结构 [{"d","v","n","vt","o","h","l"}]

    ★2026-11-28：带上加权开/高/低（本地段有 OHLC，2000~2016 扩展段为 None）。
    """
    if not OUT_DB.exists() or not sector:
        return []
    con = _connect_read(OUT_DB)
    try:
        q = ("SELECT date, avg_price, n_stocks, avg_price_total, "
             "       avg_open, avg_high, avg_low FROM avg_price_sector "
             "WHERE sector = ?")
        args = [sector]
        if start:
            q += " AND date >= ?"
            args.append(start)
        if end:
            q += " AND date <= ?"
            args.append(end)
        q += " ORDER BY date"
        rows = con.execute(q, args).fetchall()
    except Exception:
        return []
    finally:
        try:
            con.close()
        except Exception:
            pass
    return [{"d": r[0], "v": float(r[1]), "n": int(r[2]),
             "vt": (float(r[3]) if r[3] is not None else None),
             "o": (float(r[4]) if r[4] is not None else None),
             "h": (float(r[5]) if r[5] is not None else None),
             "l": (float(r[6]) if r[6] is not None else None)} for r in rows]


def load_sector_pack(sector: str = "ALL", start: str = None, end: str = None) -> dict:
    """某板块的「一次取全」数据包，结构与 load_pack 完全一致（页面复用同一套渲染）。

    sector = 'ALL' 时直接读全A主表（与 load_pack 同源，保证与门户/历史口径一致）。
    """
    if not sector or sector.upper() == "ALL":
        pack = load_pack(start, end)
        if pack.get("ok"):
            # ★全A 的口径名随数据源走：通达信 880003 → 同花顺 830000 → 本地自算（兼容回退）
            _tdx = pack.get("tdx") or {}
            _ths = pack.get("ths") or {}
            if _tdx.get("active"):
                _nm = (f"{_tdx.get('name') or 'A股平均股价'}（通达信 {_tdx.get('code') or '880003'}）")
            elif _ths.get("active"):
                _nm = (f"{_ths.get('name') or 'A股平均股价'}（同花顺 {_ths.get('code') or '830000'}）")
            else:
                _r = (pack.get("rules") or {}).get("display_rule") or DEFAULT_RULE
                _nm = f"A股平均股价（本地自算·{RULE_SHORT.get(_r, _r)}）"
            pack["sector"] = {"sector": "ALL", "level": "all", "name": _nm,
                              "parent": "", "n_members": None, "asof": ""}
        return pack

    series = load_sector_series(sector, start, end)
    if not series:
        return {"ok": False, "error": f"板块无数据：{sector}",
                "hint": "先运行 python data/build_avg_price.py --rebuild 生成板块序列"}
    meta = load_meta()
    info = next((x for x in load_sectors() if x["sector"] == sector), None)
    years = _year_summary(series)
    ns = [s["n"] for s in series]
    ns_sorted = sorted(ns)
    last, prev = series[-1], (series[-2] if len(series) > 1 else series[-1])

    # ★有 OHLC 的板块（2016-03-31 起）用高/低；扩展段（无 OHLC）用收盘——与日K线一致
    def _hi(s):
        return s["h"] if s.get("h") is not None else s["v"]

    def _lo(s):
        return s["l"] if s.get("l") is not None else s["v"]

    i_hi = max(range(len(series)), key=lambda k: _hi(series[k]))
    i_lo = min(range(len(series)), key=lambda k: _lo(series[k]))
    pack = {
        "ok": True,
        "series": series,
        "years": years,
        "monthly": _monthly_matrix(series),   # ★年×月 月度增幅矩阵（页面底部表格）
        "meta": meta,
        "sector": info or {"sector": sector, "level": "", "name": sector,
                           "parent": "", "n_members": None, "asof": ""},
        "coverage": {"n_min": ns_sorted[0], "n_max": ns_sorted[-1],
                     "n_median": ns_sorted[len(ns_sorted) // 2], "n_last": ns[-1]},
        "overview": {
            "start": series[0]["d"], "end": series[-1]["d"], "n_dates": len(series),
            "last": round(last["v"], 4), "last_date": last["d"], "last_n": last["n"],
            "prev": round(prev["v"], 4), "prev_date": prev["d"],
            "chg": round(last["v"] - prev["v"], 4),
            "chg_pct": round((last["v"] / prev["v"] - 1) * 100, 2) if prev["v"] else None,
            "high": round(_hi(series[i_hi]), 4), "low": round(_lo(series[i_lo]), 4),
            "high_date": series[i_hi]["d"], "low_date": series[i_lo]["d"],
            "base": round(series[0]["v"], 4),
            "last_total": (round(last["vt"], 4) if last.get("vt") is not None else None),
            "metric": meta.get("metric") or "流通市值加权平均价",
        },
    }
    return pack


def _prev_ym(ym: str) -> str:
    """'2017-01' → '2016-12'（跨年）"""
    y, m = int(ym[:4]), int(ym[5:7])
    m -= 1
    if m == 0:
        y, m = y - 1, 12
    return f"{y:04d}-{m:02d}"


def _monthly_matrix(series: list) -> dict:
    """月度增幅矩阵（年 × 月），用于页面底部的表格。

    ★口径（用户 2026-09-30 指定）：某年某月的增幅 =
        （本月**最后一个交易日**的收盘价 ÷ **上个月最后一个交易日**的收盘价 − 1）× 100%
      即**链式环比**——1 月的基准是**上一年 12 月的最后一个交易日**，不是本年第一天，也不是自然月初。

    返回：
      years      列头年份（由数据推导，动态）      ["2016", ..., "2026"]
      months     行头月份                          [1..12]
      chg        12 × len(years) 百分比（None=无数据，如序列起点前的月份、当年未到的月份）
      base_v / end_v       基准/本月收盘值
      base_date / end_date 基准/本月最后一个交易日（None 表示该月无数据）
    """
    if not series:
        return {"years": [], "months": list(range(1, 13)),
                "chg": [], "base_v": [], "end_v": [], "base_date": [], "end_date": []}
    last_of = {}                                   # 'YYYY-MM' -> (date, value)
    for s in series:
        last_of[s["d"][:7]] = (s["d"], float(s["v"]))
    years = sorted({ym[:4] for ym in last_of})
    months = list(range(1, 13))
    chg, bv, ev, bd, ed = [], [], [], [], []
    for m in months:
        row_c, row_bv, row_ev, row_bd, row_ed = [], [], [], [], []
        for y in years:
            ym = f"{y}-{m:02d}"
            cur = last_of.get(ym)
            prev = last_of.get(_prev_ym(ym))
            if cur is None:
                row_c.append(None); row_bv.append(None); row_ev.append(None)
                row_bd.append(None); row_ed.append(None)
                continue
            row_ev.append(round(cur[1], 4)); row_ed.append(cur[0])
            if prev is None or prev[1] == 0:        # 上个月无数据（序列起点所在月）→ 增幅留空
                row_c.append(None); row_bv.append(None); row_bd.append(None)
            else:
                row_c.append(round((cur[1] / prev[1] - 1) * 100, 2))
                row_bv.append(round(prev[1], 4)); row_bd.append(prev[0])
        chg.append(row_c); bv.append(row_bv); ev.append(row_ev); bd.append(row_bd); ed.append(row_ed)
    return {"years": years, "months": months, "chg": chg,
            "base_v": bv, "end_v": ev, "base_date": bd, "end_date": ed}


def _year_summary(series: list, split_years: dict = None) -> list:
    """按年汇总（用于页面年度切换按钮）：天数/首末值/年内最高最低/区间涨跌幅"""
    if split_years is None:
        split_years = {}
    out = []
    for s in series:
        y = s["d"][:4]
        cur = split_years.get(y)
        if cur is None:
            split_years[y] = {"year": y, "n": 1, "first": s["v"], "last": s["v"],
                              "first_d": s["d"], "last_d": s["d"],
                              "high": s["v"], "low": s["v"], "vmin": s["v"], "vmax": s["v"]}
        else:
            cur["n"] += 1
            cur["last"] = s["v"]
            cur["last_d"] = s["d"]
            if s["v"] > cur["high"]:
                cur["high"] = s["v"]
            if s["v"] < cur["low"]:
                cur["low"] = s["v"]
    for y in sorted(split_years):
        c = split_years[y]
        c["chg_pct"] = round((c["last"] / c["first"] - 1) * 100, 2) if c["first"] else None
        for k in ("first", "last", "high", "low"):
            c[k] = round(c[k], 4)
        c.pop("vmin", None)
        c.pop("vmax", None)
        out.append(c)
    return out


# ══════════════════════════════════════════════════════════════════════════════
# ★2026-10-06 区间涨跌幅矩阵（A股 + 各行业板块平均股价；页面 /market 新卡片）
#
#   口径：涨跌幅 = (期末值 ÷ 期初值 − 1) × 100%
#     期初/期末值 = 该板块在**区间边界日、或边界日之前最近一个有效交易日**的平均股价
#     （不复权 ⇒ 与主图 series[].v、月度增幅表**同源同值**）
#
#   ★为什么必须写「或之前」：avg_price_sector 实测（2026-10-06）有 **126/321** 个板块存在
#     停牌式空日（例 881167.TI 6283/6482 行）⇒ 直接按「date = 边界日」取值，这些板块会整列空值。
#
#   ★两端口径差异（务必不要「优化」掉）：
#     · 行业板块行 → avg_price_sector（本地流通市值加权），同花顺不发布「行业平均股价」
#     · 全A（ALL）行 → **页面主序列**（通达信 880003 优先，见 load_pack/_merge_tdx_series）
#       avg_price_sector 里也有 sector='ALL'，但那是**本地流通市值加权**值，与主图/月度增幅表
#       的等权口径不同，区间涨跌幅会明显不同 ⇒ ALL 行必须用主序列重算，否则同一页面上
#       会出现两个不一样的「A股」数字。
#
#   性能（实测 2026-10-06）：一次取 8 个边界日整列 = 2568 行 / 16 ms；相关子查询逐板块回退
#     要 13,882 ms（已弃用）⇒ 这里用「整列 IN 查询 + 仅对缺口逐条索引回退」。
# ══════════════════════════════════════════════════════════════════════════════


def _axis_dates(con: sqlite3.Connection) -> list:
    """全局交易日轴：与 avg_price_sector 同源 ⇒ 边界日必然落在轴上，无需另按交易日历推算。

    ★不用系统日期、不用 trading_calendar：板块表自己的日期集合就是本卡片的可用集（as_of 派生）。
    """
    return [str(r[0]) for r in con.execute(
        "SELECT DISTINCT date FROM avg_price_sector ORDER BY date").fetchall()]


def _shift_months(iso: str, n: int) -> str:
    """ISO 日期往前 n 个自然月；日超出目标月天数时收敛到该月最后一天（09-30 −6 → 03-30）。"""
    y, m, d = int(iso[:4]), int(iso[5:7]), int(iso[8:10])
    t = (y * 12 + (m - 1)) - int(n)
    y2, m2 = divmod(t, 12)
    m2 += 1
    return "%04d-%02d-%02d" % (y2, m2, min(d, calendar.monthrange(y2, m2)[1]))


def _norm_iso(v) -> str:
    """接受 '20240101' / '2024-1-1' / '2024/01/01' → '2024-01-01'；空或非法 → None。"""
    s = str(v or "").strip().replace("/", "-").replace(".", "-")
    if not s:
        return None
    m = re.match(r"^(\d{4})(\d{2})(\d{2})$", s)
    if m:
        return "%s-%s-%s" % m.groups()
    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})$", s)
    if not m:
        return None
    mo, dd = int(m.group(2)), int(m.group(3))
    if not (1 <= mo <= 12 and 1 <= dd <= 31):
        return None
    return "%s-%02d-%02d" % (m.group(1), mo, dd)


def _parse_custom_range(custom) -> tuple:
    """'起~止'（分隔符也接受 ','）→ (起, 止)；任一侧留空＝None。无法解析 → (None, None)。"""
    if not custom:
        return (None, None)
    s = str(custom).strip()
    sep = "~" if "~" in s else ("," if "," in s else None)
    if sep is None:
        # 只给单边（如 '2024-01-01'）：按「起始」理解
        one = _norm_iso(s)
        return (one, None) if one else (None, None)
    a, _, b = s.partition(sep)
    return (_norm_iso(a), _norm_iso(b))


def _all_display_series() -> list:
    """页面主序列（全A）：通达信 880003 优先（★2026-11-28 业主指定），830000 兼容，本地仅最后兜底。"""
    tdx = load_tdx_series()
    if tdx:
        return _merge_tdx_series(load_series(), tdx)
    local = load_series()
    ths = load_ths_series()
    if not local and not ths:
        return []
    return _merge_ths_series(local, ths) if ths else local


def _boundary_values(con: sqlite3.Connection, axis: list, idxs: list) -> dict:
    """{轴下标 i: {sector: (date, 均价)}} = 各板块在 axis[i] 或其之前最近一个有效交易日的值。

    快路径：一次把全部边界日整列取回（`date IN (...)`，走全表扫描但行数少）。
    慢路径：仅对「该板块在该边界日没有行」的缺口，用 idx_avg_price_sector(sector,date) 逐条回退。
    """
    if not idxs:
        return {}
    dates = sorted({axis[i] for i in idxs})
    exact = {}
    for k in range(0, len(dates), 800):           # 防 SQLite 变量数上限
        chunk = dates[k:k + 800]
        q = ("SELECT sector, date, avg_price FROM avg_price_sector WHERE date IN (%s)"
             % ",".join("?" * len(chunk)))
        for sec, d, v in con.execute(q, chunk):
            if v is not None:
                exact[(str(sec), str(d))] = float(v)
    secs = [str(r[0]) for r in
            con.execute("SELECT sector FROM avg_price_sector_meta").fetchall()]
    out = {i: {} for i in idxs}
    for i in idxs:
        d = axis[i]
        for sec in secs:
            v = exact.get((sec, d))
            if v is not None:
                out[i][sec] = (d, v)
    for i in idxs:
        d = axis[i]
        for sec in secs:
            if sec in out[i]:
                continue
            r = con.execute("SELECT date, avg_price FROM avg_price_sector "
                            "WHERE sector=? AND date<=? ORDER BY date DESC LIMIT 1",
                            (sec, d)).fetchone()
            if r is not None and r[1] is not None:
                out[i][sec] = (str(r[0]), float(r[1]))
    return out


def load_sector_changes(custom: str = None, ranges=None) -> dict:
    """A股 + 各行业板块平均股价的**区间涨跌幅**矩阵（页面 /market 新卡片）。

    custom：可选自定义区间 '起~止'（'2024-01-01~2026-06-30' / '20240101~20260630'；
            任一侧留空＝该侧取全序列端点）。解析成功后作为**最后一列**追加在预设区间之后。

    返回 {ok, asof, unit, ranges|cols, rows, stats, ...}：
      ranges/cols[i] = {key,label,kind,start,end,n_days,custom}
        · kind='all' 时 start=None（期初逐板块自算，各板块起点不同，从 2000-01-04 起陆续上市）
      rows[j] = {sector,name,level,parent,n_members,n_first,n_last,chg,v0,v1,sd,ed}
        · chg/v0/v1/sd/ed 与 cols **等长**；None = 该板块在该区间无有效两端值
    """
    cfg = _cfg()
    rngs = _norm_change_ranges(ranges if ranges is not None else cfg.get("ranges"))
    if not OUT_DB.exists():
        return {"ok": False, "error": "平均股价库不存在：%s" % OUT_DB,
                "hint": "先运行 python data/build_avg_price.py --rebuild"}
    con = _connect_read(OUT_DB)
    try:
        axis = _axis_dates(con)
        if not axis:
            return {"ok": False, "error": "avg_price_sector 无数据",
                    "hint": "先运行 python data/build_avg_price.py --rebuild --sectors"}
        asof = axis[-1]
        last_i = len(axis) - 1

        # 1) 预设区间 → 轴上下标（i0=None 表示 kind='all'：期初逐板块自算）
        spec = []
        for r in rngs:
            kind = r["kind"]
            if kind == "days":
                i0 = max(0, last_i - int(r["n"]))
            elif kind == "months":
                i0 = min(last_i, bisect.bisect_left(axis, _shift_months(asof, int(r["n"]))))
            elif kind == "ytd":
                i0 = min(last_i, bisect.bisect_left(axis, asof[:4] + "-01-01"))
            else:
                i0 = None
            spec.append({"key": r["key"], "label": r["label"], "kind": kind,
                         "i0": i0, "i1": last_i})

        # 2) 自定义区间：追加为最后一列（前端每次只带一个；重复调用即替换）
        if custom:
            c0, c1 = _parse_custom_range(custom)
            j0 = bisect.bisect_left(axis, c0) if c0 else 0
            j1 = (bisect.bisect_right(axis, c1) - 1) if c1 else last_i
            j0 = max(0, min(j0, last_i))
            j1 = max(0, min(j1, last_i))
            spec.append({"key": "custom", "label": "自定义", "kind": "custom",
                         "i0": j0, "i1": j1, "bad": j1 < j0,
                         "want": "%s~%s" % (c0 or "最早", c1 or "最新")})

        # 3) 边界取值（一次批量）
        idxs = sorted({s["i1"] for s in spec} |
                      {s["i0"] for s in spec if s["i0"] is not None})
        bnd = _boundary_values(con, axis, idxs)

        # 4) 期初（各板块自己序列的首个有效交易日）——仅当存在 kind='all' 时才查
        first = {}
        if any(s["kind"] == "all" for s in spec):
            for sec, d, v in con.execute(
                    "SELECT s.sector, s.date, s.avg_price FROM avg_price_sector s "
                    "JOIN (SELECT sector, MIN(date) AS md FROM avg_price_sector "
                    "      GROUP BY sector) m "
                    "ON m.sector = s.sector AND m.md = s.date"):
                if v is not None:
                    first[str(sec)] = (str(d), float(v))

        # 5) 逐板块 × 逐区间
        sectors = load_sectors()
        rows = []
        for x in sectors:
            sec = x["sector"]
            chg, v0, v1, sd, ed = [], [], [], [], []
            for s in spec:
                a = first.get(sec) if s["kind"] == "all" else bnd.get(s["i0"], {}).get(sec)
                b = bnd.get(s["i1"], {}).get(sec)
                # bad＝自定义区间起点晚于终点：整列留空（前端会先校验，这里防直接调接口）
                if not s.get("bad") and a and b and a[1] and b[0] >= a[0]:
                    chg.append(round((b[1] / a[1] - 1) * 100, 2))
                    v0.append(round(a[1], 4))
                    v1.append(round(b[1], 4))
                    sd.append(a[0])
                    ed.append(b[0])
                else:
                    chg.append(None)
                    v0.append(None)
                    v1.append(None)
                    sd.append(None)
                    ed.append(None)
            rows.append({"sector": sec, "name": x.get("name") or sec,
                         "level": x.get("level") or "", "parent": x.get("parent") or "",
                         "n_members": x.get("n_members"), "chg": chg,
                         "v0": v0, "v1": v1, "sd": sd, "ed": ed})

        # 6) ★全A 行改用页面主序列（通达信 880003）重算 —— 见文件头注释
        all_ser = _all_display_series()
        if all_ser:
            ds = [y["d"] for y in all_ser]
            vs = [y["v"] for y in all_ser]
            for row in rows:
                if row["sector"] != "ALL":
                    continue
                chg, v0, v1, sd, ed = [], [], [], [], []
                for s in spec:
                    if s.get("bad"):
                        chg.append(None); v0.append(None); v1.append(None)
                        sd.append(None); ed.append(None)
                        continue
                    if s["kind"] == "all":
                        a_i = 0
                    else:
                        a_i = bisect.bisect_right(ds, axis[s["i0"]]) - 1
                    b_i = bisect.bisect_right(ds, axis[s["i1"]]) - 1
                    ok = (a_i >= 0 and b_i >= 0 and b_i >= a_i and vs[a_i])
                    if ok:
                        chg.append(round((vs[b_i] / vs[a_i] - 1) * 100, 2))
                        v0.append(round(vs[a_i], 4))
                        v1.append(round(vs[b_i], 4))
                        sd.append(ds[a_i])
                        ed.append(ds[b_i])
                    else:
                        chg.append(None)
                        v0.append(None)
                        v1.append(None)
                        sd.append(None)
                        ed.append(None)
                row["chg"], row["v0"], row["v1"] = chg, v0, v1
                row["sd"], row["ed"] = sd, ed
                row["src"] = ("tdx" if any(y.get("src") == "tdx" for y in all_ser)
                              else ("ths" if any(y.get("src") == "ths" for y in all_ser)
                                    else "local"))

        # 7) 逐列统计（前端做排序/着色，后端只给分布）
        stats = []
        for k, s in enumerate(spec):
            vals = [r["chg"][k] for r in rows if r["chg"][k] is not None]
            stats.append({"key": s["key"], "n": len(vals),
                          "up": sum(1 for v in vals if v > 0),
                          "down": sum(1 for v in vals if v < 0),
                          "flat": sum(1 for v in vals if v == 0),
                          "mean": round(sum(vals) / len(vals), 2) if vals else None,
                          "max": max(vals) if vals else None,
                          "min": min(vals) if vals else None})

        cols = [{"key": s["key"], "label": s["label"], "kind": s["kind"],
                 "start": (None if s["kind"] == "all" else axis[s["i0"]]),
                 "end": axis[s["i1"]],
                 "n_days": (None if s["kind"] == "all" else s["i1"] - s["i0"] + 1),
                 "custom": (s["kind"] == "custom"),
                 "bad": bool(s.get("bad")),
                 "want": s.get("want")} for s in spec]

        meta = load_meta()
        return {"ok": True, "asof": asof, "unit": "%", "metric": "区间涨跌幅",
                "axis_start": axis[0], "axis_end": asof, "axis_n": len(axis),
                "n_sectors": len(rows),
                "cols": cols, "ranges": cols,          # ranges=别名，前端读哪个都行
                "rows": rows, "stats": stats,
                "ranges_source": "config/params.yaml::avg_price.ranges",
                "custom": custom or None,
                "custom_raw": (spec[-1].get("want") if spec and spec[-1]["kind"] == "custom" else None),
                "rule_note": ("板块＝本库 avg_price_sector 流通市值加权口径（同花顺不发布行业"
                              "平均股价）；全A＝页面主序列（通达信 880003 优先）"),
                "built_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "meta": meta,
                "n_sectors_total": len(rows)}
    finally:
        con.close()


def load_pack(start: str = None, end: str = None) -> dict:
    """页面/API 一次取全：序列 + 年度汇总 + 元信息 + 概览统计 + 覆盖诊断。

    ★2026-11-28（业主指令：替换掉「本地自算·等权算术平均」）：
      全A 展示口径 = **通达信 880003「平均股价」**（data/ingest_tdx_avg_price.py 入库）：
        · series[].v       = 880003 收盘（只保留 880003 覆盖的交易日；2011-10-19 起）
        · series[].v_local = 同日本地自算值（display_rule，缺省 simple）——只作对照，不参与展示
        · series[].n       = 同日本地纳入股票数（880003 不公布成分数）
      880003 未接入时**不再回退本地自算**（业主明确「不需要本地自己计算」）⇒ 返回 ok=false + 接入命令；
      同花顺 830000 通道保留为兼容（仅当 880003 为空且 830000 有数据时启用）。
    """
    local = load_series(start, end)
    tdx = load_tdx_series(start, end)
    ths = [] if tdx else load_ths_series(start, end)
    if not tdx and not ths:
        return {
            "ok": False,
            "error": "A股平均股价未接入：通达信 880003 序列为空",
            "hint": ("在通达信金融终端下载 880003 日线后运行 "
                     "python data/ingest_tdx_avg_price.py"
                     "（库不存在时先 python data/build_avg_price.py --rebuild）；"
                     "日链每天会自动同步"),
        }
    if tdx:
        src, st = "tdx", tdx_status()
        series = _merge_tdx_series(local, tdx)
    else:
        src, st = "ths", ths_status()
        series = _merge_ths_series(local, ths)
    meta = dict(load_meta())
    local_rule = (local[-1].get("rule") if local else None) or meta.get("display_rule") or DEFAULT_RULE
    if local_rule not in RULE_COLS:
        local_rule = DEFAULT_RULE
    rule_label = RULE_SHORT.get(local_rule, local_rule)
    metric_local = f"A股平均股价（本地自算·{rule_label}）"
    if src == "tdx":
        metric = f"{st.get('name') or 'A股平均股价'}（通达信 {st.get('code') or '880003'}）"
        meta["metric"] = metric
        meta["metric_local"] = metric_local
        meta["metric_unavailable"] = ""
        meta["tdx_note"] = (
            f"全A序列取自通达信 {st.get('code')}「{st.get('name') or '平均股价'}」："
            f"{st.get('range_start')} ~ {st.get('range_end')}（{st.get('rows')} 个交易日），"
            f"来源文件 {st.get('source_file')}（解析 {st.get('parser')}，文件时间 "
            f"{st.get('source_mtime')}，入库 {st.get('built_at')}）。"
            "880003 ≈ 全部有价 A 股（含北交所）不复权收盘价的等权算术平均；"
            "原「本地自算·等权算术平均」不再作为全A展示口径，仅保留为对照列 series[].v_local。"
            f"★历史起点 {st.get('range_start')} 是通达信终端对 880003 提供的首日，此前无该指数数据。")
    else:
        metric = f"{st.get('name') or 'A股平均股价'}（同花顺 {st.get('code') or '830000'}）"
        meta["metric"] = metric
        meta["metric_local"] = metric_local
        meta["ths_note"] = (
            f"全A序列取自同花顺 {st.get('code')}「{st.get('name')}」："
            f"{st.get('range_start')} ~ {st.get('range_end')}（{st.get('rows')} 个交易日），"
            f"来源文件 {st.get('source_file')}（解析 {st.get('parser')}，入库 {st.get('built_at')}）。"
            "本库自算值保留为对照列 series[].v_local，校验见 python data/verify_ths_avg_price.py。")
    # ★4 条候选规则的最新值（页面口径说明 / 判定工具都用它，不额外查库）
    rules_latest = {}
    if local:
        va = (local[-1].get("v_all") or {})
        rules_latest = {k: round(float(v), 4) for k, v in va.items() if v is not None}
    years = _year_summary(series)
    cov = _cov_stats([s.get("n") for s in series])
    last, prev = series[-1], (series[-2] if len(series) > 1 else series[-1])
    # ★2026-11-28 880003 有 OHLC ⇒ 全A 区间极值用**当日最高/最低**（与日K线一致）；
    #   行业板块/830000 只有收盘 ⇒ 仍用收盘极值（不伪造 OHLC）。
    def _hi(s):
        return s["h"] if (src == "tdx" and s.get("h") is not None) else s["v"]

    def _lo(s):
        return s["l"] if (src == "tdx" and s.get("l") is not None) else s["v"]

    i_hi = max(range(len(series)), key=lambda k: _hi(series[k]))
    i_lo = min(range(len(series)), key=lambda k: _lo(series[k]))
    diff = ths_diff_stats(series, src)
    ths_st = st if src == "ths" else ths_status()
    tdx_st = st if src == "tdx" else tdx_status()
    return {
        "ok": True,
        "series": series,
        "years": years,
        "monthly": _monthly_matrix(series),   # ★年×月 月度增幅矩阵（页面底部表格）
        "meta": meta,
        # ★2026-11-28 通达信 880003（全A 唯一展示口径）+ 与本地对照列的逐日差异统计
        "tdx": {**tdx_st, "active": src == "tdx", "diff": (diff if src == "tdx" else {"n": 0})},
        # ★同花顺 830000 兼容通道（880003 未接入时才可能 active）
        "ths": {**ths_st, "active": src == "ths", "diff": (diff if src == "ths" else {"n": 0})},
        # ★本地自算的候选规则（display_rule 决定对照列取值；latest 是末日 4 条规则的取值）
        "rules": {"display_rule": local_rule, "label": RULE_SHORT.get(local_rule, local_rule),
                  "labels": dict(RULE_SHORT), "latest": rules_latest,
                  "latest_date": (local[-1]["d"] if local else None),
                  "n_rules": len(RULE_COLS)},
        # ★2026-10-01 free-stockdb 扩展段：本地口径（bars.db，自 2016-03-31）**之前**的历史补齐段。
        #   两段同表同规则、按 avg_price_daily.src 区分（'local' / 'fsd'）；
        #   这里把两段的边界与两源交叉校验一并下发，页面据此如实标注"哪一段来自哪个源"。
        "ext": {
            "active": bool(meta.get("ext_range_start")),
            "source": meta.get("ext_source"),
            "range_start": meta.get("ext_range_start"), "range_end": meta.get("ext_range_end"),
            "n_dates": (int(meta["ext_n_dates"])
                        if str(meta.get("ext_n_dates") or "").isdigit() else None),
            "built_at": meta.get("ext_built_at"),
            "prefixes": meta.get("ext_prefixes"),
            "sector_rows": meta.get("ext_sector_rows"),
            "sector_source": meta.get("ext_sector_source"),
            "note": meta.get("ext_note"),
            "cross_check": (json.loads(meta["ext_cross_check"])
                            if meta.get("ext_cross_check") else None),
            "local_range_start": meta.get("range_start"),
            "local_range_end": meta.get("range_end"),
            "local_n_dates": (int(meta["n_dates"])
                              if str(meta.get("n_dates") or "").isdigit() else None),
        },
        "coverage": cov,
        "overview": {
            "start": series[0]["d"], "end": series[-1]["d"], "n_dates": len(series),
            "last": round(last["v"], 4), "last_date": last["d"],
            # ★880003 不公布成分数 ⇒ 全A 视图不展示「纳入 N 只」（同日本地只数是另一口径）
            "last_n": (None if src == "tdx" else last.get("n")),
            "prev": round(prev["v"], 4), "prev_date": prev["d"],
            "chg": round(last["v"] - prev["v"], 4),
            "chg_pct": round((last["v"] / prev["v"] - 1) * 100, 2) if prev["v"] else None,
            "high": round(_hi(series[i_hi]), 4), "low": round(_lo(series[i_lo]), 4),
            # ★全区间极值对应的交易日（页面要「标出对应的时间点」）
            "high_date": series[i_hi]["d"], "low_date": series[i_lo]["d"],
            "base": round(series[0]["v"], 4),
            # 对照口径（总股本加权 / 本库自算）末日值：口径说明里给出，便于与外部软件对读
            "last_total": (round(last["vt"], 4) if last.get("vt") is not None else None),
            "last_local": (round(last["v_local"], 4) if last.get("v_local") is not None else None),
            "metric": metric,
            "local_rule": local_rule,
            "source": src,
        },
    }


def _diag() -> int:
    """逐年覆盖诊断：交易日数 / 纳入股票数 / 主口径与对照口径区间 / 裁剪说明"""
    pack = load_pack()
    if not pack.get("ok"):
        print(pack.get("error"), "→", pack.get("hint"))
        return 1
    meta = pack["meta"]
    ov = pack["overview"]
    _w = ("equal（880003 等权）" if (pack.get("tdx") or {}).get("active")
          else meta.get("weight"))
    print(f"指标：{ov.get('metric')}（主口径 weight={_w}）")
    print(f"覆盖：{ov['start']} ~ {ov['end']}（{ov['n_dates']} 个交易日）")
    print(f"纳入股票数：中位 {pack['coverage']['n_median']}，"
          f"区间 {pack['coverage']['n_min']} ~ {pack['coverage']['n_max']}")
    # ★2026-11-28 通达信 880003（全A 展示口径）+ 与本地对照列的逐日差异
    _tdx = pack.get("tdx") or {}
    if _tdx.get("active"):
        _d = _tdx.get("diff") or {}
        print(f"通达信 {_tdx.get('code')}「{_tdx.get('name')}」："
              f"{_tdx.get('range_start')} ~ {_tdx.get('range_end')}（{_tdx.get('rows')} 个交易日）｜"
              f"源 {_tdx.get('source_file')}")
        if _d.get("n"):
            print(f"  与本地自算对照列对照：共同 {_d['n']} 日｜日均绝对偏差 "
                  f"{_d['diff_abs_mean']:.4f} 元（{_d['diff_pct_abs_mean']:.4f}%）｜"
                  f"最大 {_d['diff_abs_max']:.4f} 元（{_d['diff_pct_abs_max']:.4f}%）")
    else:
        _ths = pack.get("ths") or {}
        if _ths.get("active"):
            print(f"同花顺 {_ths.get('code')}「{_ths.get('name')}」："
                  f"{_ths.get('range_start')} ~ {_ths.get('range_end')}（{_ths.get('rows')} 个交易日）")
        else:
            print("通达信 880003：未接入 → 接口返回 ok=false（不再回退本地自算）")
    # ★2026-11-28 本地自算的候选规则（仅供对照/行业维度；全A 展示已改用通达信 880003）
    _rules = pack.get("rules") or {}
    _r = _rules.get("display_rule") or meta.get("display_rule") or DEFAULT_RULE
    print(f"本地对照口径 display_rule={_r}（{RULE_SHORT.get(_r, _r)}）｜候选规则："
          + "/".join(RULE_COLS.keys()))
    if _rules.get("latest"):
        print(f"  {_rules.get('latest_date')} 各规则取值：" +
              "｜".join(f"{k}={v:.4f}" for k, v in _rules["latest"].items()))
    if ov.get("last_total") is not None:
        print(f"末日对照：本地自算 {ov.get('last_local') or ov['last']} 元 ｜ "
              f"总股本加权 {ov['last_total']} 元")
    if meta.get("trim_dropped_dates") not in (None, "0"):
        print(f"已裁剪覆盖爬坡期：{meta.get('trim_dropped_dates')} 个交易日"
              f"（{meta.get('trim_dropped_span')}）")
    print(f"\n{'年份':<6}{'天数':>6}{'日均股票数':>12}{'年初':>10}{'年末':>10}{'涨跌%':>10}"
          f"{'年内高':>10}{'年内低':>10}")
    byy = {}
    for s in pack["series"]:
        if s.get("n") is not None:
            byy.setdefault(s["d"][:4], []).append(s["n"])
    for y in pack["years"]:
        arr = byy.get(y["year"]) or [0]
        print(f"{y['year']:<6}{y['n']:>6}{sum(arr)/len(arr):>12.0f}"
              f"{y['first']:>10.2f}{y['last']:>10.2f}{y['chg_pct']:>10.2f}"
              f"{y['high']:>10.2f}{y['low']:>10.2f}")
    print(f"\n口径：{meta.get('formula')}")
    print(f"对照：{meta.get('formula_total_side')}")
    print(f"价格源：{meta.get('price_source')}")
    print(f"股本源：{meta.get('share_source')}")
    print(f"裁剪规则：{meta.get('trim_rule')}")
    print(f"构建时间：{meta.get('built_at')}")
    return 0


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="平均股价：通达信 880003 展示口径 + 本地自算（行业维度/对照，见 data/ingest_tdx_avg_price.py）")
    ap.add_argument("--start", default=None, help="起始交易日 YYYY-MM-DD（缺省取配置/2016-01-01）")
    ap.add_argument("--end", default=None, help="截止交易日 YYYY-MM-DD")
    ap.add_argument("--rebuild", action="store_true", help="清空后全量重算（口径变更必须）")
    ap.add_argument("--no-bj", action="store_true", help="排除北交所")
    ap.add_argument("--weight", default=None, choices=["float", "total"],
                    help="主口径：float=流通市值加权（缺省）/ total=总股本加权；两者都会计算并落库")
    ap.add_argument("--rule", default=None, choices=list(RULE_COLS),
                    help="展示用的本地自算规则：float（缺省）/ total / simple / median"
                         "（4 条规则都会计算并落库，见 data/match_avg_price_rule.py 判定）")
    ap.add_argument("--no-sector", action="store_true",
                    help="不构建行业板块维度（只算全A，快一些）")
    ap.add_argument("--sector-source", default=None, choices=["ths", "sw"],
                    help="行业真源：ths=同花顺行业（缺省，881 行业 + 884 细分）/ sw=申万行业"
                         "（真源变化会自动全量重算板块维度）")
    ap.add_argument("--sectors", action="store_true", help="只列出库内板块清单，不构建")
    ap.add_argument("--backfill-ohlc", action="store_true",
                    help="只重算板块日K线的加权开/高/低（2016-03-31 起，原地 UPDATE）")
    ap.add_argument("--diag", action="store_true", help="只打印覆盖诊断，不构建")
    args = ap.parse_args()

    if args.sectors:
        secs = load_sectors()
        if not secs:
            print("板块清单为空：先跑 python data/build_avg_price.py --rebuild")
            return 1
        print(f"共 {len(secs)} 个板块（含全A）")
        for s in secs:
            pad = "  " if s["level"] == "l2" else ""
            print(f"  [{s['level']:<3}] {pad}{s['sector']:<14} {s['name']:<26} "
                  f"← {(s['parent'] or '—'):<10} 成分 {s['n_members']} 只｜{s['n_dates']} 日")
        return 0
    if args.diag:
        return _diag()
    if args.backfill_ohlc:
        r = backfill_sector_ohlc(start=args.start or "2016-01-01", end=args.end)
        return 0 if r.get("ok") else 1
    r = build(start=args.start, end=args.end, rebuild=args.rebuild,
              include_bj=(False if args.no_bj else None), weight=args.weight,
              with_sectors=(not args.no_sector), display_rule=args.rule,
              sector_source=args.sector_source)
    return 0 if r.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
