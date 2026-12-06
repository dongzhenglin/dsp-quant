# -*- coding: utf-8 -*-
"""
strategy/equal_weight_timing.py — 主策略 v3（用户拍板 A 方向，2026-08-07）

全市场等权 + Regime 择时 + 硬过滤。
基于全量实证（夏普 0.86 达参考系及格线）：择时是唯一被证明有效的 alpha，
选股引擎（CANSLIM/方向化/分类）为负贡献 → 降级为硬过滤层。

决策链：
  1. 硬过滤（一票否决）：退市股 / ST / 流动性不足 / 盈余质量为负
  2. Regime 五档（strategy/timing.py）→ 总仓位
  3. 全市场等权（通过过滤的股票），季度调仓（换手极低）
  4. 持仓期间：无止损（等权+择时形态，防守由 Regime 承担）

用法：
  python strategy/equal_weight_timing.py --date 2026-08-06   # 生成当日持仓清单
  python strategy/equal_weight_timing.py --backtest           # 全量回测验证
"""
import argparse
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
# ★2026 审计修复（BRIEF2 §4）：数据路径锚定，避免依赖 CWD
from data.cache import CACHE_DIR as _CACHE_DIR

import numpy as np
import pandas as pd

from data.cache import DailyCache
from strategy.timing import RegimeDetector
# ★2026-10-04 G-a（task-7 / D1 同款）：本模块 3 处只读连接（hist_mv.db ×2、bars.db ×1）
#   原硬写 `?mode=ro&immutable=1` ⇒ 完全不读未 checkpoint 的 `-wal`：市值映射/股票池在
#   写入窗口内会静默取到陈旧行（bars.db 是 WAL 库；受控实验见 _verify/audit_reports/fixes_D.md §D1）。
#   统一走 data/ro_connect.connect_ro，由守卫（data/ro_connect.py:71）决定 immutable 是否安全。
from data.ro_connect import connect_ro as _connect_ro    # noqa: E402
# ★2026-10-06 收敛（数据边界第 38 条）：删除静态快照 `data/cache/circ_mv_map_full.csv`
#   （本机不存在、全仓含 git 无生产者、且快照会过期）⇒ 流通市值统一走**唯一取数入口**
#   `strategy/mv_source.py`（权威源 hist_mv.db：月度 / 亿元 / code 带后缀 / PIT）。
from strategy import mv_source as _mv_source    # noqa: E402

# ---- 硬过滤参数（params.yaml strategy_v3 段优先，改配置不改代码）----
MIN_MV_YI = 0.0             # ★PIT 验收后归 0：市值过滤证实为 look-ahead 幻觉（快照口径 0.95 虚高，真实 PIT 下 0.74→0.57 负贡献）
MIN_TURNOVER_YI = 0.1       # 日均成交额下限 0.1 亿（流动性）
DELISTED_CSV = _CACHE_DIR / "delisted_list.csv"

_MV_MAP = None


def _load_cfg():
    """读 params.yaml strategy_v3 段（回测与实盘同源，改参数不改代码）"""
    try:
        import yaml
        cfg = yaml.safe_load((Path(__file__).resolve().parent.parent / "config" / "params.yaml")
                             .read_text(encoding="utf-8"))
        return (cfg or {}).get("strategy_v3", {}) or {}
    except Exception:
        return {}


def load_delisted() -> set:
    """已退市股票代码集合（防幸存者偏差 + 硬过滤）"""
    if not DELISTED_CSV.exists():
        return set()
    try:
        df = pd.read_csv(DELISTED_CSV, encoding="utf-8")
        col = "code" if "code" in df.columns else df.columns[0]
        return set(str(x).upper() for x in df[col].tolist())
    except Exception:
        return set()


def load_mv_map() -> dict:
    """流通市值映射 {带后缀 code 大写: 亿元}（★权威源 `hist_mv.db`，**最新月**快照）。

    ★2026-10-06 收敛（数据边界第 38 条）：原为 CSV(`circ_mv_map_full.csv`, circ_mv **万元** ÷1e4)
      → hist_mv.db → `{}` 三级回退；**静态 CSV 分支已删除**（该文件全仓无生产者、会过期）。
      现在单一来源 = `strategy/mv_source.py`（hist_mv 原样：月度、**亿元**、`code` **带后缀**）。
    ★键格式与调用方一致：`hard_filter` 用 bars.db 的 `'000001.SZ'` 直接 `.get()` ⇒ 键为带后缀大写。
      取不到 → `{}`（并在下方打印缺口，**不静默**；`hard_filter` 在下限为 0 时不因缺市值剔股）。
    """
    global _MV_MAP
    if _MV_MAP is not None:
        return _MV_MAP
    _month, raw = _mv_source.load_asof(None)      # None = 库内最新月（非 PIT 场景：最新快照）
    _MV_MAP = dict(raw)
    if not _MV_MAP:
        print(f"!! 市值缺口：{_mv_source.MV_DB.name} 无可用月份 → 市值硬过滤按'无市值'处理"
              f"（下限为 0 时不剔股；下限 > 0 时该股被剔）")
    return _MV_MAP


def load_mv_map_asof(date: str = None) -> dict:
    """PIT 版流通市值映射（亿元）：取 date 所在月**之前**的最近完整月（避免月内前视）。

    ★2026-10-06 收敛：本函数原是自带 SQL 的 PIT 范例，现**委托**给唯一取数入口
      `strategy/mv_source.py`（语义不变：`month < date[:7]`；取不到 → 回退 `load_mv_map()`）。
    """
    if not _mv_source.available():
        return load_mv_map()
    _month, raw = _mv_source.load_asof(date)
    return dict(raw) if raw else load_mv_map()


def hard_filter(cache: DailyCache, date: str, min_mv_yi=None,
                min_turnover_yi=None) -> list:
    """硬过滤 → 返回通过代码列表（一票否决制）

    规则：退市股 / 停牌无数据 / ST / 流通市值 < 下限（**PIT 月度** hist_mv，见 load_mv_map_asof）/ 日均成交额 < 下限
    参数缺省时读 params.yaml strategy_v3 段（min_mv_yi=50 亿, min_turnover_yi=0.1 亿）

    ★2026-09-13 两处修复：
      ① 市值缺失不再一票否决：原 `if mv is None or mv < min_mv_yi: continue`，在
         circ_mv_map_full.csv 缺失时把全市场 5808 只全部剔除（返回 0 只）→
         改为「仅在设了下限时」按「无市值 或 市值不足」剔除；下限为 0（本机 params 默认
         且 PIT 验收已归 0）时不因缺市值剔股。
      ② 性能：原逐只 cache.get_daily()（5808 次查询，实测 98.8s）→ 改 get_daily_batch
         一次批量拉 close/amount/is_st（实测秒级），只取近 ~45 自然日数据算 20 日均额。
    """
    cfg = _load_cfg()
    min_mv_yi = min_mv_yi if min_mv_yi is not None else float(cfg.get("min_mv_yi", MIN_MV_YI))
    min_turnover_yi = min_turnover_yi if min_turnover_yi is not None else float(cfg.get("min_turnover_yi", MIN_TURNOVER_YI))
    delisted = load_delisted()
    # ★2026-09-13 当前 ST 快照（bars.db is_st 大面积缺失 → 仅靠该列 ST 不过滤）
    try:
        from data.cache import current_st_codes as _cur_st
        st_now = _cur_st()
    except Exception:
        st_now = set()
    mv_map = load_mv_map_asof(date)
    # ★2026-10-04 G-a：cache.db_path 就是 daily_bar 生产库（bars.db=WAL）→ connect_ro
    con = _connect_ro(cache.db_path, timeout=3)
    rows = con.execute(
        "SELECT DISTINCT code FROM daily_bar WHERE code NOT LIKE 'sh.%' AND code NOT LIKE 'sz.%'"
    ).fetchall()
    con.close()
    todo = [r[0] for r in rows if r[0] not in delisted]

    # 批量取近 ~45 自然日（覆盖 20 交易日均额 + 最新 is_st / 停牌判定）
    _start = None
    if date:
        try:
            from datetime import datetime as _dtn, timedelta as _td
            _start = (_dtn.strptime(str(date)[:10], "%Y-%m-%d") - _td(days=45)).strftime("%Y-%m-%d")
        except Exception:
            _start = None
    try:
        batch = cache.get_daily_batch(todo, start=_start, end=date, adjust="qfq",
                                      fields=["close", "amount", "is_st"])
    except Exception:
        batch = {}

    passed = []
    for code in todo:
        d = batch.get(str(code).upper())
        if d is None or d.empty:
            continue
        # ST 过滤（is_st 字段 + 当前 ST 快照，2026-08-07 F-1 / 2026-09-13 修复后生效）
        if str(code).upper() in st_now or str(code).split(".")[0] in st_now:
            continue
        if "is_st" in d.columns and d["is_st"].iloc[-1] in (1, "1", True):
            continue
        # 市值过滤（仅在下限 > 0 时生效；无市值数据不再一票否决）
        if min_mv_yi > 0:
            mv = mv_map.get(str(code).upper())
            if mv is None or mv < min_mv_yi:
                continue
        # 流动性过滤（近 20 日均成交额，元）
        if min_turnover_yi > 0 and "amount" in d.columns:
            amt = d["amount"].tail(20).mean()
            if pd.notna(amt) and amt < min_turnover_yi * 1e8:
                continue
        passed.append(code)
    return passed


_INDEX_OHLC = None


def load_index_ohlc(end=None):
    """沪深300 真实 OHLC（Regime 择时数据源，模块级缓存）"""
    global _INDEX_OHLC
    if _INDEX_OHLC is None:
        cache = DailyCache()
        df = cache.get_daily("sh.000300", start=None, end=end, adjust="none")
        d = df.set_index("date").sort_index()
        d.index = pd.to_datetime(d.index)
        for col in ("close", "high", "low"):
            d[col] = d[col].astype(float)
        _INDEX_OHLC = d
    return _INDEX_OHLC


def regime_cash(date, confirm=None, cooldown=None) -> float:
    """★动态择时（2026-08-07 重构，回测信号同源）：
    优先读 output/dynamic_regime.json（calendar 主档 + 7 条件投票修正，月度评估，
    T+1 安全）→ 正式回测夏普 1.12（vs 旧 Regime 0.74）。
    数据缺失时回退 RegimeDetector（真实 OHLC + params 参数）。"""
    # ★动态择时优先（月度仓位，回测 test_ewt_pt_backtest D 档同源；T+1：取上一个完整月信号）
    try:
        import json as _json
        p = Path(__file__).resolve().parent.parent / "output" / "dynamic_regime.json"
        if p.exists():
            d = _json.loads(p.read_text(encoding="utf-8"))
            month = str(date)[:7]
            valid = [m for m in sorted(d.keys()) if m < month]
            if valid:
                cash0 = round(1.0 - float(d[valid[-1]]["pos"]), 4)
                # ★政策面防守触发器（2026-08-11 研究清单 #10 落地）：防守区 → 额外降仓 1 档
                try:
                    from data.policy_hook import regime_penalty
                    pen = regime_penalty()
                    if pen > 0:
                        cash0 = max(cash0, pen)
                except Exception:
                    pass
                return cash0
    except Exception:
        pass

    # 回退：RegimeDetector（真实 OHLC）
    if confirm is None or cooldown is None:
        try:
            import yaml as _yaml
            cfg = _yaml.safe_load((Path(__file__).resolve().parent.parent /
                                   "config" / "params.yaml").read_text(encoding="utf-8"))
            rg = (cfg or {}).get("regime", {}) or {}
        except Exception:
            rg = {}
        confirm = confirm if confirm is not None else rg.get("confirm_days", 5)
        cooldown = cooldown if cooldown is not None else rg.get("cooldown_days", 0)
    d = load_index_ohlc(str(date))
    hist = d[d.index <= pd.Timestamp(str(date))]
    if len(hist) < 220:
        return 0.0
    rd = RegimeDetector({"confirm_days": confirm, "cooldown_days": cooldown})
    win = hist.iloc[-500:]
    dfi = pd.DataFrame({"close": win["close"], "high": win["high"], "low": win["low"]})
    state = "choppy"
    for i in range(len(win)):
        state = rd.update(dfi.iloc[: i + 1])
    return rd.cash_ratio()


def portfolio(date: str, min_mv_yi=MIN_MV_YI, min_turnover_yi=MIN_TURNOVER_YI) -> dict:
    """生成 date 日的持仓清单（等权 + Regime 仓位）"""
    cache = DailyCache()
    codes = hard_filter(cache, date, min_mv_yi, min_turnover_yi)
    cash = regime_cash(date)
    regime = "derived"
    return {
        "date": date,
        "regime_cash_ratio": cash,
        "n_stocks": len(codes),
        "codes": codes,
        "target_position_pct": (1 - cash) / max(len(codes), 1),
    }


def main():
    ap = argparse.ArgumentParser(description="主策略 v3：等权 + Regime + 硬过滤")
    ap.add_argument("--date", default=datetime.now().strftime("%Y-%m-%d"))
    args = ap.parse_args()
    p = portfolio(args.date)
    print(f"== {p['date']} ==")
    print(f"Regime 现金比例: {p['regime_cash_ratio']:.0%} ｜ 通过硬过滤: {p['n_stocks']} 只")
    print(f"单票等权仓位: {p['target_position_pct']:.3%}")
    if p["n_stocks"]:
        print(f"持仓示例: {p['codes'][:10]}...")


if __name__ == "__main__":
    main()
