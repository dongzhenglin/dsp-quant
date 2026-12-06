# -*- coding: utf-8 -*-
r"""validation/test_immutable_guard_c.py — ★R46 组：immutable 判据的**唯一来源**（防「自建回退链」复活）

为什么有这一组（R46 实测缺陷）
------------------------------
本仓 D1【BLOCKER】已定性：'?mode=ro&immutable=1' 在**有未 checkpoint 的 -wal** 时会**静默少读已提交行**
（不报错）。修法是把它收敛到 data/ro_connect.py（唯一判据来源 immutable_allowed()）。

★但 R46 扫描发现：data/ 下仍有 **6 处各自手写**的「?mode=ro → ?mode=ro&immutable=1 → 裸连接」
三级回退，**绕过守卫**；另有 2 处**直接硬写 immutable** 读 bars.db（WAL 库）。
其中两处尤其刺眼：
  · data/backfill_none_bars.py —— :54 已 import connect_ro，但 :74 的 _ro() 仍自建回退，
    且 :149/:407 **专门对 bars.db 走 _ro**（恰好是最危险的那个库）；
  · data/build_minute_factors.py —— :73 已 import connect_ro 并在 4 处使用，**唯独 :274 硬写 immutable**。
这正是本链追过 8 次的「**同一判据存在多份实现**」。

断言（含反证，见 R42 纪律）
  A 静态：活跃代码里不得再有 mode=ro&immutable=1 字面量（唯一来源与负面对照测试除外）
  B 语义：守卫对 WAL 库必须**拒绝** immutable，且 ro_suffixes() **不得**再给出 immutable 候选
  C 接线：曾经自建回退链的 6 个文件必须 import 唯一来源；2 个硬写文件必须走 connect_ro

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_immutable_guard_c.py
"""
import ast
import io
import os
import re
import sqlite3
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
PY = sys.executable
PASSES, FAILS = [], []
IMM_RE = re.compile(r"mode=ro&immutable=1")
SELF = "validation/test_immutable_guard_c.py"
ALLOW = {SELF, "data/ro_connect.py", "validation/test_immutable_guard_a.py",
         "validation/test_immutable_guard_b.py", "validation/test_db_framework_fixes.py"}
ACTIVE_DIRS = ["data", "deck", "strategy", "factors", "risk", "etf", "execution", "monitor",
               "report", "backtest", "scripts", "validation", "pattern", "assets/skills",
               "harness/home/skills"]
SKIP_PARTS = ("data/migration/evidence", "harness/.staging", "__pycache__", "_tmp")
WIRED = ["data/backfill_none_bars.py", "data/build_avg_price.py", "data/build_moneyflow.py",
         "data/ingest_ths_avg_price.py", "data/match_avg_price_rule.py", "data/verify_ths_avg_price.py"]
HARD_WIRED = ["data/build_minute_factors.py", "data/schema_registry.py"]


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def docstring_lines(tree):
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if n.body and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant) \
               and isinstance(n.body[0].value.value, str):
                e = n.body[0].value
                out.update(range(e.lineno, (e.end_lineno or e.lineno) + 1))
    return out


sys.path.insert(0, str(BASE))
from data.ro_connect import immutable_allowed, ro_suffixes       # noqa: E402

print("== R46 组：immutable 判据唯一来源 ==")
print("-- A 静态：活跃代码里不得再有旧写法 --")
hits = []
for d in ACTIVE_DIRS:
    root = BASE / d
    if not root.exists():
        continue
    for dp, dn, fns in os.walk(root):
        dn[:] = [x for x in dn if x != "__pycache__" and not x.startswith("_")]
        for fn in fns:
            if not fn.endswith(".py"):
                continue
            p = Path(dp) / fn
            rel = str(p.relative_to(BASE)).replace("\\", "/")
            if rel in ALLOW or any(s in rel for s in SKIP_PARTS):
                continue
            try:
                # ★R47：utf-8-sig（带 BOM 的 .py 用 utf-8 读会解析失败 ⇒ 曾被静默跳过）
                src = io.open(p, encoding="utf-8-sig", errors="ignore").read()
                tree = ast.parse(src)
            except Exception:
                continue
            # ★判据是「有没有走唯一来源」，不是「有没有出现这个串」：
            #   文件里出现 immutable_allowed / ro_modes / ro_suffixes ⇒ 已接线（如 data/cache.py）。
            if ("immutable_allowed" in src) or ("ro_modes" in src) or ("ro_suffixes" in src):
                continue
            ds = docstring_lines(tree)
            for n in ast.walk(tree):
                if isinstance(n, ast.Constant) and isinstance(n.value, str) and IMM_RE.search(n.value) \
                   and n.lineno not in ds:
                    hits.append("%s:%d" % (rel, n.lineno))
check("A1 活跃代码代码级 mode=ro&immutable=1 字面量 0 处", not hits,
      ("%d 处：" % len(hits)) + ", ".join(hits[:6]))
check("A2 ★反证：判据对已知串确实报真（有判别力）", bool(IMM_RE.search("file:x?mode=ro&immutable=1")),
      IMM_RE.pattern)

print("-- B 语义：守卫必须拒绝 WAL 库，且候选里不得再出现 immutable --")
bars = BASE / "data" / "cache" / "bars.db"
if not bars.exists():
    print("  --  跳过：bars.db 不在")
else:
    ok_b, why_b = immutable_allowed(bars)
    check("B1 bars.db（WAL 库）守卫判 False", ok_b is False, why_b[:80])
    suf, why = ro_suffixes(bars)
    check("B2 ro_suffixes(bars.db) 不含 immutable 候选", not any("immutable" in s for s in suf), suf)

with tempfile.TemporaryDirectory() as td:
    plain = Path(td) / "plain.db"
    c = sqlite3.connect(str(plain))
    c.execute("CREATE TABLE t(a)")
    c.execute("INSERT INTO t VALUES (1)")
    c.commit()
    c.close()
    ok_p, why_p = immutable_allowed(plain)
    suf_p, _ = ro_suffixes(plain)
    check("B3 ★反证：非 WAL 且无 -wal 的库守卫**允许** immutable（否则 B2 是恒真断言）",
          ok_p is True and any("immutable" in s for s in suf_p), "%s / %s" % (why_p[:60], suf_p))

print("-- C 接线：曾经的 8 处必须接上唯一来源 --")
for rel in WIRED:
    p = BASE / rel
    txt = io.open(p, encoding="utf-8-sig", errors="ignore").read() if p.exists() else ""   # ★R47：BOM 安全
    check("C1 %s 走 ro_suffixes" % rel,
          ("ro_suffixes" in txt) and ('"?mode=ro&immutable=1"' not in txt), "")
for rel in HARD_WIRED:
    p = BASE / rel
    txt = io.open(p, encoding="utf-8-sig", errors="ignore").read() if p.exists() else ""   # ★R47：BOM 安全
    check("C2 %s 用 connect_ro 读 BARS_DB 且无硬写" % rel,
          ("connect_ro(BARS_DB" in txt) and (IMM_RE.search(txt) is None), "")

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)
