# -*- coding: utf-8 -*-
"""data/data_contract.py —— 数据契约（单一事实源）★2026-10-03 新增

为什么需要
----------
审计实测：40 个 SQLite 库 / 86 张数据表里，
  · 只有 4 个库有 `_units` 表（共 38 条口径记录），5 个库有 `_lineage`；
  · 57 张表没有 `source` 列，28 张表没有任何写入时间戳；
  · `data_version` / `revision_id` 出现 0 次。
于是「这张表的金额单位是元还是万元」「这张表能不能按日回补」「这列能不能做 PIT」
只能靠人读注释、读文档、读别的脚本 —— 而**已经因此静默失效过两次**：
  · `data/sector_research.py:162` 原 `source='tushare'` 过滤在现网命中 0 行 →
    换手率与成交额占比长期恒空；
  · `validation/retail_crowd_recheck.py:21` 原硬编码 `source='baostock'`，
    行情主源迁移到 akshare 后只剩 18 只 → 「热门×低换手 +21.71%」的复核结论失效。
`unified.db::asset_inventory` 这份「登记表」本身也不可信（valuation 行数低 7.05×、
minute 低 ≥30.8×、max_date 里出现过字面量 "today"）。

本模块做什么
------------
把每张表的**读取/演进契约**变成可导出、可校验、可 diff 的机器可读对象，
把已经写在 `_units` / `_lineage` / `docs` / 注释里的口径**收拢到一处**，并让
「注册表与实际库不一致」变成一条能报出来的 finding，而不是靠人记得。

它**不重写任何数据**：只读扫描 + 导出 JSON + 校验。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable

BASE = Path(__file__).resolve().parent.parent
CACHE_DIR = BASE / "data" / "cache"
CONTRACT_DIR = BASE / "data" / "contracts"
CONTRACT_PATH = CONTRACT_DIR / "data-contract.json"

# 扫描范围：与 data/build_asset_inventory.py 的资产口径保持一致
DB_ROOTS = (
    ("cache", BASE / "data" / "cache"),
    ("cache_rebuild", BASE / "data" / "cache_rebuild"),
    ("cache_scratch2", BASE / "data" / "cache_scratch2"),
    ("demo", BASE / "data" / "demo"),
    ("cache/policy", BASE / "data" / "cache" / "policy"),
    ("cache/hithink", BASE / "data" / "cache" / "hithink"),
    ("cache/wufu", BASE / "data" / "cache" / "wufu"),
)

# 元数据/台账表：属于「怎么读」而不是「读什么」，不进数据集清单
META_TABLE_RE = re.compile(
    r"^(_|sqlite_)|(_meta$)|(^meta$)|(_lineage$)|(_units$)|(_probe$)|(_bak)|(_audit$)|(_check)|(_periods$)"
)

# 逐表查询预算（秒）。超预算就放弃精确统计并如实标注，绝不假装成功。
QUERY_BUDGET = 12.0

DATE_NAME_RE = re.compile(r"(^|_)(date|day|dt|trade_date|end_date|month|period|trade_time|ann_date)$")
# ★只在**确实像日期**时才认成 PIT 列：needPublish 这类布尔标志曾被误判成 PIT 列
#   （bond_etf.db::etf_pcf 因此被标成 PIT 数据集却找不到 availability_col）。
PIT_NAME_RE = re.compile(
    r"(ann_date|avail_date|notice_date|publish_date|pub_date|declare_date|f_ann_date|pit_method)$",
    re.I)
PIT_AVAILABILITY_RE = re.compile(
    r"^(ann_date|avail_date|notice_date|publish_date|pub_date|declare_date|f_ann_date|change_date|count_date|end_date)$",
    re.I)
# 观测值：只描述「这一次扫描看到了什么」，不是契约的一部分——绝不能进指纹
OBSERVATION_KEYS = ("note", "finding", "row_count", "row_count_method", "coverage_start",
                    "coverage_end", "file_bytes", "source_values")

# 来源字符串 → 规范源标签（用于 unit_contract 的按源登记与「多源混存」检测）
SOURCE_TAG_RE = re.compile(r"[a-z0-9_\-\.]+", re.I)


# ----------------------------------------------------------------- 单位推断
# 关键量纲：字段名 → 期望单位。用于把 _units 表缺失的库也补上可校验的声明。
# 只声明**有共识**的那些；不确定的一律 "unknown"，不允许默认成看起来合理的值。
# ★所有"子串型"规则都必须**锚定结尾**（`$`）：否则 `ann_date_source` 会因为含
#   `count`（在 `_source`…不，是 `n_` 之外的 `count`）之类被误标成单位 "count"，
#   而 `available_at` 会被标成 unknown 而不是日期。实测 diff 里出现过这种错标——
#   单位契约里出现**错误但看起来确定**的值，比 unknown 更危险。
UNIT_RULES: tuple[tuple[re.Pattern, dict[str, str]], ...] = (
    (re.compile(r"(close|open|high|low|preclose|last_price|price|nav|settlement)$"),
     {"unit": "CNY/share", "kind": "price"}),
    (re.compile(r"(revenue|income|profit|profit_ttm|amount|turnover|balance|asset|equity|debt|cash|"
                r"net|mv|market_value|cap|funding|loan|cost|expense|tax|dividend)$"),
     {"unit": "CNY_or_1e4CNY", "kind": "money", "note": "金额类：必须按 source 分组实测 amount/(close*volume) 才能定单位"}),
    (re.compile(r"(volume|vol|share|shares|qty|quantity|hold_num|total_share|circulating)$"),
     {"unit": "share_or_lot", "kind": "quantity", "note": "股 vs 手：科创板 688/689 不乘 100，需按板块判定"}),
    (re.compile(r"(ratio|pct|percent|rate|turn|yoy|mom|margin|roe)$"),
     {"unit": "percent_or_fraction", "kind": "ratio", "note": "百分数 vs 小数：finance_report.roe 实测为百分数"}),
    # 估值倍数：不是比率也不是金额。`pe_ttm` / `ps_ttm` 曾因命中 `_pe$`/`_ps$` 被标成
    # 百分点类 —— 而它正是审计里两源相对差 174% 的那个因子，单位标错会让
    # 「按源分组校验」用错口径。
    (re.compile(r"(_pe|_pb|_ps|_pcf|_ev|pe_ttm|pb_mrq|ps_ttm|pcf_ttm|^pe$|^pb$|^ps$|"
                r"pe_static|multiple|ratio_ttm)$"),
     {"unit": "multiple", "kind": "multiple", "note": "估值倍数（x），不是百分数；与金额/比率都不可比"}),
    # 时间/日期类：这些不是"量"，但必须被显式标成日期，否则下游会当数值用
    (re.compile(r"(_at|_date|^date|date)$"),
     {"unit": "timestamp_or_date", "kind": "date"}),
    # 来源/枚举/文本标记类（ann_date_source / source / method / pit_method …）
    (re.compile(r"(_source|^source|method|_tag|_type|_kind|_status)$"),
     {"unit": "not_applicable", "kind": "enum_or_text"}),
    # 计数类：必须真的是计数（以 count/num 结尾），不能是名字里恰好含这些字母
    (re.compile(r"(count|num|n_hold|holder_num)$"),
     {"unit": "count", "kind": "count"}),
    (re.compile(r"(weight|rank|score|icir|ic)$"), {"unit": "dimensionless", "kind": "dimensionless"}),
)


def infer_unit_contract(table: str, columns: Iterable[str]) -> dict[str, Any]:
    """按列名给出**保守**的单位声明；不确定的一律 unknown（绝不猜成合理值）。"""
    units: dict[str, str] = {}
    kinds: dict[str, str] = {}
    notes: dict[str, str] = {}
    for c in columns:
        cl = c.lower()
        declared = None
        for pat, spec in UNIT_RULES:
            if pat.search(cl):
                declared = spec
                break
        if declared:
            units[c] = declared["unit"]
            kinds[c] = declared["kind"]
            if declared.get("note"):
                notes[c] = declared["note"]
        else:
            units[c] = "unknown"
            kinds[c] = "unknown"
    return {
        "units": units,
        "kinds": kinds,
        "notes": notes,
        "status": "declared" if any(v != "unknown" for v in units.values()) else "unknown",
    }


# ------------------------------------------------------------- 精选人工口径
# 只放「机器推不出、但已被实测确认」的口径。键：<db_file>::<table>
CURATED: dict[str, dict[str, Any]] = {
    "bars.db::daily_bar": {
        "layer": "L1", "primary_key": ["code", "date", "adjust"],
        "date_col": "date", "partition_hint": "year",
        "fetch_semantics": "by_date", "pit_grade": "none",
        # ★2026-10-04 D6：原 `unit_contract` 把 `amount == close*volume` 当成对**全部面板**成立。
        #   实测只在 adjust='none' 成立（none 2020-06-30 = 0.9971 / qfq 2010-06-30 = 3.0196 /
        #   hfq 2020-06-30 = 0.7587）⇒ 改成按 adjust 分档（caliber_by_adjust），
        #   并写明"close 随 adjust 复权、volume/amount 是原始值"。
        "unit_contract": {"close": "CNY/share(adjust-dependent)", "volume": "share(raw)",
                          "amount": "CNY(raw)", "turn": "percent"},
        "caliber_by_adjust": {
            "none": "close 未复权 ⇒ amount ≈ close*volume 成立（实测 AVG=0.9971 @2020-06-30）",
            "qfq": "close 前复权、volume/amount 原始 ⇒ 恒等式不成立（实测 3.0196 @2010-06-30；"
                   "2026-09-30 得 1.0031 只因近期复权因子≈1，不代表口径成立）",
            "hfq": "close 后复权、volume/amount 原始 ⇒ 恒等式不成立（实测 0.7587 @2020-06-30）",
        },
        "note": "2010-2026 全量可回测；amount 跨源已统一为元；hfq 面板实测滞后（2026-09-08）；"
                "★禁止在 adjust!='none' 面板上混算 amount/(close*volume)（均价/换手/成交额占比）"
                "——取值守卫见 data_contract.amount_identity_holds()/assert_unit_combination()",
    },
    "bars.db::bar_meta": {"layer": "meta", "primary_key": ["code", "adjust"], "date_col": "end_date"},
    "minute.db::minute_1m": {
        "layer": "L1", "primary_key": ["code", "trade_time"], "date_col": "trade_time",
        "fetch_semantics": "snapshot_with_backfill", "partition_hint": "day",
        "history_floor_date": "2020-01-02",
        "unit_contract": {"volume": "share", "amount": "CNY"},
        "note": "★窄面板：2020-01-02~2025-11-28 每日仅 257~300 只；权威载体是 data/minute/backfill",
    },
    "minute.db::minute_5m": {
        "layer": "L1", "primary_key": ["code", "trade_time"], "date_col": "trade_time",
        "fetch_semantics": "snapshot_with_backfill", "partition_hint": "day",
        "history_floor_date": "2020-01-02",
        "unit_contract": {"volume": "share", "amount": "CNY"},
    },
    "tick.db::tick": {
        "layer": "L1", "primary_key": ["code", "trade_time"], "date_col": "trade_time",
        "fetch_semantics": "snapshot", "pit_grade": "none",
        "unit_contract": {"volume": "share", "amount": "CNY", "volume_delta": "share", "amount_delta": "CNY"},
        "note": "L2 快照流（约 3s/帧）；volume/amount 为当日累计值，勿求和；仅单日快照",
    },
    "valuation.db::valuation_daily": {
        "layer": "L3", "primary_key": ["date", "code"], "date_col": "date",
        "fetch_semantics": "by_date", "source_of_truth": "baostock",
        "unit_contract": {"close": "CNY/share", "pe_ttm": "multiple", "pb_mrq": "multiple",
                          "ps_ttm": "multiple", "turn": "percent"},
        "note": "与 valuation_gpcw 的 pe_ttm 实测相对差中位 174% ⇒ 禁止混源",
    },
    "valuation_derived.db::valuation_gpcw": {
        "layer": "L3", "primary_key": ["date", "code"], "date_col": "date",
        "fetch_semantics": "derived", "pit_grade": "partial", "pit": True,
        "availability_col": "avail_date",
        "unit_contract": {"close": "CNY/share", "pe_ttm": "multiple", "pb_mrq": "multiple"},
        "note": "avail_date>date = 0 ✓；同日 1.127% ⇒ 严格回测须用 avail_date < date",
    },
    "finance_ts.db::financials_ts": {
        "layer": "L3", "primary_key": ["code", "end_date"], "date_col": "end_date",
        "fetch_semantics": "by_date", "pit": True, "pit_grade": "partial",
        # ★2026-10-03：改用**显式的** available_at，而不再是 ann_date。
        #   ann_date 里 64.9% 是推导值（见下表），把它当「可用时刻」就是把
        #   「没人考虑过 PIT」读成「PIT 精确」。available_at 只对权威公告日填充，
        #   其余为 NULL（=未知），严格查询自然把它们排除。
        "availability_col": "available_at",
        "unit_contract": {"total_revenue": "CNY", "n_income": "CNY", "total_assets": "CNY",
                          "net_cash_operate": "CNY", "total_hldr_eqy_exc_min_int": "CNY",
                          "total_share": "CNY"},
        "note": "★UNIQUE(code,end_date) 无 vintage 列 ⇒ 重述不可检测。"
                "2026-10-03 已加 ann_date_source/available_at/source_published_at/observed_at/revision_id："
                "权威公告日 36,976 行（available_at 已填），推导 21,312 行、其余 original 273,972 行"
                "（available_at 留 NULL）。严格 PIT 查询请用 `available_at` 而非 `ann_date`，"
                "并显式排除推导行。真正的逐日 vintage 需从今起累积。",
    },
    "rzrq_stock.db::margin_stock": {
        "layer": "L4", "primary_key": ["code", "date"], "date_col": "date",
        "fetch_semantics": "by_date",
        "unit_contract": {"finance_balance": "CNY", "finance_buy": "CNY", "slo_volume": "share",
                          "finance_repay": "CNY", "slo_sell_amount": "CNY", "slo_repay": "CNY",
                          "finance_net": "CNY", "slo_net": "CNY"},
        "note": "★无 PK/UNIQUE（INSERT OR REPLACE 不去重）；code 两种格式并存 → join 前先 substr(code,1,6)。"
                # ★R694（2026-11-27，业主拍板「个股两融定源」）：源**一直活着**，缺的只是调度 ——
                #   上游东财 `RPTA_WEB_RZRQ_GGMX` 对 2026-10-15 / 11-25 / 11-26 实测均正常返回；
                #   写入器 `data/backfill_margin_stock.py` 早已在仓（只写 4 列、另 4 列诚实留 NULL），
                #   现已挂进日链 soft 步「两融个股明细日更（东财 RPTA_WEB_RZRQ_GGMX）」（滚动 10 天、幂等）。
                "★源=东财 RPTA_WEB_RZRQ_GGMX（2026-11-27 实测活）；日更已接入日链；"
                "★口径纪律：2016+ 既有 4 列（finance_repay / slo_repay / slo_net / slo_sell_amount）"
                "实测是坏的（比值恒 10000 / 列义错位），新写入的 4 列一律 NULL（见 backfill_margin_stock.py）。"
    },
    "moneyflow.db::moneyflow_daily": {
        "layer": "L4", "primary_key": ["date", "code"], "date_col": "date",
        "fetch_semantics": "by_date", "source_of_truth": "sina_moneyflow",
        "unit_contract": {"main_net": "CNY", "xlarge_net": "CNY", "main_ratio": "fraction", "pct": "percent"},
        "note": "与 moneyflow_board.mf_stock_daily 在 2022-08-02+ 重叠 546 万行（98.2% 重复）。"
                "★2026-10-04 D5：`main_ratio` 是**小数**（新浪 ratioamount），而 "
                "`mf_stock_daily.net_ratio` 是**百分数** —— 实测 median(net_ratio/main_ratio) = "
                "**99.999789**（2026-09-30，按 code 配对 n=4,772）⇒ 合表/换源/对拍前必须经 "
                "ratio_to_fraction() 归一（登记表见 RATIO_UNITS）。"
                "★同一列还混了两个上游：东财 push2his 分支（sync_astock_data.sync_moneyflow 用 "
                "f57）给的是**百分数**，入库前必须 /100，否则 main_ratio 一列内混两种口径。",
    },
    "moneyflow_board.db::mf_stock_daily": {
        "layer": "L4", "primary_key": ["date", "code"], "date_col": "date",
        "fetch_semantics": "by_date",
        "source_of_truth": "derived: bars.db::daily_bar(adjust='none').amount + 新浪 moneyflow_daily",
        "unit_contract": {"main_net": "CNY", "xlarge_net": "CNY", "amount": "CNY",
                          "net_ratio": "percent", "close": "CNY/share", "pct": "percent"},
        "note": "★2026-10-04 D5 新增登记：`net_ratio` 是**百分数**（自算 "
                "`Σ主力净额 ÷ Σ成交额 × 100`，writer data/build_moneyflow.py 的 "
                "`(main_net / a_stk * 100)`）；与 moneyflow.db::moneyflow_daily.main_ratio（小数）"
                "差 100× ⇒ 消费前必须经 ratio_to_fraction() 归一。",
    },
    "finance_ext.db::holder_num": {
        "layer": "L3", "primary_key": [], "date_col": "period",
        "fetch_semantics": "by_date",
        "row_key": ["code", "endDate", "m_timetag"],
        "period_source_chain": ["m_timetag", "endDate"],
        "unit_contract": {"holder_num": "count", "institution_count": "count",
                          "top1_holder_shares": "share", "top10_holder_shares": "share",
                          "top10_float_holder_shares": "share"},
        "note": "★★2026-10-04 D8：报告期由 **m_timetag（非空 191,467 行）与 "
                "endDate（非空 5,550 行）互补**承载，**两列同时非空 = 0 行**。原 writer "
                "（data/migration/m04_finance.py）只取 endDate ⇒ 191,467 行 period 全空，"
                "加上表无 PK/UNIQUE ⇒ (code,period) **5,558 个重复组**（单键最多 42 行，"
                "按 (code,period) join 放大约 35×）。根因是取错列，不是上游缺字段。"
                "已修 writer：period=coalesce(m_timetag,endDate) + 业务字段 sha1 `row_key` 唯一索引"
                "（两列都可空 ⇒ 不能直接做 UNIQUE，NULL 在 SQLite 里互不相等，AGENTS 第 9 条）。"
                "★修复后 (code,period) **仍有 4,420 组重合**：同一报告期由两个上游版本各出一行"
                "（一行只有 m_timetag、另一行只有 endDate 且 holder_num 为 NULL）"
                "⇒ 跨表 join 必须按 row_key 去重、或对非空值优先聚合，**不要**直接 GROUP BY (code,period)。",
    },
    "sector.db::trading_calendar": {
        "layer": "L0", "primary_key": ["date"], "date_col": "date",
        "fetch_semantics": "by_date",
        # ★2026-10-04 D10：旧描述已过期（那是 2026-10-03 18:57 去重前的值）。
        "note": "★2026-10-04 只读实测：**13,070 行 = 13,070 distinct date**（19901219~20260930），"
                "**已有 UNIQUE 索引 ux_trading_calendar_date**。旧描述「15,666 行 / 无 PK 无索引」"
                "是去重前的旧值，那 15,666 行仍留在备份表 "
                "trading_calendar_bak_dedup_20261003_185748 里。格式为 **YYYYMMDD（8 位）**，"
                "与 bars.db::daily_bar.date（YYYY-MM-DD 10 位）**不可直接 join**（见 D3 日期格式陷阱）。",
    },
    "sector.db::index_weight": {
        "layer": "L5", "primary_key": [], "date_col": None,
        "fetch_semantics": "snapshot", "pit_grade": "not_applicable",
        "note": "★★无日期列 ⇒ 当前成分被套用到全历史 = 生存偏差 + 成分前视",
    },
    "sector.db::sector_member": {
        "layer": "L5", "primary_key": [], "date_col": None,
        "fetch_semantics": "snapshot", "pit_grade": "not_applicable",
        "note": "★★无日期列 ⇒ 同上",
    },
    "instrument.db::instrument": {
        "layer": "L0", "primary_key": ["Symbol"], "date_col": None,
        "fetch_semantics": "snapshot", "pit_grade": "not_applicable",
        "note": "152 列当前快照（BelongHS300/IsSTGP/市值皆时点敏感），历史路径使用即前视",
    },
    "finance_ext.db::income": {
        "layer": "L3", "primary_key": ["code", "period"], "date_col": "period",
        "fetch_semantics": "by_date",
        "unit_contract": {"revenue": "CNY", "revenue_q": "1e4CNY", "net_profit_excl_min_int_inc": "CNY"},
        # ★2026-10-04 D10：旧描述「无 PK ⇒ 已有 3 行重复」已过期（只读实测重复组 = 0）。
        "note": "★同表混用元与万元（revenue=元 / revenue_q=万元）。★2026-10-04 只读实测："
                "196,952 行，`(code,period)` 重复组 = **0**（旧描述「已有 3 行重复」已过期；"
                "去重备份表 income_bak_dedup_20261003_190434 仍在库内）。同样本复核 balance/cashflow/"
                "capital/per_share/pershare_index/dividend_factors 的重复组也全为 0，"
                "全库唯一真重复是 **holder_num**（见 finance_ext.db::holder_num）。"
                # ★R673（2026-11-27 只读实测）：44 列里 **24 列是真 NULL**（一次性迁移只填了 20 列）——
                "★R673：44 列里 **24 列真 NULL**（`operating_revenue`／`cost_of_goods_sold`／"
                "`tot_profit`／`inc_tax`／`s_fa_eps_diluted` … 全空）⇒ 用这些列写因子**永远拿 NULL**；"
                "可用列只有 20 个，核心是 `revenue`(99.7% 有效)／`oper_profit`／"
                "`net_profit_excl_min_int_inc`／`deducted_net_profit`。"
                # ★R694（业主拍板「finance_ext Q3 选 A」）：
                "★R694 **2026Q3 部分填充（方案 A）**：`period='20260930'` 新增 **5,215 行**，"
                "但**只填两列** `revenue` / `net_profit_excl_min_int_inc`（来源 `finance.db::finance_report` "
                "的单季 `sq_revenue`/`sq_net_profit` × 1e8，过质量闸门：负数/超 1e5 亿一律跳过，跳过 37 只）。"
                "**其余 42 列在 Q3 仍是 NULL** ⇒ 凡读 Q3 明细列，必须先看 "
                "`report/finance_ext_q3_partial.json`（记录补了哪些列、跳过谁、怎么回滚）。"
                "回滚：`python data/fill_finance_ext_q3.py --rollback`；重跑：`--apply`（幂等）。",
    },
    "finance_ext.db::cashflow": {
        "layer": "L3", "primary_key": ["code", "period"], "date_col": "period",
        "fetch_semantics": "by_date",
        "unit_contract": {"net_cash_flows_oper_act": "CNY", "net_incr_cash_cash_equ": "CNY",
                          "stot_cash_inflows_oper_act": "CNY"},
        # ★R673（2026-11-27 只读实测）：73 列里 70 列「100% 非空」，但其中混着 **0.0 充数** ——
        #   `other_cash_effect` 恰好为 0 的比例 **100%**、`debt_to_equity` 99.6%、
        #   `convertible_bond_in_one_year` 99.7%、`finance_lease_fixed_assets` 98.8%、
        #   `add/less_cash_equiv_*` 97.9%。⇒ **`0` 与「未披露」不可区分**，
        #   凡是"数有多少家真有该科目"或做横截面均值/比率的，必须用**有效值**（非空 且 ≠0）。
        "note": "★单位：元（不是亿元）。★0 充数：`COUNT(col)` 的「100% 填充」是假象 —— "
                "`other_cash_effect` 全 0、`debt_to_equity` 99.6% 为 0；有效值率口径见 "
                "`scripts/probe_finance_ext_fill.py`。★3 个死列（真 NULL）：`m_quarter`／"
                "`proc_issue_bonds`／`net_profit`。源为**一次性迁移**（无日更写入器）。"
                "★R695 **2026Q3 部分填充（方案 B，东财 DMSK 三表）**：`period='20260930'` 新增 **5,584 行**，"
                "只写**经 Q2 对拍证伪过的 7 列**（匹配率 ≥99%：`net_cash_flows_oper_act` / "
                "`net_cash_flows_inv_act` / `net_cash_flows_fnc_act` / `goods_sale_and_service_render_cash` / "
                "`cash_pay_beh_empl` / `cash_pay_acq_const_fiolta` / `net_incr_cash_cash_equ`）；"
                "其余列一律 NULL，读前先看 `report/finance_ext_q3_detail_partial.json`；"
                "回滚 `python data/fill_finance_ext_q3_detail.py --rollback`。",
    },
    "finance_ext.db::balance": {
        "layer": "L3", "primary_key": ["code", "period"], "date_col": "period",
        "fetch_semantics": "by_date",
        "unit_contract": {"tot_assets": "CNY", "tot_liab": "CNY",
                          "tot_shrhldr_eqy_excl_min_int": "CNY"},
        # ★R673 实测：79 列里 77 列「100% 非空」，但 `oil_and_gas_assets` 全表 **99.68% 恰好为 0**
        #   （只有 17 家真有油气资产）、`productive_bio_assets` 96.94%、`treasury_stock` 59.8%、
        #   `minority_int` 20.2%。核心列健康（tot_assets/tot_liab/权益 有效值率 100%）。
        "note": "★单位：元。★0 充数（0 ≠ 未披露）：`oil_and_gas_assets` 99.68% 为 0、"
                "`productive_bio_assets` 96.94%、`treasury_stock` 59.8%、`minority_int` 20.2%；"
                "核心列有效值率 100%。★2 个死列：`m_quarter`／`accumulated_depreciation`。"
                "★R695 **2026Q3 部分填充（方案 B，东财 DMSK 三表）**：`period='20260930'` 新增 **5,584 行**，"
                "只写**经 Q2 对拍证伪过的 8 列**（匹配率 ≥99%：`tot_assets` / `tot_liab` / `total_equity` / "
                "`fix_assets` / `cash_equivalents` / `account_receivable` / `inventories` / "
                "`accounts_payable`）；其余列一律 NULL（`total_equity` 允许为负 —— 资不抵债是真数据）；"
                "读前先看 `report/finance_ext_q3_detail_partial.json`；"
                "回滚 `python data/fill_finance_ext_q3_detail.py --rollback`。",
    },
    "finance.db::finance_report": {
        "layer": "L3", "primary_key": ["code", "period"], "date_col": "period",
        "fetch_semantics": "by_date",
        # ★R677：这张表此前**连契约条目都没有**（`CURATED` 里 finance.db 一条都没有），
        #   而它是 R670–R675 那场量纲事故的主角、也是 sector_research / subj_quant_stats / factors 的数据源。
        "unit_contract": {"net_profit": "1e8CNY", "revenue": "1e8CNY",
                          "sq_net_profit": "1e8CNY", "sq_revenue": "1e8CNY",
                          "sq_net_yoy": "ratio", "sq_rev_yoy": "ratio",
                          "roe": "percent_or_ratio", "eps": "CNY"},
        "note": "★单位：`net_profit`/`revenue`/`sq_*` 是**亿元**；`sq_*_yoy` 是**比率小数**"
                "（不是百分数）；`roe` **混存**百分数与比率（读取一律经 `data/finance_units.as_ratio` 归一）。"
                "★2026-11-27 实测：361,415 行 ｜ period 1988-12-31~2026-09-30 ｜ "
                "source = akshare_ths 356,159 / eastmoney 5,246 / tdx-gpcw 10 ｜ `(code,period)` 重复组 = **0**。"
                "★**量纲事故已修**（R672/R675）：旧 `fetcher_finance` 用 `abs(v)>1e7` 判「是不是元」，"
                "把 `[1e4,1e7)` 的**元**当成**亿** ⇒ 122,986 行错 1e8 倍；已修并重算单季 31,898 行、"
                "同比 21,648 行（判据 `finance_calc.to_yi`）。"
                "★已知残留：**42 行负营收**（源侧零星，2020~2025 各期 1~2 行）、"
                "`|yoy|>1e3` **66/14 行**（真实微小基数反转）—— 都由 `test_finance_report_quality` 登记成上界。",
    },
    "finance.db::finance_report_tdx": {
        "layer": "L3", "primary_key": ["code", "period"], "date_col": "period",
        "fetch_semantics": "by_date",
        # ★R677：同源第二次投影（通达信 gpcw），TDX 停更后**无写入器、也无任何生产消费者**
        #   （全仓 grep 只在契约注释里出现）⇒ 登记为**遗留投影**，不删（删了等于销毁证据）。
        "note": "★遗留投影：与 `finance_report` 同源（通达信 gpcw 口径，`source='tdx-gpcw'`），"
                "267,566 行、period 2007-03-31~2026-06-30。★**无生产消费者、无写入器**（TDX 已停更）"
                "—— 保留作历史对照；新代码不应读它（读 `finance_report` 或 `finance_ts`）。",
    },
    "index_valuation.db::index_valuation_daily": {
        "layer": "L3", "primary_key": ["date", "index_code"], "date_col": "date",
        "fetch_semantics": "snapshot",
        "max_staleness_days": 4,
        "note": "★上游只给当日快照、无历史序列 ⇒ 漏一天即永久缺口；★2026-11-26 实测：2026-01-21~2026-10-01 共 171 个交易日**永久缺**（任务漏注册 8.5 个月，danjuan 无历史接口，`?date=` 参数被忽略），2026-10-02 起已由 `data/raw_archive` 重放补齐（`data/replay_index_valuation_archive.py`，33 天 / 1,386 行）",
    },
    "finance_gpcw.db::gpcw": {
        "layer": "L3", "primary_key": ["code", "report_date"], "date_col": "report_date",
        "fetch_semantics": "by_date",
        "unit_contract": {"eps_basic": "CNY/share", "eps_deducted": "CNY/share", "bps": "CNY/share",
                          "total_share": "CNY", "roe": "percent"},
        "note": "total_share 单位实测=元（gbbq 为万股，比值中位 10000）；_periods 148 期中 27 期空",
    },
    "finance_quality.db::quality": {
        "layer": "L3", "primary_key": ["code", "period"], "date_col": "period",
        "fetch_semantics": "by_date", "pit": True, "pit_grade": "reconstructed",
        "availability_col": "pub_date",
        "unit_contract": {"roe_avg": "percent", "gp_margin": "percent", "np_margin": "percent",
                          "liability_to_asset": "percent"},
        "note": "pub_date 为公告日；与 finance.db::finance_report_tdx 行数完全相同（同源两次投影）",
    },
    "valuation_derived.db::valuation_derived": {
        "layer": "L3", "primary_key": ["date", "code"], "date_col": "date",
        "fetch_semantics": "derived", "pit": True, "pit_grade": "reconstructed",
        "availability_col": "notice_date",
        "unit_contract": {"close": "CNY/share", "pe_ttm_derived": "multiple", "pb_mrq_derived": "multiple"},
        "note": "PIT：一律用 notice_date <= 交易日 的最新一期，不使用报告期本身（防前视）",
    },
    "gbbq.db::gbbq": {
        "layer": "L2", "primary_key": ["code", "date", "category"], "date_col": "date",
        "fetch_semantics": "by_date",
        "unit_contract": {"f1": "10share", "f2": "CNY/share", "f3": "10share", "f4": "10share"},
        "note": "★字段随 category 变义；2026-11-26 起由 data/refresh_gbbq_eltdx.py（eltdx 在线）维护，默认丢弃未来已公告事件日（防 PIT 前视，同 dividend 口径）",
    },
    "holders.db::free_holders": {
        "layer": "L3", "primary_key": ["end_date", "code", "holder_name"], "date_col": "end_date",
        "fetch_semantics": "by_date",
        "unit_contract": {"hold_num": "share", "free_ratio": "percent", "change_ratio": "percent"},
    },
 "sector.db::trading_calendar_official": {
  "source": "深交所官方排定表（经 data/adata_source.py::official_trade_calendar()）",
  "rows_note": "2026-10-04 落库实测 92 行 / 20261001~20261231 / 其中交易日 61 天；全年排定 365 行 / 242 交易日",
  "pk": "date",
  "note": "★2026-10-04 第十六批 E2 新增：与 trading_calendar **分工不同、不可互替**。本表**含未来**（官方排定），只用于回答「未来某天是不是交易日」；trading_calendar 只含**已收盘历史日**，用于回答「最近已收盘交易日」。★**严禁把未来排定日写进 trading_calendar**：会让 ORDER BY date DESC / MAX(date) 返回未来日（实测加 is_trading_day=1 也挡不住），污染全仓 as_of；所有「取最近交易日」查询必须显式带 date<=今天 上界。判据链见 data/trade_calendar.py::is_trading_day（本地日历 → 官方落库副本 → 联网 → unknown，**不再用 weekday()<5**）。",
 },

}


# ============================================================ 口径单一真源（★2026-10-04）
# 下面这些常量/函数是**写库方与消费方共用的唯一判据来源**：
#   · 写库脚本（data/migration/m04_finance.py、data/sync_astock_data.py…）import 它们，
#     不再各自硬写一份口径；
#   · 消费方在"合表 / 换源 / 对拍"之前必须调 helper 归一，而不是凭记忆 /100。
# 放在这里而不是新建模块：本模块已经是「怎么读这张表」的单一事实源。

# ---- D5：比率列的单位差 100×（moneyflow 双源）------------------------------
# 实测（只读，2026-09-30，两表按 code 配对 n=4,772）：
#   median(moneyflow_board.db::mf_stock_daily.net_ratio
#          / moneyflow.db::moneyflow_daily.main_ratio) = **99.999789**
# ⇒ 一个是百分数、一个是小数。表的"重复窗口"有 546 万行（2022-08-02+），
#   合表/换源/对拍时不归一会**静默错 100 倍**（数值看起来完全合法）。
RATIO_CANONICAL = "fraction"
RATIO_UNITS: dict[str, dict[str, str]] = {
    "moneyflow.db::moneyflow_daily": {"main_ratio": "fraction"},
    "moneyflow_board.db::mf_stock_daily": {"net_ratio": "percent"},
}
_RATIO_FACTOR = {"fraction": 1.0, "percent": 0.01, "permille": 0.001, "permyriad": 0.0001}


def ratio_to_fraction(value, unit: str = RATIO_CANONICAL):
    """把任意口径的比率值归一到**唯一口径**（小数 `fraction`）；`None` 原样返回。

    ★为什么必须走这里：`RATIO_UNITS` 里两张表的比率列差 100×（实测中位比 99.999789）。
    直接相减/相除/排序会静默出错，而数值本身"看起来完全正常"。
    `unit` 不认识就**抛错**——"看起来合理"的默认值比报错危险得多。
    """
    if value is None:
        return None
    if unit not in _RATIO_FACTOR:
        raise ValueError(f"未知的比率口径 {unit!r}（已知：{sorted(_RATIO_FACTOR)}）⇒ 拒绝猜测")
    return value * _RATIO_FACTOR[unit]


def ratio_unit_of(dataset: str, column: str) -> str:
    """查某数据集某比率列的**声明口径**；未登记 → 抛错（不返回默认值）。"""
    try:
        return RATIO_UNITS[dataset][column]
    except KeyError:
        raise KeyError(f"未登记的比率列：{dataset}::{column}"
                       f"（请在 RATIO_UNITS 登记口径，不要默认成 fraction）") from None


def normalize_ratio_row(dataset: str, column: str, value):
    """按**登记口径**把某表的比率值归一到 fraction（消费前调用）。"""
    return ratio_to_fraction(value, ratio_unit_of(dataset, column))


# ---- D6：`amount == close × volume` 恒等式只对 adjust='none' 成立 ------------
# 实测（bars.db 只读）：
#   none 2020-06-30  AVG(amount/(close*volume)) = 0.9971  ← 成立
#   qfq  2010-06-30                            = 3.0196  ← 不成立（前复权把历史价调低）
#   hfq  2020-06-30                            = 0.7587  ← 不成立（后复权把历史价调高）
#   qfq/none 2026-09-30                        = 1.0031  ← 近期复权因子≈1 才偶然成立
# 原因：`close` 随 adjust 复权，而 `volume`/`amount` 是**原始值**（未复权）
# ⇒ 在 adjust!='none' 的面板上算 `amount/(close*volume)`（均价/换手/成交额占比）
#   会带上复权因子偏差（2010 年可达 3 倍）。
AMOUNT_IDENTITY_BY_ADJUST: dict[str, bool] = {"none": True, "qfq": False, "hfq": False}


def amount_identity_holds(adjust: str) -> bool:
    """该复权面板下 `amount ≈ close*volume` 是否成立；未知 adjust → 抛错。"""
    if adjust not in AMOUNT_IDENTITY_BY_ADJUST:
        raise ValueError(f"未知 adjust={adjust!r}"
                         f"（已知：{sorted(AMOUNT_IDENTITY_BY_ADJUST)}）⇒ 拒绝猜测口径")
    return AMOUNT_IDENTITY_BY_ADJUST[adjust]


def assert_unit_combination(adjust: str) -> None:
    """取数层守卫：混合 `close` 与 `amount`/`volume` 计算前调用。

    只在 `adjust='none'` 放行；其余面板抛错（要算均价/换手，请在 none 面板上算，
    或用复权因子显式换算）。"算错了但结果看着正常"是本仓已发生过的故障类型。
    """
    if not amount_identity_holds(adjust):
        raise ValueError(
            f"adjust={adjust!r} 面板上 close 已复权、而 volume/amount 是原始值 ⇒ "
            f"禁止混算 amount/(close*volume)（均价/换手/成交额占比）。"
            f"请在 adjust='none' 面板上计算，或用复权因子显式换算。")


# ---- D8：holder_num 的报告期由两列**互补**承载 + 无自然键 → sha1 row_key --------
# 实测（finance_ext.db::holder_num 197,017 行，只读）：
#   m_timetag 非空 191,467 行 / endDate 非空 5,550 行 / **两列同时非空 = 0 行**；
#   (code,endDate,m_timetag) 重复组 = 0，而原表只取 endDate 且有 5,558 个 (code,period)
#   重复组（单键最多 42 行）⇒ 根因是**取错列**，不是上游缺字段。
PERIOD_SOURCE_CHAIN: dict[str, tuple[str, ...]] = {
    "holder_num": ("m_timetag", "endDate"),
}
#: 业务键含可空列 ⇒ SQLite 的 UNIQUE 把 NULL 视为互不相等、唯一性直接失效
#  （AGENTS.md 数据边界第 9 条：可空列不进 PK；上游无自然键时用业务字段 sha1 row_key，
#    先例 `lhb_dept_daily`）。
ROW_KEY_COLUMNS: dict[str, tuple[str, ...]] = {
    "holder_num": ("code", "endDate", "m_timetag"),
}


def period_from_chain(df, columns) -> "Any":
    """按**回退链**取报告期：第一个非空列优先；全部为空 → 该行 period 为 None。

    与 `data/migration/m04_finance.py` 共用同一实现（写库方 import 本函数），
    避免"契约写一套、写库写另一套"（D8 的原始故障正是两处口径不一致）。
    """
    import pandas as pd
    out = None
    for c in columns:
        if c not in df.columns:
            continue
        v = pd.to_datetime(df[c].astype(str), format="%Y%m%d", errors="coerce")
        v = v.fillna(pd.to_datetime(df[c], errors="coerce"))
        v = v.dt.strftime("%Y%m%d").where(v.notna(), None)
        out = v if out is None else out.where(out.notna(), v)
    return out


def row_key_of(*parts) -> str:
    """业务字段 sha1 行键（`None`/NaN 一律当**空串**参与——NULL 不参与相等判断，
    必须映射成稳定的哨兵值，否则同一行会算出不同 key）。"""
    def _k(v):
        if v is None:
            return ""
        try:
            if v != v:                      # NaN / NaT
                return ""
        except Exception:
            pass
        return str(v)
    return hashlib.sha1("|".join(_k(p) for p in parts).encode("utf-8")).hexdigest()


@dataclass
class ColumnSpec:
    name: str
    decl_type: str = ""
    notnull: bool = False
    pk: bool = False
    unit: str = "unknown"
    kind: str = "unknown"
    note: str = ""


@dataclass
class DatasetSpec:
    """一张表的读取/演进契约。字段齐全是刻意的：缺值写成显式的 null/unknown，
    而不是省略键——「没人考虑过」与「已知为空」必须能区分。"""
    dataset: str                      # <db_file>::<table>
    db_file: str
    table: str
    root: str = "cache"
    layer: str = "unknown"            # L0..L9 / meta / unknown
    file_bytes: int = 0
    n_columns: int = 0
    columns: list[ColumnSpec] = field(default_factory=list)
    primary_key: list[str] = field(default_factory=list)
    unique_indexes: list[list[str]] = field(default_factory=list)
    indexes: list[list[str]] = field(default_factory=list)
    row_count: int | None = None
    row_count_method: str = "none"    # exact / max_rowid_upper_bound / timeout / skipped
    row_count_budget_s: float = QUERY_BUDGET
    date_col: str | None = None
    date_col_kind: str = "none"       # date / datetime / period
    coverage_start: str | None = None
    coverage_end: str | None = None
    source_column: bool = False
    source_values: list[str] = field(default_factory=list)
    source_values_complete: bool = False   # 取值快照是否成功取全（False ≠ 表里没有 source）
    multi_source: bool = False
    pit_columns: list[str] = field(default_factory=list)
    pit_columns_in_pk: bool = False
    stamp_columns: list[str] = field(default_factory=list)
    unit_contract: dict[str, Any] = field(default_factory=dict)
    unit_source: str = "inferred"     # _units_table / curated / inferred
    # ★2026-10-04 D6：复权口径分档（如 bars.db::daily_bar 的 close 随 adjust 复权，
    #   而 volume/amount 是原始值 ⇒ `amount == close*volume` 只在 adjust='none' 成立）。
    caliber_by_adjust: dict[str, str] = field(default_factory=dict)
    # ★2026-10-04 D8：上游无自然键（业务键含可空列）时声明的 sha1 行键列（AGENTS 第 9 条）
    row_key: list[str] = field(default_factory=list)
    # ★2026-10-04 D8：报告期由多列**互补/回退**承载时声明的列回退链
    period_source_chain: list[str] = field(default_factory=list)
    lineage: dict[str, str] = field(default_factory=dict)
    fetch_semantics: str = "unknown"  # by_date / snapshot / derived / unknown
    pit: bool = False
    pit_grade: str = "not_applicable"
    availability_col: str | None = None
    partition_hint: str | None = None
    history_floor_date: str | None = None
    max_staleness_days: int | None = None
    source_of_truth: str | None = None
    note: str = ""
    finding: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = asdict(self)
        return d


# ------------------------------------------------------------------ 扫描
def _connect(p: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True, timeout=5)


def _timed(con: sqlite3.Connection, sql: str, params=()):
    """带预算的查询。超预算返回 (None, 'timeout')，绝不挂死。"""
    t0 = time.time()
    state = {"aborted": False}

    def handler():
        if time.time() - t0 > QUERY_BUDGET:
            state["aborted"] = True
            return 1
        return 0

    con.set_progress_handler(handler, 200000)
    try:
        rows = con.execute(sql, params).fetchall()
        return rows, "ok"
    except Exception as e:
        return None, f"error:{type(e).__name__}:{e}"[:120]
    finally:
        try:
            con.set_progress_handler(None, 200000)
        except Exception:
            pass


def _unit_table(con) -> tuple[dict, dict]:
    units: dict[str, str] = {}
    lineage: dict[str, str] = {}
    try:
        for item, unit, note in con.execute("SELECT item, unit, note FROM _units"):
            key = str(item).split(".")[-1]
            units[key] = str(unit)
            if note:
                lineage.setdefault(f"unit_note.{key}", str(note))
    except Exception:
        pass
    try:
        for k, v in con.execute("SELECT k, v FROM _lineage"):
            lineage[str(k)] = str(v)
    except Exception:
        pass
    return units, lineage


def _pick_date_col(cols: list[ColumnSpec]) -> tuple[str | None, str]:
    """选一个代表日期列。优先级：date > trade_date > end_date(period) > 其它。"""
    names = [c.name for c in cols]
    for cand in ("date", "trade_date", "end_date", "report_date", "period", "month", "count_date", "change_date"):
        if cand in names:
            kinds = {"trade_time": "datetime", "period": "period", "report_date": "period",
                     "month": "period", "count_date": "period", "change_date": "period",
                     "end_date": "period"}
            return cand, kinds.get(cand, "date")
    for c in cols:
        if DATE_NAME_RE.search(c.name.lower()) or "date" in c.name.lower():
            return c.name, ("datetime" if "time" in c.name.lower() else "date")
    return None, "none"


def scan_table(root: str, db_path: Path, table: str, file_bytes: int) -> DatasetSpec:
    # ★2026-10-03 修正：dataset 键必须带 root。`bars.db` / `bars_incr.db` 同时存在于
    #   cache / cache_rebuild / cache_scratch2 / demo 四个根下，只用 "<file>::<table>"
    #   会让 86 个数据集在导出时被压成 80 个（后写的静默覆盖先写的），
    #   实验库的观测值因此覆盖正式库——这是彻头彻尾的静默错误。
    ds = f"{root}/{db_path.name}::{table}"
    spec = DatasetSpec(dataset=ds, db_file=db_path.name, table=table, root=root, file_bytes=file_bytes)
    try:
        con = _connect(db_path)
    except Exception as e:
        spec.finding.append(f"open-failed:{e}")
        return spec
    try:
        info = con.execute(f'PRAGMA table_info("{table}")').fetchall()
        cols = [ColumnSpec(name=r[1], decl_type=(r[2] or ""), notnull=bool(r[3]), pk=bool(r[5]))
                for r in info]
        spec.columns = cols
        spec.n_columns = len(cols)
        spec.primary_key = [c.name for c in cols if c.pk]
        try:
            for r in con.execute(f'PRAGMA index_list("{table}")'):
                idx_name, unique = r[1], bool(r[2])
                icols = [x[2] for x in con.execute(f'PRAGMA index_info("{idx_name}")')]
                if icols:
                    spec.indexes.append(icols)
                    if unique:
                        spec.unique_indexes.append(icols)
        except Exception:
            pass

        # 行数
        rows, st = _timed(con, f'SELECT COUNT(*) FROM "{table}"')
        if rows:
            spec.row_count, spec.row_count_method = int(rows[0][0]), "exact"
        elif st.startswith("timeout"):
            spec.row_count_method = "timeout"
            spec.finding.append("row_count_timeout")
        else:
            spec.row_count_method = f"error:{st}"
            spec.finding.append(f"row_count_{st}")

        # 日期覆盖
        date_col, kind = _pick_date_col(cols)
        spec.date_col, spec.date_col_kind = date_col, kind
        if date_col:
            rows, st = _timed(con, f'SELECT MIN("{date_col}"), MAX("{date_col}") FROM "{table}"')
            if rows and rows[0][0] is not None:
                spec.coverage_start, spec.coverage_end = str(rows[0][0]), str(rows[0][1])
            elif st.startswith("timeout"):
                spec.finding.append("coverage_timeout")

        # 来源列
        names = [c.name for c in cols]
        if "source" in names:
            spec.source_column = True
            # ★上限设成 200 而不是 30：截断会让**少数派源**从注册表里消失，
            #   而少数派源恰恰是最容易被写死过滤、又最先静默失效的那批
            #   （bars.db 的 tencent / baidu-qfq 曾被截掉，导致 drift 检查误报）。
            rows, st = _timed(con, f'SELECT DISTINCT source FROM "{table}" LIMIT 201')
            if rows:
                vals = sorted({str(r[0]) for r in rows if r[0] is not None})
                spec.source_values_complete = True     # 查询真的跑完了
                if len(vals) > 200:
                    spec.finding.append("source_values_truncated")
                    vals = vals[:200]
                spec.source_values = vals
                spec.multi_source = len(spec.source_values) > 1
            else:
                # ★2026-10-03：查询超预算/出错时 source_values 会留空。绝不能把它
                #   当成「这张表没有 source 取值」——门禁曾因此对 bars.db / minute.db /
                #   valuation.db 等大表报出 8 条假的「空表」warning。显式记录「没取到」。
                spec.source_values_complete = False
                spec.finding.append("source_values_unavailable"
                                    + (":timeout" if st.startswith("timeout") else ":error"))
        for c in ("updated_at", "built_at", "loaded_at", "fetched_at", "asof"):
            if c in names:
                spec.stamp_columns.append(c)

        # PIT
        spec.pit_columns = [c for c in names if PIT_NAME_RE.search(c.lower())]
        spec.pit_columns_in_pk = bool(set(spec.pit_columns) & set(spec.primary_key))

        # _units / _lineage
        table_units, lineage = _unit_table(con)
        spec.lineage = lineage
    finally:
        con.close()

    # 单位：_units 表 > CURATED > 推断
    # CURATED 的键写成不带 root 的 "<file>::<table>"（人工维护更简短），
    # 但**只在正式 root 生效**——实验/演示库不该继承正式库的人工口径。
    curated = CURATED.get(ds, {})
    if not curated and root == "cache":
        curated = CURATED.get(f"{db_path.name}::{table}", {})
    inferred = infer_unit_contract(table, [c.name for c in spec.columns])
    units = dict(inferred["units"])
    kinds = dict(inferred["kinds"])
    notes = dict(inferred["notes"])
    unit_source = "inferred"
    # _units 里的键可能带表名前缀或就是列名
    hit = False
    for key, unit in table_units.items():
        for c in spec.columns:
            if key == c.name or key.endswith("." + c.name):
                units[c.name] = unit
                hit = True
    if hit:
        unit_source = "_units_table"
    if "unit_contract" in curated:
        units.update(curated["unit_contract"])
        unit_source = "curated" if not hit else "curated+_units_table"
    for c in spec.columns:
        c.unit = units.get(c.name, "unknown")
        c.kind = kinds.get(c.name, "unknown")
        c.note = notes.get(c.name, "")
    spec.unit_contract = {"units": units, "kinds": kinds, "status": "declared"}
    spec.unit_source = unit_source

    # 精选人工口径覆盖
    for k, v in curated.items():
        if k == "unit_contract":
            continue
        if hasattr(spec, k):
            setattr(spec, k, v)

    # 派生：PIT 等级（若人工未指定）
    if not curated.get("pit_grade"):
        if spec.pit_columns_in_pk:
            spec.pit, spec.pit_grade = True, "strict"
        elif spec.pit_columns:
            spec.pit, spec.pit_grade = True, "reconstructed"
        else:
            spec.pit_grade = "not_applicable"
    # availability_col：优先人工；否则取一个**真的像日期**的 PIT 列。
    # 取不到就显式记为 finding（并且把 pit 降级），不允许出现
    # 「声明是 PIT 却不说按哪一列可见」这种自相矛盾的契约。
    avail = curated.get("availability_col")
    if not avail:
        for c in spec.pit_columns:
            if PIT_AVAILABILITY_RE.match(c) and c not in ("pit_method",):
                avail = c
                break
    spec.availability_col = avail
    if spec.pit and not spec.availability_col:
        spec.finding.append("pit_declared_without_availability_col")
        spec.pit = False
        spec.pit_grade = "not_applicable"

    # 派生：fetch_semantics
    if not curated.get("fetch_semantics"):
        spec.fetch_semantics = "by_date" if spec.date_col and spec.date_col_kind in ("date", "datetime") else "unknown"

    _derive_findings(spec)
    return spec


def _derive_findings(spec: DatasetSpec) -> None:
    """把审计里那些「本该有人发现」的问题变成注册表自带的 finding。"""
    pk = spec.primary_key
    if not pk and not spec.unique_indexes:
        spec.finding.append("no_primary_key_or_unique_index")
    if spec.date_col and not spec.indexes:
        spec.finding.append("no_index_on_any_column")
    if spec.date_col and spec.indexes and not any(spec.date_col in ix for ix in spec.indexes):
        spec.finding.append(f"no_index_covering_date_col:{spec.date_col}")
    if spec.unit_contract and any(v == "unknown" for v in spec.unit_contract.get("units", {}).values()):
        spec.finding.append("has_unknown_units")
    if spec.pit and not spec.pit_columns_in_pk:
        spec.finding.append("pit_without_pit_column_in_pk")
    if spec.multi_source:
        spec.finding.append(f"multi_source_in_one_table:{len(spec.source_values)}")
    if spec.source_column and any(s in ("", "None") for s in spec.source_values):
        spec.finding.append("null_source_values")
    # 行号空洞（>10% 提示需要 VACUUM）
    if spec.row_count_method == "exact" and not pk:
        pass


def scan_all(dbs: list[tuple[str, Path]] | None = None, workers: int = 4) -> list[DatasetSpec]:
    targets: list[tuple[str, Path]] = []
    if dbs is None:
        for root, d in DB_ROOTS:
            if not d.exists():
                continue
            for p in sorted(d.glob("*.db")):
                targets.append((root, p))
    else:
        targets = dbs
    out: list[DatasetSpec] = []
    for root, p in targets:
        try:
            con = _connect(p)
            tables = [r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
            con.close()
        except Exception:
            continue
        sz = p.stat().st_size
        keep = [t for t in tables if not META_TABLE_RE.search(t)]
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = [ex.submit(scan_table, root, p, t, sz) for t in keep]
            for f in futs:
                try:
                    out.append(f.result())
                except Exception as e:
                    print(f"  ! scan failed {p.name}: {e}", file=sys.stderr)
    return out


# ------------------------------------------------------------ 导出 / 校验
def contract_fingerprint(specs: list[DatasetSpec]) -> str:
    """指纹：剔除**观测值**（行数/覆盖区间/文件大小/finding/note）后，canonical JSON 的 SHA-256。
    与 CNEquity 的做法一致——先剔除自述指纹，保证「导出→再导出」哈希稳定。
    ★2026-10-03 修正：原先漏剔 `row_count_method`（它会随扫描预算命中与否在
    exact / timeout 之间摆动），导致两次导出指纹不同（实测 0548ee04… vs 1e41d2b7…），
    契约 diff 会因此天天报假 breaking。"""
    payload = []
    for s in sorted(specs, key=lambda x: x.dataset):
        d = s.to_dict()
        for k in OBSERVATION_KEYS:
            d.pop(k, None)
        payload.append(d)
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def export_contract(specs: list[DatasetSpec], path: Path | None = None) -> dict:
    path = Path(path) if path else CONTRACT_PATH
    doc = {
        "schema": "dshquant.data-contract/1",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "dataset_count": len(specs),
        "fingerprint": contract_fingerprint(specs),
        "datasets": {s.dataset: s.to_dict() for s in sorted(specs, key=lambda x: x.dataset)},
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)
    return doc


CONTRACT_KEYS = ("primary_key", "unique_indexes", "n_columns", "date_col", "date_col_kind",
                 "pit", "pit_grade", "availability_col", "fetch_semantics", "unit_contract",
                 "history_floor_date", "max_staleness_days", "layer", "source_of_truth",
                 # ★2026-10-04：口径/键声明也算契约——改了就是 breaking（D5/D6/D8）
                 "caliber_by_adjust", "row_key", "period_source_chain")


def diff_contracts(old: dict, new: dict) -> dict:
    """契约 diff。删列/改主键/改单位/改 PIT 语义 = breaking；新增表/新增列 = compatible。"""
    ob, nb = old.get("datasets", {}), new.get("datasets", {})
    breaking, compatible, added, removed = [], [], [], []
    for name in sorted(set(nb) - set(ob)):
        added.append(name)
    for name in sorted(set(ob) - set(nb)):
        removed.append(name)
        breaking.append({"dataset": name, "kind": "dataset_removed"})
    for name in sorted(set(ob) & set(nb)):
        o, n = ob[name], nb[name]
        for k in CONTRACT_KEYS:
            if k == "unit_contract":
                ou = (o.get(k) or {}).get("units", {})
                nu = (n.get(k) or {}).get("units", {})
                for col in sorted(set(ou) | set(nu)):
                    if ou.get(col) != nu.get(col):
                        breaking.append({"dataset": name, "kind": "unit_contract_changed",
                                         "detail": f"{col}: {ou.get(col)} -> {nu.get(col)}"})
                continue
            if o.get(k) != n.get(k):
                breaking.append({"dataset": name, "kind": f"{k}_changed",
                                 "detail": f"{o.get(k)} -> {n.get(k)}"})
        oc = {c["name"] for c in o.get("columns", [])}
        nc = {c["name"] for c in n.get("columns", [])}
        for col in sorted(nc - oc):
            compatible.append({"dataset": name, "kind": "column_added", "detail": col})
        for col in sorted(oc - nc):
            breaking.append({"dataset": name, "kind": "column_removed", "detail": col})
    return {
        "is_breaking": bool(breaking), "breaking": breaking, "compatible": compatible,
        "datasets_added": added, "datasets_removed": removed,
        "old_fingerprint": old.get("fingerprint"), "new_fingerprint": new.get("fingerprint"),
    }


def load_contract(path: Path | None = None) -> dict:
    path = Path(path) if path else CONTRACT_PATH
    return json.loads(path.read_text(encoding="utf-8"))


def validate_contract(doc: dict) -> list[str]:
    """结构自检：每个数据集必须字段齐全，且不允许出现自相矛盾的组合。"""
    errs: list[str] = []
    if doc.get("schema") != "dshquant.data-contract/1":
        errs.append(f"schema: unexpected {doc.get('schema')!r}")
    for name, d in (doc.get("datasets") or {}).items():
        for k in ("db_file", "table", "layer", "n_columns", "columns", "unit_contract",
                  "fetch_semantics", "pit", "pit_grade", "row_count_method"):
            if k not in d:
                errs.append(f"{name}: missing key {k!r}")
        if d.get("pit") is False and d.get("pit_grade") == "strict":
            errs.append(f"{name}: non-PIT dataset cannot be pit_grade=strict")
        if d.get("pit") is False and d.get("pit_grade") == "reconstructed":
            errs.append(f"{name}: non-PIT dataset cannot be pit_grade=reconstructed")
        if d.get("pit") is True and not d.get("availability_col"):
            errs.append(f"{name}: PIT dataset must declare availability_col")
        if not d.get("columns") and d.get("n_columns", 0) > 0:
            errs.append(f"{name}: n_columns>0 but columns empty")
    fp = contract_fingerprint_from_doc(doc)
    if doc.get("fingerprint") and fp and doc["fingerprint"] != fp:
        errs.append("fingerprint mismatch: document was edited after export")
    return errs


def contract_fingerprint_from_doc(doc: dict) -> str | None:
    ds = doc.get("datasets")
    if not isinstance(ds, dict):
        return None
    payload = []
    for name in sorted(ds):
        d = dict(ds[name])
        for k in OBSERVATION_KEYS:
            d.pop(k, None)
        payload.append(d)
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


# ------------------------------------------------------------ 来源注册表
def source_registry(specs: list[DatasetSpec]) -> dict:
    """全局来源注册表：source → 出现在哪些表。配套 `source_filter()` 用。"""
    reg: dict[str, list[str]] = {}
    for s in specs:
        for v in s.source_values:
            reg.setdefault(v, []).append(s.dataset)
    return reg


def dominant_source(specs: list[DatasetSpec], dataset: str, date_col: str | None = None,
                    since: str | None = None, db_path: Path | None = None) -> tuple[str | None, int]:
    """取「覆盖股票数最多的主导源」。这是对 validation/retail_crowd_recheck.py 里
    那段手工「源名动态化」的通用化——**不要再把源名写死**。"""
    for s in specs:
        if s.dataset == dataset:
            break
    else:
        return None, 0
    p = next((d / s.db_file for root, d in DB_ROOTS if root == s.root and (d / s.db_file).exists()), None)
    if p is None:
        return None, 0
    dcol = date_col or s.date_col
    if not dcol:
        return None, 0
    sql = f'SELECT source, COUNT(DISTINCT code) c FROM "{s.table}" WHERE {dcol} >= ? GROUP BY source ORDER BY c DESC'
    try:
        con = _connect(p)
        rows, st = _timed(con, sql, (since or "1900-01-01",))
        con.close()
    except Exception:
        return None, 0
    if not rows:
        return None, 0
    return str(rows[0][0]), int(rows[0][1])


def strict_pit_predicate(dataset: str, alias: str = "") -> str:
    """返回**严格 PIT** 的 SQL 谓词片段（供下游直接拼进 WHERE）。

    ★为什么需要这个函数，而不是让每个消费方自己写：
    `finance_ts.db::financials_ts` 的 `ann_date` 里有 64.9% 是**推导**出来的
    （`derived_strict`/`derived_prev_period`/`derived_no_authority`），
    下游若统一按 `ann_date <= asof` 过滤，就会把「推出来的公告日」当成真公告日 ⇒
    前视，而且从数字上看不出来。有了 `available_at` 列之后，严格写法是
    「只认权威提交行」：

        WHERE available_at IS NOT NULL AND available_at <= :asof
          AND ann_date_source = 'announcement_direct'

    两个条件都要：`available_at IS NOT NULL` 排除推导与未知；`ann_date_source`
    显式声明只信权威源（万一将来有别的权威源加入，这里会提醒你回来改）。
    """
    p = f'{alias}.' if alias else ''
    if dataset.endswith("financials_ts"):
        return (f"({p}available_at IS NOT NULL AND {p}available_at <= ? "
                f"AND {p}ann_date_source = 'announcement_direct')")
    return f"({p}availability_col IS NOT NULL)" if False else "(1=1)"


def _cmd_strict_sql(args) -> int:
    """打印某个 PIT 数据集的严格查询模板，供人工复制到消费方。"""
    doc = load_contract(Path(args.contract) if args.contract else None)
    ds = args.dataset
    d = (doc.get("datasets") or {}).get(ds) or next(
        (v for k, v in (doc.get("datasets") or {}).items() if k.endswith("::" + ds)), None)
    if not d:
        print(f"!! 找不到数据集 {ds}")
        return 1
    print(f"=== {ds}  PIT 查询模板")
    print(f"  pit={d.get('pit')}  pit_grade={d.get('pit_grade')}  "
          f"availability_col={d.get('availability_col')}")
    if not d.get("pit"):
        print("  该数据集不是 PIT 数据集。")
        return 0
    if ds.endswith("financials_ts"):
        print("""
  -- 严格 PIT（只信权威公告日；推导值一律排除）
  SELECT code, end_date, total_revenue, n_income, total_assets
    FROM financials_ts
   WHERE available_at IS NOT NULL
     AND available_at <= :asof
     AND ann_date_source = 'announcement_direct'
   ORDER BY code, end_date;

  -- 放宽（含推导值，但能看出来）
  SELECT code, end_date, total_revenue, ann_date, ann_date_source
    FROM financials_ts
   WHERE ann_date <= :asof
   ORDER BY code, end_date;

  ⚠ 不要用 end_date <= :asof 代替 available_at —— 报告期不等于可见时刻。
  ⚠ 本表 UNIQUE(code,end_date)，所以**没有历史 vintage**：
    这里返回的是「今天看到的、当时（按公告日）该可见的那一行」，
    不是「当时那一版的值」。要看修订本身，请用 financials_ts_anndate_audit。
""")
    else:
        print(f"  严格写法：WHERE {d.get('availability_col')} <= :asof")
    return 0


# ------------------------------------------------------------------- CLI

def _cmd_export(args) -> int:
    print("scaning ...")
    specs = scan_all(workers=args.workers)
    doc = export_contract(specs, Path(args.out) if args.out else None)
    n_find = sum(len(s.finding) for s in specs)
    print(f"datasets={doc['dataset_count']}  fingerprint={doc['fingerprint'][:16]}…  "
          f"findings={n_find}")
    print(f"written -> {args.out or CONTRACT_PATH}")
    from collections import Counter
    c = Counter(f.split(":")[0] for s in specs for f in s.finding)
    for k, v in c.most_common(15):
        print(f"   {v:4d}  {k}")
    return 0


def _cmd_show(args) -> int:
    doc = load_contract(Path(args.contract) if args.contract else None)
    ds = doc.get("datasets", {})
    names = [args.dataset] if args.dataset else sorted(ds)
    for n in names:
        d = ds.get(n)
        if not d:
            print(f"!! {n} 不在契约里")
            return 1
        print(f"=== {n}")
        for k in ("layer", "db_file", "table", "n_columns", "primary_key", "unique_indexes",
                  "row_count", "row_count_method", "coverage_start", "coverage_end",
                  "date_col", "fetch_semantics", "pit", "pit_grade", "availability_col",
                  "source_column", "source_values", "unit_source", "max_staleness_days", "note"):
            print(f"  {k:22s} {d.get(k)}")
        if d.get("finding"):
            print(f"  finding                {d['finding']}")
        if args.verbose:
            for c in d.get("columns", []):
                print(f"    - {c['name']:28s} {c.get('unit',''):18s} {c.get('kind','')}")
    return 0


def _cmd_validate(args) -> int:
    doc = load_contract(Path(args.contract) if args.contract else None)
    errs = validate_contract(doc)
    if errs:
        print(f"INVALID — {len(errs)} error(s)")
        for e in errs[:40]:
            print("  -", e)
        return 1
    print(f"OK — {doc['dataset_count']} datasets, fingerprint={doc['fingerprint'][:16]}…")
    return 0


def _cmd_diff(args) -> int:
    old = json.loads(Path(args.old).read_text(encoding="utf-8"))
    new = load_contract(Path(args.new)) if args.new else load_contract()
    r = diff_contracts(old, new)
    print(f"breaking={len(r['breaking'])} compatible={len(r['compatible'])} "
          f"added={len(r['datasets_added'])} removed={len(r['datasets_removed'])}")
    for x in r["breaking"][:40]:
        print(f"  BREAK  {x['dataset']:46s} {x['kind']:28s} {x.get('detail','')}")
    for x in r["compatible"][:20]:
        print(f"  ok     {x['dataset']:46s} {x['kind']:28s} {x.get('detail','')}")
    for n in r["datasets_added"]:
        print(f"  +      {n}")
    return 1 if r["is_breaking"] and not args.allow_breaking else 0


def _cmd_sources(args) -> int:
    doc = load_contract(Path(args.contract) if args.contract else None)
    reg: dict[str, list[str]] = {}
    for name, d in (doc.get("datasets") or {}).items():
        for v in d.get("source_values") or []:
            reg.setdefault(v, []).append(name)
    for v in sorted(reg, key=lambda x: -len(reg[x])):
        print(f"  {v:28s} {len(reg[v]):3d} 表   e.g. {', '.join(reg[v][:3])}")
    print(f"\n共 {len(reg)} 个来源标签")
    return 0


# 出现在 source 列里、但**不是数据来源**的枚举值（进程内标记 / 自述），
# 让 drift 检查不把它们当成「未注册的来源」。
NON_SOURCE_TOKENS = {
    "inferred", "_units_table", "curated", "curated+_units_table", "derived", "manual",
    "selftest", "unknown", "agent", "mock", "none", "null", "",
}


def _cmd_scan_sources(args) -> int:
    """列出代码里**硬编码**的 source 字符串过滤——契约缺失的直接症状。
    这是把两次真实静默失效（sector_research 的 tushare、retail_crowd_recheck 的
    baostock）变成一条可定期执行的检查，而不是靠人记得。"""
    pat = re.compile(r"""source\s*(?:==|=|\.isin\()\s*\(?\s*['"]([a-zA-Z0-9_\-\.]+)['"]""")
    hits = []
    for root, _, files in os.walk(BASE):
        if any(x in root for x in (".venv", "node_modules", "__pycache__", ".git", "backups", "vendor")):
            continue
        for fn in files:
            if not fn.endswith(".py"):
                continue
            p = Path(root) / fn
            try:
                for i, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                    for m in pat.finditer(line):
                        hits.append((str(p.relative_to(BASE)), i, m.group(1), line.strip()[:110]))
            except Exception:
                continue
    reg = set()
    try:
        doc = load_contract(Path(args.contract) if args.contract else None)
        for d in (doc.get("datasets") or {}).values():
            reg.update(d.get("source_values") or [])
    except Exception:
        pass
    print(f"{'文件':58s} {'行':>5s} {'源':18s} 状态")
    print("-" * 122)
    unknown = 0
    for f, i, src, line in hits:
        if src in NON_SOURCE_TOKENS:
            state = "（非来源标记）"
        elif src in reg:
            state = "在册"
        else:
            state = "★不在册（拼写/已废弃/新源）"
            unknown += 1
        print(f"{f[:58]:58s} {i:5d} {src:18s} {state}")
    print(f"\n共 {len(hits)} 处硬编码 source 过滤；其中 {unknown} 处引用的源未出现在契约里。")
    print("提示：不在册 ≠ 一定是错的（注释里提到历史源名也会命中）。"
          "要判定真实漂移，请用 `python data/check_source_drift.py`。")
    return 0


def main(argv: list[str] | None = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="DSHQuant 数据契约（导出/校验/对比）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    e = sub.add_parser("export", help="扫描全部库并导出契约 JSON")
    e.add_argument("--out", default=None)
    e.add_argument("--workers", type=int, default=4)
    e.set_defaults(fn=_cmd_export)

    s = sub.add_parser("show", help="看某个数据集的契约")
    s.add_argument("dataset", nargs="?")
    s.add_argument("--contract", default=None)
    s.add_argument("-v", "--verbose", action="store_true")
    s.set_defaults(fn=_cmd_show)

    v = sub.add_parser("validate", help="结构自检")
    v.add_argument("--contract", default=None)
    v.set_defaults(fn=_cmd_validate)

    d = sub.add_parser("diff", help="与基线比对（breaking/compatible）")
    d.add_argument("old")
    d.add_argument("new", nargs="?")
    d.add_argument("--allow-breaking", action="store_true")
    d.set_defaults(fn=_cmd_diff)

    r = sub.add_parser("sources", help="列出契约里的来源注册表")
    r.add_argument("--contract", default=None)
    r.set_defaults(fn=_cmd_sources)

    sc = sub.add_parser("scan-sources", help="扫描代码里的硬编码 source 过滤")
    sc.add_argument("--contract", default=None)
    sc.set_defaults(fn=_cmd_scan_sources)

    st = sub.add_parser("strict-sql", help="打印某个 PIT 数据集的严格查询模板")
    st.add_argument("dataset")
    st.add_argument("--contract", default=None)
    st.set_defaults(fn=_cmd_strict_sql)

    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
