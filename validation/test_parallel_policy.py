# -*- coding: utf-8 -*-
r"""validation/test_parallel_policy.py — ★R370 组：定时任务的 CPU/内存并行策略

业主（2026-11-18）：「所有定时任务，充分利用本机 Intel Core Ultra 5（12C/14T）+ 32G DDR5
性能优势，可以进行多任务、多线程并行，提高任务执行效率。」

本组钉住三件事（不做"假装并行"）：
  A1 `data/resource_policy.py` 能按 14 线程/31.5G 算出预算（cpu≤12、io≥4、proc≤8）
  A2 所有计划任务子进程经 `task_run.child_env()` 自动继承 DSQ_*_WORKERS / OMP_NUM_THREADS；
     窗口/日志有「并行策略」一行
  A3 AstockSync 的 moneyflow/holders/survey 独立库并行：`--parallel-io` 真的起两个子进程并合并报告
  B1 配置已接线：AstockSync args 带 `--parallel-io`；MinuteBackfill `--workers 14`
  C1 本组登记进 validation/README.md

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_parallel_policy.py
"""
import io
import json
import subprocess
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== R370 组：并行策略 ==")
from data import resource_policy as rp                           # noqa: E402

p = rp.detect()
check("A1 硬件感知：cpu_workers 2..12、io_workers ≥4、proc_workers ≤8、RAM>0",
      2 <= p["cpu_workers"] <= 12 and p["io_workers"] >= 4 and 2 <= p["proc_workers"] <= 8
      and p["ram_gb"] > 0 and p["logical"] >= 1,
      rp.describe())

_e = {"DSQ_CPU_WORKERS": "3"}
p2 = rp.apply_env(_e)
check("A2 apply_env 不覆盖显式值，且补齐 IO/PROC/OMP；task_run 子进程继承并打印「并行策略」",
      _e["DSQ_CPU_WORKERS"] == "3" and _e.get("DSQ_IO_WORKERS") == str(p2["io_workers"])
      and _e.get("OMP_NUM_THREADS") == "3"
      and "并行策略" in io.open(BASE / "data" / "task_run.py", encoding="utf-8").read()
      and "resource_policy" in io.open(BASE / "data" / "task_run.py", encoding="utf-8").read(),
      "cpu=%s io=%s omp=%s" % (_e.get("DSQ_CPU_WORKERS"), _e.get("DSQ_IO_WORKERS"),
                               _e.get("OMP_NUM_THREADS")))

_sync_src = io.open(BASE / "data" / "sync_astock_data.py", encoding="utf-8").read()
check("A3 AstockSync `--parallel-io`：子进程 + 独立 report-tag + 合并报告（源码指纹）",
      "--parallel-io" in _sync_src and "DSQ_ASTOCK_CHILD" in _sync_src
      and "report-tag" in _sync_src and "parallel_io" in _sync_src)

print("-- B 配置接线 --")
import yaml                                                       # noqa: E402
_t = yaml.safe_load(io.open(BASE / "config" / "tasks.yaml", encoding="utf-8-sig"))
_by = {x["name"]: x for x in _t["tasks"]}
_ast = _by.get("LWQuant-AstockSync", {})
_min = _by.get("LWQuant-MinuteBackfill", {})
check("B1 AstockSync args 带 `--parallel-io`；MinuteBackfill `--workers 14`",
      "--parallel-io" in (_ast.get("args") or [])
      and "14" in (_min.get("args") or []),
      "astock=%s min=%s" % (_ast.get("args"), _min.get("args")))

print("-- C 活体（小样本，允许上游 0 行；只验并行骨架） --")
_r = subprocess.run([sys.executable, "-u", "-B", "-X", "utf8",
                     str(BASE / "data" / "sync_astock_data.py"),
                     "--limit", "1", "--steps", "moneyflow,holders",
                     "--mf-source", "sina", "--parallel-io"],
                    cwd=str(BASE), capture_output=True, text=True, encoding="utf-8",
                    errors="replace", timeout=120)
_rep = None
try:
    _rep = json.loads((BASE / "logs" / "astock_sync_latest.json").read_text(encoding="utf-8"))
except Exception:
    pass
check("C1 活体 `--parallel-io` rc=0，报告含 parallel_io=[moneyflow,holders] 且 steps 合并",
      _r.returncode == 0 and _rep is not None and _rep.get("parallel_io") == ["moneyflow", "holders"]
      and "moneyflow" in (_rep.get("steps") or {}) and "holders" in (_rep.get("steps") or {}),
      "rc=%s parallel=%s steps=%s" % (_r.returncode, (_rep or {}).get("parallel_io"),
                                       (_rep or {}).get("steps")))

print("-- D 登记 --")
check("D1 本组已登记进 validation/README.md",
      "test_parallel_policy.py" in io.open(BASE / "validation" / "README.md",
                                           encoding="utf-8").read())

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)
