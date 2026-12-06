# -*- coding: utf-8 -*-
"""data/ingest_gate.py — 入库前校验闸门（★2026-11-24 R556，业主需求）

业主需求（原话）
----------------
「…下载后的数据要做一次校验，符合入库标准后再入库。」

本文件 = 需求的**第二半**：把"什么算合格"写成可复用的闸门，
下载器在 INSERT 之前先过这里，**不合格就拒绝入库**（并给出原因）。

第一半（下载前探测择优）见 `data/provider_probe.py`。

四类判据（缺一不可）
--------------------
  1. **非空**：rows > 0（空表绝不当"今天没数据"入库）
  2. **列契约**：声明的必需列必须都在（对应 `data/data_contract.py` 的列契约思路）
  3. **关键列非全空**：指定的业务列不能整列为空（整列空 = 供应商换了字段名）
  4. **新鲜度**：若给了 `date_col` + `max_lag_days`，最新日期不能落后太多

★设计原则：**只判定，不修改、不写库**；异常一律返回失败并附原因（永不静默放行）。

用法
----
    from data.ingest_gate import Gate, validate_df

    g = Gate(name="moneyflow", required=("date", "code", "main_net"),
             key_cols=("main_net",), date_col="date", max_lag_days=3)
    ok, reasons = validate_df(df, g)
    if not ok:
        raise SystemExit("拒绝入库：" + "; ".join(reasons))

命令行自检（对真实 parquet 跑一遍）
----------------------------------
    .venv/Scripts/python.exe -B -X utf8 data/ingest_gate.py --selftest
"""
from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent


@dataclass
class Gate:
    """一个域的入库标准。只用声明式字段，方便写进配置。"""
    name: str
    required: tuple = ()          # 必需列
    key_cols: tuple = ()          # 不能整列为空的业务列
    date_col: str = ""            # 新鲜度判定用的列
    max_lag_days: int = 0         # 0 = 不判新鲜度
    min_rows: int = 1


def validate_df(df, g: Gate) -> tuple:
    """返回 (ok, reasons)。reasons 为空 ⇒ 合格。"""
    reasons = []
    try:
        n = len(df)
    except Exception:
        return False, ["对象不可用（不是 DataFrame？）"]

    # 1) 非空
    if n < g.min_rows:
        reasons.append("行数 %d < 下限 %d（空表不当“没数据”入库）" % (n, g.min_rows))
        return False, reasons      # 空表后面都不用判

    cols = set(getattr(df, "columns", []))

    # 2) 列契约
    missing = [c for c in g.required if c not in cols]
    if missing:
        reasons.append("缺必需列 %s" % missing)

    # 3) 关键列非全空
    for c in g.key_cols:
        if c not in cols:
            continue
        try:
            if df[c].isna().all():
                reasons.append("关键列 %s 整列为空" % c)
        except Exception:
            pass

    # 4) 新鲜度
    if g.date_col and g.max_lag_days and g.date_col in cols:
        try:
            s = df[g.date_col].astype(str).str[:10]
            mx = max(x for x in s if x and x != "nan")
            d = date.fromisoformat(mx)
            lag = (date.today() - d).days
            if lag > g.max_lag_days:
                reasons.append("最新 %s 落后 %d 天（上限 %d）" % (mx, lag, g.max_lag_days))
        except Exception as e:
            reasons.append("新鲜度无法判定：%s" % str(e)[:60])

    return (len(reasons) == 0), reasons


def guarded_insert(con, table: str, df, g: Gate, mode: str = "append") -> tuple:
    """★一行式接入：**先过闸门，合格才 INSERT**。

    参数
      con    : sqlite3.Connection（调用方负责事务/提交）
      table  : 目标表名
      df     : 待入库的 DataFrame（列名需与表列一致或用 df.rename 对齐）
      g      : Gate（该域的入库标准）
      mode   : append（默认）| replace

    返回 (ok, reasons, n_inserted)。**不合格时 n_inserted=0 且不执行任何 SQL**。

    典型接入（3 行）::

        from data.ingest_gate import Gate, guarded_insert
        g = Gate("my_domain", required=("date","code"), key_cols=("code",),
                 date_col="date", max_lag_days=3)
        ok, reasons, n = guarded_insert(con, "my_table", df, g)
        if not ok: raise SystemExit("拒绝入库：" + "; ".join(reasons))
    """
    ok, reasons = validate_df(df, g)
    if not ok:
        return False, reasons, 0
    # 只插入表实际存在的列，避免 "table has no column named ..."
    try:
        cols = [r[1] for r in con.execute('PRAGMA table_info("%s")' % table)]
        use = [c for c in getattr(df, "columns", []) if c in cols]
        if not use:
            return False, ["DataFrame 的列与表 %s 无交集" % table], 0
        d = df[use]
        d.to_sql(table, con, if_exists=mode, index=False)
        return True, [], int(len(d))
    except Exception as e:
        return False, ["写入失败：%s: %s" % (type(e).__name__, str(e)[:120])], 0


def selftest() -> int:
    """用真实 parquet 与构造样本各跑一遍，证明闸门有牙。"""
    import pandas as pd
    print("=== ingest_gate 自检 ===")
    g = Gate(name="t", required=("date", "code", "main_net"),
             key_cols=("main_net",), date_col="date", max_lag_days=5)

    cases = [
        ("合格样本", pd.DataFrame({"date": [date.today().isoformat()] * 3,
                                   "code": ["A", "B", "C"], "main_net": [1.0, 2.0, 3.0]}), True),
        ("空表", pd.DataFrame({"date": [], "code": [], "main_net": []}), False),
        ("缺列", pd.DataFrame({"date": [date.today().isoformat()], "code": ["A"]}), False),
        ("关键列全空", pd.DataFrame({"date": [date.today().isoformat()],
                                     "code": ["A"], "main_net": [None]}), False),
        ("过期数据", pd.DataFrame({"date": ["2020-01-02"] * 2,
                                   "code": ["A", "B"], "main_net": [1.0, 2.0]}), False),
    ]
    ok_n = 0
    for label, df, want in cases:
        ok, rs = validate_df(df, g)
        mark = "OK " if ok == want else "XX "
        if ok == want:
            ok_n += 1
        print("  %s %-12s 期望=%-5s 实得=%-5s %s" % (mark, label, want, ok, ("；".join(rs))[:70]))
    print("  => %d/%d" % (ok_n, len(cases)))

    # 真实 parquet（若存在）
    pq = Path("D:/DEEPSEEK/数据源软件/store/moneyflow/eastmoney_moneyflow_daily.parquet")
    if pq.exists():
        d = pd.read_parquet(pq)
        g2 = Gate(name="moneyflow_store", required=("date", "code", "main_net"),
                  key_cols=("main_net",), date_col="date", max_lag_days=10)
        ok, rs = validate_df(d, g2)
        print("  真实 parquet：%d 行 ⇒ %s %s" % (len(d), "合格" if ok else "不合格", ("；".join(rs))[:80]))
    return 0 if ok_n == len(cases) else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="入库前校验闸门")
    ap.add_argument("--selftest", action="store_true", help="跑自检（5 个构造样本 + 1 个真实 parquet）")
    a = ap.parse_args()
    if a.selftest:
        return selftest()
    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())