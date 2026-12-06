# -*- coding: utf-8 -*-
"""quantlab.analysis 自检：对**合成数据**跑一组手算可核对的断言。

``run() -> {"ok": int, "fail": int, "cases": [{"name", "ok", "detail"}...]}``
——单个 case 失败只记 ``fail``，**绝不抛出**（契约第 8 条）。

设计原则
--------
1. 期望值全部来自**独立的手算/独立公式**，不调用被测函数本身：
   ``metrics`` 的 Sharpe / Omega / 尾比由 literal 收益率数组独立算得；
   成交成本由"成交比例 × 波动 × sqrt(参与率)"手推；回撤区间由路径人工指出。
2. 数值可核对的地方用 ``1e-9`` 甚至 ``1e-12`` 容差；涉及 SLSQP 的地方用领域容差
   （Risk Parity 风险贡献相等 < 1e-4）。
3. 不起网络、不读仓库数据、不写 DB；唯一的文件写落在 ``tempfile`` 临时目录。
4. 总耗时 < 30 s（Monte Carlo 400 次、Bootstrap 300 次）。

来源：本文件为 quantlab 新写（无上游对应文件），断言对象全部移植自
HKUDS/Vibe-Trading（MIT，``agent/backtest/``，快照 2026-12-06）。
"""

# 移植自 HKUDS/Vibe-Trading (MIT) — agent/backtest/selftest.py @ 2026-12-06（本文件为 quantlab 新写，断言对象来自该目录）

from __future__ import annotations

import json
import math
import tempfile
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pandas as pd

# ─────────────────────────────────────────────────────────────────────────────
# 固定夹具（literal，不依赖 RNG 版本）
# ─────────────────────────────────────────────────────────────────────────────

#: 6 bar 权益曲线，初始资金 100：末值 110 → total_return 恰为 0.10。
EQUITY_6 = [102.0, 99.0, 105.0, 100.0, 108.0, 110.0]
INITIAL_6 = 100.0
#: 与 EQUITY_6 对应的逐 bar 收益率，写成分数以便手算进位。
RET_6 = np.array([1 / 50, -3 / 102, 6 / 99, -5 / 105, 8 / 100, 2 / 108])

#: 纯噪声 PnL：固定 seed=11 的 60 笔正态(0, 400) 的 literal（写成常量以锁定）。
NOISE_PNL = [
    13.68, 543.9, 489.89, -204.12, -119.19, -210.95, 227.89, -22.43, 298.75,
    -738.93, 626.62, -38.57, 272.15, -54.63, -151.64, 185.24, 329.81, -81.01,
    -61.11, 274.28, -348.14, -605.75, 157.99, -268.23, -768.14, -325.62,
    -187.04, -477.28, -596.99, 14.66, 358.9, -93.25, -297.44, 154.0, 286.89,
    -120.0, 217.87, 417.15, -82.78, -325.41, 139.06, 99.02, 439.53, -513.83,
    -264.65, -335.27, -693.61, 50.57, 211.12, -295.52, 554.26, 328.77, 250.95,
    160.68, 382.27, -532.79, 245.57, 241.11, -707.09, 138.81,
]
#: 植入优势 PnL：稳步抬升、步长平缓（顺序本身携带信息 → 置换检验应显著）。
EDGE_PNL = [
    50, 60, 55, 70, 65, 80, 75, 90, 85, 100, 95, 110, 105, 120, 115, 130, 125,
    140, 135, 150,
]
INITIAL_CAPITAL = 1_000_000.0


def _dates(n: int, start: str = "2024-01-01") -> pd.DatetimeIndex:
    return pd.date_range(start, periods=n, freq="B")


def _trade(pnl: float, when: pd.Timestamp, *, hold: float = 3.0, symbol: str = "X") -> Any:
    from quantlab.analysis.models import TradeRecord

    return TradeRecord(
        symbol=symbol,
        direction=1,
        entry_price=10.0,
        exit_price=11.0,
        entry_time=when,
        exit_time=when,
        size=100.0,
        leverage=1.0,
        pnl=float(pnl),
        pnl_pct=float(pnl) / 1000.0,
        exit_reason="signal",
        holding_bars=float(hold),
        commission=0.0,
    )


def _trades_from_pnls(pnls: list[float], *, start: str = "2024-01-01") -> list[Any]:
    idx = _dates(len(pnls), start)
    return [_trade(p, ts) for p, ts in zip(pnls, idx)]


def _equity_from_pnls(pnls: list[float], initial: float = INITIAL_CAPITAL) -> pd.Series:
    idx = _dates(len(pnls))
    return pd.Series(initial + np.cumsum(np.asarray(pnls, dtype=float)), index=idx)


def _all_finite(value: Any) -> bool:
    """Recursively assert every float/np-number in a payload is finite."""
    if isinstance(value, dict):
        return all(_all_finite(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return all(_all_finite(item) for item in value)
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return True
    if isinstance(value, (int, float, np.floating, np.integer)):
        return bool(math.isfinite(float(value)))
    return True


def _close(actual: float, expected: float, tol: float, what: str) -> None:
    if not math.isclose(float(actual), float(expected), rel_tol=0.0, abs_tol=tol):
        raise AssertionError(f"{what}: got {actual!r}, expected {expected!r} (atol {tol:g})")


# ─────────────────────────────────────────────────────────────────────────────
# metrics
# ─────────────────────────────────────────────────────────────────────────────


def case_metrics_calc() -> str:
    """6 bar 权益 + 3 笔交易：total_return / max_dd / sharpe / omega / 尾比。"""
    from quantlab.analysis.metrics import calc_metrics

    equity = pd.Series(EQUITY_6, index=_dates(6))
    trades = [_trade(10.0, _dates(6)[0], hold=2.0),
              _trade(-5.0, _dates(6)[2], hold=4.0),
              _trade(20.0, _dates(6)[4], hold=6.0)]
    metrics = calc_metrics(equity, trades, INITIAL_6, bars_per_year=252)

    # 手算：110/100-1
    _close(metrics["total_return"], 0.10, 1e-12, "total_return")
    # 手算：min((100-105)/105) = -1/21
    _close(metrics["max_drawdown"], -1.0 / 21.0, 1e-12, "max_drawdown")
    # 独立 Sharpe：mean/std(ddof=1)*sqrt(252)，收益率为上面的分数数组
    expected_sharpe = float(RET_6.mean() / RET_6.std(ddof=1) * np.sqrt(252))
    _close(metrics["sharpe"], expected_sharpe, 1e-9, "sharpe")
    if metrics["sharpe"] <= 0:
        raise AssertionError("sharpe sign: 正漂移路径的 Sharpe 必须为正")
    # 独立 Omega = 正超额质量 / 负超额质量（阈值 0）
    expected_omega = float(RET_6[RET_6 > 0].sum() / -RET_6[RET_6 < 0].sum())
    _close(metrics["omega_ratio"], expected_omega, 1e-9, "omega_ratio")
    # 独立尾比 = |P95| / |P5|
    expected_tail = float(abs(np.percentile(RET_6, 95)) / abs(np.percentile(RET_6, 5)))
    _close(metrics["tail_ratio"], expected_tail, 1e-9, "tail_ratio")
    # 其它必须存在的 key（与上游同名）
    for key in ("final_value", "annual_return", "calmar", "sortino", "win_rate",
                "profit_loss_ratio", "profit_factor", "max_consecutive_loss",
                "avg_holding_days", "trade_count", "benchmark_return",
                "excess_return", "information_ratio", "tracking_error",
                "benchmark_beta", "avg_turnover", "total_turnover",
                "return_skew", "return_kurtosis"):
        if key not in metrics:
            raise AssertionError(f"metrics 缺少上游 key: {key}")
    return (
        f"total_return={metrics['total_return']:.12f} max_dd={metrics['max_drawdown']:.12f} "
        f"sharpe={metrics['sharpe']:.6f} omega={metrics['omega_ratio']:.6f} "
        f"tail={metrics['tail_ratio']:.6f}"
    )


def case_metrics_trades_and_turnover() -> str:
    """profit_factor / win_rate / avg_turnover 的手算值（精确到 6 位小数）。"""
    from quantlab.analysis.metrics import calc_metrics

    idx = _dates(6)
    equity = pd.Series(EQUITY_6, index=idx)
    trades = [_trade(10.0, idx[0], hold=2.0),
              _trade(-5.0, idx[2], hold=4.0),
              _trade(20.0, idx[4], hold=6.0)]
    positions = pd.DataFrame(
        [[0.5, 0.5], [0.5, 0.5], [1.0, 0.0], [1.0, 0.0], [0.0, 1.0], [0.0, 1.0]],
        index=idx,
        columns=["A", "B"],
    )
    metrics = calc_metrics(equity, trades, INITIAL_6, bars_per_year=252, positions=positions)
    # 毛盈 30 / 毛亏 5
    _close(metrics["profit_factor"], 6.0, 1e-12, "profit_factor")
    _close(metrics["win_rate"], 2.0 / 3.0, 1e-12, "win_rate")
    # 换手 = 0.5*Σ|Δw|：首行 0.5、第三行 0.5、第五行 1.0 → 合计 2.0，均值 2/6
    _close(metrics["total_turnover"], 2.0, 1e-12, "total_turnover")
    _close(metrics["avg_turnover"], round(2.0 / 6.0, 6), 1e-12, "avg_turnover")
    _close(metrics["avg_holding_days"], 4.0, 1e-12, "avg_holding_days")
    return (
        f"pf={metrics['profit_factor']} win_rate={metrics['win_rate']:.6f} "
        f"total_turnover={metrics['total_turnover']} avg_turnover={metrics['avg_turnover']}"
    )


def case_period_returns_identity() -> str:
    """prod(1+r)-1 必须复现 equity[-1]/initial_cash-1。"""
    from quantlab.analysis.metrics import period_returns

    equity = pd.Series(EQUITY_6, index=_dates(6))
    returns = period_returns(equity, INITIAL_6)
    compounded = float(np.prod(1.0 + returns.to_numpy(dtype=float)) - 1.0)
    direct = float(equity.iloc[-1] / INITIAL_6 - 1.0)
    delta = abs(compounded - direct)
    if delta > 1e-12:
        raise AssertionError(
            f"period_returns 复利不一致: prod(1+r)-1={compounded!r} vs 直接={direct!r}"
        )
    # 首 bar 由现金种子定义：102/100-1
    _close(returns.iloc[0], 0.02, 1e-12, "首 bar 收益（现金种子）")
    return f"prod={compounded:.15f} direct={direct:.15f} |Δ|={delta:.2e}"


def case_win_rate_5trade() -> str:
    """5 笔已知答案：胜率 0.6、盈亏比 3.619、最大连续亏损 2、盈亏因子 5.4286。"""
    from quantlab.analysis.metrics import win_rate_and_stats

    idx = _dates(5)
    trades = [_trade(10.0, idx[0]), _trade(-5.0, idx[1]), _trade(-2.0, idx[2]),
              _trade(8.0, idx[3]), _trade(20.0, idx[4])]
    stats = win_rate_and_stats(trades)
    _close(stats["win_rate"], 0.6, 1e-12, "win_rate")
    # 毛盈 38 / 毛亏 7
    _close(stats["profit_factor"], round(38.0 / 7.0, 4), 1e-12, "profit_factor")
    # 平均盈 38/3 ÷ 平均亏 3.5
    _close(stats["profit_loss_ratio"], round((38.0 / 3.0) / 3.5, 4), 1e-12, "profit_loss_ratio")
    if stats["max_consecutive_loss"] != 2:
        raise AssertionError(f"max_consecutive_loss: got {stats['max_consecutive_loss']}, expect 2")
    return (
        f"win_rate={stats['win_rate']} profit_factor={stats['profit_factor']} "
        f"pl_ratio={stats['profit_loss_ratio']} max_consec_loss={stats['max_consecutive_loss']}"
    )


def case_metrics_degenerate_paths() -> str:
    """空权益曲线 → 全零指标；常数收益路径 → Sharpe 用 0 哨兵而非天文数字。"""
    from quantlab.analysis.metrics import calc_metrics

    empty = calc_metrics(pd.Series(dtype=float), [], 100.0)
    _close(empty["total_return"], 0.0, 1e-12, "空曲线 total_return")
    if empty["final_value"] != 100.0:
        raise AssertionError(f"空曲线 final_value 应回落到初始资金, got {empty['final_value']!r}")
    flat_equity = pd.Series([100.0] * 5, index=_dates(5))
    flat = calc_metrics(flat_equity, [], 100.0, bars_per_year=252)
    _close(float(flat["sharpe"]), 0.0, 1e-12, "常数路径 sharpe（退化哨兵）")
    _close(float(flat["max_drawdown"]), 0.0, 1e-12, "常数路径 max_drawdown")
    return f"empty.total_return=0 flat.sharpe={flat['sharpe']} flat.max_dd={flat['max_drawdown']}"


# ─────────────────────────────────────────────────────────────────────────────
# drawdowns / risk_xray
# ─────────────────────────────────────────────────────────────────────────────


def case_drawdown_two_episodes() -> str:
    """一条恰好 2 个回撤区间的路径：个数、峰/谷/恢复日期、深度、bar 数全部对上。"""
    from quantlab.analysis.drawdowns import describe_drawdown_episodes

    # 路径（含模型起点 1.0）：1.00 → 0.90（-10%）→ 0.95 → 1.00（恢复）
    #                    → 1.10 → 1.05（-4.545%）→ 1.10（恢复）
    idx = _dates(7)
    equity = pd.Series([1.00, 0.90, 0.95, 1.00, 1.10, 1.05, 1.10], index=idx)
    report = describe_drawdown_episodes(equity, initial_label="start", complete=True)
    if not report["available"]:
        raise AssertionError(f"区间应可用, got reason={report['reason']!r}")
    if report["total"] != 2:
        raise AssertionError(f"区间个数应为 2, got {report['total']}")
    if report["current"] is not None:
        raise AssertionError("两个区间都已恢复，current 必须为 None")
    first, second = report["items"]  # 依深度升序
    # 人工指定的 bar 位置（freq="B"，故第 4/5/6 个 bar 是 01-05/01-08/01-09）：
    #   区间 1：峰值 bar0 → 谷底 bar1（-10%）→ 恢复 bar3
    #   区间 2：峰值 bar4 → 谷底 bar5（-1/22）→ 恢复 bar6
    expected = [
        (0, 1, 3, -0.10, 3),
        (4, 5, 6, -1.0 / 22.0, 2),
    ]
    for item, (peak_i, trough_i, recovery_i, depth, duration) in zip((first, second), expected):
        if (item["peak"], item["trough"], item["recovery"]) != (
            str(idx[peak_i]), str(idx[trough_i]), str(idx[recovery_i])
        ):
            raise AssertionError(
                f"峰/谷/恢复日期不符: got {item['peak']}/{item['trough']}/{item['recovery']}, "
                f"expect bar {peak_i}/{trough_i}/{recovery_i} = "
                f"{idx[peak_i]}/{idx[trough_i]}/{idx[recovery_i]}"
            )
        _close(item["depth"], depth, 1e-12, "区间深度")
        if item["duration_bars"] != duration:
            raise AssertionError(f"区间 bar 数应为 {duration}, got {item['duration_bars']}")
    return (
        f"total={report['total']} depths=({first['depth']:.10f},{second['depth']:.10f}) "
        f"durations=({first['duration_bars']},{second['duration_bars']})"
    )


def case_drawdown_unrecovered() -> str:
    """窗口末仍在回撤中：区间 recovery=None，并被单独放入 current。"""
    from quantlab.analysis.drawdowns import describe_drawdown_episodes

    idx = _dates(3)
    equity = pd.Series([1.00, 0.95, 0.94], index=idx)
    report = describe_drawdown_episodes(equity, initial_label="start", complete=True)
    if report["total"] != 1:
        raise AssertionError(f"未恢复区间应为 1 个, got {report['total']}")
    item = report["items"][0]
    if item["recovery"] is not None:
        raise AssertionError(f"未恢复区间的 recovery 应为 None, got {item['recovery']!r}")
    if report["current"] != item:
        raise AssertionError("未恢复区间必须同时出现在 current 字段")
    _close(item["depth"], -0.06, 1e-12, "未恢复区间深度")
    return f"total=1 depth={item['depth']:.12f} recovery=None current=present"


def case_drawdown_recovery_rtol() -> str:
    """恢复容差：1e-7 的复合噪声不应挡住恢复，也不应在严格容差下被抹平。"""
    from quantlab.analysis.drawdowns import describe_drawdown_episodes

    idx = _dates(3)
    # 峰值 1.0 之后回撤 10%，再回到 1.0 - 1e-7（相差 1e-7）
    equity = pd.Series([0.90, 0.95, 1.0 - 1e-7], index=idx)
    strict = describe_drawdown_episodes(
        equity, initial_label="start", complete=True, recovery_rtol=1e-12
    )
    loose = describe_drawdown_episodes(
        equity, initial_label="start", complete=True, recovery_rtol=1e-6
    )
    if not strict["items"] or strict["items"][0]["recovery"] is not None:
        raise AssertionError("严格容差下 1e-7 的缺口不应算恢复")
    if strict["current"] is None:
        raise AssertionError("严格容差下该区间应保持未恢复")
    if not loose["items"] or loose["items"][0]["recovery"] is None:
        raise AssertionError("1e-6 容差下 1e-7 的缺口应算作已恢复")
    if loose["current"] is not None:
        raise AssertionError("宽容差下区间已恢复，current 必须为 None")
    return (
        f"rtol=1e-12 → recovery=None; rtol=1e-6 → recovery={loose['items'][0]['recovery']}"
    )


def _risk_xray_fixture() -> tuple[pd.DataFrame, dict[str, float]]:
    """3 资产价格面板：B 与 A 高度同向，C 是 A 的对冲腿。"""
    rng = np.random.default_rng(0)
    n = 120
    a = rng.normal(0.0005, 0.01, n)
    b = a + rng.normal(0.0, 0.002, n)
    c = -a + rng.normal(0.0, 0.002, n)
    returns = np.column_stack([a, b, c])
    closes = pd.DataFrame(
        100.0 * np.exp(np.cumsum(returns, axis=0)),
        index=_dates(n),
        columns=["A", "B", "C"],
    )
    return closes, {"A": 0.4, "B": 0.4, "C": 0.2}


def case_risk_xray_contributions() -> str:
    """Euler 风险贡献之和 == 组合年化波动（1e-8），且对冲腿贡献为负。"""
    from quantlab.analysis.risk_xray import compute_risk_xray

    closes, weights = _risk_xray_fixture()
    report = compute_risk_xray(closes, weights)
    contributions = report["risk_contributions"]
    if contributions["status"] != "ok":
        raise AssertionError(f"风险贡献状态应为 ok, got {contributions['status']!r}")
    total = sum(row["risk_contribution"] for row in contributions["assets"])
    vol = contributions["annualized_volatility"]
    if abs(total - vol) > 1e-8:
        raise AssertionError(f"Σ风险贡献={total!r} 与组合年化波动={vol!r} 不一致（>1e-8）")
    hedge = next(row for row in contributions["assets"] if row["symbol"] == "C")
    if hedge["risk_contribution"] is None or hedge["risk_contribution"] >= 0.0:
        raise AssertionError(f"对冲腿 C 的风险贡献应为负, got {hedge['risk_contribution']!r}")
    if hedge["contribution_pct"] >= 0.0:
        raise AssertionError(f"对冲腿 C 的风险占比应为负, got {hedge['contribution_pct']!r}")
    return (
        f"Σrc={total:.12f} ann_vol={vol:.12f} |Δ|={abs(total - vol):.2e} "
        f"C_rc={hedge['risk_contribution']:.6f}"
    )


def case_risk_xray_sections_and_json() -> str:
    """x-ray 各分区齐全、可严格 JSON 化，且回撤区间挂在 drawdown 下。"""
    from quantlab.analysis.risk_xray import compute_risk_xray, write_risk_xray

    closes, weights = _risk_xray_fixture()
    report = compute_risk_xray(closes, weights)
    for section in ("inputs", "concentration", "exposure", "volatility",
                    "risk_contributions", "drawdown", "tail_risk",
                    "diversification", "correlation", "skipped", "warnings"):
        if section not in report:
            raise AssertionError(f"x-ray 缺少分区: {section}")
    episodes = report["drawdown"]["episodes"]
    if not episodes["available"]:
        raise AssertionError(f"回撤区间应可用, got {episodes['reason']!r}")
    # 严格 JSON：NaN/Inf 必须已被 _finite 清掉
    json.dumps(report, allow_nan=False)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "nested" / "xray.json"
        write_risk_xray(path, report)
        reread = json.loads(path.read_text(encoding="utf-8"))
        if set(reread) != set(report):
            raise AssertionError("write_risk_xray 回读的 key 集合与内存报告不一致")
    return (
        f"sections={len(report)} episodes={episodes['total']} "
        f"max_dd={report['drawdown']['max_drawdown']:.6f}"
    )


# ─────────────────────────────────────────────────────────────────────────────
# validation
# ─────────────────────────────────────────────────────────────────────────────


def case_validation_monte_carlo() -> str:
    """纯噪声 → p 值不显著；植入优势 → p 值显著（相同 seed 与参数）。"""
    from quantlab.analysis.validation import monte_carlo_test

    noise = monte_carlo_test(
        _trades_from_pnls(NOISE_PNL), INITIAL_CAPITAL, n_simulations=400, seed=42
    )
    edge = monte_carlo_test(
        _trades_from_pnls(EDGE_PNL), INITIAL_CAPITAL, n_simulations=400, seed=42
    )
    for name, result in (("noise", noise), ("edge", edge)):
        if "error" in result:
            raise AssertionError(f"{name} Monte Carlo 返回 error: {result['error']}")
        for key in ("actual_sharpe", "p_value_sharpe", "p_value_max_dd",
                    "simulated_sharpe_mean", "simulated_sharpe_p95",
                    "n_simulations", "n_trades", "sharpe_samples"):
            if key not in result:
                raise AssertionError(f"{name} Monte Carlo 缺少 key: {key}")
        if not _all_finite({k: v for k, v in result.items() if k != "sharpe_samples"}):
            raise AssertionError(f"{name} Monte Carlo 输出含非有限值")
    if noise["p_value_sharpe"] <= 0.2:
        raise AssertionError(
            f"纯噪声 p={noise['p_value_sharpe']} 应在不显著区（>0.2）"
        )
    if edge["p_value_sharpe"] >= 0.05:
        raise AssertionError(
            f"植入优势 p={edge['p_value_sharpe']} 应显著（<0.05）"
        )
    return (
        f"noise p={noise['p_value_sharpe']} sharpes={noise['actual_sharpe']} | "
        f"edge p={edge['p_value_sharpe']} sharpes={edge['actual_sharpe']}"
    )


def case_validation_bootstrap_and_walk_forward() -> str:
    """Bootstrap CI 与 Walk-Forward 一致性：噪声不显著、植入优势稳定为正。"""
    from quantlab.analysis.validation import (
        bootstrap_sharpe_ci,
        walk_forward_analysis,
    )

    noise_trades = _trades_from_pnls(NOISE_PNL)
    edge_trades = _trades_from_pnls(EDGE_PNL)
    noise_eq = _equity_from_pnls(NOISE_PNL)
    edge_eq = _equity_from_pnls(EDGE_PNL)

    noise_boot = bootstrap_sharpe_ci(
        noise_eq, n_bootstrap=300, seed=42, initial_capital=INITIAL_CAPITAL
    )
    edge_boot = bootstrap_sharpe_ci(
        edge_eq, n_bootstrap=300, seed=42, initial_capital=INITIAL_CAPITAL
    )
    for name, result in (("noise", noise_boot), ("edge", edge_boot)):
        if "error" in result:
            raise AssertionError(f"{name} bootstrap 返回 error: {result['error']}")
        for key in ("observed_sharpe", "ci_lower", "ci_upper", "median_sharpe",
                    "prob_positive", "confidence", "n_bootstrap"):
            if key not in result:
                raise AssertionError(f"{name} bootstrap 缺少 key: {key}")
        if not _all_finite({k: v for k, v in result.items() if k != "sharpe_samples"}):
            raise AssertionError(f"{name} bootstrap 输出含非有限值")
        if not (result["ci_lower"] <= result["median_sharpe"] <= result["ci_upper"]):
            raise AssertionError(f"{name} bootstrap 分位数未落在 CI 内")
    if noise_boot["prob_positive"] >= 0.9:
        raise AssertionError(
            f"纯噪声正 Sharpe 概率 {noise_boot['prob_positive']} 不应接近 1"
        )
    if edge_boot["prob_positive"] <= 0.95 or edge_boot["ci_lower"] <= 0.0:
        raise AssertionError(
            f"植入优势 bootstrap 应显著为正: prob={edge_boot['prob_positive']}, "
            f"ci_lower={edge_boot['ci_lower']}"
        )

    noise_wf = walk_forward_analysis(
        noise_eq, noise_trades, n_windows=5, initial_capital=INITIAL_CAPITAL
    )
    edge_wf = walk_forward_analysis(
        edge_eq, edge_trades, n_windows=5, initial_capital=INITIAL_CAPITAL
    )
    for name, result in (("noise", noise_wf), ("edge", edge_wf)):
        if "error" in result:
            raise AssertionError(f"{name} walk-forward 返回 error: {result['error']}")
        for key in ("analysis_type", "n_windows", "windows", "profitable_windows",
                    "consistency_rate", "return_mean", "return_std",
                    "sharpe_mean", "sharpe_std"):
            if key not in result:
                raise AssertionError(f"{name} walk-forward 缺少 key: {key}")
        if not _all_finite({k: v for k, v in result.items() if k != "windows"}):
            raise AssertionError(f"{name} walk-forward 输出含非有限值")
        if len(result["windows"]) != 5:
            raise AssertionError(f"{name} 窗口数应为 5, got {len(result['windows'])}")
    if noise_wf["consistency_rate"] > 0.6:
        raise AssertionError(
            f"纯噪声 OOS 一致率 {noise_wf['consistency_rate']} 不应偏高"
        )
    if edge_wf["consistency_rate"] < 1.0:
        raise AssertionError(
            f"植入优势每个窗口都应盈利, got {edge_wf['consistency_rate']}"
        )
    return (
        f"noise prob_pos={noise_boot['prob_positive']} cons={noise_wf['consistency_rate']} | "
        f"edge prob_pos={edge_boot['prob_positive']} cons={edge_wf['consistency_rate']} "
        f"ci=[{edge_boot['ci_lower']},{edge_boot['ci_upper']}]"
    )


def case_validation_dispatcher_and_writer() -> str:
    """run_validation 三分支齐全；writer 把非有限值落成 null 且严格 JSON。"""
    from quantlab.analysis.validation import (
        run_validation,
        write_validation_json,
    )

    pnls = EDGE_PNL
    results = run_validation(
        {
            "validation": {
                "monte_carlo": {"n_simulations": 200, "seed": 7},
                "bootstrap": {"n_bootstrap": 100, "confidence": 0.9, "seed": 7},
                "walk_forward": {"n_windows": 4},
            }
        },
        _equity_from_pnls(pnls),
        _trades_from_pnls(pnls),
        INITIAL_CAPITAL,
        252,
    )
    for key in ("monte_carlo", "bootstrap", "walk_forward"):
        if key not in results:
            raise AssertionError(f"run_validation 缺少分支: {key}")
        if "error" in results[key]:
            raise AssertionError(f"run_validation[{key}] 返回 error: {results[key]['error']}")

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "artifacts" / "validation.json"
        payload = write_validation_json(
            path, {"ok": 1.0, "bad": float("nan"), "worse": float("inf")}
        )
        if payload["bad"] is not None or payload["worse"] is not None:
            raise AssertionError("writer 应把非有限值转成 null")
        on_disk = json.loads(path.read_text(encoding="utf-8"))
        if on_disk["bad"] is not None or on_disk["worse"] is not None:
            raise AssertionError("落盘 JSON 里的非有限值应为 null")
        if "NaN" in path.read_text(encoding="utf-8"):
            raise AssertionError("落盘 JSON 不得出现裸 NaN token")
    return "branches=monte_carlo,bootstrap,walk_forward writer: nan→null"


# ─────────────────────────────────────────────────────────────────────────────
# optimizers
# ─────────────────────────────────────────────────────────────────────────────

#: 4 资产目标协方差（年化波动 20/15/30/10%，相关性手工指定）。
_OPT_VOLS = np.array([0.20, 0.15, 0.30, 0.10])
_OPT_CORR = np.array(
    [
        [1.00, 0.30, 0.15, 0.05],
        [0.30, 1.00, 0.20, 0.10],
        [0.15, 0.20, 1.00, 0.25],
        [0.05, 0.10, 0.25, 1.00],
    ]
)
_OPT_COV = np.outer(_OPT_VOLS, _OPT_VOLS) * _OPT_CORR
_OPT_CODES = ["A", "B", "C", "D"]


def _opt_returns() -> pd.DataFrame:
    """由目标协方差的 Cholesky 因子生成的确定性收益矩阵（含小正漂移）。"""
    rng = np.random.default_rng(7)
    factor = np.linalg.cholesky(_OPT_COV)
    draws = rng.standard_normal((120, 4)) @ factor.T
    draws += np.array([0.0006, 0.0002, 0.0004, 0.0001])
    return pd.DataFrame(draws, index=_dates(120), columns=_OPT_CODES)


def case_optimizers_bounds() -> str:
    """5 个优化器：权重和为 1、落在 [0,1]、单票上限生效。"""
    from quantlab.analysis.optimizers import (
        equal_volatility,
        max_diversification,
        mean_variance,
        risk_parity,
        turnover_aware,
    )

    ret = _opt_returns()
    dates = ret.index
    pos = pd.DataFrame(1.0, index=dates, columns=_OPT_CODES)
    cases = [
        ("equal_volatility", equal_volatility, {}),
        ("max_diversification", max_diversification, {}),
        ("mean_variance", mean_variance, {}),
        ("risk_parity", risk_parity, {}),
        ("turnover_aware", turnover_aware, {"max_per_name": 0.4}),
    ]
    details = []
    for name, module, kwargs in cases:
        out = module.optimize(ret, pos, dates, lookback=60, **kwargs)
        weights = out.iloc[-1].to_numpy(dtype=float)
        if abs(weights.sum() - 1.0) > 1e-7:
            raise AssertionError(f"{name}: 权重和 {weights.sum()!r} != 1")
        if (weights < -1e-9).any() or (weights > 1.0 + 1e-9).any():
            raise AssertionError(f"{name}: 权重越界 {weights!r}")
        if not np.isfinite(weights).all():
            raise AssertionError(f"{name}: 权重含非有限值")
        if name == "turnover_aware" and weights.max() > 0.4 + 1e-7:
            raise AssertionError(f"{name}: 单票上限 0.4 被突破, max={weights.max()!r}")
        details.append(f"{name}={np.round(weights, 4).tolist()}")
    return " ; ".join(details)


def case_risk_parity_equal_contributions() -> str:
    """风险平价：各资产风险贡献相等（相对偏差 < 1e-4）。"""
    from quantlab.analysis.optimizers.risk_parity import RiskParityOptimizer

    weights = RiskParityOptimizer()._calc_weights({"cov": _OPT_COV})
    contributions = weights * (_OPT_COV @ weights)
    variance = float(weights @ _OPT_COV @ weights)
    relative = np.abs(contributions / variance - 0.25)
    worst = float(relative.max())
    if worst >= 1e-4:
        raise AssertionError(f"风险贡献未对齐: 最大相对偏差 {worst:.3e} (>=1e-4)")
    return f"w={np.round(weights, 6).tolist()} max_rel_dev={worst:.3e}"


def case_max_diversification_beats_min_variance() -> str:
    """最大分散化的分散化比率必须高于最小方差组合。"""
    from scipy.optimize import minimize

    from quantlab.analysis.optimizers.max_diversification import (
        MaxDiversificationOptimizer,
    )

    vols = np.sqrt(np.diag(_OPT_COV))

    def ratio(w: np.ndarray) -> float:
        return float(w @ vols / np.sqrt(w @ _OPT_COV @ w))

    min_var = minimize(
        lambda w: float(w @ _OPT_COV @ w),
        np.full(4, 0.25),
        method="SLSQP",
        bounds=[(0.0, 1.0)] * 4,
        constraints={"type": "eq", "fun": lambda w: float(w.sum() - 1.0)},
        options={"maxiter": 500, "ftol": 1e-14},
    )
    if not min_var.success:
        raise AssertionError(f"自算最小方差失败: {min_var.message}")
    max_div = MaxDiversificationOptimizer()._calc_weights({"cov": _OPT_COV})
    dr_div, dr_min = ratio(max_div), ratio(min_var.x)
    if not dr_div > dr_min:
        raise AssertionError(f"最大分散化比率 {dr_div!r} 未超过最小方差 {dr_min!r}")
    return f"DR_maxdiv={dr_div:.6f} > DR_minvar={dr_min:.6f}"


# ─────────────────────────────────────────────────────────────────────────────
# signal_timing
# ─────────────────────────────────────────────────────────────────────────────

_LOOKAHEAD_SOURCE = '''
class SignalEngine:
    def generate(self, data):
        raw = data["close"]
        return raw.shift(1)
'''

_CAUSAL_SOURCE = '''
class SignalEngine:
    def generate(self, data):
        momentum = data["close"].pct_change(5)
        target = data["close"] * 0 + momentum
        return target.fillna(0.0)
'''


def case_signal_timing() -> str:
    """返回值上多出来的 shift 被判违规；因果信号通过；声明的额外延迟通过。"""
    from quantlab.analysis.signal_timing import output_delays, validate_signal_timing

    if output_delays(_LOOKAHEAD_SOURCE) != {1}:
        raise AssertionError(
            f"前瞻信号应被识别为 shift 1 bar, got {output_delays(_LOOKAHEAD_SOURCE)}"
        )
    if output_delays(_CAUSAL_SOURCE):
        raise AssertionError(
            f"因果信号不应带有输出位移, got {output_delays(_CAUSAL_SOURCE)}"
        )
    with tempfile.TemporaryDirectory() as tmp:
        lookahead_path = Path(tmp) / "lookahead_engine.py"
        lookahead_path.write_text(_LOOKAHEAD_SOURCE, encoding="utf-8")
        causal_path = Path(tmp) / "causal_engine.py"
        causal_path.write_text(_CAUSAL_SOURCE, encoding="utf-8")
        try:
            validate_signal_timing(lookahead_path)
        except ValueError as exc:
            if "signal_timing_double_delay" not in str(exc):
                raise AssertionError(f"违规报错信息不含契约关键词: {exc}") from None
        else:
            raise AssertionError("前瞻信号没有被 validate_signal_timing 判违规")
        # 因果信号：不抛
        validate_signal_timing(causal_path)
        # 显式声明的额外延迟：不抛
        validate_signal_timing(lookahead_path, intentional_delay=1)
    return "lookahead→flagged(shift 1), causal→pass, intentional_delay=1→pass"


# ─────────────────────────────────────────────────────────────────────────────
# constraints / rebalance_mask
# ─────────────────────────────────────────────────────────────────────────────


def case_constraints_roundtrip() -> str:
    """约束层：单票上限 pro-rata 再分配（手算 [0.4,0.4,0.2]）、下限、分组上限、幂等。"""
    from quantlab.analysis.constraints import apply_constraints_frame, load_constraints

    idx = _dates(2)
    frame = pd.DataFrame(
        [[0.6, 0.3, 0.1], [0.5, 0.25, 0.25]], index=idx, columns=["A", "B", "C"]
    )
    specs = load_constraints(
        {"constraints": [{"type": "max_weight", "cap": 0.4}, {"type": "min_weight", "floor": 0.1}]}
    )
    out = apply_constraints_frame(frame, specs)
    expected_first = np.array([0.4, 0.4, 0.2])
    _close(out.iloc[0, 0], expected_first[0], 1e-12, "首行 A 上限")
    _close(out.iloc[0, 1], expected_first[1], 1e-12, "首行 B 再分配")
    _close(out.iloc[0, 2], expected_first[2], 1e-12, "首行 C 再分配")
    if (out.to_numpy() > 0.4 + 1e-12).any():
        raise AssertionError("上限 0.4 被突破")
    if (out.to_numpy() < 0.1 - 1e-12).any():
        raise AssertionError("下限 0.1 被突破")
    # 幂等：再施加一次不变
    again = apply_constraints_frame(out, specs)
    if not np.allclose(again.to_numpy(), out.to_numpy(), atol=1e-12):
        raise AssertionError("约束层不是幂等的")
    # 分组上限：tech = A+B，cap 0.6 → 0.8 缩放为 0.6
    grouped = apply_constraints_frame(
        frame.iloc[[0]],
        load_constraints(
            {"constraints": [{"type": "group_exposure",
                              "groups": {"A": "tech", "B": "tech", "C": "energy"},
                              "caps": {"tech": 0.6}}]}
        ),
    )
    _close(grouped.iloc[0, 0] + grouped.iloc[0, 1], 0.6, 1e-12, "tech 组暴露")
    # 校验：非法上限必须报错（round-trip 的另一半）
    for bad in (1.5, 0.0, True, "junk"):
        try:
            load_constraints({"constraints": [{"type": "max_weight", "cap": bad}]})
        except ValueError:
            continue
        raise AssertionError(f"非法 cap={bad!r} 未被拒绝")
    return (
        f"row0={np.round(out.iloc[0].to_numpy(), 6).tolist()} "
        f"row1={np.round(out.iloc[1].to_numpy(), 6).tolist()} tech=0.6 idempotent"
    )


def case_rebalance_mask_roundtrip() -> str:
    """再平衡契约：偏移别名 / ISO 日期表往返一致，且落在真实 bar 上。"""
    from quantlab.analysis.rebalance_mask import (
        resolve_rebalance_dates,
        validate_rebalance_mask,
    )

    dates = pd.date_range("2024-01-01", periods=25, freq="B")
    if validate_rebalance_mask("W-FRI") != "W-FRI":
        raise AssertionError("偏移别名往返应保持不变")
    weekly = resolve_rebalance_dates("W-FRI", dates)
    if not weekly:
        raise AssertionError("W-FRI 应至少解析出一个执行日")
    if not weekly <= set(dates):
        raise AssertionError("解析结果必须是真实交易日")
    explicit = ["2024-01-03", "2024-01-10"]
    resolved = resolve_rebalance_dates(explicit, dates)
    if resolved != {pd.Timestamp("2024-01-03"), pd.Timestamp("2024-01-10")}:
        raise AssertionError(f"ISO 日期表解析结果不符: {sorted(resolved)}")
    if validate_rebalance_mask(explicit) != explicit:
        raise AssertionError("ISO 日期表往返应保持不变")
    # 非法输入必须被拒绝
    for bad in ("", "junk-alias", [], ["2024-1-3"]):
        try:
            validate_rebalance_mask(bad)
        except ValueError:
            continue
        raise AssertionError(f"非法 rebalance_mask={bad!r} 未被拒绝")
    return (
        f"weekly={len(weekly)} bars, explicit={sorted(str(x.date()) for x in resolved)}"
    )


# ─────────────────────────────────────────────────────────────────────────────
# run_card / benchmark / factor_costs / correlation / regime
# ─────────────────────────────────────────────────────────────────────────────


def case_run_card_write_read() -> str:
    """运行卡：写到临时目录、回读、必需 key 齐全、严格 JSON。"""
    from quantlab.analysis.run_card import (
        SCHEMA_VERSION,
        default_run_cards_dir,
        write_run_card,
    )

    default_dir = default_run_cards_dir()
    if default_dir.parts[-3:] != ("output", "quantlab", "run_cards"):
        raise AssertionError(f"默认输出目录不在 output/quantlab/run_cards 下: {default_dir}")

    config = {
        "codes": ["600000.SH"],
        "start_date": "2024-01-01",
        "end_date": "2024-06-30",
        "interval": "1D",
        "engine": "daily",
        "initial_cash": INITIAL_CAPITAL,
        "source": "tushare",
    }
    metrics = {"total_return": 0.1234, "sharpe": 1.5, "max_drawdown": -0.08}
    with tempfile.TemporaryDirectory() as tmp:
        run_dir = Path(tmp) / "run_001"
        card = write_run_card(config, metrics, run_dir)
        if not (run_dir / "run_card.json").exists() or not (run_dir / "run_card.md").exists():
            raise AssertionError("run_card.json / run_card.md 未写出")
        on_disk = json.loads((run_dir / "run_card.json").read_text(encoding="utf-8"))
        for key in ("schema_version", "generated_at", "run_dir", "backtest",
                    "reproducibility", "data_sources", "metrics", "warnings",
                    "model_provenance", "artifacts"):
            if key not in on_disk:
                raise AssertionError(f"run card 缺少必需 key: {key}")
        if on_disk["schema_version"] != SCHEMA_VERSION:
            raise AssertionError("schema_version 与常量不一致")
        if on_disk["metrics"]["total_return"] != metrics["total_return"]:
            raise AssertionError("回读的指标与写入不一致")
        if on_disk["backtest"]["codes"] != config["codes"]:
            raise AssertionError("回读的 backtest 摘要与配置不一致")
        if card != on_disk:
            raise AssertionError("write_run_card 返回值与落盘内容不一致")
        if "NaN" in (run_dir / "run_card.json").read_text(encoding="utf-8"):
            raise AssertionError("run card 不得出现裸 NaN token")
    return f"keys={len(on_disk)} schema={on_disk['schema_version']} default_dir={default_dir.name}"


def case_benchmark_pure_frames() -> str:
    """基准纯帧计算：买入持有 = 末/初-1；窗口内收益按窗口首 bar 定价。"""
    from quantlab.analysis.benchmark import (
        benchmark_from_prices,
        buy_and_hold_return,
        default_benchmark,
    )

    idx = _dates(6)
    closes = np.array([100.0, 101.0, 99.0, 102.0, 104.0, 110.0])
    prices = pd.DataFrame({"close": closes, "open": closes * 0.99}, index=idx)
    result = benchmark_from_prices("000300.SH", prices)
    if result is None:
        raise AssertionError("benchmark_from_prices 不应返回 None")
    _close(result.total_ret, 110.0 / 100.0 - 1.0, 1e-12, "基准买入持有")
    _close(buy_and_hold_return(prices["close"]), 0.10, 1e-12, "buy_and_hold_return")
    window = idx[2:]
    over = result.total_return_over(window)
    # 窗口内买入价 = 窗口首 bar 的开盘价 99 * 0.99，末值 110
    _close(over, 110.0 / (99.0 * 0.99) - 1.0, 1e-12, "窗口内买入持有")
    # 全部代码同一市场才给默认基准；混合市场返回 None
    if default_benchmark(["600000.SH", "000001.SZ"]) != "000300.SH":
        raise AssertionError("A 股默认基准应为 000300.SH")
    if default_benchmark(["600000.SH", "AAPL"]) is not None:
        raise AssertionError("混合市场不应给默认基准")
    if default_benchmark(["BTC-USDT"]) != "BTC-USDT":
        raise AssertionError("加密默认基准应为 BTC-USDT")
    return f"total_ret={result.total_ret:.6f} window_ret={over:.6f} default=a_share:000300.SH"


def case_factor_costs_hand_calc() -> str:
    """成本手算：ADV 容量上限 0.1、点差 5bp、sqrt 冲击；缺失 ADV 不得变 NaN。"""
    from quantlab.analysis.factor_costs import (
        DEFAULT_SLIPPAGE_BPS,
        apply_adv_capacity,
        rebalance_cost,
    )

    target = pd.Series({"A": 0.5})
    current = pd.Series({"A": 0.0})
    adv = pd.Series({"A": 1_000_000.0})
    capital = 1_000_000.0
    # 参与率上限 10% × ADV/capital = 0.1 → 只能建到 0.1，缺口 0.4 结转
    capacity = apply_adv_capacity(target, current, adv, capital, 0.10)
    _close(capacity.achieved_weights["A"], 0.10, 1e-12, "ADV 容量后的权重")
    _close(capacity.unfilled_weights["A"], 0.40, 1e-12, "未成交权重")
    if capacity.capped_symbols != ("A",):
        raise AssertionError(f"capped_symbols 应为 ('A',), got {capacity.capped_symbols!r}")

    cost, _ = rebalance_cost(
        target, current, capital, periods_per_year=252, adv_value=adv,
        max_participation=0.10, impact_model="sqrt", slippage_bps=DEFAULT_SLIPPAGE_BPS,
        impact_coefficient=0.1, volatility=0.2,
    )
    # 手算：成交 0.1 → 点差 0.1*5/10000 = 5e-5
    spread = 0.1 * DEFAULT_SLIPPAGE_BPS / 10_000.0
    # 手算：0.1 * 0.1(系数) * 0.2(波动) * sqrt(0.1)(参与率) = 6.3246e-4
    impact = 0.1 * 0.1 * 0.2 * math.sqrt(0.10)
    _close(cost.impact_cost, spread + impact, 1e-12, "冲击+点差成本")
    _close(cost.turnover, 0.10, 1e-12, "成交换手")
    _close(cost.unfilled_turnover, 0.40, 1e-12, "未成交换手")

    # 上游缺陷：ADV 缺失 → participation = NaN → 整笔成本 NaN。这里必须为有限值。
    nan_cost, _ = rebalance_cost(
        target, current, capital, periods_per_year=252,
        adv_value=pd.Series({"A": float("nan")}),
        impact_model="sqrt", volatility=0.2,
    )
    if not math.isfinite(nan_cost.total_cost):
        raise AssertionError(f"ADV 缺失时成本应为有限值, got {nan_cost.total_cost!r}")
    _close(nan_cost.impact_cost, 0.0, 1e-12, "ADV 缺失时冲击成本应为 0")
    return (
        f"spread={spread:.3e} impact={impact:.6e} total={cost.impact_cost:.6e} "
        f"nan_adv_total={nan_cost.total_cost}"
    )


def case_correlation_matrix() -> str:
    """相关矩阵：完全同向 → 1.0、反向 → 接近 -1、标签排序、窗口截断。"""
    from quantlab.analysis.correlation import (
        compute_correlation_analysis,
        compute_correlation_matrix,
        infer_market,
    )

    idx = _dates(60)
    base = 100.0 * np.cumprod(1.0 + 0.01 * np.sin(np.arange(60) / 3.0))
    frames = {
        "A": pd.DataFrame({"close": base}, index=idx),
        "B": pd.DataFrame({"close": base * 2.0}, index=idx),
        "C": pd.DataFrame({"close": 1.0 / base}, index=idx),
    }
    result = compute_correlation_matrix(frames, days=40)
    if result["labels"] != ["A", "B", "C"]:
        raise AssertionError(f"标签应排序, got {result['labels']}")
    if result["window"] != 40:
        raise AssertionError("window 应回显")
    corr_ab = result["matrix"][0][1]
    corr_ac = result["matrix"][0][2]
    _close(corr_ab, 1.0, 1e-9, "同向资产相关（应为 1）")
    if not corr_ac < -0.9:
        raise AssertionError(f"反向资产相关应 < -0.9, got {corr_ac!r}")
    if result["matrix"][1][0] != corr_ab:
        raise AssertionError("相关矩阵必须对称")
    analysis = compute_correlation_analysis(frames, days=40, include_regime=True)
    if analysis["errors"]:
        raise AssertionError(f"correlation analysis 不应有错误: {analysis['errors']}")
    if analysis["coverage"]["observations"] != 40:
        raise AssertionError(
            f"覆盖度观测数应为窗口 40, got {analysis['coverage']['observations']}"
        )
    if analysis["regime"] is None:
        raise AssertionError("include_regime=True 时应返回 regime 时间线")
    expected_markets = {
        "600000.SH": "a_share",
        "0700.HK": "hk_equity",
        "BTC-USDT": "crypto",
        "SPY": "us_equity",
        "GC=F": "futures",
        "XAUUSD=X": "forex",
        "000001": "a_share",
        "700": "hk_equity",
    }
    for code, market in expected_markets.items():
        if infer_market(code) != market:
            raise AssertionError(f"infer_market({code!r}) = {infer_market(code)!r}, expect {market!r}")
    return f"corr(A,B)={corr_ab} corr(A,C)={corr_ac} markets_ok={len(expected_markets)}"


def case_regime_timeline() -> str:
    """regime 状态机：滞回死区手算；同向篮子 → 边密度 1 → FUSED；注入帧可复现。"""
    from quantlab.analysis.regime import compute_regime_timeline, detect_regimes

    # 密度 0×5 → 1×5 → 0×5，平滑窗 5（尾部均值、min_periods=1）手算：
    #   i=5..12 的平滑值 = .2 .6 .6 .8 1.0 .8 .6 .4
    #   → 自 i=8（0.8 ≥ enter 0.65）翻 FUSED，i=12（0.4 ≤ exit 0.45）翻回
    density = pd.Series([0.0] * 5 + [1.0] * 5 + [0.0] * 5, index=_dates(15))
    states = detect_regimes(density, smooth_window=5, enter_threshold=0.65, exit_threshold=0.45)
    fused = states["fused"].tolist()
    expected_fused = [0] * 8 + [1, 1, 1, 1] + [0] * 3
    if fused != expected_fused:
        raise AssertionError(f"滞回状态不符: got {fused}, expect {expected_fused}")

    idx = _dates(150)
    base = 100.0 * np.cumprod(1.0 + 0.01 * np.sin(np.arange(150) / 2.0))
    frames = {
        code: pd.DataFrame({"close": base * scale}, index=idx)
        for code, scale in (("A", 1.0), ("B", 2.0), ("C", 0.5))
    }
    timeline = compute_regime_timeline(
        ["A", "B", "C"], days=20, corr_window=30, price_series=frames
    )
    if len(timeline["dates"]) != 20:
        raise AssertionError(f"时间线应裁到 20 bar, got {len(timeline['dates'])}")
    if timeline["labels"] != ["A", "B", "C"]:
        raise AssertionError(f"labels 不符: {timeline['labels']}")
    # 三个资产收益完全相同 → 所有配对相关 1.0 → 边密度 1.0 → 末值 FUSED
    if timeline["fused"][-1] != 1:
        raise AssertionError("同向篮子末值应为 FUSED")
    _close(timeline["density"][-1], 1.0, 1e-12, "末 bar 边密度")
    if not timeline["episodes"]:
        raise AssertionError("应有 FUSED 区间")
    again = compute_regime_timeline(
        ["A", "B", "C"], days=20, corr_window=30, price_series=frames
    )
    if again != timeline:
        raise AssertionError("同一注入帧必须得到逐字段相同的时间线（可复现）")
    # 未注入帧 → 明确报错，绝不自取数
    try:
        compute_regime_timeline(["A", "B"])
    except ValueError as exc:
        if "price_series" not in str(exc):
            raise AssertionError(f"缺帧报错应点名 price_series: {exc}") from None
    else:
        raise AssertionError("未注入 price_series 时必须报错")
    return f"fused_tail=1 density=1.0 bars={len(timeline['dates'])} episodes={len(timeline['episodes'])}"


def case_rebalance_notes_and_fill_turnover() -> str:
    """再平衡纪要：换手 0.5*Σ|Δw| 手算、进入/退出识别、执行侧成交贡献换手。"""
    from quantlab.analysis.models import FillRecord
    from quantlab.analysis.rebalance_notes import (
        compute_rebalance_execution_evidence,
        compute_rebalance_notes,
        render_rebalance_notes_markdown,
        write_rebalance_notes,
    )

    idx = _dates(3)
    target = pd.DataFrame(
        [[0.5, 0.5, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]],
        index=idx,
        columns=["A", "B", "C"],
    )
    notes = compute_rebalance_notes(target)
    if notes["summary"]["target_change_count"] != 2:
        raise AssertionError(
            f"目标变化次数应为 2, got {notes['summary']['target_change_count']}"
        )
    # 手算：第 2 行 0.5*(0.5+0.5)=0.5；第 3 行 0.5*(1+0+1)=1.0
    _close(notes["rebalances"][0]["turnover"], 0.5, 1e-12, "第 1 次调仓换手")
    _close(notes["rebalances"][1]["turnover"], 1.0, 1e-12, "第 2 次调仓换手")
    _close(notes["summary"]["turnover_total"], 1.5, 1e-12, "换手合计")
    exits = sorted(item["code"] for item in notes["rebalances"][0]["exits"])
    if exits != ["B"]:
        raise AssertionError(f"第 1 次调仓的退出名单应为 ['B']（B 由 0.5 → 0）, got {exits}")
    entries = sorted(item["code"] for item in notes["rebalances"][1]["entries"])
    if entries != ["C"]:
        raise AssertionError(f"第 2 次调仓的进入名单应为 ['C'], got {entries}")

    equity = pd.Series([1_000_000.0] * 3, index=idx, dtype=float)
    fills = [
        FillRecord(symbol="A", timestamp=idx[1], bar_idx=1, action="buy",
                   signed_quantity=1.0, notional=1e5, execution_price=10.0, fee=0.0,
                   margin=1e5, reason="target_rebalance"),
        FillRecord(symbol="B", timestamp=idx[1], bar_idx=1, action="sell",
                   signed_quantity=-1.0, notional=1e5, execution_price=10.0, fee=0.0,
                   margin=1e5, reason="signal"),
    ]
    evidence = compute_rebalance_execution_evidence(fills, equity)
    if evidence["rebalance_executed_fills"] != 1 or evidence["rebalance_executed_bars"] != 1:
        raise AssertionError(f"执行侧成交证据不符: {evidence}")
    # 手算：margin/(2*equity) = 1e5/2e6 = 0.05
    _close(evidence["rebalance_realized_turnover"], 0.05, 1e-12, "执行侧已实现换手")
    if "Rebalance Notes" not in render_rebalance_notes_markdown(notes):
        raise AssertionError("Markdown 渲染缺少标题")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "artifacts" / "rebalance_notes.json"
        payload = write_rebalance_notes(path, {**notes, "bad": float("nan")})
        if payload["bad"] is not None:
            raise AssertionError("writer 应把非有限值转成 null")
        if "NaN" in path.read_text(encoding="utf-8"):
            raise AssertionError("落盘 JSON 不得出现裸 NaN token")
    return (
        f"turnovers=[0.5,1.0] total=1.5 executed_turnover="
        f"{evidence['rebalance_realized_turnover']}"
    )


# ─────────────────────────────────────────────────────────────────────────────
# Runner
# ─────────────────────────────────────────────────────────────────────────────

_CASES: tuple[tuple[str, Callable[[], str]], ...] = (
    ("metrics.calc_metrics_6bar", case_metrics_calc),
    ("metrics.trade_stats_and_turnover", case_metrics_trades_and_turnover),
    ("metrics.period_returns_identity", case_period_returns_identity),
    ("metrics.win_rate_5trade", case_win_rate_5trade),
    ("metrics.degenerate_paths", case_metrics_degenerate_paths),
    ("drawdowns.two_episodes", case_drawdown_two_episodes),
    ("drawdowns.unrecovered_current", case_drawdown_unrecovered),
    ("drawdowns.recovery_rtol", case_drawdown_recovery_rtol),
    ("risk_xray.contributions_sum", case_risk_xray_contributions),
    ("risk_xray.sections_json", case_risk_xray_sections_and_json),
    ("validation.monte_carlo", case_validation_monte_carlo),
    ("validation.bootstrap_walk_forward", case_validation_bootstrap_and_walk_forward),
    ("validation.dispatcher_writer", case_validation_dispatcher_and_writer),
    ("optimizers.bounds", case_optimizers_bounds),
    ("optimizers.risk_parity_equal_rc", case_risk_parity_equal_contributions),
    ("optimizers.max_div_beats_min_var", case_max_diversification_beats_min_variance),
    ("signal_timing.lookahead", case_signal_timing),
    ("constraints.roundtrip", case_constraints_roundtrip),
    ("rebalance_mask.roundtrip", case_rebalance_mask_roundtrip),
    ("rebalance_notes.turnover", case_rebalance_notes_and_fill_turnover),
    ("run_card.write_read", case_run_card_write_read),
    ("benchmark.pure_frames", case_benchmark_pure_frames),
    ("factor_costs.hand_calc", case_factor_costs_hand_calc),
    ("correlation.matrix", case_correlation_matrix),
    ("regime.timeline", case_regime_timeline),
)


def run() -> dict:
    """跑全部自检 case。单个 case 失败只记录，绝不抛异常。"""
    cases: list[dict[str, Any]] = []
    for name, func in _CASES:
        try:
            detail = func()
        except Exception as exc:  # noqa: BLE001 - 自检必须吞掉一切异常
            cases.append(
                {"name": name, "ok": False, "detail": f"{type(exc).__name__}: {exc}"}
            )
        else:
            cases.append({"name": name, "ok": True, "detail": detail or ""})
    ok = sum(1 for case in cases if case["ok"])
    return {"ok": ok, "fail": len(cases) - ok, "cases": cases}


if __name__ == "__main__":  # pragma: no cover - 手工运行入口
    report = run()
    print(json.dumps({key: report[key] for key in ("ok", "fail")}))
    for case in report["cases"]:
        print(("PASS " if case["ok"] else "FAIL "), case["name"], "-", case["detail"])
