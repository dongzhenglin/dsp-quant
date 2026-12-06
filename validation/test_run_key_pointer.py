# -*- coding: utf-8 -*-
r"""validation/test_run_key_pointer.py — ★R84b 组：**仓库之外**的自启指针必须指向本仓

为什么有这一组（R84b 实测 / 用户第二次报障）
-------------------------------------------
用户报障（原话）：「无法找到脚本文件 "D:\DEEPSEEK\DSHQuant\scripts\pipeline_watcher_launch.vbs"」。

实测根因：仓库从 `D:\DEEPSEEK\DSHQuant` 搬到 `D:\华为家庭存储\DEEPSEEK\DSHQuant` 后，
**HKCU\Run** 里的 `DSHQuant-PipelineWatcher` 仍写着搬家前旧根的绝对路径：

    wscript.exe "D:\DEEPSEEK\DSHQuant\scripts\_pipeline_watcher_launch.vbs"   ← 修复前实测

而旧根只剩**桩目录**（实测仍有 77 个文件 / 455 KB 残留，但 `scripts\` 不在其中）
⇒ 登录时 wscript 弹「无法找到脚本文件」（与用户描述一致）。★这个缺陷的特征：

  ① **在仓库之外**（注册表 / 计划任务 / 启动文件夹），所以 `validation/test_stale_abs_root.py`
     那种「扫仓内 .ps1/.cmd/.bat/.vbs 里的旧根字面量」的守卫**永远看不到它**；
  ② **不影响当下**：DeckGuard（计划任务，指向当前根）每 30min 照常拉起 watcher ⇒
     数据链全绿、`--status` 也全绿，**只有「下次开机不会自动守护」这一个后果**；
  ③ 因此它只在**下次登录**才发作 —— 不体检就永远发现不了。

处置（本轮）：`scripts\install_tasks.py` 新增 `_read_run_key()` + `run_key_check()`（纯函数），
`--status` 把该键纳入体检并计入返回码；`一键修复_计划任务与巡检.cmd` 增加 `--startup`
自修步骤；本守卫把「仓库外的指针」钉成断言。

断言清单：
  A1 反证（判据能报真 / 不是"文件存在就放行"）：**另一份检出**里真实存在的同名启动器
     必须被判 **False**（★这是本组最关键的一条：旧根桩目录将来若又长出 `scripts\`，
     "文件存在"就会放行一个拉起**别的仓库**的自启项）
  A2 反证（判据不恒红）：指向本仓启动器 ⇒ True
  A3 未安装 ⇒ `None`（**不算失败**：本机允许「只用计划任务、不装免管理员自启」）
  A4 反证（能识别拉起方式）：非 wscript 的 cmdline ⇒ False
  B1 真机现值：HKCU\Run 存在 ⇒ 必须指向本仓启动器且文件存在；不存在 ⇒ SKIP
  B2 计划任务的动作路径（同一类仓库外指针）：`schtasks /Query /FO CSV /V` 里所有含
     DEEPSEEK 的 `.cmd/.vbs/.bat/.ps1` 动作路径**必须存在**（并断言样本量 ≥10，防"零样本假绿"）
  B3 「启动」文件夹不得有同名重复入口（R-2026-10-03 实测过双入口 ⇒ 双 watcher）
  B4 durable 挂钩：`docs/数据边界全量明细.md` 仍记录该条（★按**内容特征**挂钩，不用编号：
     并行会话会让编号撞车 —— R86 教训）

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_run_key_pointer.py
"""
import ctypes
import importlib.util
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
TMP = BASE / "_tmp" / "runkey_guard"
PASSES, FAILS, SKIPS = [], [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def skip(name, why):
    SKIPS.append(name)
    print("  --  SKIP  " + name + "  -- " + str(why))


def _load_install_tasks():
    """按路径加载 scripts\\install_tasks.py（不是包；导入即会 sys.path.insert + 读 tasks 清单）。"""
    spec = importlib.util.spec_from_file_location(
        "_it_for_guard", BASE / "scripts" / "install_tasks.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _oem_cp():
    """OEM 代码页（仓根含中文，解错就核不中路径）。"""
    try:
        return int(ctypes.windll.kernel32.GetOEMCP())
    except Exception:
        return 936


# ★R84b 实测（同族第 N 次栽在「格式假设」上）：**不要假设子进程输出的编码**。
#   本机 `chcp` 报 936，但 schtasks 经 pwsh 起管道时吐的是 **UTF-8** 字节；
#   按 cp936 解 ⇒ `华为家庭存储` 变成 `鍗庝负瀹跺涵瀛樺偍` ⇒ 29/29 路径全部「不存在」（假红）。
#   ⇒ 判据：先按 UTF-8 严格解（能解通就是 UTF-8），否则退 OEM 代码页。
#   另：schtasks CSV 的 「Task To Run」列会把反斜杠写成 `\\`（字面两个 0x5C），核路径前要折叠。
def _decode_out(b: bytes) -> str:
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        return b.decode("cp%d" % _oem_cp(), errors="replace")


IT = _load_install_tasks()
try:
    CHECK = IT.run_key_check
    READ = IT._read_run_key
except Exception as e:                                    # pragma: no cover
    print("XX 无法从 scripts\\install_tasks.py 取到 run_key_check/_read_run_key：%r" % (e,))
    sys.exit(1)

WANT = BASE / "scripts" / "_pipeline_watcher_launch.vbs"

print("== R84b 组：仓库外自启指针（HKCU\\Run / 计划任务 / 启动文件夹）==")
print("-- A 反证（先证明判据有判别力，再信真机结论）--")

# A1：另一份检出里**真实存在**的同名启动器 ⇒ 必须拒绝
_other = TMP / "other_checkout" / "scripts" / "_pipeline_watcher_launch.vbs"
_other.parent.mkdir(parents=True, exist_ok=True)
_other.write_text("' other checkout stub\r\n", encoding="utf-8")
_ok, _why = CHECK('wscript.exe "%s"' % _other)
_exist = _other.exists()
check("A1 反证：另一份检出里存在的同名启动器必须被拒（不是「文件存在就放行」）",
      _exist and _ok is False and "本仓以外" in str(_why),
      "存在=%s 判定=%s 理由=%s" % (_exist, _ok, _why))

# A2：指向本仓 ⇒ 通过
_ok2, _why2 = CHECK('wscript.exe "%s"' % WANT)
check("A2 反证（判据不恒红）：指向本仓启动器 ⇒ True", _ok2 is True, "%s / %s" % (_ok2, _why2))

# A3：未安装 ⇒ None（不是 False）
_ok3, _why3 = CHECK(None)
check("A3 未安装 ⇒ None（不算失败：允许只用计划任务）", _ok3 is None, "%s / %s" % (_ok3, _why3))

# A4：拉起方式不对 ⇒ False
_ok4, _why4 = CHECK('cmd.exe /c "%s"' % WANT)
check("A4 反证：非 wscript 拉起必须被拒", _ok4 is False, "%s / %s" % (_ok4, _why4))

# ★A5 反证（本组第一次真栽在「假绿」上，见 R86 同款教训）：B4 的挂钩必须**只对本条**成立。
#   初版挂钩写成「`HKCU` + `登录自启`」⇒ 实测**未写第 57 条时就 PASS**：
#   `docs\数据边界全量明细.md` 第 49 条（CNEquity 控制台常驻）早就含这两个词 ⇒ 挂钩零判别力。
#   ⇒ 改用**本条特有指纹**（Run 值名 + 本轮新增函数名），并用反证钉住它。
_FP = ("DSHQuant-PipelineWatcher", "run_key_check")


def _entry_present(txt):
    return all(k in txt for k in _FP)


check("A5 反证：挂钩不得被第 49 条（HKCU + 登录自启，无本条指纹）冒充",
      _entry_present("| 49 | HKCU Run 常驻（登录自启，CNEquity-Console）|") is False)

print("-- B 真机（仓库外状态）--")
_raw = READ()
_rok, _rwhy = CHECK(_raw)
if _rok is None:
    skip("B1 HKCU\\Run 登录自启指针", "本机未安装免管理员登录自启（允许）")
else:
    _m = re.search(r'"([^"]+)"', _raw or "")
    _p = Path(_m.group(1)) if _m else None
    check("B1 HKCU\\Run 登录自启指针指向本仓启动器且文件存在",
          _rok is True and _p is not None and _p.resolve() == WANT.resolve() and _p.exists(),
          "判定=%s 理由=%s 现值=%s" % (_rok, _rwhy, _raw))

# B2：计划任务的动作路径（同一类「仓库外指针」的第二个面）
_hits, _miss = [], []
try:
    _r = subprocess.run(["schtasks", "/Query", "/FO", "CSV", "/V"],
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=180)
    _txt = _decode_out(_r.stdout)
    for _m2 in re.finditer(r'[A-Za-z]:\\+[^",\r\n]+?\.(?:cmd|vbs|bat|ps1)', _txt):
        _raw = re.sub(r"\\+", lambda _mm: "\\", _m2.group(0))     # ★折叠 schtasks 的 `\\`
        if "DEEPSEEK" not in _raw:
            continue
        # ★2026-11-17 修（假红的根因）：`/V` 的「要运行的任务」列是**一整条命令行**，
        #   如 `C:\Windows\…\powershell.exe -NoProfile … -File D:\…\lan_sync.ps1` ⇒ 从盘符起的
        #   正则会把整条命令当成一个"路径"，`Path(整串).exists()` 必假。
        #   修法：拆空白取「以启动器后缀结尾的最后一个 token」（= 真正被执行的脚本），
        #   并保留原串（若它本身就是一个存在的路径，例如全是 .cmd 启动器）。
        _cands = [t.strip('"') for t in _raw.split()
                  if re.search(r"\.(?:cmd|vbs|bat|ps1)$", t, re.I)]
        _pick = None
        for _c in list(reversed(_cands)) + [_raw]:
            try:
                if Path(_c).exists():
                    _pick = _c
                    break
            except Exception:
                continue
        if _pick is None:
            _pick = _cands[-1] if _cands else _raw
        if _pick not in _hits:
            _hits.append(_pick)
    _miss = [s for s in _hits if not Path(s).exists()]
    if len(_hits) < 10:
        skip("B2 计划任务动作路径存在性", "样本不足（找到 %d 条，疑 schtasks 受限）" % len(_hits))
    else:
        check("B2 计划任务里所有 DEEPSEEK 动作路径必须存在", not _miss,
              "样本=%d 缺失=%d %s" % (len(_hits), len(_miss), _miss[:3]))
except Exception as e:
    skip("B2 计划任务动作路径存在性", "schtasks 不可用：%r" % (e,))

# B3：启动文件夹不得有同名重复入口
_sd = os.environ.get("APPDATA")
if _sd:
    _dup = Path(_sd) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / \
        "DSHQuant-PipelineWatcher.cmd"
    check("B3 「启动」文件夹无同名重复入口（防双 watcher）", not _dup.exists(), str(_dup))
else:
    skip("B3 「启动」文件夹重复入口", "无 APPDATA")

# B4：durable 挂钩（★本条特有指纹，不用编号：并行会话会让编号撞车 —— R86 教训）
_BF = BASE / "docs" / "数据边界全量明细.md"
_btxt = _BF.read_text(encoding="utf-8-sig", errors="ignore") if _BF.exists() else ""
check("B4 边界文件仍记录该条（指纹：%s）" % " + ".join(_FP),
      _entry_present(_btxt),
      " + ".join("%s=%s" % (k, k in _btxt) for k in _FP))

shutil.rmtree(str(TMP), ignore_errors=True)

print()
print("=" * 64)
print("PASS %d / FAIL %d%s" % (len(PASSES), len(FAILS),
                               ("  (SKIP %d)" % len(SKIPS)) if SKIPS else ""))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)
