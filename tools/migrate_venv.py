# -*- coding: utf-8 -*-
"""tools/migrate_venv.py — `.venv` 与「目录联接（junction）」之间的来回搬迁工具。

现状（2026-11-29 回迁，以此为准）
--------------------------------
本仓 `.venv` **已是真实目录**（63,929 文件 / 1.16 GB），**没有任何联接**。
2026-11-29 已从 `D:\\DSHQ-runtime\\venv` 整体回迁到 `D:\\DEEPSEEK\\DSHQuant\\.venv`：
逐文件大小 + mtime 对账 0 差异，`sys.prefix` 打印真实路径，`pip freeze` 136 包逐行一致，
`tools/env_doctor.py` 报 `ok=true / damaged=[] / bad_modules=[]`，守卫 `test_task_launch` 16/0、
`test_keep_awake` 21/0。**不要再默认执行 `--apply`**：那会把 `.venv` 又变成联接。

迁移当初为什么存在（历史，2026-11-17）
------------------------------------
仓当时在华为云盘同步目录（`D:\\华为家庭存储\\...`），云盘客户端会把"久未访问"的 `.venv` 文件变成
**占位文件**、甚至直接删（2026-11-16/17 发生多次：numpy/pandas 整目录消失、`dateutil` 被清空、
`import gettz` 报 ImportError）。于是把 venv 搬到本地盘 + 原地 junction：云盘只看到一个联接点
（不同步内容），而所有脚本/计划任务仍走 `.venv\\Scripts\\python.exe` —— 零改动。

什么时候才该再迁
----------------
**只有仓库本体又回到云盘同步目录时**（路径含 `华为家庭存储` / MemoSpace / OneDrive 等）。
当前仓在 `D:\\DEEPSEEK`（普通本地盘，不在 `D:\\华为家庭存储` 挂载点内），云盘不再碰 `.venv`，
所以该风险不成立。`--apply` 现在会先做这个判断：不在云盘目录里就拒绝，除非显式 `--force`。

流程（每条都可回滚）
------------------
  `--apply`（迁出，改成联接）
    1) 预检：venv 存在、目标盘余量、**没有进程正在用 .venv**（有则拒绝，除非 --force）、
       仓是否真的在云盘同步目录（不是则拒绝，除非 --force）、云盘客户端是否在跑（警告）
    2) 抄：robocopy /E /COPY:DAT /DCOPY:DAT /R:1 /W:1 → 目标目录
    3) 验：逐文件 sha256 对账（缺失/多余/不一致 → 拒绝切换）
    4) 换：`.venv` → `.venv.cloudbak-<ts>`，再 `mklink /J .venv <目标>`
    5) 冒烟：`<junction>\\Scripts\\python.exe -c "import sys,numpy,pandas,yaml;print(sys.prefix)"`
       必须打印目标路径且导入成功；失败自动回滚（删联接、恢复备份）
    6) 备份目录保留（确认无误后手工删，或 `--cleanup` 删）

  `--restore`（回迁，变回真实目录）★2026-11-29 新增
    1) 预检：`.venv` 是联接（已是真实目录则直接返回 0，幂等）、联接目标完整、盘余量
    2) 抄：robocopy 把联接目标整体抄到 `.venv.restore-new`
    3) 验：逐文件大小 + mtime 对账（缺失/多余/不一致 → 不切换，留 staging 供排查）
    4) 换：只 `rmdir` 联接本身（**不碰目标内容**），再把 staging 改名为 `.venv`
    5) 冒烟：`.venv\\Scripts\\python.exe` 必须打印 **`.venv` 真实路径**且导入成功；失败自动退回联接
    6) 旧目标目录**不删**（留作回滚），确认稳定后手工删或 `--cleanup-target <path>`

用法
----
    python tools/migrate_venv.py                            # 只看计划（默认就是 dry-run）
    python tools/migrate_venv.py --restore                  # 回迁：联接 → 真实目录
    python tools/migrate_venv.py --apply --target D:\\DSHQ-runtime\\venv   # 迁出（仅云盘目录需要）
    python tools/migrate_venv.py --rollback                 # 从 .venv.cloudbak-* 还原（迁出回滚）
    python tools/migrate_venv.py --cleanup                  # 删 .venv.cloudbak-* 备份
    python tools/migrate_venv.py --cleanup-target D:\\DSHQ-runtime\\venv   # 删回迁后的旧目标
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
VENV = BASE / ".venv"
# 历史迁移目标（2026-11-17 用的那个位置）。2026-11-29 已回迁，保留它只为 `--apply --target`
# 与文档回溯；**不要**再把它当默认动作。
LEGACY_TARGET = Path(r"D:\DSHQ-runtime\venv")
DEFAULT_TARGET = LEGACY_TARGET  # 兼容旧调用
STAGE = BASE / ".venv.restore-new"       # 回迁时的临时目录
SMOKE = ("import sys, numpy, pandas, yaml; "
         "assert numpy.__version__ and pandas.__version__; print(sys.prefix)")

# 出现这些字样就认为仓库可能在云盘同步目录里 —— 只有这种仓才需要 `--apply`
CLOUD_MARKERS = ("华为家庭存储", "MemoSpace", "memosync", "OneDrive", "坚果云", "Nutstore",
                 "Dropbox", "Google Drive")
FILE_ATTRIBUTE_REPARSE_POINT = 0x0400


def _sha(p: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for b in iter(lambda: fh.read(chunk), b""):
            h.update(b)
    return h.hexdigest()


def manifest(root: Path, with_sha: bool = True) -> dict:
    out = {}
    for dirpath, _dirnames, filenames in os.walk(root):
        for fn in filenames:
            p = Path(dirpath) / fn
            try:
                st = p.stat()
            except OSError:
                continue
            rel = str(p.relative_to(root)).replace("\\", "/")
            out[rel] = {"size": st.st_size,
                        "sha": _sha(p) if with_sha and st.st_size <= 64 << 20 else ""}
    return out


def manifest_meta(root: Path) -> dict:
    """只收 size + mtime（回迁用）。63k 文件全量 sha256 在这台机器上要 15+ 分钟（Defender 实时扫），
    而对 robocopy 复制来说 size+mtime 已足够判定"抄漏/抄断"，功能完整性再交给 env_doctor 的 RECORD 对账。"""
    out = {}
    for dirpath, _dirnames, filenames in os.walk(root):
        for fn in filenames:
            p = Path(dirpath) / fn
            try:
                st = p.stat()
            except OSError:
                continue
            rel = str(p.relative_to(root)).replace("\\", "/")
            out[rel] = (st.st_size, st.st_mtime_ns)
    return out


def _is_reparse(p: Path) -> bool:
    """True = 目录联接 / 符号链接（Explorer 左下角有箭头的那些）。"""
    if os.name != "nt":
        return p.is_symlink()
    import ctypes
    attrs = ctypes.windll.kernel32.GetFileAttributesW(str(p))
    if attrs in (-1, 0xFFFFFFFF):
        return False
    return bool(attrs & FILE_ATTRIBUTE_REPARSE_POINT)


def _link_target(p: Path) -> Path:
    return Path(os.path.realpath(str(p)))


def _rmdir_link(p: Path) -> None:
    """只删联接本身；绝不递归删内容。"""
    subprocess.run(["cmd", "/c", "rmdir", str(p)], capture_output=True, text=True, errors="ignore")
    if p.exists() and _is_reparse(p):
        raise RuntimeError("联接删除失败：%s" % p)


def _looks_cloud_synced(path: Path) -> bool:
    s = str(path)
    return any(m.lower() in s.lower() for m in CLOUD_MARKERS)


def _running_venv_users() -> list:
    """返回 cmdline 里含 `\\.venv\\` 的 python 进程（pid, cmd）。"""
    if os.name != "nt":
        return []
    import subprocess as sp
    try:
        out = sp.run(["powershell", "-NoProfile", "-Command",
                      "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
                      "ForEach-Object { $_.ProcessId.ToString() + '|' + $_.CommandLine }"],
                     capture_output=True, text=True, errors="ignore", timeout=60).stdout
    except Exception:                                                # noqa: BLE001
        return []
    hits = []
    for line in out.splitlines():
        if "\\.venv\\" not in line and "/.venv/" not in line:
            continue
        # ★别把自己算进去：用 venv 的 python 跑本脚本时，进程自己就持有 .venv（否则永远"占用"）。
        if "migrate_venv.py" in line:
            continue
        pid, _, cmd = line.partition("|")
        hits.append((pid.strip(), cmd.strip()[:120]))
    return hits


def _cloud_clients() -> list:
    names = []
    if os.name != "nt":
        return names
    for n in ("MemoSpace", "MemoSpaceSync", "SyncApp"):
        try:
            import subprocess as sp
            r = sp.run(["tasklist", "/FI", "IMAGENAME eq %s.exe" % n], capture_output=True,
                       text=True, errors="ignore", timeout=20).stdout
            if n.lower() in r.lower():
                names.append(n)
        except Exception:                                            # noqa: BLE001
            pass
    return names


def _copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    rc = subprocess.run(["robocopy", str(src), str(dst), "/E", "/COPY:DAT", "/DCOPY:DAT",
                         "/R:1", "/W:1", "/NFL", "/NDL", "/NJH", "/NJS", "/NP"],
                        capture_output=True, text=True, errors="ignore").returncode
    # robocopy 0/1/2/3 = 成功（有差异也算成功）
    if rc > 7:
        raise RuntimeError("robocopy 失败 rc=%d" % rc)


def _make_junction(link: Path, target: Path) -> None:
    if link.exists() or link.is_symlink():
        raise RuntimeError("联接目标已存在：%s" % link)
    r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                       capture_output=True, text=True, errors="ignore")
    if r.returncode != 0 or not Path(link).exists():
        raise RuntimeError("创建目录联接失败：%s %s" % (r.stdout.strip(), r.stderr.strip()))


def _smoke(py: Path, want_prefix: Path) -> tuple:
    try:
        r = subprocess.run([str(py), "-c", SMOKE], capture_output=True, text=True,
                           errors="ignore", timeout=180)
    except Exception as e:                                          # noqa: BLE001
        return False, "smoke 超时/异常：%s" % e
    out = (r.stdout or "").strip()
    if r.returncode != 0:
        return False, "smoke rc=%d：%s" % (r.returncode, (r.stderr or "")[-300:])
    try:
        ok_prefix = Path(out).resolve() == want_prefix.resolve()
    except Exception:                                               # noqa: BLE001
        ok_prefix = False
    return ok_prefix, "prefix=%s" % out


def dry_run(target: Path) -> int:
    print("[venv] 源      :", VENV)
    print("[venv] 目标    :", target)
    print("[venv] 现状    : %s" % ("联接 → %s" % _link_target(VENV) if _is_reparse(VENV)
                                  else "真实目录（2026-11-29 已回迁，不需要 --apply）"))
    print("[venv] 仓路径  : %s%s" % (BASE, "（在云盘同步目录内）" if _looks_cloud_synced(BASE)
                                     else "（本地盘，非云盘同步目录）"))
    if not VENV.is_dir():
        print("[venv] ✗ 源 venv 不存在"); return 2
    if not (VENV / "pyvenv.cfg").exists():
        print("[venv] ✗ 缺 pyvenv.cfg，不像标准 venv"); return 2
    users = _running_venv_users()
    print("[venv] 占用进程: %d 个%s" % (len(users), "" if not users else "（迁移前必须全部退出）"))
    for pid, cmd in users[:8]:
        print("        pid=%s %s" % (pid, cmd))
    clients = _cloud_clients()
    print("[venv] 云盘客户端: %s" % (", ".join(clients) if clients else "未运行（最好保持关闭）"))
    m = manifest(VENV, with_sha=False)
    size = sum(v["size"] for v in m.values())
    print("[venv] 文件数=%d 总大小=%.2f GB" % (len(m), size / 2 ** 30))
    try:
        free = shutil.disk_usage(str(target.anchor + "\\")).free
        print("[venv] 目标盘余量=%.1f GB（需要 %.2f GB）" % (free / 2 ** 30, size / 2 ** 30 * 1.2))
    except Exception:                                                # noqa: BLE001
        pass
    print("[venv] 计划：robocopy → sha256 对账 → 改名 .venv.cloudbak-<ts> → mklink /J → 冒烟 → 失败自动回滚")
    if not _looks_cloud_synced(BASE):
        print("[venv] ⚠ 本仓不在云盘同步目录内 —— 按 2026-11-29 的结论，**不需要**再迁；")
        print("[venv]   真要迁必须显式 --force（会重新让 .venv 变成联接）。")
    return 0


def apply(target: Path, force: bool) -> int:
    if not _looks_cloud_synced(BASE) and not force:
        print("[venv] ✗ 本仓不在云盘同步目录内（%s），2026-11-29 已回迁为真实目录；" % BASE)
        print("[venv]   这里再迁会让 .venv 重新变成联接。确需迁出请加 --force。")
        return 8
    if _is_reparse(VENV):
        print("[venv] ✗ .venv 已经是联接 → %s（无需再迁；要回迁用 --restore）" % _link_target(VENV))
        return 2
    users = _running_venv_users()
    if users and not force:
        print("[venv] ✗ 仍有 %d 个进程在用 .venv（先停 deck/日链/计划任务；或 --force 强行，风险自负）" % len(users))
        for pid, cmd in users[:8]:
            print("        pid=%s %s" % (pid, cmd))
        return 3
    if not VENV.is_dir():
        print("[venv] ✗ 源 venv 不存在"); return 2
    src_manifest = manifest(VENV)
    size = sum(v["size"] for v in src_manifest.values())
    free = shutil.disk_usage(str(target.anchor + "\\")).free
    if free < size * 1.2:
        print("[venv] ✗ 目标盘余量不足：%.1f GB < %.1f GB" % (free / 2 ** 30, size / 2 ** 30 * 1.2))
        return 2
    if target.exists():
        print("[venv] ✗ 目标已存在：%s（先手工处理）" % target); return 2

    print("[venv] 1/5 复制（%.2f GB）…" % (size / 2 ** 30))
    t0 = time.time()
    _copy(VENV, target)
    print("[venv]     完成 %.0fs" % (time.time() - t0))

    print("[venv] 2/5 逐文件 sha256 对账 …")
    dst_manifest = manifest(target)
    missing = sorted(set(src_manifest) - set(dst_manifest))
    extra = sorted(set(dst_manifest) - set(src_manifest))
    bad = [k for k in set(src_manifest) & set(dst_manifest)
           if src_manifest[k]["sha"] != dst_manifest[k]["sha"]]
    print("[venv]     缺失=%d 多余=%d 不一致=%d" % (len(missing), len(extra), len(bad)))
    if missing or extra or bad:
        print("[venv] ✗ 对账失败：%s %s %s" % (missing[:5], extra[:5], bad[:5]))
        print("[venv]   目标已保留（未切换），可修好后重跑；不会动 .venv")
        return 4

    print("[venv] 3/5 切换：.venv → .venv.cloudbak-<ts>，再建 junction")
    bak = BASE / (".venv.cloudbak-" + time.strftime("%Y%m%d_%H%M%S"))
    try:
        os.replace(VENV, bak)
    except OSError as e:
        print("[venv] ✗ 改名失败（可能仍有句柄）：%s" % e); return 5
    try:
        _make_junction(VENV, target)
    except Exception as e:                                           # noqa: BLE001
        print("[venv] ✗ 建联接失败：%s → 回滚" % e)
        os.replace(bak, VENV)
        return 6

    print("[venv] 4/5 冒烟测试（junction 路径）…")
    ok, detail = _smoke(VENV / "Scripts" / "python.exe", target)
    print("[venv]     %s %s" % ("OK" if ok else "FAIL", detail))
    if not ok:
        print("[venv] ✗ 冒烟失败 → 回滚")
        try:
            os.rmdir(VENV)
        except OSError:
            subprocess.run(["cmd", "/c", "rmdir", str(VENV)], capture_output=True)
        os.replace(bak, VENV)
        return 7

    print("[venv] 5/5 完成。备份保留在：%s" % bak)
    print("[venv]   验证：.venv\\Scripts\\python.exe -c \"import sys;print(sys.prefix)\"  → 应指向 %s" % target)
    print("[venv]   确认稳定后可删备份：python tools\\migrate_venv.py --cleanup")
    return 0


def restore() -> int:
    """把 `.venv` 从目录联接回迁成真实目录（2026-11-29 用过的流程，已固化成命令）。"""
    if not VENV.exists() and not _is_reparse(VENV):
        print("[venv] ✗ .venv 不存在：%s" % VENV); return 2
    if not _is_reparse(VENV):
        print("[venv] ✓ .venv 已是真实目录（没有联接），无需回迁：%s" % VENV)
        return 0
    target = _link_target(VENV)
    print("[venv] 联接：%s → %s" % (VENV, target))
    if not (target / "Scripts" / "python.exe").is_file():
        print("[venv] ✗ 联接目标里没有 Scripts\\python.exe，不像是完整 venv：%s" % target); return 2
    if STAGE.exists():
        print("[venv] ✗ 存在上次残留 %s（先手工删掉再跑）" % STAGE); return 2

    src = manifest_meta(target)
    size = sum(v[0] for v in src.values())
    print("[venv] 源：%d 文件 / %.2f GB" % (len(src), size / 2 ** 30))
    free = shutil.disk_usage(str(BASE.anchor + "\\")).free
    if free < size * 1.2:
        print("[venv] ✗ 盘余量不足：%.1f GB < %.1f GB" % (free / 2 ** 30, size / 2 ** 30 * 1.2)); return 2

    print("[venv] 1/5 复制到 %s …" % STAGE.name)
    t0 = time.time()
    _copy(target, STAGE)
    print("[venv]     完成 %.0fs" % (time.time() - t0))

    print("[venv] 2/5 逐文件 size+mtime 对账 …")
    dst = manifest_meta(STAGE)
    missing = sorted(set(src) - set(dst))
    extra = sorted(set(dst) - set(src))
    bad = [k for k in set(src) & set(dst) if src[k] != dst[k]]
    print("[venv]     缺失=%d 多余=%d 不一致=%d" % (len(missing), len(extra), len(bad)))
    if missing or extra or bad:
        print("[venv] ✗ 对账失败：%s %s %s" % (missing[:5], extra[:5], bad[:5]))
        print("[venv]   staging 保留在 %s（未切换，.venv 仍是联接）" % STAGE)
        return 4

    print("[venv] 3/5 只删联接本身（不动目标内容）")
    try:
        _rmdir_link(VENV)
    except Exception as e:                                           # noqa: BLE001
        print("[venv] ✗ 删联接失败：%s" % e)
        print("[venv]   staging 保留在 %s" % STAGE)
        return 5
    if VENV.exists():
        print("[venv] ✗ 联接删掉了但路径仍存在（异常），staging 留在 %s" % STAGE); return 5

    print("[venv] 4/5 改名为 .venv")
    try:
        os.replace(STAGE, VENV)
    except OSError as e:
        print("[venv] ✗ 改名失败：%s → 恢复联接" % e)
        _make_junction(VENV, target)
        return 6

    print("[venv] 5/5 冒烟测试（真实路径）…")
    ok, detail = _smoke(VENV / "Scripts" / "python.exe", VENV)
    print("[venv]     %s %s" % ("OK" if ok else "FAIL", detail))
    if not ok:
        print("[venv] ✗ 冒烟失败 → 退回联接")
        try:
            os.replace(VENV, STAGE)
        except OSError:
            pass
        _make_junction(VENV, target)
        return 7

    print("[venv] ✓ 回迁完成：%s 现在是真实目录" % VENV)
    print("[venv]   旧目标 %s 未动（留作回滚）；确认稳定后删：--cleanup-target %s" % (target, target))
    print("[venv]   注意：正持有旧目标里 .pyd 的进程要重启后才会释放（否则目录删不净）")
    return 0


def rollback() -> int:
    baks = sorted(BASE.glob(".venv.cloudbak-*"))
    if not baks:
        print("[venv] 没有找到 .venv.cloudbak-*"); return 2
    bak = baks[-1]
    if VENV.exists() or VENV.is_symlink():
        # 只删 junction（不是目录树）
        try:
            os.rmdir(VENV)
        except OSError:
            subprocess.run(["cmd", "/c", "rmdir", str(VENV)], capture_output=True)
    os.replace(bak, VENV)
    print("[venv] 已回滚：%s → %s" % (bak.name, VENV))
    return 0


def cleanup() -> int:
    baks = sorted(BASE.glob(".venv.cloudbak-*"))
    if not baks:
        print("[venv] 没有备份可删"); return 0
    users = _running_venv_users()
    if users:
        print("[venv] ✗ 仍有进程在用 .venv，先停掉再清备份"); return 3
    for b in baks:
        shutil.rmtree(b, ignore_errors=True)
        print("[venv] 已删备份：", b)
    return 0


def cleanup_target(path: Path) -> int:
    """删回迁后遗留的旧 venv 目录（只允许删像 venv 的目录，防手滑）。"""
    if not path.exists():
        print("[venv] 目标不存在：%s" % path); return 0
    if not (path / "Scripts" / "python.exe").is_file() and not (path / "pyvenv.cfg").is_file():
        print("[venv] ✗ %s 不像 venv（无 pyvenv.cfg / Scripts\\python.exe），拒绝删除" % path); return 2
    left = []
    shutil.rmtree(path, ignore_errors=True)
    if path.exists():
        # 被进程映射的 .pyd 会残留：列出来，提示重启后再删
        for dirpath, _dn, fns in os.walk(path):
            for fn in fns:
                left.append(str(Path(dirpath) / fn))
        print("[venv] ⚠ 未删净：%d 个文件仍被进程占用（重启相关进程或不重启直接重启后删）" % len(left))
        for p in left[:10]:
            print("        " + p)
        return 3
    print("[venv] ✓ 已删干净：%s" % path)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=".venv ↔ 目录联接 的迁出/回迁工具（默认 dry-run）")
    ap.add_argument("--target", default=str(DEFAULT_TARGET))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--restore", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--rollback", action="store_true")
    ap.add_argument("--cleanup", action="store_true")
    ap.add_argument("--cleanup-target", metavar="PATH", default=None)
    a = ap.parse_args(argv)
    if a.rollback:
        return rollback()
    if a.cleanup:
        return cleanup()
    if a.cleanup_target:
        return cleanup_target(Path(a.cleanup_target))
    if a.restore:
        return restore()
    target = Path(a.target)
    if a.apply:
        return apply(target, a.force)
    return dry_run(target)


if __name__ == "__main__":
    raise SystemExit(main())
