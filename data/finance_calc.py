# -*- coding: utf-8 -*-
"""自研财务关键指标计算器（反向验证数据源）

设计目标（用户指示：自己简单计算报表 → 反向验证外部数据源）：
1. 从基础财报数据（报告期累计值）自算关键指标：单季净利润、单季同比、年度 CAGR
2. 与外部数据源（AkShare）提供的指标对比，验证口径与可信度
3. 只算简单关键数据，先跑 demo

关键认知：
- AkShare 同花顺财务摘要的"净利润"是【报告期累计值】，"净利润同比增长率"是【累计同比】
- 我们的 C 因子（欧奈尔"当季 EPS 同比"）需要【单季值】→ 必须自算：本期累计 - 上期累计
- 自算单季同比 vs 数据源累计同比，口径不同 → 差异是预期的，这本身就是反向验证
"""
from datetime import datetime

# ---------------- 数值解析 ----------------

def parse_num(x):
    """解析 '1.47亿' / '46.84%' / False / 12345 等 → float 或 None"""
    if x is None or x is False:
        return None
    if isinstance(x, bool):
        return None
    if isinstance(x, (int, float)):
        return float(x)
    s = str(x).strip()
    if not s or s.lower() in ("false", "nan", "none", "-"):
        return None
    if s.endswith("%"):
        try:
            return float(s[:-1]) / 100.0
        except ValueError:
            return None
    mul = 1.0
    if s.endswith("万亿"):          # ★R672：`"1.5万亿"` 这种复合单位（否则会被当成"亿"再解析 → None）
        mul, s = 1e12, s[:-2]
    elif s.endswith("亿"):
        mul, s = 1e8, s[:-1]
    elif s.endswith("万"):
        mul, s = 1e4, s[:-1]
    try:
        return float(s) * mul
    except ValueError:
        return None


def parse_amount(x):
    """★R672：金额解析 → `(数值, 是否有单位后缀)`。

    · 有单位后缀（`亿`/`万`）⇒ `parse_num` 已换成分**元**（确定性），第二项 True；
    · 裸数字 ⇒ 单位未知，第二项 False（由 `to_yi` 按量级兜底）。
    """
    if x is None or isinstance(x, bool):
        return (None, False)
    s = str(x).strip()
    had = s.endswith("亿") or s.endswith("万")
    return (parse_num(x), had)


def to_yi(value, has_unit):
    """把 `parse_num` 的结果统一成**亿**（★R672 修的中心）。

    ★旧实现的 bug（实测 2026-11-27）：`v/1e8 if abs(v) > 1e7 else v` ——
      把 `[1e4, 1e7)` 区间的**元**当成了"亿"。样本：002776 的 2026-06-30 营业总收入
      原始值 `"990.64万"` ⇒ 9,906,400 **元** ⇒ 未除 1e8 ⇒ 入库成 **9,906,400 亿**（错 1e8 倍）。
      全表由此产生 56 行量纲级脏值（负营收也同理）。
    ★新规则：
      · **有单位后缀 ⇒ 一定是元 ⇒ 一律 ÷1e8**（不看量级）；
      · 裸数字 ⇒ `|v| >= 1e4` 视为元（÷1e8），否则视为亿（保留）。
        （裸数字本身就是"单位未知"的兜底；akshare 的财务摘要在这些列上基本都带单位。）
    """
    if value is None:
        return None
    if has_unit:
        return value / 1e8
    return value / 1e8 if abs(value) >= 1e4 else value


def quarter_month(period):
    """报告期 'YYYY-MM-DD' → (year, month)；失败返回 None"""
    try:
        d = datetime.strptime(str(period)[:10], "%Y-%m-%d")
        return d.year, d.month
    except (ValueError, TypeError):
        return None


def quarter_end_period(year, quarter):
    """(2026, 2) → '2026-06-30'（该季度最后一天）；非法季度返回 None

    ★R354：给「增量补拉」提供报告期字符串 —— 两个财报补拉通道（finance_report / quality）
    都按「库里已到哪一期」决定要不要再拉，必须用同一种期次表示法。
    """
    try:
        y, q = int(year), int(quarter)
    except (TypeError, ValueError):
        return None
    if not 1 <= q <= 4:
        return None
    import calendar
    m = q * 3
    return "%04d-%02d-%02d" % (y, m, calendar.monthrange(y, m)[1])


def expected_period(today=None, include_running=False):
    """「今天应该已经披露到哪一期」

    · 默认 include_running=False ⇒ 返回**最近一个已结束的季度**：2026-10-17 → '2026-09-30'
      （Q4 在进行中，所以最近已结束的是 Q3；Q3 季报 10 月起陆续披露，早报的票已在库里）
    · include_running=True ⇒ 装进行中的本季：2026-10-17 → '2026-12-31'（通常尚无数据，
      只有季报预告/早报的票会进来 —— 用于「想连当期一起拉」的场景）

    ★R354：这是 finance_report / quality 两个通道「增量 vs 全量」的判据。原实现每次全量
    重拉（quality 5,898 票 × 6 季 ≈ 4~5 小时、finance_report 逐票 HTTP ≈ 40 分钟），
    但库里历史早已齐备 —— 实测只有 704 票(quality) / 177 票(finance_report) 落后于期望期。
    """
    d = today or datetime.now().date()
    curb = (d.month - 1) // 3 + 1
    if include_running:
        return quarter_end_period(d.year, curb)
    if curb > 1:
        return quarter_end_period(d.year, curb - 1)
    return quarter_end_period(d.year - 1, 4)


# ---------------- 核心计算 ----------------

def to_cum_map(periods, values):
    """构造 {(year, month): 累计值} 时间映射"""
    m = {}
    for p, v in zip(periods, values):
        ym = quarter_month(p)
        vv = parse_num(v)
        if ym and vv is not None:
            m[ym] = vv
    return m


def single_quarter_values(cum_map):
    """累计值 → 单季值：本期累计 - 上一报告期累计

    注意：Q1(03-31) 累计即单季（基期为 0，不可用上年年报做基期！）
    """
    sq = {}
    for (y, m), cum in sorted(cum_map.items()):
        if m == 3:
            base = 0.0                # Q1 累计 = 单季（第一季无更短报告期）
        elif m == 6:
            base = cum_map.get((y, 3))
        elif m == 9:
            base = cum_map.get((y, 6))
        elif m == 12:
            base = cum_map.get((y, 9))
        else:
            base = None
        sq[(y, m)] = (cum - base) if base is not None else None
    return sq


def yoy(series, key, period_len=1):
    """同比：(本期 - 去年同期) / |去年同期|；series 为 {(y,m): val}"""
    y, m = key
    cur = series.get(key)
    prev = series.get((y - 1, m))
    if cur is None or prev is None or prev == 0:
        return None
    return (cur - prev) / abs(prev)


def annual_cagr(cum_map, n_years=3):
    """近 n 年年度净利润复合增速 CAGR：用年报(month=12)序列"""
    annual = {y: v for (y, m), v in cum_map.items() if m == 12}
    years = sorted(annual)
    if len(years) < n_years:
        return None, []
    last, first = annual[years[-1]], annual[years[-n_years]]
    if first is None or last is None or first <= 0:
        return None, [(y, annual[y]) for y in years[-n_years:]]
    cagr = (last / first) ** (1.0 / (n_years - 1)) - 1.0
    return cagr, [(y, annual[y]) for y in years[-n_years:]]


# ---------------- 因子口径输出 ----------------

def build_factor_table(df, profit_col="净利润", revenue_col="营业总收入",
                       ext_yoy_col="净利润同比增长率", ext_rev_yoy_col="营业总收入同比增长率"):
    """从 AkShare 财务摘要 df 构建自算因子表，并与外部指标对比

    返回 dict：periods / 累计 / 单季 / 自算单季同比 / 外部累计同比 / 自算营收同比 / ROE
    """
    periods = df["报告期"].tolist()
    profits = df[profit_col].tolist()
    revenues = df[revenue_col].tolist()
    ext_yoy = df[ext_yoy_col].tolist() if ext_yoy_col in df else [None] * len(df)

    cum_p = to_cum_map(periods, profits)
    cum_r = to_cum_map(periods, revenues)
    sq_p = single_quarter_values(cum_p)
    sq_r = single_quarter_values(cum_r)

    rows = []
    for (y, m) in sorted(cum_p):
        rows.append({
            "period": f"{y}-{m:02d}",
            "cum_profit": cum_p.get((y, m)),
            "sq_profit": sq_p.get((y, m)),
            "sq_yoy": yoy(sq_p, (y, m)),
            "sq_rev_yoy": yoy(sq_r, (y, m)),
        })
    # 外部同比（累计口径）按报告期对齐
    ext_map = {}
    for p, v in zip(periods, ext_yoy):
        ym = quarter_month(p)
        vv = parse_num(v)
        if ym and vv is not None:
            ext_map[ym] = vv
    for r in rows:
        y, m = int(r["period"][:4]), int(r["period"][5:7])
        r["ext_cum_yoy"] = ext_map.get((y, m))
    return rows, cum_p


def check_consistency(rows):
    """一致性检查：自算单季同比 vs 外部累计同比（预期口径不同，只做说明性对比）"""
    notes = []
    for r in rows[-4:]:
        sq, ext = r["sq_yoy"], r["ext_cum_yoy"]
        if sq is not None and ext is not None:
            diff = abs(sq - ext)
            tag = "接近" if diff < 0.05 else "差异(口径)"
            notes.append(f"{r['period']} 自算单季同比 {sq*100:+.1f}% vs 外部累计同比 {ext*100:+.1f}% [{tag}]")
    return notes
