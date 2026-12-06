# -*- coding: utf-8 -*-
r"""scripts/periodic_checks.py — ★R105：定期动作的**可执行入口**（把「靠人记」变成「有地方跑」）

用法：
    .venv\Scripts\python.exe -B -X utf8 scripts\periodic_checks.py            # 按到期规则跑
    .venv\Scripts\python.exe -B -X utf8 scripts\periodic_checks.py --all      # 忽略到期规则，全跑
    .venv\Scripts\python.exe -B -X utf8 scripts\periodic_checks.py --status   # 只看上次跑没跑

到期规则（记录在 logs/periodic_checks.json）：
    test_stress_suites.py        每次（收工）
    ledger_range_audit.py        每 7 天
    test_ledger_counts.py --slow 每 30 天（分钟级）
    schema_registry.py --validate 每 30 天（约 143 秒）
"""
import json
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
PY = str(BASE / ".venv" / "Scripts" / "python.exe")
LEDGER = BASE / "logs" / "periodic_checks.json"
DAY = 86400
JOBS = [
    ("suites", 0, ["validation\\test_stress_suites.py"]),
    ("closeout", 0, ["scripts\\round_closeout_check.py", "--latest"]),   # R122：轮次收尾自检（四件套+记录+回退手册+AGENTS.md）
    ("ledger_range", 7, ["validation\\ledger_range_audit.py"]),
    ("ledger_slow", 30, ["validation\\test_ledger_counts.py", "--slow"]),
    ("ledger_big", 30, ["validation\\ledger_range_audit.py", "--big"]),   # R109：大表真核（COUNT(*)，分钟级）
    ("schema_full", 30, ["data\\schema_registry.py", "--validate"]),
]


def load():
    try:
        return json.loads(LEDGER.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save(d):
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    LEDGER.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")


def main():
    args = sys.argv[1:]
    book = load()
    now = time.time()
    if "--status" in args:
        for name, days, _ in JOBS:
            last = book.get(name, 0)
            age = (now - last) / DAY if last else None
            print("  %-14s 上次 %s（%s）" % (name, time.strftime("%Y-%m-%d %H:%M", time.localtime(last)) if last else "从未", ("%.1f 天前" % age) if age is not None else "——"))
        return 0
    force = "--all" in args
    rc_all = 0
    for name, days, cmd in JOBS:
        last = book.get(name, 0)
        due = force or (now - last) >= days * DAY
        if not due:
            print("  -- %-14s 未到期（%d 天周期）" % (name, days))
            continue
        print("  >> %-14s 运行 %s" % (name, " ".join(cmd)))
        r = subprocess.run([PY, "-B", "-X", "utf8"] + [str(BASE / cmd[0])] + list(cmd[1:]),
                           capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(BASE))
        tail = [l for l in ((r.stdout or "") + (r.stderr or "")).splitlines() if l.strip()][-2:]
        print("     rc=%s ｜ %s" % (r.returncode, " ｜ ".join(tail)))
        book[name] = now
        save(book)
        if r.returncode != 0:
            rc_all = 1
    print("periodic_checks rc=%d" % rc_all)
    return rc_all


if __name__ == "__main__":
    sys.exit(main())
