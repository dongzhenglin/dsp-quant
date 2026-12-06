# -*- coding: utf-8 -*-
r"""validation/test_portfolio_attribution.py — 组合归因（Brinson-Fachler + Carino）回归用例

★2026-10-04 新增。目的：把 `risk/portfolio_attribution.py` 的**契约**钉住，避免后续改动悄悄破坏
① 归因恒等式；② 输入护栏；③ **PIT 行业口径与 `data/industry_asof.py` 一致**（本模块为向量化重写，
   必须与"官方那一个"逐格相等，否则同一句话两个数）；④ 配置/落盘契约。

用例分四组：
  A. 数学恒等式与护栏（直接复用模块 `run_selftest()` 的 13 条，不重复实现）
  B. PIT 行业一致性：`industry_matrix()` == `data.industry_asof.industry_asof()`（逐格）
  C. 实盘持仓适配：合成 portfolio json → 每日等权、Σwp = 1、退出日不再持有
  D. 配置与入口：`config/attribution.yaml(.example)` 可读；CLI `--selftest` 退出码 0

复跑：D:\DEEPSEEK\DSHQuant\.venv\Scripts\python.exe -X utf8 validation\test_portfolio_attribution.py
"""
import json
import sys
import tempfile
from pathlib import Path

import pandas as pd

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.industry_asof import industry_asof, normalize_code          # noqa: E402
from risk import portfolio_attribution as pa                          # noqa: E402

fails = []


def check(name, cond, detail=""):
    print(("  [OK]   " if cond else "  [FAIL] ") + name + (("  " + str(detail)) if detail else ""))
    if not cond:
        fails.append(name)


def group(title):
    print("\n" + title)


# ── A. 数学恒等式与护栏（13 条自检）
group("A. 数学恒等式与护栏（模块 run_selftest，13 条）")
rc = pa.run_selftest(verbose=False)
check("A1 run_selftest 13/13 通过", rc == 0, f"rc={rc}")

# kappa 的两条性质：对称性 k(a,b)==k(b,a)；a==b 时取极限 1/(1+a)；其余情形落在两侧极限之间
_k1, _k2 = pa.kappa(0.05, 0.01), pa.kappa(0.01, 0.05)
check("A2 kappa 对称 + 极限 + 区间夹逼",
      abs(_k1 - _k2) < 1e-15 and abs(pa.kappa(0.05, 0.05) - 1 / 1.05) < 1e-15
      and min(1 / 1.05, 1 / 1.01) < _k1 < max(1 / 1.05, 1 / 1.01),
      f"k(0.05,0.01)={_k1:.8f} k(0.01,0.05)={_k2:.8f}")

# Carino 缩放系数之和 ≡ 区间主动收益（独立于 brinson 的纯公式检验）
_pr = {"2024-01-01": (0.012, -0.004), "2024-01-02": (-0.006, 0.003), "2024-01-03": (0.02, 0.011)}
_sc, _rp, _rb = pa.carino_scales(_pr)
_lhs = sum((a - b) * _sc[d] for d, (a, b) in _pr.items())
check("A3 Carino：Σ(逐期主动×缩放) == 区间几何主动",
      abs(_lhs - (_rp - _rb)) < 1e-14, f"残差={_lhs - (_rp - _rb):.2e}")

# ── B. PIT 行业口径一致性（向量化实现 vs 官方逐日实现）
group("B. PIT 行业：industry_matrix 与 industry_asof 逐格一致")
_dates = ["2020-07-01", "2021-06-30", "2023-06-30", "2025-06-30", "2026-09-30"]
_codes = ["600519.SH", "000001.SZ", "600276.SH", "300750.SZ", "688111.SH", "000004.SZ"]
mat, cov = pa.industry_matrix(_dates, _codes, level="l1", by="start")


def _same(want, got):
    """标签等价判定：None / NaN / 空串都视为「无标签」。"""
    a = None if (want is None or (isinstance(want, float) and pd.isna(want))) else str(want)
    b = None if (got is None or (isinstance(got, float) and pd.isna(got)) or str(got) == "") else str(got)
    return (a is None and b is None) or (a is not None and a == b)


diff = []
nan_pairs = 0
for d in _dates:
    ref = industry_asof(d)
    for c in _codes:
        c6 = normalize_code(c)
        want = (ref.get(c6) or {}).get("l1")
        got = mat.loc[d, c]
        if want is None and (got is None or (isinstance(got, float) and pd.isna(got)) or got == ""):
            nan_pairs += 1
            continue
        if not _same(want, got):
            diff.append((d, c6, want, got))
check("B1 l1 逐格一致（生效日口径）", not diff, f"不一致 {len(diff)} 格 {diff[:3]}；双方同为空 {nan_pairs} 格")
check("B2 覆盖率字段自洽", cov["n_codes_with_history"] <= cov["n_codes"] and 0 <= cov["code_coverage"] <= 1,
      f'{cov["n_codes_with_history"]}/{cov["n_codes"]}')

mat_u, _ = pa.industry_matrix(_dates, _codes, level="l1", by="update")
diff_u = []
for d in _dates:
    ref = industry_asof(d, by="update")
    for c in _codes:
        c6 = normalize_code(c)
        want = (ref.get(c6) or {}).get("l1")
        got = mat_u.loc[d, c]
        if not _same(want, got):
            diff_u.append((d, c6, want, got))
check("B3 update 口径（更严格 PIT）也逐格一致", not diff_u, f"不一致 {len(diff_u)} 格 {diff_u[:3]}")

# 上市前日期必须无标签（前视守卫）：无历史记录的代码不应有行业
mat_early, _ = pa.industry_matrix(["2020-07-01"], ["920001.BJ", "301001.SZ"], level="l1")
check("B4 无历史记录的代码 → 无标签（不臆造行业）",
      all(v is None or (isinstance(v, float) and pd.isna(v)) or v == ""
          for v in mat_early.loc["2020-07-01"].tolist()))

# ── C. 实盘持仓适配
group("C. 实盘持仓 json → 每日等权权重")
with tempfile.TemporaryDirectory() as td:
    p = Path(td) / "portfolio_test.json"
    p.write_text(json.dumps({
        "positions": [
            {"code": "600519.SH", "name": "贵州茅台", "entry_date": "2026-09-14", "status": "holding"},
            {"code": "002263.SZ", "name": "大东南", "entry_date": "2026-09-14", "status": "holding"},
            {"code": "002902.SZ", "name": "铭普光磁", "entry_date": "2026-09-14", "status": "exit",
             "exit": {"date": "2026-09-15", "price": None, "reason": "manual"}},
            {"code": "", "entry_date": "2026-09-14"},              # 脏行：应被如实跳过
            {"code": "600177.SH", "name": "雅戈尔", "entry_date": "2026-09-14",
             "status": "over_limit"},                              # ≤5 纪律拒绝：从未买入 → 必须排除
        ]
    }, ensure_ascii=False), encoding="utf-8")
    wp, meta = pa.portfolio_weights_from_json(p)
    sums = wp.sum(axis=1)
    check("C1 每日权重加总为 1", bool(((sums - 1.0).abs() < 1e-12).all()), f"min={sums.min():.6f} max={sums.max():.6f}")
    check("C5 over_limit（≤5 纪律拒绝）不计入持仓",
          "600177.SH" not in wp.columns and len(meta["excluded"]) == 1
          and meta["excluded"][0]["status"] == "over_limit",
          f'excluded={meta["excluded"]}')
    check("C2 退出股在退出后不再持有",
          float(wp.loc[wp.index > "2026-09-15", "002902.SZ"].abs().sum()) == 0.0)
    check("C3 退出日当天仍持有", "002902.SZ" in wp.columns and float(wp.loc["2026-09-15", "002902.SZ"]) > 0)
    check("C4 脏行被记录而非静默", len(meta["skipped"]) == 1 and meta["n_codes"] == 3,
          f'skipped={meta["skipped"]}')

# ── D. 配置与入口契约
group("D. 配置与 CLI 入口")
cfg, err = pa.load_config()
check("D1 config/attribution.yaml(.example) 可读且含护栏键",
      set(cfg["guards"]) >= {"weight_sum_tol", "identity_tol", "max_abs_return"}, err or "")
check("D2 缺省值齐全", all(k in cfg["defaults"] for k in
                          ("stocks", "topn", "rebalance", "start", "benchmark",
                           "industry_level", "industry_by", "fallback_sector")))
check("D3 不存在的配置 → 降级内置缺省（不抛异常）",
      pa.load_config("no_such_cfg_xyz.yaml")[0]["defaults"]["topn"] == 20)
check("D4 CLI --selftest 退出码 0", pa.main(["--selftest"]) == 0)

print("\n" + "=" * 66)
print(f"结果：{'全部通过' if not fails else 'FAIL ' + str(fails)}")
print("=" * 66)
sys.exit(1 if fails else 0)
