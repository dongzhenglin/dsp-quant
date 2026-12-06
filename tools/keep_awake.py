# -*- coding: utf-8 -*-
"""tools/keep_awake.py — DSHQuant 运行期间「不睡眠 · 不息屏」守护（守夜人）

业主诉求（2026-11-17）
----------------------
「DSHQuant 程序允许过程中，电脑不息屏，确保程序一直在运行。」
（原话；「允许」应为「运行」）

为什么需要它（本仓实测过的代价）
--------------------------------
* 2026-10-13 18:22：某用户态进程 `SetSuspendState` ⇒ 机器睡眠 43 分钟，三个正在跑的任务被系统
  以 `0x40010004`（DBG_TERMINATE_PROCESS）收回（`docs/改造完成记录_20261013.md` R344）。
* 2026-10-15：同型睡眠让 `LWQuant-DailyPipeline` **从未启动**（`LastTaskResult=267011`），
  被迫把 13 个任务整体后移到 19:05 之后（`docs/改造完成记录_20261020.md` R357）。
* 本机电源计划实测（2026-11-17）：`STANDBYIDLE` 交流 300 s / 直流 180 s、`VIDEOIDLE` 交流 600 s
  ⇒ 只要 5 分钟没人操作就会睡，而日链单步常跑几十分钟。

做法（**不改系统电源计划**）
----------------------------
用 Win32 `SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED)`
在**独立线程**里持一个电源请求：只要本进程活着，系统就不进入睡眠、显示器也不关闭。
进程退出/被杀 ⇒ 线程消失 ⇒ 电源请求自动释放，系统恢复原有电源计划 —— **零残留、可逆**。

判据是「DSHQuant 正在运行」，不是「本守护常驻」：
每轮扫一次进程，命中**本仓进程**（工作目录或 exe 在仓根下，且不是本守护自己/它的子进程）才持有；
检出 0 个 DSHQuant 进程（程序已关闭）⇒ 释放，屏幕按原电源计划关闭（省电/护屏）。
`deck/deck_server.py`（GUI 服务）、`launcher.py`（一键启动器）、`scripts/pipeline_watcher.py`
（调度器）**都算"程序在运行"**——它们就是程序本身；排除它们会让"程序开着但五分钟没点击"就睡回去，
正是业主报障的场景。状态文件里同时给出「会话进程数 / 其中工作进程数」，便于分辨"开着但没干活"。

用法
----
    python tools/keep_awake.py watch             # 常驻守护（隐藏窗口；HKCU\\Run 自启 + watcher 看护）
    python tools/keep_awake.py status [--powercfg]   # 一页纸：谁在防睡、证据在哪
    python tools/keep_awake.py probe             # 只扫一遍：哪些进程算「DSHQuant 在运行」
    python tools/keep_awake.py test --hold-seconds 15  # 前台自检：持 15 s（另一窗口跑 powercfg /requests 对照）

退出码：0 正常（含"已有实例在跑"）/ 2 平台不支持或无法探测 / 3 电源请求保持失败 / 4 参数错。

可核对的事实（不是推断）
------------------------
* 持有期间以**管理员**运行 `powercfg /requests` ⇒ 应出现一行 `python.exe` + `[EXECUTION]`；
  释放后该行消失。★本机实测（2026-11-17）：`powercfg /requests` **非管理员 rc=1、无输出**
  （"此命令需要管理员权限"），所以普通用户态**拿不到**这个证据 —— 脚本不去伪造它。
* `logs/keep_awake/journal_YYYYMMDD.jsonl`：每次 获得/释放/心跳/失败 都留痕（含当时进程数与样本命令行）。
* `logs/keep_awake/status.json`：每轮覆盖，`state=held|idle` + 进程数 + 时间戳（供页面/运维读）。
* 最硬的验收：**屏幕真的不灭**（业主肉眼）。API 无"屏幕当前是否点亮"的读口，本脚本不谎称能证明它。

环境变量
--------
    DSQ_KEEP_AWAKE=0          关闭持有（演练/临时放开；watch 仍会记录状态）
    DSQ_KEEP_AWAKE_ROOTS      额外仓根（`;` 分隔；默认本仓根 + 迁库前旧根 `D:\\DEEPSEEK\\DSHQuant`）

边界（说清楚，免得当成万能）
----------------------------
1. **合盖仍会睡**：`SetThreadExecutionState` 挡的是"空闲计时"，挡不住「合上盖子 / 按电源键」。
   要合盖也不睡，须改电源计划的合盖动作（系统级、需管理员，本脚本刻意不做）。
2. **只对当前用户会话有效**：注销/切换用户后请求随之消失（符合预期：没人用就该按计划睡）。
3. 不是「让机器睡了也能跑」的替代品：睡眠期间进程收不到 CPU。`RTCWAKE`/`WakeToRun` 是另一条
   独立链路（见 `docs/改造完成记录_20261015.md`）。
4. 不排除"用户自己在仓根开的 cmd 窗口"也会被算作程序在运行（命令历史/日志里很常见）——
   宁可多守一会儿，也不要在业主正在看页面时睡下去。
"""
from __future__ import annotations

import argparse
import atexit
import ctypes
import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parent.parent
STATE_DIR = ROOT / "logs" / "keep_awake"
LOCK = STATE_DIR / "guard.lock"
STATUS = STATE_DIR / "status.json"
JOURNAL_DIR = STATE_DIR

IS_WINDOWS = os.name == "nt"
DEFAULT_POLL_SEC = 10
HEARTBEAT_SEC = 600           # journal 心跳间隔（只在持有期间写）
STALE_SEC = 300               # watcher 判定守护卡死/失联的门槛

WORK_PROCESS_NAMES = ("python.exe", "pythonw.exe", "node.exe", "cmd.exe")
# 只排除"本守护自己"：程序自身的服务/启动器/调度器都算「DSHQuant 在运行」
SELF_MARKERS = ("tools/keep_awake.py", "tools\\keep_awake.py")

# --------------------------------------------------------------------------- 平台
if IS_WINDOWS:
    _K32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _K32.SetThreadExecutionState.restype = ctypes.c_uint
    _K32.SetThreadExecutionState.argtypes = [ctypes.c_uint]
    _K32.OpenProcess.restype = ctypes.c_void_p
    _K32.OpenProcess.argtypes = [ctypes.c_uint, ctypes.c_int, ctypes.c_uint]
    _K32.GetExitCodeProcess.restype = ctypes.c_int
    _K32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    _K32.CloseHandle.restype = ctypes.c_int
    _K32.CloseHandle.argtypes = [ctypes.c_void_p]
else:                                     # 非 Windows：一律降级为空操作
    _K32 = None

ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002
ES_CONTINUOUS = 0x80000000


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _atomic_write(p: Path, text: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, p)


def log(event: str, **kw: Any) -> None:
    """写 journal（append-only JSONL）；任何失败都不得影响守护本身。"""
    try:
        JOURNAL_DIR.mkdir(parents=True, exist_ok=True)
        rec = {"ts": _now(), "event": event, "pid": os.getpid(), **kw}
        with (JOURNAL_DIR / f"journal_{datetime.now():%Y%m%d}.jsonl").open(
                "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


# --------------------------------------------------------------------- 电源请求
def supported() -> bool:
    return bool(IS_WINDOWS and _K32 is not None)


def set_execution_state(flags: int) -> bool:
    """在当前线程设置执行状态。返回 True = 调用本身成功（非 0）。

    ★2026-11-17 实测坑：该 API 返回 **位掩码** 且 `ctypes` 默认按有符号 int 解释 ⇒
    持有成功时读到的是 **-2147483648**（= 0x80000000）而非正数。因此只能用「!= 0」判成功，
    写 `> 0` 会把成功误判成失败。
    """
    if not supported():
        return False
    try:
        rc = int(_K32.SetThreadExecutionState(ctypes.c_uint(flags & 0xFFFFFFFF)))
    except Exception:
        return False
    return rc != 0


def release_execution_state() -> None:
    if supported():
        try:
            _K32.SetThreadExecutionState(ctypes.c_uint(ES_CONTINUOUS))
        except Exception:
            pass


def exec_flags(display: bool = True) -> int:
    flags = ES_CONTINUOUS | ES_SYSTEM_REQUIRED
    if display:
        flags |= ES_DISPLAY_REQUIRED
    return flags


class Hold:
    """在**独立线程**里持电源请求。

    为什么必须单独线程：`SetThreadExecutionState` 是 per-thread 状态。若在主线程设置，
    主线程一退出（或别的代码覆盖）请求就没了；独立线程只做「设置 + 存活」两件事，
    语义最简单，进程一死线程必死 ⇒ 请求必然释放（不会留下"幽灵防睡"）。
    """

    def __init__(self, display: bool = True, keepalive_sec: float = 60.0,
                 name: str = "keep-awake") -> None:
        self.display = display
        self.keepalive_sec = max(5.0, float(keepalive_sec or 60.0))
        self.name = name
        self.ok = False
        self.error = ""
        self._alive = True
        self._thread: Optional[threading.Thread] = None
        self._started = threading.Event()

    def start(self, timeout: float = 5.0) -> "Hold":
        if not supported():
            self.error = "非 Windows / kernel32 不可用"
            self._started.set()
            return self
        self._thread = threading.Thread(target=self._run, name=self.name, daemon=True)
        self._thread.start()
        self._started.wait(timeout)
        return self

    def _run(self) -> None:
        flags = exec_flags(self.display)
        try:
            self.ok = set_execution_state(flags)
            if not self.ok:
                self.error = "SetThreadExecutionState 返回 0"
        except Exception as e:                     # pragma: no cover - 防御
            self.ok = False
            self.error = f"{type(e).__name__}: {e}"
        finally:
            self._started.set()
        # 周期续持：极端情况下别的代码可能改写本线程状态，续持代价可忽略（微秒级）
        while self._alive and self.ok:
            for _ in range(int(self.keepalive_sec)):
                if not self._alive:
                    break
                time.sleep(1.0)
            if self._alive and self.ok and not set_execution_state(flags):
                self.ok = False
                self.error = "续持失败"
        release_execution_state()

    def release(self) -> None:
        self._alive = False
        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=3.0)

    @property
    def held(self) -> bool:
        return bool(self.ok and self._alive)


# --------------------------------------------------------------------- 进程判定
def _norm(p: str) -> str:
    try:
        return os.path.normcase(os.path.abspath(str(p))).rstrip("\\/")
    except Exception:
        return ""


def _under(path: str, roots: Sequence[str]) -> bool:
    p = _norm(path)
    if not p:
        return False
    for r in roots:
        rn = _norm(r)
        if rn and (p == rn or p.startswith(rn + os.sep) or p.startswith(rn + "/")):
            return True
    return False


def roots() -> List[str]:
    extra = os.environ.get("DSQ_KEEP_AWAKE_ROOTS", "")
    out = [str(ROOT)]
    for x in extra.split(";"):
        x = x.strip()
        if x:
            out.append(x)
    if not any(_norm(x) == _norm(r"D:\DEEPSEEK\DSHQuant") for x in out):
        out.append(r"D:\DEEPSEEK\DSHQuant")   # 迁库前旧根（若还有进程残留也要算）
    return out


def enabled() -> bool:
    return os.environ.get("DSQ_KEEP_AWAKE", "1").strip().lower() not in ("0", "false", "off", "no")


def _cmdline(proc) -> str:
    try:
        parts = proc.info.get("cmdline") or []
        if not parts:
            return ""
        try:
            return subprocess.list2cmdline([str(x) for x in parts])
        except Exception:
            return " ".join(str(x) for x in parts)
    except Exception:
        return ""


def _is_self(proc) -> bool:
    cl = _cmdline(proc).replace("/", os.sep).lower()
    return any(m.replace("/", os.sep).lower() in cl for m in SELF_MARKERS)


def _ancestors(proc, cache: Dict[int, Any], depth: int = 6) -> List[Any]:
    out = []
    cur = proc
    for _ in range(depth):
        try:
            ppid = cur.ppid()
        except Exception:
            break
        parent = cache.get(ppid)
        if parent is None:
            break
        out.append(parent)
        cur = parent
    return out


def _is_descendant_of_self(proc, cache: Dict[int, Any], me: int) -> bool:
    """本守护自己 spawn 的进程（例如 test 里拉起的打印命令）不算 DSHQuant。"""
    for a in _ancestors(proc, cache):
        try:
            if a.pid == me:
                return True
        except Exception:
            continue
    return False


def _kind_of(cmd: str) -> str:
    c = cmd.lower()
    if "deck_server.py" in c:
        return "deck"
    if "launcher.py" in c:
        return "launcher"
    if "pipeline_watcher.py" in c:
        return "watcher"
    if "task_run.py" in c or "task_launcher" in c:
        return "task"
    return "work"


def probe(roots_list: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    """扫一遍：哪些进程算「DSHQuant 正在运行」。纯只读，供 status/probe/guard 共用。"""
    rs = list(roots_list or roots())
    out: Dict[str, Any] = {"ts": _now(), "roots": rs, "n": 0, "n_work": 0,
                           "procs": [], "error": ""}
    try:
        import psutil
    except Exception as e:
        out["error"] = f"psutil 不可用: {e}"
        return out
    me = os.getpid()
    try:
        all_procs = list(psutil.process_iter(["pid", "name", "cwd", "cmdline", "exe",
                                              "create_time"]))
    except Exception as e:
        out["error"] = f"process_iter 失败: {e}"
        return out
    cache = {p.info["pid"]: p for p in all_procs if p.info.get("pid")}
    hits: List[Dict[str, Any]] = []
    for p in all_procs:
        try:
            info = p.info
            pid = info.get("pid")
            name = (info.get("name") or "").lower()
            if not pid or pid == me or name not in WORK_PROCESS_NAMES:
                continue
            cwd = info.get("cwd") or ""
            exe = info.get("exe") or ""
            if not (_under(cwd, rs) or _under(exe, rs)):
                continue
            if _is_self(p) or _is_descendant_of_self(p, cache, me):
                continue
            cmd = _cmdline(p)
            ct = info.get("create_time")
            hits.append({
                "pid": pid,
                "name": info.get("name"),
                "cwd": cwd,
                "cmd": cmd[:220],
                "kind": _kind_of(cmd),
                "since": datetime.fromtimestamp(ct).strftime("%H:%M:%S") if ct else "",
            })
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        except Exception:
            continue
    hits.sort(key=lambda x: (x["kind"] != "work", x["pid"]))
    out["n"] = len(hits)
    out["n_work"] = sum(1 for x in hits if x["kind"] == "work")
    out["procs"] = hits
    return out


# ------------------------------------------------------------------ 状态/锁文件
def read_status() -> Optional[Dict[str, Any]]:
    try:
        return json.loads(STATUS.read_text(encoding="utf-8"))
    except Exception:
        return None


def _write_status(payload: Dict[str, Any]) -> None:
    try:
        _atomic_write(STATUS, json.dumps(payload, ensure_ascii=False, indent=1))
    except Exception:
        pass


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            h = _K32.OpenProcess(0x1000, False, pid)      # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return False
            try:
                code = ctypes.c_ulong(0)
                if _K32.GetExitCodeProcess(h, ctypes.byref(code)):
                    return code.value == 259               # STILL_ACTIVE
                return True
            finally:
                _K32.CloseHandle(h)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def lock_owner() -> Optional[Dict[str, Any]]:
    """锁文件里的持有者（pid/启动时间）；已死或损坏 ⇒ None。"""
    try:
        data = json.loads(LOCK.read_text(encoding="utf-8"))
    except Exception:
        return None
    pid = data.get("pid")
    if not pid or not _pid_alive(int(pid)):
        return None
    return data


def _acquire_lock() -> Tuple[bool, str]:
    owner = lock_owner()
    if owner:
        return False, f"已有守护在跑 pid={owner.get('pid')}（起于 {owner.get('started')}）"
    try:
        _atomic_write(LOCK, json.dumps({"pid": os.getpid(), "started": _now(),
                                        "cmdline": " ".join(sys.argv)}, ensure_ascii=False))
    except Exception as e:
        return False, f"写锁失败: {e}"
    try:
        atexit.register(_release_lock)
    except Exception:
        pass
    return True, ""


def _release_lock() -> None:
    try:
        data = json.loads(LOCK.read_text(encoding="utf-8"))
        if int(data.get("pid") or 0) == os.getpid():
            LOCK.unlink()
    except Exception:
        pass


def guard_status() -> Dict[str, Any]:
    """守护是否在跑 + 状态文件是否新鲜（供 watcher / Deck 守护读，纯只读）。"""
    owner = lock_owner()
    st = read_status() or {}
    age: Optional[float] = None
    ts = st.get("ts") or ""
    if ts:
        try:
            age = (datetime.now() - datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")).total_seconds()
        except Exception:
            age = None
    stale = bool(owner) and (age is None or age > STALE_SEC)
    return {"running": bool(owner), "pid": (owner or {}).get("pid"),
            "started": (owner or {}).get("started"), "state": st.get("state"),
            "ts": ts, "age_sec": None if age is None else round(age, 1),
            "n": st.get("n"), "n_work": st.get("n_work"), "stale": stale}


def run_detached(poll: int = DEFAULT_POLL_SEC) -> subprocess.Popen:
    """以**隐藏窗口 + 脱离本会话作业**的方式拉起 `watch`（DETACHED_PROCESS）。

    为什么要脱离作业：本仓实测（`docs/改造完成记录_20261006.md`）`Start-Process -WindowStyle
    Hidden` 扛不住受管作业被杀 —— 父进程一死子进程陪葬。`DETACHED_PROCESS` 让守护不挂在
    调用者的控制台/作业上，父进程退出后它继续守夜。
    """
    creationflags = 0
    if os.name == "nt":
        creationflags = (getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
                         | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
    stderr = None
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        stderr = open(STATE_DIR / "guard_stderr.log", "ab", buffering=0)
        proc = subprocess.Popen(
            [sys.executable, "-B", "-X", "utf8", str(Path(__file__).resolve()),
             "watch", "--poll", str(int(poll or DEFAULT_POLL_SEC))],
            cwd=str(ROOT), env=dict(os.environ), stdin=subprocess.DEVNULL,
            stdout=stderr, stderr=subprocess.STDOUT, creationflags=creationflags)
    except Exception:
        if stderr is not None:
            try:
                stderr.close()
            except Exception:
                pass
        raise
    finally:
        # 句柄交给子进程后父进程关掉自己那份（否则父进程退出前文件被锁住）
        if stderr is not None:
            try:
                stderr.close()
            except Exception:
                pass
    return proc


def supervise(poll: int = DEFAULT_POLL_SEC) -> str:
    """watcher / Deck 守护调用：守护不在（或卡死）就拉起；返回一行可写日志的结论。"""
    st = guard_status()
    if st["running"] and not st["stale"]:
        return f"keep_awake: {st['state'] or '?'} pid={st['pid']}（{st['ts']}）"
    if st["running"] and st["stale"]:
        try:                                      # 卡死：只杀锁里那个 PID（不杀别的 python）
            if os.name == "nt":
                _K32.TerminateProcess(_K32.OpenProcess(0x0001, False, int(st["pid"])), 0)
            else:
                os.kill(int(st["pid"]), 15)
        except Exception:
            pass
        try:
            LOCK.unlink()
        except Exception:
            pass
    try:
        p = run_detached(poll)
    except Exception as e:
        return f"keep_awake: 拉起失败 {type(e).__name__}: {e}"
    for _ in range(10):                           # 等它写锁（最多 ~5s），回读真实 PID
        time.sleep(0.5)
        st2 = guard_status()
        if st2["running"]:
            return f"keep_awake: 已拉起 pid={st2['pid']}（{st2['state']}）"
    return f"keep_awake: 拉起后 5s 内未就位（spawned pid={getattr(p, 'pid', '?')}）"


def _powercfg_requests() -> Tuple[int, str]:
    try:
        out = subprocess.run(["powercfg", "/requests"], capture_output=True, text=True,
                             errors="replace", timeout=25)
        return int(out.returncode), ((out.stdout or "").strip() or (out.stderr or "").strip())
    except Exception as e:
        return -1, f"powercfg 调用失败: {e}"


# --------------------------------------------------------------------- 各子命令
def cmd_probe(args: argparse.Namespace) -> int:
    r = probe()
    if r.get("error"):
        print(f"探测失败：{r['error']}")
        return 2
    print(f"仓根：{r['roots'][0]}")
    print(f"DSHQuant 进程：{r['n']} 个（其中工作进程 {r['n_work']} 个；已排除本守护及其子进程）")
    for p in r["procs"]:
        print(f"  pid={p['pid']:<7} {p['name']:<12} [{p['kind']:<8}] 起于 {p['since']}  "
              f"{p['cmd'][:118]}")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    st = read_status()
    owner = lock_owner()
    r = probe()
    print("== DSHQuant 防睡/防息屏守护 ==")
    print(f"时间         : {_now()}")
    print(f"平台支持     : {'是' if supported() else '否（非 Windows，脚本降级为空操作）'}")
    print(f"开关         : DSQ_KEEP_AWAKE={'on' if enabled() else 'off'}")
    if owner:
        print(f"守护进程     : 运行中 pid={owner.get('pid')}（起于 {owner.get('started')}）")
    else:
        print("守护进程     : 未运行（启动：python tools/keep_awake.py watch；"
              "登录自启：scripts\\install_tasks.py --startup）")
    if st:
        print(f"当前状态     : {st.get('state')} · 上次样本 {st.get('ts')} · "
              f"进程 {st.get('n')}（工作 {st.get('n_work')}）")
        for x in (st.get("procs") or [])[:8]:
            print(f"               - pid={x.get('pid')} {x.get('name')} [{x.get('kind')}] "
                  f"{str(x.get('cmd'))[:100]}")
        if st.get("state") == "held":
            print("含义         : 守护持有 ES_CONTINUOUS|ES_SYSTEM_REQUIRED|ES_DISPLAY_REQUIRED "
                  "⇒ 不睡眠、不关屏")
        elif st.get("state") == "idle":
            print("含义         : 未检出 DSHQuant 进程 ⇒ 已交还原电源计划（到点会睡/关屏）")
    else:
        print("当前状态     : 无状态文件（守护从未跑过？）")
    print(f"此刻探测     : DSHQuant 进程 {r.get('n')} 个 · 工作进程 {r.get('n_work')} 个"
          + (f"（{r.get('error')}）" if r.get("error") else ""))
    if args.powercfg:
        code, text = _powercfg_requests()
        print(f"== powercfg /requests（rc={code}）==")
        print(text or "(无输出)")
        if code != 0:
            print("★非管理员实测无输出/rc=1（'此命令需要管理员权限'）⇒ 想看这条证据，请用管理员终端跑；"
                  "守护不伪造该证据。")
    return 0


def cmd_test(args: argparse.Namespace) -> int:
    hold_sec = max(1, int(args.hold_seconds))
    r = probe()
    print(f"[test] 平台={'Windows' if supported() else '非 Windows'}"
          f" · 当前 DSHQuant 进程 {r.get('n')} 个（工作 {r.get('n_work')}） · 持有 {hold_sec}s")
    h = Hold().start()
    if not h.ok:
        print(f"[test] ❌ 无法持有电源请求：{h.error or 'unknown'}")
        return 3 if supported() else 2
    log("test_hold", seconds=hold_sec, n=r.get("n"))
    print("[test] ✅ 已持有 ES_CONTINUOUS|ES_SYSTEM_REQUIRED|ES_DISPLAY_REQUIRED")
    print("[test] 另开**管理员**窗口执行：powercfg /requests ⇒ 应出现 python.exe / [EXECUTION]")
    try:
        deadline = time.time() + hold_sec
        while time.time() < deadline:
            time.sleep(min(1.0, max(0.0, deadline - time.time())))
    except KeyboardInterrupt:
        pass
    finally:
        h.release()
        log("test_release", seconds=hold_sec)
    print("[test] 已释放；再跑 powercfg /requests ⇒ python.exe 那一行应消失")
    return 0


def cmd_watch(args: argparse.Namespace) -> int:
    poll = max(3, int(args.poll or DEFAULT_POLL_SEC))
    ok, why = _acquire_lock()
    if not ok:
        print(f"keep_awake: {why}；本次退出（设计内）")
        return 0
    if not supported():
        print("keep_awake: 非 Windows，降级为空操作（不持有电源请求）")
    if not enabled():
        print("keep_awake: DSQ_KEEP_AWAKE=0 ⇒ 只记录状态、不持有电源请求")
    print(f"keep_awake: 启动 pid={os.getpid()} 轮询 {poll}s · 日志 {JOURNAL_DIR}")
    log("guard_start", poll=poll, roots=roots(), enabled=enabled())

    hold: Optional[Hold] = None
    state = "init"
    last_beat = 0.0
    wake = threading.Event()
    try:
        import signal

        def _stop(_signum=None, _frame=None):
            wake.set()

        for sig in (getattr(signal, "SIGINT", None), getattr(signal, "SIGTERM", None),
                    getattr(signal, "SIGBREAK", None)):
            if sig is not None:
                try:
                    signal.signal(sig, _stop)
                except Exception:
                    pass
        while not wake.is_set():
            r = probe()
            n = int(r.get("n") or 0)
            want = bool(n) and enabled() and supported()
            if want and hold is None:
                hold = Hold().start()
                if hold.ok:
                    state = "held"
                    log("acquired", n=n, n_work=r.get("n_work"),
                        procs=[p["cmd"][:120] for p in r["procs"][:8]])
                    print(f"[{_now()}] ACQUIRED  n={n}（工作 {r.get('n_work')}）"
                          f" ⇒ 不睡眠、不关屏", flush=True)
                else:
                    state = "failed"
                    log("hold_failed", n=n, error=hold.error)
                    print(f"[{_now()}] HOLD-FAILED {hold.error}", flush=True)
                    hold = None
            elif not want and hold is not None:
                hold.release()
                hold = None
                state = "released"
                log("released", n=n, reason="no_proc" if n == 0 else "disabled_or_unsupported")
                print(f"[{_now()}] RELEASED n={n}（无 DSHQuant 进程 ⇒ 交还电源计划）", flush=True)
            elif not want and state in ("init", "released", "failed"):
                state = "idle"
            _write_status({
                "ts": _now(), "pid": os.getpid(), "state": state,
                "n": n, "n_work": r.get("n_work"), "enabled": enabled(),
                "procs": [{"pid": p["pid"], "name": p["name"], "kind": p["kind"],
                           "cmd": p["cmd"][:160]} for p in r["procs"][:8]],
            })
            now = time.time()
            if state == "held" and now - last_beat >= HEARTBEAT_SEC:
                last_beat = now
                log("heartbeat", n=n)
            wake.wait(poll)
    finally:
        if hold is not None:
            hold.release()
        log("guard_stop", state=state)
        _write_status({"ts": _now(), "pid": os.getpid(), "state": "stopped", "n": 0,
                       "n_work": 0, "procs": []})
        _release_lock()
        print("keep_awake: 已退出，电源请求已释放", flush=True)
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="DSHQuant 运行期间不睡眠/不息屏守护")
    sub = ap.add_subparsers(dest="cmd")
    p_watch = sub.add_parser("watch", help="常驻守护（默认）")
    p_watch.add_argument("--poll", type=int, default=DEFAULT_POLL_SEC)
    p_watch.set_defaults(func=cmd_watch)
    p_status = sub.add_parser("status", help="查看状态")
    p_status.add_argument("--powercfg", action="store_true", help="同时打印 powercfg /requests")
    p_status.set_defaults(func=cmd_status)
    p_probe = sub.add_parser("probe", help="扫一遍 DSHQuant 进程")
    p_probe.set_defaults(func=cmd_probe)
    p_test = sub.add_parser("test", help="前台持有若干秒（自检）")
    p_test.add_argument("--hold-seconds", type=int, default=15)
    p_test.set_defaults(func=cmd_test)
    args = ap.parse_args(list(argv) if argv is not None else None)
    if not getattr(args, "func", None):
        args.func = cmd_watch
    return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main())
