# -*- coding: utf-8 -*-
"""data/backfill_margin_stock.py — 两融**个股级**历史回补（2010-2015 缺口），★2026-10-02。

背景（审计 + 独立调查实测）：
  · `rzrq_stock.db::margin_stock` 只有 **2016-01-04 起**（4,938,005 行 / 3,867 主体），2016 前 0 行；
  · 上游东财 `RPTA_WEB_RZRQ_GGMX`（逐票明细）**从两融开闸 2010-03-31 起就有**：
    2010-05-04 有 85 只、2013-06-25 有 507 只、2015-06-12 有 912 只；逐票求和与市场级
    `rzrq_full.db::margin_market` **精确到分一致**（2015-06-12：22,169.97 亿 = 史实峰值）；
  · 该表**没有**可重复写入器（唯一写入者是一次性迁移 `data/migration/m06_base.py`，其源目录已不存在，
    且它会先 unlink 现有库 → 不可重跑）→ 故由本脚本按**现有 schema** 补写。

★口径纪律（历史：曾只写 4 列；2026-11-27 复核后已写全 8 列）：
  独立调查实测 2016+ 既有数据里 **4 列曾是坏的**（比值恒 10000 / 列义错位）：
    `finance_repay` = RQMCL(融券卖出量)×10000、`slo_repay` = RQCHL×10000、
    `slo_net` = RQJMG×10000、`slo_sell_amount` 实际装的是 RZCHE(融资偿还额)。
  ★那 4 列已在 **2026-10-02** 由 `data/fix_margin_stock_columns.py` 就地修复
  （备份表 `margin_stock_fix4_bak`），此后本脚本**写全 8 列**（见下方"v2"注释：
  `finance_repay←RZCHE`、`slo_sell_amount←RQMCL`、`slo_repay←RQCHL`、`slo_net←RQJMG`）。
  2026-11-27 复核（`validation/test_margin_stock_contract.py` 守着）：
  2010-2015 与 2016+ **两段 4 列 NULL 均为 0**，且融资/融券两条恒等式**违约 0 行**（融券是精确相等）。
  已知上游边界：日历日 **06-30 / 12-31**（工作日时）逐票系统性缺行 —— 本脚本如实记为 upstream_empty。

用法：
    python data/backfill_margin_stock.py --dry-run                 # 只报计划与现状
    python data/backfill_margin_stock.py --until 2010-06-30        # 小样本
    python data/backfill_margin_stock.py                           # 全量 2010-03-31 → 2015-12-31（后台）
    python data/backfill_margin_stock.py --status                  # 只看覆盖
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
BASE = Path(__file__).resolve().parent.parent
import sys  # noqa: E402  脚本方式运行时需要
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))
from data.ro_connect import connect_ro  # noqa: E402  ★只读连接统一入口（含 -wal/文件头守卫）
DB = BASE / "data" / "cache" / "rzrq_stock.db"
BARS = BASE / "data" / "cache" / "bars.db"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"
URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
REPORT = "RPTA_WEB_RZRQ_GGMX"
SOURCE = "eastmoney:RPTA_WEB_RZRQ_GGMX"
PAGE = 500


def _trade_days(start: str, end: str) -> list:
    """窗口内交易日：用本地 bars.db 的上证综指（SH.000001，1990 起）日期 —— 权威本地来源，不猜。"""
    con = connect_ro(BARS.as_posix(), timeout=30)
    try:
        rows = con.execute("SELECT DISTINCT date FROM daily_bar WHERE code='SH.000001' "
                           "AND date BETWEEN ? AND ? ORDER BY date", (start, end)).fetchall()
    finally:
        con.close()
    return [r[0] for r in rows]


def _fetch_page(day: str, page: int, retries: int = 3) -> dict:
    qs = urllib.parse.urlencode({"reportName": REPORT, "columns": "ALL", "pageSize": PAGE,
                                 "pageNumber": page, "filter": "(DATE='%s')" % day,
                                 "source": "WEB", "client": "WEB"})
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(URL + "?" + qs, headers={
                "User-Agent": UA, "Referer": "https://data.eastmoney.com/rzrq/"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:                                        # noqa: BLE001
            last = e
            time.sleep(0.6 * (i + 1))
    raise RuntimeError("取数失败: %s" % str(last)[:120])


def fetch_day(day: str) -> tuple:
    """取某日全部页 → (行列表, 错误)。"""
    try:
        j = _fetch_page(day, 1)
        res = j.get("result") or {}
        pages = int(res.get("pages") or 0)
        data = list(res.get("data") or [])
        for p in range(2, pages + 1):
            j2 = _fetch_page(day, p)
            data += list((j2.get("result") or {}).get("data") or [])
        return data, ""
    except Exception as e:                                            # noqa: BLE001
        return [], "%s: %s" % (type(e).__name__, str(e)[:120])


def _num(x):
    try:
        return float(x) if x is not None and x != "" else None
    except (TypeError, ValueError):
        return None


def upsert(rows: list, day: str, force: bool = False) -> int:
    """按现有 schema 写入（★2026-10-02 二次修订：**写全 8 列**）。

    列义（与 `data/fix_margin_stock_columns.py` 修复后的语义一致，别再按列名直觉填）：
        finance_balance  ← RZYE  融资余额(元)      slo_volume       ← RQYL  融券余量(股)
        finance_buy      ← RZMRE 融资买入额(元)    finance_net      ← RZJME 融资净买入(元)
        finance_repay    ← RZCHE 融资偿还额(元)    slo_sell_amount  ← RQMCL 融券卖出量(股)
        slo_repay        ← RQCHL 融券偿还量(股)    slo_net          ← RQJMG 融券净增(股)

    历史：首版只写 4 列、另 4 列留 NULL，是为了**避免复制当时尚未修复的 4 列缺陷**
    （那时这两列命名互换、另两列被误 ×10000）。该缺陷已于同日修复（备份 `margin_stock_fix4_bak`），
    因此**不再需要留空**：同事实测发现 2016-2019 那 100 万行的 4 列全 NULL，会让
    `slo_net`/`finance_repay` 类因子在这 4 年直接全空 → 本版改为写全 8 列并全量重灌。

    ★幂等注意：`margin_stock` **没有唯一索引**，`INSERT OR REPLACE` 不会去重 → `--force` 必须先 DELETE 当日。
    """
    con = sqlite3.connect(str(DB), timeout=300)
    try:
        con.execute("PRAGMA busy_timeout=300000")
        if force:
            con.execute("DELETE FROM margin_stock WHERE date=?", (day,))
        payload = []
        for r in rows:
            c = str(r.get("SCODE") or "").strip()
            if not c or not c.isdigit():
                continue
            payload.append((c, day,
                            _num(r.get("RZYE")),          # finance_balance 融资余额(元)
                            _num(r.get("RQYL")),          # slo_volume      融券余量(股)
                            _num(r.get("RZMRE")),         # finance_buy     融资买入额(元)
                            _num(r.get("RQMCL")),         # slo_sell_amount 融券卖出量(股)
                            _num(r.get("RZCHE")),         # finance_repay   融资偿还额(元)
                            _num(r.get("RQCHL")),         # slo_repay       融券偿还量(股)
                            _num(r.get("RZJME")),         # finance_net     融资净买入(元)
                            _num(r.get("RQJMG")),         # slo_net         融券净增(股)
                            SOURCE))
        con.executemany(
            "INSERT INTO margin_stock (code,date,finance_balance,slo_volume,finance_buy,"
            "slo_sell_amount,finance_repay,slo_repay,finance_net,slo_net,source) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)", payload)
        con.commit()
        return len(payload)
    finally:
        con.close()


def existing_days() -> set:
    # ★不能用 immutable=1：对"正在被写入"的库会 torn read（同伴实测报 database disk image malformed）。
    con = sqlite3.connect("file:%s?mode=ro" % DB.as_posix(), uri=True, timeout=60)
    try:
        return {r[0] for r in con.execute("SELECT DISTINCT date FROM margin_stock WHERE date<'2016-01-01'")}
    finally:
        con.close()


def coverage() -> dict:
    con = sqlite3.connect("file:%s?mode=ro" % DB.as_posix(), uri=True, timeout=60)
    try:
        n, c, mn, mx = con.execute("SELECT COUNT(*),COUNT(DISTINCT code),MIN(date),MAX(date) "
                                   "FROM margin_stock").fetchone()
        pre = con.execute("SELECT COUNT(*) FROM margin_stock WHERE date<'2016-01-01'").fetchone()[0]
        return {"rows": n, "codes": c, "min": mn, "max": max(mx, ""), "rows_before_2016": pre}
    finally:
        con.close()


def audit_days(ratio: float = 0.5, window: int = 21) -> list:
    """找出"覆盖异常偏低"的交易日：当日行数 < 相邻 ±window 天中位数的 ratio 倍（或为 0）。

    用途：上游按日分页取数时若撞上网络/DNS 抖动，那一天就会停在旧（窄）数据上；
    `--force` 全量重跑一次要 ~1.7 小时，而本函数能把"需要重跑的日"缩到个位数。
    返回 [(日期, 当日行数, 邻域中位数)]，按日期升序，只覆盖 2010-03-31 起的交易日。
    """
    days = _trade_days("2010-03-31", "2026-09-07")
    con = sqlite3.connect("file:%s?mode=ro" % DB.as_posix(), uri=True, timeout=120)
    try:
        cnt = {r[0]: r[1] for r in con.execute(
            "SELECT date, COUNT(*) FROM margin_stock WHERE date>='2010-03-31' GROUP BY date")}
    finally:
        con.close()
    out = []
    for i, d in enumerate(days):
        lo, hi = max(0, i - window), min(len(days), i + window + 1)
        nb = sorted(cnt.get(days[j], 0) for j in range(lo, hi) if j != i)
        med = nb[len(nb) // 2] if nb else 0
        n = cnt.get(d, 0)
        if med and n < med * ratio:
            out.append((d, n, med))
        elif not med and n == 0:
            out.append((d, 0, 0))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="两融个股历史回补（2010-2015，B 方案：只写 4 个已证列）")
    ap.add_argument("--since", default="2010-03-31")
    ap.add_argument("--until", default="2015-12-31")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--force", action="store_true", help="已有数据的日期也重取")
    ap.add_argument("--audit-days", action="store_true",
                    help="只审计不写库：列出「当日行数 < 邻域中位数一半」的日期（网络抖动留下的窄日）")
    ap.add_argument("--days", default="", help="只处理这些日期（逗号分隔，配合 --force 定向补窄日）")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--status", action="store_true")
    args = ap.parse_args()

    cov0 = coverage()
    print("[现状] %s" % json.dumps(cov0, ensure_ascii=False))

    if args.audit_days:
        bad = audit_days()
        print("[审计] 覆盖异常偏低（< 邻域中位数 50%%）的交易日 %d 天：" % len(bad))
        for d, n, med in bad[:60]:
            print("   %s  当日 %-7d 邻域中位数 %d" % (d, n, med))
        if len(bad) > 60:
            print("   …（其余 %d 天省略）" % (len(bad) - 60))
        print("[建议] 定向重跑：--days \"%s\" --force" % ",".join(d for d, _, _ in bad[:60]))
        return 0

    if args.days:
        days = [d.strip() for d in args.days.split(",") if d.strip()]
        done = existing_days()
        todo = [d for d in days if args.force or d not in done]
        print("[定向] 指定 %d 天，待处理 %d 天（--force=%s）" % (len(days), len(todo), args.force))
    else:
        days = _trade_days(args.since, args.until)
        done = existing_days()
        todo = [d for d in days if args.force or d not in done]
        print("[计划] 交易日 %d 天（%s → %s）；已有 %d 天，待取 %d 天；workers=%d"
              % (len(days), args.since, args.until, len(done), len(todo), args.workers))
    if args.status or args.dry_run:
        print("[预估] 约 %.0f 页请求（按 2015 年 ~910 只/日、pageSize=%d 估）"
              % (len(todo) * 1.9, PAGE))
        return 0

    t0 = time.time()
    ok_days = empty = fail = rows_total = 0
    empties, fails = [], []
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
        for i, (day, (rows, err)) in enumerate(zip(todo, ex.map(fetch_day, todo)), 1):
            if err:
                fail += 1
                fails.append("%s:%s" % (day, err[:60]))
            elif not rows:
                empty += 1
                empties.append(day)
            else:
                n = upsert(rows, day, force=args.force)
                rows_total += n
                ok_days += 1
            if i % 20 == 0 or i == len(todo):
                el = time.time() - t0
                print("[%d/%d] 成功日 %d（%d 行）、上游空 %d、失败 %d；已用 %.1f 分钟，预计还需 %.1f 分钟"
                      % (i, len(todo), ok_days, rows_total, empty, fail, el / 60,
                         (len(todo) - i) * (el / i) / 60), flush=True)

    cov1 = coverage()
    print("\n[补全前] %s" % json.dumps(cov0, ensure_ascii=False))
    print("[补全后] %s" % json.dumps(cov1, ensure_ascii=False))
    print("[增量] 2016 前 行数 %+d、总行数 %+d；成功日 %d、上游空日 %d、失败日 %d"
          % (cov1["rows_before_2016"] - cov0["rows_before_2016"], cov1["rows"] - cov0["rows"],
             ok_days, empty, fail))
    # ★2026-11-27 R701：把「**当日/未来日**上游还没发」与「历史真缺口」分开报。
    #   现场（11-27 20:40:28 日链）：`[上游空日] 1 天（…实测 06-30/12-31 等半年末为系统性缺口）：2026-11-27`
    #   —— 2026-11-27 就是**当天**，东财两融明细 T 日盘后才发，此刻必然为空；旧文案把它和
    #   「半年末系统性缺口」并列，读起来像"今天数据漏了"。当日空 = 正常待补，不该报警。
    _today = datetime.now().strftime("%Y-%m-%d")
    _today_like = [d for d in empties if str(d) >= _today]
    _hist_empty = [d for d in empties if str(d) < _today]
    if _today_like:
        print("[上游空日] %d 天为**当日/未来日**（源站 T 日盘后才发布，下一轮自动补，非缺口）：%s"
              % (len(_today_like), ",".join(_today_like[:8])))
    if _hist_empty:
        print("[上游空日] %d 天为历史缺口（东财该日逐票无明细，实测 06-30/12-31 等半年末为系统性缺口）：%s%s"
              % (len(_hist_empty), ",".join(_hist_empty[:8]), " …" if len(_hist_empty) > 8 else ""))
    if fails:
        print("[失败日] %s" % "; ".join(fails[:6]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
