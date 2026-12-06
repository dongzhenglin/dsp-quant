# -*- coding: utf-8 -*-
"""data/fetch_north_flow.py — 北向资金落库（补 DSHQuant 缺口 1，★2026-10-04 新增）

背景（为什么这是个真缺口）
--------------------------
★2026-10-04 实测：DSHQuant 既有 `data/` 下 `grep -ri "北向|north|hsgt"` **零命中** ——
本系统**此前完全没有北向资金这一类数据**（既没有表，也没有抓取脚本，更没有登记）。
北向是「外资流向」唯一的高频公开代理，缺它等于缺了一个大类资金面视角。
上游走 adata（东财 datacenter-web `RPT_MUTUAL_DEAL_HISTORY`），**统一取数层**是
`data/adata_source.py::north_flow()` —— 本脚本**只负责落库**，不重复实现口径。

★★ 两个必须在落库前处理掉的口径陷阱（细节与证据见 adata_source 模块 docstring）
------------------------------------------------------------------------------
1. **列名互换**：adata 把东财 `MUTUAL_TYPE=001`（沪股通）放进 `net_sgt`、`003`（深股通）放进 `net_hgt`。
   独立证据（本机直连东财，看 `LEAD_STOCKS_CODE` 领涨股后缀）：001 → 全是 `.SH`（600825.SH）；
   003 → 全是 `.SZ`（301190.SZ/000678.SZ/001330.SZ/002321.SZ/002238.SZ）。
   ⇒ 本表列名一律用**语义明确**的 `net_sh_connect` / `net_sz_connect`，
     让人**无法**把 `net_hgt` 当沪股通用（改名比加注释可靠）。
2. **2024-08-19 结构性断点**：监管取消北向净买入额披露后，东财 `NET_DEAL_AMT` 为 `null`，
   而 adata 在源码里做了盲目 `res.text.replace("null", "0")` ⇒ 落进来全是 `0.0`。
   ⇒ 本表对「日期 ≥ 2024-08-19 且 9 个金额列全 0」的行，金额写 **NULL**（不是 0），
     并置 `disclosed=0`。**禁止 `fillna(0)`**：那会把「不披露」读成「零净买入」。
     有效区间实测为 **2017-01-03 ~ 2024-08-16**（= 1,771 个已披露交易日）。

产出
----
`data/cache/north_flow.db::north_flow_daily`
    PK `(trade_date)`（★不是 `(trade_date, xxx)`：北向是市场级单序列，一天一行）
    列：trade_date, net_sh_connect, buy_sh_connect, sell_sh_connect,
        net_sz_connect, buy_sz_connect, sell_sz_connect,
        net_total, buy_total, sell_total, disclosed, source, updated_at
    单位：**元**（adata 源码把东财的万元 ×1e6）。

用法
----
    python data/fetch_north_flow.py              # 增量（默认）：只补库里没有的日期
    python data/fetch_north_flow.py --full       # 全量重建：2017-01-03 起重拉并清表重写
    python data/fetch_north_flow.py --stats      # 按年行数 / 未披露率 / 零值率（写文档用）
    python data/fetch_north_flow.py --dry-run    # 只看能取到多少，不落库
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
# ★2026-10-04：本脚本常被当脚本直接跑（`python data/fetch_north_flow.py`），
#   那时仓库根**不在 sys.path 上**，`from data.adata_source import ...` 会
#   ModuleNotFoundError: No module named 'data'（fetch_index_valuation.py 同款坑，实测踩到）。
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from data import adata_source as AS                                          # noqa: E402


def _db_path() -> Path:
    """落库路径（config/params.yaml → data.adata.north_db 可覆盖；缺省 data/cache/north_flow.db）。"""
    p = Path(str(AS._cfg().get("north_db") or "data/cache/north_flow.db"))
    return p if p.is_absolute() else BASE / p


_DDL = """
CREATE TABLE IF NOT EXISTS north_flow_daily (
    trade_date       TEXT PRIMARY KEY,   -- YYYY-MM-DD
    net_sh_connect   REAL,               -- 沪股通净买入（元）★不是 adata 的 net_sgt
    buy_sh_connect   REAL, sell_sh_connect REAL,
    net_sz_connect   REAL,               -- 深股通净买入（元）★不是 adata 的 net_hgt
    buy_sz_connect   REAL, sell_sz_connect REAL,
    net_total        REAL, buy_total REAL, sell_total REAL,
    disclosed        INTEGER NOT NULL DEFAULT 1,  -- 0 = 上游自 2024-08-19 起不再披露（金额为 NULL）
    source           TEXT, updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_nfd_disclosed ON north_flow_daily (disclosed, trade_date);
"""

_COLS = ["trade_date", "net_sh_connect", "buy_sh_connect", "sell_sh_connect",
         "net_sz_connect", "buy_sz_connect", "sell_sz_connect",
         "net_total", "buy_total", "sell_total", "disclosed", "source", "updated_at"]


def _conn() -> sqlite3.Connection:
    p = _db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(p), timeout=120)
    con.execute("PRAGMA busy_timeout=120000")
    con.executescript(_DDL)
    return con


def _db_max(con: sqlite3.Connection):
    """库内最新交易日；空库 → None。"""
    try:
        r = con.execute("SELECT MAX(trade_date) FROM north_flow_daily").fetchone()
        return r[0] if r and r[0] else None
    except sqlite3.OperationalError:
        return None


def _write(con: sqlite3.Connection, df, source: str) -> int:
    """幂等写入：PK(trade_date) + INSERT OR REPLACE ⇒ 重复跑结果一致。"""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    payload = []
    for r in df.itertuples(index=False):
        d = dict(zip(df.columns, r))
        # ★`_COLS[:-2]` = trade_date + 9 个金额列 + disclosed（11 列），再补 source/updated_at。
        #   曾写成 `[:-3]` → 把 disclosed 漏掉，全表默认成 1，「未披露」标记静默丢失。
        payload.append(tuple([d.get(c) for c in _COLS[:-2]] + [source, now]))
    con.executemany("INSERT OR REPLACE INTO north_flow_daily (%s) VALUES (%s)"
                    % (",".join(_COLS), ",".join("?" * len(_COLS))), payload)
    con.commit()
    return len(payload)


def stats(con: sqlite3.Connection) -> None:
    """按年行数 / 未披露率 / 已披露行里的「净额恰为 0」率 —— 供文档引用（★2026-10-04 实测）。"""
    tot, disc, undis = con.execute(
        "SELECT COUNT(*), SUM(disclosed=1), SUM(disclosed=0) FROM north_flow_daily").fetchone()
    mn, mx = con.execute("SELECT MIN(trade_date), MAX(trade_date) FROM north_flow_daily").fetchone()
    lastv = con.execute("SELECT MAX(trade_date) FROM north_flow_daily WHERE disclosed=1").fetchone()[0]
    print("[统计] 实测时间 %s" % datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    print("年份 | 行数 | 已披露 | 未披露(金额=NULL) | 已披露中净额恰为0")
    for y, n, d, u, z in con.execute(
            "SELECT substr(trade_date,1,4) y, COUNT(*), SUM(disclosed=1), SUM(disclosed=0), "
            "SUM(disclosed=1 AND net_total=0) FROM north_flow_daily GROUP BY y ORDER BY y"):
        zr = (100.0 * (z or 0) / d) if d else 0.0
        print("%s | %d | %d | %d | %.1f%%" % (y, n, d or 0, u or 0, zr))
    print("[统计] 合计 行=%d 已披露=%d 未披露=%d 区间=%s~%s 最后有效日=%s"
          % (tot, disc or 0, undis or 0, mn, mx, lastv))
    print("[统计] 未披露率=%.1f%%（口径：disclosed=0 的行金额为 NULL，不是 0）"
          % (100.0 * (undis or 0) / tot if tot else 0.0))


def main() -> int:
    ap = argparse.ArgumentParser(description="北向资金落库（adata → north_flow.db）")
    ap.add_argument("--full", action="store_true", help="全量重建：2017-01-03 起重拉并清表重写")
    ap.add_argument("--stats", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--start", default="", help="覆盖起始日 YYYY-MM-DD（缺省增量；--full 时缺省 2017-01-01）")
    args = ap.parse_args()

    con = _conn()
    try:
        if args.stats:
            stats(con)
            return 0

        cfg = AS._cfg()
        dmax = _db_max(con)
        rebuild = bool(args.full) or dmax is None
        if args.start:
            start = str(args.start)[:10]
        elif rebuild:
            start = str(cfg.get("north_history_start") or "2017-01-01")
        else:
            # ★增量：从库内最新日开始重取（**含**最后一天）——
            #   为什么要含最后一天：上游对最近一两个交易日会修订（补数/改数），
            #   从「次日」开始就会永久漏掉那次修订。成本只有 1 天，收益是自愈。
            start = dmax

        df = AS.north_flow(start)
        if df is None or len(df) == 0:
            print("[失败] adata 北向取数返回空（start=%s）；上游状态：%s"
                  % (start, AS.state().get("why", "")))
            return 1
        print("[取数] adata north_flow start=%s → %d 行 区间=%s~%s（列名已纠正：net_sh_connect=沪股通）"
              % (start, len(df), df["trade_date"].iloc[0], df["trade_date"].iloc[-1]))
        n_undis = int((df["disclosed"] == 0).sum())
        print("[取数] 其中未披露（2024-08-19 起上游停发净买入额，金额已置 NULL）= %d 行" % n_undis)

        if not rebuild:                                     # 增量：只吃新于库内最后一天的部分
            df = df[df["trade_date"] > dmax].reset_index(drop=True)
            print("[增量] 库内已有至 %s → 本次待写入 %d 行" % (dmax, len(df)))
        if args.dry_run:
            print("[dry-run] 不落库")
            return 0
        if len(df) == 0:
            print("[入库] north_flow %s → 0 行（已是最新）"
                  % datetime.now().strftime("%Y-%m-%d"))
        else:
            if rebuild:
                # --full：清表重写（保证「全量重建」语义；否则历史里被上游删掉的日期会残留）
                con.execute("DELETE FROM north_flow_daily")
            n = _write(con, df, source="adata:eastmoney:RPT_MUTUAL_DEAL_HISTORY")
            print("[入库] north_flow %s → %d 行" % (datetime.now().strftime("%Y-%m-%d"), n))

        tot = con.execute("SELECT COUNT(*) FROM north_flow_daily").fetchone()[0]
        d1 = con.execute("SELECT COUNT(*) FROM north_flow_daily WHERE disclosed=1").fetchone()[0]
        mn, mx = con.execute("SELECT MIN(trade_date), MAX(trade_date) FROM north_flow_daily").fetchone()
        lastv = con.execute(
            "SELECT MAX(trade_date) FROM north_flow_daily WHERE disclosed=1").fetchone()[0]
        print("[结果] rows=%d total=%d disclosed=%d first=%s last=%s last_disclosed=%s"
              % (len(df), tot, d1, mn, mx, lastv))
        return 0
    finally:
        con.close()


if __name__ == "__main__":
    sys.exit(main())
