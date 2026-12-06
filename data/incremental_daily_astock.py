# -*- coding: utf-8 -*-
"""data/incremental_daily_astock.py — 全市场日线增量（a-stock-data 3.8.0 · 腾讯批量通道）

为什么需要它
  · Tushare 通道需要 token（本工作区未配置）→ incremental_daily_tushare.py 无法出数；
  · baostock 通道口径可用，但 2026-09-12 曾触发风控（10001011）拉黑账号 → 不应作为每日主源；
  · a-stock-data skill 的腾讯行情通道（qt.gtimg.cn）支持 **一次请求数百只**，
    实测 600 只/0.30s，全市场约 10 个请求即可补齐一个交易日。

口径与安全
  · 写 qfq（与 bars.db 现有 source='akshare'（新浪）同口径）。前复权锚定最新日，
    故最近一个交易日的 open/high/low/close = 原始价，腾讯与新诖数值一致：
    实测 40 只样本 close/volume/amount/turn **零偏差**（见 --verify）。
  · ★2026-09-29 起**同时再写一份 adjust='none'（不复权）**：腾讯行情是当日实时快照，
    快照价本身就是原始价，而 qfq 在取数当日也等于原始价 ⇒ 同值写两份是精确的、不是近似。
    此前 `none` 只有一次性批量导入（source='quant_data'，止于 2026-09-08）且本模块不写它，
    导致「平均股价（本地流通市值加权口径）」每天都缺当日原始价、只能算到 09-08。
    `--no-raw` 可关掉这份副本。
  · 腾讯字段：3=现价 4=昨收 5=今开 6=成交量(手) 30=时间戳 32=涨跌% 33=最高 34=最低
    37=成交额(万元) 38=换手率%。本模块换算为 bars.db 统一单位（volume=股、amount=元）。
  · 停牌/退市/未成交（时间戳非目标日 或 成交量=0）一律跳过，不臆造当日 bar。
  · 并发：--workers 默认 **2**（严守"避免连接触发风控"），每个在途请求最多 chunk 只。
  · ⚠ 本通道是**当日快照**式：漏跑的交易日不会被后续运行补回。
    补历史缺口的工具是 `data/backfill_none_bars.py`（见该文件说明）。

写库
  DailyCache.put_daily_batch(df, adjust='qfq' / 'none', source='tencent') → 主库/增量库自动路由；
  随后维护 bar_meta（end_date / rows），避免 covers()/续传判定把它们当旧数据。

★落库闸（2026-10-04 A2 修复 · 审计 §2 BLOCKER-2）
  腾讯行情是**当日实时快照**（本文件开头已载明），盘中字段 3/6/33/34 = 当前价与当日累计量，
  因此"未收盘就当收盘 bar 写库"会留下**永久错误**（tushare 侧幂等闸只看 MAX(date)、不回看该日）。
  现在落库前先过 `write_guard()`：
    ① 目标日**不是交易日** → 跳过（不取数、不落库）；★判不了（`unknown`）→ **拒绝落库**（见下）；
    ② 目标日==今天(Asia/Shanghai) 且**当前 < 15:05**（收盘 + 5 分钟缓冲）→ **拒绝写**；
    ③ 确需在盘中强写当日 → 必须显式 `--force-intraday`（逃生舱，日志会标 [强制]）。
  ★判据用「< 15:05」而不是 `monitor.hours.in_session`：后者把 11:36-12:54 判为午休（未开市），
    而午休时腾讯快照照样是当日盘中读数 → 用 in_session 会在午休放行，正是要堵的洞。
  ★2026-10-04 E 组（判据升级）：①的"是不是交易日"改由 `data/trade_calendar.py` 回答
    （离线日历 → 深交所官方排定表 → `unknown`），删掉旧的 `weekday_fallback` 周内启发式
    （它把 2026-10-01/10-02 判成交易日）；`unknown` 走 **refuse（退出码 2）**：
    跳过是"已确认休市"的合法 no-op，而"证不出是交易日"不能写库（宁可不清也不写错）。

★退出码（2026-10-04 A3 修复 · 审计 §2 BLOCKER-3）
  0 = 成功 / 合法 no-op（非交易日、上游当日收盘数据未出、全部停牌）
  1 = 失败（取数分片**全部**失败、股票池取不到、目标日未入库）
  2 = 拒绝落库（当日未收盘，见 ②；不是故障，是安全闸）
  3 = 部分成功（有分片取数失败 → 当日截面不完整，必须让上层看到红灯）
  ★旧实现对"三次重试全失败"只记 warn 并返回 {}，全市场取数全挂时 0 行 → 落进
    "非交易日/停牌"分支 `return 0`（**静默成功**）；现在把"上游没有数据"与"我们没取到数据"分开。

用法
  python data/incremental_daily_astock.py                       # 今天（须已收盘，否则拒绝）
  python data/incremental_daily_astock.py --date 2026-09-14
  python data/incremental_daily_astock.py --date 2026-09-14 --verify 50
  python data/incremental_daily_astock.py --date 2026-09-14 --dry-run --limit 200

★备用源（2026-12-01 接 TdxQuant · 通达信官方量化接口）
  · 位置：腾讯取数之后，对「股票池里腾讯没覆盖到的代码」调用 `data/tdxquant_source.py`
    （本机通达信客户端，免 token、不走公网）补当日 bar，写入时 **source='tdxquant'**（不冒充腾讯）。
  · 触发面：① 个别分片失败/漏票；② 腾讯整体全挂（不再直接 exit 1，先由 TQ 兜底）。
  · 口径：TQ 的 volume 已是**股**、amount **万元→元**由适配层换算；实测与库内同值（40 只跨沪深/科创/北交所
    零偏差，见 docs/tdxquant接入_20261201.md）。`turn` 留 NULL（TQ K 线不带换手，不拿 0 冒充零换手）；
    `preclose` 取库内前一交易日收盘、`pct_chg` 由两者算。
  · 开关：`--no-tq-fallback` 回到 2026-12-01 之前的纯腾讯行为；客户端没开/目录不对时自动降级（不阻塞）。
  · 退出码变化（务必知悉）：**只有「有分片失败且备用源后仍缺」才 EXIT_PARTIAL**；
    只失败、被 TQ 补齐 → EXIT_OK（日志留一行提示）。停牌/退市票两源都没有 bar 属正常，不计缺口。
"""
from __future__ import annotations

# ★★R51 修复：**仓根必须在任何 from data.… import 之前挂上 sys.path**。
#   原顺序是 :61 先 from data.ro_connect import …、:71 才 sys.path.insert —— 以**脚本方式**运行时
#   （计划任务与 daily_pipeline 就是这么调的）sys.path[0] 是 data/，import data 失败 ⇒
#   实测 ModuleNotFoundError: No module named 'data' ⇒ **「日线增量（a-stock-data 腾讯批量）」步骤每次都失败**
#   ⇒ LWQuant-DailyPipeline 每晚以 exit 1 收场（而此前**没有运行记录**，查不出原因 → 见 R51-01）。
import sys as _sys
from pathlib import Path as _Path
BASE = _Path(__file__).resolve().parent.parent
if str(BASE) not in _sys.path:
    _sys.path.insert(0, str(BASE))

import argparse
from data.ro_connect import connect_ro as _connect_ro   # noqa: E402  ★R24：只读连接统一入口（WAL 安全）
import os
import sqlite3
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

# ★R51：BASE / sys.path 引导已上移到文件头（必须在 from data.… import 之前）
for _k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(_k, None)

from data.cache import DailyCache  # noqa: E402
from data.import_contract import Result, compare_frame  # noqa: E402
# ★2026-10-04 A2：交易日/交易时段判定**复用本仓唯一实现** `monitor/hours.py`
#   （它读 sector.db::trading_calendar 并显式用 CST=UTC+8，见 monitor/hours.py:27-28、:53-78；
#    任务书要求"不要新造一套"——本文件不再自己拼日历查询）。该模块只依赖 datetime/pathlib，
#   不会把 pandas/sqlite 等重依赖拉进本脚本的 import 路径。
from monitor import hours as _hours  # noqa: E402

SOURCE = "tencent"                 # a-stock-data 腾讯行情通道
TQ_SOURCE = "tdxquant"             # ★2026-12-01 备用源：通达信官方量化接口（本机客户端）
GM_SOURCE = "gm"                   # ★2026-12-01 备用源：东财掘金终端（本地数据服务）
EM_SOURCE = "eastmoney"            # ★2026-12-01 第二备用源：东方财富 push2his
TX_URL = "https://qt.gtimg.cn/q="
DEFAULT_CHUNK = 200
DEFAULT_WORKERS = 2                # ★ 严守 2 并发
UA = "Mozilla/5.0"

# 退出码（上方 docstring「退出码」一节是契约，勿改语义）
EXIT_OK = 0
EXIT_FAIL = 1
EXIT_REFUSED = 2
EXIT_PARTIAL = 3

# 落库闸判定结果
GUARD_WRITE = "write"
GUARD_SKIP = "skip"
GUARD_REFUSE = "refuse"

#: 收盘阈值 HHMM = 15:05（收盘 15:00 + 5 分钟缓冲）—— 直接取 monitor/hours.py:32 的 SEG_PM 上界，
#: 与 deck/live_api.py 的时段口径同源，避免在这里再写一个"15:05"魔数。
_CLOSE_HHMM = _hours.SEG_PM[1]


class FetchAllFailed(RuntimeError):
    """所有取数分片都失败（网络/风控/DNS）—— 必须与"上游确实没有数据"区分开。"""


def log(msg: str) -> None:
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


def _f(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _tx_prefix(ts_code: str) -> str:
    """项目 ts_code(600519.SH) → 腾讯前缀号(sh600519)。

    ★2026-10-09 用户报障修复：原回退判据 `("5","6","9") → "sh"` 会把北交所 `920xxx`
    判成沪市（`sh920061`，实测腾讯无返回）。改走单一事实来源（92xxxx 号段优先）。
    """
    try:
        from data.code_norm import to_tencent as _to_tencent
        sym = _to_tencent(ts_code)
        if sym:
            return sym
    except Exception:
        pass
    code, _, mkt = ts_code.partition(".")
    mkt = mkt.upper()
    p = {"SH": "sh", "SZ": "sz", "BJ": "bj"}.get(mkt)
    if not p:
        p = "bj" if code.startswith(("92", "4", "8")) else ("sh" if code[:1] in ("5", "6", "9") else "sz")
    return p + code


def _universe(cache: DailyCache) -> list:
    """股票池：stock_basic 全量 ＋ bars.db 最近交易日出现过的代码（防新股/清单滞后）。"""
    codes = set()
    try:
        con = _connect_ro(BASE / "data" / "cache" / "stock_basic.db", timeout=15)
        codes.update(r[0] for r in con.execute("SELECT code FROM stock_basic"))
        con.close()
    except Exception as e:
        log(f"[warn] stock_basic 读取失败: {str(e)[:70]}")
    try:
        con = _connect_ro(cache.db_path, timeout=15)
        mx = con.execute("SELECT MAX(date) FROM daily_bar").fetchone()[0]
        codes.update(r[0] for r in con.execute(
            "SELECT DISTINCT code FROM daily_bar WHERE date=? AND adjust='qfq'", (mx,)))
        con.close()
    except Exception as e:
        log(f"[warn] bars.db 读取失败: {str(e)[:70]}")
    return sorted(c for c in codes if c and "." in c)


def _fetch_chunk(chunk: list) -> tuple:
    """一次腾讯批量请求 → `(quotes, err)`；单 chunk 失败重试 2 次。

    ★2026-10-04 A3 修复（审计 §2 BLOCKER-3）：旧实现失败时只 `log(warn)` 并 `return {}`，
      把"三次重试都失败"与"上游确实没有这只票"揉成**同一个返回值** —— fetch_all 合并出 0 行后，
      main() 落进"非交易日 / 停牌"分支 `return 0`，于是 DNS 抖动/被限流/证书错误
      全部长成同一张"成功"的脸。现在把失败原因**显式带回**给调用方。
    """
    url = TX_URL + ",".join(_tx_prefix(c) for c in chunk)
    last = None
    for _ in range(3):
        try:
            req = urllib.request.Request(url)
            req.add_header("User-Agent", UA)
            data = urllib.request.urlopen(req, timeout=20).read().decode("gbk", errors="replace")
            out = {}
            for line in data.strip().split(";"):
                if "=" not in line or '"' not in line:
                    continue
                key = line.split("=")[0].split("_")[-1]      # v_sz000001 → sz000001
                vals = line.split('"')[1].split("~")
                if len(vals) < 53:
                    continue
                out[key] = vals
            return out, None
        except Exception as e:                                # noqa: BLE001
            last = e
            time.sleep(1.5)
    return {}, f"{type(last).__name__}: {str(last)[:100]}"


def fetch_all(codes: list, workers: int, chunk: int) -> tuple:
    """并发分块拉取（workers ≤ 2 时最多 2 个在途连接）→ `(quotes, failed)`。

    `failed` = [(分片序号, 该片股票数, 错误串), …]；**所有分片都失败**时抛 FetchAllFailed。
    ★A3：0 行有两种来源——"上游没有数据"（合法 no-op）与"我们没取到数据"（故障）。
      二者必须分开，否则 daily_pipeline 的 run_step 只看退出码会把故障记 ✓。
    """
    chunks = [codes[i:i + chunk] for i in range(0, len(codes), chunk)]
    out = {}
    failed = []
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        for i, (res, err) in enumerate(ex.map(_fetch_chunk, chunks), 1):
            if err:
                failed.append((i, len(chunks[i - 1]), err))
                log(f"[warn] 取数失败 分片 {i}/{len(chunks)}（{len(chunks[i - 1])} 只）: {err}")
                continue
            out.update(res)
            if i % 10 == 0 or i == len(chunks):
                log(f"  取数 {i}/{len(chunks)} 块 · 命中 {len(out)} 只 · {time.time()-t0:.1f}s")
    if failed:
        log(f"[warn] 取数失败分片 {len(failed)}/{len(chunks)}"
            f"（涉及 {sum(x[1] for x in failed)} 只）")
    if chunks and len(failed) == len(chunks):
        raise FetchAllFailed(
            f"全部 {len(chunks)} 个取数分片失败（网络/风控/DNS）→ 视为失败，"
            f"不得当作『无可写入行』；最后错误: {failed[-1][2]}")
    return out, failed


def build_rows(quotes: dict, date: str) -> tuple:
    """腾讯原始字段 → bars.db 标准行；返回 (df_rows, skipped)。"""
    date8 = date.replace("-", "")
    rows, skipped = [], 0
    for prefixed, v in quotes.items():
        code6 = prefixed[2:]
        mkt = prefixed[:2].upper()
        ts_code = f"{code6}.{mkt}"
        ts = v[30] if len(v) > 30 else ""                    # 行情时间戳 YYYYMMDDHHMMSS
        vol_raw = _f(v[6])
        close = _f(v[3])
        if not ts.startswith(date8) or vol_raw <= 0 or close <= 0:
            skipped += 1                                      # 停牌/未成交 → 不写当日 bar
            continue
        name = str(v[1] or "")
        # ★腾讯 field6 单位按板块不同：科创板(688/689)已是「股」，其余为「手」。
        #   实测 688646 新浪 1,512,734 股 = 腾讯 field6；600519 新浪 1,657,146 股 = field6×100。
        volume = vol_raw * (1.0 if code6.startswith(("688", "689")) else 100.0)
        rows.append({
            "code": ts_code, "date": date,
            "open": _f(v[5]), "high": _f(v[33]), "low": _f(v[34]), "close": close,
            "preclose": _f(v[4]),
            "volume": volume,
            "amount": _f(v[37]) * 1e4,                        # 万元 → 元
            "turn": _f(v[38]), "pct_chg": _f(v[32]),
            "is_st": 1 if ("ST" in name.upper() or "退" in name) else 0,
        })
    return rows, skipped


def _prev_close_map(cache: DailyCache, date: str, codes: list) -> dict:
    """目标日的**前一交易日不复权收盘** → {code: close}（供备用源算 preclose/pct_chg）。

    优先 `adjust='none'`（与腾讯快照同口径），取不到再退 `qfq`；都没有 → 该票 preclose=None。
    ★分块查询（每块 400 只）：SQLite 变量上限不容纳 5,000+ 个 IN 参数。
    """
    out: dict = {}
    if not codes:
        return out
    lowered = [c for c in codes if c]
    for adjust in ("none", "qfq"):
        todo = [c for c in lowered if c not in out]
        if not todo:
            break
        try:
            con = _connect_ro(cache.db_path, timeout=15)
        except Exception:
            return out
        try:
            prev = con.execute(
                "SELECT MAX(date) FROM daily_bar WHERE adjust=? AND date<?",
                (adjust, date)).fetchone()[0]
            if not prev:
                continue
            for i in range(0, len(todo), 400):
                chunk = todo[i:i + 400]
                q = ("SELECT code,close FROM daily_bar WHERE date=? AND adjust=? "
                     "AND code IN (%s)" % ",".join("?" * len(chunk)))
                for code, close in con.execute(q, [prev, adjust] + chunk):
                    if close is not None and code not in out:
                        out[code] = close
        except Exception as e:                            # noqa: BLE001
            log(f"  [warn] 备用源 preclose 读取失败（{adjust}）：{str(e)[:70]}")
        finally:
            con.close()
    return out


_TQ_NAMES: dict = {}


def _gm_fill(missing: list, date: str, prev: dict | None = None,
             max_codes: int = 6000) -> tuple:
    """用**东财掘金终端**（`data/gm_source.py`，本地数据服务）补缺失票。

    ★实测（2026-12-01）：`history` 300 只 × 1 日 ≈ 0.5s（同一 worker 调用内），
      全市场 ≈ 10s；与 bars.db 抽查 20/20 零偏差；volume=**股**、amount=元、自带 `pre_close`。
    ★一次 worker 调用可带全部缺失票（不会逐只起进程），失败即返回空，不拖垮主链。
    """
    detail: dict = {"requested": len(missing), "ok": False, "why": "", "rows": 0}
    if not missing:
        return [], detail
    try:
        from data import gm_source as gm   # noqa: PLC0415
    except Exception as e:                 # noqa: BLE001
        detail["why"] = f"导入 gm_source 失败: {str(e)[:80]}"
        return [], detail
    try:
        if not gm.available():
            detail["why"] = gm.state().get("why") or "GM 不可用"
            return [], detail
    except Exception as e:                 # noqa: BLE001
        detail["why"] = f"GM 探活异常: {str(e)[:80]}"
        return [], detail
    codes = [c for c in missing if gm.is_stock_code(c)]
    if not codes:
        return [], detail
    # 只在上市清单里找（退市码没有当日 bar）
    try:
        _sb = _connect_ro(BASE / "data" / "cache" / "stock_basic.db", timeout=10)
        listed = {str(r[0]).upper() for r in _sb.execute(
            "SELECT code FROM stock_basic WHERE status='1'")}
        _sb.close()
        if listed:
            codes = [c for c in codes if c in listed]
    except Exception:
        pass
    if not codes:
        detail["why"] = "缺失项均在退市/老码清单"
        return [], detail
    prev = prev or {}
    df = gm.history(codes[:max_codes], date, date,
                    fields="bob,open,high,low,close,volume,amount,pre_close")
    if df is None or df.empty:
        detail["why"] = "GM 未返回目标日数据"
        return [], detail
    rows = []
    for r in df.itertuples(index=False):
        try:
            cl = float(r.close)
        except (TypeError, ValueError):
            continue
        if cl <= 0:
            continue
        pre = prev.get(r.symbol)
        if pre is None:
            try:
                pre = float(r.pre_close)
            except (TypeError, ValueError):
                pre = None
        pct = ((cl / float(pre) - 1.0) * 100.0) if pre else None
        rows.append({"code": r.symbol, "date": date,
                     "open": float(r.open), "high": float(r.high),
                     "low": float(r.low), "close": cl,
                     "preclose": pre, "volume": float(r.volume),
                     "amount": float(r.amount), "turn": None,
                     "pct_chg": pct, "is_st": None})
    detail.update(ok=bool(rows), rows=len(rows), why="" if rows else "GM 行被过滤")
    return rows, detail


def _em_fill(missing: list, date: str, prev: dict | None = None,
             max_codes: int = 300) -> tuple:
    """用**东方财富**（`data/eastmoney_source.py`，push2his kline）补最后一批缺失票。

    ★东财口径：volume = **手**（这里 ×100 成股）、amount = 元、close = 元；`turn` 东财 kline 第 11 列
      是换手率（%），可直接用；`is_st` 仍留 NULL（kline 不带）。
    ★限流：东财 push2 列表端点在本机间歇被拒（IPv6 黑洞已排除后仍有限速），
      故本兜底**只补少量代码**（默认 ≤300 只，0.3~1s/只），且失败即停，不重试轰炸。
    """
    detail: dict = {"requested": len(missing), "ok": False, "why": "", "rows": 0}
    if not missing:
        return [], detail
    try:
        from data import eastmoney_source as em   # noqa: PLC0415
    except Exception as e:                        # noqa: BLE001
        detail["why"] = f"导入 eastmoney_source 失败: {str(e)[:80]}"
        return [], detail
    try:
        if not em.available("kline"):
            detail["why"] = "东财 kline 端点不可用"
            return [], detail
    except Exception as e:                        # noqa: BLE001
        detail["why"] = f"东财探活异常: {str(e)[:80]}"
        return [], detail
    codes = [c for c in missing if em.is_stock_code(c)]
    if not codes:
        return [], detail
    # 只在「当前上市清单」里找：退市/老码东财也没有当日 bar，逐个试会白等 0.7s/只
    try:
        _sb = _connect_ro(BASE / "data" / "cache" / "stock_basic.db", timeout=10)
        listed = {str(r[0]).upper() for r in _sb.execute(
            "SELECT code FROM stock_basic WHERE status='1'")}
        _sb.close()
        if listed:
            codes = [c for c in codes if c in listed]
    except Exception:
        pass
    if not codes:
        detail["why"] = "缺失项均在退市/老码清单（东财无当日 bar）"
        return [], detail
    prev = prev or {}
    rows, fail = [], 0
    t0 = time.time()
    for c in codes[:max_codes]:
        if time.time() - t0 > 60:                 # ★总预算 60s：备用源不得拖垮日线增量
            detail["why"] = "东财补缺超出 60s 预算，提前停"
            break
        df = em.kline(c, count=2, adjust="none")
        if df is None or df.empty:
            fail += 1
            if fail >= 5 and not rows:            # 连续 5 只失败 ⇒ 端点被限，立即停
                detail["why"] = "东财 kline 连续失败（疑似限流）"
                break
            continue
        r = df[df["date"] == date]
        if r.empty:
            continue
        r = r.iloc[-1]
        pre = prev.get(c)
        if pre is None and len(df) >= 2:
            pre = float(df.iloc[-2]["close"])
        cl = float(r["close"])
        pct = ((cl / float(pre) - 1.0) * 100.0) if pre else None
        rows.append({"code": c, "date": date,
                     "open": float(r["open"]), "high": float(r["high"]),
                     "low": float(r["low"]), "close": cl,
                     "preclose": pre, "volume": float(r["volume"]) * 100.0,
                     "amount": float(r["amount"]), "turn": float(r["turn"]),
                     "pct_chg": pct, "is_st": None})
        fail = 0
    detail.update(ok=bool(rows), rows=len(rows),
                  why="" if rows else "东财 kline 未返回目标日数据")
    return rows, detail


def _tq_names() -> dict:
    """{code: name}（进程内缓存一次）——备用源判 ST 用，不臆造：名字拿不到就 is_st=None。"""
    global _TQ_NAMES
    if _TQ_NAMES:
        return _TQ_NAMES
    try:
        from data import tdxquant_source as _tq   # noqa: PLC0415
        _TQ_NAMES = {d["Code"]: d["Name"] for d in (_tq.stock_list(with_name=True) or [])
                     if d.get("Code")}
    except Exception:
        _TQ_NAMES = {}
    return _TQ_NAMES


def _tq_fill(missing: list, date: str, prev: dict | None = None) -> tuple:
    """用 TdxQuant 补 `missing` 的当日日线 → `(rows, detail)`。

    · 只认 `df.date == date` 的行（TQ 返回的是"最新日"，历史日期不硬塞）；
    · volume 已是**股**、amount 万元 → 适配层已 ×1e4 成**元**（与 bars.db 同口径）；
    · turn 留 **NULL**（TQ K 线不带换手；不拿 0 冒充"零换手"）；
    · preclose 取库内前一交易日收盘（同口径），pct_chg 由两者算；库内没有 preclose → 两者都 None。
    """
    detail: dict = {"requested": len(missing), "ok": False, "why": "", "rows": 0}
    if not missing:
        return [], detail
    try:
        from data import tdxquant_source as _tq       # noqa: PLC0415
    except Exception as e:                                # noqa: BLE001
        detail["why"] = f"导入 tdxquant_source 失败: {str(e)[:80]}"
        return [], detail
    try:
        if not _tq.available():
            detail["why"] = _tq.state().get("why") or "TdxQuant 不可用"
            return [], detail
    except Exception as e:                                # noqa: BLE001
        detail["why"] = f"探活异常: {str(e)[:80]}"
        return [], detail
    # 只补**个股**（指数/板块代码由各自链路维护；混进来会污染 stock 截面）
    fill_codes = [c for c in missing if _tq.is_stock_code(c)]
    if not fill_codes:
        detail["why"] = "缺失项里没有个股代码（指数/板块不归备用源管）"
        return [], detail
    df = _tq.daily_bars(fill_codes, n=1, adjust="none")
    if df is None or df.empty:
        detail["why"] = ("TdxQuant 对这批代码无数据（多为停牌/退市/未上市；"
                         "若大量正常票也缺，则是客户端未下载盘后数据）")
        return [], detail
    df = df[df["date"] == date]
    if df.empty:
        detail["why"] = f"TdxQuant 最新日不含目标日 {date}"
        return [], detail
    prev = prev or {}
    names = _tq_names()
    rows = []
    for r in df.itertuples(index=False):
        pre = prev.get(r.code)
        pct = ((float(r.close) / float(pre) - 1.0) * 100.0) if pre else None
        is_st = None
        nm = names.get(r.code)
        if nm is not None:
            is_st = 1 if ("ST" in str(nm).upper() or "退" in str(nm)) else 0
        rows.append({"code": r.code, "date": date,
                     "open": r.open, "high": r.high, "low": r.low, "close": r.close,
                     "preclose": pre, "volume": r.volume, "amount": r.amount,
                     "turn": None, "pct_chg": pct, "is_st": is_st})
    detail.update(ok=bool(rows), rows=len(rows),
                  why="" if rows else "TdxQuant 返回空行（OHLC 非法/停牌）")
    return rows, detail


def _refresh_meta(cache: DailyCache, codes: list, date: str, adjust: str = "qfq") -> int:
    """bar_meta 增量维护（put_daily_batch 不动 meta → covers()/续传会误判为旧数据）。

    adjust 只能是白名单里的字面量（拼进 SQL，不接受外部输入）。"""
    if adjust not in ("qfq", "none", "hfq"):
        raise ValueError(f"非法 adjust: {adjust!r}")
    target = cache.db_path
    if cache.inc_path is not None and getattr(cache, "_wprobe_result", None) is None:
        cache._wprobe_result = cache._writable()
        if not cache._wprobe_result:
            target = cache.inc_path
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    con = sqlite3.connect(str(target), timeout=30)
    try:
        # rows 用 COUNT 重算（幂等：重复运行/覆盖写不会把 rows 累加错）
        con.executemany(
            f"UPDATE bar_meta SET end_date=?, "
            f"rows=(SELECT COUNT(*) FROM daily_bar WHERE code=? AND adjust='{adjust}'), "
            f"updated_at=? WHERE code=? AND adjust='{adjust}'",
            [(date, c, ts, c) for c in codes])
        # 新股/无 meta 记录 → 建 meta（start=end=当日）
        con.executemany(
            f"INSERT OR IGNORE INTO bar_meta (code,adjust,start_date,end_date,rows,updated_at) "
            f"VALUES (?,'{adjust}',?,?,1,?)", [(c, date, date, ts) for c in codes])
        con.commit()
    finally:
        con.close()
    return len(codes)


def verify_sample(rows: list, n: int) -> int:
    """抽样与新浪 stock_zh_a_daily 交叉验证（同口径零偏差即可信）。"""
    from data.fetcher_akshare import fetch_daily
    import random
    random.seed(20260914)
    sample = random.sample(rows, min(n, len(rows)))
    by_code = {r["code"]: r for r in sample}
    bad = 0

    def _one(c):
        try:
            df = fetch_daily(c, by_code[c]["date"], by_code[c]["date"], "qfq", retries=2)
            return c, (None if df is None or df.empty else df.iloc[-1].to_dict())
        except Exception:                                    # noqa: BLE001
            return c, None

    with ThreadPoolExecutor(max_workers=2) as ex:
        for c, s in ex.map(_one, list(by_code)):
            r = by_code[c]
            if s is None:
                bad += 1
                log(f"  [verify] {c} 新浪无数据")
                continue
            dv = abs(r["volume"] - float(s["volume"])) / max(1.0, float(s["volume"]))
            da = abs(r["amount"] - float(s["amount"])) / max(1.0, float(s["amount"]))
            dc = abs(r["close"] - float(s["close"]))
            if dv > 0.02 or da > 0.02 or dc > 0.02:
                bad += 1
                log(f"  [verify][DIFF] {c} close {r['close']}/{s['close']} "
                    f"vol {r['volume']:.0f}/{s['volume']} amount {r['amount']:.0f}/{s['amount']}")
    log(f"  抽样校验 {len(sample)} 只：不一致 {bad}")
    return bad


def write_guard(date: str, now=None, force_intraday: bool = False) -> tuple:
    """目标日能不能作为**收盘 bar** 落库 → `(action, reason, detail)`。

    action ∈ {`GUARD_WRITE`, `GUARD_SKIP`, `GUARD_REFUSE`}（含义见模块 docstring「落库闸」）。
    ★2026-10-04 E 组：交易日判据来自 `data/trade_calendar.py`；`unknown`（判不了）→ `GUARD_REFUSE`，
    只有**已证实的非交易日**才 `GUARD_SKIP`（`detail['calendar_basis']` 记录依据）。
    ★刻意做成**纯函数**（不碰网络、不碰库、时间可注入）——这是 A2 唯一能安全单测的形式：
      真在盘中跑一次完整下载器会把盘中快照写进生产 bars.db（本机 deck 在 :8787 读它）。

    `now` 缺省用 `monitor.hours.now_cst()`（Asia/Shanghai，本机时区设错也不受影响）；
    传 naive datetime 时按 CST 解释（与 monitor.hours.session_state 同约定，见 hours.py:89-91）。
    """
    d8 = str(date or "").replace("-", "").strip()
    if len(d8) != 8 or not d8.isdigit():
        return GUARD_REFUSE, f"非法日期 {date!r}（要 YYYY-MM-DD）→ 拒绝落库", {}
    iso = f"{d8[:4]}-{d8[4:6]}-{d8[6:8]}"
    n = now or _hours.now_cst()
    today = f"{n.year:04d}-{n.month:02d}-{n.day:02d}"
    hhmm = n.hour * 100 + n.minute
    detail = {"date": iso, "today": today, "hhmm": hhmm,
              "force_intraday": bool(force_intraday)}

    # ① 交易日闸：非交易日腾讯返回的是**上一交易日**的快照（build_rows 的时间戳过滤会全部 skip），
    #    不但没有可写数据，更不该白建连接、更不该把上一交易日读数写成该日 bar。
    #    ★2026-10-04 E 组：判据换成 `data/trade_calendar.py`（离线日历 → 官方排定表 → unknown）。
    #      旧口径在离线日历查不到时回退 `weekday()<5`（monitor/hours.py 旧 :78）⇒
    #      2026-10-01（周四）/10-02（周五）被判成交易日，这道闸会**放行**国庆假期的快照。
    #      ★`td is None`（unknown）必须**拒绝**而不是跳过：
    #        跳过(exit 0)的语义是"已确认非交易日 = 合法 no-op"；unknown 是"证不出是交易日"，
    #        此时写 bars 就可能把假分区永久落库（AGENTS 数据边界第 7 条）——「宁可不清也不写错」。
    td, basis = _hours.is_trading_day(iso)
    detail["calendar_basis"] = basis
    if td is None:
        return GUARD_REFUSE, (f"{iso} 无法判定是否交易日（依据 {basis}：离线日历无该日，官方排定表"
                              f"未覆盖或不可达）→ 拒绝落库：证不出是交易日就不写"
                              f"（宁可不清也不写错；官方排定表通道见 data/trade_calendar.py）"), detail
    if not td:
        return GUARD_SKIP, (f"{iso} 非交易日（依据 {basis}）→ 跳过：不取数、不落库"
                            f"（快照写错分区 = 永久假数据，AGENTS 数据边界第 7 条）"), detail

    # ② 收盘闸：见模块 docstring。当日 + 未到 15:05 → 拒绝（除非显式 --force-intraday）。
    if iso == today and hhmm < _CLOSE_HHMM:
        if force_intraday:
            return GUARD_WRITE, (f"[强制] --force-intraday：{iso} 尚未收盘（{hhmm:04d} < {_CLOSE_HHMM}）"
                                 f"仍写当日 —— 写入的是**盘中快照**，不是收盘 bar"), detail
        return GUARD_REFUSE, (f"{iso} 是今天且未到收盘（{hhmm:04d} < {_CLOSE_HHMM}）→ 拒绝写当日："
                              f"腾讯是实时快照，写进去就是假收盘 bar 且不可回补；"
                              f"确需强写请显式 --force-intraday"), detail
    return GUARD_WRITE, "", detail


def main() -> int:
    ap = argparse.ArgumentParser()
    # ★2026-10-04 A2 修复：默认不再是"系统日期"（旧 :238 用 datetime.now()，跟本机时区走）。
    #   改为下方按 Asia/Shanghai 取今天；`--date` 仍在（逃生舱），但要过 write_guard()。
    ap.add_argument("--skip-identical", action="store_true",
                    help="写前同窗口比对：库内已完全一致（diff=0 且行数相等）则跳过写入")
    ap.add_argument("--date", default="",
                    help="目标日 YYYY-MM-DD（默认=今天，Asia/Shanghai）；必须已收盘且是交易日")
    ap.add_argument("--workers", type=int, default=DEFAULT_WORKERS, help="并发请求数（默认 2）")
    ap.add_argument("--chunk", type=int, default=DEFAULT_CHUNK, help="每请求股票数（默认 200）")
    ap.add_argument("--limit", type=int, default=None, help="只处理前 N 只（调试）")
    ap.add_argument("--verify", type=int, default=0, help="抽样 N 只与新浪交叉验证")
    ap.add_argument("--no-raw", action="store_true",
                    help="只写 qfq，不额外写一份不复权（adjust='none'）副本")
    ap.add_argument("--dry-run", action="store_true", help="只取数不写库")
    ap.add_argument("--force-intraday", action="store_true",
                    help="★危险：允许在当日收盘前把盘中快照写成当日收盘 bar（默认拒绝）")
    # ★2026-12-01：备用源（TdxQuant）。默认开；`--no-tq-fallback` 回到 2026-12-01 之前的纯腾讯行为。
    ap.add_argument("--tq-fallback", dest="tq_fallback", action="store_true", default=True,
                    help="腾讯漏票/分片失败时用 TdxQuant（本机通达信客户端）补齐（默认开）")
    ap.add_argument("--no-tq-fallback", dest="tq_fallback", action="store_false",
                    help="关闭 TdxQuant 备用源（纯腾讯通道）")
    # ★2026-12-01：第二备用源（东方财富 push2his kline）。默认开。
    ap.add_argument("--em-fallback", dest="em_fallback", action="store_true", default=True,
                    help="腾讯/通达信都缺时，用东方财富 kline 补缺失票（默认开，≤300 只）")
    ap.add_argument("--no-em-fallback", dest="em_fallback", action="store_false",
                    help="关闭东方财富备用源")
    # ★2026-12-01：第三备用源（东财掘金终端 GM3，本地数据服务）。默认开。
    ap.add_argument("--gm-fallback", dest="gm_fallback", action="store_true", default=True,
                    help="腾讯/通达信都缺时，用东财掘金终端 GM3 补缺失票（默认开）")
    ap.add_argument("--no-gm-fallback", dest="gm_fallback", action="store_false",
                    help="关闭 GM3 备用源")
    args = ap.parse_args()

    today_cst = _hours.now_cst().strftime("%Y-%m-%d")
    date = str(args.date or today_cst)
    if args.date:
        log(f"[警告] --date 显式覆盖 = {date}（默认今天 {today_cst}；请自证该日确实是交易日）")

    # ★★A2 闸门必须在 DailyCache()/取数之前 —— 旧实现是"先取数、先写库"，
    #    盘中触发时脏数据已经进了 bars.db（qfq + none 两份），事后无法回补。
    action, reason, detail = write_guard(date, force_intraday=args.force_intraday)
    if action == GUARD_SKIP:
        log(f"[跳过] {reason}")
        return EXIT_OK                                    # 非交易日 = 合法 no-op，不是失败
    if action == GUARD_REFUSE:
        log(f"[拒绝落库] {reason}")
        return EXIT_REFUSED
    if reason:
        log(f"[警告] {reason}")
    date = detail.get("date") or date                     # 归一为 YYYY-MM-DD（写库/时间戳比较都用它）
    date8 = date.replace("-", "")
    cache = DailyCache()
    codes = _universe(cache)
    if args.limit:
        codes = codes[:args.limit]
    if not codes:
        # ★A3 配套：股票池为空 ≠ "没有可写入行"。全 A 市场不可能 0 只，
        #   这只可能是 stock_basic 与 bars.db 双双读失败 —— 必须失败退出，不得静默成功。
        log("[失败] 股票池为空（stock_basic / bars.db 都取不到）→ 视为失败，不写库")
        return EXIT_FAIL
    log(f"a-stock-data 腾讯日线增量：目标 {date} · 股票池 {len(codes)} 只 · "
        f"workers={args.workers} chunk={args.chunk}")

    # ★A3：全部分片失败 → FetchAllFailed → 非 0 退出（绝不落进下面的 0 行分支）
    # ★2026-12-01：**TdxQuant 备用源**接入后，全挂不再直接判死 —— 先试备用源，两侧都空才失败。
    try:
        quotes, failed_chunks = fetch_all(codes, args.workers, args.chunk)
    except FetchAllFailed as e:
        log(f"[失败] {e}")
        if not args.tq_fallback:
            return EXIT_FAIL
        log("[备用源] 腾讯分片全挂 → 改由 TdxQuant 兜底取当日全市场")
        quotes, failed_chunks = {}, [(0, len(codes), str(e))]
    rows, skipped = build_rows(quotes, date)
    log(f"解析（腾讯）：命中 {len(quotes)} 只 → 有效 {len(rows)} 只 · 跳过（停牌/非当日）{skipped} 只")

    # ★2026-12-01 备用源：腾讯漏掉的代码用 **TdxQuant**（本机通达信客户端官方接口）补齐。
    #   为什么需要：腾讯是公网快照通道，会因风控/DNS/分片失败漏票；TQ 走本机客户端、免 token，
    #   实测与 bars.db 同值（40 只跨沪深/科创/北交所 零偏差），最新日 5,581 只 10~19s。
    #   ★只补「腾讯没有的代码」——不做全量替换，避免把主源已有的 turn/is_st 覆盖成 NULL。
    tq_rows, tq_detail = [], {}
    covered = {r["code"] for r in rows}
    missing = [c for c in codes if c not in covered]
    if missing and args.tq_fallback:
        tq_rows, tq_detail = _tq_fill(missing, date, _prev_close_map(cache, date, missing))
        if tq_detail.get("ok"):
            log(f"[备用源] TdxQuant 补齐 {len(tq_rows)}/{len(missing)} 只（腾讯未覆盖）")
            covered |= {r["code"] for r in tq_rows}
            missing = [c for c in codes if c not in covered]
        else:
            log(f"[备用源] TdxQuant 未生效：{tq_detail.get('why') or '不可用'}")

    # ★2026-12-01 第三备用源：**东财掘金终端 GM3**（本地数据服务，实测全市场 ≈10s，自带 pre_close）。
    gm_rows, gm_detail = [], {}
    if missing and args.gm_fallback:
        gm_rows, gm_detail = _gm_fill(missing, date, _prev_close_map(cache, date, missing))
        if gm_detail.get("ok"):
            log(f"[备用源] GM3 补齐 {len(gm_rows)}/{len(missing)} 只（前两级未覆盖）")
            covered |= {r["code"] for r in gm_rows}
            missing = [c for c in codes if c not in covered]
        else:
            log(f"[备用源] GM3 未生效：{gm_detail.get('why') or '不可用'}")

    # ★2026-12-01 第二备用源：**东方财富** push2his（kline 是实测最稳的东财端点，0.2~3s/只）。
    #   只在前两级（腾讯、通达信）仍缺时补；默认 ≤300 只，连续失败即停（东财列表端点有间歇限速）。
    em_rows, em_detail = [], {}
    if missing and args.em_fallback:
        em_rows, em_detail = _em_fill(
            missing, date, _prev_close_map(cache, date, missing),
            max_codes=int(os.environ.get("DSQ_EM_FALLBACK_MAX", "300")))
        if em_detail.get("ok"):
            log(f"[备用源] 东方财富补齐 {len(em_rows)}/{len(missing)} 只（前两级未覆盖）")
            covered |= {r["code"] for r in em_rows}
            missing = [c for c in codes if c not in covered]
        else:
            log(f"[备用源] 东方财富未生效：{em_detail.get('why') or '不可用'}")

    if not rows and not tq_rows and not gm_rows and not em_rows:
        if failed_chunks:
            # 有分片失败却 0 行 —— 分不清是"上游没数据"还是"我们没取到"，按失败处理。
            log(f"[失败] 0 行 且 取数失败分片 {len(failed_chunks)} 个 → 视为失败"
                f"（不得当作『上游无可写入行』）")
            return EXIT_FAIL
        # 到这里 = 取数没整体失败 且 是已收盘的交易日：只能是上游收盘数据还没发布 / 全部停牌。
        log("没有可写入的行（上游当日收盘数据未出 / 全部停牌）→ 跳过（非失败）")
        return EXIT_OK

    if args.verify and rows:
        verify_sample(rows, args.verify)

    import pandas as pd
    df = pd.DataFrame(rows) if rows else None
    tq_df = pd.DataFrame(tq_rows) if tq_rows else None
    gm_df = pd.DataFrame(gm_rows) if gm_rows else None
    em_df = pd.DataFrame(em_rows) if em_rows else None

    # ★2026-11-21（R392，借鉴 khQuant `_incoming_rows_unchanged`）：写前**同窗口逐字段比对**。
    #   目的：让「重导一遍」本身成为核对手段 —— 日志里能直接看到 一致 N / 差异 M，
    #   而不是只看到「写库完成 N 行」（INSERT OR REPLACE 把"覆盖同值"也计成写）。
    cmp = {}
    if df is not None:
        try:
            _ro = _connect_ro(cache.db_path, timeout=15)
            cmp = compare_frame(
                _ro, "daily_bar", df, keys=["code", "date"],
                cols=["open", "high", "low", "close", "preclose", "volume", "amount",
                      "turn", "pct_chg"],
                extra="AND adjust='qfq'", time_col="date",
                window=(date, date), exact_range=True)
            _ro.close()
            log("同日比对（qfq）：来货 %d / 库内 %d / 一致 %d / 差异 %d / 缺行 %d"
                % (cmp["incoming"], cmp["stored"], cmp["identical"], cmp["diff"], cmp["missing"]))
        except Exception as e:                            # noqa: BLE001
            log("  [warn] 同窗口比对失败（不影响写入）：%s" % str(e)[:80])

    if args.dry_run:
        log("dry-run：未写库。腾讯样本：" + str(rows[:2]) + "；TQ 样本：" + str(tq_rows[:2])
            + "；GM 样本：" + str(gm_rows[:2]) + "；东财样本：" + str(em_rows[:2]))
        if failed_chunks and missing:
            log(f"[警告] dry-run：分片失败 {len(failed_chunks)} 个 / 备用源后仍缺 {len(missing)} 只"
                f" → 退出码 {EXIT_PARTIAL}")
            return EXIT_PARTIAL
        return EXIT_OK

    if (args.skip_identical and df is not None and cmp and cmp.get("diff") == 0
            and not cmp.get("missing") and tq_df is None and gm_df is None and em_df is None):
        log("同日完全一致（diff=0 / missing=0）→ 跳过写入（--skip-identical）")
        _res = Result(source=SOURCE, period="1d", window=(date, date))
        _res.identical = int(cmp.get("identical", 0))
        log(_res.line())
        try:
            _res.save(BASE / "logs")
        except Exception:
            pass
        return EXIT_OK

    n = 0
    if df is not None:
        n = cache.put_daily_batch(df, adjust="qfq", source=SOURCE)
        log(f"写库完成：{n} 行（source={SOURCE}, adjust=qfq）")
        _refresh_meta(cache, [r["code"] for r in rows], date, adjust="qfq")
    # ★2026-12-01：备用源单独写一份 **source='tdxquant'**（不冒充腾讯，便于事后审计"这天有多少行来自备用源"）
    n_tq = 0
    if tq_df is not None:
        n_tq = cache.put_daily_batch(tq_df, adjust="qfq", source=TQ_SOURCE)
        _refresh_meta(cache, [r["code"] for r in tq_rows], date, adjust="qfq")
        log(f"写库完成：{n_tq} 行（source={TQ_SOURCE} 备用源, adjust=qfq）")
    # ★2026-12-01：第二备用源单独写 **source='eastmoney'**
    n_em = 0
    if em_df is not None:
        n_em = cache.put_daily_batch(em_df, adjust="qfq", source=EM_SOURCE)
        _refresh_meta(cache, [r["code"] for r in em_rows], date, adjust="qfq")
        log(f"写库完成：{n_em} 行（source={EM_SOURCE} 第二备用源, adjust=qfq）")
    # ★2026-12-01：GM3 备用源
    n_gm = 0
    if gm_df is not None:
        n_gm = cache.put_daily_batch(gm_df, adjust="qfq", source=GM_SOURCE)
        _refresh_meta(cache, [r["code"] for r in gm_rows], date, adjust="qfq")
        log(f"写库完成：{n_gm} 行（source={GM_SOURCE} 备用源, adjust=qfq）")

    # ★2026-09-29 新增：同一份快照**再写一份不复权（adjust='none'）**。
    #   为什么可以直接同值写两份：腾讯行情是**当日实时快照**，快照里的价格本身就是原始价；
    #   而前复权以「最新日」为锚 ⇒ 取数当日 qfq == 原始价（本模块 docstring 早已载明）。
    #   补这一份的原因：`none` 此前只有一次性批量导入（到 2026-09-08 为止），
    #   缺了它，依赖不复权价的下游（平均股价本地口径等）每天都算不出新数据。
    #   实证：2026-09-09~09-29 的 qfq 行与 baostock 不复权（adjustflag=3）逐股一致（781/781~783/783）。
    if not args.no_raw:
        try:
            if df is not None:
                n2 = cache.put_daily_batch(df, adjust="none", source=SOURCE)
                _refresh_meta(cache, [r["code"] for r in rows], date, adjust="none")
                log(f"写库完成：{n2} 行（source={SOURCE}, adjust=none 不复权）")
            if tq_df is not None:
                n2 = cache.put_daily_batch(tq_df, adjust="none", source=TQ_SOURCE)
                _refresh_meta(cache, [r["code"] for r in tq_rows], date, adjust="none")
                log(f"写库完成：{n2} 行（source={TQ_SOURCE} 备用源, adjust=none 不复权）")
            if em_df is not None:
                n2 = cache.put_daily_batch(em_df, adjust="none", source=EM_SOURCE)
                _refresh_meta(cache, [r["code"] for r in em_rows], date, adjust="none")
                log(f"写库完成：{n2} 行（source={EM_SOURCE} 第二备用源, adjust=none 不复权）")
            if gm_df is not None:
                n2 = cache.put_daily_batch(gm_df, adjust="none", source=GM_SOURCE)
                _refresh_meta(cache, [r["code"] for r in gm_rows], date, adjust="none")
                log(f"写库完成：{n2} 行（source={GM_SOURCE} 备用源, adjust=none 不复权）")
        except Exception as e:                            # noqa: BLE001
            log(f"[warn] 不复权副本写入失败（不影响 qfq 主口径）: {str(e)[:90]}")

    # ★A3：有分片失败 ⇒ 当日横截面**不完整**（缺的票不会自愈：腾讯是快照通道、tushare 只向前补）。
    #   选择"写好数据照写 + 退出码非 0"：既不因为一块坏就丢掉整天的好数据，
    #   也不让"数据有缺口"伪装成成功 —— run_step 只看退出码，非 0 才会记 ✗。
    #   ★2026-12-01：备用源补齐后「仍缺」才算不完整；只失败未缺 = 截面完整（但仍留一行提示）。
    #   注意：`missing` 里通常含**停牌/退市**票（两个源都没有当日 bar 是正常事实，不是故障），
    #   所以「不完整」的判据 = **有分片失败** 且 仍有缺 —— 与 2026-12-01 之前的口径一致。
    if failed_chunks and missing:
        log(f"[失败] 本次写入不完整：分片失败 {len(failed_chunks)} 个 / 备用源后仍缺 "
            f"{len(missing)} 只 → 退出码 {EXIT_PARTIAL}")
        return EXIT_PARTIAL
    if failed_chunks and not missing:
        log(f"[提示] 腾讯分片失败 {len(failed_chunks)} 个，但备用源（TQ/东财）已补齐全部缺失票 → 当日截面完整")

    _res = Result(source=(SOURCE if df is not None
                          else (TQ_SOURCE if tq_df is not None
                                else (GM_SOURCE if gm_df is not None else EM_SOURCE))),
                  period="1d", window=(date, date))
    _res.written = int(n + n_tq + n_em + n_gm)
    _res.identical = int(cmp.get("identical", 0))
    log(_res.line())
    try:
        _res.save(BASE / "logs")
    except Exception as e:                                # noqa: BLE001
        log("  [warn] 结果 JSON 落盘失败：%s" % str(e)[:60])

    latest = cache.latest_trade_date()
    log(f"bars 最新交易日 = {latest}（目标 {date}）")
    return EXIT_OK if latest == date else EXIT_FAIL


if __name__ == "__main__":
    sys.exit(main())
