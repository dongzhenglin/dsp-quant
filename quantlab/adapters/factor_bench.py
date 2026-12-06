# -*- coding: utf-8 -*-
"""DSHQuant 因子基准适配层：真实 A 股面板 → `quantlab.factors` 严格 IC 基准。

职责边界
--------
* 取数：`quantlab.adapters.data`（bars.db 只读）。
* 计算：`quantlab.factors.bench.run_bench_strict`（含**随机对照**：把因子在
  每个截面内打乱后重算 IC，得到零假设基线；`alpha_t` = 因子 IC 均值 − 随机 IC
  均值 的 t 统计量，用以区分「真信号」与「搜索出来的」）。
* 本模块**不写库**、不改决策链、不做入池判断。基准结果只是候选筛选证据，
  入池仍需 `validation/levdstock_nine_step` 五步验收。

口径
----
* 收益：`close(qfq)` 的 `pct_change(fill_method=None)`；前瞻收益
  `close.shift(-h)/close-1`（最后 h 行为 NaN，无前视）。
* 股票池：默认 PIT 成交额前 N（`data.universe`，只用 asof 之前的数据）。
* 复权：qfq（与主引擎一致）；指数不复权（见 `data.benchmark_returns`）。
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import pandas as pd

from quantlab.adapters import data as _data

__all__ = ["build_factor_panel", "list_zoos", "list_alphas", "run_zoo_bench", "bench_summary",
           "run_all_zoos", "survival_table", "archive_survival", "latest_survival", "ZOOS"]

#: 基准世界里 A 股对应 `csi300`（metadata_tag=equity_cn）。
DEFAULT_UNIVERSE = "csi300"

#: 全库清单（`--zoo all` 的展开顺序；与注册表实际库名一致）。
ZOOS = ("alpha101", "gtja191", "qlib158", "academic", "fundamental")

#: 各 zoo 的列需求（供取数时一次性把 panel 拉全）。
_EXTRA_KEYS = ("amount", "vwap", "turn", "returns")


def build_factor_panel(
    codes: Sequence[str] | None = None,
    n: int = 300,
    start: str = "2021-01-01",
    end: str | None = None,
    asof: str | None = None,
    adjust: str = "qfq",
    with_fundamentals: bool = False,
) -> dict[str, Any]:
    """构建 alpha zoo 可用的面板（宽表 dict + `_meta`）。

    与 `data.load_panel` 同源，额外保证 `vwap`/`returns` 存在（zoo 的
    `columns_required` 里有 `vwap`，且部分 alpha 直接用 `returns`）。

    `with_fundamentals=True` 时再挂 `fund:*` / `val:*` / `sector`
    （`quantlab.adapters.fundamental`，PIT），`fundamental` zoo 才能算。
    """
    panel = _data.load_panel(codes=codes, n=n, start=start, end=end, adjust=adjust, asof=asof)
    if panel.get("close") is None or panel["close"].empty:
        return panel
    if "vwap" not in panel and {"amount", "volume"}.issubset(panel):
        panel["vwap"] = panel["amount"] / panel["volume"].replace(0.0, float("nan"))
    # 上游 bench/alpha 以 DatetimeIndex 对齐做 OOS 日期比较（pandas 3 下 str 索引
    # 与 Timestamp 比较会 TypeError），适配层负责把索引统一成 DatetimeIndex。
    for k, v in list(panel.items()):
        if isinstance(v, pd.DataFrame) and not v.empty:
            try:
                panel[k] = v.set_axis(pd.to_datetime(v.index), axis=0).sort_index()
            except (TypeError, ValueError):
                pass
    meta = panel.get("_meta", {})
    panel["_meta"] = {
        **meta,
        "frequency": "1d",
        "market": "equity_cn",
        "currency": "CNY",
        "timezone": "Asia/Shanghai",
        "index_type": "DatetimeIndex",
    }
    if with_fundamentals:
        try:
            from quantlab.adapters import fundamental as _fund

            _fund.attach(panel)
        except Exception as exc:  # noqa: BLE001
            panel["_meta"]["fundamental_error"] = "%s: %s" % (type(exc).__name__, exc)
    return panel


def list_zoos() -> dict[str, int]:
    """已注册的 alpha 库 → 数量。"""
    reg = _registry()
    out: dict[str, int] = {}
    for aid in reg.list():
        alpha = reg.get(aid)
        zoo = getattr(alpha, "zoo", None) or (alpha.meta or {}).get("zoo") or "unknown"
        out[zoo] = out.get(zoo, 0) + 1
    return dict(sorted(out.items()))


def list_alphas(zoo: str | None = None) -> list[dict[str, Any]]:
    """列出 alpha 元数据（可按 zoo 过滤），供 API/前端动态渲染。"""
    reg = _registry()
    rows = []
    for aid in reg.list():
        alpha = reg.get(aid)
        meta = alpha.meta or {}
        z = getattr(alpha, "zoo", None) or meta.get("zoo") or "unknown"
        if zoo and z != zoo:
            continue
        rows.append({
            "id": meta.get("id") or aid,
            "zoo": z,
            "nickname": meta.get("nickname", "") or "",
            "theme": list(meta.get("theme", ()) or ()),
            "columns_required": list(meta.get("columns_required", ()) or ()),
            "requires_sector": bool(meta.get("requires_sector", False)),
            "min_warmup_bars": int(meta.get("min_warmup_bars", 0) or 0),
            "formula": meta.get("formula_latex", "") or "",
        })
    return rows


def _registry():
    from quantlab.factors.registry import get_default_registry

    return get_default_registry()


def run_zoo_bench(
    zoo: str = "alpha101",
    n: int = 300,
    start: str = "2021-01-01",
    end: str | None = None,
    asof: str | None = None,
    *,
    universe: str = DEFAULT_UNIVERSE,
    horizon: int = 1,
    top: int = 20,
    alpha_ids: Iterable[str] | None = None,
    random_control: bool = True,
    n_random_seeds: int = 5,
    oos_ratio: float | None = 0.7,
    oos_date: str | None = None,
    codes: Sequence[str] | None = None,
    panel: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """在真实 A 股面板上跑某个 alpha 库的严格 IC 基准。

    参数
    ----
    zoo           : `alpha101` / `gtja191` / `qlib158` / `academic` / `fundamental`
    n             : 股票池大小（PIT 成交额前 n），`codes` 给出时以 `codes` 为准
    horizon       : 前瞻收益天数（1 = 次日）
    oos_ratio     : 训练/测试按**时间比例**切分（0.7 = 前 70% 训练）；None 关闭 OOS 门
    oos_date      : 直接给 OOS 起始日期（与 `oos_ratio` 二选一，优先）
    random_control: 是否计算随机对照（强烈建议 True，否则 `alpha_t` 无意义）
    panel         : 复用已构建的面板（`run_all_zoos` 用；给定时不再重复读库，保证
                    各库口径完全一致且省掉 8s/次 的取数）

    返回
    ----
    bench 原始结果（JSON 安全）+ `inputs` 段（数据区间/池/耗时/口径）。
    """
    t0 = time.time()
    if panel is None:
        panel = build_factor_panel(codes=codes, n=n, start=start, end=end, asof=asof,
                                   with_fundamentals=(str(zoo) == "fundamental"))
    close = panel.get("close")
    if close is None or close.empty:
        return {"status": "error", "error": "面板为空（bars.db 不可用或无数据）",
                "zoo": zoo, "universe": universe}
    period = "%s..%s" % (str(close.index[0]), str(close.index[-1]))
    fwd = _data.forward_returns(close, horizon=horizon)

    from quantlab.factors.bench import run_bench_strict

    kw: dict[str, Any] = dict(
        random_control=bool(random_control),
        panel=panel,
        forward_returns=fwd,
        n_random_seeds=int(n_random_seeds),
        horizon=int(horizon),
        top=int(top),
    )
    if alpha_ids:
        kw["alpha_ids"] = list(alpha_ids)
    # 上游语义：`oos_split` 与 `training_cutoff` 都是**日期串**且互斥。
    if oos_date:
        kw["oos_split"] = str(oos_date)
    elif oos_ratio is not None:
        frac = float(oos_ratio)
        if not 0.0 < frac < 1.0:
            raise ValueError("oos_ratio 必须在 (0,1) 之间")
        cut = int(len(close) * frac)
        kw["training_cutoff"] = str(close.index[max(0, min(cut, len(close) - 1))])

    res = run_bench_strict(zoo=zoo, universe=universe, period=period, **kw)
    res = _jsonable(res)
    res.setdefault("inputs", {})
    res["inputs"].update({
        "source": "bars.db(qfq)",
        "codes": int(close.shape[1]),
        "bars": int(close.shape[0]),
        "period": period,
        "horizon": int(horizon),
        "return_basis": "close.pct_change(qfq) / forward close.shift(-h)",
        "universe": universe,
        "pool": "amount_top%d" % n if not codes else "explicit",
        "elapsed_s": round(time.time() - t0, 2),
    })
    return res


def bench_summary(res: Mapping[str, Any], top_k: int = 10) -> dict[str, Any]:
    """把 bench 原始结果压成前端/CLI 易读的摘要（不丢关键证据）。

    注意上游计数键是**整数**（`confirmed_alive`/`train_only`/`noise`/
    `reversed_strict`/`alive`/`dead`），明细在 `rows` 里。
    """
    rows = res.get("rows") or []

    def _f(r: Mapping[str, Any]) -> float:
        try:
            return float(r.get("alpha_t_full") if r.get("alpha_t_full") is not None else 0.0)
        except (TypeError, ValueError):
            return 0.0

    ordered = sorted([r for r in rows if isinstance(r, Mapping)], key=_f, reverse=True)
    return {
        "zoo": res.get("zoo"),
        "universe": res.get("universe"),
        "period": res.get("period"),
        "status": res.get("status"),
        "n_alphas_tested": res.get("n_alphas_tested"),
        "n_skipped": res.get("n_skipped"),
        "counts": {
            "confirmed_alive": int(res.get("confirmed_alive") or 0),
            "train_only": int(res.get("train_only") or 0),
            "noise": int(res.get("noise") or 0),
            "reversed_strict": int(res.get("reversed_strict") or 0),
            "alive": int(res.get("alive") or 0),
            "dead": int(res.get("dead") or 0),
        },
        "top": [
            {k: r.get(k) for k in ("id", "alpha_t_full", "alpha_t_train", "alpha_t_test",
                                   "ic_mean", "ir", "random_ic_mean", "ic_count",
                                   "_category", "category", "theme")}
            for r in ordered[: int(top_k)]
        ],
        "by_theme": res.get("by_theme"),
        "random_control": res.get("random_control"),
        "n_random_seeds": res.get("n_random_seeds"),
        "oos_split": res.get("oos_split"),
        "training_cutoff": res.get("training_cutoff"),
        "alpha_t_threshold": res.get("alpha_t_threshold"),
        "inputs": res.get("inputs"),
        "wall_seconds": res.get("wall_seconds"),
        "error": res.get("error"),
    }


_TYPES = (str, int, float, bool, type(None))


def _jsonable(obj: Any) -> Any:
    """把 pandas/numpy 结构转成可 JSON 序列化的对象（不改数值）。"""
    import numpy as np

    if isinstance(obj, Mapping):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, (pd.DataFrame, pd.Series)):
        return _jsonable(obj.to_dict())
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating,)):
        f = float(obj)
        return f if f == f and f not in (float("inf"), float("-inf")) else None
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    if isinstance(obj, _TYPES):
        return obj
    return str(obj)


# ── 全库（`--zoo all`）存活表 + 归档 ────────────────────────────────────────

SURVIVAL_DIR = _data.REPO_ROOT / "output" / "quantlab"
_CATEGORIES = ("confirmed_alive", "train_only", "noise", "reversed_strict")


def run_all_zoos(
    n: int = 100,
    start: str = "2023-01-01",
    end: str | None = None,
    horizon: int = 5,
    top: int = 20,
    n_random_seeds: int = 5,
    zoos: Sequence[str] | None = None,
    codes: Sequence[str] | None = None,
    asof: str | None = None,
    progress=None,
) -> dict[str, Any]:
    """**一次取数、逐库跑完**，返回合并的原始结果（供 `survival_table` 汇总）。

    与逐个调 `run_zoo_bench` 的区别：面板只构建一次（同一个池/同一段区间/同一份
    qfq 收盘），因此五库之间的 `alpha_t` 是**严格可比**的；同时省掉 5 次取数（约 8s/次）。
    """
    import time as _time

    t0 = _time.time()
    want = [z for z in (zoos or ZOOS) if z]
    # 全库跑批：一次把财务/估值宽表也挂上（五库共用同一面板，alpha_t 才严格可比）
    panel = build_factor_panel(codes=codes, n=n, start=start, end=end, asof=asof,
                               with_fundamentals=True)
    close = panel.get("close")
    if close is None or close.empty:
        return {"status": "error", "error": "面板为空（bars.db 不可用或无数据）", "runs": {}}
    results: dict[str, Any] = {}
    for i, zoo in enumerate(want):
        if progress:
            progress(i, len(want), zoo)
        try:
            results[zoo] = run_zoo_bench(
                zoo=zoo, n=n, start=start, end=end, horizon=horizon, top=top,
                n_random_seeds=n_random_seeds, codes=codes, panel=panel,
            )
        except Exception as exc:  # noqa: BLE001
            results[zoo] = {"status": "error", "zoo": zoo,
                            "error": "%s: %s" % (type(exc).__name__, exc)}
    if progress:
        progress(len(want), len(want), "done")
    return {
        "status": "ok" if all((r or {}).get("status") == "ok" for r in results.values()) else "partial",
        "runs": results,
        "inputs": {
            "codes": int(close.shape[1]),
            "bars": int(close.shape[0]),
            "period": "%s..%s" % (str(close.index[0]), str(close.index[-1])),
            "horizon": int(horizon),
            "n_random_seeds": int(n_random_seeds),
            "zoos": want,
            "source": "bars.db(qfq)",
            "elapsed_s": round(_time.time() - t0, 2),
        },
    }


def survival_table(all_res: Mapping[str, Any], top: int = 200) -> dict[str, Any]:
    """把 `run_all_zoos` 的原始结果压成**一张存活表**（JSON 安全）。

    `rows` 按 `alpha_t_full` 降序；`alive` 只放 `confirmed_alive`（过随机对照 + OOS 门）；
    `counts` 逐库给出 tested/alive/dead 等，用于看**各库存活率**。
    """
    runs = dict(all_res.get("runs") or {})
    counts: dict[str, Any] = {}
    rows: list[dict[str, Any]] = []
    alive: list[dict[str, Any]] = []
    for zoo, res in runs.items():
        if (res or {}).get("status") != "ok":
            counts[zoo] = {
                "status": (res or {}).get("status", "error"),
                "error": str((res or {}).get("error"))[:300],
                "skipped_reason": _zoo_skip_reason(zoo, res),
            }
            continue
        c = {k: int((res or {}).get(k) or 0) for k in _CATEGORIES}
        c.update({
            "status": "ok",
            "tested": int((res or {}).get("n_alphas_tested") or 0),
            "skipped": int((res or {}).get("n_skipped") or 0),
            "alive": int((res or {}).get("alive") or 0),
            "dead": int((res or {}).get("dead") or 0),
        })
        c["alive_rate"] = round(c["alive"] / c["tested"], 4) if c["tested"] else None
        counts[zoo] = c
        for r in (res or {}).get("rows") or []:
            if not isinstance(r, Mapping):
                continue
            row = {
                "id": r.get("id"),
                "zoo": zoo,
                "alpha_t_full": r.get("alpha_t_full"),
                "alpha_t_train": r.get("alpha_t_train"),
                "alpha_t_test": r.get("alpha_t_test"),
                "ic_mean": r.get("ic_mean"),
                "ir": r.get("ir"),
                "ic_positive_ratio": r.get("ic_positive_ratio"),
                "random_ic_mean": r.get("random_ic_mean"),
                "ic_count": r.get("ic_count"),
                "category": r.get("_category") or r.get("category"),
                "theme": r.get("theme"),
                "formula": r.get("formula_latex") or "",
            }
            rows.append(row)
            if row["category"] == "confirmed_alive":
                alive.append(row)

    # 公式去重：同一公式在不同库里各有一份实现（如 alpha101_040 与 gtja191_042 逐位相同），
    # 不标注就会把「1 个信号」读成「2 个独立发现」。
    # 判据两条（任一成立即同一信号）：
    #   ① 归一化公式文本相同；
    #   ② 数值指纹相同（alpha_t_full / ic_mean / ir / random_ic_mean 全部相等到 1e-9）
    #      —— 有些跨库同式实现的 LaTeX 写法不同（系数/换行），只有数指纹能抓到。
    def _fp(r: Mapping[str, Any]) -> str | None:
        vals = []
        for k in ("alpha_t_full", "ic_mean", "ir", "random_ic_mean"):
            v = r.get(k)
            try:
                vals.append("%.9f" % float(v))
            except (TypeError, ValueError):
                return None
        return "|".join(vals)

    seen_formula: dict[str, str] = {}
    seen_fp: dict[str, str] = {}
    for r in rows:
        first = None
        key = "".join(str(r.get("formula") or "").split()).lower()
        if key and key in seen_formula:
            first = seen_formula[key]
        if first is None:
            fkey = _fp(r)
            if fkey and fkey in seen_fp:
                first = seen_fp[fkey]
        if first is not None:
            r["dup_of"] = first
            continue
        if key:
            seen_formula[key] = str(r.get("id"))
        fk = _fp(r)
        if fk:
            seen_fp[fk] = str(r.get("id"))

    def _f(r):
        try:
            return float(r.get("alpha_t_full") or 0.0)
        except (TypeError, ValueError):
            return 0.0

    rows.sort(key=_f, reverse=True)
    alive.sort(key=_f, reverse=True)
    tot = {k: sum(int((counts.get(z) or {}).get(k) or 0) for z in counts) for k in
           ("tested", "alive", "dead", "skipped") + _CATEGORIES}
    tot["alive_rate"] = round(tot["alive"] / tot["tested"], 4) if tot["tested"] else None
    tot["unique_alive"] = sum(1 for r in alive if not r.get("dup_of"))
    tot["n_zoos_ok"] = sum(1 for c in counts.values() if c.get("status") == "ok")
    tot["n_zoos"] = len(counts)
    return {
        "ok": bool(rows),
        "generated_at": pd.Timestamp.now().isoformat(timespec="seconds"),
        "inputs": all_res.get("inputs"),
        "counts": counts,
        "total": tot,
        "alive": alive[: int(top)],
        "rows": rows[: int(top)],
        "n_rows": len(rows),
        "notes": [
            "alpha_t = (因子IC均值 − 同分布随机IC均值) 的 t 统计量；随机对照为截面内打乱",
            "confirmed_alive 需同时满足：全样本 alpha_t 过阈 + OOS 段 alpha_t 过阈",
            "`dup_of` 标注**同一公式**在另一库的重复实现（去重后的独立发现数看 total.unique_alive）",
            "本表是**候选证据**：样本池/区间有限，入池仍须走九步验收",
        ],
    }


def _zoo_skip_reason(zoo: str, res: Mapping[str, Any] | None) -> str:
    """库级失败的可读原因（当前只有 fundamental 一类：缺财务宽表）。"""
    err = str((res or {}).get("error") or "")
    if zoo == "fundamental" or "valid alpha rows" in err:
        return ("需要 fund:*/val:* 财务与估值面板（DSHQuant 尚未接成宽表）；"
                "alpha 本身可用，缺的是数据列")
    return err


def archive_survival(table: Mapping[str, Any], out_dir: Path | str | None = None) -> dict[str, Any]:
    """把存活表落盘：`alpha_survival_<stamp>.json` + `alpha_survival_latest.json` + `.md`。"""
    import json as _json
    from datetime import datetime as _dt

    d = Path(out_dir) if out_dir else SURVIVAL_DIR
    d.mkdir(parents=True, exist_ok=True)
    stamp = _dt.now().strftime("%Y%m%d_%H%M%S")
    payload = _jsonable(dict(table))
    js = _json.dumps(payload, ensure_ascii=False, indent=1, allow_nan=False)
    p1 = d / ("alpha_survival_%s.json" % stamp)
    p1.write_text(js, encoding="utf-8")
    p2 = d / "alpha_survival_latest.json"
    p2.write_text(js, encoding="utf-8")

    tot = payload.get("total") or {}
    lines = [
        "# A 股 alpha 存活表（%s）" % payload.get("generated_at", ""),
        "",
        "> 口径：%s ；池 %s 只 / %s 根；horizon=%s；随机对照 %s seeds。" % (
            ((payload.get("inputs") or {}).get("period")),
            ((payload.get("inputs") or {}).get("codes")),
            ((payload.get("inputs") or {}).get("bars")),
            ((payload.get("inputs") or {}).get("horizon")),
            ((payload.get("inputs") or {}).get("n_random_seeds"))),
        "> `alpha_t = (因子IC − 随机IC) 的 t`；**只是候选证据**，入池仍须九步验收。",
        "",
        "## 各库存活率",
        "",
        "| 库 | 可测 | confirmed_alive | train_only | noise | reversed_strict | 存活率 |",
        "|---|---|---|---|---|---|---|",
    ]
    for zoo, c in (payload.get("counts") or {}).items():
        if c.get("status") != "ok":
            lines.append("| %s | — | — | — | — | — | %s |" % (
                zoo, (c.get("skipped_reason") or c.get("error") or "error")[:90]))
            continue
        lines.append("| %s | %d | %d | %d | %d | %d | %s |" % (
            zoo, c["tested"], c["confirmed_alive"], c["train_only"], c["noise"],
            c["reversed_strict"],
            ("%.1f%%" % (100 * c["alive_rate"])) if c.get("alive_rate") is not None else "—"))
    lines += [
        "| **合计** | %s | %s | %s | %s | %s | %s |" % (
            tot.get("tested"), tot.get("confirmed_alive"), tot.get("train_only"),
            tot.get("noise"), tot.get("reversed_strict"),
            ("%.1f%%" % (100 * tot["alive_rate"])) if tot.get("alive_rate") is not None else "—"),
        "",
        "> 覆盖：**%s/%s 个库**可用；合计 **%s** 个 alpha 可测（%s 个因预热不足/全 NaN 被跳过）。%s"
        % (tot.get("n_zoos_ok"), tot.get("n_zoos"), tot.get("tested"), tot.get("skipped"),
           ("失败库：" + ",".join("%s(%s)" % (z, (c.get("skipped_reason") or c.get("error") or "")[:40])
                                 for z, c in (payload.get("counts") or {}).items()
                                 if c.get("status") != "ok"))
           if any(c.get("status") != "ok" for c in (payload.get("counts") or {}).values()) else ""),
        "> 去重：confirmed_alive **%s** 条，但**独立公式只有 %s 个**（`dup_of` 标注跨库同式）。"
        % (len(payload.get("alive") or []), tot.get("unique_alive")),
        "",
        "## 存活清单（confirmed_alive，按 alpha_t 降序）",
        "",
        "| # | alpha | 库 | alpha_t(全) | alpha_t(OOS) | IC | 随机IC | IR | 同式重复 | 主题 |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for i, r in enumerate(payload.get("alive") or [], 1):
        lines.append("| %d | %s | %s | %.3f | %s | %.4f | %.4f | %.3f | %s | %s |" % (
            i, r.get("id"), r.get("zoo"), float(r.get("alpha_t_full") or 0),
            ("%.3f" % r["alpha_t_test"]) if r.get("alpha_t_test") is not None else "—",
            float(r.get("ic_mean") or 0), float(r.get("random_ic_mean") or 0),
            float(r.get("ir") or 0), r.get("dup_of") or "—",
            ",".join(r.get("theme") or [])))
    p3 = d / "alpha_survival_latest.md"
    p3.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"ok": True, "json": str(p1), "latest_json": str(p2), "markdown": str(p3),
            "n_rows": payload.get("n_rows"), "n_alive": len(payload.get("alive") or []),
            "counts": payload.get("counts"), "total": tot}


def latest_survival(out_dir: Path | str | None = None) -> dict[str, Any]:
    """读最近一次归档的存活表；没有则给出可执行的提示（不报 500）。"""
    import json as _json

    d = Path(out_dir) if out_dir else SURVIVAL_DIR
    p = d / "alpha_survival_latest.json"
    if not p.is_file():
        return {"ok": False, "error": "尚无存活表",
                "hint": "先跑：.venv\\Scripts\\python.exe -m quantlab bench --zoo all --n 100 "
                        "--start 2023-01-01 --end 2025-12-31 --horizon 5"}
    try:
        data = _json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}
    data["ok"] = True
    data["file"] = str(p)
    data["markdown_file"] = str(d / "alpha_survival_latest.md")
    return data
