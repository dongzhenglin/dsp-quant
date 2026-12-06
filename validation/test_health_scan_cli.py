# -*- coding: utf-8 -*-
r"""validation/test_health_scan_cli.py — ★R669：`data/health_scan.py` 的 **CLI 契约**（`--quiet` 必须真的安静且不崩）

为什么有这一组（R669 实测，2026-11-27 00:0x）
--------------------------------------------
`dev_auto` 每 4 小时调一次 `python data/health_scan.py --quiet`（8.59 步），日志里长期写
**`健康扫描: 无输出`** —— 看起来像"这次没什么可报"，实际是**崩了**：

```
UnboundLocalError: cannot access local variable '_fz_txt' where it is not associated with a value
  at data/health_scan.py:526  →  _fz_txt += "（%d 条页内时点新于登记值）" % _mis_n
```

根因：`_fz_txt` 只在 `if not args.quiet:` 分支里赋值，却在分支外无条件 `+=`。
★同一段还有第二个 bug：**整个摘要 `print` 块被缩进在 `if _mis_n:` 里面** ⇒
当「页内时点 ≠ 登记值」为 0 时**一行都不打**（静默成功），>0 时才打 ⇒ 输出取决于数据状态。
两处都已修（见 `docs/改造完成记录_20261127.md` R669）。

判据（★不依赖"今天系统是绿是红"）：
  A1 反证：`looks_crashed()` 对含 Traceback 的 stderr 必须判真、对空 stderr 判假
  B1 `--quiet` 的 stderr **不得**含 `Traceback`（崩没崩）
  B2 `--quiet` 的 stdout **必须为空**（"安静"的语义：调用方只读退出码）
  B3 `--quiet` 的退出码只能是 **0/1**（0=全绿 / 1=有失败；其它值 = 崩了）
  B4 ★AST 静态：`if _mis_n:` 的**函数体里不得有 `print(`** —— 否则摘要会在"无时点不一致"时静默消失

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_health_scan_cli.py
（本组会真跑一次 `--quiet`，约 20~25 秒）
"""
import ast
import subprocess
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
SCAN = BASE / "data" / "health_scan.py"
PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def looks_crashed(stderr: str) -> bool:
    """纯函数：stderr 里出现 Python 异常回溯即判"崩了"。"""
    s = stderr or ""
    return ("Traceback (most recent call last)" in s) or ("UnboundLocalError" in s)


def mis_n_branch_prints(src: str) -> list:
    """纯函数：`if _mis_n:` 分支里出现的 `print(...)` 调用（行号列表）。"""
    out = []
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return out
    for node in ast.walk(tree):
        if not isinstance(node, ast.If):
            continue
        names = {n.id for n in ast.walk(node.test) if isinstance(n, ast.Name)}
        if "_mis_n" not in names:
            continue
        for stmt in node.body:
            for sub in ast.walk(stmt):
                if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name) and sub.func.id == "print":
                    out.append(getattr(sub, "lineno", -1))
    return out


print("== R669 组：health_scan CLI 契约 ==")
print("-- A 反证 --")
check("A1 ★反证：含 Traceback 判崩、空 stderr 判未崩",
      looks_crashed("Traceback (most recent call last):\n  ...") is True
      and looks_crashed("") is False)
check("A2 ★反证：`if _mis_n:` 里放 print 必须被 AST 抓出来",
      mis_n_branch_prints("if _mis_n:\n    print('x')\n") == [2]
      and mis_n_branch_prints("if _mis_n:\n    y = 1\nprint('x')\n") == [])

print("-- B 实测 --")
_r = subprocess.run([sys.executable, "-B", "-X", "utf8", str(SCAN), "--quiet"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                    timeout=300, cwd=str(BASE))
_err = _r.stderr or ""
_out = _r.stdout or ""
check("B1 --quiet 不得抛异常（stderr 无 Traceback）", not looks_crashed(_err),
      (("stderr 尾部: " + _err.strip().splitlines()[-1][:90]) if _err.strip() else "stderr 空"))
check("B2 --quiet 的 stdout 必须为空（安静语义）", _out.strip() == "",
      "stdout %d 字符" % len(_out.strip()))
check("B3 --quiet 退出码只能是 0/1", _r.returncode in (0, 1), "rc=%s" % _r.returncode)
_src = SCAN.read_text(encoding="utf-8", errors="ignore")
_bad = mis_n_branch_prints(_src)
check("B4 ★AST：`if _mis_n:` 分支内不得 print（否则摘要会静默消失）", not _bad,
      "命中行号 %s" % (_bad if _bad else "无"))
# ★R669（第二个写点）：`--quiet` **按语义就不打 stdout** ⇒ dev_auto 若还按 stdout 判"有无输出"，
#   会永远写「健康扫描: 无输出」（连崩溃都被这句吞掉）。它必须按 **rc + 报告文件** 说话。
_dev_src = ""
try:
    _dev_src = (BASE / "dev_auto.py").read_text(encoding="utf-8", errors="ignore")
except Exception:                                                   # noqa: BLE001
    pass
check("B5 dev_auto 的健康扫描步必须按 rc/报告说话（不得再写「健康扫描: 无输出」）",
      ("健康扫描: %s" in _dev_src) and ("✅ 全绿" in _dev_src) and ("健康扫描: 无输出" not in _dev_src),
      "rc 格式=%s ｜ 有 ✅ 全绿=%s ｜ 仍有「无输出」=%s"
      % ("健康扫描: %s" in _dev_src, "✅ 全绿" in _dev_src, "健康扫描: 无输出" in _dev_src))

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
for f in FAILS:
    print("   XX " + f)
sys.exit(1 if FAILS else 0)
