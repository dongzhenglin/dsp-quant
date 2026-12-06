# -*- coding: utf-8 -*-
"""data/task_runs.py — 定时任务**运行台账**（唯一读写入口）

为什么有这一层（2026-10-09 实测结论，不是推测）
----------------------------------------------
1. Windows 任务计划的「历史记录」在本机**不可用**：
   `Get-WinEvent -LogName Microsoft-Windows-TaskScheduler/Operational` 报「找不到任何与指定
   选择条件匹配的事件」，`wevtutil gl` 显示 `enabled: false`（需管理员启用）
   ⇒ 拿不到系统级逐次运行历史。
2. 免管理员守护 `scripts/pipeline_watcher.py` 对**已注册**计划任务只写一行
   `skip <name>: 已注册计划任务，避免重复`（实测 2,257 行里 skip 2,022 行）
   ⇒ watcher 日志同样不能当台账。
⇒ **执行者必须自己落账**（唯一可靠位置是进程退出点），本模块就是那份账的读写入口。

文件格式
--------
`logs/task_runs.jsonl`（路径/轮转/上限来自 `config/task_console.yaml::ledger`），每行一个 JSON：
    {"ts": "2026-10-09 20:31:02", "name": "LWQuant-LakeMatrix", "phase": "start",
     "source": "scheduled|watcher|manual", "pid": 1234}
    {"ts": "2026-10-09 20:31:33", "name": "...", "phase": "end", "rc": 0, "dur_s": 31.2,
     "source": "scheduled", "tail": "…最后 300 字…"}

硬纪律
------
1. **永不抛**：`record()` 是 best-effort —— 台账故障绝不能影响任务本身（执行者只打一行 stderr）。
2. **只读尾部**：`records()` 只回看 `tail_bytes`（512KB），容忍坏行/半行（进程被杀时可能留下半行）。
3. **单飞锁是跨进程真话**：`is_running()` 以 `logs/task_runs/<name>.lock` 里的 **pid 存活**为准，
   不是"有锁文件就算在跑"（被杀进程会留下僵尸锁，必须能自愈）。

环境变量（排障 / 守卫测试用；生产不设）
------------------------------------
    DSQ_TASK_LEDGER         覆盖台账文件路径
    DSQ_TASK_RUNDIR         覆盖锁目录
    DSQ_TASK_CONSOLE_CONFIG 覆盖配置文件路径
"""
import json
import os
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent

DEFAULT_CONFIG = {
    "version": 1,
    "api": {"path": "/api/live/task_console", "trigger_path": "/api/task_trigger"},
    "ledger": {"file": "logs/task_runs.jsonl", "rotate_bytes": 8388608,
               "tail_bytes": 524288, "max_today_runs": 500},
    "progress": {"metric": "passed_slots", "fresh_run_sec": 7200, "grace_sec": 900,
                 "missed_no_run_text": "本日到点没跑（{n} 个时点）",
                 "missed_failed_text": "本日跑过但没成功（{n} 个时点）",
                 "missed_interrupted_text": "本日 {n} 个时点被系统中断（机器睡眠/关机），不是任务失败"},
    # ★2026-10-13 R344：外部中断类 rc（机器睡眠/关机/注销、计划任务被停止 ⇒ 系统收回进程）。
    #   缺这份默认值时 is_interrupt() 恒为 False ⇒ 页面退回 R344 之前的行为（不会崩）。
    # ★2026-10-14 R345：degraded（rc=0 但输出里明说"有东西没做成"）与 log_scan（回落时去运行日志里
    #   找真正的错误行）同样给缺省值 —— 配置缺失时页面退回 R345 之前的行为，但仍能读日志。
    "last_result": {
        "interrupt": {"codes": [1073807364, 267014, -1073741510]},
        "degraded": {"enabled": True, "fail_marker": "[FAIL]", "min_fail": 1,
                     "label": "成功（部分失败）",
                     "reason": "进程退出码为 0，但输出里有 {n} 处失败（最后一条：{sample}）",
                     "sample_max": 100},
        "log_scan": {"enabled": True, "max_bytes": 65536, "lines": 400,
                     "markers": ["Traceback", "Error", "Exception", "[FAIL]", "[失败]",
                                 "[ERROR]", "error:", "失败"],
                     "hint": "（明细见 {log}）"},
    },
    # ★2026-10-14 R345：网络类瞬时失败重试（消费方 = data/task_run.py::_retry_decision）
    "retry": {"enabled": True, "max": 1, "delay_sec": 20,
              "markers": ["URLError", "WinError 10054", "WinError 10053",
                          "ConnectionResetError", "RemoteDisconnected", "ConnectionError",
                          "TimeoutError", "timed out", "远程主机强迫关闭"]},
    # ★2026-10-23 R360：任务控制台（窗口显隐 + 实时进度）——消费方 = data/task_run.py
    #   （写进度/定显隐）与 deck/live_api.py（读进度）。
    #   为什么要有这段：计划任务用 InteractiveToken 拉起 .cmd ⇒ 每个任务都在桌面弹一个 cmd 窗口；
    #   旧实现把子进程输出全截在内存里、退出才吐 ⇒ 窗口整个运行期间**空白**（业主报障
    #   「只显示任务框，不显示对应的内容」）。现在逐行流式上屏，并让高频巡检默认隐藏窗口。
    "console": {
        "mode": "auto", "auto_hide_kinds": ["minute"],
        "show_tasks": [], "hide_tasks": [],
        "title_prefix": "LWQuant",
        # ★`live_dir` 刻意**不放进兜底**：进度目录默认"跟台账走"（见 data/task_run.py::live_dir）——
        #   台账被换到临时目录（守卫/探针）时进度也落临时目录，不会往生产 logs/task_live 塞探针垃圾；
        #   生产配置（config/task_console.yaml）里显式写了 logs/task_live，所以生产路径不变。
        "live_sec": 3, "heartbeat_sec": 10, "banner": True,
        "step_start_markers": ["▶"], "step_done_markers": ["✓", "✗", "⊘"],
        "live_run_text": "运行中 {elapsed} · 第 {n} 步：{step}",
        "live_nostep_text": "运行中 {elapsed} · 最近：{last}",
    },
    "manual": {"enabled": True, "allowlist": [], "timeout_sec": 21600},
    "display": {"title": "任务", "subtitle": "定时任务 · 定时启动时间 · 本日完成进度 · 手动触发",
                "refresh_sec": 30, "columns": ["name", "schedule", "progress", "last", "actions"],
                "labels": {"name": "任务名称", "schedule": "定时启动时间", "progress": "本日完成进度",
                           "last": "最近一次", "actions": "手动触发"},
                "empty_text": "暂无任务", "notes": []},
    "result_labels": {"0": "成功", "267009": "正在运行", "267011": "尚未运行",
                      "1073807364": "任务被终止", "-1073741510": "进程被终止",
                      # ★R658：原「权限被拒」是**错标**。受控实验（建探针任务，1 秒内连发两次
                      #   `schtasks /run`）实测：第二次被拒时 `Last Result=-2147020576`、`Status=Running`
                      #   ⇒ 该码的语义是「**这次启动请求被拒**（上一实例仍在跑 / 重复触发）」，
                      #   不是「权限不足」，也不代表任务本身失败（任务可能正在正常跑）。
                      "-2147020576": "启动请求被拒（实例已在运行/重复触发）",
                      "4": "取数全部失败"},
}

_CFG = {"ts": 0.0, "data": None}
_CFG_TTL = 10.0

# 由 task_run.py 在开始/结束时写入的 phase
PHASE_START = "start"
PHASE_END = "end"


# ── 配置 ────────────────────────────────────────────────────────────────────
def _deep_merge(dst: dict, src: dict) -> dict:
    """src 覆盖 dst（递归）；两侧都是 dict 时合并，否则取 src。"""
    out = dict(dst)
    for k, v in (src or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def config_path() -> Path:
    env = os.environ.get("DSQ_TASK_CONSOLE_CONFIG")
    return Path(env) if env else (BASE / "config" / "task_console.yaml")


def config(reload: bool = False) -> dict:
    """读 config/task_console.yaml（10s 缓存）；缺失/损坏 ⇒ 用 DEFAULT_CONFIG（不崩）。"""
    now = time.time()
    if not reload and _CFG["data"] is not None and (now - _CFG["ts"]) < _CFG_TTL:
        return _CFG["data"]
    cfg = DEFAULT_CONFIG
    p = config_path()
    if p.exists():
        try:
            import yaml
            raw = yaml.safe_load(p.read_text(encoding="utf-8-sig")) or {}
            if isinstance(raw, dict):
                cfg = _deep_merge(DEFAULT_CONFIG, raw)
        except Exception:
            cfg = DEFAULT_CONFIG
    _CFG.update({"ts": now, "data": cfg})
    return cfg


def _int_of(cfg: dict, section: str, key: str, default: int) -> int:
    try:
        return int((cfg.get(section) or {}).get(key, default))
    except (TypeError, ValueError):
        return int(default)


# ── 路径 ────────────────────────────────────────────────────────────────────
def ledger_path() -> Path:
    env = os.environ.get("DSQ_TASK_LEDGER")
    rel = env or str((config().get("ledger") or {}).get("file") or "logs/task_runs.jsonl")
    p = Path(rel)
    return p if p.is_absolute() else (BASE / rel)


def run_dir() -> Path:
    env = os.environ.get("DSQ_TASK_RUNDIR")
    return Path(env) if env else (ledger_path().parent / "task_runs")


# ── 时间 ────────────────────────────────────────────────────────────────────
def now_str(now: datetime = None) -> str:
    return (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")


def today_key(now: datetime = None) -> str:
    return (now or datetime.now()).strftime("%Y-%m-%d")


# ── 写 ──────────────────────────────────────────────────────────────────────
def _rotate(p: Path, limit: int) -> None:
    """超过 limit 就把现文件挪成 <name>.1<ext>（只留一代）。"""
    try:
        if limit <= 0 or not p.exists() or p.stat().st_size <= limit:
            return
        bak = p.with_suffix(".1" + p.suffix)
        if bak.exists():
            bak.unlink()
        os.replace(str(p), str(bak))
    except Exception:
        pass


def record(ev: dict) -> bool:
    """追加一条事件。**永不抛**（返回是否落盘成功）。"""
    try:
        cfg = config()
        lim = _int_of(cfg, "ledger", "rotate_bytes", 8388608)
        cap = _int_of(cfg, "ledger", "max_today_runs", 500)
        p = ledger_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        e = dict(ev or {})
        e.setdefault("ts", now_str())
        name = str(e.get("name") or "")
        if not name:
            return False
        if cap > 0:
            same = [r for r in records(limit=cap + 1) if r.get("name") == name
                    and str(r.get("ts", ""))[:10] == str(e.get("ts", ""))[:10]]
            if len(same) >= cap:
                return False
        _rotate(p, lim)
        with open(p, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(e, ensure_ascii=False) + "\n")
        return True
    except Exception:
        return False


# ── 读 ──────────────────────────────────────────────────────────────────────
def records(limit: int = None) -> list:
    """读台账（只回看尾部 tail_bytes；坏行/半行直接跳过）。返回按时间升序。"""
    out = []
    try:
        cfg = config()
        tail = _int_of(cfg, "ledger", "tail_bytes", 524288)
        p = ledger_path()
        if not p.exists():
            return []
        size = p.stat().st_size
        with open(p, "rb") as fh:
            if size > tail:
                fh.seek(size - tail)
                fh.readline()          # 丢掉可能被截断的半行
            raw = fh.read().decode("utf-8", "replace")
        for line in raw.splitlines():
            line = line.strip()
            if not line or not line.startswith("{"):
                continue
            try:
                ev = json.loads(line)
            except Exception:
                continue
            if isinstance(ev, dict) and ev.get("name"):
                out.append(ev)
    except Exception:
        return out
    if limit and limit > 0:
        out = out[-int(limit):]
    return out


def last_ends(limit: int = None) -> dict:
    """★2026-10-10：**跨日**的「最近一次」——每个任务在台账尾部里最后一条 `phase=end`。

    为什么需要它（同一天实测到的界面缺陷，不是推测）
    ------------------------------------------------
    `summary()` 只聚**今日**（它的第一职责是"本日完成进度"）。跨过零点后当日台账为空 ⇒
    「最近一次」列只能回落操作系统口径（`schtasks /V` 的 `Last Run Time`），而本机大量任务是
    由 watcher / 手动启动器跑的，计划任务侧一直是 `1999/11/30 0:00:00` + `267011`
    （= SCHED_S_TASK_HAS_NOT_RUN，「从未运行」）⇒ 页面对**昨晚刚跑成功**的任务写"尚未运行"。
    ⇒ 这里给一个**不受日期限制**的答案（仍只读 `tail_bytes` 尾部；坏行容忍）。

    返回：`{name: {"ts","rc","source","dur_s","tail","log"}}`（同 `summary()["last"]` 的形状；
    `log` 是本次运行的输出日志相对路径，★2026-10-14 R345 起由 data/task_run.py 落盘后回填）。
    """
    out = {}
    for ev in records(limit=limit):
        if str(ev.get("phase") or "") != PHASE_END:
            continue
        name = str(ev.get("name") or "")
        if not name:
            continue
        try:
            rc = int(ev.get("rc"))
        except (TypeError, ValueError):
            rc = None
        out[name] = {"ts": str(ev.get("ts") or ""), "rc": rc, "source": ev.get("source"),
                     "dur_s": ev.get("dur_s"), "tail": ev.get("tail") or "",
                     "log": ev.get("log") or ""}
    return out


def today_records(now: datetime = None) -> list:
    d = today_key(now)
    return [r for r in records() if str(r.get("ts", ""))[:10] == d]


# ── 单飞锁（跨进程）─────────────────────────────────────────────────────────
def _pid_alive(pid: int) -> bool:
    """"进程还活着吗" —— ★打不开句柄时按**存活**处理（与 pipeline_watcher 同一判据，避免权限误判）。"""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.windll.kernel32
            h = k32.OpenProcess(0x1000, False, pid)      # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return k32.GetLastError() == 5           # 5 = ACCESS_DENIED ⇒ 视为存活
            code = wintypes.DWORD()
            ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
            k32.CloseHandle(h)
            return bool(ok) and int(code.value) == 259   # STILL_ACTIVE
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def lock_path(name: str) -> Path:
    safe = "".join(c if (c.isalnum() or c in "-_.") else "_" for c in str(name))
    return run_dir() / (safe + ".lock")


def read_lock(name: str):
    """读锁文件；不存在/损坏 ⇒ None（损坏的锁会被删掉）。"""
    p = lock_path(name)
    try:
        if not p.exists():
            return None
        d = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(d, dict) and d.get("pid"):
            return d
        p.unlink()
    except Exception:
        return None
    return None


def is_running(name: str) -> bool:
    """该任务是否真在跑（pid 存活）。僵尸锁（进程已被杀）就地清理并返回 False。"""
    d = read_lock(name)
    if not d:
        return False
    if _pid_alive(d.get("pid")):
        return True
    try:
        lock_path(name).unlink()
    except Exception:
        pass
    return False


def mark_start(name: str, source: str = "scheduled", cmd: str = "", pid: int = None) -> None:
    """开跑：写锁（含 pid，供单飞判定）+ 记一条 start。**永不抛**。"""
    try:
        p = lock_path(name)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"name": name, "pid": int(pid or os.getpid()),
                                 "source": source, "cmd": str(cmd)[:400],
                                 "since": now_str()}, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass
    record({"name": name, "phase": PHASE_START, "source": source,
            "pid": int(pid or os.getpid())})


def mark_end(name: str, rc, dur_s=None, source: str = "scheduled", tail: str = "",
             log: str = "", skipped: bool = False) -> None:
    """收尾：记一条 end + 删锁。**永不抛**。

    `log` = 本次运行的输出日志（相对仓根的 POSIX 路径，★2026-10-14 R345）：计划任务/watcher 由
    `data/task_run.py` 落盘后回填，页面手动触发由调用方通过环境变量 `DSQ_TASK_LOG` 传入。
    接口据此在"原因只能回落"时去日志文件里找真正的错误行（配置 `last_result.log_scan`）。

    `skipped`（★R797）= 本次属**设计内跳过**（非交易日 / 非交易时段 / 上游未就绪），不是失败。
    退出码仍为 0（`done` 口径不变），页面据 `skipped` 显示「跳过」而不是「成功」。
    """
    try:
        ev = {"name": name, "phase": PHASE_END, "rc": int(rc), "source": source}
        if dur_s is not None:
            ev["dur_s"] = round(float(dur_s), 1)
        if tail:
            ev["tail"] = str(tail)[:300]
        if log:
            ev["log"] = str(log)[:300]
        if skipped:
            ev["skipped"] = True
        record(ev)
    except Exception:
        pass
    clear_lock(name)


def clear_lock(name: str) -> None:
    try:
        p = lock_path(name)
        if p.exists():
            p.unlink()
    except Exception:
        pass


# ── 外部中断（rc 语义层；★2026-10-13 R344）─────────────────────────────────
def interrupt_codes() -> set:
    """「被系统外部收回」类结果码（配置 `last_result.interrupt.codes`）。

    实测背景（2026-10-13 18:22）：机器进入睡眠，系统以 `0x40010004`(DBG_TERMINATE_PROCESS,
    = 1073807364) 收回三个正在跑的进程 ⇒ 台账只剩"失败"外观，而任务自身一步都没做错。
    本函数只回答"这个 rc 属不属于外部中断"；**文案**一律由调用方从配置取（页面零硬编码）。
    配置缺失/坏值 ⇒ 空集合（调用方退回旧行为，不抛）。
    """
    out = set()
    try:
        raw = ((config().get("last_result") or {}).get("interrupt") or {}).get("codes") or []
        for x in raw:
            try:
                out.add(int(x))
            except (TypeError, ValueError):
                continue
    except Exception:
        return set()
    return out


def is_interrupt(rc) -> bool:
    """该结果码是否属「外部中断」（机器睡眠/关机/注销、计划任务被停止 ⇒ 系统收回进程）。"""
    try:
        return int(rc) in interrupt_codes()
    except (TypeError, ValueError):
        return False


# ── 聚合（供接口/页面）──────────────────────────────────────────────────────
def summary(now: datetime = None) -> dict:
    """今日逐任务聚合：{name: {done, failed, failed_ext, running, last:{ts,rc,source,dur_s,tail}}}。

    done = 今日 phase=end 且 rc==0 的条数；failed = rc!=0 的条数；
    failed_ext = 其中属**外部中断**（机器睡眠/关机…）的条数（★R344：页面据此把"跑过但没成功"
    改说成"被系统中断"）；
    running 以**锁**为准（台账里的 start 没有配对的 end 也可能是被杀进程）。
    """
    out = {}
    icodes = interrupt_codes()
    for ev in today_records(now):
        name = str(ev.get("name") or "")
        if not name:
            continue
        s = out.setdefault(name, {"done": 0, "failed": 0, "failed_ext": 0, "skipped": 0,
                                  "running": False, "last": None, "first_ts": None, "last_ts": None})
        phase = str(ev.get("phase") or "")
        ts = str(ev.get("ts") or "")
        if phase == PHASE_START:
            s["running"] = True
        elif phase == PHASE_END:
            s["running"] = False
            try:
                rc = int(ev.get("rc"))
            except (TypeError, ValueError):
                rc = None
            if rc == 0:
                s["done"] += 1
                # ★R797：rc=0 且显式 skipped ⇒ 设计内跳过（不计失败，页面显示「跳过」）
                if ev.get("skipped"):
                    s["skipped"] += 1
            else:
                s["failed"] += 1
                if rc in icodes:
                    s["failed_ext"] = int(s.get("failed_ext") or 0) + 1
            s["last"] = {"ts": ts, "rc": rc, "source": ev.get("source"),
                         "dur_s": ev.get("dur_s"), "tail": ev.get("tail") or "",
                         "log": ev.get("log") or "",
                         "skipped": bool(ev.get("skipped"))}
        if ts and (not s["first_ts"] or ts < s["first_ts"]):
            s["first_ts"] = ts
        if ts and (not s["last_ts"] or ts > s["last_ts"]):
            s["last_ts"] = ts
    for name, s in out.items():
        if s["running"] and not is_running(name):
            s["running"] = False
    return out


def ledger_info() -> dict:
    """台账文件自述（页面「最近一次」的可信度前提：文件在哪、多大、最早一条是什么时候）。"""
    p = ledger_path()
    info = {"path": str(p), "exists": p.exists(), "bytes": 0, "mtime": "", "since": None, "n_tail": 0}
    try:
        if p.exists():
            st = p.stat()
            info["bytes"] = int(st.st_size)
            info["mtime"] = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
            rs = records()
            info["n_tail"] = len(rs)
            if rs:
                info["since"] = str(rs[0].get("ts") or "")[:19] or None
    except Exception:
        pass
    return info
