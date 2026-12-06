# -*- coding: utf-8 -*-
"""data/sync_astock_data.py — A股数据增量同步（a-stock-data 3.8.0 端点 + mootdx，2026-09-16）

为什么需要它
------------
因子体检发现一批契约因子**卡在数据缺口**上（详见 `docs/因子数据需求清单.md`）：
  · 日内/分钟族 18 个：`minute.db` 只有 86 个散布交易日 → 月度 ICIR 无从计算（**只能增量累积**）
  · 涨停族 3 个：此前用「板块阈值 −0.3pp」近似判定涨停 → 需**交易所口径四池**（封板资金/炸板次数/连板）
  · 资金流：`ind_moneyflow` 此前只能用成交额代理 → 需**真实主力净额**
  · 机构族 3 个：本机无机构持仓数据 → 需**十大流通股东**明细
  · `div_yield`：需**未复权收盘价**（bars.db 的 adjust='none' 只有指数）
  · `ind_*` 行业层：现用**当前**行业成分回溯历史 = **前视偏差** → 需行业变迁史
本脚本把这些数据按日同步进本机缓存库，供因子评估链消费。

数据源与落库（全部零 key；本机实测 2026-09-16）
----------------------------------------------
| 步骤 | 来源 | 落库 | 说明 |
|---|---|---|---|
| pools | 东财 push2ex 四池（涨停/炸板/跌停/昨涨停） | `limit_pool.db` | 官方口径：连板数 lbc、封板资金 fund、炸板次数 zbc、所属行业 hybk |
| moneyflow | 东财 push2his 个股资金流（日级） | `moneyflow.db` | 主力/超大/大/中/小单净额 + 净占比 |
| holders | 东财 datacenter 十大流通股东 | `holders.db` | 机构类型判别（社保/基金/保险/QFII/券商/信托）→ inst_hold |
| survey | 东财 datacenter 机构调研 | `survey.db` | 调研次数/机构家数（取不到则跳过并记 skipped） |
| valuation | **baostock**（TCP，免注册） | `valuation.db` | PE/PB/PS/PCF + 换手 + isST + **未复权 close** |
| minute | 腾讯 mkline（每票 320 根 5m ≈ 8 交易日） | `minute.db::minute_5m` | 免费源无长历史 → **每日增量归档**（攒够窗口才能体检） |

⚠️ 已知边界（不掩盖）
  · 东财 `push2` 板块资金流（clist）在本机 **被拒**（RemoteDisconnected）→ 行业资金流改由
    `moneyflow.db` 按申万行业**聚合**个股主力净额得到（等价口径、可核对）。
  · 分钟长历史：所有免费源单次上限 320 根；通达信 TCP 在本机 K 线取数不通（mootdx `bars()` 全空，
    仅 F10 通路可用）→ 历史不可回补，只能向前累积。
  · `inst_surv`（机构调研强度）依赖 survey 步骤，取不到时该因子仍保持「未体检」。

用法
----
  python data/sync_astock_data.py                      # 增量（默认全步骤，universe=800）
  python data/sync_astock_data.py --limit 5            # 冒烟（只跑 5 只）
  python data/sync_astock_data.py --pool-days 60       # 四池回补 60 个交易日
  python data/sync_astock_data.py --steps pools,minute # 只跑指定步骤
  python data/sync_astock_data.py --valuation-start 2019-01-01
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sqlite3
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
# ★2026-11-15 修「LWQuant-AstockSync 每轮 rc=1，跑完 pools 就死」：
#   计划任务用 `python -u <仓>\data\sync_astock_data.py` 直接跑文件（config/task_launchers/*.cmd），
#   此时 `sys.path[0]` = **`data\` 目录**，而本文件用的是**绝对导入** `from data.code_norm import …`
#   ⇒ `ModuleNotFoundError: No module named 'data'`。实测 11-13 17:20 那轮：pools 两日入库后、
#   进 moneyflow 第一步就抛，**holders/survey/valuation/minute 四步从来没跑过**。
#   与 data/task_run.py:78-80 同一做法：把仓根放进 sys.path（幂等，`-m` 方式运行时也是空操作）。
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))
CACHE = BASE / "data" / "cache"
LOG_DIR = BASE / "logs"
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
_CTX = ssl.create_default_context()
_CTX.check_hostname = False
_CTX.verify_mode = ssl.CERT_NONE
EM_MIN_INTERVAL = 1.0            # 东财串行限流（skill 规定 ≥1s + 抖动）
EM_BREAKER = 8                   # 东财连续失败熔断阈值（超出即切独立备胎，避免空转）
_last_em = [0.0]

STEPS = ("pools", "moneyflow", "holders", "survey", "valuation", "minute")


# ────────────────────────── 基础设施 ──────────────────────────
def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def db(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(str(path), timeout=60)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    # ★2026-11-15 修「A←B 同步把 10-09 的修复覆盖成旧版」：`moneyflow.db::moneyflow_daily`
    #   有**两个**写入者（本文件 `sync_moneyflow` 与 `data/migration/p11_moneyflow.py`），
    #   并发时 `connect(timeout=60)` 的 busy 只有 60s，而对手写事务可跨上百次 HTTP 持锁 ~100s+
    #   ⇒ 实测在 65.3s 抛 `sqlite3.OperationalError: database is locked`（判别实验 `_tmp/lock_deep.py`：
    #   busy 60s → 65.3s 抛；同一对手下 busy 180s → 89.0s 成功）。
    #   与 p11_moneyflow.py:170 同位、同值 —— 两侧写同一张表，busy 必须给足且一致。
    con.execute("PRAGMA busy_timeout=180000")
    return con


def write_retry(con: sqlite3.Connection, fn, tries: int = 40,
                base: float = 0.5, cap: float = 15.0) -> None:
    """执行一次写操作；**只有被写锁挡住时**退避重试，其余错误一次说清。

    ★2026-10-09 事故的第三层兜底（与 `data/migration/p11_moneyflow.py::write_retry` 同款，
      两边写的是同一个库同一张表 `moneyflow.db::moneyflow_daily`）：
        主修 = ① 写事务缩到单票（持锁毫秒级） ② `PRAGMA busy_timeout=180000`
        本函数 = 万一对手持锁超过 180s、或其它瞬时 BUSY，也退避等待而不是让整轮 rc=1。
      40 次 × 上限 15s ⇒ 最长约 8 分钟；重试前先 `con.rollback()` 让事务可重入（不半截入库）。

    ★2026-11-21（R392，借鉴 khQuant `wal_repair`）：**只对「锁」退避**。
      分类委托 `data/db_health.classify`：
        lock    → 退避重试（本函数内联，保持与 p11 同款的 rollback 再试）
        corrupt → 不重试：`diagnose()` 跑 quick_check + 备份 -wal/-shm，抛 `DbHealthError`
        env     → 不碰文件：直接抛 `DbHealthError`（云盘占位/无权限/磁盘满）
        unknown → 原样抛出（不改变既有错误语义，不猜）
    """
    from data.db_health import DbHealthError, classify, db_path_of, diagnose

    delay = base
    for i in range(tries):
        try:
            fn()
            return
        except (sqlite3.OperationalError, sqlite3.DatabaseError, OSError) as e:
            kind = classify(e)["kind"]
            if kind == "lock" and i < tries - 1:
                try:
                    con.rollback()      # 重入前必须清掉半截事务，否则重试会一直撞同一个锁
                except Exception:
                    pass
                log(f"    [db] 写锁被占（{e}）⇒ {delay:.1f}s 后重试（第 {i+1}/{tries} 次）")
                time.sleep(delay)
                delay = min(delay * 2, cap)
                continue
            if kind in ("corrupt", "env"):
                info = diagnose(e, db_path_of(con))
                raise DbHealthError(info["kind"], info["reason"], info) from e
            raise


def http_get(url: str, referer: str = "", timeout: int = 20, throttle_em: bool = False) -> bytes:
    """GET（throttle_em=True 时走东财串行限流，防 IP 级风控）"""
    if throttle_em:
        gap = EM_MIN_INTERVAL + random.uniform(0.0, 0.4) - (time.time() - _last_em[0])
        if gap > 0:
            time.sleep(gap)
        _last_em[0] = time.time()
    h = {"User-Agent": UA, "Accept": "*/*", "Connection": "close"}
    if referer:
        h["Referer"] = referer
    req = urllib.request.Request(url, headers=h)
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=_CTX) as r:
                return r.read()
        except Exception as e:
            if attempt == 2:
                raise
            time.sleep(0.8 * (attempt + 1))
    return b""


def universe(n: int = 800) -> list:
    """与 factors/alpha191/engine.build_panel 同源选池：qfq 行数最多的前 n 只"""
    con = sqlite3.connect(f"file:{(CACHE / 'bars.db').as_posix()}?mode=ro", uri=True, timeout=30)
    try:
        rows = [r[0] for r in con.execute(
            "select code from bar_meta where adjust='qfq' and rows>=250 order by rows desc limit ?", (n,))]
    finally:
        con.close()
    return rows


def _c6(code: str) -> str:
    return str(code).split(".")[0]


def _tx_pre(code: str) -> str:
    """腾讯 symbol（★Q1：腾讯只认 bj 前缀，sz920061/sh920061 均无返回）"""
    from data.code_norm import to_tencent   # ★单一事实来源（Q1）
    return to_tencent(code)


def _em_secid(code: str) -> str:
    """东财 secid（★Q1：0.920061=西磁科技，1.920061 为空）"""
    from data.code_norm import to_em_secid   # ★单一事实来源（Q1）
    return to_em_secid(code)


def trading_days_back(days: int) -> list:
    """最近 N 个交易日（取自 bars.db 指数日历）"""
    con = sqlite3.connect(f"file:{(CACHE / 'bars.db').as_posix()}?mode=ro", uri=True, timeout=30)
    try:
        rows = [r[0] for r in con.execute(
            "select distinct date from daily_bar where adjust='none' and code='SH.000300' "
            "order by date desc limit ?", (days,))]
    finally:
        con.close()
    return sorted(str(x)[:10].replace("-", "") for x in rows)


# ────────────────────────── 1) 涨停四池 ──────────────────────────
_POOL_EP = {
    "zt": "getTopicZTPool?ut=7eea3edcaed734bea9cbfc24409ed989&dpt=wz.ztzt&Pageindex=0&pagesize=200&sort=fbt%3Aasc&date={d}",
    "zb": "getTopicZBPool?ut=7eea3edcaed734bea9cbfc24409ed989&dpt=wz.ztzt&Pageindex=0&pagesize=200&sort=fbt%3Aasc&date={d}",
    "dt": "getTopicDTPool?ut=7eea3edcaed734bea9cbfc24409ed989&dpt=wz.ztzt&Pageindex=0&pagesize=200&sort=fund%3Aasc&date={d}",
    "yzt": "getYesterdayZTPool?ut=7eea3edcaed734bea9cbfc24409ed989&dpt=wz.ztzt&Pageindex=0&pagesize=200&sort=zs%3Aasc&date={d}",
}


def init_pools(con: sqlite3.Connection) -> None:
    con.execute("""CREATE TABLE IF NOT EXISTS pool_rows (
        date TEXT, kind TEXT, code TEXT, name TEXT, pct REAL, price REAL,
        amount REAL, circ_mv REAL, turn REAL, lbc INTEGER, fund REAL, zbc INTEGER,
        hybk TEXT, first_seal TEXT, last_seal TEXT, zttj TEXT, days INTEGER,
        open_times INTEGER, raw TEXT, source TEXT, updated_at TEXT,
        PRIMARY KEY (date, kind, code))""")
    con.execute("CREATE INDEX IF NOT EXISTS idx_pool_date ON pool_rows(date, kind)")
    con.commit()


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# ── ★2026-10-04 D5：口径常量（写库方与契约共用同一份声明）────────────────────────
# `moneyflow.db::moneyflow_daily.main_ratio` 的**声明口径 = 小数（fraction）**，
# 与 data_contract.RATIO_UNITS["moneyflow.db::moneyflow_daily"]["main_ratio"] 一致。
# 为什么必须显式写出这个常量并做换算：本函数有**两个上游**
#   ① 新浪 `ratioamount`  → 本身是**小数**（实测库内 5,565,698 行 source='sina_moneyflow'）
#   ② 东财 push2his f57   → 是**百分数**（build_moneyflow.py:31-33 的实测记录：
#      "新浪 ratioamount 是小数(-0.1755 = -17.55%)、东财是百分数(4.53)，两源单位不同，混用必错"）
# 若东财分支直接写入，**同一列内就会混两种口径**，下游按 (code,date) 取到的比率会随机差 100×
# 且数值完全合法、不报错（实测两表对拍 median 比 = 99.999789）。故东财分支入库前显式 ÷100。
MAIN_RATIO_UNIT = "fraction"
_EM_RATIO_TO_UNIT = 0.01 if MAIN_RATIO_UNIT == "fraction" else 1.0


def _ratio_em(v):
    """东财百分数 → 本列声明口径（fraction）。None 保持 None（不在"上游没给"时造数）。"""
    n = _num(v)
    return None if n is None else n * _EM_RATIO_TO_UNIT


def _hithink_pool_fallback(con: sqlite3.Connection, d_compact: str, reason: str) -> dict:
    """★东财 push2ex 拿不到（四池合计 0 行）时，回落到**同花顺官方** hithink-finance 涨停/跌停/炸板池。

    为什么落到**另一张表** `pool_rows_hithink` 而不是 `pool_rows`：
      两个口径字段与语义都不同 —— 同花顺带 `continue_day_text`（"首板/2连板"文本）/
      `limit_up_reason`（涨停原因，东财 pool_rows **没有**）/`seal_money`/`max_seal_money`，
      且**没有 `yzt`（昨日涨停）池**；东财带 `hybk`/`fittings` 那套行业与 `raw` JSON。
      混进 `pool_rows` = 同表两口径，正是 AGENTS.md 明令禁止的静默坑。
    返回 `{fallback_used, ok, rows, as_of, errors, target, reason}`；异常不吞，进 `errors`。
    """
    d_iso = "%s-%s-%s" % (d_compact[:4], d_compact[4:6], d_compact[6:8])
    info = {"fallback_used": True, "reason": reason, "as_of": d_iso, "rows": 0, "ok": False,
            "errors": [], "target": "limit_pool.db::pool_rows_hithink"}
    try:
        if str(BASE) not in sys.path:
            sys.path.insert(0, str(BASE))
        from data import fetch_hithink_pools as HP                              # noqa: PLC0415
        fc = HP.client()
        errors, zeros = [], []
        n = HP.sync_pools(fc, con, d_iso, errors, False, int(HP.cfg()["pool_page_size"]), zeros)
        info["rows"], info["errors"], info["zero_pools"] = n, list(errors), list(zeros)
        info["ok"] = n > 0 and not errors
    except Exception as e:                                                      # noqa: BLE001
        info["errors"] = ["%s %s" % (type(e).__name__, str(e)[:160])]
    return info


def sync_pools(dates: list, con: sqlite3.Connection, stats: dict | None = None,
               hithink_fallback: bool = True) -> int:
    """东财 push2ex 四池（涨停/炸板/跌停/昨涨停）增量。

    ★2026-10-04 新增回落：某个交易日的**四池合计 0 行**（全部端点异常/返回空池）时，
    回落同花顺官方 hithink-finance 的 zt/dt/zb 三池，写入 `pool_rows_hithink`（**另一张表**），
    日志与 `stats["fallback"]` 里写明 `fallback_used=True` 及原因。
    ★返回值 `n` 与由此写进 `report["steps"]["pools"]` 的行数**包含回落行**（该域确实拿到了数据）；
      两种口径的拆分在 `stats["fallback"][*]["rows"]` 里可查，日志也逐日打印 —— 不静默混合。
    """
    init_pools(con)
    n = 0
    for d in dates:
        n_before, empty_kinds, errs = n, [], []
        for kind, ep in _POOL_EP.items():
            try:
                b = http_get("https://push2ex.eastmoney.com/" + ep.format(d=d),
                             "https://quote.eastmoney.com/", throttle_em=True)
                j = json.loads(b)
                pool = (j.get("data") or {}).get("pool") or []
            except Exception as e:
                errs.append("%s:%s" % (kind, type(e).__name__))
                log(f"  pool {d} {kind} 失败: {type(e).__name__} {str(e)[:60]}")
                continue
            if not pool:
                empty_kinds.append(kind)
            for x in pool:
                code = str(x.get("c") or "").zfill(6)
                if not code:
                    continue
                con.execute(
                    "INSERT OR REPLACE INTO pool_rows (date,kind,code,name,pct,price,amount,circ_mv,turn,"
                    "lbc,fund,zbc,hybk,first_seal,last_seal,zttj,days,open_times,raw,source,updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (d, kind, code, x.get("n"), _num(x.get("zdp")), _num(x.get("p")),
                     _num(x.get("amount")), _num(x.get("ltsz")), _num(x.get("hs")),
                     int(x.get("lbc") or 0), _num(x.get("fund")), int(x.get("zbc") or 0),
                     x.get("hybk"), str(x.get("fbt") or ""), str(x.get("lbt") or ""),
                     str(x.get("zttj") or ""), int(x.get("days") or 0), int(x.get("zbc") or 0),
                     json.dumps(x, ensure_ascii=False), "em_push2ex",
                     datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
                n += 1
            con.commit()

        got = n - n_before
        if got == 0:
            reason = ("东财 push2ex 该日四池合计 0 行（空池: %s；异常: %s）"
                      % (",".join(empty_kinds) or "无", ",".join(errs) or "无"))
            log(f"  [回落] fallback_used=True 原因={reason}")
            if hithink_fallback:
                info = _hithink_pool_fallback(con, d, reason)
                n += int(info["rows"])
                for e in info["errors"]:
                    log(f"  [回落-失败] {e}")
                log("  [回落] fallback_used=True 落到 %s → %d 行 ok=%s（不是 pool_rows，口径不混）"
                    % (info["target"], info["rows"], info["ok"]))
                if stats is not None:
                    stats.setdefault("fallback", []).append(info)
            else:
                log("  [回落] 未启用（--no-hithink-fallback）→ 该日如实记 0 行，不伪兜底")
                if stats is not None:
                    stats.setdefault("fallback", []).append(
                        {"fallback_used": False, "reason": reason, "date": d, "rows": 0})
        log(f"  pool {d} 完成（累计 {n} 行，本日 {got} 行）")
    return n


# ────────────────────────── 2) 个股资金流 ──────────────────────────
def init_moneyflow(con: sqlite3.Connection) -> None:
    # ★2026-10-04 D5：`main_ratio` 的声明口径见文件上方 MAIN_RATIO_UNIT（小数/fraction）。
    #   东财分支写库前必须经 _ratio_em() ÷100；新浪分支本身即小数。
    con.execute("""CREATE TABLE IF NOT EXISTS moneyflow_daily (
        date TEXT, code TEXT, main_net REAL, small_net REAL, mid_net REAL,
        large_net REAL, xlarge_net REAL, main_ratio REAL, close REAL, pct REAL,
        source TEXT, updated_at TEXT, PRIMARY KEY (date, code))""")
    con.execute("CREATE INDEX IF NOT EXISTS idx_mf_code ON moneyflow_daily(code, date)")
    con.commit()


#: moneyflow_daily 参与幂等比较的业务列（**排除 updated_at** 这类运行态列）
_MF_COLS = ("main_net", "small_net", "mid_net", "large_net", "xlarge_net",
            "main_ratio", "close", "pct", "source")


def _mf_diff(con: sqlite3.Connection, code: str, rec: list) -> tuple:
    """逐字段比对：返回 (需要写的行, 已一致行数)。

    ★2026-11-22 R398（借鉴 khQuant `_incoming_rows_unchanged`）：东财 `lmt=0` 每次返回**全历史**，
      旧实现每次都 `INSERT OR REPLACE` 全部行（800 只 ≈ 400 万行写入）⇒ 既慢又让「重导一遍」
      无法当核对。改为先读该 code 的现有行逐字段比对，只写差异；完全一致 ⇒ 0 写入。
    """
    rows = con.execute(
        "SELECT date, %s FROM moneyflow_daily WHERE code=?" % ", ".join(_MF_COLS),
        (code,)).fetchall()
    existing = {r[0]: tuple(r[1:]) for r in rows}
    diff = []
    same = 0
    for r in rec:
        if existing.get(r[0]) == tuple(r[2:]):
            same += 1
        else:
            diff.append(r)
    return diff, same


def sync_moneyflow(codes: list, con: sqlite3.Connection, source: str = "auto") -> int:
    """个股资金流日线（主力净额）

    主源：东财 push2his（**主力净额 + 四档明细**）—— 与 push2ex 同风控面，连续失败会熔断。
    备胎：新浪 `MoneyFlow.ssl_qsfx_zjlrqs`（**不同域名/不同风控面**，只给当日净额合计）
          —— 见 a-stock-data「备用源速查」：个股资金流 主源东财 push2 → 独立备胎 新浪。
    熔断：auto 模式下东财连续失败 `EM_BREAKER` 次即切新浪，本轮不再回头（避免 800 次空转）。

    ★2026-11-15 写锁修复（主治「与 p11_moneyflow 并发 → database is locked → 整轮 rc=1」）：
      旧实现「攒满 50 只才 commit」⇒ 一个写事务跨 50 次 HTTP（≈50s+，慢网更久），
      对方 `busy_timeout` 再大也会被这种长事务拖死。现改**每只一提交**（持锁毫秒级），
      单只失败走 `write_retry()` 退避重试（`INSERT OR REPLACE` 幂等，重试不会造重复行）。
    """
    init_moneyflow(con)
    n = 0            # 实际写入行数
    n_identical = 0  # 已一致（跳过写入）行数
    em_fail = 0
    use = source
    fields2 = "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61,f62,f63,f64,f65"
    for i, code in enumerate(codes, 1):
        rec = None
        if use in ("auto", "em") and em_fail < EM_BREAKER:
            u = ("https://push2his.eastmoney.com/api/qt/stock/fflow/daykline/get?lmt=0&klt=101"
                 f"&secid={_em_secid(code)}&fields1=f1,f2,f3,f7&fields2={fields2}")
            try:
                j = json.loads(http_get(u, "https://data.eastmoney.com/", throttle_em=True))
                kl = ((j.get("data") or {}).get("klines")) or []
                rows = []
                for line in kl:
                    p = line.split(",")
                    if len(p) < 13:
                        continue
                    # ★D5：p[6]=主力净占比（f57，**百分数**）→ _ratio_em() 归一到本列声明口径
                    #   （小数）；p[11]=收盘价、p[12]=涨跌幅 原样。
                    rows.append((p[0], code, _num(p[1]), _num(p[2]), _num(p[3]), _num(p[4]),
                                 _num(p[5]), _ratio_em(p[6]), _num(p[11]), _num(p[12]),
                                 "em_push2his"))
                if rows:
                    rec = rows
                    em_fail = 0
                else:
                    em_fail += 1
            except Exception:
                em_fail += 1
        if rec is None and use in ("auto", "sina", "em"):
            rec = _moneyflow_sina(code)
        if rec:
            # ★R398：先逐字段比对，只写差异（全历史同值时 0 写入）
            diff, same = _mf_diff(con, code, rec)
            n_identical += same
            if not diff:
                if i % 50 == 0:
                    log(f"  moneyflow {i}/{len(codes)}（写 {n} / 已一致 {n_identical}，源={use}，"
                        f"东财连败 {em_fail}）")
                continue
            rec = diff

            # ★写事务 = 单票：DN 只在这只票的几十行上持锁（毫秒级），并发对手只需等毫秒
            def _flush(rs=tuple(rec)):
                now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                for r in rs:
                    con.execute(
                        "INSERT OR REPLACE INTO moneyflow_daily (date,code,main_net,small_net,mid_net,"
                        "large_net,xlarge_net,main_ratio,close,pct,source,updated_at) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (*r, now))
                con.commit()
            write_retry(con, _flush)
            n += len(rec)
        if i % 50 == 0:
            log(f"  moneyflow {i}/{len(codes)}（写 {n} / 已一致 {n_identical}，源={use}，"
                f"东财连败 {em_fail}）")
    try:
        from data.import_contract import Result
        _r = Result(source="moneyflow", period="mf", window=("", ""))
        _r.written, _r.identical = int(n), int(n_identical)
        log(_r.line())
    except Exception:
        pass
    return n


def _moneyflow_sina(code: str) -> list:
    """新浪个股资金流备胎（不同风控面）：返回 [(date, code, main_net, ..., main_ratio, ...)]

    ★2026-10-04 D5：原实现把 `main_ratio` 写死 `None`（第 8 位），而新浪**本来就给了**
    `ratioamount`（净流入率，**小数**，与 data/migration/p11_moneyflow.py:175 的登记一致）。
    "上游给了却没读"与"上游没给"是两回事，写 NULL 会让下游以为该日没这个字段。
    现按声明口径（MAIN_RATIO_UNIT=fraction）原样读入；缺键仍为 None（不造数）。
    """
    k = code.split(".")[0]
    pre = ("bj" if k.startswith(("92", "8", "4"))
           else "sh" if k.startswith(("6", "9", "5")) else "sz") + k
    u = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
         f"MoneyFlow.ssl_qsfx_zjlrqs?page=1&num=250&sort=opendate&asc=0&daima={pre}")
    try:
        raw = http_get(u, "https://finance.sina.com.cn/", timeout=15).decode("utf-8", "ignore")
        arr = json.loads(raw[raw.index("["): raw.rindex("]") + 1])
    except Exception:
        return []
    out = []
    for x in arr:
        d = str(x.get("opendate") or "")[:10]
        if not d:
            continue
        out.append((d, code, _num(x.get("netamount")), None, None, None, None,
                    _num(x.get("ratioamount")),
                    _num(x.get("trade")), _num(x.get("changepercent")), "sina_moneyflow"))
    return out


# ────────────────────────── 3) 十大流通股东（机构持仓） ──────────────────────────
_HOLDER_TYPE = (
    ("社保", ("社保基金", "社会保障基金")),
    ("QFII", ("香港中央结算", "QFII", "UBS", "MORGAN", "GOLDMAN", "JPMORGAN", "CITIGROUP",
              "MERRILL", "BARCLAYS", "DEUTSCHE", "CREDIT SUISSE", "NOMURA", "ABU DHABI",
              "GIC ", "TEMASEK", "VANGUARD", "BLACKROCK")),
    ("保险", ("保险", "人寿", "养老", "财险", "人保", "太平洋安泰")),
    ("基金", ("基金", "资产管理", "理财")),
    ("券商", ("证券", "券商")),
    ("信托", ("信托",)),
)


def holder_type(name: str) -> str:
    s = str(name or "")
    for t, kws in _HOLDER_TYPE:
        if any(k in s for k in kws):
            return t
    return "其他"


def init_holders(con: sqlite3.Connection) -> None:
    con.execute("""CREATE TABLE IF NOT EXISTS free_holders (
        end_date TEXT, code TEXT, holder_name TEXT, hold_num REAL, free_ratio REAL,
        hold_change TEXT, change_ratio REAL, holder_type TEXT, rank INTEGER,
        source TEXT, updated_at TEXT, PRIMARY KEY (end_date, code, holder_name))""")
    con.execute("CREATE INDEX IF NOT EXISTS idx_fh_code ON free_holders(code, end_date)")
    con.commit()


def sync_holders(codes: list, con: sqlite3.Connection) -> int:
    init_holders(con)
    # ★2026-12-01：先确保**最新报告期全市场**覆盖。日更只跑 --universe 800，Q3 曾只有
    #   784/5,525 只；东财按 END_DATE 分页 57 页可一次补齐 5,650 只（约 70s）。
    #   已达标（≥80%）则只做一次 COUNT，不重复下载。
    try:
        import os as _os
        if not _os.environ.get("DSQ_SKIP_HOLDERS_PERIOD"):
            from data.fill_free_holders_period import latest_period, status as _fh_status, fill_period
            _p = latest_period()
            _st = _fh_status(_p)
            if _st.get("ok") and float(_st.get("period_coverage_pct") or 0) < 80:
                log(f"  holders {_p} 全市场覆盖 {_st.get('period_coverage_pct')}% < 80% → 批量补齐…")
                _r = fill_period(_p, page_size=1000, only_missing=True,
                                 progress=lambda pg, tp, n: log(
                                     f"  holders {_p} 批量 [{pg}/{tp or '?'}] +{n:,} 行")
                                 if pg % 10 == 0 else None)
                log(f"  holders {_p} 批量完成：+{_r.get('inserted', 0):,} 行 / {_r.get('elapsed')}s")
    except Exception as e:  # noqa: BLE001
        log(f"  holders 最新期批量补齐跳过：{type(e).__name__} {str(e)[:80]}")
    n = 0
    for i, code in enumerate(codes, 1):
        u = ("https://datacenter-web.eastmoney.com/api/data/v1/get?reportName=RPT_F10_EH_FREEHOLDERS"
             "&columns=ALL&filter=(SECUCODE%3D%22" + code.replace(".", "%2E") + "%22)"
             "&pageSize=200&sortColumns=END_DATE%2CHOLD_NUM&sortTypes=-1%2C-1&source=WEB&client=WEB")
        try:
            j = json.loads(http_get(u, "https://emweb.securities.eastmoney.com/", throttle_em=True))
            rows = ((j.get("result") or {}) or {}).get("data") or []
        except Exception as e:
            log(f"  holders {code} 失败: {type(e).__name__} {str(e)[:50]}")
            continue
        # 保留最近 12 期（≈3 年）——**不能只留 3 期**：月度 IC 序列至少要 7 个点才可评级，
        #   截断到 3 期会让 inst_hold/shebao_hold 永远「数据不足」（2026-09-16 实测踩到）。
        periods = sorted({str(r.get("END_DATE"))[:10] for r in rows}, reverse=True)[:12]
        for r in rows:
            ed = str(r.get("END_DATE"))[:10]
            if ed not in periods:
                continue
            hn = str(r.get("HOLDER_NAME") or "")
            con.execute(
                "INSERT OR REPLACE INTO free_holders (end_date,code,holder_name,hold_num,free_ratio,"
                "hold_change,change_ratio,holder_type,rank,source,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (ed, code, hn, _num(r.get("HOLD_NUM")), _num(r.get("FREE_HOLDNUM_RATIO")),
                 str(r.get("HOLD_NUM_CHANGE") or ""), _num(r.get("CHANGE_RATIO")),
                 holder_type(hn), int(r.get("HOLDER_RANK") or 0), "em_f10_freeholders",
                 datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
            n += 1
        if i % 50 == 0:
            con.commit()
            log(f"  holders {i}/{len(codes)}（{n} 行）")
    con.commit()
    return n


# ────────────────────────── 4) 机构调研 ──────────────────────────
def init_survey(con: sqlite3.Connection) -> None:
    con.execute("""CREATE TABLE IF NOT EXISTS org_survey (
        date TEXT, code TEXT, name TEXT, org_num REAL, receive_way TEXT, receive_place TEXT,
        receive_obj TEXT, source TEXT, updated_at TEXT, PRIMARY KEY (date, code, org_num))""")
    con.commit()


def sync_survey(codes: list, con: sqlite3.Connection, pages: int = 3) -> int:
    """东财机构调研（按日列表，非按票；取最近 pages 页 ≈ 全部个股）"""
    init_survey(con)
    n = 0
    for rpt in ("RPT_ORG_SURVEY", "RPT_ORG_SURVEYNEW"):
        got = 0
        for pg in range(1, pages + 1):
            u = ("https://datacenter-web.eastmoney.com/api/data/v1/get?reportName=" + rpt +
                 "&columns=ALL&pageSize=500&pageNumber=" + str(pg) +
                 "&sortColumns=RECEIVE_START_DATE&sortTypes=-1&source=WEB&client=WEB")
            try:
                j = json.loads(http_get(u, "https://data.eastmoney.com/", throttle_em=True))
                rows = ((j.get("result") or {}) or {}).get("data") or []
            except Exception as e:
                log(f"  survey {rpt} p{pg} 失败: {type(e).__name__} {str(e)[:50]}")
                break
            if not rows:
                break
            for r in rows:
                cd = str(r.get("SECURITY_CODE") or "").zfill(6)
                if not cd:
                    continue
                con.execute(
                    "INSERT OR REPLACE INTO org_survey (date,code,name,org_num,receive_way,"
                    "receive_place,receive_obj,source,updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    (str(r.get("RECEIVE_START_DATE") or "")[:10], cd, r.get("SECURITY_NAME_ABBR"),
                     _num(r.get("RECEIVE_OBJECT_NUM") or r.get("NUM")), r.get("RECEIVE_WAY"),
                     r.get("RECEIVE_PLACE"), str(r.get("RECEIVE_OBJECT") or "")[:200], rpt,
                     datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
                n += 1
                got += 1
            con.commit()
        if got:
            log(f"  survey {rpt}: {got} 行")
            break
    con.commit()
    return n


# ────────────────────────── 5) 估值/未复权价（baostock） ──────────────────────────
def init_valuation(con: sqlite3.Connection) -> None:
    con.execute("""CREATE TABLE IF NOT EXISTS valuation_daily (
        date TEXT, code TEXT, close REAL, pe_ttm REAL, pb_mrq REAL, ps_ttm REAL, pcf_ttm REAL,
        turn REAL, is_st INTEGER, source TEXT, updated_at TEXT, PRIMARY KEY (date, code))""")
    con.execute("CREATE INDEX IF NOT EXISTS idx_val_code ON valuation_daily(code, date)")
    con.commit()


def sync_valuation(codes: list, con: sqlite3.Connection, start: str, end: str) -> int:
    """baostock：PE/PB/PS/PCF + 换手 + ST + **未复权收盘价**（adjustflag=3）"""
    init_valuation(con)
    try:
        import baostock as bs
    except Exception as e:
        log(f"  valuation 跳过（baostock 不可用: {e}）")
        return 0
    lg = bs.login()
    if lg.error_code != "0":
        log(f"  valuation 登录失败: {lg.error_msg}")
        return 0
    n = 0
    try:
        for i, code in enumerate(codes, 1):
            c6 = _c6(code)
            bs_code = ("sh." if c6.startswith(("6", "9", "5")) else "sz.") + c6
            rs = bs.query_history_k_data_plus(
                bs_code, "date,close,peTTM,pbMRQ,psTTM,pcfNcfTTM,turn,isST",
                start_date=start, end_date=end, frequency="d", adjustflag="3")
            if rs.error_code != "0":
                continue
            while rs.next():
                r = rs.get_row_data()
                con.execute(
                    "INSERT OR REPLACE INTO valuation_daily (date,code,close,pe_ttm,pb_mrq,ps_ttm,"
                    "pcf_ttm,turn,is_st,source,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (r[0], code, _num(r[1]), _num(r[2]), _num(r[3]), _num(r[4]), _num(r[5]),
                     _num(r[6]), int(_num(r[7]) or 0), "baostock",
                     datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
                n += 1
            if i % 50 == 0:
                con.commit()
                log(f"  valuation {i}/{len(codes)}（{n} 行）")
        con.commit()
    finally:
        try:
            bs.logout()
        except Exception:
            pass
    return n


# ────────────────────────── 6) 分钟（腾讯，滚动归档） ──────────────────────────
def sync_minute(codes: list, con: sqlite3.Connection, freq: str = "m5") -> int:
    """腾讯 mkline（单次 ≤320 根）→ minute.db::minute_5m（INSERT OR REPLACE 幂等）

    免费源无长历史（m5≈8 交易日/次）→ 本步骤的价值在**每日累积**，攒够窗口后日内因子才可体检。
    """
    con.execute("""CREATE TABLE IF NOT EXISTS minute_5m (
        code TEXT, trade_time TEXT, open REAL, high REAL, low REAL, close REAL,
        volume REAL, amount REAL, source TEXT, PRIMARY KEY (code, trade_time))""")
    con.commit()
    n = 0
    for i, code in enumerate(codes, 1):
        pre = _tx_pre(code)
        u = f"https://ifzq.gtimg.cn/appstock/app/kline/mkline?param={pre},{freq},,320"
        try:
            j = json.loads(http_get(u, "https://gu.qq.com/", timeout=15))
            arr = ((j.get("data") or {}).get(pre) or {}).get(freq) or []
        except Exception:
            continue
        for row in arr:
            if len(row) < 6:
                continue
            tt = str(row[0])
            ts = f"{tt[0:4]}-{tt[4:6]}-{tt[6:8]} {tt[8:10]}:{tt[10:12]}:00"
            con.execute(
                "INSERT OR REPLACE INTO minute_5m (code,trade_time,open,high,low,close,volume,amount,source) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (code, ts, _num(row[1]), _num(row[3]), _num(row[4]), _num(row[2]),
                 _num(row[5]) and _num(row[5]) * 100, None, "tencent_mkline"))
            n += 1
        if i % 100 == 0:
            con.commit()
            log(f"  minute {i}/{len(codes)}（{n} 行）")
    con.commit()
    return n


# ────────────────────────── 主流程 ──────────────────────────
def main() -> int:
    ap = argparse.ArgumentParser(description="A股数据增量同步（a-stock-data + mootdx + baostock）")
    ap.add_argument("--universe", type=int, default=800)
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 只（冒烟）")
    ap.add_argument("--steps", default=",".join(STEPS))
    ap.add_argument("--pool-days", type=int, default=2,
                    help="四池回补天数（实测：push2ex 只服务最近约 2-3 周，更早日期返回 0 行 → 默认只取近 2 日）")
    ap.add_argument("--no-hithink-fallback", dest="hithink_fallback", action="store_false",
                    help="关闭「东财四池 0 行 → 回落同花顺 hithink（写 pool_rows_hithink）」接线（默认开启）")
    ap.add_argument("--mf-source", default="auto", choices=("auto", "em", "sina"),
                    help="资金流源：auto=东财优先+连败熔断切新浪 / em=只用东财 / sina=只用新浪")
    ap.add_argument("--survey-pages", type=int, default=3,
                    help="机构调研页数（每页 500 行；日常 3 页≈近一周，回补可调大，如 30 页≈近 5 个月）")
    ap.add_argument("--valuation-start", default="2019-01-01")
    ap.add_argument("--valuation-days", type=int, default=0,
                    help=">0 时只取最近 N 天（日常增量用）")
    # ★2026-11-18 R370：moneyflow / holders / survey 写**三个独立库**，可并行子进程；
    #   每个子进程保留自己的 1 req/s 限流 ⇒ 合计约 2 req/s（不放大到 14 线程去轰东财）。
    ap.add_argument("--parallel-io", action="store_true",
                    help="moneyflow/holders/survey 并行子进程（独立库；各 1 req/s，合计≤2~3 req/s）")
    ap.add_argument("--report-tag", default="", help=argparse.SUPPRESS)
    args = ap.parse_args()

    steps = [s.strip() for s in args.steps.split(",") if s.strip()]
    codes = universe(args.universe)
    if args.limit:
        codes = codes[:args.limit]
    today = datetime.now().strftime("%Y-%m-%d")
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log(f"同步开始：universe={len(codes)} 步={steps} 日期={today}")
    t0 = time.time()
    report = {"ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "universe": len(codes),
              "steps": {}, "skipped": []}

    # ★R370：把长而独立的 moneyflow / holders / survey 拆到子进程并发（各自 1 req/s 限流、
    #   各自独立 sqlite 库，互不抢写锁）；主进程继续 pools/valuation/minute。
    _par = [s for s in ("moneyflow", "holders", "survey") if s in steps]
    _parallel = (bool(args.parallel_io) and len(_par) >= 2
                 and os.environ.get("DSQ_ASTOCK_CHILD") != "1")
    _procs = []
    if _parallel:
        steps = [s for s in steps if s not in _par]
        _env = dict(os.environ)
        _env["DSQ_ASTOCK_CHILD"] = "1"
        for _s in _par:
            _cmd = [sys.executable, "-u", str(Path(__file__).resolve()),
                    "--steps", _s, "--universe", str(args.universe), "--limit", str(args.limit),
                    "--report-tag", _s, "--mf-source", args.mf_source,
                    "--survey-pages", str(args.survey_pages)]
            log(f"[并行] 启动子步骤 {_s}（独立库 + 独立 1 req/s 限流）")
            _procs.append((_s, subprocess.Popen(_cmd, env=_env, stdout=sys.stdout, stderr=sys.stderr)))

    if "pools" in steps:
        con = db(CACHE / "limit_pool.db")
        try:
            n = sync_pools(trading_days_back(args.pool_days), con, report,
                           args.hithink_fallback)
            report["steps"]["pools"] = n
        finally:
            con.close()

    if "moneyflow" in steps:
        con = db(CACHE / "moneyflow.db")
        try:
            report["steps"]["moneyflow"] = sync_moneyflow(codes, con, args.mf_source)
        finally:
            con.close()

    if "holders" in steps:
        con = db(CACHE / "holders.db")
        try:
            report["steps"]["holders"] = sync_holders(codes, con)
        finally:
            con.close()

    if "survey" in steps:
        con = db(CACHE / "survey.db")
        try:
            n = sync_survey(codes, con, pages=args.survey_pages)
            report["steps"]["survey"] = n
            if not n:
                report["skipped"].append("survey: 东财机构调研端点未返回数据")
        finally:
            con.close()

    if "valuation" in steps:
        con = db(CACHE / "valuation.db")
        try:
            start = args.valuation_start
            if args.valuation_days > 0:
                start = (datetime.now() - timedelta(days=args.valuation_days)).strftime("%Y-%m-%d")
            n = sync_valuation(codes, con, start, today)
            report["steps"]["valuation"] = n
            if not n:
                report["skipped"].append("valuation: baostock 未返回（未登录/网络）")
        finally:
            con.close()

    if "minute" in steps:
        con = db(CACHE / "minute.db")
        try:
            report["steps"]["minute"] = sync_minute(codes, con)
        finally:
            con.close()

    _bad = []
    if _parallel:
        for _s, _p in _procs:
            _rc = _p.wait()
            log(f"[并行] 子步骤 {_s} 结束 rc={_rc}")
            if _rc:
                _bad.append(_s)
            try:
                _j = json.loads((LOG_DIR / f"astock_sync_latest_{_s}.json").read_text(encoding="utf-8"))
                report["steps"].update(_j.get("steps") or {})
                report["skipped"].extend(_j.get("skipped") or [])
            except Exception as _e:
                log(f"[并行] 子步骤 {_s} 报告读取失败: {_e}")
        report["parallel_io"] = _par

    report["elapsed_s"] = round(time.time() - t0, 1)
    _sfx = ("_" + args.report_tag) if args.report_tag else ""
    p = LOG_DIR / f"astock_sync_{datetime.now():%Y%m%d_%H%M%S}{_sfx}.json"
    p.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    (LOG_DIR / f"astock_sync_latest{_sfx}.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"同步完成：{report['steps']} 用时 {report['elapsed_s']}s → {p.name}")
    if report["skipped"]:
        log(f"⚠️ 跳过项：{report['skipped']}")
    # ★R370：任一并行子步骤失败 ⇒ 父任务 rc=1（不再"子进程失败但任务显示成功"）
    if _bad:
        log(f"✗ 并行子步骤失败：{_bad}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
