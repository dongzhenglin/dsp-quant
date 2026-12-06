# -*- coding: utf-8 -*-
r"""validation/test_harness_kernel.py — ★R371 控制—Deepharness 统一内核 + 技能移植守卫

背景（2026-11-21 业主）
-----------------------
「请将 dshquant 中的控制—Deepharness 使用与本系统统一内核或引擎，本系统更新时
 dshquant 中的控制—Deepharness 能同步更新……将一些技能移植到本系统，将本系统
 的一些功能共享给控制—Deepharness。」

修复前：DSHQuant 的 harness/node_modules 固定 0.2.0-rc.2，桌面版 app.asar 已是
0.2.2-rc.5；控制页看得到会话却用不上桌面版的新能力，桌面升级也不会传导。

本守卫钉住四条事实：
  A 内核解析：桌面 app.asar 优先（读 asar 头拿版本，不解包）、随包回退、启动参数；
  B 桥接迁移：0.2.2 移除 agents.roots()/startContinuable(persona)，必须用
    agents.list()+subagents.rootOf、startActivation+Agent Preset、listDescendants；
  C 技能移植：桌面 DSH_HOME/skills 下 13 个量化/研究技能可被 skill-filesystem 发现；
  D 登记：本组进 validation/README.md 与 test_stress_suites.py。

★C 组是「本机集成状态」守卫：换机/新克隆需先按 docs/HARNESS接入.md §7.4 执行移植，
  否则 C1/C2 会红（这是有意的，避免"文档说迁了、实际没迁"）。

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_harness_kernel.py
"""
import json
import os
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE / "scripts"))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== R371 组：统一内核 / 桥接 0.2.2 / 技能移植 ==")
import harness_kernel as hk                                        # noqa: E402

ki = hk.kernel_info()
check("A1 内核可解析：mode∈{desktop,bundled}，version/bin 非空，compat∈{tested,untested}",
      ki.get("mode") in ("desktop", "bundled") and bool(ki.get("version")) and bool(ki.get("bin"))
      and ki.get("compat") in ("tested", "untested"),
      "mode=%s version=%s compat=%s" % (ki.get("mode"), ki.get("version"), ki.get("compat")))

if ki.get("mode") == "desktop":
    asar = Path(ki.get("asar") or "")
    pkg = hk.asar_read_json(asar, "dsh/node_modules/@deepseek-ai/dsh/package.json") if asar.is_file() else None
    check("A2 桌面共享：exe/app.asar 存在、bin 在 asar 内、shared=True、asar 内版本与解析一致",
          Path(ki.get("exe") or "").is_file() and asar.is_file() and "app.asar" in ki.get("bin", "")
          and ki.get("shared") is True and isinstance(pkg, dict) and pkg.get("version") == ki.get("version"),
          "exe=%s asar=%s pkg=%s" % (ki.get("exe"), asar, (pkg or {}).get("version")))
else:
    pkg_json = BASE / "harness" / "node_modules" / "@deepseek-ai" / "dsh" / "package.json"
    check("A2 随包回退：bin 在 harness/node_modules、shared=False、package.json 版本一致",
          (BASE / "harness" / "node_modules" / "@deepseek-ai" / "dsh" / "lib" / "bin.js").is_file()
          and ki.get("shared") is False and pkg_json.is_file()
          and json.loads(pkg_json.read_text(encoding="utf-8")).get("version") == ki.get("version"),
          "bin=%s" % ki.get("bin"))

spec = hk.launch_spec(ki)
check("A3 启动规格：web --no-open --host 127.0.0.1；DSH_HOME=harness/home；ELECTRON_RUN_AS_NODE=1",
      spec["argv"][2:] == ["web", "--no-open", "--host", "127.0.0.1"]
      and spec["env"].get("DSH_HOME") == str(BASE / "harness" / "home")
      and spec["env"].get("ELECTRON_RUN_AS_NODE") == "1",
      "argv_tail=%s" % spec["argv"][2:])

_old = os.environ.get("DSQ_HARNESS_KERNEL")
os.environ["DSQ_HARNESS_KERNEL"] = "bundled"
bk = hk.kernel_info()
if _old is None:
    os.environ.pop("DSQ_HARNESS_KERNEL", None)
else:
    os.environ["DSQ_HARNESS_KERNEL"] = _old
check("A4 强制 bundled 反证：mode=bundled 且 bin 落在 harness/node_modules（不是桌面 asar）",
      bk.get("mode") == "bundled" and "harness" in bk.get("bin", "") and "app.asar" not in bk.get("bin", ""),
      "mode=%s bin=%s" % (bk.get("mode"), bk.get("bin")))

check("A5 反证：非 asar 文件必须解析失败（避免把 VERSION 当内核头）",
      hk._asar_header(BASE / "VERSION") is None)

bridge = (BASE / "harness" / "home" / "profiles" / "web" / "plugins" / "dsq-quant-bridge.js").read_text(encoding="utf-8")
check("B1 桥接已迁移 0.2.2：liveRoots / agents.list+rootOf / startActivation / listDescendants / zstdAsync",
      all(t in bridge for t in ("function liveRoots()", "agents.list", "subagents.rootOf",
                                "startActivation", "listDescendants", "zstdAsync")),
      "missing=%s" % [t for t in ("function liveRoots()", "agents.list", "subagents.rootOf",
                                  "startActivation", "listDescendants", "zstdAsync") if t not in bridge])

check("B2 桥接使用 Agent Preset 承载 persona（0.2.1+ 已移除 request.persona/toolFilter）",
      "agentPreset: NIU_PRESET" in bridge and "const NIU_PRESET = 'niu-persona'" in bridge)

patch = (BASE / "harness" / "home" / "profiles" / "web" / "cordis.patch.yml").read_text(encoding="utf-8")
check("B3 profile patch 声明 preset-niu-persona（insert 层，id=niu-persona）",
      "preset-niu-persona" in patch and "id: niu-persona" in patch and "dsh-agent-preset" in patch)

SKILLS = [
    "alpha-gpt-factor-mining", "alpha-gpt-researcher", "backtest-acceptance",
    "factor-mining-workflow", "hithink-finance",
    "niu-san-chaoguyangjia", "niu-san-chenxiaoqun", "niu-san-distillation",
    "niu-san-fengliu", "niu-san-linyuan", "niu-san-zhangmengzhu", "niu-san-zhaolaoge",
    "uzi-investor-panel",
]
skills_home = Path.home() / ".dsh" / "skills"
missing = [n for n in SKILLS if not (skills_home / n / "SKILL.md").is_file()]
check("C1 桌面 DSH_HOME/skills 已移植 13 个量化/研究技能（skill-filesystem 的用户根）",
      not missing, "missing=%s home=%s" % (missing, skills_home))

bad_front = []
for n in SKILLS:
    p = skills_home / n / "SKILL.md"
    if not p.is_file():
        continue
    head = p.read_text(encoding="utf-8", errors="replace")[:400]
    if ("name: " + n) not in head or "description:" not in head:
        bad_front.append(n)
check("C2 每个 SKILL.md 的 frontmatter name/description 完整（可被 scanner 识别）",
      not bad_front, "bad=%s" % bad_front)

manifest = skills_home / ".dshquant-migration.json"
check("C3 迁移清单存在：source 指向 assets/skills，且记录排除项（a-stock-data 430KB 等）",
      manifest.is_file() and "assets" in manifest.read_text(encoding="utf-8")
      and "a-stock-data" in manifest.read_text(encoding="utf-8"))

readme = (BASE / "validation" / "README.md").read_text(encoding="utf-8")
suites = (BASE / "validation" / "test_stress_suites.py").read_text(encoding="utf-8")
check("D1 本组已登记 validation/README.md 与 test_stress_suites.py SUITES",
      "test_harness_kernel.py" in readme and "test_harness_kernel.py" in suites)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)
