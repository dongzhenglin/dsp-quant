# -*- coding: utf-8 -*-
r"""validation/test_contract_freshness.py — ★R390：**契约表新鲜度**守卫（补上"数据停了没人发现"的洞）

为什么需要（R390 实测动机）：
  现有两个守卫只盯两类：
    · `test_derived_freshness` —— 只看 unified 链条的 3 张表；
    · `test_snapshot_gap_registry` —— 只看 5 个快照域的缺口。
  而 `data/data_contract.py::CURATED`（28 条权威契约）里，**有 10 张表滞后 8~144 天**
  （`minute_1m` 停在 20260914 = 68 天、`margin_stock` 52 天、`gbbq` 37 天…），
  **没有任何守卫报过** —— 这类"慢慢烂掉"的故障必须在噪声发生前就被看见。

判据：
  ★对每条含日期列的 curated 契约，取 `MAX(日期列)` 与该表**允许的最大滞后天数**比较，超限 ⇒ 红。
  允许值来自 `ALLOW`（逐表登记 + 理由），缺省 `DEFAULT_LIMIT`。
  ★`ALLOW` 的理由必须写清"为什么现在允许"与"何时该复查"，否则等于把告警关掉。
  ★`FUTURE_OK`：官方交易日历**含未来日期**，负滞后属正常 —— 必须显式登记，否则会被误判成"日期在未来"。

★自缩：任务跑起来、数据追平后，把 `ALLOW` 里的数字改小（或整条删掉）即可，判据无需改。
"""
import sqlite3
import sys
from datetime import date
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
CACHE = BASE / "data" / "cache"
TODAY = date.today()
DEFAULT_LIMIT = 7

ALLOW = {
    "minute.db::minute_1m": (80, "★R396 更正定位：真正写 minute_1m 的导入器是 data/ingest_minute.py（扫描 DOWNLOAD_DIR → INSERT OR REPLACE）；而 import_contract.py(18:51)、incremental_daily_astock.py(19:00)、minute_backfill_astock.py(19:41) 今日均被另一会话编辑 ⇒ 「回填库→minute.db」链路正在被该会话建设，18:56 的 import 记录（written=0）是其首次试跑。★本条由该会话收尾，我不并发修改。"),
    "minute.db::minute_5m": (15, "与 1m 共用 LWQuant-MinuteBackfill 一次补齐；实测停在 20261113(8 天)"),
    "finance_ext.db::income": (200, "季度披露：2026Q3 报告期 20260930 未入库 ⇒ 停在 20260630(144 天)，需 AstockSync 的 finance 步或 fetch_finance_em 回补"),
    # ★R677 新登记：`finance_report` 此前**没有契约条目**（finance.db 一条都没有）；季频，Q3 已入库(20260930)。
    "finance.db::finance_report": (120, "★R677 新登记：季频财报，实测 MAX(period)=20260930（Q3 已入库，5,249 只）；"
                                        "留 120 天给「季报披露延迟 + 次日拉取」；若跌回 20260630 说明该季回补失败"),
    "finance.db::finance_report_tdx": (200, "★R677 新登记：**遗留投影**（通达信 gpcw，TDX 停更 ⇒ 停在 20260630 不再推进）；"
                                            "无消费者无写入器，登记 200 天只为让契约闸门可解释，不建议再回补"),
    # ★R674：这两条是**本轮才登记的契约**（原先 cashflow/balance 没有契约条目）；同 income 频次与状态。
    "finance_ext.db::cashflow": (200, "★R674 新登记：与 income 同批（一次性迁移，42 期，停在 20260630）⇒ 季频滞后同 income(200)；"
                                       "Q3 回补后应下调"),
    "finance_ext.db::balance": (200, "★R674 新登记：与 income 同批（一次性迁移，42 期，停在 20260630）⇒ 季频滞后同 income(200)；"
                                      "Q3 回补后应下调"),
    "finance_gpcw.db::gpcw": (200, "股转/挂牌口径，季频；同上停在 20260630(144 天)"),
    "finance_ts.db::financials_ts": (120, "财务三表 PIT：停在 20260930(52 天) ⇒ Q3 已到但未入库"),
    "finance_quality.db::quality": (120, "财务质量细节：与 financials_ts 同批写入，停在 20260930(52 天)"),
    "finance_ext.db::holder_num": (100, "股东户数：停在 20260906(76 天)；历史全量在，近期未增量"),
    "instrument.db::instrument": (100, "标的表：停在 20260907(75 天) ⇒ 新股/更名/退市未刷新"),
    # ★R694（业主拍板）：两融个股**已定源并接日更** —— 上游东财 RPTA_WEB_RZRQ_GGMX 实测可拉
    #   （2026-10-15 / 11-25 / 11-26 都正常），脚本 data/backfill_margin_stock.py 挂进日链
    #   （soft 步「两融个股明细日更」，滚动 10 天窗口，幂等）。补数后 MAX(date)=2026-11-26、
    #   行数 6,882,067→**7,043,398**（+161,331 / 36 个交易日）⇒ 允许滞后从 80 天**收紧到 10 天**。
    "rzrq_stock.db::margin_stock": (10, "★R694 已接日更（日链 soft 步，滚动 10 天）；2026-11-26 实测 MAX=2026-11-26；"
                                       "若再超 10 天说明日链该步连续失败，需查 data/backfill_margin_stock.py 日志"),
    "gbbq.db::gbbq": (60, "股本变迁：2026-11-26 已由 data/refresh_gbbq_eltdx.py（eltdx 在线）刷新到当日；"
                              "未来事件日按 PIT 口径丢弃（同 dividend 写法）"),
    "valuation_derived.db::valuation_gpcw": (80, "一次性重建产物(R379 已登记为 _ARTIFACTS)；非日更序列，停在 20260930"),
    "valuation_derived.db::valuation_derived": (80, "一次性重建产物(R379 已登记为 _ARTIFACTS)；与 valuation_gpcw 同库同批，停在 20260930"),
}

# 表 -> 理由。这些表**允许负滞后**（含未来已公布日期）
FUTURE_OK = {
    "sector.db::trading_calendar_official": "官方交易所日历，含未来已公布日期（MAX=20261231）⇒ 负滞后属正常",
}

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def gap_days(yyyymmdd: str, today: date):
    """纯函数：'YYYYMMDD' 到 today 的天数；非法返回 None。"""
    s = "".join(ch for ch in str(yyyymmdd or "") if ch.isdigit())[:8]
    try:
        d = date(int(s[:4]), int(s[4:6]), int(s[6:8]))
    except Exception:
        return None
    return (today - d).days


def verdict(gap, limit):
    """纯函数：(是否通过, 说明)。gap=None ⇒ 红；负值 ⇒ 红（口径异常，除非表已登记 FUTURE_OK）。"""
    if gap is None:
        return False, "无法取得日期"
    if gap < 0:
        return False, "日期在未来（%d 天，口径异常）" % gap
    return (gap <= limit), "%d 天（允许 %d）" % (gap, limit)


def _date_col(cols):
    for c in ("date", "trade_date", "asof", "end_date"):
        if c in cols:
            return c
    for c in cols:
        if "date" in c.lower():
            return c
    return None


print("== R390 组：契约表新鲜度 ==")
print("-- A 反证 --")
check("A1 ★反证：超限 1 天必须判红（8 > 7）", verdict(8, 7)[0] is False)
check("A2 ★反证：恰好等于上限必须判绿（7 <= 7）", verdict(7, 7)[0] is True)
check("A3 ★反证：日期在未来必须判红（口径异常）", verdict(-3, 7)[0] is False)
check("A4 ★反证：取不到日期必须判红（不静默放行）", verdict(None, 7)[0] is False)

print("-- B 实测 --")
try:
    from data import data_contract as dc
    CUR = dict(dc.CURATED)
except Exception as e:                                        # noqa: BLE001
    CUR = {}
    print("  [SKIP] 无法读取 data_contract.CURATED：%s" % str(e)[:80])

bad, det, seen, skipped = [], [], 0, []
for key, spec in sorted(CUR.items()):
    db, _, tb = key.partition("::")
    p = CACHE / db
    if not p.exists():
        skipped.append(key + "(库缺)")
        continue
    try:
        con = sqlite3.connect("file:" + p.as_posix() + "?mode=ro", uri=True)
        try:
            cols = [r[1] for r in con.execute("PRAGMA table_info(%s)" % tb)]
            if not cols:
                skipped.append(key + "(表缺)")
                continue
            dcol = (spec or {}).get("date_col") or _date_col(cols)
            if not dcol or dcol not in cols:
                skipped.append(key + "(无日期列)")
                continue
            mx = con.execute("SELECT MAX(%s) FROM %s" % (dcol, tb)).fetchone()[0]
        finally:
            con.close()
    except Exception as e:                                    # noqa: BLE001
        bad.append("%s 查询失败 %s" % (key, str(e)[:60]))
        continue
    limit, why = ALLOW.get(key, (DEFAULT_LIMIT, ""))
    gap = gap_days(mx, TODAY)
    if gap is not None and gap < 0 and key in FUTURE_OK:
        seen += 1
        det.append("%s=未来(已登记)" % tb)
        continue
    ok, desc = verdict(gap, limit)
    seen += 1
    if not ok:
        bad.append("%s %s%s" % (key, desc, ("（登记理由：%s）" % why[:60]) if why else ""))
    elif gap is not None and gap > 0:
        det.append("%s=%d(允许 %d)" % (tb, gap, limit))

check("B1 契约表：MAX(日期列) 滞后 ≤ 允许值", not bad,
      "实测 %d 张｜滞后项：%s%s｜跳过 %d 张%s"
      % (seen, "、".join(det) or "无",
         ("｜★超限 " + str(bad)) if bad else "",
         len(skipped), ("（" + "、".join(skipped[:4]) + "）") if skipped else ""))

check("B2 ALLOW 每条都写了理由（可解释才允许滞后）", all(w for _, w in ALLOW.values()))
check("B3 ALLOW 的理由足够具体（每条 ≥ 12 字）", all(len(w) >= 12 for _, w in ALLOW.values()),
      "太短：%s" % [k for k, (_, w) in ALLOW.items() if len(w) < 12])
check("B4 FUTURE_OK 每条都有理由", all(w for w in FUTURE_OK.values()))

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)
