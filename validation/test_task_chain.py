# -*- coding: utf-8 -*-
"""validation/test_task_chain.py — 任务**链式触发**守卫（★2026-12-01 R728）

复跑：
    .venv\\Scripts\\python.exe -X utf8 validation\\test_task_chain.py
    # rc=0 全绿；任何一组红都会 sys.exit(1)

背景（业主原话 + 实测）
----------------------
「qsh 中该任务运行时间，紧接上一任务完成时间，提升运行效率。」
实测 2026-12-01：`LWQuant-AstockSync` 16:20 起 → **16:56:33** 收尾；`LWQuant-Moneyflow` 却死等
**17:25:00** ⇒ 空转 28.5 分钟（台账两行：`16:56:33` / `17:25:00`）。
做法见 `data/task_chain.py`：下游任务声明 `chain.after`，上一任务收尾时由 `data/task_run.py`
用 `schtasks /Run` 拉起下游；原墙钟保留为兜底，本日已成功则兜底秒退。

守护什么（四组，缺一组就会退化成"配了但不生效"）
-----------------------------------------------
A **反证**：`validate()` 必须能查出「after 不存在 / 自指 / 成环 / window 不可解析 / gap 非整数 /
   未知键告警」；`window_ok()` 的时段边界与跨零点；`should_skip()` 的四态
   （本日成功 / 本日失败 / manual / 无 chain）；`chain_after_run()` 的五道闸门
   （开关 / 环 / 时段 / 来源 / 已成功·已在跑）。⇒ 否则 B 组只是给自己盖章。
B **静态**：真实配置 `LWQuant-Moneyflow.chain.after == LWQuant-AstockSync` 且 `validate()` 全绿；
   `.example` 同构；`data/task_run.py` 两处接线在（开跑前 skip / 收尾点触发）；
   `data/sched_tasks.py` 支持 `DSQ_TASKS_YAML` 覆盖（测试隔离的前提）。
C **活体**：用临时清单 + 桩脚本**真跑** `data/task_run.py` —— ①上游收尾必须打出
   `链式触发（演练）：<下游> ← <上游>`（DRYRUN 不启动）；②下游在本日已成功时**必须 SKIP**
   且不执行脚本（判据落在 stdout 的 SKIP 行，不是"看它没报错"）。
D **熔断**：`DSQ_TASK_CHAIN_DISABLE=1` ⇒ `chain_after_run()` 空返回、`launch()` action=disabled、
   `should_skip()` 不拦（关掉链式后兜底必须照跑，否则一次误关就变成"当天不跑"）。

不碰生产台账：全程 `DSQ_TASK_LEDGER` / `DSQ_TASK_RUNDIR` / `DSQ_TASK_CONSOLE_CONFIG` /
`DSQ_TASK_CHAIN_LOG` 指向临时目录。
"""
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


TMP = Path(tempfile.mkdtemp(prefix="dsq_chain_"))


def _cleanup():
    for k in ("DSQ_TASKS_YAML", "DSQ_TASK_LEDGER", "DSQ_TASK_RUNDIR",
              "DSQ_TASK_CONSOLE_CONFIG", "DSQ_TASK_CHAIN_LOG", "DSQ_TASK_CHAIN_DRYRUN",
              "DSQ_TASK_CHAIN_DISABLE"):
        os.environ.pop(k, None)
    shutil.rmtree(str(TMP), ignore_errors=True)


# ── 测试脚手架：临时任务清单 / 台账 / 控制台配置 ────────────────────────────
def _isolate():
    """把台账、锁目录、实时进度、链式诊断日志全部指到临时目录（绝不碰生产）。"""
    os.environ["DSQ_TASK_LEDGER"] = str(TMP / "ledger.jsonl")
    os.environ["DSQ_TASK_RUNDIR"] = str(TMP / "rundir")
    os.environ["DSQ_TASK_CHAIN_LOG"] = str(TMP / "chain.log")
    # 实时进度 live_dir 取 console.live_dir ⇒ 用临时配置（生产配置里是 logs/task_live）
    try:
        cfg = yaml.safe_load((BASE / "config" / "task_console.yaml").read_text(encoding="utf-8-sig")) or {}
    except Exception:
        cfg = {}
    con = cfg.setdefault("console", {})
    con["live_dir"] = str(TMP / "task_live")
    (TMP / "task_console.yaml").write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
    os.environ["DSQ_TASK_CONSOLE_CONFIG"] = str(TMP / "task_console.yaml")


def use_tasks(tasks_list):
    """写一份临时 tasks.yaml 并让 data.sched_tasks 立刻重新读（清缓存）。"""
    p = TMP / "tasks.yaml"
    p.write_text(yaml.safe_dump({"version": 1, "tasks": tasks_list}, allow_unicode=True),
                 encoding="utf-8")
    os.environ["DSQ_TASKS_YAML"] = str(p)
    import data.sched_tasks as st
    st._CACHE["data"] = None
    return p


def clear_tasks_env():
    os.environ.pop("DSQ_TASKS_YAML", None)
    import data.sched_tasks as st
    st._CACHE["data"] = None


def ledger_write(name, rc, phase="end", ts=None):
    ts = ts or dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ev = {"name": name, "phase": phase, "rc": rc, "ts": ts, "source": "scheduled"}
    with open(os.environ["DSQ_TASK_LEDGER"], "a", encoding="utf-8") as fh:
        fh.write(json.dumps(ev, ensure_ascii=False) + "\n")


def ledger_reset():
    p = Path(os.environ["DSQ_TASK_LEDGER"])
    if p.exists():
        p.unlink()


def t(name, script="x.py", chain=None, sched=None):
    d = {"name": name, "desc": "chain guard", "script": script, "args": [],
         "schedule": sched or {"kind": "daily", "time": "00:01"}}
    if chain is not None:
        d["chain"] = chain
    return d


def main():
    import data.task_chain as tc
    _isolate()

    print("== A 反证：配置体检能检出坏声明 ==")
    bad = tc.validate([t("A", chain={"after": "Nope"})])
    check("A1 chain.after 指向不存在的任务必须报错", not bad["ok"] and any("Nope" in e for e in bad["errors"]),
          bad["errors"][:1])
    bad = tc.validate([t("A", chain={"after": "A"})])
    check("A2 chain.after 自指必须报错", not bad["ok"] and any("自己" in e for e in bad["errors"]),
          bad["errors"][:1])
    bad = tc.validate([t("A", chain={"after": "B"}), t("B", chain={"after": "A"})])
    check("A3 成环必须报错", not bad["ok"] and any("成环" in e for e in bad["errors"]),
          bad["errors"][:1])
    bad = tc.validate([t("A", chain={"after": "B", "window": ["25:99", "x"]}), t("B")])
    check("A4 window 不可解析必须报错", not bad["ok"] and any("window" in e for e in bad["errors"]),
          bad["errors"][:1])
    bad = tc.validate([t("A", chain={"after": "B", "gap_sec": "abc"}), t("B")])
    check("A5 gap_sec 非整数必须报错", not bad["ok"] and any("gap_sec" in e for e in bad["errors"]),
          bad["errors"][:1])
    bad = tc.validate([t("A", chain={"after": "B", "nope_key": 1}), t("B")])
    check("A6 未知键必须告警（不阻断）", bad["ok"] and any("nope_key" in w for w in bad["warnings"]),
          bad["warnings"][:1])
    good = tc.validate([t("A", chain={"after": "B", "window": ["15:05", "23:59"], "gap_sec": 5,
                                     "skip_if_done_today": True}), t("B")])
    check("A7 合法声明必须全绿", good["ok"] and not good["errors"], good)

    print("== A 反证：时段闸门（含跨零点）==")
    cfg = {"window": ["15:05", "23:59"]}
    check("A8 16:00 在窗内", tc.window_ok(cfg, dt.datetime(2026, 12, 1, 16, 0))[0] is True)
    check("A9 10:00 在窗外", tc.window_ok(cfg, dt.datetime(2026, 12, 1, 10, 0))[0] is False)
    wrap = {"window": ["22:00", "02:00"]}
    check("A10 跨零点 23:30 在窗内", tc.window_ok(wrap, dt.datetime(2026, 12, 1, 23, 30))[0] is True)
    check("A11 跨零点 01:00 在窗内", tc.window_ok(wrap, dt.datetime(2026, 12, 2, 1, 0))[0] is True)
    check("A12 跨零点 12:00 在窗外", tc.window_ok(wrap, dt.datetime(2026, 12, 1, 12, 0))[0] is False)
    check("A13 未配置 window ⇒ 放行", tc.window_ok({}, dt.datetime(2026, 12, 1, 3, 0))[0] is True)
    check("A14 坏 window ⇒ 放行（运行时不阻断数据链）",
          tc.window_ok({"window": ["??"]}, dt.datetime(2026, 12, 1, 3, 0))[0] is True)

    print("== A 反证：should_skip 四态 ==")
    use_tasks([t("Up"), t("Down", chain={"after": "Up", "skip_if_done_today": True})])
    ledger_reset()
    check("A15 空台账 ⇒ 不跳过", tc.should_skip("Down", "scheduled")[0] is False)
    ledger_write("Down", 0)
    ok, why = tc.should_skip("Down", "scheduled")
    check("A16 本日成功 ⇒ scheduled 跳过", ok is True and "已成功" in why, why)
    check("A17 manual 永不跳过（排障/补数不能被挡）", tc.should_skip("Down", "manual")[0] is False)
    ledger_reset()
    ledger_write("Down", 7)
    check("A18 本日失败 ⇒ 不跳过（兜底要能重试）", tc.should_skip("Down", "scheduled")[0] is False)
    use_tasks([t("Up"), t("Down", chain={"after": "Up", "skip_if_done_today": False})])
    ledger_reset()
    ledger_write("Down", 0)
    check("A19 skip_if_done_today=false ⇒ 不跳过", tc.should_skip("Down", "scheduled")[0] is False)
    use_tasks([t("Solo")])
    check("A20 无 chain 的任务永不受影响", tc.should_skip("Solo", "scheduled")[0] is False)

    print("== A 反证：chain_after_run 五道闸门 ==")
    os.environ["DSQ_TASK_CHAIN_DRYRUN"] = "1"
    now = dt.datetime.now()
    use_tasks([t("Up"), t("Down", chain={"after": "Up", "window": ["00:00", "23:59"], "gap_sec": 0})])
    ledger_reset()
    lines = tc.chain_after_run("Up", 0, "scheduled", now)
    check("A21 闸门全过 ⇒ 演练行含下游与 schtasks 命令",
          any(("演练" in ln) and ("Down" in ln) and ("schtasks /Run /TN Down" in ln) for ln in lines),
          lines)
    use_tasks([t("Up"), t("Down", chain={"after": "Up", "window": ["00:00", "00:01"]})])
    lines = tc.chain_after_run("Up", 0, "scheduled", dt.datetime(2026, 12, 1, 16, 0))
    check("A22 时段外 ⇒ 跳过", any("不在时段内" in ln for ln in lines), lines)
    use_tasks([t("Up"), t("Down", chain={"after": "Up"})])
    lines = tc.chain_after_run("Up", 0, "manual", now)
    check("A23 人为触发不扩散", any("人为触发不扩散" in ln for ln in lines), lines)
    ledger_reset()
    ledger_write("Down", 0)
    lines = tc.chain_after_run("Up", 0, "scheduled", now)
    check("A24 下游本日已成功 ⇒ 不重复拉", any("本日已成功跑过" in ln for ln in lines), lines)
    ledger_reset()
    lock_dir = Path(os.environ["DSQ_TASK_RUNDIR"])
    lock_dir.mkdir(parents=True, exist_ok=True)
    (lock_dir / "Down.lock").write_text(json.dumps({"name": "Down", "pid": os.getpid()}),
                                        encoding="utf-8")
    lines = tc.chain_after_run("Up", 0, "scheduled", now)
    check("A25 下游已在跑 ⇒ 不重复拉", any("已有实例在运行" in ln for ln in lines), lines)
    (lock_dir / "Down.lock").unlink()
    use_tasks([t("C", chain={"after": "D"}), t("D", chain={"after": "C"})])
    lines = tc.chain_after_run("C", 0, "scheduled", now)
    check("A26 环里的任务拒绝触发", any("环" in ln for ln in lines), lines)

    print("== A 反证：launch 的 dryrun / 关闭 ==")
    r = tc.launch("Whatever", dry_run=True)
    check("A27 dryrun 命令就是 schtasks /Run /TN",
          r["ok"] and r["action"] == "dryrun" and r["cmd"] == ["schtasks", "/Run", "/TN", "Whatever"], r)
    os.environ["DSQ_TASK_CHAIN_DISABLE"] = "1"
    r = tc.launch("Whatever", dry_run=False)
    check("A28 全局关闭 ⇒ action=disabled 且不启动", r["ok"] and r["action"] == "disabled", r)
    check("A29 关闭时 chain_after_run 空返回", tc.chain_after_run("Up", 0, "scheduled", now) == [])
    check("A30 关闭时 should_skip 不拦（兜底必须照跑）",
          tc.should_skip("Down", "scheduled")[0] is False)
    os.environ.pop("DSQ_TASK_CHAIN_DISABLE", None)

    print("== B 静态：真实配置与接线 ==")
    ledger_reset()
    os.environ.pop("DSQ_TASK_CHAIN_DRYRUN", None)
    clear_tasks_env()
    import data.sched_tasks as st
    real = {str(x.get("name")): x for x in st.tasks()}
    mf = real.get("LWQuant-Moneyflow") or {}
    ch = mf.get("chain") or {}
    check("B1 LWQuant-Moneyflow.chain.after == LWQuant-AstockSync",
          str(ch.get("after")) == "LWQuant-AstockSync", ch)
    check("B2 上一任务真实存在", "LWQuant-AstockSync" in real)
    check("B3 链式下游必须保留墙钟兜底", bool((mf.get("schedule") or {}).get("time")), mf.get("schedule"))
    check("B4 真实清单无环", not tc.cycles(), tc.cycles())
    v = tc.validate()
    check("B5 真实清单 validate 全绿", v["ok"], v["errors"])
    check("B6 successors(AstockSync) 恰好含 Moneyflow",
          "LWQuant-Moneyflow" in tc.successors("LWQuant-AstockSync"), tc.successors("LWQuant-AstockSync"))
    ex = (BASE / "config" / "tasks.yaml.example").read_text(encoding="utf-8-sig")
    check("B7 .example 同构（含 chain + after）",
          ("chain:" in ex) and ("after: LWQuant-AstockSync" in ex))
    tr_src = (BASE / "data" / "task_run.py").read_text(encoding="utf-8-sig")
    check("B8 task_run 接线 ①开跑前 skip", "task_chain" in tr_src and "should_skip" in tr_src)
    check("B9 task_run 接线 ②收尾点触发", "chain_after_run" in tr_src)
    st_src = (BASE / "data" / "sched_tasks.py").read_text(encoding="utf-8-sig")
    check("B10 sched_tasks 支持 DSQ_TASKS_YAML（测试隔离前提）", "DSQ_TASKS_YAML" in st_src)
    ty = (BASE / "config" / "tasks.yaml").read_text(encoding="utf-8-sig")
    check("B11 tasks.yaml 文件头登记了 chain 全键",
          all(k in ty for k in ("skip_if_done_today", "gap_sec", "sources", "window")))
    chain_src = (BASE / "data" / "task_chain.py").read_text(encoding="utf-8-sig")
    check("B12 启动方式单一（schtasks /Run，不另起 Popen）",
          '"/Run"' in chain_src and "Popen" not in chain_src)
    # ★反证：CLI 体检必须**真读到**链路。直接 `python data\task_chain.py` 时 sys.path[0]=data\ ⇒
    #   当初 `from data.sched_tasks import tasks` 静默失败 → 空清单 → 报 ok 的**假绿**（本轮实测到）。
    p = subprocess.run([sys.executable, "-X", "utf8", str(BASE / "data" / "task_chain.py"), "--validate"],
                       capture_output=True, timeout=120, cwd=str(BASE))
    try:
        cli = json.loads((p.stdout or b"").decode("utf-8", "replace"))
    except Exception:
        cli = {}
    check("B13 CLI 体检真读到链路（不是空清单假绿）",
          (p.returncode == 0) and (["LWQuant-AstockSync", "LWQuant-Moneyflow"] in (cli.get("edges") or [])),
          {"rc": p.returncode, "edges": cli.get("edges")})

    print("== C 活体：真跑 task_run.py（临时清单 + 桩脚本 + DRYRUN）==")
    work = TMP / "live"
    work.mkdir(parents=True, exist_ok=True)
    (work / "up.py").write_text("print('up ok')\n", encoding="utf-8")
    (work / "down.py").write_text("print('down ok')\n", encoding="utf-8")
    use_tasks([t("TEST-Up", script=str(work / "up.py")),
               t("TEST-Down", script=str(work / "down.py"),
                 chain={"after": "TEST-Up", "window": ["00:00", "23:59"], "gap_sec": 0})])
    env = dict(os.environ)
    env.update({"DSQ_TASK_CHAIN_DRYRUN": "1", "DSQ_TASK_CHAIN_LOG": str(TMP / "chain.log"),
                "PYTHONIOENCODING": "utf-8",
                # 调用方自己重定向 ⇒ 包装器只把路径记进台账、不往生产 logs/ 写文件
                "DSQ_TASK_LOG": str(TMP / "live.log"), "DSQ_TASK_LOG_REDIRECTED": "1"})
    env.pop("DSQ_TASK_CHAIN_DISABLE", None)
    p = subprocess.run([sys.executable, "-X", "utf8", str(BASE / "data" / "task_run.py"),
                        "--task", "TEST-Up", "--script", str(work / "up.py"),
                        "--source", "scheduled"],
                       capture_output=True, timeout=120, cwd=str(BASE), env=env)
    out = (p.stdout or b"").decode("utf-8", "replace")
    check("C1 上游 rc=0", p.returncode == 0, (p.stderr or b"")[-300:])
    check("C2 上游收尾打出链式演练行", ("链式触发（演练）" in out) and ("TEST-Down" in out),
          [ln for ln in out.splitlines() if "链式" in ln][:2])
    # 下游本日已成功 ⇒ 兜底那次必须 SKIP
    ledger_reset()
    ledger_write("TEST-Down", 0)
    p2 = subprocess.run([sys.executable, "-X", "utf8", str(BASE / "data" / "task_run.py"),
                         "--task", "TEST-Down", "--script", str(work / "down.py"),
                         "--source", "scheduled"],
                        capture_output=True, timeout=120, cwd=str(BASE), env=env)
    out2 = (p2.stdout or b"").decode("utf-8", "replace")
    check("C3 下游本日已成功 ⇒ SKIP 且不执行脚本",
          (p2.returncode == 0) and ("SKIP" in out2) and ("down ok" not in out2),
          [ln for ln in out2.splitlines() if "SKIP" in ln][:2])

    print()
    print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
    if FAILS:
        for f in FAILS:
            print("  FAIL:", f)
        return 1
    return 0


if __name__ == "__main__":
    try:
        rc = main()
    finally:
        _cleanup()
    sys.exit(rc)
