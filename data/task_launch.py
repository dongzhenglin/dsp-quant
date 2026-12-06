# -*- coding: utf-8 -*-
"""data/task_launch.py — 计划任务的「零窗口」启动器（★2026-11-18 R361）

为什么需要它（业主报障 + 现场实测）
----------------------------------
业主原话：「DSHQuant 程序中几秒内闪现在屏幕又闪退屏幕的任务，不在前端显示，直接在后台
执行即可，减少对其他工作的打扰。其他正常任务含 python 正常在屏幕中出现……」

现场实测（2026-11-18 10:39 / 10:42，Windows Terminal 作为默认终端）：
  · `schtasks /Run /TN LWQuant-PlanMonitor` ⇒ 10:42:02.737 桌面出现
    `LWQuant · LWQuant-PlanMonitor · 启动中` 的 Windows Terminal 标签，10:42:05.046
    变成 `结束 rc=0（2s）` 后消失 —— 整个过程 **2~5 秒、每 3 分钟一次**。
  · 根因不在 `data/task_run.py`（它确实执行了 `ShowWindow(SW_HIDE)`），而在**更早一步**：
    计划任务的动作是 `.cmd`，Task Scheduler 用 `cmd.exe` 拉起它 ⇒ 控制台窗口在 Python
    启动前就已创建；而在本机「Windows Terminal 为默认终端」下，`SW_HIDE` 对 WT 的标签页
    **不生效**（实测：隐藏类任务的标题一直在可见窗口列表里更新到进程退出）。

做法
----
把**隐藏类任务**的计划任务动作从 `.cmd` 换成
    `pythonw.exe "<repo>\\data\\task_launch.py" --task <名> --source scheduled`
`pythonw.exe` 是 GUI 子系统 ⇒ 不会被分配控制台 ⇒ **从进程创建的第一毫秒就没有窗口**，
也就不存在"闪一下"，更不会抢焦点。

要不要"看见窗口"仍由唯一真源 `data/task_run.py::console_plan()`（配置
`config/task_console.yaml::console`）在**运行时**决定：
  · 隐藏 ⇒ 用 `pythonw.exe` 起 `task_run.py`（无控制台；输出照常逐行落
    `logs/task_<source>_<名>_<ts>.log`，进度照常落 `logs/task_live/<名>.json`，
    台账、单飞锁、实时进度一概不变）；
  · 可见 ⇒ 用 `python.exe` + `CREATE_NEW_CONSOLE` 起 `task_run.py`（正常的控制台窗口 /
    终端标签，抬头横幅、窗口标题、逐行输出与改造前完全一致）。
因此：**改 `show_tasks` / `hide_tasks` 之后，该任务的可见性立即生效**（不必重新注册）。

铁律
----
1. **本进程绝不 print**：pythonw 下 `sys.stdout/stderr` 是 None。故障一律写
   `logs/task_launch/<名>.log`（best-effort，写不进去也不影响退出码）。
2. **退出码 = 子进程退出码**（计划任务 `Last Result` 的既有判据不变）；启动失败 = 2。
3. 与 `.cmd` 启动器语义一致：`cwd=仓库根`、`LWQUANT_CACHE_DIR`、`DSQ_RAW_ARCHIVE` 缺省 1、
   `--` 之后的参数原样透传；`DSQ_TASK` 由 `task_run.child_env()` 统一设置。
4. **不做任何隐式重试**：重试仍是 `task_run.py` 的职责（`retry.markers`），本层只启动一次。
5. 本文件必须能在 pythonw 下运行（无控制台）——守卫
   `validation/test_task_launch.py` 用「pythonw 真跑 + 可见窗口枚举」做活体验证。

用法
----
    pythonw.exe data/task_launch.py --task LWQuant-PlanMonitor --source scheduled
    python  data/task_launch.py --task LWQuant-PlanMonitor --print-plan   # 只打印计划
"""
import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    # ★必须在包导入之前（守卫 validation/test_script_bootstrap_order.py 会扫启动器引用的 .py）
    sys.path.insert(0, str(BASE))

RC_MISSING = 2

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
CREATE_NEW_CONSOLE = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)
CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)


def _safe_stdio() -> None:
    """把本进程 stdout/stderr 钉成 utf-8（pythonw 下为 None，静默跳过）。

    为什么：本机控制台默认 cp936，而 `--print-plan` 输出的是中文 JSON；
    不重配就会按 GBK 编码落进管道，调用方按 utf-8 解码直接失败（守卫 A7 实测）。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream is None:
                continue
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _safe(name: str) -> str:
    return "".join(ch for ch in str(name or "") if ch.isalnum() or ch in "-_.") or "task"


def _log(name: str, msg: str) -> None:
    """启动器自己的诊断日志（pythonw 没有 stdout，必须落盘才看得见）。"""
    try:
        d = BASE / "logs" / "task_launch"
        d.mkdir(parents=True, exist_ok=True)
        p = d / (_safe(name) + ".log")
        with open(p, "a", encoding="utf-8", newline="") as fh:
            fh.write("[%s] %s\n" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def py_paths():
    """(python.exe, pythonw.exe)：优先仓内 .venv（与 .cmd 启动器同一解释器）。"""
    try:
        from data.py_runtime import repo_python
        py = Path(repo_python())
    except Exception:
        py = Path(sys.executable)
    pyw = py.with_name("pythonw.exe")
    if not pyw.is_file():
        pyw = py
    return py, pyw


def find_task(name: str):
    """从唯一真源 config/tasks.yaml 里取任务定义；找不到 ⇒ None。"""
    try:
        from data.sched_tasks import tasks
        for t in tasks() or []:
            if str(t.get("name")) == str(name):
                return t
    except Exception:
        pass
    return None


def console_plan(name: str, cfg: dict):
    """复用 `task_run.console_plan()`（唯一真源，本层不另写一份规则）。"""
    try:
        from data import task_run
        return task_run.console_plan(name, cfg)
    except Exception:
        # 配置/模块坏了也不能让任务消失：按"显示"处理（旧行为），并留痕
        return True, "fallback:task_run-unavailable"


def build_command(name: str, runner: Path, script: Path, args, source: str, visible: bool):
    """拼 `task_run.py` 的命令行（隐藏用 pythonw、可见用 python + 新控制台）。"""
    py, pyw = py_paths()
    exe = py if visible else pyw
    cmd = [str(exe), "-u", str(runner), "--task", str(name),
           "--script", str(script), "--source", str(source), "--"]
    cmd += [str(a) for a in (args or [])]
    return cmd


def spawn(cmd, visible: bool, env: dict = None):
    """启动子进程：隐藏 = 无控制台；可见 = 新控制台（业主能看见横幅/进度）。"""
    flags = (CREATE_NEW_CONSOLE | CREATE_NEW_PROCESS_GROUP) if visible else CREATE_NO_WINDOW
    return subprocess.Popen(
        cmd, cwd=str(BASE), env=env, stdin=subprocess.DEVNULL,
        stdout=None, stderr=None, close_fds=True, creationflags=flags,
    )


def plan(name: str, cfg: dict, script: Path = None, args=None, source: str = "scheduled"):
    """纯函数：算出这次启动的完整计划（守卫可反证）。

    返回 `{name, visible, why, python, pythonw, cmd, source}`；`task_run.py` 缺失 ⇒
    `cmd=[]`（main 里按启动失败处理）。
    """
    visible, why = console_plan(name, cfg)
    py, pyw = py_paths()
    out = {"name": str(name), "visible": bool(visible), "why": str(why),
           "python": str(py), "pythonw": str(pyw), "cmd": [], "source": str(source)}
    runner = BASE / "data" / "task_run.py"
    if script is not None and runner.is_file():
        out["cmd"] = build_command(name, runner, Path(script), args, source, visible)
    return out


def _split(argv):
    ap = argparse.ArgumentParser(prog="task_launch.py", add_help=True,
                                 description="计划任务零窗口启动器（隐藏/可见由 console_plan 决定）")
    ap.add_argument("--task", required=True, help="任务名（与 config/tasks.yaml 一致）")
    ap.add_argument("--script", default=None, help="可选的脚本路径（缺省按 tasks.yaml 解析）")
    ap.add_argument("--source", default="scheduled", help="来源：scheduled | watcher | manual")
    ap.add_argument("--print-plan", action="store_true", help="只打印启动计划（前台调试用）")
    args, extra = ap.parse_known_args(argv)
    if extra and extra[0] == "--":
        extra = extra[1:]
    return args, [str(x) for x in extra]


def main(argv=None) -> int:
    _safe_stdio()
    args, extra = _split(sys.argv[1:] if argv is None else argv)
    name = str(args.task).strip()
    source = str(args.source or "scheduled").strip() or "scheduled"

    cfg = {}
    try:
        from data import task_runs
        cfg = task_runs.config() or {}
    except Exception as e:
        _log(name, "配置不可用（按显示窗口继续）：%s: %s" % (type(e).__name__, e))

    t = find_task(name)
    script = None
    targs = list(extra)
    if args.script:
        script = Path(args.script)
        if not script.is_absolute():
            script = BASE / script
    elif t is not None:
        try:
            from data.sched_tasks import script_path
            script = script_path(t)
        except Exception as e:
            _log(name, "解析脚本失败：%s: %s" % (type(e).__name__, e))
        if not extra:
            targs = [str(a) for a in (t.get("args") or [])]
    if script is None or not Path(script).is_file():
        _log(name, "脚本不存在：%s" % (script or "(未解析)"))
        if sys.stderr is not None:     # pythonw 下没有 stderr，绝不能 print
            print("[task_launch] 脚本不存在：%s" % (script or "(未解析)"), file=sys.stderr)
        return RC_MISSING

    p = plan(name, cfg, Path(script), targs, source)
    if args.print_plan:
        print(json.dumps(p, ensure_ascii=False, indent=1))
        return 0
    if not p["cmd"]:
        _log(name, "执行包装器缺失：%s" % (BASE / "data" / "task_run.py"))
        return RC_MISSING

    env = dict(os.environ)
    env["LWQUANT_CACHE_DIR"] = str(BASE / "data")
    env.setdefault("DSQ_RAW_ARCHIVE", "1")
    env["DSQ_TASK"] = name
    env["DSQ_TASK_SOURCE"] = source
    _log(name, "launch visible=%s why=%s exe=%s" % (p["visible"], p["why"],
                                                    Path(p["cmd"][0]).name))
    t0 = time.time()
    try:
        proc = spawn(p["cmd"], p["visible"], env=env)
    except Exception as e:
        _log(name, "启动失败：%s: %s" % (type(e).__name__, e))
        return RC_MISSING
    try:
        rc = int(proc.wait())
    except KeyboardInterrupt:
        rc = 130
    except Exception as e:
        _log(name, "等待子进程异常：%s: %s" % (type(e).__name__, e))
        rc = RC_MISSING
    _log(name, "done rc=%s dur=%.1fs" % (rc, time.time() - t0))
    return rc


if __name__ == "__main__":
    sys.exit(main())
