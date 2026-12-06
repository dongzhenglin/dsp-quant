# -*- coding: utf-8 -*-
"""data/health_check.py — 系统一键巡检（总指导 · 2026-08-10）

把 F6 端到端验收的"数据流时效矩阵"做成可随时重跑的巡检：
  1. 全链产出时效（每链最新文件 mtime vs 期望时效）
  2. 计划任务状态（DSHQuant-* 是否存在、下次运行）
  3. Deck 存活（8787 端口 + 关键路由）
  4. 磁盘/数据库健康（bars 最新交易日、增量库数量）

用法：python data/health_check.py [--json]
输出：控制台报告 + logs/health_check_{ts}.json（时间戳，写保护免疫）
"""
import argparse
import glob
import json
import os
import socket
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from data.cache import CACHE_DIR  # noqa: E402  数据库路径统一走 data.cache 规范解析器（保留 LWQUANT_CACHE_DIR 覆盖）
from data.ro_connect import connect_ro  # noqa: E402  ★D1：只读连接统一走守卫过的入口
BARS_DB = (CACHE_DIR / "bars.db").as_posix()

# (名称, glob 模式, 目录, 期望最大时效(小时), 说明)
CHAINS = [
    ("审计", "data_audit_report_*.json", "report", 12, "dev_auto 每 4h"),
    ("因子档案", "因子档案_2*.json", "output", 24, "17:40 链 + dev_auto 4h"),
    ("拥挤度", "factor_crowding_*.json", "report", 24, "17:40 链"),
    ("EP-ICIR", "ep_icir_full_*.json", "report", 24, "17:40 链"),
    ("基本面因子", "fundamental_factor_report_*.json", "report", 24, "17:40 链"),
    ("技术裁决", "factor_pool_report_verdict_*.json", "report", 24, "17:40 链"),
    ("机会池", "opp_pool_*.json", "logs", 26, "18:30 全链/4h"),
    ("Pitch", "pitch_v2_*.json", "logs", 26, "18:30 全链"),
    ("科技池", "tech_pitch_*.json", "logs", 26, "dev_auto 4h"),
    ("远期池", "pitch_track_pool_*.json", "logs", 28, "dev_auto 4h"),
    ("止损告警", "stop_alerts_*.json", "logs", 26, "dev_auto 4h"),
    ("今日信号", "daily_signal_*.json", "output", 26, "dev_auto 4h"),
    ("涨跌幅榜", "rank_live_*.json", "logs", 26, "dev_auto 4h"),
    ("策略标注", "策略标注卡片*.json", "output", 720, "D 包静态（非每日刷新，30 天阈值）"),
    ("持仓", "portfolio_*.json", "logs", 72, "用户操作驱动（缺失=未买入，正常）"),
]


def latest(pattern, sub):
    fs = sorted(glob.glob(str(BASE / sub / pattern)), key=os.path.getmtime)
    return fs[-1] if fs else None


def check_chains() -> list:
    rows = []
    for name, pat, sub, max_h, src in CHAINS:
        f = latest(pat, sub)
        if not f:
            # ★持仓为可选链：缺失=未开始买入（deck_buys 空），不判故障
            if name == "持仓":
                rows.append({"name": name, "ok": True, "issue": "未开始买入（正常）",
                             "mtime": None, "hours": None, "src": src})
            else:
                rows.append({"name": name, "ok": False, "issue": "文件缺失", "mtime": None, "hours": None, "src": src})
            continue
        age_h = (time.time() - os.path.getmtime(f)) / 3600
        ok = age_h <= max_h
        rows.append({"name": name, "ok": ok, "issue": "" if ok else f"陈旧 {age_h:.0f}h（>期望 {max_h}h）",
                     "mtime": datetime.fromtimestamp(os.path.getmtime(f)).strftime("%m-%d %H:%M"),
                     "hours": round(age_h, 1), "src": src})
    return rows


def _load_task_names() -> list:
    try:
        from data.sched_tasks import task_names as _tn
        return _tn()
    except Exception:
        return ["LWQuant-DevDriver", "LWQuant-DailyPipeline", "LWQuant-FactorDaily",
                "LWQuant-FactorArchive", "LWQuant-DeckGuard", "LWQuant-BreakoutMon"]


def check_tasks() -> list:
    # ★2026-09-13：原硬编码 DSHQuant-* 前缀，与实际注册的 LWQuant-* 不一致
    #   → 永远报“计划任务缺失”。改读 data/sched_tasks.py 唯一真源。
    #
    # ·★2026-10-07 R5 修复（本文件的**第四份** schtasks 判据，R4 确证）：
    #   修前实现 = `subprocess.run(["schtasks","/query","/tn",n])` 然后 **只看 `r.returncode == 0`**，
    #   于是有两个方向的错（实测坐实）：
    #     ① **假绿**：`Disabled` 任务 rc 同样是 0 ⇒ 判 `ok=True`。实测 `LWQuant-DevDriver`
    #        （熔断后未复位、状态实为 Disabled）在这里被报成「就绪」，输出 `计划任务: 28/29 就绪`
    #        —— 与 R1 立的「禁用 ≠ 健康」**正好相反**，而本文件是 dev_auto 每 4h 巡检的落档来源。
    #     ② **归因错**：非 0 时一律写「计划任务缺失」⇒ 与「已禁用」混为一谈（连一个 `--json` 的
    #        落档产物都无法区分该装任务还是该启用任务）。
    #   改法 = 消费 R3 收敛出的**唯一真源** `data.sched_tasks.probe_state()`：
    #     一次 `schtasks /query /fo LIST /v`（不再每个任务起一次子进程）→ 三态 ready/disabled/missing。
    #   ★状态语义（与门户/health_scan 对齐）：`ok` 只表示「**会跑**」；
    #     `disabled` 判自己的 `lag=True`（不进 ❌ 列、由调用方单独披露），`missing` 判 ❌。
    _unavail = ""
    try:
        from deck.system_live import _sched_probe
        _unavail = _sched_probe()
    except Exception:
        _unavail = ""
    names = _load_task_names()
    if _unavail:
        return [{"name": n, "ok": True, "issue": _unavail, "unavailable": True,
                 "state": "unavailable"} for n in names]
    try:
        from data.sched_tasks import probe_state as _probe_state
        ps = _probe_state()
    except Exception as e:
        return [{"name": n, "ok": True,
                 "issue": "计划任务状态未知（探测失败：%s）" % type(e).__name__,
                 "lag": True, "state": "unknown"} for n in names]
    if not ps.get("available"):
        why = ps.get("reason") or "调度器不可用"
        return [{"name": n, "ok": True, "issue": why, "unavailable": True,
                 "state": "unavailable"} for n in names]
    rows = []
    for d in ps.get("detail") or []:
        st = d.get("state")
        rows.append({"name": d["name"], "state": st,
                     "ok": st == "ready",          # ← 只有「会跑」才算 ok
                     "lag": st == "disabled",      # ← 本文件自己的统计用它区分「不跑但已注册」
                     "issue": "" if st == "ready" else
                              ("已禁用（已注册、可恢复；恢复需管理员权限）" if st == "disabled"
                               else "未注册（跑 scripts/install_tasks.py --install）")})
    return rows


def check_deck() -> dict:
    try:
        with socket.create_connection(("127.0.0.1", 8787), timeout=3):
            port = True
    except OSError:
        port = False
    try:
        import urllib.request
        r = urllib.request.urlopen("http://127.0.0.1:8787/", timeout=5)
        http = r.status == 200
    except Exception:
        http = False
    return {"ok": port and http, "port": port, "http": http}


def count_inc_dbs(cache_dir=None) -> dict:
    """增量库清单/计数（★D4/H7：规范名 `bars_incr.db` 必须算进来）。

    原实现 `glob('bars_incr_*.db')` 要求下划线，而规范文件名是 **`bars_incr.db`**（无下划线）
    ⇒ 永不匹配、体检恒报「增量库 0 个」= **假绿灯**（实测 glob→[] 而该库确实存在）。
    这里把规范名与时间戳库都纳入，按 realpath 去重，并返回**文件名清单**
    —— 让"0 个"这种结论自带可核对证据。抽成函数是为了可测（临时目录即可回归）。
    """
    d = Path(cache_dir) if cache_dir else CACHE_DIR
    cand = [d / "bars_incr.db"] + [Path(f) for f in glob.glob(str(d / "bars_incr_*.db"))]
    try:
        inc = sorted({p.resolve() for p in cand if p.exists()})
    except OSError:
        inc = [p for p in cand if p.exists()]
    return {"n_inc_db": len(inc), "inc_dbs": [p.name for p in inc]}


def check_db() -> dict:
    out = {}
    try:
        # ★2026-10-04 D1/B1：原为 `?mode=ro&immutable=1` 硬写。immutable 会跳过加锁与变更检测、
        #   **完全不看 -wal** ⇒ 写入方持有未 checkpoint 的 WAL 时静默漏读已提交行
        #   （受控实验：-wal 32,992 B / 已提交 1500 行 → immutable 读 0 行且不报错）。
        #   改走 connect_ro()（唯一判据来源：mode=ro 优先，immutable 须过 ro_connect 守卫）。
        con = connect_ro(BARS_DB, timeout=10)
        try:
            out["bars_latest"] = con.execute(
                "SELECT MAX(date) FROM daily_bar WHERE adjust='qfq'").fetchone()[0]
            # ★另一个同源陷阱：immutable 连接读 PRAGMA journal_mode 对 WAL 库会**误报 'delete'**。
            #   现在连的是 mode=ro，这里的值可信；一并输出，让"WAL 库正在被写入"看得见。
            out["journal_mode"] = con.execute("PRAGMA journal_mode").fetchone()[0]
        finally:
            con.close()
    except Exception as e:
        out["error"] = str(e)[:200]
    out.update(count_inc_dbs())
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true", help="输出 JSON（含保存文件）")
    args = ap.parse_args()
    now = datetime.now()
    chains = check_chains()
    tasks = check_tasks()
    deck = check_deck()
    db = check_db()
    n_ok = sum(1 for c in chains if c["ok"])
    n_task = sum(1 for t in tasks if t["ok"])
    # ·★2026-10-07 R5：`ok` 现在**只表示「会跑」**（修前把 Disabled 也算 ok ⇒ 假绿）。
    #   已注册但被禁用的单列 `n_lag_task`（不进 ❌），未注册/未知单独计数。
    n_lag_task = sum(1 for t in tasks if t.get("lag"))
    n_miss_task = sum(1 for t in tasks if t.get("state") == "missing")
    lines = [f"===== 系统一键巡检 {now:%Y-%m-%d %H:%M} =====",
             f"数据链: {n_ok}/{len(chains)} 时效正常"]
    for c in chains:
        flag = "✅" if c["ok"] else "❌"
        lines.append(f"  {flag} {c['name']}: {c.get('mtime') or '—'} {c.get('issue') or ''}")
    _task_sum = f"计划任务: {n_task}/{len(tasks)} 就绪"
    if n_lag_task:
        _task_sum += f" · {n_lag_task} 已禁用"
    if n_miss_task:
        _task_sum += f" · {n_miss_task} 未注册"
    lines.append(_task_sum)
    for t in tasks:
        _flag = "✅" if t["ok"] else ("⏳" if t.get("lag") else "❌")
        lines.append(f"  {_flag} {t['name']} {t.get('issue')}")
    lines.append(f"Deck(8787): {'✅' if deck['ok'] else '❌'} 端口={deck['port']} HTTP={deck['http']}")
    lines.append(f"数据库: bars 最新 {db.get('bars_latest')} | journal_mode={db.get('journal_mode')}"
                 f" | 增量库 {db.get('n_inc_db')} 个 {db.get('inc_dbs') or ''}"
                 + (f" | 错误: {db.get('error')}" if db.get("error") else ""))
    text = "\n".join(lines)
    print(text)
    if args.json:
        out = {"ts": now.strftime("%Y-%m-%d %H:%M:%S"), "chains": chains, "tasks": tasks,
               "deck": deck, "db": db, "summary": f"{n_ok}/{len(chains)} 链 + {n_task}/{len(tasks)} 任务"}
        p = BASE / "logs" / f"health_check_{now.strftime('%Y%m%d_%H%M%S')}.json"
        p.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\n已存 {p.name}")


if __name__ == "__main__":
    main()
