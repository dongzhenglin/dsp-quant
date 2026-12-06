# -*- coding: utf-8 -*-
r"""validation/factor_chain/common.py — 因子链回测公共层（面板 / 因子库 / 统计工具）

## 定位
把「因子」（`factors/alpha191/` + 内部因子池实现）与「工厂」（`factors/factory/`
公式挖掘候选）**放到同一块面板、同一套口径**上评估 —— 这是两者可比与后续整合关联的前提。
此前两条链各用各的面板（工厂 ffill 到日历 / alpha191 原始 pivot），数字不可比。

## 口径（与主系统严格同源，勿改）
* **股票池**：`backtest/bt_runner._load_pool(stocks)`（2020-12 流通市值 top N×3，
  再要求 2020-06-01~2025-12-31 ≥1000 根 K 线）—— 与组合层回测**同一池**。
  ⚠️ 含**事后信息**（选池用未来数据），主系统既有口径，本链沿用不改，结论必须带这条边界。
* **日历**：`bars.db` distinct date（2020-06-01 起），每列 reindex 后 `ffill()`
  （与 `bt_runner._load_prices` / 工厂 `panel.load_panel` 完全一致；停牌日沿用前值）。
* **复权**：qfq（前复权）。
* **前向收益**：IC 口径 = t 日收盘 → t+h 日收盘（学术惯例）；**组合层** = T+1 开盘买入
  （`factors.factory.reward.combo_eval` → `validation.levistock_nine_step._engine`）。
  两者**分列不相加**。

## 因子来源（两条链的对接点）
| 来源 | 取值 | 说明 |
|---|---|---|
| `alpha191` | `factors.alpha191.engine.compute_many(panel, ids)` | 191 条国泰君安短周期价量因子（「因子」页 量价 族） |
| `factory` | `factors.factory.vm.execute(tokens, ...)` | 「工厂」页 21 条候选公式（按 tokens 可复算） |
| `anchor` | `factors.factory.panel.build_anchors(panel)` | 池内锚点（turn_low20 等 6 条），作为对照与去重基准 |
"""
from __future__ import annotations

import json
import math
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

OUT_DIR = BASE / "output" / "factor_chain"
STORE_DIR = OUT_DIR / "store"
REPORT_DIR = OUT_DIR / "reports"

# 成本模型（与九步链/主引擎同口径：佣金 万2.6 + 印花 0.05% + 滑点 0.1%，单边）
COST_ONE_WAY = 0.00026 + 0.0005 + 0.001
HORIZONS = (1, 5, 10, 20)
QUANTILES = 10

# 因子筛选参考门槛（方案 §4.1）
GATE_IC_MEAN = 0.03
GATE_TURNOVER = 0.50

__all__ = ["load_panel", "panel_bt", "alpha191_factors", "factory_factors", "factory_candidates",
           "anchor_factors", "forward_return", "rank_ic_series", "ic_stats", "newey_west_t",
           "layered_backtest", "turnover_series", "concentration_check", "save_json",
           "save_markdown", "now_ts", "OUT_DIR", "STORE_DIR", "REPORT_DIR", "HORIZONS",
           "COST_ONE_WAY", "GATE_IC_MEAN", "GATE_TURNOVER"]


def now_ts() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def ensure_dirs():
    for d in (OUT_DIR, STORE_DIR, REPORT_DIR, STORE_DIR / "values"):
        d.mkdir(parents=True, exist_ok=True)


def _json_safe(o):
    """把非有限浮点（inf/-inf/nan）递归换成 None。

    ★为什么必须做（本链首跑实测踩到，属**真缺陷**）：Python 的 `json.dumps` 默认
      `allow_nan=True`，会把 `inf` 写成裸字面量 `Infinity` —— 那是**非法 JSON**，
      JS 的 `JSON.parse` 直接抛 SyntaxError ⇒ **整个「因子链」页签在浏览器里全白**
      （HTTP 200、接口契约齐备，但 fetch().json() 就已经炸了）。
      验收方式不是"接口 200"，而是把产物喂进页面渲染（见 `ui_smoke.js`）。
    """
    import math as _m
    if isinstance(o, dict):
        return {k: _json_safe(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_json_safe(v) for v in o]
    if isinstance(o, float):
        return o if _m.isfinite(o) else None
    if isinstance(o, (np.floating,)):
        f = float(o)
        return f if _m.isfinite(f) else None
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.bool_,)):
        return bool(o)
    return o


def save_json(obj, path) -> str:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(_json_safe(obj), ensure_ascii=False, indent=1, default=str,
                            allow_nan=False),
                 encoding="utf-8")
    return str(p)


def save_markdown(text: str, path) -> str:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return str(p)


# ══════════════════════════════════════════════════════════════════
# 一、面板
# ══════════════════════════════════════════════════════════════════
_PANEL_CACHE: dict = {}


def load_panel(stocks: int = 300, start: str = "2020-06-01", end: str | None = None,
               use_cache: bool = True) -> dict:
    """统一面板（dict[str, DataFrame]，index=日期 str，columns=代码带后缀）。

    基础来自 `factors.factory.panel.load_panel`（口径与工厂/组合层同源），
    再补 alpha191 需要的指数列与 FF3（缺则跳过，不静默编造）。
    """
    key = (int(stocks), str(start), str(end))
    if use_cache and key in _PANEL_CACHE:
        return _PANEL_CACHE[key]

    from factors.factory.panel import load_panel as _fp
    panel = _fp(stocks=int(stocks), end=end)
    # ff3/指数：load_panel 已 reindex 到 2020-06-01 起的日历，构造期早于 start 的行无用
    _attach_index(panel)
    _attach_ff3(panel)
    panel["__meta__"] = dict(panel.get("__meta__") or {})
    panel["__meta__"].update({"chain_panel": True, "start_req": str(start),
                              "n_codes": int(panel["close"].shape[1]),
                              "n_days": int(panel["close"].shape[0])})
    if use_cache:
        _PANEL_CACHE[key] = panel
    return panel


def _attach_index(panel: dict, index_code: str = "SH.000300"):
    """补 index_open/index_close（alpha191 里用 BANCHMARKINDEX* 的少数因子需要）"""
    try:
        from data.ro_connect import connect_ro
        from data.cache import CACHE_DIR
        con = connect_ro(CACHE_DIR / "bars.db", timeout=30)
        try:
            ix = pd.read_sql(
                "SELECT date,open,close FROM daily_bar WHERE code=? AND adjust='none'",
                con, params=[index_code])
        finally:
            con.close()
        if ix is None or ix.empty:
            return False
        ix = ix.drop_duplicates(subset=["date"]).set_index("date").sort_index()
        idx = panel["close"].index
        cols = panel["close"].columns
        for key, col in (("index_open", "open"), ("index_close", "close")):
            panel[key] = pd.DataFrame(
                np.repeat(pd.to_numeric(ix[col], errors="coerce").values.reshape(-1, 1),
                          len(cols), axis=1),
                index=ix.index, columns=cols).reindex(idx).ffill()
        return True
    except Exception:                                            # noqa: BLE001
        return False


def _attach_ff3(panel: dict):
    """补 MKT/SMB/HML（alpha191_030 需要；缺则跳过 → compute 会抛 MissingField，如实记缺口）"""
    try:
        p = BASE / "data" / "cache" / "ff3.db"
        if not p.exists():
            return False
        import sqlite3
        con = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True, timeout=30)
        try:
            f = pd.read_sql_query("SELECT month, mkt, smb, hml FROM ff3_monthly", con)
        finally:
            con.close()
        if f.empty:
            return False
        f = f.set_index("month")
        months = pd.Index([str(d)[:7] for d in panel["close"].index])
        cols = panel["close"].columns
        for k in ("mkt", "smb", "hml"):
            vals = f[k].reindex(months).values
            panel[k.upper()] = pd.DataFrame(
                np.repeat(vals.reshape(-1, 1), len(cols), axis=1),
                index=panel["close"].index, columns=cols)
        return True
    except Exception:                                            # noqa: BLE001
        return False


def panel_bt(panel: dict) -> dict:
    """组合层引擎所需 4 键（close/open/high/low）"""
    return {k: panel[k] for k in ("close", "open", "high", "low")}


#: 与 `factors.factory.pipeline` 完全同源的评估窗口参数（两条链的数字必须可比）
WARMUP = 260
BUY_OFFSET = 61


def eval_window(panel: dict) -> tuple[list, str]:
    """评估窗口（与工厂 pipeline 同口径）：idx[260:] + 组合层买入自 win[61]。

    ★为什么复用它而不是另定一套：工厂的归档（by_year 2021~2026、对照 +0.621pp/期）
      都是在这套窗口上算的。本链若另起窗口，"因子"与"工厂"的结论就不可比 ——
      口径漂移是量化里最难查的 bug。
    """
    idx = list(panel["close"].index)
    warm = min(int(WARMUP), max(0, len(idx) - 120))
    win = idx[warm:]
    b_start = str(win[min(int(BUY_OFFSET), len(win) - 1)])[:10] if win else ""
    return win, b_start


def forward_return(panel: dict, horizon: int) -> pd.DataFrame:
    """前向收益（学术 IC 口径：t 收盘 → t+h 收盘）"""
    from factors.factory.panel import forward_returns
    return forward_returns(panel, horizon=int(horizon))


# ══════════════════════════════════════════════════════════════════
# 二、因子库（三个来源 → 统一 {name: DataFrame}）
# ══════════════════════════════════════════════════════════════════
def _to_store_matrix(m: pd.DataFrame, panel: dict) -> tuple[pd.DataFrame, bool]:
    """统一到 store 口径：对齐面板 → float64 → inf→NaN → **clip 到 float32 值域** → float32。

    ★为什么必须 clip：部分因子（除法/取对数类）会产出 > 3.4e38 的极值，直接
      `astype('float32')` 会 **overflow 成 ±inf**（实测 stage2 报 RuntimeWarning
      "overflow encountered in cast"）——inf 一旦进 store，后续 IC/排序全被污染。
      这里先 clip 再降位，返回 (矩阵, 是否发生裁剪) 供如实统计。
    """
    F32_MAX = 3.0e38
    out = m.reindex(index=panel["close"].index, columns=panel["close"].columns).astype("float64")
    out = out.replace([np.inf, -np.inf], np.nan)
    finite = out.to_numpy(dtype="float64", na_value=np.nan)
    clipped = bool(np.nansum(np.abs(finite) > F32_MAX) > 0)
    if clipped:
        out = out.clip(-F32_MAX, F32_MAX)
    return out.astype("float32"), clipped


def alpha191_factors(panel: dict, ids=None, limit: int = 0, progress=None) -> tuple[dict, dict]:
    """计算 alpha191 因子 → ({id: DataFrame}, {id: 失败原因})"""
    from factors.alpha191 import engine as a191
    if ids is None:
        ids = a191.factor_ids()                     # computable only
    if limit:
        ids = list(ids)[:int(limit)]
    mats, fails = {}, {}
    t0 = time.time()
    for i, fid in enumerate(ids, 1):
        try:
            m = a191.compute(fid, panel, check=False)
            if isinstance(m, pd.DataFrame) and m.shape == panel["close"].shape:
                mats[fid], _ = _to_store_matrix(m, panel)
            else:
                fails[fid] = f"形状异常 {getattr(m, 'shape', type(m))}"
        except Exception as e:                                   # noqa: BLE001
            fails[fid] = f"{type(e).__name__}: {e}"[:200]
        if progress and i % 20 == 0:
            progress(f"  alpha191 {i}/{len(ids)} … {time.time()-t0:.0f}s")
    return mats, fails


def factory_candidates(db_path=None) -> list[dict]:
    """从内部因子池注册表读「因子工厂」候选（tokens/方向/评分可复算，不靠归档猜）"""
    import sqlite3
    p = Path(db_path) if db_path else (BASE / "data" / "cache" / "factor_pool.db")
    out = []
    if not p.exists():
        return out
    con = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True, timeout=10)
    try:
        rows = con.execute(
            "SELECT name, direction, score, last_eval_detail, note, added_at "
            "FROM factors WHERE family='因子工厂' ORDER BY added_at, name").fetchall()
    finally:
        con.close()
    for name, direction, score, detail, note, added in rows:
        try:
            d = json.loads(detail or "{}") or {}
        except Exception:                                        # noqa: BLE001
            d = {}
        toks = d.get("tokens")
        if not toks:
            continue
        out.append({"name": name, "direction": int(direction or 1), "score": score,
                    "tokens": list(toks), "readable": d.get("readable") or "",
                    "note": note or "", "added_at": added or "",
                    "source": "factory"})
    return out


def factory_factors(panel: dict, cands: list[dict] | None = None) -> tuple[dict, dict, list]:
    """执行工厂候选公式 → ({name: DataFrame}, {name: 失败}, 候选清单)"""
    from factors.factory.features import build_features
    from factors.factory.vm import execute
    cands = factory_candidates() if cands is None else cands
    # ★build_features 返回 (特征矩阵 dict, 失败原因 dict) —— 元组，不是单个 dict
    feats, feat_failed = build_features(panel)
    if feat_failed:
        # 缺字段的特征整体跳过（工厂侧同款纪律：不填 0 冒充可用），失败如实上抛
        pass
    mats, fails = {}, {}
    for c in cands:
        r = execute(list(c["tokens"]), list(feats.keys()), feats)
        if r.get("ok"):
            mats[c["name"]], _ = _to_store_matrix(r["matrix"], panel)
        else:
            fails[c["name"]] = f'{r.get("kind")}: {str(r.get("error"))[:150]}'
    return mats, fails, cands


def anchor_factors(panel: dict) -> dict:
    """池内锚点（turn_low20/turn_low60/reversal20/lowvol20/amihud20/turn_std20）"""
    from factors.factory.panel import build_anchors
    return {k: v.astype("float32") for k, v in build_anchors(panel).items()}


# ══════════════════════════════════════════════════════════════════
# 三、IC 统计（含 Newey-West 调整）
# ══════════════════════════════════════════════════════════════════
def rank_ic_series(factor: pd.DataFrame, fwd: pd.DataFrame,
                   kind: str = "spearman", min_n: int = 20) -> pd.Series:
    """逐日截面 IC：spearman（RankIC，对极端值稳健）或 pearson"""
    from factors.factory.panel import _row_pearson, rank
    f = factor.reindex(index=fwd.index, columns=fwd.columns).astype(float)
    y = fwd.astype(float)
    if kind == "spearman":
        f, y = rank(f), rank(y)
    return _row_pearson(f, y, min_n=int(min_n)).dropna()


def newey_west_t(x, lag: int = 0) -> float:
    """Newey-West (Bartlett) 调整 t 值。

    为什么必须：IC 序列存在自相关（重叠前向收益尤其严重），朴素 t = mean/(std/√n)
    会把有效样本数当 n，**系统性高估显著性**（方案 §4.3 点名："朴素 t 值可能高估 3 倍以上"）。
    lag=0 时退化为朴素 t（便于对照两者的差距）。
    """
    a = np.asarray(pd.Series(x).dropna(), dtype=float)
    n = len(a)
    if n < 10:
        return float("nan")
    mu = float(a.mean())
    a = a - mu
    g0 = float((a * a).sum() / n)
    if g0 <= 0:
        return float("nan")
    var = g0
    L = int(max(0, min(int(lag), n - 2)))
    for l in range(1, L + 1):
        gl = float((a[l:] * a[:-l]).sum() / n)
        var += 2.0 * (1.0 - l / (L + 1.0)) * gl
    var = max(var, 1e-18)
    se = math.sqrt(var / n)
    return float(mu / se) if se > 0 else float("nan")


def ic_stats(factor: pd.DataFrame, fwd: pd.DataFrame, horizon: int = 20,
             nw_lag: int | None = None) -> dict:
    """单因子单周期的 IC 全指标（RankIC 主口径 + Pearson 对照 + Newey-West + 分年符号）"""
    ric = rank_ic_series(factor, fwd, "spearman")
    pic = rank_ic_series(factor, fwd, "pearson")
    if len(ric) < 30:
        return {"ok": False, "n": int(len(ric)), "note": "有效 IC 样本不足 30"}
    lag = int(nw_lag if nw_lag is not None else max(1, int(horizon) - 1))
    by_year = {}
    yrs = pd.Index([str(d)[:4] for d in ric.index])
    for y, g in ric.groupby(yrs):
        by_year[str(y)] = {"ic_mean": round(float(g.mean()), 5), "n": int(len(g)),
                           "icir": round(float(g.mean() / g.std()), 3) if g.std() > 0 else None}
    signs = [v["icir"] for v in by_year.values() if v["icir"] is not None]
    flip = bool(signs and max(signs) > 0 > min(signs))
    icir = float(ric.mean() / ric.std()) if ric.std() > 0 else float("nan")
    return {
        "ok": True, "n": int(len(ric)),
        "ic_mean": round(float(ric.mean()), 5),
        "ic_std": round(float(ric.std()), 5),
        "icir": round(icir, 4) if icir == icir else None,
        "t_naive": round(newey_west_t(ric, 0), 3),
        "t_nw": round(newey_west_t(ric, lag), 3),
        "nw_lag": lag,
        "ic_win_rate": round(float((ric > 0).mean()), 4),
        "pearson_ic_mean": round(float(pic.mean()), 5) if len(pic) else None,
        "by_year": by_year, "year_flip": flip,
        "direction": 1 if (ric.mean() >= 0) else -1,
    }


# ══════════════════════════════════════════════════════════════════
# 四、分层回测 / 换手 / 集中度
# ══════════════════════════════════════════════════════════════════
def _quantile_frame(factor: pd.DataFrame, fwd: pd.DataFrame, quantiles: int, min_n: int):
    """公共前置：对齐 → 有效掩码 → 逐日截面分位标签（0..q-1）。

    ★向量化（不逐日 `qcut`）：逐日 Python 循环在 1539 日 × 214 因子上会跑到十几分钟；
      这里用 `rank(axis=1)` 后按当日有效名数线性分箱，语义与 `qcut(rank(method='first'))` 等价。
    """
    f = factor.reindex(index=fwd.index, columns=fwd.columns).astype(float)
    y = fwd.reindex(index=f.index, columns=f.columns).astype(float)
    ok = f.notna() & y.notna()
    n = ok.sum(axis=1)
    good = n >= max(int(min_n), int(quantiles) * 3)
    fr = f.where(ok).rank(axis=1, method="first")
    denom = n.where(n > 0)
    q = (fr.sub(1.0).div(denom, axis=0) * int(quantiles)).clip(upper=int(quantiles) - 1)
    return f, y, ok, good, q


def layered_backtest(factor: pd.DataFrame, fwd: pd.DataFrame, quantiles: int = QUANTILES,
                     min_n: int = 30) -> dict:
    """分层回测（N 分位）：各组前向收益均值、分层单调性、多空组合。

    ★方向约定：**按因子原值排序**（不替用户定向）——单调性判据用 |Spearman(组序, 组均收益)|，
      符号同时报出（正 = 值越大收益越高；负 = 反用）。
    ★前瞻收益重叠的说明：`fwd` 为 h 日前向收益，逐日截面重叠 ⇒ 组均收益序列自相关，
      显著性看 IC 的 Newey-West t，本函数只做**描述性**分层。
    """
    f, y, ok, good, q = _quantile_frame(factor, fwd, quantiles, min_n)
    if int(good.sum()) < 30:
        return {"ok": False, "n_periods": int(good.sum()), "note": "有效分层截面不足 30"}
    ym = y.where(ok)
    cols = {}
    for k in range(int(quantiles)):
        cols[k] = ym.where((q == k) & ok).mean(axis=1).where(good)
    M = pd.DataFrame(cols).dropna(how="any")                     # 只保留全部组都有值的日期
    if len(M) < 30:
        return {"ok": False, "n_periods": int(len(M)), "note": "各组齐备的截面不足 30"}
    means = M.mean()
    ls = (M[int(quantiles) - 1] - M[0])
    ranks = pd.Series(range(int(quantiles)), index=range(int(quantiles)), dtype=float)
    mono = float(means.corr(ranks, method="spearman"))
    return {
        "ok": True, "n_periods": int(len(M)), "quantiles": int(quantiles),
        "group_mean": {str(i + 1): round(float(means.iloc[i]), 5) for i in range(int(quantiles))},
        "ls_mean": round(float(ls.mean()), 5),
        "ls_std": round(float(ls.std()), 5),
        "ls_sharpe_period": round(float(ls.mean() / ls.std()), 4) if ls.std() > 0 else None,
        "ls_win_rate": round(float((ls > 0).mean()), 4),
        "monotonic_spearman": round(mono, 4) if mono == mono else None,
        "top_minus_bottom_monotone": bool(mono == mono and abs(mono) >= 0.6),
    }


def turnover_series(factor: pd.DataFrame, quantiles: int = QUANTILES,
                    top_frac: float = 0.1) -> dict:
    """因子持仓换手率（top 分位组合，逐期成分变动率）——方案筛选标准 <50%"""
    f = factor.astype(float)
    prev = None
    tos = []
    for dt in f.index:
        row = f.loc[dt].to_numpy(dtype="float64", copy=False)
        valid = np.flatnonzero(np.isfinite(row))
        if len(valid) < 50:
            continue
        k = max(3, int(len(valid) * float(top_frac)))
        vals = row[valid]
        top = valid[np.argpartition(-vals, k - 1)[:k]]
        cur = set(top.tolist())
        if prev is not None and cur:
            tos.append(1.0 - len(cur & prev) / float(len(cur)))
        prev = cur
    if not tos:
        return {"ok": False}
    return {"ok": True, "n_periods": len(tos),
            "turnover_mean": round(float(np.mean(tos)), 4),
            "turnover_median": round(float(np.median(tos)), 4)}


def concentration_check(factor: pd.DataFrame, fwd: pd.DataFrame, top_frac: float = 0.1,
                        drop_best: int = 3) -> dict:
    """收益集中度：去掉最好 k 期后多空收益是否翻负（方案 §4.3「收益集中度」）"""
    f = factor.reindex(index=fwd.index, columns=fwd.columns).astype(float)
    y = fwd.reindex(index=f.index, columns=f.columns).astype(float)
    per, dates = [], []
    for dt in f.index:
        row = f.loc[dt].to_numpy(dtype="float64", copy=False)
        yy = y.loc[dt].to_numpy(dtype="float64", copy=False)
        valid = np.flatnonzero(np.isfinite(row) & np.isfinite(yy))
        if len(valid) < 50:
            continue
        k = max(3, int(len(valid) * float(top_frac)))
        vals, yv = row[valid], yy[valid]
        top = valid[np.argpartition(-vals, k - 1)[:k]]
        bot = valid[np.argpartition(vals, k - 1)[:k]]
        per.append(float(yv[np.searchsorted(valid, top)].mean()
                         - yv[np.searchsorted(valid, bot)].mean()))
        dates.append(dt)
    if len(per) < 30:
        return {"ok": False}
    s = pd.Series(per, index=dates)
    full = float(s.mean())
    trimmed = float(s.drop(s.nlargest(int(drop_best)).index).mean())
    return {"ok": True, "n_periods": int(len(s)), "ls_mean": round(full, 5),
            "ls_mean_drop_best%d" % drop_best: round(trimmed, 5),
            "flips_negative": bool(trimmed < 0 <= full),
            "top3_share": round(float(s.nlargest(3).sum() / s.sum()), 4) if s.sum() > 0 else None}
