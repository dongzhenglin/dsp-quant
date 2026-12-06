# -*- coding: utf-8 -*-
r"""scripts/probe_finance_ext_fill.py — ★R673：`finance_ext` 的**列可用性 / 0 充数**普查（只读）

为什么需要（2026-11-27 实测）
------------------------------
`finance_ext.db` 是**一次性迁移**产物（源目录已不存在）。它的"填充率"会骗人：

| 表 | 列数 | 100% 非空 | 全空列 | 说明 |
|---|---|---|---|---|
| `income` | 44 | 20 | **24** | 24 列是**真 NULL**（`operating_revenue` / `cost_of_goods_sold` / `tot_profit` … 全空） |
| `cashflow` | 73 | 70 | 3 | |
| `balance` | 79 | 77 | 2 | |

★但"100% 非空"里混着 **0.0 充数**：`balance.oil_and_gas_assets` 全表 **99.68% 恰好为 0**
（只有 17 家有油气资产）、`productive_bio_assets` 96.94% 为 0、`treasury_stock` 59.8% 为 0。
⇒ **`0` 与「未披露」不可区分**：凡是要"数有多少家真有该科目"或做横截面均值的，
必须用「有效值」（非空 且 ≠0）而不是 `COUNT(col)`。

核心列是健康的（有效值率，period=20260630）：
    income.revenue 99.7% ｜ income.oper_profit 99.7% ｜ balance.tot_assets 100.0%
    balance.tot_liab 100.0% ｜ cashflow.net_cash_flows_oper_act 100.0%

用法：
    .venv\Scripts\python.exe -B -X utf8 scripts\probe_finance_ext_fill.py
    .venv\Scripts\python.exe -B -X utf8 scripts\probe_finance_ext_fill.py --period 20260630 --zero-th 0.95
退出码：0 正常；1 缺库。只读，不写任何东西。
"""
import argparse
import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
DB = BASE / "data" / "cache" / "finance_ext.db"
TABLES = ("income", "cashflow", "balance")


def main() -> int:
    ap = argparse.ArgumentParser(description="finance_ext 列可用性 / 0 充数普查（只读）")
    ap.add_argument("--period", default="20260630")
    ap.add_argument("--zero-th", type=float, default=0.95, help="恰好 0 的占比超过它 ⇒ 判为『0 充数』列")
    a = ap.parse_args()
    if not DB.exists():
        print("!! 缺库：%s" % DB)
        return 1
    con = sqlite3.connect("file:%s?mode=ro" % DB.as_posix(), uri=True, timeout=60)
    try:
        for t in TABLES:
            cols = [r[1] for r in con.execute("pragma table_info(%s)" % t)]
            n = con.execute("select count(*) from %s where period=?" % t, (a.period,)).fetchone()[0]
            if not n:
                print("== %s：period=%s 无行" % (t, a.period))
                continue
            dead, zero_padded, eff = [], [], []
            for col in cols:
                try:
                    nn = con.execute("select count(%s) from %s where period=?" % (col, t),
                                     (a.period,)).fetchone()[0]
                    z = con.execute("select count(*) from %s where period=? and %s=0" % (t, col),
                                    (a.period,)).fetchone()[0]
                except sqlite3.Error:
                    continue
                if nn == 0:
                    dead.append(col)
                elif n and z / float(n) >= a.zero_th:
                    zero_padded.append((col, z * 100.0 / n))
                else:
                    eff.append((col, (nn - z) * 100.0 / n))
            print("== %s（period=%s 行数 %d 列数 %d）==" % (t, a.period, n, len(cols)))
            print("   全空列 %d：%s" % (len(dead), dead))
            print("   ★0 充数列 %d（≥%.0f%% 恰好为 0，0 与『未披露』不可区分）：%s"
                  % (len(zero_padded), a.zero_th * 100,
                     ", ".join("%s %.1f%%" % (c, p) for c, p in zero_padded) or "无"))
            low = sorted(eff, key=lambda x: x[1])[:5]
            print("   有效值率最低 5 列：%s" % ", ".join("%s %.1f%%" % (c, p) for c, p in low))
            print()
        return 0
    finally:
        con.close()


if __name__ == "__main__":
    raise SystemExit(main())
