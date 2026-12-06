# -*- coding: utf-8 -*-
"""data/backfill_delisted_hist.py — 退市股 2000 起历史回补（baostock · **严格 2 并发** · 锚点对齐）

背景（总指挥 2026-09-14：补全 2000-01-01 至今全部所需数据）：
  · delisted_list.csv 367 只退市/暂停上市股中，**115 只库内完全没有数据**、
    **251 只有数据但起点 ≥2010**（缺 2000-2009）→ 2000 年代回测仍带幸存者偏差。
  · 新浪（akshare）不返回退市股历史（实测 600001 JSONDecodeError）；
    百度只回最近 2000 根（约 8 年，截断）；**baostock 可拉退市股全历史**（实测
    600068 2000-01-04 起 2662 行、600001 2000-01-04 起 2413 行）。

风控约束（总指挥指令）：baostock 仅 2 并发（multiprocessing.Pool(2)，baostock 线程不安全），
  限速 0.12s（fetcher 内置）+ 分页 4 年/次（避免长区间被 15s socket 超时截断，实测
  000939 单次 11 年区间被截成 2000 行）。

源纯度 + 锚点（关键）：
  · 库内无数据的代码：直接用 baostock qfq 落库（source='baostock'），不存在混源。
  · 库内已有 2010+ 数据（akshare 新浪 qfq）的代码：**只补 2010 之前**，并做锚点归一——
    k = P_db(库内首日) / P_baostock(同一天)，用 k 缩放 baostock 的 OHLC/preclose，
    使补入段与既有段在同一复权基准上无缝衔接（同 backfill_hist_bars.py 的锚点思路）。
    k 落在 [1/50, 50] 之外视为可疑 → 不写库、记入报告（宁缺勿错）。

用法：
  python data/backfill_delisted_hist.py --dry-run          # 盘目标，只读
  python data/backfill_delisted_hist.py --workers 2        # 全量（断点续传；workers 上限 2）
  python data/backfill_delisted_hist.py --status
输出：logs/backfill_delisted_hist.log / _done.txt / _failed.csv
     report/backfill_delisted_hist_report.json
"""
import argparse
import csv
import json
import multiprocessing as mp
import os
import sqlite3
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

CACHE = BASE / "data" / "cache"
BARS_DB = CACHE / "bars.db"
DL_CSV = CACHE / "delisted_list.csv"
LOG_FILE = BASE / "logs" / "backfill_delisted_hist.log"
DONE_FILE = BASE / "logs" / "backfill_delisted_hist_done.txt"
FAILED_CSV = BASE / "logs" / "backfill_delisted_hist_failed.csv"
REPORT = BASE / "report" / "backfill_delisted_hist_report.json"

SINCE = os.environ.get("DSHQUANT_DELISTED_SINCE", "2000-01-01")
MAX_WORKERS = 2                 # 总指挥指令：baostock 严格 2 并发
PAGE_YEARS = 3                  # 分页跨度（规避长区间超时截断；baostock 长区间实测会 10002007 网络接收错误）
ANCHOR_TOL_DAYS = 7
K_MIN, K_MAX = 0.02, 50.0


def log(msg):
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def to_std(code6):
    c = str(code6).strip().zfill(6)
    if c[0] in ("6", "9"):
        return c + ".SH"
    if c[0] in ("0", "2", "3"):
        return c + ".SZ"
    return None      # 4/8 北交所：baostock 不覆盖


def targets():
    """退市目标：终止/暂停上市日 >= SINCE；start = max(SINCE, 上市日)"""
    out = []
    if not DL_CSV.exists():
        return out
    with open(DL_CSV, encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            std = to_std(row.get("code") or "")
            if not std:
                continue
            end = (row.get("终止上市日期") or "").strip() or (row.get("暂停上市日期") or "").strip()
            if not end or end[:10] < SINCE:
                continue
            ipo = (row.get("上市日期") or "").strip()[:10]
            start = max(SINCE, ipo) if ipo and ipo >= "1990-01-01" else SINCE
            out.append({"code": std, "name": (row.get("公司简称") or row.get("证券简称") or "").strip(),
                        "start": start, "end": end[:10]})
    seen, uniq = set(), []
    for t in out:
        if t["code"] not in seen:
            seen.add(t["code"]); uniq.append(t)
    return uniq


def _ro(path):
    return sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True, timeout=20)


def db_state(code):
    """库内现状：(首日, 末日, 行数) 或 None"""
    try:
        con = _ro(BARS_DB)
        r = con.execute("SELECT MIN(date), MAX(date), COUNT(*) FROM daily_bar "
                        "WHERE code=? AND adjust='qfq'", (code,)).fetchone()
        con.close()
        return r if r and r[0] else None
    except Exception:
        return None


def _add_days(day, n):
    try:
        return (datetime.strptime(day[:10], "%Y-%m-%d") + timedelta(days=n)).strftime("%Y-%m-%d")
    except Exception:
        return day


def _fetch_paged(code, start, end):
    """分页拉取（baostock 单次长区间会被 socket 超时截断）"""
    import pandas as pd
    from data.fetcher_baostock import fetch_daily
    frames, s = [], start
    while s <= end:
        e = min(_add_days(s, int(PAGE_YEARS * 365.25)), end)
        try:
            df = fetch_daily(code, start_date=s, end_date=e, adjust="qfq")
        except Exception as ex:
            return None, f"{type(ex).__name__}:{str(ex)[:60]}"
        if df is not None and not df.empty:
            frames.append(df)
        s = _add_days(e, 1)
        time.sleep(0.2)
    if not frames:
        return None, "empty"
    out = pd.concat(frames, ignore_index=True)
    out = out.drop_duplicates(subset=["date"]).sort_values("date").reset_index(drop=True)
    return out, None


def worker(t):
    """子进程：只取数返回（baostock 线程不安全 → 进程隔离；写库统一在主进程）"""
    code, start, end = t["code"], t["start"], t["end"]
    st = db_state(code)
    need_pre2010_only = bool(st and st[0] >= "2010-01-01")
    fetch_end = end
    if need_pre2010_only:
        # 只补 2010 之前（+锚点日后 7 天用于求 k）
        fetch_end = min(_add_days(st[0], ANCHOR_TOL_DAYS), end)
    df, err = _fetch_paged(code, start, fetch_end)
    if df is None:
        return {"code": code, "name": t["name"], "status": "fail", "err": err, "mode": "pre2010" if need_pre2010_only else "full"}
    return {"code": code, "name": t["name"], "df": df, "db": st,
            "mode": "pre2010" if need_pre2010_only else "full", "status": "ok"}


def _put(cache, code, df):
    """写库 + 锁重试（与 pre-2010 回补并行时会撞 SQLite 写锁）"""
    last = None
    for attempt in range(4):
        try:
            return cache.put_daily(code, df, adjust="qfq", source="baostock")
        except sqlite3.OperationalError as e:
            last = e
            if "locked" in str(e).lower() and attempt < 3:
                time.sleep(1.0 * (attempt + 1))
                continue
            raise
    raise last


def store(res):
    """主进程写库：锚点归一（仅补 2010 之前时）+ put_daily"""
    import pandas as pd
    from data.cache import DailyCache
    code, df, st, mode = res["code"], res["df"], res["db"], res["mode"]
    cache = DailyCache()
    info = {"code": code, "name": res["name"], "mode": mode}
    if mode == "full":
        n = _put(cache, code, df)
        info.update({"rows": n, "start": str(df["date"].min()), "end": str(df["date"].max()),
                     "k": None, "status": "ok"})
        return info
    # 只补 2010 前：锚点 k
    anchor_db_date = st[0]
    row = None
    try:
        con = _ro(BARS_DB)
        row = con.execute("SELECT close FROM daily_bar WHERE code=? AND date=? AND adjust='qfq'",
                          (code, anchor_db_date)).fetchone()
        con.close()
    except Exception:
        row = None
    if not row or not row[0]:
        # 退一步：用库内首行前 7 日内任一有 baostock 价的日子
        cand = df[(df["date"] >= _add_days(anchor_db_date, -ANCHOR_TOL_DAYS)) &
                  (df["date"] <= _add_days(anchor_db_date, ANCHOR_TOL_DAYS))]
        if cand.empty:
            info.update({"status": "no-anchor"}); return info
        anchor_db_date = str(cand.iloc[0]["date"])
        p_bs = float(cand.iloc[0]["close"])
        p_db = None
        try:
            con = _ro(BARS_DB)
            r2 = con.execute("SELECT close FROM daily_bar WHERE code=? AND date=? AND adjust='qfq'",
                             (code, anchor_db_date)).fetchone()
            con.close()
            p_db = float(r2[0]) if r2 and r2[0] else None
        except Exception:
            p_db = None
        if not p_db:
            info.update({"status": "no-anchor"}); return info
    else:
        p_db = float(row[0])
        hit = df[df["date"] == anchor_db_date]
        if hit.empty:
            info.update({"status": "no-anchor"}); return info
        p_bs = float(hit.iloc[0]["close"])
    if not p_bs:
        info.update({"status": "no-anchor"}); return info
    k = p_db / p_bs
    if not (K_MIN <= k <= K_MAX):
        info.update({"status": "k-outlier", "k": round(k, 4)}); return info
    pre = df[df["date"] < anchor_db_date].copy()
    if pre.empty:
        info.update({"status": "nothing-to-add"}); return info
    for col in ("open", "high", "low", "close", "preclose"):
        pre[col] = pd.to_numeric(pre[col], errors="coerce") * k
    n = _put(cache, code, pre[["date", "open", "high", "low", "close", "preclose",
                               "volume", "amount", "turn", "pct_chg", "is_st"]])
    info.update({"rows": n, "start": str(pre["date"].min()), "end": str(pre["date"].max()),
                 "k": round(k, 6), "anchor_db": anchor_db_date, "p_db": p_db, "p_bs": round(p_bs, 6),
                 "status": "ok"})
    return info


def done_set():
    if not DONE_FILE.exists():
        return set()
    return {l.strip() for l in DONE_FILE.read_text(encoding="utf-8").splitlines() if l.strip()}


def run(workers=MAX_WORKERS, dry_run=False, limit=None, shard=0, shards=1):
    ts = targets()
    done = done_set()
    todo = [t for t in ts if t["code"] not in done]
    if shards > 1:                      # 分片：两个独立进程各跑一片 = 严格 2 并发（禁命名管道环境无 Pool）
        todo = [t for i, t in enumerate(todo) if i % shards == shard]
    if limit:
        todo = todo[:limit]
    log(f"退市目标 {len(ts)} 只（自 {SINCE}）；已完成 {len(done)}；本片待补 {len(todo)}"
        f"（shard {shard}/{shards}）" + (" [DRY-RUN]" if dry_run else ""))
    if dry_run:
        for t in todo[:12]:
            st = db_state(t["code"])
            log(f"  [dry] {t['code']} {t['name']} {t['start']}~{t['end']} 库内="
                f"{(str(st[0]) + '~' + str(st[1]) + f' ({st[2]}行)') if st else '无'}")
        return 0
    if not todo:
        log("无待补目标")
        return 0
    # ★本机禁用命名管道（WinError 5）→ multiprocessing.Pool 不可用；
    #   改用「两个独立进程 + 分片」实现严格 2 并发（baostock 线程不安全，必须进程隔离）
    t0 = time.time()
    results, fails = [], []
    for i, t in enumerate(todo, 1):
        try:
            res = worker(t)
        except Exception as e:
            res = {"code": t["code"], "name": t.get("name", ""), "status": "fail",
                   "err": f"{type(e).__name__}:{str(e)[:60]}", "mode": ""}
        if res.get("status") != "ok":
            fails.append((res["code"], res.get("err") or res.get("status")))
            log(f"  [{i}/{len(todo)}] {res['code']} 取数失败: {res.get('err') or res.get('status')}")
            continue
        try:
            info = store(res)
        except Exception as e:
            info = {"code": res["code"], "name": res.get("name", ""), "mode": res.get("mode"),
                    "status": f"write-fail:{type(e).__name__}:{str(e)[:50]}"}
        results.append(info)
        if info.get("status") == "ok":
            with open(DONE_FILE, "a", encoding="utf-8") as f:
                f.write(info["code"] + "\n")
            log(f"  [{i}/{len(todo)}] {info['code']} {info.get('name','')} [{info['mode']}] "
                f"+{info.get('rows')} 行 {info.get('start')}~{info.get('end')}"
                + (f" k={info.get('k')}" if info.get("k") else ""))
        else:
            fails.append((info["code"], info["status"]))
            log(f"  [{i}/{len(todo)}] {info['code']} 未写入: {info['status']}"
                + (f" k={info.get('k')}" if info.get("k") else ""))
        if i % 10 == 0:
            el = max(time.time() - t0, 1e-6)
            log(f"[进度] {i}/{len(todo)} 成功{sum(1 for r in results if r.get('status')=='ok')} "
                f"失败{len(fails)} 速率{i/el:.3f}只/s 剩余约{(len(todo)-i)/(i/el)/60:.0f}分钟")
    el = (time.time() - t0) / 60
    ok_n = sum(1 for r in results if r.get("status") == "ok")
    rows = sum(r.get("rows", 0) or 0 for r in results)
    log(f"== 完成 == 成功 {ok_n} 只 / 写入 {rows:,} 行 / 失败或跳过 {len(fails)}，耗时 {el:.1f} 分钟")
    if fails:
        with open(FAILED_CSV, "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f); w.writerow(["code", "reason"]); w.writerows(fails)
        log(f"失败清单 → {FAILED_CSV.name}（{len(fails)} 只，前 10: {fails[:10]}）")
    REPORT.parent.mkdir(exist_ok=True)
    REPORT.write_text(json.dumps({
        "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "since": SINCE,
        "targets": len(ts), "todo": len(todo), "ok": ok_n, "rows": rows,
        "failed": fails, "items": results, "minutes": round(el, 1),
    }, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    return 0 if not fails else 1


def status():
    ts = targets(); done = done_set()
    print(f"退市目标 {len(ts)} | 已完成 {len(done)} | 剩余 {max(0, len(ts)-len(done))}")
    if FAILED_CSV.exists():
        print(f"失败清单: {FAILED_CSV.name}（{len(FAILED_CSV.read_text(encoding='utf-8').splitlines())-1} 只）")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=MAX_WORKERS,
                    help="保留参数（本机禁命名管道，Pool 不可用；并发=启动 2 个进程各带 --shard）")
    ap.add_argument("--shard", type=int, default=0, help="分片序号（0 起）")
    ap.add_argument("--shards", type=int, default=1, help="分片总数；2 = 严格 2 并发")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--status", action="store_true")
    args = ap.parse_args()
    if args.status:
        status(); return 0
    return run(workers=args.workers, dry_run=args.dry_run, limit=args.limit,
               shard=args.shard, shards=max(1, args.shards))


if __name__ == "__main__":
    sys.exit(main())
