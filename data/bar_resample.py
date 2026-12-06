# -*- coding: utf-8 -*-
"""日线 → 周线/月线合成（移植自 AkShare `akshare/utils/func.py::resample_kline`，MIT）。

## 为什么移植

本仓历史上"周线/月线"散落在 `build_*` 与各回测脚本里，各写一套：
有的把 `date` 取**周期内第一天**、有的取最后一天；有的把 `volume` 求和、有的取平均；
`preclose` 取首还是取末也没统一。这正是**口径漂移**的典型来源（同一策略换个脚本，收益就变）。

AkShare 的这份实现把语义定死了，且注释明确（MIT，可移植）：

| 列 | 取法 |
|---|---|
| `open` / `prevclose` | 周期内**第一个**交易日 |
| `high` / `low` | 周期内**极值** |
| `volume` / `amount` / `turnover` / 其他量额类 | 周期内**求和**（全空则留空，不填 0） |
| 其余列（`close`、`outstanding_share` 等） | 周期内**最后一个**交易日 |
| 行日期 | 周期内**最后一个交易日**（不是自然周末） |

## 用法

    from data.bar_resample import resample_kline
    weekly = resample_kline(daily_df, "weekly")          # df 需含 date 列、升序或乱序均可
    monthly = resample_kline(daily_df, "monthly", start_date="2020-01-01")

⚠️ 边界：**必须传入完整日线再按日期筛选**，否则首尾两根 K 线可能只含半个周期
（如从周三开始，那根"周线"只有 3 天）。`start_date/end_date` 在合成**之后**过滤，正是为了让这件事成立。
"""
from __future__ import annotations

import pandas as pd

__all__ = ["resample_kline", "KLINE_PERIODS"]

# K 线周期 -> pandas 周期频率；周线按自然周（周一至周日），月线按自然月
KLINE_PERIODS = {"daily": None, "weekly": "W", "monthly": "M"}

_KLINE_FIRST = {"open", "prevclose", "preclose"}
_KLINE_MAX = {"high"}
_KLINE_MIN = {"low"}
_KLINE_SUM = {
    "volume", "amount", "turnover", "after_volume", "after_amount",
    "postVol", "postAmt", "post_vol", "post_amt",
}


def resample_kline(df: pd.DataFrame, period: str,
                   start_date: str = "", end_date: str = "") -> pd.DataFrame:
    """把日线合成为周线或月线（语义见模块 docstring）。

    :param df: 含 `date` 列的日线（顺序无所谓；内部会按日期稳定排序）
    :param period: daily / weekly / monthly；daily 时原样返回
    :param start_date: 按**合成后**的日期筛选，空则不过滤（格式 YYYY-MM-DD）
    :param end_date: 同上
    :return: 列与 df 相同、按日期升序的 DataFrame
    :raises ValueError: period 非法
    """
    if period not in KLINE_PERIODS:
        raise ValueError(f"period 只能是 {list(KLINE_PERIODS)}，收到 {period!r}")
    freq = KLINE_PERIODS[period]
    if freq is None or df is None or len(df) == 0:
        return df

    data = df.copy()
    dates = pd.to_datetime(data["date"])
    data = data.iloc[dates.argsort(kind="stable").to_numpy()]
    key = pd.to_datetime(data["date"]).dt.to_period(freq).rename(None)

    how = {}
    for col in data.columns:
        if col == "date":
            how[col] = "last"          # 行日期 = 周期内最后一个交易日
        elif col in _KLINE_FIRST:
            how[col] = "first"
        elif col in _KLINE_MAX:
            how[col] = "max"
        elif col in _KLINE_MIN:
            how[col] = "min"
        elif col in _KLINE_SUM:
            # 整个周期都没有数据时保持为空，而不是 0
            how[col] = lambda x: x.sum(min_count=1)
        else:
            how[col] = "last"

    out = data.groupby(key, sort=True).agg(how).reset_index(drop=True)
    out = out[list(data.columns)]
    bar_dates = pd.to_datetime(out["date"])
    mask = pd.Series(True, index=out.index)
    if start_date:
        mask &= bar_dates >= pd.to_datetime(start_date)
    if end_date:
        mask &= bar_dates <= pd.to_datetime(end_date)
    return out[mask].reset_index(drop=True)
