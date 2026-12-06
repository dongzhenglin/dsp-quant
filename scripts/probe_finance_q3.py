# -*- coding: utf-8 -*-
r"""scripts/probe_finance_q3.py — ★R668：`finance_ext` Q3 缺口的**只读勘察**（回答"到底要不要新抓取器"）

背景（`docs/待决清单_20261122.md` 行动页 #1）
--------------------------------------------
`finance_ext.db::income/cashflow/balance` 的 `MAX(period)` 停在 **20260630（Q2）**，
而户数表 `holder_num` 已补到 **20260930**。原结论是"需要一个新抓取器（要业主定源）"。
★本脚本用**数值级对拍**回答三件事，全部只读、不写任何库：

  ① `finance_report`（`finance.db`）里 **Q3 到底有没有**、有多少只；
  ② 它的 **`sq_*` 列是不是"单季"口径** —— 与 `finance_ext.income.revenue`（单季）逐只对拍；
  ③ `finance_ext` 的明细宽度（多少列 / 样例行多少非空）⇒ 现有库能补几列。

结论口径（本轮实测，2026-11-26）：
  · `finance_report` 2026-09-30 **5,249 只**、`sq_revenue` 非空 **5,248**；
  · 400 只抽样对拍：**395 只一致（≤1%）**、5 只不一致（最大 000617 约 2774%，需单独看单位/重述）；
  · `finance_ext::income` **44 列**（样例行仅 20 列非空）⇒ 现有库只能补 `revenue` / `net_profit` 两列，
    其余明细仍需外部源 ⇒ ★"新抓取器"不是唯一选项，"只补关键字段并显式标注"与"改用 finance_report"
    同样成立（详见待决清单行动页 #1）。

用法：
    .venv\Scripts\python.exe -B -X utf8 scripts\probe_finance_q3.py
    .venv\Scripts\python.exe -B -X utf8 scripts\probe_finance_q3.py --period 2026-09-30
退出码：0 正常；1 依赖库缺失；2 对拍不可用（列不存在）
"""
import argparse
import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
CACHE = BASE / "data" / "cache"
YI = 1e8          # finance_report 的金额单位是「亿元」（实测 352.77 对应 3.5277e10 元）


def _ro(p: Path):
    return sqlite3.connect("file:%s?mode=ro" % p.as_posix(), uri=True, timeout=20)


def main() -> int:
    ap = argparse.ArgumentParser(description="finance_ext Q3 缺口只读勘察（覆盖 / 口径对拍 / 明细宽度）")
    ap.add_argument("--period", default="2026-09-30", help="财报表期（finance_report.period 格式）")
    ap.add_argument("--sample", type=int, default=0,
                    help="对拍抽样只数；0 = 全量（默认）。★R670：抽样会把脏值漏成少数，默认全量")
    a = ap.parse_args()
    per_dot = a.period                                    # 2026-09-30
    per_plain = per_dot.replace("-", "")                  # 20260930（finance_ext.period 格式）

    fb_p, fe_p = CACHE / "finance.db", CACHE / "finance_ext.db"
    for p in (fb_p, fe_p):
        if not p.exists():
            print("!! 缺库：%s" % p)
            return 1
    FB, FE = _ro(fb_p), _ro(fe_p)
    try:
        print("== ① Q3 覆盖（finance_report, period=%s）==" % per_dot)
        n_row = FB.execute("select count(*) from finance_report where period=?", (per_dot,)).fetchone()[0]
        n_cod = FB.execute("select count(distinct code) from finance_report where period=?", (per_dot,)).fetchone()[0]
        print("   行数=%d ｜ 代码数=%d" % (n_row, n_cod))
        for col in ("sq_revenue", "sq_net_profit"):
            try:
                v = FB.execute("select count(*) from finance_report where period=? and %s is not null" % col,
                               (per_dot,)).fetchone()[0]
                print("   %-14s 非空 %d" % (col, v))
            except sqlite3.Error:
                print("   %-14s 列不存在" % col)

        print()
        print("== ② 口径对拍（单季 revenue：finance_report.sq_revenue vs finance_ext.income.revenue）==")
        # ★对齐原则：只能在**两边都有**的期上对拍 —— finance_ext 的 MAX(period) 就是要对齐的那一期
        # ★R670：默认**全量**（`--sample 0`）而不是 400 抽样 —— 抽样把 61 只不一致漏成 5 只，
        #   而其中 15 只是**物理不可能的脏值**（负营收 / 1e14 元量级）⇒ 必须全量看，否则会得出
        #   "口径高度一致、可以放心补"的错误结论。
        try:
            fe_max = FE.execute("select max(period) from income").fetchone()[0]
            _sql = "select code, revenue from income where period=? and revenue is not null"
            _args = [fe_max]
            if a.sample and int(a.sample) > 0:
                _sql += " limit ?"
                _args.append(int(a.sample))
            rows = FE.execute(_sql, tuple(_args)).fetchall()
        except sqlite3.Error as e:
            print("   !! finance_ext.income 不可读：%s" % e)
            return 2
        h1 = "%s-%s-%s" % (fe_max[:4], fe_max[4:6], fe_max[6:8])      # 20260630 → 2026-06-30
        print("   对齐期：finance_ext=%s ↔ finance_report=%s ｜ 对拍 %d 只%s"
              % (fe_max, h1, len(rows), "" if not a.sample else "（--sample 抽样）"))
        ok = bad = 0
        cls = {"A": 0, "B": 0, "C": 0}
        ex = {"A": [], "B": [], "C": []}
        worst = (0.0, "", 0.0, 0.0)
        for code, r_ext in rows:
            bare = code.split(".")[0] if "." in code else code
            try:
                got = FB.execute("select sq_revenue, revenue from finance_report where code=? and period=?",
                                 (bare, h1)).fetchone()
            except sqlite3.Error:
                got = None
            if not got or not got[0] or r_ext <= 0:
                continue
            r_rep = float(got[0]) * YI
            rel = abs(r_rep - r_ext) / abs(r_ext)
            if rel <= 0.01:
                ok += 1
            else:
                bad += 1
                if rel > worst[0]:
                    worst = (rel, code, r_ext, r_rep)
                # ★R670 分类：A 脏值（负/超量级）｜B 量级或口径整倍数差｜C 其它（多为营收口径差异）
                _sq = float(got[0])
                _ratio = r_rep / r_ext if r_ext else 0
                # ★R671：脏值判定要**两列都看** —— 688670/920575 的累计 revenue 本身就是 91 万亿 / 9.1 万亿
                #   （单季显示 12,100 / 79,500 亿），只看 sq 会把它们漏成「B 类量纲差」。
                #   阈值 1e5 亿 = 10 万亿元：A 股任何公司营收都不可能超过它。
                _rev_cum = float(got[1]) if got[1] is not None else None
                _dirty = (_sq < 0 or abs(_sq) > 1e5
                          or (_rev_cum is not None and (_rev_cum < 0 or abs(_rev_cum) > 1e5)))
                if _dirty:
                    cls["A"] += 1
                    if len(ex["A"]) < 3:
                        ex["A"].append((code, r_ext, _sq))
                elif _ratio >= 10 or (0 < _ratio <= 0.1):
                    cls["B"] += 1
                    if len(ex["B"]) < 3:
                        ex["B"].append((code, r_ext, _sq, round(_ratio, 3)))
                else:
                    cls["C"] += 1
                    if len(ex["C"]) < 3:
                        ex["C"].append((code, r_ext, _sq, round(rel * 100, 2)))
        tot = ok + bad
        print("   可比 %d 只：一致(≤1%%) %d ｜ 不一致 %d" % (tot, ok, bad))
        if worst[0]:
            print("   最大偏差 %.2f%% ｜ code=%s ext=%.6g rep=%.6g" % (worst[0] * 100, worst[1], worst[2], worst[3]))
        if tot:
            print("   ⇒ 口径一致率 %.2f%%" % (ok * 100.0 / tot))
        if bad:
            print("   不一致分类：A 脏值（负/超 10 万亿）%d ｜ B 量级或整倍数差（多为金融控股口径差）%d ｜ C 其它（多为营收口径差异）%d"
                  % (cls["A"], cls["B"], cls["C"]))
            for _k in ("A", "B", "C"):
                if ex[_k]:
                    print("     %s 例：%s" % (_k, ex[_k]))
            if cls["A"]:
                print("   ★脏值样例不可能来自「单位换算」（负营收 / 10 万亿元量级）⇒ 补数前必须**质量闸门**："
                      "排除 sq_revenue<0 与 |sq_revenue|>1e5 亿")

        print()
        print("== ③ finance_ext 明细宽度（能补几列）==")
        cols = [r[1] for r in FE.execute("pragma table_info(income)")]
        print("   income 列数 = %d" % len(cols))
        row = FE.execute("select * from income where period=? limit 1", (fe_max,)).fetchone()
        if row:
            print("   样例行（period=%s）非空列 = %d ⇒ ★现有库最多只能补 revenue/net_profit 两列，其余明细仍需外部源"
                  % (fe_max, sum(1 for v in row if v is not None)))
        print()
        print("结论：见 docs/待决清单_20261122.md 行动页 #1（三选项：只补关键字段并标注 / 找明细源 / 改用 finance_report）")
        return 0
    finally:
        FB.close()
        FE.close()


if __name__ == "__main__":
    raise SystemExit(main())
