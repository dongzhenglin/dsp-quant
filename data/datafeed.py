# -*- coding: utf-8 -*-
r"""data/datafeed.py — 四端数据下载源统一层（通达信本地 / 通达信TQ / 东财 / 同花顺）

■ 解决什么
  盘后数据与实时数据有四个来源，各有强弱：
    tdx_local  vipdoc .day 盘后文件（离线、毫秒级、仅日线）
    tdx_tq     通达信 TQ SDK（实时快照/分钟线，需客户端在线）
    em_rest    东方财富（全市场快照，网络、偶发限流）
    ths_rest   同花顺金融数据服务 fuyao.aicubes.cn（REST，需 API Key）
  本模块统一探测健康与延迟，按「能力」自动选最快的健康源，失败自动降级，统计落盘。

■ 能力
  bars     历史日线       tdx_local > ths_rest > tdx_tq
  quote    实时快照       tdx_tq > ths_rest > em_rest
  snapshot 全市场快照     em_rest > ths_rest

■ 用法
  python -X utf8 -m data.datafeed --probe --json
  python -X utf8 -m data.datafeed --bars 600519 --days 30 --json
  python -X utf8 -m data.datafeed --quote 600519,000001 --json
  python -X utf8 -m data.datafeed --stats --json
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import sys
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

STATS = BASE / "logs" / "cache" / "datafeed_stats.json"
THS_BASE = "https://fuyao.aicubes.cn"

CAPS = {
    # ★R791：ext_data（腾讯/新浪公开接口）作为最低优先级备用源
    "bars": ["tdx_local", "ths_rest", "tdx_tq", "tx_bars", "zz"],
    "quote": ["tdx_tq", "ths_rest", "em_rest", "tx_quote", "sina_quote", "zz"],
    "snapshot": ["em_rest", "ths_rest", "zz"],
    "master": ["dzh_local", "em_rest"],
    "universe": ["ths_yh", "tdx_local"],
    # ★2026-12-06（zzshare 移植）：新增三个能力。此前这三类数据在本层**没有候选**，
    #   各脚本各自手写降级（fetch_limit_pool_tdx / sector_research / traffic_light），
    #   现在由自在量化统一供货，且与既有源同表计时、同表择优。
    "calendar": ["zz"],
    "minute": ["tdx_tq", "zz"],
    "sentiment": ["zz"],
    # ★2026-12-06：trend(分时) 首选腾讯（零鉴权），zzshare 退为备用
    #   —— zzshare 的 trend_minute 匿名调用会报 Not authenticated。
    "trend": ["tx_trend", "zz"],
}


# ── 凭据 ────────────────────────────────────────────────────────────────
def _ths_key() -> str:
    k = os.environ.get("HITHINK_FINANCE_API_KEY", "")
    if k:
        return k
    try:
        env = Path(os.environ["APPDATA"]) / "hithink-finance" / "credentials.env"
        for line in env.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.strip().startswith("HITHINK_FINANCE_API_KEY="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    except Exception:
        pass
    return ""


def _ths_get(path: str, params: Dict[str, Any]) -> Dict[str, Any]:
    key = _ths_key()
    if not key:
        raise RuntimeError("缺少 HITHINK_FINANCE_API_KEY")
    url = THS_BASE + path + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"X-api-key": key})
    with urllib.request.urlopen(req, timeout=20) as r:
        body = json.loads(r.read().decode("utf-8", "replace"))
    if body.get("code") != 0:
        raise RuntimeError(f"THS code={body.get('code')} {str(body.get('message'))[:80]}")
    return body.get("data") or {}


def _thscode(code: str) -> str:
    """6 位代码 → 带市场后缀的 thscode（`920045.BJ` / `600519.SH` / `000001.SZ`）。

    ★R797：北交所新代码段 **920xxx** 过去被 `9→SH` 吞掉，变成 `920045.SH`
      ⇒ THS 返回 `code=1002 / 0 行`，被误记成「北交所无源」。实测 `920045.BJ` 有 20 根日线。
      这里改为委托 `data/code_norm.to_suffix`（本仓**唯一**代码→市场判据，配置驱动），
      避免再出现「第 13 处各自实现的前缀工厂」；取不到时退回本地兜底。
    """
    c = str(code)[-6:]
    try:
        from data import code_norm as CN
        s = CN.to_suffix(c)
        if s and "." in s:
            return s.upper()
    except Exception:                                     # noqa: BLE001 —— 兜底，不让映射层拖垮取数
        pass
    if c.startswith(("92", "4", "8")):
        return c + ".BJ"
    if c.startswith(("6", "5", "9")):
        return c + ".SH"
    return c + ".SZ"


# ── 适配器 ──────────────────────────────────────────────────────────────
# ★R797：TQ（tqcenter）是**单例客户端 + initialize/close 成对**的 SDK，不能并发调用。
#   探针从串行改并行后，bars/quote/min 三个 TQ 探针会同时 initialize ⇒ 互相踢连接。
#   这把锁只包 TQ 适配器（其它源仍并行），把「同源并发」收敛成串行。
_TQ_LOCK = threading.Lock()


def a_tdx_local_bars(code: str, days: int = 60) -> Dict[str, Any]:
    from data import sf_backtest as SF
    v = SF.load_day(str(code)[-6:])
    if not v:
        raise RuntimeError("本地无 .day")
    n = min(len(v["close"]), days)
    return {"source": "tdx_local", "code": str(code)[-6:],
            "dates": [int(x) for x in v["dates"][-n:]],
            "close": [float(x) for x in v["close"][-n:]],
            "bars": n}


def a_ths_bars(code: str, days: int = 60) -> Dict[str, Any]:
    """THS 历史 K 线：interval=1d，start/end 为毫秒时间戳。"""
    end_ms = int(time.time() * 1000)
    start_ms = end_ms - max(10, days * 2) * 86400 * 1000
    d = _ths_get("/api/a-share/prices/historical",
                 {"thscode": _thscode(code), "interval": "1d", "start": start_ms,
                  "end": end_ms, "adjust": "forward"})
    items = d.get("item") or []
    return {"source": "ths_rest", "code": str(code)[-6:], "rows": len(items),
            "first": items[0] if items else None, "last": items[-1] if items else None,
            "items": items}


def a_tdx_tq_bars(code: str, days: int = 60) -> Dict[str, Any]:
    sys.path.insert(0, r"C:\new_tdx64\PYPlugins\sys")
    import tqcenter as T
    with _TQ_LOCK:
        t = T.tq
        t.initialize(r"C:\new_tdx64\PYPlugins\sys\tqcenter.py")
        try:
            data = t.get_market_data(field_list=["Close"], stock_list=[_thscode(code)], period="1d", count=days)
            df = data.get("Close")
            col = df[_thscode(code)]
            vals = [float(x) for x in col.dropna().values][-days:]
            return {"source": "tdx_tq", "code": str(code)[-6:], "bars": len(vals), "last": vals[-1] if vals else None}
        finally:
            try:
                t.close()
            except Exception:
                pass


def a_em_snapshot(limit: int = 0) -> Dict[str, Any]:
    from data import em_bridge as EM
    snap = EM.snapshot(page=1, page_size=min(200, limit or 200))
    rows = snap.get("rows") or []
    return {"source": "em_rest", "rows": len(rows), "total": snap.get("total"), "sample": rows[0] if rows else None}


def a_ths_snapshot(limit: int = 200) -> Dict[str, Any]:
    """THS 全市场快照分页（limit/offset）。"""
    d = _ths_get("/api/a-share/prices/snapshot", {"limit": min(limit, 200), "offset": 0})
    items = d.get("item") or []
    return {"source": "ths_rest", "rows": len(items), "total": d.get("total"),
            "sample": items[0] if items else None}


def a_ths_quote(codes: List[str]) -> Dict[str, Any]:
    d = _ths_get("/api/a-share/prices/snapshot", {"thscodes": ",".join(_thscode(c) for c in codes)})
    items = d.get("item") or []
    return {"source": "ths_rest", "rows": len(items),
            "quotes": [{"code": it.get("ticker"), "price": it.get("last_price"),
                        "chg": it.get("price_change_ratio_pct")} for it in items]}


def a_tdx_tq_quote(codes: List[str]) -> Dict[str, Any]:
    sys.path.insert(0, r"C:\new_tdx64\PYPlugins\sys")
    import tqcenter as T
    with _TQ_LOCK:
        t = T.tq
        t.initialize(r"C:\new_tdx64\PYPlugins\sys\tqcenter.py")
        try:
            outs = []
            for c in codes[:20]:
                try:
                    s = t.get_market_snapshot(stock_code=_thscode(c))
                    if s:
                        outs.append(s)
                except Exception:
                    continue
            return {"source": "tdx_tq", "rows": len(outs), "sample": outs[0] if outs else None}
        finally:
            try:
                t.close()
            except Exception:
                pass


def a_em_quote(codes: List[str]) -> Dict[str, Any]:
    from data import em_bridge as EM
    snap = EM.snapshot(page=1, page_size=500)
    rows = [r for r in (snap.get("rows") or []) if str(r.get("code")) in {str(c)[-6:] for c in codes}]
    return {"source": "em_rest", "rows": len(rows),
            "quotes": [{"code": r.get("code"), "price": r.get("price"), "chg": r.get("changePct")} for r in rows]}


def a_dzh_master(limit: int = 500) -> Dict[str, Any]:
    from data import dzh_bridge as D
    m = D.master(limit)
    if not m.get("ok"):
        raise RuntimeError("大智慧主表为空")
    return {"source": "dzh_local", "rows": m["rows"], "items": m["items"]}


def a_em_master(limit: int = 500) -> Dict[str, Any]:
    """东财主表（代码/名称）**探针**：只取第 1 页（≤200 行），不拉全市场。

    ★R797：旧实现走 `strategies.snapshot()`（12 页全市场，实测 **19.2s**）——探针只需证明
      「这个源现在能取到数据」，不需要 5,582 行；全市场快照仍由 `strategies.snapshot()` 负责
      （选股链路照旧），本适配器只服务 `master` 能力的健康探测。
    """
    from data import em_bridge as EM
    snap = EM.snapshot(page=1, page_size=min(200, max(1, int(limit or 200))))
    rows = snap.get("rows") or []
    items = [{"code": str(r.get("code"))[-6:], "name": r.get("name")} for r in rows]
    return {"source": "em_rest", "rows": len(items), "total": snap.get("total"), "items": items}


def a_ths_yh_blocks(limit: int = 0) -> Dict[str, Any]:
    from data import ths_bridge as T
    bs = T.tree_blocks(limit=limit, only_stocks=True)
    return {"source": "ths_yh", "rows": len(bs),
            "items": [{"name": b["name"], "count": b["count"]} for b in bs]}


def a_tx_quote(codes: List[str]) -> Dict[str, Any]:
    from data import ext_data as X
    r = X.quote_tx([str(c) for c in codes])
    return {"source": "tx_quote", "rows": r["rows"],
            "quotes": [{"code": q["code"], "price": q["price"], "chg": q["pct"]} for q in r["quotes"]]}


def a_sina_quote(codes: List[str]) -> Dict[str, Any]:
    from data import ext_data as X
    r = X.quote_sina([str(c) for c in codes])
    out = []
    for q in r["quotes"]:
        pct = None
        try:
            if q["prevClose"] > 0:
                pct = (q["price"] / q["prevClose"] - 1) * 100
        except Exception:
            pct = None
        out.append({"code": q["code"], "price": q["price"], "chg": round(pct, 2) if pct is not None else None})
    return {"source": "sina_quote", "rows": len(out), "quotes": out}


def a_tx_bars(code: str, days: int = 60) -> Dict[str, Any]:
    from data import ext_data as X
    r = X.bars_tx(str(code), days)
    return {"source": "tx_bars", "code": r["code"], "rows": r["rows"],
            "dates": r["dates"], "close": r["close"], "bars": r["rows"]}


# ── 自在量化 zzshare（data/zzshare_source.py 移植层）─────────────────────
# ★2026-12-06 新增。四个适配器与既有源**同契约**（都带 source 键、都返回 dict），
#   因此无需改 `_record`/`probe`/`fetch` 的任何装配逻辑，只要在 CAPS 与分发表里登记。
#   注意：zzshare 的部分接口（rt_k / finance_* / topic_* / ai_report_*）需 token，
#   匿名调用会抛 ZzAuthError —— 这里不吞异常，交给 `_record` 记 fail 并降级，
#   这样「需凭据」会在统计里如实体现为失败，而不是伪装成慢源。
def a_zz_bars(code: str, days: int = 60) -> Dict[str, Any]:
    from data import zzshare_source as ZZ
    end = datetime.now().strftime("%Y%m%d")
    start = (datetime.now() - timedelta(days=max(10, int(days) * 2))).strftime("%Y%m%d")
    df = ZZ.api().daily(ts_code=str(code)[-6:], start_date=start, end_date=end)
    if df is None or df.empty:
        raise RuntimeError("zzshare 日线为空")
    d = df.sort_values("trade_date")
    return {"source": "zz", "code": str(code)[-6:], "rows": int(len(d)),
            "dates": [int(x) for x in d["trade_date"].tolist()],
            "close": [float(x) for x in d["close"].tolist()],
            "bars": int(len(d))}


def a_zz_quote(codes: List[str]) -> Dict[str, Any]:
    from data import zzshare_source as ZZ
    ts = ",".join(ZZ.to_ts_code(str(c)) for c in codes)
    df = ZZ.api().rt_k(ts_code=ts)
    if df is None or df.empty:
        raise RuntimeError("zzshare 实时快照为空（该接口通常需要 token）")
    out = []
    for r in df.to_dict("records"):
        pre = r.get("pre_close")
        px = r.get("close")
        chg = None
        try:
            if pre:
                chg = round((float(px) / float(pre) - 1) * 100, 2)
        except (TypeError, ValueError):
            chg = None
        out.append({"code": ZZ.bare_code(r.get("ts_code") or ""), "price": px, "chg": chg})
    return {"source": "zz", "rows": len(out), "quotes": out}


def a_zz_snapshot(limit: int = 200) -> Dict[str, Any]:
    from data import zzshare_source as ZZ
    df = ZZ.api().daily(trade_date=_zz_last_date(), limit=int(limit or 200))
    if df is None or df.empty:
        raise RuntimeError("zzshare 全市场日线快照为空")
    return {"source": "zz", "rows": int(len(df)), "total": None,
            "sample": df.to_dict("records")[0]}


def a_zz_minute(code: str, freq: str = "5min", day: str = "") -> Dict[str, Any]:
    from data import zzshare_source as ZZ
    df = ZZ.api().stk_mins(ts_code=str(code)[-6:], trade_time=day or _zz_last_date(),
                           freq=freq)
    if df is None or df.empty:
        raise RuntimeError("zzshare 分钟线为空")
    return {"source": "zz", "code": str(code)[-6:], "rows": int(len(df)),
            "freq": freq, "items": df.to_dict("records")[:5]}


def a_zz_calendar(days: int = 30) -> Dict[str, Any]:
    from data import zzshare_source as ZZ
    d = ZZ.api().call("trade_days", days=int(days or 30))
    days_list = d if isinstance(d, list) else (
        d.get("list") if isinstance(d, dict) else None) or []
    if not days_list:
        raise RuntimeError("zzshare 交易日历为空")
    return {"source": "zz", "rows": len(days_list), "days": days_list}


def a_zz_sentiment(date1: str = "", date2: str = "") -> Dict[str, Any]:
    from data import zzshare_source as ZZ
    end = date2 or _zz_last_date()
    start = date1 or (datetime.strptime(end, "%Y-%m-%d") - timedelta(days=30)).strftime("%Y-%m-%d")
    df = ZZ.api().frame("market_sentiment", date1=start, date2=end)
    if df is None or df.empty:
        raise RuntimeError("zzshare 市场情绪为空")
    return {"source": "zz", "rows": int(len(df)), "date1": start, "date2": end,
            "sample": df.to_dict("records")[-1]}


def a_tx_trend(code: str, period: int = 5) -> Dict[str, Any]:
    """腾讯分时/分钟线（**零鉴权**）—— 用途是把 `trend` 能力从"必须 token"里救出来。

    ★2026-12-06：zzshare 的 `trend_minute` / `trend_minute_date` 匿名调用返回
      `ZzAuthError: Not authenticated`（68 接口验收里 2 条 NEEDS_TOKEN 就是它）。
      腾讯 `ifzq mkline` 免费且已在本仓长期使用（`data/fetch_minute_sina.py`），
      因此把 `trend` 能力的**首选源**给腾讯，zzshare 退为备用 —— 匿名也能出数据。
      ⚠️ volume 单位：腾讯返回的是**手**，`fetch_one_tencent` 已 ×100 转成股。
    """
    from data import fetch_minute_sina as FM
    _, df, err = FM.fetch_one_tencent(_thscode(code), int(period), 0.0)
    if df is None or getattr(df, "empty", True):
        raise RuntimeError(f"腾讯分时为空（{err or 'empty'}）")
    return {"source": "tx_trend", "code": str(code)[-6:], "rows": int(len(df)),
            "freq": f"{int(period)}m", "items": df.tail(3).to_dict("records")}


_ZZ_LAST_DATE: Dict[str, Any] = {"at": 0.0, "value": ""}

def _zz_last_date() -> str:
    """zzshare 的「最近交易日」：缓存 10 分钟，取不到就退化为今天工作日。"""
    now = time.time()
    if now - float(_ZZ_LAST_DATE["at"] or 0) < 600 and _ZZ_LAST_DATE["value"]:
        return str(_ZZ_LAST_DATE["value"])
    val = ""
    try:
        from data import zzshare_source as ZZ
        r = ZZ.api().call("trade_days", days=3)
        lst = r if isinstance(r, list) else (r.get("list") if isinstance(r, dict) else None) or []
        if lst:
            val = str(lst[-1])
    except Exception:                                     # noqa: BLE001
        val = ""
    if not val:
        d = datetime.now()
        while d.weekday() >= 5:
            d -= timedelta(days=1)
        val = d.strftime("%Y-%m-%d")
    _ZZ_LAST_DATE.update({"at": now, "value": val})
    return val



# ── 调度 ────────────────────────────────────────────────────────────────
_STATS_MEM: Dict[str, Any] = {"ts": 0.0, "mtime": None, "data": {}}


def _load_stats() -> Dict[str, Any]:
    """读统计。★R797：2s 记忆 + mtime 失效。

    病史：串行探针每个源都要 `_load_stats()`/`_save_stats()` 各一次 ⇒ 20 个源 40 次读写同一份
    JSON；并行化后更会互相覆盖。现在读走记忆、写只在收尾合并一次。
    """
    now = time.time()
    try:
        mtime = STATS.stat().st_mtime if STATS.exists() else None
    except Exception:
        mtime = None
    mem = _STATS_MEM
    if (now - float(mem.get("ts") or 0.0) < 2.0) and mem.get("mtime") == mtime:
        return mem.get("data") or {}
    try:
        data = json.loads(STATS.read_text(encoding="utf-8"))
    except Exception:
        data = {}
    _STATS_MEM.update({"ts": now, "mtime": mtime, "data": data})
    return data


def _save_stats(d: Dict[str, Any]) -> None:
    STATS.parent.mkdir(parents=True, exist_ok=True)
    STATS.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    try:
        _STATS_MEM.update({"ts": time.time(), "mtime": STATS.stat().st_mtime, "data": d})
    except Exception:
        _STATS_MEM.update({"ts": time.time(), "mtime": None, "data": d})


def _apply_record(d: Dict[str, Any], cap: str, src: str, ok: bool, ms: float, err: str = "") -> None:
    """把一次结果并进统计 dict（纯内存，不落盘；落盘由调用方决定）。"""
    e = d.setdefault(cap, {}).setdefault(src, {"ok": 0, "fail": 0, "lat": None, "lastError": ""})
    if ok:
        e["ok"] = int(e.get("ok") or 0) + 1
        e["lat"] = round(ms) if e["lat"] is None else round(e["lat"] * 0.6 + ms * 0.4)
    else:
        e["fail"] = int(e.get("fail") or 0) + 1
        e["lastError"] = err[:120]
    e["lastAt"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _record(cap: str, src: str, ok: bool, ms: float, err: str = "") -> None:
    d = _load_stats()
    _apply_record(d, cap, src, ok, ms, err)
    _save_stats(d)


def _record_many(rows: Sequence[Tuple[str, str, bool, float, str]]) -> None:
    """批量落统计（★R797：并行探针只写一次盘，避免读-改-写互相覆盖）。"""
    d = _load_stats()
    for cap, src, ok, ms, err in rows:
        _apply_record(d, cap, src, ok, ms, err)
    _save_stats(d)



def _no_trend_zz():
    """zzshare 在 trend 能力上的代理：匿名下必然失败（需 token）。

    为什么不直接调 a_zz_*：trend 的 zz 接口需要 token，匿名调用会报
    Not authenticated。保留这个分支是为了让“配了 token 的机器”仍能用它，
    同时本机（匿名）不会把它当成可用源。
    """
    from data import zzshare_source as ZZ
    if ZZ.token() == "anonymous":
        raise RuntimeError("匿名档不剔行 trend_minute（需 ZZSHARE_TOKEN）")
    df = ZZ.api().call("trend_minute", code="600519", as_df=True)
    return {"source": "zz", "rows": int(len(df))}


def _no_minute_adapter(src: str):
    raise RuntimeError(f"{src} 在本层没有分钟线适配器")


# datafeed 的能力名 → 效率基准（data/datasource_bench.py）的能力名
_BENCH_CAP = {"bars": "daily_bar", "quote": "quote", "snapshot": "market_scan",
              "calendar": "calendar", "minute": "minute_bar", "sentiment": "sentiment"}


def _apply_bench_order(cap: str, srcs: List[str]) -> List[str]:
    """按「效率基准」实测耗时给候选源排序（自动切换到更快的接口）。

    ★设计取舍：基准只是**排序依据**，不改变候选集合 —— 谁进候选仍由 CAPS 决定。
    理由：基准是抽样的，一次测量可能因抖动把某个源判死；候选集合若跟着基准变，
    某个源被误判就会整类数据断供。排序错了顶多慢一点，集合错了会没数据。

    ★基准过期（>12 小时）时返回原顺序：宁可沿用既有 EWMA 延迟，也不用隔夜数据指挥今天的出口。
    ★`only=` 过滤在调用方已完成，这里只做稳定重排（基准里没有的源保持其在原列表中相对位置）。
    """
    bench_cap = _BENCH_CAP.get(cap, cap)
    try:
        from data.datasource_bench import order_for
        order = order_for(bench_cap, max_age_min=720)
    except Exception:                                     # noqa: BLE001
        order = []
    if not order:
        return sorted(srcs, key=lambda s: (_load_stats().get(cap, {}).get(s, {}).get("lat") or 9999))
    # zzshare 在基准里叫 zzshare，在本层叫 zz
    alias = {"zzshare": "zz"}
    ranked = [alias.get(x, x) for x in order]
    pos = {s: i for i, s in enumerate(ranked)}
    return sorted(srcs, key=lambda s: (pos.get(s, len(ranked)),
                                       _load_stats().get(cap, {}).get(s, {}).get("lat") or 9999))


# ── 探针（★R797：有上限 / 可并行 / 可缓存）───────────────────────────────
# 病史（2026-12-06 实测）：20 条探针**串行无超时**，其中 zzshare 日历单条阻塞 363s、
#   em master 19.2s ⇒ 周末一次「非交易日跳过」的流水线要跑 78.6s，最坏 10m03s。
#   现在：并发执行 + 全局预算 + 单源结果独立落账 + 结果缓存，任何一条挂死都只损失它自己。
PROBE_CACHE = BASE / "logs" / "cache" / "datafeed_probe.json"


def _data_cfg() -> Dict[str, Any]:
    """config/params.yaml → data.datafeed（缺省 {}；永不抛）。"""
    try:
        import yaml
        cfg = yaml.safe_load((BASE / "config" / "params.yaml").read_text(encoding="utf-8")) or {}
        return (cfg.get("data") or {}).get("datafeed") or {}
    except Exception:
        return {}


def probe_tests() -> List[Tuple[str, str, Any]]:
    """全部探针列表（cap, source, callable）。独立成函数 ⇒ 守卫可直接取子集/打桩。"""
    return [
        ("bars", "tdx_local", lambda: a_tdx_local_bars("600519", 30)),
        ("bars", "tdx_tq", lambda: a_tdx_tq_bars("600519", 30)),
        ("bars", "ths_rest", lambda: a_ths_bars("600519", 30)),
        ("quote", "tdx_tq", lambda: a_tdx_tq_quote(["600519", "000001"])),
        ("quote", "ths_rest", lambda: a_ths_quote(["600519", "000001"])),
        ("quote", "em_rest", lambda: a_em_quote(["600519", "000001"])),
        ("snapshot", "em_rest", lambda: a_em_snapshot(200)),
        ("snapshot", "ths_rest", lambda: a_ths_snapshot(200)),
        ("master", "dzh_local", lambda: a_dzh_master(200)),
        ("master", "em_rest", lambda: a_em_master(200)),
        ("universe", "ths_yh", lambda: a_ths_yh_blocks(0)),
        ("quote", "tx_quote", lambda: a_tx_quote(["600519", "000001"])),
        ("quote", "sina_quote", lambda: a_sina_quote(["600519", "000001"])),
        ("bars", "tx_bars", lambda: a_tx_bars("600519", 20)),
        # ★2026-12-06（zzshare 移植）：6 条 zz 探针，否则 datafeed_stats.json 里永远没有
        #   zz 的 lat，resolve() 会把它当 9999 排最后。
        ("bars", "zz", lambda: a_zz_bars("600519", 30)),
        ("quote", "zz", lambda: a_zz_quote(["600519", "000001"])),
        ("snapshot", "zz", lambda: a_zz_snapshot(200)),
        ("calendar", "zz", lambda: a_zz_calendar(10)),
        ("minute", "zz", lambda: a_zz_minute("600519", "5min")),
        ("sentiment", "zz", lambda: a_zz_sentiment("", "")),
        ("trend", "tx_trend", lambda: a_tx_trend("600519", 5)),
    ]


def _run_timed(tests: Sequence[Tuple[str, str, Any]], workers: int,
               budget: float) -> Dict[int, Tuple[bool, Any, float, str]]:
    """并发执行探针，**到预算即返回**（未完成的不等）。

    为什么用 daemon 线程而不是 ThreadPoolExecutor：`concurrent.futures` 的线程会在解释器退出时
    被 join，一条真正挂死的 HTTP 调用会把整个进程拖住（探针就失去了"有上限"的意义）。
    daemon 线程随主线程退出，挂死的那条不会阻塞任何东西。
    """
    q_in: "queue.Queue[int]" = queue.Queue()
    for i in range(len(tests)):
        q_in.put(i)
    q_out: "queue.Queue[Tuple[int, bool, Any, float, str]]" = queue.Queue()

    def _worker() -> None:
        while True:
            try:
                i = q_in.get_nowait()
            except queue.Empty:
                return
            _cap, _src, fn = tests[i]
            t0 = time.time()
            try:
                r = fn()
                q_out.put((i, True, r, (time.time() - t0) * 1000.0, ""))
            except Exception as e:                        # noqa: BLE001
                q_out.put((i, False, None, (time.time() - t0) * 1000.0,
                           "%s: %s" % (type(e).__name__, str(e)[:160])))

    for _ in range(max(1, min(int(workers), len(tests)))):
        threading.Thread(target=_worker, name="datafeed-probe", daemon=True).start()

    got: Dict[int, Tuple[bool, Any, float, str]] = {}
    deadline = time.time() + max(1.0, float(budget))
    while len(got) < len(tests):
        remain = deadline - time.time()
        if remain <= 0:
            break
        try:
            item = q_out.get(timeout=min(0.25, remain))
        except queue.Empty:
            continue
        got[item[0]] = (item[1], item[2], item[3], item[4])
    return got


def _probe_cache_read(ttl: float) -> Dict[str, Any]:
    """读探针缓存（TTL 内直接复用，避免 08:40 任务 + 15:10 流水线 + 数据页各探一遍）。"""
    try:
        d = json.loads(PROBE_CACHE.read_text(encoding="utf-8"))
        age = time.time() - float(d.get("tsEpoch") or 0.0)
        if age <= max(0.0, float(ttl)) and d.get("results"):
            out = dict(d)
            out.pop("tsEpoch", None)
            out["cached"] = True
            out["cacheAgeSec"] = round(age, 1)
            return out
    except Exception:                                     # noqa: BLE001
        pass
    return {}


def _probe_cache_write(out: Dict[str, Any]) -> None:
    try:
        PROBE_CACHE.parent.mkdir(parents=True, exist_ok=True)
        rec = dict(out)
        rec["tsEpoch"] = time.time()
        PROBE_CACHE.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    except Exception:                                     # noqa: BLE001
        pass


def probe(quick: bool = False, caps: Optional[Sequence[str]] = None,
          timeout: Optional[float] = None, workers: Optional[int] = None,
          budget: Optional[float] = None, use_cache: bool = True,
          force: bool = False) -> Dict[str, Any]:
    """探测全部数据源，产出各能力推荐顺序 + 主源决策。

    参数
    ----
    quick     只探「已知延迟 ≤ quick_max_ms」的源（跳过 em master 这类十几秒的重探针）
    caps      只探这些能力（None=全部）
    timeout   单源「慢」阈值（秒；超过则结果带 slow=True，但仍然算成功）
    workers   并发线程数
    budget    总预算（秒）——**到点即返回**，未完成记 timeout
    use_cache 允许用 TTL 内的上次结果（force=True 强制重探）
    """
    cfg = _data_cfg().get("probe") or {}
    try:
        tmo = float(timeout if timeout is not None else (cfg.get("timeout_sec") or 8))
        nw = int(workers if workers is not None else (cfg.get("workers") or 6))
        bud = float(budget if budget is not None else (cfg.get("budget_sec") or max(10.0, tmo * 3)))
        cache_sec = float(cfg.get("cache_sec") or 300)
        quick_max = float(cfg.get("quick_max_ms") or 3000)
    except (TypeError, ValueError):
        tmo, nw, bud, cache_sec, quick_max = 8.0, 6, 24.0, 300.0, 3000.0
    # ★R797：只有「全量探针」才读写共享缓存 —— `--caps bars` / `--quick` 是**子集**，
    #   写进去会让别的消费者（数据页、test_datafeed T1）读到不完整的 results。
    is_full = not caps and not quick
    if use_cache and not force and is_full:
        hit = _probe_cache_read(cache_sec)
        if hit:
            return hit

    tests = probe_tests()
    if caps:
        want = {str(c) for c in caps}
        tests = [t for t in tests if t[0] in want]
    if quick:
        st = _load_stats()
        kept = []
        for cap, src, fn in tests:
            lat = ((st.get(cap) or {}).get(src) or {}).get("lat")
            if lat is None or float(lat) <= quick_max:
                kept.append((cap, src, fn))
        tests = kept or tests

    t_all = time.time()
    got = _run_timed(tests, workers=nw, budget=bud)
    out: List[Dict[str, Any]] = []
    rows: List[Tuple[str, str, bool, float, str]] = []
    for i, (cap, src, _fn) in enumerate(tests):
        item = got.get(i)
        if item is None:
            ms = bud * 1000.0
            err = "TimeoutError: 超过 %gs 预算未返回" % bud
            out.append({"cap": cap, "source": src, "ok": False, "ms": round(ms),
                        "timeout": True, "error": err})
            rows.append((cap, src, False, ms, err))
            continue
        ok, r, ms, err = item
        if ok:
            out.append({"cap": cap, "source": src, "ok": True, "ms": round(ms),
                        "rows": r.get("rows") or r.get("bars") or r.get("total"),
                        "slow": ms > tmo * 1000.0})
            rows.append((cap, src, True, ms, ""))
        else:
            out.append({"cap": cap, "source": src, "ok": False, "ms": round(ms),
                        "timeout": "Timeout" in err, "error": err})
            rows.append((cap, src, False, ms, err))
    _record_many(rows)

    # 各能力推荐顺序（只列本轮成功的源，按本轮实测耗时）
    order: Dict[str, List[str]] = {}
    for cap in CAPS:
        ok_src = [r for r in out if r["cap"] == cap and r["ok"]]
        order[cap] = [r["source"] for r in sorted(ok_src, key=lambda r: r["ms"])]
    decisions = {cap: resolve(cap) for cap in CAPS}
    res = {"ok": True, "results": out, "order": order, "decisions": decisions,
           "date": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "count": len(out), "failed": sum(1 for r in out if not r["ok"]),
           "timeoutSec": tmo, "budgetSec": bud, "workers": nw,
           "elapsedSec": round(time.time() - t_all, 2), "cached": False}
    if is_full:
        _probe_cache_write(res)
    return res



DECISIONS = BASE / "logs" / "cache" / "datafeed_decisions.jsonl"


def resolve(cap: str) -> Dict[str, Any]:
    """确认主下载源：健康 + 延迟最低；返回 primary/backups 并落决策日志。"""
    stats = _load_stats().get(cap) or {}
    try:
        ov = _data_cfg().get("order") or {}
        order = [s for s in ov[cap] if s in CAPS[cap]] if ov.get(cap) else list(CAPS[cap])
    except Exception:
        order = list(CAPS[cap])
    healthy, dead = [], []
    for s in order:
        st = stats.get(s, {})
        if st.get("fail", 0) >= 3 and st.get("ok", 0) == 0:
            dead.append(s)
        else:
            healthy.append(s)
    healthy.sort(key=lambda s: (stats.get(s, {}).get("lat") or 9999))
    # ★2026-12-06：`resolve()` 与 `fetch()` 必须用**同一套排序**，否则决策日志里写的
    #   主源和实际取数用的主源会不一致（数据页读的是 resolve 的结论）。
    healthy = _apply_bench_order(cap, healthy)
    primary = healthy[0] if healthy else ""
    rec = {"ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "cap": cap,
           "primary": primary, "backups": healthy[1:], "dead": dead}
    try:
        DECISIONS.parent.mkdir(parents=True, exist_ok=True)
        with DECISIONS.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass
    return rec


def _call_timeout(fn: Any, timeout: Optional[float]) -> Any:
    """在 daemon 线程里跑 fn；超时抛 TimeoutError（线程不可杀，后台自然结束）。

    ★R797：单个源挂死不能拖垮整条取数链——病史是 zzshare 日历单条阻塞 363s，
      把「周末跳过」的流水线从 20s 拖到 10m03s。这里给出硬上限，超时即降级到下一源。
    """
    if not timeout or float(timeout) <= 0:
        return fn()
    box: Dict[str, Any] = {}
    ev = threading.Event()

    def _run() -> None:
        try:
            box["v"] = fn()
        except BaseException as e:                        # noqa: BLE001 —— 原样转交调用方
            box["e"] = e
        finally:
            ev.set()

    threading.Thread(target=_run, name="datafeed-call", daemon=True).start()
    if not ev.wait(float(timeout)):
        raise TimeoutError("超过 %gs 未返回" % float(timeout))
    if "e" in box:
        raise box["e"]
    return box.get("v")


def _invoke(cap: str, s: str, kw: Dict[str, Any]) -> Dict[str, Any]:
    """按（能力, 源）调对应适配器（从 fetch 里抽出来，便于统一套超时）。"""
    if cap == "bars":
        fn = {"tdx_local": a_tdx_local_bars, "tdx_tq": a_tdx_tq_bars, "ths_rest": a_ths_bars,
              "tx_bars": a_tx_bars, "zz": a_zz_bars}[s]
        r = fn(str(kw.get("code")), int(kw.get("days") or 60))
    elif cap == "quote":
        fn = {"tdx_tq": a_tdx_tq_quote, "ths_rest": a_ths_quote, "em_rest": a_em_quote,
              "tx_quote": a_tx_quote, "sina_quote": a_sina_quote, "zz": a_zz_quote}[s]
        r = fn([str(c) for c in kw.get("codes") or []])
    elif cap == "snapshot":
        fn = {"em_rest": a_em_snapshot, "ths_rest": a_ths_snapshot,
              "zz": a_zz_snapshot}[s]
        r = fn(int(kw.get("limit") or 200))
    elif cap == "master":
        fn = {"dzh_local": a_dzh_master, "em_rest": a_em_master}[s]
        r = fn(int(kw.get("limit") or 500))
    elif cap == "universe":
        fn = {"ths_yh": a_ths_yh_blocks, "tdx_local": lambda: {"rows": 0, "items": []}}[s]
        r = fn(int(kw.get("limit") or 0))
    elif cap == "calendar":
        fn = {"zz": a_zz_calendar}[s]
        r = fn(int(kw.get("days") or 30))
    elif cap == "minute":
        fn = {"zz": a_zz_minute}.get(s) or (lambda *a, **k: _no_minute_adapter(s))
        r = fn(str(kw.get("code")), str(kw.get("freq") or "5min"), str(kw.get("day") or ""))
    elif cap == "sentiment":
        fn = {"zz": a_zz_sentiment}[s]
        r = fn(str(kw.get("date1") or ""), str(kw.get("date2") or ""))
    elif cap == "trend":
        fn = {"tx_trend": a_tx_trend, "zz": lambda c, p=5: _no_trend_zz()}[s]
        r = fn(str(kw.get("code")), int(kw.get("period") or 5))
    else:
        raise RuntimeError("unknown cap")
    return r


def fetch(cap: str, **kw) -> Dict[str, Any]:
    """按能力取数：健康源按延迟排序，失败自动降级。kw.only 可限制候选源。

    ★R797：每个源都有硬超时（`data.datafeed.fetch_timeout_sec`，默认 30s）——
      超时按失败落账并继续下一个源，不再让单个源无限阻塞。
    """
    if cap not in CAPS:
        return {"ok": False, "cap": cap, "errors": ["unknown cap %s" % cap]}
    stats = _load_stats().get(cap) or {}
    only = kw.get("only") or []
    srcs = [s for s in CAPS[cap] if (not only or s in only)]
    # 配置覆盖
    try:
        ov = _data_cfg().get("order") or {}
        if ov.get(cap):
            srcs = [s for s in ov[cap] if s in CAPS[cap]]
    except Exception:
        pass
    srcs = [s for s in srcs if (stats.get(s, {}).get("fail", 0) < 3 or stats.get(s, {}).get("ok", 0) > 0)]
    srcs = _apply_bench_order(cap, srcs)
    try:
        tmo = float(_data_cfg().get("fetch_timeout_sec") or 30)
    except (TypeError, ValueError):
        tmo = 30.0
    errors = []
    for s in srcs:
        t0 = time.time()
        try:
            r = _call_timeout(lambda: _invoke(cap, s, kw), tmo)
            _record(cap, s, True, (time.time() - t0) * 1000)
            r["ok"] = True
            return r
        except Exception as e:  # noqa: BLE001
            _record(cap, s, False, (time.time() - t0) * 1000, f"{type(e).__name__}: {e}")
            errors.append(f"{s}: {type(e).__name__}: {str(e)[:80]}")
    return {"ok": False, "cap": cap, "errors": errors}



def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="四端数据下载源统一层")
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--quick", action="store_true", help="只探已知低延迟的源（跳过十几秒的重探针）")
    ap.add_argument("--no-cache", action="store_true", help="忽略 TTL 内的探针缓存，强制重探")
    ap.add_argument("--caps", default="", help="只探这些能力（逗号分隔，如 bars,quote）")
    ap.add_argument("--timeout", type=float, default=None, help="单源「慢」阈值（秒，默认 8）")
    ap.add_argument("--workers", type=int, default=None, help="探针并发数（默认 6）")
    ap.add_argument("--budget", type=float, default=None, help="探针总预算（秒，到点即返回）")
    ap.add_argument("--bars", default="")
    ap.add_argument("--quote", default="")
    ap.add_argument("--snapshot", action="store_true")
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--stats", action="store_true")
    ap.add_argument("--master", action="store_true")
    ap.add_argument("--universe", action="store_true")
    ap.add_argument("--resolve", default="")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.probe:
        out = probe(quick=a.quick,
                    caps=[x.strip() for x in a.caps.split(",") if x.strip()] or None,
                    timeout=a.timeout, workers=a.workers, budget=a.budget,
                    use_cache=not a.no_cache)
    elif a.stats:
        out = {"ok": True, "stats": _load_stats()}
    elif a.bars:
        out = fetch("bars", code=a.bars, days=a.days)
    elif a.quote:
        out = fetch("quote", codes=[x.strip() for x in a.quote.split(",") if x.strip()])
    elif a.snapshot:
        out = fetch("snapshot", limit=200)
    elif a.master:
        out = fetch("master", limit=200)
    elif a.universe:
        out = fetch("universe")
    elif a.resolve:
        out = resolve(a.resolve)
    else:
        out = {"ok": False, "error": "需要 --probe/--bars/--quote/--snapshot/--stats"}
    print(json.dumps(out, ensure_ascii=False) if a.json else json.dumps(out, ensure_ascii=False, indent=1))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
