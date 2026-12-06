# -*- coding: utf-8 -*-
"""validation/test_data_page_semantics.py — 「数据」页跨 Tab 口径守卫（★R340，2026-10-10）

复跑：
    .venv\\Scripts\\python.exe -X utf8 validation/test_data_page_semantics.py
    # rc=0 全绿；任何一组红都会 sys.exit(1)

为什么有本文件
--------------
2026-10-10 全页审计（业主任务：「检查『数据』各项功能，对存在的缺陷进行修复优化」）发现
**同一份"上游按规矩没数据"的语义在页面里有 5 处判定**，而修复前只有 3 处做对：

    判定点                     修复前                        修复后
    runState()  :287           ✔ explained 优先               ✔（未动）
    issueOf()   :329           ✔ explained 优先               ✔（未动）
    counts()    :460           ✔ 单列 nonew、不进告警          ✔（未动）
    healthOf()  :845           ✘ explained 空响应 → bad       ✔（R340 新增）
    badArr 分区 :948           ✘ explained 空响应 → 失败区     ✔（R340 新增）

实测代价（`_tmp/datacheck/verify.txt`，2026-10-10 20:11）：`minute_bar`（status=ok /
empty / explained「无需回填（近期交易日已被供应商与回填库覆盖）」）一个域把 **14 个数据源**
一起染成「有失败/空响应」（旧口径 20 个源 → 新口径 6 个），质量页「失败 / 空响应」区
4 条 → 3 条。

同类跨端缺陷还有三处（都在「任务」页 / 因子页），本文件与 `test_task_console_config.py` 的
D16–D18 一起钉住：

    F1 「任务」页：宽限期内（`missed_slots()==0`、state=未到点）仍写「本日到点没跑（N 个时点）」
    F2 「任务」页：计划任务回读「今天跑过但失败」被算成「已完成 100%」
    F3 「任务」页：`stale` 用固定 2h 窗口 ⇒ 日更任务整晚挂 ⚠（实测 18/30 行，修复后 11/30）
    F4 「因子实战库」：`liveAllNull` 只看 `live_metric`，而警告文案写的是
       「live_metric 全为 null / live_eff 全为 0」⇒ live_w=0、600 行 live_eff 全 0 时警告被吞

分组
----
A 反证：`api_problems()` / `page_problems()` / `js_syntax_problems()` 必须能检出**人为篡改**
        （否则 B/C 组只是给自己盖章）。
B 语法：`ui_v2/pages/*.html` 的**全部内联脚本**必须能被真 V8 编译（`new Function(src)`，
        py-mini-racer）。本机没有 node，这是唯一可自动化的 JS 语法闸门。
C 接线：R340 的五处修复必须**在源码里以内容指纹形式存在**（不是关键词组合），
        且旧模式（回归会写回来的那种）必须**不存在**。
D 同源：`f.explained && (f.empty || f.no_op)` 这一条判据必须在**全部 5 个判定点**出现
        （新增判定点忘了带它 = 业主又看到一处假故障）。

依赖：`py-mini-racer`（本机 `.venv` 已装）。缺失即判 FAIL 并给出安装提示 —— 不静默跳过，
      否则「语法闸门」会变成一句空话。
"""
import json
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
API = BASE / "deck" / "live_api.py"
PAGE = BASE / "ui_v2" / "pages" / "data.html"
PAGES_DIR = BASE / "ui_v2" / "pages"

# 「上游按规矩没数据」的唯一判据（5 个判定点必须逐字相同）
EXPLAINED_PRED = "f.explained && (f.empty || f.no_op)"
EXPLAINED_SITES = 5

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print("  %s %s%s" % ("OK  " if ok else " XX ", name, ("  — " + detail) if detail else ""))


# ── A 组用的纯函数（真文件与篡改副本共用） ────────────────────────────────────
def api_problems(src: str) -> list:
    """`deck/live_api.py::live_task_console` 的 R340 不变量（空 = 干净）。"""
    p = []
    if "os_failed = bool(os_ran_today and os_code is not None" not in src:
        p.append("缺 os_failed 判定（回读失败会被算成已完成）")
    if "done_total = max(done, 1 if (os_ran_today and not os_failed) else 0)" not in src:
        p.append("done_total 未排除回读失败（F2 会复发）")
    if "max(done, 1 if os_ran_today else 0)" in src:
        p.append("★旧模式复活：max(done, 1 if os_ran_today else 0)（不区分成功/失败）")
    if "if missed and _ts.missed_slots(sc, now, grace) <= 0:" not in src:
        p.append("缺 missed 的宽限期门控（F1：未到点却说『到点没跑』）")
    if "failed_for_text = failed + (1 if os_failed else 0)" not in src:
        p.append("missed_text 未计入回读失败（跑过但失败会被说成没跑）")
    if ("if last_ts and due > 0 and not disabled and not running and missed > 0:"
            not in src):
        p.append("stale 未与 missed 同尺（F3：日更任务整晚挂 ⚠）")
    # ★2026-10-13 R344（业主报障「18:22:15 任务被终止（rc=1073807364）… 日志末行：Deck 守护: 健康」）：
    #   机器睡眠/关机时系统会以 0x40010004 收回进程 ⇒ 这类 rc 必须与"任务自身失败"分开说，
    #   否则页面又把"系统把我杀了"渲染成"任务失败 + 日志末行"。
    if "last_interrupt = bool((not last_ok) and _tr.is_interrupt(last_rc))" not in src:
        p.append("缺外部中断判定（★R344：系统收回进程会再被说成任务失败）")
    return p


def page_problems(src: str) -> list:
    """`ui_v2/pages/data.html` 的 R340 不变量（空 = 干净）。"""
    p = []
    if "!rk.some(function (x) { return x.live_eff > 0; })" not in src:
        p.append("liveAllNull 未覆盖『live_eff 全为 0』（F4：融合警告被吞）")
    if "seen.nonew" not in src:
        p.append("healthOf 未给『无新增（预期）』单独一档（F5：真源被染红）")
    if "nonewArr" not in src:
        p.append("质量页未把『无新增（预期）』移出失败分区（F5）")
    if "无新增（预期）（" not in src:
        p.append("质量页缺『无新增（预期）』分区标题")
    # 顺序：healthOf 里 explained 判定必须**先于** bad 判定（否则先归 bad 再也没机会纠正）
    i_h = src.find("function healthOf")
    if i_h < 0:
        p.append("找不到 healthOf")
    else:
        seg = src[i_h:i_h + 2600]
        i_exp = seg.find(EXPLAINED_PRED)
        i_bad = seg.find("seen.bad++")
        if i_exp < 0:
            p.append("healthOf 内缺 explained 优先判定")
        elif i_bad >= 0 and i_exp > i_bad:
            p.append("healthOf 顺序错：bad 判定先于 explained 判定")
    # 同源：五个判定点都要带同一条判据
    if src.count(EXPLAINED_PRED) < EXPLAINED_SITES:
        p.append("『%s』只出现 %d 次（应 >= %d 个判定点）"
                 % (EXPLAINED_PRED, src.count(EXPLAINED_PRED), EXPLAINED_SITES))
    return p


SCRIPT_RE = re.compile(r"(?is)<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>")


def inline_scripts(path: Path) -> list:
    return [b for b in SCRIPT_RE.findall(path.read_text(encoding="utf-8", errors="ignore"))
            if b.strip()]


def js_syntax_problems(paths) -> list:
    """用真 V8 编译每个内联脚本（`new Function(src)` 只编译不执行）。返回问题清单。"""
    try:
        from py_mini_racer import MiniRacer                          # noqa: N813
    except Exception as e:                                           # noqa: BLE001
        return ["py_mini_racer 不可用（pip install py-mini-racer）：%s" % e]
    ctx = MiniRacer()
    p, n = [], 0
    for path in paths:
        for i, body in enumerate(inline_scripts(path)):
            n += 1
            try:
                ctx.eval("new Function(%s)" % json.dumps(body))
            except Exception as e:                                    # noqa: BLE001
                p.append("%s 第 %d 块：%s" % (path.name, i, str(e)[:160].replace("\n", " ")))
    if not n:
        p.append("没抓到任何内联脚本（选择器或页面结构变了）")
    return p


def main() -> int:
    api_src = API.read_text(encoding="utf-8", errors="ignore")
    page_src = PAGE.read_text(encoding="utf-8", errors="ignore")

    # ── A 组：反证（检查必须有判别力） ────────────────────────────────────────
    print("\n── A 组：反证 ──")
    tamper_api = api_src.replace(
        "done_total = max(done, 1 if (os_ran_today and not os_failed) else 0)",
        "done_total = max(done, 1 if os_ran_today else 0)")
    check("A1 把 F2 的修法改回旧式 ⇒ api_problems 必须报错",
          bool(api_problems(tamper_api)) and not api_problems(api_src),
          "篡改后=%s" % api_problems(tamper_api)[:1])
    tamper_api2 = api_src.replace(
        "if last_ts and due > 0 and not disabled and not running and missed > 0:",
        "if last_ts and due > 0 and not disabled and not running:")
    check("A2 把 F3 的 stale 门控改回旧式 ⇒ api_problems 必须报错",
          bool(api_problems(tamper_api2)),
          "篡改后=%s" % api_problems(tamper_api2)[:1])
    tamper_page = page_src.replace(
        "!rk.some(function (x) { return x.live_eff > 0; })", "")
    check("A3 抽掉 F4 的 live_eff 条件 ⇒ page_problems 必须报错",
          bool(page_problems(tamper_page)) and not page_problems(page_src),
          "篡改后=%s" % page_problems(tamper_page)[:1])
    tamper_order = page_src.replace(
        "if (f.explained && (f.empty || f.no_op)) { seen.nonew++; return; }",
        "if (false) { seen.nonew++; return; }", 1)
    check("A4 抽掉 healthOf 的 explained 优先判定 ⇒ page_problems 必须报错",
          bool(page_problems(tamper_order)),
          "篡改后=%s" % page_problems(tamper_order)[:1])
    tmp_probe = BASE / "_tmp" / "datacheck" / "_js_tamper_probe.html"
    tmp_probe.parent.mkdir(parents=True, exist_ok=True)
    tmp_probe.write_text("<script>(function(){ function broken( { return 1 } })();</script>",
                         encoding="utf-8")
    problems_broken = js_syntax_problems([tmp_probe])
    tmp_probe.unlink(missing_ok=True)
    check("A5 JS 语法闸门对人为写坏的内联脚本必须报错（否则 B 组无判别力）",
          bool(problems_broken), "%s" % problems_broken[:1])

    # ── B 组：全部页面的内联脚本必须能被真 V8 编译 ──────────────────────────
    print("\n── B 组：内联 JS 语法（真 V8 编译） ──")
    pages = sorted(PAGES_DIR.glob("*.html"))
    js_p = js_syntax_problems(pages)
    check("B1 ui_v2/pages/*.html 全部内联脚本可编译（%d 个页面）" % len(pages),
          not js_p, "；".join(js_p[:3]))
    check("B2 data.html 至少含 1 块内联脚本（否则 B1 是空跑）",
          len(inline_scripts(PAGE)) >= 1, "块数=%d" % len(inline_scripts(PAGE)))

    # ── C 组：R340 五处修复的接线 ────────────────────────────────────────────
    print("\n── C 组：R340 接线（内容指纹） ──")
    pa, pp = api_problems(api_src), page_problems(page_src)
    check("C1 live_api.py R340+R344 不变量（F1/F2/F3 的 6 条 + 外部中断 1 条指纹）", not pa, "；".join(pa))
    check("C2 data.html R340 不变量（F4/F5 + 顺序）", not pp, "；".join(pp))
    check("C3 旧模式不得复活：回读『跑过就算完成』",
          "max(done, 1 if os_ran_today else 0)" not in api_src, "")
    check("C4 「任务」页仍渲染服务端下发的 missed_text（页面零硬编码文案）",
          "r.missed_text" in page_src and "missed_no_run_text" not in page_src
          and "本日到点没跑" not in page_src, "")

    # ── D 组：同一条判据必须在全部判定点出现 ────────────────────────────────
    print("\n── D 组：跨判定点同源 ──")
    n_site = page_src.count(EXPLAINED_PRED)
    check("D1 「%s」出现 %d 次（>= %d 个判定点）" % (EXPLAINED_PRED, n_site, EXPLAINED_SITES),
          n_site >= EXPLAINED_SITES, "")
    funcs = {}
    for fn in ("runState", "issueOf", "counts", "healthOf", "renderQuality"):
        i = page_src.find("function " + fn)
        funcs[fn] = (i, page_src.find(EXPLAINED_PRED, i) if i >= 0 else -1)
    check("D2 五个判定点各自都带这条判据",
          all(i >= 0 and j >= 0 for i, j in funcs.values()),
          " ；".join("%s@%d->%d" % (k, v[0], v[1]) for k, v in funcs.items()))

    print("\nPASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
    if FAILS:
        print("失败项：")
        for f in FAILS:
            print("  - %s" % f)
        return 1
    return 0


if __name__ == "__main__":
    # ★2026-11-21：`py_mini_racer` 的 V8 isolate 会把**进程退出**挂住 —— 实测检查全跑完、
    #   `PASS 13 / FAIL 0` 已打印，但进程不退出（套件里表现为"超时"，容易被误判成守卫卡死）。
    #   故显式 `os._exit` 跳过解释器清理（守卫只关心退出码，不需要析构）。
    import os as _os
    _code = main()
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:
        pass
    _os._exit(_code)
