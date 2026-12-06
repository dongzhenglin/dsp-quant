# -*- coding: utf-8 -*-
"""data/cnequity_source.py — CNEquity 官方源统一取数层（★2026-10-04 新增）

为什么单独一层（与 data/tdx_source.py / data/adata_source.py 同一套契约）
------------------------------------------------------------------------
`cnequity`（rootSunc/CNEquity v0.12.0，Apache-2.0）已装在本机 DSHQuant venv 里，
它封装的是**交易所 / 巨潮 / 部委 / 期货交易所官网**的官方口径 —— 与东财家族
（eastmoney_* / akshare / efinance / adata 的转发）**不同域名、不同风控面**。
本层只做「取数」，不落库；业务脚本自己决定表结构与缓存策略：
    · 公告索引 → `data/fetch_announcement_index.py` → `data/cache/announcement.db`

契约（与 tdx_source / adata_source 完全一致）
--------------------------------------------
**取不到 ⇒ 返回 None（或空 list），绝不抛异常打断调用方。**
唯一例外是 `--probe` 自检入口，它就是要让异常显形。

★2026-10-04 本机实测（`--probe` 原始输出见 `data/cache/_cnequity_probe.json`）
--------------------------------------------------------------------------
**可用**：
    公告索引 `announcement_index`（巨潮，**含历史回补**：2012 / 2018 / 2024 实测
      1141 / 2314 / 2942 行，单日约 5~13s）、交易所两融 `exchange_margin`（SSE 2001 行）、
    交易所龙虎榜 `exchange_lhb`、交易所交易状态 `trading_status`（沪市 2320 行）、
    baostock 标的信息 `baostock_instruments`（7258 行 / 含退市 337 只）、
    期货期权官方 `futures_official`（期货 620 + 期权 16136 行，四所）。
**本机不可用（如实失败，不绕过）**：
    深交所侧（`www.szse.cn` ShowReport）本轮实测 `curl (52) Empty reply`（WAF）⇒
      两融/龙虎榜/状态只拿到沪市部分，函数把失败交易所写进返回 DataFrame 的
      `attrs["failures"]` —— **绝不把「少一个所」当「整个市场」**；
    大商所（DCE）官网全端点 412 JS 挑战，cnequity 明确归类 blocked 且不绕过。

★★ 边界更正（就地改文档，依 AGENTS.md「数字口径」条）
--------------------------------------------------
AGENTS.md 数据边界原文：「两融市场级由东财逐票明细聚合…**上交所/深交所官方接口在本机被 IP 级
URL 过滤拦截**」。★2026-10-04 实测**部分证伪**：**上交所**官方接口（`query.sse.com.cn`
两融 / 证券名录 / 龙虎榜 / 交易状态）本机**可以取到真实数据**；被拦的是**深交所**
（`www.szse.cn` 的 ShowReport 返回空回复）。⇒ 官方源可作为**上交所侧**的独立备选通道。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:                                  # 脚本方式运行时补 sys.path
    sys.path.insert(0, str(BASE))
from data.ro_connect import connect_ro  # noqa: E402  ★只读连接统一入口（含 -wal/文件头守卫）

PROBE_CACHE = BASE / "data" / "cache" / "_cnequity_probe.json"

_STATE: Dict[str, Any] = {"checked": False, "ok": False, "why": "", "version": "",
                          "from_cache": False}
_LAST_ERR: Dict[str, str] = {}


# ------------------------------------------------------------------ 依赖

def cnequity_version() -> Optional[str]:
    """已安装的 cnequity 版本；不可导入返回 None（不抛异常）。"""
    try:
        import cnequity  # noqa: F401
        return str(getattr(cnequity, "__version__", "") or "")
    except Exception:                                          # noqa: BLE001
        return None


def _module(dotted: str) -> Any:
    import importlib
    return importlib.import_module(f"cnequity.adapters.{dotted}")


def _df(obj: Any):
    """cnequity 的 polars.DataFrame / dataclass(.rows) → pandas.DataFrame；失败返回 None。"""
    try:
        import polars as pl
        if isinstance(obj, pl.DataFrame):
            return obj.to_pandas()
    except Exception:                                          # noqa: BLE001
        pass
    rows = None
    if hasattr(obj, "to_pandas"):
        try:
            return obj.to_pandas()
        except Exception:                                      # noqa: BLE001
            pass
    if hasattr(obj, "rows"):
        inner = getattr(obj, "rows")
        return _df(inner)
    if isinstance(obj, (list, tuple)):
        rows = list(obj)
    if rows is None:
        return None
    try:
        import pandas as pd
        return pd.DataFrame(rows)
    except Exception:                                          # noqa: BLE001
        return None


def _attrs_of(obj: Any, df: Any) -> dict:
    """把 cnequity 结果对象的 covered/failures 挂到 DataFrame.attrs（供调用方如实披露）。"""
    meta: Dict[str, Any] = {}
    cov = getattr(obj, "covered", None)
    if cov:
        meta["covered"] = sorted(cov)
    fail = getattr(obj, "failures", None)
    if isinstance(fail, dict) and fail:
        meta["failures"] = {k: str(v)[:200] for k, v in fail.items()}
    if df is not None and meta:
        df.attrs.update(meta)
    return meta


# ------------------------------------------------------------------ 交易日

def latest_closed_trade_date() -> Optional[str]:
    """最近一个**已收盘**交易日（YYYY-MM-DD），读 `data/cache/sector.db::trading_calendar`。

    ★口径与系统其余部分一致：交易日历由 bars.db 派生，末行＝最近已收盘交易日，
    能判过去不能判未来；读不到返回 None（调用方自行决定回退，**不猜交易日**）。

    ★★2026-10-04 第十六批（E2）**重写**：原实现是
      `SELECT DISTINCT date FROM trading_calendar ORDER BY date DESC LIMIT 5`
      —— **既没有 `is_trading_day` 过滤，也没有日期上界**，完全依赖"表里没有未来行"这个隐含假设。
      Lead 受控复现：一旦把官方**排定表**（含未来日期）写进同一张表，`ORDER BY date DESC`
      直接返回 **20261231**（而且加 `is_trading_day=1` 也没用，未来工作日本来就是 1）
      ⇒ 全仓 **as_of 的唯一实现**会被污染成未来日（本函数被 `fetch_hot_rank` / `fetch_futures_official` /
      `fetch_block_trade` / `fetch_trading_status` 等直接调用）。
      现在改为委托 `data/trade_calendar.py::latest_closed_trade_date()`：**上界写进 SQL**
      （`date <= 今天(Asia/Shanghai)`）+ `is_trading_day=1`，不再依赖表内数据的隐含假设。
    """
    try:
        from data.trade_calendar import latest_closed_trade_date as _lctd
        got = _lctd()
        if got:
            return got
    except Exception:                                          # noqa: BLE001
        pass
    # ── 兜底（trade_calendar 不可用时）：**手写带界限的同一查询**，绝不退回无界限的旧写法 ──
    p = BASE / "data" / "cache" / "sector.db"
    if not p.exists():
        return None
    try:
        import datetime as _dt2
        try:
            from zoneinfo import ZoneInfo
            _up = _dt2.datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d")
        except Exception:                                      # noqa: BLE001
            _up = (_dt2.datetime.utcnow() + _dt2.timedelta(hours=8)).strftime("%Y%m%d")
        con = connect_ro(p)
        try:
            row = con.execute(
                "SELECT MAX(date) FROM trading_calendar WHERE is_trading_day=1 AND date<=?",
                (_up,)).fetchone()
        finally:
            con.close()
    except Exception:                                          # noqa: BLE001
        return None
    if not row or not row[0]:
        return None
    s = str(row[0]).strip()
    for fmt in ("%Y%m%d", "%Y-%m-%d"):
        try:
            return _dt.datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


# ------------------------------------------------------------------ 取数能力

def announcement_index(start: _dt.date, end: Optional[_dt.date] = None, *,
                       checkpoint_path: Optional[str] = None):
    """巨潮公告索引（官方，strict PIT：带 source_published_at / available_at）。

    ★**含历史回补**（实测 2012 / 2018 / 2024 均可取）—— 这一点推翻了
    `dshquant_map.yaml` 里 announcement 域「上游不提供整体历史回补，故本地无法自建」的旧边界。
    """
    try:
        mod = _module("cninfo.announcements")
        out = mod.fetch_announcement_index_range(
            start, end, checkpoint_path=checkpoint_path, refresh=False)
        _clear_err("announcement_index")
        return _df(out)
    except Exception as e:                                     # noqa: BLE001
        _LAST_ERR["announcement_index"] = f"{type(e).__name__}: {str(e)[:180]}"
        return None


def trading_status(symbols: Optional[Sequence[str]], trade_date: _dt.date):
    """交易所官方交易状态（`is_trading` / `status` / `risk_warning`）。"""
    try:
        mod = _module("exchange.trading_status")
        obj = mod.fetch_trading_status_exchange(list(symbols) if symbols else None, trade_date)
        df = _df(obj)
        _attrs_of(obj, df)
        _clear_err("trading_status")
        return df
    except Exception as e:                                     # noqa: BLE001
        _LAST_ERR["trading_status"] = f"{type(e).__name__}: {str(e)[:180]}"
        return None


def exchange_margin(trade_date: _dt.date):
    """交易所官方两融明细（★沪市可用；深市本轮被 WAF 拦，见模块 docstring）。"""
    try:
        mod = _module("exchange.margin_trading")
        obj = mod.fetch_exchange_margin_trading(trade_date)
        df = _df(obj)
        _attrs_of(obj, df)
        _clear_err("exchange_margin")
        return df
    except Exception as e:                                     # noqa: BLE001
        _LAST_ERR["exchange_margin"] = f"{type(e).__name__}: {str(e)[:180]}"
        return None


def _per_exchange(dotted: str, day: _dt.date, pairs) -> Tuple[Optional[Any], Dict[str, str], List[str]]:
    """★逐交易所调用，把「哪一所成功 / 哪一所失败」变成**返回值的一部分**。

    为什么不能直接用 `fetch_*_exchange()`：那三个函数返回**裸 DataFrame**，
    深交所被 WAF 拦时只在 **stderr** 留痕，返回值里没有任何失败信息 ⇒
    调用方会把「只拿到沪市」当成「拿到了整个市场」。
    （实测：2026-10-04 龙虎榜/大宗交易都是 SSE 成功、SZSE `curl (52) Empty reply`，
     而 `fetch_dragon_tiger_exchange()` 照样返回一张看起来正常的表。）
    """
    mod = _module(dotted)
    import pandas as pd
    frames, covered, failures = [], [], {}
    for ex, fn_name in pairs:
        try:
            out = getattr(mod, fn_name)(day)
            d = _df(out)
            if d is not None and len(d):
                frames.append(d)
                covered.append(ex)
            else:
                failures[ex] = "上游返回 0 行"
        except Exception as e:                                 # noqa: BLE001
            failures[ex] = f"{type(e).__name__}: {str(e)[:150]}"
    df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    # ★即使一帧都没有，也返回**带 attrs 的空 DataFrame**，而不是 None ——
    #   否则调用方拿不到"哪一所失败了"（实测踩到：两所都失败 → 返回 None → 熔断计数器被误重置，
    #   深交所被反复重试，每天白等一次超时）。
    df.attrs.update({"covered": covered, "failures": failures})
    return df, failures, covered


def exchange_lhb(trade_date: _dt.date):
    """交易所官方龙虎榜（全市场上榜名单）；逐所调用，失败交易所写进 `attrs['failures']`。"""
    try:
        df, _f, _c = _per_exchange(
            "exchange.dragon_tiger", trade_date,
            (("sse", "fetch_sse_dragon_tiger"), ("szse", "fetch_szse_dragon_tiger")))
        _clear_err("exchange_lhb")
        return df
    except Exception as e:                                     # noqa: BLE001
        _LAST_ERR["exchange_lhb"] = f"{type(e).__name__}: {str(e)[:180]}"
        return None
    except Exception as e:                                     # noqa: BLE001
        _LAST_ERR["exchange_lhb"] = f"{type(e).__name__}: {str(e)[:180]}"
        return None


def exchange_block_trades(trade_date: _dt.date, exchanges: Optional[Sequence[str]] = None,
                          timeout: Optional[float] = None):
    """交易所官方大宗交易；逐所调用，失败交易所写进 `attrs['failures']`（★沪市可用/深市 WAF）。

    `exchanges` 允许调用方**逐所熔断**：深交所本机实测 100% 失败（WAF），每试一次都要等超时，
    长回补时把它剔掉可省下大量时间（见 `data/fetch_block_trade.py` 的连续失败熔断）。

    `timeout` 允许**临时压低单请求超时**（cnequity 里是模块常量 `_TIMEOUT_SECONDS=30`）：
    实测沪市接口约 1/5~1/3 的日子会硬超时，30s 的超时把长回补拖成几小时。
    压低到 8~10s 后，超时的日子记为失败、由 `--fill-gaps` 事后重试 —— 比"每天白等 30s"划算得多。
    ★只改本次进程内的模块常量，不写盘、不影响其他调用方。
    """
    table = (("sse", "fetch_sse_block_trades"), ("szse", "fetch_szse_block_trades"))
    if exchanges:
        keep = {str(x).lower() for x in exchanges}
        table = tuple(x for x in table if x[0] in keep)
    try:
        mod = _module("exchange.block_trades")
        if timeout:
            mod._TIMEOUT_SECONDS = float(timeout)              # noqa: SLF001 - 见 docstring
        df, _f, _c = _per_exchange("exchange.block_trades", trade_date, table)
        _clear_err("exchange_block_trades")
        return df
    except Exception as e:                                     # noqa: BLE001
        _LAST_ERR["exchange_block_trades"] = f"{type(e).__name__}: {str(e)[:180]}"
        return None


def baostock_st_history(symbols: Sequence[str], start: _dt.date, end: _dt.date):
    """baostock **历史**逐日交易状态（`is_trading` / `status` / `risk_warning`）。

    ★这是"停牌"轴唯一能回补历史的通道（交易所官方接口只给当日快照）。
    ★成本实测（2026-10-04）：8 只 × 1 年 = 8.8s（≈**1.1s/票年**），但 cnequity/baostock
      在**批次之间会 rest 120s**（`_DEFAULT_BATCH_REST`）⇒ 全市场 5,567 只 × 10 年**不可行**（小时~天级）。
      故调用方必须自己限定 `symbols` 与区间，并把它当"长任务"对待。
    """
    try:
        mod = _module("baostock.st_history")
        out = mod.fetch_st_history(list(symbols), start, end)
        _clear_err("baostock_st_history")
        return out
    except Exception as e:                                     # noqa: BLE001
        _LAST_ERR["baostock_st_history"] = f"{type(e).__name__}: {str(e)[:180]}"
        return None


def baostock_instruments():
    """baostock 标的基础信息（含**退市日**；★不含北交所）。"""
    try:
        mod = _module("baostock.instruments")
        df = _df(mod.fetch_instrument_basics())
        _clear_err("baostock_instruments")
        return df
    except Exception as e:                                     # noqa: BLE001
        _LAST_ERR["baostock_instruments"] = f"{type(e).__name__}: {str(e)[:180]}"
        return None


def _clear_err(*keys: str) -> None:
    """★每次调用前清掉本能力的旧错误。

    踩坑（2026-10-04 实测抓出）：`_LAST_ERR` 是模块级 dict，**只写不清** ⇒
    `futures_official` 在某个休市日把「SHFE: FuturesDayUnavailable」写进去之后，
    **之后每一个成功日的返回值里都会继续挂着这条早已失效的失败**
    （实测 2026-09-28/29 取到 620+15,658 行，却仍报 SHFE/CZCE/CFFEX/GFEX 四项失败）。
    失败信息是本项目"如实报错"的核心，**绝不能是幻影** ⇒ 每次调用先清自己的键。
    """
    for k in keys:
        if k:
            _LAST_ERR.pop(k, None)
        else:
            _LAST_ERR.clear()


def futures_official(trade_date: _dt.date) -> Tuple[Optional[Any], Optional[Any]]:
    """五家期货交易所官方日行情 + 期权（期权带 delta / series_implied_vol）。

    返回 `(futures_df, options_df)`；各所失败**不影响**其余所（失败写 `_LAST_ERR`）。
    """
    _clear_err("futures.SHFE", "futures.INE", "futures.CZCE", "futures.CFFEX",
               "futures.GFEX", "futures.DCE")
    specs = (("SHFE", "futures_exchange.shfe", "fetch_shfe_day"),
             ("CZCE", "futures_exchange.czce", "fetch_czce_day"),
             ("CFFEX", "futures_exchange.cffex", "fetch_cffex_day"),
             ("GFEX", "futures_exchange.gfex", "fetch_gfex_day"),
             ("DCE", "futures_exchange.dce", "fetch_dce_official_day"))
    import pandas as pd
    fut: List[Any] = []
    opt: List[Any] = []
    for ex, dotted, fn in specs:
        try:
            day_obj = getattr(_module(dotted), fn)(trade_date)
        except Exception as e:                                 # noqa: BLE001
            _LAST_ERR[f"futures.{ex}"] = f"{type(e).__name__}: {str(e)[:160]}"
            continue
        for attr, sink in (("futures", fut), ("options", opt)):
            d = _df(getattr(day_obj, attr, None))
            if d is not None and len(d):
                d["exchange_official"] = ex
                sink.append(d)
    f = pd.concat(fut, ignore_index=True) if fut else None
    o = pd.concat(opt, ignore_index=True) if opt else None
    if f is not None:
        f.attrs["failures"] = {k: v for k, v in _LAST_ERR.items() if k.startswith("futures.")}
    return f, o


# ------------------------------------------------------------------ 状态/探针

_PROBE_SPEC = (
    # (能力名, 必需?, 说明, 调用)
    ("announcement_index", True, "巨潮公告索引（官方；含历史回补）",
     lambda: announcement_index(_dt.date(2024, 1, 2), _dt.date(2024, 1, 3))),
    ("trading_status", False, "交易所官方交易状态（沪市可用/深市 WAF）",
     lambda: trading_status(None, _dt.date(2026, 9, 30))),
    ("exchange_margin", False, "交易所官方两融（沪市可用/深市 WAF）",
     lambda: exchange_margin(_dt.date(2026, 9, 30))),
    ("exchange_lhb", False, "交易所官方龙虎榜",
     lambda: exchange_lhb(_dt.date(2026, 9, 30))),
    ("exchange_block_trades", False, "交易所官方大宗交易（沪市可用/深市 WAF）",
     lambda: exchange_block_trades(_dt.date(2026, 9, 30))),
    ("baostock_instruments", False, "baostock 标的信息（含退市日，不含北交所）",
     lambda: baostock_instruments()),
    ("futures_official", False, "五家期货交易所官方日行情+期权（DCE 412 如实失败）",
     lambda: futures_official(_dt.date(2026, 9, 30))[0]),
)


def state() -> dict:
    if not _STATE["checked"]:
        c = _read_cache()
        if c:
            _STATE.update({"checked": True, "ok": bool(c.get("ok")), "why": str(c.get("why") or ""),
                           "version": str(c.get("version") or ""), "from_cache": True})
    return {"ok": _STATE["ok"], "why": _STATE["why"], "version": _STATE["version"],
            "from_cache": _STATE.get("from_cache", False)}


def _read_cache() -> Optional[dict]:
    try:
        if PROBE_CACHE.exists():
            return json.loads(PROBE_CACHE.read_text(encoding="utf-8"))
    except Exception:                                          # noqa: BLE001
        pass
    return None


def _write_cache(ok: bool, why: str, version: str, table=None) -> None:
    try:
        PROBE_CACHE.parent.mkdir(parents=True, exist_ok=True)
        PROBE_CACHE.write_text(json.dumps(
            {"ok": ok, "why": why, "version": version,
             "checked_at": _dt.datetime.now().isoformat(timespec="seconds"),
             "table": table or []}, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:                                          # noqa: BLE001
        pass


def probe(as_json: bool = False) -> int:
    """逐能力真跑，打印「能力 | ok/fail | 行数 | 耗时 | 错误」。必需项全绿才 exit 0。"""
    ver = cnequity_version()
    if not ver:
        print("[失败] cnequity 不可导入：请用 D:\\DEEPSEEK\\DSHQuant\\.venv\\Scripts\\python.exe 并确认已装 cnequity==0.12.0")
        _write_cache(False, "cnequity 不可导入", "")
        return 1
    rows = []
    for cap, required, why, fn in _PROBE_SPEC:
        t0 = time.time()
        _LAST_ERR.pop(cap, None)
        try:
            out = fn()
            n = 0
            if out is not None:
                try:
                    n = len(out)
                except TypeError:
                    n = 0
            ok = out is not None and n > 0
            note = "" if ok else ("返回 None／0 行；上游原因：%s" % _LAST_ERR.get(cap, "（无异常，返回空）"))
        except Exception as e:                                 # noqa: BLE001
            ok, n = False, 0
            note = "%s: %s" % (type(e).__name__, str(e)[:120])
        rows.append({"cap": cap, "ok": bool(ok), "rows": int(n),
                     "sec": round(time.time() - t0, 2), "required": bool(required),
                     "note": note, "what": why})
    if as_json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
    else:
        print("能力 | ok/fail | 行数 | 耗时 | 错误")
        for r in rows:
            print("%s | %s | %d | %.2fs | %s" % (r["cap"], "ok" if r["ok"] else "fail",
                                                 r["rows"], r["sec"], r["note"]))
        bad_req = [r["cap"] for r in rows if r["required"] and not r["ok"]]
        bad_opt = [r["cap"] for r in rows if not r["required"] and not r["ok"]]
        if bad_opt:
            print("[说明] 尽力项红：%s —— 多为深交所 WAF / 大商所 412，属上游风控面；"
                  "真因见上表「错误」列，不计入退出码。" % "、".join(bad_opt))
        print("[结果] cnequity=%s required_ok=%d/%d required_fail=%d best_effort_fail=%d"
              % (ver, sum(1 for r in rows if r["required"] and r["ok"]),
                 sum(1 for r in rows if r["required"]), len(bad_req), len(bad_opt)))
    bad_req = [r["cap"] for r in rows if r["required"] and not r["ok"]]
    _write_cache(not bad_req, "probe: required_fail=%s" % (bad_req or "无"), ver,
                 table=[{k: r[k] for k in ("cap", "ok", "rows", "sec", "required")} for r in rows])
    _STATE.update({"checked": True, "ok": not bad_req, "version": ver,
                   "why": "probe: required_fail=%s" % (bad_req or "无")})
    return 1 if bad_req else 0


def main() -> int:
    ap = argparse.ArgumentParser(description="CNEquity 官方源统一取数层（自检/状态）")
    ap.add_argument("--probe", action="store_true", help="逐能力真跑并打印 ok/行数/耗时/错误")
    ap.add_argument("--json", action="store_true", help="与 --probe 同用：输出 JSON")
    args = ap.parse_args()
    if args.probe:
        return probe(as_json=args.json)
    print("[状态] " + json.dumps(state(), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
