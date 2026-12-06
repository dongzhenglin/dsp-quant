# -*- coding: utf-8 -*-
"""risk/hot_flag.py — 「热度点名」负面清单（levistock 开盘红口径）★2026-10-04 第十二批

## 定位：**风控层**的反向信号，不是选股因子
九步入池链（`validation/levistock_nine_step.py`，2026-10-04）实测：
**当天被开盘红点名为"风向标"或出现在正面事件流里的股票，之后 20 个交易日跑输** ——
ICIR **-0.274 / -0.283**（t = **-5.6 / -6.3**），2024/25/26 **分年同号不翻转**，IC 胜率 0.41。
⇒ 这是**稳定的反向/关注度效应**；但它的**做多方向退化**（反向打分下绝大多数股票同分 ⇒ `nlargest`
退化成"按代码序取前 N"）⇒ **不能当多头选股因子**，只能当**回避/减配**用。

## 三条纪律（写进代码，防止误用）
1. **T+1 安全**：只用 **≤ as_of** 的交易日数据（flag 在该日收盘才可知），买在 t+1 开盘 ⇒ 无前视。
   `as_of` 默认取**交易日历**里"最近已收盘交易日"，**不用系统日期**（否则休市日会错位）。
2. **默认关闭**（`config/negative_list.yaml::enable: false`）：本效应在**低换手防守组合**上的增量≈0
   （实测 Δ = +0.000~+0.035pp/期），主要价值在**追热点/动量型选股**；未在对应策略上复算前不默认生效。
3. **不改分数、只给证据**：本模块只产出 flag 与建议权重；**扣分/剔除由风控层决定**
   （已接线：`risk/fake_signal_flags.py` 的 **FS-13** → `factors/opportunities/stock_check.py` 扣分）。

## 数据边界（与结论一起读）
* 来源：`data/cache/sentiment_ext.db`（`pool_rows_kph[pool_type='wind']` + `market_flow_kph[tag_attr=2]`）。
* 信号窗口 **2024-06-03 ~ 2026-09-30（568 个交易日）**，由上游可回溯性决定；
  **不覆盖 2021-2023**，跨期外推需先补数。
* `pool_rows_kph(wind)` 有 **3 天缺口**（2024-10-08/09/10：上游返回退化的假名单，适配器按规矩不落盘）
  ⇒ 这 3 天**不会**产生任何 flag（如实如此，不编造）。

用法：
    from risk.hot_flag import flag_map, flag_one, filter_codes, derate_scores
    flag_map("2026-09-30")            # {code: {...}}
    flag_one("600519", "2026-09-30")  # 单只
    python -X utf8 risk/hot_flag.py --audit --date 2026-09-30
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.cache import DEFAULT_DB as _BARS_DB          # noqa: E402  （沿用本仓路径解析纪律）

SIGNAL_DB = BASE / "data" / "cache" / "sentiment_ext.db"
CAL_DB = BASE / "data" / "cache" / "sector.db"
CONFIG = BASE / "config" / "negative_list.yaml"
CONFIG_EXAMPLE = BASE / "config" / "negative_list.yaml.example"

DEFAULTS: Dict[str, Any] = {
    "enable": False,
    "level": "WARN",
    "lookback_days": 5,
    "min_hits": 1,
    "derate_weight": 0.5,
    "block_on_hits": 4,
    "sources": {"wind": True, "events": True},
    "note": "热度点名负面清单（开盘红风向标 / 正面事件流）——默认关闭，见 risk/hot_flag.py 头部",
}

_CACHE: Dict[Tuple[str, int], Dict[str, Dict[str, Any]]] = {}


# ---------------------------------------------------------------- 配置
def load_config(force: bool = False) -> Dict[str, Any]:
    """读配置（缺主文件回退 .example，再不行用 DEFAULTS）；缺键用默认值兜底，**不崩**。"""
    global _CFG
    if not force and _CFG is not None:
        return _CFG
    cfg = dict(DEFAULTS)
    for p in (CONFIG, CONFIG_EXAMPLE):
        if p.exists():
            try:
                import yaml
                data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
                cfg.update({k: v for k, v in data.items() if v is not None})
                break
            except Exception:                                    # noqa: BLE001
                pass
    src = dict(DEFAULTS["sources"])
    src.update(cfg.get("sources") or {})
    cfg["sources"] = src
    _CFG = cfg
    return cfg


_CFG: Optional[Dict[str, Any]] = None


# ---------------------------------------------------------------- 交易日历
__all__ = ["flag_map", "flag_one", "filter_codes", "derate_scores", "audit",
           "load_config", "resolve_as_of", "trading_days_back", "signal_window", "SIGNAL_DB"]


def _ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)


def resolve_as_of(date: Optional[str] = None) -> str:
    """把任意日期归到**最近一个已收盘交易日**（≤ 输入日）；日历不可用时原样返回输入。"""
    d = (date or datetime.now().strftime("%Y-%m-%d")).replace("-", "")
    if not CAL_DB.exists():
        return f"{d[:4]}-{d[4:6]}-{d[6:]}"
    try:
        con = _ro(CAL_DB)
        try:
            row = con.execute("SELECT MAX(date) FROM trading_calendar "
                              "WHERE is_trading_day=1 AND date<=?", (d,)).fetchone()
        finally:
            con.close()
        if row and row[0]:
            s = str(row[0])
            return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    except Exception:                                            # noqa: BLE001
        pass
    return f"{d[:4]}-{d[4:6]}-{d[6:]}"


def trading_days_back(as_of: str, n: int) -> List[str]:
    """as_of（含）往前 n 个交易日（升序）。"""
    a = as_of.replace("-", "")
    if not CAL_DB.exists():
        return [as_of]
    con = _ro(CAL_DB)
    try:
        rows = [str(r[0]) for r in con.execute(
            "SELECT date FROM trading_calendar WHERE is_trading_day=1 AND date<=? "
            "ORDER BY date DESC LIMIT ?", (a, max(1, int(n))))]
    finally:
        con.close()
    return [f"{s[:4]}-{s[4:6]}-{s[6:8]}" for s in reversed(rows)]


def _iso(s: Any) -> str:
    """任意日期写法 → `YYYY-MM-DD`（★必须**先剥所有分隔符**：库内 `as_of` 已经是 `2024-06-03`，
    直接按位置插 `-` 会得到 `2024--0-6-` 这种垃圾日期 —— 本批自测抓出的真 bug）。"""
    d = "".join(ch for ch in str(s) if ch.isdigit())[:8]
    return f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) == 8 else str(s)


def signal_window() -> Tuple[Optional[str], Optional[str]]:
    """负面清单**数据可得窗口**（min/max as_of，两条来源取并集）。

    ★用途：任何组合层复算**必须**把评估窗口对齐到这里 —— 窗口之外没有 flag，
    打分若全为 0/全并列，`nlargest` 会退化成"按代码序取前 N"（本批实测过的方法学缺陷）。
    """
    if not SIGNAL_DB.exists():
        return None, None
    con = _ro(SIGNAL_DB)
    try:
        row = con.execute(
            "SELECT MIN(d), MAX(d) FROM (SELECT as_of d FROM pool_rows_kph WHERE pool_type='wind' "
            "UNION SELECT as_of FROM market_flow_kph)").fetchone()
    finally:
        con.close()
    if not row or not row[0]:
        return None, None
    return _iso(row[0]), _iso(row[1])


# ---------------------------------------------------------------- flag 计算
def _norm_code(c: Any) -> str:
    """代码归一 → 6 位裸码（★本仓代码变体纪律：`600519` / `600519.SH` / `sh600519` 必须同一只票）。

    为什么必须做：上游 `pool_rows_kph.code` 是 6 位裸码，而下游面板/持仓里是 `000001.SZ`、
    监控层用 `sz000001` —— 不归一会**静默查不到**（返回 None ⇒ flag 形同虚设）。自测 G1 守这条。
    """
    s = str(c or "").strip().lower()
    if s[:2] in ("sh", "sz", "bj"):
        s = s[2:]
    s = s.split(".")[0]
    return s.zfill(6) if s.isdigit() else s


def flag_map(date: Optional[str] = None, lookback_days: Optional[int] = None,
             cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Dict[str, Any]]:
    """返回 {code: {"hits","days","why","level","derate","sources"}}（窗口内被点名的股票）。

    ★命中口径（两类上游，均"当日收盘可知"）：
      · `wind`  —— 开盘红**风向标**名单（当天被点名关注的强势股）
      · `events`——盘面事件流里 `tag_attr=2`（正面）事件点名的股票（大单一字/直线拉升…）
    次数 = 窗口内命中的(日,来源)对数；`block_on_hits` 决定升级 BLOCK。
    """
    cfg = cfg or load_config()
    as_of = resolve_as_of(date)
    lb = int(lookback_days if lookback_days is not None else cfg.get("lookback_days", 5))
    key = (as_of, lb)
    if key in _CACHE:
        return _CACHE[key]
    out: Dict[str, Dict[str, Any]] = {}
    if not SIGNAL_DB.exists():
        _CACHE[key] = out
        return out
    days = trading_days_back(as_of, lb)
    src = cfg.get("sources") or {}
    con = _ro(SIGNAL_DB)
    try:
        for d in days:
            if src.get("wind", True):
                for (c,) in con.execute(
                        "SELECT DISTINCT code FROM pool_rows_kph WHERE pool_type='wind' AND as_of=?",
                        (d,)):
                    k = _norm_code(c)
                    r = out.setdefault(k, {"hits": 0, "days": [], "sources": [], "why": []})
                    r["hits"] += 1
                    r["days"].append(d)
                    if "wind" not in r["sources"]:
                        r["sources"].append("wind")
                    r["why"].append(f"{d} 开盘红风向标")
            if src.get("events", True):
                for stocks in con.execute(
                        "SELECT stocks FROM market_flow_kph WHERE tag_attr=2 AND as_of=? "
                        "AND stocks IS NOT NULL AND stocks<>''", (d,)):
                    for c in str(stocks[0]).split(","):
                        k = _norm_code(c)
                        if not k.isdigit():
                            continue
                        r = out.setdefault(k, {"hits": 0, "days": [], "sources": [], "why": []})
                        r["hits"] += 1
                        r["days"].append(d)
                        if "events" not in r["sources"]:
                            r["sources"].append("events")
                        r["why"].append(f"{d} 正面事件点名")
    finally:
        con.close()
    lv = str(cfg.get("level") or "WARN").upper()
    block_at = int(cfg.get("block_on_hits", 4) or 4)
    min_hits = int(cfg.get("min_hits", 1) or 1)
    derate = float(cfg.get("derate_weight", 0.5) or 0.5)
    res: Dict[str, Dict[str, Any]] = {}
    for k, r in out.items():
        if r["hits"] < min_hits:
            continue
        level = "BLOCK" if r["hits"] >= block_at else lv
        res[k] = {"code": k, "hits": r["hits"], "days": sorted(set(r["days"])),
                  "sources": r["sources"], "level": level, "derate": derate,
                  "as_of": as_of, "window": f"{days[0]}~{days[-1]}" if days else as_of,
                  "why": "；".join(r["why"][:4])}
    _CACHE[key] = res
    return res


def flag_one(code: str, date: Optional[str] = None,
             cfg: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """单只股票的 flag（未命中返回 None）。★供 `risk/fake_signal_flags.py` 逐票调用（内部按日缓存）。"""
    cfg = cfg or load_config()
    if not cfg.get("enable"):
        return None
    return flag_map(date, cfg=cfg).get(_norm_code(code))


def filter_codes(codes: Sequence[str], date: Optional[str] = None,
                 drop_levels: Tuple[str, ...] = ("BLOCK",),
                 cfg: Optional[Dict[str, Any]] = None) -> Tuple[List[str], List[Dict[str, Any]]]:
    """按负面清单分流：(保留, 被剔除)。默认只剔 BLOCK 级（WARN 交给消费方减配）。"""
    cfg = cfg or load_config()
    if not cfg.get("enable"):
        return list(codes), []
    fm = flag_map(date, cfg=cfg)
    kept, dropped = [], []
    for c in codes:
        r = fm.get(_norm_code(c))
        if r and r["level"] in drop_levels:
            dropped.append(r)
        else:
            kept.append(c)
    return kept, dropped


def derate_scores(score, date: Optional[str] = None, cfg: Optional[Dict[str, Any]] = None):
    """对打分矩阵（index=日期, columns=代码）按 flag **乘**建议权重（不改列名/形状）。

    · 只作用于**打分日 == as_of** 的那些行（历史行不受影响 ⇒ 可直接用于回测复算）；
    · WARN → ×derate_weight；BLOCK → ×0（等价剔除）；
    · `enable=false` 时**原样返回**（默认不生效）。
    """
    cfg = cfg or load_config()
    if not cfg.get("enable"):
        return score
    import pandas as pd
    as_of = resolve_as_of(date)
    fm = flag_map(as_of, cfg=cfg)
    if not fm:
        return score
    out = score.copy()
    idx = [i for i in out.index if str(i)[:10] == as_of]
    for i in idx:
        for c in out.columns:
            r = fm.get(_norm_code(c))
            if not r:
                continue
            out.at[i, c] = out.at[i, c] * (0.0 if r["level"] == "BLOCK" else float(r["derate"]))
    return out


def audit(date: Optional[str] = None, cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """自检/审计：某日的 flag 规模与样例（供 CLI 与自测用）。"""
    cfg = cfg or load_config()
    as_of = resolve_as_of(date)
    fm = flag_map(as_of, cfg=cfg)
    by_src: Dict[str, int] = {}
    for r in fm.values():
        for s in r["sources"]:
            by_src[s] = by_src.get(s, 0) + 1
    lv: Dict[str, int] = {}
    for r in fm.values():
        lv[r["level"]] = lv.get(r["level"], 0) + 1
    return {"enable": bool(cfg.get("enable")), "as_of": as_of,
            "window": (list(fm.values())[0]["window"] if fm else None),
            "flagged": len(fm), "by_level": lv, "by_source": by_src,
            "lookback_days": cfg.get("lookback_days"),
            "top": sorted(fm.values(), key=lambda r: -r["hits"])[:5],
            "config": {k: cfg.get(k) for k in ("level", "min_hits", "derate_weight", "block_on_hits")}}


def main() -> int:
    ap = argparse.ArgumentParser(description="热度点名负面清单（开盘红风向标/正面事件流）")
    ap.add_argument("--date", default="", help="交易日（缺省=交易日历最近已收盘交易日）")
    ap.add_argument("--lookback", type=int, default=0, help="覆盖回看交易日数")
    ap.add_argument("--code", default="", help="查单只")
    ap.add_argument("--audit", action="store_true", help="打印当日 flag 规模与样例（默认行为）")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    if args.code:
        r = flag_one(args.code, args.date or None)
        print(json.dumps(r or {"code": args.code, "hit": False,
                               "note": "未命中或 enable=false（见 config/negative_list.yaml）"},
                         ensure_ascii=False, indent=1))
        return 0
    rep = audit(args.date or None)
    if args.json:
        print(json.dumps(rep, ensure_ascii=False, indent=1))
    else:
        print(f"热度点名负面清单：enable={rep['enable']}  as_of={rep['as_of']}  "
              f"窗口={rep['window']}  命中 {rep['flagged']} 只  {rep['by_level']}  {rep['by_source']}")
        for r in rep["top"]:
            print(f"  {r['code']} hits={r['hits']} {r['level']} | {r['why'][:80]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
