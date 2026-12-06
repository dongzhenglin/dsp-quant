# -*- coding: utf-8 -*-
"""data/health_scan.py — ★2026-08-12 百轮#82 全站健康扫描（页面 + API + 一致性）
把 #75 手动 curl 扫描固化为可重复脚本：20 页面 + 27 API + 13 项一致性 → 时间戳报告。
防回归工程底座：每次改代码后跑一遍；挂 dev_auto 8.59 每 4h 自动留档；预警中心消费。

用法：python data/health_scan.py [--quiet]   （退出码 0=全绿 / 1=有失败）
输出：report/health_scan_{ts}.json（时间戳，写保护免疫）
"""
import argparse
import json
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent

# ★2026-09-13：子步骤解释器必须优先仓库自带 Python（系统 Python 常无 numpy/pandas
#   → 子步骤全崩、产物全空；见 data/py_runtime.py 记载的 2026-09-12 事故）。
try:
    from data.py_runtime import repo_python as _repo_python
    PY = _repo_python()
except Exception:
    PY = sys.executable
sys.path.insert(0, str(BASE))

HOST = "http://127.0.0.1:8787"

PAGES = [
    "/", "/pitch.html", "/pitch", "/holdings", "/factors", "/help",
    "/execution", "/execution.html",
    # ★2026-09-29 大盘页（平均股价；★2026-09-30 全A 主口径＝同花顺 830000，读 /api/live/avg_price）
    "/market", "/market.html",
    # ★2026-09-30 资金流向看板（读 /api/live/moneyflow）
    "/moneyflow", "/moneyflow.html",
    "/timing_dash.html", "/timing_dash", "/holdings_dash.html", "/factors_dash.html", "/help_dash.html",
    "/dashboard_opp.html", "/dashboard_watch.html",
    "/dashboard_factors.html", "/dashboard_backtest.html",
    "/dashboard_auction.html", "/dashboard_actions.html", "/dashboard_history.html",
    "/dashboard_glossary.html", "/dashboard_pitchtrack.html", "/dashboard_research_lib.html",
    "/dashboard_stockcheck.html", "/system_overview.html", "/dashboard_techpitch.html",
    "/dashboard_live.html", "/dashboard_ranks.html", "/dashboard_dynamic.html",
]
# 301 是 P-1 去重设计（dashboard_pool → 观察池）+ #155 新架构短路由临时映射（S7-S9 已建真页，保留兼容）
PAGES_301_OK = ["/dashboard_pool.html", "/dashboard_monitor.html", "/dashboard_research.html",
                "/dashboard_holdings.html"]   # ★#363 旧持有池页 → /holdings（v2 持仓页）


def _routes_from_inventory():
    """从 `config/page_inventory.yaml` 派生**全部页面型路由**（·★2026-10-07 R12 新增）。

    为什么要有：R11 之前的 `PAGES`/`PAGES_301_OK` 是**手写常量**，实测只覆盖 33 条路由，
    而清单里是 62 条 —— 即 `活页 22/22` 只说了**页面面的一部分**（v2 的 /backtest /control /monitor
    /factory /panel /report /data /etf /subj_quant /pitchtrack 等**当时根本没被扫**）。
    这与 R8 修的是同一类问题：**分母写小了，绿就显得更好看**。

    规则（只取**主入口**，避免别名重复探测）：
      · `live_pages` 主 route（含 `legacy-live` 的 `dashboard_*` 旧 URL）
      · `frozen_pages` / `legacy_pages` 的 route（含别名：它们没有主/别名之分）
      · `redirect_pages` → `expect=301`（单独计数，不计入功能页）
    返回 `[(route, expect_status, kind)]`；清单不可用时返回 []（调用方回退手写常量）。
    """
    try:
        from data.page_inventory import load as _pi_load
        _d = _pi_load()
    except Exception:
        return []
    out = []
    for x in _d.get('live_pages') or []:
        out.append((x['route'], 200, x.get('kind') or 'v2'))
    for x in _d.get('frozen_pages') or []:
        out.append((x['route'], int(x.get('status') or 200), 'frozen'))
    for x in _d.get('legacy_pages') or []:
        out.append((x['route'], 200, 'legacy'))
        for _a in x.get('aliases') or []:
            out.append((_a, 200, 'legacy'))
    for x in _d.get('redirect_pages') or []:
        out.append((x['route'], 301, 'redirect'))
    # 去重（同一 route 只留一条，保持首次出现的 expect/kind）
    _seen, _uniq = set(), []
    for _r, _e, _k in out:
        if _r in _seen:
            continue
        _seen.add(_r)
        _uniq.append((_r, _e, _k))
    return _uniq

APIS = [
    "/api/timing", "/api/decisions", "/api/pitch_v2", "/api/tech_pitch", "/api/winrates",
    "/api/live/opp", "/api/live/watch", "/api/live/holdings", "/api/live/tech",
    "/api/live/forward", "/api/live/factors", "/api/live/audit", "/api/live/pools",
    "/api/live/pool", "/api/live/chain", "/api/live/review", "/api/live/alerts",
    "/api/live/funnel", "/api/live/actions", "/api/live/brief", "/api/live/calendar",
    "/api/live/validation", "/api/live/strong_hits", "/api/pitch_track",
    "/api/stock_check?code=003010", "/api/system_live", "/api/live/ranks",
    "/api/live/timing_dash", "/api/live/factor_dash", "/api/live/portal_dash", "/api/live/enums",
    # ★执行层数据通道（execution/live_api.py）
    "/api/live/execution", "/api/live/execution_positions", "/api/live/execution_orders",
    "/api/live/execution_alerts", "/api/live/execution_enums",
    # ★2026-09-29 平均股价（本地库只读；★2026-09-30 主口径＝同花顺 830000，未接入时自动回退本地口径）
    "/api/live/avg_price",
    # ★2026-09-30 资金流向看板（大盘/申万行业/个股/东财板块五档）
    "/api/live/moneyflow",
]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """不跟随重定向（301 检查用——urlopen 默认跟随会把 301 显示成 200）"""
    def redirect_request(self, *a, **k):
        return None


_no_redir = urllib.request.build_opener(_NoRedirect)


def _http_body(path: str, timeout: int = 15) -> str:
    """取页面 HTML 正文（·★2026-10-07 R8 新增）。

    为什么需要：`_http()` 只返回状态码 —— 而**「200」不能回答「这页新鲜吗」**。
    冻结页的特征恰是正文里写着一个旧日期，故须取回正文才能算「数据停滞天数」。
    失败返回空串（不计失败，由 `_http()` 那条负责判可达性）。
    """
    try:
        import urllib.request as _u
        r = _u.urlopen(HOST + path, timeout=timeout)
        return r.read().decode('utf-8', errors='replace')
    except Exception:
        return ""


def _http(path: str, timeout: int = 15, follow: bool = True) -> int:
    try:
        if follow:
            r = urllib.request.urlopen(HOST + path, timeout=timeout)
        else:
            r = _no_redir.open(HOST + path, timeout=timeout)
        return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception:
        return 0


# ── ·★2026-10-07 R3：`_sched_status()` / `_sched_block()` **已删除，收敛到唯一真源** ──
#   解析实现现在只有一处：`data/sched_tasks.py::parse_schtasks_verbose()`（+ `status_is_disabled()`），
#   本文件通过 `probe_state()` 消费，`deck/system_live.py` 通过 `machine_names()` 消费。
#   为什么删：同一条判据存在两份实现 ⇒ 迟早给出两个答案。
#   ★而且旧 `_sched_block()` 自身就带一个**真 bug**：它用 `_re.split(r"...TaskName:\s*", txt)`
#   （**带捕获组**）再取 `parts[1:]` —— `re.split` 在带捕获组时会把**捕获到的文本也放进结果列表**，
#   于是 `parts[1:]` **整体错位一位**，`_p` 实际是**任务名本身**而非块体，
#   `_p.lstrip("\\").strip() == name` 只在「名字恰好等于名字」时成立 ⇒ 解出的块与名字可能错位。
#   本轮收敛时新实现先踩了同一个坑（实测把 `TickCollect` 与 `DevDriver` 的 Ready/Disabled 对调），
#   已改为按名字位置切块，并在 `validation/test_sched_canonical.py` A6 钉成反证。


def _page_data_date(html: str) -> tuple:
    """抠出页内自称的**快照日期**并说明来源（·★2026-10-07 R10 重写）。

    为什么重写：R8 的实现「取页内**第一个** `YYYY-MM-DD`」**不可靠** —— 实测取到的是：
      · 页头/CSS 注释（`★UI 标准 v1（2026-08-13）`）⇒ 报的是**模板版本**不是数据日；
      · **我自己加的弃用横幅**（`2026-08-13/14`）⇒ pitchtrack 一度被算出 **2026-10-07**、停滞 0 天，
        即**横幅把陈旧页「变新鲜」**了。

    现按**优先级**取，并回传来源以便读者判断：
      ① `<title>` 里的日期（实测最可靠：`机会池看板 · 2026-08-13` / `因子监控 · 20260814`）
      ② 显式标记 `数据截至` / `更新于` / `生成于`
      ③ 兜底：首个日期（保留但**标注来源不明确**）

    返回 `(date_str, source)`；取不到返回 `("", "")`。
    """
    import re as _re
    _h = html or ""
    # ① title
    _ti = _re.search(r"<title>([^<]{0,120})</title>", _h, _re.I)
    if _ti:
        _dates = _re.findall(r"(20\d{2})[-/年]?(\d{2})[-/月]?(\d{2})", _ti.group(1))
        if _dates:
            _y, _mo, _d = _dates[0]
            return ("%s-%s-%s" % (_y, _mo, _d)), "title"
    # ② 显式标记
    _mk = _re.search(r"(?:数据截至|更新于|生成于)\s*[:：]?\s*(20\d{2})[-/年]?(\d{2})[-/月]?(\d{2})", _h)
    if _mk:
        return ("%s-%s-%s" % (_mk.group(1), _mk.group(2), _mk.group(3))), "marker"
    # ③ 兜底
    _fb = _re.search(r"(20\d{2})-(\d{2})-(\d{2})", _h)
    if _fb:
        return _fb.group(0), "first-date(不可靠)"
    return "", ""


def _stale_days(date_str: str):
    """数据时点 → 距今天数（解析失败返回 None）。"""
    try:
        from datetime import datetime as _dt
        return (_dt.now() - _dt.strptime(date_str, '%Y-%m-%d')).days
    except Exception:
        return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()
    t0 = time.time()
    bad = []

    # 1) 页面
    #    ·★2026-10-07 R8：**冻结页不再算作功能页**。本安装不带 report/dashboard_*.py 生成器
    #    （见 dev_auto.py::_skip_missing 与 config/page_inventory.yaml），因此 deck/dashboard_*.html
    #    是**静态快照、永不自更新**；旧实现只测「200」⇒ 「页面 37/37」里混着一批 52 天前的快照。
    #    现按 config/page_inventory.yaml 分类：活页测可达性（计入 n_page_ok），
    #    冻结页**只测可达性但不计入功能页**，并且**报出数据停滞天数**（页内自称的日期）。
    try:
        from data.page_inventory import frozen_routes as _frozen_routes
        _FR = _frozen_routes()
    except Exception:
        _FR = {}
    pages = []
    frozen_report = []
    # ·★2026-10-07 R12：**路由集改由清单派生** —— 手写 `PAGES` 实测只覆盖 33 条，
    #   而清单有 42 条页面型路由（v2 的 /backtest /control /monitor /factory /panel /report
    #   /data /etf /subj_quant /pitchtrack 等**当时根本没被扫**）⇒ `活页 N/N` 的**分母写小了**。
    #   清单不可用时回退手写常量（并只按 200 判，保持旧行为）。
    _ROUTES = _routes_from_inventory()
    if not _ROUTES:
        _ROUTES = [(x, 200, "frozen" if x in _FR else "live") for x in PAGES] \
                   + [(x, 301, "redirect") for x in PAGES_301_OK]
    for p, _exp, _kind in _ROUTES:
        _fz = _FR.get(p)
        if not _fz and _kind == "frozen":
            _fz = {"status": _exp}          # 兜底：派生集说它是冻结但清单查不到
        # ★预期状态码由**清单**给出（派生元组已带上）：301 去重路由必须按 301 判，
        #   否则会被「非 200」误报（实测 /dashboard_research.html）。
        _follow = _exp not in (301, 302, 303, 307, 308)
        code = _http(p, follow=_follow)
        ok = code == _exp
        entry = {"path": p, "code": code, "ok": ok, "expect": _exp}
        if _fz:
            entry["frozen"] = True
            entry["replace"] = str(_fz.get("replace") or "")
            try:
                _html = _http_body(p)
            except Exception:
                _html = ""
            _dd, _src = _page_data_date(_html)
            # ★一律显式转 str/int：`_fz` 来自 YAML，YAML 的 `2026-08-13` 会解析成 `datetime.date`，
            #   而它不是 JSON 可序列化类型 ⇒ 整份健康报告写不出去（本轮踩过）。
            # ·★2026-10-07 R15：**优先级 + 不一致留痕**。
            #   实测（15 条冻结页逐条比对）：页内日期与清单 `data_from` **8 条不一致**，且
            #   内容日期**系统性地 ≥** 清单日期（例：research_lib 08-13 vs 清单 08-09；
            #   backtest 页内「生成 2026-08-14」vs 清单 08-10）⇒ **清单的 data_from 是 R8 注册时的
            #   旧值，页内日期才是快照自称的时点**。三条「不可靠兜底」更糟：`first-date` 会取到
            #   范围起点（`2011-2026`）之类，报出**错的数字**。
            #   ⇒ 规则：① title ② marker ③ **清单 data_from**（有据可查、可被断言）
            #      ④ 全无 ⇒ 标 `unknown` 并给 stale_days=None（**不编造数字**）。
            #   无论走哪条，只要与清单登记值不同就**留痕** `config_data_from` + `date_mismatch`，
            #   不静默取一个 nicer 的。
            _cfg_dd = str(_fz.get("data_from") or "")
            if _src in ("title", "marker"):
                entry["data_from"], entry["date_source"] = _dd, _src
            elif _src.startswith("first-date"):
                # 兜底值不可靠 ⇒ 改用清单登记值；清单也没有才用它（并保留「不可靠」字样）
                entry["data_from"] = _cfg_dd or _dd
                entry["date_source"] = "config" if _cfg_dd else _src
                if _cfg_dd:
                    entry["unreliable_extract"] = _dd
            else:
                entry["data_from"], entry["date_source"] = _cfg_dd, ("config" if _cfg_dd else "unknown")
            if _cfg_dd and entry["data_from"] != _cfg_dd:
                entry["config_data_from"] = _cfg_dd
                entry["date_mismatch"] = True
            # ★与上面规则 ④ 对齐：**没有日期就没有天数**（`data_from` 为空时 `_stale_days` 返回 None，
            #   这里显式化，避免出现「有 0 天/负数天」这种编造出来的读数）。
            if not entry.get("data_from"):
                entry["date_source"] = entry.get("date_source") or "unknown"
                entry["stale_days"] = None
            else:
                _sd = _stale_days(entry["data_from"])
                entry["stale_days"] = int(_sd) if isinstance(_sd, int) else None
            frozen_report.append(entry)
            if not ok:
                bad.append(f"冻结页 {p} → {code}（预期 {_exp}；历史快照应可访问）")
            pages.append(entry)
            continue
        pages.append(entry)
        if not ok:
            bad.append(f"页面 {p} → {code}（预期 {_exp}）")
    # ·★2026-10-07 R12：`PAGES_301_OK` 里的路由**已由清单派生集覆盖**（它们是
    #   `/dashboard_*` 的 301 去重路由）；这里只补一件事：**其中若同时登记为冻结页，
    #   要把冻结元数据补上**（否则它既不算活页也不算冻结 —— R8 埋的分类漏洞）。
    for _p301 in PAGES_301_OK:
        _hit = next((x for x in pages if x["path"] == _p301), None)
        _fz301 = _FR.get(_p301)
        if _hit is None:
            # 派生集没这条（清单缺登记）⇒ 按老办法补测，保持可见
            _c301 = _http(_p301, follow=False)
            _hit = {"path": _p301, "code": _c301, "ok": _c301 == 301, "expect": 301,
                    "design": "301 去重", "source": "PAGES_301_OK（清单未登记）"}
            pages.append(_hit)
            if _c301 != 301:
                bad.append(f"页面 {_p301} → {_c301}（预期 301）")
        if _fz301 and not _hit.get("frozen"):
            _hit.update({"frozen": True, "expect": 301,
                         "replace": str(_fz301.get("replace") or ""),
                         "data_from": str(_fz301.get("data_from") or ""),
                         "date_source": "config（301 去重路由）",
                         "stale_days": _stale_days(str(_fz301.get("data_from") or "")),
                         "source": "page_inventory.yaml（301 去重路由）"})
            frozen_report.append(_hit)
    # ★2026-10-07 R8：清单里的**每一条**冻结页都要被验证（不能只验 PAGES 里那些）——
    #   否则「清单登记了 16 条、实际只测 15 条」这种缺口不会被发现（本轮正是这样查出来的：
    #   `/dashboard_research.html` 是设计上的 301，不在 PAGES 里 ⇒ 从未被测）。
    #   ★判「测过没有」必须把 **PAGES_301_OK** 也算进来 —— 首版只看 `pages`，而
    #   `/dashboard_research.html` 走的是 301 去重那条路 ⇒ 被误判为「未测」，本轮修。
    # ·★2026-10-07 R12：原「清单与 pages 对账 + 补齐」块**已由派生集取代**（派生集本身
    #   就是清单），保留一条**自检**：派生集里的每条都应出现在 pages 里。
    _tested = {x["path"] for x in pages}
    _unprobed = [r for r, _e, _k in _ROUTES if r not in _tested]
    if _unprobed:
        bad.append("页面探测遗漏: " + ",".join(_unprobed[:5]))
    # 2) API
    # ★2026-08-13 #236：portal_dash 冷启动全量聚合 ~11s（30s 缓存过期时），健康扫描首连可能
    #   撞 15s 上限（code 0 但后端成功）→ 预热：先请求一次让它缓存（失败忽略，正式扫描兜底）
    try:
        _http("/api/live/portal_dash", timeout=45)
    except Exception:
        pass
    # ★2026-11-29 R719：探测预算按端点**实测耗时分级** + **非 200 一律重试一次**。
    #   旧实现只在「耗时 > 12s」时才重试 ⇒ 连接被瞬时重置（code=0）会**直接判红**：
    #   今日 20:56 就是这么红的（`API /api/live/moneyflow → 0`），而后端实测
    #   warm 0.56s / cold 5.1s 就能返回 200 —— 假红把整轮 update 拖成 rc=1。
    #   ⇒ ① moneyflow/portal_dash/ranks 这类重端点单次给足 45/45/40s（慢 ≠ 坏）；
    #     ② 任何非 200（含 code=0 连接失败、5xx）都重试一次，重试结果如实带 `retried` 标记。
    _SLOW = {"/api/live/moneyflow": 45, "/api/live/portal_dash": 45, "/api/live/ranks": 40}
    apis = []
    for a in APIS:
        _tmo = _SLOW.get(a, 15)
        t1 = time.time()
        code = _http(a, timeout=_tmo)
        _retried = False
        if code != 200:
            code = _http(a, timeout=max(_tmo, 40))
            _retried = True
        ok = code == 200
        _row = {"path": a, "code": code, "ok": ok, "secs": round(time.time() - t1, 2)}
        if _retried:
            _row["retried"] = True
        apis.append(_row)
        if not ok:
            bad.append(f"API {a} → {code}")

    # 3) 一致性
    consistency_ok = False
    try:
        import subprocess
        r = subprocess.run([PY, "-X", "utf8", str(BASE / "data" / "check_consistency.py")],
                           capture_output=True, text=True, timeout=240, encoding="utf-8", errors="replace")
        consistency_ok = r.returncode == 0
        if not consistency_ok:
            # ★2026-08-12 #138：已知数据残留放行（#123 原则——区分"系统故障" vs "数据残留"）
            #   is_st 覆盖率异常（08-11 Tushare 增量丢列）→ 消费端 load_st_codes 已回溯防御，
            #   check_consistency 详细输出诚实标注，health_scan 摘要层面不算维度失败（今晚 08-12 写入自动转绿）
            _out = r.stdout or ""
            _wl = [l for l in _out.splitlines() if "⚠️" in l and not l.startswith("===")]
            # ★2026-09-13：只将“真实不一致”计为失败；以下三类属“数据供应商 / 样本积累 / 已知数据缺口”：
            #   · 外部因子池未接入：强因子直通 / FRC 系数
            #   · 实盘样本积累中（无持仓/无批次到期）：实盘裁决体系 / 类型裁决 API / 决策链汇总行
            #   · is_st 回填受供应商（baostock 黑名单）阻断：消费端已回溯防御
            _KNOWN = ("is_st 覆盖率", "强因子直通", "FRC 系数",
                      "实盘裁决体系", "类型裁决 API", "决策链 13 环节",
                      # ★2026-10-05 补：`check_consistency.py` 第 13 项「分钟因子 rank 健康度」自己写明
                      #   「外包侧数据缺口（已留言），此处只做信息性告警，**不计 fail**，避免每晚假红」
                      #   —— 它只 print、不 `_row`，所以**不影响 check_consistency 的退出码**。
                      #   但本文件的 `_KNOWN` 白名单漏了它 ⇒ 该 ⚠️ 行被当成「真实不一致」
                      #   ⇒ 摘要判 consistency ❌ ⇒ 门户「系统健康」长期挂红字「健康扫描失败」。
                      #   实测：修前 `_wl_real` 只有这一条，consistency_ok 被它一条压成 False。
                      "分钟因子 rank")
            _wl_real = [l for l in _wl if not any(k in l for k in _KNOWN)]
            if not _wl_real:
                consistency_ok = True
                _note_consistency = f"仅供应商/样本类提示 {len(_wl)} 项：" + "; ".join(
                    l.split("⚠️")[-1][:34] for l in _wl[:3])
            else:
                bad.append("一致性校验未全绿: " + "; ".join(l.split("⚠️")[-1][:40] for l in _wl_real[:2]))
    except Exception as e:
        bad.append(f"一致性异常: {str(e)[:60]}")

    # 4) ★计划任务（调度层健康：防熔断/手动禁用后静默停摆）
    #    ★2026-09-13：任务名改读唯一真源 data/sched_tasks.py（原硬编码且与
    #    health_check 的 DSHQuant-* 前缀不一致）；并先判“调度器本身可不可访问”。
    #    ·★2026-10-07 R3：**状态解析也收敛到同一真源** —— 原来本文件自己写一套
    #    `find(名字)+400 字窗口` 解析（末块可能截断、名字可误命中别处、且与门户各算一套）⇒
    #    改为调用 `data/sched_tasks.probe_state()`（按 `TaskName:` 切块 + **只认 `Status:` 字段**）。
    #    理由：**同一条判据存在两份实现，迟早给出两个答案**；而「按块内 Disabled 字样判定」
    #    的假阳性（实测把 28/29 条 Ready 判成禁用）正是这类分歧的产物。
    sched_ok = True
    sched_disabled = []
    # ·★2026-10-07 R2（对应数据边界第 45 条）：**不是同一件事，不能打同一个标**。
    #   「已禁用」（已注册、可恢复）与「缺失」（注册表有、机器没装）需要不同的修复动作。
    sched_detail = []      # [{name, state: disabled|missing|ready}] 供 API/前端消费
    sched_counts = {"disabled": 0, "missing": 0, "ready": 0}
    try:
        from data.sched_tasks import probe_state as _probe_state
        _ps = _probe_state()
        if not _ps.get("available"):
            # ★2026-09-13：这是环境能力限制（schtasks 被拒绝），**不是系统故障**，
            #   不计入 all_ok，仅在输出里提示运行注册器。
            # ★2026-10-06：提示语与门户「系统健康」同源（config/params.yaml::health.sched_fix_hint）。
            try:
                import yaml as _yaml
                _hint = str((((_yaml.safe_load((BASE / "config" / "params.yaml").read_text(
                    encoding="utf-8")) or {}).get("health") or {}).get("sched_fix_hint") or "")).strip()
            except Exception:
                _hint = ""
            _sched_note = ("调度器不可用（schtasks 拒绝访问）→ " + (
                _hint or "请在管理员命令行运行 scripts/install_tasks.py --install"))
        else:
            sched_detail = list(_ps.get("detail") or [])
            for _n in _ps.get("disabled") or []:
                sched_disabled.append(_n + "(已禁用)")
            for _n in _ps.get("missing") or []:
                sched_disabled.append(_n + "(缺失)")
            sched_counts = {"disabled": len(_ps.get("disabled") or []),
                            "missing": len(_ps.get("missing") or []),
                            "ready": len(_ps.get("ready") or [])}
            if sched_disabled:
                sched_ok = False
                bad.append(f"计划任务: {','.join(sched_disabled)}")
    except Exception as e:
        sched_ok = False
        bad.append(f"计划任务检查异常: {str(e)[:50]}")

    # 3.4) ★2026-11-28 通达信 880003「平均股价」（「大盘」页 /market 的**全A 主口径**）。
    #   由终端 vipdoc/sh/lday/sh880003.day 解析入库；未接入/落后只提示（不计失败），但摘要必须说清。
    tdx_info = {"available": False}
    try:
        from data.build_avg_price import load_series as _load_series
        from data.build_avg_price import tdx_status as _tdx_status
        _td = _tdx_status() or {}
        tdx_info = {"available": bool(_td.get("available")), "code": _td.get("code"),
                    "name": _td.get("name"), "rows": _td.get("rows"),
                    "range_start": _td.get("range_start"), "range_end": _td.get("range_end"),
                    "source_file": _td.get("source_file"), "built_at": _td.get("built_at")}
        if tdx_info["available"]:
            _ls = _load_series()
            _local_end = _ls[-1]["d"] if _ls else None
            tdx_info["local_end"] = _local_end
            if _local_end and _td.get("range_end") and _td["range_end"] < _local_end:
                tdx_info["stale"] = True
                _tdx_note = (f"通达信 880003 止于 {_td['range_end']}，本地日线已到 {_local_end} → "
                             f"大盘页序列停在上一交易日；在通达信终端下载 880003 日线后 "
                             f"python data/ingest_tdx_avg_price.py 即补齐")
            else:
                _tdx_note = (f"通达信 880003：{_td.get('rows')} 个交易日 "
                             f"{_td.get('range_start')} ~ {_td.get('range_end')}")
        else:
            _tdx_note = ("通达信 880003 未接入 → 大盘页会显示「未接入」（不再回退本地自算）；"
                         "终端下载 880003 日线后 python data/ingest_tdx_avg_price.py")
    except Exception as e:  # noqa: BLE001
        _tdx_note = f"通达信 880003 状态检查异常: {str(e)[:60]}"

    # 3.5) ★2026-09-30 同花顺 830000「A股平均股价」通道（★2026-11-28 起仅作兼容，880003 优先）
    #   该指数属同花顺客户端内部统计指数，公开行情接口不提供 → 需客户端导出本地文件后 ingest。
    #   因此**未接入不计为故障**（只提示接入命令）；已接入但落后于本地口径时给出补齐提示。
    ths_info = {"available": False}
    try:
        from data.build_avg_price import load_series as _load_series
        from data.build_avg_price import ths_status as _ths_status
        _st = _ths_status() or {}
        ths_info = {"available": bool(_st.get("available")), "code": _st.get("code"),
                    "name": _st.get("name"), "rows": _st.get("rows"),
                    "range_start": _st.get("range_start"), "range_end": _st.get("range_end"),
                    "source_file": _st.get("source_file"), "built_at": _st.get("built_at")}
        if ths_info["available"]:
            _ls = _load_series()
            _local_end = _ls[-1]["d"] if _ls else None
            ths_info["local_end"] = _local_end
            if _local_end and _st.get("range_end") and _st["range_end"] < _local_end:
                ths_info["stale"] = True
                _ths_note = (f"830000 止于 {_st['range_end']}，本地口径已到 {_local_end} → "
                             f"该段大盘页回退本地口径；重新导出客户端文件后 ingest 即补齐")
        else:
            _ths_note = ("830000 未接入（仅兼容通道；大盘页全A 主口径已改为通达信 880003）；"
                         "如需启用：同花顺 PC 导出 830000 日线后 "
                         "python data/ingest_ths_avg_price.py --file <路径>")
    except Exception as e:  # noqa: BLE001
        _ths_note = f"830000 状态检查异常: {str(e)[:60]}"

    # 3.6) ★2026-10-01 行业真源（「大盘」页板块维度 + 「资金」页行业维度）
    #   缺省＝同花顺行业（881xxx 行业 90 + 884xxx 细分行业 230，scripts/build_ths_sector_pool.py
    #   从同花顺官方数据服务生成）；可用 config::avg_price.sector_source 切申万。
    #   池缺失 → 构建器自动回退另一族（两页不会空）；池过期只提示，不计失败。
    sector_info = {"available": False}
    try:
        from data.build_avg_price import load_sector_map as _load_sector_map
        _sm = _load_sector_map(include_bj=True) or {}
        sector_info = {"available": bool(_sm), "source": _sm.get("source"),
                       "label": _sm.get("label"), "pool_file": _sm.get("pool_file"),
                       "asof": _sm.get("asof"), "n_l1": _sm.get("n_l1"),
                       "n_l2": _sm.get("n_l2"), "n_members": _sm.get("n_members"),
                       "level_labels": _sm.get("level_labels")}
        if _sm:
            _pool = BASE / "data" / "cache" / str(_sm.get("pool_file") or "")
            if _pool.exists():
                _age_d = (time.time() - _pool.stat().st_mtime) / 86400.0
                sector_info["pool_age_days"] = round(_age_d, 1)
                if _age_d > 7:
                    sector_info["stale"] = True
                    _sec_note = (f"行业池 {_sm.get('pool_file')} 已 {_age_d:.1f} 天未更新 → "
                                 f"大盘/资金两页仍用旧成分；跑 "
                                 f"python scripts/build_ths_sector_pool.py --refresh")
        else:
            _sec_note = ("行业池缺失（大盘/资金两页的板块与行业维度会为空）→ "
                         "python scripts/build_ths_sector_pool.py")
    except Exception as e:  # noqa: BLE001
        _sec_note = f"行业真源检查异常: {str(e)[:60]}"

    # ·★2026-10-07 R8：把**冻结页**从「功能页」计数里摘出来 —— 否则「页面 37/37」会把
    #   一批静态快照算成健康。活页计数单独出，冻结页另报（含最久停滞天数）。
    _live_pages = [p for p in pages if not p.get("frozen")]
    n_page_ok = sum(1 for p in _live_pages if p["ok"])
    _frozen_pages = [p for p in pages if p.get("frozen")]
    _frozen_ok = sum(1 for p in _frozen_pages if p["ok"])
    # ★注意：**不要把这个局部变量叫 `_stale_days`** —— 那会与上面的**同名辅助函数**冲突，
    #   在 `main()` 内把函数名变成局部变量 ⇒ `_stale_days(...)` 调用抛 UnboundLocalError
    #   （本轮踩过：首版就叫这名字，健康扫描直接崩）。命名区分：函数=动词短语，累积量=`_stale_list`。
    _stale_list = [p.get("stale_days") for p in _frozen_pages if isinstance(p.get("stale_days"), int)]
    _worst_stale = max(_stale_list) if _stale_list else None
    n_api_ok = sum(1 for a in apis if a["ok"])
    result = {
        "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "elapsed_sec": round(time.time() - t0, 1),
        "pages": {"n": len(_live_pages), "ok": n_page_ok, "items": pages,
                  # ·★2026-10-07 R8：冻结页单列（**不计入功能页**），并给出最久停滞天数
                  "frozen_n": len(_frozen_pages), "frozen_ok": _frozen_ok,
                  "frozen_worst_stale_days": _worst_stale,
                  "frozen": [{"path": str(f["path"]), "replace": str(f.get("replace") or ""),
                              "data_from": str(f.get("data_from") or ""),
                              "date_source": str(f.get("date_source") or ""),
                              "config_data_from": str(f.get("config_data_from") or ""),
                              "date_mismatch": bool(f.get("date_mismatch")),
                              "stale_days": (int(f["stale_days"]) if isinstance(f.get("stale_days"), int) else None)}
                             for f in _frozen_pages]},
        "apis": {"n": len(apis), "ok": n_api_ok, "items": apis},
        "consistency": consistency_ok,
        "sched": {"ok": sched_ok, "disabled": sched_disabled, "detail": sched_detail, "counts": sched_counts},
        # ★2026-11-28 通达信 880003（大盘页全A 主口径）
        "tdx_avg_price": tdx_info,
        # ★2026-09-30 同花顺 830000（兼容通道）状态：未接入/落后只提示，不计失败
        "ths_avg_price": ths_info,
        # ★2026-10-01 行业真源（大盘/资金两页）：同花顺行业 881/884 或申万；缺失/过期只提示
        "sector_source": sector_info,
        "all_ok": not bad,
        "bad": bad,
    }
    out = BASE / "report" / f"health_scan_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    try:
        (BASE / "report" / "health_scan_latest.json").write_text(
            json.dumps(result, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass
    # ★R669：这一段原来有两处**结构性 bug**（都会让 `--quiet` 路径崩 / 让摘要静默消失）：
    #   ① `_fz_txt` 只在 `if not args.quiet:` 里赋值，却在这里无条件 `+=` ⇒
    #      `health_scan.py --quiet` 必抛 `UnboundLocalError`（实测 rc=1、stdout 空）——
    #      ★而 `--quiet` 正是 `dev_auto` 每 4 小时调用的那个参数 ⇒ 自动健康扫描**从未成功过**
    #      （dev_auto 日志一直写「健康扫描: 无输出」，看起来像"没有输出"，其实是**崩了**）。
    #   ② 整个摘要 `print` 块被缩进到了 `if _mis_n:` 里面 ⇒ 当「页内时点≠登记值」为 0 时
    #      **一行都不打**（静默成功），而当它 >0 时才打——输出取决于数据状态，不是设计。
    #   现在：`_fz_txt` 无条件算好；摘要只在 `not quiet` 时打印，且**恒定打印**。
    _fz_txt = (" · 冻结页 %d 项（最久停滞 %s 天）" % (len(_frozen_pages), _worst_stale)) if _frozen_pages else ""
    # ·★2026-10-07 R23：把「页内时点 ≠ 登记基线」的条数**显式打到摘要**（原来只藏在 JSON payload 里）。
    #   裁定：`data_from` 是**登记基线**、页内自述时点**优先**；不一致**不改登记值**（改了会让这条断言
    #   永远为 0 ＝自己断言自己），而是**披露**。摘要里给数，读者才知道「有几条页比登记的新」。
    _mis_n = sum(1 for _x in _frozen_pages if _x.get("date_mismatch"))
    if _mis_n:
        _fz_txt += "（%d 条页内时点新于登记值）" % _mis_n
    if not args.quiet:
        print(f"健康扫描: 活页 {n_page_ok}/{len(_live_pages)}{_fz_txt} · API {n_api_ok}/{len(apis)} · 一致性 {'✅' if consistency_ok else '❌'} · 计划任务 {'✅' if sched_ok else '❌'} · {result['elapsed_sec']}s")
        if locals().get("_sched_note"):
            print(f"  ℹ️ {_sched_note}")
        if locals().get("_ths_note"):
            print(f"  ℹ️ {_ths_note}")
        if locals().get("_tdx_note"):
            print(f"  ℹ️ {_tdx_note}")
        if locals().get("_sec_note"):
            print(f"  ℹ️ {_sec_note}")
        if sector_info.get("available"):
            print(f"  ℹ️ 行业真源：{sector_info.get('label')}（{sector_info.get('pool_file')}）"
                  f"｜{sector_info.get('n_l1')} + {sector_info.get('n_l2')} 个行业"
                  f"｜成分 {sector_info.get('n_members')} 只｜asof {sector_info.get('asof') or '—'}")
        if ths_info.get("available"):
            print(f"  ℹ️ 同花顺 830000：{ths_info.get('rows')} 个交易日 "
                  f"{ths_info.get('range_start')} ~ {ths_info.get('range_end')}"
                  f"（源 {ths_info.get('source_file') or '—'}）")
        if bad:
            print("失败项:")
            for b in bad[:10]:
                print(f"  ⚠️ {b}")
        print(f"结果: {'✅ 全绿' if result['all_ok'] else '❌ 有失败'} → {out.name}")
    return 0 if result["all_ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
