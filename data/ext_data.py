# -*- coding: utf-8 -*-
r"""data/ext_data.py — 外部备用数据源（移植 TSP ext_data 的「第三方数据接入」思路，R791）

■ 背景
  TSP 的 `backend/app/api/ext_data.py`（73KB）是一套第三方数据接入层（腾讯/新浪等公开接口 +
  自定义字段映射 + 入库）。它强绑定 TSP 的 DuckDB 存储与 FastAPI 路由，无法直接搬；
  但「**公开接口作为备用源**」这一点对 DSH 很有价值：当 four-source（tdx/em/ths）全部失败时兜底。

■ 本模块提供（全部零鉴权、公开接口）
  - `quote_tx(codes)`   腾讯行情快照  https://qt.gtimg.cn/q=
  - `quote_sina(codes)` 新浪行情快照  https://hq.sinajs.cn/list=
  - `bars_tx(code, n)`  腾讯前复权日线 https://web.ifzq.gtimg.cn/appstock/app/fqkline/get

■ 定位
  **备用源，默认优先级最低**：由 datafeed 的 resolve/fetch 按统计自动切换；
  一旦主源恢复，统计延迟更低即自动切回。

■ 用法
  python -X utf8 -m data.ext_data --json status
  python -X utf8 -m data.ext_data --json quote 600519,000001
  python -X utf8 -m data.ext_data --json bars 600519 --days 30
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"


def _code_full(code: str) -> str:
    c = str(code)[-6:]
    if c.startswith(("6", "5", "9")):
        return "sh" + c
    if c.startswith(("4", "8")):
        return "bj" + c
    return "sz" + c


def _get(url: str, referer: str = "", timeout: int = 10) -> bytes:
    h = {"User-Agent": UA}
    if referer:
        h["Referer"] = referer
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def quote_tx(codes: List[str]) -> Dict[str, Any]:
    """腾讯快照：v_sh600519="1~名称~代码~现价~昨收~今开~..."（GBK）。"""
    q = ",".join(_code_full(c) for c in codes[:60])
    raw = _get("https://qt.gtimg.cn/q=" + q).decode("gbk", "ignore")
    out = []
    for line in raw.split(";"):
        line = line.strip()
        if not line.startswith("v_") or '"' not in line:
            continue
        body = line.split('"', 1)[1].strip('"')
        f = body.split("~")
        if len(f) < 35:
            continue
        try:
            out.append({"code": f[2], "name": f[1], "price": float(f[3]), "prevClose": float(f[4]),
                        "open": float(f[5]), "volume": float(f[6]) * 100,
                        "chg": float(f[31]), "pct": float(f[32]),
                        "high": float(f[33]), "low": float(f[34])})
        except Exception:
            continue
    return {"source": "tx_quote", "rows": len(out), "quotes": out}


def quote_sina(codes: List[str]) -> Dict[str, Any]:
    """新浪快照：var hq_str_sh600519="名称,开,昨收,现价,高,低,..."（GBK，需 Referer）。"""
    q = ",".join(_code_full(c) for c in codes[:60])
    raw = _get("https://hq.sinajs.cn/list=" + q, referer="https://finance.sina.com.cn/").decode("gbk", "ignore")
    out = []
    for line in raw.split(";"):
        line = line.strip()
        if "hq_str_" not in line or '="' not in line:
            continue
        key, body = line.split("=", 1)
        code = key.split("hq_str_")[-1]
        f = body.strip().strip('"').split(",")
        if len(f) < 10:
            continue
        try:
            out.append({"code": code[-6:], "name": f[0], "open": float(f[1]), "prevClose": float(f[2]),
                        "price": float(f[3]), "high": float(f[4]), "low": float(f[5]),
                        "volume": float(f[8]), "amount": float(f[9])})
        except Exception:
            continue
    return {"source": "sina_quote", "rows": len(out), "quotes": out}


def bars_tx(code: str, days: int = 120) -> Dict[str, Any]:
    """腾讯前复权日线：data.<code>.qfqday = [[date, open, close, high, low, volume], ...]。"""
    sym = _code_full(code)
    url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={sym},day,,,{min(days, 800)},qfq"
    raw = json.loads(_get(url).decode("utf-8", "ignore"))
    if raw.get("code") != 0:
        raise RuntimeError(f"tx_bars code={raw.get('code')} {str(raw.get('msg'))[:80]}")
    node = (raw.get("data") or {}).get(sym) or {}
    rows = node.get("qfqday") or node.get("day") or []
    dates, opens, closes, highs, lows, vols = [], [], [], [], [], []
    for r in rows:
        try:
            dates.append(int(str(r[0]).replace("-", "")))
            opens.append(float(r[1]))
            closes.append(float(r[2]))
            highs.append(float(r[3]))
            lows.append(float(r[4]))
            vols.append(float(r[5]) * 100)
        except Exception:
            continue
    if not closes:
        raise RuntimeError("tx_bars 空数据")
    return {"source": "tx_bars", "code": str(code)[-6:], "rows": len(closes),
            "dates": dates, "open": opens, "close": closes, "high": highs, "low": lows, "volume": vols}


def status() -> Dict[str, Any]:
    res = {}
    for name, fn in (("tx_quote", lambda: quote_tx(["600519", "000001"])),
                     ("sina_quote", lambda: quote_sina(["600519", "000001"])),
                     ("tx_bars", lambda: bars_tx("600519", 20))):
        t0 = time.time()
        try:
            r = fn()
            res[name] = {"ok": True, "ms": round((time.time() - t0) * 1000), "rows": r.get("rows")}
        except Exception as e:  # noqa: BLE001
            res[name] = {"ok": False, "ms": round((time.time() - t0) * 1000), "error": f"{type(e).__name__}: {str(e)[:100]}"}
    return {"ok": True, "sources": res, "role": "备用源（datafeed 最低优先级，自动切回主源）"}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="外部备用数据源（腾讯/新浪）")
    ap.add_argument("--json", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    q = sub.add_parser("quote")
    q.add_argument("codes")
    b = sub.add_parser("bars")
    b.add_argument("code")
    b.add_argument("--days", type=int, default=30)
    a = ap.parse_args(argv)
    if a.cmd == "status":
        out = status()
    elif a.cmd == "quote":
        out = quote_tx([x.strip() for x in a.codes.split(",") if x.strip()])
    else:
        out = bars_tx(a.code, a.days)
    print(json.dumps(out, ensure_ascii=False) if a.json else json.dumps(out, ensure_ascii=False, indent=1))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
