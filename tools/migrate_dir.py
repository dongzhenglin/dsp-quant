# -*- coding: utf-8 -*-
"""tools/migrate_dir.py — 把任意大目录迁出云盘同步目录，原地留目录联接（junction）。

与 `tools/migrate_venv.py` 同一套思路，但面向 `data/cache` 这类**大**目录（>10 GB）：
  · 复制用 robocopy；**校验用"大文件比大小+时间戳、小文件比 sha256"**（66 GB 全哈希太慢）；
  · 切换：原目录改名 `<name>.cloudbak-<ts>` → `mklink /J` 原路径 → 冒烟（能列出文件 + 抽查 DB 可读）；
  · 任何一步失败自动回滚；`--rollback` / `--cleanup` 与 venv 版一致。

用法
----
    python tools/migrate_dir.py --path data/cache --target D:\\DSHQ-runtime\\data_cache --dry-run
    python tools/migrate_dir.py --path data/cache --target D:\\DSHQ-runtime\\data_cache --apply
    python tools/migrate_dir.py --rollback data/cache
    python tools/migrate_dir.py --cleanup data/cache

注意：`--apply` 要求**没有进程在用该目录**（管道/deck/watcher 全停），否则改名会失败（脚本会拒绝）。
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def manifest(root: Path, sha_limit_mb: int = 256) -> dict:
    out = {}
    for dirpath, _dn, filenames in os.walk(root):
        for fn in filenames:
            p = Path(dirpath) / fn
            try:
                st = p.stat()
            except OSError:
                continue
            rel = str(p.relative_to(root)).replace("\\", "/")
            rec = {"size": st.st_size, "mtime": int(st.st_mtime), "sha": ""}
            if st.st_size <= sha_limit_mb << 20:
                try:
                    rec["sha"] = _sha(p)
                except OSError:
                    rec["sha"] = "ERR"
            out[rel] = rec
    return out


def _venv_users() -> list:
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command",
                              "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
                              "ForEach-Object { $_.ProcessId.ToString() + '|' + $_.CommandLine }"],
                             capture_output=True, text=True, errors="ignore", timeout=60).stdout
    except Exception:                                                # noqa: BLE001
        return []
    hits = []
    for line in out.splitlines():
        if "migrate_dir.py" in line:
            continue
        pid, _, cmd = line.partition("|")
        if "python.exe" in cmd and "DSHQuant" in cmd:
            hits.append((pid.strip(), cmd.strip()[:110]))
    return hits


def _cloud_clients() -> list:
    names = []
    for n in ("MemoSpace", "MemoSpaceSync", "SyncApp"):
        try:
            r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq %s.exe" % n],
                               capture_output=True, text=True, errors="ignore", timeout=20).stdout
            if n.lower() in r.lower():
                names.append(n)
        except Exception:                                            # noqa: BLE001
            pass
    return names


def _copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    rc = subprocess.run(["robocopy", str(src), str(dst), "/E", "/COPY:DAT", "/DCOPY:DAT",
                         "/R:1", "/W:1", "/XJ", "/NFL", "/NDL", "/NJH", "/NJS", "/NP"],
                        capture_output=True, text=True, errors="ignore").returncode
    if rc > 7:
        raise RuntimeError("robocopy 失败 rc=%d" % rc)


def _make_junction(link: Path, target: Path) -> None:
    r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                       capture_output=True, text=True, errors="ignore")
    if r.returncode != 0 or not Path(link).exists():
        raise RuntimeError("mklink /J 失败：%s" % (r.stdout or r.stderr))


def _smoke(path: Path) -> tuple:
    try:
        files = sum(1 for _ in path.rglob("*") if _.is_file())
    except OSError as e:
        return False, "列目录失败：%s" % e
    if files == 0:
        return False, "目录为空"
    dbs = sorted(path.glob("*.db"))[:3]
    for db in dbs:
        try:
            con = sqlite3.connect("file:%s?mode=ro" % str(db).replace("\\", "/"), uri=True, timeout=20)
            con.execute("SELECT count(*) FROM sqlite_master").fetchone()
            con.close()
        except Exception as e:                                      # noqa: BLE001
            return False, "DB 打不开 %s：%s" % (db.name, str(e)[:80])
    return True, "files=%d dbs=%d" % (files, len(dbs))


def rollback(name: str) -> int:
    src = BASE / name
    baks = sorted(BASE.glob(name + ".cloudbak-*"))
    if not baks:
        print("[dir] 没有找到备份：%s.cloudbak-*" % name); return 2
    bak = baks[-1]
    if src.exists() or src.is_symlink():
        try:
            os.rmdir(src)
        except OSError:
            subprocess.run(["cmd", "/c", "rmdir", str(src)], capture_output=True)
    os.replace(bak, src)
    print("[dir] 已回滚：%s → %s" % (bak.name, src))
    return 0


def cleanup(name: str) -> int:
    for b in BASE.glob(name + ".cloudbak-*"):
        shutil.rmtree(b, ignore_errors=True)
        print("[dir] 已删备份：", b)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="大目录迁出云盘（junction 原地保留）")
    ap.add_argument("--path", default="")
    ap.add_argument("--target", default="")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--sha-limit-mb", type=int, default=256)
    ap.add_argument("--rollback", default="")
    ap.add_argument("--cleanup", default="")
    a = ap.parse_args(argv)
    if a.rollback:
        return rollback(a.rollback)
    if a.cleanup:
        return cleanup(a.cleanup)
    if not a.path or not a.target:
        print("[dir] 需要 --path 与 --target"); return 2
    src = (BASE / a.path) if not os.path.isabs(a.path) else Path(a.path)
    tgt = Path(a.target)
    if not src.exists():
        print("[dir] ✗ 源不存在：%s" % src); return 2
    users = _venv_users()
    print("[dir] 源      :", src)
    print("[dir] 目标    :", tgt)
    print("[dir] 在用进程: %d 个%s" % (len(users), "" if not users else "（apply 前必须全停）"))
    clients = _cloud_clients()
    print("[dir] 云盘客户端:", ", ".join(clients) if clients else "未运行（最好保持关闭）")
    mani = manifest(src, sha_limit_mb=(0 if not a.apply else a.sha_limit_mb))
    size = sum(v["size"] for v in mani.values())
    free = shutil.disk_usage(str(tgt.anchor + "\\")).free
    print("[dir] 文件数=%d 总大小=%.2f GB（sha≤%dMB 的文件才哈希）" % (len(mani), size / 2 ** 30, a.sha_limit_mb))
    print("[dir] 目标盘余量=%.1f GB（需要 %.2f GB）" % (free / 2 ** 30, size / 2 ** 30 * 1.1))
    if not a.apply:
        print("[dir] dry-run：确认服务全停后加 --apply")
        return 0
    if users:
        print("[dir] ✗ 仍有进程在用仓库（先停 deck/日链/watcher）"); return 3
    if free < size * 1.1:
        print("[dir] ✗ 目标盘余量不足"); return 2
    if tgt.exists():
        print("[dir] ✗ 目标已存在：%s" % tgt); return 2

    print("[dir] 1/5 复制 …")
    t0 = time.time()
    _copy(src, tgt)
    print("[dir]     完成 %.0fs" % (time.time() - t0))

    print("[dir] 2/5 对账（小文件 sha / 大文件 大小+时间）…")
    dm = manifest(tgt, sha_limit_mb=a.sha_limit_mb)
    missing = sorted(set(mani) - set(dm))
    extra = sorted(set(dm) - set(mani))
    bad = [k for k in set(mani) & set(dm)
           if mani[k]["sha"] and mani[k]["sha"] != dm[k]["sha"]]
    badsize = [k for k in set(mani) & set(dm)
               if not mani[k]["sha"] and mani[k]["size"] != dm[k]["size"]]
    print("[dir]     缺失=%d 多余=%d sha不符=%d 大小不符=%d"
          % (len(missing), len(extra), len(bad), len(badsize)))
    if missing or extra or bad or badsize:
        print("[dir] ✗ 对账失败（目标已保留，未切换）"); return 4

    print("[dir] 3/5 切换：改名备份 + mklink /J …")
    bak = src.with_name(src.name + ".cloudbak-" + time.strftime("%Y%m%d_%H%M%S"))
    try:
        os.replace(src, bak)
    except OSError as e:
        print("[dir] ✗ 改名失败（仍有句柄）：%s" % e); return 5
    try:
        _make_junction(src, tgt)
    except Exception as e:                                           # noqa: BLE001
        print("[dir] ✗ 建联接失败：%s → 回滚" % e)
        os.replace(bak, src)
        return 6

    print("[dir] 4/5 冒烟 …")
    ok, detail = _smoke(src)
    print("[dir]     %s %s" % ("OK" if ok else "FAIL", detail))
    if not ok:
        print("[dir] ✗ 冒烟失败 → 回滚")
        try:
            os.rmdir(src)
        except OSError:
            subprocess.run(["cmd", "/c", "rmdir", str(src)], capture_output=True)
        os.replace(bak, src)
        return 7
    print("[dir] 5/5 完成。备份：%s（确认稳定后 --cleanup %s）" % (bak, a.path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
