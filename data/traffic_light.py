# -*- coding: utf-8 -*-
"""data/traffic_light.py — 择时红绿灯（贪婪/观望/恐慌）· 均线金叉6/12 趋势信号（2026-09-15 v3）

信号源：
    沪深300 月末收盘 → 6月均线 MA6 vs 12月均线 MA12
    ratio = MA6/MA12 - 1
      greedy(绿) : ratio >  +1%   明确上升趋势 → 满仓
      wait(黄)   : -1% ≤ ratio ≤ +1%   均线纠缠/方向不明 → 半仓观望
      panic(红)  : ratio <  -1%   明确下降趋势 → 空仓/降杠杆

为何换：满仓主义大波段/回撤触发经 T+1 复核跑输满仓（回撤=滞后指标，卖在底部）；
        均线金叉6/12 是领先趋势信号。定位=决策参考（降回撤/控风险），**非收益增强α**。

★实测绩效（2026-09-15 修正口径后重算，T+1、基准=全池等权月收益）：
    近7年(2019-08+): 年化 11.6% vs 满仓 11.8% | 回撤 -16.4% vs -25.2% | 夏普 0.89 vs 0.62
    全周期(2010-02+): 年化  6.7% vs 满仓 10.6% | 回撤 -40.4% vs -45.5% | 夏普 0.43 vs 0.50
  ⚠️ 诚实结论：**长周期上它跑输全池等权（收益与夏普都输）**，只在近端明显降回撤/抬夏普。
     旧 docstring 曾写「2019+ 年化 +14.5% vs 满仓 +11.5%」——那是**在坏数据上算出来的**
     （月度序列缺 2002-2018、且拿半个月的当月冒充月末），修正后该收益优势不成立。
     换用沪深300 作基准则仍占优（见 validation/traffic_light_backtest.py：12.8% vs 7.4%）——
     即本信号的相对价值**高度依赖基准**，用于等权小市值宇宙时须按「控回撤工具」而非「增强」使用。

★T+1 执行（无前视）：月末信号 → 次月执行。**月末之前，当月信号尚未成立**。

════════════════════════════════════════════════════════════════════════
v3 修复（2026-09-15 · 用户报「趋势强度未发生变化，且与实际有差异（显示贪婪 1.26%）」）
════════════════════════════════════════════════════════════════════════
① 🔴 **未走完的当月被当成月末收盘 → 提前出信号**（本次报障根因）
   实测 2026-09-15：含当月 MA6=4723.70 / MA12=4667.21 → ratio=+1.21% → 贪婪；
   只用完整月（截至 2026-08）MA6=4723.70 / MA12=4683.10 → ratio=+0.87% → **观望**。
   即：面板显示的「贪婪」是拿半个月的数据冒充月末收盘得出的、**月末才可能成立**的预读值。
   → 定档信号（state/ratio/ma6/ma12/仓位档）**只用完整月**；当月读数单列为「月内读数（未定档）」。

② 🔴 **仓位档带前视**：`dynamic_regime[M]` 原写「M 月自身的月末信号」，而回测里仓位是
   `pos.shift(1)`（T+1）。两者不同源 → 实盘按 regime 建仓时用到了当月月末才知道的信息。
   → 改为 `regime[M] = 已确认信号(M-1)`，与回测完全同源（模块自述「回测/信号同源」）。
   当月（未走完）= 沿用最近一个已确认月，这正是「月末信号 → 次月执行」。

③ 🔴 **NaN 兜底成 greedy（fail-open 到满仓）**：预热期 ratio 为 NaN 时原实现直接记 "greedy"，
   既污染 greedy_pct 统计，也把「未知」当「满仓」。→ 记为 "unknown"，不计入占比统计。

④ **均线预热口径**：MA6/MA12 原用 `min_periods=MA//2`（MA12 只用 6 个月就算），
   与「12 月均线」名实不符。→ 严格 `min_periods=MA`。

⑤ **新增「翻档点位」**：把「距翻绿/翻红」从模糊的百分点，换算成**月末需要的沪深300收盘点位**
   （解 MA6/MA12=1±band），跟着价格走 → 面板每天都有可读的新信息。

产出：output/traffic_light.json（定档信号 + 月内读数 + T+1 回测 + 下降周期 + 近24月历史）
      output/dynamic_regime.json（仓位档，供 pool_layers / equal_weight_timing / pitch 消费）
用法：python data/traffic_light.py            # 常规（当月未走完 → 定档=最近完整月）
      python data/traffic_light.py --asof 2026-09-30   # 指定数据截止日（回测/复核用）
"""
import argparse
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from data.cache import CACHE_DIR  # noqa: E402  数据库路径统一走 data.cache 规范解析器（保留 LWQUANT_CACHE_DIR 覆盖）
from data.ro_connect import connect_ro  # noqa: E402  ★只读连接统一入口（含 -wal/文件头守卫）
BARS_DB = (CACHE_DIR / "bars.db").as_posix()
PARQUET = BASE / "output" / "hs300_monthly.parquet"
EQ_PARQUET = BASE / "output" / "eq_monthly.parquet"
OUTPUT = BASE / "output" / "traffic_light.json"
REGIME_JSON = BASE / "output" / "dynamic_regime.json"   # ★仓位档（供 pool_layers/equal_weight_timing 消费）

# ---------------- 参数 ----------------
MA_FAST = 6           # 快线：6月均线
MA_SLOW = 12          # 慢线：12月均线
BAND = 0.01           # 观望死区：|MA6/MA12-1| <= 1% 视为方向不明

LABELS = {"greedy": "贪婪", "wait": "观望", "panic": "恐慌", "unknown": "数据不足"}
COLORS = {"greedy": "green", "wait": "yellow", "panic": "red", "unknown": "grey"}
# 仓位档：greedy→full(1.0) / wait→half(0.5) / panic→exit(0.0)
_REGIME_LEVEL = {"greedy": (1.0, "full"), "wait": (0.5, "half"), "panic": (0.0, "exit"),
                 "unknown": (1.0, "full")}      # unknown=预热期，按满仓基准回退（不假装看空）


def _ensure_parquet():
    """（备源）pre-2019 沪深300 月末历史缓存。

    ★v3 修复：原实现只判 `PARQUET.exists()` —— 本机实测该文件**存在但 0 行**（1.7KB 空壳），
      于是永不重建：既没报错，也让「2005-2018 历史」静默消失（ratio 只能从 2019-12 起算，
      「full 2010+ 回测」实际退化成买入持有）。现改为**空文件也视为缺失**并重建。
    """
    try:
        if PARQUET.exists() and len(pd.read_parquet(PARQUET)) > 0:
            return
    except Exception:
        pass
    import baostock as bs
    bs.login()
    rs = bs.query_history_k_data_plus(
        "sh.000300", "date,close", start_date="2005-01-01", end_date="2026-12-31",
        frequency="d", adjustflag="3")
    rows = []
    while rs.error_code == "0" and rs.next():
        rows.append(rs.get_row_data())
    bs.logout()
    if not rows:                      # 备源也不可用 → 不写空壳（下次仍会重试）
        return
    df = pd.DataFrame(rows, columns=["date", "close"])
    df["date"] = pd.to_datetime(df["date"])
    df["close"] = df["close"].astype(float)
    df = df.set_index("date")
    PARQUET.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(PARQUET)


def _bars_latest() -> tuple:
    """bars.db 沪深300 最新交易日与收盘"""
    con = connect_ro(BARS_DB)
    row = con.execute(
        "SELECT date, close FROM daily_bar WHERE code='SH.000300' AND adjust='none' ORDER BY date DESC LIMIT 1").fetchone()
    con.close()
    return (row[0], float(row[1])) if row else (None, None)


def load_monthly() -> pd.Series:
    """沪深300 月末收盘（全历史）：**bars.db 为主**（2002-01 起，主链每日刷新保证实时），
    pre-2019 parquet 仅作**补缺备源**。

    ★v3 修复：原实现把 bars.db 硬截断在 `date>='2019-01-01'`，pre-2019 完全依赖
      当时**已损坏为空**的 parquet → 月度序列只剩 2019-01 起 93 个月，
      ratio 有效起点被推到 2019-12（MA12 预热），于是：
        · `backtest.full`（标称 2010-02+）在 2019-12 之前全是默认满仓 → 与买入持有等价
          （实测 年化 10.5% vs 满仓 10.6%，形同没回测）；
        · `years` 只剩 7.8 年，趋势占比统计也失真。
      现改用 bars.db 全历史（实测 2002-01-04 起、297 个完整月度点、每年 12 点无缺）。
    """
    parts = []
    # ① 备源 parquet 先入（冲突时被 bars.db 覆盖）
    _ensure_parquet()
    if PARQUET.exists():
        try:
            pre = pd.read_parquet(PARQUET)["close"].resample("ME").last()
            if len(pre):
                parts.append(pre)
        except Exception:
            pass
    # ② bars.db 全历史（主源，冲突时胜出）
    con = connect_ro(BARS_DB)
    rows = con.execute(
        "SELECT date, close FROM daily_bar WHERE code='SH.000300' AND adjust='none' ORDER BY date").fetchall()
    con.close()
    if rows:
        d = pd.Series({pd.Timestamp(r[0]): float(r[1]) for r in rows}).sort_index()
        parts.append(d.resample("ME").last())
    if not parts:
        return pd.Series(dtype="float64")
    monthly = pd.concat(parts)
    monthly = monthly[~monthly.index.duplicated(keep="last")].sort_index()
    monthly = monthly[monthly > 0]
    return monthly.astype(float)


def split_complete(monthly: pd.Series, asof: str = None):
    """拆分为「完整月序列」与「未走完的当月点」。

    ★这是 v3 的关键口径入口：定档信号只用完整月。
      当月是否完整 = 该月的最后一个**日历日**是否已过（不是看有没有数据）：
        · 序列最后月 < 当前月      → 已完整（当月已翻页）
        · 序列最后月 == 当前月     → 未走完（除非 asof 已是该月最后一天）
    返回 (complete: Series, partial: (Timestamp, close) 或 None)
    """
    if len(monthly) == 0:
        return monthly, None
    ref = pd.Timestamp(asof) if asof else pd.Timestamp(datetime.now().date())
    last_mo = monthly.index[-1]
    if last_mo.to_period("M") == ref.to_period("M"):
        # 当月：只有 ref 已是该月最后一天，才算走完
        month_end = (last_mo.to_period("M").to_timestamp("M")).normalize()
        if ref.normalize() >= month_end:
            return monthly, None
        return monthly.iloc[:-1], (last_mo, float(monthly.iloc[-1]))
    return monthly, None


def compute_signal(monthly: pd.Series):
    """月度信号：6月均线 MA6、12月均线 MA12、ratio=MA6/MA12-1

    ★v3：min_periods 严格等于窗口长度（原为窗口//2 —— 「12月均线」只用 6 个月就算，
      名实不符，且让预热期提前产出信号）。不足窗口 → NaN（由 state 记为 unknown）。
    """
    if len(monthly) == 0:
        return pd.Series(dtype="float64"), pd.Series(dtype="float64"), pd.Series(dtype="float64")
    ma_fast = monthly.rolling(MA_FAST, min_periods=MA_FAST).mean()
    ma_slow = monthly.rolling(MA_SLOW, min_periods=MA_SLOW).mean()
    ratio = ma_fast / ma_slow - 1
    return ma_fast, ma_slow, ratio


def state_of(r) -> str:
    """ratio → 三态；NaN/缺失 → unknown（★v3：不再 fail-open 成 greedy）"""
    try:
        if r is None or not np.isfinite(float(r)):
            return "unknown"
        r = float(r)
    except Exception:
        return "unknown"
    if r > BAND:
        return "greedy"
    if r < -BAND:
        return "panic"
    return "wait"


def run_state_machine(monthly, ratio):
    """三态（死区阈值）：ratio>+1% 贪婪 / <-1% 恐慌 / 之间观望；返回 states + 恐慌周期"""
    states = {}
    episodes = []
    cur_start = None
    for mo in monthly.index:
        st = state_of(ratio.get(mo, float("nan")))
        states[mo] = st
        if st == "panic" and cur_start is None:
            cur_start = mo
        elif st != "panic" and cur_start is not None:
            episodes.append((cur_start, mo))
            cur_start = None
    if cur_start is not None:
        episodes.append((cur_start, monthly.index[-1]))
    return states, episodes


def flip_levels(complete: pd.Series):
    """★v3 新增：月末收盘要走到什么点位，定档状态才会翻档。

    当月收盘 X 未知，MA6 窗口 = 当月 + 前 5 个完整月，MA12 = 当月 + 前 11 个完整月：
        ratio(X) = (sum5+X)/6 / ((sum11+X)/12) - 1 = 2(sum5+X)/(sum11+X) - 1
    令 ratio(X)=t 解得： X = ((1+t)·sum11 - 2·sum5) / (1 - t)
    返回 {target: 点位}，非有限值（如临近除零）不返回。
    """
    if len(complete) < MA_SLOW:
        return {}
    sum5 = float(complete.iloc[-MA_FAST + 1:].sum())
    sum11 = float(complete.iloc[-MA_SLOW + 1:].sum())
    out = {}
    for t, name in ((BAND, "greedy"), (-BAND, "panic"), (0.0, "neutral")):
        denom = 1.0 - t
        if abs(denom) < 1e-9:
            continue
        x = ((1 + t) * sum11 - 2 * sum5) / denom
        if np.isfinite(x) and x > 0:
            out[name] = round(float(x), 2)
    return out


def _codes_qfq(con) -> list:
    """有 qfq 行情的代码（优先 `bar_meta`：17,090 行，比在 4,570 万行上 DISTINCT 便宜两个数量级）。"""
    try:
        codes = [r[0] for r in con.execute(
            "SELECT DISTINCT code FROM bar_meta WHERE adjust='qfq' AND code IS NOT NULL ORDER BY code")]
        if codes:
            return codes
    except Exception:
        pass
    return [r[0] for r in con.execute(
        "SELECT DISTINCT code FROM daily_bar WHERE adjust='qfq' AND code IS NOT NULL")]


def _month_end_closes(con, date_from: str = None) -> pd.DataFrame:
    """逐 code 取 (date, close) → 每月最后一个交易日的 close，返回 DataFrame[code, ym, close]。

    ★R736（2026-12-01/02 实证）：**不再用单条大 SQL**。原实现是一条 `JOIN`：子查询按
    「代码 + 月份表达式」`GROUP BY` 取每月最大日期，再回连 daily_bar 取该日收盘。这条 SQL 在
    45,769,655 行 / 12.0GB 的 bars.db 上被 SQLite 规划成「扫 b 1,757 万行 → 每行探子查询」，
    实测 **>1200s（步超时被 kill）**；同库 `count(*)` 单次就要 **185s**。
    改成「按 code 逐个流式取」后：**全历史 5,566 只 ≈ 21~30s**（200 只 0.75s 实测外推），
    增量切片（date>=近 2 月）≈ 1~3s。语义完全不变（仍是「每只票每月最后一天收盘」）。
    """
    out = []
    for code in _codes_qfq(con):
        if date_from:
            rs = con.execute(
                "SELECT date, close FROM daily_bar WHERE code=? AND adjust='qfq' AND close>0 "
                "AND date>=? ORDER BY date", (code, date_from)).fetchall()
        else:
            rs = con.execute(
                "SELECT date, close FROM daily_bar WHERE code=? AND adjust='qfq' AND close>0 "
                "ORDER BY date", (code,)).fetchall()
        if not rs:
            continue
        last = {}
        for d, c in rs:                      # 已按 date 升序 ⇒ 每月最后写入的就是月末
            last[d[:7]] = c
        for ym, c in last.items():
            out.append((code, ym, c))
    return pd.DataFrame(out, columns=["code", "ym", "close"])


def _eq_from_long(df: pd.DataFrame) -> pd.Series:
    """[code, ym, close] → 全池等权月收益（与旧实现 `pivot→pct_change→mean` 同口径）。"""
    if df is None or len(df) == 0:
        return pd.Series(dtype="float64")
    p = df.pivot_table(index="ym", columns="code", values="close").sort_index()
    return p.pct_change().mean(axis=1).dropna()


def load_eq() -> pd.Series:
    """全池等权月收益（bars.db qfq），parquet 缓存 + **整月重建**。

    ★v3 修复：原实现**命中缓存即直接返回，无任何新鲜度校验** —— bars.db 每日前进，
      而缓存里当月的收益是两天前的半截数据，回测最新一月静默失真。
    ★R528（2026-11-24）：去掉「mtime ≥ 最新交易日」判据（它导致每天全量重建、每天超时）。
    ★R736（2026-12-02）：**重建本身**改成「按 code 流式」，实测全量 **29s**（旧查询 >1200s 被 kill）；
      重建只在**跨月**那天发生一次（同月内直接命中缓存，不回算），所以语义上每个月的值都是
      「该月走完后第一次重建」算出来的**完整月**，不存在半截月被冻结的问题。
    """
    if EQ_PARQUET.exists():
        try:
            s = pd.read_parquet(EQ_PARQUET)["eq"]
            if _eq_cache_fresh(s):
                return s
        except Exception:
            pass
    con = connect_ro(BARS_DB)
    try:
        print("[eq] 全量重建（跨月/缓存缺失）：按 code 流式合并月末收盘 …", flush=True)
        df = _month_end_closes(con)
        eq = _eq_from_long(df)
    finally:
        con.close()
    if len(eq) == 0:
        return eq
    EQ_PARQUET.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"eq": eq}).to_parquet(EQ_PARQUET)
    print("[eq] 已写 %s（%d 个月，%s ~ %s）" % (EQ_PARQUET.name, len(eq), eq.index[0], eq.index[-1]),
          flush=True)
    return eq


def _eq_cache_fresh(cached: pd.Series) -> bool:
    """缓存是否已覆盖 bars.db 最新交易日（含「当月又前进了」的情形）"""
    if len(cached) == 0:
        return False
    try:
        _asof, _ = _bars_latest()
        if not _asof:
            return True
        latest_bar = pd.Timestamp(_asof).to_period("M").strftime("%Y-%m")
        last_cached = str(cached.index[-1])
        if last_cached < latest_bar:
            return False
        if last_cached == latest_bar:
            # ★R528（2026-11-24 实证）：这里原来要求「parquet mtime ≥ 最新交易日」——
            #   而 bars.db 每个交易日都前进 ⇒ **每天都被判过期 ⇒ 每天全量重建 17M+ 行**
            #   （实测 timeout=1200s 仍超时）⇒ 缓存 mtime 永远不前进 ⇒ **失败自我维持**：
            #   每天重建、每天超时、缓存永远停在旧日期。
            #   当月本来就是「未走完」的半截，回测里只影响最后一个月（且面板另列「月内读数」）；
            #   改为：**同一月内不因日期推进而重建**（跨月仍重建，见上一条）。
            #   ⇒ 该步从「>20 分钟超时」回到「秒级命中缓存」。
            return True
        return True
    except Exception:
        return True


def _perf(r: pd.Series):
    nav = (1 + r).cumprod()
    ann = nav.iloc[-1] ** (12 / len(nav)) - 1
    mdd = (nav / nav.cummax() - 1).min()
    sharpe = r.mean() / r.std() * np.sqrt(12) if r.std() > 0 else 0
    return ann, mdd, sharpe, nav.iloc[-1]


def _pos_of(state: str) -> float:
    return _REGIME_LEVEL.get(state, (1.0, "full"))[0]


def build_regime(confirmed_states: dict = None) -> dict:
    """均线金叉6/12 → dynamic_regime.json {month: {pos, top, level}}

    ★v3 关键修复：`regime[M] = 已确认信号(M-1)` —— 月末信号次月执行（T+1），
      与 build() 回测里的 `pos.shift(1)` **完全同源**。
      原实现 `regime[M] = 信号(M)`（M 月自身的月末信号）→ 实盘按 regime 建仓时
      用到了「当月月末才知道」的信息，属前视；且与回测不同源。
    """
    if confirmed_states is None:
        monthly = load_monthly()
        complete, _ = split_complete(monthly)
        _, _, ratio = compute_signal(complete)
        confirmed_states, _ = run_state_machine(complete, ratio)
    months = sorted(confirmed_states.keys())
    out = {}
    for i, mo in enumerate(months):
        # 当月生效档位 = 上一个月已确认的信号（首月无历史 → 用自身，预热期无所依据）
        src = confirmed_states[months[i - 1]] if i > 0 else confirmed_states[mo]
        pos, level = _REGIME_LEVEL.get(src, (1.0, "full"))
        out[str(mo)[:7]] = {"pos": pos, "top": "均线金叉6/12", "level": level}
    # ★当月（未走完，尚无自己的已确认信号）：沿用最近一个已确认月 —— 这正是「月末信号→次月执行」
    if months:
        last = confirmed_states[months[-1]]
        cur_mo = pd.Timestamp(datetime.now()).strftime("%Y-%m")
        pos, level = _REGIME_LEVEL.get(last, (1.0, "full"))
        out[cur_mo] = {"pos": pos, "top": "均线金叉6/12", "level": level,
                       "from_confirmed": str(months[-1])[:7]}
    return out


def build(asof: str = None) -> dict:
    monthly = load_monthly()
    complete, partial = split_complete(monthly, asof)
    ma_fast, ma_slow, ratio = compute_signal(complete)      # ★定档信号：只用完整月
    states, episodes = run_state_machine(complete, ratio)
    eq = load_eq()          # 全池等权月收益（用户实际持仓宇宙）

    # T+1 回测：仓位 贪婪1.0/观望0.5/恐慌0.0，基准=全池等权买入持有
    states_s = {str(mo)[:7]: v for mo, v in states.items()}
    pos = pd.Series({mo: _pos_of(states_s.get(mo, "unknown")) for mo in eq.index})

    def _win(since):
        eqw = eq[eq.index >= since]
        pw = pos.shift(1).fillna(1.0)[eq.index >= since]
        strat = (eqw * pw).dropna()
        a_s, d_s, sh_s, nav_s = _perf(strat)
        a_b, d_b, sh_b, nav_b = _perf(eqw.loc[strat.index])
        return {"annual": round(a_s * 100, 1), "bench_annual": round(a_b * 100, 1),
                "mdd": round(d_s * 100, 1), "bench_mdd": round(d_b * 100, 1),
                "sharpe": round(sh_s, 2), "bench_sharpe": round(sh_b, 2),
                "nav": round(nav_s, 2), "bench_nav": round(nav_b, 2)}

    bt_recent = _win("2019-08")
    bt_full = _win("2010-02")

    # 定档（已确认）读数
    if len(complete) == 0:
        raise RuntimeError("沪深300 月度序列为空（bars.db SH.000300 无数据？）")
    conf_mo = complete.index[-1]
    cur = states[conf_mo]
    s = pd.Series([v for v in states.values() if v != "unknown"])
    yrs = len(s) / 12
    _asof, _hs300 = _bars_latest()

    # ★月内读数（未定档）：当月用最新收盘当虚拟月末 —— 仅供观察"往哪走"，不参与定档/仓位
    mtd = None
    if partial is not None:
        pmo, pclose = partial
        m_all = pd.concat([complete, pd.Series([pclose], index=[pmo])])
        f2, s2, r2 = compute_signal(m_all)
        mtd = {
            "provisional": True,
            "month": str(pmo)[:7],
            "close": round(float(pclose), 2),
            "ma6": round(float(f2.iloc[-1]), 2),
            "ma12": round(float(s2.iloc[-1]), 2),
            "ratio": round(float(r2.iloc[-1]) * 100, 2),
            "state": state_of(r2.iloc[-1]),
            "label": LABELS[state_of(r2.iloc[-1])],
            "days_used": int((pd.Timestamp(_asof) - pmo.to_period("M").to_timestamp()).days + 1) if _asof else None,
            "note": "月内读数：把当月最新收盘当虚拟月末；月末才定档，非当前仓位依据",
        }

    # 翻档点位（月末收盘需达到的点位）
    fl = flip_levels(complete)
    next_flip = None
    if fl and _hs300:
        if cur == "greedy":
            tgt, key = "距回观望", "panic"       # 跌到 -1% 才离开贪婪 → 用 normal 边界说明
            key = "neutral"                      # 更直观：回中性
            tgt = "距回中性(ratio=0)"
        elif cur == "panic":
            key, tgt = "neutral", "距回中性(ratio=0)"
        else:
            key, tgt = "greedy", "距翻绿(贪婪)"
        if key in fl:
            _lv = fl[key]
            next_flip = {"target": tgt, "level": _lv,
                         "gap_pct": round((_lv / float(_hs300) - 1) * 100, 2)}

    hist = {}
    keys = list(states.keys())[-24:]
    for mo in keys:
        hist[str(mo)[:7]] = {
            "s": states[mo],
            "ratio": round(float(ratio.get(mo, 0)) * 100, 2),
            "ma6": round(float(ma_fast.get(mo, 0)), 0),
            "ma12": round(float(ma_slow.get(mo, 0)), 0),
        }
    if mtd:      # 当月未走完 → 追加为 provisional 点（图表可画虚线/浅色）
        hist[mtd["month"]] = {"s": mtd["state"], "ratio": mtd["ratio"],
                              "ma6": round(mtd["ma6"], 0), "ma12": round(mtd["ma12"], 0),
                              "partial": True}

    # 最近一次金叉/死叉（乖离率穿越 0 线，只用完整月）
    last_cross = None
    prev_r = None
    for mo, r in ratio.items():
        if pd.isna(r) or prev_r is None:
            prev_r = r
            continue
        if prev_r <= 0 < r:
            last_cross = {"month": str(mo)[:7], "dir": "金叉", "to": "greedy"}
        elif prev_r >= 0 > r:
            last_cross = {"month": str(mo)[:7], "dir": "死叉", "to": "panic"}
        prev_r = r

    _n = len(s) if len(s) else 1
    return {
        "ok": True,
        "schema_version": "3.0",
        "signal": "均线金叉6/12",
        "state": cur,
        "label": LABELS[cur],
        "color": COLORS[cur],
        "ratio": round(float(ratio.iloc[-1]) * 100, 2),
        "ma6": round(float(ma_fast.iloc[-1]), 1),
        "ma12": round(float(ma_slow.iloc[-1]), 1),
        "confirmed_month": str(conf_mo)[:7],          # ★定档信号所属（完整）月
        "partial_month": (mtd["month"] if mtd else None),
        "mtd": mtd,                                    # ★月内读数（未定档）
        "next_flip": next_flip,                        # ★翻档所需月末点位
        "hs300": round(_hs300 if _hs300 else float(monthly.iloc[-1]), 2),
        "asof": str(_asof) if _asof else str(conf_mo)[:10],
        "last_cross": last_cross,
        "updated": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "params": {"ma_fast": MA_FAST, "ma_slow": MA_SLOW, "band": BAND,
                   "signal_basis": "complete_months_only"},
        "backtest": {
            "years": round(yrs, 1),
            "recent": bt_recent,       # 2019-08+（数据可靠、贴近当前）
            "full": bt_full,           # 2010-02+（含回填历史）
            "episodes": len(episodes),
            "greedy_pct": round(int((s == "greedy").sum()) / _n * 100),
            "wait_pct": round(int((s == "wait").sum()) / _n * 100),
            "panic_pct": round(int((s == "panic").sum()) / _n * 100),
            "unknown_n": int((pd.Series(list(states.values())) == "unknown").sum()),
        },
        "episodes": [
            {"start": str(st)[:7], "end": str(en)[:7],
             "months": (pd.Timestamp(en) - pd.Timestamp(st)).days // 30 + 1,
             "ratio": round(float(ratio.get(st, 0)) * 100, 1)}
            for st, en in episodes
        ],
        "history": hist,
    }


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="择时红绿灯（均线金叉6/12）")
    ap.add_argument("--asof", default=None, help="数据截止日 YYYY-MM-DD（默认今天；回测复核用）")
    args = ap.parse_args()

    out = build(args.asof)
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    # ★写 dynamic_regime.json（仓位档 = 已确认信号 T+1 生效，与回测同源）
    monthly = load_monthly()
    complete, _ = split_complete(monthly, args.asof)
    _, _, r_c = compute_signal(complete)
    states_c, _ = run_state_machine(complete, r_c)
    reg = build_regime(states_c)
    REGIME_JSON.write_text(json.dumps(reg, ensure_ascii=False, indent=1), encoding="utf-8")

    cur_mo = pd.Timestamp(datetime.now()).strftime("%Y-%m")
    rc = reg.get(cur_mo, {})
    print(f"[择时红绿灯·均线金叉6/12] 定档 {out['label']}({out['state']})  "
          f"截至 {out['confirmed_month']}（完整月）  MA6 {out['ma6']} / MA12 {out['ma12']}"
          f"（乖离 {out['ratio']}%）")
    mt = out.get("mtd")
    if mt:
        print(f"  月内读数（未定档）：{mt['label']}({mt['state']}) 乖离 {mt['ratio']}%  "
              f"（{mt['month']} 用 {mt['close']} 虚拟月末，已 {mt['days_used']} 天）")
    nf = out.get("next_flip")
    if nf:
        print(f"  翻档点位：{nf['target']} 需沪深300月末收盘 {nf['level']}（现 {out['hs300']}，{nf['gap_pct']:+}%）")
    print(f"  当月仓位档：{rc.get('level', '?')} (pos {rc.get('pos', '?')}"
          + (f"，沿用已确认月 {rc.get('from_confirmed')}" if rc.get("from_confirmed") else "") + f")  →  {REGIME_JSON}")
    r = out["backtest"]["recent"]
    print(f"  T+1回测(2019+): 年化 {r['annual']}% vs 满仓 {r['bench_annual']}%  |  "
          f"回撤 {r['mdd']}% vs {r['bench_mdd']}%  |  夏普 {r['sharpe']} vs {r['bench_sharpe']}")
    print(f"  T+1回测(2010+): 年化 {out['backtest']['full']['annual']}% vs 满仓 {out['backtest']['full']['bench_annual']}%  |  "
          f"下降周期 {out['backtest']['episodes']} 次")


if __name__ == "__main__":
    main()
