# -*- coding: utf-8 -*-
r"""validation/test_finance_report_quality.py — ★R671：`finance_report` 的**脏值登记闸门**

为什么有这一组（R670/R671 实测，2026-11-27）
------------------------------------------
`finance.db::finance_report` 是「累计 + 单季」两套口径的财报表（`revenue`/`sq_revenue` 等），
R668/R670 想用它给 `finance_ext` 补 Q3。但全量普查发现它有**量纲级脏值**：

| 期 | 行数 | 脏值行（`revenue`/`sq_revenue` <0 或 >1e5 亿） |
|---|---|---|
| 2026-03-31 | 5,597 | **20** |
| 2026-06-30 | 5,721 | **56** |
| 2026-09-30 | 5,249 | **5** |

典型：`002776` 的 `revenue` = **9,906,400 亿**（= 9.9e14 元）、`002343` 的 `sq_revenue` = **-2,474,999 亿**（负营收）、
`688670` 的累计 = **910,900 亿**。★这些**不可能**是"单位换算"（A 股最大营收 ~3 万亿 = 30,000 亿），
是 `akshare_ths` 源侧的解析/量纲错误。Q3（源 `eastmoney`）明显干净（脏值 5 行、`revenue` 零异常）。

★本组**不改数据**（源侧问题属另一轮），只做两件事：
  ① 把"已知脏值规模"**登记成上界**，任何增长立刻红（防"越来越脏还不知道"）；
  ② 若某期脏值**低于**登记值 ⇒ 出声提示"可下调"（自缩，但不强制）。

判据：
  A1 反证：合成计数超上界必须被检出、低于上界不算错
  B1 已登记各期的脏值行数 **≤ 登记上界**
  B2 脏值**低于**上界时**出声**（不判红，提示可下调）
  B3 出声：列出未登记的新期（季度会新开一期；未登记不判红，但必须看见）

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_finance_report_quality.py
"""
import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
DB = BASE / "data" / "cache" / "finance.db"
# 期 → 已登记的脏值行数上界（★R672 修完存量后实测：各期 0）
REGISTERED = {
    "2026-03-31": 0,
    "2026-06-30": 0,
    "2026-09-30": 0,
}
# ★R672：脏值判据**收紧到"物理不可能"**——
#   · `revenue < 0`（累计营收不可能为负）⇒ 脏；
#   · 四个金额列 `|v| > 1e5 亿`（10 万亿元）⇒ 脏；
#   · ★**负的单季/净利是合法的**（亏损季、重述导致"本期累计 < 上期累计"）⇒ 不判脏。
#     实测 601628（中国人寿）2026Q3 单季 −664.95 亿是真事（投资收益拖累），不是数据错误。
DIRTY_SQL = ("revenue < 0 or abs(revenue) > 1e5 or abs(sq_revenue) > 1e5 "
             "or abs(net_profit) > 1e5 or abs(sq_net_profit) > 1e5")
# 全历史「负营收」行数上界（源侧 akshare_ths 的零星负营收，42 行，2020~2025 各期 1~2 行）
NEG_REV_TOTAL = 42
# ★R675：同比列「物理不可能」值的登记上界（|yoy| > 1e3 = 10 万%，A 股不可能）。
#   R672 修好单季**水平值**后，同比列仍是用脏值算的（脏÷干净 ⇒ 放大 1e8 倍）：
#   实测 sq_net_yoy 需修 **21,648** 行、sq_rev_yoy 同批（dump _tmp/finance_yoy_fix_20261127_010555.json）。
#   重算后仍有 66 / 14 行 |yoy|>1e3 —— ★那是**真实的微小基数反转**（如 2 万元净利 → 3,000 万元），
#   不是脏值 ⇒ 登记成上界，涨了才红。
YOY_IMPOSSIBLE = {"sq_net_yoy": 66, "sq_rev_yoy": 14}
YOY_TH = 1e3
PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def compare(actual, ceiling):
    """纯函数：返回 (是否超标, 是否可下调)。"""
    return (actual > ceiling, actual < ceiling)


print("== R671 组：finance_report 脏值登记闸门 ==")
print("  规则：revenue 或 sq_revenue < 0 或 > 1e5 亿（=10 万亿元，A 股任何公司都不可能）")
print("-- A 反证 --")
check("A1 ★反证：超上界必判红、低于上界不判红且提示可下调",
      compare(21, 20) == (True, False) and compare(20, 20) == (False, False)
      and compare(3, 20) == (False, True))

print("-- B 实测 --")
if not DB.exists():
    print("  [SKIP] finance.db 不存在")
else:
    con = sqlite3.connect("file:%s?mode=ro" % DB.as_posix(), uri=True, timeout=30)
    try:
        rows = {}
        for per, ceil in sorted(REGISTERED.items()):
            n = con.execute("select count(*) from finance_report where period=? and " + DIRTY_SQL,
                            (per,)).fetchone()[0]
            rows[per] = (n, ceil)
        bad = [(p, n, c) for p, (n, c) in rows.items() if n > c]
        check("B1 已登记各期脏值行数 ≤ 登记上界", not bad,
              "｜".join("%s %d/%d" % (p, n, c) for p, (n, c) in sorted(rows.items())))
        _low = [(p, n, c) for p, (n, c) in rows.items() if n < c]
        if _low:
            print("  ℹ️ 可下调登记值（实测低于上界，别让闸门越用越宽）：%s"
                  % ", ".join("%s %d<%d" % (p, n, c) for p, n, c in _low))
        else:
            print("  ℹ️ 各期脏值都恰好等于登记上界（无新增、也无可下调）")
        # B3：登记表必须是**真实存在的期**（防过期登记；新期只出声，不判红 —— 季度会自然新开一期）
        _periods = [r[0] for r in con.execute(
            "select distinct period from finance_report where period >= '2026-01-01' order by period")]
        _ghost = [p for p in REGISTERED if p not in _periods]
        check("B3 登记表里的每个期都真实存在于表中（防过期登记）", not _ghost,
              "幽灵期：%s ｜ 表内期：%s" % (_ghost if _ghost else "无", _periods))
        _new = [p for p in _periods if p not in REGISTERED]
        if _new:
            print("  ℹ️ 未登记的新期（下一轮按实测登记上界）：%s" % _new)
        # B4：全历史负营收 ≤ 登记上界（R672：这是源侧零星值，不是量纲 bug）
        _neg = con.execute("select count(*) from finance_report where revenue < 0").fetchone()[0]
        _over, _under = compare(_neg, NEG_REV_TOTAL)
        check("B4 全历史负营收行数 ≤ 登记上界（源侧零星值，非量纲 bug）", not _over,
              "实测 %d ／ 上界 %d%s" % (_neg, NEG_REV_TOTAL, "（可下调）" if _under else ""))
        # ★R675：同比列的"不可能值"不得增长（R672 只修了水平值，同比是用脏值算的）
        _yoy_bad = {}
        for _col, _ceil in sorted(YOY_IMPOSSIBLE.items()):
            _n = con.execute("select count(*) from finance_report where %s is not null and abs(%s)>?"
                             % (_col, _col), (YOY_TH,)).fetchone()[0]
            _yoy_bad[_col] = (_n, _ceil)
        _yoy_over = [(c, n, ceil) for c, (n, ceil) in _yoy_bad.items() if n > ceil]
        check("B5 同比列 |yoy| > 1e3（10 万%）的行数 ≤ 登记上界", not _yoy_over,
              "｜".join("%s %d/%d" % (c, n, ceil) for c, (n, ceil) in _yoy_bad.items())
              + ("（可下调）" if not _yoy_over and any(n < c for n, c in _yoy_bad.values()) else ""))
        # ★R677：这张表此前 `CURATED` 里**连条目都没有**（finance.db 一条都没有）⇒ 知识无处可查
        try:
            sys.path.insert(0, str(BASE))
            from data.data_contract import CURATED                     # noqa: PLC0415
            _miss = [k for k in ("finance.db::finance_report", "finance.db::finance_report_tdx")
                     if k not in CURATED]
            _note = (CURATED.get("finance.db::finance_report", {}).get("note") or "")
            _note_ok = ("亿元" in _note) and ("量纲" in _note)
        except Exception as e:                                          # noqa: BLE001
            _miss, _note_ok = ["<import 失败: %s>" % type(e).__name__], False
        check("B6 两张 finance.db 财报表都在契约里登记，且 note 写明单位/量纲事故", not _miss and _note_ok,
              "缺：%s ｜ note 含「亿元+量纲」=%s" % (_miss if _miss else "无", _note_ok))
        # ★R685：单季补算的**语义闸门** —— 缺上季累计时必须写 NULL，**不能拿本期累计冒充单季**。
        #   （原实现 `if prev_cum is None: return cum` 会在缺 H1 时把 9M 累计写成 Q3 单季。）
        try:
            sys.path.insert(0, str(BASE))
            from data.fetch_finance_em import fill_single_quarter          # noqa: PLC0415
            _c = sqlite3.connect(":memory:")
            _c.execute("create table finance_report(code text, period text, net_profit real, revenue real, "
                       "sq_net_profit real, sq_net_yoy real, sq_revenue real, sq_rev_yoy real)")
            _c.execute("insert into finance_report(code,period,net_profit,revenue) "
                       "values('600555','2026-09-30',3.19,10.0)")            # Q3 有、H1 缺
            fill_single_quarter(_c, "600555", "2026-09-30")
            _s1 = _c.execute("select sq_net_profit, sq_revenue from finance_report "
                             "where period='2026-09-30'").fetchone()
            _c.execute("insert into finance_report(code,period,net_profit,revenue) "
                       "values('600556','2026-03-31',1.5,5.0)")              # Q1 无上季
            fill_single_quarter(_c, "600556", "2026-03-31")
            _s2 = _c.execute("select sq_net_profit, sq_revenue from finance_report "
                             "where code='600556'").fetchone()
            _c.execute("insert into finance_report(code,period,net_profit,revenue) "
                       "values('600557','2026-06-30',2.0,8.0)")
            _c.execute("insert into finance_report(code,period,net_profit,revenue) "
                       "values('600557','2026-09-30',3.0,12.0)")
            fill_single_quarter(_c, "600557", "2026-09-30")
            _s3 = _c.execute("select sq_net_profit, sq_revenue from finance_report "
                             "where code='600557' and period='2026-09-30'").fetchone()
            _c.close()
            _ok = (_s1 == (None, None) and _s2 == (1.5, 5.0) and _s3 == (1.0, 4.0))
        except Exception as e:                                              # noqa: BLE001
            _ok, _s1, _s2, _s3 = False, str(e)[:40], None, None
        check("B7 ★单季补算语义：缺上季累计 ⇒ NULL（不得拿累计冒充单季）；Q1=累计；Q3=9M−H1",
              _ok, "缺H1=%s ｜ Q1=%s ｜ Q3−H1=%s" % (_s1, _s2, _s3))
    except sqlite3.Error as e:
        check("B1/B3 可查询", False, str(e)[:80])
    finally:
        con.close()

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
for f in FAILS:
    print("   XX " + f)
sys.exit(1 if FAILS else 0)
