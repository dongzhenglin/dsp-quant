# -*- coding: utf-8 -*-
r"""validation/test_task_run_console.py — ★R360 组：任务窗口必须"有内容"，进度必须看得见

为什么有这一组（R360 业主报障原文）
----------------------------------
「任务自动弹出cmd只显示任务框，但不显示对应的内容，请修复优化，以便了解进行了什么任务，
  下载了什么数据，到什么进度了。」

两条根因**同时**成立才出现那个现象（缺一不可）：
  ① 计划任务用 `InteractiveToken`（`Hidden=false`）拉起 `.cmd` ⇒ 每个任务都在桌面弹一个 cmd 窗口
     （`LWQuant-PlanMonitor` 每 3 分钟一次、`ChangesMon` 每 5 分钟一次 ⇒ 屏幕不断闪黑框）；
  ② `data/task_run.py` 旧实现用 `subprocess.run(capture_output=True)` 把子进程输出**全截在内存里**，
     直到进程退出才一次性转发 ⇒ 窗口在整个运行期间**一个字符都没有**（DailyPipeline 实测跑
     48 分钟，窗口空白 48 分钟），退出瞬间吐完又立刻关闭。
⇒ 业主看到的就是"只有任务框，没有内容"，也就无从知道"跑到哪一步、正在下载什么"。

修法（本组逐条钉住，回退任一条就红）：
  · 输出**逐行流式**上屏（读线程 + 队列，行一到就写控制台与日志文件）；
  · 抬头/结尾横幅：任务名 / 脚本 / 参数 / 日志路径 / 窗口显隐原因 / rc / 用时 / 步数；
  · 窗口标题实时显示「任务名 · 已用时 · 第几步」；
  · 运行中进度落盘 `logs/task_live/<任务名>.json` ⇒「任务」页逐行显示 `live_text`；
  · `console.mode=auto` 时高频 `minute` 任务**默认隐藏窗口**（内容仍进台账/日志/页面）。

断言：
  A1 反证 console_plan：mode=show/hide、show_tasks/hide_tasks 的优先级都对
  A2 auto 模式按**真实任务**的 schedule.kind 判定（minute 隐藏 / daily 显示 / 未知显示）
  A3 console 配置整段缺失时仍走 DEFAULT 兜底（不崩、不误藏真任务）
  A4 步骤名解析（真实日链行「▶ 资金流向看板（资金页） ...（超时上限 7200s）」）
  A5 反证计步：孤立的 `✓` 不算完成；一步里两个 `✓` 也只记 1 步完成
  B1 端到端：子进程第一行在**进程退出之前**到达（这就是"流式"与"退出才吐"的判别）
  B2 抬头/结尾横幅含任务名、脚本、日志、窗口显隐原因、rc、用时
  B3 运行中即可读到 live json（phase=start + text 含「运行中」）
  B4 运行中日志文件**已经有第一行**（逐行落盘；被外部强杀也不丢已输出的行）
  B5 结束后 live json 转 end（带 rc），台账 end 的 log 字段指向真实存在的日志
  B6 hidden 模式端到端（无控制台子进程 + mode=hide）⇒ 横幅写「隐藏」、rc=0、不抛
  C1 配置（真文件 + .example）都有 console 段与全部键
  C2 页面/接口接线（live_text 下发 + .tk-live 渲染；包装器不再"退出才吐"）
  C3 本组已登记进 validation/README.md
  D1 「任务」页读取器 `_tk_live`：运行中 + 文件新鲜 ⇒ 返回进度（text 原样下发）
  D2 反证：不在跑 / 已结束 / 10 分钟没刷新 ⇒ 空 dict（不给假的"进行中"）
  D3 页面按 `r.live_text` 渲染运行中一行（且 `.tk-live` 样式在）

用法：.venv\Scripts\python.exe -B -X utf8 validation/test_task_run_console.py
"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import yaml

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


from data import task_run as tr  # noqa: E402

WRAP = BASE / "data" / "task_run.py"
CFG = BASE / "config" / "task_console.yaml"
CFG_EX = BASE / "config" / "task_console.yaml.example"
PAGE = BASE / "ui_v2" / "pages" / "data.html"

print("== R360 组：任务窗口有内容 / 进度看得见 ==")
print("-- A 纯函数 / 反证 --")

_C = {"console": {"mode": "show", "auto_hide_kinds": ["minute"],
                  "show_tasks": ["T-ALWAYS"], "hide_tasks": ["T-NEVER"]}}
_show, _ = tr.console_plan("LWQuant-DailyPipeline", _C)
_hide, _ = tr.console_plan("LWQuant-PlanMonitor", {"console": {"mode": "hide"}})
_c1, _w1 = tr.console_plan("T-NEVER", _C)                     # 黑名单压过 mode=show
_c2, _w2 = tr.console_plan("T-ALWAYS", {"console": {"mode": "hide",
                                                   "show_tasks": ["T-ALWAYS"]}})
check("A1 反证 console_plan：mode=show/hide 生效，show_tasks 压过 mode=hide、"
      "hide_tasks 压过 mode=show",
      _show is True and _hide is False and _c1 is False and _c2 is True,
      "show=%s hide=%s hide_tasks=%s(%s) show_tasks=%s(%s)"
      % (_show, _hide, _c1, _w1, _c2, _w2))

_min, _min_why = tr.console_plan("LWQuant-PlanMonitor")       # 真实 minute 任务
_daily, _daily_why = tr.console_plan("LWQuant-DailyPipeline")  # 真实 daily 任务
_unk, _unk_why = tr.console_plan("__not_a_task__")
check("A2 auto：高频巡检（minute）隐藏、下载数据的（daily）显示、未知任务不误藏",
      _min is False and _daily is True and _unk is True
      and _min_why.endswith("minute") and _daily_why.endswith("daily"),
      "minute=%s(%s) daily=%s(%s) unknown=%s(%s)"
      % (_min, _min_why, _daily, _daily_why, _unk, _unk_why))

_min2, _ = tr.console_plan("LWQuant-PlanMonitor", {})          # 配置整段缺失
_daily2, _ = tr.console_plan("LWQuant-DailyPipeline", {})
check("A3 console 段缺失 ⇒ DEFAULT 兜底（minute 仍隐藏、daily 仍显示，不崩）",
      _min2 is False and _daily2 is True)

_step = tr._step_name("[2026-10-22 20:31:45] ▶ 资金流向看板（资金页） ...（超时上限 7200s）",
                      ["▶"])
check("A4 步骤名解析（真实日链行 → 「资金流向看板（资金页）」）",
      _step == "资金流向看板（资金页）", repr(_step))

_p = tr._Progress({})
_p.feed("line-1 中文 ✓")                                      # 还没进入任何一步
_lone = _p.done
_p.feed("▶ 步骤A（超时上限 60s） ...")
_p.feed("✓ 步骤A 完成 (2s)")
_p.feed("✓ 步骤A 附属输出")
check("A5 反证计步：孤立 ✓ 不算完成；同一步里两个 ✓ 也只记 1 步完成",
      _lone == 0 and _p.n == 1 and _p.done == 1,
      "lone=%d n=%d done=%d" % (_lone, _p.n, _p.done))


def _prog(lines):
    """★R679：把一串输出喂给 _Progress，返回 (done, failed)。"""
    p = tr._Progress({})
    for l in lines:
        p.feed(l)
    return p.done, p.failed


# ★R679：**步骤失败计数不得被子输出误伤**（实测 2026-11-26 23:35 补跑：运行记录 status=ok /
#   failed_steps=[]，而控制台横幅写「完成 36 / 失败 2」）。两个根因各给一条反证：
#   ① 完成行 `✓ 步名 完成 (Ns) | <子输出末行>` —— 子输出里的"失败："是**步骤内部**的可重试错误；
#   ② `exit=` 通配把 `exit=0` 也算成失败。
_c1 = _prog(["▶ 第 1 步：资金流向看板",
             "  ✓ 资金流向看板（资金页） 完成 (1251s) | [快照] region/10d 降序 失败：RemoteDisconnected"])
_c2 = _prog(["▶ 第 1 步：X", "✗ X 失败 (3s)"])
_c3 = _prog(["▶ 第 1 步：Y", "✓ Y 完成 (5s) | rc=0 exit=0"])
_c4 = _prog(["▶ 第 1 步：Z", "✓ Z 完成 (5s) exit=7"])
check("A6 ★反证：子输出含「失败」不算整步失败；exit=0 不算失败；真失败/exit=7 必须算",
      _c1 == (1, 0) and _c2 == (1, 1) and _c3 == (1, 0) and _c4 == (1, 1),
      "子输出失败=%s 真失败=%s exit0=%s exit7=%s" % (_c1, _c2, _c3, _c4))

print("-- B 端到端（真跑包装器，临时目录，不碰生产台账）--")
_tmp = Path(tempfile.mkdtemp(prefix="task_console_r360_"))
_old = {k: os.environ.get(k) for k in
        ("DSQ_TASK_LEDGER", "DSQ_TASK_RUNDIR", "DSQ_TASK_CONSOLE_CONFIG", "DSQ_TASK_LOG",
         "DSQ_TASK_LOG_REDIRECTED")}
_run_log = _tmp / "run.log"


def _cfg_text(mode="auto", live_dir=None):
    return ("version: 1\n"
            "ledger:\n  file: %s\n  rotate_bytes: 8388608\n  tail_bytes: 524288\n"
            "  max_today_runs: 50\n"
            "console:\n  mode: %s\n  live_dir: %s\n  live_sec: 1\n  heartbeat_sec: 0\n"
            % (str(_tmp / "led.jsonl").replace("\\", "/"), mode,
               str(live_dir or (_tmp / "task_live")).replace("\\", "/")))


try:
    os.environ["DSQ_TASK_LEDGER"] = str(_tmp / "led.jsonl")
    os.environ["DSQ_TASK_RUNDIR"] = str(_tmp / "locks")
    os.environ["DSQ_TASK_CONSOLE_CONFIG"] = str(_tmp / "cfg.yaml")
    os.environ.pop("DSQ_TASK_LOG_REDIRECTED", None)
    os.environ["DSQ_TASK_LOG"] = str(_run_log)

    _probe = _tmp / "probe_stream.py"
    _probe.write_text(
        "# -*- coding: utf-8 -*-\n"
        "import sys, time\n"
        "print('PROBE-ONE \\u4e2d\\u6587 \\u2713', flush=True)\n"
        "time.sleep(2.0)\n"
        "print('\\u25b6 \\u6b65\\u9aa4A\\uff08\\u8d85\\u65f6\\u4e0a\\u9650 60s\\uff09 ...', flush=True)\n"
        "print('\\u2713 \\u6b65\\u9aa4A \\u5b8c\\u6210 (2s)', flush=True)\n"
        "print('PROBE-TWO \\u5199\\u5165 1234 \\u884c', flush=True)\n",
        encoding="utf-8")

    ( _tmp / "cfg.yaml").write_text(_cfg_text("auto"), encoding="utf-8")
    t_launch = time.time()
    proc = subprocess.Popen(
        [sys.executable, "-B", "-X", "utf8", str(WRAP), "--task", "T-STREAM",
         "--script", str(_probe), "--source", "guard", "--"],
        cwd=str(BASE), env=dict(os.environ), stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, bufsize=0)
    lines, t_first, mid = [], None, {}
    for raw in iter(proc.stdout.readline, b""):
        line = raw.decode("utf-8", "replace")
        lines.append(line)
        if t_first is None and "PROBE-ONE" in line:
            t_first = time.time() - t_launch
        # 运行中（子进程还在 sleep 2s）就读 live json / 日志 —— 这才是"实时"
        if t_first is not None and not mid.get("live") and time.time() - t_launch < 3.0:
            # 等到"已经解出至少一行输出"的 start 快照（初始快照 lines=0，说明不了进度在动）
            for _ in range(30):
                _lp = _tmp / "task_live" / "T-STREAM.json"
                try:
                    _o = json.loads(_lp.read_text(encoding="utf-8"))
                except Exception:
                    time.sleep(0.1)
                    continue
                if str(_o.get("phase")) == "start" and int(_o.get("lines") or 0) >= 1:
                    mid["live"] = _o
                    break
                time.sleep(0.1)
            try:
                mid["log"] = _run_log.read_text(encoding="utf-8", errors="replace")
            except Exception:
                mid["log"] = ""
    proc.wait(timeout=60)
    t_total = time.time() - t_launch
    out = "".join(lines)
    check("B1 端到端：子进程第一行在**进程退出之前**到达（流式，而非退出才吐）",
          t_first is not None and t_total - t_first > 0.8 and t_total > 1.8,
          "首行 %.2fs / 总时长 %.2fs" % (t_first if t_first else -1, t_total))

    check("B2 抬头/结尾横幅：任务名、脚本、日志、窗口显隐原因、rc、用时、步数齐备",
          "LWQuant 任务开始 · T-STREAM" in out and str(_probe) in out
          and "窗口    : 显示（auto:kind=unknown）" in out
          and "═══ 任务结束 · T-STREAM · rc=0" in out and "用时 " in out
          and "步骤：完成 1 / 失败 0" in out,
          "banner=%s footer=%s" % ("LWQuant 任务开始 · T-STREAM" in out,
                                   "rc=0" in out))

    _lv = mid.get("live") or {}
    check("B3 运行中即读到 live json（phase=start，text 含「运行中」）",
          str(_lv.get("phase")) == "start" and "运行中" in str(_lv.get("text") or "")
          and int(_lv.get("lines") or 0) >= 1,
          json.dumps(_lv, ensure_ascii=False)[:180])

    check("B4 运行中日志文件**已经有第一行**（逐行落盘，强杀也不丢已输出的行）",
          "PROBE-ONE" in str(mid.get("log") or ""),
          "log 前 60 字=%r" % (str(mid.get("log") or "")[:60]))

    _end = json.loads((_tmp / "task_live" / "T-STREAM.json").read_text(encoding="utf-8"))
    _led = [json.loads(x) for x in (_tmp / "led.jsonl").read_text(encoding="utf-8").splitlines()
            if x.strip()]
    _end_rec = [r for r in _led if r.get("phase") == "end"]
    _log_rel = str((_end_rec[-1] if _end_rec else {}).get("log") or "")
    check("B5 结束：live json 转 end（带 rc），台账 end 的 log 字段指向真实存在的日志",
          str(_end.get("phase")) == "end" and int(_end.get("rc")) == 0
          and bool(_log_rel) and Path(_log_rel).is_file()
          and "PROBE-TWO" in Path(_log_rel).read_text(encoding="utf-8", errors="replace"),
          "end=%s log=%s" % (_end.get("phase"), _log_rel))

    ( _tmp / "cfg.yaml").write_text(_cfg_text("hide"), encoding="utf-8")
    _flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    r6 = subprocess.run(
        [sys.executable, "-B", "-X", "utf8", str(WRAP), "--task", "T-HIDDEN",
         "--script", str(_probe), "--source", "guard", "--"],
        cwd=str(BASE), env=dict(os.environ), capture_output=True, timeout=120,
        creationflags=_flags)
    o6 = r6.stdout.decode("utf-8", "replace")
    check("B6 hidden 模式：无控制台子进程下不抛、rc=0、横幅写明「隐藏」",
          r6.returncode == 0 and "窗口    : 隐藏（mode=hide）" in o6
          and "PROBE-TWO" in o6,
          "rc=%s 窗口行=%s" % (r6.returncode,
                              [x for x in o6.splitlines() if "窗口" in x][:1]))
except Exception as e:
    check("B 组整体执行", False, "%s: %s" % (type(e).__name__, e))
finally:
    for k, v in _old.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    shutil.rmtree(_tmp, ignore_errors=True)

print("-- C 接线 / 配置 / 登记 --")
try:
    real = yaml.safe_load(io.open(CFG, encoding="utf-8-sig")) or {}
    ex = yaml.safe_load(io.open(CFG_EX, encoding="utf-8-sig")) or {}
    need = {"mode", "auto_hide_kinds", "show_tasks", "hide_tasks", "title_prefix", "live_dir",
            "live_sec", "heartbeat_sec", "banner", "step_start_markers", "step_done_markers",
            "live_run_text", "live_nostep_text"}
    have = set((real.get("console") or {}))
    have_ex = set((ex.get("console") or {}))
    check("C1 配置（真文件 + .example）都有 console 段与全部键",
          need <= have and need <= have_ex and have == have_ex,
          "缺=%s 仅真文件=%s" % (sorted(need - have), sorted(have - have_ex)))

    page = io.open(PAGE, encoding="utf-8").read()
    api_src = io.open(BASE / "deck" / "live_api.py", encoding="utf-8").read()
    wrap_src = io.open(WRAP, encoding="utf-8").read()
    # 「退出才吐」的回退判据：_stream_once 里必须真读管道并逐行转发；且**代码层面**不得再
    # 用 subprocess.run(capture_output) 抓子进程输出（★用 AST 只看真调用，不看注释/docstring ——
    # 本文件里"旧实现是 capture_output"这句注释会被文本匹配误判，先例见 R45 的教训④）。
    import ast
    _tree = ast.parse(wrap_src)
    _node = next((n for n in _tree.body
                  if isinstance(n, ast.FunctionDef) and n.name == "_stream_once"), None)
    _bad_run = []
    if _node is not None:
        for _n in ast.walk(_node):
            if (isinstance(_n, ast.Call) and isinstance(_n.func, ast.Attribute)
                    and _n.func.attr == "run"
                    and isinstance(_n.func.value, ast.Name)
                    and _n.func.value.id == "subprocess"):
                _bad_run.append(getattr(_n, "lineno", 0))
    _fn = wrap_src[wrap_src.find("def _stream_once("):]
    _i = _fn.find("\ndef ", 10)
    _fn = _fn[:_i] if _i > 0 else _fn
    check("C2 页面/接口接线：live/live_text 下发 + .tk-live 渲染；包装器是流式（Popen+readline+逐行转发）",
          '"live"' in api_src and '"live_text"' in api_src and "_tk_live" in api_src
          and "r.live_text" in page and "tk-live" in page
          and _node is not None and not _bad_run
          and "Popen(" in _fn and "readline" in _fn
          and "_forward(sys.stdout, line)" in _fn and "flush()" in _fn,
          "AST-run(capture)=%s 流式标记=%s 页面=%s"
          % (_bad_run, all(k in _fn for k in ("Popen(", "readline", "_forward(sys.stdout, line)")),
             "r.live_text" in page))

    check("C3 本组已登记进 validation/README.md",
          "test_task_run_console.py" in io.open(BASE / "validation" / "README.md",
                                                encoding="utf-8").read())
except Exception as e:
    check("C 组整体执行", False, "%s: %s" % (type(e).__name__, e))

print("-- D 「任务」页实时进度读取器（_tk_live，运行中那一行的唯一数据源）--")
try:
    if str(BASE / "deck") not in sys.path:
        sys.path.insert(0, str(BASE / "deck"))
    import datetime as _dt

    import live_api as _la

    _dlive = Path(tempfile.mkdtemp(prefix="task_live_guard_"))
    _cfg_d = {"console": {"live_dir": str(_dlive), "live_sec": 3}}
    _now_s = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _old_s = (_dt.datetime.now() - _dt.timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M:%S")
    _obj = {"name": "T-LIVE", "phase": "start", "updated": _now_s, "elapsed_s": 1.0,
            "step_no": 1, "step": "步骤A", "steps_done": 0, "lines": 1,
            "text": "运行中 1s · 第 1 步：步骤A"}
    _lp = _dlive / "T-LIVE.json"
    _lp.write_text(json.dumps(_obj, ensure_ascii=False), encoding="utf-8")
    _ok = _la._tk_live("T-LIVE", _cfg_d, True)
    check("D1 运行中 + 文件新鲜 ⇒ 返回进度（text 原样下发、带 age_s）",
          bool(_ok) and _ok.get("text") == "运行中 1s · 第 1 步：步骤A"
          and 0 <= float(_ok.get("age_s", 999)) < 60,
          json.dumps(_ok, ensure_ascii=False)[:140])

    _bad_notrun = _la._tk_live("T-LIVE", _cfg_d, False)
    _lp.write_text(json.dumps(dict(_obj, phase="end"), ensure_ascii=False), encoding="utf-8")
    _bad_end = _la._tk_live("T-LIVE", _cfg_d, True)
    _lp.write_text(json.dumps(dict(_obj, updated=_old_s), ensure_ascii=False), encoding="utf-8")
    _bad_stale = _la._tk_live("T-LIVE", _cfg_d, True)
    check("D2 反证：不在跑 / 已结束 / 10 分钟没刷新 ⇒ 空 dict（不给假的「进行中」）",
          _bad_notrun == {} and _bad_end == {} and _bad_stale == {},
          "%r %r %r" % (_bad_notrun, _bad_end, _bad_stale))

    _page2 = io.open(PAGE, encoding="utf-8").read()
    check("D3 页面按 r.live_text 渲染运行中一行（文本由后端下发；样式类 .tk-live 在）",
          "r.running && s(r.live_text)" in _page2 and "esc(s(r.live_text))" in _page2
          and ".tk-live" in _page2)
    shutil.rmtree(_dlive, ignore_errors=True)
except Exception as e:
    check("D 组整体执行", False, "%s: %s" % (type(e).__name__, e))

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)
