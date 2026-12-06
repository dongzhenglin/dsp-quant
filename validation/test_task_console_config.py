# -*- coding: utf-8 -*-
"""validation/test_task_console_config.py — 「任务」页（数据页 Tab 8）配置 + 数据通道守卫

复跑：
    .venv\\Scripts\\python.exe -X utf8 validation/test_task_console_config.py
    # rc=0 全绿；任何一组红都会 sys.exit(1)

守护什么（2026-10-09 新增「任务」页时的四条契约）
------------------------------------------------
A 反证：`problems(cfg)` 必须能检出坏配置（缺表头 / 多表头 / 非法进度口径 / 非法接口路径 …）
        —— 否则 B 组只是在给自己盖章。
B 静态：真实 `config/task_console.yaml` 干净；`.example` 与真文件**逐键同构**（不能悄悄加键）；
        接口路径确实同时被后端（deck/deck_server.py）与前端（ui_v2/pages/data.html）引用；
        触发端点在 `deck/check_ui_fields.py::_WRITE_URLS` 里（否则只读检查器会 GET 一个有副作用的端点）；
        `result_labels` 覆盖 `validation/test_task_last_result.py::CLASS_OK` 的结果码；
        配置键确实被生产代码消费（不是写了没人读的装饰）；
        页面任务段**不得出现硬编码任务名**（任务清单唯一真源是 config/tasks.yaml）；
        ★排期算法单一真源：`data/task_schedule.py` 的 `due_so_far()` 必须与
        `scripts/pipeline_watcher.py::_due_key` 对**全部真实任务**答案一致（否则"页面说已到点、
        watcher 不跑"这类分叉会长期潜伏）。
C 真机：`deck/live_api.py::live_task_console()` 实调 —— ok=True、行数 == 任务数、
        每行含全部下发列字段、进度 ∈ 0..100 或 None、六个状态桶之和 == 任务总数、
        未知任务名触发必须被拒绝（`start_task` 只做校验，不真的拉起东西）。
D 台账：用临时目录（env `DSQ_TASK_LEDGER` / `DSQ_TASK_RUNDIR` / `DSQ_TASK_CONSOLE_CONFIG`）
        验证 `data/task_runs.py` 的写→读→轮转→坏行容忍→僵尸锁自愈→聚合，全部不碰生产台账。
E 执行路径 stdio 契约（★2026-10-09 真实事故回归）：`capture_output=True` 会把子进程 stdout 从
        「控制台 utf-8」变成「管道 gbk(cp936)」，脚本 `print("✓")` 直接抛 `UnicodeEncodeError`
        ⇒ **任务真的失败**（DimSnapshot rc=1）。所以必须钉死：子进程 `PYTHONIOENCODING=utf-8`；
        打印「✓/中文」的子任务经包装器 rc==0；台账 tail 正确；包装器自身 stdout 是 cp936 时
        转发中文也不许崩且必须留下 end 记录；混合编码流（utf-8 行 + 内嵌 GBK 行）逐行各自解对。

为什么必须有 D 组：台账是「本日完成进度」的唯一依据（Windows 任务计划历史在本机关闭，
watcher 对已注册任务只写 skip），它坏了页面就会安静地显示 0%，没有任何报错。
"""
import copy
import datetime as dt
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

import yaml

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

REAL = BASE / "config" / "task_console.yaml"
EXAMPLE = BASE / "config" / "task_console.yaml.example"
PAGE = BASE / "ui_v2" / "pages" / "data.html"
SERVER = BASE / "deck" / "deck_server.py"
CHECKER = BASE / "deck" / "check_ui_fields.py"
LAST_RESULT = BASE / "validation" / "test_task_last_result.py"

ALLOWED_COLUMNS = {"name", "schedule", "progress", "last", "actions"}
ALLOWED_METRICS = {"passed_slots"}
# 页面渲染每行必须拿到的字段（列名由配置下发，行字段是接口契约）
REQUIRED_ROW_FIELDS = ("name", "schedule", "state", "state_text", "due", "slots_today",
                       "progress_pct", "progress_text", "missed", "running", "disabled",
                       "last_label", "manual_allowed",
                       # ★2026-10-09 业主报障「显示 rc=1 · manual」⇒ 新增人话字段
                       "last_ok", "last_source_label", "last_reason", "last_text",
                       # ★2026-10-10 业主报障「本日错过 1 个时点」⇒ 「已错过」也走服务端口径
                       "missed_text",
                       # ★2026-10-10 业主报障「LWQuant-DevDriver 已禁用」⇒ 逐行原因 + 恢复命令
                       "disabled_reason", "disabled_fix",
                       # ★2026-10-13 业主报障「18:22:15 任务被终止（rc=1073807364）… 本日跑过但没成功」
                       #   ⇒ 外部中断（机器睡眠/关机收回进程）必须与「任务自身失败」区分渲染
                       "last_interrupt",
                       #   ⇒ 且"本日被系统打断过"不能因为随后补跑成功（进度 100%）而消失
                       "interrupt_note",
                       # ★2026-10-14 R345 业主交底「修复尚未修复的三项」：rc=0 但输出里全是 [FAIL]
                       #   （LWQuant-TickCollect 10 只全失败却一片绿）⇒ 必须有"第二档"结果语义，
                       #   且回落原因前先去本次运行的输出日志里找真正的错误行
                       "degraded", "degraded_n", "last_log",
                       # ★2026-10-23 R360 业主报障「任务自动弹出cmd只显示任务框，不显示对应的内容」：
                       #   弹窗里的内容不再由操作系统给，而是包装器**逐行流式**上屏；同时把"跑到第几步/
                       #   最近一行是什么"落盘，页面用 live_text 显示（窗口被隐藏的巡检也看得见进度）。
                       #   ⇒ 两个字段必须在每一行都下发（非运行态为空 dict / 空串，页面据此不渲染）。
                       "live", "live_text")
# 配置里每个键的归属（"写了就必须有人读"）
CONSUMED_IN_RUNS = [
    ("ledger", "file"), ("ledger", "rotate_bytes"), ("ledger", "tail_bytes"),
    ("ledger", "max_today_runs"), ("progress", "metric"), ("progress", "grace_sec"),
    ("manual", "enabled"), ("manual", "allowlist"), ("manual", "timeout_sec"),
]
CONSUMED_IN_API = [
    ("display", "columns"), ("display", "labels"), ("display", "refresh_sec"),
    ("display", "disabled_hint"),
    ("progress", "fresh_run_sec"), ("progress", "grace_sec"), ("progress", "metric"),
    # ★2026-10-10：「已错过」的两种说法（跑过但失败 / 到点没跑）必须真的被接口读
    ("progress", "missed_no_run_text"), ("progress", "missed_failed_text"),
    ("manual", "allowlist"), ("result_labels", ""), ("last_result", ""),
    # ★2026-10-10：结构化日志解析（运行记录）+ 回落标签/截断长度
    ("last_result", "run_record"), ("last_result", "fallback_label"), ("last_result", "fallback_max"),
    # ★2026-10-10 业主报障「LWQuant-DevDriver 已禁用」：逐行「为什么被禁用 + 怎么恢复」
    ("display", "breaker_state"), ("display", "breaker_task"),
    ("display", "disabled_reason_text"), ("display", "disabled_fix_text"),
    # ★2026-10-13 R344 业主报障「任务被终止（rc=1073807364）· 日志末行：Deck 守护: 健康」：
    #   外部中断的文案 + 电源取证两段配置都必须是**真的被接口读**（不是写了没人看的装饰）
    ("progress", "missed_interrupted_text"), ("last_result", "interrupt"),
    ("power_events", "query_ids"), ("power_events", "kinds"), ("power_events", "window_min"),
    # ★2026-10-14 R345：rc=0 的降档（成功码 + 输出里有失败）+ 回落前去运行日志里找错误行
    ("last_result", "degraded"), ("last_result", "log_scan"),
    # ★2026-10-23 R360：运行中进度的"新鲜度"判据读的是同一个 console.live_sec
    #   （写者每 live_sec 秒刷新；接口超过 10 倍未刷新 ⇒ 视为陈旧，不给假的"进行中"）
    ("console", "live_sec"),
    # ★2026-11-18 R361：任务详情弹窗（每一步执行情况 + 日志尾）的端点与文案
    ("api", "detail_path"), ("detail", "title"), ("detail", "subtitle"),
    ("detail", "refresh_sec"), ("detail", "log_lines"), ("detail", "labels"),
]
# ★2026-10-14 R345：`retry` 段的消费者不是台账/接口，而是执行包装器（网络类瞬时失败重试）
CONSUMED_IN_WRAPPER = [("retry", ""), ("retry", "markers"), ("retry", "delay_sec"),
                       # ★2026-10-23 R360：`console` 段（窗口显隐 + 实时进度）的消费者是包装器 ——
                       #   键名写进这张表 = "改了必须有人读"，否则窗口会悄悄退回"空白框"。
                       ("console", ""), ("console", "mode"), ("console", "auto_hide_kinds"),
                       ("console", "live_dir"), ("console", "live_sec"),
                       ("console", "live_steps_max"),
                       ("console", "step_start_markers"), ("console", "live_run_text")]

PASSES = []
FAILS = []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print("  %s %s%s" % ("OK  " if ok else " XX ", name, ("  — " + detail) if detail else ""))


def _load(path):
    return yaml.safe_load(Path(path).read_text(encoding="utf-8-sig")) or {}


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


# ── A 组用的纯函数 ───────────────────────────────────────────────────────────
def problems(cfg) -> list:
    """返回配置的问题清单（空 = 干净）。纯函数，供 A 组反证复用。"""
    p = []
    if not isinstance(cfg, dict) or not cfg:
        return ["配置不是非空 dict"]
    if _int(cfg.get("version")) != 1:
        p.append("version 必须为 1")
    api = cfg.get("api")
    if not isinstance(api, dict):
        p.append("缺 api 段")
    else:
        for k in ("path", "trigger_path"):
            v = api.get(k)
            if not isinstance(v, str) or not v.startswith("/api/"):
                p.append("api.%s 必须是 /api/ 开头的字符串（当前 %r）" % (k, v))
        if api.get("path") and api.get("path") == api.get("trigger_path"):
            p.append("api.path 与 api.trigger_path 不能相同")
    led = cfg.get("ledger")
    if not isinstance(led, dict):
        p.append("缺 ledger 段")
    else:
        f = led.get("file")
        if not isinstance(f, str) or not f.strip():
            p.append("ledger.file 必须是非空路径")
        for k, lo in (("rotate_bytes", 1), ("tail_bytes", 1), ("max_today_runs", 1)):
            n = _int(led.get(k))
            if n is None or n < lo:
                p.append("ledger.%s 必须是 >= %d 的整数（当前 %r）" % (k, lo, led.get(k)))
    prog = cfg.get("progress")
    if not isinstance(prog, dict):
        p.append("缺 progress 段")
    else:
        if prog.get("metric") not in ALLOWED_METRICS:
            p.append("progress.metric 必须 ∈ %s（当前 %r）" % (sorted(ALLOWED_METRICS), prog.get("metric")))
        n = _int(prog.get("fresh_run_sec"))
        if n is None or n <= 0:
            p.append("progress.fresh_run_sec 必须是正整数字符串/整数（当前 %r）" % (prog.get("fresh_run_sec"),))
        n = _int(prog.get("grace_sec"))
        if n is None or n < 0:
            p.append("progress.grace_sec 必须是 >= 0 的整数（当前 %r）" % (prog.get("grace_sec"),))
    man = cfg.get("manual")
    if not isinstance(man, dict):
        p.append("缺 manual 段")
    else:
        if not isinstance(man.get("enabled"), bool):
            p.append("manual.enabled 必须是布尔")
        al = man.get("allowlist")
        if not isinstance(al, list) or any(not isinstance(x, str) for x in al):
            p.append("manual.allowlist 必须是字符串列表（空列表 = 允许全部）")
        n = _int(man.get("timeout_sec"))
        if n is None or n <= 0:
            p.append("manual.timeout_sec 必须是正整数（当前 %r）" % (man.get("timeout_sec"),))
    disp = cfg.get("display")
    if not isinstance(disp, dict):
        p.append("缺 display 段")
    else:
        for k in ("title", "subtitle", "empty_text"):
            v = disp.get(k)
            if not isinstance(v, str) or not v.strip():
                p.append("display.%s 必须是非空字符串" % k)
        cols = disp.get("columns")
        if not isinstance(cols, list) or not cols:
            p.append("display.columns 必须是非空列表")
            cols = []
        else:
            bad = [c for c in cols if c not in ALLOWED_COLUMNS]
            if bad:
                p.append("display.columns 含未知列 %s（词表 %s）" % (bad, sorted(ALLOWED_COLUMNS)))
            if len(set(cols)) != len(cols):
                p.append("display.columns 有重复列")
        labels = disp.get("labels")
        if not isinstance(labels, dict):
            p.append("display.labels 必须是 dict")
        else:
            miss = [c for c in cols if c not in labels]
            extra = [k for k in labels if k not in cols]
            if miss:
                p.append("display.labels 缺表头：%s" % miss)
            if extra:
                p.append("display.labels 有超出 columns 的表头：%s" % extra)
            blank = [k for k, v in labels.items() if not isinstance(v, str) or not v.strip()]
            if blank:
                p.append("display.labels 表头为空：%s" % blank)
        n = _int(disp.get("refresh_sec"))
        if n is None or n < 5:
            p.append("display.refresh_sec 必须 >= 5（当前 %r）" % (disp.get("refresh_sec"),))
        notes = disp.get("notes")
        if not isinstance(notes, list):
            p.append("display.notes 必须是列表")
    rl = cfg.get("result_labels")
    if not isinstance(rl, dict) or not rl:
        p.append("result_labels 必须是非空 dict")
    else:
        for k, v in rl.items():
            if not str(k).strip() or not isinstance(v, str) or not v.strip():
                p.append("result_labels 有空的键或文案：%r" % ({k: v},))
    return p


def shape(obj):
    """递归键形状（用于真文件与 .example 逐键同构对拍；列表只记"是不是列表"，不比元素个数）。"""
    if isinstance(obj, dict):
        return {k: shape(v) for k, v in sorted(obj.items())}
    if isinstance(obj, list):
        return "list"
    return None


def class_ok_keys() -> set:
    """从 validation/test_task_last_result.py 里抠出 CLASS_OK 的结果码（不 import，避免副作用）。

    ★CLASS_OK 的键是**不带引号的整数**（267011 / -1073741510 …），不是字符串字面量。
    """
    txt = LAST_RESULT.read_text(encoding="utf-8", errors="replace")
    m = re.search(r"CLASS_OK\s*=\s*\{(.*?)\}", txt, re.S)
    if not m:
        return set()
    return {k.strip('"') for k in re.findall(r'(?m)^\s*(-?\d+|"[^"]*")\s*:', m.group(1))}


# ── B10 用的 watcher 对拍 ────────────────────────────────────────────────────
def _load_watcher():
    sp = BASE / "scripts"
    if str(sp) not in sys.path:
        sys.path.insert(0, str(sp))
    import pipeline_watcher as pw
    return pw


def main():
    print("=" * 78)
    print("「任务」页配置 + 数据通道守卫（validation/test_task_console_config.py）")
    print("=" * 78)

    real = _load(REAL) if REAL.exists() else {}

    # ── A 组：反证（problems 必须能咬）───────────────────────────────────────
    print("\n[A] problems(cfg) 反证")
    check("A0 真实配置被判干净", problems(real) == [], "; ".join(problems(real))[:160])
    cases = [
        ("A1 缺一个表头", lambda c: c["display"]["labels"].pop("progress")),
        ("A2 多一个表头", lambda c: c["display"]["labels"].update({"nope": "多的"})),
        ("A3 非法进度口径", lambda c: c["progress"].update({"metric": "whatever"})),
        ("A4 非法接口路径", lambda c: c["api"].update({"path": "api/live/task_console"})),
        ("A5 未知列", lambda c: c["display"]["columns"].append("ghost")),
        ("A6 刷新间隔过小", lambda c: c["display"].update({"refresh_sec": 1})),
        ("A7 轮转阈值非法", lambda c: c["ledger"].update({"rotate_bytes": 0})),
        ("A8 空 columns", lambda c: c["display"].update({"columns": []})),
        ("A9 路径重复", lambda c: c["api"].update({"trigger_path": c["api"]["path"]})),
    ]
    for name, mutate in cases:
        bad = copy.deepcopy(real)
        try:
            mutate(bad)
        except Exception as e:                                    # pragma: no cover
            check(name, False, "构造失败 %s" % e)
            continue
        got = problems(bad)
        check(name, bool(got), "检出 %d 项" % len(got))

    # ── B 组：真实配置与代码的静态契约 ───────────────────────────────────────
    print("\n[B] 真实配置 / 代码静态契约")
    check("B1 真文件存在且 version=1", REAL.exists() and _int(real.get("version")) == 1)
    check("B2 .example 存在", EXAMPLE.exists())
    ex = _load(EXAMPLE) if EXAMPLE.exists() else {}
    check("B3 .example 与真文件逐键同构", shape(ex) == shape(real),
          "example 多/少键" if shape(ex) != shape(real) else "")

    srv = SERVER.read_text(encoding="utf-8", errors="replace")
    page = PAGE.read_text(encoding="utf-8", errors="replace")
    ck = CHECKER.read_text(encoding="utf-8", errors="replace")
    apath = str((real.get("api") or {}).get("path") or "")
    tpath = str((real.get("api") or {}).get("trigger_path") or "")
    check("B4 读接口同时被后端与前端引用",
          bool(apath) and apath in srv and apath in page, "%r" % apath)
    check("B5 触发端点同时被后端与前端引用",
          bool(tpath) and tpath in srv and tpath in page, "%r" % tpath)

    m = re.search(r"_WRITE_URLS\s*=\s*\{(.*?)\}", ck, re.S)
    wset = set(re.findall(r'"([^"]+)"', m.group(1))) if m else set()
    check("B6 触发端点在 _WRITE_URLS（只读检查器不 GET 它）", tpath in wset,
          "当前 %s" % sorted(wset))

    ok_keys = class_ok_keys()
    have = set(str(k) for k in (real.get("result_labels") or {}))
    check("B7 result_labels 覆盖 CLASS_OK 结果码", bool(ok_keys) and ok_keys <= have,
          ("缺 %s" % sorted(ok_keys - have)) if not (ok_keys <= have) else "")

    runs_src = (BASE / "data" / "task_runs.py").read_text(encoding="utf-8", errors="replace")
    api_src = (BASE / "deck" / "live_api.py").read_text(encoding="utf-8", errors="replace")
    wrap_src = (BASE / "data" / "task_run.py").read_text(encoding="utf-8", errors="replace")
    miss = ["ledger.%s" % k for sec, k in CONSUMED_IN_RUNS if k not in runs_src]
    miss += ["%s.%s" % (sec, k) for sec, k in CONSUMED_IN_API
             if (k and k not in api_src) or (not k and sec not in api_src)]
    miss += ["%s.%s" % (sec, k) for sec, k in CONSUMED_IN_WRAPPER
             if (k and k not in wrap_src) or (not k and sec not in wrap_src)]
    check("B8 配置键确实被生产代码消费", not miss, "无消费：%s" % miss)

    check("B9 页面任务段无硬编码任务名", "LWQuant-" not in page,
          "页面出现 LWQuant- 前缀（任务清单唯一真源是 config/tasks.yaml）" if "LWQuant-" in page else "")

    # ★排期算法单一真源：task_schedule.due_so_far ≡ watcher._due_key（全部真实任务 × 全日采样）
    try:
        from data import sched_tasks as st
        from data import task_schedule as ts
        pw = _load_watcher()
        day = dt.datetime(2026, 10, 9)
        samples = [0, 1, 30, 60, 120, 239, 240, 300, 479, 480, 540, 569, 570, 600, 660,
                   719, 720, 810, 900, 929, 930, 960, 1000, 1020, 1050, 1080, 1140, 1200,
                   1230, 1260, 1320, 1380, 1439]
        diff = []
        for t in st.tasks():
            pre, n = [], 0
            for mm in range(1440):
                if pw._due_key(t, day.replace(hour=mm // 60, minute=mm % 60)) is not None:
                    n += 1
                pre.append(n)
            sc = t.get("schedule") or {}
            for mm in samples:
                now = day.replace(hour=mm // 60, minute=mm % 60)
                if ts.due_so_far(sc, now) != pre[mm]:
                    diff.append("%s@%02d:%02d page=%d watcher=%d"
                                % (t["name"], mm // 60, mm % 60, ts.due_so_far(sc, now), pre[mm]))
                    break
        check("B10 排期算法与 watcher 逐任务一致（%d 个采样点）" % len(samples),
              not diff, "; ".join(diff[:3]))
    except Exception as e:
        check("B10 排期算法与 watcher 逐任务一致", False, "%s: %s" % (type(e).__name__, e))

    # ★B11：schtasks 字段标签**随环境切语言** —— 无控制台（计划任务 / 分离进程 / Deck）时输出中文
    #   `任务名:` / `模式:`（不是「状态:」）/ `上次结果:`（不是「上次运行结果:」）。
    #   这里用真机实测到的中文样本钉住双语解析；守不住就会出现「30 个任务全报 missing」这种静默灾难。
    try:
        from data import sched_tasks as st
        zh = ("\r\n文件夹: \\\r\n主机名:      CH-202311011358\r\n任务名:      \\LWQuant-TickCollect\r\n"
              "下次运行时间:  2026/10/7 18:40:00\r\n模式:         就绪\r\n"
              "上次运行时间:  2026/10/7 18:40:03\r\n上次结果:      0\r\n\r\n"
              "文件夹: \\\r\n主机名:      CH-202311011358\r\n任务名:      \\LWQuant-DevDriver\r\n"
              "下次运行时间:  N/A\r\n模式:         已禁用\r\n"
              "上次运行时间:  1999/11/30 0:00:00\r\n上次结果:      267011\r\n")
        pv = st.parse_schtasks_verbose(zh)
        ok = (set(pv) == {"LWQuant-TickCollect", "LWQuant-DevDriver"}
              and pv["LWQuant-TickCollect"]["status"] == "就绪"
              and pv["LWQuant-TickCollect"]["next"] == "2026/10/7 18:40:00"
              and pv["LWQuant-TickCollect"]["last"] == "2026/10/7 18:40:03"
              and st.result_code(pv["LWQuant-TickCollect"]["result"]) == 0
              and st.status_is_disabled(pv["LWQuant-DevDriver"]["status"]) is True
              and st.result_code(pv["LWQuant-DevDriver"]["result"]) == 267011
              and st.parse_sched_dt(pv["LWQuant-DevDriver"]["last"]) is None)   # 1999 哨兵 = 从未运行
        check("B11 中文标签样本（无控制台态）解析出全部任务与字段", ok, str(pv)[:200])
        en = ("\r\nFolder: \\\r\nHostName:      PC\r\nTaskName:      \\LWQuant-Z\r\n"
              "Next Run Time: 2026/10/7 19:15:00\r\nStatus:        Ready\r\n"
              "Last Run Time: 2026/10/7 19:15:02\r\nLast Result:   0\r\n")
        pv2 = st.parse_schtasks_verbose(en)
        check("B11 英文标签样本仍然解析（双语不互相破坏）",
              list(pv2) == ["LWQuant-Z"] and pv2["LWQuant-Z"]["next"] == "2026/10/7 19:15:00"
              and pv2["LWQuant-Z"]["status"] == "ready", str(pv2)[:200])
    except Exception as e:
        check("B11 中文标签样本（无控制台态）解析出全部任务与字段", False, "%s: %s" % (type(e).__name__, e))

    # ── C 组：真机接口 ──────────────────────────────────────────────────────
    print("\n[C] 真机 live_task_console()")
    d, err = {}, ""
    try:
        if str(BASE / "deck") not in sys.path:
            sys.path.insert(0, str(BASE / "deck"))
        import live_api
        d = live_api.live_task_console()
    except Exception as e:
        err = "%s: %s" % (type(e).__name__, e)
    check("C1 接口 ok=True 且无 error", bool(d) and d.get("ok") is True and not d.get("error"),
          err or str(d.get("error") or ""))
    try:
        from data import sched_tasks as st
        names = set(st.task_names())
    except Exception as e:                                        # pragma: no cover
        names = set()
        check("C2 行数 == 任务数", False, "sched_tasks 不可用 %s" % e)
    rows = d.get("rows") or []
    cols = (real.get("display") or {}).get("columns") or []
    check("C2 行数 == 任务数", len(rows) == len(names) and len(names) >= 20,
          "rows=%d tasks=%d" % (len(rows), len(names)))
    check("C3 行任务名集合 == 任务清单", {r.get("name") for r in rows} == names if names else False)
    # ★2026-10-09 修正：本项原先用「值非 None」判，但 `progress_pct` **设计上可空**
    #   （未到点 / 已禁用 ⇒ 页面显示「—」，见 C5 取值范围与 C10 已禁用语义），
    #   所以它只在"恰好没有未到点任务"时才碰巧通过 —— 那是潜在假绿。
    #   现在只查「契约字段都在行里」，值的合法性交给 C5 / C8 / C10。
    badc = [r.get("name") for r in rows if any(k not in r for k in REQUIRED_ROW_FIELDS)]
    check("C4 每行含页面渲染所需字段（键齐备；progress_pct 允许 None）", not badc, "缺字段：%s" % badc[:3])
    badp = [r.get("name") for r in rows
            if r.get("progress_pct") is not None and not (0 <= r.get("progress_pct") <= 100)]
    check("C5 进度 ∈ 0..100 或 None", not badp, "越界：%s" % badp[:3])
    check("C6 下发列/表头 == 配置",
          list(d.get("columns") or []) == list(cols)
          and (d.get("labels") or {}) == ((real.get("display") or {}).get("labels") or {}))
    s = d.get("summary") or {}
    tot = sum(int(s.get(k) or 0) for k in
              ("done", "partial", "missed", "pending", "running", "disabled"))
    check("C7 六个状态桶之和 == 任务总数", tot == len(rows) and int(s.get("total") or 0) == len(rows),
          "sum=%d total=%s rows=%d" % (tot, s.get("total"), len(rows)))
    check("C8 每行状态文案与手动可达标志齐备",
          all(isinstance(r.get("state_text"), str) and r.get("state_text")
              and isinstance(r.get("manual_allowed"), bool) for r in rows) if rows else False)
    try:
        import live_api
        r = live_api.start_task("__不存在的任务__")
        check("C9 未知名触发被拒绝且不拉起", r.get("ok") is False and bool(r.get("error")),
              str(r)[:120])
    except Exception as e:
        check("C9 未知名触发被拒绝且不拉起", False, "%s: %s" % (type(e).__name__, e))

    # ★2026-10-09 业主反馈「任务里有一处『已禁用』」：被禁用 ≠ 落后，它是**不会执行**。
    #   C10 钉死"已禁用行不得下发会误导的进度/错过数字、也不得手动触发"；C11 钉死"补跑按钮的条数
    #   == 后端真能起的条数"（页面与后端同一口径，防"按钮可点却一个都起不来"）。
    dis_rows = [r for r in rows if r.get("disabled")]
    bad_dis = [r.get("name") for r in dis_rows
               if r.get("progress_pct") is not None
               or int(r.get("missed") or 0) != 0
               or r.get("manual_allowed") is not False
               or str(r.get("state")) != "disabled"]
    check("C10 已禁用行不下发进度/错过、不可手动触发",
          not bad_dis if dis_rows else True,
          "禁用行 %d 个，违规 %s" % (len(dis_rows), bad_dis[:3]))
    try:
        import live_api as _la
        mt = _la.missed_targets(rows)
        check("C11 补跑条数 == missed_targets()（页面与后端同一口径）",
              int(s.get("missed_runnable") or 0) == len(mt)
              and int(s.get("missed_runnable") or 0) <= int(s.get("missed") or 0),
              "missed_runnable=%s missed_targets=%d missed=%s"
              % (s.get("missed_runnable"), len(mt), s.get("missed")))
    except Exception as e:
        check("C11 补跑条数 == missed_targets()（页面与后端同一口径）", False,
              "%s: %s" % (type(e).__name__, e))
    check("C12 已禁用行带说明文案（能告诉用户怎么恢复）",
          bool(d.get("disabled_hint")) if dis_rows else True,
          "disabled_hint=%r" % (d.get("disabled_hint") or "")[:80])

    # ★2026-11-18 R361：任务详情接口（「对话框显示每一步」的数据通道，只读）
    try:
        import live_api as _la_r
        _d13 = _la_r.live_task_detail("LWQuant-DeckGuard")
        _d13x = _la_r.live_task_detail("__不存在的任务__")
        check("C13 任务详情接口：已知任务 ok + 步骤/日志/文案字段齐备；未知任务被拒（不炸）",
              _d13.get("ok") is True
              and isinstance(_d13.get("steps"), list)
              and isinstance(_d13.get("log_tail"), str)
              and bool((_d13.get("detail") or {}).get("labels"))
              and _d13x.get("ok") is False and bool(_d13x.get("error")),
              "steps=%d labels=%s unknown=%r"
              % (len(_d13.get("steps") or []),
                 list(((_d13.get("detail") or {}).get("labels") or {}))[:4],
                 _d13x.get("error")))
    except Exception as e:                                        # noqa: BLE001
        check("C13 任务详情接口：已知任务 ok + 步骤/日志/文案字段齐备；未知任务被拒（不炸）",
              False, "%s: %s" % (type(e).__name__, e))

    # ── D 组：台账（临时目录，不碰生产）─────────────────────────────────────
    print("\n[D] 台账读写 / 轮转 / 坏行 / 僵尸锁 / 聚合（临时目录）")
    tmp = Path(tempfile.mkdtemp(prefix="task_console_guard_"))
    old_env = {k: os.environ.get(k) for k in
               ("DSQ_TASK_LEDGER", "DSQ_TASK_RUNDIR", "DSQ_TASK_CONSOLE_CONFIG")}
    try:
        tmp_led = tmp / "led.jsonl"
        (tmp / "cfg.yaml").write_text(
            "version: 1\nledger:\n  file: %s\n  rotate_bytes: 2000\n  tail_bytes: 100000\n"
            "  max_today_runs: 50\n" % str(tmp_led).replace("\\", "/"), encoding="utf-8")
        os.environ["DSQ_TASK_LEDGER"] = str(tmp_led)
        os.environ["DSQ_TASK_RUNDIR"] = str(tmp / "locks")
        os.environ["DSQ_TASK_CONSOLE_CONFIG"] = str(tmp / "cfg.yaml")

        from data import task_runs as tr
        tr.config(reload=True)
        check("D1 临时配置生效", tr.ledger_path() == tmp_led, "%s" % tr.ledger_path())

        check("D2 空名单条落账被拒（不抛）", tr.record({}) is False)
        check("D3 写一条 start 可读回",
              tr.record({"name": "T-1", "phase": "start", "source": "guard"})
              and any(r.get("name") == "T-1" and r.get("phase") == "start" for r in tr.records()))

        tr.mark_start("T-2", "guard", "cmd")
        check("D4 mark_start 后 is_running 为真（pid=本进程）", tr.is_running("T-2") is True)
        tr.mark_end("T-2", 0, 1.25, "guard", "tail")
        check("D5 mark_end 后锁清、聚合 done=1",
              tr.is_running("T-2") is False
              and (tr.summary().get("T-2") or {}).get("done") == 1,
              str(tr.summary().get("T-2"))[:120])
        tr.mark_start("T-3", "guard", "cmd")
        tr.mark_end("T-3", 3, 0.5, "guard", "boom")
        check("D6 rc!=0 计入 failed", (tr.summary().get("T-3") or {}).get("failed") == 1)

        lp = tr.lock_path("T-4")
        lp.parent.mkdir(parents=True, exist_ok=True)
        lp.write_text(json.dumps({"name": "T-4", "pid": 999999999, "since": "x"}), encoding="utf-8")
        check("D7 僵尸锁自愈（死 pid ⇒ False 且删锁）",
              tr.is_running("T-4") is False and not lp.exists())

        with open(tmp_led, "a", encoding="utf-8") as fh:
            fh.write("这不是 JSON\n")
            fh.write('{"name": "T-5", "phase": "start"\n')       # 半行
            fh.write("[]\n")                                      # 合法 JSON 但不是 dict
        got = [r.get("name") for r in tr.records()]
        check("D8 坏行/半行/非 dict 行被跳过", "T-5" not in got and any(n == "T-1" for n in got),
              "读到 %d 条" % len(got))

        with open(tmp_led, "a", encoding="utf-8") as fh:
            fh.write(("\n".join(json.dumps({"name": "BIG", "phase": "start", "pad": "x" * 200})
                                for _ in range(20))) + "\n")
        tr.record({"name": "T-6", "phase": "start", "source": "guard"})
        check("D9 超阈值轮转成 .1.jsonl", (tmp / "led.1.jsonl").exists(),
              "bytes=%s" % (tmp_led.stat().st_size if tmp_led.exists() else 0))

        check("D10 ledger_info 自述可用",
              tr.ledger_info().get("path", "").endswith("led.jsonl")
              and isinstance(tr.ledger_info().get("n_tail"), int))

        # ★D11：「一键补跑」挑名单的纯函数（合成数据正/反证，绝不真触发生产任务）
        synth = [
            {"name": "A", "state": "missed", "manual_allowed": True, "running": False, "disabled": False},
            {"name": "B", "state": "missed", "manual_allowed": False, "running": False, "disabled": False},
            {"name": "C", "state": "missed", "manual_allowed": True, "running": True, "disabled": False},
            {"name": "D", "state": "missed", "manual_allowed": True, "running": False, "disabled": True},
            {"name": "E", "state": "done", "manual_allowed": True, "running": False, "disabled": False},
            {"name": "A", "state": "missed", "manual_allowed": True, "running": False, "disabled": False},
            {"state": "missed", "manual_allowed": True},
            None,
        ]
        got_mt = "未执行"
        try:
            if str(BASE / "deck") not in sys.path:
                sys.path.insert(0, str(BASE / "deck"))
            import live_api as _la_d
            got_mt = _la_d.missed_targets(synth)
            empty_ok = (_la_d.missed_targets([]) == [] and _la_d.missed_targets(None) == [])
        except Exception as e:
            got_mt, empty_ok = "ERR: %s" % e, False
        check("D11 missed_targets 只挑「已错过 + 可手动 + 未在跑 + 未禁用」，去重且空/坏行不炸",
              got_mt == ["A"] and empty_ok, "got=%s" % (got_mt,))

        # ★D12（2026-10-10 跨零点实测缺陷）：「最近一次」不能只有"今日"口径 —— summary() 只聚今日，
        #   当日台账为空时行会回落到 schtasks，而本机大量任务由 watcher/手动启动器跑，计划任务侧
        #   恒为 `1999/11/30 0:00:00` + `267011`（从未运行）⇒ 页面对昨晚刚跑成功的任务写「尚未运行」。
        #   反证：写一条**昨天**的 end 记录 ⇒ last_ends() 必须看得到，而 summary()（今日）看不到。
        yday = (dt.datetime.now() - dt.timedelta(days=1)).strftime("%Y-%m-%d")
        with open(tmp_led, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"name": "T-OLD", "phase": "end", "rc": 1,
                                 "ts": yday + " 23:29:50", "source": "manual", "dur_s": 250.0,
                                 "tail": "sqlite3.OperationalError: database is locked"}) + "\n")
            fh.write(json.dumps({"name": "T-OLD", "phase": "end", "rc": 0,
                                 "ts": yday + " 23:31:00", "source": "manual"}) + "\n")
        _le = (tr.last_ends() or {}).get("T-OLD") or {}
        _today = tr.summary() or {}
        check("D12 跨日「最近一次」= 台账最后一条 end（不受今日口径限制；summary 今日看不到）",
              _le.get("ts") == yday + " 23:31:00" and _le.get("rc") == 0
              and "T-OLD" not in _today,
              "last_ends=%s ／ summary 今日命中=%s" % (str(_le)[:110], "T-OLD" in _today))

        # ★D13：接口的「最近一次」回落链必须含跨日台账（否则有人删掉回落 ⇒ D12 变成死代码、
        #   跨零点缺陷原地复活，而 D 组仍全绿）。
        _la_src = (BASE / "deck" / "live_api.py").read_text(encoding="utf-8", errors="ignore")
        check("D13 接线：live_task_console 的回落链含 last_ends（今日台账 → 跨日台账 → schtasks）",
              "_tr.last_ends(" in _la_src and "led_last.get(name)" in _la_src, "")

        # ★D14（2026-10-10 业主报障「LWQuant-DailyPipeline 显示…原样输出：…运行记录…f…本日错过 1 个时点」）：
        #   用**真接口**跑一次（只读，不触发任何任务），端到端钉住三件事：
        #     ① 失败原因 = 结构化人话（说出几个步骤失败 + 名字 + 明细日志），不再是裸日志；
        #     ② last_text 不再重复原因（原因只由 last_reason 承载）；
        #     ③「已错过」用"本日跑过但没成功"口径（今日台账有 failed）而不是"本日错过 N 个时点"。
        #   台账用临时文件（写一条今天 rc=1 的 end，tail = 生产者的真实 `运行记录:` 行），
        #   配置用**真配置**（只把 ledger.file 指向临时台账）——否则 last_result/progress 段为空，测不到文案。
        _now_s = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        _rrline = ("[%s] 运行记录: status=failed  reason=4 个步骤失败  "
                   "failed_steps=个股资金流日更, 择时红绿灯（超时 >120s）, 因子归因库（推荐质量）, "
                   "统一查询库 unified.db" % _now_s)
        with open(tmp_led, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"name": "LWQuant-DeckGuard", "phase": "end", "rc": 1,
                                 "ts": _now_s, "source": "manual", "dur_s": 12.0,
                                 "tail": _rrline}) + "\n")
        cfg2 = tmp / "cfg2.yaml"
        cfg2.write_text(re.sub(r"(?m)^\s*file:\s*logs/task_runs\.jsonl\s*$",
                               "  file: %s" % str(tmp_led).replace("\\", "/"),
                               (BASE / "config" / "task_console.yaml").read_text(encoding="utf-8")),
                        encoding="utf-8")
        os.environ["DSQ_TASK_CONSOLE_CONFIG"] = str(cfg2)
        tr.config(reload=True)
        try:
            d14 = _la_d.live_task_console()
        except Exception as e:                                     # noqa: BLE001
            d14 = {"error": "%s: %s" % (type(e).__name__, e)}
        tgt = {r.get("name"): r for r in (d14.get("rows") or [])}.get("LWQuant-DeckGuard") or {}
        _lr14 = str(tgt.get("last_reason") or "")
        _lt14 = str(tgt.get("last_text") or "")
        _mt14 = str(tgt.get("missed_text") or "")
        _du14, _mi14 = int(tgt.get("due") or 0), int(tgt.get("missed") or 0)
        # 说明：minute 类任务 done_total 会与"系统回读今日跑过"取较大值（至多 +1）⇒ 当日首个
        # 时点窗口（00:00–00:29，due==1）里 missed 可能为 0；那属于口径本身，不算失败。
        _mok = ("本日跑过但没成功" in _mt14) if _mi14 > 0 else (_du14 <= 1)
        check("D14 真接口端到端：失败原因=结构化人话 + last_text 不重复原因 + 「已错过」用「跑过但失败」口径",
              not d14.get("error") and tgt.get("failed") == 1
              and _lr14.startswith("跑批有 4 个步骤失败：") and "daily_pipeline_" in _lr14
              and _lr14 not in _lt14 and "manual" not in _lt14
              and "本日错过" not in _mt14 and _mok,
              "state=%s due=%d missed=%d missed_text=%r last_text=%r last_reason=%r"
              % (tgt.get("state"), _du14, _mi14, _mt14, _lt14, _lr14))
        os.environ["DSQ_TASK_CONSOLE_CONFIG"] = str(tmp / "cfg.yaml")
        tr.config(reload=True)

        # ★D15（2026-10-10 业主报障「LWQuant-DevDriver 已禁用」）：通用 disabled_hint 说不出
        #   **为什么**被禁用、也点不到具体命令 ⇒ 接口必须逐行下发：
        #     · disabled_reason（熔断状态文件 → "熔断暂停（何时 触发：为何）"）
        #     · disabled_fix（该任务的确切恢复命令：schtasks /Change /Enable + --reset 清标记）
        #   被试是**合成的**（把 probe_state 打桩成"DeckGuard 已禁用" + 临时 breaker_state），
        #   这样守卫不依赖本机此刻的真实禁用状态（业主随时可能重新启用那个任务）。
        from data import sched_tasks as _st_m
        _orig_ps = _st_m.probe_state
        _brk = tmp / "brk_state.json"
        _brk.write_text(json.dumps({"breaker": True, "reason": "本轮运行超时（>60 分钟）",
                                    "auto": True, "at": "2026-10-10 11:09:18",
                                    "task": "LWQuant-DeckGuard", "task_state": "disabled",
                                    "disable_ok": False, "write_rc": None,
                                    "disabled_task": False}, ensure_ascii=False), encoding="utf-8")
        _t15 = (BASE / "config" / "task_console.yaml").read_text(encoding="utf-8")
        _t15 = re.sub(r"(?m)^\s*file:\s*logs/task_runs\.jsonl\s*$",
                      "  file: %s" % str(tmp_led).replace("\\", "/"), _t15)
        _t15 = re.sub(r"(?m)^(\s*)breaker_state:.*$",
                      r"\1breaker_state: %s" % str(_brk).replace("\\", "/"), _t15)
        cfg3 = tmp / "cfg3.yaml"
        cfg3.write_text(_t15, encoding="utf-8")
        try:
            _st_m.probe_state = lambda *a, **k: {
                "available": True, "reason": "", "total": 1, "disabled": 1, "missing": 0, "ready": 0,
                "detail": [{"name": "LWQuant-DeckGuard", "state": "disabled"}]}
            os.environ["DSQ_TASK_CONSOLE_CONFIG"] = str(cfg3)
            tr.config(reload=True)
            try:
                d15 = _la_d.live_task_console()
            except Exception as e:                                 # noqa: BLE001
                d15 = {"error": "%s: %s" % (type(e).__name__, e)}
        finally:
            _st_m.probe_state = _orig_ps
        _r15 = {r.get("name"): r for r in (d15.get("rows") or [])}.get("LWQuant-DeckGuard") or {}
        _rs15 = str(_r15.get("disabled_reason") or "")
        _fx15 = str(_r15.get("disabled_fix") or "")
        check("D15 真接口端到端：已禁用行给出「为什么被禁用」+「怎么恢复」（不再只有通用 hint）",
              (not d15.get("error")) and _r15.get("disabled") is True
              and "熔断暂停" in _rs15 and "2026-10-10 11:09:18" in _rs15 and "超时" in _rs15
              and "/Enable" in _fx15 and "LWQuant-DeckGuard" in _fx15 and "--reset" in _fx15
              and (d15.get("breaker") or {}).get("on") is True
              and "熔断暂停" not in str(d15.get("disabled_hint") or ""),
              "reason=%r fix=%r breaker=%r" % (_rs15[:80], _fx15[:80], d15.get("breaker")))
        os.environ["DSQ_TASK_CONSOLE_CONFIG"] = str(tmp / "cfg.yaml")
        tr.config(reload=True)

        # ★D16/D17/D18（2026-10-10 R340，业主任务「检查『数据』各项功能」）：
        #   用**打桩 + 临时台账**把「任务」页三处口径钉死（绝不真触发任务、不碰生产台账）。
        #   打桩要点：`_st`/`_tr`/`_ts` 是 live_task_console **函数内**的 `from … as _xx` 绑定，
        #   所以必须改**模块对象**的属性（`data.task_schedule.due_so_far` 等），不能改 `_la_d._ts`；
        #   `_tk_probe` 是 live_api 的模块级函数 ⇒ 直接换 `_la_d._tk_probe`。
        from data import task_schedule as _tsm
        _orig_due, _orig_ms = _tsm.due_so_far, _tsm.missed_slots
        _orig_probe, _orig_ps2 = _la_d._tk_probe, _st_m.probe_state
        _probe_none = {"available": True, "reason": "", "total": 0, "schtasks_total": 0, "tasks": {}}
        _ps_none = {"available": True, "reason": "", "total": 0, "disabled": 0,
                    "missing": 0, "ready": 0, "detail": []}
        os.environ["DSQ_TASK_CONSOLE_CONFIG"] = str(cfg2)
        tr.config(reload=True)
        try:
            # ★D16（F1）：宽限期是「未到点（pending）」与「到点没跑（missed）」的**唯一**分界。
            #   实测 20:01 时 FactorPoolPublish（19:50）/ FactorCorr（19:55）仍在 grace_sec=900 内，
            #   state=pending 却同时带 missed=1 +「本日到点没跑（1 个时点）」⇒ 同一行自相矛盾
            #   （用户看到的"假故障"）。判据不变式：state=='pending' ⇒ missed==0 且 missed_text==''。
            _la_d._tk_probe = lambda *a, **k: dict(_probe_none)
            _st_m.probe_state = lambda *a, **k: dict(_ps_none)
            _tsm.due_so_far = lambda *a, **k: 1
            _tsm.missed_slots = lambda *a, **k: 0                       # 仍在宽限期内
            try:
                d16a = _la_d.live_task_console()
            except Exception as e:                                     # noqa: BLE001
                d16a = {"error": "%s: %s" % (type(e).__name__, e)}
            _rows16a = d16a.get("rows") or []
            _bad16a = [r for r in _rows16a if r.get("state") == "pending"
                       and (int(r.get("missed") or 0) or str(r.get("missed_text") or ""))]
            _pend16a = [r for r in _rows16a if r.get("state") == "pending"]
            _ok16a = bool(_pend16a) and not _bad16a and not d16a.get("error")
            _tsm.missed_slots = lambda *a, **k: 1                       # 已超宽限期
            try:
                d16b = _la_d.live_task_console()
            except Exception as e:                                     # noqa: BLE001
                d16b = {"error": "%s: %s" % (type(e).__name__, e)}
            _rows16b = d16b.get("rows") or []
            _mis16b = [r for r in _rows16b if r.get("state") == "missed"
                       and int(r.get("missed") or 0) > 0 and str(r.get("missed_text") or "")]
            _ok16b = bool(_rows16b) and len(_mis16b) == len(_rows16b)
            check("D16 宽限期门控（F1）：等待期内「未到点」的行不得同时写「本日到点没跑」"
                  "（missed/missed_text 必须为空）；越期后必须转「已错过」且带文案",
                  _ok16a and _ok16b and not d16b.get("error"),
                  "等待期矛盾行=%d/%d（pending=%d）／ 越期后带文案的已错过行=%d/%d"
                  % (len(_bad16a), len(_rows16a), len(_pend16a), len(_mis16b), len(_rows16b)))

            # ★D17（F2）：计划任务回读「今天跑过」**不等于成功**。实测 LWQuant-AdataHotRank
            #   （os_result=1、ledger done=0/failed=1）被判「本日已完成 100%」，而页面自述规则说
            #   「跑过但失败」属「已错过」。用 result=1 / 0 / 267009（正在运行）三向钉死。
            _today_slash = dt.datetime.now().strftime("%Y/%m/%d %H:%M:%S")
            _tsm.missed_slots = lambda *a, **k: 1
            _d17 = {}
            for _tag, _rc in (("失败", "1"), ("成功", "0"), ("运行中", "267009")):
                _la_d._tk_probe = (lambda *a, _r=_rc, **k: {
                    "available": True, "reason": "", "total": 1, "schtasks_total": 1,
                    "tasks": {"LWQuant-DeckGuard": {"last": _today_slash, "result": _r}}})
                try:
                    _dd = _la_d.live_task_console()
                except Exception as e:                                 # noqa: BLE001
                    _dd = {"error": "%s: %s" % (type(e).__name__, e)}
                _d17[_tag] = ({r.get("name"): r for r in (_dd.get("rows") or [])}
                              .get("LWQuant-DeckGuard") or {"error": _dd.get("error")})
            _f17, _ok17, _rn17 = _d17.get("失败") or {}, _d17.get("成功") or {}, _d17.get("运行中") or {}
            check("D17 回读口径（F2）：计划任务「跑过但失败」不算完成（不得 done=1／已完成 100%），"
                  "文案必须是「本日跑过但没成功」；成功回读仍 +1；正在运行（267009）不算失败",
                  int(_f17.get("done") or 0) == 0 and _f17.get("state") != "done"
                  and "本日跑过但没成功" in str(_f17.get("missed_text") or "")
                  and int(_ok17.get("done") or 0) == 1 and _ok17.get("state") == "done"
                  and int(_rn17.get("done") or 0) == 1,
                  "三向实测=" + json.dumps({k: {kk: v.get(kk) for kk in
                                                ("done", "state", "missed", "missed_text", "last_rc")}
                                            for k, v in _d17.items()}, ensure_ascii=False)[:420])

            # ★D18（F3）：⚠「已超过刷新窗口」必须与 missed 同尺。固定 fresh_run_sec=7200 对日更
            #   任务系统性误报（实测 18/30 行，含大量 state=done 的日更任务整晚挂 ⚠）；
            #   修复后 = 只有**本日真错过**才挂。反证：3 天前跑成功过（last_ts 远早于 fresh），
            #   未错过时不得挂 ⚠、真错过时必须挂。
            #   ★注意用 `LWQuant-PlanMonitor`（D14 往临时台账写过 DeckGuard 的**今日**记录，
            #   拿它做被试会因"今天刚跑过"而 stale 恒为 False —— 这本身是正确行为）。
            with open(tmp_led, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"name": "LWQuant-PlanMonitor", "phase": "end", "rc": 0,
                                     "ts": (dt.datetime.now() - dt.timedelta(days=3))
                                     .strftime("%Y-%m-%d %H:%M:%S"), "source": "guard"}) + "\n")
            _la_d._tk_probe = lambda *a, **k: dict(_probe_none)
            _d18 = {}
            for _tag, _ms in (("未错过", 0), ("已错过", 1)):
                _tsm.missed_slots = (lambda *a, _m=_ms, **k: _m)
                try:
                    _dd = _la_d.live_task_console()
                except Exception as e:                                 # noqa: BLE001
                    _dd = {"error": "%s: %s" % (type(e).__name__, e)}
                _d18[_tag] = ({r.get("name"): r for r in (_dd.get("rows") or [])}
                              .get("LWQuant-PlanMonitor") or {"error": _dd.get("error")})
            _u18, _m18 = _d18.get("未错过") or {}, _d18.get("已错过") or {}
            check("D18 stale 同尺（F3）：3 天前跑成功过但本日未漏 ⇒ 不得挂「已超过刷新窗口」；"
                  "本日真错过 ⇒ 必须挂（否则昨天那条 18/30 行的噪声会复发）",
                  _u18.get("stale") is False and _m18.get("stale") is True
                  and int(_m18.get("missed") or 0) > 0,
                  "未错过: state=%s missed=%s stale=%s last=%s ／ 已错过: state=%s missed=%s stale=%s last=%s"
                  % (_u18.get("state"), _u18.get("missed"), _u18.get("stale"), _u18.get("last_ts"),
                     _m18.get("state"), _m18.get("missed"), _m18.get("stale"), _m18.get("last_ts")))
        finally:
            _tsm.due_so_far, _tsm.missed_slots = _orig_due, _orig_ms
            _la_d._tk_probe, _st_m.probe_state = _orig_probe, _orig_ps2
            os.environ["DSQ_TASK_CONSOLE_CONFIG"] = str(tmp / "cfg.yaml")
            tr.config(reload=True)
    except Exception as e:
        check("D 组整体执行", False, "%s: %s" % (type(e).__name__, e))
    finally:
        for k, v in old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        try:
            from data import task_runs as tr
            tr.config(reload=True)
        except Exception:
            pass
        shutil.rmtree(tmp, ignore_errors=True)

    # ── E 组：执行路径的 stdio 契约（★2026-10-09 真实事故回归） ─────────────────────────
    # 事故：包装器用 capture_output=True 捕获子进程 ⇒ 子进程 stdout 从「控制台 utf-8」变成
    #   「管道 gbk(cp936)」，脚本 print("✓") 抛 UnicodeEncodeError ⇒ 任务真的失败
    #   （DimSnapshot rc=1；另 3 个任务只有 start 没 end、计划任务码 0x8007042B「进程被终止」——
    #   后者是包装器自己往 cp936 stdout 转发中文时崩的）。这四条把它钉死在守卫里。
    print("\n── E 组：执行路径 stdio 契约 ──")
    tmp_e = Path(tempfile.mkdtemp(prefix="task_stdio_guard_"))
    old_env_e = {k: os.environ.get(k) for k in
                 ("DSQ_TASK_LEDGER", "DSQ_TASK_RUNDIR", "DSQ_TASK_CONSOLE_CONFIG")}
    try:
        from data.task_run import child_env
        check("E1 子进程 stdio 钉 utf-8（PYTHONIOENCODING）",
              child_env("PROBE").get("PYTHONIOENCODING") == "utf-8",
              "实际=%r" % child_env("PROBE").get("PYTHONIOENCODING"))

        led_e = tmp_e / "led.jsonl"
        (tmp_e / "cfg.yaml").write_text(
            "version: 1\nledger:\n  file: %s\n  rotate_bytes: 8388608\n  tail_bytes: 524288\n"
            "  max_today_runs: 500\n" % str(led_e).replace("\\", "/"), encoding="utf-8")
        os.environ["DSQ_TASK_LEDGER"] = str(led_e)
        os.environ["DSQ_TASK_RUNDIR"] = str(tmp_e / "locks")
        os.environ["DSQ_TASK_CONSOLE_CONFIG"] = str(tmp_e / "cfg.yaml")

        probe = tmp_e / "probe_stdio.py"
        probe.write_text(
            "# -*- coding: utf-8 -*-\n"
            "import sys\n"
            "print('encoding=%s' % sys.stdout.encoding)\n"
            "print('\\u52fe\\u52fe=\\u2713 \\u4e2d\\u6587=\\u5bbd\\u5ea6')\n",
            encoding="utf-8")
        runner = BASE / "data" / "task_run.py"
        base_env = dict(os.environ)

        import subprocess as sp
        r1 = sp.run([sys.executable, "-B", "-X", "utf8", str(runner), "--task", "E-PROBE",
                     "--script", str(probe), "--source", "guard", "--"],
                    cwd=str(BASE), env=base_env, capture_output=True, timeout=120)
        o1 = r1.stdout.decode("utf-8", "replace")
        check("E2 打印「✓/中文」的子任务经包装器 rc==0",
              r1.returncode == 0 and "\u2713" in o1 and "\u5bbd\u5ea6" in o1,
              "rc=%s 输出=%r" % (r1.returncode, o1.strip()[:120]))

        from data import task_runs as tr
        tr.config(reload=True)
        tail1 = ""
        for rec in tr.records(limit=400):
            if rec.get("name") == "E-PROBE" and rec.get("phase") == "end":
                tail1 = str(rec.get("tail") or "")
        check("E3 台账 tail 中文正确（无 UnicodeEncodeError / 无乱码）",
              "\u2713" in tail1 and "\u5bbd\u5ea6" in tail1 and "UnicodeEncodeError" not in tail1,
              "tail=%r" % tail1[:120])

        # E4：包装器自身 stdout 若是 cp936（计划任务就是这样），转发中文也不许崩、且必须留下 end
        env4 = dict(base_env)
        env4["PYTHONIOENCODING"] = "gbk"
        r2 = sp.run([sys.executable, "-B", "-X", "utf8", str(runner), "--task", "E-PROBE-GBK",
                     "--script", str(probe), "--source", "guard", "--"],
                    cwd=str(BASE), env=env4, capture_output=True, timeout=120)
        o2 = r2.stdout.decode("utf-8", "replace")
        ends = [q for q in tr.records(limit=400)
                if q.get("name") == "E-PROBE-GBK" and q.get("phase") == "end"]
        check("E4 包装器自身 stdout=cp936 时仍 rc==0 且留下 end 记录（_safe_stdio）",
              r2.returncode == 0 and "\u2713" in o2 and len(ends) == 1,
              "rc=%s end=%d 输出=%r" % (r2.returncode, len(ends), o2.strip()[:120]))

        # E5：混合编码流（Python 打 utf-8 + 内嵌外部工具打 GBK）必须逐行各自解对
        #     —— 整块回落 GBK 会把 utf-8 的中文写成乱码（实测 `✓`→`鉁?`、`宽度`→`瀹藉害`）
        mixed = tmp_e / "probe_mixed.py"
        mixed.write_text(
            "# -*- coding: utf-8 -*-\n"
            "import sys\n"
            "print('\\u2713 \\u5bbd\\u5ea6=5553')\n"                      # utf-8 行
            "sys.stdout.flush()\n"
            "sys.stdout.buffer.write('\\u5931\\u8d25'.encode('gbk') + b'\\r\\n')\n"   # GBK 行
            "sys.stdout.buffer.flush()\n"
            "print('\\u7ed3\\u675f\\u4e86')\n",                          # 再一行 utf-8
            encoding="utf-8")
        r3 = sp.run([sys.executable, "-B", "-X", "utf8", str(runner), "--task", "E-MIXED",
                     "--script", str(mixed), "--source", "guard", "--"],
                    cwd=str(BASE), env=base_env, capture_output=True, timeout=120)
        tail3 = ""
        for rec in tr.records(limit=400):
            if rec.get("name") == "E-MIXED" and rec.get("phase") == "end":
                tail3 = str(rec.get("tail") or "")
        check("E5 混合编码流逐行解对（utf-8 行与 GBK 行都不乱码）",
              r3.returncode == 0 and "\u2713" in tail3 and "\u5bbd\u5ea6" in tail3
              and "\u5931\u8d25" in tail3 and "\u7ed3\u675f\u4e86" in tail3,
              "rc=%s tail=%r" % (r3.returncode, tail3[:140]))
    except Exception as e:
        check("E 组整体执行", False, "%s: %s" % (type(e).__name__, e))
    finally:
        for k, v in old_env_e.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        try:
            from data import task_runs as tr
            tr.config(reload=True)
        except Exception:
            pass
        shutil.rmtree(tmp_e, ignore_errors=True)

    # ── F 组：前端接线（只读文本；守卫**不点按钮、不触发任务**）───────────────────────────
    # 后端有能力 ≠ 页面点得到。这一组把「一键补跑」与「已禁用说明」的接线钉在文件里：
    # 谁把 data-tk-scope / loadTaskChip / disabled_hint 删了，这里立刻红。
    print("\n── F 组：前端接线（一键补跑 / 已禁用说明）──")
    try:
        data_html = (BASE / "ui_v2" / "pages" / "data.html").read_text(encoding="utf-8")
        portal_html = (BASE / "ui_v2" / "pages" / "portal.html").read_text(encoding="utf-8")
        check("F1 「任务」页：补跑按钮按 missed_runnable 渲染 + POST {scope:'missed'} + 已禁用行有说明",
              'data-tk-scope="missed"' in data_html and "missed_runnable" in data_html
              and "{ scope: scope }" in data_html and "r.disabled" in data_html
              and "不会执行" in data_html and "tkDisabledMark" in data_html)
        check("F2 门户状态条：已错过数量胶囊（点击补跑）与已禁用计数接线齐全",
              'id="tk-sum-slot"' in portal_html and "function loadTaskChip" in portal_html
              and 'data-tk-scope="missed"' in portal_html and "missed_runnable" in portal_html
              and "已错过任务" in portal_html and "已禁用 " in portal_html
              and "getElementById('summary-box')" in portal_html
              and "setInterval(loadTaskChip" in portal_html)
        check("F3 「已禁用」说明文案来自配置（页面零硬编码）",
              "disabled_hint" in data_html and "disabled_hint" in portal_html
              and bool(((real.get("display") or {}).get("disabled_hint") or "")))
    except Exception as e:
        check("F 组整体执行", False, "%s: %s" % (type(e).__name__, e))

    # ── G 组：「最近一次」失败原因翻译（★2026-10-09 业主报障 rc=1 · manual）──────────────
    # 纯函数对拍 + 只读接线检查；**不触发任何任务**。钉住三件事：词典命中、顺序不越位、
    # 未命中时回落 tail 末行（绝不编造原因），以及页面不再把裸 rc=1 / sqlite 回溯铺出来。
    print("\n── G 组：「最近一次」人话文案（失败原因翻译）──")
    try:
        from deck.live_api import _tk_fail_reason as _fr
        _lres = real.get("last_result") or {}
        _reasons = _lres.get("fail_reasons") or []
        _tail = ("Traceback (most recent call last):\n"
                 "  File \"...\\data\\migration\\p11_moneyflow.py\", line 245, in <module>\n"
                 "    con.executemany(INS, rows)\n"
                 "sqlite3.OperationalError: database is locked")
        check("G1 词典命中：`database is locked` → 数据库被占用（另一个任务正在写同一张表）",
              _fr(_tail, _reasons) == "数据库被占用（另一个任务正在写同一张表）",
              "得到 %r" % _fr(_tail, _reasons))
        check("G2 从上往下命中第一条（不越位）",
              _fr("UnicodeEncodeError: 'gbk' codec x\nPermissionError: y", _reasons)
              == "输出编码错误（控制台编码写不了该字符）",
              "得到 %r" % _fr("UnicodeEncodeError: 'gbk' codec x\nPermissionError: y", _reasons))
        _fb = _fr("boom: 完全没见过的输出", _reasons, _lres)
        _flbl = str(_lres.get("fallback_label") or "日志末行：")
        check("G3 未命中（词典+结构化）⇒ 回落 tail 末行（前缀「日志末行：」、截断 ≤60 字，绝不编造）；空 tail ⇒ 空串",
              _fb.startswith(_flbl) and "boom" in _fb and len(_fb) <= len(_flbl) + 80
              and _fr("", _reasons, _lres) == ""
              and _fr("a\n\n   \n", _reasons, _lres) == _flbl + "a",
              "fallback=%r empty=%r" % (_fb[:40], _fr("", _reasons, _lres)))
        check("G4 配置齐备（四种来源 + 三种短语 + ≥10 条二元原因表）",
              {"manual", "scheduled", "watcher", "ledger"} <= set(_lres.get("source_labels") or {})
              and all(_lres.get(k) for k in ("ok_text", "fail_text", "never_text"))
              and len(_reasons) >= 10 and all(len(x) == 2 for x in _reasons),
              "reasons=%d" % len(_reasons))
        check("G5 页面/接口接线（不再透出裸 rc=1 · manual 与整段 sqlite 回溯）",
              "r.last_text" in data_html and "r.last_reason" in data_html and "tk-fail" in data_html
              and '"last_text"' in api_src and "_tk_fail_reason" in api_src
              and "'>' + esc(r.last_tail) + '</div>'" not in data_html)
        # ★台账 tail 用 `" | "` 连接多行（见 data/task_run.py）⇒ 翻译前必须先还原成行，
        #   否则被分隔符切开的关字扫不到、回落也会整段吐出来（业主看到的仍是天书）。
        _sep = "junk line | sqlite3.OperationalError: database is locked"
        check("G6 台账 `\" | \"` 分隔符先还原再匹配/回落",
              _fr(_sep, _reasons, _lres) == "数据库被占用（另一个任务正在写同一张表）"
              and _fr("只 有 一 行 | 末尾这行才是真话", _reasons, _lres) == _flbl + "末尾这行才是真话",
              "sep=%r fb=%r" % (_fr(_sep, _reasons, _lres),
                                _fr("只 有 一 行 | 末尾这行才是真话", _reasons, _lres)))
        # ★300 字尾巴必须留住「最后一行」且**最后一段自己超预算时不能被切掉尾部**：mark_end()
        #   还会 [:300] 再截一次，所以包装器要「从尾部整段保留 + 末段超预算保头部」（data/task_run.py）。
        run_src = (BASE / "data" / "task_run.py").read_text(encoding="utf-8", errors="replace")
        check("G7 台账尾巴从尾部整段保留；末段超预算取头部 299 字 + 「…」（步骤名不被切半）",
              "for sg in (x for x in reversed(segs) if x):" in run_src
              and 'chunks.append(sg[:299] + "…")' in run_src
              and 'tail = " | ".join(reversed(chunks))' in run_src
              and "while len(tail) > 300" not in run_src)
        # ★2026-10-09：写同一个库（moneyflow.db::moneyflow_daily）的两个任务都必须有「写锁退避重试」。
        #   实测根因 = busy 超时(60s) < 对手持锁时长(~100s+)（判别实验 _tmp/lock_deep.py：busy 60s→65.3s
        #   抛 database is locked；busy 180s→89.0s 成功）⇒ 主修 = 逐票提交（持锁毫秒级）+ busy_timeout=180000；
        #   write_retry 是第三层兜底（对手持锁超过 180s 时把硬失败变成有界等待）。两者都要在。
        _sync = (BASE / "data" / "sync_astock_data.py").read_text(encoding="utf-8", errors="replace")
        _p11 = (BASE / "data" / "migration" / "p11_moneyflow.py").read_text(encoding="utf-8", errors="replace")
        check("G8 写同一张表的两个任务都有写锁退避重试（含 rollback 再试）",
              "def write_retry" in _sync and "write_retry(con, _flush)" in _sync
              and "con.rollback()" in _sync
              and "def write_retry" in _p11 and "write_retry(_flush)" in _p11
              and "con.rollback()" in _p11)
        # ★2026-10-10 业主报障「原样输出：[…] 运行记录: status=failed reason=4 个步骤失败 f」：
        #   这条行的生产者唯一（data/daily_pipeline.py::write_run_record），必须**结构化**翻成人话
        #   （几个步骤失败 + 分别是哪个 + 明细日志），优先于关键词词典；读不出步骤名时不许猜。
        _rr = _lres.get("run_record") or {}
        _tail4 = ("=== 每日数据管道完成（失败步骤 4: a, b）=== | "
                  "[2026-10-09 23:26:07] 运行记录: status=failed  reason=4 个步骤失败  "
                  "failed_steps=个股资金流日更, 择时红绿灯（超时 >120s）, 因子归因库（推荐质量）, 统一查询库 unified.db")
        _r4 = _fr(_tail4, _reasons, _lres, "20261010")
        _t34 = ("[2026-10-09 03:37:11] 运行记录: status=failed  reason=34 个步骤失败  failed_steps="
                + ", ".join("步骤%02d（超时 >7200s）" % i for i in range(1, 35)))
        _r34 = _fr(_t34, _reasons, _lres, "20261010")
        check("G9 结构化日志（运行记录）优先于词典：说出步骤名与明细日志；名字超上限折成「等 N 个」",
              _rr.get("marker") and _rr.get("steps_key") and int(_rr.get("max_names", 0)) >= 1
              and _r4.startswith("跑批有 4 个步骤失败：") and "统一查询库 unified.db" in _r4
              and "daily_pipeline_20261009.log" in _r4
              and _r34.startswith("跑批有 34 个步骤失败：") and "等 34 个" in _r34
              and "daily_pipeline_20261009.log" in _r34,
              "4步=%r 34步=%r" % (_r4[:60], _r34[:60]))
        # ★R736（2026-12-02 业主截图「跑批有 3 个步骤失败」但实际只有 1 步失败）：
        #   台账 tail 是 300 字截断的整行，`failed_steps=` 后面还跟着 `skipped_steps=` / `dedup_steps=`，
        #   旧实现只按逗号切 ⇒ 把「跳过/去重」的步骤也算成失败。这里钉住真实 tail 形态。
        _tail_skip = ("[2026-12-02 05:25:02] 运行记录: status=failed  reason=1 个步骤失败  "
                      "failed_steps=择时红绿灯（超时 >1200.0s）  "
                      "skipped_steps=日线增量（a-stock-data 腾讯批量）（exit=2 本轮不适用）  "
                      "dedup_steps=个股资金流日更（已由 LWQuant-Moneyflow 于 2026-12-01 20:32:40 完成）, "
                      "分钟数据回填（a-stock-data 源）（已由 LWQuant-MinuteBackfill 于 2026-12-01 20:06:03 完成）, "
                      "沪深300指数刷新（…")
        _r1 = _fr(_tail_skip, _reasons, _lres, "20261202")
        check("G9c ★R736：failed_steps 之后的 skipped/dedup 段不得被算成失败（1 步就是 1 步）",
              _r1.startswith("跑批有 1 个步骤失败：") and "择时红绿灯" in _r1
              and "dedup" not in _r1 and "分钟数据回填" not in _r1,
              _r1[:90])
        check("G9b 结构化日志不越位：status=ok 不报失败；读不出步骤名 ⇒ 回落原文而**不猜**",
              _fr("[2026-10-10 00:26:56] 运行记录: status=ok", _reasons, _lres)
              == _flbl + "运行记录: status=ok"
              and _fr("运行记录: status=failed  failed_steps=", _reasons, _lres)
              == _flbl + "运行记录: status=failed  failed_steps=")
        # ★2026-10-10 业主报障「同一段原因显示两遍」：last_text 只留「结果（rc=）· 来源」摘要，
        #   原因只由 last_reason 承载（页面单独渲染一次红色小字）。
        check("G10 「最近一次」原因不重复渲染（last_text 不再拼原因，页面只渲染一次 last_reason）",
              'last_text += "："' not in api_src
              and '" · " + last_source_label' in api_src
              and "r.last_reason" in data_html and "tk-fail" in data_html)
        # ★2026-10-10 业主报障「本日错过 1 个时点」：那行其实跑过（失败）⇒ 两种口径必须分开、且走配置。
        _prog = real.get("progress") or {}
        check("G11 「已错过」两种口径（跑过但失败 / 到点没跑）走配置，页面零硬编码",
              "{n}" in str(_prog.get("missed_no_run_text") or "")
              and "{n}" in str(_prog.get("missed_failed_text") or "")
              and '"missed_text"' in api_src and "missed_failed_text" in api_src
              and "r.missed_text" in data_html
              and "'本日错过 ' + nm(r.missed)" not in data_html)
    except Exception as e:
        check("G 组整体执行", False, "%s: %s" % (type(e).__name__, e))

    # ── H 组：★2026-10-13 R344 外部中断（机器睡眠/关机 ⇒ 系统收回进程）与电源取证 ──────────
    # 业主报障原文（「数据」→「任务」→ LWQuant-DevDriver 行）：
    #   `2026-10-13 18:22:15 任务被终止（rc=1073807364） · 计划 · ⚠ 已超过刷新窗口
    #    日志末行：Deck 守护: [18:00:03] Deck 守护: 健康 · 本日跑过但没成功（1 个时点）`
    # 实测根因（系统事件日志）：18:22:20 有用户模式程序调 SetSuspendState 请求睡眠 → 18:22:21
    #   进入睡眠（Kernel-Power 42，原因 Application API）→ 19:05:33 才恢复（RTC 冻住 ⇒ 19:05:31
    #   校时 +43 分钟），期间 DevDriver / MinuteBackfill / StockBasic 三个进程同时被系统以
    #   0x40010004 收回。⇒ 「日志末行」这种回落对这种 rc **零信息量**（计划任务拉起的运行没有
    #   包装器 stdout 落盘文件，tail 只剩三行守护心跳）。
    # 本组钉四件事：① 这类 rc 说清"被谁收回"而不是回落到零信息量的「日志末行」；② 因果证据只在
    #   系统事件日志里，取不到就不许编造；③ 中断码完全由配置决定（代码里没有第二份清单）；
    #   ④ 正在运行的行不许同时挂 ⚠「已超过刷新窗口」（自相矛盾）。
    print("\n── H 组：外部中断（系统收回进程）与电源取证 ──")
    tmp_h = Path(tempfile.mkdtemp(prefix="task_interrupt_guard_"))
    old_env_h = {k: os.environ.get(k) for k in
                 ("DSQ_TASK_LEDGER", "DSQ_TASK_RUNDIR", "DSQ_TASK_CONSOLE_CONFIG")}
    try:
        from data import task_runs as tr_h
        from data import task_schedule as tsm_h
        from data import sched_tasks as st_h
        from deck import live_api as la_h

        _ic_cfg = (real.get("last_result") or {}).get("interrupt") or {}
        _pc_cfg = real.get("power_events") or {}
        # ★2026-10-14 R345 修：本组的日期必须**随运行日派生** —— 原来把样本事件写成固定的
        #   `2026-10-13 18:22:xx`，而台账样本用今天（`_today_h`）⇒ 跨到 10-14 后再跑，「距 last_ts
        #   最近的一次睡眠」落在窗口（window_min=60）之外，电源证据合法地消失 ⇒ H5 假红。凡"同期"
        #   判据的样本，日期必须和被测行同一基准。
        _today_h = dt.datetime.now().strftime("%Y-%m-%d")
        _anchor_h = "%s 18:22:15" % _today_h
        _far_h = (dt.datetime.now() - dt.timedelta(days=2)).strftime("%Y-%m-%d 03:00:00")
        _led_h = tmp_h / "led.jsonl"
        _cfg_h = tmp_h / "cfg.yaml"
        _cfg_h.write_text(re.sub(r"(?m)^(\s*file:\s*)logs/task_runs\.jsonl\s*$",
                                 r"\g<1>" + str(_led_h).replace("\\", "/"),
                                 REAL.read_text(encoding="utf-8")), encoding="utf-8")
        os.environ["DSQ_TASK_LEDGER"] = str(_led_h)
        os.environ["DSQ_TASK_RUNDIR"] = str(tmp_h / "locks")
        os.environ["DSQ_TASK_CONSOLE_CONFIG"] = str(_cfg_h)
        tr_h.config(reload=True)

        _want_h = sorted(int(x) for x in (_ic_cfg.get("codes") or []))
        check("H1 中断码集合来自配置，判定覆盖「登记码 True / 其它 False」",
              sorted(tr_h.interrupt_codes()) == _want_h and bool(_want_h)
              and all(tr_h.is_interrupt(c) for c in _want_h)
              and not any(tr_h.is_interrupt(c) for c in (0, 1, -1, 267009, 999999))
              and tr_h.is_interrupt(None) is False and tr_h.is_interrupt("x") is False,
              "codes=%s" % sorted(tr_h.interrupt_codes()))
        _noic = tmp_h / "cfg_no_interrupt.yaml"
        _noic.write_text(re.sub(r"(?m)^(\s*)codes:\s*\[.*\]\s*$", r"\g<1>codes: []",
                                _cfg_h.read_text(encoding="utf-8")), encoding="utf-8")
        os.environ["DSQ_TASK_CONSOLE_CONFIG"] = str(_noic)
        tr_h.config(reload=True)
        check("H2 反证：把配置里的 codes 清空 ⇒ 中断类为空、登记码不再判为中断"
              "（代码里不许有第二份硬编码清单）",
              tr_h.interrupt_codes() == set() and tr_h.is_interrupt(1073807364) is False,
              "codes=%s" % sorted(tr_h.interrupt_codes()))
        os.environ["DSQ_TASK_CONSOLE_CONFIG"] = str(_cfg_h)
        tr_h.config(reload=True)

        _evs = [{"t": "%s 18:22:20" % _today_h, "id": 187},
                {"t": "%s 18:22:21" % _today_h, "id": 42},
                # Id=107 带着被冻住的钟（18:22:24 是假象）：真正的唤醒在 19:05:35
                {"t": "%s 18:22:24" % _today_h, "id": 107,
                 "p": "Microsoft-Windows-Kernel-Power"},
                {"t": "%s 19:05:35" % _today_h, "id": 1,
                 "p": "Microsoft-Windows-Power-Troubleshooter"}]
        _ph_pair = la_h._tk_power_phrase(_anchor_h, _evs, _ic_cfg, _pc_cfg)
        _ph_far = la_h._tk_power_phrase(_far_h, _evs, _ic_cfg, _pc_cfg)
        _ph_only = la_h._tk_power_phrase(_anchor_h, _evs[:2], _ic_cfg, _pc_cfg)
        check("H3 电源时间线（纯函数）：请求睡眠 + 进入睡眠 + 恢复 ⇒ 说清停摆时长"
              "（★取窗口内**最后**一次唤醒：Id=107 会带冻住的钟给出偏早的假时刻，"
              "真值由「电源疑难解答」给出）；无同期睡眠事件 ⇒ 空串（绝不硬凑因果）；"
              "只有睡眠无恢复 ⇒ 明说「无恢复记录」",
              "43" in _ph_pair and "18:22" in _ph_pair and "19:05" in _ph_pair
              and "请求睡眠" in _ph_pair and _ph_far == ""
              and "无恢复记录" in _ph_only,
              "pair=%r far=%r sleep_only=%r" % (_ph_pair[:120], _ph_far, _ph_only[:120]))
        check("H4 新配置齐备：interrupt 三要素（codes / reason_text 带 {rc} / 三条电源句式带占位符）"
              "＋ power_events 开关、查询码与 true-wake 提供程序白名单，且 kinds 覆盖 query_ids",
              bool(_ic_cfg.get("codes"))
              and all(isinstance(int(x), int) for x in _ic_cfg["codes"])
              and "{rc}" in str(_ic_cfg.get("reason_text") or "")
              and all("{" in str(_ic_cfg.get(k) or "")
                      for k in ("power_hint", "power_pair", "power_sleep_only"))
              and "{n}" in str(_ic_cfg.get("today_text") or "")
              and isinstance(_pc_cfg.get("enabled"), bool) and bool(_pc_cfg.get("query_ids"))
              and set(str(x) for x in _pc_cfg["query_ids"])
              <= set(str(k) for k in (_pc_cfg.get("kinds") or {}))
              and "Microsoft-Windows-Power-Troubleshooter" in
              [str(x) for x in (_pc_cfg.get("wake_providers") or [])],
              "query_ids=%s kinds=%s wake_providers=%s"
              % (_pc_cfg.get("query_ids"), sorted(_pc_cfg.get("kinds") or {}),
                 _pc_cfg.get("wake_providers")))

        # H5–H7b：真接口端到端（临时台账 + 打桩排期/回读/电源探针；**不触发任何任务**）
        _old_ts = (dt.datetime.now() - dt.timedelta(days=3)).strftime("%Y-%m-%d %H:%M:%S")
        _zero_tail = "[2026-10-13 18:00:03] Deck 守护: [18:00:03] Deck 守护: 健康"
        with open(_led_h, "a", encoding="utf-8") as fh:
            for rec in (
                # 被试：中断（零信息量 tail —— 原来这行的「日志末行」就长这样）
                {"name": "LWQuant-DevDriver", "phase": "end", "rc": 1073807364, "dur_s": 1334.3,
                 "source": "scheduled", "ts": "%s 18:22:15" % _today_h, "tail": _zero_tail},
                # 对照：任务**自身**失败（必须仍然走词典 / 日志末行回落链）
                {"name": "LWQuant-StockBasic", "phase": "end", "rc": 1, "dur_s": 12.0,
                 "source": "scheduled", "ts": "%s 18:40:00" % _today_h, "tail": _zero_tail},
                # stale / 运行中：3 天前跑成功过（last_ts 远早于 fresh_run_sec）
                {"name": "LWQuant-PlanMonitor", "phase": "end", "rc": 0, "dur_s": 5.0,
                 "source": "scheduled", "ts": _old_ts},
            ):
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

        _o_due_h, _o_ms_h = tsm_h.due_so_far, tsm_h.missed_slots
        _o_probe_h, _o_state_h = la_h._tk_probe, st_h.probe_state
        _o_pwr_h = la_h._tk_power_events
        try:
            tsm_h.due_so_far = lambda sc, now: 1
            tsm_h.missed_slots = lambda *a, **k: 1
            la_h._tk_probe = lambda *a, **k: {"available": True, "reason": "", "total": 0,
                                              "schtasks_total": 0, "tasks": {}}
            st_h.probe_state = lambda *a, **k: {}
            _dd = {}
            for _tag, _evs_stub in (("有证据", _evs), ("无证据", [])):
                la_h._tk_power_events = (lambda *a, _e=_evs_stub, **k:
                                         {"ok": bool(_e), "events": list(_e), "note": "guard"})
                try:
                    _dd[_tag] = la_h.live_task_console()
                except Exception as e:                                 # noqa: BLE001
                    _dd[_tag] = {"error": "%s: %s" % (type(e).__name__, e)}
            _m_ev = {r.get("name"): r for r in ((_dd.get("有证据") or {}).get("rows") or [])}
            _m_no = {r.get("name"): r for r in ((_dd.get("无证据") or {}).get("rows") or [])}
            _dev = _m_ev.get("LWQuant-DevDriver") or {"error": (_dd.get("有证据") or {}).get("error")}
            _dev_no = _m_no.get("LWQuant-DevDriver") or {}
            _bad = _m_ev.get("LWQuant-StockBasic") or {}
            _pm = _m_ev.get("LWQuant-PlanMonitor") or {}
            _itpl = str((real.get("progress") or {}).get("missed_interrupted_text") or "")
            check("H5 端到端（业主报障那一行）：rc=1073807364 + 零信息量 tail ⇒ 说清「被系统收回」"
                  "并拼上同期电源证据（停摆 43 分钟），**不得**回落成「日志末行：…」；"
                  "今日失败全属中断 ⇒「已错过」换 interrupted 说法",
                  _dev.get("last_interrupt") is True
                  and "系统" in str(_dev.get("last_reason") or "")
                  and "18:22" in str(_dev.get("last_reason") or "")
                  and "日志末行" not in str(_dev.get("last_reason") or "")
                  and str(_dev.get("missed_text") or "") == _itpl.replace("{n}", "1"),
                  "中断行：last_interrupt=%s missed_text=%r reason=%r"
                  % (_dev.get("last_interrupt"), _dev.get("missed_text"),
                     str(_dev.get("last_reason") or "")[:150]))
            _rtpl = str(_ic_cfg.get("reason_text") or "").replace("{rc}", "1073807364")
            check("H5b 取不到电源证据 ⇒ 只留基础文案（仍不回落「日志末行」，也**不编造**因果："
                  "文案必须与配置逐字一致）",
                  _dev_no.get("last_interrupt") is True
                  and bool(_rtpl) and str(_dev_no.get("last_reason") or "") == _rtpl,
                  "reason=%r 期望=%r" % (str(_dev_no.get("last_reason") or "")[:120], _rtpl[:120]))
            _flbl_h = str((real.get("last_result") or {}).get("fallback_label") or "日志末行：")
            check("H6 对照（不许误伤真失败）：rc=1 + 同样的零信息量 tail ⇒ last_interrupt=False，"
                  "仍走原回落链（「日志末行：」）且 missed 仍用 failed 说法",
                  _bad.get("last_interrupt") is False
                  and str(_bad.get("last_reason") or "").startswith(_flbl_h)
                  and "被系统强制终止" not in str(_bad.get("last_reason") or "")
                  and "跑过但没成功" in str(_bad.get("missed_text") or ""),
                  "对照行：last_interrupt=%s reason=%r missed_text=%r"
                  % (_bad.get("last_interrupt"), str(_bad.get("last_reason") or "")[:120],
                     _bad.get("missed_text")))
            check("H7 ⚠「已超过刷新窗口」与 missed 同尺：本日真错过 + 非运行中 ⇒ 挂 ⚠",
                  _pm.get("stale") is True and int(_pm.get("missed") or 0) > 0
                  and _pm.get("running") in (False, None),
                  "stale=%s missed=%s state=%s last=%s"
                  % (_pm.get("stale"), _pm.get("missed"), _pm.get("state"), _pm.get("last_ts")))
            # 真锁（当前进程 pid）⇒ running：时效由 running 表达，⚠ 必须消失
            #   ★业主现场那一行正是「运行中」与「⚠ 已超过刷新窗口」同时出现（自相矛盾）
            tr_h.mark_start("LWQuant-PlanMonitor", "guard", "guard-probe", os.getpid())
            try:
                _dd_r = la_h.live_task_console()
            except Exception as e:                                     # noqa: BLE001
                _dd_r = {"error": "%s: %s" % (type(e).__name__, e)}
            _pm_r = {r.get("name"): r for r in (_dd_r.get("rows") or [])}.get("LWQuant-PlanMonitor") or {}
            check("H7b 同一行改成「正在运行」后 ⇒ stale=False（运行中的行不许再喊「已超过刷新窗口」）",
                  _pm_r.get("running") is True and _pm_r.get("stale") is False,
                  "running=%s stale=%s state=%s" % (_pm_r.get("running"), _pm_r.get("stale"),
                                                    _pm_r.get("state")))
            tr_h.clear_lock("LWQuant-PlanMonitor")

            # H9：本日**另有**一次中断，而最近一次已是成功的补跑（进度 100%）⇒ 中断痕迹不得消失
            #   （业主现场就是"补跑成功后这行看起来完全正常"，机器睡过这一事实必须留痕）
            _notetpl = str(_ic_cfg.get("today_text") or "")
            with open(_led_h, "a", encoding="utf-8") as fh:
                for rec in (
                    {"name": "LWQuant-DevDriver", "phase": "end", "rc": 1073807364, "dur_s": 60.0,
                     "source": "scheduled", "ts": "%s 19:30:00" % _today_h, "tail": _zero_tail},
                    {"name": "LWQuant-DevDriver", "phase": "end", "rc": 0, "dur_s": 30.0,
                     "source": "manual", "ts": "%s 19:45:00" % _today_h, "tail": "ok"},
                ):
                    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            la_h._tk_power_events = lambda *a, **k: {"ok": True, "events": list(_evs), "note": "guard"}
            try:
                _dd_n = la_h.live_task_console()
            except Exception as e:                                     # noqa: BLE001
                _dd_n = {"error": "%s: %s" % (type(e).__name__, e)}
            _dev_n = {r.get("name"): r for r in (_dd_n.get("rows") or [])}.get("LWQuant-DevDriver") or {}
            _exp_note = _notetpl.replace("{n}", "2")        # 本日两条中断记录（18:22 与 19:30）
            check("H9 本日「另有」中断（最近一次已是成功的补跑、进度 100%）⇒ 仍留痕 interrupt_note；"
                  "最近一次本身就是中断时该字段为空（同一件事不说两遍）",
                  _dev_n.get("last_interrupt") is False and bool(_notetpl)
                  and str(_dev_n.get("interrupt_note") or "") == _exp_note
                  and str(_dev.get("interrupt_note") or "") == "",
                  "补跑行 note=%r 期望=%r；中断行 note=%r"
                  % (_dev_n.get("interrupt_note"), _exp_note, _dev.get("interrupt_note")))

            # H9b：同一件事不说两遍 —— 「已错过」文案已经在说"本日 N 个时点被系统中断"时，
            #   留痕行必须为空（否则同一句话在一格里出现两遍，正是业主最烦的那种噪声）
            tsm_h.due_so_far = lambda sc, now: 2                       # 多要一个时点 ⇒ 真有"错过"
            try:
                _dd_d = la_h.live_task_console()
            except Exception as e:                                     # noqa: BLE001
                _dd_d = {"error": "%s: %s" % (type(e).__name__, e)}
            _dev_d = {r.get("name"): r for r in (_dd_d.get("rows") or [])}.get("LWQuant-DevDriver") or {}
            check("H9b 去重：「已错过」文案已在说「被系统中断」时 ⇒ 留痕行必须为空（同一句话不出两遍）",
                  int(_dev_d.get("missed") or 0) > 0
                  and "被系统中断" in str(_dev_d.get("missed_text") or "")
                  and str(_dev_d.get("interrupt_note") or "") == "",
                  "missed=%s missed_text=%r note=%r"
                  % (_dev_d.get("missed"), _dev_d.get("missed_text"), _dev_d.get("interrupt_note")))
            tsm_h.due_so_far = lambda sc, now: 1
        finally:
            tsm_h.due_so_far, tsm_h.missed_slots = _o_due_h, _o_ms_h
            la_h._tk_probe, st_h.probe_state = _o_probe_h, _o_state_h
            la_h._tk_power_events = _o_pwr_h

        check("H8 页面/接口接线：行字段 last_interrupt/interrupt_note 被下发、页面分别改用琥珀色"
              "（tk-warn）与留痕行，把「系统收回」与红色「任务失败」区分开",
              "last_interrupt" in api_src and "_tk_power_events" in api_src
              and "_tk_power_phrase" in api_src and "is_interrupt" in api_src
              and 'interrupt_note = ""' in api_src
              and "r.last_interrupt" in data_html and "tk-warn" in data_html
              and "r.interrupt_note" in data_html and "'tk-fail'" in data_html)
    except Exception as e:
        check("H 组整体执行", False, "%s: %s" % (type(e).__name__, e))
    finally:
        for k, v in old_env_h.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        try:
            from data import task_runs as tr
            tr.config(reload=True)
        except Exception:
            pass
        shutil.rmtree(tmp_h, ignore_errors=True)

    # ── I 组：★2026-10-14 R345 业主「修复尚未修复的三项」────────────────────────────────────
    # ① LWQuant-TickCollect 10 只全部 `[FAIL] ModuleNotFoundError` 却 rc=0 ⇒ 页面那片绿是假的；
    # ② LWQuant-IndexValuation / LWQuant-AdataHotRank 18:05/18:10 `URLError [WinError 10054]` rc=1
    #    （瞬时网络，手工补跑即成功）⇒ 该有界重试；
    # ③ 计划任务拉起的运行**没有** stdout 落盘文件（只有页面手动触发才写 logs/task_manual_*.log）
    #    ⇒ 「日志末行」只能回落到守护心跳，业主看不到真正的错误。
    # 本组钉四件事：① rc=0 但输出里有失败 ⇒ 降档（页面琥珀 + 原因），判据/文案全在配置里；
    #   ② 重试只认配置 retry.markers（代码里没有第二份清单）、rc=0/次数用尽一律不重试；
    #   ③ 每条运行落一份 logs/task_<source>_<name>_<ts>.log 且路径进台账 end 事件；
    #   ④ 回落时先去那份日志里找真正的错误行，路径越界/缺失一律不崩、不编造。
    print("\n── I 组：rc=0 但零产出 / 网络类重试 / 运行日志落盘 ──")
    tmp_i = Path(tempfile.mkdtemp(prefix="task_degraded_guard_"))
    old_env_i = {k: os.environ.get(k) for k in
                 ("DSQ_TASK_LEDGER", "DSQ_TASK_RUNDIR", "DSQ_TASK_CONSOLE_CONFIG", "DSQ_TASK_LOG",
                  "DSQ_TASK_LOG_REDIRECTED")}
    _probe_py = BASE / "data" / "_guard_probe_net.py"
    _scan_log = BASE / "logs" / "_guard_r345_scan.log"
    _guard_logs = []
    try:
        from data import task_run as trun_i
        from data import task_runs as tr_i2
        from data import task_schedule as tsm_i
        from data import sched_tasks as st_i
        from deck import live_api as la_i

        _retry_cfg = dict(real.get("retry") or {})
        _deg_cfg = dict(((real.get("last_result") or {}).get("degraded")) or {})
        _scan_cfg = dict(((real.get("last_result") or {}).get("log_scan")) or {})
        check("I1 新配置齐备：retry（开关/次数/间隔/markers）、degraded（开关/阈值/marker/文案带 {n} 与 "
              "{sample}）、log_scan（开关/字节/行数/markers/hint 带 {log}）＋ result_labels 有 rc=4",
              bool(_retry_cfg.get("enabled")) and int(_retry_cfg.get("max") or 0) >= 1
              and bool(_retry_cfg.get("markers")) and int(_retry_cfg.get("delay_sec") or -1) >= 0
              and bool(_deg_cfg.get("enabled")) and int(_deg_cfg.get("min_fail") or 0) >= 1
              and bool(_deg_cfg.get("fail_marker")) and bool(_deg_cfg.get("label"))
              and "{n}" in str(_deg_cfg.get("reason") or "")
              and "{sample}" in str(_deg_cfg.get("reason") or "")
              and bool(_scan_cfg.get("enabled")) and bool(_scan_cfg.get("markers"))
              and int(_scan_cfg.get("max_bytes") or 0) >= 1024
              and int(_scan_cfg.get("lines") or 0) >= 1
              and "{log}" in str(_scan_cfg.get("hint") or "")
              and "4" in (real.get("result_labels") or {}),
              "retry=%s degraded=%s log_scan=%s" % (_retry_cfg, _deg_cfg, _scan_cfg))

        _net_text = "URLError: <urlopen error [WinError 10054] 远程主机强迫关闭了一个现有的连接。>"
        _off = dict(_retry_cfg, markers=[])
        _noen = dict(_retry_cfg, enabled=False)
        check("I2 反证：retry.markers 清空 / enabled=false ⇒ 网络类失败也不再重试"
              "（重试判据只有配置一处，代码里没有第二份清单）",
              trun_i._retry_decision(1, _net_text, {"retry": _off}, 0) == (False, "")
              and trun_i._retry_decision(1, _net_text, {"retry": _noen}, 0) == (False, ""), "")
        _d1 = trun_i._retry_decision(0, _net_text, {"retry": _retry_cfg}, 0)
        _d2 = trun_i._retry_decision(4, "结论：10 只全部取数失败（0 只入库）", {"retry": _retry_cfg}, 0)
        _d3 = trun_i._retry_decision(1, _net_text, {"retry": _retry_cfg},
                                     int(_retry_cfg.get("max") or 1))
        _d4 = trun_i._retry_decision(1, _net_text, {"retry": _retry_cfg}, 0)
        check("I3 重试判据（纯函数）：rc=0 不重试、非网络类失败（rc=4 取数全失败）不重试、"
              "次数用尽不重试、命中 marker 才重试",
              _d1 == (False, "") and _d2 == (False, "") and _d3 == (False, "")
              and _d4[0] is True and "URLError" in _d4[1],
              "d1=%s d2=%s d3=%s d4=%s" % (_d1, _d2, _d3, _d4))

        _led_i = tmp_i / "led.jsonl"
        _cfg_i = tmp_i / "cfg.yaml"
        _cfg_text = re.sub(r"(?m)^(\s*file:\s*)logs/task_runs\.jsonl\s*$",
                           r"\g<1>" + str(_led_i).replace("\\", "/"),
                           REAL.read_text(encoding="utf-8"))
        _cfg_text = re.sub(r"(?m)^(\s*)delay_sec:\s*\d+.*$", r"\g<1>delay_sec: 0", _cfg_text)
        _cfg_i.write_text(_cfg_text, encoding="utf-8")
        os.environ["DSQ_TASK_LEDGER"] = str(_led_i)
        os.environ["DSQ_TASK_RUNDIR"] = str(tmp_i / "locks")
        os.environ["DSQ_TASK_CONSOLE_CONFIG"] = str(_cfg_i)
        os.environ.pop("DSQ_TASK_LOG", None)
        os.environ.pop("DSQ_TASK_LOG_REDIRECTED", None)
        tr_i2.config(reload=True)

        _today_i = dt.datetime.now().strftime("%Y-%m-%d")
        _zero_tail_i = "[2026-10-14 18:40:01] == 启动 == | [18:40:03] Deck 守护: 健康"
        _fail_tail = ("[FAIL] 601899.SH    ModuleNotFoundError: No module named 'datasource_fallback'"
                      " | [FAIL] 000333.SZ    ModuleNotFoundError: No module named 'datasource_fallback'"
                      " | 完成：写入 0 只 / 跳过 0 / 失败 10，共 0 行，用时 36.8s")
        with open(_led_i, "a", encoding="utf-8") as fh:
            for _rec in (
                {"name": "LWQuant-TickCollect", "phase": "end", "rc": 0, "dur_s": 36.8,
                 "source": "scheduled", "ts": "%s 18:40:00" % _today_i, "tail": _fail_tail},
                {"name": "LWQuant-LakeMatrix", "phase": "end", "rc": 0, "dur_s": 5.0,
                 "source": "scheduled", "ts": "%s 18:45:00" % _today_i,
                 "tail": "=== 每日数据管道完成 === 运行记录: status=ok"},
                {"name": "LWQuant-AdataHotRank", "phase": "end", "rc": 1, "dur_s": 3.0,
                 "source": "scheduled", "ts": "%s 18:05:00" % _today_i,
                 "tail": _zero_tail_i, "log": "logs/_guard_r345_scan.log"},
                {"name": "LWQuant-IndexValuation", "phase": "end", "rc": 1, "dur_s": 3.0,
                 "source": "scheduled", "ts": "%s 18:10:00" % _today_i,
                 "tail": _zero_tail_i, "log": "../outside_guard.log"},
            ):
                fh.write(json.dumps(_rec, ensure_ascii=False) + "\n")
        _scan_log.parent.mkdir(parents=True, exist_ok=True)
        _scan_log.write_text("start\n[FAIL] fetch_one 601899.SH URLError: [WinError 10054]\n",
                             encoding="utf-8")

        _o_due_i, _o_ms_i = tsm_i.due_so_far, tsm_i.missed_slots
        _o_probe_i, _o_state_i, _o_pwr_i = la_i._tk_probe, st_i.probe_state, la_i._tk_power_events
        try:
            tsm_i.due_so_far = lambda sc, now: 1
            tsm_i.missed_slots = lambda *a, **k: 0
            la_i._tk_probe = lambda *a, **k: {"available": True, "reason": "", "total": 0,
                                              "schtasks_total": 0, "tasks": {}}
            st_i.probe_state = lambda *a, **k: {}
            la_i._tk_power_events = lambda *a, **k: {"ok": False, "events": [], "note": "guard"}
            try:
                _dd_i = la_i.live_task_console()
            except Exception as e:                                 # noqa: BLE001
                _dd_i = {"error": "%s: %s" % (type(e).__name__, e)}
        finally:
            tsm_i.due_so_far, tsm_i.missed_slots = _o_due_i, _o_ms_i
            la_i._tk_probe, st_i.probe_state, la_i._tk_power_events = _o_probe_i, _o_state_i, _o_pwr_i
        _rows_i = {r.get("name"): r for r in (_dd_i.get("rows") or [])}
        _tc = _rows_i.get("LWQuant-TickCollect") or {}
        _lm = _rows_i.get("LWQuant-LakeMatrix") or {}
        check("I4 端到端：rc=0 + 输出里有 [FAIL] ⇒ 降档成配置里的「成功（部分失败）」并渲染原因；"
              "rc=0 且输出干净 ⇒ 不降档、成功也不渲染原因（不许喊狼来了）",
              _tc.get("degraded") is True and int(_tc.get("degraded_n") or 0) >= 2
              and str(_tc.get("last_label") or "") == str(_deg_cfg.get("label") or "")
              and str(_deg_cfg.get("fail_marker") or "[FAIL]") in str(_tc.get("last_reason") or "")
              and _lm.get("degraded") is False and str(_lm.get("last_reason") or "") == "",
              "TickCollect degraded=%s n=%s label=%r reason=%r ｜ LakeMatrix degraded=%s reason=%r"
              % (_tc.get("degraded"), _tc.get("degraded_n"), _tc.get("last_label"),
                 str(_tc.get("last_reason") or "")[:130], _lm.get("degraded"),
                 str(_lm.get("last_reason") or "")[:60]))
        _ah = _rows_i.get("LWQuant-AdataHotRank") or {}
        _iv = _rows_i.get("LWQuant-IndexValuation") or {}
        _flbl_i = str((real.get("last_result") or {}).get("fallback_label") or "日志末行：")
        check("I5 回落时先去这次运行的输出日志里找**真正的错误行**（并把日志路径一并给出）；"
              "路径越界（../）或文件缺失 ⇒ 回落旧文案、不崩、不编造",
              "WinError 10054" in str(_ah.get("last_reason") or "")
              and "（明细见 " in str(_ah.get("last_reason") or "")
              and str(_ah.get("last_log") or "") == "logs/_guard_r345_scan.log"
              and str(_iv.get("last_reason") or "").startswith(_flbl_i)
              and "WinError 10054" not in str(_iv.get("last_reason") or ""),
              "日志命中：%r ｜ 越界：%r"
              % (str(_ah.get("last_reason") or "")[:120], str(_iv.get("last_reason") or "")[:120]))

        # I6/I7：真跑一次包装器（子脚本故意命中网络 marker 且 rc=1）⇒ 必须落盘运行日志 + 重试一轮
        _probe_py.write_text(
            "import sys\n"
            "print('[FAIL] guard probe URLError: <urlopen error [WinError 10054]"
            " 远程主机强迫关闭了一个现有的连接。>')\n"
            "sys.exit(1)\n", encoding="utf-8")
        _rc_i = trun_i.main(["--task", "LWQuant-GuardProbe", "--script", str(_probe_py),
                             "--source", "scheduled"])
        _guard_logs = sorted((BASE / "logs").glob("task_scheduled_LWQuant-GuardProbe_*.log"))
        _le_i = tr_i2.last_ends().get("LWQuant-GuardProbe") or {}
        _glog_rel = str(_le_i.get("log") or "")
        _gtext = _guard_logs[-1].read_text(encoding="utf-8", errors="replace") if _guard_logs else ""
        check("I6 包装器给每条运行落盘输出日志：台账 end 事件带 log 字段、文件真实存在且含子进程输出",
              bool(_glog_rel) and (BASE / _glog_rel).is_file()
              and "urllib" not in _gtext and "URLError" in _gtext,
              "log=%r files=%d" % (_glog_rel, len(_guard_logs)))
        check("I7 网络类瞬时失败自动重试一轮（日志里两段 attempt；判据只在配置 retry.markers）",
              int(_rc_i) == 1 and _gtext.count("===== attempt") >= 2 and "URLError" in _gtext,
              "rc=%s attempts=%d" % (_rc_i, _gtext.count("===== attempt")))
        check("I8 页面/接口接线：degraded/degraded_n/last_log 被下发，页面把它们渲染成琥珀色并显示原因",
              '"degraded"' in api_src and '"degraded_n"' in api_src and '"last_log"' in api_src
              and "_tk_log_error_line" in api_src and "log_scan" in api_src
              and "r.degraded" in page and "r.last_interrupt || r.degraded" in page)
        # I9（★2026-10-14 实测缺陷）：「DSQ_TASK_LOG 只要声明了就算数」是错的 —— 它只说明日志**该在哪**，
        #    不能证明调用方真的在写（命令行设了它却无人重定向 ⇒ 台账记下不存在的路径、页面 last_log
        #    指向空气）。判据必须是显式声明「谁在写」：`DSQ_TASK_LOG_REDIRECTED=1`。
        _decl_log = tmp_i / "declared_only.log"
        os.environ["DSQ_TASK_LOG"] = str(_decl_log)
        os.environ.pop("DSQ_TASK_LOG_REDIRECTED", None)
        _rc_i9 = trun_i.main(["--task", "LWQuant-GuardProbe2", "--script", str(_probe_py),
                              "--source", "scheduled"])
        _le_i9 = tr_i2.last_ends().get("LWQuant-GuardProbe2") or {}
        _decl_ok = _decl_log.is_file() and "URLError" in _decl_log.read_text(encoding="utf-8",
                                                                           errors="replace")
        _caller_log = tmp_i / "caller_written.log"
        _caller_log.write_text("CALLER-WROTE\n", encoding="utf-8")
        os.environ["DSQ_TASK_LOG"] = str(_caller_log)
        os.environ["DSQ_TASK_LOG_REDIRECTED"] = "1"
        _rc_i9b = trun_i.main(["--task", "LWQuant-GuardProbe3", "--script", str(_probe_py),
                               "--source", "scheduled"])
        _le_i9b = tr_i2.last_ends().get("LWQuant-GuardProbe3") or {}
        _untouched = _caller_log.read_text(encoding="utf-8", errors="replace") == "CALLER-WROTE\n"
        check("I9 日志归属判据是「谁在写」的显式声明：只声明 DSQ_TASK_LOG ⇒ 包装器代写"
              "（台账路径真实存在且有内容）；同时声明 DSQ_TASK_LOG_REDIRECTED=1 ⇒ 包装器只记账、"
              "绝不碰调用方的文件",
              int(_rc_i9) == 1 and bool(_le_i9.get("log")) and _decl_ok
              and int(_rc_i9b) == 1 and bool(_le_i9b.get("log")) and _untouched,
              "declared=%s untouched=%s log9=%r log9b=%r"
              % (_decl_ok, _untouched, _le_i9.get("log"), _le_i9b.get("log")))
    except Exception as e:
        check("I 组整体执行", False, "%s: %s" % (type(e).__name__, e))
    finally:
        for k, v in old_env_i.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        try:
            from data import task_runs as tr
            tr.config(reload=True)
        except Exception:
            pass
        for _p in ([_probe_py, _scan_log] + list(_guard_logs)):
            try:
                if _p and Path(_p).is_file():
                    Path(_p).unlink()
            except Exception:
                pass
        shutil.rmtree(tmp_i, ignore_errors=True)

    # ── J 组：★2026-10-17 R353「本夜已补跑 N 次」角标 ────────────────────────────────
    #   业主原文：「页面目前靠「· 补跑」标签体现"被补跑修好"，尚未加「本夜已补跑 N 次」角标」。
    #   数据源 = `scripts/daily_retry.py` **每次运行都写**的 logs/daily_retry_state.json；
    #   本组用**临时状态文件**喂 deck.live_api._retry_badge()（不碰生产状态文件），再核对真机接口与页面接线。
    try:
        import json as _json

        from deck import live_api as _la

        rb = (_load(BASE / "config" / "task_console.yaml").get("retry_badge") or {})
        rb_ex = (_load(BASE / "config" / "task_console.yaml.example").get("retry_badge") or {})
        check("J1 retry_badge 段存在且 enabled", bool(rb.get("enabled")), "enabled=%r" % (rb.get("enabled"),))
        check("J2 .example 与真配置同键同形", rb_ex == rb, "example=%r" % (rb_ex,))
        _need = {"state_path", "done_text", "repaired_text", "pending_text", "capped_text",
                 "wait_text", "no_state_text", "row_text", "levels", "attach_tasks"}
        check("J3 模板/配色/挂载清单齐全", _need <= set(rb), "缺 %r" % sorted(_need - set(rb)))
        check("J4 五种 outcome 都有配色（done/wait/repaired/pending/capped）",
              {"done", "wait", "repaired", "pending", "capped"} <= set(rb.get("levels") or {}),
              "%r" % (rb.get("levels"),))
        check("J5 {n}/{max}/{why} 占位符出现在活跃模板里（页面不拼文案）",
              "{n}" in str(rb.get("pending_text")) and "{max}" in str(rb.get("pending_text"))
              and "{why}" in str(rb.get("capped_text")), "占位符齐全")

        _tmp = Path(tempfile.mkdtemp(prefix="r353badge_"))
        try:
            sp = _tmp / "daily_retry_state.json"

            def _case(oc, n=0, mx=3, why=""):
                return {"night": "2026-10-16", "attempts": n, "max_attempts": mx, "outcome": oc,
                        "last_why": why, "last_decide": oc, "last_ts": "2026-10-17 00:41:11"}

            cfg_b = {"retry_badge": dict(rb, state_path=str(sp))}
            b0 = _la._retry_badge(cfg_b)                       # ① 缺文件 ⇒ 尚未评估（灰）
            check("J6 状态文件不存在 ⇒ no_state_text + dim",
                  bool(b0) and b0["outcome"] == "no_state" and b0["level"] == "dim"
                  and b0["text"] == rb["no_state_text"], "b0=%r" % (b0,))
            sp.write_text(_json.dumps(_case("done"), ensure_ascii=False), encoding="utf-8")
            b1 = _la._retry_badge(cfg_b)                       # ② 无需补跑 ⇒ 绿
            check("J7 outcome=done ⇒ 「本夜补跑 0 次」+ ok + 无逐行小字",
                  bool(b1) and b1["outcome"] == "done" and b1["level"] == "ok" and b1["n"] == 0
                  and b1["text"] == rb["done_text"] and b1["row_text"] == "", "b1=%r" % (b1,))
            sp.write_text(_json.dumps(_case("repaired", n=2), ensure_ascii=False), encoding="utf-8")
            b2 = _la._retry_badge(cfg_b)                       # ③ 已被补跑修好 ⇒ 说清补了几次
            check("J8 outcome=repaired ⇒ 「已补跑 2 次 · 已修复成功」+ ok",
                  bool(b2) and b2["text"] == rb["repaired_text"].replace("{n}", "2") and b2["level"] == "ok",
                  "text=%r" % (b2.get("text") if b2 else None,))
            check("J9 n>0 ⇒ 逐行小字 row_text 生效（n=0 时不显示）",
                  bool(b2) and b2["row_text"] == rb["row_text"].replace("{n}", "2"),
                  "row_text=%r" % (b2 and b2["row_text"]))
            sp.write_text(_json.dumps(_case("pending", n=1), ensure_ascii=False), encoding="utf-8")
            b3 = _la._retry_badge(cfg_b)                       # ④ 还在试 ⇒ 琥珀
            check("J10 outcome=pending ⇒ 琥珀 + 次数/上限可见",
                  bool(b3) and b3["level"] == "warn" and "1/3" in b3["text"], "text=%r" % (b3 and b3["text"]))
            sp.write_text(_json.dumps(_case("capped", n=3, why="个股资金流日更 超时"), ensure_ascii=False),
                          encoding="utf-8")
            b4 = _la._retry_badge(cfg_b)                       # ⑤ 停止重试 ⇒ 红
            check("J11 outcome=capped ⇒ 红 + 带上不完整的步骤原文（{why}）",
                  bool(b4) and b4["level"] == "bad" and "个股资金流日更" in b4["text"],
                  "text=%r" % (b4 and b4["text"]))
            sp.write_text("{not json", encoding="utf-8")
            b5 = _la._retry_badge(cfg_b)
            check("J12 状态文件坏了 ⇒ 回落 no_state（绝不抛异常、绝不编造）",
                  bool(b5) and b5["outcome"] == "no_state", "b5=%r" % (b5,))
            check("J13 enabled=false ⇒ 返回 None（角标整个关掉）",
                  _la._retry_badge({"retry_badge": dict(rb, enabled=False)}) is None, "should be None")
        finally:
            shutil.rmtree(_tmp, ignore_errors=True)

        _d = _la.live_task_console()
        check("J14 真机接口 ok 且带 retry_badge",
              _d.get("ok") is True and isinstance(_d.get("retry_badge"), dict),
              "ok=%r rb=%r" % (_d.get("ok"), type(_d.get("retry_badge")).__name__))
        _rows = {str(r.get("name")): r for r in (_d.get("rows") or [])}
        check("J15 配置点名的两行都带 retry_note 字段",
              all("retry_note" in (_rows.get(x) or {}) for x in (rb.get("attach_tasks") or [])),
              "attach=%r" % (rb.get("attach_tasks"),))
        _html = (BASE / "ui_v2" / "pages" / "data.html").read_text(encoding="utf-8")
        check("J16 页面渲染角标（d.retry_badge + .tk-badge 类）",
              "d.retry_badge" in _html and ".tk-badge" in _html and "rb.text" in _html, "接线齐")
        check("J17 页面渲染逐行小字 r.retry_note", "r.retry_note" in _html, "接线齐")
    except Exception as e:                                    # noqa: BLE001
        check("J 组整体执行", False, "%s: %s" % (type(e).__name__, str(e)[:120]))

    # ★R798：任务页「错过」文案 = 配置驱动 + **有睡眠证据才归因**（此前是 live_api 里硬编码的 >=8 文案）。
    #   合成 rows + 打桩电源事件，分别验「有睡眠事件」「无睡眠事件」两条分支。
    try:
        from data import task_runs as _tr798
        _orig_cfg798, _orig_pw798 = _tr798.config, _la._tk_power_events
        _icfg798 = {"progress": {"issues": {"missed_many": 8,
                                            "missed_text": "GEN {n}",
                                            "missed_sleep_text": "SLEEP {n}"}},
                    "power_events": {"enabled": True, "kinds": {"42": "sleep"}}}
        _today798 = dt.datetime.now().strftime("%Y-%m-%d")
        _rows798 = [{"name": "X-R798", "missed": 9, "missed_text": "本日到点没跑（9 个时点）",
                     "last_ts": "", "manual_allowed": True}]
        _tr798.config = lambda *a, **k: _icfg798
        try:
            _la._tk_power_events = lambda pcfg=None: {
                "ok": True, "events": [{"t": _today798 + " 15:00:00", "id": 42}]}
            _got_sleep = [i["reason"] for i in _la._task_issues(_rows798)["items"]
                          if i["level"] == "missed"]
            _la._tk_power_events = lambda pcfg=None: {"ok": True, "events": []}
            _got_none = [i["reason"] for i in _la._task_issues(_rows798)["items"]
                         if i["level"] == "missed"]
        finally:
            _tr798.config, _la._tk_power_events = _orig_cfg798, _orig_pw798
        check("D24 ★R798：错过文案配置驱动，且只有睡眠证据时才说「机器睡眠」",
              _got_sleep == ["SLEEP 9"] and _got_none == ["GEN 9"],
              "sleep=%r none=%r" % (_got_sleep, _got_none))
    except Exception as e:                                    # noqa: BLE001
        check("D24 ★R798：错过文案配置驱动（执行失败）", False,
              "%s: %s" % (type(e).__name__, str(e)[:120]))

    print("\n" + "=" * 78)
    print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
    if FAILS:
        print("失败项：")
        for n in FAILS:
            print("  - %s" % n)
    print("=" * 78)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
