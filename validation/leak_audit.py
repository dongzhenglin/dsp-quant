# -*- coding: utf-8 -*-
r"""validation/leak_audit.py — 运行时前视/泄漏审计（滞后重放 / 截断重算 / 未来相关）

═══ 为什么（2026-11-27，awesome-quant 评审 P0-3）═══
本仓静态守卫很多（PIT、as_of、bar 重采样、数据边界），也有 `validation/regime_t1_recheck.py`
这类**一次性手工**对拍；但缺一个**通用**的运行时审计：
「把信号整体滞后 1 日再跑，收益是否显著变差？」「只用前 t 日重算，与全量算出的 t 日值是否一致？」
「信号和当日收益的相关性是不是异常高于与次日收益？」——`canli-backtest` / `lookahead-free` /
`Lacuna` / `pit-release-gate` 都在做这件事。

三个审计（互不替代）：
  A. `lagged_replay(returns, signal, lag=1)`
       同日口径 pnl_t = signal_t · ret_t（**可疑**）vs 滞后口径 pnl_t = signal_{t-1} · ret_t（正确）。
       若同日 Sharpe 明显高于滞后（且绝对值不低）⇒ 判"疑似前视"。
  B. `truncation_audit(build_fn, dates)`
       `build_fn(as_of)` 只允许用 <= as_of 的数据；把它对若干历史日的输出与"全量数据跑完后的同一日输出"
       相比，逐值必须一致；不一致 ⇒ 判"回填/前视"。
  C. `signal_ic_audit(signal, returns, horizon=1)`
       IC_next = corr(signal_t, ret_{t+1})；IC_same = corr(signal_t, ret_t)；
       若 IC_same 接近甚至超过 IC_next ⇒ 判"信号用了当日收盘之后的信息"。

边界：这是**诊断**，不是定罪；判红后要人工看数据管线。A 的"同日 Sharpe"在 T+1 开盘成交策略里
可能天然高（信号用收盘、成交在次日开盘），所以本工具把它标成 `SUSPECT` 而非 FAIL，需结合 B/C 看。
"""
from __future__ import annotations

import numpy as np
import pandas as pd

EPS = 1e-12


def _align(signal, returns) -> tuple[pd.DataFrame, pd.DataFrame]:
    s = pd.DataFrame(signal).astype(float).sort_index()
    r = pd.DataFrame(returns).astype(float).sort_index()
    idx = s.index.intersection(r.index)
    cols = s.columns.intersection(r.columns)
    if len(idx) < 3 or not len(cols):
        raise ValueError("signal/returns 无足够重叠（idx=%d, cols=%d）" % (len(idx), len(cols)))
    return s.loc[idx, cols], r.loc[idx, cols]


def _np_sharpe(x) -> float:
    x = np.asarray(x, float)
    x = x[np.isfinite(x)]
    if len(x) < 2 or x.std(ddof=1) == 0:
        return 0.0
    return float(x.mean() / x.std(ddof=1) * np.sqrt(252))


def lagged_replay(returns, signal, lag: int = 1) -> dict:
    """同日 vs 滞后 lag 日的多空/持仓收益对比。

    signal 视为**目标权重**（-1..1，或 0/1），returns 为同期日收益（同列）。
    """
    s, r = _align(signal, returns)
    pnl_same = (s * r).sum(axis=1)
    pnl_lag = (s.shift(lag) * r).sum(axis=1)
    sr_same, sr_lag = _np_sharpe(pnl_same), _np_sharpe(pnl_lag)
    suspect = bool(sr_same > 0.5 and sr_same > 1.5 * max(sr_lag, 0.1))
    return {"sharpe_same_day": round(sr_same, 4), "sharpe_lagged": round(sr_lag, 4),
            "ratio": round(sr_same / max(sr_lag, EPS), 3) if sr_lag > 0 else None,
            "verdict": "SUSPECT" if suspect else "OK",
            "n_days": int(len(s)), "lag": int(lag)}


def truncation_audit(build_fn, dates, full_fn=None) -> dict:
    """逐日截断重算：`build_fn(as_of)` 的输出必须与 `full_fn(as_of)` 完全一致。

    build_fn(as_of) 约定：只使用 <= as_of 的数据，返回该日的 pd.Series（index=标的）；
    full_fn 默认 = 全量数据跑完后按日切片的函数；不传则用 build_fn 在"最后一日"的输出做基线
    （此时只能检查 build_fn 自身是否随 as_of 变化，适合快速自检）。
    """
    ds = [pd.Timestamp(d) for d in dates]
    if not ds:
        raise ValueError("dates 为空")
    baseline_fn = full_fn or (lambda d: build_fn(pd.Timestamp(ds[-1])))
    bad, checked = [], 0
    for d in ds:
        a = build_fn(d)
        b = baseline_fn(d)
        a = pd.Series(a).astype(float).sort_index()
        b = pd.Series(b).astype(float).sort_index()
        common = a.index.intersection(b.index)
        if not len(common):
            bad.append({"date": str(d)[:10], "reason": "无共同标的"})
            continue
        diff = (a.loc[common] - b.loc[common]).abs()
        checked += len(common)
        mx = float(diff.max()) if len(diff) else 0.0
        if mx > 1e-9:
            bad.append({"date": str(d)[:10], "max_abs_diff": mx, "n": int((diff > 1e-9).sum())})
    return {"n_dates": len(ds), "n_values_checked": checked,
            "mismatch_dates": bad, "verdict": "LEAK" if bad else "OK"}


def signal_ic_audit(signal, returns, horizon: int = 1) -> dict:
    """IC_next vs IC_same：同日 IC 异常高 ⇒ 信号可能用了当日收益（前视）。"""
    s, r = _align(signal, returns)
    ic_next = s.corrwith(r.shift(-horizon), axis=1).mean()
    ic_same = s.corrwith(r, axis=1).mean()
    ic_prev = s.corrwith(r.shift(1), axis=1).mean()
    leak = bool(np.isfinite(ic_same) and np.isfinite(ic_next)
                and ic_same > 0.5 * max(ic_next, 0.0) and ic_same > 0.02)
    return {"ic_next": round(float(ic_next), 4), "ic_same": round(float(ic_same), 4),
            "ic_prev": round(float(ic_prev), 4), "verdict": "LEAK" if leak else "OK"}


def _selftest() -> int:
    tests = []

    def chk(name, ok, detail=""):
        tests.append((name, bool(ok), detail))

    rng = np.random.default_rng(4)
    idx = pd.bdate_range("2024-01-01", periods=300)
    ret = pd.DataFrame(rng.normal(0.0003, 0.01, (300, 5)), index=idx, columns=list("ABCDE"))
    # 泄漏信号：用当日收益当权重
    leak_sig = ret.copy()
    d_leak = lagged_replay(ret, leak_sig)
    chk("A1 同日收益当信号 ⇒ SUSPECT", d_leak["verdict"] == "SUSPECT", d_leak)
    # 正确信号：前一日收益
    ok_sig = ret.shift(1)
    d_ok = lagged_replay(ret, ok_sig)
    chk("A2 滞后一日信号 ⇒ OK", d_ok["verdict"] == "OK", d_ok)

    d_ic = signal_ic_audit(ret, ret)
    chk("A3 同日信号与当日收益 IC 高 ⇒ LEAK", d_ic["verdict"] == "LEAK", d_ic)
    d_ic2 = signal_ic_audit(ret.shift(1), ret)
    chk("A4 滞后信号 ⇒ IC 审计 OK", d_ic2["verdict"] == "OK", d_ic2)

    # 截断审计：正确 build_fn 只用 <= d 的数据
    full = ret.copy()

    def build(d):
        return full.loc[:d].iloc[-1]

    def baseline(d):
        return full.loc[:d].iloc[-1]

    d_tr = truncation_audit(build, idx[::40], full_fn=baseline)
    chk("A5 只用截至当日的数据 ⇒ 截断审计 OK", d_tr["verdict"] == "OK", d_tr)

    def peek(d):                       # 故意用全量最后一行（前视）
        return full.iloc[-1]

    d_tr2 = truncation_audit(build, idx[::40], full_fn=peek)
    chk("A6 偷看全量末日 ⇒ 截断审计 LEAK", d_tr2["verdict"] == "LEAK",
        {"n_bad": len(d_tr2["mismatch_dates"])})

    bad = sum(1 for _, ok, _ in tests if not ok)
    for name, ok, detail in tests:
        print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))
    print("PASS %d / FAIL %d" % (len(tests) - bad, bad))
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    raise SystemExit(_selftest())
