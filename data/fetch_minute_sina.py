# -*- coding: utf-8 -*-
"""data/fetch_minute_sina.py  分钟线滚动取数（新浪源，无 token）

背景（2026-09-13 实测）：
  分钟数据在本机原有三条路线全部不可用 
     通达信 datatool（官方盘后数据工具）：脚本指向的数据站 59.175.238.39 已 ConnectTimeout；
      官网行情数据下载页明确「请到 soft.tdx.com.cn 下载（需先注册并通过实名认证）」 匿名通道已下线
     mootdx/TDX 协议：`bars()` 各周期实测静默返回空（K线协议不通，与 a-stock-data 四.1 结论一致）
     东财 `stock_zh_a_hist_min_em`：RemoteDisconnected（TLS 指纹封锁）
  可用的是新浪 `stock_zh_a_minute`：无 token、不封 IP，但**每个周期固定最多回 1970 根** 
  只能滚窗取近期，故本脚本定位是「按周/日滚动累积」，长历史需授权源。

可得窗口（600519 实测，随日期前移）：
  1min  约 8 个交易日 ｜ 5min  约 41 天 ｜ 15min  约 120 天 ｜ 30min  约 1 年 ｜ 60min  约 2 年

落库：data/cache/minute.db 表 minute_{period}m
      (code, trade_time, open, high, low, close, volume, amount, source, PK(code, trade_time))
       与 data/ingest_minute.py 的 minute_1m 同 schema（period=1 时表名即 minute_1m）
口径：新浪 minute 返回的前复权 OHLC（adjust=qfq）；volume=股、amount=元；trade_time 为 'YYYY-MM-DD HH:MM:SS'
用法：
  python data/fetch_minute_sina.py --period 5 --limit 30          # 小样本
  python data/fetch_minute_sina.py --period 5 --workers 3          # 全市场（约 5562 次请求）
  python data/fetch_minute_sina.py --period 1 --codes 600519,000001
"""
import argparse, os, sqlite3, sys, time, warnings
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

warnings.filterwarnings("ignore")
for k in ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"]:
    os.environ.pop(k, None)
BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import requests
from data.ro_connect import connect_ro as _connect_ro   # noqa: E402  ★R24：只读连接统一入口（WAL 安全）
_o = requests.sessions.Session.request


def _p(self, *a, **kw):
    if kw.get("timeout") is None:
        kw["timeout"] = 30
    return _o(self, *a, **kw)


requests.sessions.Session.request = _p
DB = BASE / "data" / "cache" / "minute.db"


def _ddl(table):
    return ("CREATE TABLE IF NOT EXISTS %s ("
            "code TEXT, trade_time TEXT, open REAL, high REAL, low REAL, close REAL,"
            "volume REAL, amount REAL, source TEXT, PRIMARY KEY (code, trade_time))" % table)


def to_ak(code: str) -> str:
    c, m = str(code).upper().split(".")
    return ("sh" if m == "SH" else "sz" if m == "SZ" else "bj") + c


def fetch_one_tencent(code, period, delay=0.0):
    """腾讯 ifzq mkline（零鉴权、不封 IP、吞吐高 ~8 只/s）；窗口固定 320 根/周期。

    字段序（实测 ['202609111500','1276.47','1275.16','1277.58','1275.16','1203.00',{},'0.96']）：
    [时间, 开, 收, 高, 低, 量(手), {}, 换手率基点]  第 7 位是换手率基点、不是成交额，
    故本源 amount 存 NULL（不编造）；★volume 单位＝**手**，必须 ×100 转股再落库——
    与同源同字段的 data/sync_astock_data.py:489、data/minute_backfill_astock.py:245 一致；
    实测（000007/000010/000017.SZ@2026-09-11，48 根满窗口）未换算时 日聚合/日线量 = 0.010000。
    价格为腾讯默认前复权（与新浪 qfq 在重叠段一致）。
    """
    import requests
    H = {"User-Agent": "Mozilla/5.0", "Referer": "https://gu.qq.com/"}
    c, m = str(code).upper().split(".")
    pre = "sh" if m == "SH" else "sz" if m == "SZ" else "bj"
    freq = "m%d" % period
    u = "https://ifzq.gtimg.cn/appstock/app/kline/mkline?param=%s%s,%s,,320" % (pre, c, freq)
    js = requests.get(u, headers=H, timeout=20).json()
    arr = ((js.get("data") or {}).get(pre + c) or {}).get(freq) or []
    if not arr:
        return (code, None, "empty")
    import pandas as pd
    rows = [( "%s-%s-%s %s:%s:00" % (r[0][:4], r[0][4:6], r[0][6:8], r[0][8:10], r[0][10:12]),
              float(r[1]), float(r[3]), float(r[4]), float(r[2]), float(r[5]) * 100.0, None)
            for r in arr if len(r) >= 6]
    df = pd.DataFrame(rows, columns=["trade_time", "open", "high", "low", "close", "volume", "amount"])
    df["code"] = code
    df["source"] = "tencent-%s" % freq
    return (code, df[["code", "trade_time", "open", "high", "low", "close",
                      "volume", "amount", "source"]], None)


def fetch_one(code, period, delay=0.0):
    import random
    import akshare as ak
    if delay:
        time.sleep(delay * random.uniform(0.7, 1.3))     # 限速抖动（新浪密集请求会给空）
    df = ak.stock_zh_a_minute(symbol=to_ak(code), period=str(period), adjust="qfq")
    if df is None or df.empty:
        return (code, None, "empty")
    df = df.rename(columns={"day": "trade_time"})
    df["code"] = code
    df["source"] = "akshare"
    for c in ("open", "high", "low", "close", "volume", "amount"):
        if c not in df.columns:
            df[c] = None
    return (code, df[["code", "trade_time", "open", "high", "low", "close",
                      "volume", "amount", "source"]], None)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--period", type=int, default=5, choices=(1, 5, 15, 30, 60))
    ap.add_argument("--codes", default="", help="逗号分隔；缺省=全市场（读 stock_basic.db）")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--workers", type=int, default=2, help="新浪对密集请求敏感，默认 2")
    ap.add_argument("--delay", type=float, default=0.6,
                    help="每请求前的限速抖动基数（秒）；实测 0.8 只/s 稳定、>3 只/s 会被限流返回空")
    ap.add_argument("--refresh", action="store_true", help="强制重取已在库的标的（滚动刷新窗口用）")
    ap.add_argument("--budget", type=float, default=0.0,
                    help="秒；到点优雅收尾退出（每只已提交落库，下次运行自动续补）")
    ap.add_argument("--source", choices=("sina", "tencent"), default="sina",
                    help="sina=窗口深(1970根)但限流约 0.8 只/s；tencent=窗浅(320根)但约 8 只/s")
    args = ap.parse_args()

    if args.codes:
        codes = [c.strip().upper() for c in args.codes.split(",") if c.strip()]
    else:
        con = _connect_ro(str(BASE / "data/cache/stock_basic.db"))
        codes = [r[0] for r in con.execute("SELECT code FROM stock_basic ORDER BY code")]
        con.close()
    if args.limit:
        codes = codes[:args.limit]
    table = "minute_%dm" % args.period
    con = _connect_ro(DB, timeout=30)
    con.execute(_ddl(table)); con.commit()
    if not args.refresh:        # 断点续传：已在库的标的跳过（滚动刷新请加 --refresh）
        have = {r[0] for r in con.execute("SELECT DISTINCT code FROM %s" % table)}
        before = len(codes)
        codes = [c for c in codes if c not in have]
        print("[断点续传] 已入库 %d 只，本轮待取 %d 只" % (before - len(codes), len(codes)), flush=True)
    con.close()
    if not codes:
        print("无待取标的（如需刷新窗口请加 --refresh）"); return 0
    print("[%s] 分钟线 周期=%dm 标的=%d 表=%s" % (datetime.now().strftime("%H:%M:%S"), args.period, len(codes), table), flush=True)

    t0, ok, empty, bad, rows = time.time(), 0, 0, [], 0
    consec_empty = 0
    con = _connect_ro(DB, timeout=30)
    con.execute("pragma busy_timeout=120000")
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        _fn = fetch_one_tencent if args.source == "tencent" else fetch_one
        _gap = 0.0 if args.source == "tencent" else args.delay
        futs = {ex.submit(_fn, c, args.period, _gap): c for c in codes}
        for i, fu in enumerate(as_completed(futs), 1):
            code = futs[fu]
            try:
                c, df, err = fu.result()
            except Exception as e:
                c, df, err = code, None, "%s: %s" % (type(e).__name__, str(e)[:50])
            if df is None or df.empty:
                empty += 1
                consec_empty += 1
                if len(bad) < 8:
                    bad.append((code, err or "empty"))
                if consec_empty >= 30:      # 熔断：连续 30 只空 = 被限流  停 5 分钟再继续
                    print("  连续 %d 只返回空（疑似限流） 暂停 5 分钟" % consec_empty, flush=True)
                    time.sleep(300)
                    consec_empty = 0
            else:
                con.executemany("INSERT OR REPLACE INTO %s VALUES (?,?,?,?,?,?,?,?,?)" % table,
                                df.itertuples(index=False, name=None))
                con.commit()
                ok += 1; rows += len(df); consec_empty = 0
            if i % 50 == 0 or i == len(futs):
                el = time.time() - t0
                print("  [%d/%d] 成功%d 空%d 累计%d行 速率%.2f只/s 剩余约%.0f分钟"
                      % (i, len(futs), ok, empty, rows, i/el, (len(futs)-i)/(i/el)/60), flush=True)
            if args.budget and (time.time() - t0) > args.budget:
                print("  预算 %.0fs 到，优雅收尾（剩 %d 只留给下次）" % (args.budget, len(futs) - i), flush=True)
                break
    n = con.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0]
    rng = con.execute("SELECT MIN(trade_time), MAX(trade_time) FROM %s" % table).fetchone()
    con.close()
    print("完成: 成功 %d / 空 %d，写 %d 行；表内共 %d 行，区间 %s ~ %s，耗时 %.1f 分钟"
          % (ok, empty, rows, n, rng[0], rng[1], (time.time()-t0)/60))
    if bad:
        print("  空样例:", bad)
    return 0


if __name__ == "__main__":
    sys.exit(main())
