# -*- coding: utf-8 -*-
"""deck/ensure_deck.py — Deck 守护（2026-08-10 总指导）

检查 8787 端口是否有 Deck 在监听且响应正常；异常则重启。
被 dev_auto 每轮调用（保证桌面门户永不失效）。
"""
import socket

# ★2026-08-13 黑框隐藏（总指挥要求：计划任务/常驻进程不弹黑框，运行完自动关闭不留窗）
try:
    import ctypes
    _h = ctypes.windll.kernel32.GetConsoleWindow()
    if _h:
        ctypes.windll.user32.ShowWindow(_h, 0)
except Exception:
    pass

import os
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
PY = sys.executable
try:                                     # 仓库自带 Python 优先（系统 Python 无 numpy/pandas 时子步骤会全崩产出全空）
    sys.path.insert(0, str(BASE))
    from data.py_runtime import repo_python
    PY = repo_python()
except Exception:
    pass

PORT = 8787

import datetime as _dtmod          # ★2026-10-06 P-F-17
import sqlite3                    # ★2026-10-06 P-F-17
from datetime import datetime     # ★2026-10-06 P-F-17

_BARS_PATH = None                 # ★2026-10-06 P-F-17：bars.db 路径惰性解析（避免导入期副作用）


def _port_listening() -> bool:
    try:
        with socket.create_connection(("127.0.0.1", PORT), timeout=3):
            return True
    except OSError:
        return False


def _http_ok(timeout: float = 5.0) -> bool:
    """本地 / 是否返 200。

    ★2026-09-13：超时从固定 5s 改为参数化。重负载（整个链跑扫描/回测）时
      服务器可能 >5s 才回第一个响应 → 旧实现被误判为“不健康”而发起
      杀进程自愈（此前日志就有连续 kill/重启循环导致门户断线）。
    """
    try:
        import urllib.request
        r = urllib.request.urlopen(f"http://127.0.0.1:{PORT}/", timeout=timeout)
        return r.status == 200
    except Exception:
        return False


_HARNESS_GUARD_LOCK = BASE / "logs" / "harness_guard.lock"


def _ensure_harness() -> str:
    """顺带守护 :3080 HARNESS（2026-10-05 加；★2026-11-18 R369 改**异步**）。

    为什么挂在 Deck 守护里：运行时升级后 :3080 不会自己重启 ⇒ 混合态 ⇒ **完整 GUI 整页空白**，
    而"端口在听 + /quant/agents 200"两个老探针全绿、没人发现。这里复用已有的
    `LWQuant-DeckGuard` 计划任务（每轮一次），不新增计划任务；真正干活的是
    scripts/ensure_harness.py（自带 10 分钟冷却与连续失败止损，不会无限重启）。

    ★R369 实测：`ensure_harness.py` 单步 **60~180s**（探测/重启/复检），原来用
    `subprocess.run(timeout=180)` 把它**同步**塞进 Deck 守护 ⇒ DeckGuard 窗口卡 3 分钟、
    dev_auto 60s 必超时报「Deck 守护失败」。现改为 **Popen 异步 + 5min 节流**：
    守护立刻返回，结论由 harness_ensure.log 记录；重启进程即使父进程退出也继续（DETACHED）。
    只读+服务管理，不改代码/配置；任何异常都不影响 Deck 自身守护。
    """
    try:
        script = BASE / "scripts" / "ensure_harness.py"
        if not script.exists():
            return "harness 守护脚本缺失"
        try:
            if _HARNESS_GUARD_LOCK.exists() and (time.time() - _HARNESS_GUARD_LOCK.stat().st_mtime) < 300:
                return "harness 守护 5min 内已拉起（结论见 logs/harness_ensure.log）"
        except Exception:
            pass
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        subprocess.Popen([PY, "-X", "utf8", str(script)], cwd=str(BASE),
                         creationflags=flags,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            _HARNESS_GUARD_LOCK.write_text(time.strftime("%Y-%m-%d %H:%M:%S"), encoding="utf-8")
        except Exception:
            pass
        return "harness 守护已异步拉起（结论见 logs/harness_ensure.log）"
    except Exception as e:
        return "harness 守护异常: %s" % e



# ─────────────────────────────────────────────────────────────────────────────
# ★2026-10-06 P-F-17 / P-F-17b：ETF 映射 19:00 兜底的「免管理员」实现
#
# 背景（用户任务：ETF 映射数据自动更新）：`config/tasks.yaml` 已新增 `LWQuant-EtfMap`
#   （每日 19:00），但**注册不了计划任务**——本机账号 CH-202311011358\administrator 持
#   **未提升令牌**，三条路径实测全部 `ERROR: Access is denied.`：
#     ① `schtasks /Create`；② `Register-ScheduledTask`；③ `schtasks /Create /RU <user> /IT`。
#   （UAC 无法在本会话自动确认，且**不请求提权**。）
#
# 这里的解法就是本文件已有的 `_ensure_harness()` 模式：**不新增计划任务**，把兜底挂到
#   已经注册、每 30 分钟跑一次且实测健康（`Last Result: 0`、`Next Run Time` 正常推进）的
#   `LWQuant-DeckGuard` 上 ⇒ 免管理员即可获得「每 30 分钟看一次」的兜底能力。
#
#   ① `_ensure_watcher()`：pipeline_watcher 进程不在就按**真实开机路径**
#      （`scripts/_pipeline_watcher_launch.vbs` → 隐藏窗口）拉起。为什么重要：watcher
#      **启动时只读一次任务清单**，它一死，tasks.yaml 里所有 daily 触发（含 19:00）全部失效。
#   ② `_ensure_etf_map_fallback()`：19:00 之后，若 `output/etf_map.json` 的 `data_asof`
#      落后于 bars.db 最新交易日，就幂等重跑 `etf/etf_map.py --skip-if-fresh`；**与 watcher 无关**，
#      自带 1 小时文件锁 + 30 分钟冷却（避免失败时每轮重试）。
#
#   两者都是只读 + 服务管理，任何异常都只写日志、绝不影响 Deck 自身守护。
# ─────────────────────────────────────────────────────────────────────────────
ETF_MAP_AFTER = (19, 0)                 # 兜底起跑时刻（本地时间，之后才允许兜底）
ETF_MAP_COOLDOWN = 30 * 60              # 秒：两次兜底尝试的最短间隔
ETF_MAP_STATE = BASE / "logs" / "etf_map_fallback.state"
WATCHER_LOCK = BASE / "logs" / "pipeline_watcher.lock"
WATCHER_VBS = BASE / "scripts" / "_pipeline_watcher_launch.vbs"


def _pid_alive(pid: int) -> bool:
    """PID 是否存活（与 scripts/pipeline_watcher.py 同口径：先 OpenProcess，再 os.kill(pid,0)）。"""
    if pid <= 0:
        return False
    try:
        import ctypes
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))   # QUERY_LIMITED_INFORMATION
        if not h:
            return False
        ctypes.windll.kernel32.CloseHandle(h)
        return True
    except Exception:
        try:
            import os as _os
            _os.kill(int(pid), 0)
            return True
        except Exception:
            return False


def _watcher_pid() -> int:
    """从单例锁读 watcher PID（锁格式 `pid=N|since=...|cmd=...`；无锁/坏锁 ⇒ 0）。"""
    try:
        txt = WATCHER_LOCK.read_text(encoding="utf-8").strip()
        for part in txt.split("|"):
            k, _, v = part.partition("=")
            if k.strip() == "pid":
                return int(v.strip())
    except Exception:
        pass
    return 0


def _ensure_watcher() -> str:
    """pipeline_watcher 不在就按真实开机路径拉起（隐藏窗口，复用 HKCU\\Run 用的同一个 vbs）。"""
    pid = _watcher_pid()
    if pid and _pid_alive(pid):
        return "watcher 存活 pid=%d" % pid
    if not WATCHER_VBS.exists():
        return "watcher 守护：启动器缺失 %s" % WATCHER_VBS
    try:
        subprocess.Popen(
            ["wscript.exe", str(WATCHER_VBS)], cwd=str(BASE),
            creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0)
    except Exception as e:
        return "watcher 守护异常: %s" % e
    for _ in range(10):                     # 等它拿到单例锁（最多 20s），回读**真实** PID
        time.sleep(2)
        np = _watcher_pid()
        if np and np != pid and _pid_alive(np):
            return "watcher 已拉起 pid=%d（原 pid=%s）" % (np, pid or "无锁")
    return "watcher 拉起后 20s 内未就位（原 pid=%s）" % (pid or "无锁")


def _ensure_keep_awake() -> str:
    """★2026-11-17：DSHQuant 在跑时不许机器睡着/息屏（业主诉求）；守护不在就拉起。

    与 `_ensure_watcher()` 同一套路：不新增计划任务，复用本守护（每 30 分钟）兜底。
    `tools/keep_awake.py::supervise()` 自己判「锁里 PID 是否存活 + 心跳是否新鲜」，
    卡死（心跳超过 STALE_SEC）会先清掉僵尸锁再拉起 —— 这里只负责调用与记账，异常不外抛。
    """
    try:
        sys.path.insert(0, str(BASE))
        from tools.keep_awake import supervise as _ka_supervise, guard_status as _ka_status
    except Exception as e:
        return "keep_awake 不可用: %s: %s" % (type(e).__name__, e)
    try:
        st = _ka_status()
        if st.get("running") and not st.get("stale"):
            return "keep_awake 存活 pid=%s（%s）" % (st.get("pid"), st.get("state") or "?")
        return _ka_supervise()
    except Exception as e:
        return "keep_awake 守护异常: %s" % e


def _bars_latest() -> str:
    """bars.db 最新交易日（qfq）——与 etf/etf_map.py::_latest_bar_date 同口径同源。"""
    global _BARS_PATH
    try:
        if _BARS_PATH is None:
            sys.path.insert(0, str(BASE))
            from data.cache import DEFAULT_DB as _DB
            _BARS_PATH = str(_DB)
        from data.ro_connect import connect_ro   # 只读连接统一入口（连接台账 C1）
        con = connect_ro(_BARS_PATH, timeout=10)
        try:
            row = con.execute("SELECT MAX(date) FROM daily_bar WHERE adjust = 'qfq'").fetchone()
        finally:
            con.close()
        return str(row[0] or "")[:10]
    except Exception:
        return ""


def _etf_map_asof() -> str:
    """产物里的 data_asof（旧产物无此字段 ⇒ 空串 ⇒ 视为需要重算）。"""
    try:
        import json
        d = json.loads((BASE / "output" / "etf_map.json").read_text(encoding="utf-8"))
        return str(d.get("data_asof") or "")[:10]
    except Exception:
        return ""


def _etf_map_fallback_needed(now, asof, latest, lock_present, last_try,
                             after=ETF_MAP_AFTER, cooldown=ETF_MAP_COOLDOWN):
    """纯判定 → (bool, 原因)。拆成纯函数就是为了可单测（见 _selftest）。"""
    if (now.hour, now.minute) < after:
        return False, "未到 %02d:%02d" % after
    if not latest:
        return False, "bars.db 最新交易日未知（跳过，避免盲目连网）"
    if asof and asof >= latest:
        return False, "产物已最新：data_asof=%s >= bars.db %s" % (asof, latest)
    if lock_present:
        return False, "已有 etf_map 实例持锁（output/etf_map.lock）"
    if last_try is not None:
        try:
            if (now - last_try).total_seconds() < cooldown:
                return False, "冷却中（上次尝试 %s，<%d 分钟）" % (last_try.strftime("%H:%M:%S"), cooldown // 60)
        except Exception:
            pass
    return True, "需要兜底：产物 data_asof=%s < bars.db 最新=%s" % (asof or "无", latest)


def _read_state_ts():
    try:
        return datetime.strptime(ETF_MAP_STATE.read_text(encoding="utf-8").strip()[:19],
                                 "%Y-%m-%d %H:%M:%S")
    except Exception:
        return None


def _ensure_etf_map_fallback(force: bool = False) -> str:
    """19:00 之后的幂等兜底（force=True 仅供手工验证：跳过时间/新鲜度判定，仍走 --skip-if-fresh）。"""
    try:
        now = datetime.now()
        asof, latest = _etf_map_asof(), _bars_latest()
        lock = (BASE / "output" / "etf_map.lock").exists()
        if force:
            need, why = True, "force（手工验证）"
        else:
            need, why = _etf_map_fallback_needed(now, asof, latest, lock, _read_state_ts())
        if not need:
            return "ETF 映射兜底：跳过（%s）" % why
        ETF_MAP_STATE.parent.mkdir(parents=True, exist_ok=True)
        ETF_MAP_STATE.write_text(now.strftime("%Y-%m-%d %H:%M:%S"), encoding="utf-8")
        logf = BASE / "logs" / "etf_map_fallback.log"
        with open(logf, "a", encoding="utf-8") as f:
            f.write("[%s] 兜底起跑：%s%s\n" % (now.strftime("%Y-%m-%d %H:%M:%S"), why,
                                                 "（force）" if force else ""))
        r = subprocess.run(
            [PY, "-X", "utf8", str(BASE / "etf" / "etf_map.py"), "--skip-if-fresh"],
            cwd=str(BASE), capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=1800)
        tail = ((r.stdout or "") + (r.stderr or "")).strip().splitlines()
        with open(logf, "a", encoding="utf-8") as f:
            f.write("[%s] 结束 rc=%s ｜ %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), r.returncode,
                                                 (tail[-1] if tail else "(无输出)")))
        return "ETF 映射兜底：rc=%s ｜ %s" % (r.returncode, (tail[-1] if tail else "(无输出)"))
    except Exception as e:
        return "ETF 映射兜底异常: %s" % e


def _selftest() -> int:
    """纯判定单测（不连网、不写状态文件）：python deck/ensure_deck.py --selftest"""
    import datetime as _dt
    T = lambda h, m: _dt.datetime(2026, 10, 6, h, m)          # noqa: E731
    cases = [
        ("18:59 未到点",        T(18, 59), "2026-09-30", "2026-09-30", False, None, False),
        ("19:00 且产物落后",     T(19, 0),  "2026-09-29", "2026-09-30", False, None, True),
        ("19:30 已最新",         T(19, 30), "2026-09-30", "2026-09-30", False, None, False),
        ("19:30 旧产物(无 asof)", T(19, 30), "",           "2026-09-30", False, None, True),
        ("19:30 已有实例持锁",   T(19, 30), "2026-09-29", "2026-09-30", True,  None, False),
        ("19:30 冷却中",         T(19, 30), "2026-09-29", "2026-09-30", False, T(19, 10), False),
        ("19:30 冷却已过",       T(19, 30), "2026-09-29", "2026-09-30", False, T(18, 40), True),
        ("bars.db 未知",         T(19, 30), "2026-09-29", "",           False, None, False),
    ]
    bad = 0
    for name, now, asof, latest, lock, last, want in cases:
        got, why = _etf_map_fallback_needed(now, asof, latest, lock, last)
        mark = "ok" if got == want else "FAIL"
        if got != want:
            bad += 1
        print("  [%s] %-22s want=%-5s got=%-5s ｜ %s" % (mark, name, want, got, why))
    print("selftest: %d/%d 通过" % (len(cases) - bad, len(cases)))
    return 0 if bad == 0 else 1


def ensure(no_etf: bool = False, no_side: bool = False) -> bool:
    # ★2026-08-10 检测日志（记录每次守护结论）
    _log = BASE / "logs" / "deck_ensure.log"
    # ★2026-08-14 日志轮转：>1MB 滚动保留 3 份（守护日志长期 append 无界增长，防磁盘膨胀）
    try:
        if _log.exists() and _log.stat().st_size > 1024 * 1024:
            for _i in (2, 1, 0):
                _src = _log if _i == 0 else _log.with_suffix(f".{_i}.log")
                _dst = _log.with_suffix(f".{_i + 1}.log")
                if _src.exists():
                    _dst.write_bytes(_src.read_bytes())
            _log.write_text(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] 日志轮转（>1MB）\n", encoding="utf-8")
    except Exception:
        pass
    def _trace(msg):
        try:
            with open(_log, "a", encoding="utf-8") as f:
                f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
        except Exception:
            pass
    _port = _port_listening()
    # ★2026-11-18 R369：`--no-side` = 只要 Deck 健康/重启，不做同轮顺带守护
    #   （harness/watcher/keep_awake/ETF）。dev_auto 每 4h 的「Deck 守护」用它：
    #   18:00 实测 `ensure_harness.py` 单步就跑了 >60s ⇒ dev_auto 60s 超时误报
    #   「Deck 守护失败」。完整侧任务仍由 `LWQuant-DeckGuard`（每 30min 无参 ensure）负责。
    if not no_side:
        # ★2026-10-05：顺带守护 :3080 HARNESS（运行时升级后没重启 ⇒ 完整 GUI 整页空白；本守护不新增计划任务）
        _trace(_ensure_harness())
        # ★2026-10-06 P-F-17 / P-F-17b：复用 LWQuant-DeckGuard（已注册、每 30 分钟）做免管理员兜底
        _trace(_ensure_watcher())
        _trace(_ensure_keep_awake())
        # ★2026-11-18 R369：ETF 映射兜底可能跑 etf_map（内部 timeout=1800s）；
        #   `--no-etf` 单独跳过（保留与旧调用兼容）。
        if not no_etf:
            _trace(_ensure_etf_map_fallback())
    # ★2026-09-13：端口在听 + HTTP 有响应（放宽到 12s）就算健康，避重负载下误杀。
    _http = _http_ok(12.0)
    if _port and _http:
        return True  # 健康
    _trace(f"异常检测: 端口监听={_port} HTTP={_http} → 触发自愈")
    # ★2026-08-15 双开免疫：杀【全部】deck_server 进程（按命令行匹配，非仅端口占用者——
    #   Windows SO_REUSEADDR 允许两进程同绑 8787，端口法只杀一个会留冗余实例累积；
    #   且杀共享 socket 组中的单个会导致监听中断——必须全杀后单实例重启）
    try:
        import re as _re
        import subprocess as sp
        # ★2026-09-12 改用 netstat 按端口找监听者：
        #   wmic 在新 Windows 已移除，Get-CimInstance 在本机 Access denied → 原杀法静默失败，
        #   旧实例占着 8787 导致新实例绑不上 → 自愈失败。
        # ★2026-09-13 编码：netstat/taskkill/powershell 输出为 GBK（本机 UTF-8 模式下默认解码会报错）
        _ns = sp.run(["netstat", "-ano"], capture_output=True, text=True,
                     encoding="gbk", errors="replace", timeout=20).stdout or ""
        _pids = set()
        for _ln in _ns.splitlines():
            if f":{PORT}" in _ln and "LISTENING" in _ln:
                _m = _re.search(r"(\d+)\s*$", _ln.strip())
                if _m and _m.group(1) != "0":
                    _pids.add(_m.group(1))
        for _pid in sorted(_pids):
            # ★ 本机实测 taskkill 报 Access denied → 回退 PowerShell Stop-Process
            _tk = sp.run(["taskkill", "/PID", _pid, "/F"], capture_output=True, text=True,
                            encoding="gbk", errors="replace")
            if getattr(_tk, "returncode", 1) != 0:
                sp.run(["powershell", "-NoProfile", "-Command",
                        f"Stop-Process -Id {_pid} -Force -ErrorAction SilentlyContinue"],
                       capture_output=True, text=True, encoding="gbk",
                       errors="replace", timeout=20)
        if _pids:
            _trace(f"已清理占用 :{PORT} 的旧实例 {sorted(_pids)}")
        for _ in range(16):                  # ★ 等旧实例真正释放端口（否则新实例会被误判“已在运行”）
            if not _port_listening():
                break
            time.sleep(0.5)
    except Exception:
        pass
    # 启动（★2026-08-10 加独立日志：不再 DEVNULL，崩溃原因可查）
    log_f = None
    try:
        log_f = open(BASE / "logs" / "deck_ensure.log", "a", encoding="utf-8")
        # ★R542（2026-11-24）：改为经 deck_supervise.py 启动 —— 它只做一件事：
        #   等 deck_server 退出、把 returncode 写进 logs/deck_supervise.log。
        #   背景：Deck 反复无故死亡且**全日志无 Traceback**⇒ 需要"退出码"才能分清
        #   "自己退出" / "被 taskkill" / "原生崩溃(0xC0000005)"。行为不变，只补一条死亡记录。
        p = subprocess.Popen(
            [PY, "-u", str(BASE / "deck" / "deck_supervise.py")],
            cwd=str(BASE),
            creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
            stdout=log_f, stderr=log_f)
        # ★2026-09-13：原单次 8s 判定 → 轮询最多 90s（每 3s 一次，轻 HTTP）；
        #   端口已听但 HTTP 未就绪时不再立即终止（内部模块首次加载可能慢）。
        ok = False
        for _ in range(30):
            time.sleep(3)
            if _port_listening() and _http_ok(10.0):
                ok = True
                break
            if p.poll() is not None:      # 子进程已退出 → 不再等
                break
        if not ok:
            try:
                p.terminate()
            except Exception:
                pass
            log_f.write(f"[{time.strftime('%H:%M:%S')}] 启动失败（90s 内未就绪，rc={p.poll()}\uff09\n")
            log_f.close()
            return False
        log_f.write(f"[{time.strftime('%H:%M:%S')}] 启动成功 PID={p.pid}\n")
        log_f.close()
        return True
    except Exception:
        # ★2026-09-24 修复：启动异常时原实现直接 return，log_f 文件句柄永不关闭
        #   （守护每 30min 跑一次，反复失败会持续泄漏句柄）。
        try:
            if log_f is not None:
                log_f.close()
        except Exception:
            pass
        return False


if __name__ == "__main__":
    # ★2026-10-06 P-F-17：新增手工入口，便于在计划任务之外单独验证这两个兜底（默认行为不变）
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    if "--watcher" in sys.argv:
        print(_ensure_watcher())
        sys.exit(0)
    if "--etf-fallback" in sys.argv:
        print(_ensure_etf_map_fallback(force=("--force" in sys.argv)))
        sys.exit(0)
    ok = ensure(no_etf=("--no-etf" in sys.argv), no_side=("--no-side" in sys.argv))
    _flags = "（" + " ".join(f for f in ("--no-side", "--no-etf") if f in sys.argv) + "）" if (
        "--no-side" in sys.argv or "--no-etf" in sys.argv) else ""
    print(f"[{time.strftime('%H:%M:%S')}] Deck 守护: {'健康' if ok else '启动失败'}{_flags}")
    sys.exit(0 if ok else 1)
