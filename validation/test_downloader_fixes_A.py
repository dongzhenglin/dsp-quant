# -*- coding: utf-8 -*-
"""validation/test_downloader_fixes_A.py — A 组下载器缺陷回归测试（A1~A5）

对应审计 `D:\\DEEPSEEK\\_verify\\audit_reports\\dshquant_downloaders.md`：
  A1 daily_pipeline.run_step 超时/异常两条分支不 append FAILED_STEPS ⇒ 整链 exit 0（§2 BLOCKER-1）
  A2 incremental_daily_astock 无收盘闸 + `--date` 默认系统日 ⇒ 盘中快照写成收盘 bar（§2 BLOCKER-2）
  A3 取数块全挂 = 0 行 = 退出 0（静默成功）（§2 BLOCKER-3）
  A4 manual_update 触发锁读/写目录集合不一致 ⇒ 300s 防抖失效（§2 HIGH-6）
  A5 manual_update_worker 健康巡检结论被丢弃 + `_net_probe` 死代码（§2 MEDIUM-11）

**安全**（本机是 LIVE 系统，deck 在 :8787 读这些库）：
  · 不跑任何真实下载器、不写任何生产库/生产目录；
  · 全部用 tempfile 临时目录 + 合成腾讯行情 + monkeypatch；
  · 需要"真实子进程"的地方只用 `python -c "time.sleep(...)"`（必然超时）。
  · A2/A3 的 main() 用例把 `DailyCache`/`_universe`/`_fetch_chunk`/`_refresh_meta` 全部替换为
    临时实现 —— 唯一会碰生产的是 A2 的 CLI 子进程，它走"非交易日闸"在**连库之前**就返回。

复跑：
  D:\\DEEPSEEK\\DSHQuant\\.venv\\Scripts\\python.exe -X utf8 validation\\test_downloader_fixes_A.py
"""
import contextlib
import inspect
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
for _s in (sys.stdout, sys.stderr):                     # GBK 控制台下中文/符号会 UnicodeEncodeError
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                   # noqa: BLE001
        pass

fails = []


def check(name, cond, detail=""):
    print(("  [OK]   " if cond else "  [FAIL] ") + name + (("  " + str(detail)) if detail else ""))
    if not cond:
        fails.append(name)


def tail(s, n=3, w=200):
    lines = [x for x in (s or "").strip().splitlines() if x]
    return " | ".join(lines[-n:])[:w]


# ══════════════════════════════════════════════════════════════════════════════════
# A1 —— 超时/异常必须登记 FAILED_STEPS，main() 必须非 0 退出
#   证据：dshquant_downloaders.md §2 BLOCKER-1（daily_pipeline.py 旧 :104-109，唯一 append 点在旧 :102）
# ══════════════════════════════════════════════════════════════════════════════════
def t_a1():
    print("A1 daily_pipeline：超时/起进程失败 → FAILED_STEPS → main() 非 0 退出")
    import data.daily_pipeline as dp

    # ★R662：**整个 A1 都要在临时 BASE 下跑**。R661 只隔离了 A1-c（`dp.main()`），
    #   而 A1-a/A1-b 直接调 `dp.run_step()` ⇒ `log()` 仍把 `__test_timeout__` 写进**生产**
    #   `logs/daily_pipeline_<日期>.log`（实测 2026-11-26 22:47:57 仍有探针行）——
    #   日志是"昨夜发生了什么"的第一现场，混进假失败会让下一个人（或下一个我）误判。
    _prod_log = BASE / "logs" / ("daily_pipeline_%s.log" % datetime.now().strftime("%Y%m%d"))
    _log_mt_before = _prod_log.stat().st_mtime_ns if _prod_log.exists() else None
    _base0 = dp.BASE
    _tmp0 = Path(tempfile.mkdtemp(prefix="dpa1_base_"))
    dp.BASE = _tmp0
    dp._LOG_FP = None
    try:
        # A1-a：真实子进程真超时（不是 mock 抛异常）
        dp.FAILED_STEPS.clear()
        t0 = time.time()
        ok = dp.run_step("__test_timeout__",
                         [sys.executable, "-c", "import time; time.sleep(10)"], timeout=1)
        check("真实超时 → run_step 返回 False", ok is False, "ok=%r" % ok)
        check("真实超时 → 步骤名（含原因）进入 FAILED_STEPS",
              any("__test_timeout__" in s and "超时" in s for s in dp.FAILED_STEPS),
              "FAILED_STEPS=%s" % dp.FAILED_STEPS)
        check("真实超时用例确实是等满 timeout 才返回", time.time() - t0 >= 1.0,
              "%.1fs" % (time.time() - t0))

        # A1-b：起进程就失败（不存在的可执行文件）→ except Exception 分支
        dp.FAILED_STEPS.clear()
        ok2 = dp.run_step("__test_exc__", [str(BASE / "data" / "__no_such_script_A__.py")], timeout=5)
        check("起进程失败 → run_step 返回 False", ok2 is False, "ok=%r" % ok2)
        check("起进程失败 → 步骤名（含原因）进入 FAILED_STEPS",
              any("__test_exc__" in s for s in dp.FAILED_STEPS),
              "FAILED_STEPS=%s" % dp.FAILED_STEPS)
        dp.FAILED_STEPS.clear()
    finally:
        shutil.rmtree(_tmp0, ignore_errors=True)
        dp.BASE = _base0
        dp._LOG_FP = None

    # ★R662：A1-a/A1-b 也不得改生产日志（R661 只盯了运行记录，漏了日志）
    _log_mt_after = _prod_log.stat().st_mtime_ns if _prod_log.exists() else None
    check("A1-c ★反证：A1-a/b 探针不得写生产日志（daily_pipeline_<日期>.log mtime 不变）",
          _log_mt_before == _log_mt_after,
          "before=%s after=%s" % (_log_mt_before, _log_mt_after))

    # A1-d：整链 main() —— 每个 run_step 都收到"真实的超时子进程"，断言退出码非 0
    print("A1d main()：所有步骤都超时 → 必须 SystemExit(非 0)")
    import datetime as _real
    _o_base, _o_sub, _o_hc = dp.BASE, dp.subprocess, dp.health_check
    _o_fs = dp.FAILED_STEPS
    _o_argv = list(sys.argv)
    _o_date = _real.date

    class _FakeDate(_real.date):                        # main() 用 `_dt.date.today()` 判周末
        @classmethod                                    # 2026-10-04 是周日会提前 return → 固定到周一
        def today(cls):
            return _real.date(2026, 9, 14)

    class _ProbeSub:                                    # 真实子进程 + 微超时 → 真实 TimeoutExpired
        TimeoutExpired = subprocess.TimeoutExpired

        @staticmethod
        def run(cmd, **kw):
            # ★绝不放行任何真实下载器命令（会写生产库）：一律换成必然超时的 sleep 子进程
            return subprocess.run([sys.executable, "-c", "import time; time.sleep(3)"],
                                  capture_output=True, text=True, timeout=0.3,
                                  encoding="utf-8", errors="replace")

    tmp = Path(tempfile.mkdtemp(prefix="dpa1_"))
    # ★R661：**零污染断言** —— 探针会调 `dp.main()`，绝不允许改动生产 `logs/`：
    #   实测 2026-11-26 22:37：只改 `dp.BASE` 不够（`LOG_DIR/LOG_FILE` 曾是 import 时固化的常量）
    #   ⇒ 生产 `pipeline_run_latest.json` 被写成「35 个步骤失败（超时）」，而真实运行是 `status=ok`。
    _prod_latest = BASE / "logs" / "pipeline_run_latest.json"
    _mt_before = _prod_latest.stat().st_mtime_ns if _prod_latest.exists() else None
    code, printed = None, ""
    try:
        dp.BASE = tmp
        dp._LOG_FP = None                                   # 强制按新 BASE 重开日志
        dp.subprocess = _ProbeSub
        dp.health_check = lambda: True
        dp.FAILED_STEPS.clear()
        sys.argv = ["daily_pipeline.py", "--skip-scan"]
        _real.date = _FakeDate
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                dp.main()
        except SystemExit as e:
            code = e.code
        finally:
            printed = buf.getvalue()
    finally:
        dp.BASE, dp.subprocess, dp.health_check = _o_base, _o_sub, _o_hc
        dp.FAILED_STEPS = _o_fs
        dp._LOG_FP = None
        sys.argv[:] = _o_argv
        _real.date = _o_date
        shutil.rmtree(tmp, ignore_errors=True)

    _mt_after = _prod_latest.stat().st_mtime_ns if _prod_latest.exists() else None
    check("A1-d ★反证：探针不得改写生产运行记录（pipeline_run_latest.json mtime 不变）",
          _mt_before == _mt_after,
          "before=%s after=%s" % (_mt_before, _mt_after))

    check("main() 以 SystemExit 结束（而不是正常 return）", code is not None, "code=%r" % code)
    check("退出码非 0", code not in (0, None), "code=%r" % code)
    check("main() 汇总行写明失败步骤", "失败步骤" in printed, tail(printed, 1))
    check("零写入：临时 BASE 下未产生业务产物",
          not (tmp / "data").exists() or not list((tmp / "data").rglob("*.db")), str(tmp))


# ══════════════════════════════════════════════════════════════════════════════════
# A2 —— 交易日闸 + 收盘闸（+ --force-intraday 逃生舱）
#   证据：dshquant_downloaders.md §2 BLOCKER-2（旧 :238 默认系统日、旧 :153 唯一过滤是「时间戳=今天 且 量>0」）
# ══════════════════════════════════════════════════════════════════════════════════
def t_a2():
    print("A2 incremental_daily_astock：交易日闸 + 收盘闸（纯函数 write_guard + 真实 CLI）")
    import data.incremental_daily_astock as ida

    guard = getattr(ida, "write_guard", None)
    check("存在可单测的落库判定函数 write_guard", callable(guard))
    if not callable(guard):
        return

    act, msg, det = guard("2026-10-04")                 # 周日（国庆假期，审计当天）
    check("非交易日 → skip（不落库）", act == "skip", "%s / %s" % (act, msg))

    act, msg, det = guard("2026-09-14", now=datetime(2026, 9, 14, 10, 30))
    check("交易日盘中 10:30 → refuse（拒绝把盘中快照写成收盘 bar）",
          act == "refuse", "%s / %s / %s" % (act, msg, det))

    # ★这一条专治「只用 monitor.hours.in_session 判开市」的偷懒实现：
    #   hours.py:32 的 SEG_PM=(1255,1505) 把 11:36-12:54 判为 noon（in_session=False），
    #   但午休时腾讯快照**照样是当日盘中读数**（时间戳=今天、成交量>0）→ 仍会写成假收盘 bar。
    act, msg, det = guard("2026-09-14", now=datetime(2026, 9, 14, 11, 45))
    check("午休 11:45 仍是盘中快照 → refuse（不许用 in_session 当收盘判据）",
          act == "refuse", "%s / %s / %s" % (act, msg, det))

    act, msg, det = guard("2026-09-14", now=datetime(2026, 9, 14, 9, 20))
    check("开盘前 09:20 → refuse（当日尚无收盘价）", act == "refuse", "%s / %s" % (act, msg))

    act, msg, det = guard("2026-09-14", now=datetime(2026, 9, 14, 16, 0))
    check("收盘后 16:00 → write", act == "write", "%s / %s" % (act, msg))

    act, msg, det = guard("2026-09-14", now=datetime(2026, 9, 14, 10, 30), force_intraday=True)
    check("--force-intraday → write（显式逃生舱）", act == "write", "%s / %s" % (act, msg))

    act, msg, det = guard("2026-09-14", now=datetime(2026, 10, 4, 10, 30))
    check("目标日=过去交易日（非今天）→ write（时间闸只作用于当日）",
          act == "write", "%s / %s" % (act, msg))

    # 真实 CLI：非交易日 --dry-run 必须"拒绝落库 + 如实说明 + 退出 0"
    r = subprocess.run([sys.executable, "-X", "utf8",
                        str(BASE / "data" / "incremental_daily_astock.py"),
                        "--date", "2026-10-04", "--dry-run", "--limit", "5"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    out = (r.stdout or "") + (r.stderr or "")
    check("CLI 非交易日退出码 0（合法 no-op，不是失败）", r.returncode == 0, "rc=%s" % r.returncode)
    check("CLI 明确说明「非交易日 → 不落库」", "非交易日" in out, tail(out, 2))
    check("CLI 未发生任何写库", "写库完成" not in out, tail(out, 1))


# ══════════════════════════════════════════════════════════════════════════════════
# A3 —— 分片全挂 ≠ 上游无数据（必须非 0 退出并写明失败分片数）
#   证据：dshquant_downloaders.md §2 BLOCKER-3（旧 :125 只 warn 返回 {}；旧 :260-262 0 行 → return 0）
# ══════════════════════════════════════════════════════════════════════════════════
def _tx_quote(code6: str, date8: str = "20260914", vol="1000", close="10.50") -> list:
    """合成一条腾讯行情字段串（够 build_rows 用；长度 >= 53 才会被解析）。"""
    v = [""] * 60
    v[1] = "平安银行"
    v[3] = close                  # 现价
    v[4] = "10.40"                # 昨收
    v[5] = "10.45"                # 今开
    v[6] = vol                    # 成交量（手）
    v[30] = date8 + "100100"      # 时间戳
    v[32] = "0.96"                # 涨跌%
    v[33] = "10.60"               # 最高
    v[34] = "10.30"               # 最低
    v[37] = "100"                 # 成交额（万元）
    v[38] = "0.5"                 # 换手率%
    return v


class _FakeCache:
    """替身：绝不碰生产库（DailyCache.__init__ 会 mkdir 生产 cache 目录）。"""

    def __init__(self):
        self.db_path = Path(tempfile.gettempdir()) / "__fake_bars_A__.db"
        self.inc_path = None
        self.writes = []

    def put_daily_batch(self, df, adjust="qfq", source=""):
        self.writes.append((adjust, len(df)))
        return len(df)

    def latest_trade_date(self):
        return None


def _ida_main(fetch_impl, extra_argv):
    """跑一遍 incremental_daily_astock.main()：网络/库/写库全部替身化，返回 (rc, cache, stdout)。"""
    import data.incremental_daily_astock as ida
    _o = (ida.DailyCache, ida._universe, ida._fetch_chunk, ida._refresh_meta, list(sys.argv))
    fc = _FakeCache()
    ida.DailyCache = lambda: fc
    ida._universe = lambda cache: ["000001.SZ", "600519.SH"]
    ida._fetch_chunk = fetch_impl
    ida._refresh_meta = lambda *a, **k: 0
    sys.argv = ["incremental_daily_astock.py", "--date", "2026-09-14"] + list(extra_argv)
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            rc = ida.main()
    finally:
        (ida.DailyCache, ida._universe, ida._fetch_chunk, ida._refresh_meta) = _o[:4]
        sys.argv[:] = _o[4]
    return rc, fc, buf.getvalue()


def t_a3():
    print("A3 incremental_daily_astock：分片取数失败必须如实失败（不许静默成功）")
    import data.incremental_daily_astock as ida

    # A3-a：全部分片失败 → fetch_all 必须抛错（旧实现返回 {} → 0 行 → return 0）
    _o_chunk = ida._fetch_chunk
    try:
        ida._fetch_chunk = lambda chunk: ({}, "RuntimeError: 模拟网络全挂")
        raised = None
        try:
            ida.fetch_all(["000001.SZ"] * 4, 2, 2)
        except Exception as e:                          # noqa: BLE001
            raised = e
        _exc = getattr(ida, "FetchAllFailed", None) or RuntimeError
        check("全部分片失败 → 抛错（不再当『无可写入行』静默成功）",
              isinstance(raised, _exc), "%s: %s" % (type(raised).__name__, raised))
    finally:
        ida._fetch_chunk = _o_chunk

    # A3-b：main() 全挂 → 非 0 退出，且**不写库**
    rc, fc, out = _ida_main(lambda chunk: ({}, "RuntimeError: 模拟网络全挂"),
                            ["--limit", "2", "--chunk", "1"])
    check("main() 全部分片失败 → 退出码非 0", rc not in (0, None), "rc=%r" % rc)
    check("main() 全部分片失败 → 没有任何写库调用", fc.writes == [], "writes=%s" % fc.writes)
    check("main() 全部分片失败 → stdout 写明取数失败",
          ("分片" in out and ("失败" in out)), tail(out, 2))

    # A3-c：部分分片失败 → 仍要如实报失败（退出码非 0），并把「失败分片数」写进日志
    calls = {"n": 0}

    def _partial(chunk):
        calls["n"] += 1
        if calls["n"] == 1:
            return ({"sz000001": _tx_quote("000001")}, None)
        return ({}, "RuntimeError: 模拟部分失败")

    rc, fc, out = _ida_main(_partial, ["--limit", "2", "--chunk", "1"])
    check("main() 部分分片失败 → 退出码非 0（数据不完整不得报成功）",
          rc not in (0, None), "rc=%r" % rc)
    check("main() 部分分片失败 → 好数据仍然入 qfq（不因为一块坏就丢全市场）",
          fc.writes and fc.writes[0][0] == "qfq" and fc.writes[0][1] == 1, "writes=%s" % fc.writes)
    check("main() 部分分片失败 → 日志写明失败分片数",
          "分片失败" in out or "取数失败" in out, tail(out, 2))


# ══════════════════════════════════════════════════════════════════════════════════
# A4 —— 触发锁：读(check_busy)/写(_make_lock) 必须走同一目录解析器
#   证据：dshquant_downloaders.md §2 HIGH-6（旧 :162 只 glob LOGS，而 _make_lock 有 5 个候选目录）
# ══════════════════════════════════════════════════════════════════════════════════
def t_a4():
    print("A4 manual_update：logs 不可写时锁落在别处，check_busy 也必须看得见")
    import data.manual_update as mu

    tmpA = Path(tempfile.mkdtemp(prefix="muA_"))       # 模拟「logs 不可写 → 锁落到其它候选目录」
    tmpB = Path(tempfile.mkdtemp(prefix="muB_"))       # 模拟 LOGS 本身
    _o_dirs, _o_logs, _o_auto = mu.lock_dirs, mu.LOGS, mu._auto_running
    lock = None
    try:
        mu.LOGS = tmpB
        mu.lock_dirs = lambda: [tmpA]
        mu._auto_running = lambda: False               # 隔离 psutil 扫描，避免误判成 busy
        lock, (err, tried) = mu._make_lock("20990101_000000")
        check("_make_lock 落在第一个可写候选目录（非 logs）",
              lock is not None and Path(lock).parent == tmpA, "%s (err=%s)" % (lock, err))
        busy, reason, _ = mu.check_busy()
        check("check_busy 看得见非 logs 目录里的触发锁",
              bool(busy) and "刚触发" in reason, "busy=%s / %s" % (busy, reason))
        check("check_busy 走共享目录解析器（单一真源：trigger_locks ← lock_dirs）",
              "trigger_locks" in inspect.getsource(mu.check_busy)
              and "lock_dirs" in inspect.getsource(mu.trigger_locks))
        if lock:
            Path(lock).unlink(missing_ok=True)
        busy2, reason2, _ = mu.check_busy()
        check("锁删除后恢复空闲（没有把旧锁永久当 busy）", not busy2, "%s / %s" % (busy2, reason2))
    finally:
        mu.lock_dirs, mu.LOGS, mu._auto_running = _o_dirs, _o_logs, _o_auto
        if lock and Path(lock).exists():
            Path(lock).unlink(missing_ok=True)
        shutil.rmtree(tmpA, ignore_errors=True)
        shutil.rmtree(tmpB, ignore_errors=True)


# ══════════════════════════════════════════════════════════════════════════════════
# A5 —— 健康巡检结论必须外传；_net_probe 死代码必须消失（不留"承诺了没做"）
#   证据：dshquant_downloaders.md §2 MEDIUM-11（旧 :242-244 s3 无 return；:43-54 _net_probe 零引用）
# ══════════════════════════════════════════════════════════════════════════════════
def t_a5():
    print("A5 manual_update_worker：health_check 结论落进 done；死代码 _net_probe 已删")
    import data as _data_pkg
    import data.manual_update_worker as muw

    check("死代码 _net_probe 已删除（或已被真正调用）",
          (not hasattr(muw, "_net_probe")) or ("_net_probe()" in
                                               inspect.getsource(muw.run)),
          "hasattr=%s" % hasattr(muw, "_net_probe"))

    class _FakeDP:
        """替身：run_step 恒成功；health_check 恒失败 —— 用来验证结论不被丢弃。"""
        FAILED_STEPS = []

        @staticmethod
        def run_step(name, cmd, timeout=3600, ok_exit=(0,)):
            return True

        @staticmethod
        def health_check():
            return False

    class _FakeSub:
        TimeoutExpired = subprocess.TimeoutExpired

        @staticmethod
        def run(cmd, **kw):
            # ★绝不放行真实的 incremental_daily_tushare.py（会写 bars.db）
            return type("R", (), {"returncode": 0, "stdout": "已入库 3 行", "stderr": ""})()

    tmp = Path(tempfile.mkdtemp(prefix="muw_"))
    _o_logs, _o_sub = muw.LOGS, muw.subprocess
    _o_mod = sys.modules.get("data.daily_pipeline")
    _o_attr = getattr(_data_pkg, "daily_pipeline", None)
    _had_attr = hasattr(_data_pkg, "daily_pipeline")
    _o_out, _o_err = sys.stdout, sys.stderr
    err = None
    try:
        muw.LOGS = tmp
        muw.subprocess = _FakeSub
        sys.modules["data.daily_pipeline"] = _FakeDP     # run() 内部 `import data.daily_pipeline as dp`
        _data_pkg.daily_pipeline = _FakeDP
        muw.run("20990101_000000")
    except Exception as e:                                # noqa: BLE001
        err = e
    finally:
        sys.stdout, sys.stderr = _o_out, _o_err
        muw.LOGS, muw.subprocess = _o_logs, _o_sub
        if _o_mod is None:
            sys.modules.pop("data.daily_pipeline", None)
        else:
            sys.modules["data.daily_pipeline"] = _o_mod
        if _had_attr:
            _data_pkg.daily_pipeline = _o_attr
        elif hasattr(_data_pkg, "daily_pipeline"):
            delattr(_data_pkg, "daily_pipeline")

    check("替身 dp 跑通 worker（run 未抛异常）", err is None, "%s: %s" % (type(err).__name__, err))
    done_files = sorted(tmp.glob("manual_update_*_done.json"))
    done = {}
    if done_files:
        done = json.loads(done_files[-1].read_text(encoding="utf-8"))
    check("worker 写出 done 状态文件", bool(done), str(done_files))
    check("health_check()=False → failed_steps 记录『数据健康巡检』",
          any("健康巡检" in s for s in done.get("failed_steps", [])),
          "failed_steps=%s" % done.get("failed_steps"))
    check("summary 里健康巡检为 ✗（不再恒 ✓）",
          any(s.startswith("数据健康巡检") and "✗" in s for s in done.get("summary", [])),
          "summary=%s" % [s for s in done.get("summary", []) if "健康巡检" in s])
    check("done 里不再有恒 null 的假字段 net_ok", "net_ok" not in done,
          "keys=%s" % sorted(done.keys()))
    shutil.rmtree(tmp, ignore_errors=True)


def main():
    t0 = time.time()
    for fn in (t_a1, t_a2, t_a3, t_a4, t_a5):
        try:
            fn()
        except Exception as e:                            # noqa: BLE001
            import traceback
            traceback.print_exc()
            check("%s 整体执行" % fn.__name__, False, "%s: %s" % (type(e).__name__, str(e)[:120]))
        print("")
    print("=" * 78)
    print("A 组回归：%s（%d 项失败 / 用时 %.1fs）" %
          ("全部通过" if not fails else "存在失败", len(fails), time.time() - t0))
    if fails:
        for f in fails:
            print("  ✗ " + f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
