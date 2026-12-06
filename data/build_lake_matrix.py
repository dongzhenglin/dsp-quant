# -*- coding: utf-8 -*-
"""data/build_lake_matrix.py — 构建「数据湖概览」矩阵（数据页 Tab「数据湖概览」的唯一数据通道）

★为什么单独一个离线构建器（而不是在接口里现算）：
  「数据集 × 交易日」矩阵要逐数据集实查（`COUNT(*)` / `MIN,MAX` / `DISTINCT 日期`），
  其中 `bars.db::daily_bar` 单表 1,755 万行、`minute.db` 整库 51.2 GB —— 放进 HTTP 请求路径
  会拖死 Deck。⇒ 本脚本**离线**把它算成一份 JSON，接口只做「读文件 + 缓存」。
  （AGENTS.md 架构铁律第 6 条：先建数据通道再建 UI。）

输入：
  · `config/data_coverage.yaml`  —— `datasets[] / event_series / live_api` 给取数位置，
    本会话新增的 `display / layers / semantics_vocab / heat_modes / lake_overview` 给展示元数据
  · `data/cache/<db>`            —— 逐数据集实查（只读连接走 `data.ro_connect`）
  · `data/cache/unified.db::asset_inventory` —— 库体积（整库口径）与未实查数据集的兜底水位
  · `data/trade_calendar.py`     —— anchor（最近已收盘交易日）与热力 x 轴

输出：`data/cache/lake_matrix.json`（原子写：先写 .tmp 再 replace）

用法：
  python data/build_lake_matrix.py                 # 默认 400 个交易日窗口
  python data/build_lake_matrix.py --days 90       # 只留 90 个交易日
  python data/build_lake_matrix.py --out <path>    # 指定输出
  python data/build_lake_matrix.py --quiet         # 只写文件、少打印
  python data/build_lake_matrix.py --refresh-counts  # 预热 count_rows: cached 的重表行数（minute 大表）

★口径（引用本文件数字时必须带上）：
  · `anchor` = **最近已收盘交易日**，由 `data/trade_calendar.latest_closed_trade_date()` 派生，
    **不用系统日期**（数据边界第 7 条）。
  · `rows`（行数）= 该数据集 `WHERE <where>` 的实时 `COUNT(*)`；`row_count: skip` 的数据集
    **不实查**，`rows` 为 `null`（页面显示「—」而不是猜一个数）。
  · `size_bytes`（体积）= `unified.db::asset_inventory.size`，是**整库 .db 文件**口径 ——
    同库多数据集（如 `daily_bar` 与 `index_daily` 都在 `bars.db`）**共享同一个数字**，
    不是该数据集的独立占用。页面必须把这一层如实标出来。
  · 热力单元格取值协议见 `config/data_coverage.yaml` 的 `lake_overview.legend`。

临时/一次性脚本，勿被别的模块反向 import（唯一入口是 `deck/live_api.py::live_lake_overview`）。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

CFG = BASE / "config" / "data_coverage.yaml"
CACHE = BASE / "data" / "cache"
DEFAULT_OUT = CACHE / "lake_matrix.json"

DEFAULT_MAX_DAYS = 400
DEFAULT_BUDGET_S = 900.0
# ★ 单个数据集的实查硬顶（秒）。测得的正常耗时是 1~7s/行，但 NAS/磁盘争用会让
#   某一行偶发膨胀上百倍（R347 现场：daily_bar 一次 751s，吃光全局预算，其余 19 行
#   全部"未实查"却被记成 error ⇒ 页面报「存在错误」）。所以每一行必须有独立上限：
#   超时只影响该行自身的逐日明细，不再拖累其他行，也不谎报缺口。
DEFAULT_ROW_CAP_S = 45.0

# ★2026-11-28 R708：重表行数缓存。
#   为什么需要：minute.db::minute_1m 的 COUNT(*) 实测 **224.75s**（51.2 GB / 2.37 亿行，
#   走 idx_minute_1m_tt 覆盖索引也要全索引扫描）。放进每轮构建会让「补下载后自动重建矩阵」
#   从 ~45s 变成 ~5min（用户会以为页面卡死）。所以这类表用 `count_rows: cached`：
#   构建时只读缓存（毫秒级），缓存由 `--refresh-counts` 单独预热；行数随时间增长，
#   所以页面/注记必须带缓存时间，**不冒充实时值**。
COUNT_CACHE = CACHE / "lake_row_counts.json"
_COUNT_MEMO: dict[tuple, int] = {}       # 单轮构建内的 COUNT(*) 复用（同一张表被多行登记）
_COUNT_CACHE: dict | None = None         # 跨轮持久缓存（data/cache/lake_row_counts.json）

# 热力单元格取值（与 config 的 lake_overview.legend 一一对应）
C_OUTSIDE, C_COVERED, C_GAP, C_CADENCE, C_NONE = 0, 1, 2, 3, 4

# 只有这些"每个交易日都该有行"的数据集才逐日实查缺口；
# 其余（月/季/事件/快照）一律按自身节奏判定 —— 否则会把"季度表 90 天没动"
# 误报成 90 个缺口（★本仓纪律：登记/报警只记真缺口，见 R158/R159）。
# ★R703：`snapshot_by_date` = 逐日实查有没有行，但**缺失日画「快照域灰」而不是红缺口**
#   （典型：`index_valuation` 上游 danjuan 只给当日快照，20260121~20260929 的历史无从获取，
#     把它画成红色「缺口」等于每天叫业主去修一个修不了的东西）。
BY_DATE_MODES = ("by_date", "snapshot_by_date")


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _fmt_bytes(n: Any) -> str:
    """字节 → 人话（GB/MB/KB）。原来的注记只按 MB 印，51.2 GB 会写成「51223.4 MB」。"""
    try:
        b = int(n or 0)
    except (TypeError, ValueError):
        return "—"
    if b >= 10 ** 9:
        return f"{b / 10 ** 9:.2f} GB"
    if b >= 10 ** 6:
        return f"{b / 10 ** 6:.1f} MB"
    if b >= 10 ** 3:
        return f"{b / 10 ** 3:.0f} KB"
    return f"{b} B"


def _short_label(s: Any) -> str:
    """载体的短名：配置 label 是「路径（口径说明）」⇒ 注记只留路径，说明放悬停明细。

    ★不这么做的话，同一行注记里 carrier 的完整 label 会出现两次（一次在明细、一次在
      「未计数：…」），再加上括号里的长解释 ⇒ 一屏说明里同一句话重复两遍（用户报障）。
    """
    t = str(s or "").strip()
    for sep in ("（", "("):
        if sep in t:
            return t.split(sep, 1)[0].strip() or t
    return t


def _count_key(db: Any, table: Any, where: Any) -> str:
    return f"{db}::{table}|{where or '1=1'}"


def _load_count_cache(force: bool = False) -> dict:
    global _COUNT_CACHE
    if _COUNT_CACHE is not None and not force:
        return _COUNT_CACHE
    d: dict = {}
    try:
        if COUNT_CACHE.exists():
            raw = json.loads(COUNT_CACHE.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                d = {str(k): v for k, v in raw.items() if isinstance(v, dict)}
    except Exception:                                          # noqa: BLE001  坏缓存按空处理，不中断构建
        d = {}
    _COUNT_CACHE = d
    return d


def _save_count_cache(cache: dict) -> None:
    """原子写缓存：先 .tmp 再 replace（与矩阵同一纪律，读者永远看到完整 JSON）。"""
    try:
        COUNT_CACHE.parent.mkdir(parents=True, exist_ok=True)
        tmp = COUNT_CACHE.with_suffix(COUNT_CACHE.suffix + ".tmp")
        tmp.write_text(json.dumps(cache, ensure_ascii=False, indent=1, sort_keys=True),
                       encoding="utf-8")
        tmp.replace(COUNT_CACHE)
    except Exception:                                          # noqa: BLE001  写不了缓存不该让构建失败
        pass


def _cached_count(db: Any, table: Any, where: Any) -> dict | None:
    return _load_count_cache().get(_count_key(db, table, where))


def _memo_count(con, db: Any, table: Any, where: Any) -> int:
    """COUNT(*) 的单轮复用：`fund_flow` 与 `moneyflow_daily_reg` 登记的是同一张表，
    同一轮构建里只该付一次扫描成本（4.3s），第二次直接命中。"""
    k = (str(db), str(table), str(where or "1=1"))
    if k not in _COUNT_MEMO:
        _COUNT_MEMO[k] = int(con.execute(
            f'SELECT COUNT(*) FROM "{table}" WHERE {where}').fetchone()[0])
    return _COUNT_MEMO[k]


def _min_max(con, table: str, dcol: str, where: str) -> tuple[Any, Any]:
    """MIN/MAX 必须**分两条 SQL** —— 合成 `SELECT MIN(c), MAX(c)` 会退化成全索引扫描。

    ★2026-11-28 R708 实测（minute.db，51.2 GB / 2.37 亿行）：
        SELECT MIN(trade_time), MAX(trade_time)  → 47.19s（EXPLAIN: SCAN ... COVERING INDEX）
        SELECT MIN(trade_time) / SELECT MAX(...)  → 各 0.00s（EXPLAIN: SEARCH ... INDEX）
      合成写法让 SQLite 无法用索引两端 seek ⇒ 这正是配置里「trade_time 无索引、取日期范围
      要 26 GB 全扫」那条旧判断的来源；索引其实早已建好（idx_minute_1m_tt / idx_minute_5m_tt）。
    """
    lo = con.execute(f'SELECT MIN("{dcol}") FROM "{table}" WHERE {where}').fetchone()[0]
    hi = con.execute(f'SELECT MAX("{dcol}") FROM "{table}" WHERE {where}').fetchone()[0]
    return lo, hi



def _load_cfg() -> dict:
    import yaml
    d = yaml.safe_load(CFG.read_text(encoding="utf-8")) or {}
    if not isinstance(d, dict):
        raise RuntimeError(f"{CFG.name} 顶层不是映射：{type(d).__name__}")
    return d


def _iso8(v: Any) -> str | None:
    """任意形态日期 → ISO 'YYYY-MM-DD'；判不出返回 None（**不猜**）。"""
    from data.coverage_audit import norm_date
    d = norm_date(v)
    if len(d) != 8 or not d.isdigit():
        return None
    try:
        return datetime.strptime(d, "%Y%m%d").strftime("%Y-%m-%d")
    except ValueError:
        return None


def _iso_date(x) -> "date":
    """任意日期写法 → datetime.date（解析失败抛 ValueError）"""
    from datetime import date as _date
    from datetime import datetime as _dt
    if isinstance(x, _date):
        return x
    s = str(x or "").strip()
    if len(s) >= 8 and s[:8].isdigit():
        return _dt.strptime(s[:8], "%Y%m%d").date()
    return _dt.strptime(s[:10], "%Y-%m-%d").date()


def _day8(v: Any) -> str | None:
    """ISO 'YYYY-MM-DD' / 'YYYYMMDD' → 紧凑 'YYYYMMDD'。"""
    from data.coverage_audit import norm_date
    d = norm_date(v)
    return d if len(d) == 8 and d.isdigit() else None


# ── 数据集登记解析 ───────────────────────────────────────────────────────────

def _resolve_rows(cfg: dict) -> tuple[list[dict], list[str]]:
    """把 datasets[] / event_series / live_api + display 合成一张逐数据集登记表。

    顺序 = `display` 的书写顺序（= 页面「数据层」表的行序，配置改了页面就跟着变）。
    ★与 datasets[]/event_series/live_api 的 key 必须一一对应：缺 display 或缺登记都记进
    `problems`（由调用方写进输出与日志），不静默跳过。
    取数位置优先级：display.db/table/date_col > datasets[]/event_series。
    """
    reg: dict[str, dict] = {}
    for entry in (cfg.get("datasets") or []):
        if entry.get("key"):
            reg[str(entry["key"])] = dict(entry, _src="datasets")
    ev = cfg.get("event_series")
    if isinstance(ev, dict) and ev.get("key"):
        reg[str(ev["key"])] = dict(ev, _src="event_series")
    for entry in (cfg.get("live_api") or []):
        if entry.get("key"):
            reg[str(entry["key"])] = dict(entry, _src="live_api")

    display = cfg.get("display") or {}
    if not isinstance(display, dict) or not display:
        raise RuntimeError("config/data_coverage.yaml 缺少 display 段（数据湖概览的展示元数据）")

    problems: list[str] = []
    for k in reg:
        if k not in display:
            problems.append(f"数据集 {k!r} 在 datasets/event_series/live_api 里，但 display 里没有 → 该行不会出现在页面上")
    for k in display:
        if k not in reg:
            problems.append(f"display 里的 {k!r} 没有对应的数据集登记（datasets/event_series/live_api 都没有）")

    rows: list[dict] = []
    for key, disp in display.items():
        if not isinstance(disp, dict):
            problems.append(f"display[{key!r}] 不是映射，已跳过")
            continue
        base = reg.get(key) or {}
        row = {
            "key": key,
            "cn": base.get("cn") or key,
            "db": disp.get("db") or base.get("db"),
            "table": disp.get("table") or base.get("table"),
            "date_col": disp.get("date_col") or base.get("date_col"),
            "where": base.get("where") or "1=1",
            "physical_start": _iso8(base.get("physical_start")) or None,
            "note": base.get("note") or "",
            "registry_source": base.get("_src") or "display-only",
            "layer": disp.get("layer"),
            "granularity": disp.get("granularity"),
            "semantics": disp.get("semantics"),
            "cadence_days": disp.get("cadence_days"),
            "heat_mode": disp.get("heat_mode"),
            "row_count": disp.get("row_count") or "auto",
            # ★R708：汇总视图行（如事件序列 = 四张源表的并集）不计入页面「行数」总计，
            #   否则同一批行被算两遍；该行自己的台账行数照常显示。
            "counts_in_total": disp.get("counts_in_total", True) is not False,
            # ★R355：「正常披露延迟」——display 行可覆盖，缺省按 granularity 从 expectation 取
            "report_lag_days": _report_lag_days(disp, key, cfg, problems),
            # ★多载体（可选）：display.<key>.carriers，见本文件「多载体」一节与
            #   config/data_coverage.yaml 的 minute_1m/5m 示例
            "carriers": _norm_carriers(disp.get("carriers") or base.get("carriers")),
        }
        rows.append(row)
    return rows, problems


def _report_lag_days(disp: dict, key: str, cfg: dict, problems: list[str]) -> int:
    """该数据集的「正常披露延迟」（天）：display 覆盖 > expectation.overrides > 按 granularity 默认。

    配置错误不静默：缺 granularity 映射或类型不对都记进 `problems`（构建器会把它印到输出与日志）。
    """
    ex = cfg.get("expectation") or {}
    base = dict(_DEFAULT_REPORT_LAG)
    for kk, vv in (ex.get("report_lag_days") or {}).items():
        try:
            base[str(kk)] = max(0, int(vv or 0))
        except Exception:                                      # noqa: BLE001
            problems.append(f"expectation.report_lag_days[{kk!r}] 不是整数，已忽略")
    g = str(disp.get("granularity") or "")
    if g and g not in base:
        problems.append(f"display[{key!r}].granularity={g!r} 没有对应的 "
                        f"expectation.report_lag_days（按 0 处理）")
    if disp.get("report_lag_days") is not None:
        try:
            return max(0, int(disp.get("report_lag_days") or 0))
        except Exception:                                      # noqa: BLE001
            problems.append(f"display[{key!r}].report_lag_days 不是整数（按 {base.get(g, 0)} 处理）")
    ov = ex.get("overrides") or {}
    if key in ov:
        try:
            return max(0, int(ov[key] or 0))
        except Exception:                                      # noqa: BLE001
            problems.append(f"expectation.overrides[{key!r}] 不是整数（按 {base.get(g, 0)} 处理）")
    return int(base.get(g, 0))


def _check_vocab(rows: list[dict], cfg: dict, problems: list[str]) -> None:
    """取值必须命中词表；未命中记进 problems（不静默取默认值）。"""
    sem = set((cfg.get("semantics_vocab") or {}).keys())
    hm = set((cfg.get("heat_modes") or {}).keys())
    lay = {str(x.get("id")) for x in (cfg.get("layers") or []) if isinstance(x, dict)}
    for r in rows:
        if sem and r["semantics"] not in sem:
            problems.append(f"{r['key']}: semantics={r['semantics']!r} 不在 semantics_vocab {sorted(sem)}")
        if hm and r["heat_mode"] not in hm:
            problems.append(f"{r['key']}: heat_mode={r['heat_mode']!r} 不在 heat_modes {sorted(hm)}")
        if lay and r["layer"] not in lay:
            problems.append(f"{r['key']}: layer={r['layer']!r} 不在 layers {sorted(lay)}")


# ── 交易日轴 ────────────────────────────────────────────────────────────────

def _axis(cal_anchor: str, max_days: int, extra: list[str] | None = None) -> tuple[list[str], str | None]:
    """anchor 往回取 max_days 个交易日（ISO，升序）+ 尾部补齐日。返回 (days, warning)。

    ★`extra` = 交易日历之后、由 `anchor_dataset` 自己的日期**证明**开市的日子（见 `_anchor_boost`）。
      它们必须显式拼在最后，不能丢 —— 否则页面右边缘会比库内真实水位早一天。
    """
    from data.trade_calendar import trading_days_between
    span = int(max_days * 1.6) + 30
    start = (datetime.strptime(cal_anchor, "%Y-%m-%d") - timedelta(days=span)).strftime("%Y-%m-%d")
    warn = None
    try:
        days = trading_days_between(start, cal_anchor, on_unknown="raise")
    except Exception as e:                                     # noqa: BLE001
        # 区间内出现判不出的日子（离线日历无该日 + 官方排定表未覆盖）⇒ 显式降级并留痕
        warn = f"交易日历对 {start}~{cal_anchor} 内有判不出的日子，已按 on_unknown='skip' 降级：{type(e).__name__}"
        days = trading_days_between(start, cal_anchor, on_unknown="skip")
    days = list(days) + [d for d in (extra or []) if d > cal_anchor]
    return days[-max_days:], warn


def _anchor_boost(rows: list[dict], cal_anchor: str, key: str | None) -> tuple[list[str], str | None, str | None]:
    """交易日历之后还有哪些交易日：用 `anchor_dataset` 自己的日期补齐（返回 天数, warning, error）。

    ★为什么需要：`sector.db::trading_calendar` 由日更任务维护，**今天（尚未更新）会比库内行情少一天**；
      只看日历会让"最新交易日"凭空落后一天（2026-10-08 实测：日历 20260930 / bars.db 2026-10-08）。
      有行情 = 当日开市 ⇒ 这是比"猜交易日"强得多的证据；但**必须留痕**（写进 anchor_boost）。
    """
    if not key or str(key).lower() == "none":
        return [], None, None
    row = next((r for r in rows if r["key"] == key), None)
    if not row:
        return [], None, f"anchor_dataset={key!r} 不在登记表里，未做尾部补齐"
    if not (row.get("db") and row.get("table") and row.get("date_col")):
        return [], None, f"anchor_dataset={key!r} 没有 db/table/date_col，未做尾部补齐"
    con = _connect(row["db"])
    if con is None:
        return [], None, f"anchor_dataset={key!r} 的库不存在：data/cache/{row['db']}"
    try:
        dc = row["date_col"]
        fmt = _detect_fmt(con, row["table"], dc)
        lb = _lower_bound(fmt, cal_anchor)
        sql = f'SELECT DISTINCT substr("{dc}",1,10) FROM "{row["table"]}" WHERE {row["where"]}'
        args: tuple = ()
        if lb:
            sql += f' AND "{dc}" >= ?'
            args = (lb,)
        extra = set()
        for (v,) in con.execute(sql, args):
            iso = _iso8(v)
            if iso and iso > cal_anchor:
                extra.add(iso)
        return sorted(extra), None, None
    except Exception as e:                                     # noqa: BLE001
        return [], None, f"anchor_dataset={key!r} 尾部补齐失败：{type(e).__name__}: {str(e)[:120]}"
    finally:
        con.close()


# ── 逐数据集实查 ────────────────────────────────────────────────────────────

def _connect(db: str):
    from data.ro_connect import connect_ro
    p = CACHE / db
    if not p.exists():
        return None
    return connect_ro(p, timeout=30)


def _detect_fmt(con, table: str, dcol: str) -> str:
    """探一次该列的**存储形态**（历史库不统一：'2026-09-30' / '20260930' / '2020-01' / '2026-01'）。

    ★为什么必须先探：热力 x 轴要按日期下界过滤（否则 `bars.db` 3,890 万行全表 DISTINCT 太慢），
      而下界字符串必须与存储形态**同为可词典比较**的形态，否则过滤会静默取到 0 行。
    """
    try:
        row = con.execute(f'SELECT "{dcol}" FROM "{table}" WHERE "{dcol}" IS NOT NULL LIMIT 1').fetchone()
    except Exception:                                          # noqa: BLE001
        return "unknown"
    if not row or row[0] is None:
        return "unknown"
    s = str(row[0]).strip()
    if "-" in s:
        return "iso10" if len(s) >= 10 else "iso7"
    if len(s) >= 8:
        return "compact8"
    if len(s) == 6:
        return "compact6"
    if len(s) == 4:
        return "year4"
    return "unknown"


def _lower_bound(fmt: str, iso_date: str) -> str | None:
    if fmt == "iso10":
        return iso_date
    if fmt == "iso7":
        return iso_date[:7]
    if fmt == "compact8":
        return iso_date.replace("-", "")
    if fmt == "compact6":
        return iso_date[:7].replace("-", "")
    if fmt == "year4":
        return iso_date[:4]
    return None


# ── 多载体（carriers）：一个数据集的真实覆盖常常是**多份物理文件**的并集 ──────
#
# ★为什么要有这段（2026-10-09 实测教训）：`minute_1m/5m` 的近期权威载体**不是**
#   `minute.db`，而是 `data/minute/backfill/{1m,5m}/<YYYYMMDD>.parquet`（写入器
#   data/minute_backfill_astock.py 的 BF_1M/BF_5M；消费者 data/ingest_ths_local_minute.py、
#   data/data_contract.py、factors/opportunities/auction_strength.py 等），再叠加供应商年度
#   zip（data/minute/download/{1m,5m}_price_zip，2020-01-02 起）。只登记 minute.db 会得出
#   「水位 2026-09-16、滞后 22 天、窗口内 10 个红格」的**假缺口**（数据其实到 2026-10-08）。
# ★载体清单写在 config/data_coverage.yaml 的 `display.<key>.carriers`；本文件**不写死任何
#   路径**（架构铁律 2），只按配置列举目录/查表，并集与"哪些没计数"如实上报。

CARRIER_KINDS = ("sqlite", "parquet_dir", "zip_dir")


def _rel(p) -> str:
    """路径相对仓根（给页面显示用；失败就原样）。"""
    try:
        return str(Path(p).resolve().relative_to(BASE)).replace("\\", "/")
    except Exception:                                          # noqa: BLE001
        return str(p)


def _norm_carriers(raw) -> list[dict]:
    """carriers 段规范化（单个映射也接受）。"""
    if not raw:
        return []
    if isinstance(raw, dict):
        raw = [raw]
    return [dict(c) for c in raw if isinstance(c, dict)]


def _check_carriers(rows: list[dict], problems: list[str]) -> None:
    """载体形状校验：不合法就**丢掉该载体并记进 problems**（绝不按猜测取数）。"""
    for r in rows:
        keep: list[dict] = []
        for i, c in enumerate(r.get("carriers") or []):
            tag = f"{r['key']}.carriers[{i}]"
            kind = str(c.get("kind") or "")
            if kind not in CARRIER_KINDS:
                problems.append(f"{tag}: kind={kind!r} 不在 {list(CARRIER_KINDS)}（该载体已忽略）")
                continue
            if kind == "sqlite" and not (c.get("db") and c.get("table") and c.get("date_col")):
                problems.append(f"{tag}: sqlite 载体必须有 db/table/date_col（该载体已忽略）")
                continue
            if kind in ("parquet_dir", "zip_dir") and not c.get("dir"):
                problems.append(f"{tag}: {kind} 载体必须有 dir（该载体已忽略）")
                continue
            keep.append(c)
        r["carriers"] = keep


def _parquet_dir_stat(d: Path, count_rows: bool) -> dict:
    """散 parquet 目录（文件名 = `YYYYMMDD.parquet`）：日期集 / 字节 / 行数。

    ★行数走 **pyarrow 页脚**（`ParquetFile(p).metadata.num_rows`）——只读 footer、不解码数据体，
      182 个文件约 1.5s（2026-10-09 实测），比逐日 COUNT(*) 便宜几个数量级。
    """
    res = {"kind": "parquet_dir", "files": 0, "bytes": 0, "first": None, "last": None,
           "present": set(), "rows": None, "row_state": "skip", "rows_source": None, "error": None}
    if not d.exists():
        res.update({"error": f"目录不存在：{_rel(d)}", "row_state": "error"})
        return res
    files = sorted(p for p in d.glob("*.parquet") if p.is_file())
    res["files"] = len(files)
    res["bytes"] = sum(p.stat().st_size for p in files)
    for p in files:
        day = _day8(p.stem)
        if day:
            res["present"].add(day)
    days = sorted(res["present"])
    res["first"], res["last"] = (days[0], days[-1]) if days else (None, None)
    if count_rows and files:
        try:
            import pyarrow.parquet as pq
            total = 0
            for p in files:
                total += int(pq.ParquetFile(p).metadata.num_rows)
            res.update({"rows": total, "row_state": "ok",
                        "rows_source": f"{len(files)} 个 .parquet 的页脚 metadata.num_rows 求和"})
        except Exception as e:                                 # noqa: BLE001
            res.update({"error": f"parquet 页脚计数失败：{type(e).__name__}: {str(e)[:120]}",
                        "row_state": "error"})
    elif count_rows:
        res["rows_source"] = "目录里没有 .parquet 文件"
    return res


def _zip_dir_stat(d: Path, count_rows: bool) -> dict:
    """供应商年度 zip：成员名 = `<YYYYMMDD>.parquet`（**不解压**，只列目录）。"""
    res = {"kind": "zip_dir", "files": 0, "bytes": 0, "first": None, "last": None,
           "present": set(), "rows": None, "row_state": "skip", "rows_source": None, "error": None}
    if not d.exists():
        res.update({"error": f"目录不存在：{_rel(d)}", "row_state": "error"})
        return res
    zips = sorted(p for p in d.glob("*.zip") if p.is_file())
    res["files"] = len(zips)
    res["bytes"] = sum(p.stat().st_size for p in zips)
    try:
        import zipfile
        for zp in zips:
            with zipfile.ZipFile(zp) as z:
                for n in z.namelist():
                    if n.endswith(".parquet"):
                        day = _day8(n[:-8])
                        if day:
                            res["present"].add(day)
    except Exception as e:                                     # noqa: BLE001
        res.update({"error": f"zip 目录列举失败：{type(e).__name__}: {str(e)[:120]}",
                    "row_state": "error"})
    days = sorted(res["present"])
    res["first"], res["last"] = (days[0], days[-1]) if days else (None, None)
    if count_rows:
        # 诚实留空：zip 成员读页脚要先全量解压（年度包级别），成本不可接受 ⇒ 不估算、不冒充
        res["rows_source"] = "zip 内成员未计数（读 .parquet 页脚需先全量解压，成本过高）"
    else:
        # ★R708：即使配置明确不计数，也要把**原因**带出去（旧实现只在 count_rows=true 时写
        #   rows_source ⇒ 页面只剩「按设计」三个字，用户看不到"为什么不计数"）。
        res["rows_source"] = "zip 内成员未计数（读 .parquet 页脚需先全量解压，成本过高；按设计跳过）"
    return res


def _sqlite_stat(c: dict, row: dict, days: list[str], need_days: bool,
                 budget_s: float = 20.0) -> dict:
    """单个 sqlite 载体：行数 / 日期范围 /（可选）逐日 present / **整库**文件字节。

    ★单载体查询有**时间上限**（`budget_s`，由 `_probe_carriers` 传入）：COUNT(*) 对大表是
      全索引扫描（minute_1m 2.37 亿行实测 224.75s），所以这类表配 `count_rows: cached`
      只读预热缓存；MIN/MAX 在索引就绪时是 0.0s（见 `_min_max`，必须拆成两条 SQL）。
      到点用 sqlite3 的 progress handler 中断，把「这个载体我没算出来」如实上报成 error，
      **绝不猜数字**。
    """
    res = {"kind": "sqlite", "files": 0, "bytes": 0, "first": None, "last": None,
           "present": set(), "rows": None, "row_state": "skip", "rows_source": None,
           "error": None, "no_dates": False}
    db, table = str(c.get("db") or ""), str(c.get("table") or "")
    dcol = str(c.get("date_col") or "")
    where = str(c.get("where") or row.get("where") or "1=1")
    p = CACHE / db
    if p.exists():
        # ★整库 .db 字节：SQLite 库内无法诚实拆分到表 ⇒ 同库多数据集共享同一数字（页面口径里写明）
        res["files"] = 1
        res["bytes"] = int(p.stat().st_size)
    con = _connect(db)
    if con is None:
        res.update({"error": f"库不存在：data/cache/{db}", "row_state": "error"})
        return res
    t_lim = time.time() + max(1.0, float(budget_s))
    try:
        con.set_progress_handler(lambda: 1 if time.time() > t_lim else 0, 20000)
    except Exception:                                          # noqa: BLE001  旧版 sqlite3 无此 API 也不致命
        pass
    try:
        expr = c.get("rows_expr")
        cr = c.get("count_rows", True)
        if expr is not None:                                   # 汇总/索引表：行数用配置的 SQL 表达式
            v = con.execute(f'SELECT {expr} FROM "{table}" WHERE {where}').fetchone()
            res["rows"] = int(v[0]) if (v and v[0] is not None) else 0
            res["row_state"] = "ok"
            res["rows_source"] = f"SQL 表达式 {expr}（配置 rows_expr）"
        elif cr == "cached":
            # ★R708：重表只读预热缓存；缓存缺失时如实留空并给可执行命令，不偷偷跑 4 分钟。
            ent = _cached_count(db, table, where)
            if ent is not None:
                res["rows"] = int(ent.get("rows") or 0)
                res["row_state"] = "ok"
                _ts = str(ent.get("ts") or "")[:16].replace("T", " ")
                res["rows_source"] = (f"COUNT(*) 缓存（{_ts} 实测"
                                      f"{'，' + str(ent['elapsed_s']) + 's' if ent.get('elapsed_s') else ''}）")
            else:
                res["rows_source"] = ("未计数（该表 COUNT(*) 需数分钟：先运行 "
                                      "python data/build_lake_matrix.py --refresh-counts 预热缓存）")
        elif cr is not False:
            res["rows"] = _memo_count(con, db, table, where)
            res["row_state"] = "ok"
            res["rows_source"] = "COUNT(*)"
        if c.get("dates", True) is False:                       # 该载体没有可用的日期语义（只计数）
            res["no_dates"] = True
            return res
        lo, hi = _min_max(con, table, dcol, where)
        d0, d1 = _iso8(lo), _iso8(hi)
        res["first"], res["last"] = d0, d1
        if d0:
            res["present"].add(_day8(d0))
        if d1:
            res["present"].add(_day8(d1))
        if need_days:
            fmt = _detect_fmt(con, table, dcol)
            lb = _lower_bound(fmt, days[0]) if days else None
            sql = f'SELECT DISTINCT substr("{dcol}",1,10) FROM "{table}" WHERE {where}'
            args: tuple = ()
            if lb:
                sql += f' AND "{dcol}" >= ?'
                args = (lb,)
            for (v,) in con.execute(sql, args):
                d8 = _day8(v)
                if d8:
                    res["present"].add(d8)
        return res
    except Exception as e:                                     # noqa: BLE001
        msg = str(e)
        if "interrupt" in msg.lower():
            msg = (f"查询超过单载体上限 {float(budget_s):.0f}s 已中断（该列可能没有索引 ⇒ MIN/MAX 是全表/全索引扫描；"
                   f"请给该载体设 dates: false 只计体积，或在该库上建索引）")
        res.update({"error": f"{type(e).__name__}: {msg[:200]}", "row_state": "error"})
        return res
    finally:
        con.close()


def _blank_probe() -> dict:
    return {"rows": None, "row_count_state": "skipped", "coverage_start": None, "coverage_end": None,
            "watermark": None, "watermark_source": None, "cells": [], "status": "skipped",
            "lag_days": None, "gap_from": None, "error": None, "probe_ms": None,
            "probe_state": "not_probed"}


def _carrier_note(r: dict, shared_db: dict[str, list[str]] | None = None) -> str:
    """一条**不重复**的多载体说明（页面 hero 注记用）。

    旧版注记把每个载体的完整 label 印两遍（正文明细一遍、「未计数：…」再列一遍），
    minute 行一条就近千字；同时把「26 GB」这种会过期的硬编码数字写进 label。
    现在：每个载体只出现一次（短名 + 体积 + 行数 + 日期），未计数只给数量与原因。
    """
    cs = [c for c in (r.get("carriers_detail") or []) if isinstance(c, dict)]
    parts: list[str] = []
    for c in cs:
        kind = str(c.get("kind") or "")
        name = _short_label(c.get("label")) or str(c.get("path") or kind)
        seg = name
        files = int(c.get("files") or 0)
        if files > 1:
            seg += f" {files} 个文件"
        if c.get("bytes"):
            seg += f" {_fmt_bytes(c['bytes'])}"
        if kind == "sqlite":
            dbf = Path(str(c.get("path") or "")).name
            others = [k for k in (shared_db or {}).get(dbf, []) if k != r.get("key")]
            if others:
                seg += f"（整库，与 {'、'.join(others)} 共用，只算一次）"
            else:
                seg += "（整库）"
        seg += "："
        if c.get("rows") is not None:
            seg += f"{int(c['rows']):,} 行"
            _src = str(c.get("rows_source") or "")
            if _src.startswith("COUNT(*) 缓存"):
                seg += "（缓存值）"
        else:
            _src = str(c.get("rows_source") or "")
            if "解压" in _src:
                seg += "行数未计数（需全量解压）"
            elif "refresh-counts" in _src:
                seg += "行数未计数（待预热缓存）"
            elif c.get("row_state") == "error":
                seg += "计数失败"
            else:
                seg += "行数未计数（按设计）"
        if c.get("first") or c.get("last"):
            seg += f"，{c.get('first')}~{c.get('last')}"
        if c.get("error"):
            seg += f"，★{c['error']}"
        parts.append(seg)

    note = f"{r.get('cn')}（{r.get('key')}）= {len(cs)} 个载体并集：" + "；".join(parts)
    n_unc = sum(1 for c in cs if c.get("rows") is None)
    st = str(r.get("row_count_state") or "")
    if st == "partial":
        note += (f"。行数 ≈ {int(r.get('rows') or 0):,} = 可计数载体之和"
                 f"（{len(cs) - n_unc}/{len(cs)} 个载体可计数）")
    elif st in ("skipped", "error"):
        note += f"。行数留空（{len(cs)} 个载体均未计数，不估算）"
    elif st == "ok":
        note += f"。行数 {int(r.get('rows') or 0):,}（{len(cs)} 个载体全部可计数）"
    if r.get("counts_in_total", True) is False:
        note += "。★汇总视图：源表已在各自行计数，本行不重复计入页面「行数」总计"
    if r.get("heat_mode") == "none":
        note += "。按设计不参与热力"
    return note


def _probe_carriers(row: dict, days: list[str], anchor_iso: str, budget_left: float,
                    row_cap_s: float = DEFAULT_ROW_CAP_S) -> dict:
    """多载体并集：水位/覆盖 = 各载体日期范围的并集；行数 = 可计数载体之和（其余如实标注）。"""
    out = _blank_probe()
    t0 = time.time()
    mode = row.get("heat_mode")
    need_days = mode in BY_DATE_MODES
    stats: list[dict] = []
    # ★单载体查询预算 = min(本数据集硬顶 row_cap_s, 全局剩余预算)，保底 3s。
    # ★2026-10-15 R347：这里原来**写死 20.0s** —— 于是单载体有一个比 row_cap_s 更紧的
    #   暗顶，配置里的旋钮调不动它。实测后果：fund_flow 的载体
    #   moneyflow.db::moneyflow_daily（日期列无索引，MIN/MAX 是全表扫描）热态 6.2s 能过，
    #   一旦 NAS 争用就顶破 20s ⇒ **整行**退化成「未实查」，水位/行数一起丢。
    #   既然 row_cap_s 才是配置里的那个旋钮（默认 45s），单载体就不该再有一个更紧的暗顶。
    per_q = min(max(3.0, float(row_cap_s)),
                max(3.0, float(budget_left or 0.0) or float(row_cap_s)))
    for c in row.get("carriers") or []:
        kind = str(c.get("kind"))
        if kind == "sqlite":
            s = _sqlite_stat(c, row, days, need_days, per_q)
        elif kind == "parquet_dir":
            s = _parquet_dir_stat(BASE / str(c["dir"]), c.get("count_rows", True) is not False)
        else:
            s = _zip_dir_stat(BASE / str(c["dir"]), c.get("count_rows", True) is not False)
        s["label"] = str(c.get("label") or c.get("dir") or c.get("db") or kind)
        s["path"] = (f"cache/{c['db']}" if kind == "sqlite" else str(c.get("dir")))
        stats.append(s)

    firsts = [s["first"] for s in stats if s.get("first")]
    lasts = [s["last"] for s in stats if s.get("last")]
    present: set = set()
    for s in stats:
        present |= set(s.get("present") or ())
    counted = [s for s in stats if s["row_state"] == "ok"]
    uncounted = [s for s in stats if s["row_state"] != "ok"]
    out["rows"] = sum(int(s["rows"]) for s in counted) if counted else None
    if not counted:
        out["row_count_state"] = "skipped"
    elif uncounted:
        out["row_count_state"] = "partial"
        why: list[str] = []
        for s in uncounted:
            if s["row_state"] == "skip":
                why.append(f"{_short_label(s['label'])}：{s['rows_source'] or '未计数'}")
            else:
                why.append(f"{_short_label(s['label'])}：计数失败（{s['error']}）")
        out["rows_partial_note"] = "；".join(why)
    else:
        out["row_count_state"] = "ok"
    out["carriers_detail"] = [{"kind": s["kind"], "label": s["label"], "path": s["path"],
                               "files": s["files"], "bytes": s["bytes"], "rows": s["rows"],
                               "rows_source": s["rows_source"], "row_state": s["row_state"],
                               "first": _iso8(s.get("first")), "last": _iso8(s.get("last")),
                               "error": s["error"]}
                              for s in stats]
    out["db_bytes"] = sum(int(s["bytes"] or 0) for s in stats) or None
    out["db_bytes_source"] = ("carriers：各载体文件字节之和"
                              "（sqlite 载体是整库 .db 口径，同库多数据集会共享同一数字）")
    out["carrier_count"] = len(stats)
    errs = [f"{s['label']}：{s['error']}" for s in stats if s["error"]]
    if errs:
        out["error"] = "；".join(errs)[:300]
    out["probe_state"] = "ok" if not errs else ("failed" if not lasts else "partial")
    # ★各载体内部的日期格式不一致（sqlite 走 `_iso8` → 'YYYY-MM-DD'，parquet/zip 文件名走
    #   `_day8` → 'YYYYMMDD'）⇒ 合并前统一成 ISO10，否则下面的 lag 计算会 ValueError（2026-10-09 实测踩到）。
    out["coverage_start"] = _iso8(min(firsts)) if firsts else (row.get("physical_start") or None)
    out["coverage_end"] = _iso8(max(lasts)) if lasts else None
    out["watermark"] = out["coverage_end"]
    if lasts:
        out["watermark_source"] = "carriers:" + "+".join(sorted({str(s["kind"]) for s in stats}))
    if out["watermark"]:
        out["lag_days"] = (datetime.strptime(anchor_iso, "%Y-%m-%d")
                           - datetime.strptime(out["watermark"], "%Y-%m-%d")).days
    out["present_days"] = len(present) if need_days else None
    dates_failed = [s for s in stats if s["error"]]
    if mode in BY_DATE_MODES and dates_failed:
        # ★有载体没取到逐日明细 ⇒ present 集合是不完整的，逐日比对会造出假缺口
        #   （本仓纪律：只记真缺口，见 R158/R159）⇒ 退回包络估算并如实标注来源。
        out["cells"] = _envelope(row, days, out["coverage_start"], out["watermark"], anchor_iso)
        out["cells_source"] = ("包络估算（" + "、".join(str(s["label"]) for s in dates_failed[:3])
                               + " 未取到逐日明细）")
    elif mode in BY_DATE_MODES:
        start8 = _day8(out["coverage_start"])
        # ★2026-11-26：披露延迟（report_lag_days）之内的「水位之后」日期画**节奏灰**，不画红缺口。
        #   典型：两融 T 日数据 T+1 上午才披露（margin_market report_lag_days=1）——旧逻辑把
        #   "今天的两融"恒画成红格。判定只放宽「水位之后且在 lag 天内」：
        #   若上游一直不补，次日水位被更新的日期推走 ⇒ 旧日期落到 <= 水位 一侧，照样判红（不掩埋）。
        wm8 = _day8(out.get("watermark"))
        lag_cell = max(0, int(row.get("report_lag_days") or 0))
        anchor_d = _iso_date(anchor_iso)

        snap_by_date = mode == "snapshot_by_date"
        _snap_missing = {"n": 0}

        def _cell(d):
            d8 = _day8(d) or ""
            if start8 and d8 < start8:
                return C_OUTSIDE
            if d8 in present:
                return C_COVERED
            if snap_by_date:
                # ★R703：快照域 —— 缺失只代表「漏采且不可回补」，不是可修的缺口 ⇒ 灰
                _snap_missing["n"] += 1
                return C_CADENCE
            if lag_cell and wm8 and d8 > wm8:
                try:
                    if (anchor_d - _iso_date(d)).days <= lag_cell:
                        return C_CADENCE
                except Exception:                             # noqa: BLE001
                    pass
            return C_GAP

        out["cells"] = [_cell(d) for d in days]
        out["cells_source"] = "逐日实查（载体并集）"
        if snap_by_date and _snap_missing["n"]:
            _reg_note = (f"★快照域：窗口内 {_snap_missing['n']} 个交易日无行 —— 上游只给当日快照，"
                         f"这些日子不可回补（数据边界第 7 条）；按 snapshot_by_date 画灰，不计入「缺口」。")
            out["note"] = ((out.get("note") + "；") if out.get("note") else "") + _reg_note
    else:
        out["cells"] = _envelope(row, days, out["coverage_start"], out["watermark"], anchor_iso)
        out["cells_source"] = "包络（按数据集自身节奏）"
    if out["rows"] == 0:
        out["status"] = "empty"
    else:
        _settle_row(out, row, anchor_iso, int(row.get("cadence_days") or 0))
    if errs and not lasts and out["status"] in ("skipped", "empty", None):
        # 载体查询失败又没拿到任何水位 ⇒ 这是"本次没测到"，不是"这个数据集是空的"
        out["status"] = "unknown"
        out["probe_state"] = "failed"
    out["probe_ms"] = int((time.time() - t0) * 1000)
    return out


def _probe(row: dict, days: list[str], anchor_iso: str, budget_left: float,
           row_cap_s: float = DEFAULT_ROW_CAP_S) -> dict:
    """实查一个数据集：行数 / 覆盖起止 / 水位 / 热力单元格。

    ★每个数据集都有自己的查询硬顶 `row_cap_s`（progress_handler 到点即中断）：
      一行卡住只损失它自己的逐日明细，既不吃光全局预算把其余行判成"错误"，
      也不会因为"没测到"就谎报缺口（见 `_settle` / `_envelope` 的降级口径）。
    """
    out = _blank_probe()
    if row.get("carriers"):
        # 多载体并集（如 minute_1m = minute.db ∪ 回填库 ∪ 供应商 zip）——见 `_probe_carriers`
        return _probe_carriers(row, days, anchor_iso, budget_left, row_cap_s)
    # ★2026-11-26：`row_count: skip` 只表示「不要算 COUNT(*)」（十几 M 行的表会吃满 row_cap），
    #   不再把整行短路成 skipped —— 否则水位/逐日缺口全都不查，页面只能画一片灰。
    skip_count = row.get("row_count") == "skip"
    if not row.get("db") or not row.get("table") or not row.get("date_col"):
        out["error"] = "登记表没有 db/table/date_col（该行不实查）"
        out["row_count_state"] = "na"
        return out
    t0 = time.time()
    cap = max(3.0, min(float(budget_left or 0.0) or float(row_cap_s), float(row_cap_s)))
    t_lim = t0 + cap
    con = _connect(row["db"])
    if con is None:
        out.update({"status": "missing", "error": f"库不存在: data/cache/{row['db']}",
                    "row_count_state": "na", "probe_state": "failed"})
        return out
    try:
        con.set_progress_handler(lambda: 1 if time.time() > t_lim else 0, 20000)
    except Exception:                                          # noqa: BLE001
        pass                                                   # 老 SQLite 不支持也不影响正确性
    try:
        t, dc, wh = row["table"], row["date_col"], row["where"]
        if skip_count:
            out["row_count_state"] = "skipped"
        else:
            out["rows"] = _memo_count(con, row["db"], t, wh)
            out["row_count_state"] = "ok"
        out["probe_state"] = "ok"
        lo, hi = _min_max(con, t, dc, wh)
        out["coverage_start"] = _iso8(lo) or row.get("physical_start")
        out["coverage_end"] = _iso8(hi)
        out["watermark"] = out["coverage_end"]
        out["watermark_source"] = "table_max"
        mode = row.get("heat_mode")
        cadence = int(row.get("cadence_days") or 0)
        if out["watermark"]:
            out["lag_days"] = (datetime.strptime(anchor_iso, "%Y-%m-%d")
                               - datetime.strptime(out["watermark"], "%Y-%m-%d")).days
        if out["rows"] == 0:
            out["status"] = "empty"
        elif mode in BY_DATE_MODES:
            if time.time() > t_lim:
                # 该行自己的硬顶已到：逐日明细不再查。水位是本表 MIN/MAX 的实测值，
                # 所以状态照真实水位判定 —— 不记 error、不谎报缺口，只标注"未逐日校验"。
                out["probe_state"] = "partial"
                out["cells_source"] = f"包络估算（实查超过单数据集上限 {cap:.0f}s，未逐日校验）"
                out["error"] = (f"逐日明细未取：单数据集实查超过 {cap:.0f}s 上限"
                                f"（NAS 争用或该列无索引）——状态按本表水位判定")
                out["cells"] = _envelope(row, days, out["coverage_start"], out["watermark"],
                                         anchor_iso)
                _settle_row(out, row, anchor_iso, cadence)
                return out
            fmt = _detect_fmt(con, t, dc)
            lb = _lower_bound(fmt, days[0]) if days else None
            sql = f'SELECT DISTINCT substr("{dc}",1,10) FROM "{t}" WHERE {wh}'
            args: tuple = ()
            if lb:
                sql += f' AND "{dc}" >= ?'
                args = (lb,)
            present = set()
            for (v,) in con.execute(sql, args):
                d8 = _day8(v)
                if d8:
                    present.add(d8)
            out["present_days"] = len(present)
            start8 = _day8(out["coverage_start"])
            lag = out["lag_days"] if out["lag_days"] is not None else 0
            cells = []
            snap_missing = 0
            wm8 = _day8(out.get("watermark"))
            lag_cell = max(0, int(row.get("report_lag_days") or 0))
            anchor_d = _iso_date(anchor_iso)
            for day in days:
                d8 = _day8(day)
                if start8 and d8 and d8 < start8:
                    cells.append(C_OUTSIDE)
                elif d8 in present:
                    cells.append(C_COVERED)
                elif row.get("heat_mode") == "snapshot_by_date":
                    # ★R703：快照域 —— 缺失只代表「漏采且上游无历史、不可回补」⇒ 灰，不画红
                    cells.append(C_CADENCE)
                    snap_missing += 1
                elif lag_cell and wm8 and d8 and d8 > wm8:
                    # ★披露延迟内（如两融 T+1）→ 节奏灰，不画红；水位被推走后自动恢复判红
                    try:
                        if (anchor_d - _iso_date(day)).days <= lag_cell:
                            cells.append(C_CADENCE)
                            continue
                    except Exception:                     # noqa: BLE001
                        pass
                    cells.append(C_GAP)
                else:
                    cells.append(C_GAP)
            out["cells"] = cells
            out["cells_source"] = "逐日实查"
            if snap_missing:
                _n = (f"★快照域：窗口内 {snap_missing} 个交易日无行 —— 上游只给当日快照，"
                      f"这些日子不可回补（数据边界第 7 条）；按 snapshot_by_date 画灰，不计入「缺口」。")
                out["note"] = ((out.get("note") + "；") if out.get("note") else "") + _n
            _settle_row(out, row, anchor_iso, cadence)
        else:
            # cadence / snapshot / none：不逐日实查（月/季/事件表逐日比对只会造假缺口），
            # 按「覆盖区间内 = 有覆盖、水位之后 = 视其自身节奏而定」画包络。
            out["cells"] = _envelope(row, days, out["coverage_start"], out["watermark"], anchor_iso)
            out["cells_source"] = "包络（按数据集自身节奏）"
            _settle_row(out, row, anchor_iso, cadence)
        return out
    except Exception as e:                                     # noqa: BLE001
        msg = str(e)
        if "interrupt" in msg.lower():
            # 到点被 progress_handler 中断 ⇒ 本次没查完。必须区分两种情形：
            #   ① 已拿到本表水位（MIN/MAX 成功）⇒ 状态照真数据判定，只标注逐日明细缺失；
            #   ② 什么都没测到 ⇒ status=unknown（页面灰点、不计"需处理"），绝不报成 error。
            out["probe_state"] = "timeout"
            mode = row.get("heat_mode")
            cadence = int(row.get("cadence_days") or 0)
            if out.get("watermark"):
                out["cells_source"] = f"包络估算（实查被中断，单数据集上限 {cap:.0f}s，未逐日校验）"
                out["error"] = (f"实查超过单数据集上限 {cap:.0f}s 被中断（NAS 争用或该列无索引）"
                                f"——状态按本表水位判定")
                if out.get("rows") == 0:
                    out["status"] = "empty"
                else:
                    out["cells"] = _envelope(row, days, out.get("coverage_start"),
                                             out.get("watermark"), anchor_iso)
                    _settle_row(out, row, anchor_iso, cadence)
            else:
                out.update({"status": "unknown",
                            "error": (f"实查超过单数据集上限 {cap:.0f}s 被中断"
                                      f"（NAS 争用或该列无索引）——本次未测到，不代表数据缺失")})
        else:
            out.update({"status": "error", "error": f"{type(e).__name__}: {msg[:160]}",
                        "row_count_state": "error"})
        return out
    finally:
        out["probe_ms"] = int((time.time() - t0) * 1000)
        con.close()


# ── ★R355：低频数据集的「正常披露延迟」 ─────────────────────────────────────
# 为什么需要：旧 `_settle` 只认「水位 == anchor（最近已收盘交易日）」为 fresh —— 而季报的
#   `cadence_days` 是 130 天、正常披露延迟本来就有 1~4 个月 ⇒ `quality` / `finance_report` /
#   `gdhs` 这些行**永远**显示「滞后」，用户点多少轮「一键补下载」都看不到状态变化
#   （数据其实已经到位：实测 quality 补下载后水位 2026-06-30 → 2026-09-30，状态仍是 lag）。
#   现判据：水位 >= 「已到期应披露的最后一个期次边界」 ⇒ fresh。
#   `report_lag_days` = 该粒度数据在期次结束后多久**要求**已披露（见 config/data_coverage.yaml
#   的 `expectation.report_lag_days`，可用 display.<key>.report_lag_days 或 overrides 覆盖）。
_DEFAULT_REPORT_LAG = {"季": 45, "月": 20, "日": 0, "分钟": 0, "事件": 0, "静态": 0}

# 月份/季度边界只做纯日期运算，不引入 pandas/relativedelta（构建器要保持"离线、零重依赖"）
_MONTH_DAYS = (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)
_QUARTER_ENDS = ((3, 31), (6, 30), (9, 30), (12, 31))


def _month_end(year: int, month: int) -> date:
    """该月的最后一天（不依赖 calendar 模块，闰年按 2 月 29 处理）。"""
    leap = (year % 4 == 0 and year % 100 != 0) or (year % 400 == 0)
    day = 29 if (month == 2 and leap) else _MONTH_DAYS[month - 1]
    return date(year, month, day)


def _expected_boundary(anchor: date, granularity: str, report_lag_days: int) -> date:
    """anchor 这个时点上「已到期应披露」的最后一个期次边界（日/分钟/事件/静态 = anchor 本身）。

    例：anchor=2026-10-16、粒度=季、report_lag_days=45 ⇒ 2026-09-30（+45=11-14 > anchor）不要求，
        已到期的最后一期是 **2026-06-30** ⇒ allowed_lag = 108 天。
    """
    g = str(granularity or "")
    lag = max(0, int(report_lag_days or 0))
    if g == "月":
        y, m = anchor.year, anchor.month
        for _ in range(0, 25):
            end = _month_end(y, m)
            if end + timedelta(days=lag) <= anchor:
                return end
            m -= 1
            if m == 0:
                y, m = y - 1, 12
        return date(anchor.year - 2, 12, 31)
    if g == "季":
        for k in range(0, 9):
            yy = anchor.year - (k // 4)
            mm, dd = _QUARTER_ENDS[3 - (k % 4)]
            end = date(yy, mm, dd)
            if end + timedelta(days=lag) <= anchor:
                return end
        return date(anchor.year - 2, 12, 31)
    return anchor


def _expect_of(row: dict, anchor_iso: str) -> dict:
    """该行在 anchor 时点的期望水位 / 允许滞后（判定口径随行下发，页面据此解释「为什么算正常」）。"""
    g = str(row.get("granularity") or "")
    lag = max(0, int(row.get("report_lag_days") or 0))
    out = {"granularity": g or None, "report_lag_days": lag,
           "expected_watermark": None, "allowed_lag_days": 0}
    try:
        a = datetime.strptime(str(anchor_iso or "")[:10], "%Y-%m-%d").date()
    except Exception:                                          # noqa: BLE001
        return out
    b = _expected_boundary(a, g, lag)
    if b:
        out["expected_watermark"] = b.isoformat()
        out["allowed_lag_days"] = max(0, (a - b).days)
    return out


def _settle_row(out: dict, row: dict, anchor_iso: str, cadence_days: int) -> None:
    """按「期望水位」判定状态 —— 全仓唯一的判定入口（所有原 `_settle` 调用点都改走这里）。"""
    exp = _expect_of(row, anchor_iso)
    lag = out.get("lag_days")
    _settle(out, cadence_days, lag if lag is not None else 0,
            int(exp.get("allowed_lag_days") or 0), exp)


def _envelope(row: dict, days: list[str], start_iso: str | None, wm_iso: str | None,
              anchor_iso: str) -> list[int]:
    """非逐日实查数据集的包络：区间内=1、水位之后按自身节奏判定、区间外=0、不参与=4。"""
    mode = row.get("heat_mode")
    if mode == "none":
        return [C_NONE] * len(days)
    start8, wm8 = _day8(start_iso), _day8(wm_iso)
    cadence = int(row.get("cadence_days") or 0)
    anchor8 = _day8(anchor_iso)
    lag_days = 0
    if wm8 and anchor8:
        lag_days = (datetime.strptime(anchor8, "%Y%m%d") - datetime.strptime(wm8, "%Y%m%d")).days
    # 水位之后是否仍属"正常空档"：滞后未超「已到期披露期次 + 自身节奏」⇒ 空档（3），超了 ⇒ 真滞后（2）
    # ★R355：叠加 allowed_lag（正常披露延迟）—— 否则季报行的水位之后会被画成真缺口红格。
    allowed = 0
    try:
        allowed = int(_expect_of(row, anchor_iso).get("allowed_lag_days") or 0)
    except Exception:                                          # noqa: BLE001
        allowed = 0
    tail_is_cadence = lag_days <= allowed + cadence
    cells = []
    for day in days:
        d8 = _day8(day) or ""
        if start8 and d8 < start8:
            cells.append(C_OUTSIDE)
        elif mode in ("snapshot", "snapshot_by_date"):
            cells.append(C_COVERED if (wm8 and d8 == wm8) else C_CADENCE)
        elif wm8 and d8 > wm8:
            cells.append(C_CADENCE if tail_is_cadence else C_GAP)
        else:
            cells.append(C_COVERED)
    return cells


def _settle(out: dict, cadence_days: int, lag_days: int, allowed_lag: int = 0,
            expect: dict | None = None) -> None:
    """由水位差与自身节奏定状态：fresh（已到期披露期次要的都有了）/ lag（节奏内）/ stale（超节奏）。

    ★R355：新增 `allowed_lag` —— 该数据集在 anchor 时点**已到期应披露**的期次边界到 anchor 的天数。
      季报的 `cadence_days` 是 130 天，而正常披露延迟就有 1~4 个月；旧判据（水位必须 == anchor 才
      fresh）让**所有季报永远 lag**，用户「一键补下载多轮」看不到任何状态变化。现判据：
        水位 >= 已到期期次   ⇒ fresh（数据到位）
        只在 cadence 内落后   ⇒ lag（还在正常披露窗口里）
        超出 cadence         ⇒ stale（真的断了）
    """
    wm = out.get("watermark")
    if not wm:
        out["status"] = out.get("status") or "empty"
        return
    if out.get("rows") == 0:
        out["status"] = "empty"
        return
    if expect:
        out["expect"] = expect
    cd = cadence_days or 0
    allow = max(0, int(allowed_lag or 0))
    if lag_days <= allow:
        out["status"] = "fresh"
    elif lag_days <= allow + cd:
        out["status"] = "lag"
    else:
        out["status"] = "stale"


def _inventory() -> dict:
    """读 unified.db::asset_inventory → {'cache/bars.db': {size, rows, max_date, tier}, ...}。"""
    from data.ro_connect import connect_ro
    res: dict[str, Any] = {"ts": None, "files": {}, "error": None}
    p = CACHE / "unified.db"
    if not p.exists():
        res["error"] = "unified.db 缺失（体积列不可用，请先跑 data/build_asset_inventory.py）"
        return res
    try:
        con = connect_ro(p, timeout=10)
        try:
            for name, size, rows, mx, tier in con.execute(
                    "SELECT name, size, rows, max_date, tier FROM asset_inventory"):
                if str(name).startswith("cache/"):
                    res["files"][str(name)] = {"size": size, "rows": rows, "max_date": mx, "tier": tier}
            r = con.execute("SELECT MAX(ts) FROM asset_inventory").fetchone()
            res["ts"] = r[0] if r else None
        finally:
            con.close()
    except Exception as e:                                     # noqa: BLE001
        res["error"] = f"{type(e).__name__}: {str(e)[:160]}"
    return res


# ── 主流程 ──────────────────────────────────────────────────────────────────

def build(max_days: int | None = None, budget_s: float | None = None,
          row_cap_s: float | None = None, quiet: bool = False) -> dict:
    t_start = time.time()
    _COUNT_MEMO.clear()                                        # 单轮复用；跨轮的行数走持久缓存
    log = (lambda *a: None) if quiet else (lambda *a: print(*a, flush=True))

    from data.trade_calendar import latest_closed_trade_date
    cfg = _load_cfg()
    lk = cfg.get("lake_overview") or {}
    max_days = int(max_days or lk.get("max_days") or DEFAULT_MAX_DAYS)
    budget_s = float(budget_s if budget_s is not None else (lk.get("budget_s") or DEFAULT_BUDGET_S))
    row_cap_s = float(row_cap_s if row_cap_s is not None
                      else (lk.get("row_cap_s") or DEFAULT_ROW_CAP_S))

    cal_anchor = latest_closed_trade_date()
    if not cal_anchor:
        raise RuntimeError("trading_calendar 读不到最近已收盘交易日（不猜交易日，中止）")

    rows, problems = _resolve_rows(cfg)
    _check_vocab(rows, cfg, problems)
    _check_carriers(rows, problems)
    for p in problems:
        log("[problem]", p)

    extra, boost_warn, boost_err = _anchor_boost(rows, cal_anchor, lk.get("anchor_dataset"))
    anchor = max([cal_anchor] + extra)
    days, axis_warn = _axis(cal_anchor, max_days, extra)
    if not days:
        raise RuntimeError(f"交易日轴为空（calendar anchor={cal_anchor}）")
    if boost_err:
        problems.append(boost_err)
        log("[problem]", boost_err)
    if extra:
        log(f"[boost] 交易日历只到 {cal_anchor}，按 {lk.get('anchor_dataset')} 补齐尾部交易日 {extra} → anchor={anchor}")

    inv = _inventory()
    log(f"[axis] anchor={anchor}（日历 {cal_anchor}）交易日={len(days)} {days[0]}~{days[-1]}")
    log(f"[inv ] asset_inventory ts={inv.get('ts')} 库条目={len(inv['files'])} err={inv.get('error')}")

    t_dead = t_start + budget_s
    results: list[dict] = []
    for row in rows:
        left = t_dead - time.time()
        if left <= 0:
            # ★全局预算用尽 ⇒ 这是"本次没实查"，**不是**数据有问题：status 记 unknown（页面灰点、
            #   不计入「需处理」、不把 hero 拉成"存在错误"），cells 留空由下面的统一规则置灰。
            probe = {"rows": None, "row_count_state": "skipped", "coverage_start": row.get("physical_start"),
                     "coverage_end": None, "watermark": None, "watermark_source": None,
                     "cells": [], "status": "unknown", "probe_state": "budget",
                     "lag_days": None, "probe_ms": 0,
                     "error": f"构建总预算 {budget_s:.0f}s 用尽，本次未实查——不代表数据缺失"}
        else:
            probe = _probe(row, days, anchor, left, row_cap_s)
        f = inv["files"].get(f"cache/{row.get('db')}") if row.get("db") else None
        # ★体积列：给的是**该数据集所在库文件（.db）的整库体积**，不是「这个数据集自己的字节数」——
        #   SQLite 一个 .db 里可以有多张表/多个数据集（如 bars.db 同时承载 daily_bar 与 index_daily），
        #   逐数据集的物理字节数在库内无法诚实拆分 ⇒ 宁可与同库共享同一数字，也不编一个"估算值"。
        #   前端必须把该口径显式写在列头提示里（`stats.size_scope` 同步说明）。
        # ★载体行（row["carriers"]，如 minute_1m = minute.db ∪ 回填库 ∪ 供应商 zip）的
        #   体积/水位已经在 `_probe_carriers` 里按**并集**算好 ⇒ 这里的两处 asset_inventory
        #   兜底必须让路，否则分钟行的水位会被 minute.db 的 2026-09-16 顶掉（正是本轮要修的假缺口）。
        has_carriers = bool(row.get("carriers"))
        if not has_carriers and f and f.get("size") is not None:
            probe["db_bytes"] = int(f["size"])
            probe["db_bytes_source"] = "asset_inventory:整库"
        if not has_carriers and probe.get("row_count_state") == "skipped" and f and row.get("heat_mode") != "none":
            # 未实查的大表：水位/行数用 asset_inventory 的**库级**数字兜底，并如实标注来源
            # （★库级行数单独放 rows_db_scope，**不冒充**该数据集自己的行数）
            # ★heat_mode: none 的行不兜底 —— 它们是索引/实时通道（如 unified.db::event_series
            #   只有 4 行汇总，兜底成整库 max_date 反而是假水位）。
            probe["watermark"] = _iso8(f.get("max_date")) or probe.get("watermark")
            probe["watermark_source"] = "asset_inventory:db" if probe["watermark"] else None
            probe["rows_db_scope"] = f.get("rows")
        if has_carriers and not probe.get("watermark") and row.get("heat_mode") != "none":
            # ★2026-10-15 R347：载体行只要有**一个**载体的日期查询没测到（NAS 争用把无索引的
            #   MIN/MAX 顶破单载体硬顶），水位与行数就会一起变成 None —— 页面上那一行只剩一个
            #   「未实查」灰点，信息全丢（实测 fund_flow 就是这样丢掉了 2026-10-15 与 1,483 万行）。
            #   asset_inventory 里恰好有这些库的库级数字 ⇒ 这里兜一次底：水位/行数按**库级口径**
            #   印并标注来源（`asset_inventory:db`，页面会显示"库级口径"小注），而 status 仍保持
            #   unknown、cells 照样全灰 —— 既不丢信息，也绝不用没测到的数字去画红格（R158/R159）。
            _dbs = [row["db"]] if row.get("db") else []
            _dbs += [c.get("db") for c in (row.get("carriers") or [])
                     if str(c.get("kind")) == "sqlite" and c.get("db")]
            _ent = [inv["files"].get(f"cache/{d}") for d in dict.fromkeys(_dbs)]
            _ent = [e for e in _ent if e]
            _wms = [w for w in (_iso8(e.get("max_date")) for e in _ent) if w]
            if _wms:
                probe["watermark"] = max(_wms)
                probe["watermark_source"] = "asset_inventory:db"
                if probe.get("coverage_end") is None:
                    probe["coverage_end"] = probe["watermark"]
            _rows = [e.get("rows") for e in _ent if e.get("rows") is not None]
            if _rows:
                probe["rows_db_scope"] = int(sum(_rows))
            if probe.get("db_bytes") is None:
                _sz = [e.get("size") for e in _ent if e.get("size") is not None]
                if _sz:
                    probe["db_bytes"] = int(sum(_sz))
                    probe["db_bytes_source"] = "asset_inventory:整库并集"
        if row.get("heat_mode") == "none":
            probe["status"], probe["cells"] = "na", [C_NONE] * len(days)
        else:
            if probe.get("watermark") and probe.get("lag_days") is None:
                probe["lag_days"] = (datetime.strptime(anchor, "%Y-%m-%d")
                                     - datetime.strptime(probe["watermark"], "%Y-%m-%d")).days
            if not probe.get("cells"):
                probe["cells"] = _envelope(row, days, probe.get("coverage_start"),
                                           probe.get("watermark"), anchor)
            if probe.get("status") in (None, "skipped"):
                if probe.get("watermark"):
                    _settle_row(probe, row, anchor, int(row.get("cadence_days") or 0))
                else:
                    probe["status"] = "skipped"
            if probe.get("status") == "unknown":
                # ★未实查的行一律不画热力格（code 4 = 不参与热力，legend 已写明含"本次未实查"）：
                #   宁可不画，也绝不用库级/包络数字去猜一个"红格假缺口"（R158/R159 纪律）。
                probe["cells"] = [C_NONE] * len(days)
        results.append(dict(row, **probe))
        log(f"  · {row['key']:<16} {probe['status']:<8} rows={probe['rows']} "
            f"{probe['coverage_start']}~{probe['watermark']} cells={len(probe['cells'])} {probe['probe_ms']}ms "
            f"{probe.get('error') or ''}")

    # ── 分层（下发给页面，页面不硬编码任何层名/顺序）──
    layers = []
    for lay in (cfg.get("layers") or []):
        if not isinstance(lay, dict):
            continue
        lid = str(lay.get("id"))
        keys = [r["key"] for r in results if r.get("layer") == lid]
        if keys:
            layers.append({"id": lid, "label": lay.get("label") or lid, "note": lay.get("note") or "",
                           "keys": keys, "count": len(keys)})

    # ── 统计 ──
    st: dict[str, Any] = {}
    for s in ("fresh", "lag", "stale", "empty", "missing", "error", "unknown", "na", "skipped"):
        st[s] = sum(1 for r in results if r["status"] == s)
    st["datasets"] = len(results)
    st["probed"] = sum(1 for r in results if r["row_count_state"] in ("ok", "partial", "error"))
    st["gap_from"] = sum(1 for r in results if r.get("gap_from"))
    st["rows_total"] = sum(int(r["rows"]) for r in results
                           if isinstance(r.get("rows"), int) and r.get("counts_in_total", True) is not False)
    st["rows_excluded"] = sum(1 for r in results if r.get("counts_in_total", True) is False)
    st["rows_uncounted"] = sum(1 for r in results if not isinstance(r.get("rows"), int))
    st["rows_scope"] = ("只含本次实查过行数的数据集；声明了 `carriers` 的行按**载体并集**计"
                        "（若其中某个载体按设计不计数 —— 如供应商 zip 不读数 —— 该行标 `partial`，"
                        "`rows` 只是可计数载体之和；★不是全库总行数）。"
                        "汇总视图行（`counts_in_total: false`）自身的行数**不计入**本总计，"
                        "避免与其成员行重复。")
    # 体积：按**去重后的物理载体**求和（同库多数据集共享一个 .db、同目录多数据集共享一批
    # parquet/zip ⇒ 逐行相加会重复计数；key 用路径本身，载体目录与 cache 库分列，不重不漏）
    size_paths: dict[str, int] = {}
    for r in results:
        if r.get("db"):
            key = f"cache/{r['db']}"
            size_paths[key] = int((inv["files"].get(key) or {}).get("size") or 0)
        for c in (r.get("carriers_detail") or []):
            if c.get("path"):
                size_paths[str(c["path"])] = int(c.get("bytes") or 0)
    st["size_bytes"] = sum(size_paths.values())
    st["size_files"] = len(size_paths)
    st["size_dbs"] = len([k for k in size_paths if k.startswith("cache/")])
    st["size_carriers"] = len([k for k in size_paths if not k.startswith("cache/")])
    st["size_scope"] = ("载体并集口径：`size_bytes` = **去重后的物理载体**字节之和 —— "
                        "① sqlite 数据集按**整库 .db 文件**计（同库多数据集共享同一数字，"
                        "SQLite 库内无法诚实拆分到表）；② 声明了 `carriers` 的数据集（分钟/资金流）"
                        "按其**各载体文件**之和计（回填库 parquet 目录、供应商 zip、库内表各算一次，"
                        "同一路径只算一次）")

    # 同一 .db 被多行共用（minute_1m / minute_5m）⇒ 注记里点明「总体积只算一次」，
    # 否则用户会看到两个 51.22 GB 以为占了 102 GB（页面总计其实是去重后的）。
    _db_users: dict[str, list[str]] = {}
    for _r in results:
        _dbs = [str(_r.get("db"))] if _r.get("db") else []
        _dbs += [str(c.get("db")) for c in (_r.get("carriers") or [])
                 if str(c.get("kind")) == "sqlite" and c.get("db")]
        for _d in dict.fromkeys(_dbs):
            _db_users.setdefault(Path(_d).name, []).append(str(_r.get("key")))

    notes: list[dict] = []
    if axis_warn:
        notes.append({"level": "warn", "text": axis_warn})
    if boost_warn:
        notes.append({"level": "info", "text": boost_warn})
    if extra:
        notes.append({"level": "info",
                      "text": f"交易日历（sector.db::trading_calendar）最新只到 {cal_anchor}，"
                              f"而 {lk.get('anchor_dataset')} 已有 {', '.join(extra)} 的行情 ⇒ "
                              f"轴尾部按库内行情补齐 {len(extra)} 个交易日（有行情 = 当日开市；"
                              f"日历滞后不影响本页，但其余按 as_of 派生的模块需要留意）"})
    if inv.get("error"):
        notes.append({"level": "warn", "text": f"体积/兜底水位不可用：{inv['error']}"})
    for r in results:
        if r["status"] in ("stale", "missing", "error", "empty"):
            notes.append({"level": "warn",
                          "text": f"{r['cn']}（{r['key']}）状态={r['status']}"
                                  + (f"，{r['error']}" if r.get("error") else "")
                                  + (f"，水位滞后 {r['lag_days']} 天" if r.get("lag_days") else "")})
    for r in results:
        if r["status"] == "unknown":
            # ★"本次未实查"≠数据有问题：只记 info（不进 warn、不进「需处理」、不把 hero 拉成 error），
            #   并给出可执行动作（重跑 / 调大 budget_s），避免把运行时抖动误报成数据事故。
            notes.append({"level": "info",
                          "text": f"{r['cn']}（{r['key']}）本次未实查："
                                  f"{r.get('error') or '构建预算/时限用尽'}；"
                                  f"这是**运行时没测到**，不代表数据缺失 —— 重跑本页构建"
                                  f"（python data/build_lake_matrix.py）或调大 config/data_coverage.yaml "
                                  f"的 lake_overview.budget_s / row_cap_s 即可实查"})
    for r in results:
        if r.get("carriers_detail"):
            # ★R708：一条短说明（每个载体只出现一次），详细 rows_source 在表格悬停里
            notes.append({"level": "info", "text": _carrier_note(r, _db_users)})
            continue
        if r.get("row_count") == "skip":
            # ★R708：旧文案一律说「未实查行数/逐日明细」，但 by_date 行其实**逐日明细已实查**
            #   （present_days=400），只是跳过了 COUNT(*) ⇒ 用户读成"整行没测"。
            #   现在按 probe 的真实结果分三句说清楚：行数 / 逐日明细 / 水位来源。
            _src = str(r.get("cells_source") or "")
            if _src.startswith("逐日实查"):
                _detail = f"逐日明细已实查（窗口内 {r.get('present_days')} 个交易日有行）"
            elif _src.startswith("包络"):
                _detail = "逐日明细按节奏包络（该域本来就不逐日校验）"
            else:
                _detail = f"逐日明细：{_src or '未实查'}"
            if r.get("heat_mode") == "none":
                _head = "行数与水位留空（按设计不参与热力：静态表 / 实时通道 / 汇总视图）"
            elif r.get("rows_db_scope") is not None or r.get("watermark_source") == "asset_inventory:db":
                _head = (f"行数未逐表实查（整库口径兜底 {int(r['rows_db_scope']):,} 行）"
                         if r.get("rows_db_scope") is not None else
                         "行数未逐表实查（水位取整库口径）")
            else:
                _head = "行数未实查且没有可用的库级兜底 ⇒ 留空，不估算"
            notes.append({"level": "info",
                          "text": f"{r['cn']}（{r['key']}）：{_head}；{_detail}"
                                  f"{'；水位 ' + str(r['watermark']) if r.get('watermark') else ''}"})
    st["warn"] = sum(1 for n in notes if n["level"] == "warn")

    warn = [n for n in notes if n["level"] == "warn"]
    state = ("error" if (st["missing"] or st["error"])
             else ("attention" if (warn or st["unknown"]) else "healthy"))
    hero = {
        "state": state,
        "state_label": {"healthy": "运行正常", "attention": "需要关注", "error": "存在错误"}[state],
        "anchor": anchor,
        "message": ((f"{st['datasets']} 个数据集 · {st['fresh']} 个已覆盖 {anchor} · "
                     f"{st['stale'] + st['missing'] + st['error'] + st['empty']} 个需要处理"
                     + (f" · {st['unknown']} 个本次未实查" if st["unknown"] else ""))
                    if state != "healthy" else
                    f"核心数据集已覆盖最新交易日 {anchor}。"),
        "notes": notes,
    }

    out = {
        "ok": True,
        "generated_at": _now(),
        "elapsed_ms": int((time.time() - t_start) * 1000),
        "anchor": anchor,
        "anchor_source": ("data.trade_calendar.latest_closed_trade_date"
                          + (f" + {lk.get('anchor_dataset')} 尾部补齐" if extra else "")),
        "calendar_anchor": cal_anchor,
        "anchor_boost": {"dataset": lk.get("anchor_dataset"), "extra_days": extra,
                         "warning": boost_warn, "error": boost_err},
        "asof_note": "anchor = 最近已收盘交易日（交易日历派生，非系统日期）",
        "window": {"days": len(days), "start": days[0], "end": days[-1],
                   "max_days": max_days, "default_days": int(lk.get("default_days") or 90),
                   "stale_grace_days": lk.get("stale_grace_days"),
                   "budget_s": budget_s, "row_cap_s": row_cap_s,
                   "budget_note": ("每个数据集有独立的实查硬顶 row_cap_s（到点即中断该行，"
                                   "只损失它的逐日明细）；budget_s 是整轮构建的总兜底。"
                                   "两者都用尽的那些行记 status=unknown（未实查），"
                                   "不记 error、不计入「需处理」")},
        "days": days,
        "axis_warning": axis_warn,
        "rows": results,
        "layers": layers,
        "legend": lk.get("legend") or [],
        "heat_modes": cfg.get("heat_modes") or {},
        "semantics_vocab": cfg.get("semantics_vocab") or {},
        "stats": st,
        "hero": hero,
        "inventory": {"ts": inv.get("ts"), "error": inv.get("error"),
                      "scope": "整库 .db 文件口径（unified.db::asset_inventory）"},
        "config_problems": problems,
        "cmd": "python data/build_lake_matrix.py",
    }
    return out


def refresh_counts(cap_s: float = 1800.0, quiet: bool = False) -> dict:
    """预热 `count_rows: cached` 载体的 COUNT(*)，写 data/cache/lake_row_counts.json。

    ★为什么单独一个入口：minute.db::minute_1m 的 COUNT(*) 实测 **224.75s**（2.37 亿行 /
      51.2 GB）。把它塞进每轮矩阵构建会让「补下载后自动重建」从 ~45s 变成 ~5min。
      ⇒ 构建只读缓存（毫秒级），本命令按需/按周预热；注记与页面会带「缓存值 + 实测时间」，
      **不冒充实时行数**（数据每天在长，精确值只在预热那一刻成立）。
    """
    log = (lambda *a: None) if quiet else (lambda *a: print(*a, flush=True))
    cfg = _load_cfg()
    rows, problems = _resolve_rows(cfg)
    _check_carriers(rows, problems)
    for p in problems:
        log("[problem]", p)
    cache = _load_count_cache(force=True)
    targets: list[tuple[str, str, str, str]] = []
    seen: set[str] = set()
    for r in rows:
        for c in (r.get("carriers") or []):
            if str(c.get("kind")) != "sqlite" or c.get("count_rows") != "cached":
                continue
            db, table = str(c.get("db") or ""), str(c.get("table") or "")
            where = str(c.get("where") or r.get("where") or "1=1")
            key = _count_key(db, table, where)
            if key in seen:
                continue
            seen.add(key)
            targets.append((key, db, table, where))
    if not targets:
        log("[counts] 配置里没有 count_rows: cached 的载体，无需预热")
        return {"ok": True, "n": 0, "cache": str(COUNT_CACHE), "results": []}
    res: list[dict] = []
    for key, db, table, where in targets:
        con = _connect(db)
        if con is None:
            log(f"[counts] ★{key} 库不存在：data/cache/{db}")
            res.append({"key": key, "ok": False, "error": f"库不存在：{db}"})
            continue
        t0 = time.time()
        t_lim = t0 + max(30.0, float(cap_s))
        try:
            con.set_progress_handler(lambda: 1 if time.time() > t_lim else 0, 20000)
        except Exception:                                      # noqa: BLE001
            pass
        try:
            n = int(con.execute(f'SELECT COUNT(*) FROM "{table}" WHERE {where}').fetchone()[0])
            el = round(time.time() - t0, 1)
            cache[key] = {"rows": n, "db": db, "table": table, "where": where,
                          "ts": datetime.now().isoformat(timespec="seconds"),
                          "elapsed_s": el,
                          "db_size": int((CACHE / db).stat().st_size) if (CACHE / db).exists() else None}
            _save_count_cache(cache)                           # 每个载体写完就落盘：中断也保住已完成的
            log(f"[counts] {key} rows={n:,} {el}s")
            res.append({"key": key, "ok": True, "rows": n, "elapsed_s": el})
        except Exception as e:                                 # noqa: BLE001
            msg = str(e)
            if "interrupt" in msg.lower():
                msg = f"超过 --count-cap {float(cap_s):.0f}s 已中断"
            log(f"[counts] ★{key} 失败：{msg[:160]}")
            res.append({"key": key, "ok": False, "error": msg[:160]})
        finally:
            con.close()
    return {"ok": all(x.get("ok") for x in res), "n": len(res),
            "cache": str(COUNT_CACHE), "results": res}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="构建数据湖概览矩阵 data/cache/lake_matrix.json")
    ap.add_argument("--days", type=int, default=None, help="保留的交易日数（默认取配置 max_days）")
    ap.add_argument("--budget", type=float, default=None,
                    help="构建总预算秒（默认取配置 lake_overview.budget_s）")
    ap.add_argument("--row-cap", type=float, default=None,
                    help="单个数据集的实查硬顶秒（默认取配置 lake_overview.row_cap_s）")
    ap.add_argument("--out", default=str(DEFAULT_OUT), help="输出路径")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--refresh-counts", action="store_true",
                    help="只预热 count_rows: cached 载体的行数缓存（minute 大表；不构建矩阵）")
    ap.add_argument("--count-cap", type=float, default=1800.0,
                    help="单个重表 COUNT(*) 的硬顶秒（默认 1800；仅 --refresh-counts 用）")
    a = ap.parse_args(argv)

    if a.refresh_counts:
        r = refresh_counts(cap_s=a.count_cap, quiet=a.quiet)
        if not a.quiet:
            print(f"[counts] 完成 {r['n']} 个载体 · 缓存 {r['cache']} · ok={r['ok']}")
        return 0 if r["ok"] else 6

    data = build(max_days=a.days, budget_s=a.budget, row_cap_s=a.row_cap, quiet=a.quiet)
    outp = Path(a.out)
    if not outp.is_absolute():
        outp = BASE / a.out
    outp.parent.mkdir(parents=True, exist_ok=True)
    tmp = outp.with_suffix(outp.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(outp)                                          # 原子替换：读者永远看到完整文件
    if not a.quiet:
        st = data["stats"]
        print(f"[write] {outp}")
        print(f"[done ] {outp.name} {outp.stat().st_size} B · {data['elapsed_ms']} ms · "
              f"anchor={data['anchor']} · 数据集={st['datasets']} fresh={st['fresh']} lag={st['lag']} "
              f"stale={st['stale']} error={st['error']} unknown={st['unknown']} · "
              f"{data['hero']['state_label']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
