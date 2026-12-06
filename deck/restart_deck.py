# -*- coding: utf-8 -*-
r"""deck/restart_deck.py — Deck（:8787）的**单一重启入口 + 代码新鲜度自检**。

■ 解决什么
  在本机开发时，改了 `deck/*.py` 或 `ui_v2/*.html` 后必须重启 8787 才生效；
  以前的做法是「手工找 PID → taskkill /F → 跑 ensure_deck.py」，两个问题：
    1. **不知道到底要不要重启**（页面模板是每次请求读盘，Python 模块却不是）——
       经常改完页面以为生效了，其实跑的还是旧进程；
    2. 重启动作散落在临时命令里，容易杀错进程（本机同时有 deck_server / supervise /
       dev_auto 多个 python）。

  本脚本把这两件事做成一条命令，并且**只动 8787 的监听进程**（先校验命令行确实是
  `deck_server.py` 才动手），重启后走项目自带的 `deck/ensure_deck.py` 拉起（与
  DeckGuard 同一条自愈路径），最后等 `/` 返回 200 才算成功。

■ 用法
  # 只看要不要重启（CI/巡检用；STALE 退出码 1）
  .venv\Scripts\python.exe -X utf8 deck\restart_deck.py --check

  # 重启（会打印旧/新 PID 与耗时）
  .venv\Scripts\python.exe -X utf8 deck\restart_deck.py --restart

  # 机器可读
  ... --check --json
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE = Path(__file__).resolve().parent.parent
PORT = 8787
ENSURE = BASE / "deck" / "ensure_deck.py"

# 需要"改了就该重启"的路径（Python 模块 + 会被 import 的数据层）
WATCH = [
    "deck/*.py",
    "data/*.py",
    "ui_v2/**/*.html",
    "ui_v2/**/*.js",
    "ui_v2/**/*.css",
]
# 模板/静态资源是**每次请求读盘**的，改了不需要重启（只提示）
HOT_RELOAD = ("ui_v2/", "assets/")


def _port_pid(port: int = PORT) -> int:
    """取监听该端口的 PID（Windows）。取不到返回 0。"""
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True,
                             text=True, encoding="mbcs", errors="replace", timeout=15).stdout
    except Exception:                                     # noqa: BLE001
        return 0
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[1].endswith(f":{port}") and parts[3] == "LISTENING":
            try:
                return int(parts[4])
            except ValueError:
                continue
    return 0


def _proc_cmdline(pid: int) -> str:
    try:
        out = subprocess.run(["wmic", "process", "where", f"ProcessId={pid}",
                              "get", "CommandLine", "/value"],
                             capture_output=True, text=True, encoding="mbcs",
                             errors="replace", timeout=15).stdout
        for line in out.splitlines():
            if line.startswith("CommandLine="):
                return line.split("=", 1)[1].strip()
    except Exception:                                     # noqa: BLE001
        pass
    try:
        import subprocess as sp
        out = sp.run(["powershell", "-NoProfile", "-Command",
                      f"(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}').CommandLine"],
                     capture_output=True, text=True, timeout=20).stdout
        return out.strip()
    except Exception:                                     # noqa: BLE001
        return ""


def _proc_start(pid: int) -> Optional[float]:
    try:
        ps = ("(Get-CimInstance Win32_Process -Filter 'ProcessId=%d')"
              ".CreationDate.ToString('yyyy-MM-ddTHH:mm:ss')" % pid)
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                             capture_output=True, text=True, timeout=20).stdout.strip()
        if out:
            return datetime.strptime(out[:19], "%Y-%m-%dT%H:%M:%S").timestamp()
    except Exception:                                     # noqa: BLE001
        pass
    return None


def _http_ok(timeout: float = 5.0) -> bool:
    try:
        import urllib.request
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/", timeout=timeout) as r:
            return 200 <= r.status < 300
    except Exception:                                     # noqa: BLE001
        return False


def freshness() -> Dict[str, Any]:
    """进程启动时间 vs 关键文件最新 mtime。"""
    pid = _port_pid()
    res: Dict[str, Any] = {"port": PORT, "pid": pid, "listening": bool(pid),
                           "cmdline": _proc_cmdline(pid) if pid else "",
                           "start_ts": None, "newest": [], "stale": False,
                           "hot_reload_only": False}
    if not pid:
        res["stale"] = True
        res["reason"] = "端口无监听"
        return res
    if "deck_server.py" not in res["cmdline"]:
        res["stale"] = True
        res["reason"] = f"监听进程不是 deck_server.py：{res['cmdline'][:120]}"
        return res
    start = _proc_start(pid)
    res["start_ts"] = start
    if start is None:
        res["reason"] = "拿不到进程启动时间，无法判定"
        return res

    newest: List[Dict[str, Any]] = []
    for pat in WATCH:
        for p in BASE.glob(pat):
            if not p.is_file():
                continue
            try:
                m = p.stat().st_mtime
            except OSError:
                continue
            if m > start + 1:                    # 1s 容差（创建时间精度）
                rel = str(p.relative_to(BASE)).replace("\\", "/")
                newest.append({"file": rel, "mtime": datetime.fromtimestamp(m)
                               .strftime("%Y-%m-%d %H:%M:%S"), "mtime_ts": m,
                               "hot": rel.startswith(HOT_RELOAD)})
    newest.sort(key=lambda x: -x["mtime_ts"])
    res["newest"] = newest[:12]
    py_stale = [x for x in newest if not x["hot"]]
    res["stale"] = bool(py_stale)
    res["hot_reload_only"] = bool(newest) and not py_stale
    if res["stale"]:
        res["reason"] = f"{len(py_stale)} 个 Python 模块比进程新，需重启"
    elif newest:
        res["reason"] = "只有页面/静态资源更新（每次请求读盘，无需重启）"
    else:
        res["reason"] = "进程已是最新代码"
    return res


def restart(wait_s: float = 90.0) -> Dict[str, Any]:
    old = freshness()
    out: Dict[str, Any] = {"before": {k: old.get(k) for k in ("pid", "stale", "reason")}}
    pid = old.get("pid") or 0
    if not pid:
        out["note"] = "端口本来就没监听，直接拉起"
    else:
        if "deck_server.py" not in (old.get("cmdline") or ""):
            out["ok"] = False
            out["error"] = f"拒绝操作：监听进程不是 deck_server.py（{str(old.get('cmdline'))[:160]}）"
            return out
        t0 = time.time()
        r = subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True,
                           text=True, encoding="mbcs", errors="replace")
        out["kill_rc"] = r.returncode
        out["kill_out"] = (r.stdout or r.stderr or "").strip()[:120]
        # 等端口释放
        for _ in range(20):
            time.sleep(0.25)
            if not _port_pid():
                break
        out["port_released_s"] = round(time.time() - t0, 2)

    t1 = time.time()
    py = sys.executable
    r2 = subprocess.run([py, "-X", "utf8", str(ENSURE), "--no-side", "--no-etf"],
                        cwd=str(BASE), capture_output=True, text=True,
                        encoding="utf-8", errors="replace")
    out["ensure_rc"] = r2.returncode
    out["ensure_out"] = ((r2.stdout or "") + (r2.stderr or "")).strip()[-300:]
    ok = False
    for _ in range(int(wait_s * 2)):
        if _port_pid() and _http_ok(3.0):
            ok = True
            break
        time.sleep(0.5)
    out["ok"] = ok
    out["elapsed_s"] = round(time.time() - t1, 2)
    out["after_pid"] = _port_pid()
    return out


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Deck 8787 重启与代码新鲜度自检")
    ap.add_argument("--check", action="store_true", help="只检查（STALE 时退出码 1）")
    ap.add_argument("--restart", action="store_true", help="重启并等就绪")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    if a.restart:
        out = restart()
        code = 0 if out.get("ok") else 1
    elif a.check:
        out = freshness()
        code = 1 if out.get("stale") else 0
    else:
        out = freshness()
        code = 0
    if a.json:
        print(json.dumps(out, ensure_ascii=False, indent=1))
    else:
        for k in ("listening", "pid", "stale", "reason", "after_pid", "elapsed_s"):
            if k in out:
                print(f"{k:12s} {out[k]}")
        for x in out.get("newest") or []:
            print(f"  {'[hot]' if x.get('hot') else '     '} {x['mtime']}  {x['file']}")
        if out.get("error"):
            print("ERROR:", out["error"])
    return code


if __name__ == "__main__":
    sys.exit(main())
