# -*- coding: utf-8 -*-
"""data/manual_update.py — 手动全域更新执行器（2026-08-10 用户需求）

★背景：系统不 24 小时在线（会关机），自动程序（dev_auto 每 4h / daily_pipeline 18:30）失效后
  数据会缺 → 给用户"手动全域更新"能力（实时面板一键触发完整管道）。

★安全设计（不误伤自动程序）：
  1. 双重忙检查：① 最近手动更新状态 running 且 pid 存活 → 拒绝重复触发
                  ② psutil 扫描进程命令行含 dev_auto.py / daily_pipeline.py → 拒绝（自动程序运行中）
  2. 状态文件时间戳命名（写保护免疫，每次唯一）：
     logs/manual_update_{ts}.json       = running（worker 写）
     logs/manual_update_{ts}_done.json  = done/failed（worker 完成时写）
  3. 日志 logs/manual_update_{ts}.log   = 管道实时输出（每次唯一）

用法（Deck 路由调用）：
  POST /api/manual_update → start() → {"ok": true/false, ...}
  GET  /api/update_status → status() → {busy, reason, last, log_tail, ...}
"""
import glob
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
LOGS = BASE / "logs"
# ★2026-09-13：子步骤解释器必须优先仓库自带 Python（系统 Python 常无 numpy/pandas
#   → 子步骤全崩、产物全空；见 data/py_runtime.py 记载的 2026-09-12 事故）。
try:
    from data.py_runtime import repo_python as _repo_python
    PY = _repo_python()
except Exception:
    PY = sys.executable
try:                                     # 仓库自带 Python 优先（系统 Python 无 numpy/pandas 时子步骤会全崩产出全空）
    sys.path.insert(0, str(BASE))
    from data.py_runtime import repo_python
    PY = repo_python()
except Exception:
    pass


# 自动程序标识（命中即拒绝手动更新）
AUTO_SCRIPTS = ("dev_auto.py", "daily_pipeline.py")


def lock_dirs():
    """触发锁的可写目录候选（按序探测）。

    ★2026-10-01 修复「无法更新」：原来只在 BASE/logs 下建锁，一旦该目录不可写
      （受限环境 / 沙箱 / 权限被改），start() 直接抛 "触发锁创建失败: Permission denied"，
      用户看到的就是"点了更新没反应"。现在改为多候选探测 + 明确可执行的提示。
    顺序：仓库 logs → data/cache → output → 同级「数据源软件/state」→ 系统临时目录。
    """
    cands = [LOGS, BASE / "data" / "cache", BASE / "output",
             BASE.parent / "数据源软件" / "state"]
    try:
        import tempfile
        cands.append(Path(tempfile.gettempdir()) / "dshquant_locks")
    except Exception:
        pass
    return cands


def trigger_locks() -> list:
    """**全部候选目录**里的触发锁，按 mtime 升序。

    ★2026-10-04 A4 修复（审计 dshquant_downloaders.md §2 HIGH-6）：
      旧 `check_busy()` 只 `glob(LOGS / "mu_trigger_*.lock")`，而 `_make_lock()`（写锁）
      有 logs → data/cache → output → 数据源软件/state → 系统 temp 五个候选目录（见 `lock_dirs()`）。
      一旦 `logs/` 不可写（正是 `lock_dirs()` docstring 描述的受限环境），锁会落到别处、
      `check_busy()` **完全看不见** ⇒ 300 秒「刚触发」防抖形同虚设：用户连点两次
      （时间戳不同 ⇒ `O_EXCL` 不拦）就能起两条 `manual_update_worker`，
      两条完整管道**并发写同一批 bars.db / moneyflow.db / tick.db / parquet 产物**。
      （`daily_pipeline` 自己有 2 小时互斥锁，但这层保护恰好被绕过。）
    这里作为**单一真源**：读锁（check_busy）与写锁（_make_lock）都基于 `lock_dirs()`，
    以后再加候选目录不会再出现"写得进去、读不出来"。
    """
    out = []
    for d in lock_dirs():
        try:
            out += glob.glob(str(Path(d) / "mu_trigger_*.lock"))
        except Exception:                                    # noqa: BLE001
            continue
    return sorted(out, key=os.path.getmtime)


def _make_lock(ts: str):
    """在第一个可写候选目录里原子创建一个触发锁。

    → (lock_path, err)：
       lock_path 非空 = 成功；err 为 (最后错误, 试过的目录列表)
    """
    last_err = ""
    tried = []
    for d in lock_dirs():
        tried.append(str(d))
        try:
            d.mkdir(parents=True, exist_ok=True)
            lock = d / f"mu_trigger_{ts}.lock"
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, json.dumps({"ts": ts, "pid": os.getpid(), "dir": str(d)}).encode())
            os.close(fd)
            return lock, ("", tried)
        except FileExistsError:
            return None, (f"EXISTS:{d}", tried)
        except Exception as e:                                   # noqa: BLE001
            last_err = f"{type(e).__name__}: {str(e)[:80]}"
            continue
    return None, (last_err, tried)


def lock_dirs_writable() -> dict:
    """诊断用：逐个候选目录探一次可写性（页面/CLI 可据此给出可执行的修复建议）。"""
    out = {}
    for d in lock_dirs():
        probe = d / ".write_probe"
        try:
            d.mkdir(parents=True, exist_ok=True)
            probe.write_text("x", encoding="utf-8")
            probe.unlink()
            out[str(d)] = True
        except Exception as e:                                   # noqa: BLE001
            out[str(d)] = f"{type(e).__name__}: {str(e)[:60]}"
    return out


def _pid_alive(pid: int) -> bool:
    if not pid:
        return False
    try:
        import psutil
        return psutil.pid_exists(int(pid))
    except Exception:
        return False


def _auto_running() -> bool:
    """自动程序（dev_auto / daily_pipeline）是否在运行（psutil 命令行扫描）

    ★2026-08-10 误伤防护：① 排除自身 pid ② 排除 python -c 调试进程
      （-c 命令行的字符串里可能包含关键词，不是真实管道）——只认脚本文件方式运行的管道
    """
    try:
        import psutil
        me = os.getpid()
        for p in psutil.process_iter(["name", "cmdline"]):
            try:
                if p.pid == me:
                    continue
                name = (p.info.get("name") or "").lower()
                if "python" not in name:
                    continue
                parts = p.info.get("cmdline") or []
                if any(part.strip() == "-c" for part in parts):
                    continue  # 调试/内联脚本，非管道
                cmd = " ".join(parts)
                if any(s in cmd for s in AUTO_SCRIPTS):
                    return True
            except Exception:
                continue
    except Exception:
        pass
    return False


def _latest_state() -> dict:
    """最新状态文件（running 与 done 按 mtime 取最新——
    ★#349 修复：原只 glob *_done.json，旧 done（如 17:28）会盖掉新 running（18:19）
    → worker 运行中 update_status 误判空闲 → 重复触发风险）"""
    files = sorted(glob.glob(str(LOGS / "manual_update_2*.json")), key=os.path.getmtime)
    if files:
        try:
            return json.loads(Path(files[-1]).read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def check_busy():
    """→ (busy: bool, reason: str, detail: dict)"""
    # 0) 最近触发锁（5 分钟内存在 → 有任务刚启动或 worker 初始化中）
    #   ★A4：必须走 trigger_locks()（覆盖 lock_dirs() 的全部候选目录），不能只 glob LOGS —— 否则
    #     logs/ 不可写时写出去的锁读不回来，防抖失效（见 trigger_locks() docstring）。
    trig = trigger_locks()
    if trig:
        age = time.time() - Path(trig[-1]).stat().st_mtime
        if age < 300:
            return True, "手动更新刚触发（初始化中）", {}
    # 1) 手动更新运行中（状态 running + pid 存活）
    st = _latest_state()
    if st.get("status") == "running" and _pid_alive(st.get("pid")):
        return True, f"手动更新运行中（{st.get('started_at', '')} 启动）", st
    # 2) 自动程序在跑
    if _auto_running():
        return True, "自动程序运行中（dev_auto / daily_pipeline），手动更新已自动禁用", {}
    return False, "", {}


def start() -> dict:
    """触发手动全域更新（busy 则拒绝；★O_EXCL 原子触发锁防并发双击/双实例）"""
    busy, reason, _ = check_busy()
    if busy:
        return {"ok": False, "reason": reason}
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    # ★2026-10-01 修复：触发锁改为多候选目录（logs 不可写时自动退到可写目录），
    #   并把"锁建不出来"与"环境整体不可写"分开报——后者给出可执行的处置建议。
    lock, (err, tried) = _make_lock(ts)
    if lock is None:
        if err.startswith("EXISTS:"):
            return {"ok": False, "reason": "触发冲突：另一触发锁已存在（防并发双实例）"}
        writable = lock_dirs_writable()
        ok_dirs = [d for d, v in writable.items() if v is True]
        if not ok_dirs:
            return {"ok": False,
                    "reason": ("触发锁创建失败：所有候选目录都不可写 —— 这是**运行环境/文件权限**问题，"
                               "不是系统故障。更新管道要写仓库内的 logs/ 与 data/，在受限环境里必然失败；"
                               "请用正常方式启动 DSHQuant（双击 启动.cmd）后重试。"
                               f"（最后错误 {err}；尝试过：{'、'.join(tried)}）"),
                    "lock_dirs": writable}
        return {"ok": False, "reason": f"触发锁创建失败: {err}（试过 {len(tried)} 个目录）",
                "lock_dirs": writable}
    try:
        p = subprocess.Popen(
            [PY, "-X", "utf8", str(BASE / "data" / "manual_update_worker.py"), ts],
            cwd=str(BASE),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return {"ok": True, "ts": ts, "pid": p.pid, "lock": str(lock),
                "note": "手动全域更新已启动（后台完整管道：7z→parquet→日线→巡检→竞价信号→扫描→Pitch）"}
    except Exception as e:
        return {"ok": False, "reason": f"启动失败: {str(e)[:80]}"}


def status() -> dict:
    """状态聚合（供 /api/update_status）"""
    busy, reason, detail = check_busy()
    # 最近完成结果
    done_files = sorted(glob.glob(str(LOGS / "manual_update_*_done.json")))
    last = {}
    if done_files:
        try:
            last = json.loads(Path(done_files[-1]).read_text(encoding="utf-8"))
        except Exception:
            pass
    # 最近日志尾部（running 任务的日志或最新日志）
    log_tail = []
    logs = sorted(glob.glob(str(LOGS / "manual_update_2*.log")), key=os.path.getmtime)
    if logs:
        try:
            log_tail = Path(logs[-1]).read_text(encoding="utf-8", errors="replace").splitlines()[-20:]
        except Exception:
            pass
    # ★2026-10-01 环境可写性自述（用户报「点了更新没反应」）：
    #   管道要写仓库 logs/ 与 data/；受限环境（沙箱/权限）里它必然失败，但现象只是"没反应"。
    #   这里把可写性探测结果直接下发，页面可据此给出可执行的处置建议。
    env = {}
    hint = ""
    try:
        env = lock_dirs_writable()
        ok_dirs = [d for d, v in env.items() if v is True]
        repo_dirs = [str(LOGS), str(BASE / "data" / "cache")]
        if not any(env.get(d) is True for d in repo_dirs):
            hint = ("运行环境无法写入仓库 logs/ 与 data/ —— 更新管道在此环境下必然失败（表现为"
                    "「点了没反应」）。这是**文件权限/沙箱**限制，不是系统故障；请用正常方式启动 "
                    "DSHQuant（双击 启动.cmd）后重试。")
    except Exception as e:                                        # noqa: BLE001
        hint = f"可写性探测失败：{type(e).__name__}: {str(e)[:80]}"
    return {
        "busy": busy,
        "reason": reason,
        "running_since": detail.get("started_at") if detail and detail.get("status") == "running" else None,
        "last": last,
        "log_tail": log_tail,
        "env_writable": env,
        "env_hint": hint,
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


if __name__ == "__main__":
    import json as _j
    print(_j.dumps(status(), ensure_ascii=False, indent=1)[:600])
