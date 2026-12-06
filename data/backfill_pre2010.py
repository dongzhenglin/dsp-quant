# -*- coding: utf-8 -*-
"""data/backfill_pre2010.py — 2000-01-01 起历史日线回补（新浪源 · 2 并发 · 断点续传 · 连续性校验）

背景（2026-09-14 总指挥：补全 2000-01-01 至今全部所需数据）：
  bars.db/daily_bar 现状 —— 2010-2019 全市场（akshare 新浪，5.8M 行）、2020+ 全市场，
  但 **2000-01-01 ~ 2009-12-31 只剩 1 只样例票**（每年 237~246 行）→
  2000 年代的长周期回测、跨周期对比（2005 股权分置 / 2008 危机）完全无数据。

方案：对「2010 年已在市」的代码，走 data/fetcher_akshare.ensure_daily（新浪 stock_zh_a_daily
      前复权）拉 [max(SINCE, 上市日), 库内末日]，**同源覆盖写回** daily_bar。
      · 库内 2010-2019 本就是新浪 qfq → 同源同基准，不存在跨源复权断层；
      · 仍按源纯度铁律：只处理「无数据」或「akshare 独占」的代码，跨源代码跳过（列清单另行处理）。

安全约束（总指挥指令：避免风控/拉黑）：
  · 新浪 2 并发（DEFAULT_WORKERS=2，可在命令行覆盖，但默认不高于 2）
  · 每只请求后 0.25~0.55s 抖动限速；连续失败 20 只 → 熔断暂停 5 分钟（最多 3 轮）
  · 全程不碰 baostock（本机该账号 2026-09-12 起被风控 10001011；退市股由百度/腾讯路线兜底）
  · 单实例锁 + 断点续传 + 失败清单

连续性校验（--verify）：写入后比对 logs/pre2010_continuity_baseline.json 里
  2010-01-04 / 2015-01-05 / 2019-12-31 / 2026-09-11 的 close/turn/amount，
  偏差 > 0.5% 视为复权基准漂移 → 写入报告（同源理论上应为 0 偏差）。

用法：
  python data/backfill_pre2010.py --status          # 进度
  python data/backfill_pre2010.py --dry-run         # 前 10 只，只读不写
  python data/backfill_pre2010.py --workers 2       # 全量（断点续传，可反复跑）
  python data/backfill_pre2010.py --verify          # 连续性校验（读基线快照）

环境变量：DSHQUANT_PRE2010_SINCE（默认 2000-01-01）、DSHQUANT_PRE2010_WORKERS（默认 2）
"""
import argparse
import json
import os
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

# 国内源直连：剥离系统代理（本机代理对 python 连接不稳，见 fetcher_akshare 注释）
for _k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(_k, None)

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

CACHE_DIR = BASE / "data" / "cache"
BARS_DB = CACHE_DIR / "bars.db"
STOCK_BASIC_DB = CACHE_DIR / "stock_basic.db"
DELISTED_CSV = CACHE_DIR / "delisted_list.csv"
LOG_FILE = BASE / "logs" / "backfill_pre2010.log"
PROGRESS_FILE = BASE / "logs" / "backfill_pre2010_done.txt"
FAILED_CSV = BASE / "logs" / "backfill_pre2010_failed.csv"
LOCK_FILE = BASE / "logs" / "backfill_pre2010.lock"
BASELINE = BASE / "logs" / "pre2010_continuity_baseline.json"
REPORT = BASE / "report" / "backfill_pre2010_report.json"

SINCE = os.environ.get("DSHQUANT_PRE2010_SINCE", "2000-01-01")
DEFAULT_WORKERS = int(os.environ.get("DSHQUANT_PRE2010_WORKERS", "2"))
IPO_TOL_DAYS = 15          # 库内首日通常晚于上市日 1~数天（非交易日/停牌）
CONSEC_FAIL_TRIGGER = 20
BREAK_PAUSE_SEC = 300
MAX_BREAK_ROUNDS = 3
SLEEP_RANGE = (0.25, 0.55)
_LOCK = threading.Lock()
_STATS = {"ok": 0, "skip": 0, "fail": 0, "empty": 0, "rows_pre2010": 0, "rows_total": 0}


def log(msg):
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def _add_days(day, n):
    from datetime import timedelta
    try:
        return (datetime.strptime(day, "%Y-%m-%d") + timedelta(days=n)).strftime("%Y-%m-%d")
    except Exception:
        return day


def _ro(db):
    return sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True, timeout=20)


def universe():
    """待补代码 = 「2010 年已在市」∪「上市日 < 2010」；返回 [(code, ipo_or_empty)]"""
    out = {}
    try:
        con = _ro(BARS_DB)
        # 排除指数行（SH.000300 / SH.000001 等，新浪个股接口不支持）——指数由 fetch_index_daily.py 维护
        for (code,) in con.execute(
                "SELECT DISTINCT code FROM daily_bar WHERE date < '2010-06-01' "
                "AND code NOT LIKE 'SH.%' AND code NOT LIKE 'SZ.%'"):
            out[str(code)] = ""
        con.close()
    except Exception as e:
        log(f"[warn] bars.db 读取失败: {e}")
    try:
        con = _ro(STOCK_BASIC_DB)
        for code, ipo in con.execute(
                "SELECT code, ipo_date FROM stock_basic WHERE ipo_date <> '' AND ipo_date < '2010-01-01'"):
            # ★上市日必须覆盖 bars.db 的占位 ""（否则 _covered 退化为「只能以 SINCE 判定」
            #   → 2000-2009 上市的新股回补后仍被判未覆盖，每轮重复下载）
            out[str(code)] = str(ipo)[:10]
        con.close()
    except Exception as e:
        log(f"[warn] stock_basic 读取失败: {e}")
    # 2010 前已退市/换股代码（新浪多无数据 → 会被记为 fail，交退市路线）也给上，便于出清单
    return sorted(out.items())


def _owned_sources(code):
    try:
        con = _ro(BARS_DB)
        rows = con.execute("SELECT DISTINCT source FROM daily_bar WHERE code=?", (code,)).fetchall()
        con.close()
        return {str(r[0]) for r in rows if r[0]}
    except Exception:
        return set()


def _meta(code):
    try:
        con = _ro(BARS_DB)
        r = con.execute("SELECT start_date, end_date, rows FROM bar_meta WHERE code=? AND adjust='qfq'",
                        (code,)).fetchone()
        con.close()
        return r
    except Exception:
        return None


def _covered(code):
    m = _meta(code)
    if not m or not m[0] or not m[1]:
        return False
    ipo = dict(_IPO_CACHE).get(code) or ""
    want_start = max(SINCE, ipo) if ipo else SINCE
    return str(m[0]) <= _add_days(want_start, IPO_TOL_DAYS)


_IPO_CACHE = []


def _pid_alive(pid):
    try:
        import subprocess
        r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV"],
                           capture_output=True, timeout=20)
        return str(pid) in r.stdout.decode("gbk", errors="ignore")
    except Exception:
        return False


def acquire_lock():
    try:
        if LOCK_FILE.exists():
            p = LOCK_FILE.read_text(encoding="utf-8").strip()
            if p.isdigit() and _pid_alive(int(p)):
                return False
        LOCK_FILE.write_text(str(os.getpid()), encoding="utf-8")
        return True
    except Exception:
        return True


def release_lock():
    try:
        LOCK_FILE.unlink()
    except Exception:
        pass


def _done_set():
    if not PROGRESS_FILE.exists():
        return set()
    return {l.strip() for l in PROGRESS_FILE.read_text(encoding="utf-8").splitlines() if l.strip()}


def work(code):
    """单只回补：源纯度 → 已覆盖 → 拉取 → 写库。返回 (code, status, detail)"""
    from data.cache import DailyCache
    owned = _owned_sources(code)
    if owned and "akshare" not in owned:
        return (code, "cross-source", ",".join(sorted(owned)))
    if _covered(code):
        return (code, "covered", None)
    m = _meta(code)
    db_start = (m[0] if m and m[0] else "2010-01-04")
    # 终点只写到 2010 初（DB 首日 + 7 自然日）：① 补齐 2000-2009 缺口；
    # ② 顺带把 2010-01-04 的 preclose/pct_chg（原首行必然为 NULL，且 1474 只全 NULL）
    #    用 shift(1) 链补上；③ 绝不触碰 2020+ 的 tencent 增量行，避免与日更管道抢源。
    end = _add_days(db_start, 7) if db_start < "2011-01-01" else db_start
    ipo = dict(_IPO_CACHE).get(code) or ""
    start = max(SINCE, ipo) if ipo else SINCE
    if start >= end:
        return (code, "covered", None)
    cache = DailyCache()
    last_err = None
    for attempt in range(3):
        try:
            df = _fetch(code, start, end, cache)
            if df is None or df.empty:
                return (code, "empty", None)
            pre = int((df["date"].astype(str) < "2010-01-01").sum())
            with _LOCK:
                _STATS["ok"] += 1
                _STATS["rows_total"] += len(df)
                _STATS["rows_pre2010"] += pre
            with open(PROGRESS_FILE, "a", encoding="utf-8") as f:
                f.write(code + "\n")
            time.sleep(SLEEP_RANGE[0] + (SLEEP_RANGE[1] - SLEEP_RANGE[0]) * (hash(code) % 100) / 100.0)
            return (code, "ok", f"{pre} 行(<=2009) / 共 {len(df)} 行")
        except Exception as e:
            last_err = f"{type(e).__name__}: {str(e)[:70]}"
            time.sleep(1.5 * (2 ** attempt))
    return (code, "fail", last_err)


def _fetch(code, start, end, cache):
    """新浪日线：直连 + 缓存写回（source=akshare，与库内 2010+ 同源）"""
    from data import fetcher_akshare as fa
    df = fa.fetch_daily(code, start=start, end=end, adjust="qfq", retries=2)
    if df is not None and not df.empty:
        cache.put_daily(code, df, adjust="qfq", source="akshare")
    return df


def run(workers=DEFAULT_WORKERS, dry_run=False, limit=None, force=False):
    global _IPO_CACHE
    uni = universe()
    _IPO_CACHE = uni
    todo = []
    for code, ipo in uni:
        if force:
            todo.append((code, ipo))
            continue
        if _covered(code):
            continue
        todo.append((code, ipo))
    if limit:
        todo = todo[:limit]
    done = _done_set()
    log(f"universe={len(uni)} 待补={len(todo)}（已完成记录 {len(done)}）SINCE={SINCE} workers={workers}"
        + (" [DRY-RUN]" if dry_run else ""))
    if dry_run:
        for code, ipo in todo[:10]:
            owned = _owned_sources(code) or {"(空库)"}
            m = _meta(code)
            log(f"  [dry] {code} ipo={ipo or '?'} 库内={m[0] if m else '-'}~{m[1] if m else '-'} owned={','.join(sorted(owned))}")
        return 0
    if not todo:
        log("无待补代码（全部已覆盖）")
        return 0
    t0 = time.time()
    fails, cross = [], []
    consecutive = break_rounds = 0
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        futs = {ex.submit(work, c): c for c, _ in todo}
        for i, fu in enumerate(as_completed(futs), 1):
            code = futs[fu]
            try:
                code, status, detail = fu.result()
            except Exception as e:
                code, status, detail = code, "fail", f"{type(e).__name__}: {str(e)[:70]}"
            if status == "ok":
                consecutive = 0
            elif status == "cross-source":
                cross.append((code, detail))
            elif status == "covered":
                with _LOCK:
                    _STATS["skip"] += 1
            elif status == "empty":
                with _LOCK:
                    _STATS["empty"] += 1
                fails.append((code, "empty"))
            else:
                with _LOCK:
                    _STATS["fail"] += 1
                fails.append((code, detail))
                consecutive += 1
                if consecutive >= CONSEC_FAIL_TRIGGER:
                    break_rounds += 1
                    log(f"⚠ 连续失败 {consecutive} 只 → 熔断暂停 {BREAK_PAUSE_SEC//60} 分钟（第 {break_rounds}/{MAX_BREAK_ROUNDS} 轮）")
                    time.sleep(BREAK_PAUSE_SEC)
                    consecutive = 0
                    if break_rounds >= MAX_BREAK_ROUNDS:
                        log("⚠ 熔断达上限 → 保存进度退出")
                        break
            if i % 25 == 0 or i == len(todo):
                el = max(time.time() - t0, 1e-6)
                log(f"[进度] {i}/{len(todo)} 成功{_STATS['ok']} 跳过{_STATS['skip']} 空{_STATS['empty']} "
                    f"失败{_STATS['fail']} 跨源{len(cross)} 速率{i/el:.2f}只/s "
                    f"剩余约{(len(todo)-i)/(i/el)/60:.0f}分钟 | 已回补<=2009 行 {_STATS['rows_pre2010']:,}")
    el = (time.time() - t0) / 60
    log(f"== 完成 == 成功 {_STATS['ok']} / <=2009 新增 {_STATS['rows_pre2010']:,} 行 / 总写入 {_STATS['rows_total']:,} 行 "
        f"/ 跳过 {_STATS['skip']} / 空 {_STATS['empty']} / 失败 {len(fails)} / 跨源跳过 {len(cross)}，耗时 {el:.1f} 分钟")
    if cross:
        log(f"跨源跳过（源纯度铁律，需另行走退市/跨源路线）: {len(cross)} 只 例: {[c for c, _ in cross[:8]]}")
    if fails:
        with open(FAILED_CSV, "w", encoding="utf-8", newline="") as f:
            f.write("code,reason\n")
            for c, r in fails:
                f.write(f"{c},{r}\n")
        log(f"失败清单 → {FAILED_CSV.name}（{len(fails)} 只，前 10: {fails[:10]}）")
    REPORT.parent.mkdir(exist_ok=True)
    REPORT.write_text(json.dumps({
        "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "since": SINCE, "workers": workers,
        "universe": len(uni), "todo": len(todo), "stats": _STATS,
        "cross_source": [c for c, _ in cross], "failed": fails[:200], "minutes": round(el, 1),
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0 if not fails else 1


def verify():
    """连续性校验：与基线快照比对（同源应 0 偏差）"""
    if not BASELINE.exists():
        print("无基线快照（logs/pre2010_continuity_baseline.json）→ 跳过")
        return 1
    base = json.loads(BASELINE.read_text(encoding="utf-8"))
    con = _ro(BARS_DB)
    worst, drift, checked = [], [], 0
    pre_rows = con.execute("SELECT COUNT(*) FROM daily_bar WHERE date < '2010-01-01'").fetchone()[0]
    pre_codes = con.execute("SELECT COUNT(DISTINCT code) FROM daily_bar WHERE date < '2010-01-01'").fetchone()[0]
    print(f"库内 2000-2009 行: {pre_rows:,} | 覆盖代码: {pre_codes}")
    for code, days in base.items():
        for dt, vals in days.items():
            r = con.execute("SELECT close, turn, amount FROM daily_bar WHERE code=? AND date=? AND adjust='qfq'",
                            (code, dt)).fetchone()
            if not r:
                continue
            checked += 1
            old = vals[0]
            if old and r[0]:
                dev = abs(r[0] / old - 1.0) * 100
                if dev > 0.5:
                    drift.append((code, dt, old, r[0], round(dev, 3)))
                worst.append((dev, code, dt))
    con.close()
    worst.sort(reverse=True)
    print(f"锚点校验 {checked} 个点；最大偏差 {worst[0][0]:.4f}%（{worst[0][1]} {worst[0][2]}）" if worst else "无锚点可校验")
    if drift:
        print(f"⚠ 复权基准漂移 {len(drift)} 点（>0.5%）: {drift[:6]}")
    else:
        print("✅ 连续性校验通过（全部锚点偏差 ≤0.5%，同源无漂移）")
    return 0


def status():
    uni = universe()
    done = _done_set()
    print(f"universe={len(uni)} | 已回补记录={len(done)} | 剩余≈{max(0, len(uni)-len(done))}")
    if FAILED_CSV.exists():
        n = len(FAILED_CSV.read_text(encoding="utf-8").splitlines()) - 1
        print(f"失败清单: {FAILED_CSV.name}（{n} 只）")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
    ap.add_argument("--limit", type=int)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true", help="忽略已覆盖判定，强制重拉")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--verify", action="store_true")
    args = ap.parse_args()
    if args.status:
        status(); return 0
    if args.verify:
        return verify()
    if args.workers > 2:
        log(f"[warn] workers={args.workers} > 2：新浪对并发敏感，默认建议 2（总指挥指令）")
    if not acquire_lock():
        log("另一个 backfill_pre2010 实例在跑（单实例锁）→ 退出")
        return 2
    try:
        return run(workers=args.workers, dry_run=args.dry_run, limit=args.limit, force=args.force)
    finally:
        release_lock()


if __name__ == "__main__":
    sys.exit(main())
