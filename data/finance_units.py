# -*- coding: utf-8 -*-
"""data/finance_units.py  财务指标口径归一（唯一真源  2026-09-13）

背景（本机实测）：
  finance.db(finance_report) / finance_quality.db(quality) 的实际写入方是外部数据源
  （source=akshare_ths / tdx-gpcw / 通达信 gpcw），**两类列口径不同，不能一刀切**：

    · ROE / 毛利率 / 资产负债率等 = **百分数**（如 roe 4.687 表示 4.687%、
      负债率 42.99 表示 42.99%）→ 走 as_ratio()：|v| > 1.5 视为百分数 ÷100；
    · **单季净利同比（sq_net_yoy / sq_rev_yoy）= 比率**，且 akshare_ths 与 tdx-gpcw
      **两个源都是比率**（2026-09-17 用「stored ≈ sq_net_profit/sq_net_profit.shift(4) − 1」
      逐源实测：两源 median(比值) 均 = 1.0000，|差|<0.02 占 akshare 99.9% / tdx 82.0%）
      → 走 _yoy_series()：**只剔除越界脏值，绝不 ÷100**。
      ★原实现把 tdx-gpcw 当百分数源 ÷100（docstring 亦如此记载）是**错的**：
        tdx 8.3479（+835%）被缩成 0.0835（+8.4%），实测 20,946 行被误缩、中位误差正好 1/100。

  而策略层（scan 触发规则、risk 红旗阈值、ranking 过滤）按**比率**编写
  （0.70 = 70%、roe>0.05 = 5%）。两种口径混用导致：

     quality_gap / value 的 `liability < 0.60 / 0.70` 因负债率 42.99 恒不成立
       这两类机会长期 0 命中（Pitch 候选只剩 revalue 一种，理由单一）
     revalue 的 `sq_nyoy > 0.50` 在百分数口径下实为>0.5%  731 只霸榜
     ranking_v2 的 `roe >= 0.05` 实为>0.05%，并把 174% 的脏值排到第 1
     risk 红旗阈值同时错位（见 risk/stock_risk.py 修复）

统一约定：**策略层一律按比率消费财务指标**；读取后必须经本模块归一：
  · 百分数列（roe/gross_margin/liability_to_asset…） → as_ratio()：|v| > 1.5 视为百分数 /100；
  · 同比列（sq_net_yoy/sq_rev_yoy…）              → _yoy_series()：两源同为比率，只剔除越界脏值。
超范围值（|ratio| > sanity）视为脏数据  None（如 akshare 的单季同比 1.6e9）。

用法：
    from data.finance_units import as_ratio, normalize_frame
    df["roe"] = df["roe"].map(as_ratio)
    normalize_frame(df, ["roe", "sq_net_yoy"])          # 就地归一多列
"""

PCT_ASSUME_THRESHOLD = 1.5     # |v| 超过该值  判为百分数口径
DEFAULT_SANITY = 1000.0        # 归一后 |值| 超此上限  判为脏数据（返回 None）


def as_ratio(v, sanity=DEFAULT_SANITY):
    """百分数  比率；已是比率则原样返回（幂等）；脏数据/缺失返回 None。

    >>> as_ratio(42.99)     # 资产负债率 42.99%  0.4299
    0.4299
    >>> as_ratio(0.4299)    # 已是比率  原样
    0.4299
    >>> as_ratio(1642447090.9) is None   # akshare 脏值  None
    True
    """
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f != f:                       # NaN
        return None
    if abs(f) > PCT_ASSUME_THRESHOLD:
        f = f / 100.0
    if sanity is not None and abs(f) > sanity:
        return None
    return f


# 单季同比（sq_net_yoy / sq_rev_yoy）：★2026-09-17 修正——**两个源都是比率口径**，
#   akshare_ths 与 tdx-gpcw 都不需要 ÷100。原实现把 tdx-gpcw 列入「百分数源」是错的：
#   实测 tdx 8.3479 = +835%（不是 8.35%），÷100 后 20,946 行被误缩（median 误差正好 0.01）。
#   降级/越界处置保留「置 None」语义，但阈值改为**本模块既有的脏值上限** DEFAULT_SANITY：
#     · |v| ≤ 1000（±100,000%）：与「sq_net_profit / sq_net_profit.shift(4) − 1」的复算一致
#       （akshare 各档 ≈100%；tdx 86%→65%→44% 逐档下降，不一致集中在「去年同期为负/近零」
#        这类同比本无意义的基数上，且符号相反 = 上游口径噪声，本模块无法也不应修补）
#       → 视为**真实数据**保留；经济含义极端者由下游自行截断（ranking_v2 :215 clip(-3,3)），
#       本模块**不重复截断**以免双重处理。
#     · |v| > 1000：tdx 在该区间与复算一致率跌至 1~3%（>1e4 为 0%），akshare 该区间为 1e9 级脏值
#       → 判为脏数据 置 None。
#   原 YOY_BOUND=3.0（"akshare 合理上限 300%"）不作为数据有效性判据：实测 3 < |v| ≤ 1000 区间内
#   akshare 有 11,693 行与复算一致（≈100%）、tdx 有 11,537 行为真增速，按 3.0 截断会**丢弃真数据**，
#   且按源给不同阈值正是本次要修掉的「同列不同口径」问题。
YOY_BOUND = DEFAULT_SANITY      # 单季同比（比率口径）的脏值上限；两源一致


def normalize_frame(df, cols, sanity=DEFAULT_SANITY):
    """就地归一 DataFrame 的一组列（只处理存在的列；返回同一 df 便于链式调用）"""
    if df is None:
        return df
    import pandas as pd
    for c in cols:
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce").map(
                lambda v: as_ratio(v, sanity=sanity))
    return df


# ============================================================
# 表级归一（供 finance_report / quality 读取方直接调用）
# ============================================================
def _yoy_series(df):
    """单季同比归一：**两源同为比率口径**（见上方 YOY_BOUND 注释），只剔除越界脏值。

    ★2026-09-17 修正：原实现按 source 分流（tdx-gpcw 走 as_ratio ÷100）是错的——
      tdx 与 akshare 存储的都是比率，÷100 会把 +835% 的真增速缩成 +8.4%。
    """
    import pandas as pd
    v = pd.to_numeric(df.get("__yoy__"), errors="coerce")
    return v.where(v.abs() <= YOY_BOUND)


def as_yoy_ratio(v, bound=YOY_BOUND):
    """单季同比（**比率口径**）**单值**归一：原样返回；仅越界脏值（|v| > bound）→ None。

    ★2026-09-17 新增（与 _yoy_series 同一规则，供只拿到**单个同比值**的调用点使用）：
      · DataFrame 批量路径 → normalize_finance_frame() / _yoy_series()；
      · 单值路径（如 `strategy/base_pool.py`、`factors/opportunities/stock_check.py`
        原本对 `sq_net_yoy` 误用 as_ratio()，会把 tdx 的 >150% 真增速 ÷100）→ 用本函数。
      **注意**：同比列**不得**用 as_ratio()（那是百分数列的规则）；同比也无倍率语义。
    """
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f != f:                       # NaN
        return None
    if abs(f) > bound:
        return None
    return f


def normalize_finance_frame(df):
    """就地归一 finance_report 派生列：roe / gross_margin 百分数比率；
    单季同比（sq_net_yoy / sq_rev_yoy）两源同为比率（见 _yoy_series）。"""
    if df is None or len(df) == 0:
        return df
    import pandas as pd
    for c in ("roe", "gross_margin", "gp_margin", "liability_to_asset"):
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce").map(as_ratio)
    for c in ("sq_net_yoy", "sq_rev_yoy", "net_yoy", "rev_yoy"):
        if c in df.columns:
            tmp = df[["source"]].copy() if "source" in df.columns else pd.DataFrame(index=df.index)
            tmp["__yoy__"] = df[c]
            df[c] = _yoy_series(tmp)
    return df


def normalize_quality_frame(df):
    """就地归一 quality 表派生列（本机实测全为百分数：roe_avg/gp_margin/liability_to_asset）
    current_ratio / cfo_to_np / cfo_to_or 是倍率，不归一。"""
    if df is None or len(df) == 0:
        return df
    return normalize_frame(df, ("roe_avg", "gp_margin", "liability_to_asset"))
