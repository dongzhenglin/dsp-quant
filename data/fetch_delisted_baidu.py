# -*- coding: utf-8 -*-
"""data/fetch_delisted_baidu.py  退市股日线回补（无 token  走 a-stock-data skill 的百度日线）

背景（对应 risk/data_audit.py 的 F-2 [P0] 幸存者偏差）：
  原路线 data/backfill_delisted.py 依赖 baostock，而 baostock 已被风控拉黑（10001011） 无法执行；
  Tushare 路线需 token（本机没有）。实测：a-stock-data skill 的百度日线（sk.baidu_kline_with_ma）
  **覆盖退市股全史且是前复权**（600068 末针 2021-09-01、000004 末针 2026-07-13），无 token、不封 IP。
   本脚本用它把 delisted_list.csv 里的退市股补进 bars.db，消除"回测池只剩活着的股票"。

名单：data/cache/delisted_list.csv（由 akshare 交易所退市名单生成，含 code/简称/上市日期/终止上市日期）
口径：与主库一致  adjust='qfq'、pct_chg/turn 均为**百分比**、volume=股、amount=元；
      source='baidu-qfq'（一票一源：这些票在库内没有其它源，不混源）。
限制：百度单次最多回 2000 行（8 年） 起点早于此的会被截断（脚本会记录实际首日）。

用法：
  python data/fetch_delisted_baidu.py --build-list      # 先由 akshare 生成/刷新名单
  python data/fetch_delisted_baidu.py --dry-run         # 前 5 只验证
  python data/fetch_delisted_baidu.py --workers 3       # 全量（幂等：库内已有则跳过）
"""
import argparse, csv, os, sqlite3, sys, time, warnings
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

warnings.filterwarnings("ignore")
for k in ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"]:
    os.environ.pop(k, None)
BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import requests
_o = requests.sessions.Session.request


def _p(self, *a, **kw):
    if kw.get("timeout") is None:
        kw["timeout"] = float(os.environ.get("DSHQUANT_REQ_TIMEOUT", "30"))
    return _o(self, *a, **kw)


requests.sessions.Session.request = _p

CACHE = BASE / "data" / "cache"
CSV_PATH = CACHE / "delisted_list.csv"
FAILED = BASE / "logs" / "delisted_baidu_failed.csv"
SINCE = "2010-01-01"          # 与主库起点一致（原脚本写 2019，主库已补到 2010）


def log(msg):
    print("[%s] %s" % (datetime.now().strftime("%H:%M:%S"), msg), flush=True)


def to_std(code6: str):
    c = str(code6).strip().zfill(6)
    if c[0] in ("6", "9"):
        return c + ".SH"
    if c[0] in ("0", "2", "3"):
        return c + ".SZ"
    if c[0] in ("4", "8"):
        return c + ".BJ"
    return None


def build_list():
    """akshare 交易所退市名单  data/cache/delisted_list.csv（统一列名，供本脚本与原 baostock 脚本共用）"""
    import akshare as ak
    rows = []
    try:
        sh = ak.stock_info_sh_delist()
        for _, r in sh.iterrows():
            rows.append({"code": str(r.iloc[0]).zfill(6), "公司简称": str(r.iloc[1]).strip(),
                         "上市日期": str(r.iloc[2])[:10], "终止上市日期": "",
                         "暂停上市日期": str(r.iloc[3])[:10]})
    except Exception as e:
        log("[warn] 沪市名单失败: %s" % str(e)[:60])
    try:
        sz = ak.stock_info_sz_delist()
        for _, r in sz.iterrows():
            rows.append({"code": str(r.iloc[0]).zfill(6), "证券简称": str(r.iloc[1]).strip(),
                         "上市日期": str(r.iloc[2])[:10], "终止上市日期": str(r.iloc[3])[:10],
                         "暂停上市日期": ""})
    except Exception as e:
        log("[warn] 深市名单失败: %s" % str(e)[:60])
    if not rows:
        log("名单为空，未覆盖 CSV")
        return []
    CACHE.mkdir(parents=True, exist_ok=True)
    with open(CSV_PATH, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["code", "公司简称", "证券简称", "上市日期", "终止上市日期", "暂停上市日期"])
        w.writeheader()
        for r in rows:
            w.writerow(r)
    log("名单已生成: %d 只  %s" % (len(rows), CSV_PATH))
    return rows


def load_targets(dry_run=False, limit=None):
    if not CSV_PATH.exists():
        build_list()
    out = []
    with open(CSV_PATH, encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            std = to_std(row.get("code") or "")
            if not std:
                continue
            end = (row.get("终止上市日期") or "").strip() or (row.get("暂停上市日期") or "").strip()
            if not end or end < SINCE:
                continue
            name = (row.get("公司简称") or row.get("证券简称") or "").strip()
            out.append({"code": std, "name": name, "end": end[:10],
                        "start": max((row.get("上市日期") or SINCE)[:10], SINCE)})
    seen, uniq = set(), []
    for t in out:
        if t["code"] not in seen:
            seen.add(t["code"]); uniq.append(t)
    if limit:
        uniq = uniq[:limit]
    log("退市目标（2010 后终止/暂停上市）: %d 只" % len(uniq))
    return uniq


def fetch_one(t):
    """百度日线  标准列 DataFrame（复用 a-stock-data skill；不写库，由主线程统一写）"""
    import io
    import pandas as pd
    from data import astock_skill as sk
    code = t["code"]
    r = sk.baidu_kline_with_ma(code[:6])
    if not isinstance(r, dict) or not r.get("rows"):
        return (code, None, "no-rows")
    df = pd.read_csv(io.StringIO("\n".join(r["rows"])), header=None, names=r["keys"])
    df["date"] = df["time"].astype(str)
    df = df[(df["date"] >= t["start"]) & (df["date"] <= t["end"])]
    if df.empty:
        return (code, None, "empty-in-range")
    out = pd.DataFrame({
        "date": df["date"],
        "open": pd.to_numeric(df["open"], errors="coerce"),
        "high": pd.to_numeric(df["high"], errors="coerce"),
        "low": pd.to_numeric(df["low"], errors="coerce"),
        "close": pd.to_numeric(df["close"], errors="coerce"),
        "volume": pd.to_numeric(df["volume"], errors="coerce"),
        "amount": pd.to_numeric(df["amount"], errors="coerce"),
        "turn": pd.to_numeric(df["turnoverratio"], errors="coerce"),   # 百度 turnoverratio 已是百分比
    }).sort_values("date").reset_index(drop=True)
    out["preclose"] = out["close"].shift(1)
    out["pct_chg"] = (out["close"] / out["preclose"] - 1.0) * 100.0     # 百分比（与主库口径一致）
    out["is_st"] = 0
    out = out[["date", "open", "high", "low", "close", "preclose", "volume",
               "amount", "turn", "pct_chg", "is_st"]]
    return (code, out, None)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--build-list", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--workers", type=int, default=3)
    args = ap.parse_args()
    if args.build_list:
        build_list()
        return 0
    targets = load_targets(limit=args.limit or (5 if args.dry_run else None))
    if not targets:
        return 0
    from data.cache import DailyCache
    from data.ro_connect import connect_ro                      # ★R47：只读连接统一入口
    cache = DailyCache()
    # ★R47：该连接只做 SELECT DISTINCT code ⇒ 走只读入口（原为读写打开）。
    #   ★本文件带 UTF-8 BOM ⇒ 用 utf-8 读源码的 AST 扫描器**一直跳过它**（R45/R46 两轮都没扫到）；
    #   守卫已改用 utf-8-sig（R47），这类盲区不会再出现。
    con = connect_ro(str(cache.db_path), timeout=60)
    have = {r[0] for r in con.execute("SELECT DISTINCT code FROM daily_bar")}
    con.close()
    todo = [t for t in targets if t["code"] not in have]
    log("库内已有 %d 只；本轮待补 %d 只；workers=%d" % (len(targets) - len(todo), len(todo), args.workers))
    if args.dry_run:
        todo = todo[:5]
    if not todo:
        log("无待补标的")
        return 0
    t0, ok, fail, rows_total = time.time(), 0, [], 0
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(fetch_one, t): t for t in todo}
        for i, fu in enumerate(as_completed(futs), 1):
            t = futs[fu]
            try:
                code, df, err = fu.result()
            except Exception as e:
                code, df, err = t["code"], None, "%s: %s" % (type(e).__name__, str(e)[:60])
            if df is None or df.empty:
                fail.append((code, err or "empty"))
                with open(FAILED, "a", encoding="utf-8") as f:
                    f.write("%s,%s,%s\n" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), code, err))
            else:
                if not args.dry_run:
                    cache.put_daily(code, df, adjust="qfq", source="baidu-qfq")
                ok += 1; rows_total += len(df)
                if i <= 5 or i % 25 == 0:
                    log("  [%d/%d] %s %s  %d 行 %s~%s" % (i, len(todo), code, t["name"],
                        len(df), df["date"].min(), df["date"].max()))
    log("完成: 成功 %d / 失败 %d，共写 %d 行，耗时 %.1f 分钟" % (ok, len(fail), rows_total, (time.time()-t0)/60))
    if fail:
        log("失败样例: %s" % fail[:8])
    return 0 if not fail else 1


if __name__ == "__main__":
    sys.exit(main())
