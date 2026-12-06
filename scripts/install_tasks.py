# -*- coding: utf-8 -*-
"""scripts/install_tasks.py \u2014\u2014 Windows \u8ba1\u5212\u4efb\u52a1\u6ce8\u518c\u5668\uff08\u26052026-09-13\uff09

\u80cc\u666f\uff1a\u672c\u673a\u672a\u6ce8\u518c\u4efb\u4f55 LWQuant-* \u4efb\u52a1 \u2192 \u6bcf\u65e5\u6570\u636e\u94fe\u4e0d\u4f1a\u81ea\u52a8\u8dd1\uff0c
  \u95e8\u6237\u201c\u4e0b\u6b21\u8ba1\u5212\u8fd0\u884c\u201d\u7a7a\u767d\u3001\u6570\u636e\u51e0\u5929\u540e\u5fc5\u7136\u53d8\u65e7\uff08\u6b63\u662f\u201c\u8bf8\u591a\u6ede\u540e\u201d\u7684\u957f\u671f\u6839\u56e0\uff09\u3002
\u672c\u811a\u672c\u628a config/tasks.yaml\uff08\u6216 .example\uff09\u91cc\u7684\u6e05\u5355\u6ce8\u518c\u4e3a\u8ba1\u5212\u4efb\u52a1\uff0c\u5e42\u7b49\u53ef\u91cd\u8dd1\u3002

\u7528\u6cd5\uff1a
  python scripts/install_tasks.py --status        # \u67e5\u770b\u6e05\u5355\u4e0e\u672c\u673a\u6ce8\u518c\u72b6\u6001
  python scripts/install_tasks.py --dry-run       # \u53ea\u6253\u5370\u5c06\u6267\u884c\u7684 schtasks \u547d\u4ee4
  python scripts/install_tasks.py --install       # \u6ce8\u518c/\u66f4\u65b0\uff08\u5df2\u5b58\u5728\u5148 /Delete \u540e\u5efa\uff0c\u4fdd\u8bc1\u53c2\u6570\u4e00\u81f4\uff09
  python scripts/install_tasks.py --uninstall     # \u5168\u90e8\u5378\u8f7d\uff08\u56de\u9000\uff09
  python scripts/install_tasks.py --apply-settings # \u2605R345 \u53ea\u7ea0\u504f\u7535\u6e90/\u8865\u8dd1\u7b56\u7565\uff08\u4e0d\u91cd\u5efa\uff0c\u9700\u7ba1\u7406\u5458\uff09
  python scripts/install_tasks.py --install --only LWQuant-DailyPipeline

\u6ce8\u610f\uff1a\u8ba1\u5212\u4efb\u52a1\u4f7f\u7528**\u4ed3\u5e93\u81ea\u5e26 Python**\uff08.venv\uff09\uff0c\u5e76\u4ee5\u4ed3\u5e93\u6839\u4e3a\u5de5\u4f5c\u76ee\u5f55\uff0c
  \u907f\u514d\u7cfb\u7edf Python \u7f3a numpy/pandas \u5bfc\u81f4\u5b50\u6b65\u9aa4\u5168\u5d29\u3002
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

# ★2026-09-13：本机控制台默认 GBK，直接 print ✅/❌ 会 UnicodeEncodeError 而中断
#   （安装到一半报错 → 部分任务注册、部分未注册）。统一强制 UTF-8。
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.sched_tasks import tasks, script_path, missing_scripts   # noqa: E402

try:
    from data.py_runtime import repo_python
except Exception:                                                   # pragma: no cover
    def repo_python():
        return sys.executable

PY = repo_python()
LAUNCH_DIR = BASE / "config" / "task_launchers"

# ★2026-10-03：这批任务的产物是**快照型**的 —— 上游只给「当日」一份，
#   错过就永久缺失、无法回补。所以它们需要 `StartWhenAvailable`
#   （计划时刻机器关机/睡眠时，开机后尽快补跑）。
#   为什么只给这几个、不给全部 22 个：给全部会改变既有链的节奏（补跑可能与当晚
#   下一轮重叠/竞争），那是运维决策；而「漏一天即永久缺口」是**数据不可逆**问题，
#   两者代价不对称。改这个集合请连同理由一起改。
#   实证代价：`index_valuation` 因任务漏注册，已永久缺 8.5 个月
#   （2026-01-21 ~ 2026-10-01，事后不可回补）。
CRITICAL_SNAPSHOT_TASKS = (
    "LWQuant-IndexValuation",   # 指数估值：蛋卷接口只给当日快照
    "LWQuant-TickCollect",      # 逐笔：源只给最近一个交易日
    "LWQuant-DimSnapshot",      # 成分/行业：整表覆盖，拖一天少一天
    # ★2026-10-14 R345 新增（业主报障③）：分钟线回填。它此前注册成
    #   `StopIfGoingOnBatteries=True` + `StartWhenAvailable=False`（`schtasks /Create` 的默认值）
    #   ⇒ 计划时刻机器在电池/睡眠/关机状态时**静默跳过**，页面上只表现为「本日到点没跑」，
    #   而分钟历史漏一天就是 `docs/数据边界全量明细.md` 里那条「永久缺口」（事后不可回补）。
    #   实测（2026-10-14）：本机 IndexValuation/AdataHotRank/MinuteBackfill/TickCollect 四个任务的
    #   这两项设置**全是默认值**（BatStop=True / BatDisallow=True）。
    "LWQuant-MinuteBackfill",
)

# ★2026-10-14 R345：电源策略 —— **所有** LWQuant 任务统一为「不因电池/省电而跳过或中止」。
#   为什么不能只改 CRITICAL 那批：静默跳过是**通用**风险（电池 / 睡眠 / 省电计划），不是快照型
#   任务独有；而这两项在 `schtasks /Create` 的命令行里**没有对应开关**（默认 True/True）
#   ⇒ 只能用 ScheduledTasks API 写（同 StartWhenAvailable，见下面 _apply_settings 的说明）。
#   ★桌面机没有电池 ⇒ 这两项平时无感；真正决定"错过补不补"的是 StartWhenAvailable。
BATTERY_POLICY_PS = ("$s.DisallowStartIfOnBatteries=$false;"
                     "$s.StopIfGoingOnBatteries=$false;")
# ★2026-12-01：多实例策略统一 **IgnoreNew**（上一实例未结束 ⇒ 拒绝新实例）。
#   为什么不是 Queue：Queue 会把到点的下一轮排进队列，长任务（DevDriver 全链）会
#   串起多轮陈旧补跑；本仓既有 35 个任务里 34 个已是 IgnoreNew，DevDriver 的 Queue
#   是唯一异类（实测 Set-ScheduledTask 需管理员，普通用户只读）。
#   IgnoreNew 是 OS 级「不并发、不排队」保护；错过由 StartWhenAvailable 负责补跑。
MULTIPLE_POLICY_PS = "$s.MultipleInstances='IgnoreNew';"


def _wants_catchup(t: dict) -> bool:
    """该任务是否要 `StartWhenAvailable=true`（错过计划时刻后，机器一可用就补跑）。

    ★2026-10-15 R346：判据**数据驱动** —— `config/tasks.yaml` 里 `catchup: true` 优先，
    再回落既有的 CRITICAL_SNAPSHOT_TASKS 白名单（保持 R343 之前的行为不变）。
    为什么现在要开给日链（`LWQuant-DailyPipeline`，实测 LastTaskResult=267011「从未启动」）：
    本机某**用户态程序**每天约 07:3x 与 18:2x 各让机器睡眠一次（Kernel-Power Id=187
    「用户模式进程调用 SetSuspendState」+ Id=42「睡眠原因: Application API」）⇒ 18:30 的触发
    长期落空（R357 起触发时刻已挪到 20:05，见 config/tasks.yaml 文件头）；SWA=False 时当日整条
    日链**完全没跑**。SWA=True 时机器一恢复就补跑。★这不是「唤醒机器」——那需要 `wake: true`
    （见 `_settings_ps` 的 WakeToRun 说明）
    且要先把电源计划的「允许唤醒计时器」打开（本机实测：交流=仅限重要的唤醒计时器、直流=禁用）。
    """
    return bool(t.get("catchup")) or t.get("name") in CRITICAL_SNAPSHOT_TASKS


def _settings_ps(name: str, start_when_available: bool,
                 wake_to_run: bool = False) -> str:
    """拼「改已注册任务设置」的 PowerShell（★不删不重建 —— 重建会重置 Last Run Time/Result）。

    `wake_to_run=True` 会写 `$s.WakeToRun=$true`（到点唤醒机器执行）。★默认**不开**：
    本机 `powercfg /query SCHEME_CURRENT SUB_SLEEP RTCWAKE` 实测 = 交流 `0x1`（仅限重要的
    唤醒计时器）、直流 `0x0`（禁用）⇒ 普通计划任务的唤醒计时器会被吞掉，声称"能唤醒"是假的。
    要用它须先把 RTCWAKE 设为 2（`powercfg /setacvalueindex SCHEME_CURRENT SUB_SLEEP RTCWAKE 2`
    + `powercfg /setactive SCHEME_CURRENT`），属系统级改动，需业主单独授权。
    """
    return ("$s=(Get-ScheduledTask -TaskName '%s').Settings;"
            "%s"
            "%s"
            "%s"
            "%s"
            "Set-ScheduledTask -TaskName '%s' -Settings $s | Out-Null"
            % (name, BATTERY_POLICY_PS, MULTIPLE_POLICY_PS,
               "$s.StartWhenAvailable=$true;" if start_when_available else "",
               "$s.WakeToRun=$true;" if wake_to_run else "",
               name))


def _apply_settings(name: str, start_when_available: bool = False,
                    wake_to_run: bool = False):
    """把电源/补跑策略写进**已注册**任务（只改 Settings）。返回 (rc, out)。"""
    return _run(["powershell", "-NoProfile", "-Command",
                 _settings_ps(name, start_when_available, wake_to_run)])


def _is_admin() -> bool:
    # 当前进程是否已提升为管理员（注册计划任务需要）
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _launcher(t: dict):
    # 为每个任务生成 .cmd 启动器：避免 schtasks /TR 嵌套引号被拆坏
    # （表现为「系统找不到指定的路径」），并可预设运行环境变量。
    LAUNCH_DIR.mkdir(parents=True, exist_ok=True)
    p = LAUNCH_DIR / f"{t['name']}.cmd"
    lines = ["@echo off",
             # ★2026-11-21：窗口一出现就有标题和一行"在干什么"，避免业主看到"空白 python 窗口"。
             f'title LWQuant · {t["name"]} · 启动中',
             f'echo [launcher] LWQuant · {t["name"]} · 正在启动（Python 输出将逐行显示在下方）...',
             "chcp 65001 >nul",
             f'cd /d "{BASE}"',
             f'set "LWQUANT_CACHE_DIR={BASE / "data"}"',
             # ★2026-10-03：原始响应归档开关（改造 ⑦）。写进**生成模板**而不是
             # 手工改 .cmd —— 后者每次 --install 都会被覆盖（实测被覆盖过一次）。
             # 归档默认 dry-run，只有这个变量为 1 才真正落盘；目前只有
             # fetch_index_valuation 挂了 capture 通道，所以开启成本约 32KB/天。
             "set \"DSQ_RAW_ARCHIVE=%DSQ_RAW_ARCHIVE%\"",
             'if not defined DSQ_RAW_ARCHIVE set "DSQ_RAW_ARCHIVE=1"',
             f'set "DSQ_TASK={t["name"]}"']
    script = script_path(t)
    # ★2026-10-09 「任务」页：所有执行路径统一走 data/task_run.py（落运行台账
    #   logs/task_runs.jsonl，供「本日完成进度」与「手动触发」共用同一份记录）。
    #   ★`--script "<登记的脚本路径>"` 必须留在命令行里：守卫
    #   validation/test_task_registry_parity.py::B2 要求 tasks.yaml 登记的 script
    #   出现在启动器内所有带引号 .py 中（包装器是**额外**的 .py，不违反 B2）。
    runner = BASE / "data" / "task_run.py"
    if runner.exists():
        cmd = (f'"{PY}" "{runner}" --task "{t["name"]}" '
               f'--script "{script}" --source scheduled --')
    else:                                    # 包装器缺失 ⇒ 退回直起（优雅降级，任务照跑）
        cmd = f'"{PY}" "{script}"'
    for a in (t.get("args") or []):
        cmd += f' "{a}"'
    lines.append(cmd)
    # ★2026-10-09 修既有缺陷：原 p.write_text("\r\n".join(...)) 在 Windows 文本模式下
    #   把 \n 又翻成 \r\n ⇒ 落盘变成 \r\r\n（cmd 仍可执行，但多余 \r 会进命令末尾）。
    #   这里显式 newline="" 关闭翻译（Path.write_text 的 newline 参数要 3.10+ 才有）。
    with open(p, "w", encoding="utf-8", newline="") as fh:
        fh.write("\r\n".join(lines) + "\r\n")
    return p


def _pythonw() -> Path:
    """与 .cmd 启动器同一个 .venv 的 pythonw.exe（GUI 子系统 ⇒ 不分配控制台）。"""
    py = Path(PY)
    pyw = py.with_name("pythonw.exe")
    return pyw if pyw.is_file() else py


def _console_hidden(t: dict) -> bool:
    """该任务在**当前配置**下是否应完全隐藏窗口（唯一真源 = `task_run.console_plan`）。

    ★2026-11-18 R361：隐藏类任务的控制台必须在**进程创建前**就不存在 —— 否则
    Task Scheduler 先拉 `cmd.exe`，Windows Terminal 先建标签并抢焦点，Python 再
    `ShowWindow(SW_HIDE)` 已经来不及（实测 10:42 PlanMonitor 的标签存活 2~5 秒）。
    所以隐藏类的动作直接注册成 `pythonw.exe data/task_launch.py --task <名>`；
    可见类保持既有的 `.cmd`（黑框/终端标签 + 抬头横幅的体验不变）。
    ★改 `console.show_tasks` / `hide_tasks` 之后要重跑
      `python scripts/install_tasks.py --install --only <任务>`，动作才会跟着改。
    """
    try:
        from data import task_runs, task_run
        visible, _why = task_run.console_plan(str(t.get("name")), task_runs.config())
        return not bool(visible)
    except Exception:
        # 配置/模块坏了：按排期类型兜底（与 console_plan 的 auto 规则同向）
        return str(((t.get("schedule") or {}).get("kind")) or "").lower() == "minute"


def _task_action(t: dict) -> str:
    """任务动作（/TR）：隐藏类 = pythonw + task_launch.py；其余 = 生成好的 .cmd。"""
    launcher = _launcher(t)
    if _console_hidden(t) and (BASE / "data" / "task_launch.py").is_file():
        return ('"%s" "%s" --task "%s" --source scheduled'
                % (_pythonw(), BASE / "data" / "task_launch.py", t["name"]))
    tr = str(launcher)
    return ('"%s"' % tr) if " " in tr else tr


def _run(cmd: list):
    """\u6267\u884c schtasks / taskkill\uff08GBK \u8f93\u51fa\uff09\u2192 (rc, stdout+stderr)"""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           encoding="gbk", errors="replace", timeout=60)
        return r.returncode, ((r.stdout or "") + (r.stderr or "")).strip()
    except Exception as e:
        return 1, f"{type(e).__name__}: {e}"


def _query(name: str):
    rc, out = _run(["schtasks", "/Query", "/TN", name, "/FO", "LIST"])
    return rc == 0, out


def _build_create(t: dict) -> list:
    """\u4efb\u52a1\u5b9a\u4e49 \u2192 schtasks /Create \u547d\u4ee4"""
    sc = t.get("schedule") or {}
    kind = str(sc.get("kind") or "daily").lower()
    # ★2026-10-16 R352：**先校验再落盘**。原实现在这里就调 `_launcher(t)`（会写
    #   `config/task_launchers/<name>.cmd`），而 kind 的三分支校验在函数末尾 ⇒
    #   「未知 kind」这一路会**留下一个永远不该存在的启动器**（实测证据：R352 守卫的
    #   反证用例传入 `kind="__r352_nope__"` ⇒ 落盘 `__r352_nope__.cmd` ⇒ 下一次
    #   `test_task_registry_parity.py::B1`「tasks.yaml 名字集 == 启动器文件名集」报红）。
    #   副作用是**不可回滚的写盘**，所以判据必须在写之前。
    if kind not in ("daily", "hourly", "minute"):
        raise ValueError(f"\u672a\u77e5 schedule.kind: {kind}")
    tr = _task_action(t)
    base = ["schtasks", "/Create", "/TN", t["name"], "/TR", tr, "/F"]
    if kind == "daily":
        base += ["/SC", "DAILY", "/ST", str(sc.get("time") or "18:30")]
    elif kind == "hourly":
        base += ["/SC", "HOURLY", "/MO", str(int(sc.get("every_hours") or 4)),
                 "/ST", str(sc.get("start") or "02:00")]
    elif kind == "minute":
        # ★★2026-10-04 修复一个**真 bug**（证据：`_factory_tmp/verify_deck.py` 与
        #   `_factory_tmp/probe_task_expiry.py`，详见 `docs/改造完成记录_20261004.md` §10.7）：
        #   原实现 `/SC MINUTE /MO n /ST <start> /DU <duration>` 里的 **/DU 是"一次性重复窗口"**，
        #   不是"每天在该时段重复" ⇒ 窗口一过该任务就变 **`Next Run Time: N/A`（静默失效，
        #   而 `Status` 仍显示 Ready，极易漏看）**。
        #   实测代价：`LWQuant-DeckGuard`（00:00 + 24:00）与 `LWQuant-BreakoutMon`（09:30 + 06:00）
        #   自 2026-10-03 起再未运行 ⇒ **Deck 失去看门狗**（进程死/重启后无人拉活）。
        #   正确表达 = **每天**从 start 起、每 every_minutes 重复一次、持续 duration：
        #       /SC DAILY /ST <start> /RI <every_minutes> /DU <duration>
        #   —— config 里的 `duration` 本来就是「**日内窗口**」语义（BreakoutMon `06:00` = 09:30→15:30、
        #      PlanMonitor `06:05` = 09:15→15:20），**不是任务寿命** ⇒ 不动 config，只改这一层翻译。
        base += ["/SC", "DAILY", "/ST", str(sc.get("start") or "00:00"),
                 "/RI", str(int(sc.get("every_minutes") or 30)),
                 "/DU", str(sc.get("duration") or "24:00")]
    else:
        raise ValueError(f"\u672a\u77e5 schedule.kind: {kind}")
    return base


def _registered_action_paths() -> dict:
    """★2026-10-06：一次性取回「任务名 → 实际动作(Execute + Arguments)」。

    为什么加：项目整体搬家后，**已注册任务的 /TR 仍指向旧路径** ⇒ 任务"已注册"却
    **根本起不来**；而本函数加入前 `--status` 只查"注册与否"（当时 28/28 全绿），
    把这类故障**完全遮住**（实测：28 个任务的启动器路径 0/28 可解析而 status 全 ✅）。
    """
    ps = ("Get-ScheduledTask -TaskName 'LWQuant-*' | ForEach-Object {"
          "$a=$_.Actions|Select-Object -First 1;"
          "$_.TaskName + '|' + [string]$a.Execute + ' ' + [string]$a.Arguments }")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace")
        out = r.stdout or ""
    except Exception:                                               # noqa: BLE001
        return {}
    d = {}
    for line in out.splitlines():
        if "|" not in line:
            continue
        name, rest = line.split("|", 1)
        d[name.strip()] = rest.strip()
    return d


def _action_target(exec_and_args: str) -> str:
    """从动作字符串里取出**要执行的文件路径**。

    ★2026-10-06（自测抳出的真 bug）：原写法先 `.strip('"')` 再判
    缀尾，把 `cmd.exe /c "D:\\x.cmd"` 误判成"整串就是路径"ÿ08缀尾带 .cmdÿ09。
    正确规则：**以引号开头 ⇒ 取到闭引号；否则取第一个 token**（Windows 任务动作带空格的路径必带引号）。
    无路径分隔符的裸命令名（如 `cmd.exe`）用 `shutil.which` 解析。
    """
    s = (exec_and_args or "").strip()
    if not s:
        return ""
    if s.startswith('"'):
        end = s.find('"', 1)
        tgt = s[1:end] if end > 0 else s.strip('"')
    else:
        tgt = s.split(" ")[0]
    if ("\\" not in tgt) and ("/" not in tgt):
        return shutil.which(tgt) or tgt
    # ★2026-11-18 R361：pythonw 动作的真正目标是**启动器脚本**（task_launch.py），
    #   不是解释器本身 —— 否则 --status 的「路径失效」判据永远只盯 pythonw.exe。
    if Path(tgt).name.lower() in ("python.exe", "pythonw.exe"):
        m = re.search(r'"([^"]+\.py)"', s)
        if m:
            return m.group(1)
    return tgt


def _parse_last(out: str):
    """从 `schtasks /Query /FO LIST /V` 文本里取 (上次运行时间, 上次结果)；标签**中英双语**

    ★2026-10-06：本机 `schtasks` 输出英文标签（与 `deck/system_live.py` 那次同源坑）。
    """
    when = res = ""
    for line in (out or "").splitlines():
        s = line.strip()
        if s.startswith("上次运行时间") or s.startswith("Last Run Time"):
            when = s.split(":", 1)[-1].strip()
        elif s.startswith("上次结果") or s.startswith("Last Result"):
            res = s.split(":", 1)[-1].strip()
    return when, res


def _parse_dt(s: str):
    """容忍本地格式（2026/10/6 23:00:00）、也容忍带秒/不带秒。"""
    import re as _re
    m = _re.match(r"(\d{4})\D(\d{1,2})\D(\d{1,2})\D+(\d{1,2}):(\d{2})(?::(\d{2}))?", (s or "").strip())
    if not m:
        return None
    y, mo, d, h, mi, se = m.groups()
    try:
        return datetime(int(y), int(mo), int(d), int(h), int(mi), int(se or 0))
    except ValueError:
        return None


def _expected_max_age_h(t: dict) -> float:
    """按节奏算出"超过多久没跑就算超期"（给 1 个周期的宽限）。"""
    sc = t.get("schedule") or {}
    kind = str(sc.get("kind") or "daily").lower()
    if kind == "daily":
        return 26.0
    if kind == "hourly":
        return max(2.0, 2.0 * float(sc.get("every_hours") or 4))
    if kind == "minute":
        return max(2.0, 2.0 * float(sc.get("every_minutes") or 30) / 60.0)
    return 26.0


def _registered_dates() -> dict:
    """★2026-10-06（轮 5）：任务**注册时间**（`Get-ScheduledTask.Date`）—— 用于区分
    「注册了但还没到首跑时刻」（正常）与「注册很久却从未运行」（异常）。

    实测动机：`StockBasic`/`SwIndustry` 今天 08:22:33 才注册（其计划时刻 08:00/08:10 已过），
    首跑必然在明天 ⇒ 第一版体检把它们报成「从未运行」= 假警报。
    """
    ps = ("Get-ScheduledTask -TaskName 'LWQuant-*' | ForEach-Object {"
          "$_.TaskName + '|' + $_.Date }")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace")
        out = r.stdout or ""
    except Exception:                                               # noqa: BLE001
        return {}
    d = {}
    for line in out.splitlines():
        if "|" in line:
            n, dt = line.split("|", 1)
            d[n.strip()] = dt.strip()
    return d


def _query_all_verbose() -> dict:
    """★2026-10-06（轮 5）：**一次** `schtasks /Query /FO LIST /V` 取全部任务的关键字段。

    为什么不逐任务查：① 逐任务只查 `/FO LIST`（**无 /V**）⇒ 拿不到
    `Last Run Time` / `Last Result`（本轮实测：第一版就把 result=1 的任务误判成正常）；
    ② 28 次子进程 ≈ 8s，一次只要 ~0.3s。
    返回 { 任务名: {next,status,last_time,last_result,path,state} }。
    """
    try:
        r = subprocess.run(["schtasks", "/Query", "/FO", "LIST", "/V"],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace")
        out = (r.stdout or "").replace("\r\n", "\n").replace("\r", "\n")
    except Exception:                                               # noqa: BLE001
        return {}

    def _val(block, *labels):
        for line in block.splitlines():
            s = line.strip()
            for lab in labels:
                if s.startswith(lab):
                    return s.split(":", 1)[-1].strip()
        return ""

    res = {}
    for block in out.split("\n\n"):
        if "TaskName:" not in block and "\u4efb\u52a1\u540d:" not in block:   # ★无控制台时 schtasks 出中文标签「任务名:」
            continue
        name = _val(block, "TaskName:", "\u4efb\u52a1\u540d:").lstrip("\\").strip()
        if not name:
            continue
        res[name] = {
            "next": _val(block, "Next Run Time", "\u4e0b\u6b21\u8fd0\u884c\u65f6\u95f4"),
            "status": _val(block, "Status:", "\u6a21\u5f0f:"),          # ★中文标签是「模式:」不是「状态:」
            "last_time": _val(block, "Last Run Time", "\u4e0a\u6b21\u8fd0\u884c\u65f6\u95f4"),
            "last_result": _val(block, "Last Result", "\u4e0a\u6b21\u7ed3\u679c"),
            "path": _val(block, "Task To Run", "\u8981\u8fd0\u884c\u7684\u4efb\u52a1"),
            "state": _val(block, "Scheduled Task State", "\u8ba1\u5212\u4efb\u52a1\u72b6\u6001"),
        }
    return res


def _query_xml(name: str) -> str:
    """`schtasks /Query /XML` 的原始 XML（按 BOM/声明解码 —— ★不能走 `_run` 的 GBK）。"""
    try:
        r = subprocess.run(["schtasks", "/Query", "/TN", name, "/XML"],
                           capture_output=True, timeout=60)
        b = r.stdout or b""
    except Exception:                                               # noqa: BLE001
        return ""
    if b[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return b.decode("utf-16", "replace")
    for enc in ("utf-8-sig", "gbk"):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode("utf-8", "replace")


KEEP_BACKUPS = 5          # 只留最近 5 份，避免 _tmp 膨胀（旧备份对"回退到某个版本"已无价值）


def backup_before_install(names, history=None) -> Path:
    """★R659（修 R658-P14）：**重装会清空运行史** —— 重建前留档，并留下"已重置"标记。

    为什么必须做（R658 实测，2026-11-26 21:57:34–21:58:52）：
      `cmd_install` 对每个任务 `/Delete` + `/Create` ⇒ `Last Run Time` 回到 1999 哨兵、
      `Last Result` 变成 **267011（从未运行）**。于是 `test_task_health` 与
      `test_task_last_result` **同时变绿**，而任务其实一次都没跑 —— 当场就把
      `LWQuant-DatasourceUpdate=1` 这条**真失败修没了**（不是修好，是证据被覆盖）。
      ⇒ 运行史属于**证据**：重建前必须备份，且必须让人一眼看见"这次重装清空了它"。

    产物：
      · `_tmp/task_xml_backup_<ts>/<任务名>.xml` —— 可直接 `schtasks /Create /XML` 回退；
      · `_tmp/task_xml_backup_<ts>/history.json` —— 重装前的 `Last Run Time` / `Last Result` / `Next`；
      · `report/task_history_reset_<ts>.json` —— 守卫可消费的"重置标记"（含 ts / 任务数 / 备份目录）。
    只读查询，不改任何任务状态；失败不抛（备份不该阻断安装，但会在 stdout 明说）。
    """
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    d = BASE / "_tmp" / ("task_xml_backup_%s" % ts)
    hist = history if history is not None else _query_all_verbose()
    xml_n, err = 0, ""
    try:
        d.mkdir(parents=True, exist_ok=True)
        for n in names:
            x = _query_xml(n)
            if x.strip():
                (d / (n + ".xml")).write_text(x, encoding="utf-16")
                xml_n += 1
            (d / "history.json").write_text(
                json.dumps({k: hist.get(k, {}) for k in names}, ensure_ascii=False, indent=1),
                encoding="utf-8")
        rep = BASE / "report" / ("task_history_reset_%s.json" % ts)
        rep.parent.mkdir(parents=True, exist_ok=True)
        rep.write_text(json.dumps({
            "ts": ts,
            "n_tasks": len(names),
            "xml_backed_up": xml_n,
            "backup_dir": str(d.relative_to(BASE)).replace("\\", "/"),
            "note": ("★R659：install_tasks 重建任务前自动留档。重建会重置 Last Run/Result ⇒ "
                     "若在此时点之后看到「全表 267011（从未运行）」，那是**运行史被清空**，"
                     "不是任务从未跑过；任务是否健康请看 logs/task_runs.jsonl 台账。"),
        }, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception as e:                                          # noqa: BLE001
        err = "%s: %s" % (type(e).__name__, str(e)[:80])
    print("\u26a0\ufe0f 重装会清空所有任务的运行史（R658 实测）⇒ 已备份：XML %d 份 + 运行史 %d 条 → %s"
          % (xml_n, len(names), d.relative_to(BASE)))
    print("   标记：report/task_history_reset_%s.json（守卫据此识别「这次全绿是重置造成的」）" % ts)
    if err:
        print("   \u26a0 备份不完整：%s（安装继续）" % err)
    # 只留最近 KEEP_BACKUPS 份
    try:
        olds = sorted([p for p in (BASE / "_tmp").glob("task_xml_backup_*") if p.is_dir()])
        for p in olds[:-KEEP_BACKUPS]:
            shutil.rmtree(p, ignore_errors=True)
    except Exception:                                               # noqa: BLE001
        pass
    return d


def _hhmm_minutes(s) -> int:
    """\"HH:MM\" → 分钟数（容错：坏格式返回 0）。"""
    try:
        h, m = str(s).split(":")[:2]
        return int(h) * 60 + int(m)
    except Exception:                                               # noqa: BLE001
        return 0


def _inside_window(t: dict, now=None) -> bool:
    """★2026-10-06（轮 5）：**minute 型任务的日内窗口**是否包含当前时刻。

    为什么需要：`BreakoutMon` 是 09:30→15:30 的窗口任务，收盘后它**本来就不该跑** ——
    第一版体检在 23:29 判它「超期 8.0h」（假警报，属"用错判据"，不是任务的问题）。
    窗口外直接**不提超期要求**；窗口跨午夜（start+dur ≥ 24h）视为全天。
    """
    sc = t.get("schedule") or {}
    if str(sc.get("kind") or "").lower() != "minute":
        return True
    start = _hhmm_minutes(sc.get("start") or "00:00")
    dur = _hhmm_minutes(sc.get("duration") or "00:00")
    if start + dur >= 24 * 60:
        return True
    n = now or datetime.now()
    cur = n.hour * 60 + n.minute
    return start <= cur <= start + dur


def cmd_status():
    print(f"仓库 Python : {PY}")
    print(f"任务清单    : {len(tasks())} 个"
          + (f"（缺脚本: {missing_scripts()}）" if missing_scripts() else "（脚本全就绪）"))
    # ★2026-10-08：**仓库之外**的第二个自启入口（HKCU\Run）也要体检 —— 计划任务全绿
    #   也拦不住「登录自启指向搬家前旧根」：本次实测该键仍写老根 `D:\DEEPSEEK\...`，
    #   而老根只剩桩目录 ⇒ 登录时 wscript 弹「无法找到脚本文件」。见 run_key_check()。
    _raw_run = _read_run_key()
    _rok, _rwhy = run_key_check(_raw_run)
    _badrun = False
    if _rok is None:
        if os.name == "nt":
            # ★2026-11-21（审计闭环实测）：Windows 上「未安装」**不是不适用** —— 登录时不会自动
            #   拉起 watcher，正是 R84b 那类事故的入口。原实现把它当「posix/未装」只打一行破折号、
            #   且 _badrun 保持 False ⇒ 体检恒绿（实测：HKCU Run 无本项、启动文件夹也空，--status 仍 rc=0）。
            # ★2026-11-21（审计闭环·自我更正）：这里**不改政策** —— `--startup` 自述「免管理员备用方案」、
            #   守卫 `test_run_key_pointer.py` 的 A3 也明写「未安装 ⇒ 不算失败（允许只用计划任务）」，
            #   且 `LWQuant-DeckGuard` 每 30 分钟经 `deck/ensure_deck.py::_ensure_watcher()` 拉起 watcher 兜底。
            #   ⇒ 原文案「posix/未装」在 Windows 上是**误导**（看着像不适用，实为「可选且未装」），据实说清兜底即可。
            print("登录自启    : ○ 未安装（可选；计划任务 DeckGuard 每 30 分钟会拉起 watcher 兜底）")
            print("             如需登录即起：python scripts/install_tasks.py --startup")
        else:
            print("登录自启    : – 不适用（posix 无注册表 Run 机制）")
    elif _rok:
        print(f"登录自启    : ✅ {_raw_run}")
    else:
        _badrun = True
        print(f"登录自启    : ❌ {_rwhy}")
        print(f"             现值 {_raw_run}")
        print("             修复：python scripts/install_tasks.py --startup"
              "（免管理员，按当前仓根重写 launcher + 该键）")
    print("")
    _all = _query_all_verbose()          # ★一次取回：注册/路径/上次结果/状态
    _regs = _registered_dates()          # ★注册时间（区分「待首跑」与「从未运行」）
    _paths = {} if _all else _registered_action_paths()
    _stale, _failed, _unreg, _dis, _okc = [], [], [], [], 0
    for t in tasks():
        name = t["name"]
        info = _all.get(name)
        denied = False
        if info:
            oktask = True
            nxt = info["next"] or ""
            _when, _res = info["last_time"], info["last_result"]
            _tgt = _action_target(info["path"])
            _state = info["state"] or info["status"]
        else:
            oktask, out = _query(name)
            denied = ("拒绝访问" in out) or ("Access is denied" in out)
            nxt = ""
            for line in out.splitlines():
                if "下次运行时间" in line or "Next Run Time" in line:
                    nxt = line.split(":", 1)[-1].strip()
                    break
            _when, _res = _parse_last(out)
            _tgt = _action_target(_paths.get(name, ""))
            _state = ""
        mark = "✅ 已注册" if oktask else ("⛔ 权限不足" if denied else "❌ 未注册")
        _why = None
        # ★2026-10-06：**已注册 ≠ 能跑** —— 核验 /TR 指向的启动器是否真的存在
        if oktask and _tgt and not Path(_tgt).exists():
            _why = "路径失效"
            _stale.append((name, _tgt))
        # ★2026-10-06（轮 5）：**注册+路径都对 ≠ 跑得动** —— 再看「上次结果」与「是否超期」
        try:
            _rc = int(_res)
        except (TypeError, ValueError):
            _rc = None
        if _rc is not None and _rc < 0:      # ★schtasks /V 把 HRESULT 打成**有符号**
            _rc += 1 << 32                   #  （-2147020576 实为 0x800710E0）→ 统一成无符号再判
        _disabled = ("Disabled" in _state) or ("已禁用" in _state)
        _pending_first = False
        _bad = []
        if not _disabled and _rc is not None:
            # 结果码分类（坑：调度态 0x4130x **小于** 0x40000000，
            #   直接当"非零就失败"会把 267014（被终止）误报成进程失败）
            if _rc == 0 or _rc == 267009:            # 0 / 0x41301 正在运行
                pass
            elif _rc == 267011:                      # 0x41303 从未运行
                # ★注册未满 26h（含"注册时刻晚于今日计划时刻"）⇒ 首跑还没到，不算异常
                _rdt = _parse_dt(_regs.get(name, ""))
                if _rdt is not None and (datetime.now() - _rdt).total_seconds() < 26 * 3600:
                    _pending_first = True
                else:
                    _bad.append("从未运行")
            elif _rc == 267014:                      # 0x41306 被终止/超时
                _bad.append("被终止/超时")
            elif _rc >= 0x40000000:                  # HRESULT 调度层错误
                _bad.append("调度层错误(0x%08X)" % _rc)
            else:
                _bad.append("上次失败(rc=%d)" % _rc)
        _dt = _parse_dt(_when)
        if (not _disabled) and _rc == 0 and _dt is not None and _inside_window(t):
            _age = (datetime.now() - _dt).total_seconds() / 3600.0
            if _age > _expected_max_age_h(t):
                _bad.append("超期 %.1fh" % _age)
        if _why is None and _bad:
            _why = "、".join(_bad)
            _failed.append((name, _why))
        if _pending_first and oktask and not _why:
            mark = "🕒 待首跑"
            _okc += 1
        elif _disabled and oktask:
            mark = "⏸️ 已禁用"
            _dis.append(name)
        elif _why:
            mark = "⚠️ " + _why
            oktask = False
        elif oktask:
            _okc += 1
        else:
            _unreg.append(name)
        print(f"  {mark}  {name:26s} {t.get('desc','')}"
              + (f"  [下次 {nxt}]" if nxt else "")
              + (f"  [上次 {_when} rc={_res}]" if _when else ""))
    if _stale:
        print("")
        print("⚠️ 以下任务**已注册但启动器路径不存在** ⇒ 计划时刻不会真正执行（需重新注册）：")
        for n, p in _stale:
            print(f"    - {n}  ->  {p}")
        print("    修复：以管理员身份跑 python scripts/install_tasks.py --install"
              "（会按当前仓库根重写启动器并重注册）")
    if _failed:
        print("")
        print("⚠️ 以下任务**注册与路径都正常，但最近一次没跑成**（“体检全绿却整链停摆”的另一半）：")
        for n, why in _failed:
            print(f"    - {n}  {why}")
        print("    参考：任务详情 schtasks /Query /TN <名> /FO LIST /V；若与路径/依赖无关，可先看对应日志再单个重跑")
    print("")
    print(f"汇总：正常 {_okc} ｜ 路径失效 {len(_stale)} ｜ 运行异常 {len(_failed)} ｜ 未注册 {len(_unreg)}"
          f" ｜ 已禁用 {len(_dis)} ｜ 登录自启指针失效 {1 if _badrun else 0}")
    # ★返回码：只把「路径失效 / 运行异常 / 登录自启指针失效」当失败（可被 watcher 直接当门）；
    #   「未注册」单列（本机就是「计划任务 + 免管理员自启」二选一，缺一种不算坏）。
    return 1 if (_stale or _failed or _badrun) else 0


def cmd_install(dry: bool, only: str = None):
    if not dry and not _is_admin():
        print("\u26a0\ufe0f 当前不是管理员：Windows 会拒绝注册计划任务（schtasks -> 拒绝访问）。")
        print("   请右键「安装计划任务.cmd」-> 以管理员身份运行（脚本会自动申请 UAC 提升）。")
        print("   或先查看命令：python scripts/install_tasks.py --dry-run")
        print("   免管理员备用方案：python scripts/install_tasks.py --startup")
        return 2
    miss = missing_scripts()
    if miss:
        print(f"\u26a0\ufe0f \u4ee5\u4e0b\u4efb\u52a1\u811a\u672c\u4e0d\u5b58\u5728\uff0c\u5c06\u8df3\u8fc7\uff1a{miss}")
    rc_all = 0
    only_names = [x.strip() for x in str(only or "").split(",") if x.strip()]
    # ★R659：**先备份再重建**（重建会重置 Last Run/Result —— 见 backup_before_install 的 docstring）
    if not dry:
        _todo = [t["name"] for t in tasks()
                 if (not only_names or t["name"] in only_names) and script_path(t).exists()]
        if _todo:
            backup_before_install(_todo)
    for t in tasks():
        if only_names and t["name"] not in only_names:
            continue
        if not script_path(t).exists():
            continue
        cmd = _build_create(t)
        if dry:
            print("  [dry] " + " ".join(cmd))
            continue
        # \u5e42\u7b49\uff1a\u5df2\u5b58\u5728\u5148\u5220\uff08\u5426\u5219 /F \u53ea\u8986\u76d6\u540c\u540d\u53c2\u6570\uff0c\u65e7 /ST \u53ef\u80fd\u6b8b\u7559\uff09
        ok_q, _ = _query(t["name"])
        if ok_q:
            _run(["schtasks", "/Delete", "/TN", t["name"], "/F"])
        rc, out = _run(cmd)
        if rc == 0:
            print(f"  \u2705 {t['name']}  ({t['script']} {t.get('args') or ''})")
            # \u26052026-10-03\uff1a\u5feb\u7167\u578b\u4efb\u52a1\u8865\u5f00 StartWhenAvailable
            # \u26052026-10-14 R345\uff1a\u6539\u4e3a**\u6240\u6709**\u4efb\u52a1\u90fd\u5957\u4e00\u5c42\u7535\u6e90\u7b56\u7565
            #   \uff08\u7535\u6c60/\u7701\u7535\u4e0d\u8df3\u8fc7\u3001\u4e0d\u4e2d\u6b62\uff09\uff0c\u5feb\u7167\u578b\u4efb\u52a1\u518d\u53e0
            #   StartWhenAvailable\uff08\u9519\u8fc7\u5373\u8865\u8dd1\uff09\u3002\u7edf\u4e00\u8d70 `_apply_settings()`
            #   \u2014\u2014 \u53ea\u6539 Settings\uff0c\u4e0d\u5220\u4e0d\u91cd\u5efa\uff08\u91cd\u5efa\u4f1a\u91cd\u7f6e Last Run Time/Result\uff09\u3002
            #   \u2605\u4e0d\u8981\u7528 `schtasks /Change /Z`\uff1a/Z \u662f /Create \u7684\u53c2\u6570\uff0c
            #     /Change \u4e0b**\u4e0d\u751f\u6548** \u2014\u2014 \u5b9e\u6d4b\u4e09\u6761\u90fd\u8fd4\u56de rc=0\uff0c
            #     \u4f46 StartWhenAvailable \u4ecd\u662f False\u3002\u7528 ScheduledTasks \u63d0\u4f9b\u7684 API\u3002
            # ★2026-10-15 R346: 补跑判据改为数据驱动（见 _wants_catchup 的 docstring）；
            #   tasks.yaml 里 `wake: true` 再到点唤醒机器（默认不开，见 _settings_ps）。
            swa = _wants_catchup(t)
            wk = bool(t.get("wake"))
            rc2, out2 = _apply_settings(t["name"], swa, wk)
            if rc2 == 0:
                print("      \u21b3 \u5df2\u5957\u7535\u6e90\u7b56\u7565\uff08\u7535\u6c60/\u7701\u7535\u4e0d\u8df3\u8fc7\u3001\u4e0d\u4e2d\u6b62\uff09"
                      + ("\uff0bStartWhenAvailable\uff08\u9519\u8fc7\u8ba1\u5212\u65f6\u523b\u540e\u5c3d\u5feb\u8865\u8dd1\uff09" if swa else ""))
            else:
                print(f"      \u21b3 \u26a0 \u5957\u7535\u6e90\u7b56\u7565\u5931\u8d25 rc={rc2} {out2[:120]}")
        else:
            rc_all = 1
            hint = ("  <- 需要管理员权限：右键「安装计划任务.cmd」-> 以管理员身份运行"
                    if (("\u62d2\u7edd\u8bbf\u95ee" in out) or ("Access is denied" in out)) else "")
            print(f"  \u274c {t['name']}  rc={rc} {out[:160]}{hint}")
    if not dry:
        print("\n\u5b8c\u6210\u3002\u9a8c\u8bc1\uff1apython scripts/install_tasks.py --status")
        print("\u56de\u9000\uff1apython scripts/install_tasks.py --uninstall")
    return rc_all


def cmd_uninstall():
    for t in tasks():
        ok, _ = _query(t["name"])
        if ok:
            rc, out = _run(["schtasks", "/Delete", "/TN", t["name"], "/F"])
            print(("  \u2705 \u5df2\u5378\u8f7d " if rc == 0 else "  \u274c \u5378\u8f7d\u5931\u8d25 ") + t["name"] + ("" if rc == 0 else f" {out[:120]}"))
        else:
            print(f"  \u2013 \u672a\u6ce8\u518c\uff0c\u8df3\u8fc7 {t['name']}")
    return 0


def cmd_apply_settings(only: str = None):
    """★2026-10-14 R345 `--apply-settings`：把电源/补跑策略纠偏到**已注册**任务上。

    为什么不复用 `--install`：后者 `/Delete` + `/Create` 重建全部任务，需要管理员且有副作用
    —— 重建会重置 `Last Run Time` / `Last Run Result`（R344 里 18:05/18:10 那两条 rc=1 的
    schtasks 证据就是这么消失的）。本模式**只改 Settings**：触发器、动作、运行历史全不动。
    覆盖内容（见 BATTERY_POLICY_PS / CRITICAL_SNAPSHOT_TASKS）：
      · 所有任务：`DisallowStartIfOnBatteries=false` + `StopIfGoingOnBatteries=false`
      · 所有任务：`MultipleInstances=IgnoreNew`（不并发、不排队；错过由 SWA 补跑）
      · 快照型任务：再叠 `StartWhenAvailable=true`（错过计划时刻后尽快补跑）
    """
    if not _is_admin():
        print("⚠️ 当前不是管理员：改计划任务设置会被 Windows 拒绝（Access is denied）。")
        print("   请右键「安装计划任务.cmd」-> 以管理员身份运行；或管理员 PowerShell 里执行：")
        print("   python scripts/install_tasks.py --apply-settings")
        return 2
    rc_all, n = 0, 0
    only_names = [x.strip() for x in str(only or "").split(",") if x.strip()]
    for t in tasks():
        if only_names and t["name"] not in only_names:
            continue
        ok, _ = _query(t["name"])
        if not ok:
            print(f"  – 未注册，跳过 {t['name']}")
            continue
        swa = _wants_catchup(t)
        wk = bool(t.get("wake"))
        rc, out = _apply_settings(t["name"], swa, wk)
        n += 1
        if rc == 0:
            print(f"  ✅ {t['name']}  电池/省电不跳过、不中止；多实例=IgnoreNew"
                  + ("＋StartWhenAvailable（错过即补跑）" if swa else ""))
        else:
            rc_all = 1
            print(f"  ❌ {t['name']}  rc={rc} {out[:160]}")
    print(f"\n完成：处理 {n} 个已注册任务。验证：python scripts/install_tasks.py --status")
    return rc_all


def _startup_dir():
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return None
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "DSHQuant-PipelineWatcher"

# ★2026-10-08（用户报障「缺少对象: 'fso'」/ 0x800A01A8）：本常量是
#   `scripts/_pipeline_watcher_launch.vbs` 的**唯一事实来源**（守卫
#   `validation/test_launcher_vbs.py` 断言它与落盘文件逐字一致）。三条硬约束：
#   ① **纯 ASCII**：wscript 按**系统 ANSI(936)** 解码 .vbs，而落盘是 UTF-8 无 BOM ⇒ 行尾若恰好是
#      UTF-8 尾字节（0x81~0xFE）会与 LF(0x0A) 组成一个双字节字、**吞掉换行**（实测两处：句号
#      U+3002 = E3 80 82、全角右括号 U+FF09 = EF BC 89），下一行 `Set fso = ...` 被并进注释 ⇒
#      紧随其后的一行抛「缺少对象: 'fso'」（实测 cscript：`(3, 1) Microsoft VBScript 运行时错误`）。
#   ② **按脚本位置自推导仓根**：不再写死 PY/watcher 绝对路径（★R45 教训：写死旧根，搬家即失效）。
#   ③ 落盘必须 **CRLF 且不翻译换行**（见下方 `newline=""`：默认文本模式会把 "\n" 再翻成 "\r\n"，
#      得到 "\r\r\n"）。
WATCHER_LAUNCHER_BODY = r"""' DSHQuant pipeline_watcher launcher (hidden window) - HKCU\Run + DeckGuard use this file.
' ===========================================================================
' ASCII-ONLY BODY IS MANDATORY. Do NOT add Chinese / any non-ASCII comment here.
' Why: wscript decodes .vbs with the SYSTEM ANSI code page (936 on this box) while the
' file is stored as UTF-8 without BOM. A UTF-8 trail byte in 0x81..0xFE immediately
' before an LF (0x0A) is consumed as one DBCS character, so that newline DISAPPEARS and
' the next line merges into the comment. Measured on the pre-fix file: comments ending in
' U+3002 IDEOGRAPHIC FULL STOP (E3 80 82) and U+FF09 FULLWIDTH RIGHT PARENTHESIS
' (EF BC 89) each swallowed the following newline, so
' 'Set fso = CreateObject(...)' became part of a comment and the next line failed with
' "Microsoft VBScript runtime error: Object required: 'fso'" (0x800A01A8).
' Rule: English comments + CRLF endings. Guard: validation\test_launcher_vbs.py.
' ===========================================================================
' Repo root is derived from this script's own location (<repo>\scripts\ -> up two levels),
' so moving or copying the checkout never needs an edit here (R45: no hard-coded root).
' Callers: scripts\install_tasks.py (cmd_startup -> HKCU\Run value DSHQuant-PipelineWatcher,
' wscript.exe "<this file>") and deck\ensure_deck.py (WATCHER_VBS, subprocess wscript.exe).
' Exit codes: 2 = python missing, 3 = scripts\pipeline_watcher.py missing.
Option Explicit
Dim fso, sh, repo, py, w
Set fso = CreateObject("Scripting.FileSystemObject")
repo = fso.GetParentFolderName(fso.GetParentFolderName(WScript.ScriptFullName))
py = repo & "\.venv\Scripts\python.exe"
w = repo & "\scripts\pipeline_watcher.py"
If Not fso.FileExists(py) Then WScript.Quit 2
If Not fso.FileExists(w) Then WScript.Quit 3
Set sh = CreateObject("WScript.Shell")
sh.Run Chr(34) & py & Chr(34) & " " & Chr(34) & w & Chr(34), 0, False"""


def _read_run_key():
    """读 HKCU\\Run 里本项现值；未安装 / 无 winreg / 无权限 ⇒ None。

    ★2026-10-08（用户报障「无法找到脚本文件 ...\\_pipeline_watcher_launch.vbs」）：
      本项是**仓库之外**的状态 —— 文件扫描型守卫（`validation/test_stale_abs_root.py`
      只扫 .ps1/.cmd/.bat/.vbs 里的旧根字面量）永远看不到它。仓库一搬家（老根
      `D:\\DEEPSEEK\\DSHQuant` ⇒ `D:\\华为家庭存储\\DEEPSEEK\\DSHQuant`），注册表里的
      绝对路径就**静默指向桩目录**：`D:\\DEEPSEEK\\DSHQuant` 还在、`scripts\\` 已不在 ⇒
      登录时 wscript 弹「无法找到脚本文件」而**调度链本身照常**（DeckGuard 走计划任务、
      用的是当前根）⇒ 只有「下次开机不会自动守护」这一个后果，不体检就永远发现不了。
    """
    try:
        import winreg
    except Exception:
        return None
    try:
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ)
    except Exception:
        return None
    try:
        try:
            v, _ = winreg.QueryValueEx(k, RUN_VALUE)
            return v
        except FileNotFoundError:
            return None
    except Exception:
        return None
    finally:
        winreg.CloseKey(k)


def run_key_check(raw, base=None):
    """HKCU\\Run 登录自启指针的判据 —— **纯函数**，`--status` 与守卫共用。

    返回 `(verdict, reason)`：`True` 正常 / `False` 坏 / `None` 未安装（不是失败）。
    ★为什么必须拎成纯函数：守卫 `validation/test_run_key_pointer.py` 的 A1 **反证**要拿
      一条「搬家前旧根」的 cmdline 喂进**同一个**判据，证明它真能区分对错；判据若只活在
      `--status` 的 print 里，反证就只能抄一份实现 —— 那是自证，不是反证。
    ★为什么不能只断言「目标文件存在」：旧根那棵桩目录（实测 `D:\\DEEPSEEK\\DSHQuant`
      仍有 77 个文件 / 455 KB 残留）将来可能又长出 `scripts\\` ⇒ 「文件存在」会**放行**
      一个拉起**另一个检出**的自启项。判据必须落到「解析后的仓根 == 当前仓根」。
    """
    if not raw:
        return None, "未安装免管理员登录自启"
    base = Path(base or BASE)
    want = base / "scripts" / "_pipeline_watcher_launch.vbs"
    if "wscript" not in raw.lower():
        return False, "未用 wscript.exe 拉起"
    m = re.search(r'"([^"]+)"', raw)
    target = m.group(1) if m else raw.split(" ", 1)[-1].strip()
    p = Path(target)
    if not p.exists():
        return False, "目标文件不存在"
    try:
        if p.resolve() != want.resolve():
            return False, "指向本仓以外的副本（搬家前旧根 / 另一份检出）"
    except Exception:
        return False, "路径无法解析"
    return True, "指向本仓启动器"


def cmd_startup(uninstall: bool = False) -> int:
    # 免管理员备用方案：登录自启守护。
    # ★2026-10-03 修复：卸载原先**只删 HKCU\\...\\Run**，管不到「启动」文件夹里
    #   手工放的 .cmd；而安装路径写的是 Run 键 ⇒ 两个入口同时存在（实测同一时刻
    #   4 个 pipeline_watcher.py 进程，同一个任务被并排跑多次）。
    #   现在安装/卸载**两个入口都处理**，保证「同一台机器只有一个自启入口」。
    try:
        import winreg
    except Exception as e:
        print(f"\u274c \u65e0\u6cd5\u5bfc\u5165 winreg\uff1a{e}")
        return 1
    launcher = BASE / "scripts" / "_pipeline_watcher_launch.vbs"
    startup_cmd = None
    sd = _startup_dir()
    if sd is not None:
        startup_cmd = sd / "DSHQuant-PipelineWatcher.cmd"
    if uninstall:
        rc = 0
        try:
            k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE)
            try:
                winreg.DeleteValue(k, RUN_VALUE)
                print(f"\u2705 \u5df2\u79fb\u9664\u767b\u5f55\u81ea\u542f\u9879 HKCU\\{RUN_KEY}\\{RUN_VALUE}")
            except FileNotFoundError:
                print("\u2013 HKCU Run \u672a\u5b89\u88c5\u767b\u5f55\u81ea\u542f\u9879\uff0c\u8df3\u8fc7")
            winreg.CloseKey(k)
        except Exception as e:
            print(f"\u274c \u79fb\u9664\u6ce8\u518c\u8868\u5931\u8d25\uff1a{e}")
            rc = 1
        # ★启动文件夹入口（原实现漏掉的那一个）
        if startup_cmd is not None and startup_cmd.exists():
            try:
                startup_cmd.unlink()
                print(f"\u2705 \u5df2\u79fb\u9664\u542f\u52a8\u6587\u4ef6\u5939\u5165\u53e3\uff1a{startup_cmd}")
            except Exception as e:
                print(f"\u274c \u79fb\u9664\u542f\u52a8\u6587\u4ef6\u5939\u5165\u53e3\u5931\u8d25\uff1a{e}")
                rc = 1
        else:
            print("\u2013 \u542f\u52a8\u6587\u4ef6\u5939\u65e0\u672c\u4efb\u52a1\u5165\u53e3\uff0c\u8df3\u8fc7")
        return rc
    watcher = BASE / "scripts" / "pipeline_watcher.py"
    if not watcher.exists():
        print(f"\u274c \u7f3a\u5c11 {watcher}")
        return 1
    # ★2026-10-08：此前用 \uXXXX 转义把**中文注释**写进 .vbs（UTF-8 无 BOM）⇒ 见上方
    #   WATCHER_LAUNCHER_BODY 的三条硬约束（① 纯 ASCII ② 仓根自推导 ③ 不翻译换行）。
    #   常量本身**不含**末尾换行；这里补一个 CRLF 收尾（守卫按同一规则比对落盘文件）。
    body = WATCHER_LAUNCHER_BODY.replace("\r\n", "\n").replace("\n", "\r\n") + "\r\n"
    with open(launcher, "w", encoding="utf-8", newline="") as fh:
        fh.write(body)
    cmdline = f'wscript.exe "{launcher}"'
    # ★先去重：启动文件夹若已有手工入口，移除它，只保留 Run 键这一个入口
    if startup_cmd is not None and startup_cmd.exists():
        try:
            startup_cmd.unlink()
            print(f"\u26a0 \u53d1\u73b0\u5e76\u79fb\u9664\u91cd\u590d\u7684\u542f\u52a8\u6587\u4ef6\u5939\u5165\u53e3\uff08\u907f\u514d\u53cc\u91cd\u81ea\u542f\uff09\uff1a{startup_cmd}")
        except Exception as e:
            print(f"\u26a0 \u542f\u52a8\u6587\u4ef6\u5939\u5165\u53e3\u79fb\u9664\u5931\u8d25\uff08\u8bf7\u624b\u5220\uff09\uff1a{e}")
    try:
        k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE)
        winreg.SetValueEx(k, RUN_VALUE, 0, winreg.REG_SZ, cmdline)
        winreg.CloseKey(k)
    except Exception as e:
        print(f"\u274c \u5199\u6ce8\u518c\u8868\u5931\u8d25\uff1a{e}")
        print("   \u53ef\u624b\u52a8\u628a\u4e0b\u9762\u8fd9\u884c\u52a0\u5230\u300c\u4efb\u52a1\u8ba1\u5212\u7a0b\u5e8f\u300d\u6216\u542f\u52a8\u6587\u4ef6\u5939\uff1a")
        print(f"   {cmdline}")
        return 1
    print(f"\u2705 \u5df2\u5b89\u88c5\u514d\u7ba1\u7406\u5458\u767b\u5f55\u81ea\u542f\uff1aHKCU\\{RUN_KEY}\\{RUN_VALUE}")
    print("   \uff08\u5355\u4e00\u5165\u53e3\uff1a\u5df2\u786e\u4fdd\u542f\u52a8\u6587\u4ef6\u5939\u4e0d\u5b58\u5728\u540c\u540d\u5165\u53e3\uff09")
    print(f"   \u542f\u52a8\u5668\uff1a{launcher}")
    print("   \u767b\u5f55\u540e\u81ea\u52a8\u540e\u53f0\u8fd0\u884c\uff1b\u65e5\u5fd7 logs/pipeline_watcher.log")
    print(f'   \u7acb\u5373\u542f\u52a8\uff1awscript "{launcher}"')
    return 0


def main():
    ap = argparse.ArgumentParser(description="LWQuant \u8ba1\u5212\u4efb\u52a1\u6ce8\u518c\u5668")
    ap.add_argument("--status", action="store_true", help="\u67e5\u770b\u6ce8\u518c\u72b6\u6001")
    ap.add_argument("--install", action="store_true", help="\u6ce8\u518c/\u66f4\u65b0\u5168\u90e8\u4efb\u52a1")
    ap.add_argument("--uninstall", action="store_true", help="\u5378\u8f7d\u5168\u90e8\u4efb\u52a1")
    ap.add_argument("--apply-settings", action="store_true",
                    help="\u2605R345\uff1a\u53ea\u628a\u7535\u6e90/\u8865\u8dd1\u7b56\u7565\u7ea0\u504f\u5230**\u5df2\u6ce8\u518c**\u4efb\u52a1\uff08\u4e0d\u91cd\u5efa\uff0c\u9700\u7ba1\u7406\u5458\uff09")
    ap.add_argument("--dry-run", action="store_true", help="\u53ea\u6253\u5370\u5c06\u6267\u884c\u7684\u547d\u4ee4")
    ap.add_argument("--only", default=None, help="\u53ea\u5904\u7406\u67d0\u4e2a\u4efb\u52a1\u540d")
    ap.add_argument("--startup", action="store_true",
                    help="\u514d\u7ba1\u7406\u5458\u5907\u7528\uff1a\u5b89\u88c5\u767b\u5f55\u81ea\u542f\u5b88\u62a4\uff08\u65e0\u9700\u6253\u5f00 UAC\uff09")
    ap.add_argument("--startup-uninstall", action="store_true", help="\u5378\u8f7d\u514d\u7ba1\u7406\u5458\u81ea\u542f\u5b88\u62a4")
    args = ap.parse_args()
    if args.startup:
        return cmd_startup(False)
    if args.startup_uninstall:
        return cmd_startup(True)
    if args.status:
        return cmd_status()
    if args.apply_settings:
        return cmd_apply_settings(args.only)
    if args.uninstall:
        return cmd_uninstall()
    if args.install or args.dry_run:
        return cmd_install(args.dry_run, args.only)
    return cmd_status()


if __name__ == "__main__":
    sys.exit(main())
