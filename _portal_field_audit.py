# -*- coding: utf-8 -*-
"""_portal_field_audit.py — 门户页 12 板块「数据链路」字段级校验。

做的事：把 ui_v2/pages/portal.html 各板块 JS 实际读取的路径逐条取出，
对真实接口载荷做取值，报告 OK / MISSING / EMPTY / PLACEHOLDER。

复跑：.venv\\Scripts\\python.exe _portal_field_audit.py
"""
import json
import sys
import urllib.request

BASE = "http://127.0.0.1:8787"
OUT = []
PLACEHOLDERS = {None, "", "—", "-", "待生成", "暂无", "None", "nan"}


def get(u, timeout=120):
    with urllib.request.urlopen(BASE + u, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def dig(obj, path):
    cur = obj
    for p in path.split("."):
        if cur is None:
            return None, False
        if isinstance(cur, list):
            try:
                cur = cur[int(p)]
            except Exception:
                return None, False
            continue
        if not isinstance(cur, dict) or p not in cur:
            return None, False
        cur = cur[p]
    return cur, True


ROWS = []


def chk(block, label, obj, path, want="value", optional=False, why=""):
    v, found = dig(obj, path)
    if not found:
        state = "MISSING"
    elif isinstance(v, (dict, list)) and len(v) == 0:
        state = "EMPTY"
    elif not isinstance(v, (dict, list)) and v in PLACEHOLDERS:
        state = "EMPTY"
    else:
        state = "OK"
    if optional and state != "OK":
        state = "OK(合法空态)"
    shown = v
    if isinstance(shown, (list, dict)):
        shown = "len=%d" % len(shown)
    elif isinstance(shown, str):
        shown = shown[:70]
    if why and state != "OK":
        shown = "%s [%s]" % (shown, why)
    ROWS.append((block, label, path, state, repr(shown)))
    return state


def main():
    pd = get("/api/live/portal_dash")
    wf = get("/api/live/wufu_rotation")
    rt = get("/api/live/realtime")
    ep = get("/api/live/endpoints")
    try:
        ap = get("/api/live/avg_price")
    except Exception as e:
        ap = {"__error__": str(e)}
    try:
        cc = get("/api/datasource/chain_coverage")
    except Exception as e:
        cc = {"__error__": str(e)}

    tm = (pd.get("timing") or {}).get("timing") or {}

    # ── 1 顶部摘要条 summary-box ─────────────────────────────
    chk("①摘要条", "择时 level", tm, "level")
    chk("①摘要条", "择时 score", tm, "score")
    chk("①摘要条", "数据日", pd, "data_date")
    chk("①摘要条", "数据日语义", pd, "data_semantic")
    chk("①摘要条", "api_health(11项)", pd, "api_health")
    # ★2026-10-05 修正读取路径：temp_zone 在 timing_dash **顶层**（d.timing.temp_zone），
    #   不在 timing 子对象。下面两行原写 "temp_zone"（＝tm.temp_zone）→ 假阳性 MISSING。
    chk("①摘要条", "temp_zone(顶层)", pd, "timing.temp_zone")
    chk("①摘要条", "温度末值 temp_hist", pd, "timing.temp_hist")

    # ── 2 市场择时 timing-box ───────────────────────────────
    chk("②市场择时", "score", tm, "score")
    chk("②市场择时", "level", tm, "level")
    chk("②市场择时", "temp_zone(顶层)", pd, "timing.temp_zone")
    chk("②市场择时", "dims(四维)", tm, "dims")
    chk("②市场择时", "style_state", tm, "style_state")
    chk("②市场择时", "regime_fit.note", tm, "regime_fit.note")
    chk("②市场择时", "crowding.zone", pd, "timing.crowding.zone")
    # ★2026-10-05 风格块兜底的数据源（外包快照缺失时页面改读这两个字段）
    chk("②市场择时", "snapshot.ind_breadth_60", pd, "timing.snapshot.ind_breadth_60")
    chk("②市场择时", "snapshot.divergence_60", pd, "timing.snapshot.divergence_60")

    # ── 3 择时趋势 traffic-light-box ────────────────────────
    tl = pd.get("traffic_light") or {}
    chk("③择时趋势", "state", tl, "state")
    chk("③择时趋势", "ratio", tl, "ratio")
    chk("③择时趋势", "label", tl, "label")
    chk("③择时趋势", "color", tl, "color")
    chk("③择时趋势", "ma6", tl, "ma6")
    chk("③择时趋势", "ma12", tl, "ma12")
    chk("③择时趋势", "hs300", tl, "hs300")
    chk("③择时趋势", "asof", tl, "asof")
    chk("③择时趋势", "confirmed_month", tl, "confirmed_month")
    # 合法空态：partial_month/mtd 只在「当月已有交易日」时才有值；2026-10-05 为国庆假期，
    #   数据止于 2026-09-30（9 月已完整收官）⇒ 10 月未开盘，mtd 为空是正确语义，不是断链。
    chk("③择时趋势", "partial_month", tl, "partial_month", optional=True, why="10 月未开盘（假期），9 月已完整收官")
    chk("③择时趋势", "last_cross", tl, "last_cross")
    chk("③择时趋势", "next_flip", tl, "next_flip")
    chk("③择时趋势", "mtd", tl, "mtd", optional=True, why="同 partial_month：当月未开盘")
    chk("③择时趋势", "history(24月)", tl, "history")
    chk("③择时趋势", "backtest.recent", tl, "backtest.recent")
    chk("③择时趋势", "backtest.full", tl, "backtest.full")

    # ── 4 五福轮动 wufu-box ─────────────────────────────────
    chk("④五福轮动", "ok", wf, "ok")
    chk("④五福轮动", "assets(9)", wf, "assets")
    chk("④五福轮动", "a_share_weak", wf, "a_share_weak")
    chk("④五福轮动", "weak_vote", wf, "weak_vote")
    chk("④五福轮动", "coverage", wf, "coverage")
    chk("④五福轮动", "source", wf, "source")
    chk("④五福轮动", "date", wf, "date")
    chk("④五福轮动", "latest_trade_day", wf, "latest_trade_day")
    chk("④五福轮动", "stale", wf, "stale")

    # ── 5 KPI 大信息块 kpi-box ──────────────────────────────
    p = pd.get("pools") or {}
    chk("⑤KPI", "opp_pool.n", p, "opp_pool.n")
    chk("⑤KPI", "opp_pool.date", p, "opp_pool.date")
    chk("⑤KPI", "pitch.n", p, "pitch.n")
    chk("⑤KPI", "pitch.types", p, "pitch.types")
    chk("⑤KPI", "pitch.date", p, "pitch.date")
    chk("⑤KPI", "tech_pitch.n", p, "tech_pitch.n")
    chk("⑤KPI", "tech_pitch.types", p, "tech_pitch.types")
    chk("⑤KPI", "tech_pitch.date", p, "tech_pitch.date")
    chk("⑤KPI", "forward_track.n", p, "forward_track.n")
    chk("⑤KPI", "stop_alerts.held_near", p, "stop_alerts.held_near")
    chk("⑤KPI", "stop_alerts.held_n", p, "stop_alerts.held_n")
    chk("⑤KPI", "kpi_series.opp", pd, "kpi_series.opp")
    chk("⑤KPI", "kpi_series.pitch", pd, "kpi_series.pitch")
    chk("⑤KPI", "kpi_series.tech", pd, "kpi_series.tech")

    # ── 6 实时行情 rt-box ───────────────────────────────────
    chk("⑥实时行情", "ok", rt, "ok")
    chk("⑥实时行情", "market_open", rt, "market_open")
    chk("⑥实时行情", "up", rt, "up")
    chk("⑥实时行情", "down", rt, "down")
    chk("⑥实时行情", "flat", rt, "flat")
    chk("⑥实时行情", "limit_up", rt, "limit_up")
    chk("⑥实时行情", "limit_down", rt, "limit_down")
    chk("⑥实时行情", "median_chg", rt, "median_chg")
    chk("⑥实时行情", "total_amount_yi", rt, "total_amount_yi")
    chk("⑥实时行情", "gainers", rt, "gainers")
    chk("⑥实时行情", "losers", rt, "losers")
    chk("⑥实时行情", "n_stocks", rt, "n_stocks")
    chk("⑥实时行情", "ts", rt, "ts")

    # ── 7 A股平均股价 avgp-box ──────────────────────────────
    chk("⑦平均股价", "ok", ap, "ok")
    chk("⑦平均股价", "series", ap, "series")
    chk("⑦平均股价", "data_source", ap, "data_source")
    chk("⑦平均股价", "overview.last", ap, "overview.last")
    chk("⑦平均股价", "metric", ap, "metric")

    # ── 8 跨资产轮动防守卡 global-rot-box ───────────────────
    gr = pd.get("global_rotation") or {}
    chk("⑧跨资产防守", "a_share_weak", gr, "a_share_weak")
    chk("⑧跨资产防守", "weak_vote", gr, "weak_vote")
    chk("⑧跨资产防守", "date", gr, "date")
    chk("⑧跨资产防守", "params.min_hold", gr, "params.min_hold")

    # ── 9 今日要点 brief-box ────────────────────────────────
    chk("⑨今日要点", "items", pd, "brief.items")
    chk("⑨今日要点", "n_high", pd, "brief.n_high")

    # ── 10 系统运行状态 sys-box ─────────────────────────────
    chk("⑩系统状态", "next_schedule", pd, "next_schedule")
    chk("⑩系统状态", "api_health", pd, "api_health")

    # ── 11 API 接口状态 api-box ─────────────────────────────
    chk("⑪API状态", "ok_count", ep, "ok_count")
    chk("⑪API状态", "total", ep, "total")
    chk("⑪API状态", "endpoints", ep, "endpoints")
    chk("⑪API状态", "ts", ep, "ts")

    # ── 12 决策链 chain-box / chain-cover ───────────────────
    chk("⑫决策链", "chain.chain", pd, "chain.chain")
    chk("⑫决策链", "chain.latest_td", pd, "chain.latest_td")
    chk("⑫决策链", "chain.summary", pd, "chain.summary")
    chk("⑬互补视图", "available", cc, "available")
    chk("⑬互补视图", "coverage", cc, "coverage")
    # 合法空态：plan.domains 为空 = 决策链当前无缺口（健康态，页面显示"无需补数据"）
    chk("⑬互补视图", "plan.domains", cc, "plan.domains", optional=True, why="空=无需补数据（健康态，非断链）")

    # ── 汇总输出 ────────────────────────────────────────────
    bad = [r for r in ROWS if not r[3].startswith("OK")]
    opt = [r for r in ROWS if r[3] == "OK(合法空态)"]
    lines = []
    lines.append("门户字段级链路校验 @ %s" % __import__("datetime").datetime.now().isoformat(" ", "seconds"))
    lines.append("总检查项 %d · OK %d · 合法空态 %d · 异常 %d"
                 % (len(ROWS), len(ROWS) - len(bad) - 0, len(opt), len(bad)))
    lines.append("")
    cur = None
    for b, lb, pth, st, shown in ROWS:
        if b != cur:
            lines.append("── %s" % b)
            cur = b
        flag = "OK" if st == "OK" else st
        lines.append("   %-14s %-24s %-34s %s" % (flag, lb, pth, shown))
    lines.append("")
    if opt:
        lines.append("★ 合法空态（非断链，语义正确）：")
        for b, lb, pth, st, shown in opt:
            lines.append("   %s · %s = %s" % (b, lb, shown))
        lines.append("")
    if bad:
        lines.append("★ 异常清单：")
        for b, lb, pth, st, shown in bad:
            lines.append("   [%s] %s · %s · %s = %s" % (st, b, lb, pth, shown))
    else:
        lines.append("★ 无异常：门户所有板块字段均取到真实值（合法空态已单列）。")
    txt = "\n".join(lines)
    with open("_portal_field_audit.txt", "w", encoding="utf-8") as f:
        f.write(txt)
    print(txt.encode("utf-8", "replace").decode("utf-8", "replace"))


if __name__ == "__main__":
    main()
