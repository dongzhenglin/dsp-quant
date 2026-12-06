# -*- coding: utf-8 -*-
r"""validation/test_pipeline_run_record.py — ★R76 组：主链**运行记录**的契约与新鲜度

为什么有这一组（R51 的收官替代）
------------------------------
R51 给主链补了运行记录（`logs/pipeline_run_<ts>.json` + `logs/daily_pipeline_YYYYMMDD.log`），
但「它每次都写对」这件事**只能等下一次 18:30 才能验证**。本组把这条验证**提前成契约检查**：
  · 记录**存在**时必须具备全部关键字段、status 合法、`log_file` 真实存在；
  · 记录**不能太旧**（主链每天都会跑：非交易日写 `skipped`）⇒ 超过 3 天没有任何记录 = **主链没在跑或记录机制坏了**；
  · 若 `status=failed`，`failed_steps` 必须**非空**（失败必须有原因，R51 的初衷）。

断言：
  A1 反证：合成「缺字段」的记录必须被检出
  A2 反证：合成「status=failed 但 failed_steps 为空」必须被检出
  ★R661 A3 反证：合成「探针步骤名」必须被检出（守卫自己不得往生产记录里写 `__test_*`）
  B1 记录文件存在时：关键字段齐全 + status 合法 + log_file 存在
  B2 记录新鲜度 ≤ 3 天（主链每天都写记录，含 skipped）
  B3 failed ⇒ failed_steps 非空
  ★R661 B4 **生产运行记录必须自洽**（判据**复用** `scripts/daily_retry.py::_incoherent`，不另造一套）：
     实测 2026-11-26 当晚，全量套件每跑一次就把 `pipeline_run_latest.json` 写成
     「35 个步骤失败（超时 >14400s）」而整轮只跑了 13.9~14.1s —— 共 5 份（21:36/21:48/22:16/22:25/22:37），
     而真实运行 22:36:08 是 `status=ok`。根因：`test_downloader_fixes_A::A1-c` 调 `dp.main()` 时
     `LOG_DIR/LOG_FILE` 是 import 时固化的常量 ⇒ 只改 `dp.BASE` 挡不住。已修（R661）。

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_pipeline_run_record.py
"""
import io
import json
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
PASSES, FAILS = [], []
KEYS = ["task", "status", "reason", "failed_steps", "started", "finished", "log_file"]
OK_STATUS = {"ok", "failed", "skipped", "crashed"}
# ★R661：记录可信性判据**只此一处** —— 复用 `scripts/daily_retry.py::_incoherent`
#   （它已经处理三条硬矛盾：理由自报探针 / 步骤名 `__` 前缀 / 自称超时 >N 而 N 大于整轮时长）。
#   这里不复制规则，只加载并转调（同 `test_task_registry_parity` 加载 install_tasks 的做法）。
import importlib.util as _ilu

_spec = _ilu.spec_from_file_location("_dr_r661", BASE / "scripts" / "daily_retry.py")
_DR = _ilu.module_from_spec(_spec)
_spec.loader.exec_module(_DR)


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def untrusted(rec):
    """这份运行记录是否**不可信**？返回 "" = 可信，否则给出原因（转调 daily_retry._incoherent）。"""
    return _DR._incoherent(rec)


def problems(rec):
    out = []
    if not isinstance(rec, dict):
        return ["不是对象"]
    for k in KEYS:
        if k not in rec:
            out.append("缺字段 " + k)
    if rec.get("status") not in OK_STATUS:
        out.append("status 非法: %r" % rec.get("status"))
    if rec.get("status") == "failed" and not rec.get("failed_steps"):
        out.append("failed 但 failed_steps 为空")
    return out


print("== R76 组：主链运行记录契约 ==")
print("-- A 反证 --")
_bad1 = {"task": "x", "status": "ok"}
check("A1 合成「缺字段」必须被检出", bool(problems(_bad1)))
_bad2 = {k: None for k in KEYS}
_bad2["status"] = "failed"
_bad2["failed_steps"] = []
check("A2 ★反证：合成「failed 但 failed_steps 空」必须被检出",
      "failed 但 failed_steps 为空" in problems(_bad2))
check("A3 ★反证：合成「探针/物理矛盾」记录必须被判不可信，正常记录必须可信",
      bool(untrusted({"failed_steps": ["__test_timeout__（超时 >1.0s）"], "duration_s": 2}))
      and bool(untrusted({"failed_steps": ["分钟 7z 增量 → parquet（超时 >14400.0s）"], "duration_s": 14.1}))
      and untrusted({"failed_steps": ["日线增量（超时 >1200.0s）"], "duration_s": 3000}) == "")

LATEST = BASE / "logs" / "pipeline_run_latest.json"
if not LATEST.exists():
    check("B1/B2/B3 记录文件存在", False, "★%s 不存在（主链还没跑过或记录机制未生效）" % LATEST.name)
else:
    _rec = {}
    try:
        _rec = json.loads(io.open(LATEST, encoding="utf-8").read())
    except Exception as e:
        check("B1 记录可解析", False, str(e)[:80])
    _pr = problems(_rec)
    _lf = _rec.get("log_file")
    if _lf and not Path(_lf).exists():
        _pr.append("log_file 不存在: %s" % _lf)
    check("B1 关键字段齐全 + status 合法 + log_file 存在", not _pr,
          "status=%s；问题=%s" % (_rec.get("status"), _pr if _pr else "无"))
    _age_d = (time.time() - LATEST.stat().st_mtime) / 86400.0
    check("B2 记录新鲜度 ≤ 3 天（主链每天都写记录，含 skipped）", _age_d <= 3.0,
          "最新记录 %.1f 天前（%s）" % (_age_d, _rec.get("status")))
    check("B3 failed ⇒ failed_steps 非空", not (_rec.get("status") == "failed" and not _rec.get("failed_steps")),
          "status=%s failed_steps=%s" % (_rec.get("status"), _rec.get("failed_steps")))
    # ★R661 B4：生产运行记录必须**自洽**（扫全部 pipeline_run_*.json，不只 latest ——
    #   探针写的是"当前时刻"那条，latest 只是指针；只查 latest 会漏掉被覆盖前的证据）
    _all_recs = sorted((BASE / "logs").glob("pipeline_run_*.json"))
    _leak = []
    for _p in _all_recs:
        try:
            _r = json.loads(io.open(_p, encoding="utf-8").read())
        except Exception:                                         # noqa: BLE001
            continue
        _why = untrusted(_r)
        if _why:
            _leak.append("%s → %s" % (_p.name, _why[:60]))
    check("B4 ★生产运行记录必须自洽（探针/物理矛盾 ⇒ 不可信；判据=daily_retry._incoherent）",
          not _leak, "记录 %d 份｜不可信 %d 份 %s"
          % (len(_all_recs), len(_leak), _leak[:2] if _leak else ""))

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)