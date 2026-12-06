# -*- coding: utf-8 -*-
r"""strategy/seat_flow_classifier.py — 龙虎榜席位行为分类（公开代理，非账户级）

定位：数据边界第 94 条已确认「账户级投资者分类」无公开日频源。本模块用**龙虎榜席位**
做最接近的公开代理（数据边界第 95 条）：

  · 机构专用 → 机构行为（中期资金）
  · 沪/深股通专用 → 北向
  · 23 个游资席位（config/seat_tags.yaml）→ 游资/大户
  · 东方财富/拉萨系 → 散户通道
  · 其余营业部 → 其他

输出：`{code: {inst_net_20, north_net_20, hot_net_20, retail_net_20, total_net_20, n_days}}`
**只做确认/披露，不做硬过滤、不预测个股**；证据（lhb_jg_cnt_20 ICIR 0.900）只支持
「机构席位净买」作为中长期确认，不支持把游资当买入信号。

用法：
  from strategy.seat_flow_classifier import load_flow, annotate
  f = load_flow(["600519.SH"], "2026-12-03")
  items = annotate(items, "2026-12-03")
"""
from __future__ import annotations

import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from data.cache import CACHE_DIR as _CACHE_DIR          # noqa: E402
from data.ro_connect import connect_ro                 # noqa: E402

DB = _CACHE_DIR / "seat_flow.db"
CFG = BASE / "config" / "seat_tags.yaml"
COLS = ("inst_net", "north_net", "hot_net", "retail_net", "total_net")


def _code6(code) -> str:
    c = str(code or "").strip().upper()
    for pre in ("SH.", "SZ.", "BJ."):
        if c.startswith(pre):
            c = c[3:]
    return c.split(".")[0].zfill(6)


def load_cfg() -> dict:
    try:
        import yaml
        return yaml.safe_load(CFG.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}


def classify(name: str, cfg: dict | None = None) -> str:
    cfg = cfg or load_cfg()
    n = str(name or "")
    if not n:
        return "other"
    if any(k and k in n for k in (cfg.get("institution") or [])):
        return "inst"
    if any(k and k in n for k in (cfg.get("northbound") or [])):
        return "north"
    for item in (cfg.get("hot_money") or []):
        for seat in (item.get("seats") or []):
            if seat and (seat == n or seat in n or n in seat):
                return "hot"
    if any(k and k in n for k in (cfg.get("retail") or [])):
        return "retail"
    return "other"


def load_flow(codes, date: str, lookback: int = 20, db_path=None) -> dict:
    """最近 lookback 个**有龙虎榜记录的交易日**（不是自然日）的分类净买合计。"""
    import pandas as pd
    cs = sorted({_code6(c) for c in (codes or []) if c})
    if not cs or not date:
        return {}
    p = Path(db_path or DB)
    if not p.exists():
        return {}
    try:
        since = (datetime.strptime(str(date)[:10], "%Y-%m-%d") -
                 timedelta(days=int(lookback) * 2 + 5)).strftime("%Y-%m-%d")
    except Exception:
        since = "1990-01-01"
    con = connect_ro(p, timeout=30)
    try:
        ph = ",".join("?" * len(cs))
        df = pd.read_sql_query(
            f"SELECT code, date, {','.join(COLS)} FROM seat_flow_daily "
            f"WHERE code IN ({ph}) AND date<=? AND date>=? ORDER BY code, date",
            con, params=(*cs, str(date)[:10], since))
    finally:
        con.close()
    if df.empty:
        return {}
    g = df.groupby("code", group_keys=False).tail(int(lookback))
    agg = g.groupby("code")[list(COLS)].sum()
    days = g.groupby("code").size()
    last = g.groupby("code")["date"].max()
    out = {}
    for c in agg.index:
        out[str(c)] = {k: float(agg.loc[c, k]) for k in COLS}
        out[str(c)]["n_days"] = int(days.get(c, 0))
        out[str(c)]["last_date"] = str(last.get(c, "") or "")
    return out


def _role(otype) -> str:
    return "hot" if str(otype or "") in ("breakout", "reversal", "event", "pv_consensus") else "inst"


def annotate(items, date: str, lookback: int = 20, db_path=None) -> list:
    """给候选加 seat_flow / seat_confirm 字段（原地 + 返回）。

    confirm 规则：中期型（value/revalue/quality_gap）看机构净买 >0；
    短线型（breakout/reversal/event/pv_consensus）看游资净买 >0。
    **只标注，不剔除**。
    """
    items = [x for x in (items or []) if isinstance(x, dict) and x.get("code")]
    if not items:
        return items
    flows = load_flow([x.get("code") for x in items], date, lookback, db_path)
    for it in items:
        c6 = _code6(it.get("code"))
        f = flows.get(c6) or {}
        it["seat_flow"] = f or None
        if not f:
            it["seat_confirm"] = None
            continue
        role = _role(it.get("otype"))
        key = "hot_net" if role == "hot" else "inst_net"
        it["seat_confirm"] = bool(f.get(key, 0.0) > 0)
        it["seat_confirm_role"] = role
        it["seat_confirm_value"] = f.get(key)
    return items


def rank_with_seat_confirm(items, date: str, score_key: str = "score",
                           bucket: float = 0.5, db_path=None) -> list:
    """Pitch 排序：**同分桶内**机构净买为正的优先；游资只提示，不参与排序加分。

    规则：
      1. 先按 `round(score / bucket)` 降序（同桶视为同分）；
      2. 同桶内机构净买 >0 的排前；
      3. 再按原始 score 降序、code 升序（确定性）。
    不改变分数，只改变同分次序。
    """
    items = annotate(list(items or []), date, db_path=db_path)
    def _key(x):
        try:
            s = float(x.get(score_key) or 0.0)
        except (TypeError, ValueError):
            s = 0.0
        b = round(s / float(bucket or 0.5))
        f = x.get("seat_flow") or {}
        inst = 1 if float(f.get("inst_net") or 0.0) > 0 else 0
        return (-b, -inst, -s, str(x.get("code") or ""))
    return sorted(items, key=_key)


def main() -> int:
    import argparse
    import json
    ap = argparse.ArgumentParser()
    ap.add_argument("--codes", default="")
    ap.add_argument("--date", default=None)
    ap.add_argument("--lookback", type=int, default=20)
    args = ap.parse_args()
    from datetime import datetime
    date = args.date or datetime.now().strftime("%Y-%m-%d")
    if not args.codes:
        print("self-test:", classify("机构专用"), classify("深股通专用"),
              classify("东方财富证券股份有限公司拉萨团结路第二证券营业部"),
              classify("国泰君安证券股份有限公司上海江苏路证券营业部"))
        return 0
    codes = [c.strip() for c in args.codes.split(",") if c.strip()]
    print(json.dumps(load_flow(codes, date, args.lookback), ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
