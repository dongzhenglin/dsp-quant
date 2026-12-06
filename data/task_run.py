# -*- coding: utf-8 -*-
"""data/task_run.py — 任务执行包装器 + 台账记录 + **实时进度**（★三条执行路径的统一入口）

为什么需要它
------------
「本日完成进度」必须有运行记录，而本机拿不到系统级历史（详见 `data/task_runs.py` 头部实测）。
执行结果只能由**执行者自己**在进程退出点落账。三条路径（计划任务启动器 / 免管理员 watcher /
页面手动触发）若各写各的，账就不可比 —— 所以统一走本包装器。

★★2026-10-23 R360：**弹出窗口只显示"任务框"、里面一片空白**（业主报障）
--------------------------------------------------------------------------
根因（两条同时成立，缺一不可）：
  ① 计划任务用 `InteractiveToken`（`Hidden=false`）拉起 `.cmd` ⇒ 每个任务都会在业主桌面
     弹出一个 cmd 窗口；`LWQuant-PlanMonitor` 每 3 分钟一次、`ChangesMon` 每 5 分钟一次
     ⇒ 屏幕上不断有黑框闪现；
  ② 旧实现用 `subprocess.run(capture_output=True)` 把子进程输出**全部截在内存里**，
     直到进程退出才 `_forward()` 一次性吐出来 ⇒ 窗口在整个运行期间**一个字符都没有**
     （`LWQuant-DailyPipeline` 实测跑 48 分钟，窗口就空白 48 分钟），退出瞬间吐完又立刻关闭
     ⇒ 业主看到的就是"只有任务框，没有内容"。
现在：**逐行流式上屏**（边跑边打）+ 抬头/结尾横幅 + 窗口标题实时显示"任务名 / 已用时 / 第几步"
+ 运行中进度落盘（`logs/task_live/<任务名>.json`，供「任务」页逐行显示"到什么程度了"）
+ 高频秒级任务**默认隐藏窗口**（配置 `console.mode: auto` + `auto_hide_kinds: [minute]`）
—— 弹窗不再是噪音，而是"能读懂进度"的窗口。

用法
----
    python data/task_run.py --task <name> --script <path> [--source scheduled|watcher|manual]
                            [--timeout 21600] [--] [子脚本参数...]
    # 退出码 = 子脚本退出码（计划任务/watcher 的既有判据不变）

铁律
----
1. **记账 best-effort**：台账读写异常只打一行 stderr，绝不影响子进程执行与退出码。
2. **退出码 = 子进程退出码**（唯一例外：脚本不存在 ⇒ 2；超时 ⇒ 124）。
3. **单飞**：同名任务已有实例在跑（锁 + pid 存活）⇒ 打印 SKIP 并 exit 0，
   避免计划任务与手动触发撞车写坏同一份产物。
4. 子进程环境与历史一致：`LWQUANT_CACHE_DIR=<repo>/data`、`DSQ_TASK=<name>`、
   `DSQ_RAW_ARCHIVE` 缺省 1、`cwd=<repo>`。
5. **子进程 stdio 强制 utf-8**（`PYTHONIOENCODING=utf-8`），包装器自身 stdout/stderr 也 reconfigure 成
   utf-8 + errors=replace。★2026-10-09 实测事故：捕获子进程输出会把它的 stdout 由「控制台 utf-8」
   变成「管道 gbk(cp936)」，脚本里任何 `print("✓")` 直接抛 `UnicodeEncodeError: 'gbk' codec can't encode
   character '\u2713'` ⇒ 任务真的失败（DimSnapshot rc=1、另 3 个任务计划任务码 0x8007042B 进程被终止），
   且包装器自己往 cp936 stdout 转发中文也会崩 ⇒ 台账只有 start 没有 end。两条都必须堵死。
   ★R360：改为 `Popen` 管道逐行读之后**这条约束更要紧**（管道同样是 cp936 默认）⇒
   `PYTHONIOENCODING=utf-8` 保留，并加 `-u`（`PYTHONUNBUFFERED=1`）让子进程输出**立即**到达，
   否则管道会按 4~8KB 块缓冲，"实时进度"会在块满时才跳出来。
6. ★2026-10-14 R345 **每条运行都落一份输出日志**：`logs/task_<source>_<name>_<YYYYmmdd_HHMMSS>.log`。
   归属规则（避免两个写者抢同一个文件）：
     · 调用方**已重定向**（页面手动触发：`DSQ_TASK_LOG` 指向 `logs/task_manual_*.log` **且**
       `DSQ_TASK_LOG_REDIRECTED=1`）⇒ 包装器**只把路径记进台账**，不重复写；
     · 其余（计划任务 / watcher / 命令行手动触发，含「只声明了 `DSQ_TASK_LOG` 却没重定向」）⇒
       包装器自己建并追加写（这些路径此前**没有任何** stdout 落盘文件）。
   ★R360：改成**逐行即时写盘**（原来是退出时才写）⇒ 长跑任务在运行中就能 `tail` 到进度，
   包装器被外部强杀（睡眠收回）时**已经落盘的行不会丢**（旧实现这一整份日志是空的）。
   判据仍是「谁在写」的显式声明（`DSQ_TASK_LOG_REDIRECTED=1`）。
7. ★2026-10-14 R345 **网络类瞬时失败重试**：rc!=0 且输出命中 `config/task_console.yaml::retry.markers`
   （URLError / WinError 10054 …）时才重试，最多 `retry.max` 次、每次间隔 `retry.delay_sec`；
   业务错误一次都不重试。`dur_s` 因此是**含重试等待的总时长**。
8. ★2026-10-23 R360 **控制台策略**（`config/task_console.yaml::console`）：
   `mode=auto` 时按 `config/tasks.yaml` 的 `schedule.kind` 决定 —— `minute`（每 3/5/30 分钟一次、
   秒级跑完的巡检）**隐藏**窗口，`daily`/`hourly`（真正在下载数据的任务）**显示**窗口。
   隐藏用 `ShowWindow(GetConsoleWindow(), SW_HIDE)`（无需管理员、不改已注册的计划任务），
   显隐决策与原因同时写进抬头横幅，事后可解释"这个窗口为什么没弹/为什么弹了"。
"""
import argparse
import collections
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    # ★必须在包导入之前（守卫 validation/test_script_bootstrap_order.py C1 扫启动器引用的 .py）
    sys.path.insert(0, str(BASE))

RC_MISSING_SCRIPT = 2
RC_TIMEOUT = 124

# ★R360：`config/task_console.yaml::console` 的兜底（配置缺失/损坏时仍能工作，绝不崩）
CONSOLE_DEFAULTS = {
    "mode": "auto",                       # show | hide | auto
    "auto_hide_kinds": ["minute"],        # auto 模式下隐藏窗口的排期类型
    "show_tasks": [],                     # 白名单：永远显示
    "hide_tasks": [],                     # 黑名单：永远隐藏
    "title_prefix": "LWQuant",            # 窗口标题前缀（方便在任务栏认出是谁）
    "live_dir": "logs/task_live",         # 运行中进度落盘目录（「任务」页读取）
    "live_sec": 3,                        # 进度落盘间隔（秒）
    "live_steps_max": 60,                 # 进度文件里保留的步骤时间线条数（详情弹窗）
    # ★2026-11-18 R364：60s 太长 —— 实测 StockBasic 196s / MinuteBackfill 41s 整轮零输出，
    #   窗口在第一次心跳前一直"只有任务框"，业主报障「弹窗不显示任何内容」。
    #   改为 10s：无输出的任务也每 10s 有一行"运行中 …（脚本暂未输出新行）"，窗口不空。
    "heartbeat_sec": 10,                  # 长时间无输出时的心跳行（秒；0 = 关闭）
    "banner": True,                       # 抬头/结尾横幅
    "step_start_markers": ["\u25b6"],     # 输出里"进入下一步"的标记（▶）
    "step_done_markers": ["\u2713", "\u2717", "\u2298"],   # ✓ / ✗ / ⊘
    "live_run_text": "运行中 {elapsed} · 第 {n} 步：{step}",
    "live_nostep_text": "运行中 {elapsed} · 最近：{last}",
}

_TICK = object()


def _safe_stdio():
    """把包装器自身的 stdout/stderr 钉成 utf-8 + errors=replace（失败静默）。

    ★为什么必须做：计划任务给的 stdout 句柄按 ANSI 码页（cp936）编码，转发子进程的中文/`✓`
      会抛 UnicodeEncodeError，把包装器打死（实测：3 个任务只有 start 没 end、计划任务码
      0x8007042B「进程被终止」）。转发失败也只该丢字，不该丢账。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            # newline=""：不让 TextIOWrapper 把子进程的 `\r\n` 再翻成 `\r\r\n`（同 install_tasks 的 .cmd 缺陷）
            stream.reconfigure(encoding="utf-8", errors="replace", newline="")
        except Exception:
            pass


_CON_FP = None


def _console_echo(text: str) -> None:
    """★2026-11-21（业主截图：WT 标签 `LWQuant · refill:bond_yield` 全空白）：
    当进程**有控制台窗口**、但 `sys.stdout` 被调用方重定向到日志文件时，横幅/进度/心跳都会写进文件，
    窗口里就只剩一个光标。这里直接写 `CONOUT$`（控制台本体），保证"有窗口就一定有内容"。
    无控制台（pythonw）时 GetConsoleWindow()==0 ⇒ 本函数是空操作。
    """
    global _CON_FP
    if not text:
        return
    try:
        import ctypes
        if not ctypes.windll.kernel32.GetConsoleWindow():
            return
        if _CON_FP is None:
            _CON_FP = open("CONOUT$", "w", encoding="utf-8", errors="replace", buffering=1)
        _CON_FP.write(str(text))
        _CON_FP.flush()
    except Exception:                                                # noqa: BLE001
        pass


def _forward(stream, text: str):
    """转发子进程输出；任何异常都不许影响记账与退出码。

    ★2026-11-21：若 stdout 不是控制台（被重定向到日志/管道）但窗口存在，额外写一份到 CONOUT$，
    否则"有窗口、全空白"（refill 任务截图即此）。
    """
    if not text or stream is None:
        return
    try:
        stream.write(text)
        stream.flush()
    except Exception:
        pass
    try:
        if stream is sys.stdout and not getattr(stream, "isatty", lambda: False)():
            _console_echo(text)
    except Exception:                                                # noqa: BLE001
        pass


def _split_argv(argv: list):
    """解析自己的参数，其余（`--` 之后）原样交给子脚本。"""
    ap = argparse.ArgumentParser(prog="task_run.py", add_help=True,
                                 description="任务执行包装器（写运行台账 + 实时进度）")
    ap.add_argument("--task", required=True, help="任务名（台账主键，如 LWQuant-LakeMatrix）")
    ap.add_argument("--script", required=True, help="子脚本路径（相对路径按仓库根解析）")
    ap.add_argument("--source", default="scheduled",
                    help="来源：scheduled | watcher | manual")
    ap.add_argument("--timeout", type=int, default=0, help="秒；0 = 用配置 manual.timeout_sec")
    # ★2026-11-27 P0-1（QuantDinger 评审）：不可信/生生成策略走沙箱（子进程 + 审计钩子 + JSON）
    ap.add_argument("--sandbox", action="store_true",
                    help="用 data/sandbox_run.py 在沙箱里执行（只给 AI/第三方策略；仓内脚本勿用）")
    ap.add_argument("--sandbox-payload", default="{}", help="沙箱 payload（JSON 字符串）")
    args, extra = ap.parse_known_args(list(argv or []))
    if extra and extra[0] == "--":
        extra = extra[1:]
    return args, [str(x) for x in extra]


def _load_runs():
    """导入台账模块；失败返回 None（记账缺失也绝不妨碍执行）。"""
    try:
        from data import task_runs as tr       # noqa: E402  (sys.path 已就位)
        return tr
    except Exception as e:
        print("[task_run] 台账模块不可用（继续执行，不记账）: %s: %s" % (type(e).__name__, e),
              file=sys.stderr)
        return None


def resolve_script(raw: str) -> Path:
    p = Path(str(raw))
    return p if p.is_absolute() else (BASE / str(raw))


def build_cmd(script: Path, extra: list) -> list:
    # ★R360：`-u` 必不可少 —— 子进程 stdout 现在是管道，Python 默认块缓冲（4~8KB）⇒
    #   不加 -u 的话"实时进度"会攒够一块才跳出来（甚至任务结束才一次性出现，就是报障的样子）。
    return [sys.executable, "-u", str(script)] + list(extra or [])


def child_env(name: str) -> dict:
    env = dict(os.environ)
    env["LWQUANT_CACHE_DIR"] = str(BASE / "data")
    env["DSQ_TASK"] = str(name)
    env.setdefault("DSQ_RAW_ARCHIVE", "1")
    # ★2026-11-18 R370：按 12C/14T + 31.5G 自动下发并行预算（所有任务统一继承；
    #   脚本自己也可用 --workers 覆盖）。只写 env，不在此起线程。
    try:
        from data.resource_policy import apply_env as _apply_res
        _apply_res(env)
    except Exception:
        pass
    # ★子进程 stdio 钉成 utf-8：包装器用管道捕获输出，Python 对管道用 locale 编码（本机 cp936），
    #   脚本 print 非 GBK 字符（`✓` 之类）会抛 UnicodeEncodeError ⇒ 任务失败。见文件头铁律 5。
    #   只改 stdio（PYTHONIOENCODING），**不动** PYTHONUTF8（后者会连带改 open() 默认编码）。
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"      # ★R360：管道缓冲会毁掉"实时"（与 build_cmd 的 -u 双保险）
    return env


def _dec(raw) -> str:
    """解码子进程输出：整块 utf-8 → 失败则**逐行** utf-8/GBK 自适应。

    ★为什么不能整块回落 GBK：子进程输出常常是**混合编码**（Python 自己按 PYTHONIOENCODING
      打 utf-8，但它转发/内嵌的 schtasks、外部工具输出是 GBK）。整块 utf-8 失败 ⇒ 整块按 GBK
      解 ⇒ 那些本来是 utf-8 的中文全变乱码（2026-10-09 实测：`✓` 变 `鉁?`、`宽度` 变 `瀹藉害`）。
      逐行判定后，两种编码的行各自解对。
    """
    if not raw:
        return ""
    if isinstance(raw, str):
        return raw
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    out = []
    for line in raw.split(b"\n"):
        try:
            out.append(line.decode("utf-8"))
        except UnicodeDecodeError:
            out.append(line.decode("gbk", errors="replace"))
    return "\n".join(out)


def _detect_skip(text: str) -> bool:
    """输出里是否明确写了「设计内跳过」（★R797；只用于台账标注，不改 rc）。

    生产标记来自 `data/em_tdx_pipeline.py` 的 JSON：`"skipped": true` **且**带 `skipReason`
    （或「非交易日」文案）。两个条件缺一不可 —— 别的任务可能在自己 JSON 里写 `"skipped": true`
    表示某个**子步骤**跳过，那不是整轮跳过。
    """
    s = text or ""
    if '"skipped": true' not in s and '"skipped":true' not in s:
        return False
    return ("skipReason" in s) or ("非交易日" in s)


def _tail_of(joined: str) -> str:
    """把子进程输出压成 ≤300 字的尾巴（**从尾部整段保留**，保证最后一行报错一定在）。

    ★2026-10-09 修正（业主报障「显示 rc=1」时看不到错在哪）：原实现
      `joined[-300:].replace("\\n", " | ")` 先切 300 字再展开分隔符，而 task_runs.mark_end()
      还会按 `[:300]` 再截一次 ⇒ 展开后预算被吃掉，截断方向从「尾部」变成「头部」，
      最后一行真正的报错（如 `sqlite3.OperationalError: database is locked`）被丢掉。
    ★2026-10-10 再修一层（`… 运行记录: status=failed  reason=34 个步骤失败  failed_steps=<34 个步名>`
      被切成 `…, 统一查询库 unified.`）：上一版只保证"最后一行不被丢掉"，但当**最后一段自己就
      超过 300 字**时，末尾的 `[:300]` 仍会切掉它的**尾部**（34 个步名只余前两个）。
      现改为「从尾部整段保留」：预算内能装几段装几段；若最后一段自己就超预算，
      保留它的**头部 299 字 + 「…」** —— status / reason / 前几个步骤名都在行首，
      丢尾部代价最小；且 300 字上限与 task_runs.mark_end() 的 `[:300]` 一致（不再二次截断）。
    """
    segs = [ln.strip().replace("\r", " ").strip() for ln in joined.split("\n")]
    chunks, used = [], 0
    for sg in (x for x in reversed(segs) if x):
        need = len(sg) + (3 if chunks else 0)          # 段间 " | " 分隔符
        if used + need > 300:
            if not chunks:                              # 最后一段自己超预算 ⇒ 保头部
                chunks.append(sg[:299] + "…")
            break
        chunks.append(sg)
        used += need
    tail = " | ".join(reversed(chunks))
    return tail


def _run_log_path(name: str, source: str) -> Path:
    """本次运行的输出日志路径：`logs/task_<source>_<name>_<YYYYmmdd_HHMMSS>.log`（★R345）。"""
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe = "".join(ch for ch in str(name) if ch.isalnum() or ch in "-_") or "task"
    src = "".join(ch for ch in str(source) if ch.isalnum()) or "scheduled"
    return BASE / "logs" / ("task_%s_%s_%s.log" % (src, safe, stamp))


def _retry_max(cfg: dict) -> int:
    try:
        return max(0, int((cfg.get("retry") or {}).get("max") or 0))
    except (TypeError, ValueError):
        return 0


def _retry_delay(cfg: dict) -> int:
    try:
        return max(0, int((cfg.get("retry") or {}).get("delay_sec") or 0))
    except (TypeError, ValueError):
        return 0


def _retry_decision(rc: int, text: str, cfg: dict, attempt: int):
    """(要不要重试, 命中的 marker)。★R345：只对**网络类瞬时失败**重试，业务错误一次都不重试。

    判据两道：rc != 0 **且** 输出命中 `retry.markers`（如 URLError / WinError 10054）。
    为什么不做"任何失败都重试"：参数错 / 口径错 / schema 错重试一万次也一样，而且会把真失败
    拖到超时窗口里、掩盖首次错误的时间点（病史见 config/task_console.yaml::retry）。
    """
    rcfg = cfg.get("retry") or {}
    if not rcfg.get("enabled", True):
        return False, ""
    if int(rc) == 0 or int(attempt) >= _retry_max(cfg):
        return False, ""
    for marker in (rcfg.get("markers") or []):
        key = str(marker)
        if key and key in (text or ""):
            return True, key
    return False, ""


# ── 控制台（窗口）策略 ★R360 ────────────────────────────────────────────────
def _console_cfg(cfg=None) -> dict:
    """取 `console` 段（缺键用 CONSOLE_DEFAULTS 兜底；坏值不崩）。

    ★R378：支持 `DSQ_TASK_CONSOLE_CONFIG` 指向的 YAML **覆盖** `console` 段 ——
      否则 `heartbeat_sec` 缺省 10 秒，在「3 秒级任务」上心跳永远不触发（守卫 B3 实测红）；
      运维也需要能临时调整心跳/进度节奏而不改仓内配置。
    """
    out = dict(CONSOLE_DEFAULTS)
    _src = cfg
    try:
        _ov = (os.environ.get("DSQ_TASK_CONSOLE_CONFIG") or "").strip()
        if _ov and Path(_ov).is_file():
            import yaml as _yaml
            _d = _yaml.safe_load(Path(_ov).read_text(encoding="utf-8")) or {}
            if isinstance(_d, dict) and isinstance(_d.get("console"), dict):
                _src = _d
    except Exception:
        _src = cfg
    try:
        raw = (_src or {}).get("console") or {}
        if isinstance(raw, dict):
            for k, v in raw.items():
                if v is not None:
                    out[k] = v
    except Exception:
        pass
    return out


def _task_kind(name: str) -> str:
    """任务在 `config/tasks.yaml` 里的排期类型（minute|hourly|daily）；取不到 ⇒ 空串。"""
    try:
        from data import sched_tasks as st
        for t in st.tasks():
            if str(t.get("name")) == str(name):
                return str((t.get("schedule") or {}).get("kind") or "").strip().lower()
    except Exception:
        pass
    return ""


def _task_timeout_sec(name: str):
    """任务在 `config/tasks.yaml` 里声明的 `timeout_sec`（秒）；未声明/取不到 ⇒ 0。

    ★R686：**per-task 超时**。病史：`LWQuant-StockBasic` 正常 23 秒，却在 2026-11-26 21:32 那次
    卡死到全局 21600 s（6h）才被杀 —— 23 秒的任务配 6 小时上限，等于「挂死不报警」。
    """
    try:
        from data import sched_tasks as st
        for t in st.tasks():
            if str(t.get("name")) == str(name):
                v = t.get("timeout_sec")
                return int(v) if v not in (None, "") else 0
    except Exception:                                       # noqa: BLE001
        pass
    return 0


def console_plan(name: str, cfg=None):
    """决定这次运行要不要给业主看见窗口 ⇒ (visible: bool, why: str)。纯函数（守卫可反证）。

    规则顺序：show_tasks 白名单 > hide_tasks 黑名单 > mode(show|hide) > auto(按 schedule.kind)。
    ★为什么 auto 默认隐藏 `minute`：这类任务每 3/5/30 分钟一次、常常 0.2~3 秒跑完，
      弹窗来不及看清任何字就消失，只剩"闪一下"的噪音；它们的内容已经进台账 + 日志 +
      「任务」页的实时进度行。真正下载数据的 `daily`/`hourly` 任务保留窗口。
    """
    c = _console_cfg(cfg)
    mode = str(c.get("mode") or "auto").strip().lower()
    show = [str(x) for x in (c.get("show_tasks") or [])]
    hide = [str(x) for x in (c.get("hide_tasks") or [])]
    if name in show:
        return True, "show_tasks"
    if name in hide:
        return False, "hide_tasks"
    if mode in ("show", "hide"):
        return (mode == "show"), ("mode=%s" % mode)
    kind = _task_kind(name)
    kinds = [str(x).strip().lower() for x in (c.get("auto_hide_kinds") or [])]
    if kind and kind in kinds:
        return False, ("auto:kind=%s" % kind)
    return True, ("auto:kind=%s" % (kind or "unknown"))


def _kernel32():
    if os.name != "nt":
        return None
    try:
        import ctypes
        return ctypes.windll.kernel32
    except Exception:
        return None


def _console_hwnd() -> int:
    """当前进程的控制台窗口句柄；没有控制台（服务/分离进程/纯管道）⇒ 0。"""
    k = _kernel32()
    if k is None:
        return 0
    try:
        return int(k.GetConsoleWindow() or 0)
    except Exception:
        return 0


def _set_title(text: str) -> None:
    """写控制台标题栏（任务名 / 已用时 / 第几步）—— 窗口被挡住时任务栏也能认出来。"""
    k = _kernel32()
    if k is None:
        return
    try:
        k.SetConsoleTitleW(str(text)[:180])
    except Exception:
        pass


def _hide_console() -> bool:
    """把本进程的控制台窗口藏起来（不需要管理员、不重注册计划任务）。"""
    hwnd = _console_hwnd()
    if not hwnd:
        return False
    try:
        import ctypes
        ctypes.windll.user32.ShowWindow(hwnd, 0)      # SW_HIDE
        return True
    except Exception:
        return False


def _set_console_cp(cp: int = 65001) -> None:
    """把控制台代码页钉成 UTF-8（★R361）。

    为什么要它：可见窗口现在由 `data/task_launch.py` 直接以 `python.exe` + 新控制台拉起，
    不再经过 `.cmd` 的 `chcp 65001`；而包装器把自身 stdout 重配成 utf-8 后写的是 UTF-8
    字节，控制台若还是 cp936 就会把中文/`✓` 显示成乱码。这里在启动时把输入/输出代码页
    都设成 65001（无控制台时静默失败，绝不抛）。
    """
    k = _kernel32()
    if k is None:
        return
    try:
        k.SetConsoleOutputCP(int(cp))
        k.SetConsoleCP(int(cp))
    except Exception:
        pass


def _now_hms() -> str:
    return datetime.now().strftime("%H:%M:%S")


def _script_label(cmd) -> str:
    """从命令行里取出脚本名（用于"正在执行：xxx.py"这类人话）。"""
    try:
        for a in cmd:
            s = str(a)
            if s.endswith(".py"):
                return os.path.basename(s)
    except Exception:                                                # noqa: BLE001
        pass
    return "任务"


def _fmt_dur(sec) -> str:
    """秒 → 人话时长（12s / 3m12s / 1h05m03s）。"""
    try:
        total = max(0, int(round(float(sec))))
    except (TypeError, ValueError):
        total = 0
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h:
        return "%dh%02dm%02ds" % (h, m, s)
    if m:
        return "%dm%02ds" % (m, s)
    return "%ds" % s


def _rel(p) -> str:
    try:
        return str(Path(p).resolve().relative_to(BASE)).replace("\\", "/")
    except Exception:
        return str(p)


# ── 实时进度（解析输出 + 落盘给「任务」页）★R360 ────────────────────────────
def _step_name(line: str, markers) -> str:
    """从"▶ 资金流向看板（资金页） ...（超时上限 7200s）"里取出步骤名。"""
    t = line
    for m in markers:
        if m and m in t:
            t = t.split(m, 1)[1]
            break
    for sep in (" ...", "...", "（超时", "（上限", " (timeout"):
        i = t.find(sep)
        if i > 0:
            t = t[:i]
    return t.strip(" 　.·-—:：")[:60]


def _clip(text: str, n: int = 60) -> str:
    t = str(text or "").replace("\r", " ").strip()
    return t if len(t) <= n else (t[:n - 1] + "…")


class _Progress:
    """把子进程输出解成"第几步 / 完成几步 / 失败几步 / 最近一行"（标记由配置下发）。

    ★R361：除了计数，还保留一条**步骤时间线** `steps`（进入/结束时刻 + 耗时 + 成败），
    由 `steps_payload()` 压成 JSON 落进运行中进度文件 ⇒「任务」页的**任务详情弹窗**能
    逐行显示"每一步执行到哪了"，不再只有"第 N 步"一个数字。
    """

    def __init__(self, cfg=None):
        c = _console_cfg(cfg)
        self.starts = [str(x) for x in (c.get("step_start_markers") or []) if str(x)]
        self.dones = [str(x) for x in (c.get("step_done_markers") or []) if str(x)]
        self.run_text = str(c.get("live_run_text") or CONSOLE_DEFAULTS["live_run_text"])
        self.nostep_text = str(c.get("live_nostep_text") or CONSOLE_DEFAULTS["live_nostep_text"])
        try:
            self.max_steps = max(10, min(500, int(c.get("live_steps_max") or 60)))
        except (TypeError, ValueError):
            self.max_steps = 60
        self.n = 0            # 已进入第几步
        self.done = 0         # 已完成的步骤
        self.failed = 0       # 其中失败的步骤
        self.step = ""
        self.lines = 0
        self.last = ""
        self.steps = []       # [{n, name, t, state(run|ok|fail), t0, dur_s}]
        self._last_step = None

    def feed(self, line: str) -> None:
        s = str(line or "").strip()
        if not s:
            return
        self.lines += 1
        self.last = _clip(s, 120)
        if any(m and m in s for m in self.starts):
            self.n += 1
            self.step = _step_name(s, self.starts)
            st = {"n": self.n, "name": self.step, "t": _now_hms(),
                  "state": "run", "t0": time.time(), "dur_s": None}
            self.steps.append(st)
            self._last_step = st
            if len(self.steps) > self.max_steps + 40:
                del self.steps[:40]
        # ★只认「已经进入某一步之后」的结束标记，且一步最多记一次完成 ——
        #   否则子输出里任何一个 `✓`（"✓ 写入 1234 行"）都会被算成"又完成一步"，
        #   步数会超过总步数（实测 smoke：1 步却显示"完成 2 步"）。
        if self.done < self.n and any(m and m in s for m in self.dones):
            self.done += 1
            # ★R679：**取消这条误判**（实测 2026-11-26 23:35 补跑：记录 `status=ok / failed_steps=[]`，
            #   而控制台横幅写「完成 36 / 失败 2」）。根因有二：
            #   ① 步骤完成行是 `✓ <步名> 完成 (Ns) | <子输出末行>` —— 子输出的"失败："（内部可重试错误）
            #      被当成整步失败；
            #   ② `"exit=" in s` 把 `exit=0` 也算失败。
            #   现在只看完成行的**头部**（第一个 `|` 之前，即步骤自身的判定），且只认非零 exit。
            _head = s.split("|", 1)[0]
            _m_exit = re.search(r"exit\s*=\s*(-?\d+)", _head)
            failed = (("失败" in _head) or ("[FAIL]" in _head) or ("\u2717" in _head)
                      or (_m_exit is not None and _m_exit.group(1) not in ("0",)))
            if failed:
                self.failed += 1
            # 关闭最近一个还没结束的步骤（时间线里它是 "run"）
            for st in reversed(self.steps):
                if st.get("state") == "run":
                    st["state"] = "fail" if failed else "ok"
                    try:
                        st["dur_s"] = round(time.time() - float(st.get("t0") or time.time()), 1)
                    except (TypeError, ValueError):
                        st["dur_s"] = None
                    break
            if self._last_step is not None and self._last_step.get("state") == "run":
                self._last_step["state"] = "fail" if failed else "ok"

    def steps_payload(self) -> list:
        """步骤时间线（去掉内部字段，只留页面需要的；最多 max_steps 条）。"""
        out = []
        for st in self.steps[-self.max_steps:]:
            out.append({"n": st.get("n"), "name": st.get("name"), "t": st.get("t"),
                        "state": st.get("state"), "dur_s": st.get("dur_s")})
        return out

    def text(self, elapsed) -> str:
        el = _fmt_dur(elapsed)
        # ★R364：静默脚本没有"最近一行"时给一句可读的占位，别让页面显示「最近：」空尾巴
        _last = _clip(self.last, 60) or "脚本暂未输出"
        try:
            if self.n and self.step:
                return self.run_text.format(elapsed=el, n=self.n, step=self.step,
                                            done=self.done, failed=self.failed,
                                            last=_last)
            return self.nostep_text.format(elapsed=el, n=self.n, step=self.step,
                                           done=self.done, failed=self.failed,
                                           last=_last)
        except Exception:
            return "运行中 %s" % el


def live_dir(cfg=None) -> Path:
    """运行中进度目录：配置 `console.live_dir` 优先；**未显式配置 ⇒ 与台账同处**。

    ★为什么"跟台账走"：台账（`ledger.file`）与进度文件都是**运行期记录**，就该落在一起。
      生产配置显式写了 `logs/task_live` ⇒ 行为不变；而**守卫/探针**用临时台账（`DSQ_TASK_LEDGER`
      指到 tempfile、临时配置里没有 console 段）时，进度文件也会落在临时目录 ⇒ 不会往生产
      `logs/task_live/` 里塞 `LWQuant-GuardProbe*.json` 这类探针垃圾（R352「证据卫生」的同一条纪律）。
    """
    c = (cfg or {}).get("console") or {}
    raw = str(c.get("live_dir") or "").strip() if isinstance(c, dict) else ""
    # ① 台账被环境变量改到别处（守卫/探针用 `DSQ_TASK_LEDGER` 指到 tempfile）⇒ 进度跟台账走，
    #    否则探针的 `LWQuant-GuardProbe*.json` 会落进**生产** `logs/task_live/`（R352 证据卫生的同一条纪律）。
    env_led = (os.environ.get("DSQ_TASK_LEDGER") or "").strip()
    if env_led:
        lp = Path(env_led)
        lp = lp if lp.is_absolute() else (BASE / lp)
        return lp.parent / "task_live"
    if raw:
        d = Path(raw)
        return d if d.is_absolute() else (BASE / d)
    try:
        led = str(((cfg or {}).get("ledger") or {}).get("file") or "").strip()
        if led:
            lp = Path(led)
            lp = lp if lp.is_absolute() else (BASE / lp)
            return lp.parent / "task_live"
    except Exception:
        pass
    return BASE / "logs" / "task_live"


def live_path(name: str, cfg=None) -> Path:
    safe = "".join(ch for ch in str(name) if ch.isalnum() or ch in "-_") or "task"
    return live_dir(cfg) / (safe + ".json")


def _live_write(path: Path, obj: dict) -> None:
    """原子写进度文件（best-effort；失败只影响"页面看不到实时进度"，绝不影响任务）。"""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8", newline="") as fh:
            fh.write(json.dumps(obj, ensure_ascii=False))
        os.replace(str(tmp), str(path))
    except Exception:
        pass


def live_snapshot(name: str, cfg=None) -> dict:
    """读一条运行中进度（供 deck/live_api.py 与守卫复用）；坏文件/缺文件 ⇒ {}。"""
    p = live_path(name, cfg)
    try:
        if not p.is_file():
            return {}
        obj = json.loads(p.read_text(encoding="utf-8-sig"))
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _kill_tree(proc) -> None:
    """超时/中断时连孙进程一起收掉（venv 的 python.exe 会 re-exec，杀父留子会变孤儿）。"""
    if proc is None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True, timeout=30)
            return
    except Exception:
        pass
    try:
        proc.kill()
    except Exception:
        pass


def _stream_once(cmd: list, name: str, timeout: int, cfg: dict, log_fp,
                 prog: _Progress, lp: Path, meta: dict):
    """跑一次子进程：**逐行**上屏 + 写日志 + 更新标题/进度文件 ⇒ (rc, kept_text, timed_out)。

    ★R360 的核心：原来 `subprocess.run(capture_output=True)` 要等进程退出才把输出吐出来，
      弹出窗口在整个运行期间是**空白**的（业主报障"只显示任务框"）。
      现在用读线程 + 队列，行一到就 `_forward` 上屏、`log_fp.write` 落盘。
    """
    ccfg = _console_cfg(cfg)
    try:
        live_sec = max(1.0, float(ccfg.get("live_sec") or 3))
    except (TypeError, ValueError):
        live_sec = 3.0
    try:
        beat_sec = max(0.0, float(ccfg.get("heartbeat_sec") or 0))
    except (TypeError, ValueError):
        beat_sec = 10.0
    prefix = str(ccfg.get("title_prefix") or "LWQuant")

    proc = subprocess.Popen(
        cmd, cwd=str(BASE), env=child_env(name),
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0,
    )

    def _say(text: str) -> None:
        """心跳/启动行：上屏 + 同步落日志（横幅/结尾各有自己的落盘，这里只补这两类）。"""
        _forward(sys.stdout, text)
        if log_fp is not None:
            try:
                log_fp.write(text.encode("utf-8", "replace"))
                log_fp.flush()
            except Exception:
                pass

    # ★2026-11-21（业主：「python 弹窗无显示内容，请显示正在下载/处理的内容」）：
    #   进程一建出来就先说一句"在干什么"，别等首行输出；脚本静默时由下面的心跳持续补状态。
    _say("[task_run] 正在执行：%s\n" % _script_label(cmd))

    # ★R364：先给一行"已启动"，再进入可能的长时间静默 —— 否则窗口在首行输出/首次心跳前
    #   只有一个横幅（业主原话「弹窗不显示任何内容」）。pid 是真子进程，便于对照任务管理器。
    _say("[task_run] 子进程已启动 pid=%s%s\n"
         % (proc.pid, (" · 脚本无输出时每 %ds 一行心跳" % int(beat_sec)) if beat_sec else ""))
    # ★R370：把本机并行预算写进窗口/日志（任务页也可见），避免"不知道开了几个 worker"
    try:
        from data.resource_policy import describe as _res_desc
        _say("[task_run] 并行策略: %s\n" % _res_desc())
    except Exception:
        pass
    q: "queue.Queue" = queue.Queue()

    def _reader():
        try:
            for raw in iter(proc.stdout.readline, b""):
                q.put(raw)
        except Exception:
            pass
        finally:
            try:
                q.put(None)
            except Exception:
                pass

    th = threading.Thread(target=_reader, name="task_run_reader", daemon=True)
    th.start()

    t0 = time.time()
    kept = collections.deque(maxlen=600)
    timed_out = False
    last_live = 0.0
    last_title = 0.0
    last_beat = 0.0
    last_beat_lines = 0

    while True:
        try:
            item = q.get(timeout=0.5)
        except queue.Empty:
            item = _TICK
        if item is None:
            break
        now = time.time()
        if item is not _TICK:
            line = _dec(item)
            kept.append(line)
            _forward(sys.stdout, line)
            if log_fp is not None:
                try:
                    log_fp.write(line.encode("utf-8", "replace"))
                    log_fp.flush()
                except Exception:
                    pass
            prog.feed(line)
        elapsed = now - t0
        if (now - last_title) >= 1.0:
            part = (" · 第 %d 步" % prog.n) if prog.n else ""
            _set_title("%s · %s · 运行中 %s%s" % (prefix, name, _fmt_dur(elapsed), part))
            last_title = now
        if (now - last_live) >= live_sec:
            snap = dict(meta)
            snap.update({"phase": "start", "pid": os.getpid(), "updated": _now(),
                         "elapsed_s": round(elapsed, 1), "step_no": prog.n, "step": prog.step,
                         "steps_done": prog.done, "steps_failed": prog.failed,
                         "steps": prog.steps_payload(),
                         "lines": prog.lines, "last_line": prog.last,
                         "text": prog.text(elapsed)})
            _live_write(lp, snap)
            last_live = now
        # 长时间无输出（某一步在闷头算/在等上游）⇒ 打心跳，窗口不会看起来"卡死"
        if beat_sec and (now - last_beat) >= beat_sec and prog.lines == last_beat_lines:
            _last = ""
            try:
                _last = kept[-1].strip().replace("\n", " ")[:90] if kept else ""
            except Exception:                                        # noqa: BLE001
                _last = ""
            _say("[task_run] 运行中 %s%s · 已输出 %d 行%s\n"
                 % (_fmt_dur(elapsed), (" · 第 %d 步：%s" % (prog.n, prog.step)) if prog.step else "",
                    prog.lines,
                    (" · 最新：" + _last) if _last else " · 正在下载/处理中（脚本暂未输出新行，完成后自动继续）"))
            last_beat = now
            last_beat_lines = prog.lines
        elif prog.lines != last_beat_lines:
            last_beat = now
            last_beat_lines = prog.lines
        if timeout and elapsed > timeout:
            timed_out = True
            _kill_tree(proc)
            break

    # 收尾：把已经在管道里的行读干净（不无限等），再取退出码
    deadline = time.time() + 15
    while time.time() < deadline:
        try:
            item = q.get(timeout=0.2)
        except queue.Empty:
            break
        if item is None:
            break
        line = _dec(item)
        kept.append(line)
        _forward(sys.stdout, line)
        if log_fp is not None:
            try:
                log_fp.write(line.encode("utf-8", "replace"))
                log_fp.flush()
            except Exception:
                pass
        prog.feed(line)
    try:
        proc.wait(timeout=15)
    except Exception:
        _kill_tree(proc)
    rc = RC_TIMEOUT if timed_out else int(proc.returncode if proc.returncode is not None else 1)
    return rc, "".join(kept), timed_out


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _banner(name: str, source: str, script: Path, extra: list, log_path: Path,
            visible: bool, why: str, started: str) -> str:
    """抬头横幅：一屏说清「跑的是什么任务 / 哪个脚本 / 什么参数 / 日志在哪 / 窗口为什么显/隐」。"""
    bar = "═" * 72
    return "\n".join([
        "",
        bar,
        "  LWQuant 任务开始 · %s" % name,
        bar,
        "  来源    : %s（data/task_run.py 统一包装：台账 + 实时进度 + 全量日志）" % source,
        "  脚本    : %s" % _rel(script),
        "  参数    : %s" % (" ".join(extra) if extra else "（无）"),
        "  开始    : %s" % started,
        "  进程    : pid %s" % os.getpid(),
        "  窗口    : %s（%s）" % ("显示" if visible else "隐藏", why),
        "  日志    : %s" % _rel(log_path),
        "─" * 72,
        "  ↓ 下面是任务的实时输出（每行即时上屏；同时逐行写入上面的日志文件）",
        "    ★看不到新行时代表脚本正在下载/处理中；每 %ss 会补一行心跳（含步骤/行数/最新输出）"
        % (int((_console_cfg({}).get("heartbeat_sec") or 10))),
        "",
    ])


def _env_hint(tail: str) -> str:
    """★2026-11-15：把「依赖包被删」与「任务本身失败」分开说清楚。

    病史：2026-11-13/14 两次批量文件清理把 `.venv/Lib/site-packages` 里大半个包的
    `.py` 删掉（pandas 依赖的 python-dateutil 只剩空目录）⇒ 每个计划任务都在
    `import pandas` 阶段抛 `ImportError: cannot import name gettz`。日志里有完整
    traceback，但**没有一句能行动的话**：用户只看到「数据决策链一屏红」。
    这里在收尾横幅里点名「环境坏了 + 怎么修」，并且和「数据/逻辑错」区分开。
    """
    t = tail or ""
    markers = ("ImportError", "ModuleNotFoundError", "cannot import name",
               "No module named", "DLL load failed")
    if not any(m in t for m in markers):
        return ""
    return ("  ★这不是数据/任务逻辑失败，是**运行环境损坏**（.venv 依赖包文件缺失）\n"
            "    修：双击仓根「诊断修复_运行环境.cmd」，或：\n"
            "        .venv\\Scripts\\python.exe -X utf8 tools\\env_doctor.py --repair\n"
            "    （只补缺失的包，不动代码/数据/库）")


def _footer(name: str, rc: int, dur: float, prog: _Progress, log_path: Path,
            tail: str = "") -> str:
    if prog.done or prog.failed:
        step = " · 步骤：完成 %d / 失败 %d" % (prog.done, prog.failed)
    elif prog.n:
        step = " · 到达第 %d 步" % prog.n
    else:
        step = ""
    bar = "─" * 72
    lines = [
        "",
        bar,
        "  ═══ 任务结束 · %s · rc=%s · 用时 %s%s ═══" % (name, rc, _fmt_dur(dur), step),
    ]
    hint = _env_hint(tail) if rc != 0 else ""
    if hint:
        lines += [bar, hint]
    lines += ["  日志: %s" % _rel(log_path), bar, ""]
    return "\n".join(lines)


def main(argv=None) -> int:
    _safe_stdio()
    _set_console_cp()
    args, extra = _split_argv(sys.argv[1:] if argv is None else argv)
    name = str(args.task).strip()
    source = str(args.source or "scheduled").strip() or "scheduled"
    script = resolve_script(args.script)
    if not script.exists():
        print("[task_run] 脚本不存在：%s" % script, file=sys.stderr)
        return RC_MISSING_SCRIPT

    # ★2026-11-27 P0-1：沙箱分支 —— 不进台账/锁（沙箱只执行"不可信策略"的 run(payload)，
    #   不是计划任务）；契约：脚本必须导出 run(payload)->dict。
    if bool(getattr(args, "sandbox", False)):
        import json as _json
        from data.sandbox_run import run as _sb_run
        try:
            _payload = _json.loads(args.sandbox_payload or "{}")
        except Exception as e:                                  # noqa: BLE001
            print("[sandbox] payload 不是 JSON：%s" % e, file=sys.stderr)
            return 2
        _r = _sb_run(str(script), _payload, timeout=float(args.timeout or 60))
        print(_json.dumps(_r, ensure_ascii=False, indent=1))
        return 0 if _r.get("ok") else (3 if _r.get("timed_out") else 1)

    tr = _load_runs()
    cfg = {}
    if tr is not None:
        try:
            cfg = tr.config()
        except Exception:
            cfg = {}
        try:
            if tr.is_running(name):
                print("[task_run] SKIP %s：已有实例在运行（%s）" % (name, tr.lock_path(name)))
                return 0
        except Exception:
            pass

    # ★2026-12-01 R728：**链式触发的兜底闸门** —— 本日已成功跑过（含"上一任务完成即链式触发"
    #   的那一次）⇒ 墙钟兜底这次秒退。否则「提前 28 分钟」会被「同一晚再跑一遍」吃掉，
    #   业主报的「紧接上一任务完成时间」就成了空话（判据见 data/task_chain.should_skip）。
    try:
        from data import task_chain as _chain
        _skip, _why = _chain.should_skip(name, source)
    except Exception:                                   # noqa: BLE001 —— 永不拖垮任务
        _skip, _why = False, ""
    if _skip:
        print("[task_run] SKIP %s：%s" % (name, _why), flush=True)
        return 0

    try:
        timeout = int(args.timeout or 0)
    except (TypeError, ValueError):
        timeout = 0
    # ★R686：**per-task 超时优先于全局** —— 病史：2026-11-26 21:32 `LWQuant-StockBasic` 在
    #   baostock `login success!` 之后卡死，一直挂到 21600 s（6h，全局 `manual.timeout_sec`）才被杀；
    #   而它正常只要 **23 秒**。23 秒的任务继承 6 小时上限 = "挂死不报警"。
    #   解析顺序：`--timeout` ＞ tasks.yaml 的 `timeout_sec` ＞ 全局 `manual.timeout_sec` ＞ 21600。
    if timeout <= 0:
        try:
            _tsec = _task_timeout_sec(name)
            if _tsec and _tsec > 0:
                timeout = int(_tsec)
                print("[task_run] 超时取任务声明：%s timeout_sec=%s" % (name, timeout), flush=True)
        except Exception:                                   # noqa: BLE001
            pass
    if timeout <= 0:
        try:
            timeout = int((cfg.get("manual") or {}).get("timeout_sec") or 21600)
        except (TypeError, ValueError):
            timeout = 21600

    # ★R360：窗口显隐策略（在打任何输出之前决定，先把黑框藏掉再干活）
    visible, why = console_plan(name, cfg)
    if not visible:
        _hide_console()
    _set_title("%s · %s · 启动中" % (str(_console_cfg(cfg).get("title_prefix") or "LWQuant"), name))

    # ★R345/R360：本次运行的输出日志（归属规则见 module docstring 铁律 6）
    caller_log = (os.environ.get("DSQ_TASK_LOG") or "").strip()
    redirected = (os.environ.get("DSQ_TASK_LOG_REDIRECTED") or "").strip() == "1"
    if caller_log:
        log_path = Path(caller_log)
        own_log = None if redirected else log_path
    else:
        log_path = _run_log_path(name, source)
        own_log = log_path
    try:
        rel_log = str(log_path.relative_to(BASE)).replace("\\", "/")
    except ValueError:
        rel_log = str(log_path).replace("\\", "/")

    ccfg = _console_cfg(cfg)
    lp = live_path(name, cfg)
    started = _now()
    meta = {"name": name, "source": source, "script": _rel(script), "args": list(extra),
            "started": started, "log": rel_log, "visible": bool(visible),
            "visible_why": why, "host": os.environ.get("COMPUTERNAME") or ""}
    prog = _Progress(cfg)
    log_fp = None
    if own_log is not None:
        try:
            own_log.parent.mkdir(parents=True, exist_ok=True)
            log_fp = open(str(own_log), "ab")
        except Exception:
            log_fp = None

    banner_on = bool(ccfg.get("banner", True))
    if banner_on:
        text = _banner(name, source, script, extra, log_path, visible, why, started)
        _forward(sys.stdout, text)
        if log_fp is not None:
            try:
                log_fp.write(text.encode("utf-8", "replace"))
                log_fp.flush()
            except Exception:
                pass

    cmd = build_cmd(script, extra)
    if tr is not None:
        try:
            tr.mark_start(name, source, " ".join(cmd))
        except Exception:
            pass

    t0 = time.time()
    rc, tail, out_all = 1, "", ""
    attempt = 0
    timed_out = False
    try:
        while True:
            # ★R360：每一轮都往日志里打一段分隔（含时间）—— 重试时"哪一轮的报错"一眼可辨；
            #   守卫 I7 也据此判断"确实重跑了一轮"（旧实现靠 _append_run_log 在退出时补这段，
            #   现在改成流式写盘，必须在开跑前就地写，否则被强杀的那轮完全无痕）。
            if log_fp is not None:
                try:
                    log_fp.write(("\n===== attempt %d %s =====\n"
                                  % (attempt, _now())).encode("utf-8"))
                    log_fp.flush()
                except Exception:
                    pass
            base = dict(meta)
            base.update({"phase": "start", "pid": os.getpid(), "updated": _now(),
                         "elapsed_s": 0.0, "attempt": attempt + 1,
                         "steps": prog.steps_payload(),
                         "text": prog.text(time.time() - t0)})
            _live_write(lp, base)
            rc, out_all, timed_out = _stream_once(cmd, name, timeout, cfg, log_fp, prog, lp, meta)
            if timed_out:
                _forward(sys.stderr, "[task_run] TIMEOUT %s（>%ss 已终止）\n" % (name, timeout))
                break
            retry, hit = _retry_decision(rc, out_all, cfg, attempt)
            if not retry:
                break
            attempt += 1
            delay = _retry_delay(cfg)
            _forward(sys.stdout, "[task_run] %s 第 %d 轮 rc=%d（命中 %s：网络类瞬时失败）⇒ %ds 后重试 %d/%d\n"
                     % (name, attempt, rc, hit, delay, attempt, _retry_max(cfg)))
            time.sleep(delay)
        # 尾巴压缩（含 2026-10-09/10 两次修正的完整病史）见 _tail_of()：按整行**从尾部**保留，
        # 保证最后一行报错一定在；300 字上限与 task_runs.mark_end() 的 [:300] 一致，不再二次截断。
        tail = _tail_of(out_all)
        if timed_out:
            # 超时必须**留证**（原实现写死 "timeout after Ns" 会丢掉被杀前那些行）：
            # 前缀放行首，mark_end() 的 [:300] 截尾时首段一定保得住。
            tail = ("timeout after %ss" % timeout) + ((" | " + tail) if tail else "")
    except Exception as e:
        rc = 1
        tail = "%s: %s" % (type(e).__name__, e)
        _forward(sys.stderr, "[task_run] FAIL %s: %s\n" % (name, tail))
    finally:
        dur = time.time() - t0
        if banner_on:
            foot = _footer(name, rc, dur, prog, log_path, tail)
            _forward(sys.stdout, foot)
            if log_fp is not None:
                try:
                    log_fp.write(foot.encode("utf-8", "replace"))
                    log_fp.flush()
                except Exception:
                    pass
        # ★先落台账（end 时间戳必须等于"本任务真正收尾的那一刻"，不能被下面的链式等待推后）
        if tr is not None:
            # ★R797：设计内跳过（非交易日等）标 skipped，页面显示「跳过」而不是「成功/失败」
            _is_skip = _detect_skip(out_all)
            try:
                tr.mark_end(name, rc, dur, source, tail, log=rel_log, skipped=_is_skip)
            except TypeError:                            # 旧签名兼容（log 字段是 R345 增量）
                try:
                    tr.mark_end(name, rc, dur, source, tail)
                except Exception:
                    pass
            except Exception:
                pass
        # ★2026-12-01 R728：**链式触发**（业主「该任务运行时间紧接上一任务完成时间，提升运行效率」）
        #   本任务收尾的这一刻，把「config/tasks.yaml 里 chain.after=本任务」的下游拉起
        #   （schtasks /Run ⇒ 仍是任务计划自己的启动器/独立实例；不改任何触发器登记）。
        #   放在台账之后、日志关闭之前：这行必须同时进控制台与本次运行日志（事后可解释"谁拉的"）。
        try:
            from data import task_chain as _chain
            _chain_lines = _chain.chain_after_run(name, rc, source)
        except Exception as e:                          # noqa: BLE001 —— 永不拖垮任务
            _chain_lines = ["[task_run] 链式触发异常（已忽略）：%s: %s" % (type(e).__name__, e)]
        for _ln in _chain_lines or []:
            _forward(sys.stdout, _ln + "\n")
            if log_fp is not None:
                try:
                    log_fp.write((_ln + "\n").encode("utf-8", "replace"))
                    log_fp.flush()
                except Exception:
                    pass
        if log_fp is not None:
            try:
                log_fp.close()
            except Exception:
                pass
        snap = dict(meta)
        snap.update({"phase": "end", "pid": os.getpid(), "updated": _now(),
                     "elapsed_s": round(dur, 1), "rc": int(rc), "step_no": prog.n,
                     "step": prog.step, "steps_done": prog.done, "steps_failed": prog.failed,
                     "steps": prog.steps_payload(),
                     "lines": prog.lines, "last_line": prog.last,
                     "text": "已结束 · rc=%s · 用时 %s" % (rc, _fmt_dur(dur))})
        _live_write(lp, snap)
        _set_title("%s · %s · 结束 rc=%s（%s）"
                   % (str(ccfg.get("title_prefix") or "LWQuant"), name, rc, _fmt_dur(dur)))
        _forward(sys.stdout, "[task_run] %s rc=%d dur=%.1fs source=%s%s\n"
                 % (name, rc, dur, source, (" log=" + rel_log) if rel_log else ""))
    return int(rc)


if __name__ == "__main__":
    sys.exit(main())
