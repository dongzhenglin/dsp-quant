# -*- coding: utf-8 -*-
"""QuantDeck 启动器：一键启动 量化 Deck（:8787）+ DeepSeek HARNESS（:3080）。

行为：
  - 数据目录：环境变量 LWQUANT_CACHE_DIR > EXE/仓库 同级 data/
  - HARNESS：若存在 harness/ 运行时且系统有 Node.js → 自动启动（DSH_HOME=harness/home）
    · 首次使用：把 harness/home/.credentials.yaml.example 复制为 .credentials.yaml
      并填入 DeepSeek API Key（先接 AI 的 API，AI 会协助你接入其余数据源 API）
    · 没有 Node.js 时跳过 HARNESS（量化系统照常运行）
  - 浏览器：自动打开 量化门户 http://127.0.0.1:8787（HARNESS GUI 为 3080，可手动打开）
"""
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path


def base_dir() -> Path:
    if getattr(sys, "frozen", False):          # PyInstaller 打包后
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent     # 源码运行：仓库根


def _kernel_info():
    """解析当前应使用的 DSH 内核（桌面共享优先 / 随包回退）。

    2026-11-21：控制—Deepharness 不再固定跑 harness/node_modules 的 0.2.0；
    由 scripts/harness_kernel.py 发现桌面版 app.asar 并用它的 CLI 包启动。
    """
    try:
        import sys as _sys
        _sys.path.insert(0, str(base_dir() / "scripts"))
        import harness_kernel
        return harness_kernel.kernel_info()
    except Exception:
        return None


def _builtin_python():
    """优先使用发布包内置便携 Python（runtime/python 或 portable-py）"""
    for c in (base_dir() / "runtime" / "python" / "python.exe",
              base_dir() / "portable-py" / "Scripts" / "python.exe"):
        if c.exists():
            return c
    return None


def _port_in_use(port: int) -> bool:
    """127.0.0.1:port 是否已被占用（避免重复拉起 HARNESS）。"""
    import socket
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.6)
            return s.connect_ex(("127.0.0.1", port)) == 0
    except Exception:
        return False


def _builtin_node():
    """优先发布包内置 Node，其次 DSH Desktop 自带 Node，最后交给 PATH。

    全新安装的机器上 node 通常不在 PATH 里；若不回退到 DSH Desktop 自带运行时，
    launcher 会静默跳过 HARNESS，控制页对话框就永远没反应。
    注意：DSH Desktop 的 node.cmd 只是包装脚本，Popen 不能直接执行 .cmd，
    这里会解析出它真正调用的 node.exe。"""
    cands = [base_dir() / "runtime" / "node" / "node.exe",
             base_dir() / "portable-node" / "node.exe"]
    appdata = os.environ.get("APPDATA")
    if appdata:
        bin_dir = Path(appdata) / "dsh-desktop" / "harness" / ".desktop-bin"
        cmd = bin_dir / "node.cmd"
        if cmd.exists():
            try:
                text = cmd.read_text(encoding="utf-8", errors="ignore")
                m = re.search(r'"([^"]*node\.exe)"', text, re.I)
                if m:
                    cands.append(Path(m.group(1)))
            except Exception:
                pass
        cands.append(bin_dir / "node.exe")
    progfiles = os.environ.get("ProgramFiles", r"C:\Program Files")
    localapp = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    cands += [
        Path(progfiles) / "DSH Desktop" / "resources" / "app" / "node_modules" / "node" / "bin" / "node.exe",
        Path(localapp) / "Programs" / "DSH Desktop" / "resources" / "app" / "node_modules" / "node" / "bin" / "node.exe",
    ]
    for c in cands:
        try:
            if c.exists() and c.suffix.lower() == ".exe":
                return c
        except Exception:
            continue
    which = shutil.which("node")
    return Path(which) if which else None


def _bridge_ok(port: int = 3080, timeout: float = 2.5) -> bool:
    """HARNESS 桥接插件是否就绪（:3080/quant/agents 返回 2xx）。

    仅「端口有人监听」不足以说明是本项目 HARNESS：DSH Desktop / 默认 DSH_HOME
    的实例也会占用 :3080，但它们没有 dsq-quant-bridge 插件 
    控制台会话、命令、运行过程流全部 404（表现为技能/预设丢失、锁死、命令错位）。"""
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/quant/agents", timeout=timeout) as r:
            return 200 <= int(getattr(r, "status", r.getcode()) or 0) < 300
    except Exception:
        return False


def _pid_on_port(port: int = 3080):
    try:
        out = subprocess.run(["netstat", "-ano"], capture_output=True, text=True,
                             errors="ignore", timeout=8).stdout
    except Exception:
        return None
    for line in out.splitlines():
        # ★端口必须整段匹配：`":3080" in line` 会命中 ":30800" 等相邻端口 → 杀错进程
        if re.search(rf":{port}(?:\s|$)", line) and "LISTENING" in line.upper():
            m = re.search(r"(\d+)\s*$", line.strip())
            if m:
                try:
                    return int(m.group(1))
                except Exception:
                    return None
    return None


def _is_desktop_app(pid) -> bool:
    """pid 是否是桌面版 DeepSeek Harness 主进程（同一内核，但 DSH_HOME 不同）。

    2026-11-21 统一内核后，:3080 可能被桌面版实例占用。桌面版是业主的主 GUI，
    绝不能被 launcher 当「错误实例」杀掉；只报告端口冲突。
    """
    if not pid:
        return False
    try:
        import psutil
        p = psutil.Process(int(pid))
        exe = (p.exe() or "").lower()
        cmd = " ".join(p.cmdline() or []).lower()
        return ("deepseek harness" in exe or "dsh desktop" in exe) and (
            "dsh-desktop-host" in cmd or "app.asar" in cmd or "--expose-internals" in cmd)
    except Exception:
        return False


def _kill_pid(pid) -> bool:
    if not pid:
        return False
    for cmd in (["taskkill", "/PID", str(pid), "/T", "/F"],
                ["taskkill", "/F", "/PID", str(pid)]):
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, errors="ignore", timeout=15)
            if r.returncode == 0:
                return True
        except Exception:
            continue
    return False


def _free_foreign_harness(port: int = 3080) -> bool:
    """端口被「没有桥接插件」的实例占用时尝试接管（停旧实例 + 等端口释放）。

    注意：若端口确实被占用却查不到 PID，绝不能当成「空闲」去再起一个实例
    那会变成 EADDRINUSE 空转 / 双实例抢端口。此时保守返回 False。"""
    pid = _pid_on_port(port)
    if not pid:
        if _port_in_use(port):
            print(f"[QuantDeck] :{port} 被占用但无法识别占用进程（netstat 不可用？），"
                  "拒绝再起第二个实例")
            return False
        return True
    if _is_desktop_app(pid):
        print(f"[QuantDeck] :{port} 被**桌面版 DeepSeek Harness**（pid={pid}）占用；"
              "它与本项目共用同一内核，但 DSH_HOME 不同（无 dsq-quant-bridge）。"
              "为避免关闭业主桌面 GUI，本启动器不杀该进程；请关闭桌面版或改用其它端口。")
        return False
    print(f"[QuantDeck] :{port} 被 pid={pid} 占用但桥接插件不可用"
          "（可能是错误 DSH_HOME / 非本项目 HARNESS），尝试接管")
    _kill_pid(pid)
    for _ in range(40):
        if not _port_in_use(port):
            print(f"[QuantDeck] 已释放 :{port}")
            return True
        time.sleep(0.5)
    return not _port_in_use(port)


def _ensure_repo_python():
    """★源码/克隆环境统一用仓库自带 Python。
    系统 Python 常缺 numpy/pandas  页面大量接口 500；发布包/EXE 无 .venv 时
    repo_python() 回退自身，不触发；已切换过则不再重入（防死循环）。"""
    if getattr(sys, "frozen", False) or os.environ.get("DSQ_LAUNCHER_REEXEC") == "1":
        return
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from data.py_runtime import repo_python
        want = repo_python()
    except Exception:
        return
    try:
        if Path(want).resolve() == Path(sys.executable).resolve():
            return
    except Exception:
        return
    os.environ["DSQ_LAUNCHER_REEXEC"] = "1"
    print(f"[QuantDeck] 当前解释器非仓库环境，自动切换到仓库 Python: {want}")
    try:
        os.execv(want, [want, str(Path(__file__).resolve())] + sys.argv[1:])
    except Exception as e:
        print(f"[QuantDeck] 切换失败（{e}），继续使用当前 Python")


def start_harness(base: Path, timeout: float = 0.0):
    """启动 DeepSeek HARNESS（harness/ 存在、Node.js 可用时）。返回进程或 None。

    加固（2026-09-15）：
      1. 复用前先验证桥接插件 /quant/agents，避免复用一个「没有 dsq-quant-bridge」的
         错误实例（DSH Desktop / 默认 DSH_HOME）那会让控制台整体不可用。
      2. 端口被错误实例占用时先接管，再启动本项目 HARNESS（DSH_HOME=harness/home）。
      3. 启动后异步验证桥接插件真的就绪；未就绪时明确告警，不再「假装在线」。
    ★2026-11-17：等待上限从 60s 提到 **300s**（可用 `LWQUANT_HARNESS_WAIT_S` 覆盖）。
      实测本机（仓库在华为云盘目录）node 冷启动要 **150s 左右**才 bind :3080：
      60s 一到就打「:3080 已监听但 /quant/agents 不可用 → 可能跑在错误的 DSH_HOME」，
      误导排查（实际是本项目 HARNESS 还在加载插件，再等一分多钟就 200 了）。
      并且失败时先看**占用端口的进程是不是本项目的 node**，是则说「还在启动/加载慢」，
      只有确认是外来实例才说「DSH_HOME 不对」。
    """
    if not timeout:
        try:
            timeout = float(os.environ.get("LWQUANT_HARNESS_WAIT_S") or 300)
        except Exception:                                          # noqa: BLE001
            timeout = 300.0
    harness_root = base / "harness"
    # ★2026-11-21 统一内核：桌面版 app.asar 优先（随桌面版更新自动同步）；
    # 桌面版缺失才回退 harness/node_modules。
    ki = _kernel_info() or {}
    mode = str(ki.get("mode") or "")
    version = str(ki.get("version") or "")
    if mode in ("desktop", "bundled") and ki.get("exe") and ki.get("bin"):
        node = Path(ki["exe"])
        dsh_bin = Path(ki["bin"])
        if mode == "desktop":
            print(f"[QuantDeck] 内核：桌面共享 DSH {version}（{ki.get('asar')}）")
        else:
            print(f"[QuantDeck] 内核：随包回退 DSH {version}（桌面版未发现）")
    else:
        node = _builtin_node()
        dsh_bin = harness_root / "node_modules" / "@deepseek-ai" / "dsh" / "lib" / "bin.js"
        mode, version = "bundled", ""
        print("[QuantDeck] 内核：随包回退（scripts/harness_kernel.py 不可用）")
    if not node:
        print("[QuantDeck] 未检测到 Node.js / 桌面版  HARNESS 对话功能跳过（量化系统照常运行）")
        return None
    if mode == "bundled" and not dsh_bin.exists():
        print("[QuantDeck] harness 运行时缺失  请先运行 harness/install.cmd 安装 HARNESS")
        return None

    if _bridge_ok():
        print("[QuantDeck] HARNESS 桥接插件已就绪（:3080）复用现有实例，不重复启动")
        return None

    if _port_in_use(3080) and not _free_foreign_harness(3080):
        print("[QuantDeck] :3080 被其它程序占用且无法释放  跳过 HARNESS 启动；"
              "请手动结束占用进程（netstat -ano | findstr :3080）后重试")
        return None

    cred = harness_root / "home" / ".credentials.yaml"
    if not cred.exists():
        print("[QuantDeck] HARNESS 未配置 API Key：把 harness/home/.credentials.yaml.example "
              "复制为 .credentials.yaml 并填入 DeepSeek API Key（见 docs/HARNESS接入.md）")
    env = dict(os.environ)
    env["DSH_HOME"] = str(harness_root / "home")
    env.setdefault("ELECTRON_RUN_AS_NODE", "1")
    env["DSQ_HARNESS_KERNEL_MODE"] = mode
    env["DSQ_HARNESS_KERNEL_VERSION"] = version
    print(f"[QuantDeck] 启动 DeepSeek HARNESS（DSH_HOME={env['DSH_HOME']}）")
    log_file = None
    try:
        log_path = harness_root / "home" / "web-gui.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_file = open(log_path, "ab", buffering=0)
        proc = subprocess.Popen([str(node), str(dsh_bin), "web", "--no-open", "--host", "127.0.0.1"],
                                cwd=str(harness_root), env=env,
                                stdout=log_file, stderr=subprocess.STDOUT)
        print(f"[QuantDeck] HARNESS 启动中：{node} {dsh_bin} web --no-open")
    except Exception as e:
        print(f"[QuantDeck] HARNESS 启动失败: {e}")
        if log_file is not None:            # 启动失败不能漏关日志句柄（否则锁住 web-gui.log）
            try:
                log_file.close()
            except Exception:
                pass
        return None

    def _verify():
        deadline = time.time() + timeout
        t0 = time.time()
        while time.time() < deadline:
            if _bridge_ok(timeout=2.0):
                print("[QuantDeck] HARNESS 桥接插件就绪：:3080/quant/agents"
                      + ("（等待 %.0fs）" % (time.time() - t0) if time.time() - t0 > 5 else ""))
                return
            if proc.poll() is not None:
                print(f"[QuantDeck] HARNESS 进程已退出（exit={proc.returncode}），"
                      f"详见 {harness_root / 'home' / 'web-gui.log'}"
                      f" 与 {harness_root / 'home' / 'restart-3080-node.err.log'}")
                return
            time.sleep(2.0)
        # ★超时后再看是谁占着 :3080：本项目 node → "还在启动/加载慢"；外来实例 → "DSH_HOME 不对"
        _pid = _pid_on_port(3080)
        _mine = False
        if _pid:
            try:
                _cl = (subprocess.run(["wmic", "process", "where", "ProcessId=%d" % int(_pid),
                                       "get", "CommandLine", "/format:list"],
                                      capture_output=True, text=True, errors="ignore",
                                      timeout=10).stdout or "")
                _low = _cl.lower()
                _mine = ("harness\\node_modules\\@deepseek-ai\\dsh" in _low
                         or "harness/node_modules/@deepseek-ai/dsh" in _low
                         or ("app.asar" in _low and "node_modules\\@deepseek-ai\\dsh" in _low))
            except Exception:                                      # noqa: BLE001
                _mine = False
        if _mine:
            print("[QuantDeck] 提示：:3080 上的 HARNESS 是本项目实例，但 %.0fs 内桥接插件仍未就绪"
                  "（云盘目录冷启动较慢，实测约 150s）。控制台会话/命令/过程流可能暂不可用；"
                  "可稍后刷新，或看 harness/home/web-gui.log" % timeout)
        else:
            print("[QuantDeck] 警告：:3080 被**非本项目**的实例占用（无 dsq-quant-bridge 插件）"
                  " 控制台会话/命令/过程流将不可用；请关闭该实例后重启本启动器")

    threading.Thread(target=_verify, daemon=True).start()
    return proc


def _browser_exe() -> str:
    """★2026-11-19：优先用 **360 极速浏览器X** 打开（业主指定），找不到再回退系统默认浏览器。

    查找顺序：
      1) 环境变量 `LWQUANT_BROWSER`（完整 exe 路径，便于换浏览器/排障）
      2) 360 极速浏览器X 的常见安装路径（含 `%LOCALAPPDATA%` 用户级安装）
      3) 注册表卸载项的 InstallLocation（WOW6432Node / HKCU）
    返回 "" 表示没找到 ⇒ 调用方回退 webbrowser。
    """
    env = os.environ.get("LWQUANT_BROWSER") or ""
    if env and Path(env).is_file():
        return env
    cands = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "360ChromeX" / "Chrome" / "Application" / "360ChromeX.exe",
        Path(os.environ.get("PROGRAMFILES", "")) / "360ChromeX" / "Chrome" / "Application" / "360ChromeX.exe",
        Path(os.environ.get("PROGRAMFILES(X86)", "")) / "360ChromeX" / "Chrome" / "Application" / "360ChromeX.exe",
    ]
    for p in cands:
        try:
            if p.is_file():
                return str(p)
        except OSError:
            continue
    return ""


def _open_url(url: str) -> bool:
    """用 360 极速浏览器打开 url（找不到就用系统默认浏览器）。返回是否用 360 打开。"""
    exe = _browser_exe()
    if exe:
        try:
            subprocess.Popen([exe, url], close_fds=True)
            return True
        except Exception:                                          # noqa: BLE001
            pass
    try:
        webbrowser.open(url)
    except Exception:                                              # noqa: BLE001
        pass
    return False


def _open_browsers():
    time.sleep(2.0)
    _open_url("http://127.0.0.1:8787")


def _announce_harness_url(base: Path):
    """等 HARNESS 打印带 token 的 GUI 地址后，提示并打开它。

    新版 DSH（>= 0.1.5）首次访问必须带 ?token=...，否则 401
    "dsh web authentication required"。该 token 只打印在 harness stdout，且每次
    启动都不同；鉴权 cookie 用持久化 secret 签名，成功访问一次后即可直接用裸地址。
    注意要从文件"当前末尾"开始读日志是追加写的，里面留着历次启动的旧 token。
    """
    log_path = base / "harness" / "home" / "web-gui.log"
    pattern = re.compile(r"http://127\.0\.0\.1:\d+/\?token=\S+")
    # ★2026-11-17：与 start_harness 的等待上限对齐（本机冷启动实测 ~150s，原 90s 会错过 token）
    try:
        deadline = time.time() + float(os.environ.get("LWQUANT_HARNESS_WAIT_S") or 300)
    except Exception:                                              # noqa: BLE001
        deadline = time.time() + 300
    try:
        pos = log_path.stat().st_size
    except OSError:
        pos = 0
    while time.time() < deadline:
        chunk = ""
        try:
            with open(log_path, "r", encoding="utf-8", errors="ignore") as fh:
                fh.seek(pos)
                chunk = fh.read()
                pos = fh.tell()
        except OSError:
            pass
        match = pattern.search(chunk)
        if match:
            url = match.group(0)
            print(f"[QuantDeck] HARNESS GUI（首次请用此地址）: {url}")
            _open_url(url)
            return
        time.sleep(1.0)


def _probe_core_imports(timeout: float = 120.0):
    """子进程试导入核心依赖，返回 (ok, 输出尾巴)。

    必须在**子进程**里试：本进程一旦 import 失败会污染 sys.modules（半初始化模块），
    后面 deck 再 import 就是 `partially initialized module` 的次生错误，掩盖真因。
    """
    code = "import pandas, numpy, pyarrow, yaml; print('core-import-ok')"
    try:
        r = subprocess.run([sys.executable, "-X", "utf8", "-c", code],
                           capture_output=True, text=True, errors="replace",
                           timeout=timeout)
    except Exception as e:                                        # noqa: BLE001
        return False, "%s: %s" % (type(e).__name__, e)
    out = ((r.stdout or "") + (r.stderr or "")).strip()
    return r.returncode == 0, out


def _env_preflight(base: Path) -> bool:
    """★2026-11-15 启动前自检运行环境（.venv 依赖是否完好）。

    病史：2026-11-13/14 两次不明原因的批量文件清理，把
    `.venv/Lib/site-packages` 里大半个包的 `.py` 删掉了（pandas 依赖的
    python-dateutil 只剩空目录）⇒ 门户各 API 只回 500/N/A，计划任务只在日志尾巴报
    `ImportError: cannot import name gettz` —— 用户看到的是「数据决策链一屏红」，
    却拿不到一句能行动的话。

    这里在起服务**之前**试导入一次核心依赖：
      · 通过     → 正常起服务（约 1 秒，无副作用）
      · 不通过   → 打印可执行修法；`tools/env_doctor.py` 存在时自动 `--repair` 一次
                   再复检（设 LWQUANT_NO_AUTO_REPAIR=1 可关闭自动修复）
    返回 True = 环境可用（或已修好）。
    """
    if getattr(sys, "frozen", False):
        return True
    ok, out = _probe_core_imports()
    if ok:
        return True
    print("[QuantDeck] ★运行环境自检失败：核心依赖 import 不了（.venv 包文件缺失）")
    print("[QuantDeck]   实测报错：%s" % (out.splitlines()[-1] if out else "(无输出)"))
    doctor = base / "tools" / "env_doctor.py"
    if os.environ.get("LWQUANT_NO_AUTO_REPAIR") == "1" or not doctor.exists():
        print("[QuantDeck]   修：双击「诊断修复_运行环境.cmd」，或")
        print(r"[QuantDeck]       .venv\Scripts\python.exe -X utf8 tools\env_doctor.py --repair")
        return False
    print("[QuantDeck]   自动修复：tools/env_doctor.py --repair（只补缺失的包，不动代码/数据）")
    try:
        r = subprocess.run([sys.executable, "-X", "utf8", str(doctor), "--repair"],
                           capture_output=True, text=True, errors="replace", timeout=1800)
        tail = ((r.stdout or "") + (r.stderr or "")).strip().splitlines()[-8:]
        for line in tail:
            print("[QuantDeck]   " + line)
    except Exception as e:                                        # noqa: BLE001
        print("[QuantDeck]   自动修复失败：%s: %s" % (type(e).__name__, e))
    ok, out = _probe_core_imports()
    if ok:
        print("[QuantDeck] ✅ 运行环境已修复，继续启动")
    else:
        print("[QuantDeck] ❌ 仍未修好：%s" % (out.splitlines()[-1] if out else "(无输出)"))
        print("[QuantDeck]    把 logs/env_doctor_latest.json 发我")
    return ok


def main():
    _ensure_repo_python()        # ★ 先保证跑在仓库 Python 上（numpy/pandas 可用）
    base = base_dir()
    _env_preflight(base)         # ★ 依赖包缺失时先修环境，别让页面只回 500
    if not os.environ.get("LWQUANT_CACHE_DIR"):
        os.environ["LWQUANT_CACHE_DIR"] = str(base / "data")
    data_dir = os.environ["LWQUANT_CACHE_DIR"]
    print(f"[QuantDeck] 数据目录: {data_dir}")
    # ★2026-11-17 修「明明有库却提示未检测到 bars.db」：库里实际在 `<data_dir>/cache/bars.db`
    #   （data.cache 的规范位置），原实现只看 `<data_dir>/bars.db` ⇒ 每次启动都误报
    #   「请先获取数据（docs/快速开始.md §3）」。
    _bars_cands = [Path(data_dir) / "bars.db", Path(data_dir) / "cache" / "bars.db"]
    _bars = next((p for p in _bars_cands if p.exists()), None)
    if _bars is None:
        print("[QuantDeck] 提示: 未检测到 bars.db —— 请先获取数据（docs/快速开始.md §3），或使用演示数据模式")
    else:
        print(f"[QuantDeck] 行情库: {_bars}（{_bars.stat().st_size / 2**30:.1f} GB）")

    start_harness(base)                 # HARNESS（可选，:3080）
    threading.Thread(target=_open_browsers, daemon=True).start()
    threading.Thread(target=_announce_harness_url, args=(base,), daemon=True).start()

    from deck.deck_server import Handler, PORT, _DeckServer, _existing_ok

    # ★2026-09-12 单实例：已有健康实例就不重复绑定（原来 allow_reuse_address=1 会让多个实例
    #   同时绑 8787，请求随机落旧代码实例）；也不会因重复启动报错。
    if _existing_ok(PORT):
        print(f"[QuantDeck] 量化系统已在运行：http://127.0.0.1:{PORT} （复用现有实例，不重复启动）")
        print("            本进程保持前台；HARNESS 已在上方启动。Ctrl+C 退出。")
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            pass
        return
    try:
        srv = _DeckServer(("127.0.0.1", PORT), Handler)
    except OSError as e:
        for _ in range(3):                       # ★ 并发启动 → 等赢家就绪后让位
            time.sleep(1.0)
            if _existing_ok(PORT):
                print(f"[QuantDeck] 量化系统已在运行：http://127.0.0.1:{PORT} （本次启动自动让位）")
                return
        print(f"[QuantDeck] 端口 {PORT} 被占用（{e}）——请先关闭旧实例："
              f"netstat -ano | findstr :{PORT} → taskkill /PID <pid> /F")
        return
    print(f"[QuantDeck] 量化系统已启动: http://127.0.0.1:{PORT}  （Ctrl+C 退出）")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
