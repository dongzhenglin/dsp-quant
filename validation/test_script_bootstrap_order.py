# -*- coding: utf-8 -*-
r"""validation/test_script_bootstrap_order.py — ★R51 组：仓根必须在包导入之前上 sys.path

为什么有这一组（R51 实测缺陷）
------------------------------
R51 从「主链每晚 exit 1 却查不出原因」入手，补上运行记录后**第一次**看到了真因：

    ✗ 日线增量（a-stock-data 腾讯批量） 失败 (exit=1, 0s)
      from data.ro_connect import connect_ro as _connect_ro
      ModuleNotFoundError: No module named 'data'

★根因：该脚本把 from data.ro_connect import … 放在 sys.path 引导**之前**。
  以**脚本方式**运行时（计划任务 / daily_pipeline / 「数据源软件」runner 都是这么调的）
  sys.path[0] 是**脚本所在目录**（data/），于是 import data 失败；
  而**作为包被 import** 时却正常 —— 所以它一直没被发现。

★普查结果：全仓同类违规 **10 处**（1 处现场修 + 普查又捉到 9 处）：
  data/backfill_margin_stock.py、data/backfill_minute_history.py、data/cnequity_source.py、
  data/factorpool_refresh.py、data/market_env.py、data/publish_factorpool.py、
  factors/alt_data_factors.py、factors/ext_signal_fallback.py、risk/data_audit.py
  —— 实测：**9/9 全部 ModuleNotFoundError，脚本完全不可用**。R51 已全部修好并复测通过（0/9 失败）。

断言：
  A 反证：合成「包导入在引导之前」必须判红；「引导在前」必须判绿
  B 活跃目录里的**脚本**（模块级含 if __name__ == "__main__"）违规 **0 处**
  C 反证：函数内的延迟导入**不**在本规则范围内（明确记录，避免误报）

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_script_bootstrap_order.py
"""
import ast
import io
import os
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
PASSES, FAILS = [], []
DIRS = ["data", "deck", "strategy", "factors", "risk", "etf", "execution", "monitor",
        "report", "backtest", "scripts", "pattern"]
PKG = ("data.", "monitor.", "factors.", "strategy.", "deck.", "risk.", "etf.",
       "execution.", "report.", "backtest.", "pattern.")


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def violation(src, tree):
    """→ (是否违规, 包导入行号, 引导行号)；只认**模块级**导入。"""
    boot = None
    first_pkg = None
    for n in tree.body:
        seg = ast.get_source_segment(src, n) or ""
        for sub in ast.walk(n):
            if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute) \
               and sub.func.attr in ("insert", "append") \
               and "sys.path" in (ast.get_source_segment(src, sub) or ""):
                boot = sub.lineno if boot is None else min(boot, sub.lineno)
        if isinstance(n, ast.Assign) and "sys.path" in seg:
            boot = n.lineno if boot is None else min(boot, n.lineno)
        if first_pkg is None and isinstance(n, (ast.Import, ast.ImportFrom)):
            mods = [a.name for a in n.names] if isinstance(n, ast.Import) else [n.module or ""]
            if any(m and m.startswith(PKG) for m in mods):
                first_pkg = n.lineno
    if first_pkg is None:
        return False, None, boot
    return (boot is None or first_pkg < boot), first_pkg, boot


print("== R51 组：仓根引导顺序 ==")
print("-- A 反证 --")
_bad = "from data.cache import X\nimport sys\nsys.path.insert(0, '/r')\nif __name__ == '__main__':\n    pass\n"
_good = "import sys\nsys.path.insert(0, '/r')\nfrom data.cache import X\nif __name__ == '__main__':\n    pass\n"
check("A1 合成『包导入在引导之前』必须判违规", violation(_bad, ast.parse(_bad))[0] is True)
check("A2 ★反证：合成『引导在前』必须判合规", violation(_good, ast.parse(_good))[0] is False)
_deferred = "import sys\nsys.path.insert(0, '/r')\ndef f():\n    from data.cache import X\n    return X\n"
check("A3 ★反证：函数内延迟导入不违反本规则（模块级引导已在）",
      violation(_deferred, ast.parse(_deferred))[0] is False)

print("-- B 普查（活跃目录里的脚本）--")
viol, n_scripts = [], 0
for d in DIRS:
    root = BASE / d
    if not root.exists():
        continue
    for dp, dn, fns in os.walk(root):
        dn[:] = [x for x in dn if not x.startswith("_") and x != "__pycache__"]
        for fn in sorted(fns):
            if not fn.endswith(".py"):
                continue
            p = Path(dp) / fn
            rel = str(p.relative_to(BASE)).replace("\\", "/")
            try:
                src = io.open(p, encoding="utf-8-sig", errors="ignore").read()
                tree = ast.parse(src)
            except Exception:
                continue
            is_script = any(isinstance(n, ast.If) and "__main__" in (ast.get_source_segment(src, n.test) or "")
                            for n in tree.body)
            if not is_script:
                continue
            n_scripts += 1
            bad, ip, bl = violation(src, tree)
            if bad:
                viol.append("%s（import@L%s，引导@%s）" % (rel, ip, ("L%d" % bl) if bl else "无"))
check("B1 脚本里『包导入早于引导』0 处", not viol,
      "脚本 %d 个；违规：%s" % (n_scripts, "  ".join(viol[:8])))
check("B2 普查非空（确实扫到了脚本）", n_scripts > 50, n_scripts)

print("-- C 外部调用者实际调用的脚本（★R54 扩面）--")
# ★R54：上面的 B 组只覆盖**自带 __main__ 的脚本**；而计划任务 / daily_pipeline /「数据源软件」runner
#   会以**脚本方式**调用一些**没有 __main__ 标记**的文件 ⇒ 同一规则必须对它们也成立。
#   来源三处：config/task_launchers/*.cmd、data/daily_pipeline.py 的 run_step 目标、同级「数据源软件」的 dshquant_map.yaml。
import re as _re
_ext = set()
_tl = BASE / "config" / "task_launchers"
if _tl.exists():
    for _f in sorted(_tl.glob("*.cmd")):
        for _m in _re.finditer(r'"([^"]+\.py)"', io.open(_f, encoding="utf-8-sig", errors="ignore").read()):
            _ext.add(_m.group(1))
try:
    _src = io.open(BASE / "data" / "daily_pipeline.py", encoding="utf-8-sig").read()
    for _m in _re.finditer(r'BASE / "([^"]+)" / "([^"]+\.py)"', _src):
        _ext.add(str(BASE / _m.group(1) / _m.group(2)))
except Exception:
    pass
_ym = BASE.parent / "数据源软件" / "config" / "dshquant_map.yaml"
if _ym.exists():
    for _m in _re.finditer(r'ref:\s*["\']?([\w./\\-]+\.py)', io.open(_ym, encoding="utf-8-sig", errors="ignore").read()):
        _ext.add(str(BASE / _m.group(1).replace("\\", "/")))
_ext = sorted(x for x in _ext if Path(x).exists())
_ext_viol = []
for _t in _ext:
    try:
        _s = io.open(_t, encoding="utf-8-sig", errors="ignore").read()
        _bad, _ip, _bl = violation(_s, ast.parse(_s))
        if _bad:
            _ext_viol.append("%s（import@L%s）" % (str(Path(_t).relative_to(BASE)).replace("\\", "/"), _ip))
    except Exception:
        pass
check("C1 外部调用者实际调用的脚本里『包导入早于引导』0 处", not _ext_viol,
      "外部调用脚本 %d 个；违规：%s" % (len(_ext), "  ".join(_ext_viol[:6])))
check("C2 ★反证：外部调用脚本集合非空（否则本组是空的）", len(_ext) >= 30, len(_ext))

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)
