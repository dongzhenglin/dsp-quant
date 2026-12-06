# -*- coding: utf-8 -*-
r"""backtest/_tearsheet_cli.py — quantstats tearsheet 的**子进程**渲染器（内部工具，不是公共 API）

为什么单独一个进程：quantstats 0.0.81 + pandas 2.x 在本进程内「先无 benchmark、后有 benchmark」
会抛 `ValueError: The truth value of a Series is ambiguous`（见 `bt_report.tearsheet()` docstring）。
子进程 = 干净解释器 ⇒ 顺序无关。

用法（仅由 `bt_report.tearsheet()` 调用）：
    python -m backtest._tearsheet_cli --returns r.csv --benchmark b.csv --out x.html --title 标题
CSV 约定：第一列 `date`（可解析日期），第二列 `ret`/`bench`（小数收益）。
"""
from __future__ import annotations

import argparse
import sys


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--returns", required=True)
    ap.add_argument("--benchmark", default="")
    ap.add_argument("--out", required=True)
    ap.add_argument("--title", default="回测报告")
    a = ap.parse_args()

    import pandas as pd
    import quantstats as qs

    r = pd.read_csv(a.returns, index_col=0, parse_dates=True).iloc[:, 0].astype(float).dropna()
    b = None
    if a.benchmark:
        b = pd.read_csv(a.benchmark, index_col=0, parse_dates=True).iloc[:, 0].astype(float).dropna()
    qs.reports.html(r, benchmark=b, output=str(a.out), title=str(a.title))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
