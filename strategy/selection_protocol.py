# -*- coding: utf-8 -*-
r"""strategy/selection_protocol.py — DSH-Select 2.0 选择协议（P0 落地）

定位：把「选股」拆成四个**确定性**决策，供 `report/daily_signal.py` 与
`strategy/pool_layers.py` 共用，避免每条链路各写一套口径：

  1. **Regime 政策**：half 档（0<cash<1）是否允许选股。旧实现「half 即停选」，
     与「择时对 turn_low 纯损害」的实证冲突；本模块改为「选股照跑、权重 ×(1-cash)」，
     只有 cash>=exit_at（默认 1.0）才停止新买。
  2. **持有缓冲**：TopN 持有、掉出 TopBand 才卖。实证（584 只 PIT 池，2019-2026）：
     11.66%→13.13%、回撤 −15.7%→−13.7%、换手 −29%；收益改善 t=1.41 不显著，
     但回撤/换手改善在两个池都稳健。
  3. **通道预算**：C0/C1/C2/C3 的资金上限（证据加权；0 = 只研究/排雷）。
  4. **硬排除**：ST/退市/Beneish HIGH/假信号 BLOCK。只做否决，不做收益预测。

纪律：
  * 纯确定性函数；不调用 AI、不预测个股、不联网；
  * 配置缺失/损坏 ⇒ 内置 `DEFAULT` 兜底（不崩溃）；
  * **预算 0 是默认**：任何公式/通道未过九步链，不得直接给资金；
  * 本模块不写任何生产库；只读配置与只读日志/映射。

用法：
  python strategy/selection_protocol.py --selftest     # 打印策略/预算/缓冲示例
  python strategy/selection_protocol.py --json         # 输出配置 JSON（供 API/UI）
"""
from __future__ import annotations

import copy
import json
import os
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

DEFAULT = {
    "version": 1,
    "enabled": True,
    "mode": "active",
    "regime": {
        "allow_selection_in_half": True,
        "exit_at": 1.0,
        "clear_decision_at_half": False,
    },
    "hold_band": {
        "enabled": True,
        "top_n": 20,
        "band": 35,
        "min_hold_days": 0,
    },
    "channels": {
        "c0_turn_low": {"enabled": True, "budget": 0.60, "top_n": 20,
                        "rebalance_days": 40, "weight": "equal", "mode": "reference"},
        "c1_orthogonal": {"enabled": True, "budget": 0.15, "max_names": 15,
                          "require_passport": True, "formula": ""},
        "c2_event_exclusion": {"enabled": True, "budget": 0.0, "window_days": 20,
                               "events": ["preloss", "reduction", "lockup"]},
        "c3_pitch": {"enabled": True, "budget": 0.20, "max_names": 3, "stop": "atr3"},
        "c4_formula": {"enabled": False, "budget": 0.0, "require_passport": True},
    },
    "hard_exclusions": {
        "st": True, "delisted": True, "beneish_high": True, "fake_signal_block": True,
        "event_preloss": True, "event_reduction": True, "event_lockup": True,
        "event_window_days": 20,
        "min_ipo_years": 2, "min_amount20_yi": 0.3,
        "pledge_ratio_max": 0.0, "audit_nonstandard": False,
    },
    "construction": {
        "max_weight": 0.10, "industry_cap": 0.30, "turnover_budget": 0.60,
        "reallocate_unused": True, "max_reallocate": 1.0, "max_candidates": 20,
    },
}

_CFG_CACHE = {"key": None, "cfg": None}


def _deep_merge(base: dict, override: dict) -> dict:
    """递归合并：override 覆盖 base；dict 逐键合并，其他类型整体替换。"""
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _config_path(path=None) -> Path:
    # ★运维/测试逃生阀：DSQ_SELECTION_CONFIG 可指向另一份配置（不改生产文件）
    envp = os.environ.get("DSQ_SELECTION_CONFIG")
    if path is None and envp:
        return Path(envp)
    if path is not None:
        return Path(path)
    p = BASE / "config" / "selection_protocol.yaml"
    if not p.exists():
        p = p.with_name(p.name + ".example")
    return p


def load_config(path=None, force: bool = False) -> dict:
    """读配置 → dict（DEFAULT 兜底）。

    * 缺失/损坏 ⇒ 返回 DEFAULT，不崩；
    * 按 (路径, mtime_ns) 缓存，避免 daily_signal 一次生成里重复读盘。
    """
    p = _config_path(path)
    try:
        mtime = p.stat().st_mtime_ns
    except OSError:
        mtime = 0
    key = (str(p), mtime)
    if not force and _CFG_CACHE["key"] == key and _CFG_CACHE["cfg"] is not None:
        return copy.deepcopy(_CFG_CACHE["cfg"])
    raw = {}
    if mtime:
        try:
            import yaml
            raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            if not isinstance(raw, dict):
                raw = {}
        except Exception:
            raw = {}
    cfg = _deep_merge(DEFAULT, raw)
    _CFG_CACHE.update({"key": key, "cfg": cfg})
    return copy.deepcopy(cfg)


# ============================================================
# 1) Regime 政策
# ============================================================
def regime_policy(cash, cfg: dict | None = None) -> dict:
    """现金比例 → (是否允许选股, 仓位比例, 档位, 理由)。

    * cash >= exit_at（默认 1.0）⇒ 停止新买；
    * half 档：allow_selection_in_half=True 时允许选股，position_scale = 1-cash；
    * 返回的 position_scale 是「可投资比例」，不是单票权重。
    """
    cfg = cfg or load_config()
    try:
        cash = float(cash or 0.0)
    except (TypeError, ValueError):
        cash = 0.0
    cash = max(0.0, min(1.0, cash))
    exit_at = float((cfg.get("regime") or {}).get("exit_at", 1.0) or 1.0)
    allow_half = bool((cfg.get("regime") or {}).get("allow_selection_in_half", True))
    if cash >= exit_at - 1e-9:
        return {"allow_select": False, "position_scale": 0.0, "level": "exit",
                "cash": round(cash, 4), "reason": "现金 100%：只减不加"}
    if cash > 0 and not allow_half:
        return {"allow_select": False, "position_scale": 0.0, "level": "half",
                "cash": round(cash, 4), "reason": "half 档且配置允许停选"}
    level = "full" if cash <= 1e-9 else "half"
    return {"allow_select": True, "position_scale": round(1.0 - cash, 4), "level": level,
            "cash": round(cash, 4),
            "reason": ("满仓：选股照跑" if level == "full"
                       else f"half 档：选股照跑，权重 ×{1.0 - cash:.0%}")}


# ============================================================
# 2) 持有缓冲（hold band）
# ============================================================
def _codes_of(seq) -> list[str]:
    out = []
    for x in seq or []:
        c = x.get("code") if isinstance(x, dict) else x
        if c:
            out.append(str(c))
    return out


def _days_between(a, b) -> int:
    try:
        da = datetime.strptime(str(a)[:10], "%Y-%m-%d")
        db = datetime.strptime(str(b)[:10], "%Y-%m-%d")
        return (db - da).days
    except Exception:
        return 10 ** 6


def hold_band_select(ranked, prev_hold=None, top_n: int = 20, band: int = 35,
                     min_hold_days: int = 0, entry_dates: dict | None = None,
                     date: str | None = None) -> list[str]:
    """TopN + 缓冲带选择。

    规则：
      1. 已持有且 rank<=band 的股票保留（按 rank 排序）；
      2. 不足 top_n 时，从 ranked 里按顺序补；
      3. 掉出 band 的已持有股票不保留（由调用方卖出）；
      4. min_hold_days>0 时，未满最短持有天数的已持有股票即使掉出 band 也暂留
         （默认 0=关闭；该参数未做组合层实证）。
    """
    ranked_codes = _codes_of(ranked)
    prev = _codes_of(prev_hold)
    top_n = max(1, int(top_n or 20))
    band = max(top_n, int(band or top_n))
    rank_map = {c: i + 1 for i, c in enumerate(ranked_codes)}
    keep: list[str] = []
    for c in sorted(prev, key=lambda x: rank_map.get(x, 10 ** 9)):
        if rank_map.get(c, 10 ** 9) <= band:
            keep.append(c)
    if min_hold_days and entry_dates and date:
        for c in prev:
            if c in keep:
                continue
            if _days_between(entry_dates.get(c), date) < int(min_hold_days):
                keep.append(c)
    # 去重 + 按 rank 排序 + 截断
    seen, ordered = set(), []
    for c in sorted(keep, key=lambda x: rank_map.get(x, 10 ** 9)):
        if c not in seen:
            seen.add(c)
            ordered.append(c)
    keep = ordered[:top_n]
    for c in ranked_codes:
        if len(keep) >= top_n:
            break
        if c not in keep:
            keep.append(c)
    return keep


def hold_band_detail(ranked, prev_hold=None, top_n: int = 20, band: int = 35) -> dict:
    """缓冲带的可解释明细：保留/新进/掉出（供日志与测试）。"""
    ranked_codes = _codes_of(ranked)
    prev = _codes_of(prev_hold)
    rank_map = {c: i + 1 for i, c in enumerate(ranked_codes)}
    selected = set(hold_band_select(ranked_codes, prev, top_n, band))
    return {
        "selected": [c for c in ranked_codes if c in selected],
        "kept": [c for c in prev if c in selected],
        "added": [c for c in ranked_codes if c in selected and c not in prev],
        "dropped": [c for c in prev if c not in selected],
        "rank_of": {c: rank_map.get(c) for c in prev},
    }


# ============================================================
# 3) 通道预算
# ============================================================
_SRC_CHANNEL = {
    "pitch_long": "c3_pitch",
    "tech_short": "c3_pitch",
    "machine_pool": "c1_orthogonal",
    "sample": "c0_turn_low",
    "turn_low": "c0_turn_low",
}


def channel_of_source(src) -> str:
    """候选来源 → 通道 key（未知来源归 c1，避免预算表漏项）。"""
    return _SRC_CHANNEL.get(str(src or "").strip(), "c1_orthogonal")


def channel_budgets(cfg: dict | None = None, present=None) -> dict:
    """解析各通道资金上限（0..1）。

    * 只统计 enabled 的通道；
    * present 给定时，缺席通道的预算按比例重分配给在场通道（`reallocate_unused`）；
    * 总和 >1 时归一化；返回四舍五入到 4 位。
    """
    cfg = cfg or load_config()
    ch = cfg.get("channels") or {}
    enabled = {k: float((v or {}).get("budget", 0.0) or 0.0)
               for k, v in ch.items() if (v or {}).get("enabled", True)}
    if present is None:
        return {k: round(v, 4) for k, v in enabled.items()}
    pres = [k for k in present if k in enabled]
    if not pres:
        return {k: 0.0 for k in enabled}
    out = {k: enabled[k] for k in pres}
    cons = (cfg.get("construction") or {})
    if cons.get("reallocate_unused", True):
        absent = sum(v for k, v in enabled.items() if k not in pres)
        if absent > 0:
            cap = float(cons.get("max_reallocate", 1.0) or 0.0)
            add = min(absent, max(0.0, cap))
            base = sum(out.values())
            if base > 0:
                for k in out:
                    out[k] += add * out[k] / base
    total = sum(out.values())
    if total > 1.0:
        out = {k: v / total for k, v in out.items()}
    return {k: round(v, 4) for k, v in out.items()}


# ============================================================
# 4) 硬排除
# ============================================================
def _code6(code) -> str:
    s = str(code or "").strip().upper()
    for pre in ("SH.", "SZ.", "BJ."):
        if s.startswith(pre):
            s = s[3:]
    return s.split(".")[0].zfill(6) if s else ""


def _load_beneish_map() -> dict:
    """{6位code: {level,m_score}}（优先 pitch_v2.load_beneish，失败返回 {}）。"""
    try:
        from factors.opportunities.pitch_v2 import load_beneish
        return load_beneish() or {}
    except Exception:
        return {}


def _load_fake_map(codes: list[str], date: str | None) -> dict:
    """{code: {level, flags}}（只算传入的少量候选；失败返回 {}）。"""
    try:
        from risk.fake_signal_flags import compute_flags
        return compute_flags(list(codes), date=date) or {}
    except Exception:
        return {}


def _load_st_set() -> set:
    try:
        from data.cache import current_st_codes
        return set(current_st_codes() or set())
    except Exception:
        return set()


def _load_delisted_set() -> set:
    try:
        from strategy.equal_weight_timing import load_delisted
        return set(load_delisted() or set())
    except Exception:
        return set()


def apply_hard_exclusions(items, date: str | None = None, cfg: dict | None = None,
                          maps: dict | None = None) -> tuple[list, list]:
    """候选 → (保留, 排除[{code,reason,events?}])。

    只做否决：ST / 退市 / Beneish HIGH / 假信号 BLOCK / 事件（预亏/减持/解禁）。
    不做收益预测；不因某个映射缺失而整体失败（缺哪项跳过哪项）。
    """
    cfg = cfg or load_config()
    hx = cfg.get("hard_exclusions") or {}
    items = list(items or [])
    if not items:
        return [], []
    if maps is None:
        maps = {}
        codes = [str(x.get("code")) for x in items if isinstance(x, dict) and x.get("code")]
        if hx.get("beneish_high", True):
            maps["beneish"] = _load_beneish_map()
        if hx.get("fake_signal_block", True):
            maps["fake"] = _load_fake_map(codes, date)
        if hx.get("st", True):
            maps["st"] = _load_st_set()
        if hx.get("delisted", True):
            maps["delisted"] = _load_delisted_set()
        if any(hx.get(k, True) for k in ("event_preloss", "event_reduction", "event_lockup")):
            try:
                from strategy.event_exclusion import load_event_map
                maps["event"] = load_event_map(codes, date, cfg=cfg)
            except Exception:
                maps["event"] = {}
    kept, excluded = [], []
    for it in items:
        if not isinstance(it, dict):
            continue
        code = str(it.get("code") or "")
        c6 = _code6(code)
        reason = None
        events = []
        st = {str(x).upper() for x in (maps.get("st") or set())}
        if hx.get("st", True) and (code.upper() in st or c6 in st):
            reason = "ST"
        if reason is None and hx.get("delisted", True):
            dl = {str(x).upper() for x in (maps.get("delisted") or set())}
            if code.upper() in dl or c6 in dl:
                reason = "DELISTED"
        if reason is None and hx.get("beneish_high", True):
            b = (maps.get("beneish") or {}).get(c6) or \
                (maps.get("beneish") or {}).get(code)
            if isinstance(b, dict) and str(b.get("level") or "").upper() == "HIGH":
                reason = "BENEISH_HIGH"
        if reason is None and hx.get("fake_signal_block", True):
            f = (maps.get("fake") or {}).get(c6) or (maps.get("fake") or {}).get(code)
            if isinstance(f, dict) and str(f.get("level") or "").upper() == "BLOCK":
                reason = "FAKE_SIGNAL_BLOCK"
        if reason is None:
            ev = (maps.get("event") or {}).get(c6) or (maps.get("event") or {}).get(code) or []
            types = {x.get("type") for x in ev if isinstance(x, dict)}
            for typ in ("preloss", "reduction", "lockup"):
                if typ in types:
                    reason = "EVENT_" + typ.upper()
                    events = ev[:3]
                    break
        if reason:
            row = {"code": code, "reason": reason}
            if events:
                row["events"] = events
            excluded.append(row)
        else:
            kept.append(it)
    return kept, excluded


# ============================================================
# 5) C0 turn_low 参考候选（只读 daily_scores，不改变买入清单）
# ============================================================
def load_turn_low_candidates(top_n: int = 20, date: str | None = None) -> list[dict]:
    """读最新 `data/factorpool/output/daily_scores/daily_*.csv` → 低换手 topN。

    返回 [{code, rank, score, src:"turn_low"}]；无文件/无列 → []（不伪造）。
    `rank`/`score` 均为 turnover_rank（越大=换手越低）。
    """
    try:
        import glob
        import os
        import pandas as pd
        pat = str(BASE / "data" / "factorpool" / "output" / "daily_scores" / "daily_*.csv")
        fs = sorted(glob.glob(pat), key=os.path.getmtime)
        if date:
            want = str(date).replace("-", "")[:8]
            fs = [f for f in fs if os.path.basename(f).startswith(f"daily_{want}")] or fs
        if not fs:
            return []
        d = pd.read_csv(fs[-1])
        tr = [c for c in d.columns if "turnover_rank" in str(c).lower()]
        if not tr:
            return []
        col = tr[0]
        top = d.nlargest(int(top_n), col)[["code", col]].dropna(subset=[col])
        return [{"code": str(r["code"]), "rank": float(r[col]), "score": float(r[col]),
                 "src": "turn_low"} for _, r in top.iterrows()]
    except Exception:
        return []


# ============================================================
# CLI
# ============================================================
def _selftest() -> int:
    cfg = load_config()
    print("== DSH-Select 2.0 选择协议自检 ==")
    print(f"配置 mode={cfg.get('mode')} enabled={cfg.get('enabled')}")
    for cash in (0.0, 0.5, 1.0):
        p = regime_policy(cash, cfg)
        print(f"  cash={cash:.1f} -> allow={p['allow_select']} scale={p['position_scale']} "
              f"level={p['level']} ({p['reason']})")
    ranked = [f"{i:06d}.SZ" for i in range(1, 61)]
    prev = ranked[25:35] + ["999999.SZ"]
    print("  缓冲示例：prev 10 只（含 1 只掉出 Top60）→",
          hold_band_select(ranked, prev, top_n=20, band=35))
    print("  通道预算（C1+C3 在场）：",
          json.dumps(channel_budgets(cfg, ["c1_orthogonal", "c3_pitch"]), ensure_ascii=False))
    print("  C0 参考候选：", len(load_turn_low_candidates(20)), "只")
    return 0


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser(description="DSH-Select 2.0 选择协议")
    ap.add_argument("--json", action="store_true", help="输出配置 JSON")
    ap.add_argument("--selftest", action="store_true", help="自检")
    args = ap.parse_args()
    if args.json:
        print(json.dumps(load_config(), ensure_ascii=False, indent=1))
        return 0
    return _selftest()


if __name__ == "__main__":
    sys.exit(main())
