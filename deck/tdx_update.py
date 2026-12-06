# -*- coding: utf-8 -*-
r"""deck/tdx_update.py — 「通达信更新」数据源目录 + 后台执行器

■ 由来（2026-11-30 业主）
  「核实系统中哪些数据源是可以通过通达信金融终端一键更新的；如可以，在数据、任务处
   增加一个『通达信更新』按钮，通过打开通达信金融终端直接快速更新数据。」

■ 核实结论（本机 2026-11-30 实测）
  可一键快速更新（默认勾选）：
    · avg_price  880003 平均股价        通达信 7709 行情           ~3s
    · gbbq       权息/股本变迁         终端 T0002/hq_cache/gbbq   ~15s
    · limit_pool 涨跌停/炸板池          数据源软件 F10 7615 → 本仓  ~5s
  可更新但慢（默认不勾，后台跑）：
    · minute     1/5 分钟线             终端 vipdoc/*/minline      ~7min（9,620 文件）
    · dividend   分红送转（除权除息）    通达信 7709 逐票           ~5-15min
  不可一键（本机没有稳定/快速通道，明确不提供）：
    · 全市场日线：终端 lday 只有 880003；7709 逐票 5,500+ 次 ≈ 10min+，本仓日线主源是腾讯
    · 财务 gpcw：需要官方 tdxfin.zip 手工包（不自动下载）
    · 指数/板块/北向等：TDX 有协议但本仓未接线，不在本按钮范围

■ 纪律
  · 后台线程串行执行（单飞锁），前端轮询 `status()`；每步 stdout/stderr 落日志。
  · 只跑白名单脚本，不接受前端传任意命令。
  · 失败如实回传 rc/输出尾部，不伪造成功。
"""
from __future__ import annotations

import os
import queue
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
PY = sys.executable
DS_SOFT = Path(r"D:\DEEPSEEK\数据源软件")
CACHE = BASE / "data" / "cache"
BARS_DB = CACHE / "bars.db"
BARS_DB_OK = BARS_DB.is_file()
LOGDIR = BASE / "logs"

_LOCK = threading.Lock()
STATE = {
    "busy": False, "started_at": None, "finished_at": None,
    "items": [], "current": None, "ok": None, "log": "", "error": "",
    "progress": {"item": "", "done": 0, "total": 0, "percent": 0, "detail": ""},
}


def _tdx_roots() -> list:
    out = []
    for x in (os.environ.get("DSHQ_TDX_HOME"), r"C:\new_tdx64", r"C:\new_tdx"):
        if x and Path(x).is_dir() and str(Path(x)) not in out:
            out.append(str(Path(x)))
    return out


def _gbbq_file() -> str:
    for root in _tdx_roots():
        p = Path(root) / "T0002" / "hq_cache" / "gbbq"
        if p.is_file():
            return str(p)
    return ""


def _vipdoc() -> str:
    for root in _tdx_roots():
        p = Path(root) / "vipdoc"
        if p.is_dir():
            return str(p)
    return ""


def _ro(db: Path):
    return sqlite3.connect("file:%s?mode=ro" % Path(db).as_posix(), uri=True, timeout=10)


def _max_date(db: Path, sql: str) -> str:
    try:
        if not Path(db).exists():
            return ""
        con = _ro(db)
        try:
            r = con.execute(sql).fetchone()
            return str(r[0]) if r and r[0] is not None else ""
        finally:
            con.close()
    except Exception:
        return ""


def catalog() -> list:
    """返回可更新项（含 availability / 最近数据日 / 快慢标记）。"""
    gbbq = _gbbq_file()
    vipdoc = _vipdoc()
    today = datetime.now().strftime("%Y-%m-%d")
    meta_update = ""
    try:
        con = _ro(CACHE / "avg_price.db")
        r = con.execute("SELECT v FROM tdx_avg_price_meta WHERE k='tdx_last_update'").fetchone()
        meta_update = str(r[0]) if r else ""
        con.close()
    except Exception:
        pass
    items = [
        {"key": "avg_price", "label": "A股平均股价（880003）", "quick": True, "est": "~3 秒",
         "channel": "通达信 7709 行情（盘中实时 / 收盘最终）",
         "target": "avg_price.db::tdx_avg_price",
         "last": _max_date(CACHE / "avg_price.db",
                           "SELECT MAX(date) FROM tdx_avg_price"),
         "updated": meta_update,
         "available": True, "reason": ""},
        {"key": "gbbq", "label": "权息 / 股本变迁（gbbq）", "quick": True, "est": "~25 秒",
         "channel": f"终端本地文件 {gbbq or '（未找到 T0002/hq_cache/gbbq）'}",
         "target": "gbbq.db::gbbq",
         "last": _max_date(CACHE / "gbbq.db",
                           "SELECT MAX(date) FROM gbbq WHERE date <= '%s'" % today.replace("-", "")),
         "available": bool(gbbq),
         "reason": "" if gbbq else "未找到终端 gbbq 文件（请先在终端做盘后数据下载）"},
        {"key": "limit_pool", "label": "涨跌停 / 炸板池（F10）", "quick": True, "est": "~5 秒",
         "channel": "数据源软件 sentiment_ladder（通达信 F10 7615）→ 本仓落库",
         "target": "limit_pool.db::pool_rows_tdx",
         "last": _max_date(CACHE / "limit_pool.db", "SELECT MAX(as_of) FROM pool_rows_tdx"),
         "available": DS_SOFT.is_dir(), "reason": "" if DS_SOFT.is_dir() else "数据源软件目录不存在"},
        {"key": "minute", "label": "1 / 5 分钟线（lc1）", "quick": False, "est": "~7 分钟",
         "channel": f"终端本地 {vipdoc or '（未找到 vipdoc）'}\\*/minline（约 9,600 文件）",
         "target": "minute.db / data/minute parquet",
         "last": _max_date(CACHE / "minute.db",
                           "SELECT MAX(end_time) FROM bar_meta WHERE source LIKE '%1m%'"),
         "available": bool(vipdoc),
         "reason": "" if vipdoc else "未找到终端 vipdoc 目录"},
        {"key": "dividend", "label": "分红送转（除权除息）", "quick": False, "est": "~5-15 分钟",
         "channel": "通达信 7709 逐票（mootdx xdxr）",
         "target": "stock_dividend.db::dividend",
         "last": _max_date(CACHE / "stock_dividend.db", "SELECT MAX(date) FROM dividend"),
         "available": True, "reason": ""},
        # ── ★2026-12-01 盘后补数据（业主点名三块）─────────────────────────
        {"key": "daily_all", "label": "全市场日线（盘后）", "quick": False, "postclose": True,
         "est": "~1 分钟",
         "channel": "通达信 7709 逐票（5,500+ 只，并发 12；只写最近已收盘交易日）",
         "target": "bars.db::daily_bar(adjust='none')",
         "last": _max_date(CACHE / "bars.db",
                           "SELECT MAX(date) FROM daily_bar WHERE adjust='none'"),
         "available": BARS_DB_OK, "reason": "" if BARS_DB_OK else "bars.db 不存在"},
        {"key": "index", "label": "指数日线（15 条配置指数）", "quick": False, "postclose": True,
         "est": "~2 秒",
         "channel": "通达信 7709 指数 bars（config/params.yaml::data.index_codes）",
         "target": "bars.db::daily_bar(adjust='none')",
         "last": _max_date(CACHE / "bars.db",
                           "SELECT MAX(date) FROM daily_bar WHERE adjust='none'"),
         "available": True, "reason": ""},
        {"key": "board", "label": "板块日线（427 个通达信板块）", "quick": False, "postclose": True,
         "est": "~20 秒",
         "channel": "通达信 7709 板块指数 bars（880xxx/881xxx/884xxx）",
         "target": "tdx_market.db::board_daily",
         "last": _max_date(CACHE / "tdx_market.db", "SELECT MAX(date) FROM board_daily"),
         "available": True, "reason": ""},
        {"key": "gpcw", "label": "财务 gpcw（官方最新期）", "quick": False, "postclose": True,
         "est": "~10 秒",
         "channel": "官方 data.tdx.com.cn/tdxfin/gpcw{YYYYMMDD}.zip（自动下载）",
         "target": "finance_gpcw.db::gpcw",
         "last": _max_date(CACHE / "finance_gpcw.db",
                           "SELECT MAX(report_date) FROM gpcw"),
         "available": True, "reason": ""},
        {"key": "northbound", "label": "北向个股持仓（季频 F10）", "quick": False, "postclose": True,
         "est": "~5-30 分钟（受 F10 限速）",
         "channel": "通达信 F10 7615 northbound_holding（逐票，8 期历史）",
         "target": "tdx_market.db::northbound_stock",
         "last": _max_date(CACHE / "tdx_market.db", "SELECT MAX(trade_date) FROM northbound_stock"),
         "available": True, "reason": ""},
    ]
    return items


def _item(key: str) -> dict:
    for x in catalog():
        if x["key"] == key:
            return x
    return {}


def _steps(key: str) -> list:
    """返回 [(label, argv, cwd, timeout_sec)]；argv 全为白名单固定值。"""
    today = datetime.now().strftime("%Y-%m-%d")
    if key == "avg_price":
        return [("7709 更新 880003", [PY, "-X", "utf8", str(BASE / "data" / "update_tdx_avg_price.py"), "--json"],
                 str(BASE), 90)]
    if key == "gbbq":
        g = _gbbq_file()
        return [("解析终端 gbbq", [PY, "-X", "utf8", str(BASE / "data" / "load_tdx_gbbq.py"),
                                   "--file", g], str(BASE), 180)]
    if key == "limit_pool":
        return [
            ("数据源软件 F10 sentiment_ladder",
             [PY, "-B", "-X", "utf8", "-m", "datasource", "fetch", "sentiment_ladder", "--date", today],
             str(DS_SOFT), 120),
            ("落库 pool_rows_tdx", [PY, "-X", "utf8", str(BASE / "data" / "fetch_limit_pool_tdx.py"),
                                    "--pool-days", "5"], str(BASE), 120),
        ]
    if key == "minute":
        return [("解析终端 lc1 分钟", [PY, "-X", "utf8", str(BASE / "data" / "ingest_tdx_lc1.py"),
                                      "--apply", "--vipdoc", _vipdoc()], str(BASE), 900)]
    if key == "dividend":
        return [("7709 逐票除权除息", [PY, "-X", "utf8", str(BASE / "data" / "build_dividend_mootdx.py"),
                                      "--max-seconds", "600"], str(BASE), 720)]
    if key in ("daily_all", "index", "board", "gpcw", "northbound"):
        only = {"daily_all": "daily", "index": "index", "board": "board",
                "gpcw": "gpcw", "northbound": "northbound"}[key]
        cmd = [PY, "-X", "utf8", str(BASE / "data" / "update_tdx_postclose.py"),
               "--only", only, "--json", "--progress"]
        if only in ("daily", "index", "board"):
            cmd += ["--count", "5"]      # 多取 2 根 → 窗口首日也有前收，preclose 不靠库内旧值
        if only == "northbound":
            cmd += ["--workers", "24"]   # F10 单通道；24 线程实测 ~4.6s/300 只
        return [(f"盘后 {only}", cmd, str(BASE), 1800)]
    return []


def _tail(s: bytes, n: int = 800) -> str:
    try:
        t = (s or b"").decode("utf-8", errors="replace").strip()
    except Exception:
        t = ""
    return t[-n:]


def _set(**kw):
    with _LOCK:
        STATE.update(kw)


def _busy_other() -> str:
    """与日链 / 数据源软件 / 其它数据软件协同：有写库任务在跑就不启动。"""
    try:
        from data import task_runs  # noqa: PLC0415
        for name in ("LWQuant-DailyPipeline", "LWQuant-DatasourceUpdate",
                     "LWQuant-AstockSync", "LWQuant-MinuteBackfill",
                     "LWQuant-GbbqRefresh"):
            try:
                if task_runs.is_running(name):
                    return f"任务 {name} 正在运行"
            except Exception:
                continue
    except Exception:
        pass
    try:
        import json as _json
        p = DS_SOFT / "state" / "state.json"
        if p.exists():
            d = _json.loads(p.read_text(encoding="utf-8"))
            last = d.get("last") or {}
            if last.get("started") and not last.get("finished"):
                try:
                    st = datetime.strptime(str(last["started"]), "%Y-%m-%d %H:%M:%S")
                    if (datetime.now() - st).total_seconds() < 7200:
                        return "数据源软件更新会话正在运行"
                except Exception:
                    pass
    except Exception:
        pass
    return ""


def status() -> dict:
    with _LOCK:
        return {"busy": STATE["busy"], "started_at": STATE["started_at"],
                "finished_at": STATE["finished_at"], "current": STATE["current"],
                "ok": STATE["ok"], "log": STATE["log"], "error": STATE["error"],
                "progress": dict(STATE.get("progress") or {}),
                "items": [dict(x) for x in STATE["items"]]}


def start(keys: list) -> dict:
    """启动后台更新（单飞）；返回当前状态。"""
    keys = [str(k) for k in (keys or []) if str(k)]
    cat = {x["key"]: x for x in catalog()}
    keys = [k for k in keys if k in cat and cat[k]["available"]]
    if not keys:
        return {"ok": False, "busy": False, "error": "没有可更新的项"}
    reason = _busy_other()
    if reason:
        return {"ok": False, "busy": False, "busy_other": True,
                "error": f"{reason}；为免写库冲突，请等它结束后再更新"}
    with _LOCK:
        if STATE["busy"]:
            return {"ok": False, "busy": True, "error": "已有通达信更新在跑，请稍后"}
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        log = LOGDIR / f"tdx_update_{ts}.log"
        STATE.update({"busy": True, "started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                      "finished_at": None, "current": None, "ok": None,
                      "error": "", "log": str(log),
                      "progress": {"item": "", "done": 0, "total": 0, "percent": 0,
                                   "detail": "启动"},
                      "items": [{"key": k, "label": cat[k]["label"], "status": "pending",
                                 "rc": None, "elapsed": None, "tail": ""} for k in keys]})
    threading.Thread(target=_run, args=(keys, cat), daemon=True).start()
    return {"ok": True, "busy": True, "items": status()["items"], "log": str(log)}


def _run(keys: list, cat: dict):
    t_all = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    all_ok = True
    LOGDIR.mkdir(parents=True, exist_ok=True)
    log_path = Path(status()["log"])

    def _log(line: str):
        try:
            with log_path.open("a", encoding="utf-8") as f:
                f.write(line.rstrip() + "\n")
        except Exception:
            pass

    _log(f"[tdx] start {t_all} keys={keys}")
    for key in keys:
        steps = _steps(key)
        t0 = time.time()
        item_ok = True
        tails = []
        with _LOCK:
            STATE["current"] = key
            STATE["progress"] = {"item": key, "done": 0, "total": 0, "percent": 0,
                                 "detail": "启动"}
            for it in STATE["items"]:
                if it["key"] == key:
                    it["status"] = "running"
        _log(f"\n===== {key} {cat[key]['label']} =====")
        ok_codes = {0, 6} if key == "dividend" else {0}   # dividend rc=6 = --max-seconds 部分完成（已落盘）
        for label, argv, cwd, timeout in steps:
            _log(f"$ (cd {cwd}) {' '.join(argv)}")
            try:
                p = subprocess.Popen(argv, cwd=cwd, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, text=True,
                                     encoding="utf-8", errors="replace", bufsize=1)
                lines = []
                q = queue.Queue()

                def _reader(pipe):
                    try:
                        for ln in pipe:
                            q.put(ln)
                    finally:
                        q.put(None)

                threading.Thread(target=_reader, args=(p.stdout,), daemon=True).start()
                deadline = time.time() + timeout
                timed_out = False
                while True:
                    try:
                        line = q.get(timeout=0.2)
                    except queue.Empty:
                        if p.poll() is not None and q.empty():
                            break
                        if time.time() > deadline:
                            timed_out = True
                            try:
                                p.kill()
                            except Exception:
                                pass
                            break
                        continue
                    if line is None:
                        break
                    if line.startswith("@@PROGRESS "):
                        try:
                            d = json.loads(line[len("@@PROGRESS "):])
                            with _LOCK:
                                STATE["progress"] = {
                                    "item": key,
                                    "done": int(d.get("done") or 0),
                                    "total": int(d.get("total") or 0),
                                    "percent": float(d.get("percent") or 0),
                                    "detail": str(d.get("detail") or label),
                                }
                        except Exception:
                            pass
                    else:
                        lines.append(line.rstrip("\r\n"))
                        _log("    " + line.rstrip())
                    if len(lines) > 400:
                        lines = lines[-400:]
                rc = p.wait(timeout=10)
                out = _tail(("\n".join(lines)).encode("utf-8", "replace"), 1600)
                _log(f"  rc={rc} {label}\n{out}")
                tails.append(f"[{label}] rc={rc}\n{out}")
                if timed_out:
                    item_ok = False
                    tails.append(f"[{label}] TIMEOUT {timeout}s")
                    _log(f"  TIMEOUT {timeout}s {label}")
                    break
                if rc not in ok_codes:
                    item_ok = False
                    break
            except Exception as e:  # noqa: BLE001
                item_ok = False
                tails.append(f"[{label}] ERROR {str(e)[:200]}")
                _log(f"  ERROR {label}: {e}")
                break
        all_ok = all_ok and item_ok
        with _LOCK:
            for it in STATE["items"]:
                if it["key"] == key:
                    it["status"] = "done" if item_ok else "failed"
                    it["elapsed"] = round(time.time() - t0, 1)
                    it["tail"] = "\n".join(tails)[-1200:]
            STATE["progress"] = {"item": key, "done": 1, "total": 1, "percent": 100,
                                 "detail": "完成" if item_ok else "失败"}
        _log(f"===== {key} {'OK' if item_ok else 'FAILED'} {round(time.time() - t0, 1)}s =====")
    with _LOCK:
        STATE.update({"busy": False, "current": None, "ok": all_ok,
                      "finished_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
    _log(f"[tdx] finished ok={all_ok}")
