# -*- coding: utf-8 -*-
r"""validation/test_sched_truthfulness.py — 调度层「可观测性」回归（2026-10-07 R2 建）。

两类缺陷（R1 同族，均为**静默降级**）：
  ① `deck/system_live.py`：`data.sched_tasks` 导入失败时**静默**退化成 5 条硬编码任务，
     门户只显示 5 条 —— 读者无法分辨「系统只有 5 个任务」与「注册表读不到」。
  ② `data/health_scan.py`：把「已禁用」与「缺失」**打同一个标**，实测打印
     `LWQuant-EtfMap(缺失),LWQuant-DevDriver`（后者其实只是被禁用）；
     且用 `find(名字)+400字窗口` 取块 ⇒ 末条任务可能被**截断掉 `Status:` 行**。

运行（自包含，不依赖服务器）：
    Set-Location D:\华为家庭存储\DEEPSEEK\DSHQuant
    & .\.venv\Scripts\python.exe -X utf8 validation\test_sched_truthfulness.py

退出码：全绿 0；任一条失败非 0。
"""
import subprocess
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES = []
FAILS = []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


# ---------------- A 组：health_scan 的任务块解析 ----------------
print("== A 组：/V 解析（·R3 起唯一真源 = data/sched_tasks.parse_schtasks_verbose）==")
_note_r3 = ("·★2026-10-07 R3：解析已从 health_scan 收敛到 data/sched_tasks，"
            "本组断言随之改测唯一真源（原 A1~A10 测的是 health_scan 的私有实现，已删除）。")
from data import sched_tasks as _st  # noqa: E402
print("    " + _note_r3)

TXT = (
    "\r\nFolder: \\\r\nHostName:      PC\r\nTaskName:      \\LWQuant-A\r\n"
    "Next Run Time: 2026/10/7 18:30:00\r\nStatus:        Ready\r\n\r\n"
    "Folder: \\\r\nHostName:      PC\r\nTaskName:      \\LWQuant-DevDriver\r\n"
    "Next Run Time: N/A\r\nStatus:        Disabled\r\n\r\n"
    "Folder: \\\r\nHostName:      PC\r\nTaskName:      \\LWQuant-Z\r\n"
    "Next Run Time: 2026/10/7 19:15:00\r\nStatus:        Ready\r\n"
)
_P = _st.parse_schtasks_verbose(TXT)
check("A2 Ready 任务判 ready", _P.get("LWQuant-A", {}).get("status") == "ready")
check("A3 Disabled 任务判 disabled", _P.get("LWQuant-DevDriver", {}).get("status") == "disabled")
check("A4 **末块**的状态行不被截断（旧写法的高危位）", _P.get("LWQuant-Z", {}).get("status") == "ready")
check("A5 未注册任务不出现在解析结果里（可与「已禁用」区分）",
      "LWQuant-Missing" not in _P)
check("A6 精确匹配：LWQuant-A 与 LWQuant-AB 不混淆",
      "LWQuant-AB" not in _st.parse_schtasks_verbose(
          TXT + "\r\nTaskName:      \\LWQuant-AB\r\nStatus: Ready\r\n").get("LWQuant-A", {}).get("block", ""))

# ★/V 输出的真实陷阱：Ready 任务块里也有 `Idle Time: Disabled` /
#   `Delete Task If Not Rescheduled: Disabled` ⇒ 状态**只能认 Status 字段**。
TXT_V = (
    "TaskName:      \\LWQuant-Ready\r\n"
    "Next Run Time: 2026/10/7 18:30:00\r\nStatus:        Ready\r\n"
    "Logon Mode:    Interactive only\r\n"
    "Idle Time:     Disabled\r\n"
    "Delete Task If Not Rescheduled: Disabled\r\n\r\n"
    "TaskName:      \\LWQuant-Off\r\n"
    "Next Run Time: N/A\r\nStatus:        Disabled\r\n"
    "Idle Time:     Disabled\r\n"
)
_PV = _st.parse_schtasks_verbose(TXT_V)
check("A7 **Ready 任务**（块内还有别的 Disabled 字样）必须判 ready，不能判禁用",
      _PV.get("LWQuant-Ready", {}).get("status") == "ready",
      "got=%r" % _PV.get("LWQuant-Ready", {}).get("status"))
check("A8 Disabled 任务判 disabled", _PV.get("LWQuant-Off", {}).get("status") == "disabled")
check("A9 status_is_disabled 只吃状态串：传整块文本会误判 —— **反证**",
      ("disabled" in _PV.get("LWQuant-Ready", {}).get("block", "").lower())
      and _st.status_is_disabled(_PV["LWQuant-Ready"]["status"]) is False,
      "块内含 disabled=True 但状态串判 False ⇒ 正是本轮修掉的假阳性")
check("A10 未注册任务取不到状态（返回空）",
      _PV.get("LWQuant-Nope") is None)

print("== B 组：health_scan 的标注必须区分「已禁用」与「缺失」（消费唯一真源）==")
_hsrc = (BASE / "data" / "health_scan.py").read_text(encoding="utf-8")
check("B1 已禁用标注为 (已禁用)（不再裸名）", 'sched_disabled.append(_n + "(已禁用)")' in _hsrc)
check("B2 缺失标注为 (缺失)", 'sched_disabled.append(_n + "(缺失)")' in _hsrc)
check("B3 结构化 detail + counts 已下发",
      '"detail": sched_detail' in _hsrc and '"counts": sched_counts' in _hsrc)
check("B4 不再使用 find(名字)+400 字固定窗口", "_txt.find(_t)" not in _hsrc)
check("B5 ·R3：health_scan 的私有解析已删除，改为探 canonical 真源",
      ("def _sched_status" not in _hsrc) and ("def _sched_block" not in _hsrc)
      and ("probe_state" in _hsrc))

print("== C 组：注册表静默退化必须可见（deck/system_live.py）==")
_ssrc = (BASE / "deck" / "system_live.py").read_text(encoding="utf-8")
check("C1 模块级状态 SCHED_REGISTRY 存在", "SCHED_REGISTRY = {" in _ssrc)
check("C2 导入失败分支写入 source=fallback / degraded=True / reason",
      'SCHED_REGISTRY["source"] = "fallback"' in _ssrc and 'SCHED_REGISTRY["degraded"] = True' in _ssrc)
check("C3 兜底列表同时记进 SCHED_REGISTRY['fallback']", 'SCHED_REGISTRY["fallback"] = [' in _ssrc)
check("C4 /api/system_live 下发 sched_registry", '"sched_registry": dict(SCHED_REGISTRY)' in _ssrc)
check("C5 退化时**不**把兜底清单当成注册表报「缺失」", 'reg_missing = [] if degraded else' in _ssrc)
_html = (BASE / "ui_v2" / "pages" / "portal.html").read_text(encoding="utf-8")
check("C6 门户渲染退化提示（红色 + 原因）", ("任务清单不可信" in _html) and ("regHtml" in _html))
check("C7 门户标题 tag 在退化时改口径", "任务清单退化" in _html)

print("== D 组：真实退化态注入（用 meta-path finder 只拦 sched_tasks，不破坏 data.* 其它子模块）==")
_probe = (
    "import sys, json, types\n"
    "sys.path.insert(0, r'" + str(BASE / "deck") + "')\n"
    "class _Block:\n"
    "    def find_module(self, name, path=None):\n"
    "        return self if name == 'data.sched_tasks' else None\n"
    "    def find_spec(self, name, path=None, target=None):\n"
    "        if name != 'data.sched_tasks':\n"
    "            return None\n"
    "        import importlib.util as u\n"
    "        mod = types.ModuleType(name)\n"
    "        def _boom():\n"
    "            raise RuntimeError('probe: registry unavailable')\n"
    "        mod.tasks = _boom\n"
    "        return u.spec_from_loader(name, loader=None)\n"
    "sys.meta_path.insert(0, _Block())\n"
    "sys.modules.pop('data.sched_tasks', None)\n"
    "import system_live as sl\n"
    "ns = sl._next_schedule()\n"
    "print(json.dumps({'n': len(sl.SCHEDULED_TASKS), 'degraded': sl.SCHED_REGISTRY['degraded'],\n"
    "                    'reason': sl.SCHED_REGISTRY['reason'], 'source': sl.SCHED_REGISTRY['source'],\n"
    "                    'ns_n': len(ns),\n"
    "                    'ns0_degraded': bool(ns and ns[0].get('registry_degraded')),\n"
    "                    'drift': sl._sched_drift()}, ensure_ascii=False))\n"
)
try:
    _r = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", _probe],
                        capture_output=True, timeout=180, cwd=str(BASE / "deck"))
    import json as _json
    _o = _r.stdout.decode("utf-8", errors="ignore").strip().splitlines()
    _e = _r.stderr.decode("utf-8", errors="ignore").strip()
    _j = {}
    for _ln in reversed(_o):
        try:
            _j = _json.loads(_ln)
            break
        except Exception:
            continue
    if not _j:
        print("    probe rc=%s stderr=%s" % (_r.returncode, _e[-300:]))
    check("D1 导入失败时退化为 5 条兜底", _j.get("n") == 5, "n=%s" % _j.get("n"))
    check("D2 退化被标记（degraded=True + source=fallback）",
          _j.get("degraded") is True and _j.get("source") == "fallback")
    check("D3 退化原因为字符串（可展示）", isinstance(_j.get("reason"), str) and len(_j.get("reason") or "") > 5,
          str(_j.get("reason"))[:70])
    # ★健壮性：D4 断言的是「列表**首条**」的性质，前提是列表非空。
    #   实测有一次并发场景（Deck 正在重启 + 另一个 health_scan 同时在跑 schtasks）下
    #   `_next_schedule()` 返回空列表 ⇒ 该断言会**间歇性**红。这里显式分开：
    #   列表为空时不算通过、也不算失败，但**必须出声**（不能静默跳过）。
    if _j.get("ns_n"):
        check("D4 列表首条带 registry_degraded 标记（前端/日志一眼可见）", _j.get("ns0_degraded") is True)
    else:
        print("    (跳过 D4：退化态下列表为空 —— 并发探测下的已知间歇；已出声，不静默)")
    _dr = _j.get("drift") or {}
    check("D5 退化态下 drift 不报「缺失」（不把 24 条真任务说成不存在）",
          _dr.get("missing") == [], "missing=%s" % _dr.get("missing"))
    check("D6 退化态下 drift 仍带 registry_degraded + registry_reason",
          _dr.get("registry_degraded") is True and bool(_dr.get("registry_reason")))
except Exception as e:
    check("D 组可执行", False, repr(e))
print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
for _f in FAILS:
    print("   XX " + _f)
sys.exit(1 if FAILS else 0)
