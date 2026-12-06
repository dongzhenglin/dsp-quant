# -*- coding: utf-8 -*-
"""factors/policy/breadth_local.py — 市场宽度 · **本机本地兜底**口径（breadth_local_v1）

═══════════════════════════════════════════════════════════════════════════════
一、为什么有这个模块（修「门户实时条 / 择时面板 宽度 未显示值」）
═══════════════════════════════════════════════════════════════════════════════
择时面板 `ui_v2/pages/pitch.html` 的「行业宽度」KPI、风格状态块的 `行业宽度/分化` 两行，
以及门户实时条 `deck/live_ticker.js` 的「宽度」条目，全部读 `deck/live_api.py::live_timing_dash()`
的 `width_hist`（= `market_snapshot_ext_*.json` 的 `width5` 逐日序列）——而该产物由**外部因子池**
交付（`data/factorpool/output/market_snapshot_ext_*.json`），本机从未收到
（实测 2026-10-04：该目录只有本仓自产的 manifest / health / daily_scores / ui_data）
⇒ `width_hist` 恒空、`width5` / `ind_breadth_60` / `divergence_60` 全 None
⇒ 页面永久显示裸 `—` / `待生成`，且 `live_alerts` / `live_brief` 的「大小盘分化」提示整条静默消失。

本模块按本仓既有纪律（与 `factors/policy/crowding_local.py` **同一条**）给宽度做**本地兜底**：
用**仓库自己的行情库**算出契约字段（`width5` / `ind_breadth_60` / `divergence_60` / `mkt_mom60`），
写到**本地兜底目录** `data/cache/breadth/`，并显式标注 `source="local_fallback"`——
**绝不冒充供应商产物**，供应商交付件到场时消费端自动优先（见 `deck/live_api.py` 的 vendor→local 解析顺序）。

★纪律（AGENTS.md「不伪造数字」）：目录**物理隔离**（不写供应商目录）；缺数据一律留 None，
**不 fillna(0)**（NULL = 上游没给，填 0 会造出假序列）。

═══════════════════════════════════════════════════════════════════════════════
二、口径（breadth_local_v1）
═══════════════════════════════════════════════════════════════════════════════
逐日、**PIT 无前视**；全部窗口/阈值来自 `config/params.yaml::breadth`（代码只读配置）：

  ① 个股宽度 `width5(t)`（契约字段名沿用供应商 `width5`）
     = 最近 `width_win`(=5) 个交易日「**上涨家数占比**」的算术均值 ∈ [0,1]
       `上涨家数占比(t) = #{pct_chg>0} / #{当日有 pct_chg 的有效票}`
     · 有效票口径：`bars.db::daily_bar(adjust='qfq')` 当日有行且 `pct_chg` 非空；
       停牌日无行/无值 ⇒ **不计入分母**（不是记 0 —— 记 0 会平白压低宽度）。
     · 方向：**数值越低越恐慌**（本仓实证 H5b：宽度极弱 <0.35 = 未来 +11.9%），与页面
       `ui_v2/pages/pitch.html` 的「<0.2 恐慌底部」提示同一方向。

  ② 行业宽度 `ind_breadth_60(t)`
     = **申万一级行业**中「近 `ind_mom_win`(=60) 个交易日收益 > 0」的行业占比 ∈ [0,1]
       （本仓既有权威口径：`ui_v2/pages/help.html`「宽度（15%） 行业宽度（60 日动量>0 行业占比，
        <20% 恐慌底部）」）
     · 行业归属按 **PIT** 取：`sw_industry.db::sw_industry_history` 中 `start_date <= t` 的**最后一次**
       分类（该表 `_lineage` 明确用途就是「消除 ind_* 因子的行业前视偏差」，故本模块用
       `merge_asof` 逐日取而不是取最新一次）。
     · 成分股 < `ind_min_members`(=5) 的行业**不计入**（该表有 1~4 只的极小行业，均值无意义）。
     · 个股动量用 `bars.db(adjust='qfq')` 的 `close/close.shift(60)-1`；无行业归属的票不进行业口径。

  ③ 全市场等权动量 `mkt_mom60(t)` = 当日有效票 `mom_win`(=60) 日收益的**等权平均**（小数）。

  ④ 大小盘分化 `divergence_60(t)` = **流通市值前 `top_n`(=50) 只**等权 60 日收益 − 全市场等权 60 日收益
     （与 `factors/policy/timing_system.py::_style_state` 的方向约定一致：**>0 = 大盘强、<0 = 小盘强**）
     · 盘子用 `hist_mv.db::hist_mv(month, code, circ_mv)`（**月度流通市值、2000-01 起、单位亿元**，
       见 AGENTS.md 边界 12）；按 PIT 取 `month <= t` 的**最近月份**（不取未来月），
       产物里写 `mv_month` 供核对。

阈值/窗口/目录**全部来自 `config/params.yaml::breadth`**（AGENTS 架构铁律 2：不写死配置），
缺失时用 `DEFAULTS` 兜底且不崩溃。

★**与供应商口径的关系**：供应商 `market_snapshot_ext_*.json` 的 `width5` / `ind_breadth_60` /
`divergence_60` 是**外部因子池**产物（叠加了本机看不到的行业轮动/风格模型与实证阈值）。
本模块只保证**字段名、方向与量纲一致**（都能被 `timing_system.py::breadth_score/_style_state`
与页面直接消费），**不宣称数值等价**——故产物一律带 `formula_version` 与 `source=local_fallback`。

═══════════════════════════════════════════════════════════════════════════════
三、数据与边界
═══════════════════════════════════════════════════════════════════════════════
· 真源：`bars.db::daily_bar(adjust='qfq')`（code 带后缀 `'000001.SZ'`，见 AGENTS 边界 4）。
· 宇宙：`exclude_prefixes`（默认 `["900","200"]`）剔**沪 B 900 段 + 深 B 200 段**（A 股口径）。
  ★★**本机实测更正（2026-10-04，`_tmp_probe_prefix.py`）**：`bars.db` **根本没有 B 股**
  （`900`/`200` 开头**各 0 只**），而 `9` 开头**全部是北交所 `920xxx`（343 只）** ⇒ 本仓既有
  `crowding_local.DEFAULTS["exclude_prefixes"]=["9"]` 的本意是"剔沪市 B 股"，**实际剔掉的是整个北交所**
  （本域**不沿用**该写法，改为精确前缀；crowding 域的既有口径与产物**本次不动**，差异在此登记）。
  ⇒ 本域宇宙 = `bars.db` 全量（沪深主板/创业板/科创板 **+ 北交所 343 只**），实测最新日 **5,554 只**
  （剔 B 股为 no-op，保留该配置是为了"B 股一旦入库就自动生效"）。
· 交易日轴：按 `sector.db::trading_calendar(is_trading_day=1)` 重建后再 rolling（**不是**系统日期，
  与 AGENTS 边界 7 同口径）；日历不可用 → 回落到 bars 自带日期并在 `warnings` 里如实登记。
· 物理边界：`mom_win`(=60) 日动量需 60 个历史交易日、`width5` 需 5 个 ⇒ **序列最前面
  `mom_win` 个交易日没有 `mkt_mom60`/`divergence_60`/`ind_breadth_60`**（一律 None，不是 0）；
  行业动量还额外要求当日该行业有效成分 ≥ `ind_min_members`，样本不足 → 该行业当日**不参与**
  （分母是"当日合格的行业数"，不是固定 31/38）。
· 容量：本机实测（2026-10-04）读 ≈ 250 个交易日 × 5,554 只 ≈ 1.4e6 行 ≈ 15~30s，
  `merge_asof` 只对**输出日**做（默认 120 天）⇒ 行业口径的额外开销 ≈ 1~2s。

═══════════════════════════════════════════════════════════════════════════════
四、产物与消费
═══════════════════════════════════════════════════════════════════════════════
生成（`scripts/build_breadth_cache.py`）→ 写入 **本地兜底目录** `data/cache/breadth/`：

    market_snapshot_ext_<YYYYMMDD>.json   逐日快照（契约字段 + 口径/来源元数据），一天一个文件
    breadth_meta.json                     覆盖度元数据（latest_trade_day / stale / formula_version / n_days）

消费（`deck/live_api.py::_breadth_files()/_breadth_latest()`）：**先供应商**
`data/factorpool/output/market_snapshot_ext*.json`，没有才用本地兜底目录；两条通道都不存在才走
既有的 `_pending_fields` 显式「待生成 + 修复命令」提示（不静默留空）。

    python -X utf8 scripts/build_breadth_cache.py --days 120   # 生成/刷新
    python -X utf8 scripts/build_breadth_cache.py --status     # 只读查看当前状态

═══════════════════════════════════════════════════════════════════════════════
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent.parent

FORMULA_VERSION = "breadth_local_v1"
SOURCE = "local_fallback"
FORMULA = ("width5 = 近 %(width_win)d 个交易日上涨家数占比的均值；"
           "ind_breadth_60 = 申万一级行业中近 %(ind_mom_win)d 日动量>0 的行业占比"
           "（成分≥%(ind_min_members)d 只才计入，行业归属按 start_date PIT）；"
           "mkt_mom60 = 全市场等权 %(mom_win)d 日收益；"
           "divergence_60 = 流通市值前 %(top_n)d 只等权 %(mom_win)d 日收益 − mkt_mom60")

# 缺省配置（config/params.yaml::breadth 缺失时使用；阈值不放代码逻辑里，只做兜底）
DEFAULTS = {
    "enabled": True,
    "width_win": 5,               # ① 个股宽度：近 N 个交易日上涨家数占比的均值
    "ind_mom_win": 60,            # ② 行业宽度：申万一级近 N 日动量 > 0 的行业占比
    "ind_min_members": 5,         # ② 行业最少有效成分（少于此不计入）
    "mom_win": 60,                # ③④ 动量窗口（mkt_mom60 / divergence_60 共用）
    "top_n": 50,                  # ④ 大盘代理：流通市值前 N 只
    "snapshot_days": 120,         # 每次生成写多少个逐日快照（= 页面 width_hist 长度）
    # ★精确剔 B 股：沪 B `900xxx` / 深 B `200xxx`（**不要写 "9"** —— 见文件头「边界」：
    #   实测 bars.db 里 `9` 开头全是**北交所 920xxx（343 只）**，写 "9" 会把北交所整体剔掉）
    "exclude_prefixes": ["900", "200"],
    "adjust": "qfq",
    "out_dir": "data/cache/breadth",              # 本地兜底产物目录（供应商目录不写）
    "vendor_dir": "data/factorpool/output",       # 供应商交付目录（只读优先）
    "mv_db": "data/cache/hist_mv.db",
    "mv_table": "hist_mv",
    "industry_db": "data/cache/sw_industry.db",
    "industry_table": "sw_industry_history",
    "industry_level": "l1_code",                  # 申万一级
}


# ══════════════════════════════════════════════════════════════════
# 配置
# ══════════════════════════════════════════════════════════════════
def load_config() -> dict:
    """config/params.yaml::breadth 覆盖 DEFAULTS（读不到 → 全缺省，不抛错）。"""
    cfg = dict(DEFAULTS)
    try:
        import yaml
        p = BASE / "config" / "params.yaml"
        if p.exists():
            raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            sec = raw.get("breadth") or {}
            if isinstance(sec, dict):
                for k, v in sec.items():
                    if v is not None:
                        cfg[k] = v
    except Exception:                                          # noqa: BLE001
        pass
    # 数值护栏：窗口必须为正整数
    for k in ("width_win", "ind_mom_win", "ind_min_members", "mom_win", "top_n", "snapshot_days"):
        try:
            cfg[k] = max(1, int(cfg[k]))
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


def formula_text(cfg: dict = None) -> str:
    cfg = cfg or load_config()
    return FORMULA % {"width_win": int(cfg["width_win"]), "ind_mom_win": int(cfg["ind_mom_win"]),
                      "ind_min_members": int(cfg["ind_min_members"]),
                      "mom_win": int(cfg["mom_win"]), "top_n": int(cfg["top_n"])}


# ══════════════════════════════════════════════════════════════════
# 交易日历（★不用系统日期：与 AGENTS 边界 7 同口径）
# ══════════════════════════════════════════════════════════════════
def calendar_days(start: str = None, end: str = None) -> list:
    """`sector.db::trading_calendar` 的交易日（升序，YYYY-MM-DD）。读不到 → []，调用方回退 bars 日期。"""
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
# 读取（只读、只取所需列）
# ══════════════════════════════════════════════════════════════════
def panel(start: str, end: str, cfg: dict = None) -> dict:
    """读 bars.db 的宽度面板 → {close, pct_chg, is_st, volume(未用), dates, codes, n_rows}。

    ★公开给 `factors/policy/sentiment_local.py` 复用**同一次读**（温度也吃这张面板）。
    只取 4 列，避免把 amount/turn 等无关列拉进内存。
    """
    import pandas as pd

    cfg = cfg or load_config()
    db = BASE / "data" / "cache" / "bars.db"
    if not db.exists():
        raise FileNotFoundError(f"行情库缺失：{db}")
    from data.ro_connect import connect_ro

    sql = ("SELECT code, date, close, pct_chg, is_st FROM daily_bar "
           "WHERE adjust=? AND date>=? AND date<=?")
    con = connect_ro(db, timeout=180)
    try:
        df = pd.read_sql(sql, con, params=[str(cfg["adjust"]), str(start), str(end)])
    finally:
        con.close()
    if df.empty:
        raise ValueError(f"bars.db 在 {start}~{end} 无 {cfg['adjust']} 数据")
    for p in cfg.get("exclude_prefixes") or []:
        df = df[~df["code"].astype(str).str.startswith(str(p))]
    if df.empty:
        raise ValueError(f"bars.db 在 {start}~{end} 剔除 B 股后为空")

    def _piv(col, agg="last"):
        return df.pivot_table(index="date", columns="code", values=col,
                              aggfunc=agg).sort_index()

    close = _piv("close")
    pct = _piv("pct_chg")
    is_st = _piv("is_st", "max")
    return {"close": close, "pct_chg": pct, "is_st": is_st,
            "dates": list(close.index), "codes": list(close.columns),
            "n_rows": int(len(df))}


def _read_membership(cfg: dict):
    """申万行业归属（PIT 用）：DataFrame[code(6位), start_date, level]；读不到 → None。"""
    import pandas as pd
    from data.ro_connect import connect_ro

    p = Path(str(cfg.get("industry_db") or DEFAULTS["industry_db"]))
    p = p if p.is_absolute() else BASE / p
    if not p.exists():
        return None
    lvl = str(cfg.get("industry_level") or DEFAULTS["industry_level"])
    tbl = str(cfg.get("industry_table") or DEFAULTS["industry_table"])
    try:
        con = connect_ro(p, timeout=60)
        try:
            df = pd.read_sql(
                f"SELECT code, start_date, {lvl} AS level FROM {tbl}", con)
        finally:
            con.close()
    except Exception:                                          # noqa: BLE001
        return None
    if df.empty:
        return None
    df["code"] = df["code"].astype(str).astype(object)   # ★强制 object：merge_asof 要求两侧 code 同 dtype
    df["start_date"] = df["start_date"].astype(str).str.slice(0, 10)
    df["level"] = df["level"].astype(str).astype(object)
    return df.sort_values(["code", "start_date"]).reset_index(drop=True)


def _read_mv(cfg: dict):
    """月度流通市值：DataFrame[month('YYYY-MM'), code, circ_mv]；读不到 → None。"""
    import pandas as pd
    from data.ro_connect import connect_ro

    p = Path(str(cfg.get("mv_db") or DEFAULTS["mv_db"]))
    p = p if p.is_absolute() else BASE / p
    if not p.exists():
        return None
    tbl = str(cfg.get("mv_table") or DEFAULTS["mv_table"])
    try:
        con = connect_ro(p, timeout=60)
        try:
            df = pd.read_sql(f"SELECT month, code, circ_mv FROM {tbl}", con)
        finally:
            con.close()
    except Exception:                                          # noqa: BLE001
        return None
    if df.empty:
        return None
    df["month"] = df["month"].astype(str).str.slice(0, 7)
    df["code"] = df["code"].astype(str).str.strip()
    return df


# ══════════════════════════════════════════════════════════════════
# 计算
# ══════════════════════════════════════════════════════════════════
def _industry_breadth(mom, out_dates, mem, cfg: dict):
    """行业宽度：{date: (ind_breadth_60, n_ind, n_ind_up)}。

    `mom` = 个股动量宽表（index=date, columns=code 带后缀）；只对 `out_dates` 逐日取。

    PIT 实现：把每只票**展开**成它的全部历史行业分类（`merge` on code），
    再用 `skey <= dkey` 过滤掉"当时还没生效的分类"，最后按 (date, code) 取 `skey` 最大的那条
    （= 不晚于该日的最后一次分类）。
    ★不用 `pd.merge_asof`：本机 pandas（3.x）在 `by=` 分组下对 on 键强制**全局**单调，
      而"按 code 分组后各自有序"并不满足该前置条件（实测抛 `left keys must be sorted`）；
      展开+过滤是等价语义且不依赖版本行为。
    """
    import pandas as pd

    min_mem = int(cfg["ind_min_members"])
    sub = mom.loc[[d for d in out_dates if d in mom.index]]
    if sub.empty or mem is None:
        return {d: (None, None, None) for d in out_dates}
    # 宽表 → 长表（只保留有效动量）
    long = (sub.stack().rename("mom").reset_index()
            .rename(columns={"level_0": "date", "level_1": "code"}))
    long["code"] = long["code"].astype(str).str.split(".").str[0].astype(object)  # '000001.SZ' → '000001'
    # 统一成 YYYYMMDD 整数（与日期同序，比较语义一致）
    long["dkey"] = pd.to_numeric(long["date"].astype(str).str.replace("-", "", regex=False),
                                 errors="coerce")
    long = long.dropna(subset=["dkey"])
    if long.empty:
        return {d: (None, None, None) for d in out_dates}
    long["dkey"] = long["dkey"].astype("int64")
    mem = mem.copy()
    mem["skey"] = pd.to_numeric(mem["start_date"].astype(str).str.replace("-", "", regex=False),
                                errors="coerce")
    mem = mem.dropna(subset=["skey"])
    if mem.empty:
        return {d: (None, None, None) for d in out_dates}
    mem["skey"] = mem["skey"].astype("int64")

    j = long.merge(mem[["code", "skey", "level"]], on="code", how="left")
    j = j[j["skey"].notna() & (j["skey"] <= j["dkey"])]
    j = j[j["level"].notna() & (j["level"].astype(str) != "nan")]
    if j.empty:
        return {d: (None, None, None) for d in out_dates}
    # 每个 (date, code) 取 skey 最大者 = 当日生效的行业
    j = (j.sort_values("skey")
          .drop_duplicates(["date", "code"], keep="last"))
    ind = (j.groupby(["date", "level"])["mom"]
            .agg(["mean", "count"]).reset_index())
    res = {}
    for d in out_dates:
        cur = ind[ind["date"] == d]
        cur = cur[cur["count"] >= min_mem]
        n_ind = int(len(cur))
        if n_ind == 0:
            res[d] = (None, 0, 0)
            continue
        n_up = int((cur["mean"] > 0).sum())
        res[d] = (round(float(n_up) / n_ind, 6), n_ind, n_up)
    return res


def _divergence(mom, mkt, out_dates, mv, cfg: dict):
    """大小盘分化：{date: (divergence_60, mv_month, top_n_used)}。

    「大盘」代理 = 该日 PIT 最近月份的**流通市值前 top_n 只**（hist_mv 月度、单位亿元）；
    与当日全市场等权 60 日收益相减（>0 = 大盘强）。
    """
    import pandas as pd

    n = int(cfg["top_n"])
    res = {}
    if mv is None or mom.empty:
        return {d: (None, None, None) for d in out_dates}
    months = sorted(mv["month"].unique())
    if not months:
        return {d: (None, None, None) for d in out_dates}
    by_month = {}
    for d in out_dates:
        mon = str(d)[:7]
        cand = [m for m in months if m <= mon]      # PIT：不取未来月
        mon = cand[-1] if cand else None
        if mon is None:
            res[d] = (None, None, None)
            continue
        if mon not in by_month:
            top = (mv[mv["month"] == mon].dropna(subset=["circ_mv"])
                   .nlargest(n, "circ_mv")["code"].astype(str).tolist())
            by_month[mon] = top
        top = by_month[mon]
        if d not in mom.index:
            res[d] = (None, mon, 0)
            continue
        row = mom.loc[d]
        inter = [c for c in top if c in row.index]
        vals = row[inter].dropna() if inter else pd.Series(dtype=float)
        base = mkt.get(d)
        if len(vals) == 0 or base is None or base != base:
            res[d] = (None, mon, len(vals))
            continue
        res[d] = (round(float(vals.mean()) - float(base), 6), mon, int(len(vals)))
    return res


def series(days: int = None, end: str = None, cfg: dict = None, _panel: dict = None):
    """市场宽度逐日序列（PIT，本地兜底口径）。

    返回 (DataFrame, meta)：
      DataFrame index=交易日(str)，列 width5 / ind_breadth_60 / divergence_60 / mkt_mom60 /
      n_up / n_total / n_ind / n_ind_up / mv_month / top_n_used / up_ratio；
      样本不足的行一律 NaN（JSON 侧写 None，**不填 0**）。
      meta: {formula_version, width_win, ind_mom_win, ind_min_members, mom_win, top_n,
             n_codes, n_rows, n_days, calendar_used, industry_used, mv_used, start, end, warnings:[...]}
    """
    import numpy as np
    import pandas as pd

    cfg = cfg or load_config()
    days = max(1, int(days if days is not None else cfg["snapshot_days"]))
    width_win = int(cfg["width_win"])
    mom_win = int(cfg["mom_win"])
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
    need = mom_win + width_win + days + 10
    if cal:
        sos = [d for d in cal if d <= end]
        start = sos[-need] if len(sos) > need else sos[0]
        if len(sos) < need:
            warnings.append(f"交易日历内 ≤{end} 仅 {len(sos)} 个交易日 < 需要的 {need} 个"
                            f"（mom_win {mom_win} + width_win {width_win} + 输出 {days}）"
                            f" ⇒ 序列前段动量/行业宽度会为空（样本门槛，非缺陷）")
    else:
        warnings.append("交易日历不可用 → 回退 bars 自带日期轴（rolling 按行推进，可能与官方日历差 1~2 日）")
        start = "2000-01-01"

    p = _panel if _panel is not None else panel(start, end, cfg)
    close, pct = p["close"], p["pct_chg"]
    if cal:
        axis = [d for d in cal if start <= d <= end]
        have = [d for d in axis if d in close.index]
        close = close.reindex(have)
        pct = pct.reindex(index=have, columns=close.columns)
    else:
        axis = list(close.index)

    n_codes = int(close.shape[1])
    # ① 个股宽度
    valid = pct.notna() & close.notna()
    up = (pct > 0) & valid
    n_total = valid.sum(axis=1)
    n_up = up.sum(axis=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        up_ratio = n_up / n_total.replace(0, np.nan)
    width5 = up_ratio.rolling(width_win, min_periods=width_win).mean()
    # ②③ 动量
    with np.errstate(divide="ignore", invalid="ignore"):
        mom = close / close.shift(mom_win) - 1.0
    mkt = mom.mean(axis=1, skipna=True)

    out_dates = [str(d) for d in close.index][-days:]
    mem = _read_membership(cfg)
    mv = _read_mv(cfg)
    if mem is None:
        warnings.append("行业归属表不可用（sw_industry.db::sw_industry_history）"
                        " ⇒ ind_breadth_60 留空（不臆造）")
    if mv is None:
        warnings.append("月度流通市值不可用（hist_mv.db::hist_mv）"
                        " ⇒ divergence_60 留空（不臆造）")
    indis = _industry_breadth(mom, out_dates, mem, cfg)
    divs = _divergence(mom, mkt, out_dates, mv, cfg)

    rows = []
    for d in out_dates:
        ib, n_ind, n_ind_up = indis.get(d, (None, None, None))
        dv, mv_mon, top_used = divs.get(d, (None, None, None))
        rows.append({
            "date": d,
            "width5": width5.get(d),
            "ind_breadth_60": ib,
            "divergence_60": dv,
            "mkt_mom60": mkt.get(d),
            "up_ratio": up_ratio.get(d),
            "n_up": int(n_up.get(d, 0) or 0),
            "n_total": int(n_total.get(d, 0) or 0),
            "n_ind": n_ind,
            "n_ind_up": n_ind_up,
            "mv_month": mv_mon,
            "top_n_used": top_used,
        })
    out = pd.DataFrame(rows).set_index("date")
    if len(out):
        med = float(out["n_total"].median())
        low = out[out["n_total"] < med * 0.5]
        if len(low):
            warnings.append(f"{len(low)} 个交易日有效票 < 中位数一半（{med:.0f}）→ 该日宽度样本偏薄："
                            f"{list(low.index[:5])}")
    meta = {"formula_version": FORMULA_VERSION, "source": SOURCE, "formula": formula_text(cfg),
            "width_win": width_win, "ind_mom_win": int(cfg["ind_mom_win"]),
            "ind_min_members": int(cfg["ind_min_members"]), "mom_win": mom_win,
            "top_n": int(cfg["top_n"]), "n_codes": n_codes, "n_rows": int(p.get("n_rows") or 0),
            "n_days": int(len(out)), "calendar_used": bool(cal),
            "industry_used": mem is not None, "mv_used": mv is not None,
            "start": start, "end": end, "warnings": warnings}
    return out, meta


def _num(v, nd=6):
    """float → 可 JSON 化的数值（NaN/inf → None；**绝不 fillna(0)**）。"""
    try:
        f = float(v)
    except Exception:                                          # noqa: BLE001
        return None
    if f != f or f in (float("inf"), float("-inf")):
        return None
    return round(f, nd)


def _int(v):
    try:
        return int(v)
    except Exception:                                          # noqa: BLE001
        return None


def payload(row, date: str, meta: dict, cfg: dict = None) -> dict:
    """单日契约载荷（字段名与供应商契约一致：width5/ind_breadth_60/divergence_60/mkt_mom60/date，
    另附本地口径元数据）。"""
    cfg = cfg or load_config()
    return {
        "date": str(date),
        "width5": _num(row.get("width5")),
        "ind_breadth_60": _num(row.get("ind_breadth_60")),
        "divergence_60": _num(row.get("divergence_60")),
        "mkt_mom60": _num(row.get("mkt_mom60")),
        # ↓ 本地口径的透明化辅助字段（供应商契约里没有，页面可选用）
        "up_ratio": _num(row.get("up_ratio")),
        "n_up": _int(row.get("n_up")),
        "n_total": _int(row.get("n_total")),
        "n_ind": _int(row.get("n_ind")),
        "n_ind_up": _int(row.get("n_ind_up")),
        "mv_month": (str(row.get("mv_month")) if row.get("mv_month") is not None else None),
        "top_n_used": _int(row.get("top_n_used")),
        "width_win": int(meta.get("width_win", cfg["width_win"])),
        "ind_mom_win": int(meta.get("ind_mom_win", cfg["ind_mom_win"])),
        "mom_win": int(meta.get("mom_win", cfg["mom_win"])),
        "top_n": int(meta.get("top_n", cfg["top_n"])),
        "formula": meta.get("formula"),
        "formula_version": meta.get("formula_version", FORMULA_VERSION),
        "source": SOURCE,
        "source_label": "本地兜底（非供应商 market_snapshot_ext 原口径）",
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
    """读本地兜底目录的逐日快照（按**文件名日期**升序，不是 mtime），供自检/状态输出。"""
    cfg = cfg or load_config()
    d = out_dir(cfg)
    if not d.is_dir():
        return []
    out = []
    for p in sorted(d.glob("market_snapshot_ext_*.json")):
        stem = p.stem.replace("market_snapshot_ext_", "")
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
    return out_dir(cfg) / "breadth_meta.json"


def write_series(s, meta: dict, cfg: dict = None):
    """把**已算好的**逐日序列落盘 + 写 meta（返回 summary dict）。**只写本地兜底目录**。

    ★单独抽出的原因：`scripts/build_sentiment_cache.py` 需要把**同一张面板**算出的宽度序列落盘
      （温度复用该面板，避免二次读 bars.db）——落盘契约只应有一份实现，故 `write_snapshots`
      与本函数共用这段逻辑，调用方不再各自复刻。
    """
    cfg = cfg or load_config()
    if s is None or not len(s):
        raise ValueError("无可用交易日（bars.db 无行情数据）")
    d = out_dir(cfg)
    d.mkdir(parents=True, exist_ok=True)
    written, skipped = [], []
    for dt, row in s.iterrows():
        ds = str(dt)
        f = d / f"market_snapshot_ext_{ds.replace('-', '')}.json"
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

    last = str(s.index[-1])
    row_last = s.iloc[-1]
    lctd = latest_closed_trade_date()
    lag = None
    cal = calendar_days(end=lctd) if lctd else []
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
        "n_days": int(len(s)), "n_codes": meta["n_codes"], "n_rows": meta.get("n_rows"),
        "start": str(s.index[0]), "end": str(s.index[-1]),
        "width_win": meta["width_win"], "ind_mom_win": meta["ind_mom_win"],
        "ind_min_members": meta["ind_min_members"], "mom_win": meta["mom_win"], "top_n": meta["top_n"],
        "calendar_used": meta["calendar_used"], "industry_used": meta["industry_used"],
        "mv_used": meta["mv_used"],
        "latest_width5": _num(row_last.get("width5")),
        "latest_ind_breadth_60": _num(row_last.get("ind_breadth_60")),
        "latest_divergence_60": _num(row_last.get("divergence_60")),
        "latest_mkt_mom60": _num(row_last.get("mkt_mom60")),
        "latest_n_up": _int(row_last.get("n_up")), "latest_n_total": _int(row_last.get("n_total")),
        "latest_n_ind": _int(row_last.get("n_ind")), "latest_n_ind_up": _int(row_last.get("n_ind_up")),
        "vendor_dir": str(vendor_dir(cfg)), "out_dir": str(d),
        "built_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "warnings": meta["warnings"],
    }
    mp.write_text(json.dumps(meta_out, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"latest": meta_out, "written": written, "skipped": skipped,
            "n_files": len(list(d.glob("market_snapshot_ext_????????.json")))}


def write_snapshots(days: int = None, end: str = None, cfg: dict = None, progress=None):
    """生成（`series`）并落盘逐日快照 + meta（返回 summary dict）。**只写本地兜底目录**。"""
    cfg = cfg or load_config()
    s, meta = series(days=days, end=end, cfg=cfg)
    return write_series(s, meta, cfg)
