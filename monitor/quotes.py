# -*- coding: utf-8 -*-
"""monitor/quotes.py — 盘中快照（带时间戳，可判陈旧）（★2026-10-03 新增）

为什么在 monitor/ 里另写一份取价，而不是直接复用 `deck/live_api._spot_quotes`：
  1. **必须能判"行情是否陈旧"**。盘中预警的全部价值都建立在"这个价是今天的"之上；
     `deck/live_api.py:3788` 明确把腾讯源的 `ticktime` 留空（注释：逐股时间戳不是市场快照时点），
     其 `_spot_quotes()` 返回结构 `{price, pct, time, src}` 里没有可用日期 ⇒ 调用方**无法**
     拒绝一个隔夜的旧价。本模块保留腾讯第 30 字段（`20260930161500` 形态的完整快照时间），
     因此能给出 `stale` 判定。这是 go-stock 也没做的事（它拿到价就用）。
  2. **依赖要轻**。守护进程每 1~3 分钟唤醒一次，不该为取 5 个价 import 238 KB 的 live_api。

同源性说明（改上游字段时两份都要改）：
  腾讯 `https://qt.gtimg.cn/q=sh600519,...`，`~` 分隔：`[1]`名称 `[2]`代码 `[3]`现价 `[30]`快照时间
  `[32]`涨跌幅% `[37]`成交额(万元)；单请求约 200 只。
  新浪 `https://hq.sinajs.cn/list=sh600519`（**必须带 Referer**，否则 403）：`,` 分隔
  `[0]`名称 `[1]`今开 `[2]`昨收 `[3]`现价 `[30]`日期 `[31]`时间。

★2026-10-03 分块修复（本文件此前的真实缺陷）：`TX_CHUNK` 早就声明了却**从未被使用** ——
  `spot()` 把全部代码拼进**一条** URL。候选池 ≤200 只时看不出问题，一旦多于上游单请求上限就会
  整批失败/静默丢票。现 `_tencent_batch` / `_sina_batch` 各自**内部按块请求并合并**：
  腾讯 200 只/块（与 `deck/live_api.py::_TX_CHUNK` 同口径）、新浪 600 只/块。
  ★单块失败**只丢这一块**（与 live_api 同策略），不拖垮整批 —— 这样"缺哪几只"可由调用方
  按 code 差集发现，而不是整批静默变空。
★新浪 URL 的逗号**必须原样**，不能 urlencode：实测 `list=sh600519%2Csz000001` 时新浪把整串
  当成一个不存在的标的（`hq_str_sh600519%2Csz000001=""` → 静默 0 行）。本模块手工拼 URL。

公开函数：
  pool_all()                   → 全市场代码池（动态读本地证券表，不写死清单）
  spot(codes)                  → {6位代码: {price, pct, date, time, ts_ok, src, stale}}
  spot_all(codes=None)         → 与 spot 同结构，缺省对**全市场**取快照（分块，~28 请求）
  index_snapshot(code)         → 指数快照（含 date），用于判定"今天是否真的开市"
  confirms_trading_today()     → 用指数快照日期回答"今天是不是交易日"（**解决交易日历只到
                                 最近一个已收盘交易日、无法预知未来的结构性缺口**）
"""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

CST = timezone(timedelta(hours=8))
BASE = Path(__file__).resolve().parent.parent

TX_URL = "https://qt.gtimg.cn/q="
SINA_URL = "https://hq.sinajs.cn/list="
TX_CHUNK = 200          # 腾讯单请求批量（与 deck/live_api.py::_TX_CHUNK 同口径）
SINA_CHUNK = 600        # 新浪单请求批量（实测 800 只 0.52s 成功；留余量，硬上限 800）
# 全市场代码池：动态读本地证券表（instrument.db::instrument 5,567 行，Symbol='000001.SZ'）
POOL_DB = BASE / "data" / "cache" / "instrument.db"
HEADERS = [("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"),
           ("Referer", "https://finance.sina.com.cn/")]


def _opener():
    import urllib.request
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # 企业代理会劫持行情接口
    op.addheaders = list(HEADERS)
    return op


def to_tx_symbol(code: str) -> str:
    """600519 / 600519.SH → sh600519；920000 → bj920000；裸 6 位按号段路由。
    （与 deck/live_api.py::_to_tx_symbol 同规则，独立实现见模块头说明）"""
    c = str(code or "").strip().upper()
    num, _, ex = c.partition(".")
    if len(num) == 6 and ex in ("SH", "SZ", "BJ"):
        return ex.lower() + num
    digits = "".join(ch for ch in num if ch.isdigit())[:6]
    if len(digits) != 6:
        return ""
    if digits.startswith(("4", "8", "92")):
        return "bj" + digits
    return ("sh" if digits[:1] in ("5", "6", "9") else "sz") + digits


def _parse_ts(raw: str) -> str:
    """腾讯 `20260930161500` / 新浪 `2026-09-30 16:15:00` → 'YYYY-MM-DD HH:MM:SS'；无法解析返回 ''。"""
    s = str(raw or "").strip()
    m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})", s)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)} {m.group(4)}:{m.group(5)}:{m.group(6)}"
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2}):(\d{2})", s)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)} {m.group(4)}:{m.group(5)}:{m.group(6)}"
    return ""


def _tencent_batch(symbols: list, timeout: int = 8, chunk: int = TX_CHUNK) -> dict:
    """腾讯批量取原始字段 → {symbol: [fields]}。

    ★分块请求：`TX_CHUNK` 只/请求（原先声明了却没用，见模块头「分块修复」）。
    **单块失败只丢这一块**（与 deck/live_api.py 同策略）并继续 —— 不整批返回空，
    这样"缺哪几只"能被调用方按 code 差集看出来。全程失败返回空 dict，不抛。
    """
    out = {}
    syms = [s for s in (symbols or []) if s]
    for i in range(0, len(syms), max(1, int(chunk))):
        op = _opener()
        try:
            with op.open(TX_URL + ",".join(syms[i:i + chunk]), timeout=timeout) as r:
                txt = r.read().decode("gbk", "ignore")
        except Exception:
            continue
        for line in (txt or "").strip().split(";"):
            if "=" not in line or '"' not in line:
                continue
            key = line.split("=", 1)[0].split("_")[-1].strip()      # v_sh600519 → sh600519
            vals = line.split('"')[1].split("~")
            if len(vals) >= 33 and vals[1]:
                out[key] = vals
    return out


def _sina_batch(symbols: list, timeout: int = 8, chunk: int = SINA_CHUNK) -> dict:
    """新浪备源 → {symbol: [fields]}；需 Referer（实测无 Referer 返回 403）。

    ★分块请求（新浪单请求硬上限约 800 只）；★URL 里的逗号必须原样，不能 urlencode
      （`%2C` 会让新浪把整串当成一个不存在的标的 → 静默 0 行）。
    """
    out = {}
    syms = [s for s in (symbols or []) if s]
    for i in range(0, len(syms), max(1, min(int(chunk), 800))):
        op = _opener()
        try:
            with op.open(SINA_URL + ",".join(syms[i:i + chunk]), timeout=timeout) as r:
                txt = r.read().decode("gbk", "ignore")
        except Exception:
            continue
        for line in (txt or "").strip().split("\n"):
            m = re.match(r'var hq_str_(\w+)="(.*)";', line.strip())
            if not m:
                continue
            vals = m.group(2).split(",")
            if len(vals) >= 32 and vals[0]:
                out[m.group(1)] = vals
    return out


def spot(codes: list, now: datetime = None, timeout: int = 8,
         allow_stale: bool = False) -> dict:
    """按代码清单取盘中快照。

    返回 {6位代码: {"price","pct","date","time","ts","stale","src"}}；
    `stale=True` 表示快照日期不是今天（隔夜/停牌/未开市）——**调用方不应据陈旧价触发预警**。
    `allow_stale=False`（默认）时陈旧条目仍会返回但带 stale=True，由调用方过滤；这样调用方
    永远能解释"为什么没触发"，而不是拿到一个空 dict 不知道为什么。
    """
    now = now or datetime.now(CST)
    today = now.strftime("%Y-%m-%d")
    want = []
    for c in codes or []:
        k = str(c or "").strip().split(".")[0]
        if len(k) == 6 and k not in want:
            want.append(k)
    if not want:
        return {}
    syms = [(c, to_tx_symbol(c)) for c in want]
    syms = [(c, s) for c, s in syms if s]

    rows = {}
    tx = _tencent_batch([s for _, s in syms], timeout=timeout)
    src = "tencent"
    for code, sym in syms:
        v = tx.get(sym)
        if not v:
            continue
        ts = _parse_ts(v[30] if len(v) > 30 else "")
        try:
            price = float(v[3] or 0)
            pct = float(v[32] or 0)
        except (TypeError, ValueError):
            continue
        if price <= 0:
            continue
        rows[code] = {"price": round(price, 3), "pct": round(pct, 2),
                      "date": ts[:10], "time": ts[11:], "ts": ts,
                      "stale": bool(ts) and ts[:10] != today, "src": "tencent"}
    miss = [s for c, s in syms if c not in rows]
    if miss:
        sn = _sina_batch(miss, timeout=timeout)
        for code, sym in syms:
            if code in rows:
                continue
            v = sn.get(sym)
            if not v:
                continue
            ts = _parse_ts(f"{v[30]} {v[31]}" if len(v) > 31 else "")
            try:
                price = float(v[3] or 0)
                pre = float(v[2] or 0)
            except (TypeError, ValueError):
                continue
            if price <= 0:
                continue
            pct = round((price / pre - 1) * 100, 2) if pre > 0 else None
            rows[code] = {"price": round(price, 3), "pct": pct,
                          "date": ts[:10], "time": ts[11:], "ts": ts,
                          "stale": bool(ts) and ts[:10] != today, "src": "sina"}
            src = "tencent+sina"
    if not allow_stale:
        pass                                   # 保留陈旧条目但带标记；过滤由调用方决定
    return rows


def pool_all(limit: int = 0) -> list:
    """全市场代码池（6 位裸码列表）。

    ★动态来源、不写死清单：读本地证券表 `data/cache/instrument.db::instrument`（5,567 行，
      `Symbol` 形如 `'000001.SZ'`）。表缺失/读失败 → 返回 **空列表**（调用方据此报"池不可用"，
      而不是拿一个编造的清单去发请求）。limit>0 时只取前 limit 个。
    """
    if not POOL_DB.exists():
        return []
    try:
        conn = sqlite3.connect(f"file:{POOL_DB}?mode=ro", uri=True)
        rows = conn.execute("SELECT Symbol FROM instrument").fetchall()
        conn.close()
    except Exception:                                      # noqa: BLE001 - 池不可用由调用方报错
        return []
    out, seen = [], set()
    for (sym,) in rows:
        code = str(sym or "").split(".")[0].strip()
        if len(code) == 6 and code.isdigit() and code not in seen:
            seen.add(code)
            out.append(code)
    return out[:limit] if limit and limit > 0 else out


def spot_all(codes: list = None, now: datetime = None, timeout: int = 8,
             allow_stale: bool = False) -> dict:
    """全市场（或缺省池）盘中快照，返回结构与 `spot()` 完全一致。

    缺省池 = `pool_all()`（本地证券表）。分块由 `_tencent_batch` / `_sina_batch` 内部完成，
    全市场约 28 个腾讯请求（200 只/块）。**池为空时返回 {}**，由调用方判"池不可用"。
    """
    codes = list(codes) if codes else pool_all()
    return spot(codes, now=now, timeout=timeout, allow_stale=allow_stale)


def index_snapshot(code: str = "sh000001", timeout: int = 8) -> dict:
    """指数快照（含快照日期）：`{"date","time","price","pct","src"}`；失败返回 {}。"""
    sym = code if re.match(r"^(sh|sz|bj)\d{6}$", str(code)) else to_tx_symbol(code)
    vals = _tencent_batch([sym], timeout=timeout).get(sym)
    if vals:
        ts = _parse_ts(vals[30] if len(vals) > 30 else "")
        try:
            return {"date": ts[:10], "time": ts[11:], "price": float(vals[3] or 0),
                    "pct": float(vals[32] or 0), "src": "tencent", "ts": ts}
        except (TypeError, ValueError):
            pass
    v = _sina_batch([sym], timeout=timeout).get(sym)
    if v:
        ts = _parse_ts(f"{v[30]} {v[31]}" if len(v) > 31 else "")
        try:
            return {"date": ts[:10], "time": ts[11:], "price": float(v[3] or 0),
                    "pct": None, "src": "sina", "ts": ts}
        except (TypeError, ValueError):
            pass
    return {}


def confirms_trading_today(now: datetime = None, code: str = "sh000001") -> dict:
    """今天是不是交易日？——用上证指数快照的日期回答。

    背景（这是个真实的结构性缺口，不是理论问题）：
      `sector.db::trading_calendar` 是**从 bars.db 派生**的，因此最后一行为**最近一个已收盘交易日**
      （2026-10-03 实测：min 19901219 / max 20260930 / 13,070 行）。它**不可能**包含"未来这一天
      是不是假日"的信息 ⇒ 国庆假期中的工作日会被"周一至周五"启发式误判为交易日，守护进程就会
      在休市日轮询、并用隔夜价触发预警。
    做法：指数的腾讯快照带完整快照时间（如 `20260930161500`）。开市日 = 该日期 == 今天。
    代价：一次 HTTP（约 0.1s）。返回 dict 带 `evidence` 字段，便于把"为什么判成非交易日"写进日志/账本。
    """
    now = now or datetime.now(CST)
    today = now.strftime("%Y-%m-%d")
    snap = index_snapshot(code)
    if not snap or not snap.get("date"):
        return {"ok": None, "today": today, "evidence": "指数快照不可用（源失败）",
                "snapshot": snap, "src": "unknown"}
    ok = snap["date"] == today
    ev = (f"上证指数快照时间 {snap.get('ts') or snap['date']} "
          f"{'==' if ok else '!='} 今天 {today}")
    return {"ok": ok, "today": today, "evidence": ev, "snapshot": snap, "src": snap.get("src")}


if __name__ == "__main__":
    import sys
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    argv = [a for a in sys.argv[1:] if a != "--all"]
    if "--all" in sys.argv[1:]:
        pool = pool_all()
        if not pool:
            print(f"全市场池不可用（本地证券表缺失/读失败）：{POOL_DB}")
            raise SystemExit(2)
        print(f"全市场快照：池 {len(pool)} 只（{POOL_DB.name}），"
              f"分块 腾讯 {TX_CHUNK}/批、新浪 {SINA_CHUNK}/批 …")
        rows = spot_all(pool)
        stale = sum(1 for r in rows.values() if r.get("stale"))
        srcs = {}
        for r in rows.values():
            srcs[r.get("src")] = srcs.get(r.get("src"), 0) + 1
        dates = {r.get("date") for r in rows.values() if r.get("date")}
        print(f"  取到 {len(rows)}/{len(pool)} 只；来源 {srcs}；stale={stale}")
        print(f"  快照日 {sorted(dates)}")
        for c in pool[:3]:
            r = rows.get(c)
            if r:
                print(f"  {c}  {r['price']:>10.3f}  {r['pct']:>7}%  date={r['date']} "
                      f"time={r['time']} stale={r['stale']} src={r['src']}")
        raise SystemExit(0 if rows else 1)
    codes = argv or ["600519", "000001", "300750"]
    print(f"取快照: {codes}")
    for c, r in spot(codes).items():
        print(f"  {c}  {r['price']:>10.3f}  {r['pct']:>7}%  date={r['date']} time={r['time']} "
              f"stale={r['stale']} src={r['src']}")
    cf = confirms_trading_today()
    print(f"今天({cf['today']})是交易日? {cf['ok']}  —— {cf['evidence']}")
