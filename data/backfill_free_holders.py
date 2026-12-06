# -*- coding: utf-8 -*-
r"""data/backfill_free_holders.py — 十大流通股东**全历史**回补（★2026-10-04 新增）

缺口（已量化）
--------------
`holders.db::free_holders` 实测 **641,370 行 / 5,450 只 / 2003-12-31~2026-09-28**，
但**每票期数分布严重偏窄**：**5,236 只恰好只有 12 期**（期数最多者也只 14 期），
即绝大多数标的只有 **≈3 年**（如 000001.SZ = 2023-09-30~2026-06-30）。

根因（`data/sync_astock_data.py::sync_holders` 两道截断）
  · **第 1 道**：URL 里 `pageSize=200` 且**只取第 1 页**（无翻页）⇒ 最多 20 期；
  · **第 2 道**：`:432` `periods = sorted(...)[:12]` ⇒ 再砍到 **12 期**。

实测上游**可翻页取全史**（探针 `_tmp/hist/95_probe_holders.py`）：
    000001.SZ → 900 行 / **90 期** / 2003-12-31~2026-06-30
    600519.SH → 940 行 / **94 期** / 2003-12-31~2026-06-30
`result.total` / `result.pages` 上游返回 0，**不能信** ⇒ 本脚本按"**翻到空页或不足一页**"停止。

口径（与日更 `sync_holders` 完全一致，勿改）
    holder_type() 机构类型判别、`hold_change`/`change_ratio` 原样保列、`source='em_f10_freeholders'`、
    `_num()` 数值归一 —— 直接复用 `data/sync_astock_data.py` 的同名函数，避免两处口径漂移。

幂等：`INSERT OR REPLACE`，主键 `(end_date, code, holder_name)`（与日更同表同键）。

用法
----
    python data/backfill_free_holders.py --status
    python data/backfill_free_holders.py --limit 20 --dry-run     # 冒烟
    python data/backfill_free_holders.py                          # 全市场（可续跑）
    python data/backfill_free_holders.py --sleep 0.3 --workers 1
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

for _k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    import os
    os.environ.pop(_k, None)

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from data.cache import CACHE_DIR                                    # noqa: E402
from data.ro_connect import connect_ro                              # noqa: E402
from data.sync_astock_data import holder_type, http_get, _num       # noqa: E402  口径同源

DB = CACHE_DIR / "holders.db"
STATE = BASE / "logs" / "backfill_free_holders.json"
COLS = ["end_date", "code", "holder_name", "hold_num", "free_ratio", "hold_change",
        "change_ratio", "holder_type", "rank", "source", "updated_at"]


def codes_all() -> list[str]:
    """标的清单：stock_basic 全A（带后缀），失败则退回已有的 free_holders 清单。"""
    try:
        c = connect_ro((CACHE_DIR / "stock_basic.db").as_posix())
        out = [r[0] for r in c.execute("SELECT code FROM stock_basic ORDER BY code")]
        c.close()
        if out:
            return out
    except Exception:                                                # noqa: BLE001
        pass
    c = connect_ro(DB.as_posix())
    out = [r[0] for r in c.execute("SELECT DISTINCT code FROM free_holders ORDER BY code")]
    c.close()
    return out


def status() -> dict:
    c = connect_ro(DB.as_posix())
    try:
        n, ns, mn, mx = c.execute(
            "SELECT COUNT(*), COUNT(DISTINCT code), MIN(end_date), MAX(end_date) FROM free_holders").fetchone()
        dist = dict(c.execute(
            "SELECT k, COUNT(*) FROM (SELECT code, COUNT(DISTINCT end_date) k FROM free_holders "
            "GROUP BY code) GROUP BY k"))
        return {"rows": n, "codes": ns, "min": mn, "max": mx,
                "periods_per_code": {str(k): v for k, v in sorted(dist.items())}}
    finally:
        c.close()


def fetch_all(code: str, page_size: int, sleep: float, max_pages: int = 40) -> list[dict]:
    rows: list[dict] = []
    for pn in range(1, max_pages + 1):
        u = ("https://datacenter-web.eastmoney.com/api/data/v1/get?"
             "reportName=RPT_F10_EH_FREEHOLDERS&columns=ALL"
             "&filter=(SECUCODE%3D%22" + code.replace(".", "%2E") + "%22)"
             f"&pageNumber={pn}&pageSize={page_size}"
             "&sortColumns=END_DATE%2CHOLD_NUM&sortTypes=-1%2C-1&source=WEB&client=WEB")
        j = json.loads(http_get(u, "https://emweb.securities.eastmoney.com/", throttle_em=True))
        data = ((j.get("result") or {}) or {}).get("data") or []
        if not data:
            break
        rows += data
        if len(data) < page_size:
            break
        if sleep:
            time.sleep(sleep)
    return rows


def main() -> int:
    ap = argparse.ArgumentParser(description="十大流通股东全历史回补（可续跑）")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 只（冒烟）")
    ap.add_argument("--offset", type=int, default=0, help="从第 N 只开始（分片）")
    ap.add_argument("--page-size", type=int, default=500)
    ap.add_argument("--sleep", type=float, default=0.25)
    ap.add_argument("--force", action="store_true", help="忽略断点，重跑已是全史的票")
    args = ap.parse_args()

    if args.status:
        print(json.dumps(status(), ensure_ascii=False, indent=1))
        if STATE.exists():
            st = json.loads(STATE.read_text(encoding="utf-8"))
            print("断点已完成票数:", len(st.get("done", [])))
        return 0

    codes = codes_all()
    st = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {"done": []}
    done = set(st.get("done", []))
    todo = [c for c in codes if args.force or c not in done]
    if args.offset:
        todo = todo[args.offset:]
    if args.limit:
        todo = todo[:args.limit]
    print(f"[计划] 全A {len(codes)} 只；断点已完成 {len(done)}；本次处理 {len(todo)} 只")
    print(f"[现状] {json.dumps(status(), ensure_ascii=False)[:220]}")
    if args.dry_run:
        print("[dry-run] 前 10 只:", todo[:10])
        return 0
    if not todo:
        print("没有待跑的标的")
        return 0

    # ★2026-10-09（R334 同类事故）：本函数要 INSERT OR REPLACE INTO free_holders 并 commit，
    #   必须用**可写**连接。原先误用 connect_ro（= data.ro_connect.connect_ro，按构造是
    #   file:…?mode=ro 只读）⇒ 真跑必抛
    #   sqlite3.OperationalError: attempt to write a readonly database（抛点就是下面 :173 的
    #   executemany）。同类「只读连接执行写语句」缺陷现由
    #   validation/test_conn_mode_inventory.py::C4 全仓拦截。
    con = sqlite3.connect(str(DB), timeout=180)
    con.execute("PRAGMA busy_timeout=180000")
    con.execute("PRAGMA synchronous=NORMAL")
    t0, n_rows, ok, empty, fail = time.time(), 0, 0, 0, 0
    for i, code in enumerate(todo, 1):
        try:
            rows = fetch_all(code, args.page_size, args.sleep)
        except Exception as e:                                        # noqa: BLE001
            fail += 1
            print(f"  [FAIL] {code}: {type(e).__name__} {str(e)[:60]}", flush=True)
            time.sleep(1.0)
            continue
        if not rows:
            empty += 1
            done.add(code)
        else:
            now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            payload = []
            for r in rows:
                ed = str(r.get("END_DATE"))[:10]
                if len(ed) != 10:
                    continue
                hn = str(r.get("HOLDER_NAME") or "")
                payload.append((ed, code, hn, _num(r.get("HOLD_NUM")),
                                _num(r.get("FREE_HOLDNUM_RATIO")),
                                str(r.get("HOLD_NUM_CHANGE") or ""),
                                _num(r.get("CHANGE_RATIO")), holder_type(hn),
                                int(r.get("HOLDER_RANK") or 0), "em_f10_freeholders", now))
            con.executemany(
                f'INSERT OR REPLACE INTO free_holders ({",".join(COLS)}) '
                f'VALUES ({",".join("?" * len(COLS))})', payload)
            n_rows += len(payload)
            ok += 1
            done.add(code)
        if i % 25 == 0:
            con.commit()
            st["done"] = sorted(done)
            STATE.parent.mkdir(parents=True, exist_ok=True)
            STATE.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
            print(f"  {i}/{len(todo)} 只 | 成功 {ok} 空 {empty} 失败 {fail} | 本次 +{n_rows:,} 行 | "
                  f"{time.time()-t0:.0f}s", flush=True)
    con.commit()
    con.close()
    st["done"] = sorted(done)
    STATE.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
    print(f"\n[完成] 成功 {ok} / 空 {empty} / 失败 {fail}；本次写入 {n_rows:,} 行；"
          f"用时 {time.time()-t0:.0f}s")
    print("[终态]", json.dumps(status(), ensure_ascii=False)[:300])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
