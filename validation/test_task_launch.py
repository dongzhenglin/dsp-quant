# -*- coding: utf-8 -*-
r"""validation/test_task_launch.py — ★R361 组：秒级任务「零窗口」启动器

为什么有这一组（业主报障 + 现场实测，2026-11-18）
-------------------------------------------------
业主原话：「DSHQuant 程序中几秒内闪现在屏幕又闪退屏幕的任务，不在前端显示，直接在后台
执行即可，减少对其他工作的打扰。其他正常任务含 python 正常在屏幕中出现，并在对话框中
显示每一步的执行情况。」

实测：`LWQuant-PlanMonitor`（每 3 分钟）在 10:42:02 于桌面弹出 Windows Terminal 标签，
10:42:05 消失（2~5 秒）；根因是计划任务动作是 `.cmd` ⇒ 控制台在 Python 启动前就已创建，
`task_run.py` 的 `SW_HIDE` 在「Windows Terminal 为默认终端」下对标签页无效。

修法：隐藏类任务的注册动作改成 `pythonw.exe data/task_launch.py --task <名>`（GUI 子系统
⇒ 不分配控制台，从第一毫秒就没有窗口）；可见类保持 `python.exe + CREATE_NEW_CONSOLE`。

断言：
  A1/A2 真实配置：minute 巡检 → 隐藏；daily 数据任务 → 可见（唯一真源 console_plan）
  A3 反证：show_tasks/hide_tasks 能翻转判定
  A4 命令形状：隐藏走 pythonw、可见走 python；spawn 的 creationflags 分别是
     CREATE_NO_WINDOW / CREATE_NEW_CONSOLE|CREATE_NEW_PROCESS_GROUP（打桩 Popen，不真弹窗）
  A5 `--print-plan` 端到端输出 JSON（plan 的四个关键字段）
  B1 真跑（活体）：隐藏任务经 task_launch 启动 pythonw 子进程，rc=0，步骤时间线落盘
  B2 活体验证：临时台账收到 start/end（不碰生产台账：DSQ_TASK_LEDGER 指到 tempfile）
  C1 步骤时间线：`▶` 进入 / `✓` 完成 / `✗` 失败（含耗时字段）
  C2 反证：没有 `▶` 时不虚构步骤
  D1 注册动作：隐藏类 = pythonw + task_launch.py（不是 .cmd）；可见类 = .cmd
  D2 `_action_target` 对 pythonw 动作返回启动器 .py（否则 --status 只盯解释器）
  E1 配置：`console.live_steps_max` 与 `detail.*` 在真配置与 .example 里都存在

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_task_launch.py
"""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== R361 组：秒级任务零窗口启动器 ==")
print("-- A 策略 / 命令形状 --")
import data.task_launch as tl                                   # noqa: E402
from data import task_runs as tr                                # noqa: E402
from data import task_run as trun                               # noqa: E402

_cfg = tr.config()
_vis_pm, _why_pm = tl.console_plan("LWQuant-PlanMonitor", _cfg)
_vis_dp, _why_dp = tl.console_plan("LWQuant-DailyPipeline", _cfg)
check("A1 真实配置：minute 巡检（PlanMonitor）判定为隐藏",
      _vis_pm is False and "minute" in str(_why_pm), "visible=%s why=%s" % (_vis_pm, _why_pm))
check("A2 真实配置：daily 数据任务（DailyPipeline）判定为可见",
      _vis_dp is True and "daily" in str(_why_dp), "visible=%s why=%s" % (_vis_dp, _why_dp))

_forced_hide = {"console": {"mode": "auto", "auto_hide_kinds": ["minute"],
                            "hide_tasks": ["LWQuant-DailyPipeline"], "show_tasks": []}}
_forced_show = {"console": {"mode": "auto", "auto_hide_kinds": ["minute"],
                            "hide_tasks": [], "show_tasks": ["LWQuant-PlanMonitor"]}}
check("A3 ★反证：hide_tasks / show_tasks 能翻转判定（不是恒隐藏/恒显示）",
      tl.console_plan("LWQuant-DailyPipeline", _forced_hide)[0] is False
      and tl.console_plan("LWQuant-PlanMonitor", _forced_show)[0] is True)

_p_hide = tl.plan("LWQuant-PlanMonitor", _cfg, BASE / "monitor" / "plan_monitor.py",
                  ["--hide-console"], "scheduled")
_p_show = tl.plan("LWQuant-DailyPipeline", _cfg, BASE / "data" / "daily_pipeline.py", [], "scheduled")
check("A4 命令形状：隐藏走 pythonw.exe、可见走 python.exe（同一包装器 task_run.py）",
      Path(_p_hide["cmd"][0]).name.lower() == "pythonw.exe"
      and Path(_p_show["cmd"][0]).name.lower() == "python.exe"
      and all("task_run.py" in " ".join(c) for c in (_p_hide["cmd"], _p_show["cmd"])),
      "hide=%s show=%s" % (Path(_p_hide["cmd"][0]).name, Path(_p_show["cmd"][0]).name))

_spawned = []


class _FakeProc:
    def __init__(self, rc=0):
        self.rc = rc
        self.pid = 4242

    def wait(self):
        return self.rc


def _fake_popen(cmd, **kw):
    _spawned.append({"cmd": cmd, **kw})
    return _FakeProc(0)


_real = tl.subprocess.Popen
try:
    tl.subprocess.Popen = _fake_popen
    tl.spawn(_p_hide["cmd"], False, env={})
    tl.spawn(_p_show["cmd"], True, env={})
finally:
    tl.subprocess.Popen = _real
_hf, _vf = _spawned[0].get("creationflags", 0), _spawned[1].get("creationflags", 0)
check("A5 spawn 旗标：隐藏 = CREATE_NO_WINDOW；可见 = CREATE_NEW_CONSOLE|NEW_PROCESS_GROUP",
      bool(_hf & tl.CREATE_NO_WINDOW) and not (_hf & tl.CREATE_NEW_CONSOLE)
      and bool(_vf & tl.CREATE_NEW_CONSOLE) and not (_vf & tl.CREATE_NO_WINDOW),
      "hide=0x%X show=0x%X" % (_hf, _vf))
check("A6 spawn 契约：cwd=仓库根、stdin=DEVNULL（后台不读键盘）",
      all(str(s.get("cwd")) == str(BASE) and s.get("stdin") == subprocess.DEVNULL
          for s in _spawned))

print("-- A7 --print-plan 端到端 --")
_pp = subprocess.run([sys.executable, "-X", "utf8", str(BASE / "data" / "task_launch.py"),
                      "--task", "LWQuant-PlanMonitor", "--print-plan"],
                     cwd=str(BASE), capture_output=True, text=True,
                     encoding="utf-8", errors="replace", timeout=120)
_plan_obj = {}
try:
    _plan_obj = json.loads((_pp.stdout or "").strip() or "{}")
except Exception:
    _plan_obj = {}
check("A7 `--print-plan` 输出可解析计划（name/visible/why/cmd）",
      _pp.returncode == 0 and _plan_obj.get("name") == "LWQuant-PlanMonitor"
      and _plan_obj.get("visible") is False
      and str(_plan_obj.get("why") or "").startswith("auto:")
      and isinstance(_plan_obj.get("cmd"), list) and _plan_obj["cmd"],
      (str(_pp.stderr or "")[:120] or str(_plan_obj)[:160]))

print("-- B 活体：隐藏任务真跑（临时台账/进度，不碰生产） --")
_tmp = Path(tempfile.mkdtemp(prefix="task_launch_guard_"))
try:
    _led = _tmp / "led.jsonl"
    _env = dict(os.environ)
    _env["DSQ_TASK_LEDGER"] = str(_led)
    _env["DSQ_TASK_RUNDIR"] = str(_tmp / "locks")
    _env.pop("DSQ_TASK_CONSOLE_CONFIG", None)
    _script = _tmp / "steps.py"
    _script.write_text("import time\n"
                       "print('▶ 冒烟步骤A', flush=True)\n"
                       "time.sleep(0.2)\n"
                       "print('✓ 冒烟步骤A 完成', flush=True)\n", encoding="utf-8")
    _r = subprocess.run([sys.executable, str(BASE / "data" / "task_launch.py"),
                         "--task", "LWQuant-PlanMonitor", "--script", str(_script),
                         "--source", "guard"],
                        cwd=str(BASE), env=_env, capture_output=True, text=True,
                        encoding="utf-8", timeout=180)
    _live_p = _tmp / "task_live" / "LWQuant-PlanMonitor.json"
    _live = {}
    try:
        _live = json.loads(_live_p.read_text(encoding="utf-8"))
    except Exception:
        _live = {}
    _steps = _live.get("steps") or []
    _led_rows = []
    try:
        _led_rows = [json.loads(x) for x in _led.read_text(encoding="utf-8").splitlines() if x.strip()]
    except Exception:
        _led_rows = []
    _phases = [x.get("phase") for x in _led_rows if x.get("name") == "LWQuant-PlanMonitor"]
    check("B1 隐藏任务真跑：rc=0 且进度文件记录到「第 1 步已完成」",
          _r.returncode == 0 and len(_steps) == 1
          and _steps[0].get("state") == "ok" and _steps[0].get("name") == "冒烟步骤A",
          "rc=%s steps=%s stderr=%s" % (_r.returncode, _steps, (str(_r.stderr or "")[:120])))
    check("B2 活体记账：临时台账收到 start/end 两条（生产台账未被写）",
          "start" in _phases and "end" in _phases,
          "phases=%s" % _phases)

    # ★2026-11-18 R364：静默脚本（整轮不打印）不得让窗口只剩横幅。
    #   实测 StockBasic 196s / MinuteBackfill 41s / SwIndustry 33s 零输出，业主报障
    #   「弹窗不显示任何内容」；包装器必须在首行前给启动行、之后每 10s 给心跳。
    _cfg = _tmp / "cfg.yaml"
    _cfg.write_text("version: 1\nconsole:\n  heartbeat_sec: 1\n  live_sec: 1\n", encoding="utf-8")
    _silent_log = _tmp / "silent_run.log"
    _env2 = dict(_env)
    _env2["DSQ_TASK_CONSOLE_CONFIG"] = str(_cfg)
    _env2["DSQ_TASK_LOG"] = str(_silent_log)
    _env2.pop("DSQ_TASK_LOG_REDIRECTED", None)
    _silent = _tmp / "silent.py"
    _silent.write_text("import time\ntime.sleep(3.2)\nprint('done', flush=True)\n", encoding="utf-8")
    _r2 = subprocess.run([sys.executable, str(BASE / "data" / "task_launch.py"),
                          "--task", "LWQuant-PlanMonitor", "--script", str(_silent),
                          "--source", "guard"],
                         cwd=str(BASE), env=_env2, capture_output=True, text=True,
                         encoding="utf-8", errors="replace", timeout=180)
    try:
        _log_txt = _silent_log.read_text(encoding="utf-8", errors="replace")
    except Exception:
        _log_txt = ""
    check("B3 ★R364 静默脚本：窗口内容不空白 —— 启动行 + 心跳（脚本暂未输出新行）",
          _r2.returncode == 0 and "子进程已启动" in _log_txt
          and "脚本暂未输出新行" in _log_txt,
          "rc=%s 启动行=%s 心跳=%s log=%r"
          % (_r2.returncode, "子进程已启动" in _log_txt, "脚本暂未输出新行" in _log_txt,
             _log_txt[-220:]))
finally:
    import shutil
    shutil.rmtree(_tmp, ignore_errors=True)

print("-- C 步骤时间线 --")
_p = trun._Progress({})
for _ln in ("▶ 步骤A ...", "✓ A ok", "▶ 步骤B ...", "✗ B 失败 [FAIL] exit=1"):
    _p.feed(_ln)
_steps = _p.steps_payload()
check("C1 `▶` 进入 / `✓` 完成 / `✗` 失败：状态与耗时字段齐备",
      len(_steps) == 2 and _steps[0]["state"] == "ok" and _steps[1]["state"] == "fail"
      and all("dur_s" in s and "t" in s for s in _steps)
      and _p.done == 2 and _p.failed == 1,
      "steps=%s done=%d failed=%d" % (_steps, _p.done, _p.failed))
_p2 = trun._Progress({})
_p2.feed("普通输出一行")
_p2.feed("✓ 这不是步骤完成")
check("C2 ★反证：没有 `▶` 时不得虚构步骤（普通 ✓ 不算一步）",
      _p2.steps_payload() == [] and _p2.done == 0, "steps=%s done=%s" % (_p2.steps, _p2.done))

print("-- D 安装器动作 --")
import importlib.util as _ilu                                   # noqa: E402
_spec = _ilu.spec_from_file_location("_it_r361", BASE / "scripts" / "install_tasks.py")
_it = _ilu.module_from_spec(_spec)
_spec.loader.exec_module(_it)
from data import sched_tasks as _st                             # noqa: E402
_tasks = {t.get("name"): t for t in _st.tasks()}
_act_pm = _it._task_action(_tasks["LWQuant-PlanMonitor"])
_act_dp = _it._task_action(_tasks["LWQuant-DailyPipeline"])
check("D1 注册动作：隐藏类 = pythonw + task_launch.py（不是 .cmd）；可见类 = .cmd",
      "pythonw" in _act_pm.lower() and "task_launch.py" in _act_pm and ".cmd" not in _act_pm.lower()
      and _act_dp.lower().endswith(".cmd"), "hide=%s | show=%s" % (_act_pm, _act_dp))
_tgt = _it._action_target('"C:\\x\\pythonw.exe" "D:\\q\\data\\task_launch.py" --task "X"')
check("D2 `_action_target` 对 pythonw 动作返回启动器 .py（不是解释器）",
      _tgt.replace("\\", "/").endswith("data/task_launch.py"), "_target=%r" % _tgt)

print("-- E 配置 --")
try:
    import yaml
    _real = yaml.safe_load((BASE / "config" / "task_console.yaml").read_text(encoding="utf-8-sig")) or {}
    _exp = yaml.safe_load((BASE / "config" / "task_console.yaml.example").read_text(encoding="utf-8-sig")) or {}
    _ok_real = (int((_real.get("console") or {}).get("live_steps_max") or 0) > 0
                and bool((_real.get("detail") or {}).get("labels"))
                and bool((_real.get("api") or {}).get("detail_path")))
    _ok_exp = (int((_exp.get("console") or {}).get("live_steps_max") or 0) > 0
               and bool((_exp.get("detail") or {}).get("labels"))
               and bool((_exp.get("api") or {}).get("detail_path")))
    check("E1 `console.live_steps_max` / `detail.*` / `api.detail_path` 在真配置与 .example 都存在",
          _ok_real and _ok_exp)
except Exception as e:                                          # noqa: BLE001
    check("E1 `console.live_steps_max` / `detail.*` / `api.detail_path` 在真配置与 .example 都存在",
          False, "%s: %s" % (type(e).__name__, e))

# ★R364：免管理员 watcher 的 `_run` 也必须走 task_launch —— 原实现从无控制台的 watcher
#   直接起 python.exe script 且 capture_output=True ⇒ 可见控制台里没有任何输出（空白窗口）。
try:
    _w = (BASE / "scripts" / "pipeline_watcher.py").read_text(encoding="utf-8", errors="replace")
    check("E2 免管理员 watcher 走 task_launch（隐藏/可见由 console_plan 决定，不再造空白窗口）",
          'str(launcher), "--task"' in _w and "task_launch.py" in _w)
except Exception as e:                                          # noqa: BLE001
    check("E2 免管理员 watcher 走 task_launch（隐藏/可见由 console_plan 决定，不再造空白窗口）",
          False, "%s: %s" % (type(e).__name__, e))

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)
