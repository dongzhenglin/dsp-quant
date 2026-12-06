# -*- coding: utf-8 -*-
r"""validation/test_task_launch_plans.py — ★R391：**全量任务启动计划预演**（35 个任务逐个可启动）

为什么需要（R391 动机）：
  `test_task_launch.py` 只用一个**合成任务**验启动器机制；`test_task_registry_parity.py` 只验
  "tasks.yaml ↔ Windows 任务"**条数与命名**一致。二者都不回答：
      ★**tasks.yaml 里那 35 个任务，每一个现在还能生成合法的启动计划吗？**
  一个任务的 `script` 路径写错/被删、`args` 拼错、或解释器解析失败，都要等到**当晚触发**才暴露 ——
  而那时往往已经错过交易时段（R390 的 10 张滞后表就是这么来的：5 个任务 rc=267011 从未跑）。

做法：
  ★对 `config/tasks.yaml` 的每个任务跑 `data/task_launch.py --task <名> --print-plan`（**只打印计划、不启动**），
  要求：rc=0、stdout 是合法 JSON、`cmd` 首项是本仓 python(w).exe、`cmd` 含 `task_run.py`、`visible` 是 bool。
  ★★**不产生副作用**：`--print-plan` 只是 `build_command()` 的纯输出。

★自缩：新增任务自动纳入（读 tasks.yaml），无需改判据。
"""
import json
import subprocess
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
PY = str(BASE / ".venv" / "Scripts" / "python.exe")
LAUNCH = BASE / "data" / "task_launch.py"
PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def plan_of(task: str):
    """跑 --print-plan ⇒ (rc, dict|None, 首行错误)。"""
    r = subprocess.run([PY, "-B", "-X", "utf8", str(LAUNCH), "--task", task, "--print-plan"],
                       cwd=str(BASE), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=120)
    out = (r.stdout or "").strip()
    try:
        d = json.loads(out)
    except Exception:
        d = None
    return r.returncode, d, (out.splitlines()[-1] if out else (r.stderr or "").strip()[:80])


def plan_ok(d: dict) -> tuple:
    """纯函数：计划是否像"真能启动"的样子 ⇒ (ok, 原因)。"""
    if not isinstance(d, dict):
        return False, "不是 dict"
    cmd = d.get("cmd") or []
    if not isinstance(cmd, list) or not cmd:
        return False, "cmd 为空"
    exe = str(cmd[0]).replace("/", "\\").lower()
    if not (exe.endswith("python.exe") or exe.endswith("pythonw.exe")):
        return False, "首项不是 python(w).exe：%s" % cmd[0]
    if ".venv" not in exe:
        return False, "未用仓内 .venv：%s" % cmd[0]
    if not any("task_run.py" in str(x) for x in cmd):
        return False, "cmd 不含 task_run.py"
    if not isinstance(d.get("visible"), bool):
        return False, "visible 不是 bool"
    return True, "ok"


print("== R391 组：全量任务启动计划预演 ==")
print("-- A 反证 --")
check("A1 ★反证：计划里 exe 不是 python(w).exe 必须判坏",
      plan_ok({"cmd": ["C:/Windows/system32/cmd.exe"], "visible": True})[0] is False)
check("A2 ★反证：cmd 不含 task_run.py 必须判坏",
      plan_ok({"cmd": ["D:/x/.venv/Scripts/pythonw.exe", "-u", "other.py"], "visible": False})[0] is False)
check("A3 ★反证：visible 非 bool 必须判坏",
      plan_ok({"cmd": ["D:/x/.venv/Scripts/pythonw.exe", "task_run.py"], "visible": "yes"})[0] is False)
check("A4 ★反证：合法计划必须判好（判据不过严）",
      plan_ok({"cmd": ["D:/x/.venv/Scripts/pythonw.exe", "-u", "D:/x/data/task_run.py",
                       "--task", "T"], "visible": False})[0] is True)

print("-- B 实测 --")
try:
    from data.sched_tasks import tasks as _tasks
    names = [str(t.get("name")) for t in (_tasks() or []) if t.get("name")]
except Exception as e:                                        # noqa: BLE001
    names = []
    print("  [SKIP] 读取 tasks.yaml 失败：%s" % str(e)[:80])

check("B0 tasks.yaml 至少 20 个任务（防止读到空表还判绿）", len(names) >= 20, "实测 %d 个" % len(names))

bad, ok_n = [], 0
for n in names:
    rc, d, err = plan_of(n)
    if rc != 0:
        bad.append("%s rc=%s %s" % (n, rc, err[:60]))
        continue
    good, why = plan_ok(d or {})
    if not good:
        bad.append("%s %s" % (n, why))
    else:
        ok_n += 1

check("B1 每个任务都能生成合法启动计划（rc=0 + 结构合规）", not bad,
      "预演 %d 个：可启动 %d｜★坏 %d %s" % (len(names), ok_n, len(bad), bad if bad else ""))

rc_bad, d_bad, _ = plan_of("LWQuant-NOT-A-REAL-TASK-391")
check("B2 ★反证：不存在的任务必须失败（否则 B1 无判别力）",
      rc_bad != 0 or not plan_ok(d_bad or {})[0], "rc=%s" % rc_bad)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)
