# -*- coding: utf-8 -*-
"""tools/quarantine_dups.py — 同目录改名式去重（云同步目录专用，2026-11-08）。

为什么不用「移动到 D:\\DSHQuant_quarantine」：
  实测在华为云文件过滤驱动下，跨目录 os.replace 会触发水合，报
  `WinError 426 云操作未在超时时间结束之前完成`（本轮 2,699 次失败）。
  同目录 rename 只是元数据操作，不触发下载，稳定且快。

策略（用户 2026-11-08 定）：每组保留 mtime 最新者；落选者同目录改名
  `<stem>.__dup<YYYYMMDD_HHMMSS><ext>`，并写 JSONL 清单（原路径→新路径），可逆。
用法：
    python tools/quarantine_dups.py --root "D:\\华为家庭存储\\DEEPSEEK" --apply
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

DUP_RE = re.compile(r"[（(]\d+[）)]")
SKIP_DIRS = {".venv", "__pycache__", ".git", "node_modules", "vendor_libs", ".staging"}


def norm_name(name: str) -> str:
    stem, ext = os.path.splitext(name)
    prev = None
    while prev != stem:
        prev = stem
        stem = re.sub(r"-?[（(]\d+[）)]$", "", stem).rstrip("-")
    return stem + ext



def _rename_long(src: Path, dst: Path) -> None:
    """Windows 长路径：>260 字符时用 \\?\ 前缀绕过 MAX_PATH（CNEquity 实测 WinError 3）。"""
    if os.name == "nt":
        s, d = str(src), str(dst)
        if not s.startswith("\\\\?\\"):
            s = "\\\\?\\" + s
        if not d.startswith("\\\\?\\"):
            d = "\\\\?\\" + d
        os.rename(s, d)
    else:
        os.rename(src, dst)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--log", default="")
    a = ap.parse_args()
    root = Path(a.root)
    log = Path(a.log) if a.log else root / "DSHQuant" / "logs" / "sync_guard" / \
        f"dup_rename_{datetime.now():%Y%m%d_%H%M%S}.jsonl"

    def emit(rec):
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    groups = {}
    scanned = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for fn in filenames:
            scanned += 1
            if not DUP_RE.search(fn):
                continue
            groups.setdefault((dirpath, norm_name(fn)), []).append(fn)

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    renamed = skipped = failed = 0
    for (dirpath, norm), names in groups.items():
        d = Path(dirpath)
        pool = ([norm] if (d / norm).exists() else []) + names
        if len(pool) < 2:
            # ★孤儿：规范名不存在且组内只有一个 -(n) 文件 → 直接改回规范名（无冲突）
            if names and names[0] != norm and not (d / norm).exists():
                try:
                    _rename_long(d / names[0], d / norm)
                    renamed += 1
                    emit({"event": "restore_orphan", "dir": str(d), "from": names[0], "to": norm,
                          "applied": bool(a.apply)})
                except OSError as e:
                    failed += 1
                    emit({"event": "restore_failed", "path": str(d / names[0]), "error": str(e)[:150]})
            continue
        try:
            keep = max(pool, key=lambda n: (d / n).stat().st_mtime)
        except OSError:
            continue
        for n in pool:
            if n == keep:
                continue
            src = d / n
            if not src.exists():
                skipped += 1
                continue
            stem, ext = os.path.splitext(n)
            dst = d / f"{stem}.__dup{stamp}{ext}"
            try:
                if a.apply:
                    _rename_long(src, dst)
                renamed += 1
                emit({"event": "rename", "dir": str(d), "from": n, "to": dst.name,
                      "kept": keep, "applied": bool(a.apply)})
            except OSError as e:
                failed += 1
                emit({"event": "rename_failed", "path": str(src), "error": str(e)[:150]})
    summary = {"scanned": scanned, "groups": len(groups), "renamed": renamed,
               "skipped": skipped, "failed": failed, "applied": bool(a.apply), "log": str(log)}
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    emit({"event": "summary", **summary})
    return 0


if __name__ == "__main__":
    sys.exit(main())
