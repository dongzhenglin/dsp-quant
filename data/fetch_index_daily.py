# -*- coding: utf-8 -*-
"""data/fetch_index_daily.py — 基准指数日线增量更新（Regime 择时数据源）

Regime 择时基于沪深300 日线（bars.db SH.000300）。本脚本每日收盘后增量拉取
最近 N 个交易日数据入库，确保择时信号使用到最新收盘价。

★2026-09-14 补全 2000 起数据：指数清单改为**配置驱动**（config/params.yaml →
  data.index_codes），默认沪深300 + 上证综指（上证综指覆盖 2000-2004 年 HS300
  尚未发布的区间，供长周期市场环境/择时对比）；缺失配置时回退内置缺省，不崩。

用法：
  python data/fetch_index_daily.py              # 增量拉取（默认最近 15 个交易日）
  python data/fetch_index_daily.py --days 60    # 拉取 60 天（补缺口）
  python data/fetch_index_daily.py --all        # 全历史一次拉齐（首次初始化/回补 2000 起）
"""
import argparse
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

for k in ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"]:
    os.environ.pop(k, None)

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.cache import DailyCache

# 2026-09-12 换源：baostock 已被风控拉黑（10001011），指数日线主源改 akshare 新浪指数接口
#   （全历史一次返回、无 token、不封 IP）；baostock 保留为备源，可用时自动回退。
# 2026-09-14：清单移入 config/params.yaml → data.index_codes（代码只读取，不写死）
DEFAULT_INDEX_CODES = [
    {"symbol": "sh000300", "code": "SH.000300", "cn": "沪深300"},
]


def load_index_codes():
    """从 config/params.yaml 读 data.index_codes；缺失/格式异常 → 内置缺省（不崩）"""
    try:
        import yaml
        cfg = BASE / "config" / "params.yaml"
        if cfg.exists():
            d = yaml.safe_load(cfg.read_text(encoding="utf-8")) or {}
            lst = ((d.get("data") or {}).get("index_codes")) or []
            out = [x for x in lst
                   if isinstance(x, dict) and x.get("symbol") and x.get("code")]
            if out:
                return out
    except Exception as e:
        print(f"[warn] 读取 index_codes 配置失败（用缺省）: {str(e)[:60]}")
    return DEFAULT_INDEX_CODES


def fetch_index_akshare(symbol: str, start: str, end: str):
    """新浪指数日线（全历史） 标准列 DataFrame；失败返回 None 由调用方回退备源"""
    import akshare as ak
    try:
        df = ak.stock_zh_index_daily(symbol=symbol)
    except Exception as e:
        print(f"[warn] akshare 指数接口不可用（{type(e).__name__}: {str(e)[:60]}） 回退 baostock")
        return None
    if df is None or df.empty:
        return None
    df = df.rename(columns={"date": "date"})
    df["date"] = df["date"].astype(str)
    df = df[(df["date"] >= start) & (df["date"] <= end)]
    print(f"[ok] akshare 指数 {symbol}: {len(df)} 行（{df['date'].min() if len(df) else '-'} ~ {df['date'].max() if len(df) else '-'}）")
    return df


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=15, help="增量拉取最近 N 个交易日")
    ap.add_argument("--all", action="store_true", help="全历史一次拉齐（首次初始化用）")
    args = ap.parse_args()

    cache = DailyCache()
    end = datetime.now().strftime("%Y-%m-%d")
    start = "1990-01-01" if args.all else \
        (datetime.now() - timedelta(days=int(args.days * 1.6) + 5)).strftime("%Y-%m-%d")

    for item in load_index_codes():
        symbol, code = item["symbol"], item["code"]
        df = fetch_index_akshare(symbol, start, end)
        src = "akshare"
        if df is None or df.empty:
            from data.fetcher_baostock import fetch_daily          # 备源（拉黑时抛错）
            bs_code = symbol[:2] + "." + symbol[2:]                # sh000300 → sh.000300
            df = fetch_daily(bs_code, start_date=start, end_date=end, adjust="none")
            src = "baostock"
        if df is None or df.empty:
            print(f"{code}（{item.get('cn', '')}）: 无数据（{start}~{end}）")
            continue
        n = cache.put_daily(code, df, adjust="none", source=src)
        rng = cache.get_meta(code, "none")
        print(f"{code}（{item.get('cn', '')}）: 写入 {n} 行 → {rng.get('start_date')} ~ {rng.get('end_date')} "
              f"累计 {rng.get('rows')} 行")
    return 0


if __name__ == "__main__":
    sys.exit(main())
