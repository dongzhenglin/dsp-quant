# -*- coding: utf-8 -*-
r"""validation/test_alias_binding.py — ★R139：别名导入的「绑定一致性」守卫（R138 那类 NameError）"""
import io
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
PASSES, FAILS = [], []
EXC = {           # 自缩：{路径:别名: 理由}
    # ★R283：以下三处命中均为**字符串/正则字面量内的文本**，不是真实调用（★已逐行核对）
    "validation/test_conn_mode_inventory.py:_ro_modes46":
        "★中文说明字符串内（R46 接线说明），非调用",
    "validation/test_page_route_inventory.py:_canonical":
        "★子串判断的字符串（_canonical 加括号写法），非调用",
    "validation/test_page_route_inventory.py:_connect_ro":
        "★正则搜索的示例文本（con = _connect_ro(BARS_DB），非调用",
    "validation/test_db_framework_fixes.py:_connect_ro":
        "★跨模块属性调用 bp._connect_ro（别名在 strategy/base_pool 内绑定），非本文件别名",
    "validation/test_immutable_guard_a.py:_connect_ro":
        "★跨模块属性调用 bp._connect_ro（同上）",
}


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def alias_map(files):
    """全仓收集 `from M import A as B` 的别名 B"""
    out = set()
    for p in files:
        try:
            s = io.open(p, encoding="utf-8", errors="ignore").read()
        except Exception:
            continue
        for m in re.finditer(r"^\s*from\s+\S+\s+import\s+([A-Za-z_][\w]*)\s+as\s+([A-Za-z_][\w]*)", s, re.M):
            a = m.group(2)
            # ★R139c：**收窄范围** —— 只查「私有别名」（_ 开头且长度≥6），如 `_connect_ro`；
            #   短/公共别名（B、C、AS）在当前启发式下会假阳性（绑定形态太多）⇒ **明确不查**
            if a.startswith(chr(95)) and len(a) >= 6:
                out.add(a)
    return out


def unbound(src, alias):
    """src 里是否**调用了** alias 却没在**本文件绑定**它"""
    if not re.search(r"(?<![\w.])" + re.escape(alias) + r"\s*\(", src):
        return False
    bound = (re.search(r"\bimport\s+" + re.escape(alias) + r"\b", src)
             or re.search(r"\bas\s+" + re.escape(alias) + r"\b", src)
             or re.search(r"\bdef\s+" + re.escape(alias) + r"\b", src)
             or re.search(r"^\s*" + re.escape(alias) + r"\s*=", src, re.M))
    # ★R139b：补齐更多绑定形态（元组赋值 / for / with as / except as / 形参 / 局部 import 已在 as 判据里）
    more = (re.search(r"^\s*[\w\s,]*\b" + re.escape(alias) + r"\b[\w\s,]*=", src, re.M)
            or re.search(r"\bfor\s+" + re.escape(alias) + r"\b", src)
            or re.search(r"\bwith\b[^:]\bas\s+" + re.escape(alias) + r"\b", src)
            or re.search(r"\bexcept\b[^:]\bas\s+" + re.escape(alias) + r"\b", src)
            or re.search(r"\(\s*" + re.escape(alias) + r"\s*[,)]", src)
            or re.search(r"\bdel\s+" + re.escape(alias) + r"\b", src))
    return not (bound or more)


print("== R139 组：别名绑定一致性（R138 那类 NameError）==")
A = "_connect_ro"
print("-- A 反证 --")
check("A1 ★反证：调用别名但未绑定 ⇒ 必须被检出", unbound("def f():\n    c = _connect_ro(x)\n", A) is True)
check("A2 ★反证：`import connect_ro as _connect_ro` ⇒ 不算未绑定", unbound("from data.ro_connect import connect_ro as _connect_ro\nc = _connect_ro(x)\n", A) is False)
check("A3 ★反证：本文件 `def _connect_ro(...)` ⇒ 不算未绑定", unbound("def _connect_ro(d):\n    return d\nc = _connect_ro(x)\n", A) is False)
check("A4 ★反证：完全不调用 ⇒ 不报", unbound("x = 1\n", A) is False)
print("-- B 全仓实测 --")
files = [p for p in BASE.rglob("*.py") if "_tmp" not in p.parts and (not any(x.startswith(".venv") for x in p.parts)) and "node_modules" not in p.parts and p.name != Path(__file__).name]
aliases = alias_map(files)
hits = []
for p in files:
    try:
        s = io.open(p, encoding="utf-8", errors="ignore").read()
    except Exception:
        continue
    for a in aliases:
        if unbound(s, a):
            hits.append("%s:%s" % (p.relative_to(BASE).as_posix(), a))
bad = [h for h in hits if h not in EXC]
check("B1 全仓：别名调用未绑定 ⇒ 必须 ∈ 例外表（别名 %d 个 / 命中 %d 处 / 例外 %d）" % (len(aliases), len(hits), len(EXC)),
      not bad, ("命中 " + str(hits[:5])) if hits else "无命中" + (("｜★不符 " + str(bad)) if bad else ""))
print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)