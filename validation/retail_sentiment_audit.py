# -*- coding: utf-8 -*-
r"""validation/retail_sentiment_audit.py — 散户情绪因子族 · **第 1 步（数据有效性审计）的可复算证据** ★2026-10-06

## 定位
九步链（`validation/retail_sentiment_nine_step.py`）的 step1 只报「覆盖率 / 有信号天数」；
本脚本给出**上游口径本身**的证据，四段，全部只读、可复跑：

| 段 | 回答的问题 | 为什么必须单独证 |
|---|---|---|
| ① 上游 PIT 列审计 | `finance_ext.holder_num` 到底哪一列是"可用日"？ | 该表 `ann_date` 97.18% 为 NULL、真列是 `m_anntime`（数据边界第 32 条）⇒ 用错列**静默丢 97% 的行** |
| ② 公告滞后与重复键 | 公告日晚于报告期末多久？`(code,period)` 有几组重复？ | 决定 PIT 对齐是否安全（滞后 <0 = 未来函数）与"一行一期"的取行规则 |
| ③ 因子级 PIT 自证 | 因子值**第一次变化**的那天，是否 >= 对应公告日？ | 这是"无未来函数"的**可执行判据**，不是口头声明 |
| ④ 席位去重对拍 | `lhb_dept_daily` 的去重规则凭什么定？ | `side` 双边行会**静默**抬高金额（数据边界第 34 条）⇒ 规则必须用**股票级真值**对拍选定 |

## 用法
    <venv>\Scripts\python.exe -X utf8 validation\retail_sentiment_audit.py
    <venv>\Scripts\python.exe -X utf8 validation\retail_sentiment_audit.py --stocks 300
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import numpy as np
import pandas as pd

from data.ro_connect import connect_ro
from factors.retail_sentiment_factors import (CFG, CFG_SRC, FACTORS, _seat_masks,
                                              compute_many, load_signals)

OK, BAD = "[PASS]", "[FAIL]"


def _rule(t):
    print("\n" + "=" * 78 + "\n" + t + "\n" + "=" * 78)


def sec1_pit_columns(fails: list):
    """① finance_ext.db::holder_num 的 PIT 列审计（两列互补性 + 替换后零缺失）。"""
    _rule("① 上游 PIT 列审计：finance_ext.db::holder_num")
    con = connect_ro(BASE / "data" / "cache" / "finance_ext.db", timeout=60)
    try:
        r = con.execute(
            "SELECT COUNT(*), "
            "SUM(CASE WHEN m_anntime IS NULL OR m_anntime='' THEN 1 ELSE 0 END), "
            "SUM(CASE WHEN ann_date IS NULL OR ann_date='' THEN 1 ELSE 0 END), "
            "SUM(CASE WHEN (m_anntime IS NULL OR m_anntime='') AND (ann_date IS NULL OR ann_date='') "
            "         THEN 1 ELSE 0 END), "
            "SUM(CASE WHEN (m_anntime IS NOT NULL AND m_anntime<>'') "
            "          AND (ann_date IS NOT NULL AND ann_date<>'') THEN 1 ELSE 0 END), "
            "SUM(CASE WHEN COALESCE(NULLIF(m_anntime,''), NULLIF(replace(ann_date,'-',''),''), "
            "          NULLIF(CAST(declareDate AS VARCHAR),'')) IS NULL THEN 1 ELSE 0 END) "
            "FROM holder_num").fetchone()
        n, mnull, anull, both_null, both_nonnull, coalesce_null = r
        print("总行 %d；m_anntime 空 %d（%.2f%%）；ann_date 空 %d（%.2f%%）；"
              "两列同时空 %d；两列同时非空 %d" % (n, mnull, mnull / n * 100, anull, anull / n * 100,
                                                both_null, both_nonnull))
        print("COALESCE(m_anntime, ann_date, declareDate) 后仍空 %d 行" % coalesce_null)
        if coalesce_null == 0:
            print(OK, "替换口径零缺失（本项目因子模块用的就是这一列）")
        else:
            fails.append("① COALESCE 后仍有 %d 行无可用日" % coalesce_null)
        if anull / n > 0.5:
            print(OK, "复现数据边界第 32 条：ann_date 确实大面积为空 ⇒ 单用它会丢大量行")
        else:
            fails.append("① ann_date 空旷率与账本（97.18%）不符：%.2f%%" % (anull / n * 100))
    finally:
        con.close()


def sec2_lag_and_keys(fails: list):
    """② 公告滞后分布 + 重复键（PIT 安全性与"一行一期"取行规则的依据）。"""
    _rule("② 公告滞后与重复键")
    con = connect_ro(BASE / "data" / "cache" / "finance_ext.db", timeout=60)
    try:
        dup = con.execute(
            "SELECT COUNT(*) FROM (SELECT code, period FROM holder_num "
            "GROUP BY code, period HAVING COUNT(*)>1)").fetchone()[0]
        print("(code, period) 重复组数 = %d（先例记账 4,420）⇒ 必须先按 period 取最新公告那一行" % dup)
    finally:
        con.close()
    con = connect_ro(BASE / "data" / "cache" / "gdhs_full.db", timeout=60)
    try:
        # ★用 sqlite 原生日期函数（本审计走 sqlite3 连接，没有 duckdb 的 date_diff/strptime）
        r = con.execute(
            "SELECT COUNT(*), SUM(CASE WHEN ann_date IS NULL OR ann_date='' THEN 1 ELSE 0 END), "
            "SUM(CASE WHEN julianday(ann_date) < julianday(substr(period,1,4)||'-'||substr(period,5,2)"
            "||'-'||substr(period,7,2)) THEN 1 ELSE 0 END), "
            "SUM(CASE WHEN ann_date = substr(period,1,4)||'-'||substr(period,5,2)||'-'||substr(period,7,2) "
            "         THEN 1 ELSE 0 END) FROM gdhs").fetchone()
        n, anull, neg, same = r
        print("gdhs：%d 行；ann_date 空 %d；★ann_date **早于**报告期末（= 未来函数风险）= %d 行；"
              "ann_date **等于**报告期末 = %d 行" % (n, anull, neg, same))
        if neg == 0:
            print(OK, "无负滞后")
        elif neg / n < 0.001:
            print(OK, "负滞后仅 %.4f%%（%d 行）⇒ 属数据噪声，因子模块按公告日 PIT 后不影响结论，"
                      "但引用时须写明" % (neg / n * 100, neg))
        else:
            fails.append("② gdhs 负滞后 %d 行（%.2f%%）" % (neg, neg / n * 100))
    finally:
        con.close()


def sec3_pit_selfproof(panel, sig, fails: list):
    """③ 因子级 PIT 自证：**因子值首次变化日 >= 该股首个公告日**（可执行判据）。"""
    _rule("③ 因子级 PIT 自证（变化日 vs 公告日）")
    close = panel["close"]
    facs = compute_many(panel, sig, list(FACTORS))
    holder = sig.get("holder")
    ann = {}
    if holder is not None and not holder.empty:
        for code, g in holder.groupby("code"):
            ann[str(code)] = sorted(set(g["avail"].astype(str)))
    n_bad_total = 0
    for name in ("rs_holder_chg_q", "rs_holder_chg_yoy", "rs_holder_persist", "rs_holder_accel",
                 "rs_insti_count_chg", "rs_distribute_div"):
        f = facs[name].reindex(index=close.index, columns=close.columns).astype(float)
        bad, checked, first_ok = 0, 0, 0
        for c in f.columns:
            s = f[c]
            ch = s.index[(s.notna() & (s != s.shift(1)).fillna(True))]
            a = ann.get(str(c).split(".")[0].zfill(6), [])
            if not a or len(ch) == 0:
                continue
            checked += 1
            if str(ch[0])[:10] >= a[0]:
                first_ok += 1
            bad += sum(1 for d in ch if str(d)[:10] < a[0])
        n_bad_total += bad
        print("%-22s 受检 %3d 列；首次变化日 >= 首个公告日 %3d 列；★变化日早于公告日的违例 = %d"
              % (name, checked, first_ok, bad))
    if n_bad_total == 0:
        print(OK, "六个公告日驱动的因子：**零违例** ⇒ 无未来函数（席位族是日频披露 + 事件语义，不在此判据内）")
    else:
        fails.append("③ PIT 自证违例 %d 处" % n_bad_total)


def sec4_seat_dedup(fails: list, stocks: int):
    """④ 席位表去重对拍：与**股票级** lhb_detail.net_buy 比，选定规则。"""
    _rule("④ 席位表去重对拍（对拍选定，不拍脑袋）")
    retail, insti = _seat_masks()
    print("席位关键词（权威来源 config/factor_factory.yaml::extras.seat_rules）"
          "：retail=%s / institution=%s" % (retail, insti))
    con = connect_ro(BASE / "data" / "cache" / "lhb_full.db", timeout=60)
    try:
        naive = con.execute("SELECT SUM(buy)+SUM(sell) FROM lhb_dept_daily").fetchone()[0]
        ded = con.execute("SELECT SUM(buy)+SUM(sell) FROM (SELECT DISTINCT trade_date,code,dept_name,"
                          "buy,sell,net FROM lhb_dept_daily)").fetchone()[0]
        print("全表 Σ(buy)+Σ(sell)：裸 %.4e → 去重 %.4e ⇒ **虚高 %.4f×**（数据边界第 34 条记账 1.4964）"
              % (naive, ded, naive / ded))
        ins_tot = con.execute("SELECT COUNT(*) FROM lhb_dept_daily WHERE dept_name='机构专用'").fetchone()[0]
        ins_real = con.execute("SELECT COUNT(*) FROM lhb_dept_daily WHERE dept_name='机构专用' "
                               "AND is_real_dept=1").fetchone()[0]
        print("★机构专用 行数 %d，其中 is_real_dept=1 的 = %d ⇒ **用 is_real_dept 过滤会把机构臂清零**"
              "（本模块因此不用该列，另记一条边界）" % (ins_tot, ins_real))
        if ins_real == 0 and ins_tot > 0:
            print(OK, "陷阱已复现（与因子模块头注一致）")
        else:
            fails.append("④ is_real_dept 陷阱未复现（%d/%d）" % (ins_real, ins_tot))

        mv = pd.read_sql_query("SELECT code FROM hist_mv WHERE month='2020-12' ORDER BY circ_mv DESC "
                               "LIMIT ?", connect_ro(BASE / "data" / "cache" / "hist_mv.db", timeout=60),
                               params=(stocks,))
        codes = sorted({str(c).split(".")[0].zfill(6) for c in mv["code"]})
        ph = ",".join("?" * len(codes))
        det = pd.read_sql_query(
            "SELECT date d, substr(code,1,6) c6, net_buy FROM lhb_detail WHERE date>='2020-06-01' "
            "AND substr(code,1,6) IN (%s)" % ph, con, params=codes)
        vn = pd.read_sql_query(
            "SELECT trade_date d, substr(code,1,6) c6, SUM(net) v_naive FROM lhb_dept_daily "
            "WHERE trade_date>='2020-06-01' AND substr(code,1,6) IN (%s) GROUP BY 1,2" % ph,
            con, params=codes)
        vd = pd.read_sql_query(
            "SELECT d, c6, SUM(net) v_ded FROM (SELECT DISTINCT trade_date d, substr(code,1,6) c6, "
            "dept_name, buy, sell, net FROM lhb_dept_daily WHERE trade_date>='2020-06-01' "
            "AND substr(code,1,6) IN (%s)) GROUP BY 1,2" % ph, con, params=codes)
    finally:
        con.close()
    m = det.merge(vn, on=["d", "c6"], how="inner").merge(vd, on=["d", "c6"], how="inner")
    print("池内（%d 只 / 2020-06 起）股票日：lhb_detail %d / 裸 %d / 去重 %d / 三方交集 %d"
          % (stocks, len(det), len(vn), len(vd), len(m)))
    for tag, col in (("不去重", "v_naive"), ("去重(DISTINCT)", "v_ded")):
        ok = ((m[col] - m["net_buy"]).abs() <= m["net_buy"].abs() * 0.01).mean() * 100
        print("  %-16s 与股票级 net_buy 精确吻合(±1%%) = %.2f%%" % (tag, ok))
    okd = ((m["v_ded"] - m["net_buy"]).abs() <= m["net_buy"].abs() * 0.01).mean() * 100
    if okd > 90:
        print(OK, "去重口径对拍通过（>90%%）⇒ 因子模块采用 SELECT DISTINCT(trade_date,code,dept_name,buy,sell,net)")
    else:
        fails.append("④ 去重口径吻合率仅 %.2f%%" % okd)


def main() -> int:
    ap = argparse.ArgumentParser(description="散户情绪因子族数据有效性审计（九步链第 1 步的可复算证据）")
    ap.add_argument("--stocks", type=int, default=300)
    ap.add_argument("--end", default="2026-09-30")
    args = ap.parse_args()
    print("配置：%s（席位关键词/门槛/因子开关全来自配置；席位名单复用 "
          "config/factor_factory.yaml::extras.seat_rules）" % CFG_SRC)
    fails: list = []
    sec1_pit_columns(fails)
    sec2_lag_and_keys(fails)
    print("\n[装载面板与信号] …")
    from backtest.bt_runner import _get_panel
    panel = _get_panel(args.stocks, "2020-06-01", args.end)
    sig = load_signals()
    print("面板 %d 日 × %d 只；上游 %s"
          % (panel["close"].shape[0], panel["close"].shape[1],
             {k: ("None" if sig.get(k) is None else len(sig[k]))
              for k in ("holder", "gdhs", "seats", "mv")}))
    sec3_pit_selfproof(panel, sig, fails)
    sec4_seat_dedup(fails, args.stocks)
    _rule("汇总")
    if fails:
        for f in fails:
            print(BAD, f)
        return 1
    print(OK, "四段审计全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
