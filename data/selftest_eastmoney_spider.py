# -*- coding: utf-8 -*-
"""data/selftest_eastmoney_spider.py — 东财定期报告族**落库侧**自测（★2026-10-04 新增）

★全部离线（用临时 sqlite 库，不碰生产资产、不联网）。
覆盖本次真踩到的坑与关键口径：

  S1 代码后缀：920xxx（北交所新号段）必须是 `.BJ` —— 逐票 backfill 原写法会判成 `.SH`；
  S2 业绩预告**列序对齐断言**：列序漂移必须**报错**（首版把 predict_finance 装进了日期、
     4,826 行被 PK 塌成 1,878 行且不报错）；
  S3 业绩预告：`predict_finance` 为空的行必须跳过（NULL 在 PK 里不去重 ⇒ 假主键）；
  S4 **PIT 保护**：重述（公告日变晚）**不得覆盖**库内值，且必须写进修订台账；
  S5 **COALESCE 保列**：本通道取不到的列（如 `total_share`）在 UPDATE 时**不得被抹成 NULL**
     （首版用 `INSERT OR REPLACE` 会把全市场股本清空）；
  S6 更早的权威版本（公告日变早）应**覆盖**（更优 PIT）并记 `earlier_version`；
  S7 幂等：同公告日同值 → 跳过，净新增 0。

用法：<venv>\\Scripts\\python.exe -X utf8 data\\selftest_eastmoney_spider.py
"""
from __future__ import annotations

import sqlite3
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from data import fetch_disclosure_schedule as fd                          # noqa: E402
from data import fetch_earnings_forecast as ff                            # noqa: E402
from data import fetch_finance_bulk as fb                                  # noqa: E402
from data.backfill_finance_ts_em import _mkt_suffix                        # noqa: E402

PASS = FAIL = 0
FAILED: list = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        FAILED.append(name)
        print(f"  FAIL  {name}  {detail}")


# ================================================================ S1 后缀

def test_suffix() -> None:
    print("\n[S1] 代码后缀")
    cases = {"600519": ".SH", "688981": ".SH", "900901": ".SH",   # 900xxx 是沪市 B股，.SH 正确
             "000001": ".SZ", "300750": ".SZ", "200011": ".SZ",
             "920025": ".BJ", "830799": ".BJ", "430047": ".BJ", "871981": ".BJ"}
    for c6, suf in cases.items():
        check(f"backfill._mkt_suffix({c6}) == {c6}{suf}", _mkt_suffix(c6) == c6 + suf,
              f"实得 {_mkt_suffix(c6)}")
        check(f"bulk._suffix({c6}) == {c6}{suf}", fb._suffix(c6) == c6 + suf,
              f"实得 {fb._suffix(c6)}")
    # 带前缀/后缀的输入也要能归一
    check("bulk._suffix('920025.BJ') 幂等", fb._suffix("920025.BJ") == "920025.BJ")
    check("bulk._suffix('sh600519') 归一", fb._suffix("sh600519") == "600519.SH")


# ================================================================ S2/S3 业绩预告

def test_forecast_guards() -> None:
    print("\n[S2] 业绩预告列序对齐断言（防静默错列）")
    tmp = Path(tempfile.mkdtemp()) / "fc.db"
    con = sqlite3.connect(str(tmp))
    con.executescript(ff.DDL)
    good = [("2026-06-30", "600519", "归属于上市公司股东的净利润", "N", "上交所", "2026-07-15",
             "001", "预增", "1", "T", 1.0, 2.0, 1.0, 2.0, 1.0, 2.0, 3.0, 0.1, None, None,
             "内容", "原因", "eastmoney", "2026-10-04")]
    try:
        ff._assert_cols_aligned(con, good[:1])
        check("列序正确时断言通过", True)
    except AssertionError as e:
        check("列序正确时断言通过", False, str(e))
    # 模拟"predict_finance 位置放进了日期"（正是首版症状）
    drifted = [("2026-06-30", "600519", "2026-07-15", "N", "上交所", "2026-07-15",
                "001", "预增", "1", "T", 1.0, 2.0, 1.0, 2.0, 1.0, 2.0, 3.0, 0.1, None, None,
                "内容", "原因", "eastmoney", "2026-10-04")]
    try:
        ff._assert_cols_aligned(con, drifted)
        check("列序漂移时断言必须报错", False, "没有报错 —— 静默错列会再次发生")
    except AssertionError:
        check("列序漂移时断言必须报错", True)
    con.close()

    print("\n[S3] 业绩预告：predict_finance 为空的必须跳过（NULL 在 PK 里不去重）")
    rows = [{"code6": "600519", "report_date": "2026-06-30", "predict_finance": "净利润",
             "name": "N", "notice_date": "2026-07-15"},
            {"code6": "600520", "report_date": "2026-06-30", "predict_finance": "",
             "name": "N2", "notice_date": "2026-07-15"},
            {"code6": "600521", "report_date": "2026-06-30", "predict_finance": None,
             "name": "N3", "notice_date": "2026-07-15"},
            {"code": "600522.SH", "report_date": "2026-06-30", "predict_finance": "每股收益"}]
    out, sk = ff.normalize(rows, set())
    check("保留 2 行（口径非空）", len(out) == 2, f"实得 {len(out)}")
    check("跳过 2 行（口径为空）", sk["no_predict_finance"] == 2, str(sk))


# ================================================================ S4~S7 财务三表 PIT

BULK_DDL = """
CREATE TABLE IF NOT EXISTS financials_ts (
    code TEXT, end_date TEXT, ann_date TEXT,
    total_revenue REAL, n_income REAL,
    total_hldr_eqy_exc_min_int REAL, total_share REAL,
    source TEXT, total_assets REAL, net_cash_operate REAL,
    ann_date_source TEXT, available_at TEXT, source_published_at TEXT,
    observed_at TEXT, revision_id TEXT, PRIMARY KEY (code, end_date))
"""


def _mkdb() -> sqlite3.Connection:
    tmp = Path(tempfile.mkdtemp()) / "f.db"
    con = sqlite3.connect(str(tmp))
    con.executescript(BULK_DDL)
    return con


def _obs(code6, end, nd, rev, ni):
    return {"code6": code6, "end_date": end, "notice_date": nd, "total_revenue": rev,
            "n_income": ni, "total_equity": 1.0, "total_share": None, "total_assets": 2.0,
            "net_cash_operate": 3.0}


def test_bulk_pit_rules() -> None:
    print("\n[S4/S5] 重述不覆盖 + COALESCE 保住 total_share")
    con = _mkdb()
    con.execute("INSERT INTO financials_ts (code, end_date, ann_date, total_revenue, n_income,"
                " total_share, source, observed_at) VALUES ('600519.SH','2026-06-30',"
                "'2026-08-15',111.0,222.0,1250081664.0,'eastmoney',NULL)")
    con.commit()
    # 进来一条"重述"：公告日更晚、值不同；且本通道 total_share 恒为 None
    res = fb.sync(con, [_obs("600519", "2026-06-30", "2026-09-30", 999.0, 888.0)], False, False)
    row = con.execute("SELECT ann_date, total_revenue, n_income, total_share, observed_at,"
                      " revision_id FROM financials_ts WHERE code='600519.SH'").fetchone()
    check("重述时 ann_date 保持最早版本", row[0] == "2026-08-15", str(row))
    check("重述时营收未被覆盖", row[1] == 111.0, str(row))
    check("重述时净利未被覆盖", row[2] == 222.0, str(row))
    check("★total_share 未被抹成 NULL（COALESCE 生效）", row[3] == 1250081664.0, str(row))
    check("跳过了 1 行（记为 restatement 而非 update）", res["update"] == 0 and res["skip"] == 1,
          str(res))
    rev = con.execute("SELECT revision_kind, prev_ann_date, notice_date, revenue_changed "
                      "FROM financials_ts_revision").fetchall()
    check("修订台账写了 1 条 restatement", rev == [("restatement", "2026-08-15", "2026-09-30", 1)],
          str(rev))

    print("\n[S6] 更早的权威版本 → 覆盖（更优 PIT）")
    res2 = fb.sync(con, [_obs("600519", "2026-06-30", "2026-07-01", 555.0, 666.0)], False, False)
    row2 = con.execute("SELECT ann_date, total_revenue, total_share FROM financials_ts "
                       "WHERE code='600519.SH'").fetchone()
    check("更早公告日被采纳", row2[0] == "2026-07-01", str(row2))
    check("值随之更新", row2[1] == 555.0, str(row2))
    check("total_share 仍保留", row2[2] == 1250081664.0, str(row2))
    check("update 计数为 1", res2["update"] == 1, str(res2))
    kinds = {r[0] for r in con.execute("SELECT revision_kind FROM financials_ts_revision")}
    check("台账含 earlier_version", "earlier_version" in kinds, str(kinds))

    print("\n[S7] 幂等：同公告日同值 → 跳过")
    res3 = fb.sync(con, [_obs("600519", "2026-06-30", "2026-07-01", 555.0, 666.0)], False, False)
    check("同值重跑 skip=1 且 update=0", res3["skip"] == 1 and res3["update"] == 0, str(res3))

    print("\n[S4b] 新期次 → 插入")
    res4 = fb.sync(con, [_obs("000001", "2026-06-30", "2026-08-15", 10.0, 20.0)], False, False)
    check("新 (code,end_date) 走 insert", res4["insert"] == 1, str(res4))
    r4 = con.execute("SELECT ann_date_source, available_at, source_published_at, observed_at,"
                     " revision_id FROM financials_ts WHERE code='000001.SZ'").fetchone()
    check("ann_date_source=announcement_direct（权威公告日）", r4[0] == "announcement_direct", str(r4))
    check("available_at=ann_date（有权威公告日才填）", r4[1] == "2026-08-15", str(r4))
    check("observed_at 已填（本机制＝按日观察）", bool(r4[3]), str(r4))
    check("revision_id 形如 <ann_date>#<观察日>", str(r4[4]).startswith("2026-08-15#"), str(r4))
    con.close()


# ================================================================ 披露表归一

def test_disclosure_normalize() -> None:
    print("\n[披露表] normalize 过滤非 6 位代码 / 缺报告期")
    rows = [{"code6": "000001", "name": "A", "report_date": "2026-09-30",
             "first_appoint_date": "2026-10-24", "appoint_publish_date": "2026-10-24",
             "appoint_change": "", "change_count": 0, "delay_days": 0},
            {"code6": "900901", "name": "B", "report_date": "2026-09-30"},   # 合法 6 位
            {"code6": "600519", "name": "E", "report_date": "2026-06-30"},   # 另一报告期
            {"code6": "", "name": "C", "report_date": "2026-09-30"},         # 无代码
            {"code6": "000002", "name": "D", "report_date": ""}]             # 无报告期
    out, sk = fd.normalize(rows, set())
    check("保留 3 行", len(out) == 3, f"实得 {len(out)}")
    check("无代码跳过 1", sk["no_code"] == 1, str(sk))
    check("无报告期跳过 1", sk["no_report_date"] == 1, str(sk))
    out2, sk2 = fd.normalize(rows, {"2026-09-30"})
    check("只留 2026-09-30 的 2 行", len(out2) == 2 and sk2["period_filtered"] == 1,
          f"{len(out2)} 行 / {sk2}")


if __name__ == "__main__":
    print("=" * 70)
    print("东财定期报告族 · 落库侧自测（离线）")
    print("=" * 70)
    test_suffix()
    test_forecast_guards()
    test_bulk_pit_rules()
    test_disclosure_normalize()
    print("\n" + "=" * 70)
    print(f"结果：{PASS} PASS / {FAIL} FAIL")
    if FAILED:
        print("失败项：")
        for f in FAILED:
            print("   -", f)
    print("=" * 70)
    raise SystemExit(1 if FAIL else 0)
