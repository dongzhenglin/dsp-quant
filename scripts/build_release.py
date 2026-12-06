# -*- coding: utf-8 -*-
"""发布包生成器（Release zip：全量含 HARNESS 运行时，解压即用）。

用法：
    python scripts/build_release.py [--version 1.0.8]

要点（历史教训）：
  - build/ 等目录名**只在仓库顶层排除**——node_modules 内各包的 build/ 目录（typebox/build、
    @opentelemetry/build 等）必须保留，否则 DSH 启动报 ERR_MODULE_NOT_FOUND
  - 不内嵌 zip/exe（EXE 作为单独 Release 附件）
"""
import argparse
import os
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOP_SKIP = {"build", "backups", "updates", "__pycache__", ".venv", ".git"}
# 内部维护文档（含本机路径，不进公开发布包）
SKIP_REL = {"docs/上传GitHub.md", "docs/发布清单_v1.0.9.md"}
# ★私有/受保护路径（与 scripts/update.py / build_update.py 的 PROTECT_PREFIXES 同一套规则）：
#   行情数据禁止再分发；凭据/会话/存储属本机私有（公开 Release 绝不能带）；logs/output 为本地产物
#   ★2026-10-04 新增 `assets/skills`：它是**本机镜像**（上游 = 用户级 `.dsh/skills`，
#     同步工具 scripts/sync_skills.py），且含**本机绝对路径/内部档案**；
#     技能的**正式发布位是 `harness/home/skills`**（见 update.py 的 ALLOW_ROOTS 白名单）
#   ★2026-10-04（同日第二裁定）`harness/home/skills` **也**不再随包分发：
#     技能含本机绝对路径/内部档案（主系统信息库、个人 GitHub 账号等），用户裁定**两边都不发**；
#     同步移出 update.py / build_update.py 的 ALLOW_ROOTS 白名单（否则更新包仍会下发）。
PROTECT_PREFIXES = (
    "data/cache", "data/factorpool", "data/trash",
    "harness/home/sessions", "harness/home/storages",
    "logs", "output",
    "assets/skills", "harness/home/skills",
)
PROTECT_FILES = ("harness/home/.credentials.yaml", "harness/home/.anonymous-user-id")


def _protected(rel: str) -> bool:
    """相对路径是否属于私有/受保护范围（目录前缀或指定文件）"""
    rel = rel.replace("\\", "/").strip("/")
    if not rel:
        return False
    for pf in PROTECT_PREFIXES:
        if rel == pf or rel.startswith(pf + "/"):
            return True
    return rel in PROTECT_FILES


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", default=None)
    ap.add_argument("--out", default=r"D:\quant-release")
    args = ap.parse_args()
    ver = args.version or (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"DSHQuant-v{ver}-Release.zip"
    if out.exists():
        out.unlink()
    n = 0
    with zipfile.ZipFile(str(out), "w", zipfile.ZIP_DEFLATED) as z:
        for root, dirs, files in os.walk(ROOT):
            rel_root = os.path.relpath(root, ROOT).replace("\\", "/")
            if root == str(ROOT):
                dirs[:] = [d for d in dirs if d not in TOP_SKIP]
            else:
                dirs[:] = [d for d in dirs if d not in ("__pycache__",)]
            # 私有目录整树跳过（logs/ output/ data/cache/ 凭据目录…）
            dirs[:] = [d for d in dirs
                       if not _protected(d if rel_root == "." else f"{rel_root}/{d}")]
            for f in files:
                if f.endswith((".zip", ".exe")):
                    continue
                p = os.path.join(root, f)
                rel = os.path.relpath(p, ROOT).replace("\\", "/")
                if rel in SKIP_REL or _protected(rel):
                    continue
                z.write(p, "DSHQuant/" + rel)
                n += 1
    print(f"release: {out}  ({n} files / {out.stat().st_size / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()
