# -*- coding: utf-8 -*-
"""动态回测运行器（2026-08-14 用户：回测做成动态，按参数即时跑 + 前端 SVG 渲染）

提供 run_backtest(strategy, topn, stocks, start, end) → 指标 + 净值序列，
供 /api/live/backtest_run 调用（因子页「回测」Tab 动态跑）。

策略注册表（STRATEGIES，前端 /api/live/backtest_strategies 动态读取）：
  tech3      技术三因子（rps_120 反转 + lowvol_60 反转 + near_high_250 正向）· 月频
  script1    大市值三因子（营收增长率 + 市值 + Beta，高增长大市值高Beta）· 月频
  turn_low   低换手防御（20 日均换手截面最低 TopN，40 交易日调仓）· 防守主方案
  factor_all 因子全量回测（外包因子池技术面因子逐个 top10% → 归档）· 批处理

性能：价格面板 + 财务/市值数据按 key 缓存，重复跑不重载（首次 ~5-15s → 后续 ~1-2s）。
"""
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.cache import DailyCache, CACHE_DIR
# ★2026-10-04 G-a（task-7 / D1 同款）：`_q()`（:119）读 hist_mv.db / bars.db 原硬写
#   `?mode=ro&immutable=1` ⇒ 完全不读未 checkpoint 的 `-wal`：回测选池会在写入窗口内
#   静默用到陈旧/撕裂数据（bars.db 是 WAL 库；rank_live.py:89 记录过并发 immutable 读
#   报 `database disk image is malformed`）。改走 data/ro_connect.connect_ro：
#   `load_panel` 的价格面板走 DailyCache（早已 mode=ro 优先），本处口径与它对齐。
from data.ro_connect import connect_ro as _connect_ro
from data.price_basis import panel_basis as _panel_basis    # noqa: E402
from data import fee_schedule as _fee                      # noqa: E402 ★R397

_PANEL_BASIS = _panel_basis()   # ★R393：回测面板口径
def _cost_model_name() -> str:
    """读 config/params.yaml::backtest.cost_model（缺省 by_date；读失败也回退 by_date）"""
    try:
        import yaml as _y
        _c = _y.safe_load((BASE / "config" / "params.yaml").read_text(encoding="utf-8")) or {}
        return str((_c.get("backtest") or {}).get("cost_model") or "by_date").lower()
    except Exception:                                        # noqa: BLE001
        return "by_date"


_COST_MODEL_RUNNER = _cost_model_name()
CACHE = str(CACHE_DIR)   # 走规范解析器（env LWQUANT_CACHE_DIR > params.yaml > <repo>/data/cache）

#: 涨跌停不可成交判据的容差——买入侧既有写法是内联 `1e-9`（`bo < bh - 1e-9`），本常量与它同值；
#: 卖出侧（跌停封死）用同一常量，以便与 execution/paper_broker.py:LIMIT_BOARD_EPS 逐字对应。
LIMIT_BOARD_EPS = 1e-9
# 缓存（动态回测重复跑用）
_PANEL = {"key": None, "data": None}
_FIN = None
_MV = None

# ★2026-08-16 策略注册表（前端菜单 = 本表动态生成；新增策略在此登记 + 在 run_backtest 分发）
STRATEGIES = {
    "tech3": {
        "name": "技术三因子", "category": "策略", "instant": True,
        "desc": "rps_120 反转 + lowvol_60 反转 + near_high_250 正向，月频 TopN 等权，T+1 开盘执行",
        "factors": ["rps_120", "lowvol_60", "near_high_250"],
        "defaults": {"topn": 5, "stocks": 300},
        "rebalance": "M",
    },
    "script1": {
        "name": "大市值三因子", "category": "复刻", "instant": True,
        "desc": "营收增长率 + 市值 + Beta（高增长大市值高Beta），月频 TopN 等权，T+1 开盘执行",
        "factors": ["营收增长率", "市值", "Beta"],
        "defaults": {"topn": 5, "stocks": 300},
        "rebalance": "M",
    },
    "turn_low": {
        "name": "低换手防御", "category": "策略", "instant": True,
        "desc": "20 日均换手截面最低 TopN 等权，40 交易日调仓，T+1 执行，无止损无择时（防守主方案）",
        "factors": ["turn_20d"],
        "defaults": {"topn": 20, "stocks": 300},
        "rebalance": 40,
    },
    "factor_all": {
        "name": "因子全量回测", "category": "因子", "instant": False,
        "desc": "外包因子池技术面因子逐个 top10% 季度调仓全量回测（批处理 ~1-3 分钟，结果入归档）",
        "factors": ["tech 因子族"],
        "defaults": {"topn": 10, "stocks": 300},
        "rebalance": "Q",
    },
}


def list_strategies() -> dict:
    """策略目录（前端菜单/筛选/选择用）——先合并外部注册（config/strategies.yaml）"""
    _load_external_strategies()
    return {k: {**v, "id": k} for k, v in STRATEGIES.items()}


# ★2026-08-16 动态化铁律：策略外部注册（config/strategies.yaml extra 合并进注册表，同名覆盖）
_EXT_LOADED = False


def _load_external_strategies():
    """读 config/strategies.yaml 的 extra 段 → 合并进 STRATEGIES（新增策略 = 改配置，不改代码）。
    策略类型：
      factor_list: [{name, sign}] 声明式因子组合（FACTOR_FUNCS 动态合成评分）
      scorer: 内置评分函数名（tech3/script1/turn_low）
    """
    global _EXT_LOADED
    if _EXT_LOADED:
        return
    _EXT_LOADED = True
    try:
        import yaml as _yaml
        cfg_path = BASE / "config" / "strategies.yaml"
        if not cfg_path.exists():
            return
        cfg = _yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
        for k, v in (cfg.get("extra") or {}).items():
            if isinstance(v, dict):
                STRATEGIES[str(k)] = {**v, "external": True}
    except Exception as _e:
        print(f"[bt_runner] strategies.yaml 加载失败（用内置注册表）: {_e}")


def _compose_score(closes, factor_list):
    """声明式因子组合评分：factor_list=[{name, sign}] → 各因子方向化 rank 均值（score 越大越好）"""
    from factors.factor_engine import FACTOR_FUNCS
    s = pd.DataFrame(0.0, index=closes.index, columns=closes.columns)
    for f in factor_list or []:
        name = f.get("name")
        sign = float(f.get("sign", 1) or 1)
        fn = FACTOR_FUNCS.get(name)
        if not fn:
            continue
        s = s + (fn(closes.astype(float)) * sign).rank(axis=1, pct=True)
    return s / max(len(factor_list or []), 1)


def _q(sql, db, params=()):
    con = _connect_ro(db)
    try:
        return con.execute(sql, params).fetchall()
    finally:
        con.close()


def _load_pool(stocks):
    rows = _q("SELECT code, circ_mv FROM hist_mv WHERE month='2020-12'", f"{CACHE}/hist_mv.db")
    top = sorted(rows, key=lambda r: -(r[1] or 0))[:stocks * 3]
    codes = [r[0] for r in top]
    ph = ",".join("?" * len(codes))
    ok = set(r[0] for r in _q(
        f"SELECT code FROM daily_bar WHERE code IN ({ph}) AND date>='2020-06-01' AND date<='2025-12-31' "
        "GROUP BY code HAVING COUNT(*)>=1000", f"{CACHE}/bars.db", codes))
    return [c for c in codes if c in ok][:stocks]


def _load_prices(codes, start, end):
    """加载 close/open/high/low 面板（T+1 open 执行 + 涨停过滤 + 跌停封死不可卖用）"""
    cache = DailyCache()
    batch = cache.get_daily_batch(codes, start="2020-06-01", end=end, adjust="qfq",
                                  fields=["close", "open", "high", "low", "preclose"],
                                  basis=_PANEL_BASIS)
    close_s, open_s, high_s, low_s = {}, {}, {}, {}
    for c, df in batch.items():
        if len(df) < 250:
            continue
        df = df.set_index("date").sort_index()
        close_s[c] = df["close"]
        open_s[c] = df["open"]
        high_s[c] = df["high"]
        low_s[c] = df["low"]
    calendar = [r[0] for r in _q(
        "SELECT DISTINCT date FROM daily_bar WHERE date>='2020-06-01' AND date<=? ORDER BY date",
        f"{CACHE}/bars.db", (end,))]
    return {
        "close": pd.DataFrame({c: close_s[c].reindex(calendar) for c in close_s}).ffill(),
        "open": pd.DataFrame({c: open_s[c].reindex(calendar) for c in open_s}).ffill(),
        "high": pd.DataFrame({c: high_s[c].reindex(calendar) for c in high_s}).ffill(),
        "low": pd.DataFrame({c: low_s[c].reindex(calendar) for c in low_s}).ffill(),
    }


def _get_panel(stocks, start, end):
    key = (stocks, start, end)
    if _PANEL["key"] != key:
        codes = _load_pool(stocks)
        _PANEL["key"] = key
        _PANEL["data"] = _load_prices(codes, start, end)
    return _PANEL["data"]


def _load_fin():
    global _FIN
    if _FIN is None:
        rows = _q("SELECT code, end_date, ann_date, total_revenue, n_income FROM financials_ts",
                  f"{CACHE}/finance_ts.db")
        fin = pd.DataFrame(rows, columns=["code", "end_date", "ann_date", "total_revenue", "n_income"])
        fin["code6"] = fin["code"].str[:6]
        fin["end"] = pd.to_datetime(fin["end_date"])
        fin["ann"] = pd.to_datetime(fin["ann_date"])
        fin = fin.sort_values(["code6", "end"])
        fin["rev_yoy"] = fin.groupby("code6")["total_revenue"].transform(lambda s: s / s.shift(4) - 1)
        _FIN = fin
    return _FIN


def _load_mv():
    global _MV
    if _MV is None:
        rows = _q("SELECT month, code, circ_mv FROM hist_mv WHERE month>='2020-06'", f"{CACHE}/hist_mv.db")
        _MV = pd.DataFrame(rows, columns=["month", "code", "circ_mv"]).pivot_table(
            index="month", columns="code", values="circ_mv")
    return _MV


def _compute_beta(closes, window=60):
    ret = closes.pct_change()
    mkt = ret.mean(axis=1)
    rm = ret.rolling(window).mean()
    mm = mkt.rolling(window).mean()
    cov = (ret.sub(rm, axis=0).mul((mkt - mm), axis=0)).rolling(window).mean()
    var = (mkt - mm).pow(2).rolling(window).mean()
    return cov.div(var.replace(0, np.nan), axis=0)


def _tech3_score(closes):
    """技术三因子：rank 越大越好"""
    from factors.factor_engine import FACTOR_FUNCS
    s = pd.DataFrame(0.0, index=closes.index, columns=closes.columns)
    for name, sign in [("rps_120", -1), ("lowvol_60", -1), ("near_high_250", 1)]:
        s = s + (FACTOR_FUNCS[name](closes.astype(float)) * sign).rank(axis=1, pct=True)
    return s / 3


def _script1_score(closes):
    """脚本1 三因子（营收增长率 + 市值 + Beta）：只算月末，返回 rank 越大越好"""
    beta = _compute_beta(closes)
    fin = _load_fin()
    mdf = _load_mv()
    codes6 = [c.split(".")[0] for c in closes.columns]
    score = pd.DataFrame(np.nan, index=closes.index, columns=closes.columns)
    ym = closes.index.astype(str).str[:7]
    month_ends = pd.Series(closes.index).groupby(ym).max().tolist()
    for me in month_ends:
        pos = closes.index.get_loc(me)
        if pos < 60:
            continue
        me_dt = pd.to_datetime(me)
        b = beta.iloc[pos].dropna()
        latest = fin[fin["ann"] <= me_dt].sort_values("end").groupby("code6").tail(1)
        rmap = dict(zip(latest["code6"], latest["rev_yoy"]))
        mrow = mdf.reindex([me_dt.strftime("%Y-%m")])
        mcap = mrow.iloc[0].dropna() if len(mrow) else pd.Series(dtype=float)
        common = [c for c in closes.columns if c in b.index]
        rev_s = pd.Series({c: rmap.get(c6, np.nan) for c, c6 in zip(closes.columns, codes6)})
        rr = rev_s[common].rank(ascending=False, method="min")
        cr = pd.Series({c: mcap.get(c, np.nan) for c in common}).rank(ascending=False, method="min")
        br = b[common].rank(ascending=False, method="min")
        score.loc[me, common] = -((rr + cr + br) / 3)   # 负号 → rank 越大越好
    return score


def _turn_low_score(closes):
    """低换手防御：20 日均换手截面 rank 取反（低换手=高分），score 越大越好。
    数据：bars.db turn 列（2019 起覆盖 90%+；2019 前缺失，回测窗口从 2019-04 起）。"""
    codes = closes.columns.tolist()
    ph = ",".join("?" * len(codes))
    rows = _q(
        "SELECT date, code, turn FROM daily_bar WHERE code IN ({}) AND turn IS NOT NULL AND date>=?".format(ph),
        f"{CACHE}/bars.db", codes + [str(closes.index[0])])
    if not rows:
        return pd.DataFrame(0.5, index=closes.index, columns=codes)
    t = pd.DataFrame(rows, columns=["date", "code", "turn"]).pivot_table(
        index="date", columns="code", values="turn", aggfunc="last")
    t20 = t.rolling(20, min_periods=20).mean()
    r = t20.rank(axis=1, pct=True)                 # 小 = 低换手
    r = r.reindex(index=closes.index, columns=codes).ffill().fillna(0.5)
    return -r                                      # 取反 → 低换手高分（score 越大越好）


def _limit_down_locked(opens, lows):
    """开盘即跌停封死（open≈low）→ 当日卖不出（不可成交）掩码（True=封死）。

    ★2026-09-25 补卖出侧不可成交判定：与买入侧**镜像对称**、同一常量、同一写法——
      买入侧（本文件 `buyable = bo[(bo < bh - 1e-9)]`）：open≈high 买不进；
      卖出侧：可卖 ⇔ `open > low + LIMIT_BOARD_EPS` ⇔ 本掩码为 False。
      口径与 execution/paper_broker.py:unsellable_reason **逐字对应**（同一常量同一表达式，
      改一处必须同步改另一处，防两侧漂移出「模拟盘比回测更严/更松」的新偏差）。
    NaN（缺 open/low）→ 判定不适用 → 不阻断（不算封死），与 paper_broker「价格源不提供
    OHLC 就不判定」一致。
    """
    return (opens <= lows + LIMIT_BOARD_EPS) & opens.notna() & lows.notna()


def _mark_holds(hold, entry, locked_arr, cols_pos, buyable, buy_pos, nxt_pos, last_pos):
    """登记一期选股的持有区间（hold=1）与买入日（entry=True）。

    卖出侧：计划卖出日（nxt_pos，按本引擎口径在收盘卖出）若 open≈low（跌停封死卖不出），
    则**顺延到之后首个可卖日**，顺延期间继续持有（收益照计、等权权重照算）。
    这与 paper_broker 的「拒单（REJECTED 终态）」是同一价量事实在两种引擎里的自然落地：
    模拟盘即时成交、无挂单生命周期 → 拒单；回测无挂单概念、持仓必须有着落 → 持有顺延。
    locked_arr=None → 不做卖出侧判定（无 low 面板的调用方）。
    """
    for col in buyable:
        j = cols_pos[col]
        if not hold.iat[buy_pos, j]:
            entry.iat[buy_pos, j] = True           # 新买入 → 该日按 T+1 开盘价成交
        exit_pos = nxt_pos
        if locked_arr is not None:
            while exit_pos < last_pos and locked_arr[exit_pos, j]:
                exit_pos += 1                      # 跌停封死卖不出 → 顺延持有
        hold.iloc[buy_pos: exit_pos + 1, j] = 1.0


def _holds_to_returns(closes, opens, hold, entry):
    """持有矩阵 → 日收益序列（当日持有标的等权，与旧实现 `seg.mean(axis=1)` 同口径）。

    买入日（entry）按 T+1 开盘价成交 → 当日收益 = close/open - 1；
    其余交易日 = 收盘/前收 - 1；无持仓日 = 0（旧实现 ret 初值 0.0 同）。
    """
    contrib = closes.pct_change().where(hold > 0)
    # NaN 收益按 0 计并计入等权分母（与旧实现 `pct_change().fillna(0)` 的均值为同口径）
    contrib = contrib.mask(entry, closes / opens - 1).fillna(0.0)
    n = hold.sum(axis=1)
    return (contrib.sum(axis=1) / n.replace(0, np.nan)).fillna(0.0)


def _monthly_backtest(closes, opens, highs, score, topn, lows=None):
    """月度调仓 Top N 等权（score 越大越好），★T+1 open 买入 + 一字板涨停过滤，
    ★跌停封死（open≈low）不可卖 → 出场顺延，返回日收益序列"""
    return _period_backtest(closes, opens, highs, score, topn, rebalance="M", lows=lows)


def _period_backtest(closes, opens, highs, score, topn, rebalance="M", lows=None):
    """泛化调仓回测：rebalance='M' 月频 / 40 等交易日数 / 'Q' 季度。
    ★T+1 open 买入 + 一字板涨停过滤（open≈high 买不进）
    ★卖出侧跌停封死过滤（open≈low 卖不出 → 出场顺延，口径同 paper_broker），返回日收益序列。
    lows=None → 不做卖出侧判定（仅无 low 面板的内部/外部调用）。"""
    cols_pos = {c: i for i, c in enumerate(closes.columns)}
    last_pos = len(closes.index) - 1
    locked_arr = (_limit_down_locked(opens, lows).to_numpy()
                  if lows is not None else None)
    hold = pd.DataFrame(0.0, index=closes.index, columns=closes.columns)
    entry = pd.DataFrame(False, index=closes.index, columns=closes.columns)
    if isinstance(rebalance, int):
        # 固定交易日调仓：每 rebalance 个交易日选一次（跳过前 60 日热身）
        positions = list(range(60, len(closes.index), rebalance))
        if positions and positions[-1] < len(closes.index) - 1:
            positions.append(len(closes.index) - 1)
        for i, pos in enumerate(positions[:-1]):
            nxt_pos = positions[i + 1]
            sc = score.iloc[pos].dropna()
            if len(sc) < topn:
                continue
            picks = sc.nlargest(topn).index.tolist()
            buy_pos = pos + 1
            if buy_pos > nxt_pos:
                continue
            bo = opens.iloc[buy_pos].reindex(picks)
            bh = highs.iloc[buy_pos].reindex(picks)
            buyable = bo[(bo < bh - 1e-9)].index
            if len(buyable) < 1:
                continue
            _mark_holds(hold, entry, locked_arr, cols_pos, buyable, buy_pos, nxt_pos, last_pos)
        return _holds_to_returns(closes, opens, hold, entry)
    ym = closes.index.astype(str).str[:7]
    if rebalance == "Q":
        qm = pd.Series(closes.index).dt.to_period("Q").astype(str)
        period_ends = pd.Series(closes.index).groupby(qm.values).max().tolist()
    else:
        period_ends = pd.Series(closes.index).groupby(ym).max().tolist()
    for i, me in enumerate(period_ends):
        pos = closes.index.get_loc(me)
        if pos < 60:
            continue
        sc = score.iloc[pos].dropna()
        if len(sc) < topn:
            continue
        picks = sc.nlargest(topn).index.tolist()
        nxt = period_ends[i + 1] if i + 1 < len(period_ends) else closes.index[-1]
        nxt_pos = closes.index.get_loc(nxt) if nxt in closes.index else len(closes) - 1
        buy_pos = pos + 1
        if buy_pos > nxt_pos:
            continue
        # T+1 open 买入 + 一字板涨停过滤（open≈high 买不进）
        bo = opens.iloc[buy_pos].reindex(picks)
        bh = highs.iloc[buy_pos].reindex(picks)
        buyable = bo[(bo < bh - 1e-9)].index
        if len(buyable) < 1:
            continue
        _mark_holds(hold, entry, locked_arr, cols_pos, buyable, buy_pos, nxt_pos, last_pos)
    return _holds_to_returns(closes, opens, hold, entry)


def _scheduled_rebalance_dates(index, rebalance, warmup=60):
    """按实际 rebalance 参数推导调仓日（与 _period_backtest 的调仓日选择保持一致）。
    rebalance='M' 月频 / 'Q' 季度 / N=每 N 个交易日。成本摊销必须按此计数（不得硬编码）。"""
    n = len(index)
    if n == 0:
        return []
    if isinstance(rebalance, int):
        positions = list(range(warmup, n, rebalance))
        if positions and positions[-1] < n - 1:
            positions.append(n - 1)
        return [index[p] for p in positions[:-1]]     # 每个持仓区间 = 一次调仓
    if str(rebalance).upper() == "Q":
        key = pd.Series(index).dt.to_period("Q").astype(str)
    else:
        key = pd.Series(index).astype(str).str[:7]
    ends = pd.Series(index).groupby(key.values).max().tolist()
    return [e for e in ends if index.get_loc(e) >= warmup]


def run_backtest(strategy="tech3", topn=5, stocks=300, start="2021-01-01", end="2025-12-31",
                 tearsheet: bool = False, manifest=None, model_scores=None):
    """运行回测 → {metrics, dates, nav, bench_nav, params, elapsed_s}。
    ★每次运行自动存档：历史 JSON（时间戳）+ 当前最新（latest_{key}，同参数覆盖）。
    ★2026-08-16：按 STRATEGIES 注册表分发（tech3/script1/turn_low 即时；factor_all 批处理）。"""
    from backtest.bt_report import archive, compute_metrics, save_latest, grade_verdict
    _load_external_strategies()   # ★动态化：合并外部策略注册（config/strategies.yaml）
    meta = STRATEGIES.get(strategy) or STRATEGIES["tech3"]

    # ── factor_all：批处理（调用 backtest_all_factors.main，结果已归档到 output/backtest_archive/）──
    if strategy == "factor_all":
        t0 = time.time()
        py = sys.executable
        try:
            subprocess.run([py, str(BASE / "backtest" / "backtest_all_factors.py")],
                           cwd=str(BASE), timeout=600)
            return {
                "metrics": {"annual_return": None, "sharpe": None, "max_drawdown": None, "n_days": 0},
                "params": {"strategy": strategy, "topn": topn, "stocks": stocks, "start": start, "end": end},
                "elapsed_s": round(time.time() - t0, 2),
                "archived": True, "batch": True,
                "note": "因子全量回测已完成，结果见下方「历史归档」（category=因子）",
            }
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "因子全量回测超时（>10 分钟）", "params": {"strategy": strategy}}

    t0 = time.time()
    panel = _get_panel(stocks, start, end)
    closes, opens, highs = panel["close"], panel["open"], panel["high"]
    # ★动态化：外部策略评分分发（factor_list 声明式组合 / scorer 内置函数 / 内置策略）
    if meta.get("factor_list"):
        score = _compose_score(closes, meta["factor_list"])
        # ★2026-11-28 P1-1：允许外部模型分数直接驱动同一套回测（date×code 面板）
        if model_scores is not None:
            _ms = pd.DataFrame(model_scores).reindex(index=closes.index, columns=closes.columns)
            if _ms.notna().sum().sum() == 0:
                raise ValueError("model_scores 与行情日期/代码无交集")
            score = _ms
    elif meta.get("scorer") == "script1":
        score = _script1_score(closes)
    elif meta.get("scorer") == "turn_low" or (meta.get("external") and meta.get("factors") == ["turn_20d"]):
        score = _turn_low_score(closes)
    elif strategy == "script1":
        score = _script1_score(closes)
    elif strategy == "turn_low":
        score = _turn_low_score(closes)
    else:
        score = _tech3_score(closes)
    rb = meta.get("rebalance", "M")
    # ★2026-11-27 P1-1：策略清单 + 就绪检查（可选；manifest 为 dict/Manifest）
    if manifest is not None:
        from strategy.manifest import validate as _mf_validate
        from strategy.readiness import ensure_warmup as _ensure_warmup
        _mf = _mf_validate(manifest) if isinstance(manifest, dict) else manifest
        _ensure_warmup(closes.index, start, _mf)
    ret = _period_backtest(closes, opens, highs, score, topn, rebalance=rb, lows=panel["low"])
    # ★成本摊销调仓次数由实际 rebalance 参数推导（旧写法硬编码 60 次：turn_low 实为 40 交易日调仓，
    #   5 年约 30 次 → 成本被高估一倍）。只统计落在回测窗口（start 之后）内的调仓。
    _rb_dates = _scheduled_rebalance_dates(closes.index, rb)
    n_reb = sum(1 for d in _rb_dates if str(d)[:10] >= start)
    ret = ret.loc[ret.index.astype(str) >= start]
    # ★R397：成本按**成交日**分段（印花税 2023-08-28 前 0.1%/后 0.05%；过户费按时段），
    #   不再用一个常数覆盖全历史（旧口径把 2019-2023 的卖出印花税低估 0.05pp、又把买入也计了印花税）。
    if _COST_MODEL_RUNNER == "flat":
        cost_total = (0.00026 + 0.0005 + 0.001) * 2 * n_reb
    else:
        cost_total = sum(_fee.round_trip_cost(str(d)[:10], "MIX")
                         for d in _rb_dates if str(d)[:10] >= start)
    ret = ret - cost_total / max(len(ret), 1)
    bench = closes.pct_change().fillna(0).mean(axis=1).loc[ret.index]
    nav = (1 + ret).cumprod()
    bench_nav = (1 + bench).cumprod()
    metrics = compute_metrics(ret)
    bench_metrics = compute_metrics(bench)
    excess_nav = (nav / bench_nav)   # 超额净值（策略相对基准）
    excess_annual = metrics["annual_return"] - bench_metrics["annual_return"]

    # 归档（每次运行都存档；latest 覆盖旧值，历史时间戳保留）
    n_stocks = int(closes.shape[1])
    key = f"{strategy}_t{topn}_s{n_stocks}_{start}_{end}".replace("-", "")
    title = f"{meta['name']}Top{topn}"
    category = meta["category"]
    # ★结论分级按 backtest-acceptance §4：有效 = 年化>0 且 夏普>0.5；观察 = 年化>0 但夏普≤0.5；无效 = 年化≤0
    verdict = grade_verdict(metrics)
    pfull = {"name": title, "strategy": strategy, "topn": topn, "stocks": n_stocks,
             "start": start, "end": end}
    slug = f"{strategy}_t{topn}_s{n_stocks}"
    archive(ret, params=pfull, benchmark=bench, name=slug, category=category,
            factors=meta.get("factors", []), verdict=verdict, save_html=False)   # 历史（JSON，轻量）
    save_latest(key, ret, params=pfull, benchmark=bench, category=category,
                factors=meta.get("factors", []), verdict=verdict)                 # 当前最新（覆盖）

    out = {
        "metrics": metrics,
        "bench_metrics": {"annual_return": bench_metrics["annual_return"],
                          "sharpe": bench_metrics["sharpe"],
                          "max_drawdown": bench_metrics["max_drawdown"]},
        "excess_annual": excess_annual,
        "dates": [str(d)[:10] for d in nav.index],
        "nav": [round(float(v), 4) for v in nav.values],
        "bench_nav": [round(float(v), 4) for v in bench_nav.values],
        "excess_nav": [round(float(v), 4) for v in excess_nav.values],
        "params": {"strategy": strategy, "topn": topn, "stocks": n_stocks,
                   "start": start, "end": end},
        "elapsed_s": round(time.time() - t0, 2),
        "archived": True, "key": key,
    }
    if tearsheet:
        try:
            import backtest.bt_report as _btr
            _p = _btr.tearsheet(ret, benchmark=bench, out_path=None,
                                title=f"{title} · {start}~{end}")
            out["tearsheet"] = str(_p)
            print(f"[tearsheet] {_p}")
        except Exception as _e:                                  # noqa: BLE001
            out["tearsheet_error"] = str(_e)[:160]
            print(f"[tearsheet] 失败：{_e}")
    return out


if __name__ == "__main__":
    r = run_backtest("tech3", 5, 300)
    m = r["metrics"]
    print(f"tech3: 年化 {m['annual_return']:.1%} 回撤 {m['max_drawdown']:.1%} 夏普 {m['sharpe']:.2f} "
          f"耗时 {r['elapsed_s']}s 样本 {m['n_days']} 天")
    r2 = run_backtest("script1", 5, 300)
    m2 = r2["metrics"]
    print(f"script1: 年化 {m2['annual_return']:.1%} 回撤 {m2['max_drawdown']:.1%} 夏普 {m2['sharpe']:.2f} "
          f"耗时 {r2['elapsed_s']}s")
