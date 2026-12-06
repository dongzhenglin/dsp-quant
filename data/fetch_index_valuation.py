# -*- coding: utf-8 -*-
"""data/fetch_index_valuation.py — 指数估值（蛋卷/雪球「指数估值」）落地与按日累积，★2026-10-02 新增。

背景与定位（**必须如实理解**）：
  · 需求侧：DSHQuant **此前没有任何「指数估值」数据**（35+ 张表实测无一张含指数 PE/PB/百分位）。
  · 供侧（源自 `github.com/hillerliao/index_valuation` 所用口径）：雪球/蛋卷公开接口
    `https://danjuanfunds.com/djapi/index_eva/dj` —— **只给当日快照**（63 个指数），
    它自己的"历史"是把每日快照攒进 CSV；**该接口不提供历史回补**。
    ⇒ 因此本脚本的价值是**补齐数据类型的缺失 + 从此按日累积**，
      **不是**回补历史（历史无从获取，这属如实边界）。
  · 另一个可选源：中证官方 `NNNNNNindicator.xls`（技能 §12.3）只覆盖近约 20 个交易日，
    且只给 PE/股息率（**无 PB**）→ 作为**第二口径**单独表，不混用。

产出：`data/cache/index_valuation.db`
  · `index_valuation_daily(date, index_code, ...)` —— 主表，PK(date, index_code)，来源 danjuan
  · `index_valuation_csi(date, index_code, ...)` —— 中证官方口径（PE 两种股本口径 + 股息率），单独表

用法：
    python data/fetch_index_valuation.py --dry-run          # 只看能取到多少
    python data/fetch_index_valuation.py                    # 抓当日快照并入库（幂等）
    python data/fetch_index_valuation.py --seed-csv <path>  # 另：导入第三方攒的 CSV 作为历史种子（标记来源）
    python data/fetch_index_valuation.py --status
    python data/fetch_index_valuation.py --with-csi          # 同轮抓中证官方口径（第二口径，独立表）
    # ★2026-11-29 R718：中证口径的并发/超时/预算（默认 4 路 / 12s / 240s；404 有 30 天缓存）
    python data/fetch_index_valuation.py --with-csi --csi-workers 4 --csi-timeout 12 --csi-budget 240
    python data/fetch_index_valuation.py --csi --csi-recheck-404   # 强制重探历史上 404 的指数
    # ★2026-12-03：主源（蛋卷）在本机被 TLS 重置（WinError 10054）⇒ 脚本内指数退避重试；
    #   最终仍失败且带 --with-csi 时自动降级到中证官方口径（写 CSI 独立表 + 回填主表整日缺失），
    #   返回 rc=6（部分完成、下轮继续；全仓约定），不再一次 urlopen 失败就判死整轮。
    python data/fetch_index_valuation.py --with-csi --retries 4 --retry-base 2.0   # 重试参数可调

退出码：0=完成；1=真失败（主源+官方口径一行都没拿到 / 交易日历不可用等）；
        2=拒绝非交易日落库（`--date` 指向非交易日）；6=部分完成（主源缺失、官方口径已入库，下轮继续）。

★as_of 口径（2026-10-04 B1 修复，务必如实理解）：
    不传 `--date` → as_of = **最近已收盘交易日**（`sector.db::trading_calendar`，
      复用 `data/cnequity_source.py:latest_closed_trade_date()`），**不是系统日期**；
      交易日历取不到 → **拒绝落库并 return 1**（不拿系统日期兜底，同仓 `fetch_hot_rank.py:219-229` 范式）。
    显式 `--date` → 允许覆盖，但先校验该日**确实是交易日**，否则拒绝落库（逃生舱也有闸）。
    历史库内已有 5 个非交易日分区（2026-01-17/18、2026-10-02/03/04，共 315 行），
      属修复前写坏的数据，清理脚本：`scripts/cleanup_nontrading_snapshots.py`（先 --dry-run）。
"""
from __future__ import annotations

import argparse
import csv
import http.client
import json
import random
import socket
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
DB = BASE / "data" / "cache" / "index_valuation.db"
API = "https://danjuanfunds.com/djapi/index_eva/dj"
REFERER = "https://danjuanfunds.com/rn/value-center"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"
SOURCE = "danjuan:index_eva"

# ★2026-12-03：主源在本机被 **TLS 层**重置（`URLError: <urlopen error [WinError 10054] 远程主机强迫
#   关闭了一个现有的连接。>`，0.05s 级），不是脚本 bug、也不像"偶发抖动"：近 7 天 25 次里 11 次 rc=1
#   全是这一句，任务层 `config/task_console.yaml::retry`（max=1、20s）跑完 8 次仍全失败 ⇒ 单靠外层
#   重试不够。这里在脚本内做**指数退避重试**（2s/4s/8s + 抖动，默认总 4 次尝试），并把主源最终失败
#   引导到「中证官方口径兜底 + 整日回填」，返回 rc=6（部分完成、下轮继续，全仓约定）。
RETRY_DEFAULT = 4            # 总尝试次数（含首次）；--retries 可调
RETRY_BASE_DEFAULT = 2.0     # 退避基数秒：第 2 次前 2s、第 3 次前 4s、第 4 次前 8s（再叠 ≤15% 抖动）

# 最近一次 `fetch_snapshot()` 的诊断信息（只做日志用，**不改** fetch_snapshot 的返回契约）。
# 为什么用模块级状态：失败降级时要如实打印「主源被网络拦截/重试 N 次失败」，而 fetch_snapshot()
# 历史上返回 list（main/测试都直接消费），塞进返回值会改契约、牵连调用方。
_LAST_FETCH = {"attempts": 0, "max_attempts": RETRY_DEFAULT,
               "last_error": "", "kind": ""}

# 「本轮重试参数」：main 解析 `--retries/--retry-base` 后写入，再以**无参**方式调 `fetch_snapshot()`。
# 为什么不直接 `fetch_snapshot(retries=..., retry_base=...)`：同仓守卫
#   `validation/test_downloader_fixes_B.py::B1` 用**无参 lambda** 替换 `fetch_snapshot`，
#   直接传关键字会 TypeError；本任务禁止改守卫文件 ⇒ 用模块级配置保持"main 只调 fetch_snapshot()"。
_RETRY_CFG = {"retries": RETRY_DEFAULT, "retry_base": RETRY_BASE_DEFAULT}

# ★2026-10-04 B1：`--date` 指向非交易日时置位 → 入口转成非 0 退出码。
#   为什么不用 return 值：`main()` 的返回值若调用方忘了 `sys.exit()` 就会退化成"永远 0"，
#   而"非交易日拒绝落库"必须让 runner 看见非 0（失败必须如实失败）。本文件入口本来就是
#   `sys.exit(main())`，这里再加一层标记是为了让"拒绝"与"取数失败"用不同退出码（2 vs 1）。
_REJECTED_NONTRADING = {"flag": False}

# ttype → 指数类型（白名单映射；未知值原样保留，不猜）
# ★实测：上游 ttype 是**字符串**（"1"/"2"/"3"），种子 CSV 里又是中文（"宽基指数"）→ 两种键都要覆盖并归一到同一套词表。
TYPE_MAP = {"1": "宽基", "2": "行业", "3": "策略", "4": "主题", "5": "海外",
            1: "宽基", 2: "行业", 3: "策略", 4: "主题", 5: "海外",
            "宽基指数": "宽基", "行业指数": "行业", "策略指数": "策略", "主题指数": "主题"}
EVA_MAP = {"low": "偏低", "normal": "正常", "high": "偏高"}


def _num(x, zero_null: bool = False):
    """转数值。

    ★`zero_null=True` 用于 **pe/pb/roe** 这类"不可能真为 0"的字段：上游用 0 表示**无数据**
    （实测 `SZ399393 国证地产 pe=0 roe=0`，而 `pe_percentile` 的 0 是**合法的第 0 百分位**，
    两者语义不同，不能一律当无数据）。
    """
    try:
        if x in (None, "", "--"):
            return None
        v = float(x)
        if zero_null and v == 0:
            return None
        return v
    except (TypeError, ValueError):
        return None


def _describe_exc(e: BaseException) -> str:
    """异常 → 一行可读文本（日志用；截断 160 字，避免一条 traceback 淹掉控制台）。"""
    return "%s: %s" % (type(e).__name__, str(e)[:160])


def _is_retryable(e: BaseException) -> bool:
    """★只对**网络类**异常重试（2026-12-03）。

    为什么必须分类：主源失败有两种完全不同的性质 ——
      · **网络类**（TLS 被重置 / 连接被掐 / 超时 / 5xx）：换一次时机就可能过 ⇒ 值得退避重试；
      · **形态类**（HTTP 200 但响应体不是 JSON，`fetch_snapshot` 主动抛 `RuntimeError`）：
        上游改了结构或被风控页顶替，**重试一万次也是同一份坏数据** ⇒ 立即失败、不做无意义重试
        （同时也避免把真问题拖进 4 次重试的等待里、掩盖首次错误的时点）。
    覆盖（与任务书口径一致）：URLError / ConnectionResetError（含 WinError 10054）/ TimeoutError /
      RemoteDisconnected / HTTP 5xx；4xx 属"请求本身不对"，不重试。
    """
    if isinstance(e, urllib.error.HTTPError):
        return 500 <= int(getattr(e, "code", 0) or 0) < 600
    if isinstance(e, urllib.error.URLError):
        # urllib 会把底层 socket 异常包进 URLError.reason：TLS 重置实测就是
        # URLError(reason=ConnectionResetError(10054, ...))；reason 是字符串的（如 bad url）
        # 属配置/形态问题，不重试。
        reason = getattr(e, "reason", None)
        return isinstance(reason, (ConnectionError, TimeoutError, socket.timeout,
                                   http.client.HTTPException))
    return isinstance(e, (ConnectionError, TimeoutError, socket.timeout,
                          http.client.RemoteDisconnected, http.client.HTTPException))


def _fetch_snapshot_once() -> list:
    """单次尝试：GET 蛋卷「指数估值」快照并解析（口径与 2026-10-03 版**完全一致**）。

    ★为什么把原 `fetch_snapshot()` 的正文拆成"单次尝试"：重试必须只包住**网络+解析**这一段，
      且每次尝试都重新打开 `capture` 归档通道（成功的那次才 publish；失败没有响应体可归档）。
      口径/字段/`RuntimeError` 判据一字未改，见下方注释。
    """
    req = urllib.request.Request(API, headers={"User-Agent": UA, "Referer": REFERER,
                                              "Accept": "application/json"})
    # ★2026-10-03：归档原始响应 + 校验响应体形态。
    #   为什么这张表最需要归档：上游**只给当日快照、无历史回补**，
    #   而它已经因为任务漏注册永久缺了 8.5 个月（2026-01-21~2026-10-01）。
    #   归档后至少能回答「那天到底是没跑到，还是上游返回了非 JSON/风控页」。
    #   归档默认 dry-run（DSQ_RAW_ARCHIVE=1 才真正落盘），不会突然吃磁盘。
    #   ★注意：本脚本常被当脚本直接跑（`python data/fetch_index_valuation.py`），
    #     那时仓库根**不在 sys.path 上**，`from data.raw_archive import ...` 会报
    #     ModuleNotFoundError: No module named 'data'（实测踩到）。所以显式补路径。
    if str(BASE) not in sys.path:
        sys.path.insert(0, str(BASE))
    from data.raw_archive import capture
    with capture("danjuan", dataset="index_valuation") as ch:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
            status = getattr(r, "status", None)
            ctype = (r.headers.get("content-type") if hasattr(r, "headers") else "") or ""
        rec = ch.publish(raw, url=API, status=status, content_type=ctype,
                         meta={"referer": REFERER})
    if rec and rec.get("body_form") not in ("json", "json_by_content_type"):
        # 与 design 一节同一原则：**不要静默降级**。
        # 上游可能用 HTTP 200 返回风控页/维护页；直接 json.loads 会抛一个
        # 与「网络问题」无法区分的 JSONDecodeError，而真正的原因是响应形态变了。
        raise RuntimeError(
            f"index_valuation 上游返回非 JSON（body_form={rec.get('body_form')}, "
            f"status={rec.get('http_status')}, {rec.get('payload_bytes')}B, "
            f"sha256={str(rec.get('sha256'))[:16]}…）→ 不解析，避免静默写入错误数据")
    js = json.loads(raw.decode("utf-8"))
    items = (js.get("data") or {}).get("items") or []
    rows = []
    for it in items:
        code = (it.get("index_code") or "").strip()
        if not code:
            continue
        rows.append({
            "index_code": code,
            "name": it.get("name"),
            "index_type": TYPE_MAP.get(it.get("ttype"), str(it.get("ttype") or "")),
            # pe/pb/roe：上游用 0 表示无数据 → 统一转 None，避免下游把 0 当真实估值
            "pe": _num(it.get("pe"), zero_null=True), "pb": _num(it.get("pb"), zero_null=True),
            "pe_percentile": _num(it.get("pe_percentile")), "pb_percentile": _num(it.get("pb_percentile")),
            "roe": _num(it.get("roe"), zero_null=True), "dividend_yield": _num(it.get("yeild")),
            "peg": _num(it.get("peg")),
            "valuation": EVA_MAP.get(str(it.get("eva_type") or ""), it.get("eva_type")),
            "source": SOURCE,
        })
    return rows


def fetch_snapshot(retries: int | None = None,
                   retry_base: float | None = None) -> list:
    """抓蛋卷当日快照，**带指数退避重试**（★2026-12-03）。

    参数（None = 用模块级 `_RETRY_CFG`，即 main 从 `--retries/--retry-base` 下发的值）：
      `retries`     总尝试次数（含首次；默认 4，`--retries` 可调，最小 1）。
      `retry_base`  退避基数秒（默认 2.0，`--retry-base` 可调）：第 2 次前 2s、第 3 次前 4s、
                    第 4 次前 8s，每次再叠 `0..min(1.0, delay*15%)` 的抖动（避免多个任务同一秒
                    一起撞上游；抖动上限 1s 是为了不让"重试总时长"不可预期）。
                    ★main 用**无参**调用（配置走 `_RETRY_CFG`），原因见该常量处注释（守卫兼容）。

    失败语义（**每一跳都打日志，不许静默重试**）：
      · 每次失败打印「第 i/N 次失败：异常类型+原因」；
      · 网络类异常（见 `_is_retryable`）→ 打印等待秒数后重试；
      · 非网络类（典型是上游返回非 JSON 的 `RuntimeError`）→ 打印「不重试」并**立刻抛出**；
      · 全部尝试失败 → 打印「已达最大尝试次数」后抛出**最后一次**异常（调用方决定降级/判失败）。

    ★重试次数是**总尝试次数**而不是"额外重试次数"：任务书要求"默认 4 次尝试"，写成 attempts 语义
      最不容易被误读成 4+1=5 次网络请求。
    """
    attempts = max(1, int(retries if retries is not None else _RETRY_CFG["retries"]))
    base = max(0.0, float(retry_base if retry_base is not None
                         else _RETRY_CFG["retry_base"]))
    _LAST_FETCH.update({"attempts": 0, "max_attempts": attempts,
                        "last_error": "", "kind": ""})
    print("[取数] 主源 %s（最多尝试 %d 次，退避 base=%.1fs）" % (API, attempts, base), flush=True)
    for i in range(1, attempts + 1):
        _LAST_FETCH["attempts"] = i
        try:
            return _fetch_snapshot_once()
        except Exception as e:                                              # noqa: BLE001
            retryable = _is_retryable(e)
            _LAST_FETCH["last_error"] = _describe_exc(e)
            _LAST_FETCH["kind"] = "network" if retryable else "non_network"
            print("[取数] 第 %d/%d 次失败：%s" % (i, attempts, _describe_exc(e)), flush=True)
            if not retryable:
                print("[取数] → 非网络类异常（%s），不重试：形态/逻辑问题重试无意义（%s）"
                      % (type(e).__name__, "上游返回非 JSON 等"), flush=True)
                raise
            if i >= attempts:
                print("[取数] → 已达最大尝试次数 %d，放弃主源（判定为网络拦截/不可达）" % attempts,
                      flush=True)
                raise
            delay = base * (2 ** (i - 1))
            jitter = random.uniform(0.0, min(1.0, delay * 0.15))
            wait = round(delay + jitter, 2)
            print("[取数] → 网络类异常，%.2fs 后重试（第 %d/%d 次已失败）"
                  % (wait, i, attempts), flush=True)
            time.sleep(wait)
    # 理论不可达（循环内要么 return、要么 raise）；保留兜底，避免静态检查认为可能返回 None。
    raise RuntimeError("fetch_snapshot 重试循环异常退出（不应发生）")


def ensure(con: sqlite3.Connection) -> None:
    # ★★2026-10-09 边界（勿改）：`index_code` **不是股票代码**，是上游 danjuan 的**多市场指数 id 空间**，
    #   实测 63 个 distinct 取值（2026-10-09）：`SH000300/SZ399001`（沪深指数）、`CSI930652`、
    #   `CSIH30094`、`HKHSI/HKHSCEI/HKHSCNE/HSTECH`（港股）、`NDX/SP500/GDAXI`（美股/德股）、
    #   `HSFML25/CSPSADRP/...`、以及裸 `935600` ⇒ **不可按个股后缀式归一**（`CSI*/HK*/NDX` 没有
    #   `.SH/.SZ` 形式）。用户报障修复（`data/code_norm.py`）**已明确排除本表**：被误归一即数据损坏。
    con.execute("""CREATE TABLE IF NOT EXISTS index_valuation_daily(
        date TEXT, index_code TEXT, name TEXT, index_type TEXT,
        pe REAL, pb REAL, pe_percentile REAL, pb_percentile REAL,
        roe REAL, dividend_yield REAL, peg REAL, valuation TEXT,
        source TEXT, updated_at TEXT, PRIMARY KEY(date, index_code))""")
    con.execute("CREATE INDEX IF NOT EXISTS idx_ivd_code ON index_valuation_daily(index_code, date)")
    # ★R704：**中证官方口径备用源**（第二口径，PE 两种股本口径 + 股息率；不含 PB）
    #   为什么单独一张表：口径与 danjuan（滚动 PE/PB + 分位）不同源不同定义，混进主表会污染；
    #   文件头 2026-10-02 起就承诺过这张表，但库里一直只有一张表（实测 `index_valuation.db` 只有
    #   `index_valuation_daily`）⇒ 本次补上。它解决两件事：① danjuan 挂掉时有官方口径兜底；
    #   ② 给主表的 PE 做跨源对拍（同一指数同一天，两源 PE 相对差应 < 几个百分点）。
    con.execute("""CREATE TABLE IF NOT EXISTS index_valuation_csi(
        date TEXT, index_code TEXT, name TEXT,
        pe_lyr REAL, pe_ttm REAL, dividend_yield_1 REAL, dividend_yield_2 REAL,
        source TEXT, updated_at TEXT, PRIMARY KEY(date, index_code))""")
    con.execute("CREATE INDEX IF NOT EXISTS idx_ivc_code ON index_valuation_csi(index_code, date)")


def insert(rows: list, day: str, source: str = SOURCE) -> int:
    DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(DB), timeout=180)
    con.execute("PRAGMA busy_timeout=180000")
    try:
        ensure(con)
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        payload = [(day, r["index_code"], r.get("name"), r.get("index_type"), r.get("pe"), r.get("pb"),
                    r.get("pe_percentile"), r.get("pb_percentile"), r.get("roe"),
                    r.get("dividend_yield"), r.get("peg"), r.get("valuation"), source, now) for r in rows]
        con.executemany("INSERT OR REPLACE INTO index_valuation_daily VALUES "
                        "(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", payload)
        con.commit()
        return len(payload)
    finally:
        con.close()


def status() -> None:
    if not DB.exists():
        print("[状态] 库尚不存在（首次运行后创建）")
        return
    con = sqlite3.connect("file:%s?mode=ro" % DB.as_posix(), uri=True, timeout=120)
    try:
        n, c, mn, mx = con.execute("SELECT COUNT(*), COUNT(DISTINCT index_code), MIN(date), MAX(date) "
                                   "FROM index_valuation_daily").fetchone()
        days = con.execute("SELECT COUNT(DISTINCT date) FROM index_valuation_daily").fetchone()[0]
        print("[状态] 指数估值 行=%d 指数=%d 快照日=%d  %s → %s" % (n, c, days, mn, mx))
        for r in con.execute("SELECT date, COUNT(*) FROM index_valuation_daily GROUP BY date ORDER BY date"):
            print("   %s: %d 个指数" % r)
        print("[来源] " + str(con.execute("SELECT source, COUNT(*) FROM index_valuation_daily "
                                          "GROUP BY source").fetchall()))
    finally:
        con.close()


def _assert_trading_day(day: str) -> bool:
    """`day`(YYYY-MM-DD) 是否**确实是**交易日 —— ★2026-10-04 E 组：判据改走
    `data/trade_calendar.py::is_trading_day`（离线 `sector.db::trading_calendar` →
    深交所**官方排定表** → `unknown`），不再只查离线日历。

    为什么必须升级（旧实现的实际后果）：旧口径「表内存在 且 is_trading_day=1，查不到即 False」
    对**离线日历覆盖之外**的日期只会得到"不是交易日"，而 2026-10-01/10-02 这种
    "日历里根本没有、但周内"的日子在**别处**（`monitor/hours.py` 旧 `weekday_fallback`）
    会被判成交易日 ⇒ 同一仓两套口径互相矛盾。现在全仓一个判据来源。
    ★`unknown`（离线日历无该日 + 官方排定表未覆盖/不可达）→ **返回 False（拒绝落库）**：
      证不出是交易日就不写（快照域 as_of/snap_date 写错 = 永久假数据，AGENTS 数据边界第 7 条）。
    """
    try:
        if str(BASE) not in sys.path:
            sys.path.insert(0, str(BASE))
        from data.trade_calendar import is_trading_day as _itd
    except Exception as e:                                                      # noqa: BLE001
        print("[失败] 交易日判定模块不可用（%s: %s）→ 无法证明 %s 是交易日，拒绝落库"
              % (type(e).__name__, str(e)[:80], day))
        return False
    try:
        td, basis = _itd(day)
    except Exception as e:                                                      # noqa: BLE001
        print("[失败] 交易日判定异常（%s: %s）→ 无法证明 %s 是交易日，拒绝落库"
              % (type(e).__name__, str(e)[:80], day))
        return False
    if td is None:
        print("[失败] %s 无法判定是否交易日（依据 %s：离线日历无该日 + 官方排定表未覆盖/不可达）"
              "→ 拒绝落库：证不出是交易日就不写（宁可不清也不写错）" % (day, basis))
        return False
    if not td:
        print("[失败] %s 不是交易日（依据 %s）→ 拒绝落库："
              "快照域 as_of 写错分区 = 永久假数据（AGENTS 数据边界第 7 条）"
              % (day, basis))
        return False
    return True


def _ro_count() -> int:
    """库内总行数（只读；库不存在返回 0）。仅用于机器可读标记 `[结果] rows=.. total=..`。"""
    if not DB.exists():
        return 0
    try:
        con = sqlite3.connect("file:%s?mode=ro" % DB.as_posix(), uri=True, timeout=30)
        try:
            return int(con.execute("SELECT COUNT(*) FROM index_valuation_daily").fetchone()[0])
        finally:
            con.close()
    except Exception:                                                             # noqa: BLE001
        return 0


# ───────────────────────── 中证官方口径（备用源 · 第二口径） ─────────────────────────
CSI_SOURCE = "csindex:index_value"


def csi_code_of(index_code: str) -> str | None:
    """主表 `index_code`（danjuan 多市场 id 空间）→ 中证官方 6 位代码；非中证系返回 None。

    ★为什么只认 `CSI*` / `SH*` / `SZ*` 三种前缀：主表 id 还含 `HKHSI/HSTECH/NDX/SP500/GDAXI`
      等港股美股（中证官网没有），以及裸 `935600`；乱猜只会把 404 当"没数据"。
    """
    s = str(index_code or "").strip().upper()
    for pre in ("CSI", "SH", "SZ"):
        if s.startswith(pre):
            s = s[len(pre):]
            break
    if len(s) == 6 and s.isdigit():
        return s
    if len(s) == 6 and s[0] == "H" and s[1:].isdigit():
        return s
    return None


CSI_INDICATOR_URL = ("https://oss-ch.csindex.com.cn/static/html/csindex/public/uploads/file/"
                     "autofile/indicator/%sindicator.xls")
# ★2026-11-29 R718：中证官网「没有这个指数」的**记忆**（code → 首次/最近确认日期）。
#   官网对不存在的代码返回 404 且永不变（935600 / 716567 实测），每轮都去问一遍纯属浪费；
#   30 天内不再重试（避免把接口周期性变化当成永久事实），超过即自动重试。
CSI_404_CACHE = BASE / "data" / "cache" / "index_valuation_csi_404.json"
CSI_404_RECHECK_DAYS = 30
# 默认预算：63 只 × 4 并发 × 每只 ≤12s，正常 20~40s 跑完；给 240s 兜底防"再来一次 28 分钟"。
CSI_DEFAULT_TIMEOUT = 12.0
CSI_DEFAULT_WORKERS = 4
CSI_DEFAULT_BUDGET = 240.0


class CSINotFound(Exception):
    """中证官网对该代码返回 404 —— 语义是「官网没有这个指数」，**不是"取数失败"**。

    ★为什么要单独一类：2026-11-29 的定时任务把 404 打成「[csi] CSI716567 失败：HTTPError 404」，
      控制台看起来像故障；而它其实是**静态事实**（该代码中证官网不发布估值文件）。
      修法：单独计数 not_found + 落 404 缓存（下次直接跳过）+ 文案改「跳过：官网无此指数」。
    """


def _csi_404_load() -> dict:
    """读 404 缓存 → {code: "YYYY-MM-DD"}；文件缺失/坏 JSON ⇒ {}（不阻塞取数）。"""
    try:
        d = json.loads(CSI_404_CACHE.read_text(encoding="utf-8"))
        codes = d.get("codes") if isinstance(d, dict) else None
        return {str(k): str(v) for k, v in (codes or {}).items()}
    except Exception:
        return {}


def _csi_404_save(codes: dict) -> None:
    """落 404 缓存（失败静默：缓存只是优化，不是数据）。"""
    try:
        CSI_404_CACHE.parent.mkdir(parents=True, exist_ok=True)
        CSI_404_CACHE.write_text(
            json.dumps({"updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "codes": codes}, ensure_ascii=False, indent=1),
            encoding="utf-8")
    except Exception:
        pass


def _csi_404_fresh(codes: dict, code: str, today) -> bool:
    """该代码是否在「30 天内已确认 404」的有效期内。"""
    v = codes.get(str(code))
    if not v:
        return False
    try:
        return (today - datetime.strptime(str(v)[:10], "%Y-%m-%d").date()).days < CSI_404_RECHECK_DAYS
    except Exception:
        return False


def _csi_fetch_bytes(code: str, timeout: float = CSI_DEFAULT_TIMEOUT) -> bytes:
    """取中证官方估值 xls 的字节（**带硬超时**）。

    ★2026-11-29 R718 修的是什么：原实现走 `ak.stock_zh_index_value_csindex()`，
      而它是 `pd.read_excel(url)` —— pandas 的 URL 读取**没有 timeout**。
      实测 2026-11-29 19:45 的定时任务在**第 3 只指数**上卡死 **28 分钟**（日志：两条 404 之后
      6 行输出不动、心跳重复 1,700 秒），任务永不结束、控制台永远停在
      「[csi] CSI716567 失败：HTTPError 404」。这里改为自己 urllib 取字节再解析：
      同一份文件、同一套 10 列 rename（akshare 也是按位置改名），**口径不变**，但超时可控。
    """
    req = urllib.request.Request(CSI_INDICATOR_URL % code, headers={
        "User-Agent": UA, "Referer": "https://www.csindex.com.cn/"})
    try:
        with urllib.request.urlopen(req, timeout=max(1.0, float(timeout))) as r:
            return r.read()
    except urllib.error.HTTPError as e:                    # noqa: PERF203
        if e.code == 404:
            raise CSINotFound(code) from None
        raise


def _norm_csi_date(v) -> str:
    """中证 xls 的「日期」单元格 → `YYYY-MM-DD`（统一口径；坏值返回 ""）。

    ★2026-11-29 R718 修（**数据格式回归**）：官方 xls 里这一列**有时是整数 `20261127`、
      有时被 pandas 读成 Timestamp**（同一批文件里两种都出现过）。原实现直接
      `str(r.get("日期"))[:10]` ⇒ 整数会落成 `20261127`（8 位、无横线），与既有
      `2026-11-27` 混在一张表里，`WHERE date=?` 直接查不到（实测本轮写进 760 行 8 位日期）。
      这里按"已经是 ISO / 是 8 位数字 / 是 Timestamp"三种形态显式归一。
    """
    s = str(v if v is not None else "").strip()
    if not s or s in ("nan", "NaT", "None"):
        return ""
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return s[:10]
    s = s.split(".")[0]                      # 20261127.0 → 20261127
    if len(s) == 8 and s.isdigit():
        return "%s-%s-%s" % (s[:4], s[4:6], s[6:8])
    return s[:10]


def fetch_csi_one(index_code: str, timeout: float = CSI_DEFAULT_TIMEOUT) -> list:
    """单指数：中证官方近端 ~20 个交易日的 PE/股息率（直连官方 xls，带超时）。

    返回 [{date,index_code,name,pe_lyr,pe_ttm,dividend_yield_1,dividend_yield_2}]。
    ★口径：`市盈率1` = 静态（LYR）、`市盈率2` = 滚动（TTM）；官方**不给 PB** ⇒ 不猜。
    ★异常：官网 404 → `CSINotFound`（调用方单独计数）；网络/解析错误照常抛出。
    """
    import io
    import pandas as pd
    code = csi_code_of(index_code)
    if not code:
        return []
    blob = _csi_fetch_bytes(code, timeout)
    if not blob:
        return []
    df = pd.read_excel(io.BytesIO(blob))
    if df is None or len(df) == 0:
        return []
    # ★列名**按位置**改（官方 xls 表头是中英双语 "日期Date" / "市盈率1(总股本)P/E1" 这种，
    #   按名匹配会随官方改文案而失效；akshare 同样是按位置改名的，这里保持一致口径）。
    if df.shape[1] >= 10:
        df = df.iloc[:, :10]
        df.columns = ["日期", "指数代码", "指数中文全称", "指数中文简称", "指数英文全称",
                      "指数英文简称", "市盈率1", "市盈率2", "股息率1", "股息率2"]
    out = []
    for _, r in df.iterrows():
        d = _norm_csi_date(r.get("日期"))
        if not d:
            continue
        out.append({
            "date": d, "index_code": str(index_code),
            "name": str(r.get("指数中文简称") or r.get("指数中文全称") or ""),
            "pe_lyr": _num(r.get("市盈率1"), zero_null=True),
            "pe_ttm": _num(r.get("市盈率2"), zero_null=True),
            "dividend_yield_1": _num(r.get("股息率1")),
            "dividend_yield_2": _num(r.get("股息率2")),
        })
    return out


def fetch_csi_all(limit: int = 0, progress: int = 10,
                  workers: int = CSI_DEFAULT_WORKERS, timeout: float = CSI_DEFAULT_TIMEOUT,
                  budget_s: float = CSI_DEFAULT_BUDGET, codes: list | None = None) -> tuple:
    """遍历主表出现过的指数 → 并发取中证官方口径。

    返回 (rows, stats)；`stats` 含 codes/ok/empty/not_found/fail/timeout/skipped_cached/
    budget_hit/elapsed_s —— **404 单独计 not_found（不算失败）**，并落 404 缓存。

    ★2026-11-29 R718 改造（业主「显示错误，请修复优化」）：
      ① 原实现**逐只串行**且 `fetch_csi_one` 无超时 ⇒ 一只卡住整条任务卡死（实测 28 分钟）；
         现在：`_csi_fetch_bytes` 硬超时（默认 12s）+ **4 路并发**（63 只约 20~40s）；
      ② 原实现把官网 404 打成「失败：HTTPError」，控制台像故障；现在单独计 `not_found`、
         文案改「跳过：官网无此指数」，并写进 30 天 404 缓存 ⇒ 下次直接跳过、不再刷屏；
      ③ 新增**总预算**（默认 240s）：用尽即停止提交、如实报 `budget_hit` 与剩余只数，
         绝不再出现"任务永不结束"。
    `codes` 参数仅用于守卫注入（None = 从库里读）。
    """
    import concurrent.futures as _cf
    import time as _t
    if codes is None:
        con = sqlite3.connect(DB)
        try:
            ensure(con)
            codes = [r[0] for r in con.execute(
                "SELECT DISTINCT index_code FROM index_valuation_daily ORDER BY index_code")]
        finally:
            con.close()
    codes = list(codes)
    if limit:
        codes = codes[:limit]
    _bad = _csi_404_load()
    _today = datetime.now().date()
    _cached = [c for c in codes if _csi_404_fresh(_bad, c, _today)]
    _rest = [c for c in codes if c not in set(_cached)]
    # ★2026-11-29 R718：先把「非中证系」（港股/美股/NDX/SP500/GDAXI 等）摘出去 ——
    #   它们的 `csi_code_of()` 返回 None（官网根本没有），原实现照样排进队列、白占一个并发槽、
    #   还被计进「空」，读数会让人以为"取回来是空的"。这里**静态分类**并如实计数。
    _non_csi = [c for c in _rest if csi_code_of(c) is None]
    todo = [c for c in _rest if csi_code_of(c) is not None]
    if _cached:
        print("   [csi] 跳过 %d 只：官网无此指数（%d 天内已确认 404，缓存 "
              "data/cache/index_valuation_csi_404.json）"
              % (len(_cached), CSI_404_RECHECK_DAYS))
    if _non_csi:
        print("   [csi] 跳过 %d 只：非中证系代码（港股/美股等，官网无估值文件）：%s"
              % (len(_non_csi), "、".join(_non_csi[:6]) + ("…" if len(_non_csi) > 6 else "")))
    stats = {"codes": len(codes), "ok": 0, "empty": 0, "not_found": 0,
             "fail": 0, "timeout": 0, "skipped_cached": len(_cached),
             "skipped_non_csi": len(_non_csi),
             "budget_hit": False, "elapsed_s": 0.0}
    rows, done = [], 0
    _retry: list = []
    t0 = _t.time()
    deadline = t0 + max(30.0, float(budget_s))
    _nw = max(1, min(8, int(workers or 1)))
    try:
        with _cf.ThreadPoolExecutor(max_workers=_nw) as ex:
            futs = {ex.submit(fetch_csi_one, c, timeout): c for c in todo}
            for fut in _cf.as_completed(futs):
                c = futs[fut]
                done += 1
                try:
                    got = fut.result()
                    if got:
                        rows.extend(got)
                        stats["ok"] += 1
                    else:
                        stats["empty"] += 1
                except CSINotFound:
                    stats["not_found"] += 1
                    _bad[str(c)] = _today.isoformat()
                    print("   [csi] 跳过 %s：官网无此指数（HTTP 404，下次不再请求）" % c)
                except _cf.TimeoutError:
                    stats["timeout"] += 1
                    _retry.append(c)
                    if stats["timeout"] <= 5:
                        print("   [csi] %s 超时 %ss（本轮末尾重试一次）" % (c, timeout))
                except Exception as e:                        # noqa: BLE001
                    stats["fail"] += 1
                    if stats["fail"] <= 5:
                        print("   [csi] %s 取数失败：%s %s" % (c, type(e).__name__, str(e)[:60]))
                if progress and (done % progress == 0):
                    print("   [csi] %d/%d（有数据 %d / 空 %d / 404 %d / 失败 %d / 超时 %d）%.0fs"
                          % (done, len(todo), stats["ok"], stats["empty"],
                             stats["not_found"], stats["fail"], stats["timeout"],
                             _t.time() - t0), flush=True)
                if _t.time() > deadline:
                    stats["budget_hit"] = True
                    for _f in futs:
                        _f.cancel()
                    print("   [csi] 预算 %.0fs 用尽：本轮只完成 %d/%d，其余下次再抓"
                          % (budget_s, done, len(todo)), flush=True)
                    break
    finally:
        _csi_404_save(_bad)
    # ★2026-11-29 R718：超时/网络抖动**在末尾重试一次**（504/慢响应实测会偶发：
    #   SH000991 首次 10.4s、重试 0.7s）——只重试超时类，404 不重试（那是静态事实），
    #   且仍受总预算约束；重试成功则把该只从"超时"改记"有数据"。
    if _retry and not stats["budget_hit"]:
        _left = [c for c in _retry if _t.time() < deadline]
        if _left:
            print("   [csi] 末尾重试 %d 只（超时/网络抖动）：%s"
                  % (len(_left), "、".join(_left[:6]) + ("…" if len(_left) > 6 else "")), flush=True)
        for c in _left:
            if _t.time() > deadline:
                stats["budget_hit"] = True
                break
            try:
                got = fetch_csi_one(c, timeout)
                if got:
                    rows.extend(got)
                    stats["ok"] += 1
                    stats["timeout"] = max(0, stats["timeout"] - 1)
            except CSINotFound:
                stats["not_found"] += 1
                stats["timeout"] = max(0, stats["timeout"] - 1)
                _bad[str(c)] = _today.isoformat()
            except Exception:                                 # noqa: BLE001
                pass                                          # 仍失败：保留原计数
    stats["elapsed_s"] = round(_t.time() - t0, 1)
    return rows, stats


def _csi_stats_text(st: dict) -> str:
    """统计摘要（人话一行；给控制台/日志看，机器可读口径仍是末行 `[结果] rows=…`）。"""
    try:
        txt = ("%d 只（有数据 %d / 空 %d / 404 %d / 失败 %d / 超时 %d / 缓存跳过 %d / 非中证系 %d）%ss"
               % (st.get("codes", 0), st.get("ok", 0), st.get("empty", 0),
                  st.get("not_found", 0), st.get("fail", 0), st.get("timeout", 0),
                  st.get("skipped_cached", 0), st.get("skipped_non_csi", 0),
                  st.get("elapsed_s", 0)))
        if st.get("budget_hit"):
            txt += " · 预算用尽（未抓全）"
        return txt
    except Exception:
        return str(st)


def backfill_daily_from_csi() -> dict:
    """把「中证官方口径表里有、主表整日没有」的日期补进主表（只补**整日缺失**的日，不碰 danjuan 日）。

    ★口径（必须如实）：官方表只有 PE（LYR/TTM）与股息率，**没有 PB / 分位 / ROE / PEG**
      ⇒ 回填行 `pe` 取 **市盈率2（TTM，最接近 danjuan 的滚动 PE）**、`dividend_yield` 取 **股息率1**，
        其余字段一律 NULL（不猜、不拿 0 冒充）；`source='csindex:index_value'` 让下游一眼可辨。
    ★为什么只补整日缺失：danjuan 日的 pe/pb/分位是**同源一致**的一套值，混入官方口径会造出口径断层；
      而整日缺失的日子本来一行都没有，补 PE 是净增益（跨源 PE 相对差此前已可对拍）。
    """
    con = sqlite3.connect(DB)
    try:
        ensure(con)
        csi_days = [r[0] for r in con.execute(
            "SELECT DISTINCT date FROM index_valuation_csi ORDER BY date")]
        have = {r[0] for r in con.execute(
            "SELECT DISTINCT date FROM index_valuation_daily")}
        todo = [d for d in csi_days if d not in have]
        if not todo:
            return {"days": 0, "rows": 0, "detail": []}
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        rows, detail = [], []
        for d in todo:
            got = con.execute(
                "SELECT index_code, name, pe_ttm, pe_lyr, dividend_yield_1 FROM index_valuation_csi "
                "WHERE date=? AND (pe_ttm IS NOT NULL OR pe_lyr IS NOT NULL)", (d,)).fetchall()
            for code, name, pe_ttm, pe_lyr, dy in got:
                rows.append((d, code, name, None, (pe_ttm if pe_ttm is not None else pe_lyr),
                             None, None, None, None, dy, None, None, CSI_SOURCE, now))
            detail.append(f"{d}({len(got)})")
        if rows:
            con.executemany(
                "INSERT OR IGNORE INTO index_valuation_daily"
                "(date,index_code,name,index_type,pe,pb,pe_percentile,pb_percentile,roe,"
                "dividend_yield,peg,valuation,source,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                rows)
            con.commit()
        return {"days": len(todo), "rows": len(rows), "detail": detail}
    finally:
        con.close()


def insert_csi(rows: list) -> int:
    """写入 index_valuation_csi（PK(date,index_code) 幂等 upsert）"""
    if not rows:
        return 0
    con = sqlite3.connect(DB)
    try:
        ensure(con)
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        con.executemany(
            "INSERT OR REPLACE INTO index_valuation_csi"
            "(date,index_code,name,pe_lyr,pe_ttm,dividend_yield_1,dividend_yield_2,source,updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            [(r["date"], r["index_code"], r.get("name"), r.get("pe_lyr"), r.get("pe_ttm"),
              r.get("dividend_yield_1"), r.get("dividend_yield_2"), CSI_SOURCE, now) for r in rows])
        con.commit()
        return len(rows)
    finally:
        con.close()


def seed_csv(path: Path) -> int:
    """导入第三方攒的 CSV（同源 API 的日快照）作为历史种子；来源单独标记，便于区分。"""
    if not path.exists():
        print("[种子] 文件不存在:", path)
        return 0
    rows = []
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        for rec in csv.DictReader(f):
            d = (rec.get("date") or "").strip()
            code = (rec.get("index_code") or "").strip()
            if not d or not code:
                continue
            rows.append((d, {"index_code": code, "name": rec.get("index_name"),
                             "index_type": TYPE_MAP.get((rec.get("index_type") or "").strip(),
                                                        rec.get("index_type")),
                             "pe": _num(rec.get("pe")), "pb": _num(rec.get("pb")),
                             "pe_percentile": _num(rec.get("pe_percentile")),
                             "pb_percentile": _num(rec.get("pb_percentile")),
                             "roe": _num(rec.get("roe")),
                             "dividend_yield": _num(rec.get("dividend_yield")),
                             "peg": _num(rec.get("peg")), "valuation": rec.get("valuation")}))
    n = 0
    by_day: dict = {}
    for d, r in rows:
        by_day.setdefault(d, []).append(r)
    for d, rs in by_day.items():
        n += insert(rs, d, source="danjuan_csv_seed:index_valuation_repo")
    print("[种子] 导入 %d 天 / %d 行" % (len(by_day), n))
    return n


def _csi_round(args, csi_kw: dict, write: bool) -> tuple:
    """跑一轮中证官方口径。返回 (rows, stats, inserted)。

    `write=False`（dry-run）时**只抓不写**：dry-run 的既有语义就是"不落库"，
      本函数只负责把"抓到了多少"如实打印出来，绝不因为"验证兜底"就偷偷写生产库。
    """
    rows, st = fetch_csi_all(**csi_kw)
    print("[csi] 备用源（中证官方）：%d 行 · %s"
          % (len(rows), _csi_stats_text(st)), flush=True)
    inserted = 0
    if rows and write:
        inserted = insert_csi(rows)
        print("[csi] 写入 %d 行（source=%s，独立表 index_valuation_csi）"
              % (inserted, CSI_SOURCE))
    elif rows:
        print("[csi] dry-run：已取到 %d 行，但**不落库**（dry-run 语义：不写库）" % len(rows))
    if st.get("budget_hit"):
        print("[csi] 警告：本轮预算用尽，备用源未抓全（下次运行自动续；主表不受影响）")
    return rows, st, inserted


def _degrade_to_csi(args, csi_kw: dict, err: BaseException) -> int:
    """主源最终失败后的**降级路径**（★2026-12-03 新增）：中证官方口径兜底 + 整日回填。

    为什么要有这条路径（病史）：`fetch_snapshot()` 原来"一次 urlopen 失败即 return 1"，
      而 `--with-csi` 的官方兜底写在它**之后** ⇒ 主源被网络拦截时，官方源根本没机会执行，
      整轮白跑、当天快照永久缺口（蛋卷只给当日快照、不可回补）。
      改为：主源最终失败 → 不立刻判死 → 抓官方口径写独立表 → `backfill_daily_from_csi()`
      把「主表整日缺失」的日期补上（该函数只补整日缺失，不碰已有 danjuan 日）。
      各口径互不覆盖：主表 danjuan 行不动，回填行 source='csindex:index_value' 可辨。

    退出码（全仓约定，不是本脚本自创）：
      · **6 = 部分完成、下轮继续**（`data/task_verdict.py` / `deck/live_api.py` 都按 partial 记，
        不是失败）；本路径下"官方口径写进去了任意数据"即 6；
      · **1 = 真失败**：主源 + 官方口径**一行都没拿到**（或没带 `--with-csi`）；
      · dry-run 不落库，只验证兜底链路是否可用：抓到官方数据 → 0，否则 → 1（如实失败）。
    """
    lf = _LAST_FETCH
    print("=" * 78)
    print("[降级] 主源最终失败：%s" % _describe_exc(err))
    if not args.with_csi:
        # 任务书要求：没有 --with-csi 时保持 rc=1，不做任何"静默兜底"。
        print("[降级] 未带 --with-csi → 无官方口径可兜底，保持 rc=1（真失败）")
        return 1
    print("[降级] 已带 --with-csi → 不立即判死：改抓中证官方口径（fetch_csi_all + insert_csi），"
          "并回填主表整日缺失的日期（backfill_daily_from_csi，只补 PE/股息率）")

    rows, st, inserted = _csi_round(args, csi_kw, write=not args.dry_run)
    bf = {"days": 0, "rows": 0, "detail": []}
    if args.dry_run:
        # ★dry-run 绝不写生产库：跳过 insert_csi 与 backfill（前者上面已按 write=False 跳过）。
        print("[降级] dry-run：跳过 backfill_daily_from_csi（不写生产库 index_valuation.db；"
              "如需真正回填请非 dry-run 运行或单独 `--backfill-from-csi`）")
    elif rows:
        bf = backfill_daily_from_csi()
        _detail = "、".join(bf.get("detail") or [])
        if len(_detail) > 120:
            _detail = _detail[:120] + "…"
        print("[降级] 官方口径 → 主表回填：%d 天 / %d 行 %s"
              % (bf.get("days", 0), bf.get("rows", 0), _detail))
    else:
        print("[降级] 官方口径本轮 0 行 → 无可写、无可回填")

    # ★任务书要求的"说清楚"摘要：主源性质/尝试次数 + 官方口径实际写入量。绝不允许静默降级。
    if lf.get("kind") == "network":
        _main_txt = "主源被网络拦截，重试 %d 次失败" % lf.get("attempts", 0)
    else:
        _main_txt = ("主源非网络类失败（形态/逻辑，未重试；尝试 %d 次）"
                     % lf.get("attempts", 0))
    if args.dry_run:
        print("[降级] 摘要：%s；官方口径**抓到** %d 行（dry-run 不落库）/ 回填未执行"
              % (_main_txt, len(rows)))
    else:
        print("[降级] 摘要：%s；官方口径已写 %d 行 / 回填 %d 天 %d 行"
              % (_main_txt, inserted, bf.get("days", 0), bf.get("rows", 0)))

    if args.dry_run:
        if rows:
            print("[降级] dry-run 验证通过：主源挂掉时官方口径可兜底（**未写库**）→ rc=0")
            return 0
        print("[降级] dry-run 失败：主源与官方口径均未取到数据 → rc=1")
        return 1

    if inserted or bf.get("rows"):
        print("[降级] rc=6 = 部分完成（中证口径已入库、主源本轮缺失；下一轮重跑会继续补）")
        status()
        return 6
    print("[降级] rc=1（主源与官方口径均未取到任何数据，本轮真失败）")
    return 1


def main() -> int:
    ap = argparse.ArgumentParser(description="指数估值（蛋卷/雪球）落地与按日累积")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--status", action="store_true")
    # ★2026-12-03：主源（蛋卷）在本机被 TLS 重置，脚本内指数退避重试（见 fetch_snapshot()）。
    #   默认 4 次尝试 / 基数 2s；间隔 2s/4s/8s（+≤15% 抖动）。只对网络类异常重试。
    ap.add_argument("--retries", type=int, default=RETRY_DEFAULT,
                    help="主源总尝试次数（含首次；默认 %d，最小 1）" % RETRY_DEFAULT)
    ap.add_argument("--retry-base", type=float, default=RETRY_BASE_DEFAULT,
                    help="主源退避基数秒（默认 %(default).1fs：2s/4s/8s 指数增长 + ≤15%% 抖动）")
    ap.add_argument("--seed-csv", default="", help="导入第三方已攒的 CSV 作为历史种子（来源单独标记）")
    # ★2026-10-04 B1 修复：`--date` 说明改为「默认最近已收盘交易日」。
    #   原文案「默认今天」本身就是缺陷的说明书（系统日期当 as_of），见下方 as_of 推导处。
    ap.add_argument("--backfill-from-csi", action="store_true",
                    help="把中证官方表里「主表整日缺失」的日期回填进主表（只补 PE/股息率）")
    ap.add_argument("--csi", action="store_true",
                    help="只抓中证官方口径（备用源，~20 交易日 PE/股息率）")
    ap.add_argument("--csi-limit", type=int, default=0, help="最多抓多少只指数（0=全部）")
    # ★2026-11-29 R718：并发/超时/预算可调（默认 4 路 / 12s / 240s）——
    #   原实现逐只串行且无超时，一只卡住整条任务卡死（实测 28 分钟）。
    ap.add_argument("--csi-workers", type=int, default=CSI_DEFAULT_WORKERS,
                    help="中证并发数（默认 %d；上限 8）" % CSI_DEFAULT_WORKERS)
    ap.add_argument("--csi-timeout", type=float, default=CSI_DEFAULT_TIMEOUT,
                    help="单只 HTTP 超时秒数（默认 %.0fs）" % CSI_DEFAULT_TIMEOUT)
    ap.add_argument("--csi-budget", type=float, default=CSI_DEFAULT_BUDGET,
                    help="本轮总预算秒数（默认 %.0fs；用尽即停并如实报剩余）" % CSI_DEFAULT_BUDGET)
    ap.add_argument("--csi-recheck-404", action="store_true",
                    help="忽略 404 缓存，重新探测全部指数（官网新增指数时用）")
    ap.add_argument("--with-csi", action="store_true",
                    help="抓完 danjuan 主源后，再补一次中证官方口径（双写，互不覆盖）；"
                         "★主源最终失败时作为降级兜底（写 CSI 独立表 + 回填主表整日缺失，返回 rc=6）")
    ap.add_argument("--date", default="", help="覆盖快照日期 YYYY-MM-DD（★必须自证是交易日；"
                                               "默认取 sector.db::trading_calendar 的最近已收盘交易日）")
    args = ap.parse_args()

    # ★2026-11-29 R718：中证口径的并发/超时/预算一次性组装（两个入口 `--csi` / `--with-csi` 共用，
    #   防止两处各写一套参数导致口径漂移）。
    _csi_kw = {"limit": args.csi_limit, "workers": args.csi_workers,
               "timeout": args.csi_timeout, "budget_s": args.csi_budget}
    if args.csi_recheck_404:
        _csi_404_save({})
        print("[csi] --csi-recheck-404：已清空 404 缓存，本轮重新探测全部指数")

    if args.status:
        status()
        return 0

    if args.backfill_from_csi:
        rep = backfill_daily_from_csi()
        print("[回填] 中证官方 → 主表：%d 天 / %d 行 %s"
              % (rep["days"], rep["rows"], "、".join(rep["detail"])))
        status()
        return 0

    if args.csi:
        rows, st = fetch_csi_all(**_csi_kw)
        print("[csi] 中证官方口径：%d 行 · %s" % (len(rows), _csi_stats_text(st)))
        if not args.dry_run and rows:
            print("[csi] 写入 %d 行（source=%s）" % (insert_csi(rows), CSI_SOURCE))
        return 0 if rows or args.dry_run else 1

    if args.seed_csv:
        seed_csv(Path(args.seed_csv))

    fetch_err = None
    # ★2026-12-03：重试在 fetch_snapshot() 内部（指数退避，只对网络类异常；失败每跳打日志）。
    #   CLI 旋钮先写进模块级 `_RETRY_CFG`，再**无参**调用 —— 保持"main 只调 fetch_snapshot()"，
    #   既有的无参 monkeypatch 守卫（validation/test_downloader_fixes_B.py::B1）才不会破。
    _RETRY_CFG.update({"retries": args.retries, "retry_base": args.retry_base})
    try:
        rows = fetch_snapshot()
    except Exception as e:                                            # noqa: BLE001
        fetch_err = e
        print("[失败] 取数异常 %s: %s" % (type(e).__name__, str(e)[:160]))

    if fetch_err is not None:
        # ★2026-12-03：主源最终失败**不再立刻 return 1** —— 带 --with-csi 时降级到中证官方口径
        #   （写独立表 + 回填主表整日缺失，rc=6 部分完成）；没带 --with-csi 仍保持 rc=1。
        return _degrade_to_csi(args, _csi_kw, fetch_err)

    print("[取数] 蛋卷指数估值快照：%d 个指数" % len(rows))
    if rows:
        r0 = rows[0]
        print("   字段样例: %s pe=%s pe_pct=%s pb=%s roe=%s 股息=%s 估值=%s"
              % (r0["index_code"], r0["pe"], r0["pe_percentile"], r0["pb"], r0["roe"],
                 r0["dividend_yield"], r0["valuation"]))
    if not rows:
        # 保持既有语义：主源 HTTP 200 但 0 行 ⇒ "取到了但为空"，rc=0 且不落库。
        # dry-run 下若带 --with-csi，仍顺带验证官方口径链路是否可用（只抓不写）。
        if args.dry_run and args.with_csi:
            _csi_round(args, _csi_kw, write=False)
        return 0
    if args.dry_run:
        # ★既有语义：dry-run 不落库。带 --with-csi 时**仍抓一轮官方口径**（2026-12-03 起，
        #   否则"主源挂掉时官方兜底是否可用"无法在 dry-run 下验证），但只打印、绝不写库。
        if args.with_csi:
            _csi_round(args, _csi_kw, write=False)
        return 0
    # ★★2026-10-04 B1 修复（HIGH·数据边界 7：快照式域 as_of 必须由交易日历派生，不用系统日期）★
    #   原文（旧 :237）：`day = args.date or datetime.now().strftime("%Y-%m-%d")`
    #     —— 蛋卷/雪球接口**只返回"最新一份"快照、响应体里没有日期字段**（见 fetch_snapshot() `:104-115`
    #        只取 pe/pb/…），日期完全由客户端指定 ⇒ 用系统日期就会把同一份上游快照写进"当天"分区。
    #   实测后果（Lead 复核 findings_lead2.md V1 / dshquant_downloaders.md §1.3）：
    #     index_valuation_daily 里已有 **5 个非交易日分区 / 315 行**：
    #       2026-01-17/18（周末）、2026-10-02/03、2026-10-04（国庆 + 周日，10-04 即审计当天）。
    #     因为这些行的 PK 落在非交易日：① 按交易日 join 的回测看不到它们；② 同一天里真正该
    #     落库的那次快照被这些假日期"顶掉"（快照域漏一天即永久缺口，AGENTS 数据边界第 7 条）。
    #   正确范式：同仓 `data/fetch_hot_rank.py:219-229`（显式 --as-of 打警告，否则走交易日历，
    #     交易日历取不到时**拒绝用系统日期兜底并 return 1**），本处照抄。
    #   为什么复用 `cnequity_source.latest_closed_trade_date()` 而不是自己再写一份：
    #     它是同仓**已有的**"最近已收盘交易日"单一实现（读 sector.db::trading_calendar，
    #     读不到返回 None 而不是猜），`fetch_block_trade.py:244`、`fetch_hithink_pools.py` 已在用；
    #     再抄第三份就是新造一套日历口径（任务书明确禁止）。
    try:
        from data import cnequity_source as _CS
    except Exception as _e:                                                     # noqa: BLE001
        print("[失败] 交易日历入口 cnequity_source 不可用（%s: %s）→ 拒绝用系统日期兜底"
              % (type(_e).__name__, str(_e)[:80]))
        return 1
    if args.date:
        day = str(args.date)[:10]
        print("[警告] --date 显式覆盖 = %s（非从交易日历推导；按同仓 fetch_hot_rank 口径自证）" % day)
        if not _assert_trading_day(day):
            _REJECTED_NONTRADING["flag"] = True
            return 0
    else:
        day = _CS.latest_closed_trade_date()
        if not day:
            print("[失败] 交易日历取不到（sector.db::trading_calendar）→ 拒绝用系统日期兜底；"
                  "如需强写请显式 --date YYYY-MM-DD（快照域写错日 = 永久假数据）")
            return 1
        print("[as_of] 最近已收盘交易日 = %s（★不用系统日期 %s：休市日/节假日会写错分区）"
              % (day, datetime.now().strftime("%Y-%m-%d")))
    n = insert(rows, day)
    print("[入库] %s → %d 行（PK(date,index_code) 幂等）" % (day, n))
    if args.with_csi:
        # ★R704：备用源双写（中证官方口径，独立表；主表口径不受影响）。
        # ★R718：并发/超时/预算与 `--csi` 同源（见 main 顶部的 _csi_kw）。
        # ★2026-12-03：抽成 _csi_round(write=True)，与降级路径同一实现，避免两处口径漂移。
        _csi_round(args, _csi_kw, write=True)
    status()
    # ★机器可读的行数标记（2026-10-03）：供「数据源软件」runner 的 _ROW_COUNT 精确取数。
    #   为什么不直接让它解析上面那行：`[入库] 2026-10-03 → 63 行` 里的日期会被当成年份
    #   （实测被解析成 2026），且 status() 的 `[来源]` 统计行才是 stdout 末行 —— 两个坑叠加
    #   会让状态里 rows 记错。这一行同时给了「本次写入」与「库内总量」两个口径。
    total = _ro_count()
    print("[结果] rows=%d total=%d date=%s" % (n, total, day))
    return 0


if __name__ == "__main__":
    # ★2026-10-04 B1：拒绝非交易日时用退出码 2（区别于 1=取数失败），runner 才能看见失败。
    _rc = main()
    sys.exit(2 if _REJECTED_NONTRADING["flag"] else _rc)
