# -*- coding: utf-8 -*-
r"""scripts/prune_temp.py — 清理本仓工具链产生的临时目录（★R124 建；★R659 扩到「仓根」）

为什么要扩（R659 实测，2026-11-26）
-----------------------------------
R124 的版本**只扫 `%TEMP%`**。但本机实测仓根 `D:\DEEPSEEK\DSHQuant\` 下另积了
**332 个** 测试临时目录（`dshq_*` / `fpeval_*` / `task_*` / `r353badge_*`，最老 2026-10-07，合计 **2.1 GB**）——
它们来自 `validation/` 里的 `tempfile.mkdtemp(prefix="dshq_…")`：当进程的 `TEMP/TMP` 未设置时，
`tempfile` 会**回落到当前工作目录**，而测试的 cwd 就是仓根。
⇒ 清理工具的**搜索范围 ≠ 垃圾实际所在位置**，于是这批目录 50 天无人清理、也没有守卫盯着。

本版三处改动：
  1. `--root` 可重复（默认 `%TEMP%` **+ 仓根**）；两个位置分别统计与汇报；
  2. `--prefix` 支持逗号分隔（默认 `dshq_,fpeval_,task_,r353badge_`）；
  3. `--move-to DIR` —— **移出仓外**（可逆，R409 纪律：删除不可逆、移出可逆），并写 `_manifest.csv`。

用法：
    .venv\Scripts\python.exe -B -X utf8 scripts\prune_temp.py                      # 预演（默认）
    .venv\Scripts\python.exe -B -X utf8 scripts\prune_temp.py --apply              # 真删（>30 分钟）
    .venv\Scripts\python.exe -B -X utf8 scripts\prune_temp.py --move-to D:\pruned  # 移出仓外（可逆）
    .venv\Scripts\python.exe -B -X utf8 scripts\prune_temp.py --root D:\x --root C:\Temp

★安全约束（不变）：只处理**名字以指定前缀开头**的**目录**，且默认 **>30 分钟**（正在跑的工具调用不会被误删）；
   `--root` 落在盘符根或系统目录时直接拒绝（防手滑传错参数）。
"""
import argparse
import csv
import os
import shutil
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
DEFAULT_PREFIXES = "dshq_,fpeval_,task_,r353badge_"
FORBIDDEN_ROOTS = {Path("C:/"), Path("D:/"), Path.home()}


def _dirs(root: Path):
    try:
        return [p for p in root.iterdir() if p.is_dir()]
    except Exception:                                               # noqa: BLE001
        return []


def _size(p: Path) -> float:
    try:
        return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
    except Exception:                                               # noqa: BLE001
        return 0.0


def _candidates(root: Path, prefixes, cut: float):
    out = []
    for p in _dirs(root):
        if not any(p.name.startswith(x) for x in prefixes):
            continue
        try:
            if p.stat().st_mtime > cut:
                continue
        except Exception:                                           # noqa: BLE001
            continue
        out.append((p, _size(p)))
    return out


def _onerr(func, path, _exc):
    try:
        os.chmod(path, 0o700)
        func(path)
    except Exception:                                               # noqa: BLE001
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真删（默认只预演）")
    ap.add_argument("--move-to", default=None, help="★移出仓外（可逆）：目标目录，与 --apply 二选一")
    ap.add_argument("--older-than-min", type=int, default=30)
    ap.add_argument("--prefix", default=DEFAULT_PREFIXES, help="逗号分隔的目录名前缀")
    ap.add_argument("--root", action="append", default=None,
                    help="扫描根（可重复）；默认 = %%TEMP%% + 仓根")
    a = ap.parse_args()
    prefixes = tuple(x.strip() for x in str(a.prefix).split(",") if x.strip())
    roots = [Path(x) for x in a.root] if a.root else [
        Path(os.environ.get("TEMP") or "/tmp"), BASE]
    cut = time.time() - a.older_than_min * 60

    print("前缀 = %s ｜ 保留期 > %d 分钟 ｜ 模式 = %s"
          % (",".join(prefixes), a.older_than_min,
             "移出到 " + a.move_to if a.move_to else ("删除" if a.apply else "预演")))
    total_n, total_b = 0, 0.0
    per_root = []
    for root in roots:
        if not root.exists():
            print("  [skip] %s 不存在" % root)
            continue
        try:
            if root.resolve() in {p.resolve() for p in FORBIDDEN_ROOTS}:
                print("  [拒绝] %s 是盘符根/用户主目录（防手滑）" % root)
                continue
        except Exception:                                           # noqa: BLE001
            pass
        c = _candidates(root, prefixes, cut)
        b = sum(s for _, s in c)
        total_n += len(c)
        total_b += b
        per_root.append((root, c))
        print("  %-42s 候选 %4d 个 / %8.2f GB" % (str(root), len(c), b / 2**30))
    print("合计：%d 个 / %.2f GB" % (total_n, total_b / 2**30))
    if not a.apply and not a.move_to:
        print("（预演模式：加 --apply 真删，或 --move-to <目录> 移出仓外）")
        return 0

    moved, deleted, failed, locked = [], 0, [], 0
    dest_root = Path(a.move_to) if a.move_to else None
    if dest_root is not None:
        dest_root.mkdir(parents=True, exist_ok=True)
        man = dest_root / "_manifest.csv"
        new = not man.exists()
        fh = man.open("a", encoding="utf-8", newline="")
        wr = csv.writer(fh)
        if new:
            wr.writerow(["src", "dst", "size_mb", "moved_at"])
    for root, c in per_root:
        tag = "repo" if root.resolve() == BASE.resolve() else root.name or "root"
        for p, sz in c:
            if dest_root is not None:
                d = dest_root / tag / p.name
                try:
                    d.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(p), str(d))
                    moved.append((str(p), str(d), sz))
                    wr.writerow([str(p), str(d), round(sz / 2**20, 1),
                                 time.strftime("%Y-%m-%d %H:%M:%S")])
                except Exception as e:                              # noqa: BLE001
                    failed.append((p.name, "%s: %s" % (type(e).__name__, str(e)[:40])))
                continue
            try:
                shutil.rmtree(p, onerror=_onerr)
            except Exception:                                       # noqa: BLE001
                pass
            if not p.exists():
                deleted += 1
            elif sz <= 0:
                locked += 1
            else:
                failed.append((p.name, "仍存在（占用/权限）"))
    if dest_root is not None:
        fh.close()
        print("已移出 %d 个（%.2f GB）→ %s（台账 %s）"
              % (len(moved), sum(s for _, _, s in moved) / 2**30, dest_root, dest_root / "_manifest.csv"))
    else:
        print("已删 %d 个" % deleted)
        if locked:
            print("ℹ️ 另有 %d 个空目录被占用删不掉（0 字节，不影响水位）" % locked)
    if failed:
        print("★未能处理 %d 个：%s" % (len(failed), failed[:5]))
    try:
        free = shutil.disk_usage(str(BASE)).free / 2**30
        print("仓所在盘可用 = %.2f GB" % free)
    except Exception:                                               # noqa: BLE001
        pass
    return 0 if not failed else 2


if __name__ == "__main__":
    raise SystemExit(main())
