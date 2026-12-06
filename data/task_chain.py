# -*- coding: utf-8 -*-
"""data/task_chain.py — 任务**链式触发**（上一任务收尾即拉起下一任务）★2026-12-01 R728

业主原话
--------
「qsh 中该任务运行时间，紧接上一任务完成时间，提升运行效率。」
（= 计划任务里这条任务不要死等 17:25，改成**上一任务一跑完就接着跑**。）

问题（实测，不是推测）
--------------------
`config/tasks.yaml` 的排期只有**墙钟**三种 kind（daily/hourly/minute），没有「上一任务完成即启动」。
相邻任务之间只能靠人工估时留空隙 ⇒ 实测 2026-12-01 夜链：

    LWQuant-AstockSync   16:20:00 起 → 16:56:33 收尾（`logs/task_scheduled_*_20261201_162000.log`）
    LWQuant-Moneyflow    17:25:00 起 → 17:52:49 收尾（rc=7，见 `logs/task_runs.jsonl`）
    ⇒ 中间**空转 28.5 分钟**（1684 s），纯粹是在等墙钟。

做法
----
给**下游任务**在 `config/tasks.yaml` 里声明一个 `chain` 块：

    chain:
      after: LWQuant-AstockSync      # 上一任务：它一收尾就拉起本任务
      window: ["15:05", "23:59"]     # 只在这个时段内接受链式触发（盘中手动跑上一任务不动本任务）
      gap_sec: 5                     # 上一任务收尾后留几秒，避开同一批 SQLite 连接的收尾写入
      skip_if_done_today: true       # 本日已成功跑过 ⇒ 墙钟兜底那次直接跳过

`data/task_run.py` 在**每条任务的收尾点**（台账 `mark_end` 之后、日志文件关闭之前）调用
`chain_after_run()`：找出 `chain.after == 本任务` 的下游，逐个过五道闸门，全过就
`schtasks /Run /TN <下游>` —— **用任务计划自己的启动器**（.cmd / task_launch 原样），
所以下游仍是独立实例、独立控制台显隐、独立台账，与「到点被触发」完全同款；
本机实测 `schtasks /Run` 非管理员可用（2026-12-01 17:54 跑 DeckGuard rc=0）。

铁律
----
1. **永不抛**：链式触发是锦上添花 —— 任何异常只回一行说明，绝不影响本任务的退出码与台账。
2. **不改登记**：不碰 `schtasks /Change`、不改触发器；下游任务**保留原墙钟当兜底**
   （上一任务没跑 / 被系统收回 / 失败时照旧）。
3. **不重复跑**：`skip_if_done_today` 让兜底那次在本日已成功时秒退 —— 否则「省 28 分钟」
   会被「同一晚再跑 28 分钟」吃掉。判据只认台账 `phase=end & rc==0`
   （`data/task_runs.py::summary()`），不看墙钟、不看文件时间戳。
4. **不成环**：加载时 DFS 环检测，成环的链路一律拒绝触发（只打一行错误），守卫单测钉死。
   另：同一任务既是 A 的下游又是 B 的下游是**合法**的（多上游），只禁止环。
5. **可关可演**：`DSQ_TASK_CHAIN_DISABLE=1` 全局关闭；`DSQ_TASK_CHAIN_DRYRUN=1` 只打印
   将执行的命令、不启动（守卫与排障用）。

环境变量（排障 / 守卫测试用；生产不设）
------------------------------------
    DSQ_TASK_CHAIN_DISABLE   1 ⇒ 全局关闭链式触发
    DSQ_TASK_CHAIN_DRYRUN    1 ⇒ 只算不跑（`launch()` 返回 action=dryrun）
    DSQ_TASKS_YAML           覆盖 `config/tasks.yaml`（`data/sched_tasks.tasks()` 已支持）
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
# ★2026-12-01 R728：直接 `python data\task_chain.py --validate` 时 sys.path[0] 是 data\ 而不是仓根，
#   `from data.sched_tasks import tasks` 会 ImportError ⇒ tasks() 兜底返回 [] ⇒ 体检对空清单报 OK
#   （假绿）。必须先钉仓根（同 data/task_run.py 的守卫 test_script_bootstrap_order 理由）。
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

# 允许**作为上一任务**触发下游的来源。manual 不在内：人在盘中手点一次上一任务，
# 不该顺手把夜链下游提前拉起来（下游的 window 是第二道保险，但来源判据更直观）。
DEFAULT_SOURCES = ("scheduled", "watcher")
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
RUN_TIMEOUT = 60


# ── 小工具 ──────────────────────────────────────────────────────────────────
def _log(msg: str) -> None:
    """诊断日志（best-effort；守卫/排障时用 `logs/task_chain.log` 说话，不写 stdout）。"""
    try:
        env = str(os.environ.get("DSQ_TASK_CHAIN_LOG") or "").strip()
        p = Path(env) if env else (BASE / "logs" / "task_chain.log")
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8", newline="") as fh:
            fh.write("[%s] %s\n" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def _env_on(name: str) -> bool:
    return str(os.environ.get(name) or "").strip() in ("1", "true", "TRUE", "on", "yes")


def disabled() -> bool:
    return _env_on("DSQ_TASK_CHAIN_DISABLE")


def _as_bool(v, default: bool = True) -> bool:
    if v is None:
        return bool(default)
    if isinstance(v, bool):
        return v
    s = str(v).strip().lower()
    if s in ("0", "false", "no", "off", ""):
        return False
    return True


def _as_int(v, default: int) -> int:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return int(default)


def tasks() -> list:
    """唯一真源的任务清单（`config/tasks.yaml`；测试可用 `DSQ_TASKS_YAML` 覆盖）。"""
    try:
        from data.sched_tasks import tasks as _tasks
        return list(_tasks() or [])
    except Exception:
        return []


def task_of(name: str):
    for t in tasks():
        if str(t.get("name")) == str(name):
            return t
    return None


def chain_cfg(name: str) -> dict:
    """该任务**自己**的 chain 声明（没有 ⇒ 空 dict）。坏值一律当没有（永不抛）。"""
    t = task_of(name)
    if not t:
        return {}
    raw = t.get("chain")
    if not isinstance(raw, dict):
        return {}
    if not _as_bool(raw.get("enabled"), True):
        return {}
    return dict(raw)


def successors(name: str) -> list:
    """所有把 `after` 指向本任务的下游任务名（去重保序）。"""
    out = []
    for t in tasks():
        raw = t.get("chain")
        if not isinstance(raw, dict):
            continue
        if not _as_bool(raw.get("enabled"), True):
            continue
        if str(raw.get("after") or "").strip() != str(name):
            continue
        n = str(t.get("name") or "").strip()
        if n and n not in out:
            out.append(n)
    return out


def graph() -> dict:
    """{上一任务: [下游...]}（只含声明了 chain 的任务）。"""
    g: dict = {}
    for t in tasks():
        raw = t.get("chain")
        if not isinstance(raw, dict) or not _as_bool(raw.get("enabled"), True):
            continue
        up = str(raw.get("after") or "").strip()
        if not up:
            continue
        g.setdefault(up, []).append(str(t.get("name") or ""))
    return g


def cycles() -> list:
    """环检测：返回 [[a, b, a], ...]（每个环报一条，节点用任务名）。**只读、永不抛**。"""
    g = graph()
    state: dict = {}
    stack: list = []
    found: list = []

    def dfs(node):
        state[node] = 1
        stack.append(node)
        for nxt in g.get(node, []):
            st = state.get(nxt, 0)
            if st == 0:
                dfs(nxt)
            elif st == 1 and nxt in stack:                 # 回边 ⇒ 环
                i = stack.index(nxt)
                cyc = stack[i:] + [nxt]
                if cyc not in found:
                    found.append(cyc)
        stack.pop()
        state[node] = 2

    try:
        for node in list(g.keys()):
            if state.get(node, 0) == 0:
                dfs(node)
    except RecursionError:
        pass
    return found


def in_cycle(name: str) -> bool:
    n = str(name)
    return any(n in c for c in cycles())


# ── 时段闸门 ────────────────────────────────────────────────────────────────
def _hhmm(text):
    """"HH:MM" → 当日分钟数；解析失败 ⇒ None（调用方按"未配置"处理）。"""
    s = str(text or "").strip()
    if not s:
        return None
    try:
        h, m = s.split(":")[:2]
        h, m = int(h), int(m)
    except (TypeError, ValueError):
        return None
    if not (0 <= h <= 24 and 0 <= m < 60):
        return None
    return h * 60 + m


def window_ok(cfg: dict, now: datetime = None) -> tuple:
    """`chain.window = ["15:05", "23:59"]` ⇒ (是否在窗内, 原因)。

    未配置/坏值 ⇒ **放行**（缺省不拦；坏配置由守卫报红，运行时不阻断数据链）。
    end < start ⇒ 视为**跨零点**窗口（例 ["22:30","02:00"]）。
    """
    now = now or datetime.now()
    win = (cfg or {}).get("window")
    if not win:
        return True, "未配置时段（放行）"
    try:
        a, b = list(win)[:2]
    except (TypeError, ValueError):
        return True, "时段配置不可解析（放行）"
    sa, sb = _hhmm(a), _hhmm(b)
    if sa is None or sb is None:
        return True, "时段配置不可解析（放行）"
    cur = now.hour * 60 + now.minute
    if sa <= sb:
        ok = sa <= cur <= sb
    else:                                                   # 跨零点
        ok = cur >= sa or cur <= sb
    return ok, "时段 %s–%s · 现在 %s" % (a, b, now.strftime("%H:%M"))


# ── 「本日已成功」闸门 ──────────────────────────────────────────────────────
def done_today(name: str, now: datetime = None) -> bool:
    """本日台账里是否有该任务的 `phase=end & rc==0`（唯一判据 = data/task_runs.summary）。"""
    try:
        from data import task_runs as tr
        s = (tr.summary(now) or {}).get(str(name)) or {}
        return int(s.get("done") or 0) > 0
    except Exception:
        return False


def last_success_text(name: str, now: datetime = None) -> str:
    """「本日已成功那次」的时间与用时（给跳过说明用；拿不到就空串）。"""
    try:
        from data import task_runs as tr
        for ev in reversed(tr.today_records(now) or []):
            if str(ev.get("name")) != str(name):
                continue
            if str(ev.get("phase")) != tr.PHASE_END:
                continue
            try:
                if int(ev.get("rc")) != 0:
                    continue
            except (TypeError, ValueError):
                continue
            dur = ev.get("dur_s")
            ts = str(ev.get("ts") or "")[11:19]
            return "%s 起（%s）" % (ts, ("用时 %.0fs" % float(dur)) if dur is not None else "用时未知")
        return ""
    except Exception:
        return ""


def is_running(name: str) -> bool:
    try:
        from data import task_runs as tr
        return bool(tr.is_running(str(name)))
    except Exception:
        return False


# ── 启动 ────────────────────────────────────────────────────────────────────
def launch_cmd(name: str) -> list:
    """**唯一**的启动方式：交给任务计划自己拉起（与到点触发同一条路径）。"""
    return ["schtasks", "/Run", "/TN", str(name)]


def launch(name: str, dry_run: bool = None) -> dict:
    """`schtasks /Run /TN <name>`。返回 {ok, action, cmd, detail}；**永不抛**。"""
    cmd = launch_cmd(name)
    if dry_run is None:
        dry_run = _env_on("DSQ_TASK_CHAIN_DRYRUN")
    if dry_run:
        return {"ok": True, "action": "dryrun", "cmd": cmd, "detail": "只演不跑"}
    if disabled():
        return {"ok": True, "action": "disabled", "cmd": cmd, "detail": "DSQ_TASK_CHAIN_DISABLE=1"}
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=RUN_TIMEOUT,
                           creationflags=CREATE_NO_WINDOW)
        out = (getattr(r, "stdout", b"") or b"")
        try:
            txt = out.decode("gbk", "replace").strip()
        except Exception:
            txt = ""
        err = (getattr(r, "stderr", b"") or b"")
        try:
            err = err.decode("gbk", "replace").strip()
        except Exception:
            err = ""
        detail = (txt or err or "").replace("\r", " ").replace("\n", " ")[:200]
        return {"ok": r.returncode == 0, "action": "run", "cmd": cmd,
                "rc": int(r.returncode), "detail": detail}
    except Exception as e:                                   # noqa: BLE001 —— 永不抛
        return {"ok": False, "action": "run", "cmd": cmd,
                "rc": None, "detail": "%s: %s" % (type(e).__name__, e)}


# ── 开跑前：本日已链式成功 ⇒ 兜底那次秒退 ──────────────────────────────────
def _sources(cfg: dict) -> list:
    """`chain.sources` → 小写列表；缺省/坏值 ⇒ DEFAULT_SOURCES（绝不因配置错误锁死数据链）。"""
    raw = (cfg or {}).get("sources")
    if not raw:
        return list(DEFAULT_SOURCES)
    if isinstance(raw, str):
        raw = [raw]
    try:
        return [str(x).strip().lower() for x in raw] or list(DEFAULT_SOURCES)
    except TypeError:
        return list(DEFAULT_SOURCES)


def should_skip(name: str, source: str, now: datetime = None) -> tuple:
    """(是否跳过, 原因)。

    只对**声明了 chain 的任务**生效，且只对 scheduled/watcher 两种来源生效：
    人手动点「运行」时永远真跑（排障/补数不能被"本日已成功"挡住）。
    """
    cfg = chain_cfg(name)
    if not cfg:
        return False, ""
    if not _as_bool(cfg.get("skip_if_done_today"), True):
        return False, ""
    src = str(source or "").strip().lower() or "scheduled"
    if src not in _sources(cfg):
        return False, ""
    if disabled():
        return False, ""
    if done_today(name, now):
        after = str(cfg.get("after") or "上一任务")
        return True, ("本日已成功跑过（%s；%s 完成即链式触发的那次）⇒ 墙钟兜底不再重复跑"
                      % (last_success_text(name, now) or "见台账", after))
    return False, ""


# ── 收尾点：把下游拉起来 ────────────────────────────────────────────────────
def chain_after_run(name: str, rc, source: str, now: datetime = None) -> list:
    """本任务收尾后调用；返回要打到控制台/日志的行（**永不抛**）。

    五道闸门（顺序固定，便于读日志）：
      ① 全局开关  ② 环        ③ 时段        ④ 来源        ⑤ 本日已成功 / 已在跑
    """
    lines: list = []
    if disabled():
        return lines
    try:
        succ = successors(name)
    except Exception as e:                                   # noqa: BLE001
        return ["[task_run] 链式触发：读取下游失败（已忽略）%s: %s" % (type(e).__name__, e)]
    if not succ:
        return lines
    now = now or datetime.now()
    if in_cycle(name):
        msg = ("[task_run] 链式触发：%s 处在 chain 环里（%s）⇒ 拒绝触发，请修 config/tasks.yaml"
               % (name, " → ".join(cycles()[0]) if cycles() else "cycle"))
        _log(msg)
        return [msg]
    for s in succ:
        cfg = chain_cfg(s)
        ok, why = window_ok(cfg, now)
        if not ok:
            msg = "[task_run] 链式触发：%s 跳过 —— 不在时段内（%s）" % (s, why)
            _log(msg)
            lines.append(msg)
            continue
        src = str(source or "").strip().lower() or "scheduled"
        allow = _sources(cfg)
        if src not in allow:
            msg = "[task_run] 链式触发：%s 跳过 —— 来源 %s 不在 %s（人为触发不扩散）" % (s, src, allow)
            _log(msg)
            lines.append(msg)
            continue
        if _as_bool(cfg.get("skip_if_done_today"), True) and done_today(s, now):
            msg = "[task_run] 链式触发：%s 跳过 —— 本日已成功跑过（%s）" % (
                s, last_success_text(s, now) or "见台账")
            _log(msg)
            lines.append(msg)
            continue
        if is_running(s):
            msg = "[task_run] 链式触发：%s 跳过 —— 已有实例在运行" % s
            _log(msg)
            lines.append(msg)
            continue
        gap = max(0, _as_int(cfg.get("gap_sec"), 0))
        if gap:
            time.sleep(gap)
        r = launch(s)
        if r.get("ok"):
            if r.get("action") == "dryrun":
                msg = "[task_run] 链式触发（演练）：%s ← %s 完成（%s）⇒ %s" % (
                    s, name, _fmt_rc(rc), " ".join(r.get("cmd") or []))
            elif r.get("action") == "disabled":
                msg = "[task_run] 链式触发（已关闭）：%s 未启动（DSQ_TASK_CHAIN_DISABLE=1）" % s
            else:
                msg = "[task_run] 链式触发：%s ← %s 完成（%s）⇒ 已交给任务计划启动（%s）" % (
                    s, name, _fmt_rc(rc), r.get("detail") or "schtasks rc=0")
        else:
            msg = ("[task_run] 链式触发失败：%s ← %s（schtasks rc=%s %s）⇒ 原墙钟兜底仍生效"
                   % (s, name, r.get("rc"), r.get("detail") or ""))
        _log(msg)
        lines.append(msg)
    return lines


def _fmt_rc(rc) -> str:
    try:
        return "rc=%d" % int(rc)
    except (TypeError, ValueError):
        return "rc=?"


# ── 配置体检（守卫与排障共用；**只读**）────────────────────────────────────
KNOWN_KEYS = {"after", "window", "gap_sec", "skip_if_done_today", "sources", "enabled"}


def validate(tasks_list: list = None) -> dict:
    """检查 chain 声明：引用存在、非自指、无环、键合法、时段可解析。

    返回 {"ok": bool, "errors": [...], "warnings": [...], "edges": [...]}；**永不抛**。
    """
    errs, warns, edges = [], [], []
    ts = list(tasks_list if tasks_list is not None else tasks())
    names = {str(t.get("name") or "") for t in ts}
    for t in ts:
        n = str(t.get("name") or "")
        raw = t.get("chain")
        if raw is None:
            continue
        if not isinstance(raw, dict):
            errs.append("%s: chain 必须是字典，实际 %r" % (n, raw))
            continue
        for k in raw:
            if str(k) not in KNOWN_KEYS:
                warns.append("%s: chain 未知键 %r（会被忽略）" % (n, k))
        up = str(raw.get("after") or "").strip()
        if not up:
            errs.append("%s: chain.after 为空" % n)
            continue
        if up == n:
            errs.append("%s: chain.after 指向自己" % n)
        elif up not in names:
            errs.append("%s: chain.after=%r 不在任务清单里" % (n, up))
        try:
            gap = int(raw.get("gap_sec") or 0)
            if gap < 0 or gap > 600:
                warns.append("%s: chain.gap_sec=%s 超出 0..600" % (n, gap))
        except (TypeError, ValueError):
            errs.append("%s: chain.gap_sec 不是整数" % n)
        win = raw.get("window")
        if win not in (None, [], ""):
            try:
                a, b = list(win)[:2]
            except (TypeError, ValueError):
                errs.append("%s: chain.window 必须是两个 HH:MM" % n)
            else:
                if _hhmm(a) is None or _hhmm(b) is None:
                    errs.append("%s: chain.window=%r 不可解析" % (n, win))
        if isinstance(raw.get("sources"), (list, tuple)):
            bad = [s for s in raw["sources"] if str(s).lower() not in ("scheduled", "watcher", "manual")]
            if bad:
                errs.append("%s: chain.sources 含未知来源 %r" % (n, bad))
        edges.append([up, n])
    cyc = cycles() if tasks_list is None else _cycles_of(ts)
    for c in cyc:
        errs.append("chain 成环：%s" % " → ".join(c))
    return {"ok": not errs, "errors": errs, "warnings": warns, "edges": edges}


def _cycles_of(ts: list) -> list:
    """validate(tasks_list=...) 用的环检测（不读磁盘）。"""
    g: dict = {}
    for t in ts:
        raw = t.get("chain")
        if isinstance(raw, dict) and _as_bool(raw.get("enabled"), True):
            up = str(raw.get("after") or "").strip()
            if up:
                g.setdefault(up, []).append(str(t.get("name") or ""))
    out, state, stack = [], {}, []

    def dfs(node):
        state[node] = 1
        stack.append(node)
        for nxt in g.get(node, []):
            st = state.get(nxt, 0)
            if st == 0:
                dfs(nxt)
            elif st == 1 and nxt in stack:
                cyc = stack[stack.index(nxt):] + [nxt]
                if cyc not in out:
                    out.append(cyc)
        stack.pop()
        state[node] = 2

    for node in list(g.keys()):
        if state.get(node, 0) == 0:
            dfs(node)
    return out


if __name__ == "__main__":                                   # 排障入口：只体检，不触发
    import json
    import sys
    if "--validate" in sys.argv:
        print(json.dumps(validate(), ensure_ascii=False, indent=1))
        sys.exit(0 if validate()["ok"] else 1)
    print(json.dumps({"successors": {n: successors(n) for n in [t.get("name") for t in tasks()]},
                      "cycles": cycles()}, ensure_ascii=False, indent=1))
