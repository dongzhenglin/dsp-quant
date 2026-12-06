# -*- coding: utf-8 -*-
r"""data/qfq.py — 前复权日线（掘金 adjust=1），带本地缓存

■ 为什么需要
  `vipdoc\*.day / *.lc5` 都是**不复权**价，除权日会出现假跌（分红/送转），
  用不复权序列做动量/回测会被除权噪声污染。掘金 `history(adjust=1)` 直接给前复权价，
  且带 `pre_close`（可判涨跌停）。

■ 缓存
  `logs/cache/qfq_<start>_<end>_<hash>.pkl`（dict: code -> {dates, open, high, low, close, pre_close}）

■ 用法
  from data.qfq import fetch
  data = fetch(["600300", "000001"], "2026-03-01", "2026-12-04")
"""
from __future__ import annotations

import hashlib
import pickle
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

CACHE_DIR = BASE / "logs" / "cache"


INDEX_CODES = {"000300": "SHSE.000300", "000905": "SHSE.000905", "000852": "SHSE.000852",
               "000016": "SHSE.000016", "399001": "SZSE.399001", "399006": "SZSE.399006"}


def _symbol(code: str) -> str:
    c = str(code)[-6:]
    if c in INDEX_CODES:
        return INDEX_CODES[c]
    return f"{c}.{_suffix(c)}"


def _suffix(code: str) -> str:
    c = str(code)[-6:]
    # ★R797：委托 data/code_norm（920xxx 北交所不再被 9→SH 吞掉）
    try:
        from data import code_norm as CN
        ex = str(CN.exchange(c) or "").upper()
        if ex in ("SH", "SZ", "BJ"):
            return ex
    except Exception:                                     # noqa: BLE001
        pass
    if c.startswith(("92", "4", "8")):
        return "BJ"
    if c.startswith(("5", "6", "9")):
        return "SH"
    return "SZ"


def _cache_path(codes: List[str], start: str, end: str) -> Path:
    h = hashlib.md5(("|".join(sorted(codes)) + start + end).encode()).hexdigest()[:12]
    return CACHE_DIR / f"qfq_{start}_{end}_{len(codes)}_{h}.pkl"


def fetch(codes: Iterable[str], start: str, end: str, batch: int = 200,
          use_cache: bool = True, force: bool = False) -> Dict[str, Dict[str, List[float]]]:
    """返回 {code: {dates, open, high, low, close, pre_close}}（前复权）。"""
    codes = [str(c)[-6:] for c in codes]
    cp = _cache_path(codes, start, end)
    if use_cache and cp.exists() and not force:
        try:
            return pickle.loads(cp.read_bytes())
        except Exception:
            pass

    from data import gm_source

    out: Dict[str, Dict[str, List[float]]] = {}
    for i in range(0, len(codes), batch):
        chunk = codes[i:i + batch]
        syms = [_symbol(c) for c in chunk]
        df = gm_source.history(syms, start, end, adjust=1)
        if df is None or len(df) == 0:
            continue
        for sym, g in df.groupby("symbol"):
            code = str(sym).split(".")[0]
            g = g.sort_values("bob")
            out[code] = {
                "dates": [str(x)[:10].replace("-", "") for x in g["bob"].tolist()],
                "open": [float(x) for x in g["open"].tolist()],
                "high": [float(x) for x in g["high"].tolist()],
                "low": [float(x) for x in g["low"].tolist()],
                "close": [float(x) for x in g["close"].tolist()],
                "pre_close": [float(x) for x in g["pre_close"].tolist()],
            }
    if out:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        try:
            cp.write_bytes(pickle.dumps(out, protocol=4))
        except Exception:
            pass
    return out


def main(argv: Optional[List[str]] = None) -> int:
    import argparse
    import json
    ap = argparse.ArgumentParser(description="前复权日线拉取（缓存）")
    ap.add_argument("--codes", default="")
    ap.add_argument("--start", default="2026-01-01")
    ap.add_argument("--end", default="2026-12-04")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    codes = [c.strip() for c in a.codes.replace("，", ",").split(",") if c.strip()]
    t0 = time.time()
    data = fetch(codes, a.start, a.end)
    brief = {c: {"n": len(v["close"]), "last": v["close"][-1]} for c, v in data.items()}
    print(json.dumps({"ok": True, "n": len(data), "sec": round(time.time() - t0, 1), "data": brief}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
