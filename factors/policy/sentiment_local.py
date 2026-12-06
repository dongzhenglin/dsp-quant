# -*- coding: utf-8 -*-
"""factors/policy/sentiment_local.py — 市场温度 · **本机本地兜底**口径（sentiment_local_v1）

═══════════════════════════════════════════════════════════════════════════════
一、为什么有这个模块（修「择时面板 市场温度 / 温度构成 待生成」+「门户实时条 温度 —」）
═══════════════════════════════════════════════════════════════════════════════
三处消费同一个产物、一起空白：

  · `ui_v2/pages/pitch.html` 择时面板 KPI「**市场温度**」（`temp_hist` 末值 + `temp_zone`）
    与「**温度构成**」表（`temp_components`）；
  · 门户顶部实时条 `deck/live_ticker.js` 的「温度」条目（`timing_dash.temp_hist` 末值）；
  · `factors/policy/timing_system.py::sentiment_score()` 的情绪维（优先消费该温度计）。

而 `deck/live_api.py::live_timing_dash()` 只 glob **外部因子池**交付件
`data/factorpool/output/market_emotion_temp*.json`——本机从未收到（实测 2026-10-04 该目录只有
本仓自产的 manifest / health / daily_scores / ui_data）⇒ `temp_hist` / `temp_zone` /
`temp_components` 恒空，接口把它们登记进 `missing_fields`，页面显示「待生成」。

本模块按本仓既有纪律（与 `factors/policy/crowding_local.py` / `breadth_local.py` **同一条**）
做**本地兜底**：用仓库自己的行情库算出契约字段（`temp` / `zone` / `components`），
写到**本地兜底目录** `data/cache/sentiment/`，显式 `source="local_fallback"`，**不冒充供应商产物**。

★与宽度域的关系：温度的五指标里「宽度 / 行业轮动 / 分化修正」**直接复用**
`factors/policy/breadth_local.py`（同一次 bars 面板读取，`_panel` 透传），
不在两个模块里各算一遍（避免同源数据两份口径）。

═══════════════════════════════════════════════════════════════════════════════
二、口径（sentiment_local_v1）
═══════════════════════════════════════════════════════════════════════════════
温度 = **五指标加权平均**，每个指标先算一个「热度读数」`heat ∈ [0,100]`（**高 = 亢奋、低 = 恐慌**），
再按权重合成。**方向约定与本仓一致**：温度**低 = 恐慌 = 买入区**（
`docs/数据边界全量明细.md` / `timing_system.py` 的 H30/H31 实证：恐慌底部 = 加仓区）。

| # | 指标 | 本地 heat 口径 | 缺省权重 |
|---:|---|---|---:|
| 1 | 宽度 | `width5 × 100`（近 5 日上涨家数占比；50% ⇒ 中性 50） | 0.25 |
| 2 | 行业轮动 | `ind_breadth_60 × 100`（申万一级 60 日动量>0 行业占比） | 0.30 |
| 3 | 涨停情绪 | 涨停家数占比 经 `limit_anchors` 分段线性映射 | 0.20 |
| 4 | 动量 | 全市场等权 `mom_sent_win`(=20) 日收益 经 `mom_anchors` 映射 | 0.20 |
| 5 | 分化修正 | `50 − min(1, |divergence_60| / div_extreme) × div_penalty` ⇒ **恒 ≤ 50（只降温）** | 0.05 |

  · 合成：`temp_raw = Σ_k w_k · heat_k`（Σw=1 ⇒ 即加权平均）；`temp = clip(temp_raw, 0, 100)`；
    产物另给 `temp_raw`，clip 是否生效一眼可见。
  · 温度构成：`components[k] = w_k^eff · (heat_k − 50)`，因此 **Σ components = temp_raw − 50**
    （前端 `ui_v2/pages/pitch.html` 的「温度构成」表正是渲染这些**有符号贡献点**）。
    某指标当日缺数（如行业宽度样本不足）⇒ 该指标**不参与**并在**剩余指标上重新归一化**权重
    （`w_k^eff = w_k / Σ_avail w_k`），据此保证"Σ components = temp_raw − 50"恒成立；
    参与指标同时写进 `indicators_used`，不静默。
  · 涨停判定（bar 内 `pct_chg` 对比**该票当日适用的涨跌幅上限**，阈值来自 `limit_thresholds`）：
    `is_st` → ST 档（4.8）；代码前缀 `30/68` → 创业板/科创板（19.8）；`4/8/920` → 北交所（29.8）；
    其余 → 主板（9.8）。**判定用 `pct_chg >= 阈值`**（与 `timing_system.py` bars 兜底同款
    「close/preclose >= 1.097」同向，但按板块分档，避免把 20cm 板误判为涨停、把 10cm 板漏判）。
  · 分区 `zone`（阈值来自配置）：`temp ≤ zone_panic(20)` → 恐慌底部；`≤ zone_cold(40)` → 偏冷；
    `≤ zone_neutral(60)` → 中性；`≤ zone_warm(80)` → 偏热；否则 → 过热。
    ★分区名与本仓既有映射表严格一致（`timing_system.py::sentiment_score` 的
    `{"恐慌底部":90,"偏冷":70,"中性":50,"偏热":30,"过热":15}` 正是按这些**子串**匹配的）。

★**与供应商口径的关系**：供应商 `market_emotion_temp_v2.json` 的「H5/H23/H30 五指标」是
**外部因子池**产物（指标构造与实证阈值在本机不可见）。本模块只保证**字段名、方向、量纲与分区名
一致**（`temp` 0-100 低=恐慌、`zone` 五档、`components` 有符号贡献），**不宣称数值等价**——
故产物/接口/页面一律带 `formula_version` 与 `source=local_fallback`。

═══════════════════════════════════════════════════════════════════════════════
三、数据与边界
═══════════════════════════════════════════════════════════════════════════════
· 真源与宇宙：**与宽度域同一张面板**（`bars.db::daily_bar(adjust=...)`，
  `exclude_prefixes` 精确剔沪 B `900xxx` + 深 B `200xxx`）——由 `bar_axes_from_breadth` 显式把
  `adjust`/`exclude_prefixes` 传给 `breadth_local.panel()`，两域宇宙**强制一致**
  （实测本机 `bars.db` 无 B 股，故宇宙 = 沪深 + 北交所 343 只，最新日 5,554 只；详见
  `breadth_local.py` 文件头的「本机实测更正」）。
· 交易日轴：`sector.db::trading_calendar(is_trading_day=1)`（不用系统日期，AGENTS 边界 7）。
· 物理边界：动量需 `mom_sent_win`(=20) 个历史交易日、宽度/行业宽度需各自窗口 ⇒ **序列最前段
  `heat` 缺失的指标不参与合成**（重新归一化），温度本身只要**至少一个指标有效**即可产出；
  全部指标都缺 → 当日 `temp = None`（写 null，**不臆造 50**）。
· 实测（2026-10-04）：`--days 120` 与宽度同一次面板读取（≤ +2s）。

═══════════════════════════════════════════════════════════════════════════════
四、产物与消费
═══════════════════════════════════════════════════════════════════════════════
生成（`scripts/build_sentiment_cache.py`）→ 写入 **本地兜底目录** `data/cache/sentiment/`：

    market_emotion_temp_<YYYYMMDD>.json   逐日快照（temp/zone/components + 指标读数与元数据）
    sentiment_meta.json                   覆盖度元数据（latest_trade_day / stale / formula_version）

消费（`deck/live_api.py::_temp_files()/_temp_latest()`）：**先供应商**
`data/factorpool/output/market_emotion_temp*.json`，没有才用本地兜底目录；两条通道都不存在才走
既有的 `_pending_fields` 显式「待生成 + 修复命令」提示。

    python -X utf8 scripts/build_sentiment_cache.py --days 120   # 生成/刷新
    python -X utf8 scripts/build_sentiment_cache.py --status     # 只读查看当前状态

═══════════════════════════════════════════════════════════════════════════════
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from factors.policy import breadth_local as B

BASE = Path(__file__).resolve().parent.parent.parent

FORMULA_VERSION = "sentiment_local_v1"
SOURCE = "local_fallback"
FORMULA = ("temp_raw = Σ_k w_k·heat_k（Σw=1）；temp = clip(temp_raw,0,100)；"
           "components[k] = w_k·(heat_k−50)；heat：宽度=width5×100、行业轮动=ind_breadth_60×100、"
           "涨停情绪=涨停家数占比经锚点分段线性、动量=等权 %(mom_sent_win)d 日收益经锚点分段线性、"
           "分化修正=50−min(1,|divergence_60|/%(div_extreme)s)×%(div_penalty)s")

DEFAULTS = {
    "enabled": True,
    # ── 五指标权重（Σ 必须 = 1；代码会归一化并如实回写使用了哪些指标）──
    "weights": {"宽度": 0.25, "行业轮动": 0.30, "涨停情绪": 0.20, "动量": 0.20, "分化修正": 0.05},
    "mom_sent_win": 20,           # 动量指标：全市场等权 N 日收益
    "limit_win": 1,               # 涨停情绪：近 N 日涨停家数占比的均值（1 = 当日）
    # 涨停家数占比 → heat 的分段线性锚点（x = 占比，y = heat）；与本仓既有分档同向：
    #   <0.5% 冰点 / 0.5~1.5% 平淡 / 1.5~4% 活跃 / >4% 过热（timing_system.py bars 兜底的分档）
    "limit_anchors": [[0.0, 5.0], [0.005, 25.0], [0.015, 55.0], [0.04, 90.0], [0.08, 100.0]],
    # 等权 20 日收益 → heat 的锚点（x = 收益小数，y = heat）
    "mom_anchors": [[-0.15, 5.0], [-0.05, 30.0], [0.0, 50.0], [0.05, 70.0], [0.15, 95.0]],
    "div_extreme": 0.15,          # 分化修正：|divergence_60| ≥ 此值 → 打满降温
    "div_penalty": 20.0,          # 分化修正最大降温点数（heat 下限 = 50 − 该值）
    # ── 分区阈值（★名字必须与 timing_system.py::sentiment_score 的映射键一致）──
    "zone_panic": 20.0, "zone_cold": 40.0, "zone_neutral": 60.0, "zone_warm": 80.0,
    # ── 涨停判定阈值（%，按板块分档；判定用 pct_chg >= 阈值）──
    "limit_thresholds": {"st": 4.8, "gem_star": 19.8, "bj": 29.8, "main": 9.8},
    "snapshot_days": 120,         # 每次生成写多少个逐日快照（= 页面 temp_hist 长度）
    # ★精确剔 B 股（沪 B 900xxx / 深 B 200xxx）；**不要写 "9"**——实测 bars.db 的 9 开头全是
    #   北交所 920xxx（343 只），写 "9" 会把北交所整体剔掉（详见 breadth_local.py 文件头「边界」）
    "exclude_prefixes": ["900", "200"],
    "adjust": "qfq",
    "out_dir": "data/cache/sentiment",
    "vendor_dir": "data/factorpool/output",
    # 共享面板（宽度域）的配置来源：默认与 breadth 域同值，保证两域宇宙一致
    "bar_axes_from_breadth": True,
}

ZONE_PANIC = "恐慌底部"
ZONE_COLD = "偏冷"
ZONE_NEUTRAL = "中性"
ZONE_WARM = "偏热"
ZONE_HOT = "过热"
ZONE_UNKNOWN = "样本不足"

IND_WIDTH = "宽度"
IND_ROTATION = "行业轮动"
IND_LIMIT = "涨停情绪"
IND_MOMENTUM = "动量"
IND_DIVERGENCE = "分化修正"
INDICATORS = (IND_WIDTH, IND_ROTATION, IND_LIMIT, IND_MOMENTUM, IND_DIVERGENCE)


# ══════════════════════════════════════════════════════════════════
# 配置
# ══════════════════════════════════════════════════════════════════
def load_config() -> dict:
    """config/params.yaml::sentiment 覆盖 DEFAULTS（读不到 → 全缺省，不抛错）。

    ★五指标权重做**归一化**并强制只保留 `INDICATORS` 里的键（防止配置里加了个代码不认识的
      指标名导致"权重加起来 1 但实际只用了 4 个"的静默错口径）。
    """
    cfg = dict(DEFAULTS)
    try:
        import yaml
        p = BASE / "config" / "params.yaml"
        if p.exists():
            raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            sec = raw.get("sentiment") or {}
            if isinstance(sec, dict):
                for k, v in sec.items():
                    if v is not None:
                        cfg[k] = v
    except Exception:                                          # noqa: BLE001
        pass
    for k in ("mom_sent_win", "limit_win", "snapshot_days"):
        try:
            cfg[k] = max(1, int(cfg[k]))
        except Exception:                                      # noqa: BLE001
            cfg[k] = DEFAULTS[k]
    for k in ("div_extreme", "div_penalty", "zone_panic", "zone_cold", "zone_neutral", "zone_warm"):
        try:
            cfg[k] = float(cfg[k])
        except Exception:                                      # noqa: BLE001
            cfg[k] = DEFAULTS[k]
    if not isinstance(cfg.get("exclude_prefixes"), (list, tuple)):
        cfg["exclude_prefixes"] = DEFAULTS["exclude_prefixes"]
    for k in ("limit_anchors", "mom_anchors"):
        v = cfg.get(k)
        if not (isinstance(v, (list, tuple)) and len(v) >= 2):
            cfg[k] = DEFAULTS[k]
    if not isinstance(cfg.get("limit_thresholds"), dict):
        cfg["limit_thresholds"] = DEFAULTS["limit_thresholds"]
    w = cfg.get("weights")
    if not isinstance(w, dict):
        w = DEFAULTS["weights"]
    w = {k: float(v) for k, v in w.items() if k in INDICATORS and _pos(v)}
    if not w:
        w = dict(DEFAULTS["weights"])
    tot = sum(w.values())
    cfg["weights"] = {k: w[k] / tot for k in w}
    cfg["weights_normalized"] = True
    return cfg


def _pos(v) -> bool:
    try:
        return float(v) > 0
    except Exception:                                          # noqa: BLE001
        return False


def out_dir(cfg: dict = None) -> Path:
    cfg = cfg or load_config()
    p = Path(str(cfg.get("out_dir") or DEFAULTS["out_dir"]))
    return p if p.is_absolute() else BASE / p


def vendor_dir(cfg: dict = None) -> Path:
    cfg = cfg or load_config()
    p = Path(str(cfg.get("vendor_dir") or DEFAULTS["vendor_dir"]))
    return p if p.is_absolute() else BASE / p


def zone_of(temp, cfg: dict = None) -> str:
    """温度 → 分区（None → 样本不足，**不臆造中性**）。"""
    cfg = cfg or load_config()
    if temp is None:
        return ZONE_UNKNOWN
    try:
        t = float(temp)
    except Exception:                                          # noqa: BLE001
        return ZONE_UNKNOWN
    if t != t:
        return ZONE_UNKNOWN
    if t <= float(cfg["zone_panic"]):
        return ZONE_PANIC
    if t <= float(cfg["zone_cold"]):
        return ZONE_COLD
    if t <= float(cfg["zone_neutral"]):
        return ZONE_NEUTRAL
    if t <= float(cfg["zone_warm"]):
        return ZONE_WARM
    return ZONE_HOT


def formula_text(cfg: dict = None) -> str:
    cfg = cfg or load_config()
    return FORMULA % {"mom_sent_win": int(cfg["mom_sent_win"]),
                      "div_extreme": cfg["div_extreme"], "div_penalty": cfg["div_penalty"]}


# ══════════════════════════════════════════════════════════════════
# 计算
# ══════════════════════════════════════════════════════════════════
def _interp(x, anchors, default=None):
    """分段线性映射（anchors 需按 x 升序；x 为 None/NaN → default）。"""
    import numpy as np
    if x is None:
        return default
    try:
        f = float(x)
    except Exception:                                          # noqa: BLE001
        return default
    if f != f:
        return default
    xs = [float(a[0]) for a in anchors]
    ys = [float(a[1]) for a in anchors]
    return float(np.interp(f, xs, ys))


def _limit_ratio(pct, is_st, cfg: dict):
    """逐日涨停家数占比（(Series ratio, Series n_limit)）。

    阈值按板块分档（`limit_thresholds`）：ST 4.8 / 创业板·科创板（30/68）19.8 /
    北交所（4/8/920）29.8 / 主板 9.8；判定 `pct_chg >= 阈值`。
    **有效票分母** = 当日 `pct_chg` 非空的票（停牌不计，不记 0）。

    ★用 numpy 广播而不是 `DataFrame.ge(Series, axis=1)`：阈值既要按列（板块）又要按位（ST）
      逐元素替换，Series 的 `where` 与 DataFrame 条件无法对齐（实测 `Must specify axis=0 or 1`）。
    """
    import numpy as np
    import pandas as pd

    thr = dict(DEFAULTS["limit_thresholds"])
    thr.update({k: float(v) for k, v in (cfg.get("limit_thresholds") or {}).items() if _pos(v)})
    cols = pct.columns
    pre = pd.Series([str(c).split(".")[0] for c in cols], index=cols)
    base = pd.Series(np.where(pre.str.startswith(("30", "68")), thr["gem_star"],
                     np.where(pre.str.startswith(("4", "8", "92")), thr["bj"], thr["main"])),
                     index=cols).astype(float)
    val = pct.to_numpy(dtype="float64")
    base_arr = np.tile(base.to_numpy(dtype="float64"), (val.shape[0], 1))
    if is_st is not None:
        st = is_st.reindex(index=pct.index, columns=cols).fillna(0).to_numpy()
        base_arr = np.where(st == 1, thr["st"], base_arr)
    ok = ~np.isnan(val)
    hit = (val >= base_arr) & ok
    n_limit = pd.Series(hit.sum(axis=1), index=pct.index)
    valid = pd.Series(ok.sum(axis=1), index=pct.index)
    with np.errstate(divide="ignore", invalid="ignore"):
        ratio = n_limit / valid.replace(0, np.nan)
    return ratio, n_limit


def _heat_frame(pct, is_st, close, bdf, cfg: dict):
    """五指标逐日 heat（DataFrame，每列一个指标名，值 ∈ [0,100] 或 NaN）与辅助列。

    ★`pct`/`close` 必须是**全量面板**（含动量与涨停滚动所需的历史暖机段），
      输出只取 `bdf.index`（逐日快照的日期）——若先按输出日切片再 `shift(20)`，
      前 20 行的动量会被算成 NaN（切片截断历史），是典型的数据静默降级。
    """
    import numpy as np
    import pandas as pd

    idx = bdf.index
    out = pd.DataFrame(index=idx)
    # 1 宽度
    w5 = pd.to_numeric(bdf.get("width5"), errors="coerce") if "width5" in bdf else pd.Series(index=idx)
    out[IND_WIDTH] = w5 * 100.0
    # 2 行业轮动
    ib = pd.to_numeric(bdf.get("ind_breadth_60"), errors="coerce") if "ind_breadth_60" in bdf \
        else pd.Series(index=idx)
    out[IND_ROTATION] = ib * 100.0
    # 3 涨停情绪（近 limit_win 日均值；在全量面板上滚动，再取输出日）
    ratio, n_limit = _limit_ratio(pct, is_st, cfg)
    r = ratio.rolling(int(cfg["limit_win"]), min_periods=1).mean()
    out[IND_LIMIT] = [_interp(v, cfg["limit_anchors"]) for v in r.reindex(idx)]
    # 4 动量：全市场等权 mom_sent_win 日收益（同样在全量面板上算）
    with np.errstate(divide="ignore", invalid="ignore"):
        mom = close / close.shift(int(cfg["mom_sent_win"])) - 1.0
    m = mom.mean(axis=1, skipna=True)
    out[IND_MOMENTUM] = [_interp(v, cfg["mom_anchors"]) for v in m.reindex(idx)]
    # 5 分化修正（恒 ≤ 50：只降温）
    dv = pd.to_numeric(bdf.get("divergence_60"), errors="coerce") if "divergence_60" in bdf \
        else pd.Series(index=idx)
    ext = float(cfg["div_extreme"])
    pen = float(cfg["div_penalty"])
    out[IND_DIVERGENCE] = [None if v is None or v != v
                           else 50.0 - min(1.0, abs(float(v)) / ext) * pen
                           for v in dv.reindex(idx)]
    out["_n_limit"] = n_limit.reindex(idx)
    out["_limit_ratio"] = r.reindex(idx)
    out["_mkt_mom"] = m.reindex(idx)
    return out


def series(days: int = None, end: str = None, cfg: dict = None, _panel: dict = None):
    """市场温度逐日序列（PIT，本地兜底口径）。

    返回 (DataFrame, meta)：
      DataFrame index=交易日(str)，列 temp / temp_raw / zone / components(dict) /
      heat_<指标> / n_limit / limit_ratio / indicators_used / n_used；
      全指标缺数 → temp 为 NaN（JSON 侧写 None）。
      meta: {formula_version, weights, mom_sent_win, limit_win, div_extreme, div_penalty,
             n_codes, n_rows, n_days, calendar_used, start, end, warnings:[...]}
    """
    import numpy as np
    import pandas as pd

    cfg = cfg or load_config()
    if not cfg.get("enabled", True):
        raise ValueError("config::sentiment.enabled=false")
    days = max(1, int(days if days is not None else cfg["snapshot_days"]))
    warnings = []

    # ── 共享面板：与宽度域同一条读取通道（adjust/exclude_prefixes 显式传入，宇宙强制一致）──
    bcfg = B.load_config()
    if cfg.get("bar_axes_from_breadth", True):
        bcfg = dict(bcfg, adjust=cfg.get("adjust", bcfg["adjust"]),
                    exclude_prefixes=list(cfg.get("exclude_prefixes") or bcfg["exclude_prefixes"]))
    cal = B.calendar_days(end=end)
    if end is None:
        end = cal[-1] if cal else ""
    if not end:
        cal_all = B.calendar_days()
        if not cal_all:
            raise ValueError("交易日历不可用（data/cache/sector.db::trading_calendar）")
        end = cal_all[-1]
        cal = cal_all
    need = max(int(bcfg["mom_win"]), int(cfg["mom_sent_win"])) + int(bcfg["width_win"]) + days + 10
    if cal:
        sos = [d for d in cal if d <= end]
        start = sos[-need] if len(sos) > need else sos[0]
    else:
        warnings.append("交易日历不可用 → 回退 bars 自带日期轴（滚动按行推进，可能与官方日历差 1~2 日）")
        start = "2000-01-01"

    p = _panel if _panel is not None else B.panel(start, end, bcfg)
    bdf, bmeta = B.series(days=days, end=end, cfg=bcfg, _panel=p)
    if bmeta.get("warnings"):
        warnings.extend(f"[宽度域] {w}" for w in bmeta["warnings"])
    if not len(bdf):
        raise ValueError("无可用交易日（bars.db 无行情数据）")

    heats = _heat_frame(p["pct_chg"], p.get("is_st"), p["close"], bdf, cfg)
    w = cfg["weights"]
    rows = []
    for d, hrow in heats.iterrows():
        avail = {k: float(hrow[k]) for k in w
                 if k in hrow.index and hrow[k] is not None and float(hrow[k]) == float(hrow[k])}
        if not avail:
            rows.append({"date": str(d), "temp": np.nan, "temp_raw": np.nan,
                         "indicators_used": [], "n_used": 0,
                         "components": {}, "heats": {},
                         "n_limit": hrow.get("_n_limit"), "limit_ratio": hrow.get("_limit_ratio"),
                         "mkt_mom": hrow.get("_mkt_mom")})
            continue
        tot = sum(w[k] for k in avail)
        we = {k: w[k] / tot for k in avail}
        comps = {k: we[k] * (avail[k] - 50.0) for k in avail}
        temp_raw = 50.0 + sum(comps.values())
        rows.append({
            "date": str(d),
            "temp": float(min(100.0, max(0.0, temp_raw))),
            "temp_raw": float(temp_raw),
            "indicators_used": sorted(avail.keys(), key=lambda k: list(w).index(k)),
            "n_used": len(avail),
            "components": comps,
            "heats": avail,
            "n_limit": hrow.get("_n_limit"), "limit_ratio": hrow.get("_limit_ratio"),
            "mkt_mom": hrow.get("_mkt_mom"),
        })
    out = pd.DataFrame(rows).set_index("date")
    out["zone"] = [zone_of(v, cfg) for v in out["temp"]]

    n_full = int((out["n_used"] == len(w)).sum())
    n_none = int((out["n_used"] == 0).sum())
    if n_none:
        warnings.append(f"{n_none} 个交易日**全部指标缺数** → temp 为 null（不臆造中性 50）："
                        f"{list(out.index[out['n_used'] == 0][:5])}")
    if n_full < len(out):
        warnings.append(f"{len(out) - n_full} 个交易日为**部分指标**合成（前段窗口/样本不足）"
                        f"→ 权重在有效指标上重新归一化，`indicators_used` 已如实登记")
    meta = {"formula_version": FORMULA_VERSION, "source": SOURCE, "formula": formula_text(cfg),
            "weights": dict(w), "mom_sent_win": int(cfg["mom_sent_win"]),
            "limit_win": int(cfg["limit_win"]), "div_extreme": float(cfg["div_extreme"]),
            "div_penalty": float(cfg["div_penalty"]),
            "zone_panic": float(cfg["zone_panic"]), "zone_cold": float(cfg["zone_cold"]),
            "zone_neutral": float(cfg["zone_neutral"]), "zone_warm": float(cfg["zone_warm"]),
            "limit_thresholds": dict(DEFAULTS["limit_thresholds"],
                                     **(cfg.get("limit_thresholds") or {})),
            "n_codes": bmeta.get("n_codes"), "n_rows": bmeta.get("n_rows"),
            "n_days": int(len(out)), "calendar_used": bool(cal),
            "start": start, "end": end, "warnings": warnings,
            "breadth_formula_version": bmeta.get("formula_version")}
    return out, meta


def payload(row, date: str, meta: dict, cfg: dict = None) -> dict:
    """单日契约载荷（字段名与供应商契约一致：temp/zone/components/date，另附本地口径元数据）。"""
    cfg = cfg or load_config()
    temp = B._num(row.get("temp"), 2)
    comps = row.get("components") or {}
    heats = row.get("heats") or {}
    return {
        "date": str(date),
        "temp": temp,
        "temp_raw": B._num(row.get("temp_raw"), 2),
        "zone": zone_of(temp, cfg),
        "components": {k: B._num(v, 2) for k, v in comps.items()},
        # ↓ 本地口径的透明化辅助字段（供应商契约里没有，页面/自检可选用）
        "indicator_heat": {k: B._num(v, 2) for k, v in heats.items()},
        "weights": {k: B._num(v, 4) for k, v in (meta.get("weights") or {}).items()},
        "indicators_used": list(row.get("indicators_used") or []),
        "n_used": B._int(row.get("n_used")),
        "n_limit": B._int(row.get("n_limit")),
        "limit_ratio": B._num(row.get("limit_ratio"), 5),
        "n_stocks": None,            # 供应商契约里没有全市场只数，本地口径下由宽度域给 n_total
        "mom_sent_win": int(meta.get("mom_sent_win", cfg["mom_sent_win"])),
        "limit_win": int(meta.get("limit_win", cfg["limit_win"])),
        "zone_thresholds": {k: B._num(meta.get(k), 1) for k in
                            ("zone_panic", "zone_cold", "zone_neutral", "zone_warm")},
        "formula": meta.get("formula"),
        "formula_version": meta.get("formula_version", FORMULA_VERSION),
        "source": SOURCE,
        "source_label": "本地兜底（非供应商 market_emotion_temp 原口径）",
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def latest(cfg: dict = None, end: str = None):
    """算到最新一日并返回 (payload, meta)；供生成器与自检使用。"""
    cfg = cfg or load_config()
    s, meta = series(days=1, end=end, cfg=cfg)
    if not len(s):
        raise ValueError("无可用交易日（bars.db 无行情数据）")
    d = str(s.index[-1])
    return payload(s.iloc[-1], d, meta, cfg), meta


def read_snapshots(cfg: dict = None) -> list:
    """读本地兜底目录的逐日快照（按**文件名日期**升序，不是 mtime）。"""
    cfg = cfg or load_config()
    d = out_dir(cfg)
    if not d.is_dir():
        return []
    out = []
    for p in sorted(d.glob("market_emotion_temp_*.json")):
        stem = p.stem.replace("market_emotion_temp_", "")
        if not (len(stem) == 8 and stem.isdigit()):
            continue
        try:
            j = json.loads(p.read_text(encoding="utf-8"))
        except Exception:                                      # noqa: BLE001
            continue
        out.append({"file": str(p), "name_date": f"{stem[:4]}-{stem[4:6]}-{stem[6:]}", "data": j})
    return out


def read_latest(cfg: dict = None) -> dict:
    """最新一份本地兜底快照（无 → {}）。"""
    snaps = read_snapshots(cfg)
    return snaps[-1]["data"] if snaps else {}


def meta_path(cfg: dict = None) -> Path:
    return out_dir(cfg) / "sentiment_meta.json"


def write_snapshots(days: int = None, end: str = None, cfg: dict = None, _panel: dict = None):
    """生成并落盘逐日快照 + meta（返回 summary dict）。**只写本地兜底目录**。"""
    cfg = cfg or load_config()
    s, meta = series(days=days, end=end, cfg=cfg, _panel=_panel)
    if not len(s):
        raise ValueError("无可用交易日（bars.db 无行情数据）")
    d = out_dir(cfg)
    d.mkdir(parents=True, exist_ok=True)
    written, skipped = [], []
    for dt, row in s.iterrows():
        ds = str(dt)
        f = d / f"market_emotion_temp_{ds.replace('-', '')}.json"
        try:
            old = json.loads(f.read_text(encoding="utf-8")) if f.exists() else None
        except Exception:                                      # noqa: BLE001
            old = None
        new = payload(row, ds, meta, cfg)
        if old:
            _a = {k: v for k, v in old.items() if k != "generated_at"}
            _b = {k: v for k, v in new.items() if k != "generated_at"}
            if _a == _b:
                skipped.append(ds)
                continue
        f.write_text(json.dumps(new, ensure_ascii=False, indent=2), encoding="utf-8")
        written.append(ds)

    last = str(s.index[-1])
    row_last = s.iloc[-1]
    lctd = B.latest_closed_trade_date()
    lag = None
    cal = B.calendar_days(end=lctd) if lctd else []
    if cal and lctd:
        tail = [x for x in cal if x <= lctd]
        if last in tail:
            lag = len(tail) - 1 - tail.index(last)
    mp = meta_path(cfg)
    meta_out = {
        "source": SOURCE, "formula_version": meta["formula_version"], "formula": meta["formula"],
        "latest_trade_day": last,
        "expected_trade_day": lctd or None,
        "lag_days": lag,
        "stale": (lag is None or lag > 0),
        "n_days": int(len(s)), "n_codes": meta.get("n_codes"), "n_rows": meta.get("n_rows"),
        "start": str(s.index[0]), "end": str(s.index[-1]),
        "weights": meta["weights"], "mom_sent_win": meta["mom_sent_win"],
        "limit_win": meta["limit_win"], "div_extreme": meta["div_extreme"],
        "div_penalty": meta["div_penalty"],
        "zone_thresholds": {k: meta[k] for k in ("zone_panic", "zone_cold", "zone_neutral", "zone_warm")},
        "limit_thresholds": meta["limit_thresholds"],
        "calendar_used": meta["calendar_used"],
        "breadth_formula_version": meta.get("breadth_formula_version"),
        "latest_temp": (B._num(row_last.get("temp"), 2) if row_last.get("n_used") else None),
        "latest_zone": (zone_of(row_last.get("temp"), cfg) if row_last.get("n_used") else ZONE_UNKNOWN),
        "latest_n_used": B._int(row_last.get("n_used")),
        "vendor_dir": str(vendor_dir(cfg)), "out_dir": str(d),
        "built_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "warnings": meta["warnings"],
    }
    mp.write_text(json.dumps(meta_out, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"latest": meta_out, "written": written, "skipped": skipped,
            "n_files": len(list(d.glob("market_emotion_temp_????????.json")))}
