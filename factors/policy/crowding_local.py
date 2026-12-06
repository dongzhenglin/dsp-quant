# -*- coding: utf-8 -*-
"""factors/policy/crowding_local.py — 市场拥挤度 · **本机本地兜底**口径（crowding_local_v1）

═══════════════════════════════════════════════════════════════════════════════
一、为什么有这个模块（修「市场拥挤度仪表 待生成」）
═══════════════════════════════════════════════════════════════════════════════
因子页拥挤度仪表（`ui_v2/pages/factors.html`）与择时 KPI / 门户实时条读的字段由
**外部因子池交付件** `data/factorpool/output/crowding_*.json` 派生（`deck/live_api.py`），
而该目录本机从未收到供应商的 crowding 产物（只有本地自产的 manifest/health/daily_scores）
⇒ 仪表长期显示「市场拥挤度 待生成 · 未接入」。

供应商交付通道说明见 `docs/数据说明.md`，本机走**本地兜底**——本模块就是那个兜底口径：
按契约字段名（`crowding_mkt` / `crowding_pctile_252` / `zone` / `n_crowded_stocks` / `date`）
**只发布本地真实可算的数字**，并显式标注 `source="local_fallback"`，绝不冒充供应商产物
（与 `data/factorpool/output/` 供应商目录**物理隔离**，见第四节）。

★纪律（AGENTS.md）：不伪造数字 —— 供应商到场时消费端自动优先用供应商产物（见 live_api 的
  vendor→local 解析顺序），本模块产物**不会**覆盖、也不会写进供应商目录。

═══════════════════════════════════════════════════════════════════════════════
二、口径（crowding_local_v1）
═══════════════════════════════════════════════════════════════════════════════
定义逐日、**PIT 无前视**：

  ① 个股拥挤分位 `p_i(t)` = 个股 i 当日换手率 turn_i(t) 在**其自身过去 window(=252) 个
     交易日** turn 序列中的分位（`rolling(window, min_periods=120).rank(pct=True)`）。
     窗口内有效样本 < min_periods 的票（新股/长期停牌）→ NaN，**不参与也不计 0**。
  ② 市场拥挤度 `crowding_mkt(t)` = 当日**有效票等权平均** p_i(t) ∈ [0,1]。
  ③ `crowding_pctile_252(t)` = crowding_mkt(t) 在**其自身过去 252 个交易日**序列中的分位
     （同样 min_periods 门槛）→ 这是仪表直接显示的「拥挤度分位」，>0.8 过热。
  ④ `n_crowded_stocks(t)` = 当日 p_i(t) ≥ crowded_pct(0.90) 的只数
     （阈值与 `strategy/breakout_confirm.py::CROWDED_TURN_PCT=0.90` 同口径）。

★turn 回填（`turn_backfill`，2026-10-04 实测缺口驱动）：本机 `bars.db` 有 4 个交易日
（2026-09-21/22/23/28）被 `datasource:anchor-scale` 源整段改写为**有 volume、无 turn**
（沪深 6 段实测 2,320 行里 897 行 turn 为 NULL；全市场约 25% 的票）⇒ 直接退化为"用 1,397 只
票代表全市场"。本模块按本仓**已验证的恒等式** `turn = volume/流通股本×100` 回填
（docs/数据说明.md 曾用同式反推流通股本并交叉校验，同一股票跨年比值 1.000），流通股本取
**过去 60 个有效日的隐含股本中位数**（`shift(1)` ⇒ 纯历史、无前视），回填占比逐日写进产物
（`n_imputed` / `imputed_ratio` / `backfill_note`）。**不满足门槛（股本观测不足、回填值 >100%）
一律留 None——宁缺勿造**；上游把 turn 补齐后回填自动退出（真实值优先）。

阈值/窗口/日历**全部来自 `config/params.yaml::crowding`**（AGENTS 架构铁律 2：不写死配置），
本模块只做读取与计算；缺失时用 `DEFAULTS` 兜底且不崩溃。

**为什么用"换手率自身历史分位"而不是别的东西**：本仓既有的拥挤口径就是这个
（`strategy/breakout_confirm.py`「换手率拥挤阈值：近20日换手 > 自身历史 90 分位 → 拥挤」；
`factors/risk/factor_risk.py` 的因子拥挤=60 日波动率历史分位）。本地可算、PIT、无外部依赖，
与供应商的 `crowding_signal` 定义**未必相同**——故一切输出都带 `formula_version` 与
`source=local_fallback`，页面/文档都标注"本地兜底口径"，不宣称等价于供应商 C-10 原口径。

═══════════════════════════════════════════════════════════════════════════════
三、数据与边界
═══════════════════════════════════════════════════════════════════════════════
· 真源：`bars.db::daily_bar(adjust='qfq')` 的 `turn` 列（turn 全量可用：全库 99.57%、逐年 ≥97.7%，
  见 `docs/数据说明.md`「turn 覆盖率实测更正」）。
· 宇宙：qfq 域内的个股；`exclude_prefixes`（默认 `["9"]`）剔除**沪市 B 股 900 段**
  （B 股不在 A 股口径内，本仓其它资产口径同样不含 900/200 段）。停牌日 turn 缺/0 → 视为无效样本。
· 交易日轴：按 `sector.db::trading_calendar(is_trading_day=1)` 重建后再 rolling（**不是**按系统日期），
  日历不可用时回落到 bars 自带日期（并在 warnings 里如实登记）。
· 物理边界：pctile 需 ≥min_periods(120) 个历史交易日，故**序列最前面的 120 个交易日没有分位**
（不是 0、不是 1 —— 一律 None）；窗口越长、越早的日期样本越薄，属设计内的诚实缺口。
· 容量：本机实测（2026-10-04）读 ≈600 个交易日 × 5,580 只 ≈ 3.3e6 行 ≈ 20~40s，
  内存峰值 ≈ 150 MB（只透视 turn 一列）。

═══════════════════════════════════════════════════════════════════════════════
四、产物与消费
═══════════════════════════════════════════════════════════════════════════════
生成（`scripts/build_crowding_cache.py`）→ 写入 **本地兜底目录** `data/cache/crowding/`：

    crowding_<YYYYMMDD>.json   逐日快照（契约字段 + 口径/来源元数据），一天一个文件
    crowding_meta.json         覆盖度元数据（latest_trade_day / stale / formula_version / n_days）

消费（`deck/live_api.py::_crowding_source()`）：**先供应商** `data/factorpool/output/crowding_*.json`，
没有才用本地兜底目录；两条通道都不存在才走既有的 `_pending_fields` 显式待生成提示。

    python scripts/build_crowding_cache.py --days 120      # 生成/刷新（含 120 日历史序列）
    python scripts/build_crowding_cache.py --status        # 只读查看当前状态

═══════════════════════════════════════════════════════════════════════════════
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent.parent

FORMULA_VERSION = "crowding_local_v1"
SOURCE = "local_fallback"
FORMULA = ("crowding_mkt = 等权平均_i rank_pct(turn_i, 自身过去%(window)d 交易日)；"
           "crowding_pctile_252 = rank_pct(crowding_mkt, 自身过去%(window)d 交易日)；"
           "n_crowded_stocks = #{p_i >= %(crowded_pct)s}")

# 缺省配置（config/params.yaml::crowding 缺失时使用；不设阈值逻辑在代码里，只做兜底）
DEFAULTS = {
    "enabled": True,
    "window": 252,           # 自身历史窗口（交易日）
    "min_periods": 120,      # 窗口内最少有效样本（不足 → None，不计 0）
    "crowded_pct": 0.90,     # 个股拥挤阈值（与 breakout_confirm.CROWDED_TURN_PCT 同口径）
    "zone_hot": 0.80,        # 分位 ≥ 此值 → 过热
    "zone_warm": 0.60,       # 分位 ≥ 此值 → 偏高
    "zone_cold": 0.20,       # 分位 ≤ 此值 → 冷清
    "snapshot_days": 120,    # 每次生成写多少个逐日快照（决定 crowd_hist 长度）
    "exclude_prefixes": ["9"],
    "out_dir": "data/cache/crowding",
    "vendor_dir": "data/factorpool/output",
    "adjust": "qfq",
    # ── turn 回填（★2026-10-04 实测缺口：部分交易日源为 datasource:anchor-scale，有 volume 无 turn）
    #   turn = volume / 流通股本 × 100 是本仓**已验证的恒等式**（docs/数据说明.md 用它反推流通股本做
    #   交叉校验，同一股票跨年比值 1.000）。故此处在 turn 缺失而 volume 在时按该式回填，流通股本取
    #   **过去 fs_window 个有效日的隐含股本中位数**（shift(1)，纯历史、无前视），并把回填占比写进产物。
    "turn_backfill": True,
    "fs_window": 60,         # 隐含流通股本的中位数窗口（交易日）
    "fs_min_obs": 5,         # 至少要几个隐含股本观测才允许回填
    "turn_max": 100.0,       # 回填值上限（%）：超过即视为股本估计不可信 → 不回填（宁缺勿造）
}

ZONE_HOT = "过热"
ZONE_WARM = "偏高"
ZONE_NEUTRAL = "中性"
ZONE_COLD = "冷清"
ZONE_UNKNOWN = "样本不足"


# ══════════════════════════════════════════════════════════════════
# 配置
# ══════════════════════════════════════════════════════════════════
def load_config() -> dict:
    """config/params.yaml::crowding 覆盖 DEFAULTS（读不到 → 全缺省，不抛错）。"""
    cfg = dict(DEFAULTS)
    try:
        import yaml
        p = BASE / "config" / "params.yaml"
        if p.exists():
            raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            sec = raw.get("crowding") or {}
            if isinstance(sec, dict):
                for k, v in sec.items():
                    if v is not None:
                        cfg[k] = v
    except Exception:                                          # noqa: BLE001
        pass
    # 数值护栏：窗口/样本门槛必须为正整数，阈值必须落在 (0,1)
    for k, lo in (("window", 20), ("min_periods", 20), ("snapshot_days", 1)):
        try:
            cfg[k] = max(int(lo), int(cfg[k]))
        except Exception:                                      # noqa: BLE001
            cfg[k] = DEFAULTS[k]
    if cfg["min_periods"] > cfg["window"]:
        cfg["min_periods"] = cfg["window"]
    for k in ("crowded_pct", "zone_hot", "zone_warm", "zone_cold"):
        try:
            cfg[k] = float(cfg[k])
        except Exception:                                      # noqa: BLE001
            cfg[k] = DEFAULTS[k]
    if not isinstance(cfg.get("exclude_prefixes"), (list, tuple)):
        cfg["exclude_prefixes"] = DEFAULTS["exclude_prefixes"]
    return cfg


def out_dir(cfg: dict = None) -> Path:
    cfg = cfg or load_config()
    p = Path(str(cfg.get("out_dir") or DEFAULTS["out_dir"]))
    return p if p.is_absolute() else BASE / p


def vendor_dir(cfg: dict = None) -> Path:
    cfg = cfg or load_config()
    p = Path(str(cfg.get("vendor_dir") or DEFAULTS["vendor_dir"]))
    return p if p.is_absolute() else BASE / p


def zone_of(pctile, cfg: dict = None) -> str:
    """分位 → 分区（None → 样本不足，**不臆造中性**）。"""
    cfg = cfg or load_config()
    if pctile is None:
        return ZONE_UNKNOWN
    try:
        p = float(pctile)
    except Exception:                                          # noqa: BLE001
        return ZONE_UNKNOWN
    if p != p:                                                 # NaN
        return ZONE_UNKNOWN
    if p >= float(cfg["zone_hot"]):
        return ZONE_HOT
    if p >= float(cfg["zone_warm"]):
        return ZONE_WARM
    if p <= float(cfg["zone_cold"]):
        return ZONE_COLD
    return ZONE_NEUTRAL


def formula_text(cfg: dict = None) -> str:
    cfg = cfg or load_config()
    return FORMULA % {"window": int(cfg["window"]), "crowded_pct": cfg["crowded_pct"]}


# ══════════════════════════════════════════════════════════════════
# 交易日历（★不用系统日期：与 AGENTS 边界 7 同口径）
# ══════════════════════════════════════════════════════════════════
def calendar_days(start: str = None, end: str = None) -> list:
    """`sector.db::trading_calendar` 的交易日（升序）。读不到 → []，调用方回退 bars 日期。"""
    db = BASE / "data" / "cache" / "sector.db"
    if not db.exists():
        return []
    try:
        from data.ro_connect import connect_ro
        con = connect_ro(db, timeout=30)
        try:
            sql = "SELECT DISTINCT date FROM trading_calendar WHERE is_trading_day=1"
            args = []
            if start:
                sql += " AND date>=?"
                args.append(str(start).replace("-", ""))
            if end:
                sql += " AND date<=?"
                args.append(str(end).replace("-", ""))
            rows = [r[0] for r in con.execute(sql + " ORDER BY date", args)]
        finally:
            con.close()
    except Exception:                                          # noqa: BLE001
        return []
    out = []
    for d in rows:
        s = str(d)
        if len(s) == 8 and s.isdigit():
            out.append(f"{s[:4]}-{s[4:6]}-{s[6:]}")
        elif len(s) >= 10:
            out.append(s[:10])
    return out


def latest_closed_trade_date() -> str:
    """最近一个已收盘交易日（交易日历派生；读不到 → ''，**不猜**）。"""
    try:
        from data.cnequity_source import latest_closed_trade_date as _lctd
        return _lctd() or ""
    except Exception:                                          # noqa: BLE001
        return ""


# ══════════════════════════════════════════════════════════════════
# 计算
# ══════════════════════════════════════════════════════════════════
def _read_bars(start: str, end: str, cfg: dict):
    """读 bars.db(adjust) 的 (code,date,turn,volume) → 长表 DataFrame（只读、只取所需列）。"""
    import pandas as pd
    from data.ro_connect import connect_ro

    db = BASE / "data" / "cache" / "bars.db"
    if not db.exists():
        raise FileNotFoundError(f"行情库缺失：{db}")
    where = ["adjust=?", "date>=?", "date<=?"]
    args = [str(cfg["adjust"]), str(start), str(end)]
    sql = ("SELECT code, date, turn, volume FROM daily_bar WHERE " + " AND ".join(where))
    con = connect_ro(db, timeout=120)
    try:
        df = pd.read_sql(sql, con, params=args)
    finally:
        con.close()
    if df.empty:
        raise ValueError(f"bars.db 在 {start}~{end} 无 {cfg['adjust']} 数据")
    for p in cfg.get("exclude_prefixes") or []:
        df = df[~df["code"].astype(str).str.startswith(str(p))]
    return df


def _backfill_turn(turn, volume, cfg: dict):
    """turn 缺失（NULL/≤0）而 volume 在时，按 `turn = volume/流通股本×100` 回填。

    流通股本取**过去 fs_window 个有效日**的隐含股本中位数（`.shift(1)` ⇒ 纯历史、无前视）。
    返回 (turn_filled, imp_mask)；**不满足门槛一律留 NaN**（宁缺勿造）。
    """
    import numpy as np

    imp_mask = turn.notna() & False                        # 全 False 的同形布尔表
    if not cfg.get("turn_backfill", True):
        return turn, imp_mask
    with np.errstate(divide="ignore", invalid="ignore"):
        fs = volume / (turn / 100.0)                       # 隐含流通股本（turn>0 且 volume>0 处有效）
    fs_hat = (fs.rolling(int(cfg["fs_window"]), min_periods=int(cfg["fs_min_obs"]))
                .median().shift(1))
    with np.errstate(divide="ignore", invalid="ignore"):
        imp = volume / (fs_hat / 100.0)
    need = turn.isna() & volume.notna() & fs_hat.notna() & (fs_hat > 0)
    imp = imp.where(need & (imp > 0) & (imp <= float(cfg["turn_max"])))
    imp_mask = imp.notna()
    return turn.where(turn.notna(), imp), imp_mask


def series(days: int = None, end: str = None, cfg: dict = None, progress=None):
    """拥挤度逐日序列（PIT，本地兜底口径）。

    返回 (DataFrame, meta)：
      DataFrame index=交易日(str)，列 crowding_mkt / crowding_pctile_252 /
      n_crowded_stocks / n_stocks / n_imputed / imputed_ratio / zone；
      分位样本不足的行 pctile 为 NaN（JSON 侧写 None）。
      meta: {formula_version, window, min_periods, crowded_pct, n_codes, n_days,
             calendar_used, turn_backfill, backfill_days, warnings:[...]}
    """
    import numpy as np
    import pandas as pd

    cfg = cfg or load_config()
    days = int(days if days is not None else cfg["snapshot_days"])
    days = max(1, days)
    window = int(cfg["window"])
    minp = int(cfg["min_periods"])
    warnings = []

    cal = calendar_days(end=end)
    if end is None:
        end = cal[-1] if cal else ""
    if not end:
        cal_all = calendar_days()
        if not cal_all:
            raise ValueError("交易日历不可用（data/cache/sector.db::trading_calendar）")
        end = cal_all[-1]
        cal = cal_all
    # 需要的交易日数：window（算个股分位）+ window（算分位序列）+ days（输出）+ 回填窗口 + 余量
    need = window + window + days + int(cfg["fs_window"]) + 10
    if cal:
        sos = [d for d in cal if d <= end]
        start = sos[-need] if len(sos) > need else sos[0]
    else:
        warnings.append("交易日历不可用 → 回退 bars 自带日期轴（rolling 按行推进，可能与官方日历差 1~2 日）")
        start = "2000-01-01"

    df = _read_bars(start, end, cfg)
    turn = df.pivot_table(index="date", columns="code", values="turn", aggfunc="last").sort_index()
    vol = df.pivot_table(index="date", columns="code", values="volume", aggfunc="last").sort_index()
    vol = vol.reindex(index=turn.index, columns=turn.columns)
    turn = turn.where(turn > 0)                    # 停牌/缺数（NULL、0）→ 无效样本，不计 0
    vol = vol.where(vol > 0)
    n_codes = int(turn.shape[1])

    if cal:
        axis = [d for d in cal if start <= d <= end]
        turn = turn.reindex(axis)
        vol = vol.reindex(axis)
    else:
        axis = list(turn.index)
    if len(turn) < window + minp:
        warnings.append(f"可用交易日仅 {len(turn)} 个 < window+min_periods（{window}+{minp}）"
                        f" ⇒ 分位样本不足，pctile 会为空（不是缺陷，是样本门槛）")

    # turn 回填（缺 turn 有 volume 的日子；见 _backfill_turn 与 DEFAULTS 注释）
    turn, imp_mask = _backfill_turn(turn, vol, cfg)

    rank = turn.rolling(window, min_periods=minp).rank(pct=True)
    mkt = rank.mean(axis=1, skipna=True)
    used = rank.notna()
    n_stk = used.sum(axis=1)
    n_crowd = (rank >= float(cfg["crowded_pct"])).sum(axis=1)
    n_imp_used = (used & imp_mask).sum(axis=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        imp_ratio = (n_imp_used / n_stk.replace(0, np.nan))
    pct = mkt.rolling(window, min_periods=minp).rank(pct=True)

    out = pd.DataFrame({
        "crowding_mkt": mkt,
        "crowding_pctile_252": pct,
        "n_crowded_stocks": n_crowd.astype("int64"),
        "n_stocks": n_stk.astype("int64"),
        "n_imputed": n_imp_used.astype("int64"),
        "imputed_ratio": imp_ratio,
    })
    out = out[out["n_stocks"] > 0].tail(days)
    out["zone"] = [zone_of(v, cfg) for v in out["crowding_pctile_252"]]
    # 有效票覆盖度体检（换手率缺日/停牌潮会让 n_stocks 掉档，如实告警不当缺陷）
    if len(out):
        med = float(out["n_stocks"].median())
        low = out[out["n_stocks"] < med * 0.5]
        if len(low):
            warnings.append(f"{len(low)} 个交易日有效票 < 中位数一半（{med:.0f}）→ "
                            f"该日 crowding_mkt 样本偏薄：{list(low.index[:5])}")
        bf = out[out["n_imputed"] > 0]
        if len(bf):
            warnings.append(
                f"{len(bf)} 个交易日含换手率回填（bars.db 该日源缺 turn，按 volume/流通股本 恒等式回填、"
                f"无前视）：最大回填占比 {bf['imputed_ratio'].max():.1%}，"
                f"日期 {list(bf.index[:6])}")
    meta = {"formula_version": FORMULA_VERSION, "source": SOURCE, "formula": formula_text(cfg),
            "window": window, "min_periods": minp, "crowded_pct": float(cfg["crowded_pct"]),
            "n_codes": n_codes, "n_days": int(len(out)), "calendar_used": bool(cal),
            "turn_backfill": bool(cfg.get("turn_backfill", True)),
            "backfill_days": int((out["n_imputed"] > 0).sum()) if len(out) else 0,
            "warnings": warnings, "start": start, "end": end}
    return out, meta


def _num(v, nd=4):
    """float → 可 JSON 化的数值（NaN/inf → None；**绝不 fillna(0)**）。"""
    try:
        f = float(v)
    except Exception:                                          # noqa: BLE001
        return None
    if f != f or f in (float("inf"), float("-inf")):
        return None
    return round(f, nd)


def payload(row, date: str, meta: dict, cfg: dict = None) -> dict:
    """单日契约载荷（字段名与供应商契约一致：crowding_mkt/crowding_pctile_252/zone/
    n_crowded_stocks/date，另附本地口径元数据）。"""
    cfg = cfg or load_config()
    pct = _num(row.get("crowding_pctile_252"))
    n_imp = int(row.get("n_imputed") or 0)
    imp_ratio = _num(row.get("imputed_ratio"), 4)
    bull = {
        "date": str(date),
        "crowding_mkt": _num(row.get("crowding_mkt")),
        "crowding_pctile_252": pct,
        "zone": zone_of(pct, cfg),
        "n_crowded_stocks": int(row.get("n_crowded_stocks") or 0),
        "n_stocks": int(row.get("n_stocks") or 0),
        "n_imputed": n_imp,
        "imputed_ratio": imp_ratio,
        "window": int(meta.get("window", cfg["window"])),
        "min_periods": int(meta.get("min_periods", cfg["min_periods"])),
        "crowded_pct": float(meta.get("crowded_pct", cfg["crowded_pct"])),
        "formula": meta.get("formula"),
        "formula_version": meta.get("formula_version", FORMULA_VERSION),
        "source": SOURCE,
        "source_label": "本地兜底（非供应商 C-10 原口径）",
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    if n_imp > 0:
        bull["backfill_note"] = (f"该日换手率含回填 {(imp_ratio or 0):.1%}（{n_imp}/"
                                 f"{bull['n_stocks']} 只；bars.db 该日源缺 turn，"
                                 f"按 volume/流通股本 恒等式、仅用历史股本估计）")
    if meta.get("warnings"):
        bull["warnings"] = list(meta["warnings"])
    return bull


def latest(cfg: dict = None, end: str = None):
    """算到最新一日并返回 (payload, meta)；供生成器与自检使用。"""
    cfg = cfg or load_config()
    s, meta = series(days=1, end=end, cfg=cfg)
    if not len(s):
        raise ValueError("无可用交易日（bars.db 无换手率数据）")
    d = str(s.index[-1])
    return payload(s.iloc[-1], d, meta, cfg), meta


def read_snapshots(cfg: dict = None) -> list:
    """读本地兜底目录的逐日快照（按**文件名日期**升序，不是 mtime），供自检/状态输出。"""
    cfg = cfg or load_config()
    d = out_dir(cfg)
    if not d.is_dir():
        return []
    out = []
    for p in sorted(d.glob("crowding_*.json")):
        stem = p.stem.replace("crowding_", "")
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
    return out_dir(cfg) / "crowding_meta.json"


def write_snapshots(days: int = None, end: str = None, cfg: dict = None, progress=None):
    """生成并落盘逐日快照 + meta（返回 summary dict）。**只写本地兜底目录**。"""
    cfg = cfg or load_config()
    s, meta = series(days=days, end=end, cfg=cfg, progress=progress)
    if not len(s):
        raise ValueError("无可用交易日（bars.db 无换手率数据）")
    d = out_dir(cfg)
    d.mkdir(parents=True, exist_ok=True)
    written, skipped = [], []
    for dt, row in s.iterrows():
        ds = str(dt)
        f = d / f"crowding_{ds.replace('-', '')}.json"
        # 幂等：内容一致（同日同口径同值）就不重写 mtime——避免"每次跑都像新数据"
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

    last = s.index[-1]
    row_last = s.iloc[-1]
    lctd = latest_closed_trade_date()
    lag = None
    cal = calendar_days(end=lctd) if lctd else []
    if cal and lctd:
        tail = [x for x in cal if x <= lctd]
        if str(last) in tail:
            lag = len(tail) - 1 - tail.index(str(last))
    mp = meta_path(cfg)
    meta_out = {
        "source": SOURCE, "formula_version": meta["formula_version"], "formula": meta["formula"],
        "latest_trade_day": str(last),
        "expected_trade_day": lctd or None,
        "lag_days": lag,
        "stale": (lag is None or lag > 0),
        "n_days": int(len(s)), "n_codes": meta["n_codes"],
        "start": str(s.index[0]), "end": str(s.index[-1]),
        "window": meta["window"], "min_periods": meta["min_periods"],
        "crowded_pct": meta["crowded_pct"], "calendar_used": meta["calendar_used"],
        "turn_backfill": meta.get("turn_backfill", False),
        "backfill_days": meta.get("backfill_days", 0),
        "latest_n_stocks": int(row_last.get("n_stocks") or 0),
        "latest_n_imputed": int(row_last.get("n_imputed") or 0),
        "latest_imputed_ratio": _num(row_last.get("imputed_ratio"), 4),
        "vendor_dir": str(vendor_dir(cfg)), "out_dir": str(d),
        "built_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "warnings": meta["warnings"],
    }
    mp.write_text(json.dumps(meta_out, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"latest": meta_out, "written": written, "skipped": skipped,
            "n_files": len(list(d.glob("crowding_????????.json")))}
