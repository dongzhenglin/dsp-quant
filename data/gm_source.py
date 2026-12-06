# -*- coding: utf-8 -*-
r"""data/gm_source.py — 东财掘金量化终端（GM3）统一入口（★2026-12-01 R733）

■ 它是什么
  本机安装的「东财掘金量化终端」（`C:\eastmoney\dfcf\EastMoneyGoldminer\goldminer3`，
  进程 `emgm3.exe` / `gmterm-serv.exe`）自带**本地数据服务**（127.0.0.1:7001~7004）与官方
  Python SDK `gm`（PyPI 3.0.193，215 个函数）。它通过本地 RPC + 云端补数提供：
    ✅ 行情：`history/history_n/current/get_open_call_auction`（含 pre_close）。
    ✅ 代码表/合约：`get_instruments/get_instrumentinfos`（36/24 列：pre_close、涨跌停价、
       adj_factor、上市日…）、`get_history_instruments/get_history_symbol`。
    ✅ 交易日历：`get_trading_dates(_by_year)/get_trading_session/previous/next`。
    ✅ 指数成分与权重：`stk_get_index_constituents`（300 行/0.08s，带市值/权重）。
    ⚠ 基本面/财务/估值/股东/资金流/异动：**本机账号无权限**（`2001 用户无此数据接口权限`），
       需另购数据包；接口在，权限到位后本适配层无需改代码。

■ 为什么是「侧车 subprocess」
  `gm` 硬依赖 `protobuf<4`，而主 venv 是 protobuf 7.x ⇒ 直接装会降级冲突。
  故 GM 跑在独立 venv（`config/params.yaml::data.gm.python`，默认 `D:\DEEPSEEK\gm-sdk-venv`），
  由 `data/gm_worker.py` 执行、parquet 交换。

■ 实测（2026-12-01，本机终端）
  · `history` 100 只 × 1 日 **0.11s** ⇒ 全市场 ≈ **6s**（缓存命中时 2~5ms/只）；
  · `current` 100 只 0.054s；`get_instruments` 2,293 只 0.25s；
  · 单票 2001→2026 全历史首次 33s（云端拉取），之后本地秒回；
  · 与 bars.db 同值（见 `tools/bench_gm.py` 的 accuracy 段）。

■ token
  终端启动命令里带 `--token=…`（在其日志 `~/.emgm3/logs/*/gmserv.log`）。
  侧车优先读 `GM_TOKEN` 环境变量，否则从该日志解析；**绝不打印明文**、不落配置。

■ 契约
  绝不抛异常：取不到 → None / 空 DataFrame；失败原因进 `state()['why']`。

■ 配置（`config/params.yaml` → `data.gm`）
    data:
      gm:
        enabled: true
        python: "D:/DEEPSEEK/gm-sdk-venv/Scripts/python.exe"
        serv_addr: "127.0.0.1:7001"
        timeout: 180
        probe_ttl: 21600

■ 用法
    from data import gm_source as gm
    if gm.available():
        df = gm.history(["600519.SH", "000001.SZ"], "2026-11-01", "2026-12-01")
        cur = gm.current(["600519.SH"])
        ins = gm.instruments()
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

BASE = Path(__file__).resolve().parent.parent
PARAMS = BASE / "config" / "params.yaml"
CACHE = BASE / "data" / "cache" / "_gm"
PROBE = BASE / "data" / "cache" / "_gm_probe.json"
WORKER = BASE / "data" / "gm_worker.py"
DEFAULT_PY = r"D:\DEEPSEEK\gm-sdk-venv\Scripts\python.exe"
PROBE_TTL = 6 * 3600

_LOCK = threading.RLock()
_STATE: Dict[str, Any] = {"checked": False, "ok": False, "why": "", "from_cache": False,
                          "version": "", "last": {}}


def _load_params() -> Dict[str, Any]:
    try:
        import yaml
        d = yaml.safe_load(PARAMS.read_text(encoding="utf-8")) or {}
        return (d.get("data") or {}).get("gm") or {}
    except Exception:
        return {}


def config() -> Dict[str, Any]:
    c = _load_params() if isinstance(_load_params(), dict) else {}
    en = bool(c.get("enabled", True))
    if str(os.environ.get("GM_DISABLED") or "").strip() in ("1", "true", "yes"):
        en = False
    return {"enabled": en,
            "python": str(os.environ.get("GM_PYTHON") or c.get("python") or DEFAULT_PY),
            "serv_addr": str(c.get("serv_addr") or "127.0.0.1:7001"),
            "timeout": float(c.get("timeout") or 180),
            "probe_ttl": float(c.get("probe_ttl") or PROBE_TTL)}


def state() -> Dict[str, Any]:
    s = dict(_STATE)
    s["config"] = {k: v for k, v in config().items() if k != "python"}
    return s


# ---------------------------------------------------------------- 代码映射

_EX = {"SH": "SHSE", "SZ": "SZSE", "BJ": "BJSE"}


def to_gm(code: Any) -> str:
    """'600519.SH'/'600519'/'SH.000001' → 'SHSE.600519'。"""
    s = str(code or "").strip().upper()
    s = s.replace("SH.", "SH").replace("SZ.", "SZ").replace("BJ.", "BJ")
    pref = ""
    if s[:2] in ("SH", "SZ", "BJ") and len(s) > 2:
        pref, s = s[:2], s[2:]
    c, _, mkt = s.partition(".")
    digits = "".join(ch for ch in c if ch.isdigit())
    if len(digits) != 6:
        return ""
    mkt = (mkt or pref).upper()
    if mkt not in _EX:
        mkt = ("SH" if digits.startswith(("6", "5", "9")) and not digits.startswith(("4", "8", "92"))
               else ("BJ" if digits.startswith(("4", "8", "92")) else "SZ"))
    return _EX[mkt] + "." + digits


def from_gm(symbol: str) -> str:
    """'SHSE.600519' → '600519.SH'。"""
    ex, _, c = str(symbol or "").partition(".")
    back = {"SHSE": "SH", "SZSE": "SZ", "BJSE": "BJ"}
    return c + "." + back.get(ex.upper(), ex.upper())


def is_stock_code(code: Any) -> bool:
    g = to_gm(code)
    if not g:
        return False
    ex, _, c = g.partition(".")
    if ex == "SHSE" and c.startswith(("000", "880", "881", "999", "950")):
        return False
    if ex == "SZSE" and c.startswith("399"):
        return False
    return True


# ---------------------------------------------------------------- 侧车调用

def _worker(op: str, params: Optional[Dict[str, Any]] = None,
            out: Optional[Path] = None, timeout: Optional[float] = None) -> Dict[str, Any]:
    cfg = config()
    py = cfg["python"]
    if not Path(py).exists():
        return {"ok": False, "error": "GM 侧车 python 不存在: %s" % py}
    payload = {"op": op, "params": params or {}, "out": str(out) if out else ""}
    env = dict(os.environ, GM_SERV_ADDR=cfg["serv_addr"])
    t0 = time.perf_counter()
    try:
        with _LOCK:
            p = subprocess.run([py, "-B", "-X", "utf8", str(WORKER)],
                               input=json.dumps(payload, ensure_ascii=False),
                               capture_output=True, text=True, timeout=timeout or cfg["timeout"],
                               env=env)
    except Exception as e:                              # noqa: BLE001
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, str(e)[:200]),
                "sec": round(time.perf_counter() - t0, 3)}
    raw = (p.stdout or "").strip().splitlines()
    js: Dict[str, Any] = {}
    if raw:
        try:
            js = json.loads(raw[-1])
        except Exception:
            js = {}
    if not js:
        js = {"ok": False, "error": "worker 无 JSON 输出", "stderr": (p.stderr or "")[-300:]}
    js["sec"] = round(time.perf_counter() - t0, 3)
    js["rc"] = p.returncode
    _STATE["last"] = {"op": op, "ok": bool(js.get("ok")), "sec": js["sec"],
                      "rows": js.get("rows", 0), "error": js.get("error", "")}
    return js


def _read(out: Optional[Path]) -> Optional[pd.DataFrame]:
    if not out or not Path(out).exists():
        return None
    try:
        df = pd.read_csv(out, dtype={'symbol': str})
        return df if len(df) else None
    except Exception:
        return None
    finally:
        try:
            Path(out).unlink(missing_ok=True)
        except Exception:
            pass


# ---------------------------------------------------------------- 探活

def _cache_read() -> Optional[dict]:
    try:
        d = json.loads(PROBE.read_text(encoding="utf-8"))
        if time.time() - float(d.get("ts", 0)) >= config()["probe_ttl"]:
            return None
        if str(d.get("python") or "") != config()["python"]:
            return None
        return d
    except Exception:
        return None


def available(force: bool = False) -> bool:
    cfg = config()
    if not cfg["enabled"]:
        _STATE.update({"checked": True, "ok": False, "why": "配置已禁用（data.gm.enabled=false）"})
        return False
    if _STATE["checked"] and not force:
        return bool(_STATE["ok"])
    if not force:
        c = _cache_read()
        if c is not None:
            _STATE.update({"checked": True, "ok": bool(c.get("ok")), "from_cache": True,
                           "why": str(c.get("why") or ""), "version": str(c.get("version") or "")})
            return bool(c.get("ok"))
    js = _worker("probe")
    ok = bool(js.get("ok"))
    why = "" if ok else str(js.get("error") or js.get("detail") or "probe 失败")[:300]
    ver = ""
    if isinstance(js.get("detail"), dict):
        _v = js["detail"].get("version")
        ver = str(_v.get("version", "") if isinstance(_v, dict) else (_v or ""))
    _STATE.update({"checked": True, "ok": ok, "from_cache": False, "why": why, "version": ver})
    try:
        PROBE.parent.mkdir(parents=True, exist_ok=True)
        PROBE.write_text(json.dumps({"ts": time.time(), "ok": ok, "why": why, "version": ver,
                                     "python": cfg["python"]}, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass
    return ok


def reset() -> None:
    _STATE.update({"checked": False, "ok": False, "why": "", "from_cache": False})
    try:
        PROBE.unlink(missing_ok=True)
    except Exception:
        pass


# ---------------------------------------------------------------- 数据 API

def history(symbols, start: str, end: str, fields: str = "bob,open,high,low,close,volume,amount,pre_close",
            frequency: str = "1d", adjust: int = 0) -> Optional[pd.DataFrame]:
    """日线（按 symbol 批量）→ DataFrame(symbol='600519.SH', date/bob, open…)。"""
    syms = [to_gm(s) for s in ([symbols] if isinstance(symbols, str) else symbols)]
    syms = [s for s in syms if s]
    if not syms:
        return None
    CACHE.mkdir(parents=True, exist_ok=True)
    out = CACHE / ("hist_%d.csv" % int(time.time() * 1000))
    js = _worker("history", {"symbols": syms, "start": start, "end": end,
                            "fields": fields, "frequency": frequency, "adjust": adjust}, out)
    df = _read(out)
    if df is None:
        return None
    if "symbol" in df.columns:
        df["symbol"] = df["symbol"].map(from_gm)
    # bob → date（GM 时间列叫 bob）
    tcol = "bob" if "bob" in df.columns else ("date" if "date" in df.columns else None)
    if tcol:
        df["date"] = pd.to_datetime(df[tcol]).dt.strftime("%Y-%m-%d")
    return df


def current(symbols) -> Optional[pd.DataFrame]:
    """实时快照（含 open/high/low/price/volume/amount/quotes 五档）。"""
    syms = [to_gm(s) for s in ([symbols] if isinstance(symbols, str) else symbols)]
    syms = [s for s in syms if s]
    if not syms:
        return None
    CACHE.mkdir(parents=True, exist_ok=True)
    out = CACHE / ("cur_%d.csv" % int(time.time() * 1000))
    js = _worker("current", {"symbols": syms}, out)
    df = _read(out)
    if df is not None and "symbol" in df.columns:
        df["symbol"] = df["symbol"].map(from_gm)
    return df


def instruments(exchanges=None, sec_types=None, skip_st: bool = False,
                skip_suspended: bool = False) -> Optional[pd.DataFrame]:
    """代码表/合约（36 列：pre_close、upper_limit、lower_limit、adj_factor…）。"""
    CACHE.mkdir(parents=True, exist_ok=True)
    out = CACHE / ("ins_%d.csv" % int(time.time() * 1000))
    js = _worker("instruments", {"exchanges": exchanges or ["SHSE", "SZSE", "BJSE"],
                                "sec_types": sec_types or [1],
                                "skip_st": bool(skip_st),
                                "skip_suspended": bool(skip_suspended)}, out)
    df = _read(out)
    if df is not None and "symbol" in df.columns:
        df["symbol"] = df["symbol"].map(from_gm)
    return df


def history_instruments(symbols, start: str, end: str,
                        fields: str = "symbol,trade_date,pre_close,upper_limit,lower_limit") -> Optional[pd.DataFrame]:
    syms = [to_gm(s) for s in ([symbols] if isinstance(symbols, str) else symbols)]
    syms = ",".join(s for s in syms if s)
    if not syms:
        return None
    CACHE.mkdir(parents=True, exist_ok=True)
    out = CACHE / ("hi_%d.csv" % int(time.time() * 1000))
    js = _worker("history_instruments", {"symbols": syms, "start": start, "end": end,
                                        "fields": fields}, out)
    return _read(out)


def trading_dates(exchange: str = "SHSE", start: str = "2026-01-01",
                  end: str = "2026-12-31") -> List[str]:
    js = _worker("trading_dates", {"exchange": exchange, "start": start, "end": end})
    d = js.get("detail")
    return list(d) if isinstance(d, list) else []


def index_constituents(index: str = "SHSE.000300", trade_date: str = "") -> Optional[pd.DataFrame]:
    CACHE.mkdir(parents=True, exist_ok=True)
    out = CACHE / ("idx_%d.csv" % int(time.time() * 1000))
    js = _worker("index_constituents", {"index": index, "trade_date": trade_date}, out)
    df = _read(out)
    if df is not None and "symbol" in df.columns:
        df["symbol"] = df["symbol"].map(from_gm)
    return df


def survey() -> Dict[str, Any]:
    """函数可用性矩阵（权限普查）。"""
    js = _worker("survey")
    return js.get("detail") or {}



def roe_history(codes, years: int = 6) -> Dict[str, Any]:
    """近 N 年年报 ROE 序列（rpt_type=12），逐票拉取（接口只支持单标的）。"""
    from datetime import date
    end = date.today().strftime("%Y-%m-%d")
    start = "%d-01-01" % (date.today().year - years)
    rows = _worker("finance_roe", {"symbols": [to_gm(c) for c in codes], "start": start, "end": end})
    out: Dict[str, Any] = {}
    if rows is None:
        return out
    try:
        df = rows
    except Exception:
        return out
    if hasattr(df, "groupby"):
        for sym, g in df.groupby("symbol"):
            code = from_gm(str(sym))
            vals = [float(x) for x in g["roe"].dropna().tolist()]
            out[code] = vals
    return out


def roe_stability(codes, years: int = 6, min_n: int = 4) -> Dict[str, Any]:
    """ROE 稳定性：均值 / 最低 / 变异系数（样本不足返回 None）。"""
    raw = roe_history(codes, years)
    out: Dict[str, Any] = {}
    for code, vals in raw.items():
        if len(vals) < min_n:
            continue
        import statistics as st
        mean = st.mean(vals)
        sd = st.pstdev(vals)
        out[code] = {"n": len(vals), "mean": round(mean, 2), "min": round(min(vals), 2),
                     "max": round(max(vals), 2), "cv": round(sd / abs(mean), 3) if mean else None}
    return out


def health() -> Dict[str, Any]:
    ok = available()
    return {"ok": bool(ok), "why": _STATE.get("why", ""), "version": _STATE.get("version", ""),
            "from_cache": _STATE.get("from_cache"), "last": _STATE.get("last")}


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="GM3 本地终端探活")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    ok = available(force=a.force)
    h = health()
    if a.json:
        print(json.dumps(h, ensure_ascii=False, indent=2))
    else:
        print(("OK " if ok else "FAIL ") + (h.get("why") or ""))
        print("version:", h.get("version"), "| last:", h.get("last"))
    raise SystemExit(0 if ok else 1)
