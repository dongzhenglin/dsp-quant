# -*- coding: utf-8 -*-
"""scripts/harness_state.py — 生成/刷新 output/harness_state.json（控制页「状态快照」数据源）。

问题背景
--------
控制页 /api/harness 只读 output/harness_state.json，但仓库（含发布包）里**没有任何生产者**，
文件从未生成 → 面板长期显示「output/harness_state.json 未生成：当前显示 :3080 实时探测状态…」。

本脚本只用**本机可验证的事实**生成快照，不臆造数字：
  :3080 /quant/agents         根会话 id 列表
  :3080 /quant/sessions       会话标题/预览/角色/锁定
  :3080 /quant/recent         最近消息 → 推导「当前任务」（最近一条 user 消息）与阶段
  harness/package.json        DSH 运行时版本 rev
  harness/home/settings.yaml  模型路由 provider/model/reasoningEffort
  output/harness_state.json   既有快照 → **保留 agent 手写的 goal/rounds/links**

覆盖规则（重要，避免机器推导盖掉 agent 的判断）
-----------------------------------------------
* goal 由 agent 手写（goal_source != "derived"）→ 原样保留；
* 仅当 goal 缺位时，才用「最近一条 user 消息」等事实推导，并标记 goal_source="derived"；
* rounds / links 有则保留，否则补最小的可验证内容。

用法
----
  python scripts/harness_state.py                      # 生成/刷新（保留 agent 手写字段）
  python scripts/harness_state.py --print              # 只打印不落盘
  python scripts/harness_state.py --goal "任务描述" --phase "阶段"   # agent 写入当前任务
  python scripts/harness_state.py --add-round "标题" "详情"          # 追加一轮自主推进

deck/deck_server.py 的 /api/harness 会在快照缺失或超过 60s 时自动调用本脚本。
"""
import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import harness_kernel as hk
except Exception:                                                   # noqa: BLE001
    hk = None

BASE = Path(__file__).resolve().parent.parent
OUT = BASE / "output" / "harness_state.json"
HARNESS_HOME = BASE / "harness" / "home"
PORT = 3080
DSH = "http://127.0.0.1:%d" % PORT


# ---------------------------------------------------------------- 基础读取
def _get_json(path, timeout=1.5):
    """GET :3080 上的桥接接口，失败返回 None（绝不让生产者抛异常）。"""
    try:
        import urllib.request as _ur
        with _ur.urlopen(DSH + path, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None


def _read_json(p):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return None


def _online():
    try:
        with socket.create_connection(("127.0.0.1", PORT), timeout=1.5):
            return True
    except Exception:
        return False


def _pid_on_port(port=PORT):
    """净听该端口的进程 PID（纯 stdlib；跨完整性级别可读）。"""
    try:
        out = subprocess.run(["netstat", "-ano"], capture_output=True, text=True,
                             errors="ignore", timeout=6).stdout
    except Exception:
        return None
    for line in out.splitlines():
        if (":%d" % port) in line and "LISTENING" in line.upper():
            m = re.search(r"(\d+)\s*$", line.strip())
            if m:
                try:
                    return int(m.group(1))
                except Exception:
                    return None
    return None


def _proc_start_epoch(pid):
    """读进程启动时间（PROCESS_QUERY_LIMITED_INFORMATION，同用户跨完整性级别可用）。"""
    if not pid or os.name != "nt":
        return None
    try:
        import ctypes
        import ctypes.wintypes as wt
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, int(pid))
        if not h:
            return None
        try:
            c, e, kt, u = wt.FILETIME(), wt.FILETIME(), wt.FILETIME(), wt.FILETIME()
            if not k.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e),
                                     ctypes.byref(kt), ctypes.byref(u)):
                return None
            return (((c.dwHighDateTime << 32) | c.dwLowDateTime) / 1e7) - 11644473600
        finally:
            k.CloseHandle(h)
    except Exception:
        return None


def _installed_runtime():
    """返回 (磁盘内核信息)。桌面 app.asar 优先，随包 node_modules 回退。"""
    if hk is not None:
        try:
            ki = hk.kernel_info()
            if ki.get("mode") in ("desktop", "bundled"):
                return ki
        except Exception:                                          # noqa: BLE001
            pass
    p = BASE / "harness" / "node_modules" / "@deepseek-ai" / "dsh" / "package.json"
    d = _read_json(p)
    if isinstance(d, dict) and d.get("version"):
        try:
            mt = p.stat().st_mtime
        except Exception:
            mt = None
        return {"mode": "bundled", "version": str(d.get("version")),
                "installed_epoch": mt, "source": "harness/node_modules"}
    pj = _read_json(BASE / "harness" / "package.json") or {}
    return {"mode": "missing",
            "version": str(((pj.get("dependencies") or {}).get("@deepseek-ai/dsh") or "")),
            "installed_epoch": None, "source": ""}


def _settings_model():
    """容错解析 settings.yaml 的 agent-default-model（不依赖 PyYAML）。"""
    out = {"provider": "", "model": "", "reasoning_effort": ""}
    try:
        text = (HARNESS_HOME / "settings.yaml").read_text(encoding="utf-8", errors="replace")
    except Exception:
        return out
    section = None
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        key, _, val = line.strip().partition(":")
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if indent == 0:
            section = key
            continue
        if section == "agent-default-model":
            if key == "provider":
                out["provider"] = val
            elif key == "model":
                out["model"] = val
            elif key.lower() == "reasoningeffort":
                out["reasoning_effort"] = val
    return out


def _squash(text, limit=80):
    s = " ".join(str(text or "").split())
    return s if len(s) <= limit else s[:limit] + "…"


# ---------------------------------------------------------------- 快照组装
def build(goal=None, phase=None, add_round=None):
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    prev = _read_json(OUT) or {}
    if not isinstance(prev, dict):
        prev = {}

    online = _online()
    _agents_raw = _get_json("/quant/agents")
    bridge_ok = _agents_raw is not None          # 桥接插件就绪 = 端口上跑的是本项目 HARNESS
    agents = _agents_raw or {}
    sess = _get_json("/quant/sessions") or {}
    recent = _get_json("/quant/recent?limit=20") or {}

    roots = agents.get("rootIds") or []
    sessions = sess.get("sessions") or []
    if not isinstance(sessions, list):
        sessions = []

    cur = None
    for s in sessions:
        if isinstance(s, dict) and s.get("current"):
            cur = s
            break
    if cur is None and sessions and isinstance(sessions[0], dict):
        cur = sessions[0]

    sid = str((cur or {}).get("id") or (roots[0] if roots else "") or "")
    title = str((cur or {}).get("title") or "")

    msgs = recent.get("messages") or []
    if not isinstance(msgs, list):
        msgs = []
    last_user = ""
    for m in reversed(msgs):
        if isinstance(m, dict) and m.get("role") == "user" and m.get("text"):
            last_user = _squash(m.get("text"), 80)
            break
    last_role = (msgs[-1].get("role") if msgs and isinstance(msgs[-1], dict) else "")

    if not online:
        phase_now = "离线"
    elif last_role == "user":
        phase_now = "等待回复"
    elif last_role == "assistant":
        phase_now = "在线待命"
    else:
        phase_now = "在线"

    ctx = "主会话「%s」 · 工作区 %s" % (title or "未命名", BASE)
    if sid:
        ctx += " · 会话 %s" % sid[:20]

    # rounds / links：agent 手写的优先保留
    rounds = prev.get("rounds") if isinstance(prev.get("rounds"), list) else []
    if add_round and len(add_round) == 2:
        rounds = list(rounds) + [{"n": len(rounds) + 1, "title": str(add_round[0]), "detail": str(add_round[1])}]

    links = prev.get("links") if isinstance(prev.get("links"), dict) else None
    if not links or not isinstance(links.get("docs"), list) or not links.get("docs"):
        docs = []
        for name, rel in (("HARNESS 接入说明", "docs/HARNESS接入.md"),
                          ("状态快照文件", "output/harness_state.json")):
            # 快照文件此刻尚未落盘（先 build 后 write），但它就是本脚本产物 → 始终登记
            if rel == "output/harness_state.json" or (BASE / rel).exists():
                docs.append({"name": name, "path": rel})
        links = {"docs": docs}

    # goal：agent 手写优先，缺位才推导
    prev_goal = prev.get("goal") if isinstance(prev.get("goal"), dict) else {}
    prev_src = str(prev.get("goal_source") or "")
    if goal is not None or phase is not None:
        g = dict(prev_goal)
        if goal:
            g["active_task"] = str(goal)
        if phase:
            g["phase"] = str(phase)
        g.setdefault("objective_ctx", ctx)
        g["rounds_total"] = len(rounds)
        goal_source = "agent"
    elif prev_goal and prev_src != "derived":
        g = dict(prev_goal)
        g.setdefault("objective_ctx", ctx)
        g["rounds_total"] = len(rounds)
        goal_source = prev_src or "agent"
    else:
        g = {
            "active_task": last_user or (("会话「%s」" % title) if title else ""),
            "objective_ctx": ctx,
            "phase": phase_now,
            "rounds_total": len(rounds),
        }
        goal_source = "derived"

    ki = _installed_runtime()
    rev = str(ki.get("version") or "")
    rev_mtime = ki.get("installed_epoch")
    kernel_mode = str(ki.get("mode") or "")
    kernel_source = str(ki.get("source") or "")
    kernel_compat = str(ki.get("compat") or "unknown")
    cred = (HARNESS_HOME / ".credentials.yaml").exists()
    model = _settings_model()
    pid = _pid_on_port()
    started = _proc_start_epoch(pid)
    run = hk.running_info(pid) if (hk is not None and pid) else {}
    running_mode = str(run.get("mode") or "unknown")
    if not started and run.get("started_epoch"):
        started = float(run.get("started_epoch") or 0)
    running_since = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(started)) if started else ""
    installed_at = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(rev_mtime)) if rev_mtime else ""
    # 磁盘内核比进程启动还新 → 进程仍在跑旧版；或运行模式与磁盘模式不一致 → 重启才生效
    restart_pending = bool(rev_mtime and started and rev_mtime > started)
    if running_mode not in ("", "unknown") and kernel_mode and running_mode != kernel_mode:
        restart_pending = True

    snap = {
        "harness": {
            "online": online,
            "bridge": bridge_ok,
            "name": "DeepSeek HARNESS",
            "rev": rev,
            "kernel_mode": kernel_mode,
            "kernel_source": kernel_source,
            "kernel_shared": bool(ki.get("shared")),
            "kernel_compat": kernel_compat,
            "running_mode": running_mode,
            "port": PORT,
            "running_pid": pid,
            "running_since": running_since,
            "installed_at": installed_at,
            "restart_pending": restart_pending,
            "credentials_configured": cred,
            "updated_at": now,
        },
        "agent": {
            "model": model.get("model", ""),
            "provider": model.get("provider", ""),
            "reasoning_effort": model.get("reasoning_effort", ""),
            "role": "控制台主会话",
            "session_id": sid,
            "session_title": title,
            "framework": ("DeepSeek HARNESS (DSH) " + rev
                          + (" · 桌面共享内核" if kernel_mode == "desktop" else " · 随包回退内核")).strip(),
            "sessions": len(sessions),
            "roots": len(roots),
            "updated_at": now,
        },
        "goal": g,
        "goal_source": goal_source,
        "rounds": rounds,
        "links": links,
        "snapshot_source": "producer",
        "snapshot_at": now,
    }

    # note 只在「需要用户知道」时才给前端（正常情况不带 note，连接卡片不再出现灰字提示）
    notes = []
    if not online:
        notes.append("HARNESS :3080 当前未监听：以下来自本地配置与磁盘快照，拉起 HARNESS 后 60s 内自动刷新。")
    elif not bridge_ok:
        notes.append("HARNESS :3080 有进程监听，但桥接插件不可用（/quant/agents 无响应）："
                     "常见原因是错误 DSH_HOME / 非本项目实例占用端口，控制台会话与命令会失败；"
                     "请运行 launcher.py 或 restart_harness.ps1 让本项目 HARNESS 接管 :3080。")
    elif not sessions:
        notes.append("HARNESS 在线，但当前没有活动会话：在 :3080 打开/新建会话后自动展示明细。")
    if restart_pending:
        if running_mode not in ("", "unknown") and kernel_mode and running_mode != kernel_mode:
            notes.append("内核不一致：磁盘=%s，:3080 进程=%s；重启 HARNESS 后统一（控制页会自动重启）。"
                         % (kernel_mode, running_mode))
        else:
            notes.append("磁盘内核已更新到 %s %s（%s 安装），当前进程启动于 %s，仍在跑旧版；"
                         "重启 HARNESS 后生效（控制页会自动重启）。"
                         % (kernel_mode, rev, installed_at, running_since))
    if notes:
        snap["note"] = " ".join(notes)
    return snap


def write(snap=None):
    snap = snap or build()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(OUT))
    return snap


def build_and_write(**kw):
    """供 deck_server 调用：生成并落盘，返回快照 dict。"""
    return write(build(**kw))


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="生成/刷新 output/harness_state.json")
    ap.add_argument("--print", dest="do_print", action="store_true", help="只打印，不写文件")
    ap.add_argument("--goal", default=None, help="由 agent 写入「当前任务」")
    ap.add_argument("--phase", default=None, help="由 agent 写入「阶段」")
    ap.add_argument("--add-round", nargs=2, metavar=("TITLE", "DETAIL"), default=None,
                    help="追加一轮自主推进记录")
    a = ap.parse_args(argv)
    snap = build(goal=a.goal, phase=a.phase, add_round=a.add_round)
    if a.do_print:
        print(json.dumps(snap, ensure_ascii=False, indent=2))
        return 0
    write(snap)
    sys.stdout.write(
        "harness_state.json → %s | online=%s sessions=%s model=%s goal_source=%s\n"
        % (OUT, snap["harness"]["online"], snap["agent"]["sessions"],
           snap["agent"]["model"] or "-", snap["goal_source"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
