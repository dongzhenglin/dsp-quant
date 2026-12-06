# -*- coding: utf-8 -*-
"""data/fetch_hsgt_flow.py — 沪深港通资金流落库 + 北向对账（capitalfarmer 能力清单，2026-10-04 新增）

背景（为什么这是个真缺口）
-------------------------
`data/cache/north_flow.db::north_flow_daily`（2026-10-04 adata 批）只有**北向**（沪股通+深股通）
的市场级净买入，**零南向**（港股通）。而南向（002 港股通沪 / 004 港股通深 / 006 南向合计）
**至今仍在正常披露**（实测 net_deal_amt 非空 192/192 行）⇒ 它是"内地资金去港股"的唯一
日频公开代理，缺它等于缺一半的资金面视角。

上游 `github.com/lemonche/capitalfarmer`（老东财 API 封装库）**35 个端点实测 32 个已死**
（302→东财首页 HTML / 6 字节 `120897` / ConnectTimeout；证据见
`D:\\DEEPSEEK\\_ext_repos\\capitalfarmer_probe\\PROBE_REPORT.md`），但其
**「6 类互港通口径（001/002/003/004/005/006）+ 单表 `RPT_MUTUAL_DEAL_HISTORY`」仍成立**，
已在现代端点重实现，落进「数据源软件」`store/hsgt_flow/`。本脚本**只负责落库**。

★★ 两个硬口径（照抄会错）
------------------------
1. **禁止 `fillna(0)`**：北向（001/003/005）的 `net_deal_amt` 自 **2024-08-19** 起
   官方停披露，上游给的是 **NULL**；南向（002/004/006）仍有真值。
   落库**保留 NULL** 并保留上游的 `net_disclosed`（0/1）标记
   ⇒ 消费前必须 `WHERE net_disclosed=1`，否则会把"不披露"读成"零净买入"。
   本脚本还会**主动断言**：`net_disclosed=0` 的行金额必须为 NULL（不是 0）——
   一旦上游/归一化环节把 NULL 填成 0，这里直接判失败而不是静默通过。
   ★另实测：`FUND_INFLOW` / `QUOTA_BALANCE` 六类**全为 null**（也停披露，本机 2026-10 采样窗口内
   384 行全空）⇒ 两列原样落 NULL，不回填、不换算 `quota_balance_text`。
2. **`mutual_type` 是主键的一半，不可省**：`(trade_date, mutual_type)` 实测 dup=0；
   只有 `trade_date` 会把 6 类塌成 1 类（静默丢 5/6）。

产出
----
`data/cache/north_flow.db`（**既有库**，与 `north_flow_daily` 同库，便于对账）新增表
`hsgt_flow_daily`：
    PK `(trade_date, mutual_type)`
    列＝store parquet 全部列（21）+ `updated_at`
    单位：`*_amt` / `hold_market_cap`＝**元**；`*_rate`＝百分数；`deal_num`＝笔。
    `mutual_type`：001 北向·沪股通 / 003 北向·深股通 / 005 北向·合计 /
                  002 南向·港股通(沪) / 004 南向·港股通(深) / 006 南向·合计。
    `net_disclosed`：1＝该行 `net_deal_amt` 真实披露；0＝上游停披露（金额为 NULL）。

★★ **北向断点（务必先看 `--stats` 打印的 MAX(trade_date)）**：上游该报告的**最近窗口**
由数据源软件按锚点滚动取（实测本次 = 2026-07-02 ~ 2026-09-30 共 64 个交易日），
而 `net_deal_amt` 自 2024-08-19 起对北向为 NULL ⇒ 本表**不会**让北向净买入"复活"。

用法
----
    python -X utf8 data/fetch_hsgt_flow.py              # 增量幂等（按 PK 落库）
    python -X utf8 data/fetch_hsgt_flow.py --stats      # 每类行数/日期范围/非空数 + 北向对账
    python -X utf8 data/fetch_hsgt_flow.py --dry-run
    python -X utf8 data/fetch_hsgt_flow.py --full       # 清表重建（★不得进计划任务）
    python -X utf8 data/fetch_hsgt_flow.py --start 2026-07-01 --end 2026-09-30

★失败三态：缺 store 文件 → `CapitalfarmerUnavailable`（exit 2）；文件存在但 0 行 → `[空]` 正常退出；
  写入失败/口径断言不过 → exit 1。  ★**北向对账重叠日期为 0 是合法结果**（两个区间不相交），
  脚本会如实打印「0 条可比」，**不会**编一个"一致"出来。
  ★★**对账前必须把本表金额 ×1e6 换算成元**（本表＝百万元、`north_flow_daily`＝元）——
  不换算会得到"1,771 条全不一致"的**假结论**（实测踩到；换算后中位差 0 元，见 UNIT_NOTE 证据③）。
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from data import capitalfarmer_source as CS                                   # noqa: E402

TABLE = "hsgt_flow_daily"
PK = ["trade_date", "mutual_type"]
TAIL_COLS = ["updated_at"]
PEER = "north_flow_daily"          # 既有北向表（只读，本脚本绝不改它）
TOL = 1.5                          # 对账容差（元）。★为什么不是 1.0：adata 用 `math.ceil` 最多 +1 元，
                                   #   再叠加 float 表示误差（实测 |差| = 1.0000001~1.000003）⇒ 1.0 会误报 22 条。
                                   #   1.5 元不会掩盖单位错（单位错时差值是 **1e6 倍量级**，不是 1 元）。

TYPE_NAME = {"001": "北向·沪股通", "003": "北向·深股通", "005": "北向·合计",
             "002": "南向·港股通(沪)", "004": "南向·港股通(深)", "006": "南向·合计"}

# ★★ 单位（2026-10-04 实测得出，**与 store manifest 写的"元"不一致**）：
#   本表金额列是**上游原始值**，量级为**百万元**（×1e6 得元）。三条实测证据：
#   ① 同一上游报告 `RPT_MUTUAL_DEAL_HISTORY`、同字段：adata 在
#      `adata/sentiment/north_flow.py:109-117` 用 `math.ceil(x * 1000000)` 得到**元**，
#      其 2024-08-16 的 001 买入 = 22,080,140,000 元（220.8 亿元，量级合理）；
#      而本 store 里同类字段是 1e4~1e5 量级（如 001 的 deal_amt = 101,257.88）⇒ 正好差 1e6。
#   ② 内部自洽：`deal_amt / deal_num` = 101,257.88×1e6 / 5,269,396 = **19,216 元/笔**
#      （沪股通单笔均额合理）；若把 store 值当"元"，则为 0.019 元/笔，**荒谬**。
#   ③ ★**跨源逐日对账直接证实**（扩到全历史后，2026-10-04 实测）：与本库既有
#      `north_flow_daily.net_total`（**元**，来自 adata）在 2017-01-03~2024-08-16 上
#      **1,771 个可比日**，**×1e6 换算后 |差| 中位 = 0.0 元、最大 = 1.00001 元、1,749/1,771 条 ≤1 元**
#      （差异仅来自 adata 的 `math.ceil` 取整）⇒ 单位、来源、披露窗口三者互证。
#   ⇒ 本脚本**落库时原样不乘系数**（自创换算比填错更危险），**对账时显式 ×1e6 转换**（见 reconcile()），
#     并在打印与文档里钉死这个陷阱。
UNIT_SCALE = 1000000               # 本表金额列 → 元 的换算因子（★对账专用；落库不换算）
UNIT_NOTE = ("金额列＝上游原始值，实测量级＝**百万元**（×1e6 得元；store manifest 写的'元'与实测不符，"
             "依据见本文件 UNIT_NOTE 注释）")


def _db_path() -> Path:
    return CS.db_path("hsgt_flow_db")


def _py(v: Any) -> Any:
    if v is None:
        return None
    if isinstance(v, float):
        return None if pd.isna(v) else float(v)
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, (int, str, bytes)):
        return v
    try:
        if pd.isna(v):
            return None
    except (TypeError, ValueError):
        pass
    if hasattr(v, "item"):
        try:
            v = v.item()
        except Exception:                                            # noqa: BLE001
            pass
    return v if isinstance(v, (int, float, str, bytes)) else str(v)


def _sqltype(series: pd.Series) -> str:
    k = series.dtype.kind
    if k in ("i", "u", "b"):
        return "INTEGER"
    if k == "f":
        return "REAL"
    return "TEXT"


def _conn() -> sqlite3.Connection:
    p = _db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(p), timeout=120)
    con.execute("PRAGMA busy_timeout=120000")
    return con


def _sync_schema(con: sqlite3.Connection, df: pd.DataFrame) -> List[str]:
    cols = list(df.columns)
    have = [r[1] for r in con.execute(f'PRAGMA table_info("{TABLE}")')]
    if not have:
        defs = ", ".join(f'"{c}" {_sqltype(df[c])}' for c in cols)
        con.execute(f'CREATE TABLE "{TABLE}" ({defs})')
        have = cols
    else:
        for c in cols:
            if c not in have:
                con.execute(f'ALTER TABLE "{TABLE}" ADD COLUMN "{c}" {_sqltype(df[c])}')
                have.append(c)
                print(f"[schema] {TABLE} 新增列 {c}（上游字段演进，自动跟上）")
    # ★尾部列（updated_at）由本脚本写、不在 store 里 ⇒ 也要在这里保证存在
    for c in TAIL_COLS:
        if c not in have:
            con.execute(f'ALTER TABLE "{TABLE}" ADD COLUMN "{c}" TEXT')
            have.append(c)
    for c in PK:
        if c not in have:
            raise RuntimeError(f"{TABLE} 的 PK 列 {c} 不在数据里（列={cols}）")
    con.execute(f'CREATE UNIQUE INDEX IF NOT EXISTS "ux_{TABLE}_pk" ON "{TABLE}" ('
                + ", ".join(f'"{c}"' for c in PK) + ")")
    con.execute(f'CREATE INDEX IF NOT EXISTS "ix_{TABLE}_type" ON "{TABLE}" (mutual_type, trade_date)')
    return have


def _assert_disclosure(df: pd.DataFrame) -> None:
    """★★ 口径断言：`net_disclosed=0` 的行金额**必须为 NULL**（不是 0）。

    这是防"某个环节偷偷 fillna(0)"的最后一道闸 —— 一旦被填成 0，本脚本**判失败**，
    而不是让"不披露"混成"零净买入"流进下游。
    """
    if "net_disclosed" not in df.columns or "net_deal_amt" not in df.columns:
        raise RuntimeError(f"{TABLE}: 缺 net_disclosed / net_deal_amt 列，无法验证披露口径")
    d0 = df[df["net_disclosed"] == 0]
    bad0 = int(d0["net_deal_amt"].notna().sum())
    d1 = df[df["net_disclosed"] == 1]
    miss1 = int(d1["net_deal_amt"].isna().sum())
    print("[口径] net_disclosed=0 → %d 行（金额必须 NULL，实测非 NULL %d 行）｜ "
          "net_disclosed=1 → %d 行（金额缺失 %d 行）" % (len(d0), bad0, len(d1), miss1))
    if bad0:
        raise RuntimeError(
            f"net_disclosed=0 却有 {bad0} 行 net_deal_amt 非 NULL ⇒ 上游停披露的值被填上了"
            f"（禁止 fillna(0)）；拒绝落库")
    if miss1:
        print("[口径] ⚠ net_disclosed=1 却有 %d 行金额为空 —— 如实落 NULL，不补值" % miss1)
    bad = {c: int(df[c].isna().sum()) for c in PK if int(df[c].isna().sum())}
    if bad:
        raise RuntimeError(f"{TABLE} 的 PK 列存在 NULL（{bad}）⇒ 假主键，拒绝落库")


def ingest(dry_run: bool = False, full: bool = False,
           start: str = "", end: str = "") -> Dict[str, Any]:
    df = CS.hsgt_flow(must_exist=True)                             # ★缺文件抛错
    res: Dict[str, Any] = {"store_rows": int(len(df))}
    src = ""
    if "source" in df.columns and len(df):
        vals = [str(x) for x in df["source"].dropna().unique().tolist()]
        src = vals[0] if vals else ""
    if (start or end) and "trade_date" in df.columns:
        s = df["trade_date"].astype(str)
        if start:
            df = df[s >= start]
            s = df["trade_date"].astype(str)
        if end:
            df = df[s <= end]
        df = df.reset_index(drop=True)
    if not len(df.columns):
        print("[跳过] store 文件既无行也无列")
        return res
    _assert_disclosure(df)
    tmin, tmax = str(df["trade_date"].min()), str(df["trade_date"].max())
    print("[取数] store/hsgt_flow：%d 行｜mutual_type %s｜区间 %s ~ %s"
          % (res["store_rows"], sorted(df["mutual_type"].astype(str).unique().tolist()), tmin, tmax))
    print("[单位] %s ⇒ **不做任何换算**，消费前先与 north_flow_daily 的元值对量级" % UNIT_NOTE)
    res.update({"write_rows": int(len(df)), "date_min": tmin, "date_max": tmax, "source": src})

    con = _conn()
    try:
        if dry_run:
            print("[dry-run] %s 不落库（待写 %d 行）" % (TABLE, len(df)))
            return res
        have = _sync_schema(con, df)
        if full:
            n_del = con.execute(f'SELECT COUNT(*) FROM "{TABLE}"').fetchone()[0]
            con.execute(f'DELETE FROM "{TABLE}"')
            con.commit()
            print("[full] %s 清表：删除 %d 行" % (TABLE, n_del))
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        out_cols = list(dict.fromkeys([c for c in have if c in df.columns]
                                      + [c for c in TAIL_COLS if c not in have]))
        payload = []
        for r in df.itertuples(index=False, name=None):
            d = dict(zip(df.columns, [_py(v) for v in r]))
            d["updated_at"] = now
            payload.append(tuple(d.get(c) for c in out_cols))
        con.executemany('INSERT OR REPLACE INTO "%s" (%s) VALUES (%s)'
                        % (TABLE, ",".join(f'"{c}"' for c in out_cols),
                           ",".join("?" * len(out_cols))), payload)
        con.commit()
        tot = con.execute(f'SELECT COUNT(*) FROM "{TABLE}"').fetchone()[0]
        dup = con.execute(
            'SELECT COUNT(*) FROM (SELECT %s FROM "%s" GROUP BY %s HAVING COUNT(*)>1)'
            % (",".join(f'"{c}"' for c in PK), TABLE, ",".join(f'"{c}"' for c in PK))
        ).fetchone()[0]
        res.update({"written": len(payload), "table_rows": int(tot), "pk_dup": int(dup)})
        print("[入库] %s %s → 写入 %d 行 / 表内合计 %d 行 / PK 重复 %d"
              % (TABLE, datetime.now().strftime("%Y-%m-%d"), len(payload), tot, dup))
    finally:
        con.close()
    return res


def reconcile(con: sqlite3.Connection) -> Dict[str, Any]:
    """★北向对账：同库 `north_flow_daily.net_total`（元） vs 本表 `(005).net_deal_amt`（**百万元**）。

    只在**两边都披露**的日期上比（`north_flow_daily.disclosed=1` 且本表 `net_disclosed=1`），
    比较前把本表金额 **×UNIT_SCALE（1e6）换算成元**（★不换算就会得到"1,771 条全不一致"的假结论 —— 实测踩到）。
    重叠为 0 条时如实打印 —— 不编造一致性。
    """
    out: Dict[str, Any] = {}
    has_peer = con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                           (PEER,)).fetchone()
    has_self = con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                           (TABLE,)).fetchone()
    print("\n[对账] 北向：%s.net_total（元） ↔ %s(mutual_type='005').net_deal_amt（百万元，比较前 ×%d）"
          "（两边都 disclosed=1）" % (PEER, TABLE, UNIT_SCALE))
    if not has_peer or not has_self:
        print("  ✗ 无法对账：%s%s" % ("" if has_peer else f"{PEER} 不存在；",
                                      "" if has_self else f"{TABLE} 不存在（先跑一次落库）"))
        out["reason"] = "missing_table"
        return out
    nf_min, nf_max = con.execute(f"SELECT MIN(trade_date), MAX(trade_date) FROM {PEER}").fetchone()
    nf_d_min, nf_d_max = con.execute(
        f"SELECT MIN(trade_date), MAX(trade_date) FROM {PEER} WHERE disclosed=1").fetchone()
    hs_min, hs_max = con.execute(
        f"SELECT MIN(trade_date), MAX(trade_date) FROM {TABLE}").fetchone()
    hs_d_min, hs_d_max = con.execute(
        f"SELECT MIN(trade_date), MAX(trade_date) FROM {TABLE} "
        f"WHERE mutual_type='005' AND net_disclosed=1").fetchone()
    print("  %s 全区间 %s ~ %s ｜ 已披露区间 %s ~ %s" % (PEER, nf_min, nf_max, nf_d_min, nf_d_max))
    print("  %s(005) 全区间 %s ~ %s ｜ 已披露区间 %s ~ %s" % (TABLE, hs_min, hs_max, hs_d_min, hs_d_max))
    rows = con.execute(
        f'SELECT n.trade_date, n.net_total, h.net_deal_amt FROM "{PEER}" n '
        f'JOIN "{TABLE}" h ON h.trade_date = n.trade_date AND h.mutual_type = \'005\' '
        f'WHERE n.disclosed = 1 AND h.net_disclosed = 1 ORDER BY n.trade_date').fetchall()
    print("  可比日期（两边都披露）= %d 条" % len(rows))
    out["comparable"] = len(rows)
    if not rows:
        print("  → 0 条 ⇒ **本次无法对账**：两个「已披露」区间不相交。"
              "这是事实证据，**不是**「一致」（不要把它读成对账通过）。")
        print("     若要真对账，需让 store/hsgt_flow 覆盖 %s ~ %s"
              "（数据源软件侧 `--date 2014-11-17 --date-end <今>` 或把取数锚点前移）"
              % (nf_d_min or "?", nf_d_max or "?"))
        out["consistent"] = None
        return out
    # ★显式单位换算：本表值（百万元）×1e6 → 元，再与 north_flow_daily（元）比。
    diffs = [(d, a, (None if b is None else float(b) * UNIT_SCALE),
              (None if (a is None or b is None) else abs(float(a) - float(b) * UNIT_SCALE)))
             for d, a, b in rows]
    ok = [x for x in diffs if x[3] is not None and x[3] <= TOL]
    bad = [x for x in diffs if x[3] is None or x[3] > TOL]
    mx = max((x[3] for x in diffs if x[3] is not None), default=None)
    print("  换算后一致（|差| ≤ %.1f 元）= %d 条 ｜ 不一致 = %d 条 ｜ 最大 |差| = %s 元"
          % (TOL, len(ok), len(bad), "%.6f" % mx if mx is not None else "n/a"))
    if bad:
        print("  差异样例（最多 10 条；trade_date | north_flow.net_total(元) | "
              "hsgt_flow(005) 换算后(元) | |差|(元)）:")
        for d, a, b, df_ in bad[:10]:
            print("    %s | %s | %s | %s" % (d, a, b, df_))
    else:
        print("  ✓ 全部一致（同源同事实：两边都来自东财 RPT_MUTUAL_DEAL_HISTORY；"
              "差异只可能来自 adata 的 math.ceil 取整，≤1 元）")
    out.update({"consistent": len(bad) == 0, "n_ok": len(ok), "n_bad": len(bad), "max_abs_diff": mx,
                "unit_scale": UNIT_SCALE})
    return out


def stats() -> None:
    """供文档引用（★2026-10-04 实测）：每类行数/日期范围/非空金额数 + net_disclosed 分布 + 北向对账。"""
    con = _conn()
    try:
        print("[统计] 实测时间 %s ｜ 库 %s" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), _db_path()))
        ex = con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                         (TABLE,)).fetchone()
        if not ex:
            print("[%s] 表不存在（先跑一次落库）" % TABLE)
            return
        tot = con.execute(f'SELECT COUNT(*) FROM "{TABLE}"').fetchone()[0]
        dup = con.execute(
            'SELECT COUNT(*) FROM (SELECT %s FROM "%s" GROUP BY %s HAVING COUNT(*)>1)'
            % (",".join(f'"{c}"' for c in PK), TABLE, ",".join(f'"{c}"' for c in PK))
        ).fetchone()[0]
        print("[%s] 行=%d ｜ PK(%s) 重复=%d" % (TABLE, tot, ",".join(PK), dup))
        print("  net_disclosed 分布: %s"
              % dict(con.execute(f'SELECT net_disclosed, COUNT(*) FROM "{TABLE}" GROUP BY 1')))
        print("mutual_type | 名称 | 行数 | 日期范围 | 唯一日期 | net_deal_amt 非空 | net_disclosed=1")
        for mt, n, mn, mx, nd, nn, d1 in con.execute(
                f'SELECT mutual_type, COUNT(*), MIN(trade_date), MAX(trade_date), '
                f'COUNT(DISTINCT trade_date), SUM(net_deal_amt IS NOT NULL), '
                f'SUM(net_disclosed=1) FROM "{TABLE}" GROUP BY mutual_type ORDER BY mutual_type'):
            print("%s | %s | %d | %s ~ %s | %s | %d | %d"
                  % (mt, TYPE_NAME.get(str(mt), "?"), n, mn, mx, nd, int(nn or 0), int(d1 or 0)))
        print("  ★金额列非空分布（全表）: %s"
              % {c: int(con.execute(
                  f'SELECT SUM("{c}" IS NOT NULL) FROM "{TABLE}"').fetchone()[0] or 0)
                 for c in ("net_deal_amt", "deal_amt", "buy_amt", "sell_amt",
                           "accum_deal_amt", "fund_inflow", "quota_balance", "hold_market_cap")})
        print("  北向断言复核: mutual_type IN ('001','003','005') 且 net_disclosed=0 的行数 = %d ｜ "
              "其中 net_deal_amt 非空 = %d（必须为 0）"
              % tuple(con.execute(
                  f"SELECT COUNT(*), SUM(net_deal_amt IS NOT NULL) FROM \"{TABLE}\" "
                  f"WHERE mutual_type IN ('001','003','005') AND net_disclosed=0").fetchone()))
        print("  ★单位: %s" % UNIT_NOTE)
        reconcile(con)
    finally:
        con.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="沪深港通资金流落库（store/hsgt_flow → north_flow.db）")
    ap.add_argument("--stats", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--full", action="store_true", help="清表重建（★不得进计划任务）")
    ap.add_argument("--start", default="", help="仅落 trade_date >= YYYY-MM-DD")
    ap.add_argument("--end", default="", help="仅落 trade_date <= YYYY-MM-DD")
    args = ap.parse_args()
    if args.stats:
        stats()
        return 0
    try:
        res = ingest(dry_run=args.dry_run, full=args.full, start=args.start, end=args.end)
    except CS.CapitalfarmerUnavailable as e:
        print("[失败] 取数层不可用（缺 store 文件）：%s" % e)
        return 2
    if args.dry_run:
        return 0
    if res.get("write_rows", 0) == 0:
        print("[空] 本次 0 行（★文件存在但上游按规矩没数据，不是接口坏）")
    print("[结果] store=%s 行 → 写入=%s ｜ 表内 %s 行 ｜ 区间 %s ~ %s"
          % (res.get("store_rows"), res.get("written"), res.get("table_rows"),
             res.get("date_min"), res.get("date_max")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
