# -*- coding: utf-8 -*-
r"""validation/test_skills_sync.py — 技能双副本一致性守卫（★2026-11-17）

为什么有这一组
--------------
本仓有两份技能副本：
  · 仓库维护源：`assets/skills/<name>/SKILL.md`
  · 运行时实际加载：`harness/home/skills/<name>/SKILL.md`（`data.astock_skill.skill_path()`
    优先 DSH_HOME，所以 **改 assets 不一定生效**）

2026-11-17 实测教训：修 `a-stock-data` 的腾讯逐笔判据，改了 `assets/skills` **不生效** ——
运行时读的是 `harness/home/skills` 里 **2026-10-05 的旧副本**，白排查一轮。同步后才发现。
这类"双副本漂移"没有守卫盯着就会反复发生：改了 A 以为是 A，跑的是 B。

断言
----
  A1 反证：临时目录里两份内容不同 → 必须被判漂移
  A2 反证：两份内容相同 → 必须判绿
  B1 真仓：所有「两边都有」的技能 SKILL.md 必须**逐字节一致**
  B2 真仓：只在 assets 有、home 没有的技能 ⇒ 也算漂移（维护源没部署到运行时）
  B3 真仓：只在 home 有（用户自装）⇒ 只打印信息，不判红
  D1 普查非空

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_skills_sync.py
"""
from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
ASSETS = BASE / "assets" / "skills"
HOME = BASE / "harness" / "home" / "skills"

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def diff_pairs(assets: Path, home: Path):
    """返回 (漂移列表[(name, why)], 只在home的列表, 参与比较数)。"""
    drift, only_home, n = [], [], 0
    for a in sorted(assets.glob("*/SKILL.md")):
        name = a.parent.name
        h = home / name / "SKILL.md"
        if not h.exists():
            drift.append((name, "only-in-assets"))
            continue
        n += 1
        sa, sh = _sha(a), _sha(h)
        if sa != sh:
            drift.append((name, "content-diff sha %s.. vs %s.." % (sa[:8], sh[:8])))
    for h in sorted(home.glob("*/SKILL.md")):
        if not (assets / h.parent.name / "SKILL.md").exists():
            only_home.append(h.parent.name)
    return drift, only_home, n


def main() -> int:
    print("== A 反证：判据本身有鉴别力 ==")
    with tempfile.TemporaryDirectory(prefix="skills_sync_") as td:
        t = Path(td)
        (t / "assets" / "s1").mkdir(parents=True)
        (t / "home" / "s1").mkdir(parents=True)
        (t / "assets" / "s1" / "SKILL.md").write_text("v2\n", encoding="utf-8")
        (t / "home" / "s1" / "SKILL.md").write_text("v1\n", encoding="utf-8")
        d1, _, n1 = diff_pairs(t / "assets", t / "home")
        check("A1 内容不同 → 必须判漂移", len(d1) == 1 and n1 == 1, d1)
        (t / "home" / "s1" / "SKILL.md").write_text("v2\n", encoding="utf-8")
        d2, _, _ = diff_pairs(t / "assets", t / "home")
        check("A2 内容相同 → 必须判绿", not d2, d2)
        (t / "assets" / "s2").mkdir(parents=True)
        (t / "assets" / "s2" / "SKILL.md").write_text("x\n", encoding="utf-8")
        d3, _, _ = diff_pairs(t / "assets", t / "home")
        check("A3 只在 assets → 必须判漂移", any(n == "s2" for n, _ in d3), d3)

    print("== B 真仓普查 ==")
    check("D1 真仓有技能目录（assets 与 home 都存在）",
          ASSETS.is_dir() and HOME.is_dir(), "%s / %s" % (ASSETS.name, HOME.name))
    drift, only_home, n = diff_pairs(ASSETS, HOME)
    check("B1/B2 双副本逐字节一致（含「只在 assets」）", not drift,
          "漂移=%s" % (drift[:6] or "无"))
    # ★B3 没有"对错"判据（用户自装技能是合法的）⇒ 按仓库约定只打印，不写 check
    #   （`test_assertion_strength.py` C1 会判恒真断言为 vacuous）。
    print("  --  B3 只在 home 的技能（信息，不判红）：%s" % (only_home or "无"))
    print("  --  参与比较 %d 个技能；只在 home：%s" % (n, only_home or "无"))

    print()
    print("=" * 64)
    print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
    for f in FAILS:
        print("   XX " + f)
    return 1 if FAILS else 0


if __name__ == "__main__":
    raise SystemExit(main())
