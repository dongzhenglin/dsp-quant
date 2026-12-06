# -*- coding: utf-8 -*-
"""quantlab 命令行入口。

    .venv\\Scripts\\python.exe -m quantlab status
    .venv\\Scripts\\python.exe -m quantlab selftest [--layers core,analysis]
    .venv\\Scripts\\python.exe -m quantlab zoos
    .venv\\Scripts\\python.exe -m quantlab alphas --zoo alpha101 --limit 20
    .venv\\Scripts\\python.exe -m quantlab bench --zoo academic --n 100 --start 2023-01-01 \\
        --end 2025-06-30 --horizon 5 --top 20 [--json out.json]
    .venv\\Scripts\\python.exe -m quantlab archives
    .venv\\Scripts\\python.exe -m quantlab deepcheck --key <archive key> --n-trials 20 [--write]
    .venv\\Scripts\\python.exe -m quantlab riskxray --weights 600519.SH:0.5,000001.SZ:0.5
    .venv\\Scripts\\python.exe -m quantlab regime --names hs300,zz500 --start 2022-01-01
    .venv\\Scripts\\python.exe -m quantlab strategies
    .venv\\Scripts\\python.exe -m quantlab decay --id <artifact id>

所有子命令只读数据、只写 `output/quantlab/`（`--write` 时）。
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Sequence


def _out(obj: Any, path: str | None = None, pretty: bool = True) -> None:
    text = json.dumps(obj, ensure_ascii=False, indent=2 if pretty else None, default=str)
    if path:
        from pathlib import Path

        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        print(f"written: {p}  ({len(text)} bytes)")
    else:
        print(text)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="quantlab", description="Vibe-Trading 量化能力移植包（DSHQuant）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="能力与数据状态")
    p = sub.add_parser("selftest", help="跑四层 selftest")
    p.add_argument("--layers", default="core,analysis,factors,strategy")

    sub.add_parser("zoos", help="alpha 库计数")
    p = sub.add_parser("alphas", help="列出 alpha")
    p.add_argument("--zoo", default=None)
    p.add_argument("--limit", type=int, default=20)

    p = sub.add_parser("bench", help="严格 IC 基准（随机对照）；`--zoo all` = 全库存活表并归档")
    p.add_argument("--zoo", default="academic", help="库名，或 all（478 个全跑，自动归档）")
    p.add_argument("--n", type=int, default=100, help="股票池大小（PIT 成交额前 n）")
    p.add_argument("--start", default="2023-01-01")
    p.add_argument("--end", default=None)
    p.add_argument("--horizon", type=int, default=5)
    p.add_argument("--top", type=int, default=20)
    p.add_argument("--seed-count", type=int, default=5, dest="n_random_seeds")
    p.add_argument("--no-archive", action="store_true", help="`--zoo all` 时不落盘（只打印）")
    p.add_argument("--json", default=None)

    sub.add_parser("survival", help="读取最近一次全库存活表（alpha_survival_latest）")
    # `survival` 也接受 --json（与其它子命令一致）
    _sv = sub.choices["survival"]
    _sv.add_argument("--json", default=None)

    sub.add_parser("archives", help="列出回测归档")
    p = sub.add_parser("deepcheck", help="回测深度体检")
    p.add_argument("--key", required=True)
    p.add_argument("--n-trials", type=int, default=1, dest="n_trials")
    p.add_argument("--write", action="store_true", help="落盘到 output/quantlab/")
    p.add_argument("--json", default=None)

    p = sub.add_parser("riskxray", help="篮子风险透视")
    p.add_argument("--weights", required=True, help="code:weight,code:weight")
    p.add_argument("--start", default="2023-01-01")
    p.add_argument("--end", default=None)
    p.add_argument("--json", default=None)

    p = sub.add_parser("regime", help="市场状态时间线（摘要）")
    p.add_argument("--names", default="hs300,zz500,zz1000")
    p.add_argument("--start", default="2022-01-01")
    p.add_argument("--end", default=None)
    p.add_argument("--json", default=None)

    sub.add_parser("strategies", help="策略库")
    p = sub.add_parser("decay", help="策略衰减判定")
    p.add_argument("--id", required=True, dest="strategy_id")
    p.add_argument("--horizon", type=int, default=5)

    a = ap.parse_args(argv)
    from quantlab import api

    if a.cmd == "status":
        _out(api.status())
    elif a.cmd == "selftest":
        r = api.selftest([s.strip() for s in a.layers.split(",") if s.strip()])
        _out(r)
        return 0 if r.get("ok") else 1
    elif a.cmd == "zoos":
        _out(api.zoos())
    elif a.cmd == "alphas":
        _out(api.alphas(a.zoo, a.limit))
    elif a.cmd == "bench":
        if str(a.zoo).lower() == "all":
            from quantlab.adapters import factor_bench as fb

            def _prog(i, n, z):
                print("[%d/%d] %s ..." % (i + 1, n, z), flush=True)

            all_res = fb.run_all_zoos(n=a.n, start=a.start, end=a.end, horizon=a.horizon,
                                      top=a.top, n_random_seeds=a.n_random_seeds,
                                      progress=_prog)
            table = fb.survival_table(all_res, top=max(a.top, 200))
            out = {"ok": bool(table.get("ok")), **table}
            if not a.no_archive:
                out["archived"] = fb.archive_survival(table)
            _out(out, a.json)
            return 0 if out.get("ok") else 1
        r = api.bench(a.zoo, a.n, a.start, a.end, a.horizon, a.top,
                      n_random_seeds=a.n_random_seeds)
        _out(r, a.json)
        return 0 if r.get("ok") else 1
    elif a.cmd == "survival":
        from quantlab.adapters import factor_bench as fb

        r = fb.latest_survival()
        _out(r, a.json)
        return 0 if r.get("ok") else 1
    elif a.cmd == "archives":
        _out(api.archives())
    elif a.cmd == "deepcheck":
        from quantlab.adapters.backtest import deep_check_archive

        r = deep_check_archive(a.key, write=bool(a.write), n_trials=a.n_trials)
        _out(r, a.json)
        return 0 if r.get("ok") else 1
    elif a.cmd == "riskxray":
        r = api.riskxray(a.weights, a.start, a.end)
        _out(r, a.json)
        return 0 if r.get("ok") else 1
    elif a.cmd == "regime":
        r = api.regime(a.names, a.start, a.end)
        _out(r, a.json)
        return 0 if r.get("ok") else 1
    elif a.cmd == "strategies":
        _out(api.strategies())
    elif a.cmd == "decay":
        r = api.decay(a.strategy_id, a.horizon)
        _out(r)
        return 0 if r.get("ok") else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
