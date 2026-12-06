# -*- coding: utf-8 -*-
"""data/tdxapi_source.py — tdx-api（Go 版通达信 HTTP 网关）统一入口（★2026-10-03 新增）

为什么有这一层
--------------
`data/tdx_source.py` 的定位是「通达信行情源的唯一入口」，但它只实现了 mootdx（Python/TCP）这一条
客户端。本机 2026-09 起 mootdx 的 8 台服务器**握手全通、取数全空**（见 tdx_source 模块头），
于是整个「通达信通道」在各消费方眼里等于不可用。

而同一批 7709 主站在**另两个客户端**上是好的：
  · `eltdx`（Rust 引擎，已整合进「数据源软件」）—— 2026-10-03 实测 K线/分时/逐笔/盘口全部可用；
  · `tdx-api`（Go，github.com/oficcejo/tdx-api，MIT）—— 本模块对接的就是它：把 7709 封装成
    **本机 HTTP 服务**（`docker-compose up -d`，或直接跑仓库自带 `web/server.exe`，免 Docker/Go）。

⇒ 本模块 = tdx_source 的**备选通道**：mootdx 死、但 tdx-api 服务在跑时，通达信行情仍可取得。
   ⚠ 它不是"独立数据源"：与 mootdx/eltdx **同上游主站**，救的是「客户端/部署面」，不是「上游挂掉」。

配置（`config/params.yaml` → `data.tdxapi`，**默认 enabled: false = 零行为变化**）
----------------------------------------------------------------------------
    data:
      tdxapi:
        enabled: false                  # 先在本机把 tdx-api 服务起起来再打开
        base_url: "http://127.0.0.1:8080"   # 也可用环境变量 TDXAPI_BASE_URL（设了即视为启用）
        timeout: 20

★单位口径（2026-10-03 **真服务端到端实测**，证据见 数据源软件/docs/13 §2.5）
--------------------------------------------------------------------------
  · K 线/指数：价 = 厘 ÷1000 = 元；`Volume` = **手**（日线 38330 手 vs bars.db 3,833,100 股 = 0.0100；
    分钟 5m vol=979 与 eltdx `volume_lots`=979 完全一致）；`Amount` = 厘 ÷1000 = 元。
  · `/api/quote` 盘口：价 = 元；**`Amount` 已是元（不得再除）**；`TotalHand/InsideDish/OuterDisc` = 手；
    挂单量 `Number` = **手**（与 eltdx 同刻逐档完全相等）。
    ★上游自带 API 文档把 `Number` 写成"股"、`Amount` 写成"厘"，**两处都与实测不符**。

契约（与 tdx_source 一致）：**绝不抛异常**，取不到/结构异常就返回 None / 空列表，由调用方降级。
只读，不落盘（落地见 数据源软件/datasource/adapters/tdxapi.py）。
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

BASE = Path(__file__).resolve().parent.parent
PARAMS = BASE / "config" / "params.yaml"
DEFAULT_BASE = "http://127.0.0.1:8080"
PROBE_CACHE = BASE / "data" / "cache" / "_tdxapi_probe.json"
PROBE_TTL = 6 * 3600

_STATE: Dict[str, Any] = {"checked": False, "ok": False, "why": "", "from_cache": False, "base": ""}


# ---------------------------------------------------------------- 配置

def _load_params() -> Dict[str, Any]:
    try:
        import yaml
        d = yaml.safe_load(PARAMS.read_text(encoding="utf-8")) or {}
        return (d.get("data") or {}).get("tdxapi") or {}
    except Exception:
        return {}


def _f(v: Any, default: float) -> float:
    """安全取 float：配置写错（如 timeout: abc）不能把 available() 一起带崩。"""
    try:
        return float(v)
    except (TypeError, ValueError):
        return float(default)


def config() -> Dict[str, Any]:
    """当前配置（文件 + 环境变量覆盖）。任何异常都退化为默认值，绝不抛。"""
    try:
        c = _load_params()
    except Exception:
        c = {}
    try:
        enabled = bool(c.get("enabled", False))
        base = str(os.environ.get("TDXAPI_BASE_URL") or c.get("base_url") or DEFAULT_BASE).rstrip("/")
        if os.environ.get("TDXAPI_BASE_URL"):
            enabled = True                 # 显式给了地址 = 用户要求用它
        codes = c.get("codes") or []
        if not isinstance(codes, (list, tuple)):
            codes = []
        return {"enabled": enabled, "base_url": base, "timeout": _f(c.get("timeout"), 20.0),
                "codes": list(codes)}
    except Exception:
        return {"enabled": False, "base_url": DEFAULT_BASE, "timeout": 20.0, "codes": []}


def state() -> Dict[str, Any]:
    """上一次探活/取数通道的结论（不触发探测）。"""
    return {k: _STATE.get(k) for k in ("ok", "why", "from_cache", "base")}


# ---------------------------------------------------------------- 探活

def _read_cache() -> Optional[tuple]:
    """读探活缓存；**必须校验 base_url**（否则换端口/mock 的结论会串台）。"""
    try:
        cfg = config()
        d = json.loads(PROBE_CACHE.read_text(encoding="utf-8"))
        if str(d.get("base")) != cfg["base_url"]:
            return None
        if time.time() - float(d.get("ts", 0)) >= PROBE_TTL:
            return None
        return bool(d.get("ok")), str(d.get("why") or "")
    except Exception:
        return None


def _write_cache(ok: bool, why: str) -> None:
    try:
        PROBE_CACHE.parent.mkdir(parents=True, exist_ok=True)
        PROBE_CACHE.write_text(json.dumps(
            {"ts": time.time(), "ok": ok, "why": why, "base": config()["base_url"],
             "at": time.strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def preflight(deep: bool = True) -> Dict[str, Any]:
    """诊断 tdx-api 网关的**四个前提**，回答「为什么不可用 / 缺什么 / 怎么补」。

    为什么单独做（2026-12-06）：`available()` 只回一个 False，没有上下文。
    本机实测定性是「配置未启用 + 网关未安装」，但使用者真正需要的是
    「我这一台到底缺哪一项、补上要多久」。四个前提逐条体检：

      1. 配置启用（`data.tdxapi.enabled` 或环境变量 `TDXAPI_BASE_URL`）
      2. 端口可达（TCP connect base_url）
      3. 本机具备安装/运行手段（二进制目录 / docker / go 工具链）
      4. 上游主站可达（该项由 tdx-api 自身负责，这里只做提示）

    返回 `{ok, blockers[], hints[], config, port}`。**不抛异常**（诊断本身不能崩）。
    """
    import shutil as _shutil
    import socket as _socket

    out: Dict[str, Any] = {"ok": False, "blockers": [], "hints": [], "config": {}, "port": {}}
    try:
        cfg = config()
    except Exception as exc:                              # noqa: BLE001
        out["blockers"].append(f"读取配置失败：{type(exc).__name__}: {exc}")
        return out
    out["config"] = {"enabled": cfg.get("enabled"), "base_url": cfg.get("base_url"),
                     "env_base_url": bool(os.environ.get("TDXAPI_BASE_URL"))}

    if not cfg.get("enabled"):
        out["blockers"].append("配置未启用：config/params.yaml → data.tdxapi.enabled = false")
        out["hints"].append("设环境变量 TDXAPI_BASE_URL=http://127.0.0.1:8080 即视为启用；"
                            "或把 enabled 改为 true")

    # 端口
    host, port = "127.0.0.1", 8080
    try:
        import urllib.parse as _up
        u = _up.urlsplit(str(cfg.get("base_url") or "http://127.0.0.1:8080"))
        host = u.hostname or host
        port = int(u.port or 8080)
    except Exception:                                     # noqa: BLE001
        pass
    if deep:
        try:
            with _socket.create_connection((host, port), timeout=1.5):
                out["port"] = {"host": host, "port": port, "listening": True}
        except OSError as exc:
            out["port"] = {"host": host, "port": port, "listening": False,
                           "error": f"{type(exc).__name__}: {exc}"}
            out["blockers"].append(f"端口不可达：{host}:{port} 无监听")
    else:
        out["port"] = {"host": host, "port": port, "listening": None}

    if deep:
        have = {"docker": bool(_shutil.which("docker")),
                "go": bool(_shutil.which("go")),
                "binary": False, "binary_path": ""}
        for cand in (r"C:\tdx-api-go", r"\tdx-api-go", str(BASE / "tools" / "tdx-api-go"),
                     r"D:\DEEPSEEK\_tdxapi"):   # ★2026-12-06：本机实测位置（仓库自带 web/server.exe）
            try:
                from pathlib import Path as _P
                cp = _P(cand)
                if cp.is_dir() and any(cp.rglob("server.exe")):
                    have["binary"] = True
                    have["binary_path"] = str(cp)
                    break
            except Exception:                             # noqa: BLE001
                continue
        out["install_means"] = have
        # ★2026-12-06：网关**已在运行**时，「有没有 docker/go/二进制」不再是前提。
        #   本机从仓库自带 web/server.exe 直接启动，安装检测却仍报「无法安装」——误判要修。
        _listening = bool((out.get("port") or {}).get("listening"))
        if not _listening and not (have["binary"] or have["docker"] or have["go"]):
            out["blockers"].append("本机无法安装/运行网关：无预编译二进制、无 docker、无 go 工具链")
            out["hints"].append("三条任选其一：①放下 web/server.exe 到 D:\\tdx-api-go\\；"
                                "②装 Docker 后 `docker compose up -d`；③装 Go 后 `go build ./web`。"
                                "参见 https://github.com/oficcejo/tdx-api")

    out["ok"] = not out["blockers"]
    if out["ok"]:
        out["hints"].append("四个前提均满足，可用 `available(True)` 复探一次确认取数")
    return out


def available(force: bool = False) -> bool:
    """tdx-api 服务是否可用（真探 `/api/server-status`，结论落盘缓存 6h、按 base_url 分辨）。

    ★未启用（params.yaml 里 enabled=false 且没有 TDXAPI_BASE_URL）→ 直接 False，**不发请求**。
    ★注意：`/api/server-status` 是上游**硬编码** `status=running, connected=true` 的（不反映主站可达性）
      ⇒ 它只等价于"HTTP 进程在跑"；**能不能取到数据由调用方自己按 None/空 判定**（本模块都这么判）。
    """
    try:
        cfg = config()
        _STATE["base"] = cfg["base_url"]
        if not cfg["enabled"]:
            _STATE.update({"checked": True, "ok": False,
                           "why": "未启用（params.yaml data.tdxapi.enabled=false）"})
            return False
        if _STATE["checked"] and not force:
            return bool(_STATE["ok"])
        _STATE["checked"] = True
        if not force:
            c = _read_cache()
            if c is not None:
                _STATE.update({"ok": c[0], "why": (c[1] + "（6h 内缓存结论）") if c[1] else "",
                               "from_cache": True})
                return c[0]
        data, err = _get("/api/server-status", timeout=min(3.0, cfg["timeout"]))
        ok = bool(data) and str((data or {}).get("status") or "") == "running"
        why = ("status=%s connected=%s" % ((data or {}).get("status"), (data or {}).get("connected"))
               if ok else (err or "服务返回非 running"))
        _STATE.update({"ok": ok, "why": why, "from_cache": False})
        _write_cache(ok, why)
        return ok
    except Exception as e:                                   # noqa: BLE001 —— 契约：绝不抛
        _STATE.update({"checked": True, "ok": False, "why": "探活异常: %s" % str(e)[:80]})
        return False


# ---------------------------------------------------------------- HTTP

def _transient(e: BaseException) -> bool:
    """本机 HTTP 的**偶发**套接字错误（不是"服务没起"）。

    ★2026-10-03 实测：对 Go 服务连发请求时偶发 `WinError 10035 无法立即完成一个非阻止性套接字操作`
      / `10053/10054 连接被中止` —— 同一 URL 直连 20 次全成功，说明是瞬时的，重试一次即可；
      而 `ConnectionRefused(10061)` 表示**服务没起**，那是环境问题，重试无意义（且会拖慢降级）。
    """
    s = str(e)
    return any(k in s for k in ("10035", "10053", "10054", "10060", "Connection reset",
                                "IncompleteRead", "RemoteDisconnected", "timed out"))


def _get(path: str, params: Optional[Dict[str, Any]] = None, timeout: float = 0.0) -> tuple:
    """GET → (data, error)。服务没起（ConnectionRefused）→ 立即失败；偶发套接字错误 → 重试 1 次。"""
    last = ""
    for attempt in range(2):
        try:
            cfg = config()
            url = cfg["base_url"] + path
            if params:
                url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
            req = urllib.request.Request(url, headers={"Accept": "application/json",
                                                       "User-Agent": "DSHQuant/tdxapi_source"})
            # ★timeout 必须是正数：`urlopen(timeout=0.0)` = **非阻塞 socket** → 立刻抛
            #   `WinError 10035 无法立即完成一个非阻止性套接字操作`（2026-10-03 实测踩到：
            #   不传 timeout 的 quote5/workday/income 全 None，而同 URL 直连 20/20 成功）。
            to = _f(timeout, cfg["timeout"])
            if to <= 0:
                to = cfg["timeout"] if cfg["timeout"] > 0 else 20.0
            with urllib.request.urlopen(req, timeout=to) as r:
                j = json.loads(r.read().decode("utf-8", "replace"))
        except Exception as e:                               # noqa: BLE001
            last = "%s: %s" % (type(e).__name__, str(e)[:140])
            if attempt == 0 and _transient(e):
                time.sleep(0.3)
                continue
            return None, last
        try:
            if isinstance(j, dict) and j.get("code") not in (0, None):
                return None, "服务端失败: %s" % (j.get("message") or j)
            return (j.get("data") if isinstance(j, dict) and "data" in j else j), ""
        except Exception as e:                               # noqa: BLE001
            return None, "响应解析异常: %s" % str(e)[:120]
    return None, last


def _yuan(v: Any) -> Optional[float]:
    """厘 → 元（**只用于 `protocol.Price` 字段**：K线/指数的价与 Amount、quote 的价）。
    ★`/api/quote` 的 `Amount` 已是元，**不能用这个函数**（见模块头单位口径）。"""
    try:
        return float(v) / 1000.0
    except (TypeError, ValueError):
        return None


def _int(v: Any, default: int) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return int(default)


def _limit(v: Any) -> int:
    """服务端 limit 参数：非正整数一律当 0（=不截断）。"""
    n = _int(v, 0)
    return n if n > 0 else 0


# ---------------------------------------------------------------- 取数

# ── 未来交易日兜底（★2026-12-06）──────────────────────────────────────────────
# 上游预编译二进制的 workday.db 只到 2026-09-30，之后一律 next=[]。
# 这里用 zzshare 的 trade_days（真实交易日，含未来，12h 缓存）补上，
# 让 `workday_next()` 与 `workday_is()` 在 DB 视野之外仍然有正确答案。
_CAL_CACHE: Dict[str, Any] = {"at": 0.0, "days": []}
_CAL_TTL = 6 * 3600.0
# ★2026-12-06：兜底日历必须落盘。它依赖 zzshare，而 zzshare 有匿名配额；
#   实测配额打满时 trade_days 失败 → 兜底也空 → calendar 又变成不可用。落盘后一次成功可撑 7 天。
_CAL_FILE = Path(__file__).resolve().parent / "cache" / "tdxapi_trade_days.json"
_CAL_FILE_TTL = 7 * 24 * 3600.0


def _calendar_days(start: str, end: str) -> List[str]:
    """[start, end] 区间内的真实交易日（ISO 字符串）。失败一律返回 []（不猜）。"""
    import time as _time
    now = _time.time()
    key = f"{start}~{end}"
    if _CAL_CACHE.get("key") == key and now - float(_CAL_CACHE.get("at") or 0) < _CAL_TTL:
        return list(_CAL_CACHE.get("days") or [])
    try:
        from data import zzshare_source as _ZZ          # 延迟导入：不用 zzshare 时零负担
        df = _ZZ.api().frame("trade_days", day_start=start, day_end=end)
        col = df.columns[0]
        days = sorted({str(v)[:10] for v in df[col].tolist() if str(v).strip()})
    except Exception:                                     # noqa: BLE001 —— 契约：不抛
        days = []
    if days:
        _CAL_CACHE.update({"key": key, "at": now, "days": days})
        try:                                              # 落盘（7 天有效）
            import json as _json
            _CAL_FILE.parent.mkdir(parents=True, exist_ok=True)
            _CAL_FILE.write_text(_json.dumps({"at": now, "days": days}), encoding="utf-8")
        except Exception:                                 # noqa: BLE001
            pass
        return days
    try:                                                  # 取不到 → 用落盘缓存兜住
        import json as _json
        blob = _json.loads(_CAL_FILE.read_text(encoding="utf-8"))
        if now - float(blob.get("at") or 0) < _CAL_FILE_TTL:
            cached = [d for d in (blob.get("days") or []) if start <= d <= end]
            if cached:
                _CAL_CACHE.update({"key": key, "at": now, "days": cached})
                return cached
    except Exception:                                     # noqa: BLE001
        pass
    _CAL_CACHE.update({"key": key, "at": now, "days": []})
    return []

def kline(code: str, period: str = "day", limit: int = 0, index: bool = False) -> Optional[pd.DataFrame]:
    """K 线 → DataFrame(datetime, open, high, low, close, vol, amount)；不可用/无数据 → None

    ★口径：**通达信原始价（不复权）**，与 `tdx_source.daily()` 的「不复权收盘」一致。
      vol 单位 = **手**（真服务实测：日线 38330 手 vs bars.db 3,833,100 股 = 0.0100；
      分钟 5m=979 与 eltdx `volume_lots`=979 完全一致）；amount = 元。
      tdx-api 另有 `/api/kline-all/ths`（同花顺"前复权"），但那是**差价复权**
      （实测 600519@2019-05-07 616.13 vs 标准 qfq 742.28 = −17.0%）→ **本函数不提供 qfq**。
    ★`index=True` 走 `/api/index/all`（**与个股是两个端点**：个股是 GetKlineDayAll，
      指数在协议里多解析 4 字节，混用会静默错价 ⇒ 绝不用个股端点当指数兜底）。
    """
    try:
        if not available():
            return None
        path = "/api/index/all" if index else "/api/kline-all/tdx"
        c = str(code).strip()
        if index and not c.lower().startswith(("sh", "sz", "bj")):
            c = ("sh" if c[:3] in ("000", "950", "999") else
                 "sz" if c.startswith("399") else
                 "bj" if c.startswith(("899", "83", "87", "43")) else "sh") + c.zfill(6)
        else:
            c = c.split(".")[0].zfill(6)
        params: Dict[str, Any] = {"code": c, "type": period}
        lim = _limit(limit)
        if lim:
            params["limit"] = lim
        data, err = _get(path, params, timeout=max(config()["timeout"], 40.0))
        if not data or not isinstance(data, dict):
            _STATE["why"] = err or "空响应"
            return None
        lst = data.get("list")
        if not isinstance(lst, list) or not lst:
            return None
        rows = []
        for it in lst:
            if not isinstance(it, dict):
                continue
            rows.append({"datetime": str(it.get("Time") or "")[:19], "open": _yuan(it.get("Open")),
                         "high": _yuan(it.get("High")), "low": _yuan(it.get("Low")),
                         "close": _yuan(it.get("Close")), "vol": it.get("Volume"),
                         "amount": _yuan(it.get("Amount"))})
        if not rows:
            return None
        df = pd.DataFrame(rows)
        df["datetime"] = pd.to_datetime(df["datetime"])
        return df.sort_values("datetime").reset_index(drop=True)
    except Exception as e:                                   # noqa: BLE001 —— 契约：绝不抛
        _STATE["why"] = "kline 解析异常: %s" % str(e)[:120]
        return None


def daily(code: str, n: int = 400, index: bool = False) -> Optional[Dict[str, float]]:
    """日线收盘序列 {YYYY-MM-DD: close}（**不复权**，与 tdx_source.daily 同口径）；取不到 → None

    为「换源不改口径」而设：`data/tdx_source.py::daily()` 的备选实现，调用方无需改口径。
    """
    try:
        df = kline(code, "day", limit=n, index=index)
        if df is None or len(df) == 0:
            return None
        out: Dict[str, float] = {}
        for t, c in zip(df["datetime"], df["close"]):
            if c is None:
                continue
            out[str(t)[:10]] = float(c)
        return out or None
    except Exception:                                        # noqa: BLE001
        return None


def minute(code: str, period: str = "minute5", limit: int = 800) -> Optional[pd.DataFrame]:
    """分钟 K 线（minute1/minute5/minute15/minute30/hour）；取不到 → None（原始价，vol=手）。

    ⚠ `minute1` 全量上限 24000 条 = 30 次 800 条拼接，单票可能几十秒（服务端先取全量再按 limit 截尾，
    且截尾在服务端做）⇒ 调用方按需给较小 limit 或自行设超时。
    """
    return kline(code, period, limit=limit)


def quote5(code: str) -> Optional[Dict[str, Any]]:
    """五档盘口快照 → dict；服务不可用/无数据 → None

    为什么单独提供：DSHQuant 侧此前**没有任何盘口资产**（data/lake/factors/l2 的微观结构因子是
    静态迁移件、无日更源）。本函数让 monitor 层/因子侧能直接拿到五档。

    ★单位（真服务实测，docs/13 §2.5）：价 = 元；`amount` = **元**；`volume_hand`/`inside_dish`/
      `outer_disc` = 手；`bidN_vol/askN_vol` = **手**（与 eltdx `QuoteLevel.volume` 同刻逐档完全相等；
      tdx-api 自带文档写"股"与实测不符）。`buy1_amount` = 买一价 × 买一量 × 100（元）。
    """
    try:
        if not available():
            return None
        num = str(code).split(".")[0].zfill(6)
        data, err = _get("/api/quote", {"code": num})
        if not isinstance(data, list) or not data:
            _STATE["why"] = err or "空响应"
            return None
        q = data[0]
        if not isinstance(q, dict):
            return None
        k = q.get("K") if isinstance(q.get("K"), dict) else {}
        out: Dict[str, Any] = {
            "code": q.get("Code") or num,
            "last": _yuan(k.get("Close")), "open": _yuan(k.get("Open")),
            "high": _yuan(k.get("High")), "low": _yuan(k.get("Low")),
            "prev_close": _yuan(k.get("Last")),
            "volume_hand": q.get("TotalHand"),                       # 手
            "amount": q.get("Amount"),                               # ★已是元，不换算
            "inside_dish": q.get("InsideDish"), "outer_disc": q.get("OuterDisc"),   # 手
            "server_time": str(q.get("ServerTime") or ""), "source": "tdxapi",
        }
        bl = [x for x in (q.get("BuyLevel") or []) if isinstance(x, dict)]
        sl = [x for x in (q.get("SellLevel") or []) if isinstance(x, dict)]
        for j in range(5):
            b = bl[j] if j < len(bl) else {}
            a = sl[j] if j < len(sl) else {}
            out["bid%d_price" % (j + 1)] = _yuan(b.get("Price"))
            out["bid%d_vol" % (j + 1)] = b.get("Number")             # 手
            out["ask%d_price" % (j + 1)] = _yuan(a.get("Price"))
            out["ask%d_vol" % (j + 1)] = a.get("Number")             # 手
        try:
            sb = sum(float(out.get("bid%d_vol" % i) or 0) for i in range(1, 6))
            ss = sum(float(out.get("ask%d_vol" % i) or 0) for i in range(1, 6))
        except (TypeError, ValueError):
            sb = ss = 0.0
        out["sum_bid_vol"] = sb or None
        out["sum_ask_vol"] = ss or None
        out["bid_ask_ratio"] = round((sb - ss) / (sb + ss), 6) if (sb + ss) else None
        b1 = out.get("bid1_price")
        v1 = out.get("bid1_vol")
        out["buy1_amount"] = (round(float(b1) * float(v1) * 100.0, 2)
                              if (b1 and v1) else None)              # 元（手→股）
        return out
    except Exception as e:                                   # noqa: BLE001 —— 契约：绝不抛
        _STATE["why"] = "quote5 解析异常: %s" % str(e)[:120]
        return None



def _is_from_calendar(date: str) -> Optional[bool]:
    """用真实日历回答"这天是否交易日"；查不到 → None（不猜）。"""
    try:
        import datetime as _dt
        d = str(date).replace("-", "")[:8]
        if len(d) != 8:
            return None
        day = _dt.date(int(d[:4]), int(d[4:6]), int(d[6:8]))
        lo = (day - _dt.timedelta(days=5)).isoformat()
        hi = (day + _dt.timedelta(days=5)).isoformat()
        days = _calendar_days(lo, hi)
        if not days:
            return None
        return day.isoformat() in days
    except Exception:                                     # noqa: BLE001
        return None


def workday_next(date: Optional[str] = None, count: int = 5) -> List[str]:
    """`/api/workday` 的 next（未来交易日 ISO 列表）；取不到 → []

    ★★2026-10-03 真服务实测（预编译 web/server.exe）：**这个功能拿不到数据** ——
      对未落入 `workday.db` 的日期（2026-10-09 / 10-12 / 11-02 / 2027-01-04）上游一律返回
      `is_workday=false` 且 `next=[]`（只有"前方窗口落在 DB 内"的查询，如 2026-01-04，才有 next）。
      ⇒ 上游二进制只认 DB 里已有的历史交易日。
      ★2026-12-06 起：DB 视野之外改由 zzshare `trade_days` 兜底（真实交易日，含未来），
      所以本函数不再恒空；兜底也失败时仍返回 []（不猜）。
    """
    try:
        if not available():
            return []
        params: Dict[str, Any] = {"count": max(1, min(_int(count, 1) or 1, 30))}
        if date:
            params["date"] = str(date).replace("-", "")
        data, err = _get("/api/workday", params)
        if not isinstance(data, dict):
            _STATE["why"] = err or "空响应"
            return []
        nxt = data.get("next")
        if not isinstance(nxt, list):
            return []
        out = []
        for it in nxt:
            if isinstance(it, dict):
                iso = str(it.get("iso") or "")[:10]
                if iso:
                    out.append(iso)
        if out:
            return out
        return _next_from_calendar(date, count)
    except Exception:                                        # noqa: BLE001
        return _next_from_calendar(date, count)


def _next_from_calendar(date: Optional[str], count: int) -> List[str]:
    """用 zzshare 交易日历补出"下一个交易日"，供 workday.db 视野之外使用。"""
    try:
        import datetime as _dt
        base = (str(date).replace("-", "")[:8] if date else "")
        start_d = (_dt.date(int(base[:4]), int(base[4:6]), int(base[6:8]))
                   if len(base) == 8 else _dt.date.today())
        span_end = start_d + _dt.timedelta(days=120)
        days = _calendar_days(start_d.isoformat(), span_end.isoformat())
        after = [d for d in days if d > start_d.isoformat()]
        return after[: max(1, min(_int(count, 1) or 1, 30))]
    except Exception:                                     # noqa: BLE001
        return []


def workday_is(date: str) -> Optional[bool]:
    """某个日期是否交易日；不可用/字段缺失 → None（**不猜**）。

    ★同样受上面那条实测限制：未落入 DB 的日期上游恒返回 false（**不是**"那天真的不是交易日"，
      而是"它不知道"）⇒ 本函数只在 `is_workday` 字段**存在**时转 bool，否则 None。
    """
    try:
        if not available():
            return None
        data, err = _get("/api/workday", {"date": str(date).replace("-", ""), "count": 1})
        if not isinstance(data, dict) or "is_workday" not in data:
            return None
        v = data.get("is_workday")
        if v is None:
            return _is_from_calendar(date)
        # ★网关对"workday.db 视野之外"的日期恒回 false —— 那不是"非交易日"，是"它不知道"。
        #   查一下真实日历，能查到就以日历为准。
        if v is False:
            cal = _is_from_calendar(date)
            if cal is not None:
                return cal
        return bool(v)
    except Exception:                                        # noqa: BLE001
        return None


def income(code: str, start_date: str, days: str = "5,10,20,60,120") -> Optional[pd.DataFrame]:
    """以 `start_date` 为基准的 N 日后收益（/api/income）→ DataFrame；不可用 → None

    ★★口径警告（**必须先读**）：上游 `/api/income` 的价源是 `getQfqKlineDay`，
      即 **10jqka `/v6/line/hs_<code>/01/all.js` 的"前复权"= 差价复权**（实测 2019-05-07 偏 −17.0%）。
      ⇒ 它**不能**与 `bars.db` 的 qfq/none 混用、也不能当"因子验收的独立算法"；
        只可用于**结构性交叉核对**（同口径内部一致性），任何写入因子的用途都不行。
      要用本系统口径的 forward return，请直接用 bars.db 自算。
    """
    try:
        if not available():
            return None
        num = str(code).split(".")[0].zfill(6)
        data, err = _get("/api/income", {"code": num,
                                         "start_date": str(start_date).replace("-", ""),
                                         "days": days})
        if not isinstance(data, dict):
            return None
        rows = []
        for it in (data.get("list") or []):
            if not isinstance(it, dict):
                continue
            rows.append({"code": num, "offset": it.get("offset"),
                         "time": str(it.get("time") or "")[:10],
                         "rise": it.get("rise"), "rise_rate": it.get("rise_rate"),
                         "price_source": "ths_diff_qfq（差价复权，勿与 bars.db 混用）"})
        return pd.DataFrame(rows) if rows else None
    except Exception:                                        # noqa: BLE001
        return None


__all__ = ["available", "state", "config", "kline", "daily", "minute", "quote5",
           "workday_next", "workday_is", "income", "DEFAULT_BASE"]


if __name__ == "__main__":
    import argparse as _ap
    import json as _json
    _p = _ap.ArgumentParser(description="\\u901a\\u8fbe\\u4fe1 tdx-api \\u7f51\\u5173\\u8bca\\u65ad")
    _p.add_argument("--preflight", action="store_true", help="\\u56db\\u4e2a\\u524d\\u63d0\\u9010\\u6761\\u4f53\\u68c0")
    _p.add_argument("--available", action="store_true", help="\\u771f\\u63a2\\u4e00\\u6b21")
    _p.add_argument("--json", action="store_true")
    _a = _p.parse_args()
    if _a.available:
        _out = {"ok": available(True), "state": state()}
    else:
        _out = preflight()
    print(_json.dumps(_out, ensure_ascii=False) if _a.json
          else _json.dumps(_out, ensure_ascii=False, indent=1))
