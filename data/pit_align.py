# -*- coding: utf-8 -*-
"""时点（PIT）对齐：把"按变动日记录"的数据对齐到交易日（移植自 AkShare
`akshare/utils/func.py::ffill_to_index`，MIT）。

## 为什么移植

复权因子、股本、成分股、行业归属、ST 标记……这些东西都是**变动日**才有一条记录
（例如 2023-07-14 除权，因子从 1.23 变成 1.05）。做回测时不能在"变动日"取值，而要
在每个交易日取"**不晚于**该日期的最近一条记录"——这就是 PIT 对齐。

本仓现在有三种写法并存（`reindex().ffill()`、`merge_asof`、手写二分），边界行为不一致：

| 情况 | 正确行为 | 常见错误写法 |
|---|---|---|
| 变动日是非交易日（周六除权） | 下一个交易日起生效 | `reindex(trade_days)` 后 ffill 会把"周六"的记录**丢掉**（因为周六不在索引里） |
| 早于第一条记录的日期 | 取不到值（NaN），**不能**回填未来值 | 用 `bfill` 或 `ffill().bfill()` |
| 同一天有多条记录 | 取**最后**一条 | 取第一条（顺序不确定时结果随机） |

AkShare 的实现用「并集上 ffill 再 reindex」一次性解决前两行，且显式 `drop_duplicates(keep="last")`。

## 用法

    from data.pit_align import ffill_to_index
    factors = ffill_to_index(change_log, trade_days)   # index 为 DatetimeIndex

`change_log` 必须以 DatetimeIndex 为索引（可以无序）；返回以 `trade_days` 为索引、列相同的表。
"""
from __future__ import annotations

import pandas as pd

__all__ = ["ffill_to_index"]


def ffill_to_index(df: pd.DataFrame, index: pd.Index) -> pd.DataFrame:
    """把变动日记录按 PIT 语义对齐到给定日期（通常是交易日）。

    :param df: 以 DatetimeIndex 为索引的变动记录（可无序；同日多条取最后一条）
    :param index: 需要对齐到的日期（DatetimeIndex）
    :return: 以 index 为索引、列与 df 相同；早于首条记录的日期为 NaN
    """
    if df is None or len(df) == 0:
        return pd.DataFrame(index=pd.Index(index), columns=list(df.columns) if df is not None else [])
    df = df[~df.index.duplicated(keep="last")].sort_index()
    return df.reindex(df.index.union(index)).ffill().reindex(index)
