# -*- coding: utf-8 -*-
"""deck/deck_server.py — Deck 审批界面 + 看板 本地服务器（外包 AI · 2026-08-08）

★用途：浏览器无法直接读写本地 JSON（file:// 下 fetch 被 CORS 拦截），
      用 Python 标准库起一个零依赖小服务器，提供页面 + 读写 API。

用法：
  cd DSHQuant
  NO_PROXY=* ./.venv/Scripts/python.exe deck/deck_server.py [--port 8787]
  浏览器打开 http://127.0.0.1:8787/deck.html      （Deck 审批界面）
               http://127.0.0.1:8787/dashboard.html （看板总览）

API：
  GET  /api/pool        → logs/opportunity_pool.json   机会池 + Pitch 候选
  GET  /api/risk        → logs/stock_risk_map.json     风控地图（BLOCK 名单）
  GET  /api/beneish     → logs/beneish_report.json     Beneish 造假嫌疑
  GET  /api/winrates    → logs/opportunity_winrates.json 机会胜率回测
  GET  /api/decisions   → logs/deck_decisions.json     历史审批记录
  POST /api/decide      → 追加审批记录 {date, code, action, ts, note, target, stop}
                          action=undo 时 date 可选：给了只撤回该日一笔，未给则删该 code 全部
  GET  /api/regime      → output/dynamic_regime.json   择时档位
  GET  /api/signal      → output/daily_signal.json     每日信号
  GET  /api/audit       → report/data_audit_report.json 数据健康度
  GET  /api/sim         → logs/sim_tracks.json         模拟盘双轨
"""
import json
import re

# ★2026-08-13 黑框隐藏（总指挥要求：计划任务/常驻进程不弹黑框，运行完自动关闭不留窗）
try:
    import ctypes
    _h = ctypes.windll.kernel32.GetConsoleWindow()
    if _h:
        ctypes.windll.user32.ShowWindow(_h, 0)
except Exception:
    pass

import os
import sys
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
LOGS = BASE / "logs"
OUTPUT = BASE / "output"
REPORT = BASE / "report"
DECISIONS = LOGS / "deck_decisions.json"

# ★2026-09-25 系统性修复：项目根在「模块导入时」统一插入 sys.path 一次。
#   原实现靠「哪个路由先被访问」隐式决定 BASE 是否已在 sys.path：do_GET 逐个分支手写
#   sys.path.insert，do_POST 依赖 _get_exec_write_routes() 触发——漏写一处就冷启动 500
#   （/api/winrates 曾因此重启后首个请求必挂）。现统一到此处，各分支内的重复插入已清理。
#   注：str(BASE / "deck") 仍需在用到 live_api/system_live 的分支内单独插入（不同路径）。
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

# ★2026-10-04 G-a（task-7 / D1 同款）：个股搜索名表是**生产库读路径**，
#   原 `?mode=ro&immutable=1` 会完全不读未 checkpoint 的 `-wal`（stock_basic.db 每日由管道重写）
#   ⇒ 搜索索引可能少读到最新入库的股票且不报错。统一走 data/ro_connect.connect_ro，
#   由守卫（data/ro_connect.py:71）决定 immutable 是否安全（WAL 库恒回落 mode=ro）。
from data.ro_connect import connect_ro as _connect_ro    # noqa: E402

# ★2026-08-15 并发写锁：ThreadingHTTPServer 多线程下 /api/decide 的
#   读-改-写（读最新 deck_decisions → append → 写新时间戳文件）存在竞争，
#   并发审批会丢记录（实测 10 并发仅存 4 条）→ 串行化整个决策读写区
DECIDE_LOCK = threading.Lock()

# ★2026-09-14 状态快照生产者：控制页 /api/harness 只读 output/harness_state.json，
#   但仓库/发布包里从来没有生产者 → 文件永远缺失，面板长期显示「未生成」。
#   这里接上 scripts/harness_state.py（用 :3080 实时状态 + 本地配置生成）；
#   agent 手写的 goal/rounds 会被生产者保留。
# ★2026-10-06 F-7：**生产入口从 GET 内部移到 GET 之外**（GET 只读现存文件 + 标注 age/stale）：
#   入口 = `python scripts/harness_state.py`（既有脚本）或 `POST /api/harness/refresh`（限同源）。
# ★2026-10-06 F-7b（本路）：GET 只读后快照**恒 stale** ⇒ 在 Deck 进程内起 **daemon 后台刷新线程**
#   （_start_harness_state_refresher，main() 里 start 后立即返回）：按 age 门控地调用同一个
#   生产者 `_produce_harness_state()`；GET 依旧全程只读（不因本线程而改变）。
#   下面这把锁与时间戳现在**有调用点了**：锁串行化「后台线程 ↔ POST /api/harness/refresh」两条
#   写同一文件的路径；`_HARNESS_STATE_LAST_TRY` 只记进程内"上次尝试生产"的时刻（不落盘）。
HARNESS_STATE = OUTPUT / "harness_state.json"
_HARNESS_STATE_LOCK = threading.Lock()
_HARNESS_STATE_LAST_TRY = [0.0]

# ★刷新参数（为什么不是文档建议的 60s/90s，见 _harness_state_refresh_loop 注释）：


def _warm_endpoints_cache() -> None:
    """★R403：启动预热 —— 全端点探测冷启动约 40~47 s，让首个访问者别干等。

    只做一次、后台、尽力而为（失败静默）：5 s 后算一次，之后缓存 300 s + stale-while-revalidate 接管。
    """
    try:
        import time as _t
        _t.sleep(5)
        import live_api
        live_api.live_endpoints()
        live_api.live_task_console()   # ★R403：同样预热（#sys-box 依赖它的是 task_console）
    except Exception:
        pass


try:
    threading.Thread(target=_warm_endpoints_cache, daemon=True).start()
except Exception:
    pass
#   GET /api/harness 的 stale 判据是 `age > 60`（deck_server.py 的 _snap["stale"]）——
#   若阈值取 90s，则"每 60s 轮询一次、age>90 才生产"的实际刷新周期是 120s，
#   age 在 0~120s 之间锯齿 ⇒ `stale` 仍有约一半时间为 true，等于没解决"面板长期 stale"。
#   取 轮询 15s / 阈值 40s ⇒ 实际刷新周期 45s（15×3），age 峰值 ≈45s + 生产耗时（实测 0.27s）
#   < 60s 门槛，稳态 `stale` 恒 false（留 ~15s 余量）。成本：每小时约 80 次生产，
#   每次 0.27s（含一次 `netstat -ano`），可忽略。
_HARNESS_REFRESH_POLL_SEC = 15
_HARNESS_REFRESH_MAX_AGE_SEC = 40
_HARNESS_REFRESHER_STARTED = [False]


# ★2026-09-14 个股搜索：支持「代码 或 名称」
#   （search.js 占位符早已写「代码/名称搜索」，但后端只把它当代码用）。
_SB_CACHE = {"ts": 0.0, "rows": []}


def _stock_basic_index():
    """stock_basic 轻量索引（进程内缓存 300s）。行：(code, code6, name_norm, name)。"""
    c = _SB_CACHE
    if c["rows"] and (time.time() - c["ts"]) < 300:
        return c["rows"]
    rows = []
    try:
        # ★2026-09-25 数据库路径治理：走 data.cache 的规范解析器（LWQUANT_CACHE_DIR >
        #   params.yaml data.cache_dir > <repo>/data/cache），并保留仓库标准路径兜底——
        #   与同目录 deck/live_api.py::live_factor_perf 的既有写法一致（演示模式依赖 env 覆盖）。
        try:
            from data.cache import CACHE_DIR as _CD
            _cands = [_CD / "stock_basic.db", BASE / "data" / "cache" / "stock_basic.db"]
        except Exception:
            _cands = [BASE / "data" / "cache" / "stock_basic.db"]
        _p = next((p for p in _cands if p.exists()), _cands[-1]).resolve()
        # ★2026-10-04 G-a：只读连接统一入口（守卫后 WAL 库回落 mode=ro，见 _stock_basic_index 上方注释）
        con = _connect_ro(_p, timeout=3)
        try:
            for code, name in con.execute("SELECT code, name FROM stock_basic"):
                code = str(code or "").strip()
                name = str(name or "").strip()
                if code:
                    rows.append((code, code.split(".")[0], name.replace(" ", "").upper(), name))
        finally:
            con.close()
    except Exception:
        rows = []
    c["rows"], c["ts"] = rows, time.time()
    return rows


def _resolve_stock_query(q):
    """用户输入 → (code6, candidates)。
    code6 为 None 表示名称命中多条，需前端让用户选（candidates 非空）。"""
    import re as _re
    q = str(q or "").strip()
    if not q:
        return None, []
    if _re.fullmatch(r"\d{6}(?:\.[A-Za-z]+)?", q):
        # ★2026-09-25 修复：原 `^\d{6}` 是**前缀**匹配——"1234567" / "600519abc" 会被当成
        #   代码原样返回（下游拿它查 DB、还会污染类变量 _sc_cache）。改为完整匹配（两端锚定），
        #   非 6 位码自动回退到下方「按名称查」。保留 "000650.SZ" 这类带交易所后缀的写法：
        #   deck/dashboard_pitchtrack.html 与 deck/live_patch.js 的 .code-link data-code 就是
        #   带后缀传入的（原实现用 q.split(".")[0] 剥后缀，此处语义不变）。
        return q.split(".")[0], []
    qn = q.replace(" ", "").upper()
    idx = _stock_basic_index()
    exact = [r for r in idx if r[2] == qn]
    if len(exact) == 1:
        return exact[0][1], []
    pre = [r for r in idx if r[2].startswith(qn) and r not in exact]
    sub = [r for r in idx if qn in r[2] and r not in exact and r not in pre]
    cands = exact + pre + sub
    out = [{"code": r[0], "code6": r[1], "name": r[3]} for r in cands[:8]]
    if len(out) == 1:
        return out[0]["code6"], []
    return None, out


def _produce_harness_state():
    """调用 scripts/harness_state.py 生成快照；失败返回 None（由调用方回退实时探测）。"""
    try:
        import importlib.util
        p = BASE / "scripts" / "harness_state.py"
        if not p.exists():
            return None
        spec = importlib.util.spec_from_file_location("_dsq_harness_state", str(p))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.build_and_write()
    except Exception:
        return None


def _harness_state_aged_out() -> bool:
    """快照是否需要重产：文件缺失/stat 失败，或 age > _HARNESS_REFRESH_MAX_AGE_SEC。"""
    try:
        mtime = HARNESS_STATE.stat().st_mtime
    except OSError:
        return True                      # 文件还没生成 ⇒ 需要生产
    return (time.time() - mtime) > _HARNESS_REFRESH_MAX_AGE_SEC


def _harness_state_refresh_loop():
    """后台刷新循环（daemon 线程本体）：**只做**「读 age → 必要时调用既有生产者」。

    约束（本路要求）：① 不阻塞服务启动（首轮先 sleep，main() 里 start 后立即返回）；
    ② 生产者失败/抛异常**只记日志**，绝不让线程或 Deck 崩；③ 不写任何其它状态
    （唯一落盘 = 生产者自己写的 output/harness_state.json；`_HARNESS_STATE_LAST_TRY`
    是进程内时间戳，供排查用，不落盘）。
    """
    while True:
        try:
            time.sleep(_HARNESS_REFRESH_POLL_SEC)
            if not _harness_state_aged_out():
                continue
            if not _HARNESS_STATE_LOCK.acquire(blocking=False):
                continue                 # 另一条路径（POST /api/harness/refresh）正在生产 ⇒ 本轮让位
            try:
                _HARNESS_STATE_LAST_TRY[0] = time.time()
                r = _produce_harness_state()
                if r is None:
                    print("[deck] harness 快照后台刷新失败：生产者返回 None"
                          "（scripts/harness_state.py 缺失或执行失败），下一轮重试", flush=True)
            finally:
                _HARNESS_STATE_LOCK.release()
        except Exception as e:           # ★任何异常都不许把后台线程（乃至 Deck）带走
            try:
                print("[deck] harness 快照后台刷新异常：%r，下一轮重试" % (e,), flush=True)
            except Exception:
                pass


def _start_live_prewarm():
    """★2026-11-29 性能（R716）：启动后**后台**预热 `/api/system_live` 的冷缓存。

    为什么：`system_live.collect()` 首次调用要跑一次 `schtasks /Query /FO CSV`（全机任务枚举，
    实测 1.7–2.6s）。若把它留给**第一个用户请求**，重启后的第一次打开门户/第一次自探测就会
    看到 4s 级的 `system_live`（改造前是 10.9s，仍然难看）。这里在 serve_forever 之后先用
    daemon 线程跑一遍 collect()：用户请求到达时直接命中缓存。
    只读、幂等、失败静默（collect 自己已有全链路 try/except），不改变任何接口语义。
    """
    if _LIVE_PREWARM_STARTED[0]:
        return None
    _LIVE_PREWARM_STARTED[0] = True

    def _warm():
        try:
            sys.path.insert(0, str(BASE / "deck"))
            # ★必须用**同一个模块名**导入（`/api/system_live` 分支用的是顶层 `import system_live`，
            #   见 1901 行附近）。若这里写成 `from deck import system_live`，会得到**第二个模块对象**
            #   ⇒ 缓存不共享，预热等于白做。
            import system_live as _sl
            _sl.collect()
        except Exception:
            pass

    _t = threading.Thread(target=_warm, name="live-cache-prewarm", daemon=True)
    _t.start()
    return _t


_LIVE_PREWARM_STARTED = [False]


def _start_harness_state_refresher():
    """★启动后台刷新线程（幂等；daemon ⇒ 不阻止退出；立即返回 ⇒ 不阻塞启动）。"""
    if _HARNESS_REFRESHER_STARTED[0]:
        return None
    t = threading.Thread(target=_harness_state_refresh_loop,
                         name="harness-state-refresher", daemon=True)
    t.start()
    _HARNESS_REFRESHER_STARTED[0] = True
    print("[deck] harness 快照后台刷新已启动：轮询 %ds / 阈值 %ds（GET /api/harness 仍为只读）"
          % (_HARNESS_REFRESH_POLL_SEC, _HARNESS_REFRESH_MAX_AGE_SEC), flush=True)
    return t


# ★2026-10-06 F-4（安全）：/api/proxy/* 反代层的**同源闸门**。
#   实测（_tmp/ctrl_audit/probe_cors.py）上游桥接对**任何 Origin** 回
#   `Access-Control-Allow-Origin: *` 并放行 OPTIONS 预检 ⇒ 本机浏览器里任意网页
#   （含 https://evil.example 上的页面）都能读走全部会话标题/预览，并能驱动 agent
#   执行指令——即「浏览器可达的本机命令执行面」。
#   上游插件 harness/home/profiles/web/plugins/dsq-quant-bridge.js 非本仓（改动会波及
#   :3080 GUI），故闸门加在 Deck 反代层：**跨源一律 403 且不回任何 CORS 头**，
#   同源（本机回环 + 已知端口）行为不变。
#   注：闸门是"浏览器侧"防线——反代链路上 Deck 自己不再下发 ACAO，跨源脚本既发不出
#   有效请求、也读不到响应；无 Origin/Referer 的本机脚本客户端（本仓探针/计划任务）
#   不受影响（浏览器发跨源请求时两者至少有其一）。
_ALLOWED_ORIGIN_PORTS = {8787, 3080}     # 8787=Deck 控制页；3080=HARNESS GUI（同机同项目）
_CORS_HDRS = ("Access-Control-Allow-Origin", "Access-Control-Allow-Methods",
              "Access-Control-Allow-Headers", "Access-Control-Allow-Credentials",
              "Access-Control-Max-Age", "Access-Control-Expose-Headers")

# ★2026-10-06 P-F-10（决策页自检）：**仅 do_POST 受理**的路由白名单。
#   为什么需要：这些路由被 GET 命中时原先落到 do_GET 尾部的「未知路由」404——
#   路由其实存在、只是方法不对，404 会把排查方向引偏（自检时 GET /api/decide 就
#   一度被当成"接口不存在"）。命中即 405 + Allow，与方法无关的未知路径仍 404。
#   注：/api/manual_update 不在此列——★2026-10-06 P-F-12 已把它的 do_GET 分支就地改成 405
#   （原 GET 即触发全域更新）；这里无需重复列举。
_POST_ONLY_PATHS = {
    "/api/harness/refresh",       # ★2026-10-06 F-7：快照"生产"入口（GET 已改为只读）
    "/api/import/install",        # 导入 skill / agent 预设
    "/api/import/sync",           # 一键补齐运行库
    "/api/subj_quant/tag",        # 录入标签
    "/api/subj_quant/veto",       # 录入否决
    "/api/subj_quant/veto/remove",  # 撤销否决
    "/api/datasource/update",     # 一键更新数据
    "/api/decide",                # 决策页审批（append）
    "/api/portfolio/sell",        # 持仓卖出
    "/api/etf_map/refresh",       # ★2026-10-06 P-F-14：ETF 映射「立即更新」（GET 只读 status）
    # ★2026-10-06 牛散链修复：牛散决策入远期池是**写接口**（控制页回复完成后自动 POST），
    #   原未列入 ⇒ `GET /api/niu/record` 落 404「未知路由」，与 /api/decide 同纪律应为 405 + Allow。
    "/api/niu/record",
}


# ★2026-10-06 F-20 RE-2：数据导出中心（#179）的**只读清单**与生产锁。
#   旧实现在 `do_GET /api/export_data` 里直接 `subprocess.run(python report/export_center.py,
#   timeout=180)` 并写盘 `output/data_export_*.xlsx` / `output/data_poster_*.html`
#   ⇒ 任何一次 GET（爬虫/检查器/误点/预取）都会生成一对新文件。实证：跑一次
#   `deck/check_ui_fields.py report` 后两个导出物 mtime 从 11:45:03.866 变成 11:45:08.440。
#   现在：GET 只回**只读清单**（纯 glob + stat，不写盘、不起子进程）；生产只走 POST
#   （同源闸门 + 服务端锁），与 F-7 `/api/harness/refresh` 同一纪律。
_EXPORT_LOCK = threading.Lock()

# ★2026-10-06 P-F-14：ETF 映射（决策页「ETF 映射」Tab 的数据源 output/etf_map.json）
#   背景：etf/etf_map.py 此前**不在任何管道/计划任务里**（全仓 grep 只有 deck 路由 + 自身），
#   只能人工跑 ⇒ 页面「数据日期」长期停在 2026-09-13（那其实是**生成时间**，行情早到 09-30）。
#   现在：① data/daily_pipeline.py 与 data/manual_update_worker.py 内嵌该步、② config/tasks.yaml
#   增 LWQuant-EtfMap（19:00 兜底）、③ 本处给页面一个「立即更新」入口（跑 3-5 分钟 ⇒
#   POST 立即返回、后台线程跑子进程，前端轮询 GET status）。
#   闸门纪律与 F-7 「/api/harness/refresh」、F-20 「/api/export_data」一致：同源校验 + 服务端锁。
_ETF_MAP_LOCK = threading.Lock()
# ★2026-11-30 880003 一键更新（通达信 7709，1-3s）——并发只允许一个，避免重复连服务器
_AVG_PRICE_UPDATE_LOCK = threading.Lock()
ETF_MAP_LOG = OUTPUT / "etf_map_refresh.log"
ETF_MAP_STATE = {"busy": False, "started_at": None, "finished_at": None,
                 "exit_code": None, "log": "", "trigger": None, "force": False}


def _etf_map_script_lock():
    """读脚本自带的单实例锁（output/etf_map.lock）：日链/兜底任务正在跑时前端能看出原因。"""
    p = OUTPUT / "etf_map.lock"
    try:
        st = p.stat()
        return {"present": True, "age_sec": round(time.time() - st.st_mtime, 1),
                "raw": p.read_text(encoding="utf-8", errors="replace").strip()[:80]}
    except Exception:
        return {"present": False}


def _etf_map_status():
    """只读：产物元信息 + 后台刷新状态 + 脚本锁。不写盘、不起子进程。"""
    out = {"ok": True}
    p = OUTPUT / "etf_map.json"
    try:
        st = p.stat()
        out.update({"exists": True, "bytes": st.st_size,
                    "mtime": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S")})
        try:
            with open(p, encoding="utf-8") as f:
                d = json.load(f)
            out["generated_at"] = d.get("generated_at")
            # ★P-F-14：data_asof 才是「数据日期」；旧产物没有该键 ⇒ 回退生成时间并标记（前端负责提示）
            if d.get("data_asof"):
                out["data_asof"] = d["data_asof"]
            else:
                out["data_asof"] = str(d.get("generated_at") or "")[:10]
                out["data_asof_is_legacy"] = True
            out["strategy_asof"] = d.get("strategy_asof")
            out["etf_asof"] = d.get("etf_asof")
        except Exception as e:
            out["parse_error"] = str(e)
    except Exception:
        out.update({"exists": False, "data_asof": None})
    st = dict(ETF_MAP_STATE)
    log = st.pop("log") or ""
    if not log and ETF_MAP_LOG.exists():
        try:
            log = ETF_MAP_LOG.read_text(encoding="utf-8", errors="replace")
        except Exception:
            log = ""
    st["log_tail"] = log[-1200:]
    out["refresh"] = st
    out["script_lock"] = _etf_map_script_lock()
    return out


def _etf_map_refresh_bg(force: bool):
    """后台跑 etf/etf_map.py（默认 --skip-if-fresh：产物数据日已最新则秒级跳过，不连网）。"""
    import subprocess as _sp_etf
    try:
        cmd = [sys.executable, "-X", "utf8", str(BASE / "etf" / "etf_map.py")]
        if not force:
            cmd.append("--skip-if-fresh")
        r = _sp_etf.run(cmd, capture_output=True, text=True, timeout=1800,
                        encoding="utf-8", errors="replace", cwd=str(BASE))
        log = (r.stdout or "").strip()
        if (r.stderr or "").strip():
            log = (log + "\n[stderr] " + r.stderr.strip()).strip()
        with _ETF_MAP_LOCK:
            ETF_MAP_STATE.update({"busy": False, "exit_code": r.returncode, "log": log,
                                  "finished_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
        try:
            ETF_MAP_LOG.write_text(log, encoding="utf-8")
        except Exception:
            pass
    except Exception as e:
        with _ETF_MAP_LOCK:
            ETF_MAP_STATE.update({"busy": False, "exit_code": -1, "log": "运行异常：%s" % e,
                                  "finished_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})


def _export_latest(pattern: str):
    import glob as _gl
    fs = [p for p in (Path(x) for x in _gl.glob(str(BASE / "output" / pattern))) if p.is_file()]
    return sorted(fs, key=lambda p: p.stat().st_mtime)


def _export_manifest(produced: bool = False, ok: bool = True, log: str = "", error: str = None) -> dict:
    """导出物清单（**只读**：只 glob + stat）——GET 与 POST 共用同一响应形状，字段含义一致。"""
    xf, pf = _export_latest("data_export_*.xlsx"), _export_latest("data_poster_*.html")

    def _at(p):
        return datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S") if p else None

    out = {
        "ok": ok,
        "produced": produced,          # 本次请求是否真的执行了导出（GET 恒 False）
        "mode": "export" if produced else "readonly",
        "excel": xf[-1].name if xf else None,
        "poster": pf[-1].name if pf else None,
        "excel_at": _at(xf[-1] if xf else None),
        "poster_at": _at(pf[-1] if pf else None),
        "n_excel": len(xf), "n_poster": len(pf),
        "log": log,
        "hint": ("导出完成，下载：/dl/<文件名>" if produced
                 else "GET 为只读：仅列出最近导出物（不生成）；**生成新导出**请 POST /api/export_data（同源）"),
    }
    if error:
        out["error"] = error
    return out


def _same_origin_ok(origin: str, referer: str) -> bool:
    """请求是否来自本机同源（127.0.0.1/localhost + 已知端口）。

    判定顺序：Origin 优先（浏览器跨源请求必带；同时带 Referer 的跨源用例由 Origin 定夺，
    真实浏览器里两者恒一致）；无 Origin 时看 Referer；两者都无 ⇒ 非浏览器上下文
    （本机脚本/探针）⇒ 放行（保持既有行为）。
    ★任何解析异常一律 **fail-closed**（返回 False）：`urlsplit` 对 `http://127.0.0.1:8787.evil.com`
      这种畸形端口不抛错，但 `u.port` 会抛 ValueError——首版没接住，异常冒到 do_GET 的
      兜底 except 变成 502 空响应（实测裸 socket 收到 0 字节）。畸形来源一律当跨源处理。
    """
    import urllib.parse as _up
    src = str(origin or "").strip() or str(referer or "").strip()
    if not src:
        return True
    if src == "null":        # 沙箱 iframe / file:// 页面（跨源语义）
        return False
    try:
        u = _up.urlsplit(src)
        if u.scheme.lower() != "http":      # 本服务只监听明文 HTTP：https://127.0.0.1:8787 不是同源
            return False
        if u.hostname not in ("127.0.0.1", "localhost", "::1"):
            return False
        port = u.port                       # ← 非数字端口在此抛 ValueError（下面接住）
    except Exception:
        return False
    return (port or 80) in _ALLOWED_ORIGIN_PORTS


# ★2026-10-06 F-16①②（控制页自检收尾）：反代层两处**客户端错误**语义修正。
#   ① 畸形 JSON：原实现把 `_read_json()` 的解析异常一并吞进 `except Exception` ⇒ 502
#      （"proxy: Expecting property name…"），把**客户端**错误报成**网关**故障，
#      前端与排查者会误以为 :3080 挂了。上游桥接自己对坏 JSON 是 400 `bad json`。
#   ② lock/unlock 无存在性校验：上游 `mgmtRoute('/quant/lock'|'/quant/unlock')` 只判
#      `if (!sid)`，拿到任意字符串就 `saveUnlocked()` 重写解锁名单 ⇒ 幽灵 id 落盘。
#      闸门加在 Deck 反代层（**无需 harness 重载即生效**）：先向桥接查面板名单，
#      不存在 ⇒ 404 且**不转发**；查不到名单 ⇒ 不误拦，按原样转发并记日志。
_UPSTREAM_SESSIONS_URL = "http://127.0.0.1:3080/quant/sessions"
_PROXY_SESSION_CHECK_PATHS = ("/api/proxy/quant/lock", "/api/proxy/quant/unlock")


def _upstream_session_ids(timeout: float = 6.0):
    """向桥接查「面板已知会话 id 集合」。

    返回 `(ids, why)`：
      - `ids = set(...)` —— 查到了（**空集也算查到**：名单为空就是"确实没有"）；
      - `ids = None`     —— **查不到**（:3080 不可达 / 非 JSON / 形状不对）⇒ 调用方不得误拦。
    """
    import urllib.request as _ur
    try:
        with _ur.urlopen(_UPSTREAM_SESSIONS_URL, timeout=timeout) as _r:
            _raw = _r.read()
    except Exception as e:                      # noqa: BLE001 —— 查不到 ≠ 会话不存在
        return None, "upstream unreachable: " + type(e).__name__ + ": " + str(e)[:160]
    try:
        _obj = json.loads(_raw.decode("utf-8"))
    except Exception as e:                      # noqa: BLE001
        return None, "upstream not json: " + str(e)[:160]
    _sess = _obj.get("sessions") if isinstance(_obj, dict) else None
    if not isinstance(_sess, list):
        return None, "upstream shape unexpected（无 sessions 数组）"
    return {str(s.get("id")) for s in _sess if isinstance(s, dict) and s.get("id")}, "ok"


def _panel_listed_ids(fname: str) -> set:
    """读桥接的面板名单文件（`$DSH_HOME/quantapi_archived.json|quantapi_unlocked.json`）。

    ★为什么校验不只认 `/quant/sessions`：**已隐藏**会话会被 `if (archivedIds[id]) continue`
      从该列表剔除，而 `/quant/unlock` 的既有语义之一正是「把隐藏会话捞回来」
      （`delete archivedIds[sid]` + 解锁）。只认列表会把这条既有出路误判成 404 ⇒
      额外把两个名单文件里出现过的 id 也算"面板已知"。读不到 ⇒ 返回空集（fail-open）。
    """
    try:
        d = json.loads((_dsh_home() / fname).read_text(encoding="utf-8"))
        return {str(x) for x in (d.get("ids") or [])}
    except Exception:                           # noqa: BLE001
        return set()


def _proxy_session_exists(sid: str):
    """反代层前置校验：`sid` 是否面板已知会话。True / False / None（查不到名单，不表态）。"""
    ids, why = _upstream_session_ids()
    if ids is None:
        print("[deck] lock/unlock 前置校验跳过（%s）⇒ 按原样转发" % why, flush=True)
        return None
    if sid in ids:
        return True
    for _f in ("quantapi_archived.json", "quantapi_unlocked.json"):
        if sid in _panel_listed_ids(_f):
            return True
    return False


def _kernel_info() -> dict:
    """当前应使用的 DSH 内核（桌面 app.asar 优先 / 随包回退）。失败返回 {}。"""
    try:
        import sys as _sys
        _sys.path.insert(0, str(BASE / "scripts"))
        import harness_kernel as _hk
        return _hk.kernel_info()
    except Exception:
        return {}


def _probe_harness_snapshot() -> dict:
    """快照生产者不可用时的**只读**兜底：实时探测 :3080，绝不写文件/起子进程。

    （原实现把这段逻辑内联在 GET /api/harness 里，与"GET 有副作用"混在一起，
    2026-10-06 F-7 拆出来，保证 GET 全程只读。）"""
    out = {"harness": {"online": False, "name": "DeepSeek HARNESS", "rev": "",
                       "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")},
           "agent": {}, "goal": {}, "rounds": [], "links": {"docs": []},
           "snapshot_source": "probe"}
    import socket as _sock
    try:
        with _sock.create_connection(("127.0.0.1", 3080), timeout=1.5):
            out["harness"]["online"] = True
    except Exception:
        out["harness"]["online"] = False
    # 2026-09-15：「端口有人监听」不等于本项目 HARNESS 就绪：DSh Desktop / 默认
    #   DSH_HOME 的实例也会占 :3080，但没有桥接插件，控制台会话/命令/过程流会全部 404。
    _bridge = False
    if out["harness"]["online"]:
        try:
            import urllib.request as _ur
            with _ur.urlopen("http://127.0.0.1:3080/quant/agents", timeout=2.5) as _br:
                _bridge = 200 <= int(getattr(_br, "status", _br.getcode()) or 0) < 300
        except Exception:
            _bridge = False
    out["harness"]["bridge"] = _bridge
    if out["harness"]["online"] and not _bridge:
        out["note"] = ("HARNESS :3080 有进程监听，但桥接插件 /quant/agents 不可用："
                       "多为错误 DSH_HOME / 非本项目实例占用端口，控制台对话不可用；"
                       "请运行 launcher.py 或 restart_harness.ps1 让本项目 HARNESS 接管 :3080。")
    _ki = _kernel_info()
    if _ki:
        out["harness"]["rev"] = _ki.get("version") or ""
        out["harness"]["kernel_mode"] = _ki.get("mode") or ""
        out["harness"]["kernel_source"] = _ki.get("source") or ""
        out["harness"]["kernel_shared"] = bool(_ki.get("shared"))
        out["harness"]["kernel_compat"] = _ki.get("compat") or "unknown"
    out["note"] = ("快照文件 output/harness_state.json 缺失或不可解析；当前显示 :3080 实时探测状态。"
                   "刷新快照：python scripts/harness_state.py（或 POST /api/harness/refresh，限同源）。")
    return out


def _empty_harness_body(note: str) -> dict:
    """结构化空态：**键一定齐全**（页面读 harness.*/agent.*/goal.*/rounds/links），
    且带 `available:false` + `stale:true` 表明"没有现存快照"，不会是 500。"""
    out = _probe_harness_snapshot()
    out["available"] = False
    out["stale"] = True
    out["age"] = None
    out["snapshot_at"] = None
    out["note"] = note
    return out


def _json_safe(o):
    """★2026-08-13 #326：全局清洗 NaN/Infinity → None（序列化兜底）。
    factor_corr 矩阵含 NaN，Python json.dumps 默认输出非法字面量 `NaN`，
    前端浏览器 JSON.parse 抛 SyntaxError → 整个接口加载失败。
    所有 /api/live 响应统一走这里清洗，杜绝非法 JSON。"""
    import math
    if isinstance(o, float):
        return None if (math.isnan(o) or math.isinf(o)) else o
    if isinstance(o, dict):
        return {k: _json_safe(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_json_safe(v) for v in o]
    return o


def _latest_page(*patterns: str, fallback: str = "") -> Path:
    """★#269 页面路由统一取数：多前缀 glob 合并取 mtime 最新（生成器输出名与路由名可能脱节——
    S10-S11 短路由改造遗留：/factors 路由读 factors_dash_* 但生成器输出 dashboard_factors_* →
    用户看到旧版）。任一 pattern 匹配即取最新；无匹配回退固定名 fallback。

    ★2026-09-25 修复：**固定名页也参与 mtime 比选**。原实现（以及各路由里手写的那套
    `files[-1] if files else <基名>`）只要存在任一 `*_<时间戳>.html` 归档，就**无条件**用归档，
    于是「直接改基名页」在运行期完全不生效——归档是旧副本，用户在页面上永远看不到改动
    （本轮给 dashboard_factors.html / dashboard_history.html 加 live overlay 时踩到）。
    现按「谁新用谁」比较，与本文档首句的 mtime 原则一致；生成器写新归档时行为不变。
    """
    import glob as _glob
    fs = []
    for pat in patterns:
        fs += [Path(p) for p in _glob.glob(str(BASE / "deck" / pat))]
    if fallback:
        _fb = BASE / "deck" / fallback
        if _fb.exists():
            fs.append(_fb)
    if fs:
        # ·★2026-10-07 R16：**mtime 相同时按文件名里的生成时间戳决胜**。
        #   为什么必须加这一手：本机一次备份还原把 `deck/` 下同前缀的多个快照
        #   mtime **全部拍平成同一秒**（实测 dashboard_research_lib / dynamic / actions /
        #   factors / history 五个前缀都是），于是 `max(mtime)` 退化成「glob 枚举顺序」，
        #   结果**一直在服务旧快照**：
        #     /dashboard_research_lib.html 服务 `…_20260813_074059`（08-13），
        #       而磁盘上有更新的 `…_20260814_021427`；
        #     /dashboard_dynamic.html 服务 `…_20260813`（**11,970 B**），
        #       而 08-14 版是 **117,266 B**（差 10 倍内容）。
        #   生成器写出的文件名自带 `_YYYYMMDD_HHMMSS` ⇒ 它才是**权威次序**；
        #   基名（无时间戳）排最低，mtime 只作为第一判据保留。
        import re as _re16

        def _gen_stamp(_p: Path) -> str:
            _m = _re16.search(r"_(\d{8})_(\d{6})\.html$", _p.name)
            return (_m.group(1) + _m.group(2)) if _m else "0"

        return max(fs, key=lambda x: (x.stat().st_mtime, _gen_stamp(x)))
    # ★2026-09-25 相对路径治理：原无 fallback 时返回 Path("")＝相对 CWD 的 "."，
    #   调用方 `p.read_bytes() if p.exists() else ...` 会因 "." 存在而对目录 read_bytes → 未捕获异常。
    #   改为一个必然不存在的绝对占位路径（调用方正常走「页面缺失」分支）。
    return BASE / "deck" / fallback if fallback else BASE / "deck" / "__no_such_page__"


def _latest_decisions() -> Path:
    """★2026-08-11 写保护免疫：deck_decisions 改时间戳文件名（同文件多次写被锁），
    读最新 deck_decisions_*.json；无则返回固定名（不存在时前端得 []）"""
    import glob as _g
    fs = sorted([Path(p) for p in _g.glob(str(LOGS / "deck_decisions_*.json"))],
                key=lambda x: x.stat().st_mtime)
    return fs[-1] if fs else DECISIONS

def _undo_plan(hist, code, date=None):
    """★2026-10-06 P-F-11（决策页自检观察项 O-5 收敛）：撤回的范围与联动判定（纯函数）。

    背景：/api/decide 的 undo 原实现删该 code **全部**记录；而决策账本是 append 账本，
    同一 code 可跨日多次买入（实测 002595.SZ 2026-09-14 / 2026-09-16 各一条）。
    P-F-4 让卡片按「决策日 >= 数据日」判重后，同 code 跨日再审批成为正常用法 ⇒
    在新卡片上点「撤回」会连带删掉历史记录，并把远期池 decided 标记/未成交持仓一起回退。

    形参 hist=决策记录列表；code=股票代码；date='YYYY-MM-DD' 或 None。
    返回 (new_hist, removed, kept, drop_mark)：
      · date 为空 → 删该 code 全部记录（**保持历史行为**，缺 date 的旧调用点/老页面不变）
      · date 有值 → 仅删该 code 该日记录（date 缺失的旧记录不动：宁可少删，不多删）
      · kept      = 过滤后该 code 剩余记录数（前端据此提示"保留 N 条历史"）
      · drop_mark = True 才允许清远期池 decided / 回退未成交持仓（尚有记录时不得回退）
    """
    date = str(date).strip() if date else None   # 防御：空白串等同未传（保持旧行为）
    if not date:
        new_hist = [r for r in hist if r.get("code") != code]
    else:
        new_hist = [r for r in hist
                    if not (r.get("code") == code and str(r.get("date") or "") == date)]
    kept = sum(1 for r in new_hist if r.get("code") == code)
    return new_hist, len(hist) - len(new_hist), kept, kept == 0


PORT = 8787

# ★执行层写操作路由（懒加载）。导入失败时退化为空表——不影响其他路由可用。
_EXEC_WRITE_ROUTES = None


def _get_exec_write_routes():
    """取执行层写操作路由表 {path: handler}。首次调用时导入。

    fail-closed：导入失败就返回空表（这些路径会被当成未知路由 → 404），
    绝不因为"导入失败"而放行任何写操作。
    """
    global _EXEC_WRITE_ROUTES
    if _EXEC_WRITE_ROUTES is None:
        try:
            # ★2026-09-25：BASE 已在模块顶部统一插入 sys.path，此处重复插入已清理。
            from execution import write_api as _w
            _EXEC_WRITE_ROUTES = dict(_w.ROUTES)
        except Exception:
            import traceback as _tb
            _tb.print_exc()
            _EXEC_WRITE_ROUTES = {}
    return _EXEC_WRITE_ROUTES


def _latest_pool_path() -> Path:
    """最新含 pitch 候选的机会池（外包 #6 补：scan.py 现输出时间戳文件名，
    且普通扫描 pitch=[]；固定名 opportunity_pool.json 可能落后 1-2 天 →
    Deck 卡片须与 pitch_v2 证据同源。无候选池时回退固定名文件。）

    ★性能：按 mtime 倒序「惰性解析」——读到第一个 pitch 非空的即返回。
    原实现无条件解析全部时间戳池（13 个文件 / ~30MB），每次 /api/pool 请求
    约 0.5s；改为倒序即停后通常只解析 1 个文件（~15-40ms）。
    结果完全等价：仍是「最新的、且 pitch 非空」的那个文件。"""
    try:
        cands = sorted(LOGS.glob("opp_pool_*.json"),
                       key=lambda x: x.stat().st_mtime, reverse=True)
    except Exception:
        cands = []
    for f in cands:
        try:
            if json.loads(f.read_text(encoding="utf-8")).get("pitch"):
                return f
        except Exception:
            continue
    return LOGS / "opportunity_pool.json"


# ★2026-09-14 资产安装态（Skill / Agent 预设）——控制页「+」导入弹层的唯一数据源。
#   旧实现把「已安装」记在前端 JS 内存（installedMap），页面刷新/重连即丢 →
#   弹层又满屏「导入」，用户以为每次重连都要重导一遍。
#   改为服务端按磁盘实测三态：installed（与 assets 完全一致）/ outdated（资产已更新）/ missing。
ASSET_KINDS = {"skill": "skills", "preset": "presets"}


def _dsh_home() -> Path:
    """运行库根：DSH_HOME 环境变量 > 随包 harness/home（不硬编码本机路径）。"""
    return Path(os.environ.get("DSH_HOME", str(BASE / "harness" / "home")))


def _asset_src(typ: str, name: str) -> Path:
    return BASE / "assets" / ASSET_KINDS.get(typ, "skills") / name


def _asset_dst(typ: str, name: str) -> Path:
    return _dsh_home() / ("skills" if typ == "skill" else ".agent-presets") / name


def _manifest(root: Path) -> dict:
    """目录清单 {相对路径: (字节数, mtime 秒)}。

    copytree(copy2) 会保留 mtime，因此与源清单一致即「已安装」；
    不一致最多导致重导一次（覆盖式安装幂等，无副作用）。"""
    out = {}
    try:
        for p in sorted(root.rglob("*")):
            if p.is_file():
                st = p.stat()
                out[p.relative_to(root).as_posix()] = (st.st_size, int(st.st_mtime))
    except Exception:
        pass
    return out


def _asset_state(typ: str, name: str) -> str:
    dst = _asset_dst(typ, name)
    if not dst.is_dir():
        return "missing"
    return "installed" if _manifest(_asset_src(typ, name)) == _manifest(dst) else "outdated"


def _install_asset(typ: str, name: str) -> dict:
    """assets → 运行库（覆盖式，幂等）；返回 {ok, type, name, target, files} 或 {ok: False, error}。"""
    import shutil as _sh
    if typ not in ASSET_KINDS or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", str(name or "")):
        return {"ok": False, "error": "type 需为 skill/preset，name 需为小写字母数字连字符"}
    src = _asset_src(typ, name)
    if not src.is_dir():
        return {"ok": False, "error": "assets 中不存在 " + str(name)}
    dst = _asset_dst(typ, name)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        _sh.rmtree(dst)
    _sh.copytree(src, dst)
    return {"ok": True, "type": typ, "name": name, "target": str(dst), "files": len(_manifest(dst))}


def _asset_rows(typ: str):
    """资产行（含实测安装态）→ (rows, stats)。供 /api/assets/list 与 /api/import/sync 共用。"""
    root = BASE / "assets" / ASSET_KINDS[typ]
    key = "description:" if typ == "skill" else "name:"
    meta_name = "SKILL.md" if typ == "skill" else "preset.yml"
    rows, stats = [], {"installed": 0, "outdated": 0, "missing": 0}
    if root.is_dir():
        for sub in sorted(root.iterdir()):
            if not sub.is_dir():
                continue
            desc = ""
            try:
                for ln in (sub / meta_name).read_text(encoding="utf-8", errors="replace").splitlines():
                    if ln.startswith(key):
                        desc = ln.split(":", 1)[1].strip().strip('"').strip("'")[:120]
                        break
            except Exception:
                pass
            st = _asset_state(typ, sub.name)
            stats[st] = stats.get(st, 0) + 1
            rows.append({"name": sub.name, "desc": desc, "state": st, "installed": st == "installed",
                         "target": str(_asset_dst(typ, sub.name))})
    return rows, stats


# ★2026-10-03 大佬评审团（66 位投资人）——配置驱动，deck_server 只做「读取 + 分发」，零硬编码名单。
#   配置：config/panel_investors.yaml（缺失自动回退同名 .yaml.example，故开源包缺配置也能跑）
#   数据：<运行库技能根>/uzi-investor-panel/references/{investors_66,rules_by_investor,seats_23}.yaml
#   接口：/api/panel/investors · /api/panel/rules?investor_id= · /api/panel/seats · /api/ui/menu
#   页面：/panel → ui_v2/pages/panel.html（全部数据经 LW.api 拉取，前端零硬编码）
PANEL_CFG_NAME = "panel_investors.yaml"
MENU_CFG_NAME = "ui_menu.yaml"
PANEL_SKILL_DIR = "uzi-investor-panel"
# 缺配置时的兜底分组显示（显示名/配色都可由 config/panel_investors.yaml 覆盖）
PANEL_DEFAULT_GROUPS = {
    "A": ("经典价值派", "#6ea8fe"), "B": ("成长投资派", "#4ade80"),
    "C": ("宏观对冲派", "#fbbf24"), "D": ("技术趋势派", "#38bdf8"),
    "E": ("中国价投派", "#f472b6"), "F": ("A股游资派", "#f87171"),
    "G": ("量化系统派", "#a78bfa"), "H": ("科技领袖派", "#22d3ee"),
    "I": ("AI卡位猎手", "#fb923c"),
}
# 菜单兜底（与 ui_v2/components/sidebar.js 内置默认一致：配置文件缺失/接口异常都不白屏）
#   ★2026-10-03 菜单扁平化：原「更多」二级分组取消，4 项全部提升为一级菜单（order 110~140），
#     一级共 15 项 → 前端两列网格排布；`more` 保留为空列表（接口字段不消失，旧前端不白屏）。
MENU_DEFAULT = {
    "main": [{"id": "portal", "label": "门户", "icon": "home", "url": "/", "order": 10},
             {"id": "market", "label": "大盘", "icon": "market", "url": "/market", "order": 20},
             {"id": "moneyflow", "label": "资金", "icon": "flow", "url": "/moneyflow", "order": 30},
             {"id": "control", "label": "控制", "icon": "cpu", "url": "/control", "order": 40},
             {"id": "pitch", "label": "决策", "icon": "target", "url": "/pitch", "order": 50},
             {"id": "holdings", "label": "持仓", "icon": "bar", "url": "/holdings", "order": 60},
             {"id": "execution", "label": "执行", "icon": "bolt", "url": "/execution", "order": 70},
             {"id": "tdx", "label": "通达信", "icon": "bolt", "url": "/tdx", "order": 78},
             {"id": "em", "label": "东方财富", "icon": "chart", "url": "/em", "order": 79},
             # ★2026-10-03 盘中监控（monitor/）：操作计划多情景预案 + 全市场异动 + 预警流水
             {"id": "monitor", "label": "监控", "icon": "alert", "url": "/monitor", "order": 75},
             {"id": "factors", "label": "因子", "icon": "molecule", "url": "/factors", "order": 80},
             # ★2026-10-04 因子工厂（factors/factory/，AlphaGPT 蒸馏的公式挖掘产线）
             {"id": "factory", "label": "工厂", "icon": "factory", "url": "/factory", "order": 85},
             {"id": "backtest", "label": "回测", "icon": "chart", "url": "/backtest", "order": 90},
             {"id": "pitchtrack", "label": "远期", "icon": "funnel", "url": "/pitchtrack", "order": 100},
             # ★2026-10-03 原「更多」分组项 → 一级菜单
             {"id": "panel", "label": "大佬", "icon": "users", "url": "/panel", "order": 110},
             {"id": "report", "label": "日报", "icon": "doc", "url": "/report", "order": 120},
             {"id": "data", "label": "数据", "icon": "db", "url": "/data", "order": 130},
             {"id": "help", "label": "说明", "icon": "help", "url": "/help", "order": 140}],
    "more": [],
}
# ★2026-10-03 二级菜单并入一级菜单时给 `more` 组项的 order 偏移：
#   保证 more 的组内序号（10/20/…）不会插进 main 的 10~100 之间，而是排在一级菜单之后。
MENU_MORE_ORDER_OFFSET = 1000
_PANEL_CACHE = {"ts": 0.0, "data": None}
_PANEL_TTL = 60.0            # 配置/数据文件改动后最多 60s 生效（页面刷新即可见）
_PANEL_LOCK = threading.Lock()


def _cfg_path(name: str):
    """config/<name> 优先；缺失回退 config/<name>.example（升级包只随包发 .example）。"""
    p = BASE / "config" / name
    if p.is_file():
        return p
    q = BASE / "config" / (name + ".example")
    return q if q.is_file() else None


def _cfg_yaml(name: str):
    """读 config YAML → (dict, err)。缺失/无 pyyaml/语法错都只降级，不抛异常。"""
    p = _cfg_path(name)
    if not p:
        return {}, "config/%s（含 .example）不存在" % name
    try:
        import yaml
    except Exception as e:      # 极端环境未装 pyyaml：不致命，走内置兜底
        return {}, "pyyaml 未安装（%s）" % str(e)[:60]
    try:
        d = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        return (d if isinstance(d, dict) else {}), ""
    except Exception as e:
        return {}, "解析 %s 失败：%s" % (p.name, str(e)[:120])


def _panel_skill_roots():
    """技能数据文件根（按优先级）：运行库（DSH_HOME/skills）→ 随包 harness/home/skills。"""
    return [_dsh_home() / "skills" / PANEL_SKILL_DIR,
            BASE / "harness" / "home" / "skills" / PANEL_SKILL_DIR]


def _panel_read_yaml(rel: str):
    """读技能数据文件 → (data, err, path)。"""
    for root in _panel_skill_roots():
        f = root / rel
        if f.is_file():
            try:
                import yaml
                return (yaml.safe_load(f.read_text(encoding="utf-8")) or {}), "", f
            except Exception as e:
                return None, "解析 %s 失败：%s" % (f.name, str(e)[:120]), f
    return None, "技能数据文件缺失：" + rel, None


def _panel_build():
    """组装评审团数据。配置/数据任一缺失都只降级（warnings 回报），不抛异常。"""
    cfg, cfg_err = _cfg_yaml(PANEL_CFG_NAME)
    warns = [cfg_err] if cfg_err else []
    assets = cfg.get("assets") if isinstance(cfg.get("assets"), dict) else {}
    inv_rel = str(assets.get("investors_file") or "references/investors_66.yaml")
    rules_rel = str(assets.get("rules_file") or "references/rules_by_investor.yaml")
    seats_rel = str(assets.get("seats_file") or "references/seats_23.yaml")

    inv_doc, err, _p = _panel_read_yaml(inv_rel)
    if err:
        return {"ok": False, "error": err, "warnings": warns}
    rules_doc, err_r, _p = _panel_read_yaml(rules_rel)
    if err_r:
        warns.append(err_r); rules_doc = {}
    seats_doc, err_s, _p = _panel_read_yaml(seats_rel)
    if err_s:
        warns.append(err_s); seats_doc = {}

    base_rows = inv_doc.get("investors") if isinstance(inv_doc.get("investors"), list) else []
    rules_map = rules_doc.get("rules") if isinstance(rules_doc.get("rules"), dict) else {}
    seat_rows = seats_doc.get("seats") if isinstance(seats_doc.get("seats"), list) else []

    cfg_groups = cfg.get("groups") if isinstance(cfg.get("groups"), dict) else {}
    g_meta = {}
    for i, (gid, gv) in enumerate(cfg_groups.items()):
        gv = gv if isinstance(gv, dict) else {}
        dname, dcolor = PANEL_DEFAULT_GROUPS.get(str(gid), (str(gid), "#8b8b93"))
        g_meta[str(gid)] = {"name": gv.get("name") or dname,
                            "color": gv.get("color") or dcolor,
                            "order": gv.get("order", i)}
    overrides = cfg.get("overrides") if isinstance(cfg.get("overrides"), dict) else {}
    page = cfg.get("page") if isinstance(cfg.get("page"), dict) else {}
    show_fields = page.get("show_fields", True) is not False
    show_rules = page.get("show_rule_count", True) is not False

    investors, hidden = [], 0
    for idx, row in enumerate(base_rows):
        if not isinstance(row, dict):
            continue
        iid = str(row.get("id") or "").strip()
        if not iid:
            continue
        ov = overrides.get(iid) if isinstance(overrides.get(iid), dict) else {}
        if ov.get("enabled") is False:
            hidden += 1
            continue
        gid = str(row.get("group") or "")
        rc = rules_map.get(iid) if isinstance(rules_map.get(iid), dict) else {}
        investors.append({
            "id": iid,
            "name": str(row.get("name") or iid),
            "en": str(row.get("en") or ""),
            "group": gid,
            "school": str(row.get("school") or g_meta.get(gid, {}).get("name") or ""),
            "fields": [str(x) for x in (row.get("fields") or [])] if show_fields else [],
            "source": str(row.get("source") or ""),
            "rules_count": int(rc.get("count") or 0) if show_rules else 0,
            "order": ov.get("order", idx),
            "tag": str(ov.get("tag") or ""),
            "note": str(ov.get("note") or ""),
        })

    seen_order = {}
    for it in investors:
        if it["group"] not in seen_order:
            seen_order[it["group"]] = len(seen_order)
    groups = []
    for gid in sorted(seen_order, key=lambda g: (g_meta.get(g, {}).get("order", 100 + seen_order[g]), seen_order[g])):
        gm = g_meta.get(gid) or {}
        dname, dcolor = PANEL_DEFAULT_GROUPS.get(gid, (gid, "#8b8b93"))   # 配置缺该组 → 内置兜底名/色
        rows = sorted([x for x in investors if x["group"] == gid], key=lambda x: (x["order"], x["name"]))
        groups.append({"id": gid,
                       "name": gm.get("name") or next((x["school"] for x in rows if x["school"]), dname),
                       "color": gm.get("color") or dcolor,
                       "count": len(rows),
                       "investors": rows})

    return {"ok": True,
            "meta": cfg.get("meta") if isinstance(cfg.get("meta"), dict) else {},
            "page": page,
            "groups": groups,
            "seats": seat_rows,
            "stats": {"total": len(investors), "hidden": hidden, "groups": len(groups),
                      "rules_total": sum(int(v.get("count") or 0)
                                         for v in rules_map.values() if isinstance(v, dict)),
                      "seats": len(seat_rows)},
            "source": {"config": str(_cfg_path(PANEL_CFG_NAME) or ""),
                       "roots": [str(p) for p in _panel_skill_roots()]},
            "warnings": warns}


def _panel_data():
    """60s 缓存（配置改动刷新页面即可见；高频轮询不重复读盘）。"""
    with _PANEL_LOCK:
        now = time.time()
        if _PANEL_CACHE["data"] is not None and (now - _PANEL_CACHE["ts"]) < _PANEL_TTL:
            return _PANEL_CACHE["data"]
        d = _panel_build()
        _PANEL_CACHE["data"], _PANEL_CACHE["ts"] = d, now
        return d


def _panel_rules(investor_id: str):
    """某位评委的量化规则（?investor_id=xxx，支持逗号分隔；不带则只回索引，避免整包下发）。"""
    cfg, _e = _cfg_yaml(PANEL_CFG_NAME)
    assets = cfg.get("assets") if isinstance(cfg.get("assets"), dict) else {}
    rel = str(assets.get("rules_file") or "references/rules_by_investor.yaml")
    doc, err, path = _panel_read_yaml(rel)
    if err:
        return {"ok": False, "error": err}
    rm = doc.get("rules") if isinstance(doc.get("rules"), dict) else {}
    want = [x.strip() for x in str(investor_id or "").split(",") if x.strip()]
    if not want:
        return {"ok": True, "index": {k: (v.get("count") if isinstance(v, dict) else 0) for k, v in rm.items()},
                "total": len(rm), "file": path.name if path else ""}
    items, missing = [], []
    for iid in want:
        v = rm.get(iid)
        if not isinstance(v, dict):
            missing.append(iid); continue
        items.append({"investor_id": iid, "count": int(v.get("count") or 0),
                      "rules": v.get("rules") or []})
    return {"ok": True, "total": len(rm), "file": path.name if path else "",
            "items": items, "missing": missing}


def _ui_menu():
    """侧边栏菜单（config/ui_menu.yaml 驱动）+ 评审团页菜单项合并；缺配置走内置兜底。

    ★2026-10-03 扁平化：不再下发二级分组 —— `more` 里的项以 order+1000 并入 `main`
    （排在一级菜单之后），返回体仍保留 `more` 键（恒为空列表）以免旧前端读到缺字段。
    `more_label` / `more_default_open` 仅作兼容回显，前端已不再据此渲染折叠组。"""
    cfg, warn = _cfg_yaml(MENU_CFG_NAME)
    menu = cfg.get("menu") if isinstance(cfg.get("menu"), dict) else {}
    main = list(menu.get("main")) if isinstance(menu.get("main"), list) else []
    more = list(menu.get("more")) if isinstance(menu.get("more"), list) else []
    if not main and not more:
        main, more = list(MENU_DEFAULT["main"]), list(MENU_DEFAULT["more"])
    panel_cfg, _e = _cfg_yaml(PANEL_CFG_NAME)
    pm = panel_cfg.get("page", {}).get("menu") if isinstance(panel_cfg.get("page"), dict) else {}
    if isinstance(pm, dict) and pm.get("id"):
        ids = {str(x.get("id")) for x in (main + more) if isinstance(x, dict)}
        if str(pm.get("id")) not in ids:
            (more if str(pm.get("group") or "more") == "more" else main).append(pm)

    def clean(rows):
        out = []
        for i, r in enumerate(rows or []):
            if not isinstance(r, dict) or r.get("enabled") is False or not r.get("id"):
                continue
            out.append({"id": str(r.get("id")), "label": str(r.get("label") or r.get("id")),
                        "icon": str(r.get("icon") or ""), "url": str(r.get("url") or "#"),
                        "order": r.get("order", (i + 1) * 10)})
        out.sort(key=lambda x: (x["order"], x["label"]))
        return out

    main_r, more_r = clean(main), clean(more)
    # ★2026-10-03 二级 → 一级：`more` 组项并入 main（order 偏移后仍按原组内顺序排在末尾）
    for i, r in enumerate(more_r):
        try:
            r["order"] = MENU_MORE_ORDER_OFFSET + float(r.get("order", (i + 1) * 10))
        except (TypeError, ValueError):
            r["order"] = MENU_MORE_ORDER_OFFSET + (i + 1) * 10
    if more_r:
        main_r.extend(more_r)
        main_r.sort(key=lambda x: (x["order"], x["label"]))

    return {"ok": True, "more_label": str(cfg.get("more_label") or "更多"),
            "more_default_open": bool(cfg.get("more_default_open", False)),
            "menu": {"main": main_r, "more": []},
            "warning": warn}


# API 路由 → 文件（相对路径；不存在的返回 {"error": "..."}）
ROUTES = {
    "/api/pool": LOGS / "opportunity_pool.json",
    "/api/risk": LOGS / "stock_risk_map_v2.json",   # ★2026-08-10 审计修复：主程序 08-09 起输出切 v2（5202 只全市场），v1(1767 只)已过时
    "/api/beneish": LOGS / "beneish_report.json",
    "/api/winrates": LOGS / "opportunity_winrates.json",
    "/api/decisions": DECISIONS,
    "/api/regime": OUTPUT / "dynamic_regime.json",    "/api/signal": OUTPUT / "daily_signal.json",
    "/api/audit": REPORT / "data_audit_report.json",    "/api/sim": LOGS / "sim_tracks.json",
    "/api/pitch_v2": LOGS / "pitch_v2.json",
    # ★2026-09-25 移除死路由 /api/pool_hist → logs/opportunity_pool_hist.json：
    #   全库无生产者（无任何脚本写该文件）、全站无消费者（grep 覆盖 deck/*.js|*.html、
    #   ui_v2/、harness/plugins/dsq-quant-bridge，零命中），文件恒不存在 → 该路由恒 404。
    #   机会池历史由 /api/pitch_track（pitch_track_pool*.json，真实产出）承担。
    "/api/pitch_track": LOGS / "pitch_track_pool.json",   # ★2026-08-10 历史 Pitch 远期收益池
    "/api/timing": OUTPUT / "timing_system.json",          # ★2026-08-11 新择时系统（适合买入/谨慎/不适合）
    "/api/take_profit": LOGS / "take_profit_signals.json", # ★2026-08-11 止盈引擎（持仓止盈状态）
    "/api/etf_map": OUTPUT / "etf_map.json",               # ★2026-08-15 ETF 映射（配置类：策略暴露→ETF 相关性+pitch+权重）
}

# ★2026-08-09 安全层同名文件二次写被锁 → 产出方全部改时间戳文件名；
#   静态 ROUTES 找不到时，回退 glob 取最新同前缀文件（如 pitch_v2_20260809_234012.json）
ROUTE_GLOB = {
    "/api/pitch_v2": "pitch_v2_*.json",
    "/api/risk": "stock_risk_map*.json",
    "/api/beneish": "beneish_report*.json",
    # ★2026-09-13 修正：产出方（factors/opportunities/backtest_winrate.py）写的是
    #   opportunity_winrates.json；原 glob 写 opp_winrates_*.json 前缀不匹配 → 即使回测跑完也找不到。
    "/api/winrates": "opportunity_winrates*.json",
    "/api/sim": "sim_tracks*.json",
    "/api/pitch_track": "pitch_track_pool_*.json",   # ★2026-08-10 历史 Pitch 远期收益池
    "/api/timing": "timing_system_*.json",           # ★2026-08-11 新择时系统（时间戳版 glob）
    "/api/take_profit": "take_profit_signals_*.json",# ★2026-08-11 止盈引擎（时间戳版 glob）
    "/api/signal": "daily_signal_*.json",            # ★2026-08-10 时间戳版 glob（固定名被锁）
    "/api/audit": "data_audit_report_*.json",        # ★2026-08-10 时间戳版 glob
    "/api/decisions": "deck_decisions_*.json",       # ★2026-08-11 审批记录时间戳版（写保护免疫）
    "/api/regime": "dynamic_regime*.json",           # ★#144 月度择时档（原固定名，防被锁残留/产出改名）
}


def _resolve_route(path: str) -> Path:
    """★2026-08-09 v2 逻辑：有 ROUTE_GLOB 的路径**优先 glob 最新**（产出方全部改时间戳文件名，
    固定名可能是旧内容/被锁残留）；无 glob 规则时用 ROUTES 静态路径"""
    f = ROUTES.get(path)
    if f is None:
        return None
    pat = ROUTE_GLOB.get(path)
    if pat:
        # ★排除测试/归档文件（test/done/calib 等），取真实产出最新
        # ★2026-08-12 百轮后#124：改 mtime 排序（文件名 ASCII 排序会被 _v2 后缀干扰）
        matches = [m for m in sorted(LOGS.glob(pat), key=lambda x: x.stat().st_mtime)
                   if not any(t in m.name for t in ("test", "done", "calib", "_old"))]
        # ★2026-10-04 修（C3/MEDIUM-7：/api/audit 恒 404）：原实现只搜 logs/，再对 output/ 做特例兜底，
        #   **report/ 下的时间戳产出永远搜不到** ⇒ 静态路径 REPORT/data_audit_report.json 不存在即 404，
        #   尽管 report/data_audit_report_*.json 实测有 48 个（最新 2026-10-04 14:14:00，health=91.2），
        #   而 deck/dashboard.html:121 一直在消费 /api/audit（"④ 数据健康度"卡片恒显示"无 data_audit_report.json"）。
        #   修法：在"静态路径自己的目录"里 glob —— 对 logs/output 类路由等价（parent 就是原目录），
        #   只对 report/ 类新增搜索目录；优先级 LOGS > 静态路径目录 > OUTPUT，第一个非空即返回。
        if not matches:
            _extra_dirs = []
            for _d in (f.parent, OUTPUT):
                if _d != LOGS and _d not in _extra_dirs:
                    _extra_dirs.append(_d)
            for _d in _extra_dirs:
                matches = [m for m in sorted(_d.glob(pat), key=lambda x: x.stat().st_mtime)
                           if not any(t in m.name for t in ("test", "done", "calib", "_old"))]
                if matches:
                    break
        if matches:
            return matches[-1]
    # ★2026-08-11 审批链路修复：/api/pool 读最新含 pitch 的 opp_pool_*.json（原固定名 opportunity_pool.json 是 08-08 旧数据）
    if path == "/api/pool":
        _best = _latest_pool_path()
        return _best if _best is not None else f
    if f.exists():
        return f
    return f



def _l0_gate(rec):
    """★★L0 硬门控（2026-08-15 低频主观量化改造 · 设计书 P2-2；2026-09-25 fail-closed 加固）

    防御期（择时 score<40）下 revalue/tech_sentiment 买入硬拒绝——实盘归因（因子池留言）：
    这两类下跌日放大亏损（T+1 归因 -1.65%~-2.18%），UI 二次确认可绕过 → 后端固化为硬规则。

    返回 None ＝ 放行；返回 payload dict ＝ 调用方以 403 拒绝（含 gate 结构供前端/复盘）。

    ★fail-closed：原实现把「读择时分数」「读候选类型」「门控判定」整段包在一个
    try/except: pass 里——择时文件损坏/解析失败（或候选池文件损坏）时异常被吞，
    门控被整体跳过、买入静默放行，与注释「硬规则不放开」相反。现拆开「读」与「判」，
    并区分「读成功但没查到」与「读失败」：
      · 分数可读且 >=40（非防御期）→ 放行（不读候选池，与原来一致）；
      · 分数可读且 <40、候选类型可读且不属于这两类 → 放行（原语义不变）；
      · 候选类型 ∈ {revalue, tech_sentiment}，且「分数 <40」或「分数不可读」→ 拒绝；
      · 候选类型**读成功且不属于这两类** → 放行，**即使分数不可读**。这不是 fail-open：
        门控只管辖 {revalue, tech_sentiment} 两类，而「已知防御期 + 非受控类型」本来就放行
        （见上一条），所以分数读不到时也不该把限制扩大到全部买入。
      · 候选池文件**存在但解析失败**（无法排除受控类型）→ 拒绝（fail-closed）。
      即 fail-closed 的落点是「受控类型」与「无法排除受控类型」，而不是「无差别拦全部买单」
      —— 改动此处前请先读 `_audit/verify_l0_gate.py` 的 13 条场景（含各分支的期望值）。
    注：候选池「文件不存在」＝不存在受控类型（该类型由池成员定义），不算读失败；
    读操作以外的任何异常也一律按拒绝处理（不抛给 do_POST，避免连接被断）。
    """
    if rec.get("action") != "buy":
        return None
    import glob as _g
    import os as _o
    # ① 读择时分数（读不到 → None＝未知，不再被当成「不需要拦」）
    _score = None
    try:
        _tf = sorted(_g.glob(str(OUTPUT / "timing_system_*.json")), key=_o.path.getmtime)
        if _tf:
            _raw = json.loads(Path(_tf[-1]).read_text(encoding="utf-8")).get("score")
            _score = float(_raw) if _raw is not None else None
    except Exception:
        _score = None
    if _score is not None and _score >= 40:
        return None                      # 非防御期：门控不适用（与原实现一致）
    # ② 读候选类型：pitch_v2 优先，otype 为空时再看 tech_pitch（与原实现的查找顺序一致）
    _gcode = str(rec.get("code", "")).upper()
    _otype = ""
    _type_ok = True                      # 候选池「不存在」＝无受控类型；「存在但读失败」＝False
    try:
        _pf = sorted(_g.glob(str(LOGS / "pitch_v2*.json")), key=_o.path.getmtime)
        if _pf:
            try:
                _d = json.loads(Path(_pf[-1]).read_text(encoding="utf-8"))
            except Exception:
                _d, _type_ok = {}, False
            for _e in (_d.get("pitch") or []):
                if str(_e.get("code", "")).upper() == _gcode:
                    _otype = _e.get("otype") or ""
                    break
        if not _otype:
            _tf = sorted(_g.glob(str(LOGS / "tech_pitch*.json")), key=_o.path.getmtime)
            if _tf:
                try:
                    _d = json.loads(Path(_tf[-1]).read_text(encoding="utf-8"))
                except Exception:
                    _d, _type_ok = {}, False
                for _e in (_d.get("entries") or []):
                    if str(_e.get("code", "")).upper() == _gcode:
                        _otype = _e.get("otype") or ""
                        break
    except Exception:
        _type_ok = False
    if _otype not in ("revalue", "tech_sentiment") and _type_ok:
        return None                      # 类型读成功且不受控 → 放行（原语义）
    # ③ 拒绝（含 fail-closed 的两种「读不到」）
    if _otype in ("revalue", "tech_sentiment"):
        if _score is not None:
            _why = f"防御期（择时 score={_score:.0f}<40）下 {_otype} 禁止买入"
            _reason = "otype_gated"
        else:
            _why = (f"择时分数不可读（timing_system_*.json 缺失/损坏），无法确认是否防御期，"
                    f"{_otype} 按硬规则保守拒绝")
            _reason = "score_unreadable"
    else:
        _why = ("候选池（pitch_v2/tech_pitch）解析失败，无法排除 revalue/tech_sentiment 受控类型"
                if _score is None else
                f"防御期（择时 score={_score:.0f}<40）下候选池解析失败，"
                "无法排除 revalue/tech_sentiment 受控类型")
        _reason = "pitch_unreadable"
    return {
        "ok": False,
        "error": (f"L0 门控拦截：{_why}——实盘归因下跌日放大亏损（T+1 -1.65%~-2.18%），"
                  "硬规则不放开（fail-closed）"),
        "gate": {"defensive": _score is not None, "score": _score, "otype": _otype,
                 "reason": _reason},
    }


def _cached_list_archives():
    """★2026-10-06：回测档案列表缓存（实测 /api/live/backtest_archive 1,645 ms / 209 KB）。

    为什么慢：backtest/bt_report.py::list_archives() 对 350+ 份存档**逐份读 JSON 并现场判级**
    （verdict 缺失时跑 grade_verdict），而档案页每次打开都要全量列表。
    缓存安全性：版本键 = output/backtest_archive/*.json 的 (name, mtime_ns, size) ⇒ 新增/改写存档
    立即失效；另外「跑完一次回测」会显式清缓存（见 /api/live/backtest_run），保证刚跑完的结果立刻可见。
    """
    try:
        from backtest.bt_report import list_archives, ARCHIVE_DIR
    except Exception:
        from backtest.bt_report import list_archives
        ARCHIVE_DIR = None
    ver = None
    try:
        if ARCHIVE_DIR is not None:
            ver = tuple(sorted((p.name, p.stat().st_mtime_ns, p.stat().st_size)
                               for p in ARCHIVE_DIR.glob("*.json")))
    except Exception:
        ver = None
    now = time.time()
    ent = _ARCHIVE_CACHE.get("v")
    if ent and ver is not None and ent[0] == ver and (now - ent[1]) < 600:
        return ent[2]
    val = list_archives()
    if ver is not None:
        _ARCHIVE_CACHE["v"] = (ver, now, val)
    return val


_ARCHIVE_CACHE: dict = {}


def _niu_brace_match(s: str, i0: int, op: str, cl: str) -> int:
    """★字符串感知的配平扫描：s[i0] == op，返回与之配平的 cl 下标；未配平返回 -1。

    ★为什么不用裸字符计数（原实现）：`reason_short` 是模型自由文本，里面若出现 `{`/`}`/`[`/`]`
      会被误计 ⇒ 提前闭合或永不闭合（2026-10-06 实测 chenxiaoqun 属"永不闭合"这一类）。
      字符串内的括号（含 `\\"` 转义）一律不计。
    """
    dep, in_str, esc = 0, False, False
    for k in range(i0, len(s)):
        c = s[k]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
        elif c == op:
            dep += 1
        elif c == cl:
            dep -= 1
            if dep == 0:
                return k
    return -1


def parse_niu_decisions(text: str) -> dict:
    """从牛散回复里提取契约结构 {"niu_decisions":[...]}。

    返回 {"decisions": [...], "contract": bool, "parse_repair": str|None}

    ★2026-10-06 F（保守修复·留痕）——模型**漏掉最外层收尾 `}`** 时补一个再解析：
      进入条件：从 `"niu_decisions"` 前的 `{` 起、字符串感知扫到文末都**没有**配平的 `}`。
      修复判据（两关都过才认）：
        ① 能用字符串感知扫描定位 `niu_decisions` 数组的配平 `]`（拿不到 ⇒ 不修）；
        ② 把 [外层`{` … 数组`]`] 补一个 `}` 后**必须 json.loads 成功**且 `niu_decisions` 是 list。
      ⇒ 只覆盖"除缺一个结尾外层花括号外结构完全合法"；**不**从正文里抓任意片段、
        **不**放宽 action 枚举、**不**猜内容。修不成 ⇒ 如实 0 条（contract=False）。
      留痕：`parse_repair="missing_outer_brace"`（响应里回传，前端/审计可据此区分"原生合规"与"补括号"）。

    ★抽成模块级函数的原因：`_tmp/niu7/` 的离线复算脚本 import 的就是**这一份**代码，
      保证"线上解析"与"复算解析"不会漂移。
    """
    i = text.find('"niu_decisions"')
    if i < 0:
        return {"decisions": [], "contract": False, "parse_repair": None}
    start = text.rfind("{", 0, i)
    if start < 0:
        return {"decisions": [], "contract": False, "parse_repair": None}

    def _try(seg):
        try:
            o = json.loads(seg)
        except Exception:
            return [], False
        d = o.get("niu_decisions") if isinstance(o, dict) else None
        return (d, True) if isinstance(d, list) else ([], False)

    j = _niu_brace_match(text, start, "{", "}")
    if j >= 0:
        dec, ok = _try(text[start:j + 1])
        return {"decisions": dec, "contract": ok, "parse_repair": None}
    ai = text.find("[", i)
    aj = _niu_brace_match(text, ai, "[", "]") if ai > 0 else -1
    if aj >= 0:
        # ★第三关（防"抓片段"）：数组 `]` 之后紧跟的**首个非空白字符**不能是 JSON 续写符
        #   （`,` `:` `"` `{` `[`）——那说明对象里还有别的键没闭合，属于"结构本身不合法"，
        #   不是"只缺一个结尾外层花括号" ⇒ 拒绝修复、如实 0 条。
        #   允许的是：文末、或模型惯常追加的自然语言免责声明（实测 chenxiaoqun = `*以上为…*`）。
        _tail = text[aj + 1:].lstrip()
        if _tail[:1] in (",", ":", '"', "{", "["):
            return {"decisions": [], "contract": False, "parse_repair": None}
        dec, ok = _try(text[start:aj + 1] + "}")
        if ok:
            return {"decisions": dec, "contract": True, "parse_repair": "missing_outer_brace"}
    return {"decisions": [], "contract": False, "parse_repair": None}


# ════════════════════════════════════════════════════════════════════════════
# 数据页 · 数据源 Tab 追加两块（★2026-12-06）
#   A. 自在量化 zzshare 68 接口能力卡的数据源  → GET /api/datasource/zzshare_catalog
#   B. 多源下载效率对比 · 自动择优的快照回传   → GET /api/datasource/bench
#
# ■ 数据来源（全部只读，本服务不探测上游、不跑基准、不写任何缓存）
#   * 68 条接口契约 → data/zzshare_endpoints.json（经 data.zzshare_source.load_spec 载入，
#     即官方 zzshare client.py 的 SHORTCUTS + 8 个显式方法；不在本文件里手写接口清单）
#   * 17 个能力域   → data.zzshare_source.CAPS / CAP_OF
#   * 探活耗时行数  → logs/cache/zzshare_stats.json（python -X utf8 -m data.zzshare_source --probe）
#   * 多源效率排名  → logs/cache/datasource_bench.json（python -X utf8 -m data.datasource_bench --run）
#
# ■ 硬约束：两条都 try/except 兜成 {"ok": false, "error": ...}。
#   数据页的其余 8 个 Tab 共用同一台服务，任何一条新接口抛异常都不能把整页拖成 500。
# ════════════════════════════════════════════════════════════════════════════

# 能力域中文名（固定表；以后 zzshare 新增能力域时缺省回落 cap 原文，不猜）
ZZ_CAP_CN = {
    "daily_bar": "日线行情", "minute_bar": "分钟K线", "quote": "实时快照",
    "calendar": "交易日历", "static_basic": "基础信息", "trend": "分时走势",
    "sentiment": "情绪热度", "limit_review": "涨停复盘", "lhb": "龙虎榜",
    "sector": "板块数据", "ths_board": "同花顺板块", "hot": "同花顺热度",
    "topic": "题材库", "movement": "异动监管", "uplimit_mv": "涨停市值",
    "report": "AI日报", "finance": "财务基本面",
}

ZZ_STATS_PATH = LOGS / "cache" / "zzshare_stats.json"   # 探活计时（由 zzshare_source --probe 产出）
DS_BENCH_PATH = LOGS / "cache" / "datasource_bench.json"  # 多源效率基准（由 datasource_bench --run 产出）


def _read_cache_json(path: Path, default=None):
    """读 logs/cache 下的 JSON 快照；文件缺失/损坏一律返回 default（只读页不因缓存坏掉而崩）。"""
    try:
        if not path.exists():
            return default
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:                                     # noqa: BLE001
        return default


def api_zzshare_catalog() -> dict:
    """自在量化 zzshare 68 接口能力卡（数据页「数据源」Tab 的第一块）。

    返回 cap 粒度：接口数 n / 覆盖接口名 / 最近探活 ok·seconds·rows。
    ★ ok/seconds/rows 为 null 表示"从未探测"——前端显示"未探测"，**不冒充正常**。
    """
    try:
        from data import zzshare_source as ZZ
        tok = str(ZZ.token() or "").strip()
        token_present = bool(tok) and tok.lower() not in ("anonymous", "anon")
        # 探活结果按 cap 归并：同一能力域可能探了多个接口，优先保留成功那条；
        # 全失败时保留第一条（带上 error，前端标红并显示原因）。
        stats = _read_cache_json(ZZ_STATS_PATH, {}) or {}
        by_cap = {}
        for r in (stats.get("results") or []):
            if not isinstance(r, dict):
                continue
            cap = str(r.get("cap") or "").strip()
            if not cap:
                continue
            old = by_cap.get(cap)
            if old is None or (r.get("ok") and not old.get("ok")):
                by_cap[cap] = r
        caps = []
        for cap, eps in ZZ.CAPS.items():
            st = by_cap.get(cap) or {}
            caps.append({
                "cap": cap,
                "cn": ZZ_CAP_CN.get(cap, cap),
                "n": len(eps),
                "endpoints": list(eps),
                "ok": st.get("ok"),
                "seconds": st.get("seconds"),
                "rows": st.get("rows"),
                "error": st.get("error"),
            })
        endpoints = []
        for name, e in ZZ.SPEC.items():
            endpoints.append({
                "name": name,
                "path": e.get("path") or "",
                "cap": ZZ.CAP_OF.get(name, ""),
                "params": list(e.get("params") or []),
                "desc": e.get("desc") or "",
            })
        return {
            "ok": True, "source": "zzshare",
            "n_endpoints": len(ZZ.SPEC), "n_caps": len(ZZ.CAPS),
            "token_present": token_present,
            "token_state": "已配置" if token_present else "匿名",
            "base": getattr(ZZ, "ZZ_BASE", "https://api.zizizaizai.com"),
            "probed_at": (stats.get("ts") or stats.get("generated_at") or None),
            "caps": caps, "endpoints": endpoints,
        }
    except Exception as e:                                # noqa: BLE001 - 绝不让数据页 500
        return {"ok": False, "source": "zzshare", "error": f"{type(e).__name__}: {e}"}


def api_datasource_bench() -> dict:
    """多源下载效率对比 · 自动择优（数据页「数据源」Tab 的第二块）。

    ★只读回传：本函数不触发基准、不改写文件（基准由 data.datasource_bench --run 产出）。
    文件不存在时返回 ok=true + rows=[] + hint（前端据此显示"尚未运行"，不是报错）。
    """
    try:
        d = _read_cache_json(DS_BENCH_PATH, None)
        if not isinstance(d, dict) or not d:
            return {"ok": True, "rows": [],
                    "hint": "尚未运行效率基准：python -X utf8 -m data.datasource_bench --run"}
        out = dict(d)
        if not isinstance(out.get("rows"), list):
            out["rows"] = []
        out.setdefault("ok", True)
        out["file"] = str(DS_BENCH_PATH)
        try:
            out["mtime"] = datetime.fromtimestamp(
                DS_BENCH_PATH.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:                                 # noqa: BLE001
            out["mtime"] = None
        return out
    except Exception as e:                                # noqa: BLE001
        return {"ok": False, "rows": [], "error": f"{type(e).__name__}: {e}"}


class Handler(BaseHTTPRequestHandler):
    # ★2026-08-10 个股检测缓存（类变量：跨请求共享；每请求实例会重置实例属性）
    _sc_cache = {}
    # ★2026-09-25 请求体上限：本服务所有 POST 体都是小 JSON（picks/tag/decision），
    #   8MB 足够；防止撒谎的 Content-Length 让单请求占满内存。
    _MAX_BODY = 8 * 1024 * 1024

    def log_message(self, fmt, *args):
        sys.stderr.write(f"[deck] {self.address_string()} {fmt % args}\n")

    def _send(self, code: int, body: bytes, ctype: str = "application/json"):
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError, TimeoutError):
            # ★2026-08-15 客户端中止容错：浏览器刷新/关页/无头工具超时等会 10053 中止连接，
            #   写响应抛异常——静默吞掉（单请求失败不影响服务；此前会在日志刷整页 traceback）
            pass

    def _send_json(self, obj, code: int = 200):
        try:
            obj = _json_safe(obj)
        except Exception:
            pass
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    def _redirect(self, location: str, code: int = 301):
        """★U1-4 301 合并：旧页路由 → 新页（浏览器自动跳转，老链接/书签仍可用）

        ★2026-10-05：加 code 参数——HARNESS GUI 入口必须用 302（token 每次启动都变，
        301 会被浏览器永久缓存 ⇒ 下次重启后跳到过期 token = 401 空白页）。
        ★2026-10-06 F-10：补 `Cache-Control: no-store`（上面的理由本就要求"不缓存"，
          但原实现只发 Location+Content-Length；302 的缓存行为依赖浏览器实现，
          带 token 的 Location 一旦被缓存就会跳到过期地址）。
        """
        self.send_response(code)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def _raw_pass(self, status: int, ctype: str, data: bytes):
        """上游**非 JSON** 响应原样透传（图片/文本等）。

        ★2026-10-06 F-4：透传时白名单转发头 —— 原实现只发 Content-Type，
        这里改成「除 CORS 系列（_CORS_HDRS）与 hop-by-hop 头外全部转发」，
        既补齐 F-10 类缓存头，又保证**任何上游 ACAO 都不会漏给浏览器**
        （上游桥接恒发 `Access-Control-Allow-Origin: *`）。
        """
        try:
            self.send_response(status)
            self.send_header("Content-Type", ctype or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError, TimeoutError):
            pass

    def _harness_gui_url(self, port: int = 3080) -> str:
        """给出**当前进程真能登录**的 HARNESS GUI 地址（带 ?token=），取不到则回退裸地址。

        为什么需要（2026-10-05）：DSH 的 `GET /` 无有效 token 时返回 **401 + 空 body**，
        浏览器就是一片空白——"打开完整 GUI 显示为空"有两种成因，这是其中之一（另一种是
        运行时升级后没重启导致的混合态，见 scripts/check_harness_gui.py 的说明）。
        token 只打印在 harness 启动日志里且每次重启都变，控制页直接写死裸地址必然踩坑。
        """
        base = "http://127.0.0.1:%d" % port
        # ★先看端口有没有人听：没在听就别去逐个试 token（每次 6s 超时会把浏览器挂住几分钟）
        try:
            import socket as _sock
            with _sock.create_connection(("127.0.0.1", port), timeout=1.5):
                pass
        except OSError:
            return base + "/"
        try:
            home = BASE / "harness" / "home"
            cands = []
            for name in ("web-gui.log", "restart-3080-node.out.log"):
                f = home / name
                if not f.exists():
                    continue
                try:
                    txt = f.read_text(encoding="utf-8", errors="ignore")
                    mt = f.stat().st_mtime
                except OSError:
                    continue
                for m in re.finditer(r"http://127\.0\.0\.1:%d/\?token=(\S+)" % port, txt):
                    cands.append((mt, m.start(), m.group(1)))
            cands.sort(key=lambda t: (t[0], t[1]), reverse=True)
            # 只试最近的 5 个：正常情况第 1 个就命中（~50ms），全试会拖慢页面
            for tok in list(dict.fromkeys(c[2] for c in cands))[:5]:
                url = base + "/?token=" + tok
                try:
                    # 必须带 cookie 容器：`GET /?token=X` 是 303 + Set-Cookie，裸 urlopen 跟完
                    # 重定向只会拿到 401（会误判"没有可用 token"）
                    import http.cookiejar as _cj
                    import urllib.request as _ur
                    opener = _ur.build_opener(_ur.HTTPCookieProcessor(_cj.CookieJar()))
                    with opener.open(url, timeout=4) as r:      # 303 后带 cookie 的 200 才算可用
                        if int(getattr(r, "status", r.getcode()) or 0) == 200:
                            return url
                except Exception:
                    continue
        except Exception:
            pass
        return base + "/"

    def _v2_page(self, name: str, missing_txt: str):
        """★V8 路由切换（#292）：读 ui_v2/pages/{name}（API 驱动静态页——改文件即生效，无时间戳机制）"""
        f = BASE / "ui_v2" / "pages" / name
        return self._send(200, f.read_bytes() if f.exists() else missing_txt.encode("utf-8"), "text/html; charset=utf-8")

    def _read_json(self):
        """读 POST JSON 体。

        ★2026-09-25 健壮性修复：原实现直接 `self.rfile.read(int(Content-Length))`——
        Content-Length 撒谎（声明大于实发）或客户端只发头不发体时，handler 线程会永久阻塞在
        read() 上（ThreadingHTTPServer 每请求一线程，可被逐步耗尽）；且没有长度上限。
        现加：长度数字校验 + 上限（超限抛错，调用方回 400）+ 读超时 + 短读检测。
        异常由各调用方既有的 try 转为 400/500，不再静默阻塞。"""
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            raise ValueError("无效的 Content-Length")
        if n < 0:
            raise ValueError("无效的 Content-Length")
        if n == 0:
            return {}
        if n > self._MAX_BODY:
            raise ValueError(f"请求体过大（声明 {n} 字节 > 上限 {self._MAX_BODY} 字节）")
        try:
            self.connection.settimeout(15.0)        # 防慢速/半开连接把线程钉死
        except OSError:
            pass
        try:
            raw = self.rfile.read(n)
        except TimeoutError:
            raise ValueError("读取请求体超时")
        finally:
            try:
                self.connection.settimeout(None)    # 复位，不影响后续写响应
            except OSError:
                pass
        if not raw or len(raw) < n:
            raise ValueError("请求体读取不完整（连接提前关闭或超时）")
        return json.loads(raw.decode("utf-8"))

    def do_GET(self):
        path = self.path.split("?")[0]
        # ★2026-11-27 P0-3：Agent 最小权限网关（默认 enabled=false ⇒ 零行为变化）
        try:
            from deck.agent_gateway import enforce as _ag_enforce
        except Exception:
            try:
                from agent_gateway import enforce as _ag_enforce
            except Exception:
                _ag_enforce = None
        if _ag_enforce is not None and not _ag_enforce(self):
            return

        if path == "/api/portfolio":     # ★T-2：持仓（strategy/portfolio.py）
            try:
                from strategy.portfolio import _load
                return self._send_json(_load())
            except Exception as e:
                return self._send_json({"error": str(e)}, 500)
        if path == "/api/pool":          # ★外包 #6：读最新含候选池（与 /api/pitch_v2 同源）
            # ★2026-10-06 F-13：**可选**轻量模式 `?lite=1&limit=N`（缺省行为/响应形状**完全不变**：
            #   不带 lite 时仍是该文件的原文整包，其他页面在用）。控制页的机会池段只拼 LLM 文本，
            #   走 lite 即可把 1,338,620 B 降到 KB 级；同源同序，见 live_api.live_opportunities_brief。
            import urllib.parse as _upl
            _ql = _upl.parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
            if (_ql.get("lite") or ["0"])[0] in ("1", "true", "yes", "on"):
                sys.path.insert(0, str(BASE / "deck"))   # 与 /api/live/* 分支同一套导入姿势
                import live_api
                return self._send_json(live_api.live_opportunities_brief(
                    _latest_pool_path(), (_ql.get("limit") or [None])[0]))
            f = _latest_pool_path()
            if not f.exists():
                return self._send_json({"error": f"机会池不存在: {f.name}", "hint": "先运行 python factors/opportunities/scan.py --pitch"}, 404)
            try:
                return self._send_json(json.loads(f.read_text(encoding="utf-8")))
            except Exception as e:
                return self._send_json({"error": str(e)}, 500)
        if path == "/":   # ★V8 路由切换（#292）：门户 → ui_v2/pages/portal.html（API 驱动静态页，旧 portal_* 模板退役）
            return self._v2_page("portal.html", "portal missing")
        if path == "/deck.html":   # ★U1-4 301 合并：旧审批台 → /pitch.html（价值+科技并列新审批页）
            return self._redirect("/pitch.html")
        if path == "/index.html":   # ★U1-4 孤儿页 → 门户
            return self._redirect("/")
        if path == "/pitch.html" or path == "/pitch":   # ★V8 路由切换（#292）：决策页 → ui_v2/pages/pitch.html（6+1 Tab + 审批操作）
            return self._v2_page("pitch.html", "pitch missing")
        if path == "/holdings" or path == "/holdings_dash.html":   # ★V8 路由切换（#292）：持仓页 → ui_v2/pages/holdings.html（KPI+分组+卖出）
            return self._v2_page("holdings.html", "holdings missing")
        if path == "/factors" or path == "/factors_dash.html":   # ★V8 路由切换（#292）：因子池页 → ui_v2/pages/factors.html（拥挤度+健康+推荐质量）
            return self._v2_page("factors.html", "factors missing")
        if path == "/factory" or path == "/factory.html":   # ★2026-10-04 因子工厂（AlphaGPT 蒸馏）看板 → ui_v2/pages/factory.html
            return self._v2_page("factory.html", "factory missing")
        if path == "/help" or path == "/help_dash.html":   # ★V8 路由切换（#292）：说明页 → ui_v2/pages/help.html（Pitch 原理+数据流通+术语）
            return self._v2_page("help.html", "help missing")
        if path == "/report" or path == "/report.html":   # ★#298 日报页（v2：读 /api/daily_report 展示自动生成的日报）
            return self._v2_page("report.html", "report missing")
        if path == "/data" or path == "/data.html":   # ★#310 数据资产页（v2：读 /api/live/data_assets 展示 unified.db 可读性）
            return self._v2_page("data.html", "data missing")
        if path == "/backtest" or path == "/backtest.html":   # ★2026-08-14 回测档案页（读 /api/live/backtest_archive 列出可视化+存档）
            return self._v2_page("backtest.html", "backtest missing")
        if path == "/subj_quant" or path == "/subj_quant.html":   # ★2026-08-14 主观量化融合系统（相对独立页面）
            return self._v2_page("subj_quant.html", "subj_quant missing")
        if path == "/control" or path == "/control.html":   # ★2026-08-15 DeepSeek HARNESS 控制台（harness 状态/目标/轮次）
            return self._v2_page("control.html", "control missing")
        if path == "/etf" or path == "/etf.html":   # ★2026-08-15 ETF 映射页（配置类：策略暴露→ETF 相关性/pitch/小资金配置）
            return self._v2_page("etf.html", "etf missing")
        if path == "/pitchtrack" or path == "/pitchtrack.html":   # ★2026-08-15 主观多池远期（5 池对比 + 牛散决策者分组）
            return self._v2_page("pitchtrack.html", "pitchtrack missing")
        if path == "/tdx" or path == "/tdx.html":   # ★R731d 通达信桥接页（只读命令组）
            return self._v2_page("tdx.html", "tdx missing")
        if path == "/em" or path == "/em.html":   # ★R732 东方财富桥接页
            return self._v2_page("em.html", "em missing")
        if path == "/execution" or path == "/execution.html":   # ★执行层页（委托/持仓止损/告警；读 /api/live/execution*）
            return self._v2_page("execution.html", "execution missing")
        if path == "/monitor" or path == "/monitor.html":   # ★2026-10-03 盘中监控（操作计划 + 异动 + 预警流水）
            return self._v2_page("monitor.html", "monitor missing")
        if path == "/market" or path == "/market.html":   # ★2026-09-29 大盘页（平均股价；★2026-09-30 主口径＝同花顺 830000，读 /api/live/avg_price）
            return self._v2_page("market.html", "market missing")
        if path == "/moneyflow" or path == "/moneyflow.html":   # ★2026-09-30 资金流向看板（读 /api/live/moneyflow）
            return self._v2_page("moneyflow.html", "moneyflow missing")
        if path == "/panel" or path == "/panel.html":   # ★2026-10-03 大佬评审团页（66 人；config/panel_investors.yaml 驱动）
            return self._v2_page("panel.html", "panel missing")
        if path == "/api/harness/gui":   # ★2026-10-05 完整 GUI 入口（自愈）：302 跳到**当前有效 token** 的 :3080
            #   裸 http://127.0.0.1:3080 在无有效 token 时返回 401+空 body ⇒ 浏览器一片空白；
            #   且 token 每次重启都变 ⇒ 控制页不能写死裸地址。故统一走本路由（302，不缓存）。
            return self._redirect(self._harness_gui_url(), 302)
        if path == "/api/harness":   # ★2026-08-15 harness 状态快照（output/harness_state.json，生产者维护）
            # ★2026-10-06 F-7：**GET 改为纯只读**。原实现在快照缺失/超过 60s 时于 GET 内调用
            #   _produce_harness_state()（写 output/harness_state.json + 起 `netstat -ano` 子进程）
            #   ——页面每 30s 轮询 ⇒ 打开页面即改 mtime、起子进程，破坏只读语义。
            #   现在：只读现存文件 + 如实标注新鲜度（age/stale/snapshot_at）；
            #   生产快照移出 GET：`python scripts/harness_state.py`
            #   或 `POST /api/harness/refresh`（★要求同源）。
            #   文件不存在/不可解析 ⇒ 结构化空态（available:false，键齐全），**不返回 500**。
            try:
                if not HARNESS_STATE.exists():
                    return self._send_json(_empty_harness_body(
                        "快照未生成：output/harness_state.json 不存在。"
                        "刷新：python scripts/harness_state.py（或 POST /api/harness/refresh，限同源）。"))
                try:
                    _age = time.time() - HARNESS_STATE.stat().st_mtime
                    _snap = json.loads(HARNESS_STATE.read_text(encoding="utf-8"))
                except Exception as _e:
                    return self._send_json(_empty_harness_body(
                        "快照不可用（读取/解析失败：" + str(_e)[:120] + "）。"
                        "刷新：python scripts/harness_state.py。"))
                if isinstance(_snap, dict):
                    _snap["snapshot_source"] = "file"
                    _snap.setdefault("harness", {})
                    # 旧快照没有内核字段时补当前解析结果（不覆盖生产者写入的新值）
                    _ki = _kernel_info()
                    if _ki:
                        _snap["harness"].setdefault("rev", _ki.get("version") or "")
                        _snap["harness"].setdefault("kernel_mode", _ki.get("mode") or "")
                        _snap["harness"].setdefault("kernel_source", _ki.get("source") or "")
                        _snap["harness"].setdefault("kernel_shared", bool(_ki.get("shared")))
                        _snap["harness"].setdefault("kernel_compat", _ki.get("compat") or "unknown")
                    _snap["age"] = round(_age, 1)
                    _snap["stale"] = bool(_age > 60)
                    if _snap["stale"]:
                        _snap.setdefault("note", ("快照已过期（age=%.0fs > 60s）——GET 只读不再自动刷新；"
                                                  "刷新：python scripts/harness_state.py 或 POST /api/harness/refresh。"
                                                  % _age))
                    return self._send_json(_snap)
                return self._send_json(_empty_harness_body("快照内容不是 JSON 对象，已按空态返回。"))
            except Exception as e:
                return self._send_json({"error": str(e)}, 500)
        if path == "/api/build_mode":   # ★2026-08-16 构建模式（dev=开发版徽章 / release=公测发布版无徽章；config/ui_build.json 驱动）
            try:
                _bm = BASE / "config" / "ui_build.json"
                if _bm.exists():
                    _cfg = json.loads(_bm.read_text(encoding="utf-8"))
                    return self._send_json({
                        "mode": _cfg.get("mode", "release"),
                        "label": _cfg.get("label", "DEV 开发版"),
                        "hint": _cfg.get("hint", "内部测试构建，非公测发布版"),
                    })
                return self._send_json({"mode": "release"})
            except Exception as e:
                return self._send_json({"mode": "release", "error": str(e)})
        if path == "/api/assets/list":   # ★2026-08-16 资产导入源列表（skills + agent presets，来自 assets/）
            try:
                _sk, _st_sk = _asset_rows("skill")
                _pr, _st_pr = _asset_rows("preset")
                _home = _dsh_home()
                return self._send_json({
                    "ok": True, "skills": _sk, "presets": _pr,
                    # ★2026-09-14 安装态服务端实测（重连/刷新不再要求“再导入一次”）
                    "stats": {"skill": _st_sk, "preset": _st_pr,
                              "pending": sum(_st_sk[k] + _st_pr[k] for k in ("outdated", "missing"))},
                    "roots": {"home": str(_home), "skills": str(_home / "skills"),
                              "presets": str(_home / ".agent-presets"),
                              "home_source": "DSH_HOME" if os.environ.get("DSH_HOME") else "packaged"},
                    "note": "安装态由磁盘实测：installed=与 assets 一致 / outdated=资产已更新 / missing=未安装；新会话生效",
                })
            except Exception as e:
                return self._send_json({"ok": False, "error": str(e)}, 500)
        if path == "/api/panel/investors":   # ★2026-10-03 大佬评审团名单+分组（config/panel_investors.yaml 驱动）
            try:
                return self._send_json(_panel_data())
            except Exception as e:
                return self._send_json({"ok": False, "error": "评审团数据组装失败：" + str(e)})
        if path == "/api/panel/rules":   # ★2026-10-03 评委量化规则（?investor_id=xx[,…]；缺省只回索引）
            try:
                import urllib.parse as _up3
                _q = _up3.parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
                return self._send_json(_panel_rules((_q.get("investor_id") or [""])[0]))
            except Exception as e:
                return self._send_json({"ok": False, "error": "规则读取失败：" + str(e)})
        if path == "/api/panel/seats":   # ★2026-10-03 游资席位（射程条件 + 溢价方向）
            try:
                d = _panel_data()
                return self._send_json({"ok": bool(d.get("ok")), "count": len(d.get("seats") or []),
                                        "seats": d.get("seats") or [], "warnings": d.get("warnings") or [],
                                        "error": d.get("error")})
            except Exception as e:
                return self._send_json({"ok": False, "error": "席位读取失败：" + str(e)})
        if path == "/api/ui/menu":   # ★2026-10-03 侧边栏菜单（config/ui_menu.yaml 驱动；前端内置兜底）
            try:
                return self._send_json(_ui_menu())
            except Exception as e:
                return self._send_json({"ok": False, "error": "菜单读取失败：" + str(e)})
        if path.startswith("/api/proxy/"):   # ★2026-08-16 反向代理 GET → :3080 HARNESS（前端同源访问，零跨源）
            # ★2026-10-06 F-4：跨源闸门——带 Origin/Referer 且非本机同源 ⇒ 403 且**不下发任何 CORS 头**
            if not _same_origin_ok(self.headers.get("Origin"), self.headers.get("Referer")):
                return self._send_json(
                    {"ok": False, "error": "跨源请求被拒绝：/api/proxy/* 仅限本机同源（http://127.0.0.1:8787）访问"},
                    403)
            import urllib.request as _ur
            import urllib.error as _ue
            _tgt = "http://127.0.0.1:3080/" + path[len("/api/proxy/"):]
            if "?" in self.path:
                _tgt += "?" + self.path.split("?", 1)[1]
            try:
                _r = _ur.urlopen(_ur.Request(_tgt), timeout=40)
                _data = _r.read()
                try:
                    _obj = json.loads(_data.decode("utf-8"))
                except Exception:
                    return self._raw_pass(_r.status, _r.headers.get("Content-Type", "application/json"), _data)
                # ★2026-10-06 F-14：上游 /quant/niu/recent 不返回 busy 键（会话接口有），
                #   控制页 `renderMsgs(d.messages, d.busy)` 据此判断"牛散思考中…"⇒ 恒不显示。
                #   上游插件非本仓（改它会波及 :3080 GUI），故在 Deck 反代层补默认值。
                if path == "/api/proxy/quant/niu/recent" and isinstance(_obj, dict) and "busy" not in _obj:
                    _obj["busy"] = False
                    _obj["busySource"] = "deck-default"   # 明示来源：上游未提供，Deck 兜底
                return self._send_json(_obj)
            except _ue.HTTPError as e:
                _d = e.read()
                try:
                    return self._send_json(json.loads(_d.decode("utf-8")), e.code)
                except Exception:
                    return self._send_json({"ok": False, "error": "proxy upstream " + str(e.code)}, e.code)
            except Exception as e:
                return self._send_json({"ok": False, "error": "proxy: " + str(e)}, 502)
        if path == "/api/subj_quant":   # ★2026-08-14 主观量化融合系统状态（标签+否决+胜率徽章）
            try:
                from data.subj_quant import get_state
                return self._send_json(get_state())
            except Exception as e:
                return self._send_json({"ok": False, "error": str(e)}, 500)
        if path == "/api/sector_research/sectors":   # ★2026-08-14 板块研究台：83 大类列表
            try:
                from data.sector_research import list_sectors, sector_source
                # ★2026-09-14：同时下发数据源状态（证监会/申万/空），前端据此标注并给出可执行提示
                return self._send_json({"ok": True, "sectors": list_sectors(),
                                        "source": sector_source()})
            except Exception as e:
                return self._send_json({"ok": False, "error": str(e)}, 500)
        if path == "/api/sector_research/analyze":   # ★2026-08-14 板块研究台：板块择时 + 板块内强因子
            try:
                import urllib.parse
                _q = urllib.parse.parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
                code = (_q.get("code") or [""])[0]
                if not code:
                    return self._send_json({"ok": False, "error": "需要 code 参数"}, 400)
                from data.sector_research import (sector_timing, sector_strong_factors,
                                                  sector_pitch, sector_retail, sector_crowd)
                timing = sector_timing(code)
                factors = sector_strong_factors(code)
                pitch = sector_pitch(code, strong_factors=factors)
                retail = sector_retail(code)
                crowd = sector_crowd(code)
                return self._send_json({"ok": True, "code": code,
                                        "timing": timing, "factors": factors,
                                        "pitch": pitch, "retail": retail, "crowd": crowd})
            except Exception as e:
                return self._send_json({"ok": False, "error": str(e)}, 500)
        if path == "/api/sector_research/stock_search":   # ★2026-08-14 板块研究台：股票搜索
            try:
                import urllib.parse
                _q = urllib.parse.parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
                kw = (_q.get("q") or [""])[0]
                from data.sector_research import stock_search
                return self._send_json({"ok": True, "stocks": stock_search(kw)})
            except Exception as e:
                return self._send_json({"ok": False, "error": str(e)}, 500)
        if path == "/api/sector_research/stock":   # ★2026-08-14 板块研究台：个股诊断（命中因子+命中率）
            try:
                import urllib.parse
                _q = urllib.parse.parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
                code = (_q.get("code") or [""])[0]
                if not code:
                    return self._send_json({"ok": False, "error": "需要 code 参数"}, 400)
                from data.sector_research import stock_factors
                return self._send_json(stock_factors(code))
            except Exception as e:
                return self._send_json({"ok": False, "error": str(e)}, 500)
        if path == "/api/live/backtest_archive":   # ★2026-08-14 回测档案（latest 当前 + history 历史）
            try:
                # ★2026-10-06：改走 _cached_list_archives()（版本键缓存，1,645 ms → 命中约 1 ms）
                return self._send_json({"ok": True, **_cached_list_archives()})
            except Exception as e:
                return self._send_json({"ok": False, "error": str(e)}, 500)
        if path == "/api/live/model_pred":   # ★2026-11-28 P1-2：模型每日预测（只读；无预测则空）
            try:
                from models.serve import latest_summary as _mp_sum
                return self._send_json(_mp_sum())
            except Exception as _e:                              # noqa: BLE001
                return self._send_json({"models": [], "error": str(_e)[:120]})
        if path == "/api/live/backtest_strategies":   # ★2026-08-16 回测策略目录（前端菜单动态生成：筛选/选择）
            try:
                from backtest.bt_runner import list_strategies
                return self._send_json({"ok": True, "strategies": list_strategies()})
            except Exception as e:
                return self._send_json({"ok": False, "error": str(e)}, 500)
        if path == "/api/live/backtest_run":   # ★2026-08-14 动态回测（因子页「回测」Tab 按参数即时跑）
            try:
                import urllib.parse
                q = urllib.parse.parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
                def _g(k, d):
                    v = (q.get(k) or [d])[0]
                    return v
                from backtest.bt_runner import run_backtest
                # ★2026-10-04 修（C5 硬编码业务值）：start/end 缺省不再写死 2021-01-01~2025-12-31
                #   （实测数据日已到 2026-09-30 ⇒ 默认回测漏 2026 全年）。缺省改由**数据日**派生：
                #   live_api.backtest_default_range() = bars 双库合并交易日序列的 [数据日-5年, 数据日]。
                #   同一口径经 /api/live/calendar 的 backtest_default 下发给页面预填（页面不再写死日期）。
                _def_start, _def_end = _g("start", ""), _g("end", "")
                if not _def_start or not _def_end:
                    try:
                        import live_api as _la
                        _bdr = _la.backtest_default_range() or {}
                    except Exception:
                        _bdr = {}
                    _def_start = _def_start or _bdr.get("start")
                    _def_end = _def_end or _bdr.get("end")
                if not _def_start or not _def_end:
                    # ★2026-10-04（C5）：数据日不可得时**不回落写死日期**（2021-01-01/2025-12-31 正是
                    #   本次要消灭的硬编码，回落到它 = 静默跑一个漏掉最新数据的区间）→ 显式报错要参数。
                    return self._send_json({
                        "ok": False, "route": "/api/live/backtest_run",
                        "error": "无法从 bars 确定数据日（start/end 未传且交易日序列不可读）",
                        "hint": "显式传 start=YYYY-MM-DD&end=YYYY-MM-DD；或先跑 data/incremental_daily_astock.py 更新 bars",
                    }, 400)
                r = run_backtest(strategy=_g("strategy", "tech3"),
                                 topn=int(_g("topn", "5")),
                                 stocks=int(_g("stocks", "300")),
                                 start=_def_start,
                                 end=_def_end)
                # ★2026-10-06：本次回测刚归档 ⇒ 主动清档案列表缓存，保证「刚跑完就能在列表看到」
                _ARCHIVE_CACHE.pop("v", None)
                return self._send_json({"ok": True, **r})
            except Exception as e:
                import traceback as _tb
                _tb.print_exc()
                return self._send_json({"ok": False, "error": str(e)}, 500)
        if path.startswith("/api/quantlab/"):   # ★2026-12-06：quantlab（Vibe-Trading 移植包）只读 API
            # 能力面：478 alpha 库 + 严格 IC 基准（随机对照/OOS） + 回测深度体检 +
            # 篮子风险透视 + 市场状态 + 策略衰减。全部只读，重活结果落 output/quantlab/。
            try:
                import urllib.parse as _up
                _q = _up.parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")

                def _qg(k, d=None):
                    v = _q.get(k)
                    return v[0] if v else d

                from quantlab import api as _qlab
                _ep = path[len("/api/quantlab/"):].strip("/")
                if _ep == "status":
                    return self._send_json(_qlab.status())
                if _ep == "zoos":
                    return self._send_json(_qlab.zoos())
                if _ep == "alphas":
                    return self._send_json(_qlab.alphas(_qg("zoo"), int(_qg("limit", "100") or 100)))
                if _ep == "bench":
                    _ids = _qg("alpha_ids")
                    return self._send_json(_qlab.bench(
                        zoo=_qg("zoo", "academic"),
                        n=int(_qg("n", "100") or 100),
                        start=_qg("start", "2023-01-01"),
                        end=_qg("end"),
                        horizon=int(_qg("horizon", "5") or 5),
                        top=int(_qg("top", "20") or 20),
                        alpha_ids=[s for s in (_ids or "").split(",") if s] or None,
                        n_random_seeds=int(_qg("seeds", "5") or 5),
                    ))
                if _ep == "archives":
                    return self._send_json(_qlab.archives())
                if _ep == "deepcheck":
                    return self._send_json(_qlab.deepcheck(_qg("key", ""),
                                                           int(_qg("n_trials", "1") or 1)))
                if _ep == "riskxray":
                    return self._send_json(_qlab.riskxray(_qg("weights", ""),
                                                          _qg("start", "2023-01-01"), _qg("end")))
                if _ep == "regime":
                    return self._send_json(_qlab.regime(_qg("names", "hs300,zz500,zz1000"),
                                                        _qg("start", "2022-01-01"), _qg("end")))
                if _ep == "holdings_risk":
                    # 决策页「持仓区」用：codes 省略则走 live_holdings（持仓单一真源）
                    return self._send_json(_qlab.holdings_risk(
                        _qg("codes"), int(_qg("days", "250") or 250), _qg("weights")))
                if _ep == "survival":
                    # 全库 alpha 存活表（只读 output/quantlab/alpha_survival_latest.json）
                    return self._send_json(_qlab.survival())
                if _ep == "strategies":
                    return self._send_json(_qlab.strategies(int(_qg("limit", "100") or 100)))
                if _ep == "decay":
                    return self._send_json(_qlab.decay(_qg("strategy_id", ""),
                                                       int(_qg("horizon", "5") or 5)))
                if _ep == "selftest":
                    return self._send_json(_qlab.selftest())
                return self._send_json({"ok": False, "error": f"未知端点 /api/quantlab/{_ep}",
                                        "endpoints": ["status", "zoos", "alphas", "bench",
                                                      "archives", "deepcheck", "riskxray",
                                                      "regime", "holdings_risk", "survival",
                                                      "strategies", "decay", "selftest"]}, 404)
            except Exception as e:
                import traceback as _tb
                _tb.print_exc()
                return self._send_json({"ok": False, "error": str(e)}, 500)
        if path == "/dashboard.html":   # ★U1-4 301 合并：旧静态系统看板 → /dashboard_live.html（实时系统状态面板）
            return self._redirect("/dashboard_live.html")
        if path == "/dashboard_opp.html":   # ★2026-08-10 机会池看板（UI A4 核心，总指导落地；glob 取最新时间戳版）
            p = _latest_page("dashboard_opp_*.html", fallback="dashboard_opp.html")
            return self._send(200, p.read_bytes() if p.exists() else b"dashboard_opp.html missing", "text/html; charset=utf-8")
        if path == "/dashboard_pool.html":   # ★2026-08-11 P-1 去重：合并页废弃 → 301 原页（观察池）
            return self._redirect("/dashboard_watch.html")
        if path == "/dashboard_monitor.html":   # ★2026-08-11 P-1 去重：合并页废弃 → 301 原页（系统实时）
            return self._redirect("/dashboard_live.html")
        if path == "/dashboard_research.html":   # ★2026-08-11 P-1 去重：合并页废弃 → 301 原页（回测证据）
            return self._redirect("/dashboard_backtest.html")
        if path == "/dashboard_factors.html":   # ★2026-08-10 因子监控页（UI B4 核心，总指导落地）
            p = _latest_page("dashboard_factors_*.html", fallback="dashboard_factors.html")
            return self._send(200, p.read_bytes() if p.exists() else b"dashboard_factors.html missing", "text/html; charset=utf-8")
        if path == "/dashboard_watch.html":   # ★2026-08-10 观察池页（UI B1 核心，总指导落地）
            p = _latest_page("dashboard_watch_*.html", fallback="dashboard_watch.html")
            return self._send(200, p.read_bytes() if p.exists() else b"dashboard_watch.html missing", "text/html; charset=utf-8")
        if path == "/dashboard_research_lib.html":   # ★2026-08-11 P-6 研究成果库（AI-1，避开 P-1 301 的 research 名）
            p = _latest_page("dashboard_research_lib_*.html", fallback="dashboard_research_lib.html")
            return self._send(200, p.read_bytes() if p.exists() else b"dashboard_research_lib.html missing", "text/html; charset=utf-8")
        if path == "/system_overview.html":   # ★2026-08-11 百轮#50 系统全景（50 轮里程碑）
            p = _latest_page("system_overview_*.html", fallback="system_overview.html")
            return self._send(200, p.read_bytes() if p.exists() else b"system_overview.html missing", "text/html; charset=utf-8")
        if path == "/dashboard_dynamic.html":   # ★2026-08-11 P-3 动态因子面板（总指导，问题 6/8）
            p = _latest_page("dashboard_dynamic_*.html", fallback="dashboard_dynamic.html")
            return self._send(200, p.read_bytes() if p.exists() else b"dashboard_dynamic.html missing", "text/html; charset=utf-8")
        if path == "/timing_dash" or path == "/timing_dash.html":   # ★2026-08-12 #155 择时面板深度打磨（深色侧边栏 + 浅色内容 + KPI 卡 + sparkline）；#218 补 /timing_dash 裸路径（与 /holdings /factors /help 对齐）
            # ★#269：timing_dash 无独立生成器（S 系列遗留固定名），保持固定名兜底
            p = _latest_page("timing_dash_*.html", fallback="timing_dash.html")
            return self._send(200, p.read_bytes() if p.exists() else b"timing_dash.html missing", "text/html; charset=utf-8")
        if path == "/dashboard_holdings.html":   # ★#363 旧持有池页 → 301 重定向到新 v2 持仓页（#292 已切 v2，旧 URL 直接跳新页）
            return self._redirect("/holdings")
        if path == "/dashboard_pitchtrack.html":   # ★2026-08-10 历史 Pitch 远期收益池页
            # ★★2026-10-07 R7：本条服务的是**冻结的静态快照**（页内自称「更新于 2026-08-13」，
            #   「入池股票 68 只」；而同期真实池已 156 条）——**全仓已无生成器**产出该页，
            #   且 `_latest_page` 的「谁新用谁」在各变体 mtime 相同时会取到任意一份。
            #   ⇒ **不要在这里改数据**（改了也只会造出「看起来新鲜」的假页）。
            #   现行处置：所有变体已加**弃用横幅**，三个在用 dashboard 页的链接已改指
            #   实时页 `/pitchtrack`；回归见 `validation/test_stale_page_guard.py`。
            p = _latest_page("dashboard_pitchtrack_*.html", fallback="dashboard_pitchtrack.html")
            return self._send(200, p.read_bytes() if p.exists() else b"dashboard_pitchtrack.html missing", "text/html; charset=utf-8")
        # ★U2 新增三页（外包 AI-1 2026-08-10）：竞价信号/操作历史/术语表
        if path in ("/dashboard_auction.html", "/dashboard_history.html", "/dashboard_glossary.html"):
            name = path.strip("/").removesuffix(".html")
            p = _latest_page(f"{name}_*.html", fallback=f"{name}.html")
            return self._send(200, p.read_bytes() if p.exists() else b"page missing", "text/html; charset=utf-8")
        if path == "/api/system_live":   # ★2026-08-10 实时系统状态（动态聚合，dashboard_live.html 每 5s 轮询）
            try:
                sys.path.insert(0, str(BASE / "deck"))
                from system_live import collect
                return self._send_json(collect())
            except Exception as e:
                return self._send_json({"error": str(e)}, 500)
        if path == "/api/manual_update":   # ★2026-10-06 P-F-12：GET 有副作用 → 405（原 ★2026-08-10 手动全域更新）
            # 原来 GET 也直接 `return self._send_json(start())`：一次普通"访问"就真拉起全域更新
            # （实测 GET /api/manual_update = 200 / 251 B），任何爬虫、链接预取、检查器或浏览器地址栏
            # 误触都会连带触发一次全量数据更新。全仓调用点均为 POST：
            #   ui_v2/pages/portal.html:853（LW.api.post）/ deck/dashboard_live.html:156（fetch method=POST）
            #   *.ps1/*.cmd/*.bat/*.vbs 命中 0 ⇒ 改 405 不破坏既有流程；do_POST 分支保留（见本文件 2297 行）。
            self.send_response(405)
            self.send_header("Allow", "POST, OPTIONS")
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        if path == "/api/update_status":   # ★2026-08-10 手动更新状态（busy/上次结果/日志）
            try:
                from data.manual_update import status
                return self._send_json(status())
            except Exception as e:
                return self._send_json({"error": str(e)}, 500)
        if path == "/api/datasource/status":   # ★2026-10-01 数据源软件·一键更新状态（数据页轮询）
            try:
                from data.datasource_bridge import status as _ds_status
                return self._send_json(_ds_status())
            except Exception as e:
                return self._send_json({"error": str(e), "available": False}, 500)
        if path == "/api/datasource/list":   # ★2026-10-01 数据源软件·数据域/数据源/资产映射（前端零硬编码）
            try:
                from data.datasource_bridge import list_sources as _ds_list
                return self._send_json(_ds_list())
            except Exception as e:
                return self._send_json({"error": str(e), "available": False}, 500)
        if path == "/api/datasource/chain_coverage":   # ★2026-10-01 决策链 13 环节 × 数据域 互补视图 + 补数据行动清单
            try:
                from data.datasource_bridge import chain_coverage as _ds_cov
                return self._send_json(_ds_cov())
            except Exception as e:
                return self._send_json({"error": str(e), "available": False}, 500)
        if path == "/api/datasource/zzshare_catalog":   # ★2026-12-06 数据页·自在量化 zzshare 68 接口能力卡
            # 契约/分组来自 data/zzshare_source.py（68 条官方接口 + 17 能力域），
            # 探活耗时来自 logs/cache/zzshare_stats.json；函数内部已兜底，不会 500。
            return self._send_json(api_zzshare_catalog())
        if path == "/api/datasource/bench":             # ★2026-12-06 数据页·多源下载效率对比（只读回传基准快照）
            # 只读 logs/cache/datasource_bench.json，不触发基准、不写缓存；缺文件返回 hint 而非错误。
            return self._send_json(api_datasource_bench())
        if path == "/live_patch.js":   # ★F5 页面 API 化统一实时层（总指导 2026-08-10）
            f = BASE / "deck" / "live_patch.js"
            return self._send(200, f.read_bytes() if f.exists() else b"live_patch.js missing", "application/javascript; charset=utf-8")
        if path == "/ui_common.css":   # ★U1-5 统一导航条样式（总指导 2026-08-10）
            f = BASE / "deck" / "ui_common.css"
            return self._send(200, f.read_bytes() if f.exists() else b"ui_common.css missing", "text/css; charset=utf-8")
        if path == "/anim_common.css":   # ★#156 StyleKit 动画公共库（用户素材站，全站一致性动画）
            f = BASE / "deck" / "anim_common.css"
            return self._send(200, f.read_bytes() if f.exists() else b"anim_common.css missing", "text/css; charset=utf-8")
        if path == "/nav_common.js":   # ★U1-5 统一导航条渲染
            f = BASE / "deck" / "nav_common.js"
            return self._send(200, f.read_bytes() if f.exists() else b"nav_common.js missing", "application/javascript; charset=utf-8")
        if path == "/v2" or path == "/v2/":   # ★#366 旧骨架页 → 301 门户（index.html 是"V2 建设中"历史残留，主入口已切 /）
            return self._redirect("/")
        if path.startswith("/v2/"):   # ★2026-08-13 UI v2 静态路由（ui_v2/ 目录——API 驱动静态页，无生成器机制）
            _rel = path[len("/v2/"):].replace("..", "")
            f = BASE / "ui_v2" / _rel
            # ★2026-09-24 安全修复：上面的 `.replace("..","")` 可被 `..../` 绕过——请求
            #   `/v2/..../DEEPSEEK/DSHQuant/config/params.yaml` 实测 200 返回 ui_v2 之外的文件。
            #   改为 resolve 后必须仍在 ui_v2/ 内。
            try:
                f = f.resolve()
                f.relative_to((BASE / "ui_v2").resolve())
                _v2ok = f.is_file()
            except (ValueError, OSError):
                _v2ok = False
            if _v2ok:
                _ct = "text/css; charset=utf-8" if _rel.endswith(".css") else (
                    "application/javascript; charset=utf-8" if _rel.endswith(".js") else "text/html; charset=utf-8")
                return self._send(200, f.read_bytes(), _ct)
            return self._send(404, b"ui_v2 404", "text/plain; charset=utf-8")
        if path == "/stock_link.js":   # ★2026-08-12 用户需求#181：全站个股代码联动组件（点击弹全息）
            f = BASE / "deck" / "stock_link.js"
            return self._send(200, f.read_bytes() if f.exists() else b"stock_link.js missing", "application/javascript; charset=utf-8")
        if path == "/live_ticker.js":   # ★#166 动态行情条 + 信息轮播（用户"像金融系统文字一直在动"）
            f = BASE / "deck" / "live_ticker.js"
            return self._send(200, f.read_bytes() if f.exists() else b"live_ticker.js missing", "application/javascript; charset=utf-8")
        if path == "/chain_status.js":   # ★2026-08-11 百轮#16 决策链状态组件
            f = BASE / "deck" / "chain_status.js"
            return self._send(200, f.read_bytes() if f.exists() else b"chain_status.js missing", "application/javascript; charset=utf-8")
        if path == "/factor_perf.js":   # ★2026-08-13 #275 因子推荐质量渲染（独立 JS 避免 f-string 转义）
            f = BASE / "deck" / "factor_perf.js"
            return self._send(200, f.read_bytes() if f.exists() else b"factor_perf.js missing", "application/javascript; charset=utf-8")
        if path.startswith("/api/monitor/"):   # ★2026-10-03 盘中监控（monitor/api.py）
            #   契约同执行层：路由表在 monitor/api.py::GET_ROUTES 里维护，本处只做分发。
            #   前端页面 ui_v2/pages/monitor.html 全部数据来自这些接口（零硬编码）。
            try:
                import urllib.parse as _up_m
                _q_m = {k: v[0] for k, v in _up_m.parse_qs(
                    self.path.split("?", 1)[1] if "?" in self.path else "").items()}
            except Exception:
                _q_m = {}
            try:
                from monitor import api as _mon_api
                _fn = _mon_api.GET_ROUTES.get(path)
                if _fn is None:
                    return self._send_json({"ok": False, "error": f"未知监控接口: {path}",
                                            "routes": sorted(_mon_api.GET_ROUTES)}, 404)
                return self._send_json(_fn(_q_m))
            except Exception as _e:
                import traceback as _tb
                _tb.print_exc()
                return self._send_json({"ok": False, "error": "监控接口异常: " + str(_e)}, 500)
        if path in ("/api/live/sql_catalog", "/api/live/sql_tables", "/api/live/sql_table"):
            # ★R697 2026-11-27（业主「参照 khQuant 增加 SQL 查询界面，组合条件查看每个库/表」）：
            #   「数据」页 Tab 9 的只读后端（deck/sql_console.py）。
            #   库/表/字段全部**运行时枚举**（sqlite_master / PRAGMA），不写死库名表名；
            #   可查范围 = config/sql_console.yaml::roots（改配置即生效，无需重启）。
            #   ★只读：查询走 POST /api/live/sql_query|sql_rows（见 do_POST），本处三个 GET 只做元信息。
            try:
                import urllib.parse as _up_sq
                _q_sq = {k: v[0] for k, v in _up_sq.parse_qs(
                    self.path.split("?", 1)[1] if "?" in self.path else "").items()}
            except Exception:
                _q_sq = {}
            try:
                from deck import sql_console as _sqc
                return self._send_json(_sqc.handle_get(path, _q_sq))
            except Exception as _e:
                import traceback as _tb
                _tb.print_exc()
                return self._send_json({"ok": False, "error": "SQL 控制台不可用：%s" % str(_e)[:160],
                                        "error_kind": "internal"}, 500)
        if path == "/api/live/tdx_catalog":   # ★2026-11-30 「通达信更新」数据源目录（快速/慢速/不可用）
            try:
                from deck import tdx_update as _tdx
                return self._send_json({"ok": True, "items": _tdx.catalog(),
                                        "status": _tdx.status()})
            except Exception as _e:
                return self._send_json({"ok": False, "error": f"通达信目录不可用：{str(_e)[:160]}"}, 500)
        if path == "/api/live/tdx_update_status":   # 后台执行进度（前端轮询）
            try:
                from deck import tdx_update as _tdx
                _st = _tdx.status()
                _st["ok"] = True
                return self._send_json(_st)
            except Exception as _e:
                return self._send_json({"ok": False, "error": f"通达信状态不可用：{str(_e)[:160]}"}, 500)
        if path == "/api/live/forward" or path == "/api/live/factors" \
                or path == "/api/live/audit" or path == "/api/live/pools" \
                or path == "/api/live/ranks" or path == "/api/live/pool" \
                or path == "/api/live/opp" or path == "/api/live/watch" \
                or path == "/api/live/holdings" or path == "/api/live/tech" \
                or path == "/api/live/chain" or path == "/api/live/review" \
                or path == "/api/live/alerts" or path == "/api/live/funnel" \
                or path == "/api/live/actions" or path == "/api/live/brief" \
                or path == "/api/live/calendar" or path == "/api/live/validation" \
                or path == "/api/live/strong_hits" \
                or path == "/api/live/timing_dash" \
                or path == "/api/live/factor_dash" \
                or path == "/api/live/portal_dash" \
                or path == "/api/live/factor_perf" \
                or path == "/api/live/enums" \
                or path == "/api/live/data_assets" \
                or path == "/api/live/skills" \
                or path == "/api/live/skills_brief" \
                or path == "/api/live/skills_detail" \
                or path == "/api/live/brain" \
                or path == "/api/live/brain_brief" \
                or path == "/api/live/factor_ranking" \
                or path == "/api/live/db_view" \
                or path == "/api/live/factor_ui_pack" \
                or path == "/api/live/rotation_calendar" \
                or path == "/api/live/auction" \
                or path == "/api/live/realtime" \
                or path == "/api/live/endpoints" \
                or path == "/api/live/turnlow_top" \
                or path == "/api/live/wufu_rotation" \
                or path == "/api/live/chain_refresh" \
                or path == "/api/live/execution" \
                or path == "/api/live/execution_positions" \
                or path == "/api/live/execution_orders" \
                or path == "/api/live/execution_alerts" \
                or path == "/api/live/execution_enums" \
                or path == "/api/live/avg_price" \
                or path == "/api/live/avg_price_changes" \
                or path == "/api/live/factory" \
                or path == "/api/live/tdx_cmds" \
                or path == "/api/live/tdx_health" \
                or path == "/api/live/em_cmds" \
                or path == "/api/live/em_health" \
                or path == "/api/live/factor_chain" \
                or path == "/api/live/chain_admission" \
                or path == "/api/live/moneyflow" \
                or path == "/api/live/opportunities_brief" \
                or path == "/api/live/lake_overview" \
                or path == "/api/live/task_console" \
                or path == "/api/live/task_detail" \
                or path == "/api/live/gap_audit" \
                or path == "/api/live/etf_nt":   # ★#310 数据资产 + #313 因子排名 + #319 数据库面板 + #323 因子池UI数据包 + #329 轮动日历 + #339 决策链实时更新 + #424 竞价因子 + #2026-08-14 盘中实时行情 + API接口状态 + #2026-08-15 turn_low 防守主力 + #2026-08-16 五福轮动摆件 + #执行层 委托/止损/告警数据通道 + #2026-09-29 全A平均股价 + #2026-09-30 资金流向看板 + #2026-10-04 因子工厂看板 + ★2026-10-04 ETF量化看板 + ★2026-10-06 机会池轻量口 + ★2026-10-08 数据湖概览 + ★2026-10-09 任务页
            try:
                sys.path.insert(0, str(BASE / "deck"))
                import live_api
                # ★执行层数据通道（execution/live_api.py）——只读，不建表不下单
                # ★2026-09-25：BASE 已在模块顶部统一插入 sys.path，原「导入失败再插路径重试」
                #   的两段式写法已无意义 → 合并为一次导入。
                from execution import live_api as exec_live
                # ★R711 技能/Agent 生态注册表（只读生成物）
                from deck import skill_live
                # ★R712 量化大脑状态（只读聚合）
                from deck import brain_live
                _fn = path.split("/")[-1]
                if _fn == "ranks":
                    from data.rank_live import compute
                    return self._send_json(compute())
                if _fn == "avg_price":
                    # ★2026-09-30 行业板块筛选：/api/live/avg_price?sector=<板块代码>
                    #   ★2026-10-01 起缺省真源＝同花顺行业：ALL / 881xxx.TI（同花顺行业 90）
                    #     / 884xxx.TI（同花顺细分行业 230）；切申万后为 L1-<名> / 801xxx.SI。
                    #   板块清单与层级标签（sector_level_labels）随响应动态下发，前端不硬编码。
                    import urllib.parse as _up
                    _q = _up.parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
                    _sec = (_q.get("sector") or [None])[0]
                    return self._send_json(live_api.live_avg_price(_sec))
                if _fn == "avg_price_changes":
                    # ★2026-10-06 A股+各行业板块「区间涨跌幅」矩阵（大盘页「月度增幅」下方新卡片）：
                    #   /api/live/avg_price_changes[?custom=起~止]
                    #   预设区间清单由 config/params.yaml::avg_price.ranges 动态下发，前端零硬编码；
                    #   custom 追加一列自定义区间（前端每次只带一个，重复调用即替换该列）。
                    import urllib.parse as _upc
                    _qc = _upc.parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
                    _cus = (_qc.get("custom") or [None])[0]
                    return self._send_json(live_api.live_avg_price_changes(_cus))
                if _fn == "opportunities_brief":
                    # ★2026-10-06 F-13（后端侧）：机会池**轻量只读**口 —— 控制页 buildSnapshot 只要
                    #   前 15 条的 code/name/otype_name/score，却拉了 1,338,620 B 的整包 /api/pool。
                    #   同源：复用 /api/pool 的同一个文件解析器 `_latest_pool_path()`（同文件、同顺序）。
                    #   参数：limit 非法/越界**夹紧**到 [1,200]（缺省 20）——非法输入绝不 500。
                    import urllib.parse as _upb
                    _qb = _upb.parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
                    _lim = (_qb.get("limit") or [None])[0]
                    return self._send_json(
                        live_api.live_opportunities_brief(_latest_pool_path(), _lim))
                if _fn == "moneyflow":
                    # ★2026-09-30 资金流向看板：view=market/sector/detail/stock/board
                    #   行业清单、板块类型、周期选项都由接口下发，前端零硬编码。
                    import urllib.parse as _up2
                    _q = _up2.parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
                    def _g(k, dv=None):
                        return (_q.get(k) or [dv])[0]
                    try:
                        _pd = int(_g("period", "1") or 1)
                    except (TypeError, ValueError):
                        _pd = 1
                    try:
                        _lm = int(_g("limit", "0") or 0)
                    except (TypeError, ValueError):
                        _lm = 0
                    try:
                        _dy = int(_g("days", "250") or 250)
                    except (TypeError, ValueError):
                        _dy = 250
                    return self._send_json(live_api.live_moneyflow(
                        _g("view", "market"), level=_g("level", "l1"), period=_pd,
                        sector=_g("sector"), order=_g("order", "in"), limit=_lm,
                        board_type=_g("board_type", "industry"), bperiod=_g("bperiod", "today"),
                        days=_dy))
                if _fn == "etf_nt":
                    # ★2026-10-04 ETF量化看板（「资金」页 → ETF量化看板 Tab）
                    #   view=overview（KPI+合计份额序列+指数叠加）/ list（持仓明细）/ detail（单只 ETF）
                    #   ★只读：数据来自 data/build_etf_nt.py 产出的 etf_nt.db；本接口不触发抓取。
                    import urllib.parse as _up3
                    _q3 = _up3.parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
                    def _g3(k, dv=None):
                        return (_q3.get(k) or [dv])[0]
                    try:
                        _rg = int(_g3("range", "250") or 250)
                    except (TypeError, ValueError):
                        _rg = 250
                    return self._send_json(live_api.live_etf_nt(
                        _g3("view", "overview"), code=_g3("code"), rng=_rg))
                if _fn == "gap_audit":
                    # ★R707 数据湖概览 → 「缺口清单」：只读 tools/audit_gaps.py 的产物 +
                    #   config/gap_audit.yaml 的补下载通道；本接口不触发任何任务。
                    return self._send_json(live_api.live_gap_audit())
                if _fn == "lake_overview":
                    # ★2026-10-08 数据页新 Tab「数据湖概览」（运行正常 / 覆盖热力 / 数据层）。
                    #   ?days=N = 只回矩阵尾部 N 个交易日（缺省用矩阵 window.default_days）；
                    #   ★只读 data/build_lake_matrix.py 的产物，**不现算矩阵**（见 live_api 注释）。
                    import urllib.parse as _up5
                    _q5 = _up5.parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
                    return self._send_json(live_api.live_lake_overview((_q5.get("days") or [None])[0]))
                if _fn == "task_console":
                    # ★2026-10-09 数据页新 Tab「任务」（在「数据湖概览」之后）：
                    #   所有定时任务的 名称 / 定时启动时间 / 本日完成进度(%) / 手动触发。
                    #   ★只读：任务清单 config/tasks.yaml、台账 logs/task_runs.jsonl、计划任务状态 schtasks
                    #   ⇒ 接口不触发任何任务（触发走 POST /api/task_trigger）。
                    return self._send_json(live_api.live_task_console())
                if _fn == "skills_detail":
                    # ★R711：单条技能/Agent 详情（?name=）；只读生成物，未找到给 ok=false
                    import urllib.parse as _upt2
                    _qs = _upt2.parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
                    return self._send_json(skill_live.live_skills_detail((_qs.get("name") or [None])[0]))
                if _fn == "task_detail":
                    # ★2026-11-18 R361：单任务详情（「任务」页「详情」弹窗）——
                    #   步骤时间线 + 最近一次 + 日志尾。只读；绝不触发任务。
                    import urllib.parse as _upt
                    _qt = _upt.parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
                    return self._send_json(live_api.live_task_detail(
                        (_qt.get("name") or [None])[0], (_qt.get("lines") or [None])[0]))
                fn = {"forward": live_api.live_forward, "factors": live_api.live_factors,
                      "audit": live_api.live_audit, "pools": live_api.live_pools,
                      "opp": live_api.live_opp, "watch": live_api.live_watch,
                      "holdings": live_api.live_holdings, "tech": live_api.live_tech,
                      "pool": live_api.live_pool, "chain": live_api.live_chain,
                      "review": live_api.live_review, "alerts": live_api.live_alerts,
                      "funnel": live_api.live_funnel, "actions": live_api.live_actions,
                      "brief": live_api.live_brief, "calendar": live_api.live_calendar,
                      "validation": live_api.live_validation,
                      "strong_hits": live_api.live_strong_hits,
                      "timing_dash": live_api.live_timing_dash,
                      "factor_dash": live_api.live_factor_dash,
                      "portal_dash": live_api.live_portal_dash,
                      "factor_perf": live_api.live_factor_perf,
                      "enums": live_api.live_enums,
                      "data_assets": live_api.live_data_assets,
                      # ★R711 技能/Agent 生态（注册表快照；只读）
                      "skills": skill_live.live_skills,
                      "skills_brief": skill_live.live_skills_brief,
                      # ★R712 量化大脑（议程/记忆/最近一轮/池/技能）
                      "brain": brain_live.live_brain,
                      "brain_brief": brain_live.live_brain_brief,
                      "factor_ranking": live_api.live_factor_ranking,
                      "db_view": live_api.live_db_view,
                      "factor_ui_pack": live_api.live_factor_ui_pack,
                      "rotation_calendar": live_api.live_rotation_calendar,
                      "auction": live_api.live_auction,
                      "realtime": live_api.live_realtime,   # ★2026-08-14 盘中实时行情
                      "endpoints": live_api.live_endpoints,   # ★2026-08-14 API接口状态探测
                      "turnlow_top": live_api.live_turnlow_top,   # ★2026-08-15 turn_low 防守主力参考
                      "wufu_rotation": live_api.live_wufu_rotation,   # ★2026-08-16 五福轮动门户摆件
                      "chain_refresh": live_api.live_chain_refresh,
                      # ★执行层（委托 / 止损 / 告警 / 枚举）
                      "execution": exec_live.live_execution,
                      "execution_positions": exec_live.live_execution_positions,
                      "execution_orders": exec_live.live_execution_orders,
                      "execution_alerts": exec_live.live_execution_alerts,
                      "execution_enums": exec_live.live_execution_enums,
                      # ★2026-09-29 平均股价日频序列；★2026-11-28 全A 主口径＝通达信 880003（830000 仅兼容）
                      "avg_price": live_api.live_avg_price,
                      # ★2026-10-04 因子工厂（AlphaGPT 蒸馏）看板（只读展示，不触发挖矿）
                      "factory": live_api.live_factory,
                      # ★2026-10-05 因子链回测（五阶段）× 因子工厂整合关联的数据出口
                      #   （「因子」页 /factors 与「工厂」页 /factory 共用一份成绩单）
                      "factor_chain": live_api.live_factor_chain,
                      # ★2026-10-05 因子链**准入裁决 + 池登记状态**（回答"接上消费链没有"）
                      #   来源：promotion_latest.json + factor_pool.db::factors（均只读）
                      "chain_admission": live_api.live_chain_admission,
                      # ★R731 通达信桥接：只读命令组（tdx: 段）
                      "tdx_cmds": live_api.live_tdx_cmds,
                      "tdx_health": live_api.live_tdx_health,
                      "em_cmds": live_api.live_em_cmds,
                      "em_health": live_api.live_em_health}[_fn]
                if _fn == "opp":
                    # ·★2026-10-07 R6：`?lite=1` → 轻量投影（去掉只在展开时才渲染的
                    #   `factor_eff`/`evidence` 等）。默认**不带**该参数仍返回完整字段，
                    #   行为向后兼容（展开视图不受影响）。取证见 _tmp/audit_r6。
                    import urllib.parse as _upo
                    _qo = _upo.parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
                    _lite = str((_qo.get("lite") or ["0"])[0]).lower() in ("1", "true", "yes")
                    return self._send_json(live_api.live_opp(lite=_lite))
                return self._send_json(fn())
            except Exception as e:
                # ★2026-08-14 调试：live API 500 打印完整堆栈（排查 float-datetime）
                try:
                    import traceback as _tb
                    _tb.print_exc()
                except Exception:
                    pass
                return self._send_json({"error": str(e)}, 500)
        if path == "/api/export_data":   # ★2026-08-12 用户需求#179：数据导出中心（Excel + 海报）
            # ★2026-10-06 F-20 RE-2：**GET 已改只读**——原实现在 GET 里
            #   `subprocess.run([python, report/export_center.py], timeout=180)` 并写盘
            #   `output/data_export_*.xlsx` + `output/data_poster_*.html` ⇒ 爬虫/检查器/误点
            #   都会产出新文件（跑一次 `deck/check_ui_fields.py report` 就多一对）。
            #   现在 GET 只回**最近导出物清单**（纯 glob+stat，见 `_export_manifest`）；
            #   生产走 `do_POST /api/export_data`（同源闸门 + `_EXPORT_LOCK`）。
            return self._send_json(_export_manifest())
        if path.startswith("/dl/"):   # ★2026-08-12 #179：导出文件下载（/dl/data_export_xxx.xlsx）
            _name = path.split("/", 2)[2]
            # ★2026-09-24 安全修复：原实现把用户输入直接拼进 output/ → `/dl/../config/params.yaml`
            #   实测 200 读到项目内任意文件（越出 output/）。改为 resolve 后必须仍在 output/ 内且是普通文件。
            _fp = None
            try:
                _fp = (OUTPUT / _name).resolve()
                _fp.relative_to(OUTPUT.resolve())
                _in_out = _fp.is_file()
            except (ValueError, OSError):
                _in_out = False
            if _in_out:
                _ct = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"                     if _name.endswith(".xlsx") else "text/html; charset=utf-8"
                return self._send(200, _fp.read_bytes(), _ct)
            return self._send(404, b"file not found")
        if path == "/api/stock_names":   # ★2026-12-01 全站股票名称/代码自动可点（名称→代码字典）
            try:
                import sqlite3 as _sq
                p = BASE / "data" / "cache" / "stock_basic.db"
                con = _sq.connect("file:%s?mode=ro" % p.as_posix(), uri=True, timeout=10)
                try:
                    rows = con.execute(
                        "SELECT code,name FROM stock_basic WHERE name IS NOT NULL AND name<>''").fetchall()
                finally:
                    con.close()
                by_code, name_count = {}, {}
                for code, name in rows:
                    c6 = str(code).split(".")[0]
                    nm = str(name).strip()
                    if len(c6) != 6 or not nm:
                        continue
                    by_code[c6] = nm
                    name_count[nm] = name_count.get(nm, 0) + 1
                by_name = {nm: c6 for c6, nm in by_code.items() if name_count.get(nm) == 1}
                return self._send_json({"ok": True, "n": len(by_code),
                                        "by_code": by_code, "by_name": by_name})
            except Exception as e:  # noqa: BLE001
                return self._send_json({"ok": False, "error": str(e)}, 500)
        if path == "/api/stock_kline":   # ★2026-12-01 个股日K线（决策卡片点击弹窗）
            try:
                import urllib.parse
                q = urllib.parse.parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
                code = (q.get("code") or [""])[0].strip()
                try:
                    days = int((q.get("days") or ["180"])[0])
                except ValueError:
                    days = 180
                if not code:
                    return self._send_json({"ok": False, "error": "需要 ?code=6位代码"}, 400)
                from deck.stock_kline import get as _kline
                r = _kline(code, days)
                return self._send_json(r, 200 if r.get("ok") else 404)
            except Exception as e:  # noqa: BLE001
                return self._send_json({"ok": False, "error": str(e)}, 500)
        if path == "/api/stock_check":   # ★2026-08-10 个股交叉评级（GET ?code=000650）
            try:
                import urllib.parse
                q = urllib.parse.parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
                code = (q.get("code") or [""])[0].strip()
                if not code:
                    return self._send_json({"ok": False, "error": "需要 ?code=股票代码或名称（如 000650 / 贵州茅台）"}, 400)
                # ★2026-09-14 名称搜索：非 6 位码时按 stock_basic.name 解析
                _code6, _cands = _resolve_stock_query(code)
                if _code6 is None:
                    if _cands:
                        return self._send_json({"ok": False, "ambiguous": True, "query": code,
                                                "candidates": _cands,
                                                "error": "匹配到 %d 只股票，请选择" % len(_cands)}, 409)
                    return self._send_json({"ok": False, "error": "未找到「%s」：既不是 6 位代码，也不匹配任何股票名称" % code}, 404)
                code = _code6
                # ★2026-08-10 性能：同 code 60s 缓存（重复查询秒回；数据源更新后自动过期）
                _now_sc = time.time()
                _c = self._sc_cache.get(code)
                if _c and _now_sc - _c[0] < 60:
                    return self._send_json(_c[1])
                from factors.opportunities.stock_check import check
                _r = check(code)
                # ★2026-09-24 修复：`_resolve_stock_query` 对 `^\d{6}` 只做前缀匹配，超长/带尾巴的
                #   输入（如 000001XXXX1）会原样落在这里当键 → 类变量 _sc_cache 无上限增长
                #   （每请求一个新键）。只缓存规范 6 位代码，正常查询行为不变。
                if re.fullmatch(r"\d{6}", code):
                    self._sc_cache[code] = (_now_sc, _r)
                return self._send_json(_r)
            except Exception as e:
                return self._send_json({"error": str(e)}, 500)
        if path == "/dashboard_stockcheck.html":   # ★2026-08-10 个股检测页
            p = BASE / "deck" / "stockcheck.html"
            return self._send(200, p.read_bytes() if p.exists() else b"stockcheck.html missing", "text/html; charset=utf-8")
        if path == "/dashboard_actions.html":   # ★2026-08-10 待处理面板（止损触发/待审批 Pitch/新突破）
            p = _latest_page("dashboard_actions_*.html", fallback="dashboard_actions.html")
            return self._send(200, p.read_bytes() if p.exists() else b"dashboard_actions.html missing", "text/html; charset=utf-8")
        if path == "/dashboard_backtest.html":   # ★2026-08-10 B3 回测页（17 年验证 + 模拟盘 + 竞价反信号）
            p = _latest_page("dashboard_backtest_*.html", fallback="dashboard_backtest.html")
            return self._send(200, p.read_bytes() if p.exists() else b"dashboard_backtest.html missing", "text/html; charset=utf-8")
        if path == "/dashboard_ranks.html":   # ★2026-08-10 涨跌幅榜 + 引擎/风控对照
            p = BASE / "deck" / "ranks.html"
            return self._send(200, p.read_bytes() if p.exists() else b"ranks.html missing", "text/html; charset=utf-8")
        if path == "/dashboard_live.html":   # ★2026-08-10 实时系统状态面板
            p = _latest_page("dashboard_live_*.html", fallback="dashboard_live.html")
            return self._send(200, p.read_bytes() if p.exists() else b"dashboard_live.html missing", "text/html; charset=utf-8")
        if path == "/api/tech_pitch":   # ★2026-08-10 科技突破 Pitch 池
            import glob as _glob
            files = sorted(_glob.glob(str(BASE / "logs" / "tech_pitch_*.json")), key=lambda x: Path(x).stat().st_mtime)
            if not files:
                return self._send_json({"error": "科技池未生成（运行 tech_pitch.py）"}, 404)
            # ★2026-09-24 修复：原实现 json.loads 无保护——最新 tech_pitch_*.json 正在被写
            #   （半截 JSON）时 JSONDecodeError 直接冲出 do_GET，客户端拿不到任何响应（连接被断）。
            try:
                return self._send_json(json.loads(Path(files[-1]).read_text(encoding="utf-8")))
            except Exception as e:
                return self._send_json({"error": str(e)}, 500)
        if path == "/dashboard_techpitch.html":   # ★2026-08-10 科技突破 Pitch 池页
            p = _latest_page("dashboard_techpitch_*.html", fallback="dashboard_techpitch.html")
            return self._send(200, p.read_bytes() if p.exists() else b"dashboard_techpitch.html missing", "text/html; charset=utf-8")
        if path == "/api/winrates":
            # ★2026-09-13 容错：本机未跑全历史滚动回测（重型，小时级）时原实现 404
            #   → 前端胜率区块拿不到数据、health_scan 报 API 失败。
            #   改为：有真实回测文件用真实值；没有则返回 registry 的 17 年实证基准
            #   并标 source=default_calibrated（宁可显示“基准口径”也不断接前端）。
            try:
                import glob as _glw
                _cand = [Path(x) for x in _glw.glob(str(LOGS / "opportunity_winrates*.json"))
                         + _glw.glob(str(LOGS / "opp_winrates_*.json"))]
                _cand = [c for c in _cand if not any(t in c.name for t in ("test", "_old", "calib"))]
                _cand.sort(key=lambda x: x.stat().st_mtime)
                if _cand:
                    _d = json.loads(_cand[-1].read_text(encoding="utf-8"))
                    _d.setdefault("source", "rolling_backtest")
                    _d["file"] = _cand[-1].name
                    return self._send_json(_d)
                # ★2026-09-24 曾在本分支缺 sys.path.insert(0, str(BASE)) → 冷启动首请求
                #   ModuleNotFoundError('factors') 必 500。★2026-09-25 起 BASE 统一在模块
                #   顶部插入一次，本分支的重复插入已清理（见模块顶部说明）。
                from factors.opportunities.registry import (
                    DEFAULT_WINRATES, DEFAULT_WINRATES_NOTE)
                return self._send_json({
                    "date": None,
                    "source": "default_calibrated",
                    "note": DEFAULT_WINRATES_NOTE,
                    "hint": "未跑全历史滚动回测（factors/opportunities/backtest_winrate.py），"
                            "当前显示 17 年实证基准胜率（同 scan.py 评分口径）",
                    "results": {ot: {"6": {"n": 0, "winrate": wr, "avg_ret": None}}
                                for ot, wr in DEFAULT_WINRATES.items()},
                })
            except Exception as e:
                return self._send_json({"error": str(e)}, 500)
        if path in ROUTES:
            f = _resolve_route(path)
            if f is None or not f.exists():
                # ★2026-08-11 审批链路修复：/api/decisions 无文件时返回 []（前端审批页依赖空数组初始化）
                if path == "/api/decisions":
                    return self._send_json([])
                # ★2026-10-04 修（C3/MEDIUM-7）：404 不能只说"先运行对应产出脚本"（等于没有指引）——
                #   逐条给出**可执行的产出命令**；未登记的路由保留通用兜底。
                _producer = {
                    "/api/audit": "python risk/data_audit.py（写 report/data_audit_report_<ts>.{json,md}；dev_auto 每 4h 自动跑）",
                    "/api/winrates": "python factors/opportunities/backtest_winrate.py（重型/小时级）",
                    "/api/pool": "python factors/opportunities/scan.py --pitch",
                    "/api/pitch_track": "python factors/opportunities/pitch_track.py（等日链）",
                }.get(path, "先运行对应产出脚本")
                return self._send_json({"error": f"文件不存在: {f.name if f else path}",
                                        "hint": _producer, "route": path,
                                        "code": "artifact_missing"}, 404)
            try:
                return self._send_json(json.loads(f.read_text(encoding="utf-8")))
            except Exception as e:
                return self._send_json({"error": str(e)}, 500)
        if path == "/api/daily_report":   # ★#298 日报（GET：最新 report/daily_report_*.md 转 JSON——v2 日报页）
            try:
                import glob as _gr
                _fs = sorted(_gr.glob(str(BASE / "report" / "daily_report_*.md")), key=lambda x: Path(x).stat().st_mtime)
                if not _fs:
                    return self._send_json({"ok": False, "error": "日报未生成（等 19:00 自动化）"}, 404)
                _md = Path(_fs[-1]).read_text(encoding="utf-8")
                _date = re.search(r"daily_report_(\d{4}-\d{2}-\d{2})\.md", _fs[-1]).group(1) if re.search(r"daily_report_(\d{4}-\d{2}-\d{2})\.md", _fs[-1]) else ""
                return self._send_json({"ok": True, "date": _date, "markdown": _md,
                                        "path": _fs[-1]})
            except Exception as e:
                return self._send_json({"error": str(e)}, 500)
        if path == "/api/market_kb":   # ★#294 市场知识库 AI 视图（GET：report/market_kb_dump.json——知识库 AI 每日分析输入）
            try:
                _f = BASE / "report" / "market_kb_dump.json"
                if not _f.exists():
                    return self._send_json({"error": "market_kb_dump.json 未生成（跑 data/build_market_kb.py 或等日链）"}, 404)
                return self._send(200, _f.read_bytes(), "application/json; charset=utf-8")
            except Exception as e:
                return self._send_json({"error": str(e)}, 500)
        if path == "/api/ai/insights":   # ★#294 AI 复盘读取（GET：知识库 AI 读历史结论 + 远期表现）
            try:
                from factors.opportunities.pitch_track import load_latest
                pool = load_latest()
                insights = []
                _f = BASE / "logs" / "ai_insights.json"
                if _f.exists():
                    # ★2026-11-17：该文件也可能被云盘变成占位（读时 OSError / 内容坏）。
                    #   原实现直接 json.loads ⇒ 整个 /api/ai/insights 500（页面报错）。
                    #   改为"读不出就按暂无历史"，并打印真因。
                    try:
                        insights = json.loads(_f.read_text(encoding="utf-8"))
                    except (OSError, ValueError) as _e:
                        insights = []
                        print(f"[ai/insights] 读取失败（按空处理）：{_e}")
                ai_entries = [e for e in pool["entries"] if e.get("pool_type") == "ai_select"]
                return self._send_json({"ok": True, "n_insights": len(insights),
                                        "insights": insights[-100:],
                                        "ai_pool": ai_entries,
                                        "n_ai_pool": len(ai_entries)})
            except Exception as e:
                return self._send_json({"error": str(e)}, 500)
        if path == "/api/pitch_track_pools":   # ★2026-08-15 主观多池远期：5 池分组汇总（A/B/C/D + 牛散按决策者）
            try:
                from factors.opportunities.pitch_track import summary_by_pool
                return self._send_json({"ok": True, **summary_by_pool()})
            except Exception as e:
                return self._send_json({"error": str(e)}, 500)
        if path == "/api/etf_map/status":   # ★2026-10-06 P-F-14：ETF 映射刷新状态（只读）
            return self._send_json(_etf_map_status())
        # ★2026-10-06 P-F-10：POST-only 路由被 GET 命中 → 405 + Allow（不吞成 404）
        if path in _POST_ONLY_PATHS:
            self.send_response(405)
            self.send_header("Allow", "POST, OPTIONS")
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        return self._send_json({"error": f"未知路由 {path}"}, 404)

    def do_OPTIONS(self):
        """★2026-10-06 F-4：CORS 预检的显式处理（原实现落到 BaseHTTPRequestHandler 的 501）。

        为什么必须自己接（否则会**弄坏控制页**）：跨源预检被浏览器缓存 600s，但
        **同源** `fetch(..., {method:'POST', headers:{'Content-Type':'application/json'}})` 在
        当前浏览器里同样会先发 OPTIONS ⇒ 如果这里回 501 或 403，控制页的
        `hzPost('/api/proxy/quant/chat2')`（发送命令）会在预检阶段就被浏览器拦掉。
        故：同源 ⇒ 204（不回任何 CORS 头，同源不需要）；跨源 ⇒ 403 且不回 CORS 头
        （不发给上游，避免为被拒来源做预检）。
        """
        if self.path.split("?")[0].startswith("/api/proxy/"):
            if not _same_origin_ok(self.headers.get("Origin"), self.headers.get("Referer")):
                return self._send_json(
                    {"ok": False, "error": "跨源请求被拒绝：/api/proxy/* 仅限本机同源（http://127.0.0.1:8787）访问"},
                    403)
            try:
                self.send_response(204)
                self.send_header("Content-Length", "0")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
            except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError, TimeoutError):
                pass
            return
        # 其余路径维持原行为（BaseHTTPRequestHandler 默认 501）
        return self._send_json({"error": f"不支持 OPTIONS {self.path}"}, 501)

    def do_POST(self):
        # ★2026-11-27 P0-3：Agent 最小权限网关（默认 enabled=false ⇒ 零行为变化）
        try:
            from deck.agent_gateway import enforce as _ag_enforce
        except Exception:
            try:
                from agent_gateway import enforce as _ag_enforce
            except Exception:
                _ag_enforce = None
        if _ag_enforce is not None and not _ag_enforce(self):
            return

        path = self.path.split("?")[0]
        if path in ("/api/live/sql_query", "/api/live/sql_rows"):
            # ★R697 SQL 查询控制台（只读查询；POST 只为承载较长的 SQL/条件 JSON）：
            #   语句白名单 + 只读连接 + 行数上限 + 超时都在 deck/sql_console.py 内执行。
            #   不接受 GET：SQL 可能很长（URL 长度限制），也避免爬虫/预取误触发扫描。
            try:
                _body_sq = self._read_json()
            except Exception as _e:
                return self._send_json({"ok": False, "error_kind": "bad_request",
                                        "error": "请求体不是合法 JSON：%s" % str(_e)[:160]}, 400)
            try:
                from deck import sql_console as _sqc
                return self._send_json(_sqc.handle_post(path, _body_sq))
            except Exception as _e:
                import traceback as _tb
                _tb.print_exc()
                return self._send_json({"ok": False, "error_kind": "internal",
                                        "error": "SQL 控制台不可用：%s" % str(_e)[:160]}, 500)
        if path.startswith("/api/proxy/"):   # ★2026-08-16 反向代理 POST → :3080（删除/批量/清空/发送全走这里）
            # ★2026-10-06 F-4：跨源闸门（写面优先）——带 Origin/Referer 且非本机同源 ⇒ 403 且不回 CORS 头
            if not _same_origin_ok(self.headers.get("Origin"), self.headers.get("Referer")):
                return self._send_json(
                    {"ok": False, "error": "跨源请求被拒绝：/api/proxy/* 仅限本机同源（http://127.0.0.1:8787）访问"},
                    403)
            import urllib.request as _ur
            import urllib.error as _ue
            _tgt = "http://127.0.0.1:3080/" + path[len("/api/proxy/"):]
            # ★2026-10-06 F-16①：**请求体不是合法 JSON ⇒ 客户端错误 400**（原实现落入下面的
            #   `except Exception` 变 502，把客户端错误报成网关故障）。合法体仍原样转发。
            try:
                _body = self._read_json()
            except json.JSONDecodeError as _e:
                return self._send_json({"ok": False, "error": "bad json body",
                                        "detail": "请求体不是合法 JSON：" + str(_e)[:160]}, 400)
            except Exception as _e:      # 长度撒谎/超限/短读/超时：同属客户端错误，不是网关故障
                return self._send_json({"ok": False, "error": "bad request body",
                                        "detail": str(_e)[:160]}, 400)
            # ★2026-10-06 F-16②：lock/unlock **存在性前置校验**（不存在的 id ⇒ 404 且不转发，
            #   避免幽灵 id 被上游写进解锁名单）。查不到名单 ⇒ 不误拦（_ex is None）。
            if path in _PROXY_SESSION_CHECK_PATHS:
                _sid = str(_body.get("sessionId") or "").strip() if isinstance(_body, dict) else ""
                if _sid:
                    _ex = _proxy_session_exists(_sid)
                    if _ex is False:
                        print("[deck] %s 拒绝：会话不存在 %s（未转发上游、未写任何名单）"
                              % (path, _sid), flush=True)
                        return self._send_json(
                            {"ok": False, "error": "会话不存在：" + _sid, "sessionId": _sid,
                             "validated": "deck-sessions", "hint": "id 取自 GET /api/proxy/quant/sessions"},
                            404)
            try:
                _req = _ur.Request(_tgt, data=json.dumps(_body).encode("utf-8"),
                                   headers={"Content-Type": "application/json"})
                _r = _ur.urlopen(_req, timeout=60)
                _data = _r.read()
                try:
                    return self._send_json(json.loads(_data.decode("utf-8")))
                except Exception:
                    return self._raw_pass(_r.status, _r.headers.get("Content-Type", "application/json"), _data)
            except _ue.HTTPError as e:
                _d = e.read()
                try:
                    return self._send_json(json.loads(_d.decode("utf-8")), e.code)
                except Exception:
                    return self._send_json({"ok": False, "error": "proxy upstream " + str(e.code)}, e.code)
            except Exception as e:
                return self._send_json({"ok": False, "error": "proxy: " + str(e)}, 502)
        if path == "/api/harness/refresh":   # ★2026-10-06 F-7：快照"生产"的独立入口（GET 不再生产）
            #   只允许同源调用（防跨源网页通过本机服务触发子进程/写盘）；生产逻辑仍走
            #   既有生产者 scripts/harness_state.py（保留 agent 手写的 goal/rounds）。
            if not _same_origin_ok(self.headers.get("Origin"), self.headers.get("Referer")):
                return self._send_json(
                    {"ok": False, "error": "跨源请求被拒绝：/api/harness/refresh 仅限本机同源访问"}, 403)
            try:
                # ★F-7b：与后台刷新线程共用同一把锁（两条路径都写 output/harness_state.json）
                with _HARNESS_STATE_LOCK:
                    r = _produce_harness_state()
                if r is None:
                    return self._send_json(
                        {"ok": False, "error": "快照生产者不可用：scripts/harness_state.py 缺失或执行失败",
                         "hint": "手动复算：python scripts/harness_state.py"}, 500)
                return self._send_json({"ok": True, "produced": True,
                                        "path": str(HARNESS_STATE.relative_to(BASE)).replace("\\", "/")})
            except Exception as e:
                return self._send_json({"ok": False, "error": str(e)}, 500)
        if path == "/api/live/tdx_update":   # ★2026-11-30 「通达信更新」后台执行（数据/任务页共用）
            if not _same_origin_ok(self.headers.get("Origin"), self.headers.get("Referer")):
                return self._send_json(
                    {"ok": False, "error": "跨源请求被拒绝：/api/live/tdx_update（写操作）仅限本机同源访问"}, 403)
            try:
                _body_t = self._read_json() or {}
            except Exception:
                _body_t = {}
            _keys = (_body_t or {}).get("items")
            if not isinstance(_keys, list):
                _keys = []
            if not _keys:
                try:
                    from deck import tdx_update as _tdx0
                    _keys = [x["key"] for x in _tdx0.catalog() if x.get("quick") and x.get("available")]
                except Exception:
                    _keys = []
            try:
                from deck import tdx_update as _tdx
                _r = _tdx.start(_keys)
                return self._send_json(_r, 200)
            except Exception as _e:
                import traceback as _tb
                _tb.print_exc()
                return self._send_json({"ok": False, "error": f"通达信更新启动失败：{str(_e)[:160]}"}, 500)
        if path == "/api/live/tdx_watchlist":   # ★2026-12-01 加入通达信自选股（写 zxg.blk）
            if not _same_origin_ok(self.headers.get("Origin"), self.headers.get("Referer")):
                return self._send_json(
                    {"ok": False, "error": "跨源请求被拒绝：仅限本机同源访问"}, 403)
            try:
                body = self._read_json() or {}
            except Exception as e:  # noqa: BLE001
                return self._send_json({"ok": False, "error": f"请求体不是 JSON：{str(e)[:80]}"}, 400)
            code = str(body.get("code") or "").strip()
            if not code:
                return self._send_json({"ok": False, "error": "需要 code"}, 400)
            try:
                from deck.tdx_watchlist import add as _zxg_add
                r = _zxg_add(code)
                return self._send_json(r, 200 if r.get("ok") else 400)
            except ValueError as e:
                return self._send_json({"ok": False, "error": str(e)}, 400)
            except Exception as e:  # noqa: BLE001
                return self._send_json({"ok": False, "error": str(e)}, 500)
        if path == "/api/live/avg_price_refresh":   # ★2026-11-30 大盘页「更新 880003」一键更新
            #   打开通达信终端后点击：走 7709 行情（eltdx）取最近 60 根日线 + 实时快照，
            #   盘中=当前 OHLC、收盘后=当日最终；失败回退终端 .day。写库后接口缓存按 mtime 失效。
            if not _same_origin_ok(self.headers.get("Origin"), self.headers.get("Referer")):
                return self._send_json(
                    {"ok": False, "error": "跨源请求被拒绝：/api/live/avg_price_refresh（写操作）仅限本机同源访问"}, 403)
            try:
                _body_a = self._read_json() or {}
            except Exception:
                _body_a = {}
            try:
                _days = int((_body_a or {}).get("days") or 60)
            except Exception:
                _days = 60
            _days = max(5, min(_days, 120))
            if not _AVG_PRICE_UPDATE_LOCK.acquire(blocking=False):
                return self._send_json(
                    {"ok": False, "busy": True, "error": "另一次 880003 更新正在进行，请稍后重试"}, 200)
            try:
                from data.update_tdx_avg_price import update as _upd_880003
                _r = _upd_880003(days=_days, fallback=bool((_body_a or {}).get("fallback", True)))
                # ★业务失败也回 200（body.ok=false）：前端才能读到 error 文案，而不是只看到 HTTP 502
                return self._send_json(_r, 200)
            except Exception as _e:
                import traceback as _tb
                _tb.print_exc()
                return self._send_json({"ok": False, "error": f"880003 更新失败：{str(_e)[:180]}"}, 500)
            finally:
                _AVG_PRICE_UPDATE_LOCK.release()
        if path == "/api/etf_map/refresh":   # ★2026-10-06 P-F-14：ETF 映射「立即更新」
            #   同源闸门 + 服务端锁（同 F-7 / F-20）。进程要跑 2-5 分钟（akshare 逐只增量；2026-10-06 实测 2.2 分钟），
            #   故 POST 立即返回 202，前端用 GET /api/etf_map/status 轮询 busy/exit_code/log_tail。
            #   默认 --skip-if-fresh（产物数据日已最新 ⇒ 秒级跳过，避免无意义连网）；
            #   请求体 {"force": true} 可强制全量重算。
            if not _same_origin_ok(self.headers.get("Origin"), self.headers.get("Referer")):
                return self._send_json(
                    {"ok": False, "error": "跨源请求被拒绝：/api/etf_map/refresh（写操作）仅限本机同源访问"}, 403)
            try:
                _body_e = self._read_json() or {}
            except Exception:
                _body_e = {}
            force = bool(_body_e.get("force")) if isinstance(_body_e, dict) else False
            with _ETF_MAP_LOCK:
                if ETF_MAP_STATE.get("busy"):
                    return self._send_json(
                        {"ok": False, "busy": True, "error": "另一次 ETF 映射更新正在进行中，请稍后重试",
                         "refresh": {k: v for k, v in ETF_MAP_STATE.items() if k != "log"}}, 429)
                ETF_MAP_STATE.update({"busy": True, "force": force,
                                      "started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                                      "finished_at": None, "exit_code": None, "log": "",
                                      "trigger": "manual-force" if force else "manual"})
            # ★2026-10-06 P-F-14b：线程启动失败必须回滚 busy，否则 429 门闩永久卡死
            #   （根因见本函数后段：那里的局部 `import threading` 曾让下一行抛 UnboundLocalError）
            try:
                threading.Thread(target=_etf_map_refresh_bg, args=(force,), daemon=True).start()
            except Exception as _e:
                with _ETF_MAP_LOCK:
                    ETF_MAP_STATE.update({"busy": False, "exit_code": -1,
                                          "finished_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                                          "log": "后台线程启动失败：%s" % _e})
                return self._send_json({"ok": False, "error": "后台线程启动失败：%s" % str(_e)[:120]}, 500)
            return self._send_json({"ok": True, "started": True, "busy": True, "force": force,
                                    "skip_if_fresh": (not force),
                                    "hint": "长耗时约 2-5 分钟（缓存缺失/网络重试时可达 10 分钟以上），请轮询 GET /api/etf_map/status"}, 202)
        # ★2026-10-06 F-20 RE-2：数据导出中心（#179）的**生产**入口——GET 已改只读，导出只走这里。
        #   闸门与纪律与 F-7 `/api/harness/refresh` 一致：同源校验 + 服务端锁（并发第二次 ⇒ 429，
        #   不重复起子进程）。响应形状与 GET 完全相同（`_export_manifest`），只多 produced=true。
        if path == "/api/export_data":
            if not _same_origin_ok(self.headers.get("Origin"), self.headers.get("Referer")):
                return self._send_json(
                    {"ok": False, "error": "跨源请求被拒绝：/api/export_data（写操作）仅限本机同源访问"}, 403)
            if not _EXPORT_LOCK.acquire(blocking=False):
                return self._send_json(
                    _export_manifest(True, ok=False, error="另一次导出正在进行中，请稍后重试"), 429)
            try:
                import subprocess as _sp_e
                _r = _sp_e.run([sys.executable, "-X", "utf8",
                                str(BASE / "report" / "export_center.py")],
                               capture_output=True, text=True, timeout=180,
                               encoding="utf-8", errors="replace")
                # ★2026-09-24 修复保留：原 `... if _r.stdout else ""` 在 stdout 只有空白行时
                #   strip() 后 splitlines() 为空列表 → [-1] IndexError → 导出成功却回 500。
                _log = ((_r.stdout or "").strip().splitlines() or [""])[-1]
                if _r.returncode != 0:
                    return self._send_json(_export_manifest(
                        True, ok=False, log=_log,
                        error="导出脚本退出码 %s：%s" % (_r.returncode, (_r.stderr or "").strip()[-200:])), 500)
                return self._send_json(_export_manifest(True, ok=True, log=_log))
            except Exception as e:
                return self._send_json(_export_manifest(True, ok=False, error=str(e)), 500)
            finally:
                _EXPORT_LOCK.release()
        # ★2026-10-03 盘中监控写操作（monitor/api.py::POST_ROUTES）——
        #   涉及写库（计划 CRUD / 生成预案）与"手动跑一轮"，默认不动外网（dry_run）。
        if path.startswith("/api/monitor/"):
            try:
                _body_m = self._read_json()
            except Exception:
                return self._send_json({"ok": False, "error": "JSON 解析失败"}, 400)
            try:
                from monitor import api as _mon_api
                _fn_m = _mon_api.POST_ROUTES.get(path)
                if _fn_m is None:
                    return self._send_json({"ok": False, "error": f"未知监控写接口: {path}",
                                            "routes": sorted(_mon_api.POST_ROUTES)}, 404)
                _r_m, _c_m = _fn_m(_body_m)
                return self._send_json(_r_m, _c_m)
            except Exception as _e:
                import traceback as _tb
                _tb.print_exc()
                return self._send_json({"ok": False, "error": "监控写操作异常: " + str(_e)}, 500)
        # ★执行层写操作（execution/write_api.py）——fail-closed：需二次确认；
        # 下单/撤单还要求 config/execution.yaml 的 enabled=true（默认 false）。
        _exec_w = _get_exec_write_routes()
        if _exec_w and path in _exec_w:
            try:
                _body = self._read_json()
            except Exception:
                return self._send_json({"ok": False, "error": "JSON 解析失败"}, 400)
            try:
                _r, _code = _exec_w[path](_body)
                return self._send_json(_r, _code)
            except Exception as _e:
                import traceback as _tb
                _tb.print_exc()
                return self._send_json({"ok": False, "error": "执行层写操作异常: " + str(_e)}, 500)
        if path == "/api/import/install":   # ★2026-08-16 导入 skill / agent 预设（assets → 运行库）
            try:
                rec = self._read_json()
                r = _install_asset(str(rec.get("type") or ""), str(rec.get("name") or ""))
                if not r.get("ok"):
                    _code = 404 if "不存在" in str(r.get("error")) else 400
                    return self._send_json(r, _code)
                r["state"] = "installed"
                return self._send_json(r)
            except Exception as e:
                return self._send_json({"ok": False, "error": str(e)}, 500)
        if path == "/api/import/sync":   # ★2026-09-14 一键补齐：缺失/过期资产全部同步进运行库
            try:
                rec = self._read_json()
                typ = str(rec.get("type") or "all")
                force = bool(rec.get("force"))
                kinds = ["skill", "preset"] if typ in ("all", "") else ([typ] if typ in ASSET_KINDS else [])
                if not kinds:
                    return self._send_json({"ok": False, "error": "type 需为 skill/preset/all"}, 400)
                done, skipped, failed = [], [], []
                for k in kinds:
                    rows, _ = _asset_rows(k)
                    for row in rows:
                        if row["state"] == "installed" and not force:
                            skipped.append(k + ":" + row["name"])
                            continue
                        r = _install_asset(k, row["name"])
                        if r.get("ok"):
                            done.append({"type": k, "name": row["name"], "was": row["state"],
                                         "target": r.get("target", "")})
                        else:
                            failed.append({"type": k, "name": row["name"], "error": r.get("error", "")})
                return self._send_json({"ok": not failed, "installed": len(done), "skipped": len(skipped),
                                        "failed": failed, "items": done,
                                        "note": "缺失/过期资产已补齐（新会话生效）；已安装项未重复覆盖"})
            except Exception as e:
                return self._send_json({"ok": False, "error": str(e)}, 500)
        if path == "/api/subj_quant/tag":   # ★2026-08-14 主观量化：录入标签 {code,name,tag,confidence,note}
            try:
                rec = self._read_json()
                from data.subj_quant import add_tag
                if not rec.get("code") or not rec.get("tag"):
                    return self._send_json({"ok": False, "error": "需要 code 和 tag"}, 400)
                add_tag(rec.get("code"), rec.get("name", ""), rec.get("tag"),
                        rec.get("confidence", 0.5), rec.get("note", ""))
                return self._send_json({"ok": True})
            except Exception as e:
                return self._send_json({"ok": False, "error": str(e)}, 500)
        if path == "/api/subj_quant/veto":   # ★2026-08-14 主观量化：录入否决 {code,name,reason}
            try:
                rec = self._read_json()
                from data.subj_quant import add_veto
                if not rec.get("code"):
                    return self._send_json({"ok": False, "error": "需要 code"}, 400)
                add_veto(rec.get("code"), rec.get("name", ""), rec.get("reason", ""))
                return self._send_json({"ok": True})
            except Exception as e:
                return self._send_json({"ok": False, "error": str(e)}, 500)
        if path == "/api/subj_quant/veto/remove":   # ★2026-08-14 主观量化：撤销否决
            try:
                rec = self._read_json()
                from data.subj_quant import remove_veto
                if not rec.get("code"):
                    return self._send_json({"ok": False, "error": "需要 code"}, 400)
                remove_veto(rec.get("code"))
                return self._send_json({"ok": True})
            except Exception as e:
                return self._send_json({"ok": False, "error": str(e)}, 500)
        if path == "/api/manual_update":   # ★2026-08-10 手动全域更新（POST 触发；自动程序运行中自动拒绝）
            try:
                from data.manual_update import start
                return self._send_json(start())
            except Exception as e:
                return self._send_json({"error": str(e)}, 500)
        if path == "/api/datasource/update":   # ★2026-10-01 「一键更新数据」（POST；数据源软件增量编排）
            try:
                rec = {}
                try:
                    rec = self._read_json() or {}
                except Exception:
                    rec = {}
                from data.datasource_bridge import start as _ds_start
                return self._send_json(_ds_start(only=rec.get("only"), full=bool(rec.get("full"))))
            except Exception as e:
                return self._send_json({"ok": False, "error": str(e)}, 500)
        if path == "/api/task_trigger":   # ★2026-10-09 「任务」页手动触发（POST；错过启动时间可补跑）
            try:
                rec = {}
                try:
                    rec = self._read_json() or {}
                except Exception:
                    rec = {}
                # 校验与后台拉起都在 live_api.start_task（manual.enabled/allowlist/未在跑/脚本存在）
                sys.path.insert(0, str(BASE / "deck"))     # 与 /api/live/* 分支同一套导入姿势
                import live_api as _la_tk
                # ★2026-10-09 二段：「scope=missed」= 一键补跑本日**全部**已错过任务
                #   （「任务」页 hero「已错过」与门户状态条胶囊共用这一个写端点，不新增路由）。
                if str(rec.get("scope") or "") == "missed":
                    return self._send_json(_la_tk.start_missed_tasks())
                # ★2026-11-19：「scope=issues」= 一键触发「运行问题清单」里可触发的全部任务
                #   （问题项来自日志失败/部分完成/跳过/错过；页面按钮与逐行「手动触发」共用本端点）。
                if str(rec.get("scope") or "") == "issues":
                    return self._send_json(_la_tk.start_issue_tasks())
                return self._send_json(_la_tk.start_task(rec.get("name")))
            except Exception as e:
                return self._send_json({"ok": False, "error": str(e)}, 500)
        if path == "/api/live/lake_refill":   # ★2026-10-15 R347 数据层「补下载」（POST）
            try:
                rec = {}
                try:
                    rec = self._read_json() or {}
                except Exception:
                    rec = {}
                # 通道真源 = config/data_coverage.yaml::refill（接口不写死脚本名）；
                # 校验链与后台拉起都在 live_api.lake_refill（manual.enabled / 通道可用 /
                # 未在跑 / 脚本在仓根内且存在），task 通道内部转调 start_task。
                sys.path.insert(0, str(BASE / "deck"))   # 与 /api/live/* 分支同一套导入姿势
                import live_api as _la_rf
                return self._send_json(_la_rf.lake_refill(rec.get("key")))
            except Exception as e:
                return self._send_json({"ok": False, "error": str(e)}, 500)
        if path == "/api/live/lake_refill_batch":   # ★2026-10-16 R348 滞后项一键补下载（POST）
            try:
                rec = {}
                try:
                    rec = self._read_json() or {}
                except Exception:
                    rec = {}
                # 「滞后项一键补下载」：把滞后数据集排进**顺序队列**（不并发），立即返回。
                # scope=lag（默认，矩阵 lag+stale）/ scope=gap（stale/missing/empty）/ keys=[...]；
                # 逐项仍走 live_api.lake_refill 的同一套校验链 + 台账 + 单飞锁 + 输出日志。
                sys.path.insert(0, str(BASE / "deck"))
                import live_api as _la_rfb
                return self._send_json(_la_rfb.lake_refill_batch(rec))
            except Exception as e:
                return self._send_json({"ok": False, "error": str(e)}, 500)
        if path == "/api/live/gap_audit_refresh":   # ★R707 一键刷新缺口状态（POST）
            try:
                sys.path.insert(0, str(BASE / "deck"))
                import live_api as _la_ga
                return self._send_json(_la_ga.gap_audit_refresh())
            except Exception as e:
                return self._send_json({"ok": False, "error": str(e)}, 500)
        if path == "/api/live/gap_refill":          # ★R707 按表补下载（POST）
            try:
                rec = {}
                try:
                    rec = self._read_json() or {}
                except Exception:
                    rec = {}
                sys.path.insert(0, str(BASE / "deck"))
                import live_api as _la_gr
                return self._send_json(_la_gr.gap_refill(rec.get("table"),
                                                         rec.get("start") or "",
                                                         rec.get("end") or ""))
            except Exception as e:
                return self._send_json({"ok": False, "error": str(e)}, 500)
        if path == "/api/decide":
            try:
                rec = self._read_json()
            except Exception:
                return self._send_json({"error": "JSON 解析失败"}, 400)
            # ★2026-10-06 P-F-11：撤回范围参数必须在下面的 setdefault **之前**取——
            #   否则补的"今天"会被当成客户端指定日期，把"删全部"的历史行为退化成"只删今天"。
            _undo_date = str(rec.get("date") or "").strip() or None
            rec.setdefault("date", datetime.now().strftime("%Y-%m-%d"))
            rec.setdefault("ts", time.strftime("%Y-%m-%d %H:%M:%S"))
            # ★2026-08-11 撤回：action=undo → 从审批历史删除该 code 记录（buy/drop 均可撤回）
            # ★2026-10-06 P-F-11：带 date 时只删「该日那一笔」，联动回退只在无剩余记录时执行；
            #   不带 date 仍是删全部（老页面/旧调用点行为不变）。
            if rec.get("action") == "undo":
                if not rec.get("code"):
                    return self._send_json({"error": "需要 code"}, 400)
                with DECIDE_LOCK:   # ★2026-08-15 并发写锁（读-改-写串行化）
                    hist = []
                    _dcur = _latest_decisions()
                    if _dcur.exists():
                        try:
                            hist = json.loads(_dcur.read_text(encoding="utf-8"))
                            if not isinstance(hist, list):
                                hist = []
                        except Exception:
                            hist = []
                    # ★2026-10-06 P-F-11：范围与联动判定抽成 _undo_plan()（纯函数，可离线回归）
                    _new_hist, _removed, _kept, _drop_mark = _undo_plan(hist, rec["code"], _undo_date)
                    try:
                        _dnew = LOGS / f"deck_decisions_{time.strftime('%Y%m%d_%H%M%S')}.json"
                        _dnew.write_text(json.dumps(_new_hist, ensure_ascii=False, indent=1), encoding="utf-8")
                    except Exception as _e:
                        return self._send_json({"ok": False, "error": f"撤回写入失败: {str(_e)[:60]}"}, 500)
                    hist = _new_hist
                # ★2026-08-11 撤回联动：异步清空远期池该 code 条目的 decided 标记 + 回退未成交持仓（与决策记录一致）
                try:
                    import threading as _th
                    def _bg_undo_all():
                        # ★2026-10-06 P-F-11：该 code 若仍有历史记录 ⇒ 不得清远期池 decided
                        #   标记、也不得回退未成交持仓（否则会抹掉旧那笔决策的联动结果）
                        if not _drop_mark:
                            return
                        try:
                            # ① 远期池 decided 清空
                            from factors.opportunities.pitch_track import load_latest as _pl, _write as _pw
                            _pool = _pl()
                            _changed = False
                            for _e in _pool.get("entries", []):
                                if _e.get("code") == rec["code"] and _e.get("decided"):
                                    _e["decided"] = ""
                                    _changed = True
                            if _changed:
                                _pw(_pool)
                            # ② 持仓回退：该 code 未成交（entry_price=None）的 holding/over_limit 移除
                            from strategy.portfolio import _load as _pl2, _save as _ps2
                            _d = _pl2()
                            _removed = 0
                            _keep = []
                            for _p in _d.get("positions", []):
                                if (_p.get("code") == rec["code"]
                                        and _p.get("entry_price") is None
                                        and _p.get("status") in ("holding", "over_limit")):
                                    _removed += 1
                                else:
                                    _keep.append(_p)
                            if _removed:
                                _d["positions"] = _keep
                                _ps2(_d)
                        except Exception:
                            pass
                    _th.Thread(target=_bg_undo_all, daemon=True).start()
                except Exception:
                    pass
                return self._send_json({"ok": True, "undo": rec["code"],
                                        "date": _undo_date or "",
                                        "removed": _removed, "kept": _kept, "total": len(hist),
                                        "rolled_back": _drop_mark})
            if not rec.get("code") or rec.get("action") not in ("buy", "drop"):
                return self._send_json({"error": "需要 code + action(buy/drop/undo)"}, 400)
            rec = {k: rec.get(k) for k in ("date", "code", "action", "ts", "note", "target", "stop")}
            # ★★L0 硬门控（2026-08-15 低频主观量化改造 · 设计书 P2-2）：
            #   防御期（择时 score<40）下 revalue/tech_sentiment 买入硬拒绝——实盘归因（因子池留言）：
            #   这两类下跌日放大亏损（T+1 归因 -1.65%~-2.18%），UI 二次确认可绕过 → 后端固化为硬规则。
            #   ★2026-09-25 fail-closed：原实现把「读分数+读类型+判定」整段包在 try/except: pass 里，
            #   择时/候选池文件损坏时异常被吞、门控被整体跳过 → 买入静默放行（与"硬规则不放开"相反）。
            #   判定逻辑抽到 _l0_gate()，读不到分数/类型一律 403 拒绝。
            _gate = _l0_gate(rec)
            if _gate:
                return self._send_json(_gate, 403)
            # ★2026-08-11 百轮#36：决策留痕——记录审批时的市场环境档位（择时系统结论）
            #   复盘时能回答"这笔买入是在什么环境下做的"（适合买入/谨慎/不适合 + 分数）
            try:
                import glob as _tg
                import os as _os
                _tf = sorted(_tg.glob(str(OUTPUT / "timing_system_*.json")), key=_os.path.getmtime)
                if _tf:
                    _td = json.loads(Path(_tf[-1]).read_text(encoding="utf-8"))
                    rec["env_level"] = _td.get("level", "")
                    rec["env_score"] = _td.get("score")
            except Exception:
                pass
            # ★2026-08-12 用户需求#177：Pitch 全量标记——buy 时从最新 pitch_v2 候选自动提取
            #   因子归因（哪个因子/多因子命中）/止损条件/风控/预期，存数据库供"实战 vs 回测"归因
            #   （未来复盘：因子实战最强 → 对比 ICIR120/ICIR变化 → 给因子打分）
            try:
                import glob as _pg
                import os as _os2   # ★#177 修复：deck_server 顶部无 os，需局部导入
                _pf = sorted(_pg.glob(str(LOGS / "pitch_v2*.json")), key=_os2.path.getmtime)
                _meta = None
                if _pf:
                    _pd = json.loads(Path(_pf[-1]).read_text(encoding="utf-8"))
                    for _p in (_pd.get("pitch") or []):
                        if _p.get("code") == rec["code"]:
                            _meta = {k: _p.get(k) for k in (
                                "otype", "otype_name", "score", "factors", "signal_family",
                                "stop_plan", "risk_level", "risk_score", "risk_flags",
                                "beneish", "winrate_est", "upside_est",
                                "rank_in_type", "rank_global", "n_types_hit", "also_types",
                                "evidence", "horizons", "express_strong", "size_tier",
                                "pitch_line", "pitch_sub", "tier",
                            ) if _p.get(k) is not None}
                            break
                if _meta:
                    rec["pitch_meta"] = _meta
            except Exception:
                pass
            # append 模式（★写保护免疫：读最新时间戳文件，写新时间戳文件）
            # ★2026-08-15 并发写锁：读-改-写串行化（实测并发 10 请求仅存 4 条 → 修复）
            with DECIDE_LOCK:
                hist = []
                _dcur = _latest_decisions()
                if _dcur.exists():
                    try:
                        hist = json.loads(_dcur.read_text(encoding="utf-8"))
                        if not isinstance(hist, list):
                            hist = []
                    except Exception:
                        hist = []
                hist.append(rec)
                try:
                    _dnew = LOGS / f"deck_decisions_{time.strftime('%Y%m%d_%H%M%S')}.json"
                    _dnew.write_text(json.dumps(hist, ensure_ascii=False, indent=1), encoding="utf-8")
                except Exception as _e:
                    return self._send_json({"ok": False, "error": f"写入失败: {str(_e)[:60]}"}, 500)
            # ★T-2：buy 审批 → 自动同步持仓（持股≤5 纪律）
            # ★2026-08-11 异步化：联动（持仓同步+远期池）放后台线程——审批秒回，
            #   避免 bars.db 读锁等 20s 拖垮审批响应（实测 30s+ 超时）
            sync = {"added": [], "over_limit": []}
            if rec.get("action") == "buy":
                try:
                    # ★2026-10-06 P-F-14b：此处原先还有一条冗余 `import threading`。
                    #   它会让整个 do_POST 作用域里的 `threading` 变成**局部名**，使上方
                    #   P-F-14 分支的 threading.Thread(...)（L2283）抛 UnboundLocalError——
                    #   2026-10-06 15:28 实测：POST /api/etf_map/refresh 连接被断开，
                    #   而 busy 已被置 True ⇒ 429 门闩永久卡死（只能重启 deck 解除）。
                    #   模块顶部（L40）已有 import threading，此处删除即可。
                    def _bg_sync(code=rec.get("code")):
                        # ★2026-08-11 去静默：联动异常写入日志（按日时间戳名，固定名被写保护锁丢日志）
                        _log = LOGS / f"decide_sync_{time.strftime('%Y%m%d')}.log"
                        def _wlog(msg):
                            try:
                                with open(_log, "a", encoding="utf-8") as f:
                                    f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
                            except Exception:
                                pass
                        _wlog(f"decide={code} start")
                        # 1) 持仓同步（持股≤5：buy → holding）
                        try:
                            from strategy.portfolio import sync_from_decisions
                            sync_from_decisions()
                        except Exception as e:
                            _wlog(f"  ✕ sync_from_decisions: {str(e)[:200]}")
                        # 2) 远期池联动（长线 append_pitch + 科技线追加）——独立 try，失败不阻断
                        try:
                            from factors.opportunities.pitch_track import append_pitch, _write as _pt_write, load_latest
                            p2 = _resolve_route("/api/pitch_v2")
                            if p2 and p2.exists():
                                append_pitch(p2)
                            # ★2026-08-11 修复：glob 返回 str，x.stat() 崩溃（Path 才可 stat）→ 科技线入池一直静默失败
                            tp_files = sorted([Path(p) for p in LOGS.glob("tech_pitch_*.json")],
                                              key=lambda x: x.stat().st_mtime)
                            if tp_files:
                                _pool = load_latest()
                                _d = json.loads(tp_files[-1].read_text(encoding="utf-8"))
                                _existing = {e["code"] for e in _pool["entries"]}
                                _added = 0
                                for _t in _d.get("entries", []):
                                    if _t["code"] in _existing:
                                        continue
                                    _pool["entries"].append({
                                        "code": _t["code"], "name": _t.get("name", _t["code"]),
                                        "otype": _t.get("otype", "tech_sentiment"),
                                        "score": _t.get("score"),
                                        "risk_level": _t.get("risk_level", ""),
                                        "beneish": "",
                                        "stop_plan": _t.get("stop_plan") or {},
                                        "decided": "",   # ★2026-08-11 审批状态标记
                                        "entry_date": _d.get("pool_date") or _t.get("add_date", ""),
                                        "entry_close": None,
                                        "fwd": {"t1": None, "t5": None, "t20": None, "t60": None, "latest": None},
                                        "age_days": 0,
                                    })
                                    _existing.add(_t["code"])
                                    _added += 1
                                if _added:
                                    _pt_write(_pool)
                        except Exception as e:
                            _wlog(f"  ✕ 远期池联动: {str(e)[:200]}")
                        # 3) 审批状态标记（独立 try，不受上面影响）：远期池该 code 条目标 decided=buy + 升级 human_select
                        #    ★#346 四池独立：人工买入 → 该 code 从 auto_pitch/machine_top01 流动到 human_select（人工池 = 持仓）
                        try:
                            from factors.opportunities.pitch_track import load_latest as _pl, _write as _pw
                            _pool2 = _pl()
                            _chg = False
                            for _e in _pool2.get("entries", []):
                                if _e.get("code") == code:
                                    if _e.get("decided") != "buy":
                                        _e["decided"] = "buy"
                                        _chg = True
                                    # ★2026-10-06 牛散链修复：**不得改写"按决策者归因"的池**。
                                    #   原实现对同 code 的**所有**条目一律升为 human_select ⇒
                                    #   牛散/AI 的独立记录被静默改成人工池（persona 字段残留成幽灵），
                                    #   按 persona 分组的远期验证样本被吃掉。实证：2026-10-06 16:21:56
                                    #   另一会话审批 000027.SZ ⇒ 我刚入池的 linyuan 记录（同 code）
                                    #   在 pitch_track_pool_20261006_162156.json 里变成
                                    #   {'code':'000027.SZ','pool_type':'human_select','persona':'linyuan'}，
                                   #   niu_select 由 4 条掉到 3 条。
                                    #   #346 语义（auto_pitch/machine_top01 流入人工池）保持不变。
                                    if _e.get("pool_type") not in ("human_select", "niu_select", "ai_select"):
                                        _e["pool_type"] = "human_select"
                                        _chg = True
                            if _chg:
                                _pw(_pool2)
                                _wlog(f"  ✓ 远期池 decided=buy + human_select: {code}")
                        except Exception as e:
                            _wlog(f"  ✕ decided 标记: {str(e)[:120]}")
                    threading.Thread(target=_bg_sync, daemon=True).start()
                    sync = {"async": True, "note": "持仓+远期池联动已在后台执行"}
                except Exception as e:
                    sync = {"error": str(e)[:80]}
            return self._send_json({"ok": True, "record": rec, "total": len(hist),
                                    "portfolio_sync": sync})
        if path == "/api/portfolio/sell":    # ★T-2：卖出 → 状态机 exit + history + 人工池降级
            try:
                body = self._read_json()
                from strategy.portfolio import sell
                r = sell(body.get("code"), body.get("price"), body.get("reason") or "manual")
                # ★#346 四池独立：卖出 → 该 code 从 human_select 池降级（人工池 = 当前持仓，卖出即流出）
                if r.get("ok"):
                    try:
                        from factors.opportunities.pitch_track import load_latest as _pl, _write as _pw
                        _pool = _pl()
                        _chg = False
                        for _e in _pool.get("entries", []):
                            if _e.get("code") == body.get("code") and _e.get("pool_type") == "human_select":
                                _e["pool_type"] = None
                                _e["decided"] = "sell"
                                _chg = True
                        if _chg:
                            _pw(_pool)
                    except Exception:
                        pass
                return self._send_json(r, 200 if r.get("ok") else 404)
            except Exception as e:
                return self._send_json({"error": str(e)}, 400)
        if path == "/api/ai/select":   # ★#294 AI 主观选股入池（知识库 AI 调用——每天跑库后从 pitch 主观选股）
            try:
                body = self._read_json()
                picks = body.get("picks") or ([body] if body.get("code") else [])
                date = body.get("date") or ""
                skip_reason = body.get("skip_reason") or ""
                # ★#297 自由裁决权：picks 空但带 skip_reason = 今日不选（算已回应，不告警）
                if not picks and not skip_reason:
                    return self._send_json({"error": "需要 picks / code，或 skip_reason（今日不选+理由）"}, 400)
                from factors.opportunities.pitch_track import append_ai_select
                pool = append_ai_select(picks, date, skip_reason)
                added = sum(1 for e in pool["entries"] if e.get("pool_type") == "ai_select")
                return self._send_json({"ok": True, "added": added, "ai_select_n": added,
                                        "skip": bool(skip_reason and not picks),
                                        "note": "AI 主观选股已入远期池（fwd 自动验证复盘）；今日不选已记录"})
            except Exception as e:
                return self._send_json({"error": str(e)}, 400)
        if path == "/api/ai/insights":   # ★#294 AI 复盘读取（知识库 AI 读历史结论 + 远期表现）
            try:
                from factors.opportunities.pitch_track import load_latest
                pool = load_latest()
                # AI 结论历史（logs/ai_insights.json）
                insights = []
                _f = BASE / "logs" / "ai_insights.json"
                if _f.exists():
                    # ★2026-11-17：该文件也可能被云盘变成占位（读时 OSError / 内容坏）。
                    #   原实现直接 json.loads ⇒ 整个 /api/ai/insights 500（页面报错）。
                    #   改为"读不出就按暂无历史"，并打印真因。
                    try:
                        insights = json.loads(_f.read_text(encoding="utf-8"))
                    except (OSError, ValueError) as _e:
                        insights = []
                        print(f"[ai/insights] 读取失败（按空处理）：{_e}")
                # 远期池 ai_select 条目（含 fwd 表现——复盘数据）
                ai_entries = [e for e in pool["entries"] if e.get("pool_type") == "ai_select"]
                return self._send_json({"ok": True, "n_insights": len(insights),
                                        "insights": insights[-100:],
                                        "ai_pool": ai_entries,
                                        "n_ai_pool": len(ai_entries)})
            except Exception as e:
                return self._send_json({"error": str(e)}, 400)
        if path == "/api/niu/record":   # ★2026-08-15 牛散决策入远期池（独立模块：决策者/决策时间/标的/动作）
            try:
                body = self._read_json()
                persona = str(body.get("persona") or "").strip()
                text = str(body.get("text") or "")
                snapshot_date = str(body.get("snapshot_date") or "")
                # ★2026-10-06 G：可选轮次（不传 ⇒ 由 pitch_track 按"同人同日最大轮次+1"自算）。
                #   调用方只应在"我就是那一轮"时显式传（如重放/幂等重试）；传了但不满足
                #   "≥1 且严格大于池内同人同日最大轮次" ⇒ pitch_track 忽略并回落自算（打印告警）。
                round_no = body.get("round")
                if not persona or not text:
                    return self._send_json({"error": "需要 persona + text（牛散回复文本）"}, 400)
                # ★2026-10-06 牛散链修复（persona 白名单）：非法 persona ⇒ 400 且**不写盘**。
                #   原实现只判非空，而 pitch_track.append_niu_select 用
                #   `PERSONA_NAMES.get(persona, persona)` 原样入库 ⇒ 任意字符串（含伪造决策者）
                #   都能写进远期池、污染按 persona 分组的验证统计。
                #   用 400（不是 404）：路由存在、是**参数**非法——本仓已明确反对把"参数错"报成
                #   404（会把人引向"接口不存在"，见 _POST_ONLY_PATHS 注释）。
                from factors.opportunities.pitch_track import (append_niu_select, PERSONA_NAMES,
                                                               is_valid_persona)
                if not is_valid_persona(persona):
                    return self._send_json({
                        "ok": False, "error": f"未知 persona: {persona}",
                        "allowed": list(PERSONA_NAMES),
                        "hint": "合法决策者见 config/niu_personas.yaml（与 HARNESS 桥 PERSONAS 同集）；"
                                "非法 persona 一律不入池"}, 400)
                # 提取回复末尾的结构化 JSON {"niu_decisions":[...]}
                import re as _re
                # ★2026-10-06 F：解析逻辑抽到模块级 `parse_niu_decisions()`（同文件上方），
                #   好处是 _tmp/niu7 的离线复算脚本 import 同一份代码，线上/复算不会漂移。
                _pd = parse_niu_decisions(text)
                _decisions = _pd["decisions"]
                _contract = _pd["contract"]          # 是否真的找到契约结构（区分"没遵守契约" vs "无决策"）
                _parse_repair = _pd["parse_repair"]  # 留痕：None=原生合规 / "missing_outer_brace"=补过括号
                # code 规范化（6 位 → 补交易所后缀）
                # ★2026-10-06：补北交所 .BJ（stock_basic 实测 343 条 .BJ；原 `c[0] in "69" → .SH
                #   否则 .SZ` 会把 4/8 开头的北交所代码错补成 .SZ ⇒ 名表查不到、被入池闸门拒）。
                def _norm(c):
                    c = str(c or "").strip().upper()
                    if "." in c:
                        return c
                    if len(c) == 6 and c.isdigit():
                        if c[0] in "69":
                            return c + ".SH"
                        if c[0] in "48":
                            return c + ".BJ"
                        return c + ".SZ"
                    return c
                picks = [{"code": _norm(d.get("code") or d.get("ticker")), "action": d.get("action", "watch"),
                          "priority": d.get("priority", ""),
                          "reason_short": d.get("reason_short", "")}
                         for d in _decisions if d.get("code")]
                # 决策日 = 最新交易日（bars）
                _date = ""
                try:
                    from data.cache import DailyCache as _DCN
                    _date = _DCN().latest_trade_date()
                except Exception:
                    _date = ""
                pool = append_niu_select(persona, picks, _date, snapshot_date, round_no=round_no)
                # ★2026-10-06 E（陈旧计数修复）：`append_niu_select` 在 `picks==[]` 时**直接 return 不写盘**
                #   （pitch_track.py:813-815），池里的 `last_action` 仍是**上一位**决策者写入的摘要
                #   ⇒ 原实现读 `pool["last_action"]` 会把**别人的** added/rechecked 回给本次调用
                #   （实测 chenxiaoqun：contract_found=False, parsed_decisions=0 却 added=14，自相矛盾、
                #    会造成"已入池"的误判与归因污染）。空 picks ⇒ 三个计数一律 0，并显式标 no_write。
                # ★2026-10-06 G：优先用 pitch_track 挂在本轮返回对象上的 `_niu_call`（**只在写盘后挂**
                #   ⇒ 池文件里没有该键，不污染归档）：它同时给出**本轮的轮次**、覆盖留痕，且把
                #   E 修不到的那一半也堵上——picks 非空但**全被拒/全被跳过**时 `last_action` 仍是陈旧值。
                #   取不到 `_niu_call`（旧 pitch_track 已在内存里？）⇒ 完整回落到原 `last_action` 口径。
                _call = pool.get("_niu_call")
                if isinstance(_call, dict):
                    _last = {"added": _call.get("added", 0), "rechecked": _call.get("rechecked", 0),
                             "rejected": _call.get("rejected", 0)}
                    _round = _call.get("round")          # 未写盘 ⇒ None（pitch_track 已保证）
                    _round_src = _call.get("round_source") if _round else None
                    _superseded = _call.get("superseded") or []
                    _wrote = bool(_call.get("wrote"))
                else:
                    _last = ({"added": 0, "rechecked": 0, "rejected": 0} if not picks
                             else (pool.get("last_action") or {}))
                    _round, _round_src, _superseded = None, None, []
                    _wrote = bool(picks and (_last.get("added") or _last.get("rechecked")))
                _niu_n = sum(1 for e in pool["entries"]
                             if e.get("pool_type") == "niu_select" and e.get("persona") == persona)
                return self._send_json({
                    "ok": True, "persona": persona,
                    "persona_name": PERSONA_NAMES.get(persona, persona),
                    "recorded": len(picks), "picks": picks, "date": _date,
                    "contract_found": _contract,          # ★契约是否出现在回复里
                    "parsed_decisions": len(_decisions),
                    "parse_repair": _parse_repair,        # ★F 留痕：None=原生合规 / missing_outer_brace
                    "added": _last.get("added", 0), "rechecked": _last.get("rechecked", 0),
                    "rejected": _last.get("rejected", 0),
                    # ★G 轮次留痕（本轮写入的轮次；未写盘 ⇒ null）
                    "round": _round, "round_source": _round_src,
                    #   本次覆盖掉的旧轮（每条给出 code/旧轮次/被哪一轮覆盖）——与条目 round_history 同源
                    "superseded": _superseded,
                    "no_write": (not picks) or (not _wrote),   # ★E/G：本次未写盘（空决策 or 全被拒）
                    "niu_pool_n": _niu_n,
                    "note": (("牛散决策已入远期池第 %s 轮（pool_type=niu_select，fwd 自动验证；"
                              "决策者分组见 /api/pitch_track_pools）" % _round)
                             if picks else
                             (("回复里契约结构完整但 %d 条决策**都没有 code** ⇒ 未写盘" % len(_decisions))
                              if (_contract and _decisions) else
                              ("回复里契约结构完整但决策为空数组 ⇒ 未写盘（added/rechecked/rejected 恒 0）"
                               if _contract else
                               "回复中未出现 {\"niu_decisions\":[...]} 契约结构 ⇒ 未入池"
                               "（契约由 HARNESS 桥 buildPersona 第 5 条 + 回合计提醒下发；"
                               "若连续如此应查桥/提示词侧）")))})
            except Exception as e:
                return self._send_json({"error": str(e)}, 400)
        return self._send_json({"error": f"未知路由 {path}"}, 404)


class _DeckServer(ThreadingHTTPServer):
    """★2026-09-12 禁止多实例同端口：
    ThreadingHTTPServer 默认 allow_reuse_address=1，在 Windows 上会让多个
    deck_server 同时绑定 127.0.0.1:8787，请求随机落到旧代码实例
    （表现：改动不生效 / 接口时而 200 时而 404）。"""
    allow_reuse_address = False
    daemon_threads = True


def _existing_ok(port: int, timeout: float = 3.0) -> bool:
    """已有实例健康探测：能返回 200 就视为已启动。
    ★避免“已在运行 → 重复启动报错 → 看起来像无法启动”。"""
    import urllib.request as _ur
    for _p in ("/api/build_mode", "/"):
        try:
            with _ur.urlopen(f"http://127.0.0.1:{port}{_p}", timeout=timeout) as _r:
                if _r.status == 200:
                    return True
        except Exception:
            continue
    return False


def main():
    # ★2026-09-25 修复：原 `int(sys.argv[sys.argv.index("--port") + 1])` 在 `--port`
    #   作为最后一个参数时 IndexError、给非数字时 ValueError——都在启动处直接崩。
    #   现缺值/非法值都给出提示并退回默认端口。
    port = PORT
    if "--port" in sys.argv:
        _i = sys.argv.index("--port")
        _v = sys.argv[_i + 1] if _i + 1 < len(sys.argv) else ""
        try:
            port = int(_v)
        except (TypeError, ValueError):
            print(f"★ --port 需要整数值（收到 {_v!r}）——本次退回默认端口 {PORT}。"
                  f"用法：python deck/deck_server.py [--port 8787]")
            port = PORT
    if _existing_ok(port):          # 已有健康实例 → 优雅退出（exit 0），不再报“端口被占用”
        print(f"★ Deck 已在运行（http://127.0.0.1:{port}），无需重复启动。")
        return
    try:
        srv = _DeckServer(("127.0.0.1", port), Handler)
    except OSError as _e:
        for _ in range(3):                       # ★ 并发启动时等赢家就绪 → 优雅让位（避免“无法启动”误报）
            time.sleep(1.0)
            if _existing_ok(port):
                print(f"★ Deck 已在运行（http://127.0.0.1:{port}），本次启动自动让位。")
                return
        print(f"★ 端口 {port} 已被占用（{_e}）——已有一个 Deck 服务器在跑。")
        print(f"  查占用：netstat -ano | findstr :{port}     结束：taskkill /PID <pid> /F")
        print("  Windows 下多实例同端口会都绑定成功，请求随机落到旧代码实例（改动不生效）。")
        sys.exit(2)
    print(f"★ Deck/看板 服务器已启动：http://127.0.0.1:{port}/deck.html")
    print(f"  看板：http://127.0.0.1:{port}/dashboard.html  （Ctrl+C 退出）")
    _start_harness_state_refresher()   # ★F-7b：后台快照刷新（daemon，start 后立即返回）
    _start_live_prewarm()              # ★R716：后台预热 system_live 冷缓存（首个请求即命中）
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已退出")


if __name__ == "__main__":
    main()
