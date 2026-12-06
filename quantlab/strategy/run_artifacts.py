"""回测 run 产物的只读解析（供证据 harness 使用）。

对 ``run_dir/artifacts`` 的纯 CSV 读取 —— 无网络、不编造。harness 只读可复现运行
真正记录下来的东西。

真实引擎 schema（``backtest/engines/base.py::_write_artifacts``，每个可复现运行都会
经过的写出器）：

* ``trades.csv`` —— 列 ``timestamp, code, side, price, qty, reason, pnl,
  holding_days, holding_bars, return_pct, event``，**每个回合两行**：先是建仓行
  （``reason="signal"``、``pnl=0.0``、``holding_days=0``），然后是携带已实现
  ``pnl`` 的平仓行。
* ``equity.csv`` —— 日期列 ``timestamp``（引擎的索引名），外加
  ``ret, equity, drawdown, benchmark_equity, active_ret``。

建仓/平仓约定。新版 BaseEngine 产物带显式 ``event`` 列（``entry`` / ``exit``），
因此「零盈亏平仓」也算作已完成的交易。未知或空白的 event 值被跳过，绝不依据
PnL 反推。没有标记列的文件沿用旧约定：有限且非零的 PnL 视为平仓，零视为建仓。
没有任何零 PnL 行时，所有带日期的行都算作旧式已平仓交易。未标记文件里的
零盈亏平仓仍然是有歧义的。

旧产物通过列别名继续可解析（``date`` 对应 ``timestamp``，``benchmark`` 对应
``benchmark_equity``）。不可用的文件 —— 缺日期/净值列、解码错误、OS 错误、
畸形 CSV —— 返回 ``None`` 并记一条 warning，而不是抛异常；畸形行被跳过，
不做猜测。
"""

# 移植自 HKUDS/Vibe-Trading (MIT) — agent/src/strategy_discovery/run_artifacts.py @ 2026-12-06

from __future__ import annotations

import csv
import json
import logging
import math
from collections.abc import Sequence
from datetime import date, datetime
from pathlib import Path

logger = logging.getLogger(__name__)

#: ``trades.csv`` 里交易日期列的接受名。引擎写作 ``timestamp``；其余为旧别名。
#: 真实引擎名在前，旧别名在后。
TRADE_DATE_ALIASES = ("timestamp", "date", "trade_date", "exit_date")

#: ``equity.csv`` 里日期列的接受名。引擎把日期索引写作 ``timestamp``；
#: ``date`` 是旧别名。
EQUITY_DATE_ALIASES = ("timestamp", "date")

#: ``equity.csv`` 里策略净值列的接受名。
EQUITY_COLUMN_ALIASES = ("equity", "nav", "value")

#: ``equity.csv`` 里基准列的接受名。引擎写作 ``benchmark_equity``；
#: ``benchmark`` 是旧别名。
_BENCHMARK_ALIASES = ("benchmark_equity", "benchmark")
_EXPOSURE_ALIASES = ("exposure",)

#: ``trades.csv`` 里用于建仓/平仓识别与逐代码持仓配对的引擎标记列。
_PNL_ALIASES = ("pnl",)
_CODE_ALIASES = ("code",)

#: 表示「产物不可读」而非「代码有 bug」的错误：非 UTF-8 字节、文件不存在/无权限、
#: 以及畸形 CSV（NUL 字节、引号破损、超长字段）。读取器对它们一律降级为 ``None``。
_UNREADABLE_ERRORS = (OSError, UnicodeDecodeError, csv.Error)


def parse_iso_date(token: object) -> date | None:
    """尽力解析 ISO 日期；不可用的 token 返回 ``None``。"""
    text = str(token or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        pass
    try:
        return datetime.strptime(text[:10], "%Y%m%d").date()
    except ValueError:
        return None


def parse_finite_float(token: object) -> float | None:
    """解析浮点；缺失/畸形/非有限 token 返回 ``None``。"""
    try:
        value = float(str(token).strip())
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _find_column(fieldnames: Sequence[str], aliases: Sequence[str]) -> str | None:
    """把表头名与别名做大小写不敏感匹配。"""
    normalized = {name.strip().lower(): name for name in fieldnames if name}
    for alias in aliases:
        if alias in normalized:
            return normalized[alias]
    return None


def _max_concurrent_positions(intervals: Sequence[tuple[date, date]]) -> int:
    """``(建仓, 平仓)`` 持仓区间重叠的峰值数量。

    同一天先处理建仓再处理平仓，因此当天完成的回合仍会登记为 1 个未平仓位。
    这是刻意的：喂给「多仓位盈亏平衡」告警时，宁可多报也不要漏报。
    """
    if not intervals:
        return 0
    events: list[tuple[date, int]] = []
    for entry_date, exit_date in intervals:
        start, end = sorted((entry_date, exit_date))
        events.append((start, 1))
        events.append((end, -1))
    # 同日期排序：+1（建仓）在 -1（平仓）之前。
    events.sort(key=lambda event: (event[0], -event[1]))
    current = peak = 0
    for _, delta in events:
        current += delta
        if current > peak:
            peak = current
    return peak


def read_trade_activity(path: Path) -> tuple[list[date], int | None] | None:
    """从 ``trades.csv`` 读回合平仓日期与峰值并发持仓。

    返回 ``(exit_dates, max_concurrent)``：

    * ``exit_dates`` —— 每个已平回合一个日期，已排序。引擎产物每个回合两行
      （``event=entry`` 与 ``event=exit``）；只数平仓行，因此一个回合只计一次，
      绝不计两次。旧式「一行一交易」产物（没有零 pnl 标记行）数每个带日期的行。
    * ``max_concurrent`` —— 由建仓/平仓配对推出的同时持仓峰值（逐代码 FIFO，
      匹配引擎「每个标的一仓」的账本）；文件缺少建仓标记、并发无法推断时为
      ``None``。

    文件不可用时返回 ``None``：没有日期列、解码 / OS / CSV 错误，或没有可用内容。
    日期解析失败的行被跳过，绝不致命。建仓/平仓标记约定见模块 docstring。
    """
    try:
        with path.open(newline="", encoding="utf-8-sig") as handle:
            reader = csv.DictReader(handle)
            fieldnames = reader.fieldnames or []
            date_column = _find_column(fieldnames, TRADE_DATE_ALIASES)
            if date_column is None:
                logger.warning(
                    "trades.csv at %s has no date column (expected one of %s)",
                    path,
                    ", ".join(TRADE_DATE_ALIASES),
                )
                return None
            pnl_column = _find_column(fieldnames, _PNL_ALIASES)
            code_column = _find_column(fieldnames, _CODE_ALIASES)

            event_column = _find_column(fieldnames, ("event",))
            rows: list[tuple[date, str, float | None, str]] = []
            for record in reader:
                trade_date = parse_iso_date(record.get(date_column))
                if trade_date is None:
                    continue  # 逐行拒绝不可解析的日期
                pnl = (
                    parse_finite_float(record.get(pnl_column))
                    if pnl_column is not None
                    else None
                )
                code = (
                    str(record.get(code_column) or "").strip()
                    if code_column is not None
                    else ""
                )
                event = (
                    str(record.get(event_column) or "")
                    if event_column is not None
                    else "entry" if pnl == 0.0 else "exit"
                )
                if event_column is not None and event not in {"entry", "exit"}:
                    continue
                rows.append((trade_date, code, pnl, event))
    except _UNREADABLE_ERRORS as exc:
        logger.warning(
            "trades.csv at %s is unreadable (%s); treated as unusable", path, exc
        )
        return None

    if not rows:
        return [], None

    # 没有显式 event 时，保持旧式「一行一交易」规则。
    has_entry_marker = any(event == "entry" for _, _, _, event in rows)
    if event_column is None and not has_entry_marker:
        return sorted(trade_date for trade_date, _, _, _ in rows), None

    exit_dates: list[date] = []
    open_entries: dict[str, list[date]] = {}
    intervals: list[tuple[date, date]] = []
    for trade_date, code, pnl, event in rows:
        if event_column is None and pnl is None:
            continue  # 没有可用的旧式 pnl 标记，无法分类
        if event == "exit":
            # 平仓行：一个已平回合。
            exit_dates.append(trade_date)
            pending = open_entries.get(code)
            if pending:
                intervals.append((pending.pop(0), trade_date))
        else:
            # 显式建仓，或旧式零 PnL 建仓标记。
            open_entries.setdefault(code, []).append(trade_date)
    exit_dates.sort()
    return (
        exit_dates,
        _max_concurrent_positions(intervals) if has_entry_marker else None,
    )


def read_trade_dates(path: Path) -> list[date] | None:
    """``trades.csv`` 里的已平仓交易日期；不可用时 ``None``。

    每个回合一个日期：引擎产物带建仓+平仓两行，只数平仓行。是对
    :func:`read_trade_activity` 的薄封装，后者记录了标记约定与旧式
    「一行一交易」行为。
    """
    activity = read_trade_activity(path)
    if activity is None:
        return None
    exit_dates, _ = activity
    return exit_dates


def read_equity_series(
    path: Path,
) -> tuple[list[date], list[float], list[float | None], list[float | None]] | None:
    """从 ``equity.csv`` 读 (日期, 净值, 基准或逐 bar None, 仓位或逐 bar None)。

    列别名：引擎产物里日期列是 ``timestamp``（旧 ``date`` 仍可解析）；基准列是
    ``benchmark_equity``（旧 ``benchmark`` 仍可解析）。日期不可解析、或净值不是
    有限正数的行被跳过。缺少可用「日期/净值」列对、没有任何可用行、或文件不可读
    （解码 / OS / CSV 错误降级而不抛）时返回 ``None``。

    仓位与基准一样按 bar 位置对齐，列缺失或值不是有限正数时为 ``None``，这样
    调用方可以用与其他逐 bar 序列相同的 ``bar_indices`` 切片，而不是一个被压缩、
    丢失位置信息的子序列。
    """
    try:
        with path.open(newline="", encoding="utf-8-sig") as handle:
            reader = csv.DictReader(handle)
            fieldnames = reader.fieldnames or []
            date_column = _find_column(fieldnames, EQUITY_DATE_ALIASES)
            equity_column = _find_column(fieldnames, EQUITY_COLUMN_ALIASES)
            if date_column is None or equity_column is None:
                logger.warning(
                    "equity.csv at %s lacks a date/equity column pair "
                    "(date aliases: %s; equity aliases: %s)",
                    path,
                    ", ".join(EQUITY_DATE_ALIASES),
                    ", ".join(EQUITY_COLUMN_ALIASES),
                )
                return None
            benchmark_column = _find_column(fieldnames, _BENCHMARK_ALIASES)
            exposure_column = _find_column(fieldnames, _EXPOSURE_ALIASES)

            records: dict[date, tuple[float, float | None, float | None]] = {}
            for record in reader:
                bar_date = parse_iso_date(record.get(date_column))
                equity = parse_finite_float(record.get(equity_column))
                if bar_date is None or equity is None or equity <= 0:
                    continue
                benchmark = (
                    parse_finite_float(record.get(benchmark_column))
                    if benchmark_column is not None
                    else None
                )
                exposure = (
                    parse_finite_float(record.get(exposure_column))
                    if exposure_column is not None
                    else None
                )
                if bar_date in records:  # 重复日期：保留第一根 bar
                    continue
                records[bar_date] = (equity, benchmark, exposure)
    except _UNREADABLE_ERRORS as exc:
        logger.warning(
            "equity.csv at %s is unreadable (%s); treated as unusable", path, exc
        )
        return None

    if not records:
        return None
    ordered = sorted(records.items())
    dates = [bar_date for bar_date, _ in ordered]
    equities = [values[0] for _, values in ordered]
    benchmarks = [values[1] for _, values in ordered]
    exposures = [
        values[2] if values[2] is not None and values[2] > 0 else None
        for _, values in ordered
    ]
    return dates, equities, benchmarks, exposures


# ---------------------------------------------------------------------------
# 硬闸门读取器：回测诊断挂钩。每个读取器在输入不可用时降级为 None，
# 使闸门 FAIL CLOSED —— 无法核验的运行永远不被接纳为证据。
# ---------------------------------------------------------------------------


def read_run_status(run_dir: str | Path) -> str | None:
    """``state.json`` 里的运行状态；缺失或不可读时 ``None``。

    运行不在 ``run_card.json`` 里记录退出码；运行时写 ``state.json``
    （``{"status": "success"|"failed"|"cancelled", ...}``）。缺 state.json 返回
    ``None`` —— 摄取闸门视其为失败（fail-closed）。
    """
    path = Path(run_dir) / "state.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    status = payload.get("status")
    if not isinstance(status, str) or not status.strip():
        return None
    return status.strip()


def read_metrics_trade_count(run_dir: str | Path) -> int | None:
    """``artifacts/metrics.csv`` 数据行里的 ``trade_count``。

    引擎把 metrics.csv 写成一行指标名 + 一行取值。文件缺失、没有取值行、
    缺少 ``trade_count`` 列、或取值不是有限数字时返回 ``None`` ——
    摄取闸门把所有这些情形都当作零成交（fail-closed）。
    """
    path = Path(run_dir) / "artifacts" / "metrics.csv"
    try:
        with path.open(newline="", encoding="utf-8-sig") as handle:
            reader = csv.reader(handle)
            header = next(reader, None)
            if header is None:
                return None
            normalized = [name.strip().lower() for name in header]
            if "trade_count" not in normalized:
                return None
            column = normalized.index("trade_count")
            value_row = next(reader, None)
            if value_row is None or column >= len(value_row):
                return None
            value = parse_finite_float(value_row[column])
            if value is None:
                return None
            return int(value)
    except _UNREADABLE_ERRORS as exc:
        logger.warning(
            "metrics.csv at %s is unreadable (%s); treated as unusable", path, exc
        )
        return None


def equity_has_non_finite(run_dir: str | Path) -> bool | None:
    """扫描 ``artifacts/equity.csv`` 的净值列，检查 NaN/Inf。

    任一数据行的净值单元格缺失、畸形或非有限时返回 ``True``；每行都有有限净值时
    返回 ``False``。判定本身无法核验时 —— 文件缺失或不可读、没有净值列、或没有
    数据行 —— 返回 ``None``，摄取闸门视其为 ``hard-gate:equity-empty``
    （fail-closed）。

    与 :func:`read_equity_series` 不同（后者跳过不可用行），本读取器拒绝越过它们：
    曲线中间出现 NaN 意味着净值序列结构性损坏，不得据其计算任何部分曲线的证据。
    """
    path = Path(run_dir) / "artifacts" / "equity.csv"
    try:
        with path.open(newline="", encoding="utf-8-sig") as handle:
            reader = csv.DictReader(handle)
            fieldnames = reader.fieldnames or []
            equity_column = _find_column(fieldnames, EQUITY_COLUMN_ALIASES)
            if equity_column is None:
                return None
            saw_row = False
            for record in reader:
                saw_row = True
                if parse_finite_float(record.get(equity_column)) is None:
                    return True
            if not saw_row:
                return None
            return False
    except _UNREADABLE_ERRORS as exc:
        logger.warning(
            "equity.csv at %s is unreadable (%s); treated as unusable", path, exc
        )
        return None


__all__ = [
    "EQUITY_COLUMN_ALIASES",
    "EQUITY_DATE_ALIASES",
    "TRADE_DATE_ALIASES",
    "equity_has_non_finite",
    "parse_finite_float",
    "parse_iso_date",
    "read_equity_series",
    "read_metrics_trade_count",
    "read_run_status",
    "read_trade_activity",
    "read_trade_dates",
]
