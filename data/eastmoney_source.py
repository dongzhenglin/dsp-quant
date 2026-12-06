# -*- coding: utf-8 -*-

r"""data/eastmoney_source.py — 东方财富免费 HTTP 端点统一入口（★2026-12-01 新增）



■ 它是什么

  东方财富没有官方开发者平台，免费数据 = 其网站前端用的**公开、免鉴权** HTTP 端点

  （push2 实时/列表、push2his 历史、datacenter-web 报表、reportapi 研报、search-api 搜索）。

  社区（AKShare/efinance 等）都在用同一批端点。本模块把它们收敛成**一个适配层**：

  统一 secid 转换 / 强制 IPv4 / 限速 / JSONP 解析 / 端点级探活，且**绝不抛异常**。



■ ★本机最重要的两个坑（2026-12-01 实测，已写进边界第 89 条）

  1. **必须强制 IPv4**。`push2his/push2.eastmoney.com` 有 AAAA 记录，Windows/Python 默认优先 IPv6，

     而本机到东财 IPv6 边缘是**黑洞**（服务端直接断连，表现为 `RemoteDisconnected`）——

     看起来像"IP 级风控"，其实换 IPv4 就通。实测：

       · IPv6：kline/clist/ulist 全部 `curl: (56) server closed abruptly`；

       · IPv4：kline 0.6s、`ulist` 500 只 0.08s、clist 100/页 0.07s、datacenter 0.2s 全部正常。

     ⇒ 本模块的 HTTPS 连接**只解析 A 记录**（`socket.AF_INET`），并可用 `force_ipv4()` 给同进程其它

       东财 fetcher 兜底（它们用 requests/urllib 默认会走 IPv6）。

  2. **JSONP 更稳**：给 `cb=` 回调名后，服务端不再把裸 JSON 请求当爬虫。本模块默认带 `cb`。



■ 实测能力（2026-12-01 本机）

  ✅ `ulist.np` 批量快照：500 只/请求 0.08s（含 OHLC/量额/前收/市值）⇒ 全市场 12 请求 ≈ 1s（网络）

  ✅ `clist` 全市场列表：100 条/页 0.07s（60 页 ≈ 4s）

  ✅ `push2his kline`：单票 0.6s（10 根）/ 1.25s（300 根），含 `dktotal` 可判断历史深度

  ✅ `push2his fflow`：资金流日线（主力/超大/大/中/小）

  ✅ `datacenter-web`：龙虎榜 104 行/0.28s、解禁 0.16s、两融/股东 5~9s（分页大表）

  ⚠ `reportapi` 需正确参数（本模块只做薄封装）；`search-api` 403（需浏览器 cookie，未接）



■ 契约

  · 绝不抛异常：取不到 → None / 空列表；

  · 限速：进程内最小间隔（默认 1.0s，可配；东财突发限流有长冷却，勿调太小），批量接口不逐只等；

  · 探活分端点：`probe()` 返回 quote/kline/report 三块，不搞"一个布尔代表全部"。



■ 配置（`config/params.yaml` → `data.eastmoney`；默认 enabled: true）

    data:

      eastmoney:

        enabled: true

        min_interval: 1.0

        batch: 500                 # ulist 每批只数

        timeout: 15

        probe_ttl: 21600

        force_ipv4: true



■ 用法

    from data import eastmoney_source as em

    if em.available("quote"):

        df = em.quotes(["600519.SH", "000001.SZ"])       # 批量快照（DataFrame）

    k = em.kline("600519.SH", count=300, adjust="none")  # 日线（含 volume=手、amount=元）

    rep = em.report("RPT_DAILYBILLBOARD_DETAILS", page_size=100, max_pages=2)

    print(em.probe())                                    # 端点级健康

"""

from __future__ import annotations



import http.client

import json

import os

import re

import socket

import ssl

import threading

import time

import urllib.parse

from pathlib import Path

from typing import Any, Dict, List, Optional



import pandas as pd



from data.net_ipv4 import (install as _install_ipv4, restore as _restore_ipv4,

                           raw_getaddrinfo as _raw_getaddrinfo)



BASE = Path(__file__).resolve().parent.parent

PARAMS = BASE / "config" / "params.yaml"

PROBE_CACHE = BASE / "data" / "cache" / "_eastmoney_probe.json"

PROBE_TTL = 6 * 3600

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "

      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

HEADERS = {"User-Agent": UA, "Referer": "https://quote.eastmoney.com/",

           "Accept": "*/*", "Accept-Language": "zh-CN,zh;q=0.9"}

CB = "jQuery112400000000000000000_1700000000000"

UT_KLINE = "7eea3edcaed734bea9cbfc24409ed989"

UT_LIST = "bd1d9ddb04089700cf9c27f6f7426281"



_STATE: Dict[str, Any] = {"checked": {}, "why": {}, "ipv4_patched": False}

_LOCK = threading.RLock()

_LAST = [0.0]





# ---------------------------------------------------------------- 配置



def _load_params() -> Dict[str, Any]:

    try:

        import yaml

        d = yaml.safe_load(PARAMS.read_text(encoding="utf-8")) or {}

        return (d.get("data") or {}).get("eastmoney") or {}

    except Exception:

        return {}





def _f(v, default: float) -> float:

    try:

        return float(v)

    except (TypeError, ValueError):

        return float(default)





def config() -> Dict[str, Any]:

    c = _load_params()

    if not isinstance(c, dict):

        c = {}

    en = bool(c.get("enabled", True))

    if str(os.environ.get("EASTMONEY_DISABLED") or "").strip() in ("1", "true", "yes"):

        en = False

    return {"enabled": en,

            "min_interval": max(0.0, _f(c.get("min_interval"), 1.0)),

            "batch": max(1, int(_f(c.get("batch"), 500))),

            "timeout": max(3.0, _f(c.get("timeout"), 15)),

            "probe_ttl": max(60.0, _f(c.get("probe_ttl"), PROBE_TTL)),

            "force_ipv4": bool(c.get("force_ipv4", True))}





# ---------------------------------------------------------------- IPv4



def force_ipv4(enable: bool = True) -> bool:

    """把本进程的 DNS 解析限制为 IPv4（东财 IPv6 边缘黑洞）。



    ★实现已收敛到 `data/net_ipv4.py`（包导入时默认自动安装，`DSQ_FORCE_IPV4=0` 可关）；

      这里保留同名函数只为兼容旧调用/测试。返回当前是否已生效。

    """

    if not enable:

        _restore_ipv4()

        _STATE["ipv4_patched"] = False

        return False

    _install_ipv4()

    _STATE["ipv4_patched"] = True

    return True





# ---------------------------------------------------------------- HTTP



class _V4HTTPSConnection(http.client.HTTPSConnection):

    """只走 IPv4 的 HTTPS 连接（绕开东财 IPv6 黑洞）。"""



    def connect(self):                                  # noqa: D401

        # ★用 net_ipv4 的**原始**解析器：即使全局 patch 被关掉，本连接也强制 A 记录

        infos = _raw_getaddrinfo(self.host, self.port, socket.AF_INET, socket.SOCK_STREAM)

        if not infos:

            raise OSError("no IPv4 address for %s" % self.host)

        af, socktype, proto, _canon, sa = infos[0]

        sock = socket.socket(af, socktype, proto)

        sock.settimeout(self.timeout)

        try:

            sock.connect(sa)

            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)

        except Exception:

            sock.close()

            raise





class _V6HTTPSConnection(http.client.HTTPSConnection):

    """只走 IPv6 的 HTTPS 连接（★2026-12-06：本机实测 IPv4 被挡、IPv6 通）。"""



    def connect(self):                                  # noqa: D401

        infos = _raw_getaddrinfo(self.host, self.port, socket.AF_INET6, socket.SOCK_STREAM)

        if not infos:

            raise OSError("no IPv6 address for %s" % self.host)

        af, socktype, proto, _canon, sa = infos[0]

        sock = socket.socket(af, socktype, proto)

        sock.settimeout(self.timeout)

        try:

            sock.connect(sa)

            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)

        except Exception:

            sock.close()

            raise





_CTX = ssl.create_default_context()



# ★2026-12-06：**上游 WAF 断连的主机短路记忆**。

#   实测：push2 / push2his 对本机 IP 在 TLS 阶段直接断连（6 种变体 0.05~0.09s 全断，

#   含明文 HTTP、换 60. 前缀主机、无 Referer；datacenter-web 正常）。

#   这不是代码缺陷，但旧实现每次调用都要：2 次重试 → 0.3/0.6s 退避 → 删探活缓存，

#   单次约 1s。按票回补 5000 只就是 80 分钟的纯浪费。

#   这里记住"哪台主机在什么时候之前别再试"，期内直接返回 None 并给出可读原因。

# ★2026-12-06：每台主机当前"可用的协议族"（4 或 6）。4 失败自动切 6，反之亦然。

_FAMILY: Dict[str, int] = {}
# 本次故障排查中每台主机**已试过**的协议族（两族都试过才记短路）
_TRIED: Dict[str, set] = {}



_HOST_DOWN: Dict[str, float] = {}

HOST_DOWN_TTL = 300.0

_DOWN_MARKERS = ("RemoteDisconnected", "Remote end closed", "ConnectionReset", "10054",

                 "Connection aborted", "ConnectionAborted", "ConnectionRefused", "11001")





def blocked_hosts() -> Dict[str, float]:

    """当前处于短路期的主机 {host: 剩余秒数}。"""

    now = time.time()

    return {h: round(t - now, 1) for h, t in _HOST_DOWN.items() if t > now}





def _jsonp(text: str) -> Optional[Any]:

    t = (text or "").strip()

    m = re.match(r"^[\w$.]+\((.*)\)\s*;?\s*$", t, re.S)

    body = m.group(1) if m else t

    try:

        return json.loads(body)

    except Exception:

        return None





def _get(url: str, timeout: Optional[float] = None, retries: int = 2) -> Optional[Any]:

    """GET → 解析后的 JSON；失败 → None（绝不抛）。"""

    cfg = config()

    if not cfg["enabled"]:

        _STATE["why"]["*"] = "配置已禁用（data.eastmoney.enabled=false）"

        return None

    timeout = timeout or cfg["timeout"]

    _h = urllib.parse.urlsplit(url).hostname or ""

    _until = _HOST_DOWN.get(_h, 0)

    if _until > time.time():

        _STATE["why"][_h] = ("上游 WAF 断连（短路中，剩余 %ds；实测 push2/push2his 对本机 IP "

                             "TLS 阶段直接断连，datacenter-web 通道正常）" % int(_until - time.time()))

        return None

    for attempt in range(max(1, retries)):

        try:

            with _LOCK:

                gap = cfg["min_interval"] - (time.time() - _LAST[0])

                if gap > 0:

                    time.sleep(gap)

                _LAST[0] = time.time()

            p = urllib.parse.urlsplit(url)

            _fam = _FAMILY.get(p.hostname, 4)

            _cls = _V6HTTPSConnection if _fam == 6 else _V4HTTPSConnection

            conn = _cls(p.hostname, p.port or 443, timeout=timeout, context=_CTX)

            path = p.path + (("?" + p.query) if p.query else "")

            conn.request("GET", path, headers=HEADERS)

            resp = conn.getresponse()

            raw = resp.read()

            status = resp.status

            conn.close()

            if status != 200:

                _STATE["why"][p.hostname] = "HTTP %s" % status

                continue

            txt = raw.decode("utf-8", "replace")

            js = _jsonp(txt)

            if js is None:

                _STATE["why"][p.hostname] = "非 JSON/JSONP 响应（%dB）" % len(raw)

                continue

            _TRIED.pop(_host, None)
            return js

        except Exception as e:                          # noqa: BLE001

            _host = urllib.parse.urlsplit(url).hostname or ""

            _msg = "%s: %s" % (type(e).__name__, str(e)[:100])

            _STATE["why"][_host] = _msg

            if any(m in _msg for m in _DOWN_MARKERS):

                # ★先切协议族再谈"短路"：本机 IPv4 被挡而 IPv6 通，切过去往往立刻可用。

                # ★2026-12-06：先尝试换协议族（本机 IPv4 被挡、IPv6 通）。
                #   换族**不记短路**，让本轮重试立刻走新族；两族都断才记短路。
                # ★2026-12-06：先尝试换协议族（本机 IPv4 被挡、IPv6 通）。
                #   记录**已试过的族**：另一族没试过就切过去；两族都试过才记短路，
                #   否则 retries=2 时会 4→6→4 来回切，永远走不到记短路那一支。
                _prev = _FAMILY.get(_host, 4)
                _tried = _TRIED.setdefault(_host, set())
                _tried.add(_prev)
                _other = 6 if _prev == 4 else 4
                if _other not in _tried:
                    _FAMILY[_host] = _other
                    _HOST_DOWN.pop(_host, None)
                else:
                    _HOST_DOWN[_host] = time.time() + HOST_DOWN_TTL
            # ★限流/断连是**事实**：立刻让 6h 探活缓存失效，下一次 available() 重探

            try:

                PROBE_CACHE.unlink(missing_ok=True)

            except Exception:

                pass

            time.sleep(0.3 * (attempt + 1))

    return None





# ---------------------------------------------------------------- 代码



def _split(code: Any) -> tuple:

    """任意写法 → ('600519', 'SH')；无法识别 → ('', '')。



    支持：600519 / 600519.SH / sh600519 / SH.000001（bars.db 指数前缀式）。

    """

    s = str(code or "").strip().upper()

    s = s.replace("SH.", "SH").replace("SZ.", "SZ").replace("BJ.", "BJ")

    pref = ""

    if s[:2] in ("SH", "SZ", "BJ") and len(s) > 2:

        pref, s = s[:2], s[2:]

    if "." in s:

        c, _, mkt = s.partition(".")

    else:

        c, mkt = s, pref

    digits = "".join(ch for ch in c if ch.isdigit())

    if len(digits) != 6:

        return "", ""

    mkt = (mkt or pref).upper()

    if mkt not in ("SH", "SZ", "BJ"):

        mkt = ("SH" if digits.startswith(("6", "5", "9"))

               and not digits.startswith(("4", "8", "92"))

               else ("BJ" if digits.startswith(("4", "8", "92")) else "SZ"))

    return digits, mkt





def secid(code: Any) -> str:

    """'600519.SH' / '600519' / 'sh600519' → 东财 secid（1.=沪，0.=深/北）。"""

    c, mkt = _split(code)

    if not c:

        return ""

    return ("1." if mkt == "SH" else "0.") + c





def _code_from_secid(sid: str) -> str:

    mk, _, c = str(sid).partition(".")

    return c + ("." + ("SH" if mk == "1" else ("BJ" if c.startswith(("4", "8", "92")) else "SZ")))





def is_stock_code(code: Any) -> bool:

    """是否个股（排除指数：SH.000xxx / SZ.399xxx / 880xxx / 999999）。"""

    c, mkt = _split(code)

    if not c:

        return False

    if mkt == "SH" and c.startswith(("000", "880", "881", "999", "950")):

        return False

    if mkt == "SZ" and c.startswith("399"):

        return False

    return True





# ---------------------------------------------------------------- 批量快照（ulist）



ULIST_FIELDS = "f12,f14,f2,f3,f4,f5,f6,f15,f16,f17,f18,f20,f21,f13,f124"





def quotes(codes, batch: int = 0) -> Optional[pd.DataFrame]:

    """批量快照（ulist.np）→ DataFrame(index=code)。



    列：name, now, pct, chg, volume(**股**), amount(**元**), high, low, open, preclose,

        total_mv, float_mv（元）

    ★东财原始值：价 ×100（f2/f15/f16/f17/f18，指数/低价股个别 ×10/×1000，按 f59 缺失时统一 /100）；

      f5 成交量 = **手** → ×100 成股；f6 成交额 = 元；f20/f21 市值 = 元。

    """

    cfg = config()

    b = int(batch or cfg["batch"])

    cs = [c for c in (str(x) for x in codes) if c]

    if not cs:

        return None

    rows = []

    for i in range(0, len(cs), b):

        chunk = cs[i:i + b]

        ids = ",".join(secid(c) for c in chunk)

        url = ("https://push2.eastmoney.com/api/qt/ulist.np/get?cb=%s&secids=%s&ut=%s"

               "&fields=%s&_=%d" % (CB, ids, UT_LIST, ULIST_FIELDS, int(time.time() * 1000)))

        js = _get(url)

        if not js:

            continue

        diff = ((js.get("data") or {}).get("diff")) or []

        for d in diff:

            if not isinstance(d, dict) or not d.get("f12"):

                continue

            raw = str(d.get("f12"))

            mk = "SH" if raw.startswith(("6", "5", "9")) and not raw.startswith(("4", "8", "92")) else (

                "BJ" if raw.startswith(("4", "8", "92")) else "SZ")

            code = raw + "." + mk

            rows.append({

                "code": code, "name": d.get("f14"),

                "now": _num(d.get("f2"), 100.0), "pct": _num(d.get("f3"), 100.0),

                "chg": _num(d.get("f4"), 100.0),

                "volume": _num(d.get("f5"), 1.0) * 100.0,

                "amount": _num(d.get("f6"), 1.0),

                "high": _num(d.get("f15"), 100.0), "low": _num(d.get("f16"), 100.0),

                "open": _num(d.get("f17"), 100.0), "preclose": _num(d.get("f18"), 100.0),

                "total_mv": _num(d.get("f20"), 1.0), "float_mv": _num(d.get("f21"), 1.0),

            })

    if not rows:

        return None

    df = pd.DataFrame(rows).drop_duplicates("code").set_index("code")

    return df





def _num(v, div: float) -> Optional[float]:

    try:

        if v is None or v == "-":

            return None

        f = float(v)

        if f != f:

            return None

        return f / div if div != 1.0 else f

    except (TypeError, ValueError):

        return None





# ---------------------------------------------------------------- 历史 K 线



_KLT = {"1d": 101, "1w": 102, "1mon": 103, "1m": 1, "5m": 5, "15m": 15, "30m": 30, "60m": 60}





def kline(code, count: int = 300, adjust: str = "none", period: str = "1d",

          start: str = "", end: str = "") -> Optional[pd.DataFrame]:

    """历史 K 线 → DataFrame(date, open, close, high, low, volume, amount, pct, turn)。



    单位：价=元、volume=**手**（东财口径）、amount=元；`adjust` ∈ none/qfq/hfq（fqt=0/1/2）。

    ★历史深度看返回的 `dktotal`：600519 实测 6,054 根（≈2001 年起）。

    """

    cfg = config()

    fqt = {"none": 0, "qfq": 1, "hfq": 2}.get(str(adjust), 0)

    klt = _KLT.get(str(period), 101)

    url = ("https://push2his.eastmoney.com/api/qt/stock/kline/get?cb=%s&secid=%s&ut=%s"

           "&fields1=f1,f2,f3,f4,f5,f6&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61"

           "&klt=%d&fqt=%d&end=%s&lmt=%d&_=%d"

           % (CB, secid(code), UT_KLINE, klt, fqt, (end or "20500101").replace("-", ""),

              int(count), int(time.time() * 1000)))

    if start:

        url += "&beg=%s" % str(start).replace("-", "")

    js = _get(url, timeout=cfg["timeout"] + 15)

    if not js or not (js.get("data") or {}).get("klines"):

        return None

    rows = []

    for line in js["data"]["klines"]:

        p = str(line).split(",")

        if len(p) < 11:

            continue

        try:

            rows.append({"date": p[0], "open": float(p[1]), "close": float(p[2]),

                         "high": float(p[3]), "low": float(p[4]),

                         "volume": float(p[5]), "amount": float(p[6]),

                         "pct": float(p[8]), "turn": float(p[10])})

        except (TypeError, ValueError):

            continue

    if not rows:

        return None

    df = pd.DataFrame(rows)

    df.attrs["dktotal"] = (js.get("data") or {}).get("dktotal")

    return df





def fflow(code, days: int = 5) -> Optional[pd.DataFrame]:

    """资金流日线（主力/超大/大/中/小 净额，单位元）。"""

    url = ("https://push2his.eastmoney.com/api/qt/stock/fflow/daykline/get?cb=%s&secid=%s&ut=%s"

           "&fields1=f1,f2,f3,f7&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61,f62,f63,f64,f65"

           "&lmt=%d&_=%d" % (CB, secid(code), UT_KLINE, int(days), int(time.time() * 1000)))

    js = _get(url)

    kl = ((js or {}).get("data") or {}).get("klines") or []

    cols = ["date", "main_net", "small_net", "mid_net", "big_net", "super_net",

            "main_pct", "small_pct", "mid_pct", "big_pct", "super_pct"]

    rows = []

    for line in kl:

        p = str(line).split(",")

        if len(p) < 11:

            continue

        rows.append(dict(zip(cols, p[:11])))

    return pd.DataFrame(rows) if rows else None





# ---------------------------------------------------------------- 数据中心报表



def report(report_name: str, columns: str = "ALL", filter_: str = "",

           sort_columns: str = "", sort_types: str = "-1",

           page_size: int = 500, max_pages: int = 1) -> Optional[Dict[str, Any]]:

    """datacenter-web 通用报表 → {'rows': [...], 'pages': N, 'count': M}。



    常用 reportName：RPT_DAILYBILLBOARD_DETAILS（龙虎榜）/ RPTA_WEB_RZRQ_GGMX（两融明细）/

      RPT_F10_EH_FREEHOLDERS（十大流通股东）/ RPT_LIFT_STAGE（解禁）。

    filter_ 需 URL 编码（如 `(TRADE_DATE='2026-12-01')`）。

    """

    out: List[Dict[str, Any]] = []

    pages = 0

    count = None

    for pn in range(1, max(1, int(max_pages)) + 1):

        q = {"reportName": report_name, "columns": columns, "pageNumber": pn,

             "pageSize": int(page_size), "sortTypes": sort_types}

        if filter_:

            q["filter"] = filter_

        if sort_columns:

            q["sortColumns"] = sort_columns

        url = "https://datacenter-web.eastmoney.com/api/data/v1/get?" + urllib.parse.urlencode(q)

        js = _get(url, timeout=30)

        if not js:

            continue

        res = js.get("result") or {}

        pages = res.get("pages") or pages

        count = res.get("count") or count

        data = res.get("data") or []

        if isinstance(data, list):

            out.extend(data)

        if not pages or pn >= pages:

            break

    if not out:

        return None

    return {"rows": out, "pages": pages, "count": count}





# ---------------------------------------------------------------- 探活



def _cache() -> Dict[str, Any]:

    try:

        d = json.loads(PROBE_CACHE.read_text(encoding="utf-8"))

        if time.time() - float(d.get("ts", 0)) >= config()["probe_ttl"]:

            return {}

        return d

    except Exception:

        return {}





def probe(force: bool = False) -> Dict[str, Any]:

    """端点级探活：{'quote': {'ok','sec'}, 'kline': …, 'report': …, 'ipv4': bool}。"""

    cfg = config()

    if not cfg["enabled"]:

        return {"enabled": False, "why": "配置已禁用", "ipv4": cfg["force_ipv4"]}

    if not force:

        c = _cache()

        if c:

            _STATE["checked"].update(c.get("checked") or {})

            _STATE["why"].update(c.get("why") or {})

            return {"enabled": True, "ipv4": bool(c.get("ipv4")), "checked": c.get("checked"),

                    "why": c.get("why"), "from_cache": True}

    res = {"enabled": True, "ipv4": bool(cfg["force_ipv4"]), "checked": {}, "why": {}}

    # quote（最轻）

    t0 = time.perf_counter()

    q = quotes(["600519.SH"], batch=1)

    res["checked"]["quote"] = {"ok": bool(q is not None and not q.empty),

                               "sec": round(time.perf_counter() - t0, 3)}

    # kline（历史）

    t0 = time.perf_counter()

    k = kline("600519.SH", count=2)

    res["checked"]["kline"] = {"ok": bool(k is not None and not k.empty),

                               "sec": round(time.perf_counter() - t0, 3),

                               "dktotal": None if k is None else k.attrs.get("dktotal")}

    # report（报表）

    t0 = time.perf_counter()

    r = report("RPT_LIFT_STAGE", page_size=1, max_pages=1)

    res["checked"]["report"] = {"ok": bool(r and r.get("rows")),

                                "sec": round(time.perf_counter() - t0, 3)}

    res["why"] = {k: v for k, v in _STATE["why"].items() if v}

    try:

        PROBE_CACHE.parent.mkdir(parents=True, exist_ok=True)

        PROBE_CACHE.write_text(json.dumps({"ts": time.time(), **res}, ensure_ascii=False),

                               encoding="utf-8")

    except Exception:

        pass

    _STATE["checked"] = res["checked"]

    return res





def available(kind: str = "quote", force: bool = False) -> bool:

    """某个端点是否可用（kind ∈ quote/kline/report）。"""

    p = probe(force=force)

    return bool(((p.get("checked") or {}).get(kind) or {}).get("ok"))





def health() -> Dict[str, Any]:

    p = probe()

    return {"ok": any((v or {}).get("ok") for v in (p.get("checked") or {}).values()),

            "ipv4": p.get("ipv4"), "endpoints": p.get("checked"), "why": p.get("why")}





if __name__ == "__main__":      # python data/eastmoney_source.py --json

    import argparse

    ap = argparse.ArgumentParser(description="东方财富端点探活")

    ap.add_argument("--force", action="store_true")

    ap.add_argument("--json", action="store_true")

    a = ap.parse_args()

    if config()["force_ipv4"]:

        force_ipv4(True)

    p = probe(force=a.force)

    if a.json:

        print(json.dumps(p, ensure_ascii=False, indent=2))

    else:

        print("IPv4 强制:", p.get("ipv4"))

        for k, v in (p.get("checked") or {}).items():

            print("  %-8s %s  %ss %s" % (k, "OK" if v.get("ok") else "FAIL", v.get("sec"),

                                         v.get("dktotal") or ""))

        if p.get("why"):

            print("  why:", p["why"])

    raise SystemExit(0 if any((v or {}).get("ok") for v in (p.get("checked") or {}).values()) else 1)

