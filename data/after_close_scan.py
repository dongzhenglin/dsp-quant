# -*- coding: utf-8 -*-
"""data/after_close_scan.py — 盘后机会扫描（2026-08-14 用户需求：pitch 池收盘后及时更新）

★背景：pitch 池原只在 18:30 DailyPipeline 里生成，但 TushareInc 17:30 就拉完当日日线、
  实际 Tushare 盘后数据 ~16:45 即可用 → 收盘 15:00 到 pitch 更新 18:30 有 ~3.5h 空窗。
  本脚本 17:35 跑：因子池评分补跑 → 机会扫描 → Pitch v2 → 科技线 v3，
  让 pitch 池在收盘后 ~2.5h（而非 18:30）更新到当日。

★安全：各步骤幂等（scheduler latest<=done 自动跳过；scan/pitch 覆盖式重写同文件），
  与 18:30 DailyPipeline 可共存（后者补跑会跳过已完成的评分）。
"""
import subprocess
import sys
import time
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

LOG = BASE / "logs" / "after_close_scan.log"


def log(msg: str):
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line, flush=True)
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def run_step(name, cmd, timeout=1800):
    log(f"→ {name}")
    try:
        r = subprocess.run(cmd, cwd=str(BASE), capture_output=True, text=True,
                           timeout=timeout, encoding="utf-8", errors="replace")
        tail = (r.stdout or "").strip().splitlines()[-1] if (r.stdout or "").strip() else ""
        log(f"  {name} exit={r.returncode} {tail[:120]}")
        if r.returncode != 0 and r.stderr:
            log(f"  stderr: {(r.stderr or '').strip()[:200]}")
    except subprocess.TimeoutExpired:
        log(f"  ⚠ {name} 超时（{timeout}s）")
    except Exception as e:
        log(f"  ⚠ {name} 异常: {str(e)[:120]}")


def main():
    # ★2026-08-14 非交易日跳过：周末（周六/周日）无新数据，跑 scan/因子池评分纯浪费算力，
    #   pitch 保持上一交易日数据即可；周一自动恢复正常。
    import datetime as _dt
    _d = _dt.date.today()
    if _d.weekday() >= 5:
        log(f"非交易日（{_d} 周末）→ 跳过盘后扫描（pitch 保持上一交易日数据）")
        return
    log("=== 盘后机会扫描启动 ===")
    # 1) 因子池评分补跑（当日评分，供 scan ext_signal 消费；幂等）
    #   ★2026-10-06 修复（用户日志「⚠ 因子池 scheduler 不存在 → 跳过（scan 将用旧评分）」）：
    #   原实现只认外包通道 data/factorpool/core/scheduler.py，而该文件本机**从未落地**
    #   （data/factorpool/ 下只有 output/）⇒ 这一步恒跳过；而本地发布器只在 19:50
    #   （LWQuant-FactorPoolPublish）跑一次 ⇒ 一旦 bars.db 已含当日（18:30 日线增量之后、
    #   或当日手动更新过），scan 消费的就是「行情当日 + 评分前一日」的错配。
    #   现改用共享通道 data/factorpool_refresh.plan()：供应商通道在则仍用它（落地即自动
    #   切回），否则回退本地发布器 data/publish_factorpool.py --skip-if-fresh（产物已最新
    #   则秒级跳过，不重复烧 >12 分钟）。
    try:
        from data.factorpool_refresh import plan as _fp_plan, freshness_line as _fp_fresh
    except Exception:
        sys.path.insert(0, str(BASE))
        from data.factorpool_refresh import plan as _fp_plan, freshness_line as _fp_fresh
    _fp = _fp_plan(PY)
    if _fp["cmd"]:
        run_step(_fp["label"], _fp["cmd"], timeout=_fp["timeout"])
        log("  " + _fp_fresh())
    else:
        log("  ⚠ 因子池评分：供应商通道与本地发布器都缺失 → 跳过（scan 将用旧评分）")
    # 2) 机会扫描 + Pitch + 科技线（核心：pitch 池更新到当日）
    run_step("机会扫描 --pitch", [PY, str(BASE / "factors" / "opportunities" / "scan.py"), "--pitch"])
    run_step("Pitch v2 Deck", [PY, str(BASE / "factors" / "opportunities" / "pitch_v2.py")])
    run_step("科技线 Pitch v3", [PY, "-X", "utf8", str(BASE / "factors" / "opportunities" / "tech_pitch_v3.py")])
    # 2.44) ★2026-09-14 板块研究台宽表（date×code 收盘）——旧无生产者，daily_close.parquet 缺失时板块分析必报错；比 bars.db 旧时自动重建
    run_step("板块日线宽表", [PY, str(BASE / "scripts" / "build_daily_close.py")])
    # 2.45) ★2026-09-14 五福轮动缓存刷新（本地自建：供应商交付缺失时兜底，失败不阻断）
    run_step("五福轮动缓存", [PY, str(BASE / "scripts" / "build_wufu_cache.py")])
    # 2.5) ★2026-08-14 跨资产轮动防守信号（a_share_weak + global_rotation，因子池 P0 落地）
    run_step("跨资产轮动信号", [PY, "-X", "utf8", str(BASE / "factors" / "policy" / "global_rotation.py")])
    # ★2026-11-28 P1-2：模型每日推理（无模型/无特征 ⇒ 脚本自报 skip，rc=0，不阻断链）
    run_step("模型每日推理", [PY, "-X", "utf8", str(BASE / "scripts" / "model_predict_daily.py")])
    log("=== 盘后机会扫描完成 ===")


if __name__ == "__main__":
    main()
