# -*- coding: utf-8 -*-
"""validation/test_etf_nt_api.py — 「资金」页 ETF量化看板 的 HTTP 级验收

覆盖：页面 200 与 Tab 顺序、三个视图的字段与实测数字、**缺值必须是 null 而不是 0**
（禁止 fillna(0) 的同一条纪律）、错误路径如实报错、以及不破坏既有资金页接口。

用法（先确保 deck 在 127.0.0.1:8787 运行）：
    python -X utf8 validation/test_etf_nt_api.py
    python -X utf8 validation/test_etf_nt_api.py --base http://127.0.0.1:8787
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request

FAILS = []


def chk(cond, msg):
    print(("  PASS  " if cond else "  FAIL  ") + msg)
    if not cond:
        FAILS.append(msg)


def get(base, path, timeout=60):
    req = urllib.request.Request(base + path, headers={"User-Agent": "etf-nt-verify"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def getj(base, path):
    st, txt = get(base, path)
    try:
        return st, json.loads(txt)
    except Exception:
        return st, {"_raw": txt[:300]}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8787")
    a = ap.parse_args()
    base = a.base.rstrip("/")

    print("=" * 74)
    print("[1] 页面 /moneyflow")
    st, html = get(base, "/moneyflow")
    chk(st == 200, "HTTP 200")
    chk("ETF量化看板" in html, "页面含「ETF量化看板」Tab")
    chk('id="mf-p-etf"' in html, "页面含 ETF 看板卡片容器 mf-p-etf")
    chk("mf-etf-note" in html, "页面含口径警示容器 mf-etf-note")
    chk("renderEtf" in html and "drawEtfDetailChart" in html, "页面含 ETF 渲染函数")
    i_b = html.find("板块五档（东财）")
    i_e = html.find("['etf', 'ETF量化看板']")
    chk(i_b > 0 and i_e > i_b, "Tab 顺序：板块五档（东财）→ ETF量化看板")
    chk("'data-er', 'data-ei', 'data-es'" in html,
        "bindBar 的 ATTRS 已登记 ETF 按钮属性（漏登记会让三类按钮全哑）")

    print("=" * 74)
    print("[2] /api/live/etf_nt?view=overview")
    st, j = getj(base, "/api/live/etf_nt?view=overview")
    chk(st == 200 and j.get("ok") is True, "HTTP 200 + ok")
    if not j.get("ok"):
        print("    ", json.dumps(j, ensure_ascii=False)[:300])
        return 1
    kpi, rows = j["kpi"], j["rows"]
    print("     KPI: n_nt=%s 国家队合计=%s亿份 报告期=%s 新进=%s" % (
        kpi["n_nt"], round(kpi["nt_shares_yi"], 2), kpi.get("report_latest_std"), kpi["n_new"]))
    chk(kpi["n_nt"] > 0 and len(rows) == kpi["n_nt"], "明细行数 == KPI 国家队只数")
    chk(len(j["quarter_series"]) > 10, "季频合计点 > 10（实测 %d）" % len(j["quarter_series"]))
    chk(len(j["daily_series"]) > 10, "日频合计点 > 10（实测 %d）" % len(j["daily_series"]))
    chk(len(j["index_overlay"]) >= 1, "指数叠加 >= 1 条")
    chk(len(j.get("caveats") or []) >= 2, "口径警示随数据下发")
    chk(all(k in rows[0] for k in ("code", "exchange", "shares_yi", "chg_d", "chg_q",
                                   "nt_ratio", "nt_shares_yi", "is_new", "report_date")),
        "明细行字段齐全")
    # ★禁止 fillna(0)：深市没有日频历史 ⇒ 日/周/月变化必须是 null（不是 0）
    sz = [r for r in rows if r["exchange"] == "SZ"]
    if sz:
        chk(all(r["chg_d"] is None and r["chg_w"] is None and r["chg_m"] is None for r in sz),
            "深市日/周/月变化为 null（无日频历史，未填 0）")
    sh = [r for r in rows if r["exchange"] == "SH"]
    chk(any(r["chg_d"] is not None for r in sh), "沪市有日频变化值")
    # ★合计曲线只取标准季末（非标报告期混入会造成假暴跌）
    bad = [p for p in j["quarter_series"] if p["d"][5:] not in ("03-31", "06-30", "09-30", "12-31")]
    chk(not bad, "季频合计点全部是标准季末（非标 %d 个）" % len(bad))
    chk(j.get("quarter_nonstd_periods") is not None, "接口已披露被排除的非标报告期数")

    print("=" * 74)
    print("[3] view=list（KPI 与列表必须同口径）")
    st, jl = getj(base, "/api/live/etf_nt?view=list")
    chk(st == 200 and jl.get("ok") is True, "HTTP 200 + ok")
    chk(len(jl["rows"]) == len(rows), "list 行数 == overview 行数")
    chk(jl["kpi"]["n_new"] == jl["list_stats"]["n_new"],
        "KPI 新进 == 列表新进（同口径，实测 %s/%s）" % (jl["kpi"]["n_new"], jl["list_stats"]["n_new"]))

    print("=" * 74)
    print("[4] view=detail（沪市 + 深市各一只）")
    picks = []
    if sh:
        picks.append(sh[0]["code"])
    if sz:
        picks.append(sz[0]["code"])
    for code in picks[:2]:
        st, d = getj(base, "/api/live/etf_nt?view=detail&code=" + code)
        chk(st == 200 and d.get("ok") is True, "%s detail ok" % code)
        if not d.get("ok"):
            continue
        stt = d["stats"]
        print("     %s %s 最新份额=%s亿份(源 %s) 国家队占比=%s%% 持有人=%s" % (
            code, d["info"].get("name"), stt.get("shares_yi") and round(stt["shares_yi"], 2),
            stt.get("shares_src"), d["info"].get("nt_ratio"),
            "/".join(d["info"].get("nt_holders") or [])[:60]))
        chk(len(d["holder_latest"]["rows"]) == 10, "%s 最新期十大持有人 = 10 行" % code)
        chk(len(d["price"]) > 50, "%s 价格序列 > 50 行（实测 %d）" % (code, len(d["price"])))
        chk(len(d["quarter_shares"]) > 2, "%s 季频份额 > 2 期" % code)
        chk(any(h["is_nt"] for h in d["holder_latest"]["rows"]), "%s 最新期含国家队标记" % code)
        chk(stt.get("shares_src") in ("sse_daily", "szse_snapshot", "em_quarter"),
            "%s 最新份额来源已标注（%s）" % (code, stt.get("shares_src")))

    print("=" * 74)
    print("[5] 错误路径必须如实报错")
    st, d = getj(base, "/api/live/etf_nt?view=detail")
    chk(d.get("ok") is False and d.get("error"), "缺 code → 如实报错")
    st, d = getj(base, "/api/live/etf_nt?view=detail&code=999999")
    chk(d.get("ok") is False and d.get("error"), "未知 code → 如实报错")

    print("=" * 74)
    print("[6] 未破坏既有「资金」页接口")
    for p in ("/api/live/moneyflow?view=market",
              "/api/live/moneyflow?view=board&board_type=industry&bperiod=today"):
        st, d = getj(base, p)
        chk(st == 200 and d.get("ok") is not False, p + " 仍 200")

    print("=" * 74)
    if FAILS:
        print("%d FAILURES:" % len(FAILS))
        for m in FAILS:
            print("  - " + m)
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
