# -*- coding: utf-8 -*-
"""data/factorpool_refresh.py  因子池评分刷新通道（共享）  ★2026-10-06

问题（用户 2026-10-06 17:35 的 after_close_scan 日志）：
    ⚠ 因子池 scheduler 不存在 → 跳过（scan 将用旧评分）

根因：data/after_close_scan.py / data/daily_pipeline.py / data/refresh_after_data.py 三处
都只认「外包因子池」通道 data/factorpool/core/scheduler.py，而该文件在本机**从未落地**
（data/factorpool/ 下只有 output/，见 docs/数据说明.md:246「供应商交付通道目录缺失」）。
于是三处都静默跳过；而本地发布器只在 19:50（LWQuant-FactorPoolPublish）跑一次
⇒ 只要 bars.db 已含当日（17:35 若当日已手动更新、18:30 日线增量之后必定如此），
  scan 消费的就是「行情是当日、评分是前一日」的错配（休市日面板末日恰好与产物同日，
  所以 2026-10-06 这种休市日看不出问题；开盘日则必定出现）。

本模块把「选哪条通道」收敛到一处（原来三份复制、三份都会漂）：
  ① vendor 通道存在（data/factorpool/core/scheduler.py）→ 仍用它（供应商落地即自动切回）；
  ② 否则回退本仓本地发布器 data/publish_factorpool.py（2026-09-15 起本地生成整套契约件：
     daily_scores/daily_<date8>_<stamp>.csv + factor_manifest_*.json + health/health_*.csv
     + OUTPUT_MANIFEST.json）；
  ③ 两者都缺 → mode=none，调用方如实告警（不假装已刷新）。

成本约束：本地发布器单次 >12 分钟（docs/改造完成记录_20261005.md:567-570）
⇒ 调用一律带 --skip-if-fresh（产物数据日已覆盖 bars.db 最新交易日则秒级退出），
   避免 17:35 / 18:30 / 19:50 重复烧算力。

调用范例（三处调用点同款）：
    from data.factorpool_refresh import plan as fp_plan, freshness_line as fp_fresh
    _fp = fp_plan(PY)
    if _fp["cmd"]:
        run_step(_fp["label"], _fp["cmd"], timeout=_fp["timeout"])
        log("  " + fp_fresh())
    else:
        log("  ⚠ 因子池评分：供应商通道与本地发布器都缺失 → 跳过（scan 将用旧评分）")
"""
import re
import sqlite3
from pathlib import Path
# ★★R51 修复：仓根必须在**任何 data.*/factors.* 等包导入之前**上 sys.path。
#   本文件原以『from data.xxx import …』开头 ⇒ 以**脚本方式**运行（计划任务 / daily_pipeline / 数据源软件 runner 都是这么调的）时
#   sys.path[0] 是脚本所在目录（data/ 等），import data 失败 ⇒ 实测 ModuleNotFoundError: No module named 'data'
#   ⇒ 该脚本**作为脚本完全不可用**（作为包被 import 时却正常，所以一直没被发现）。引导上移后两者皆可。
import sys as _sys
import os as _os
from pathlib import Path as _Path
_ROOT = _Path(__file__).resolve().parent.parent          # 仓根（本文件在 data/、factors/、risk/ 之下）
if str(_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_ROOT))
from data.ro_connect import connect_ro as _connect_ro   # noqa: E402  ★R24：只读连接统一入口（WAL 安全）

BASE = Path(__file__).resolve().parent.parent
VENDOR = BASE / "data" / "factorpool" / "core" / "scheduler.py"
LOCAL = BASE / "data" / "publish_factorpool.py"
POOL_DIR = BASE / "data" / "factorpool"
OUT = POOL_DIR / "output"
SCORES = OUT / "daily_scores"
N_CODES = "500"           # 与计划任务 LWQuant-FactorPoolPublish 同参数（--n-codes 500）
TIMEOUT_VENDOR = 2700     # 与三处调用点原有超时一致（供应商全流程可能 >30 分钟）
TIMEOUT_LOCAL = 2700      # 本地发布器实测 >12 分钟，留足余量（超时只告警、不阻断后续步骤）

try:                       # 与 etf/etf_map.py:36 同源（data.cache.DEFAULT_DB = <cache>/bars.db）
    from data.cache import DEFAULT_DB as _BARS_DB
except Exception:
    _BARS_DB = BASE / "data" / "cache" / "bars.db"


def latest_published_date():
    """已发布 daily_scores 的**数据日**（daily_<date8>_<stamp>.csv 文件名里最大的 date8）。

    ★刻意不取 mtime：mtime 是「运行时刻」，同日重跑会刷新 mtime 却与数据日无关。
    """
    best = ""
    try:
        for p in SCORES.glob("daily_*.csv"):
            m = re.match(r"daily_(\d{8})_", p.name)
            if not m:
                continue
            d8 = m.group(1)
            d = d8[:4] + "-" + d8[4:6] + "-" + d8[6:]
            if d > best:
                best = d
    except Exception:
        pass
    return best or None


def latest_manifest_date():
    """最新 factor_manifest_<YYYY-MM-DD>.json 的日期（辅助口径，用于新鲜度行展示）。"""
    best = ""
    try:
        for p in OUT.glob("factor_manifest_*.json"):
            m = re.search(r"(\d{4}-\d{2}-\d{2})", p.name)
            if m and m.group(1) > best:
                best = m.group(1)
    except Exception:
        pass
    return best or None


def latest_bar_date():
    """bars.db 最新交易日（qfq）——与 etf/etf_map.py::_latest_bar_date / deck/ensure_deck.py 同口径同源。"""
    try:
        con = _connect_ro(str(_BARS_DB))
        try:
            row = con.execute("SELECT MAX(date) FROM daily_bar WHERE adjust='qfq'").fetchone()
        finally:
            con.close()
        return str(row[0])[:10] if row and row[0] else None
    except Exception:
        return None


def is_fresh():
    """产物数据日是否已覆盖 bars.db 最新交易日 → (fresh, 产物数据日, bars.db 最新交易日)。"""
    pub, bar = latest_published_date(), latest_bar_date()
    return bool(pub and bar and pub >= bar), pub, bar


def freshness_line():
    """一行新鲜度（调用方 run 完评分后 log；把「静默用旧评分」变成显式可见）。"""
    fresh, pub, bar = is_fresh()
    man = latest_manifest_date()
    head = "评分数据日 " + (pub or "无产物") + (f"（manifest {man}）" if man else "")
    tail = "bars.db 最新交易日 " + (bar or "未知")
    if not pub or not bar:
        return "因子池新鲜度：%s / %s → 无法判定（请检查产物目录与 bars.db）" % (head, tail)
    if fresh:
        return "因子池新鲜度：%s / %s → 一致（scan 消费当日评分）" % (head, tail)
    return "因子池新鲜度：%s / %s → ★评分落后（scan 将用旧评分；补跑：python data/publish_factorpool.py --n-codes 500）" % (head, tail)


def plan(py, pool_py=None, skip_if_fresh=True, n_codes=N_CODES):
    """选通道 → dict(label, cmd, timeout, mode, cwd)；cmd=None 表示无可用通道。

    py      : 仓库 Python（data.py_runtime.repo_python()）
    pool_py : 供应商通道 Python（config/params.yaml factor_pool.python；缺省用 py）
    cwd     : 仅 vendor 通道给出（= data/factorpool，与 data/refresh_after_data.py 原语义一致）；
              本地发布器用仓库根（None → 调用方默认 BASE），脚本内部全部走绝对路径。
    """
    if VENDOR.exists():
        return {"label": "因子池评分补跑（供应商 scheduler）",
                "cmd": [str(pool_py or py), "-X", "utf8", str(VENDOR), "daily"],
                "timeout": TIMEOUT_VENDOR, "mode": "vendor", "cwd": str(POOL_DIR)}
    if LOCAL.exists():
        cmd = [str(py), "-X", "utf8", str(LOCAL), "--n-codes", str(n_codes)]
        if skip_if_fresh:
            cmd.append("--skip-if-fresh")
        return {"label": "因子池评分补跑（本地发布器 publish_factorpool.py）",
                "cmd": cmd, "timeout": TIMEOUT_LOCAL, "mode": "local", "cwd": None}
    return {"label": "因子池评分补跑", "cmd": None, "timeout": 0, "mode": "none", "cwd": None}


if __name__ == "__main__":   # 自检入口：python data/factorpool_refresh.py
    _p = plan("python")
    print("mode=%s timeout=%s" % (_p["mode"], _p["timeout"]))
    print("cmd=%s" % (" ".join(_p["cmd"]) if _p["cmd"] else "(无可用通道)"))
    print("vendor=%s" % VENDOR.exists())
    print("local =%s" % LOCAL.exists())
    print(freshness_line())
