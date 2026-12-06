# -*- coding: utf-8 -*-
r"""data/datasource_bench.py — 数据下载「能力 × 效率」横评与自动择优。

■ 解决什么
  DSHQuant 现在有十来条取数通道（主源 bars.db / 数据源软件 110 源 / 通达信本地与 TQ 与
  TdxQuant / 东方财富 / 同花顺与远航版 / 大智慧 / 益盟 / 腾讯 / 新浪 / 自在量化 zzshare），
  但**没有一把共同的尺子**：`datafeed.py` 只按 EWMA 延迟排 5 个能力，
  `数据源软件` 只按 `adapter_chain` 的书写顺序降级，`provider_probe.py` 只测 3 个"提供方"。
  结果是「谁更快」这个问题在系统里没有单一答案，也无法自动切换。

  本模块给同一份数据能力（日线 / 分钟线 / 快照 / 日历 / 情绪 / 龙虎榜 / 板块 / 财务 …）
  让**多个源同时答卷**，统一量三件事：耗秒、行数、成败；再算 row/s 与相对得分，
  选出每能力的当前最优源，落 `logs/cache/datasource_bench.json`。

■ 与谁协作（每个候选都标注了"上游软件"与"归属族"）
  family = 主源 / 数据源软件 / 通达信 / 东方财富 / 同花顺 / 同花顺远航版 / 大智慧 / 益盟 / 腾讯 / 新浪 / 自在量化
  这样数据页上的对比表能直接回答"哪个软件/接口在这类数据上更快"。

■ 用法
  python -X utf8 -m data.datasource_bench --run                  # 跑全部能力
  python -X utf8 -m data.datasource_bench --run --caps daily_bar,quote
  python -X utf8 -m data.datasource_bench --show                 # 读上次结果
  python -X utf8 -m data.datasource_bench --best daily_bar       # 打印该能力择优
  python -X utf8 -m data.datasource_bench --run --with-ds-soft    # 连"数据源软件"入口一起比

■ 口径与诚实边界
  * 每个候选都在**独立线程 + 硬超时**里跑（超时记 status=timeout，不拖住整轮）。
  * 失败一律如实记录 error，**绝不拿别的源的数据顶替**。
  * 只测"能取到数据"这件事，不校验数值一致性 —— 一致性归 `data/check_consistency.py`。
  * 单次测量有抖动：`--repeat N` 取中位数可减轻（默认 1 次，追求速度）。
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

OUT = BASE / "logs" / "cache" / "datasource_bench.json"

# 能力中文名（数据页直接消费，避免前端再维护一张表）
CAP_CN: Dict[str, str] = {
    "daily_bar": "日线行情",
    "minute_bar": "分钟K线",
    "quote": "实时快照",
    "market_scan": "全市场扫描",
    "calendar": "交易日历",
    "static_basic": "基础信息",
    "sentiment": "情绪热度",
    "limit_review": "涨停复盘",
    "lhb": "龙虎榜",
    "sector": "板块数据",
    "hot": "热度榜单",
    "finance": "财务基本面",
    "trend": "分时走势",
}

# 默认探针标的（一只高流动性沪市票 + 一个交易日）
PROBE_CODE = "600519"
PROBE_TS = "600519.SH"
PROBE_DATE = None          # None → 运行时取最近交易日
PROBE_TIMEOUT = 40.0       # 单候选硬超时（秒）


# ════════════════════════════════════════════════════════════════════════
# 一、候选源登记
# ════════════════════════════════════════════════════════════════════════
# 每个候选：source_id / software（上游软件名）/ family（归属族）/ fn(ctx)->行数
# ctx 提供 code / ts_code / date / days / limit，避免每个 lambda 各自拼参。
_ZZ_CLIENT: Dict[str, Any] = {}


def _zz_client():
    """基准专用的 zzshare 客户端：**禁用响应缓存**。

    ★2026-12-06 修（方法论）：基准要回答"这条网络通道多快"。若命中 zzshare 自己的
      响应缓存，测到的是磁盘读取（0.002s）而不是网络（0.1~2s），会把 zzshare 误判成最快源，
      进而误导自动切换。故基准一律用 use_cache=False 的独立客户端。
    """
    if "c" not in _ZZ_CLIENT:
        from data import zzshare_source as ZZ  # noqa: PLC0415
        _ZZ_CLIENT["c"] = ZZ.ZzApi(use_cache=False)
    return _ZZ_CLIENT["c"]

def _catalog() -> List[Dict[str, Any]]:
    """构建候选表。全部惰性 import —— 任何一个桥接器坏了都不该让整张表崩掉。"""
    C: List[Dict[str, Any]] = []

    # ---------- 自在量化 zzshare（本仓移植层） ----------
    def _zz(cap: str):
        def fn(ctx: Dict[str, Any]) -> int:
            from data import zzshare_source as ZZ  # noqa: PLC0415
            kw: Dict[str, Any] = {}
            if cap == "daily_bar":
                kw = dict(ts_code=ctx["ts_code"], start_date=ctx["start"], end_date=ctx["date"])
            elif cap == "minute_bar":
                kw = dict(ts_code=ctx["ts_code"], trade_time=ctx["date"], freq="5min")
            elif cap == "quote":
                kw = dict(ts_code=ctx["ts_code"])
            elif cap == "market_scan":
                kw = dict(trade_date=ctx["date"], limit=6000)
            elif cap == "calendar":
                kw = dict(days=10)
            elif cap == "static_basic":
                kw = dict(exchange="ALL", fields="ts_code,name")
            elif cap == "sentiment":
                kw = dict(date1=ctx["date30"], date2=ctx["date"])
            elif cap == "limit_review":
                kw = dict(date1=ctx["date"])
            elif cap == "lhb":
                kw = dict(date1=ctx["date"])
            elif cap == "sector":
                kw = dict(plate_type=17, date1=ctx["date"], limit=20)
            elif cap == "hot":
                kw = dict(date1=ctx["date"], top_n=50)
            elif cap == "finance":
                kw = dict(date_value=ctx.get("quarter") or "2026-09-30")
            elif cap == "trend":
                kw = dict(code=ctx["code"], as_df=True)
            ep = {"daily_bar": "daily", "minute_bar": "stk_mins", "quote": "rt_k",
                  "market_scan": "daily", "calendar": "trade_days",
                  "static_basic": "stock_basic", "sentiment": "market_sentiment",
                  "limit_review": "uplimit_hot", "lhb": "lhb_list",
                  "sector": "plates_rank", "hot": "ths_hot_top",
                  "finance": "finance_valuation", "trend": "trend_minute"}[cap]
            df = _zz_client().frame(ep, **kw)
            return int(len(df))
        return fn

    for cap in CAP_CN:
        C.append({"source": "zzshare", "software": "自在量化 zzshare",
                  "family": "自在量化", "cap": cap, "fn": _zz(cap)})

    # ---------- 主源 / 通达信 ----------
    def tdx_local_bars(ctx):
        from data import sf_backtest as SF  # noqa: PLC0415
        v = SF.load_day(ctx["code"])
        # ★load_day 返回的是 dict[str, np.ndarray]，`if not v` 会触发
        #   "truth value of an array is ambiguous"，必须显式判 None。
        if v is None:
            raise RuntimeError("本地无 .day 文件")
        close = v.get("close")
        return int(len(close)) if close is not None else 0

    def tdx_tq_bars(ctx):
        from data import datafeed as DF  # noqa: PLC0415
        r = DF.a_tdx_tq_bars(ctx["code"], 30)
        return int(r.get("bars") or 0)

    def tdx_tq_quote(ctx):
        from data import datafeed as DF  # noqa: PLC0415
        r = DF.a_tdx_tq_quote([ctx["code"]])
        return int(r.get("rows") or 0)

    def tdxquant_bars(ctx):
        from data import tdxquant_source as TQ  # noqa: PLC0415
        if not TQ.available():
            raise RuntimeError("TdxQuant 不可用（客户端未运行或未登录）")
        df = TQ.daily_bars([ctx["ts_code"]], n=30, adjust="none")
        return int(len(df)) if df is not None else 0

    def tdxquant_quote(ctx):
        from data import tdxquant_source as TQ  # noqa: PLC0415
        if not TQ.available():
            raise RuntimeError("TdxQuant 不可用")
        df = TQ.snapshots([ctx["ts_code"]])
        return int(len(df)) if df is not None else 0

    def tdxquant_minute(ctx):
        from data import tdxquant_source as TQ  # noqa: PLC0415
        if not TQ.available():
            raise RuntimeError("TdxQuant 不可用")
        d = TQ.kline([ctx["ts_code"]], period="5m", count=48)
        if isinstance(d, dict):
            return int(sum(len(v) for v in d.values() if hasattr(v, "__len__")))
        return int(len(d)) if d is not None else 0

    def tdxquant_list(ctx):
        from data import tdxquant_source as TQ  # noqa: PLC0415
        if not TQ.available():
            raise RuntimeError("TdxQuant 不可用")
        return int(len(TQ.stock_list() or []))

    def tdxapi_daily(ctx):
        from data import tdxapi_source as TA  # noqa: PLC0415
        if not TA.available():
            raise RuntimeError("tdx-api 不可用")
        d = TA.daily(ctx["code"], n=30)
        return int(len(d or {}))

    def tdxapi_quote(ctx):
        from data import tdxapi_source as TA  # noqa: PLC0415
        if not TA.available():
            raise RuntimeError("tdx-api 不可用")
        return 1 if TA.quote5(ctx["code"]) else 0

    def tdxapi_minute(ctx):
        from data import tdxapi_source as TA  # noqa: PLC0415
        if not TA.available():
            raise RuntimeError("tdx-api 不可用")
        df = TA.minute(ctx["code"], period="minute5", limit=48)
        return int(len(df)) if df is not None else 0

    def tdxapi_calendar(ctx):
        from data import tdxapi_source as TA  # noqa: PLC0415
        if not TA.available():
            raise RuntimeError("tdx-api 不可用")
        return int(len(TA.workday_next(ctx["date"], 10) or []))

    C += [
        {"source": "tdx_local", "software": "通达信本地盘后(.day)", "family": "主源",
         "cap": "daily_bar", "fn": tdx_local_bars},
        {"source": "tdx_tq", "software": "通达信 TQ SDK", "family": "通达信",
         "cap": "daily_bar", "fn": tdx_tq_bars},
        {"source": "tdx_tq", "software": "通达信 TQ SDK", "family": "通达信",
         "cap": "quote", "fn": tdx_tq_quote},
        {"source": "tdxquant", "software": "通达信 TdxQuant", "family": "通达信",
         "cap": "daily_bar", "fn": tdxquant_bars},
        {"source": "tdxquant", "software": "通达信 TdxQuant", "family": "通达信",
         "cap": "quote", "fn": tdxquant_quote},
        {"source": "tdxquant", "software": "通达信 TdxQuant", "family": "通达信",
         "cap": "minute_bar", "fn": tdxquant_minute},
        {"source": "tdxquant", "software": "通达信 TdxQuant", "family": "通达信",
         "cap": "static_basic", "fn": tdxquant_list},
        {"source": "tdxapi", "software": "通达信 tdx-api(Go)", "family": "通达信",
         "cap": "daily_bar", "fn": tdxapi_daily},
        {"source": "tdxapi", "software": "通达信 tdx-api(Go)", "family": "通达信",
         "cap": "quote", "fn": tdxapi_quote},
        {"source": "tdxapi", "software": "通达信 tdx-api(Go)", "family": "通达信",
         "cap": "minute_bar", "fn": tdxapi_minute},
        {"source": "tdxapi", "software": "通达信 tdx-api(Go)", "family": "通达信",
         "cap": "calendar", "fn": tdxapi_calendar},
    ]

    # ---------- 东方财富 ----------
    def _em_guard(E):
        """东财在 WAF 短路期内会返回 None（不抛异常）。
        直接当 0 行会被评估成 `empty`（“接口正常但没数据”）—— 这是错的。
        这里把它转成带原因的异常，评估会归到 `blocked`。"""
        bh = E.blocked_hosts() or {}
        if bh:
            raise RuntimeError("上游 WAF 断连（主机短路中：" +
                               ", ".join(f"{h} {v:.0f}s" for h, v in bh.items()) + "）")

    def em_kline(ctx):
        from data import eastmoney_source as E  # noqa: PLC0415
        df = E.kline(ctx["code"], count=30)
        if df is None:
            _em_guard(E)
        return int(len(df)) if df is not None else 0

    def em_quotes(ctx):
        from data import eastmoney_source as E  # noqa: PLC0415
        df = E.quotes([ctx["code"]])
        if df is None:
            _em_guard(E)
        return int(len(df)) if df is not None else 0

    def em_snapshot(ctx):
        from data import datafeed as DF  # noqa: PLC0415
        r = DF.a_em_snapshot(200)
        return int(r.get("rows") or 0)

    def em_quote_ds(ctx):
        from data import datafeed as DF  # noqa: PLC0415
        r = DF.a_em_quote([ctx["code"]])
        return int(r.get("rows") or 0)

    C += [
        {"source": "eastmoney", "software": "东方财富(eastmoney_source)", "family": "东方财富",
         "cap": "daily_bar", "fn": em_kline},
        {"source": "eastmoney", "software": "东方财富(eastmoney_source)", "family": "东方财富",
         "cap": "quote", "fn": em_quotes},
        {"source": "em_rest", "software": "东方财富(桥接快照)", "family": "东方财富",
         "cap": "quote", "fn": em_quote_ds},
        {"source": "em_rest", "software": "东方财富(桥接快照)", "family": "东方财富",
         "cap": "market_scan", "fn": em_snapshot},
    ]

    # ---------- 同花顺 / 远航版 ----------
    def ths_bars(ctx):
        from data import datafeed as DF  # noqa: PLC0415
        r = DF.a_ths_bars(ctx["code"], 30)
        return int(r.get("rows") or 0)

    def ths_quote(ctx):
        from data import datafeed as DF  # noqa: PLC0415
        r = DF.a_ths_quote([ctx["code"]])
        return int(r.get("rows") or 0)

    def ths_snapshot(ctx):
        from data import datafeed as DF  # noqa: PLC0415
        r = DF.a_ths_snapshot(200)
        return int(r.get("rows") or 0)

    def ths_yh_blocks(ctx):
        from data import datafeed as DF  # noqa: PLC0415
        r = DF.a_ths_yh_blocks(50)
        return int(r.get("rows") or 0)

    C += [
        {"source": "ths_rest", "software": "同花顺金融数据服务", "family": "同花顺",
         "cap": "daily_bar", "fn": ths_bars},
        {"source": "ths_rest", "software": "同花顺金融数据服务", "family": "同花顺",
         "cap": "quote", "fn": ths_quote},
        {"source": "ths_rest", "software": "同花顺金融数据服务", "family": "同花顺",
         "cap": "market_scan", "fn": ths_snapshot},
        {"source": "ths_yh", "software": "同花顺远航版(本地 RPC)", "family": "同花顺远航版",
         "cap": "sector", "fn": ths_yh_blocks},
    ]

    # ---------- 大智慧 / 益盟 ----------
    def dzh_master(ctx):
        from data import datafeed as DF  # noqa: PLC0415
        r = DF.a_dzh_master(200)
        return int(r.get("rows") or 0)

    def dzh_blocks(ctx):
        from data import dzh_bridge as D  # noqa: PLC0415
        r = D.block_names(50)
        return int(r.get("rows") or 0)

    def ym_groups(ctx):
        from data import ym_bridge as Y  # noqa: PLC0415
        r = Y.groups(30)
        return int(r.get("rows") or 0)

    C += [
        {"source": "dzh_local", "software": "大智慧(本地 cpxx/Block)", "family": "大智慧",
         "cap": "static_basic", "fn": dzh_master},
        {"source": "dzh_local", "software": "大智慧(本地 cpxx/Block)", "family": "大智慧",
         "cap": "sector", "fn": dzh_blocks},
        {"source": "ym_local", "software": "益盟操盘手(本地 .BLK)", "family": "益盟",
         "cap": "sector", "fn": ym_groups},
    ]

    # ---------- 腾讯 / 新浪（DSHQuant 既有兜底通道） ----------
    def tx_bars(ctx):
        from data import datafeed as DF  # noqa: PLC0415
        r = DF.a_tx_bars(ctx["code"], 30)
        return int(r.get("bars") or 0)

    def tx_quote(ctx):
        from data import datafeed as DF  # noqa: PLC0415
        r = DF.a_tx_quote([ctx["code"]])
        return int(r.get("rows") or 0)

    def sina_quote(ctx):
        from data import datafeed as DF  # noqa: PLC0415
        r = DF.a_sina_quote([ctx["code"]])
        return int(r.get("rows") or 0)

    def tx_trend(ctx):
        from data import datafeed as DF  # noqa: PLC0415
        r = DF.a_tx_trend(ctx["code"], 5)
        return int(r.get("rows") or 0)

    C += [
        {"source": "tx_trend", "software": "腾讯财经(分时)", "family": "腾讯",
         "cap": "trend", "fn": tx_trend},
        {"source": "tx_bars", "software": "腾讯财经(日K)", "family": "腾讯",
         "cap": "daily_bar", "fn": tx_bars},
        {"source": "tx_quote", "software": "腾讯财经(快照)", "family": "腾讯",
         "cap": "quote", "fn": tx_quote},
        {"source": "sina_quote", "software": "新浪财经(快照)", "family": "新浪",
         "cap": "quote", "fn": sina_quote},
    ]

    # ---------- 数据源软件（跨仓统一入口，默认关闭：会与本仓取数抢单会话锁） ----------
    if WITH_DS_SOFT:
        def ds_soft(cap_name: str):
            def fn(ctx: Dict[str, Any]) -> int:
                import subprocess  # noqa: PLC0415
                root = Path(r"D:\DEEPSEEK\数据源软件")
                py = sys.executable
                p = subprocess.run([py, "-X", "utf8", "-m", "datasource", "fetch", cap_name],
                                   cwd=str(root), capture_output=True, text=True,
                                   encoding="utf-8", errors="replace", timeout=120)
                if p.returncode != 0:
                    raise RuntimeError((p.stderr or p.stdout or "")[-200:])
                tail = (p.stdout or "").strip().splitlines()
                for line in reversed(tail):
                    if "rows" in line.lower():
                        import re  # noqa: PLC0415
                        m = re.search(r"rows[=: ]+(\d+)", line, re.I)
                        if m:
                            return int(m.group(1))
                return 1 if tail else 0
            return fn
        for cap in ("daily_bar", "minute_bar", "lhb", "sector", "finance"):
            C.append({"source": "ds_soft", "software": "数据源软件(110源统一入口)",
                      "family": "数据源软件", "cap": cap, "fn": ds_soft(cap)})
    return C


WITH_DS_SOFT = False


# ════════════════════════════════════════════════════════════════════════
# 二、执行
# ════════════════════════════════════════════════════════════════════════
def _ctx(date: Optional[str] = None) -> Dict[str, Any]:
    d = date or PROBE_DATE or _last_trade_date()
    try:
        dt = datetime.strptime(d, "%Y-%m-%d")
    except ValueError:
        dt = datetime.strptime(d, "%Y%m%d")
    q = ["03-31", "06-30", "09-30", "12-31"]
    for suffix in reversed(q):
        try:
            cand = datetime(dt.year, int(suffix[:2]), int(suffix[3:]))
        except ValueError:
            continue
        if cand <= dt:
            quarter = cand.strftime("%Y-%m-%d")
            break
    else:
        quarter = f"{dt.year - 1}-12-31"
    return {"code": PROBE_CODE, "ts_code": PROBE_TS, "date": dt.strftime("%Y-%m-%d"),
            "start": (dt - timedelta(days=45)).strftime("%Y-%m-%d"),
            "date30": (dt - timedelta(days=30)).strftime("%Y-%m-%d"),
            "days": 30, "limit": 200, "quarter": quarter}


def _last_trade_date() -> str:
    """最近一个交易日：优先 zzshare 日历，退化为今天（工作日）。"""
    try:
        from data import zzshare_source as ZZ  # noqa: PLC0415
        days = ZZ.api().call("trade_days", days=3)
        if isinstance(days, list) and days:
            return str(days[-1])
        if isinstance(days, dict):
            for k in ("list", "days", "items"):
                if isinstance(days.get(k), list) and days[k]:
                    return str(days[k][-1])
    except Exception:                                     # noqa: BLE001
        pass
    d = datetime.now()
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d.strftime("%Y-%m-%d")


# 失败细分（2026-12-06）：把"上游封了/本机没开"从"代码坏了"里分出来。
#   blocked  = 上游 WAF/网关断连（例：东财 push2 对本机 IP）
#   disabled = 配置未启用或服务未安装（例：tdxapi 默认 enabled:false 且无网关）
#   fail     = 真异常（应当有人看）
_STATUS_RULES = (
    # 限流要排在最前：z zshare 的429文案里同时含"封禁/限流"与"WAF"类字眼，
    # 先命中限流才不会被误标成 blocked。
    ("rate_limited", ("限流", "429", "封禁", "Rate limit", "冷却")),
    ("blocked", ("RemoteDisconnected", "Remote end closed", "ConnectionReset", "10054",
                 "Connection aborted", "WAF", "403 Forbidden")),
    ("disabled", ("\u4e0d\u53ef\u7528", "\u672a\u542f\u7528", "\u672a\u542f\u52a8",
                  "not running", "disabled", "enabled:false", "\u672a\u5b89\u88c5")),
)

# 给"看起来像 0 行/失败"的候选加一句人话，避免误读成移植缺陷
_NOTES = {
    ("eastmoney", "daily_bar"): "push2his 被本机 IP 的 WAF 断连（2026-12-06 实测 6 种变体全断；"
                                "datacenter-web 通道正常）→ 东财请走 em_rest/datacenter 通道",
    ("eastmoney", "quote"): "push2 被本机 IP 的 WAF 断连 → 东财请走 em_rest 通道",
    ("tdxapi", "*"): "配置未启用 + 网关未安装（属配置/环境，非代码缺陷）。"
                     "逐项体检：python -X utf8 -m data.tdxapi_source --preflight",
    ("ym_local", "*"): "益盟 .BLK 只提供板块清单（内部编码非股票代码），本就没有行情能力",
    ("dzh_local", "sector"): "大智慧板块名表条目数为 0 时算空响应",
}


def _status_of(err: str) -> str:
    low = str(err or "")
    for name, keys in _STATUS_RULES:
        if any(k in low for k in keys):
            return name
    return "fail"


def _notes_for(source: str, cap: str) -> str:
    return _NOTES.get((source, cap)) or _NOTES.get((source, "*")) or ""


def _time_one(fn: Callable[[Dict[str, Any]], int], ctx: Dict[str, Any],
              timeout: float) -> Dict[str, Any]:
    """在独立线程里跑一次，硬超时。返回 {ok, seconds, rows, status, error}。"""
    t0 = time.time()
    ex = ThreadPoolExecutor(max_workers=1)
    fut = ex.submit(fn, ctx)
    try:
        rows = fut.result(timeout=timeout)
        rows = int(rows or 0)
        # ★ok 的口径 = "这个源在本能力上真的供得出数据"（传输成功 且 行数>0）。
        #   0 行不算可用：本模块回答的是"谁更能供货"，不是"谁连得上"。
        #   传输是否成功另存 transport_ok，避免把"接口正常但今天没数据"误读成故障。
        return {"ok": rows > 0, "transport_ok": True,
                "seconds": round(time.time() - t0, 3), "rows": rows,
                "status": "ok" if rows else "empty", "error": ""}
    except TimeoutError:
        return {"ok": False, "transport_ok": False, "seconds": round(time.time() - t0, 3),
                "rows": 0, "status": "timeout", "error": f"超过 {timeout:.0f}s 未返回"}
    except Exception as exc:                              # noqa: BLE001
        _err = f"{type(exc).__name__}: {str(exc)[:180]}"
        return {"ok": False, "transport_ok": False, "seconds": round(time.time() - t0, 3),
                "rows": 0, "status": _status_of(_err), "error": _err}
    finally:
        ex.shutdown(wait=False)


def run(caps: Optional[List[str]] = None, date: Optional[str] = None,
        repeat: int = 1, timeout: float = PROBE_TIMEOUT, save: bool = True) -> Dict[str, Any]:
    """跑一轮横评：每个 (能力, 源) 各测 repeat 次，取中位数耗时。"""
    ctx = _ctx(date)
    want = caps or list(CAP_CN.keys())
    catalog = _catalog()
    by_cap: Dict[str, List[Dict[str, Any]]] = {}
    for item in catalog:
        if item["cap"] in want:
            by_cap.setdefault(item["cap"], []).append(item)

    rows: List[Dict[str, Any]] = []
    for cap in want:
        cands = by_cap.get(cap) or []
        results: List[Dict[str, Any]] = []
        for item in cands:
            secs: List[float] = []
            last: Dict[str, Any] = {}
            for _ in range(max(1, int(repeat))):
                last = _time_one(item["fn"], ctx, timeout)
                if last["ok"]:
                    secs.append(float(last["seconds"]))
                else:
                    break
            seconds = round(statistics.median(secs), 3) if secs else last.get("seconds", 0.0)
            # ★2026-12-06 C3：记录离散度。一次抖动不该决定"谁最快"。
            mn = round(min(secs), 3) if secs else seconds
            mx = round(max(secs), 3) if secs else seconds
            # ★2026-12-07：相对倍数 + 绝对差值双条件。
            #   只比倍数会误伤本地库读取（0.004s vs 0.010s 就是 2.5 倍，但那是噪声）。
            unstable = bool(len(secs) >= 2 and mn > 0
                            and (mx / mn) > 2.0 and (mx - mn) > 0.05)
            results.append({
                "source": item["source"], "software": item["software"],
                "family": item["family"], "ok": bool(last.get("ok")),
                "transport_ok": bool(last.get("transport_ok")),
                "seconds": seconds,
                "seconds_min": mn, "seconds_max": mx,
                "runs": len(secs), "unstable": unstable,
                "rows": int(last.get("rows") or 0),
                "status": last.get("status") or ("ok" if last.get("ok") else "fail"),
                "error": last.get("error") or "",
                "notes": _notes_for(item["source"], cap),
            })
        ok_rows = [r for r in results if r["ok"] and r["seconds"] > 0 and r["rows"] > 0]
        fastest = min((r["seconds"] for r in ok_rows), default=0.0)
        for r in results:
            r["rows_per_sec"] = round(r["rows"] / r["seconds"], 1) if (r["ok"] and r["seconds"]) else 0.0
            r["score"] = round(fastest / r["seconds"], 3) if (fastest and r["ok"] and r["seconds"]) else 0.0
        # ★C3：优先在**稳定**候选里择优；全都不稳才退化为最快者，并在 stability 里说明。
        stable_rows = [r for r in ok_rows if not r.get("unstable")]
        pool = stable_rows or ok_rows
        winner = min(pool, key=lambda x: x["seconds"])["source"] if pool else ""
        stability = ""
        if ok_rows:
            n_un = sum(1 for r in ok_rows if r.get("unstable"))
            if not stable_rows:
                stability = "全部候选波动 >2 倍，winner 仅供参考（建议加大 --repeat）"
            elif n_un:
                stability = f"{n_un}/{len(ok_rows)} 个候选波动 >2 倍，已排除在择优之外"
            elif max((r.get("runs") or 1) for r in ok_rows) < 2:
                stability = "单次取样（--repeat 1），耗时未做稳定性校验"
        results.sort(key=lambda x: (0 if x["ok"] else 1, x["seconds"] or 9e9))
        # ★覆盖率警告（2026-12-06 实测踩到）：同一能力下各源的**返回行数可能差一个量级** ——
        #   market_scan 上同花顺单页 200 行 vs zzshare 全市场 5582 行（1.84s）；
        #   静态信息上大智慧 12 行 vs TdxQuant 5585 行。此时"谁快"没有意义，
        #   必须把行数摊开给使用者看，否则会得出"200 行的源比 5582 行的源高效 25 倍"的假结论。
        row_ns = [r["rows"] for r in results if r["ok"] and r["rows"] > 0]
        caveat = ""
        if len(row_ns) >= 2 and min(row_ns) > 0 and max(row_ns) / min(row_ns) >= 5:
            caveat = (f"覆盖率不一致：各源返回 {min(row_ns)}–{max(row_ns)} 行，"
                      f"耗时不可直接横比（请结合 rows 与 rows_per_sec 看）")
        rows.append({"cap": cap, "cn": CAP_CN.get(cap, cap), "winner": winner,
                     "caveat": caveat, "stability": stability, "candidates": results})
        n_ok = len(ok_rows)
        print(f"[bench] {cap:14s} 候选 {len(results):2d} 可用 {n_ok:2d} 择优 {winner or '-'}",
              file=sys.stderr)

    # 汇总：每个源命中几个能力、平均耗时、夺冠次数
    agg: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        for c in row["candidates"]:
            a = agg.setdefault(c["source"], {"source": c["source"], "software": c["software"],
                                             "family": c["family"], "caps_total": 0,
                                             "caps_ok": 0, "seconds": [], "wins": 0})
            a["caps_total"] += 1
            if c["ok"]:
                a["caps_ok"] += 1
                a["seconds"].append(c["seconds"])
            if row["winner"] == c["source"]:
                a["wins"] += 1
    summary = []
    for a in agg.values():
        secs = a.pop("seconds")
        a["avg_seconds"] = round(sum(secs) / len(secs), 3) if secs else None
        summary.append(a)
    summary.sort(key=lambda x: (-x["wins"], x["avg_seconds"] or 9e9))

    payload = {"ok": True, "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
               "repeat": max(1, int(repeat)),
               "probe": ctx, "repeat": repeat, "timeout": timeout,
               "caps": list(want), "rows": rows, "summary": summary}
    if save:
        try:
            OUT.parent.mkdir(parents=True, exist_ok=True)
            # ★同上：一次"零可用候选"的跑批不该覆盖上一份有意义的基准。
            n_usable = sum(1 for r in rows for c in r["candidates"] if c.get("ok"))
            if n_usable == 0 and rows:
                degraded = OUT.with_suffix(".degraded.json")
                payload["degraded"] = "零可用候选，未覆盖主基准（保留上次结果）"
                degraded.write_text(json.dumps(payload, ensure_ascii=False, indent=1),
                                    encoding="utf-8")
            else:
                OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=1),
                               encoding="utf-8")
        except Exception as exc:                          # noqa: BLE001
            payload["save_error"] = str(exc)
    return payload


# ════════════════════════════════════════════════════════════════════════
# 三、供调度器消费（自动切换）
# ════════════════════════════════════════════════════════════════════════
def load(max_age_min: float = 0) -> Dict[str, Any]:
    """读上次基准结果；max_age_min>0 时过期视为不可用。"""
    try:
        data = json.loads(OUT.read_text(encoding="utf-8"))
    except Exception:                                     # noqa: BLE001
        return {"ok": False, "rows": [], "error": "尚未运行效率基准"}
    if max_age_min and data.get("ts"):
        try:
            age = (datetime.now() - datetime.strptime(data["ts"], "%Y-%m-%d %H:%M:%S")).total_seconds() / 60
            data["age_minutes"] = round(age, 1)
            if age > max_age_min:
                data["stale"] = True
        except Exception:                                 # noqa: BLE001
            pass
    return data


def best_source(cap: str, max_age_min: float = 720) -> str:
    """该能力的当前最优源（基准过期则返回空串，让调用方退回原有排序）。"""
    d = load(max_age_min=max_age_min)
    if d.get("stale"):
        return ""
    for row in d.get("rows") or []:
        if row.get("cap") == cap:
            return str(row.get("winner") or "")
    return ""


def order_for(cap: str, max_age_min: float = 720) -> List[str]:
    """该能力下按实测耗时排好的源顺序（只含本轮成功的源）。"""
    d = load(max_age_min=max_age_min)
    if d.get("stale"):
        return []
    for row in d.get("rows") or []:
        if row.get("cap") == cap:
            return [c["source"] for c in row.get("candidates") or [] if c.get("ok")]
    return []


def main(argv: Optional[List[str]] = None) -> int:
    global WITH_DS_SOFT
    ap = argparse.ArgumentParser(description="多源数据下载效率横评与自动择优")
    ap.add_argument("--run", action="store_true", help="跑一轮横评")
    ap.add_argument("--show", action="store_true", help="显示上次结果")
    ap.add_argument("--best", default="", help="打印该能力的择优源")
    ap.add_argument("--caps", default="", help="逗号分隔的能力名")
    ap.add_argument("--date", default="", help="探针交易日 YYYY-MM-DD")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--timeout", type=float, default=PROBE_TIMEOUT)
    ap.add_argument("--with-ds-soft", action="store_true", help="把数据源软件入口也纳入对比")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    WITH_DS_SOFT = bool(a.with_ds_soft)

    if a.run:
        caps = [x.strip() for x in a.caps.split(",") if x.strip()] or None
        out = run(caps=caps, date=a.date or None, repeat=a.repeat, timeout=a.timeout)
    elif a.show:
        out = load()
    elif a.best:
        d = load()
        out = {"ok": True, "cap": a.best, "best": best_source(a.best),
               "order": order_for(a.best), "ts": d.get("ts")}
    else:
        out = {"ok": False, "error": "需要 --run / --show / --best"}
    print(json.dumps(out, ensure_ascii=False) if a.json
          else json.dumps(out, ensure_ascii=False, indent=1))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
