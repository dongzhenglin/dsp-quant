# -*- coding: utf-8 -*-
"""tools/move_root.py — 把整个 DEEPSEEK 目录上移一层（脱离云盘同步目录），旧路径留目录联接。

背景（2026-11-18 业主需求）
--------------------------
`D:\\华为家庭存储\\DEEPSEEK` 在华为云盘同步目录里，客户端会：
  · 把久未访问的文件变成**占位文件**（读时 disk I/O error）；
  · 甚至直接删除 `.venv` 里的文件（numpy/pandas 整目录消失）。
业主决定把 `DEEPSEEK` 上移到 `D:\\DEEPSEEK`（同盘 → 文件系统 rename，秒级、不复制数据）。

为什么旧路径还要留 junction
--------------------------
Windows 计划任务（`LWQuant-*`，34 个）的动作里写死了
`D:\\华为家庭存储\\DEEPSEEK\\DSHQuant\\.venv\\Scripts\\python.exe`；
改这些任务需要**管理员权限**（实测 `schtasks /Change` / `Set-ScheduledTask` 均 Access denied）。
所以移动后在旧路径建 **目录联接**：旧绝对路径继续可用（任务/配置零改动），
数据实际在 `D:\\DEEPSEEK`；等以后用管理员权限把任务改到新路径，再删联接即可。

用法
----
    python tools/move_root.py --dry-run
    python tools/move_root.py --apply        # 要求先停掉所有用该目录的进程
    python tools/move_root.py --verify       # 只做迁移后自检
"""
from __future__ import annotations

import argparse
import ctypes
import os
import subprocess
import sys
from pathlib import Path

OLD = Path(r"D:\华为家庭存储\DEEPSEEK")
NEW = Path(r"D:\DEEPSEEK")


def _users(root: Path) -> list:
    """返回 cmdline 里含 root 的 python/node 进程（排除本脚本）。"""
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command",
                              "Get-CimInstance Win32_Process | Where-Object { $_.Name -match 'python|node' } | "
                              "ForEach-Object { $_.ProcessId.ToString() + '|' + $_.Name + '|' + $_.CommandLine }"],
                             capture_output=True, text=True, errors="ignore", timeout=60).stdout
    except Exception:                                                # noqa: BLE001
        return []
    hits = []
    low = str(root).lower()
    for line in out.splitlines():
        pid, _, rest = line.partition("|")
        name, _, cmd = rest.partition("|")
        if "move_root.py" in cmd:
            continue
        if low in cmd.lower():
            hits.append((pid.strip(), name, cmd.strip()[:110]))
    return hits


def _storage_size(root: Path) -> tuple:
    n = 0
    size = 0
    for dirpath, _dn, filenames in os.walk(root):
        for fn in filenames:
            n += 1
            try:
                size += os.path.getsize(os.path.join(dirpath, fn))
            except OSError:
                pass
    return n, size


def _is_junction(p: Path) -> bool:
    try:
        a = ctypes.windll.kernel32.GetFileAttributesW(str(p))
        return bool(a & 0x400)          # FILE_ATTRIBUTE_REPARSE_POINT
    except Exception:                                                # noqa: BLE001
        return False


def _make_junction(link: Path, target: Path) -> None:
    r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                       capture_output=True, text=True, errors="ignore")
    if r.returncode != 0 or not link.exists():
        raise RuntimeError("mklink /J 失败：%s %s" % (r.stdout.strip(), r.stderr.strip()))


def dry_run() -> int:
    print("[move] 源      :", OLD, "exists=", OLD.exists(), "junction=", _is_junction(OLD) if OLD.exists() else "-")
    print("[move] 目标    :", NEW, "exists=", NEW.exists())
    users = _users(OLD)
    print("[move] 占用进程: %d 个" % len(users))
    for pid, name, cmd in users[:10]:
        print("        pid=%s %s %s" % (pid, name, cmd))
    if OLD.exists() and not _is_junction(OLD):
        n, size = _storage_size(OLD)
        print("[move] 规模    : %d 文件 / %.2f GB（同盘 rename，不做复制）" % (n, size / 2 ** 30))
    print("[move] 计划    : rename → 旧路径建 junction → 自检；失败自动回滚（把目录改回去）")
    return 0


def verify() -> int:
    ok = True
    print("[move] 新路径存在      :", NEW.exists())
    ok &= NEW.exists()
    if NEW.exists():
        q = NEW / "DSHQuant"
        print("[move] 新路径下 DSHQuant:", q.exists(), "| .venv junction=",
              _is_junction(q / ".venv") if (q / ".venv").exists() else "missing")
        ok &= q.exists()
    print("[move] 旧路径是 junction:", _is_junction(OLD) if OLD.exists() else "missing")
    if OLD.exists():
        print("[move] 旧路径可达 DSHQuant:", (OLD / "DSHQuant").exists())
        ok &= (OLD / "DSHQuant").exists()
    return 0 if ok else 1


def apply() -> int:
    if NEW.exists():
        print("[move] ✗ 目标已存在：%s（先人工确认）" % NEW)
        return 2
    if not OLD.exists():
        print("[move] ✗ 源不存在：%s" % OLD)
        return 2
    if _is_junction(OLD):
        print("[move] ✗ 源已是 junction（可能之前迁过）")
        return 2
    users = _users(OLD)
    if users:
        print("[move] ✗ 仍有 %d 个进程在用源目录，先停服务：" % len(users))
        for pid, name, cmd in users[:10]:
            print("        pid=%s %s %s" % (pid, name, cmd))
        return 3

    n, size = _storage_size(OLD)
    print("[move] 1/3 rename %s → %s（%.2f GB，%d 文件）…" % (OLD, NEW, size / 2 ** 30, n))
    try:
        os.rename(OLD, NEW)
    except OSError as e:
        print("[move] ✗ rename 失败（有句柄占用？）：%s" % e)
        return 4
    print("[move]     完成")
    try:
        print("[move] 2/3 旧路径建 junction …")
        _make_junction(OLD, NEW)
        print("[move]     完成")
    except Exception as e:                                           # noqa: BLE001
        print("[move] ✗ junction 失败：%s → 回滚（把目录改回旧路径）" % e)
        try:
            os.rename(NEW, OLD)
            print("[move]     已回滚")
        except OSError as e2:
            print("[move]     ✗ 回滚也失败：%s（数据在 %s，需人工处理）" % (e2, NEW))
        return 5
    print("[move] 3/3 自检 …")
    rc = verify()
    print("[move] 自检 rc=%d" % rc)
    return rc


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="DEEPSEEK 上移一层 + 旧路径 junction")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--verify", action="store_true")
    a = ap.parse_args(argv)
    if a.verify:
        return verify()
    if a.apply:
        return apply()
    return dry_run()


if __name__ == "__main__":
    raise SystemExit(main())
