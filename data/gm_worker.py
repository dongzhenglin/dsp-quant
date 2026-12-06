# -*- coding: utf-8 -*-
r"""data/gm_worker.py — 东财掘金量化终端（GM3）侧车取数器（★2026-12-01 R733）

**为什么是侧车（subprocess）而不是直接 import**
  `gm` SDK 硬依赖 `protobuf<4`，而 DSHQuant 主 venv 是 protobuf 7.x（opentelemetry 等依赖）
  ⇒ 直接装进主 venv 会降级冲突。因此 GM 跑在独立 venv（默认 `D:\DEEPSEEK\gm-sdk-venv`），
  由 `data/gm_source.py` 通过 subprocess 调用本脚本，数据用 parquet 交换。

**协议**（stdin JSON → stdout JSON）
  {"op": "probe|instruments|history|current|history_instruments|trading_dates|index_constituents|survey",
   "out": "D:/.../xxx.parquet", "params": {...}}
  stdout 只输出一行 JSON：{"ok": bool, "rows": n, "out": path, "detail": ..., "error": ...}

**token**：优先环境变量 `GM_TOKEN`；否则从终端自己的日志 `~/.emgm3/logs/*/gmserv.log`
  解析 `--token=<32~64hex>`（终端启动命令里带 token）。**绝不打印明文 token**。
"""
from __future__ import annotations

import json
import re
import sys
import time
import traceback
from pathlib import Path


def find_token() -> str:
    import os
    t = os.environ.get("GM_TOKEN", "").strip()
    if t:
        return t
    root = Path.home() / ".emgm3" / "logs"
    cands = []
    try:
        logs = sorted(root.glob("*/gmserv.log"), key=lambda p: p.stat().st_mtime, reverse=True)[:5]
    except Exception:
        logs = []
    for p in logs:
        try:
            txt = p.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        for m in re.finditer(r"--token=([0-9a-fA-F]{20,64})", txt):
            cands.append(m.group(1))
        for m in re.finditer(r'"Token"\s*:\s*"([0-9a-fA-F]{20,64})"', txt):
            cands.append(m.group(1))
        if cands:
            break
    return cands[0] if cands else ""


def _connect():
    from gm.api import set_serv_addr, set_token
    addr = __import__("os").environ.get("GM_SERV_ADDR", "127.0.0.1:7001")
    tok = find_token()
    if not tok:
        raise RuntimeError("GM token 未找到：请登录掘金终端，或设 GM_TOKEN 环境变量")
    set_serv_addr(addr)
    set_token(tok)
    time.sleep(0.2)


def _df_records(df, out: Path):
    import pandas as pd  # noqa: F401
    out.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(out, index=False, encoding='utf-8')
    return len(df)


def main() -> int:
    raw = sys.stdin.read()
    req = json.loads(raw or "{}")
    op = req.get("op")
    params = req.get("params") or {}
    out = Path(req.get("out") or "") if req.get("out") else None
    res = {"ok": False, "op": op, "rows": 0, "out": str(out) if out else "", "detail": ""}
    try:
        _connect()
        import gm.api as a
        import pandas as pd

        if op == "probe":
            dates = a.get_trading_dates(exchange="SHSE", start_date="2026-11-01", end_date="2026-12-01")
            k = a.history_n(symbol="SHSE.600519", frequency="1d", count=2,
                            fields="close", adjust=0, df=True)
            res.update(ok=bool(dates) and k is not None, rows=len(k) if k is not None else 0,
                       detail={"trading_dates": len(dates), "version": a.get_version()})
        elif op == "instruments":
            df = a.get_instruments(exchanges=params.get("exchanges"),
                                   sec_types=params.get("sec_types"),
                                   skip_suspended=bool(params.get("skip_suspended", False)),
                                   skip_st=bool(params.get("skip_st", False)),
                                   df=True)
            res.update(ok=True, rows=_df_records(df, out))
        elif op == "history":
            frames = []
            for sym in params.get("symbols") or []:
                df = a.history(symbol=sym, frequency=params.get("frequency", "1d"),
                               start_time=params["start"], end_time=params["end"],
                               fields=params.get("fields"),
                               adjust=params.get("adjust", 0),
                               skip_suspended=params.get("skip_suspended", True),
                               df=True)
                if df is not None and len(df):
                    df = df.copy()
                    df.insert(0, "symbol", sym)
                    frames.append(df)
            if not frames:
                res.update(ok=True, rows=0)
            else:
                all_df = pd.concat(frames, ignore_index=True)
                res.update(ok=True, rows=_df_records(all_df, out))
        elif op == "current":
            rows = a.current(symbols=params.get("symbols") or [], fields=params.get("fields", ""))
            df = pd.DataFrame(rows or [])
            if len(df):
                res.update(ok=True, rows=_df_records(df, out))
            else:
                res.update(ok=True, rows=0)
        elif op == "history_instruments":
            df = a.get_history_instruments(symbols=params.get("symbols"),
                                           fields=params.get("fields"),
                                           start_date=params.get("start"),
                                           end_date=params.get("end"), df=True)
            res.update(ok=True, rows=_df_records(df, out))
        elif op == "trading_dates":
            dates = a.get_trading_dates(exchange=params.get("exchange", "SHSE"),
                                        start_date=params["start"], end_date=params["end"])
            res.update(ok=True, rows=len(dates), detail=dates)
        elif op == "index_constituents":
            df = a.stk_get_index_constituents(index=params["index"],
                                              trade_date=params.get("trade_date"))
            res.update(ok=True, rows=_df_records(df, out))
        elif op == "finance_roe":
            frames = []
            for sym in params.get("symbols") or []:
                try:
                    df = a.stk_get_finance_deriv(symbol=sym, fields="roe",
                                                 start_date=params.get("start"), end_date=params.get("end"),
                                                 rpt_type=12, data_type=102, df=True)
                except Exception:
                    df = None
                if df is not None and len(df):
                    df = df.copy()
                    df.insert(0, "symbol", sym)
                    frames.append(df)
            if not frames:
                res.update(ok=True, rows=0)
            else:
                res.update(ok=True, rows=_df_records(pd.concat(frames, ignore_index=True), out))
        elif op == "survey":
            res.update(ok=True, detail=survey(a))
        else:
            raise RuntimeError("unknown op: %s" % op)
    except Exception as e:  # noqa: BLE001
        res.update(ok=False, error="%s: %s" % (type(e).__name__, str(e)[:400]),
                   trace=traceback.format_exc()[-800:])
    sys.stdout.write(json.dumps(res, ensure_ascii=False, default=str))
    return 0 if res.get("ok") else 1


def survey(a) -> dict:
    """函数可用性矩阵（权限普查）。状态：ok / ok_empty / no_permission / error / missing。"""
    cases = {
        "history": dict(symbol="SHSE.600519", frequency="1d", start_time="2026-12-01",
                        end_time="2026-12-01", fields="open,high,low,close,volume,amount",
                        adjust=0, df=True),
        "history_n": dict(symbol="SHSE.600519", frequency="1d", count=3, fields="close", adjust=0, df=True),
        "current": dict(symbols=["SHSE.600519"]),
        "get_instruments": dict(exchanges="SHSE", sec_types=[1], skip_st=False, df=True),
        "get_instrumentinfos": dict(symbols="SHSE.600519", df=True),
        "get_history_instruments": dict(symbols="SHSE.600519", start_date="2026-12-01",
                                        end_date="2026-12-01", df=True),
        "get_history_symbol": dict(symbol="SHSE.600519", start_date="2026-12-01",
                                   end_date="2026-12-01", df=True),
        "get_symbols": dict(sec_type1=1010, exchanges=["SHSE"]),
        "get_symbol_infos": dict(sec_type1=1010, df=True),
        "get_trading_dates": dict(exchange="SHSE", start_date="2026-11-01", end_date="2026-12-01"),
        "get_trading_dates_by_year": dict(exchange="SHSE", start_year=2026, end_year=2026),
        "get_previous_trading_date": dict(exchange="SHSE", date="2026-12-01"),
        "get_next_trading_date": dict(exchange="SHSE", date="2026-12-01"),
        "get_trading_session": dict(symbols="SHSE.600519"),
        "get_open_call_auction": dict(symbols="SHSE.600519", trade_date="2026-12-01"),
        "stk_get_index_constituents": dict(index="SHSE.000300"),
        "get_history_constituents": dict(index="SHSE.000300", start_date="2026-01-01",
                                         end_date="2026-12-01"),
        "stk_get_industry_category": dict(source="eastmoney"),
        "stk_get_industry_constituents": dict(industry_code="BK0001"),
        "stk_get_symbol_industry": dict(symbols="SHSE.600519"),
        "stk_get_daily_basic": dict(symbol="SHSE.600519", fields="pe_ttm"),
        "stk_get_daily_valuation": dict(symbol="SHSE.600519", fields="pe_ttm"),
        "stk_get_daily_mktvalue": dict(symbol="SHSE.600519", fields="total_mv"),
        "stk_get_adj_factor": dict(symbol="SHSE.600519"),
        "stk_get_dividend": dict(symbol="SHSE.600519", start_date="2024-01-01",
                                 end_date="2026-12-01"),
        "stk_get_money_flow": dict(symbols="SHSE.600519", trade_date="2026-12-01"),
        "stk_get_finance_prime": dict(symbol="SHSE.600519", fields="inc_revenue"),
        "stk_get_finance_deriv": dict(symbol="SHSE.600519", fields="roe"),
        "stk_get_fundamentals_income": dict(symbol="SHSE.600519", fields="inc_revenue"),
        "stk_get_fundamentals_balance": dict(symbol="SHSE.600519", fields="total_assets"),
        "stk_get_fundamentals_cashflow": dict(symbol="SHSE.600519", fields="net_cash_operate"),
        "stk_get_shareholder_num": dict(symbol="SHSE.600519"),
        "stk_get_top_shareholder": dict(symbol="SHSE.600519"),
        "stk_get_share_change": dict(symbol="SHSE.600519"),
        "stk_get_ration": dict(symbol="SHSE.600519", start_date="2024-01-01",
                               end_date="2026-12-01"),
        "stk_get_finance_forecast": dict(symbols="SHSE.600519"),
        "stk_get_finance_audit": dict(symbols="SHSE.600519"),
        "stk_abnor_change_stocks": dict(trade_date="2026-12-01"),
        "stk_abnor_change_detail": dict(trade_date="2026-12-01"),
        "stk_active_stock_top10_shszhk_info": dict(trade_date="2026-12-01"),
        "ipo_get_instruments": dict(sec_type=1),
        "fnd_get_adj_factor": dict(symbol="SHSE.510300", start_date="2026-01-01",
                                   end_date="2026-12-01"),
    }
    out = {}
    for name, kw in cases.items():
        fn = getattr(a, name, None)
        if fn is None:
            out[name] = {"status": "missing"}
            continue
        try:
            v = fn(**kw)
            n = len(v) if hasattr(v, "__len__") else 1
            out[name] = {"status": "ok" if n else "ok_empty", "rows": n}
        except Exception as e:  # noqa: BLE001
            msg = str(e)
            st = "no_permission" if ("2001" in msg or "无此数据接口权限" in msg) else "error"
            out[name] = {"status": st, "detail": msg[:160]}
    return out


if __name__ == "__main__":
    sys.exit(main())
