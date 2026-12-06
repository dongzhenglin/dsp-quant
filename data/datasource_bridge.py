# -*- coding: utf-8 -*-
"""data/datasource_bridge.py — DSHQuant ↔ 「数据源软件」桥接层（2026-10-01 用户需求）。

背景：「数据源软件」（D:\\DEEPSEEK\\数据源软件）把本工作区里各数据下载软件的能力
（DataTool 通达信盘后包 / stockdb / mootdx / THS iFinD / a-stock-data 87 端点 /
hithink-finance / Tushare / baostock / akshare / 腾讯 / 东财 / 新浪）整合成一套统一取数层，
并按 config/dshquant_map.yaml 映射到 DSHQuant 现有数据资产。

本模块是 DSHQuant 侧的**只读 + 触发**通道：
    GET  /api/datasource/status   状态/新鲜度/日志尾（页面轮询）
    GET  /api/datasource/list     数据域 × 数据源 × 资产映射（页面渲染，前端零硬编码）
    POST /api/datasource/update   「一键更新数据」→ 后台跑数据源软件的增量更新

设计约束：
  * 不重复实现取数逻辑——一切以数据源软件的 config/*.yaml 为准（DSHQuant AGENTS.md 铁律：
    会变的东西放配置，代码只做读取与分发）。
  * 数据源软件缺失时不报 500 也不装作可用：返回 available=False + 明确原因。
  * 更新用仓库自带 Python（.venv）跑，避免系统 Python 缺 numpy/pandas 导致子步骤全崩。
  * 并发保护：状态文件带 running 标记 + 触发锁，重复点击不会起第二个更新进程。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE = Path(__file__).resolve().parent.parent          # D:\DEEPSEEK\DSHQuant
LOGS = BASE / "logs"


def _candidates() -> List[Path]:
    out: List[Path] = []
    env = os.environ.get("DS_DATASOURCE_ROOT")
    if env:
        out.append(Path(env))
    out.append(BASE.parent / "数据源软件")               # D:\DEEPSEEK\数据源软件（同盘同级）
    out.append(BASE / "vendor" / "数据源软件")            # 发行包内置（若随包分发）
    return out


def root() -> Optional[Path]:
    """数据源软件根目录（含 datasource/ 包与 config/sources.yaml）。"""
    for p in _candidates():
        try:
            if (p / "datasource" / "core" / "base.py").exists() and (p / "config" / "sources.yaml").exists():
                return p
        except OSError:
            continue
    return None


def python_exe() -> str:
    """跑数据源软件用的解释器：仓库自带 Python 优先（见 data/py_runtime.py 记载的事故）。"""
    for c in (BASE / ".venv" / "Scripts" / "python.exe", BASE / ".venv" / "bin" / "python",
              BASE / "runtime" / "python" / "python.exe"):
        if c.exists():
            return str(c)
    return sys.executable


def _state_file(r: Path) -> Path:
    return r / "state" / "state.json"


def _read_json(p: Path) -> Dict[str, Any]:
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


# ★2026-11-06 事故修复：**坏文件绝不能被当成空文件再写回去**
#   本仓在 D:\华为家庭存储（华为家庭存储实时同步），大文件会被「部分水合」截断
#   （AGENTS.md 已记录：`deck_server.py` 189,375→190,721 同类事故）。
#   实测：`state/state.json` 被截断 → 旧 `_read_json()` 静默返回 {} → 桥接层写
#   provisional 标记时把 103 KB / 72 个域 / 40 条 runs 的历史**永久覆盖成 13 行**
#   ⇒ 数据页 72 个域全变成 `status=never`（"无法带出数据"）。
#   故写入路径必须区分「不存在 / 空 / 坏 / 正常」，坏文件只隔离不覆盖，并维护滚动备份。
def _read_json_checked(p: Path):
    """返回 (dict, how)，how ∈ missing|empty|corrupt|unreadable|ok。"""
    try:
        raw = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}, "missing"
    except Exception:
        return {}, "unreadable"
    if not raw.strip():
        return {}, "empty"
    try:
        d = json.loads(raw)
    except Exception:
        return {}, "corrupt"
    return (d if isinstance(d, dict) else {}), "ok"


def _quarantine_state(p: Path) -> None:
    """把无法解析的 state.json 改名留证（不删除），便于事后取回。"""
    try:
        p.replace(p.with_name(f"{p.name}.corrupt-{time.strftime('%Y%m%d_%H%M%S')}"))
    except Exception:
        pass


def _write_state_atomic(p: Path, st: Dict[str, Any]) -> None:
    """原子写 + 滚动备份：只有「当前文件能解析」时才把它留作 state.json.bak。"""
    try:
        old = p.read_text(encoding="utf-8")
        json.loads(old)
        p.with_name("state.json.bak").write_text(old, encoding="utf-8")
    except Exception:
        pass
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def _provisional_is_stale(marker: Dict[str, Any]) -> bool:
    """判断一条**遗留的 provisional 占位标记**是否已经失效（进程死了 / 超时）。

    ★2026-11-21 事故（数据页「一键更新」点了没反应、数据停在 11-19）：
      `subprocess.Popen(...).pid` 拿到的是 **venv 的 `python.exe` 转发器进程**的 pid
      （Python 3.13 的 venv 启动器会再 CreateProcess 一个真正的解释器，实测父进程看到 24312、
      子进程 `os.getpid()`=16856），而 runner 的并发闸门是按 `pid == os.getpid()` 认领占位标记的
      ⇒ 子进程**自己把自己挡在门外**（ui_spawn_*.log 里就是「已有更新在运行 (sid=provisional-…)」），
      并且那条占位标记一直留在 state.json 里没人清。
      现在改成**令牌握手**（见 `start()` 里的 `DS_PROVISIONAL_TOKEN`），pid 只作兼容兜底；
      同时这里的遗留标记必须能自愈：进程已死 / 超过 30 分钟未接手 ⇒ 允许被新一次触发覆盖。
    """
    if not marker:
        return False
    if not marker.get("provisional"):
        return False
    pid = marker.get("pid")
    if not _pid_alive(pid):
        return True
    try:
        ts = str(marker.get("ts") or "")
        started = time.mktime(time.strptime(ts, "%Y%m%d_%H%M%S"))
    except Exception:                                    # noqa: BLE001
        return True
    return (time.time() - started) > 30 * 60


def _set_provisional_running(r: Path, marker: Dict[str, Any]) -> str:
    """写 provisional 运行标记，返回 ok|replaced-stale|skipped-running|skipped-corrupt|error。

    坏文件 → 隔离 + 尝试用滚动备份 `state.json.bak` 重建；两者都不行就**放弃这次占位**
    （宁可页面短暂显示"空闲"，也不能用空状态覆盖历史）。
    ★遗留的失效占位标记（进程已死/超 30 分钟）会被新触发覆盖，不再永久挡住后续更新。
    """
    p = _state_file(r)
    st, how = _read_json_checked(p)
    if how in ("corrupt", "unreadable"):
        _quarantine_state(p)
        bak = p.with_name("state.json.bak")
        bst, bhow = _read_json_checked(bak) if bak.exists() else ({}, "missing")
        if bhow != "ok":
            return "skipped-corrupt"
        st = bst
    _replaced = False
    if (st.get("running") or {}):
        if not _provisional_is_stale(st["running"]):
            return "skipped-running"
        _replaced = True
    st["running"] = marker
    try:
        _write_state_atomic(p, st)
        return "replaced-stale" if _replaced else "ok"
    except Exception:
        return "error"



# ---------------------------------------------------------------- 状态

def available() -> Dict[str, Any]:
    r = root()
    if r is None:
        return {"available": False,
                # ★R45：原写死旧根路径 —— 改为**列出实际试过的候选**（不会再指向搬家前的位置）
                "reason": "未找到数据源软件（已试候选见 candidates；需含 datasource/core/base.py），"
                          "可用环境变量 DS_DATASOURCE_ROOT 指定",
                "candidates": [str(p) for p in _candidates()]}
    return {"available": True, "root": str(r), "python": python_exe()}


def _pid_alive(pid: Any) -> bool:
    try:
        import psutil
        return bool(pid) and psutil.pid_exists(int(pid))
    except Exception:
        return True                     # 无 psutil 时保守认为存活，由时间兜底


def status(tail: int = 25) -> Dict[str, Any]:
    """一键更新的实时状态：是否在跑、上次结果、各域新鲜度、日志尾。"""
    info = available()
    if not info["available"]:
        return {**info, "running": False, "domains": {}, "last_run": {}, "log_tail": []}
    r = Path(info["root"])
    st = _read_json(_state_file(r))
    running = st.get("running") or {}
    is_running = False
    if running:
        age = time.time() - _state_file(r).stat().st_mtime if _state_file(r).exists() else 1e9
        is_running = _pid_alive(running.get("pid")) and age < 3 * 3600
    # 日志尾
    log_tail: List[str] = []
    lp = Path(running.get("log") or "") if running.get("log") else None
    if not lp or not lp.exists():
        logs = sorted((r / "logs").glob("update_*.log"), key=lambda p: p.stat().st_mtime) \
            if (r / "logs").exists() else []
        lp = logs[-1] if logs else None
    if lp and lp.exists():
        try:
            log_tail = lp.read_text(encoding="utf-8", errors="replace").splitlines()[-tail:]
        except Exception:
            log_tail = []
    # 新鲜度（直接问数据源软件，保证与 CLI 同源，不在 DSHQuant 复算一遍）
    fresh: List[Dict[str, Any]] = []
    try:
        sys.path.insert(0, str(r))
        from datasource.core.registry import Registry          # noqa: WPS433
        from datasource.core.state import freshness            # noqa: WPS433
        reg = Registry()
        fresh = freshness(reg, st)
        for f in fresh:                                        # 补充 DSHQuant 侧映射信息
            dom = reg.domain(f["domain"])
            if dom is not None:
                f["writers"] = list(dom.writers)
                f["api_readers"] = list(dom.api_readers)
    except Exception as e:                                     # noqa: BLE001
        fresh = []
        info["freshness_error"] = f"{type(e).__name__}: {str(e)[:160]}"
    return {
        **info,
        "running": is_running,
        "running_since": running.get("started") if is_running else None,
        "trigger": running.get("trigger") if is_running else None,
        "last_run": st.get("last_run") or {},
        "domains": st.get("domains") or {},
        "freshness": fresh,
        "log_tail": log_tail,
        "log_file": str(lp) if lp else "",
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


def list_sources() -> Dict[str, Any]:
    """数据域 × 数据源 × DSHQuant 资产映射（页面渲染用，前端零硬编码）。"""
    info = available()
    if not info["available"]:
        return {**info, "domains": [], "sources": []}
    r = Path(info["root"])
    try:
        sys.path.insert(0, str(r))
        from datasource.core.registry import Registry          # noqa: WPS433
        reg = Registry()
    except Exception as e:                                     # noqa: BLE001
        return {**info, "domains": [], "sources": [], "error": f"{type(e).__name__}: {str(e)[:200]}"}
    doms: List[Dict[str, Any]] = []
    for d in reg.domains():
        chain = []
        for ref in d.adapter_chain:
            src = next((s for s in reg.sources() if s.adapter == ref or s.id == ref), None)
            chain.append({"id": src.id if src else ref,
                          "name": src.name if src else ref,
                          "software": src.software if src else "",
                          "adapter": ref})
        doms.append({"id": d.id, "name": d.name, "desc": d.desc, "cadence": d.cadence,
                     "prefer": d.prefer, "assets": d.assets, "writers": d.writers,
                     "api_readers": d.api_readers, "freshness_days": d.freshness_days,
                     "notes": d.notes, "chain": chain})
    srcs = [s.to_dict() for s in reg.sources()]
    return {**info, "domains": doms, "sources": srcs, "warnings": reg.warnings,
            "summary": reg.summary()}


# ---------------------------------------------------------------- 触发

def trigger_lock(r: Path) -> Optional[Path]:
    """触发锁（O_EXCL 原子创建）：同一时刻只允许一次一键更新。"""
    lockdir = r / "state"
    lockdir.mkdir(parents=True, exist_ok=True)
    lock = lockdir / f"ui_trigger_{time.strftime('%Y%m%d_%H%M%S')}.lock"
    try:
        fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, json.dumps({"ts": time.time(), "pid": os.getpid()}).encode())
        os.close(fd)
        return lock
    except FileExistsError:
        return None
    except Exception:
        return None


def start(only: Optional[List[str]] = None, full: bool = False,
          trigger: str = "ui:数据页一键更新") -> Dict[str, Any]:
    """触发「一键更新数据」。返回 {ok, ...}；忙碌时 ok=False 并给出原因。"""
    info = available()
    if not info["available"]:
        return {"ok": False, "reason": info["reason"]}
    r = Path(info["root"])
    st = status(tail=1)
    if st.get("running"):
        return {"ok": False, "reason": f"更新进行中（{st.get('running_since')} 起，触发者 {st.get('trigger')}）",
                "running": True}
    # 5 分钟内的触发锁 → 视为刚启动（进程初始化窗口）；顺带回收超过 1 小时的旧锁，避免堆积
    locks: List[Path] = []
    if (r / "state").exists():
        now = time.time()
        for lk in (r / "state").glob("ui_trigger_*.lock"):
            try:
                if now - lk.stat().st_mtime > 3600:
                    lk.unlink()
                    continue
            except OSError:
                pass
            locks.append(lk)
    locks.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0)
    if locks and (time.time() - locks[-1].stat().st_mtime) < 300:
        return {"ok": False, "reason": "刚触发过一次（初始化中），请稍候再看状态"}
    lock = trigger_lock(r)
    if lock is None:
        return {"ok": False, "reason": "触发冲突：已有触发锁（防并发双击）"}
    py = python_exe()
    cmd = [py, "-X", "utf8", "-m", "datasource", "update", "--trigger", trigger]
    if only:
        cmd += ["--only", ",".join(only)]
    if full:
        cmd += ["--full"]
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env["DS_DATASOURCE_TRIGGER"] = trigger
    # ★2026-11-21：占位标记的**归属凭证**。不能用 pid 认领 —— venv 的 `python.exe` 是转发器，
    #   Popen 拿到的 pid 与子进程 `os.getpid()` 不同（实测 24312 vs 16856），子进程会把自己
    #   挡在并发闸门外（数据页「一键更新」点了没反应、数据停在旧日期）。
    #   令牌随环境变量下发，runner 用它认领自己那条 provisional 标记。
    _prov_token = f"prov-{uuid.uuid4().hex[:16]}"
    env["DS_PROVISIONAL_TOKEN"] = _prov_token
    # ★子进程的输出**不能丢**（2026-10-01 事故：按钮点了没反应，因为子进程输出被丢进 DEVNULL，
    #   既看不到拒绝原因也看不到崩溃栈）。改为写进 logs/ui_spawn_<ts>.log，页面日志尾同时可见。
    spawn_log = r / "logs" / f"ui_spawn_{time.strftime('%Y%m%d_%H%M%S')}.log"
    try:
        spawn_log.parent.mkdir(parents=True, exist_ok=True)
        # 顺手回收 7 天前的 spawn 日志，避免长期堆积
        cutoff = time.time() - 7 * 86400
        for old in spawn_log.parent.glob("ui_spawn_*.log"):
            try:
                if old.stat().st_mtime < cutoff:
                    old.unlink()
            except OSError:
                pass
        handle = open(spawn_log, "a", encoding="utf-8", errors="replace")
    except Exception:                                          # noqa: BLE001
        handle = subprocess.DEVNULL
        spawn_log = None
    try:
        p = subprocess.Popen(cmd, cwd=str(r), env=env,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                             stdout=handle, stderr=subprocess.STDOUT)
    except Exception as e:                                     # noqa: BLE001
        try:
            lock.unlink()
        except Exception:
            pass
        if handle not in (None, subprocess.DEVNULL):
            try:
                handle.close()
            except Exception:
                pass
        return {"ok": False, "reason": f"启动失败: {type(e).__name__}: {str(e)[:150]}"}
    # ★同步落一个"占位运行标记"（复核建议项 10）：子进程要几秒才启动完并写自己的 running，
    #   这段空窗期页面会显示"空闲"、并发保护也挡不住第二次点击。这里先写一条 provisional 记录，
    #   子进程启动后用自己的 sid 覆盖它；子进程结束时会连 provisional 一起清掉。
    _prov = _set_provisional_running(r, {
        "ts": time.strftime("%Y%m%d_%H%M%S"),
        "started": time.strftime("%Y-%m-%d %H:%M:%S"),
        "trigger": trigger, "full": bool(full), "only": only or [],
        "pid": p.pid, "sid": f"provisional-{p.pid}", "provisional": True,
        "token": _prov_token,
        "log": running_log_hint(r),
    })
    if _prov not in ("ok", "skipped-running"):
        try:
            if spawn_log:
                with open(spawn_log, "a", encoding="utf-8", errors="replace") as _fh2:
                    _fh2.write(f"[bridge] provisional \u8fd0\u884c\u6807\u8bb0: {_prov}\uff08\u672a\u5199 state.json\uff09\n")
        except Exception:
            pass
    return {"ok": True, "pid": p.pid, "root": str(r), "python": py,
            "only": only or [], "full": bool(full), "spawn_log": str(spawn_log or ""),
            "provisional": _prov,
            "note": "一键更新已启动（增量：先走 DSHQuant 既有脚本，失败自动切数据源软件备用源）"}


def running_log_hint(r: Path) -> str:
    logs = sorted((r / "logs").glob("update_*.log"), key=lambda x: x.stat().st_mtime) \
        if (r / "logs").exists() else []
    return str(logs[-1]) if logs else ""


def chain_impact() -> Dict[str, List[str]]:
    """环节 → 可用数据域（读 chain_map.yaml；不触发决策链计算，供预警条/页面复用）。

    ★2026-10-01：预警条要回答"这环断了谁来补"，这里给出映射而不必再算一遍决策链。
    """
    info = available()
    if not info["available"]:
        return {}
    r = Path(info["root"])
    try:
        if str(r) not in sys.path:
            sys.path.insert(0, str(r))
        from datasource.core import chain as chain_mod               # noqa: WPS433
        return chain_mod.node_domains()
    except Exception:                                                # noqa: BLE001
        return {}


def domain_impact() -> Dict[str, List[str]]:
    """数据域 → 会受影响的决策链环节（chain_map.yaml 的 impact 段）。"""
    info = available()
    if not info["available"]:
        return {}
    r = Path(info["root"])
    try:
        if str(r) not in sys.path:
            sys.path.insert(0, str(r))
        from datasource.core import chain as chain_mod               # noqa: WPS433
        cm = chain_mod.load_chain_map()
        return {k: list(v or []) for k, v in (cm.get("impact") or {}).items()}
    except Exception:                                                # noqa: BLE001
        return {}


def failed_domains(include_degraded: bool = False) -> Dict[str, Dict[str, Any]]:
    """数据源软件「最近一次运行」里异常的数据域（默认只看 failed，可选含 degraded）。

    供预警条使用：哪个域没更新成功 → 会牵连哪些决策链环节。
    """
    info = available()
    if not info["available"]:
        return {}
    r = Path(info["root"])
    try:
        st = _read_json(_state_file(r))
        doms = st.get("domains") or {}
        want = {"failed"} | ({"degraded"} if include_degraded else set())
        return {k: v for k, v in doms.items() if (v or {}).get("status") in want}
    except Exception:                                                # noqa: BLE001
        return {}


def map_domain_to_assets() -> Dict[str, List[str]]:
    """domain → DSHQuant 资产路径（供数据页「数据资产清单」标注来源域）。"""
    info = list_sources()
    out: Dict[str, List[str]] = {}
    for d in info.get("domains") or []:
        out[d["id"]] = list(d.get("assets") or [])
    return out


def _live_chain_local() -> Dict[str, Any]:
    """在本进程内取决策链（避免自己 HTTP 调自己）。失败返回 {}。"""
    for mod_path in (None, str(BASE / "deck")):
        try:
            if mod_path and mod_path not in sys.path:
                sys.path.insert(0, mod_path)
            import live_api                                          # noqa: WPS433
            return live_api.live_chain() or {}
        except Exception:                                            # noqa: BLE001
            continue
    return {}


def chain_coverage() -> Dict[str, Any]:
    """★决策链 13 环节 × 数据源软件数据域 的互补视图 + 「按断链补数据」的行动清单。

    页面用法：决策链面板读它 → 显示"哪些环节缺数据、由哪个域补、能不能补" →
    一键把缺口域交给 /api/datasource/update（`only=<plan.domains>`）。
    """
    info = available()
    if not info["available"]:
        return {**info, "coverage": [], "plan": {}}
    r = Path(info["root"])
    try:
        if str(r) not in sys.path:
            sys.path.insert(0, str(r))
        from datasource.core import chain as chain_mod               # noqa: WPS433
        from datasource.core.registry import Registry                 # noqa: WPS433
        reg = Registry()
        live = _live_chain_local()
        cm = chain_mod.load_chain_map()
        plan = chain_mod.plan_from_chain(reg, live, cm) if live else {}
        return {
            "available": True,
            "chain_available": bool(live),
            "chain_summary": (live.get("summary") or {}).get("text", ""),
            "latest_td": live.get("latest_td", ""),
            # ★R158：把「完整管道是否正在跑」透给页面/CLI —— 管道运行中的环节 state=updating
            #   （待重算，不是断链），别让互补视图在同一批域上重复劝补数据。
            "pipeline": live.get("pipeline") or {},
            "coverage": chain_mod.coverage(reg, live, cm),
            "plan": plan,
            "impact": cm.get("impact") or {},
        }
    except Exception as e:                                           # noqa: BLE001
        return {**info, "coverage": [], "plan": {}, "error": f"{type(e).__name__}: {str(e)[:200]}"}


if __name__ == "__main__":                                     # 手工排查用
    print(json.dumps({"available": available(), "status": status(tail=5)},
                     ensure_ascii=False, indent=1)[:2000])
