# -*- coding: utf-8 -*-
r"""validation/test_stale_abs_root.py — ★R45 组：**陈旧绝对根**（跨盘搬家）永久断言

为什么有这一组（R45 实测缺陷，有据）
------------------------------------
主系统从 `D:\DEEPSEEK\DSHQuant` 搬到 `D:\华为家庭存储\DEEPSEEK\DSHQuant` 后，代码/配置里仍有
一批**硬编码旧根**的路径，而旧位置**并没有消失** —— 它变成了一个只剩 `config/data/report`
的**桩目录**。于是：

  · `Path(p).exists()` **为真** ⇒ 一切"存在性检查"全部放行（`runner.py` 的 gate 也一样）；
  · 但 `<桩>/data/cache/bars.db`、`<桩>/data/incremental_daily_astock.py`、
    `<桩>/monitor/changes.py`、`<桩>/strategy/portfolio.py` **全都不存在**。

实测后果（本轮修前）：
  · `数据源软件\config\dshquant_map.yaml` 的 `dshquant_root` 指向桩目录 ⇒ 实测
    **118 条 writers 全部解析失败**（修复后 118/118 命中）；
  · `data\migration\_common.py` 硬编码旧根 ⇒ `p12_val_extend.py` 跑起来后**日志写进桩树**，
    且 `<桩>/data/cache/valuation.db` 不存在而直接抛错；桩树 manifest 里还留着
    `P10.sw_industry: failed / unable to open database file`。

★★判据（与 R45 报告一致）
  ① **不用 exists()**：用**标记文件**（`deck/deck_server.py` + `main.py`）判"是不是主系统"；
     A2 是**反证项** —— 桩形态目录必须被判 False（同时打印其 exists() 为真，证明判据有判别力）。
  ② **代码级字面量**（AST 字符串常量、剔 docstring）里不得再出现旧根；docstring/注释里的旧根
     **只统计不判红**（历史叙述，不影响行为）。

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_stale_abs_root.py
"""
import ast
import io
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
PY = sys.executable
PASSES, FAILS = [], []

# ★2026-11-18：仓库已整体迁到 D:\DEEPSEEK —— 旧根随之变为**云盘路径**；
#   原来匹配 `[Dd]:[\\/]DEEPSEEK` 会把新仓根（正确路径）全部误报（实测 102 处假红）。
OLD_ROOT_RE = re.compile(r"[Dd]:[\\/]华为家庭存储[\\/]DEEPSEEK")
DSHQ_MARKERS = ("deck/deck_server.py", "main.py")
ACTIVE_DIRS = ["data", "deck", "strategy", "factors", "risk", "etf", "execution", "monitor",
               "report", "backtest", "scripts", "validation", "pattern", "assets/skills",
               "harness/home/skills"]
SKIP_PARTS = ("data/migration/evidence", "harness/.staging", "__pycache__", "_tmp")
SELF = "validation/test_stale_abs_root.py"
SR = BASE.parent / "数据源软件"
_OLD_LITERAL = "D:" + chr(92) + "华为家庭存储" + chr(92) + "DEEPSEEK" + chr(92) + "DSHQuant"


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def looks_like_dshquant(p) -> bool:
    """标记文件判据：**存在 ≠ 可用**（桩目录 exists() 也为真）。"""
    if not p:
        return False
    b = Path(p)
    return all((b / m).exists() for m in DSHQ_MARKERS)


def docstring_lines(tree) -> set:
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if n.body and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant) \
               and isinstance(n.body[0].value.value, str):
                e = n.body[0].value
                out.update(range(e.lineno, (e.end_lineno or e.lineno) + 1))
    return out


def _py_files():
    for d in ACTIVE_DIRS:
        root = BASE / d
        if not root.exists():
            continue
        for dp, dn, fns in os.walk(root):
            dn[:] = [x for x in dn if x != "__pycache__"]
            for fn in fns:
                if not fn.endswith(".py"):
                    continue
                p = Path(dp) / fn
                rel = str(p.relative_to(BASE)).replace("\\", "/")
                if rel == SELF or any(s in rel for s in SKIP_PARTS):
                    continue
                yield p, rel


def selfheal_root(config_dir: Path) -> str:
    """在**给定的配置目录**上跑一次 Registry，返回它解析出的 dshquant_root（子进程，避免污染本进程）。"""
    r = subprocess.run([PY, "-B", "-X", "utf8", "-c",
                        "import sys;sys.path.insert(0,r'%s');"
                        "from datasource.core.registry import Registry;"
                        "reg=Registry(config_dir=r'%s').load();"
                        "print(reg.dshquant_root)" % (SR, config_dir)],
                       cwd=str(SR), capture_output=True, timeout=180)
    lines = (r.stdout or b"").decode("utf-8", "replace").strip().splitlines()
    return lines[-1] if lines else ""


print("== R45 组：陈旧绝对根（跨盘搬家）回归 ==")
print("-- A 判据本身（含反证）--")
check("A1 仓根通过标记判据（%s）" % "/".join(DSHQ_MARKERS), looks_like_dshquant(BASE), BASE)

with tempfile.TemporaryDirectory() as td:
    stub = Path(td) / "DSHQuant"
    for sub in ("config", "data", "report"):
        (stub / sub).mkdir(parents=True)
    check("A2 ★反证：桩形态目录 exists()=True 但标记判据判 False",
          stub.exists() and not looks_like_dshquant(stub),
          "exists=%s 缺=%s" % (stub.exists(), "/".join(DSHQ_MARKERS)))
check("A3 空值判 False", looks_like_dshquant("") is False)
check("A4 不存在的路径判 False", looks_like_dshquant(Path(tempfile.gettempdir()) / "_nope_r45") is False)

print("-- B 数据源软件的 dshquant_root（同级存在时）--")
if not SR.exists():
    print("  --  跳过：同级无「数据源软件」（开源包不含它，属正常）")
else:
    import yaml
    for fn in ("dshquant_map.yaml", "chain_map.yaml"):
        p = SR / "config" / fn
        if not p.exists():
            check("B %s 存在" % fn, False, str(p))
            continue
        val = (yaml.safe_load(p.read_text(encoding="utf-8")) or {}).get("dshquant_root")
        check("B1 %s 的 dshquant_root 通过标记判据" % fn, looks_like_dshquant(val), val)
    got = selfheal_root(SR / "config")
    check("B2 Registry().load() 解析出的根通过标记判据", looks_like_dshquant(got), got)
    with tempfile.TemporaryDirectory() as td2:
        (Path(td2) / "dshquant_map.yaml").write_text(
            "version: 1\ndshquant_root: " + _OLD_LITERAL.replace(chr(92), "/") + "\n", encoding="utf-8")
        healed = selfheal_root(Path(td2))
    check("B3 ★反证：坏配置（写回旧根）必须自愈到真仓根", looks_like_dshquant(healed) and Path(healed) == BASE,
          healed)

print("-- C 活跃代码里不得再有旧根字面量 --")
code_hits, doc_hits, comment_hits = [], [], 0
for p, rel in _py_files():
    try:
        # ★R47：用 utf-8-sig 读 —— 带 BOM 的 .py 用 utf-8 读会**解析失败**（实测 5 个文件因此在
        #   R45/R46 的 AST 扫描里被**静默跳过**，其中 2 个确实藏着真缺陷：见 R47 报告）。
        src = io.open(p, encoding="utf-8-sig", errors="ignore").read()
        tree = ast.parse(src)
    except Exception:
        continue
    if not OLD_ROOT_RE.search(src):
        continue
    ds = docstring_lines(tree)
    for n in ast.walk(tree):
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and OLD_ROOT_RE.search(n.value):
            (doc_hits if n.lineno in ds else code_hits).append("%s:%d" % (rel, n.lineno))
    for i, ln in enumerate(src.splitlines(), 1):
        if OLD_ROOT_RE.search(ln) and ln.strip().startswith("#"):
            comment_hits += 1
check("C1 活跃代码**代码级**字面量 0 处", not code_hits,
      ("%d 处：" % len(code_hits)) + ", ".join(code_hits[:6]))
check("C2 ★反证：判据对已知旧根串确实报真（有判别力）", bool(OLD_ROOT_RE.search(_OLD_LITERAL)),
      OLD_ROOT_RE.pattern)

# ★C3：**可执行启动器**（.ps1/.cmd/.bat/.vbs）里的旧根 —— 这类文件一跑就对着错的地方执行，
#   比代码里的常量更危险。★实测（R45）：deck/start_deck_detached.ps1 指向已不存在的
#   D:\DEEPSEEK\_deck_start.cmd（文档里的 Deck 重启入口）⇒ 正是这一类。
LAUNCH_EXT = (".ps1", ".cmd", ".bat", ".vbs")
launch_hits = []
for dp, dn, fns in os.walk(BASE):
    # ★排除：环境目录 + 以 `_` 开头的临时/排查目录（_tmp/_probe_ff/_factory_tmp/_sh ...）
    dn[:] = [x for x in dn if x not in (".git", ".venv", "node_modules", "__pycache__", "dist",
                                        "build", "backups", "logs", "output", "data",
                                        "harness", "vendor") and not x.startswith("_")]
    for fn in fns:
        if not fn.endswith(LAUNCH_EXT):
            continue
        p = Path(dp) / fn
        rel = str(p.relative_to(BASE)).replace("\\", "/")
        try:
            txt = io.open(p, encoding="utf-8-sig", errors="ignore").read()   # ★R47：BOM 安全
        except Exception:
            continue
        for i, ln in enumerate(txt.splitlines(), 1):
            if OLD_ROOT_RE.search(ln):
                launch_hits.append("%s:%d" % (rel, i))
check("C3 可执行启动器（%s）里旧根 0 处" % "/".join(LAUNCH_EXT), not launch_hits,
      ("%d 处：" % len(launch_hits)) + ", ".join(launch_hits[:6]))
if doc_hits or comment_hits:
    print("  --  提示：docstring/注释里仍有 %d 处旧根（历史叙述，不判红）" % (len(doc_hits) + comment_hits))

print("-- D 关键解析点落在本仓 --")
r = subprocess.run([PY, "-B", "-X", "utf8", "-c",
                    "import sys;sys.path.insert(0,r'%s');import importlib.util as u;"
                    "s=u.spec_from_file_location('_c',r'%s');m=u.module_from_spec(s);s.loader.exec_module(m);"
                    "print(m.DSHQ);print(m.QD)" % (BASE, BASE / "data" / "migration" / "_common.py")],
                   cwd=str(BASE), capture_output=True, timeout=180)
out = (r.stdout or b"").decode("utf-8", "replace").strip().splitlines()
check("D1 _common.DSHQ = 仓根", bool(out) and Path(out[0]) == BASE, out[0] if out else r.stderr[-200:])
check("D2 _common.QD 目录名 = quant_data", len(out) > 1 and Path(out[1]).name == "quant_data",
      out[1] if len(out) > 1 else "")

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)
