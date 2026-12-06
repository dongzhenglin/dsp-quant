# -*- coding: utf-8 -*-
r"""strategy/readiness.py — 策略执行前的就绪检查（借鉴 QuantDinger `strategy_v2/readiness.py`）

两类检查（都是"点位前"可回答的硬事实，不猜）：
  1. **universe 历史可得性**：snapshot-only 的标的池（例如只保留当前成分）**不许**回测到快照日之前
     （否则就是成分前视）；数据源带 `snapshot_only=True` / `history_from=YYYY-MM-DD`。
  2. **预热缺口**：某标的在 `start` 之前可用的 bar 数 < manifest.warmup_bars ⇒ 逐票报告（不是静默丢）。

`ensure_warmup()` 是 `bt_runner` 的接线点：预热不够直接 raise（不允许"用未来数据补预热"）。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Iterable, Mapping


@dataclass
class Readiness:
    ok: bool
    issues: list

    def raise_if_bad(self) -> None:
        if not self.ok:
            raise ValueError("策略就绪检查失败：\n- " + "\n- ".join(self.issues))


def _d(x) -> date:
    if isinstance(x, date):
        return x
    return datetime.strptime(str(x)[:10], "%Y-%m-%d").date()


def check_universe(universe_meta: Mapping | None, start_date) -> list:
    """snapshot-only 池不许回测到快照日之前。"""
    issues = []
    meta = dict(universe_meta or {})
    if meta.get("snapshot_only") and meta.get("history_from"):
        if _d(start_date) < _d(meta["history_from"]):
            issues.append("universeHistoryUnavailable：池是 snapshot-only（history_from=%s），"
                          "回测起点 %s 早于快照日" % (meta["history_from"], start_date))
    return issues


def warmup_shortfalls(bars_by_code: Mapping[str, Iterable], start_date, warmup_bars: int):
    """逐票统计 start 之前的 bar 数；不足 warmup_bars 的返回 [(code, n)]。"""
    if warmup_bars <= 0:
        return []
    s = _d(start_date)
    out = []
    for code, dates in (bars_by_code or {}).items():
        n = sum(1 for d in dates if _d(d) < s)
        if n < warmup_bars:
            out.append((str(code), int(n)))
    return sorted(out)


def check(manifest, start_date, universe_meta=None, bars_by_code=None) -> Readiness:
    issues = []
    issues += check_universe(universe_meta, start_date)
    try:
        need = int(getattr(manifest, "warmup_bars", 0) or 0)
    except (TypeError, ValueError):
        need = 0
    short = warmup_shortfalls(bars_by_code or {}, start_date, need)
    if short:
        head = ", ".join("%s=%d" % (c, n) for c, n in short[:6])
        issues.append("warmupShortfall：%d 只标的在 %s 前不足 %d 根（%s%s）"
                      % (len(short), start_date, need, head, "…" if len(short) > 6 else ""))
    return Readiness(ok=not issues, issues=issues)


def ensure_warmup(dates, start_date, manifest) -> None:
    """bt_runner 接线：整段 panel 的预热长度（所有标的共用同一日期轴）。"""
    need = int(getattr(manifest, "warmup_bars", 0) or 0)
    s = _d(start_date)
    n = sum(1 for d in dates if _d(d) < s)
    if n < need:
        raise ValueError("warmupShortfall：panel 在回测起点 %s 前只有 %d 根 < manifest.warmup_bars=%d"
                         % (start_date, n, need))
