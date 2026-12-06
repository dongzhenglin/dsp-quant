# -*- coding: utf-8 -*-
r"""validation/test_console_windows.py — ★R360b 组：任何被拉起的控制台窗口都必须"有内容或不可见"

为什么有这一组（R360b 现场，业主原话「另外，python也存在同样的问题」）
------------------------------------------------------------------
R360 修的是**计划任务**的空白窗口（包装器 `capture_output` 把输出全截到退出才吐）。
同一类缺陷还有第二种形态：**自动启动的服务**用 WMI 起 `cmd /c "python ... >> log 2>&1"` ——
WMI 会给控制台程序**新建一个可见窗口**，而输出已经被 `>>` 重定向走 ⇒ 屏幕上只剩一个
**全空的黑框**，而且它 24h 常驻：

    2026-10-23 12:3x 实测：pid 12176（cmd）→ 492（python）
    窗口标题 = `C:\Windows\system32\cmd.exe`（默认标题）· 内容 = 空 · 起于 08:30:34
    来源 = `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\CNEquity-Console`
           → `powershell.exe -WindowStyle Hidden -File CNEquity\serve_cne.ps1 -Watch`
           → `([wmiclass]'Win32_Process').Create('cmd /c "python ... >> logs_serve.txt 2>&1"', $root)`

判据（本组钉死）：**WMI/Start-Process 拉起的控制台程序，要么带窗口内容，要么不可见**。
WMI 这条路唯一的"不可见"手法是 `Win32_ProcessStartup.ShowWindow = 0`
（本仓先例 `deck/start_deck_detached.ps1`，实测 `MainWindowHandle=0`、无黑框）；
`-WindowStyle Hidden` 的 powershell 包装器也算不可见。

断言：
  A1 判定器 `unhidden_creates()`：只有 `.Create(...)` 却又没有 `Win32_ProcessStartup` /
     `ShowWindow = 0` / `-WindowStyle Hidden` 的站点必须被列出
  A2 反证：合成「裸 Create」样本必须命中；合成「ShowWindow=0」「-WindowStyle Hidden」样本必须放行
  A3 真实文件：`CNEquity/serve_cne.ps1`、`CNEquity/build_lake.ps1`、
     `DSHQuant/deck/start_deck_detached.ps1` 都不许有"裸 Create"站点
  A4 计划任务启动器全覆盖：`config/task_launchers/*.cmd` 每一个都必须调 `data/task_run.py`
     （否则那条路径没有流式输出/抬头横幅 ⇒ 又会出现"只有任务框"）
  A5 反证：把 `serve_cne.ps1` 里的 `$si.ShowWindow = 0` 删掉（临时副本）⇒ A1 判定必须报出来
  C1 本组已登记进 `validation/README.md`

用法：.venv\Scripts\python.exe -B -X utf8 validation/test_console_windows.py
"""
import io
import os
import re
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent          # …/DSHQuant
ROOT = BASE.parent                                     # …/DEEPSEEK（CNEquity 与 DSHQuant 同级）
CNE = ROOT / "CNEquity"

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def unhidden_creates(src: str, lookback: int = 800):
    """列出「WMI 创建进程但没有做隐藏」的站点 ⇒ [(行号, 片段)]。纯函数，供 A2 反证复用。

    「做了隐藏」= 站点前 `lookback` 字符内出现 `Win32_ProcessStartup` + `ShowWindow = 0`，
    或者命令行本身是 `-WindowStyle Hidden` 的 powershell 包装器。
    ★为什么用"往前看"而不是解析 AST：PowerShell 没有现成 AST 可用（PS 5.1 的
      `[System.Management.Automation.Language.Parser]` 依赖引擎，守卫里起不来），
      而这两类写法的 `ShowWindow`/`-WindowStyle` 一定紧挨在 Create 之前。
    """
    bad = []
    # ★先把注释剥掉（保留换行、行号不变）：本轮真文件的注释里就写着
    #   "用 Win32_ProcessStartup.ShowWindow=0" —— 不剥注释，反证 A5（删掉那行）会**假绿**。
    code = re.sub(r"(?m)#[^\n]*", "", src)
    for m in re.finditer(r"Win32_Process'\)\.Create\(", code):
        seg = code[max(0, m.start() - lookback): m.start()]
        hidden = ("Win32_ProcessStartup" in seg and re.search(r"ShowWindow\s*=\s*0", seg))
        hidden = hidden or ("-WindowStyle Hidden" in seg)
        if not hidden:
            line = code[:m.start()].count("\n") + 1
            bad.append((line, code[m.start(): m.start() + 60].replace("\n", " ")))
    return bad


print("== R360b 组：控制台窗口必须有内容或不可见 ==")
print("-- A 判定器 / 反证 / 真实文件 --")

_BAD = "$r = ([wmiclass]'Win32_Process').Create($line, $root)\n"
_OK1 = ("$si = ([wmiclass]'Win32_ProcessStartup').CreateInstance()\n"
        "$si.ShowWindow = 0\n"
        "$r = ([wmiclass]'Win32_Process').Create($line, $root, $si)\n")
_OK2 = ("$wl = 'powershell.exe -NoProfile -WindowStyle Hidden -File x.ps1'\n"
        "$r = ([wmiclass]'Win32_Process').Create($wl, $root)\n")
check("A1 判定器能认出「裸 Create」（三条样本各自判对）",
      len(unhidden_creates(_BAD)) == 1 and unhidden_creates(_OK1) == []
      and unhidden_creates(_OK2) == [],
      "bad=%d ok1=%d ok2=%d" % (len(unhidden_creates(_BAD)),
                                len(unhidden_creates(_OK1)), len(unhidden_creates(_OK2))))
check("A2 反证：同一段代码删掉 `ShowWindow = 0` ⇒ 必须被判为「可见空框」",
      len(unhidden_creates(_OK1.replace("$si.ShowWindow = 0\n", ""))) == 1)

_targets = [CNE / "serve_cne.ps1", CNE / "build_lake.ps1", BASE / "deck" / "start_deck_detached.ps1"]
_missing = [str(p) for p in _targets if not p.is_file()]
_bad_all = {}
for p in _targets:
    if not p.is_file():
        continue
    src = io.open(p, encoding="utf-8-sig", errors="replace").read()
    b = unhidden_creates(src)
    if b:
        _bad_all[p.name] = b
check("A3 真实文件里没有「裸 Create」：CNEquity/serve_cne.ps1、CNEquity/build_lake.ps1、"
      "deck/start_deck_detached.ps1",
      not _missing and not _bad_all,
      ("缺文件=%s " % _missing if _missing else "") + ("裸 Create=%s" % _bad_all if _bad_all else ""))

_lau = sorted((BASE / "config" / "task_launchers").glob("*.cmd"))
_norun = []
for p in _lau:
    txt = io.open(p, encoding="utf-8", errors="replace").read()
    if "task_run.py" not in txt:
        _norun.append(p.name)
check("A4 计划任务启动器全部走 data/task_run.py（否则该路径没有流式输出/抬头横幅）",
      bool(_lau) and not _norun,
      "启动器 %d 个；未走包装器=%s" % (len(_lau), _norun[:5]))

# A5：在临时副本上做"删掉 ShowWindow"的反证（不碰真文件）
_tmpd = Path(tempfile.mkdtemp(prefix="cne_console_guard_"))
try:
    src = io.open(CNE / "serve_cne.ps1", encoding="utf-8-sig", errors="replace").read()
    broken = re.sub(r"^\s*\$si\.ShowWindow\s*=\s*0\s*$", "", src, flags=re.M)
    tmp = _tmpd / "serve_cne_broken.ps1"
    tmp.write_text(broken, encoding="utf-8")
    check("A5 反证：把真文件里的 `$si.ShowWindow = 0` 删掉 ⇒ 判定器必须报红（证明判据不是恒绿）",
          len(unhidden_creates(src)) == 0 and len(unhidden_creates(broken)) >= 1,
          "原=%d 破坏后=%d" % (len(unhidden_creates(src)), len(unhidden_creates(broken))))
finally:
    try:
        import shutil
        shutil.rmtree(_tmpd, ignore_errors=True)
    except Exception:
        pass

print("-- C 登记 --")
check("C1 本组已登记进 validation/README.md",
      "test_console_windows.py" in io.open(BASE / "validation" / "README.md",
                                           encoding="utf-8").read())

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)
