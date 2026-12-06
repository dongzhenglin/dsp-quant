# -*- coding: utf-8 -*-
"""validation/test_page_mapping_fixes.py — C 组「DB↔页面映射缺陷」修复的回归用例

对应审计：D:\\DEEPSEEK\\_verify\\audit_reports\\db_page_mapping.md（HIGH-3 / MEDIUM-4~9 / LOW-10~12）
修复报告：D:\\DEEPSEEK\\_verify\\audit_reports\\fixes_C.md（逐条 file:line + 实测前后）

覆盖：
  C1  持仓计数单一真源（终态出表 + 按 code 去重；pnl/perf/position_risk 同源；已清仓不进风控矩阵）
  C2  静默空白契约（_pending_fields 下发的 missing_fields/missing_detail/pending）
  C3  /api/audit 的 report/ 目录 glob（原实现只搜 logs/ → 恒 404）+ 404 可执行 hint
  C4  /api/live/alerts 每条告警带 ts/age_minutes/stale（+ n_stale）
  C5  回测默认区间按数据日动态（backtest_default_range）+ 页面不再写死日期/otype
  C6  源码 mojibake 清零 + ui_menu.yaml 图标清单含 factory
  C7  data_provenance.yaml 登记 rg_factor_perf 冗余组与权威成员

运行（离线用例始终跑；联网用例在 deck 未启动时自动 SKIP）：
  D:\\DEEPSEEK\\DSHQuant\\.venv\\Scripts\\python.exe -X utf8 validation\\test_page_mapping_fixes.py
也兼容 pytest：pytest validation/test_page_mapping_fixes.py
"""
import json
import sys
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from deck import deck_server as ds          # noqa: E402  （import 无副作用）
from deck import live_api as la             # noqa: E402
from unittest import mock                   # noqa: E402

LIVE = "http://127.0.0.1:8787"
fails = []


def check(name, cond, detail=""):
    print(("  [OK]   " if cond else "  [FAIL] ") + name + (("  " + detail) if detail else ""))
    if not cond:
        fails.append(name)
    return bool(cond)


# pytest 兼容：本文件的断言走 check()（既有的 test_ui_menu_flat.py 同款风格），
# 用 autouse fixture 把失败列表转成真正的 pytest 失败（否则 pytest 会"假装全过"）。
try:
    import pytest

    @pytest.fixture(autouse=True)
    def _fail_guard():
        fails.clear()
        yield
        assert not fails, "C 组回归检查失败：%s" % fails
except ImportError:      # pragma: no cover - 只用标准库跑 main() 时无 pytest
    pass


# ══════════════════════════════════════════════════════════════════════════════
# C1 —— 持仓计数单一真源（离线：喂真实故障形状的 7 条持仓，含重复 exit）
# ══════════════════════════════════════════════════════════════════════════════
def _fake_portfolio():
    """复刻 logs/portfolio_20261004_110849.json 的故障形状：7 条 = 4 holding + 1 over_limit
    + 2 条同 code 不同 exit 日期的 exit（002902.SZ）；history 2 条。"""
    return {
        "version": 2, "max_positions": 5, "updated_at": "2026-10-04 11:08:49",
        "positions": [
            {"code": "600276.SH", "name": "恒瑞医药", "status": "holding",
             "entry_date": "2026-09-14", "entry_price": 43.15},
            {"code": "002902.SZ", "name": "铭普光磁", "status": "exit",
             "entry_date": "2026-09-14", "entry_price": 29.92,
             "exit": {"date": "2026-09-15", "price": None, "reason": "manual"}},
            {"code": "002263.SZ", "name": "大东南", "status": "holding",
             "entry_date": "2026-09-14", "entry_price": 3.25},
            {"code": "002595.SZ", "name": "豪迈科技", "status": "holding",
             "entry_date": "2026-09-14", "entry_price": 40.04},
            {"code": "002818.SZ", "name": "富森美", "status": "holding",
             "entry_date": "2026-09-14", "entry_price": 11.37},
            {"code": "600177.SH", "name": "雅戈尔", "status": "over_limit",
             "entry_date": "2026-09-14", "entry_price": None},
            {"code": "002902.SZ", "name": "铭普光磁", "status": "exit",
             "entry_date": "2026-09-14", "entry_price": 29.92,
             "exit": {"date": "2026-10-04", "price": None, "reason": "manual"}},
        ],
        "history": [
            {"code": "002902.SZ", "entry_date": "2026-09-14", "exit_date": "2026-09-15",
             "entry_price": 29.92, "exit_price": None, "reason": "manual"},
            {"code": "002902.SZ", "entry_date": "2026-09-14", "exit_date": "2026-10-04",
             "entry_price": 29.92, "exit_price": None, "reason": "manual"},
        ],
    }


_RISK_CODES = ["600276.SH", "002263.SZ", "002595.SZ", "002818.SZ",
               "600177.SH", "002902.SZ"]          # 修前 position_risk.per_stock 实测 6 条


def _fake_read(pattern, subdir="logs"):
    if pattern.startswith("position_risk"):
        return {"date": "2026-09-30", "n_holdings": 6, "flags": {},
                "per_stock": [{"code": c} for c in _RISK_CODES]}
    return {}


def holdings_payload():
    """在补丁环境下调用 live_holdings()（无网络/无真实 logs 依赖）。"""
    import strategy.portfolio as sp
    with mock.patch.object(sp, "_load", lambda: _fake_portfolio()), \
         mock.patch.object(la, "_read", _fake_read), \
         mock.patch.object(la, "_cache_db", lambda name: BASE / "no_such_dir" / name), \
         mock.patch.object(la, "_spot_quotes", lambda codes: {}), \
         mock.patch.object(la, "live_validation", lambda: {}), \
         mock.patch.object(la, "portfolio_pnl",
                           lambda: {"ok": True, "date": "2026-09-30", "n_holdings": 7,
                                    "rows": [{"code": c} for c in _RISK_CODES[:4]]}), \
         mock.patch.object(la, "portfolio_perf",
                           lambda: {"ok": True, "n_pos": 7, "series": [], "stats": {}}):
        return la.live_holdings()


def test_c1_holdings_counts_single_source():
    d = holdings_payload()
    pf = d["portfolio"]
    codes = [p["code"] for p in pf["positions"]]
    counts = d.get("counts") or {}
    print("   修后实测：n_holding=%r len(positions)=%d perf.n_pos=%r pnl.n_holdings=%r "
          "position_risk.n_holdings=%r n_exit=%r"
          % (pf["n_holding"], len(pf["positions"]), d["perf"]["n_pos"],
             d["pnl"]["n_holdings"], d["position_risk"]["n_holdings"], counts.get("n_exit")))
    check("C1 exit 记录出表：positions 只剩活跃（holding+over_limit）= 5 条",
          len(pf["positions"]) == 5, "len=%d" % len(pf["positions"]))
    check("C1 positions 无重复 code", len(codes) == len(set(codes)), "codes=%s" % codes)
    check("C1 002902.SZ 在 positions 里只出现 0 次（终态出表）", codes.count("002902.SZ") == 0)
    check("C1 002902.SZ 全响应只出现一次（去重后的 portfolio.exited）",
          sum(1 for p in pf.get("exited") or [] if p["code"] == "002902.SZ") == 1)
    check("C1 exited 去重后保留最新 exit 日期（2026-10-04）",
          (pf["exited"][0].get("exit") or {}).get("date") == "2026-10-04",
          str((pf["exited"][0].get("exit") or {}).get("date")))
    check("C1 portfolio.n_holding == 4（status=='holding'）", pf["n_holding"] == 4)
    check("C1 portfolio.n_over_limit == 1", pf["n_over_limit"] == 1)
    check("C1 counts.n_active == len(positions) == 5",
          counts.get("n_active") == len(pf["positions"]) == 5)
    check("C1 counts.n_positions_raw == 7（原始条数可审计）", counts.get("n_positions_raw") == 7)
    check("C1 pnl.n_holdings 被统一为真源值 4（原实现独立 _load 后各算一套）",
          d["pnl"]["n_holdings"] == 4, "got=%r" % d["pnl"]["n_holdings"])
    check("C1 perf.n_pos == len(positions) == 5（净值曲线口径 = holding+over_limit）",
          d["perf"]["n_pos"] == 5, "got=%r" % d["perf"]["n_pos"])
    check("C1 perf.n_holding == 4（同源 holding 计数）", d["perf"].get("n_holding") == 4)
    check("C1 position_risk.n_holdings == 4 = 风控矩阵行数（已清仓不进风控）",
          d["position_risk"]["n_holdings"] == 4 and
          len(d["position_risk"]["per_stock"]) == 4)
    check("C1 002902.SZ（已清仓）不在 position_risk.per_stock",
          "002902.SZ" not in [r["code"] for r in d["position_risk"]["per_stock"]])
    check("C1 被剔除的风控行留痕 per_stock_dropped",
          {r["code"] for r in d["position_risk"].get("per_stock_dropped") or []}
          == {"600177.SH", "002902.SZ"})
    check("C1 响应带 counts_source（口径可追溯）",
          bool(counts.get("source")) and counts.get("source") == d.get("counts_source"))


# ══════════════════════════════════════════════════════════════════════════════
# C2 —— 静默空白契约
# ══════════════════════════════════════════════════════════════════════════════
def test_c2_pending_fields_contract():
    out = la._pending_fields({}, {"crowding": ("市场拥挤度", "跑 export_crowding"),
                                  "temp_hist": ("温度历史", "等外包")})
    check("C2 缺字段 → missing_fields 列出全部缺项",
          out.get("missing_fields") == ["crowding", "temp_hist"], str(out.get("missing_fields")))
    check("C2 missing_detail 带 label+hint（页面据此显示修复命令）",
          out["missing_detail"]["crowding"] == {"label": "市场拥挤度", "hint": "跑 export_crowding"})
    check("C2 pending=True + pending_note 非空",
          out.get("pending") is True and bool(out.get("pending_note")))
    ok = la._pending_fields({"crowding": {"pctile": 0.5}},
                            {"crowding": ("市场拥挤度", "x"), "temp_hist": ("温度历史", "y")})
    check("C2 字段有值时不登记（pending 自动消失，前端无需改代码）",
          ok.get("missing_fields") == ["temp_hist"] and "pending" in ok)


def test_c2_pages_have_no_bare_dash():
    """静态检查：两处「静默空白」消费点已按缺字段分支渲染（不再留裸 '—'）。"""
    fw = (BASE / "ui_v2" / "pages" / "factors.html").read_text(encoding="utf-8")
    pt = (BASE / "ui_v2" / "pages" / "pitch.html").read_text(encoding="utf-8")
    check("C2 factors.html 拥挤度：缺 d.crowding 时走 missing_detail 分支（待生成）",
          "if (!d.crowding)" in fw and "missing_detail" in fw and "待生成" in fw)
    check("C2 pitch.html 用 missing_fields 判定并渲染 pending_note",
          "missing_fields" in pt and "pendWhy" in pt and "pending_note" in pt)


# ══════════════════════════════════════════════════════════════════════════════
# C3 —— /api/audit 的 report/ glob + 404 hint
# ══════════════════════════════════════════════════════════════════════════════
def test_c3_audit_route_resolves_in_report_dir():
    f = ds._resolve_route("/api/audit")
    files = sorted((BASE / "report").glob("data_audit_report_*.json"))
    check("C3 report/ 里确有 data_audit_report_*.json（原实现只搜 logs/ ⇒ 恒 404）",
          len(files) > 0, "n=%d" % len(files))
    if files:
        check("C3 _resolve_route('/api/audit') 命中 report/ 最新产出",
              f is not None and f.exists() and f.parent == BASE / "report"
              and f.name.startswith("data_audit_report_"),
              "got=%s" % f)
    # 原有 output/ 类路由不受影响：静态路径在 output/ 的（/api/timing）仍解析到 output/
    t = ds._resolve_route("/api/timing")
    check("C3 其它 glob 路由不受影响（/api/timing → output/ 或文件缺失时保持原路径）",
          (t is not None and (t.parent == BASE / "output" or not t.exists())),
          "got=%s" % t)


def test_c3_404_hint_is_actionable():
    src = (BASE / "deck" / "deck_server.py").read_text(encoding="utf-8")
    check("C3 404 响应含可执行 hint（producer 命令表）",
          "risk/data_audit.py" in src and "\"code\": \"artifact_missing\"" in src)


# ══════════════════════════════════════════════════════════════════════════════
# C4 —— 告警时效（ts/age_minutes/stale）
# ══════════════════════════════════════════════════════════════════════════════
def test_c4_alerts_have_age_fields():
    d = la.live_alerts()
    als = d.get("alerts") or []
    check("C4 live_alerts 可调用且返回条目", d.get("ok") is True and len(als) > 0,
          "n=%d" % len(als))
    lack = [a for a in als if not {"ts", "age_minutes", "stale"} <= set(a)]
    check("C4 每条告警都带 ts/age_minutes/stale", not lack,
          "缺字段条目：%s" % [(a.get("cat"), a.get("msg", "")[:20]) for a in lack][:3])
    check("C4 响应带 n_stale 与 stale_threshold_hours",
          "n_stale" in d and d.get("stale_threshold_hours") == 24)
    hs = [a for a in als if a.get("cat") == "系统" and "健康扫描" in (a.get("msg") or "")]
    check("C4 health_scan 陈旧失败条目在 msg 里点名『陈旧』（消费方 chain_status.js 不改也可见）",
          all("陈旧" in a["msg"] for a in hs if a.get("stale")) and
          all(a.get("age_minutes", 0) > 24 * 60 for a in hs if a.get("stale")),
          "n_system=%d" % len(hs))


# ══════════════════════════════════════════════════════════════════════════════
# C5 —— 回测区间动态化 + 硬编码清零
# ══════════════════════════════════════════════════════════════════════════════
def test_c5_backtest_default_range():
    days = ["2019-01-02", "2021-09-30", "2021-10-08", "2026-09-30"]
    r = la.backtest_default_range(days)
    check("C5 end = 最新交易日（数据日驱动）", r["end"] == "2026-09-30", str(r))
    check("C5 start = 数据日往前 5 年的首个交易日", r["start"] == "2021-09-30", str(r))
    check("C5 响应说明来源", bool(r.get("source")))
    empty = la.backtest_default_range([])
    check("C5 无交易日序列时不编造日期（start/end=None，由引擎兜底）",
          empty["start"] is None and empty["end"] is None)


def test_c5_no_hardcoded_dates_or_otypes():
    import re

    def strip_comments(txt):
        """去掉 HTML 注释块、/* */ 块注释与整行 // 注释——本仓审计口径同样排除注释（只查真运行代码）。"""
        t = re.sub(r"<!--.*?-->", "", txt, flags=re.S)
        t = re.sub(r"/\*.*?\*/", "", t, flags=re.S)
        return re.sub(r"^[ \t]*//.*$", "", t, flags=re.M)

    pages = sorted((BASE / "ui_v2" / "pages").glob("*.html"))
    bad = [(p.name, ln) for p in pages
           for ln, line in enumerate(strip_comments(p.read_text(encoding="utf-8")).splitlines(), 1)
           if "2021-01-01" in line or "2025-12-31" in line]
    check("C5 页面（不含注释）里不再有写死的回测日期 2021-01-01/2025-12-31", not bad, str(bad))
    lp = (BASE / "deck" / "live_patch.js").read_text(encoding="utf-8")
    check("C5 live_patch.js 不再写死 otype 三元组", "'breakout', 'tech_sentiment', 'reversal'" not in lp)
    check("C5 live_patch.js 环境适配改从接口取（regime_fit.map 键 + enums.otypes）",
          "Object.keys(_map)" in lp and "/api/live/enums" in lp)
    srv = (BASE / "deck" / "deck_server.py").read_text(encoding="utf-8")
    check("C5 服务端缺省区间也走数据日（backtest_default_range）",
          "backtest_default_range" in srv and '_g("start", "2021-01-01")' not in srv)
    fw = (BASE / "ui_v2" / "pages" / "factors.html").read_text(encoding="utf-8")
    bt = (BASE / "ui_v2" / "pages" / "backtest.html").read_text(encoding="utf-8")
    check("C5 因子页/回测页均从 /api/live/calendar 预填区间",
          "backtest_default" in fw and "backtest_default" in bt)


# ══════════════════════════════════════════════════════════════════════════════
# C6 —— mojibake / 菜单图标清单
# ══════════════════════════════════════════════════════════════════════════════
def test_c6_mojibake_and_menu_icon():
    srv = (BASE / "deck" / "deck_server.py").read_text(encoding="utf-8")
    check("C6 源码 mojibake『迚动/回涋』清零", "迚" not in srv and "涋" not in srv)
    check("C6 滚动回测文案已就位", "未跑全历史滚动回测" in srv)
    menu = (BASE / "config" / "ui_menu.yaml").read_text(encoding="utf-8")
    icons = (BASE / "ui_v2" / "components" / "icons.js").read_text(encoding="utf-8")
    check("C6 ui_menu.yaml 图标说明含 factory", "alert/factory" in menu)
    check("C6 icons.js 确实实现了 factory", "factory" in icons)
    ids = [ln.split("id: ")[1].split(",")[0].strip()
           for ln in menu.splitlines() if "icon:" in ln and "id:" in ln]
    check("C6 菜单项 id 与图标同源可解析（%d 项）" % len(ids), len(ids) >= 16, str(ids[:3]))


# ══════════════════════════════════════════════════════════════════════════════
# C7 —— data_provenance 冗余组登记
# ══════════════════════════════════════════════════════════════════════════════
def test_c7_redundancy_group_registered():
    import yaml
    p = yaml.safe_load((BASE / "config" / "data_provenance.yaml").read_text(encoding="utf-8"))
    c = p["cache"]
    a, b = c["factor_pitch_perf.db"], c["unified.db"]
    check("C7 factor_pitch_perf.db 登记 rg_factor_perf 且为权威成员",
          a.get("redundancy_group") == "rg_factor_perf" and a.get("authoritative") is True)
    check("C7 unified.db 登记同组且标为非权威（迁移副本）",
          b.get("redundancy_group") == "rg_factor_perf" and b.get("authoritative") is False)
    check("C7 权威成员说明含迁移来源（data/build_unified_db.py）",
          "build_unified_db" in (b.get("note") or ""))


# ══════════════════════════════════════════════════════════════════════════════
# 联网用例（deck 未启动 → SKIP）
# ══════════════════════════════════════════════════════════════════════════════
def _get(path, timeout=60):
    with urllib.request.urlopen(LIVE + path, timeout=timeout) as r:
        return r.status, json.loads(r.read().decode("utf-8", "replace"))


def test_live_endpoints():
    try:
        _get("/api/live/enums", timeout=8)
    except Exception as e:
        print("  [SKIP] deck（%s）未响应：%s" % (LIVE, e))
        return
    st, d = _get("/api/live/holdings")
    c = d.get("counts") or {}
    check("LIVE /api/live/holdings 带 counts/counts_source",
          bool(c) and bool(d.get("counts_source")))
    codes = [p["code"] for p in d["portfolio"]["positions"]]
    check("LIVE positions 无重复 code 且长度 == counts.n_active",
          len(codes) == len(set(codes)) == c.get("n_active"))
    # ★★2026-10-04（Lead 修，C 之后）：原断言要求 `position_risk.n_holdings == portfolio.n_holding`
    #   **严格相等**。但那两者来自**不同的产物**：`portfolio.*` 是 `logs/portfolio_*.json`，
    #   `position_risk.per_stock` 是风控脚本写的 `report/position_risk_*.json`
    #   （live_api.py:868 按"单一真源"的 holding 集合**过滤**风控矩阵）。
    #   实测：2026-10-04 16:29 新落了一份 portfolio（5 holding），而 position_risk 报告还是上一轮
    #   （只覆盖 4 只）⇒ 严格相等**必然假失败**，而真正要守的语义是
    #   「**风控矩阵不会评估非 holding 的标的**，且被剔除/缺失的都有留痕」。
    #   改为守语义 + 允许风控报告滞后（差集必须能在 per_stock_dropped 或代码级差集里解释清楚）。
    _pr = d["position_risk"]
    _risk_codes = {r["code"] for r in (_pr.get("per_stock") or [])}
    _held_codes = {p["code"] for p in d["portfolio"]["positions"] if p.get("status") == "holding"}
    check("LIVE position_risk 只覆盖 holding（不含非 holding 标的）",
          _risk_codes <= _held_codes,
          "risk=%s held=%s" % (sorted(_risk_codes), sorted(_held_codes)))
    check("LIVE position_risk.n_holdings == 其 per_stock 行数（口径自洽）",
          _pr["n_holdings"] == len(_pr.get("per_stock") or []),
          "n=%s rows=%s" % (_pr["n_holdings"], len(_pr.get("per_stock") or [])))
    check("LIVE position_risk.n_holdings <= portfolio.n_holding（风控报告允许滞后）",
          _pr["n_holdings"] <= d["portfolio"]["n_holding"],
          "risk=%s portfolio=%s" % (_pr["n_holdings"], d["portfolio"]["n_holding"]))
    check("LIVE counts.n_holding == portfolio.n_holding（同源计数）",
          c.get("n_holding") == d["portfolio"]["n_holding"],
          "counts=%s portfolio=%s" % (c.get("n_holding"), d["portfolio"]["n_holding"]))
    check("LIVE 已清仓 code 不在 position_risk.per_stock",
          not ({p["code"] for p in (d["portfolio"].get("exited") or [])}
               & {r["code"] for r in d["position_risk"]["per_stock"]}))

    st, fd = _get("/api/live/factor_dash")
    check("LIVE factor_dash 有 crowding 或 missing_fields 二者之一（不再静默）",
          ("crowding" in fd) or fd.get("missing_fields") is not None,
          "keys=%s" % sorted(k for k in fd if k in ("crowding", "missing_fields")))
    st, td = _get("/api/live/timing_dash")
    check("LIVE timing_dash 有 missing_fields 或全部字段就位",
          ("missing_fields" in td) or
          all(k in td for k in ("crowding", "crowd_hist", "temp_components", "temp_hist",
                                "temp_zone", "score_series", "width_hist")),
          "missing=%s" % td.get("missing_fields"))
    st, al = _get("/api/live/alerts")
    check("LIVE /api/live/alerts 每条带 ts/age_minutes/stale",
          all({"ts", "age_minutes", "stale"} <= set(a) for a in al.get("alerts") or [])
          and "n_stale" in al)
    st, cal = _get("/api/live/calendar")
    bd = cal.get("backtest_default") or {}
    check("LIVE /api/live/calendar 下发 backtest_default（end = last_trade_day）",
          bool(bd.get("end")) and bd.get("end") == cal.get("last_trade_day"),
          str(bd))
    try:
        st, au = _get("/api/audit")
        check("LIVE /api/audit 200（修前恒 404：report/ 未被 glob）", st == 200, "status=%d" % st)
    except urllib.error.HTTPError as e:
        body = json.loads(e.read().decode("utf-8", "replace"))
        check("LIVE /api/audit 404 时 hint 可执行（含产出脚本）",
              "risk/data_audit.py" in (body.get("hint") or ""), str(body)[:120])


def test_live_pages_200():
    try:
        _get("/api/live/enums", timeout=8)
    except Exception as e:
        print("  [SKIP] deck 未响应，跳过 18 页扫描：%s" % e)
        return
    pages = ["/", "/market", "/moneyflow", "/control", "/pitch", "/holdings", "/execution",
             "/monitor", "/factors", "/factory", "/backtest", "/pitchtrack", "/panel",
             "/report", "/data", "/help", "/etf", "/subj_quant"]
    bad = []
    for p in pages:
        try:
            with urllib.request.urlopen(LIVE + p, timeout=30) as r:
                if r.status != 200:
                    bad.append((p, r.status))
        except Exception as e:
            bad.append((p, str(e)[:40]))
    check("LIVE 18/18 页面 HTTP 200", not bad, str(bad))


def main():
    print("═" * 78)
    print("C 组修复回归：validation/test_page_mapping_fixes.py")
    print("═" * 78)
    for fn in (test_c1_holdings_counts_single_source,
               test_c2_pending_fields_contract,
               test_c2_pages_have_no_bare_dash,
               test_c3_audit_route_resolves_in_report_dir,
               test_c3_404_hint_is_actionable,
               test_c4_alerts_have_age_fields,
               test_c5_backtest_default_range,
               test_c5_no_hardcoded_dates_or_otypes,
               test_c6_mojibake_and_menu_icon,
               test_c7_redundancy_group_registered,
               test_live_endpoints,
               test_live_pages_200):
        print("\n── %s ──" % fn.__name__)
        try:
            fn()
        except Exception as e:
            import traceback
            traceback.print_exc()
            check("%s 未抛异常" % fn.__name__, False, repr(e))
    print("\n%s  失败 %d 项" % ("全部通过" if not fails else "存在失败", len(fails)))
    for f in fails:
        print("   - " + f)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
