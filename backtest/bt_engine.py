# -*- coding: utf-8 -*-
"""
backtest/bt_engine.py — M5 回测引擎（Backtrader 封装，全链路 v3）

把已完成的模块接入回测做全链路验证（单一路径：回测=实盘同一套代码）：
- 选股模式一：因子引擎方向化排名（factors/factor_engine.py）→ Top N 等权
- 选股模式二：★分类策略（v2.9）——个股状态分类（strategy/stock_state.py）
    → 三池各用各的因子与纪律（left 反转无止损 / right 突破欧奈尔止损 / neutral 低波防守）
    → 市值分池（CS-03）+ 突破确认/拥挤过滤（strategy/breakout_confirm.py，CS-25/26）
- 择时：Regime 五档（strategy/timing.py）→ 总仓位
- 风控：RiskAgent 审核（risk/risk_agent.py，一票否决）
- 纪律：StopRules 止损止盈（risk/stop_rules.py）
- 执行：T+1（信号次日执行）、真实费率（佣金+印花税+滑点）

设计要点（第07课 Quality Gate）：
- 信号 T 日生成，T+1 执行（防 Look-Ahead）
- 含真实成本：佣金万2.6 + 卖出印花税 0.05% + 滑点 0.1%
- Regime 控制总仓位：panic/downtrend 只减不加

用法：
  python backtest/bt_engine.py --mode classified --start 2020-01-01 --end 2025-12-31 --limit 200
  python backtest/bt_engine.py --mode direction --topn 10 --limit 200
"""
import argparse
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from data.ro_connect import connect_ro   # 只读连接统一入口（连接台账 C1）

import numpy as np
import pandas as pd
import yaml

from data.cache import DailyCache, DEFAULT_DB, CACHE_DIR
from data.price_basis import panel_basis as _panel_basis   # ★R393 口径唯一真源
from data import fee_schedule as _fee                    # ★R397 成本按成交日分段
from factors.factor_engine import compute_factor_panel, FACTOR_FUNCS
from risk.risk_agent import RiskAgent
from risk.stop_rules import StopRules
from strategy.stock_state import classify_series
from strategy.breakout_confirm import breakout_filter
from strategy import mv_source   # ★2026-10-06：流通市值唯一取数入口（PIT 月度 hist_mv.db）

_PANEL_BASIS = _panel_basis()   # raw / preclose / factors
CFG = yaml.safe_load((BASE / "config" / "params.yaml").read_text(encoding="utf-8"))
# ★2026-10-06 收敛（数据边界第 38 条）：删除静态快照 `data/cache/circ_mv_map.csv`
#   （本机不存在、全仓含 git 均无生产者 ⇒ CS-03 市值分池整段跳过；静态 CSV 本身会过期）
#   ⇒ 市值档统一走 strategy/mv_source.py（权威源 hist_mv.db：月度 / 亿元 / code 带后缀 / PIT）。

# 分类策略参数（params.yaml stock_state/layers 可覆盖）
HARD_STOP = CFG.get("risk", {}).get("stop_loss_pct", 0.07)
HIGH_DD = CFG.get("risk", {}).get("high_drawdown_exit", 0.08)
COST = 0.00026 + 0.0005 + 0.001
#: ★R397：成本口径（config/params.yaml::backtest.cost_model；by_date=分段费率，flat=旧常数）
_COST_MODEL = str((CFG.get("backtest") or {}).get("cost_model") or "by_date").lower()


def _one_side(day=None, side="buy") -> float:
    """单边成本率：by_date 按成交日×市场；flat 用旧常数"""
    if _COST_MODEL == "flat":
        return COST
    return _fee.one_side_cost(day or "2024-01-01", side, "MIX")


def _round_trip(day=None) -> float:
    """一次完整换手成本率（买+卖）"""
    if _COST_MODEL == "flat":
        return COST * 2
    return _fee.round_trip_cost(day or "2024-01-01", "MIX")

#: 建仓首日收益口径（写进回测返回值，供归档/复核辨认）
ENTRY_CALIBER = "T+1 open: close[entry]/open[entry]-1 (bt_runner 同口径)"


def _entry_day_returns(closes: pd.DataFrame, opens, entry_pos: int, picks):
    """建仓首日收益（T+1 **开盘**成交）→ (Series[index=picks], 缺口数)。

    ★2026-10-06 P0-1（1 日前视修复）：建仓首日原写作 `closes[pos+1]/closes[pos]-1`，
      即**以信号日收盘价成交**（而信号本身用的就是 `closes[pos]`）⇒ 前视 1 日。
      改为与 `backtest/bt_runner.py::_holds_to_returns`（:300-310）**逐字同口径**：
          建仓首日收益 = close[entry] / open[entry] - 1   （entry = 信号日次一交易日）
      其余交易日仍为 close/前收-1（未改）。

    兜底（open 缺失 / NaN / ≤0 / 无 open 面板）：该只记 0 = 视作以建仓日**收盘**成交
      （**不含隔夜跳空**，方向保守、不凭空制造收益），缺口数由调用方打印计数 ——
      **不静默 fillna(0)**、**不回退**到 `close[pos+1]/close[pos]-1` 的前视口径。
    """
    entry_close = closes.iloc[entry_pos].reindex(picks).astype(float)
    if opens is None:
        return pd.Series(0.0, index=list(picks)), len(picks)
    entry_open = opens.iloc[entry_pos].reindex(picks).astype(float)
    ok = entry_open.notna() & (entry_open > 0) & entry_close.notna()
    return (entry_close / entry_open - 1.0).where(ok, 0.0).fillna(0.0), int((~ok).sum())


class BtEngine:
    """全链路回测引擎（向量化简化版，聚焦策略逻辑验证）"""

    def __init__(self, topn: int = 10, cash: float = 1_000_000, start: str = "2020-01-01",
                 end: str = "2025-12-31"):
        self.topn = topn
        self.cash = cash
        self.start, self.end = start, end
        self.cache = DailyCache()
        self.risk_agent = RiskAgent(CFG.get("risk", {}))
        self.stop_rules = StopRules(CFG.get("risk", {}))
        self._opens_key, self._opens_cache = None, None   # open 面板缓存（P0-1：T+1 开盘成交价）

    def load_panel(self, codes, min_len=1200):
        """加载价格面板（2020 前上市 + 数据完整）→ closes DataFrame
        ★2026-08-10 性能优化：get_daily_batch 一次 SQL 全拉（逐只 5.5min → 目标 <1min）"""
        panel = {}
        batch = {}
        try:
            batch = self.cache.get_daily_batch(codes, start=self.start, end=self.end, adjust="qfq",
                                               basis=_PANEL_BASIS)
            for code, df in batch.items():
                if len(df) < min_len:
                    continue
                panel[code] = df.set_index("date").sort_index()["close"]
        except Exception:
            batch = {}
        if not batch:  # 批量失败（极端）→ 回退逐只
            for code in codes:
                df = self.cache.get_daily(code, start=self.start, end=self.end, adjust="qfq",
                                          basis=_PANEL_BASIS)
                if df is None or len(df) < min_len:
                    continue
                panel[code] = df.set_index("date").sort_index()["close"]
        if not panel:
            return None
        common = sorted(set.intersection(*[set(s.index) for s in panel.values()]))
        closes = pd.DataFrame({c: panel[c] for c in panel}, index=common).ffill()
        return closes

    def load_panel_full(self, codes, min_len=1200):
        """加载完整面板（含 volume/turn，供分类策略与突破确认用）
        ★2026-08-10 性能优化：批量读取同 load_panel"""
        panel = {}
        batch = {}
        try:
            batch = self.cache.get_daily_batch(codes, start=self.start, end=self.end, adjust="qfq",
                                               basis=_PANEL_BASIS)
            for code, df in batch.items():
                if len(df) < min_len:
                    continue
                panel[code] = df.set_index("date").sort_index()
        except Exception:
            batch = {}
        if not batch:
            for code in codes:
                df = self.cache.get_daily(code, start=self.start, end=self.end, adjust="qfq",
                                          basis=_PANEL_BASIS)
                if df is None or len(df) < min_len:
                    continue
                panel[code] = df.set_index("date").sort_index()
        closes = pd.DataFrame({c: d["close"] for c, d in panel.items()}).ffill()
        return panel, closes

    def load_opens(self, codes):
        """装载 open 面板（T+1 开盘成交价）；index/columns 由调用方 reindex 到 closes。

        ★2026-10-06 P0-1：建仓首日改为 T+1 开盘成交 → 需要 open 列（原先只装 close）。
        与 closes 面板不同，这里**不做 ffill**：停牌/缺 bar 日的 open 保持 NaN → 落
        `_entry_day_returns` 的兜底（记 0 并计数），**不拿陈旧价当成交价**
        （bt_runner 面板 ffill 导致的「陈旧价可买」见 `_tmp/audit4/报告_前视专项审计.md` §7-2，
        本路径不引入该问题）。
        批量失败 → 逐只回退；仍全空/无 open 列 → 打印缺口并返回 None
        （调用方按「以建仓日收盘成交」处理，不回退前视口径）。
        """
        codes = [str(c) for c in codes if c]
        if not codes:
            return None
        key = tuple(codes)
        if self._opens_key == key:
            return self._opens_cache
        panel = {}
        try:
            batch = self.cache.get_daily_batch(codes, start=self.start, end=self.end,
                                               adjust="qfq", fields=["open", "preclose"],
                                               basis=_PANEL_BASIS)
            for code, df in batch.items():
                if "open" in df.columns:
                    panel[code] = df.set_index("date").sort_index()["open"]
        except Exception as e:
            print(f"!! open 面板批量装载失败（{e}）→ 回退逐只读取")
        if not panel:
            for code in codes:
                try:
                    df = self.cache.get_daily(code, start=self.start, end=self.end, adjust="qfq",
                                          basis=_PANEL_BASIS)
                except Exception:
                    continue
                if df is None or "open" not in df.columns:
                    continue
                panel[code] = df.set_index("date").sort_index()["open"]
        if not panel:
            print("!! 数据缺口：open 面板**不可得**（批量与逐只均失败/无 open 列）→ 建仓首日收益"
                  "全部按 0 计（= 以建仓日收盘成交，不含隔夜跳空；**不回退**到 "
                  "close[pos+1]/close[pos]-1 的前视口径）")
            self._opens_key, self._opens_cache = key, None
            return None
        self._opens_key, self._opens_cache = key, pd.DataFrame(panel)
        return self._opens_cache

    def _load_mv_map(self, date: str = None):
        """流通市值映射 {code6 → 亿元}（★权威源 `hist_mv.db`，PIT 月度）。

        ★2026-10-06 收敛（数据边界第 38 条）：原读静态快照 `circ_mv_map.csv`（无生产者/会过期），
          现统一走 `strategy/mv_source.py`（`hist_mv.db`：月度、**亿元**、`code` **带后缀**）。
        ★语义：本函数返回**单一 as-of 快照**（`date` 缺省 = 回测末日 `self.end`）—— 只作兼容口；
          CS-03 的**推荐**路径是 `backtest_classified(mv_map=None)` 的**逐调仓日 PIT** 取数
          （见 `backtest_classified` 内 `_mv_pit`）。
        """
        asof = str(date or self.end)[:10]
        month, raw = mv_source.load_asof(asof)
        if not raw:
            print(f"!! 数据缺口：{mv_source.MV_DB.name} 无 {asof[:7]} 之前的市值数据 → "
                  f"市值分池（CS-03）本次**不生效**（不静默等价于'不过滤'）")
            return None
        m6 = {k.split(".")[0]: v for k, v in raw.items()}
        print(f"[bt_engine] 市值映射 = {mv_source.MV_DB.name}::hist_mv 月 {month}"
              f"（PIT：< {asof[:7]}），{len(m6)} 只，单位亿元")
        return m6

    def backtest_direction(self, closes: pd.DataFrame, direction: dict,
                           cost: float = None, opens: pd.DataFrame = None) -> dict:
        """方向化因子回测：每月末排名 → Top N 等权，含成本

        direction: 因子方向表（factors/direction 或自定义）
        cost: 佣金万2.6 + 印花税0.05%(卖) + 滑点0.1%
        opens: open 面板（T+1 开盘成交价）；None → 按 closes 自动装载
               （★2026-10-06 P0-1：建仓首日 = 信号日次一交易日**开盘**成交）
        """
        # ★2026-10-06 P0-1（1 日前视修复）：建仓首日成交价由「信号日收盘」改为「T+1 开盘」
        if opens is None:
            opens = self.load_opens(closes.columns)
        if opens is not None:
            opens = opens.reindex(index=closes.index, columns=closes.columns)
        # 因子面板（方向化，越大越好）
        panels = {}
        for name, sign in direction.items():
            if sign == 0 or name not in FACTOR_FUNCS:
                continue
            raw = FACTOR_FUNCS[name](closes.astype(float))  # ★向量化：整矩阵一次算
            panels[name] = raw * sign
        if not panels:
            raise ValueError("无有效因子")

        # 综合分（等权合并各因子，先归一化排名）
        # ★用 DataFrame 累加（Series+DataFrame 会按 index 广播错位，产生多余列）
        score = pd.DataFrame(0.0, index=closes.index, columns=closes.columns)
        factor_ranks = {}
        for name, p in panels.items():
            rank = p.rank(axis=1, pct=True)   # 每日期截面排名 0-1
            factor_ranks[name] = rank
            score = score + rank
        score = score / len(panels)

        # 月末截面调仓（T+1：信号月末生成，次月首个交易日执行）
        ym = closes.index.astype(str).str[:7]
        month_ends = pd.Series(closes.index).groupby(ym).max().tolist()
        # 日期比较统一转字符串（兼容 datetime/str 两种索引）
        s, e = str(self.start)[:10], str(self.end)[:10]
        month_ends = [d for d in month_ends if s <= str(d)[:10] <= e]

        # 组合收益：Top N 等权
        ret = pd.Series(0.0, index=closes.index)
        turnover_cost_total = 0.0
        n_entry, n_missing_open = 0, 0
        for i, me in enumerate(month_ends):
            pos = closes.index.get_loc(me)
            if pos < 120:
                continue
            scores = score.iloc[pos].dropna()
            if len(scores) < self.topn:
                continue
            picks = scores.nlargest(self.topn).index
            # 次月区间收益（T+1：从下个交易日开始）
            nxt = month_ends[i + 1] if i + 1 < len(month_ends) else self.end
            nxt_pos = closes.index.get_loc(nxt) if nxt in closes.index else len(closes) - 1
            seg = closes.iloc[pos + 1: nxt_pos + 1].pct_change().fillna(0)
            # ★R8 off-by-one 修复：pct_change 使区间首日收益恒为 0（丢 pos→pos+1）→ 显式补回首日
            # ★2026-10-06 P0-1（1 日前视修复）：补的**不是** `closes[pos+1]/closes[pos]-1`
            #   ——那等于「在信号日收盘成交」（信号自身就用 close[pos]）⇒ 前视 1 日；
            #   而是 T+1 **开盘**成交：`closes[pos+1]/opens[pos+1]-1`
            #   （与 backtest/bt_runner.py::_holds_to_returns 同口径）。
            if len(seg) and pos + 1 < len(closes):
                first, miss = _entry_day_returns(closes, opens, pos + 1, picks)
                row = pd.Series(0.0, index=closes.columns)
                row.loc[first.index] = first.values
                seg.iloc[0] = row.values
                n_entry += len(picks)
                n_missing_open += miss
            if len(seg) == 0:
                continue
            ret.loc[seg.index] = seg[picks].mean(axis=1)
            # ★R397：默认按执行日分段费率（cost 显式传入时才用旧常数口径）
            turnover_cost_total += (cost * 2 if cost is not None else _round_trip(nxt))

        # 扣除成本（按调仓次数分摊到日）
        n_days = len(ret)
        ret_net = ret - turnover_cost_total / n_days if n_days > 0 else ret

        # ★P0-1 口径披露（不静默）：open 面板是否可用、缺口多少、首日按什么价成交
        print(f"[bt_engine.direction] 建仓首日 = {ENTRY_CALIBER}；"
              f"open 面板={'已装载' if opens is not None else '**不可得**'}；"
              f"建仓样本 {n_entry} 个，open 缺口 {n_missing_open} 个"
              + ("（缺口样本首日收益按 0 计 = 以建仓日收盘成交，不含隔夜跳空）"
                 if n_missing_open else ""))
        out = self._metrics(ret_net, turnover_cost_total, len(month_ends))
        out["entry_caliber"] = ENTRY_CALIBER
        out["entry_samples"] = n_entry
        out["entry_open_missing"] = n_missing_open
        return out

    def backtest_classified(self, panel, closes, use_mv_pool=True, use_breakout=True,
                            mv_map=None) -> dict:
        """★分类策略回测（v2.9）：
        个股状态分类（right/left/neutral）→ 三池各用各的因子与纪律
          left（超跌）→ 反转+低波，无止损（等反转）
          right（趋势）→ 接近高点+动量，欧奈尔止损 7%+高点回撤 8%
          neutral（震荡）→ 低波防守，无止损
        资金按池规模动态分配（单池下限 10%），总仓位由 Regime 层控制。

        CS-03 市值分池（★2026-10-06 PIT 收敛）：
          语义 = 「按**当期可见**的市值分档：小盘 right 降级到 left」⇒ `mv_map=None`（默认）
          时**逐调仓日**取该日之前最近完整月的 `hist_mv.db` 月度市值（PIT，逐月缓存），
          而不是单一静态快照；`mv_map` 显式传入 = 静态快照兼容口（不推荐，会打印口径警告）。
        """
        def_score = self._build_score(closes, {"rps_120": -1, "lowvol_60": -1})
        atk_score = self._build_score(closes, {"near_high_250": 1, "mom_120": 1})
        neutral_score = self._build_score(closes, {"lowvol_60": -1})

        states_all = {code: classify_series(d["close"]) for code, d in panel.items()}
        brk_all = {code: breakout_filter(d) for code, d in panel.items()} if use_breakout else None

        # ---- CS-03 市值档取数（PIT 逐调仓日 / 兼容静态快照）----
        mv_static_median = None
        if use_mv_pool and mv_map:
            _sv = [mv_source.lookup(mv_map, c) for c in panel]
            _sv = [v for v in _sv if v == v]
            mv_static_median = float(np.median(_sv)) if _sv else None
            print(f"[bt_engine.classified] 市值档 = **显式静态快照**口径（{len(mv_map)} 条，"
                  f"mv_median={mv_static_median} 亿）—— 不推荐：静态快照会过期且含前视风险；"
                  f"推荐 `mv_map=None` 走逐调仓日 PIT（hist_mv.db）")
        mv_log, mv_months, n_mv_rb, n_mv_demote = [], set(), 0, 0
        _mv_cache = {}

        def _mv_pit(day):
            """调仓日 → (PIT 月, {code6: 亿元}, 该月面板市值中位数)。

            取数实现 = `strategy/mv_source.asof_panel`（**唯一**一份，不在此重复 SQL/单位换算）：
            `month < day[:7]` 的最近完整月，逐日缓存。
            """
            key = str(day)[:10]
            if key not in _mv_cache:
                _mv_cache[key] = mv_source.asof_panel(key, panel)
            return _mv_cache[key]

        ym = closes.index.astype(str).str[:7]
        # ★季度调仓（params.yaml pools.rebalance_interval=3，实证最优频率）
        rb_interval = CFG.get("pools", {}).get("rebalance_interval", 3)
        months = sorted(ym.unique())
        rb_months = months[::rb_interval]
        month_ends_map = pd.Series(closes.index).groupby(ym).max()
        month_ends = [month_ends_map[m] for m in rb_months if m in month_ends_map.index]
        s, e = str(self.start)[:10], str(self.end)[:10]
        month_ends = [d for d in month_ends if s <= str(d)[:10] <= e]
        dates, n = closes.index, len(closes)

        left_hold, right_hold, neutral_hold = {}, {}, {}
        w_left, w_right, w_neutral = 0.0, 0.0, 0.0
        cost_total, daily = 0.0, []
        # ★2026-10-06 P0-1（1 日前视修复）：分类路径同样把建仓首日算成
        #   close[pos+1]/close[pos]-1（= 信号日收盘成交）；改为 T+1 **开盘**成交。
        #   本集合记录「上一调仓日新买入」的标的 → 下一交易日在收益与成本价上按 open 处理。
        pending_entry = {}
        has_open_col = bool(panel) and "open" in next(iter(panel.values())).columns
        n_entry, n_missing_open = 0, 0

        for di in range(1, n):
            day, prev = dates[di], dates[di - 1]
            day_ret = 0.0
            rets = []
            for hold in (left_hold, right_hold, neutral_hold):
                for code in hold:
                    d = panel[code]
                    if prev in d.index and day in d.index:
                        cur_c = d.loc[day, "close"]
                        if pending_entry.pop(code, None):
                            # 建仓首日（T+1 开盘成交，口径同 bt_runner._holds_to_returns）
                            n_entry += 1
                            o = d.loc[day, "open"] if has_open_col else np.nan
                            if pd.notna(o) and float(o) > 0 and pd.notna(cur_c):
                                rets.append(float(cur_c) / float(o) - 1.0)
                                # 成本价/HWM 同步改为开盘成交价（否则止损基准仍是信号日收盘）
                                _, hi, bd = hold[code]
                                hold[code] = (float(o), max(float(o), float(cur_c)), bd)
                            else:
                                # 兜底：视作以建仓日收盘成交（不含隔夜跳空），计数后打印
                                n_missing_open += 1
                                rets.append(0.0)
                        else:
                            rets.append(cur_c / d.loc[prev, "close"] - 1)
            if rets:
                day_ret = np.mean(rets)
            daily.append((w_left + w_right + w_neutral) * day_ret)

            # right 池欧奈尔止损（T 日信号当日结算）
            if right_hold:
                to_sell = []
                for code, (bp, hi, bd) in right_hold.items():
                    d = panel[code]
                    if day not in d.index:
                        continue
                    cur = d.loc[day, "close"]
                    if pd.isna(cur):
                        continue
                    hi2 = max(hi, cur)
                    right_hold[code] = (bp, hi2, bd)
                    if cur / bp - 1 <= -HARD_STOP or cur / hi2 - 1 <= -HIGH_DD:
                        to_sell.append(code)
                if to_sell:
                    # ★权重口径修正：right 池建仓上限是 k_cap=4（见下方 _pick(..., 4)），不是 self.topn(=10)。
                    #   按 self.topn 折算 → 4 只全部止损时只扣 40% 权重与成本（权重不归零、成本少计）。
                    #   正确分母 = right 池**实际持仓数**（每只等权 w_right/len(right_hold)）。
                    _k_right = max(len(right_hold), 1)
                    sell_w = len(to_sell) / _k_right * w_right
                    w_right -= sell_w
                    cost_total += _one_side(day, "sell") * sell_w
                    for code in to_sell:
                        del right_hold[code]

            # 调仓日（季度）：分类选股
            if day in month_ends and di > 252:
                pos = closes.index.get_loc(day)
                st_day = {code: st.iloc[pos] for code, st in states_all.items() if pos < len(st)}
                left_codes = [c for c, s in st_day.items() if s == "left"]
                right_codes = [c for c, s in st_day.items() if s == "right"]
                neutral_codes = [c for c, s in st_day.items() if s == "neutral"]

                # 市值分池：小盘 right 降级到 left（CS-03 大盘动量正）
                # ★PIT：按**当期可见**市值分档 —— 取调仓日之前最近完整月的 hist_mv（月内无前视）
                if use_mv_pool:
                    if mv_static_median is not None:
                        _mm, _mvmap, mv_median = "静态快照(兼容口)", mv_map, mv_static_median
                    else:
                        _mm, _mvmap, mv_median = _mv_pit(day)
                    if mv_median is not None:
                        small_right = [c for c in right_codes
                                       if mv_source.lookup(_mvmap, c) < mv_median]
                        if small_right:
                            right_codes = [c for c in right_codes if c not in small_right]
                            left_codes = left_codes + small_right
                        n_mv_rb += 1
                        n_mv_demote += len(small_right)
                        if _mm:
                            mv_months.add(_mm)
                        mv_log.append((str(day)[:10], _mm, mv_median, len(small_right),
                                       len(right_codes)))

                # 突破确认：right 池仅保留放量且非拥挤（CS-25/26）
                if use_breakout and right_codes:
                    right_codes = [c for c in right_codes
                                   if c in brk_all and pos < len(brk_all[c]) and brk_all[c].iloc[pos]]

                pools = [("left", left_codes), ("right", right_codes), ("neutral", neutral_codes)]
                sizes = {k: max(len(v), 1) for k, v in pools}
                total = sum(sizes.values())
                ws = {k: max(v / total, 0.10) for k, v in sizes.items()}
                wsum = sum(ws.values())
                w_left, w_right, w_neutral = ws["left"] / wsum, ws["right"] / wsum, ws["neutral"] / wsum

                def _pick(score_col, codes, w, k_cap):
                    hold = {}
                    if not codes or w <= 0:
                        return hold
                    sc = score_col[codes].dropna()
                    if len(sc) >= 1:
                        k = max(1, min(k_cap, len(sc)))
                        for c in sc.nlargest(k).index:
                            if day in panel[c].index:
                                px = panel[c].loc[day, "close"]
                                if not pd.isna(px):
                                    hold[c] = (float(px), float(px), str(day))
                    return hold

                left_hold = _pick(def_score.iloc[pos], left_codes, w_left, 6)
                right_hold = _pick(atk_score.iloc[pos], right_codes, w_right, 4)
                neutral_hold = _pick(neutral_score.iloc[pos], neutral_codes, w_neutral, 4)
                # ★P0-1：本日新买入 → 下一交易日按 T+1 开盘成交（成本价/HWM 在成交日改按 open）
                for _h in (left_hold, right_hold, neutral_hold):
                    pending_entry.update({_c: True for _c in _h})
                # 与 R1 同类修正：成本按换手摊入（费率口径），三池权重合计 = 组合 100% 换手，
                # 不乘持仓只数（旧写法最多按 14 只计 → 成本高估约 10 倍）
                cost_total += _one_side(day, "buy") * (w_left + w_right + w_neutral)

        ret = pd.Series(daily, index=dates[1:])
        ret_net = ret - cost_total / max(n - 1, 1)
        # ★P0-1 口径披露（不静默）
        print(f"[bt_engine.classified] 建仓首日 = {ENTRY_CALIBER}；"
              f"panel open 列={'有' if has_open_col else '**无**'}；"
              f"建仓 {n_entry} 次，open 缺口 {n_missing_open} 次"
              + ("（缺口按「以建仓日收盘成交」记 0 收益，不含隔夜跳空；不回退前视口径）"
                 if n_missing_open else ""))
        out = self._metrics(ret_net, cost_total, len(month_ends))
        out["entry_caliber"] = ENTRY_CALIBER
        out["entry_samples"] = n_entry
        out["entry_open_missing"] = n_missing_open
        # ★CS-03 口径披露（不静默）：市值档是否真的生效、用的哪个月、降级多少只
        out["mv_pool_caliber"] = ("pit_monthly" if (use_mv_pool and mv_static_median is None)
                                  else ("static_snapshot" if use_mv_pool and mv_static_median is not None
                                        else "off"))
        out["mv_rebalance_days"] = n_mv_rb
        out["mv_demoted_total"] = n_mv_demote
        out["mv_months_used"] = sorted(mv_months)
        if use_mv_pool:
            if mv_log:
                print(f"[bt_engine.classified] 市值档 CS-03 **生效**（口径={out['mv_pool_caliber']}，"
                      f"源={mv_source.MV_DB.name}::hist_mv 月度/亿元）：调仓日 {n_mv_rb} 个 / "
                      f"用到 {len(mv_months)} 个月份 / right→left 降级累计 **{n_mv_demote}** 只")
                for _d, _m, _med, _k, _rn in mv_log:
                    print(f"    {_d} ← PIT {_m or '—'}: mv_median={_med:.2f} 亿 → 降级 {_k} 只"
                          f"（right 剩 {_rn} 只）")
            else:
                print("[bt_engine.classified] 市值档 CS-03 **未生效**：无可用市值月份"
                      "（hist_mv.db 缺该区间数据）")
        return out

    @staticmethod
    def _build_score(closes, direction):
        panels = {}
        for name, sign in direction.items():
            if sign == 0 or name not in FACTOR_FUNCS:
                continue
            raw = FACTOR_FUNCS[name](closes.astype(float))  # ★向量化：整矩阵一次算
            panels[name] = raw * sign
        score = pd.DataFrame(0.0, index=closes.index, columns=closes.columns)
        for name, p in panels.items():
            score = score + p.rank(axis=1, pct=True)
        return score / max(len(panels), 1)

    @staticmethod
    def _metrics(ret_net, cost, n_months):
        eq = (1 + ret_net).cumprod()
        total = eq.iloc[-1] - 1
        annual = (1 + total) ** (252 / max(len(ret_net), 1)) - 1
        dd = ((eq - eq.cummax()) / eq.cummax()).min()
        sharpe = ret_net.mean() / ret_net.std() * np.sqrt(252) if ret_net.std() > 0 else 0
        return {"total": total, "annual": annual, "max_dd": dd, "sharpe": sharpe,
                "turnover_cost": cost, "n_months": n_months, "returns": ret_net}

    def run_comparison(self, codes, limit=100):
        """跑对比：等权基准 vs 反转+低波 vs 分类策略（三池）"""
        print(f"加载数据（限 {limit} 只）...")
        panel, closes = self.load_panel_full(codes[:limit])
        if panel is None or closes is None:
            print("数据不足")
            return
        print(f"面板: {closes.shape[0]} 天 × {closes.shape[1]} 只")
        # ★2026-10-06：CS-03 市值档改为**逐调仓日 PIT**（hist_mv.db），不再预取静态快照
        #   （原 `self._load_mv_map()` 读缺失的 circ_mv_map.csv ⇒ 整段跳过）

        bench_ret = closes.pct_change().fillna(0).mean(axis=1)
        print(f"\n{'策略':<22s} {'年化':>8s} {'回撤':>8s} {'夏普':>7s}")
        print("-" * 50)
        self._print_metrics("等权基准", bench_ret)

        reversal = {"rps_120": -1, "lowvol_60": -1, "mom_20": -1}
        try:
            r = self.backtest_direction(closes, reversal)
            print(f"{'反转+低波(方向化)':<20s} {r['annual']:>8.1%} {r['max_dd']:>8.1%} {r['sharpe']:>7.2f}")
        except Exception as e:
            print(f"反转失败: {e}")

        try:
            r = self.backtest_classified(panel, closes, use_mv_pool=True, use_breakout=True)
            print(f"{'分类策略(三池,分池+确认)':<20s} {r['annual']:>8.1%} {r['max_dd']:>8.1%} {r['sharpe']:>7.2f}")
        except Exception as e:
            print(f"分类策略失败: {e}")

    @staticmethod
    def _print_metrics(name, ret):
        eq = (1 + ret).cumprod()
        total = eq.iloc[-1] - 1
        annual = (1 + total) ** (252 / max(len(ret), 1)) - 1
        dd = ((eq - eq.cummax()) / eq.cummax()).min()
        sharpe = ret.mean() / ret.std() * np.sqrt(252) if ret.std() > 0 else 0
        print(f"{name:<22s} {annual:>8.1%} {dd:>8.1%} {sharpe:>7.2f}")


def main():
    ap = argparse.ArgumentParser(description="M5 回测引擎（全链路）")
    ap.add_argument("--start", default="2020-01-01")
    ap.add_argument("--end", default="2025-12-31")
    ap.add_argument("--topn", type=int, default=10)
    ap.add_argument("--limit", type=int, default=200)
    ap.add_argument("--mode", default="comparison", choices=["comparison", "classified", "direction"],
                    help="回测模式：comparison 对比 / classified 分类策略 / direction 方向化")
    args = ap.parse_args()

    import sqlite3
    # ★统一缓存目录解析（env LWQUANT_CACHE_DIR > params.yaml data.cache_dir > <repo>/data/cache）：
    #   直接 CFG["data"]["cache_dir"] 在「最小配置」params.yaml（无该键）下会 KeyError。
    con = connect_ro(DEFAULT_DB)
    codes = [r[0] for r in con.execute(
        "SELECT DISTINCT code FROM daily_bar WHERE code NOT LIKE 'sh.%' AND code NOT LIKE 'sz.%'")]
    con.close()
    print(f"缓存股票: {len(codes)} 只")

    eng = BtEngine(topn=args.topn, start=args.start, end=args.end)

    if args.mode == "direction":
        closes = eng.load_panel(codes[:args.limit])
        r = eng.backtest_direction(closes, {"rps_120": -1, "lowvol_60": -1, "mom_20": -1})
        print(f"反转+低波: 年化 {r['annual']:.1%} 回撤 {r['max_dd']:.1%} 夏普 {r['sharpe']:.2f}")
    elif args.mode == "classified":
        panel, closes = eng.load_panel_full(codes[:args.limit])
        r = eng.backtest_classified(panel, closes, use_mv_pool=True, use_breakout=True)
        print(f"分类策略: 年化 {r['annual']:.1%} 回撤 {r['max_dd']:.1%} 夏普 {r['sharpe']:.2f}")
    else:
        eng.run_comparison(codes, limit=args.limit)


if __name__ == "__main__":
    main()

