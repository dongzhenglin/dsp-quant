# -*- coding: utf-8 -*-
r"""validation/test_assertion_strength.py — ★R49 组：**断言强度**台账（防「弱断言」掩盖真缺陷）

为什么有这一组
--------------
R48 的教训：test_page_route_inventory.py 的 Y8 是**关键字断言**（源码里出现 _ensure_etf_map_fallback
即通过）—— 它让「DeckGuard 的 ETF 兜底层**从未生效**」整整躲过了三轮检查（R43 起就在册）。
R49 把这类断言**普查**了一遍，并升级了能升级的那些。

本组识别的两类**弱断言**：
  ① **子串型**：check(名, 某串 in 文件.read_text(), …) —— 只看源码里有没有这个串
     （注释里写同样一行也能变绿；也不保证那段代码**会被执行**）。
  ② **恒真型**：check(名, True, …) —— 无论事实如何都通过。

★判据不是一律判红（有些确实只是**文档性结论**），而是：
**每一条留下的弱断言都必须在白名单里逐条写明理由**，且**能升级的必须升级**。
★反证项（R42 纪律）：合成「子串型」「恒真型」「行为型」三种样本，检测器必须分别判 抓/抓/不抓。

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_assertion_strength.py
"""
import ast
import io
import os
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
PASSES, FAILS = [], []

#: 子串型弱断言白名单：(文件, 断言名里的关键片段) -> 理由。★必须写清「行为断言在哪」
_KNOWN_WEAK = {
    ("validation/test_payload_budget.py", "C2 "):
        "源码证据（路由条件）；**行为断言 C2b 已追加**（非 opp 路由带 ?lite=1 与不带逐字节一致）",
    ("validation/test_db_framework_fixes.py", "D2-c cleanup_wprobe_tables 源码中不含无条件 DROP"):
        "源码证据；**行为断言 D2-a/D2-b 已覆盖**（_row_count==0 才允许删、白名单外不列出）",
}
#: 恒真型白名单：(文件, 断言名里的关键片段) -> 理由
_KNOWN_TRUE = {
    ("validation/arch_check.py", ""):
        "已退休守卫（RETIRED）的三段打印，不是断言",
    ("validation/test_breadth_sentiment_meter.py", "T5a"):
        "前面有 got is None ⇒ check(False) + return ⇒ **到达此处即证明无异常**",
    ("validation/test_breadth_sentiment_meter.py", "T6a"):
        "同上（got is None 分支已判失败并 return）",
    ("validation/test_crowding_meter.py", "T4a"):
        "同上（got is None 分支已判失败并 return）",
    ("validation/test_db_framework_fixes.py", "D5-a 未知口径"):
        "except ValueError 已钉住异常类型 —— 换别的异常会**抛穿**，不会假绿",
    ("validation/test_db_framework_fixes.py", "D5-a 未登记列"):
        "except KeyError 已钉住异常类型",
    ("validation/test_db_framework_fixes.py", "D6-a 未知 adjust"):
        "except ValueError 已钉住异常类型",
    ("validation/test_db_framework_fixes.py", "D3-a 作用域结束后连接已关闭"):
        "except sqlite3.ProgrammingError 已钉住异常类型 —— 换别的异常会抛穿，不会假绿",
    ("validation/factor_chain/verify_promote.py", "铁律：promote 未新增 active"):
        "仅在**无 apply 基线**分支（else）里恒真；有基线时走上面的真比较断言",
    ("validation/factor_chain/verify_promote.py", "人工锁定行未被脚本改写"):
        "脚本只对 T1 调 set_status、locked 行不在其作用域（结构性）；本行只记录实测行数供复核",
}
SELF = "validation/test_assertion_strength.py"


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def classify_check(cond, txt):
    """→ weak（子串型）/ vacuous（恒真型）/ behavior"""
    if isinstance(cond, ast.Constant) and cond.value is True:
        return "vacuous"
    if isinstance(cond, ast.Compare) and any(isinstance(o, ast.In) for o in cond.ops) \
       and ("read_text" in txt or ".exists()" in txt):
        return "weak"
    return "behavior"


def scan(src, rel):
    out = []
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return out
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call) or len(n.args) < 2:
            continue
        f = n.func
        nm = f.id if isinstance(f, ast.Name) else (f.attr if isinstance(f, ast.Attribute) else "")
        if nm not in ("check", "chk"):
            continue
        msg = n.args[0].value if isinstance(n.args[0], ast.Constant) else ""
        kind = classify_check(n.args[1], ast.get_source_segment(src, n.args[1]) or "")
        if kind != "behavior":
            out.append((rel, n.lineno, str(msg), kind))
    return out


print("== R49 组：断言强度台账 ==")
print("-- A 检测器判别力（反证）--")
check("A1 子串型样本必须被判 weak",
      classify_check(ast.parse("check('x', 'FOO' in (BASE / 'a.py').read_text(encoding='utf-8'))\n")
                     .body[0].value.args[1], "'FOO' in (BASE / 'a.py').read_text(encoding='utf-8')") == "weak")
check("A2 ★反证：恒真样本必须被判 vacuous",
      classify_check(ast.parse("check('y', True, 'z')\n").body[0].value.args[1], "True") == "vacuous")
check("A3 ★反证：行为型样本**不得**被判弱",
      classify_check(ast.parse("check('z', f() == 1, 'd')\n").body[0].value.args[1], "f() == 1") == "behavior")

print("-- B 普查（validation/ 全树，含 factor_chain；BOM 安全）--")
found = []
for dp, dn, fns in os.walk(BASE / "validation"):
    dn[:] = [d for d in dn if not d.startswith("_") and d != "__pycache__"]
    for fn in sorted(fns):
        if not fn.endswith(".py"):
            continue
        p = Path(dp) / fn
        rel = str(p.relative_to(BASE)).replace("\\", "/")
        if rel == SELF:
            continue
        try:
            found += scan(io.open(p, encoding="utf-8-sig", errors="ignore").read(), rel)
        except Exception as e:
            print("  --  跳过 %s: %s" % (rel, str(e)[:50]))
n_weak = sum(1 for f in found if f[3] == "weak")
n_vac = sum(1 for f in found if f[3] == "vacuous")
print("     弱断言（子串型）%d 条 ｜ 恒真型 %d 条" % (n_weak, n_vac))
check("B1 普查非空（确实扫到了待判定的断言）", len(found) > 5, "共 %d 条" % len(found))

unlisted = []
for rel, ln, msg, kind in found:
    table = _KNOWN_WEAK if kind == "weak" else _KNOWN_TRUE
    if not any(rel == k[0] and k[1] in msg for k in table):
        unlisted.append("%s:%d[%s] %s" % (rel, ln, kind, msg[:50]))
check("C1 未登记理由的弱断言 0 处（能升级的必须升级，剩下的逐条写明理由）", not unlisted,
      "  ".join(unlisted[:6]))

stale = []
for (rel, frag), why in list(_KNOWN_WEAK.items()) + list(_KNOWN_TRUE.items()):
    if not any(f[0] == rel and frag in f[2] for f in found):
        stale.append("%s :: %s" % (rel, frag or "(整文件)"))
check("C2 ★反证：白名单里没有「已经不需要」的条目（防白名单越用越宽）", not stale, "  ".join(stale[:6]))

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)
