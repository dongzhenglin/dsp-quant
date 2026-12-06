# -*- coding: utf-8 -*-
"""data/bulk_loader_astock.py - 全市场日线全量重装（2010-01-01 起，a-stock-data 通道）

目标：把 bars.db 重建为「全市场  2010-01-01 ~ 今」的**单源**前复权日线库，
      供回测/因子从 2019 前延伸到 17 年（2010-2026）。

数据源决策（2026-09-12 逐源实测；原始证据见 docs/a-stock-data-全量行情接入.md）：
  [x] a-stock-data 1.1 mootdx / 通达信 bars -- 本机协议层不通（skill 整合记录 四.1），弃用。
  [x] a-stock-data 1.3 百度 K线 baidu_kline_with_ma(code, start_time) -- 一次请求可拿全
      2010+ 历史（600519 4049 行），但返回**减法口径前复权**：高分红股出现**负价**
      （实测 600519 4049 行中 1577 行为负、000651 1444 行、601398 186 行） 会毒化价格类
      因子与收益序列，直接弃用。
  [x] 备用源 同花顺 d.10jqka.com.cn/v6/line/hs_{code}/01/{year}.js -- 同样减法口径前复权
      （600519 2015-01-05 = -129.42，与百度一致），弃用。
  [!] 备用源 腾讯 ifzq.gtimg.cn fqkline -- **乘法口径前复权**（正确），但单次最多 640 根
       每股需 ~7 次翻页（全市场 ~3.9 万次请求），且 skill 自述「连续 5000+ 次返回空」
       不适合全市场批量，仅留作失败股补拉。
  [v] 新浪（a-stock-data 1.4 复权因子的同源站点；skill「备用源速查」指定的 K线备胎）--
      一次请求拿全 2010+ 历史，**乘法口径前复权**，且与本工作区既有 source='akshare'
      约定完全一致（用 sk.sina_adjust_factor + sk.apply_adjust 交叉验证：4049 行最大偏差 0.005）。
   采用新浪。取数走 data/fetcher_akshare.fetch_daily()（新浪 stock_zh_a_daily）。

并发模型：**线程池做网络、主线程做 SQLite 写入**。
  本机禁止创建命名管道（multiprocessing.Pool -> WinError 5），且 SQLite 并发写会互相锁库；
  故网络 I/O 用线程并发，落库串行，两者解耦。

源纯度：本 loader 只写 source='akshare'；库内已有别源数据的代码一律跳过，绝不混源
        （不同源的前复权基准不同，混用会产生虚假收益断层）。

起点：环境变量 DSHQUANT_BULK_SINCE 覆盖，默认 2010-01-01。
落盘：环境变量 LWQUANT_CACHE_DIR 指定数据目录（缺省 data/cache），便于「先装新库、校验后替换」。

用法：
  python data/bulk_loader_astock.py --limit 40 --threads 6   # 抽样（速率/字段验证）
  python data/bulk_loader_astock.py --threads 6              # 全量（断点续传）
  python data/bulk_loader_astock.py --status                 # 查看进度
"""
import argparse
import os
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.ro_connect import connect_ro                    # noqa: E402  ★R47：只读连接统一入口（WAL 安全）
# 国内数据源直连：剥离代理（同时消除多线程下 _no_proxy() 的环境变量竞争）
for _k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
           "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(_k, None)

from data.cache import DailyCache                    # noqa: E402
from data.fetcher_akshare import fetch_daily         # noqa: E402

SOURCE = "akshare"                                   # 新浪口径（同工作区既有约定）
START_DATE = os.environ.get("DSHQUANT_BULK_SINCE", "2010-01-01")
DEFAULT_THREADS = 6
MAX_INFLIGHT_FACTOR = 3          # 在途任务上限 = threads * 该系数
CHECKPOINT_EVERY = 50
LOG_FILE = BASE / "logs" / "bulk_astock.log"
PROGRESS_FILE = BASE / "logs" / "bulk_astock_progress.txt"
FAILED_CSV = BASE / "logs" / "bulk_astock_failed.csv"
LOCK_FILE = BASE / "logs" / "bulk_astock.lock"
CONSEC_FAIL_TRIGGER = 25         # 连续失败熔断
BREAK_PAUSE_SEC = 300
MAX_BREAK_ROUNDS = 3
RESUME_FRESH_DAYS = 7            # meta.end_date 距今 N 天内视为已抓完

_log_lock = threading.Lock()


def log(msg):
    line = "[%s] %s" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg)
    print(line, flush=True)
    try:
        with _log_lock, open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def _pid_alive(pid):
    try:
        import subprocess
        r = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid, "/FO", "CSV"],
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


def to_ts_code(code6):
    """6 位代码 -> 项目 ts_code（含北交所）"""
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
    log("股票池(AkShare): 共 %d 只（沪深+北交所），本次处理 %d 只（start=%d, limit=%s，起点 %s）"
        % (total, len(df), start, limit or "全量", START_DATE))
    return df, total


def _owned_source(code, cache):
    """该代码现有数据的来源集合（'' 表示无数据）"""
    try:
        # ★R47：只读连接（仅 SELECT source）⇒ 统一只读入口
        con = connect_ro(str(cache.db_path), timeout=30)
        rows = con.execute("select distinct source from daily_bar where code=?",
                           (code,)).fetchall()
        con.close()
        return ",".join(sorted(str(r[0]) for r in rows if r[0]))
    except Exception:
        return ""


def _is_fresh(cache, code):
    """续传判定：meta.end_date 落在最近 RESUME_FRESH_DAYS 天内即跳过"""
    try:
        meta = cache.get_meta(code, "qfq")
        if meta and meta.get("end_date"):
            cutoff = (datetime.now() - timedelta(days=RESUME_FRESH_DAYS)).strftime("%Y-%m-%d")
            return str(meta["end_date"]) >= cutoff
    except Exception:
        pass
    return False


def _fetch(code):
    """纯网络取数（线程内执行，不碰 DB）"""
    try:
        df = fetch_daily(code, START_DATE, None, "qfq", retries=2)
        if df is None or df.empty:
            return (code, None, "empty")
        return (code, df, None)
    except Exception as e:
        return (code, None, "%s: %s" % (type(e).__name__, str(e)[:80]))


def _append_failed(code, reason):
    try:
        with _log_lock, open(FAILED_CSV, "a", encoding="utf-8") as f:
            f.write("%s,%s,%s\n" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), code, reason))
    except Exception:
        pass


def run(codes, threads, total):
    cache = DailyCache()
    t0 = time.time()
    st = {"done": 0, "skip": 0, "empty": 0, "fail": [], "consec": 0,
          "rounds": 0, "n": 0, "abort": False}

    def handle(code, df, err):
        """主线程落库 + 计数（唯一写库入口）"""
        st["n"] += 1
        if err == "empty":
            st["empty"] += 1
            st["fail"].append((code, "empty"))
            _append_failed(code, "empty")
            st["consec"] = 0
        elif err:
            st["fail"].append((code, err))
            _append_failed(code, err)
            st["consec"] += 1
            if st["consec"] >= CONSEC_FAIL_TRIGGER:
                st["rounds"] += 1
                log("连续失败 %d 只 -> 熔断暂停 %d 分钟（第 %d 轮）"
                    % (st["consec"], BREAK_PAUSE_SEC // 60, st["rounds"]))
                time.sleep(BREAK_PAUSE_SEC)
                st["consec"] = 0
                if st["rounds"] >= MAX_BREAK_ROUNDS:
                    log("连续 %d 轮熔断 -> 保存进度并退出" % MAX_BREAK_ROUNDS)
                    st["abort"] = True
        else:
            try:
                cache.put_daily(code, df, adjust="qfq", source=SOURCE)
                st["done"] += 1
                st["consec"] = 0
            except Exception as e:
                st["fail"].append((code, "put_daily:%s:%s" % (type(e).__name__, str(e)[:60])))
                _append_failed(code, "put_daily:%s" % str(e)[:60])
                st["consec"] += 1

        if st["n"] % CHECKPOINT_EVERY == 0:
            el = time.time() - t0
            rate = st["n"] / el
            rest = len(codes) - st["n"]
            log("[进度] %d/%d 成功%d 跳过%d 空%d 失败%d 速率%.2f只/s 剩余约%.0f分钟"
                % (st["n"], len(codes), st["done"], st["skip"], st["empty"],
                   len(st["fail"]), rate, rest / rate / 60))

    it = iter(codes)
    exhausted = {"v": False}

    def next_fetchable():
        """下一个待取数代码（主线程串行做源纯度/续传判定），取完返回 None"""
        while not exhausted["v"]:
            try:
                code = next(it)
            except StopIteration:
                exhausted["v"] = True
                return None
            owned = _owned_source(code, cache)
            if owned and SOURCE not in owned:
                st["skip"] += 1
                continue
            if _is_fresh(cache, code):
                st["skip"] += 1
                continue
            return code
        return None

    inflight = {}
    with ThreadPoolExecutor(max_workers=threads) as ex:
        for _ in range(threads * MAX_INFLIGHT_FACTOR):
            code = next_fetchable()
            if code is None:
                break
            inflight[ex.submit(_fetch, code)] = code
        while inflight:
            for fut in as_completed(list(inflight)):
                code = inflight.pop(fut)
                try:
                    c, df, err = fut.result()
                except Exception as e:
                    c, df, err = code, None, "%s: %s" % (type(e).__name__, str(e)[:60])
                handle(c, df, err)
                if st["abort"]:
                    break
                nc = next_fetchable()
                if nc is not None:
                    inflight[ex.submit(_fetch, nc)] = nc
            if st["abort"]:
                break

    el = time.time() - t0
    log("== 批量下载结束 == 处理 %d 只，成功 %d，跳过 %d，空 %d，失败 %d，耗时 %.1f 分钟"
        % (st["n"], st["done"], st["skip"], st["empty"], len(st["fail"]), el / 60))
    if st["fail"]:
        log("失败清单（前 20）: %s" % (st["fail"][:20],))
    PROGRESS_FILE.write_text(
        "最终 %s | 共 %d 只 | 本次 %d | 成功 %d | 跳过 %d | 空 %d | 失败 %d\n"
        % (datetime.now().strftime("%H:%M:%S"), total, len(codes), st["done"],
           st["skip"], st["empty"], len(st["fail"]))
        + "\n".join("%s: %s" % (c, r) for c, r in st["fail"][:20]), encoding="utf-8")
    return 0 if not st["fail"] else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--start", type=int, default=0)
    ap.add_argument("--threads", type=int, default=DEFAULT_THREADS,
                    help="网络并发线程数（默认 %d）" % DEFAULT_THREADS)
    ap.add_argument("--workers", type=int, default=None,
                    help="已弃用（本机禁止 multiprocessing，请用 --threads）")
    ap.add_argument("--status", action="store_true")
    args = ap.parse_args()

    if args.status:
        print(PROGRESS_FILE.read_text(encoding="utf-8")
              if PROGRESS_FILE.exists() else "尚无全量重装进度")
        return 0

    if not acquire_lock():
        log("另一个 bulk_loader_astock 实例正在运行（单实例锁），本次拒绝启动。")
        return 2

    threads = args.workers if args.workers else args.threads
    lst, total = load_universe(args.limit, args.start)
    codes = lst["ts_code"].tolist()
    if not codes:
        release_lock()
        return 0

    log("== 开始（起点 %s，源 %s（新浪），线程 %d）==" % (START_DATE, SOURCE, threads))
    try:
        rc = run(codes, threads, total)
    finally:
        release_lock()
    return rc


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n已中断，锁已自动释放。")
        sys.exit(130)
