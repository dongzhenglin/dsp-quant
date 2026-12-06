# -*- coding: utf-8 -*-
"""data/factor_archive_chain.py — F3 因子档案 + C 包产物统一刷新链（总指导 · 2026-08-10）

★任务包 F-F3 接入：把外包交付的 5 个可重跑脚本串成一条每日链，由计划任务
  DSHQuant-FactorArchive（17:40，避开 17:35 外包因子池评分）调用。

链步骤（顺序固定，互不依赖，单步失败不阻塞后续）：
  1. report/gen_factor_archive.py      → output/因子档案.json（~2-3min，97 个月×5 因子）
  2. report/factor_crowding.py         → report/factor_crowding.json（~1min）
  3. report/ep_factor_icir.py          → report/ep_icir_full.json（~1min）
  4. report/fundamental_factors.py     → report/fundamental_factor_report.json（~1min）
  5. report/apply_factor_verdict.py    → logs/技术因子反向决策报告.md（秒级）

用法：
  python data/factor_archive_chain.py            # 全链
  python data/factor_archive_chain.py --skip-gen # 跳过因子档案（C 包产物单独刷）
"""
import argparse

# ★2026-08-13 黑框隐藏（总指挥要求：计划任务/常驻进程不弹黑框，运行完自动关闭不留窗）
try:
    import ctypes
    _h = ctypes.windll.kernel32.GetConsoleWindow()
    if _h:
        ctypes.windll.user32.ShowWindow(_h, 0)
except Exception:
    pass

import os
import subprocess
import sys
import traceback
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
# ★2026-09-13：子步骤解释器必须优先仓库自带 Python（系统 Python 常无 numpy/pandas
#   → 子步骤全崩、产物全空；见 data/py_runtime.py 记载的 2026-09-12 事故）。
try:
    from data.py_runtime import repo_python as _repo_python
    PY = _repo_python()
except Exception:
    PY = sys.executable
try:                                     # 仓库自带 Python 优先（系统 Python 无 numpy/pandas 时子步骤会全崩产出全空）
    sys.path.insert(0, str(BASE))
    from data.py_runtime import repo_python
    PY = repo_python()
except Exception:
    pass

LOG = BASE / "logs" / "factor_archive_chain.log"

STEPS = [
    ("因子档案生成器(F3)", [str(BASE / "report" / "gen_factor_archive.py")]),
    ("因子拥挤度(C3)",      [str(BASE / "report" / "factor_crowding.py")]),
    ("EP因子ICIR(C4)",      [str(BASE / "report" / "ep_factor_icir.py")]),
    ("基本面因子(C4)",      [str(BASE / "report" / "fundamental_factors.py")]),
    ("技术因子裁决(C2)",    [str(BASE / "report" / "apply_factor_verdict.py")]),
]


def log(msg: str):
    line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def run():
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-gen", action="store_true", help="跳过因子档案生成（仅 C 包产物）")
    args = ap.parse_args()

    log(f"===== F3 因子档案链启动（python={PY}）=====")
    ok, fail, skipped = 0, 0, 0
    for name, cmd in STEPS:
        if args.skip_gen and "gen_factor_archive" in cmd[0]:
            log(f"  ⏭ 跳过 {name}")
            skipped += 1
            continue
        # ★★R52 修复：目标脚本**不存在** ⇒ 记「跳过」，不记「失败」。
        #   本任务的设计意图（config/tasks.yaml 的 desc：「外部因子池未接入时自动跳过」）
        #   此前**只在第 1 步实现**（--skip-gen 只跳过生成器），后 4 步仍无条件执行
        #   ⇒ 每天 0/4、退出码 1（2026-10-06 与 10-07 的日志逐字相同，说明从未成功过一次）。
        #   缺脚本是**已登记的占位状态**，不是运行期故障 —— 恒红只会训练所有人忽略该信号（R39 纪律）。
        #   ★缺失事实**逐条打进日志**（不静默），并在末尾汇总里给出 skipped 计数。
        _target = Path(cmd[0])
        if not _target.exists():
            log(f"  ⏭ 跳过 {name}（目标脚本不存在：{_target}）")
            skipped += 1
            continue
        log(f"  ▶ {name}：{cmd[0]}")
        t0 = datetime.now()
        try:
            # ★2026-08-10 修复：子进程强制 UTF-8（计划任务环境 GBK 编码，外包脚本打印 emoji ⚠️ 会崩）
            r = subprocess.run([PY, "-X", "utf8", *cmd], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=1500,
                               env={**os.environ, "PYTHONIOENCODING": "utf-8"})
            dt = (datetime.now() - t0).total_seconds()
            if r.returncode == 0:
                tail = (r.stdout or "").strip().splitlines()
                log(f"    ✅ {name} 完成（{dt:.0f}s）" + (f"｜{tail[-1][:120]}" if tail else ""))
                ok += 1
            else:
                err = (r.stderr or "").strip().splitlines()
                log(f"    ❌ {name} 退出码 {r.returncode}（{dt:.0f}s）｜{err[-1][:200] if err else '无错误输出'}")
                fail += 1
        except subprocess.TimeoutExpired:
            log(f"    ❌ {name} 超时（>25min），终止")
            fail += 1
        except Exception:
            log(f"    ❌ {name} 异常：{traceback.format_exc()[-300:]}")
            fail += 1

    # 验证因子档案当日时间戳（★glob 最新时间戳版——固定名已被写保护锁，读它会显示旧时间误导）
    import glob as _gl
    _afs = sorted(_gl.glob(str(BASE / "output" / "因子档案_2*.json")), key=os.path.getmtime)
    try:
        import json
        fa = _afs[-1] if _afs else (BASE / "output" / "因子档案.json")
        meta = json.loads(Path(fa).read_text(encoding="utf-8")).get("_meta", {})
        log(f"  🕐 因子档案 generated_at = {meta.get('generated_at')}（{Path(fa).name}）")
    except Exception:
        log("  ⚠ 因子档案读取失败")

    if skipped and not (ok or fail):
        log(f"  ℹ 本任务当前**无事可做**：{skipped} 个步骤的目标脚本尚未创建"
            f"（占位状态；补齐脚本后自动生效）")
    log(f"===== 完成：成功 {ok} / 跳过 {skipped} / 失败 {fail} =====")
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    sys.exit(run())
