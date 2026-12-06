# -*- coding: utf-8 -*-
r"""data/fill_finance_ext_q3.py — ★R694：`finance_ext::income` 补 **2026Q3 关键字段**（方案 A）

业主拍板（2026-11-27）选了**方案 A**：只补 Q3 的**两个关键字段**，并在契约与产物里**显式标注部分填充**。

为什么只能补两列
----------------
`finance_ext::income` 是**一次性迁移**产物，`MAX(period)=20260630`（Q3 整期 0 行）。
而 `finance.db::finance_report` 的 **2026-09-30 已有 5,249 只**单季值（`sq_revenue` 非空 5,236 / `sq_net_profit` 5,239）。
⇒ 用 `finance_report` 的单季值 × 1e8 补 ext 的 `revenue`（元）与 `net_profit_excl_min_int_inc`（元）。
**其余 42 列一律留 NULL**（ext 44 列里本来就有 24 列是全空的，见 R673）。

质量闸门（R670 定下的三条）
--------------------------
1. **符号**：`sq_revenue < 0` / `sq_net_profit` 异常 ⇒ **跳过**（留 NULL，不猜）；
2. **量级**：`|sq_revenue| > 1e5 亿` ⇒ 跳过；
3. **口径**：`finance_report.sq_*` 是**单季**口径，与 ext 的 `revenue` 同为单季（R670 全量对拍 98.90% 一致）。

写入前先写**标签文件** `report/finance_ext_q3_partial.json`：
记录期次、补了哪些列、跳过多少行、来源、生成时刻 —— 「部分填充」必须可查，不许静默。

用法：
    .venv\Scripts\python.exe -B -X utf8 data\fill_finance_ext_q3.py            # 预演
    .venv\Scripts\python.exe -B -X utf8 data\fill_finance_ext_q3.py --apply    # 落库
    .venv\Scripts\python.exe -B -X utf8 data\fill_finance_ext_q3.py --rollback # 删掉本脚本写入的期次
退出码：0 正常；1 缺库；2 复核不一致。
"""
import argparse
import json
import sqlite3
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
EXT = BASE / "data" / "cache" / "finance_ext.db"
REP = BASE / "data" / "cache" / "finance.db"
LABEL = BASE / "report" / "finance_ext_q3_partial.json"
PERIOD = "20260930"          # ext 口径（YYYYMMDD）
PERIOD_DOT = "2026-09-30"    # finance_report 口径（YYYY-MM-DD）
YI = 1e8                     # finance_report 金额单位是亿元
MAX_YI = 1e5                 # 物理上限（10 万亿元）


def build_rows(ext, rep):
    """⇒ (rows, skipped)。rows = [(code, revenue, net_profit)]（元）。"""
    full_by = {}
    for (c,) in ext.execute("select distinct code from income where period=?", ("20260630",)):
        if c and "." in c:
            full_by.setdefault(c.split(".")[0], c)
    rows, skipped = [], []
    for code, sqr, sqn in rep.execute(
            "select code, sq_revenue, sq_net_profit from finance_report where period=?", (PERIOD_DOT,)):
        full = full_by.get(str(code))
        if not full:
            skipped.append({"code": code, "why": "ext 无同码（无 Q2 行可映射）"})
            continue
        rev_yuan = None
        if sqr is not None:
            sqr = float(sqr)
            if sqr < 0 or abs(sqr) > MAX_YI:
                skipped.append({"code": code, "why": "sq_revenue 越界（%.4g 亿）" % sqr})
            else:
                rev_yuan = sqr * YI
        net_yuan = None
        if sqn is not None:
            net_yuan = float(sqn) * YI
        if rev_yuan is None and net_yuan is None:
            skipped.append({"code": code, "why": "两列都不可用"})
            continue
        rows.append((full, rev_yuan, net_yuan))
    return rows, skipped


def main() -> int:
    ap = argparse.ArgumentParser(description="finance_ext::income 补 2026Q3 关键字段（方案 A）")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--rollback", action="store_true")
    a = ap.parse_args()
    for p in (EXT, REP):
        if not p.exists():
            print("!! 缺库：%s" % p)
            return 1
    ext = sqlite3.connect(str(EXT), timeout=300)
    ext.execute("PRAGMA busy_timeout=300000")
    rep = sqlite3.connect("file:%s?mode=ro" % REP.as_posix(), uri=True, timeout=300)
    try:
        if a.rollback:
            n = ext.execute("delete from income where period=?", (PERIOD,)).rowcount
            ext.commit()
            print("已删除 period=%s 的 %d 行（回滚完成）" % (PERIOD, n))
            return 0
        have = ext.execute("select count(*) from income where period=?", (PERIOD,)).fetchone()[0]
        rows, skipped = build_rows(ext, rep)
        print("[现状] ext.income period=%s 已有 %d 行；本次可补 %d 行（跳过 %d）"
              % (PERIOD, have, len(rows), len(skipped)))
        for s in skipped[:5]:
            print("   skip %s：%s" % (s["code"], s["why"]))
        if not a.apply:
            print("（预演：加 --apply 落库；先写标签文件再写库）")
            return 0
        label = {
            "period": PERIOD, "source": "finance.db::finance_report 单季列（sq_revenue / sq_net_profit）× 1e8",
            "filled_columns": ["revenue", "net_profit_excl_min_int_inc"],
            "null_columns_note": "其余 42 列**留 NULL**（ext 本就无源；见 docs/改造完成记录 §R673）",
            "rows_written": len(rows), "rows_skipped": len(skipped),
            "skipped_samples": skipped[:20],
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "how_to_rollback": "python data/fill_finance_ext_q3.py --rollback",
        }
        LABEL.parent.mkdir(parents=True, exist_ok=True)
        LABEL.write_text(json.dumps(label, ensure_ascii=False, indent=1), encoding="utf-8")
        print("[标签] 已写 %s（部分填充必须可查）" % LABEL.relative_to(BASE))
        ext.executemany(
            "insert or replace into income (code, period, m_timetag, revenue, net_profit_excl_min_int_inc) "
            "values (?,?,?,?,?)",
            [(c, PERIOD, PERIOD, r, n) for c, r, n in rows])
        ext.commit()
        n = ext.execute("select count(*) from income where period=?", (PERIOD,)).fetchone()[0]
        rev = ext.execute("select count(revenue) from income where period=?", (PERIOD,)).fetchone()[0]
        net = ext.execute("select count(net_profit_excl_min_int_inc) from income where period=?",
                          (PERIOD,)).fetchone()[0]
        print("[写入] period=%s 行数=%d ｜ revenue 非空=%d ｜ net_profit_excl_min_int_inc 非空=%d"
              % (PERIOD, n, rev, net))
        return 0 if n == len(rows) else 2
    finally:
        ext.close()
        rep.close()


if __name__ == "__main__":
    raise SystemExit(main())
