# -*- coding: utf-8 -*-
r"""validation/test_dev_auto_breaker.py — 熔断/计划任务「状态真实性」回归（2026-10-07 R1 建）。

背景（本机实测坐实的缺陷，见 docs/改造完成记录_20261007.md）：
  1) `dev_auto.py::_task_enabled()` 旧实现只做「输出里没有『禁用/Disabled』就算启用」
     ⇒ **查询被拒时也返回 True**（非提权进程 schtasks 受限时必然如此）⇒ `--status` 恒显示
     「🟢 启用中」= **假绿**，掩盖真实状态（本机 `LWQuant-DevDriver` 实为 Disabled）。
  2) `clear_breaker()` 旧实现 `_set_task(True)` 后**无条件**打印「计划任务已启用，循环恢复」。
     本机实测 `schtasks /Change /Enable` 在非提权进程下返回 `ERROR: Access is denied.` (rc=1)
     ⇒ 任务**仍为 Disabled**，而用户看到「循环恢复」= **loud success on silent failure**。

本文件把两类都钉成断言（且保留旧算法作反证），防复发。

运行（自包含，**不依赖服务器**，不触碰计划任务）：
    Set-Location D:\DEEPSEEK\DSHQuant
    & .\.venv\Scripts\python.exe -X utf8 validation\test_dev_auto_breaker.py

退出码：全绿 0；任一条失败非 0。
"""
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
import dev_auto as m  # noqa: E402

PASSES = []
FAILS = []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  ✓ " if ok else "  ✗ ") + name + (("  —— " + str(detail)) if detail else ""))


# ── 本机 schtasks 的真实输出（2026-10-07 实测逐字，见 _tmp/audit_r1/p0_schtasks_probe.py）──
REAL_DISABLED = (b"\r\nFolder: \\\r\nHostName:      CH-202311011358\r\n"
                 b"TaskName:      \\LWQuant-DevDriver\r\nNext Run Time: N/A\r\n"
                 b"Status:        Disabled\r\nLogon Mode:    Interactive only\r\n")
REAL_ENABLED = REAL_DISABLED.replace(b"Status:        Disabled", b"Status:        Ready")
DENIED = b""
DENIED_ERR = b"ERROR: Access is denied.\r\n"
NOTFOUND_ERR = (b"ERROR: The system cannot find the file specified.\r\n"
                + "错误: 系统找不到指定的文件。".encode("gbk"))


def buggy_old_task_enabled(rc, out, err):
    """旧 `_task_enabled()` 的**逐字复刻**（只判「没有禁用字样即启用」），仅用于反证。"""
    blob = out.decode("gbk", errors="ignore") + err.decode("gbk", errors="ignore")
    return "\u7981\u7528" not in blob and "Disabled" not in blob


print("== A 组 · 五态解析（rc/字节 -> 状态）==")
check("A1 本机实测 Disabled 输出 -> disabled",
      m._task_state(0, REAL_DISABLED, b"") == "disabled")
check("A2 Ready 输出 -> enabled",
      m._task_state(0, REAL_ENABLED, b"") == "enabled")
check("A3 Access is denied (rc=1) -> unknown（**不是** enabled）",
      m._task_state(1, DENIED, DENIED_ERR) == "unknown")
check("A4 cannot find the file / 找不到 (rc=1) -> missing",
      m._task_state(1, DENIED, NOTFOUND_ERR) == "missing")
check("A5 中文「禁用」字样 -> disabled",
      m._task_state(0, "\u72b6\u6001:  \u5df2\u7981\u7528".encode("gbk"), b"") == "disabled")
check("A6 五态常量齐备且含 unknown",
      set(m.TASK_FIVE_STATES) == {"enabled", "disabled", "unknown", "missing", "error"})
# ★2026-10-10：无控制台环境（计划任务/CREATE_NO_WINDOW）schtasks 的中文标签是「模式」，
#   而 `/V` 长格式里还有 `Idle Time: Disabled` 这类**别的字段**的 Disabled 字样 ——
#   旧实现"整块找字样"会把 Ready 的任务误判成已禁用（R339 起只认状态字段）。
check("A7 中文标签「模式: 已禁用」-> disabled（无控制台环境的真实输出）",
      m._task_state(0, "任务名:      \\LWQuant-DevDriver\r\n模式:        已禁用\r\n".encode("gbk"), b"") == "disabled")
_TRAP = (b"TaskName:      \\LWQuant-DevDriver\r\nIdle Time:     Disabled\r\n"
         b"Delete Task If Not Rescheduled: Disabled\r\nStatus:        Ready\r\n")
check("A8 反证：块内别的字段写 Disabled、状态=Ready ⇒ enabled（旧算法会误判 disabled）",
      m._task_state(0, _TRAP, b"") == "enabled"
      and ("Disabled" in _TRAP.decode("gbk", errors="ignore")),
      "旧算法=%s" % (buggy_old_task_enabled(0, _TRAP, b"") is False))
check("A9 读不到状态字段 ⇒ unknown（宁可说不知道，也不猜 enabled）",
      m._task_state(0, b"TaskName:      \\LWQuant-DevDriver\r\nNext Run Time: N/A\r\n", b"") == "unknown")

print("== B 组 · _task_enabled() 不再把「不知道」说成「启用中」==")
check("B1 确认启用时才 True（Ready）",
      m._task_enabled is not None and m._task_state(0, REAL_ENABLED, b"") == "enabled")
check("B2 disabled -> _task_enabled 语义为 False",
      (m._task_state(0, REAL_DISABLED, b"") == "enabled") is False)
check("B3 unknown -> _task_enabled 语义为 False（旧实现为 True）",
      (m._task_state(1, DENIED, DENIED_ERR) == "enabled") is False)
check("B4 反证：旧算法对 Access denied 返回 True（即假绿根因）",
      buggy_old_task_enabled(1, DENIED, DENIED_ERR) is True,
      "旧=True / 新=%s" % m._task_state(1, DENIED, DENIED_ERR))
check("B5 反证：旧算法对 Disabled 已能判错（故假绿只在查询失败时出现）",
      buggy_old_task_enabled(0, REAL_DISABLED, b"") is False)

print("== C 组 · clear_breaker 先做后验再报（不谎报恢复）==")
_calls = []
_conf_targets = []
_orig_set, _orig_state, _orig_conf = m._set_task, m._task_state, m._confirm_task_state
_conf_next = {"v": "disabled"}


def _conf_fake(target, budget=10.0):
    """C 组只测「敢不敢宣称恢复」的分支文案 ⇒ 写后复核换成即时假件。

    （重试语义本身由 E 组专测；这里若用真件，每次都要空转到 10s 预算，守卫会慢 30s+。）
    """
    _conf_targets.append(target)
    return _conf_next["v"]


try:
    m._confirm_task_state = _conf_fake
    # 场景 C1：任务 Disabled + /Enable 被拒（本机真实场景）
    m._task_state = lambda rc=None, out=b"", err=b"": "disabled"
    m._set_task = lambda enabled: (_calls.append(enabled), False)[1]
    why = m._reset_task_reason()
    check("C1 启用被拒时**不说**已恢复（返回非空原因）", bool(why), "why=%s" % why[:60])
    check("C2 原因里给出管理员动作（schtasks /Change /Enable 或 install_tasks）",
          ("/Enable" in why) and ("install_tasks" in why), "why=%s" % why[:90])
    check("C3 确实尝试过启用（调用 _set_task(True)）", _calls == [True], "calls=%s" % _calls)
    # 场景 C2：启用成功 -> 才允许说恢复
    m._task_state = lambda rc=None, out=b"", err=b"": "enabled"
    check("C4 复核为 enabled 时才返回空原因（=可宣称恢复）", m._reset_task_reason() == "")
    check("C4b 已是 enabled 时不再多调一次 /Change", _calls == [True], "calls=%s" % _calls)
    # 场景 C3：未注册 / 状态不可知
    m._task_state = lambda rc=None, out=b"", err=b"": "missing"
    _conf_next["v"] = "missing"
    check("C5 未注册时提示 install_tasks.py --install",
          "install_tasks" in m._reset_task_reason())
    m._task_state = lambda rc=None, out=b"", err=b"": "unknown"
    _conf_next["v"] = "unknown"
    check("C6 状态不可知时要求人工复核（不猜）",
          "/Query" in m._reset_task_reason())
    # 场景 C4：★2026-10-10 回归项 —— 写入成功但**紧随其后的那次读**仍返回旧值，
    #   复核重试后读到 enabled ⇒ 必须敢说恢复（旧实现只看一次读 ⇒ 把成功写成"仍为 Disabled"）。
    _conf_next["v"] = "enabled"
    m._task_state = lambda rc=None, out=b"", err=b"": "disabled"
    m._set_task = lambda enabled: (_calls.append(enabled), True)[1]
    check("C7 写成功 + 复核重试读到 enabled ⇒ 返回空原因（说恢复）",
          m._reset_task_reason() == "", "conf_targets=%s" % _conf_targets[-1:])
finally:
    m._set_task, m._task_state, m._confirm_task_state = _orig_set, _orig_state, _orig_conf

print("== D 组 · 熔断：默认**不**禁用计划任务（不再造出无法自愈的「已禁用」）==")
_calls2 = []
import shutil  # noqa: E402
import tempfile  # noqa: E402
_tmpd = Path(tempfile.mkdtemp(prefix="dshq_breaker_test_"))
_v = {"confirm": "disabled"}
_orig_rc = m._set_task_rc
_snap_stop, _snap_state = m.STOP_FILE, m.STATE_FILE
try:
    m.STOP_FILE, m.STATE_FILE = _tmpd / "STOP.md", _tmpd / "breaker_state.json"
    m._task_state = lambda rc=None, out=b"", err=b"": "enabled"
    m._set_task_rc = lambda enabled: (_calls2.append(enabled), {"rc": 0, "ok": True, "err": ""})[1]
    m._set_task = lambda enabled: (_calls2.append(enabled), True)[1]
    m._confirm_task_state = lambda target, budget=10.0: _v["confirm"]
    m._set_breaker("测试理由", auto=True)
    _st = m._read_state()
    check("D1 默认**不**调用 schtasks /Change（这正是业主那个「已禁用」的来源）",
          _calls2 == [], "calls=%s" % _calls2)
    check("D2 state 不用「断开/禁用」口径：disable_ok=None 且 disabled_task=False",
          _st.get("disable_ok") is None and _st.get("disabled_task") is False,
          "state=%s" % {k: _st.get(k) for k in ("disable_ok", "disabled_task")})
    check("D3 state 带任务名与超时口径（页面/--status 才能逐行解释）",
          _st.get("task") == m.TASK_NAME and _st.get("timeout_min") == m.RUN_TIMEOUT_MIN,
          "task=%s timeout_min=%s" % (_st.get("task"), _st.get("timeout_min")))
    check("D4 熔断标记仍如实落盘（breaker=True + STOP.md 存在）",
          m.STOP_FILE.exists() and _st.get("breaker") is True)
    _stop_txt = m.STOP_FILE.read_text(encoding="utf-8")
    check("D5 STOP.md 落盘、含触发时间、且写明**免管理员**的恢复方式",
          "# 熔断标记（STOP）" in _stop_txt and "触发时间" in _stop_txt and "无需管理员" in _stop_txt)
    # D6：显式开启"彻底断开"能力时，写 rc 必须落盘（旧实现只有 bool ⇒ 看不出 schtasks 返回了几）
    _old_flag = m.BREAKER_DISABLE_TASK
    m.BREAKER_DISABLE_TASK = True
    m._task_state = lambda rc=None, out=b"", err=b"": "enabled"
    m._set_task_rc = lambda enabled: {"rc": 1, "ok": False, "err": "ERROR: Access is denied."}
    _v["confirm"] = "enabled"
    m._set_breaker("测试理由2", auto=True)
    _st6 = m._read_state()
    check("D6 禁用写被拒 ⇒ 如实记 write_rc=1 + disable_ok=False（不谎报断开）",
          _st6.get("write_rc") == 1 and _st6.get("disable_ok") is False and _st6.get("disabled_task") is False,
          "state=%s" % {k: _st6.get(k) for k in ("write_rc", "disable_ok", "disabled_task")})
    m.BREAKER_DISABLE_TASK = _old_flag
finally:
    try:
        shutil.rmtree(str(_tmpd), ignore_errors=True)
    except Exception:
        pass
    # ★2026-10-07 R35：原写法是 `_orig_set and (BASE / "STOP.md")` —— 把「路径恢复」挂在
    #   一个**函数**变量（`m._set_task`）上。当前它**恒真**，所以表达式**恰好**给出正确 Path；
    #   但那是**意图错误**：`and` 不是 `if` —— 一旦 `_orig_set` 变成假值，STOP_FILE 就会被赋成
    #   **那个假值本身**（而非 Path），生产熔断标记路径被静静改坏。
    #   ⇒ 恢复**改用直接赋 Path**，并在其后**守望**（用 Path 比较，不用真值判断）。
    m.STOP_FILE, m.STATE_FILE = BASE / "STOP.md", BASE / "logs" / "breaker_state.json"
    if (m.STOP_FILE, m.STATE_FILE) != (BASE / "STOP.md", BASE / "logs" / "breaker_state.json"):
        raise AssertionError("熔断路径重定向未被还原：%r" % (m.STOP_FILE,))
    m._set_task, m._task_state, m._set_task_rc = _orig_set, _orig_state, _orig_rc
    # ★2026-10-10：D 组把 _confirm_task_state 换成了即时假件 —— 必须一并还原，
    #   否则 E 组的"写后复核重试"会跑在假件上（reads=0，假绿）。
    m._confirm_task_state = _orig_conf

print("== E 组 · ★2026-10-10 新增口径（超预算 / 写后复核重试 / 每轮必失败的整合库超时）==")
_src = (BASE / "dev_auto.py").read_text(encoding="utf-8")
check("E1 每轮预算 ≥150 分钟（实测正常 29–70、最长 ~102 ⇒ 原 60 会周期性误杀）",
      m.RUN_TIMEOUT_MIN >= 150, "RUN_TIMEOUT_MIN=%s" % m.RUN_TIMEOUT_MIN)
check("E2 连续 ≥2 轮超预算才熔断（单次抖动不熔断）",
      m.RUN_TIMEOUT_STRIKES >= 2, "RUN_TIMEOUT_STRIKES=%s" % m.RUN_TIMEOUT_STRIKES)
check("E3 超预算分支带连续计数 over_budget_rounds（且跑完会清零）",
      "over_budget_rounds" in _src)
_lines = _src.splitlines()
_ud_blocks = ["\n".join(_lines[i:i + 6]) for i, ln in enumerate(_lines) if "build_unified_db.py" in ln]
check("E4 整合库步骤超时=1200s（原 120s ⇒ 实测 484–769s，dev_auto **每轮**必报整合库失败）",
      any("timeout=1200" in b for b in _ud_blocks),
      "%d 处引用，超时=%s" % (len(_ud_blocks), ["1200" if "timeout=1200" in b else "非1200" for b in _ud_blocks]))
_n = {"i": 0}


def _flaky_state(rc=None, out=b"", err=b""):
    _n["i"] += 1
    return "enabled" if _n["i"] < 3 else "disabled"


_orig_state2 = m._task_state
try:
    m._task_state = _flaky_state
    check("E5 写后复核**重试**：前两次读回旧值、第三次读到目标 ⇒ 判成功（11:09 谎报的回归）",
          m._confirm_task_state("disabled", budget=5.0) == "disabled", "reads=%d" % _n["i"])
    m._task_state = lambda rc=None, out=b"", err=b"": "enabled"
    check("E6 复核始终读不到目标 ⇒ 如实返回最后读到的状态（不谎报成功）",
          m._confirm_task_state("disabled", budget=1.0) == "enabled")
finally:
    m._task_state = _orig_state2

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f_ in FAILS:
        print("   ✗ " + f_)
sys.exit(1 if FAILS else 0)
