# -*- coding: utf-8 -*-
"""factors/ext_levistock_factors.py — levistock（开盘红/财联社）三族信号的**因子化**定义 ★2026-10-04

## 定位
第十二批把 levistock 的数据落到 `data/cache/sentiment_ext.db`（15 表 / 15,685 行）；
本模块把其中**能构成横截面因子**的三族信号翻译成日频因子，供九步入池验证链（`validation/levistock_nine_step.py`）裁决。

## 三族信号 → 6 个候选因子（**全部 candidate，未过验证链不得 active**）

| 因子 | 族 | 口径（t 日收盘可知 ⇒ t+1 开盘可用） |
|---|---|---|
| `kph_wind_flag` | 风向标 | t 日**是否被开盘红列入"风向标"名单**（1/0；全市场横截面完整） |
| `kph_wind_cnt_5` | 风向标 | 近 5 个交易日入选次数（0..5） |
| `kph_evt_net_5` | 事件流 | 近 5 日 (正面事件点名次数 − 负面事件点名次数)；`TagShuXing` 2=正 / 0=负 |
| `kph_evt_pos_5` | 事件流 | 近 5 日正面事件点名次数 |
| `kph_evt_neg_5` | 事件流 | 近 5 日负面事件点名次数（**预期方向为负**，方向由实测 ICIR 定） |
| `kph_breadth_beta` | 市场宽度 | `beta60_i,t × 宽度动量_t`（宽度动量 = 当日上涨家数占比 − 其 20 日均值，**市场级**信号 × **个股级** beta） |

## 三条口径纪律（写进因子定义，防止后人误用）
1. **市场级 ≠ 横截面**：`market_breadth_kph` 的 10 档涨跌分布/涨跌停家数是**市场级时间序列**，
   **没有横截面** ⇒ ICIR/分层那套对它**不适用**。本模块只把它做成**条件暴露**因子
   （`kph_breadth_beta`：用"宽度扩张/收缩"给高 beta 股加权），其时间序列本身的择时价值另议。
2. **不带 `f4`（当日涨跌幅）**：开盘红风向标行里的 `f4` 是**当日已实现涨幅**（收盘才知），
   拿它当信号等于做"次日反转"，与本族"被点名"语义不同 ⇒ 本模块**不使用** `f4` 作因子输入
   （它仍在库里，供研究时对照）。
3. **缺失=0 而不是 NaN**：风向标/事件点名是"稀疏的正向标记"，未入选的股票**当日得 0 分**
   （而不是从横截面里消失）—— 否则每天的截面会只剩 26 只，ICIR 没有意义。

## 数据边界（必须与结论一起读）
* 上游可回溯性已实测（`_tmp/probe_kph_depth.py`）：`HisZhangFuDetail`（宽度）**2024-06-04 起**有值；
  `HisDaBanList` PidType=6（风向标）2023-06 起；`GetPMSL_PMLD`（事件流）2020-06 起。
  ⇒ 本族有效窗口 = **2024-06-04 ~ 2026-09-30**（≈560 交易日），**未覆盖 2021-2023**。
* 事件流的 `stocks` 字段是上游给的**相关股票**（一段事件可点名多只），本模块按"点名次数"计数，
  **不做权重**（上游未给权重）。

用法：
    from factors.ext_levistock_factors import FACTORS, load_signals, compute
    sig = load_signals()
    df = compute("kph_wind_flag", panel, sig)      # panel = bt_runner._get_panel(...)
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

__all__ = ["FACTORS", "SIGNAL_DB", "load_signals", "compute", "compute_many", "load_breadth",
           "SOURCE"]

SIGNAL_DB = BASE / "data" / "cache" / "sentiment_ext.db"
SOURCE = "levistock（开盘红 kaipanhong.com：风向标 / 盘面事件流 / 10 档涨跌分布）"
CATEGORY = "ext_levistock"

# ★方向一律由**实测 ICIR** 决定后回填（此处先给预期方向，仅作阅读提示；未跑验证链不得消费）
FACTORS: dict[str, dict] = {
    "kph_wind_flag": {
        "cn": "开盘红风向标·当日入选", "family": "另类数据", "kind": "cross_sectional",
        "direction": 1, "expect": "正向（被点名=当日强关注）",
        "logic": "t 日被开盘红列入'风向标'名单 → 1，否则 0；名单由上游按盘面人气/强度筛出。",
        "tables": ["pool_rows_kph(pool_type='wind')"],
    },
    "kph_wind_cnt_5": {
        "cn": "开盘红风向标·近5日入选次数", "family": "另类数据", "kind": "cross_sectional",
        "direction": 1, "expect": "正向（持续被点名=持续强）",
        "logic": "近 5 个交易日进入风向标名单的次数（0..5）——把'偶发'与'持续'分开。",
        "tables": ["pool_rows_kph(pool_type='wind')"],
    },
    "kph_evt_net_5": {
        "cn": "盘面事件流·近5日净点名", "family": "另类数据", "kind": "cross_sectional",
        "direction": 1, "expect": "正向（正面事件多=强）",
        "logic": "近 5 日 (正面事件点名次数 − 负面事件点名次数)；正面=大单一字/直线拉升/趋势新高…，"
                 "负面=人气股杀跌/权重杀跌…（`TagShuXing` 2=正 / 0=负）。",
        "tables": ["market_flow_kph"],
    },
    "kph_evt_pos_5": {
        "cn": "盘面事件流·近5日正面点名", "family": "另类数据", "kind": "cross_sectional",
        "direction": 1, "expect": "正向",
        "logic": "近 5 日正面事件点名次数（只看正面，不与负面相减）。",
        "tables": ["market_flow_kph"],
    },
    "kph_evt_neg_5": {
        "cn": "盘面事件流·近5日负面点名", "family": "另类数据", "kind": "cross_sectional",
        "direction": -1, "expect": "负向（被点名杀跌=弱）",
        "logic": "近 5 日负面事件点名次数（人气股杀跌/权重杀跌…）。",
        "tables": ["market_flow_kph"],
    },
    "kph_breadth_beta": {
        "cn": "宽度动量×60日β", "family": "量价", "kind": "cross_sectional",
        "direction": 1, "expect": "正向（宽度扩张期高β占优）",
        "logic": "score = beta60_i,t × breadth_mom_t，其中 breadth_mom = 当日上涨家数占比 − 其 20 日均值。"
                 "★这是把**市场级**宽度信号转成**横截面**因子的唯一正当做法（条件暴露），"
                 "宽度序列本身的择时价值不在 ICIR 口径内。",
        "tables": ["market_breadth_kph"],
    },
}

_NEED = ("wind_mem", "evt_pos", "evt_neg")


# ---------------------------------------------------------------- 信号装载
def _q(sql: str, params=()) -> list:
    if not SIGNAL_DB.exists():
        raise FileNotFoundError(f"信号库不存在：{SIGNAL_DB}（先跑数据源软件 fetch sentiment/market_flow 与写入器）")
    con = sqlite3.connect(f"file:{SIGNAL_DB.as_posix()}?mode=ro", uri=True)
    try:
        return con.execute(sql, params).fetchall()
    finally:
        con.close()


def load_breadth() -> pd.DataFrame:
    """市场级宽度日序列（index=YYYY-MM-DD）。"""
    cols = ["as_of", "zt", "dt", "sjzt", "sjdt", "stzt", "stdt", "rise_num", "fall_num",
            "flat_num", "qscln"] + [f"rise_{i}" for i in range(1, 11)] + [f"fall_{-i}" for i in range(1, 11)]
    # ★列名必须加引号：`fall_-1` 未加引号会被 SQLite 解析成 `fall_ - 1`（实测报 no such column: fall_）
    sel = ",".join(f'"{c}"' for c in cols)
    rows = _q(f"SELECT {sel} FROM market_breadth_kph ORDER BY as_of")
    df = pd.DataFrame(rows, columns=cols)
    if df.empty:
        return df
    df["as_of"] = df["as_of"].astype(str)
    df = df.set_index("as_of").sort_index()
    num = df.apply(pd.to_numeric, errors="coerce")
    tot = (num["rise_num"] + num["fall_num"]).replace(0, np.nan)
    # 上涨家数占比 / 涨停占比 / 跌停占比 / 强势股占比（涨幅 5% 以上档：rise_6..rise_10）
    num["rise_ratio"] = num["rise_num"] / tot
    num["limit_ratio"] = num["zt"] / (num["zt"] + num["dt"]).replace(0, np.nan)
    num["strong_ratio"] = (num[[f"rise_{i}" for i in range(6, 11)]].sum(axis=1)) / tot
    num["weak_ratio"] = (num[[f"fall_{-i}" for i in range(6, 11)]].sum(axis=1)) / tot
    return num


def _attr_kind(v) -> str:
    """事件属性归一：上游 `TagShuXing` 2=正面 / 0=负面 / 1=中性。

    ★★**必须按数值比较**：本表 `tag_attr` 列落库是 REAL/INTEGER（列不在写入器的 `_TEXT_COLS` 里），
    用 `str(v) == "2"` 会得到 `"2.0"` ⇒ **全部事件被误判成中性**（实测踩到：`evt_pos`/`evt_neg` 全空）。
    本函数单独抽出来是为了**可被自测直接断言**（见 `validation/selftest_levistock_factors.py` A3）。
    """
    try:
        return {2: "pos", 0: "neg"}.get(int(v), "neu")
    except (TypeError, ValueError):
        return "neu"


def load_signals(start: str = "", end: str = "") -> dict:
    """装载三族信号 → {'wind_mem','evt_pos','evt_neg','evt_neu','breadth'}（date×code / date×metric）。"""
    where, p = [], []
    if start:
        where.append("as_of>=?"); p.append(start)
    if end:
        where.append("as_of<=?"); p.append(end)
    w = (" WHERE " + " AND ".join(where)) if where else ""

    wr = _q(f"SELECT as_of, code FROM pool_rows_kph WHERE pool_type='wind'{'' if not w else ' AND ' + ' AND '.join(where)} ORDER BY as_of",
            tuple(p))
    wind = (pd.DataFrame(wr, columns=["date", "code"]).assign(v=1.0)
            .pivot_table(index="date", columns="code", values="v", aggfunc="max")
            if wr else pd.DataFrame())
    if not wind.empty:
        wind.index = wind.index.astype(str)
        wind.columns = wind.columns.astype(str).str.zfill(6)

    er = _q(f"SELECT as_of, tag_attr, stocks FROM market_flow_kph{w} ORDER BY as_of", tuple(p))
    recs = []
    for d, attr, stocks in er:
        if not stocks:
            continue
        # ★tag_attr 落库是 REAL/INTEGER（列不入 _TEXT_COLS）⇒ 必须按**数值**比较（见 `_attr_kind`）
        a = _attr_kind(attr)
        for c in str(stocks).split(","):
            c = c.strip()
            if len(c) == 6 and c.isdigit():
                recs.append((str(d), c, a))
    ev = pd.DataFrame(recs, columns=["date", "code", "attr"]) if recs else pd.DataFrame()
    piv = {}
    for a in ("pos", "neg", "neu"):
        sub = ev[ev["attr"] == a] if not ev.empty else ev
        piv[a] = (sub.groupby(["date", "code"]).size().unstack(fill_value=0)
                  if not sub.empty else pd.DataFrame())
    return {"wind_mem": wind, "evt_pos": piv["pos"], "evt_neg": piv["neg"], "evt_neu": piv["neu"],
            "breadth": load_breadth()}


# ---------------------------------------------------------------- 因子求值
def _align(df: pd.DataFrame, panel: dict) -> pd.DataFrame:
    """把稀疏信号对齐到面板网格（缺失**填 0**，见模块头注释§3）。

    ★★**代码格式陷阱（本仓已记在 AGENTS.md，这里再踩一次）**：面板（`bt_runner._load_prices` /
    `DailyCache`）的列是 **`'000001.SZ'` 带后缀**，而本模块的股票级信号是 DB 里的 **6 位裸码** ——
    直接 `reindex(columns=panel列)` 会**全部对不上、静默变全 0**（实测：`有信号日=0`、ICIR=None）。
    故这里先把两侧都归一到 6 位再对齐，最后改回面板列名。
    """
    idx = panel["close"].index
    cols = panel["close"].columns
    if df is None or df.empty:
        return pd.DataFrame(0.0, index=idx, columns=cols)
    d = df.copy()
    d.index = pd.Index([str(x)[:10] for x in d.index])
    d.columns = pd.Index([str(c)[:6] for c in d.columns])
    d = d.loc[:, ~pd.Index(d.columns).duplicated()]
    d = d.reindex(index=pd.Index([str(x)[:10] for x in idx]),
                  columns=pd.Index([str(c)[:6] for c in cols]))
    d.columns = cols
    return d.fillna(0.0).astype(float)


def _beta(closes: pd.DataFrame, window: int = 60) -> pd.DataFrame:
    from backtest.bt_runner import _compute_beta
    return _compute_beta(closes.astype(float), window=window)


def compute(name: str, panel: dict, sig: dict) -> pd.DataFrame:
    """求值单个因子 → DataFrame(index=交易日, columns=代码)，**大=好**（方向未定前不做取反）。"""
    closes = panel["close"]
    if name.startswith("kph_wind"):
        m = _align(sig["wind_mem"], panel)
        return m if name == "kph_wind_flag" else m.rolling(5, min_periods=1).sum()
    if name.startswith("kph_evt"):
        pos = _align(sig["evt_pos"], panel)
        neg = _align(sig["evt_neg"], panel)
        pos5 = pos.rolling(5, min_periods=1).sum()
        neg5 = neg.rolling(5, min_periods=1).sum()
        if name == "kph_evt_net_5":
            return pos5 - neg5
        return pos5 if name == "kph_evt_pos_5" else neg5
    if name == "kph_breadth_beta":
        b = sig["breadth"]
        if b is None or b.empty:
            return pd.DataFrame(np.nan, index=closes.index, columns=closes.columns)
        mom = (b["rise_ratio"] - b["rise_ratio"].rolling(20, min_periods=5).mean()).rename("breadth_mom")
        idx = pd.Index([str(x)[:10] for x in closes.index])
        m = mom.reindex(idx)
        if m.isna().all():                      # 信号日期与面板日期不重叠 → 如实返回 NaN（不编造）
            return pd.DataFrame(np.nan, index=closes.index, columns=closes.columns)
        beta = _beta(closes)
        return beta.mul(m.reindex(beta.index).fillna(0.0), axis=0)
    raise KeyError(f"未知因子 {name}（可用：{sorted(FACTORS)}）")


def compute_many(panel: dict, sig: dict, names=None) -> dict:
    return {n: compute(n, panel, sig) for n in (names or FACTORS)}
