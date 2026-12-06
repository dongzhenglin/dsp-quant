# -*- coding: utf-8 -*-
r"""validation/test_pbo.py — ★2026-11-27 PBO/CSCV 过拟合审计（awesome-quant 评审 P0-1）

为什么有这一组
--------------
本仓已有 `stage5_oos.py::deflated_sharpe()`（单策略显著性）与 `whites_reality_check()`
（整族最大 Sharpe 显著性），但**都不回答**「从 N 个候选里挑 IS 最好，这个『最好』有多少是运气」。
`strategy/portfolio_builder.py` 穷举 C(15,8)=6,435 / C(20,10)=184,756 个组合，
`factors/` 有 Alpha191 189 条 + 多族外部因子 ⇒ 搜索宽度必须被审计。

断言
----
  A1 40 条 iid 噪声 ⇒ PBO 必须接近 0.5（0.30~0.70；反证：判据能识别"纯运气"）
  A2 1 条真信号 + 39 噪声 ⇒ PBO < 0.25（反证：真信号不能被误判成过拟合）
  A3 同输入结果可复现（CSCV 无随机性）
  A4 参数错误必须报错（N=1 / 奇数块 / 样本过短）
  A5 接线：`stage5_oos.py` 引用 `pbo_cscv` 且报告字段含 `pbo`；`promote.py` 记录 `pbo`
  B1 本组已登记进 validation/README.md

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_pbo.py
"""
import io
import sys
from pathlib import Path

import numpy as np

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== 2026-11-27 PBO/CSCV 组 ==")
from risk.pbo import pbo_cscv                                  # noqa: E402


def synth_noise(T=1200, N=40, seed=7):
    return np.random.default_rng(seed).normal(0.0, 0.01, size=(T, N))


def synth_signal(T=1200, N=40, seed=11, edge=0.0025):
    R = np.random.default_rng(seed).normal(0.0, 0.01, size=(T, N))
    R[:, 0] += edge
    return R


d_noise = pbo_cscv(synth_noise(), n_blocks=16)
check("A1 40 条 iid 噪声 ⇒ PBO≈0.5", 0.30 <= d_noise["pbo"] <= 0.70,
      "PBO=%.3f / n_combos=%d" % (d_noise["pbo"], d_noise["n_combos"]))
d_sig = pbo_cscv(synth_signal(), n_blocks=16)
check("A2 1 真信号 + 39 噪声 ⇒ PBO<0.25", d_sig["pbo"] < 0.25,
      "PBO=%.3f" % d_sig["pbo"])
d2 = pbo_cscv(synth_noise(), n_blocks=16)
check("A3 同输入可复现", abs(d2["pbo"] - d_noise["pbo"]) < 1e-12)

bad = 0
for fn, kw in ((lambda: pbo_cscv(synth_noise()[:, :1]), {}),
               (lambda: pbo_cscv(synth_noise(), n_blocks=7), {}),
               (lambda: pbo_cscv(synth_noise(T=20, N=5), n_blocks=16), {})):
    try:
        fn()
        bad += 1
    except ValueError:
        pass
check("A4 参数错误必须报错（N=1 / 奇数块 / 样本过短）", bad == 0, "未报错 %d 例" % bad)

src5 = io.open(BASE / "validation" / "factor_chain" / "stage5_oos.py", encoding="utf-8").read()
srcp = io.open(BASE / "validation" / "factor_chain" / "promote.py", encoding="utf-8").read()
check("A5 stage5 引用 pbo_cscv 且报告含 pbo；promote 记录 pbo",
      "pbo_cscv" in src5 and '"pbo": pbo' in src5 and '"pbo"' in srcp)

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("B1 本组已登记进 validation/README.md", "test_pbo.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)
