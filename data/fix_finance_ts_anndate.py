# -*- coding: utf-8 -*-
"""data/fix_finance_ts_anndate.py — 修复 `finance_ts.db::financials_ts` 的**年报公告日错位**（★2026-10-02）。

问题（独立复核发现、并经本脚本作者二次独立验证）：
  · **年报**行的 `ann_date` 是**下一期**的公告日 → 晚约 1 年（look-behind），实测 **82.6% 的年报行错位**
    （可比 52,015 行中仅 9,035 行正确）。样例 600519：`end_date=2024-12-31` 的 ann_date=2026-04-17，
    而真实的 FY2024 年报公告日是 2025-04-03。
  · **季报**基本正常（可比 144,915 行中 96.0% 相同）。
  · 另有哨兵/空值：`ann_date=''`（372 行）、`ann_date='1900-01-01'`（78 行）→ 排序时会排到最早，构成**前视**。
  · 影响：任何用 `ann_date` 做 PIT 的**年报类**因子都不可信（季报不受影响）。

修复口径（**不猜、不整列下移**）：
  1. **年报行**：用 `finance_ext.db::income.ann_date`（东财 datacenter 的 NOTICE_DATE）**按 (code, 报告期) 直采**替换；
     该源覆盖 2016+，故只有能关联上的年报行会被修（其余保持原值并在报告中列出）。
  2. **哨兵/空值**：一律置为 **NULL**（"公告日未知"）——**绝不用报告期回填**（那正是前视来源）。
  3. **季报行不动**（96% 已一致，剩余差异属不同端点约定，未证伪，不擅改）。
  4. 幂等：所有改动写入审计表 `financials_ts_anndate_audit(code, period, old_ann, new_ann, method, at)`；
     备份表 `financials_ts_anndate_bak` 保存全部原始 (code, end_date, ann_date) 供回滚。

用法：
    python data/fix_finance_ts_anndate.py            # 演练（默认，不写）
    python data/fix_finance_ts_anndate.py --apply    # 真修
"""
from __future__ import annotations

import argparse
import sqlite3
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
TS_DB = BASE / "data" / "cache" / "finance_ts.db"
EXT_DB = BASE / "data" / "cache" / "finance_ext.db"
SENTINELS = ("", "1900-01-01", "19000101")
ANNUAL = "%-12-31"


def main() -> int:
    ap = argparse.ArgumentParser(description="修复 financials_ts 年报公告日错位 / 哨兵值")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--derive-pre2016", action="store_true",
                    help="★第二批（严格推导）：仅对 finance_ext **未覆盖**的年报行，用上一期存的公告日推导"
                         "（错位机制 ann(FY_n)=实际ann(FY_{n+1}) ⇒ 实际ann(FY_n)=上一期存的值）。"
                         "三重守卫：①该报告期在 finance_ext 无对应行（绝不覆盖权威源）②上一期必须正好是前一年"
                         "（防「断年」把前前年当上一期）③值须落在本报告期后 30-150 天。"
                         "改动记为 method='derived_no_authority'，可用备份表回滚。"
                         "⚠ 早期宽松版曾因断年写错 6,347 行、且覆盖过权威源，已废弃 —— 勿再实现宽松版。")
    args = ap.parse_args()

    con = sqlite3.connect(str(TS_DB), timeout=300)
    con.execute("PRAGMA busy_timeout=300000")
    con.execute("ATTACH DATABASE ? AS x", (str(EXT_DB),))
    try:
        tot = con.execute("SELECT COUNT(*) FROM financials_ts").fetchone()[0]
        print("[现状] financials_ts 行=%d" % tot)

        # ---- ① 待修：年报行 + 能关联到 finance_ext 的正确公告日（且与现值不同）
        # ★合理性守卫：年报法定披露窗口 = 报告期后 30~120 天（A股年报最晚 4/30）。
        #   只接受落在窗口内的 ext 值，避免用另一个源的脏值把数据改坏。
        fix_annual = con.execute("""
            SELECT t.code, replace(t.end_date,'-','') AS p, t.ann_date, e.ann_date
            FROM financials_ts t JOIN x.income e
              ON e.code=t.code AND e.period=replace(t.end_date,'-','')
            WHERE t.end_date LIKE ? AND t.ann_date <> '' AND e.ann_date <> ''
              AND replace(t.ann_date,'-','') <> e.ann_date
              AND julianday(substr(e.ann_date,1,4)||'-'||substr(e.ann_date,5,2)||'-'||substr(e.ann_date,7,2))
                  - julianday(t.end_date) BETWEEN 30 AND 120""", (ANNUAL,)).fetchall()
        print("[① 年报错位] 可直采修正 = %d 行（关联上的年报行 %d）"
              % (len(fix_annual),
                 con.execute("""SELECT COUNT(*) FROM financials_ts t JOIN x.income e
                     ON e.code=t.code AND e.period=replace(t.end_date,'-','')
                     WHERE t.end_date LIKE ?""", (ANNUAL,)).fetchone()[0]))

        # ---- ② 待清：空串 / 哨兵值
        sent = con.execute("SELECT COUNT(*) FROM financials_ts WHERE ann_date IN ('','1900-01-01','19000101')"
                           ).fetchone()[0]
        print("[② 哨兵/空值] 置 NULL = %d 行（排序时会排最早 → 前视）" % sent)

        # ---- ③ 年报里"错位但关联不上"的（多为 2016 前）→ 只报不改
        orphan = con.execute("""
            SELECT COUNT(*) FROM financials_ts t
            WHERE t.end_date LIKE ? AND t.ann_date <> ''
              AND NOT EXISTS (SELECT 1 FROM x.income e
                              WHERE e.code=t.code AND e.period=replace(t.end_date,'-',''))""",
                             (ANNUAL,)).fetchone()[0]
        print("[③ 无法直采] 年报行 %d 行（多为 2016 前，finance_ext 未覆盖）→ **保持原值**，仅在报告中列出" % orphan)

        # ---- ④ 第二批（严格推导）：**仅限 ext 未覆盖**的年报行
        derive = []
        if args.derive_pre2016:
            allrows = con.execute("""SELECT code, replace(end_date,'-','') p, end_date, ann_date
                FROM financials_ts WHERE end_date LIKE ? ORDER BY code, end_date""", (ANNUAL,)).fetchall()
            uncovered = con.execute("""SELECT t.code, replace(t.end_date,'-','')
                FROM financials_ts t WHERE t.end_date LIKE ?
                  AND NOT EXISTS (SELECT 1 FROM x.income e
                                  WHERE e.code=t.code AND e.period=replace(t.end_date,'-',''))""",
                                   (ANNUAL,)).fetchall()
            target = {(c, p) for c, p in uncovered}
            by_code: dict = {}
            for code, p, ed, ann in allrows:
                by_code.setdefault(code, []).append((p, ed, ann))
            for code, seq in by_code.items():
                for i in range(1, len(seq)):
                    p, ed, ann = seq[i]
                    if (code, p) not in target:                       # ① 不覆盖有权威源的报告期
                        continue
                    prev_p = seq[i - 1][0]
                    prev_ann = seq[i - 1][2]
                    if prev_p != str(int(p[:4]) - 1) + "1231":        # ② 上一期必须正好是前一年（防断年）
                        continue
                    if not prev_ann:
                        continue
                    try:
                        gap = con.execute("SELECT julianday(?) - julianday(?)",
                                          (str(prev_ann)[:10], ed)).fetchone()[0]
                    except Exception:                                  # noqa: BLE001
                        continue
                    if gap is not None and 30 <= gap <= 150 and str(prev_ann)[:10] != str(ann)[:10]:
                        derive.append((code, p, ann, str(prev_ann)[:10]))
            print("[④ 严格推导] 可修 = %d 行（仅 ext 未覆盖 + 上一期正好前一年 + 落窗 30-150 天）" % len(derive))

        if not args.apply:
            print("\n（演练：未做任何修改。确认后加 --apply）")
            return 0

        # ---- 备份（幂等：已存在则不再覆盖，保护原始值）
        has = con.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='financials_ts_anndate_bak'"
                          ).fetchone()[0]
        if not has:
            con.execute("CREATE TABLE financials_ts_anndate_bak AS SELECT code, end_date, ann_date FROM financials_ts")
            con.commit()
            print("[备份] financials_ts_anndate_bak = %d 行" % con.execute(
                "SELECT COUNT(*) FROM financials_ts_anndate_bak").fetchone()[0])
        else:
            print("[备份] 已存在，跳过（保护原始备份）")

        con.execute("""CREATE TABLE IF NOT EXISTS financials_ts_anndate_audit(
            code TEXT, period TEXT, old_ann TEXT, new_ann TEXT, method TEXT, at TEXT)""")
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        # ① 逐行 UPDATE（用 (code, end_date) 定位；审计留痕）
        n1 = 0
        for code, p, old, new in fix_annual:
            newf = "%s-%s-%s" % (new[:4], new[4:6], new[6:8])
            con.execute("UPDATE financials_ts SET ann_date=? WHERE code=? AND replace(end_date,'-','')=?",
                        (newf, code, p))
            con.execute("INSERT INTO financials_ts_anndate_audit VALUES (?,?,?,?,?,?)",
                        (code, p, old, newf, "ext_direct", now))
            n1 += 1
        # ② 哨兵 → NULL
        n2 = con.execute("UPDATE financials_ts SET ann_date=NULL WHERE ann_date IN ('','1900-01-01','19000101')"
                         ).rowcount
        con.execute("INSERT INTO financials_ts_anndate_audit VALUES ('*','*','sentinel','NULL','sentinel_to_null',?)",
                    (now,))
        con.commit()
        print("[执行] 年报直采修正 %d 行；哨兵置 NULL %d 行" % (n1, n2))

        # ④ 推导法（可选，pre-2016）
        n3 = 0
        if args.derive_pre2016 and derive:
            for code, p, old, new in derive:
                con.execute("UPDATE financials_ts SET ann_date=? WHERE code=? AND replace(end_date,'-','')=?",
                            (new, code, p))
                con.execute("INSERT INTO financials_ts_anndate_audit VALUES (?,?,?,?,?,?)",
                            (code, p, old, new, "derived_prev_period", now))
                n3 += 1
            con.commit()
            print("[执行] 推导法修正 %d 行（method=derived_prev_period，可审计/可回滚）" % n3)

        # ---- 复验
        left = con.execute("""SELECT COUNT(*) FROM financials_ts t JOIN x.income e
              ON e.code=t.code AND e.period=replace(t.end_date,'-','')
            WHERE t.end_date LIKE ? AND t.ann_date IS NOT NULL AND e.ann_date <> ''
              AND replace(t.ann_date,'-','') <> e.ann_date""", (ANNUAL,)).fetchone()[0]
        print("[复验] 年报行与 finance_ext 仍不一致 = %d 行（修复前为 %d）" % (left, len(fix_annual)))
        print("[复验] 哨兵/空值剩余 = %d 行" % con.execute(
            "SELECT COUNT(*) FROM financials_ts WHERE ann_date IN ('','1900-01-01','19000101')").fetchone()[0])
        print("[回滚] UPDATE financials_ts SET ann_date=(SELECT b.ann_date FROM financials_ts_anndate_bak b "
              "WHERE b.code=financials_ts.code AND b.end_date=financials_ts.end_date);")
        return 0
    finally:
        con.close()


if __name__ == "__main__":
    raise SystemExit(main())
