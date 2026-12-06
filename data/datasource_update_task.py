# -*- coding: utf-8 -*-
"""data/datasource_update_task.py — 「数据源软件」日更的计划任务入口（★2026-11-21 R375b 新增）

背景（为什么必须有这个脚本）
--------------------------------------------------------------------------
数据页（`ui_v2/pages/data.html`）每个域的「滞后 / 无产出 / 失败」全部来自
`/api/datasource/status` 的 `freshness`，而它唯一的生产者是「数据源软件」的
`python -m datasource update`。2026-11-21 实测：

  · `config/tasks.yaml`（29 条）、`data/daily_pipeline.py`、`dev_auto.py`、`deck/ensure_deck.py`
    **没有一处**调用它；
  · 所以它只在有人点数据页「一键更新」或手敲 CLI 时才会跑 ⇒ 数据会「修好隔天又变黄」。

本脚本把那条命令接进计划任务（`LWQuant-DatasourceUpdate`），并保证四件事：

  1. **在数据源软件根目录跑**（cwd）——它按相对路径读 `config/*.yaml`、写 `state/`；
  2. **用本仓 `.venv` 的 Python**（numpy/pandas/akshare 齐全，系统 Python 会缺）；
  3. **逐行透传子进程输出**——任务窗口要能看到每一步（`task_run.console_plan` 的既有约定，
     子进程自己的 `update_*.log` 也照写，两处可交叉核对）；
  4. **并发保护不是失败**：后端在「已有更新在运行」时会拒绝启动（`refused=True`），
     这里把它映射成 rc=0 + 一行说明——否则计划任务「上次结果」会天天报错。

★2026-12-03 断点续跑（本次新增，核心诉求：失败只重跑失败的部分）
--------------------------------------------------------------------------
现场（已核实）：近 7 天 20 次运行 13 次 rc=1（65%），单次中位 57 分钟、最长 126 分钟；
失败面**几乎全是少数数据域上游当刻无数据**（`0 行 / N 次请求`、`SourceUnavailableError`
⇒ degraded），但旧入口每次重试都整轮重跑 80 步 / 72 个域 —— 6 个域没数据，66 个好域陪跑。

现在：
  · 每轮结束（无论 rc）都读数据源软件的 `state/state.json`，把**本轮真跑过**
    （`domain.run_ts == last_run.ts`）且 status ∈ {failed, degraded} 的域记成 pending，
    落在本仓 `logs/datasource_update_resume.json`（口径与函数见 `data/datasource_resume.py`）；
  · 默认（计划任务 / 任务控制台手动跑都走默认）：同一夜（18:00 后算当天，次日 12:00 前
    仍算前一夜）、12 小时内、pending 非空、且本夜续跑次数 < 3 ⇒ 本次**只跑 pending 域**
    （`--only`），日志明确写「断点续跑：只重跑 N 个未完成域（上次 74 ok / 6 degraded）」；
  · 退出码按域状态重判：有 failed ⇒ 1（真失败）；只有 degraded ⇒ **6**
    （本仓全局约定 rc=6 = 部分完成、下轮继续，页面显示 partial 而不是红色任务失败）；
    blocked（上游受限）不算 pending、不计失败；全 ok/blocked ⇒ 0；
  · 续跑连续 3 次仍 degraded ⇒ 本次仍 rc=6，但把 attempts 记满、日志写
    「已达本夜续跑上限，明日整轮再试」，之后本夜自动回到整轮（不再空转）；
  · 并发保护让位（「已有更新在运行」/「拒绝启动」）⇒ rc=0，且**不**改 pending / 尝试计数
    （让位不算一次尝试）。

用法
--------------------------------------------------------------------------
  python data/datasource_update_task.py                  # 默认：有同夜 pending 就续跑，否则整轮增量
  python data/datasource_update_task.py --full           # 全量（含历史回补类重脚本；强制整轮）
  python data/datasource_update_task.py --only tick,auction  # 人工指定域（优先于续跑判定）
  python data/datasource_update_task.py --resume         # 强制续跑（有 pending 只跑 pending）
  python data/datasource_update_task.py --no-resume      # 强制整轮（即便有 pending）
  python data/datasource_update_task.py --dry-run        # 只打印计划（不取数、不写任何状态）

退出码：0＝完成/全部 ok（含 blocked）/并发让位；2＝找不到数据源软件（环境问题）；
        6＝部分完成（仅 degraded，下轮续跑）；1＝真失败（存在 failed 域或子进程真崩了）。

离线演练开关（**仅测试用，生产不要设置**）：`DSQ_DATASOURCE_STATE_JSON` 覆盖 state.json
路径、`DSQ_DATASOURCE_RESUME_JSON` 覆盖续跑状态路径 —— 用于拿真实 state.json 的只读副本
验证决策，不必真跑一次 50 分钟更新。
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from data import datasource_resume as rs                          # noqa: E402

# 国内源直连：这些变量在部分启动方式下会残留（与 data/fetch_*.py 同规矩，子进程也别继承）
PROXY_KEYS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
              "http_proxy", "https_proxy", "all_proxy")

# 输出留痕上限（只用于最后一行摘要，不落盘；完整日志由数据源软件自己写 logs/update_*.log）
_TAIL_MAX = 4000

# 并发保护（数据源软件 `runner.run` 的拒绝文案；两种都收，避免措辞微调后失效）
_REFUSED_MARKS = ("已有更新在运行", "拒绝启动")


def _setup_stdio() -> None:
    """Windows 控制台默认 GBK：本脚本输出含「✅ ⚠ → ·」等字符，不修编码会在管道里崩。

    与数据源软件 `core/base.py::setup_stdio` 同因同治（那边 2026-10-04 已踩过实机崩溃）。
    失败就静默放弃（只是日志可读性，不该影响更新）。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")   # type: ignore[attr-defined]
        except Exception:                                            # noqa: BLE001
            pass


def _root() -> Path | None:
    """数据源软件根目录（复用桥接层的唯一探测逻辑，不在本脚本里另写一套）。"""
    try:
        from data import datasource_bridge as br
        r = br.root()
        return Path(r) if r else None
    except Exception as e:                                       # noqa: BLE001
        print(f"[datasource-task] 探测数据源软件失败：{type(e).__name__}: {e}")
        return None


def _state_path(root: Path) -> Path:
    """数据源软件的 state.json（离线演练可用 DSQ_DATASOURCE_STATE_JSON 指到只读副本）。"""
    env = os.environ.get("DSQ_DATASOURCE_STATE_JSON")
    return Path(env) if env else root / "state" / "state.json"


def _resume_path() -> Path:
    """本仓续跑状态（相对 BASE；离线演练可用 DSQ_DATASOURCE_RESUME_JSON 指到临时文件）。"""
    env = os.environ.get("DSQ_DATASOURCE_RESUME_JSON")
    return Path(env) if env else BASE / "logs" / "datasource_update_resume.json"


def _read_state_json(path: Path) -> dict:
    """只读 state.json；读不到/坏了就返回 {}（调用方按"没有一手结果"处理，不猜）。"""
    import json
    try:
        with open(path, encoding="utf-8-sig") as fp:
            st = json.load(fp)
        return st if isinstance(st, dict) else {}
    except (OSError, ValueError):
        return {}


def _child_env(trigger: str) -> dict:
    env = dict(os.environ)
    for k in PROXY_KEYS:
        env.pop(k, None)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env["DS_DATASOURCE_TRIGGER"] = trigger
    return env


def _run_child(cmd: list[str], root: Path, trigger: str) -> tuple[int, list[str], float]:
    """跑子进程并逐行透传输出；返回 (rc, 尾部行, 用时秒)。启动失败由调用方处理。"""
    t0 = time.time()
    p = subprocess.Popen(cmd, cwd=str(root), env=_child_env(trigger),
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, encoding="utf-8", errors="replace", bufsize=1)
    tail: list[str] = []
    assert p.stdout is not None
    for line in p.stdout:
        sys.stdout.write(line)
        sys.stdout.flush()
        tail.append(line.rstrip("\n"))
        if len(tail) > _TAIL_MAX:
            del tail[: len(tail) - _TAIL_MAX]
    rc = p.wait()
    return rc, tail, time.time() - t0


def _refused(tail: list[str]) -> bool:
    return any(any(m in x for m in _REFUSED_MARKS) for x in tail[-60:])


def _kind_view(pending: list[str], kinds: dict) -> str:
    """`域(kind)` 列表，人读日志用（kind 是 failed/degraded，决定 rc 与续跑预期）。"""
    return ", ".join(f"{d}({kinds.get(d, 'degraded')})" for d in pending)


def _save_resume(path: Path, st: dict, what: str) -> bool:
    """写续跑状态并留一行日志；写失败只告警，绝不让「数据已经更新成功」被状态文件拖成失败。"""
    ok = rs.save_resume(path, st)
    if ok:
        print(f"[datasource-task] {what} → {path}"
              f"（night={st.get('night')}，pending={len(st.get('pending') or [])}，"
              f"attempts={st.get('attempts')}/{rs.MAX_ATTEMPTS}）")
    else:
        print(f"[datasource-task] ⚠ {what}写入失败（不影响本次更新的数据结果）：{path}")
    return ok


def main() -> int:
    _setup_stdio()
    ap = argparse.ArgumentParser(description="数据源软件日更（计划任务入口；★支持断点续跑）")
    ap.add_argument("--only", default="", help="逗号分隔的数据域（人工指定；优先于断点续跑判定）")
    ap.add_argument("--full", action="store_true",
                    help="全量（含历史回补类重脚本；同时会强制整轮、不续跑）")
    ap.add_argument("--resume", action="store_true",
                    help="强制续跑模式（有 pending 就只跑 pending 域；没有则整轮）")
    ap.add_argument("--no-resume", action="store_true", help="强制整轮（即便有同夜 pending）")
    ap.add_argument("--dry-run", action="store_true", help="只打印计划（不取数、不写任何状态）")
    ap.add_argument("--trigger", default="sched:daily", help="写进 state.json 的触发者标签")
    args = ap.parse_args()
    if args.resume and args.no_resume:
        print("[datasource-task] --resume 与 --no-resume 互斥，请只给一个")
        return 2

    root = _root()
    if root is None:
        print("[datasource-task] 未找到「数据源软件」（需含 datasource/core/base.py 与 config/sources.yaml）")
        print("[datasource-task] 可用环境变量 DS_DATASOURCE_ROOT 指定；本任务不伪造成功。")
        return 2
    if not (root / "datasource" / "core" / "base.py").exists():
        print("[datasource-task] 该目录不是「数据源软件」根（缺 datasource/core/base.py）→ 不执行")
        return 2

    manual_only = [x.strip() for x in str(args.only or "").split(",") if x.strip()]
    state_path = _state_path(root)
    resume_path = _resume_path()
    resume_st = rs.load_resume(resume_path)

    # ── 1. 决定本次模式：人工 --only > --full/--no-resume > --resume > 默认断点续跑 ──
    if manual_only:
        mode, run_only = "manual", manual_only
        plan_reason = "人工 --only 指定域（**优先于**断点续跑判定；本次不按续跑计数）"
    elif args.full:
        plan = rs.plan_round(resume_st, forced="full")
        mode, run_only, plan_reason = plan["mode"], plan["only"], plan["reason"]
        plan_reason = "--full 要求含历史回补脚本 ⇒ " + plan_reason
    elif args.resume:
        plan = rs.plan_round(resume_st, forced="resume")
        mode, run_only, plan_reason = plan["mode"], plan["only"], plan["reason"]
    elif args.no_resume:
        plan = rs.plan_round(resume_st, forced="full")
        mode, run_only, plan_reason = plan["mode"], plan["only"], plan["reason"]
    else:
        plan = rs.plan_round(resume_st, forced="auto")
        mode, run_only, plan_reason = plan["mode"], plan["only"], plan["reason"]

    # 上一次运行的一手摘要（续跑日志要说清"上次 74 ok / 6 degraded"，不能只说 6 个域）
    last_before = _read_state_json(state_path).get("last_run") or {}
    before_ts = str(last_before.get("ts") or "")

    print(f"[datasource-task] 数据源软件: {root}")
    print(f"[datasource-task] Python    : {sys.executable}")
    print(f"[datasource-task] 续跑状态  : {resume_path}"
          f"（{'存在' if resume_path.exists() else '不存在→首次运行'}）")
    if mode == "resume":
        # ★需求原文要求的日志句：明确写出"为什么只跑这几个域"，不允许静默换路径
        print(f"[datasource-task] 断点续跑：只重跑 {len(run_only)} 个未完成域"
              f"（{rs.last_brief(last_before)}）")
        print(f"[datasource-task] 续跑依据：{plan_reason}")
        print(f"[datasource-task] 续跑域  ：{_kind_view(run_only, plan.get('kinds') or {})}")
    elif mode == "full":
        print(f"[datasource-task] 整轮增量：{plan_reason}")
    else:
        print(f"[datasource-task] 模式      ：{plan_reason}")

    cmd = rs.build_child_cmd(sys.executable, only=run_only, full=bool(args.full),
                             dry_run=bool(args.dry_run), trigger=args.trigger)
    print(f"[datasource-task] 命令      : {' '.join(cmd)}")
    print(f"[datasource-task] 开始      : {time.strftime('%Y-%m-%d %H:%M:%S')}"
          f"（整轮约 50min；每步一行输出，完整日志见数据源软件 logs/update_*.log）", flush=True)

    # ── 2. dry-run：只打印计划（含数据源软件自己的 dry-run 计划），不取数、不写状态 ──
    if args.dry_run:
        try:
            rc, tail, dur = _run_child(cmd, root, args.trigger)
        except Exception as e:                                   # noqa: BLE001
            print(f"[datasource-task] dry-run 启动失败: {type(e).__name__}: {e}")
            return 2
        print(f"[datasource-task] DRY-RUN：未取数、未写任何状态（续跑状态 {resume_path.name} 未改动）"
              f"· 子进程 dry-run rc={rc} · 用时 {dur:.1f}s")
        return 0 if rc == 0 else (rc if rc > 0 else 1)

    # ── 3. 真跑 ──
    try:
        rc, tail, dur = _run_child(cmd, root, args.trigger)
    except Exception as e:                                       # noqa: BLE001
        print(f"[datasource-task] 启动失败: {type(e).__name__}: {e}")
        # 环境问题（不是域失败）：pending/attempts 原样保留，只记这一枪没打出去。
        st = rs.note_no_round(resume_st, rc=2, note=f"子进程启动失败：{type(e).__name__}: {e}")
        _save_resume(resume_path, st, "续跑状态（子进程启动失败）")
        return 2

    # 并发保护 = 让位，不是一次尝试：rc=0，且**不**动 pending/attempts（连状态文件都不写）
    if _refused(tail):
        print(f"[datasource-task] 跳过：已有更新在运行（并发保护，不是失败）· 用时 {dur:.0f}s")
        print("[datasource-task] 续跑状态不改动：让位不算一次尝试，pending/attempts 原样保留")
        return 0

    # ── 4. 收尾：读 state.json 的一手结果 → 更新续跑状态 → 按域状态重判退出码 ──
    after = _read_state_json(state_path)
    after_last = after.get("last_run") or {}
    after_ts = str(after_last.get("ts") or "")
    round_fresh = bool(after_ts) and after_ts != before_ts
    if not round_fresh:
        # 子进程没写回 last_run（启动即崩 / 被外部杀掉）：没有一手域结果，不能据此改 pending
        print(f"[datasource-task] ⚠ 子进程未写回 state.json（last_run.ts 仍是 {before_ts or '空'}）"
              f" ⇒ 本轮不改变 pending/尝试计数 rc={rc}")
        st = rs.note_no_round(resume_st, rc=rc, note=f"子进程未写回 state.json（rc={rc}）")
        _save_resume(resume_path, st, "续跑状态（本轮无一手结果）")
        return rc if rc != 0 else 1

    statuses = rs.round_statuses(after)
    if not statuses:
        # 有 last_run 但没有任何域 run_ts 命中（例如 --only 的域在配置里不存在、计划 0 步）：
        # 不把它当"全部完成"，只记账；pending 原样保留（下一轮还会再试）。
        print("[datasource-task] ⚠ 本轮 state.json 没有任何域结果（--only 可能未命中任何域）"
              " ⇒ pending 原样保留")
        kept = list(resume_st.get("pending") or [])
        st = rs.note_no_round(resume_st, rc=rc, note=f"本轮无域结果（rc={rc}）")
        _save_resume(resume_path, st, "续跑状态（本轮无域结果）")
        if kept:
            print(f"[datasource-task] 仍有 {len(kept)} 个未完成域待下轮续跑 ⇒ rc={rs.EXIT_PARTIAL}（部分完成）")
            return rs.EXIT_PARTIAL
        return rc if rc != 0 else 0

    # 4.1 落盘新状态（整轮 / 续跑 / 人工指定三套口径见 datasource_resume.absorb_round 注释）
    new_st = rs.absorb_round(resume_st, statuses, mode=mode, last_run=after_last,
                             rc=rc, note=str(after_last.get("note") or ""))
    _save_resume(resume_path, new_st, "续跑状态")

    # 4.2 rc 决策：failed→1；只有 degraded→6（部分完成，页面不报红）；其余 0
    rc_out, counts = rs.decide_rc(statuses)
    print(f"[datasource-task] 本轮域结果：ok {counts['ok']} / degraded {counts['degraded']}"
          f" / failed {counts['failed']} / blocked {counts['blocked']}"
          f"（共 {sum(counts.values())} 个域）")
    failed = sorted(d for d, s in statuses.items() if s == "failed")
    degraded = sorted(d for d, s in statuses.items() if s == "degraded")
    blocked = sorted(d for d, s in statuses.items() if s == "blocked")
    if failed:
        rc_out = 1
        print(f"[datasource-task] 存在真失败域（{len(failed)} 个）：{', '.join(failed)}"
              f" ⇒ rc=1（失败会把它们留给下轮续跑）")
    elif degraded:
        print(f"[datasource-task] 只有降级域（{len(degraded)} 个，上游当刻 0 行/源不可用，不是真失败）："
              f"{', '.join(degraded)} ⇒ rc={rs.EXIT_PARTIAL}（部分完成，下轮继续）")
    else:
        print("[datasource-task] 本轮无 failed/degraded ⇒ rc=0")
    if blocked:
        print(f"[datasource-task] 上游受限域（{len(blocked)} 个，缺凭据/未启用，不计失败也不计 pending）："
              f"{', '.join(blocked)}")
    # 兜底：域状态说"全好"但子进程真实退出码非 0（例如状态落盘后收尾崩）⇒ 不粉饰
    if rc_out == 0 and rc != 0:
        rc_out = rc if rc > 0 else 1
        print(f"[datasource-task] ⚠ 域状态无 failed/degraded，但子进程 rc={rc} ⇒ 按 {rc_out} 返回（不粉饰）")

    pending = list(new_st.get("pending") or [])
    if pending:
        print(f"[datasource-task] 未完成域（{len(pending)} 个）：{_kind_view(pending, new_st.get('pending_kind') or {})}")
        print(f"[datasource-task] 下轮策略：同一夜且 12h 内、attempts<{rs.MAX_ATTEMPTS} ⇒ 只续跑这 "
              f"{len(pending)} 个域；整轮/超时/换夜 ⇒ 回到整轮增量")
    else:
        print("[datasource-task] 本轮全部完成（无 failed/degraded）⇒ pending 已清空")
    if mode == "resume" and pending and new_st.get("attempts", 0) >= rs.MAX_ATTEMPTS:
        # 需求原文要求的日志句：第 3 次续跑仍降级 ⇒ 本夜收手，别把时间继续耗在同一批上游
        print(f"[datasource-task] 已达本夜续跑上限（{rs.MAX_ATTEMPTS} 次），明日整轮再试"
              f"；本轮仍返回 rc={rc_out}（部分完成）")

    print(f"[datasource-task] 完成 · 用时 {dur:.0f}s（{time.strftime('%H:%M:%S')}）· rc={rc_out}")
    return rc_out


if __name__ == "__main__":
    sys.exit(main())
