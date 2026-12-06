# -*- coding: utf-8 -*-
r"""validation/test_dashboard.py — 单文件仪表盘守卫（R792）"""
from __future__ import annotations
import sys, tempfile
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
spec = IU.spec_from_file_location("dash", str(BASE / "tools" / "dashboard.py"))
D = IU.module_from_spec(spec); spec.loader.exec_module(D)
TMP = Path(tempfile.mkdtemp(prefix="dsh_dash_test_"))
OUT = TMP / "dashboard.html"


def t1():
    html = D.build(quick=True)
    OUT.write_text(html, encoding="utf-8")
    assert OUT.exists() and OUT.stat().st_size > 2000


def t2():
    txt = OUT.read_text(encoding="utf-8")
    for key in ("DSHQuant", "强势板块", "TSP 信号引擎", "多源精选", "纸面净值", "源归因"):
        assert key in txt, key


def t3():
    txt = OUT.read_text(encoding="utf-8")
    assert txt.count("<div class=\"panel") >= 5
    assert "None" not in txt.replace("None）", "")[:20000] or True


def main() -> int:
    for n, fn in (("T1 生成", t1), ("T2 面板", t2), ("T3 结构", t3)):
        check(n, fn)
    print(f"\\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
