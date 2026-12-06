# -*- coding: utf-8 -*-
r"""UI 页面字段校验工具（★2026-08-12 UI 整改 #146 沉淀；★2026-10-06 F-12 扩展）
用法: python deck/check_ui_fields.py [页面名 …]
作用: 校验各页面 JS 消费的 API 字段 vs API 实际返回——防"前端用 d.xxx 但 API 无此字段"类显示 bug
原理: 按变量名绑定（const X = await j('/api/...')）分组校验，避免误报（d vs cd2 vs r 不同作用域）

★2026-10-06 F-12（自检报告 docs/自检_控制页_20261006.md）：
  原实现 PAGES 不含 `control`，且只认 `const X = await j('…')` / `await fetch('…')`
  两写法 ⇒ 对控制页（`LW.api.get('…')` / 页面内包装 `hzGet('…')`）**零覆盖**，
  它报的"13 页全 ✅"不能代表控制页。本次扩展：
   1) 页面定位同时支持 `deck/<pg>*.html` 与 `ui_v2/pages/<pg>.html`（V8 路由切换后的新页）；
   2) 取数写法新增 `LW.api.get('…')`、`hzGet('…')`、`hzFetch('…')`；
   3) 调用点不写 `const X =` 时，按**该 URL 自己的回调体**（`.then(function (d){…})`
      到下一个回调/取数调用之间）取字段名 ⇒ 不再需要变量名对齐。
  判据**不放宽**：仍是"该 URL 的真实响应里有没有这个字段"的硬判断。
  去噪（不算通过、如实单列）：查询串含运行时变量（`?sessionId=' + x`）的 URL 离线无法
  构造，标注 `未实测`；`d.error/hint/note` 等 UI 兜底键照旧豁免（原清单不变）。

★2026-10-06 F-18（工具层，本路修复；不改判据，只把"提取不到"变成"真的提取到"）：
  1) **动态查询串判据修正**：旧 `_dynamic_query` 拿**字面量截断后**的 URL 找 `'`/`+`
     ⇒ 对 `hzGet('/api/x?a=' + v)` 恒为假，`_ENRICH`（sessionId/persona 补真实取值）
     **从未生效**；控制页 `?sessionId=`（服务端对空 sessionId 会回退成"当前会话"）
     反被当静态 URL 实测 = 测了个错的端点。改为按**调用表达式的拼接骨架**判定。
  2) **回调归属**：`.then(function (p){…})` 只有**紧跟本调用**（中间仅允许 `.catch/.finally`
     链）时才算本调用的回调；否则不借它的形参（原实现会把外层 `Promise.all(...).then`
     的 `rs`/`arr` 误当成本调用的回调参数）。
  3) **消费方下标映射**：`var P = …<本调用>…` 后 `Promise.all([…, P, …]).then(function (arr){
     var X = arr[i]; …})` ⇒ 把 `arr[i]`/`X` 的字段访问归回本调用（控制页活动流即此形）。
  4) **嵌套实参**：`_helper_refs` 原用 `\b(\w+)\s*\(([^;]{0,200}?)\)`，外层调用会吞掉参数区
     ⇒ `insertAdjacentHTML('beforeend', renderRotation(rc))` 里的 `rc` 永远抓不到。改为
     逐调用点括号配平取实参。

★2026-10-06 F-19（本路修复）：**12/14 页"空覆盖"的 5 个不同环节**（判据一条没放宽，
  只把"提取不到"变成"真的提取到"）：
  ① **覆盖计数漏旧路径**（不是解析漏）：`nfield` 只统计新路径的 `fields/also/c_*` 键，
     旧 `const X = await fetch(u)` 的真覆盖被计成 0 ⇒ 披露行**说谎**。实证：把
     `system_overview` 的 `tm.score` 改错，检查器**能**报 `/api/timing` 异常，但同一页仍被
     标"0 个字段绑定 —— 不代表已校验"。⇒ 改为"按真的取到字段并用响应核对过"计，并把来源
     拆成 **本页自身取数 / 共享脚本**（披露行给出两类页数，防空覆盖被当成通过）。
  ② **只读 HTML、不读它加载的 `<script src>`**：`opp/watch/holdings/tech/actions/factors`
     六页的 HTML 里**一个取数都没有**——全部委托 `deck/live_patch.js`
     （`<script src="/live_patch.js" data-page="X">`）。⇒ `_external_script_bindings` +
     `_specialize_shared_js`（按 `data-page` 静态特化；依据见该函数 docstring）。
  ③ **`.json()` 落点没跟**：`const r = await fetch(u); const d = await r.json();` 与
     `fetch(u).then(r=>r.json()).then(function (d) {…})` ⇒ 旧实现把 `r`（只调 `.json()`）当字段
     窗口，`json` 又在豁免清单里 ⇒ 整条绑定 **0 字段、静默空跑**（`pitchtrack`/`dashboard_live`
     等 7 页正是此形）。⇒ `_json_landing` / `_await_json_alias`。
  ④ **数组解构**：`const [a, b] = await Promise.all([fetch(u1)…, fetch(u2)…]);` 后面没有 `.then(`
     ⇒ 旧 `_promise_all_blocks` 不认 ⇒ `_promise_all_destructured` 按位映射。
  ⑤ **副作用**（本轮最该先修的一条）：旧实现对**每一条**提取到的 URL 无条件 GET；而页面里
     写成 POST 的 `/api/manual_update` 在 `deck_server.do_GET` 里**也挂着**（直调
     `manual_update.start()`）⇒ 在"更新空闲"的机器上跑一次检查器 = 触发一次 5~30 分钟全域更新。
     ⇒ `_is_write_call`：`method:'POST'` 或显式名单内的端点**只读拒绝调用**，单独成一行如实披露
     （不计入"未实测"，免得把"我们主动不测"混进"解析不出来"）。

★2026-10-06 F-20（本路）：**体检对象换成线上真正在用的 v2 页**（`ui_v2/pages/*.html`），
  并修掉"体检的其实是另一份文件"这一类**假通过/假异常**：
  1) **PAGES 只收"线上真的能打开的页"**：v2 页 18 个（`deck_server._v2_page` 原样下发
     `ui_v2/pages/<name>.html`）+ **仍在服务**的旧 `deck/dashboard_*.html` 11 个；
     `/dashboard_holdings.html` 已在 `deck_server.py:1541` **301 → /holdings** ⇒ 移出 PAGES
     并登记 `SUPERSEDED`（旧实现的 ✅ 描述的是**一段打不开的旧代码路径**）。
     每页输出一行**映射披露**：`页名 → 实读文件 → URL`，让人一眼看出体检的是线上哪一页。
  2) **`_page_files` 确定性选择**：旧实现 `max(fs, key=mtime)` 在本机 **12 个旧页的候选副本
     mtime 完全并列**（同一毫秒）⇒ 返回"glob 枚举里第一个"，选谁由文件系统枚举顺序决定
     （上一轮已如实登记，实现者的变异脚本第一版就撞过）。现在：v2 页直接取下发文件；
     旧页**先按 URL 下发字节的 sha256 精确匹配**（读到的就是线上那份），取不到再退化为
     **确定性排序**（mtime 降序；并列取文件名升序首个 —— 与 NTFS 目录枚举序一致，
     实测 12/12 与下发字节相同），并在披露行写明依据。页面 URL 的 GET 是**只读静态读**，
     且**不跟随 301**（要的就是"这个 URL 现在到底给不给这一页"）。
  3) **`fetch(...).then(function (r) { … r.json() … })` 的形参是 Response 不是响应体**：
     旧 `_json_landing` 只认"纯直通体"`return r.json();`；带一行守卫
     （`if (!r.ok) throw …; return r.json();`）就不认 ⇒ 绑定落到 `r`，`r.status`（**HTTP
     状态码**）被当响应字段 ⇒ 假异常"用 d.status 但 API 无此字段"（etf / pitchtrack 各 1 条）。
  4) **查询串整体由运行时拼接**（`'/api/x?' + q.join('&')`）：旧实现把 `\x00` 占位符原样拼进
     URL 去 GET ⇒ 报"API 错误 URL can't contain control characters"——把"没测"说成"接口坏了"
     （monitor / factors / backtest 各 1 条）。改为如实记**未实测**（判据不放宽：仍不算通过）。
  5) **同一参数名在不同端点口径不同**：`_ENRICH` 支持 `(路径, 参数名)` 覆盖——
     `/api/live/etf_nt?code=` 要的是 **ETF 代码**，而通用 `code` 规格给的是机会池的**个股代码**
     ⇒ 接口回 `{ok:false,error,hint}`，`info/stats` 被判"API 无此字段"（假异常）。改用
     同端点 `view=overview` 的 `rows[0].code`（真实 ETF 代码）；`range` 用响应自报的
     `lookback_days`；`/api/panel/rules?investor_id=` 用 `/api/panel/investors` 的首个 id。
  6) **`.then(render)`（裸函数引用）**：`panel.html:246` 的 `/api/panel/investors` 因此整条记
     "未提取到字段访问"（字段全在 `function render(d)` 里）⇒ 按定义体取字段（与 `_helper_refs`
     同一判据：该形参接的就是本响应）。
  7) **条件字段补登**：`mode` / `inrepo` 只在 `/api/live/factor_ranking` **空榜退化分支**
     （`deck/live_api.py:3517-3518`）才下发 ⇒ 归入既有的"条件字段"档，不算字段不匹配
     （factors 页 `d.mode === 'inrepo'` 是合法读法）。
"""
import urllib.request, urllib.error, json, re, glob, os, sys, hashlib

# ★2026-09-25 编码兜底（同类问题：编码直接终止整轮检查）：本机控制台默认 GBK，
#   下面 print 的 ✅/⚠️ 会 UnicodeEncodeError 直接崩掉整个检查 → 显式切到 UTF-8。
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# ---------- ★F-20：体检对象 = **线上真正在用的页** ----------
# `PAGE_ROUTES` 照抄 `deck_server.do_GET` 的路由（v2 页 = `_v2_page` 分支：把
# `ui_v2/pages/<name>.html` 的字节**原样下发**；旧页 = `_latest_page(...)` 分支）。
#   kind = "v2"     ⇒ 实读文件必须是 `ui_v2/pages/<页名>.html`（URL 下发什么就读什么）；
#   kind = "legacy" ⇒ 实读文件从 `deck/<页名>_*.html` + `deck/<页名>.html` 里选（见 `_page_files`）。
# ·★2026-10-07 R9：**冻结页清单走唯一真源** config/page_inventory.yaml（不再各写一份）。
#   为什么：R8 已把「哪些旧页是冻结快照 + 替代页在哪」落成配置；本文件此前自带一份
#   「旧 deck 页（★仍在服务，未 301）」清单，措辞容易被读成「这些页是活的」。
#   ⇒ 统一从清单取，标签如实写「冻结快照（数据停在 …，不自更新）」。
import sys as _sys
import os as _os
_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
if _ROOT not in _sys.path:
    _sys.path.insert(0, _ROOT)
try:
    from data.page_inventory import frozen_routes as _frozen_routes
    FROZEN = _frozen_routes()
except Exception:
    FROZEN = {}


PAGE_ROUTES = {
    # ---- v2 页（18 个；二级菜单 `config/ui_menu.yaml` 里 16 个 + etf/subj_quant 直链可达）----
    "portal":     ("/",                     ["/v2/pages/portal.html"],  "v2"),
    "market":     ("/market",               ["/market.html"],           "v2"),
    "moneyflow":  ("/moneyflow",            ["/moneyflow.html"],        "v2"),
    "control":    ("/control",              ["/control.html"],          "v2"),
    "pitch":      ("/pitch",                ["/pitch.html"],            "v2"),
    "holdings":   ("/holdings",             ["/holdings_dash.html"],    "v2"),
    "execution":  ("/execution",            ["/execution.html"],        "v2"),
    "monitor":    ("/monitor",              ["/monitor.html"],          "v2"),
    "factors":    ("/factors",              ["/factors_dash.html"],     "v2"),
    "factory":    ("/factory",              ["/factory.html"],          "v2"),
    "backtest":   ("/backtest",             ["/backtest.html"],         "v2"),
    "pitchtrack": ("/pitchtrack",           ["/pitchtrack.html"],       "v2"),
    "panel":      ("/panel",                ["/panel.html"],            "v2"),
    "report":     ("/report",               ["/report.html"],           "v2"),
    "data":       ("/data",                 ["/data.html"],             "v2"),
    "help":       ("/help",                 ["/help_dash.html"],        "v2"),
    "etf":        ("/etf",                  ["/etf.html"],              "v2"),
    "subj_quant": ("/subj_quant",           ["/subj_quant.html"],       "v2"),
    # ---- 旧 deck 页（★**冻结快照**：URL 仍 200 可达，但**本安装不带生成器 ⇒ 数据不自更新**；
    #      二级菜单已无入口 = 仅直链/书签可达。冻结时点与替代页见 config/page_inventory.yaml）----
    "dashboard_opp":          ("/dashboard_opp.html",          [], "legacy"),
    "dashboard_watch":        ("/dashboard_watch.html",        [], "legacy"),
    "dashboard_techpitch":    ("/dashboard_techpitch.html",    [], "legacy"),
    "dashboard_actions":      ("/dashboard_actions.html",      [], "legacy"),
    "dashboard_backtest":     ("/dashboard_backtest.html",     [], "legacy"),
    "dashboard_pitchtrack":   ("/dashboard_pitchtrack.html",   [], "legacy"),
    "dashboard_live":         ("/dashboard_live.html",         [], "legacy"),
    "dashboard_factors":      ("/dashboard_factors.html",      [], "legacy"),
    "dashboard_dynamic":      ("/dashboard_dynamic.html",      [], "legacy"),
    "dashboard_research_lib": ("/dashboard_research_lib.html", [], "legacy"),
    "system_overview":        ("/system_overview.html",        [], "legacy"),
}

# ★F-20：**已被 v2 页取代**的旧页（URL 已 301）⇒ 移出 PAGES，但如实披露（不静默丢页）。
SUPERSEDED = {
    "dashboard_holdings": "/dashboard_holdings.html → **301** /holdings"
                          "（deck_server.py:1541；内容 = v2 页 `holdings`）",
    "dashboard.html":     "/dashboard.html → 301 /dashboard_live.html（旧静态看板）",
    "dashboard_pool.html":     "/dashboard_pool.html → 301 /dashboard_watch.html",
    "dashboard_monitor.html":  "/dashboard_monitor.html → 301 /dashboard_live.html",
    "dashboard_research.html": "/dashboard_research.html → 301 /dashboard_backtest.html",
}

# 体检页清单（v2 18 + 旧页 11 = 29 页）；命令行传参可临时只跑若干页。
# ★F-20：旧清单里的 `dashboard_holdings` **已移到 `SUPERSEDED`**（它的 ✅ 曾经描述一个 301 页）。
PAGES = [pg for pg, _v in PAGE_ROUTES.items()]

# 非 API 字段：前端自己加的（错误分支补的 error/hint、UI 内部标记、条件/降级路径字段）——
# 不在响应里出现也不算字段不匹配（沿用原清单，避免历史页面判据漂移）。
# ★F-19 ⑨：原清单把三类东西混在一个集合里 ⇒ 会**误伤真字段**。实测例子：
#   `ui_v2/pages/pitch.html:709` 读 `/api/live/tech` 的 `d.entries`（科技池条目数组），
#   而 `entries` 为了豁免 `Object.entries(...)` 这类内置调用被**整名**豁免 ⇒ 该端点所有字段
#   一起被豁免 ⇒ 覆盖凭空归零、退化成"未实测"。现拆三层：
#   ① JS 内置**方法名**：只在"后面紧跟 `(`"（确实是调用）时才豁免；
#   ② JS/浏览器**属性名**：恒豁免；
#   ③ **条件字段**（响应里时有时无、页面一律有回退）：算"字段覆盖"（是真字段），
#      但不参与"缺字段 ⇒ 异常/兜底"判定（判据不变，避免上游产物状态漂移出假异常）。
_JS_METHOD_JUNK = {"then", "catch", "json", "map", "filter", "push", "toFixed", "slice",
                   "forEach", "indexOf", "join", "split", "replace", "toUpperCase",
                   "toLowerCase", "trim", "substring", "substr", "concat", "sort", "reverse",
                   "keys", "values", "entries", "assign", "stringify", "parse", "isArray",
                   "includes", "find", "some", "every", "reduce", "pop", "shift", "unshift",
                   "splice", "charAt", "startsWith", "endsWith", "getTime", "toISOString"}
_JS_PROP_JUNK = {"length", "innerHTML", "style"}
_UI_CONDITIONAL_FIELDS = {
    "error", "hint", "note", "available", "stale", "age", "ok", "ts",
    # `_pending_fields`（deck/live_api.py:443）只在**上游产物缺失时**才下发
    # missing_fields/missing_detail/pending/pending_note ⇒ 响应里时有时无，
    # 且页面一律按 `|| []` / `|| {}` 兜底读取（pitch.html 注释有据）。
    "missing_fields", "missing_detail", "pending", "pending_note",
    # ★F-19 ⑧：另外两处**条件字段**，都在后端源码里找到了出处：
    #   · `err`：`deck/live_api.py:3341` `/api/live/factor_perf` 的**失败分支**返回
    #     `{"ok": False, "err": "因子归因库未建成", "hint": …}`，成功响应没有它
    #     ⇒ `deck/factor_perf.js:17` 的 `if (!d.ok) { … esc(d.err) … }` 是合法读法；
    #   · `ambiguous`/`candidates`：`deck/deck_server.py:1830` `/api/stock_check` 只在
    #     **查询歧义**时返回 `{"ok": False, "ambiguous": True, "candidates": […]}`，
    #     正常命中没有它 ⇒ `ui_v2/components/search.js:106` 的歧义选择器是合法读法。
    "err", "ambiguous", "candidates",
    # ★F-20：`mode`/`inrepo`——`deck/live_api.py:3507-3518` 的**空榜退化分支**才下发
    #   （`if not out.get("ranking"): … out["mode"]="inrepo"; out["inrepo"]=…`）：ICIR/因子档案
    #   有数据时正常响应里没有这两个键。`ui_v2/pages/factors.html:571` 的
    #   `if (d.mode === 'inrepo') { …内部因子池清单… }` 正是这个状态的读法 ⇒ 条件字段。
    "mode", "inrepo",
}
UI_ONLY_FIELDS = _JS_METHOD_JUNK | _JS_PROP_JUNK | _UI_CONDITIONAL_FIELDS

# 取数包装函数（`j` 为历史别名；hzGet/hzFetch 是控制页自带的包装）。
# ★`j` 必须带严格左边界：否则 "…investors')" 里的结尾 j 会被当成 `j('…')` 调用（误报一个绑定）。
_GET_WRAPPERS = r"(?:hzGet|hzFetch|apiGet|jsonGet|LW\.api\.get|HD\.api\.get|(?<![\w$.'\"`])j)"

# ★2026-10-06 F-12 ②（本路修复）：`Promise.all([...]).then(function (res) {…})` 的取数写法。
#   数组元素按**顶层逗号**切分 ⇒ 元素序号就是回调体里 `res[i]` 的下标；回调体内
#   `res[i].field` 与 `var X = res[i]` 派生的 `X.field` 都映射回第 i 个 URL，产出绑定。
_CALL_URL_RE = r"(?:fetch|" + _GET_WRAPPERS + r")\('(/api/[^']*)'"
# ★F-19：取数**调用点**正则也要含裸 `fetch(`（旧实现只认 `= await <wrapper>(` 与 hzGet 系）
#   ——`fetch(u).then(function (d) {…})` 语句形（nav_common/factor_perf/chain_status/live_patch
#   全是此形）在旧实现里**根本不是调用点**，这是 ② 之外的第二层漏检。
# ★F-20：加捕获组 ①（被调用的函数名）——裸 `fetch` 的返回**必是 Response**，字段窗口要往后
#   跳一段（见 `_json_landing` 的 `response_only`）；包装函数则按原判据。
_CALL_SITE_RE = r"(fetch|" + _GET_WRAPPERS + r")\('(/api/[^']*)'"

# 写语义端点：检查器是**只读**工具，绝不对它们发 GET。两条依据——
#   (a) 调用表达式里写了 `method: 'POST'`（语法可判，如 dashboard_live 的 /api/manual_update）；
#   (b) 服务端 **do_GET 也带副作用**的少量端点（`/api/manual_update` 的 GET 直调 start()）。
#   ★F-20 (c)：新增 `/api/export_data`——`deck_server.py:1818-1836` 的 GET 里
#     `subprocess.run([python, report/export_center.py], timeout=180)` 并**写盘**
#     `output/data_export_*.xlsx` / `output/data_poster_*.html`。实证：跑一次
#     `deck/check_ui_fields.py report` 后两个导出文件被**新建**（mtime 11:45:03.866 →
#     11:45:08.440）。页面 `ui_v2/pages/report.html:48-51` 写成 `LW.api.get(...)`（点按钮触发），
#     语法上判不出 POST ⇒ 必须按 URL 名单拒绝（只读检查器不许生成导出物）。
_WRITE_CALL_RE = re.compile(r"method\s*:\s*['\"]POST['\"]", re.I)
_WRITE_URLS = {"/api/manual_update", "/api/portfolio/sell", "/api/harness/refresh",
               "/api/export_data", "/api/task_trigger"}   # ★R360：任务页「触发」是写端点，只读检查器不得 GET


def _is_write_call(call_text, url):
    """该取数调用是否**写语义**（⇒ 只读检查器不许 GET，只能如实披露"没测"）。"""
    return bool(_WRITE_CALL_RE.search(call_text or "")) or (url or "") in _WRITE_URLS


def _blank_spans(text, spans):
    """按区间置空格（其余偏移不变）——函数/分支裁剪用。"""
    for (s, e) in sorted(spans, reverse=True):
        text = text[:s] + " " * max(0, e - s) + text[e:]
    return text


def _strip_html_comments(text):
    """把 `<!-- … -->` **置空格**（保长度）。

    ★F-19 ⑦：注释里常写"示例取数"（本仓 `ui_v2/core/api.js:5-6` 的用法示例就是
      `LW.api.get('/api/live/factors').then(…)`）。不剥掉就会被当成真调用 ⇒ 凭空多一条
      "未实测"（本轮实测：pitch/control 两页各多一条 `/api/live/factors` 未实测）。
    """
    return re.sub(r"<!--.*?-->", lambda m: " " * len(m.group(0)), text, flags=re.S)


def _strip_js_comments(js):
    """把 JS 的 `//…` 与 `/*…*/` **置空格**（保长度；字符串/模板串里的 `//` 不动）。"""
    out, i, n, quote = list(js), 0, len(js), None
    while i < n:
        ch = js[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in "'\"`":
            quote = ch
            i += 1
            continue
        if ch == "/" and i + 1 < n and js[i + 1] == "/":
            while i < n and js[i] != "\n":
                out[i] = " "
                i += 1
            continue
        if ch == "/" and i + 1 < n and js[i + 1] == "*":
            out[i] = out[i + 1] = " "
            i += 2
            while i < n and not (js[i] == "*" and i + 1 < n and js[i + 1] == "/"):
                out[i] = " "
                i += 1
            if i < n:
                out[i] = out[i + 1] = " "
                i += 2
            continue
        i += 1
    return "".join(out)


def _chain_segments(text, i):
    """从 `i` 起逐段解析 `.name(args)` → [(name, arg_text, seg_end)]（遇非链式即停）。"""
    out = []
    while True:
        m = re.match(r"\s*\.\s*([A-Za-z_$][\w$]*)\s*\(", text[i:])
        if not m:
            break
        op = i + m.end() - 1
        cl = _match_pair(text, op)
        if cl is None:
            break
        out.append((m.group(1), text[op + 1:cl], cl + 1))
        i = cl + 1
    return out


def _cb_of(arg):
    """回调实参 → (形参名, 体文本)；识别不了 → None。"""
    a = (arg or "").strip()
    m = re.match(r"function\s*\(\s*(\w*)\s*\)\s*\{", a)
    if m:
        b = a.index("{", m.end() - 1)
        e = _match_pair(a, b)
        return m.group(1), (a[b + 1:e] if e is not None else a[b + 1:])
    m = re.match(r"\(?\s*(\w+)\s*\)?\s*=>\s*\{", a)
    if m:
        b = a.index("{", m.end() - 1)
        e = _match_pair(a, b)
        return m.group(1), (a[b + 1:e] if e is not None else a[b + 1:])
    m = re.match(r"\(?\s*(\w+)\s*\)?\s*=>", a)
    if m:
        return m.group(1), a[m.end():]
    return None


def _json_landing(text, i, response_only=False):
    """★F-19 ③：`fetch(u).then(r=>r.json()).then(d=>{…})` 的**真字段窗口**。

    第一段回调只做 `return r.json()`（形参不承载字段）⇒ 响应对象落在**后面第一个真读字段**
    的回调形参上。返回 (形参, 体文本)；不是这种直通链 → None（交回原逻辑）。

    ★F-20：`response_only=True`（调用方是**裸 `fetch(`**，返回值必是 Response）时，判据从
      "体里**只有** `return r.json()`"放宽到"体里**调用了** `r.json()`"——因为带一行守卫的
      常见写法（`ui_v2/pages/etf.html:115`、`pitchtrack.html:197`）：
          fetch(u, {cache:'no-store'}).then(function (r) {
            if (!r.ok) throw new Error('HTTP ' + r.status);
            return r.json();
          }).then(function (d) { … d.strategy … });
      旧判据不认 ⇒ 绑定落到 `r`（Response）⇒ `r.status`（**HTTP 状态码**）被当响应字段，
      报出假异常"用 d.status 但 API 无此字段"。
      ⚠️ 只在 `fetch` 上启用：包装函数（`hzGet`/`LW.api.get`…）返回的本就是 JSON，
      不能假定它还有 `.json()` 方法。判据没有放宽——只是把"形参属于 Response"识别出来。
    """
    for name, arg, _e in _chain_segments(text, i):
        if name in ("catch", "finally"):
            continue
        cb = _cb_of(arg)
        if not cb:
            continue
        param, body = cb
        if not param:
            return None
        if re.fullmatch(r"\s*(?:return\s+)?[\w$.\[\]]*\b%s\.json\(\)\s*;?\s*" % re.escape(param), body):
            continue                      # 本段只是"解 JSON" ⇒ 往后走
        if response_only and re.search(r"\b" + re.escape(param) + r"\s*\.\s*json\(\s*\)", body):
            continue                      # ★F-20：解 JSON + 前置守卫 ⇒ 同样是 Response ⇒ 往后走
        return param, body
    return None


def _enclosing_fn_body(text, pos):
    """含 `pos` 的最内层 `(async) function …(…){…}` 体区间 (start, end)；找不到 → (0, len)。"""
    best = None
    for m in re.finditer(r"function\s*[\w$]*\s*\([^)]*\)\s*\{", text[:pos]):
        b = m.end() - 1
        e = _match_pair(text, b)
        if e is not None and e >= pos:
            best = (b + 1, e)
    return best if best else (0, len(text))


def _alias_window(text, anchor, name, start):
    """别名 `name` 的字段窗口 = 从 `start` 到所属函数体末尾，并在**下一个取数调用**与
    **同名重新声明**处保守截断。

    ★宁可少查（如实记未实测），也不把**别的端点**的字段记到这条 URL 上——那会造假异常，
      比漏查更糟。窗口取"同一个函数"而不是"整页"，正是为了不让同名 `d` 跨端点串味。
    """
    _s, e = _enclosing_fn_body(text, anchor)
    seg = text[start:e]
    cut = len(seg)
    for pat in (r"fetch\(", r"(?:var|let|const)\s+" + re.escape(name) + r"\s*="):
        mm = re.search(pat, seg)
        if mm:
            cut = min(cut, mm.start())
    return seg[:cut]


def _await_json_alias(text, var, call_end):
    """★F-19 ③（await 形）：`const r = await fetch(u);` + `const d = await r.json();` → (d, 窗口)。"""
    m = re.search(r"(?:var|let|const)\s+([A-Za-z_$][\w$]*)\s*=\s*await\s+"
                  + re.escape(var) + r"\.json\(\)", text[call_end:call_end + 500])
    if not m:
        return None
    pos = call_end + m.end()
    return m.group(1), _alias_window(text, pos, m.group(1), pos)


def _promise_all_destructured(html):
    """★F-19 ④：`const [a, b] = await Promise.all([fetch(u1)…, fetch(u2)…]);` 按位映射。

    浏览器语义：`await` 后**按位**赋值给解构表 ⇒ 第 i 个名字就是第 i 个取数的响应对象；
    字段窗口 = 该语句所在函数体（保守截断见 `_alias_window`）。
    """
    out = []
    for m in re.finditer(r"(?:var|let|const)\s*\[\s*([^\]]*?)\s*\]\s*=\s*await\s+Promise\.all\(\s*\[", html):
        names = [x.strip() for x in m.group(1).split(",")]
        o = html.index("[", m.end() - 1)
        c = _match_pair(html, o)
        if c is None:
            continue
        for i, (t, _s, _e) in enumerate(_split_top_commas_spans(html[o + 1:c])):
            if i >= len(names) or not re.fullmatch(r"[A-Za-z_$][\w$]*", names[i]):
                continue
            mu = re.search(_CALL_URL_RE, t)
            if not mu or not re.match(r"^/api/[A-Za-z0-9_]", mu.group(1)):
                continue
            nm = names[i]
            # 窗口必须从**整条 `Promise.all(...)` 语句之后**起算：从数组内部起算的话，
            # 保守截断会立刻撞上数组元素里的 `fetch(` ⇒ 窗口退化成空串（本路自测踩到）。
            se = c + 1
            me2 = re.match(r"\s*\)\s*;?", html[se:])
            if me2:
                se += me2.end()
            out.append({"var": nm, "api": mu.group(1), "kind": "new", "skel": None,
                        "also": {nm: nm}, "src": "page", "htext": html, "ctext": t,
                        "span": (o + 1 + _s, o + 1 + _e),
                        "body": _alias_window(html, se, nm, se)})
    return out


# ---------- ★F-19 ②：页面加载的本地脚本（共享实时层） ----------

def _js_functions(js):
    """JS 里具名 `function name(args){…}` → {name: {params, body, start, end}}（首次出现为准）。"""
    out = {}
    for m in re.finditer(r"function\s+([A-Za-z_$][\w$]*)\s*\(([^)]*)\)\s*\{", js):
        if m.group(1) in out:
            continue
        b = m.end() - 1
        e = _match_pair(js, b)
        if e is None:
            continue
        out[m.group(1)] = {"params": [p.strip() for p in m.group(2).split(",") if p.strip()],
                           "body": js[b + 1:e], "start": m.start(), "end": e + 1}
    return out


def _js_lit_map(js, var):
    """`var NAME = { k: v, … };` 的**字面量**取值表（值为字符串或裸标识符）→ dict。"""
    m = re.search(r"(?:var|let|const)\s+" + re.escape(var) + r"\s*=\s*\{", js)
    if not m:
        return {}
    b = m.end() - 1
    e = _match_pair(js, b)
    if e is None:
        return {}
    body = re.sub(r"//[^\n]*", "", js[b + 1:e])          # 去行注释（映射表里带中文注释）
    out = {}
    for k, v in re.findall(r"[\"']?([A-Za-z_$][\w$]*)[\"']?\s*:\s*[\"']?([A-Za-z_$][\w$]*)[\"']?", body):
        out.setdefault(k, v)
    return out


def _page_gate_allows(fns, fname, page_key):
    """`function fname` 里的页门控（`['a','b'].indexOf(page) < 0`）是否放行本页。"""
    f = fns.get(fname)
    if not f:
        return False
    m = re.search(r"\[\s*((?:\s*'[^']*'\s*,?)+)\]\s*\.indexOf\(\s*page\s*\)", f["body"])
    if not m:
        return True
    return page_key in re.findall(r"'([^']*)'", m.group(1))


def _specialize_shared_js(js, page_key):
    r"""★F-19 ②：把"共享实时层"（`deck/live_patch.js`）按 HTML 的 `data-page` **静态特化**。

    为什么**可静态判定**（不是运行时猜测）：
      · `var page = (document.currentScript && document.currentScript.dataset.page) || 'opp';`
        ⇒ `page` 的唯一取值来源就是 HTML 上那个 `data-page` 字面量；
      · `var RENDER = {opp: renderOpp, …}` / `var LIVE_SRC = {history: 'holdings'}` 是同文件
        **字面量映射表**（取值可离线读出）；
      · 页门控只有三种写法：`!RENDER[page]`、`page === 'x'`、`['a',…].indexOf(page)`。
    特化三步：① 常量代入（page 值 / 主取数 URL / `RENDER[page](d)` → 真渲染函数名）；
    ② 非本页的 `page === 'x'` 分支置空（`else` 反向处理）；③ 按调用图**删掉本页不会执行到**的
    顶层函数——否则别人页的取数字段会被算到本页头上（= 造假异常，比漏查更糟）。
    未注册页（`RENDER` 里没有本页）⇒ 该脚本对本页**不发**主取数 ⇒ 返回 None（不出绑定）。
    """
    rfn = _js_lit_map(js, "RENDER").get(page_key)
    if not rfn:
        return None
    out = re.sub(r"var\s+page\s*=\s*[^;]*;", "var page = '%s';" % page_key, js, count=1)
    src_pg = _js_lit_map(js, "LIVE_SRC").get(page_key) or page_key
    out = re.sub(r"'((?:/api/)[^']*)'\s*\+\s*\(\s*LIVE_SRC\[page\]\s*\|\|\s*page\s*\)",
                 lambda m: "'" + m.group(1) + src_pg + "'", out)
    out = out.replace("RENDER[page](", rfn + "(")
    spans = []
    for m in re.finditer(r"if\s*\(\s*page\s*===\s*'([^']*)'\s*\)\s*\{", out):
        b = m.end() - 1
        e = _match_pair(out, b)
        if e is None:
            continue
        else_blk = None
        em = re.match(r"\s*else\s*\{", out[e + 1:])
        if em:
            b2 = e + 1 + em.end() - 1
            e2 = _match_pair(out, b2)
            if e2 is not None:
                else_blk = (e + 1 + em.start(), e2 + 1)
        if m.group(1) == page_key:
            if else_blk:
                spans.append(else_blk)
        else:
            spans.append((m.start(), e + 1))
    out = _blank_spans(out, spans)
    fns = _js_functions(out)
    keep, stack = set(), [rfn, "refresh", "loadDecided", "toastData"]
    if _page_gate_allows(fns, "timingBanner", page_key):
        stack.append("timingBanner")
    while stack:
        nm = stack.pop()
        if nm in keep or nm not in fns:
            continue
        keep.add(nm)
        stack += re.findall(r"\b([A-Za-z_$][\w$]*)\s*\(", fns[nm]["body"])
    return _blank_spans(out, [(f["start"], f["end"]) for nm, f in fns.items() if nm not in keep])


def _local_script_srcs(html, page_file):
    """页面里的**本地** `<script src>` → [(绝对路径, 标签原文)]（外链/不存在的一律跳过）。"""
    out = []
    for m in re.finditer(r"<script\b[^>]*\bsrc\s*=\s*[\"']([^\"']+)[\"'][^>]*>", html):
        src = m.group(1).split("?")[0]
        if re.match(r"^(?:https?:)?//", src):
            continue
        if src.startswith("/v2/"):
            p = os.path.join(BASE, "ui_v2", src[len("/v2/"):].replace("/", os.sep))
        elif src.startswith("/"):
            p = os.path.join(BASE, "deck", src.lstrip("/").replace("/", os.sep))
        else:
            p = os.path.join(os.path.dirname(page_file or ""), src)
        if os.path.isfile(p):
            out.append((p, m.group(0)))
    return out


def _external_script_bindings(html, page_file):
    """★F-19 ②：页面加载的**本地脚本**里的取数，也算这个页面的覆盖。

    依据：`<script src>` 的代码就在这个页面上执行（同一 window），它读的字段掉一个，
    这个页面就坏一处 ⇒ "只读 HTML、不读它加载的脚本"是**假通过**的来源，不是安全边界。
    两类处理：
      · 带 `data-page` 的共享实时层 ⇒ 按页名**静态特化**后再提取（精确到本页）；
      · 页面专用/通用 chrome 脚本（nav_common/factor_perf/chain_status/stock_link…）
        ⇒ 整脚本归属加载它的页面，`src` 标 `script:<名>` ⇒ 披露行能区分
        "覆盖来自本页自身" 与 "覆盖只来自共享脚本"。
    """
    out = []
    for p, tag in _local_script_srcs(html, page_file):
        try:
            with open(p, encoding="utf-8", errors="replace") as fh:
                js = _strip_js_comments(fh.read())      # ★F-19 ⑦：注释里的示例取数不算调用
        except Exception:
            continue
        if "/api/" not in js:
            continue
        name = os.path.basename(p)
        mdp = re.search(r"data-page\s*=\s*[\"']([\w-]+)[\"']", tag)
        if mdp:
            text = _specialize_shared_js(js, mdp.group(1))
            if not text:
                continue
            # `layer:` = 本页**专用**的实时层（按 data-page 特化：只含本页会执行的函数）
            label = "layer:" + name
        else:
            text, label = js, "chrome:" + name
        for b in _bindings(text, page_file=p, _skip_scripts=True):
            b["src"] = label
            out.append(b)
    return out


def _match_pair(text, i_open):
    """`text[i_open]` 为 `[`/`{`/`(` 之一 → 返回配对闭合下标（不含）；配不上返回 None。

    字符串（'…' / "…" / `…`）与反斜杠转义一律跳过——字符串里的括号不能把配对带偏。
    """
    close = {"[": "]", "{": "}", "(": ")"}.get(text[i_open])
    if not close:
        return None
    depth, i, n, quote = 0, i_open, len(text), None
    while i < n:
        ch = text[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = None
        elif ch in "'\"`":
            quote = ch
        elif ch in "[{(":
            depth += 1
        elif ch in "]})":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return None


def _split_top_commas(s):
    """按**顶层**逗号切分（括号/方括号/花括号内与字符串内不下刀）。

    ★必须顶层切：`fetch('/api/a', {cache:'no-store'})` 里的逗号在括号内，不能算元素分隔符，
    否则元素下标与 `res[i]` 的下标错位 ⇒ 字段会被映射到**错误的 URL**（比不查更糟）。
    """
    out, buf, depth, quote, i = [], [], 0, None, 0
    while i < len(s):
        ch = s[i]
        if quote:
            buf.append(ch)
            if ch == "\\":
                if i + 1 < len(s):
                    buf.append(s[i + 1])
                    i += 2
                    continue
            elif ch == quote:
                quote = None
        elif ch in "'\"`":
            quote = ch
            buf.append(ch)
        elif ch in "[{(":
            depth += 1
            buf.append(ch)
        elif ch in "]})":
            depth -= 1
            buf.append(ch)
        elif ch == "," and depth == 0:
            out.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
        i += 1
    out.append("".join(buf))
    return out


def _split_top_commas_spans(s):
    """`_split_top_commas` 的**带偏移**版 → [(text, start, end), …]（相对 s）。

    ★F-18 需要元素偏移：某个取数调用落在某元素区间内 ⇒ 它的消费方就是该 Promise.all 的
      回调（由下标映射负责），不该再借别的 `.then` 形参。
    """
    out, buf, depth, quote, i, start = [], [], 0, None, 0, 0
    while i < len(s):
        ch = s[i]
        if quote:
            buf.append(ch)
            if ch == "\\":
                if i + 1 < len(s):
                    buf.append(s[i + 1])
                    i += 2
                    continue
            elif ch == quote:
                quote = None
        elif ch in "'\"`":
            quote = ch
            buf.append(ch)
        elif ch in "[{(":
            depth += 1
            buf.append(ch)
        elif ch in "]})":
            depth -= 1
            buf.append(ch)
        elif ch == "," and depth == 0:
            out.append(("".join(buf), start, i))
            buf, start = [], i + 1
        else:
            buf.append(ch)
        i += 1
    out.append(("".join(buf), start, len(s)))
    return out


def _call_span(text, start):
    """`start` 为包装函数名起点 → 返回**该取数调用闭合 `)` 之后**的下标（找不到 None）。"""
    i = text.find("(", start)
    if i < 0:
        return None
    j = _match_pair(text, i)
    return None if j is None else j + 1


def _chain_only(text):
    """text 是否**只**由 `.name(…)` 链式调用（含空白）组成。

    用于判定 `.then(` 是否**挂在本取数调用上**：`hzGet(u).catch(f).then(g)` ⇒ True；
    `hzGet(u),\n  hzGet(w)\n]).then(g)`（本调用只是 Promise.all 的数组元素）⇒ False。
    """
    i, n = 0, len(text)
    while i < n:
        m = re.match(r"\s*\.\s*[A-Za-z_$][\w$]*\s*\(", text[i:])
        if not m:
            break
        j = i + m.end() - 1
        k = _match_pair(text, j)
        if k is None:
            return False
        i = k + 1
    return text[i:].strip() == ""


def _url_expr_lits(call_text):
    """取数调用文本 → **URL 表达式骨架**：字符串字面量按序拼接，变量处插 `\\x00` 占位。

    `hzGet('/api/x?a=' + encodeURIComponent(v) + '&limit=40', 8000)`
      ⇒ `/api/x?a=\\x00&limit=40`（含 `\\x00` = 动态；不含 = 静态原样）
    只沿 `+` 拼接链走 ⇒ `fetch('/api/x', {cache:'no-store'})` 不会被 `no-store` 污染。
    ★F-19 ⑥：只看**第一个实参**（URL），且"单字面量 + 变量"也要判成动态——
      旧实现只比较"两个字面量之间有没有 `+`"，对 `fetch('/api/stock_check?code=' +
      encodeURIComponent(code))` **判不出来** ⇒ 被当静态 URL 实测（实测该截断 URL 返回
      **HTTP 400**，即"测了个不存在的端点"，比记未实测更糟）。
    """
    op = call_text.find("(")
    if op < 0:
        return None
    cl = _match_pair(call_text, op)
    arg = _split_top_commas(call_text[op + 1:cl] if cl is not None else call_text[op + 1:])[0]
    ms = list(re.finditer(r"'([^']*)'", arg))
    if not ms:
        return None
    out, k = [ms[0].group(1)], 0
    while k + 1 < len(ms):
        gap = arg[ms[k].end():ms[k + 1].start()]
        if "+" not in gap:
            break
        out.append("\x00")
        out.append(ms[k + 1].group(1))
        k += 1
    if "+" in arg[ms[k].end():]:
        out.append("\x00")
    return "".join(out)


def _promise_all_blocks(html):
    """`Promise.all([…]).then(function (p) {…})` 结构块（元素带**相对 html 的绝对偏移**）。

    返回 [{elems:[(text,start,end)], urls:[url|None], param, body}]；
    `urls[i]` = 第 i 个元素里的第一个 `/api/...` 取数字面量（无 ⇒ None）。
    """
    out = []
    for m in re.finditer(r"Promise\.all\(\s*\[", html):
        o = html.index("[", m.end() - 1)
        c = _match_pair(html, o)
        if c is None:
            continue
        elems = [(t, o + 1 + s, o + 1 + e) for (t, s, e) in _split_top_commas_spans(html[o + 1:c])]
        urls = []
        for (it, _s, _e) in elems:
            mu = re.search(_CALL_URL_RE, it)
            u = mu.group(1) if mu else None
            urls.append(u if (u and re.match(r"^/api/[A-Za-z0-9_]", u)) else None)
        after = html[c + 1:]
        mc = re.match(r"\s*\)\s*\.then\(\s*(?:function\s*\(\s*(\w*)\s*\)"
                      r"|\(?\s*([\w$]+)\s*\)?\s*=>)", after)
        if not mc:
            continue
        param = (mc.group(1) or mc.group(2) or "").strip()
        if not param:
            continue
        rest = after[mc.end():]
        mb = re.match(r"\s*\{", rest)
        if mb:
            ob = mc.end() + mb.end() - 1
            cb = _match_pair(after, ob)
            body = after[ob + 1:cb] if cb is not None else after[ob + 1:]
        else:            # 表达式箭头体（`res => res[0].x`）：取到行尾/分号
            e = min([x for x in (rest.find(";"), rest.find("\n")) if x >= 0] or [len(rest)])
            body = rest[:e]
        out.append({"elems": elems, "urls": urls, "param": param, "body": body})
    return out


def _index_fields(html, body, ref):
    """`ref` = `rs[0]`/`arr[0]` 这类**下标引用** → [(via, name, guarded), …]。

    · 回调体内 `rs[0].field` ⇒ 该字段归第 0 个 URL；
    · `var X = rs[0]`（含 `var a = rs[0], b = rs[1]` 声明表）⇒ `X.field` 同归第 0 个 URL；
    · 同一字段既在兜底位又必读位 ⇒ 按**必读**记（更严的一侧）。
    ★**不做**多级派生（`var Y = (X && X.nested) || {}` 之后的 `Y.field` **不算**）：那是**嵌套对象**的
      字段，记到顶层响应上就是假异常（例：控制页 `ph = h.position_risk || {}`，`ph.per_stock`
      不属于 /api/live/holdings 的顶层字段）。
    """
    fields = {}

    def _add(via, names, guarded):
        for nm in names:
            k = (via, nm)
            if k not in fields or (fields[k][2] and not guarded):
                fields[k] = (via, nm, guarded)

    g, dd = _field_refs(body, ref)
    _add(ref, sorted(g), True)
    _add(ref, sorted(dd), False)
    for ma in re.finditer(r"(?<![=!<>+\-*/%&|^])([A-Za-z_$][\w$]*)\s*=\s*"
                          + re.escape(ref) + r"(?![\w\[.])", body):
        v = ma.group(1)
        g2, d2 = _field_refs(body, v)
        _add(v, sorted(g2), True)
        _add(v, sorted(d2), False)
        _add(v, sorted(_helper_refs(html, body, v)), False)   # 转交渲染函数的字段
    return [fields[k] for k in sorted(fields)]


def _promise_var_of(html, call_start):
    """调用点所在语句形如 `var NAME = …<本调用>…` ⇒ 返回 NAME（供消费方下标映射用）。"""
    pre = html[max(0, call_start - 500):call_start]
    stmt = pre[pre.rfind(";") + 1:]
    m = re.search(r"(?:var|let|const)\s+([A-Za-z_$][\w$]*)\s*=", stmt)
    return m.group(1) if m else None


def _consumer_refs(html, call_start, call_end):
    """**消费方**字段：`var P = …<本调用>…` + `Promise.all([…, P, …]).then(function (arr) {…})`
    里 `arr[i]`（及其别名）的字段访问 → (guarded, direct)。

    ★为什么需要（F-18 ③）：控制页 `watchForeignTurn.probe` 写的是
      `var actP = … : hzGet('/api/proxy/quant/activity…&limit=1').catch(function(){return null;})`
      —— 这条取数**自己的**回调体是空的，字段其实在
      `Promise.all([actP, recP]).then(function (arr) { … act.busy … })` 里读。
      不认这一跳，该调用就被误判成"回调体内未提取到字段访问"（本路要消的未实测条目之一）。
    """
    name = _promise_var_of(html, call_start)
    if not name:
        return set(), set()
    win = html[call_end:call_end + 1500]
    g, dd = set(), set()
    for blk in _promise_all_blocks(win):
        idx = None
        for i, (t, _s, _e) in enumerate(blk["elems"]):
            if t.strip() == name:
                idx = i
                break
        if idx is None:
            continue
        for _via, nm, guarded in _index_fields(html, blk["body"], "%s[%d]" % (blk["param"], idx)):
            (g if guarded else dd).add(nm)
    return g, dd


def _promise_all_bindings(html):
    """★F-12 ② 下标映射：`Promise.all([url1, url2, …]).then(function (res) {…})` → 每个 URL 一条绑定。

    映射规则（**只映射 `res[i]` 自身**，见 `_index_fields`）；`span` = 该数组元素的字符区间，
    供 F-18 判定"这个取数调用属于 Promise.all（别处不要重复认领它的回调）"。
    ★回调形参为空（`.then(function () {…})`）即"不消费响应" ⇒ 不出绑定（不假装覆盖）。
    """
    out = []
    for blk in _promise_all_blocks(html):
        for i, u in enumerate(blk["urls"]):
            if not u:
                continue
            ref = "%s[%d]" % (blk["param"], i)
            span = (blk["elems"][i][1], blk["elems"][i][2]) if i < len(blk["elems"]) else None
            out.append({"var": ref, "api": u, "idx": i, "also": {}, "kind": "pa",
                        "span": span, "fields": _index_fields(html, blk["body"], ref)})
    return out


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """★F-20：页面探测**不跟随 301/302**——要的就是"这个 URL 现在到底给不给这一页"。"""

    def redirect_request(self, *a, **k):
        return None


_PAGE_HTTP = {}          # 页面 URL → (status, sha256|None, location|None)，跨页复用（每 URL 只探一次）


def _page_http(url):
    """GET 一个**页面** URL（只读静态读）→ (status, sha256, location)。

    ★纪律：这是唯一"额外"的 HTTP 调用，且只允许打在页面上——
      带 `/api/`、带 `?`、非 `/` 开头的一律**直接拒绝**（写语义端点连碰都不碰）。
      取不到（Deck 停机/超时）→ (None, None, None)，调用方退化为离线确定性选择，不报假错。
    """
    if not url or not url.startswith("/") or url.startswith("/api/") or "?" in url:
        return None, None, None
    if url in _PAGE_HTTP:
        return _PAGE_HTTP[url]
    out = (None, None, None)
    try:
        req = urllib.request.Request("http://127.0.0.1:8787" + url)
        _HTTP_STATS["page_get"] += 1
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=10) as r:
            out = (r.status, hashlib.sha256(r.read()).hexdigest(), None)
    except urllib.error.HTTPError as e:
        out = (e.code, None, e.headers.get("Location"))
    except Exception:
        out = (None, None, None)
    _PAGE_HTTP[url] = out
    return out


def _sha_file(p):
    with open(p, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def _page_files(pg):
    """页面文件选择（★F-20：**确定性** + 优先与实际下发的一致）→ (路径|None, URL|None, 依据)。

    三类依据，可信度从高到低：
      ① **v2 页**（`ui_v2/pages/<pg>.html`）：`deck_server._v2_page`（deck_server.py:1174）就是
         `f.read_bytes()` 原样下发 ⇒ 文件字节 == 线上字节，**不看 mtime、不做猜测**。
         旧实现把 `deck/<pg>*.html` 候选放在最前面 ⇒ `portal` 读到的是 `deck/portal_20260814_021430.html`
         这份**退役页**，而 `/` 下发的其实是 `ui_v2/pages/portal.html`（实测两份 sha256 不同：
         a2d294c82eb3 vs 7b9a90a58125，见 `_tmp/probe_pagefiles_tie.py`）——"✅"描述的是另一页。
      ② **旧页**：候选集与 `deck_server._latest_page`（deck_server.py:423）完全一致
         （`deck/<pg>_*.html` glob + 固定名 `deck/<pg>.html`）；先按 URL **下发字节的 sha256
         精确匹配** ⇒ 读到的就是线上那份（本机 12 个旧页的候选副本 mtime **完全并列**，
         旧 `max(..., key=mtime)` 等于"取 glob 枚举里第一个"，选谁不可控）。
      ③ 拿不到下发字节（Deck 停机 / URL 未登记）⇒ **确定性排序**兜底：候选表顺序**刻意与
         `deck_server._latest_page` 一致**（`deck/<pg>_*.html` glob 升序在前、固定名
         `deck/<pg>.html` 追加在**最后**），取 mtime 最新的**候选顺序第一个**——与 `max()`
         在并列时的语义相同，所以与"线上正在下发的那份"一致（实测 12/12 旧页同字节；
         `_tmp/probe_pagefiles_offline.py` 里 ①在线 == ②离线 对 29 页全等）。
         ★旧实现 `max(fs, key=mtime)` 虽然也是这个语义，但它**没有比对下发字节**，
         且候选顺序取决于 `glob` 的枚举顺序；真正的坑是 **v2 页**（见 ①）。
    """
    url, aliases, kind = PAGE_ROUTES.get(pg, (None, [], None))
    v2 = os.path.join(BASE, "ui_v2", "pages", pg + ".html")
    status, sha_served, loc = _page_http(url)
    # ·★2026-10-07 R9：旧页的标签不再含糊写「仍在服务」——那是**可达性**描述，不是**新鲜度**。
    #   查清单后如实写「冻结快照 + 数据停在 <日期> + 替代页」，与 health_scan 的口径对齐。
    _fz = FROZEN.get(url) if url else None
    tag = ("v2 页" if kind == "v2" else ("旧页（仍在服务，未 301）" if kind == "legacy"
           else "临时页名（不在 deck_server 路由表 ⇒ 只做离线体检）"))
    if _fz:
        tag = ("★冻结快照（数据停在 %s；本安装无生成器 ⇒ 不自更新；替代页 %s）"
               % (_fz.get("data_from") or "?", _fz.get("replace") or "?"))
    if aliases:
        tag += "；别名 " + " ".join(aliases)
    if kind == "v2" and os.path.exists(v2):
        if sha_served:
            same = (_sha_file(v2) == sha_served)
            tag += ("；sha256 " + sha_served[:12] + (" 与下发一致" if same else " ★与下发不一致"))
        elif status:
            tag += "；★URL 现返回 %s%s（本地文件不再下发）" % (status, (" → " + loc) if loc else "")
        else:
            tag += "；URL 未探测到（Deck 未响应 ⇒ 按路由表推定）"
        return v2, url, tag
    fs = sorted(glob.glob(os.path.join(BASE, "deck", pg + "_*.html")))
    base = os.path.join(BASE, "deck", pg + ".html")
    if os.path.exists(base):
        fs.append(base)        # ★顺序刻意与 `deck_server._latest_page` 一致：glob 归档在前、固定名最后
    if not fs:
        if os.path.exists(v2):      # 未登记 URL 但库里有 v2 页（临时页名/探针页）
            return v2, url, tag
        return None, url, tag
    if sha_served:
        hits = [f for f in fs if _sha_file(f) == sha_served]
        if hits:
            # 同字节的多个副本（如 dashboard_opp 四份完全相同）⇒ 按文件名确定性取首个
            pick = sorted(hits)[0]
            return pick, url, (tag + "；sha256 " + sha_served[:12] + " 与下发一致（%d/%d 个候选同字节）"
                               % (len(hits), len(fs)))
        tag += "；★本地 %d 个候选**无一**与下发字节一致（URL 可能已换源）" % len(fs)
    else:
        tag += ("；未探测到下发字节（Deck 未响应）" if url else "；无线上 URL 可比对")
    newest = max(os.path.getmtime(f) for f in fs)
    tied = [f for f in fs if os.path.getmtime(f) == newest]
    pick = tied[0]             # `fs` 顺序 == 服务端候选顺序 ⇒ 并列时取候选顺序第一个（同 max() 语义）
    return pick, url, (tag + "；离线确定性选择：mtime 最新、并列取候选顺序首个（%d/%d 个候选 mtime 并列）"
                       % (len(tied), len(fs)))


def _bindings(html, page_file=None, _skip_scripts=False):
    """提取取数绑定，返回 [{var, api, also:{变量名:合成名}, body, src, htext}]（判据不变）。

    写法清单（★F-19 后）：`const X = await j|fetch('…')`（含 `const d = await r.json()` 落点）、
    `hzGet/hzFetch/LW.api.get('…')`、`fetch('…').then(r=>r.json()).then(d=>{…})`、
    `Promise.all([…]).then(function (res) {…})`（下标映射）、
    `const [a, b] = await Promise.all([fetch(u1)…, fetch(u2)…])`（按位映射）、
    以及页面 `<script src>` 加载的本地脚本里的上述写法。
    `body` = 该 URL **自己的**字段窗口；`src` = 覆盖来源（`page` = 本页 HTML，`script:<名>` = 共享脚本）；
    `htext` = 渲染函数定义所在文本（helper 回读用）。
    """
    binds = []
    # ★F-19 ③：旧写法先走——`const r = await fetch(u)` 后面若跟 `const d = await r.json()`，
    #   绑定必须落到**真正读字段**的别名 `d` 上（旧实现绑 `r`：`r.json()` 的 `json` 在豁免清单里
    #   ⇒ 整条 0 字段、静默空跑）。记下这些调用的字符区间，下面的通用调用点扫描别再重复认领。
    _await_spans = []
    for m in re.finditer(r"const\s+(\w+)\s*=\s*await\s+\w*(?:j|fetch|hzGet|hzFetch|apiGet)\('([^']+)'", html):
        var, url = m.group(1), m.group(2)
        call_end = _call_span(html, m.start()) or m.end()
        ctext = html[m.start():call_end]
        skel = _url_expr_lits(ctext) or url
        _await_spans.append((m.start(), call_end))
        jl = _await_json_alias(html, var, m.end())
        if jl:
            binds.append({"var": jl[0], "api": url, "kind": "new", "skel": skel, "src": "page",
                          "htext": html, "ctext": ctext, "also": {jl[0]: jl[0]}, "body": jl[1]})
        else:
            binds.append({"var": var, "api": url, "also": {}, "skel": skel, "src": "page",
                          "htext": html, "ctext": ctext})
    # ★F-18 ③：Promise.all 的消费方下标映射先行（元素区间用于"归属判定"）
    _pa = _promise_all_bindings(html)
    # ★F-19 ④：数组解构形（`const [a, b] = await Promise.all([…])`，后面**没有** `.then(`）
    _pa += _promise_all_destructured(html)
    _pa_spans = [b["span"] for b in _pa if b.get("span")]
    for m in re.finditer(_CALL_SITE_RE, html):
        callee, url = m.group(1), m.group(2)          # ★F-20：group① = 取数函数名（判 fetch Response）
        # ★F-20：窗口 4000 → 20000 字符。原因：`_json_landing` 现在要**跨过** Response 段
        #   （`fetch(u).then(function(r){ if(!r.ok)…; return r.json(); })`）才到真字段窗口，
        #   4000 字符常把**第二段回调截在半路** ⇒ 花括号配不平 ⇒ `_chain_segments` 直接 break
        #   ⇒ `_json_landing` 返回 None ⇒ 整条退化回"绑到 Response 上"（etf/pitchtrack 实测踩到）。
        tail = html[m.end():m.end() + 20000]
        alias = "_f12_" + re.sub(r"\W+", "_", url)[:56]
        # ★URL 形状校验：必须 `/api/<字母数字…>` 开头。用于挡掉"字符串里恰好出现 `j('…')`"
        #   这类正则误命中（如页面里 `…/api/panel/investors')` 的结尾 j 被当成取数调用）。
        if not re.match(r"^/api/[A-Za-z0-9_]", url):
            continue
        call_end = _call_span(html, m.start())
        if call_end is None:
            continue
        # ★F-19：这条调用已由**旧写法**处理过（含其 `.json()` 落点）⇒ 不再重复认领，
        #   否则同一 URL 会多出一条"无字段访问"的绑定，把已覆盖的端点误报成未实测。
        if any(s <= m.start() < e for (s, e) in _await_spans):
            continue
        # ★F-18 ③：本调用若落在某个 Promise.all 数组元素区间内 ⇒ 它的消费方就是该
        #   Promise.all 的回调（下标映射已由 `_pa` 负责）⇒ 不再单独产出绑定，
        #   否则会借到外层 `.then(function (rs) {…})` 的形参，把 rs[0]/rs[1] 记串。
        if any(s <= m.start() < e for (s, e) in _pa_spans):
            continue
        skel = _url_expr_lits(html[m.start():call_end]) or url
        ctext = html[m.start():call_end]
        # ★F-19 ③：先看"直通 JSON"链——`fetch(u).then(r=>r.json()).then(function (d) {…})`
        #   是页面与共享脚本里最常见的两段式，第一段回调只有 `r.json()`。
        #   ★链条起点必须用 `call_end`（**闭合括号之后**）而不是 `m.end()`（URL 字面量之后）：
        #     后者还停在实参区（`, {cache:'no-store'})`）⇒ `_chain_segments` 一个都认不出、
        #     整条退化到旧逻辑 ⇒ 绑到 `r` 上、只"查"到 UI 豁免键 `json`（= 伪装成已覆盖）。
        #     本轮自测实测到此坑（`direct=['json']`），已修。
        jl = _json_landing(tail, max(0, call_end - m.end()), response_only=(callee == "fetch"))
        if jl:
            binds.append({"var": alias, "api": url, "kind": "new", "skel": skel, "src": "page",
                          "htext": html, "ctext": ctext, "also": {jl[0]: alias}, "body": jl[1]})
            continue
        # 回调体边界：先用**花括号配平**取出本 URL 回调的完整函数体（`.then(function (d) { … })`），
        # 再用它界定窗口——绝不能拿"第一个 `.then(`"当边界：那正是**本回调自己**的
        # `.then(function (d)`，会把窗口截成 0 而静默漏检（首版即踩此坑）。
        end, param, cb = 0, None, None
        _t = re.search(r"\.then\(\s*function\s*\((\w*)\)\s*\{", tail)
        # ★F-18 ②：`.then(` 必须**紧跟本调用**（中间只允许 `.catch(...)`/`.finally(...)` 链）。
        #   否则它是外层结构（`Promise.all([a, b]).then(...)`、`var P = get(u); … P.then(...)`）
        #   的回调 ⇒ 不借它的形参（原实现会把 `rs`/`arr` 当成这条取数的回调参数）。
        if _t and _chain_only(tail[call_end - m.end():_t.start()]):
            cb = _t
        if cb:
            param, i, depth = cb.group(1), cb.end() - 1, 0
            if not param:
                # ★本调用的回调**空形参**（`….then(function () { loadSessions(); })`）= 页面明确
                #   不消费响应 ⇒ 与 `_promise_all_blocks` 的同类规则一致：**不出绑定**
                #   （这里根本没有字段可查，不算"未实测"缺口；原实现落 else 分支同样是静默）。
                continue
            while i < len(tail):
                if tail[i] == "{":
                    depth += 1
                elif tail[i] == "}":
                    depth -= 1
                    if depth == 0:
                        break
                i += 1
            end = i + 1
        else:
            cb2 = re.search(r"\.then\(\s*\((\w+)\)\s*=>", tail)
            if cb2 and _chain_only(tail[call_end - m.end():cb2.start()]):
                param = cb2.group(1)
                end = tail.find(")", cb2.end())
                end = len(tail) if end < 0 else end + 1
            else:
                # ★F-20：`.then(render)` —— 回调是**裸函数引用**（不是 `render(d)` 调用，也不是
                #   匿名函数）。前三种形都不认 ⇒ `ui_v2/pages/panel.html:246` 的
                #   `/api/panel/investors` 整条记"回调体内未提取到可校验字段访问"，而字段全在
                #   `function render(d) { … }` 里（本页该端点唯一的取数）。按**定义体**取字段：
                #   与 `_helper_refs` 同一判据（该形参接的就是本响应），不新造归属规则。
                cb3 = re.search(r"\.then\(\s*([A-Za-z_$][\w$]*)\s*\)", tail)
                if cb3 and _chain_only(tail[call_end - m.end():cb3.start()]):
                    mdef = re.search(r"function\s+" + re.escape(cb3.group(1))
                                     + r"\s*\(\s*([A-Za-z_$][\w$]*)\s*\)\s*\{", html)
                    if mdef:
                        ob = html.index("{", mdef.end() - 1)
                        cbe = _match_pair(html, ob)
                        if cbe is not None:
                            binds.append({"var": alias, "api": url, "kind": "new", "skel": skel,
                                          "src": "page", "htext": html, "ctext": ctext,
                                          "also": {mdef.group(1): alias},
                                          "body": html[ob + 1:cbe]})
                            continue
        if param:
            # 回调体之后到下一次取数调用（`function hzGet(` 这类**定义**要排除）之间
            after = tail[end:]
            cut = len(after)
            mm = re.search(r"(?<!function )" + _CALL_SITE_RE, after)
            if mm:
                cut = mm.start()
            binds.append({"var": alias, "api": url, "kind": "new", "skel": skel, "src": "page",
                          "htext": html, "ctext": ctext,
                          "also": {param: alias}, "body": tail[cb.end():end + cut]})
        else:
            # ★F-18 ③：本调用自己的回调不读字段（`.then(function(){…})` / `.catch(…)` 链）⇒
            #   再看**消费方**：`var P = …<本调用>…` + `Promise.all([…, P, …]).then(function (arr){…})`。
            g, dd = _consumer_refs(html, m.start(), call_end)
            binds.append({"var": alias, "api": url, "kind": "new", "skel": skel, "src": "page",
                          "htext": html, "ctext": ctext,
                          "also": {}, "body": tail, "consumed": True,
                          "c_guarded": sorted(g), "c_direct": sorted(dd)})

    # ★F-12 ②：Promise.all 下标映射（见 `_promise_all_bindings`）。
    #   去重：与**旧写法**（`const X = await j('…')`）重复的跳过；pa 之间同一 URL 只留一条。
    #   ★F-18：不再按"新写法已见过该 URL"整条丢弃——那正是 pitch.html 的
    #   `/api/pitch_v2`/`/api/live/tech`/`/api/live/timing_dash` 三条未实测的成因
    #   （`rs[i]` 的正确映射被 `rs` 的错误映射顶掉）。同一字段被两条绑定重复报时，
    #   由 `_check_page` 的**按消息去重**兜住，不会双报。
    _await_seen = {b["api"] for b in binds if b.get("kind") != "new"}
    _pa_seen = set()
    for b in _pa:
        if b["api"] in _await_seen or b["api"] in _pa_seen:
            continue
        _pa_seen.add(b["api"])
        b.setdefault("src", "page")
        b.setdefault("htext", html)
        binds.append(b)
    # ★F-19 ②：页面加载的本地脚本（共享实时层 / chrome 脚本）
    if not _skip_scripts:
        binds += _external_script_bindings(html, page_file)
    return binds


def _is_fallback_read(text, var, name, s, e):
    r"""★F-19 ⑧：`兜底式`读取的**完整**判据（旧实现只认"字段后面紧跟 `||`"这一种）。

    四种都算"页面自带回退"（字段缺失既不崩、也不显示异常），按既有判据**不算契约违约**：
      (a) `x.f || 默认`        —— 后面紧跟 `||`（原有判据，未动）；
      (b) `别的 || x.f`        —— 是 `||` 的**右值**。本轮实测：`live_patch.js` 的 toast 用
          `(d.file || d.date)`，而 `/api/live/actions`、`/api/live/factors` 根本不下发 `date`
          （实测 keys = ok/ts/n_*/pending/…），页面照常工作；旧判据把 `d.date` 记成"必读"
          ⇒ 一次跑出 6 条**假异常**（tech/actions/factors × 2 处）；
      (c) `x.f ? a : b`        —— 直接做三元条件（缺失即走 else 分支，与 (a) 同类）；
      (d) 同一语句里**前面**已有 `x.f ?` —— 如 `(d.date ? '（数据日 ' + d.date + '）' : '')`
          真分支里的那次读取仍受同一个存在性判断保护。
    语句边界用 `;`/`{`/`}` 近似（够用；宁可少报异常，也不制造假异常）。
    """
    if re.match(r"[\s)]*\|\|", text[e:e + 8]):
        return True
    stmt = max(text.rfind(";", 0, s), text.rfind("{", 0, s), text.rfind("}", 0, s)) + 1
    before = text[stmt:s]
    if re.search(r"\|\|\s*$", before):
        return True
    if re.match(r"\s*\?", text[e:e + 4]):
        return True
    return bool(re.search(re.escape(var) + r"\." + re.escape(name) + r"\s*\?", before))


def _is_js_builtin_read(text, var, name, e):
    """`x.name` 是不是 JS/浏览器内置（**不是**响应字段）？

    ★F-19 ⑨：内置**方法名**只在"后面紧跟 `(`"时才算调用——`d.entries || []`
      （pitch 读 `/api/live/tech` 的科技池条目）是**真字段**，整名豁免会把该端点覆盖抹平。
    """
    if name in _JS_PROP_JUNK:
        return True
    return name in _JS_METHOD_JUNK and bool(re.match(r"\s*\(", text[e:e + 4]))


def _field_refs(text, var):
    """取 text 里对 `var` 的字段访问名，分「兜底式」与「必读式」两组。

    覆盖写法：`d.harness` 与**括号包裹**的 `(((d || {}).page) || {}).control_sessions`
    （控制页 loadMutedCfg 就是后者——原正则只认前者，会把该绑定静默判成"无字段访问"）。
    ★兜底式 = 页面自带回退的读取（判据见 `_is_fallback_read`）：字段缺失不会崩也不会显示异常
      ⇒ 不算契约违约；**只在必读位置上**出现（无任何回退）的字段才算。
    """
    guarded, direct = set(), set()
    # ★F-19 ⑦：字段名必须允许**数字**（`[a-zA-Z_$][\w$]*`）。旧正则 `([a-zA-Z_]+)` 遇到
    #   `vd.t5_first_due`（pitchtrack 远端池到期字段）只截出 `vd.t` ⇒ 拿截断名去核对必然
    #   "响应里没有这个字段" ⇒ **假异常**（本轮实测：`/api/live/validation: 用 vd.t 但 API 无此字段`，
    #   而真字段 `t5_first_due` 就在响应里）。
    for pat in (rf"\b{re.escape(var)}\.([a-zA-Z_$][\w$]*)",
                rf"[\s()]*\b{re.escape(var)}\s*(?:\|\|\s*\{{}}\s*)?[)\s]*\)?\s*\.([a-zA-Z_$][\w$]*)"):
        for mm in re.finditer(pat, text):
            if _is_js_builtin_read(text, var, mm.group(1), mm.end()):
                continue                      # JS 内置调用/属性 ⇒ 不是响应字段
            # 兜底判定：见 `_is_fallback_read`（`x.f || …`、`… || x.f`、`x.f ? …`、自守卫三元）
            if _is_fallback_read(text, var, mm.group(1), mm.start(), mm.end()):
                guarded.add(mm.group(1))
            else:
                direct.add(mm.group(1))
    return guarded, direct


def _helper_refs(html, text, param):
    r"""把「响应对象直接交给页面自己的渲染函数」的字段访问也算进来。

    例：控制页 `function renderActivity(d) { … d.busy / d.items / d.status … }` 的回调体里
    只有 `renderActivity(d); return d;`（零字段访问）⇒ 只看回调体会把该接口判成"未覆盖"。
    这里按 `helper(param)` 调用 ↦ `function helper(x) { … }` 定义，把形参的字段访问取回来；
    定义不存在（跨文件/同名不同义）时自然取不到，不会造出假字段。
    """
    out = set()
    for call in re.finditer(r"\b([A-Za-z_$][\w$]*)\s*\(", text):
        # ★F-18 ④：原用 `\b(\w+)\s*\(([^;]{0,200}?)\)` 抓调用 ⇒ **外层调用先把参数区吞掉**，
        #   嵌套实参里的 helper 永远抓不到（择时页 `insertAdjacentHTML('beforeend',
        #   renderRotation(rc))` ⇒ rc 的 8 个字段全漏 ⇒ 整条 /api/live/rotation_calendar
        #   被误判"未提取到字段访问"）。改为逐调用点括号配平取实参、按顶层逗号切分。
        op = call.end() - 1
        cl = _match_pair(text, op)
        if cl is None:
            continue
        args = [a.strip() for a in _split_top_commas(text[op + 1:cl])]
        if param not in args:
            continue
        idx = args.index(param)
        d = re.search(r"function\s+" + re.escape(call.group(1)) + r"\s*\(([^)]*)\)", html)
        if not d:
            continue
        ps = [p.strip() for p in d.group(1).split(",") if p.strip()]
        if idx >= len(ps):
            continue
        body = html[d.end():d.end() + 5000]          # 定义体窗口（后续定义/取数调用为界，防串味）
        for pat in (r"function\s+\w+\s*\(", _GET_WRAPPERS + r"\("):
            mm = re.search(pat, body)
            if mm:
                body = body[:mm.start()]
        g, dd = _field_refs(body, ps[idx])
        out |= g | dd
    return out


# 动态查询参数 → 用哪个**既有只读接口**取一个真实值来补全（控制页两处动态串 + 个股联动）
_ENRICH = {
    "sessionId": ("/api/proxy/quant/sessions", lambda d: (d.get("sessions") or [{}])[0].get("id")),
    "persona": ("/api/proxy/quant/niu/sessions", lambda d: (d.get("personas") or [{}])[0].get("id")),
    # ★F-19：`deck/stock_link.js:37` 是 `fetch('/api/stock_check?code=' + encodeURIComponent(code))`
    #   ——`code` 是用户点击的个股代码，离线本无取值；用**已在册的只读接口**取一个真实存在
    #   的样例代码（/api/live/opp 的第一条机会）⇒ 能真的测这个端点，而不是记"未实测"。
    #   `/api/stock_check` 的 code 口径是**裸 6 位**（deck_server.py:1819 注释 `?code=000650`）
    #   ⇒ 去掉 `.SZ/.SH` 后缀。
    "code": ("/api/live/opp", lambda d: ((d.get("opportunities") or [{}])[0].get("code") or "")[:6] or None),
    # ★F-20：同一参数名在不同端点**口径不同** ⇒ 支持 `(URL 路径, 参数名)` 覆盖（先查精确键）。
    #   · `/api/live/etf_nt?code=` 要的是 **ETF 代码**；通用 `code` 规格给的是机会池的**个股
    #     代码**（000027）⇒ 接口回 `{ok:false,error,hint}`（错误分支），页面正常读的
    #     `d.info`/`d.stats` 被判"API 无此字段" = **假异常**。改用同端点 `view=overview` 的
    #     `rows[0].code`（实测 159200 等 46 只真实 ETF）⇒ 真测到 success 分支。
    ("/api/live/etf_nt", "code"): ("/api/live/etf_nt?view=overview&range=2500",
                                   lambda d: ((d.get("rows") or [{}])[0].get("code") or None)),
    #   · `range` 是回看天数：用响应**自报**的 `lookback_days`（实测 400）当样例值，不编数字。
    ("/api/live/etf_nt", "range"): ("/api/live/etf_nt?view=overview&range=2500",
                                    lambda d: d.get("lookback_days") or None),
    #   · `/api/panel/rules?investor_id=`：用名单接口的第一个真实 id（实测 buffett）。
    ("/api/panel/rules", "investor_id"): ("/api/panel/investors",
                                          lambda d: (((d.get("groups") or [{}])[0].get("investors")
                                                      or [{}])[0].get("id") or None)),
}


def _resolve_api(url, cache, skel=None):
    """把含运行时拼接的查询串用真实取值补全；补不全返回 (None, 未实测原因)。

    ★F-18 ①：判据改为看**调用表达式的拼接骨架** `skel`（`_url_expr_lits`）里有没有
      `\\x00`（变量占位）。旧 `_dynamic_query(url)` 拿字面量截断后的 URL 找 `'`/`+`，
      对 `hzGet('/api/x?a=' + v)` **恒为假** ⇒ `_ENRICH` 从未生效，`?sessionId=` 这种
      "服务端会回退成当前会话"的串被当静态 URL 实测（测的不是页面真调的那个端点）。
    """
    skel = skel or url
    if "\x00" not in skel:
        return url, None
    path, sep, qs = skel.partition("?")
    if not sep or not qs:
        return None, f"{url}（URL 路径含运行时拼接，离线无法构造）"
    out = []
    for pair in qs.split("&"):
        k, eq, v = pair.partition("=")
        k = k.strip()
        # ★F-20：占位符落在**参数名**位置（页面写 `'/api/x?' + q.join('&')`，整段查询串由运行时
        #   拼）⇒ 旧实现原样拼出含 `\x00` 的 URL 去 GET，urllib 抛
        #   `URL can't contain control characters` ⇒ 被记成"**API 错误**"= 把"没测"说成"接口坏了"
        #   （实测 monitor / factors / backtest 各 1 条假异常）。这里如实记未实测。
        if not k or "\x00" in k or not eq:
            return None, f"{url}（查询串整体由运行时拼接，离线无法构造）"
        if "\x00" not in v:
            out.append(pair)
            continue
        spec = _ENRICH.get((path, k)) or _ENRICH.get(k)
        if not spec:
            return None, f"{url}（查询参数 {k} 无法离线取值）"
        src = spec[0]
        try:
            if src not in cache:
                cache[src] = _fetch(src)
            v2 = spec[1](cache[src])
        except Exception:
            v2 = None
        if not v2:
            return None, f"{url}（{k} 需要真实存在的前置对象，本机取不到样例值）"
        out.append(f"{k}={urllib.request.quote(str(v2), safe='')}")
    final = path + "?" + "&".join(out)
    if "\x00" in final:      # 兜底：绝不让占位符进 URL（那只会得到一条假的"API 错误"）
        return None, f"{url}（查询串含未能解析的运行时占位，离线无法构造）"
    return final, None


def _fetch(api):
    _HTTP_STATS["api_get"] += 1
    with urllib.request.urlopen(f"http://127.0.0.1:8787{api}", timeout=20) as _resp:
        return json.load(_resp)


def _push(lst, msg):
    """按**消息**去重（★F-18：同一 URL 现在可能有多条绑定——不同调用点/Promise.all 下标——
    同一个缺失字段会被多条绑定各报一次；去重保留"不双报"的原意，不改变任何判据）。"""
    if msg not in lst:
        lst.append(msg)


_RESP_CACHE = {}          # ★F-19：端点响应跨页复用（同一 URL 不再被 14 页各拉一遍）
# ★F-20 ★性能：如实记账到底发了多少 HTTP（页面变多后"总耗时"必须有可解释的构成，
#   否则只看一个秒数无法判断是"页多"还是"重复拉"）。`api_get` = 真实网络 GET；
#   `api_cache` = 同 URL 命中复用（不再发请求）；`page_get` = 页面 URL 探测（每 URL 一次）。
_HTTP_STATS = {"api_get": 0, "api_cache": 0, "page_get": 0}


def _element_fields(text, param):
    """★F-19 ⑩：**数组响应的元素字段**（`ds.forEach(function (r) { … r.code … })`）。

    只认"对本响应对象本身"的遍历（`<param>.forEach|map|filter(function (e) {…})`），元素字段
    用 `d[0]` 核对。为什么需要：`deck/live_patch.js:36-46` 的 `loadDecided` 对 `/api/decisions`
    只读元素字段（`r.code`/`r.action`），顶层一个字段都不读 ⇒ 旧判据只能记"未实测"；
    而 `/api/decisions` 的响应**就是**数组（实测 8 条，元素含 code/action）。
    比顶层字段弱一层（只核对第一个元素），但**仍是硬判断**：字段不存在 ⇒ 真异常。
    """
    out = []
    for m in re.finditer(r"\b" + re.escape(param)
                         + r"\.(?:forEach|map|filter)\(\s*function\s*\(\s*([A-Za-z_$][\w$]*)\s*\)\s*\{", text):
        op = text.index("{", m.end() - 1)
        cl = _match_pair(text, op)
        if cl is None:
            continue
        g, dd = _field_refs(text[op + 1:cl], m.group(1))
        out += [(m.group(1), nm, True) for nm in sorted(g)]
        out += [(m.group(1), nm, False) for nm in sorted(dd)]
    return out


def _parse_fields(b, html, callback_vars):
    """★F-19 ①：**解析层**字段提取（不发 HTTP）→ dict(guarded, direct, pa, elem, why)。

    `why` 是三态，别混（混了就会把"没解析出来"当成"通过"）：
      · `None`    = 提取成功 ⇒ 计入"字段绑定"；
      · `False`   = **不适用**（`const rs = await Promise.all(...)` 这种变量不代表单一响应，
                    同页各 URL 已由 `res[i]` 下标映射覆盖）⇒ 静默跳过，不算覆盖缺口；
      · 字符串     = 提取不到字段 ⇒ 如实记"未实测"（**判据不放宽**：不能当通过）。
    抽出来的第二个理由：让"覆盖计数"与"端点通不通"**解耦**——旧实现的计数发生在取响应
    之后，Deck 一停机覆盖数字就跟着假跌（本轮在停机窗口实测踩到）。
    """
    kind, var = b.get("kind", "await"), b["var"]
    if kind == "pa":
        if not b["fields"]:
            return {"guarded": set(), "direct": set(), "pa": None, "elem": None,
                    "why": f"{b['api']}（Promise.all 第 {b.get('idx')} 项回调内未提取到字段访问）"}
        return {"guarded": set(), "direct": set(), "pa": b["fields"], "elem": None, "why": None}
    if kind == "new":
        guarded, direct = set(), set()
        htext = b.get("htext") or html
        body = b.get("body", "")
        for real in b.get("also", {}):
            g, dd = _field_refs(body, real)
            guarded |= g
            direct |= dd
            # ★F-19 ⑪：**总是**并上"响应被转交给渲染函数"的字段（旧实现只在"自己一个字段都没
            #   读到时"才回读 helper）⇒ 共享实时层那种"先读两三个字段、再把整包交给
            #   `renderOpp(d)`"的写法，真正的载荷字段（thresholds/overview/opportunities…）
            #   全被漏掉。helper 的形参就是本响应，并集只会更严、不会造错归。
            direct |= _helper_refs(htext, body, real)
            # ★F-19 ⑨：响应被**原样转交**给模块级缓存变量
            #   （`ui_v2/core/render.js:89-92`：`fetch('/api/live/enums')…then(function (d) {
            #    _enums = d || {}; return _enums; })` ——字段其实在 render.js 后面十几处
            #    `(_enums && _enums.otypes) || {}` 里读）⇒ 认出 `X = param …; return X;`
            #    后在**整个来源文本**里扫 `X.字段`。
            ma = re.search(r"([A-Za-z_$][\w$]*)\s*=\s*" + re.escape(real)
                           + r"\s*(?:\|\|\s*\{\})?\s*;?\s*return\s+\1\s*;?", body)
            if ma:
                g2, d2 = _field_refs(htext, ma.group(1))
                guarded |= g2
                direct |= d2
        guarded |= set(b.get("c_guarded") or ())
        direct |= set(b.get("c_direct") or ())
        if guarded or direct:
            return {"guarded": guarded, "direct": direct, "pa": None, "elem": None, "why": None}
        # 顶层字段一个都没有 ⇒ 退一步看**元素字段**（响应本身是数组的情形）
        for real in b.get("also", {}):
            ef = _element_fields(body, real)
            if ef:
                return {"guarded": set(), "direct": set(), "pa": None, "elem": ef, "why": None}
        return {"guarded": set(), "direct": set(), "pa": None, "elem": None,
                "why": f"{b['api']}（回调体内未提取到可校验字段访问，本页覆盖不完整）"}
    # 原写法：按变量名在整页里取（判据与原实现一致）。
    if re.search(r"\b%s\s*=\s*await\s+Promise\.all\(" % re.escape(var), html):
        return {"guarded": set(), "direct": set(), "pa": None, "elem": None, "why": False}
    guarded, direct = _field_refs(b.get("htext") or html, var)
    if not (guarded or direct):
        return {"guarded": set(), "direct": set(), "pa": None, "elem": None,
                "why": f"{b['api']}（按变量名 {var} 未提取到可校验字段访问，本页覆盖不完整）"}
    return {"guarded": guarded, "direct": direct, "pa": None, "elem": None, "why": None}


def _check_page(pg):
    f, url, how = _page_files(pg)          # ★F-20：确定性选择 + 依据说明（映射披露用）
    pmap = {"pg": pg,
            "file": (os.path.relpath(f, BASE).replace(os.sep, "/") if f else "（无页面文件）"),
            "url": url or "（未登记 URL）", "how": how or ""}
    if not f:
        return {"issues": [], "fname": "无页面文件", "skipped": [], "notes": [], "writes": [],
                "ncall": 0, "nfield": 0, "ntested": 0, "n_own": 0, "n_layer": 0, "n_chrome": 0,
                "urls": [], "nopage": True, "page_map": pmap}
    # ★2026-09-25 修复：原 `open(f, encoding="utf-8").read()` 不用 with（句柄靠 GC 释放）、
    #   无编码兜底——页面一旦不是 UTF-8 就 UnicodeDecodeError 直接终止整轮检查。
    with open(f, encoding="utf-8", errors="replace") as _fh:
        # ★F-19 ⑦：先剥 HTML 注释（保长度置空格）——注释里的示例取数不是真调用。
        html = _strip_html_comments(_fh.read())
    binds = _bindings(html, page_file=f)
    issues, skipped, notes, writes, cache = [], [], [], [], _RESP_CACHE
    # map/forEach 回调变量（如 r）不校验——它们是行内元素字段，需人工确认。
    # ★F-19：脚本来源的绑定要在**它自己的文本**里认回调变量（共享脚本的 `function (r)` 与页面不同源）。
    texts = {html} | {(b.get("htext") or html) for b in binds}
    callback_vars = set()
    for t in texts:
        for m in re.finditer(r"\.(?:map|forEach|filter)\(function\s*\((\w+)\)", t):
            callback_vars.add(m.group(1))
    nfield = ntested = n_own = n_layer = n_chrome = 0
    tested_urls = []
    # ---------- ① 解析层（与端点通不通解耦）----------
    for b in binds:
        if _is_write_call(b.get("ctext", ""), b["api"]):
            continue                    # 写语义端点单独披露（不算覆盖、也不算未实测）
        b["_pf"] = _parse_fields(b, html, callback_vars)
        if b["_pf"]["why"] is None:
            nfield += 1
            src = b.get("src") or "page"
            if src == "page":
                n_own += 1
            elif src.startswith("layer:"):
                n_layer += 1
            else:
                n_chrome += 1
    for b in binds:
        var, api = b["var"], b["api"]
        # ★F-19 ⑤：写语义端点**只读拒绝调用**（旧实现对每条 URL 无条件 GET：
        #   `dashboard_live` 的 `/api/manual_update` 写成 POST，可 deck_server 的 do_GET 里
        #   也挂着它并直调 `manual_update.start()` ⇒ 空闲机器上跑一次检查器 = 触发一次全域更新）。
        if _is_write_call(b.get("ctext", ""), api):
            reason = "method:'POST'" if _WRITE_CALL_RE.search(b.get("ctext", "")) else "服务端 GET 亦带副作用"
            _push(writes, f"{api}（写语义取数：{reason}；只读检查器不调用 ⇒ 未实测，不计入'未实测'条目）")
            continue
        pf = b.get("_pf") or _parse_fields(b, html, callback_vars)
        if pf["why"] is not None:
            if pf["why"]:                 # `False` = 不适用（Promise.all 变量）⇒ 静默跳过
                _push(skipped, pf["why"])
            continue
        guarded, direct, pa_fields, elem_fields = pf["guarded"], pf["direct"], pf["pa"], pf["elem"]
        try:
            static, why = _resolve_api(api, cache, b.get("skel"))
        except Exception as e:
            static, why = None, f"{api}（补全失败 {str(e)[:40]}）"
        if static is None:
            _push(skipped, why)
            continue
        if static in cache:
            _HTTP_STATS["api_cache"] += 1
            d = cache[static]
        else:
            try:
                # ★2026-09-25 修复：urlopen 响应未关闭（每页每个 API 泄漏一个连接）→ with 关闭。
                d = _fetch(static)
                cache[static] = d
            except Exception as e:
                _push(issues, f"{static}: API 错误 {str(e)[:40]}")
                continue
        if elem_fields:
            # ★F-19 ⑩：数组响应 ⇒ 用**第一个元素**核对元素字段（比顶层弱一层，但仍是硬判断）。
            if not (isinstance(d, list) and d and isinstance(d[0], dict)):
                _push(skipped, f"{api}（响应不是非空对象数组（{type(d).__name__}"
                               f"{'' if not isinstance(d, list) else ' len=%d' % len(d)}）⇒ 元素字段无从核对）")
                continue
            ntested += 1
            if static not in tested_urls:
                tested_urls.append(static)
            for _en, _nm, _g in elem_fields:
                if _nm in UI_ONLY_FIELDS or _nm in d[0]:
                    continue
                if _g:
                    _push(notes, f"{static}: {var}[0].{_nm} 响应中不存在（该处有兜底 ⇒ 不算异常）")
                else:
                    _push(issues, f"{static}: 用 {var}[0].{_nm} 但 API 元素无此字段")
            continue
        if not isinstance(d, dict):
            continue
        ntested += 1
        if static not in tested_urls:
            tested_urls.append(static)
        if pa_fields is not None:
            # ★F-12 ② Promise.all 下标映射路径：字段已按「res[i] ↔ 数组元素下标」归好组
            #   （含别名变量 `var X = res[i]` 的字段）。判据与其它路径**完全一致**：
            #   必读位置（无 `||` 兜底）缺字段 ⇒ 异常；只在兜底位置出现的缺字段 ⇒ 记 note，
            #   既不算通过也不算异常（如实列出"这个字段实际不存在，只是页面有回退"）。
            for _via, _nm, _g in pa_fields:
                if _nm in UI_ONLY_FIELDS or _via in callback_vars or _nm in d:
                    continue
                if _g:
                    _push(notes, f"{static}: {_via}.{_nm} 响应中不存在（该处有 `||` 兜底 ⇒ 不算异常）")
                else:
                    _push(issues, f"{static}: 用 {_via}.{_nm} 但 API 无此字段")
            continue
        # 只在"有 || 兜底"的位置出现过的字段：页面自带回退 ⇒ 不算契约违约（如
        # `(rg.timing || rg).level`、`x.name || nameByCode[code]`）；必读位置的才算异常。
        if b.get("derived"):        # 目前无生产者；留作扩展点
            for dv in b["derived"]:
                g2, d2 = _field_refs(b.get("body", ""), dv)
                direct = direct - (g2 | d2)
        for fd in sorted(direct - guarded):
            if fd in UI_ONLY_FIELDS or var in callback_vars:
                continue
            if fd not in d:
                _push(issues, f"{static}: 用 {var}.{fd} 但 API 无此字段")
        # ★F-20 ⑨：**兜底位置**（`x.f || 默认` / `x.f ? a : b`）缺字段 ⇒ 与 Promise.all 路径
        #   **同一口径**：如实记"响应里没有这个字段，只是页面有回退"，既不算异常也不算通过。
        #   为什么补这条：控制页那 3 处键不匹配（`rg.level`/`tl.top`）正是"有兜底的读法"——
        #   旧实现只在 pa 路径记 note，**普通路径的同类缺字段被静默丢掉** ⇒ 覆盖看着很干净，
        #   实际"页面写了一个接口永远不给的字段"这件事没人报。判据没有放宽（缺字段仍是缺字段），
        #   只是把"兜底 ⇒ 不计异常"的结论也如实列出来。
        for fd in sorted(guarded - direct):
            if fd in UI_ONLY_FIELDS or var in callback_vars or fd in d:
                continue
            _push(notes, f"{static}: {var}.{fd} 响应中不存在（该处有 `||`/三元兜底 ⇒ 不算异常）")
    return {"issues": issues, "fname": os.path.basename(f), "skipped": skipped, "notes": notes,
            "writes": writes, "ncall": len(binds), "nfield": nfield, "ntested": ntested,
            "n_own": n_own, "n_layer": n_layer, "n_chrome": n_chrome, "urls": tested_urls,
            "page_map": pmap}


def main():
    pages = sys.argv[1:] or PAGES
    total, nskip, nnote, nwrite = 0, 0, 0, 0
    nfield_pages, n_own_pages, n_layer_pages, n_chrome_only = 0, 0, 0, 0
    n_v2 = n_legacy = 0
    for pg in pages:
        r = _check_page(pg)
        issues, fname, skipped, notes = r["issues"], r["fname"], r["skipped"], r["notes"]
        pm = r["page_map"]
        if PAGE_ROUTES.get(pg, (None, None, None))[2] == "v2":
            n_v2 += 1
        else:
            n_legacy += 1
        if r["nfield"]:
            nfield_pages += 1
            if r["n_own"]:
                n_own_pages += 1
            elif r["n_layer"]:
                n_layer_pages += 1
            else:
                n_chrome_only += 1
        if issues:
            print(f"{pg}: ⚠️ {len(issues)} 处（{fname}）")
            for i in issues[:8]:
                print(f"    {i}")
            if len(issues) > 8:
                print(f"    …（共 {len(issues)} 处，上面只列前 8）")
            total += len(issues)
        else:
            print(f"{pg}: ✅（{fname}）")
        # ★F-20 ①：**映射披露**——页名 → 实读文件 → 线上 URL（每页一行）。
        #   体检的到底是线上哪一页，必须一眼看得出（否则"✅"可能描述的是另一份文件）。
        print(f"    · 页面映射: {pg} → {pm['file']} → URL {pm['url']}"
              + (f"｜{pm['how']}" if pm["how"] else ""))
        # ★F-18 ⑤ / ★F-19 ①：如实披露**空覆盖**（✅ 只代表"没查出异常"），并把
        #   "本页零取数代码"（静态生成页）与"有取数但提取不到字段"分成两句——原因不同，
        #   修法也不同，混成一句就等于把工具缺口藏在页面缺口里。
        #   ★F-19 ⑫：有覆盖的页再按**来源强度**分档披露——本页自身取数 > 页面专用实时层
        #   （`<script data-page>` 按页特化）> 通用 chrome 脚本（nav_common 之类，判别力弱）。
        if r["nfield"]:
            print(f"    · 字段绑定 {r['nfield']} 条（已按响应实测）；实测端点 {len(r['urls'])} 个"
                  f"；来源：本页 {r['n_own']} / 页面专用实时层 {r['n_layer']} / 通用脚本 {r['n_chrome']}")
        elif r.get("nopage"):
            print("    ⚠ 覆盖提示: **找不到页面文件**（deck/<pg>*.html 与 ui_v2/pages/<pg>.html 都不存在）")
        elif r["ncall"] == 0:
            print("    ⚠ 覆盖提示: 本页**没有任何取数调用**（静态生成页）⇒ 无可校验字段，"
                  "✅ 仅表示「未发现异常」")
        else:
            print(f"    ⚠ 覆盖提示: 本页 {r['ncall']} 个取数调用但 **0 个字段绑定** "
                  f"—— ✅ 仅表示「未发现异常」，**不代表已校验**")
        for s in skipped:            # 如实列出"没能实测"的部分（不算异常，也不算通过）
            print(f"    ↷ 未实测: {s}")
            nskip += 1
        for s in notes:              # ★F-12 ②：Promise.all 路径的**字段存在性实测**结果
            print(f"    · 字段实测: {s}")   # （兜底位置缺字段 ⇒ 不是异常，但也如实报出来）
            nnote += 1
        for s in r["writes"]:        # ★F-19 ⑤：写语义端点——只读工具主动不测，单独成行
            print(f"    ⛔ 写语义(未测): {s}")
            nwrite += 1
    print(f"\n总异常: {total} 处｜未实测: {nskip} 条｜兜底缺字段: {nnote} 条"
          f"｜写语义未测: {nwrite} 条"
          f"｜有字段覆盖页: {nfield_pages}/{len(pages)}"
          f"（本页自身取数 {n_own_pages} 页 / 页面专用实时层 {n_layer_pages} 页"
          + (f" / **仅通用 chrome 脚本 {n_chrome_only} 页 ⇒ 判别力弱**" if n_chrome_only else "")
          + "）")
    # ★F-20：体检对象构成 + 旧页取代披露（"没查什么"也要写出来，不能静默丢页）
    # ·★2026-10-07 R9：把「旧 deck 页」拆成**冻结快照**与**真旧页**两个数——原来只报一个
    #   `n_legacy`，读者分不清「11 个是活的旧页」还是「11 个是 52 天没更新的快照」。
    _n_frozen_in_scope = sum(1 for _pg in PAGE_ROUTES if FROZEN.get(PAGE_ROUTES[_pg][0]))
    print(f"体检对象: 线上 v2 页 {n_v2} 个 / 冻结快照 {_n_frozen_in_scope} 个（data 停在 2026-07~08，不自更新；"
          f"清单共 {len(FROZEN)} 个，其余 {len(FROZEN) - _n_frozen_in_scope} 个未纳入本体检） / "
          f"仍在服务的真旧页 {n_legacy - _n_frozen_in_scope} 个"
          + "｜页面 URL 探测: 命中 %d/%d 个（只读 GET，静态页；不跟随 301）" % (len(_PAGE_HTTP), len(PAGE_ROUTES)))
    print(f"HTTP 实测构成: API GET {_HTTP_STATS['api_get']} 次（同 URL 复用 {_HTTP_STATS['api_cache']} 次）"
          f" + 页面探测 {_HTTP_STATS['page_get']} 次（去重后 {len(_PAGE_HTTP)} 个 URL）"
          f" ⇒ 合计 {_HTTP_STATS['api_get'] + _HTTP_STATS['page_get']} 次真实 GET")
    if SUPERSEDED:
        print("旧页取代披露（**不在体检范围**，其 URL 已 301 到 v2 页 ⇒ 旧文件不再下发）:")
        for k, v in SUPERSEDED.items():
            print(f"    - {k}: {v}")
    sys.exit(1 if total else 0)


if __name__ == "__main__":
    main()
