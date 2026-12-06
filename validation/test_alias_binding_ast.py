# -*- coding: utf-8 -*-
r"""validation/test_alias_binding_ast.py — ★R140：别名绑定一致性（**AST 版**，替掉 R139 的正则版）"""
import ast
import io
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
PASSES, FAILS = [], []
EXC = {}          # 自缩：{"相对路径:别名": "理由"}


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def aliases_of(tree):
    """本文件 `from M import A as B` 的 B（含 import X as B）"""
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom):
            for a in n.names:
                if a.asname:
                    out.add(a.asname)
        elif isinstance(n, ast.Import):
            for a in n.names:
                if a.asname:
                    out.add(a.asname)
    return out


def bound_names(tree):
    """文件内**所有**绑定形态（保守：宁可多算「已绑定」）"""
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            for a in n.names:
                out.add(a.asname or a.name.split(".")[0])
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.add(n.name)
            args = getattr(n, "args", None)
            if args:
                for a in list(args.args) + list(getattr(args, "posonlyargs", [])) + list(args.kwonlyargs):
                    out.add(a.arg)
                for a in (args.vararg, args.kwarg):
                    if a:
                        out.add(a.arg)
        elif isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
            out.add(n.id)
        elif isinstance(n, ast.ExceptHandler) and n.name:
            out.add(n.name)
        elif isinstance(n, ast.Global) or isinstance(n, ast.Nonlocal):
            out.update(n.names)
    return out


def unbound_calls(src, alias_pool=None):
    """返回被调用但**本文件未绑定**的别名（AST 判定；字符串里的文本**不算**）"""
    tree = ast.parse(src)
    aliases = aliases_of(tree)
    # ★R140b：给了全仓 alias_pool ⇒ **以 pool 为准**（本文件没导入正是要抓的情形）；
    #   不给 pool ⇒ 退回本文件别名（用于纯函数单测）
    aliases = set(alias_pool) if alias_pool else aliases
    bound = bound_names(tree)
    called = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name):
            called.add(n.func.id)
    return sorted(c for c in called if c in aliases and c not in bound)


print("== R140 组：别名绑定一致性（AST 版）==")
A = "_connect_ro"
print("-- A 反证 --")
check("A1 ★反证：调用未绑定别名 ⇒ 检出", unbound_calls("def f():\n    return _connect_ro(x)\n", {A}) == [A])
check("A2 ★反证：`import … as _connect_ro` ⇒ 不报", unbound_calls("from data.ro_connect import connect_ro as _connect_ro\nc = _connect_ro(x)\n", {A}) == [])
check("A3 ★反证：本文件 `def _connect_ro` ⇒ 不报", unbound_calls("def _connect_ro(d):\n    return d\nc = _connect_ro(x)\n", {A}) == [])
check("A4 ★★反证：**字符串里**出现 `_connect_ro(...)` 文本 ⇒ 不报（R139 的致命假阳性）",
      unbound_calls("s = \"conn = _connect_ro(db)\"\n", {A}) == [])
print("-- B 全仓实测（AST）--")
files = [p for p in BASE.rglob("*.py") if "_tmp" not in p.parts and (not any(x.startswith(".venv") for x in p.parts)) and "node_modules" not in p.parts and p.name != Path(__file__).name]
pool, hits, parsed, failed = set(), [], 0, 0
for p in files:
    try:
        s = io.open(p, encoding="utf-8-sig", errors="ignore").read()
        t = ast.parse(s)
        parsed += 1
    except Exception:
        failed += 1
        continue
    for a in aliases_of(t):
        if a.startswith("_") and len(a) >= 6:
            pool.add(a)
for p in files:
    try:
        s = io.open(p, encoding="utf-8-sig", errors="ignore").read()
        for name in unbound_calls(s, pool):
            hits.append("%s:%s" % (p.relative_to(BASE).as_posix(), name))
    except Exception:
        continue
bad = [h for h in hits if h not in EXC]
check("B1 全仓（AST）：私有别名调用未绑定 ⇒ ∈ 例外表（别名 %d ｜ 解析 %d ｜ 失败 %d ｜ 命中 %d ｜ 例外 %d）"
      % (len(pool), parsed, failed, len(hits), len(EXC)), not bad,
      ("命中 " + str(hits[:5])) if hits else "无命中" + (("｜★不符 " + str(bad)) if bad else ""))
print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)