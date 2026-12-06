# -*- coding: utf-8 -*-
"""factors/alpha191 — 国泰君安 Alpha191 因子库（短周期价量因子，191 条）

模块职责：
  parser.py  公式语言 → 表达式树
  ops.py     时序 / 截面 / 逐元素算子（pandas 向量化）
  engine.py  目录加载 + 面板构建 + 求值 + 与 FACTOR_FUNCS 对接

公式与元数据存放在 config/alpha191_factors.yaml（数据驱动，改因子不改代码）。

用法：
  from factors.alpha191 import load_catalog, compute, build_panel
"""
from factors.alpha191.engine import (  # noqa: F401
    CATEGORY,
    SOURCE,
    MissingField,
    build_panel,
    close_only_funcs,
    close_only_ids,
    close_series_ids,
    compute,
    compute_many,
    factor_ids,
    family_of,
    load_catalog,
)

__all__ = [
    "load_catalog", "compute", "compute_many", "build_panel",
    "close_only_funcs", "close_only_ids", "close_series_ids", "factor_ids", "family_of",
    "CATEGORY", "SOURCE", "MissingField",
]
