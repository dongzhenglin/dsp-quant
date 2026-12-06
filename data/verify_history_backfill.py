# -*- coding: utf-8 -*-
r"""data/verify_history_backfill.py — 「全历史缺失数据补全」验收（只读，可复跑）

用途：把 2026-10-04「全历史补全作业」的交付声明**逐条变成可复算判据**，
避免"只写结论不写复算命令"（AGENTS.md 索引硬规则第 3 条）。

覆盖的判据（每条都对应作业里的一个具体声明）：
    A 逐笔 tick        —— 2026-07-20~2026-09-30 的交易日 **全覆盖**；新增行标识为 eltdx_tick_history
    B 资金流 moneyflow —— **2015-2019 每年 > 30 万行**（补前整段 0 行）；起点 2010-03-01；单一口径
    C 大宗 block_trade —— 2024-01-02~2026-09-30 的交易日**无缺**（补前缺 71 天）
    D 期货/期权        —— futures_bars / option_bars 起点**早于 2026**（向 2002 推进中，≥3 个年份）
    E 公告索引         —— 行数 > 33,338（补前只有 1 个月）；覆盖月份 > 1；announcement_id 无重复
    F 指数行情         —— bars.db 指数行（adjust='none'）最新 = 2026-09-30；沪深300 起点 2002-01-04
    G 登记落盘         —— dshquant_map.yaml 含本次覆盖登记且可解析；契约快照存在

★为什么判据写成"边界值"而不是"精确等于当前行数"：
   长回补（期货/公告）**仍在跑**，行数每天都在涨；用精确等值会把正常推进判成失败。
   所以对仍在增长的资产只断言**结构性事实**（起点是否推进、缺口是否为 0）。

用法：
    python data/verify_history_backfill.py            # 全部判据
    python data/verify_history_backfill.py --json out.json
"""
from __future__ import annotations

import argparse
import io
import json
import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
CACHE = BASE / "data" / "cache"
# ★R45：同级目录优先（原为「先试硬编码旧根、不存在才回退」—— 桩文件会误命中）
MAP = BASE.parent / "数据源软件" / "config" / "dshquant_map.yaml"
DOC = BASE / "docs" / "数据全历史补全_20261004.md"
CONTRACT = BASE / "data" / "contracts" / "data-contract.json"

RESULTS: list[dict] = []


def ro(p: Path) -> sqlite3.Connection:
    c = sqlite3.connect("file:%s?mode=ro" % p.as_posix(), uri=True, timeout=60)
    c.execute("PRAGMA busy_timeout=60000")
    return c


def chk(name: str, cond: bool, detail: str = "") -> None:
    RESULTS.append({"name": name, "ok": bool(cond), "detail": detail})
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}  {detail}")


def trading_days(lo: str, hi: str) -> list[str]:
    con = ro(CACHE / "sector.db")
    try:
        rows = [str(r[0]).replace("-", "")[:10] for r in con.execute(
            "SELECT date FROM trading_calendar WHERE is_trading_day=1 AND date>=? AND date<=?",
            (lo.replace("-", ""), hi.replace("-", "")))]
    finally:
        con.close()
    return [f"{x[:4]}-{x[4:6]}-{x[6:]}" for x in rows]


def a_tick() -> None:
    print("\nA. 逐笔 tick（eltdx 历史通道）")
    p = CACHE / "tick.db"
    con = ro(p)
    try:
        days = [r[0] for r in con.execute(
            "SELECT DISTINCT substr(trade_time,1,10) FROM tick ORDER BY 1")]
        tr = trading_days("2026-07-20", "2026-09-30")
        miss = [d for d in tr if d not in set(days)]
        chk("tick 交易日全覆盖（2026-07-20~2026-09-30）",
            len(days) == len(tr) and not miss,
            f"库内 {len(days)} 天 / 日历 {len(tr)} 天 / 缺 {miss}")
        n, et = con.execute(
            "SELECT COUNT(*), SUM(source='eltdx_tick_history') FROM tick").fetchone()
        chk("tick 历史通道已写入（> 200 万行）", (et or 0) > 2_000_000,
            f"全表 {n:,} 行，其中 eltdx_tick_history {et or 0:,} 行")
        srcs = {r[0] for r in con.execute("SELECT DISTINCT source FROM tick")}
        chk("tick 未混口径（三种 source 可区分）",
            srcs == {"eltdx_tick_history", "quant_data", "tencent_ticks"}, str(sorted(srcs)))
    finally:
        con.close()


def b_moneyflow() -> None:
    print("\nB. 资金流 moneyflow（2015-2019 曾是 0 行）")
    con = ro(CACHE / "moneyflow.db")
    try:
        for y in ("2015", "2016", "2017", "2018", "2019"):
            c = con.execute("SELECT COUNT(*) FROM moneyflow_daily WHERE date LIKE ?", (y + "%",)).fetchone()[0]
            chk(f"moneyflow {y} > 30 万行", c > 300_000, f"{c:,} 行")
        tot, mn, mx, ns = con.execute(
            "SELECT COUNT(*), MIN(date), MAX(date), COUNT(DISTINCT code) FROM moneyflow_daily").fetchone()
        chk("moneyflow 起点 = 2010-03-01（全历史）", mn == "2010-03-01",
            f"{tot:,} 行 / {ns} 只 / {mn}~{mx}")
        src = [r[0] for r in con.execute("SELECT DISTINCT source FROM moneyflow_daily")]
        chk("moneyflow 单一口径", src == ["sina_moneyflow"], str(src))
    finally:
        con.close()


def c_block_trade() -> None:
    print("\nC. 大宗交易 block_trade（补前内部缺 71 天）")
    con = ro(CACHE / "block_trade.db")
    try:
        have = {r[0] for r in con.execute("SELECT DISTINCT trade_date FROM block_trade_daily")}
        tr = trading_days("2024-01-02", "2026-09-30")
        miss = [d for d in tr if d not in have]
        chk("block_trade 区间交易日无缺", not miss, f"库内 {len(have)} 天 / 缺 {len(miss)} 天 {miss[:5]}")
    finally:
        con.close()


def d_futures() -> None:
    print("\nD. 期货/期权（向 2002-01-07 推进中）")
    con = ro(CACHE / "futures.db")
    try:
        r = con.execute("SELECT COUNT(*), MIN(trade_date), MAX(trade_date) FROM futures_bars").fetchone()
        chk("futures_bars 起点已早于 2026", bool(r[1]) and r[1] < "2026-01-01",
            f"{r[0]:,} 行 / {r[1]}~{r[2]}")
        ry = dict(con.execute("SELECT substr(trade_date,1,4) y, COUNT(*) FROM futures_bars GROUP BY y"))
        chk("futures_bars 覆盖 ≥3 个年份", len(ry) >= 3, str(sorted(ry)))
        o = con.execute("SELECT COUNT(*), MIN(trade_date) FROM option_bars").fetchone()
        chk("option_bars 同步回补", bool(o[1]) and o[1] < "2026-01-01", f"{o[0]:,} 行 / {o[1]} 起")
    finally:
        con.close()


def e_announcement() -> None:
    print("\nE. 公告索引 announcement（补前仅 1 个月 / 33,338 行）")
    con = ro(CACHE / "announcement.db")
    try:
        n, mn, mx = con.execute(
            "SELECT COUNT(*), MIN(ann_date), MAX(ann_date) FROM announcement_index").fetchone()
        chk("公告行数 > 33,338（补前）", n > 33_338, f"{n:,} 行 / {mn}~{mx}")
        months = len(list(con.execute("SELECT DISTINCT substr(ann_date,1,7) FROM announcement_index")))
        chk("覆盖月份数 > 1", months > 1, f"{months} 个月")
        dup = con.execute(
            "SELECT COUNT(*) - COUNT(DISTINCT announcement_id) FROM announcement_index").fetchone()[0]
        chk("主键幂等（announcement_id 无重复）", dup == 0, f"重复 {dup}")
    finally:
        con.close()


def f_index() -> None:
    print("\nF. 指数行情（权威载体 = bars.db）")
    con = ro(CACHE / "bars.db")
    try:
        n, mx = con.execute(
            "SELECT COUNT(*), MAX(date) FROM daily_bar WHERE adjust='none' AND code LIKE 'SH.%'").fetchone()
        chk("bars.db 指数行最新 = 2026-09-30", mx == "2026-09-30", f"{n:,} 行 / 最新 {mx}")
        r = con.execute(
            "SELECT COUNT(*), MIN(date) FROM daily_bar WHERE adjust='none' AND code='SH.000300'").fetchone()
        chk("沪深300 起点 = 2002-01-04", r[1] == "2002-01-04", f"{r[0]:,} 行")
    finally:
        con.close()


def g_registry() -> None:
    print("\nG. 登记落盘（起始/最新写入数据资产）")
    chk("dshquant_map.yaml 存在", MAP.exists(), str(MAP))
    if MAP.exists():
        txt = MAP.read_text(encoding="utf-8")
        n_reg = txt.count("★2026-10-04 全历史") + txt.count("★2026-10-04 首次落库") + txt.count("★2026-10-04 起始/最新登记")
        chk("含本次覆盖登记（≥ 11 处）", n_reg >= 11, f"命中 {n_reg} 处")
        try:
            import yaml
            d = yaml.safe_load(txt)
            chk("YAML 可解析且域数 ≥ 69", len(d["domains"]) >= 69, f"{len(d['domains'])} 域")
        except Exception as e:                                        # noqa: BLE001
            chk("YAML 可解析", False, str(e)[:80])
    chk("交付文档存在", DOC.exists(), f"{DOC.stat().st_size:,} 字节" if DOC.exists() else "")
    import time
    chk("契约快照存在（coverage_start/coverage_end）", CONTRACT.exists(),
        f"{CONTRACT.stat().st_size:,} 字节 / {time.strftime('%Y-%m-%d %H:%M', time.localtime(CONTRACT.stat().st_mtime))}"
        if CONTRACT.exists() else "")


def h_round4() -> None:
    """第 2/4 轮新增项的判据（sentiment 三域回补 + 大宗交易历史深度）。"""
    print("\nH. 第 2/4 轮新增项（开盘红/财联社按月回补 + 大宗交易历史深度）")
    con = ro(CACHE / "sentiment_ext.db")
    try:
        for tbl, floor in (("limit_review_kph", 8), ("sector_rank_kph", 7), ("telegraph_cls", 7)):
            n, mn, mx = con.execute(
                'SELECT COUNT(*), MIN(as_of), MAX(as_of) FROM "%s"' % tbl).fetchone()
            months = len(list(con.execute(
                'SELECT DISTINCT substr(as_of,1,7) FROM "%s"' % tbl)))
            chk(f"{tbl} 覆盖月数 ≥ {floor}", months >= floor,
                f"{n:,} 行 / {mn}~{mx} / {months} 个月（补前仅 2026-09）")
    finally:
        con.close()
    con = ro(CACHE / "block_trade.db")
    try:
        r = con.execute("SELECT COUNT(*), MIN(trade_date), MAX(trade_date) FROM block_trade_daily").fetchone()
        years = len(list(con.execute("SELECT DISTINCT substr(trade_date,1,4) FROM block_trade_daily")))
        # 结构性事实：历史深度已突破老的 2024 地板（补前 min 恒为 2024-01-02）
        chk("block_trade 历史起点早于 2024", bool(r[1]) and r[1] < "2024-01-01",
            f"{r[0]:,} 行 / {r[1]}~{r[2]} / {years} 个年份")
    finally:
        con.close()


def i_writer_order() -> None:
    """第 5 轮新增项的判据：增量链首位的"是不是真取数器" + 登记路径是否全部可解析。

    ★为什么值得一条常驻判据：runner 的默认语义是「第一个成功的步骤就结束该域」，
    所以**首位 writer 决定了该域到底会不会取数**。首位放一个"只建索引/只演练"的脚本，
    域会天天"成功"却永远不取数（实测踩到：`daily_bar` 首位曾是 `data/ensure_indexes.py`）。
    """
    print("\nI. 增量链健康（首位 writer 必须是真取数器；登记路径必须可解析）")
    if not MAP.exists():
        chk("dshquant_map.yaml 存在", False, str(MAP))
        return
    import yaml
    spec = yaml.safe_load(MAP.read_text(encoding="utf-8"))
    # ★R45：缺省值改为**本仓根**（原硬编码旧根）
    root = Path(spec.get("dshquant_root") or BASE)
    doms = {x["id"]: x for x in spec["domains"]}

    ws = doms.get("daily_bar", {}).get("writers") or []
    chk("daily_bar 首位 writer = 真取数器 incremental_daily_astock.py",
        bool(ws) and ws[0] == "data/incremental_daily_astock.py",
        f"首位={ws[0] if ws else '(空)'}")
    chk("daily_bar 的 ensure_indexes.py 已压到最后（不再抢占）",
        bool(ws) and ws[-1] == "data/ensure_indexes.py", f"末位={ws[-1] if ws else '(空)'}")
    mw = doms.get("minute_bar", {}).get("writers") or []
    chk("minute_bar 首位 writer = data/minute_backfill_astock.py",
        bool(mw) and mw[0] == "data/minute_backfill_astock.py",
        f"首位={mw[0] if mw else '(空)'}")

    miss = []
    n = 0
    for d in spec["domains"]:
        for w in d.get("writers") or []:
            n += 1
            if not (root / w).exists():
                miss.append(f"{d['id']}:{w}")
    chk(f"全部 writer 路径可解析（{n} 个）", not miss,
        f"错位/缺失 {len(miss)} 个：{miss[:4]}")


def j_report_periods() -> None:
    """第 6 轮新增项的判据：报告期型域的历史期次（补前各自只有 1 期）。

    ★这三个域的取证依赖一条**已修的通道缺陷**：CLI `--date` 写 `task["date"]`，
    而适配器只读 `task["report_date"]` ⇒ 参数被静默忽略、永远只回最新一期
    （修法与证据见 `数据源软件/datasource/adapters/eastmoney_reports.py::_want_period` 注释）。
    所以这条判据同时也是该修复的**回归闸**——一旦被改回去，报告期数会掉回 1 期。
    """
    print("\nJ. 报告期型域的历史期次（补前各自只有 1 期）")
    # ★阈值说明（2026-10-05 实测）：`disclosure_schedule` 的上游地板夹逼在 2005-12 与 2007-12 之间
    #   （2005-12-31 / 2003-12-31 返回空、2007-12-31 有 1,374 行）⇒ **69 期已是可达上限**，故取 65 而非 70。
    for db, tbl, floor in (("earnings_forecast.db", "earnings_forecast", 80),
                           ("earnings_express.db", "earnings_express", 70),
                           ("disclosure_schedule.db", "disclosure_appointment", 65)):
        con = ro(CACHE / db)
        try:
            n, mn, mx, k = con.execute(
                'SELECT COUNT(*), MIN(report_date), MAX(report_date), '
                'COUNT(DISTINCT report_date) FROM "%s"' % tbl).fetchone()
            chk(f"{tbl} 报告期数 ≥ {floor}", k >= floor,
                f"{n:,} 行 / {mn}~{mx} / {k} 个报告期")
        finally:
            con.close()


def k_hole_budget() -> None:
    """第 7 轮新增项的判据：**覆盖深度**（不是行数涨没涨，而是"排除了多少整日空洞"）。

    ★为什么按"交易日数"断言而不是行数：2026-10-04 全历史跑完后发现 futures_bars 仍有
    **211 个交易日整日无行**（2018 年 140 天、2022 年 67 天 —— 长回补中的瞬时失败）。
    行数涨了并不代表没有整日空洞 ⇒ 用 `COUNT(DISTINCT trade_date)` 才是对的尺子。
    阈值取当前实测值的下方（留出上游本来就没有的那几天，见登记表）。
    """
    print("\nK. 覆盖深度（整日空洞收敛）")
    con = ro(CACHE / "futures.db")
    try:
        for t, floor in (("futures_bars", 5990), ("option_bars", 2280)):
            n, nd = con.execute(
                'SELECT COUNT(*), COUNT(DISTINCT trade_date) FROM "%s"' % t).fetchone()
            chk(f"{t} 不同交易日数 ≥ {floor}", nd >= floor, f"{n:,} 行 / {nd} 个交易日")
    finally:
        con.close()
    con = ro(CACHE / "block_trade.db")
    try:
        n, nd, mn = con.execute(
            "SELECT COUNT(*), COUNT(DISTINCT trade_date), MIN(trade_date) FROM block_trade_daily").fetchone()
        chk("block_trade 行数 ≥ 110,000（含 2015-2023 历史深度）", n >= 110000,
            f"{n:,} 行 / {nd} 个交易日")
        # ★第 22 轮深回补：起点已从 2015-01-05 前推到 2003-01-20（上游地板）
        chk("block_trade 起点 ≤ 2004-01-01（深历史已补到 2003）", bool(mn) and mn <= "2004-01-01",
            f"起点 {mn}")
    finally:
        con.close()


def l_seat_and_hold() -> None:
    """第 10 轮新增项的判据：龙虎榜席位级三表 + 机构持仓多报告期。

    ★`lhb_dept_daily` 这条同时也是"**适配器链首个成功即停**"这个结构性缺陷的回归闸：
    若有人把回补改成只跑域（不带 --source），dept 表会立刻退回"只有 1 天"。
    """
    print("\nL. 龙虎榜席位级 + 机构持仓（补前各自只有 1 天 / 1 期）")
    con = ro(CACHE / "lhb_full.db")
    try:
        for t, floor, col in (("lhb_org_daily", 60000, "trade_date"),
                              ("lhb_dept_daily", 1400000, "trade_date")):
            n, mn, mx = con.execute(
                'SELECT COUNT(*), MIN("%s"), MAX("%s") FROM "%s"' % (col, col, t)).fetchone()
            chk(f"{t} 行数 ≥ {floor:,}", n >= floor, f"{n:,} 行 / {mn}~{mx}")
    finally:
        con.close()
    con = ro(CACHE / "insti_hold.db")
    try:
        n, k, mn, mx = con.execute(
            "SELECT COUNT(*), COUNT(DISTINCT report_date), MIN(report_date), MAX(report_date) "
            "FROM insti_hold").fetchone()
        chk("insti_hold 报告期数 ≥ 90", k >= 90, f"{n:,} 行 / {k} 个报告期 / {mn}~{mx}")
    finally:
        con.close()


def m_trading_status() -> None:
    """第 13 轮新增项的判据：`trading_status` 的历史深度（补前只有 2026 一年）。"""
    print("\nM. 交易状态历史深度（补前只有 2026-01~09）")
    con = ro(CACHE / "trading_status.db")
    try:
        n, mn, mx, ns = con.execute(
            "SELECT COUNT(*), MIN(trade_date), MAX(trade_date), COUNT(DISTINCT code) "
            "FROM trading_status_daily").fetchone()
        chk("trading_status 起点 ≤ 2016-01-01", bool(mn) and mn <= "2016-01-01",
            f"{n:,} 行 / {mn}~{mx} / {ns} 只")
        chk("trading_status 行数 ≥ 200,000", n >= 200_000, f"{n:,} 行")
    finally:
        con.close()


def n_free_holders_depth() -> None:
    """第 9 轮新增项的判据：十大流通股东的**历史深度**（补前 5,236 只只有 12 期）。

    ★为什么用"≥60 期的标的数"而不是总行数：总行数会被"多披露几只"稀释，
    而 60 期≈15 年 ⇒ **它才是"截断是否真的解除"的直接证据**（补前最多 14 期 ⇒ 恒为 0）。
    """
    print("\nN. 十大流通股东历史深度（补前 5,236 只恰好 12 期 / 最多 14 期）")
    con = ro(CACHE / "holders.db")
    try:
        n, ns, mn, mx = con.execute(
            "SELECT COUNT(*), COUNT(DISTINCT code), MIN(end_date), MAX(end_date) FROM free_holders").fetchone()
        chk("free_holders 行数 ≥ 2,500,000", n >= 2_500_000, f"{n:,} 行 / {ns:,} 只 / {mn}~{mx}")
        deep = con.execute(
            "SELECT COUNT(*) FROM (SELECT code, COUNT(DISTINCT end_date) k FROM free_holders "
            "GROUP BY code HAVING k >= 60)").fetchone()[0]
        chk("≥60 期（≈15 年）的标的数 ≥ 2,000", deep >= 2_000, f"{deep:,} 只（补前恒为 0）")
    finally:
        con.close()


def main() -> int:
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="全历史补全验收（只读）")
    ap.add_argument("--json", default="")
    args = ap.parse_args()

    print("=" * 78)
    print("全历史缺失数据补全 · 验收（只读；长回补仍在跑时判据按结构性事实断言）")
    for fn in (a_tick, b_moneyflow, c_block_trade, d_futures, e_announcement, f_index, g_registry,
               h_round4, i_writer_order, j_report_periods, k_hole_budget, l_seat_and_hold,
               m_trading_status, n_free_holders_depth):
        try:
            fn()
        except Exception as e:                                        # noqa: BLE001
            chk(f"{fn.__name__} 执行异常", False, f"{type(e).__name__}: {str(e)[:120]}")

    ok = sum(1 for r in RESULTS if r["ok"])
    bad = len(RESULTS) - ok
    print("\n" + "=" * 78)
    print(f"验收：PASS {ok} / FAIL {bad}")
    if args.json:
        Path(args.json).write_text(json.dumps(RESULTS, ensure_ascii=False, indent=1), encoding="utf-8")
        print("JSON →", args.json)
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
