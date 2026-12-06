# -*- coding: utf-8 -*-
"""data/refresh_after_data.py — 数据落地后全系统刷新链（2026-08-10 总指导）
TushareInc 拉到新交易日后立即刷新：因子池评分补跑 → 机会池 → Pitch → 科技池 → 远期池 → 突破监控 → 三层池/信号
"""
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
PY = sys.executable
try:                                     # 仓库自带 Python 优先（系统 Python 无 numpy/pandas 时子步骤会全崩产出全空）
    sys.path.insert(0, str(BASE))
    from data.py_runtime import repo_python
    PY = repo_python()
except Exception:
    pass

# ★2026-09-13 修复：原硬编码作者机器的外部因子池 python 路径（<home>/.workbuddy/...）
#   → 在任何其他机器上必失败（且路径含本地用户名不可分享）。
#   外部因子池（data/factorpool/）未安装时该步骤直接跳过，不影响本仓库主链。
POOL_DIR = (BASE / "data" / "factorpool").resolve()
POOL_PY = str(repo_python()) if "repo_python" in dir() else sys.executable
try:
    _pool_cfg = (BASE / "config" / "params.yaml")
    if _pool_cfg.exists():
        import yaml as _y
        _pc = ((_y.safe_load(_pool_cfg.read_text(encoding="utf-8")) or {}).get("factor_pool") or {})
        if _pc.get("python"):
            POOL_PY = str(_pc["python"])
        if _pc.get("dir"):
            POOL_DIR = Path(str(_pc["dir"]))
            if not POOL_DIR.is_absolute():
                POOL_DIR = (BASE / POOL_DIR).resolve()
except Exception:
    pass

# ★2026-10-06：因子池评分刷新通道（共享）——供应商 scheduler 缺失时回退本地发布器，
#   不再静默跳过（原来这句「跳过 因子池评分（外部因子池未接入…）」就是用户看到的告警根因）。
try:
    from data.factorpool_refresh import plan as _fp_plan, freshness_line as _fp_fresh
except Exception:
    sys.path.insert(0, str(BASE))
    from data.factorpool_refresh import plan as _fp_plan, freshness_line as _fp_fresh


def log(msg):
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)

def run(name, args, cwd=None, timeout=3600):
    log(f"▶ {name}")
    t0 = time.time()
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace", cwd=cwd or str(BASE))
        tail = (r.stdout or "").strip().splitlines()
        log(f"  完成 {time.time()-t0:.0f}s | {tail[-1][:80] if tail else '无输出'}" + (f" | 错误: {str(r.stderr)[-120:]}" if r.returncode else ""))
        return r.returncode
    except subprocess.TimeoutExpired:
        log(f"  ⚠ 超时 {timeout}s")
        return -1
    except Exception as e:
        log(f"  ✗ 异常: {str(e)[:100]}")
        return -2

def main():
    log("=== 数据落地刷新链启动 ===")
    # 1) 因子池评分补跑（★2026-10-06：供应商通道缺失时回退本地发布器，不再静默跳过）
    _fp = _fp_plan(PY, pool_py=POOL_PY)
    if _fp["cmd"]:
        run(_fp["label"], _fp["cmd"], cwd=_fp["cwd"], timeout=_fp["timeout"])
        log("  " + _fp_fresh())
    else:
        log("跳过 因子池评分（供应商通道与本地发布器都缺失）")
    # 2) 机会池全类型扫描（08-10）
    # ★2026-09-13 修复：必须带 --pitch！原命令不带 → opp_pool.pitch=[]
    #   → 后续 pitch_v2 直接报“无含 pitch 候选的 opp_pool”整步失败
    #   （与 daily_pipeline / dev_auto / manual_update_worker 的口径不一致）。
    run("机会池扫描（全 7 类 + Pitch 候选）",
        [PY, "-X", "utf8", str(BASE / "factors/opportunities/scan.py"), "--pitch"], timeout=3600)
    # 3) Pitch v2（审批清单刷新）
    run("Pitch v2",
        [PY, "-X", "utf8", str(BASE / "factors/opportunities/pitch_v2.py")], timeout=3600)
    # 4) 科技池
    run("科技池",
        [PY, "-X", "utf8", str(BASE / "factors/opportunities/tech_pitch_v3.py")], timeout=3600)
    # 5) 远期池（T+1 填充 08-10）
    run("远期池 T+1 填充",
        [PY, "-X", "utf8", str(BASE / "factors/opportunities/pitch_track.py")], timeout=1800)
    # 6) 突破监控
    run("突破监控",
        [PY, "-X", "utf8", str(BASE / "factors/opportunities/breakout_monitor.py")], timeout=1800)
    # 7) 三层池 + 今日信号（观察池/决策池）
    run("三层池",
        [PY, "-X", "utf8", str(BASE / "strategy/pool_layers.py"), "--n", "100", "--capital", "200000", "--regime-cash", "0.3"],
        timeout=1800)
    run("今日信号",
        [PY, "-X", "utf8", str(BASE / "report/daily_signal.py")], timeout=1800)
    log("=== 刷新链完成 ===")

if __name__ == "__main__":
    main()
