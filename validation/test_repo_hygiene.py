# -*- coding: utf-8 -*-
r"""validation/test_repo_hygiene.py — ★R409：仓库卫生（残留库副本 / 总量 / 移植遗留物）

为什么需要（R409 实测动机）：
  · `_tmp` 里 **34 个 `.db`，30 个超过 7 天**（最老 50 天），含 `audit5/lookahead/db/valuation.db`、
    `backup_r356/finance_ts.db`(123 MB) 等 —— ★**它们是生产库的副本**，既占 1.6 GB，又**可能被误读成真库**；
  · R375 曾清理过 **1.2 GB 移植遗留物**（`.venv.cloudbak-*`、`_probe_*`），但那类东西**没有守卫盯着复现**。

判据：
  ★B1：`_tmp` 下超过 7 天的 `.db` 必须命中 `ALLOW_PREFIX`（挂账）—— 新出现的超龄库副本即红。
  ★B2：`_tmp` 总量 < 2 GiB（当前约 1.8 GB，只要不失控）。
  ★B3：仓根不得出现移植遗留物形态（`*.cloudbak*` / `_probe_*`）。
  ★B4：**自缩** —— 挂账前缀下列表已空 ⇒ 必须删条目（移出仓外后要销账）。

★本守卫**只检测、不删除**：清理是业主决定（移出仓外可逆，删除不可逆）。
"""
import os
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
TMP = BASE / "_tmp"
MAX_AGE_DAYS = 7
MAX_TMP_BYTES = 2 * 1024**3

# 前缀 -> 理由（★已知的超龄库副本来源；移出仓外后删掉对应条目）
ALLOW_PREFIX = {
    "_tmp/retire6/": "retire 测试库残留（46 天）；★建议移出仓外",
}

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def classify(aged, allow):
    """纯函数：⇒ (未挂账的超龄库, 已空转的挂账前缀)。"""
    unbooked, idle = [], []
    for rel in aged:
        if not any(rel.startswith(p) for p in allow):
            unbooked.append(rel)
    for pref in allow:
        if not any(rel.startswith(pref) for rel in aged):
            idle.append(pref)
    return unbooked, idle


def scan_aged(tmp: Path, days: int = MAX_AGE_DAYS):
    out = []
    if not tmp.exists():
        return out
    now = datetime.now()
    for p in tmp.rglob("*.db"):
        try:
            age = (now - datetime.fromtimestamp(p.stat().st_mtime)).days
        except Exception:
            continue
        if age > days:
            out.append(str(p.relative_to(BASE)).replace("\\", "/"))
    return out


def legacy_at_root(base: Path):
    out = []
    for p in base.iterdir():
        n = p.name
        if p.name == ".venv":
            continue
        if ".cloudbak" in n or n.startswith("_probe_"):
            out.append(n)
    return out


print("== R409 组：仓库卫生 ==")
print("-- A 反证 --")
check("A1 ★反证：未挂账的超龄库必须被检出",
      classify(["_tmp/x/a.db"], {})[0] == ["_tmp/x/a.db"])
check("A2 ★反证：命中挂账前缀不算错", classify(["_tmp/x/a.db"], {"_tmp/x/": "r"})[0] == [])
check("A3 ★反证：挂账前缀已空必须被检出（自缩）",
      classify([], {"_tmp/x/": "r"})[1] == ["_tmp/x/"])
check("A4 ★反证：空挂账且无超龄库 ⇒ 双空", classify([], {}) == ([], []))
MAX_LOG_AGE_DAYS = 180
MAX_LOG_FILES = 30000


def stale_logs(entries, days=MAX_LOG_AGE_DAYS):
    """纯函数：(年龄天数, 路径) 列表 ⇒ 超龄日志路径列表。"""
    return [n for d, n in entries if d > days]
check("A5 ★反证：超龄日志必须被检出", stale_logs([(200, "old.log")]) == ["old.log"])
check("A6 ★反证：未超龄日志不算错", stale_logs([(30, "x.log")]) == [])

print("-- B 实测 --")
aged = scan_aged(TMP)
unbooked, idle = classify(aged, ALLOW_PREFIX)
check("B1 _tmp 超龄 .db 必须挂账", not unbooked,
      "超龄 %d 个｜未挂账 %d %s｜挂账前缀 %d" % (len(aged), len(unbooked), (unbooked[:3] if unbooked else ""), len(ALLOW_PREFIX)))
total = 0
if TMP.exists():
    for p in TMP.rglob("*"):
        try:
            if p.is_file():
                total += p.stat().st_size
        except Exception:
            pass
check("B2 _tmp 总量 < 2 GiB", total < MAX_TMP_BYTES, "%.2f GiB" % (total / 1024**3))
legacy = legacy_at_root(BASE)
check("B3 仓根无移植遗留物（*.cloudbak* / _probe_*）", not legacy, "发现：%s" % (legacy if legacy else "无"))
check("B4 挂账前缀不得空转（自缩）", not idle, "空转：%s" % (idle if idle else "无"))

# ── B7/A7 仓根测试临时目录（★R659：清理工具的搜索范围 ≠ 垃圾实际所在位置）────────
#   实测（2026-11-26）：`scripts/prune_temp.py` 只扫 `%TEMP%`，而仓根积了 **329 个**
#   `dshq_*` / `fpeval_*` / `task_*` / `r353badge_*`（最老 2026-10-07、1.89 GB）——
#   来自 `tempfile.mkdtemp()` 在 `TEMP/TMP` 未设时**回落到 cwd**（测试的 cwd = 仓根）。
#   ⇒ 本组只**检测**：仓根不得出现超过 GRACE_H 小时的同前缀目录（清理仍由人决定）。
ROOT_TEMP_PREFIXES = ("dshq_", "fpeval_", "task_", "r353badge_")
ROOT_TEMP_GRACE_H = 2.0


def root_temp_dirs(base, prefixes=ROOT_TEMP_PREFIXES, hours=ROOT_TEMP_GRACE_H, now=None):
    """纯函数：仓根下「测试临时目录形态且已超龄」的目录名列表。"""
    out = []
    now = now or datetime.now()
    try:
        entries = list(base.iterdir())
    except Exception:                                               # noqa: BLE001
        return out
    for p in entries:
        try:
            if not p.is_dir() or not any(p.name.startswith(x) for x in prefixes):
                continue
            age_h = (now - datetime.fromtimestamp(p.stat().st_mtime)).total_seconds() / 3600.0
        except Exception:                                           # noqa: BLE001
            continue
        if age_h > hours:
            out.append(p.name)
    return out


import tempfile as _tf
import time as _tm
import shutil as _sh
_bt = Path(_tf.mkdtemp(prefix="hyg_probe_"))
try:
    (_bt / "dshq_old").mkdir()
    _old = _tm.time() - 5 * 3600
    os.utime(_bt / "dshq_old", (_old, _old))
    (_bt / "dshq_new").mkdir()
    (_bt / "data").mkdir()
    _got = root_temp_dirs(_bt)
    check("A7b ★反证：只抓「前缀 + 超龄」，不抓新目录/正常目录",
          _got == ["dshq_old"], "got=%s" % _got)
finally:
    _sh.rmtree(_bt, ignore_errors=True)
_root_tmp = root_temp_dirs(BASE)
check("B7 仓根不得有 >%.0f 小时的测试临时目录（%s）" % (ROOT_TEMP_GRACE_H, "/".join(ROOT_TEMP_PREFIXES)),
      not _root_tmp,
      "发现 %d 个 %s｜★处置：python scripts\\prune_temp.py --root . --move-to <仓外目录> --apply"
      % (len(_root_tmp), _root_tmp[:4] if _root_tmp else ""))

# ── B8/A8 任务日志保留期（★R663：`logs/task_*.log` 是唯一的"每次运行第一现场"）──────────
#   实测（2026-11-26）：`logs/` 顶层 12,654 个文件里 **10,965 个是 `task_*.log`**（34.8 MB），
#   按每天 350~650 个新增 ⇒ `B6`（<30,000 个）约 2~3 周后必红。
#   处置：`data/logs_archive.py --task-logs-days N` 把超龄的**打包**进 `logs/archive/task_logs_<YYYYMM>.zip`
#   （只压不删：内容要留，但不必以 1 万个散文件的形态留）。本组只**检测**"最老一份是否超期"。
TASK_LOG_KEEP_DAYS = 30
TASK_LOG_GRACE_DAYS = 15


def oldest_age_days(paths, now=None):
    """纯函数：一组文件里**最老**那份的年龄（天）；空集返回 None。"""
    ts = []
    for p in paths or []:
        try:
            ts.append(p.stat().st_mtime)
        except OSError:
            continue
    if not ts:
        return None
    now = now or datetime.now()
    return (now - datetime.fromtimestamp(min(ts))).total_seconds() / 86400.0


_bt2 = Path(_tf.mkdtemp(prefix="hyg_log_"))
try:
    _old_f = _bt2 / "a.log"
    _old_f.write_text("x", encoding="utf-8")
    _t50 = _tm.time() - 50 * 86400
    os.utime(_old_f, (_t50, _t50))
    _new_f = _bt2 / "b.log"
    _new_f.write_text("x", encoding="utf-8")
    _a = oldest_age_days([_old_f, _new_f])
    _a2 = oldest_age_days([_new_f])
    check("A8 ★反证：只抓「最老」那份；10 天的集合不得超期",
          _a is not None and _a > 45 and (_a2 or 0) < 1, "oldest=%.1f/%.1f" % (_a or 0, _a2 or 0))
finally:
    _sh.rmtree(_bt2, ignore_errors=True)

_task_logs = list((BASE / "logs").glob("task_*.log"))
_age = oldest_age_days(_task_logs)
check("B8 logs/task_*.log 最老 ≤ %d 天（保留 %d + 宽限 %d）"
      % (TASK_LOG_KEEP_DAYS + TASK_LOG_GRACE_DAYS, TASK_LOG_KEEP_DAYS, TASK_LOG_GRACE_DAYS),
      (_age is None) or (_age <= TASK_LOG_KEEP_DAYS + TASK_LOG_GRACE_DAYS),
      "现存 %d 个｜最老 %.0f 天｜★处置：python data\\logs_archive.py --task-logs-days %d"
      % (len(_task_logs), _age or 0, TASK_LOG_KEEP_DAYS))

# ── B9/A9 归档必须**自动**跑（★R665）──────────────────────────────────────
#   B8 只保证"没超期"，但 R663 时**没有任何调度在跑** `--task-logs-days`（靠人看守卫红了再手工跑）。
#   R665 把它接进 `dev_auto` 的 8.71 归档步 ⇒ 本组钉住"那一步必须带参数"，否则 B8 迟早红而无人知。
def _has_tasklog_flag(src):
    """纯函数：源码里是否同时出现 `logs_archive.py` 与 `--task-logs-days`。"""
    s = src or ""
    return ("logs_archive.py" in s) and ("--task-logs-days" in s)


check("A9 ★反证：合成「只跑 logs_archive 不带参数」必须判否",
      (not _has_tasklog_flag("logs_archive.py")) and _has_tasklog_flag(
          '["...logs_archive.py", "--task-logs-days", "30"]'))
_dev_src = ""
try:
    _dev_src = (BASE / "dev_auto.py").read_text(encoding="utf-8", errors="ignore")
except Exception:                                                   # noqa: BLE001
    pass
check("B9 dev_auto 的归档步带 --task-logs-days（自动化，别只靠人看 B8 红了再跑）",
      _has_tasklog_flag(_dev_src), "dev_auto.py %d B" % len(_dev_src))


# ★R688：**改完≠生效** —— 上面 B9 只查"源码里有没有那个参数"，但真正的问题是
#   「03:00 那轮跑起来了吗」。实测 2026-11-27 03:57-03:58 的 DevDriver 日志里三样都在：
#     · `时间戳/任务日志归档: [task_*.log] 超过 30 天：打包 0 个…（保留 8052，失败 0）`（R665）
#     · `== 快照 ==` 后跟 `数据湖: … / 任务健康: … / 健康扫描: …` 三行（R666/R669）
#   ⇒ 加一条**活体**判据：最近 24h 的 DevDriver 日志必须同时出现这三样，
#   否则说明"快照/归档/健康扫描"某一步又在静默失效（而不是没人跑）。
def _recent_devdriver_log(max_age_h=24.0):
    """最近 max_age_h 小时内**已跑完**的 DevDriver 日志路径（不存在 ⇒ None）。

    ★R694：原来取"最新一份"，但 DevDriver 每 4h 一轮 ⇒ 撞上**正在运行**的那一份时，
    它还没打「== 快照 ==／== 完成 ==」⇒ B10 会**假红**（实测 2026-11-27 11:25 撞上 11:00 那轮）。
    判据改为：候选里必须有 `== dev_auto --sched 完成 ==`（= 这一轮真的跑完了）才算数。
    """
    import time as _t
    log_dir = BASE / "logs"
    if not log_dir.exists():
        return None
    best, best_m = None, 0.0
    for f in log_dir.glob("task_scheduled_LWQuant-DevDriver_*.log"):
        try:
            m = f.stat().st_mtime
        except OSError:
            continue
        if (_t.time() - m) / 3600.0 > max_age_h or m <= best_m:
            continue
        try:
            _txt = f.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if "== dev_auto --sched 完成 ==" not in _txt:      # 还在跑 / 被中断 ⇒ 跳过
            continue
        best, best_m = f, m
    return best


_dd = _recent_devdriver_log()
if _dd is None:
    # ★R688：24h 内没有 DevDriver 运行时**不准判真**（那是恒真断言，会被 test_assertion_strength 抓），
    #   退回**可失败**的静态判据：快照三行与归档参数必须仍在源码里。
    _fallback_ok = ("status_snapshot_lines" in _dev_src) and _has_tasklog_flag(_dev_src)
    check("B10 24h 内无 DevDriver 运行 ⇒ 退回静态判据（快照三行 + 归档参数仍在源码）",
          _fallback_ok,
          "status_snapshot_lines=%s ｜ --task-logs-days=%s"
          % ("status_snapshot_lines" in _dev_src, _has_tasklog_flag(_dev_src)))
else:
    _txt = _dd.read_text(encoding="utf-8", errors="ignore")
    _marks = {"归档": "时间戳/任务日志归档", "数据湖": "数据湖: 数据集=", "任务健康": "任务健康:",
              "健康扫描": "健康扫描:"}
    _miss = [k for k, v in _marks.items() if v not in _txt]
    check("B10 最近 24h 的 DevDriver 日志含「归档 + 快照三行」（R665/R666/R669 真的生效了）",
          not _miss, "日志=%s ｜ 缺=%s" % (_dd.name, _miss if _miss else "无"))

# ── B5/B6 日志目录（★R444：只检测、不删除）───────────────────────────────


LOG_DIR = BASE / "logs"
_logs = []
if LOG_DIR.exists():
    import time as _t
    _now = _t.time()
    for _f in LOG_DIR.rglob("*"):
        if _f.is_file():
            try:
                _logs.append(((_now - _f.stat().st_mtime) / 86400.0, str(_f.relative_to(BASE))))
            except OSError:
                pass

_stale = stale_logs(_logs)
_oldest = max([d for d, _ in _logs], default=0.0)
check("B5 logs 目录不得有 >%d 天的日志（只检测，不删除）" % MAX_LOG_AGE_DAYS, not _stale,
      "最老 %.0f 天｜超龄 %d 个 %s" % (_oldest, len(_stale), (_stale[:2] if _stale else "")))
check("B6 logs 文件数 < %d（防高频任务刷屏）" % MAX_LOG_FILES, len(_logs) < MAX_LOG_FILES,
      "现有 %d 个" % len(_logs))
print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)
