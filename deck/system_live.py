# -*- coding: utf-8 -*-
"""deck/system_live.py — 实时系统状态聚合（2026-08-10 用户需求 1）

供 /api/system_live 返回实时 JSON（dashboard_live.html 每 5 秒轮询）：
  1. databases: 各数据库心跳（可连接 + 最近交易日）
  2. dev_auto: 最近一次运行日志尾部（正在干什么）
  3. scheduled: 计划任务下次运行时间
  4. api_health: 各 API 端点存活
  5. deck: 自身状态
"""
import json
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

# ★2026-10-04 G-a（task-7 / D1 同款）：5 个库心跳探测是**生产库读路径**，
#   原 `?mode=ro&immutable=1` 完全不读未 checkpoint 的 `-wal`（bars.db/minute.db 都是 WAL 库）
#   ⇒ 写入窗口内探测到的 MAX(rowid)/表清单是**陈旧快照**且不报错。改走
#   data/ro_connect.connect_ro（守卫见 data/ro_connect.py:71：-wal 非空或文件头=WAL 即拒绝 immutable）。
from data.ro_connect import connect_ro as _connect_ro    # noqa: E402

DBS = {
    "bars": r"data/cache/bars.db",
    "finance": r"data/cache/finance.db",
    "finance_quality": r"data/cache/finance_quality.db",
    "minute": r"data/cache/minute.db",
    "hist_mv": r"data/cache/hist_mv.db",
}

# ★2026-09-13：任务清单改读 data/sched_tasks.py（与注册器/健康检查同源）——
#   原硬编码 5 个名字，与 health_check 的 DSHQuant-* 前缀不一致，
#   且与实际注册的任务集不一致 → 门户下次计划运行恒空。
# ★2026-10-07 R2：**退化必须可见**。
#   兜底列表本身是对的（没有它门户会直接崩），但旧实现把它做成**静默**的：注册表导入失败时
#   门户只显示 5 条硬编码任务，**读者无法分辨**「系统只有 5 个任务」与「注册表读不到、只显示了兜底」。
#   这正是本仓反复踩的同一类坑（静默降级 = 账实不符）。因此把「清单从哪来 / 是否退化 / 为什么」
#   落成模块级状态 `SCHED_REGISTRY`，并由 `_sched_drift()` + `/api/system_live` 下发。
SCHED_REGISTRY = {"source": "registry", "degraded": False, "reason": "",
                  "fallback": [], "registered": 0}
try:
    # ★2026-09-24 修复：脚本方式启动（`python deck/system_live.py`，或 deck_server 以脚本方式
    #   导入本模块）时 sys.path[0] 是 deck/、项目根不在 sys.path → `data.sched_tasks` 必然导入
    #   失败，静默退化成下面 5 条硬编码任务（实测：冷启动 /api/system_live 的 scheduled 只有 5 条，
    #   而 data/sched_tasks.py 实际注册 17 条）→ 门户「下次计划运行」长期缺 12 个任务。
    #   本模块用 -c/launcher 方式运行时项目根已在 path 中，行为不变。
    sys.path.insert(0, str(BASE))
    from data.sched_tasks import tasks as _sched_tasks
    SCHEDULED_TASKS = [(t["name"], t.get("desc") or "") for t in _sched_tasks()]
    SCHED_REGISTRY["registered"] = len(SCHEDULED_TASKS)
except Exception as _reg_err:                          # 兜底：极端情况下用内置最小集
    SCHED_REGISTRY["source"] = "fallback"
    SCHED_REGISTRY["degraded"] = True
    SCHED_REGISTRY["reason"] = "%s: %s" % (type(_reg_err).__name__, str(_reg_err)[:90])
    SCHEDULED_TASKS = SCHED_REGISTRY["fallback"] = [
        ("LWQuant-DevDriver", "每 4h 巡检"),
        ("LWQuant-AfterCloseScan", "17:35 盘后机会扫描"),
        ("LWQuant-FactorDaily", "19:15 因子池"),
        ("LWQuant-DailyPipeline", "18:30 每日全链"),
        ("LWQuant-DeckGuard", "每 30min 守护"),
    ]


_db_cache = {"ts": 0, "data": None}


def _probe_one(name, path):
    """单个库探测：只读连接（见文件头 G-a 注释：不再用 immutable，避免漏读 -wal 里的已提交行）"""
    t0 = time.time()
    try:
        # ★2026-08-10：只读 + 短超时（库被写锁占用时如实报占用，不阻塞门户）
        # ★2026-09-24 修复：path 是相对路径，file: URI 按**当前工作目录**解析——服务进程
        #   cwd 不是项目根时（launcher/服务方式启动）5 个库全部误报 online=false。
        #   统一按项目根解析成绝对路径（cwd=项目根时行为不变）。
        # ★2026-10-04 G-a：immutable → _connect_ro（守卫后 WAL 库回落 mode=ro）。
        #   这里仍保留 0.2s 的超短超时：探测只回答"连得上吗"，锁等待超时即如实 online=false。
        con = _connect_ro(BASE / path, timeout=0.2)
        try:
            tabs = con.execute(
                "SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            tname = tabs[0][0] if tabs else "?"
            try:
                n = con.execute(f"SELECT MAX(rowid) FROM {tname}").fetchone()[0]
            except Exception:
                n = None
        finally:
            # ★2026-09-24 修复：原 con.close() 只在正常路径末尾——上面任一查询抛错就跳过 close，
            #   连接只能等 GC/引用计数回收（本函数每 30s 被 /api/system_live 调用）。
            #   放 finally 保证异常路径也立即释放读句柄。
            con.close()
        return {name: {"online": True, "rows": n, "tables": len(tabs),
                       "ms": round((time.time() - t0) * 1000)}}
    except Exception as e:
        return {name: {"online": False, "error": str(e)[:50],
                       "ms": round((time.time() - t0) * 1000)}}


def _db_health() -> dict:
    """数据库心跳（★2026-08-10：5 库并行探测 + 0.8s 超时 + 30s 缓存，API 毫秒级响应；
    库被占锁时标记"占用中"而非阻塞等待）"""
    from concurrent.futures import ThreadPoolExecutor
    now = time.time()
    if _db_cache["data"] is not None and now - _db_cache["ts"] < 30:
        return _db_cache["data"]
    out = {}
    with ThreadPoolExecutor(max_workers=5) as ex:
        futures = {ex.submit(_probe_one, name, path): name
                   for name, path in DBS.items()}
        for fut in futures:
            try:
                out.update(fut.result(timeout=1.5))
            except Exception as e:
                out[futures[fut]] = {"online": False, "error": "探测超时",
                                     "ms": 1500}
    _db_cache["ts"] = now
    _db_cache["data"] = out
    return out


def _dev_auto_tail(n=8) -> list:
    """dev_auto 最近运行日志尾部（显示系统在干什么）"""
    for p in (BASE / "logs" / "dev_auto.log", BASE / "logs" / "dev_auto_console.log"):
        if p.exists():
            try:
                lines = p.read_text(encoding="utf-8", errors="replace").strip().splitlines()
                return lines[-n:]
            except Exception:
                pass
    return []


_sched_cache = {"ts": 0, "data": None}


# schtasks 不可用时的本地化错误指纹：中文系统输出"错误: 系统找不到指定的路径。"，
# 英文系统输出 "The system cannot find the path specified" / "Access is denied"。
_SCHED_UNAVAIL_CN = ("系统找不到指定的路径", "找不到指定的路径", "拒绝访问",
                     "访问被拒绝", "无权限", "权限不足")
_SCHED_UNAVAIL_EN = ("cannot find the path", "access is denied", "access denied",
                     "permission denied")


# ★2026-10-06 修复（门户「系统健康」数据链路校验发现的真缺陷）：schtasks 的字段标签
#   **语言跟随系统资源，不跟随代码页** —— 本机 `cmd /c chcp` 报 `Active code page: 936`（简体中文），
#   但 `schtasks /Query /TN <name> /FO LIST /V` 实际输出的是**英文标签** `Next Run Time:`。
#   而下面 _scheduled()/_next_schedule() 两处解析长期只认中文 `下次运行时间:` ⇒ 全部任务匹配失败：
#     · _next_schedule() → 每个任务都 `continue`，返回 `[]` ⇒ 门户「系统运行状态 · 下次计划运行」
#       恒显示"暂无计划任务"（用户会误判成"任务没装"，实际 24/28 已注册且 Ready）；
#     · _scheduled() → 走 rc==0 兜底分支，每个任务的 next 恒为 "—"。
#   改为**中英双语标签**匹配（只放宽标签，不动时间解析与其它逻辑）。
#   实测复算：修前 `_next_schedule()` → 0 条；修后 → 22 条带真实倒计时（见 validation/test_portal_links.py D4 组）。
_SCHED_NEXT_RE = re.compile(r"(?:下次运行时间|Next Run Time)\s*[:：]\s*(.+)", re.I | re.M)

# ★2026-10-07 R1 新增：**任务状态字段**（中英双语）—— 只读「下次运行时间」会把 Disabled 任务
#   静默丢掉（Disabled 任务的该字段恒为 N/A）⇒ 门户计数系统性偏小且无披露。本机实测标签为英文
#   `Status:`，与 _SCHED_NEXT_RE 同源坑（语言跟随系统资源、不跟随代码页）。
_SCHED_STATUS_RE = re.compile(r"(?:状态|Status)\s*[:：]\s*(.+)", re.I | re.M)


# ══════════════════════════════════════════════════════════════════
# ★2026-11-29 性能（R716）：计划任务快照 —— 一次 schtasks 取代「每请求 60 次子进程」
#   实测（cProfile，`_tmp/perf_profile.py`）：一次 `collect()` 里 **76 次 subprocess**
#   （`_sched_probe` 全量 LIST ×2、`_scheduled` 逐任务 ×29、`_next_schedule` 逐任务 ×29、
#   `_sched_drift` 的 machine_names ×1）⇒ **10.7s**；而门户每 5s 轮询、`collect()` 仅 10s 缓存
#   ⇒ 每 10s 就可能重跑一遍（截图里 `system_live 10,917ms` 就是它，占 47 个端点总耗时的首位）。
#   改法：`schtasks /Query /FO CSV /NH` **一次**取全机 (TaskName, Next Run Time, Status)
#   （实测 1.7s，比 60 次逐任务查询便宜 ~50 倍）→ 300s 缓存 → 四个消费方共用。
#   不静默降级：快照 `ok=False` 时各消费方**回退到原来的逐任务 LIST 解析**（功能不降级，只是慢），
#   失败原因留在 `reason`；一次查询失败且已有旧快照时沿用旧快照并标 `stale`（不把"查询失败"
#   渲染成"任务全没了"）。
# ══════════════════════════════════════════════════════════════════
_SCHED_SNAP = {"ts": 0.0, "data": None, "loading": False}
_SCHED_SNAP_TTL = 300.0      # 计划任务的"下次运行时间"不会在秒级变化
_SCHED_SNAP_LOCK = threading.Lock()


def _sched_snapshot_query() -> dict:
    """问一次 schtasks（全机 CSV）。返回 {ok, unavailable, reason, tasks, n, ts}。"""
    out = {"ok": False, "unavailable": "", "reason": "", "tasks": {}, "n": 0,
           "ts": time.strftime("%Y-%m-%d %H:%M:%S")}
    try:
        r = subprocess.run(["schtasks", "/Query", "/FO", "CSV", "/NH"],
                           capture_output=True, text=True, errors="replace",
                           encoding="gbk", timeout=30)
    except FileNotFoundError:
        out["unavailable"] = "本环境未找到 schtasks.exe（任务计划程序不可用，非系统故障）"
        return out
    except Exception as e:
        out["unavailable"] = f"schtasks 调用异常：{type(e).__name__}"
        return out
    blob = r.stdout or ""
    err = r.stderr or ""
    low = (blob + err).lower()
    if r.returncode != 0:
        if any(k in (blob + err) for k in _SCHED_UNAVAIL_CN) \
                or any(k in low for k in _SCHED_UNAVAIL_EN):
            out["unavailable"] = "本环境无法访问计划任务（schtasks 受限，非系统故障）"
        else:
            out["unavailable"] = f"schtasks 不可用：{(blob + err).strip()[:60]}"
        return out
    tasks = {}
    try:
        import csv as _csv
        import io as _io
        for row in _csv.reader(_io.StringIO(blob)):
            if len(row) < 3:
                continue
            name = (row[0] or "").strip().strip('"').lstrip("\\")
            if not name:
                continue
            item = {"next": (row[1] or "").strip(), "status": (row[2] or "").strip()}
            tasks.setdefault(name, item)
            base = name.split("\\")[-1]
            if base != name:            # 嵌套文件夹：同时按末段名注册（SCHEDULED_TASKS 用的是裸名）
                tasks.setdefault(base, item)
    except Exception as e:
        out["reason"] = "CSV 解析失败：%s" % str(e)[:60]
        return out
    if not tasks:
        out["reason"] = "CSV 输出为空（未解析到任何任务）"
        return out
    out.update({"ok": True, "tasks": tasks, "n": len(tasks)})
    return out


def _sched_snapshot(force: bool = False) -> dict:
    """全机任务快照（300s 缓存 + 单飞 + **后台续期**）。失败时沿用上次成功快照并标 stale。

    ★为何续期放后台：`schtasks /Query /FO CSV` 全机枚举实测 **1.7–2.6s**，若让它在请求线程里
    到期重跑，门户/自探测每 5 分钟就会撞上一次 2.6s（截图里 system_live 的那个数字就长这样）。
    计划任务的"下次运行时间"滞后几秒没有任何业务影响 ⇒ 到期先用旧值、后台线程换新，
    只有**进程启动后第一次**调用会同步取一次。
    """
    now = time.time()
    d = _SCHED_SNAP["data"]
    if d is not None and not force:
        age = now - _SCHED_SNAP["ts"]
        if age < _SCHED_SNAP_TTL:
            return d
        if not _SCHED_SNAP["loading"]:
            _SCHED_SNAP["loading"] = True
            try:
                _th = threading.Thread(target=_sched_refresh_async, daemon=True)
                _th.start()
            except Exception:
                _SCHED_SNAP["loading"] = False
        out = dict(d)
        out["stale"] = True
        out["age_s"] = round(age, 1)
        return out
    with _SCHED_SNAP_LOCK:
        d = _SCHED_SNAP["data"]
        now = time.time()
        if d is not None and not force and (now - _SCHED_SNAP["ts"]) < _SCHED_SNAP_TTL:
            return d
        out = _sched_snapshot_query()
        if (not out["ok"]) and d is not None and d.get("ok"):
            out = dict(d)
            out["stale"] = True
            out["stale_reason"] = "本次 schtasks 查询失败，沿用上次快照"
        _SCHED_SNAP.update({"ts": now, "data": out})
        return out


def _sched_refresh_async() -> None:
    try:
        with _SCHED_SNAP_LOCK:
            out = _sched_snapshot_query()
            cur = _SCHED_SNAP["data"]
            if (not out["ok"]) and cur is not None and cur.get("ok"):
                out = dict(cur)             # 刷新失败：保留旧快照（只是继续旧）
            _SCHED_SNAP.update({"ts": time.time(), "data": out})
    except Exception:
        pass
    finally:
        _SCHED_SNAP["loading"] = False


def _sched_snapshot_tasks():
    """快照里的 {任务名: {next, status}}；快照不可用 ⇒ None（调用方回退逐任务解析）。"""
    snap = _sched_snapshot()
    return snap.get("tasks") if snap.get("ok") else None


def _sched_next_of(name, desc, nxt, status_txt):
    """「下次运行时间 + 状态」文本 → (条目, 不运行原因)。条目为 None 表示"不会跑"。

    兼容 `2026/8/14 10:00:00` 与 `2026-08-14 10:00:00`（月份/日期不补零，手拆数字解析）；
    任何解析失败都返回 None + 原因，不抛错（原 `_next_schedule` 的容错口径）。
    """
    from datetime import datetime as _dt
    _is_off = bool(status_txt) and ("disab" in str(status_txt).lower()
                                    or "禁用" in str(status_txt))
    parts = re.findall(r"\d+", nxt or "")
    if len(parts) >= 5:
        y, mo, d, h, mi = (int(parts[0]), int(parts[1]), int(parts[2]),
                           int(parts[3]), int(parts[4]))
        s = int(parts[5]) if len(parts) >= 6 else 0
        try:
            nxt_dt = _dt(y, mo, d, h, mi, s)
            mins = round((nxt_dt - _dt.now()).total_seconds() / 60, 0)
            return ({"name": name, "desc": desc, "next": nxt, "mins_left": int(mins)}, "")
        except Exception:
            return ({"name": name, "desc": desc, "next": nxt, "mins_left": None}, "")
    return (None, "已禁用" if _is_off else "无下次运行时间")


def _sched_probe() -> str:
    """探测 schtasks 可用性："" → 可用；否则返回不可用原因。

    ★2026-09-13 新增（原因见下）；★2026-11-29：改读 `_sched_snapshot()`（300s 缓存）——
    原实现**每次调用**都跑一次 `schtasks /Query /FO LIST`（实测 2.1s），而 `_scheduled`
    与 `_next_schedule` 各调一次 ⇒ 单次 `collect()` 光"可用性探测"就 **4.2s**。
    返回语义不变：不可用时给中文原因，可用时为空串。

    历史（保留）：本环境曾出现 schtasks 被拒（Query/Create 均报
    "The system cannot find the path specified" / 拒绝访问），若当成"任务不存在"，
    门户只显示"暂无计划任务"，用户无法分辨是没注册还是环境不允许；中文 Windows 的
    本地化报错 "错误: 系统找不到指定的路径。" 也要能识别（中英双语指纹）。
    """
    return _sched_snapshot().get("unavailable") or ""


def _scheduled() -> dict:
    """计划任务下次运行时间（5 分钟缓存；★2026-11-29 起由一次 schtasks 快照驱动）"""
    now = time.time()
    if _sched_cache["data"] is not None and now - _sched_cache["ts"] < 300:
        return _sched_cache["data"]
    out = {}
    _na = _sched_probe()          # "" = 可用
    _snap_tasks = _sched_snapshot_tasks()
    for name, desc in SCHEDULED_TASKS:
        if _na:
            # ★2026-09-14：区分"环境不允许调度"与"任务没注册"——前端按 unavailable 渲染，
            # 不再把原因当成"下次运行时间"。
            out[name] = {"desc": desc, "next": "未注册（调度器不可用）",
                         "unavailable": True, "reason": _na}
            continue
        if _snap_tasks is not None:
            _t = _snap_tasks.get(name)
            if _t is None:
                out[name] = {"desc": desc,
                             "next": "未注册（跑 scripts/install_tasks.py --install）"}
            else:
                out[name] = {"desc": desc, "next": (_t.get("next") or "—")}
            continue
        # —— 回退：快照 CSV 不可解析时走原「逐任务 /V LIST」路径（慢但不降级）——
        try:
            r = subprocess.run(["schtasks", "/Query", "/TN", name, "/FO", "LIST", "/V"],
                               capture_output=True, text=True, errors="replace",
                               encoding="gbk", timeout=8)
            m = _SCHED_NEXT_RE.search(r.stdout)   # ★2026-10-06 中英双语标签（见文件上方注释）
            if not m and r.returncode != 0:
                out[name] = {"desc": desc,
                             "next": "未注册（跑 scripts/install_tasks.py --install）"}
            else:
                out[name] = {"desc": desc, "next": m.group(1).strip() if m else "—"}
        except Exception as e:
            out[name] = {"desc": desc, "next": f"ERR {str(e)[:30]}"}
    _sched_cache["ts"] = now
    _sched_cache["data"] = out
    return out


API_LABELS = {
    # 中文名 + 产出者/节奏（门户「数据源健康」逐项解释"这是什么、谁在更新"）
    "pitch_v2": ("Pitch 候选", "日链 / pitch_v2"),
    "opp_pool": ("机会池", "日链 / opp_pool"),
    "beneish": ("Beneish 月度报告", "月度批次"),
    "sim_tracks": ("样本跟踪", "低频批次（7 天内算新鲜）"),
    "pitch_track": ("Pitch 跟踪", "日链"),
    "regime": ("市场状态", "日链"),
    "traffic_light": ("择时红绿灯", "日链"),
    "signal": ("每日信号", "日链"),
    "audit": ("审计报告", "dev_auto 每 4h"),
    "factor_pool": ("因子池报告", "dev_auto 每 4h"),
    "pool_layers": ("池分层", "日链"),
}


def _fmt_age_h(hour) -> str:
    """小时数 → 人话（45 分钟 / 3.2 小时 / 8.1 天）；None/坏值 ⇒ ""（不编造）。"""
    try:
        h = float(hour)
    except (TypeError, ValueError):
        return ""
    if h < 0:
        return ""
    if h < 1:
        return "%d 分钟" % max(1, int(round(h * 60)))
    if h < 48:
        return "%.1f 小时" % h
    return "%.1f 天" % (h / 24.0)


def dev_auto_state(stop_path=None, state_path=None) -> dict:
    """自动推进（dev_auto）的**熔断状态**——用来解释"某份报告为什么一直不更新"。

    为什么放在「数据源健康」这条链上：`audit` / `factor_pool` 的产出者是 dev_auto（每 4h）。
    它一熔断，报告就会静默变旧，而卡片只会写「N 项滞后：audit」——不给出"为什么/怎么恢复"
    就等于没修（2026-11-07 熔断，直到 2026-11-18 才被发现，审计报告停更 8 天）。

    返回：`{breaker, reason, at, days, hint, source}`；无文件/坏 JSON ⇒ 不熔断、字段为空。
    ★路径可注入（stop_path/state_path）⇒ 守卫能用 tempfile 做正/反证，不碰生产状态。
    """
    out = {"breaker": False, "reason": "", "at": "", "days": None, "hint": "", "source": ""}
    try:
        stop = Path(stop_path) if stop_path else (BASE / "STOP.md")
        state = Path(state_path) if state_path else (BASE / "logs" / "breaker_state.json")
        st = {}
        if state.is_file():
            try:
                st = json.loads(state.read_text(encoding="utf-8-sig")) or {}
            except Exception:
                st = {}
        if not (stop.is_file() or (isinstance(st, dict) and st.get("breaker"))):
            return out
        out["breaker"] = True
        out["source"] = "STOP.md" if stop.is_file() else "logs/breaker_state.json"
        out["reason"] = str((st or {}).get("reason") or ("STOP.md 存在" if stop.is_file() else ""))
        out["at"] = str((st or {}).get("at") or "")
        if out["at"]:
            try:
                import datetime as _dt
                _t = _dt.datetime.strptime(out["at"][:19], "%Y-%m-%d %H:%M:%S")
                out["days"] = round((_dt.datetime.now() - _t).total_seconds() / 86400.0, 1)
            except Exception:
                pass
        out["hint"] = "恢复：python dev_auto.py --reset（无需管理员；清标记后下一轮自动恢复）"
    except Exception:
        pass
    return out


_api_health_cache = {"ts": 0.0, "data": None}
_dir_cache = {"ts": 0.0, "names": {}}


def _dir_names_cached(d: str, ttl: float = 30.0) -> tuple:
    """目录条目名（30s 缓存；★2026-11-29：11 条 glob 合成一次 scandir）。"""
    import os as _os
    now = time.time()
    if now - _dir_cache["ts"] > ttl:
        _dir_cache["names"] = {}
        _dir_cache["ts"] = now
    hit = _dir_cache["names"].get(d)
    if hit is not None:
        return hit
    try:
        names = tuple(e.name for e in _os.scandir(d))
    except OSError:
        names = ()
    _dir_cache["names"][d] = names
    return names


def _api_health() -> dict:
    """对 Deck 自身各 API 端点做存活探测（本进程直接读文件更快）
    ★#351 每数据源自定义滞后阈值 stale_h（低频源如 beneish/sim_tracks 用大阈值，
    高频源用 24-48h）——前端按 stale_h 判断"滞后"，不再一刀切 24h 误报低频源
    ★2026-11-18 R362：逐项补 `label/producer/age_txt/stale_txt` —— 卡片原来只写
    「1 项滞后：audit」，既不说多久没更新、也不说谁在产出/怎么恢复（实测熔断 8 天没人发现）。
    ★2026-11-29 性能（R716）：11 条 `glob`（`logs/` 7,331 个文件）每次重算 ≈0.37s ⇒
    ①每目录**一次 scandir**（30s 缓存，匹配仍用 fnmatch，取法保持"字典序最后一份"）；
    ②整体 30s 缓存（判据全是"文件 mtime 距今多久"，30s 粒度对 24h/48h/7d 阈值没有意义差别）。"""
    now = time.time()
    if _api_health_cache["data"] is not None and (now - _api_health_cache["ts"]) < 30:
        return _api_health_cache["data"]
    import fnmatch as _fn
    import os as _os
    checks = {
        "pitch_v2": ("logs/pitch_v2_*.json", 48),
        "opp_pool": ("logs/opp_pool_*.json", 48),
        "beneish": ("logs/beneish_report*.json", 24 * 7),      # 月度报告，7 天内都新鲜
        "sim_tracks": ("logs/sim_tracks*.json", 24 * 7),        # 样本跟踪低频
        "pitch_track": ("logs/pitch_track_pool_*.json", 48),
        "regime": ("output/dynamic_regime.json", 72),
        "traffic_light": ("output/traffic_light.json", 72),   # ★2026-08-14 择时红绿灯
        "signal": ("output/daily_signal_*.json", 48),          # ★#351 时间戳文件（无戳旧版残留勿用）
        "audit": ("report/data_audit_report_*.json", 24),       # ★R362：dev_auto 每 4h；24h 未更新即停更（原 72h 要 3 天才显形）
        "factor_pool": ("report/factor_pool_report.json", 24),  # ★R362：同 dev_auto（每 4h）
        "pool_layers": ("output/pool_layers_*.json", 48),       # ★#351 时间戳文件
    }
    out = {}
    for name, (pat, stale_h) in checks.items():
        _dir = str((BASE / pat).parent)
        _base = (BASE / pat).name
        if "*" in _base:
            _names = [n for n in _dir_names_cached(_dir) if _fn.fnmatch(n, _base)]
            _pick = max(_names) if _names else None
        else:
            _pick = _base if _base in _dir_names_cached(_dir) else None
        ok = _pick is not None
        try:
            age = time.time() - _os.path.getmtime(_os.path.join(_dir, _pick)) if ok else None
        except OSError:
            ok, age = False, None
        stale = (not ok) or (age is not None and age > stale_h * 3600)
        age_h = round(age / 3600, 1) if age is not None else None
        label, producer = API_LABELS.get(name, (name, ""))
        out[name] = {"online": ok,
                     "age_h": age_h,
                     "stale_h": stale_h,
                     "stale": stale,
                     "label": label,
                     "producer": producer,
                     "age_txt": _fmt_age_h(age_h),
                     # ★只在"确实滞后"时给一句可读原因（新鲜时留空，页面不制造噪音）
                     "stale_txt": (("%s未更新（阈值 %sh）" % (_fmt_age_h(age_h), stale_h))
                                   if stale else "")}
    _api_health_cache.update({"ts": now, "data": out})
    return out


_pid_cache = {"ts": 0.0, "pid": 0}


def _deck_pid() -> int:
    """监听 :8787 的 Deck 进程号（★2026-11-29：psutil 直读 + 60s 缓存）。

    原实现每次 collect 都 `subprocess netstat -ano`（一次全表进程网络枚举，
    实测 0.3–1s）；进程号在运行期内不变，60s 缓存足够，psutil 又比 netstat 快一个量级。
    """
    now = time.time()
    if _pid_cache["pid"] and (now - _pid_cache["ts"]) < 60:
        return _pid_cache["pid"]
    pid = 0
    try:
        import psutil
        for _c in psutil.net_connections(kind="tcp"):
            try:
                if _c.status == psutil.CONN_LISTEN and _c.laddr and _c.laddr.port == 8787:
                    pid = int(_c.pid or 0)
                    break
            except Exception:
                continue
    except Exception:
        pid = 0
    if not pid:                      # psutil 不可用/无权限 → 回退原 netstat
        try:
            r = subprocess.run(["netstat", "-ano"], capture_output=True, text=True,
                               encoding="gbk", errors="replace", timeout=15)
            for line in r.stdout.splitlines():
                if ":8787" in line and "LISTENING" in line:
                    pid = int(line.split()[-1])
                    break
        except Exception:
            pid = 0
    if pid:
        _pid_cache.update({"ts": now, "pid": pid})
    return pid


_act_cache = {"ts": 0.0, "data": None, "minutes": None}


def _activity_feed(minutes: int = 60) -> list:
    """★2026-08-10 实时活动流：logs/ output/ report/ 最近 N 分钟修改的产出文件（显示系统在干活）

    ★2026-11-29 性能：原实现 5 次 `glob.glob`（`logs/` 实测 **7,331** 个文件）⇒
    **每次 collect ≈0.6s**；而 `collect()` 自己只缓存 10s、门户 5s 轮询。
    改为**每目录一次 scandir** + 30s 结果缓存（活动流是"最近 60 分钟"的视角，30s 粒度不影响判断）。
    """
    import os as _os
    now = time.time()
    if _act_cache["data"] is not None and (now - _act_cache["ts"]) < 30 \
            and _act_cache.get("minutes") == minutes:
        return _act_cache["data"]
    items = []
    for sub, exts in (("logs", (".json", ".md", ".csv")),
                      ("output", (".json",)), ("report", (".json",))):
        try:
            with _os.scandir(str(BASE / sub)) as _it:
                for _e in _it:
                    try:
                        if not _e.name.lower().endswith(exts):
                            continue
                        mt = _e.stat().st_mtime
                        age = now - mt
                        if age <= minutes * 60:
                            items.append({
                                "file": _e.name, "age_min": round(age / 60, 1),
                                "ts": time.strftime("%H:%M:%S", time.localtime(mt)),
                            })
                    except Exception:
                        pass
        except Exception:
            pass
    items.sort(key=lambda x: x["age_min"])
    data = items[:15]
    _act_cache.update({"ts": now, "data": data, "minutes": minutes})
    return data


def _next_schedule() -> list:
    """★2026-08-10 距下次各计划任务倒计时（分钟）
    ★2026-08-14 修复：schtasks 输出"下次运行时间"为本地化格式（如 2026/8/14 10:00:00，
    月份/日期不补零），strptime 在部分环境解析失败或类型异常导致 portal_dash 间歇 500。
    改为容错解析：手写拆分（年/月/日/时/分/秒）→ datetime；任何失败返回 None 不抛错。
    ★2026-10-06 修复：标签匹配只认中文 `下次运行时间:`，而本机 schtasks 输出英文 `Next Run Time:`
    ⇒ 本函数恒返回 []、门户「下次计划运行」恒显示"暂无计划任务"（实际 24/28 任务已注册 Ready）。
    改用模块级 `_SCHED_NEXT_RE`（中英双语），并按 mins_left 升序排序后再交给前端取前 5。"""
    out = []
    try:
        _na = _sched_probe()
        if _na:
            # ★2026-09-14：unavailable=True 让前端区分"环境不允许调度"与"已注册任务"，
            # 不再把不可用原因塞进 next、也不再误算成"已到点"。
            return [{"name": "计划任务", "desc": _na, "unavailable": True,
                     "next": "点在下方「手动更新全域数据」可用；"
                             "注册计划任务需管理员命令行运行 "
                             "python scripts/install_tasks.py --install",
                     "mins_left": None}]
        _sched_off = []          # ·★2026-10-07 R1：已注册但**不会跑**的任务（禁用/无下次时间）
        _snap_tasks = _sched_snapshot_tasks()
        for name, desc in SCHEDULED_TASKS:
            try:
                # —— 快路径（★2026-11-29）：一次 schtasks CSV 快照里已有 next/status ——
                if _snap_tasks is not None:
                    _t = _snap_tasks.get(name)
                    if _t is None:
                        _sched_off.append((name, desc, "未注册"))
                        continue
                    _item, _why = _sched_next_of(name, desc, _t.get("next") or "",
                                                 _t.get("status") or "")
                    if _item:
                        out.append(_item)
                    else:
                        _sched_off.append((name, desc, _why))
                    continue
                # —— 回退：快照不可用时逐任务 /V LIST（原路径，功能不降级）——
                r = subprocess.run(["schtasks", "/Query", "/TN", name, "/FO", "LIST", "/V"],
                                   capture_output=True, text=True, errors="replace",
                                   encoding="gbk", timeout=8)
                if r.returncode != 0:
                    _sched_off.append((name, desc, "未注册"))
                    continue
                _blob = r.stdout or ""
                # ·★2026-10-07 R1：**任务状态字段**必须一起读 —— 旧实现只看「下次运行时间」，
                #   而 Disabled 任务该字段就是 `N/A` ⇒ findall 得 0 个数字 ⇒ 静默 continue，
                #   门户「计划任务 N 项待跑」把**被禁用的任务**算成不存在（本机 LWQuant-DevDriver
                #   实测 Disabled，门户计数 22/29，7 项不可见且无任何披露）。
                _st_m = _SCHED_STATUS_RE.search(_blob)
                _st_txt = (_st_m.group(1).strip() if _st_m else "")
                m = _SCHED_NEXT_RE.search(_blob)   # ★2026-10-06 中英双语标签（见文件上方注释）
                _item, _why = _sched_next_of(name, desc, (m.group(1).strip() if m else ""), _st_txt)
                if _item:
                    out.append(_item)
                else:
                    _sched_off.append((name, desc, _why))
            except Exception:
                continue
        out.sort(key=lambda r: (r.get("mins_left") is None, r.get("mins_left") or 0))
        for _n, _d, _why in _sched_off:
            out.append({"name": _n, "desc": _d, "next": _why, "mins_left": None,
                        "disabled": True, "off_reason": _why})
        if SCHED_REGISTRY.get("degraded") and out:
            out[0] = dict(out[0], registry_degraded=True,
                          registry_reason=SCHED_REGISTRY.get("reason", ""))
    except Exception:
        pass
    return out


def _sched_drift() -> dict:
    """注册表 vs 机器实况的口径差（·★2026-10-07 R1 新增）。

`SCHEDULED_TASKS` 是**想要**的清单（`data/sched_tasks.py` 注册表），机器上**实际**注册的
任务可能少（漏装/被删）或多（手工加的/已从注册表摘掉的）。旧实现只遍历注册表，
所以「注册表里有、机器上没装」的任务与「机器上有、注册表没有」的任务**双双不可见**。
本机实测：注册表 29 条 / 机器 28 条，`LWQuant-EtfMap` 从未装上而门户无任何提示。

只读；不写任何状态。schtasks 不可用时返回 available=False（调用方不应据此报警）。
"""

    try:
        from data.sched_tasks import machine_names as _machine_names
        # ★2026-11-29：优先用**已有**的 300s 快照（同一次 schtasks 的产物），
        #   原实现这里另起一次 `machine_names()`（全机 CSV，实测 2.1s）——同一份数据问两遍。
        _snap = _sched_snapshot()
        if _snap.get("ok"):
            machine = {n for n in (_snap.get("tasks") or {}) if n.startswith("LWQuant-")}
        else:
            machine = _machine_names(timeout=20)
        if not machine:
            return {"available": False, "total": None, "missing": [], "unregistered": [],
                    "reason": "schtasks 查询失败或无 LWQuant-* 任务"}
        reg = [n for n, _d in SCHEDULED_TASKS]
        degraded = bool(SCHED_REGISTRY.get("degraded"))
        reg_missing = [] if degraded else [n for n in reg if n not in machine]
        return {"available": True,
                "total": len(machine),
                "registered": len(reg),
                "missing": reg_missing,
                "unregistered": sorted(machine - set(reg)),
                "registry_source": SCHED_REGISTRY.get("source", "registry"),
                "registry_degraded": degraded,
                "registry_reason": SCHED_REGISTRY.get("reason", ""),
                "registry_listed": len(reg)}
    except Exception as e:
        return {"available": False, "total": None, "missing": [], "unregistered": [],
                "registry_source": SCHED_REGISTRY.get("source", "registry"),
                "registry_degraded": bool(SCHED_REGISTRY.get("degraded")),
                "registry_reason": SCHED_REGISTRY.get("reason", ""),
                "reason": str(e)[:60]}


_cache = {"ts": 0.0, "data": None}


def collect() -> dict:
    """系统实时状态聚合（★2026-08-10 性能：10s 短缓存——页面 5s 轮询降频，避免每次 1.6s 全量探测）"""

    import time as _t
    now = _t.time()
    if _cache["data"] is not None and now - _cache["ts"] < 10:
        _cache["data"]["ts"] = time.strftime("%Y-%m-%d %H:%M:%S")
        return _cache["data"]
    out = {
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        "sched_drift": _sched_drift(),
        "sched_registry": dict(SCHED_REGISTRY),
        "databases": _db_health(),
        "dev_auto_tail": _dev_auto_tail(),
        "scheduled": _scheduled(),
        "api_health": _api_health(),
        "deck_pid": _deck_pid(),
        "activity_feed": _activity_feed(),
        "next_schedule": _next_schedule(),
    }
    _cache.update({"ts": now, "data": out})
    return out


if __name__ == "__main__":
    print(json.dumps(collect(), ensure_ascii=False, indent=1))
