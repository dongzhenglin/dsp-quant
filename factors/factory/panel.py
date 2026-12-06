# -*- coding: utf-8 -*-
r"""factors/factory/panel.py — 因子工厂数据面板 / 特征矩阵 / 锚点 / 截面统计工具

## 口径（与主系统严格同源，勿改）
* **股票池**：默认 `backtest/bt_runner._load_pool(stocks)`（2020-12 流通市值 top N×3，再要求
  2020-06-01~2025-12-31 至少 1000 根 K 线）—— 与组合层回测**同一池**。
  ⚠️ 池由 2020-12 单月市值排序确定 ⇒ 含**事后信息**（选池用未来数据），这是主系统既有口径，
    本模块**沿用不改**，但结论里必须带这条边界（见 pipeline 报告「边界与未做」）。
  ★2026-10-06 新增**池模式**（`config/factor_factory.yaml::domain.pool_mode`，默认 `circ_mv`
    = 上句的历史口径，逐字不变）；可选 `lhb_event` = **龙虎榜揭视频率池**（事件密集池），
    实现见 `load_pool_codes`。**回测引擎 `bt_runner._load_pool` 一行未动** —— 换池只发生在
    工厂侧，组合层回测仍用同池的价格面板（`panel_from_bt`），口径不分叉。
* **日历**：`bars.db` 的 distinct date（2020-06-01 起）—— 与 `bt_runner._load_prices` 同源；
  每列按日历 reindex 后 `ffill()`（与主引擎一致；停牌日沿用前值）。
* **字段**：close/open/high/low/preclose/volume/amount/turn（+ 派生 vwap=amount/volume、ret）。
* **复权**：qfq（前复权）—— 与主引擎一致。★2026-11-21 R391：面板按 `basis="preclose"`（收益链重建、锚定区间末行）取数 ⇒ 除权日不再有假跳空；
  `ret` 仍为 `close/preclose-1`（交易所口径）。**收益类禁止用 close 比值**，见 `docs/qfq基准错位修复_20261121.md`。

## 锚点（去重闸门 / 正交性判据）
`ANCHOR_NAMES` 与 `validation/levistock_nine_step.py` 的 ANCHORS **完全同名同定义**，
两条验证链的"与池内因子相关性"因此可比。

## 截面统计工具
`daily_rank_ic` / `xs_corr` / `tie_ratio` / `coverage_by_year` 全部**向量化**
（rank(axis=1) 后按行 Pearson = Spearman）—— 逐日 Python 循环在 1500 交易日上会超时。
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(BASE))

from data.cache import DailyCache                       # noqa: E402
from backtest.bt_runner import _load_pool               # noqa: E402

# ★2026-10-04 D1/B1【BLOCKER】：只读连接统一走 data/ro_connect.py::connect_ro（唯一判据来源，
#   守卫 ro_connect.py:71）：`-wal`/`-journal` 非空或库文件头第 18/19 字节=2 ⇒ 拒绝 immutable、
#   回落 mode=ro。理由：`immutable=1` **完全不读 `-wal`** ⇒ 有未 checkpoint 的 WAL 时**静默少读
#   已提交行**（受控实验 1000+500 行只读到 1000 行且不报错；证据 fixes_D.md §D1）。面板日历若
#   少读最新交易日，因子工厂的截面/远期收益会整体错一天。原 1 处硬写 immutable ⇒ 改 connect_ro。
from data.ro_connect import connect_ro                  # noqa: E402
from data.price_basis import panel_basis as _panel_basis  # ★R393 口径唯一真源

__all__ = ["load_panel", "load_pool_codes", "POOL_MODES", "panel_from_bt", "build_anchors",
           "forward_returns", "rank", "daily_rank_ic", "xs_corr", "tie_ratio",
           "coverage_by_year", "ANCHOR_KEYS", "CACHE_DIR"]

CACHE_DIR = BASE / "data" / "cache"
_PANEL_BASIS = _panel_basis()   # raw / preclose / factors
PRICE_FIELDS = ["close", "open", "high", "low"]
EXTRA_FIELDS = ["preclose", "volume", "amount", "turn"]
FIELDS = PRICE_FIELDS + EXTRA_FIELDS
ANCHOR_KEYS = ("turn_low20", "turn_low60", "reversal20", "lowvol20", "amihud20", "turn_std20")

# 池模式（配置 `domain.pool_mode`；★默认 `circ_mv` = 历史口径 ⇒ 旧结论不受影响）
POOL_MODES = ("circ_mv", "lhb_event")
# 龙虎榜席位/股票级表的**日期列名不同**（`lhb_dept_daily.trade_date` vs `lhb_detail.date`）——
#   写在小表里而不是拼 SQL 字符串，加表只加一行（AGENTS.md「全部模块动态化」）。
_LHB_DATE_COL = {"lhb_dept_daily": "trade_date", "lhb_detail": "date"}
# 行情完备判据的**固定右端**（与 `bt_runner._load_pool` 的 '2025-12-31' 同式；面板更晚时不前移）
_COMPLETE_END = "2025-12-31"


def _calendar(end: str | None) -> list[str]:
    db = CACHE_DIR / "bars.db"
    con = connect_ro(db, timeout=60)            # ★D1/B1：见文件头（bars.db WAL 库）
    try:
        if end:
            rows = con.execute("SELECT DISTINCT date FROM daily_bar WHERE date>='2020-06-01' "
                               "AND date<=? ORDER BY date", (str(end),)).fetchall()
        else:
            rows = con.execute("SELECT DISTINCT date FROM daily_bar WHERE date>='2020-06-01' "
                               "ORDER BY date").fetchall()
    finally:
        con.close()
    return [r[0] for r in rows]


def load_pool_codes(mode: str, n: int, cal: list[str],
                    args: dict | None = None) -> tuple[list[str], dict]:
    r"""按**池模式**取股票池 → `(codes, stats)`（★2026-10-06 新增「换池」实验）。

    ★只被因子工厂侧调用（`load_panel`）；**不碰** `backtest/bt_runner.py::_load_pool` 的默认行为
      —— 回测引擎的既有调用者拿到的仍是"大市值 top N"。

    | mode | 池 | 实现 |
    |---|---|---|
    | `circ_mv`（★默认） | 2020-12 流通市值 top N | 直接转 `_load_pool(n)`（历史口径，逐字不变） |
    | `lhb_event` | **龙虎榜揭视频率 top N**（事件密集池） | 本函数三步筛选 |

    `lhb_event` 三步（口径全部来自配置 `domain.pool_modes.lhb_event`）：
      ① **行情完备前提**（先筛行情、再看事件 —— 否则会引进"上市太晚/无行情"的股票）：
         `bars.db::daily_bar` 里 `adjust='qfq'` 且在 `[面板首日, 2025-12-31]` 有 `>= min_bars`
         根 K 线，且面板区间内 K 线数 `>= min_panel_ratio × 面板交易日数`；
         只留 A 股（`.SZ/.SH/.BJ`），剔 B 股（`200xxx.SZ`/`900xxx.SH`）与无后缀的指数码。
      ② **揭视频率**：`lhb_full.db::<source>` 在面板区间内 `COUNT(DISTINCT <日期列>, code)`；
         `seat_filter=retail` 时只数 `extras.seat_rules.retail`（东财·拉萨系）命中的席位日期。
         ★席位表口径：`COUNT(DISTINCT trade_date, code)` **天然免疫** `side` 双边重复
         （同一披露在 buy/sell 各一行）与 top-N 排名多行 ⇒ 不需先做行级去重。
      ③ 按 `metric`（`days`=上榜天数 | `freq`=天数/自身 K 线数）降序取前 n。

    ★**边界（必须与结论同页）**：选池用的是**全窗口**揭视频率 ⇒ 与 `circ_mv` 的市值排序一样
      含**事后信息**（非 PIT 选池）；跨池结论不可外推。`stats` 会写进面板 `__meta__` 与归档。
    """
    m = str(mode or "circ_mv").strip() or "circ_mv"
    if m == "circ_mv":                                  # ★默认路径：与改动前逐字一致
        codes = _load_pool(int(n))
        return codes, {"mode": "circ_mv", "n": len(codes)}
    if m not in POOL_MODES:
        raise ValueError(f"未知池模式 {m!r}（可用：{list(POOL_MODES)}）")

    a = dict(args or {})
    table = str(a.get("source") or "lhb_dept_daily").strip()
    if table not in _LHB_DATE_COL:
        raise ValueError(f"池模式 lhb_event 的 source={table!r} 未登记日期列"
                         f"（已知：{sorted(_LHB_DATE_COL)}）")
    date_col = _LHB_DATE_COL[table]
    metric = str(a.get("metric") or "days").strip()
    if metric not in ("days", "freq"):
        raise ValueError(f"池模式 lhb_event 的 metric={metric!r} 非法（days | freq）")
    min_bars = int(a.get("min_bars") or 1000)
    min_ratio = float(a.get("min_panel_ratio") or 0.0)
    seat_filter = str(a.get("seat_filter") or "all").strip()
    d0, d1 = str(cal[0])[:10], str(cal[-1])[:10]
    g1 = min(_COMPLETE_END, d1)
    n_cal = len(cal)

    # ---- ① 行情完备宇宙（qfq 口径；★必须按 adjust 过滤：未过滤会把 qfq/hfq/none 各算一行）
    con = connect_ro(CACHE_DIR / "bars.db", timeout=120)
    try:
        rows = con.execute(
            "SELECT code, COUNT(*) FROM daily_bar WHERE adjust='qfq' AND date>=? AND date<=? "
            "AND (code LIKE '%.SZ' OR code LIKE '%.SH' OR code LIKE '%.BJ') "
            "AND substr(code,1,3) NOT IN ('200','900') "
            "GROUP BY code HAVING COUNT(*)>=?", (d0, g1, min_bars)).fetchall()
        gate = {r[0]: int(r[1]) for r in rows}
        pan = dict(con.execute(
            "SELECT code, COUNT(*) FROM daily_bar WHERE adjust='qfq' AND date>=? AND date<=? "
            "GROUP BY code", (d0, d1)).fetchall())
    finally:
        con.close()
    need = int(np.ceil(min_ratio * n_cal))
    univ = [c for c in gate if pan.get(c, 0) >= need]
    if not univ:
        raise ValueError(f"池模式 lhb_event：行情完备宇宙为空（min_bars={min_bars}、"
                         f"min_panel_ratio={min_ratio}）—— 如实报错，不回退、不填数")

    # ---- ② 揭视频率（DISTINCT 日期 × 代码）
    where, params = "", []
    if seat_filter != "all":                            # 席位关键词来自配置，不在代码里写死
        from factors.factory.extras import seat_rules   # 延迟导入：extras 依赖 panel 的形制
        kws = [str(k) for k in ((seat_rules() or {}).get(seat_filter) or []) if str(k).strip()]
        if not kws:
            raise ValueError(f"池模式 lhb_event：seat_filter={seat_filter!r} 的关键词表为空"
                             f"（配置 extras.seat_rules）—— 拒绝退化成'匹配全部'")
        where = " AND (" + " OR ".join(["dept_name LIKE ?"] * len(kws)) + ")"
        params = [f"%{k}%" for k in kws]
    con = connect_ro(CACHE_DIR / "lhb_full.db", timeout=180)
    try:
        lhb = dict(con.execute(
            f"SELECT code, COUNT(DISTINCT {date_col}) FROM {table} "
            f"WHERE {date_col}>=? AND {date_col}<=?{where} GROUP BY code",
            (d0, d1, *params)).fetchall())
    finally:
        con.close()

    cand = [(c, int(lhb.get(c.split(".")[0], 0)), int(pan.get(c, 0))) for c in univ]
    cand = [t for t in cand if t[1] > 0]
    if not cand:
        raise ValueError(f"池模式 lhb_event：完备宇宙里无任何龙虎榜记录（表 {table}）")
    key = (lambda t: (-t[1], t[0])) if metric == "days" else (lambda t: (-(t[1] / t[2]), t[0]))
    cand.sort(key=key)
    top = cand[:int(n)]
    codes = [t[0] for t in top]
    stats = {"mode": "lhb_event", "source": f"lhb_full.db::{table}", "metric": metric,
             "seat_filter": seat_filter, "min_bars": min_bars, "min_panel_ratio": min_ratio,
             "n": len(codes), "universe": len(univ), "n_with_lhb": len(cand),
             "window": [d0, d1],
             "lhb_days": {"min": min(t[1] for t in top), "max": max(t[1] for t in top),
                          "median": sorted(t[1] for t in top)[len(top) // 2]},
             "event_cells": int(sum(t[1] for t in top)),
             "event_freq": round(sum(t[1] for t in top) / float(n_cal * len(top)), 6),
             "panel_bars_min": min(t[2] for t in top),
             "note": ("★选池用全窗口揭视频率 ⇒ 含事后信息（非 PIT），与 circ_mv 的市值排序同性质；"
                      "边界必须与结论同页")}
    return codes, stats


def load_panel(stocks: int = 300, end: str | None = None, adjust: str = "qfq",
               extras=None, pool_mode: str = "circ_mv", pool_args: dict | None = None) -> dict:
    """构建因子工厂面板（dict[str, DataFrame]；index=日期 str，columns=代码）。

    返回键：close/open/high/low/preclose/volume/amount/turn/vwap/ret + `__meta__`
    （+ `extras` 指定的扩展数据域字段，见 `factors/factory/extras.py`）

    ★2026-10-05 新增 `extras`：OHLCV/换手之外的新数据赛道（两融/龙虎榜/股东户数…）。
      缺库/缺表/缺列 ⇒ **如实记进 `__meta__.extras.failed` 并跳过**，不填 0、不编造
      （词表开关在 `config/factor_factory.yaml::extras.enabled`）。
    ★2026-10-06 新增 `pool_mode` / `pool_args`（默认 `circ_mv` = 历史口径，逐字不变）：
      取值见 `load_pool_codes`；`pool_args` 来自配置 `domain.pool_modes.<mode>`。
      选池结果与统计写进 `__meta__.pool_mode` / `__meta__.pool_stats`（归档可追溯）。
    """
    cal = _calendar(end)
    if not cal:
        raise ValueError("交易日历为空")
    codes, pool_stats = load_pool_codes(pool_mode, int(stocks), cal, pool_args)
    if not codes:
        raise ValueError("股票池为空（hist_mv/bars.db 未就绪？）")
    cache = DailyCache()
    batch = cache.get_daily_batch(codes, start="2020-06-01", end=end, adjust=adjust,
                                  fields=FIELDS,
                                  basis=(_PANEL_BASIS if adjust == "qfq" else "raw"))
    cols = {}
    used = []
    for c, df in batch.items():
        if df is None or len(df) < 250:
            continue
        d = df.set_index("date").sort_index()
        used.append(c)
        cols[c] = d
    if not used:
        raise ValueError("无可用个股数据（全部 <250 根 K 线）")

    panel: dict = {}
    for f in FIELDS:
        series = {c: pd.to_numeric(cols[c][f], errors="coerce").reindex(cal) for c in used}
        panel[f] = pd.DataFrame(series).ffill().astype(float)
    with np.errstate(divide="ignore", invalid="ignore"):
        panel["vwap"] = (panel["amount"] / panel["volume"].replace(0.0, np.nan))
    pre = panel["preclose"]
    ret = panel["close"] / pre - 1.0
    panel["ret"] = ret.where(pre.notna(), panel["close"].pct_change()).replace(
        [np.inf, -np.inf], np.nan)
    panel["__meta__"] = {"codes": used, "n_days": len(cal), "start": str(cal[0]),
                         "end": str(cal[-1]), "adjust": adjust,
                         "pool": ("circ_mv 2020-12 top" if pool_stats.get("mode") == "circ_mv"
                                  else (f"lhb_event {pool_stats['source']} {pool_stats['metric']} "
                                        f"top{pool_stats['n']}（事件股票日 "
                                        f"{pool_stats['event_cells']:,}，揭视频率 "
                                        f"{pool_stats['event_freq']:.4%}）")),
                         "pool_mode": pool_stats.get("mode"),
                         "pool_stats": pool_stats,
                         "pool_kept": len(used)}
    # ★2026-10-05：扩展数据域（两融 / 龙虎榜 / 股东户数 …）—— 与 OHLCV 同形对齐后并进 panel
    if extras:
        from factors.factory.extras import build_extras            # 延迟导入：避免与 extras 循环引用
        ex, ex_failed = build_extras(list(extras), codes=used, cal=cal)
        panel.update(ex)
        panel["__meta__"]["extras"] = {"requested": sorted(map(str, extras)),
                                       "loaded": sorted(ex), "failed": ex_failed}
    return panel


def panel_from_bt(panel: dict) -> dict:
    """裁剪成组合层引擎所需的 4 键面板（close/open/high/low）——与 `_get_panel` 完全同形。"""
    return {k: panel[k] for k in PRICE_FIELDS}


# ---------------------------------------------------------------- 锚点

def build_anchors(panel: dict, names=ANCHOR_KEYS) -> dict:
    """池内锚点因子（越大越"该锚点认为好"；定义与九步链 `_anchors` 一致）"""
    close = panel["close"]
    turn = panel["turn"]
    amount = panel["amount"]
    ret = panel["ret"] if "ret" in panel else close.pct_change()
    out = {}
    if "turn_low20" in names:
        out["turn_low20"] = -turn.rolling(20, min_periods=10).mean()
    if "turn_low60" in names:
        out["turn_low60"] = -turn.rolling(60, min_periods=20).mean()
    if "reversal20" in names:
        out["reversal20"] = -close.pct_change(20)
    if "lowvol20" in names:
        out["lowvol20"] = -ret.rolling(20, min_periods=10).std()
    if "amihud20" in names:
        out["amihud20"] = -(ret.abs() / amount.replace(0, np.nan)).rolling(
            20, min_periods=10).mean()
    if "turn_std20" in names:
        out["turn_std20"] = -turn.rolling(20, min_periods=10).std()
    return out


# ---------------------------------------------------------------- 截面工具

def forward_returns(panel: dict, horizon: int = 20) -> pd.DataFrame:
    """前瞻收益（学术 IC 口径：t 日收盘 → t+h 日收盘）"""
    close = panel["close"]
    return close.shift(-int(horizon)) / close - 1.0


def rank(s: pd.DataFrame) -> pd.DataFrame:
    """截面百分位 rank（0-1]；★先 rank 后填充的铁律：本函数不填充 NaN"""
    return s.astype(float).rank(axis=1, pct=True)


def _row_pearson(a: pd.DataFrame, b: pd.DataFrame, min_n: int = 20) -> pd.Series:
    """逐行（逐交易日）Pearson 相关（调用方须已传入 rank 后的矩阵 ⇒ 等价 Spearman）"""
    idx = a.index.intersection(b.index)
    A, B = a.reindex(idx).astype(float), b.reindex(idx).astype(float)
    ok = A.notna() & B.notna()
    n = ok.sum(axis=1)
    A, B = A.where(ok), B.where(ok)
    Am = A.sub(A.mean(axis=1), axis=0)
    Bm = B.sub(B.mean(axis=1), axis=0)
    cov = (Am * Bm).sum(axis=1)
    den = np.sqrt((Am ** 2).sum(axis=1) * (Bm ** 2).sum(axis=1))
    c = cov / den.replace(0.0, np.nan)
    return c.where(n >= min_n)


def daily_rank_ic(factor: pd.DataFrame, fwd: pd.DataFrame, min_n: int = 20) -> pd.Series:
    """逐日截面 RankIC（向量化：双侧 rank 后按行 Pearson = Spearman）"""
    f = factor.reindex(index=fwd.index, columns=fwd.columns).astype(float)
    return _row_pearson(f, fwd, min_n=min_n).dropna()


def xs_corr(a: pd.DataFrame, b: pd.DataFrame, min_n: int = 20) -> float:
    """两个因子的**逐日截面 Spearman 相关的时间均值**（去重/正交判据）"""
    c = _row_pearson(rank(a), rank(b), min_n=min_n).dropna()
    return float(c.mean()) if len(c) else float("nan")


def tie_ratio(score: pd.DataFrame, topn: int, step: int = 20, warmup: int = 60) -> float:
    """★打分**退化诊断**：入选阈值上的并列股票数 / topn 的均值。

    为什么必须有：稀疏因子按 ICIR 定向后，多数股票打分完全并列 ⇒ `nlargest(topn)`
    退化成「按列序（代码序）取前 N」，组合收益与因子无关（历史实测：不诊断就会报出
    -0.66pp/期 的"净超额"，那是列序偏置）。判据：> 3 ⇒ 该方向**不可评估**。
    """
    ratios = []
    for pos in range(warmup, len(score.index) - 1, step):
        sc = score.iloc[pos].dropna()
        if len(sc) < topn:
            continue
        thr = float(sc.nlargest(topn).min())
        ratios.append(int((sc >= thr - 1e-12).sum()) / topn)
    return float(np.mean(ratios)) if ratios else float("nan")


def coverage_by_year(m: pd.DataFrame) -> dict:
    """分年截面覆盖率（当日非空股票占比的年度均值）—— 回测范围 ≠ 因子有效范围"""
    yr = pd.Index([str(d)[:4] for d in m.index])
    cov = m.notna().mean(axis=1).groupby(yr).mean()
    return {str(k): round(float(v), 4) for k, v in cov.items()}
