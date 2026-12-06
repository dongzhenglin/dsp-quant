# -*- coding: utf-8 -*-
r"""data/autofill.py — 数据缺口巡检 + 自动补全 + 新数据自动挂定时任务（R786）

■ 三件事
  plan()      巡检：全市场/样本里有多少标的本地仓缺失或过期（不下载）
  run()       补全：调用 datastore.fill，限量执行，写日志
  gen_tasks() 自动把「还缺的数据下载」登记成定时任务（幂等，写 tasks_auto.yaml + 启动器）

■ 用法
  python -X utf8 -m data.autofill --json plan --limit 200
  python -X utf8 -m data.autofill --json run --limit 200
  python -X utf8 -m data.autofill --json gen-tasks
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

LOG = BASE / "logs" / "cache" / "autofill_log.jsonl"
SNAP_CACHE = BASE / "logs" / "cache" / "snapshot_rows.json"
TASKS_AUTO = BASE / "config" / "tasks_auto.yaml"
LAUNCH = BASE / "config" / "task_launchers"


def _codes_vipdoc() -> List[str]:
    """本机 vipdoc 里**已下载过**的 A 股代码（兜底候选池；目录不可读返回 []）。"""
    try:
        from data import sf_backtest as SF
        root = Path(SF.TDX) / "vipdoc"
    except Exception:
        return []
    out: List[str] = []
    lanes = (("sh", ("600", "601", "603", "605", "688", "689")),
             ("sz", ("000", "001", "002", "003", "300", "301")),
             ("bj", ("4", "8", "92")))
    for mkt, prefixes in lanes:
        try:
            files = list((root / mkt / "lday").iterdir())
        except OSError:
            continue
        for fp in files:
            n = fp.name
            if not n.endswith(".day") or not n.startswith(mkt):
                continue
            c = n[2:-4]
            if len(c) == 6 and c.isdigit() and c.startswith(prefixes):
                out.append(c)
    return sorted(set(out))


def _codes(limit: int = 0) -> List[str]:
    """候选池：全市场快照落盘缓存（~0.1s）→ vipdoc 清单 → 东财实时快照（最后兜底）。

    ★R797：旧实现每次都 `strategies.snapshot()`（东财 12 页 ≈15s；实测 `plan(800)` = **14.97s**），
      而缺口巡检只需要**代码清单**、不需要新鲜价格 ⇒ 先读落盘的全市场快照
      `logs/cache/snapshot_rows.json`（5,582 只，按市值降序，与旧口径一致）；
      缓存缺失再退 vipdoc 清单，最后才回落实时拉取。15:10 流水线因此省掉一次全市场重取。
    """
    codes: List[str] = []
    try:
        d = json.loads(SNAP_CACHE.read_text(encoding="utf-8"))
        codes = [str(r.get("code"))[-6:] for r in (d.get("rows") or []) if r.get("code")]
    except Exception:
        codes = []
    if not codes:
        codes = _codes_vipdoc()
    if not codes:
        try:
            from data import strategies as S
            codes = [str(r.get("code"))[-6:] for r in S.snapshot()]
        except Exception:
            codes = []
    # 去重保序（保留原顺序：按市值降序），limit 取前 N
    seen, uniq = set(), []
    for c in codes:
        if c and c not in seen:
            seen.add(c)
            uniq.append(c)
    return uniq[:limit] if limit and len(uniq) > limit else uniq


def plan(limit: int = 500) -> Dict[str, Any]:
    from data import datastore as DS
    codes = _codes(limit)
    miss = DS.missing(codes)
    need = DS.latest_trade_date()
    return {"ok": True, "checked": len(codes), "missing": len(miss),
            "latestTradeDate": need, "ratio": round(100 * len(miss) / max(1, len(codes)), 1),
            "sample": miss[:20],
            "note": "missing=本地仓缺失或落后于最新交易日（不代表无法从网络补）"}


def run(limit: int = 200, days: int = 120) -> Dict[str, Any]:
    from data import datastore as DS
    codes = _codes(limit)
    r = DS.fill(codes, limit=limit, days=days)
    rec = {"ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), **{k: r[k] for k in ("missing", "filled", "failed")}}
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass
    return {"ok": True, **r, "log": str(LOG)}


AUTO_TASKS = [
    {"name": "LWQuant-AutoFillBars", "when": "16:50", "desc": "盘后补全日线到本地仓（限量 500）",
     "script": "data/autofill.py", "args": ["--json", "run", "--limit", "500"]},
    {"name": "LWQuant-DatafeedProbe", "when": "08:40", "desc": "四端数据源探测",
     "script": "data/datafeed.py", "args": ["--probe", "--json"]},
    {"name": "LWQuant-DataGapScan", "when": "08:35", "desc": "数据缺口巡检（不下载）",
     "script": "data/autofill.py", "args": ["--json", "plan", "--limit", "800"]},
]


def gen_tasks() -> Dict[str, Any]:
    """把数据下载类任务写进 tasks_auto.yaml（幂等）并生成启动器。"""
    existing = TASKS_AUTO.read_text(encoding="utf-8") if TASKS_AUTO.exists() else ""
    added, skipped = [], []
    lines = ["# 自动生成（data/autofill.py gen_tasks）· 数据下载类任务", "# 注册方式：管理员运行或并入 config/tasks.yaml", "tasks:"]
    for t in AUTO_TASKS:
        if f"name: {t['name']}" in existing:
            skipped.append(t["name"])
        else:
            added.append(t["name"])
        args = ", ".join('"%s"' % x for x in t["args"])
        lines.append(f"  - name: {t['name']}")
        lines.append(f"    desc: \"{t['desc']}\"")
        lines.append(f"    script: {t['script']}")
        lines.append(f"    args: [{args}]")
        lines.append(f"    schedule: {{kind: daily, time: \"{t['when']}\"}}")
        # 启动器
        try:
            LAUNCH.mkdir(parents=True, exist_ok=True)
            cmd = [f"title LWQuant - {t['name']}", "chcp 65001 >nul", 'cd /d "D:\\DEEPSEEK\\DSHQuant"',
                   f'set "DSQ_TASK={t["name"]}"',
                   f'"D:\\DEEPSEEK\\DSHQuant\\.venv\\Scripts\\python.exe" "D:\\DEEPSEEK\\DSHQuant\\data\\task_run.py" '
                   f'--task "{t["name"]}" --script "D:\\DEEPSEEK\\DSHQuant\\{t["script"]}" --source scheduled -- ' +
                   " ".join('"%s"' % x for x in t["args"])]
            (LAUNCH / f"{t['name']}.cmd").write_text("@echo off\r\n" + "\r\n".join(cmd) + "\r\n", encoding="ascii", errors="replace")
        except Exception:
            pass
    if not TASKS_AUTO.exists():
        TASKS_AUTO.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"ok": True, "path": str(TASKS_AUTO), "added": added, "skipped": skipped,
            "launchers": [str(LAUNCH / f"{t['name']}.cmd") for t in AUTO_TASKS]}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="数据缺口巡检/补全/任务生成")
    ap.add_argument("--json", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--limit", type=int, default=500)
    r = sub.add_parser("run")
    r.add_argument("--limit", type=int, default=200)
    sub.add_parser("gen-tasks")
    a = ap.parse_args(argv)
    if a.cmd == "plan":
        out = plan(a.limit)
    elif a.cmd == "run":
        out = run(a.limit)
    else:
        out = gen_tasks()
    print(json.dumps(out, ensure_ascii=False) if a.json else json.dumps(out, ensure_ascii=False, indent=1))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
