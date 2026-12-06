# -*- coding: utf-8 -*-
r"""strategy/event_exclusion.py — 事件排雷（Pitch 候选的负向事件否决）

定位：**只做否决，不做多头 alpha**。G5 的实证是「预亏/减持/回购」等事件
多为负向/稀疏，不能构成多头因子；正确用法是从候选里剔除近期负向事件股。

三类事件（配置 `config/selection_protocol.yaml::hard_exclusions`）：
  * preloss   预亏（announcement_index title 含「预亏」）
  * reduction 减持（含「减持」，排除「不减持/未减持/不减持承诺」）
  * lockup    解禁（hot_rank.db::lifting 的未来 lift_date 窗口）

PIT：公告用 `substr(available_at,1,10)`（与 G5 事件研究同口径）；解禁用未来窗口
（`lift_date between date and date+window`），属于「已知未来事件」，不是前视。

用法：
  from strategy.event_exclusion import load_event_map, apply_event_exclusions
  m = load_event_map(["600519.SH"], "2026-12-04")   # {code6: [{type,date,title}]}
  kept, excluded = apply_event_exclusions(items, "2026-12-04")
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.cache import CACHE_DIR as _CACHE_DIR          # noqa: E402
from data.ro_connect import connect_ro                 # noqa: E402

ANN_DB = _CACHE_DIR / "announcement.db"
LIFT_DB = _CACHE_DIR / "hot_rank.db"

# 关键词与排除词（与 _tmp/g5_event_study.py 的 G5 口径一致；扩展词单独注释）
RULES = {
    "preloss": {"kw": ["预亏"], "ex": []},
    "reduction": {"kw": ["减持"], "ex": ["不减持", "未减持", "未实施减持", "不减持承诺",
                                          "减持计划实施完毕", "提前终止减持"]},
}


def _code6(code) -> str:
    s = str(code or "").strip().upper()
    for pre in ("SH.", "SZ.", "BJ."):
        if s.startswith(pre):
            s = s[3:]
    return s.split(".")[0].zfill(6) if s else ""


def classify_title(title: str) -> list:
    """标题 → 命中的事件类型列表（纯函数，可单测）。"""
    t = str(title or "")
    out = []
    for name, cfg in RULES.items():
        if any(k in t for k in cfg["kw"]) and not any(e in t for e in cfg["ex"]):
            out.append(name)
    return out


def _window(date: str, days: int) -> tuple:
    try:
        d = datetime.strptime(str(date)[:10], "%Y-%m-%d")
    except Exception:
        d = datetime.now()
    return ((d - timedelta(days=int(days))).strftime("%Y-%m-%d"), d.strftime("%Y-%m-%d"))


def load_event_map(codes, date: str, window_days: int = 20,
                   cfg: dict | None = None) -> dict:
    """{code6: [{"type": "preloss"/"reduction"/"lockup", "date": ..., "title": ...}]}。

    只查传入的少量候选（≤50），失败返回 {}（不阻断主链）。
    """
    cs = sorted({_code6(c) for c in (codes or []) if c})
    if not cs or not date:
        return {}
    hx = (cfg or {}).get("hard_exclusions") or {}
    want = {
        "preloss": bool(hx.get("event_preloss", True)),
        "reduction": bool(hx.get("event_reduction", True)),
        "lockup": bool(hx.get("event_lockup", True)),
    }
    days = int(window_days or hx.get("event_window_days", 20) or 20)
    since, until = _window(date, days)
    out = {}

    # ---- 公告类：预亏 / 减持 ----
    if want["preloss"] or want["reduction"]:
        try:
            con = connect_ro(ANN_DB, timeout=60)
            try:
                ph = ",".join("?" * len(cs))
                rows = con.execute(
                    f"SELECT code, substr(available_at,1,10) d, title "
                    f"FROM announcement_index WHERE code IN ({ph}) "
                    f"AND substr(available_at,1,10)>=? AND substr(available_at,1,10)<=?",
                    (*cs, since, until)).fetchall()
            finally:
                con.close()
            for code, d, title in rows:
                c6 = _code6(code)
                for typ in classify_title(title):
                    if not want.get(typ, False):
                        continue
                    out.setdefault(c6, [])
                    if len(out[c6]) < 8:
                        out[c6].append({"type": typ, "date": str(d)[:10],
                                        "title": str(title or "")[:120]})
        except Exception:
            pass

    # ---- 解禁类：未来 lift_date 窗口 ----
    if want["lockup"]:
        try:
            con = connect_ro(LIFT_DB, timeout=30)
            try:
                ph = ",".join("?" * len(cs))
                fwd = (datetime.strptime(until, "%Y-%m-%d") +
                       timedelta(days=days)).strftime("%Y-%m-%d")
                rows = con.execute(
                    f"SELECT stock_code, lift_date, ratio FROM lifting "
                    f"WHERE stock_code IN ({ph}) AND lift_date>=? AND lift_date<=?",
                    (*cs, until, fwd)).fetchall()
            finally:
                con.close()
            for code, d, ratio in rows:
                c6 = _code6(code)
                out.setdefault(c6, [])
                if len(out[c6]) < 8:
                    out[c6].append({"type": "lockup", "date": str(d)[:10],
                                    "title": f"解禁 {ratio if ratio is not None else '—'}%"})
        except Exception:
            pass
    return out


def event_reason(hits) -> str | None:
    """事件命中 → 否决原因（优先级：preloss > reduction > lockup）。"""
    types = {h.get("type") for h in (hits or []) if isinstance(h, dict)}
    for typ in ("preloss", "reduction", "lockup"):
        if typ in types:
            return "EVENT_" + typ.upper()
    return None


def apply_event_exclusions(items, date: str, cfg: dict | None = None,
                           maps: dict | None = None) -> tuple[list, list]:
    """候选 → (保留, 排除[{code,reason,events}])。只做否决。"""
    items = [x for x in (items or []) if isinstance(x, dict) and x.get("code")]
    if not items:
        return [], []
    if maps is None:
        maps = load_event_map([x.get("code") for x in items], date, cfg=cfg)
    kept, excluded = [], []
    for it in items:
        c6 = _code6(it.get("code"))
        hits = maps.get(c6) or maps.get(str(it.get("code"))) or []
        reason = event_reason(hits)
        if reason:
            excluded.append({"code": it.get("code"), "reason": reason, "events": hits[:3]})
        else:
            kept.append(it)
    return kept, excluded


def main() -> int:
    import argparse
    import json
    ap = argparse.ArgumentParser(description="事件排雷（预亏/减持/解禁）")
    ap.add_argument("--codes", default="", help="逗号分隔代码；空=只自检")
    ap.add_argument("--date", default=None)
    ap.add_argument("--window", type=int, default=20)
    args = ap.parse_args()
    date = args.date or datetime.now().strftime("%Y-%m-%d")
    codes = [c.strip() for c in args.codes.split(",") if c.strip()]
    if not codes:
        print("自检 classify_title:",
              classify_title("2026年年度业绩预亏公告"),
              classify_title("股东拟减持不超过2%股份"),
              classify_title("控股股东承诺不减持"),
              classify_title("首次公开发行限售股上市流通"))
        return 0
    m = load_event_map(codes, date, args.window)
    print(json.dumps(m, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
