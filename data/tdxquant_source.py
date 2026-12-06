# -*- coding: utf-8 -*-
r"""data/tdxquant_source.py — 通达信官方量化接口 TdxQuant（tqcenter）统一入口（★2026-12-01 新增）

■ 它是什么（与仓内既有「通达信源」的区别）
  · `data/tdx_source.py` / `data/tdxapi_source.py` / `data/backfill_raw_eltdx.py` = **7709 行情协议**
    （mootdx / tdx-api / eltdx），只给 K 线/盘口类数据。
  · 本模块 = **TdxQuant**（官方量化 SDK，`C:\new_tdx64\PYPlugins\sys\tqcenter.py`，
    文档 https://help.tdx.com.cn/quant/）。走 `TPythClient.dll` ↔ **已登录的通达信客户端**，
    除 K 线外还给：股票列表/名称、基础信息与股本（`get_stock_info`）、更多信息（市值/换手/区间涨幅/
    涨跌停价，`get_more_info`）、板块列表与成份股、除权除息、快照、新股申购、可转债等。
  · **不需要 token、不走公网**（进程内 RPC 到本机客户端）⇒ 不怕限流/IP 风控，这是它作为备用源的核心价值。

■ 实测能力矩阵（2026-12-01，本机 C:\new_tdx64，TdxQuant 1.3.4 / Python 3.13）
  ✅ 可用：股票列表 5,584 只（`market="5"`，含 SH 2,320 / SZ 2,906 / BJ 358）
  ✅ 可用：全市场最新日 K 线 8 字段（Open/High/Low/Close/Volume/Amount/VolInStock/ForwardFactor），
          5,584 只 × 1 日 **10.8s**（含冷启动），单位实测：价=元 / Volume=**股** / Amount=**万元**
  ✅ 可用：`get_more_info_batch`（市值、换手、涨跌停价、区间涨幅…）、`get_stock_info_batch`（ST/沪深港通/
          融资标的/股本）、`get_market_snapshot_batch`（实时快照）、板块 587 个 + 成份股（0.02s/板块）、
          除权除息（0.03s/只）、股本历史、新股申购
  ❌ 不可用（本机现状，勿当成"接口不支持"）：**历史 K 线只有最新 1 天**、**分钟线为空**、
          专业财务（FnXXX）为 null、股票交易数据（gpjy）为 null、分笔/分时资金（exday）全 0
          ⇒ 根因是**客户端没有下载盘后数据/专业财务数据**（文档「系统-盘后数据下载」）。
          本机实测 `vipdoc\sh\lday` 只有 880003 一个文件（仓内 `update_tdx_postclose.py` 头注释也记了这点）
          ⇒ 历史回补仍走 eltdx/腾讯/本地 .day；下载了盘后数据后本模块会自动多出历史（无需改代码）。
  ❌ 不可用：交易日历（`get_trading_dates` 只回当天 1 条，不是区间日历）⇒ 日历仍以
          `data/trade_calendar.py`（离线官方表）为唯一真源。

■ 契约（与 `tdx_source.py` 一致）
  · **绝不抛异常**：取不到/结构异常/客户端没开 → 返回 None 或空 DataFrame/列表，由调用方降级。
  · 惰性初始化 + 进程内单例 + 进程级锁（tqcenter 是类级全局状态，不保证线程安全）。
  · 只读，不落盘（落库由调用方决定）；探活结论落 `data/cache/_tdxquant_probe.json`（6h TTL）。

■ 配置（`config/params.yaml` → `data.tdxquant`，**默认 enabled: true**）
    data:
      tdxquant:
        enabled: true
        tqcenter_dir: "C:/new_tdx64/PYPlugins/sys"   # 也可用环境变量 TDXQUANT_DIR 覆盖
        market: "5"                                  # 5 = 沪深京 A 股（实测 5,584 只）
        probe_code: "600519.SH"
        probe_ttl: 21600                             # 探活缓存秒数
        priority:                                    # 实测后的主备定位（供文档/运维查阅）
          daily_bar: backup
          stock_basic: backup
          sector_member: main
          limit_price: main

■ 用法
    from data import tdxquant_source as tqsrc
    if tqsrc.available():
        df = tqsrc.daily_bars(["600519.SH"], n=2)        # 归一化长表（见 DAILY_COLUMNS）
        info = tqsrc.more_infos(["600519.SH"])           # DataFrame(index=code)
        secs = tqsrc.sectors(); mem = tqsrc.sector_stocks(secs[0])
    print(tqsrc.state())                                 # {'ok':…, 'why':…, 'version':…}
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

BASE = Path(__file__).resolve().parent.parent
PARAMS = BASE / "config" / "params.yaml"
PROBE_CACHE = BASE / "data" / "cache" / "_tdxquant_probe.json"
DEFAULT_DIR = r"C:\new_tdx64\PYPlugins\sys"
DEFAULT_MARKET = "5"
PROBE_TTL = 6 * 3600
CLIENT_EXES = ("tdxw.exe", "tdxw64.exe", "tdxwqp.exe", "tdxwquant.exe")

#: daily_bars() 归一化长表列（与 bars.db::daily_bar 对齐；volume=股、amount=元）
DAILY_COLUMNS = ["code", "date", "open", "high", "low", "close",
                 "volume", "amount", "vol_in_stock", "forward_factor"]

_TQ_LOCK = threading.RLock()
_STATE: Dict[str, Any] = {"checked": False, "ok": False, "why": "", "from_cache": False,
                          "version": {}, "dir": "", "client_pid": 0}
_TQ_MOD = None
_TQ_INITED = False


# ---------------------------------------------------------------- 配置

def _load_params() -> Dict[str, Any]:
    try:
        import yaml
        d = yaml.safe_load(PARAMS.read_text(encoding="utf-8")) or {}
        return (d.get("data") or {}).get("tdxquant") or {}
    except Exception:
        return {}


def _f(v: Any, default: float) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return float(default)


def config() -> Dict[str, Any]:
    """当前配置（params.yaml + 环境变量）。任何异常都退化为默认值，绝不抛。"""
    try:
        c = _load_params()
    except Exception:
        c = {}
    if not isinstance(c, dict):
        c = {}
    enabled = bool(c.get("enabled", True))
    if str(os.environ.get("TDXQUANT_DISABLED") or "").strip() in ("1", "true", "True", "yes"):
        enabled = False
    d = str(os.environ.get("TDXQUANT_DIR") or c.get("tqcenter_dir") or DEFAULT_DIR).strip()
    market = str(c.get("market") or DEFAULT_MARKET).strip() or DEFAULT_MARKET
    probe_code = str(c.get("probe_code") or "600519.SH").strip()
    ttl = _f(c.get("probe_ttl"), PROBE_TTL)
    pri = c.get("priority") if isinstance(c.get("priority"), dict) else {}
    return {"enabled": enabled, "tqcenter_dir": d, "market": market,
            "probe_code": probe_code, "probe_ttl": max(60.0, ttl), "priority": pri}


# ---------------------------------------------------------------- 基础设施

def _client_pid() -> int:
    """已登录的通达信客户端 pid（找不到 → 0）。psutil 缺失时退回 tasklist。"""
    try:
        import psutil
        for p in psutil.process_iter(["pid", "name"]):
            try:
                if (p.info.get("name") or "").lower() in CLIENT_EXES:
                    return int(p.info["pid"])
            except Exception:
                continue
        return 0
    except Exception:
        pass
    try:
        import subprocess
        out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"],
                             capture_output=True, text=True, timeout=8).stdout or ""
        for line in out.splitlines():
            low = line.lower()
            for exe in CLIENT_EXES:
                if exe in low:
                    parts = [x.strip('"') for x in line.split('","')]
                    try:
                        return int(parts[1])
                    except Exception:
                        return -1
    except Exception:
        return 0
    return 0


def _load_tq():
    """惰性导入 tqcenter（失败 → None 并记录原因）。只导一次。"""
    global _TQ_MOD
    if _TQ_MOD is not None:
        return _TQ_MOD
    d = config()["tqcenter_dir"]
    try:
        if not Path(d).is_dir():
            _STATE["why"] = f"tqcenter 目录不存在: {d}"
            return None
        if d not in sys.path:
            sys.path.insert(0, d)
        from tqcenter import tq as _tq          # noqa: PLC0415
        _TQ_MOD = _tq
        _STATE["dir"] = d
        return _TQ_MOD
    except Exception as e:                       # noqa: BLE001
        _STATE["why"] = f"导入 tqcenter 失败: {type(e).__name__}: {str(e)[:120]}"
        return None


def _ensure_init() -> Optional[object]:
    """确保已初始化（进程内一次）。失败 → None。"""
    global _TQ_INITED
    with _TQ_LOCK:
        tq = _load_tq()
        if tq is None:
            return None
        if _TQ_INITED:
            return tq
        try:
            tq.initialize(str(Path(__file__).resolve()))
            _TQ_INITED = True
            try:
                _STATE["version"] = tq.get_version() or {}
            except Exception:
                _STATE["version"] = {}
            return tq
        except Exception as e:                   # noqa: BLE001
            _STATE["why"] = f"tq.initialize 失败: {type(e).__name__}: {str(e)[:160]}"
            _TQ_INITED = False
            return None


def close() -> None:
    """关闭连接（进程退出会自动关；测试/重启探活时可手动调）。"""
    global _TQ_INITED
    with _TQ_LOCK:
        tq = _TQ_MOD
        if tq is not None and _TQ_INITED:
            try:
                tq.close()
            except Exception:
                pass
        _TQ_INITED = False


def reset() -> None:
    """清空探活缓存与初始化状态（不关连接），下次 available(force=True) 会重探。"""
    _STATE.update({"checked": False, "ok": False, "why": "", "from_cache": False})
    try:
        PROBE_CACHE.unlink(missing_ok=True)
    except Exception:
        pass


def state() -> Dict[str, Any]:
    """当前探活结论（不触发探测）。"""
    s = dict(_STATE)
    s["config"] = {k: v for k, v in config().items() if k != "priority"}
    return s


def _read_cache() -> Optional[Dict[str, Any]]:
    try:
        d = json.loads(PROBE_CACHE.read_text(encoding="utf-8"))
        if time.time() - float(d.get("ts", 0)) >= config()["probe_ttl"]:
            return None
        if str(d.get("dir") or "") != config()["tqcenter_dir"]:
            return None                          # 换了安装目录 → 旧结论作废
        return d
    except Exception:
        return None


def _write_cache(d: Dict[str, Any]) -> None:
    try:
        PROBE_CACHE.parent.mkdir(parents=True, exist_ok=True)
        d = dict(d)
        d["ts"] = time.time()
        d["dir"] = config()["tqcenter_dir"]
        d["at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        PROBE_CACHE.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def available(force: bool = False) -> bool:
    """TdxQuant 是否**真能取数**（客户端在跑 + 初始化成功 + 拉得到一根日 K）。

    ★与 `tdx_source.mootdx_alive()` 同一原则：TCP/进程"在"不算活，必须实际取到数据。
    ★结论落盘 6h（`data/cache/_tdxquant_probe.json`）；force=True 立即重探。
    """
    cfg = config()
    if not cfg["enabled"]:
        _STATE.update({"checked": True, "ok": False, "why": "配置已禁用（data.tdxquant.enabled=false）"})
        return False
    if _STATE["checked"] and not force:
        return bool(_STATE["ok"])
    if not force:
        c = _read_cache()
        if c is not None:
            _STATE.update({"checked": True, "ok": bool(c.get("ok")), "from_cache": True,
                           "why": (str(c.get("why") or "") + "（6h 内缓存结论）"),
                           "version": c.get("version") or {}, "dir": str(c.get("dir") or "")})
            return bool(c.get("ok"))

    pid = _client_pid()
    _STATE["client_pid"] = pid
    if not pid:
        _STATE.update({"checked": True, "ok": False, "from_cache": False,
                       "why": "通达信客户端未运行（TdxQuant 依赖客户端进程）"})
        _write_cache({"ok": False, "why": _STATE["why"], "version": {}, "pid": 0})
        return False

    tq = _ensure_init()
    if tq is None:
        _STATE.update({"checked": True, "ok": False, "from_cache": False})
        _write_cache({"ok": False, "why": _STATE["why"], "version": {}, "pid": pid})
        return False
    try:
        with _TQ_LOCK:
            d = tq.get_market_data(stock_list=[cfg["probe_code"]], period="1d", count=2)
        ok = bool(isinstance(d, dict) and d.get("Close") is not None
                  and not d["Close"].empty)
        _STATE.update({"checked": True, "ok": ok, "from_cache": False,
                       "why": "" if ok else "初始化成功但取不到 %s 的日 K" % cfg["probe_code"]})
    except Exception as e:                       # noqa: BLE001
        _STATE.update({"checked": True, "ok": False, "from_cache": False,
                       "why": f"探活取数异常: {type(e).__name__}: {str(e)[:120]}"})
    _write_cache({"ok": _STATE["ok"], "why": _STATE["why"],
                  "version": _STATE.get("version") or {}, "pid": pid})
    return bool(_STATE["ok"])


# ---------------------------------------------------------------- 底层调用

def _call(fn_name: str, *args, **kwargs):
    """受锁调用 tq.<fn>；任何异常 → None（不抛）。"""
    tq = _ensure_init()
    if tq is None:
        return None
    fn = getattr(tq, fn_name, None)
    if fn is None:
        _STATE["why"] = f"tqcenter 无此函数: {fn_name}"
        return None
    try:
        with _TQ_LOCK:
            return fn(*args, **kwargs)
    except Exception as e:                       # noqa: BLE001
        _STATE["why"] = f"{fn_name} 调用异常: {type(e).__name__}: {str(e)[:160]}"
        # tqcenter 在参数/连接异常时会自行 close()，下次调用会自动重连
        return None


def _norm_code(code: Any) -> str:
    """任意写法 → '600519.SH'；无法识别 → ''。

    ★支持仓内四种历史写法：`600519` / `600519.SH` / `sh600519` / `SH.000001`（bars.db 指数前缀式）。
      `SH.000001` 这种「前缀.数字」不是 TQ 口径，必须转成 `000001.SH`（2026-12-01 实测：
      原样传给 get_market_data 会让整批返回空 —— 一个坏 code 拖垮整批备用源）。
    """
    try:
        from data.code_norm import to_suffix          # noqa: PLC0415
        out = str(to_suffix(str(code)) or "").upper()
        if out and out.rsplit(".", 1)[-1] in ("SH", "SZ", "BJ"):
            return out
    except Exception:
        pass
    s = str(code or "").strip().upper()
    if "." in s:
        a, b = s.split(".", 1)
        if b in ("SH", "SZ", "BJ") and len(a) == 6 and a.isdigit():
            return f"{a}.{b}"
    digits = "".join(ch for ch in s if ch.isdigit())
    if len(digits) != 6:
        return ""
    prefix = "".join(ch for ch in s if ch.isalpha())
    if prefix in ("SH", "SZ", "BJ"):
        return f"{digits}.{prefix}"
    if digits.startswith(("92", "4", "8")):
        return digits + ".BJ"          # ★R797：92x 北交所必须先判，否则被 9→沪吞掉
    if digits.startswith(("6", "9", "5")):
        return digits + ".SH"
    return digits + ".SZ"


def _norm_codes(codes) -> List[str]:
    if isinstance(codes, str):
        codes = [codes]
    out, seen = [], set()
    for c in codes or []:
        n = _norm_code(c)
        if n and n not in seen:
            seen.add(n)
            out.append(n)
    return out


def _num(v) -> Optional[float]:
    try:
        f = float(v)
        if f != f:                                   # NaN
            return None
        return f
    except (TypeError, ValueError):
        return None


def normalize_code(code: Any) -> str:
    """对外暴露的代码归一（同 `_norm_code`）。"""
    return _norm_code(code)


def is_stock_code(code: Any) -> bool:
    """是否**个股**（排除 bars.db 里的指数前缀式代码：SH.000001 / SZ.399001 / 880xxx / 999999）。

    ★备用源只补个股：指数行由 `fetch_index_daily` 单独维护，混进来会污染 stock 截面。
    """
    c = _norm_code(code)
    if not c:
        return False
    d, _, mkt = c.partition(".")
    if mkt == "SH" and d.startswith(("000", "880", "881", "999", "950")):
        return False
    if mkt == "SZ" and d.startswith("399"):
        return False
    return True


# ---------------------------------------------------------------- 基础信息 / 列表

def version() -> Dict[str, Any]:
    """tqcenter 版本（初始化后可得；未初始化 → {}）。"""
    if not _STATE.get("version"):
        _ensure_init()
    return dict(_STATE.get("version") or {})


def stock_list(with_name: bool = False) -> List[Any]:
    """股票列表。with_name=False → ['000001.SZ', …]；True → [{'Code','Name'}, …]。

    ★market 必须是通达信市场号：实测 **"5" = 沪深京 A 股 5,584 只**；
      传 "AG"/"ZS"/"0"/"1"/"2" 返回的是 999999.SH/880003.SH 两条**指数**占位
      （TdxQuant 1.3.4 对 `type=0` 的 market 解析如此，勿照文档字面写 "AG"）。
    """
    cfg = config()
    raw = _call("get_stock_list", market=cfg["market"], list_type=1 if with_name else 0)
    if not isinstance(raw, list):
        return []
    if with_name:
        out = []
        for it in raw:
            if isinstance(it, dict) and it.get("Code"):
                out.append({"Code": _norm_code(it.get("Code")), "Name": str(it.get("Name") or "")})
        return out
    return [c for c in (_norm_code(x) for x in raw) if c]


def stock_infos(codes, fields: Optional[List[str]] = None) -> Optional[pd.DataFrame]:
    """基础信息批量（ST/沪深港通/融资标的/股本/所属指数…）→ DataFrame(index=code)。

    关键列：IsSTGP / IsQuitGP / BelongHS300 / BelongHSGT / BelongRZRQ /
            ActiveCapital(流通股本,万股) / J_zgb(总股本,万股) / Name / Unit / VolBase
    """
    cs = _norm_codes(codes)
    if not cs:
        return None
    df = _call("get_stock_info_batch", stock_list=cs, field_list=list(fields or []),
               return_df=True)
    return df if isinstance(df, pd.DataFrame) and not df.empty else None


def more_infos(codes, fields: Optional[List[str]] = None) -> Optional[pd.DataFrame]:
    """更多信息批量（市值/换手/涨跌停价/区间涨幅）→ DataFrame(index=code)。

    关键列：ZTPrice / DTPrice（涨跌停价）/ Zsz / Ltsz（总/流通市值，亿）/ fHSL（换手%）
            ZAF（涨幅%）/ ZAFPre5|10|20|30 / fLianB（量比）/ HqDate
    """
    cs = _norm_codes(codes)
    if not cs:
        return None
    df = _call("get_more_info_batch", stock_list=cs, field_list=list(fields or []),
               return_df=True)
    return df if isinstance(df, pd.DataFrame) and not df.empty else None


def snapshots(codes, fields: Optional[List[str]] = None) -> Optional[pd.DataFrame]:
    """实时快照批量 → DataFrame(index=code)：LastClose/Open/Max/Min/Now/Volume/Amount…"""
    cs = _norm_codes(codes)
    if not cs:
        return None
    df = _call("get_market_snapshot_batch", stock_list=cs, field_list=list(fields or []),
               return_df=True)
    return df if isinstance(df, pd.DataFrame) and not df.empty else None


def stock_info(code) -> Dict[str, Any]:
    """单只基础信息（dict）。"""
    c = _norm_code(code)
    d = _call("get_stock_info", c) if c else None
    return d if isinstance(d, dict) else {}


def more_info(code) -> Dict[str, Any]:
    """单只更多信息（dict）。"""
    c = _norm_code(code)
    d = _call("get_more_info", c) if c else None
    return d if isinstance(d, dict) else {}


def gb_info(code, dates: List[str], count: Optional[int] = None) -> List[Dict[str, Any]]:
    """股本历史（Ltgb 流通股本 / Zgb 总股本，单位：股）。dates 需升序。"""
    c = _norm_code(code)
    if not c or not dates:
        return []
    d = _call("get_gb_info", stock_code=c, date_list=[str(x) for x in dates],
              count=int(count if count is not None else len(dates)))
    return d if isinstance(d, list) else []


def divid_factors(code, start_time: str = "", end_time: str = "") -> Optional[pd.DataFrame]:
    """除权除息（index=日期；列 Type/Bonus/AllotPrice/ShareBonus/Allotment）。"""
    c = _norm_code(code)
    if not c:
        return None
    df = _call("get_divid_factors", stock_code=c, start_time=start_time, end_time=end_time)
    return df if isinstance(df, pd.DataFrame) and not df.empty else None


def ipo_info(ipo_type: int = 2, ipo_date: int = 1) -> List[Any]:
    """新股/新债申购（ipo_type 0=新股 1=新债 2=两者；ipo_date 0=今天 1=今天及以后）。"""
    d = _call("get_ipo_info", ipo_type=int(ipo_type), ipo_date=int(ipo_date))
    return d if isinstance(d, list) else []


# ---------------------------------------------------------------- 板块

def sectors() -> List[str]:
    """通达信板块代码表（实测 587 个：880xxx 行业/概念/风格 + 881xxx 研究行业）。"""
    d = _call("get_sector_list", list_type=0)
    return [str(x) for x in d] if isinstance(d, list) else []


def sector_stocks(sector_code) -> List[str]:
    """板块成份股（返回 '600519.SH' 形式）。"""
    d = _call("get_stock_list_in_sector", str(sector_code))
    return [c for c in (_norm_code(x) for x in d) if c] if isinstance(d, list) else []


def relation(code) -> List[Dict[str, Any]]:
    """个股所属板块（含 BlockType=行业/概念/风格）。"""
    c = _norm_code(code)
    d = _call("get_relation", c) if c else None
    return d if isinstance(d, list) else []


# ---------------------------------------------------------------- K 线

def kline(codes, period: str = "1d", count: int = 0, start_time: str = "",
          end_time: str = "", adjust: str = "none", fields: Optional[List[str]] = None):
    """原始 K 线 → {字段: DataFrame(index=时间, columns=code)}；失败 → None。

    ★`fill_data=False`：**不做前向填充**，停牌/缺失留 NaN（否则下游会把"填充价"当成交）。
    ★历史深度取决于客户端「盘后数据下载」：本机未下载时只有最新 1 天（见模块头）。
    """
    cs = _norm_codes(codes)
    if not cs:
        return None
    kw = dict(stock_list=cs, period=str(period), dividend_type=str(adjust or "none"),
              fill_data=False)
    if fields:
        kw["field_list"] = list(fields)
    if count and int(count) > 0:
        kw["count"] = int(count)
    else:
        if start_time:
            kw["start_time"] = str(start_time)
        if end_time:
            kw["end_time"] = str(end_time)
        kw["count"] = -1
    d = _call("get_market_data", **kw)
    return d if isinstance(d, dict) and d else None


def daily_bars(codes, n: int = 1, adjust: str = "none") -> Optional[pd.DataFrame]:
    """日线 → 归一化长表（DAILY_COLUMNS）。取不到 → None。

    单位（**2026-12-01 实测，40 只跨沪深/科创/北交所 与 bars.db 对齐**）：
      open/high/low/close = 元；volume = **股**（不是手）；amount = **万元 → 这里已 ×1e4 = 元**。
    `date` 为 'YYYY-MM-DD'。只返回 TQ 真有数据的行（NaN 收盘的行丢弃）。
    """
    try:
        d = kline(codes, period="1d", count=max(1, int(n)), adjust=adjust)
        if not d:
            return None
        close = d.get("Close")
        if close is None or getattr(close, "empty", True):
            return None
        dates = [pd.Timestamp(t).strftime("%Y-%m-%d") for t in close.index]

        def col(field: str, code):
            f = d.get(field)
            if f is None or code not in f.columns:
                return None
            return f[code]

        rows = []
        for code in close.columns:
            cser, oser, hser, lser = (col("Close", code), col("Open", code),
                                      col("High", code), col("Low", code))
            vser, aser = col("Volume", code), col("Amount", code)
            iser, fser = col("VolInStock", code), col("ForwardFactor", code)
            for i, dt in enumerate(dates):
                c = _num(cser.iloc[i])
                if c is None or c <= 0:
                    continue                            # 停牌/无数据 → 不造 bar
                amt = _num(aser.iloc[i]) if aser is not None else None
                rows.append({
                    "code": code, "date": dt,
                    "open": _num(oser.iloc[i]) if oser is not None else None,
                    "high": _num(hser.iloc[i]) if hser is not None else None,
                    "low": _num(lser.iloc[i]) if lser is not None else None,
                    "close": c,
                    "volume": _num(vser.iloc[i]) if vser is not None else None,
                    "amount": None if amt is None else amt * 1e4,   # 万元 → 元
                    "vol_in_stock": _num(iser.iloc[i]) if iser is not None else None,
                    "forward_factor": _num(fser.iloc[i]) if fser is not None else None,
                })
        if not rows:
            return None
        return pd.DataFrame(rows, columns=DAILY_COLUMNS)
    except Exception as e:                               # noqa: BLE001
        _STATE["why"] = f"daily_bars 归一化异常: {type(e).__name__}: {str(e)[:160]}"
        return None


def health() -> Dict[str, Any]:
    """一行式健康摘要（给任务日志/数据页用）。"""
    ok = available()
    s = state()
    return {"ok": bool(ok), "why": s.get("why", ""), "from_cache": s.get("from_cache"),
            "version": (s.get("version") or {}).get("version", ""),
            "dir": s.get("dir", ""), "client_pid": _client_pid() or s.get("client_pid", 0),
            "role": config().get("priority", {})}


if __name__ == "__main__":                       # 手工探活：python data/tdxquant_source.py
    import argparse
    ap = argparse.ArgumentParser(description="TdxQuant 探活")
    ap.add_argument("--force", action="store_true", help="忽略 6h 缓存重探")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    ok = available(force=a.force)
    h = health()
    if a.json:
        print(json.dumps(h, ensure_ascii=False, indent=2))
    else:
        print(("✅ 可用" if ok else "❌ 不可用") + " — " + str(h.get("why") or ""))
        print("版本:", h.get("version"), "｜目录:", h.get("dir"), "｜客户端 pid:", h.get("client_pid"))
    sys.exit(0 if ok else 1)
