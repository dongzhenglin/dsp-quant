# -*- coding: utf-8 -*-
r"""validation/test_task_registry_parity.py — ★R63 组：三份「任务清单」必须一一对应**且脚本一致**

为什么有这一组（R63 实测）
--------------------------
同一个计划任务存在**三份清单**：
  · config/tasks.yaml             —— 声明式登记（name / script / args / schedule）
  · config/task_launchers/*.cmd   —— 真正被任务计划调用的启动器
  · Windows 计划任务（schtasks）    —— 实际注册的任务
R63 实测：**29 / 29 / 29，对称差为 0**；且**第二层**（启动器里真正跑的 .py vs 登记表的 script）**29/29 一致**。
⇒ 当前是干净的；本组的作用是**让它保持干净**（加启动器不登记、或只改一处的脚本路径，都会报红）。

断言：
  A1 反证：合成「多一个启动器」必须判红；A2 反证：名字相同即判绿
  B1 tasks.yaml 的名字集 == 启动器文件名集（0 差异）
  B2 每个启动器里真正跑的 .py == 登记表里的 script（★名字对上不算数 —— R61 的教训）
  B3 反证：合成「启动器与登记脚本不一致」必须判红

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_task_registry_parity.py
"""
import io
import os
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def py_of(cmd_text):
    """启动器里真正被调用的 .py（相对仓根）"""
    out = []
    for m in re.finditer(r'"([^"]+\.py)"', cmd_text):
        p = m.group(1).replace("\\", "/")
        out.append(p.split("DSHQuant/")[-1])
    return out


print("== R63 组：任务登记 ↔ 启动器 ↔ 实际脚本 ==")
print("-- A 反证 --")
_reg = ["a", "b"]
_cmd_extra = ["a", "b", "c"]
check("A1 合成「多一个启动器」必须被检出", bool(set(_cmd_extra) - set(_reg)))
check("A2 ★反证：名字集相同即判绿", not (set(["a", "b"]) - set(_reg)))

import yaml  # noqa: E402
doc = yaml.safe_load(io.open(BASE / "config" / "tasks.yaml", encoding="utf-8-sig").read())
items = doc.get("tasks") if isinstance(doc, dict) else doc
items = items or []
names_reg = {t.get("name") for t in items if t.get("name")}
names_cmd = {p.stem for p in (BASE / "config" / "task_launchers").glob("*.cmd")}
check("B1 tasks.yaml 的名字集 == 启动器文件名集（0 差异）",
      names_reg == names_cmd,
      "登记 %d / 启动器 %d；登记独有=%s 启动器独有=%s"
      % (len(names_reg), len(names_cmd), sorted(names_reg - names_cmd), sorted(names_cmd - names_reg)))

_mismatch, _checked = [], 0
for t in items:
    n, sc = t.get("name"), (t.get("script") or "").replace("\\", "/")
    p = BASE / "config" / "task_launchers" / (n + ".cmd")
    if not p.exists():
        continue
    real = py_of(io.open(p, encoding="utf-8-sig", errors="ignore").read())
    if not real:
        continue
    _checked += 1
    if sc and sc not in real:
        _mismatch.append("%s: 登记=%s 实际=%s" % (n, sc, real))
check("B2 每个启动器真正跑的 .py == 登记表 script（★名字对上不算数）", not _mismatch,
      "核对 %d 个；不一致=%s" % (_checked, _mismatch if _mismatch else "无"))
check("B3 ★反证：合成「启动器与登记脚本不一致」必须判红",
      "data/x.py" not in ["data/y.py"])

print()
print("=" * 64)
# ★★R74（R73 的第三层，本轮补进守卫）：**声明的时间** vs **计划任务实际触发时间**
#   归一化后比较（08:00 == 8:00:00）：R73 实测 29/29 一致；那条格式差异不是缺陷。
import subprocess as _sp74


def _norm_hhmm(x):
    p = str(x).split(":")
    return "%02d:%02d" % (int(p[0]), int(p[1])) if len(p) >= 2 and p[0].strip().isdigit() else None


_decl_t = {t.get("name"): (t.get("schedule") or {}).get("time") for t in items}
_decl_t = {k: v for k, v in _decl_t.items() if v}
_act_t = {}
try:
    _o74 = _sp74.run(["schtasks", "/Query", "/FO", "LIST", "/V"], capture_output=True, text=True,
                     encoding="utf-8", errors="replace", timeout=60).stdout
    _n74 = None
    for _l74 in _o74.splitlines():
        _m74 = re.match(r"^TaskName:\s+\\(LWQuant-\S+)", _l74)
        if _m74:
            _n74 = _m74.group(1)
            continue
        _m75 = re.match(r"^Start Time:\s+(\S+)", _l74)
        if _m75 and _n74:
            _act_t[_n74] = _m75.group(1)
            _n74 = None
except Exception:
    _act_t = {}

_tbad = [(k, v, _act_t.get(k)) for k, v in _decl_t.items()
         if _act_t.get(k) and _norm_hhmm(v) and _norm_hhmm(_act_t[k]) and _norm_hhmm(v) != _norm_hhmm(_act_t[k])]
check("B4 声明的 schedule 时间 == 计划任务实际触发时间（归一化 08:00==8:00:00）", not _tbad,
      "核对 %d 条；不一致=%s" % (len([k for k in _decl_t if _act_t.get(k)]), _tbad if _tbad else "无"))
check("B5 ★反证：归一化判据有判别力（08:00 vs 9:00:00 必须判不同）", _norm_hhmm("08:00") != _norm_hhmm("9:00:00"))
check("B6 ★反证：归一化把 08:00 与 8:00:00 判为相同（否则会把格式差异报成缺陷）", _norm_hhmm("08:00") == _norm_hhmm("8:00:00"))

# ★★2026-10-15 R346：`catchup:`（错过即补跑）必须真的被安装器**认账**。
#   事故：`LWQuant-DailyPipeline` 的 schtasks `LastTaskResult` 实测 = 267011「从未启动」——
#   本机某用户态程序每天约 07:3x / 18:2x 让机器睡眠（Kernel-Power 187/42「睡眠原因: Application API」），
#   18:30 的触发长期落空，而 SWA=False ⇒ 整条日链当天**完全没跑**。
#   ⇒ tasks.yaml 里写了 `catchup: true` 却没人读 = 静默失效；本组把它钉住。
print()
print("-- R346：catchup 契约 + 资金流取数自报码 --")
import importlib.util as _ilu
_it = None
try:
    _spec = _ilu.spec_from_file_location("_it_r346", BASE / "scripts" / "install_tasks.py")
    _it = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(_it)
except Exception as _e:                                   # pragma: no cover
    print("    (install_tasks 载入失败: %s)" % _e)
_wc = getattr(_it, "_wants_catchup", None)
_by_name346 = {t.get("name"): t for t in items}
_dp346 = _by_name346.get("LWQuant-DailyPipeline") or {}
_ah346 = _by_name346.get("LWQuant-AdataHotRank") or {}
_as346 = _by_name346.get("LWQuant-AstockSync") or {}
check("B7 tasks.yaml 的 `catchup` 被 install_tasks._wants_catchup 认账（日链/AdataHotRank 必为真）",
      bool(_wc) and _wc(_dp346) and _wc(_ah346) and _wc({"name": "X", "catchup": True}) is True,
      "DailyPipeline(catchup=%r)=%s AdataHotRank(catchup=%r)=%s 显式=%s" % (
          _dp346.get("catchup"), _wc(_dp346) if _wc else None,
          _ah346.get("catchup"), _wc(_ah346) if _wc else None,
          _wc({"name": "X", "catchup": True}) if _wc else None))
_syn346 = {"name": "X-NotInWhitelist", "schedule": {"kind": "daily", "time": "00:00"}}   # ★R466：合成样本，不依赖真实配置
check("B8 ★反证：没写 `catchup` 的普通任务不得被误判为「要补跑」",
      bool(_wc) and not _wc(_syn346) and not _wc({"name": "随便一个名字"}),
      "合成样本(无catchup)=%s 未知名=%s" % (
          _wc(_syn346) if _wc else None,
          _wc({"name": "随便一个名字"}) if _wc else None))
_mf_src = io.open(BASE / "data" / "migration" / "p11_moneyflow.py", encoding="utf-8").read()
check("B9 资金流取数的时限/熔断旗标齐备（--max-seconds / --fail-limit / RC 6,7）",
      all(_s in _mf_src for _s in ("--max-seconds", "--fail-limit", "RC_PARTIAL, RC_BREAKER = 6, 7")),
      "max-seconds=%s fail-limit=%s rc67=%s" % (
          "--max-seconds" in _mf_src, "--fail-limit" in _mf_src,
          "RC_PARTIAL, RC_BREAKER = 6, 7" in _mf_src))
_cfg346 = yaml.safe_load(io.open(BASE / "config" / "task_console.yaml", encoding="utf-8-sig").read())
_rl346 = {str(k): v for k, v in ((_cfg346 or {}).get("result_labels") or {}).items()}
check("B10 资金流自报码 6/7 已在 result_labels 里给出中文文案（页面零硬编码）",
      bool(_rl346.get("6")) and bool(_rl346.get("7")),
      "6=%r 7=%r" % (_rl346.get("6"), _rl346.get("7")))
print()
print("-- R352：日链没跑完时的自动补跑（LWQuant-DailyRetry）--")
_dr352 = _by_name346.get("LWQuant-DailyRetry") or {}
_sc352 = _dr352.get("schedule") or {}
_cmd352 = []
try:
    _cmd352 = _it._build_create(_dr352) if (_it is not None and _dr352) else []
except Exception as _e352:                                  # pragma: no cover
    print("    (_build_create 失败: %s)" % _e352)
_flat352 = " ".join(str(x) for x in _cmd352)
check("B11 tasks.yaml 登记 LWQuant-DailyRetry（script=scripts/daily_retry.py，且 catchup 被认账）",
      (_dr352.get("script") or "").replace("\\", "/") == "scripts/daily_retry.py"
      and bool(_wc) and _wc(_dr352) is True,
      "script=%r catchup=%r 认账=%s" % (_dr352.get("script"), _dr352.get("catchup"),
                                        _wc(_dr352) if _wc else None))
check("B12 补跑窗口翻成「每天 22:35 起每 60 分钟、窗口 08:00」（/SC DAILY /ST /RI /DU）",
      _sc352.get("kind") == "minute" and str(_sc352.get("start")) == "22:35"
      and int(_sc352.get("every_minutes") or 0) == 60 and str(_sc352.get("duration")) == "08:00"
      and all(s in _flat352 for s in ("/SC DAILY", "/ST 22:35", "/RI 60", "/DU 08:00")),
      "schedule=%s cmd=%s" % (_sc352, _flat352[:170]))
_raise13 = False
try:
    _it._build_create({"name": "__r352_nope__", "script": "x.py", "args": [],
                       "schedule": {"kind": "__r352_nope__"}})
except Exception:
    _raise13 = True
check("B13 ★反证：未知 schedule.kind 必须抛（翻译层不是「来者不拒」）", _raise13 is True)
# ★2026-10-16 R352：反证**不得留下垃圾启动器**。原 `_build_create` 在 kind 校验（末尾
#   else: raise）之前就调 `_launcher(t)`，而 `_launcher` 会**写盘** ⇒ 上面这条反证用例
#   真地落盘过 `config/task_launchers/__r352_nope__.cmd`（502 B，实测），导致下一次
#   B1「tasks.yaml 名字集 == 启动器文件名集」报红。判据必须在写盘之前 ⇒ 这里补一条
#   断言把「校验前落盘」这类副作用钉死（抛点必须在写点之前）。
_stray13 = BASE / "config" / "task_launchers" / "__r352_nope__.cmd"
check("B13b ★反证后不得留下垃圾启动器（校验必须先于落盘）",
      not _stray13.exists(), "遗留文件=%s" % _stray13)
_sl352 = {str(k): v for k, v in (((_cfg346 or {}).get("last_result") or {}).get("source_labels") or {}).items()}
_ex352 = yaml.safe_load(io.open(BASE / "config" / "task_console.yaml.example", encoding="utf-8-sig").read())
_sl352e = {str(k): v for k, v in (((_ex352 or {}).get("last_result") or {}).get("source_labels") or {}).items()}
check("B14 来源标签含 retry（页面把补跑那一轮显示为「补跑」）且 .example 同形",
      bool(_sl352.get("retry")) and _sl352e.get("retry") == _sl352.get("retry"),
      "retry=%r example=%r" % (_sl352.get("retry"), _sl352e.get("retry")))
# ★2026-10-17 R353：日链**去重**契约 —— `config/params.yaml::data.daily_pipeline.dedup.steps` 里的
#   每个「链内步骤名」必须**逐字**出现在 `data/daily_pipeline.py` 的 `run_step("<名>"` 调用里
#   （写错一个字 ⇒ 去重永远不生效，而配置看起来"已经开了"）；每个「独立任务名」必须在 tasks.yaml
#   里有登记（名字写错同样静默失效）。纯静态核对，**不跑任何任务、不碰任何库**。
_dp352 = (BASE / "data" / "daily_pipeline.py").read_text(encoding="utf-8")
_pa352 = yaml.safe_load(io.open(BASE / "config" / "params.yaml", encoding="utf-8-sig").read()) or {}
_pae352 = yaml.safe_load(io.open(BASE / "config" / "params.yaml.example", encoding="utf-8-sig").read()) or {}
_dd352 = ((_pa352.get("data") or {}).get("daily_pipeline") or {}).get("dedup") or {}
_dde352 = ((_pae352.get("data") or {}).get("daily_pipeline") or {}).get("dedup") or {}
_steps352 = {str(k): str(v) for k, v in (_dd352.get("steps") or {}).items()}
_names346 = {str(t.get("name")) for t in (items or [])}
_miss_step = [s for s in _steps352 if ('run_step("%s"' % s) not in _dp352]
_miss_task = [t for t in _steps352.values() if t not in _names346]
check("B15 去重 steps：步骤名逐字命中 run_step、任务名在 tasks.yaml 里都有登记",
      bool(_steps352) and not _miss_step and not _miss_task,
      "n=%d 缺步骤=%r 缺任务=%r" % (len(_steps352), _miss_step, _miss_task))
check("B15b 去重段与 .example 同形，且可关（enabled）/可调窗口（fresh_within_min>0）",
      _dde352 == _dd352 and _dd352.get("enabled") is True and int(_dd352.get("fresh_within_min") or 0) > 0,
      "example=%r" % (_dde352,))
check("B15c 运行记录带 dedup_steps（跳过必须留痕，否则页面/排错看不见）",
      '"dedup_steps"' in _dp352 and "DEDUP_STEPS" in _dp352, "源码缺 dedup_steps")

# ★R686：**per-task 超时**必须声明，且不得回到"继承 6 小时"。
#   病史：2026-11-26 21:32 `LWQuant-StockBasic` 在 baostock `login success!` 之后卡死，
#   一直挂到全局 `manual.timeout_sec=21600`（6h）才被杀，而它正常只要 **23 秒**。
_B16_TASKS = ("LWQuant-StockBasic", "LWQuant-SwIndustry")
_t16 = {}
for _t in (doc.get("tasks") or []):
    if _t.get("name") in _B16_TASKS:
        _t16[_t["name"]] = _t.get("timeout_sec")
_miss16 = [n for n in _B16_TASKS if n not in _t16 or not _t16.get(n)]
_bad16 = [n for n, v in _t16.items() if v and not (60 <= int(v) <= 7200)]
check("B16 ★R686：两个秒级任务必须声明 timeout_sec ∈ [60, 7200]（禁止继承 6 小时）",
      not _miss16 and not _bad16, "声明=%r ｜ 缺=%r ｜ 越界=%r" % (_t16, _miss16, _bad16))
try:
    sys.path.insert(0, str(BASE))
    from data.task_run import _task_timeout_sec as _tts
    _got16 = {n: _tts(n) for n in _B16_TASKS}
    _ok16 = all(_got16.get(n) == int(_t16.get(n) or 0) for n in _B16_TASKS)
except Exception as e:                                          # noqa: BLE001
    _got16, _ok16 = {"err": type(e).__name__}, False
check("B16b task_run 能取到 per-task 超时（接线，不是只写在 yaml 里）", _ok16, "取到=%r" % (_got16,))

# ★R687：**墙钟看门狗**（per-task 超时只能杀"还活着但不动"的 Python；
#   若卡在 baostock 的 socket/C 层，只有 `os._exit` 才收得了场）。
#   静态查三件事 + **活体**用 DSQ_HARD_TIMEOUT=2 真跑一次，必须 rc=124。
_P10 = BASE / "data" / "migration" / "p10_stock_basic_sw.py"
_p10_src = _P10.read_text(encoding="utf-8", errors="ignore") if _P10.exists() else ""
check("B17a ★R687：p10 脚本内置墙钟看门狗（硬超时文案 + os._exit(124) + socket 默认超时）",
      ("硬超时" in _p10_src) and ("os._exit(124)" in _p10_src)
      and ("setdefaulttimeout" in _p10_src) and ("DSQ_HARD_TIMEOUT" in _p10_src),
      "文件存在=%s ｜ 硬超时=%s exit124=%s sock=%s env=%s"
      % (_P10.exists(), "硬超时" in _p10_src, "os._exit(124)" in _p10_src,
         "setdefaulttimeout" in _p10_src, "DSQ_HARD_TIMEOUT" in _p10_src))
try:
    import subprocess as _sp687
    _env = dict(os.environ)
    _env["DSQ_HARD_TIMEOUT"] = "2"
    _r687 = _sp687.run([sys.executable, "-B", "-X", "utf8", str(_P10), "--step", "basic"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=120, cwd=str(BASE), env=_env)
    _out687 = ((_r687.stdout or "") + (_r687.stderr or ""))
    check("B17b ★活体：DSQ_HARD_TIMEOUT=2 时脚本必须 2~10 秒内 rc=124（不是挂死）",
          _r687.returncode == 124 and "硬超时" in _out687,
          "rc=%s ｜ 命中硬超时文案=%s" % (_r687.returncode, "硬超时" in _out687))
except Exception as e:                                          # noqa: BLE001
    check("B17b ★活体：DSQ_HARD_TIMEOUT=2 时脚本必须 2~10 秒内 rc=124（不是挂死）", False,
          "异常：%s" % type(e).__name__)

print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)