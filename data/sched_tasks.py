# -*- coding: utf-8 -*-
"""data/sched_tasks.py \u2014\u2014 \u65e5\u5e38\u4efb\u52a1\u6e05\u5355\uff08\u552f\u4e00\u771f\u6e90\u8bfb\u53d6\u5668 \u26052026-09-13\uff09

\u4e3a\u4f55\u9700\u8981\uff1a
  \u539f\u672c\u4efb\u52a1\u540d\u5728\u4e09\u5904\u5404\u5199\u4e00\u5957\uff0c\u4e14**\u524d\u7f00\u4e0d\u4e00\u81f4**\uff1a
    \u00b7 deck/system_live.py   \u7528 LWQuant-DevDriver / -AfterCloseScan / -FactorDaily / -DailyPipeline / -DeckGuard
    \u00b7 data/health_scan.py    \u7528 LWQuant-* \uff08\u540c\u4e0a\uff09+ LWQuant-TushareInc
    \u00b7 data/health_check.py   \u7528 DSHQuant-DevDriver / -DailyPipeline / -FactorDaily / -FactorArchive /
                              -DeckGuard / -BreakoutMon
  \u2192 \u540c\u4e00\u53f0\u673a\u5668\u4e0a\u4e24\u5957\u524d\u7f00\u4e0d\u53ef\u80fd\u540c\u65f6\u5b58\u5728\uff0c\u5fc5\u6709\u4e00\u5904\u8bef\u62a5\u201c\u8ba1\u5212\u4efb\u52a1\u7f3a\u5931\u201d\uff1b
    install_tasks \u4e5f\u65e0\u6cd5\u77e5\u9053\u8be5\u7528\u54ea\u4e2a\u540d\u5b57\u3002
  \u73b0\u5728\u7edf\u4e00\uff1aconfig/tasks.yaml\uff08\u6216 .example\uff09\u2192 \u672c\u6a21\u5757 \u2192 \u5065\u5eb7\u68c0\u67e5/\u95e8\u6237/\u6ce8\u518c\u5668\u5168\u90e8\u540c\u6e90\u3002

\u7528\u6cd5\uff1a
    from data.sched_tasks import tasks, task_names
    for t in tasks(): print(t["name"], t["script"], t["args"], t["schedule"])
"""
import os
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent

# \u7f3a\u7701\u4efb\u52a1\uff08\u4e0e config/tasks.yaml.example \u540c\u6b65\uff1byaml \u7f3a\u5931/\u635f\u574f\u65f6\u4f7f\u7528\uff09
DEFAULT_TASKS = [
    {"name": "LWQuant-DeckGuard", "desc": "\u6bcf 30min \u5b88\u62a4\uff08\u4fdd\u8bc1 Deck :8787 \u5728\u7ebf\uff09",
     "script": "deck/ensure_deck.py", "args": [],
     "schedule": {"kind": "minute", "every_minutes": 30, "start": "00:00", "duration": "24:00"}},
    {"name": "LWQuant-BreakoutMon", "desc": "\u4ea4\u6613\u65f6\u6bb5\u6bcf 30min \u7a81\u7834\u76d1\u63a7",
     "script": "factors/opportunities/breakout_monitor.py", "args": [],
     "schedule": {"kind": "minute", "every_minutes": 30, "start": "09:30", "duration": "06:00"}},
    {"name": "LWQuant-TushareInc", "desc": "19:05 Tushare \u65e5\u7ebf\u589e\u91cf",
     "script": "data/incremental_daily_tushare.py", "args": [],
     "schedule": {"kind": "daily", "time": "19:05"}},
    {"name": "LWQuant-AfterCloseScan", "desc": "19:10 \u76d8\u540e\u673a\u4f1a\u626b\u63cf",
     "script": "data/after_close_scan.py", "args": [],
     "schedule": {"kind": "daily", "time": "19:10"}},
    {"name": "LWQuant-MinuteBackfill",
     "desc": "19:55 \u5206\u949f\u6570\u636e\u72ec\u7acb\u6e90\u56de\u586b\uff08\u4f9b\u5e94\u5546\u5f53\u65e5\u672a\u4ea4\u4ed8\u65f6\u7528 a-stock-data \u6e90\u8865\u9f50 \u2192 \u51b3\u7b56\u94fe\u300c\u5206\u949f\u6570\u636e/\u7ade\u4ef7\u4fe1\u53f7\u300d\u5f53\u65e5\u95ed\u73af\uff09",
     "script": "data/minute_backfill_astock.py", "args": ["--workers", "14"],
     "schedule": {"kind": "daily", "time": "19:55"}},
    {"name": "LWQuant-WufuCache",
     "desc": "19:50 \u4e94\u798f\u8f6e\u52a8\u7f13\u5b58\uff089 \u53ea\u5168\u7403 ETF + 4 \u6307\u6570\u65e5\u7ebf\uff1b\u901a\u8fbe\u4fe1\u2192\u817e\u8baf\u2192\u65b0\u6d6a\u9010\u7ea7\u964d\u7ea7\uff0c\u5df2\u6700\u65b0\u5219\u8df3\u8fc7\uff09",
     "script": "scripts/build_wufu_cache.py", "args": ["--skip-if-fresh"],
     "schedule": {"kind": "daily", "time": "19:50"}},
    {"name": "LWQuant-AstockSync",
     "desc": "16:20 A股新数据源增量同步（a-stock-data/mootdx/baostock：涨停四池 + 个股主力资金流 + 十大流通股东 + 机构调研；估值拆到 18:30 的 LWQuant-AstockValuation）",
     "script": "data/sync_astock_data.py",
     "args": ["--universe", "800", "--pool-days", "2",
              "--steps", "pools,moneyflow,holders,survey", "--parallel-io"],
     "schedule": {"kind": "daily", "time": "16:20"}},
    {"name": "LWQuant-AstockValuation",
     "desc": "18:30 A股估值/未复权价（baostock；从 AstockSync 拆出，避开 17:30 下班时段）",
     "script": "data/sync_astock_data.py",
     "args": ["--universe", "800", "--valuation-days", "15", "--steps", "valuation"],
     "schedule": {"kind": "daily", "time": "18:30"}},
    # ★2026-09-17 新增 3 个数据补全任务（与 config/tasks.yaml 同步，见该文件注释）
    {"name": "LWQuant-Moneyflow", "desc": "紧接 LWQuant-AstockSync 完成即启动（新浪 MoneyFlow 主源；17:25 仅兜底）",
     "script": "data/migration/p11_moneyflow.py", "args": [],
     # ★2026-12-01 R728：链式触发（上一任务收尾即拉起本任务；17:25 只当兜底）——与真配置同口径
     "chain": {"after": "LWQuant-AstockSync", "window": ["15:05", "23:59"],
               "gap_sec": 5, "skip_if_done_today": True},
     "schedule": {"kind": "daily", "time": "17:25"}},
    {"name": "LWQuant-StockBasic", "desc": "08:00 \u6807\u7684\u6e05\u5355\u5237\u65b0\uff08baostock \u5168\u91cf\uff1a\u8865\u9000\u5e02\u80a1\u4e0e\u9000\u5e02\u65e5\uff0c\u6d88\u9664\u751f\u5b58\u504f\u5dee\uff1b\u5e42\u7b49\uff09",
     "script": "data/migration/p10_stock_basic_sw.py", "args": ["--step", "basic"],
     "schedule": {"kind": "daily", "time": "08:00"}},
    {"name": "LWQuant-SwIndustry", "desc": "08:10 \u7533\u4e07\u884c\u4e1a\u53d8\u8fc1\u53f2\u5237\u65b0\uff08\u6d88\u9664 ind_* \u56e0\u5b50\u7684\u884c\u4e1a\u524d\u89c6\u504f\u5dee\uff1b\u5e42\u7b49\uff09",
     "script": "data/migration/p10_stock_basic_sw.py", "args": ["--step", "sw"],
     "schedule": {"kind": "daily", "time": "08:10"}},
    {"name": "LWQuant-FactorArchive", "desc": "19:15 \u56e0\u5b50\u6863\u6848\u94fe",
     "script": "data/factor_archive_chain.py", "args": ["--skip-gen"],
     "schedule": {"kind": "daily", "time": "19:15"}},
    {"name": "LWQuant-DailyPipeline", "desc": "20:05 \u6bcf\u65e5\u5168\u94fe",
     "script": "data/daily_pipeline.py", "args": [],
     "schedule": {"kind": "daily", "time": "20:05"}},
    {"name": "LWQuant-FactorDaily", "desc": "20:50 \u56e0\u5b50\u6c60\u62a5\u544a",
     "script": "factors/pool/lifecycle.py", "args": ["--report"],
     "schedule": {"kind": "daily", "time": "20:50"}},
    {"name": "LWQuant-FactorPoolPublish", "desc": "21:50 因子池交付刷新（manifest/health/daily_scores）\u2014\u2014\u5fc5\u987b\u5728 FactorLifecycle \u4e4b\u540e",
     "script": "data/publish_factorpool.py", "args": ["--n-codes", "500"],
     "schedule": {"kind": "daily", "time": "21:50"}},
    # ★2026-10-04 增：市场拥挤度本地兜底（与 config/tasks.yaml 同步；修因子页拥挤度仪表「待生成」）
    {"name": "LWQuant-CrowdingCache", "desc": "21:20 市场拥挤度本地兜底（data/cache/crowding/；只读 bars.db，幂等）",
     "script": "scripts/build_crowding_cache.py", "args": ["--skip-if-fresh"],
     "schedule": {"kind": "daily", "time": "21:20"}},
    # ★2026-10-04 增：市场宽度 + 市场温度本地兜底（与 config/tasks.yaml 同步；
    #   修门户实时条/择时面板「宽度/温度 未显示值」）。温度脚本顺带刷新宽度域（同一张面板）。
    {"name": "LWQuant-BreadthSentimentCache",
     "desc": "21:21 市场宽度+温度本地兜底（data/cache/breadth/ + sentiment/；只读 bars.db，幂等）",
     "script": "scripts/build_sentiment_cache.py", "args": ["--skip-if-fresh"],
     "schedule": {"kind": "daily", "time": "21:21"}},
    {"name": "LWQuant-FactorLifecycle", "desc": "21:05 因子生命周期（滚动 ICIR 多窗口时序：icir60/icir120/ic60_short\uff09",
     "script": "data/build_factor_lifecycle.py", "args": ["--n-codes", "800"],
     "schedule": {"kind": "daily", "time": "21:05"}},
    {"name": "LWQuant-FactorCorr", "desc": "21:55 因子相关性矩阵（因子页「相关性」Tab 自动出热力图）",
     "script": "data/build_factor_corr.py", "args": [],
     "schedule": {"kind": "daily", "time": "21:55"}},
    {"name": "LWQuant-DevDriver", "desc": "每 4h 巡检（dev_auto --sched；班次 03/07/11/15/19/23）",
     "script": "dev_auto.py", "args": ["--sched"],
     "schedule": {"kind": "hourly", "every_hours": 4, "start": "03:00"}},
]

_CACHE = {"data": None}


def tasks() -> list:
    """\u4efb\u52a1\u6e05\u5355\uff08`DSQ_TASKS_YAML` \u8986\u76d6 \uff1e config/tasks.yaml \uff1e .example \uff1e \u5185\u7f6e\u7f3a\u7701\uff09

    \u26052026-12-01 R728\uff1a\u52a0 `DSQ_TASKS_YAML` \u8986\u76d6\uff08\u5b88\u536b/\u6392\u969c\u7528\u4e34\u65f6\u6e05\u5355\uff0c\u4e0d\u78b0\u751f\u4ea7\u914d\u7f6e\uff09\u3002
    """
    if _CACHE["data"] is not None:
        return _CACHE["data"]
    out = None
    cands = []
    env = str(os.environ.get("DSQ_TASKS_YAML") or "").strip()
    if env:
        p = Path(env)
        cands.append(p if p.is_absolute() else (BASE / p))
    cands += [BASE / "config" / "tasks.yaml", BASE / "config" / "tasks.yaml.example"]
    for p in cands:
        if not p.exists():
            continue
        try:
            import yaml
            d = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            t = d.get("tasks")
            if isinstance(t, list) and t:
                out = [x for x in t if isinstance(x, dict) and x.get("name") and x.get("script")]
                break
        except Exception:
            continue
    if not out:
        out = DEFAULT_TASKS
    _CACHE["data"] = out
    return out


def task_names() -> list:
    return [t["name"] for t in tasks()]


def script_path(t: dict) -> Path:
    """\u4efb\u52a1\u811a\u672c\u7edd\u5bf9\u8def\u5f84\uff08\u8def\u5f84\u951a\u4ed3\u5e93\u6839\uff0c\u4e0d\u53d7 cwd \u5f71\u54cd\uff09"""
    return BASE / str(t["script"]).replace("/", "\\")


# ── ·★2026-10-07 R3：计划任务「状态解析」唯一真源 ────────────────────────────
#   为什么放这里：本模块已经是**任务名**的唯一真源（`deck/system_live.py` 与
#   `data/health_scan.py` 都从它取清单）。但**状态解析**一度在两处各写一份：
#     · `health_scan.py` 用 `find(名字)+400 字窗口` ⇒ 末块可能截断、名字可误命中别处；
#     · `deck/system_live.py` 用 `schtasks /Query /FO CSV` 另起一套。
#   两套并存 = 迟早给出不同答案（本轮实测的「块内 Disabled 字样」假阳性正是这类分歧的产物）。
#   ⇒ 把解析收敛到这里，两处都调本模块。**只读、不写任何状态。**
import re as _re
import subprocess as _sp

_TX = r"([^\r\n]*)"                                # 标签后的值（**捕获组**：必须真捕获，否则 .group(1) 抛 IndexError）
# ★2026-10-09（「任务」页）实测教训：`schtasks /query /fo LIST /v` 的**字段标签会随调用环境变语言**——
#   有控制台（普通终端）时是英文 `TaskName:`/`Status:`/`Last Result:`；**无控制台**时（`CREATE_NO_WINDOW`、
#   计划任务、分离进程、`pythonw`）变成中文 `任务名:`/`模式:`/`上次结果:`。
#   原实现只认英文 ⇒ 在**无控制台环境里 `_RE_TASKNAME` 一条都匹配不到**，`probe_state()` 把 30 个任务
#   全报 `missing`、`probe_all()` 返回 `total=0`（实测：同一进程里裸调 schtasks 拿到 338KB 文本，
#   而 `probe_all()["total"]` 为 0）。⇒ 四组正则**同时认中英标签**，并在守卫里钉中文样本。
_RE_TASKNAME = _re.compile(r"(?mi)^\s*(?:TaskName|\u4efb\u52a1\u540d):\s*" + _TX)
_RE_STATUS = _re.compile(r"(?mi)^\s*(?:Status|\u72b6\u6001|\u6a21\u5f0f):\s*" + _TX)   # 中文标签实测是「模式」
_RE_NEXT = _re.compile(r"(?mi)^\s*(?:Next Run Time|\u4e0b\u6b21\u8fd0\u884c\u65f6\u95f4):\s*" + _TX)
# ★2026-10-09（「任务」页）：补「上次运行时间 / 上次运行结果」——它们是**操作系统侧**的旁证，
#   用于回答"本日是否已经跑过"（自建台账 data/task_runs.py 只能从建立之日起算）。
#   ★**追加式**改动：`parse_schtasks_verbose` 原有 status/next/block 三个键的语义与名字一字未动
#   （`validation/test_sched_canonical.py` A1-A7 钉着它）。
_RE_LAST = _re.compile(r"(?mi)^\s*(?:Last Run Time|\u4e0a\u6b21\u8fd0\u884c\u65f6\u95f4):\s*" + _TX)
_RE_RESULT = _re.compile(r"(?mi)^\s*(?:Last Result|\u4e0a\u6b21\u7ed3\u679c|\u4e0a\u6b21\u8fd0\u884c\u7ed3\u679c):\s*" + _TX)   # 中文标签实测是「上次结果」


def parse_schtasks_verbose(txt: str) -> dict:
    """解析 `schtasks /query /fo LIST /V` 全文 → {任务名: {status, next, block}}。

    ★两条硬纪律（都有实测教训，见 docs/数据边界全量明细.md 第 46 条）：
    1. **按 `TaskName:` 切块**，不要用 `find(名字)+固定窗口`（末块会被截断、名字可误命中别处）。
    2. **状态只认 `Status:` 字段**，不要用「块内出现 Disabled 字样」——
       `/V` 的每个块里还有 `Idle Time: Disabled`、`Delete Task If Not Rescheduled: Disabled`，
       用字样判定会把 **28/29 条 Ready 任务全判成禁用**（实测坐实）。
    """
    out = {}
    txt = txt or ""
    # ★**不要用 `re.split(带捕获组)` 后再 `zip(heads, parts[1:])`** ——
    #   `re.split` 在有捕获组时会把**捕获到的文本也放进结果列表**：
    #   实测 `parts[1]` 是任务名本身、`parts[2]` 才是第一段块体 ⇒ `parts[1:]` 整体**错位一位**，
    #   于是每个任务拿到的是**下一个**任务的块（实测：`TickCollect` 读到 `Disabled`、`DevDriver` 读到 `Ready`，
    #   恰好把两者**对调**）。改为按**名字所在位置**切块，idx/名字一一对应，无错位可能。
    marks = [(m.start(), m.group(1).lstrip("\\").strip()) for m in _RE_TASKNAME.finditer(txt)]
    for i, (pos, key) in enumerate(marks):
        if not key:
            continue
        end = marks[i + 1][0] if i + 1 < len(marks) else len(txt)
        body = txt[pos:end]
        _m_st = _RE_STATUS.search(body)
        _m_nx = _RE_NEXT.search(body)
        _m_lr = _RE_LAST.search(body)
        _m_rc = _RE_RESULT.search(body)
        out[key] = {"status": (_m_st.group(1).strip().lower() if _m_st else ""),
                    "next": (_m_nx.group(1).strip() if _m_nx else ""),
                    "last": (_m_lr.group(1).strip() if _m_lr else ""),
                    "result": (_m_rc.group(1).strip() if _m_rc else ""),
                    "block": body}
    return out


def parse_sched_dt(text):
    """schtasks 的时间串 → datetime（解析不出/从未运行/N/A ⇒ None）。

    `1999/11/30 0:00:00` 是 Windows 表达"从未运行"的哨兵值（同时 Last Result=267011），
    必须与"真的在那天跑过"区分开 ⇒ 年 <= 1999 一律 None。
    """
    s = str(text or "").strip()
    if not s or s.upper().startswith("N/A"):
        return None
    m = _re.match(r"^(\d{4})[/-](\d{1,2})[/-](\d{1,2})\s+(\d{1,2}):(\d{2})(?::(\d{2}))?", s)
    if not m:
        return None
    try:
        from datetime import datetime as _dt
        y, mo, d, h, mi, sec = (int(x) if x else 0 for x in m.groups())
        if y <= 1999:
            return None
        return _dt(y, mo, d, h, mi, sec)
    except Exception:
        return None


def result_code(text):
    """`Last Result` 文本 → int（支持十进制与 0x/负 0x）；解析不出 ⇒ None。"""
    s = str(text or "").strip()
    if not s:
        return None
    try:
        low = s.lower()
        if low.startswith("-0x"):
            return -int(s[3:], 16)
        if low.startswith("0x"):
            v = int(s, 16)
            return v - (1 << 32) if v > 0x7FFFFFFF else v
        return int(s)
    except (TypeError, ValueError):
        return None


def status_is_disabled(status: str) -> bool:
    """状态串是否为「已禁用」（中英双语）。

    ★只接受**状态字段的值**，不要传整块文本进来（那是本轮修掉的假阳性来源）。
    """
    st = str(status or "").strip().lower()
    return st.startswith("disab") or ("\u7981\u7528" in st)


def probe_state(timeout: int = 30) -> dict:
    """探测本机计划任务状态（只读）。返回：

    ```
    {"available": bool, "reason": str, "total": int,
     "disabled": [名, ...], "missing": [名, ...], "ready": [名, ...],
     "detail": [{"name": 名, "state": "disabled|missing|ready"}, ...]}
    ```

    清单取本模块 `task_names()`（同一真源）；`disabled`/`missing` 只对**清单内**的任务成立。
    """
    names = task_names()
    res = {"available": False, "reason": "", "total": 0,
           "disabled": [], "missing": [], "ready": [], "detail": []}
    try:
        r = _sp.run(["schtasks", "/query", "/fo", "LIST", "/v"],
                    capture_output=True, timeout=timeout)
    except FileNotFoundError:
        res["reason"] = "\u672c\u73af\u5883\u672a\u627e\u5230 schtasks.exe"
        return res
    except Exception as e:
        res["reason"] = "schtasks \u8c03\u7528\u5f02\u5e38\uff1a%s" % type(e).__name__
        return res
    txt = (r.stdout or b"").decode("gbk", errors="replace") + (r.stderr or b"").decode("gbk", errors="replace")
    low = txt.lower()
    if r.returncode != 0 and ("\u62d2\u7edd" in txt or "access is denied" in low or "\u65e0\u6743\u9650" in txt):
        res["reason"] = "\u8c03\u5ea6\u5668\u4e0d\u53ef\u7528\uff08schtasks \u62d2\u7edd\u8bbf\u95ee\uff09"
        return res
    parsed = parse_schtasks_verbose(txt)
    res["available"] = True
    res["total"] = len(parsed)
    for n in names:
        rec = parsed.get(n)
        if rec is None:
            st = "missing"
        elif status_is_disabled(rec["status"]):
            st = "disabled"
        else:
            st = "ready"
        res["detail"].append({"name": n, "state": st})
        res[{"missing": "missing", "disabled": "disabled", "ready": "ready"}[st]].append(n)
    return res


def probe_all(timeout: int = 30) -> dict:
    """一次 `schtasks /query /fo LIST /v` 取**全部**任务的 status/next/last/result（只读）。

    ★为什么需要它：`probe_state()` 只回答清单内任务的三种状态（ready/disabled/missing），
      不含「上次运行时间 / 上次运行结果」；「任务」页要用它们给「本日完成进度」补一个
      **来自操作系统**的旁证（自建台账 `data/task_runs.py` 只能从建立之日起算）。
    ★只读、且**不改** `probe_state()` 的返回结构与语义
      （`validation/test_sched_canonical.py` 的 C1-C4 / F5-F8 钉着它）。

    返回：`{"available": bool, "reason": str, "total": int,
            "tasks": {名: {"status","next","last","result"}}}`（与 `/V` 里出现的任务同名同数）。
    """
    res = {"available": False, "reason": "", "total": 0, "tasks": {}}
    try:
        r = _sp.run(["schtasks", "/query", "/fo", "LIST", "/v"],
                    capture_output=True, timeout=timeout)
    except FileNotFoundError:
        res["reason"] = "\u672c\u73af\u5883\u672a\u627e\u5230 schtasks.exe"
        return res
    except Exception as e:
        res["reason"] = "schtasks \u8c03\u7528\u5f02\u5e38\uff1a%s" % type(e).__name__
        return res
    txt = (r.stdout or b"").decode("gbk", errors="replace") + (r.stderr or b"").decode("gbk", errors="replace")
    low = txt.lower()
    if r.returncode != 0 and ("\u62d2\u7edd" in txt or "access is denied" in low):
        res["reason"] = "\u8c03\u5ea6\u5668\u4e0d\u53ef\u7528\uff08schtasks \u62d2\u7edd\u8bbf\u95ee\uff09"
        return res
    parsed = parse_schtasks_verbose(txt)
    res["available"] = True
    res["total"] = len(parsed)
    res["tasks"] = {n: {"status": v.get("status", ""), "next": v.get("next", ""),
                        "last": v.get("last", ""), "result": v.get("result", "")}
                    for n, v in parsed.items()}
    return res


def machine_names(timeout: int = 30) -> set:
    """本机**实际注册**的 LWQuant-* 任务名集合（只读）。schtasks 不可用时返回空集。
    """
    try:
        r = _sp.run(["schtasks", "/query", "/fo", "CSV"], capture_output=True, timeout=timeout)
    except Exception:
        return set()
    if r.returncode != 0:
        return set()
    out = set()
    for ln in (r.stdout or b"").decode("gbk", errors="replace").splitlines():
        ln = ln.strip()
        if not ln.startswith('"'):
            continue
        t = ln.split('","')[0].strip('"').lstrip("\\")
        if t.startswith("LWQuant-"):
            out.add(t)
    return out


def missing_scripts() -> list:
    """\u6e05\u5355\u4e2d\u5f15\u7528\u4f46\u672c\u5b89\u88c5\u4e0d\u5b58\u5728\u7684\u811a\u672c\uff08\u6ce8\u518c\u524d\u68c0\u67e5\u7528\uff09"""
    return [t["name"] for t in tasks() if not script_path(t).exists()]
