# -*- coding: utf-8 -*-
r"""validation/test_task_health.py — ★R453 建 / ★R660 重写：任务健康的**合并判据**

历史与两处更正
--------------
· R453（原版）：只读 `schtasks` 的 `Last Result`，把「非 0/267009/267011」一律算**真错误**。
· R658：受控实验（探针任务 1 秒内两次 `/run`）证明 `0x800710E0` = **这次启动请求被拒**
  （实例仍在跑 / 重复触发），不是权限不足、也不是任务失败 ⇒ 增加第三态 `refused`。
· ★R660（本轮）：**判据收敛**。原版还有两个盲点，且与任务页说的不是同一件事：
    ① 页面「最近一次」读**台账**（`logs/task_runs.jsonl`），本组读 **schtasks** ⇒
       同一任务页面「成功（rc=0）· 手动」、守卫「真错误」；
    ② R658-P14 实测：一次 `install_tasks --install` 会把全表 `Last Result` 重置为 267011
       ⇒ 只看 schtasks 时，**重装后全绿**（假绿），而台账里躺着真失败。
  ⇒ 结果：判据搬到 `data/task_verdict.py`（台账管"跑没跑成"，schtasks 管"调度层有没有交出去"），
    本组只做**判定与披露**，不再自己维护第二套规则。

判据（全部落在 `data.task_verdict.merge` 的纯函数上，A 组逐条反证）
------------------------------------------------------------------
  · 台账有新鲜记录（≤ `FRESH_H`）⇒ **以台账为准**：rc=0 → healthy；rc=6 → partial；
    中断码 → interrupted；其它非 0 → **failed**（★这一支是原版完全看不见的）
  · 台账无记录/过期 ⇒ 回落 schtasks：被拒 → refused；运行中 → running；
    从未启动 → never；0 → healthy；其它非 0 → failed
  · `ALLOW` 只能挂账 **failed**，必须写理由（≥12 字），★自缩（恢复了就删）
  · refused / never / partial / interrupted / running **一律出声**（不判红，但不许静默）
"""
import sys
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

FRESH_H = 24.0
# 任务名 → 理由（★只挂账"已定性的失败"；恢复后必须删，否则 B3 红）
ALLOW = {
    "LWQuant-DatasourceUpdate": "09:26/12:01 两轮均 69/72 域完成（3 域未完成、非崩溃）；22:15 定时轮重跑观察",
}

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== R660 组：任务健康（台账 ∪ 调度层 合并判据）==")
try:
    from data import task_verdict as TV
except Exception as _e:                                            # noqa: BLE001
    check("载入 data/task_verdict.py", False, repr(_e))
    print("\nPASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
    sys.exit(1)

_NAMES = ["A"]
print("-- A 反证（合并规则逐条有判别力）--")


def _one(name, sched=None, ledger=None, running=(), interrupts=(-1073741510,)):
    return TV.merge([name], {name: sched} if sched else {}, {name: ledger} if ledger else {},
                    interrupts=interrupts, running=running)[name]["state"]


_NOW = None
# ★2026-11-27：原夹具硬编码 _TS_FRESH，跨过 24h staleness 后 A1/A2 会假红；
#   改为「相对现在 1 小时前」，日期无关。
_TS_FRESH = (datetime.now() - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")
check("A1 台账 rc=0（新鲜）压过「schtasks 被拒」⇒ healthy（★这就是 R659-P12 的现场）",
      _one("A", {"result": "-2147020576"},
           {"ts": _TS_FRESH, "rc": 0, "source": "manual"}) == "healthy")
check("A2 ★反证：台账 rc≠0（新鲜）压过「schtasks=0」⇒ failed（原版看不见这一支）",
      _one("A", {"result": "0"}, {"ts": _TS_FRESH, "rc": 1, "source": "scheduled"}) == "failed")
check("A3 无台账 + schtasks 被拒 ⇒ refused（不是 failed）",
      _one("A", {"result": "-2147020576"}) == "refused")
check("A4 无台账 + 267011 ⇒ never", _one("A", {"result": "267011"}) == "never")
check("A5 台账 rc=6 ⇒ partial（设计内部分完成，不判 failed）",
      _one("A", ledger={"ts": _TS_FRESH, "rc": 6, "source": "scheduled"}) == "partial")
check("A6 台账中断码 ⇒ interrupted（不是 failed）",
      _one("A", ledger={"ts": _TS_FRESH, "rc": -1073741510, "source": "scheduled"}) == "interrupted")
check("A7 ★反证：台账记录**过期**（>24h）不压 schtasks ⇒ 回落（0 ⇒ healthy / 真错误 ⇒ failed）",
      _one("A", {"result": "0"}, {"ts": "2026-01-01 00:00:00", "rc": 1, "source": "manual"}) == "healthy"
      and _one("A", {"result": "4"}, {"ts": "2026-01-01 00:00:00", "rc": 0, "source": "manual"}) == "failed")
check("A8 无台账 + 单飞锁在跑 ⇒ running（不是 never）",
      _one("A", {"result": "267011"}, running=("A",)) == "running")

print("-- B 实测 --")
try:
    from data import sched_tasks as _st
    _vm = TV.verdicts(fresh_h=FRESH_H)
    _counts = TV.summarise(_vm)
    _reg = list(_st.task_names())
    _ok = True
except Exception as e:                                            # noqa: BLE001
    _vm, _counts, _reg, _ok, _why = {}, {}, [], False, "%s: %s" % (type(e).__name__, str(e)[:60])

if not _vm:
    print("  [SKIP] 取不到判定（schtasks/台账都不可用）：%s" % _why[:80])
else:
    _failed = {n: v for n, v in _vm.items() if v["state"] == "failed"}
    _bad = {n: v for n, v in _failed.items() if n not in ALLOW}
    _stale = [n for n in ALLOW if n not in _failed]
    check("B1 没有任务处于 failed（台账优先；ALLOW 可挂账）", not _bad,
          "任务 %d｜failed %d %s｜已挂账 %d" % (len(_vm), len(_bad), sorted(_bad)[:3], len(ALLOW)))
    check("B2 ALLOW 每条都有理由（≥12 字）", all(len(w) >= 12 for w in ALLOW.values()),
          "太短：%s" % [k for k, w in ALLOW.items() if len(w) < 12])
    check("B3 已恢复的任务必须从 ALLOW 移除（自缩）", not _stale,
          "仍挂账：%s" % (_stale if _stale else "无"))
    check("B4 ★反证：判定覆盖全部登记任务（取不到就报 unknown，不能少算一个人）",
          set(_vm) == set(_reg), "判定 %d / 登记 %d" % (len(_vm), len(_reg)))
    _soft = {n: v for n, v in _vm.items()
             if v["state"] in ("refused", "never", "partial", "interrupted", "running", "unknown")}
    print("  \u2139\ufe0f 非 healthy 明细（出声，不判红）：")
    for n, v in sorted(_soft.items()):
        print("     · %-30s %-12s %s" % (n, v["state"], v["why"]))
    check("B5 ★出声：非 healthy 任务必须逐条列出原因（理由不得为空/占位）",
          all(len(str(v.get("why") or "")) > 5 for v in _soft.values()),
          "非 healthy %d 个｜状态分布 %s" % (len(_soft), _counts))

    # ★R689：**`schtasks` 的 267011 不得单独把任务判成失败**。
    #   实测反证：`LWQuant-DailyPipeline` 的 `sched_rc=267011 / sched_last=''`，而它今晚跑了两次
    #   （20:05 那轮 + 23:35 补跑，台账 rc=0），合并判据给出的状态是 **healthy**（`why` 指向台账）。
    #   ⇒ 凡状态为 failed 的任务，**必须有台账里的失败记录**；否则就是"只凭计划任务结果码定罪"，
    #   等于把 R658 起因「0x800710E0 / 267011 被误读」而做的判据收敛又退回去。
    _failed = {n: v for n, v in _vm.items() if v["state"] == "failed"}
    _no_ledger = [n for n, v in _failed.items()
                  if not str(v.get("ledger_ts") or "").strip() or v.get("ledger_rc") is None]
    check("B6 ★failed 必须有台账失败记录（`schtasks` 结果码不得单独定罪）",
          not _no_ledger,
          "failed %d 个｜无台账者 %s" % (len(_failed), _no_ledger if _no_ledger else "无"))

    # ★R690：**计划任务被重建 ⇒ 267011 不是"从未运行"**。
    #   实测 2026-11-26 全部任务定义文件 mtime = 21:57:36~21:58:14，而 DailyPipeline 20:05 跑过。
    #   ⇒ 一旦检出"重建过"，凡 state=never 的判定都必须在 why 里写清「历史已重置」。
    _reset_any = any(bool(v.get("history_reset")) for v in _vm.values())
    _never = {n: v for n, v in _vm.items() if v.get("state") == "never"}
    _no_note = [n for n, v in _never.items() if _reset_any and "重建" not in str(v.get("why") or "")]
    check("B7 ★计划任务被重建过时，never 的判定必须写明「历史已重置」（267011 ≠ 从没跑过）",
          not _no_note,
          "重建=%s ｜ never %d 个｜缺说明 %s" % (_reset_any, len(_never), _no_note if _no_note else "无"))

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
for f in FAILS:
    print("   XX " + f)
sys.exit(1 if FAILS else 0)
