# -*- coding: utf-8 -*-
"""守卫：日线合成（bar_resample）与 PIT 对齐（pit_align）的语义。

★2026-11-27 新增（AkShare 移植第三步）：这两个函数是从 AkShare 移植的**口径定义器**，
  一旦被改坏，周线/月线与复权因子的回测结果会整体偏移，且不会有任何报错——
  属于"静默错数"，必须有守卫。

单跑：
    .\\.venv\\Scripts\\python.exe -B -X utf8 validation\\test_bar_resample_pit.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data.bar_resample import resample_kline          # noqa: E402
from data.pit_align import ffill_to_index             # noqa: E402

CASES = []


def case(fn):
    CASES.append(fn)
    return fn


def _daily(n_days: int = 10, start: str = "2026-11-02") -> pd.DataFrame:
    """构造 n 个**连续交易日**的日线（跳过周末）。"""
    days = pd.bdate_range(start, periods=n_days)
    return pd.DataFrame({
        "date": days.strftime("%Y-%m-%d"),
        "code": "000001.SZ",
        "open": [10.0 + i for i in range(n_days)],
        "high": [11.0 + i for i in range(n_days)],
        "low": [9.0 + i for i in range(n_days)],
        "close": [10.5 + i for i in range(n_days)],
        "preclose": [9.9 + i for i in range(n_days)],
        "volume": [100.0 * (i + 1) for i in range(n_days)],
        "amount": [1000.0 * (i + 1) for i in range(n_days)],
        "turn": [1.0] * n_days,
    })


@case
def a1_weekly_ohlc_semantics():
    """周线：开取首、高低取极值、收取末、量额求和、行日期取周期内最后交易日。"""
    df = _daily(10)                       # 2026-11-02(一) ~ 2026-11-13(五)
    w = resample_kline(df, "weekly")
    assert len(w) == 2, f"10 个交易日应合成 2 根周线，实际 {len(w)}"
    first = w.iloc[0]
    assert first["date"] == "2026-11-06", f"第一根周线日期应为该周最后交易日，实际 {first['date']}"
    assert first["open"] == 10.0, "周开盘应取周一开盘"
    assert first["high"] == 11.0 + 4, "周最高应取 5 天最大值"
    assert first["low"] == 9.0, "周最低应取 5 天最小值"
    assert first["close"] == 10.5 + 4, "周收盘应取周五收盘"
    assert first["volume"] == sum(100.0 * (i + 1) for i in range(5)), "周成交量应求和"
    assert first["amount"] == sum(1000.0 * (i + 1) for i in range(5)), "周成交额应求和"
    assert first["preclose"] == 9.9, "preclose 应取首日（不是末日）"


@case
def a2_monthly_and_single_day_week():
    """月线合成 + 跨月边界（11 月末 3 天 + 12 月初 2 天 → 2 根）。"""
    df = _daily(3, start="2026-11-26")     # 11-26,27,30（周内 3 天）
    extra = _daily(2, start="2026-12-01")
    both = pd.concat([df, extra], ignore_index=True)
    m = resample_kline(both, "monthly")
    assert len(m) == 2, f"跨月应合成 2 根月线，实际 {len(m)}"
    assert m.iloc[0]["date"] == "2026-11-30"
    assert m.iloc[0]["volume"] == sum(df["volume"])


@case
def a3_filter_after_resample():
    """区间筛选作用在**合成后**的日期上（否则首尾会只剩半个周期）。"""
    df = _daily(10)
    w = resample_kline(df, "weekly", start_date="2026-11-09")
    assert len(w) == 1 and w.iloc[0]["date"] == "2026-11-13", w.to_dict()
    w2 = resample_kline(df, "weekly", end_date="2026-11-06")
    assert len(w2) == 1 and w2.iloc[0]["date"] == "2026-11-06"


@case
def a4_daily_passthrough_empty_and_invalid():
    df = _daily(3)
    assert resample_kline(df, "daily") is df, "daily 必须原样返回（不复制、不改顺序）"
    empty = df.iloc[0:0]
    assert len(resample_kline(empty, "weekly")) == 0
    try:
        resample_kline(df, "yearly")
    except ValueError:
        pass
    else:
        raise AssertionError("非法 period 必须抛 ValueError")


@case
def a5_column_order_and_dtype_preserved():
    df = _daily(10)
    w = resample_kline(df, "weekly")
    assert list(w.columns) == list(df.columns), "合成后列顺序必须与输入一致"
    assert str(w["code"].iloc[0]) == "000001.SZ"


@case
def b1_pit_weekend_change_applies_next_trading_day():
    """周六（非交易日）的变动记录，必须从下一个交易日起生效 —— 这是最常见的错法。"""
    trade_days = pd.to_datetime(["2023-07-13", "2023-07-14", "2023-07-17", "2023-07-18"])
    log = pd.DataFrame({"factor": [1.23, 1.05]},
                       index=pd.to_datetime(["2023-07-14", "2023-07-15"]))   # 15 号是周六
    out = ffill_to_index(log, trade_days)
    # 07-13 早于首条记录 → NaN（PIT 不许回填未来值）；07-17（周一）必须吃到周六的 1.05
    assert pd.isna(out.loc["2023-07-13", "factor"]), out["factor"].tolist()
    assert out.loc["2023-07-14", "factor"] == 1.23
    assert out.loc["2023-07-17", "factor"] == 1.05, "周六的变动必须从下一个交易日起生效"
    assert out.loc["2023-07-18", "factor"] == 1.05


@case
def b2_no_lookahead_before_first_record():
    """早于首条记录的日期 → NaN（绝不能回填未来值）。"""
    trade_days = pd.to_datetime(["2023-07-10", "2023-07-11", "2023-07-12"])
    log = pd.DataFrame({"factor": [9.9]}, index=pd.to_datetime(["2023-07-12"]))
    out = ffill_to_index(log, trade_days)
    assert pd.isna(out.loc["2023-07-10", "factor"])
    assert pd.isna(out.loc["2023-07-11", "factor"])
    assert out.loc["2023-07-12", "factor"] == 9.9


@case
def b3_duplicate_dates_keep_last():
    trade_days = pd.to_datetime(["2023-07-13", "2023-07-14"])
    log = pd.DataFrame({"factor": [1.0, 2.0]},
                       index=pd.to_datetime(["2023-07-13", "2023-07-13"]))
    out = ffill_to_index(log, trade_days)
    assert out.loc["2023-07-13", "factor"] == 2.0, "同日多条应取最后一条"


@case
def b4_empty_and_unaligned_index():
    empty = pd.DataFrame(columns=["factor"], index=pd.DatetimeIndex([]))
    trade_days = pd.to_datetime(["2023-07-13"])
    out = ffill_to_index(empty, trade_days)
    assert len(out) == 1 and list(out.columns) == ["factor"]
    # 输入索引乱序也要正确处理
    log = pd.DataFrame({"factor": [1.0, 2.0, 3.0]},
                       index=pd.to_datetime(["2023-07-18", "2023-07-13", "2023-07-14"]))
    out2 = ffill_to_index(log, trade_days + pd.Timedelta(days=0))
    assert out2.loc["2023-07-13", "factor"] == 2.0


def main() -> int:
    failed = []
    for fn in CASES:
        title = (fn.__doc__ or "").strip().splitlines()
        label = title[0] if title else fn.__name__
        try:
            fn()
            print(f"  PASS  {fn.__name__}  {label}")
        except Exception as e:                                    # noqa: BLE001
            failed.append((fn.__name__, e))
            print(f"  FAIL  {fn.__name__}: {type(e).__name__}: {e}")
    print(f"\n{len(CASES) - len(failed)}/{len(CASES)} passed")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
