# -*- coding: utf-8 -*-
r"""validation/test_finance_ext_fill.py — ★R673：`finance_ext` 的**列可用性 / 0 充数**闸门

为什么有这一组（2026-11-27 实测）
--------------------------------
`finance_ext.db` 是**一次性迁移**产物，它的"填充率"会骗人：

| 表 | 列数 | 100% 非空 | 全空列（真 NULL） |
|---|---|---|---|
| `income` | 44 | 20 | **24**（`operating_revenue` / `cost_of_goods_sold` / `tot_profit` …） |
| `cashflow` | 73 | 70 | 3 |
| `balance` | 79 | 77 | 2 |

★而"100% 非空"里混着 **0.0 充数**：`balance.oil_and_gas_assets` 全表 **99.68% 恰好为 0**、
`productive_bio_assets` 96.94%、`treasury_stock` 59.8% ⇒ **`0` 与「未披露」不可区分**。
凡是"数有多少家真有该科目"或用这些列做横截面均值/比率的，都必须用**有效值**（非空 且 ≠0）。

判据：
  A1 反证：`col_status()` 对「全空 / 0 充数 / 有效」三态判定正确
  B1 **核心列**有效值率 ≥ 90%（`revenue` / `oper_profit` / `tot_assets` / `tot_liab` / 经营现金流 …）
     —— 这些列若变成全 0 或全空，下游因子会静默失效
  B2 已登记的**全空列**不得新增（新死列 ⇒ 红）；已登记列表若某列突然有值 ⇒ **出声**（可更新文档）

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_finance_ext_fill.py
"""
import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
DB = BASE / "data" / "cache" / "finance_ext.db"
PER = "20260630"
# 核心列（下游因子依赖）：有效值率下限 90%
CORE = [("income", "revenue"), ("income", "oper_profit"), ("income", "net_profit_excl_min_int_inc"),
        ("income", "deducted_net_profit"), ("balance", "tot_assets"), ("balance", "tot_liab"),
        ("balance", "tot_shrhldr_eqy_excl_min_int"), ("cashflow", "net_cash_flows_oper_act")]
# 已登记的全空列（R673 实测；新增即红）
KNOWN_DEAD = {
    "income": 24, "cashflow": 3, "balance": 2,
}
PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def col_status(n, nonnull, zeros, zero_th=0.95):
    """纯函数：单列三态 → ('dead' | 'zero_padded' | 'ok', 有效值率%)。"""
    if n <= 0:
        return ("dead", 0.0)
    if nonnull == 0:
        return ("dead", 0.0)
    eff = (nonnull - zeros) * 100.0 / n
    if zeros / float(n) >= zero_th:
        return ("zero_padded", eff)
    return ("ok", eff)


print("== R673 组：finance_ext 列可用性 / 0 充数 ==")
print("-- A 反证 --")
check("A1 ★反证：全空/0充数/有效 三态判定",
      col_status(100, 0, 0) == ("dead", 0.0)
      and col_status(100, 100, 99)[0] == "zero_padded"
      and col_status(100, 100, 5) == ("ok", 95.0))

print("-- B 实测 --")
if not DB.exists():
    print("  [SKIP] finance_ext.db 不存在")
else:
    con = sqlite3.connect("file:%s?mode=ro" % DB.as_posix(), uri=True, timeout=60)
    try:
        # B1 核心列有效值率
        bad = []
        for t, col in CORE:
            n = con.execute("select count(*) from %s where period=?" % t, (PER,)).fetchone()[0]
            nn = con.execute("select count(%s) from %s where period=?" % (col, t), (PER,)).fetchone()[0]
            z = con.execute("select count(*) from %s where period=? and %s=0" % (t, col), (PER,)).fetchone()[0]
            st, eff = col_status(n, nn, z)
            if st != "ok" or eff < 90.0:
                bad.append((t, col, st, round(eff, 1)))
        check("B1 核心列有效值率 ≥90%%（period=%s）" % PER, not bad,
              "不合格：%s" % (bad if bad else "无（8 列全部达标）"))

        # B2 全空列数量不得新增（登记值 = 实测）
        over = []
        for t, want in sorted(KNOWN_DEAD.items()):
            cols = [r[1] for r in con.execute("pragma table_info(%s)" % t)]
            dead = []
            for col in cols:
                try:
                    nn = con.execute("select count(%s) from %s where period=?" % (col, t),
                                     (PER,)).fetchone()[0]
                except sqlite3.Error:
                    continue
                if nn == 0:
                    dead.append(col)
            if len(dead) > want:
                over.append((t, len(dead), want, sorted(dead)))
            elif len(dead) < want:
                print("  ℹ️ %s 的全空列从登记 %d 降到 %d ⇒ 有列开始有值了，可下调登记" % (t, want, len(dead)))
        check("B2 三表全空列数量不得新增（income 24 / cashflow 3 / balance 2）", not over,
              "超标：%s" % (over if over else "无"))
        # ★R674：三张财报表都必须在**数据契约**里登记（否则"0 充数 / 死列"的知识只活在这份测试里）
        try:
            sys.path.insert(0, str(BASE))
            from data.data_contract import CURATED                       # noqa: PLC0415
            _miss = [k for k in ("finance_ext.db::income", "finance_ext.db::cashflow",
                                 "finance_ext.db::balance") if k not in CURATED]
            _notes_ok = all(("0" in (CURATED.get(k, {}).get("note") or "")) for k in (
                "finance_ext.db::income", "finance_ext.db::cashflow", "finance_ext.db::balance")
                if k in CURATED)
        except Exception as e:                                          # noqa: BLE001
            _miss, _notes_ok = ["<import 失败: %s>" % type(e).__name__], False
        check("B3 三张财报表都在数据契约里登记，且 note 写明 0/死列口径", not _miss and _notes_ok,
              "缺：%s ｜ note 含口径说明=%s" % (_miss if _miss else "无", _notes_ok))

        # ★R694（业主拍板 Q3 方案 A）：`income` 的 2026Q3 是**部分填充** —— 只补 revenue /
        #   net_profit_excl_min_int_inc 两列，其余 42 列必须是 NULL；且标签文件必须与实测行数一致。
        #   （没有这条，"部分填充"会在下一次迁移/回补时悄悄变成"看起来有全量"或被误当全量读。）
        _q3 = "20260930"
        _n3 = con.execute("select count(*) from income where period=?", (_q3,)).fetchone()[0]
        _cols = [r[1] for r in con.execute("pragma table_info(income)")]
        _money = [c for c in _cols if c not in ("code", "period", "m_timetag", "m_anntime")]
        _nonnull = {c: con.execute("select count(%s) from income where period=?" % c, (_q3,)).fetchone()[0]
                    for c in _money}
        _allowed = {"revenue", "net_profit_excl_min_int_inc"}
        _leak = {c: v for c, v in _nonnull.items() if v > 0 and c not in _allowed}
        check("B4 ★Q3 部分填充只允许 revenue / net_profit_excl_min_int_inc 非空（其余 42 列必须 NULL）",
              _n3 > 0 and not _leak, "Q3 行数=%d ｜ 越界非空的列=%s" % (_n3, _leak if _leak else "无"))
        _lab = BASE / "report" / "finance_ext_q3_partial.json"
        try:
            import json as _json
            _d = _json.loads(_lab.read_text(encoding="utf-8"))
            _ok_lab = (str(_d.get("period")) == _q3 and int(_d.get("rows_written") or 0) == _n3
                       and sorted(_d.get("filled_columns") or []) == sorted(_allowed))
        except Exception as e:                                          # noqa: BLE001
            _d, _ok_lab = {"err": type(e).__name__}, False
        check("B5 ★Q3 标签文件与实测一致（period / rows_written / filled_columns）",
              _ok_lab, "%s ｜ rows_written=%s ｜ 实测=%d" % (_lab.name, _d.get("rows_written"), _n3))

        # ★R695（方案 B）：`balance` / `cashflow` 的 2026Q3 也是**部分填充** —— 只允许白名单列非空
        #   （这些列都用 **Q2 对拍**证明过映射，匹配率 ≥99%），其余列必须 NULL；
        #   且标签文件 `report/finance_ext_q3_detail_partial.json` 的行数必须与实测一致。
        _WL = {
            "balance": {"tot_assets", "tot_liab", "total_equity", "fix_assets", "cash_equivalents",
                        "account_receivable", "inventories", "accounts_payable"},
            "cashflow": {"net_cash_flows_oper_act", "net_cash_flows_inv_act", "net_cash_flows_fnc_act",
                         "goods_sale_and_service_render_cash", "cash_pay_beh_empl",
                         "cash_pay_acq_const_fiolta", "net_incr_cash_cash_equ"},
        }
        _leaks, _counts = {}, {}
        for _t, _wl in _WL.items():
            _c = [r[1] for r in con.execute("pragma table_info(%s)" % _t)]
            _hh = [c for c in _c if c not in ("code", "period", "m_timetag", "m_anntime")]
            _nn = {c: con.execute("select count(%s) from %s where period=?" % (c, _t), (_q3,)).fetchone()[0]
                   for c in _hh}
            _counts[_t] = con.execute("select count(*) from %s where period=?" % _t, (_q3,)).fetchone()[0]
            _leaks[_t] = {c: v for c, v in _nn.items() if v > 0 and c not in _wl}
        check("B6 ★balance/cashflow 的 Q3 只允许白名单列非空（映射经 Q2 对拍证明）",
              all(v > 0 for v in _counts.values()) and not any(_leaks.values()),
              "行数=%s ｜ 越界非空=%s" % (_counts, {k: v for k, v in _leaks.items() if v} or "无"))
        _lab2 = BASE / "report" / "finance_ext_q3_detail_partial.json"
        try:
            import json as _json2
            _d2 = _json2.loads(_lab2.read_text(encoding="utf-8"))
            _ok2 = (str(_d2.get("period")) == _q3
                    and all(int((_d2.get("tables", {}).get(t, {}) or {}).get("rows_written") or 0) == _counts[t]
                            for t in _WL))
        except Exception as e:                                          # noqa: BLE001
            _d2, _ok2 = {"err": type(e).__name__}, False
        check("B7 ★Q3 明细标签与实测一致（balance/cashflow 的行数）", _ok2,
              "%s ｜ 标签=%s ｜ 实测=%s" % (_lab2.name, (_d2.get("tables") or {}) and
                                        {t: (_d2["tables"].get(t) or {}).get("rows_written") for t in _WL},
                                        _counts))
    except sqlite3.Error as e:
        check("B1/B2 可查询", False, str(e)[:80])
    finally:
        con.close()

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
for f in FAILS:
    print("   XX " + f)
sys.exit(1 if FAILS else 0)
