# -*- coding: utf-8 -*-
"""本地自动开发驱动（dev_auto）— 用户指定的"脚本自动给自己发指令实现连续写"

背景：WorkBuddy automation 的定时触发在当前环境不可靠（用户实测需手动点），
且无公开 CLI 可从外部唤醒会话。本脚本用 Windows 计划任务调度，实现：

  1) 确定性工作全自动：数据更新/质量检查/进度快照（不需要 AI 的部分脚本自己跑）
  2) "给自己发指令"：把"下一步需要 AI 处理的任务"以标准格式写入 待办队列.md
     —— WorkBuddy 会话（automation 触发 或 用户打开会话）读取队列即续写，
        形成"脚本驱动 → 会话续写 → 脚本再驱动"的连续闭环
  3) 夜间自动运行：计划任务注册为每天 22:00 起每 4 小时（22/02/06/10/14/18）
  4) ★熔断机制（fail-safe）：出现停止条件时自动断开，防止死循环/失控
     - 手动熔断：python dev_auto.py --stop（或创建 STOP.md）
     - 自动熔断：连续 3 轮进度无变化 / 单轮异常 ≥5 次 / 每轮超时 60 分钟
     - 熔断后自动禁用计划任务（LWQuant-DevDriver /Disable），彻底断开
     - 恢复：python dev_auto.py --reset
  5) ★学习笔记监控：用户会持续往项目根目录《课程笔记_*》文件夹放学习笔记
     - 每轮自动扫描，检测"新增/改动"的笔记文件（指纹：大小+修改时间）
     - 发现新笔记 → 自动追加到待办队列.md（【笔记吸收】任务）
     - WorkBuddy 会话读到后：读笔记 → 评估对 DSHQuant 的价值 → 落地
     - 首次运行只建立基线（不排队），只对基线之后的更新排队

用法：
  python dev_auto.py --sched     计划任务模式：熔断检查+更新+快照+笔记监控+生成 AI 待办
  python dev_auto.py --notes     仅笔记监控（扫描学习文件夹，新笔记入待办队列）
  python dev_auto.py --update    仅确定性数据更新（M1 管道就绪后启用）
  python dev_auto.py --bridge    桥接模式（会话调用）：输出待办队列给 AI 执行
  python dev_auto.py --status    查看进度/队列/熔断状态
  python dev_auto.py --stop      熔断：停止循环（写 STOP.md + 状态文件；默认**不**禁用计划任务）
  python dev_auto.py --reset     恢复：清除熔断标记（无需管理员；若计划任务已被禁用则尝试启用，需管理员）
"""
import argparse

# ★2026-08-13 黑框隐藏（总指挥要求：计划任务/常驻进程不弹黑框，运行完自动关闭不留窗）
try:
    import ctypes
    _h = ctypes.windll.kernel32.GetConsoleWindow()
    if _h:
        ctypes.windll.user32.ShowWindow(_h, 0)
except Exception:
    pass

import hashlib
import json
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent
PROJECT = BASE.parent                       # 项目根目录（桌面DeepSeek HARNESS Quant）
PY = sys.executable
try:                                     # 子步骤统一走仓库自带 Python（详见 data/py_runtime.py）
    sys.path.insert(0, str(BASE))
    from data.py_runtime import repo_python
    PY = repo_python()
except Exception:
    pass

PROGRESS = BASE / "进度.md"
QUEUE = BASE / "待办队列.md"
LOG_DIR = BASE / "logs"
LOG_DIR.mkdir(exist_ok=True)

# ---- 学习笔记监控配置 ----
NOTES_PATTERNS = ["学习笔记", "课程笔记_*"]   # 项目根目录下的学习文件夹（新结构：学习笔记/，含原文/子目录）
NOTES_FP_FILE = LOG_DIR / "notes_fingerprint.json"   # 笔记指纹（检测新增/改动）
NOTES_LOG = LOG_DIR / "notes_absorb.log"             # 笔记吸收记录
NOTES_EXT = (".md", ".py", ".txt")

# ---- 熔断配置 ----
STOP_FILE = BASE / "STOP.md"                 # 手动熔断标记文件
STATE_FILE = LOG_DIR / "breaker_state.json"  # 熔断状态（自动熔断记录）
TASK_NAME = "LWQuant-DevDriver"              # Windows 计划任务名
MAX_STALE_ROUNDS = 3                          # 连续 N 轮进度无变化 → 自动熔断
MAX_ERRORS_PER_RUN = 5                        # 单轮异常 ≥N 次 → 熔断
# ★2026-10-10 业主报障「LWQuant-DevDriver 已禁用」：预算 60 分钟与实际严重不符 ——
#   实测正常轮次 29–70 分钟、最长 ~102 分钟（logs/dev_auto.log：02:00→02:48/02:54、
#   06:00→06:27/06:33/06:47、10:00→10:29/11:09/11:42），而**超时检查在轮末**
#   ⇒ 11:09:18 那轮是先打「数据更新: 本轮完成」**再**判超时并熔断 = 误杀一个已经跑完的轮次。
#   150 分钟短于 4h 周期（不会跨轮重叠），给长轮次留足余量。
RUN_TIMEOUT_MIN = 150                         # 每轮超时（分钟；超预算**不再**自动禁用计划任务，见 _set_breaker）
RUN_TIMEOUT_STRIKES = 2                       # 连续 N 轮超预算才熔断（单次抖动不熔断）
BREAKER_DISABLE_TASK = False                  # 熔断时是否顺手禁用计划任务（★默认 False，理由见 _set_breaker）


def log(msg):
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}"
    print(line)
    with open(LOG_DIR / "dev_auto.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")


_SKIPPED_PRIVATE = []


def _skip_missing(script) -> bool:
    """报告/看板类私有模块不在开源包内 → 调用前先判存在，**静默**跳过。

    ★2026-09-13 新增：本安装 report/ 下只有 daily_signal.py（其余 16 个看板/档案/导出
    生成器属主系统私有模块，开源包未含）→ 原实现每轮打 15+ 条 can't open file 失败。
    ★2026-11-18 R365：改为**完全静默**（只记入 `_SKIPPED_PRIVATE` 去重，不再上屏）——
    这些模块不存在是**常量事实**，每轮往任务窗口打「跳过（本安装未含模块…）」属噪声；
    旧看板页已由 ui_v2 实时页替代（见 config/page_inventory.yaml）。
    """
    if Path(script).exists():
        return False
    name = Path(script).name
    if name not in _SKIPPED_PRIVATE:
        _SKIPPED_PRIVATE.append(name)
    return True


# ---------------- ★熔断机制（fail-safe） ----------------

def _read_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def _write_state(state: dict):
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


# ·★2026-10-07 R1 修复：**通道不可用 != 任务启用**。
#   原 _task_enabled() 只做「输出里没有『禁用/Disabled』就是启用」，于是把**查询失败**
#   也当成「启用中」：非提权的 schtasks /Query 一旦拒绝，函数恒返回 True => --status
#   恒显示「启用中」（假绿），而真实状态可能是 Disabled 甚至任务根本不存在。
#   本机实测（_tmp/audit_r1/p0_schtasks_probe.py）：schtasks /Query /TN <name> /FO LIST
#   在非提权进程下**可读**，而 /Change（写）返回 「ERROR: Access is denied.」 rc=1 ——
#   即「读得到状态、改不动状态」。因此把状态探测改成**显式五态**，未知就是未知。
TASK_FIVE_STATES = ("enabled", "disabled", "unknown", "missing", "error")
_TASK_STATE_CN = "禁用"           # schtasks 中文输出的状态词
_TASK_STATE_EN = "disabled"       # schtasks 英文输出的状态词（本机实测为英文标签）

# ★2026-10-10（R339）：状态解析收敛到**单一真源** `data/sched_tasks.py`，本文件不再自写第二份判据。
#   本机实测坐实两条（见 docs/数据边界全量明细.md 第 46 条）：
#   ① `schtasks /Query /TN <名> /FO LIST` 的**字段标签随有无控制台切语言** ——
#      有控制台=英文 `Status: Disabled`；计划任务 / CREATE_NO_WINDOW 等无控制台环境=中文
#      `模式: 已禁用`（GBK）。同一台机器、同一条命令，两种文本。
#   ② **不能**用「整块找『禁用/Disabled』字样」判状态：`/V` 的每个块里都有
#      `Idle Time: Disabled`（2026-10-09 已坐实会把 28/29 条 Ready 任务全判成禁用）。
#   ⇒ 只认**状态字段的值**（Status/状态/模式）；解析器借用 data.sched_tasks，漂移由守卫钉住。
try:
    from data import sched_tasks as _sched_tasks      # 仓库根已在 sys.path（见文件头）
except Exception:                                     # noqa: BLE001
    _sched_tasks = None

_RE_STATUS_FALLBACK = re.compile(r"(?mi)^\s*(?:Status|\u72b6\u6001|\u6a21\u5f0f):\s*([^\r\n]*)")


def _status_field(blob: str) -> str:
    """从 schtasks 输出里取**状态字段的值**（Status / 状态 / 模式，中英双语）；取不到 ⇒ ""。"""
    rx = getattr(_sched_tasks, "_RE_STATUS", None) or _RE_STATUS_FALLBACK
    m = rx.search(blob or "")
    return (m.group(1).strip().lower() if m else "")


def _state_is_disabled(value: str) -> bool:
    """状态字段的值是否表示「已禁用」（走 data.sched_tasks 的同一判据，中英双语）。"""
    fn = getattr(_sched_tasks, "status_is_disabled", None)
    if fn is not None:
        return bool(fn(value))
    st = str(value or "").strip().lower()
    return st.startswith("disab") or ("\u7981\u7528" in st)


def _task_state(rc: int = None, out: bytes = b"", err: bytes = b"") -> str:
    """计划任务五态探测：enabled / disabled / unknown / missing / error。

    传参则为纯解析（供回归测试注入字节）；不传参则**真跑一次** schtasks /Query。

    · enabled  —— 查询成功且**状态字段**不是「已禁用」
    · disabled —— 查询成功且状态字段是「已禁用 / Disabled」（中英双语都认）
    · unknown  —— 查询成功但**读不到状态字段**（如实说"不可知"，不猜成 enabled ——
                  旧实现正是"没有禁用字样就算启用"，在查询被拒/格式变化时给出假绿），
                  或查询失败但**不是**「不存在」（典型：Access is denied.，读权限不足）
    · missing  —— 查询失败且报「找不到/does not exist」（任务确实未注册）
    · error    —— 调用异常（schtasks.exe 缺失等）
    """
    if rc is None:
        try:
            r = subprocess.run(["schtasks", "/Query", "/TN", TASK_NAME, "/FO", "LIST"],
                               capture_output=True, timeout=15)
            rc, out, err = r.returncode, r.stdout or b"", r.stderr or b""
        except Exception:
            return "error"
    blob = out.decode("gbk", errors="replace") + err.decode("gbk", errors="replace")
    if rc == 0:
        val = _status_field(blob)
        if not val:
            log("⚠ 读不到计划任务状态字段（%s）：按「不可知」处理，不猜" % TASK_NAME)
            return "unknown"
        return "disabled" if _state_is_disabled(val) else "enabled"
    low = blob.lower()
    if ("找不到" in blob) or ("不存在" in blob) or ("does not exist" in low) or ("cannot find the file" in low):
        return "missing"
    return "unknown"


def _task_enabled() -> bool:
    """是否**确认**启用（五态里只有 enabled 算 True）。

    ·★与旧实现的差别：unknown（查询被拒/调用异常）**不再**返回 True —— 把「不知道」
    说成「启用中」正是本机导致 --status 假绿的根因；现在由上层如实披露原因。
    """
    return _task_state() == "enabled"


_TASK_STATE_HINT = {
    "unknown": "查询被拒（非提权进程读不到，需管理员命令行看 schtasks /Query /TN " + TASK_NAME + "）",
    "error": "schtasks 调用异常",
    "missing": "未注册",
}


def _set_task_rc(enabled: bool) -> dict:
    """启用/禁用计划任务，返回 {"rc", "ok", "err"}（rc=None 表示调用异常）。

    ★2026-10-10：把 rc 也带出来。旧实现只回一个 bool，于是"写调用成功、但紧随其后的复核
    读到旧值"时，日志只能写「禁用失败」，**看不到 schtasks 到底返回了几** ——
    本机 11:09:18 那次实际 rc=0（任务确实被禁用了），日志却写「禁用失败（请手动确认）」。
    """
    flag = "/Enable" if enabled else "/Disable"
    try:
        r = subprocess.run(["schtasks", "/Change", "/TN", TASK_NAME, flag],
                           capture_output=True, timeout=15)
        err = (r.stderr or b"").decode("gbk", errors="replace").strip()
        return {"rc": r.returncode, "ok": r.returncode == 0, "err": err}
    except Exception as e:
        log(f"计划任务 {flag} 调用异常: {e}")
        return {"rc": None, "ok": False, "err": str(e)}


def _set_task(enabled: bool) -> bool:
    """兼容旧签名（只回 bool）；需要 rc 的新代码请用 `_set_task_rc`。"""
    return bool(_set_task_rc(enabled)["ok"])


def _confirm_task_state(target: str, budget: float = 10.0) -> str:
    """写后复核：**重读到截止时间**，返回最后一次读到的状态。

    ★2026-10-10 实测坐实（业主报障「LWQuant-DevDriver 已禁用」的根因之一）：
      11:09:18 那次熔断对任务执行了 `/Change /Disable`，**任务定义真的被改写并生效**
      （`C:\\Windows\\System32\\Tasks\\LWQuant-DevDriver` 的 mtime = 同一秒），
      但紧随其后的**单次** `/Query` 读回 `Status: Enabled` ⇒ 旧实现把这次**成功**写成
      「计划任务**禁用失败**（schtasks /Change /Disable 未成功）—— 请手动确认」，
      state 文件也记成 `task_state: enabled`（与现状矛盾）。
      Task Scheduler 的「写 → 读」有延迟/缓存 ⇒ 复核必须重试到截止时间，一次读不能定生死。
    """
    deadline = time.time() + max(0.0, float(budget))
    st = _task_state()
    while st != target and time.time() < deadline:
        time.sleep(0.5)
        st = _task_state()
    return st


def breaker_active() -> bool:
    """是否处于熔断状态：STOP.md 存在 或 状态文件标记熔断"""
    if STOP_FILE.exists():
        return True
    st = _read_state()
    return bool(st.get("breaker"))


def _set_breaker(reason: str, auto: bool):
    """触发熔断：写 STOP.md + 状态文件；**默认不动计划任务**（见下方设计说明）。

    ★2026-10-10 改设计（业主报障「LWQuant-DevDriver 已禁用」的根因）：
      原实现在熔断时会 `/Change /Disable` 掉计划任务（注释写"彻底断开"）。但 `/Disable`
      在本机是**单程票** —— 该任务以管理员身份注册，`/Change /Enable` 在非提权会话里被拒
      （实测 `ERROR: Access is denied.` rc=1）⇒ 一次自动熔断就把自动循环变成
      "必须人工提权才能恢复"的状态（业主看到的「已禁用」正是这么来的）。
      而熔断想要的语义（**停止继续跑**）已经由 `run_sched()` 开头的跳过分支达成：
      标记在，之后每轮只写一行「熔断中，本轮跳过」就退出，不烧 CPU、不再改数据。
      ⇒ 默认只写标记 + 如实告诉业主恢复方式（`python dev_auto.py --reset`，**无需管理员**）。
      需要"彻底断开"时把 `BREAKER_DISABLE_TASK` 置 True（保留原能力，且复核已改成
      `_confirm_task_state`：重读到截止时间，不再把成功的写读成失败）。
    """
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    STOP_FILE.write_text(
        f"# 熔断标记（STOP）\n\n- 触发时间：{ts}\n- 原因：{reason}\n"
        f"- 来源：{'自动' if auto else '手动'}\n"
        f"- 循环状态：已暂停（此后每轮只写一行「熔断中，本轮跳过」即退出）\n\n"
        f"> 恢复：删除本文件与 `logs/breaker_state.json`，或运行 `python dev_auto.py --reset`"
        f"（**无需管理员**：本版本熔断不再禁用计划任务）。\n",
        encoding="utf-8")
    # ·★2026-10-07 R1：如实记录"到底断开没有"（`--status` 要能看到真实原因）。
    # ·★2026-10-10：复核改成"重读到截止时间"，并记录 schtasks 的 rc。
    _st = _task_state()
    rec = {"breaker": True, "reason": reason, "auto": auto, "at": ts,
           "task": TASK_NAME,               # ★带任务名：页面/--status 才能逐行匹配到这是谁被熔断
           "task_state": _st, "disable_ok": None, "write_rc": None,
           "disabled_task": False, "timeout_min": RUN_TIMEOUT_MIN}
    if BREAKER_DISABLE_TASK and _st in ("enabled", "unknown"):
        w = _set_task_rc(False)
        rec["write_rc"] = w["rc"]
        _st2 = _confirm_task_state("disabled")
        rec["task_state"] = _st2
        rec["disabled_task"] = (_st2 == "disabled")
        rec["disable_ok"] = rec["disabled_task"]
        if rec["disabled_task"]:
            log(f"★熔断触发[{reason}]：计划任务已禁用（写 rc={w['rc']}，复核 Status=Disabled）")
        else:
            log(f"★熔断触发[{reason}]：计划任务**禁用未确认**（写 rc={w['rc']}，复核仍是 {_st2}）"
                + (f"；stderr={w['err'][:80]}" if w.get("err") else ""))
    else:
        log(f"★熔断触发[{reason}]：循环已暂停（之后每轮直接跳过，不再继续跑）")
        log(f"  计划任务状态={_st} · 本版本**不**自动禁用计划任务"
            f"（禁用后必须管理员才能恢复；熔断只写标记，恢复免管理员）")
    _write_state(rec)
    log("熔断原因已写入 STOP.md / " + STATE_FILE.name
        + "（恢复: python dev_auto.py --reset，无需管理员）")


def _reset_task_reason() -> str:
    """清除熔断后**重启用计划任务**，返回需要披露的原因（"" = 真恢复了）。

    ★2026-10-07 R1 修复：旧 clear_breaker() **无条件**打印
    「★熔断已清除，计划任务已启用，循环恢复」—— 而本机实测 `schtasks /Change /Enable`
    在非提权进程下返回 `ERROR: Access is denied.` (rc=1) ⇒ 计划任务**仍是 Disabled**，
    但用户看到的是「循环恢复」：**loud success on silent failure**。
    现在改为「先做、后验、再报」：只有读回 `enabled` 才敢说已恢复。
    """
    st = _task_state()
    if st == "enabled":
        return ""
    if st == "unknown":
        log("计划任务状态不可知（" + _TASK_STATE_HINT.get("unknown", "") + "）：先尝试启用再复核")
    ok = _set_task(True)
    st2 = _confirm_task_state("enabled")        # ★重读到截止时间（写→读有延迟，一次读不算数）
    if st2 == "enabled":
        return ""
    if st2 == "disabled":
        return ("计划任务 " + TASK_NAME + " **仍为 Disabled**（schtasks /Change /Enable " +
                ("成功但复核仍禁用" if ok else "被拒：非提权进程无法改任务计划") +
                "） ⇒ 循环**不会**自动恢复，请以**管理员**身份执行：" +
                "schtasks /Change /TN \"" + TASK_NAME + "\" /Enable  或  " +
                "双击仓库根的「一键修复_计划任务与巡检.cmd」（弹 UAC 点「是」）  或  " +
                "python scripts/install_tasks.py --install")
    if st2 == "missing":
        return ("计划任务 " + TASK_NAME + " **未注册** ⇒ 请以管理员身份跑：" +
                "python scripts/install_tasks.py --install")
    if st2 == "unknown":
        return ("计划任务 " + TASK_NAME + " 状态**不可知**（" + _TASK_STATE_HINT.get("unknown", "") +
                "） ⇒ 请以管理员身份复核：schtasks /Query /TN \"" + TASK_NAME + "\" /FO LIST")
    return "计划任务 " + TASK_NAME + " 状态=error（schtasks 调用异常）⇒ 请人工复核"


def clear_breaker():
    """恢复：清除熔断标记 + **验证后**启用计划任务（做不到就如实说不）"""
    if STOP_FILE.exists():
        STOP_FILE.unlink()
    if STATE_FILE.exists():
        STATE_FILE.unlink()
    why = _reset_task_reason()
    if why:
        log("★熔断标记已清除（STOP.md / breaker_state.json 已删）")
        log("★但循环**未**恢复：" + why)
    else:
        log("★熔断已清除，计划任务已启用（复核 Status=Ready），循环恢复")


def _progress_fingerprint() -> str:
    if not PROGRESS.exists():
        return ""
    return hashlib.md5(PROGRESS.read_text(encoding="utf-8").encode()).hexdigest()


def _check_no_progress():
    """自动熔断-1：连续 MAX_STALE_ROUNDS 轮进度无变化（死循环检测）"""
    st = _read_state()
    fp = _progress_fingerprint()
    last_fp = st.get("last_progress_fp", "")
    stale = st.get("stale_rounds", 0)
    if fp and fp == last_fp:
        stale += 1
    else:
        stale = 0
    st["last_progress_fp"] = fp
    st["stale_rounds"] = stale
    _write_state(st)
    if stale >= MAX_STALE_ROUNDS:
        _set_breaker(f"连续 {stale} 轮进度无变化（疑似死循环）", auto=True)
        return True
    if stale >= 1:
        log(f"[预警] 进度连续 {stale} 轮无变化（{MAX_STALE_ROUNDS} 轮触发熔断）")
    return False


def _check_errors(errors: int):
    """自动熔断-2：单轮异常次数超限"""
    if errors >= MAX_ERRORS_PER_RUN:
        _set_breaker(f"单轮异常 {errors} 次（阈值 {MAX_ERRORS_PER_RUN}）", auto=True)
        return True
    return False


# ---------------- 进度与待办队列 ----------------

def read_tail(path: Path, n: int = 15) -> str:
    if not path.exists():
        return "(文件不存在)"
    return "\n".join(path.read_text(encoding="utf-8").splitlines()[-n:])


def push_todo(tasks: list):
    """把 AI 待办任务写入队列（★合并模式：保留已有未完成项，去重追加，不覆盖会话维护的任务）
    ★2026-08-13 #230 修复：原只保留 `- [ ]` 行——`> ✅` 推进记录与 `- [x]` 完成项在每次链合并时
      被清空（02:11 已发生：25 条推进记录丢失）→ 保留全部非待办行（`> ` 注释/`- [x]`/说明行）"""
    existing = []
    keep_lines = []
    if QUEUE.exists():
        for line in QUEUE.read_text(encoding="utf-8").splitlines():
            if line.startswith("- [ ]"):
                existing.append(line[6:].strip())
            elif line.strip() and not line.startswith("# AI 待办队列"):
                keep_lines.append(line)   # ★保留 `> ✅` 推进记录 / `- [x]` 完成项 / 说明行
    merged, seen = [], set()
    for t in existing + tasks:
        if t not in seen:
            merged.append(t)
            seen.add(t)
    with open(QUEUE, "w", encoding="utf-8") as f:
        f.write(f"# AI 待办队列（dev_auto 合并更新 {datetime.now():%Y-%m-%d %H:%M}）\n\n"
                f"> WorkBuddy 会话读取本队列即续写开发。完成一项勾选一项。\n\n")
        if keep_lines:
            f.write("\n".join(keep_lines) + "\n\n")
        f.write("\n".join(f"- [ ] {t}" for t in merged) + "\n")
    log(f"已合并待办队列: 保留 {len(existing)} 项 + 新增 {len(merged) - len(existing)} 项 → 待办队列.md"
        f"（保留注释 {len(keep_lines)} 行）")


def append_todo(task: str) -> bool:
    """追加单个待办任务（不覆盖已有队列，避免丢会话手工更新）"""
    if QUEUE.exists():
        content = QUEUE.read_text(encoding="utf-8")
        if task in content:
            return False  # 已存在，不重复排队
        with open(QUEUE, "a", encoding="utf-8") as f:
            f.write(f"- [ ] {task}\n")
    else:
        with open(QUEUE, "w", encoding="utf-8") as f:
            f.write(f"# AI 待办队列（dev_auto 自动生成 {datetime.now():%Y-%m-%d %H:%M}）\n\n"
                    f"> WorkBuddy 会话读取本队列即续写开发。完成一项勾选一项。\n\n"
                    f"- [ ] {task}\n")
    log(f"已追加待办: {task[:60]}...")
    return True


# ---------------- 学习笔记监控（用户持续放笔记 → 自动入队吸收） ----------------

def _notes_fingerprint() -> dict:
    """计算学习文件夹全部文件的指纹 {相对路径: "大小_修改时间"}"""
    cur = {}
    for pat in NOTES_PATTERNS:
        for d in sorted(PROJECT.glob(pat)):
            if not d.is_dir():
                continue
            for f in sorted(d.rglob("*")):
                if f.is_file() and f.suffix.lower() in NOTES_EXT:
                    try:
                        st = f.stat()
                        cur[str(f.relative_to(PROJECT))] = f"{st.st_size}_{int(st.st_mtime)}"
                    except Exception:
                        pass
    return cur


def scan_notes() -> list:
    """扫描学习文件夹，返回新增/改动的笔记相对路径列表。

    首次运行（无指纹文件）只建立基线，不返回任何文件——
    之后每次对比基线，检测新增或修改的笔记，交给会话吸收。
    """
    cur = _notes_fingerprint()
    prev = {}
    if NOTES_FP_FILE.exists():
        try:
            prev = json.loads(NOTES_FP_FILE.read_text(encoding="utf-8"))
        except Exception:
            prev = {}

    if not prev:  # 首次：只建基线
        NOTES_FP_FILE.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
        log(f"笔记监控: 首次建立基线（{len(cur)} 个文件），后续检测更新")
        return []

    new_files = [rel for rel, fp in cur.items() if prev.get(rel) != fp]
    NOTES_FP_FILE.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")

    removed = [rel for rel in prev if rel not in cur]
    if removed:
        log(f"笔记监控: 移除 {len(removed)} 个文件（{removed[:3]}...）")
    return new_files


def run_notes_check():
    """笔记监控主流程：扫描 → 新笔记入待办队列 + 记日志"""
    log("== 笔记监控 ==")
    try:
        new = scan_notes()
        if not new:
            log("笔记监控: 无新增/改动笔记")
            return
        desc = "；".join(new[:5]) + ("；..." if len(new) > 5 else "")
        task = (f"【笔记吸收】发现 {len(new)} 个学习笔记更新（{desc}）→ "
                f"读项目根目录《课程笔记_*》文件夹对应笔记，评估对 DSHQuant 的价值："
                f"有用的落地（更新 params.yaml/代码/主文档/待办），无用的忽略并说明理由")
        ok = append_todo(task)
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(NOTES_LOG, "a", encoding="utf-8") as f:
            f.write(f"[{ts}] {'入队' if ok else '已存在'} {len(new)} 个: {desc}\n")
        log(f"笔记监控: 发现 {len(new)} 个更新 → {'已入待办队列' if ok else '队列中已存在'}")
    except Exception as e:
        log(f"笔记监控异常: {e}")


# ---------------- M3 自动触发（M2 完成后自动跑因子验证） ----------------

M2_LOCK = BASE / "data" / "logs" / "bulk_load.lock"     # 锁文件存在 = 下载实例在跑
BULK_LOG = BASE / "logs" / "bulk_load.log"
M3_SCRIPT = BASE / "validation" / "m3_validate.py"
M3_REPORT = BASE / "output" / "因子有效性报告.md"
M3_MARKER = BASE / "logs" / "m3_done.marker"             # 防重复触发标记


def _m2_finished() -> bool:
    """M2 是否已完成：日志【最后一行】为"批量下载完成" 且 无下载实例在跑。

    注意：不能用"全文包含"判断——中途的小样本测试（--limit 20）也会写完成标记，
    会误判全量已完成。只有日志末尾是完成标记才算本轮全量收尾。
    ★#400 锁文件残留修复：锁文件存在 ≠ 实例在跑——锁里是 PID，PID 已死=陈旧残留
    （bulk_loader 的 acquire 语义就是"PID 死=锁失效"，此处不能只看文件存在）。
    """
    if M2_LOCK.exists():
        try:
            pid_str = M2_LOCK.read_text(encoding="utf-8").strip()
            if pid_str.isdigit() and _pid_alive(int(pid_str)):
                return False                             # 锁里 PID 真存活 → 实例在跑
            # PID 已死/非数字 → 陈旧残留锁，视为无实例在跑，继续判断日志
        except Exception:
            pass
    if not BULK_LOG.exists():
        return False
    lines = [l for l in BULK_LOG.read_text(encoding="utf-8", errors="ignore").splitlines() if l.strip()]
    return bool(lines and "== 批量下载完成 ==" in lines[-1])


def _pid_alive(pid: int) -> bool:
    """检查 PID 对应进程是否存活（Windows tasklist 查询，与 bulk_loader._pid_alive 一致）"""
    try:
        import subprocess
        r = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV"],
            capture_output=True, timeout=15)
        out = r.stdout.decode("gbk", errors="ignore")
        return str(pid) in out
    except Exception:
        return False  # 查询失败时保守认为不存活（允许继续）


def run_m3_trigger():
    """M2 完成后自动触发 M3 因子验证（幂等：有标记则跳过）"""
    log("== M3 触发检查 ==")
    if not _m2_finished():
        log("M3 触发: M2 未完成（无完成标记或下载实例在跑），本轮不触发")
        return
    if M3_MARKER.exists():
        log(f"M3 触发: 已完成过（标记 {M3_MARKER.name} 存在），跳过")
        return
    log("★M2 已完成 → 自动触发 M3 因子验证...")
    import subprocess
    try:
        # 参数构造：报告未生成时用快速模式（抽样 200 只验证逻辑），已生成则全量
        cmd = [PY, str(M3_SCRIPT)]
        if not M3_REPORT.exists():
            cmd.append("--quick")
        r = subprocess.run(cmd, cwd=str(BASE), capture_output=True, text=True,
                           timeout=1800, encoding="utf-8", errors="replace")
        out = (r.stdout or "")[-2000:]
        log(f"M3 触发结果: exit={r.returncode}\n{out}")
        if r.returncode == 0:
            M3_MARKER.write_text(
                f"M3 因子验证完成 {datetime.now():%Y-%m-%d %H:%M:%S}\n"
                f"报告: {M3_REPORT}\n", encoding="utf-8")
            log("★M3 因子验证完成，报告已生成 → output/因子有效性报告.md")
        else:
            log(f"M3 运行失败 exit={r.returncode}（下次自动重试，不写标记）")
    except Exception as e:
        log(f"M3 触发异常: {e}")


# ---------------- 确定性更新（M1 管道就绪后启用） ----------------

def run_update():
    """确定性数据更新：数据审计（风控前置）+ 因子池巡检（挖→抓→测）"""
    log("== run_update ==")
    # 0) ★Deck 守护（2026-08-10：桌面门户自愈，挂了自动拉起）
    #    ★2026-11-18 R369：`--no-side` + timeout 60→180 ——
    #    18:00 实测 `Deck 守护失败: ensure_deck.py timed out after 60 seconds`：
    #    ensure_deck 在 Deck 健康检查**之前**顺带跑 harness/watcher/keep_awake/ETF 兜底，
    #    其中 `scripts/ensure_harness.py` 单步实测 **60s** 未返回 ⇒ 必然超时；
    #    而 dev_auto 只需要「Deck 在不在，不在就拉起」。侧任务仍由 LWQuant-DeckGuard
    #    （每 30min 无参 ensure）完整负责。
    try:
        import subprocess as _sp
        _rd = _sp.run([PY, "-X", "utf8", str(BASE / "deck" / "ensure_deck.py"), "--no-side"],
                      capture_output=True, text=True, timeout=180, encoding="utf-8", errors="replace")
        _out = ((_rd.stdout or "") + (" " + _rd.stderr if _rd.stderr else "")).strip()
        log(f"Deck 守护(--no-side): {_out or '无输出'} (rc={_rd.returncode})")
    except Exception as _e:
        log(f"Deck 守护失败: {type(_e).__name__}: {_e}")
    # 1) 数据审计（风控前置闸门）
    try:
        from risk.data_audit import DataAuditor, _load_config
        auditor = DataAuditor(_load_config())
        r = auditor.run(quick=True)
        # ★F2 断链修复（2026-08-10）：run 后必须 save_report，否则 report/data_audit_report.json 永远旧
        try:
            auditor.save_report(r)
        except Exception as _se:
            log(f"审计报告保存失败: {_se}")
        log(f"数据审计(quick): 健康度 {r['health']}/100 "
            f"(PASS {r['n_pass']}/WARN {r['n_warn']}/FAIL {r['n_fail']}) "
            f"[{r['elapsed_sec']}s]")
        if r["fails"]:
            log(f"★数据审计 FAIL: {r['fails']} → 数据不可信，修复清单见待办队列（F-1/F-2）")
        else:
            log("数据审计通过 → 数据可信，可进入策略/回测")
    except Exception as e:
        log(f"数据审计失败: {e}")
    # 2) 因子池巡检（抓数据 → 评估候选/巡检 active → 报告）
    #    ★2026-09-13 加固：原实现把 fetch/evaluate/write_report 放在同一个 try 里——
    #    外部数据源（FRED EPU，本机不可达）一失败就整块跳出，**报告永不落盘**
    #    （report/factor_pool_report.json 恒滞后）。改为分步容错：抓取/评估失败只记日志，
    #    最后必定写报告（空池也是有效状态，供 health_check/门户显示真实池规模）。
    try:
        from factors.pool.lifecycle import fetch_policy_data, evaluate_pool, write_report
        from factors.pool.registry import FactorRegistry
        reg = FactorRegistry()
        try:
            n = fetch_policy_data()
            log(f"因子池: 政策数据刷新 {n} 条")
        except Exception as _e:
            log(f"因子池: 政策数据抓取失败（外部源不可达？）{str(_e)[:80]} → 用现有数据继续")
        try:
            results = evaluate_pool(reg)
            actives = [x for x in reg.list_factors(status="active")]
            log(f"因子池评估 {len(results)} 个，活跃因子 {len(actives)} 个: {[f['name'] for f in actives]}")
        except Exception as _e:
            log(f"因子池: 评估失败 {str(_e)[:80]} → 跳过评估")
        try:
            write_report(reg)
            log(f"因子池报告已更新: report/factor_pool_report.json（池规模 "
                f"{reg.stats().get('total', 0)}）")
        except Exception as _e:
            log(f"因子池: 报告写入失败 {str(_e)[:80]}")
    except Exception as e:
        log(f"因子池巡检失败: {e}")
    # 3) 每日信号（v3 口径）+ 看板（数据驱动版）
    try:
        import subprocess
        r = subprocess.run(
            [PY, "-X", "utf8", str(BASE / "report" / "daily_signal.py")],
            capture_output=True, text=True, timeout=600, encoding="utf-8", errors="replace")
        out = (r.stdout or "")[-800:]
        log(f"每日信号(v3): exit={r.returncode} {out.strip()[:200]}")
        if not _skip_missing(BASE / "report" / "dashboard.py"):
            r2 = subprocess.run(
                [PY, "-X", "utf8", str(BASE / "report" / "dashboard.py")],
                capture_output=True, text=True, timeout=300, encoding="utf-8", errors="replace")
            log(f"看板更新: exit={r2.returncode} {((r2.stdout or '')[-200:]).strip()}")
    except Exception as e:
        log(f"每日信号/看板失败: {e}")
    # 4) Tushare 精确版历史市值增量（--one：每轮尝试拉 1 个月，72 轮 ≈ 12 天补齐 hist_mv_ts，
    #    与后台连续版互不冲突；反推版 hist_mv 已用于 PIT 验收）
    #    ★2026-11-18 R365：未配置 token 时**静默跳过**（原来 `_pro` 抛异常、stdout 为空，
    #    日志只剩「Tushare 市值增量: 无输出」；本地 hist_mv 才是主用口径，精确版是可选补强）。
    try:
        from data.fetcher_tushare import token_configured as _ts_ready
        if _ts_ready():
            import subprocess
            r3 = subprocess.run(
                [PY, "-X", "utf8", str(BASE / "data" / "fetcher_hist_mv.py"), "--one"],
                capture_output=True, text=True, timeout=120, encoding="utf-8", errors="replace")
            out3 = (r3.stdout or "")[-300:].strip()
            log(f"Tushare 市值增量: {out3.splitlines()[-1] if out3 else '无输出'}")
    except Exception as e:
        log(f"Tushare 市值增量失败: {e}")
    # 5) 模拟盘信号跟踪（S1：每日 v3 信号 → 模拟净值累积，幂等）
    try:
        import subprocess
        r4 = subprocess.run(
            [PY, "-X", "utf8", str(BASE / "strategy" / "paper_tracker.py")],
            capture_output=True, text=True, timeout=300, encoding="utf-8", errors="replace")
        out4 = (r4.stdout or "")[-200:].strip()
        log(f"模拟盘跟踪: {out4.splitlines()[-1] if out4 else '无输出'}")
    except Exception as e:
        log(f"模拟盘跟踪失败: {e}")
    # 5.1) ★#417 模拟盘月度双轨回测（sim_tracks——config 轨 vs pitch 轨；paper_tracker 是每日信号，
    #   sim_tracks 是月度回测，之前漏入调度导致 sim_tracks.json 停 08-09/08-10）。每周一跑一次即可（月度粒度）
    #   ★2026-09-13：timeout 600→1800s。全区间（2020-01 起 ~70 期）逐期重算滚动因子实测
    #   约 14 分钟（口径一致性优先，repo 已明确不采用 precompute 快路径）→ 600s 必然超时，
    #   这正是 sim_tracks 长期滞后/空产物的原因之一。
    try:
        if datetime.now().weekday() == 0:
            import subprocess as _sp2
            _r5b = _sp2.run(
                [PY, "-X", "utf8", str(BASE / "strategy" / "sim_tracks.py")],
                capture_output=True, text=True, timeout=1800, encoding="utf-8", errors="replace")
            _o5b = (_r5b.stdout or "")[-120:].strip()
            log(f"模拟盘双轨: {_o5b.splitlines()[-1] if _o5b else '无输出'}")
    except Exception as e:
        log(f"模拟盘双轨失败: {e}")
    # 6) 指数日线增量（★Regime 择时数据源：沪深300 每日收盘更新 → 择时信号"日频自动更新"）
    try:
        import subprocess
        r5 = subprocess.run(
            [PY, "-X", "utf8", str(BASE / "data" / "fetch_index_daily.py")],
            capture_output=True, text=True, timeout=180, encoding="utf-8", errors="replace")
        out5 = (r5.stdout or "")[-300:].strip()
        log(f"指数增量: {out5.splitlines()[-1] if out5 else '无输出'}")
    except Exception as e:
        log(f"指数增量失败: {e}")
    # 7) 优中选优排名 + ★三层池（观察池 Top100 → 技术确认候选 → 决策池，低频纪律：大观察池小决策池）
    try:
        import subprocess
        r6 = subprocess.run(
            [PY, "-X", "utf8", str(BASE / "strategy" / "ranking_v2.py"), "--n", "100"],
            # ★2026-11-29 R719：900s → 1800s。实测裸跑 **293s**（21:05 空载），900s 只有 3×
            #   余量；本轮 19:00 那轮撞上「卡死的 IndexValuation（19:45→20:14 空转 30min）」
            #   ⇒ 排名被挤到 900s 超时（同款超时 11-27/11-28 各一次）。
            #   超时=整步作废（排名与三层池一起丢），宁给 1800s 也别丢产物。
            capture_output=True, text=True, timeout=1800, encoding="utf-8", errors="replace")
        out6 = (r6.stdout or "")[-300:].strip()
        log(f"精选排名: {out6.splitlines()[0] if out6 else '无输出'}")
        # 三层池（读 daily_signal 的现金比例做防守档判断）
        # ★2026-09-13 修复：原读固定名 output/daily_signal.json（生产端是时间戳文件
        #   daily_signal_*.json，固定名可能缺失/滞后）→ 改 glob 取最新，固定名兜底。
        import json as _json
        import glob as _gl2
        sig = {}
        _sf = sorted(_gl2.glob(str(BASE / "output" / "daily_signal_*.json")),
                     key=lambda p: __import__("os").path.getmtime(p))
        _sp_fixed = BASE / "output" / "daily_signal.json"
        _sig_path = _sf[-1] if _sf else (_sp_fixed if _sp_fixed.exists() else None)
        if _sig_path:
            try:
                sig = _json.loads(Path(_sig_path).read_text(encoding="utf-8"))
            except Exception:
                sig = {}
        if not sig:
            log("三层池: 无 daily_signal（先跑 report/daily_signal.py）→ 用默认防守档参数")
        r6b = subprocess.run(
            [PY, "-X", "utf8", str(BASE / "strategy" / "pool_layers.py"),
             "--n", "100", "--capital", str(sig.get("capital", 200000)),
             "--regime-cash", str(sig.get("regime_cash_ratio", 0.3))],
            # ★2026-11-29 R719：900s → 1800s。实测基线 **780~860s**（11:37→11:51:37 = 14m18s、
            #   15:41:53→15:54:33 = 12m40s），900s 只剩 **5~14%** 余量 —— 11-28 00:07 就是这么红的
            #   （`pool_layers.py … timed out after 900 seconds`）。与 ranking_v2 / pitch_replay 同病。
            capture_output=True, text=True, timeout=1800, encoding="utf-8", errors="replace")
        out6b = (r6b.stdout or "")[-300:].strip()
        log(f"三层池: {out6b.splitlines()[0] if out6b else '无输出'}")
    except Exception as e:
        log(f"精选排名/三层池失败: {e}")
    # 7.5) ★底座池 + Pitch（极低频：底座池每日刷新便宜；pitch 仅每月或 30 天以上未生成时重跑，
    #     防守档（现金≥50%）自动暂停；pitch 只推荐，用户审批后才买入）
    try:
        import subprocess
        r6c = subprocess.run(
            [PY, "-X", "utf8", str(BASE / "strategy" / "base_pool.py")],
            capture_output=True, text=True, timeout=600, encoding="utf-8", errors="replace")
        out6c = (r6c.stdout or "")[-200:].strip()
        log(f"底座池: {out6c.splitlines()[1] if len(out6c.splitlines()) > 1 else out6c}")
        # pitch：30 天以上未生成才重跑（pitch 频率极低）
        import json as _json2
        pp = BASE / "output" / "pitch_report.json"
        stale = True
        if pp.exists():
            try:
                gen = _json2.loads(pp.read_text(encoding="utf-8")).get("generated_at", "")
                if gen and gen[:10] >= (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d"):
                    stale = False
            except Exception:
                pass
        if stale:
            r6d = subprocess.run(
                [PY, "-X", "utf8", str(BASE / "strategy" / "pitch.py"), "--n", "5"],
                capture_output=True, text=True, timeout=900, encoding="utf-8", errors="replace")
            out6d = (r6d.stdout or "")[-200:].strip()
            log(f"Pitch: {out6d.splitlines()[0] if out6d else '无输出'}")
        else:
            log("Pitch: 30 天内已生成，跳过（极低频）")
    except Exception as e:
        log(f"底座池/Pitch 失败: {e}")
    # 8) 动态择时序列刷新（★2026-08-14 切换：均线金叉6/12 趋势档，替代原"满仓主义大波段"回撤档）
    #    traffic_light.py 同时生成 dynamic_regime.json（仓位档）+ traffic_light.json（红绿灯 UI）
    try:
        import subprocess
        r7 = subprocess.run(
            [PY, "-X", "utf8", str(BASE / "data" / "traffic_light.py")],
            capture_output=True, text=True, timeout=600, encoding="utf-8", errors="replace")
        out7 = (r7.stdout or "")[-300:].strip()
        log(f"动态择时(均线金叉6/12): {out7.splitlines()[0] if out7 else '无输出'}")
    except Exception as e:
        log(f"动态择时失败: {e}")
    # 8.5) ★机会发现引擎（v3.0 重构：多类型机会扫描 → 大池子统一评分 → Pitch 三重过滤）
    try:
        import subprocess
        r8 = subprocess.run(
            [PY, "-X", "utf8", str(BASE / "factors" / "opportunities" / "scan.py"), "--pitch"],
            capture_output=True, text=True, timeout=900, encoding="utf-8", errors="replace")
        out8 = (r8.stdout or "")[-400:].strip()
        log(f"机会扫描: {out8.splitlines()[0] if out8 else '无输出'}")
        import json as _json3
        # 读最新 opp_pool_*.json（时间戳文件名策略）
        import glob as _glob
        op_files = sorted(_glob.glob(str(BASE / "logs" / "opp_pool_*.json")))
        if op_files:
            data = _json3.loads(open(op_files[-1], encoding="utf-8").read())
            pitch = data.get("pitch", [])
            brief = "; ".join("{} ({} score={})".format(p["code"], p["otype"], p["score"]) for p in pitch)
            log(f"机会大池子 {data.get('n', 0)} 条 | Pitch 候选 {len(pitch)} 只: {brief}")
    except Exception as e:
        log(f"机会扫描失败: {e}")
    # 8.55) ★机会池看板（2026-08-10 总指导：UI A4 核心，机会扫描后自动刷新 dashboard_opp.html）
    if not _skip_missing(BASE / "report" / "dashboard_opp.py"):
        try:
            import subprocess
            r8b = subprocess.run(
                [PY, "-X", "utf8", str(BASE / "report" / "dashboard_opp.py")],
                capture_output=True, text=True, timeout=300, encoding="utf-8", errors="replace")
            out8b = (r8b.stdout or "").strip()
            log(f"机会池看板: {out8b.splitlines()[-1] if out8b else '无输出'}")
        except Exception as e:
            log(f"机会池看板失败: {e}")
    # 8.57) ★科技突破 Pitch 池 + 突破监控（2026-08-10 用户需求 2：技术信号独立池 + NEW 监控提示）
    try:
        import subprocess as _sp2
        _rt = _sp2.run([PY, "-X", "utf8",
                        str(BASE / "factors" / "opportunities" / "tech_pitch_v3.py")],
                       capture_output=True, text=True, timeout=300, encoding="utf-8", errors="replace")
        _ot = (_rt.stdout or "").strip().splitlines()
        log(" | ".join(_ot[:2]) if _ot else "科技池: 无输出")
    except Exception as e:
        log(f"科技池失败: {e}")
    # 8.58) ★突破实时监控（每轮检测新突破 → 提示）
    try:
        import subprocess as _sp3
        _rb = _sp3.run([PY, "-X", "utf8",
                        str(BASE / "factors" / "opportunities" / "breakout_monitor.py")],
                       capture_output=True, text=True, timeout=600, encoding="utf-8", errors="replace")
        _ob = (_rb.stdout or "").strip().splitlines()
        log(" | ".join(_ob[:2]) if _ob else "突破监控: 无输出")
    except Exception as e:
        log(f"突破监控失败: {e}")
    # 8.59) ★假信号 flag 打标（2026-08-10 固化研究员《假信号识别大全》FS-1~FS-12）
    try:
        import subprocess as _sp4
        _rf = _sp4.run([PY, "-X", "utf8",
                        str(BASE / "risk" / "fake_signal_flags.py")],
                       capture_output=True, text=True, timeout=600, encoding="utf-8", errors="replace")
        _of = (_rf.stdout or "").strip().splitlines()
        log(" | ".join(_of[:2]) if _of else "假信号: 无输出")
    except Exception as e:
        log(f"假信号 flag 失败: {e}")
    # 8.595) ★止损自动监测（2026-08-10 用户需求：自动检测止损条件是否达成 → 待处理面板）
    try:
        import subprocess as _sp5
        _rs = _sp5.run([PY, "-X", "utf8",
                        str(BASE / "risk" / "stop_monitor.py")],
                       capture_output=True, text=True, timeout=600, encoding="utf-8", errors="replace")
        _os = (_rs.stdout or "").strip().splitlines()
        log(" | ".join(_os[:2]) if _os else "止损监测: 无输出")
    except Exception as e:
        log(f"止损监测失败: {e}")
    # 8.597) ★涨跌幅榜 + 引擎/风控对照（2026-08-10 用户需求：涨幅榜/跌幅榜实时 + 命中率/拦截率）
    try:
        import subprocess as _sp6
        _rr = _sp6.run([PY, "-X", "utf8",
                        str(BASE / "data" / "rank_live.py")],
                       capture_output=True, text=True, timeout=600, encoding="utf-8", errors="replace")
        _or = (_rr.stdout or "").strip().splitlines()
        log(" | ".join(_or[:3]) if _or else "涨跌幅榜: 无输出")
    except Exception as e:
        log(f"涨跌幅榜失败: {e}")
    # 8.60) ★Pitch 历史回放回测（2026-08-10 用户需求：PIT 回放远期收益；每天重跑更新远期）
    try:
        import subprocess as _sp5
        _rq = _sp5.run([PY, "-X", "utf8",
                        str(BASE / "factors" / "opportunities" / "pitch_replay.py")],
                       # ★2026-11-29 R719：1800s → 2700s。实测基线 = 5 个回放点 × 约 275s
                       #   ≈ **1375s**（16:05→16:27 实测 22min），1800s 只剩 1.3× 余量；
                       #   一旦撞上同期计划任务（19:45 指数估值 / 20:00~20:30 那批）就必然超时
                       #   （11-27、11-28、11-29 12:43、11-29 20:54 共 4 次同款红）。
                       capture_output=True, text=True, timeout=2700, encoding="utf-8", errors="replace")
        _oq = (_rq.stdout or "").strip().splitlines()
        log(" | ".join(_oq[-2:]) if _oq else "回放: 无输出")
    except Exception as e:
        log(f"Pitch 回放失败: {e}")
    # 8.555) ★F3 因子档案自动生成（★2026-08-10 13:10 总指导统一：改用外包 F3 交付版 gen_factor_archive.py
    #        —— mom_20_120 修正定义（mom20-mom120）+ verdict 映射；build_factor_archive.py 公式
    #        （shift20/shift120）口径不同，停止调用避免双版本混淆；17:40 计划任务 LWQuant-FactorArchive
    #        另跑 C 包产物链（拥挤度/EP/基本面/裁决），本步只刷档案本体）
    if not _skip_missing(BASE / "report" / "gen_factor_archive.py"):
        try:
            import subprocess as _sp7
            _ra = _sp7.run([PY, "-X", "utf8",
                            str(BASE / "report" / "gen_factor_archive.py")],
                           capture_output=True, text=True, timeout=900, encoding="utf-8", errors="replace")
            _oa = (_ra.stdout or "").strip().splitlines()
            log(" | ".join(_oa[-3:]) if _oa else "因子档案: 无输出")
        except Exception as e:
            log(f"因子档案失败: {e}")
    # 8.57) ★因子风险评估 + 强因子清单（2026-08-11 用户指示：强因子直通 + 统计误差审计）
    #       读外包 E7 health → 家族归并 → 独立强因子 → output/factor_risk_*.json（scan 直通分支消费）
    try:
        import subprocess
        _rr = subprocess.run(
            [PY, "-X", "utf8", str(BASE / "factors" / "risk" / "factor_risk.py")],
            capture_output=True, text=True, timeout=300, encoding="utf-8", errors="replace")
        _or = (_rr.stdout or "").strip().splitlines()
        log(" | ".join(_or[-2:]) if _or else f"factor_risk: 无输出（{_rr.stderr[-80:]}）")
    except Exception as e:
        log(f"factor_risk 失败: {e}")
    # 8.56) ★因子池报告增强 + 因子监控 + 观察池 + 持有池 + 远期池 + 科技池 + 实时面板 + 待处理 + 回测页 + 门户
    #       ★U1-2 频率控制（2026-08-10）：页面已 API 化（live_patch.js 拉 /api/live/*），
    #       模板只在每日首轮生成（同日跳过）——版本文件不再每 4h 累积（写保护下删除不可行）
    _ui_date_file = BASE / "logs" / f"ui_generated_{datetime.now().strftime('%Y%m%d')}.flag"
    if not _ui_date_file.exists():
        # ★因子池回测全景解析器（外包 60 因子全历史回测 → dashboard_factors 区块 5 + /api/live/factors.backtest）
        try:
            import subprocess
            if not _skip_missing(BASE / "report" / "factor_pool_backtest.py"):
                _rb = subprocess.run(
                    [PY, "-X", "utf8", str(BASE / "report" / "factor_pool_backtest.py")],
                    capture_output=True, text=True, timeout=300, encoding="utf-8", errors="replace")
                log(f"factor_pool_backtest: {( _rb.stdout or '').strip().splitlines()[-1] if (_rb.stdout or '').strip() else '无输出'}")
        except Exception as _e:
            log(f"factor_pool_backtest 失败: {_e}")
        # ★2026-11-18 R365：缺失的私有生成器不再逐模块（也不汇总）打「跳过/未含」日志 ——
        #   本安装不含它们是常量事实，旧看板页已冻结（config/page_inventory.yaml），
        #   实时页见 ui_v2。
        for _s in ("enhance_factor_report", "dashboard_factors", "dashboard_watch",
                   "dashboard_holdings", "dashboard_pitchtrack", "dashboard_techpitch",
                   "dashboard_actions", "dashboard_live", "dashboard_backtest", "dashboard_u2",
                   "dashboard_pool", "dashboard_monitor", "dashboard_research",
                   "dashboard_dynamic", "dashboard_portal"):
            if not (BASE / "report" / f"{_s}.py").exists():
                continue
            try:
                import subprocess
                _r = subprocess.run(
                    [PY, "-X", "utf8", str(BASE / "report" / f"{_s}.py")],
                    capture_output=True, text=True, timeout=300, encoding="utf-8", errors="replace")
                log(f"{_s}: {( _r.stdout or '').strip().splitlines()[-1] if (_r.stdout or '').strip() else '无输出'}")
            except Exception as _e:
                log(f"{_s} 失败: {_e}")
        try:
            _ui_date_file.write_text(datetime.now().strftime("%Y-%m-%d %H:%M:%S"), encoding="utf-8")
            log(f"页面模板已生成（今日首轮，标记 {_ui_date_file.name}）")
        except Exception:
            pass
    else:
        log("页面模板今日已生成（API 实时刷新，跳过重复生成）")
    # 8.57) ★版本清理（每日首轮生成后尝试；写保护下删除失败忽略）
    try:
        import subprocess as _sp_c
        _rc = _sp_c.run([PY, "-X", "utf8", str(BASE / "data" / "cleanup_versions.py")],
                        capture_output=True, text=True, timeout=120, encoding="utf-8", errors="replace")
        _oc = (_rc.stdout or "").strip().splitlines()
        log(" | ".join(_oc[-2:]) if _oc else "清理: 无输出")
    except Exception as e:
        log(f"清理失败: {e}")
    # 8.58) ★系统一键巡检（2026-08-10：全链时效 + 计划任务 + Deck + 数据库，每 4h 自动留档）
    try:
        import subprocess as _sp_h
        _rh = _sp_h.run([PY, "-X", "utf8", str(BASE / "data" / "health_check.py"), "--json"],
                        capture_output=True, text=True, timeout=120, encoding="utf-8", errors="replace")
        _oh = (_rh.stdout or "").strip().splitlines()
        log(" | ".join(_oh[:3] + _oh[-2:]) if _oh else "巡检: 无输出")
    except Exception as e:
        log(f"巡检失败: {e}")
    # 8.59) ★全站健康扫描（2026-08-12 百轮#82：20 页面 + 27 API + 13 项一致性 → 时间戳报告，
    #       防回归工程底座；失败时 log 标注（预警中心 5min 轮询自动上报））
    #       ★R669：`--quiet` **按语义就是不打 stdout** ⇒ 原来「stdout 空就写'无输出'」等于永远写"无输出"
    #       （而且真正的崩溃也被这句吞掉：实测 `--quiet` 曾必抛 UnboundLocalError，rc=1、stdout 空）。
    #       现在改为**按 rc + 报告文件**说话：rc=0/1 是语义（0=全绿 / 1=有失败），
    #       `report/health_scan_latest.json` 的 `ts` 是"报告是哪一刻的"。
    try:
        import subprocess as _sp_hs
        _rhs = _sp_hs.run([PY, "-X", "utf8", str(BASE / "data" / "health_scan.py"), "--quiet"],
                          capture_output=True, text=True, timeout=360, encoding="utf-8", errors="replace")
        _hs_err = (_rhs.stderr or "").strip()
        if "Traceback" in _hs_err:
            log("健康扫描: ❌ 崩溃（rc=%s）｜%s" % (_rhs.returncode, _hs_err.splitlines()[-1][:120]))
        else:
            _hs_ts = "—"
            try:
                import json as _json_hs
                _hj = _json_hs.loads((BASE / "report" / "health_scan_latest.json")
                                     .read_text(encoding="utf-8"))
                _hs_ts = str(_hj.get("ts") or "—")
            except Exception:                                       # noqa: BLE001
                pass
            log("健康扫描: %s ｜ rc=%s ｜ 报告 %s" % (
                "✅ 全绿" if _rhs.returncode == 0 else "❌ 有失败", _rhs.returncode, _hs_ts))
    except Exception as e:
        log(f"健康扫描失败: {e}")
    # 8.595) ★实盘裁决快照（2026-08-12 百轮后#114：降权/观察/维持每日落盘 → 演进可追溯；
    #         同日期覆盖安全（一天多轮只留最新）；08-14 T+5 复核后自动记录恢复/确认状态）
    try:
        import subprocess as _sp_v
        _rv = _sp_v.run([PY, "-X", "utf8", str(BASE / "data" / "verdict_snapshot.py"),
                         "--days", "3"], capture_output=True, text=True, timeout=120,
                        encoding="utf-8", errors="replace")
        _ov = [l for l in (_rv.stdout or "").splitlines() if "当前:" in l or "快照仓:" in l]
        log("裁决快照: " + " ｜ ".join(_ov[:4]) if _ov else "裁决快照: 无输出")
    except Exception as e:
        log(f"裁决快照失败: {e}")
    # 8.597) ★管道健康探针（2026-08-12 十轮#175：4 关键产物 mtime 阈值 → 告警落盘 → 预警中心显示，
    #         防管道静默中断（18:30 exit=143 案例）——每 4h 自动探测）
    try:
        import subprocess as _sp_ph
        _rph = _sp_ph.run([PY, "-X", "utf8", str(BASE / "data" / "pipeline_health.py")],
                          capture_output=True, text=True, timeout=120, encoding="utf-8", errors="replace")
        _oph = [l for l in (_rph.stdout or "").splitlines() if "✅" in l or "❌" in l or "⚠️" in l]
        log("管道健康: " + " ｜ ".join(_oph[:6]) if _oph else "管道健康: 无输出")
    except Exception as e:
        log(f"管道健康探针失败: {e}")
    # 8.6) ★Pitch v2 Deck（机会候选 → 1/2/3 年回测 + 风控 → Deck 审批清单）
    # ★2026-08-09 裁决：统一调用外包 AI-2 版 factors/opportunities/pitch_v2.py（T+1 开盘+右删失+基准口径，优于旧 strategy/pitch_v2.py）
    try:
        import subprocess
        r9 = subprocess.run(
            [PY, "-X", "utf8", str(BASE / "factors" / "opportunities" / "pitch_v2.py")],
            capture_output=True, text=True, timeout=900, encoding="utf-8", errors="replace")
        out9 = (r9.stdout or "")[-500:].strip()
        log(f"Pitch Deck: {out9.splitlines()[0] if out9 else '无输出'}")
    except Exception as e:
        log(f"Pitch Deck 失败: {e}")
    # 8.65) ★历史 Pitch 远期收益池（2026-08-10 用户需求：入池 + 每日更新远期走势）
    #      凡进入 Pitch 的股票自动入池，追踪 T+1/5/20/60 实际收益（验证 Pitch 质量）
    try:
        import subprocess as _sp, glob as _gl
        _pf = sorted(_gl.glob(str(BASE / "logs" / "pitch_v2_*.json")))
        if _pf:
            _r = _sp.run(
                [PY, "-X", "utf8", str(BASE / "factors" / "opportunities" / "pitch_track.py"),
                 "--append", _pf[-1], "--update"],
                capture_output=True, text=True, timeout=300, encoding="utf-8", errors="replace")
            _out = (_r.stdout or "").strip().splitlines()
            log(" | ".join(_out[-3:]) if _out else "Pitch 远期池: 无输出")
        else:
            log("Pitch 远期池: 无 pitch_v2 文件")
    except Exception as e:
        log(f"Pitch 远期池失败: {e}")
    # 8.65) ★机器强因子池（2026-08-12 用户需求#180：ext_hits 共识 top0.1% 自动入池，纯机器客观）
    try:
        import subprocess as _sp_m
        _rm = _sp_m.run(
            [PY, "-X", "utf8", str(BASE / "factors" / "opportunities" / "pitch_track.py"),
             "--machine", "5", "--update"],
            capture_output=True, text=True, timeout=180, encoding="utf-8", errors="replace")
        _om = [l for l in (_rm.stdout or "").splitlines() if "机器池" in l]
        log("机器池: " + " ｜ ".join(_om[:2]) if _om else "机器池: 无输出")
    except Exception as e:
        log(f"机器池失败: {e}")
    # 8.66) ★2026-08-12 用户需求#180：T+5 批次复核（每日自动跑，到期批次自动出报告——08-14 首批）
    try:
        import subprocess as _sp_m   # 独立导入（不依赖 8.65 的 try 绑定）
        _rr = _sp_m.run(
            [PY, "-X", "utf8", str(BASE / "risk" / "pitch_review.py")],
            capture_output=True, text=True, timeout=120, encoding="utf-8", errors="replace")
        _or = [l for l in (_rr.stdout or "").splitlines() if "已存" in l or "待核" in l or "T+5" in l]
        log("T+5复核: " + " ｜ ".join(_or[:3]) if _or else f"T+5复核: 已生成（rc={_rr.returncode}）")
    except Exception as e:
        log(f"T+5复核失败: {e}")
    # 8.67) ★2026-08-13 用户需求#272：因子归因业绩库重建（远期池 fwd 更新后同步因子×业绩关系）
    try:
        import subprocess as _sp_fp
        _fr = _sp_fp.run(
            [PY, "-X", "utf8", str(BASE / "data" / "build_factor_pitch_db.py")],
            capture_output=True, text=True, timeout=120, encoding="utf-8", errors="replace")
        _fl = [l for l in (_fr.stdout or "").splitlines() if "建库完成" in l or "因子" in l]
        log("因子业绩库: " + (_fl[-1] if _fl else f"rc={_fr.returncode}"))
    except Exception as e:
        log(f"因子业绩库失败: {e}")
    # 8.68) ★2026-08-13 用户需求#273：unified.db 整合库重建（资产清单 + 数据链路 + 因子业绩统一查询）
    #   ★2026-10-10 修超时口径 120→1200s：原 120s 与实际严重不符 —— 实测完整建成需 **484–769s**
    #   （R336 量测；与 data/daily_pipeline.py:521 的 1200s 同口径），导致 dev_auto **每一轮**都
    #   报「整合库失败: … timed out after 120 seconds」（10-06/10-07/10-08/10-10 全部轮次，见
    #   logs/dev_auto.log）。超时值改动必须与日链/手册链同步，否则又是"两处口径不同"。
    try:
        import subprocess as _sp_ud
        _ur = _sp_ud.run(
            [PY, "-X", "utf8", str(BASE / "data" / "build_unified_db.py")],
            capture_output=True, text=True, timeout=1200, encoding="utf-8", errors="replace")
        _ul = [l for l in (_ur.stdout or "").splitlines() if "unified.db" in l or "asset_inventory" in l]
        log("整合库: " + (_ul[0] if _ul else f"rc={_ur.returncode}"))
    except Exception as e:
        log(f"整合库失败: {e}")
    # 8.685) ★2026-08-13 #322 因子全量回测入库（每个因子 top20% 多头 → T+1，存 unified.db factor_backtest）
    try:
        import subprocess as _sp_fb
        _br = _sp_fb.run(
            [PY, "-X", "utf8", str(BASE / "data" / "build_factor_backtest_db.py")],
            capture_output=True, text=True, timeout=180, encoding="utf-8", errors="replace")
        _bl = [l for l in (_br.stdout or "").splitlines() if "已入库" in l or "daily_scores" in l]
        log("因子回测库: " + (_bl[-1] if _bl else f"rc={_br.returncode}"))
    except Exception as e:
        log(f"因子回测库失败: {e}")
    # 8.69) ★2026-08-13 择时历史归档（跨日 score_series 积累——"评分走势"数据源；每天追加，动起来）
    try:
        import subprocess as _sp_th
        _tr = _sp_th.run(
            [PY, "-X", "utf8", str(BASE / "data" / "timing_history.py")],
            capture_output=True, text=True, timeout=60, encoding="utf-8", errors="replace")
        _tl = [l for l in (_tr.stdout or "").splitlines() if "score 序列" in l or "归档" in l]
        log("择时历史: " + (_tl[0] if _tl else f"rc={_tr.returncode}"))
    except Exception as e:
        log(f"择时历史失败: {e}")
    # 8.70) ★2026-08-13 市场知识库（#293：unified.db 扩展 market_daily/style/health/timing_series + AI 导出 market_kb_dump.json——供知识库 AI 主观分析）
    try:
        import subprocess as _sp_mk
        _mr = _sp_mk.run(
            [PY, "-X", "utf8", str(BASE / "data" / "build_market_kb.py"), "--dump"],
            capture_output=True, text=True, timeout=120, encoding="utf-8", errors="replace")
        _ml = [l for l in (_mr.stdout or "").splitlines() if "市场知识库" in l or "AI 导出" in l]
        log("市场知识库: " + (_ml[0] if _ml else f"rc={_mr.returncode}"))
    except Exception as e:
        log(f"市场知识库失败: {e}")
    # 8.71) ★2026-08-14 #431 时间戳版本文件归档（logs/output 多写侧每轮写时间戳累积几百个 → 保留最新 N 个移垃圾桶）
    #       ★R665：加 `--task-logs-days 30` —— `logs/task_*.log`（每次运行的第一现场）实测 1 万个散文件、
    #       最老 48 天、每天 +350~650 ⇒ 超过 30 天的**按月打包**进 `logs/archive/task_logs_<YYYYMM>.zip`
    #       （只压不删）。守卫 `test_repo_hygiene::B8` 盯着"最老 ≤45 天"，此前**没有任何调度在跑它**。
    #       ★R694（2026-11-27，业主拍板）：保留期 **30 → 14 天** —— 30 天档实测仍有 **8,215** 个散文件，
    #       而"每次运行的第一现场"真正会被回看的通常只有最近两周（更早的按月 zip 里仍可查）。
    try:
        import subprocess as _sp_la
        _lr = _sp_la.run(
            [PY, "-X", "utf8", str(BASE / "data" / "logs_archive.py"), "--task-logs-days", "14"],
            capture_output=True, text=True, timeout=120, encoding="utf-8", errors="replace")
        _ll = [l for l in (_lr.stdout or "").splitlines() if "合计" in l or "task_*.log" in l]
        log("时间戳/任务日志归档: " + (" ｜ ".join(_ll[:2]) if _ll else f"rc={_lr.returncode}"))
    except Exception as e:
        log(f"时间戳归档失败: {e}")
    # 8.7) ★数据健康巡检（2026-08-09 加入：重复/最新日期/格式残留自检）
    try:
        from data.daily_pipeline import health_check
        health_check()
    except Exception as e:
        log(f"健康巡检失败: {e}")
    log("数据更新: 本轮完成（审计 + 因子池 + 信号 + 看板 + Tushare 增量 + 模拟盘 + 指数增量 + 精选排名 + 动态择时 + 机会扫描 + Pitch Deck + 健康巡检）")


def run_sched():
    """计划任务模式：熔断检查 → 更新 → 快照 → 生成 AI 待办"""
    log("== dev_auto --sched 启动 ==")
    start_ts = time.time()

    # ★熔断检查 0：已熔断则本轮直接跳过
    if breaker_active():
        st = _read_state()
        log(f"★熔断中，本轮跳过（原因: {st.get('reason', 'STOP.md 存在')}，"
            f"恢复: python dev_auto.py --reset）")
        return

    errors = 0

    # ★熔断检查 1：连续无进展
    if _check_no_progress():
        return

    # 确定性更新
    try:
        run_update()
    except Exception as e:
        errors += 1
        log(f"run_update 异常: {e}")

    # ★熔断检查 2：异常次数
    if _check_errors(errors):
        return

    # 生成 AI 待办
    progress_text = PROGRESS.read_text(encoding="utf-8") if PROGRESS.exists() else ""
    todos = []
    if "fetcher_tushare" not in progress_text or "下一步：写 `data/fetcher_tushare.py`" in progress_text:
        todos.append("M1 收尾：写 data/fetcher_tushare.py（复权因子/市值/股票列表，免费积分可用项），跑通后做 M1 验收 demo（单只三源一致性 + 财报校验挂接）")
    elif "M2 全市场数据入库" in progress_text and "下一步：写 `data/bulk_loader.py`" in progress_text:
        todos.append("M2 全市场入库：写 data/bulk_loader.py（批量下载器：多源主备 + 断点续传 + 进度日志），先小样本 50 只验证速率，再全量 5538 只（夜间分片跑）")
    if not todos:
        todos.append("读取 DSHQuant/进度.md 判断当前里程碑，执行下一个开发任务（写代码→验证→更新进度）")

    push_todo(todos)

    # ★学习笔记监控（不覆盖队列，追加新笔记吸收任务）
    run_notes_check()

    # ★M3 自动触发：M2 完成后自动跑因子验证（幂等，不重复）
    run_m3_trigger()

    # ★熔断检查 3：超预算
    # ★2026-10-10：① 预算 60→150 分钟（实测正常轮次 29–70、最长 ~102 分钟）；
    #   ② 引入**连续计数**：超预算本身多半是"这一轮恰好长"，单次不熔断，连续
    #   RUN_TIMEOUT_STRIKES 轮才熔断（原先一次就熔断，且超时检查在轮末 ⇒
    #   11:09:18 那轮已经打完「数据更新: 本轮完成」才被误杀）；
    #   ③ 熔断只暂停循环、不再禁用计划任务（理由见 _set_breaker）。
    if time.time() - start_ts > RUN_TIMEOUT_MIN * 60:
        _st_t = _read_state()
        _over = int(_st_t.get("over_budget_rounds") or 0) + 1
        _st_t["over_budget_rounds"] = _over
        _write_state(_st_t)
        if _over >= RUN_TIMEOUT_STRIKES:
            _set_breaker(f"连续 {_over} 轮运行超预算（>{RUN_TIMEOUT_MIN} 分钟）", auto=True)
            return
        log(f"[预警] 本轮运行超预算（>{RUN_TIMEOUT_MIN} 分钟，第 {_over}/{RUN_TIMEOUT_STRIKES} 次）"
            f" —— 本轮已完成的部分照常保留；连续超预算才熔断")
        return

    # 本轮在预算内跑完 ⇒ 清掉"连续超预算"计数（避免历史抖动累积到熔断）
    _st_c = _read_state()
    if _st_c.get("over_budget_rounds"):
        _st_c["over_budget_rounds"] = 0
        _write_state(_st_c)

    log("== 快照 ==")
    # ★R666：`PROGRESS = 进度.md` 本机**不存在** ⇒ 原来这步只打印「(文件不存在)」，是**死步**。
    #   现在打印三行真实状态（数据湖 / 任务健康 / 最近健康扫描）；旧文件若存在仍照旧附上尾部。
    if PROGRESS.exists():
        log(read_tail(PROGRESS, 10).replace("\n", " | "))
    for _l in status_snapshot_lines():
        log("  " + _l)
    log("== dev_auto --sched 完成 ==")


def status_snapshot_lines():
    """★R666：「== 快照 ==」的**真实内容**（原来只 echo `进度.md`，而本机根本没有这个文件 ⇒ 每轮打印「(文件不存在)」）。

    只读**既有本地产物**，不联网、不写文件；每一节各自降级（一节失败不影响其余）：
      ① 数据湖矩阵 `data/cache/lake_matrix.json` → 数据集/状态计数/生成时刻
      ② 任务健康 `data/task_verdict.py`（★R660 合并判据）→ 各状态计数
      ③ 最近健康扫描 `report/health_scan_latest.json` → 时刻 / 页面 / API / 一致性 / 总判定
    """
    out = []
    # ① 数据湖
    try:
        import json as _json
        m = _json.loads((BASE / "data" / "cache" / "lake_matrix.json").read_text(encoding="utf-8"))
        s = m.get("stats") or {}
        out.append("数据湖: 数据集=%s fresh=%s lag=%s stale=%s error=%s na=%s ｜ 生成 %s"
                   % (s.get("datasets"), s.get("fresh"), s.get("lag"), s.get("stale"),
                      s.get("error"), s.get("na"), m.get("generated_at")))
    except Exception as e:                                          # noqa: BLE001
        out.append("数据湖: 读不到 lake_matrix.json（%s）" % type(e).__name__)
    # ② 任务健康（合并判据：台账 ∪ 调度层）
    try:
        from data import task_verdict as _tv
        _c = _tv.summarise(_tv.verdicts())
        out.append("任务健康: " + " ".join("%s=%d" % (k, _c[k]) for k in sorted(_c)))
    except Exception as e:                                          # noqa: BLE001
        out.append("任务健康: 取不到（%s）" % type(e).__name__)
    # ③ 最近健康扫描
    try:
        import json as _json
        h = _json.loads((BASE / "report" / "health_scan_latest.json").read_text(encoding="utf-8"))
        _p, _a = (h.get("pages") or {}), (h.get("apis") or {})
        out.append("健康扫描: %s ｜ 页面 %s/%s ｜ API %s/%s ｜ 一致性=%s ｜ 总判定=%s"
                   % (h.get("ts"), _p.get("ok"), _p.get("n"), _a.get("ok"), _a.get("n"),
                      h.get("consistency"), h.get("all_ok")))
    except Exception as e:                                          # noqa: BLE001
        out.append("健康扫描: 读不到 health_scan_latest.json（%s）" % type(e).__name__)
    return out


def run_bridge():
    """桥接模式：输出待办队列给会话执行"""
    print(">>> AI 待办队列（供 WorkBuddy 会话执行）<<<")
    print(read_tail(QUEUE, 20) if QUEUE.exists() else "(队列为空)")
    print("\n>>> 进度尾部 <<<")
    print(read_tail(PROGRESS, 10))


def run_status():
    print(f"上次运行日志尾部：\n{read_tail(LOG_DIR / 'dev_auto.log', 8)}")
    print(f"\n待办队列：\n{read_tail(QUEUE, 8) if QUEUE.exists() else '(空)'}")
    st = _read_state()
    print(f"\n熔断状态: {'🔴 已熔断' if breaker_active() else '🟢 正常'}"
          f"（原因: {st.get('reason', '无')}）")
    # ·★2026-10-07 R1：五态如实显示 —— 旧实现只有「已禁用/启用中」两态，查询被拒时
    #   一律显示「🟢 启用中」（假绿）。现在 unknown/missing/error 各自带原因，不再冒充正常。
    _ts = _task_state()
    _ts_txt = {
        "enabled": "\U0001F7E2 启用中",
        "disabled": "\U0001F534 已禁用",
        "missing": "\u26AA 未注册",
        "unknown": "\U0001F7E1 不可知",
        "error": "\u26AA 探测异常",
    }.get(_ts, _ts)
    _ts_extra = "" if _ts == "enabled" else ("（" + _TASK_STATE_HINT.get(_ts, _ts) + "）")
    print(f"计划任务: {_ts_txt}（{TASK_NAME}）{_ts_extra}")
    # ★2026-11-18 R365：可选数据源能力只在诊断页说明；任务窗口不再逐条打「未配置/无输出」
    try:
        from data.fetcher_tushare import token_configured as _ts_ok
        print("Tushare 精确源: " + ("🟢 已配置" if _ts_ok()
                                  else "⚪ 未接入（可选；本地 hist_mv / 资金流 / 估值替代；设 TUSHARE_TOKEN 可启用）"))
    except Exception:
        pass
    _dok = st.get("disable_ok")
    if st.get("breaker"):
        _src = "自动" if st.get("auto") else "手动"
        print(f"  熔断于 {st.get('at', '?')}（{_src}）：{st.get('reason', '?')}"
              f" ⇒ 之后每轮只写一行「熔断中，本轮跳过」即退出；恢复: python dev_auto.py --reset（无需管理员）")
    if _dok is False:
        print("  ⚠ 上次熔断按配置试图禁用计划任务，但**复核未通过**（写 rc=%s）—— 以计划任务实际状态为准"
              % st.get("write_rc"))
    elif st.get("disabled_task"):
        print("  ⚠ 上次熔断已把计划任务**禁用**（BREAKER_DISABLE_TASK=True）⇒ 恢复必须先启用计划任务（需管理员）")
    if _ts in ("disabled", "unknown", "missing", "error") and not breaker_active():
        print("  ⚠ 当前无熔断标记，但任务并非「启用中」⇒ 自动循环不会继续跑；"
              "python dev_auto.py --reset 只能清标记，重启用需管理员权限："
              f'schtasks /Change /TN "{TASK_NAME}" /Enable（或双击仓库根的「一键修复_计划任务与巡检.cmd」）')
    print(f"  （每轮预算 {RUN_TIMEOUT_MIN} 分钟，连续 {RUN_TIMEOUT_STRIKES} 轮超预算才熔断；"
          f"熔断{'会' if BREAKER_DISABLE_TASK else '不会'}禁用计划任务）")


def main():
    ap = argparse.ArgumentParser(description="DeepSeek HARNESS Quant · 本地自动开发驱动")
    ap.add_argument("--sched", action="store_true", help="计划任务模式（熔断检查+更新+快照+笔记监控+生成AI待办）")
    ap.add_argument("--notes", action="store_true", help="仅笔记监控（扫描学习文件夹，新笔记入待办队列）")
    ap.add_argument("--update", action="store_true", help="仅确定性数据更新")
    ap.add_argument("--bridge", action="store_true", help="桥接模式：输出待办队列")
    ap.add_argument("--status", action="store_true", help="状态查看（含熔断状态）")
    ap.add_argument("--stop", action="store_true", help="熔断：停止循环（写 STOP.md+状态文件；默认不禁用计划任务）")
    ap.add_argument("--reset", action="store_true", help="恢复：清除熔断标记（清标记免管理员；启用计划任务需管理员）")
    ap.add_argument("--ui", action="store_true", help="★UI 框架手动重建：删除今日 flag 后重跑全部页面模板生成器（框架改动立即生效，不等次日首轮）")
    args = ap.parse_args()

    if args.sched:
        run_sched()
    elif args.notes:
        run_notes_check()
    elif args.update:
        run_update()
    elif args.ui:
        _ui_flag = BASE / "logs" / f"ui_generated_{datetime.now().strftime('%Y%m%d')}.flag"
        try:
            if _ui_flag.exists():
                _ui_flag.unlink()
                log(f"--ui: 已删除 {_ui_flag.name}，触发模板重建")
            else:
                log("--ui: 今日 flag 不存在，直接重建")
        except Exception as _e:
            log(f"--ui: 删 flag 失败（写保护）: {_e}")
        run_update()
    elif args.bridge:
        run_bridge()
    elif args.stop:
        _set_breaker("用户手动熔断", auto=False)
    elif args.reset:
        clear_breaker()
    elif args.status:
        run_status()
    else:
        ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
