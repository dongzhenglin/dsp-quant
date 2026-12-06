# -*- coding: utf-8 -*-
"""monitor/plan.py — 每日操作计划（多情景预案）（★2026-10-03 新增）

移植来源：go-stock `models.DailyOperationPlan` / `OperationScenario` / `OperationDiscipline`
（见 `backend/models/models.go:1899-1958`）与前端 `DailyOperationPlan.vue:188-221` 的
「价格文本 → 量化阈值」自动解析。

与 go-stock 的差异（都是刻意的，不是遗漏）：
  1. go-stock 计划由**人在 UI 里手写**（AI 可选生成）。本模块把本仓已有的 **Pitch 决策卡片**
     作为一等输入：`--from-decisions` 可把「T+1 买入指令」自动展开为
     「低开/平开/高开」三套情景预案，买点由卡片 stop_plan / 收盘价推导。
     这符合本仓「指令 = 卡片同源」的铁律（AGENTS.md 工作方式）——**不引入第二套推荐逻辑**，
     情景只是把已有指令的**执行分支**写清楚。
  2. go-stock 的 `OperationScenario.TriggerPriceMin/Max` 靠前端失焦自动填。本模块在**后端**
     归一化（`normalize_plan`），API/CLI/AI 任何入口写入都得到同一份量化阈值，
     不会出现"前端填了后端没填"的不一致。

情景字段契约（JSON 数组元素）：
  描述层：title / condition / action_type / action / position / buy_price_range /
          stop_loss_price / target1 / target2 / strategy / is_best
  量化层（0 = 不监控）：trigger_price_min / trigger_price_max / stop_loss_price_num /
          target1_min / target1_max / target2_min / target2_max
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
CST = timezone(timedelta(hours=8))
CFG_PATH = BASE / "config" / "monitor.yaml"

ACTION_TYPES = ("buy", "wait", "observe", "stop_loss")
PLAN_STATUS = ("pending", "executing", "completed", "expired")

SCENARIO_KEYS = ("title", "condition", "action_type", "action", "position", "buy_price_range",
                 "stop_loss_price", "target1", "target2", "strategy", "is_best",
                 "trigger_price_min", "trigger_price_max", "stop_loss_price_num",
                 "target1_min", "target1_max", "target2_min", "target2_max")

DEFAULT_CFG = {
    "plan": {
        "default_stop_loss_pct": 8.0,
        "default_buy_fraction": "1/3",
        "gap_low_pct": -2.0,
        "gap_high_pct": 2.0,
        "target1_pct": 10.0,
        "target2_pct": 20.0,
        "notify_channels": [],
        "from_decisions_top_n": 5,
    },
    "alert": {
        "stoploss_cooldown_min": 30,
        "target_cooldown_hours": 24,
        "trigger_rearm": True,
    },
    "changes": {
        "poll_types": [8201, 8202, 8193, 4, 16, 8194, 8203, 8204, 8213, 8214, 8215, 8216, 64, 128],
        "focus": ["holdings", "candidates"],
        "push_limit": 20,
        "keep_days": 30,
    },
}

_CFG = {"mtime": None, "cfg": None}


def _deep_merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_cfg(path: Path = None) -> dict:
    """读 config/monitor.yaml（缺文件 → 内置缺省；坏 YAML → 缺省 + 记 _load_error）。"""
    p = Path(path) if path else CFG_PATH
    try:
        mt = p.stat().st_mtime
    except OSError:
        mt = None
    if _CFG["cfg"] is not None and _CFG["mtime"] == mt:
        return _CFG["cfg"]
    cfg = json.loads(json.dumps(DEFAULT_CFG))
    if mt is not None:
        try:
            import yaml
            raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            if isinstance(raw, dict):
                cfg = _deep_merge(cfg, raw)
        except Exception as e:
            cfg["_load_error"] = f"{type(e).__name__}: {e}"
    cfg["_path"] = str(p)
    _CFG.update({"mtime": mt, "cfg": cfg})
    return cfg


# ──────────────────────────────────────────────────────────────
# 文本 → 量化阈值（go-stock DailyOperationPlan.vue:188-221 的 Python 等价实现）
# ──────────────────────────────────────────────────────────────
_NUM = r"(\d+(?:\.\d+)?)"


def parse_price_range(text) -> tuple | None:
    """'460-470元' → (460.0, 470.0)；'400元' → (400.0, 400.0)；无数字 → None。

    兼容 `-` `~` `～` `–` `—` 与 `至`（中文习惯），小数与整数均可。
    """
    if text is None:
        return None
    s = str(text).strip()
    if not s:
        return None
    m = re.search(_NUM + r"\s*(?:[-~～–—至]|到)\s*" + _NUM, s)
    if m:
        a, b = float(m.group(1)), float(m.group(2))
        return (min(a, b), max(a, b))
    m = re.search(_NUM, s)
    if m:
        v = float(m.group(1))
        return (v, v)
    return None


def parse_price(text) -> float:
    """'400元' → 400.0；无数字 → 0.0（与 go-stock parsePrice 同语义：0 = 不监控）。"""
    if text is None:
        return 0.0
    m = re.search(_NUM, str(text))
    return float(m.group(1)) if m else 0.0


def autofill_scenario(sc: dict) -> dict:
    """按 go-stock 的规则，用描述层文本补齐量化层**空缺**字段（不覆盖已有值）。"""
    if not sc.get("trigger_price_min") and not sc.get("trigger_price_max"):
        r = parse_price_range(sc.get("buy_price_range"))
        if r:
            sc["trigger_price_min"], sc["trigger_price_max"] = r
    if not sc.get("stop_loss_price_num"):
        sc["stop_loss_price_num"] = parse_price(sc.get("stop_loss_price"))
    if not sc.get("target1_min") and not sc.get("target1_max"):
        r = parse_price_range(sc.get("target1"))
        if r:
            sc["target1_min"], sc["target1_max"] = r
    if not sc.get("target2_min") and not sc.get("target2_max"):
        r = parse_price_range(sc.get("target2"))
        if r:
            sc["target2_min"], sc["target2_max"] = r
    return sc


def normalize_scenario(sc: dict) -> dict:
    out = {k: sc.get(k) for k in SCENARIO_KEYS}
    out["title"] = str(out.get("title") or "")
    out["condition"] = str(out.get("condition") or "")
    out["action_type"] = str(out.get("action_type") or "observe")
    if out["action_type"] not in ACTION_TYPES:
        raise ValueError(f"action_type 必须是 {ACTION_TYPES}，收到 {out['action_type']!r}")
    for k in ("action", "position", "buy_price_range", "stop_loss_price", "target1",
              "target2", "strategy"):
        out[k] = str(out.get(k) or "")
    out["is_best"] = bool(out.get("is_best"))
    for k in ("trigger_price_min", "trigger_price_max", "stop_loss_price_num",
              "target1_min", "target1_max", "target2_min", "target2_max"):
        v = out.get(k)
        try:
            out[k] = float(v) if v not in (None, "") else None
        except (TypeError, ValueError):
            out[k] = None
    autofill_scenario(out)
    for k in ("trigger_price_min", "trigger_price_max", "stop_loss_price_num",
              "target1_min", "target1_max", "target2_min", "target2_max"):
        if out[k] is None:
            out[k] = 0.0                      # 0 = 不监控（与 go-stock 的零值语义一致，前端不必判 null）
    return out


def normalize_plan(plan: dict) -> dict:
    """校验 + 归一化。抛 ValueError（由 API 转 400）而不是静默改数据。"""
    p = dict(plan)
    p["plan_date"] = str(p.get("plan_date") or datetime.now(CST).strftime("%Y-%m-%d"))[:10]
    p["plan_end_date"] = str(p.get("plan_end_date") or "")[:10]
    if p["plan_end_date"] and p["plan_end_date"] < p["plan_date"]:
        raise ValueError("plan_end_date 不能早于 plan_date")
    code = str(p.get("code") or "").strip().split(".")[0]
    if len(code) != 6 or not code.isdigit():
        raise ValueError(f"code 必须是 6 位数字，收到 {p.get('code')!r}")
    p["code"] = code
    p["name"] = str(p.get("name") or "")
    p["overall_judgment"] = str(p.get("overall_judgment") or "")
    p["summary"] = str(p.get("summary") or "")
    p["risk_warning"] = str(p.get("risk_warning") or "")
    p["remarks"] = str(p.get("remarks") or "")
    p["status"] = str(p.get("status") or "pending")
    if p["status"] not in PLAN_STATUS:
        raise ValueError(f"status 必须是 {PLAN_STATUS}")
    p["enable_alert"] = bool(p.get("enable_alert"))
    p["source"] = str(p.get("source") or "manual")
    scs = p.get("scenarios")
    if isinstance(scs, str):
        try:
            scs = json.loads(scs or "[]")
        except Exception as e:
            raise ValueError(f"scenarios JSON 解析失败: {e}")
    if scs is None:
        scs = []
    if not isinstance(scs, list):
        raise ValueError("scenarios 必须是数组")
    p["scenarios"] = [normalize_scenario(s) for s in scs]
    if not p["scenarios"]:
        raise ValueError("至少需要一个情景（scenarios 为空）")
    dis = p.get("discipline")
    if isinstance(dis, str):
        try:
            dis = json.loads(dis or "[]")
        except Exception:
            dis = []
    p["discipline"] = [{"principle": str((d or {}).get("principle") or ""),
                        "detail": str((d or {}).get("detail") or "")} for d in (dis or [])]
    ch = p.get("notify_channels")
    if isinstance(ch, str):
        try:
            ch = json.loads(ch or "[]")
        except Exception:
            ch = []
    p["notify_channels"] = [str(c) for c in (ch or [])]
    return p


# ──────────────────────────────────────────────────────────────
# 由 Pitch 决策卡片生成 T+1 多情景预案
# ──────────────────────────────────────────────────────────────
def _latest_pitch_file() -> Path:
    import glob as _g
    fs = [Path(x) for x in _g.glob(str(BASE / "logs" / "pitch_v2*.json"))]
    fs = [f for f in fs if not any(t in f.name for t in ("test", "done", "_old"))]
    return max(fs, key=lambda x: x.stat().st_mtime) if fs else None


def _last_close(code: str) -> float:
    """最新交易日收盘（bars_incr.db 优先，回退 bars.db，只读）。取不到返回 0.0。

    ★返回 0 的语义 = "不知道"，调用方必须显式跳过（绝不用假价推区间）——
      这是本仓对"静默用错值"的一贯处理（参见 execution/stop_daemon.py:24-25）。
    """
    import sqlite3
    try:
        from data.cache import CACHE_DIR
    except Exception:
        CACHE_DIR = BASE / "data" / "cache"
    from monitor import code_variants
    variants = code_variants(code)
    if not variants:
        return 0.0
    ph = ",".join("?" for _ in variants)
    for name in ("bars_incr.db", "bars.db"):
        db = Path(CACHE_DIR) / name
        if not db.exists():
            continue
        # ★2026-10-04 D1/B1：immutable 的判据**不在这里自写**，改用唯一判据来源
        #   `data/ro_connect.py::ro_modes()`（守卫 ro_connect.py:71 immutable_allowed：
        #   `-wal`/`-journal` 非空或库文件头第 18/19 字节=2 ⇒ 只给 `mode=ro`）。
        #   原实现无条件把 immutable 当第二级兜底 ⇒ bars.db 这类 **WAL 库**会用 immutable 打开，
        #   它**完全不读 `-wal`** ⇒ 写入方持有未 checkpoint 的 WAL 时**静默少读已提交行**
        #   （受控实验：主文件 1000 行 + -wal 500 行 ⇒ 只读到 1000 行且不报错，证据
        #   _verify/audit_reports/fixes_D.md §D1）——本函数取的正是"最新收盘价"，少读会直接
        #   算错买入区间。保留原"多级回退"本意：守卫通过时 ro_modes 仍返回两级。
        try:
            from data.ro_connect import ro_modes as _ro_modes
            _modes = _ro_modes(db)[0]
        except Exception:                              # 开源包裁剪等：退回普通 mode=ro（仍安全）
            _modes = ("mode=ro",)
        for mode in _modes:
            try:
                con = sqlite3.connect(f"file:{db.as_posix()}?{mode}", uri=True, timeout=15)
                try:
                    r = con.execute(
                        f"SELECT close FROM daily_bar WHERE code IN ({ph}) AND close IS NOT NULL "
                        "ORDER BY date DESC LIMIT 1", variants).fetchone()
                finally:
                    con.close()
                if r and r[0]:
                    return float(r[0])
                break                      # 打开成功但没数据 → 换下一个库，别在同一库上重试
            except sqlite3.Error:
                continue                   # 打不开/被锁 → 换下一个库（immutable 判据来自 ro_modes）
    return 0.0


def limit_pct(code) -> float:
    """该标的的涨跌停幅度（%）：主板 10、创业板/科创板 20、北交所 30。用于把情景区间取满。"""
    c = str(code or "")
    c = "".join(ch for ch in c if ch.isdigit())[:6]
    if c.startswith(("300", "301", "688", "689")):
        return 20.0
    if c.startswith(("4", "8", "92")):
        return 30.0
    return 10.0


def build_plan_from_card(card: dict, last_close: float, cfg: dict = None) -> dict:
    """把一张 Pitch 卡片展开为「低开 / 平开 / 高开」三情景预案。

    ★口径声明：本函数**不改动卡片的方向与分数**，只用卡片已有字段（otype/score/stop_plan/
    upside_est）与最新收盘价，把"T+1 怎么下单"的分支写清楚。买入区间由 收盘价 × (1±gap%)
    推导，止损优先用卡片 stop_plan 的规则文本、数值用默认百分比 —— 都是**可解释的工程缺省**，
    不是推荐，也不构成第二套推荐逻辑（方向来自卡片）。

    ★三情景**划分开盘价空间且互不重叠**（这是相对 go-stock 的一处修正）：
    go-stock 的三情景区间由人工填写，实测会出现区间重叠（同一开盘价触发两条预警）或
    覆盖不全（-3% 开盘落不进"低开 ≤ -2%"填成 "[115.2,117.55] 的窄区间"）。
    这里按 [跌停, 低开线) / [低开线, 高开线] / (高开线, 涨停] 三段切分，边界留 1 分钱互斥，
    且**低开段下界抬到止损价**——跌破止损的开盘属于"逻辑已破"，交给止损情景，不该同时提示买入。
    """
    cfg = cfg or load_cfg()
    pc = cfg["plan"]
    code = str(card.get("code") or "").split(".")[0]
    name = str(card.get("name") or code)
    close = float(last_close or 0)
    gl, gh = float(pc["gap_low_pct"]), float(pc["gap_high_pct"])
    stop_pct = float(pc["default_stop_loss_pct"])
    t1p, t2p = float(pc["target1_pct"]), float(pc["target2_pct"])
    frac = str(pc["default_buy_fraction"])
    sp = card.get("stop_plan") or {}
    stop_rules = sp.get("logic_fail_rules") or []
    stop_text = ("；".join(f"{r.get('name')}：{r.get('rule')}" for r in stop_rules)
                 if stop_rules else f"跌破买入价 {stop_pct:g}%")
    upside = card.get("upside_est")
    tail = f"（卡片 upside_est {upside}% / 胜率估计 {card.get('winrate_est')}）" if upside else ""

    lim = limit_pct(code)
    if close > 0:
        line_low = round(close * (1 + gl / 100), 2)      # 低开线
        line_high = round(close * (1 + gh / 100), 2)     # 高开线
        floor_px = round(close * (1 - lim / 100), 2)
        ceil_px = round(close * (1 + lim / 100), 2)
        stop_price = round(close * (1 - stop_pct / 100), 2)
        buy_floor = max(floor_px, stop_price)            # 低开买入段下界 ≥ 止损价
        seg1 = (buy_floor, round(line_low - 0.01, 2)) if line_low - 0.01 >= buy_floor else (line_low, line_low)
        tg1 = (round(close * (1 + t1p / 100), 2), round(close * (1 + (t1p + 3) / 100), 2))
        tg2 = (round(close * (1 + t2p / 100), 2), round(close * (1 + (t2p + 3) / 100), 2))
    else:
        line_low = line_high = stop_price = 0.0
        seg1 = (0.0, 0.0)
        tg1 = tg2 = (0.0, 0.0)

    def sc(title, cond, action_type, action, buy_range, zone, is_best=False):
        s = {"title": title, "condition": cond, "action_type": action_type, "action": action,
             "position": frac, "buy_price_range": buy_range, "stop_loss_price": stop_text,
             "target1": f"{tg1[0]:g}-{tg1[1]:g}元（减仓 1/2）" if tg1[0] else "",
             "target2": f"{tg2[0]:g}-{tg2[1]:g}元（全部止盈）" if tg2[0] else "",
             "strategy": f"{card.get('otype_name') or card.get('otype') or ''}｜{card.get('mechanism') or ''}{tail}",
             "is_best": is_best}
        s = normalize_scenario(s)
        s["trigger_price_min"], s["trigger_price_max"] = float(zone[0]), float(zone[1])
        s["stop_loss_price_num"] = float(stop_price)
        return s

    scenarios = [
        sc("情景一：低开（最理想）",
           f"开盘落在 {seg1[0]:g}-{seg1[1]:g}（较 {close:g} 低开）并企稳",
           "buy", f"分批建仓（首笔 {frac}）",
           f"{seg1[0]:g}-{seg1[1]:g}元", seg1, is_best=True),
        sc("情景二：平开",
           f"开盘落在 {line_low:g}-{line_high:g}（{gl:g}% ~ +{gh:g}%）",
           "buy", f"按计划建仓（{frac}）", f"{line_low:g}-{line_high:g}元",
           (line_low, line_high)),
        sc("情景三：高开（不追高）",
           f"开盘高于 {line_high:g}（高开 > {gh:g}%）",
           "wait", "不追高；等回落到平开区间再评估（若回调不进区间则当日放弃）",
           f">{line_high:g} 元", (round(line_high + 0.01, 2), ceil_px)),
    ]
    if close <= 0:
        scenarios = []
    return normalize_plan({
        "plan_date": datetime.now(CST).strftime("%Y-%m-%d"),
        "plan_end_date": "",
        "code": code, "name": name,
        "overall_judgment": (f"Pitch {card.get('score')}（{card.get('otype_name') or card.get('otype')}）"
                             f"｜{card.get('note') or ''}"),
        "scenarios": scenarios or [normalize_scenario({
            "title": "情景一：待补价", "condition": "取不到收盘价，无法推导区间 —— 请人工补价",
            "action_type": "observe", "action": "先观察，不使用自动阈值"})],
        "discipline": [
            {"principle": "仓位控制", "detail": f"首笔不超过计划资金的 {frac}，浮盈后才加"},
            {"principle": "止损纪律", "detail": stop_text},
            {"principle": "T+1 口径", "detail": "信号日收盘 → 次日开盘执行；一字板不追（与本仓执行层同口径）"},
        ],
        "summary": f"{name}({code}) {card.get('otype_name') or ''} T+1 多情景预案",
        "risk_warning": card.get("risk_flags_detail") or card.get("risk_flags") or "",
        "status": "pending",
        "enable_alert": False,
        "notify_channels": list(pc.get("notify_channels") or []),
        "source": "pitch_card",
    })


def plans_from_decisions(limit: int = None, cfg: dict = None, pitch_file: Path = None) -> dict:
    """读取最新 Pitch 卡片 → 生成 N 份预案（**只生成，不落库**；落库由调用方决定）。
    返回 {'pitch_file','pitch_date','plans':[...]}；取不到收盘价的卡片以 {"code","skipped"} 如实列出。"""
    cfg = cfg or load_cfg()
    limit = int(limit or cfg["plan"].get("from_decisions_top_n") or 5)
    f = Path(pitch_file) if pitch_file else _latest_pitch_file()
    if not f or not Path(f).exists():
        raise FileNotFoundError("找不到 pitch_v2*.json（先跑 factors/opportunities/pitch_v2.py）")
    data = json.loads(Path(f).read_text(encoding="utf-8"))
    cards = (data.get("pitch") or [])[:limit]
    out = []
    for c in cards:
        close = _last_close(c.get("code"))
        if close <= 0:
            out.append({"code": c.get("code"), "skipped": "取不到收盘价（bars.db 无该代码）"})
            continue
        out.append(build_plan_from_card(c, close, cfg))
    return {"pitch_file": str(f), "pitch_date": data.get("date"), "plans": out}


# ──────────────────────────────────────────────────────────────
# CRUD 门面（薄封装 store，供 API/AI 调用）
# ──────────────────────────────────────────────────────────────
def create(plan: dict) -> dict:
    from monitor import store
    return store.save_plan(normalize_plan(plan))


def update(plan: dict) -> dict:
    from monitor import store
    if not plan.get("id"):
        raise ValueError("更新必须带 id")
    return store.save_plan(normalize_plan(plan))


def get(pid: int) -> dict:
    from monitor import store
    return store.get_plan(pid)


def remove(pid: int) -> bool:
    from monitor import store
    return store.delete_plan(pid)


def list_(active_on: str = None, date: str = None, status: str = None, limit: int = 200) -> list:
    from monitor import store
    return store.list_plans(date=date, status=status, active_on=active_on, limit=limit)


def set_status(pid: int, status: str) -> dict:
    if status not in PLAN_STATUS:
        raise ValueError(f"status 必须是 {PLAN_STATUS}")
    from monitor import store
    return store.set_plan_fields(pid, status=status)


def set_alert(pid: int, enable: bool) -> dict:
    from monitor import store
    return store.set_plan_fields(pid, enable_alert=bool(enable))


TEMPLATE = {
    "plan_date": "2026-10-09",
    "plan_end_date": "",
    "code": "600519",
    "name": "贵州茅台",
    "overall_judgment": "总体判断（可留空）",
    "scenarios": [{
        "title": "情景一：低开",
        "condition": "开盘 ≤ 1500",
        "action_type": "buy",
        "action": "分批建仓",
        "position": "1/3",
        "buy_price_range": "1480-1500元",
        "stop_loss_price": "1450元",
        "target1": "1600-1650元（减仓1/2）",
        "target2": "1750-1800元（全部止盈）",
        "strategy": "备注",
        "is_best": True,
        "trigger_price_min": 1480, "trigger_price_max": 1500,
        "stop_loss_price_num": 1450,
        "target1_min": 1600, "target1_max": 1650,
        "target2_min": 1750, "target2_max": 1800,
    }],
    "discipline": [{"principle": "仓位控制", "detail": "首笔不超过计划资金 1/3"}],
    "summary": "一句话总结",
    "risk_warning": "风险提示",
    "status": "pending",
    "remarks": "",
    "enable_alert": True,
    "notify_channels": [],
    "source": "manual",
}


def main(argv: list = None) -> int:
    import argparse
    import sys
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="每日操作计划（多情景预案）")
    ap.add_argument("--template", action="store_true", help="打印计划 JSON 模板")
    ap.add_argument("--list", action="store_true", help="列出计划")
    ap.add_argument("--date", help="按 plan_date 过滤")
    ap.add_argument("--active-on", help="列出该日生效的计划")
    ap.add_argument("--from-decisions", action="store_true", help="用最新 Pitch 卡片生成预案")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--write", action="store_true", help="配合 --from-decisions：真正落库")
    ap.add_argument("--enable-alert", action="store_true", help="落库时打开盘中预警")
    ap.add_argument("--add-file", help="从 JSON 文件新增计划")
    ap.add_argument("--delete", type=int, help="删除指定 id")
    a = ap.parse_args(argv)

    if a.template:
        print(json.dumps(TEMPLATE, ensure_ascii=False, indent=2))
        return 0
    if a.list or (not a.from_decisions and not a.add_file and not a.delete):
        for p in list_(active_on=a.active_on, date=a.date):
            flag = "🔔" if p["enable_alert"] else "  "
            print(f"{flag} id={p['id']:<4} {p['plan_date']} {p['code']} {p['name']:<8} "
                  f"[{p['status']}] 情景{len(p['scenarios'])} · {p['summary'][:40]}")
        return 0
    if a.from_decisions:
        r = plans_from_decisions(a.limit)
        print(f"来源: {r['pitch_file']}  pitch_date={r['pitch_date']}")
        for p in r["plans"]:
            if p.get("skipped"):
                print(f"  ⚠ 跳过 {p['code']}: {p['skipped']}")
                continue
            print(f"  {p['code']} {p['name']}: {len(p['scenarios'])} 情景")
            for s in p["scenarios"]:
                print(f"     - {s['title']} | {s['action_type']} | 触发 {s['trigger_price_min']:g}"
                      f"-{s['trigger_price_max']:g} | 止损 {s['stop_loss_price_num']:g}")
            if a.write:
                plan = dict(p)
                plan["enable_alert"] = bool(a.enable_alert)
                res = create(plan)
                print(f"     → 落库 id={res['id']} ({res['action']})")
        if not a.write:
            print("\n（未落库；加 --write 落库，加 --enable-alert 同时打开盘中预警）")
        return 0
    if a.add_file:
        plan = json.loads(Path(a.add_file).read_text(encoding="utf-8"))
        res = create(plan)
        print(f"新增成功 id={res['id']}")
        return 0
    if a.delete:
        print("删除成功" if remove(a.delete) else "计划不存在")
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
