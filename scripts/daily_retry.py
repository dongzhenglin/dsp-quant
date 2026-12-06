#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""LWQuant-DailyRetry —— 日链「没跑完」时的**自动下一轮**（★R352，2026-10-16）。

业主报障（m01769）：「LWQuant-DailyPipeline 2026-10-16 21:24:30 失败（rc=1）… 本日跑过但没成功」
「多日、多次显示错误，能否有优化方案，一次性修复优化，确保后续不出现相关问题。」

现场（`logs/task_runs.jsonl` + `logs/pipeline_run_latest.json` 实测，2026-10-09 ~ 10-16）：

  · 日链每天只有**一次**定时机会（R357 前 18:30；现为 20:05，见 config/tasks.yaml），
    而本机 18:2x 常被用户态程序送入睡眠
    （Kernel-Power 187「用户模式进程…SetSuspendState」）⇒ 真正跑起来的多半是
    `StartWhenAvailable` 的补跑（R346 落地）或手动；
  · 补跑/手动那一轮又与 19:05–22:05 的独立任务族抢同一块 NAS 盘面 ⇒ 个别步骤超时；
  · `个股资金流日更`（P11）更常在自身预算（`--max-seconds`）用尽时以 `rc=6` 结束，
    脚本自己写着「部分完成，**下轮继续**」—— 而**此前没有任何东西会发起"下轮"**
    ⇒ 当天数据停在残缺状态，页面就永久显示「本日跑过但没成功」。

本脚本就是那个"下轮"：按需把整条日链**再跑一遍**。这不是新发明的做法 —— 业主此前手动做的
正是这件事（10-15 19:57→20:49 与 21:23→22:13、10-16 21:29→22:28 都是手动的"再跑一遍"，
且都 rc=0）。日链每一步都是增量/幂等的，重复执行的代价只是扫描一遍 + 补齐缺口。

判定（读 `logs/pipeline_run_latest.json`；`--record` 可覆盖以便自测）：

  ★ 先剔假：这批次运行记录**不是只由真实运行写**——仓库里的合成探针（`validation/test_downloader_fixes_A.py`
    的 A1-c「34 步全超时」注入）也写同一批文件，实测留下 `duration_s=12.9` 却自称「超时 >14400s」的
    记录（物理不可能）⇒ 与自身时长/探针约定自相矛盾的记录一律**跳过**并回溯上一份可信记录
    （`_incoherent` / `_pick_credible`），跳过原因打印出来、不静默吞证据。

  ① 最近一轮 `status=ok` 且 `failed_steps`/`partial_steps`/`soft_failed_steps` 都空 ⇒ **已跑完**，退出 0；
  ② 最近一轮 `status=skipped` ⇒ 退出 0（链自己判定不该跑：周末/非交易日；若 reason 里是
     锁冲突 `lock` ⇒ 让位给下一班）；
  ③ 日链锁 `logs/task_runs/LWQuant-DailyPipeline.lock` 的 pid 仍存活 ⇒ **让位**（下一班再来）；
  ④ 今夜已补跑 ≥ `--max-attempts`（默认 3）次仍不完整 ⇒ 停止重试并**如实报 1**（等人工）；
  ⑤ 否则以 `--source retry` 起一遍
     `data/task_run.py --task LWQuant-DailyPipeline --script data/daily_pipeline.py`
     —— 与计划任务**同一条路径**（同一把锁、同一份台账、同一套每运行日志），
     页面把这一轮显示为来源「补跑」。

  ★★2026-12-03 R730：补跑不再"整链重跑"，而是带 `--resume` —— 日链会读
     `logs/daily_pipeline_steps.json`，**从最早的未完成步骤往后跑**，之前已 ok 的步骤秒跳。
     实测口径：2026-12-03 08:42 那轮失败 3 步（不复权/资金流细分档/unified），旧行为要把
     前 30 多个步骤全部再跑一遍（中位 110 分钟）；`--resume` 只需跑尾部这几步。
     `--no-resume` 可退回旧的整链重跑（排障用）。

用法：
    python scripts/daily_retry.py                  # 按需补跑一次（计划任务每 60 分钟调一次）
    python scripts/daily_retry.py --dry-run         # 只判定、不真跑（打印结论）
    python scripts/daily_retry.py --force           # 忽略"已完成/让位"判定直接补跑（排障用）
    python scripts/daily_retry.py --no-resume       # 退回整链重跑（不推荐；排障用）
    python scripts/daily_retry.py --record <path>   # 换一份运行记录来判定（自测用）
    python scripts/daily_retry.py --max-attempts 3 --child-timeout 9000

退出码：0 = 无需补跑 / 已让位 / 本轮补跑后完整成功；1 = 本轮补跑后仍不完整（下一班继续；
        达上限后停止重试，同样报 1，等人工）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
LOG_DIR = BASE / "logs"
DEFAULT_RECORD = LOG_DIR / "pipeline_run_latest.json"
LOCK_DIR = LOG_DIR / "task_runs"
DAILY_LOCK = LOCK_DIR / "LWQuant-DailyPipeline.lock"
STATE = LOG_DIR / "daily_retry_state.json"

TASK = "LWQuant-DailyPipeline"
SCRIPT = "data/daily_pipeline.py"

_PY = BASE / ".venv" / "Scripts" / "python.exe"
PY = str(_PY) if _PY.exists() else sys.executable


def log(msg: str) -> None:
    print("[daily-retry] %s" % msg, flush=True)


# ── 基础工具 ────────────────────────────────────────────────────────────────
def _pid_alive(pid) -> bool:
    """锁文件的 pid 是否仍存活（与 data/daily_pipeline.py::_pid_alive 同一判据）。

    取不到信息时**当作存活**（宁可让位，也不要并发跑两条链）。
    """
    try:
        pid = int(pid)
    except Exception:
        return False
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except Exception:
            return False
    try:
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        h = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not h:
            return False
        ctypes.windll.kernel32.CloseHandle(h)
        return True
    except Exception:
        return True


def _read_json(path: Path):
    try:
        with open(path, encoding="utf-8-sig") as fp:
            return json.load(fp)
    except Exception:
        return None


def _write_json(path: Path, obj) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        with open(tmp, "w", encoding="utf-8") as fp:
            json.dump(obj, fp, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except Exception as exc:  # 状态文件写不进去不该让补跑本身失败
        log("⚠ 状态文件写入失败（忽略）：%s: %s" % (type(exc).__name__, exc))


def _night_id(now: datetime | None = None) -> str:
    """「今夜」的标识：18:00 之后算当天，第二天中午 12:00 之前仍算前一夜。

    这样 22:35 起跑到次日凌晨的补跑都归到同一夜，`--max-attempts` 才是"一夜最多几次"。
    """
    now = now or datetime.now()
    if now.hour >= 18:
        return now.strftime("%Y-%m-%d")
    if now.hour < 12:
        return (now - timedelta(days=1)).strftime("%Y-%m-%d")
    return now.strftime("%Y-%m-%d")


def _load_state(path: Path) -> dict:
    st = _read_json(path)
    if not isinstance(st, dict):
        st = {}
    night = _night_id()
    if st.get("night") != night:
        st = {"night": night, "attempts": 0, "history": []}
    st.setdefault("attempts", 0)
    st.setdefault("history", [])
    return st


def _record_eval(path: Path, outcome: str, decide: str = "", why: str = "",
                 attempts=None, max_attempts=None) -> dict:
    """★R353：**每一次运行都落一份状态**（哪怕根本不需要补跑）。

    为什么：页面角标「本夜已补跑 N 次 · 已修复成功 / 停止重试等人工」只能有**一个**数据源，
    而"无需补跑"恰恰是最常见的结局（10-16 那夜 23:35 那班就是「✓ 无需补跑」）—— 只在真补跑时
    才写状态，页面就永远看不到"本夜 0 次/还没评估"。`outcome` 是给页面用的**结论**（done / wait /
    repaired / pending / capped），`last_decide` 保留判定原文（done/skip/wait/retry）便于排错。
    """
    st = _load_state(path)
    if max_attempts is not None:
        st["max_attempts"] = int(max_attempts)
    else:
        st.setdefault("max_attempts", 0)
    if attempts is not None:
        st["attempts"] = int(attempts)
    st["outcome"] = str(outcome)
    st["last_decide"] = str(decide or outcome)
    st["last_why"] = str(why or "")
    st["last_ts"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _write_json(path, st)
    return st


# ── 判定 ────────────────────────────────────────────────────────────────────
def _lock_holder():
    """返回 (pid, since, source) 或 None。"""
    obj = _read_json(DAILY_LOCK)
    if not isinstance(obj, dict):
        return None
    pid = obj.get("pid")
    if not _pid_alive(pid):
        return None
    return (pid, obj.get("since") or obj.get("ts") or "?", obj.get("source") or "?")


def _incoherent(rec) -> str:
    """这份运行记录**可信**吗？返回 "" = 可信，否则返回不可信的原因。

    ★R352：`logs/pipeline_run_*.json` 与 `pipeline_run_latest.json` **不是只由真实运行写**——
      仓库里的合成探针（`validation/test_downloader_fixes_A.py` 的 A1-c「34 步全超时」注入）
      也会写同一批文件。实测 2026-10-16 22:14 / 22:23 / 22:45 / 22:49 四份记录都是
      `status=failed / failed=34 步 / duration_s=12.9`，却声称这些步骤「超时 >14400s」
      —— **与自身时长物理矛盾**，一眼可辨。
      补跑器若照这种记录决策，就会去"补"一个本来没失败的夜晚（或反过来漏补真失败）。
      判据三条（只认硬矛盾，不猜）：
        ① 理由串自报是探针（`reason` 含「探针」/`probe`）；
        ② 任何步骤名带探针前缀 `__`（本仓探针约定，如 `__test_timeout__`/`__r351_part__`）；
        ③ 某步骤自称「超时 >N s」而 N 大于整轮 `duration_s`（物理不可能）；
      没有 `duration_s` 的老记录不作判断（返回可信），保持向后兼容。
    """
    if not isinstance(rec, dict):
        return "不是 JSON 对象"
    reason = str(rec.get("reason") or "")
    if ("探针" in reason) or ("probe" in reason.lower()):
        return "理由自报探针：%s" % reason
    steps = []
    for k in ("failed_steps", "partial_steps", "soft_failed_steps", "skipped_steps"):
        steps += [str(x) for x in (rec.get(k) or [])]
    for s in steps:
        if s.startswith("__"):
            return "步骤名带探针前缀：%s" % s
    try:
        dur = float(rec.get("duration_s"))
    except Exception:
        return ""
    for s in steps:
        m = re.search(r"超时\s*>(\d+)", s)
        if m and float(m.group(1)) > dur + 1:
            return "自称「%s」而整轮只跑了 %.1fs（自相矛盾，判定为注入/探针记录）" % (s, dur)
    return ""


def _pick_credible(rec_path: Path, depth: int = 8):
    """取最新一份**可信**运行记录，返回 (rec, 用到的路径, 跳过的不可信记录说明列表)。

    最新那份若不可信（探针/注入），就往回找上一份（最多 `depth` 份），并把跳过原因交回
    调用方打印 —— 绝不静默吞掉证据。**只有**当 `rec_path` 就位于 `logs/`（生产路径）时
    才回溯；自测用的临时 `--record` 只看自己那一份，保证自测可复现。
    """
    cands = []
    p = Path(rec_path)
    cands.append(p)
    try:
        in_prod = p.parent.resolve() == LOG_DIR.resolve()
    except Exception:
        in_prod = False
    if in_prod:
        try:
            for f in sorted(LOG_DIR.glob("pipeline_run_*.json"), reverse=True):
                if f not in cands:
                    cands.append(f)
                if len(cands) >= depth:
                    break
        except Exception:
            pass
    skipped = []
    for f in cands:
        try:
            if not f.exists():
                continue
        except Exception:
            continue
        rec = _read_json(f)
        bad = _incoherent(rec)
        if bad:
            skipped.append("%s（%s）" % (f.name, bad))
            continue
        return rec, f, skipped
    return None, None, skipped


def judge(rec: dict | None) -> tuple[str, str]:
    """返回 (决定, 说明)。决定 ∈ {done, skip, wait, retry}。"""
    if not isinstance(rec, dict):
        return ("retry", "没有运行记录（%s 不存在）⇒ 视为从未完整成功" % DEFAULT_RECORD.name)

    status = str(rec.get("status") or "?").lower()
    failed = list(rec.get("failed_steps") or [])
    partial = list(rec.get("partial_steps") or [])
    # ★R352：日链把"派生缓存/看板步骤失败"记为 soft（不判整天失败），但它意味着**某一页没刷新**
    #   ⇒ 补跑器必须认它，否则"soft 失败"会静默到第二天。
    soft = list(rec.get("soft_failed_steps") or [])

    if status == "ok" and not failed and not partial and not soft:
        return ("done", "最近一轮已完整成功（%s，%ss）" % (rec.get("finished") or "?", rec.get("duration_s") or "?"))
    if status == "skipped":
        reason = str(rec.get("reason") or "")
        if "lock" in reason.lower():
            return ("wait", "最近一轮因锁冲突跳过（%s）⇒ 让位给下一班" % reason)
        return ("skip", "最近一轮是设计内跳过（%s）⇒ 无需补跑" % (reason or "周末/非交易日"))
    bits = []
    if failed:
        bits.append("失败 %d 步：%s" % (len(failed), "、".join(str(x) for x in failed)))
    if partial:
        bits.append("部分完成 %d 步：%s" % (len(partial), "、".join(str(x) for x in partial)))
    if soft:
        bits.append("soft 步骤未完成 %d 步：%s" % (len(soft), "、".join(str(x) for x in soft)))
    detail = "；".join(bits) or ("status=%s" % status)
    return ("retry", "最近一轮未完整成功（%s，%s）" % (rec.get("finished") or "?", detail))


def main() -> int:
    ap = argparse.ArgumentParser(description="日链未完整成功时自动再跑一遍（R352）")
    ap.add_argument("--record", default=str(DEFAULT_RECORD), help="运行记录 JSON（默认 logs/pipeline_run_latest.json）")
    ap.add_argument("--max-attempts", type=int, default=3, help="今夜最多补跑几次（默认 3）")
    ap.add_argument("--child-timeout", type=int, default=9000, help="交给 data/task_run.py 的子进程总超时秒（默认 9000）")
    ap.add_argument("--force", action="store_true", help="忽略「已完成/让位」判定，强制补跑一次")
    ap.add_argument("--no-resume", action="store_true",
                    help="★R730：退回旧的「整链重跑」（默认带 --resume 只补未完成步骤；排障用）")
    ap.add_argument("--dry-run", action="store_true", help="只判定并打印，不真的补跑")
    ap.add_argument("--state", default=str(STATE), help="补跑计数器 JSON（默认 logs/daily_retry_state.json；自测用）")
    args = ap.parse_args()
    state_path = Path(args.state)          # ★R353：提前绑定，好让"无需补跑"的每一条出口也落状态

    rec_path = Path(args.record)
    if not rec_path.is_absolute():
        rec_path = BASE / rec_path
    # ★R352：只看**可信**记录（探针/注入写下的合成失败必须跳过，见 _incoherent）
    rec, rec_used, skipped = _pick_credible(rec_path)
    for s in skipped:
        log("⤼ 跳过不可信运行记录：%s" % s)
    if rec_used is not None and Path(rec_used) != rec_path:
        log("（判定依据改为上一份可信记录：%s）" % Path(rec_used).name)
    decide, why = judge(rec)
    log("判定：%s —— %s" % (decide, why))

    if not args.force:
        if decide == "done":
            log("✓ 无需补跑，退出 0")
            _record_eval(state_path, "done", decide, why, max_attempts=args.max_attempts)
            return 0
        if decide == "skip":
            log("✓ 设计内跳过（周末/非交易日），退出 0")
            _record_eval(state_path, "done", decide, why, max_attempts=args.max_attempts)
            return 0
        if decide == "wait":
            holder = _lock_holder()
            log("✓ 让位：%s" % (("日链正在运行 pid=%s since=%s source=%s" % holder) if holder else why))
            _record_eval(state_path, "wait", decide, why, max_attempts=args.max_attempts)
            return 0
    else:
        log("（--force：忽略 done/skip/wait 判定）")

    holder = _lock_holder()
    if holder:
        log("✓ 让位：日链正在运行 pid=%s since=%s source=%s" % holder)
        _record_eval(state_path, "wait", "wait", "日链正在运行", max_attempts=args.max_attempts)
        return 0

    st = _load_state(state_path)
    attempts = int(st.get("attempts") or 0)
    if attempts >= args.max_attempts:
        log("✗ 今夜已补跑 %d 次（上限 %d）仍未完整成功 ⇒ 停止重试，等人工。"
            "历史：%s" % (attempts, args.max_attempts, st.get("history") or []))
        log("  查看：logs/pipeline_run_latest.json 与 logs/daily_pipeline_<日期>.log")
        _record_eval(state_path, "capped", "retry",
                     "已补跑 %d 次仍不完整" % attempts, attempts=attempts,
                     max_attempts=args.max_attempts)
        return 1

    cmd = [
        PY, str(BASE / "data" / "task_run.py"),
        "--task", TASK,
        "--script", SCRIPT,
        "--source", "retry",
        "--timeout", str(int(args.child_timeout)),
    ]
    # ★R730：默认断点续跑（只补未完成步骤）；`--no-resume` 才整链重跑。
    if not args.no_resume:
        cmd += ["--", "--resume"]
    log("开始补跑（第 %d/%d 次%s）：%s"
        % (attempts + 1, args.max_attempts,
           "，断点续跑" if not args.no_resume else "，整链重跑", " ".join(cmd)))
    if args.dry_run:
        log("（--dry-run：不执行）")
        _record_eval(state_path, "pending", "retry", "dry-run 未执行补跑",
                     attempts=attempts, max_attempts=args.max_attempts)
        return 0

    attempts += 1
    st["attempts"] = attempts
    st["last_start"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _write_json(state_path, st)   # ★R352：写 --state 指定的那一份（自测不该动生产计数器）

    t0 = time.time()
    try:
        proc = subprocess.run(cmd, cwd=str(BASE), capture_output=True, text=True,
                              encoding="utf-8", errors="replace")
        rc = proc.returncode
        tail = (proc.stdout or "").strip().splitlines()[-4:]
        err = (proc.stderr or "").strip().splitlines()[-3:]
    except Exception as exc:
        rc = -1
        tail, err = [], ["%s: %s" % (type(exc).__name__, exc)]
    dur = round(time.time() - t0, 1)
    for line in tail:
        log("  │ %s" % line)
    for line in err:
        log("  ⚠ %s" % line)
    log("补跑结束：rc=%s dur=%.1fs" % (rc, dur))

    new_rec, _new_used, _skipped2 = _pick_credible(rec_path)
    for _s in _skipped2:
        log("⤼ 跳过不可信运行记录：%s" % _s)
    decide2, why2 = judge(new_rec)
    st["history"] = (list(st.get("history") or []) + [
        {"at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "rc": rc, "dur_s": dur,
         "decide": decide2, "detail": why2}
    ])[-10:]
    st["last_end"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _write_json(state_path, st)

    if decide2 in ("done", "skip"):
        log("✓ 本轮补跑后已完整成功（%s，%ss）" % (new_rec.get("finished") if isinstance(new_rec, dict) else "?",
                                                  new_rec.get("duration_s") if isinstance(new_rec, dict) else "?"))
        _record_eval(state_path, "repaired", decide2,
                     "补跑后已完整成功", attempts=attempts, max_attempts=args.max_attempts)
        return 0
    if attempts < args.max_attempts:
        log("◐ 本轮补跑后仍未完整成功：%s" % why2)
        log("  下一班（60 分钟后）会再试（今夜还剩 %d 次）" % (args.max_attempts - attempts))
        _record_eval(state_path, "pending", decide2, why2,
                     attempts=attempts, max_attempts=args.max_attempts)
    else:
        log("✗ 本轮补跑后仍未完整成功，且已达上限 %d 次 ⇒ 停止重试，等人工：%s" % (args.max_attempts, why2))
        _record_eval(state_path, "capped", decide2, why2,
                     attempts=attempts, max_attempts=args.max_attempts)
    return 1


if __name__ == "__main__":
    sys.exit(main())
