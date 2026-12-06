# -*- coding: utf-8 -*-
"""
data/fetch_quality.py — ★财务质量细节补拉（2026-08-07，F-Score 数据基础）

baostock 三接口（免费无限频，多进程拉取，对齐 M2 成熟做法）：
  query_profit_data   → roeAvg/gpMargin(毛利率)/npMargin(净利率)
  query_balance_data  → currentRatio(流动比率)/liabilityToAsset(资产负债率)
  query_cash_flow_data→ CFOToNP(现金流/净利)/CFOToOR(现金流/营收)

拉取窗口 = **滚动季度**（★R351 起动态）：从「上一完整季度」往回取 `data.quality.quarters_back`
    （config/params.yaml，默认 6）个季度 ⇒ 覆盖 F-Score 同比判断。原实现把窗口**写死**为
    2025Q1~2026Q2（2026-10 时窗口已过期，最新季报永远拉不到）——R351 实测发现并改掉。
    `--quarters-back N` 可临时覆盖；`--include-running-quarter` 把进行中的季度也纳入。
→ finance_quality.db
表 quality: code, period, roe_avg, gp_margin, np_margin, current_ratio,
            liability_to_asset, cfo_to_np, cfo_to_or, pub_date

★baostock 线程不安全 → multiprocessing.Pool（每进程独立登录）
★R354 增量：默认只拉「库里还没到期望期（= 上一完整季度）」的票，且每票只补它缺的那几季。
  实测 2026-10-17：全库 10,838 只里只有 704 只落后 ⇒ 日更从 4~5 小时降到数分钟；
  已到期望期的票直接跳过（`--full` 保留全量重拉，用于回补历史或纠错）。
断点续传：logs/quality_progress_<窗口指纹>.txt；失败清单 logs/quality_failed_<窗口指纹>.csv
  ★R351：文件名带**窗口指纹** —— 旧实现固定 `quality_progress.txt` 按"行=code"记完成，
  换了季度窗口后旧进度会把**所有** code 判成已完成 ⇒ 新季度永远拉不到（静默的死洞）。
退出码（★R351 起诚实，对齐 p11_moneyflow.py 的约定）：
  0 = 全部成功；6 = **部分完成**（有失败票但已入库若干，下轮续传 / 或触到 --max-seconds 时限）；
  7 = 一票未成（重跑前先查网络/登录）
"""
import argparse
import csv
import hashlib
import multiprocessing
import os
import sqlite3
import sys
import threading
import time
import warnings
from datetime import datetime, date
from pathlib import Path

warnings.filterwarnings("ignore")
for k in ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"]:
    os.environ.pop(k, None)

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.cache import CACHE_DIR  # noqa: E402  数据库路径统一走 data.cache 规范解析器（保留 LWQUANT_CACHE_DIR 覆盖）
QD_DB = CACHE_DIR / "finance_quality.db"
N_WORKERS = 2
RATE = 0.12


def _q_cfg():
    """读 `config/params.yaml → data.quality.*`（缺失/不可解析 ⇒ 默认值，绝不阻断）。"""
    try:
        import yaml
        _d = (yaml.safe_load((BASE / "config" / "params.yaml").read_text(encoding="utf-8-sig")) or {})
        _q = ((_d.get("data") or {}).get("quality") or {})
        return _q if isinstance(_q, dict) else {}
    except Exception:
        return {}


def rolling_quarters(back=None, include_running=None, today=None):
    """★R351：滚动季度窗口（升序，末尾 = 最近一个**已披露**季度）。

    · back：往回取几个季度（默认 config `data.quality.quarters_back` = 6）
    · include_running：是否含**当前进行中**的季度（默认 config = False；季报多未披露，拉也拉空）
    """
    cfg = _q_cfg()
    if back is None:
        try:
            back = int(cfg.get("quarters_back") or 6)
        except Exception:
            back = 6
    if include_running is None:
        include_running = bool(cfg.get("include_running_quarter") or False)
    back = max(1, int(back))
    d = today or date.today()
    y, cur_q = d.year, (d.month - 1) // 3 + 1
    # 末季：默认取「上一完整季度」（本季尚未披露）
    end_y, end_q = (y, cur_q) if include_running else ((y, cur_q - 1) if cur_q > 1 else (y - 1, 4))
    out = []
    for i in range(back):
        q = end_q - i
        yy = end_y
        while q <= 0:
            q += 4
            yy -= 1
        out.append((str(yy), q))
    return list(reversed(out))


QUARTERS = rolling_quarters()
# ★R351：窗口指纹进文件名 ⇒ 换窗口 = 换续传文件（旧进度不会把新季度静默跳过）
QSIG = hashlib.sha1(("|".join("%sQ%d" % (y, q) for y, q in QUARTERS)).encode("utf-8")).hexdigest()[:8]
PROGRESS = BASE / "logs" / ("quality_progress_%s.txt" % QSIG)
FAILED = BASE / "logs" / ("quality_failed_%s.csv" % QSIG)


def _quarter_period(year, quarter):
    """('2026', 2) → '2026-06-30'：季度窗口元素 → 报告期字符串（与库内 period 同格式）。"""
    from data.finance_calc import quarter_end_period
    return quarter_end_period(year, quarter)


def _expected_period():
    """本轮「期望期」= 窗口末季的季末日（默认 = 上一完整季度，2026-10-17 时为 2026-06-30）。"""
    return _quarter_period(*rolling_quarters(back=1)[-1])


def _fetch_max_periods():
    """{code: 库内最大 period}（只读；库不存在则空 dict）。"""
    if not QD_DB.exists():
        return {}
    con = sqlite3.connect(str(QD_DB))
    try:
        return dict(con.execute("SELECT code, MAX(period) FROM quality GROUP BY code").fetchall())
    finally:
        con.close()


def incremental_jobs(codes, maxp, expected, qs):
    """★R354 纯函数：增量选票 —— 返回 (待拉 [(code, sub_qs)], 跳过数)。

    · 库里 max(period) >= expected 的票**跳过**（它已到期望期，重拉只是重复覆盖）
    · 落后的票只补**它缺的那几季**（`sub_qs` = 窗口内晚于它 max(period) 的季度）
      —— 例：某票库内到 2025-12-31 ⇒ 只拉 2026Q1/Q2，不拉 2025Q2~Q4
    · maxp 里没有的票（新票）拉整个窗口

    纯函数（不读库、不联网）⇒ 可被守卫直接断言。
    """
    todo, skipped = [], 0
    for c in codes:
        m = maxp.get(c) or ""
        if m and m >= expected:
            skipped += 1
            continue
        sub = [p for p in qs if _quarter_period(*p) > m]
        todo.append((c, sub or list(qs)))
    return todo, skipped


# ★R721：**空结果 ≠ 失败**（退市/长期停牌票，baostock 对窗口内每季都返回 error_code=0 但无行）。
#   旧实现把「无行」并进失败计数 ⇒ 库里永远补不齐的那几码（实测 000003.SZ / 000005.SZ）
#   每天把 n_ok 打成 0，触发「累计失败且零成功 ⇒ rc=7」⇒ 日链连续三天 `✗ 退出码 7`。
#   ⇒ 单独记 `quality_nodata_<窗口指纹>.txt`：不占失败配额、不再重试；
#     窗口指纹随季度变化 ⇒ 新季度会自动重试这些码（不会永久封死）。
NODATA = BASE / "logs" / ("quality_nodata_%s.txt" % QSIG)


def _append_nodata(code: str) -> None:
    # ★R721：去重追加（多轮/多进程可能重复判定同一只票，清单要能当"事实清单"读）
    if code in _load_nodata():
        return
    try:
        with open(NODATA, "a", encoding="utf-8") as _fh:
            _fh.write(code + "\n")
    except Exception:                                            # noqa: BLE001 —— 记录失败不影响取数
        pass


def _load_nodata() -> set:
    try:
        return {l.strip() for l in NODATA.read_text(encoding="utf-8").splitlines() if l.strip()}
    except Exception:                                            # noqa: BLE001
        return set()
def _conn():
    con = sqlite3.connect(str(QD_DB))
    con.execute("""CREATE TABLE IF NOT EXISTS quality (
        code TEXT, period TEXT, roe_avg REAL, gp_margin REAL, np_margin REAL,
        current_ratio REAL, liability_to_asset REAL, cfo_to_np REAL, cfo_to_or REAL,
        pub_date TEXT, PRIMARY KEY(code, period))""")
    con.commit()
    return con


def load_codes():
    con = sqlite3.connect(CACHE_DIR / "stock_basic.db")
    codes = [r[0] for r in con.execute(
        "SELECT code FROM stock_basic WHERE code LIKE '%.SH' OR code LIKE '%.SZ'").fetchall()]
    con.close()
    return codes


def _fetch_worker(job):
    """子进程：独立登录，按 job 里带的季度窗口拉 3 接口。

    ★R351：季度窗口**随 job 传入**（不再依赖模块级 QUARTERS）—— 否则 `--quarters-back` 覆盖
    只作用于父进程，子进程（Windows spawn 会重新 import 本模块）仍按配置值拉，窗口就不一致了。
    """
    code, qs = job if isinstance(job, tuple) else (job, QUARTERS)
    try:
        import socket
        # ★R354：socket 兜底超时 —— 2026-10-16 那轮实测出现「进度文件停在 23:46、日志 0 字节、
        #   下一次轮到它时仍判不出来」的静默挂死现场：baostock 的 HTTP 调用没有超时，
        #   一次卡住的连接会让整个子进程永远不返回（父进程只能干等）。30s 足够覆盖正常响应。
        socket.setdefaulttimeout(30)
        import baostock as bs
        lg = bs.login()
        if lg.error_code != "0":
            return code, None, f"login fail"
        rows = []
        for year, quarter in qs:
            rs = bs.query_profit_data(code=code, year=year, quarter=quarter)
            if rs.error_code == "0" and rs.next():
                d = rs.get_row_data()
                rows.append({"pubDate": d[1], "statDate": d[2], "roeAvg": d[3],
                             "npMargin": d[4], "gpMargin": d[5]})
            rs = bs.query_balance_data(code=code, year=year, quarter=quarter)
            if rs.error_code == "0" and rs.next():
                d = rs.get_row_data()
                rows[-1]["currentRatio"] = d[3]
                rows[-1]["liabilityToAsset"] = d[7]
            rs = bs.query_cash_flow_data(code=code, year=year, quarter=quarter)
            if rs.error_code == "0" and rs.next():
                d = rs.get_row_data()
                rows[-1]["cfoToNP"] = d[7]
                rows[-1]["cfoToOR"] = d[6]
        bs.logout()
        time.sleep(RATE)
        return code, rows, None
    except Exception as e:
        return code, None, str(e)[:80]


def run(dry_run=False, limit=None, quarters=None, incremental=True, workers=None, max_seconds=None):
    """拉取一轮。★R351：返回统计 dict（供 main() 决定退出码 0/6/7），不再"静默恒 0"。

    ★R354：`incremental=True`（默认）只拉落后于期望期的票 + 只补它缺的季度；
    `max_seconds` 是**整体时限**（防"某票挂住 ⇒ 整轮静默不动"，到点后已入库的照常入库、退出码 6）。
    """
    qs = list(quarters or QUARTERS)
    expected = _expected_period()
    codes = load_codes()
    if limit:
        codes = codes[:limit]
    if incremental:
        jobs, n_skip = incremental_jobs(codes, _fetch_max_periods(), expected, qs)
        print(f"质量数据增量补拉：{len(codes)} 只中 {n_skip} 只已到期望期 {expected} ⇒ 待拉 {len(jobs)} 只"
              f"（dry_run={dry_run}）｜窗口 {'~'.join('%sQ%d' % (y, q) for y, q in qs)}｜续传 {PROGRESS.name}",
              flush=True)
    else:
        jobs, n_skip = [(c, list(qs)) for c in codes], 0
        print(f"质量数据全量拉取 {len(codes)} 只 × {len(qs)} 季 × 3 接口（dry_run={dry_run}）"
              f"｜窗口 {'~'.join('%sQ%d' % (y, q) for y, q in qs)}｜续传 {PROGRESS.name}", flush=True)
    done = set()
    if PROGRESS.exists():
        done = {l.strip() for l in PROGRESS.read_text(encoding="utf-8").splitlines() if l.strip()}
    _nodata_prev = _load_nodata()
    todo = [(c, q) for c, q in jobs if c not in done and c not in _nodata_prev]
    print(f"已完成 {len(done)}，待处理 {len(todo)}（已跳过的票 {n_skip}）", flush=True)

    if dry_run:
        for job in todo[:5]:
            code, rows, err = _fetch_worker(job)
            if rows:
                print(f"  {code}: {len(rows)} 季，样本 {rows[-1]}", flush=True)
        return {"dry_run": True, "n_ok": 0, "n_rows": 0, "n_failed": 0, "n_todo": len(todo),
                "n_skip": n_skip, "incremental": incremental, "expected_period": expected}

    con = _conn()
    n_ok = n_rows = consecutive_fail = 0
    n_fail_total = 0   # ★R501：累计失败数（不随后续 20 次暂停清零）
    failed = []
    nodata = []      # ★R721：无数据（退市/未披露）—— 与"失败"分开计
    timed_out = False
    start_ts = time.time()
    with multiprocessing.Pool(workers or N_WORKERS) as pool:
        _it = pool.imap_unordered(_fetch_worker, todo, chunksize=4)
        # ★R499（2026-11-23 实证）：原来是直接 `for ... in imap_unordered(...)` ⇒
        #   一旦 worker 全部卡在登录/网络上，主循环**一次都不转**，到点检查形同虚设
        #   （实测 --max-seconds=780 仍跑到 18 分钟不返回，最终仍被运行器 900s 硬杀）。
        #   ⇒ 看门狗线程到点直接 terminate 进程池；终止会让 next() 抛错，由 except 收尾。
        #   （不用 it.next(timeout=)：本机 Python 3.13.17 的 imap_unordered 返回的对象
        #     没有 .next(timeout) 方法，实测 AttributeError: 'generator' object has no attribute 'next'）
        _watchdog = None
        if max_seconds:
            def _bail():
                print(f"★看门狗：已到 --max-seconds={max_seconds}s 强制收尾（已入库 {n_ok} 只）", flush=True)
                try:
                    pool.terminate()
                except Exception:
                    pass
                # ★R499 实测：worker 若卡在 C 调用（如 baostock 登录）里，terminate 之后的
                #   join 永远不返回（实测进程残留、日志停在"看门狗"那一行）。
                #   ⇒ 直接以退出码 6 结束进程（已入库数据此前已提交；此路径本就是卡死兜底）。
                os._exit(6)
            _watchdog = threading.Timer(max_seconds, _bail)
            _watchdog.daemon = True
            _watchdog.start()
        while True:
            try:
                code, rows, err = next(_it)
            except StopIteration:
                break
            except (ValueError, OSError, EOFError) as _e:
                print(f"★进程池已被看门狗终止（{type(_e).__name__}）⇒ 按超时收尾", flush=True)
                timed_out = True
                break
            if max_seconds and (time.time() - start_ts) > max_seconds:
                print(f"★触到 --max-seconds={max_seconds}s：本轮到此为止（已入库 {n_ok} 只，下轮续传）", flush=True)
                timed_out = True
                pool.terminate()
                break
            if err is None and not rows:
                # ★R721：**空结果 ≠ 失败**（退市/长期停牌票在窗口内每季都无行）——
                #   不占失败配额、不再重试，只落 nodata 清单（换季度窗口会自动重试）。
                nodata.append(code)
                _append_nodata(code)
                print(f"  {code} 无数据（退市/未披露；记入 {NODATA.name}，不占失败配额）", flush=True)
                continue
            if err or not rows:
                consecutive_fail += 1
                n_fail_total += 1
                failed.append((code, err or "empty"))
                print(f"  {code} 失败: {err}", flush=True)
                # ★R501（2026-11-23 实测）：本机整轮 13 分钟"一票未成"（已入库 0 只），日志显示
                #   `login failed!`（baostock 登录失败）⇒ 数据源整体不可用，继续按"每 20 次暂停"重试纯属浪费。
                #   规则：**累计**失败 ≥ 40 且**零成功** ⇒ 认为源已死，立即以 rc=7 收尾。
                #   用累计计数（n_fail_total）而非 consecutive_fail —— 后者每次暂停后清零，永远到不了 40（实测踩过）。
                #   阈值 40 而非 20：退市/停牌票也可能连续"无数据"，要留足容错。
                if n_fail_total >= 40 and n_ok == 0:
                    # ★R502：os._exit 会跳过下层"失败清单落盘" ⇒ 诊断信息会丢。
                    #   退出前先自己把失败清单写掉，保证"为什么失败"可查（code,reason 两列）。
                    print(f"累计失败 {n_fail_total} 且零成功 ⇒ 数据源不可用（login failed?），立即收尾（退出码 7）", flush=True)
                    try:
                        # ★R721：这里的文件句柄**不能**再叫 `_f` —— 函数内一旦有 `as _f`，
                        #   Python 就把 `_f` 判成 run() 的**局部变量**，于是成功路径里的
                        #   `_f(r.get("roeAvg"))`（模块级数值清洗函数）全部抛
                        #   `NameError: cannot access local variable '_f'` ⇒ **每只票都被记成失败**，
                        #   日链连续三天 `✗ 一票未成 ⇒ 退出码 7`（实测 46/46 全红，行数零增长）。
                        with open(FAILED, "w", encoding="utf-8", newline="") as _fh:
                            import csv as _csv
                            _w = _csv.writer(_fh)
                            _w.writerow(["code", "reason"])
                            _w.writerows([(c, r) for c, r in failed])
                        print(f"失败清单: {FAILED}（{len(failed)} 只，可重跑续传）", flush=True)
                    except Exception as _e:
                        print(f"★失败清单写入失败（{type(_e).__name__}）—— 不影响退出", flush=True)
                    os._exit(7)
                if consecutive_fail >= 20 and n_ok == 0:
                    # ★R501：一票未成时"暂停再重试"毫无意义（实测那是一轮 300s 的纯浪费）
                    #   ⇒ 直接进入累计判定（下方 n_fail_total 规则会在 40 次时 os._exit(7)），
                    #   不再消耗 5 分钟暂停预算。
                    continue
                if consecutive_fail >= 20:
                    # ★R489（2026-11-22 实证）：这段 sleep 在循环内，而 max_seconds 的检查也在同一循环
                    #   ⇒ 睡眠期间完全不再检查时限 ⇒ 即使设了 --max-seconds 也会被顶穿，
                    #   最终被运行器的 900s 硬杀（11-21/11-22 两晚都是 "fetch_quality.py 失败: 超时(>900s)"）。
                    #   改为"按剩余预算睡"：预算不足就直接收尾（rc=6），绝不让睡眠把时限顶穿。
                    if max_seconds:
                        remaining = max_seconds - (time.time() - start_ts)
                        pause = int(max(0, min(300, remaining)))
                        if pause <= 0:
                            print(f"连续失败 {consecutive_fail} → 已达整体时限，不再暂停，直接收尾", flush=True)
                            timed_out = True
                            pool.terminate()
                            break
                    else:
                        pause = 300
                    print(f"连续失败 {consecutive_fail} → 暂停 {pause}s", flush=True)
                    time.sleep(pause)
                    consecutive_fail = 0
                continue
            try:
                recs = []
                for r in rows:
                    recs.append((code, _s(r.get("statDate")),
                                 # ★2026-08-14 审计修复：baostock roeAvg 是百分数（13.54=13.54%），
                                 #   tushare 版 fetch_quality_tushare.py 已 /100 存小数（0.1354）——
                                 #   两源写同一张 quality 表 roe_avg 口径差 100 倍（P0），统一 /100。
                                 _f(r.get("roeAvg")) / 100.0 if _f(r.get("roeAvg")) is not None else None,
                                 _f(r.get("gpMargin")) / 100.0 if _f(r.get("gpMargin")) is not None else None,
                                 _f(r.get("npMargin")) / 100.0 if _f(r.get("npMargin")) is not None else None,
                                 _f(r.get("currentRatio")),
                                 _f(r.get("liabilityToAsset")) / 100.0 if _f(r.get("liabilityToAsset")) is not None else None,
                                 _f(r.get("cfoToNP")),
                                 _f(r.get("cfoToOR")),
                                 _s(r.get("pubDate"))))
                con.executemany("INSERT OR REPLACE INTO quality VALUES (?,?,?,?,?,?,?,?,?,?)", recs)
                con.commit()
                n_ok += 1
                n_rows += len(recs)
                consecutive_fail = 0
                with open(PROGRESS, "a", encoding="utf-8") as pf:
                    pf.write(code + "\n")
                if n_ok % 200 == 0:
                    el = (time.time() - start_ts) / 60
                    print(f"进度 {n_ok}/{len(todo)}，{n_rows} 行，{el:.1f} 分钟", flush=True)
            except Exception as e:
                failed.append((code, str(e)[:80]))
    if failed:
        with open(FAILED, "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(["code", "reason"])
            w.writerows(failed)
        print(f"失败清单: {FAILED}（{len(failed)} 只，可重跑续传）", flush=True)
    total = con.execute("SELECT COUNT(*) FROM quality").fetchone()[0]
    nstk = con.execute("SELECT COUNT(DISTINCT code) FROM quality").fetchone()[0]
    con.close()
    print(f"完成: {n_ok} 只成功 / {n_rows} 行入库 | 累计 {nstk} 只 / {total} 行 | {QD_DB}", flush=True)
    if nodata:
        print(f"无数据 {len(nodata)} 只（退市/未披露，已记入 {NODATA.name}，下轮不再试；"
              f"换季度窗口自动重试）", flush=True)
    return {"dry_run": False, "n_ok": n_ok, "n_rows": n_rows, "n_failed": len(failed),
            "n_nodata": len(nodata), "nodata_file": (str(NODATA) if nodata else None),
            "n_todo": len(todo), "n_done_before": len(done), "n_skip": n_skip,
            "incremental": incremental, "expected_period": expected, "timed_out": timed_out,
            "quarter_set": "%s~%s" % (
                "%sQ%d" % qs[0], "%sQ%d" % qs[-1]),
            "progress": str(PROGRESS), "failed_csv": (str(FAILED) if failed else None)}


def _f(v):
    try:
        return float(v) if v not in ("", None) else None
    except Exception:
        return None


def _s(v):
    """★#399 字符串字段清洗：baostock 空字段返回 NaN/None → 存 SQLite TEXT 会变 'nan' 文本
    （#326 NaN 铁律隐患，后续 JSON 序列化会炸）"""
    if v is None:
        return ""
    s = str(v)
    return "" if s in ("nan", "None", "NaT", "NaN") else s


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int, default=None)
    # ★R351：窗口可临时覆盖（默认读 config/params.yaml → data.quality.quarters_back）
    ap.add_argument("--quarters-back", type=int, default=None, help="往回取几个季度（默认 config/params.yaml）")
    ap.add_argument("--include-running-quarter", action="store_true", help="把进行中的季度也纳入窗口")
    ap.add_argument("--show-window", action="store_true", help="只打印本轮窗口与续传文件，不取数")
    # ★R354：增量/全量 + 并发 + 整体时限
    ap.add_argument("--full", action="store_true",
                    help="全量重拉（默认增量：只补落后于期望期的票，且只补它缺的季度）")
    ap.add_argument("--workers", type=int, default=None, help="并发子进程数（默认 2）")
    ap.add_argument("--max-seconds", type=int, default=780,
                    help="整体时限（秒）：到点后已入库的照常入库、退出码 6，下轮续传"
                         "（★R489 默认 780s：运行器对单脚本的硬上限是 900s，留 120s 余量，"
                         "避免像 11-21/11-22 那样被硬杀而拿不到退出码）")
    args = ap.parse_args()
    qs = rolling_quarters(back=args.quarters_back,
                          include_running=(True if args.include_running_quarter else None))
    print("窗口: %s（%d 季）｜期望期: %s｜续传: %s"
          % ("~".join("%sQ%d" % (y, q) for y, q in qs), len(qs), _expected_period(), PROGRESS.name),
          flush=True)
    if args.show_window:
        return 0
    # ★R492：即便调用方显式传了更大的 --max-seconds，也要裁到 780s 以内 ——
    #   运行器对单脚本的硬上限是 900s，超过它只会"被杀掉、退出码丢失"（R489 的教训）。
    _ms = args.max_seconds if args.max_seconds else 780
    _ms = min(int(_ms), 780)
    if _ms != args.max_seconds:
        print("◐ --max-seconds=%s 超过安全上限 ⇒ 已裁剪为 %ds（运行器硬上限 900s）"
              % (args.max_seconds, _ms), flush=True)
    st = run(dry_run=args.dry_run, limit=args.limit, quarters=qs,
             incremental=not args.full, workers=args.workers, max_seconds=_ms)
    # ★R351 退出码（诚实）：0 = 全部成功（或 dry-run）；6 = 部分完成（有失败票，已入库若干，下轮续传）；
    #   7 = 一票未成（重跑前先查网络/baostock 登录）。改前恒 return 0 ⇒ "全失败"在台账里也显示成功。
    if st.get("dry_run"):
        return 0
    if st.get("timed_out"):
        print("◐ 触到整体时限 ⇒ 退出码 6（已入库 %d 只；剩余下轮续传 %s）"
              % (st.get("n_ok") or 0, PROGRESS.name), flush=True)
        return 6
    if st.get("n_ok") == 0 and st.get("n_failed"):
        print("✗ 一票未成 ⇒ 退出码 7（先查网络/baostock 登录；续传文件未推进）", flush=True)
        return 7
    # ★R721：本轮若**只有"无数据"**（退市/未披露），那是"本来就补不了"，不是源坏了 ⇒ 退出码 0，
    #   但把"本轮 0 成功 + 无数据 N 只"如实写出来（不静默）。
    if st.get("n_ok") == 0 and st.get("n_nodata") and not st.get("n_failed"):
        print("○ 本轮无新数据可入库（无数据 %d 只，已登记）⇒ 退出码 0" % st["n_nodata"], flush=True)
        return 0
    if st.get("n_failed"):
        print("◐ 部分完成 ⇒ 退出码 6（成功 %d / 失败 %d；下轮续传 %s）"
              % (st["n_ok"], st["n_failed"], PROGRESS.name), flush=True)
        return 6
    return 0


if __name__ == "__main__":
    sys.exit(main())
