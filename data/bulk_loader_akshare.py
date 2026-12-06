# -*- coding: utf-8 -*-
"""data/bulk_loader_akshare.py  全市场批量日线下载器（AkShare 备源  新浪）

定位：Baostock 被风控拉黑/不可用时兜底。取数走 data/fetcher_akshare.ensure_daily()
      （日线备源 = 新浪 stock_zh_a_daily，绕开被 TLS 指纹封锁的东财 push2his）。

与 bulk_loader.py 同设计：断点续传 / 单实例锁 / 进度日志 / 失败清单 / 连续失败熔断。

源纯度铁律：本 loader 只处理「库里没有任何数据」或「已有数据全部来自 akshare」的代码，
  绝不碰 source='baostock' 的代码  两个源的前复权基准不同，混用会产生虚假收益断层
  （同 backfill_hist_bars.py 里 Tushare/baostock 锚点问题的同类风险）。

起点：环境变量 DSHQUANT_BULK_SINCE 覆盖（默认 2019-01-01；2010-2018 补拉传 2010-01-01）
终点：环境变量 DSHQUANT_BULK_END 覆盖（缺省取库内 bar_meta 最大 end_date = 已入库的最后交易日）

断点续传（2026-09-12 修复）：
  旧写法 `ensure_daily(code, START_DATE, None, ...)` 让 covers() 两个条件同时恒不成立 
     start 固定 2019-01-01，而库内真实首日多为 2019-01-02（1/1 休市） start 条件 False；
     end 缺省为「今天」，周末/节假日跑批时 > 最后交易日  end 条件 False。
  于是每轮把整池 5562 只重下一遍，「断点续传」名存实亡（上一轮 20:23 重启即从零重下）。
  现在： 终点锚定最后交易日； 覆盖判定用「本轮 START_DATE 与上市日的较晚者 + 容差」，
  既能跳过已覆盖的（毫秒级本地命中），又不会把次新股误判成「缺 2010-2018 历史」而每轮重下。

执行方式：默认多进程（Pool）；若本机命名管道被安全策略禁用（WinError 5）自动降级线程并发
  取数是 HTTP I/O 密集，线程与进程等效，且不依赖管道。

用法：
  python data/bulk_loader_akshare.py --limit 20      # 小样本测试
  python data/bulk_loader_akshare.py --workers 2     # 全量（断点续传）
  python data/bulk_loader_akshare.py --status        # 查看进度
"""
import argparse
import os
import sqlite3
import sys
import time
from datetime import datetime, timedelta
from multiprocessing import Pool
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.cache import DailyCache
from data.ro_connect import connect_ro                    # noqa: E402  ★R47：只读统一入口（WAL 安全）
from data.fetcher_akshare import ensure_daily

SOURCE = "akshare"
START_DATE = os.environ.get("DSHQUANT_BULK_SINCE", "2019-01-01")
DEFAULT_WORKERS = 2          # 新浪同样对并发敏感：2 进程最稳
CHECKPOINT_EVERY = 50
LOG_FILE = BASE / "logs" / "bulk_akshare.log"
PROGRESS_FILE = BASE / "logs" / "bulk_akshare_progress.txt"
FAILED_CSV = BASE / "logs" / "bulk_akshare_failed.csv"
LOCK_FILE = BASE / "logs" / "bulk_akshare.lock"
CONSEC_FAIL_TRIGGER = 20
BREAK_PAUSE_SEC = 300
MAX_BREAK_ROUNDS = 3
# 上市日容差（自然日）：库内首日通常比「请求起点或上市日」晚 1~几天（非交易日/停牌），
# 不留容差会把已覆盖的票误判成未覆盖  每轮重下。
IPO_TOL_DAYS = int(os.environ.get("DSHQUANT_BULK_IPO_TOL", "10"))
_IPO_MAP = None


def _resolve_end():
    """本次要补到的终点（YYYY-MM-DD）。

    不能缺省用「今天」：covers() 要求 meta.end_date >= end，而周末/节假日跑批时
    最后交易日 < 今天  条件恒 False  每轮全池重下（原「断点续传失效」的一半原因）。
    优先级：DSHQUANT_BULK_END > 库内 bar_meta 最大 end_date（= 已入库的最后交易日）> 今天。
    """
    env = os.environ.get("DSHQUANT_BULK_END")
    if env:
        return env
    try:
        # ★R47：原**硬写** mode=ro&immutable=1 —— bars.db 是 WAL 库，immutable 会**静默漏读**
        #   未 checkpoint 的 -wal（D1【BLOCKER】同款）⇒ 改走统一只读入口（守卫后回落 mode=ro）。
        con = connect_ro(BASE / "data/cache/bars.db", timeout=10)
        row = con.execute("SELECT MAX(end_date) FROM bar_meta WHERE adjust='qfq'").fetchone()
        con.close()
        if row and row[0]:
            return str(row[0])
    except Exception:
        pass
    return datetime.now().strftime("%Y-%m-%d")


END_DATE = _resolve_end()


def _ipo_map():
    """6 位代码 -> 上市日（data/cache/stock_basic.db；缺失则该票退化为只按 START_DATE 判断）"""
    global _IPO_MAP
    if _IPO_MAP is None:
        _IPO_MAP = {}
        try:
            con = connect_ro(BASE / "data/cache/stock_basic.db", timeout=10)   # ★R47：同上（原硬写 immutable）
            for code, ipo in con.execute("SELECT code, ipo_date FROM stock_basic"):
                if ipo:
                    _IPO_MAP[str(code)[:6]] = str(ipo)[:10]
            con.close()
        except Exception:
            pass
    return _IPO_MAP


def _add_days(day, n):
    try:
        return (datetime.strptime(day, "%Y-%m-%d") + timedelta(days=n)).strftime("%Y-%m-%d")
    except Exception:
        return day


def _expected_start(code):
    """该票「按本轮 START_DATE 与自身上市日」应覆盖到的最早日期。

    有上市日才能区分两种情况（否则二选一：要么误重下晚上的票，要么漏补老票的历史）：
       老票（2010 前上市）+ START_DATE=2010-01-01  期望 2010-01-01；库内只有 2019 起  判未覆盖  补
       次新股（2021 上市）+ START_DATE=2010-01-01  期望 2021-xx-xx；库内已有  判已覆盖  跳过
    """
    ipo = _ipo_map().get(str(code)[:6]) or ""
    return max(START_DATE, ipo) if ipo else START_DATE


def _covered(code, cache):
    """库里是否已覆盖本轮要的区间  是则本地命中（毫秒级），不打网络"""
    try:
        meta = cache.get_meta(code, "qfq")
    except Exception:
        return False
    if not meta or not meta.get("start_date") or not meta.get("end_date"):
        return False
    return (str(meta["start_date"]) <= _add_days(_expected_start(code), IPO_TOL_DAYS)
            and str(meta["end_date"]) >= END_DATE)


def _since_for(code, cache):
    """取数起点：本轮 START_DATE 与库内已有首日的较早者（保证是「往前补」而非只补尾巴）"""
    try:
        meta = cache.get_meta(code, "qfq")
        s = (meta or {}).get("start_date")
        if s and str(s) < START_DATE:
            return str(s)
    except Exception:
        pass
    return START_DATE


def log(msg):
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def _pid_alive(pid):
    try:
        import subprocess
        r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV"],
                           capture_output=True, timeout=15)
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


def to_ts_code(code6: str) -> str:
    """6 位代码  项目 ts_code（含北交所）"""
    c = str(code6).strip().zfill(6)
    if c[0] == "6":
        return c + ".SH"
    if c[0] in ("0", "3"):
        return c + ".SZ"
    if c[0] in ("4", "8", "9"):
        return c + ".BJ"
    return c + ".SZ"


def load_universe(limit=None, start=0):
    """全市场股票列表：AkShare stock_info_a_code_name（含北交所）"""
    import akshare as ak
    df = ak.stock_info_a_code_name()
    df = df.rename(columns={"code": "code6"})
    df["code6"] = df["code6"].astype(str).str.zfill(6)
    df = df[df["code6"].str.match(r"^[036489]\d{5}$")]
    df["ts_code"] = df["code6"].map(to_ts_code)
    df = df.drop_duplicates("ts_code").reset_index(drop=True)
    total = len(df)
    if start > 0:
        df = df.iloc[start:]
    if limit:
        df = df.head(limit)
    log(f"股票池(AkShare): 共 {total} 只（沪深+北交所），本次处理 {len(df)} 只（start={start}, limit={limit or '全量'}）")
    return df, total


def _owned_source(code: str, cache) -> str:
    """该代码现有数据的来源集合（'' 表示无数据）"""
    try:
        con = sqlite3.connect(str(cache.db_path))
        rows = con.execute("select distinct source from daily_bar where code=?", (code,)).fetchall()
        con.close()
        return ",".join(sorted(str(r[0]) for r in rows if r[0]))
    except Exception:
        return ""


def _worker(code: str):
    """单只下载（源纯度保护 + 真断点续传：已覆盖的直接本地命中）"""
    cache = DailyCache()
    owned = _owned_source(code, cache)
    if owned and SOURCE not in owned:
        return (code, "skip", f"owned-by:{owned}")
    if owned and SOURCE in owned and "baostock" in owned:
        return (code, "skip", "mixed-source")
    if _covered(code, cache):
        return (code, "skip", "covered")
    last_err = None
    for attempt in range(3):
        try:
            df = ensure_daily(code, _since_for(code, cache), END_DATE, "qfq",
                              cache=cache, retries=2)
            if df is None or df.empty:
                return (code, "empty", None)
            return (code, "ok", None)
        except Exception as e:
            last_err = str(e)[:60]
            time.sleep(1.5 * (2 ** attempt))
    return (code, "fail", last_err)


def _append_failed(code, reason):
    try:
        with open(FAILED_CSV, "a", encoding="utf-8") as f:
            f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S},{code},{reason}\n")
    except Exception:
        pass


def _consume(iterable, on_result):
    """消费结果流（三种执行路径共用）；on_result 返回 ABORT 时中断"""
    for i, res in enumerate(iterable):
        if on_result(res, i) == "ABORT":
            return "ABORT"
    return None


def _run_process(codes, workers, on_result):
    """多进程（原有行为）。命名管道被环境禁用时返回 FALLBACK 交调用方降级。"""
    try:
        with Pool(workers) as pool:
            return _consume(pool.imap_unordered(_worker, codes, chunksize=4), on_result)
    except (PermissionError, OSError) as e:
        log(f"[warn] 多进程启动失败（{type(e).__name__}: {str(e)[:60]}）")
        return "FALLBACK"


def _run_thread(codes, workers, on_result):
    """线程并发（I/O 密集等效；Windows 沙箱常禁命名管道，此路径不受影响）"""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(_worker, c) for c in codes]
        return _consume((f.result() for f in as_completed(futs)), on_result)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--start", type=int, default=0)
    ap.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
    ap.add_argument("--exec-mode", choices=("auto", "process", "thread"), default="auto",
                    help="并发方式：auto=优先多进程、管道被禁自动降级线程（默认）")
    ap.add_argument("--status", action="store_true")
    args = ap.parse_args()

    if args.status:
        print(PROGRESS_FILE.read_text(encoding="utf-8") if PROGRESS_FILE.exists() else "尚无 AkShare 批量进度")
        return 0

    if not acquire_lock():
        log("另一个 bulk_loader_akshare 实例正在运行（单实例锁），本次拒绝启动。")
        return 2

    lst, total = load_universe(args.limit, args.start)
    codes = lst["ts_code"].tolist()
    if not codes:
        release_lock()
        return 0

    t0 = time.time()
    done = skip = 0
    fail = []
    consecutive = 0
    break_rounds = 0

    def handle(res):
        nonlocal done, skip, consecutive, break_rounds
        if res[1] == "ok":
            done += 1; consecutive = 0
        elif res[1] == "skip":
            skip += 1; consecutive = 0
        else:
            fail.append((res[0], res[2] or res[1]))
            _append_failed(res[0], res[2] or res[1])
            consecutive += 1
            if consecutive >= CONSEC_FAIL_TRIGGER:
                break_rounds += 1
                log(f"连续失败 {consecutive} 只  熔断暂停 {BREAK_PAUSE_SEC//60} 分钟（第 {break_rounds} 轮）")
                time.sleep(BREAK_PAUSE_SEC)
                consecutive = 0
                if break_rounds >= MAX_BREAK_ROUNDS:
                    log(f"连续 {MAX_BREAK_ROUNDS} 轮熔断  保存进度退出")
                    PROGRESS_FILE.write_text(
                        f"熔断退出 {datetime.now():%H:%M:%S} | 成功 {done} 跳过 {skip} 失败 {len(fail)}\n"
                        + "\n".join(f"{c}: {r}" for c, r in fail[-20:]), encoding="utf-8")
                    return "ABORT"
        return None

    def on_result(res, i):
        """统一结果回调：计数/熔断 + 进度日志（进程/线程/串行三路径共用）"""
        ab = handle(res)
        if (i + 1) % CHECKPOINT_EVERY == 0 or (i + 1) == len(codes):
            el = time.time() - t0
            rate = (i + 1) / el if el else 0
            if rate:
                log(f"[进度] {i+1}/{len(codes)} 成功{done} 跳过{skip} 失败{len(fail)} "
                    f"速率{rate:.2f}只/s 剩余约{(len(codes)-i-1)/rate/60:.0f}分钟")
        return ab

    log(f"== 开始（起点 {START_DATE}，终点 {END_DATE}，源 {SOURCE}，"
        f"workers={args.workers}，并发 {args.exec_mode}）==")
    if args.workers > 1 and len(codes) > 1:
        mode = "process" if args.exec_mode == "auto" else args.exec_mode
        if mode == "process":
            got = _run_process(codes, args.workers, on_result)
            if got == "FALLBACK":
                log("[warn] 自动降级为线程并发（本机不允许创建命名管道）")
                mode = "thread"
            elif got == "ABORT":
                release_lock(); return 1
        if mode == "thread":
            if _run_thread(codes, args.workers, on_result) == "ABORT":
                release_lock(); return 1
    else:
        if _consume((_worker(c) for c in codes), on_result) == "ABORT":
            release_lock(); return 1

    el = time.time() - t0
    log(f"== 批量下载完成 == 处理 {len(codes)} 只，成功 {done}，跳过 {skip}（已覆盖/他源拥有），"
        f"失败 {len(fail)}，耗时 {el/60:.1f} 分钟，速率 {len(codes)/el:.2f} 只/s")
    if fail:
        log(f"失败清单（前 20）: {fail[:20]}")
    PROGRESS_FILE.write_text(
        f"最终 {datetime.now():%H:%M:%S} | 共 {total} 只 | 本次 {len(codes)} | 成功 {done} | 跳过 {skip} | 失败 {len(fail)}\n"
        + "\n".join(f"{c}: {r}" for c, r in fail[:20]), encoding="utf-8")
    release_lock()
    return 0 if not fail else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n已中断，锁已自动释放。")
        sys.exit(130)
