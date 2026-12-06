# -*- coding: utf-8 -*-
"""技能副本同步器：**用户级 `.dsh/skills` 为上游**，仓内两份为镜像。

用法：
    python scripts/sync_skills.py                 # 只盘点漂移（默认不改任何文件）
    python scripts/sync_skills.py --apply         # 把漂移项从上游同步到两个镜像
    python scripts/sync_skills.py --apply --only github-maintainer

背景（2026-10-04）：`github-maintainer` 的用户级副本与仓内两份**长期不同版本**
（用户级 18,631 B vs 仓内 16,520 B），差异是用户级多一条 2026-10-04 北风资金更正。
★裁定：**用户级为上游**（用户 2026-10-04 明确）⇒ 仓内两份是同步产物，**不要直接手改**。

安全约束：
  · 默认**只读**（dry-run）；只有 `--apply` 才写
  · 每个被覆盖的文件先备份到 `_ext_repos/AxData_probe/skills_backup_<日期>/`
  · 只处理「上游有、镜像也有同路径」的文件；镜像独有文件只报告、**不删**
  · 逐文件报告 sha256 变化
"""
import argparse
import datetime
import hashlib
import io
import os
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent   # 仓库根

UPSTREAM = r"C:\Users\Administrator\.dsh\skills"
MIRRORS = [str(REPO / "assets" / "skills"),
           str(REPO / "harness" / "home" / "skills")]
BACKUP_ROOT = str(REPO.parent / "_ext_repos" / "AxData_probe")


def sha(p):
    with open(p, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真正写入（默认只盘点）")
    ap.add_argument("--only", default=None, help="只处理该技能目录名")
    a = ap.parse_args()

    if not os.path.isdir(UPSTREAM):
        sys.exit(f"上游不存在：{UPSTREAM}")
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    bdir = os.path.join(BACKUP_ROOT, f"skills_backup_{stamp}")

    skills = sorted(d for d in os.listdir(UPSTREAM)
                    if os.path.isdir(os.path.join(UPSTREAM, d)))
    if a.only:
        skills = [s for s in skills if s == a.only]

    drift, only_mirror, copied, n_ok = [], [], 0, 0
    for sk in skills:
        for root, _dirs, files in os.walk(os.path.join(UPSTREAM, sk)):
            rel_dir = os.path.relpath(root, UPSTREAM)
            for fn in files:
                up = os.path.join(root, fn)
                rel = os.path.join(rel_dir, fn)
                for m in MIRRORS:
                    mp = os.path.join(m, rel)
                    if not os.path.exists(mp):
                        only_mirror.append(("镜像缺文件", mp))
                        continue
                    if sha(up) == sha(mp):
                        n_ok += 1
                        continue
                    drift.append((rel, m, os.path.getsize(up), os.path.getsize(mp)))
                    if a.apply:
                        bp = os.path.join(bdir, os.path.relpath(mp, str(REPO.parent)))
                        os.makedirs(os.path.dirname(bp), exist_ok=True)
                        shutil.copy2(mp, bp)
                        shutil.copy2(up, mp)
                        copied += 1
                        print(f"  ✓ 同步 {rel} → {m}（{os.path.getsize(up)} B；"
                              f"旧件备份 {os.path.relpath(bp, BACKUP_ROOT)}）")

    print(f"\n上游：{UPSTREAM}（{len(skills)} 个技能）")
    print(f"一致文件 {n_ok}｜漂移 {len(drift)}｜镜像缺文件 {len(only_mirror)}"
          + (f"｜已同步 {copied}" if a.apply else "（dry-run，未改任何文件）"))
    for rel, m, su, sm in drift:
        print(f"  ⚠️ 漂移 {rel}\n      上游 {su:,} B vs 镜像 {sm:,} B  ← {m}")
    for why, p in only_mirror[:8]:
        print(f"  ⚠️ {why}：{p}")
    if a.apply and copied:
        print(f"\n备份目录：{bdir}")
    elif drift and not a.apply:
        print("\n要同步请加 --apply（可配 --only <技能名>）")


if __name__ == "__main__":
    main()
