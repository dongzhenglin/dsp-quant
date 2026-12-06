# -*- coding: utf-8 -*-
r"""validation/test_task_install_parity.py — ★R658：登记（config/tasks.yaml）⊆ 装机（计划任务）

为什么需要这一组（R658 实测，2026-11-26 21:2x）
------------------------------------------------
R657 为了让 gbbq（股本变迁）不再 stale，在 `config/tasks.yaml` 新增 `LWQuant-GbbqRefresh`（19:55）
+ 启动器 `config/task_launchers/LWQuant-GbbqRefresh.cmd` + `dshquant_map` writers 登记，
并且 `test_task_registry_parity` 报 **20/0**（配置 ↔ 启动器 ↔ 脚本 三份清单齐）。

★但**它从未被装到机器上**：`schtasks` 实测 35 条 / 配置 36 条。
于是「守卫全绿」与「这条任务永远不会跑」同时成立 —— gbbq 到点不刷新，30 天后又 stale，
而 R657 修好的数据湖红格会**悄悄退回**。当时唯一可见的证据是 `data/health_scan.py` 的一行
`计划任务 ❌ LWQuant-GbbqRefresh(缺失)`，而 **health_scan 不在回归套件里**（没人替它报警）。

为什么既有三条守卫都抓不住：
  · `test_task_registry_parity` 只比对**仓内三份清单**（配置/启动器/脚本），**不碰机器**；
  · `test_sched_canonical` 只断言「ready+disabled+missing == 注册表条数」——
    缺 1 条时这个**分区等式照样成立**（missing=1）；
  · `test_task_health` 只看**已装机**任务的 Last Result —— 未装机任务根本不在它的集合里。
  ⇒ 三条守卫都在，唯独「配置里有 / 机器上没有」这个**交集**无人断言。

判据（消费唯一真源 `data/sched_tasks`，不另造解析）：
  A 反证：合成「机器少一条」「机器多一条」「挂账命中」「挂账已装机」四种输入必须各有判别力
  B1 配置里每个任务都必须已注册（缺失即红）
  B2 机器上不得有**未登记**的 LWQuant-* 任务（手工加的 / 已从配置摘掉的）
  B3 豁免表每条必须有理由（≥12 字）
  B4 ★自缩：已装机的豁免条目必须删掉（防表越用越宽）
  B5 ★反证：配置清单不得为空（否则「两侧都空」会伪装成全绿）
  B6 机器探测不可用时**出声跳过**（不静默、不伪造）

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_task_install_parity.py
"""
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

# 任务名 → 理由（★确实不装机的任务；装机后必须删除，否则 B4 红）
ALLOW_NOT_INSTALLED = {}

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def diff(reg, machine, allow):
    """纯函数：(缺失未挂账, 机器多出, 已装机仍挂账)。"""
    reg, machine, allow = set(reg), set(machine), dict(allow)
    missing = sorted(n for n in reg if n not in machine and n not in allow)
    extra = sorted(n for n in machine if n not in reg)
    idle = sorted(n for n in allow if n in machine)
    return missing, extra, idle


print("== R658 组：任务登记 ↔ 装机一致性 ==")
print("-- A 反证（判据必须有判别力）--")
check("A1 ★反证：机器少一条必须被检出",
      diff({"A", "B"}, {"A"}, {})[0] == ["B"])
check("A2 ★反证：机器多一条（未登记）必须被检出",
      diff({"A"}, {"A", "Z"}, {})[1] == ["Z"])
check("A3 ★反证：命中豁免表不算缺失",
      diff({"A", "B"}, {"A"}, {"B": "理由够长够长够长"})[0] == [])
check("A4 ★反证：已装机的豁免条目必须被检出（自缩）",
      diff({"A"}, {"A"}, {"A": "理由够长够长够长"})[2] == ["A"])
check("A5 ★反证：两侧一致 ⇒ 三空",
      diff({"A"}, {"A"}, {}) == ([], [], []))

print("-- B 实测 --")
reg = []
try:
    from data import sched_tasks as _st
    reg = list(_st.task_names())
    machine = _st.machine_names(timeout=30)
    api_err = ""
except Exception as e:                                        # noqa: BLE001
    machine, api_err = set(), "%s: %s" % (type(e).__name__, str(e)[:60])

check("B5 ★反证：配置任务清单非空（否则「两侧都空」会假绿）", len(reg) > 20,
      "配置 %d 条" % len(reg))
if not machine:
    print("  [SKIP] schtasks 不可用或无 LWQuant-* 任务：%s —— ★出声跳过，不判绿假装通过"
          % (api_err or "machine_names 返回空"))
else:
    missing, extra, idle = diff(reg, machine, ALLOW_NOT_INSTALLED)
    check("B1 配置里的任务全部已装机（登记≠装机是本组要防的缺陷）", not missing,
          "配置 %d ｜ 机器 %d ｜ 未装机 %d %s"
          % (len(reg), len(machine), len(missing), missing[:4] if missing else ""))
    check("B2 机器上没有未登记的 LWQuant-* 任务", not extra,
          "未登记 %d %s" % (len(extra), extra[:4] if extra else ""))
    check("B3 豁免表每条都有理由（≥12 字）",
          all(len(w) >= 12 for w in ALLOW_NOT_INSTALLED.values()),
          "太短：%s" % [k for k, w in ALLOW_NOT_INSTALLED.items() if len(w) < 12])
    check("B4 已装机的任务必须从豁免表移除（自缩）", not idle,
          "仍挂账：%s" % (idle if idle else "无"))

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
for f in FAILS:
    print("   XX " + f)
sys.exit(1 if FAILS else 0)
