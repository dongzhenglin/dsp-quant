# -*- coding: utf-8 -*-
r"""validation/test_sandbox.py — ★2026-11-27 P0-1：不可信策略沙箱（Python 级）

为什么有这一组
--------------
HARNESS/AI 能生成策略代码，而 `data/task_run.py` 原先用当前用户权限直接跑 `--script`。
QuantDinger 的 `strategy_v2/sandbox.py` 给了范式：子进程 + JSON + 资源/时间上限 + 能力白名单。
本组守 `data/sandbox_run.py` 的 4 条反证（越权写 / 联网 / 死循环 / 契约不符）+ 正常路径。

断言
----
  A1 正常脚本：run(payload) 结果经 JSON 往返一致
  A2 越权写工作区外 ⇒ PermissionError（不得落盘）
  A3 联网（socket）⇒ PermissionError
  A4 死循环 ⇒ 父进程超时（timed_out=True，不留僵尸）
  A5 没有 run(payload) ⇒ 明确报契约错误
  B1 接线：-I 隔离、_sandbox_child、JSON 哨兵、env 剥离 token；task_run 有 --sandbox
  B2 本组已登记进 validation/README.md

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_sandbox.py
"""
import io
import sys
import tempfile
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== 2026-11-27 沙箱组 ==")
from data.sandbox_run import run as sb_run                    # noqa: E402

td = Path(tempfile.mkdtemp(prefix="sb_guard_"))
(td / "ok.py").write_text("def run(p):\n    return {'x': p['a'] + 1}\n", encoding="utf-8")
canary = BASE / "_tmp" / "sandbox_escape_canary.txt"
if canary.exists():
    canary.unlink()
(td / "write.py").write_text(
    "def run(p):\n"
    "    open(r'%s', 'w').write('x')\n"
    "    return {}\n" % canary, encoding="utf-8")
(td / "net.py").write_text(
    "def run(p):\n    import socket\n"
    "    socket.create_connection(('1.1.1.1', 80), timeout=2)\n    return {}\n", encoding="utf-8")
(td / "loop.py").write_text("def run(p):\n    while True:\n        pass\n", encoding="utf-8")
(td / "norun.py").write_text("x = 1\n", encoding="utf-8")

r1 = sb_run(str(td / "ok.py"), {"a": 41})
check("A1 正常脚本结果一致", r1.get("ok") is True and r1.get("result") == {"x": 42}, r1.get("error"))
r2 = sb_run(str(td / "write.py"), {})
check("A2 越权写工作区外 ⇒ PermissionError 且不落盘",
      r2.get("ok") is False and "PermissionError" in str(r2.get("error")) and not canary.exists(),
      str(r2.get("error"))[:90])
r3 = sb_run(str(td / "net.py"), {})
check("A3 联网 ⇒ PermissionError",
      r3.get("ok") is False and "PermissionError" in str(r3.get("error")),
      str(r3.get("error"))[:90])
t0 = time.time()
r4 = sb_run(str(td / "loop.py"), {}, timeout=2)
check("A4 死循环 ⇒ 超时（timed_out=True）",
      r4.get("timed_out") is True and time.time() - t0 < 15,
      {"timed_out": r4.get("timed_out"), "elapsed": r4.get("elapsed_s")})
r5 = sb_run(str(td / "norun.py"), {})
check("A5 无 run(payload) ⇒ 契约错误",
      r5.get("ok") is False and "run(payload)" in str(r5.get("error")),
      str(r5.get("error"))[:90])

src = io.open(BASE / "data" / "sandbox_run.py", encoding="utf-8").read()
child = io.open(BASE / "data" / "_sandbox_child.py", encoding="utf-8").read()
tr = io.open(BASE / "data" / "task_run.py", encoding="utf-8").read()
check("B1 接线：-I / 子进程 / 哨兵 / 剥离 token / task_run --sandbox",
      '"-I"' in src and "_sandbox_child.py" in src and "SANDBOX_JSON" in src
      and "SENSITIVE" in src and "addaudithook" in child and "--sandbox" in tr)

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("B2 本组已登记进 validation/README.md", "test_sandbox.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)
