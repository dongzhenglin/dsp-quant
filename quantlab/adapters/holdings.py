# -*- coding: utf-8 -*-
"""当前持仓 → quantlab 风险透视（决策页「持仓区」的服务端后端）。

为什么要这一层
--------------
决策页（`ui_v2/pages/pitch.html`）已有「当前持仓」状态条，但只显示代码/名称/涨跌；
它回答不了「这几只放一起，风险集中在谁身上、相关性有多高、回撤区间在哪」。
`quantlab.analysis.risk_xray` 正好给这三样，缺的只是**把持仓接成权重**。

口径（如实写进返回体）
----------------------
* **持仓来源**：`deck/live_api.py::live_holdings()`（本仓「持仓单一真源」，
  去重/终态出表口径都在那里）；只取 `status == 'holding'`。
* **权重**：默认**等权**（`weighting="equal"`）——系统持仓记录里没有逐票市值字段
  （`pnl.rows` 只有 `last_price`，没有股数），所以不臆造市值权重；
  调用方可显式传 `weights={code: w}` 覆盖。
* **价格**：`bars.db` 的 qfq 收盘（收益链同口径）；**指数**不复权（`none`）。
* **风险透视**：`compute_risk_xray(closes, weights)` —— 逐标的波动贡献用欧拉分解，
  贡献之和 == 组合年化波动（可加，实测 1e-6 内）。
* 只读：不写任何生产库；不产生买卖建议。
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

import pandas as pd

from quantlab.adapters import data as _data

__all__ = ["current_holdings", "holdings_risk"]

_DECK = str(_data.REPO_ROOT / "deck")
_BASIC_DB = _data.CACHE_DIR / "stock_basic.db"


def _names(codes: Sequence[str]) -> dict[str, str]:
    """代码 → 名称（stock_basic.db，一次查询；失败则不显示名称，不阻断）。"""
    cs = [str(c).upper() for c in codes if c]
    if not cs or not _BASIC_DB.is_file():
        return {}
    try:
        import sqlite3

        con = sqlite3.connect("file:%s?mode=ro" % _BASIC_DB.as_posix(), uri=True)
        try:
            rows = con.execute("SELECT code,name FROM stock_basic WHERE code IN (%s)"
                               % ",".join("?" * len(cs)), cs).fetchall()
        finally:
            con.close()
        return {str(r[0]).upper(): r[1] for r in rows}
    except Exception:  # noqa: BLE001
        return {}


def current_holdings() -> dict[str, Any]:
    """读当前持仓（`status='holding'`）。返回 {ok, as_of, positions[], source}。"""
    import sys

    if _DECK not in sys.path:
        sys.path.insert(0, _DECK)
    try:
        import live_api  # noqa: PLC0415  （deck 侧模块，按需导入）

        h = live_api.live_holdings() or {}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc),
                "positions": [], "source": "deck/live_api.py::live_holdings"}
    pf = h.get("portfolio") or {}
    raw = pf.get("_held") if isinstance(pf.get("_held"), list) and pf.get("_held") else pf.get("positions")
    rows: list[dict[str, Any]] = []
    for p in raw or []:
        if not isinstance(p, Mapping):
            continue
        if str(p.get("status") or "") != "holding":
            continue
        rows.append({
            "code": str(p.get("code") or "").upper(),
            "name": p.get("name") or "",
            "otype": p.get("otype") or "",
            "entry_date": p.get("entry_date") or "",
            "entry_price": p.get("entry_price"),
            "ret": p.get("ret"),
        })
    # 分时快照里的今日涨跌（涨跌列由 pnl 段提供，缺则 None）
    pnl = {str(r.get("code") or "").upper(): r for r in (h.get("pnl") or {}).get("rows") or []
           if isinstance(r, Mapping)}
    for r in rows:
        q = pnl.get(r["code"]) or {}
        r["last_price"] = q.get("last_price")
        r["ret"] = q.get("ret", r.get("ret"))
        r["quote_pct"] = q.get("quote_pct")
    return {
        "ok": True,
        "as_of": h.get("date") or "",
        "ts": h.get("ts") or "",
        "n": len(rows),
        "max_positions": pf.get("max_positions") or 5,
        "positions": rows,
        "source": "deck/live_api.py::live_holdings（logs/portfolio_*.json）",
    }


def _weights(rows: Sequence[Mapping[str, Any]],
             weights: Mapping[str, float] | None,
             weighting: str) -> dict[str, float]:
    codes = [str(r.get("code")) for r in rows if r.get("code")]
    if weights:
        w = {str(k).upper(): float(v) for k, v in weights.items()
             if str(k).upper() in set(codes) and float(v) > 0}
        tot = sum(w.values())
        return {k: v / tot for k, v in w.items()} if tot > 0 else {}
    if weighting != "equal":
        raise ValueError("weighting 目前只支持 'equal'（无逐票市值字段）或显式 weights=")
    if not codes:
        return {}
    eq = 1.0 / len(codes)
    return {c: eq for c in codes}


def holdings_risk(
    codes: Sequence[str] | None = None,
    *,
    days: int = 250,
    weighting: str = "equal",
    weights: Mapping[str, float] | None = None,
    lookback_days: int = 400,
) -> dict[str, Any]:
    """对**当前持仓**（或指定代码）做风险透视。返回严格 JSON 安全的摘要。"""
    if codes:
        # 页面通常已经把 code 列表拿在手里：不再调 live_holdings（省 ~1.8s 的行情聚合），
        # 名称用 stock_basic 直查；as_of 用数据日。
        rows = [{"code": str(c).upper(), "name": ""} for c in codes if str(c).strip()]
        nm = _names([r["code"] for r in rows])
        for r in rows:
            r["name"] = nm.get(r["code"], "")
        src = {"ok": True, "as_of": "", "n": len(rows), "positions": rows,
               "source": "explicit:codes"}
    else:
        src = current_holdings()
        if not src.get("ok"):
            return {"ok": False, "error": src.get("error"), "source": src.get("source")}
        rows = src.get("positions") or []
    if not rows:
        return {"ok": False, "error": "当前空仓（或未提供 codes）", "as_of": src.get("as_of"),
                "positions": 0, "source": src.get("source")}

    w = _weights(rows, weights, weighting)
    if not w:
        return {"ok": False, "error": "无法构造权重（代码为空或权重全 0）"}

    last = _data.trading_days("20150101", "20991231")[-1]
    cal = _data.trading_days("20150101", last)
    start = cal[max(0, len(cal) - int(lookback_days))]
    panel = _data.read_panel(list(w), start, last, fields=("close",))
    closes = panel.get("close")
    if closes is None or closes.empty:
        return {"ok": False, "error": "无收盘价数据（bars.db）", "codes": list(w)}
    avail = [c for c in w if c in closes.columns]
    # 新上市/停牌太久：保留但由 risk_xray 的 min_history 过滤，并如实报缺口
    missing = [c for c in w if c not in closes.columns]
    if len(avail) == 0:
        return {"ok": False, "error": "持仓代码在 bars.db 无行情", "codes": list(w)}

    tail = closes[avail].tail(max(int(days), 60))
    from quantlab.analysis.risk_xray import compute_risk_xray

    try:
        rep = compute_risk_xray(tail, {c: w[c] for c in avail}, periods_per_year=252)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc), "codes": list(w)}

    # 组合等权/加权净值 → 回撤区间。
    # 起点取**最早建仓日**（这段路才是「当前持仓」真实走过的），而不是整段 250 日：
    # 建仓前的等权曲线是**假设持仓**，拿它算回撤会把「还没买就跌了」记到持仓头上。
    eq_codes = [c for c in avail]
    entry_dates = sorted(str(r.get("entry_date")) for r in rows
                         if r.get("code") in eq_codes and str(r.get("entry_date") or "")[:4] > "1990")
    equity_from = None
    sub = tail
    if entry_dates:
        d0 = pd.Timestamp(entry_dates[0])
        idx = [i for i, ts in enumerate(tail.index) if pd.Timestamp(ts) >= d0]
        if len(idx) >= 5:
            sub = tail.iloc[max(0, idx[0] - 1):]
            equity_from = str(sub.index[0])
    rets = sub.pct_change(fill_method=None)
    wv = pd.Series({c: w[c] for c in eq_codes}, dtype=float)
    port = (rets.fillna(0.0) * wv).sum(axis=1)
    nav = (1.0 + port).cumprod()
    from quantlab.analysis.drawdowns import describe_drawdown_episodes

    try:
        eps = describe_drawdown_episodes(nav, initial_label="start", complete=True)
        dd = {
            "n_episodes": eps.get("total"),
            "worst": (eps.get("items") or [{}])[0] if eps.get("items") else None,
            "current": eps.get("current"),
            "equity_from": equity_from or str(sub.index[0]),
            "bars": int(len(sub)),
        }
    except Exception as exc:  # noqa: BLE001
        dd = {"available": False, "reason": "%s: %s" % (type(exc).__name__, exc)}

    rc = rep.get("risk_contributions") or {}
    name_of = {str(r.get("code")).upper(): r.get("name") or "" for r in rows}
    contrib = [{
        "code": a.get("symbol"),
        "name": name_of.get(str(a.get("symbol")).upper(), ""),
        "weight": round(float(w.get(a.get("symbol"), 0.0)), 6),
        "risk_contribution_ann": a.get("risk_contribution"),
        "contribution_pct": a.get("contribution_pct"),
    } for a in (rc.get("assets") or [])]
    contrib.sort(key=lambda x: -(x.get("risk_contribution_ann") or -9e9))

    corr = rep.get("correlation") or {}
    vol = (rep.get("volatility") or {})
    concentration = rep.get("concentration") or {}
    warnings = list(rep.get("warnings") or [])
    if missing:
        warnings.append("以下代码在 bars.db 无行情，未计入：%s" % ",".join(missing))

    return {
        "ok": True,
        "as_of": src.get("as_of") or last,
        "price_end": str(tail.index[-1]),
        "n": len(avail),
        "weighting": "explicit" if weights else weighting,
        "weights": {c: round(float(w[c]), 6) for c in avail},
        "portfolio_vol_ann": vol.get("annualized_vol"),
        "downside_dev_ann": vol.get("downside_deviation_annualized"),
        "max_drawdown": (dd.get("worst") or {}).get("depth") if isinstance(dd, dict) else None,
        "current_drawdown": (dd.get("current") or {}).get("depth") if isinstance(dd, dict) else None,
        "drawdown_episodes": dd,
        "contributions": contrib,
        "correlation": {
            "avg_abs": corr.get("avg_pairwise_abs"),
            "max": (corr.get("max_pair") or {}).get("corr"),
            "pair": (corr.get("max_pair") or {}).get("symbols"),
            "beta_to_equal_weight": corr.get("beta_to_equal_weight"),
        },
        "diversification": rep.get("diversification") or {},
        "concentration": concentration,
        "warnings": warnings,
        "unpriced": missing,
        "sources": {"prices": "bars.db(qfq)", "holdings": src.get("source"),
                    "window_days": int(days)},
        "note": "等权口径（系统无逐票市值字段）；贡献之和=组合年化波动；只诊断不产生指令",
    }
