# -*- coding: utf-8 -*-
"""data/fetcher_hithink.py — 同花顺金融数据服务（hithink-finance）数据通道

上游：https://github.com/HiThink-Tech/Financial-API（MIT，同花顺官方）
      源码副本   vendor/hithink-finance/（commit 3bca7805a412）
      远端 toolkit vendor/hithink-finance/python/toolkit/fuyao/scripts/fuyao_client.py
      本地库     marketdb（vendor/hithink-finance/python，已 editable 装入 .venv）

凭据：统一 API Key，按上游契约顺序解析 —— 环境变量 HITHINK_FINANCE_API_KEY →
      用户级凭据文件 %APPDATA%\\hithink-finance\\credentials.env → 旧变量 FUYAO_TOKEN/API_KEY。
      本模块只报「有/无 + 来源」，**绝不打印 Key**，也不把它写进任何落盘产物。

定位：补现有源（baostock / Tushare / akshare / a-stock-data）拿不到或口径不同的数据 ——
      集合竞价、THS 口径估值快照、涨停/炸板/连板/异动/热榜/龙虎榜、指数与概念板块目录、
      公募基金全套（净值/持仓/经理/持有人/回测）、期货基差与仓单、公开期权。详见
      docs/hithink-finance接入说明.md。

落盘：data/cache/hithink/snapshot-<YYYYMMDD>.{json,md}

配置（config/params.yaml → data.hithink_finance，缺省见 DEFAULT_CONFIG，缺失不崩溃）：
    enabled / snapshot_dir / watch / indices / funds / futures / news_limit

用法：
    python data/fetcher_hithink.py --list     # 凭据状态 + 可用能力（不取数）
    python data/fetcher_hithink.py --probe    # 全能力连通性体检（只报行数，不落原始数据）
    python data/fetcher_hithink.py            # 拉一份快照落盘
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

for _k in ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"]:
    os.environ.pop(_k, None)                                   # 国内源直连，绕开系统代理

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

VENDOR = BASE / "vendor" / "hithink-finance"
TOOLKIT = VENDOR / "python" / "toolkit" / "fuyao" / "scripts"

DEFAULT_CONFIG = {
    "enabled": True,
    "snapshot_dir": "data/cache/hithink",
    "watch": ["600519.SH", "000001.SZ"],                       # 关注个股（thscode，必须带市场后缀）
    "indices": ["000300.SH", "399006.SZ"],                     # 指数
    "funds": ["510300.SH"],                                    # 场内基金 / ETF
    "futures": ["IF2612.CFE"],                                 # 期货主力合约（用于基差/持仓）
    "options": [],                                             # 期权合约，留空则跳过
    "news_limit": 10,
}


def client():
    """Return the upstream toolkit module, or raise a clear error when not installed."""
    if not TOOLKIT.is_dir():
        raise RuntimeError(
            f"未找到 hithink-finance toolkit：{TOOLKIT}\n"
            "请确认 vendor/hithink-finance/ 存在（安装见 docs/hithink-finance接入说明.md）")
    path = str(TOOLKIT)
    if path not in sys.path:
        sys.path.insert(0, path)
    import fuyao_client                                    # noqa: PLC0415
    return fuyao_client


def credential_status() -> tuple[str, bool]:
    """('env'|'file'|'legacy'|'none', resolved?) — never returns or prints the key itself."""
    try:
        from marketdb.credentials import (CANONICAL_API_KEY_ENV, LEGACY_API_KEY_ENVS,
                                          credential_file_path, resolve_api_key)
    except ImportError:
        return "package-missing", bool(os.environ.get("HITHINK_FINANCE_API_KEY"))
    if resolve_api_key() is None:
        return "none", False
    if (os.environ.get(CANONICAL_API_KEY_ENV) or "").strip():
        return "env", True
    try:
        if credential_file_path().is_file():
            return "file", True
    except Exception:                                      # noqa: BLE001
        pass
    for name in LEGACY_API_KEY_ENVS:
        if (os.environ.get(name) or "").strip():
            return "legacy", True
    return "unknown", True


def load_config() -> dict:
    """Read data.hithink_finance from params.yaml; fall back to defaults on any error."""
    config = dict(DEFAULT_CONFIG)
    try:
        import yaml

        params = yaml.safe_load((BASE / "config" / "params.yaml").read_text(encoding="utf-8")) or {}
        section = (params.get("data") or {}).get("hithink_finance") or {}
        for key, value in section.items():
            if value is not None:
                config[key] = value
    except Exception as exc:                               # 缺配置不崩溃
        print(f"[warn] 读取 params.yaml 失败，用缺省配置: {str(exc)[:80]}")
    return config


def _jobs(fc, config: dict) -> list[tuple[str, object]]:
    """Snapshot jobs: the data this source adds on top of the existing stack."""
    watch = config.get("watch") or []
    indices = config.get("indices") or []
    funds = config.get("funds") or []
    futures = config.get("futures") or []
    options = config.get("options") or []
    jobs: list[tuple[str, object]] = [
        ("估值快照", lambda: fc.a_share_valuations_snapshot(watch) if watch else None),
        ("实时行情", lambda: fc.prices_snapshot(watch) if watch else None),
        ("集合竞价", lambda: fc.a_share_auction_snapshot(watch, stage="final") if watch else None),
        ("竞价基准", fc.a_share_auction_short_term_benchmark),
        ("指数行情", lambda: fc.index_prices_snapshot(indices) if indices else None),
        ("指数成分", lambda: fc.index_constituents_ths_stock_list(indices[0]) if indices else None),
        ("概念板块目录", lambda: fc.index_catalog_ths_index_list("cn_concept")),
        ("涨停池", lambda: fc.special_data_limit_up_pool(size=50)),
        ("炸板池", lambda: fc.special_data_limit_break_pool(size=50)),
        ("连板梯队", fc.special_data_limit_up_ladder),
        ("日内异动", fc.special_data_anomaly_analysis_list),
        ("人气热榜", lambda: fc.special_data_hot_stock_list("day")),
        ("龙虎榜", lambda: fc.special_data_dragon_tiger_list(board_type="all")),
        ("交易日历", fc.calendar_trading_days),
    ]
    if funds:
        jobs += [
            ("基金行情快照", lambda: fc.fund_market_snapshot(funds[0])),
            ("基金净值", lambda: fc.fund_performance_nav(funds[0], range="year")),
            ("基金业绩", lambda: fc.fund_performance_returns(funds[0])),
            ("基金持仓", lambda: fc.fund_portfolio_holdings(funds[0])),
            ("基金资讯", lambda: fc.fund_news_article_list(funds[0], limit=config.get("news_limit", 10))),
        ]
    if futures:
        jobs += [
            ("期货主力连续", fc.futures_main_continuous),
            ("期货基差", fc.futures_latest_basis),
            ("期货持仓", lambda: fc.futures_variety_positions(date.today().strftime("%Y-%m-%d"))),
        ]
    if options:
        jobs += [("期权合约", lambda: fc.options_contracts(limit=20))]
    return jobs


def collect(config: dict) -> dict:
    """Pull the snapshot. One failing endpoint never aborts the others."""
    fc = client()
    snapshot: dict = {}
    failures: list[dict] = []
    for name, job in _jobs(fc, config):
        started = time.time()
        try:
            value = job()
            if value is None:
                continue
            snapshot[name] = value
            size = (f"list[{len(value)}]" if isinstance(value, list)
                    else f"dict[{len(value)}]" if isinstance(value, dict) else type(value).__name__)
            print(f"  [OK]   {name:12s} {time.time() - started:5.2f}s  {size}")
        except Exception as exc:                           # noqa: BLE001
            failures.append({"端": name, "错误": f"{type(exc).__name__}: {str(exc)[:200]}"})
            print(f"  [FAIL] {name:12s} {time.time() - started:5.2f}s  {str(exc)[:110]}")
    if failures:
        snapshot["_failures"] = failures
    return snapshot


def _ms_range(days: int = 200) -> tuple[int, int]:
    """Millisecond window for the historical endpoints (they take int ms, not dates)."""
    end = datetime.now()
    start = end - timedelta(days=days)
    return int(start.timestamp() * 1000), int(end.timestamp() * 1000)


# 体检用：能力清单（名称 → 取数函数），只报行数，不落原始数据
def probe_capabilities(fc) -> list[tuple[str, object]]:
    return [
        ("标的检索", lambda: fc.tickers_search("贵州茅台", limit=1)),
        ("行情快照", lambda: fc.prices_snapshot(["600519.SH"])),
        ("历史K线", lambda: fc.prices_historical("600519.SH", *_ms_range())),
        ("公司行动", lambda: fc.corp_actions_adjustment_factors("600519.SH")),
        ("利润表", lambda: fc.financials_income_statements("600519.SH", limit=2)),
        ("资产负债表", lambda: fc.financials_balance_sheets("600519.SH", limit=2)),
        ("现金流量表", lambda: fc.financials_cash_flow_statements("600519.SH", limit=2)),
        ("财务指标", lambda: fc.financials_indicators("600519.SH", "2025-4")),
        ("估值快照", lambda: fc.a_share_valuations_snapshot(["600519.SH"])),
        ("集合竞价", lambda: fc.a_share_auction_snapshot(["600519.SH"], stage="final")),
        ("交易日历", fc.calendar_trading_days),
        ("概念板块目录", lambda: fc.index_catalog_ths_index_list("cn_concept")),
        ("指数成分", lambda: fc.index_constituents_ths_stock_list("000300.SH")),
        ("指数行情", lambda: fc.index_prices_snapshot(["000300.SH"])),
        ("涨停池", lambda: fc.special_data_limit_up_pool(size=5)),
        ("跌停池", lambda: fc.special_data_limit_down_pool(size=5)),
        ("炸板池", lambda: fc.special_data_limit_break_pool(size=5)),
        ("连板梯队", fc.special_data_limit_up_ladder),
        ("日内异动", fc.special_data_anomaly_analysis_list),
        ("人气热榜", lambda: fc.special_data_hot_stock_list("day")),
        ("龙虎榜", lambda: fc.special_data_dragon_tiger_list(board_type="all")),
        ("基金资料", lambda: fc.fund_profile_detail("510300.SH")),
        ("基金净值", lambda: fc.fund_performance_nav("510300.SH", range="year")),
        ("基金持仓", lambda: fc.fund_portfolio_holdings("510300.SH")),
        ("基金持有人", lambda: fc.fund_holders_detail("510300.SH")),
        ("基金业绩", lambda: fc.fund_performance_returns("510300.SH")),
        ("期货品种", fc.futures_varieties),
        ("期货合约", lambda: fc.futures_contracts(limit=5)),
        ("期货基差", fc.futures_latest_basis),
        ("期货持仓排名", fc.futures_position_companies),
        ("期权品种", fc.options_varieties),
        ("期权合约", lambda: fc.options_contracts(limit=5)),
    ]


def probe() -> int:
    """Connectivity check across the capability set (row counts only)."""
    fc = client()
    source, ok = credential_status()
    print(f"凭据：{'已解析' if ok else '缺失'}（来源 {source}；Key 值不显示）")
    if not ok:
        print("缺少 API Key —— 实测无法进行。配置见 docs/hithink-finance接入说明.md")
        return 2
    results = []
    for name, job in probe_capabilities(fc):
        started = time.time()
        try:
            value = job()
            size = (f"list[{len(value)}]" if isinstance(value, list)
                    else f"dict[{len(value)}]" if isinstance(value, dict) else "value")
            verdict = "OK" if value else "EMPTY"
        except Exception as exc:                           # noqa: BLE001
            size, verdict = f"{type(exc).__name__}: {str(exc)[:80]}", "FAIL"
        print(f"  [{verdict:5s}] {name:12s} {time.time() - started:5.2f}s  {size}")
        results.append({"能力": name, "结果": verdict, "明细": size})
    tally = {v: sum(1 for r in results if r["结果"] == v) for v in ("OK", "EMPTY", "FAIL")}
    print(f"\n{len(results)} 项：OK {tally['OK']} / EMPTY {tally['EMPTY']} / FAIL {tally['FAIL']}")
    return 0 if not tally["FAIL"] else 1


def summarize(snapshot: dict, day: str) -> str:
    """Markdown digest of the snapshot."""
    lines = [f"# 同花顺金融数据服务快照 · {day}", "",
             f"来源：hithink-finance（vendor/hithink-finance，commit 3bca7805a412）",
             f"生成：{datetime.now():%Y-%m-%d %H:%M:%S}", ""]
    auctions = snapshot.get("集合竞价") or {}
    items = auctions.get("item") if isinstance(auctions, dict) else None
    if items:
        lines += ["## 集合竞价（终态）", "",
                  "| 代码 | 名称 | 竞价价 | 竞价涨幅 | 竞价量(手) | 竞价额(万) | 未匹配(手) |",
                  "|---|---|---:|---:|---:|---:|---:|"]
        for row in items[:10]:
            amount = row.get("auction_amount")
            amount_wan = f"{amount / 1e4:.2f}" if isinstance(amount, (int, float)) else ""
            lines.append(f"| {row.get('thscode', '')} | {row.get('name', '')} "
                         f"| {row.get('auction_price', '')} | {row.get('auction_pct', '')}% "
                         f"| {row.get('auction_volume', '')} | {amount_wan} "
                         f"| {row.get('auction_unmatched', '')} |")
        lines.append("")
    pools = snapshot.get("涨停池") or {}
    pool_items = pools.get("item") if isinstance(pools, dict) else None
    if pool_items:
        lines += [f"## 涨停池（{len(pool_items)} 只，前 10）", "",
                  "| 代码 | 名称 | 连板 | 封单(亿) |", "|---|---|---:|---:|"]
        for row in pool_items[:10]:
            seal = row.get("seal_money")
            seal_yi = f"{seal / 1e8:.2f}" if isinstance(seal, (int, float)) else ""
            lines.append(f"| {row.get('thscode', '')} | {row.get('name', '')} "
                         f"| {row.get('continue_day_cnt', '')} | {seal_yi} |")
        lines.append("")
    ladder = (snapshot.get("连板梯队") or {}).get("item")
    if ladder:
        lines += ["## 连板梯队", "", "```json",
                  json.dumps(ladder, ensure_ascii=False, default=str)[:1200], "```", ""]
    if snapshot.get("_failures"):
        lines += ["## 本次失败端点", ""]
        lines += [f"- {f['端']}：{f['错误']}" for f in snapshot["_failures"]]
        lines.append("")
    if len(lines) <= 5:
        lines += ["_本次快照没有可渲染的条目；原始数据见同名 json。_", ""]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="同花顺金融数据服务（hithink-finance）数据通道")
    parser.add_argument("--list", action="store_true", help="只列凭据状态与能力，不取数")
    parser.add_argument("--probe", action="store_true", help="全能力连通性体检")
    parser.add_argument("--date", help="快照命名用的交易日 YYYYMMDD（默认今天）")
    parser.add_argument("--out", help="落盘目录覆盖（默认取 config snapshot_dir）")
    args = parser.parse_args()

    source, ok = credential_status()
    if args.list:
        print(f"vendor   : {VENDOR}")
        print(f"toolkit  : {TOOLKIT}")
        print(f"凭据     : {'已解析' if ok else '缺失'}（来源 {source}；Key 值不显示）")
        try:
            fc = client()
            print(f"可用能力 : {len(probe_capabilities(fc))} 项（--probe 逐项体检）")
        except Exception as exc:                           # noqa: BLE001
            print(f"toolkit  : 不可用 —— {exc}")
        return 0

    if args.probe:
        return probe()

    config = load_config()
    if not config.get("enabled", True):
        print("data.hithink_finance.enabled=false，跳过")
        return 0
    if not ok:
        print(f"缺少 API Key（来源 {source}）—— 配置见 docs/hithink-finance接入说明.md")
        return 2

    day = args.date or date.today().strftime("%Y%m%d")
    print(f"hithink-finance 快照 · {day}（凭据来源 {source}）")
    snapshot = collect(config)

    out_dir = Path(args.out) if args.out else BASE / config.get("snapshot_dir", DEFAULT_CONFIG["snapshot_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / f"snapshot-{day}.json"
    md_path = out_dir / f"snapshot-{day}.md"
    json_path.write_text(json.dumps(
        {"day": day, "fetched_at": datetime.now().isoformat(timespec="seconds"),
         "vendor_commit": "3bca7805a412", "credential_source": source, "data": snapshot},
        ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    md_path.write_text(summarize(snapshot, day), encoding="utf-8")
    print(f"落盘：{json_path}\n      {md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
