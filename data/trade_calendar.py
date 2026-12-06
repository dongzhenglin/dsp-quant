# -*- coding: utf-8 -*-
"""data/trade_calendar.py — 交易日判定的**唯一公共入口**（离线日历 + 官方排定表）★2026-10-04 E 组

为什么要新这一层（缺陷原文）
----------------------------
`monitor/hours.py:53-78` 原实现：先查离线 `sector.db::trading_calendar`（13,070 行 /
19901219~20260930，由 bars.db 派生 ⇒ **结构上只能判过去**），查不到就
`return d.weekday() < 5, "weekday_fallback"` —— **只认周内、不认节假日**。
实测后果：2026-10-01（周四）/2026-10-02（周五）被判成交易日，而
`data/incremental_daily_astock.py::write_guard`（写 bars.db 的闸门）会据此放行，
把国庆假期的腾讯快照写成 10-01/10-02 的"收盘 bar"（快照式域写错分区 = 永久假数据，
AGENTS 数据边界第 7 条）。另外两个消费点同害：`fetch_index_valuation.py::_assert_trading_day`、
`fetch_consensus_snap.py::_assert_trading_day`。

判据优先级（本模块唯一口径，`is_trading_day` 的 basis 返回其中之一）
--------------------------------------------------------------------
① 离线日历**命中**（`sector.db::trading_calendar`，含 `is_trading_day=0` 的休市行）→ 用它，
   basis = `local_calendar`；
② 未命中且**在官方排定表覆盖范围内** → 用 `trade_status`（1=交易日 / 0=非交易日），
   basis = `official_schedule`；
③ 都判不了 → `(None, 'unknown')` —— **如实声明"不知道"**，绝不回退 `weekday() < 5`
   （那条启发式正是本次要除掉的根因）。★返回 `None` 而不是 `False`：`False` 会被读成
   "确实是休市日"，而事实是"无法证明"；消费点据此可区分「skip（合法 no-op）」与
   「refuse（拒绝写）」。

官方排定表的通道顺序（**先离线、后联网**；联网结果进程内缓存 6h `PROBE_TTL`）
----------------------------------------------------------------------------
1. `set_official_schedule()` 显式注入（测试 / ops 手工）—— ★注入即**离线锁定**：本进程不再联网；
2. 离线文件：环境变量 `LWQUANT_OFFICIAL_CALENDAR` 或
   `config/params.yaml → data.trade_calendar.official_file`（JSON `{"20261001":0,...}` 或
   CSV `trade_date,trade_status[,day_week]`）—— 配了文件同样离线锁定（坏文件 → unknown，
   不偷偷联网）；★会变的东西放 config，代码只读不写死；
3. 落库副本 `sector.db::trading_calendar_official`（表结构与 `trading_calendar` 相同；由
   `data/backfill_trading_calendar.py --source official --into official` 写入）；
4. 联网取：`data/adata_source.py::official_trade_calendar(year)` = 深交所官方 `monthList`
   （adata `stock.info.trade_calendar()`；★2026 不在 adata 包内 CSV 的 `years` 列表里
   ⇒ 实走 12 次 HTTP，实测 **2.04s / 365 行 / 2026-01-01~2026-12-31 / 242 个交易日**）；
5. 全失败 → `unknown`。

★★为什么落库副本用**独立表**，而不是往 `trading_calendar` 里加未来行（实测证据，勿踩）
--------------------------------------------------------------------------------------
仓内 3 个调用方对未来日期**零上界过滤**：
  · `data/cnequity_source.py:132-133` `SELECT DISTINCT date FROM trading_calendar ORDER BY date DESC LIMIT 5`
    —— **连 `is_trading_day` 都不过滤**（它是全仓 as_of 的"最近已收盘交易日"唯一实现，
    被 `fetch_index_valuation` / `fetch_consensus_snap` / `fetch_block_trade` /
    `fetch_trading_status` / `fetch_futures_official` 复用）；
  · `data/fetch_hithink_pools.py:256`、`data/fetch_hithink_futures.py:255`
    `SELECT MAX(date) FROM trading_calendar WHERE is_trading_day=1`。
一旦 `trading_calendar` 里出现 20261231，这三处会把"最近已收盘交易日"读成 **2026-12-31（未来）**
⇒ 指数估值/一致预期/大宗/涨停池全家把快照写进未来分区（正是本批要修的边界 J 那类事故）。
这三处都在本任务的**写入范围之外** ⇒ 本模块把官方排定表放进**独立表**
（零副作用：今天没有任何调用方读它），并把「要合并进 `trading_calendar` 必须先给上述 3 处
加 `date<=今天` 上界」登记进 `_verify/audit_reports/fixes_E.md` 交 Lead 决策。

口径（引用，勿猜）
------------------
· 官方排定表实测（★2026-10-04 16:4x，本机）：2026-10-01~10-07 `trade_status=0`（国庆休市）、
  **2026-10-08 = 1（复市首日）**、2026-09-25（周五·中秋）= 0、2026-12-28~31 = 1。
  ★注意「10-01~10-08 全是休市」这个说法**不成立**（08 日是复市首日）：独立交叉证据 =
  adata 包内 `adata/stock/cache/calendar/2026.csv`（365 行，逐日与本机 HTTP 结果一致）
  + `data/fetch_futures_official.py:108` 注释里的「中秋 2026-09-25」互证。
  ⇒ 测试断言必须用 10-01~10-07（08 日断言"是交易日"），见
  `validation/test_trade_calendar_official.py`。**这条与任务书原话不同，已报 Lead 更正。**

用法
----
    from data.trade_calendar import is_trading_day, trading_days_between
    is_trading_day("2026-10-01")        # (False, 'official_schedule')   ← 修复前是 (True, 'weekday_fallback')
    is_trading_day("2027-01-04")        # (None,  'unknown')             ← 判不了就如实说不知道
    trading_days_between("2026-10-01", "2026-10-12")   # ['2026-10-08', '2026-10-09', '2026-10-12']
    python data/trade_calendar.py --date 2026-10-01 2027-01-04    # 自检（打 key=value 证据）
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:              # 允许 `python data/trade_calendar.py` 直接跑
    sys.path.insert(0, str(BASE))

#: basis 取值（消费点/日志一律用这三个常量比较，别写字符串字面量）
BASIS_LOCAL = "local_calendar"
BASIS_OFFICIAL = "official_schedule"
BASIS_UNKNOWN = "unknown"

CAL_DB_NAME = "sector.db"
LOCAL_TABLE = "trading_calendar"
#: 官方排定表落库副本（独立表 ⇒ 不影响任何既有 `trading_calendar` 查询，见模块 docstring ★★）
OFFICIAL_TABLE = "trading_calendar_official"
ENV_OFFICIAL_FILE = "LWQUANT_OFFICIAL_CALENDAR"
CFG_OFFICIAL_FILE = ("data", "trade_calendar", "official_file")   # config/params.yaml 下的路径
PROBE_TTL = 6 * 3600                       # 进程内缓存时长（与 data/adata_source.py 的 6h 同口径）
MAX_RANGE_DAYS = 3660                      # 区间查询上限（10 年）——防误用拖死进程


class UnknownTradingDayError(RuntimeError):
    """区间内有**无法判定**的日期（既不命中离线日历，也不在官方排定表覆盖内）。"""


# ---------------------------------------------------------------------------
# 进程内状态（单一来源，测试可注入）
# ---------------------------------------------------------------------------
_OVERRIDE: dict | None = None              # 注入的官方排定表（最高优先，且禁用联网）
_CACHE: dict = {"table": None, "table_ts": 0.0,        # 落库副本
                "file": None, "file_path": None, "file_ts": 0.0,   # 离线文件
                "cfg": None, "cfg_ts": 0.0,            # config/params.yaml 的文件路径（缓存，省 IO）
                "live": {}}                            # {year: (rows, ts)}
_WARNED_MISSING: set = set()                           # 离线文件缺失的告警去重（每路径一次） 联网结果


def _d8(d) -> str:
    """任意日期写法 → 紧凑 `'YYYYMMDD'`。★非法输入**抛 ValueError**（绝不静默取今天）。"""
    if isinstance(d, datetime):
        return d.strftime("%Y%m%d")
    if isinstance(d, date):
        return d.strftime("%Y%m%d")
    s = str(d or "").strip()
    for fmt, cut in (("%Y-%m-%d", 10), ("%Y%m%d", 8)):
        try:
            return datetime.strptime(s[:cut], fmt).strftime("%Y%m%d")
        except ValueError:
            continue
    raise ValueError("无法解析日期 %r（要 YYYY-MM-DD / YYYYMMDD / date）" % (d,))


def _iso(d8: str) -> str:
    """`'YYYYMMDD'` → `'YYYY-MM-DD'`（对外返回统一用 ISO）。"""
    return "%s-%s-%s" % (d8[:4], d8[4:6], d8[6:8])


def cache_db() -> Path:
    """交易日历所在 `sector.db`（`LWQUANT_CACHE_DIR` 优先，与 `monitor/hours.py:42-50` 同口径）。"""
    env = os.environ.get("LWQUANT_CACHE_DIR")
    if env:
        p = Path(env) / CAL_DB_NAME
        if p.exists():
            return p
    return BASE / "data" / "cache" / CAL_DB_NAME


def connect_ro(db, timeout: float = 10):
    """只读连接 —— ★走 D1 的统一入口 `data/ro_connect.py::connect_ro`：`immutable=1` 必须过
    「WAL/热日志」守卫（本仓 D1 实测：immutable 会**静默漏读**未 checkpoint 的 WAL 已提交行），
    这里不再手写 `?mode=ro&immutable=1`。import 失败（脚本目录不在 sys.path 等）时才退回裸 `mode=ro`。
    """
    try:
        from data.ro_connect import connect_ro
        return connect_ro(db, timeout=timeout)
    except ImportError:
        import sqlite3 as _sqlite3
        return _sqlite3.connect("file:%s?mode=ro" % Path(db).as_posix(), uri=True, timeout=timeout)


# ---------------------------------------------------------------------------
# ① 离线日历
# ---------------------------------------------------------------------------
def local_lookup(d) -> bool | None:
    """离线日历单日查询：命中 → bool；**表内无该日 / 库不可用 → None**（两者都是"没命中"）。"""
    d8 = _d8(d)
    db = cache_db()
    if not db.exists():
        return None
    try:
        con = connect_ro(db)
        try:
            row = con.execute("SELECT is_trading_day FROM %s WHERE date=?" % LOCAL_TABLE,
                              (d8,)).fetchone()
        finally:
            con.close()
    except Exception:                                                          # noqa: BLE001
        return None
    return None if row is None else bool(row[0])


def local_rows_between(start, end) -> dict | None:
    """区间内的离线日历行 `{d8: bool}`（一次查询，避免逐日连接）；库不可用/无行 → None。"""
    d0, d1 = _d8(start), _d8(end)
    db = cache_db()
    if not db.exists():
        return None
    try:
        con = connect_ro(db)
        try:
            rows = {str(r[0]): bool(r[1]) for r in con.execute(
                "SELECT date, is_trading_day FROM %s WHERE date>=? AND date<=?" % LOCAL_TABLE,
                (d0, d1))}
        finally:
            con.close()
    except Exception:                                                          # noqa: BLE001
        return None
    return rows or None


# ---------------------------------------------------------------------------
# ② 官方排定表：注入 / 离线文件 / 落库副本 / 联网
# ---------------------------------------------------------------------------
def _norm_rows(rows) -> dict:
    """任意形态（dict / pandas.DataFrame / [(日期, 0|1)]）→ `{d8: bool}`；识不出 → `{}`。

    ★刻意不 `import pandas`：识别 DataFrame 用鸭子类型（`hasattr(rows,'columns')`），
    这样本模块在**没装 pandas 或刻意保持轻依赖**的场景（monitor 守护）也能用。
    """
    out: dict = {}
    if rows is None:
        return out
    if hasattr(rows, "columns"):                       # DataFrame / dict-like 表
        cols = {str(c).strip().lower(): c for c in list(rows.columns)}
        dc = cols.get("trade_date") or cols.get("date")
        sc = cols.get("trade_status") or cols.get("is_trading_day")
        if dc is None or sc is None:
            return out
        for dv, sv in zip(list(rows[dc]), list(rows[sc])):
            try:
                out[_d8(dv)] = bool(int(sv))
            except (TypeError, ValueError):
                continue
        return out
    if isinstance(rows, dict):
        for k, v in rows.items():
            try:
                out[_d8(k)] = bool(int(v))
            except (TypeError, ValueError):
                continue
        return out
    for item in rows:                                  # [(日期, 0|1), ...]
        try:
            dv, sv = item[0], item[1]
        except (TypeError, IndexError, KeyError):
            continue
        try:
            out[_d8(dv)] = bool(int(sv))
        except (TypeError, ValueError):
            continue
    return out


def set_official_schedule(rows, *, source: str = "injected") -> int:
    """★测试 / ops 注入官方排定表（进程内，**不联网、不落库**）→ 返回注入的天数。

    注入即**离线锁定**（`offline_locked()` 为真）⇒ 本进程后续不再联网取官方表
    —— 这是「测试不得依赖网络」的实现点（`validation/test_trade_calendar_official.py`）。
    """
    global _OVERRIDE
    d = _norm_rows(rows)
    if not d:
        raise ValueError("注入的官方排定表为空 / 无法解析（要 [(YYYYMMDD, 0|1)] 或 {日期: 0|1}）")
    _OVERRIDE = d
    return len(d)


def clear_official_schedule() -> None:
    """清掉注入（测试 teardown；清掉后恢复"离线文件/落库副本/联网"通道）。"""
    global _OVERRIDE
    _OVERRIDE = None


def _cfg_official_file() -> str | None:
    """`config/params.yaml → data.trade_calendar.official_file`；缺文件/缺键 → None（不抛）。

    ★只缓存 **config 那一段**（`PROBE_TTL`）：环境变量必须在 `official_file()` 里**每次现读**
      —— 测试会在同一进程内 set/unset 它，缓存 env 会让用例互相污染。
    """
    now = time.time()
    if _CACHE.get("cfg_ts") and now - _CACHE["cfg_ts"] < PROBE_TTL:
        return _CACHE.get("cfg")
    val = None
    try:
        import yaml
        p = BASE / "config" / "params.yaml"
        if p.exists():
            node = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            for k in CFG_OFFICIAL_FILE:
                node = node.get(k) if isinstance(node, dict) else None
            val = str(node) if node else None
    except Exception:                                                          # noqa: BLE001
        val = None
    _CACHE["cfg"], _CACHE["cfg_ts"] = val, now
    return val


def official_file() -> str | None:
    """离线官方排定表文件路径：环境变量优先（临时覆盖），其次 config（会变的东西放 config）。"""
    p = os.environ.get(ENV_OFFICIAL_FILE) or _cfg_official_file()
    if not p:
        return None
    # ★2026-10-11：相对路径按**仓根**解析 —— 不依赖 CWD（全仓纪律：配置里不写绝对根，仓搬过家）
    pp = Path(str(p))
    return str(pp if pp.is_absolute() else (BASE / pp))


def _load_file_rows(path) -> dict:
    """离线排定表文件 → `{d8: bool}`；坏文件/空文件 → `{}`。支持 JSON 与 CSV（含 adata 同名列）。"""
    try:
        txt = Path(path).read_text(encoding="utf-8-sig")
    except OSError:
        return {}
    txt = txt.strip()
    if not txt:
        return {}
    try:                                               # ① JSON（dict 或 [[d, s], ...]）
        return _norm_rows(json.loads(txt))
    except (ValueError, TypeError):
        pass
    out: dict = {}                                     # ② CSV / TSV
    for i, line in enumerate(txt.splitlines()):
        line = line.strip()
        if not line:
            continue
        parts = [p.strip() for p in line.replace("\t", ",").split(",")]
        if i == 0 and not parts[0].replace("-", "").isdigit():   # 表头（trade_date,trade_status,...）
            continue
        if len(parts) < 2:
            continue
        try:
            out[_d8(parts[0])] = bool(int(float(parts[1])))
        except (TypeError, ValueError):
            continue
    return out


def _official_table_rows(force: bool = False) -> dict:
    """落库副本 `sector.db::trading_calendar_official` → `{d8: bool}`（表缺失/坏库 → `{}`）。"""
    now = time.time()
    if not force and _CACHE["table"] is not None and now - _CACHE["table_ts"] < PROBE_TTL:
        return dict(_CACHE["table"])
    rows: dict = {}
    db = cache_db()
    if db.exists():
        try:
            con = connect_ro(db)
            try:
                rows = {str(r[0]): bool(r[1]) for r in con.execute(
                    "SELECT date, is_trading_day FROM %s" % OFFICIAL_TABLE)}
            finally:
                con.close()
        except Exception:                                                      # noqa: BLE001
            rows = {}                                  # 表不存在（OperationalError）等 → 视为无副本
    _CACHE["table"], _CACHE["table_ts"] = dict(rows), now
    return rows


def _fetch_year(year: int) -> dict:
    """联网取某一年官方排定表 → `{d8: bool}`（未装包/网络不通/空表 → `{}`，绝不抛）。"""
    try:
        from data import adata_source
        return _norm_rows(adata_source.official_trade_calendar(year=year))
    except Exception:                                                          # noqa: BLE001
        return {}


def _live_rows(years, force: bool = False) -> dict:
    """按年取官方排定表（进程内按年缓存 `PROBE_TTL`）→ 合并后的 `{d8: bool}`。"""
    out: dict = {}
    now = time.time()
    for y in sorted({int(x) for x in years if x}):
        ent = _CACHE["live"].get(y)
        if force or ent is None or now - ent[1] >= PROBE_TTL:
            ent = (_fetch_year(y), now)
            _CACHE["live"][y] = ent
        out.update(ent[0])
    return out


def _warn_missing_file(fp: str) -> None:
    """离线权威文件**缺失**时告警一次（stderr，不打断调用方）。

    ★2026-11-16 事故：`data/cache/calendar/` 整目录被清空 ⇒ 配了 `official_file` 却读不到文件
    ⇒ 每一天都判 `unknown` ⇒ 日线增量/指数估值/一致预期全线 `[拒绝落库]`，决策链停在旧数据日，
    而日志只有一句「离线日历无该日」，**看不出是文件没了**。
    """
    key = str(fp)
    if key in _WARNED_MISSING:
        return
    _WARNED_MISSING.add(key)
    try:
        sys.stderr.write(
            "[trade_calendar] ★离线权威日历文件缺失：%s\n"
            "                → 暂用落库副本 %s（仍离线，不联网）；"
            "重建：.venv\\Scripts\\python.exe -X utf8 data\\refresh_official_calendar.py\n"
            % (fp, OFFICIAL_TABLE))
        sys.stderr.flush()
    except Exception:                                              # noqa: BLE001
        pass


def _known() -> tuple[dict, str]:
    """已知的**离线**官方排定表：注入 > 离线文件 > 落库副本 → `(rows, source)`；本函数不联网。"""
    if _OVERRIDE is not None:
        return dict(_OVERRIDE), "injected"
    fp = official_file()
    if fp:
        now = time.time()
        if (_CACHE["file"] is None or _CACHE["file_path"] != fp
                or now - _CACHE["file_ts"] >= PROBE_TTL):
            _CACHE["file"] = _load_file_rows(fp)
            _CACHE["file_path"], _CACHE["file_ts"] = fp, now
        if _CACHE["file"]:
            return dict(_CACHE["file"]), "file:%s" % fp
        # ★2026-11-16 修：把「文件不存在」与「文件在但内容坏」分开 ——
        #   前者是运维事故（实测 `data/cache/calendar/` 整目录被清空），若仍硬判 unknown，
        #   `data/incremental_daily_astock.py` 的写闸门会**拒绝一切落库**（决策链永久停在旧数据日）。
        #   处置：告警一次 + 回落到**落库副本**（`trading_calendar_official`，仍然离线、不联网）。
        #   后者（存在但解析不出）保持原设计：unknown，不偷偷联网。
        if not Path(fp).exists():
            rows = _official_table_rows()
            if rows:
                _warn_missing_file(fp)
                return rows, "table:%s（离线文件缺失：%s）" % (OFFICIAL_TABLE, fp)
        return {}, "file:%s（读不出内容）" % fp        # 文件坏了 → 走 unknown，不偷偷联网
    rows = _official_table_rows()
    if rows:
        return rows, "table:%s" % OFFICIAL_TABLE
    return {}, ""


def offline_locked() -> bool:
    """是否已配置**权威离线源**（注入 / 离线文件）⇒ 不再联网。

    ★注入与显式文件都视为"事实来源已给定"：坏文件也**不**静默回退联网（宁可 unknown），
    这样测试与 ops 的行为都是确定的。
    """
    return _OVERRIDE is not None or official_file() is not None


def source() -> str:
    """当前官方通道来源（诊断/日志；`''` = 无任何官方通道）。"""
    return _known()[1]


def official_schedule(force: bool = False, years=None) -> dict | None:
    """当前可用的官方排定表 `{d8: bool}`；全无 → None。

    `years=[2026, 2027]`：额外（且仅在未离线锁定时）联网补齐这些年份 —— 回填器用。
    """
    rows, _src = _known()
    if years and not offline_locked():
        rows = {**rows, **_live_rows(years, force=force)}
    return rows or None


def official_lookup(d, force: bool = False) -> tuple:
    """单日官方排定表查询：命中 → `(bool, 'official_schedule')`；未覆盖/不可达 → `(None,'unknown')`。"""
    d8 = _d8(d)
    rows, _src = _known()
    if d8 in rows:
        return rows[d8], BASIS_OFFICIAL
    if offline_locked():
        return None, BASIS_UNKNOWN
    rows_live = _live_rows([int(d8[:4])], force=force)
    if d8 in rows_live:
        return rows_live[d8], BASIS_OFFICIAL
    return None, BASIS_UNKNOWN


# ---------------------------------------------------------------------------
# ③ 对外判定（消费点只该用这两个）
# ---------------------------------------------------------------------------
def is_trading_day(d=None) -> tuple:
    """`(是否交易日, 依据)`；依据 ∈ {`local_calendar`, `official_schedule`, `unknown`}。

    ★判不了 → `(None, 'unknown')`（**不是** `(False,'unknown')`，也不是 `weekday()<5`）。
    `d` 缺省 = **系统日**；★monitor 侧一律传 `monitor.hours.now_cst().date()`
    （不用系统日期兜底是 AGENTS 数据边界第 7 条的既有纪律）。
    """
    d8 = _d8(d if d is not None else date.today())
    local = local_lookup(d8)
    if local is not None:
        return local, BASIS_LOCAL
    return official_lookup(d8)


def trading_days_between(start, end, *, on_unknown: str = "raise") -> list:
    """`[start, end]` 内**已证明**的交易日（ISO `'YYYY-MM-DD'`，升序）。

    `on_unknown='raise'`（默认）：区间内出现 unknown → 抛 `UnknownTradingDayError`。
      ★为什么不静默跳过：调用方（回补/枚举）会以为拿到的是**完整**交易日序列，
      少几天就是**静默漏日**（本仓一贯纪律：宁可失败也不静默）。
    `on_unknown='skip'`：显式跳过 unknown 日（调用方自证可接受）。
    区间上限 `MAX_RANGE_DAYS` 天，传反（start>end）抛 ValueError。
    """
    d0, d1 = _d8(start), _d8(end)
    if d0 > d1:
        raise ValueError("区间反了：start=%s > end=%s" % (d0, d1))
    end_dt = datetime.strptime(d1, "%Y%m%d")
    n_days = (end_dt - datetime.strptime(d0, "%Y%m%d")).days
    if n_days > MAX_RANGE_DAYS:
        raise ValueError("区间 %d 天超过上限 %d 天（要长区间请分段）" % (n_days, MAX_RANGE_DAYS))

    local = local_rows_between(d0, d1) or {}
    days: list = []
    cur = datetime.strptime(d0, "%Y%m%d")
    while cur <= end_dt:
        days.append(cur.strftime("%Y%m%d"))
        cur += timedelta(days=1)

    off, _src = _known()
    off = dict(off)
    if not offline_locked():
        need = {int(x[:4]) for x in days if x not in local and x not in off}
        if need:
            off.update(_live_rows(need))

    out, unknown = [], []
    for x in days:
        if x in local:
            if local[x]:
                out.append(_iso(x))
        elif x in off:
            if off[x]:
                out.append(_iso(x))
        else:
            unknown.append(_iso(x))
    if unknown and on_unknown != "skip":
        raise UnknownTradingDayError(
            "%d 天无法判定是否交易日（离线日历无该日 + 官方排定表未覆盖）：%s%s"
            % (len(unknown), ", ".join(unknown[:5]), " …" if len(unknown) > 5 else ""))
    return out


def coverage() -> dict:
    """诊断：离线日历 + 官方排定表**离线副本/通道**的覆盖范围（**不联网**，毫秒级）。

    `official_live` 列出本进程已联网取到的年份与行数（`__main__` 会在判完之后再打一次）。
    """
    out = {"db": str(cache_db()), "local": None, "official": None, "official_source": source(),
           "official_live": {str(y): len(r) for y, (r, _ts) in _CACHE["live"].items()}}
    db = cache_db()
    if db.exists():
        try:
            con = connect_ro(db)
            try:
                row = con.execute("SELECT COUNT(*), MIN(date), MAX(date) FROM %s"
                                  % LOCAL_TABLE).fetchone()
                out["local"] = {"rows": row[0], "min": row[1], "max": row[2]}
            finally:
                con.close()
        except Exception:                                                      # noqa: BLE001
            pass
    rows, src = _known()
    if rows:
        ks = sorted(rows)
        out["official"] = {"rows": len(rows), "min": ks[0], "max": ks[-1], "source": src,
                           "trading_days": sum(1 for v in rows.values() if v)}
    return out


def today_cst() -> str:
    """今天的紧凑 `'YYYYMMDD'`（**Asia/Shanghai**，不用系统 UTC 日）。

    ★为什么必须显式固定时区：本仓踩过"跟本机时区走"的坑（`data/incremental_daily_astock.py`
    的 A2 修复）。交易日的"今天"是**上海日历**的今天，与宿主时区无关。
    """
    try:
        from zoneinfo import ZoneInfo                        # noqa: PLC0415
        return datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d")
    except Exception:                                        # noqa: BLE001
        return (datetime.utcnow() + timedelta(hours=8)).strftime("%Y%m%d")


def latest_closed_trade_date(as_of=None) -> str | None:
    """最近一个**已收盘**交易日（ISO `'YYYY-MM-DD'`），**带日期上界**。

    ★★为什么单独抽这个函数（2026-10-04 第十六批 E2）：
      `sector.db::trading_calendar` 的读者过去一律写
      `SELECT MAX(date) ... WHERE is_trading_day=1` 或 `ORDER BY date DESC LIMIT 5`，
      **上界只靠"表里没有未来行"这个隐含假设**。一旦把官方**排定表**（含未来日期）写进同一张表，
      这些查询的 `MAX(date)` 会直接返回**未来日**（Lead 受控复现：写入 2026-10~12 排定日后
      `MAX(date)` = **20261231**，而且**加 `WHERE is_trading_day=1` 也仍然是 20261231**，
      因为未来工作日本来就是 `is_trading_day=1`）⇒ `as_of` 被污染成未来日。
      ⇒ 正确做法：**上界写进 SQL**（`date <= 今天`），不依赖表内数据的隐含假设。
    ★口径：只查**本地已收盘日历**（`trading_calendar`），**不查官方排定表** ——
      "最近已收盘交易日"按定义不可能是未来日，排定表只用于"未来某天是不是交易日"。
    读不到返回 `None`（调用方自行决定回退，**不猜交易日**）。
    """
    up = _d8(as_of) if as_of else today_cst()
    db = cache_db()
    if not db.exists():
        return None
    try:
        con = connect_ro(db)
        try:
            row = con.execute(
                "SELECT MAX(date) FROM %s WHERE is_trading_day=1 AND date<=?" % LOCAL_TABLE,
                (up,)).fetchone()
        finally:
            con.close()
    except Exception:                                        # noqa: BLE001
        return None
    if not row or not row[0]:
        return None
    s = str(row[0]).strip()
    for fmt, cut in (("%Y%m%d", 8), ("%Y-%m-%d", 10)):
        try:
            return datetime.strptime(s[:cut], fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


if __name__ == "__main__":
    import argparse
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                                          # noqa: BLE001
        pass
    ap = argparse.ArgumentParser(description="交易日判定自检（离线日历 + 官方排定表）")
    ap.add_argument("--date", nargs="*", default=None, help="要判的日期（可多个）")
    ap.add_argument("--offline-file", default=None, help="离线官方排定表文件（等价 LWQUANT_OFFICIAL_CALENDAR）")
    ap.add_argument("--range", nargs=2, default=None, metavar=("START", "END"), help="枚举区间内交易日")
    args = ap.parse_args()
    if args.offline_file:
        os.environ[ENV_OFFICIAL_FILE] = args.offline_file
    print("coverage=" + json.dumps(coverage(), ensure_ascii=False))
    probes = args.date or [date.today().isoformat(),
                           "2026-10-01", "2026-10-02", "2026-10-07", "2026-10-08",
                           "2026-12-28", "2026-09-30", "2027-01-04"]
    for d in probes:
        td, basis = is_trading_day(d)
        print("  %s -> is_trading_day=%s basis=%s" % (d, td, basis))
    print("coverage_after=" + json.dumps(coverage(), ensure_ascii=False))
    if args.range:
        try:
            print("trading_days_between(%s, %s) = %s"
                  % (args.range[0], args.range[1], trading_days_between(*args.range)))
        except UnknownTradingDayError as e:
            print("trading_days_between 拒绝（unknown）：%s" % e)
