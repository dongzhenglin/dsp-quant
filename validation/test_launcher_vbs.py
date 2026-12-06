# -*- coding: utf-8 -*-
r"""validation/test_launcher_vbs.py — ★R84 组：.vbs 启动器「非 ASCII 吞换行」永久断言

为什么有这一组（R84 实测 / 用户报障复现）
---------------------------------------
用户报障（原话）：脚本 D:\华为家庭存储\DEEPSEEK\DSHQuant 显示「缺少对象 fso」，
代码 800A01A8，源 Microsoft VBScript 运行错误。

根因（字节级已证实，不是猜测）：
  ① `scripts\_pipeline_watcher_launch.vbs` / `scripts\_deck_detached.vbs` 当时是
     **UTF-8 无 BOM + 裸 LF**，注释是中文；而 **wscript/cscript 按系统 ANSI 代码页解码 .vbs**
     （本机 ACP=936）。
  ② 行尾若恰好是 UTF-8 多字节字的**末字节**（0x81~0xFE），该字节会被当作 DBCS **前导字节**
     与紧随的 LF(0x0A) 组成**一个双字节字** ⇒ **换行被吞掉**，下一行并入上一行注释。
     实测（按 cp936 解码统计 LF）：`_pipeline_watcher_launch.vbs` 9 → 7（吞 2），
     `_deck_detached.vbs` 12 → 11（吞 1）；被吞的正是「。」(E3 80 82) 与「）」(EF BC 89) 之后的换行。
  ③ 于是 `Set fso = CreateObject("Scripting.FileSystemObject")` 变成了注释的一部分 ⇒
     紧随其后的 `Repo = fso.GetParentFolderName(...)` 抛
     `Microsoft VBScript runtime error: Object required: 'fso'`（0x800A01A8）。
  ★这与本链 R69(`http://`)/R78(`:` vs `.`)/R80(glob/后缀/回退)/R82(日期格式) **同族**：
    都是**格式假设**类的静默缺陷 —— 不报"格式错"，只报一个看起来无关的运行时错误。

处置（本轮）：
  · 三个 .vbs 一律 **纯 ASCII 注释 + CRLF**（约束写进文件头，防止下一个人再加中文注释）；
  · `scripts\install_tasks.py` 的 `cmd_startup()` **不再**用 `\uXXXX` 转义把中文写进 .vbs，
    改为把 `WATCHER_LAUNCHER_BODY`（纯 ASCII、按脚本位置自推导仓根）落盘；
  · 本守卫把以上两条钉成断言（含两条"判据有判别力"的反证 + 活体正/负路）。

断言清单：
  A1 反证（判据能报真）：合成的「中文注释 + LF」文件在真 cscript 下**必须**抛 800A01A8
  A2 反证（判据不恒红）：同一结构改成纯 ASCII 后**必须**干净退出（rc=0、无 800A01A8）
  A3 判据自体：非 ASCII 字节检测器对 CJK 字节报真、对 ASCII 报空
  B1 三个启动器都存在且**纯 ASCII**（无字节 ≥0x80、无 BOM）
  B2 换行：无裸 LF（每个 LF 前必须是 CR）、至少一个 CRLF
  B3 `install_tasks.WATCHER_LAUNCHER_BODY` == 落盘 `_pipeline_watcher_launch.vbs`（LF 归一）
  B4 接线仍在：三者都从 `WScript.ScriptFullName` 自推导仓根、无盘符字面量、各指向自己的目标脚本
  B5 活体正路（★零副作用）：临时根（复制 .vbs + 桩程序 + 复制 venv python）⇒ 三个启动器
     rc==0、无 800A01A8、三个桩标记文件都出现
  B6 活体负路：缺 python 的临时根 ⇒ rc==2（两个 python 启动器）；缺 ps1 ⇒ rc==3
  B7 自保护：交给 cscript 的路径**必须是临时副本**（绝不裸跑仓内真启动器 ——
     `_pipeline_watcher_launch.vbs` 会拉起第二个 watcher、`restart_harness_3080.vbs` 会重启 :3080）

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_launcher_vbs.py
"""
import ast
import ctypes
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
TMP = BASE / "_tmp" / "vbsfix_guard"
LAUNCHERS = ["_deck_detached.vbs", "_pipeline_watcher_launch.vbs", "restart_harness_3080.vbs"]
CSCRIPT = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "cscript.exe"
PASSES, FAILS = [], []
SKIPS = []

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.MultiByteToWideChar.argtypes = [ctypes.c_uint, ctypes.c_ulong, ctypes.c_char_p,
                                    ctypes.c_int, ctypes.c_wchar_p, ctypes.c_int]
_k32.MultiByteToWideChar.restype = ctypes.c_int


def _ansi_text(raw: bytes, cp: int = 0) -> str:
    """按系统代码页解码字节（默认 GetACP()=936；cscript 输出走 GetOEMCP()）。"""
    if not raw:
        return ""
    if not cp:
        cp = _k32.GetACP()
    n = _k32.MultiByteToWideChar(cp, 0, raw, len(raw), None, 0)
    buf = ctypes.create_unicode_buffer(n + 1)
    _k32.MultiByteToWideChar(cp, 0, raw, len(raw), buf, n)
    return buf.value


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def run_cscript(vbs: Path, cwd: Path, timeout=90):
    r = subprocess.run([str(CSCRIPT), "//nologo", str(vbs)], cwd=str(cwd),
                       capture_output=True, timeout=timeout)
    out = _ansi_text(r.stdout or b"", _k32.GetOEMCP()) + _ansi_text(r.stderr or b"", _k32.GetOEMCP())
    return r.returncode, out


def has_800a01a8(text: str) -> bool:
    # ★本地化：cscript 只打中文错误名（十六进制码不会出现在 stderr 里），所以两种判据都收
    return ("800A01A8" in text.upper()) or ("\u7f3a\u5c11\u5bf9\u8c61" in text)


def lf_swallow(raw: bytes) -> int:
    """按 **Windows 系统 ANSI 代码页**解码后「消失的 LF 个数」= 吞换行的实测口径。

    ★必须走 MultiByteToWideChar：Python 的 `cp936` **不复刻** Windows 的 DBCS 配对规则
      （对非法尾字节 0x0A，Python 保留 LF，实测 Windows 吞掉）—— 这正是本链反复踩的
      「拿一个看起来等价的实现替代真实实现」的坑，这里直接用系统实现。
    """
    return raw.count(b"\n") - _ansi_text(raw).count("\n")


def non_ascii(raw: bytes):
    return [i for i, b in enumerate(raw) if b >= 0x80]


def has_bom(raw: bytes) -> bool:
    return raw[:3] == b"\xef\xbb\xbf"


def lone_lf(raw: bytes) -> int:
    return sum(1 for i, b in enumerate(raw) if b == 0x0A and (i == 0 or raw[i - 1] != 0x0D))


def crlf_count(raw: bytes) -> int:
    return raw.count(b"\r\n")


def guard_temp(p: Path) -> None:
    """自保护：任何删除动作只允许发生在 _tmp 下。"""
    assert str(p.resolve()).startswith(str((BASE / "_tmp").resolve())), "拒绝操作 %s" % p


if TMP.exists():
    guard_temp(TMP)
    shutil.rmtree(TMP, ignore_errors=True)
TMP.mkdir(parents=True, exist_ok=True)

print("== R84 组：.vbs 启动器「非 ASCII 吞换行」 ==")
print("-- A 反证：判据必须有判别力（先证明陷阱真的存在、且不是恒红） --")
_probe_bad = TMP / "_a1_trap.vbs"
_probe_bad.write_bytes("' \u6d4b\u8bd5\u6ce8\u91ca\u3002\n".encode("utf-8")
                       + b'Set fso = CreateObject("Scripting.FileSystemObject")\n'
                       + b'WScript.Echo fso.GetParentFolderName("x")\n')
_probe_good = TMP / "_a2_control.vbs"
_probe_good.write_bytes(b"' ascii-only comment\n"
                        + b'Set fso = CreateObject("Scripting.FileSystemObject")\n'
                        + b'WScript.Echo fso.GetParentFolderName("x")\n')
_rc_bad, _out_bad = run_cscript(_probe_bad, TMP)
_rc_good, _out_good = run_cscript(_probe_good, TMP)
check("A1 ★反证：中文注释+LF 在真 cscript 下确实抛 800A01A8",
      has_800a01a8(_out_bad), "rc=%s 吞换行=%d 尾部=%s" % (_rc_bad, lf_swallow(_probe_bad.read_bytes()),
                                                       _out_bad.strip().splitlines()[-1:]))
check("A2 反证：同一结构纯 ASCII 后干净（rc=0 且无 800A01A8）",
      _rc_good == 0 and not has_800a01a8(_out_good), "rc=%s 吞换行=%d" % (_rc_good, lf_swallow(_probe_good.read_bytes())))
check("A3 判据自体：非 ASCII 检测器对 CJK 报真、对 ASCII 报空",
      bool(non_ascii(_probe_bad.read_bytes())) and not non_ascii(_probe_good.read_bytes()))

print("-- B 现状：三个启动器 --")
RAWS = {}
for _fn in LAUNCHERS:
    _p = BASE / "scripts" / _fn
    RAWS[_fn] = _p.read_bytes() if _p.exists() else None
check("B1 三个启动器存在且纯 ASCII（无 BOM）",
      all(RAWS[f] is not None and not non_ascii(RAWS[f]) and not has_bom(RAWS[f]) for f in LAUNCHERS),
      " | ".join("%s nonASCII=%s BOM=%s" % (f, (len(non_ascii(RAWS[f])) if RAWS[f] else "-"),
                                            (has_bom(RAWS[f]) if RAWS[f] else "-")) for f in LAUNCHERS))
check("B2 换行：无裸 LF 且有 CRLF",
      all(RAWS[f] is not None and lone_lf(RAWS[f]) == 0 and crlf_count(RAWS[f]) > 0 for f in LAUNCHERS),
      " | ".join("%s loneLF=%s CRLF=%s" % (f, (lone_lf(RAWS[f]) if RAWS[f] else "-"),
                                           (crlf_count(RAWS[f]) if RAWS[f] else "-")) for f in LAUNCHERS))

_src = (BASE / "scripts" / "install_tasks.py").read_text(encoding="utf-8")
_body = None
for _n in ast.parse(_src).body:
    if isinstance(_n, ast.Assign) and getattr(_n.targets[0], "id", "") == "WATCHER_LAUNCHER_BODY":
        _body = ast.literal_eval(_n.value)
check("B3 install_tasks.WATCHER_LAUNCHER_BODY 存在且纯 ASCII",
      _body is not None and not non_ascii((_body or "").encode("utf-8")),
      "非 ASCII 数=%s" % (len(non_ascii((_body or "\u0000").encode("utf-8"))) if _body is not None else "常量缺失"))
_disk_lf = (RAWS["_pipeline_watcher_launch.vbs"] or b"").decode("ascii", "replace").replace("\r\n", "\n")
check("B3b 生成器常量 == 落盘 _pipeline_watcher_launch.vbs（LF 归一 + 末尾 CRLF 规则）",
      _body is not None and _disk_lf == _body + "\n")
TXT = {f: ((RAWS[f] or b"").decode("ascii", "replace")) for f in LAUNCHERS}
check("B4 三者都按脚本位置自推导仓根、无盘符字面量",
      all("WScript.ScriptFullName" in TXT[f]
          and TXT[f].count("GetParentFolderName") >= 2
          and not re.search(r"[A-Za-z]:\\", TXT[f]) for f in LAUNCHERS))
check("B4b 三者仍指向各自的目标脚本",
      "pipeline_watcher.py" in TXT["_pipeline_watcher_launch.vbs"]
      and "deck_server.py" in TXT["_deck_detached.vbs"]
      and "restart_harness_3080.ps1" in TXT["restart_harness_3080.vbs"])

print("-- B5 活体正路（临时根 + 桩程序，绝不裸跑仓内真启动器） --")
_root = TMP / "root"
(_root / "scripts").mkdir(parents=True, exist_ok=True)
(_root / "deck").mkdir(parents=True, exist_ok=True)
(_root / "logs").mkdir(parents=True, exist_ok=True)
for _f in LAUNCHERS:
    if RAWS[_f] is not None:
        (_root / "scripts" / _f).write_bytes(RAWS[_f])
_marker_py = lambda name: ("import pathlib\npathlib.Path(r'%s').write_text('ok', encoding='utf-8')\n"
                           % (_root / name))
(_root / "scripts" / "pipeline_watcher.py").write_text(_marker_py("proof_pipeline.txt"), encoding="utf-8")
(_root / "deck" / "deck_server.py").write_text(_marker_py("proof_deck.txt"), encoding="utf-8")
(_root / "scripts" / "restart_harness_3080.ps1").write_text(
    "Set-Content -Path '%s' -Value ok -Encoding utf8\n" % (_root / "proof_harness.txt"),
    encoding="utf-8-sig")   # ★必须带 BOM：PS 5.1 无 BOM 时按 ANSI 读 ⇒ 桩里的中文路径会变乱码
# venv 只需 python.exe + pyvenv.cfg（venv 转发器按 pyvenv.cfg 找基础解释器）⇒ 只读复制，不碰真 venv
_venv_ok = False
_src_py = BASE / ".venv" / "Scripts" / "python.exe"
_src_cfg = BASE / ".venv" / "pyvenv.cfg"
if _src_py.exists() and _src_cfg.exists():
    (_root / ".venv" / "Scripts").mkdir(parents=True, exist_ok=True)
    shutil.copy2(_src_py, _root / ".venv" / "Scripts" / "python.exe")
    shutil.copy2(_src_cfg, _root / ".venv" / "pyvenv.cfg")
    _venv_ok = subprocess.run([str(_root / ".venv" / "Scripts" / "python.exe"), "-c", "print(1)"],
                              capture_output=True).returncode == 0
if not _venv_ok:
    SKIPS.append("B5 活体正路（临时 venv python 不可用）")
    print("  [SKIP] B5 活体正路：临时 venv python 不可用（负路 B6 仍在）")
else:
    for _f, _mk in (("_deck_detached.vbs", "proof_deck.txt"),
                    ("_pipeline_watcher_launch.vbs", "proof_pipeline.txt"),
                    ("restart_harness_3080.vbs", "proof_harness.txt")):
        _v = _root / "scripts" / _f
        assert str(_v).startswith(str(TMP))          # B7 自保护：只跑副本
        _rc, _out = run_cscript(_v, _root)
        _deadline = time.time() + 30
        while time.time() < _deadline and not (_root / _mk).exists():
            time.sleep(0.5)
        check("B5 %s 真跑：rc=0、无 800A01A8、桩标记出现" % _f,
              _rc == 0 and not has_800a01a8(_out) and (_root / _mk).exists(),
              "rc=%s marker=%s out=%s" % (_rc, (_root / _mk).exists(), _out.strip()[-90:]))

print("-- B6 活体负路：缺资源必须给非零退出码（不是静默什么也不做） --")
_root2 = TMP / "root_missing"
(_root2 / "scripts").mkdir(parents=True, exist_ok=True)
for _f in ("_deck_detached.vbs", "_pipeline_watcher_launch.vbs"):
    (_root2 / "scripts" / _f).write_bytes(RAWS[_f])
for _f in ("_deck_detached.vbs", "_pipeline_watcher_launch.vbs"):
    _rc, _out = run_cscript(_root2 / "scripts" / _f, _root2)
    check("B6 %s 缺 .venv\\python.exe ⇒ rc=2" % _f, _rc == 2, "rc=%s out=%s" % (_rc, _out.strip()[-90:]))
_root3 = TMP / "root_nops1"
(_root3 / "scripts").mkdir(parents=True, exist_ok=True)
(_root3 / "scripts" / "restart_harness_3080.vbs").write_bytes(RAWS["restart_harness_3080.vbs"])
_rc, _out = run_cscript(_root3 / "scripts" / "restart_harness_3080.vbs", _root3)
check("B6 restart_harness_3080.vbs 缺目标 ps1 ⇒ rc=3", _rc == 3, "rc=%s out=%s" % (_rc, _out.strip()[-90:]))

guard_temp(TMP)
shutil.rmtree(TMP, ignore_errors=True)

print()
print("=" * 64)
print("PASS %d / FAIL %d%s" % (len(PASSES), len(FAILS), ("  [SKIP %d]" % len(SKIPS)) if SKIPS else ""))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)
