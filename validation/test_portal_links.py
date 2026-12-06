# -*- coding: utf-8 -*-
"""validation/test_portal_links.py — 门户页「数据链路」回归（2026-10-05 建）。

背景（一次真实回归）：
  用户要求「门户页面各板块检查校验数据链接的正确性，确保数据顺通」。
  本次查出并修掉两类真缺陷，本文件把两类都钉成断言，防复发：

  ★A 类 · 前端读错路径（门户 12 板块里 3 处）
    A1 `temp_zone` 在 `timing_dash` **顶层**（`d.timing.temp_zone`），不在 `timing` 子对象
       （`d.timing.timing.temp_zone`）——原页面只读后者 ⇒ ②市场择时 大分数块下方那行**永久空白**、
       ①摘要条退化成被截断的 reason 半句话。（与 2026-08-14「拥挤度」错位同型）
    A2 `style_state` 在外包快照缺失时恒为 `{"style":"未知"}`，而同一响应里 `d.timing.snapshot`
       已由本地兜底下发 `ind_breadth_60 / divergence_60` ⇒ 页面必须回落，否则显示"未知"。
    A3 平均股价口径被写死成「本地流通市值加权 + Σ(收盘价×流通股本)÷Σ(流通股本)」，
       而接口实际是 `local_rule='simple'` **等权算术平均**（26.92 vs 13.15，差一倍）⇒ 文实不符。
       ★另修：API 状态块写"最快 N 个"但列表是**按耗时降序**（自相矛盾）。

  ★B 类 · 后端漏锁 adjust（`daily_bar` 是「同一天 × 三种 adjust」宽表，PK = code+date+adjust）
    `factors/policy/timing_system.py` 的 3 处 `daily_bar` 查询没写 `adjust` ⇒ 分母含三档、
    分子只来自两档（`hfq` 无 preclose）⇒ 择时「宽度」`5130/16662(31%)=33.9` 应为 `2565/5554(46%)=50.8`、
    「情绪」`涨停 148 只(0.9%)` 应为 `74 只(1.3%)`。见 `docs/数据边界全量明细.md` 第 29 条。

  ★D 类 · 系统健康链（C 组之后加跑；两次用户报障后钉住）
    D1 `deck/live_api.py` 顶层 `_chain_cache` 被声明两次（决策链/因子链共用）⇒ dict.update 不删旧键
       ⇒ 调过 factor_chain 后 /api/live/chain 变成 961KB 的因子链、check_consistency 报"0 环节"。
    D2 `data/health_scan.py` 的 `_KNOWN` 漏「分钟因子 rank」⇒ 每晚假红。
    D3 文案外泄内部记号（`→ 0` 等）、以"健康扫描失败"开头、把 495 字命令塞给用户。
    D4 **（2026-10-06 补）** schtasks 标签语言：本机 schtasks 输出英文 `Next Run Time:`，而
       `deck/system_live.py` 两处解析只认中文 `下次运行时间:` ⇒ `_next_schedule()` 恒返回 []、
       门户「系统运行状态 · 下次计划运行」恒显示"暂无计划任务"（用户会误判"任务没装"，实际 24/28
       已注册 Ready），`_scheduled()` 则所有任务 next 恒为 "—"。D4 行为断言在进程内直调，不需要服务器。

运行（本文件自包含，**不依赖服务器**也能跑 A/B/D 组；服务器在跑时加跑 C 组端到端）：
    Set-Location D:\\DEEPSEEK\\DSHQuant
    & .\\.venv\\Scripts\\python.exe -X utf8 validation\\test_portal_links.py

退出码：全绿 0；任一组失败非 0。
"""
import json
import os
import re
import sqlite3
import sys
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
PORTAL = BASE / "ui_v2" / "pages" / "portal.html"
TIMING = BASE / "factors" / "policy" / "timing_system.py"
BARS = BASE / "data" / "cache" / "bars.db"
API = "http://127.0.0.1:8787"

FAILS = []
PASSES = []


def check(name, ok, detail=""):
    if ok:
        PASSES.append(name)
        print("  ✓ %s" % name)
    else:
        FAILS.append((name, detail))
        print("  ✗ %s  %s" % (name, detail))


def get(path, timeout=120):
    with urllib.request.urlopen(API + path, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def strip_js_comments(s):
    """去掉 JS 注释（/* */ 与 //）——「不得出现」类断言必须只看**活代码**，
    否则解释性注释里引用的旧实现会被误判为残留（本文件首版就踩了这个假阳性）。"""
    s = re.sub(r"/\*.*?\*/", " ", s, flags=re.S)
    s = re.sub(r"(?m)^\s*//.*$", " ", s)
    s = re.sub(r"(?m)\s//[^\n]*$", " ", s)
    return s


# ══════════════════════ A 组 · 前端路径与口径（静态，读文件）══════════════════════
def group_a():
    print("\nA 组 · 门户前端读的路径 / 口径（静态断言）")
    html = PORTAL.read_text(encoding="utf-8")
    code = strip_js_comments(html)          # 活代码（用于「不得出现」类断言）

    # A1 temp_zone 必须读 timing 顶层
    check("A1 temp_zone 读 `timing_dash` 顶层（tdz.temp_zone）",
          "tdz.temp_zone" in code,
          "portal.html 未出现 tdz.temp_zone ⇒ 温度分区会再次空白")
    check("A1 摘要条/择时块使用 tempTxt（不是裸 tm.temp_zone）",
          "tempTxt" in code and "stripEmoji(tm.temp_zone || '')" not in code,
          "仍用 tm.temp_zone 直接渲染")

    # A2 风格块回落 snapshot
    check("A2 风格块回落 d.timing.snapshot.ind_breadth_60",
          "snap.ind_breadth_60" in code, "缺 snapshot 回落 ⇒ 风格行恒显示'未知'")
    check("A2 风格块回落 d.timing.snapshot.divergence_60",
          "snap.divergence_60" in code, "缺分化回落")

    # A3 平均股价口径不写死错的公式/口径名
    check("A3 不再写死错的加权公式 Σ(不复权收盘价×流通股本)",
          "Σ(不复权收盘价×流通股本)" not in code,
          "口径公式仍硬编码在页面里（接口实际是等权算术平均）")
    check("A3 不再写死口径名「本地流通市值加权口径」",
          "本地流通市值加权口径" not in code, "口径名仍硬编码")
    check("A3 口径名取自接口 rules.label",
          ("d.rules && d.rules.label" in code) or ("rules.label" in code),
          "未消费 rules.label ⇒ 接口换口径时页面不会跟着变")
    check("A3 API 状态块不再自称「最快」（列表实为耗时降序）",
          "最快 ' + okEps.length" not in code and "最快 \" + okEps.length" not in code,
          "文案与排序口径矛盾")

    # 板块骨架齐全（12 个挂载点 + 2 个折叠区）
    for elid in ("summary-box", "timing-box", "traffic-light-box", "wufu-box", "kpi-box",
                 "rt-box", "avgp-box", "global-rot-box", "brief-box", "sys-box",
                 "api-box", "chain-box", "chain-cover"):
        check("骨架 id=%s 存在" % elid, ('id="%s"' % elid) in html, "缺该挂载点")

    # ★2026-10-06 用户要求：「API 接口状态」「系统运行状态」参照「数据决策链」改成可折叠（details/summary），
    #   关键是**收起时标题行仍显示动态 tag**（计划任务 N 项 / N/N 在线）⇒ 清爽但不丢状态
    _det = re.findall(r"<details[^>]*>(.*?)</details>", html, re.S)
    check("A4 折叠卡片共 3 张（决策链 + 系统运行状态 + API 接口状态）", len(_det) == 3,
          "实际 %d 张 details 卡片" % len(_det))
    for _bid, _tid in (("sys-box", "sys-tag"), ("api-box", "api-status-tag"), ("chain-box", "chain-tag")):
        _blk = [d for d in _det if ('id="%s"' % _bid) in d]
        _ok = bool(_blk) and bool(re.search(
            r'<summary[^>]*class="[^"]*card-sum[^"]*"[^>]*>(?:(?!</summary>).)*id="%s"' % _tid, _blk[0], re.S))
        check("A4 %s 折叠卡标题带动态 tag（%s）⇒ 收起仍显示状态" % (_bid, _tid), _ok,
              "未构成「标题 + 动态 tag」的折叠卡 ⇒ 收起会丢状态")
    check("A4 折叠卡默认收起（与「数据决策链」观感一致）",
          not re.search(r"<details[^>]*\sopen", html), "有折叠卡默认展开 ⇒ 与决策链观感不一致")
    check("A4 三张折叠卡共用 .card-sum 样式（同一套箭头/悬停）",
          html.count('class="card-sum"') == 3, "card-sum 出现 %d 次" % html.count('class="card-sum"'))

    # 页面只走 API，不直连库（AGENTS.md：禁止前端直连数据库）
    check("页面不出现 sqlite / .db 直连", ("sqlite" not in html.lower()) and (".db" not in html),
          "前端疑似直连数据库")


# ══════════════════════ B 组 · 后端 daily_bar 必须锁 adjust ══════════════════════
def group_b():
    print("\nB 组 · `daily_bar` 查询必须锁 `adjust`（静态断言）")
    src = TIMING.read_text(encoding="utf-8")
    # 抓每个含 daily_bar 的 SQL 片段（到下一个引号或 160 字符内）判断是否带 adjust
    hits = list(re.finditer(r"FROM daily_bar[\"'\s][^\"']{0,160}", src))
    check("timing_system.py 含 daily_bar 查询（自检：应 ≥3 处）", len(hits) >= 3,
          "只匹配到 %d 处，正则或文件结构变了" % len(hits))
    bad = [h.group(0)[:90] for h in hits if "adjust" not in h.group(0)]
    check("timing_system.py 每处 daily_bar 查询都带 adjust",
          not bad, "未锁 adjust 的查询：%s" % bad)

    # 活算对拍（离线可跑）：宽度维必须与 qfq distinct code 数一致
    con = sqlite3.connect("file:%s?mode=ro" % BARS.as_posix(), uri=True)
    cur = con.cursor()
    mx = cur.execute("SELECT MAX(date) FROM daily_bar WHERE adjust='qfq'").fetchone()[0]
    n_qfq = cur.execute("SELECT COUNT(*) FROM daily_bar WHERE date=? AND adjust='qfq'", (mx,)).fetchone()[0]
    n_all = cur.execute("SELECT COUNT(*) FROM daily_bar WHERE date=?", (mx,)).fetchone()[0]
    con.close()
    check("bars.db 当日行数 > qfq 行数（证明宽表假设成立）", n_all > n_qfq,
          "总 %d vs qfq %d" % (n_all, n_qfq))

    sys.path.insert(0, str(BASE))
    import factors.policy.timing_system as ts   # noqa: E402
    br = ts.breadth_score()
    m = re.search(r"上涨\s+(\d+)/(\d+)", br.get("note", ""))
    check("宽度维 note 解析出 up/n", bool(m), "note=%r" % br.get("note"))
    if m:
        n_used = int(m.group(2))
        check("宽度维分母 == 当日 qfq 行数（%d）" % n_qfq, n_used == n_qfq,
              "分母 %d ≠ qfq %d（疑似又混入其它 adjust）" % (n_used, n_qfq))
        check("宽度维分母 ≠ 三档总和（%d）" % n_all, n_used != n_all,
              "分母等于全表行数 ⇒ 未锁 adjust")
    check("宽度维返回 short 短结论（#351 契约）", bool(br.get("short")),
          "缺 short ⇒ 摘要条会退化成整段 note")


# ══════════════════════ C 组 · 端到端（需服务器在跑）══════════════════════════
def group_c():
    print("\nC 组 · 端到端（接口 → 页面要读的字段）")
    try:
        pd = get("/api/live/portal_dash")
    except Exception as e:
        print("  ⚠ 跳过：deck 未运行或不可达（%r）" % e)
        return

    tdz = pd.get("timing") or {}
    tm = tdz.get("timing") or {}
    check("C1 顶层 timing.temp_zone 有值", tdz.get("temp_zone") not in (None, "", "—"),
          "值=%r ⇒ 页面温度分区会空白" % tdz.get("temp_zone"))
    check("C1 timing.temp_hist 非空", bool(tdz.get("temp_hist")), "温度序列缺失")
    check("C1 timing.snapshot 有 ind_breadth_60/divergence_60",
          tdz.get("snapshot", {}).get("ind_breadth_60") is not None
          and tdz.get("snapshot", {}).get("divergence_60") is not None,
          "snapshot=%s" % json.dumps(tdz.get("snapshot") or {}, ensure_ascii=False)[:120])

    # 宽度维 note 的分母必须等于**该产物数据日**的 qfq 行数（端到端把 B 组结论穿透到接口）
    #   ★2026-10-10 修（C1 长期红）：原实现把 note 分母与"bars.db 最新 qfq 日"（=今日）硬比，
    #   而面板读的是 `output/timing_system_*.json` 最新一件（其 `date` 可能是上一交易日）⇒
    #   实测被报成"分母差 1"（`上涨 1697/5552` vs 今日 qfq 5553），两值本就是**两天的行数**，
    #   而真正的病灶（面板在展示旧交易日的宽度）反而不点名。现拆成两条、都不放宽：
    #     ① 同日自洽：note 分母 == 该产物 date 的 qfq 行数（防 2026-10-05 那次三档 adjust 混算）；
    #     ② 新鲜度：产物 date == bars.db 最新 qfq 日（防"今日市场 59% 涨多跌少、面板仍显示
    #        昨日 31% 普跌"这类用户可见的陈旧数据）。
    note = ((tm.get("dims") or {}).get("宽度") or {}).get("note", "")
    art_date = str(tm.get("date") or "")
    m = re.search(r"上涨\s+(\d+)/(\d+)", note)
    if m:
        try:
            con = sqlite3.connect("file:%s?mode=ro" % BARS.as_posix(), uri=True)
            mx = con.execute("SELECT MAX(date) FROM daily_bar WHERE adjust='qfq'").fetchone()[0]
            n_art = con.execute("SELECT COUNT(*) FROM daily_bar WHERE date=? AND adjust='qfq'",
                                (art_date,)).fetchone()[0]
            con.close()
            check("C1 接口 width note 分母 == 该产物数据日（%s）的 qfq 行数" % (art_date or "?"),
                  bool(art_date) and int(m.group(2)) == n_art,
                  "note=%r 分母=%s vs %s 的 qfq=%d" % (note, m.group(2), art_date or "?", n_art))
            check("C1 择时产物数据日 == bars.db 最新 qfq 日（★新鲜度：面板不得展示旧交易日的宽度）",
                  art_date == mx,
                  "产物 date=%s vs bars.db MAX(qfq)=%s（最新件 output/timing_system_*.json）"
                  % (art_date or "?", mx))
        except Exception as e:
            print("  ⚠ 对拍跳过：%r" % e)
    else:
        check("C1 接口 width note 可解析", False, "note=%r" % note)

    # 各板块数据源字段齐备
    for label, path, obj in (
        ("数据日 data_date", "data_date", pd),
        ("api_health", "api_health", pd),
        ("brief.items", "brief.items", pd),
        ("chain.chain", "chain.chain", pd),
        ("pools.opp_pool", "pools.opp_pool", pd),
        ("kpi_series.opp", "kpi_series.opp", pd),
        ("traffic_light.state", "traffic_light.state", pd),
        ("global_rotation.a_share_weak", "global_rotation.a_share_weak", pd),
        ("next_schedule", "next_schedule", pd),
    ):
        cur_v = obj
        ok = True
        for p in path.split("."):
            if not isinstance(cur_v, dict) or p not in cur_v:
                ok = False
                break
            cur_v = cur_v[p]
        check("C1 %s 非空" % label, ok and cur_v not in (None, "", [], {}), "值=%r" % (cur_v,))

    for label, ep, keys in (
        ("五福轮动", "/api/live/wufu_rotation", ["assets", "coverage", "date"]),
        ("实时行情", "/api/live/realtime", ["up", "down", "n_stocks", "limit_up"]),
        ("平均股价", "/api/live/avg_price", ["series", "overview", "metric", "rules"]),
        ("接口自探测", "/api/live/endpoints", ["ok_count", "total", "endpoints"]),
    ):
        try:
            d = get(ep)
        except Exception as e:
            check("C1 %s 可达" % label, False, "%r" % e)
            continue
        miss = [k for k in keys if d.get(k) in (None, "", [], {})]
        check("C1 %s 字段齐备" % label, not miss, "缺 %s" % miss)


def group_d():
    """D 组 · 门户「系统健康」这条链的回归（2026-10-05 用户报障那条红字）。

    报障原文：「系统健康：健康扫描失败（陈旧 57.8h · 2026-10-03 09:55:26 扫描，当前复跑未复现）
    API /api/live/calendar 0」。查下去是**三个叠加的缺陷**，逐个钉住：
      D1 缓存重名 —— `deck/live_api.py` 顶层把 `_chain_cache` **声明两次**
         （第 98 行决策链 / 因子链段各一次）⇒ 两接口共用一个 dict，互相污染；
         实测调用 `factor_chain` 之后 `/api/live/chain` 会返回 **961,833 B 的因子链报告**。
         连带后果：`check_consistency` 第 5 项报「决策链 0 环节」⇒ 门户红字。
      D2 假红白名单 —— `data/health_scan.py` 的 `_KNOWN` 漏了「分钟因子 rank」，
         而 `check_consistency.py` 第 13 项自己写明该项**不计 fail**（只 print、不影响退出码）
         ⇒ 该 ⚠️ 行被当成真实不一致，把 consistency 压成 ❌。
      D3 文案外泄 —— 不良串是内部记号（`API <path> → <HTTP码>`，码 0 = 无响应），
         且以「健康扫描失败」开头，而同报告里页面/API 全绿 ⇒ 措辞比事实严重。
    """
    print("\nD 组 · 门户「系统健康」链路（缓存重名 / 假红白名单 / 文案）")
    import ast
    from collections import defaultdict

    # ── D1 静态：live_api 顶层不得有重名赋值 ──
    la = BASE / "deck" / "live_api.py"
    src = la.read_text(encoding="utf-8")
    tree = ast.parse(src)
    names = defaultdict(list)
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    names[t.id].append(node.lineno)
    dup = {k: v for k, v in names.items() if len(v) > 1}
    check("D1 live_api.py 顶层无重名赋值（防缓存互相污染）", not dup,
          "重名：%s" % {k: v for k, v in list(dup.items())[:5]})
    check("D1 决策链缓存仍叫 `_chain_cache`", "_chain_cache = " in src, "决策链缓存被改名")
    check("D1 因子链缓存已独立命名 `_fchain_cache`", "_fchain_cache" in src,
          "因子链仍在复用 _chain_cache ⇒ 会再次污染决策链接口")
    check("D1 `_chain_raw()` 用 `_fchain_cache` 读写",
          "_fchain_cache[\"data\"]" in src and "_fchain_cache.update(" in src,
          "_chain_raw 未改用独立缓存")

    # ── D2 静态：health_scan 白名单须含「分钟因子 rank」 ──
    hs = (BASE / "data" / "health_scan.py").read_text(encoding="utf-8")
    check("D2 health_scan 的 _KNOWN 含「分钟因子 rank」（该项在 check_consistency 里不计 fail）",
          "分钟因子 rank" in hs, "白名单漏项 ⇒ 每晚假红，门户长期挂红字")
    cc = (BASE / "data" / "check_consistency.py").read_text(encoding="utf-8")
    check("D2 check_consistency 仍把该项声明为「不计 fail」", "不计 fail" in cc,
          "上游语义变了，白名单需重新评估")

    # ── D3 静态：文案不得再外泄内部记号 ──
    check("D3 live_brief 不再以「健康扫描失败」开头（改为先报通过面）",
          'f"健康扫描失败：{_bad0}' not in src and '"健康扫描失败：' not in src,
          "旧文案仍在")
    check("D3 通过面计数由公共实现给出（页面/API 计数）",
          "页面 %s/%s · API %s/%s" in src and src.count("_health_bad_text(hs)") == 2,
          "未带通过计数，或两处未共用实现（★2026-10-06：各写一遍曾导致只修一处）")

    # ── D3 行为（合成报告：不依赖"当前扫描是红是绿"，红路径也必须被覆盖）──
    try:
        import importlib
        if str(BASE) not in sys.path:
            sys.path.insert(0, str(BASE))
        _la = importlib.import_module("deck.live_api")
        _hint = _la._sched_fix_hint()
        _done, _items, _tail = _la._health_bad_text({
            "pages": {"ok": 37, "n": 37}, "apis": {"ok": 38, "n": 38},
            "bad": ["计划任务: LWQuant-A(缺失),LWQuant-B(缺失),LWQuant-C(缺失),LWQuant-D(缺失)",
                    "API /api/live/x → 0",
                    "一致性: 决策链 0 环节"]})
        _m = "；".join(_items) + _tail
        check("D3 合成报告：任务条目前 2 名 + 计数", "4 项未注册" in _m and "LWQuant-A" in _m and "LWQuant-B" in _m,
              "_m=%r" % _m[:140])
        check("D3 合成报告：修复动作前置（门户 2 行截断不吞动作）", _items[0].startswith("修复："),
              "items[0]=%r" % _items[0][:80])
        check("D3 合成报告：修复提示来自配置（代码不写死提示语）", bool(_hint) and _hint in _m,
              "hint=%r _m=%r" % (_hint, _m[:140]))
        check("D3 合成报告：内部记号被翻译（→ 0 = 无响应）", "→ 0" not in _m and "无响应" in _m,
              "_m=%r" % _m[:140])
        check("D3 合成报告：最多列 2 条 + 其余给条数", len(_items) <= 2 and "另有 1 项" in _tail,
              "items=%d tail=%r" % (len(_items), _tail))
    except Exception as _e:
        check("D3 合成报告路径可跑", False, repr(_e))

    # ── D4 schtasks 标签语言（★2026-10-06：门户「下次计划运行」恒显示"暂无计划任务"的真根因）──
    #   本机 `cmd /c chcp` = 936（简体中文），但 schtasks 实际输出**英文标签** `Next Run Time:`
    #   ⇒ 只认中文 `下次运行时间:` 的两处解析全部落空 ⇒ next_schedule 恒为 []。
    sl = (BASE / "deck" / "system_live.py").read_text(encoding="utf-8")
    bad_lines = [ln.strip() for ln in sl.splitlines()
                 if "search" in ln and "下次运行时间:" in ln and "_SCHED_NEXT_RE" not in ln]
    check("D4 两处解析均用双语 `_SCHED_NEXT_RE.search`（无残留中文-only 正则）",
          not bad_lines and sl.count("_SCHED_NEXT_RE.search(") == 2,
          "残留=%s / 使用点=%d" % (bad_lines[:2], sl.count("_SCHED_NEXT_RE.search(")))
    check("D4 `_SCHED_NEXT_RE` 同时接受中英标签",
          "_SCHED_NEXT_RE" in sl and "Next Run Time" in sl and "下次运行时间" in sl,
          "双语标签缺失（本机实测 schtasks 输出英文标签）")
    check("D4 `_next_schedule()` 结果按 mins_left 排序",
          'out.sort(key=lambda r: (r.get("mins_left") is None' in sl,
          "未排序 ⇒ 卡片叫「下次计划运行」却可能显示最晚的 5 个")
    check("D4 门户对切片外的任务给出条数（不再静默丢 17 项）",
          "nsMore" in PORTAL.read_text(encoding="utf-8") and "项已注册" in PORTAL.read_text(encoding="utf-8"),
          "nsMore 未加")

    # D4 行为（进程内直调，不依赖服务器）
    try:
        import importlib
        if str(BASE) not in sys.path:
            sys.path.insert(0, str(BASE))
        slm = importlib.import_module("deck.system_live")
        pat = slm._SCHED_NEXT_RE
        check("D4 正则命中英文标签", bool(pat.search("Next Run Time: 2026/10/6 18:30:00")),
              "英文标签未命中")
        check("D4 正则命中中文标签", bool(pat.search("下次运行时间: 2026/10/6 18:30:00")),
              "中文标签未命中")
        _probe = slm._sched_probe()
        if _probe:
            print("  ⚠ D4 调度器探测不可用（%s），行为断言降级为仅正则" % _probe[:40])
        else:
            ns = slm._next_schedule()
            check("D4 next_schedule 非空（修前恒为 []）", len(ns) >= 1, "条数=%d" % len(ns))
            rxt = re.compile(r"\d{4}[/-]\d{1,2}[/-]\d{1,2} \d{1,2}:\d{2}")
            ts = [r for r in ns if isinstance(r.get("mins_left"), int) and rxt.search(str(r.get("next") or ""))]
            check("D4 ≥8 条带真实时间与数值型 mins_left", len(ts) >= 8, "只有 %d 条：%s"
                  % (len(ts), [r.get("next") for r in ns[:3]]))
            mins = [r["mins_left"] for r in ns if isinstance(r.get("mins_left"), int)]
            check("D4 mins_left 升序（排序生效）", mins == sorted(mins), "前 5=%s" % mins[:5])
            names = {r.get("name") for r in ns}
            unknown = [n for n in names if n not in {t[0] for t in slm.SCHEDULED_TASKS}]
            check("D4 列表条目全部来自 SCHEDULED_TASKS（无幽灵任务）", not unknown, "多出=%s" % unknown)
            reg = slm._scheduled()
            real = [v for v in reg.values()
                    if not v.get("unavailable") and v.get("next") not in ("—",)]
            check("D4 `_scheduled()` 的 next 不再清一色「—」", len(real) >= 8,
                  "真实条数=%d（修前 0）" % len(real))
    except Exception as e:
        print("  ⚠ D4 模块行为跳过：%r" % e)


def group_d5():
    """D5 ·★2026-10-07 R1：门户「下次计划运行」必须披露**不会跑**的任务。

    缺陷（本机实测）：Disabled 任务的 `Next Run Time` 恒为 `N/A` ⇒ 旧 `_next_schedule()`
    在 `len(parts) >= 5` 不成立时静默 `continue`，门户把**被禁用的任务**算成不存在：
    注册表 29 条 / 机器 28 条 / 门户只显示 22 条，而 `LWQuant-DevDriver`（实测 Disabled，
    熔断后从未恢复启用）与 `LWQuant-EtfMap`（注册表里有、机器上从未装上）**全程不可见**。
    """
    html = PORTAL.read_text(encoding="utf-8")
    sl_path = BASE / "deck" / "system_live.py"
    src = sl_path.read_text(encoding="utf-8")
    check("D5 后端识别任务状态字段（_SCHED_STATUS_RE 中英双语）",
          "_SCHED_STATUS_RE" in src, "未定义")
    check("D5 后端给不运行任务打 disabled 标记（而非丢弃）",
          '"disabled": True' in src, "未打标")
    check("D5 后端暴露 sched_drift（注册表 vs 机器实况）",
          "def _sched_drift" in src, "未定义")
    check("D5 门户按 runningN 计「待跑」并单独列「不运行」",
          ("项不运行" in html) and ("var runningN = ns.filter" in html), "门户未披露")
    check("D5 门户把不运行任务的**名字**写出来（不只剩一个数字）",
          "不运行：" in html and "off_reason" in html, "只有数字没有名字")
    check("D5 门户不再把 disabled 行渲染成空行",
          "if (s.disabled) {" in html, "未处理 disabled 分支")
    _decl = html.find("var offNames = ns.filter")
    _use = html.find("var offHtml = offNames.length")
    check("D5 变量先声明后使用（offNames 声明早于 offHtml 使用，防 TDZ 复活）",
          0 <= _decl < _use, "decl=%d use=%d" % (_decl, _use))
    # 端到端（需服务器 + 本机 Edge）：渲染后 DOM 必须真的出现「不运行」那一行
    try:
        import subprocess as _sp
        _edge = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
        if not os.path.exists(_edge):
            print("  ⚠ D5 端到端跳过：未找到 Edge")
            return
        if urllib.request.urlopen(API + "/api/live/brief", timeout=5).status != 200:
            raise RuntimeError("deck 未响应")
        _cp = _sp.run([_edge, "--headless=new", "--disable-gpu", "--virtual-time-budget=9000",
                       "--dump-dom", API.replace("/api/live/brief", "/")],
                      capture_output=True, timeout=120)
        _dom = _cp.stdout.decode("utf-8", errors="ignore")
        # ⚠ 不能拿 `TypeError:` / `运行状态加载失败` 扫**整份 DOM**：`<script>`/`<style>` 的源码
        #   文本也在 dump 里，而本页 catch 分支与注释里就写着这些字面量（实测假阳性）。
        #   （strip `<script>` 也不可靠：脚本内含 `</script>` 字面量，正则会被提前截断。）
        #   ⇒ 只对**渲染出来的那个元素**做断言：`#sys-box` 的 innerHTML 必须是成功分支的内容。
        #   本文件首改时正是这里整块渲染成「运行状态加载失败：TypeError…」（被本断言抓住）。
        _sb = re.search(r'id="sys-box"[^>]*>([\s\S]*?)(?=id="api-box"|</div>\s*<div[^>]*id=)', _dom)
        _sb_html = _sb.group(1) if _sb else ""
        check("D5 #sys-box 渲染成功（含「下次计划运行」且无「加载失败」）",
              ("下次计划运行" in _sb_html) and ("加载失败" not in _sb_html),
              "sys-box 渲染文本=%r" % re.sub(r"\s+", " ", _sb_html)[:100])
        _txt = re.sub(r"<[^>]+>", " ", _dom)
        check("D5 渲染后标题 tag 含「项待跑」与「项不运行」",
              ("项待跑" in _txt) and ("项不运行" in _txt), "tag 未披露")
        check("D5 渲染后「不运行」行含任务名（非空 disclosure）",
              bool(re.search(r"不运行：[^<]{0,200}", _txt)), "名字缺失")
    except Exception as e:
        print("  ⚠ D5 端到端跳过：%r" % e)

    # ── 端到端（需服务器）──
    try:
        # D1 行为：chain → factor_chain → chain 三步都必须还是决策链
        sizes = []
        for path in ("/api/live/chain", "/api/live/factor_chain", "/api/live/chain"):
            d = get(path)
            sizes.append((path, d, len(d.get("chain") or []) if isinstance(d.get("chain"), list) else None))
        last = sizes[-1][1]
        check("D1 调过 factor_chain 后 /api/live/chain 仍是决策链（含 chain 数组、非 stages）",
              isinstance(last.get("chain"), list) and "stages" not in last,
              "第三步返回 keys=%s（又污染了）" % sorted(last.keys())[:6])
        check("D1 决策链环节数 ≥ 10", (sizes[-1][2] or 0) >= 10,
              "只有 %s 环节" % sizes[-1][2])

        # D3 行为：门户「系统健康」文案
        b = get("/api/live/brief")
        msg = ""
        for it in b.get("items") or []:
            if it.get("cat") == "系统健康":
                msg = it.get("msg") or ""
        check("D3 系统健康条目存在", bool(msg), "没有该条目（扫描报告缺失？）")
        check("D3 文案不含内部记号「→ 0」", "→ 0" not in msg, "msg=%r" % msg[:120])
        check("D3 文案不含「当前复跑未复现」这类读者无解的话", "复跑未复现" not in msg,
              "msg=%r" % msg[:120])
        if "扫描未全过" in msg:
            check("D3 未全过时带通过面计数（页面/API 计数）", "页面 " in msg and "API " in msg,
                  "msg=%r" % msg[:120])
            # ★2026-10-06：通过面计数挪到句尾、修复动作前置——但计数仍须在（诚实报严重程度）
            check("D3 未全过时计划任务项动作前置", ("修复：" not in msg)
                  or (msg.index("修复：") < msg.index("扫描未全过")), "msg=%r" % msg[:120])
        check("D3 文案长度可控（≤200 字，避免又变成字墙）", len(msg) <= 200,
              "长度 %d" % len(msg))
    except Exception as e:
        print("  ⚠ D 组端到端跳过：%r" % e)


def group_d6():
    """D6 ·★2026-11-29 五福轮动「涨红跌绿」（A 股惯例）。

    缺陷（业主截图）：原实现 `mom >= 0 ? '#4ade80' : '#eb5757'` 两处错 ——
      ① 涨=绿、跌=红，与全站（`app.css` 注释、`.pt-kpi`、`R.color`）相反；
      ② 颜色取**动量**符号、却同时染「近20日涨幅」列 ⇒ 9 只动量全为负时，
         +1.8% / +2.4% 也被染成红色，整块红成一片（看不出谁在涨）。
    修法：涨幅列跟 `ret20`、动量条/动量值跟 `mom_ann`，各自按自身符号上色。
    断言用**渲染后的 DOM**（数据无关）：涨幅符号↔颜色、动量符号↔颜色、条色==动量色。
    """
    html = PORTAL.read_text(encoding="utf-8")
    check("D6 门户 wufu 不再出现「mom >= 0 ? '#4ade80'」反色写法",
          "mom >= 0 ? '#4ade80'" not in html)
    check("D6 门户 wufu 涨幅列按 ret20 上色（pctCol）", "var pctCol" in html)

    try:
        import subprocess as _sp
        _edge = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
        if not os.path.exists(_edge):
            print("  ⚠ D6 端到端跳过：未找到 Edge")
            return
        if urllib.request.urlopen(API + "/api/live/wufu_rotation", timeout=8).status != 200:
            raise RuntimeError("wufu 接口未响应")
        _cp = _sp.run([_edge, "--headless=new", "--disable-gpu", "--virtual-time-budget=9000",
                       "--dump-dom", API + "/"], capture_output=True, timeout=120)
        _dom = _cp.stdout.decode("utf-8", errors="ignore")
        rows = []
        for ch in _dom.split('class="wf-row"')[1:]:
            pc = re.search(r'class="wf-pct" style="color:var\(--(red|green|muted)\)">([^<]*)<', ch)
            if not pc:
                continue
            bc = re.search(r'class="wf-bar"><i style="[^"]*background:var\(--(red|green|muted)\)', ch)
            mc = re.search(r'class="wf-tag" style="[^"]*color:var\(--(red|green|muted)\)">([^<]*)<', ch)
            rows.append({"pct": pc.group(2).strip(), "pct_col": pc.group(1),
                         "bar_col": bc.group(1) if bc else "?",
                         "mom": mc.group(2).strip() if mc else "",
                         "mom_col": mc.group(1) if mc else "?"})
        pct_bad, mom_bad = [], []
        for r in rows:
            if r["pct"] in ("—", ""):
                continue   # 待补齐行（无数据）不上色，允许 muted
            want = "green" if r["pct"].startswith("-") else "red"
            if r["pct_col"] != want:
                pct_bad.append((r["pct"], r["pct_col"]))
            if r["mom"] and not r["mom"].startswith("—"):
                mwant = "green" if r["mom"].startswith("-") else "red"
                if r["mom_col"] != mwant or r["bar_col"] != mwant:
                    mom_bad.append((r["mom"], r["mom_col"], r["bar_col"]))
        check("D6 五福轮动 %d 行：涨幅列涨红跌绿" % len(rows),
              bool(rows) and not pct_bad, "反例=%r（应为 正=red / 负=green）" % pct_bad[:5])
        check("D6 五福轮动：动量值/动量条与动量同号（正=red / 负=green）",
              bool(rows) and not mom_bad, "反例=%r" % mom_bad[:5])
    except Exception as e:
        print("  ⚠ D6 端到端跳过：%r" % e)


def main():
    print("门户数据链路回归 · %s" % PORTAL.name)
    group_a()
    group_b()
    group_c()
    group_d()
    group_d5()
    group_d6()
    print("\n" + "═" * 64)
    print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
    for n, d in FAILS:
        print("  ✗ %s  %s" % (n, d))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
