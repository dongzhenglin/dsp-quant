# -*- coding: utf-8 -*-
r"""data/datastore.py — 本地行情缓存仓 + 缺失数据自动补全（R786）

■ 作用
  把「日线」从各源拉下来后落到本地仓，供选股/回测/板块计算直接读，
  避免每次都打网络；并在本地 vipdoc 缺失时自动补。

■ 读取优先级（ensure_bars）
  本地仓 logs/cache/bars/<code>.json  →  vipdoc .day  →  datafeed（ths_rest / tdx_local）

■ 写仓策略
  只有「更新日期更晚」才覆盖；记录 source/updated，便于追溯。

■ 用法
  python -X utf8 -m data.datastore --json ensure 600519 --days 120
  python -X utf8 -m data.datastore --json missing --limit 50
  python -X utf8 -m data.datastore --json fill --limit 50
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

STORE = BASE / "logs" / "cache" / "bars"


def _path(code: str) -> Path:
    return STORE / f"{str(code)[-6:]}.json"


def _load(code: str) -> Optional[Dict[str, Any]]:
    try:
        return json.loads(_path(code).read_text(encoding="utf-8"))
    except Exception:
        return None


def _save(code: str, payload: Dict[str, Any]) -> None:
    STORE.mkdir(parents=True, exist_ok=True)
    _path(code).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def latest_trade_date() -> int:
    """用 HS300 本地 .day 的最后日期作为「最新交易日」。"""
    try:
        from data import sf_backtest as SF
        v = SF.load_day("000300")
        return int(v["dates"][-1]) if v else 0
    except Exception:
        return 0


def _from_local_day(code: str, n: int) -> Optional[Dict[str, Any]]:
    try:
        from data import sf_backtest as SF
        v = SF.load_day(str(code)[-6:])
        if not v:
            return None
        k = min(n, len(v["close"]))
        return {"dates": [int(x) for x in v["dates"][-k:]],
                "close": [float(x) for x in v["close"][-k:]],
                "source": "vipdoc", "updated": datetime.now().strftime("%Y-%m-%d %H:%M")}
    except Exception:
        return None


def _from_net(code: str, n: int) -> Optional[Dict[str, Any]]:
    """网络补日线：ths_rest（前复权，data_ms/close_price）→ tx_bars（前复权，dates/close）。"""
    try:
        from data import datafeed as DF
        DF.resolve("bars")   # 下载前确认主源并落决策日志
        # ★R797：`tx_bars` 作第二兜底（零鉴权）；两种适配器返回形状不同，下面分别解析。
        #   920045 这类北交所新券本地 vipdoc 与 THS 都曾取不到，就是因为 920 被映射成 .SH。
        r = DF.fetch("bars", code=str(code)[-6:], days=max(n, 60),
                     only=["ths_rest", "tx_bars"])
        if not r.get("ok"):
            return None
        src = str(r.get("source") or "ths_rest")
        dates: List[int] = []
        close: List[float] = []
        items = r.get("items") or []
        if items:
            for it in items:
                ms = it.get("date_ms") or 0
                if not ms:
                    continue
                dates.append(int(datetime.fromtimestamp(ms / 1000).strftime("%Y%m%d")))
                close.append(float(it.get("close_price") or 0))
        else:
            for dt, cl in zip(r.get("dates") or [], r.get("close") or []):
                try:
                    dates.append(int(dt))
                    close.append(float(cl))
                except (TypeError, ValueError):
                    continue
        if not dates:
            return None
        return {"dates": dates[-n:], "close": close[-n:], "source": src,
                "updated": datetime.now().strftime("%Y-%m-%d %H:%M")}
    except Exception:
        return None


def ensure_bars(code: str, days: int = 120) -> Dict[str, Any]:
    """读本地仓；缺/旧则从 vipdoc 或网络补，并写回仓。"""
    c6 = str(code)[-6:]
    cur = _load(c6)
    need = latest_trade_date()
    if cur and cur.get("dates") and cur["dates"][-1] >= need and need > 0:
        return {"ok": True, "code": c6, "source": cur.get("source"), "cached": True,
                "rows": len(cur.get("dates") or []), "last": cur["dates"][-1]}
    fresh = _from_local_day(c6, days) or _from_net(c6, days)
    if not fresh:
        return {"ok": False, "code": c6,
                "error": "无本地 vipdoc / 网络日线（ths_rest、tx_bars 均未取到）"}
    if cur and cur.get("dates") and cur["dates"][-1] >= fresh["dates"][-1]:
        return {"ok": True, "code": c6, "source": cur.get("source"), "cached": True,
                "rows": len(cur.get("dates") or []), "last": cur["dates"][-1]}
    _save(c6, fresh)
    return {"ok": True, "code": c6, "source": fresh["source"], "cached": False,
            "rows": len(fresh["dates"]), "last": fresh["dates"][-1]}


_MISS: set = set()


def rows(code: str, n: int = 60, fetch: bool = False) -> List[Dict[str, Any]]:
    """兼容 board_perf.read_days 的行格式。

    默认 fetch=False：只读本地仓；仓空则回退 vipdoc（不触发网络）。
    批量因子计算必须用默认值，否则每只缺数据的票都会打一次网络（R788 修复：统一层曾因此慢到 9 分钟）。
    """
    c6 = str(code)[-6:]
    cur = _load(c6)
    if not cur or not cur.get("dates"):
        if c6 in _MISS:
            return []
        loc = _from_local_day(c6, n)
        if not loc:
            _MISS.add(c6)
            return []
        cur = loc
    out = [{"date": dt, "close": cl, "volume": 0}
           for dt, cl in zip(cur.get("dates") or [], cur.get("close") or [])]
    return out[-n:]


def missing(codes: List[str], limit: int = 0) -> List[str]:
    need = latest_trade_date()
    out = []
    for c in codes:
        cur = _load(c)
        if not cur or not cur.get("dates") or (need and cur["dates"][-1] < need):
            out.append(str(c)[-6:])
        if limit and len(out) >= limit:
            break
    return out


def fill(codes: List[str], limit: int = 0, days: int = 120) -> Dict[str, Any]:
    todo = missing(codes, limit)
    ok = fail = 0
    detail = []
    for c in todo:
        r = ensure_bars(c, days)
        if r.get("ok"):
            ok += 1
        else:
            fail += 1
        # ★R797：失败必须带原因（旧实现只回 code/ok，页面与日志都看不出为什么失败）
        detail.append({"code": c, "ok": r.get("ok"), "source": r.get("source"),
                       "error": r.get("error", "")})
    return {"ok": True, "missing": len(todo), "filled": ok, "failed": fail, "detail": detail[:30]}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="本地行情仓 / 缺失补全")
    ap.add_argument("--json", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("ensure")
    e.add_argument("code")
    e.add_argument("--days", type=int, default=120)
    m = sub.add_parser("missing")
    m.add_argument("--codes", default="")
    m.add_argument("--limit", type=int, default=50)
    f = sub.add_parser("fill")
    f.add_argument("--codes", default="")
    f.add_argument("--limit", type=int, default=50)
    a = ap.parse_args(argv)
    if a.cmd == "ensure":
        out = ensure_bars(a.code, a.days)
    elif a.cmd == "missing":
        codes = [x.strip() for x in a.codes.split(",") if x.strip()]
        if not codes:
            try:
                from data import strategies as S
                codes = [str(r.get("code"))[-6:] for r in S.snapshot()]
            except Exception:
                codes = []
        out = {"ok": True, "missing": missing(codes, a.limit)}
    else:
        codes = [x.strip() for x in a.codes.split(",") if x.strip()]
        if not codes:
            try:
                from data import strategies as S
                codes = [str(r.get("code"))[-6:] for r in S.snapshot()]
            except Exception:
                codes = []
        out = fill(codes, a.limit)
    print(json.dumps(out, ensure_ascii=False) if a.json else json.dumps(out, ensure_ascii=False, indent=1))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
