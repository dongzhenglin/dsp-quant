# -*- coding: utf-8 -*-
"""data/py_runtime.py  统一解析子步骤该用哪个 Python。

背景（2026-09-12）：daily_pipeline / manual_update_worker / dev_auto 等用
  `PY = sys.executable`。若父进程是系统 Python（无 numpy/pandas），整条链的子步骤
  会在 import 阶段瞬间失败、产出（opp_pool / pitch_v2 / tech_pitch / daily_report）
  全空，却仍被 run_step 记成   接口面板就永远 404。
  规则：仓库自带解释器优先（.venv > runtime/python > portable-py），其次当前解释器。

用法：
    from data.py_runtime import repo_python
    PY = repo_python()
"""
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent

_CANDIDATES = (
    BASE / ".venv" / "Scripts" / "python.exe",       # Windows venv（开发机）
    BASE / ".venv" / "bin" / "python",               # *nix venv
    BASE / "runtime" / "python" / "python.exe",      # 发布包内置便携 Python
    BASE / "portable-py" / "Scripts" / "python.exe", # 另一套便携目录约定
)


def repo_python() -> str:
    """仓库自带 Python 的绝对路径；都没有时回退当前解释器（保持老行为）。"""
    for _c in _CANDIDATES:
        if _c.exists():
            return str(_c)
    return sys.executable
