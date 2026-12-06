# -*- coding: utf-8 -*-
r"""validation/factor_chain/cli.py — 因子链回测命令行入口（五阶段编排）

## 用法
    $py = ".venv\Scripts\python.exe"

    # 阶段一：数据体检（必须先跑）
    & $py -X utf8 validation\factor_chain\cli.py audit

    # 阶段二：因子计算与存储（统一面板 + alpha191 + 工厂公式 + 锚点）
    & $py -X utf8 validation\factor_chain\cli.py store --stocks 300

    # 阶段三：IC 分析 + 分层回测
    & $py -X utf8 validation\factor_chain\cli.py ic --horizons 1,5,10,20

    # 阶段四：全量回测（T+1 开盘、成本、一字板过滤）
    & $py -X utf8 validation\factor_chain\cli.py backtest --topn 20 --rebalance 20

    # 阶段五：样本外验证与过拟合检测
    & $py -X utf8 validation\factor_chain\cli.py oos --trials 250

    # 一条链跑完（audit→store→ic→backtest→oos→verify）
    & $py -X utf8 validation\factor_chain\cli.py all --stocks 300

    # 自检（不碰行情库的大项；秒级）
    & $py -X utf8 validation\factor_chain\cli.py selftest

## 退出码
    0 = 跑通；2 = 环境/数据不可用；3 = 参数错误
    ★"全灭"是合法结果（方案 §6.2：0 通过 = 有效输出），退出码 0 只表示流程跑通。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))


def _cmd_audit(a) -> int:
    from validation.factor_chain.stage1_audit import run_all
    r = run_all(quick=a.quick, force_scan=getattr(a, "force_scan", False))
    print(json.dumps({"health": r["health"], "pass": r["n_pass"], "warn": r["n_warn"],
                      "fail": r["n_fail"], "blocked": r["blocked"]}, ensure_ascii=False))
    return 0


def _cmd_store(a) -> int:
    from validation.factor_chain.stage2_store import run as run_store
    r = run_store(stocks=a.stocks, alpha_limit=a.alpha_limit, end=a.end or None)
    print(json.dumps({k: r.get(k) for k in
                      ("ok", "n_factors", "n_alpha191", "n_factory", "n_anchor",
                       "panel_days", "panel_codes", "store_bytes", "elapsed_sec")},
                     ensure_ascii=False))
    return 0 if r.get("ok") else 2


def _cmd_ic(a) -> int:
    from validation.factor_chain.stage3_ic import run as run_ic
    hs = [int(x) for x in str(a.horizons).split(",") if x.strip()]
    r = run_ic(horizons=hs, top=a.top, min_n=a.min_n)
    print(json.dumps({k: r.get(k) for k in ("ok", "n_factors", "n_selected", "n_rejected",
                                            "elapsed_sec")}, ensure_ascii=False))
    return 0 if r.get("ok") else 2


def _cmd_backtest(a) -> int:
    from validation.factor_chain.stage4_backtest import run as run_bt
    r = run_bt(topn=a.topn, rebalance=a.rebalance, list_only=a.list_only,
               names=(a.names.split(",") if a.names else None))
    print(json.dumps({k: r.get(k) for k in ("ok", "n", "n_valid", "n_observe", "n_invalid",
                                            "elapsed_sec")}, ensure_ascii=False))
    return 0 if r.get("ok") else 2


def _cmd_oos(a) -> int:
    from validation.factor_chain.stage5_oos import run as run_oos
    r = run_oos(trials=a.trials, bootstrap=a.bootstrap, top=a.top)
    print(json.dumps({k: r.get(k) for k in ("ok", "n_factors", "n_likely_real",
                                            "n_fails_oos", "n_likely_overfit",
                                            "independent_directions", "elapsed_sec")},
                     ensure_ascii=False))
    return 0 if r.get("ok") else 2


def _cmd_report(a) -> int:
    from validation.factor_chain.report import run as run_rep
    r = run_rep()
    print(json.dumps({k: r.get(k) for k in ("ok", "path", "n_stages")}, ensure_ascii=False))
    return 0 if r.get("ok") else 2


def _cmd_promote(a) -> int:
    from validation.factor_chain.promote import run as run_promote
    r = run_promote(apply=a.apply, dry_run=not a.apply)
    print(json.dumps({k: r.get(k) for k in
                      ("ok", "n_tested", "n_admitted", "n_observe", "n_rejected",
                       "applied", "contract")}, ensure_ascii=False))
    return 0 if r.get("ok") else 2


def _cmd_selftest(a) -> int:
    from validation.factor_chain.selftest import main as st
    return st()


def _cmd_all(a) -> int:
    rc = 0
    for name, fn, arg in (("audit", _cmd_audit, a), ("store", _cmd_store, a),
                          ("ic", _cmd_ic, a), ("backtest", _cmd_backtest, a),
                          ("oos", _cmd_oos, a), ("report", _cmd_report, a),
                          ("promote", _cmd_promote, a)):
        print(f"\n===== {name} =====", flush=True)
        try:
            c = int(fn(arg))
        except Exception as e:                                   # noqa: BLE001
            print(f"[{name}] 异常 {type(e).__name__}: {e}", flush=True)
            c = 2
        rc = rc or c
    return rc


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="factor-chain",
        description="DSHQuant 因子链回测（五阶段：体检→存储→IC/分层→全量回测→样本外/过拟合）")
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("audit", help="阶段一：数据体检")
    p.add_argument("--quick", action="store_true")
    p.add_argument("--force-scan", action="store_true", help="忽略 bars 扫描缓存，强制重扫")
    p.set_defaults(fn=_cmd_audit)

    p = sub.add_parser("store", help="阶段二：因子计算与存储")
    p.add_argument("--stocks", type=int, default=300)
    p.add_argument("--alpha-limit", type=int, default=0, help="0=全部可算 alpha191")
    p.add_argument("--end", default="")
    p.set_defaults(fn=_cmd_store)

    p = sub.add_parser("ic", help="阶段三：IC 分析 + 分层回测")
    p.add_argument("--horizons", default="1,5,10,20")
    p.add_argument("--top", type=int, default=60, help="进后续回测的因子数上限（0=全部）")
    p.add_argument("--min-n", type=int, default=20)
    p.set_defaults(fn=_cmd_ic)

    p = sub.add_parser("backtest", help="阶段四：全量回测")
    p.add_argument("--topn", type=int, default=20)
    p.add_argument("--rebalance", type=int, default=20)
    p.add_argument("--names", default="", help="逗号分隔；空=用阶段三入选因子")
    p.add_argument("--list-only", action="store_true")
    p.set_defaults(fn=_cmd_backtest)

    p = sub.add_parser("oos", help="阶段五：样本外验证与过拟合检测")
    p.add_argument("--trials", type=int, default=250)
    p.add_argument("--bootstrap", type=int, default=2000)
    p.add_argument("--top", type=int, default=12)
    p.set_defaults(fn=_cmd_oos)

    p = sub.add_parser("report", help="汇总五阶段为一份总报告")
    p.set_defaults(fn=_cmd_report)

    p = sub.add_parser("promote", help="准入裁决：写池登记 + 发布消费链契约（scan.py 读）")
    p.add_argument("--apply", action="store_true",
                   help="真正写入（缺省 dry-run：只裁决，不写池登记、不发布契约）")
    p.set_defaults(fn=_cmd_promote)

    p = sub.add_parser("selftest", help="离线自检")
    p.set_defaults(fn=_cmd_selftest)

    p = sub.add_parser("all", help="一条链跑完")
    p.add_argument("--stocks", type=int, default=300)
    p.add_argument("--alpha-limit", type=int, default=0)
    p.add_argument("--end", default="")
    p.add_argument("--quick", action="store_true")
    p.add_argument("--force-scan", action="store_true")
    p.add_argument("--horizons", default="1,5,10,20")
    p.add_argument("--top", type=int, default=60)
    p.add_argument("--min-n", type=int, default=20)
    p.add_argument("--topn", type=int, default=20)
    p.add_argument("--rebalance", type=int, default=20)
    p.add_argument("--names", default="")
    p.add_argument("--list-only", action="store_true")
    p.add_argument("--trials", type=int, default=250)
    p.add_argument("--bootstrap", type=int, default=2000)
    p.add_argument("--apply", action="store_true", help="promote 阶段：真正写池登记")
    p.set_defaults(fn=_cmd_all)

    args = ap.parse_args(argv)
    if not getattr(args, "fn", None):
        ap.print_help()
        return 3
    return int(args.fn(args))


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                            # noqa: BLE001
        pass
    sys.exit(main())
