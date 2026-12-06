# -*- coding: utf-8 -*-
"""quantlab 的 HTTP 处理层（被 `deck/deck_server.py` 的路由调用）。

设计
----
* 每个函数返回**严格 JSON 安全**的 dict（`json.dumps(..., allow_nan=False)` 不炸）。
* 只读：不写生产库；重活（基准/体检）结果落 `output/quantlab/`。
* 体积预算：任何响应都先过 `_cap()`，列表截断并显式标注 `truncated`/`total`。
* 缓存：基准与体检按参数键缓存最近一次结果（进程内），避免前端重复触发 30s 计算。

路由（在 deck_server 中挂载）：

    GET /api/quantlab/status
    GET /api/quantlab/zoos
    GET /api/quantlab/alphas?zoo=alpha101&limit=100
    GET /api/quantlab/bench?zoo=academic&n=100&start=2023-01-01&end=2025-06-30&horizon=5&top=20
    GET /api/quantlab/archives
    GET /api/quantlab/deepcheck?key=<archive key>&n_trials=20
    GET /api/quantlab/riskxray?weights=600519.SH:0.2,000001.SZ:0.2&start=2023-01-01
    GET /api/quantlab/regime?names=hs300,zz500&start=2023-01-01
    GET /api/quantlab/strategies
    GET /api/quantlab/decay?strategy_id=<id>
"""

from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Any, Mapping, Sequence

__all__ = [
    "status", "zoos", "alphas", "bench", "archives", "deepcheck",
    "riskxray", "regime", "holdings_risk", "survival",
    "strategies", "decay", "selftest", "cache_clear",
]

_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_CACHE_TTL = 900  # 15 分钟
_MAX_LIST = 200
_MAX_ALPHAS = 600


# ── 小工具 ──────────────────────────────────────────────────────────────────


def _cap(obj: Any, max_list: int = _MAX_LIST) -> Any:
    """体积预算：截断超长列表（由调用方各自的 `total`/`limit` 字段说明规模）。

    **不**把列表包成 `{"items":…}`——那会让 `alphas` 之类返回 `items.items`，
    前端要写两套解析。截断这件事由端点的 `total`/`limit` 表达。
    """
    if isinstance(obj, Mapping):
        return {str(k): _cap(v, max_list) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_cap(v, max_list) for v in obj[:max_list]]
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, (str, int, bool)) or obj is None:
        return obj
    try:  # numpy 标量
        import numpy as np

        if isinstance(obj, (np.integer,)):
            return int(obj)
        if isinstance(obj, (np.floating,)):
            f = float(obj)
            return f if math.isfinite(f) else None
        if isinstance(obj, (np.bool_,)):
            return bool(obj)
    except Exception:  # noqa: BLE001
        pass
    if hasattr(obj, "__dataclass_fields__"):
        import dataclasses

        return _cap(dataclasses.asdict(obj), max_list)
    if hasattr(obj, "as_dict") and callable(obj.as_dict):
        return _cap(obj.as_dict(), max_list)
    return str(obj)


def _cached(key: str, fn, ttl: int = _CACHE_TTL):
    now = time.time()
    hit = _CACHE.get(key)
    if hit and now - hit[0] < ttl:
        return {**hit[1], "cached": True}
    val = fn()
    if isinstance(val, dict):
        _CACHE[key] = (now, val)
    return val


def cache_clear() -> dict[str, Any]:
    n = len(_CACHE)
    _CACHE.clear()
    return {"ok": True, "cleared": n}


def _repo_root() -> Path:
    from quantlab.adapters.data import REPO_ROOT

    return REPO_ROOT


# ── 只读状态 ────────────────────────────────────────────────────────────────


def status() -> dict[str, Any]:
    """一次看全：版本、能力计数、数据可用性、最近产出。"""
    import quantlab

    out: dict[str, Any] = {
        "ok": True,
        "version": quantlab.__version__,
        "provenance": quantlab.PROVENANCE,
        "python": None,
        "layers": {},
        "data": {},
        "outputs": {},
    }
    try:
        import sys

        out["python"] = sys.version.split()[0]
    except Exception:  # noqa: BLE001
        pass

    for layer in ("core", "analysis", "factors", "strategy"):
        try:
            mod = __import__(f"quantlab.{layer}", fromlist=["__version__"])
            out["layers"][layer] = {"import": True, "version": getattr(mod, "__version__", None)}
        except Exception as exc:  # noqa: BLE001
            out["layers"][layer] = {"import": False, "error": f"{type(exc).__name__}: {exc}"}

    try:
        from quantlab.adapters import data as _d

        days = _d.trading_days("20150101", "20991231")
        out["data"] = {
            "bars_db": _d.db_available(_d.BARS_DB),
            "sector_db": _d.db_available(_d.SECTOR_DB),
            "trading_days": len(days),
            "last_trade_day": days[-1] if days else None,
            "benchmarks": dict(_d.BENCHMARKS),
        }
    except Exception as exc:  # noqa: BLE001
        out["data"] = {"error": f"{type(exc).__name__}: {exc}"}

    try:
        from quantlab.adapters.factor_bench import list_zoos

        z = list_zoos()
        out["alpha_zoos"] = z
        out["alpha_total"] = sum(z.values())
    except Exception as exc:  # noqa: BLE001
        out["alpha_zoos"] = {"error": f"{type(exc).__name__}: {exc}"}

    try:
        from quantlab.adapters.backtest import list_archives

        a = list_archives()
        out["outputs"] = {"backtest_archives": len(a["latest"]),
                          "archive_keys": [x.get("key") for x in a["latest"]]}
    except Exception as exc:  # noqa: BLE001
        out["outputs"] = {"error": f"{type(exc).__name__}: {exc}"}

    qdir = _repo_root() / "output" / "quantlab"
    out["outputs"]["quantlab_dir"] = str(qdir)
    out["outputs"]["quantlab_files"] = len(list(qdir.glob("*.json"))) if qdir.is_dir() else 0
    return out


def zoos() -> dict[str, Any]:
    from quantlab.adapters.factor_bench import list_zoos

    z = list_zoos()
    return {"ok": True, "zoos": z, "total": sum(z.values())}


def alphas(zoo: str | None = None, limit: int = 100) -> dict[str, Any]:
    from quantlab.adapters.factor_bench import list_alphas

    rows = list_alphas(zoo)
    lim = max(1, min(int(limit), _MAX_ALPHAS))
    return {"ok": True, "zoo": zoo, "total": len(rows), "limit": lim,
            "items": _cap(rows, lim)}


# ── 重活（缓存） ────────────────────────────────────────────────────────────


def bench(zoo: str = "academic", n: int = 100, start: str = "2023-01-01",
          end: str | None = None, horizon: int = 5, top: int = 20,
          alpha_ids: Sequence[str] | None = None, random_control: bool = True,
          n_random_seeds: int = 5) -> dict[str, Any]:
    """因子严格 IC 基准（随机对照 + OOS 门）。默认小样本以控制耗时。"""
    from quantlab.adapters import factor_bench as fb

    n = max(20, min(int(n), 300))
    horizon = max(1, min(int(horizon), 20))
    top = max(1, min(int(top), 50))
    key = f"bench:{zoo}:{n}:{start}:{end}:{horizon}:{top}:{sorted(alpha_ids or [])}:{n_random_seeds}"

    def _run():
        try:
            res = fb.run_zoo_bench(zoo=zoo, n=n, start=start, end=end, horizon=horizon,
                                   top=top, alpha_ids=alpha_ids,
                                   random_control=bool(random_control),
                                   n_random_seeds=int(n_random_seeds))
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "zoo": zoo}
        return {"ok": res.get("status") == "ok", **fb.bench_summary(res, top_k=top)}

    return _cached(key, _run)


def archives() -> dict[str, Any]:
    from quantlab.adapters.backtest import list_archives

    a = list_archives()
    return {"ok": True, "latest": a["latest"], "history": a["history"]}


def survival() -> dict[str, Any]:
    """最近一次 `bench --zoo all` 的全库存活表（只读归档；不在请求里重算）。"""
    from quantlab.adapters import factor_bench as fb

    data = fb.latest_survival()
    if not data.get("ok"):
        return data
    return _cap({"ok": True, **{k: v for k, v in data.items()
                                if k in ("generated_at", "inputs", "counts", "total",
                                         "alive", "notes", "n_rows", "file", "markdown_file")}})


def deepcheck(key: str, n_trials: int = 1) -> dict[str, Any]:
    from quantlab.adapters.backtest import deep_check_archive

    key = str(key).strip()
    if not key:
        return {"ok": False, "error": "需要 key（见 /api/quantlab/archives）"}
    n = max(1, min(int(n_trials), 100000))

    def _run():
        try:
            out = deep_check_archive(key, write=False, n_trials=n)
        except FileNotFoundError as exc:
            return {"ok": False, "error": str(exc)}
        # 摘掉超长的自助法样本数组（体积预算），保留分位数
        bs = out.get("bootstrap")
        if isinstance(bs, dict) and "sharpe_samples" in bs:
            bs["sharpe_samples_n"] = len(bs.pop("sharpe_samples") or [])
        wf = out.get("walk_forward")
        if isinstance(wf, dict) and isinstance(wf.get("windows"), list):
            wf["windows_n"] = len(wf.pop("windows") or [])
        return out

    return _cached(f"deepcheck:{key}:{n}", _run)


def riskxray(weights: str | Mapping[str, float], start: str = "2023-01-01",
             end: str | None = None) -> dict[str, Any]:
    """风险透视。`weights` 支持 "code:weight,code:weight" 或 dict。"""
    from quantlab.adapters.backtest import risk_xray_basket

    if isinstance(weights, str):
        parsed: dict[str, float] = {}
        for part in weights.replace(";", ",").split(","):
            part = part.strip()
            if not part:
                continue
            if ":" in part:
                c, w = part.split(":", 1)
            elif "=" in part:
                c, w = part.split("=", 1)
            else:
                continue
            try:
                parsed[c.strip()] = float(w)
            except ValueError:
                continue
        weights = parsed
    if not weights:
        return {"ok": False, "error": "需要 weights，例如 weights=600519.SH:0.5,000001.SZ:0.5"}
    return _cap(risk_xray_basket(weights, start=start, end=end))


def regime(names: str | Sequence[str] = "hs300,zz500,zz1000", start: str = "2022-01-01",
           end: str | None = None) -> dict[str, Any]:
    from quantlab.adapters.backtest import regime_timeline

    nm = [s.strip() for s in names.split(",")] if isinstance(names, str) else list(names)
    nm = [s for s in nm if s][:6]

    def _run():
        res = regime_timeline(nm, start=start, end=end)
        if "dates" in res:
            res["dates_n"] = len(res.pop("dates") or [])
        for k in ("density", "smoothed"):
            if isinstance(res.get(k), list):
                res[k + "_n"] = len(res.pop(k))
        eps = res.get("episodes")
        if isinstance(eps, list) and eps:
            res["latest_episode"] = eps[-1]
        return {"ok": True, **res}

    return _cached(f"regime:{tuple(nm)}:{start}:{end}", _run)


# ── 当前持仓风险（决策页持仓区） ─────────────────────────────────────────────


def holdings_risk(codes: str | Sequence[str] | None = None, days: int = 250,
                  weights: str | Mapping[str, float] | None = None) -> dict[str, Any]:
    """当前持仓的风险透视（逐标的波动贡献 / 相关性 / 回撤区间）。

    `codes` 省略时读 `deck/live_api.live_holdings()`（持仓单一真源）；
    页面已经把 code 列表拿在手里时直接传 `codes=`，可以省掉一次聚合。
    """
    from quantlab.adapters.holdings import holdings_risk as _hr

    cs: list[str] | None = None
    if isinstance(codes, str):
        cs = [s.strip() for s in codes.replace(";", ",").split(",") if s.strip()]
    elif codes:
        cs = [str(s) for s in codes]
    w: dict[str, float] | None = None
    if isinstance(weights, str) and weights:
        w = {}
        for part in weights.replace(";", ",").split(","):
            if ":" in part:
                k, v = part.split(":", 1)
            elif "=" in part:
                k, v = part.split("=", 1)
            else:
                continue
            try:
                w[k.strip().upper()] = float(v)
            except ValueError:
                continue
    elif isinstance(weights, Mapping):
        w = {str(k): float(v) for k, v in weights.items()}

    d = max(30, min(int(days), 1000))
    key = "holdings_risk:%s:%s:%s" % (",".join(cs or ["<live>"]), d, sorted((w or {}).items()))
    return _cached(key, lambda: _hr(codes=cs, days=d, weights=w), ttl=120)


# ── 策略库 / 衰减 ───────────────────────────────────────────────────────────


def _store():
    from quantlab.strategy._shared import get_store

    return get_store()


def strategies(limit: int = 100) -> dict[str, Any]:
    try:
        st = _store()
        arts = st.list_artifacts(limit=max(1, min(int(limit), 500)))
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "items": []}
    items = []
    for a in arts:
        items.append({
            "id": getattr(a, "id", None),
            "name": getattr(a, "name", None),
            "type": getattr(a, "type", None),
            "universe": getattr(a, "universe", None),
            "status": getattr(a, "status", None),
            "validation_status": getattr(a, "validation_status", None),
            "decay_horizon": getattr(a, "decay_horizon", None),
            "created_at": getattr(a, "created_at", None),
            "updated_at": getattr(a, "updated_at", None),
        })
    return {"ok": True, "total": len(items), "items": _cap(items)}


def decay(strategy_id: str, horizon: int = 5) -> dict[str, Any]:
    """策略衰减判定：最近窗口 vs 自身基线（Sharpe / IC 比值）。"""
    sid = str(strategy_id or "").strip()
    if not sid:
        return {"ok": False, "error": "需要 strategy_id（见 /api/quantlab/strategies）"}
    try:
        from quantlab.strategy.decay import evaluate_strategy_decay

        st = _store()
        hist = st.get_bench_history(sid, limit=200)
        if not hist:
            return {"ok": False, "error": "该策略没有基准观测记录", "strategy_id": sid}
        verdict = evaluate_strategy_decay(hist, horizon=max(2, min(int(horizon), 60)))
        v = _cap(verdict)
        # 退化离散度：近窗 IC 几乎无波动时 IR = mean/std 会爆到 1e15 量级（无意义）。
        # 与上游「离散度为 0 ⇒ 比率未定义」的约定一致：超阈值一律置 None 并显式标注。
        m = v.get("metrics") if isinstance(v, dict) else None
        if isinstance(m, dict):
            deg = []
            for k in ("rolling_ir", "baseline_ir"):
                val = m.get(k)
                try:
                    if val is not None and abs(float(val)) > 1e4:
                        m[k] = None
                        deg.append(k)
                except (TypeError, ValueError):
                    m[k] = None
                    deg.append(k)
            if deg:
                m["degenerate_dispersion"] = deg
        return {"ok": True, "strategy_id": sid, "horizon": horizon,
                "verdict": v}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "strategy_id": sid}


# ── 自检 ────────────────────────────────────────────────────────────────────


def selftest(layers: Sequence[str] | None = None) -> dict[str, Any]:
    """跑四层 selftest，返回计数（供 /api/quantlab/status 的深检按钮用）。"""
    want = list(layers) if layers else ["core", "analysis", "factors", "strategy"]
    out: dict[str, Any] = {"ok": True, "layers": {}}
    total_ok = total_fail = 0
    for layer in want:
        t = time.time()
        try:
            mod = __import__(f"quantlab.{layer}.selftest", fromlist=["run"])
            r = mod.run()
        except Exception as exc:  # noqa: BLE001
            out["layers"][layer] = {"ok": 0, "fail": 0,
                                    "error": f"{type(exc).__name__}: {exc}"}
            out["ok"] = False
            continue
        total_ok += int(r.get("ok", 0))
        total_fail += int(r.get("fail", 0))
        out["layers"][layer] = {
            "ok": r.get("ok"), "fail": r.get("fail"),
            "seconds": round(time.time() - t, 2),
            "failed_cases": [c["name"] for c in r.get("cases", []) if not c.get("ok")],
        }
        if r.get("fail"):
            out["ok"] = False
    out["total_ok"] = total_ok
    out["total_fail"] = total_fail
    return out
