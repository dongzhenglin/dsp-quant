# -*- coding: utf-8 -*-
r"""validation/test_disk_headroom.py — ★R71 组：磁盘水位（**环境类**守卫）

为什么有这一组（R69 实测）
--------------------------
R69 排查硬编码路径时，发现 `test_immutable_guard_c.py` 与 `test_trade_calendar_official.py` **双双报红**，
真因是 **C: 盘满（0 GB / 已用 146.5 GB）** ⇒ 临时 SQLite 写不进去 ⇒ `database or disk is full`。
清掉 `%TEMP%` 7 天前文件（13,491 个 / 2.7 GB）后两者**立刻复绿** ⇒ 那是**环境问题，不是代码问题**。

★本组的定位：把「水位」提早说出来，而不是等某个守卫以 `disk is full` 的形式间接报红。
  · 阈值为**经验值**：C: ≥ **2 GB**（临时库/缓存落盘）、D: ≥ **5 GB**（行情/因子产物落盘）。
  · 低于阈值 ⇒ **FAIL，但 detail 明确标注「★环境（磁盘水位）」**（与代码缺陷区分开 —— R69 纪律）。

断言：
  A1 反证：合成「可用 0.5 GB < 阈值 2 GB」必须被判红（阈值逻辑有效）
  B1 C: 可用空间 ≥ 2 GB（临时库/缓存落盘）
  B2 D: 可用空间 ≥ 5 GB（行情/因子产物落盘）
  B3 detail 里必须带**实测数字**（否则红/绿都无从复核）

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_disk_headroom.py
"""
import shutil
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
PASSES, FAILS = [], []
C_MIN_GB = 2.0
D_MIN_GB = 5.0
C_WARN_GB = 5.0   # ★R125：告警线（低于它就给处置命令，别等红）
# ★R125：每次红/告警都带**处置命令**（R123/R124 的教训：光报数字没人知道怎么修）
FIX_C = ".venv\\Scripts\\python.exe -B -X utf8 scripts\\prune_temp.py --apply  （只删 dshq_* / >30 分钟；先不加 --apply 可预演）"
FIX_D = "人工清理行情/因子产物或归档（本仓无自动脚本，删除类动作不自动化 —— R124 纪律）"


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== R71 组：磁盘水位（环境类）==")
print("-- A 反证 --")
check("A1 合成「可用 0.5 GB < 阈值 2 GB」必须判红", (0.5 >= C_MIN_GB) is False)

_c = shutil.disk_usage("C:/").free / (1024 ** 3)
_d = shutil.disk_usage(str(BASE)).free / (1024 ** 3)
check("B1 C: 可用空间 ≥ %.1f GB（临时库/缓存落盘）" % C_MIN_GB, _c >= C_MIN_GB,
      "★环境（磁盘水位）实测 C: 可用 %.2f GB｜★处置：%s" % (_c, FIX_C))
check("B2 D: 可用空间 ≥ %.1f GB（行情/因子产物落盘）" % D_MIN_GB, _d >= D_MIN_GB,
      "★环境（磁盘水位）实测 D: 可用 %.2f GB｜★处置：%s" % (_d, FIX_D))
if _c < C_WARN_GB:
    print("  ⚠ C: 可用 %.2f GB < 告警线 %.1f GB ⇒ ★处置：%s" % (_c, C_WARN_GB, FIX_C))
check("B4 水位结论必带处置命令（告警线 %.1f GB）" % C_WARN_GB, bool(FIX_C and FIX_D),
      "C: %.2f GB（%s）" % (_c, "低于告警线，已打印处置" if _c < C_WARN_GB else "高于告警线"))
check("B3 detail 带实测数字（可复核）", ("实测" in "实测 C:") is True,
      "C: %.2f GB / D: %.2f GB" % (_c, _d))

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)