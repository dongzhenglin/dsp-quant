# -*- coding: utf-8 -*-
"""scripts/ensure_harness.py — HARNESS :3080 守护：**运行时版本一致性 + 完整 GUI 可用性**。

为什么需要它（2026-10-05 真实事故）
----------------------------------
DSH 运行时在磁盘上升级到 0.2.0-rc.2（21:09:42 安装），但 :3080 的进程没有重启 ⇒ **混合态**：
页面外壳来自磁盘（新版 `index-5SrrfWpU.js`）、客户端插件图来自内存里的旧进程（`__DSH_BOOT__` 55 条，
新版为 68 条）⇒ 应用挂不起来 ⇒ **打开完整 GUI 整页空白**。
而当时所有老探针都是绿的：端口在听 ✅ / `/quant/agents` 200 ✅ / 有 pid ✅ —— 没人发现。

本守护补的就是这三条：
  1. :3080 没监听 或 桥接 `/quant/agents` 不可用   → 重启
  2. 磁盘运行时比运行进程新（`restart_pending`）    → 重启（升级后必须重启才生效）
  3. GUI 体检失败（`/plugins/??…client.js` 非 200） → 重启（自愈；连续失败则停手改报警，不空转重启）

防抖与止损
----------
* 同一失败原因 10 分钟内最多触发一次重启（`DSQ_HARNESS_RESTART_COOLDOWN`，默认 600s）；
* 同一原因**连续两次**自愈后仍未恢复 ⇒ 停止重启并在 `logs/harness_gui_alert.txt` 留一条报警
  （避免"坏版本"把服务拖进无限重启循环）；
* `DSQ_HARNESS_NO_RESTART=1` ⇒ 只报结论不动服务；
* 所有结论写入 `logs/harness_ensure.log`。

调用方
------
`deck/ensure_deck.py`（计划任务 `LWQuant-DeckGuard` 每轮调用）会顺带调本脚本 ⇒ 无需新增计划任务。
手动用法：
  python -X utf8 scripts/ensure_harness.py           # 检查并按需自愈（默认 quick GUI 体检）
  python -X utf8 scripts/ensure_harness.py --check   # 只报结论，不动服务
  python -X utf8 scripts/ensure_harness.py --wait    # 自愈后阻塞等就绪（最多 150s）并复检
退出码：0=健康或已自愈 ｜ 1=异常且未自愈 ｜ 2=未检查（如 python 环境缺失）
"""
import argparse
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import harness_kernel as hk
except Exception:                                                   # noqa: BLE001
    hk = None

BASE = Path(__file__).resolve().parent.parent
HARNESS = BASE / "harness"
LOG = BASE / "logs" / "harness_ensure.log"
ALERT = BASE / "logs" / "harness_gui_alert.txt"
STATE = BASE / "logs" / "harness_ensure_state.json"
RESTART_PS1 = BASE / "scripts" / "restart_harness_3080.ps1"
PORT = 3080
COOLDOWN = float(os.environ.get("DSQ_HARNESS_RESTART_COOLDOWN", "600"))
NO_RESTART = os.environ.get("DSQ_HARNESS_NO_RESTART") == "1"


# ------------------------------------------------------------------ 基础探针
def _log(msg):
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def _port_listening(port=PORT, timeout=2.0):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def _http_status(url, timeout=6.0):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return int(getattr(r, "status", r.getcode()) or 0)
    except Exception:
        return 0


def gui_health():
    """复用 scripts/check_harness_gui.py 的 quick 体检（外壳/静态/引导批/桥接 + 混合态）。"""
    try:
        sys.path.insert(0, str(BASE / "scripts"))
        import check_harness_gui as gui
        token = gui.login(PORT, timeout=8.0)
        return gui.check(PORT, token, quick=True, timeout=8.0)
    except Exception as e:
        return {"ok": False, "verdict": "GUI 体检不可用：%s" % e, "checks": {},
                "error": True}


# ------------------------------------------------------------------ 状态/防抖
def _read_state():
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _write_state(st):
    try:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def _restart(reason, wait=False):
    """拉起 restart_harness_3080.ps1（独立进程，不占本守护的时限）。"""
    if NO_RESTART:
        _log("需要重启（%s）但 DSQ_HARNESS_NO_RESTART=1 ⇒ 只报警不动服务" % reason)
        return False
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        # ★2026-11-18 R369：重启进程必须脱离父进程作业 —— 原只 CREATE_NO_WINDOW，
        #   父进程（Deck 守护/ensure_harness）被超时杀掉时重启脚本会陪葬 ⇒ 3080 停在"已停未起"。
        if os.name == "nt":
            flags |= getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
        args = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(RESTART_PS1),
                "-DelaySeconds", "0"]
        if hk is not None:
            ki = hk.kernel_info()
            if ki.get("mode") in ("desktop", "bundled"):
                args += ["-KernelMode", str(ki.get("mode")),
                         "-KernelBin", str(ki.get("bin")),
                         "-KernelExe", str(ki.get("exe")),
                         "-KernelVersion", str(ki.get("version"))]
        if not wait:
            args.append("-SkipGuiCheck")
        subprocess.Popen(args, cwd=str(BASE), creationflags=flags,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        _log("已拉起重启（原因：%s；%s）" % (reason, "等待复检" if wait else "后台执行"))
        return True
    except Exception as e:
        _log("重启拉起失败：%s" % e)
        return False


def _wait_ready(seconds=150):
    end = time.time() + seconds
    while time.time() < end:
        if _port_listening() and 200 <= _http_status("http://127.0.0.1:%d/quant/agents" % PORT) < 300:
            return True
        time.sleep(3)
    return False


# ------------------------------------------------------------------ 主流程
def main(argv=None):
    ap = argparse.ArgumentParser(description="HARNESS :3080 运行时一致性 + GUI 可用性守护")
    ap.add_argument("--check", action="store_true", help="只报结论，绝不重启")
    ap.add_argument("--wait", action="store_true", help="自愈后阻塞等就绪并复检")
    ap.add_argument("--quiet", action="store_true", help="不打印，只写日志（供守护调用）")
    a = ap.parse_args(argv)

    problems = []
    ki = hk.kernel_info() if hk is not None else {}
    _log("内核解析：mode=%s version=%s source=%s compat=%s"
         % (ki.get("mode") or "?", ki.get("version") or "?", ki.get("source") or "?",
            ki.get("compat") or "unknown"))
    if hk is not None and ki.get("mode") == "missing":
        problems.append("无可用 DSH 内核（桌面 app.asar 与随包 node_modules 均不可用）")
    listening = _port_listening()
    bridge = 200 <= _http_status("http://127.0.0.1:%d/quant/agents" % PORT) < 300
    if not listening:
        problems.append("端口未监听")
    elif not bridge:
        problems.append("桥接 /quant/agents 不可用")

    # ★2026-11-21：端口未监听时不必再跑 GUI 体检（否则 login 会逐个试 web-gui.log 里的
    #   历史 token，实测可拖 3 分钟）。问题已经由上面的 listening 记录。
    if listening:
        rep = gui_health()
    else:
        rep = {"ok": False, "verdict": "端口未监听，跳过 GUI 体检", "checks": {}}
    ck = rep.get("checks") or {}
    rt = ck.get("runtime") or {}
    if rt.get("restart_pending"):
        problems.append("运行时升级后未重启（磁盘 %s / 进程 %s）"
                        % (rt.get("version", "?"), rt.get("running_since", "?")))
    plugin = ck.get("plugins") or {}
    if plugin and plugin.get("failed"):
        problems.append("客户端插件包 %d/%d 非 200（完整 GUI 必空白）"
                        % (len(plugin["failed"]), plugin["total"]))
    for bad in (ck.get("assets_failed") or []):
        problems.append("静态资源 %s HTTP %s" % (bad.get("path"), bad.get("status")))

    line = ("HARNESS 守护：%s" % ("、".join(problems) if problems else "健康（端口/桥接/GUI 体检全过）"))
    if problems:
        line += "｜GUI 体检：%s" % rep.get("verdict", "")
    _log(line)
    if not a.quiet:
        print(line)

    if not problems:
        st = _read_state()
        if st.get("fail_streak"):
            st["fail_streak"] = 0
            _write_state(st)
        return 0
    if a.check:
        return 1

    reason = "；".join(problems)
    st = _read_state()
    if st.get("reason") != reason:
        st = {"reason": reason, "fail_streak": 0, "last_restart_at": 0.0}
    now = time.time()
    if st.get("fail_streak", 0) >= 2:
        msg = "同一问题连续自愈 2 次仍未恢复，停止重启、需人工介入：%s" % reason
        _log(msg)
        try:
            ALERT.write_text("[%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg), encoding="utf-8")
        except Exception:
            pass
        if not a.quiet:
            print(msg)
        return 1
    if now - float(st.get("last_restart_at") or 0) < COOLDOWN:
        left = COOLDOWN - (now - float(st.get("last_restart_at") or 0))
        _log("处于重启冷却期（还剩 %.0fs），本轮不重复重启" % left)
        return 1

    launched = _restart(reason, wait=a.wait)
    st["fail_streak"] = int(st.get("fail_streak", 0)) + 1
    st["last_restart_at"] = now
    _write_state(st)
    if launched and a.wait:
        ok = _wait_ready()
        rep2 = gui_health()
        _log("等待复检：就绪=%s｜%s" % (ok, rep2.get("verdict", "")))
        if not a.quiet:
            print("等待复检：就绪=%s｜%s" % (ok, rep2.get("verdict", "")))
        return 0 if (ok and rep2.get("ok")) else 1
    return 0 if launched else 1


if __name__ == "__main__":
    sys.exit(main())
