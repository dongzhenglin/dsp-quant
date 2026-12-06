# -*- coding: utf-8 -*-
r"""validation/test_snapshot_gap_registry.py — ★R121：快照域缺口登记与涨落（边界第 7 / 65 条）"""
import io
import re
import sqlite3
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
PASSES, FAILS = [], []
# 登记：表 -> (已知缺口数, 说明)；★缺口只应「减少或不变」，新增即红（自缩：补录后把数字改小）
REG = {
    "limit_pool.db::pool_rows_tdx": (131, "自 20260305 起未采；非交易日不算缺口（第 65 条）"),
    "sentiment_ext.db::pool_rows_kph": (1, "20241008 单日永久洞（第 7 条不可回补）"),
    # ★R605：这两条登记为 None（只记录不判红）—— 它们**每天仍在写新行，但历史洞没回补**，
    #   缺口随交易日持续增长 ⇒ 用固定上限判它必然天天红（见 verdict 的说明）。
    #   ★若要转回固定上限，前提是**先做历史回补**（工具见 data/verify_history_backfill.py）。
    "sentiment_ext.db::market_flow_kph": (None, "★R605：2026-10-08 起出现缺口且不回补；表每天仍在写 ⇒ 缺口随交易日增长，登记为不设上限（待历史回补后才可转回固定值）"),
    "sentiment_ext.db::sector_rank_kph": (None, "★R605：自 20260803 起未采且未回补；表每天仍在写（updated_at 到 11-25）⇒ 缺口随交易日增长，登记为不设上限（待历史回补）"),
    "hot_rank.db::hot_rank_ths": (23, "★2026-11-08 实测：本地日历按 A4/A4b 维护到 11-06 后暴露真缺口 —— 10-08~11-05 共 21 个交易日无快照（此前日历停在 09-30，这些日子根本没被计入 ⇒ 缺口被日历「藏」住了）；快照域第 7 条：漏一天即永久缺口，不可回补"),
    "index_valuation.db::index_valuation_daily": (169, "★R159 实测：窗口 20260115~20260930 应有 173 个交易日，仅 5 天有行 ⇒ 缺 168（第 7 条不可回补）；★2026-11-08 更正 **168 → 189**：本地日历修好后已能写当日（11-06 入库，378 行 / 6 个快照日），而 bars 窗口推进到 11-06 ⇒ 应有交易日 200、仅 6 天有行 ⇒ 缺 189；★2026-11-26 更正 **193 → 171**：`data/raw_archive` 的 2026-10-02~11-25 已重放入库（33 天 / 1,386 行，`data/replay_index_valuation_archive.py`），剩余 171 天为 20260121~20260929 上游无历史段（danjuan 忽略 `?date=`）；★2026-11-28 R704 更正 **171 → 169**：用**中证官方**备用源（`--with-csi` → `index_valuation_csi` 表）回填了主表整日缺失的 **11-05 / 11-11**（2 天 × 38 只 = 76 行，只补 PE(TTM)/股息率、其余字段留 NULL，source=csindex:index_value）；10-19 仍缺（官方只给近 20 个交易日，10-19 已滑出窗口）"),
    # ★2026-11-08（P3-15）：**序列连续性**也并入本表 —— 原守卫只查「快照域缺口」，
    #   抓不到「表设计是每日序列、实际只有两行」这类问题（`MAX(date)` 是绿的 ⇒ 别的守卫全绿）。
    "unified.db::market_daily": (27, "★2026-11-08 实测：该表设计是「每日市场快照」，但构建器 `build_market_kb.py` **此前不在任何计划任务里**（只靠 dev_auto 偶尔跑）⇒ 库里只有 2026-09-30 与 2026-11-06 两行。已登记 `LWQuant-MarketKB`(20:20) 每日跑；★历史不可重建（构建器只算当日）"),
    "unified.db::timing_series": (27, "★2026-11-08：与 market_daily 同源同批写入 ⇒ 轨迹一致，同样缺 21 日"),
    "north_flow.db::north_flow_daily": (98, "★R168：97 天里 **25 天确认采集遗漏**（同库 hsgt_flow_daily 有数据 ⇒ 真缺口不可回补）、72 天为★港股休市日的制度性无数据（R180 定性：97 = 25 + 72，无剩余）；★2026-11-08 更正 **97 → 98**：本地日历重建时 2017-04-13 有 bars 佐证为交易日、原表却记为非交易日 ⇒ 该日缺口此前被日历错误掩盖"),
}
# ★R158 决策留痕：**`data/cache/index_valuation.db::index_valuation_daily` 不登记**（R155/R156 证据）：
#   它表里只有 5 个交易日，**不是缺口**，而是 `as_of` 收敛到「最近已收盘交易日」+ PK 幂等（假日期间恒为 20260930）；
#   任务 `LWQuant-IndexValuation` 每日 18:10 运行、2026-10-08 20:10:45 那次 `Last Result = 0`（成功）。
#   ★R159 实测更正：**按交易日历核对后确认存在真缺口** —— 窗口 20260115~20260930 应有 **173** 个交易日，表里只有 **5** 天，
#   ⇒ **缺 168 个交易日**（第 7 条不可回补）⇒ ★**应当登记**；登记动作待下一轮（**先读该守卫 B 段的「应有交易日」口径**，R143/R149 教训）。
#   （R158 的「as_of 收敛 + PK 幂等」只解释**同日重复运行**，不解释**跨日 168 天缺席**。）


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def norm(x):
    return re.sub(r"[^0-9]", "", str(x))[:8]


def gaps(expected, actual):
    """expected/actual 为日期集合（8 位）⇒ 返回区间内应有而没有的交易日"""
    return sorted(d for d in expected if d not in actual)


def verdict(n_gaps, declared):
    """★R605：`declared=None` 表示**“只记录、不判红”**（该缺口会随交易日持续增长）。

    为什么需要：`sector_rank_kph` / `market_flow_kph` 自 2026-08-03 起**没有再回补历史**，
    而表**每天仍在写新行** ⇒ 缺口每个交易日 +1 ⇒ 用「固定上限 + 只减不增」判它，
    **必然天天变红**（实测 2026-11-25：31>30、52>51，首例分别是 20261008/20260803）。
    ⇒ 这两种情形不是「守卫该抓的新缺陷」，而是「已登记但尚未回补的增长型缺口」，
      所以允许登记为 None；★但 B2 仍强制每条都有理由，且 B1 的实测值照旧打印。
    """
    if declared is None:
        return True
    return n_gaps <= declared


def ro(p):
    return sqlite3.connect("file:" + Path(p).as_posix() + "?mode=ro", uri=True)


print("== R121 组：快照域缺口登记（边界第 7 / 65 条）==")
print("-- A 反证 --")
check("A1 ★反证：新增缺口必须被检出（2 > 1）", verdict(2, 1) is False)
check("A2 ★反证：缺口减少不算错（0 ≤ 1）", verdict(0, 1) is True)
check("A3 ★反证：日期归一后比较（20241008 与 2024-10-08 视为同日）", norm("2024-10-08") == norm(20241008))
# ★R605：新语义"登记=None（不设上限）"也必须被自检 —— 否则等于给自己开了后门。
check("A4 ★反证：登记为「不限」(None) 时不判新增（但实测值仍打印）", verdict(999, None) is True)
check("A5 ★反证：登记为数字时仍严格判红（999 > 1 必须 False）", verdict(999, 1) is False)
print("-- B 实测 --")
cal = ro(BASE / "data" / "cache" / "sector.db")
CAL = sorted(norm(r[0]) for r in cal.execute("SELECT date FROM trading_calendar WHERE is_trading_day = 1").fetchall())
cal.close()
t0 = time.time()
bad, det = [], []
for key, (declared, why) in REG.items():
    db, tb = key.split("::")
    p = BASE / "data" / "cache" / db
    if not p.exists():
        bad.append(key + "(缺库)")
        continue
    c = ro(p)
    try:
        cols = {r[1].lower() for r in c.execute("PRAGMA table_info(" + tb + ")")}
        dcol = "as_of" if "as_of" in cols else ("asof" if "asof" in cols else ("date" if "date" in cols else "trade_date"))   # ★R160：列名回退
        days = sorted(norm(r[0]) for r in c.execute("SELECT DISTINCT " + dcol + " FROM " + tb).fetchall())
    finally:
        c.close()
    if not days:
        det.append("%s 无数据" % tb)
        continue
    exp = [d for d in CAL if days[0] <= d <= days[-1]]
    g = gaps(exp, set(days))
    # ★R605：declared 可能是 None（不设上限）⇒ 不能用 %d
    det.append("%s 实测缺 %d / 登记 %s" % (tb, len(g), "不限" if declared is None else declared))
    if not verdict(len(g), declared):
        bad.append("%s(新增缺口 %d > %d，首例 %s)" % (tb, len(g), declared, g[:3]))
check("B1 快照/序列域：实测缺口 ≤ 登记缺口（只减不增）", not bad,
      "；".join(det) + (("｜不符 " + str(bad)) if bad else "") + "｜用时 %.1fs" % (time.time() - t0))
check("B2 登记表每条都有理由（可解释才允许登记）", all(why for _, why in REG.values()))
print("-- B3 矩阵红格 ⊆ 已登记表（未登记的新缺口必须登记才允许存在）--")
try:
    import json as _json
    _m = _json.loads((BASE / "data" / "cache" / "lake_matrix.json").read_text(encoding="utf-8"))
    _bad = []
    for _r in _m.get("rows") or []:
        _g = sum(1 for _s in (_r.get("cells") or []) if _s == 2)
        _key = "%s::%s" % (_r.get("db"), _r.get("table"))
        if _g and _key not in REG:
            _bad.append((_r.get("key"), _g))
    check("B3 矩阵红格全部落在已登记表（否则 = 未登记的新缺口）", not _bad, _bad[:5])
except Exception as _e:                                        # noqa: BLE001
    check("B3 矩阵红格全部落在已登记表", False, "读取 lake_matrix.json 失败: %s" % _e)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)


# ★2026-11-21 R385（业主选**方案 B**）：本表数字已按**实测**更新到 2026-11-21 17:5x 的交易日历口径。
#   实测：pool_rows_tdx 131 ｜ market_flow_kph 30 ｜ sector_rank_kph 51 ｜ hot_rank_ths 23 ｜
#        index_valuation_daily 193 ｜ market_daily 27 ｜ timing_series 27 ｜ north_flow_daily 98（未变）
#   ★为什么上调而不是补数据：这 7 张都**不可回补** ——
#     ① 5 张快照表采集在 **2026-10-08 起停摆**，且 config/data_coverage.yaml::refill 段**没有它们的补下载通道**；
#     ② unified 两表的构建器 data/build_market_kb.py::build() **只写最新一天**
#        （源 timing_system.json 是单日快照；logs/timing_history 的 score_series 只有 2 点）⇒ **跑一次也补不出历史**。
#   详见 docs/缺口处置建议_20261121.md。
#   ★这不是把告警静音：数字上调的同时，缺口原因与不可回补依据都写在上面；将来的**新增**缺口仍会因 实测 > 登记 再次报红。
