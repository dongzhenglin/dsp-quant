# -*- coding: utf-8 -*-
"""data/pipeline_health.py — 管道健康探针（2026-08-12 十轮第9轮 #175）

★背景：2026-08-12 18:30 每日信号 exit=143 中断 2 小时无人知（alerts 无管道告警），
  用户手动排查才发现。本探针把"管道最新成功时间"落盘 → alerts API 消费显示，
  超过阈值（工作日 26h / 周末 50h）→ high 告警"管道中断需人工干预"。

产出：logs/pipeline_health_{ts}.json + 固定名（写保护免疫）→ live_alerts 读最新。
用法：
  python data/pipeline_health.py            # 探测并落盘
  python data/pipeline_health.py --alerts   # 直接输出告警列表（供 API 调试）
"""
import argparse
import glob
import json
import os
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

OUT_DIR = BASE / "output"
LOG_DIR = BASE / "logs"

# 关键产出物：名称 → (目录, glob 模式)（找最新 mtime）
# ★2026-08-12 十轮#175：pitch_v2 在 logs/，opp_pool 已并入 scan 产出（用 output/scan_*.json 替代）
PRODUCTS = {
    "daily_signal": (OUT_DIR, "daily_signal_*.json"),   # 每日信号（18:30 管道核心产物）
    "pool_layers": (OUT_DIR, "pool_layers_*.json"),     # 机会池（scan 三层池产物）
    "pitch_v2": (LOG_DIR, "pitch_v2_*.json"),           # Pitch 候选（pitch_v2 产物）
    "timing": (OUT_DIR, "timing_system_*.json"),        # 择时
}

# ★R723（2026-11-30 业主「核实修复含红色×和感叹号的问题」）：**timing 只在交易日产出**。
#   现场：周一 09:13 面板红叉 `timing: ❌ age 57.6h`，告警「timing 中断 58h（最新 11-27 23:37，阈值 26h）」，
#   但产物里 `date=2026-11-27` **正好等于最新交易日**（bars.db max(date)=2026-11-27）——
#   周五收盘后 23:37 产出、周六周日整链按设计跳过（「非交易日 → 跳过每日管道」），
#   所以每个周一早上都必然"墙钟很老、数据很新"。⇒ 判据改成 **数据日 vs 最新交易日**：
#     数据日已跟上最新交易日、且墙钟未超过硬上限（96h，防"连续多日不动"被误当正常）⇒ 新鲜；
#     数据日落后 ⇒ 照旧按小时阈值告警（不放过真中断）。
_DATA_DATE_KEYS = ("date", "as_of", "trade_date", "data_date")
DATA_DATE_MAX_AGE_H = 96.0      # 数据日豁免的墙钟硬上限（覆盖 周末+1 个节假日）


def _artifact_data_date(f: Path) -> str | None:
    """从产物 JSON 里取"数据日"（不是生成时间）——取不到就返回 None（回落到墙钟口径）。"""
    if f.suffix.lower() != ".json":
        return None
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
    except Exception:                                            # noqa: BLE001
        return None
    if not isinstance(d, dict):
        return None
    for k in _DATA_DATE_KEYS:
        v = d.get(k)
        if isinstance(v, str) and re.match(r"^\d{4}-\d{2}-\d{2}", v):
            return v[:10]
    return None


def _latest_trade_date() -> str | None:
    """bars.db 的最新数据日（`adjust='none'` 的 MAX(date)）。

    ★R723 实测踩坑：一开始用 `DailyCache().latest_trade_date()`，它在**本机当前数据状态**下返回
    **2026-11-06**（该函数内有「当日 ≥4000 只才算完整」的门槛 + 增量库合并逻辑），而 `bars.db`
    的 `adjust='none'` 实际已到 **2026-11-27**（11-02~11-06 只有 15 只=指数行，11-09 起 5,575 只）。
    基准日取错会把"数据日豁免"变成永久豁免 ⇒ 这里改成**直接查主库**（走 (adjust,date) 索引，毫秒级），
    并且若这个最新日自己也落后 7 天以上，就**不给豁免**（让墙钟口径照旧告警，防基础数据停更被掩盖）。
    """
    try:
        from data.ro_connect import connect_ro
        con = connect_ro(BASE / "data" / "cache" / "bars.db", timeout=5)
        d = con.execute("SELECT MAX(date) FROM daily_bar WHERE adjust='none'").fetchone()
        con.close()
    except Exception:                                            # noqa: BLE001
        return None
    d = str(d[0])[:10] if d and d[0] else ""
    if not d:
        return None
    try:
        if (datetime.now() - datetime.strptime(d, "%Y-%m-%d")).days > 7:
            return None          # 基础数据本身太旧 ⇒ 不给"数据日豁免"
    except Exception:                                            # noqa: BLE001
        return None
    return d


def _prev_trade_date(latest: str) -> str | None:
    """bars.db 中 `< latest` 的最近交易日（用于「上一交易日产物待产出」判定）。"""
    try:
        from data.ro_connect import connect_ro
        con = connect_ro(BASE / "data" / "cache" / "bars.db", timeout=5)
        d = con.execute("SELECT MAX(date) FROM daily_bar WHERE adjust='none' AND date<?",
                        (str(latest),)).fetchone()
        con.close()
        return str(d[0]) if d and d[0] else None
    except Exception:                                            # noqa: BLE001
        return None


def _freshness(age_h: float, thresh: float, data_date: str | None,
               latest_trade_date: str | None) -> tuple[bool, bool]:
    """纯函数：(是否新鲜, 是否靠"数据日"豁免)。

    · 墙钟 `age_h <= thresh` ⇒ 新鲜（原口径，不变）；
    · 否则若 **数据日 ≥ 最新交易日** 且墙钟未超硬上限 ⇒ 也判新鲜（周末/节假日间隔不算中断）；
    · 数据日落后 ⇒ 一律不豁免（真中断照旧告警）。
    """
    if age_h <= thresh:
        return True, False
    by_data = bool(data_date and latest_trade_date
                   and str(data_date) >= str(latest_trade_date)
                   and age_h <= DATA_DATE_MAX_AGE_H)
    return by_data, by_data


def probe() -> dict:
    """探测各产物最新 mtime → 状态 + 告警"""
    now = datetime.now()
    results = {}
    alerts = []
    for name, (_dir, pat) in PRODUCTS.items():
        fs = sorted(glob.glob(str(_dir / pat)), key=os.path.getmtime)
        if not fs:
            results[name] = {"ok": False, "last": None, "age_h": None, "file": None}
            alerts.append({"level": "high", "cat": "管道", "name": name,
                           "msg": f"{name} 从未产出（无任何历史文件）"})
            continue
        f = Path(fs[-1])
        mt = datetime.fromtimestamp(f.stat().st_mtime)
        age_h = (now - mt).total_seconds() / 3600
        # 阈值：工作日 26h（每日一次 18:30），周末 50h
        is_weekend = now.weekday() >= 5
        thresh = 50 if is_weekend else 26
        # ★R723：**数据日**口径优先 —— 只在交易日产出的产物（如 timing）不会因周末而"中断"
        _dd = _artifact_data_date(f)
        _lt = _latest_trade_date()
        ok, _by_data = _freshness(age_h, thresh, _dd, _lt)
        # ★2026-11-30：交易日 18:30 前，当日产物尚未产出（data_date=上一交易日）⇒ 视为「待产出」而非中断
        _prev = _prev_trade_date(_lt) if _lt else None
        _before_run = (str(_lt) == now.strftime("%Y-%m-%d")
                       and (now.hour * 60 + now.minute) < (18 * 60 + 30)
                       and bool(_dd) and bool(_prev) and str(_dd) == str(_prev))
        if _before_run:
            ok, _by_data = True, True
        results[name] = {"ok": ok, "last": mt.strftime("%Y-%m-%d %H:%M"),
                         "age_h": round(age_h, 1), "file": f.name,
                         "data_date": _dd, "latest_trade_date": _lt,
                         "fresh_by_data": _by_data}
        if _by_data and (age_h > thresh or _before_run):
            results[name]["note"] = (
                (f"非交易日间隔（数据日 {_dd} 已跟上最新交易日 {_lt}，墙钟 {age_h:.0f}h 不计中断）")
                if age_h > thresh else
                (f"当日管道未到点（18:30 前，最新交易日 {_lt} 的产物尚未产出；数据日 {_dd}）"))
        if not ok:
            alerts.append({"level": "high", "cat": "管道", "name": name,
                           "msg": (f"{name} 中断 {age_h:.0f}h（最新 {mt.strftime('%m-%d %H:%M')}，阈值 {thresh}h"
                                   + (f"；数据日 {_dd} 落后最新交易日 {_lt}" if (_dd and _lt and _dd < _lt) else "")
                                   + "）→ 需人工检查管道")})
    return {"ts": now.strftime("%Y-%m-%d %H:%M:%S"), "results": results, "alerts": alerts}


def main():
    ap = argparse.ArgumentParser(description="管道健康探针")
    ap.add_argument("--alerts", action="store_true", help="仅输出告警（调试）")
    args = ap.parse_args()
    data = probe()
    if args.alerts:
        print(json.dumps(data["alerts"], ensure_ascii=False, indent=1))
        return
    LOG_DIR.mkdir(exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    p = LOG_DIR / f"pipeline_health_{ts}.json"
    p.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    try:
        (LOG_DIR / "pipeline_health.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        pass
    print("✅ 管道健康已落盘: {}".format(p.name))
    for n, r in data["results"].items():
        # ★R723：把"为什么不算中断"一并打出来（dev_auto 只挑含 ✅/❌/⚠️ 的行落日志，
        #   否则面板上只剩「timing: ✅ | age 57.8h」这种自相矛盾的样子：绿勾配 58 小时）。
        _note = r.get("note") or ""
        print("  {}: {} | age {}h{}".format(n, "✅" if r["ok"] else "❌", r["age_h"],
                                            (" ｜ " + _note) if _note else ""))
    for a in data["alerts"]:
        print("  ⚠️ {}".format(a["msg"]))


if __name__ == "__main__":
    main()
