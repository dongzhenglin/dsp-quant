# -*- coding: utf-8 -*-
r"""validation/test_strategy_builder.py — LLM 策略定制守卫"""
from __future__ import annotations
import sys
from pathlib import Path
BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
PASS, FAIL = [], []


def check(name, fn):
    try:
        fn(); PASS.append(name); print("PASS ", name)
    except Exception as e:  # noqa: BLE001
        FAIL.append((name, e)); print("FAIL ", name, type(e).__name__, e)


import importlib.util as IU
spec = IU.spec_from_file_location("sb", str(BASE / "tools" / "strategy_builder.py"))
SB = IU.module_from_spec(spec); spec.loader.exec_module(SB)


def t1():
    p = SB.prompt()
    assert "Schema" in p and "vol_ratio5" in p


def t2():
    bad = SB.validate_spec({"id": "x", "name": "X", "entry": "os.system('x')"})
    assert bad["ok"] is False
    good = SB.validate_spec({"id": "y", "name": "Y", "entry": "pct > 3"})
    assert good["ok"] is True


def main() -> int:
    for n, fn in (("T1 提示词", t1), ("T2 校验", t2)):
        check(n, fn)
    print(f"\\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
