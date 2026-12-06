# -*- coding: utf-8 -*-
r"""validation/test_audit_false_alarm_fixes.py — ★R722/R723 组：审计 3 个 WARN 与管道红叉的根因

为什么有这一组（2026-11-30 业主两连问）
--------------------------------------
① 「请修复优化的 false 3 个」—— 截图 `数据审计(quick): 健康度 91.2/100（PASS 14/WARN 3/FAIL 0）`。
   三个 WARN 逐个查到是**判据写错**或**可修的数据脏值**：
   · **A4 短数据股票**：14 只 <100 行的票**全是 2026-08~11 上市的新股**（上市两周本来就只有 10~20 行）
     ⇒ 旧判据按"绝对行数"一刀切 = 误报。
   · **C1 OHLC 关系**：唯一 1 行是 `600472.SH 2007-12-26 qfq`（open/high/low=51.82 而 close=49.05、量额全 0）
     ⇒ 那是**停牌填充 bar**，不是真实盘中价。
   · **C4 涨跌幅超限**：消息写"共 8 只"其实是 `LIMIT 8` 截断；真实 5,176 行里 **5,044 行是北交所/新三板**
     （30% 限 / 集合竞价无涨跌停），而判据用**扁平 21%** 判所有板块 ⇒ 主体是假红。
   另查出真脏值：`preclose` 取了**错误基准**（如 600136.SH 2015-12-31：close 62.36、preclose 3.42、
   pct 1723%，而前收 63.07 → 真实 −1.1%、qfq 也 −1.12%），已由 `data/fix_preclose_outliers.py` 修掉。

② 「请核实修复含红色×和感叹号的问题」—— 截图
   `timing: ❌ | age 57.6h | ⚠️ timing 中断 58h（最新 11-27 23:37，阈值 26h）`。
   真因：`timing` 只在**交易日**由 DailyPipeline 产出，周五 23:37 写完、周六周日整链按设计跳过
   ⇒ 每个周一早上墙钟必然 58h，而产物里 `date=2026-11-27` **正好等于最新交易日**。

断言
----
  A1 静态：A4 用"上市满 1 年仍短"的口径（含 `MIN(date)`/`fd <`），且不再按绝对行数一刀切
  A2 静态：C1 的 OHLC 条款挂在 `volume > 0` 上（填充 bar 不算盘中价），价格非正仍无条件
  A3 静态：C4 有**板块阈值**（北交所 30%+11pp）且只看 `adjust='none'`（同一天不再被 qfq/hfq 记 3 次）
  B1 `fix_preclose_outliers.find_candidates` 行为：临时库 3 行（脏 preclose / 真拆股 / 干净）⇒ 只捞脏的
  B2 修复幂等：apply 后同库再 find ⇒ 0 行，且 preclose/pct 被改成前收盘口径
  C1 `pipeline_health._freshness` 四态：墙钟新鲜 / 周末间隔但有数据日 / 数据日落后 / 超 96h 硬上限
  C2 `_artifact_data_date` 只认"数据日"键（date/as_of/trade_date/data_date），不把生成时间 `ts` 当数据日
  C3 实仓：`timing` 当前判为新鲜且给出 note（数据日=最新交易日）
  C4 本组已登记进 validation/README.md

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_audit_false_alarm_fixes.py
"""
import io
import json
import sqlite3
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== R722/R723 组：审计 3 WARN + 管道红叉 ==")
_src = io.open(BASE / "risk" / "data_audit.py", encoding="utf-8-sig").read()

# ── A1/A2/A3 静态 ───────────────────────────────────────────
_a1 = ("上市满 1 年" in _src and "MIN(date) fd" in _src and "fd < ?" in _src
       and "行数 <{self.th['min_rows_per_stock']} 的股票" not in _src)
check("A1 A4 改为「上市满 1 年仍短」口径（不再按绝对行数一刀切）", _a1)

_a2 = ("OR (volume > 0 AND (high < max(open,close)" in _src
       and "open<=0 OR high<=0 OR low<=0 OR close<=0" in _src)
check("A2 C1 的 OHLC 条款挂在 volume>0（填充 bar 豁免），价格非正仍无条件", _a2)

_a3 = ("30.0 + 11.0" in _src and "adjust='none'" in _src and "_lim_for" in _src)
check("A3 C4 有板块阈值（北交所 30%+11pp）且只看 adjust='none'", _a3)

# ── B1/B2 preclose 修复脚本（临时库行为验证） ───────────────
sys.path.insert(0, str(BASE / "data"))
import importlib.util                                                    # noqa: E402
_spec = importlib.util.spec_from_file_location("fix_pre", BASE / "data" / "fix_preclose_outliers.py")
fix_pre = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fix_pre)

_td = Path(tempfile.mkdtemp(prefix="pre_guard_"))
_db = _td / "bars.db"
_con = sqlite3.connect(_db)
_con.execute("""CREATE TABLE daily_bar(code TEXT, date TEXT, adjust TEXT, open REAL, high REAL,
                low REAL, close REAL, preclose REAL, pct_chg REAL, volume REAL)""")
_rows = [
    # (a) 脏 preclose：preclose 2.0、前收 40.0、close 39.2（真实 −2%），pct 由 preclose 推成 +1860%
    ("600136.SH", "2015-12-30", "none", 40.0, 40.5, 39.0, 40.0, 40.0, 0.0, 1000.0),
    ("600136.SH", "2015-12-31", "none", 39.0, 39.5, 39.0, 39.2, 2.0, 1860.0, 1000.0),
    # (b) 真拆股（10 送 20）：preclose=13.3 是除权参考价，close 13.4 vs 前收 40.0 ⇒ 不能改
    ("000776.SZ", "2010-05-06", "none", 40.0, 40.5, 39.0, 40.0, 40.0, 0.0, 1000.0),
    ("000776.SZ", "2010-05-07", "none", 13.4, 13.5, 13.2, 13.4, 13.3, 0.75, 1000.0),
    # (c) 干净行
    ("600000.SH", "2024-01-02", "none", 10.0, 10.2, 9.9, 10.1, 10.0, 1.0, 1000.0),
]
_con.executemany("INSERT INTO daily_bar VALUES (?,?,?,?,?,?,?,?,?,?)", _rows)
_con.commit()
_found = fix_pre.find_candidates(_con)
check("B1 只捞「preclose 口径巨大、前收盘口径正常」的行（真拆股不碰）",
      len(_found) == 1 and _found[0][0] == "600136.SH" and _found[0][1] == "2015-12-31",
      {"found": [(r[0], r[1]) for r in _found]})
with _con:
    for code, d, close, pre, pct, prev, _q, _hq in _found:
        _con.execute("UPDATE daily_bar SET preclose=?, pct_chg=? WHERE code=? AND date=? AND adjust='none'",
                     (prev, (close / prev - 1) * 100, code, d))
_after = _con.execute("SELECT preclose, pct_chg FROM daily_bar WHERE code='600136.SH' AND date='2015-12-31'").fetchone()
_again = fix_pre.find_candidates(_con)
check("B2 修复幂等（复跑 0 行）且 preclose 改成前收盘口径",
      _again == [] and abs(_after[0] - 40.0) < 1e-9 and abs(_after[1] - (-2.0)) < 1e-6,
      {"preclose": _after[0], "pct": round(_after[1], 3), "again": len(_again)})
_con.close()

# ── C1/C2/C3 管道健康 ──────────────────────────────────────
import data.pipeline_health as PH                                        # noqa: E402

_f = PH._freshness
check("C1 _freshness 四态（墙钟新鲜 / 周末+数据日跟上 / 数据日落后 / 超 96h 硬上限）",
      _f(1.0, 26, "2026-11-27", "2026-11-27") == (True, False)
      and _f(58.0, 26, "2026-11-27", "2026-11-27") == (True, True)
      and _f(58.0, 26, "2026-11-20", "2026-11-27") == (False, False)
      # ★反证：数据日再新，墙钟超 96h 也不豁免（防"连续多日不动"被当正常）
      and _f(120.0, 26, "2026-11-27", "2026-11-27") == (False, False))

_tj = _td / "a.json"
_tj.write_text(json.dumps({"ts": "2026-11-30 09:00:00", "date": "2026-11-27"}), encoding="utf-8")
_ta = _td / "b.json"
_ta.write_text(json.dumps({"as_of": "2026-11-26"}), encoding="utf-8")
_tc = _td / "c.json"
_tc.write_text(json.dumps({"ts": "2026-11-30 09:00:00"}), encoding="utf-8")
check("C2 只认「数据日」键（date/as_of），不把生成时间 ts 当数据日",
      PH._artifact_data_date(_tj) == "2026-11-27"
      and PH._artifact_data_date(_ta) == "2026-11-26"
      and PH._artifact_data_date(_tc) is None)

_live = PH.probe()["results"].get("timing") or {}
check("C3 实仓 timing 判为新鲜；墙钟超阈值时给「非交易日间隔」说明（当日已刷新则豁免）",
      bool(_live.get("ok"))
      and ((_live.get("age_h") or 0) <= 26 or "非交易日间隔" in (_live.get("note") or "")),
      {"ok": _live.get("ok"), "age_h": _live.get("age_h"), "note": _live.get("note")})

# ── 登记 ───────────────────────────────────────────────────
_rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("C4 本组已登记进 validation/README.md", "test_audit_false_alarm_fixes.py" in _rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    print("FAIL 项：")
    for _f_ in FAILS:
        print("  - " + _f_)
sys.exit(0 if not FAILS else 1)
