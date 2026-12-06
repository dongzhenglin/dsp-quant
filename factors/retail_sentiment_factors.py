# -*- coding: utf-8 -*-
r"""factors/retail_sentiment_factors.py — **散户情绪因子族**（AI 拆假设 → 可计算代理）★2026-10-06

## 回答的问题
把「散户情绪是横截面收益的反向预测变量」这条母命题**拆成四条互不等价的机制通道**，
每条通道落到本机**已有数据**能算的可计算代理上，供九步入池验证链裁决。

## 假设拆解（母命题 → 机制 → 观测量 → 因子）
| 机制 | 经济含义 | 观测量（数据表） | 因子 |
|---|---|---|---|
| **M1 筹码集中** | 股东户数下降 = 筹码由散户转向大户/机构，供给收缩 | 股东户数环比（finance_ext.holder_num，PIT=m_anntime/ann_date） | rs_holder_chg_q / rs_holder_chg_yoy / rs_holder_persist / rs_holder_accel |
| **M2 散户账户规模** | 户均持股数越低 = 账户越小 = 散户化程度越高 | gdhs.avg_hold_num（PIT=ann_date） | rs_acct_hold_num（对流通市值中性化） |
| **M3 派发/接盘背离** | 户数增**且**股价涨 = 散户高位接盘；户数降**且**跌 = 主力低位吸筹 | 户数变化 × 20 日价格动量的**二次交互** | rs_distribute_div |
| **M3' 机构进退** | 持有该股的机构**家数**减少 = 机构撤离、筹码交给散户 | holder_num.institution_count 环比 | rs_insti_count_chg |
| **M4 龙虎榜散户席位** | 东方财富「拉萨系」营业部 = 线上散户下单通道；其净买入=散户追高 | lhb_dept_daily 席位买卖额（2018-01-02 起） | rs_seat_retail_net20 / rs_seat_retail_share20（对照 rs_seat_insti_net20） |
| **M5 中小单资金流**（R3） | 中小单净额 = −主力净额（成交对手盘恒等式）；散户净买入/追涨/接盘 | moneyflow_board.mf_stock_daily（2015-01-05 起，逐日全 A） | rs_mf_retail20 / _revneutral / _upbuy20 / _chase_beta60 / _catch20 |
| **M6 两融杠杆**（R3） | 融资净买入/成交额、融资余额/成交额、融券卖出/融资买入 | rzrq_stock.margin_stock（2010-03-31 起） | rs_mgn_net20 / _bal20 / _short20 |

## 三条口径纪律（与 factors/factory/extras.py 逐字一致，勿改）
1. **不做截面 rank**（rank 由验证链显式做）；**不凭空填 0** —— 唯一例外是 M4 的
   「事件型域：未上榜 = 该席位当日无成交 ⇒ 0」，且必须在报告里写明该域覆盖区间。
2. **不进未来函数**：季度类（M1/M2/M3）一律按**公告日 PIT** 对齐后 ffill；
   日频披露类（M4 龙虎榜 / M5 资金流 / M6 两融，均为盘后公布）**保守右移 1 个交易日**；
   规模中性化用 hist_mv **上一月**的值。
3. **缺失不伪造**：上游没给的（如 20260930 期次未披露完）保留 NaN。

## 数据边界（必须与结论一起读）
* `finance_ext.db::holder_num` **2016-03-31 起**（5,559 只 / 197,017 行）；
  PIT 真列 = `COALESCE(m_anntime, ann_date, declareDate)` —— 单用任一列都会丢行（见数据边界第 32 条）。
* `gdhs_full.db::gdhs` **2013-03-31 起**（206,940 行）；`ann_date` 零缺失、99.95% 晚于报告期末
  （滞后中位数 ≈ 29 天）。**同一 (code, period) 只保留最新公告日那一行**。
* `lhb_full.db::lhb_dept_daily` **2018-01-02 起**；★该表把「机构专用」「沪/深股通专用」
  与**上交所"投资者分类"汇总行**（自然人/中小投资者/机构/深股通投资者）混在 `dept_name` 里 ——
  后者 **2020-08-27 起仅 595 只 / 1,678 行**，**稀疏到不能做横截面**，故按
  `config/retail_sentiment.yaml::seats.exclude_patterns` 全部剔除。
* M4 是**事件域**（只有登上龙虎榜的股票才有行，全历史仅 6,323 只）⇒ 未上榜写 0 会使截面大量并列，
  验证链的 `tie_ratio` 退化诊断会如实报出 —— **该诊断结果本身是结论的一部分**。

## 用法
    from factors.retail_sentiment_factors import FACTORS, load_signals, compute_many
    sig = load_signals()
    facs = compute_many(panel, sig, list(FACTORS))
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.ro_connect import connect_ro                          # noqa: E402

__all__ = ["FACTORS", "CFG", "SOURCE", "load_config", "load_signals", "compute", "compute_many"]

SOURCE = ("散户情绪七通道：finance_ext.holder_num（股东户数+机构维度，2016-03-31 起）"
          " / gdhs_full.gdhs（户均口径，2013-03-31 起）"
          " / lhb_full.lhb_dept_daily（席位级，2018-01-02 起）"
          " / moneyflow_board.mf_stock_daily（中小单净额=-主力净额，2015-01-05 起）"
          " / rzrq_stock.margin_stock（两融杠杆，2010-03-31 起）"
          " / announcement.announcement_index（公告关注度，2012-2026，PIT=available_at）")

CFG_PATH = BASE / "config" / "retail_sentiment.yaml"

#: 出厂默认（配置文件缺失时的兜底；**与 config/retail_sentiment.yaml 等价**，不静默换口径）
DEFAULTS = {
    "sources": {
        "holder_num": {"db": "data/cache/finance_ext.db", "table": "holder_num",
                       "code_col": "code", "period_col": "period",
                       "pit_expr": ("COALESCE(NULLIF(m_anntime,''), "
                                    "NULLIF(replace(ann_date,'-',''),''), "
                                    "NULLIF(CAST(declareDate AS VARCHAR),''))")},
        "gdhs": {"db": "data/cache/gdhs_full.db", "table": "gdhs",
                 "code_col": "code", "period_col": "period", "pit_expr": "ann_date"},
        "lhb_dept": {"db": "data/cache/lhb_full.db", "table": "lhb_dept_daily",
                     "code_col": "secucode", "date_col": "trade_date"},
        "mv": {"db": "data/cache/hist_mv.db", "table": "hist_mv",
               "code_col": "code", "date_col": "month"},
        # ★M5（2026-11-28 R3 新增）：新浪资金流「主力净额」逐日全 A（2015-01-05 起）。
        #   本表**没有** small_net/mid_net 列 ⇒ 中小单净额用**恒等式** −main_net 反推（口径见因子说明）。
        "mf": {"db": "data/cache/moneyflow_board.db", "table": "mf_stock_daily",
               "code_col": "code", "date_col": "date"},
        # ★M6（2026-11-28 R3 新增）：两融逐票明细（2010-03-31 起；★同 (code,date) 存在**完全重复行**，
        #   必须去重后再求和，否则融资净买入/余额被放大 —— 实测 300001 在 2026-11-26 有两行完全相同）。
        "margin": {"db": "data/cache/rzrq_stock.db", "table": "margin_stock",
                   "code_col": "code", "date_col": "date"},
        # ★M12（2026-11-29 G2 新增）：公告索引（6,938,446 行 / 2012-2026 / available_at 为 PIT 时间戳）。
        #   公告数 = 信息关注度代理；未公告 ≠ 缺失，事件域语义下按 0 计（但只在**已上市**日填 0）。
        "announcement": {"db": "data/cache/announcement.db", "table": "announcement_index",
                         "code_col": "code", "avail_col": "available_at"},
    },
    # ★席位名单**不在这里兜底**：权威来源 = config/factor_factory.yaml::extras.seat_rules
    #   （本模块 _seat_masks() 直接调工厂的 seat_rules()；此处显式非空才覆盖）。
    #   留空 = 用工厂规则，避免"两份名单"这种必然漂移的第二事实源。
    "seats": {"retail_patterns": [], "retail_alias_patterns": [], "insti_patterns": []},
    "factors": {},
}


def load_config(path=None):
    """读动态配置；缺文件/缺键 → 深合并 DEFAULTS（不崩、不静默换口径）。返回 (cfg, 来源说明)。"""
    p = Path(path) if path else CFG_PATH
    cfg = {k: (dict(v) if isinstance(v, dict) else v) for k, v in DEFAULTS.items()}
    if not p.exists():
        return cfg, "（配置缺失，用代码内 DEFAULTS；期望路径 %s）" % p
    raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    for k, v in raw.items():
        if isinstance(v, dict) and isinstance(cfg.get(k), dict):
            cfg[k].update(v)
        else:
            cfg[k] = v
    return cfg, str(p)


CFG, CFG_SRC = load_config()

#: 因子注册表（**方向仅为阅读提示，最终方向由验证链按实测 ICIR 符号回填**）
FACTORS = {
    "rs_holder_chg_q": {
        "cn": "股东户数环比（单期集中度）", "family": "散户情绪", "kind": "cross_sectional",
        "mechanism": "M1", "direction": 1,
        "expect": "正向：户数下降=筹码集中=主力吸筹",
        "logic": "取负的最新一期股东户数环比 log(hn_t/hn_{t-1})（按公告日 PIT）。"
                 "★与池内 gdhs_chg_pct_q **同义但异源**（本因子走 finance_ext.holder_num，"
                 "池内走 gdhs）⇒ 本轮做**双源对拍**：两者 ICIR 若显著不同，说明口径有分歧，须查。",
        "tables": ["finance_ext.db::holder_num", "gdhs_full.db::gdhs"],
    },
    "rs_holder_chg_yoy": {
        "cn": "股东户数同比（四期集中度）", "family": "散户情绪", "kind": "cross_sectional",
        "mechanism": "M1", "direction": 1,
        "expect": "正向：四个季度累计户数下降=长周期收集",
        "logic": "取负的 log(hn_t/hn_{t-4})（按公告日 PIT）。比单期更抗噪，代价是更慢、"
                 "且与单期版本高度相关（去重闸门会如实报出）。",
        "tables": ["finance_ext.db::holder_num"],
    },
    "rs_holder_persist": {
        "cn": "户数连续下降期数", "family": "散户情绪", "kind": "cross_sectional",
        "mechanism": "M1", "direction": 1,
        "expect": "正向：连续下降期数越多=收集越确定",
        "logic": "最近 4 期内**连续同向下降**的期数 / 4（0..1）。把「偶发一期」与「持续收集」分开；"
                 "是**计数量**而非幅度量 ⇒ 与幅度类因子不同构。",
        "tables": ["finance_ext.db::holder_num"],
    },
    "rs_holder_accel": {
        "cn": "户数下降加速度", "family": "散户情绪", "kind": "cross_sectional",
        "mechanism": "M1", "direction": 1,
        "expect": "正向：下降在加速=收集在加速",
        "logic": "r1_t − r1_{t-1}，其中 r1 = −log(hn_t/hn_{t-1})（取负使正向=下降）。"
                 "二阶量：**变化的变化**，与一阶幅度类因子的截面排序不同。",
        "tables": ["finance_ext.db::holder_num"],
    },
    "rs_acct_hold_num": {
        "cn": "户均持股数（规模中性化·散户账户规模）", "family": "散户情绪", "kind": "cross_sectional",
        "mechanism": "M2", "direction": -1,
        "expect": "负向：户均持股数越低=账户越小=散户化越高=越看空",
        "logic": "取负的 log(avg_hold_num) 对 log(流通市值) 的**横截面 rank 残差**（逐日 OLS）。"
                 "★必须中性化：户均持股数天然与规模相关，不中性化测到的是规模溢价不是散户情绪。"
                 "规模用 hist_mv **上一月**值（保守 PIT）。",
        "tables": ["gdhs_full.db::gdhs", "hist_mv.db::hist_mv"],
    },
    "rs_distribute_div": {
        "cn": "散户派发/主力吸筹交互项", "family": "散户情绪", "kind": "cross_sectional",
        "mechanism": "M3", "direction": 1,
        "expect": "正向：户数降且跌（吸筹）为正；户数增且涨（派发）为负",
        "logic": "u_chg = 2·rank(−Δ户数)−1（>0 = 户数下降）、u_ret = 2·rank(−20日收益)−1（>0 = 下跌）；"
                 "A = max(u_chg,0)·max(u_ret,0)（低位吸筹强度）、B = max(−u_chg,0)·max(−u_ret,0)（高位派发强度）；"
                 "factor = A − B ∈ [−1,1]。★这是**二次交互**（不是两个因子的线性组合）⇒ 与 M1 单期因子不同构。",
        "tables": ["finance_ext.db::holder_num"],
    },
    "rs_insti_count_chg": {
        "cn": "机构家数环比", "family": "散户情绪", "kind": "cross_sectional",
        "mechanism": "M3b", "direction": 1,
        "expect": "正向：持有机构家数增加=机构在进场（筹码从散户转出）",
        "logic": "log((机构家数_t+1)/(机构家数_{t-1}+1))，加 1 平滑以容纳 0 家数（不造 log 0）。"
                 "与 M1 的「户数」是**两个不同的计数对象**（散户人数 vs 机构家数）。",
        "tables": ["finance_ext.db::holder_num"],
    },
    "rs_headcount_composite": {
        "cn": "户数集中四式合成分", "family": "散户情绪", "kind": "cross_sectional",
        "mechanism": "M1-合成分", "direction": 1,
        "expect": "正向：四个「户数下降」信号同时成立时更可信",
        "logic": "round-2 迭代项（九步链 P10 人机迭代）：把 M1 的四个**同一机制、不同表达**的"
                 "横截面 rank 取等权均值 —— rs_holder_chg_q / _yoy / _persist / _accel。"
                 "动机：四者单跑 |ICIR| 为 0.237/0.247/0.279/0.099（round-1 实测），"
                 "**都差一口气**，而它们测的是同一机制的不同侧面 ⇒ 等权集成可降噪。"
                 "★不是事后择优：不加权、不挑选、不重排方向（方向仍由实测 ICIR 回填）。",
        "tables": ["finance_ext.db::holder_num"],
    },
    "rs_seat_retail_net20": {
        "cn": "散户席位净买入强度(20日)", "family": "散户情绪", "kind": "cross_sectional",
        "mechanism": "M4", "direction": -1,
        "expect": "负向：散户席位净买入越多=散户在追高=越看空",
        "logic": "近 20 交易日「东财拉萨系营业部」(买−卖) ÷ 同期个股成交额；未上榜=0（事件域语义）。"
                 "★席位关键词单一事实源 = config/factor_factory.yaml::extras.seat_rules（不在此另抄一份）。",
        "tables": ["lhb_full.db::lhb_dept_daily"],
    },
    "rs_seat_retail_share20": {
        "cn": "散户席位参与度(20日)", "family": "散户情绪", "kind": "cross_sectional",
        "mechanism": "M4", "direction": -1,
        "expect": "负向/未定：散户席位成交额占比高=散户主导定价",
        "logic": "近 20 交易日「拉萨系」(买+卖) ÷ 同期个股成交额 —— **不依赖买卖方向**，"
                 "测的是「散户参与度」而非「散户方向」，与 net 版是不同问题。",
        "tables": ["lhb_full.db::lhb_dept_daily"],
    },
    "rs_seat_insti_net20": {
        "cn": "机构专用席位净买入强度(20日)", "family": "散户情绪", "kind": "cross_sectional",
        "mechanism": "M4-c", "direction": 1,
        "expect": "正向：机构专用席位净买入=机构进场（散户情绪的**对照臂**）",
        "logic": "近 20 交易日「机构专用」(买−卖) ÷ 同期成交额。★对照臂的作用："
                 "若散户净买入为负向而机构净买入非正向 ⇒「席位方向」本身无信息，结论要如实降级。",
        "tables": ["lhb_full.db::lhb_dept_daily"],
    },
    # ── M5 中小单资金流（2026-11-28 R3 新增）─────────────────────────────
    "rs_mf_retail20": {
        "cn": "中小单净流入强度(20日)", "family": "散户情绪", "kind": "cross_sectional",
        "mechanism": "M5", "direction": -1,
        "expect": "负向：中小单（散户代理）净买入越多=散户在接盘/追买=越看空",
        "logic": "★口径：`mf_stock_daily` 只给 main_net（大单+特大单）与 amount ⇒ "
                 "**中小单净额 = −main_net**（成交对手盘恒等式；不是源直供的 small_net 列）。"
                 "因子 = 近 20 日平均 (−main_net ÷ amount)；盘后披露 ⇒ 整条信号 **shift(1)**。"
                 "★与反转高度同向（实测小盘池 vs reversal20 相关 0.508）⇒ 去重闸门大概率判同构。",
        "tables": ["moneyflow_board.db::mf_stock_daily"],
    },
    "rs_mf_retail_revneutral": {
        "cn": "中小单净流入（剔除反转后）", "family": "散户情绪", "kind": "cross_sectional",
        "mechanism": "M5-n", "direction": -1,
        "expect": "负向：扣掉「买跌」反转成分之后，散户仍在净买入 ⇒ 纯情绪追买",
        "logic": "rs_mf_retail20 对 **−20 日收益（reversal20）** 做逐日横截面 rank-rank 回归取残差；"
                 "★两侧都只用到 t−1 的信息（资金流与反转控制项**同时 shift(1)**，避免把当日收盘混进因子）。"
                 "动机：原始版与 reversal20 相关 0.508（过闸 0.5 红线），残差版 ICIR 实测 0.320（小盘池）"
                 "⇒ 用**中性化**把「买跌」与「追买」分开，看残差里还有没有信息。",
        "tables": ["moneyflow_board.db::mf_stock_daily"],
    },
    "rs_mf_upbuy20": {
        "cn": "散户追涨−杀跌不对称(20日)", "family": "散户情绪", "kind": "cross_sectional",
        "mechanism": "M5-u", "direction": -1,
        "expect": "负向：涨日净买入多于跌日 = 追涨型散户主导 ⇒ 后续弱",
        "logic": "20 日内「上涨日的中小单净流入均值」−「下跌日的中小单净流入均值」。"
                 "★不是水平量而是**条件不对称**：同样总净流入，追涨型与抄底型的截面排序完全不同。",
        "tables": ["moneyflow_board.db::mf_stock_daily"],
    },
    "rs_mf_chase_beta60": {
        "cn": "散户资金-收益同向性(60日)", "family": "散户情绪", "kind": "cross_sectional",
        "mechanism": "M5-b", "direction": -1,
        "expect": "负向：散户净买入与当日涨跌同向（追涨系数高）⇒ 后续弱",
        "logic": "60 日滚动 corr(当日中小单净流入率, 当日涨跌幅)。"
                 "★这是**相关系数**而非累计量：把「散户资金跟着价格走」的强度单独测出来，"
                 "与 M5 的水平量因子不同构（实测与 6 锚点最大相关 0.323）。",
        "tables": ["moneyflow_board.db::mf_stock_daily"],
    },
    "rs_mf_catch20": {
        "cn": "散户接盘占比(20日)", "family": "散户情绪", "kind": "cross_sectional",
        "mechanism": "M5-c", "direction": 1,
        "expect": "未定：主力净卖出日散户净买入占其总买入的比例（接盘筹码）",
        "logic": "20 日内：分子 = 仅取「main_net<0」日的中小单净流入正部之和；"
                 "分母 = 同期成交额之和。★首版用「占散户全部正流入之比」实测**恒等于 1**"
                 "（主力净卖出是常态）⇒ 已改为**除以成交额**的强度口径。"
                 "越高=越是在主力出货时接盘。",
        "tables": ["moneyflow_board.db::mf_stock_daily"],
    },
    # ── M6 两融杠杆（2026-11-28 R3 新增）────────────────────────────────
    "rs_mgn_net20": {
        "cn": "融资净买入强度(20日)", "family": "散户情绪", "kind": "cross_sectional",
        "mechanism": "M6", "direction": -1,
        "expect": "负向：融资净买入占成交额越高=杠杆散户在加仓=后续弱",
        "logic": "近 20 日 Σ融资净买入 ÷ Σ成交额（两融逐票明细，**先去重**）。"
                 "★与 R1 已测的 `mgn_rz_chg5`（5 日余额变化）不是一回事：本因子是**20 日流量/成交额**，"
                 "量纲已归一、不受个股融资余额基数影响。盘后披露 ⇒ shift(1)。"
                 "预检：小盘池 ICIR −0.466 / 大盘池 −0.412，且与 6 锚点 max 相关仅 0.232。",
        "tables": ["rzrq_stock.db::margin_stock", "moneyflow_board.db::mf_stock_daily"],
    },
    "rs_mgn_bal20": {
        "cn": "融资余额/成交额(20日)", "family": "散户情绪", "kind": "cross_sectional",
        "mechanism": "M6-s", "direction": -1,
        "expect": "负向：杠杆存量相对成交额越高=筹码杠杆化=脆弱",
        "logic": "近 20 日平均融资余额 ÷ 近 20 日平均成交额。★预检就与 lowvol20/turn_low20 "
                 "高度同向（0.621 / 0.523）⇒ 大概率被去重闸门判为「低波/低换手家族的变体」，"
                 "本轮**保留为对照**，用它证明闸门在工作。",
        "tables": ["rzrq_stock.db::margin_stock", "moneyflow_board.db::mf_stock_daily"],
    },
    "rs_mgn_short20": {
        "cn": "融券卖出/融资买入(20日)", "family": "散户情绪", "kind": "cross_sectional",
        "mechanism": "M6-q", "direction": 1,
        "expect": "未定：融券相对融资越活跃=空头/对冲力量越强（A 股融券多为机构对冲）",
        "logic": "近 20 日 Σ融券卖出额 ÷ Σ融资买入额。★不是「散户看空」，是**多空杠杆比**："
                 "融资端是散户/游资杠杆，融券端在 A 股主要是机构对冲盘 ⇒ 该比值上升可能反而是"
                 "「机构开始对冲」的信号（预检 ICIR +0.228 小盘 / +0.242 大盘，方向为正）。",
        "tables": ["rzrq_stock.db::margin_stock"],
    },
    # ── M12 公告关注度（2026-11-29 G2 新增）──────────────────────────────
    "rs_ann_cnt20": {
        "cn": "公告关注度(20日公告数)", "family": "散户情绪", "kind": "cross_sectional",
        "mechanism": "M12", "direction": -1,
        "expect": "负向：20 日公告数越多=信息冲击/关注度越高 ⇒ 过度反应后走弱",
        "logic": "近 20 日公告条数（`announcement_index`，PIT=available_at，盘后披露 ⇒ shift(1)）。"
                 "★事件域语义：未公告按 0 计，但**只在已上市日填 0**（用收盘价非空做掩码，避免上市前假 0）。"
                 "预检：小盘池 ICIR **−0.300 / 非重叠 −0.310**、与 6 锚点最大相关仅 **0.102**、并列 0.00。"
                 "★注意：它是「关注度/信息流」代理，不是情绪方向本身（正/负面事件占比另有因子）。",
        "tables": ["announcement.db::announcement_index"],
    },
}

_MEM = {}


# ---------------------------------------------------------------- 工具
def _num(s):
    return pd.to_numeric(s, errors="coerce")


def _codes6(codes):
    """面板代码（000001.SZ）→ 裸 6 位（跨库 join 前必须归一，AGENTS.md 数据边界第 4 条）。"""
    return [str(c).split(".")[0].zfill(6) for c in codes]


def _db(rel):
    return BASE / rel


def _blank(cal, codes):
    return pd.DataFrame(np.nan, index=list(cal), columns=list(codes), dtype=float)


def _pit_ffill(rows, cal, codes):
    """[(avail_YYYY-MM-DD, code6, value)] → 按**公告日**对齐到交易日并 ffill（PIT）。

    索引取「交易日 ∪ 公告日」的并集再 ffill，最后裁回交易日 —— 公告日落在周末/节假日时，
    其值自**下一个交易日**起可见（不前漏、不后漏）。实现与 factors/factory/extras.py::_pit_ffill 同式。
    """
    out = _blank(cal, codes)
    if rows is None or len(rows) == 0:
        return out
    df = pd.DataFrame(list(rows), columns=["av", "code", "value"])
    df["value"] = _num(df["value"])
    df["av"] = df["av"].astype(str).str.slice(0, 10)
    df["code"] = df["code"].astype(str).str.zfill(6)
    df = df[df["av"].str.len() == 10]
    df = df.dropna(subset=["value"])
    if df.empty:
        return out
    df = df.sort_values(["code", "av"]).drop_duplicates(["av", "code"], keep="last")
    piv = df.pivot_table(index="av", columns="code", values="value", aggfunc="last")
    piv = piv.reindex(columns=_codes6(codes))
    idx = sorted(set(map(str, cal)) | set(map(str, piv.index)))
    piv = piv.reindex(idx).ffill().reindex(list(cal))
    piv.columns = list(codes)
    return piv.astype(float)


def _rank_pct(x):
    return x.astype(float).rank(axis=1, pct=True)


def _neutralize_rank(y, x):
    """逐日横截面 **rank-rank 回归取残差**（中性化）：各自转 pct rank，再逐行 OLS 扣掉 x 的线性部分。

    为什么用 rank 而不是原值：原始户均持股数与市值都是重尾，原值 OLS 会被极端值主导；
    rank-rank 的斜率对单调变换不变（Spearman 口径），与验证链 ICIR 的 rank 世界观一致。
    """
    ry, rx = _rank_pct(y), _rank_pct(x)
    ok = ry.notna() & rx.notna()
    Y, X = ry.where(ok), rx.where(ok)
    n = ok.sum(axis=1)
    mx, my = X.mean(axis=1), Y.mean(axis=1)
    xc, yc = X.sub(mx, axis=0), Y.sub(my, axis=0)
    cov = (xc * yc).sum(axis=1)
    var = (xc ** 2).sum(axis=1)
    b = cov / var.replace(0, np.nan)
    a = my - b * mx
    fit = X.mul(b, axis=0).add(a, axis=0)
    return (Y - fit).where(n >= 20)


# ---------------------------------------------------------------- 信号装载
def _load_holder_long():
    """finance_ext.db::holder_num → 长表（code6, period, avail, hn, ic）。"""
    c = CFG["sources"]["holder_num"]
    con = connect_ro(_db(c["db"]), timeout=60)
    try:
        sql = ("SELECT CAST(%s AS TEXT) AS code, CAST(%s AS TEXT) AS period, "
               "CAST(%s AS TEXT) AS avail, CAST(holder_num AS TEXT) AS hn, "
               "CAST(institution_count AS TEXT) AS ic FROM %s"
               % (c["code_col"], c["period_col"], c["pit_expr"], c["table"]))
        df = pd.read_sql_query(sql, con)
    finally:
        con.close()
    df["code"] = df["code"].astype(str).str.slice(0, 6).str.zfill(6)
    df["period"] = df["period"].astype(str).str.replace(r"\.0$", "", regex=True).str.slice(0, 8)
    df["avail"] = (df["avail"].astype(str).str.replace(r"\.0$", "", regex=True)
                   .str.replace("-", "", regex=False).str.strip())
    df = df[df["avail"].str.len() == 8]
    df["avail"] = df["avail"].str[:4] + "-" + df["avail"].str[4:6] + "-" + df["avail"].str[6:8]
    df["hn"] = _num(df["hn"])
    df["ic"] = _num(df["ic"])
    # 同一 (code, period) 可能多行（实测 4,420 组）⇒ 取**最新公告**那一行（一行一期）
    df = df.sort_values(["code", "period", "avail"]).drop_duplicates(["code", "period"], keep="last")
    return df.reset_index(drop=True)


def _load_gdhs_long():
    """gdhs_full.db::gdhs → 长表（code6, period, avail, holder_num, avg_hold_num）。"""
    c = CFG["sources"]["gdhs"]
    con = connect_ro(_db(c["db"]), timeout=60)
    try:
        df = pd.read_sql_query(
            "SELECT CAST(%s AS TEXT) AS code, CAST(%s AS TEXT) AS period, "
            "CAST(%s AS TEXT) AS avail, holder_num, avg_hold_num FROM %s"
            % (c["code_col"], c["period_col"], c["pit_expr"], c["table"]), con)
    finally:
        con.close()
    df["code"] = df["code"].astype(str).str.zfill(6)
    df["period"] = df["period"].astype(str).str.slice(0, 8)
    df["avail"] = df["avail"].astype(str).str.slice(0, 10)
    df = df[df["avail"].str.len() == 10]
    df["holder_num"] = _num(df["holder_num"])
    df["avg_hold_num"] = _num(df["avg_hold_num"])
    return df.drop_duplicates(["code", "period"], keep="last").reset_index(drop=True)


def _seat_masks():
    """席位关键词 —— **单一事实源 = config/factor_factory.yaml::extras.seat_rules**。

    为什么复用工厂那一条而不是本模块另立一份：同一张表、同一个语义，两份名单 = 两个事实源，
    必然漂移（先例：工厂自己的 _DEFAULT_SEAT_RULES 也只作兜底，权威仍是 YAML）。
    本配置 `seats.retail_patterns / seats.insti_patterns` **显式非空**时才覆盖（给 A/B 留口子），
    否则原样用工厂规则；匹配语义 = dept_name LIKE '%kw%' 的 OR 并集（空表 ⇒ 全 False，
    绝不退化成"匹配全部"）。
    """
    s = CFG.get("seats") or {}
    retail_ov = list(s.get("retail_patterns") or []) + list(s.get("retail_alias_patterns") or [])
    insti_ov = list(s.get("insti_patterns") or [])
    if retail_ov or insti_ov:
        return retail_ov, insti_ov
    try:
        from factors.factory.extras import seat_rules
        r = seat_rules()
        return list(r.get("retail") or []), list(r.get("institution") or [])
    except Exception:                                                  # noqa: BLE001
        return ["东方财富", "拉萨"], ["机构专用"]


def _load_seats_long():
    """lhb_dept_daily → 长表（date, code6, retail_net, retail_amt, insti_net, insti_amt）。

    ★★**三条必须先懂的口径（照抄数据边界第 34 条 / factors/factory/extras.py:602-616，勿另发明）**：
      1. **side 双边行重复 ⇒ 裸 SUM 是错的**：同一笔披露在 side='buy' 与 side='sell' 下
         **各存一份**（row_key 不同，buy/sell/net/dept_name 完全相同）⇒ 裸求和抬高 **1.4964×**
         （工厂侧记账；本模块首版实测踩到 ⇒ 已改为 SELECT DISTINCT trade_date, code, dept_name,
         buy, sell, net。该规则经**股票级 lhb_detail.net_buy 对拍**选定：精确吻合 93.81%，
         不去重仅 42.04%）。
      2. **is_real_dept 不是"真席位"开关（本模块另实测到的坑）**：机构专用的 171,753 行
         **全部 is_real_dept=0**（它不是一个营业部）⇒ 用该列过滤会把**机构对照臂清零**，
         表现为"因子恒 0、std=0、days_with_signal=0"（本轮首跑已复现）。故**不用该列**，
         改用 dept_name 关键词分派（三类关键词词面交集实测 0 行 ⇒ 天然互斥，无需黑名单）。
      3. **榜单是 top-N 排名行、不是全量分解**：同一"机构专用"可在一张榜里多行不同金额
         ⇒ **席位求和 ≠ 股票级净买**（残差 6.19%）；引用席位级结论时必须带这一条。
    """
    c = CFG["sources"]["lhb_dept"]
    retail, insti = _seat_masks()
    con = connect_ro(_db(c["db"]), timeout=60)
    try:
        # ★★**不要用 is_real_dept 过滤**（2026-10-06 实测踩到的坑，勿回退）：
        #   @@机构专用@@ 这一臂的 171,753 行 **全部 is_real_dept=0**（它不是一个"营业部"），
        #   而投资人分类汇总行（自然人/中小投资者/机构…）同样是 0 ⇒ 用该列过滤会把**机构对照臂清零**，
        #   表现为"因子恒为 0、std=0、days_with_signal=0"（本轮实测已复现一次）。
        #   正确做法：**按 dept_name 白名单/黑名单分派**，黑名单用**精确名匹配**（用子串会把
        #   @@机构@@ 误伤成 @@机构专用@@ 的前缀）。
        df = pd.read_sql_query(
            "SELECT DISTINCT CAST(%s AS TEXT) AS date, CAST(%s AS TEXT) AS code, dept_name, buy, sell "
            "FROM %s" % (c["date_col"], c["code_col"], c["table"]), con)
    finally:
        con.close()
    df["date"] = df["date"].astype(str).str.slice(0, 10)
    df["code"] = df["code"].astype(str).str.slice(0, 6).str.zfill(6)
    df["buy"] = _num(df["buy"])
    df["sell"] = _num(df["sell"])
    df["netv"] = df["buy"].fillna(0.0) - df["sell"].fillna(0.0)
    df["amtv"] = df[["buy", "sell"]].sum(axis=1, min_count=1)   # 单腿缺失记 0；两腿全缺留 NaN
    name = df["dept_name"].fillna("").astype(str)

    def _hit(kws):
        m = pd.Series(False, index=df.index)
        for kw in (kws or []):
            if kw:
                m |= name.str.contains(kw, regex=False)
        return m

    is_retail, is_insti = _hit(retail), _hit(insti)

    def _agg(mask, tag):
        sub = df[mask]
        if sub.empty:
            return pd.DataFrame(columns=["date", "code", tag + "_net", tag + "_amt"])
        return sub.groupby(["date", "code"], as_index=False).agg(
            **{tag + "_net": ("netv", "sum"),
               tag + "_amt": ("amtv", lambda s: s.sum(min_count=1))})

    out = _agg(is_retail, "retail").merge(_agg(is_insti, "insti"),
                                          on=["date", "code"], how="outer")
    for col in ("retail_net", "retail_amt", "insti_net", "insti_amt"):
        if col not in out.columns:
            out[col] = 0.0
    return out.fillna({"retail_net": 0.0, "retail_amt": 0.0, "insti_net": 0.0, "insti_amt": 0.0})


def _load_mv_month():
    """hist_mv（月度，亿元）→ 长表（avail=次月首日, code6, circ_mv）。★保守 PIT：M 月值自 M+1 月起可用。"""
    c = CFG["sources"]["mv"]
    con = connect_ro(_db(c["db"]), timeout=60)
    try:
        df = pd.read_sql_query(
            "SELECT CAST(%s AS TEXT) AS m, CAST(%s AS TEXT) AS code, circ_mv FROM %s"
            % (c["date_col"], c["code_col"], c["table"]), con)
    finally:
        con.close()
    df["m"] = df["m"].astype(str).str.slice(0, 7)
    df["code"] = df["code"].astype(str).str.slice(0, 6).str.zfill(6)
    df["circ_mv"] = _num(df["circ_mv"])
    t = pd.to_datetime(df["m"] + "-01", errors="coerce") + pd.offsets.MonthBegin(1)
    df["avail"] = t.dt.strftime("%Y-%m-%d")
    return df.dropna(subset=["avail", "circ_mv"])[["avail", "code", "circ_mv"]]


def load_signals():
    """装载本族全部上游长表（带内存缓存）。任何一张表缺失 → 该机制整体置空并**如实记录原因**。"""
    if "sig" in _MEM:
        return _MEM["sig"]
    sig = {"errors": {}}
    for key, fn in (("holder", _load_holder_long), ("gdhs", _load_gdhs_long),
                    ("seats", _load_seats_long), ("mv", _load_mv_month)):
        try:
            sig[key] = fn()
        except Exception as e:                                     # noqa: BLE001
            sig[key] = None
            sig["errors"][key] = "%s: %s" % (type(e).__name__, str(e)[:160])
    _MEM["sig"] = sig
    return sig


# ---------------------------------------------------------------- 派生序列（按报告期）
def _streak(s):
    """连续为 1 的长度，截断到 4（用于「连续下降期数」）。"""
    res, cur = [], 0.0
    for v in s.values:
        cur = cur + 1 if v == 1.0 else 0.0
        res.append(min(cur, 4.0))
    return pd.Series(res, index=s.index)


def _holder_derived(sig):
    """finance_ext.holder_num → 各派生序列的 [(avail, code6, value)] 列表。"""
    out = {k: [] for k in ("chg_q", "chg_yoy", "persist", "accel", "insti_chg")}
    df = sig.get("holder")
    if df is None or df.empty:
        return out
    d = df.dropna(subset=["hn", "avail"]).copy()
    d = d[d["hn"] > 0].sort_values(["code", "period"])
    g = d.groupby("code", sort=False)
    hn = d["hn"]
    r1 = -np.log(hn / g["hn"].shift(1))
    r4 = -np.log(hn / g["hn"].shift(4))
    persist = (r1 > 0).astype(float).groupby(d["code"], sort=False).transform(_streak) / 4.0
    accel = r1 - r1.groupby(d["code"], sort=False).shift(1)
    ic_s = d["ic"].fillna(0.0)
    insti_chg = np.log((ic_s + 1.0) / (ic_s.groupby(d["code"], sort=False).shift(1) + 1.0))
    for col, series in (("chg_q", r1), ("chg_yoy", r4), ("persist", persist),
                        ("accel", accel), ("insti_chg", insti_chg)):
        m = series.notna()
        out[col] = list(zip(d.loc[m, "avail"], d.loc[m, "code"], series[m]))
    return out


def _gdhs_avg_hold(sig):
    df = sig.get("gdhs")
    if df is None or df.empty:
        return []
    d = df.dropna(subset=["avg_hold_num", "avail"])
    d = d[d["avg_hold_num"] > 0]
    return list(zip(d["avail"], d["code"], d["avg_hold_num"]))


def _seat_daily(sig, cal, codes):
    """席位长表 → 逐日宽表（date × code；**事件域：表覆盖区间内未出现 = 0**）。"""
    keys = ("retail_net", "retail_amt", "insti_net", "insti_amt")
    blanks = {k: pd.DataFrame(0.0, index=list(cal), columns=list(codes)) for k in keys}
    df = sig.get("seats")
    if df is None or df.empty:
        return blanks
    c6 = _codes6(codes)
    for k in keys:
        piv = df.pivot_table(index="date", columns="code", values=k, aggfunc="sum")
        piv = piv.reindex(index=list(cal), columns=c6)
        piv.columns = list(codes)
        blanks[k] = piv.fillna(0.0)
    return blanks


def _amount_from_cache(codes, start, end):
    """从 DailyCache 取成交额宽表（面板本身不带 amount；席位因子需要它做分母）。"""
    from data.cache import DailyCache
    batch = DailyCache().get_daily_batch(codes, start="2020-06-01", end=end, adjust="qfq",
                                         fields=["amount"])
    cols = {}
    for c, df in batch.items():
        if df is None or len(df) == 0:
            continue
        d = df.set_index("date").sort_index()
        cols[c] = pd.to_numeric(d["amount"], errors="coerce")
    return pd.DataFrame(cols)


def _ann_wide(codes, cal):
    """M12 上游：announcement_index → 每日公告条数 date×code 宽表（带缓存）。

    ★PIT：`available_at` 是「可获取时间戳」（UTC），取日期部分；盘后披露 ⇒ 使用方再 shift(1)。
    ★事件域语义：没有公告 = 0（不是缺失）；但**上市前**必须留 NaN（由调用方用收盘价掩码处理）。
    """
    key = ("ann", tuple(codes), str(cal[0])[:10], str(cal[-1])[:10])
    if key in _MEM:
        return _MEM[key]
    c = CFG["sources"]["announcement"]
    start = (pd.Timestamp(str(cal[0])[:10]) - pd.Timedelta(days=40)).strftime("%Y-%m-%d")
    end = str(cal[-1])[:10]
    bare2suf = {str(x).split(".")[0]: str(x) for x in codes}
    con = connect_ro(_db(c["db"]), timeout=600)
    try:
        df = pd.read_sql_query(
            "SELECT substr(%s,1,10) AS d, %s AS c, COUNT(*) AS n FROM %s "
            "WHERE %s>=? AND %s<=? GROUP BY d, c"
            % (c["avail_col"], c["code_col"], c["table"], c["avail_col"], c["avail_col"]),
            con, params=[start, end])
    finally:
        con.close()
    if df.empty:
        out = pd.DataFrame(0.0, index=list(cal), columns=list(codes))
    else:
        df["suf"] = df["c"].astype(str).str.zfill(6).map(bare2suf)
        df = df.dropna(subset=["suf"])
        piv = df.pivot_table(index="d", columns="suf", values="n", aggfunc="sum")
        out = piv.reindex(index=list(cal), columns=list(codes)).fillna(0.0).astype(float)
    _MEM[key] = out
    return out


def _mf_wide(codes, cal):
    """M5 上游：mf_stock_daily → {"main_net", "amount"} 两个 date×code 宽表（带缓存）。

    ★三条口径纪律：
      1. **表里没有 small_net/mid_net** ⇒ 中小单净额只能由恒等式 −main_net 反推；
         源侧 `tier_note` 自述「个股/行业维度仅有主力+特大单两档（新浪无大/中/小单）」。
      2. 分块查（每块 400 只）避免 SQLite 变量上限；只取面板覆盖的股票与日期。
      3. 不 fillna：amount 缺失（实测约 2%）⇒ 比率留 NaN，交给验证链的分年覆盖率审计。
    """
    key = ("mf", tuple(codes), str(cal[0])[:10], str(cal[-1])[:10])
    if key in _MEM:
        return _MEM[key]
    c = CFG["sources"]["mf"]
    start = (pd.Timestamp(str(cal[0])[:10]) - pd.Timedelta(days=200)).strftime("%Y-%m-%d")
    end = str(cal[-1])[:10]
    mains, amts = {}, {}
    con = connect_ro(_db(c["db"]), timeout=120)
    try:
        for i in range(0, len(codes), 400):
            chunk = [str(x) for x in codes[i:i + 400]]
            ph = ",".join("?" * len(chunk))
            sql = ("SELECT %s AS d, %s AS c, main_net, amount FROM %s "
                   "WHERE %s>=? AND %s<=? AND %s IN (%s)"
                   % (c["date_col"], c["code_col"], c["table"],
                      c["date_col"], c["date_col"], c["code_col"], ph))
            df = pd.read_sql_query(sql, con, params=[start, end] + chunk)
            if df.empty:
                continue
            for code, g in df.groupby("c"):
                g = g.set_index("d").sort_index()
                mains[code] = _num(g["main_net"])
                amts[code] = _num(g["amount"])
    finally:
        con.close()
    out = {"main_net": pd.DataFrame(mains), "amount": pd.DataFrame(amts)}
    for k in out:
        out[k] = out[k].reindex(index=list(cal), columns=list(codes)).astype(float)
    _MEM[key] = out
    return out


def _margin_wide(codes, cal):
    """M6 上游：margin_stock → 四个 date×code 宽表（带缓存）。

    ★★两个必须处理的坑：
      1. **同 (code,date) 存在完全重复行**（实测 300001@2026-11-26 两行一字不差）⇒ 先按
         (code,date) 去重再求和，否则融资净买入/余额被成倍放大。
      2. **code 两种格式并存**（`000001` 裸 6 位 与 `000001.SZ` 带后缀，数据边界第 4 条）
         ⇒ 两种形态都查，再统一映射回面板的后缀代码。
    """
    key = ("margin", tuple(codes), str(cal[0])[:10], str(cal[-1])[:10])
    if key in _MEM:
        return _MEM[key]
    c = CFG["sources"]["margin"]
    start = (pd.Timestamp(str(cal[0])[:10]) - pd.Timedelta(days=200)).strftime("%Y-%m-%d")
    end = str(cal[-1])[:10]
    bare2suf = {str(x).split(".")[0]: str(x) for x in codes}
    fields = ["finance_balance", "finance_buy", "finance_net", "slo_sell_amount"]
    acc = {k: {} for k in fields}
    con = connect_ro(_db(c["db"]), timeout=120)
    try:
        for i in range(0, len(codes), 300):
            chunk = [str(x) for x in codes[i:i + 300]]
            forms = list(dict.fromkeys([x.split(".")[0] for x in chunk] + chunk))
            ph = ",".join("?" * len(forms))
            sql = ("SELECT %s AS d, %s AS c, %s FROM %s WHERE %s>=? AND %s<=? AND %s IN (%s)"
                   % (c["date_col"], c["code_col"], ", ".join(fields), c["table"],
                      c["date_col"], c["date_col"], c["code_col"], ph))
            df = pd.read_sql_query(sql, con, params=[start, end] + forms)
            if df.empty:
                continue
            df["suf"] = df["c"].map(lambda x: x if "." in str(x) else bare2suf.get(str(x)))
            df = df.dropna(subset=["suf"])
            df = df.drop_duplicates(["suf", "d"], keep="last")
            for code, g in df.groupby("suf"):
                g = g.set_index("d").sort_index()
                for k in fields:
                    acc[k][code] = _num(g[k])
    finally:
        con.close()
    out = {}
    for k in fields:
        out[k] = pd.DataFrame(acc[k]).reindex(index=list(cal), columns=list(codes)).astype(float)
    _MEM[key] = out
    return out


# ---------------------------------------------------------------- 因子计算
def compute(name, panel, sig):
    close = panel["close"]
    cal, codes = list(close.index), list(close.columns)
    if name.startswith("rs_seat_"):
        seat = _seat_daily(sig, cal, codes)
        amt = panel.get("amount")
        if amt is None:
            amt = _amount_from_cache(codes, str(cal[0])[:10], str(cal[-1])[:10])
            panel["amount"] = amt
        amt = amt.reindex(index=cal, columns=codes).astype(float)
        days = int((CFG.get("factors", {}).get(name, {}) or {}).get("days", 20))
        a20 = amt.rolling(days, min_periods=max(5, days // 4)).sum()
        base = {"rs_seat_retail_net20": "retail_net",
                "rs_seat_retail_share20": "retail_amt",
                "rs_seat_insti_net20": "insti_net"}.get(name)
        if base is None:
            raise KeyError("未注册的席位因子：%s" % name)
        return seat[base].rolling(days, min_periods=1).sum() / a20.replace(0, np.nan)

    if name == "rs_ann_cnt20":
        w = _ann_wide(codes, cal)
        w = w.fillna(0.0).where(close.notna())        # 未公告=0；上市前=NaN（不造假 0）
        return w.rolling(20, min_periods=10).sum().shift(1)

    if name.startswith("rs_mf_"):
        w = _mf_wide(codes, cal)
        mn, amt = w["main_net"], w["amount"]
        # 中小单净额 = −主力净额（恒等式）；amount<=0 ⇒ 比率无定义，留 NaN（不 fill 0）
        r = (-mn / amt.where(amt > 0)).replace([np.inf, -np.inf], np.nan)
        ret1 = close.astype(float).pct_change()
        if name == "rs_mf_retail20":
            return r.rolling(20, min_periods=10).mean().shift(1)
        if name == "rs_mf_retail_revneutral":
            base = r.rolling(20, min_periods=10).mean().shift(1)
            # ★控制项也必须 shift(1)：base 只用到 t−1 的资金流，若控制项用 t 日收盘的
            #   20 日收益，就会把"当日收盘信息"混进因子（IC 口径会多算一个隔夜跳空）。
            return _neutralize_rank(base, (-close.astype(float).pct_change(20)).shift(1))
        if name == "rs_mf_upbuy20":
            up = r.where(ret1 > 0).rolling(20, min_periods=8).mean()
            dn = r.where(ret1 < 0).rolling(20, min_periods=8).mean()
            return (up - dn).shift(1)
        if name == "rs_mf_chase_beta60":
            return r.rolling(60, min_periods=40).corr(ret1).shift(1)
        if name == "rs_mf_catch20":
            # ★首版写成「主力卖出日的散户净买入 / 散户净买入正部之和」⇒ 实测**恒等于 1**
            #   （因为主力净卖出是常态、正净流入几乎都落在这些日）⇒ 退化成常数，已改为
            #   **除以成交额**的强度口径（可跨股比较，不再退化）。
            pos = r.clip(lower=0)
            num = pos.where(mn < 0).rolling(20, min_periods=8).sum()
            den = amt.rolling(20, min_periods=10).sum()
            return (num / den.where(den > 0)).shift(1)
        raise KeyError("未注册的资金流因子：%s" % name)

    if name.startswith("rs_mgn_"):
        mg = _margin_wide(codes, cal)
        amt = _mf_wide(codes, cal)["amount"]
        # 两融数据盘后披露 ⇒ 一律右移 1 个交易日再用（与 LHB 同纪律）
        fb = mg["finance_buy"].shift(1)
        fn = mg["finance_net"].shift(1)
        bal = mg["finance_balance"].shift(1)
        ss = mg["slo_sell_amount"].shift(1)
        a20 = amt.rolling(20, min_periods=10).sum()
        if name == "rs_mgn_net20":
            return fn.rolling(20, min_periods=10).sum() / a20.where(a20 > 0)
        if name == "rs_mgn_bal20":
            num = bal.rolling(20, min_periods=10).mean()
            den = amt.rolling(20, min_periods=10).mean()
            return num / den.where(den > 0)
        if name == "rs_mgn_short20":
            num = ss.rolling(20, min_periods=10).sum()
            den = fb.rolling(20, min_periods=10).sum()
            return num / den.where(den > 0)
        raise KeyError("未注册的两融因子：%s" % name)

    if name == "rs_acct_hold_num":
        x = _pit_ffill(_gdhs_avg_hold(sig), cal, codes)
        lx = np.log(x.where(x > 0))
        mv = sig.get("mv")
        mv_rows = (list(zip(mv["avail"], mv["code"], mv["circ_mv"]))
                   if mv is not None and not mv.empty else [])
        mvw = _pit_ffill(mv_rows, cal, codes)
        return -_neutralize_rank(lx, np.log(mvw.where(mvw > 0)))

    der = _holder_derived(sig)
    if name == "rs_headcount_composite":
        # round-2：M1 四式横截面 rank 的**等权均值**（逐格跳过 NaN，不 fillna(0)）
        parts = [p for p in ("chg_q", "chg_yoy", "persist", "accel") if der[p]]
        frames = [_rank_pct(_pit_ffill(der[p], cal, codes)) for p in parts]
        st = pd.concat(frames, keys=parts)
        cnt = st.notna().groupby(level=1).sum()
        return st.groupby(level=1).sum().div(cnt.replace(0, np.nan)).reindex(index=cal, columns=codes)
    if name == "rs_holder_chg_q":
        return _pit_ffill(der["chg_q"], cal, codes)
    if name == "rs_holder_chg_yoy":
        return _pit_ffill(der["chg_yoy"], cal, codes)
    if name == "rs_holder_persist":
        return _pit_ffill(der["persist"], cal, codes)
    if name == "rs_holder_accel":
        return _pit_ffill(der["accel"], cal, codes)
    if name == "rs_insti_count_chg":
        return _pit_ffill(der["insti_chg"], cal, codes)
    if name == "rs_distribute_div":
        chg = _pit_ffill(der["chg_q"], cal, codes)              # >0 = 户数下降
        md = int((CFG.get("factors", {}).get(name, {}) or {}).get("mom_days", 20))
        cl = close.astype(float)
        ret = -np.log(cl / cl.shift(md))                        # >0 = 下跌
        u_chg = 2.0 * _rank_pct(chg) - 1.0
        u_ret = 2.0 * _rank_pct(ret) - 1.0
        A = u_chg.clip(lower=0) * u_ret.clip(lower=0)           # 户数降 & 跌 = 吸筹(正)
        B = (-u_chg).clip(lower=0) * (-u_ret).clip(lower=0)     # 户数增 & 涨 = 派发(负)
        return (A - B).where(chg.notna() & ret.notna())
    raise KeyError("未注册的散户情绪因子：%s" % name)


def compute_many(panel, sig, names):
    return {n: compute(n, panel, sig) for n in names}
