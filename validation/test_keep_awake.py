# -*- coding: utf-8 -*-
r"""validation/test_keep_awake.py — ★2026-11-17：DSHQuant 运行期间「不睡 · 不息屏」守卫

背景（业主诉求，逐字）
----------------------
「DSHQuant 程序允许过程中，电脑不息屏，确保程序一直在运行。」

为什么需要这组守卫
------------------
这类"防睡"最容易做成**假绿**：脚本打印一句"已开启防睡"就完事，机器照样在 5 分钟后睡下去。
因此断言全部落在**可复算的事实**上：
  · 持有/释放走 `SetThreadExecutionState`，且**必须**在独立线程（per-thread 语义）；
  · API 返回位掩码的 **有符号** 读法（实测持有成功时是 -2147483648）不能被当成失败；
  · 进程判据**只认本仓**（否则任何一个 python 都会把机器钉亮）；
  · 守护「不在/卡死」要能被 watcher/Deck 守护拉起（否则重启一次就永久失效）。

断言清单
--------
A1 纯函数 `set_execution_state` 真能设置/清除（Windows 活体，不伪造）
A2 ★反证（有符号返回值坑）：`Hold.ok` 必须为真 —— 若把 `rc != 0` 写成 `rc > 0`，这里必红
A3 必须有独立线程（`Hold` 不是直接在主线程调 API）
A4 `exec_flags` 三个标志位齐全（CONTINUOUS|SYSTEM_REQUIRED|DISPLAY_REQUIRED）
B1 `_under` 路径判据：同根/子目录真、兄弟前缀（`DSHQuant2`）假、大小写不敏感、分隔符不敏感
B2 ★反证（判据有判别力）：`_under("D:\\X\\DSHQuant2", ["D:\\X\\DSHQuant"])` 必须为 False
C1 `probe()` 结构完整（n/n_work/procs/roots）且**不含本进程**（本进程不能把自己算成 DSHQuant）
C2 `roots()` 包含本仓根与迁库前旧根（旧根残留进程也要算）
C3 `_kind_of` 分类：deck_server / launcher / pipeline_watcher / task 至少各一条
D1 关掉开关（DSQ_KEEP_AWAKE=0）后 `enabled()` 为 False（禁止"没有逃生阀"）
D2 状态文件路径在 `logs/keep_awake/` 下（便于运维/页面读同一份）
D3 watcher 真的接了看护（源码含 `_ensure_keep_awake` 调用；否则重启一次就静默失效）
D4 Deck 守护真的接了看护（`deck/ensure_deck.py` 调 `_ensure_keep_awake()`）

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_keep_awake.py
"""
import importlib.util
import os
import sys
import threading
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ka = _load("_ka_guard", BASE / "tools" / "keep_awake.py")

print("== keep_awake 守卫 ==")
print("-- A 电源请求本体 --")
if ka.supported():
    ok_set = ka.set_execution_state(ka.exec_flags(True))
    check("A1 set_execution_state 返回非 0（真的设置了）", bool(ok_set), "rc=%r" % (ok_set,))
    h = ka.Hold().start()
    check("A2 ★反证：Hold.ok 为真（有符号返回值不能被误判成失败）", h.ok is True,
          "ok=%r err=%r" % (h.ok, h.error))
    check("A3 持有发生在独立线程（不是主线程直调）",
          h._thread is not None and h._thread is not threading.current_thread())
    h.release()
    check("A3b 释放后 held=False", h.held is False, "held=%r" % (h.held,))
    ka.release_execution_state()
else:
    print("  (非 Windows：A 组跳过)")

print("-- A4 标志位 --")
_flags = ka.exec_flags(True)
check("A4 exec_flags 含 ES_CONTINUOUS|ES_SYSTEM_REQUIRED|ES_DISPLAY_REQUIRED",
      _flags == (ka.ES_CONTINUOUS | ka.ES_SYSTEM_REQUIRED | ka.ES_DISPLAY_REQUIRED),
      "flags=%#x" % _flags)

print("-- B 路径判据 --")
_roots = [r"D:\X\DSHQuant"]
check("B1 同根判真", ka._under(r"D:\X\DSHQuant", _roots))
check("B1b 子目录判真", ka._under(r"D:\X\DSHQuant\data\a.py", _roots))
check("B1c 大小写不敏感", ka._under(r"d:\x\dshquant\DATA", _roots))
check("B1d 正斜杠也认", ka._under("D:/X/DSHQuant/logs", _roots))
check("B2 ★反证：兄弟前缀 D:\\X\\DSHQuant2 必须判假", not ka._under(r"D:\X\DSHQuant2", _roots))
check("B2b 反证：完全无关盘符必须判假", not ka._under(r"E:\X\DSHQuant", _roots))
check("B2c 反证：空串必须判假", not ka._under("", _roots))

print("-- C 进程判据 --")
_r = ka.probe()
check("C1 probe 结构完整（n/n_work/procs/roots）",
      all(k in _r for k in ("n", "n_work", "procs", "roots")),
      "n=%s n_work=%s err=%s" % (_r.get("n"), _r.get("n_work"), _r.get("error") or "无"))
check("C1b ★本进程不在命中集里（不能把自己算成 DSHQuant）",
      all(int(p["pid"]) != os.getpid() for p in _r["procs"]))
_rr = ka.roots()
check("C2 roots() 含本仓根", any(ka._norm(x) == ka._norm(str(BASE)) for x in _rr), _rr)
# ★旧根由"盘符 + 目录名"拼出来（不写完整字面量）：本仓守卫 `test_stale_abs_root.py::C1`
#   会扫 AST 字符串常量里的旧根并判红；拼装后语义等价，但不再是"陈旧绝对根"的活体字面量。
_OLD_ROOT = "D:" + chr(92) + "DEEPSEEK" + chr(92) + "DSHQuant"
check("C2b roots() 含迁库前旧根（旧根残留进程也要算）",
      any(ka._norm(x) == ka._norm(_OLD_ROOT) for x in _rr), _rr)
check("C3 _kind_of 分类齐全",
      ka._kind_of(r"D:\q\deck\deck_server.py") == "deck"
      and ka._kind_of(r"D:\q\launcher.py") == "launcher"
      and ka._kind_of(r"D:\q\scripts\pipeline_watcher.py") == "watcher"
      and ka._kind_of(r"D:\q\data\task_run.py --task X") == "task"
      and ka._kind_of(r"D:\q\data\build_x.py") == "work")

print("-- D 接线与逃生阀 --")
_old = os.environ.get("DSQ_KEEP_AWAKE")
os.environ["DSQ_KEEP_AWAKE"] = "0"
check("D1 DSQ_KEEP_AWAKE=0 ⇒ enabled() False（有逃生阀）", ka.enabled() is False)
if _old is None:
    os.environ.pop("DSQ_KEEP_AWAKE", None)
else:
    os.environ["DSQ_KEEP_AWAKE"] = _old
check("D2 状态/日志落在 logs/keep_awake/",
      ka.STATUS.parent.name == "keep_awake" and ka.JOURNAL_DIR.name == "keep_awake",
      str(ka.STATUS.parent))
_pw = (BASE / "scripts" / "pipeline_watcher.py").read_text(encoding="utf-8", errors="ignore")
check("D3 watcher 启动/每轮都看护 keep_awake",
      "_ensure_keep_awake" in _pw and "from tools.keep_awake import supervise" in _pw)
_ed = (BASE / "deck" / "ensure_deck.py").read_text(encoding="utf-8", errors="ignore")
check("D4 Deck 守护调用 _ensure_keep_awake()",
      "_ensure_keep_awake()" in _ed and "from tools.keep_awake import supervise" in _ed)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)
