# -*- coding: utf-8 -*-
"""data/selftest_axdata.py — AxData 落库链的**离线自测**（不联网、不动生产库）★2026-10-04

覆盖（每条都是本批**真踩过或真怕踩**的缺陷类）：
  ① 规格一致性：`SPECS[*]["src"]` 必须在 `data/axdata_source.py::TABLES` 里存在（改了 store 路径名不同步 = 静默失效）。
  ② 日期归一：`YYYYMMDD` / `YYYY-MM-DD` → ISO；空/非法 → None（不是 ""、不是 0）。
  ③ `row_key`（质押表）：**同一输入必须同一 key**（幂等的前提）；**不同输入必须不同 key**。
  ④ 假主键防护：PK 任一列为空的行**必须被跳过**（SQLite 的 NULL 在 PK 里不去重）。
  ⑤ PK 唯一致命校验：注入一组重复 → 必须抛 `AxWriteError`（否则 INSERT OR REPLACE **静默丢行**）。
  ⑥ 禁静默裁列：声明列缺失 → 必须抛错（AxData 的写入器就是**静默丢列**的，本仓不允许）。
  ⑦ DDL ↔ COLS 对齐（本仓历史上"列序与元组不一致整行左移"栽过）：建出来的表列名/列序 == 声明，且 PK 都在。
  ⑧ 端到端幂等：灌进**临时库**两次 → 第一次 new>0、第二次 **new=0**，且行数不变。
  ⑨ 日期确实以 ISO 落库（`MIN/MAX` 形如 `YYYY-MM-DD`）。

用法：<venv>\\Scripts\\python.exe -X utf8 data\\selftest_axdata.py
"""
from __future__ import annotations

import sqlite3
import sys
import tempfile
from pathlib import Path

import pandas as pd

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from data import fetch_axdata as F                                        # noqa: E402
from data.axdata_source import TABLES as SRC_TABLES                       # noqa: E402

PASS, FAIL = 0, 0
FAILS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        FAILS.append(name)
        print(f"  FAIL  {name}  {detail}")


def _meta_rows(db: Path) -> int:
    con = sqlite3.connect(str(db))
    try:
        return int(con.execute(f'SELECT COUNT(*) FROM "{F.META_TABLE}"').fetchone()[0])
    except sqlite3.OperationalError:
        return -1
    finally:
        con.close()


def main() -> int:
    print("== ① 规格一致性 ==")
    for t, spec in F.SPECS.items():
        check(f"{t}: src={spec['src']} 在 axdata_source.TABLES 里", spec["src"] in SRC_TABLES)
    for t, spec in F.SPECS.items():
        missing = [c for c in spec["pk"] if c not in spec["cols"]]
        check(f"{t}: PK 列都在 cols 里", not missing, str(missing))
    check("EXTRA 不在任何 cols 里（否则 DDL 会重复列）",
          not any(c in spec["cols"] for c in F.EXTRA for spec in F.SPECS.values()))

    print("== ② 日期归一 ==")
    check("20260930 → 2026-09-30", F._iso("20260930") == "2026-09-30")
    check("2026-09-30 → 2026-09-30", F._iso("2026-09-30") == "2026-09-30")
    check("2026/09/30 → 2026-09-30", F._iso("2026/09/30") == "2026-09-30")
    check("空串 → None（不是 ''）", F._iso("") is None)
    check("None → None", F._iso(None) is None)
    check("'今天' → None（不编造日期）", F._iso("今天") is None)
    check("2026-09-30---2026-12-31（区间文本）→ None（不硬解析）",
          F._iso("2026-09-30---2026-12-31") is None)

    print("== ③ row_key 稳定性 ==")
    spec = F.SPECS["pledge_cninfo"]
    rec = {"symbol": "300751", "exchange": "SZSE", "stat_date": "20260929", "name": "迈为股份",
           "announcement_date": "20260929", "pledgor": "周剑", "pledgee": "华泰证券",
           "pledged_shares": 100.0, "pledged_total_share_pct": 1.0,
           "released_pledge_shares": None, "pledge_event": "某笔质押",
           "cumulative_pledge_total_share_pct": 2.0}
    a = F._norm(dict(rec), spec)
    b = F._norm(dict(rec), spec)
    check("同一输入 → 同一 row_key", a is not None and a == b)
    c = F._norm(dict(rec, pledged_shares=200.0), spec)
    check("不同输入 → 不同 row_key", c is not None and a != c)

    print("== ④ 假主键防护 ==")
    bad = F._norm(dict(rec, stat_date=""), spec)
    check("PK 列(stat_date)为空 → 整行返回 None", bad is None)
    gspec = F.SPECS["guarantee_cninfo"]
    bad2 = F._norm({"announcement_period": "", "symbol": "000001"}, gspec)
    check("PK 列(announcement_period)为空 → 整行返回 None", bad2 is None)

    print("== ⑤ PK 唯一致命校验 ==")
    row = F._norm(dict(rec), spec)
    try:
        F._assert_pk_unique("pledge_cninfo", spec, [row, row])
        check("重复行必须抛 AxWriteError", False, "没有抛错！")
    except F.AxWriteError as e:
        check("重复行必须抛 AxWriteError", "不唯一" in str(e))
    F._assert_pk_unique("pledge_cninfo", spec, [row, c])          # 不重复不得抛错
    check("不同 key 不抛错", True)

    print("== ⑥ 禁静默裁列 ==")
    df = pd.DataFrame([{"symbol": "000001"}])
    try:
        F._assert_columns("guarantee_cninfo", gspec, df)
        check("缺列必须抛 AxWriteError", False, "没有抛错！")
    except F.AxWriteError as e:
        check("缺列必须抛 AxWriteError", "缺少声明列" in str(e))
    cols = list(gspec["cols"])
    ok_df = pd.DataFrame([{c: None for c in cols}])
    extra = F._assert_columns("guarantee_cninfo", gspec, ok_df)
    check("列齐全时不抛错且无多余列", extra == [])
    extra2 = F._assert_columns("guarantee_cninfo", gspec,
                               pd.DataFrame([{**{c: None for c in cols}, "brand_new": 1}]))
    check("多出的业务列被如实报出（不静默）", extra2 == ["brand_new"])

    print("== ⑦ DDL ↔ COLS 对齐 ==")
    with tempfile.TemporaryDirectory() as td:
        tmp_db = Path(td) / "t.db"
        con = sqlite3.connect(str(tmp_db))
        F._ensure_schema(con)
        for t, sp in F.SPECS.items():
            got = [r[1] for r in con.execute(f'PRAGMA table_info("{t}")').fetchall()]
            want = list(sp["cols"]) + [c for c in F.EXTRA if c not in sp["cols"]]
            check(f"{t}: 建表列 == 声明列（含列序）", got == want, f"\n     got={got}\n    want={want}")
            # ★PK 比**集合**：`PRAGMA table_info` 的 pk 序号按**列定义顺序**返回，
            #   与 `PRIMARY KEY (...)` 里的书写顺序无关（唯一性是集合语义）⇒ 顺序不可比。
            #   真正的契约是 DDL 原文里的 PK 子句，故另查 `sqlite_master.sql`。
            pk = {r[1] for r in con.execute(f'PRAGMA table_info("{t}")').fetchall() if r[5]}
            check(f"{t}: 表内 PK 集合 == 声明 PK", pk == set(sp["pk"]), f"{sorted(pk)} != {sorted(sp['pk'])}")
            ddl = con.execute("SELECT sql FROM sqlite_master WHERE name=?", (t,)).fetchone()[0]
            clause = "PRIMARY KEY (" + ", ".join(f'"{c}"' for c in sp["pk"]) + ")"
            check(f"{t}: DDL 里的 PK 子句逐字一致", clause in ddl, clause)
        con.close()

        print("== ⑧ 端到端幂等（临时库） ==")
        old = F.DB
        F.DB = tmp_db
        try:
            r1 = F.sync(dry=False)
            r2 = F.sync(dry=False)
            ok1 = [t for t, v in r1["tables"].items() if v.get("status") == "ok"]
            new1 = sum(v.get("rows_new", 0) for v in r1["tables"].values())
            new2 = sum(v.get("rows_new", 0) for v in r2["tables"].values())
            check(f"第一次灌库有产出（{len(ok1)} 表 / 新增 {new1} 行）", len(ok1) >= 4 and new1 > 0)
            check(f"第二次重跑幂等：新增 {new2} 行 == 0", new2 == 0)
            # ★增量跳过（本批新增）：第二次必须**整批走 unchanged**（store mtime 未变），
            #   否则 4 个域共用同一写入器时会把 1,505,255 行的表重灌 4 次。
            n_unchanged = sum(1 for v in r2["tables"].values() if v.get("status") == "unchanged")
            check(f"第二次整批跳过（unchanged={n_unchanged}/{len(r2['tables'])}）",
                  n_unchanged == len(r2["tables"]), f"只有 {n_unchanged} 张跳过")
            # ★--force 必须无视增量判断（用于修库/换口径）
            r3 = F.sync(force=True)
            n_ok3 = sum(1 for v in r3["tables"].values() if v.get("status") == "ok")
            new3 = sum(v.get("rows_new", 0) for v in r3["tables"].values())
            check(f"--force 强制重灌（ok={n_ok3} 表）且新增仍为 0（{new3}）",
                  n_ok3 == len(r3["tables"]) and new3 == 0)
            check("台账表 _sync_state 存在且每表一行",
                  _meta_rows(tmp_db) == len(F.SPECS), f"{_meta_rows(tmp_db)} != {len(F.SPECS)}")
            same = all(r2["tables"][t].get("rows_after") == r1["tables"][t].get("rows_after")
                       for t in r1["tables"] if r1["tables"][t].get("status") == "ok")
            check("第二次重跑总行数不变", same)
            check("账本字段齐全（rows_before/written/new/after）",
                  all(k in v for v in r1["tables"].values() if v.get("status") == "ok"
                      for k in ("rows_before", "rows_written", "rows_new", "rows_after")))
            # ★本批实证：industry_pe 初版 PK 含可空列 ⇒ 实测丢 10 行（CA..CJ）。
            #   修好后 **跳过必须为 0**；这条断言就是防它复发。
            ip = r1["tables"].get("industry_pe_cninfo") or {}
            if ip.get("status") == "ok":
                check(f"industry_pe 不再因主键可空丢行（跳过={ip.get('skipped')}）",
                      ip.get("skipped") == 0)
                check(f"industry_pe 入库 == store 行数（{ip.get('kept')}/{ip.get('store_rows')}）",
                      ip.get("kept") == ip.get("store_rows"))
            pg = r1["tables"].get("pledge_cninfo") or {}
            if pg.get("status") == "ok":
                con = sqlite3.connect(str(tmp_db))
                cols = [r[1] for r in con.execute('PRAGMA table_info("pledge_cninfo")').fetchall()]
                n_id = con.execute("SELECT COUNT(*) FROM pledge_cninfo "
                                   "WHERE instrument_id IS NOT NULL").fetchone()[0]
                n_rk = con.execute("SELECT COUNT(DISTINCT row_key) FROM pledge_cninfo").fetchone()[0]
                n_all = con.execute("SELECT COUNT(*) FROM pledge_cninfo").fetchone()[0]
                con.close()
                check("pledge 保留 instrument_id（带后缀，便于与 bars.db join）", "instrument_id" in cols)
                check(f"pledge 的 instrument_id 全部非空（{n_id}/{n_all}）", n_id == n_all and n_all > 0)
                check(f"pledge 的 row_key 唯一（{n_rk}/{n_all}）", n_rk == n_all)
            if "listing_lifecycle" in ok1:
                con = sqlite3.connect(str(tmp_db))
                lo, hi = con.execute("SELECT MIN(trade_date), MAX(trade_date) FROM listing_lifecycle"
                                     ).fetchone()
                con.close()
                check(f"listing_lifecycle 日期以 ISO 落库（{lo}~{hi}）",
                      bool(lo) and len(lo) == 10 and lo[4] == "-" and len(hi) == 10)
        finally:
            F.DB = old

    print(f"\n== {PASS} PASS / {FAIL} FAIL ==")
    if FAILS:
        print("失败项：")
        for f in FAILS:
            print("  -", f)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
