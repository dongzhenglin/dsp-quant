# -*- coding: utf-8 -*-
"""scripts/register_alpha191.py — 把 Alpha191 因子族纳入因子库 + 产出接入用「三件套」暂存件

做三件事（可分别执行）：
  1. --register（默认）：把 config/alpha191_factors.yaml 里**本地可算**的因子注册进
     因子池 FactorRegistry（data/cache/factor_pool.db），状态一律 candidate
     —— 未过九步验证链不得 active（AGENTS.md 铁律）。
  2. --emit-scores：按因子池「三件套」契约产出**暂存件**（不写外部因子池目录）：
       output/alpha191/daily_scores_<date>_<ts>.csv   逐日逐股 {因子}_rank（0-1 截面 rank）
       output/alpha191/factor_manifest_<date>.json    category=alpha191（决定信号族自动归类）
     暂存位置的理由：外部因子池（量化代码库思路库/因子池）是**独立生产方**，
     本仓库只做研究；未经验证链的因子直接落到消费目录 = 绕过入池闸门（禁止）。
     验证通过后，把这两个文件按契约并入外部池的 daily_scores/ 与 factor_manifest_*.json 即可。
  3. --summary：打印目录/缺口/退化体检摘要。

用法：
  .venv\\Scripts\\python.exe scripts/register_alpha191.py --register
  .venv\\Scripts\\python.exe scripts/register_alpha191.py --register --emit-scores --n-codes 300 --start 2024-01-01
"""
import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import numpy as np                                             # noqa: E402
import pandas as pd                                            # noqa: E402

from factors.alpha191 import engine as a191                    # noqa: E402
from factors.pool.registry import FactorRegistry               # noqa: E402


def do_register(reg: FactorRegistry) -> None:
    """注册（复用 lifecycle 的族注册逻辑，单一真源）"""
    from factors.pool.lifecycle import register_alpha191_family
    register_alpha191_family(reg)


def do_summary() -> dict:
    cat = a191.load_catalog()
    comp = a191.factor_ids(computable_only=True)
    gaps = {k: v["needs"] for k, v in cat.items() if not v["computable"]}
    out = {"total": len(cat), "computable": len(comp), "gaps": gaps,
           "close_only": len(a191.close_only_ids())}
    print(f"Alpha191 目录：{out['total']} 条 | 本地可算 {out['computable']} 条 | "
          f"仅用 CLOSE 的 {out['close_only']} 条")
    for k, v in gaps.items():
        print(f"  缺口 {k}: needs={v} — {cat[k]['note'] or cat[k]['formula'][:60]}")
    return out


def do_emit_scores(n_codes: int, start: str, end: str = None, panel=None, outdir=None) -> dict:
    """产出三件套暂存件（daily_scores rank CSV + factor_manifest JSON）"""
    if panel is None:
        panel = a191.build_panel(start=start, end=end, sample_n=n_codes)
    ids = a191.factor_ids(computable_only=True)
    close = panel["close"]
    frames, failed = {}, {}
    for fid in ids:
        try:
            f = a191.compute(fid, panel)
            frames[fid] = f.rank(axis=1, method="average", pct=True)   # 0-1 截面 rank
        except Exception as e:                                          # noqa: BLE001
            failed[fid] = f"{type(e).__name__}: {e}"

    outdir = Path(outdir) if outdir else BASE / "output" / "alpha191"
    outdir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    last = str(close.index[-1])

    # 1) daily_scores：date/code + {因子}_rank
    long = pd.DataFrame({f"{fid}_rank": fr.stack() for fid, fr in frames.items()})
    long.index.names = ["date", "code"]
    csv = outdir / f"daily_scores_{last}_{ts}.csv"
    long.reset_index().to_csv(csv, index=False, encoding="utf-8-sig")

    # 2) factor_manifest：category 决定信号族自动归类（主系统消费端）
    manifest = {
        "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "category": a191.CATEGORY,
        "source": a191.SOURCE,
        "pool": "staging",          # ★暂存：未验证链，不得直接入外部因子池
        "panel": {"dates": int(close.shape[0]), "codes": int(close.shape[1]),
                  "start": str(close.index[0]), "end": last},
        "factors": [
            {"name": fid, "category": a191.CATEGORY,
             "family": a191.family_of(fid),
             "direction": None, "icir120": None, "status": "candidate",
             "formula": a191.load_catalog()[fid]["formula"]}
            for fid in ids
        ],
    }
    mpath = outdir / f"factor_manifest_{last}.json"
    mpath.write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")

    cov = float(long.notna().sum().sum() / long.size)
    print(f"三件套暂存件已产出（未入池）：\n  {csv}\n  {mpath}")
    print(f"  面板 {close.shape[0]} 交易日 × {close.shape[1]} 只 | 因子 {len(frames)} 个 | "
          f"整体 non-null {cov:.1%} | 计算失败 {len(failed)}")
    return {"csv": str(csv), "manifest": str(mpath), "failed": failed,
            "factors": len(frames), "coverage": round(cov, 4)}


def main():
    ap = argparse.ArgumentParser(description="Alpha191 因子族纳库 + 三件套暂存件产出")
    ap.add_argument("--register", action="store_true", help="注册进因子池（默认动作）")
    ap.add_argument("--emit-scores", action="store_true", help="产出 daily_scores/manifest 暂存件")
    ap.add_argument("--summary", action="store_true", help="打印目录与缺口摘要")
    ap.add_argument("--n-codes", type=int, default=300, help="计算面板抽样股票数")
    ap.add_argument("--start", default=None, help="面板起始日 YYYY-MM-DD（默认近 2 年）")
    ap.add_argument("--end", default=None, help="面板截止日 YYYY-MM-DD")
    args = ap.parse_args()

    if not (args.register or args.emit_scores or args.summary):
        args.register = args.summary = True

    if args.start is None:
        end_ts = pd.Timestamp(args.end) if args.end else pd.Timestamp.today()
        args.start = (end_ts - pd.DateOffset(years=2)).strftime("%Y-%m-%d")

    if args.summary:
        do_summary()
    if args.register:
        do_register(FactorRegistry())
    if args.emit_scores:
        do_emit_scores(args.n_codes, args.start, args.end)
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
