# -*- coding: utf-8 -*-
"""scripts/pipeline_watcher.py  免管理员的数据链守护（2026-09-15）

背景
----
本机非管理员进程访问任务计划会被 Windows 拒绝（schtasks ->「拒绝访问」），
在受限账户 / UAC 不可用的机器上 LWQuant-* 计划任务注册不上  数据链不自动跑。

本守护读取与计划任务**同一份清单**（config/tasks.yaml 或 .example），
在用户会话里按时执行任务脚本，等价于一个「用户态 Task Scheduler」，无需管理员。
由 `python scripts/install_tasks.py --startup` 放入启动文件夹，登录即后台运行。

用法
----
  python scripts/pipeline_watcher.py            # 前台运行（调试）
  python scripts/pipeline_watcher.py --once     # 只跑一轮到期判断（调试）
  python scripts/pipeline_watcher.py --status   # 看状态与日志位置
  python scripts/pipeline_watcher.py --force    # 忽略已有实例，强制启动（排障用）

单例锁（★2026-10-03 修复）
--------------------------
背景：本守护曾被**两个开机自启入口**同时拉起（HKCU\\...\\Run 与「启动」文件夹
指向同一个 vbs），实测同一时刻有 4 个本脚本进程在跑；而脚本原先只用**进程内**的
_STATE 去重，跨进程完全无效 ⇒ 同一个任务被并排执行多次（审计实测到
backfill_valuation_history / fix_bars_preclose_exdate / fetch_tick_astock
等成对重复进程）。且并发只会在「未被计划任务注册」的任务上暴露——14 个已注册
任务被 _task_registered() 跳过，剩下 7 个未注册任务则被每个实例各跑一遍。

现在：进程启动即抢占 `logs/pipeline_watcher.lock`（写入 PID + 启动时间 + 命令行）。
  · 锁存在且 PID 存活  → 直接退出（退出码 0：本就无事可做）
  · 锁存在但 PID 已死  → 判定为崩溃残留，抢占并记日志
  · --force            → 无条件抢占（并记下被打断的 PID）
锁在 atexit / finally 两条路径上按「先确认锁仍属于自己」再删除，绝不删别人的锁。
"""
from __future__ import annotations

import argparse
import atexit
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.sched_tasks import tasks, script_path, missing_scripts  # noqa: E402

try:                                                    # ★2026-11-17 防睡/防息屏看护
    from tools.keep_awake import supervise as _ka_supervise
except Exception:                                       # 缺文件/坏环境也不能拖垮调度器
    _ka_supervise = None

LOG = BASE / "logs" / "pipeline_watcher.log"
LOCK = BASE / "logs" / "pipeline_watcher.lock"
_STATE = set()          # 已触发过的 "task@YYYY-MM-DD HH:MM"（进程内；跨进程由 LOCK 保证）
_KA_LAST = 0.0          # 上次看护 keep_awake 的时刻（节流）
KA_EVERY = 120          # 每 120 s 看护一次（与 30 s 主循环解耦，失败也不刷日志）
_KA_LAST_TXT = ""       # 上次写进日志的看护结论（同结论不重复刷）
_KA_LAST_LOG = 0.0      # 上次写日志的时刻（同结论最多每 30 min 复述一次）
KA_REPEAT = 1800


def log(msg: str) -> None:
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def _parse_hm(s, default):
    try:
        h, m = str(s or default).split(":")
        return int(h), int(m)
    except Exception:
        h, m = str(default).split(":")
        return int(h), int(m)


# ---------------------------------------------------------------- 单例锁
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259
XCLOSE_GRACE = 0.6       # 秒：判定「残留锁」前对 PID 复查两次的间隔（见 _acquire_singleton）


def _pid_alive(pid: int) -> bool:
    """PID 是否仍存活。跨平台：Windows 用 OpenProcess，POSIX 用 os.kill(pid, 0)。"""
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.GetExitCodeProcess.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        h = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not h:
            # 打不开：权限不足时（ERROR_ACCESS_DENIED=5）视为存活，绝不误判成死亡而抢占
            return ctypes.get_last_error() == 5
        try:
            code = wintypes.DWORD()
            if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
                return True
            return code.value == _STILL_ACTIVE
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:
        return True


def _read_lock() -> dict:
    try:
        txt = LOCK.read_text(encoding="utf-8").strip()
    except Exception:
        return {}
    out: dict = {}
    for part in txt.split("|"):
        k, _, v = part.partition("=")
        if k:
            out[k.strip()] = v.strip()
    try:
        out["_pid"] = int(out.get("pid", "0"))
    except Exception:
        out["_pid"] = 0
    return out


def _release_lock() -> None:
    """只在锁仍属于自己时删除——绝不删别人的锁。"""
    if _LOCK_OWNED["pid"] is None:
        return
    try:
        cur = _read_lock()
        if cur.get("_pid") == _LOCK_OWNED["pid"] and cur.get("since") == _LOCK_OWNED["since"]:
            LOCK.unlink()
            log(f"released singleton lock (pid={_LOCK_OWNED['pid']})")
    except Exception:
        pass
    _LOCK_OWNED["pid"] = None


def _acquire_singleton(force: bool = False, label: str = "") -> bool:
    """抢占单例锁。返回 True=已持有（由 atexit 自动释放），False=已有实例在跑。

    ★2026-10-03 竞赛修正：一开始只要「锁里的 PID 已死」就直接抢占，结果在
    「A 释放锁 → B 重新创建」这段窗口里，两个同时启动的进程会先后都拿到锁
    （实测 5 个并发全部 acquired=5）。存活判定天然是**事后**观察：刚 fork 出来
    的兄弟进程、或刚退出但 PID 尚未被回收的进程，都会被误判为「残留」。
    因此抢占前必须先在 XCLOSE_GRACE 内**连续两次**判定其 PID 不存在，再到
    事后比对 inode——期间若锁被换过（不是我们刚读的那份），说明是正常交接，
    退回重试而不是抢占。
    """
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    me = os.getpid()
    for _ in range(4):
        try:
            fd = os.open(str(LOCK), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            cur = _read_lock()
            other = cur.get("_pid", 0)
            if other == me:
                return True
            alive = bool(other) and _pid_alive(other)
            if alive and not force:
                log(f"another pipeline_watcher is already running (pid={other}, "
                    f"since={cur.get('since', '?')}) — this instance exits")
                return False
            try:
                seen = os.stat(LOCK)
            except FileNotFoundError:
                continue          # 交接窗口：所有者刚释放，回到重试
            if not force:
                time.sleep(XCLOSE_GRACE)
                if _pid_alive(other):
                    log(f"lock holder pid={other} reappeared during grace — "
                        f"this instance exits")
                    return False
                try:
                    now_st = os.stat(LOCK)
                except FileNotFoundError:
                    continue
                if (now_st.st_ino, now_st.st_mtime_ns) != (seen.st_ino, seen.st_mtime_ns):
                    continue      # 锁已被换过 = 正常交接，不是残留
            log(f"taking over stale lock (pid={other or '?'} dead)")
            try:
                LOCK.unlink()
            except FileNotFoundError:
                pass
            except Exception as e:
                log(f"cannot remove stale lock {LOCK}: {e}")
                return False
            continue
        except Exception as e:
            log(f"cannot create lock {LOCK}: {e}")
            return False
        payload = (f"pid={me}|since={datetime.now():%Y-%m-%d %H:%M:%S}|"
                   f"cmd={' '.join(sys.argv[1:]) or label}")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
        _LOCK_OWNED["pid"] = me
        _LOCK_OWNED["since"] = payload.split("|")[1].split("=", 1)[1]
        atexit.register(_release_lock)
        log(f"singleton lock acquired: {LOCK} ({payload})")
        return True
    log("could not acquire singleton lock after retries — this instance exits")
    return False


_LOCK_OWNED: dict = {"pid": None, "since": None}


def _lock_holder() -> int:
    """只读查询：当前锁的持有者 PID（0=无人持有）。--status 用，不影响锁。"""
    cur = _read_lock()
    pid = cur.get("_pid", 0)
    return pid if pid and _pid_alive(pid) else 0


def _due_key(t: dict, now: datetime):
    """到点返回唯一的触发 key（同一分钟只跑一次），否则 None。"""
    sc = t.get("schedule") or {}
    kind = str(sc.get("kind") or "daily").lower()
    stamp = now.strftime("%Y-%m-%d %H:%M")
    if kind == "daily":
        h, m = _parse_hm(sc.get("time"), "18:30")
        if now.hour == h and now.minute == m:
            return f"{t['name']}@{stamp}"
        return None
    if kind == "hourly":
        every = max(1, int(sc.get("every_hours") or 4))
        sh, sm = _parse_hm(sc.get("start"), "02:00")
        if now.minute == sm and (now.hour - sh) % every == 0:
            return f"{t['name']}@{stamp}"
        return None
    if kind == "minute":
        every = max(1, int(sc.get("every_minutes") or 30))
        sh, sm = _parse_hm(sc.get("start"), "00:00")
        try:
            dh, dm = [int(x) for x in str(sc.get("duration") or "24:00").split(":")]
        except Exception:
            dh, dm = 24, 0
        start_min = sh * 60 + sm
        end_min = start_min + dh * 60 + dm
        cur = now.hour * 60 + now.minute
        if start_min <= cur < end_min and (cur - start_min) % every == 0:
            return f"{t['name']}@{stamp}"
        return None
    return None


def _task_registered(name: str) -> bool:
    # 若同名计划任务已注册（管理员装好了），守护自动跳过，避免重复跑。
    try:
        r = subprocess.run(["schtasks", "/Query", "/TN", name],
                           capture_output=True, text=True, encoding="gbk",
                           errors="replace", timeout=20)
        return r.returncode == 0
    except Exception:
        return False


def _run(t: dict) -> None:
    script = script_path(t)
    if not script.exists():
        log(f"skip {t['name']}: script missing {script}")
        return
    env = dict(os.environ)
    env["LWQUANT_CACHE_DIR"] = str(BASE / "data")
    env["DSQ_TASK"] = t["name"]
    # ★2026-10-03：开启原始响应归档（⑦）。目前**只有** `fetch_index_valuation`
    #   在采集边界挂了 capture 通道（单次约 32 KB JSON，一年约 12 MB），
    #   所以开启它的成本可忽略；而它保护的正是「上游只给当日快照、漏一天即
    #   永久缺口」的那类数据（该表已因此永久缺了 8.5 个月）。
    #   其它 fetcher 尚未接 capture ⇒ 开这个变量**不会**让全库突然开始吃磁盘。
    #   要关闭：把这行删掉，或设 DSQ_RAW_ARCHIVE=0（已显式给出值时本行不覆盖）。
    env.setdefault("DSQ_RAW_ARCHIVE", "1")
    # ★2026-11-18 R364：统一走 `data/task_launch.py`（隐藏/可见由 console_plan 决定）。
    #   原实现从**无控制台的 watcher** 里直接起 `python.exe script` 且 capture_output=True
    #   ⇒ 子进程被分配一个可见控制台、却没有任何输出 ⇒ 屏幕上多一个**空白窗口**。
    #   走 task_launch：隐藏类用 pythonw（无窗口）、可见类带新控制台且 task_run 有横幅/流式输出。
    launcher = BASE / "data" / "task_launch.py"
    runner = BASE / "data" / "task_run.py"
    if launcher.is_file():
        cmd = [sys.executable, str(launcher), "--task", t["name"], "--source", "watcher"]
    elif runner.is_file():
        cmd = [sys.executable, str(runner), "--task", t["name"],
               "--script", str(script), "--source", "watcher", "--"] + [str(a) for a in (t.get("args") or [])]
    else:                                    # 两条包装器都缺失 ⇒ 退回直起（任务照跑）
        cmd = [sys.executable, str(script)] + [str(a) for a in (t.get("args") or [])]
    log(f"RUN  {t['name']}  ({' '.join(cmd)})")
    try:
        r = subprocess.run(cmd, cwd=str(BASE), env=env, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=6 * 3600)
        tail = (r.stdout or "")[-300:].replace("\n", " | ")
        log(f"DONE {t['name']} rc={r.returncode} {tail}")
    except Exception as e:
        log(f"FAIL {t['name']}: {e}")


def _ensure_keep_awake(force: bool = False) -> None:
    """看护 `tools/keep_awake.py`：不在（或卡死）就隐藏窗口拉起，保证 DSHQuant 在跑时机器不睡。

    ★为什么挂在 watcher 上：watcher 本身由 HKCU\\Run 登录自启、且已被 `LWQuant-DeckGuard`
      兜底拉起 ⇒ 这是**已有**的常驻锚点，不必新增启动器/计划任务（少一个会漂移的绝对路径）。
    ★节流：主循环 30 s 一轮，但这里 120 s 才看护一次；异常只写一行日志，绝不抛出。
    ★日志去重（2026-11-17 实测 6 min 写 4 行、状态一直 `held`）：结论变了立刻写；
      同结论最多每 30 min 复述一次 —— 只看「有没有掉」的人不必读 2,880 行/天的同一句话。
    """
    global _KA_LAST, _KA_LAST_TXT, _KA_LAST_LOG
    if _ka_supervise is None:
        return
    now = time.time()
    if not force and now - _KA_LAST < KA_EVERY:
        return
    _KA_LAST = now
    try:
        txt = _ka_supervise()
    except Exception as e:                              # pragma: no cover - 防御
        txt = f"keep_awake: 看护异常 {type(e).__name__}: {e}"
    # 结论里带秒级心跳时间戳 ⇒ 归一化后再比（否则每次都"变了"）
    key = re.sub(r"（\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}）", "（<ts>）", str(txt))
    if force or key != _KA_LAST_TXT or now - _KA_LAST_LOG >= KA_REPEAT:
        _KA_LAST_TXT, _KA_LAST_LOG = key, now
        log(txt)


def main() -> int:
    ap = argparse.ArgumentParser(description="免管理员数据链守护")
    ap.add_argument("--once", action="store_true", help="只跑一轮到期判断（调试）")
    ap.add_argument("--status", action="store_true", help="查看状态")
    ap.add_argument("--force", action="store_true",
                    help="忽略已有实例，强制抢占单例锁（排障用）")
    args = ap.parse_args()
    ts = tasks()

    if args.status:
        pid = _lock_holder()
        state = f"running (pid={pid})" if pid else "not running"
        log(f"watcher：{state}；{len(ts)} 个任务；日志 {LOG}")
        return 0

    if not _acquire_singleton(force=args.force):
        return 0

    try:
        log(f"pipeline watcher 启动：{len(ts)} 个任务（清单 config/tasks.yaml(.example)）")
        if _ka_supervise is not None:
            _ensure_keep_awake(force=True)
        miss = missing_scripts()
        if miss:
            log(f"脚本缺失，自动跳过：{miss}")
        while True:
            _ensure_keep_awake()
            now = datetime.now()
            for t in ts:
                if not script_path(t).exists():
                    continue
                key = _due_key(t, now)
                if key and key not in _STATE:
                    _STATE.add(key)
                    if _task_registered(t["name"]):
                        log(f"skip {t['name']}: \u5df2\u6ce8\u518c\u8ba1\u5212\u4efb\u52a1\uff0c\u907f\u514d\u91cd\u590d")
                    else:
                        _run(t)
            # 清理非今日的历史 key，避免内存增长
            today = now.strftime("%Y-%m-%d")
            for k in list(_STATE):
                if today not in k:
                    _STATE.discard(k)
            if args.once:
                return 0
            time.sleep(30)
    finally:
        _release_lock()


if __name__ == "__main__":
    raise SystemExit(main())
