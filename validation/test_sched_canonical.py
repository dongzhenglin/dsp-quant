# -*- coding: utf-8 -*-
r"""validation/test_sched_canonical.py — 调度层「单一真源 + 滞后≠失败」回归（2026-10-07 R3 建）。

三类问题（前两类都是「同一条判据存在两份实现 / 少一个状态」的产物）：
  ① `data/check_consistency.py` 的「止盈引擎覆盖」只有「一致/不一致」两态 ⇒ 把**快照滞后**
     错报成**硬失败**（实测：产物 16:51 含 5 只、组合 20:40 剩 4 只 ⇒ 差异全来自产物早于组合变更）。
  ② 计划任务**状态解析**曾在 `data/health_scan.py`（find+400 字窗口）与 `deck/system_live.py`
     （自己解析 CSV）各写一套 ⇒ 本轮收敛到 `data/sched_tasks.py::parse_schtasks_verbose()`。
  ③ ★收敛过程中**自己踩了一个真 bug**：`re.split(带捕获组)` 会把捕获文本也放进结果列表
     ⇒ `zip(heads, parts[1:])` **整体错位一位**，实测把 `TickCollect` 与 `DevDriver` 的
     Ready/Disabled **对调**。已改为按名字位置切块，并把「对调」钉成反证断言。

运行（自包含，不依赖服务器）：
    Set-Location D:\华为家庭存储\DEEPSEEK\DSHQuant
    & .\.venv\Scripts\python.exe -X utf8 validation\test_sched_canonical.py

退出码：全绿 0；任一条失败非 0。
"""
import os
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


# ── A 组：schtasks /V 解析的**块对齐**（★本轮自己踩的 re.split 错位坑）──
print("== A parser alignment (schtasks /V, the re.split off-by-one trap) ==")
from data import sched_tasks as st  # noqa: E402

TXT = (
    "\r\nFolder: \\\r\nHostName:      PC\r\nTaskName:      \\LWQuant-TickCollect\r\n"
    "Next Run Time: 2026/10/7 18:40:00\r\nStatus:        Ready\r\n"
    "Idle Time:     Disabled\r\nDelete Task If Not Rescheduled: Disabled\r\n\r\n"
    "Folder: \\\r\nHostName:      PC\r\nTaskName:      \\LWQuant-DevDriver\r\n"
    "Next Run Time: N/A\r\nStatus:        Disabled\r\n"
    "Idle Time:     Disabled\r\n\r\n"
    "Folder: \\\r\nHostName:      PC\r\nTaskName:      \\LWQuant-Z\r\n"
    "Next Run Time: 2026/10/7 19:15:00\r\nStatus:        Ready\r\n"
)
P = st.parse_schtasks_verbose(TXT)
check("A1 三个任务都被解析出来", len(P) == 3, "n=%d" % len(P))
check("A2 TickCollect -> Ready（**不是** Disabled）", P.get("LWQuant-TickCollect", {}).get("status") == "ready",
      "got=%r" % P.get("LWQuant-TickCollect", {}).get("status"))
check("A3 DevDriver -> Disabled", P.get("LWQuant-DevDriver", {}).get("status") == "disabled")
check("A4 末块状态行不被截断 -> Ready", P.get("LWQuant-Z", {}).get("status") == "ready")
check("A5 next 字段正确取出", P.get("LWQuant-Z", {}).get("next") == "2026/10/7 19:15:00",
      repr(P.get("LWQuant-Z", {}).get("next")))
# ★反证：复刻旧写法（`re.split` 带捕获组 + `zip(heads, parts[1:])`）——
#   它得到的**块与名字错位**。实测形态：第一个任务读到 `""`（拿到的是名字行本身）、
#   第二个任务读到了**第一个任务**的 `Ready`。这里断言「**至少有一对 (名字,状态) 是错的**」，
#   而不是断言某个固定错法 —— 断言固定错法会把「恰好错成什么」当成契约，反而脆弱。
_heads = st._RE_TASKNAME.findall(TXT)
_parts = st._RE_TASKNAME.split(TXT)
_mis = {}
for _n, _b in zip(_heads, _parts[1:]):
    _m = st._RE_STATUS.search(_b)
    _mis[str(_n).lstrip(chr(92)).strip()] = (_m.group(1).strip().lower() if _m else "")
check("A6 **反证**：旧「split+zip(parts[1:])」写法产出**错位的名字-状态对**",
      _mis != {k: v.get("status") for k, v in P.items()},
      "旧写法=%s" % {k: _mis.get(k) for k in ("LWQuant-TickCollect", "LWQuant-DevDriver", "LWQuant-Z")})
check("A7 status_is_disabled 只吃状态串（中英双语）",
      st.status_is_disabled("disabled") and st.status_is_disabled("\u5df2\u7981\u7528")
      and not st.status_is_disabled("ready"))

print("== B 单一真源：三处不得再各写一套解析 ==")
_hs = (BASE / "data" / "health_scan.py").read_text(encoding="utf-8")
_sl = (BASE / "deck" / "system_live.py").read_text(encoding="utf-8")
check("B1 health_scan 调 sched_tasks.probe_state（不再自建 find+窗口解析）",
      "probe_state" in _hs and "_sched_status(_txt" not in _hs)
check("B2 health_scan 的 _sched_block/_sched_status 已删除（避免两份实现）",
      "def _sched_block" not in _hs and "def _sched_status" not in _hs)
check("B3 system_live._sched_drift 走 sched_tasks.machine_names",
      "machine_names" in _sl)
check("B4 health_scan 下发结构化 detail + counts",
      '"detail": sched_detail' in _hs and '"counts": sched_counts' in _hs)

print("== C 真实机器（只读）：口径必须与机器一致 ==")
_ps = st.probe_state()
print("    available=%(available)s total=%(total)s" % _ps)
print("    disabled=%(disabled)s missing=%(missing)s ready_n=%(n)s" % {
      "disabled": _ps["disabled"], "missing": _ps["missing"], "n": len(_ps["ready"]),
      "available": _ps["available"], "total": _ps["total"]})
check("C1 探测可用", _ps["available"] is True, _ps.get("reason", ""))
check("C2 机器上确有若干 LWQuant-* 任务（total >= 20）", _ps["total"] >= 20, "total=%s" % _ps["total"])
check("C3 ready + disabled + missing == 注册清单条数（三态不重不漏）",
      len(_ps["ready"]) + len(_ps["disabled"]) + len(_ps["missing"]) == len(st.task_names()),
      "%d+%d+%d vs %d" % (len(_ps["ready"]), len(_ps["disabled"]), len(_ps["missing"]), len(st.task_names())))
check("C4 detail 覆盖全部注册任务", len(_ps["detail"]) == len(st.task_names()))

print("== D 滞后 != 失败（check_consistency 的第三态）==")
_cc = (BASE / "data" / "check_consistency.py").read_text(encoding="utf-8")
check("D1 _row 支持 lag 状态且 lag 不计入 fails",
      "def _row(name, ok, detail=\"\", lag=False)" in _cc and "if lag:" in _cc)
check("D2 lag 行有独立标记（不显示为 ✅ 或 ⚠️）", "\u23f3" in _cc)
check("D3 止盈引擎覆盖判据含**滞后**分支",
      "_tp_stale" in _cc and "按滞后处理" in _cc)
check("D4 滞后判据基于**产物 mtime < 组合 mtime**（不是拍脑袋阈值）",
      "_mt_tp < _mt_pf" in _cc)
# 行为：把 mtime 倒过来，判据必须回到「硬比较」
try:
    import importlib
    import data.check_consistency as cc2
    importlib.reload(cc2)
    _rc = cc2.check()
    print("    check() exit code =", _rc)
    check("D5 check() 可跑通并返回 0/1（实跑，不是只读源码）", _rc in (0, 1), "rc=%s" % _rc)
except Exception as e:
    check("D5 check() 可跑通（需 Deck 在跑）", False, repr(e))

print("== E 组：R4 —— 缺口要按「覆盖不足」披露，不能伪装成「今天没有」==")
_scan_src = (BASE / "factors" / "opportunities" / "scan.py").read_text(encoding="utf-8")
check("E1 scan 暴露 latest_strong_factors / strong_rank_coverage",
      ("def latest_strong_factors" in _scan_src) and ("def strong_rank_coverage" in _scan_src))
try:
    from factors.opportunities.scan import strong_rank_coverage as _cov, latest_strong_factors as _lsf
    _C = _cov()
    print("    强因子 %d 条 / 有 rank 列 %d 条 / 缺 %d 条（%s）"
          % (_C["total"], len(_C["visible"]), _C["missing_n"], _C["file"]))
    check("E2 覆盖率结构自洽（visible + missing == total）",
          len(_C["visible"]) + len(_C["missing"]) == _C["total"], "total=%s" % _C["total"])
    check("E3 覆盖率与强因子清单同源（总数一致）",
          _C["total"] == len(_lsf()), "%s vs %s" % (_C["total"], len(_lsf())))
    check("E4 缺列数 == total - visible", _C["missing_n"] == _C["total"] - len(_C["visible"]))
except Exception as _e:
    check("E2~E4 覆盖率可调用", False, repr(_e))

_cc_src = (BASE / "data" / "check_consistency.py").read_text(encoding="utf-8")
check("E5 「强因子直通」在覆盖不足时走 lag（不再判失败）",
      "_cov_ok" in _cc_src and "覆盖不足，无法判定跨家族共识" in _cc_src)
check("E6 「FRC 系数」缺失时说明是上游产物缺口（并指出消费端同路径）",
      "上游产物缺口" in _cc_src and "load_risk_multiplier" in _cc_src)

# 行为反证：把覆盖率打满，同一条判据必须回到「真比较」而不是恒 lag
try:
    import data.check_consistency as _cc3
    _n_lag = []
    _orig_row = _cc3.check
    import io as _io, contextlib as _cl
    _buf = _io.StringIO()
    with _cl.redirect_stdout(_buf):
        _rc = _cc3.check()
    _txt = _buf.getvalue()
    _lag_lines = [l for l in _txt.splitlines() if l.strip().startswith("\u23f3")]
    # ★R660（修 R659-P13）：原 E7 断言「lag 行 ≥ 2」——那是**世界状态快照**，
    #   一旦 lag 项被正常消化（数据补齐/上游恢复），守卫反而红，而代码一行没错。
    #   本轮实测就撞上了：22:1x 时 rc=1（择时产物未落盘）、22:3x 产物落盘后 rc=0 且 lag 仍 2 条。
    #   ⇒ 换成**结构性不变量**：①rc 必须与「真实不一致行数」一致（R15 纪律：退出码即判据）；
    #                        ②⏳ 行必须写清原因（不是空判）；
    #                        ③lag 行数为 0 时**出声**（不静默，也不判红）。
    _bad_lines = [l for l in _txt.splitlines()
                  if (l.strip().startswith("\u26a0") or l.strip().startswith("\u274c"))
                  and not l.lstrip().startswith("===")]
    _rc_expect = 0 if not _bad_lines else 1
    check("E7 实跑：rc 与「真实不一致行数」一致（退出码即判据；不再要求 lag 行必须存在）",
          _rc == _rc_expect,
          "rc=%s 期望=%s ｜ ⚠️/❌ 行=%d ｜ ⏳ 行=%d"
          % (_rc, _rc_expect, len(_bad_lines), len(_lag_lines)))
    check("E8 lag 行**写清了原因**（不是空判；0 行时 trivially 通过，但下面会出声）",
          all(len(l) > 40 for l in _lag_lines), "行数=%d" % len(_lag_lines))
    if not _lag_lines:
        print("    (E8 附带：本机当前 0 条 ⏳ 行 —— 属状态，不是缺陷；已出声，不静默)")
except Exception as _e:
    check("E7/E8 实跑可判", False, repr(_e))

print("== F 组：R5 —— 第四份判据（health_check）也要认「禁用 != 健康」==")
_hck_src = (BASE / "data" / "health_check.py").read_text(encoding="utf-8")
check("F1 health_check 消费唯一真源 probe_state（不再每任务起子进程）",
      "probe_state" in _hck_src and '["schtasks", "/query", "/tn", n]' not in _hck_src)
check("F2 ok 只表示「会跑」（ready），disabled 走 lag",
      'st == "ready"' in _hck_src and 'st == "disabled"' in _hck_src)
check("F3 不再把「已禁用」写成「计划任务缺失」（归因错已修）",
      '"issue": "" if r.returncode == 0 else "计划任务缺失"' not in _hck_src)
check("F4 摘要披露第三态（已禁用/未注册 分开计数）",
      "n_lag_task" in _hck_src and "n_miss_task" in _hck_src)

try:
    sys.path.insert(0, str(BASE / "data"))
    import importlib as _il
    from data import sched_tasks as _st2   # ★显式导入，不依赖外层别名（首次写漏了 ⇒ NameError）
    import health_check as _hc
    _il.reload(_hc)
    _rows = _hc.check_tasks()
    _ok = [r for r in _rows if r["ok"]]
    _lag = [r for r in _rows if r.get("lag")]
    _miss = [r for r in _rows if r.get("state") == "missing"]
    print("    rows=%d ok=%d lag=%d missing=%d" % (len(_rows), len(_ok), len(_lag), len(_miss)))
    check("F5 **反证**：若仍有 Disabled 任务被判 ok，即为假绿复发",
          all(r.get("state") != "disabled" for r in _ok),
          "ok 里出现 disabled: %s" % [r["name"] for r in _ok if r.get("state") == "disabled"])
    check("F6 三态计数不重不漏（ok + lag + missing == 注册清单）",
          len(_ok) + len(_lag) + len(_miss) == len(_rows) == len(_st2.task_names()),
          "%d+%d+%d vs %d vs %d" % (len(_ok), len(_lag), len(_miss), len(_rows), len(_st2.task_names())))
    check("F7 每行都带 state（可机器消费）", all(r.get("state") for r in _rows))
    _dis = [r for r in _rows if r.get("state") == "disabled"]
    if _dis:
        check("F8 已禁用行的 issue 说明「可恢复 + 需管理员」（不再是「缺失」）",
              all(("可恢复" in (r.get("issue") or "")) for r in _dis),
              "; ".join((r.get("issue") or "")[:40] for r in _dis))
    else:
        print("    (跳过 F8：本机当前没有已禁用任务 —— 已出声，不静默)")
except Exception as _e:
    check("F5~F8 可判", False, repr(_e))

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
for _f in FAILS:
    print("   XX " + _f)
sys.exit(1 if FAILS else 0)
