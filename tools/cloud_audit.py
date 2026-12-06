# -*- coding: utf-8 -*-
"""tools/cloud_audit.py — 华为家庭存储下载物全域校验（2026-11-08 用户需求）。

做三件事：
  1) 重复命名副本（xxx-(1).ext 等）：按「规范名优先 + 内容相同则留规范名 + 否则留 mtime 最新」
     决定保留谁；未保留的移入隔离区（移动不删除）。
  2) 完整性：零字节文件、无法解析的 .json（典型「部分水合/半写」）。
  3) 只读报告：不改任何文件，除非 --apply。

隔离区默认 D:\\DSHQuant_quarantine\\<时间戳>，可用 --quarantine 指定。
用法：
    python tools/cloud_audit.py --root "D:\\华为家庭存储\\DEEPSEEK"
    python tools/cloud_audit.py --root "D:\\华为家庭存储\\DEEPSEEK" --apply
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

DUP_RE = re.compile(r"[（(]\d+[）)]")
SKIP_DIRS = {".venv", "__pycache__", ".git", "node_modules", "_dup_quarantine",
             "vendor_libs", ".staging"}
MAX_HASH = 8 * 1024 * 1024
LOG = None


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def norm_name(name: str) -> str:
    stem, ext = os.path.splitext(name)
    prev = None
    while prev != stem:
        prev = stem
        stem = re.sub(r"-?[（(]\d+[）)]$", "", stem).rstrip("-")
    return stem + ext


def walk(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for fn in filenames:
            yield Path(dirpath) / fn


def audit(root: Path, apply: bool, qroot: Path, limit_hash: int, fast: bool = False):
    files = []
    for i, f in enumerate(walk(root)):
        files.append(f)
        if i and i % 20000 == 0:
            print(f"[walk] {i} files ...", flush=True)
    by_group = {}
    zero, bad_json = [], []
    for f in files:
        try:
            size = f.stat().st_size
        except OSError:
            continue
        if size == 0:
            zero.append(f)
        if (not fast) and f.suffix.lower() == ".json" and 0 < size < 1024 * 1024:
            try:
                json.loads(f.read_text(encoding="utf-8", errors="strict"))
            except Exception:
                bad_json.append(f)
        if DUP_RE.search(f.name):
            by_group.setdefault((str(f.parent), norm_name(f.name)), []).append(f)

    decisions = []   # (file_to_quarantine, reason, canonical)
    for (parent, norm), members in by_group.items():
        canon = Path(parent) / norm
        pool = ([canon] if canon.exists() else []) + [m for m in members]
        if len(pool) < 2:
            continue
        # 选保留者：内容相同 → 规范名；否则 mtime 最新
        keep = None
        if canon.exists():
            try:
                csize = canon.stat().st_size
                chash = None if fast else (sha256(canon) if csize <= limit_hash else None)
            except OSError:
                chash, csize = None, -1
            for m in members:
                try:
                    if chash and m.stat().st_size == csize and sha256(m) == chash:
                        keep = canon
                        break
                except OSError:
                    continue
        if keep is None:
            try:
                keep = max(pool, key=lambda q: q.stat().st_mtime)
            except OSError:
                continue
        for q in pool:
            if q != keep:
                decisions.append((q, "duplicate", keep))
        if keep != canon:
            decisions.append((keep, "promote", canon))

    summary = {
        "root": str(root), "files": len(files), "dup_groups": len(by_group),
        "dup_to_handle": len([d for d in decisions if d[1] == "duplicate"]),
        "promote": len([d for d in decisions if d[1] == "promote"]),
        "zero_bytes": len(zero), "bad_json": len(bad_json), "applied": bool(apply),
    }
    if apply and decisions:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        qdir = qroot / stamp
        ok = fail = 0
        for q, kind, keep in decisions:
            if kind != "duplicate":
                continue
            try:
                rel = q.relative_to(root)
                dst = qdir / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                os.replace(q, dst)
                ok += 1
                emit({"event": "quarantine", "src": str(rel), "canonical": str(keep)})
            except OSError as e:
                fail += 1
                emit({"event": "quarantine_failed", "src": str(q), "error": str(e)[:120]})
        for q, kind, keep in decisions:
            if kind != "promote":
                continue
            try:
                os.replace(q, keep)
                emit({"event": "promote", "src": str(q), "to": str(keep)})
            except OSError as e:
                fail += 1
                emit({"event": "promote_failed", "src": str(q), "error": str(e)[:120]})
        summary.update({"quarantined": ok, "failed": fail, "quarantine_dir": str(qdir)})

    for f in zero[:20]:
        emit({"event": "zero_byte", "path": str(f)})
    for f in bad_json[:20]:
        emit({"event": "bad_json", "path": str(f)})
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    emit({"event": "summary", **summary})
    return summary


def emit(rec):
    if LOG:
        with LOG.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True)
    ap.add_argument("--quarantine", default=r"D:\DSHQuant_quarantine")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--max-hash-mb", type=int, default=64)
    ap.add_argument("--fast", action="store_true", help="只读元数据（大小/时间），不读内容：避免云端水合")
    a = ap.parse_args()
    root = Path(a.root)
    if not root.exists():
        print("root not found:", root)
        return 2
    global LOG
    logdir = root / "DSHQuant" / "logs" / "sync_guard"
    if not logdir.exists():
        logdir = root / "logs"
    logdir.mkdir(parents=True, exist_ok=True)
    LOG = logdir / f"cloud_audit_{datetime.now():%Y%m%d}.jsonl"
    audit(root, a.apply, Path(a.quarantine), a.max_hash_mb * 1024 * 1024, fast=a.fast)
    return 0


if __name__ == "__main__":
    sys.exit(main())
