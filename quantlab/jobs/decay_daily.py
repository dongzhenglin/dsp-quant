# -*- coding: utf-8 -*-
r"""quantlab/jobs/decay_daily.py — 因子衰减日更（**只提示，不自动下线**）

为什么有这个作业
----------------
`quantlab/strategy/decay.py` 能判定「近期 vs 自身基线」的衰减，但它只管算法；
真正每天要知道的是：**在池的因子/策略，今天还剩多少效力？**
DSHQuant 已有两块现成数据：

  * `data/cache/factor_pool.db::factors`   —— 因子生命周期（`status` = active/monitoring/…）
  * `data/cache/unified.db::factor_health_snap` —— 每个因子**逐日**的 `icir60 / icir120 / status`

本作业把两者接起来：把 `icir120` 当作「因子强度观测」，每天往 quantlab 的策略库里
追加一条 `BenchResult`（按 (因子, 日期) 幂等），再用 `evaluate_strategy_decay`
给出 `critical / decayed / warning / healthy / insufficient_data`，最后落
`output/quantlab/decay_alerts_<日期>.json` + `decay_latest.md`。

**边界（业主明确要求「只提示不自动下线」）**
* 只读生产库；**绝不**调用 `update_status` / 改 `factor_pool.db`；
* 不做任何买卖/池位动作，只产出一行告警与一份报告；
* 观测口径如实写进产物：`ic_mean` 字段里装的是 **ICIR120**（不是原始 IC 均值）。

用法
----
    .venv\Scripts\python.exe -X utf8 quantlab\jobs\decay_daily.py            # 日更（写产物）
    .venv\Scripts\python.exe -X utf8 quantlab\jobs\decay_daily.py --dry-run  # 只算不写
    .venv\Scripts\python.exe -X utf8 quantlab\jobs\decay_daily.py --strict   # 有 critical 则 rc=1（测试用）
    .venv\Scripts\python.exe -X utf8 -m quantlab decay-daily                 # 同一入口
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

# ── 引导：仓根必须在**导入 quantlab 之前**进 sys.path（守卫 test_script_bootstrap_order）──
BASE = Path(__file__).resolve().parents[2]
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

CACHE = BASE / "data" / "cache"
POOL_DB = CACHE / "factor_pool.db"
UNIFIED_DB = CACHE / "unified.db"
OUT_DIR = BASE / "output" / "quantlab"

#: 参与监控的因子状态（retired / candidate / needs_extra 不进告警，避免噪声）
MONITORED_STATUS = ("active", "monitoring")

#: 观测口径（写进 Artifact 与产物，防止后人误读字段名）
OBSERVATION = "unified.factor_health_snap.icir120（120 日 ICIR，逐日）"


def _ro_connect(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise FileNotFoundError(str(path))
    return sqlite3.connect("file:%s?mode=ro" % path.as_posix(), uri=True, timeout=60)


def load_pool_factors(limit: int = 0) -> list[dict]:
    """在池因子（active/monitoring）。返回 [{name,status,score,family,kind}]。"""
    if not POOL_DB.is_file():
        return []
    with _ro_connect(POOL_DB) as con:
        con.row_factory = sqlite3.Row
        q = ("SELECT name,status,score,family,kind FROM factors WHERE status IN (%s) "
             "ORDER BY score DESC" % ",".join("?" * len(MONITORED_STATUS)))
        rows = [dict(r) for r in con.execute(q, list(MONITORED_STATUS))]
    return rows[: int(limit)] if limit else rows


def load_snap_history(names: list[str]) -> dict[str, list[dict]]:
    """每个因子的 (date, icir120, icir60, snap_status)，按日期**升序**。"""
    if not names or not UNIFIED_DB.is_file():
        return {}
    out: dict[str, list[dict]] = {n: [] for n in names}
    chunk = 400
    with _ro_connect(UNIFIED_DB) as con:
        con.row_factory = sqlite3.Row
        for i in range(0, len(names), chunk):
            part = names[i:i + chunk]
            q = ("SELECT date,factor,status,icir60,icir120 FROM factor_health_snap "
                 "WHERE factor IN (%s) ORDER BY factor,date" % ",".join("?" * len(part)))
            for r in con.execute(q, part):
                out.setdefault(r["factor"], []).append({
                    "date": str(r["date"]),
                    "icir60": r["icir60"],
                    "icir120": r["icir120"],
                    "snap_status": r["status"],
                })
    return {k: v for k, v in out.items() if v}


def _existing_artifacts(store) -> dict[str, str]:
    """name → artifact_id（供幂等登记；库大也只在启动时读一次）。

    注意：`list_artifacts(type=...)` 的 `type` 是 `ArtifactType` 枚举；传字符串会
    静默筛空（首版就踩了：65 个全部重复登记失败）。这里**不按类型过滤**，
    只按名字建表——名字在因子池里本就唯一。
    """
    try:
        arts = store.list_artifacts(limit=5000)
    except Exception:  # noqa: BLE001
        return {}
    return {getattr(a, "name", ""): getattr(a, "id", "") for a in arts}


def run(
    horizon: int = 5,
    limit: int = 0,
    dry_run: bool = False,
    write: bool = True,
    out_dir: Path | str | None = None,
) -> dict:
    """跑一轮衰减体检，返回 JSON 安全的结果 dict。"""
    from quantlab.strategy.decay import evaluate_strategy_decay
    from quantlab.strategy.models import Artifact, ArtifactType, BenchResult
    from quantlab.strategy.sqlite_store import SqliteStrategyStore

    t0 = datetime.now()
    today = t0.strftime("%Y-%m-%d")
    factors = load_pool_factors(limit=limit)
    names = [f["name"] for f in factors]
    hist = load_snap_history(names)

    res: dict = {
        "ok": True,
        "date": today,
        "generated_at": t0.isoformat(timespec="seconds"),
        "horizon": int(horizon),
        "observation": OBSERVATION,
        "dry_run": bool(dry_run),
        "n_pool_factors": len(factors),
        "n_with_history": len(hist),
        "n_observations_added": 0,
        "counts": {"critical": 0, "decayed": 0, "warning": 0, "healthy": 0,
                   "insufficient_data": 0},
        "alerts": [],
        "errors": [],
        "policy": "只提示，不自动下线：本作业不写 factor_pool.db、不改任何 status",
    }

    store = None
    if not dry_run:
        store = SqliteStrategyStore()
    existing = _existing_artifacts(store) if store is not None else {}

    for f in factors:
        name = f["name"]
        series = hist.get(name) or []
        if not series:
            res["counts"]["insufficient_data"] += 1
            continue
        aid = existing.get(name)
        if aid is None and store is not None:
            try:
                aid = store.register_artifact(Artifact(
                    id="", type=ArtifactType.FACTOR, name=name, universe="A股全市场",
                    decay_horizon=20, signal_definition=OBSERVATION,
                    theme=(f.get("family"),) if f.get("family") else (),
                    developer="quantlab.decay_daily",
                    intended_use="衰减监控（只提示）",
                ))
                existing[name] = aid
            except Exception as exc:  # noqa: BLE001
                # 已存在（并发/上一轮登记过）：重新取一次 id，而不是把这因子判成数据不足
                existing.update(_existing_artifacts(store))
                aid = existing.get(name)
                if not aid:
                    res["errors"].append("%s: register %s: %s" % (name, type(exc).__name__, exc))
                    res["counts"]["insufficient_data"] += 1
                    continue

        # 追加观测（按日期幂等）
        #
        # 为什么不用 `record_bench_once`：它的去重身份 = 制品 + 指标（**不含日期**），
        # 这是为「每次实验窗口不同」设计的；而我们的观测是**同一指标的逐日时间序列**，
        # 不同日期可能取到**相同 ICIR**（尤其 0 值/数据不足期），会被当重复静默丢掉
        # （实测 2,538 条快照只入 621 条）。这里改用「按 created_at 日期去重 + 直接插入」。
        existing_dates: set[str] = set()
        if store is not None and aid:
            try:
                existing_dates = {str(b.created_at)[:10]
                                  for b in store.get_bench_history(aid, limit=5000)}
            except Exception:  # noqa: BLE001
                existing_dates = set()
        for pt in series:
            ic = pt["icir120"] if pt["icir120"] is not None else pt["icir60"]
            if ic is None:
                continue
            if store is not None and aid and pt["date"] not in existing_dates:
                try:
                    # `category` 属 alpha-zoo 的严格分类枚举（alive/noise/…），
                    # 与因子健康度的中文判定不是同一套口径 ⇒ 留 None。
                    # `bench_type` 受库内 CHECK 约束（initial/periodic/manual）⇒ periodic。
                    store.record_bench(BenchResult(
                        artifact_id=aid, bench_type="periodic",
                        ic_mean=float(ic), ir=float(ic),
                        category=None,
                        run_dir="factor_health_snap",
                        created_at="%sT00:00:00" % pt["date"],
                    ))
                    existing_dates.add(pt["date"])
                    res["n_observations_added"] += 1
                except Exception as exc:  # noqa: BLE001
                    res["errors"].append("%s@%s: %s" % (name, pt["date"], type(exc).__name__))

        verdict = evaluate_strategy_decay(
            list(reversed(series_ic_series(series))), horizon=int(horizon))
        label = getattr(verdict, "label", None) or "insufficient_data"
        res["counts"][label] = res["counts"].get(label, 0) + 1
        if label in ("critical", "decayed", "warning"):
            m = getattr(verdict, "metrics", {}) or {}
            res["alerts"].append({
                "factor": name,
                "label": label,
                "pool_status": f.get("status"),
                "snap_status": (series[-1] or {}).get("snap_status"),
                "ic_ratio": m.get("ic_ratio"),
                "recent": m.get("rolling_ic_mean", m.get("recent_ic_mean")),
                "baseline": m.get("baseline_ic_mean"),
                "latest_icir120": series[-1].get("icir120"),
                "suggested_status": getattr(verdict, "new_status", None),
                "action_hint": "人工复核（本作业不下线）：%s" % (
                    "近窗强度不足基线的 50%" if label == "critical"
                    else "连续走弱" if label == "warning" else "已衰减"),
            })

    res["alerts"].sort(key=lambda a: (a["label"] != "critical", a["label"] != "decayed",
                                      a.get("ic_ratio") if a.get("ic_ratio") is not None else 9))
    res["notify_line"] = ("因子衰减体检 %s：%d 只在池，critical %d / decayed %d / warning %d"
                          " / healthy %d / 数据不足 %d（只提示，不改池）" % (
                              today, res["n_pool_factors"], res["counts"]["critical"],
                              res["counts"]["decayed"], res["counts"]["warning"],
                              res["counts"]["healthy"], res["counts"]["insufficient_data"]))
    res["elapsed_s"] = round((datetime.now() - t0).total_seconds(), 2)

    if write and not dry_run:
        d = Path(out_dir) if out_dir else OUT_DIR
        d.mkdir(parents=True, exist_ok=True)
        stamp = t0.strftime("%Y%m%d_%H%M%S")
        js = json.dumps(res, ensure_ascii=False, indent=1, default=str)
        p1 = d / ("decay_alerts_%s.json" % stamp)
        p1.write_text(js, encoding="utf-8")
        p2 = d / "decay_latest.json"
        p2.write_text(js, encoding="utf-8")
        p3 = d / "decay_latest.md"
        p3.write_text(render_md(res), encoding="utf-8")
        res["written_to"] = {"json": str(p1), "latest_json": str(p2), "markdown": str(p3)}

    try:
        if store is not None and hasattr(store, "close"):
            store.close()
    except Exception:  # noqa: BLE001
        pass
    return res


def series_ic_series(series: list[dict]) -> list:
    """把快照点转成 `evaluate_strategy_decay` 认的最小对象（只要 ic_mean 属性）。"""

    class _P:
        __slots__ = ("ic_mean", "sharpe", "created_at")

        def __init__(self, ic, date):
            self.ic_mean = ic
            self.sharpe = None
            self.created_at = date

    out = []
    for pt in series:
        ic = pt["icir120"] if pt["icir120"] is not None else pt["icir60"]
        if ic is None:
            continue
        out.append(_P(float(ic), pt["date"]))
    return out


def render_md(res: dict) -> str:
    c = res["counts"]
    lines = [
        "# 因子衰减体检 · %s" % res["date"],
        "",
        "> %s" % res["notify_line"],
        "> 口径：%s；horizon=%s（基线与近窗各取 %s 条观测）。" % (
            res["observation"], res["horizon"], res["horizon"]),
        "> **策略：只提示，不自动下线** —— 本作业不写 `factor_pool.db`、不改任何 `status`。",
        "",
        "## 分布",
        "",
        "| critical | decayed | warning | healthy | 数据不足 |",
        "|---|---|---|---|---|",
        "| %d | %d | %d | %d | %d |" % (
            c.get("critical", 0), c.get("decayed", 0), c.get("warning", 0),
            c.get("healthy", 0), c.get("insufficient_data", 0)),
        "",
        "## 告警（按严重度）",
        "",
        "| 因子 | 判定 | 池内状态 | 快照状态 | ic_ratio | 近期 | 基线 | 最新 ICIR120 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for a in res.get("alerts") or []:
        def _n(v):
            try:
                return "%.4f" % float(v)
            except (TypeError, ValueError):
                return "—"
        lines.append("| %s | %s | %s | %s | %s | %s | %s | %s |" % (
            a.get("factor"), a.get("label"), a.get("pool_status") or "—",
            a.get("snap_status") or "—", _n(a.get("ic_ratio")), _n(a.get("recent")),
            _n(a.get("baseline")), _n(a.get("latest_icir120"))))
    if not res.get("alerts"):
        lines.append("| — | 无告警 | — | — | — | — | — | — |")
    if res.get("errors"):
        lines += ["", "## 错误（%d）" % len(res["errors"]), ""]
        lines += ["- %s" % e for e in res["errors"][:20]]
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="因子衰减日更（只提示，不自动下线）")
    ap.add_argument("--horizon", type=int, default=5, help="基线与近窗各取多少条观测")
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 个在池因子（调试用）")
    ap.add_argument("--dry-run", action="store_true", help="只计算，不写库不落盘")
    ap.add_argument("--strict", action="store_true", help="有 critical 时退出码 1（守卫用）")
    ap.add_argument("--out-dir", default=None)
    a = ap.parse_args(argv)
    res = run(horizon=a.horizon, limit=a.limit, dry_run=a.dry_run,
              write=not a.dry_run, out_dir=a.out_dir)
    print(res["notify_line"])
    for al in res.get("alerts") or []:
        print("  [%s] %s  ratio=%s  snap=%s" % (al["label"], al["factor"],
                                                al.get("ic_ratio"), al.get("snap_status")))
    if res.get("written_to"):
        print("written:", res["written_to"]["json"])
    if res.get("errors"):
        print("errors:", len(res["errors"]), res["errors"][:3])
    if a.strict and res["counts"].get("critical", 0) > 0:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
