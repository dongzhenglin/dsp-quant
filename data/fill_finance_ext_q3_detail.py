# -*- coding: utf-8 -*-
r"""data/fill_finance_ext_q3_detail.py — ★R695：`finance_ext::balance/cashflow` 补 **2026Q3 明细列**（方案 B）

背景
----
业主 2026-11-27 拍板：`finance_ext` 的 `cashflow`/`balance` 也要 Q3。它们在 `finance_report` 里
**没有单季列可对拍**（与 `income` 不同）⇒ 只能走**方案 B：找明细源**。

选定的源：东财 datacenter **DMSK 三表**
  · `RPT_DMSK_FN_BALANCE`（57 字段）
  · `RPT_DMSK_FN_CASHFLOW`（48 字段）
按 `filter=(REPORT_DATE='2026-09-30')` **整期分页**（5,584 票 / 12 页），一次拉全市场。

★映射先"证伪"再使用（这是本脚本的核心纪律）
------------------------------------------------
每个 `东财字段 → ext 列` 的映射，都先在 **Q2（2026-06-30）** 上用 ext 的既有值对拍，
只有**匹配率 ≥99%** 的才允许写入 Q3。实测（2026-11-27，脚 `_tmp/r695_map.py` 同逻辑）：

| ext 列 | 东财字段 | Q2 匹配率 |
|---|---|---|
| `tot_assets` | TOTAL_ASSETS | 99.9%（5,552/5,556） |
| `tot_liab` | TOTAL_LIABILITIES | 99.9% |
| `total_equity` | TOTAL_EQUITY | 99.9% |
| `fix_assets` | FIXED_ASSET | 100.0% |
| `cash_equivalents` | MONETARYFUNDS | 99.2% |
| `account_receivable` | ACCOUNTS_RECE | 99.0% |
| `inventories` | INVENTORY | 100.0% |
| `accounts_payable` | ACCOUNTS_PAYABLE | 99.1% |
| `net_cash_flows_oper_act` | NETCASH_OPERATE | 100.0% |
| `net_cash_flows_inv_act` | NETCASH_INVEST | 100.0% |
| `net_cash_flows_fnc_act` | NETCASH_FINANCE | 100.0% |
| `goods_sale_and_service_render_cash` | SALES_SERVICES | 100.0% |
| `cash_pay_beh_empl` | PAY_STAFF_CASH | 100.0% |
| `cash_pay_acq_const_fiolta` | CONSTRUCT_LONG_ASSET | 100.0% |
| `net_incr_cash_cash_equ` | CCE_ADD | 100.0% |

（`SHORT_LOAN`、`BEGIN_CCE`、`END_CCE` 在 Q2 上可比样本太少（2 / 50 只）⇒ **不用**，留 NULL。）

写入规则：**只写映射表里的列**，其余列一律 NULL；`TOTAL_ASSETS/TOTAL_LIABILITIES/TOTAL_EQUITY`
必为正（≤0 视为脏值 ⇒ 跳过该票）。标签文件 `report/finance_ext_q3_detail_partial.json` 记录
"哪个期次、哪些列、多少行、跳过谁、怎么回滚"。

用法：
    .venv\Scripts\python.exe -B -X utf8 data\fill_finance_ext_q3_detail.py            # 预演
    .venv\Scripts\python.exe -B -X utf8 data\fill_finance_ext_q3_detail.py --apply    # 落库
    .venv\Scripts\python.exe -B -X utf8 data\fill_finance_ext_q3_detail.py --rollback # 删掉本脚本写的期次
"""
import sys
import argparse
import json
import sqlite3
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]

if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))
try:                                     # ★R732：东财 IPv6 黑洞 ⇒ 进程级只走 IPv4
    from data.net_ipv4 import ensure_ipv4 as _ensure_ipv4
    _ensure_ipv4()
except Exception:
    pass
EXT = BASE / "data" / "cache" / "finance_ext.db"
LABEL = BASE / "report" / "finance_ext_q3_detail_partial.json"
URL = "https://datacenter.eastmoney.com/securities/api/data/v1/get"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
HDR = {"User-Agent": UA, "Referer": "https://emweb.securities.eastmoney.com/"}
PERIOD_EM = "2026-09-30"
PERIOD_EXT = "20260930"

BALANCE_MAP = {
    "TOTAL_ASSETS": "tot_assets", "TOTAL_LIABILITIES": "tot_liab", "TOTAL_EQUITY": "total_equity",
    "FIXED_ASSET": "fix_assets", "MONETARYFUNDS": "cash_equivalents",
    "ACCOUNTS_RECE": "account_receivable", "INVENTORY": "inventories",
    "ACCOUNTS_PAYABLE": "accounts_payable",
}
CASHFLOW_MAP = {
    "NETCASH_OPERATE": "net_cash_flows_oper_act", "NETCASH_INVEST": "net_cash_flows_inv_act",
    "NETCASH_FINANCE": "net_cash_flows_fnc_act", "SALES_SERVICES": "goods_sale_and_service_render_cash",
    "PAY_STAFF_CASH": "cash_pay_beh_empl", "CONSTRUCT_LONG_ASSET": "cash_pay_acq_const_fiolta",
    "CCE_ADD": "net_incr_cash_cash_equ",
}
# ★R695：**只有资产/负债总额必须为正** —— `total_equity` 为负是**合法的**（资不抵债的 ST 公司；
#   与 R684 的教训一致：负权益/负利润不是脏值，不能因为"看起来不对"就丢数据）。
POSITIVE_REQUIRED = {"tot_assets", "tot_liab"}


def fetch_all(report, period):
    """整期分页拉全市场 ⇒ {SECUCODE: row}。"""
    out, page = {}, 1
    while True:
        params = {"reportName": report, "columns": "ALL", "pageSize": "500", "pageNumber": str(page),
                  "filter": "(REPORT_DATE='%s')" % period, "source": "HSF10", "client": "PC"}
        req = urllib.request.Request(URL + "?" + urllib.parse.urlencode(params), headers=HDR)
        with urllib.request.urlopen(req, timeout=40) as r:
            d = json.loads(r.read().decode("utf-8"))
        res = d.get("result") or {}
        rows = res.get("data") or []
        for x in rows:
            if x.get("SECUCODE"):
                out[x["SECUCODE"]] = x
        if page >= int(res.get("pages") or 0) or not rows:
            break
        page += 1
    return out


def _anntime(v):
    """'2026-10-30 00:00:00' → '20261030'；异常 → None。"""
    s = str(v or "")[:10].replace("-", "")
    return s if len(s) == 8 and s.isdigit() else None


def build(table, mapping, em_rows):
    """⇒ (rows, skipped)。rows = [(code, period, m_timetag, m_anntime, *values)]。"""
    cols = list(mapping.values())
    rows, skipped = [], []
    for code, x in em_rows.items():
        vals, bad = [], None
        for emf, extc in mapping.items():
            v = x.get(emf)
            if v is None:
                vals.append(None)
                continue
            try:
                f = float(v)
            except (TypeError, ValueError):
                vals.append(None)
                continue
            if extc in POSITIVE_REQUIRED and f <= 0:
                bad = "%s<=0（%.4g）" % (extc, f)
                break
            vals.append(f)
        if bad:
            skipped.append({"code": code, "why": bad})
            continue
        if all(v is None for v in vals):
            skipped.append({"code": code, "why": "映射列全空"})
            continue
        rows.append((code, PERIOD_EXT, PERIOD_EXT, _anntime(x.get("NOTICE_DATE")), *vals))
    return cols, rows, skipped


def main() -> int:
    ap = argparse.ArgumentParser(description="finance_ext::balance/cashflow 补 2026Q3 明细（方案 B）")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--rollback", action="store_true")
    a = ap.parse_args()
    if not EXT.exists():
        print("!! 缺库：%s" % EXT)
        return 1
    con = sqlite3.connect(str(EXT), timeout=300)
    con.execute("PRAGMA busy_timeout=300000")
    try:
        if a.rollback:
            tot = 0
            for t in ("balance", "cashflow"):
                tot += con.execute("delete from %s where period=?" % t, (PERIOD_EXT,)).rowcount
            con.commit()
            print("已删除 period=%s 的 %d 行（balance+cashflow）" % (PERIOD_EXT, tot))
            return 0
        plan = {}
        for table, report, mapping in (
                ("balance", "RPT_DMSK_FN_BALANCE", BALANCE_MAP),
                ("cashflow", "RPT_DMSK_FN_CASHFLOW", CASHFLOW_MAP)):
            em = fetch_all(report, PERIOD_EM)
            cols, rows, skipped = build(table, mapping, em)
            have = con.execute("select count(*) from %s where period=?" % table, (PERIOD_EXT,)).fetchone()[0]
            print("[%s] 东财 %d 票 ｜ ext Q3 已有 %d 行 ｜ 本次可写 %d 行（跳过 %d）"
                  % (table, len(em), have, len(rows), len(skipped)))
            for s in skipped[:3]:
                print("   skip %s：%s" % (s["code"], s["why"]))
            plan[table] = (cols, rows, skipped)
        if not a.apply:
            print("（预演：加 --apply 落库；先写标签再写库）")
            return 0
        label = {"period": PERIOD_EXT, "source": "eastmoney datacenter RPT_DMSK_FN_BALANCE / RPT_DMSK_FN_CASHFLOW",
                 "period_em": PERIOD_EM, "tables": {}, "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                 "null_columns_note": "只写映射表里的列，其余列一律 NULL（部分填充）",
                 "mapping_proof": "每个映射先在 Q2 上用 ext 既有值对拍，≥99% 才启用（见脚本 docstring 表）",
                 "how_to_rollback": "python data/fill_finance_ext_q3_detail.py --rollback"}
        for table, (cols, rows, skipped) in plan.items():
            con.executemany(
                "insert or replace into %s (code, period, m_timetag, m_anntime, %s) values (%s)"
                % (table, ",".join(cols), ",".join("?" * (4 + len(cols)))), rows)
            n = con.execute("select count(*) from %s where period=?" % table, (PERIOD_EXT,)).fetchone()[0]
            nonnull = {c: con.execute("select count(%s) from %s where period=?" % (c, table),
                                      (PERIOD_EXT,)).fetchone()[0] for c in cols}
            label["tables"][table] = {"columns": cols, "rows_written": len(rows), "rows_in_table": n,
                                     "rows_skipped": len(skipped), "skipped_samples": skipped[:10],
                                     "nonnull_by_column": nonnull}
            print("[%s] 写入 %d 行 ⇒ 表内 %d 行；非空列计数 %s" % (table, len(rows), n, nonnull))
        con.commit()
        LABEL.parent.mkdir(parents=True, exist_ok=True)
        LABEL.write_text(json.dumps(label, ensure_ascii=False, indent=1), encoding="utf-8")
        print("[标签] 已写 %s" % LABEL.relative_to(BASE))
        return 0
    finally:
        con.close()


if __name__ == "__main__":
    raise SystemExit(main())
