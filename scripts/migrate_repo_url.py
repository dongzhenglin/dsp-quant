# -*- coding: utf-8 -*-
r"""scripts/migrate_repo_url.py — 把仓库内向旧地址的引用改到新账号。

背景：仓库原属主 `yuanwang589-dev` 已不可用，发布迁到 `dongzhenglin`。
本脚本只改**文本引用**（README/CHANGELOG/docs/skills/scripts 里的 URL），
不改 git 配置（远端由 `git remote` 管）。

用法
  python -X utf8 scripts/migrate_repo_url.py --check          # 只看会改哪些
  python -X utf8 scripts/migrate_repo_url.py --apply          # 真改
  python -X utf8 scripts/migrate_repo_url.py --apply --old-owner A --new-owner B
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
GIT = r"D:\DEEPSEEK\_tools\mingit\git\cmd\git.exe"
SKIP_SUFFIX = {".png", ".jpg", ".jpeg", ".db", ".parquet", ".xlsx", ".zip", ".7z"}


def tracked_files(pat: str) -> list[Path]:
    try:
        out = subprocess.run([GIT, "grep", "-l", pat, "HEAD"], cwd=str(BASE),
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace").stdout
        names = [ln.split(":", 1)[1] for ln in out.splitlines() if ":" in ln]
    except Exception:
        names = []
    return [BASE / n for n in names if (BASE / n).is_file()
            and (BASE / n).suffix.lower() not in SKIP_SUFFIX]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="仓库地址迁移")
    ap.add_argument("--check", action="store_true", help="只预览")
    ap.add_argument("--apply", action="store_true", help="实际写入")
    ap.add_argument("--old-owner", default="yuanwang589-dev")
    ap.add_argument("--new-owner", default="dongzhenglin")
    ap.add_argument("--repo", default="deepseek-harness-quant")
    ap.add_argument("--old-slug", default="", help="完整旧 slug，优先于 owner/repo")
    ap.add_argument("--new-slug", default="", help="完整新 slug，优先于 owner/repo")
    a = ap.parse_args(argv)

    old = a.old_slug or f"{a.old_owner}/{a.repo}"
    new = a.new_slug or f"{a.new_owner}/{a.repo}"
    if old == new:
        print("新旧相同，无需迁移")
        return 0

    files = tracked_files(a.old_owner.rsplit("/", 1)[-1])
    print(f"命中 {len(files)} 个文件（含 {old} 的引用）")
    total = 0
    for f in files:
        try:
            s = f.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        n = s.count(old)
        if not n:
            continue
        total += n
        rel = f.relative_to(BASE).as_posix()
        print(f"  {rel}: {n} 处")
        if a.apply:
            f.write_text(s.replace(old, new), encoding="utf-8")
    print(f"\n合计 {total} 处；" + ("已写入" if a.apply else "未写入（加 --apply 执行）"))
    if a.apply and total:
        print("\n提示：改完记得 git add 并提交，否则推送的仍是旧引用。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
