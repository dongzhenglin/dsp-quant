# -*- coding: utf-8 -*-
r"""validation/test_tearsheet.py — ★2026-11-27 P1-1：quantstats tearsheet 接线守卫

为什么有这一组
--------------
`quantstats 0.0.81` 早就在 requirements.txt 里，但全仓 `import quantstats` 命中 **0**
（awesome-quant 评审实测）——「已装未用」是最便宜的可借能力。本组守住三件事：
① 真的能产出非空 HTML（不是静默 0 字节）；② 日期索引被正确构造；③ 样本太短如实报错，
不写空文件；④ `bt_runner` 的 `--tearsheet` 开关真的接到 `bt_report.tearsheet()`。

断言
----
  A1 500 日合成收益 ⇒ HTML 存在 / >50KB / 含 Sharpe 与标题
  A2 带 benchmark ⇒ 正常产出（不因基准长度不同崩）
  A3 少于 30 点 ⇒ 抛 ValueError（不得静默写空文件）
  A4 非 DatetimeIndex（RangeIndex）⇒ 自动构造工作日索引并产出
  B1 接线：bt_report 有 tearsheet()，bt_runner 有 tearsheet 参数与调用
  B2 本组已登记进 validation/README.md

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_tearsheet.py
"""
import io
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== 2026-11-27 tearsheet 组 ==")
from backtest.bt_report import tearsheet                        # noqa: E402

tmp = Path(tempfile.mkdtemp(prefix="ts_guard_"))
rng = np.random.default_rng(3)
r = pd.Series(rng.normal(0.0005, 0.01, 500), index=pd.bdate_range("2024-01-01", periods=500))
out1 = tmp / "a.html"
p1 = tearsheet(r, out_path=out1, title="守卫自检")
txt = p1.read_text(encoding="utf-8", errors="ignore")
check("A1 500 日合成 ⇒ HTML 非空且含 Sharpe/标题",
      p1.exists() and p1.stat().st_size > 50_000 and "Sharpe" in txt and "守卫自检" in txt,
      "bytes=%d" % p1.stat().st_size)

bench = pd.Series(rng.normal(0.0002, 0.008, 500), index=r.index)
p2 = tearsheet(r, benchmark=bench, out_path=tmp / "b.html", title="带基准")
check("A2 带 benchmark ⇒ 正常产出", p2.exists() and p2.stat().st_size > 50_000,
      "bytes=%d" % p2.stat().st_size)

try:
    tearsheet(pd.Series([0.01] * 10), out_path=tmp / "c.html")
    ok3 = False
except ValueError:
    ok3 = True
check("A3 少于 30 点 ⇒ 抛 ValueError（不写空文件）", ok3 and not (tmp / "c.html").exists())

p4 = tearsheet(pd.Series(rng.normal(0.0005, 0.01, 200)), out_path=tmp / "d.html", title="RangeIndex")
check("A4 非 DatetimeIndex ⇒ 自动构造工作日索引", p4.exists() and p4.stat().st_size > 50_000)

src_rep = io.open(BASE / "backtest" / "bt_report.py", encoding="utf-8").read()
src_run = io.open(BASE / "backtest" / "bt_runner.py", encoding="utf-8").read()
check("B1 接线：bt_report.tearsheet + bt_runner 参数/调用",
      "def tearsheet(" in src_rep and "import quantstats" in src_rep
      and "tearsheet: bool = False" in src_run and "_btr.tearsheet(" in src_run)

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("B2 本组已登记进 validation/README.md", "test_tearsheet.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)
