# -*- coding: utf-8 -*-
"""data/daily_pipeline.py — 每日数据增量一键管道（2026-08-09 · T-5 核心交付）

用户数据每日 16-18 点更新 → 本脚本一键完成全链：
  1. 分钟 7z 增量入库（ingest_minute_7z.py --dir 每日数据目录）
  2. 日线增量补拉（incremental_daily.py，baostock 标准格式 ★已修复双格式）
  3. 数据健康巡检（重复/缺失/脏数据 → 报告）
  4. 机会扫描 --pitch → Pitch v2 Deck
  5. 日志汇总

用法（Windows 任务计划 18:30 或手动）：
  python data/daily_pipeline.py
  python data/daily_pipeline.py --minute-dir "D:/.../每日数据" --skip-scan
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

import json
import os
import re
import subprocess
import sys
import threading
import time
import traceback          # ★R57：run_main 的兜底要打 traceback（此前本文件并未 import 它 —— 自测当场抓到 NameError）
import glob
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.cache import CACHE_DIR  # noqa: E402  数据库路径统一走 data.cache 规范解析器（保留 LWQUANT_CACHE_DIR 覆盖）
from data.ro_connect import connect_ro  # noqa: E402  ★只读连接统一入口（含 -wal/文件头守卫）

PY = sys.executable
try:                                     # 仓库自带 Python 优先（系统 Python 无 numpy/pandas 时子步骤会全崩产出全空）
    sys.path.insert(0, str(BASE))
    from data.py_runtime import repo_python
    PY = repo_python()
except Exception:
    pass


# ★2026-08-10 自动发现最新更新目录：用户每日数据更新会生成新目录（如 8.10日更新）
#   硬编码会漏新数据 → glob 匹配 "*日更新*" 取修改时间最新者
_UPDATE_ROOT = BASE / "data" / "minute" / "download" / "【2】2026单年A股分钟日频-持续更新到年底"


def resolve_minute_dir() -> str:
    """最新更新目录下的 每日数据/（7z 增量）"""
    cands = []
    if _UPDATE_ROOT.exists():
        for p in _UPDATE_ROOT.glob("*日更新*"):
            if p.is_dir():
                # 找 每日数据 子目录（可能嵌套 2026(1)/）
                sub = list(p.glob("*/每日数据")) + list(p.glob("每日数据"))
                for s in sub:
                    if s.is_dir() and list(s.glob("*.7z")):
                        cands.append((p.stat().st_mtime, s))
    if cands:
        cands.sort(reverse=True)
        return str(cands[0][1])
    return str(_UPDATE_ROOT / "8.9日更新" / "2026(1)" / "每日数据")


DEFAULT_MINUTE_DIR = resolve_minute_dir()


# ★★R51：**管道输出必须落盘**。此前 log() 只 print ⇒ 计划任务的 stdout 无人接收，
#   `LWQuant-DailyPipeline` 在 2026-10-07 18:30 以 **Last Result=1** 结束，
#   而全仓**没有任何记录**能说明是哪一步失败（logs/ 里 grep「每日数据管道/失败步骤」= 0 命中）。
#   AGENTS.md《工作方式》要求「非交易日/非交易时段自动秒退，运行记录写清 skipped」——主链此前**没有运行记录**。
_T0 = time.time()
_T0_STR = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
# ★R661：日志/运行记录目录**按调用时的 `BASE` 求值**，不再在 import 时固化成路径。
#   为什么（实测 2026-11-26 22:37）：`validation/test_downloader_fixes_A.py::A1-c` 会调 `dp.main()`，
#   它只把 `dp.BASE` 指到临时目录（防止写生产库），但 `LOG_DIR/LOG_FILE/RUN_RECORD` 是**模块级常量**
#   ⇒ 探针照旧写进生产：`logs/daily_pipeline_20261126.log` 多出 `▶ __test_timeout__`，
#   且 `logs/pipeline_run_latest.json` 被改写成「35 个步骤失败（超时）」（14.1s vs 声称 14400s 超时）。
#   ⇒ 任何读该指针的消费者（页面/健康扫描/人）都会看到一次**不存在的整链失败**。
#   `scripts/daily_retry.py` 靠"自相矛盾"过滤侥幸躲过，但那是启发式，不该被依赖。
def _log_dir() -> Path:
    d = Path(BASE) / "logs"
    try:
        d.mkdir(parents=True, exist_ok=True)
    except Exception:                                   # noqa: BLE001
        pass
    return d


def _log_file() -> Path:
    return _log_dir() / ("daily_pipeline_%s.log" % datetime.now().strftime("%Y%m%d"))


LOG_DIR = _log_dir()                                     # 兼容旧引用（只读用途）；写路径一律走上面的函数
LOG_FILE = _log_file()
_LOG_FP = None
_LOG_FP_PATH = None


def _log_fp():
    global _LOG_FP, _LOG_FP_PATH
    p = str(_log_file())
    if _LOG_FP is not None and _LOG_FP_PATH == p:
        return _LOG_FP
    try:
        _LOG_FP = open(p, "a", encoding="utf-8")
        _LOG_FP_PATH = p
    except Exception:                                   # noqa: BLE001
        _LOG_FP, _LOG_FP_PATH = False, p          # 落盘失败不阻断管道（只在控制台输出）
    return _LOG_FP


def log(msg):
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)
    fp = _log_fp()
    if fp:
        try:
            fp.write(line + "\n")
            fp.flush()
        except Exception:
            pass


def _pid_alive(pid) -> bool:
    """★R51：锁的持有进程还活着吗（Windows 用 OpenProcess；判不了就**保守地当活着**）。"""
    try:
        import ctypes as _ct
        h = _ct.windll.kernel32.OpenProcess(0x1000, False, int(pid))   # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        _ct.windll.kernel32.CloseHandle(h)
        return True
    except Exception:
        return True


def write_run_record(status, reason="", extra=None, canonical=True):
    """★R51：**机器可读**运行记录 logs/pipeline_run_<ts>.json（+ pipeline_run_latest.json 指针）。

    status ∈ ok / failed / skipped / partial；skipped 时 reason 写清（lock / weekend）。
    ★R730：`canonical=False` 用于 **--only/--from 分片跑批** —— 只写带时间戳的那份，**不覆盖**
    `pipeline_run_latest.json`。为什么：分片只跑了 2~3 步，若覆盖"最近一轮"，页面与
    `scripts/daily_retry.py` 会把"其余 30 步今天失败了"看丢（等于用一次局部成功掩盖整天失败）。
    ★为什么必须有：计划任务只看退出码 ⇒ 没有记录时「Last Result=1」不可诊断（本次即如此）。
    """
    rec = {"task": "LWQuant-DailyPipeline", "log_file": str(_log_file()),
           "started": _T0_STR, "finished": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "duration_s": round(time.time() - _T0, 1),
           "status": status, "reason": reason, "failed_steps": list(FAILED_STEPS),
           # ★R351：① 设计内「部分完成」步骤（不是失败，但必须可见，否则"慢"会被当成"全好"）
           #        ② 本轮探测到的并发作业与超时倍率（事后解释"今天为什么慢"的唯一证据）
           "partial_steps": list(PARTIAL_STEPS),
           # ★R352：① soft 步骤的失败（**不进整链判红**，但必须留证 —— `scripts/daily_retry.py`
           #         就是靠这几个字段决定"今夜要不要再跑一遍"，所以 soft 失败也绝不能悄悄丢）
           #        ② tolerate_exit 的设计内跳过（如收盘前拒绝落库）
           "soft_failed_steps": list(SOFT_FAILED_STEPS),
           "skipped_steps": list(SKIPPED_STEPS),
           # ★R353：已由独立计划任务产出而**跳过**的步骤（去重的证据 —— 事后能回答"这一步今天为什么没跑"）
           "dedup_steps": list(DEDUP_STEPS),
           "contention": {"n": _CONTENTION.get("n", 0), "names": list(_CONTENTION.get("names") or []),
                          "timeout_multiplier": _CONTENTION.get("multiplier", 1.0),
                          "probed": bool(_CONTENTION.get("probed"))}}
    if extra:
        rec.update(extra)
    try:
        body = json.dumps(rec, ensure_ascii=False, indent=1)
        _ld = _log_dir()
        (_ld / ("pipeline_run_%s.json" % datetime.now().strftime("%Y%m%d_%H%M%S"))).write_text(body, encoding="utf-8")
        if canonical:
            (_ld / "pipeline_run_latest.json").write_text(body, encoding="utf-8")
    except Exception as e:                              # pragma: no cover
        print(f"[run-record] 写入失败: {e}")
    log("运行记录: status=%s%s%s%s%s%s%s" % (status, ("  reason=" + reason) if reason else "",
                                      ("  failed_steps=" + ", ".join(FAILED_STEPS)) if FAILED_STEPS else "",
                                      ("  partial_steps=" + ", ".join(PARTIAL_STEPS)) if PARTIAL_STEPS else "",
                                      ("  soft_failed_steps=" + ", ".join(SOFT_FAILED_STEPS)) if SOFT_FAILED_STEPS else "",
                                      ("  skipped_steps=" + ", ".join(SKIPPED_STEPS)) if SKIPPED_STEPS else "",
                                      ("  dedup_steps=" + ", ".join(DEDUP_STEPS)) if DEDUP_STEPS else ""))
    return rec


FAILED_STEPS = []          # ★失败步骤登记（原实现失败也记 ✓，导致链路全空却“全部成功”）

# ★R351（2026-10-16）**设计内「部分完成」**与**抗争用** —— 现场：本管道 10-16 跑 9,197.7s、rc=1，
#   三个步骤判失败：`个股资金流日更`（`P11 rc=6 到达本轮时限 --max-seconds=4200s（部分完成，下轮继续）`）、
#   `资金流向看板（资金页）`（超时 >1800s）、`择时红绿灯`（超时 >120s）；而前一日同样的三步只要
#   25s / 45s / 1s ⇒ 不是代码坏了，是 18:57 起 4 个手动重任务（AuctionSignal 2348s / AstockSync 2504s /
#   FactorLifecycle 1884s / MinuteBackfill 502s）与本管道**抢同一块 NAS 盘面**（见 logs/task_runs.jsonl）。
#   两条修法（都不改任何业务口径）：
#     ① 抗争用：启动时探测并发作业数 ⇒ 本轮所有步骤超时 ×`data.daily_pipeline.contention_multiplier`
#        （默认 2.0，可配）；探测结果写进日志与运行记录 ⇒ 事后能解释"今天为什么慢"。
#     ② 设计内部分完成：步骤可声明 `partial_exit=(6,)` —— 该退出码是脚本**自报的「到达本轮时限、
#        部分完成、下轮继续」**（`p11_moneyflow.py --max-seconds` 的约定）⇒ 记 PARTIAL_STEPS、
#        返回成功、**不进** FAILED_STEPS（否则"单轮预算"会把整条日链、乃至上层"全天数据失败"判红）。
#        注意 rc=7（`--fail-limit` 失败过多）**仍是真失败**，不列入 partial_exit。
PARTIAL_STEPS = []

# ★R352（2026-10-16）**两种"不该判整天失败"的步骤** —— 业主报障「多日、多次显示错误 … 本日跑过
#   但没成功，能否一次性修复优化」。实测（logs/task_runs.jsonl 10-09~10-16）真实失败只有三类：
#     ① `个股资金流日更` 自报 rc=6「到达本轮时限、部分完成、下轮继续」（R351 已归 PARTIAL_STEPS）；
#     ② 派生的缓存/看板步骤在**盘面争用**时超时（资金流向看板 >1800s、择时红绿灯 >120s、unified.db >1200s）；
#     ③ `日线增量` 在**收盘前**运行（如 10-15 08:37 那次）被脚本以 rc=2 拒绝落库（防假收盘 bar）。
#   ②③ 都不是"数据错"，而是"这一轮没条件做/做了也算不出来"，把整条日链判红会淹没真正的失败。
#   两条旋钮（都在 `config/params.yaml → data.daily_pipeline.step_policy`，**不改代码即可调**）：
#     · soft: true        —— 该步失败/超时**只告警**（同 C5 保底步骤的既有做法），不进 FAILED_STEPS；
#                            但**必须**登记进 SOFT_FAILED_STEPS 与运行记录（见下），否则"失败"会伪装成"全好"。
#     · tolerate_exit:[2] —— 脚本**自报"本轮不适用"**的退出码（如收盘前拒绝落库）⇒ 记 SKIPPED_STEPS、
#                            日志打 ⊘，既不算失败也不算"完成"。
#   ★判据（为什么只有这些步骤可以 soft）：产物是**可重算的派生件**且**另有独立兜底计划任务**
#     （五福/ETF映射/拥挤度/宽度/因子池报告/自动日报，各自 18:05–20:10 有独立任务）⇒ 这一步失败
#     只意味着"这一页今天晚点才刷新"，不是数据缺口。**真数据步骤一律不许 soft**。
SOFT_FAILED_STEPS = []     # ★R352：soft 步骤的失败/超时（不进 FAILED_STEPS，但进运行记录）
SKIPPED_STEPS = []         # ★R352：tolerate_exit ⇒ 脚本自报"本轮不适用"（既非失败也非完成）

# ★R353（2026-10-17）**去重**：链内步骤与 17:20–20:10 的独立计划任务**同一脚本** —— 独立任务在有效期内
#   已成功（rc=0）就跳过链内那一步，别让同一块 NAS 重复做功。现场（业主 10-16 报障的多日红）：
#   链内步骤与独立任务抢盘 ⇒ 静态超时把"盘被占住"判成"数据失败"（`资金流向看板` >1800s 即此）；
#   而 22:35 起的自动补跑更会把 17:20–20:10 已经做过的活**整条再干一遍**（补跑越跑越挤）。
#   ★为什么用**台账**（`logs/task_runs.jsonl`）而不是产物 mtime 判定：台账是"谁在何时跑成"的唯一登记点
#     （`data/task_runs.py::last_ends()`），按任务名对账即可，不必猜每个脚本的产物路径。
#   ★为什么 rc 必须 == 0：`rc=6`（P11 自报"到达本轮时限、部分完成、下轮继续"）**不算成功** ——
#     它正是留给"下一轮"的余量，跳掉就会留下真缺口（这是本仓最贵的一条边界经验）。
#   ★为什么用**有效期**（fresh_within_min，默认 720 = 12h）而不是"同一天"：补跑会跨零点跑到次日凌晨，
#     按日历日算会让凌晨那几班的去重全部失效，又把 17:20–20:10 的活重做一遍。
DEDUP_STEPS = []           # ★R353：已由独立计划任务产出而跳过（既非失败，也非"本轮做过"）

# ══════════════════════════════════════════════════════════════════════════════
# ★★2026-12-03 R730：**步骤级断点续跑**（业主：「评估所有任务能否从记录失败的部分跑，而不是重新跑」）
#
# 现场（logs/task_runs.jsonl 近 7 天）：
#   · `LWQuant-DailyPipeline` 8/18 次 rc=1，中位单轮 **110 分钟**；
#   · `LWQuant-DailyRetry` 每晚最多 3 班，每班都把**整条链 40 个步骤重跑一遍**——
#     而真正常失败的只有尾部 2~3 步（不复权价补齐 / 资金流细分档 / unified.db）；
#   · 例：2026-12-03 08:42 那轮失败 3 步，其中 `不复权价` 实际 08:48 就干完了活、只是进程
#     退不出去（py_mini_racer 收尾死锁，见 data/exitguard.py）⇒ 白等 74 分钟才判超时。
#
# 本段的职责：把「每个步骤跑到哪、什么结局」落盘成 `logs/daily_pipeline_steps.json`，
# 让 `--resume` 只重跑**该跑的部分**，而不是整条链。
#
# 口径（为什么这样切）：
#   · `ok` / `dedup` = 本夜已满足 ⇒ 续跑时**跳过**；
#   · `failed/timeout/error/partial` = 硬失败 ⇒ 续跑目标；因下游依赖它们，
#     **从最早的硬失败步骤往后全跑**（之前已 ok 的跳过）；
#   · `soft_failed` = 派生件（各自有独立兜底任务、链内无下游）⇒ 只重跑这几步；
#   · `design_skip`（tolerate_exit，如收盘前拒绝落库）**不算完成** —— 夜里续跑时环境已变
#     （收盘后），应重跑；它自身秒级失败/跳过，代价可忽略。
#   · 台账只在「同一夜 + 18 小时内」有效（与 `scripts/daily_retry.py::_night_id` 同一口径），
#     跨夜一律重跑整链 —— 绝不拿昨天的"ok"当今天免跑的理由。
# ══════════════════════════════════════════════════════════════════════════════
_STEP_LEDGER = {}          # key -> {name, status, rc, dur_s, at, detail}
_STEP_ORDER = []           # 步骤顺序（跨轮累积，供 --from/--only 序号 与 迁移续跑边界）
_STEP_SKIPPED = []         # 本轮因「已成功/不在范围」而跳过的步骤（可见，不静默）
_RESUME = {"active": False, "mode": "all", "allowed": None, "from": None,
           "targets": [], "night": "", "note": ""}
_LEDGER_BASIS = {"value": ""}   # "full"=整链跑出来的台账（可作续跑依据）/ "partial"=--only 稀疏台账
_ABORT = {"flag": False}   # --fail-fast 用
_KNOWN_STEPS = {"names": [], "loaded": False}   # 源码字面步骤名缓存（--only/--from 在无台账时用）
_RUN_ID = datetime.now().strftime("%Y%m%d_%H%M%S")
_HARD_BAD = ("failed", "timeout", "error", "partial")
_SOFT_BAD = ("soft_failed",)
_DONE = ("ok", "dedup")


def _night_id(now=None) -> str:
    """「今夜」标识：18:00 之后算当天，次日 12:00 之前仍算前一夜（与 daily_retry 同一口径）。"""
    now = now or datetime.now()
    if now.hour >= 18:
        return now.strftime("%Y-%m-%d")
    if now.hour < 12:
        return (now - timedelta(days=1)).strftime("%Y-%m-%d")
    return now.strftime("%Y-%m-%d")


def _ledger_path() -> Path:
    return _log_dir() / "daily_pipeline_steps.json"


def _save_ledger() -> None:
    """原子写台账。**失败不阻断管道**（它是加速器，不是正确性前提）。"""
    try:
        payload = {"task": "LWQuant-DailyPipeline", "night": _RESUME["night"],
                   "updated": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                   "run_id": _RUN_ID, "order": list(_STEP_ORDER),
                   "basis": _LEDGER_BASIS["value"] or "full",
                   "steps": _STEP_LEDGER}
        p = _ledger_path()
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, p)
    except Exception:                                    # noqa: BLE001
        pass


def _load_ledger() -> None:
    """读上一轮台账；跨夜/过期 ⇒ 丢弃（全跑）。"""
    global _STEP_LEDGER, _STEP_ORDER
    obj = {}
    try:
        obj = json.loads(_ledger_path().read_text(encoding="utf-8-sig"))
    except Exception:                                    # noqa: BLE001
        obj = {}
    night = _RESUME["night"]
    fresh = False
    if obj.get("night") == night and obj.get("updated"):
        try:
            age = (datetime.now() - datetime.strptime(str(obj["updated"])[:19],
                                                      "%Y-%m-%d %H:%M:%S")).total_seconds()
            fresh = 0 <= age <= 18 * 3600
        except Exception:                                # noqa: BLE001
            fresh = False
    if not fresh:
        _STEP_LEDGER, _STEP_ORDER = {}, []
        _LEDGER_BASIS["value"] = ""
        return
    steps = obj.get("steps")
    _STEP_LEDGER = steps if isinstance(steps, dict) else {}
    order = obj.get("order")
    _STEP_ORDER = [str(x) for x in order] if isinstance(order, list) else []
    _LEDGER_BASIS["value"] = str(obj.get("basis") or "")


def _ledger_set(key, name, status, rc=None, dur=None, detail="") -> None:
    rec = dict(_STEP_LEDGER.get(key) or {})
    rec.update({"name": name, "status": status, "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
    if rc is not None:
        rec["rc"] = rc
    if dur is not None:
        rec["dur_s"] = round(float(dur), 1)
    if detail:
        rec["detail"] = str(detail)[:300]
    if status in _DONE:
        rec["ok_at"] = rec["at"]
    _STEP_LEDGER[key] = rec
    if key not in _STEP_ORDER:
        _STEP_ORDER.append(key)
    _save_ledger()


def _known_step_names():
    """从**本文件源码**里抽出 `run_step("<字面步骤名>", ...)` 的名字表（首次调用后缓存）。

    ★R730：为什么需要它 —— `--only/--from` 按名字选步骤，但**首次运行/台账被清**时
    `_STEP_LEDGER` 是空的，光靠台账根本选不出任何步骤（实测：`--only 资金流细分档补齐`
    直接报「未匹配」）。台账是"上次跑到哪"，源码里的字面名是"有哪些步骤"，两者互补。
    动态拼出来的名字（如因子池 `_fp["label"] + "（C5 保底）"`）抽不到 —— 它的台账 key 固定为
    `因子池评分补跑`，按 key 选即可。
    """
    if _KNOWN_STEPS["loaded"]:
        return list(_KNOWN_STEPS["names"])
    names = []
    try:
        src = Path(__file__).read_text(encoding="utf-8-sig")
        for m in re.finditer(r'run_step\(\s*[fr]?["\']([^"\']{2,80})["\']', src):
            n = m.group(1)
            if n.startswith("__"):
                continue
            if n not in names:
                names.append(n)
    except Exception:                                    # noqa: BLE001
        names = []
    _KNOWN_STEPS["names"] = names
    _KNOWN_STEPS["loaded"] = True
    return list(names)


def _resolve_step_tokens(tokens):
    """把 `--only/--from/--skip` 的写法解析成台账 key 列表。

    支持三种写法（按优先顺序）：**台账 key / 源码字面步骤名** → **名字子串**（大小写不敏感）
    → **序号**（`--list-steps` 里的 1 基序号；没有台账时用源码字面名表的顺序）。
    返回 (keys, unmatched_tokens)；解析不出的 token 原样带回，由调用方决定告警/报错。
    """
    keys, unmatched = [], []
    known = _known_step_names()
    pool = list(_STEP_ORDER) + [k for k in _STEP_LEDGER if k not in _STEP_ORDER] + \
           [n for n in known if n not in _STEP_ORDER and n not in _STEP_LEDGER]
    for tok in [str(t).strip() for t in tokens if str(t).strip()]:
        hit = []
        # 纯数字优先当**序号**（`--list-steps` 的 1 基序号）；否则 "1" 会子串命中「远期池 T+1 填充」。
        if tok.isdigit():
            i = int(tok) - 1
            if 0 <= i < len(pool):
                hit = [pool[i]]
        elif tok in _STEP_LEDGER:
            hit = [tok]
        elif tok in _STEP_ORDER:
            hit = [tok]
        elif tok in known:
            hit = [tok]
        else:
            low = tok.lower()
            hit = [k for k, v in _STEP_LEDGER.items()
                   if low in str(k).lower() or low in str((v or {}).get("name") or "").lower()]
            if not hit:
                hit = [n for n in known if low in n.lower()]
        if hit:
            for k in hit:
                if k not in keys:
                    keys.append(k)
        else:
            unmatched.append(tok)
    return keys, unmatched


def _step_in_plan(key, name) -> bool:
    """本步是否在本次运行范围内（不在 ⇒ 秒跳，不落子进程、不算失败）。"""
    if _ABORT["flag"]:
        return False
    if not _RESUME["active"]:
        return True
    mode = _RESUME["mode"]
    if mode == "all":
        return True
    if mode == "only":
        return key in (_RESUME["allowed"] or set())
    if mode == "from":
        if key in _STEP_ORDER:
            return key in (_RESUME["allowed"] or set())
        if key in _known_step_names():
            return key in (_RESUME["allowed"] or set())
        return True          # 上一轮台账/源码里都没有的步骤（崩溃后未跑到/动态名）⇒ 从断点后跑，应该执行
    return True


def plan_resume(mode="resume", only_tokens=(), from_token="", skip_tokens=()) -> dict:
    """计算断点续跑计划。必须在 `_load_ledger()` 之后、任何 run_step 之前调用。

    返回 {"mode", "allowed", "targets", "note"}；`mode="all"` 表示照旧整链跑。
    这里是**唯一**决定"哪些步骤跑"的地方 —— run_step 只做成员判定，不再各自猜。
    """
    _RESUME["night"] = _RESUME["night"] or _night_id()
    if mode == "resume":
        if _LEDGER_BASIS["value"] == "partial":
            return {"mode": "all", "allowed": None, "targets": [],
                    "note": "台账来自一次 --only/--from 分片运行（只记录了那几步）⇒ 不能当续跑依据，整链跑"}
        if not _STEP_LEDGER:
            return {"mode": "all", "allowed": None, "targets": [],
                    "note": "没有本夜台账（首次运行/跨夜/文件缺失）⇒ 整链跑"}
        # ★上一轮若 crashed（未捕获异常/被杀），台账可能停在半路；此时不猜，整链重跑。
        prev = {}
        try:
            prev = json.loads((_log_dir() / "pipeline_run_latest.json").read_text(encoding="utf-8-sig"))
        except Exception:                                # noqa: BLE001
            prev = {}
        if str(prev.get("status") or "") == "crashed":
            return {"mode": "all", "allowed": None, "targets": [],
                    "note": "上一轮 crashed（异常中断，步骤边界不可信）⇒ 整链跑"}
        hard = [k for k in _STEP_ORDER
                if str((_STEP_LEDGER.get(k) or {}).get("status")) in _HARD_BAD]
        # 台账里"上一次跑到一半（running）"的步骤 = 被杀/断电，也按硬失败处理
        running = [k for k in _STEP_ORDER
                   if str((_STEP_LEDGER.get(k) or {}).get("status")) == "running"]
        hard = [k for k in dict.fromkeys(running + hard)]
        if hard:
            start = _STEP_ORDER.index(hard[0]) if hard[0] in _STEP_ORDER else 0
            allowed = set(_STEP_ORDER[start:])
            return {"mode": "from", "allowed": allowed, "targets": hard,
                    "note": "从最早未完成步骤「%s」起续跑（之前已成功 %d 步跳过；目标 %d 步：%s）"
                            % (hard[0], start, len(hard), "、".join(hard[:6]) + ("…" if len(hard) > 6 else ""))}
        soft = [k for k in _STEP_ORDER
                if str((_STEP_LEDGER.get(k) or {}).get("status")) in _SOFT_BAD]
        if soft:
            return {"mode": "only", "allowed": set(soft), "targets": soft,
                    "note": "只剩 soft 失败 %d 步（各自有独立兜底、链内无下游）⇒ 只跑这几步：%s"
                            % (len(soft), "、".join(soft))}
        return {"mode": "only", "allowed": set(), "targets": [],
                "note": "本夜台账全部 ok/dedup ⇒ 没有要续跑的步骤"}
    if mode == "only":
        keys, unmatched = _resolve_step_tokens(only_tokens)
        if not keys:
            return {"mode": "error", "allowed": None, "targets": [],
                    "note": "--only 未匹配任何步骤：%s（用 --list-steps 查看名字/序号）"
                            % ("、".join(unmatched) or "（空）")}
        return {"mode": "only", "allowed": set(keys), "targets": keys,
                "note": "指定步骤 %d 个%s" % (len(keys), ("；未匹配：%s" % "、".join(unmatched)) if unmatched else "")}
    if mode == "from":
        keys, unmatched = _resolve_step_tokens([from_token])
        if not keys:
            return {"mode": "error", "allowed": None, "targets": [],
                    "note": "无法解析 --from %r（可在 --list-steps 里找名字/序号）" % from_token}
        k0 = keys[0]
        kn = _known_step_names()
        allowed = set()
        if k0 in _STEP_ORDER:
            allowed |= set(_STEP_ORDER[_STEP_ORDER.index(k0):])
        if k0 in kn:
            allowed |= set(kn[kn.index(k0):])
        if not allowed:
            return {"mode": "error", "allowed": None, "targets": [],
                    "note": "--from %r 解析到了「%s」但定位不到它在步骤序列里的位置" % (from_token, k0)}
        return {"mode": "from", "allowed": allowed, "targets": [k0],
                "note": "从「%s」起跑（含它），后续 %d 步" % (k0, len(allowed))}
    return {"mode": "all", "allowed": None, "targets": [], "note": "整链（默认）"}


def print_last_steps() -> int:
    """`--list-steps`：把上一轮台账按顺序打出来（断点续跑的可视化入口）。"""
    obj = {}
    try:
        obj = json.loads(_ledger_path().read_text(encoding="utf-8-sig"))
    except Exception:                                    # noqa: BLE001
        print("没有步骤台账（%s）；先跑一轮才有。" % _ledger_path())
        return 0
    steps = obj.get("steps") or {}
    order = obj.get("order") or list(steps)
    print("台账：%s（night=%s  updated=%s  %d 步）"
          % (_ledger_path(), obj.get("night"), obj.get("updated"), len(order)))
    print("%3s  %-10s %-7s %8s  %s" % ("#", "状态", "耗时", "rc", "步骤"))
    for i, k in enumerate(order, 1):
        r = steps.get(k) or {}
        print("%3d  %-10s %6.1fs %8s  %s" % (i, str(r.get("status") or "?"),
                                             float(r.get("dur_s") or 0),
                                             str(r.get("rc") if r.get("rc") is not None else "-"),
                                             str(r.get("name") or k)))
    return 0


# ★R351：管道启动时探测到的并发作业（决定本轮超时倍率；写进日志与运行记录）
_CONTENTION = {"n": 0, "names": [], "multiplier": 1.0, "probed": False}

# ★R701（2026-11-27）：子进程输出**实时上屏**的行数上限（超出只折叠成一行提示，完整输出仍在日志里）。
#   为什么要上限：`日线增量`/`p11_moneyflow` 这类步骤会打几百行，全量刷屏会把 task 日志撑爆、
#   也把「步骤边界」淹掉；而业主真正需要的是「能看到它在动、动到哪了」。
_STREAM_MAX = int(os.environ.get("DSQ_STREAM_LINES") or 120)


def _kill_tree(proc) -> None:
    """超时收工：连子进程树一起杀（Windows 下 proc.kill() 不杀自己的孙进程）。

    ★为什么必须杀树：日链里很多步骤是「python 脚本 → 再起 subprocess（数据源软件/tdx/7z）」，
      只杀父进程会留下孤儿继续占 bars.db（2026-11-16 现场：孤儿跑到 53 分钟后把新实例堵死）。
    """
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                           capture_output=True, timeout=30)
        else:
            proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _dedup_task(name):
    """★R353：该步骤对应的**独立计划任务名**（`data.daily_pipeline.dedup.steps`）。

    返回 None = 这一步没有独立对应任务（⇒ 永远由本链自己做，绝不去重）。
    """
    try:
        dd = _dp_cfg().get("dedup") or {}
        if dd.get("enabled") is False:
            return None
        m = dd.get("steps") or {}
        t = m.get(name)
        return str(t) if t else None
    except Exception:
        return None


def _moneyflow_insufficient(min_codes: int = 1000):
    """★2026-11-18：资金流去重的**新鲜度护栏**。

    为什么需要：`LWQuant-Moneyflow` 排在 **17:25**（早于本管道的「日线增量」）——
    它按「每只票在 bars.db 的 MAX(date)」当锚点；17:25 时当日 bar 还没入库，
    于是它只补到**前一日**就以 rc=0 退出。20:05 的管道看到"12h 内成功过"就整步跳过
    ⇒ **当日资金流永远缺**、资金页停在 T-2（2026-11-18 实测：board 最新 11-16，源 11-18 仅 7 只）。

    护栏：去重命中后，再看 `moneyflow_daily` 对「bars.db 最新交易日」的覆盖——
    覆盖 < min_codes 只 ⇒ 去重作废、本轮照跑（幂等 INSERT OR REPLACE，重跑无副作用）。
    返回 (是否不足, 说明)。
    """
    try:
        import sqlite3
        from data.cache import CACHE_DIR
        bpath = CACHE_DIR / "bars.db"
        mpath = CACHE_DIR / "moneyflow.db"
        if not bpath.exists() or not mpath.exists():
            return True, "bars.db/moneyflow.db 不存在"
        b = sqlite3.connect("file:%s?mode=ro" % str(bpath).replace("\\", "/"), uri=True, timeout=15)
        try:
            day = b.execute("SELECT MAX(date) FROM daily_bar WHERE adjust='none'").fetchone()[0]
        finally:
            b.close()
        if not day:
            return True, "bars.db 无交易日"
        b2 = sqlite3.connect("file:%s?mode=ro" % str(bpath).replace("\\", "/"), uri=True, timeout=15)
        try:
            total = b2.execute("SELECT COUNT(DISTINCT code) FROM daily_bar WHERE date=? AND adjust='none'", (day,)).fetchone()[0]
        finally:
            b2.close()
        m = sqlite3.connect("file:%s?mode=ro" % str(mpath).replace("\\", "/"), uri=True, timeout=15)
        try:
            n = m.execute("SELECT COUNT(DISTINCT code) FROM moneyflow_daily WHERE date=?", (day,)).fetchone()[0]
        finally:
            m.close()
        # ★阈值取相对覆盖：≥50% 的当日有 bar 的股票才算"够新"（绝对 1000 只对 5000 只的市场太松）
        need = max(min_codes, int(total * 0.5)) if total else min_codes
        return (n < need), "bars 最新 %s：资金流 %d 只 / 当日有 bar %d 只 / 阈值 %d" % (day, n, total, need)
    except Exception as e:                                           # noqa: BLE001
        return True, "检查失败：%s" % str(e)[:80]


def _dedup_hit(name, now=None):
    """★R353：该步骤的独立任务若在有效期内**成功**（rc=0）⇒ 返回 (任务名, 台账时刻, 分钟前)，否则 None。

    只读台账、只做判定（**不**动任何产物）；异常一律回 None（去重永不阻断管道）。
    """
    task = _dedup_task(name)
    if not task:
        return None
    # ★R531（2026-11-24 实证）：原来的判据只看"台账里**已完成**且 rc=0" ⇒ **正在运行的任务不算命中**
    #   ⇒ 于是 19:35:33 手工启动 LWQuant-Moneyflow、19:35:45 管道启动时又跑一遍同一个
    #   p11_moneyflow.py ⇒ **同一脚本并发两遍**（两个 worker 各烧 ~100s CPU）⇒ 两边都变慢，
    #   该步 23 分钟没完，整条管道被拖住、20:05 那轮被锁跳过。
    #   ⇒ 先查"该任务是否**正在运行**"（锁文件 + 活 pid，与 detect_contention 同源）：
    #     正在运行 ⇒ 本轮跳过（宁可少跑一次，也不要同脚本并发）。
    try:
        if task in (detect_contention() or {}).get("names", []):
            return (task, "运行中，本轮跳过（避免同脚本并发）", 0)
    except Exception:
        pass
    try:
        dd = _dp_cfg().get("dedup") or {}
        fresh_min = float(dd.get("fresh_within_min") or 720)
    except Exception:
        fresh_min = 720.0
    try:
        from data import task_runs as _tr
        rec = (_tr.last_ends() or {}).get(task) or {}
        if int(rec.get("rc")) != 0:
            return None
        ts = str(rec.get("ts") or "")
        age = ((now or datetime.now()) - datetime.strptime(ts[:19], "%Y-%m-%d %H:%M:%S")).total_seconds() / 60.0
        if age < 0 or age > fresh_min:
            return None
        return (task, ts, int(round(age)))
    except Exception:
        return None


def _dp_cfg():
    """读 `config/params.yaml` 的 `data.daily_pipeline.*`（缺失/不可解析 ⇒ 空 dict，**绝不**阻断管道）。"""
    try:
        import yaml
        _d = (yaml.safe_load((BASE / "config" / "params.yaml").read_text(encoding="utf-8-sig")) or {})
        _dp = ((_d.get("data") or {}).get("daily_pipeline") or {})
        return _dp if isinstance(_dp, dict) else {}
    except Exception:
        return {}


def detect_contention(exclude=("LWQuant-DailyPipeline",)):
    """★R351：探测**并发作业** —— 台账 `logs/task_runs/*.lock` 里 pid 仍存活的锁持有者。

    为什么用锁而不是扫进程名：锁是"某个任务正在跑"的唯一登记点（`data/task_runs.py`），
    进程名扫不准（python.exe 都同名）；pid 存活判定与 `task_runs.is_running()` 同源（`_pid_alive`）。
    """
    names = []
    try:
        for lp in sorted((LOG_DIR / "task_runs").glob("*.lock")):
            nm = lp.stem
            if nm in exclude:
                continue
            try:
                rec = json.loads(lp.read_text(encoding="utf-8-sig", errors="replace"))
            except Exception:
                rec = {}
            pid = rec.get("pid") if isinstance(rec, dict) else None
            if pid and _pid_alive(pid):
                names.append(nm)
    except Exception:
        pass
    mult = 1.0
    if names:
        try:
            mult = max(1.0, float(_dp_cfg().get("contention_multiplier") or 2.0))
        except Exception:
            mult = 2.0
    return {"n": len(names), "names": names, "multiplier": mult}


def probe_contention():
    """★R351：在 main() 开头探一次并发（此后每个步骤的超时都乘该倍率）。"""
    global _CONTENTION
    c = detect_contention()
    c["probed"] = True
    _CONTENTION = c
    if c["n"]:
        head = ", ".join(c["names"][:6]) + ("…" if c["n"] > 6 else "")
        log(f"⚠ 检测到 {c['n']} 个并发作业（{head}）⇒ 本轮步骤超时 ×{c['multiplier']:.1f}"
            f"（config/params.yaml → data.daily_pipeline.contention_multiplier）")
    else:
        log("· 无并发作业（独占盘面）⇒ 步骤超时不放大")
    return c


def _step_timeout(name, base):
    """★R351：实际超时 =（config 覆盖值 或 代码基础值）× 并发倍率。"""
    try:
        _ov = _dp_cfg().get("step_timeouts") or {}
        if _ov.get(name):
            base = float(_ov[name])
    except Exception:
        pass
    try:
        mult = float(_CONTENTION.get("multiplier") or 1.0)
    except Exception:
        mult = 1.0
    return max(1.0, float(base) * (mult if mult > 0 else 1.0))


def _step_policy(name):
    """★R352：`config/params.yaml → data.daily_pipeline.step_policy.<步骤名>` 的按步骤策略。

    支持键（缺省/读不到 ⇒ 空 dict，行为与 R351 完全一致，**绝不**因配置问题改变判据）：
      · soft: true            —— 失败/超时只告警（不进 FAILED_STEPS，进 SOFT_FAILED_STEPS）
      · partial_exit: [6]     —— 设计内部分完成（追加到调用点已有的 partial_exit）
      · tolerate_exit: [2]    —— 脚本自报"本轮不适用"的退出码 ⇒ ⊘ 跳过（SKIPPED_STEPS）
    为什么放在 params.yaml 而不是写死在调用点：这些阈值/判据会随盘面与上游脚本行为变，
    按 AGENTS.md 铁律「会变的东西放 config/*.yaml」，改配置即生效、不必改代码。
    """
    try:
        pol = (_dp_cfg().get("step_policy") or {}).get(name)
        return pol if isinstance(pol, dict) else {}
    except Exception:
        return {}


def _as_rcs(v):
    """把配置里的退出码写成 tuple[int]（容忍 6 / [6] / "6" 三种写法）。"""
    if v is None:
        return ()
    if isinstance(v, (int, str)):
        v = [v]
    out = []
    for x in v:
        try:
            out.append(int(x))
        except Exception:
            pass
    return tuple(out)


def run_step(name, cmd, timeout=3600, ok_exit=(0,), soft=False, partial_exit=(), tolerate_exit=(),
             key=None):
    """跑一个步骤；★R730 起同时维护**步骤台账**（`logs/daily_pipeline_steps.json`）。

    `key`：台账主键，缺省=步骤名。只有「因子池评分补跑」这类名字带运行时标签的步骤需要显式给
    一个稳定 key（否则 scheduler/publisher 两套标签会被台账当成两个步骤）。
    """
    key = key or name
    # ★R730：先判"这次要不要跑这一步" —— 断点续跑 / --only / --from / --fail-fast 的唯一判定点。
    #   跳过时**不写台账**（否则会把上一轮真实的 ok/failed 覆盖成"没跑"，续跑就失真）。
    if not _step_in_plan(key, name):
        _prev = str((_STEP_LEDGER.get(key) or {}).get("status") or "")
        if _ABORT["flag"]:
            _why = "已中止（--fail-fast；前一步失败）"
        elif _prev in _DONE:
            _why = "本夜已成功（%s）" % _prev
        else:
            _why = "不在本次 --only/--from 范围"
        log(f"  ⇉ {name} 跳过（{_why}）")
        _STEP_SKIPPED.append(f"{name}（{_why}）")
        return True
    # ★2026-10-06 C5 硬化（用户任务）：soft=True = 该步失败/超时只告警，不登记 FAILED_STEPS。
    #   动机：C5「因子池评分补跑」是**兜底**步骤（scan 用旧评分也能出池，只是分数旧）；
    #   修复 MP-2 后它一跑就是全量分钟因子（分钟级最坏 5~15 分钟），若与 18:30 主链
    #   其它步骤抢时/超时，旧行为会把整条日链判失败（exit 1）、上层（manual_update_worker /
    #   dev_auto / 数据源软件 runner）判「全天数据失败」，远比「评分滞后一天」更糟。
    #   改为 soft 后：失败只在日志留 ⚠ + 末尾的新鲜度行，链路照常继续
    #   （scan 该用旧评分就用旧评分，且 _fp_fresh() 那行已写明「评分落后」）。
    # ★R352：按步骤策略（config/params.yaml → data.daily_pipeline.step_policy）合并判据。
    #   调用点显式传入的参数仍然有效，配置只是**追加/覆盖**（读不到配置时行为与 R351 完全一致）。
    _pol = _step_policy(name)
    if _pol:
        if _pol.get("soft") is not None:
            soft = bool(_pol["soft"])
        if _pol.get("partial_exit"):
            partial_exit = tuple(partial_exit) + _as_rcs(_pol["partial_exit"])
        tolerate_exit = _as_rcs(_pol.get("tolerate_exit"))
    # ★R353：去重 —— 同脚本的独立计划任务在有效期内已成功 ⇒ 本步跳过（同一天不做两遍，别抢同一块盘）
    _dd = _dedup_hit(name)
    # ★2026-11-18：资金流去重加新鲜度护栏（Moneyflow 17:25 跑在日线增量之前 ⇒ 只补到前一日）
    if _dd and name == "个股资金流日更":
        _short, _why = _moneyflow_insufficient()
        if _short:
            log(f"  ↻ {name} 去重作废（{_why}）—— 本轮照跑（幂等，补当日锚点）")
            _dd = None
    if _dd:
        log(f"  ⇉ {name} 跳过（已由 {_dd[0]} 于 {_dd[1]} 成功完成，{_dd[2]} 分钟前，rc=0）"
            f" —— config: data.daily_pipeline.dedup")
        DEDUP_STEPS.append(f"{name}（已由 {_dd[0]} 于 {_dd[1]} 完成）")
        _ledger_set(key, name, "dedup", detail=f"已由 {_dd[0]} 于 {_dd[1]} 完成")
        return True
    # ★2026-11-16：运维逃逸阀 —— `DSQ_SKIP_STEPS="步骤名1,步骤名2"` 让本步直接跳过（记 SKIPPED_STEPS）。
    #   动机：`不复权价缺口体检+补齐` 在云盘上会扫 bars.db（8.5 GB）历史缺口，实测 21:03→21:1x
    #   十几分钟没有一行输出；而它只是「历史缺口修复」类派生步骤，日链其余步骤与它无依赖。
    #   没有这个旋钮时运维只能整条链陪跑或强杀 —— 强杀会留下孤儿子进程继续抢 bars.db
    #   （2026-11-16 21:0x 现场：20:24 的孤儿跑到 21:12，把 21:03 的新实例堵死）。
    _skip = {s.strip() for s in (os.environ.get("DSQ_SKIP_STEPS") or "").split(",") if s.strip()}
    _skip |= set(_RESUME.get("cli_skip") or set())          # ★R730：另有 --skip 命令行入口
    if name in _skip or key in _skip:
        log(f"  ⊘ {name} 跳过（DSQ_SKIP_STEPS 指定 · 运维逃逸阀）")
        SKIPPED_STEPS.append(f"{name}（DSQ_SKIP_STEPS）")
        _ledger_set(key, name, "op_skip", detail="DSQ_SKIP_STEPS")
        return True
    # ★R351：超时先过「config 覆盖 × 并发倍率」两道（不放大时与原值完全一致）
    timeout = _step_timeout(name, timeout)
    log(f"▶ {name} ..." + (f"（超时上限 {timeout:.0f}s）" if _CONTENTION.get("multiplier", 1.0) > 1.0 else ""))
    _ledger_set(key, name, "running")
    t0 = time.time()
    try:
        # ★2026-09-14：子进程统一 UTF-8（PYTHONUTF8/PYTHONIOENCODING）——否则 GBK 控制台下
        #   print 非 GBK 字符（⚡/🤝/📊）直接 UnicodeEncodeError 退出（scan.py --pitch 曾整步失败）。
        _env = dict(os.environ)
        _env["PYTHONUTF8"] = "1"
        _env["PYTHONIOENCODING"] = "utf-8"
        # ★★2026-11-27 R701（业主：「修复优化图片中存在的问题」）——**子进程输出实时上屏**。
        #   旧实现 `subprocess.run(capture_output=True)` 有两个后果：
        #     ① 子脚本 stdout 是**管道** ⇒ Python 按 4~8 KB 块缓冲，脚本明明有进度行也一行不吐
        #        （现场：`资金流向看板` 3600 s 里「已输出 0 行」，与 R698/R699 同一观感）；
        #     ② 即便加了 `-u`，capture_output 也要等进程结束才写日志 ⇒ 长步骤全程静默。
        #   现在 Popen + 读线程 + 0.3 s 轮询：每来一行就打 `  │ <行>`（前 _STREAM_MAX 行），
        #   既保证「每个长步骤都能看到在干什么」，又不会把控制台刷爆（超出的折叠成一行提示）。
        #   `PYTHONUNBUFFERED=1` 双保险（命令行未带 -u 的步骤也即时输出）。
        _env["PYTHONUNBUFFERED"] = "1"
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, env=_env, encoding="utf-8", errors="replace",
                                bufsize=1)
        _lines, _lock = [], threading.Lock()

        def _pump(stream=proc.stdout):
            try:
                for _ln in stream:
                    with _lock:
                        _lines.append(_ln.rstrip("\n"))
            except Exception:
                pass

        _th = threading.Thread(target=_pump, daemon=True)
        _th.start()
        _shown = 0
        _timed_out = False
        while True:
            if proc.poll() is not None:
                break
            if time.time() - t0 > timeout:
                _timed_out = True
                _kill_tree(proc)
                break
            time.sleep(0.3)
            with _lock:
                _pending = _lines[_shown:]
            for _ln in _pending:
                if _shown < _STREAM_MAX:
                    log("  │ " + _ln[:400])
                elif _shown == _STREAM_MAX:
                    log(f"  │ …（后续输出已折叠；本步共 {len(_lines)} 行，完整内容见日志）")
                _shown += 1
        _th.join(timeout=10)
        # 收尾补打：进程退出后管道里可能还剩几行（上面轮询是 0.3 s 一次，最后一批没来得及打）
        with _lock:
            _pending = _lines[_shown:]
        for _ln in _pending:
            if _shown < _STREAM_MAX:
                log("  │ " + _ln[:400])
            elif _shown == _STREAM_MAX:
                log(f"  │ …（后续输出已折叠；本步共 {len(_lines)} 行，完整内容见日志）")
            _shown += 1
        with _lock:
            stdout_text = "\n".join(_lines)
        rc = proc.returncode if proc.returncode is not None else -1
        if _timed_out:
            raise subprocess.TimeoutExpired(cmd, timeout)
        # ★2026-09-15：ok_exit 允许「退出码即业务语义」的步骤（如 take_profit_check
        #   有止盈提示时 return 1）—— 原实现把 rc!=0 一律记失败，导致**任一止盈告警
        #   就把整条日链判为失败**（FAILED_STEPS → exit 1），属误报。
        ok = rc in tuple(ok_exit)
        # ★R351：设计内「部分完成」（脚本自报到达自身时限、下轮继续）—— 不算失败，但要露出来
        part = bool(partial_exit) and (rc in tuple(partial_exit))
        # ★R352：脚本自报"本轮不适用"（如 `日线增量` 在收盘前 rc=2 拒绝落库，防假收盘 bar）
        skip = bool(tolerate_exit) and (rc in tuple(tolerate_exit))
        tail = ((stdout_text or "").strip().splitlines() or [""] )[-3:]
        tail = [x for x in tail if x]
        if skip:
            log(f"  ⊘ {name} 跳过 (exit={rc}, {time.time()-t0:.0f}s) "
                f"—— 设计内：脚本自报本轮不适用（config: step_policy.tolerate_exit）"
                + (f" | {' | '.join(tail)}" if tail else ""))
            SKIPPED_STEPS.append(f"{name}（exit={rc} 本轮不适用）")
            _ledger_set(key, name, "design_skip", rc=rc, dur=time.time() - t0,
                        detail="脚本自报本轮不适用（tolerate_exit）")
            ok = True        # 设计内跳过**不是失败**（例如收盘前拒绝写当日 bar）
        elif ok:
            log(f"  ✓ {name} 完成 ({time.time()-t0:.0f}s)" + (f" | {' | '.join(tail)}" if tail else ""))
            _ledger_set(key, name, "ok", rc=rc, dur=time.time() - t0)
        elif part:
            log(f"  ◐ {name} 部分完成 (exit={rc}, {time.time()-t0:.0f}s) "
                f"—— 设计内：脚本自报到达自身时限，下轮继续" + (f" | {' | '.join(tail)}" if tail else ""))
            PARTIAL_STEPS.append(f"{name}（exit={rc} 到达自身时限，部分完成，下轮继续）")
            _ledger_set(key, name, "partial", rc=rc, dur=time.time() - t0,
                        detail="到达自身时限，下轮继续")
            ok = True        # ★R351：设计内部分完成**对调用方等同成功**（不是数据错，是单轮预算）
        else:
            err = tail[-3:] or []
            log(f"  ✗ {name} 失败 (exit={rc}, {time.time()-t0:.0f}s)" + (f" | {' | '.join(err)}" if err else ""))
            _ledger_set(key, name, "soft_failed" if soft else "failed", rc=rc, dur=time.time() - t0,
                        detail=" | ".join(err))
            if soft:
                log(f"  ⚠ {name} 失败（soft 步骤：只告警，不判整链失败；★R352：仍登记进运行记录，"
                    f"由 LWQuant-DailyRetry 稍后重跑修复）")
                SOFT_FAILED_STEPS.append(name)
            else:
                FAILED_STEPS.append(name)
                if _RESUME["active"] and _RESUME.get("fail_fast"):
                    _ABORT["flag"] = True
                    log("  ⊘ --fail-fast：已中止后续步骤（本轮只跑批到失败点）")
        return ok
    # ★2026-10-04 A1 修复（审计 dshquant_downloaders.md §2 BLOCKER-1）：
    #   这两条是下载失败**最典型的两条路径**（超时 / 起进程失败），旧实现只 log + `return False`，
    #   而 `FAILED_STEPS` 的唯一 append 点在「子进程正常结束但退出码非 0」那一支（本函数上方）。
    #   ⇒ 超时/异常后 `FAILED_STEPS` 为空，main() 末尾 `if FAILED_STEPS:` 不成立 → **退出码 0**，
    #   上层（manual_update_worker / dev_auto / 「数据源软件」runner）全部判"成功"，
    #   而数据域静默停在旧日期。最典型受害者：`分钟 7z 增量 → parquet`（timeout=7200）
    #   与 `日线增量（a-stock-data 腾讯批量）`（timeout=600）——恰是最耗时、最易超时的两步。
    #   登记时带**原因**，好让末尾那行「失败步骤 N: …」直接说明是超时还是起进程失败。
    except subprocess.TimeoutExpired:
        log(f"  ✗ {name} 超时（timeout={timeout}s）")
        _ledger_set(key, name, "soft_failed" if soft else "timeout", dur=time.time() - t0,
                    detail=f"超时 >{timeout}s")
        if soft:
            log(f"  ⚠ {name} 超时（soft 步骤：只告警，不判整链失败；★R352：登记进运行记录待重跑）")
            SOFT_FAILED_STEPS.append(f"{name}（超时 >{timeout}s）")
        else:
            FAILED_STEPS.append(f"{name}（超时 >{timeout}s）")
            if _RESUME["active"] and _RESUME.get("fail_fast"):
                _ABORT["flag"] = True
                log("  ⊘ --fail-fast：已中止后续步骤（本轮只跑批到失败点）")
        return False
    except Exception as e:
        log(f"  ✗ {name} 异常: {str(e)[:80]}")
        _ledger_set(key, name, "soft_failed" if soft else "error", dur=time.time() - t0,
                    detail=f"{type(e).__name__}: {str(e)[:120]}")
        if soft:
            log(f"  ⚠ {name} 异常（soft 步骤：只告警，不判整链失败；★R352：登记进运行记录待重跑）")
            SOFT_FAILED_STEPS.append(f"{name}（起进程/执行异常 {type(e).__name__}）")
        else:
            FAILED_STEPS.append(f"{name}（起进程/执行异常 {type(e).__name__}）")
            if _RESUME["active"] and _RESUME.get("fail_fast"):
                _ABORT["flag"] = True
                log("  ⊘ --fail-fast：已中止后续步骤（本轮只跑批到失败点）")
        return False


def health_check():
    """数据健康巡检：重复行/最新日期/覆盖率"""
    import sqlite3
    con = connect_ro((CACHE_DIR / 'bars.db').as_posix(), timeout=3)
    dup = con.execute("SELECT COUNT(*) FROM (SELECT code,date,adjust,COUNT(*) c FROM daily_bar GROUP BY code,date,adjust HAVING c>1)").fetchone()[0]
    # ★#143 双库合并探测最新日（08-12 起增量写 bars_incr_*.db，单库会误报旧日）
    latest = con.execute("SELECT MAX(date) FROM daily_bar WHERE adjust='qfq'").fetchone()[0]
    try:
        for _p in sorted(CACHE_DIR.glob("bars_incr_*.db"))[-3:]:
            try:
                _c = connect_ro(_p, timeout=3)
                _m = _c.execute("SELECT MAX(date) FROM daily_bar WHERE adjust='qfq'").fetchone()[0]
                _c.close()
                if _m and _m > latest:
                    latest = _m
            except Exception:
                pass
    except Exception:
        pass
    bs = con.execute("SELECT COUNT(DISTINCT code) FROM daily_bar WHERE date=? AND adjust='qfq' AND (code LIKE 'sh.%' OR code LIKE 'sz.%')", (latest,)).fetchone()[0]
    con.close()
    log(f"  [巡检] bars.db 重复={dup} | 最新={latest}（双库合并） | 残留baostock格式={bs}")
    if bs > 0:
        log(f"  ⚠️ 发现 {bs} 行 baostock 格式残留（需清理）")
    if dup > 0:
        log(f"  ⚠️ 发现 {dup} 行重复（需清理）")
    return dup == 0 and bs == 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--minute-dir", type=str, default=DEFAULT_MINUTE_DIR)
    ap.add_argument("--skip-scan", action="store_true", help="跳过机会扫描/Pitch")
    # ── ★R730：断点续跑 / 分片跑批（详见文件头 R730 段）─────────────────────────
    ap.add_argument("--resume", action="store_true",
                    help="只重跑本夜未成功的步骤（从最早的硬失败步骤起重跑；之前已 ok 的秒跳）")
    ap.add_argument("--only", default="",
                    help="只跑指定步骤（逗号分隔；名字/名字子串/--list-steps 序号）——分片跑批用")
    ap.add_argument("--from", dest="from_step", default="",
                    help="从某步骤起跑到结尾（名字/子串/序号）")
    ap.add_argument("--skip", dest="skip_steps", default="",
                    help="跳过指定步骤（逗号分隔；等价于临时 DSQ_SKIP_STEPS）")
    ap.add_argument("--fail-fast", action="store_true",
                    help="遇到第一个失败步骤就中止后续（配合 --only 做单批验证）")
    ap.add_argument("--list-steps", action="store_true",
                    help="打印上一轮步骤台账（状态/耗时/退出码）后退出 —— 断点续跑的可视化入口")
    args = ap.parse_args()

    if args.list_steps:
        return print_last_steps()

    # ★R730：分片跑批（--only/--from/--skip）**不覆盖"最近一轮"运行记录**（见 write_run_record）。
    _canonical = (not (args.only or args.from_step or args.skip_steps))

    # ★#359 互斥锁：防与 dev_auto（18:00/22:00 每 4h）并发写同一批产物（daily_signal/pitch_v2 等）
    #   锁文件存在且未过期（<2h）说明另一管道在跑 → 本管道跳过（避免 18:30 与 18:00 dev_auto 重叠打架）
    import os as _os
    _lock = BASE / "data" / "logs" / "daily_pipeline.lock"
    _lock.parent.mkdir(parents=True, exist_ok=True)
    # ★★R51：锁从「纯时间判据」升级为「**时间 + 持有进程存活**」。
    #   起因（本轮实测）：复跑被外层 Tee-Object 失败**连带杀掉**，进程没了但锁还在
    #   （mtime 22:34:08）⇒ 之后 2 小时内任何一轮都会**静默跳过**（而"跳过"看起来是正常的）。
    #   现在：锁里写 pid；pid 不在 ⇒ 判定陈旧，**立即接管并继续**（在日志与运行记录里说明）。
    try:
        _stale_reason = ""
        if _lock.exists():
            _age = time.time() - _lock.stat().st_mtime
            _holder = None
            try:
                _raw = _lock.read_text(encoding="utf-8-sig").strip()      # ★剥 BOM（外部工具写的锁带 BOM）
                _holder = int(json.loads(_raw).get("pid")) if _raw.startswith("{") else int(float(_raw))
            except Exception:
                _holder = None
            # ★语义（保守优先）：**只有"锁里写了 pid 且该进程确实不在"才判陈旧**（可证明的死亡）。
            #   拿不到 pid（旧版锁/内容损坏）⇒ 尊重 TTL，宁可少跑一轮，也不冒**并发写**的风险。
            _dead = (_holder is not None) and (not _pid_alive(_holder))
            if _age < 7200 and not _dead:
                _who = ("pid=%s" % _holder) if _holder is not None else "无 pid（旧版锁⇒按 TTL 尊重）"
                log(f"⚠ 另一管道（dev_auto/手动更新）正在运行中（{_who}，锁 {_age/60:.1f} 分钟）→ 本轮跳过")
                write_run_record("skipped", f"lock（{_who}，锁 {_age/60:.1f} 分钟）")
                return
            _stale_reason = ("持有进程 pid=%s 已不在" % _holder) if _dead else ("锁已过期 %.1f 小时" % (_age / 3600.0))
            log(f"↻ 接管陈旧锁（{_stale_reason}）→ 继续执行本轮")
            try:
                _lock.unlink(missing_ok=True)      # ★R573：接管前先删，否则下面 O_EXCL 会失败
            except Exception:
                pass
        # ★★R573：**原子抢锁**（O_CREAT|O_EXCL）—— 消除 TOCTOU 竞态。
        #   旧实现：`if _lock.exists(): ...` 再 `_lock.write_text(...)` ⇒ 两个实例在同一秒
        #   都判"锁不存在" ⇒ 都写 ⇒ **都跑**（实测 2026-11-24 21:38:03 两个管道同时进入，
        #   两个 `日线增量` 并发写 bars.db ⇒ sqlite3.OperationalError ⇒ 一步失败）。
        #   O_EXCL 由内核保证原子：只有一个能创建成功，另一个立刻 FileExistsError ⇒ 跳过。
        try:
            _fd = os.open(str(_lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            log("⚠ 并发抢占失败：锁刚被另一实例创建 → 本轮跳过")
            write_run_record("skipped", "lock（并发抢占失败，另一实例已抢到）")
            return
        with os.fdopen(_fd, "w", encoding="utf-8") as _lf:
            _lf.write(json.dumps({"pid": os.getpid(), "ts": time.time(),
                                  "started": datetime.now().strftime("%Y-%m-%d %H:%M:%S")},
                                 ensure_ascii=False))
    except Exception as _e:
        log(f"锁检查异常（继续执行）: {_e}")

    # ★2026-08-14 非交易日跳过：周末无新行情，分钟/日线/因子池/扫描全幂等但纯浪费算力
    #   （尤其因子池评分补跑 30+ 分钟），直接跳过；周一自动恢复。节假日（工作日）幂等无害，不拦。
    import datetime as _dt
    if _dt.date.today().weekday() >= 5:
        log("非交易日（周末）→ 跳过每日管道（数据保持 bars.db 现有，下一交易日正常跑）")
        write_run_record("skipped", "weekend（非交易日）")               # ★R51：跳过也要留记录
        return
    log("=== 每日数据管道启动 ===")
    # ★R351：探并发作业 → 决定本轮所有步骤超时的倍率（写进日志与运行记录；无并发时倍率=1.0，行为与从前一致）
    probe_contention()

    # ★★R730：断点续跑计划（唯一判定点；run_step 只做成员判定）。
    #   为什么在探并发之后：超时倍率会影响"哪些步骤算超时"，计划本身不依赖它，但日志顺序更清楚。
    _RESUME["night"] = _night_id()
    _load_ledger()
    _mode = ("resume" if args.resume else
             ("only" if args.only else ("from" if args.from_step else "all")))
    # ★台账"基础"判定：分片运行（--only/--from）若没有既有台账，只能产出一份**稀疏**台账
    #   （只记了这几步）⇒ 标 partial，禁止后续 --resume 拿它当"其余步骤都已 ok"的依据。
    _had_ledger = bool(_STEP_LEDGER)
    if _mode in ("only", "from"):
        if not _had_ledger:
            _LEDGER_BASIS["value"] = "partial"
        elif not _LEDGER_BASIS["value"]:
            _LEDGER_BASIS["value"] = "full"
    else:
        # 整链（或已判定"退回整链"的 --resume）跑完即覆盖全部步骤 ⇒ 台账恢复为可续跑的 full 基础。
        #   ★不能写成 `... or "full"`：那样一次 --only 留下的 partial 会永远粘住，
        #   之后每次 --resume 都退回整链（实测踩到）。
        _LEDGER_BASIS["value"] = "full"
    _plan = plan_resume(_mode, only_tokens=args.only.split(",") if args.only else (),
                        from_token=args.from_step, skip_tokens=args.skip_steps.split(",") if args.skip_steps else ())
    _RESUME["active"] = (_mode != "all")
    _RESUME["mode"] = _plan["mode"]
    _RESUME["allowed"] = _plan["allowed"]
    _RESUME["targets"] = list(_plan["targets"] or [])
    _RESUME["note"] = _plan["note"]
    _RESUME["fail_fast"] = bool(args.fail_fast)
    if args.skip_steps:
        _RESUME["cli_skip"] = {s.strip() for s in args.skip_steps.split(",") if s.strip()}
    if _mode != "all":
        log(f"=== 断点续跑（{_mode}）=== {_plan['note']}")
    if _plan["mode"] == "error":
        log(f"✗ 续跑参数错误：{_plan['note']}")
        write_run_record("failed", f"续跑参数错误：{_plan['note']}", canonical=_canonical)
        try:
            _lock.unlink(missing_ok=True)
        except Exception:                                  # noqa: BLE001
            pass
        sys.exit(2)
    if _RESUME["active"] and not _RESUME["targets"] and _RESUME["mode"] == "only":
        log("✓ 无需续跑：本夜台账里没有未完成的步骤（也不在 --only 范围）")
        write_run_record("ok", "resume: 无需续跑（本夜台账全部 ok/dedup，或 --only 未命中）",
                         extra={"night": _RESUME["night"], "resume": {
                             "mode": _mode, "targets": [], "note": _plan["note"]}})
        try:
            _lock.unlink(missing_ok=True)
        except Exception:                                  # noqa: BLE001
            pass
        return

    # 1) 分钟 7z 增量 → parquet（★2026-08-09 切换：minute.db 被系统锁 → 走 parquet 绕行方案，
    #    convert_7z_to_parquet.py 输出到 incr_parquet/，minute_reader fallback 读取；旧 ingest_minute_7z 保留待锁释放）
    run_step("分钟 7z 增量 → parquet", [PY, str(BASE / "data" / "convert_7z_to_parquet.py")], timeout=7200)
    # 2) 日线增量 ★2026-08-10 双通道：Tushare 主服务器优先（按日全市场 0.8s，quantdata888 实测可用），
    #    baostock 半挂起（单只 40s）降级为兜底；Tushare 盘后数据未出（17:00 前）时自动跳过不卡链
    # ★2026-09-15 顺序调整：日线增量**上移到分钟步骤之前**——① 分钟回填与分钟因子的股票池/
    #   preclose 都取自 bars.db 当日数据，先补齐日线才不会漏当日；② 原顺序下 bars.db 尚无当日，
    #   分钟因子 preclose 只能回退首根 open（open_gap 恒 0）。
    _tushare_state = "failed"      # ★2026-11-18：超时/异常时也要有值，避免下面 NameError
    try:
        # ★2026-08-14 超时 120→300s：incremental_daily_tushare 含 trade_cal+daily+adj_factor×2+daily_basic
        #   多次全市场调用 + 代理服务器 间歇超时重试，120s 常超 → 误走 baostock 慢兜底（几小时）
        _rt = subprocess.run(
            [PY, "-X", "utf8", str(BASE / "data" / "incremental_daily_tushare.py")],
            capture_output=True, text=True, timeout=300, encoding="utf-8", errors="replace")
        _tushare_ok = _rt.returncode == 0 and ("已入库" in (_rt.stdout or ""))
        # ★2026-11-18：三态分类（ok / not-configured / failed），日志不再把"未接入"写成"失败"。
        from data import tushare_status as _tstat
        _tushare_state = _tstat.classify(_rt.stdout or "", _rt.returncode)
        log(f"日线增量(Tushare): {(_rt.stdout or '').strip().splitlines()[-1] if (_rt.stdout or '').strip() else '无输出'}")
    except subprocess.TimeoutExpired:
        _tushare_ok = False
        log("  ⚠ Tushare 日线增量超时")
    except Exception:
        _tushare_ok = False
    if not _tushare_ok:
        # ★2026-09-14：Tushare 无 token/失败 → 回退 a-stock-data 腾讯批量增量（默认 2 并发，
        #   一次请求数百只、全市场数秒），不再做 baostock 全市场兜底（规避账号风控）。
        # ★2026-11-18：把「未接入（缺 token）」与「真失败」分开写日志 —— 缺省无 token 是设计内，
        #   原来只写「回退」，明细里却像"Tushare 坏了"，排查时误导。
        if _tushare_state == "not-configured":
            log("  ⇉ 日线增量(Tushare) 未接入（未配置 token，设计内跳过）→ 回退 a-stock-data 腾讯批量增量（2 并发）")
        elif _tushare_state == "failed":
            log("  ⚠ 日线增量(Tushare) 失败 → 回退 a-stock-data 腾讯批量增量（2 并发）")
        run_step("日线增量（a-stock-data 腾讯批量）",
                 [PY, "-X", "utf8", str(BASE / "data" / "incremental_daily_astock.py"),
                  "--workers", "2"], timeout=600)
    # ★R356：本地交易日历维护（sector.db::trading_calendar）——必须紧跟日线增量。
    #   为什么必须有这一步：`trading_calendar` 原先只有一次性迁移写过（m06_base，源快照止于
    #   2026-10-08），而 `data/backfill_trading_calendar.py` 这个**本来就存在**的维护器
    #   从来没被任何计划任务/管道调用过（config/tasks.yaml 里 calendar 零命中）⇒ 表冻结。
    #   后果：`data/trade_calendar.py::latest_closed_trade_date()` 恒返回 2026-10-08，
    #   `data/fetch_consensus_snap.py` 的 as_of 永远是那天 ⇒「快照已存在 → 跳过」，
    #   补下载跑多少轮水位都不动（业主 2026-10-17 报障）。
    #   放这里而不是最前：来源一从 bars.db 的 SH.000001 真实成交日派生（含非交易日补 0），
    #   必须等当天日线入库后才推得动；它只判过去（不会写未来行）。
    #   soft=True：日历维护失败不该阻断行情入库（只影响快照类数据集的 as_of）。
    run_step("交易日历维护（bars 派生 → 今天）",
             [PY, "-X", "utf8", str(BASE / "data" / "backfill_trading_calendar.py"),
              "--source", "bars"], timeout=300, soft=True)
    # 2.1) ★2026-09-29 平均股价（「大盘」页 /market）；★2026-09-30 全A 展示口径＝同花顺 830000。
    #   必须紧跟日线增量：本地口径只读 bars.db 的 adjust='none'（**不复权**）——当日原始价入库后才算得出当日。
    #   ① 先体检并补齐不复权缺口：腾讯日线增量是「当日快照」式，漏跑的交易日不会自愈，
    #      本步用 qfq 当日快照转存 / 腾讯不复权历史端点把缺口补上（幂等，无缺口时几秒退出）。
    #   ② 再增量重算**本地对照口径**（实测 3 秒；见 data/build_avg_price.py）——它同时是板块序列的唯一实现。
    #   ③ 最后同步**同花顺 830000**（展示口径，见 2.1.1；无客户端导出文件时自动跳过）。
    #   ★2026-12-03 R730：加**单轮预算** `--max-seconds 1500` + `partial_exit=(6,)` ——
    #   这一步是「历史缺口修复」类，40 天窗口 × 全市场逐只取数最坏可跑数小时；脚本到达预算会
    #   自报 rc=6「部分完成，下轮继续」（跨轮水位由缺口本身决定：补过的日期不再是缺口）。
    #   配合 1800s 硬超时，日链不再被它一个步骤拖住 80 分钟。
    run_step("不复权价缺口体检+补齐",
             [PY, "-X", "utf8", str(BASE / "data" / "backfill_none_bars.py"),
              "--max-seconds", "1500"], timeout=1800, partial_exit=(6,))
    # 2.1.0) ★2026-10-01 同花顺行业池刷新（「大盘」页 /market 与「资金」页 /moneyflow 的**行业真源**）。
    #   同花顺官方数据服务（fuyao）：行业指数目录 320 个（881xxx 行业 90 + 884xxx 细分行业 230）
    #   + 逐指数成分股；本步写 data/cache/ths_sector_pool.json，随后 build_avg_price / build_moneyflow
    #   自动消费（两页行业维度即切同花顺）。--refresh 强制重拉（成分会调整）；
    #   --allow-missing：拉不到时保留上一版池并按成功退出，不阻断整链。
    run_step("同花顺行业池刷新（大盘/资金页行业真源）",
             [PY, "-X", "utf8", str(BASE / "scripts" / "build_ths_sector_pool.py"),
              "--refresh", "--allow-missing"], timeout=1200)
    # 2.1.0) ★2026-11-28 通达信 880003「平均股价」（大盘页 /market 的**全A 主口径**，业主指定）。
    #   终端盘后下载的 `vipdoc/sh/lday/sh880003.day` → tdx_avg_price（幂等 INSERT OR REPLACE）。
    #   --allow-missing：终端未安装/当天未下载时按成功退出（不阻断日链；大盘页会如实提示未接入）。
    run_step("通达信 880003（A股平均股价）同步",
             [PY, "-X", "utf8", str(BASE / "data" / "ingest_tdx_avg_price.py"),
              "--allow-missing"], timeout=300)
    # 2.1.0b) ★2026-11-30 收盘后再走 7709 补一次（终端没点「盘后下载」时 .day 会停在上一交易日）：
    #   软步骤：网络不通不影响日链；成功后当日 880003 必为最终值（与页面「更新 880003」同一条通道）。
    run_step("880003 收盘更新（通达信 7709）",
             [PY, "-X", "utf8", str(BASE / "data" / "update_tdx_avg_price.py"), "--json"],
             timeout=120, soft=True)
    run_step("平均股价（大盘页：本地对照列 + 行业板块）",
             [PY, "-X", "utf8", str(BASE / "data" / "build_avg_price.py")], timeout=600)
    # 2.1.0b) ★2026-10-01 平均股价**历史前向扩展**（free-stockdb，本地口径 2016-03-31 之前那段）。
    #   为什么放这里：本地上一步是增量、不会清扩展段；但**全量重算（--rebuild）会连同扩展段一起清空**
    #   → 本步让系统自愈（幂等：扩展段已存在时秒退；free-stockdb 服务未启动时打印跳过并按成功退出）。
    run_step("平均股价历史扩展（free-stockdb 2000 起）",
             [PY, "-X", "utf8", str(BASE / "data" / "build_avg_price_ext.py")], timeout=900)
    # 2.1.0c) ★R694（2026-11-27，业主拍板「个股两融定源」）：**两融个股明细日更**。
    #   病史：`rzrq_stock.db::margin_stock` 的 MAX(date) 曾停在 **2026-09-30（停更 57 天）**，
    #   而待决清单里写着「无任何存活通路」—— ★这是**错的**：上游东财 `RPTA_WEB_RZRQ_GGMX`
    #   对 2026-10-15 / 11-25 / 11-26 都能正常返回（实测），脚本 `data/backfill_margin_stock.py`
    #   也早就在仓里（唯一缺的是**没人调度它**）。
    #   ⇒ 挂进日链（soft=True：两融断了不阻断行情/因子链），滚动窗口 10 天，
    #     脚本本身跳过已有数据的日期（幂等，无缺口时几秒退出）。
    _ms_until = datetime.now().strftime("%Y-%m-%d")
    _ms_since = (datetime.now() - timedelta(days=10)).strftime("%Y-%m-%d")
    run_step("两融个股明细日更（东财 RPTA_WEB_RZRQ_GGMX）",
             [PY, "-X", "utf8", str(BASE / "data" / "backfill_margin_stock.py"),
              "--since", _ms_since, "--until", _ms_until], timeout=1800, soft=True)
    # 2.1.1) ★2026-09-30 同花顺 830000「A股平均股价」同步（★2026-11-28 起**仅兼容通道**：
    #   全A 主口径已改为通达信 880003（见 2.1.0）；830000 只在 880003 缺失时才会被读侧启用）。
    #   该指数只在同花顺 PC 客户端内部提供（d.10jqka.com.cn 的 hs_/bk_/zs_ 命名空间与同花顺
    #   官方数据服务都不发布它）→ 由客户端把历史落成本地文件后由本步解析入库（幂等）。
    #   ★没有导出文件时 --allow-missing 直接跳过并按成功退出：不阻断日链，也不产生假失败。
    run_step("同花顺 830000（A股平均股价）同步",
             [PY, "-X", "utf8", str(BASE / "data" / "ingest_ths_avg_price.py"), "--allow-missing"],
             timeout=300)
    # 2.2) ★2026-09-30 资金流向看板（「资金」页 /moneyflow，读 /api/live/moneyflow）。
    #   ① 个股资金流日更：新浪 MoneyFlow（17:25 的计划任务 LWQuant-Moneyflow 与此步互为兜底；
    #      幂等 INSERT OR REPLACE，重跑无副作用）。缺此步则资金流数据会停在昨日。
    #   ② 聚合看板：主力净额/净占比 → 全A / 同花顺行业(881) / 同花顺细分行业(884) / 个股。
    #   ★必须排在日线增量之后：净占比 = Σ主力净额 ÷ Σ成交额，而成交额取自
    #     bars.db::daily_bar(adjust='none').amount —— 当日成交额未入库时该日净占比只能为空。
    #   ③ 东财板块五档快照（超大/大/中/小 + 领涨股）：该端点时通时不通，失败不阻断整链。
    # ★R351：`partial_exit=(6,)` —— p11_moneyflow.py 的**自报预算语义**：rc=6 = 到达 `--max-seconds`
    #   本轮时限（部分完成、下轮继续）。现场证据（10-16）：它 rc=6 被旧实现记成失败，把整条日链判红。
    #   rc=7（--fail-limit 失败过多）不列入 ⇒ 仍是真失败。
    run_step("个股资金流日更",
             [PY, "-X", "utf8", str(BASE / "data" / "migration" / "p11_moneyflow.py")],
             timeout=5400, partial_exit=(6,))
    # ★R540（2026-11-24）：新浪源只给 main_net/xlarge_net ⇒ small/mid/large 三档长期为 NULL。
    # 用「数据源软件」的 eastmoney:moneyflow（5 档齐全）**只补 NULL、不覆盖**已有值。
    # 每轮 --missing-only 取仍为 NULL 的前 400 只（★2026-11-24 实测 1.27s/只 ⇒ ≈8.5 分钟）⇒ 逐日推进，
    # 补满后自然空转；p11 已完成的票不会再动。失败不判整天失败（tolerate_exit 不涉及，超时即降级）。
    # ★R582/R596/R597：本步骤的完整口径。
    #   · **只补设计内的空白**：`p11`(新浪) 的 small/mid/large **恒为 NULL（不伪造）**
    #     ⇒ 5,560 只 NULL 是"正常的空白"，本步骤是**增值**（不是修 bug）。
    #   · **只认东财**：日频五档**只有 eastmoney_moneyflow 一家**；efinance 有五档但只是
    #     "今日盘中"粒度（补不了历史），akshare 只有净额 ⇒ 限速时**没有替代**。
    #   · **批大小 5、单批超时 300s**：实测 5 只批≈98s(rc=0)、20 只批 300s 仍超时(rc=124)

    #     ⇒ 真实成本 **~19s/只**（吞吐与批大小无关），小批能稳定跑完、大批必被杀。
    #   · **主源预检**：东财 push2his 常被 IP 级限速 ⇒ 预检 1 只，失败则 **14 秒收工**（不烧预算）。
    #   ⇒ 能力上限：能通时约 60 只/晚（5,560 只约 3 个月）；不能通时 14 秒跳过，**不影响日链**。
    run_step("资金流细分档补齐（数据源软件）",
             [PY, "-X", "utf8", str(BASE / "data" / "fetch_moneyflow_ds.py"),
              "--missing-only", "--limit", "400", "--chunk", "5", "--apply"],
             timeout=1800)
    run_step("资金流向看板（资金页）",
             [PY, "-X", "utf8", str(BASE / "data" / "build_moneyflow.py")], timeout=1800)
    # ★2026-11-27（空值体检补全 · 第 1 项建议落地）：`build_moneyflow` / p11 用 INSERT OR REPLACE
    #   重写 moneyflow_daily 时**不带 large_net** ⇒ 会把已补好的值重新置空。
    #   实测：19:12 补到 4.7 万 NULL，19:45（日链重建后）又回到 196 万。
    #   这里在资金流看板**之后**用东财恒等式 `main_net = xlarge_net + large_net` 再补一次：
    #   幂等、只填 NULL、不覆盖已有值；正常 20s 内完成，最坏（全表 1,490 万行）约 60s。
    #   soft=True：补全失败不影响日链成败（它是增值步骤，不是数据完整性门槛）。
    run_step("资金流 large_net 推导补齐（本地·幂等）",
             [PY, "-X", "utf8", str(BASE / "tools" / "fill_nulls.py"),
              "--task", "moneyflow_large_net", "--apply"],
             timeout=900, soft=True)
    # ★2026-11-28（次优路径落地）：moneyflow_daily 缺 2022-12-14 / 2024-07-16 ——
    #   新浪上游自己就缺这两天、通达信只有最近 5 天、逐笔重建差 20%，**只剩东财逐票全历史**。
    #   push2his 被 IP 限流是常态，所以这里**每天试一次**：已补齐(<100 行判定)直接跳过、零网络；
    #   窗口一开就自动补（带代码游标，600s 一段，跨天累计推进）。失败只 soft 告警。
    run_step("资金流历史缺日补全（等东财窗口·幂等）",
             [PY, "-X", "utf8", str(BASE / "tools" / "fill_moneyflow_day.py"),
              "--date", "2022-12-14,2024-07-16", "--source", "akshare", "--apply",
              "--max-seconds", "600"],
             timeout=900, soft=True)
    # 2.3) ★2026-10-04 ETF量化看板（「资金」页 /moneyflow → ETF量化看板 Tab，
    #   读 /api/live/etf_nt）：国家队 ETF 的份额、季度规模、十大持有人、价格。
    #   · 沪市份额按交易日增量补齐（上交所可按日查历史）；深市只有当日快照，靠每日留存累积
    #     ⇒ **漏一天即永久缺口**，所以这步必须每天跑（与其他快照式域同一纪律）。
    #   · 持有人全量发现扫描由脚本内置节流（config etf_nt.holder_rescan_days，缺省 7 天一次），
    #     平常只刷新已识别的国家队 ETF ⇒ 单次约 1-2 分钟。
    #   · 失败不阻断整链：ETF 看板是增强面板，缺一天只是该页数据旧一天。
    run_step("ETF量化看板（国家队 ETF 份额/持有人）",
             [PY, "-X", "utf8", str(BASE / "data" / "build_etf_nt.py")], timeout=2400)
    # 2.4) ★2026-09-15 分钟数据独立源回填（供应商当日未交付时的兜底）
    #   决策链「分钟数据」「竞价信号」两环节的**共同根因**是供应商 1m/5m 当日未交付；
    #   本步用 a-stock-data 源（腾讯分钟K 主用 / 新浪 1m 兜底 / mootdx 首选尝试）把缺口日补齐，
    #   落 data/minute/backfill/ → 下游 build_minute_factors 与 auction_strength 直接消费。
    #   幂等：供应商已交付的日子自动跳过（只补缺口日）。回填失败不阻断整链（下游仍有旧数据可用）。
    run_step("分钟数据回填（a-stock-data 源）",
             [PY, "-X", "utf8", str(BASE / "data" / "minute_backfill_astock.py"),
              "--workers", "12"], timeout=3600)
    # 2.45) ★2026-11-27（分钟线"停更两个月"的根治）：上面那步只写
    #   `data/minute/backfill/*.parquet`（腾讯口径，**amount 恒为 NaN**），而 `minute.db` 自
    #   2026-09-14 起就没有任何步骤把它灌进去 ⇒ 1m 表停在 09-14、5m 表停在 11-13。
    #   本步用**唯一带真实成交额**的通道 eltdx（TDX 7709，`amount` 已是元）全市场回补最近 2 个交易日
    #   直接写 `minute.db::minute_1m`，再聚合成 `minute_5m`（--agg5m，标签取区间末尾）。
    #   实测（2026-11-27）：5,916 只 / 470s / 新增 267 万行 / amount 空值 0；5m 聚合 53 万行。
    #   幂等：INSERT OR IGNORE；--days 2 让"漏跑一天"能自愈（eltdx 本身只保留最近约 800 根）。
    #   soft=True：分钟数据失败不阻断整链（下游 build_minute_factors 仍可用旧数据）。
    run_step("分钟线写入 minute.db（eltdx·含成交额+5m聚合）",
             [PY, "-X", "utf8", str(BASE / "tools" / "fill_minute_amount.py"),
              "--insert-missing", "--days", "2", "--agg5m", "--check-fresh", "1", "--apply"],
             timeout=1800, soft=True)
    # ★2026-11-27（缺口回补的日常化）：`minute_backfill_astock.py` 会为"供应商当日未交付"的日子
    #   写 `data/minute/backfill/{1m,5m}/YYYYMMDD.parquet`，但**没有步骤把它灌进 minute.db**
    #   —— 这就是 09-15~11-25 那 41 天缺口的成因（zip 停在 09-14，parquet 一直在产）。
    #   本步把最近 3 天的 parquet 幂等灌库（INSERT OR IGNORE：不覆盖上面 eltdx 已写入的带成交额行）。
    #   顺序刻意放在 eltdx 之后：先让带 amount 的 eltdx 数据占位，再用 backfill 补更早的空日。
    run_step("分钟缺口日入库（backfill → minute.db）",
             [PY, "-X", "utf8", str(BASE / "tools" / "fill_minute_amount.py"),
              "--ingest-backfill", "--backfill-freq", "both", "--limit-days", "3", "--apply"],
             timeout=1800, soft=True)
    #   ★--check-fresh 1：跑完自检“minute_1m 是否落后 bars.db 最新交易日超过 1 天”，
    #     落后则退出码 1 ⇒ 该 soft 步骤进 SOFT_FAILED_STEPS（页面/日报可见），
    #     但**不判整天失败**。这正是“停更两个月却没人发现”的补丁：以前只写不验。
    # 2.5) ★2026-09-14 补链：分钟因子产物（5m 形态/波动 + 1m 日内量价）
    #   决策链「分钟数据」环节检查的是产物而非原始数据；本包原无生成器 → 长期“待生成”。
    #   --days 5：重算最近 5 个交易日并合并（幂等、自愈），实测 5 天 ≈ 30-40s。
    run_step("分钟因子产物（5m/1m）", [PY, "-X", "utf8", str(BASE / "data" / "build_minute_factors.py"),
              "--days", "5"], timeout=900)
    # 2.5) ★2026-08-14 沪深300 指数刷新（baostock 单指数，秒级）——保证红绿灯数据实时性（收盘后拿到当日指数）
    run_step("沪深300指数刷新", [PY, "-X", "utf8", str(BASE / "data" / "fetch_index_daily.py")], timeout=120)
    # 2.6) ★2026-08-14 择时红绿灯（均线金叉6/12，依赖 bars.db 沪深300 日线，纯本地毫秒级）
    # ★R523（2026-11-23 实证）：该步 timeout 原为 120s，但 traffic_light 的 load_eq() 在
    #   「缓存过期」那天要重建全池等权月收益（对 bars.db 17M+ 行做每月末取样，实测 25~35s，
    #   随数据增长已远超 120s）⇒ 每次都被杀在**写 parquet 之前** ⇒ 缓存永远停在旧月份 ⇒
    #   每天重建、每天超时（2026-10-09 的同款故障复发，见 traffic_light.load_eq docstring）。
    #   给足一次性预算让它把缓存写成功：命中缓存的日子仍是秒级，只有重建日才用到这 600s。
    run_step("择时红绿灯", [PY, "-X", "utf8", str(BASE / "data" / "traffic_light.py")], timeout=600)
    # 2.7) ★因子池评分补跑（2026-08-10 总指导：C5 连续验证保底）——
    #     17:30 scheduler 若因 bars 未到当日而跳过，18:30 日线拉完后此处补跑；
    #     scheduler 幂等（latest<=done 自动跳过），bars 未更新时无副作用。
    #     放在扫描之前 → scan 的 ext_signal 能消费当日评分
    #   ★2026-10-06 修复：原实现只认外包通道 data/factorpool/core/scheduler.py（本机从未
    #   落地，data/factorpool/ 下只有 output/）⇒ 这一步恒跳过；本步又在日线增量之后，
    #   bars.db 已含当日而评分仍是前一日 ⇒ scan 静默用旧评分。改用共享
    #   通道 data/factorpool_refresh.plan()：供应商通道在则用它，否则回退本地发布器
    #   data/publish_factorpool.py --skip-if-fresh（产物已最新则秒级跳过，避免重复烧 >12 分钟）。
    try:
        from data.factorpool_refresh import plan as _fp_plan, freshness_line as _fp_fresh
    except Exception:
        sys.path.insert(0, str(BASE))
        from data.factorpool_refresh import plan as _fp_plan, freshness_line as _fp_fresh
    _fp = _fp_plan(PY)
    if _fp["cmd"]:
        # ★2026-08-11 超时 1800→2700s：scheduler 全量补跑（60 因子全流程）可能 >30 分钟
        #   （08-10 事故中修复脚本单日截面重算即 18 分钟）；幂等跳过时几秒返回，无副作用
        # ★2026-10-06 C5 硬化：soft=True —— 兜底步骤失败/超时不再把整条日链判失败；
        #   紧接着的 _fp_fresh() 行会如实写明「评分落后（scan 将用旧评分）」。
        run_step(_fp["label"] + "（C5 保底）", _fp["cmd"], timeout=_fp["timeout"], soft=True,
                 key="因子池评分补跑")
        log("  " + _fp_fresh())
    else:
        log("  ⚠ 因子池评分：供应商通道与本地发布器都缺失 → 跳过补跑")
    # 3) 健康巡检
    health_check()
    # 3.5) ★竞价强度信号（T-3 交付物，2026-08-09 接入：分钟增量入库后自动算近 3 月信号存档）
    #     用途：① 数据积累（每日 9:35 前信号）② ★反信号防守（2026-08-10：scan.py 读最新信号，
    #     strength≥6 机会池减分——60 天时效内真实生效）；★2026-08-10 修复：默认参数只算 2019 年
    #     → 动态算近 3 个月（含 20 日预热）
    from datetime import datetime as _dt, timedelta as _td
    _now = _dt.now()
    _start = (_now - _td(days=95)).strftime("%Y-%m")
    _end = _now.strftime("%Y-%m")
    run_step("竞价强度信号", [PY, str(BASE / "factors" / "opportunities" / "auction_strength.py"),
                              "--start", _start, "--end", _end], timeout=1800)
    # 4) 机会扫描 + Pitch（非必需步骤，可跳过）
    if not args.skip_scan:
        run_step("机会扫描 --pitch", [PY, "-X", "utf8", str(BASE / "factors" / "opportunities" / "scan.py"), "--pitch"], timeout=1800)
        run_step("Pitch v2 Deck", [PY, str(BASE / "factors" / "opportunities" / "pitch_v2.py")], timeout=1800)
        # ★2026-08-14 科技线收敛（Pitch 改进规格 v2 ③）：tech_pitch_v3 原仅 dev_auto 8.57 调用，
        #   依赖其时序 → 加入主链保证每晚必跑（TECH_TOP_N=6 + 竞价反信号 + 短线标注）
        run_step("科技线 Pitch v3", [PY, "-X", "utf8", str(BASE / "factors" / "opportunities" / "tech_pitch_v3.py")], timeout=1800)
    # 5) ★实盘持仓止损扫描（B-11 落地 · 外包 AI-2 position_stop_check——2026-08-10 总指导接入）
    #    定位=持仓执行层（T+1 卖出信号）；池级预警层=dev_auto stop_monitor（stop_alerts）——双引擎分工不重复：
    #    ★#367 修复：读时间戳 glob 取最新（原读固定名 portfolio.json 是 08-10 旧残留 99 字节 holding=0，
    #      导致实盘止损/止盈扫描每天被跳过——用户持仓根本没被止损引擎扫到，与"写 v2 读 v1"同坑）
    _pfs = sorted([Path(p) for p in glob.glob(str(BASE / "logs" / "portfolio_*.json"))],
                  key=lambda x: x.stat().st_mtime)
    _pfc = _pfs[-1] if _pfs else None
    if _pfc and _pfc.exists():
        try:
            import json as _j
            _pd = _j.loads(_pfc.read_text(encoding="utf-8"))
            _n_hold = sum(1 for x in (_pd.get("positions") or []) if x.get("status") == "holding")
        except Exception:
            _n_hold = 0
        if _n_hold > 0:
            run_step("实盘止损扫描", [PY, str(BASE / "risk" / "position_stop_check.py")], timeout=600)
            # ★2026-09-15：ok_exit=(0,1) —— take_profit_check 业务语义为「有止盈告警返回 1」，
            #   原实现把告警当步骤失败 → 整条日链 FAILED_STEPS → exit 1（误报）。
            run_step("实盘止盈扫描", [PY, str(BASE / "risk" / "take_profit_check.py")],
                     timeout=600, ok_exit=(0, 1))   # ★2026-08-11 百轮#4 止盈引擎
        else:
            log(f"  实盘止损/止盈扫描跳过（portfolio 无 holding 持仓，当前 {_n_hold} 只）")
            # ★2026-09-15：无持仓也要产出**当日**止盈文件——否则决策链「止盈引擎」环节
            #   永远停在上一次有持仓的日期，显示「滞后」，用户无法区分“没有持仓”与“引擎停更”。
            #   take_profit_check 在 0 持仓时同样写带当日时间戳的文件（n_positions=0）。
            run_step("实盘止盈扫描（无持仓·仅刷新当日状态）",
                     [PY, str(BASE / "risk" / "take_profit_check.py")], timeout=600, ok_exit=(0, 1))
    else:
        log("  实盘止损扫描跳过（无 portfolio 时间戳文件，未买入）")
    # ★2026-09-15 补链：全市场风控地图（决策链「风控」环节唯一生产者）
    #   原仅 dev_auto 调用 → 不跑 dev_auto 时 logs/stock_risk_map_*.json 永久停在旧日期，
    #   决策链「风控」显示滞后；且 scan.py 的 R6 风控红旗、pitch_v2 的风险清单都消费它。
    run_step("全市场风控地图", [PY, "-X", "utf8", str(BASE / "risk" / "stock_risk.py"), "--scan"], timeout=1800)
    # ★2026-08-11 观察池/决策池数据流补全（百轮#1：用户反馈"观察池数据不通"根因——
    #   pool_layers/daily_signal/远期池/突破监控 不在 17:30 管道链 → 页面停留旧数据 08-10）
    run_step("三层池（观察/候选/决策）", [PY, "-X", "utf8", str(BASE / "strategy" / "pool_layers.py"),
              "--n", "100", "--capital", "200000", "--regime-cash", "0.3"], timeout=1800)
    run_step("今日信号（择时/审计）", [PY, "-X", "utf8", str(BASE / "report" / "daily_signal.py")], timeout=1800)
    # ★DSH-Select 2.0（2026-12-04）：选股影子盘 —— 同一信号源下记录 reference / buy 两套计划，
    #   供 4 周后比较 T+1/5/20 超额与胜率。放在「今日信号」之后：消费已生成的 pool_layers/Pitch。
    #   soft=True：研究账本失败不应拖垮整条数据链；产物在 output/selection_shadow/（gitignored）。
    #   耗时实测 ≈40~60s（内部跑两次 generate：reference + buy；只读，不写生产库、不下单）。
    run_step("选股影子盘（reference vs buy）",
             [PY, "-X", "utf8", str(BASE / "strategy" / "selection_shadow.py"), "--record"],
             timeout=1800, soft=True)
    # ★2026-12-04 数据补全（四类新 alpha；全部带 rows=N 契约，soft=True 不拖垮日链）
    #   ① 社交情绪归并（只读 hot_rank/sentiment_ext，秒级；快照式漏一天永久缺口）
    run_step("社交情绪归并（热榜/电报/涨停池）",
             [PY, "-X", "utf8", str(BASE / "data" / "build_social_sentiment.py")],
             timeout=600, soft=True)
    #   ② 龙虎榜席位行为分类（账户级的公开代理；1.57M 行归并约 10~20s）
    run_step("席位行为分类（龙虎榜）",
             [PY, "-X", "utf8", str(BASE / "data" / "build_seat_flow.py")],
             timeout=900, soft=True)
    #   ③ 单笔金额分布（前向；头部 50 + 中段 50 = 100 只；约 12~15 分钟）
    run_step("单笔金额分布（前向 100 只·头部 50）",
             [PY, "-X", "utf8", str(BASE / "data" / "collect_tick_dist.py"),
              "--limit", "50", "--offset", "0"],
             timeout=1800, soft=True)
    run_step("单笔金额分布（前向 100 只·中段 50）",
             [PY, "-X", "utf8", str(BASE / "data" / "collect_tick_dist.py"),
              "--limit", "50", "--offset", "300"],
             timeout=1800, soft=True)
    #   ④ 中金所股指期权 IV（增量近 5 日；全量约 3 分钟，这里只补最近）
    run_step("股指期权 IV（近 5 日）",
             [PY, "-X", "utf8", str(BASE / "data" / "build_option_iv.py"), "--recent-days", "5"],
             timeout=900, soft=True)
    #   ⑤ ETF 期权 IV 前向快照（50/300/500/科创50 近月；新浪快照，只能前向）
    run_step("ETF 期权 IV（近月前向）",
             [PY, "-X", "utf8", str(BASE / "data" / "collect_etf_option_iv.py"), "--months", "1"],
             timeout=900, soft=True)
    #   ⑥ 前向数据就绪体检（只读；到 60 日/50 只才允许做首轮 IC）
    run_step("前向数据就绪体检",
             [PY, "-X", "utf8", str(BASE / "data" / "forward_data_readiness.py")],
             timeout=300, soft=True)
    # ★2026-09-14 补链：自动日报（report/daily_report_YYYY-MM-DD.md → /report 页 + /api/daily_report）
    #   生成器 data/daily_report_auto.py 已存在但**从未接入任何链** → 日报页长期 404。耗时 ~4s。
    run_step("自动日报", [PY, "-X", "utf8", str(BASE / "data" / "daily_report_auto.py")], timeout=600)
    run_step("新择时系统（适合买入判断）", [PY, "-X", "utf8", str(BASE / "factors" / "policy" / "timing_system.py")], timeout=300)
    # ★2026-09-15 补链：五福轮动缓存（门户摆件 + 弱市防守卡数据源）
    #   原仅 data/after_close_scan.py（17:35 任务）调用，而该任务本机从未注册 →
    #   门户「五福轮动」长期停在旧日期（实测卡在 2026-09-14）。
    #   --skip-if-fresh：18:15 独立任务已刷过则秒级跳过，多链调用零浪费。
    run_step("五福轮动缓存", [PY, "-X", "utf8", str(BASE / "scripts" / "build_wufu_cache.py"),
              "--skip-if-fresh"], timeout=900)
    # ★2026-10-06 P-F-14 补链：ETF 映射（决策页「ETF 映射」Tab 的数据源 output/etf_map.json）
    #   背景：etf/etf_map.py 此前**不在任何管道/计划任务里**（全仓 grep：只有 deck 路由 + 自身），
    #   只能人工跑 ⇒ 用户实测页面「数据日期」停在 2026-09-13，而行情其实已到 09-30（有源无管道）。
    #   输入：bars.db（上面日线增量已补齐）+ data/cache/etf/*.csv（上面五福缓存已增量刷过）。
    #   --skip-if-fresh：产物 data_asof 已覆盖 bars.db 最新交易日则秒级跳过（不连网）。
    #   耗时实测 ≈3-5 分钟（akshare 新浪 ETF 日线逐只增量）；网络不通只让本步失败，不阻断后续链路。
    run_step("ETF 映射（策略暴露 → ETF 配置）", [PY, "-X", "utf8", str(BASE / "etf" / "etf_map.py"),
              "--skip-if-fresh"], timeout=1800)
    # ★2026-10-04 补链：市场拥挤度（本地兜底；因子页拥挤度仪表 + 择时 KPI + 门户实时条数据源）
    #   原只有供应商交付件 data/factorpool/output/crowding_*.json，而供应商从未交付 ⇒
    #   仪表长期「待生成」。现由本仓自算写到 data/cache/crowding/（消费端先供应商后本地兜底）。
    #   只读 bars.db（与当日日线增量同源），--skip-if-fresh：19:45 独立任务已刷过则秒级跳过。
    #   耗时实测 ≈60s（600 个交易日 × 5300 只的换手率面板）。
    run_step("市场拥挤度（本地兜底）", [PY, "-X", "utf8", str(BASE / "scripts" / "build_crowding_cache.py"),
              "--skip-if-fresh"], timeout=900)
    # ★2026-10-04 补链：市场宽度 + 市场温度（本地兜底；门户实时条「温度/宽度」两条 + 择时面板
    #   「市场温度/市场宽度/温度构成」+ 风格状态块的数据源）。
    #   原只有供应商交付件 data/factorpool/output/market_snapshot_ext*.json 与 market_emotion_temp*.json，
    #   而供应商从未交付这两类产物 ⇒ 页面长期 '—'/'待生成'。
    #   现由本仓自算写到 data/cache/breadth/ 与 data/cache/sentiment/（消费端先供应商后本地兜底）。
    #   只读 bars.db；**温度脚本内部就刷新宽度域**（同一张面板、同一次读取）⇒ 只跑这一条即可。
    #   --skip-if-fresh：19:46 独立任务已刷过则秒级跳过。耗时实测 ≈43s（宽度 ≈20s + 温度 ≈23s）。
    run_step("市场宽度+温度（本地兜底）",
             [PY, "-X", "utf8", str(BASE / "scripts" / "build_sentiment_cache.py"), "--skip-if-fresh"],
             timeout=900)
    run_step("组合风控（集中度/行业上限）", [PY, "-X", "utf8", str(BASE / "risk" / "position_monitor.py")], timeout=300)   # ★2026-08-11 百轮#11
    # ★R335（2026-10-09）补链：模拟盘双轨（配置轨 vs 优选轨）——`strategy/sim_tracks.py`
    #   此前**唯一调度入口是 dev_auto.py 的"周一门"**（`weekday()==0`），而驱动 dev_auto 的
    #   计划任务 `LWQuant-DevDriver` 长期 Disabled ⇒ 产物自 2026-09-13 起 26 天无更新：
    #   门户状态条「数据源 11 项 · 1 项滞后」里那 1 项就是它（R333 先把阈值从周频 168h
    #   收到月频 1080h，本轮补上**真正的生产者**，治本；用户决策原话「并入 18:30 日链」）。
    #   放在「组合风控」之后：本步消费前面已产出的 Pitch/机会池产物，并对照当日持仓。
    #   月频产物 ⇒ `--skip-if-fresh` = **每个自然月只重算一次**（全历史逐期重算约 14 分钟），
    #   其余交易日秒级跳过（实测 skip 路径 1.04s）。
    #   soft=True：它是"样本跟踪"产物，失败/超时只告警，不拖垮整条数据链；
    #   真滞后仍由 `deck/system_live.py::_api_health`（阈值月频）如实标出，不粉饰。
    run_step("模拟盘双轨（月度）", [PY, "-X", "utf8", str(BASE / "strategy" / "sim_tracks.py"),
              "--skip-if-fresh"], timeout=2400, soft=True)
    run_step("远期池 T+1 填充", [PY, "-X", "utf8", str(BASE / "factors" / "opportunities" / "pitch_track.py")], timeout=1800)
    run_step("突破监控", [PY, "-X", "utf8", str(BASE / "factors" / "opportunities" / "breakout_monitor.py")], timeout=1800)
    # ★2026-09-13 补链（系统状态 8 项滞后里有两项原先没有任何生产者）：
    #   · Beneish M-Score 报告 logs/beneish_report.json —— R6 风控红旗数据源（scan 消费其等级）
    #   · 因子池报告 report/factor_pool_report.json —— lifecycle 抓取依赖外部 EPU 源，故只出报告
    run_step("Beneish 财务操纵扫描", [PY, "-X", "utf8", str(BASE / "risk" / "beneish.py"), "--scan"], timeout=600)
    # ★2026-09-13 补链：因子归因库 + 统一查询库 unified.db
    #   因子页「推荐质量」（factor_agg/factor_pitch）与数据资产页（asset_inventory）
    #   均读它；原仅 dev_auto 8.67/8.68 跑 → 不跑 dev_auto 就永远“未建成”。每日跑一次保证推荐质量随样本积累刷新。
    #   ★2026-10-09（R334）：unified 步 timeout 600→1200 —— 实测本机一次**完整建成**为 **769s**
    #   （资产扫描 budget_s=180 + 914 行清单 + 12.5k macro_series；当天还有 AuctionSignal/
    #   FactorLifecycle 等重任务在跑）。600s 会把**已经修好**的这一步照旧判成超时失败。
    # ★2026-11-26（R649）：复权因子表（C 方案）每日维护。
    #   背景：grep 显示 daily_pipeline/config/scripts 里**没有任何调度**调用它 ⇒ 一直靠手工跑，
    #   实测 2026-11-21~11-25 漏了 28 个除权除息事件（factor_max 停在 11-20，原始数据已到 11-25）。
    #   安全性：--build-from-raw 默认 INSERT OR IGNORE（不加 --force）⇒ 只增不改；实测 53s、幂等。
    #   soft=True：它要扫全历史（since=2016），万一异常不该拖垮整轮。
    run_step("复权因子维护（C 方案）", [PY, "-X", "utf8", str(BASE / "data" / "adjustment_factors.py"), "--build-from-raw"], timeout=1800, soft=True)
    # ★2026-11-26（R658）：存量 **qfq 序列**按除权事件重锚（A 方案）—— 与上一步的「因子表」是两件事：
    #   上一步只维护 adjustment_factors 表；**daily_bar(adjust='qfq') 本身**仍要靠
    #   data/reanchor_qfq_events.py 落库才与交易所口径一致。R391 建了脚本、R649 补了因子表，
    #   但**没有任何调度调用它** ⇒ 2026-11-25 一天 36 只除权（000513.SZ 等）就让
    #   validation/test_qfq_basis_consistency 从 100.00% 掉到 99.88%（32 笔错位 / 36 笔水平违背）。
    #   实测（R658 手工跑）：36 只 / 36 事件 / 102,937 行 / **1.1s**，修后守卫回到 100.00%。
    #   幂等：已重锚过的 k≈1 ⇒ 0 行改动；只改 adjust='qfq' 的 OHLC+preclose，写 qfq_reanchor.db 台账可回退。
    #   窗口 90 天：上游除权公告可能迟于除权日落库（实测 90 天窗口内 878 个事件、扫描秒级）。
    #   soft=True：让存量与事件对齐属"数据整容"，失败不该拖垮整轮；真不一致仍由上面的守卫报红。
    run_step("除权重锚（存量 qfq · A 方案）",
             [PY, "-X", "utf8", str(BASE / "data" / "reanchor_qfq_events.py"),
              "--apply", "--since-days", "90"], timeout=900, soft=True)
    run_step("因子归因库（推荐质量）", [PY, "-X", "utf8", str(BASE / "data" / "build_factor_pitch_db.py")], timeout=300)
    run_step("统一查询库 unified.db", [PY, "-X", "utf8", str(BASE / "data" / "build_unified_db.py")], timeout=1200)
    run_step("因子池报告", [PY, "-X", "utf8", str(BASE / "factors" / "pool" / "lifecycle.py"), "--report"], timeout=300)
    # ★2026-12-06 新增：**因子衰减体检（quantlab·只提示）**。
    #   为什么放在这里：紧跟「因子池报告」——生命周期脚本刚把每个因子的最新评估写进
    #   factor_pool.db / unified.factor_health_snap，这一步消费同一天的快照，做
    #   「近期 vs 自身基线」的衰减判定，产出 output/quantlab/decay_alerts_<日期>.json。
    #   为什么 soft=True：它只产出**提示**，不参与决策链、不改任何 factor status；
    #   让一个告警作业把整条日链判失败，代价远大于收益（同 C5 保底步骤的处置）。
    #   边界（业主明确要求）：**只提示，不自动下线** —— 作业内部不写 factor_pool.db。
    run_step("因子衰减体检（quantlab·只提示）",
             [PY, "-X", "utf8", str(BASE / "quantlab" / "jobs" / "decay_daily.py")],
             timeout=600, soft=True)
    # ★2026-08-11 管道落地验证（8 项：交易日/五强/共识/机会池/拥挤/Pitch分档直通/强因子/短线因子）
    try:
        run_step("管道落地验证", [PY, "-X", "utf8", str(BASE / "data" / "verify_day_pipeline.py")], timeout=300)
    except Exception as e:
        log(f"  管道验证失败: {str(e)[:80]}")
    # ★2026-10-03 新增：成分/行业维度**按日快照累积**（审计 P0：这三张表无日期列、
    #   无主键 ⇒ 当前名单被套用到全历史 = 生存偏差 + 成分前视）。
    #   放在质量门禁**之前**，让门禁看到当天的快照。
    #   为什么必须每天跑：这些表是整表覆盖的当日快照，**拖一天就永久少一天**，
    #   且没有任何上游能回补历史成分（指数估值已因此永久缺了 8.5 个月）。
    #   幂等：唯一索引 (…, asof)，同一天重跑只覆盖。
    run_step("成分/行业快照累积", [PY, "-X", "utf8", str(BASE / "data" / "build_dim_snapshots.py")], timeout=600)
    # ★2026-10-03 新增：数据质量门禁（影子模式）。
    #   为什么放在最后：它要观察的是**本次运行产出的数据**，所以必须在数据步骤之后；
    #   为什么不进 FAILED_STEPS：影子模式的退出码恒为 0（只有 --mode block 才非零），
    #   而且这里刻意**不把它的失败计入 FAILED_STEPS** —— 一个用来积累「本会拦下什么」
    #   证据的检查，不能自己变成新的故障源。
    #   看证据：logs/quality_gate/<日期>.jsonl 与 logs/quality/findings_latest.json
    try:
        run_step("数据质量门禁（shadow）",
                 [PY, "-X", "utf8", str(BASE / "data" / "quality_gate.py"), "--mode", "shadow"],
                 timeout=900)
    except Exception as e:
        log(f"  质量门禁失败: {str(e)[:80]}")
    if FAILED_STEPS:
        log(f"=== 每日数据管道完成（失败步骤 {len(FAILED_STEPS)}: {', '.join(FAILED_STEPS)}）===")
    elif PARTIAL_STEPS:
        # ★R351：部分完成**不判失败**，但绝不静默（否则"部分完成"会伪装成"全好"）
        log(f"=== 每日数据管道完成（{len(PARTIAL_STEPS)} 个步骤设计内部分完成，下轮继续: "
            f"{', '.join(PARTIAL_STEPS)}）===")
    else:
        log("=== 每日数据管道完成 ===")
    # ★R352：soft 失败 / 设计内跳过**不改判据**（status 仍 ok、退出码仍 0），但必须露出来 ——
    #   否则"这一页今天没刷新"会被读成"全好"，而业主看到的"多日、多次显示错误"正是这种含混。
    #   下一步由 `LWQuant-DailyRetry`（22:35 起每 60 分钟）读运行记录自动重跑修复。
    if SOFT_FAILED_STEPS:
        log(f"  ⚠ {len(SOFT_FAILED_STEPS)} 个 soft 步骤本轮未完成（不判整天失败；DailyRetry 会自动重跑）: "
            f"{', '.join(SOFT_FAILED_STEPS)}")
    if SKIPPED_STEPS:
        log(f"  ⊘ {len(SKIPPED_STEPS)} 个步骤本轮不适用（设计内，如收盘前拒绝落库）: {', '.join(SKIPPED_STEPS)}")
    try:
        _lock.unlink(missing_ok=True)
    except Exception:
        pass

    # ★R518（2026-11-23 实证）：收盘前运行时「日线增量」按设计跳过（tolerate_exit=2 本轮不适用），
    #   此时「管道落地验证」必然失败（bars 还没更新）⇒ 这不是故障，只是"还没到能跑的时候"。
    #   旧行为：整轮 status=failed ⇒ DailyRetry 每隔一小时重试、连试 3 次仍失败 ⇒ 每晚 3 次无谓重试，
    #   且把 DailyPipeline 的 Last Result 长期钉在 1（两处守卫因此常年红）。
    #   规则（窄）：**日线增量在 SKIPPED 里 + 「管道落地验证」是唯一失败项** ⇒ 降级为"设计内"，
    #   不判整天失败；其它任何失败项仍照常判失败（不掩盖真问题）。
    _preclose_skip = any("日线增量" in s for s in SKIPPED_STEPS)
    _verify_only = len(FAILED_STEPS) == 1 and "管道落地验证" in str(FAILED_STEPS[0])
    if _preclose_skip and _verify_only:
        log("  ⊘ 收盘前运行：日线增量按设计跳过 ⇒「管道落地验证」预期失败，"
            "不判整天失败（★R518；收盘后再跑即正常校验）")
        FAILED_STEPS.pop()

    # ★R51：收尾写运行记录（成功/失败都写，且把失败步骤落盘 —— 这正是此前缺失的那份证据）
    # ★R730：附带**步骤台账摘要**（每步状态）与本次续跑计划，页面/补跑器据此决定只跑失败步。
    _save_ledger()
    _status_map = {k: str((v or {}).get("status") or "") for k, v in _STEP_LEDGER.items()}
    _resume_view = {"mode": _RESUME["mode"], "active": bool(_RESUME["active"]),
                    "night": _RESUME["night"], "targets": list(_RESUME["targets"]),
                    "note": _RESUME["note"], "skipped": len(_STEP_SKIPPED),
                    "basis": _LEDGER_BASIS["value"] or "full"}
    _final_status = "failed" if FAILED_STEPS else ("ok" if _canonical else "partial")
    _reason = ("%d 个步骤失败" % len(FAILED_STEPS)) if FAILED_STEPS else (
        "" if _canonical else "分片运行（--only/--from/--skip）：本次只跑了计划内步骤，不代表整链")
    write_run_record(_final_status, _reason, canonical=_canonical,
                     extra={"night": _RESUME["night"], "resume": _resume_view,
                            "step_status": _status_map, "partial_run": not _canonical,
                            "resume_targets": [k for k, v in _status_map.items()
                                               if v in _HARD_BAD + _SOFT_BAD]})
    if FAILED_STEPS:
        sys.exit(1)      # 让上层链（manual_update_worker/dev_auto）能看到失败


def run_main():
    """★R57：**包住 main()** —— 连"未捕获异常"也必须留下运行记录。

    为什么：R51 给三处**正常出口**（锁跳过 / 周末跳过 / 收尾）都补了 `pipeline_run_<ts>.json`，
    但如果管道在中间**抛未捕获异常**（例如新加的步骤写错、磁盘满、编码错），
    则：① 退出码非 0（任务红）；② **没有任何运行记录** ⇒ 又回到 R51 之前「红了查不出原因」的状态。
    ⇒ 这里兜底：写 `status="crashed"` 的记录（含异常类型/消息 + traceback 尾部），再把异常抛出去
    （退出码语义不变 —— 上层 manual_update_worker / dev_auto / 数据源软件 runner 仍能看到失败）。
    """
    try:
        main()
    except SystemExit:
        raise                                   # main() 内已写过记录（如 FAILED_STEPS 分支）
    except BaseException as _e:                  # noqa: BLE001 —— 兜底就是要抓全部
        log(f"✗ 未捕获异常（管道中断）: {type(_e).__name__}: {_e}")
        _tb = (traceback.format_exc() or "").strip()
        if _tb:
            log("  " + _tb.replace(chr(10), chr(10) + "  ")[-1800:])
        # ★R730：把"中断时正在跑的那一步"记成 error —— 续跑才知道从哪接上。
        for _k, _v in list(_STEP_LEDGER.items()):
            if str((_v or {}).get("status")) == "running":
                _ledger_set(_k, str((_v or {}).get("name") or _k), "error",
                            detail=f"管道中断：{type(_e).__name__}")
        write_run_record("crashed", f"{type(_e).__name__}: {str(_e)[:120]}")
        raise


if __name__ == "__main__":
    run_main()
