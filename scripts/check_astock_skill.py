# -*- coding: utf-8 -*-
"""scripts/check_astock_skill.py — a-stock-data skill 体检（随时可跑）

回答一个问题：**现在这个 skill 哪几层能取到数据？** 每层抽查代表端点 + 关键备胎，
把「OK / EMPTY（通了但空）/ FAIL」分开报，末尾给结论。

用途：上游变动频繁（东财 push2 会 IP 限流、中证 OSS 会超时、接口 schema 会变），
      跑一次即可知道当前该走主源还是备胎。

用法：
    python scripts/check_astock_skill.py            # 全量抽查（约 1-2 分钟）
    python scripts/check_astock_skill.py --quick    # 跳过慢端点
"""
import argparse
import os
import sys
import time
from datetime import datetime
from pathlib import Path

for _k in ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"]:
    os.environ.pop(_k, None)

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data import astock_skill as sk  # noqa: E402


def describe(value) -> str:
    if value is None:
        return "None"
    if hasattr(value, "shape") and hasattr(value, "empty"):
        return f"shape={list(value.shape)}{' EMPTY' if value.empty else ''}"
    if isinstance(value, (list, tuple, dict)):
        return f"{type(value).__name__}[{len(value)}]{' EMPTY' if not value else ''}"
    return type(value).__name__


def check(label, fn, note="") -> str:
    started = time.time()
    try:
        value = fn()
        text = describe(value)
        verdict = "EMPTY" if text.endswith("EMPTY") else "OK"
    except Exception as exc:
        text, verdict = f"{type(exc).__name__}: {str(exc)[:80]}", "FAIL"
    print(f"  [{verdict:5s}] {label:32s} {time.time() - started:6.2f}s  {text} {note}", flush=True)
    return verdict


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--quick", action="store_true", help="跳过慢端点（PMI/中证 OSS）")
    parser.add_argument("--date", default=None, help="交易日 YYYY-MM-DD（默认 2026-09-11）")
    args = parser.parse_args()
    day = args.date or "2026-09-11"

    print(f"a-stock-data 体检 · {datetime.now():%Y-%m-%d %H:%M:%S}")
    print(f"skill: {sk.skill_path()}\n")

    verdicts = [
        check("tencent_quote 实时行情", lambda: sk.tencent_quote(["600519", "sh000001"])),
        check("baidu_kline_with_ma K线", lambda: sk.baidu_kline_with_ma("600519"), "备胎源(通达信不可用时)"),
        check("sina_adjust_factor 复权因子", lambda: sk.sina_adjust_factor("600519", "qfq")),
        check("trading_calendar 交易日历", lambda: sk.trading_calendar(2026, 9)),
        check("baostock_valuation_history", lambda: sk.baostock_valuation_history("600519", "2026-08-01", day.replace("-", "-"))),
        check("sw_industry_history 申万", lambda: sk.sw_industry_history(), "需 CA 补充包"),
        check("eastmoney_reports 研报", lambda: sk.eastmoney_reports("600519", max_pages=1)),
        check("ths_eps_forecast 一致预期", lambda: sk.ths_eps_forecast("600519")),
        check("ths_hot_reason 强势股", lambda: sk.ths_hot_reason()),
        check("dragon_tiger_board 龙虎榜", lambda: sk.dragon_tiger_board("002475", day), "日期须 YYYY-MM-DD"),
        check("em_zt_pool 涨停池", lambda: sk.em_zt_pool(day.replace("-", ""))),
        check("limit_up_sentiment 情绪", lambda: sk.limit_up_sentiment(day.replace("-", ""))),
        check("em_stock_monitor 监控池", lambda: sk.em_stock_monitor()),
        check("margin_trading 两融", lambda: sk.margin_trading("600519")),
        check("dividend_history 分红", lambda: sk.dividend_history("600519")),
        check("cninfo_announcements 公告", lambda: sk.cninfo_announcements("600519")),
        check("cls_telegraph 财联社", lambda: sk.cls_telegraph(20)),
        check("cninfo_irm 互动易", lambda: sk.cninfo_irm("002594")),
        check("full_valuation 估值全景", lambda: sk.full_valuation("688017")),
    ]
    if not args.quick:
        verdicts += [
            check("index_constituents 中证成分", lambda: sk.index_constituents("000300"), "中证 OSS 偶发超时，可重试"),
            check("nbs_pmi 宏观", lambda: sk.nbs_pmi()),
        ]

    print("\n-- push2 家族（东财会 IP 限流；不通时用下面备胎）--")
    verdicts += [
        check("board_fund_flow 板块资金流", lambda: sk.board_fund_flow("industry", "today", 5)),
        check("industry_comparison 行业排名", lambda: sk.industry_comparison(5)),
        check("eastmoney_stock_news 个股新闻", lambda: sk.eastmoney_stock_news("600519"), "上游 schema 可能已变"),
        check("fund_flow_backup 备胎(新浪)", lambda: sk.fund_flow_backup("600519", 60)),
        check("dragon_tiger_backup 备胎(交易所)", lambda: sk.dragon_tiger_backup("2026-07-10")),
        check("announcements_backup 备胎(公告)", lambda: sk.announcements_backup("000858")),
    ]

    ok, empty, fail = verdicts.count("OK"), verdicts.count("EMPTY"), verdicts.count("FAIL")
    print(f"\n== {len(verdicts)} 项：OK {ok} / EMPTY {empty} / FAIL {fail} ==")
    if fail:
        print("提示：东财 push2 不通属常见限流（分域 WAF，数小时自解），datacenter-web 端点不受影响；")
        print("      K线若走了 mootdx 失败，改用 baidu_kline_with_ma / 腾讯；中证超时直接重试。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
