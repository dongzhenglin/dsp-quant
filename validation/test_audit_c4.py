# -*- coding: utf-8 -*-
r"""validation/test_audit_c4.py — ★2026-12-02 R734：数据审计 C4（涨跌幅超限）清零守卫

背景
----
2026-12-02 07:08 审计 97.1（17 项：16 PASS / 1 WARN），唯一 WARN = C4「按板块限价+11pp 后仍超限 55 行」。
根因分三类：preclose 取错基准（40）/ qfq 可佐证的除权日（11）/ qfq 未重锚而 hfq 正确（3）/
真实事件（1，000564 重整缩股）。修复脚本 `data/fix_preclose_c4.py` 已改 54 行 + 登记 2 条事件，
2026-12-02 08:34 审计 **100.0（17/17 PASS，C4 0 行未登记）**。

断言
----
A1 最新审计报告存在且 C4 = PASS、detail 含「0 行未登记异常」
A2 最新审计 health ≥ 99.0（用户口径：健康度）
B1 修复备份 CSV 存在（logs/fix_preclose_c4_*.csv），逐行回查仍等于修复值（证明真落库、非只改报告）
B2 备份行数 ≥50（54 行修复）
C1 params.yaml `data_audit.c4_registered_events` 格式合法（code@date: 理由），且含 000776/000564
D1 接线：`data/fix_preclose_c4.py` 存在；`data_audit` 默认登记表仍保留 000776（防被 params 覆盖丢失）

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_audit_c4.py
"""
import csv
import glob
import json
import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS, SKIPS = [], [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def skip(name, why):
    SKIPS.append(name)
    print("  --  " + name + "（SKIP: " + str(why) + "）")


print("== 数据审计 C4 清零守卫 ==")

print("-- A 最新审计报告 --")
reps = sorted((BASE / "report").glob("data_audit_report_*.json"), key=lambda p: p.stat().st_mtime)
if not reps:
    skip("A1 最新审计报告", "report/ 无 data_audit_report_*.json")
    skip("A2 健康度", "同上")
else:
    d = json.loads(reps[-1].read_text(encoding="utf-8"))
    c4 = next((i for i in d.get("items", []) if i.get("id") == "C4"), {})
    check("A1 最新报告 C4 = PASS 且 0 行未登记",
          c4.get("status") == "PASS" and "0 行未登记异常" in str(c4.get("detail", "")),
          "%s ｜ %s" % (reps[-1].name, str(c4.get("detail", ""))[:130]))
    check("A2 health ≥ 99.0", float(d.get("health", 0)) >= 99.0,
          "health=%s（%s PASS/%s WARN/%s FAIL）" % (d.get("health"), d.get("n_pass"),
                                                    d.get("n_warn"), d.get("n_fail")))

print("-- B 修复落库回查 --")
baks = sorted(glob.glob(str(BASE / "logs" / "fix_preclose_c4_*.csv")))
if not baks:
    skip("B1 备份 CSV 回查", "logs/fix_preclose_c4_*.csv 不存在")
    skip("B2 修复行数", "同上")
else:
    bak = baks[-1]
    with open(bak, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    con = sqlite3.connect("file:%s?mode=ro" % (BASE / "data" / "cache" / "bars.db").as_posix(), uri=True)
    bad = 0
    for r in rows:
        got = con.execute("SELECT preclose,pct_chg FROM daily_bar WHERE code=? AND date=? AND adjust='none'",
                          (r["code"], r["date"])).fetchone()
        if not got or abs(float(got[0]) - float(r["new_preclose"])) > 1e-4 \
                or abs(float(got[1]) - float(r["new_pct"])) > 1e-3:
            bad += 1
    con.close()
    check("B1 备份逐行回查（preclose/pct 仍等于修复值）", bad == 0,
          "rows=%d bad=%d ｜ %s" % (len(rows), bad, Path(bak).name))
    check("B2 修复行数 ≥50", len(rows) >= 50, len(rows))

print("-- C 事件登记 --")
try:
    import yaml
    cfg = yaml.safe_load((BASE / "config" / "params.yaml").read_text(encoding="utf-8")) or {}
    reg = ((cfg.get("data_audit") or {}).get("c4_registered_events") or [])
    ok_fmt = len(reg) >= 2 and all("@" in str(x) and ":" in str(x) for x in reg)
    keys = {str(x).partition(":")[0].strip() for x in reg}
    check("C1 登记表格式合法且含 000776/000564", ok_fmt and
          "000776.SZ@2010-05-07" in keys and "000564.SZ@2021-12-31" in keys,
          "n=%d keys=%s" % (len(reg), sorted(keys)))
except Exception as e:                                  # noqa: BLE001
    check("C1 登记表格式", False, str(e)[:120])

print("-- D 接线 --")
check("D1 修复脚本存在", (BASE / "data" / "fix_preclose_c4.py").exists())
_src = (BASE / "risk" / "data_audit.py").read_text(encoding="utf-8", errors="ignore")
check("D2 审计默认登记表仍保留 000776（防被 params 覆盖丢失）",
      "000776.SZ@2010-05-07" in _src)

print()
print("=" * 64)
print("PASS %d / FAIL %d / SKIP %d" % (len(PASSES), len(FAILS), len(SKIPS)))
for f in FAILS:
    print("   XX " + f)
sys.exit(1 if FAILS else 0)
