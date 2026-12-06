# -*- coding: utf-8 -*-
r"""data/unified_download.py — 统一数据下载层（跨 datafeed / zzshare / 数据源软件 的一层门面）

■ 解决什么
  本轮之前，DSHQuant 的取数有**两套互不相通的命名空间**：
    · `data/datafeed.py`    只认 8 个能力（bars/quote/snapshot/master/universe/calendar/minute/sentiment），
                            源是 tdx_local / tdx_tq / ths_rest / em_rest / tx / sina / dzh_local / zz
    · `data/zzshare_source.py` 有 17 个能力（多出 lhb / limit_review / sector / hot / topic /
                            trend / finance / ths_board / movement / uplimit_mv / report / static_basic）
  于是"我要龙虎榜"这种请求，调用方必须**知道 zzshare 存在**并自己拼参数 —— 这不是统一层，
  只是又多了一个入口。本模块把两套收敛成**一套能力名 + 一个函数**：

      download("lhb", date="2026-12-04")

  路由规则（按顺序求值，**唯一的排序依据是实测耗时**）：
    1. `logs/cache/datasource_bench.json` 里该能力的候选排序（12 小时内有效）；
    2. 逐层尝试：能服务该能力的层按基准位次依次尝试，成功即返回；
    3. 全部失败 → 返回 `ok=False` + 逐次尝试的 `attempts[]`（**绝不返回假数据**）。

■ 与三者的关系（一句话）
  * `datafeed` / `zzshare_source` = **执行层**，各自有自己的源与契约；
  * `datasource_bench` = **尺子**，只产"谁更快"；
  * 本模块 = **门面**，只做能力名归一、参数翻译、按尺子排序、失败降级、尝试留痕。
  它不实现任何取数逻辑，因此不会出现第三份口径。

■ 用法
  python -X utf8 -m data.unified_download --matrix
  python -X utf8 -m data.unified_download --caps
  python -X utf8 -m data.unified_download --get lhb --date 2026-12-04 --json
  python -X utf8 -m data.unified_download --get daily_bar --code 600519 --days 60

  from data.unified_download import download, capabilities
  r = download("limit_review", date="2026-12-04")
  if r["ok"]:
      print(r["source"], r["rows"], r["seconds"], r["route"])
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

LOG = BASE / "logs" / "cache" / "unified_download.jsonl"

# ── 统一能力名 → 各层的能力名（None = 该层不服务这个能力）
# ★这张表是本模块的**唯一真源**：加一个能力只改这里，不改任何分支逻辑。
ROUTES: Dict[str, Dict[str, Optional[str]]] = {
    "daily_bar":     {"datafeed": "bars",      "zzshare": "daily_bar"},
    "minute_bar":    {"datafeed": "minute",    "zzshare": "minute_bar"},
    "quote":         {"datafeed": "quote",     "zzshare": "quote"},
    # ★market_scan 在 zzshare 侧**没有同名能力**，它是 daily 端点的"全市场单日"用法
    #   （trade_date + limit）。这里必须写 daily_bar，并靠 _kw_zz 里的 EP_ALIAS 与
    #   参数分支把它翻成 trade_date —— 早期误写成 "market_scan" 会静默返回
    #   "未知能力 market_scan"（被 K1 断言抓出）。
    "market_scan":   {"datafeed": "snapshot",  "zzshare": "daily_bar"},
    "calendar":      {"datafeed": "calendar",  "zzshare": "calendar"},
    "sentiment":     {"datafeed": "sentiment", "zzshare": "sentiment"},
    "static_basic":  {"datafeed": None,        "zzshare": "static_basic"},
    # ★2026-12-06：trend 首选 datafeed 的腾讯分时（零鉴权），zzshare 夹在后面兜底
    "trend":         {"datafeed": "trend",     "zzshare": "trend"},
    "limit_review":  {"datafeed": None,        "zzshare": "limit_review"},
    "lhb":           {"datafeed": None,        "zzshare": "lhb"},
    "sector":        {"datafeed": None,        "zzshare": "sector"},
    "ths_board":     {"datafeed": None,        "zzshare": "ths_board"},
    "hot":           {"datafeed": None,        "zzshare": "hot"},
    "topic":         {"datafeed": None,        "zzshare": "topic"},
    "movement":      {"datafeed": None,        "zzshare": "movement"},
    "uplimit_mv":    {"datafeed": None,        "zzshare": "uplimit_mv"},
    "report":        {"datafeed": None,        "zzshare": "report"},
    "finance":       {"datafeed": None,        "zzshare": "finance"},
}

CAP_CN: Dict[str, str] = {
    "daily_bar": "日线行情", "minute_bar": "分钟K线", "quote": "实时快照",
    "market_scan": "全市场扫描", "calendar": "交易日历", "sentiment": "情绪热度",
    "static_basic": "基础信息", "trend": "分时走势", "limit_review": "涨停复盘",
    "lhb": "龙虎榜", "sector": "板块数据", "ths_board": "同花顺板块",
    "hot": "热度榜单", "topic": "题材库", "movement": "异动监管",
    "uplimit_mv": "涨停市值", "report": "AI日报", "finance": "财务基本面",
}


# ════════════════════════════════════════════════════════════════════════
# 一、参数翻译：调用方只写一套 canonical 参数，各层各自取用
# ════════════════════════════════════════════════════════════════════════
CANON = ("code", "codes", "days", "date", "date1", "date2", "limit", "freq",
         "plate_type", "plate_code", "kind", "level", "tid", "model", "table",
         "date_value", "ts_code", "start_date", "end_date", "top_n", "index", "st")


def _last_quarter() -> str:
    """最近一个已过的季末（YYYY-MM-DD），给财务接口做默认报告期。"""
    today = datetime.now()
    for m, d in ((12, 31), (9, 30), (6, 30), (3, 31)):
        try:
            cand = datetime(today.year, m, d)
        except ValueError:
            continue
        if cand <= today:
            return cand.strftime("%Y-%m-%d")
    return f"{today.year - 1}-12-31"


def _rng(days: int, end: Optional[str] = None):
    """days → (start_date, end_date)，格式 YYYY-MM-DD。"""
    try:
        e = datetime.strptime(end, "%Y-%m-%d") if end else datetime.now()
    except ValueError:
        e = datetime.strptime(str(end).replace("/", "-"), "%Y-%m-%d")
    s = e - timedelta(days=max(1, int(days or 30)))
    return s.strftime("%Y-%m-%d"), e.strftime("%Y-%m-%d")


def _kw_zz(cap: str, kw: Dict[str, Any]) -> Dict[str, Any]:
    """canonical → zzshare 参数名。

    ★末尾按 `ZZ.SPEC[该能力默认接口]["params"]` 做一次**白名单裁剪**：
      统一层不该把调用方的 `code`/`days` 这类中性名透给上游（那是 datafeed 的词汇），
      否则会变成后端无法识别的 query 参数。裁剪只在本层做，
      `zzshare_source.call()` 本身仍然"额外参数全部透传"（那是为了与官方 SDK 对齐）。
    """
    from data import zzshare_source as ZZ  # noqa: PLC0415
    out: Dict[str, Any] = {}
    # market_scan = daily 端点的"全市场单日"用法（不带 ts_code，走 trade_date 分支）
    if cap == "market_scan":
        d = str(kw.get("date") or kw.get("trade_date") or "").replace("-", "")
        if d:
            out["trade_date"] = d
        if kw.get("limit"):
            out["limit"] = int(kw["limit"])
        return out
    # ★结构性必填参数的默认值：这些不是"用户可省略的选项"，而是端点的**路径/骨架参数**
    #   （板块类型、行业/概念选择、财务报告期）。不给就会在本地直接抛参数错，
    #   0.002 秒失败 —— 实测 sector 走统一层时就是这样被挡下的。
    if cap == "sector" and not kw.get("plate_type"):
        kw = {**kw, "plate_type": 17}          # 17=题材（DSHQuant 侧最常用）
    if cap == "ths_board" and not kw.get("kind"):
        kw = {**kw, "kind": "industry"}
    if cap == "finance" and not kw.get("date_value"):
        kw = {**kw, "date_value": _last_quarter()}
    code = kw.get("code") or kw.get("ts_code")
    if code:
        out["ts_code"] = ZZ.to_ts_code(str(code))
    if cap in ("daily_bar", "minute_bar"):
        if cap == "daily_bar":
            s, e = _rng(int(kw.get("days") or 60), kw.get("date") or kw.get("end_date"))
            out["start_date"] = kw.get("start_date") or s.replace("-", "")
            out["end_date"] = kw.get("end_date") or e.replace("-", "")
            if kw.get("adj"):
                out["adj"] = kw["adj"]
        else:
            tt = kw.get("date") or kw.get("trade_time")
            if tt:
                out["trade_time"] = tt
            out["freq"] = kw.get("freq") or "5min"
    for key in ("date1", "date2", "plate_type", "plate_code", "kind", "level", "tid",
                "model", "table", "date_value", "top_n", "index", "st"):
        if kw.get(key) is not None:
            out[key] = kw[key]
    if kw.get("limit") is not None:
        out["limit"] = kw["limit"]
    # ★2026-12-06（实测抓到的翻译缺陷）：统一层用中性名 `date`，但不少端点只认 `date1`
    #   或 `date`。修前 lhb_list 因此拿不到 date1 → 查成"最近交易日"→ 当天无数据 → 被
    #   误判为失败（实测 lhb 走统一层 ok=False，而直接带 date1 调用有 76 行）。
    #   这里按目标端点的参数表补齐，而不是猜。
    ep0 = ZZ.CAPS.get(cap, [None])[0]
    pset = set((ZZ.SPEC.get(ep0) or {}).get("params") or [])
    d = kw.get("date") or kw.get("trade_date")
    if d:
        d = str(d)
        if "date1" in pset and "date1" not in out:
            out["date1"] = d
        if "date2" in pset and "date2" not in out:
            out["date2"] = d
        if "date" in pset and "date" not in out:
            out["date"] = d
        if "trade_date" in pset and "trade_date" not in out:
            out["trade_date"] = d.replace("-", "")
    # 白名单裁剪
    ep = ep0
    allowed = set((ZZ.SPEC.get(ep) or {}).get("params") or [])
    if not allowed:
        return out
    # ★2026-12-06：有的端点要 6 位 `code`（trend_minute），有的要 `ts_code`（daily）。
    #   统一层一律先算 ts_code，再按目标端点的参数表回退成 code —— 修前 trend 走统一层
    #   会在本地 0.001s 抛"缺少 code"，看起来像接口不可用。
    if "ts_code" in out and "ts_code" not in allowed and "code" in allowed:
        out["code"] = ZZ.bare_code(out.pop("ts_code"))
    return {k: v for k, v in out.items() if k in allowed and v is not None and v != ""}


def _kw_ds(cap: str, kw: Dict[str, Any]) -> Dict[str, Any]:
    """canonical → datafeed 参数名（datafeed 只认 code/codes/days/limit/freq 等少数几个）。"""
    out: Dict[str, Any] = {}
    if kw.get("code"):
        out["code"] = str(kw["code"])[-6:]
    if kw.get("codes"):
        out["codes"] = [str(c)[-6:] for c in kw["codes"]]
    if kw.get("days"):
        out["days"] = int(kw["days"])
    if kw.get("limit"):
        out["limit"] = int(kw["limit"])
    if kw.get("freq"):
        out["freq"] = kw["freq"]
    if kw.get("date"):
        out["day"] = kw["date"]
    if kw.get("date1"):
        out["date1"] = kw["date1"]
    if kw.get("date2"):
        out["date2"] = kw["date2"]
    return out


# ════════════════════════════════════════════════════════════════════════
# 二、路由（基准驱动）
# ════════════════════════════════════════════════════════════════════════
def _bench_order(cap: str) -> List[str]:
    """该能力的实测耗时排序（源 id 列表）；无基准/过期则返回空。"""
    try:
        from data.datasource_bench import order_for  # noqa: PLC0415
        return order_for(cap, max_age_min=720)
    except Exception:                                     # noqa: BLE001
        return []


def _plan(cap: str) -> List[str]:
    """返回层的尝试顺序。

    ★为什么要基准参与"选层"：同一能力两层都能服务时（如 daily_bar / quote / calendar），
      基准里的 `winner` 落在哪一层，就先走哪一层 —— 否则会出现"基准说同花顺最快，
      但统一层固定先跑 datafeed 的本地盘后"这种自相矛盾。
    ★基准缺失时不猜：默认 datafeed 优先（它有成熟的多源降级），zzshare 兜底。
    ★注意层名与源名不同：基准里的 `tdx_local` / `ths_rest` / `zzshare` 是**源**，
      这里要映射到**层**：zzshare 源 → zzshare 层，其余 → datafeed 层。
    """
    route = ROUTES.get(cap) or {}
    layers = [x for x in ("datafeed", "zzshare") if route.get(x)]
    order = _bench_order(cap)
    if order:
        first = order[0]
        want = "zzshare" if first == "zzshare" else "datafeed"
        if want in layers:
            layers.remove(want)
            layers.insert(0, want)
    return layers


def download(cap: str, **kw) -> Dict[str, Any]:
    """统一取数入口。返回 {ok, cap, layer, source, rows, seconds, route, attempts[], error?}。

    ★**永不抛异常**：失败返回 ok=False + attempts，让调用方决定要不要换策略。
    ★**绝不编数据**：任一层返回 0 行时算"该次未成"，继续试下一层；全空则 ok=False 且注明 empty。
    """
    t_all = time.time()
    if cap not in ROUTES:
        return {"ok": False, "cap": cap, "error": f"未知能力 {cap}（可选：{', '.join(sorted(ROUTES))}）",
                "attempts": [], "seconds": 0.0}
    kw = {k: v for k, v in kw.items() if k in CANON or k in ("adj", "end_date", "start_date")}
    attempts: List[Dict[str, Any]] = []
    layers = _plan(cap)

    for layer in layers:
        sub = ROUTES[cap][layer]
        t0 = time.time()
        try:
            if layer == "datafeed":
                from data import datafeed as DF  # noqa: PLC0415
                r = DF.fetch(sub, **_kw_ds(cap, kw))
            else:
                from data import zzshare_source as ZZ  # noqa: PLC0415
                r = ZZ.fetch(sub, **_kw_zz(cap, kw))
        except Exception as exc:                          # noqa: BLE001
            attempts.append({"layer": layer, "cap": sub, "ok": False, "rows": 0,
                             "seconds": round(time.time() - t0, 3),
                             "error": f"{type(exc).__name__}: {str(exc)[:160]}"})
            continue
        rows = int(r.get("rows") or 0)
        ok = bool(r.get("ok")) and rows > 0
        attempts.append({
            "layer": layer, "cap": sub, "ok": ok, "rows": rows,
            "seconds": round(time.time() - t0, 3),
            "source": r.get("source") or r.get("endpoint") or "",
            "error": "" if ok else str(r.get("error") or r.get("errors") or "空响应")[:160],
        })
        if ok:
            out = {"ok": True, "cap": cap, "cn": CAP_CN.get(cap, cap),
                   "layer": layer, "source": r.get("source") or layer,
                   "rows": rows, "seconds": round(time.time() - t_all, 3),
                   "route": [a["layer"] for a in attempts],
                   "attempts": attempts,
                   "data": r.get("df") if hasattr(r.get("df"), "columns") else None}
            _log(out)
            return out

    empty = all(a["rows"] == 0 and not a["error"] for a in attempts) if attempts else False
    out = {"ok": False, "cap": cap, "cn": CAP_CN.get(cap, cap),
           "seconds": round(time.time() - t_all, 3),
           "route": [a["layer"] for a in attempts], "attempts": attempts,
           "empty": empty,
           "error": "所有层均未取到数据" + ("（接口正常但无数据）" if empty else "")}
    _log(out)
    return out


def _log(rec: Dict[str, Any]) -> None:
    """尝试留痕（一次一行 JSONL，便于事后统计"哪个层真正在供货"）。"""
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        keep = {k: rec.get(k) for k in ("ts", "cap", "layer", "source", "ok", "rows",
                                        "seconds", "route", "error")}
        keep["ts"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps(keep, ensure_ascii=False) + "\n")
    except Exception:                                     # noqa: BLE001
        pass


# ════════════════════════════════════════════════════════════════════════
# 三、能力矩阵（"谁能在哪个能力上供货"的唯一答案）
# ════════════════════════════════════════════════════════════════════════
def capabilities() -> Dict[str, Any]:
    """统一能力 × 层 × 源 × 实测耗时 的矩阵。"""
    from data import datafeed as DF  # noqa: PLC0415
    from data import zzshare_source as ZZ  # noqa: PLC0415
    from data import datasource_bench as B  # noqa: PLC0415
    bench = B.load()
    bench_rows = {r["cap"]: r for r in (bench.get("rows") or [])}

    rows = []
    # datafeed 里 zzshare 叫 `zz`，基准里叫 `zzshare` —— 同一源的两个叫法必须对齐，
    # 否则矩阵上会出现"zz(未测)"这种假空档（其实是同一个源已经测过 1.17s）。
    alias = {"zz": "zzshare"}
    for cap, route in sorted(ROUTES.items()):
        sources: List[Dict[str, Any]] = []
        if route.get("datafeed"):
            for s in DF.CAPS.get(route["datafeed"], []):
                sources.append({"layer": "datafeed", "source": s,
                                "software": _DF_SOFT.get(s, s)})
        if route.get("zzshare"):
            sources.append({"layer": "zzshare", "source": "zzshare",
                            "software": "自在量化 zzshare"})
        br = bench_rows.get(cap) or {}
        measured = {c["source"]: c for c in (br.get("candidates") or [])}
        for s in sources:
            key = alias.get(s["source"], s["source"])
            m = measured.get(key)
            s["ok"] = (m or {}).get("ok")
            s["seconds"] = (m or {}).get("seconds")
            s["rows"] = (m or {}).get("rows")
            if key != s["source"]:
                s["alias_of"] = key
        winner = br.get("winner") or ""
        # 基准里可能有本层路由不到的源（如 ths_yh / dzh_local / tdxquant）——
        # 它们是"实测过但不归统一层调度"的候选，单独列出来，避免 winner 凭空出现。
        in_route = {alias.get(s["source"], s["source"]) for s in sources}
        external = [{"source": c["source"], "software": c.get("software"),
                     "ok": c.get("ok"), "seconds": c.get("seconds"), "rows": c.get("rows")}
                    for c in (br.get("candidates") or [])
                    if c["source"] not in in_route]
        rows.append({"cap": cap, "cn": CAP_CN.get(cap, cap),
                     "layer": "+".join(x for x in ("datafeed", "zzshare") if route.get(x)),
                     "n_sources": len(sources),
                     "winner": winner,
                     "winner_routable": bool(winner) and (
                         winner in in_route or alias.get(winner, winner) in in_route),
                     "caveat": br.get("caveat") or "",
                     "sources": sources,
                     "external_sources": external})
    return {"ok": True, "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "bench_ts": bench.get("ts"), "n_caps": len(rows), "rows": rows}


_DF_SOFT = {
    "tdx_local": "通达信本地盘后(.day)", "tdx_tq": "通达信 TQ SDK",
    "ths_rest": "同花顺金融数据服务", "ths_yh": "同花顺远航版(本地)",
    "em_rest": "东方财富(桥接)", "tx_bars": "腾讯财经(日K)", "tx_quote": "腾讯财经(快照)",
    "sina_quote": "新浪财经(快照)", "dzh_local": "大智慧(本地)", "zz": "自在量化 zzshare",
}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="统一数据下载层（datafeed ∩ zzshare）")
    ap.add_argument("--caps", action="store_true", help="列出统一能力名")
    ap.add_argument("--matrix", action="store_true", help="能力 × 源 × 耗时矩阵")
    ap.add_argument("--get", default="", help="取某能力")
    ap.add_argument("--code", default="")
    ap.add_argument("--codes", default="")
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--date", default="")
    ap.add_argument("--date1", default="")
    ap.add_argument("--date2", default="")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--freq", default="")
    ap.add_argument("--adj", default="")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    if a.caps:
        out = {"ok": True, "n": len(ROUTES),
               "caps": [{"cap": k, "cn": CAP_CN.get(k, k), "layers": ROUTES[k]} for k in sorted(ROUTES)]}
    elif a.matrix:
        out = capabilities()
    elif a.get:
        kw: Dict[str, Any] = {"days": a.days}
        for k in ("code", "codes", "date", "date1", "date2", "freq", "adj"):
            v = getattr(a, k)
            if v:
                kw[k] = [x.strip() for x in v.split(",")] if k == "codes" else v
        if a.limit:
            kw["limit"] = a.limit
        r = download(a.get, **kw)
        r.pop("data", None)
        out = r
    else:
        out = {"ok": False, "error": "需要 --caps / --matrix / --get"}
    print(json.dumps(out, ensure_ascii=False) if a.json else json.dumps(out, ensure_ascii=False, indent=1))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
