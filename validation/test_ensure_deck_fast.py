# -*- coding: utf-8 -*-
r"""validation/test_ensure_deck_fast.py — ★R369 组：dev_auto 的 Deck 守护必须"快"且不再误报超时

为什么有这一组（2026-11-18 18:01 业主截图）
------------------------------------------
窗口原文：`Deck 守护失败: Command '[... ensure_deck.py]' timed out after 60 seconds`。
现场逐段计时（本机 18:0x）：
  port 0.0s / http 0.1s / **ensure_harness 60.0s（自身超时）** / watcher 0.0s /
  keep_awake 0.1s / etf 0.8s
⇒ `ensure()` 在 Deck 健康检查**之前**顺带跑 harness 守护，`scripts/ensure_harness.py`
单步就吃掉 60s，dev_auto 的 60s 超时必然误报；而 dev_auto 只需要「Deck 在不在，不在就拉起」。

修法：`ensure(no_etf=False, no_side=False)` + CLI `--no-side`（跳过 harness/watcher/keep_awake/ETF），
dev_auto 改为 `ensure_deck.py --no-side` 且超时 60→180s；侧任务仍由 `LWQuant-DeckGuard`
（每 30min 无参 ensure）完整负责。

断言：
  A1 `ensure(no_side=True)` 一个侧任务都不调；`no_etf=True` 只跳 ETF；无参全调（三条互证）
  A2 dev_auto 源码：调用带 `--no-side`、timeout≥180
  B1 活体：`ensure_deck.py --no-side` rc=0、输出「Deck 守护」、耗时 <30s
  C1 登记：本组在 validation/README.md

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_ensure_deck_fast.py
"""
import io
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))
if str(BASE / "deck") not in sys.path:
    sys.path.insert(0, str(BASE / "deck"))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== R369 组：Deck 守护快路径 ==")
import ensure_deck as ed                                        # noqa: E402

# 打桩：Deck 视为健康，所有侧任务只计数不执行
ed._port_listening = lambda: True
ed._http_ok = lambda timeout=12.0: True
_calls = {"harness": 0, "watcher": 0, "keep": 0, "etf": 0}
ed._ensure_harness = lambda: (_calls.__setitem__("harness", _calls["harness"] + 1) or "stub-h")
ed._ensure_watcher = lambda: (_calls.__setitem__("watcher", _calls["watcher"] + 1) or "stub-w")
ed._ensure_keep_awake = lambda: (_calls.__setitem__("keep", _calls["keep"] + 1) or "stub-k")
ed._ensure_etf_map_fallback = lambda *a, **k: (_calls.__setitem__("etf", _calls["etf"] + 1) or "stub-e")

_ok1 = ed.ensure(no_side=True)
_c1 = dict(_calls)
_ok2 = ed.ensure(no_etf=True)                     # 侧任务照跑，只跳过 ETF
_c2 = dict(_calls)
_ok3 = ed.ensure()                                # 全跑
_c3 = dict(_calls)
check("A1 `ensure(no_side=True)` 侧任务全不调；`no_etf=True` 只跳 ETF；无参全调（三条互证）",
      _ok1 and _ok2 and _ok3
      and all(_c1[k] == 0 for k in _calls)
      and _c2["harness"] == 1 and _c2["watcher"] == 1 and _c2["keep"] == 1 and _c2["etf"] == 0
      and _c3["harness"] == 2 and _c3["watcher"] == 2 and _c3["keep"] == 2 and _c3["etf"] == 1,
      "side=%s no_etf=%s full=%s" % (_c1, _c2, _c3))

_da = io.open(BASE / "dev_auto.py", encoding="utf-8", errors="replace").read()
check("A2 dev_auto 的 Deck 守护：带 `--no-side` 且 timeout≥180（原 60 会被 harness 守护拖炸）",
      "ensure_deck.py" in _da and "--no-side" in _da and "timeout=180" in _da,
      "has_no_side=%s has_180=%s" % ("--no-side" in _da, "timeout=180" in _da))

_ed_src = io.open(BASE / "deck" / "ensure_deck.py", encoding="utf-8", errors="replace").read()
check("A3 `_ensure_harness` 异步（Popen + DEVNULL），不再用 subprocess.run 同步阻塞 Deck 守护",
      "def _ensure_harness" in _ed_src and "subprocess.Popen([PY, \"-X\", \"utf8\", str(script)]" in _ed_src
      and "stdout=subprocess.DEVNULL" in _ed_src,
      "has_popen=%s" % ("subprocess.Popen([PY, \"-X\", \"utf8\", str(script)]" in _ed_src))

_eh_src = io.open(BASE / "scripts" / "ensure_harness.py", encoding="utf-8", errors="replace").read()
check("A4 harness 重启进程带 DETACHED_PROCESS（父进程被超时杀掉也不陪葬）",
      "DETACHED_PROCESS" in _eh_src, "has_detached=%s" % ("DETACHED_PROCESS" in _eh_src))

print("-- B 活体 --")
_t0 = time.time()
_r = subprocess.run([sys.executable, "-X", "utf8", str(BASE / "deck" / "ensure_deck.py"), "--no-side"],
                    cwd=str(BASE), capture_output=True, text=True, encoding="utf-8",
                    errors="replace", timeout=90)
_dt = time.time() - _t0
check("B1 `ensure_deck.py --no-side` 活体：rc=0、输出「Deck 守护」、<30s",
      _r.returncode == 0 and "Deck 守护" in (_r.stdout or "") and _dt < 30,
      "rc=%s %.1fs out=%r err=%r" % (_r.returncode, _dt, (_r.stdout or "")[-120:], (_r.stderr or "")[:80]))

print("-- C 登记 --")
check("C1 本组已登记进 validation/README.md",
      "test_ensure_deck_fast.py" in io.open(BASE / "validation" / "README.md",
                                            encoding="utf-8").read())

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)
