# -*- coding: utf-8 -*-
"""data/logs_archive.py — logs/output 时间戳版本文件归档（★2026-08-14 #431）

背景：写保护绕行 → 多写侧每次运行写时间戳文件（breakout_alerts/pitch_track_pool/
rank_live/portfolio/deck_decisions/opp_pool/daily_signal/pool_layers ...），
4h 链累积几百个小文件，目录杂乱 + glob 变慢。
策略：同名基名（去掉 _YYYYMMDD_HHMMSS 后缀）保留最新 keep 个，其余移入桌面/垃圾桶
（不直接删——JSON/md 可能有审计价值，如 daily_signal 指令表、pitch_track_pool 远期池追踪）。
固定名文件（无时间戳后缀）不碰；deck/report 的 HTML 版本由 cleanup_versions.py 处理。

用法：
  python data/logs_archive.py                 # 归档 logs/ + output/ + deck/镜像（保留最新 5）
  python data/logs_archive.py --keep 10       # 自定义保留数
  python data/logs_archive.py --dry           # 只报告不移动
  python data/logs_archive.py --keep 30 --daily-signal  # 特殊：daily_signal 保留 30（指令表回看）
接入：dev_auto 每轮调用（日志归档收口）。
★2026-09-25：① 归档目标路径由占位字面量 `<home>/Desktop/垃圾桶` 改为可解析的用户桌面垃圾桶
  （原字面量含 Windows 非法字符 → mkdir 必失败 → 归档一直空转）；② 新增 rank_live 保留数（3）与
  deck/ 双写镜像清理（只清白名单基名，其它 deck 文件不动）。
"""
import argparse
import glob
import os
import re
import shutil
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
TS = re.compile(r"^(.+)_(\d{8}_\d{6})\.(json|md|csv)$")
# 各模式独立保留数（未列出的走 --keep 默认）
KEEP_OVERRIDE = {
    "daily_signal": 10,       # 指令表（json+md），用户可能回看更多
    "pitch_review": 10,       # T+5 复核报告，审计价值高
    "pool_layers": 3,         # 三层池，只留最近
    "stock_risk_map": 3,      # 风控地图
    "opp_pool": 3,            # 机会池
    # ★2026-09-25：涨跌幅榜。取 3 与同族（pool_layers/opp_pool/stock_risk_map）一致——
    #   逐日对照历史由 rank_history_*.json 承载（一份含最近 30 天），单版本快照只服务
    #   health_check 新鲜度检查 + rank_live 冷启动回填，不需要回看多份。
    "rank_live": 3,
}
# ★2026-09-25：deck/ 下的**双写镜像**白名单（基名 → 用 KEEP_OVERRIDE 同值）。
#   rank_live 除 logs/ 外还往 deck/ 写一份同名快照（历史遗留，无消费方：接口走 /api/live/ranks），
#   而原策略只扫 logs/ 与 output/ → deck/ 下无限堆积（实测 103 个）。
#   这里只按同一套「同名基名保留最新 keep 个」逻辑清理白名单内的镜像，其它 deck 文件
#   （HTML 版本等）一律不碰——它们归 cleanup_versions.py。
DECK_MIRROR = {"rank_live"}


def _trash_dir() -> Path:
    """归档落地目录（不直接删——JSON/md 可能有审计价值）。

    ★2026-09-25 修复：原为字面量 `Path("<home>/Desktop/垃圾桶")`——开源打包时被脱敏成占位路径，
      而 `<` `>` 在 Windows 是**非法文件名字符** → `mkdir` 必抛
      OSError(WinError 123: 文件名、目录名或卷标语法不正确)，又被 per-file except 吞成 failed
      → **归档策略在 Windows 上等于空转**（实测正是 logs/rank_live_*.json 涨到 30 个、
      deck/ 涨到 103 个的原因）。
      改为：优先用户桌面「垃圾桶」；取不到再退回 <repo>/logs/_archive（仍在工作区内、不进仓库根）。
    """
    home = Path(os.path.expanduser("~"))
    for c in (home / "Desktop" / "垃圾桶", home / "Desktop" / "Trash", home / "垃圾桶"):
        if c.parent.is_dir():
            return c
    return BASE / "logs" / "_archive"


def archive_dir(d: Path, keep_default: int, dry: bool, only: set = None) -> dict:
    """按基名保留最新 keep 个，其余移入归档目录。

    only=None → 处理全部时间戳文件（logs/output 的既有行为，未变）；
    only={基名...} → 只处理白名单基名（用于 deck/ 双写镜像，避免误动其它 deck 文件）。
    """
    stat = {"removed": 0, "kept": 0, "failed": 0, "bytes_freed": 0}
    if not d.exists():
        return stat
    tr = None if dry else _trash_dir()
    groups = {}
    for f in glob.glob(str(d / "*")):
        if not os.path.isfile(f):
            continue
        name = os.path.basename(f)
        m = TS.match(name)
        if not m:
            continue  # 固定名/非时间戳不清理
        if only is not None and m.group(1) not in only:
            continue
        groups.setdefault(m.group(1), []).append(f)
    for base, files in groups.items():
        keep = KEEP_OVERRIDE.get(base, keep_default)
        files.sort(key=os.path.getmtime, reverse=True)  # 最新在前
        for old in files[keep:]:
            try:
                sz = os.path.getsize(old)
                if not dry:
                    tr.mkdir(parents=True, exist_ok=True)
                    shutil.move(old, str(tr / os.path.basename(old)))
                stat["removed"] += 1
                stat["bytes_freed"] += sz
            except Exception as e:
                stat["failed"] += 1
                if not dry:
                    print(f"  [失败] {os.path.basename(old)}: {e}")
        stat["kept"] += min(len(files), keep)
    return stat


def archive_task_logs(days: int, dry: bool = False) -> dict:
    """★R663：把 `logs/task_*.log`（每次运行的流式日志）里**超过 N 天**的**打包**进
    `logs/archive/task_logs_<YYYYMM>.zip`，再从根目录移除原文件。

    为什么只压不删：这些文件是"昨夜那一步到底报了什么错"的第一现场（R344 就靠它证明过
    "停摆 43 分钟"是外部中断而非任务失败）⇒ 内容必须留着，但**不必以 1 万个散文件**的形态留着。
    实测（2026-11-26）：`logs/` 顶层 12,654 个文件里 **10,965 个是 `task_*.log`**（34.8 MB），
    其中 >30 天的 3,058 个；按每天 350~650 个新增，`test_repo_hygiene::B6`（<30,000 个）约 2~3 周后会红。

    参数：`days` = 保留天数（<=0 表示不处理，返回空统计）。
    返回：{"archived","bytes","zip","kept","failed"}
    """
    st = {"archived": 0, "bytes": 0, "zip": "", "kept": 0, "failed": 0}
    if days is None or int(days) <= 0:
        return st
    src = BASE / "logs"
    if not src.is_dir():
        return st
    import zipfile
    from datetime import datetime as _dt, timedelta as _td
    cut = (_dt.now() - _td(days=int(days))).timestamp()
    buckets = {}
    for p in src.glob("task_*.log"):
        try:
            mt = p.stat().st_mtime
        except OSError:
            continue
        if mt >= cut:
            st["kept"] += 1
            continue
        buckets.setdefault(_dt.fromtimestamp(mt).strftime("%Y%m"), []).append(p)
    adir = src / "archive"
    if buckets and not dry:
        adir.mkdir(parents=True, exist_ok=True)
    for ym in sorted(buckets):
        zpath = adir / ("task_logs_%s.zip" % ym)
        if dry:
            _sz = sum(p.stat().st_size for p in buckets[ym] if p.exists())
            st["archived"] += len(buckets[ym])
            st["bytes"] += _sz
            st["zip"] = str(zpath)
            continue
        try:
            mode = "a" if zpath.exists() else "w"
            with zipfile.ZipFile(zpath, mode, compression=zipfile.ZIP_DEFLATED) as zf:
                names = set(zf.namelist())
                for p in buckets[ym]:
                    if p.name in names:          # 幂等：已在包里就只删原文件
                        pass
                    else:
                        zf.write(p, arcname=p.name)
                    st["archived"] += 1
                    st["bytes"] += p.stat().st_size
            for p in buckets[ym]:
                try:
                    p.unlink()
                except OSError:
                    st["failed"] += 1
            st["zip"] = str(zpath)
        except Exception as e:                                  # noqa: BLE001
            print("  [失败] %s: %s" % (zpath.name, e))
            st["failed"] += len(buckets[ym])
    return st


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep", type=int, default=5)
    ap.add_argument("--dry", action="store_true")
    # ★R663：`task_*.log` 的保留天数（0 = 不处理，保持既有行为）
    ap.add_argument("--task-logs-days", type=int, default=0,
                    help="把 logs/task_*.log 中超过 N 天的打包进 logs/archive/（0=不动）")
    args = ap.parse_args()
    total = {"removed": 0, "kept": 0, "failed": 0, "bytes_freed": 0}
    # (目录, only)：only=None 走既有行为；deck/ 只清白名单镜像
    targets = [(BASE / "logs", None), (BASE / "output", None), (BASE / "deck", DECK_MIRROR)]
    for d, only in targets:
        s = archive_dir(d, args.keep, args.dry, only=only)
        print(f"[{d.name}] 归档 {s['removed']} 个（保留 {s['kept']}，"
              f"释放 {s['bytes_freed'] / 1024 / 1024:.1f}MB，失败 {s['failed']}）")
        for k in total:
            total[k] += s[k]
    _tl = archive_task_logs(args.task_logs_days, dry=args.dry)
    if args.task_logs_days:
        print("[task_*.log] 超过 %d 天：打包 %d 个（%.1fMB）→ %s（保留 %d，失败 %d）"
              % (args.task_logs_days, _tl["archived"], _tl["bytes"] / 1024 / 1024,
                 _tl["zip"] or "-", _tl["kept"], _tl["failed"]))
    print(f"合计: 归档 {total['removed']} 个 · 释放 {total['bytes_freed'] / 1024 / 1024:.1f}MB"
          + ("（dry-run 未实际移动）" if args.dry else ""))


if __name__ == "__main__":
    main()
