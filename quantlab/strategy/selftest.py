"""quantlab.strategy 自检 —— ``run() -> dict``，永不抛异常。

覆盖：存储往返（注册制品 + 证据 + 6 条带日期观测 + 重开同一 SQLite 文件）、
衰减判定（稳定 vs 衰减 + 衰减视野 ``horizon`` 的影响）、反过拟合守卫
（前视列/指标不自洽/Sharpe×换手不可能性 + 切分泄漏 + 干净产物通过）、
run 产物解析（4 笔成交的 FIFO 配对）、证据来源与空证据闸门、非生产存储路径。

所有临时文件落在 ``tempfile.TemporaryDirectory()`` 里，跑完不留痕；除该临时目录
外不写任何路径。整轮 < 1 秒。

用法::

    from quantlab.strategy.selftest import run
    report = run()          # {"ok": int, "fail": int, "cases": [...]}
"""

# 移植自 HKUDS/Vibe-Trading (MIT) — agent/src/strategy_store/selftest.py @ 2026-12-06
# 说明：上游无 selftest.py（其测试在 tests/ 下用 pytest）。本文件按
# quantlab/PORTING.md 第 8 条为 DSHQuant 新写，不带上游对应物。

from __future__ import annotations

import json
import logging
import tempfile
from datetime import date
from pathlib import Path
from typing import Callable

import numpy as np

from quantlab.strategy._shared import (
    evidence_db_path,
    quantlab_home,
    repo_root,
    strategy_store_db_path,
)
from quantlab.strategy.decay import (
    DECAY_LABELS,
    INSUFFICIENT_DATA,
    DecayEvaluator,
    evaluate_strategy_decay,
)
from quantlab.strategy.evidence import (
    QUALITY_ADEQUATE,
    QUALITY_INSUFFICIENT,
    EvidenceRow,
    EvidenceStore,
    evidence_verdict,
)
from quantlab.strategy.guard import (
    FLAG_IMPOSSIBLE_SHARPE_TURNOVER,
    FLAG_LOOKAHEAD_COLUMN,
    FLAG_METRIC_INCONSISTENT,
    FLAG_SPLIT_OVERLAP,
    check_artifact,
    check_split,
)
from quantlab.strategy.models import (
    Artifact,
    ArtifactStatus,
    ArtifactType,
    BenchResult,
    DecaySignal,
    DecaySnapshot,
)
from quantlab.strategy.run_artifacts import (
    equity_has_non_finite,
    read_equity_series,
    read_metrics_trade_count,
    read_run_status,
    read_trade_activity,
    read_trade_dates,
)
from quantlab.strategy.sqlite_store import SqliteStrategyStore

#: 自检用的固定「今天」，避免结果随真实日期漂移。
TODAY = date(2026, 12, 1)


# ---------------------------------------------------------------------------
# 用例 1：存储往返
# ---------------------------------------------------------------------------


def case_store_round_trip() -> str:
    """注册策略 + 证据 + 6 条带日期观测；重开同一 SQLite 文件后逐项校验。"""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        db = root / "strategy_store.db"
        ev_db = root / "strategy_evidence.db"
        run_dir = "runtime/backtest_archive/run_20261130"

        store = SqliteStrategyStore(db)
        ev = EvidenceStore(ev_db)
        try:
            aid = store.register_artifact(
                Artifact(
                    id="",
                    type=ArtifactType.STRATEGY,
                    name="mom20_long_csi300",
                    universe="csi300",
                    status=ArtifactStatus.ACTIVE,
                    signal_definition="close/ts_mean(close,20)-1 > 0",
                    entry_rules="T+1 开盘买入",
                    exit_rules="持有 20 个交易日",
                    decay_horizon=20,
                    run_dir=run_dir,
                )
            )
            assert aid.startswith("art_"), f"制品 id 不符合 art_ 前缀：{aid!r}"

            dates = [f"2026-{month:02d}-28T00:00:00+00:00" for month in range(1, 7)]
            sharpes = [1.30, 1.20, 1.10, 1.00, 0.85, 0.70]
            for created, sharpe in zip(dates, sharpes):
                store.record_bench(
                    BenchResult(
                        artifact_id=aid,
                        bench_type="periodic",
                        sharpe=sharpe,
                        annual_return=0.12,
                        max_drawdown=-0.08,
                        created_at=created,
                    )
                )

            # 完全相同的度量只应入库一次（位置/时间/评级不构成证据差异）。
            duplicate = BenchResult(
                artifact_id=aid,
                bench_type="periodic",
                sharpe=0.70,
                annual_return=0.12,
                max_drawdown=-0.08,
                created_at=dates[-1],
                run_dir="another/dir",
            )
            assert store.record_bench_once(duplicate) is None, "重复证据未被去重"
            assert len(store.get_bench_history(aid, limit=20)) == 6, "去重后行数应仍为 6"

            store.record_decay_snapshot(
                DecaySnapshot(
                    artifact_id=aid,
                    rolling_ic_mean=0.012,
                    baseline_ic_mean=0.02,
                    ic_ratio=0.6,
                    decay_signal=DecaySignal.WARNING,
                    consecutive_warnings=1,
                    detail="selftest",
                    created_at=dates[-1],
                )
            )

            ev.upsert_rows(
                [
                    EvidenceRow(
                        strategy_id=aid,
                        regime="bull_market",
                        trades_in_regime=120,
                        position_size=0.8,
                        return_in_regime=0.18,
                        sharpe_in_regime=1.4,
                        date_ranges=("2024-01 to 2026-11",),
                        breakeven_fee_bps=18.0,
                        evidence_quality=QUALITY_ADEQUATE,
                        last_verified="2026-12-01",
                        evidence_stage="backtest",
                        provenance=run_dir,
                        regime_definition=json.dumps({"window": 60}),
                    )
                ]
            )
        finally:
            store.close()

        # 重开同一文件：行必须还在，且顺序为最新在前。
        reopened = SqliteStrategyStore(db)
        try:
            artifact = reopened.get_artifact(aid)
            assert artifact is not None, "重开后制品丢失"
            assert (
                artifact.name,
                artifact.universe,
                artifact.decay_horizon,
                artifact.status,
            ) == ("mom20_long_csi300", "csi300", 20, ArtifactStatus.ACTIVE), (
                f"重开后制品字段不一致：{artifact!r}"
            )

            history = reopened.get_bench_history(aid, limit=20)
            assert len(history) == 6, f"重开后观测条数 {len(history)} != 6"
            stamps = [row.created_at for row in history]
            assert stamps == sorted(stamps, reverse=True), f"顺序非最新在前：{stamps}"
            assert [row.sharpe for row in history] == [
                0.70,
                0.85,
                1.00,
                1.10,
                1.20,
                1.30,
            ], f"观测内容/顺序不符：{[r.sharpe for r in history]}"

            snapshots = reopened.get_decay_history(aid)
            assert len(snapshots) == 1, "重开后衰减快照丢失"
            assert snapshots[0].decay_signal is DecaySignal.WARNING, "衰减信号未往返"

            assert len(reopened.list_artifacts(universe="csi300")) == 1, "制品过滤查询行数不符"
        finally:
            reopened.close()

        rows = EvidenceStore(ev_db).get_rows(aid)
        assert len(rows) == 1, f"重开后证据行 {len(rows)} != 1"
        assert rows[0].provenance == run_dir, "证据来源未往返"
        assert rows[0].date_ranges == ("2024-01 to 2026-11",), "证据日期区间未往返"

        return (
            f"artifact={aid} bench_rows=6 (newest-first, reopen same file) "
            "dedupe=ok decay_snapshot=1 evidence_rows=1 provenance=ok"
        )


# ---------------------------------------------------------------------------
# 用例 2：衰减判定 + 视野参数
# ---------------------------------------------------------------------------


def _newest_first(chronological: list[float]) -> list[BenchResult]:
    """把时间升序的 Sharpe 序列翻成 store 的「最新在前」形态。"""
    return [
        BenchResult(artifact_id="art_selftest", sharpe=value)
        for value in reversed(chronological)
    ]


def case_decay_verdicts() -> str:
    """稳定策略 → healthy；急跌策略 → critical/warning（随 horizon 变化）。"""
    assert set(DECAY_LABELS) == {
        "healthy",
        "warning",
        "decayed",
        "critical",
    }, f"衰减标签集不符：{DECAY_LABELS}"

    stable = _newest_first([1.0] * 12)
    # 10 条基线期观测 + 最后 2 条急跌（0.1）：近期窗口覆盖到几条基线观测，
    # 衰减就会被摊薄 —— 这正是衰减视野的作用点。
    declining = _newest_first([1.0] * 10 + [0.1] * 2)

    stable_verdict = evaluate_strategy_decay(stable, horizon=5)
    assert stable_verdict.label == "healthy", (
        f"稳定策略应判 healthy，实际 {stable_verdict.label}"
    )
    assert stable_verdict.sufficient_data, "稳定策略应有足够数据"
    assert stable_verdict.metrics["sharpe_ratio"] == 1.0, (
        f"稳定策略 sharpe_ratio 应为 1.0，实际 {stable_verdict.metrics['sharpe_ratio']}"
    )

    # 视野 2：近期窗口正好只覆盖最后那一跌 → 判定最差档 CRITICAL。
    short_horizon = evaluate_strategy_decay(declining, horizon=2)
    # 视野 5：近期窗口掺入 3 条基线期观测（均值 0.64）→ 被平滑到 WARNING。
    long_horizon = evaluate_strategy_decay(declining, horizon=5)
    assert short_horizon.label == "critical", (
        f"horizon=2 应判 critical，实际 {short_horizon.label}"
    )
    assert long_horizon.label == "warning", (
        f"horizon=5 应判 warning，实际 {long_horizon.label}"
    )
    assert short_horizon.label != long_horizon.label, "衰减视野未改变判定"
    short_ratio = short_horizon.metrics["sharpe_ratio"]
    long_ratio = long_horizon.metrics["sharpe_ratio"]
    assert short_ratio < long_ratio, (
        f"视野越小应有更差的比值：horizon=2 → {short_ratio}, horizon=5 → {long_ratio}"
    )

    # 数据不足必须报 insufficient_data，而不是默认的 healthy。
    empty = evaluate_strategy_decay([], horizon=5)
    assert empty.label == INSUFFICIENT_DATA and empty.signal is None, (
        f"空历史应报 {INSUFFICIENT_DATA}，实际 {empty.label}"
    )
    assert not empty.sufficient_data, "空历史应标 sufficient_data=False"

    # 状态机：连续 3 次非 HEALTHY → monitoring；一次 HEALTHY → 恢复 active。
    evaluator = DecayEvaluator()
    downgrade = evaluator.should_transition(
        ArtifactStatus.ACTIVE, [DecaySignal.WARNING] * 3
    )
    assert downgrade is ArtifactStatus.MONITORING, f"active→monitoring 迁移不符：{downgrade}"
    recovery = evaluator.should_transition(
        ArtifactStatus.MONITORING, [DecaySignal.WARNING, DecaySignal.HEALTHY]
    )
    assert recovery is ArtifactStatus.ACTIVE, f"monitoring→active 恢复不符：{recovery}"
    to_decayed = evaluator.should_transition(
        ArtifactStatus.MONITORING, [DecaySignal.DECAYED, DecaySignal.CRITICAL]
    )
    assert to_decayed is ArtifactStatus.DECAYED, f"monitoring→decayed 迁移不符：{to_decayed}"
    to_disabled = evaluator.should_transition(
        ArtifactStatus.DECAYED, [DecaySignal.CRITICAL] * 3
    )
    assert to_disabled is ArtifactStatus.DISABLED, f"decayed→disabled 迁移不符：{to_disabled}"

    return (
        "labels(worst->best)=" + "/".join(DECAY_LABELS) + f"/{INSUFFICIENT_DATA}; "
        f"stable=healthy(ratio=1.0) declining(horizon=2)=critical(ratio={short_ratio}) "
        f"declining(horizon=5)=warning(ratio={long_ratio}); transitions=ok"
    )


# ---------------------------------------------------------------------------
# 用例 3：反过拟合 / 泄漏守卫
# ---------------------------------------------------------------------------


def case_guard_flags() -> str:
    """脏产物命中 3 个 flag；干净产物无 flag；切分泄漏可检出。"""
    dirty = check_artifact(
        name="dirty_mom",
        columns=("forward_return_5d", "close"),
        formula="close.shift(-1) / close - 1",
        sharpe=6.5,
        ann_return=0.85,
        ann_vol=0.30,
        turnover_annual=120.0,
        fee_bps=15.0,
    )
    assert not dirty.clean, "脏产物应被标记"
    for expected in (
        FLAG_LOOKAHEAD_COLUMN,
        FLAG_METRIC_INCONSISTENT,
        FLAG_IMPOSSIBLE_SHARPE_TURNOVER,
    ):
        assert expected in dirty.flags, f"缺少 flag {expected}，实际 {dirty.flags}"

    clean = check_artifact(
        name="clean_mom",
        columns=("close", "volume", "turnover", "pe_ttm", "mom_20d", "ret_1d"),
        formula="ts_mean(close,20) / ts_std(ret_1d,20)",
        sharpe=1.2,
        ann_return=0.18,
        ann_vol=0.15,
        turnover_annual=6.0,
        fee_bps=15.0,
    )
    assert clean.clean, f"干净产物不应有 flag，实际 {clean.flags}"
    assert clean.flags == (), f"干净产物 flags 应为空，实际 {clean.flags}"
    assert set(clean.checks) == {"columns", "metrics", "turnover"}, (
        f"干净产物的检查项不符：{clean.checks}"
    )

    # 切分泄漏：共享观测必须被检出；无重叠则通过。
    leaky = check_split(
        _split(train=[0, 1, 5], test=[5, 6, 7], n_samples=10)
    )
    assert FLAG_SPLIT_OVERLAP in leaky.flags, f"共享观测未检出：{leaky.flags}"

    clean_split = check_split(_split(train=[0, 1, 2, 3, 4], test=[5, 6, 7, 8, 9], n_samples=10))
    assert clean_split.clean, f"干净切分不应有 flag，实际 {clean_split.flags}"

    embargo = check_split(
        _split(train=[0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 15, 16], test=[10, 11, 12, 13, 14], n_samples=20),
        label_end_times=np.arange(20),
        embargo_size=3,
    )
    assert "embargo-violation" in embargo.flags, f"embargo 违规未检出：{embargo.flags}"

    return (
        f"dirty_flags={list(dirty.flags)}; clean_flags=[]; "
        f"split_leak={list(leaky.flags)} split_clean=[] embargo_violation=ok"
    )


def _split(train: list[int], test: list[int], n_samples: int):
    """构造一个 ``quantlab.core.crossvalidation.Split``。"""
    from quantlab.core.crossvalidation import Split

    return Split(
        train=np.asarray(train, dtype=int),
        test=np.asarray(test, dtype=int),
        purged=0,
        embargoed=0,
        test_bounds=(min(test), max(test)),
    )


# ---------------------------------------------------------------------------
# 用例 4：run 产物解析（4 笔成交的 FIFO 配对）
# ---------------------------------------------------------------------------

_TRADES_CSV = (
    "timestamp,code,side,price,qty,reason,pnl,holding_days,holding_bars,return_pct,event\n"
    "2026-01-05,600000,long,10.00,1000,signal,0.0,0,0,0.0,entry\n"
    "2026-01-09,600000,long,10.50,1000,take_profit,500.0,4,4,5.0,exit\n"
    "2026-01-12,600000,long,10.60,1000,signal,0.0,0,0,0.0,entry\n"
    "2026-01-15,600000,long,10.30,1000,stop_loss,-300.0,3,3,-2.83,exit\n"
)

_EQUITY_CSV = (
    "timestamp,ret,equity,drawdown,benchmark_equity,active_ret\n"
    "2026-01-05,0.0,1.0000,0.0,1.0000,0.0\n"
    "2026-01-06,0.01,1.0100,0.0,1.0020,-0.002\n"
    "2026-01-07,0.005,1.0150,0.0,1.0030,-0.003\n"
    "2026-01-08,-0.002,1.0130,-0.002,1.0040,-0.003\n"
    "2026-01-09,0.007,1.0201,0.0,1.0050,-0.004\n"
)


def case_run_artifacts() -> str:
    """最小合成 run 目录：4 笔成交 → 2 个回合、峰值并发 1、净值 5 根 bar。"""
    with tempfile.TemporaryDirectory() as tmp:
        run_dir = Path(tmp) / "run_20260115"
        artifacts = run_dir / "artifacts"
        artifacts.mkdir(parents=True)
        (artifacts / "trades.csv").write_text(_TRADES_CSV, encoding="utf-8")
        (artifacts / "equity.csv").write_text(_EQUITY_CSV, encoding="utf-8")
        (artifacts / "metrics.csv").write_text(
            "trade_count,sharpe,max_drawdown\n2,1.35,-0.02\n", encoding="utf-8"
        )
        (run_dir / "state.json").write_text('{"status": "success"}', encoding="utf-8")

        activity = read_trade_activity(artifacts / "trades.csv")
        assert activity is not None, "trades.csv 应可解析"
        exit_dates, max_concurrent = activity
        assert len(exit_dates) == 2, f"4 笔成交应得 2 个回合，实际 {len(exit_dates)}"
        assert [d.isoformat() for d in exit_dates] == ["2026-01-09", "2026-01-15"], (
            f"平仓日期不符：{[d.isoformat() for d in exit_dates]}"
        )
        assert max_concurrent == 1, f"顺序持仓峰值并发应为 1，实际 {max_concurrent}"

        dates = read_trade_dates(artifacts / "trades.csv")
        assert dates is not None and len(dates) == 2, f"read_trade_dates 应为 2 行：{dates}"

        series = read_equity_series(artifacts / "equity.csv")
        assert series is not None, "equity.csv 应可解析"
        eq_dates, eq_values, bench, exposure = series
        assert len(eq_dates) == 5, f"净值应有 5 根 bar，实际 {len(eq_dates)}"
        assert len(eq_values) == 5 and len(bench) == 5 and len(exposure) == 5, (
            "净值/基准/仓位三条序列长度应一致"
        )
        assert eq_values[0] == 1.0 and eq_values[-1] == 1.0201, f"净值序列不符：{eq_values}"
        assert exposure == [None] * 5, f"缺 exposure 列时应逐 bar 为 None：{exposure}"

        assert read_run_status(run_dir) == "success", "state.json 状态应解析为 success"
        assert read_metrics_trade_count(run_dir) == 2, "metrics.csv 的 trade_count 应为 2"
        assert equity_has_non_finite(run_dir) is False, "净值序列无 NaN，应为 False"

        # fail-closed：缺 state.json / 缺 trades.csv 时返回 None 而非抛异常。
        # 这些探测会触发 run_artifacts 的 warning 日志（预期行为），此处临时
        # 静音，避免把「预期内的告警」混进自检输出。
        bare = Path(tmp) / "bare_run"
        bare.mkdir()
        logging.disable(logging.CRITICAL)
        try:
            assert read_run_status(bare) is None, "缺 state.json 应返回 None"
            assert read_metrics_trade_count(bare) is None, "缺 metrics.csv 应返回 None"
            assert equity_has_non_finite(bare) is None, "缺 equity.csv 应返回 None"
            assert read_trade_activity(bare / "trades.csv") is None, (
                "缺 trades.csv 应返回 None"
            )
        finally:
            logging.disable(logging.NOTSET)

        return (
            f"fills=4 trades={len(exit_dates)} peak_concurrency={max_concurrent} "
            f"equity_bars={len(eq_dates)} trade_count=2 status=success "
            "fail_closed=ok"
        )


# ---------------------------------------------------------------------------
# 用例 5：证据来源与空证据闸门
# ---------------------------------------------------------------------------


def case_evidence() -> str:
    """证据行必须带来源/as-of；空证据集不得给出正面结论。"""
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "evidence.db"
        store = EvidenceStore(db)
        assert store.row_count() == 0, "新证据库应为空（不带种子数据）"

        # 声明了 backtest 却不给出处 → 构造期即拒。
        rejected = False
        try:
            EvidenceRow(
                strategy_id="art_x",
                regime="bear_market",
                trades_in_regime=50,
                evidence_stage="backtest",
                provenance="",
                last_verified="2026-12-01",
            )
        except ValueError:
            rejected = True
        assert rejected, "backtest 阶段缺 provenance 应被 ValueError 拒绝"

        store.upsert_rows(
            [
                EvidenceRow(
                    strategy_id="art_x",
                    regime="bear_market",
                    trades_in_regime=64,
                    position_size=0.7,
                    return_in_regime=0.11,
                    benchmark_in_regime=-0.05,
                    excess_in_regime=0.16,
                    sharpe_in_regime=1.1,
                    max_drawdown_in_regime=-0.09,
                    date_ranges=("2024-01 to 2026-11",),
                    breakeven_fee_bps=22.0,
                    evidence_quality=QUALITY_ADEQUATE,
                    last_verified="2026-12-01",
                    evidence_stage="backtest",
                    provenance="runtime/backtest_archive/run_20261130",
                )
            ]
        )
        rows = store.get_rows("art_x")
        assert len(rows) == 1, f"证据行应有 1 条，实际 {len(rows)}"
        assert rows[0].provenance == "runtime/backtest_archive/run_20261130", "来源未保存"
        assert rows[0].last_verified == "2026-12-01", "as-of 日期未保存"

        # 空集合：绝不能给出正面结论。
        empty = evidence_verdict([], strategy_id="art_x", today=TODAY)
        assert not empty.recommendable, "空证据集不得可推荐"
        assert empty.quality == QUALITY_INSUFFICIENT, (
            f"空证据集质量应为 insufficient，实际 {empty.quality}"
        )
        assert empty.row_count == 0 and empty.decay == "stale", (
            f"空证据集应 row_count=0/decay=stale，实际 {empty.row_count}/{empty.decay}"
        )
        assert any(w.startswith("no-evidence:") for w in empty.warnings), (
            f"空证据集应带 no-evidence 警告，实际 {empty.warnings}"
        )

        # 正向对照：同一批充足且新鲜的证据可以支撑推荐。
        full = evidence_verdict(rows, today=TODAY)
        assert full.recommendable, f"充足新鲜证据应可推荐：{full.detail}"
        assert full.decay == "fresh", f"2026-11 结束的窗口应为 fresh，实际 {full.decay}"
        assert json.loads(json.dumps(full.as_dict()))["recommendable"] is True, (
            "as_dict 应可 JSON 序列化"
        )

        # 过期证据：窗口结束于 2024-12，距 2026-12-01 已超 180 天 → stale 拒用。
        stale_row = EvidenceRow(
            strategy_id="art_y",
            regime="structural",
            trades_in_regime=200,
            date_ranges=("2022-01 to 2024-12",),
            evidence_quality=QUALITY_ADEQUATE,
            last_verified="2026-12-01",
            evidence_stage="backtest",
            provenance="runtime/backtest_archive/run_20241231",
        )
        stale = evidence_verdict([stale_row], today=TODAY)
        assert not stale.recommendable, "stale 证据默认不得推荐"
        assert stale.decay == "stale", f"应判 stale，实际 {stale.decay}"

        return (
            "empty: recommendable=False quality=insufficient decay=stale "
            "no_evidence_warning=ok; stored: provenance/asof=ok "
            "full=fresh+recommendable; stale=stale+not_recommendable"
        )


# ---------------------------------------------------------------------------
# 用例 6：存储必须落在非生产位置
# ---------------------------------------------------------------------------


def case_paths_non_production() -> str:
    """默认库路径必须在 <repo>/runtime/quantlab 下，不得指向 data/ 或 output/。"""
    root = repo_root()
    assert (root / "AGENTS.md").is_file(), f"repo_root 未定位到含 AGENTS.md 的目录：{root}"

    home = quantlab_home()
    db = strategy_store_db_path()
    ev_db = evidence_db_path()

    assert db.parent == home, f"策略库应落在 quantlab_home 下：{db}"
    assert ev_db.parent == home, f"证据库应落在 quantlab_home 下：{ev_db}"
    assert db.name == "strategy_store.db", f"策略库文件名不符：{db.name}"
    assert ev_db.name == "strategy_evidence.db", f"证据库文件名不符：{ev_db.name}"

    segments = [part.casefold() for part in home.parts]
    for forbidden in ("data", "output", "backtest_archive"):
        assert forbidden not in segments, (
            f"quantlab_home 指向了生产位置（含 {forbidden!r}）：{home}"
        )

    return f"repo_root={root} quantlab_home={home} store_db={db.name} evidence_db={ev_db.name}"


# ---------------------------------------------------------------------------
# 运行器
# ---------------------------------------------------------------------------

_CASES: tuple[tuple[str, Callable[[], str]], ...] = (
    ("store_round_trip", case_store_round_trip),
    ("decay_verdicts", case_decay_verdicts),
    ("guard_flags", case_guard_flags),
    ("run_artifacts", case_run_artifacts),
    ("evidence_provenance_gate", case_evidence),
    ("paths_non_production", case_paths_non_production),
)


def run() -> dict:
    """跑完全部自检用例，返回 ``{"ok", "fail", "cases"}``；永不抛异常。"""
    cases: list[dict] = []
    for name, func in _CASES:
        try:
            detail = func()
            cases.append({"name": name, "ok": True, "detail": str(detail)})
        except Exception as exc:  # noqa: BLE001 — 自检契约：失败只记录，不抛出
            cases.append(
                {"name": name, "ok": False, "detail": f"{type(exc).__name__}: {exc}"}
            )

    ok = sum(1 for case in cases if case["ok"])
    fail = len(cases) - ok
    return {"ok": ok, "fail": fail, "cases": cases}


def main() -> int:
    """命令行入口：打印 JSON 报告，返回进程退出码。"""
    report = run()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["fail"] == 0 else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


__all__ = [
    "TODAY",
    "case_decay_verdicts",
    "case_evidence",
    "case_guard_flags",
    "case_paths_non_production",
    "case_run_artifacts",
    "case_store_round_trip",
    "main",
    "run",
]
