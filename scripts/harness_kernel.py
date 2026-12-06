# -*- coding: utf-8 -*-
"""scripts/harness_kernel.py — DSH 内核解析器（桌面共享优先，随包回退）。

背景
----
DSHQuant 过去把 `@deepseek-ai/dsh` 整包复制进 `harness/node_modules`（0.2.0-rc.2），
与桌面版 DeepSeek Harness（`D:\\deepseekharness\\resources\\app.asar`，0.2.2-rc.5）
各跑一份。桌面版升级后，:3080 仍是旧内核，控制页与桌面能力长期分叉。

本模块把「用哪套内核」变成一个可复算的事实：
  1. 优先发现**本机桌面版 DeepSeek Harness**（运行进程 → 注册表 → 常见安装目录）；
  2. 直接读取桌面版 `resources/app.asar` 内的 `@deepseek-ai/dsh/package.json` 版本，
     不需要解包、不复制 200MB；
  3. 用桌面版 Electron 以 `ELECTRON_RUN_AS_NODE=1` 启动同一 CLI 包，DSH_HOME 仍指向
     `harness/home`（量化 profile / 桥接插件 / 会话都保留）；
  4. 桌面版缺失时才回退到随包 `harness/node_modules`（离线兜底）。

同步语义
--------
* 桌面版更新会替换 `app.asar` ⇒ 其 mtime 变化；`ensure_harness.py` 比较
  「磁盘内核安装时间 > :3080 进程启动时间」即判定 `restart_pending` 并重启，
  重启后又从新 `app.asar` 加载 ⇒ 始终跟随桌面版最新内核。
* 不复制、不安装、不改桌面版文件；只读 asar 头部（8+header 字节）。

CLI
---
  python -X utf8 scripts/harness_kernel.py --json          # 当前解析结果
  python -X utf8 scripts/harness_kernel.py --write-state   # 写 harness/home/kernel_state.json
  python -X utf8 scripts/harness_kernel.py --check         # 0=桌面共享；1=随包回退；2=缺失

环境变量
--------
  DSQ_HARNESS_KERNEL=auto|desktop|bundled   # 强制选择（测试/排障）
  DSH_DESKTOP_DIR=<dir>                     # 桌面版安装根目录
  DSH_DESKTOP_EXE=<exe>                     # 桌面版可执行文件
"""
from __future__ import annotations

import json
import os
import re
import shutil
import struct
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
HARNESS = BASE / "harness"
HOME = HARNESS / "home"
STATE = HOME / "kernel_state.json"
PORT = 3080
CLI_REL = "dsh/node_modules/@deepseek-ai/dsh"
PROC_NAMES = ("deepseek harness.exe", "dsh desktop.exe", "deepseek-harness.exe")
# 桥接插件实际验证过的内核版本；桌面版升级到其它版本仍会启动（用户要"始终最新"），
# 但会在控制页/守护日志标注"未验证"，提醒重跑 validation/test_harness_kernel.py。
TESTED_VERSIONS = ("0.2.2-rc.5",)


# --------------------------------------------------------------------------- asar
def _asar_header(asar: Path) -> tuple[dict, int] | None:
    """读取 asar 头部，返回 (JSON, 数据区起始偏移)。只读头部，不解包。"""
    try:
        with open(asar, "rb") as f:
            first = f.read(4)
            if len(first) < 4 or struct.unpack("<I", first)[0] != 4:
                return None
            total, _payload, json_len = struct.unpack("<III", f.read(12))
            if json_len <= 0 or json_len > 64 * 1024 * 1024:
                return None
            f.seek(16)
            raw = f.read(json_len)
            if len(raw) != json_len:
                return None
            return json.loads(raw.decode("utf-8", "replace")), 8 + total
    except Exception:
        return None


def _asar_node(header: dict, inner: str):
    node = header
    for part in str(inner).replace("\\", "/").split("/"):
        if not part:
            continue
        files = node.get("files") if isinstance(node, dict) else None
        if not isinstance(files, dict) or part not in files:
            return None
        node = files[part]
    return node


def asar_exists(asar: Path, inner: str) -> bool:
    h = _asar_header(asar)
    return bool(h and _asar_node(h[0], inner))


def asar_read_bytes(asar: Path, inner: str) -> bytes | None:
    """读取 asar 内的一个**未 unpack** 文件。"""
    h = _asar_header(asar)
    if not h:
        return None
    header, base = h
    node = _asar_node(header, inner)
    if not isinstance(node, dict) or node.get("unpacked"):
        return None
    try:
        offset = int(node.get("offset"))
        size = int(node.get("size"))
        with open(asar, "rb") as f:
            f.seek(base + offset)
            raw = f.read(size)
        return raw if len(raw) == size else None
    except Exception:
        return None


def asar_read_json(asar: Path, inner: str):
    raw = asar_read_bytes(asar, inner)
    if raw is None:
        return None
    try:
        return json.loads(raw.decode("utf-8", "replace"))
    except Exception:
        return None


# --------------------------------------------------------------------------- 桌面版发现
def _registry_candidates() -> list[Path]:
    try:
        import winreg
    except Exception:
        return []
    out: list[Path] = []
    keys = [
        (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    wanted = ("deepseek harness", "dsh desktop", "deepseek-harness")
    for hive, sub in keys:
        try:
            with winreg.OpenKey(hive, sub) as root:
                for idx in range(winreg.QueryInfoKey(root)[0]):
                    try:
                        with winreg.OpenKey(root, winreg.EnumKey(root, idx)) as sk:
                            def val(name):
                                try:
                                    return str(winreg.QueryValueEx(sk, name)[0] or "")
                                except Exception:
                                    return ""
                            display = val("DisplayName")
                            if not any(w in display.lower() for w in wanted):
                                continue
                            loc = val("InstallLocation")
                            icon = val("DisplayIcon")
                            if loc:
                                out.append(Path(loc))
                            if icon:
                                out.append(Path(icon.split(",")[0].strip().strip('"')))
                    except Exception:
                        continue
        except Exception:
            continue
    return out


def _running_desktop_exes() -> list[Path]:
    out: list[Path] = []
    try:
        import psutil
    except Exception:
        return out
    for p in psutil.process_iter(["name", "exe"]):
        try:
            name = str(p.info.get("name") or "").lower()
            exe = p.info.get("exe")
            if not exe or name not in PROC_NAMES:
                continue
            # 只认主进程/宿主：排除 --type=renderer 等子进程（同 exe 也无妨，去重）
            out.append(Path(exe))
        except Exception:
            continue
    return out


def _install_dirs_from_exe(exe: Path) -> list[Path]:
    """从可执行文件反推安装根目录（exe 在根目录，resources 在根目录下）。"""
    try:
        exe = exe.resolve()
    except Exception:
        return []
    out = [exe.parent]
    # 兼容 DSH Desktop 的 resources/app/node_modules/node/bin/node.exe 布局
    p = exe.parent
    for _ in range(6):
        out.append(p)
        if (p / "resources" / "app.asar").exists():
            break
        p = p.parent
    return out


def _known_install_dirs() -> list[Path]:
    out: list[Path] = []
    for env in ("DSH_DESKTOP_DIR", "DSH_DESKTOP_EXE"):
        v = os.environ.get(env)
        if not v:
            continue
        p = Path(v)
        out.extend([p] if p.is_dir() else _install_dirs_from_exe(p))
    out.extend(_running_desktop_exes())
    out.extend(_registry_candidates())
    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    program = os.environ.get("ProgramFiles") or r"C:\Program Files"
    program86 = os.environ.get("ProgramFiles(x86)") or r"C:\Program Files (x86)"
    for raw in (
        r"D:\deepseekharness",
        str(Path(local) / "Programs" / "DeepSeek Harness"),
        str(Path(local) / "Programs" / "DSH Desktop"),
        str(Path(program) / "DeepSeek Harness"),
        str(Path(program) / "DSH Desktop"),
        str(Path(program86) / "DeepSeek Harness"),
        str(Path(program86) / "DSH Desktop"),
    ):
        out.append(Path(raw))
    return out


def _exe_in(root: Path) -> Path | None:
    if root.is_file() and root.suffix.lower() == ".exe":
        return root
    for name in ("DeepSeek Harness.exe", "DSH Desktop.exe", "DeepSeek-Harness.exe"):
        p = root / name
        try:
            if p.is_file():
                return p
        except Exception:
            continue
    return None


def _desktop_info(root: Path, exe: Path) -> dict | None:
    try:
        asar = root / "resources" / "app.asar"
        if not asar.is_file():
            return None
        pkg = asar_read_json(asar, CLI_REL + "/package.json")
        if not isinstance(pkg, dict) or not pkg.get("version"):
            return None
        bin_rel = CLI_REL + "/lib/bin.js"
        if not asar_exists(asar, bin_rel):
            return None
        mtime = asar.stat().st_mtime
        return {
            "mode": "desktop",
            "version": str(pkg.get("version")),
            "source": "desktop-app.asar",
            "desktop_root": str(root),
            "exe": str(exe),
            "bin": str(asar / bin_rel.replace("/", os.sep)),
            "asar": str(asar),
            "installed_epoch": mtime,
            "installed_at": _fmt(mtime),
            "node": str(exe),
            "shared": True,
        }
    except Exception:
        return None


def desktop_kernel() -> dict | None:
    seen = set()
    candidates: list[Path] = []
    for cand in _known_install_dirs():
        try:
            if cand.is_file():
                candidates.extend(_install_dirs_from_exe(cand))
            else:
                candidates.append(cand)
        except Exception:
            continue
    for cand in candidates:
        try:
            root = cand.resolve()
        except Exception:
            continue
        if str(root).lower() in seen:
            continue
        seen.add(str(root).lower())
        exe = _exe_in(root)
        if not exe:
            continue
        info = _desktop_info(root, exe)
        if info is None:
            info = _desktop_info(exe.parent, exe)
        if info:
            return info
    return None


# --------------------------------------------------------------------------- 随包回退
def bundled_kernel() -> dict | None:
    pkg_path = HARNESS / "node_modules" / "@deepseek-ai" / "dsh" / "package.json"
    pkg = _read_json(pkg_path)
    if not isinstance(pkg, dict) or not pkg.get("version"):
        return None
    bin_path = HARNESS / "node_modules" / "@deepseek-ai" / "dsh" / "lib" / "bin.js"
    if not bin_path.is_file():
        return None
    node = None
    for cand in (BASE / "runtime" / "node" / "node.exe",
                 HARNESS / "runtime" / "node" / "node.exe",
                 Path(os.environ.get("DSH_NODE_EXECUTABLE") or "")):
        try:
            if cand and cand.is_file():
                node = cand
                break
        except Exception:
            continue
    if node is None:
        which = shutil.which("node")
        node = Path(which) if which else None
    if node is None:
        return None
    mtime = pkg_path.stat().st_mtime
    return {
        "mode": "bundled",
        "version": str(pkg.get("version")),
        "source": "harness/node_modules",
        "desktop_root": "",
        "exe": str(node),
        "bin": str(bin_path),
        "asar": "",
        "installed_epoch": mtime,
        "installed_at": _fmt(mtime),
        "node": str(node),
        "shared": False,
    }


# --------------------------------------------------------------------------- 公共 API
def _read_json(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def _fmt(epoch) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(epoch)))
    except Exception:
        return ""


def kernel_info() -> dict:
    """解析当前应使用的 DSH 内核。返回键稳定的 dict（缺失也有 mode=missing）。"""
    forced = (os.environ.get("DSQ_HARNESS_KERNEL") or "auto").strip().lower()
    if forced not in ("auto", "desktop", "bundled"):
        forced = "auto"
    info = None
    if forced in ("auto", "desktop"):
        info = desktop_kernel()
    if info is None and forced != "desktop":
        info = bundled_kernel()
    if info is None:
        info = {
            "mode": "missing", "version": "", "source": "", "desktop_root": "",
            "exe": "", "bin": "", "asar": "", "installed_epoch": 0,
            "installed_at": "", "node": "", "shared": False,
        }
    info = dict(info)
    info["schema"] = 1
    info["resolved_at"] = _fmt(time.time())
    info["forced"] = forced
    info["compat"] = ("tested" if info.get("version") in TESTED_VERSIONS
                      else ("untested" if info.get("version") else "unknown"))
    return info


def launch_spec(info: dict | None = None) -> dict:
    """返回 subprocess 启动规格（argv/env/cwd/log）。"""
    ki = info or kernel_info()
    if ki.get("mode") == "missing" or not ki.get("exe") or not ki.get("bin"):
        raise RuntimeError("no usable DSH kernel (desktop app.asar or bundled harness/node_modules)")
    env = dict(os.environ)
    env["DSH_HOME"] = str(HOME)
    env["ELECTRON_RUN_AS_NODE"] = "1"          # 桌面版 Electron 当 Node；随包 node 忽略
    env["DSQ_HARNESS_KERNEL_MODE"] = str(ki.get("mode"))
    env["DSQ_HARNESS_KERNEL_VERSION"] = str(ki.get("version"))
    env["DSQ_HARNESS_KERNEL_SOURCE"] = str(ki.get("source"))
    return {
        "argv": [ki["exe"], ki["bin"], "web", "--no-open", "--host", "127.0.0.1"],
        "env": env,
        "cwd": str(HARNESS),
        "log": str(HOME / "web-gui.log"),
        "kernel": ki,
    }


def pid_on_port(port: int = PORT) -> int:
    try:
        import psutil
        for c in psutil.net_connections(kind="tcp"):
            la = getattr(c, "laddr", None)
            if la and la.port == port and c.status == "LISTEN" and c.pid:
                return int(c.pid)
    except Exception:
        pass
    try:
        out = subprocess.run(["netstat", "-ano"], capture_output=True, text=True,
                             encoding="gbk", errors="replace", timeout=8).stdout or ""
        for line in out.splitlines():
            if re.search(r":%d(?:\s|$)" % port, line) and "LISTENING" in line.upper():
                m = re.search(r"(\d+)\s*$", line.strip())
                if m and m.group(1) != "0":
                    return int(m.group(1))
    except Exception:
        pass
    return 0


def running_info(pid: int | None = None) -> dict:
    """探测 :3080 正在运行的内核（模式/启动时间/命令行）。取不到返回空 dict。"""
    pid = int(pid or pid_on_port())
    if pid <= 0:
        return {}
    out = {"pid": pid}
    try:
        import psutil
        p = psutil.Process(pid)
        out["exe"] = p.exe()
        out["started_epoch"] = p.create_time()
        out["started_at"] = _fmt(p.create_time())
        cmd = p.cmdline()
        out["cmdline"] = " ".join(cmd)
        low = out["cmdline"].lower()
        if "app.asar" in low:
            out["mode"] = "desktop"
        elif "harness" + os.sep + "node_modules" + os.sep + "@deepseek-ai" + os.sep + "dsh" in low \
                or "harness/node_modules/@deepseek-ai/dsh" in low:
            out["mode"] = "bundled"
        else:
            out["mode"] = "unknown"
    except Exception:
        pass
    return out


def sync_state() -> dict:
    ki = kernel_info()
    run = running_info()
    state = {
        "schema": 1,
        "generated_at": _fmt(time.time()),
        "kernel": ki,
        "running": run,
        "restart_pending": bool(
            ki.get("installed_epoch") and run.get("started_epoch")
            and float(ki["installed_epoch"]) > float(run["started_epoch"])
        ) or bool(run.get("mode") and run["mode"] != "unknown" and run["mode"] != ki.get("mode")),
    }
    try:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass
    return state


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--write-state" in argv:
        print(json.dumps(sync_state(), ensure_ascii=False, indent=2))
        return 0
    if "--json" in argv:
        print(json.dumps(kernel_info(), ensure_ascii=False, indent=2))
        return 0
    if "--check" in argv:
        ki = kernel_info()
        print(json.dumps(ki, ensure_ascii=False))
        return 0 if ki.get("mode") == "desktop" else (1 if ki.get("mode") == "bundled" else 2)
    ki = kernel_info()
    print("mode    : %s" % ki.get("mode"))
    print("version : %s" % (ki.get("version") or "?"))
    print("source  : %s" % (ki.get("source") or "?"))
    print("exe     : %s" % (ki.get("exe") or "?"))
    print("bin     : %s" % (ki.get("bin") or "?"))
    print("shared  : %s" % ki.get("shared"))
    return 0 if ki.get("mode") != "missing" else 2


if __name__ == "__main__":
    sys.exit(main())
