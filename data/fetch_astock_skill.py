# -*- coding: utf-8 -*-
"""data/fetch_astock_skill.py — a-stock-data skill 数据通道（市场快照）

把 a-stock-data skill（60 端点）里「本工作区现有数据源拿不到」的实时/信号类数据
落到本地：指数行情、涨停池与情绪、行业资金流、全市场龙虎榜、重点监控池、快讯、宏观。

数据源：harness/home/skills/a-stock-data/SKILL.md 内嵌代码（经 data/astock_skill.py 装载）
落盘：  data/cache/astock/snapshot-<交易日>.{json,md}

配置（config/params.yaml → data.astock_skill，缺省值见 DEFAULT_CONFIG，缺失不崩溃）：
    enabled       总开关；snapshot_dir 落盘目录；indices / watch 代码清单
用法：
    python data/fetch_astock_skill.py              # 拉最近交易日快照
    python data/fetch_astock_skill.py --date 20260911
    python data/fetch_astock_skill.py --list       # 只列出可用端点，不取数
"""
import argparse
import json
import os
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

for _k in ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"]:
    os.environ.pop(_k, None)

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data import astock_skill as sk  # noqa: E402

DEFAULT_CONFIG = {
    "enabled": True,
    "snapshot_dir": "data/cache/astock",
    # 指数必须带显式前缀：000001 纯 6 位会被判成深市平安银行（上证指数须写 sh000001）
    "indices": ["sh000001", "sz399001", "sz399006", "sh000300"],
    "watch": ["600519", "000001"],                          # 关注个股（可留空）
    "news_pages": 20,
}


def load_config() -> dict:
    """Read data.astock_skill from params.yaml; fall back to defaults on any error."""
    config = dict(DEFAULT_CONFIG)
    try:
        import yaml

        params = yaml.safe_load((BASE / "config" / "params.yaml").read_text(encoding="utf-8")) or {}
        section = (params.get("data") or {}).get("astock_skill") or {}
        for key, value in section.items():
            if value is not None:
                config[key] = value
    except Exception as exc:                                   # 缺配置不崩溃
        print(f"[warn] 读取 params.yaml 失败，用缺省配置: {str(exc)[:80]}")
    return config


def last_trade_day(on_or_before: str = None) -> str:
    """Most recent trading day (YYYYMMDD) per the official 深交所 calendar.

    The calendar returns one row per natural day with columns `date` / `is_open`
    (weekends and holidays flagged False), so the walk-back is officially sourced
    rather than guessed. If the endpoint is unavailable the given day is used, and
    the log says so.
    """
    day = datetime.strptime(on_or_before, "%Y%m%d").date() if on_or_before else date.today()
    for _ in range(10):
        try:
            frame = sk.trading_calendar(day.year, day.month)
        except Exception as exc:
            print(f"[warn] 交易日历不可用（{str(exc)[:60]}），按自然日回退")
            return day.strftime("%Y%m%d")

        date_col = frame.columns[0]
        open_col = next((c for c in frame.columns
                         if str(c).lower() in ("is_open", "isopen", "trade", "tradestatus")), None)
        hit = frame[frame[date_col].astype(str).str.replace("-", "") == day.strftime("%Y%m%d")]
        if open_col is not None and not hit.empty:
            value = hit.iloc[0][open_col]
            is_open = value if isinstance(value, bool) else str(value).strip() in ("1", "True", "true", "是")
            if is_open:
                return day.strftime("%Y%m%d")
        day -= timedelta(days=1)
    return day.strftime("%Y%m%d")


def collect(config: dict, trade_day: str) -> dict:
    """Pull the snapshot. One failing endpoint never aborts the others."""
    jobs = [
        ("指数行情", lambda: sk.tencent_quote(config["indices"])),
        ("关注个股", lambda: sk.tencent_quote(config["watch"]) if config.get("watch") else {}),
        ("涨停池", lambda: sk.em_zt_pool(trade_day)),
        ("连板情绪", lambda: sk.limit_up_sentiment(trade_day)),
        ("行业资金流", lambda: sk.board_fund_flow("industry", "today", 10)),
        ("全市场龙虎榜", lambda: sk.daily_dragon_tiger(trade_day)),
        ("重点监控池", lambda: sk.em_stock_monitor()),
        ("财联社快讯", lambda: sk.cls_telegraph(config.get("news_pages", 20))),
        ("PMI", lambda: sk.nbs_pmi()),
    ]
    snapshot, failures = {}, []
    for name, job in jobs:
        started = time.time()
        try:
            snapshot[name] = job()
            print(f"  [OK]   {name:8s} {time.time() - started:5.2f}s")
        except Exception as exc:
            failures.append({"端": name, "错误": f"{type(exc).__name__}: {exc}"[:200]})
            print(f"  [FAIL] {name:8s} {time.time() - started:5.2f}s  {str(exc)[:100]}")
    if failures:
        snapshot["_failures"] = failures
    return snapshot


def summarize(snapshot: dict, trade_day: str) -> str:
    """Markdown digest of the snapshot (evidence that the live data is real)."""
    lines = [f"# A 股市场快照 · 数据日 {trade_day}", "",
             f"来源：a-stock-data skill（{sk.skill_path()}）", f"生成：{datetime.now():%Y-%m-%d %H:%M:%S}", ""]

    quotes = snapshot.get("指数行情") or {}
    if quotes:
        lines += ["## 指数", "", "| 代码 | 名称 | 现价 | 涨跌幅 | 成交额(亿) |", "|---|---|---:|---:|---:|"]
        for code, q in quotes.items():
            amount_yi = (q.get("amount_wan") or 0) / 1e4          # 腾讯返回的是万元
            lines.append(f"| {code} | {q.get('name', '')} | {q.get('price', '')} | {q.get('change_pct', '')}% "
                         f"| {amount_yi:.2f} |")
        lines.append("")

    watch = snapshot.get("关注个股") or {}
    if watch:
        lines += ["## 关注个股", "", "| 代码 | 名称 | 现价 | 涨跌幅 | PE(TTM) | PB | 总市值(亿) |", "|---|---|---:|---:|---:|---:|---:|"]
        for code, q in watch.items():
            lines.append(f"| {code} | {q.get('name', '')} | {q.get('price', '')} | {q.get('change_pct', '')}% "
                         f"| {q.get('pe_ttm', '')} | {q.get('pb', '')} | {q.get('mcap_yi', '')} |")
        lines.append("")

    zt = snapshot.get("涨停池") or []
    if zt:
        lines += [f"## 涨停池（{len(zt)} 只，前 10）", "", "| 代码 | 名称 | 连板 | 封单(亿) | 行业 |", "|---|---|---|---:|---|"]
        for row in zt[:10]:
            seal = row.get("seal_fund") or 0
            lines.append(f"| {row.get('code', '')} | {row.get('name', '')} | {row.get('zt_stat', '')} "
                         f"| {seal / 1e8:.2f} | {row.get('industry', '')} |")
        lines.append("")

    mood = snapshot.get("连板情绪") or {}
    if mood:
        lines += ["## 连板情绪", "", "```json",
                  json.dumps({k: v for k, v in mood.items() if not isinstance(v, (list, dict))},
                             ensure_ascii=False, indent=2), "```", ""]

    flow = (snapshot.get("行业资金流") or {}).get("rows") or []
    if flow:
        lines += ["## 行业资金流（主力净流入前 10）", "", "| # | 行业 | 主力净额(亿) | 净占比 | 涨跌幅 | 领涨股 |",
                  "|---:|---|---:|---:|---:|---|"]
        for row in flow[:10]:
            lines.append(f"| {row.get('rank', '')} | {row.get('name', '')} | {row.get('main_net', 0) / 1e8:.2f} "
                         f"| {row.get('main_pct', '')}% | {row.get('change_pct', '')}% | {row.get('leader', '')} |")
        lines.append("")

    lhb = snapshot.get("全市场龙虎榜") or {}
    stocks = lhb.get("stocks") or []
    if stocks:
        lines += [f"## 全市场龙虎榜（{lhb.get('date', trade_day)}，净买额前 10）", "",
                  "| 代码 | 名称 | 净买额(万) | 涨跌幅 | 上榜原因 |", "|---|---|---:|---:|---|"]
        for row in stocks[:10]:
            lines.append(f"| {row.get('code', '')} | {row.get('name', '')} | {row.get('net_buy_wan', '')} "
                         f"| {row.get('change_pct', '')}% | {row.get('reason', '')} |")
        lines.append("")

    news = snapshot.get("财联社快讯") or []
    if news:
        lines += ["## 财联社快讯（最新 10）", ""]
        lines += [f"- `{n.get('time', '')}` {n.get('title', '')}" for n in news[:10]]
        lines.append("")

    if snapshot.get("_failures"):
        lines += ["## 本次失败端点", ""]
        lines += [f"- {f['端']}：{f['错误']}" for f in snapshot["_failures"]]
        lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="a-stock-data skill 市场快照")
    parser.add_argument("--date", help="交易日 YYYYMMDD（默认自动取最近交易日）")
    parser.add_argument("--list", action="store_true", help="只列出端点，不取数")
    args = parser.parse_args()

    if args.list:
        names = sk.endpoints()
        print(f"{sk.skill_path()}\n可用端点 {len(names)} 个：")
        print("  " + " ".join(names))
        return 0

    config = load_config()
    if not config.get("enabled", True):
        print("data.astock_skill.enabled=false，跳过")
        return 0

    trade_day = last_trade_day(args.date)
    print(f"a-stock-data 快照 · 数据日 {trade_day}")
    snapshot = collect(config, trade_day)

    out_dir = BASE / config.get("snapshot_dir", DEFAULT_CONFIG["snapshot_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / f"snapshot-{trade_day}.json"
    md_path = out_dir / f"snapshot-{trade_day}.md"
    json_path.write_text(json.dumps({"trade_day": trade_day, "fetched_at": datetime.now().isoformat(timespec="seconds"),
                                     "skill": str(sk.skill_path()), "data": snapshot},
                                    ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    md_path.write_text(summarize(snapshot, trade_day), encoding="utf-8")
    print(f"落盘：{json_path}\n      {md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
