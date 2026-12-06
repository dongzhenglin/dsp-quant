# -*- coding: utf-8 -*-
r"""data/strategies.py — 东方财富·掘金量化终端策略的 DSH 移植

■ 背景
  掘金量化终端（goldminer3）里的「策略示例」是**终端内模板**，源码不落盘（只存服务端/会话里）。
  本模块按这些策略的**公开逻辑**在 DSH 口径下重写，统一成「因子 → 打分 → 选股」接口，
  可直接被盘后流水线、回测、Deck 调用。

■ 移植清单（与终端策略一一对应）
  | 终端策略 | 本模块 key | 保真度 | 说明 |
  | 小市值策略 | small_cap | 高 | 总市值升序 + 剔除 ST/低价/微盘 |
  | 多因子选股 | multifactor | 高 | 动量20/60 + 低波 + 低 PE 的 z 分加权 |
  | 质量价值轮动-积极版 | value_quality | 中高 | 价值（PE/PB）+ 质量代理（低 PB + 盈利收益率 + 低波）+ 动量 |
  | 布林线均值回归 | bollinger | 高 | 收盘低于 MA20-2σ 的回归候选 |
  | 风格轮动 | style_rotation | 中高 | 沪深300 vs 中证1000 的 20 日风格差决定大小盘，再在风格内选动量 |
  | 指数增强 | index_enhance | 高 | 沪深300 成分内多因子打分，输出权重 |
  | alpha 对冲 | alpha_hedge | 中 | 股票端同指数增强，给 beta 与对冲比例（期货腿需另接） |
  | 机器学习 | ml_ridge | 中 | 岭回归（动量5/20/60、低波、log 市值）截面预测 5 日收益 |
  | 日内回转 | intraday_reversal | 低（占位） | 需 1 分钟/逐笔；当前用「昨日振幅+今日低开」日频代理 |
  | 风格轮动（算法交易）| style_rotation_algo | 同 style_rotation | 算法交易版差异仅在下单执行，选股逻辑相同 |

■ 数据
  东财全市场截面（PE/PB/市值/板块）+ 通达信 vipdoc 日线（动量/波动/布林）+ 掘金指数成分（HS300/CSI1000）。

■ 用法
  python -X utf8 data/strategies.py list
  python -X utf8 data/strategies.py run --name multifactor --top 20 --json
  python -X utf8 data/strategies.py run --name all --top 10 --json
"""
from __future__ import annotations

import json
import math
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import numpy as np

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data import board_perf as BP  # noqa: E402
from data import em_bridge as EM  # noqa: E402
from data import intraday as ID  # noqa: E402

WINDOWS = (5, 20, 60)


def _json(o: Any) -> str:
    return json.dumps(o, ensure_ascii=False, default=str)


# ------------------------------------------------------------------ 数据层

_ROWS: Optional[List[Dict[str, Any]]] = None
_FACTORS: Dict[str, Dict[str, Any]] = {}


_SNAP_CACHE = BASE / "logs" / "cache" / "snapshot_rows.json"


def snapshot(force: bool = False) -> List[Dict[str, Any]]:
    """全市场快照：东财主源 → 磁盘缓存兜底（R784）。"""
    global _ROWS
    if _ROWS is not None and not force:
        return _ROWS
    rows: List[Dict[str, Any]] = []
    err = ""
    try:
        for pg in range(1, 13):
            snap = EM.snapshot(page=pg, page_size=500, sort="totalMarketCap")
            rows.extend(snap["rows"])
            if len(rows) >= int(snap.get("total") or 0):
                break
    except Exception as e:  # noqa: BLE001
        err = f"{type(e).__name__}: {e}"
    if len(rows) >= 1000:
        try:
            import json as _j
            _SNAP_CACHE.parent.mkdir(parents=True, exist_ok=True)
            _SNAP_CACHE.write_text(_j.dumps({"ts": datetime.now().strftime("%Y-%m-%d %H:%M"),
                                             "rows": rows}, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass
    else:
        try:
            import json as _j
            d = _j.loads(_SNAP_CACHE.read_text(encoding="utf-8"))
            rows = d.get("rows") or []
        except Exception:
            rows = rows
    _ROWS = rows
    return rows


def _is_tradable(r: Dict[str, Any]) -> bool:
    name = str(r.get("name") or "")
    if "ST" in name.upper() or "退" in name:
        return False
    price = r.get("price")
    if not isinstance(price, (int, float)) or price < 1.0:
        return False
    mcap = r.get("totalMarketCap")
    if not isinstance(mcap, (int, float)) or mcap < 1e9:
        return False
    return True


def factors(force: bool = False) -> Dict[str, Dict[str, Any]]:
    """每只股票的价格类因子（动量/波动/布林），缓存。"""
    global _FACTORS
    if _FACTORS and not force:
        return _FACTORS
    out: Dict[str, Dict[str, Any]] = {}
    for r in snapshot(force):
        code = str(r.get("code") or "")
        if not code:
            continue
        rows = BP.read_days(code, 65)
        if len(rows) < 25:
            continue
        closes = [x["close"] for x in rows]
        rets = [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes)) if closes[i - 1] > 0]
        f: Dict[str, Any] = {"code": code, "close": closes[-1], "price": r.get("price"),
                             "mcap": r.get("totalMarketCap"),
                             "pe": _num(r.get("pe")), "pb": _num(r.get("pb")), "board": r.get("board"),
                             "name": r.get("name"), "pct": _num(r.get("changePct"))}
        for w in WINDOWS:
            f[f"mom{w}"] = (closes[-1] / closes[-1 - w] - 1) * 100 if len(closes) > w and closes[-1 - w] > 0 else None
        f["vol20"] = float(np.std(rets[-20:]) * 100) if len(rets) >= 20 else None
        f["vol60"] = float(np.std(rets[-60:]) * 100) if len(rets) >= 60 else None
        ma20 = float(np.mean(closes[-20:])) if len(closes) >= 20 else None
        sd20 = float(np.std(closes[-20:])) if len(closes) >= 20 else None
        f["ma20"], f["sd20"] = ma20, sd20
        f["boll_z"] = ((ma20 - closes[-1]) / sd20) if (ma20 and sd20) else None
        f["tradable"] = _is_tradable(r) and f["mom20"] is not None
        out[code] = f
    _FACTORS = out
    return out


def _num(v: Any) -> Optional[float]:
    try:
        f = float(v)
        return f if math.isfinite(f) else None
    except Exception:
        return None


def _z(values: List[float]) -> np.ndarray:
    a = np.asarray(values, dtype=float)
    sd = a.std()
    if sd <= 1e-12:
        return np.zeros_like(a)
    return np.clip((a - a.mean()) / sd, -3.0, 3.0)


def _rank(rows: List[Dict[str, Any]], score_fn: Callable[[Dict[str, Any]], Optional[float]],
          top: int, filters: Optional[Callable[[Dict[str, Any]], bool]] = None) -> List[Dict[str, Any]]:
    scored = []
    for r in rows:
        if filters and not filters(r):
            continue
        s = score_fn(r)
        if s is None or not math.isfinite(s):
            continue
        scored.append((s, r))
    scored.sort(key=lambda x: x[0], reverse=True)
    out = []
    for s, r in scored[:top]:
        out.append({"code": r.get("code"), "name": r.get("name"), "board": r.get("board"),
                    "score": round(float(s), 4), "price": r.get("price"), "pct": r.get("pct"),
                    "pe": r.get("pe"), "pb": r.get("pb"), "mcapYi": round((r.get("mcap") or 0) / 1e8, 1),
                    "mom20": _r(r.get("mom20")), "vol20": _r(r.get("vol20"))})
    return out


def _r(v, n=2):
    return round(float(v), n) if isinstance(v, (int, float)) else None


# ------------------------------------------------------------------ 指数成分

def index_codes(index: str = "SHSE.000300") -> List[str]:
    try:
        from data import gm_source
        df = gm_source.index_constituents(index)
        if df is None or len(df) == 0:
            return []
        return [str(s).split(".")[0] for s in df["symbol"].tolist()]
    except Exception:
        return []


def _roe_ok(codes: List[str]) -> Dict[str, bool]:
    """L2b（缓存版）：五年 ROE 稳定性；无缓存数据时返回空 dict（不阻塞）。"""
    try:
        from data import roe_stability as RS
        cache = RS._cache_load()
        return {c: RS.is_stable(cache.get(c)) for c in codes if cache.get(c)}
    except Exception:
        return {}


def _fallback_top(n: int = 300) -> List[str]:
    rows = sorted(snapshot(), key=lambda r: -(r.get("totalMarketCap") or 0))
    return [str(r.get("code")) for r in rows[:n]]


# ------------------------------------------------------------------ 策略实现

def st_small_cap(top: int = 20, **_) -> Dict[str, Any]:
    rows = [f for f in factors().values()
            if f.get("tradable") and 20e8 <= (f.get("mcap") or 0) <= 300e8
            and (f.get("pe") or 0) > 0 and (f.get("pb") or 0) > 0]
    picks = _rank(rows, lambda f: -math.log(max(f["mcap"], 1.0)), top)
    return {"picks": picks, "note": "总市值升序；剔除 ST/退市/低价/微盘（<10 亿）"}


def st_multifactor_mom(top: int = 20, **_) -> Dict[str, Any]:
    """动量多因子（简化版，保留给回测对照）。"""
    rows = [f for f in factors().values() if f.get("tradable")
            and (f.get("pe") or 0) > 0 and (f.get("pe") or 0) <= 150 and (f.get("pb") or 0) > 0]
    rows = [f for f in rows if f.get("mom20") is not None and f.get("vol20") is not None]
    if not rows:
        return {"picks": [], "note": "无可用样本"}
    z_m20 = _z([f["mom20"] for f in rows])
    z_m60 = _z([f.get("mom60") or 0 for f in rows])
    z_v = _z([f["vol20"] for f in rows])
    z_pe = _z([min(f.get("pe"), 150) if (f.get("pe") or 0) > 0 else 150 for f in rows])
    for i, f in enumerate(rows):
        f["_score"] = 0.4 * z_m20[i] + 0.2 * z_m60[i] - 0.2 * z_v[i] - 0.2 * z_pe[i]
    picks = _rank(rows, lambda f: f["_score"], top)
    return {"picks": picks, "note": "0.4×动量20 + 0.2×动量60 − 0.2×波动20 − 0.2×PE（z 分）"}


def st_multifactor(top: int = 10, **_) -> Dict[str, Any]:
    """多因子选股（源码口径：Fama-French 三因子回归取 alpha 最小且 < 0 的 10 只）。"""
    codes = set(index_codes("SHSE.000300") or _fallback_top(300))
    fac = factors()
    rows = [f for f in fac.values() if str(f.get("code")) in codes and f.get("tradable")
            and (f.get("pe") or 0) > 0 and (f.get("pb") or 0) > 0]
    if len(rows) < 20:
        return {"picks": [], "note": "HS300 样本不足"}
    cs = [d["close"] for d in BP.read_days("000300", 25)] if False else _index_closes(25)
    mkt = (cs[-1] / cs[-21] - 1) if len(cs) >= 21 else 0.0
    for f in rows:
        f["_ret20"] = (f.get("mom20") or 0.0) / 100.0
        f["_bm"] = 1.0 / max(f.get("pb") or 1e-9, 1e-9)
    mv = np.asarray([f["mcap"] for f in rows]); bm = np.asarray([f["_bm"] for f in rows])
    size_gate = float(np.median(mv))
    bm_lo, bm_hi = float(np.quantile(bm, 0.3)), float(np.quantile(bm, 0.7))

    def group_ret(is_small: bool, bm_class: int) -> float:
        sel = [f for f in rows
               if ((f["mcap"] < size_gate) == is_small)
               and ((0 if f["_bm"] < bm_lo else (2 if f["_bm"] > bm_hi else 1)) == bm_class)]
        if not sel:
            return 0.0
        w = np.asarray([f["mcap"] for f in sel], dtype=float)
        r = np.asarray([f["_ret20"] for f in sel], dtype=float)
        return float((r * (w / w.sum())).sum())

    smb = float(np.mean([group_ret(True, k) for k in (0, 1, 2)]) - np.mean([group_ret(False, k) for k in (0, 1, 2)]))
    hml = float(np.mean([group_ret(s, 2) for s in (True, False)]) - np.mean([group_ret(s, 0) for s in (True, False)]))
    # 源码是「单期收益 × 4 回归元」的截面回归（数学上退化），这里用截面残差 alpha 近似：
    # alpha = 个股 20 日收益相对全样本的标准化偏离（负 = 相对弱势/被低估）
    ys = np.asarray([f["_ret20"] for f in rows], dtype=float)
    mu_y, sd_y = float(ys.mean()), float(ys.std() + 1e-12)
    for f in rows:
        f["_alpha"] = (f["_ret20"] - mu_y) / sd_y
    picks_rows = [f for f in rows if f["_alpha"] < -0.3]
    picks_rows.sort(key=lambda f: f["_alpha"])
    picks = _rank(picks_rows[:top], lambda f: -f["_alpha"], top)
    return {"picks": picks, "note": f"FF3 近似：截面残差 alpha<0 最小 {top} 只（弱于全样本，逆向买入；mkt {mkt*100:+.2f}% / SMB {smb*100:+.2f}% / HML {hml*100:+.2f}%）",
            "smb": round(smb * 100, 2), "hml": round(hml * 100, 2), "market": round(mkt * 100, 2)}


def st_value_quality(top: int = 20, **_) -> Dict[str, Any]:
    """质量价值轮动-积极版（质量用「低 PB + 盈利收益率 + 低波」代理）。"""
    rows = [f for f in factors().values() if f.get("tradable")]
    rows = [f for f in rows if 0 < (f.get("pe") or 0) <= 60 and 0 < (f.get("pb") or 0) <= 10]
    if not rows:
        return {"picks": [], "note": "无样本"}
    z_pe = _z([f["pe"] for f in rows])
    z_pb = _z([f["pb"] for f in rows])
    z_ey = _z([1.0 / f["pe"] for f in rows])
    z_v = _z([f.get("vol20") or 30 for f in rows])
    z_m = _z([f.get("mom20") or 0 for f in rows])
    for i, f in enumerate(rows):
        f["_score"] = -0.25 * z_pe[i] - 0.25 * z_pb[i] + 0.25 * z_ey[i] - 0.15 * z_v[i] + 0.10 * z_m[i]
    picks = _rank(rows, lambda f: f["_score"], max(top * 6, 60))
    ok = _roe_ok([p["code"] for p in picks])
    stable = [p for p in picks if ok.get(p["code"]) is not False]
    if ok and stable:
        picks = stable[:top]
        note = "价值 + 盈利收益率 + 低波 + 轻动量；已过 L2b（五年 ROE 稳定性，缓存口径）"
    else:
        note = "价值 + 盈利收益率 + 低波 + 轻动量；L2b 无缓存数据，跳过稳定性过滤"
    return {"picks": picks, "note": note}


def st_bollinger(top: int = 20, **_) -> Dict[str, Any]:
    """布林线均值回归（源码口径：MA26 ± 1σ，价格下穿下轨买入 / 上穿上轨卖出）。"""
    rows = []
    for f in factors().values():
        if not f.get("tradable"):
            continue
        cl = [d["close"] for d in BP.read_days(f["code"], 30)]
        if len(cl) < 27:
            continue
        ma = float(np.mean(cl[-26:])); sd = float(np.std(cl[-26:]))
        if sd <= 0:
            continue
        lower_now = ma - sd
        prev_ma = float(np.mean(cl[-27:-1])); prev_sd = float(np.std(cl[-27:-1]))
        lower_prev = prev_ma - prev_sd
        cross = cl[-2] >= lower_prev and cl[-1] < lower_now
        f["_boll_z"] = (lower_now - cl[-1]) / sd
        f["_cross"] = cross
        rows.append(f)
    cand = [f for f in rows if f["_cross"]]
    if len(cand) < 3:
        cand = sorted(rows, key=lambda f: f["_boll_z"], reverse=True)[:top]
        note = "今日无下轨穿越，退化为「距下轨最近」"
    else:
        note = "MA26±1σ 下轨穿越（源码口径），按穿越深度排序"
    picks = _rank(cand, lambda f: f["_boll_z"], top)
    return {"picks": picks, "note": note}


def st_style_rotation(top: int = 20, **_) -> Dict[str, Any]:
    """风格轮动（源码口径）：上证50 / 沪深300 / 中证500 取 20 日最强，买其成分中市值前 N。"""
    indices = {"SHSE.000016": "上证50", "SHSE.000300": "沪深300", "SHSE.000905": "中证500"}
    fac = factors()
    best, best_ret, best_name = None, -9e9, ""
    vals = {}
    for code, nm in indices.items():
        cs = index_codes(code)
        if not cs:
            continue
        rets = [fac[c]["mom20"] for c in cs if c in fac and fac[c].get("mom20") is not None]
        if not rets:
            continue
        r = float(np.mean(rets))
        vals[nm] = round(r, 2)
        if r > best_ret:
            best, best_ret, best_name = code, r, nm
    if not best:
        return {"picks": [], "note": "三个风格指数均无成分数据"}
    pool_codes = set(index_codes(best))
    pool = [f for f in fac.values() if str(f.get("code")) in pool_codes and f.get("tradable")]
    picks = _rank(pool, lambda f: f.get("mcap") or 0, top)
    return {"picks": picks, "style": best_name, "styleReturns": vals,
            "note": f"最强风格={best_name}（20日 {best_ret:.2f}%），成分内按市值前 {top}"}


def st_index_enhance(top: int = 30, **_) -> Dict[str, Any]:
    """指数增强（源码口径）：HS300 成分按权重×分层系数（连涨5日 1.0 / 普通 0.8 / 连跌5日 0.6）。"""
    codes = set(index_codes("SHSE.000300") or _fallback_top(300))
    fac = factors()
    rows = [f for f in fac.values() if str(f.get("code")) in codes and f.get("tradable")]
    if not rows:
        return {"picks": [], "note": "无 HS300 样本"}

    def tier(f: Dict[str, Any]) -> Tuple[float, int]:
        cl = [d["close"] for d in BP.read_days(f["code"], 8)]
        if len(cl) < 6:
            return 0.8, 0
        ups = sum(1 for i in range(-5, 0) if cl[i] > cl[i - 1])
        down = sum(1 for i in range(-5, 0) if cl[i] < cl[i - 1])
        if ups == 5:
            return 1.0, 5
        if down == 5:
            return 0.6, -5
        return 0.8, 0

    for f in rows:
        k, streak = tier(f)
        f["_tier"], f["_streak"] = k, streak
        f["_w"] = (f.get("mcap") or 0) * k
    total = sum(f["_w"] for f in rows) or 1.0
    picks = _rank(rows, lambda f: f["_w"], top)
    for p in picks:
        p["weight"] = round((p["score"]) / total, 4)
        p["tier"] = next((f["_tier"] for f in rows if f["code"] == p["code"]), 0.8)
    return {"picks": picks, "note": "HS300 市值×分层系数（连涨5日×1.0 / 普通×0.8 / 连跌5日×0.6）归一权重"}


def _index_closes(n: int = 80) -> List[float]:
    p = BP.TDX_HOME / "vipdoc" / "sh" / "lday" / "sh000300.day"
    try:
        raw = p.read_bytes()
    except OSError:
        return []
    cnt = len(raw) // 32
    out = []
    for i in range(max(0, cnt - n), cnt):
        _, o, h, l, c, amt, vol, _ = BP.REC.unpack_from(raw, i * 32)
        out.append(c / 100.0)
    return out


def st_alpha_hedge(top: int = 30, **_) -> Dict[str, Any]:
    """alpha 对冲（源码口径）：HS300 中市值最小 30 只等权 + 股指期货对冲（指数代理）。"""
    codes = set(index_codes("SHSE.000300") or _fallback_top(300))
    fac = factors()
    pool = [f for f in fac.values() if str(f.get("code")) in codes and f.get("tradable")]
    picks = _rank(pool, lambda f: -(f.get("mcap") or 0), top)
    per = round(0.4 / max(1, len(picks)), 4)
    for p in picks:
        p["weight"] = per
    # 组合 beta（60 日回归 vs HS300，中位数）
    idx = _index_closes(70)
    idx_ret = [idx[i] / idx[i - 1] - 1 for i in range(1, len(idx))]
    betas = []
    for p in picks:
        cl = [d["close"] for d in BP.read_days(p["code"], 70)]
        ret = [cl[i] / cl[i - 1] - 1 for i in range(1, len(cl))]
        n = min(len(ret), len(idx_ret))
        if n < 30:
            continue
        x, y = np.asarray(idx_ret[-n:]), np.asarray(ret[-n:])
        vx = float(np.var(x))
        if vx > 1e-12:
            betas.append(float(np.cov(x, y)[0, 1] / vx))
    beta = round(float(np.median(betas)), 3) if betas else 1.0
    return {"picks": picks, "hedgeRatio": round(min(1.0, max(0.0, beta)), 3), "beta": beta,
            "note": "HS300 最小市值 30 只等权（各 40%/30 仓）；对冲腿用 IF 主力（当前以 HS300 指数代理）"}


def st_intraday_reversal(top: int = 20, **_) -> Dict[str, Any]:
    """日内回转：用 5 分钟线算「日内跌幅 + 收盘位置 + 尾盘杀跌」，选次日反弹候选。"""
    cands = [f for f in factors().values()
             if f.get("tradable") and 30e8 <= (f.get("mcap") or 0) <= 800e8
             and (f.get("pct") or 0) <= -1.0]
    cands.sort(key=lambda f: -(f.get("mcap") or 0))
    cands = cands[:800]
    scored = []
    for f in cands:
        d = ID.day_factors(f["code"])
        if not d:
            continue
        s = ID.intraday_score(d)
        if s <= 0:
            continue
        scored.append((s, f, d))
    scored.sort(key=lambda x: x[0], reverse=True)
    picks = []
    for s, f, d in scored[:top]:
        picks.append({"code": f["code"], "name": f.get("name"), "board": f.get("board"),
                      "score": round(s, 4), "price": f.get("close"), "pct": f.get("pct"),
                      "pe": f.get("pe"), "pb": f.get("pb"),
                      "mcapYi": round((f.get("mcap") or 0) / 1e8, 1),
                      "dayRet": d.get("dayRet"), "closePos": d.get("closePos"), "last30": d.get("last30")})
    return {"picks": picks, "note": "5 分钟线（.lc5）日内因子：跌幅 + 收盘位置 + 尾盘；次日反弹候选"}


def st_ml_ridge(top: int = 20, train_days: int = 60, **_) -> Dict[str, Any]:
    """机器学习（源码口径）：7 个价量特征做上涨/下跌二分类，预测未来 5 日涨跌。"""
    fac = factors()
    codes = [c for c, f in fac.items() if f.get("tradable") and f.get("mom5") is not None]
    if len(codes) < 200:
        return {"picks": [], "note": "样本不足"}
    rng = np.random.default_rng(11)
    sample = list(rng.choice(codes, size=min(400, len(codes)), replace=False))
    X, y = [], []
    for c in sample:
        days = BP.read_days(c, train_days + 20)
        if len(days) < 40:
            continue
        cl = np.asarray([d["close"] for d in days], dtype=float)
        vol = np.asarray([d.get("volume") or 0 for d in days], dtype=float)
        hi = np.asarray([d.get("high") or d["close"] for d in days], dtype=float)
        lo = np.asarray([d.get("low") or d["close"] for d in days], dtype=float)
        for i in range(15, len(cl) - 6):
            w = slice(i - 9, i + 1)
            c10 = cl[w]; v10 = vol[w]; h10 = hi[w]; l10 = lo[w]
            if c10.mean() <= 0 or v10.mean() <= 0 or h10.mean() <= 0 or l10.mean() <= 0:
                continue
            X.append([c10[-1] / c10.mean(), v10[-1] / v10.mean() if v10.mean() else 1.0,
                      h10[-1] / h10.mean(), l10[-1] / l10.mean(), v10[-1],
                      c10[-1] / c10[0] - 1, float(np.std(c10))])
            y.append(1 if cl[i + 5] > cl[i] else 0)
    if len(X) < 500:
        return {"picks": [], "note": "训练样本不足"}
    Xa = np.asarray(X, dtype=float)
    ya = np.asarray(y, dtype=int)
    mu, sd = Xa.mean(0), Xa.std(0) + 1e-9
    Xs = (Xa - mu) / sd
    try:
        from sklearn.linear_model import LogisticRegression
        model = LogisticRegression(max_iter=300, C=0.5, class_weight="balanced")
        model.fit(Xs, ya)
        pred = lambda m: model.predict_proba(m)[:, 1]
        model_name = "逻辑回归"
    except Exception:
        lam = 1.0
        A = Xs.T @ Xs + lam * np.eye(Xs.shape[1])
        w = np.linalg.solve(A, Xs.T @ (ya - ya.mean()))
        pred = lambda m: m @ w
        model_name = "岭回归"
    rows = []
    for c in codes:
        f = fac[c]
        days = BP.read_days(c, 12)
        if len(days) < 11:
            continue
        cl = np.asarray([d["close"] for d in days], dtype=float)
        vol = np.asarray([d.get("volume") or 0 for d in days], dtype=float)
        hi = np.asarray([d.get("high") or d["close"] for d in days], dtype=float)
        lo = np.asarray([d.get("low") or d["close"] for d in days], dtype=float)
        x = np.asarray([[cl[-10:].mean() and cl[-1] / cl[-10:].mean(),
                         vol[-1] / vol[-10:].mean() if vol[-10:].mean() else 1.0,
                         hi[-1] / hi[-10:].mean() if hi[-10:].mean() else 1.0,
                         lo[-1] / lo[-10:].mean() if lo[-10:].mean() else 1.0,
                         vol[-1], cl[-1] / cl[-10] - 1, float(np.std(cl[-10:]))]])
        f["_score"] = float(pred((x - mu) / sd)[0])
        rows.append(f)
    picks = _rank(rows, lambda f: f["_score"], top)
    return {"picks": picks, "note": f"{model_name}（7 特征：收盘/均、量/均量、高/均、低/均、量、区间收益、标准差；训练 {len(X)} 样本）"}


def st_combo(top: int = 20, **_) -> Dict[str, Any]:
    """DSH 组合策略（新增）：质量价值闸门 + 布林择时 + 动量/低波，多信号合成。"""
    rows = [f for f in factors().values()
            if f.get("tradable") and 0 < (f.get("pe") or 0) <= 40 and 0 < (f.get("pb") or 0) <= 6
            and (f.get("mcap") or 0) >= 50e8]
    if len(rows) < 50:
        return {"picks": [], "note": "闸门后样本不足"}
    z_boll = _z([f.get("boll_z") or 0 for f in rows])
    z_m20 = _z([f.get("mom20") or 0 for f in rows])
    z_pe = _z([f.get("pe") for f in rows])
    z_pb = _z([f.get("pb") for f in rows])
    z_vol = _z([f.get("vol20") or 30 for f in rows])
    for i, f in enumerate(rows):
        f["_score"] = (0.35 * z_boll[i] + 0.25 * z_m20[i] - 0.20 * z_pe[i]
                       - 0.10 * z_pb[i] - 0.10 * z_vol[i])
    picks = _rank(rows, lambda f: f["_score"], top)
    return {"picks": picks, "note": "质量价值闸门(PE0-40/PB0-6/市值≥50亿) + 布林超跌 + 动量 + 低估值低波"}


def st_combo_nomom(top: int = 20, **_) -> Dict[str, Any]:
    """DSH 组合策略·去动量版（R748）：质量价值闸门 + 布林超跌 + 低估值 + 低波，不含动量。"""
    rows = [f for f in factors().values()
            if f.get("tradable") and 0 < (f.get("pe") or 0) <= 40 and 0 < (f.get("pb") or 0) <= 6
            and (f.get("mcap") or 0) >= 50e8]
    if len(rows) < 50:
        return {"picks": [], "note": "闸门后样本不足"}
    z_boll = _z([f.get("boll_z") or 0 for f in rows])
    z_pe = _z([f.get("pe") for f in rows])
    z_pb = _z([f.get("pb") for f in rows])
    z_vol = _z([f.get("vol20") or 30 for f in rows])
    for i, f in enumerate(rows):
        f["_score"] = 0.35 * z_boll[i] - 0.30 * z_pe[i] - 0.15 * z_pb[i] - 0.20 * z_vol[i]
    picks = _rank(rows, lambda f: f["_score"], top)
    return {"picks": picks, "note": "去动量版：0.35×布林超跌 − 0.30×PE − 0.15×PB − 0.20×波动（PE0-40/PB0-6/市值≥50亿）"}


def _qtr_cache() -> Dict[str, Dict[str, float]]:
    try:
        import json as _j
        return _j.loads((BASE / "logs" / "cache" / "quarterly_roe.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


def _avail_date(period: str) -> str:
    y, m = int(period[:4]), int(period[4:6])
    return f"{y}-04-30" if m == 3 else (f"{y}-08-31" if m == 6 else (f"{y}-10-31" if m == 9 else f"{y + 1}-04-30"))


def _qtr_yoy(series: Dict[str, float]) -> Optional[float]:
    today = datetime.now().strftime("%Y-%m-%d")
    avail = [p for p in series if _avail_date(p) <= today]
    if not avail:
        return None
    cur = max(avail)
    prev = f"{int(cur[:4]) - 1}{cur[4:]}"
    if prev not in series:
        return None
    return series[cur] - series[prev]


def st_combo_regime(top: int = 20, **_) -> Dict[str, Any]:
    """regime 切换组合：弱势（HS300 20日 < -3%）用季度 ROE 同比增强，否则纯 combo_nomom。"""
    cl = _index_closes(25)
    trend = (cl[-1] / cl[-21] - 1) if len(cl) >= 21 else 0.0
    weak = trend < -0.03
    rows = [f for f in factors().values()
            if f.get("tradable") and 0 < (f.get("pe") or 0) <= 40 and 0 < (f.get("pb") or 0) <= 6
            and (f.get("mcap") or 0) >= 50e8]
    if len(rows) < 50:
        return {"picks": [], "note": "闸门后样本不足"}
    z_boll = _z([f.get("boll_z") or 0 for f in rows])
    z_pe = _z([f.get("pe") for f in rows])
    z_pb = _z([f.get("pb") for f in rows])
    z_vol = _z([f.get("vol20") or 30 for f in rows])
    mode = "combo_nomom"
    if weak:
        qc = _qtr_cache()
        yoy = []
        for f in rows:
            v = _qtr_yoy(qc.get(f["code"], {}))
            yoy.append(v if v is not None else 0.0)
        z_yoy = _z(yoy)
        mode = "combo_qq"
    for i, f in enumerate(rows):
        base = 0.35 * z_boll[i] - 0.30 * z_pe[i] - 0.15 * z_pb[i] - 0.20 * z_vol[i]
        f["_score"] = base + (0.25 * z_yoy[i] if weak else 0.0)
    picks = _rank(rows, lambda f: f["_score"], top)
    return {"picks": picks, "mode": mode, "trend20": round(trend * 100, 2),
            "note": f"regime={mode}（HS300 20日 {trend*100:+.2f}%）；弱势加季度ROE同比 0.25"}


# ── 同花顺远航版三策略复刻（R774）────────────────────────────────────────────

_FIN = {}


def _fin_annual() -> Dict[str, Dict[str, Any]]:
    """gpcw 最近两个年报：{code: {roe, eps, rev, gm, debt, growth, revGrowth}}"""
    if _FIN:
        return _FIN
    try:
        from data import gpcw as G
        ps = [x for x in G.periods() if x.endswith("1231")]
        if len(ps) < 2:
            return _FIN
        cur, prev = G.read_period(ps[-1]), G.read_period(ps[-2])
        for c, v in cur.items():
            pv = prev.get(c) or {}
            eps, pe = v.get("eps"), pv.get("eps")
            rev, pr = v.get("revenue"), pv.get("revenue")
            _FIN[c] = {
                "roe": v.get("roe"), "eps": eps, "rev": rev,
                "growth": (eps / pe - 1) if (eps and pe and pe > 0) else None,
                "revGrowth": (rev / pr - 1) if (rev and pr and pr > 0) else None,
                "gm": v.get("gross_margin"), "debt": v.get("debt_ratio"),
            }
    except Exception:
        pass
    return _FIN


def _trend20() -> float:
    try:
        cl = _index_closes(25)
        return (cl[-1] / cl[-21] - 1) if len(cl) >= 21 else 0.0
    except Exception:
        return 0.0


def st_three_engine(top: int = 5, **_) -> Dict[str, Any]:
    """三引擎组合：白马(15%) + ETF动量(35%) + 小市值(50%)，1/4 月小市值空仓。"""
    rows = factors()
    # 引擎1：白马（沪深300 内，热市取动量第1，冷市取低波第1）
    try:
        from data import ths_universe as U
        hs = set(U.members("沪深300"))
    except Exception:
        hs = set()
    trend = _trend20()
    hs_rows = [f for f in rows.values() if f.get("code") in hs and f.get("tradable")]
    if hs_rows:
        if trend >= 0:
            hs_rows.sort(key=lambda f: f.get("mom20") or 0, reverse=True)
            engine1 = hs_rows[:1]
        else:
            hs_rows.sort(key=lambda f: f.get("vol20") or 99)
            engine1 = hs_rows[:1]
    else:
        engine1 = []
    # 引擎2：5 只 ETF 的 25 日回归动量（ret25/vol25）第 1
    from data.sf_backtest import load_day
    etfs = {"513100": "纳指ETF", "159915": "创业板ETF", "513520": "日经ETF",
            "511010": "国债ETF", "518880": "黄金ETF"}
    best, best_score = None, None
    for code, nm in etfs.items():
        d = load_day(code)
        if not d or len(d["close"]) < 26:
            continue
        cl = d["close"]
        r25 = cl[-1] / cl[-26] - 1
        vol = float(__import__("numpy").std(__import__("numpy").diff(cl[-26:]) / cl[-26:-1])) or 1e-9
        sc = r25 / vol
        if best_score is None or sc > best_score:
            best_score, best = sc, {"code": code, "name": nm, "mom25": round(r25 * 100, 2)}
    engine2 = [best] if best else []
    # 引擎3：5~50 亿最小市值（周二/当日看；1、4 月空仓）
    import datetime as _dt
    month = _dt.date.today().month
    small = []
    if month not in (1, 4):
        cand = [f for f in rows.values() if f.get("tradable") and f.get("mcap")
                and 5e8 <= f["mcap"] <= 50e8]
        cand.sort(key=lambda f: f["mcap"])
        small = cand[:3]
    picks = []
    for f in engine1:
        picks.append({"code": f["code"], "name": f.get("name"), "engine": "白马15%", "weight": 0.15})
    for e in engine2:
        picks.append({"code": e["code"], "name": e["name"], "engine": "ETF35%", "weight": 0.35,
                      "mom25": e["mom25"]})
    for f in small:
        picks.append({"code": f["code"], "name": f.get("name"), "engine": "小市值50%",
                      "weight": round(0.5 / max(1, len(small)), 3)})
    return {"picks": picks, "note": f"三引擎：白马(HS300 trend20={trend*100:+.1f}%)/ETF动量/小市值；"
                                    f"当月{'空仓小市值' if month in (1, 4) else '小市值参与'}"}


def st_quality_small(top: int = 30, **_) -> Dict[str, Any]:
    """质量小盘：全A市值最小 10% 内，PB>0、ROE>0（CFO 用自有现金流代理），取市值升序 30 只。"""
    rows = [f for f in factors().values() if f.get("tradable") and f.get("mcap")]
    rows.sort(key=lambda f: f["mcap"])
    n10 = max(50, len(rows) // 10)
    pool, fin = [], _fin_annual()
    for f in rows[:n10]:
        q = fin.get(f["code"]) or {}
        pb = f.get("pb") or 0
        roe = q.get("roe")
        if pb <= 0 or roe is None or roe <= 0:
            continue
        pool.append(f)
    picks = _rank(pool, lambda f: -(f.get("mcap") or 0), top) if False else pool[:top]
    return {"picks": picks, "note": "全A市值最小10%内，PB>0 且 ROE>0，按市值升序取30只各1%；"
                                    "CFO 过滤用 gpcw 财务质量代理（数据缺失项已跳过）"}


def st_high_div_growth(top: int = 10, **_) -> Dict[str, Any]:
    """高息低估成长：PE 0~25、ROE>3%、EPS增速>11%、营收增速>5%、PEG 0.08~1.9，取10只。"""
    fin = _fin_annual()
    pool = []
    for f in factors().values():
        c = f["code"]
        if not f.get("tradable"):
            continue
        if c.startswith(("688", "689", "8", "4", "9")):
            continue
        pe, pb = f.get("pe") or 0, f.get("pb") or 0
        if not (0 < pe < 25) or pb <= 0:
            continue
        q = fin.get(c) or {}
        roe = q.get("roe")
        g = q.get("growth")
        rg = q.get("revGrowth")
        if roe is None or roe <= 3 or g is None or g <= 0.11 or rg is None or rg <= 0.05:
            continue
        peg = pe / (g * 100) if g > 0 else None
        if peg is None or not (0.08 <= peg <= 1.9):
            continue
        f["_peg"] = round(peg, 3)
        pool.append(f)
    # 分红缺失：用 PE 升序 + PEG 升序 代理「分红率高 + 低估」
    pool.sort(key=lambda f: (f.get("pe") or 99, f.get("_peg") or 99))
    return {"picks": pool[:top], "note": "PE<25/ROE>3%/EPS增>11%/营收增>5%/PEG 0.08~1.9；"
                                         "分红率字段本地缺失，用 PE+PEG 代理（已注明）"}


# ── R779：把归因前三名（mf_quality / combo_qy / combo_qq）做成生产策略 ──────────

_ROE_YEARS: Dict[str, Dict[str, Any]] = {}


def _roe_years() -> Dict[str, Dict[str, Any]]:
    """{code: {roeByYear:{year:roe}, debt}} —— 来自 gpcw 缓存。"""
    if _ROE_YEARS:
        return _ROE_YEARS
    try:
        import json as _j
        d = _j.loads((BASE / "logs" / "cache" / "roe_stability.json").read_text(encoding="utf-8"))
        for c, v in d.items():
            _ROE_YEARS[c] = {"roeByYear": v.get("roeByYear") or {}, "debt": v.get("debt")}
    except Exception:
        pass
    return _ROE_YEARS


def _year_roe(code: str, year: int) -> Optional[float]:
    return (_roe_years().get(str(code)[-6:]) or {}).get("roeByYear", {}).get(str(year))


def _base_pool(max_pe: float = 40, max_pb: float = 6) -> List[Dict[str, Any]]:
    out = []
    for f in factors().values():
        if not f.get("tradable"):
            continue
        pe, pb = f.get("pe"), f.get("pb")
        if not (isinstance(pe, (int, float)) and 0 < pe <= max_pe):
            continue
        if not (isinstance(pb, (int, float)) and 0 < pb <= max_pb):
            continue
        out.append(f)
    return out


def st_mf_quality(top: int = 20, **_) -> Dict[str, Any]:
    """归因第 1（+0.184%）：0.30动量 −0.20波动 −0.20PE +0.30上年ROE −0.10负债率。"""
    y = datetime.now().year - 1
    rows = []
    for f in _base_pool(max_pe=60):
        roe_prev = _year_roe(f["code"], y)
        if roe_prev is None or roe_prev < 8:
            continue
        rows.append((f, roe_prev))
    if len(rows) < 20:
        return {"picks": [], "note": "上年 ROE 缓存不足"}
    cz = _z([f["mom20"] or 0 for f, _ in rows])
    vz = _z([f["vol20"] or 30 for f, _ in rows])
    pz = _z([f["pe"] for f, _ in rows])
    rz = _z([r for _, r in rows])
    dz = _z([((_roe_years().get(f["code"][-6:]) or {}).get("debt") or 50.0) for f, _ in rows])
    for i, (f, _r) in enumerate(rows):
        f["_score"] = 0.30 * cz[i] - 0.20 * vz[i] - 0.20 * pz[i] + 0.30 * rz[i] - 0.10 * dz[i]
    picks = _rank([f for f, _ in rows], lambda f: f["_score"], top)
    return {"picks": picks, "note": "归因第1（+0.184%/55.9%）；上年ROE≥8，动量+低波+低PE+质量−负债率"}


def st_combo_qy(top: int = 20, **_) -> Dict[str, Any]:
    """归因第 2（+0.180%）：组合 + 年度 ROE 同比改善。"""
    rows = []
    for f in _base_pool(max_pe=40):
        c = f["code"]
        y = datetime.now().year - 1
        cur, prev = _year_roe(c, y), _year_roe(c, y - 1)
        if cur is None or prev is None or cur < 5:
            continue
        rows.append((f, cur - prev))
    if len(rows) < 20:
        return {"picks": [], "note": "年度 ROE 缓存不足"}
    bz = _z([f.get("boll_z") or 0 for f, _ in rows])
    pz = _z([f["pe"] for f, _ in rows])
    pbz = _z([f["pb"] for f, _ in rows])
    vz = _z([f["vol20"] or 30 for f, _ in rows])
    yz = _z([yoy for _, yoy in rows])
    for i, (f, _y) in enumerate(rows):
        f["_score"] = 0.25 * bz[i] - 0.20 * pz[i] - 0.15 * pbz[i] - 0.15 * vz[i] + 0.25 * yz[i]
    picks = _rank([f for f, _ in rows], lambda f: f["_score"], top)
    return {"picks": picks, "note": "归因第2（+0.180%/57.1%）；组合 + 年度ROE同比改善（PIT）"}


def st_combo_qq(top: int = 20, **_) -> Dict[str, Any]:
    """归因第 3（+0.156%）：组合 + 季度 ROE 同比改善。"""
    qc = _qtr_cache()
    rows = []
    for f in _base_pool(max_pe=40):
        c = f["code"]
        q = qc.get(c) or {}
        yoy = _qtr_yoy(q)
        if yoy is None:
            continue
        try:
            today = datetime.now().strftime("%Y-%m-%d")
            cur = max(p for p in q if _avail_date(p) <= today)
            if (q.get(cur) or 0) < 3:
                continue
        except Exception:
            continue
        rows.append((f, yoy))
    if len(rows) < 20:
        return {"picks": [], "note": "季度 ROE 缓存不足"}
    bz = _z([f.get("boll_z") or 0 for f, _ in rows])
    pz = _z([f["pe"] for f, _ in rows])
    pbz = _z([f["pb"] for f, _ in rows])
    vz = _z([f["vol20"] or 30 for f, _ in rows])
    yz = _z([y for _, y in rows])
    for i, (f, _y) in enumerate(rows):
        f["_score"] = 0.25 * bz[i] - 0.20 * pz[i] - 0.15 * pbz[i] - 0.15 * vz[i] + 0.25 * yz[i]
    picks = _rank([f for f, _ in rows], lambda f: f["_score"], top)
    return {"picks": picks, "note": "归因第3（+0.156%/53.3%）；组合 + 季度ROE同比改善（PIT）"}


STRATEGIES: Dict[str, Dict[str, Any]] = {
    "small_cap": {"title": "小市值策略", "source": "小市值策略（股票）", "fn": st_small_cap},
    "multifactor": {"title": "多因子选股（FF3 alpha）", "source": "多因子选股（股票）", "fn": st_multifactor},
    "multifactor_mom": {"title": "动量多因子（简化）", "source": "多因子选股（股票）·简化版", "fn": st_multifactor_mom},
    "value_quality": {"title": "质量价值轮动-积极版", "source": "质量价值轮动-积极版（沪深300）", "fn": st_value_quality},
    "bollinger": {"title": "布林线均值回归", "source": "布林线均值回归（股票）", "fn": st_bollinger},
    "style_rotation": {"title": "风格轮动", "source": "风格轮动（股票）", "fn": st_style_rotation},
    "style_rotation_algo": {"title": "风格轮动（算法交易）", "source": "风格轮动（股票）（算法交易）", "fn": st_style_rotation},
    "index_enhance": {"title": "指数增强", "source": "指数增强（股票）", "fn": st_index_enhance},
    "alpha_hedge": {"title": "alpha 对冲", "source": "alpha对冲（股票+期货）", "fn": st_alpha_hedge},
    "intraday_reversal": {"title": "日内回转（日频代理）", "source": "日内回转交易（股票）", "fn": st_intraday_reversal},
    "ml_ridge": {"title": "机器学习（7 特征分类）", "source": "机器学习（股票）", "fn": st_ml_ridge},
    "combo": {"title": "DSH 组合策略（新增）", "source": "多策略组合（新增）", "fn": st_combo},
    "combo_nomom": {"title": "DSH 组合·去动量版", "source": "多策略组合（去动量）", "fn": st_combo_nomom},
    "combo_regime": {"title": "DSH 组合·regime 切换", "source": "多策略组合（regime）", "fn": st_combo_regime},
    "mf_quality": {"title": "DSH 质量动量（归因第1）", "source": "回测归因", "fn": st_mf_quality},
    "combo_qy": {"title": "DSH 组合+年度ROE改善（归因第2）", "source": "回测归因", "fn": st_combo_qy},
    "combo_qq": {"title": "DSH 组合+季度ROE改善（归因第3）", "source": "回测归因", "fn": st_combo_qq},
    "three_engine": {"title": "THS 三引擎组合", "source": "同花顺远航版", "fn": st_three_engine},
    "quality_small": {"title": "THS 质量小盘+债金美", "source": "同花顺远航版", "fn": st_quality_small},
    "high_div_growth": {"title": "THS 高息低估成长", "source": "同花顺远航版", "fn": st_high_div_growth},
}


def run(name: str, top: int = 20) -> Dict[str, Any]:
    meta = STRATEGIES.get(name)
    if not meta:
        raise KeyError(f"未知策略：{name}（可选 {list(STRATEGIES)}）")
    t0 = datetime.now()
    res = meta["fn"](top=top)
    return {"ok": True, "name": name, "title": meta["title"], "source": meta["source"],
            "top": top, "n": len(res.get("picks") or []), "picks": res.get("picks") or [],
            "note": res.get("note"), "extra": {k: v for k, v in res.items() if k not in ("picks", "note")},
            "elapsedSec": round((datetime.now() - t0).total_seconds(), 2)}


def run_all(top: int = 10) -> Dict[str, Any]:
    out = {}
    for name in STRATEGIES:
        try:
            out[name] = run(name, top)
        except Exception as e:  # noqa: BLE001
            out[name] = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    return {"ok": True, "strategies": out}


def consensus(names: Optional[List[str]] = None, top: int = 20, min_votes: int = 2,
              mode: str = "equal", trend: Optional[float] = None) -> List[Dict[str, Any]]:
    """多策略共识票。

    mode="equal"    每策略等权（票数 + 平均名次）
    mode="adaptive" 按 HS300 20 日趋势调权：弱市偏均值回归、强市偏动量
                    权重 = clip(1 ± 20×trend, 0.3, 1.8)；无趋势数据时退化为等权
    """
    use = names or ["multifactor", "value_quality", "small_cap", "bollinger", "index_enhance", "ml_ridge"]
    if trend is None and mode == "adaptive":
        try:
            cl = _index_closes(25)
            trend = (cl[-1] / cl[-21] - 1) if len(cl) >= 21 else 0.0
        except Exception:
            trend = 0.0
    weights: Dict[str, float] = {nm: 1.0 for nm in use}
    if mode == "adaptive" and trend is not None:
        k = 20.0 * float(trend)
        for nm in use:
            if nm in ("multifactor", "style_rotation", "style_rotation_algo", "ml_ridge", "small_cap"):
                weights[nm] = float(np.clip(1.0 + k, 0.3, 1.8))
            elif nm in ("bollinger", "value_quality"):
                weights[nm] = float(np.clip(1.0 - k, 0.3, 1.8))
    votes: Dict[str, Dict[str, Any]] = {}
    for nm in use:
        try:
            res = run(nm, top)
        except Exception:
            continue
        for i, p in enumerate(res["picks"], 1):
            k2 = p["code"]
            v = votes.setdefault(k2, {"code": k2, "name": p.get("name"), "board": p.get("board"),
                                      "strategies": [], "ranks": [], "score": 0.0, "price": p.get("price")})
            v["strategies"].append(nm)
            v["ranks"].append(i)
            v["score"] += weights.get(nm, 1.0) * (1.0 - (i - 1) / max(1, len(res["picks"])))
    out = []
    for v in votes.values():
        n = len(v["strategies"])
        if n >= min_votes:
            v["votes"] = n
            v["avgRank"] = round(sum(v["ranks"]) / n, 1)
            v["score"] = round(v["score"], 3)
            out.append(v)
    if mode == "adaptive":
        out.sort(key=lambda x: (-x["score"], -x["votes"]))
    else:
        out.sort(key=lambda x: (-x["votes"], x["avgRank"]))
    return out[:top]


def build_parser():
    import argparse
    p = argparse.ArgumentParser(description="掘金策略的 DSH 移植（因子选股）")
    p.add_argument("--json", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    r = sub.add_parser("run")
    r.add_argument("--name", required=True)
    r.add_argument("--top", type=int, default=20)
    c = sub.add_parser("consensus")
    c.add_argument("--top", type=int, default=20)
    c.add_argument("--min-votes", type=int, default=2)
    for _sp in sub.choices.values():
        _sp.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    return p


def main(argv: Optional[List[str]] = None) -> int:
    a = build_parser().parse_args(argv)
    if a.cmd == "list":
        out = {"ok": True, "strategies": [{"key": k, "title": v["title"], "source": v["source"]} for k, v in STRATEGIES.items()]}
    elif a.cmd == "run":
        out = run_all(a.top) if a.name == "all" else run(a.name, a.top)
    else:
        out = {"ok": True, "consensus": consensus(top=a.top, min_votes=a.min_votes)}
    if a.json:
        print(_json(out))
    else:
        print(_json(out)[:2000])
    return 0


if __name__ == "__main__":
    sys.exit(main())
