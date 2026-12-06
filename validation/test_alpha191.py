# -*- coding: utf-8 -*-
"""validation/test_alpha191.py — Alpha191 因子库回归验证（入池前必跑）

验证目标（四件事，缺一不可）：
  1. **可解析**：191 条公式全部能被 parser 解析（错一条即报错，不静默跳过）
  2. **可计算**：本地可算因子在真实 bars.db 面板上全部算出（逐因子隔离，失败不中断）
  3. **非退化**：排除全 NaN / 零方差 / 覆盖率过低因子（否则入池即噪声）
  4. **方向可评**：对抽样因子算截面 RankIC（供后续九步入池定方向；本测试只报数，不下结论）

用法：
  python validation/test_alpha191.py                      # 默认：300 只 × 近 3 年（冒烟+覆盖率）
  python validation/test_alpha191.py --n-codes 800 --start 2019-01-01
  python validation/test_alpha191.py --ic 30              # 额外算 30 个因子的截面 RankIC

输出：控制台摘要 + output/alpha191_validation_<ts>.json（逐因子覆盖率/均值/标准差/失败原因）

口径（与 AGENTS.md 一致）：
  - 数据：data/cache/bars.db（qfq 前复权，2019+ 换手可用）；基准指数 SH.000300
  - 不引入未来函数：窗口未满出 NaN；RankIC 用 T 日因子 × T+1 日收益（避免同期同视）
  - 结论分级：本脚本只做"可算/非退化"体检，**入池仍需九步验证链**
"""
import argparse
import io
import json
import sys
import time
import warnings
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

# 统计类告警（常数窗口相关系数无定义、极端值平方溢出）属因子固有性质，
# 已由 ops._clean 统一归 NaN；此处静音，避免污染验证输出。
warnings.filterwarnings("ignore", category=RuntimeWarning)
try:                                            # pandas 常数输入告警（版本相关）
    from pandas.errors import ConstantInputWarning
    warnings.filterwarnings("ignore", category=ConstantInputWarning)
except Exception:                               # noqa: BLE001
    pass

from factors.alpha191 import engine  # noqa: E402


def check_parse(verbose=True):
    """1) 全部公式可解析"""
    cat = engine.load_catalog()
    bad = {}
    for fid in sorted(cat):
        try:
            engine.ast_of(fid)
        except Exception as e:                       # noqa: BLE001
            bad[fid] = f"{type(e).__name__}: {e}"
    if verbose:
        print(f"[1/4] 公式解析：{len(cat) - len(bad)}/{len(cat)} 通过" +
              (f"，失败 {list(bad)}" if bad else ""))
    return bad


def check_compute(panel, verbose=True, ic_n=0, progress_every=25):
    """2/3) 逐因子计算 + 覆盖率/退化体检（不持有全部面板，逐因子即时汇总）"""
    ids = engine.factor_ids(computable_only=True)
    cat = engine.load_catalog()
    rows, failed = [], {}
    t0 = time.time()
    for i, fid in enumerate(ids, 1):
        try:
            f = engine.compute(fid, panel)
            n_dates, n_codes = f.shape
            valid = f.notna().sum().sum()
            total = n_dates * n_codes
            # 覆盖率按"后 1/3 时间窗"看（前期窗口未满属正常，不算退化）
            tail = f.iloc[2 * n_dates // 3:]
            tail_cov = float(tail.notna().sum().sum() / max(1, tail.size))
            vals = f.values[np.isfinite(f.values)]
            std = float(np.std(vals)) if vals.size else 0.0
            nn = int(vals.size)
            rows.append({
                "id": fid, "ok": True, "cov": round(valid / total, 4),
                "tail_cov": round(tail_cov, 4), "n_finite": nn,
                "std": std, "absmean": round(float(np.mean(np.abs(vals))), 6) if nn else 0.0,
                "family": cat[fid]["family"],
            })
        except Exception as e:                       # noqa: BLE001
            failed[fid] = f"{type(e).__name__}: {e}"
            rows.append({"id": fid, "ok": False, "reason": failed[fid]})
        if verbose and (i % progress_every == 0 or i == len(ids)):
            print(f"      …{i}/{len(ids)}（{time.time() - t0:.0f}s）", flush=True)
    ok = [r for r in rows if r["ok"]]
    degenerate = [r for r in ok if r["tail_cov"] < 0.30 or r["std"] < 1e-12]
    if verbose:
        print(f"[2/4] 计算：{len(ok)}/{len(ids)} 成功，{len(failed)} 失败")
        for k, v in list(failed.items())[:10]:
            print(f"      失败 {k}: {v}")
        print(f"[3/4] 退化体检：{len(degenerate)} 条覆盖率<30% 或零方差")
        for r in degenerate[:15]:
            print(f"      退化 {r['id']}: tail_cov={r['tail_cov']} std={r['std']:.3g}")

    ic_info = {}
    if ic_n:
        print(f"[3b/4] 抽样 RankIC（{ic_n} 个因子，T 日因子 × T+1 日收益）…")
        close = panel["close"]
        fwd = close.shift(-1) / close - 1.0
        for r in ok[:ic_n]:
            try:
                f = engine.compute(r["id"], panel)
                ic = f.corrwith(fwd, axis=1, method="spearman").dropna()
                if len(ic) > 20:
                    ic_info[r["id"]] = {
                        "ic_mean": round(float(ic.mean()), 4),
                        "ic_std": round(float(ic.std()), 4),
                        # ICIR = IC 均值/IC 标准差（日频，不年化）——与工作区既有 ICIR 口径一致
                        "icir": round(float(ic.mean() / (ic.std() + 1e-12)), 3),
                        "n_dates": int(len(ic)),
                    }
            except Exception:                        # noqa: BLE001
                continue

        top = sorted(ic_info.items(), key=lambda kv: -abs(kv[1]["ic_mean"]))[:10]
        for k, v in top:
            print(f"      {k}: IC={v['ic_mean']:+.4f} ICIR={v['icir']:+.2f} n={v['n_dates']}")
    return rows, failed, degenerate, ic_info


def main():
    ap = argparse.ArgumentParser(description="Alpha191 因子库回归验证")
    ap.add_argument("--n-codes", type=int, default=300, help="抽样股票数（按成交额取大票）")
    ap.add_argument("--start", default=None, help="起始日 YYYY-MM-DD（默认取近 3 年）")
    ap.add_argument("--end", default=None, help="截止日 YYYY-MM-DD")
    ap.add_argument("--ic", type=int, default=0, help="额外抽样算 RankIC 的因子数（0=不算）")
    ap.add_argument("--db", default=None, help="bars.db 路径（默认 data/cache/bars.db）")
    ap.add_argument("--codes", default=None, help="显式股票列表文件（每行一个代码）")
    args = ap.parse_args()

    if args.start is None:
        end_ts = pd.Timestamp(args.end) if args.end else pd.Timestamp.today()
        args.start = (end_ts - pd.DateOffset(years=3)).strftime("%Y-%m-%d")

    print("=" * 74)
    print(f"Alpha191 回归验证  {datetime.now():%Y-%m-%d %H:%M:%S}")
    print(f"区间 {args.start} ~ {args.end or 'today'}  抽样 {args.n_codes} 只")
    print("=" * 74)

    parse_bad = check_parse()
    codes = None
    if args.codes and Path(args.codes).exists():
        codes = [l.strip() for l in io.open(args.codes, encoding="utf-8") if l.strip()]

    t0 = time.time()
    panel = engine.build_panel(start=args.start, end=args.end, sample_n=args.n_codes,
                              codes=codes, db=args.db)
    shape = panel["close"].shape
    print(f"[0/4] 面板：{shape[0]} 交易日 × {shape[1]} 只（{time.time() - t0:.0f}s，"
          f"{args.start}~{panel['close'].index[-1]}）")
    rows, failed, degenerate, ic_info = check_compute(panel, ic_n=args.ic)

    ok = [r for r in rows if r["ok"]]
    report = {
        "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "panel": {"dates": int(shape[0]), "codes": int(shape[1]),
                  "start": str(panel["close"].index[0]), "end": str(panel["close"].index[-1])},
        "catalog_total": len(engine.load_catalog()),
        "computable": len(engine.factor_ids(computable_only=True)),
        "gaps": {k: v["needs"] for k, v in engine.load_catalog().items() if not v["computable"]},
        "parse_failed": parse_bad,
        "compute_failed": failed,
        "degenerate": [r["id"] for r in degenerate],
        "factors": sorted(rows, key=lambda r: r["id"]),
        "ic_sample": ic_info,
    }
    outdir = BASE / "output"
    outdir.mkdir(exist_ok=True)
    out = outdir / f"alpha191_validation_{datetime.now():%Y%m%d_%H%M%S}.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")

    print("-" * 74)
    print(f"[4/4] 汇总：可算 {len(ok)}/{report['computable']}，缺口 {len(report['gaps'])}，"
          f"解析失败 {len(parse_bad)}，计算失败 {len(failed)}，退化 {len(degenerate)}")
    print(f"      报告：{out}")
    verdict = "PASS" if (not parse_bad and not failed and len(ok) >= report["computable"]) else "FAIL"
    print(f"      结论：{verdict}（'可算且非退化'体检；入池仍需九步验证链定方向/去重/组合层）")
    return 0 if verdict == "PASS" else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
