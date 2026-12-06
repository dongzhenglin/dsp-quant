# -*- coding: utf-8 -*-
"""data/tdx_source.py — 通达信行情源统一入口（★2026-09-15 新增，2026-10-03 增加 tdx-api 备选通道）

为什么单独一层
--------------
mootdx 是 a-stock-data §1.1 的**行情主源**（TCP 直连、不封 IP、无 key），
被多个模块当「第一优先源」使用。但「能连」≠「能取数」：

    本机实测（2026-09-15）：8 台通达信服务器 TCP 全部可连（0.01~0.5s），
    而 get_security_bars 对**日/1m/5m/15m 全部周期**都返回 0 根 → 协议层无数据。

于是每个用 mootdx 的模块都要做同一套事：**真拉一根 K 线验活** → 失败快速降级 →
且不能每次都花 ~20s 挨个试探死服务器。这套逻辑只应有一份，故抽到本模块。

★2026-10-03 备选通道（tdx-api HTTP）
------------------------------------
mootdx 死 ≠「通达信通道死」：同一批 7709 主站换个客户端就是好的（eltdx 2026-10-03 实测全通）。
本模块因此增加第二通道 `data/tdxapi_source.py`（对接本机的 oficcejo/tdx-api Go 服务）：
    · `mootdx_alive()` 在 **mootdx 全部服务器取数失败后**再探 tdx-api；两条都不行才判 False；
    · `kline()` / `daily()` 在 mootdx 拿不到时自动改走 tdx-api，**返回同一口径与同一列契约**
      （不复权收盘 / vol=手），调用方零改动即可受益。
    · 默认 **不启用**（`config/params.yaml` → `data.tdxapi.enabled: false`，或设环境变量 TDXAPI_BASE_URL
      自动打开）⇒ 没配 = 行为与 2026-10-03 之前完全一致（零风险）。
    · ⚠ 它是**同一上游的第二个客户端**，不是独立数据源：上游主站挂了它一样没数。

设计要点
--------
1. `mootdx_alive()`：真实取数验活（a-stock-data §1.1 `_validate()` 同款原则），
   结论**落盘缓存 6h** —— 日链每天跑 1~2 次，避免反复试死服务器；
   6h 后自动重试 → 通达信恢复后无需人工干预即重新启用。
2. `daily()` / `kline()`：取不到就返回 None，**绝不抛异常打断调用方**；
   调用方按「None → 换下一个源」降级，与 a-stock-data 的主源/备胎分层一致。
3. 只做数据获取，不做任何缓存落盘（各业务模块自己决定缓存策略）。

用法
----
    from data.tdx_source import mootdx_alive, state, daily, kline
    if mootdx_alive():
        s = daily("510300", n=400)          # {YYYY-MM-DD: close}
    print(state())                          # {'ok': False, 'channel': 'mootdx', 'why': '...'}
"""
import json
import time
from datetime import datetime
from pathlib import Path

import pandas as pd

BASE = Path(__file__).resolve().parent.parent
PROBE_CACHE = BASE / "data" / "cache" / "_tdx_probe.json"
PROBE_TTL = 6 * 3600            # 秒

# mootdx 支持的服务器（含默认 bestip；全部失败才判定不可用）
_SERVERS = [None, ("124.71.187.122", 7709), ("180.153.18.170", 7709), ("60.12.136.250", 7709)]

_STATE = {"checked": False, "ok": False, "why": "", "from_cache": False, "channel": ""}

# 通达信周期码（mootdx 口径）：9=日线 8=1分钟 0=5分钟
FREQ_DAY = 9
FREQ_1M = 8
FREQ_5M = 0

# ★2026-10-03：mootdx 周期码 → tdx-api 的 type 字符串（备选通道用）
_TDXAPI_TYPE = {FREQ_DAY: "day", FREQ_1M: "minute1", FREQ_5M: "minute5",
                1: "minute15", 2: "minute30", 3: "hour", 4: "day", 5: "week", 6: "month"}


def state() -> dict:
    """当前验活结论（不触发探测）。channel ∈ mootdx / tdxapi / ''（都不可用）"""
    return {"ok": _STATE["ok"], "why": _STATE["why"], "from_cache": _STATE.get("from_cache", False),
            "channel": _STATE.get("channel", "")}


def _tdxapi():
    """惰性取 tdx-api 备选通道模块（导入失败 → None，绝不影响主流程）。"""
    try:
        from data import tdxapi_source
        return tdxapi_source
    except Exception:
        return None


def _read_cache():
    """读探活缓存 → (ok, why, channel)。

    ★2026-10-03 修复（独立复核指出）：缓存必须**带上 channel 并校验 base_url** ——
      旧实现只回 ok/why，导致 ① 缓存命中时 `state()['channel']` 为空（与 ok=True 自相矛盾，
      也让 `kline()` 无法据此跳过死服务器）；② 指向别的端口/mock 的验活结论会在 6h 内串台
      （实测被一次 mock 服务的 ok=true 污染，`daily()` 空转 17.6s 才返回 None）。
    """
    try:
        d = json.loads(PROBE_CACHE.read_text(encoding="utf-8"))
        if time.time() - float(d.get("ts", 0)) >= PROBE_TTL:
            return None
        base = str(d.get("base") or "")
        mod = _tdxapi()
        if base and mod is not None and base != mod.config().get("base_url"):
            return None                       # 换了服务地址 → 旧结论作废
        return bool(d.get("ok")), str(d.get("why") or ""), str(d.get("channel") or "")
    except Exception:
        pass
    return None


def _write_cache(ok: bool, why: str):
    try:
        PROBE_CACHE.parent.mkdir(parents=True, exist_ok=True)
        mod = _tdxapi()
        base = str(mod.config().get("base_url") if mod is not None else "")
        PROBE_CACHE.write_text(json.dumps(
            {"ts": time.time(), "ok": ok, "why": why, "channel": _STATE.get("channel", ""),
             "base": base, "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")},
            ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _client(server=None):
    from mootdx.quotes import Quotes
    kw = {"market": "std", "timeout": 8}
    if server:
        kw["server"] = server
    return Quotes.factory(**kw)


def mootdx_alive(force: bool = False) -> bool:
    """通达信通道是否**真能取数**（进程内缓存 + 落盘 6h 缓存）。

    ★不能只看 TCP 握手：本机 8 台服务器握手全通但取数全空。
      必须实际拉一根日 K 才算活。
    ★2026-10-03：mootdx 全失败后**再探 tdx-api HTTP 通道**（同一批主站的另一个客户端）；
      任一通道能取数即 ok=True，`state()['channel']` 写明走的是哪条。
      默认未启用 tdx-api（params.yaml data.tdxapi.enabled=false）→ 行为与旧版完全一致。
    """
    if _STATE["checked"] and not force:
        return _STATE["ok"]
    _STATE["checked"] = True
    if not force:
        c = _read_cache()
        if c is not None:
            _STATE["ok"], _STATE["why"], _STATE["channel"] = c[0], c[1], c[2]
            _STATE["why"] = (c[1] + "（6h 内缓存结论）") if c[1] else ""
            _STATE["from_cache"] = True
            return c[0]
    try:
        for srv in _SERVERS:
            try:
                c = _client(srv)
                df = c.bars(symbol="600519", frequency=FREQ_DAY, offset=5)
                if df is not None and len(df) > 0:
                    _STATE["ok"] = True
                    _STATE["channel"] = "mootdx"
                    _STATE["why"] = "mootdx server=%s" % (srv,)
                    _write_cache(True, _STATE["why"])
                    return True
            except Exception:
                continue
        _STATE["why"] = "mootdx 全部服务器日K返回 0 根（TCP 可连但协议无数据）"
    except Exception as e:
        _STATE["why"] = "mootdx 不可用: %s" % str(e)[:70]
    # ---- 备选通道：tdx-api（同上游 7709 的 Go 客户端，本机 HTTP 服务）----
    mod = _tdxapi()
    if mod is not None:
        try:
            if mod.available(force=force):
                df = mod.kline("600519", "day", limit=5)
                if df is not None and len(df) > 0:
                    _STATE["ok"] = True
                    _STATE["channel"] = "tdxapi"
                    _STATE["why"] = "tdx-api HTTP 通道（%s；mootdx 已失效）" % mod.config()["base_url"]
                    _write_cache(True, _STATE["why"])
                    return True
                _STATE["why"] += "；tdx-api 已就绪但取数 0 行"
            else:
                _STATE["why"] += "；tdx-api 不可用（%s）" % mod.state().get("why", "")
        except Exception as e:                                   # noqa: BLE001
            _STATE["why"] += "；tdx-api 探测异常: %s" % str(e)[:60]
    _STATE["channel"] = ""
    _write_cache(False, _STATE["why"])
    return False


def market_of(code) -> int:
    """6 位代码 → 通达信 market（1=沪，0=深/北）。

    ★Q1：原判据把 920xxx 判成沪（错）；收敛到 data/code_norm。"""
    from data.code_norm import to_tdx_market   # ★单一事实来源（Q1）
    return int(to_tdx_market(code))


def _tdxapi_index_code(code) -> str:
    """指数代码 → tdx-api 需要的 sh/sz/bj 前缀形式（无前缀时按号段推断）。"""
    c = str(code).split(".")[0].strip().lower()
    if c.startswith(("sh", "sz", "bj")):
        return c
    c = c.zfill(6)
    if c.startswith("399") or c.startswith("159"):
        return "sz" + c
    if c.startswith(("899", "83", "87", "43")):
        return "bj" + c
    return "sh" + c                       # 000xxx/950xxx 等上证系列


def _tdxapi_kline(code, freq: int, offset: int, kind: str):
    """备选通道取 K 线（tdx-api HTTP）→ DataFrame(datetime, open, high, low, close, vol, amount) / None

    ★口径与 mootdx 路径一致：**不复权**原始价、vol 单位＝**手**。
      · 不复权这点很关键：tdx-api 的「同花顺前复权」是差价复权，实测 600519 在 2019-05-07 偏 −17.0%，
        故本通道只走原始价端点，绝不换成复权价 —— 否则「换源不改口径」就破了。
      · vol＝手是**真服务实测**结论（分钟 5m vol=979 与 eltdx `volume_lots`=979 完全一致；
        日线 38330 手 vs bars.db 3,833,100 股）；消费方 `minute_backfill_astock.fetch_mootdx`
        正是按"手 ×100 → 股"处理的 ⇒ 与本函数契约一致。
    ★`kind="index"` 走**指数专用端点** `/api/index/all`（协议里指数比个股多 4 字节，混用会静默错价）；
      指数端点取不到就返回 None —— **不做"退回个股端点"的伪兜底**（独立复核指出：
        裸 6 位会被上游 `AddPrefix` 前缀成 sz000300 之类，必然拿不到，还掩盖了"指数走不通"这件事）。
    """
    mod = _tdxapi()
    if mod is None:
        return None
    try:
        if not mod.available():
            return None
        typ = _TDXAPI_TYPE.get(int(freq))
        if not typ:
            return None
        if kind == "index":
            return mod.kline(_tdxapi_index_code(code), typ, limit=offset, index=True)
        return mod.kline(str(code).split(".")[0].zfill(6), typ, limit=offset)
    except Exception:
        return None


def kline(code, freq: int = FREQ_DAY, offset: int = 400, kind: str = "stock"):
    """通达信 K 线 → DataFrame(datetime, open, high, low, close, vol)；不可用/无数据 → None

    kind="stock"（含 ETF）走 bars()；kind="index" 先试 index_bars()，再退回 bars()。
    ★2026-10-03：mootdx 不可用（或本次取数失败）时自动改走 **tdx-api HTTP 备选通道**，
      返回同列契约（datetime, open, high, low, close, vol[, amount]）；两条都不行才返回 None。
      ★通道已判定为 tdx-api 时**直接走 HTTP**，不再逐台空试 4 台死掉的 mootdx 服务器
        （独立复核实测：那一步会让每次调用白等 ~17.6s）。
    绝不抛异常——调用方按 None 降级。
    """
    if not mootdx_alive():
        return _tdxapi_kline(code, freq, offset, kind)
    if _STATE.get("channel") == "tdxapi":
        return _tdxapi_kline(code, freq, offset, kind)
    num = str(code).split(".")[0].zfill(6)
    mkt = market_of(code)
    for srv in _SERVERS:
        try:
            c = _client(srv)
            df = None
            if kind == "index":
                try:
                    df = c.index_bars(symbol=num, frequency=freq, offset=offset)
                except Exception:
                    df = None
            if df is None or len(df) == 0:
                df = c.bars(symbol=num, frequency=freq, offset=offset)
            if df is None or len(df) == 0:
                continue
            return df.reset_index()
        except Exception:
            continue
    # mootdx 验活时能取数、这次却取不到（单票停牌/新代码等）→ 仍试一次备选通道再判 None
    return _tdxapi_kline(code, freq, offset, kind)


def daily(code, n: int = 400, kind: str = "stock"):
    """日线收盘序列 {YYYY-MM-DD: close}；通达信不可用/无数据 → None

    为「换源不改口径」而设：各业务模块原本用新浪/腾讯日线收盘，
      本函数返回同一口径（不复权收盘）以便直接互换。
    """
    df = kline(code, freq=FREQ_DAY, offset=n, kind=kind)
    if df is None or len(df) == 0:
        return None
    try:
        tcol = "datetime" if "datetime" in df.columns else df.columns[0]
        d = pd.to_datetime(df[tcol])
        out = {}
        for t, c in zip(d, df["close"]):
            try:
                out[str(t)[:10]] = float(c)
            except Exception:
                continue
        return out or None
    except Exception:
        return None
