# -*- coding: utf-8 -*-
r"""validation/test_skills_mirror_parity.py — 技能副本一致性（R245 建，R251 扩展为目录树）。

背景：技能目录是三层结构（R244 判明）：上游 = 用户级 .dsh/skills；镜像 = harness/home/skills 与 assets/skills。

★R251 扩展原因：R250 发现 references/trial-findings.md 的旧根差异**守卫看不见**（旧版只比 SKILL.md）
  ⇒ 本版改为**逐文件比对整棵技能目录树**（不只 SKILL.md）。
  ★镜像独有文件**只报告不判红**（与 scripts/sync_skills.py 口径一致：上游是事实来源，镜像独有不动）。

运行：
    & .\.venv\Scripts\python.exe -B -X utf8 validation\test_skills_mirror_parity.py
退出码：全绿 0；红非 0（上游不存在时只跑 A0 并退出 0，但打印说明）。
r"""
import hashlib
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
UPSTREAM = Path(r"C:\Users\Administrator\.dsh\skills")
MIRRORS = [("assets", BASE / "assets" / "skills"),
           ("harness", BASE / "harness" / "home" / "skills")]
PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()[:12]


def same(a, b):
    r"""纯函数：两摘要相同且非空（空值不算相同 ⇒ 防两边都读不到）。"""
    try:
        a, b = str(a), str(b)
        return bool(a) and bool(b) and a == b
    except Exception:
        return False


def files_under(root, skip_dirs=("__pycache__",)):
    r"""返回 {相对路径: Path}（跳过缓存目录）。"""
    out = {}
    if not root.is_dir():
        return out
    for f in root.rglob("*"):
        if f.is_file() and not any(p in skip_dirs for p in f.parts):
            out[f.relative_to(root).as_posix()] = f
    return out


def main():
    print("== A0 组：判据自检（★不依赖上游）==")
    check("A0.1 反证：相同摘要必须判是", same("abc", "abc") is True)
    check("A0.2 反证：不同摘要必须判否", same("abc", "abd") is False)
    check("A0.3 反证：空值不得判是（防两边都读不到）", same("", "") is False)

    if not UPSTREAM.is_dir():
        print("  !! 上游不存在，跳过 B 组（仅 A0 有效）：%s" % UPSTREAM)
        print("     已跑 A0 %d 条 / 失败 %d 条；★跳过不等于验证" % (len(PASSES), len(FAILS)))
        return 1 if FAILS else 0

    skills = sorted([d.name for d in UPSTREAM.iterdir() if d.is_dir()])
    print("== B 组：上游 %d 个技能 × 整棵目录树 vs 两份镜像 ==" % len(skills))
    check("B1 上游技能目录非空", len(skills) > 0, "%d 个" % len(skills))
    for label, root in MIRRORS:
        drift, missing, extra, nfiles = [], [], [], 0
        for name in skills:
            up_files = files_under(UPSTREAM / name)
            mi_files = files_under(root / name)
            for rel, f in up_files.items():
                nfiles += 1
                g = mi_files.get(rel)
                if g is None:
                    missing.append(name + "/" + rel)
                elif not same(sha(f), sha(g)):
                    drift.append(name + "/" + rel)
            for rel in mi_files:
                if rel not in up_files:
                    extra.append(name + "/" + rel)
        check("B2[%s] 上游 %d 个文件全部存在且内容一致（★整树）" % (label, nfiles),
              not drift and not missing,
              ("漂移=%d %s 缺失=%d %s" % (len(drift), drift[:3], len(missing), missing[:3]))
              if (drift or missing) else "")
        # ★R252：原为 check(..., True, ...) 恒真断言 ⇒ 被 test_assertion_strength.py 判为 vacuous（C1）⇒
        #   改为纯打印（无判据就不该有断言；口径：镜像独有文件只报告不判红）。
        print("  --  B3[%s] 镜像独有文件（只报告）：%s" % (label, ("%d 个：%s" % (len(extra), extra[:3])) if extra else "无"))

    print()
    print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
    for f in FAILS:
        print("  - " + f)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())