# -*- coding: utf-8 -*-
r"""data/task_verdict.py — ★R660：任务「最近一次 / 健康」的**唯一合并判据**（台账 ∪ 调度层）

为什么需要这一层（R659-P12 实测，2026-11-26）
--------------------------------------------
同一个任务，两个来源给出**相反**的结论：
  · 任务页「最近一次」读 **台账** `logs/task_runs.jsonl`（`data.task_runs.last_ends`）——
    实测 `LWQuant-AstockValuation` 21:00:25 `rc=0 手动` ⇒ 页面「成功（rc=0）· 手动」；
  · `test_task_health` / `test_task_last_result` 读 **schtasks 的 Last Result** ——
    同一时刻仍是 `-2147020576`（19:14:47 的一次**重复触发被拒**）⇒ 守卫报「真错误」。
  ⇒ 用户看到绿的，守卫报红的；两边都不是假数据，只是**问的不是同一个问题**。
  再叠加 R658-P14（重装把 `Last Result` 全重置为 267011）⇒ schtasks 单独作证据并不可靠。

判据（一句话）
--------------
**台账管「任务跑没跑成」，schtasks 管「调度层有没有把这次启动交出去」。**
两者不互相覆盖，也都不单独判"任务坏了"：
  · 台账有新鲜记录  ⇒ 以台账为准（它是 `task_run.py` 的统一出口，scheduled/manual/watcher/retry 都记）；
  · 台账没有记录    ⇒ 才回落到 schtasks，并区分「被拒 / 从未启动 / 正在运行 / 真错误」。

状态表（`merge()` 输出的 `state`）
----------------------------------
  healthy     台账最近一次 rc==0（新鲜）
  partial     台账最近一次 rc==6（设计内部分完成，出声）
  interrupted 台账最近一次 ∈ `task_runs.interrupt_codes()`（外部中断：睡眠/关机/被终止）
  failed      台账最近一次非 0（且非上面两类）；或**无台账**时 schtasks 是真错误码
  refused     无台账 + schtasks 0x800710E0（这次启动请求被拒 —— R658 受控实验定性）
  never       无台账 + schtasks 267011（调度层从未启动过它）
  running     无台账 + schtasks 0x41301
  unknown     取不到任何证据

`merge()` 是**纯函数**（守卫拿它做反证）；`verdicts()` 只负责取数。
"""
from __future__ import annotations

import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

RC_OK = 0
RC_PARTIAL = 6            # 设计内"到达本轮时限、部分完成、下轮继续"（R351）
RC_RUNNING = 267009       # 0x41301
RC_NEVER = 267011         # 0x41303
RC_REFUSED = -2147020576  # 0x800710E0

FRESH_H_DEFAULT = 24.0
STATE_ORDER = ("failed", "refused", "partial", "interrupted", "never", "unknown", "running", "healthy")


def _to_int(v):
    if isinstance(v, int):
        return v
    s = str(v or "").strip()
    if not s:
        return None
    try:
        if s.lower().startswith("0x"):
            n = int(s, 16)
            return n - 0x100000000 if n >= 0x80000000 else n
        return int(s)
    except ValueError:
        return None


def _age_h(ts: str, now: datetime = None):
    """台账 `ts`（"YYYY-MM-DD HH:MM:SS"）→ 小时数；解析失败返回 None。"""
    s = str(ts or "").strip()
    if len(s) < 10:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return ((now or datetime.now()) - datetime.strptime(s[: len(fmt) + 2].strip(), fmt)
                    ).total_seconds() / 3600.0
        except Exception:                                           # noqa: BLE001
            continue
    try:
        return ((now or datetime.now()) - datetime.strptime(s[:10], "%Y-%m-%d")).total_seconds() / 3600.0
    except Exception:                                               # noqa: BLE001
        return None


def merge(names, sched, ledger, now=None, fresh_h=FRESH_H_DEFAULT, interrupts=(), running=(),
          history_reset_ts=""):
    """纯函数：{任务名} × {schtasks 记录} × {台账最近一次} × {正在运行} ⇒ {名: 判定}。

    ★R690：`history_reset_ts` = 最近一次**计划任务被重建**的时刻（`report/task_history_reset_*.json`
    或本函数由调用方从任务定义文件 mtime 推断）。**为什么需要它**：`install_tasks.py --install`
    是「先 /Delete 再 /Create」⇒ 每次重装都会把**全表** `Last Result` 重置为 **267011（从未运行）**。
    实测 2026-11-26：任务定义文件 mtime 全部落在 **21:57:36~21:58:14**，而 DailyPipeline 20:05 那轮
    明明跑过（运行记录 status=ok）⇒ 「267011 = 从没跑过/被拒」是**错的解读**。
    这里把它写进 `why`，避免下一个人再走一遍同样的弯路。
    """
    out = {}
    running = set(running or ())
    _reset_note = ("（计划任务于 %s 重建 ⇒ schtasks 历史已被重置，判据以台账为准）" % history_reset_ts
                   if history_reset_ts else "")
    for n in names:
        s = (sched or {}).get(n) or {}
        l = (ledger or {}).get(n) or {}
        s_rc = _to_int(s.get("result"))
        l_rc = _to_int(l.get("rc"))
        l_ts = str(l.get("ts") or "")
        age = _age_h(l_ts, now) if l_ts else None
        v = {"name": n, "state": "unknown", "why": "",
             "sched_rc": s_rc, "sched_last": str(s.get("last_time") or ""),
             "ledger_ts": l_ts, "ledger_rc": l_rc,
             "ledger_source": str(l.get("source") or ""),
             "history_reset": bool(history_reset_ts)}
        if age is not None and age <= float(fresh_h):
            if l_rc == RC_OK:
                v.update(state="healthy",
                         why="台账 %s rc=0（%s）" % (l_ts, v["ledger_source"] or "?"))
            elif l_rc == RC_PARTIAL:
                v.update(state="partial", why="台账 %s rc=6（设计内部分完成，下轮继续）" % l_ts)
            elif l_rc in (interrupts or ()):
                v.update(state="interrupted", why="台账 %s rc=%s（外部中断）" % (l_ts, l_rc))
            else:
                v.update(state="failed", why="台账 %s rc=%s" % (l_ts, l_rc))
        elif n in running:
            # ★正在跑的任务**还没有 end 记录** ⇒ "never" 会是错判（实测 2026-11-26 22:2x 的 DailyPipeline）
            v.update(state="running", why="正在运行（单飞锁 + pid 存活；尚无 end 记录）")
        else:
            if s_rc == RC_REFUSED:
                v.update(state="refused", why="调度层拒绝启动（0x800710E0）；无台账记录")
            elif s_rc == RC_RUNNING:
                v.update(state="running", why="调度层：正在运行")
            elif s_rc == RC_NEVER:
                v.update(state="never", why="调度层从未启动过它（267011）；无台账记录" + _reset_note)
            elif s_rc is None:
                v.update(state="unknown", why="取不到 schtasks 结果；无台账记录" + _reset_note)
            elif s_rc == RC_OK:
                v.update(state="healthy", why="调度层 Last Result=0（无台账记录）")
            else:
                v.update(state="failed", why="调度层 Last Result=%s（无台账记录）" % s_rc)
        out[n] = v
    return out


def _history_reset_ts():
    """最近一次「计划任务被重建」的证据（★R690）。无证据 ⇒ 空串。

    两个来源（任一命中即算）：
      ① `report/task_history_reset_<ts>.json` —— `scripts/install_tasks.py` 重装前的标记（R659 起）；
      ② 任务定义文件 `C:\\Windows\\System32\\Tasks\\LWQuant-DevDriver` 的 mtime ——
         ★这是**独立于本仓**的第三方证据：重装必然重写该文件，即使标记文件缺失也能查到。
         实测 2026-11-26 全部任务定义 mtime = **21:57:36~21:58:14**（早于标记功能上线）。
    """
    import glob as _g
    import os as _os
    best = ""
    try:
        for f in _g.glob(str(Path(__file__).resolve().parent.parent / "report" /
                             "task_history_reset_*.json")):
            m = _os.path.getmtime(f)
            t = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(m))
            if t > best:
                best = t
    except Exception:                                               # noqa: BLE001
        pass
    try:
        if _os.name == "nt":
            cand = _os.path.join(_os.environ.get("SystemRoot", r"C:\Windows"),
                                 "System32", "Tasks", "LWQuant-DevDriver")
            if _os.path.exists(cand):
                t = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(_os.path.getmtime(cand)))
                if t > best:
                    best = t
    except Exception:                                               # noqa: BLE001
        pass
    return best


def verdicts(names=None, fresh_h=FRESH_H_DEFAULT):
    """取数并判定。schtasks/台账/单飞锁任一不可用时**仍返回其余部分**（不抛）。"""
    from data import sched_tasks as _st
    from data import task_runs as _tr
    names = list(names or _st.task_names())
    sched, ledger, interrupts, running = {}, {}, (), set()
    try:
        sched = (_st.probe_all().get("tasks") or {})
    except Exception:                                               # noqa: BLE001
        sched = {}
    try:
        ledger = _tr.last_ends()
    except Exception:                                               # noqa: BLE001
        ledger = {}
    try:
        interrupts = tuple(_tr.interrupt_codes() or ())
    except Exception:                                               # noqa: BLE001
        interrupts = ()
    try:
        running = {n for n in names if _tr.is_running(n)}
    except Exception:                                               # noqa: BLE001
        running = set()
    return merge(names, sched, ledger, fresh_h=fresh_h, interrupts=interrupts, running=running,
                 history_reset_ts=_history_reset_ts())


def summarise(verdict_map):
    """{名: 判定} ⇒ {状态: 计数}（便于页面/守卫一行说清）。"""
    out = {}
    for v in (verdict_map or {}).values():
        out[v.get("state") or "unknown"] = out.get(v.get("state") or "unknown", 0) + 1
    return out


if __name__ == "__main__":
    import json
    vm = verdicts()
    print(json.dumps({"counts": summarise(vm),
                      "detail": {k: {"state": v["state"], "why": v["why"]} for k, v in vm.items()}},
                     ensure_ascii=False, indent=1))
