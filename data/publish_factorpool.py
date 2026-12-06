# -*- coding: utf-8 -*-
"""data/publish_factorpool.py  因子池交付通道落地（2026-09-15）

背景（data/verify_factors.py 核实）：消费端 `factors/opportunities/scan.py` 读
  `data/factorpool/output/{factor_manifest_*.json, health/health_*.csv, daily_scores/daily_*.csv}`，
  但该目录**本机不存在**  `_dynamic_ext_factors()` 恒返回 []、`load_factor_manifest()` 恒 {}，
  共识通道只能降级硬编码清单。本脚本按《因子池输出格式契约》把这套交付件**本地生成**：

   daily_scores/daily_<date>_<ts>.csv  逐股 {factor}_rank（0-1 截面 rank，可交易票）
   factor_manifest_<date>.json         {code, category, family, direction, icir_60, status, usage, name_cn}
                                         含本地可算因子（真值）+ 外部契约名（status=external_pending，显式标注）
   health/health_<date>.csv            因子健康表（六态状态机 + 多窗口 ICIR 真值，见文件下半部常量说明）
                                         取 factors/risk/strong_factor_table.py 的实测值
   OUTPUT_MANIFEST.json                本批交付的覆盖声明（哪些是本地算的、哪些待供应商）

诚实原则（AGENTS.md 数据边界）：**只发布本地真实可算的因子**；供应商契约名一律标
`external_pending`（icir/rank 留空），不伪造数字。

用法：
  python data/publish_factorpool.py                 # 按当日（面板末日）发布
  python data/publish_factorpool.py --n-codes 500 --start 2025-06-01
  python data/publish_factorpool.py --status        # 查看交付目录状态
  python data/publish_factorpool.py --skip-if-fresh  # 产物数据日已覆盖 bars.db 最新交易日则秒级跳过（★2026-10-06，供 17:35/18:30 评分补跑调用）
"""
import argparse
import csv
import json
import re
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
# ★★R51 修复：仓根必须在**任何 data.*/factors.* 等包导入之前**上 sys.path。
#   本文件原以『from data.xxx import …』开头 ⇒ 以**脚本方式**运行（计划任务 / daily_pipeline / 数据源软件 runner 都是这么调的）时
#   sys.path[0] 是脚本所在目录（data/ 等），import data 失败 ⇒ 实测 ModuleNotFoundError: No module named 'data'
#   ⇒ 该脚本**作为脚本完全不可用**（作为包被 import 时却正常，所以一直没被发现）。引导上移后两者皆可。
import sys as _sys
import os as _os
from pathlib import Path as _Path
_ROOT = _Path(__file__).resolve().parent.parent          # 仓根（本文件在 data/、factors/、risk/ 之下）
if str(_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_ROOT))
from data.ro_connect import connect_ro as _connect_ro   # noqa: E402  ★R31：只读连接统一入口（WAL 安全）

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
OUT = BASE / "data" / "factorpool" / "output"
SCORES = OUT / "daily_scores"
HEALTH = OUT / "health"

# 本地可算因子  名称（中文）
LOCAL_CN = {
    "lowvol": "60日低波动", "std20": "20日波动", "max_ret20": "20日最大单日收益",
    "skew20": "20日收益偏度", "reversal20": "20日反转", "turnover": "换手率",
    "turn_mid_prox": "换手中位接近度", "amihud": "Amihud非流动性", "sentiment": "量价情绪代理",
    "open_prem_20": "20日开盘溢价", "open_vol_share": "开盘30分钟量占比",
    "kline_hammer_cnt": "5m锤子线计数",
}

# ══════════════════════════════════════════════════════════════════
# ★2026-09-15 风控层六态状态机（因子页「风控层」5 个分组恒为 0 的根因修复）
# ------------------------------------------------------------------
# 现象：风控层按 有效/弱有效/衰减/反向漂移/失效/数据不足 六态分组，实际只有
#   「通过风控 ~60 个」，其余五组全 0。**根因在生产端**：原 build_health 只输出
#   「有效 / 观察」两态（icir≥0.5 且 t≥4 → 有效，否则 观察）；页面按六态关键词匹配，
#   "观察"一个分组都不落 → 弱有效/衰减/反向漂移/失效/数据不足 恒为 0。
#   不是页面 bug，是生产者从不产出这五态。
#
# 口径（全部本机实测，null 就是 null，不臆造）：
#   icir120    方向修正后的滚动 6 月（≈120 交易日）ICIR  ← build_factor_lifecycle.py 真值
#   icir60     方向修正后的滚动 3 月（≈60 交易日）ICIR   ← 因子页「ICIR60」列真值
#                                                          （此前用 ICIR120 顶替 → 口径错标）
#   ic60_short 近 3 月 IC 均值（IC 水平；<0 = 近端已转负 → 衰减信号）
#   t120       |icir120| × √n（n = 月度 IC 点数）；F1 强因子固化表直接给实测 t120
#   方向修正   icir_asused = icir_raw × (-1 if direction<0 else 1)
#   数据源优先 F1 强因子固化表（27，人工裁决，已是"可用方向"实测，不再乘方向）
#             > 生命周期多窗口时序（真值，原始 IC → 需方向修正） > 注册表 last_eval_detail（兜底）
#
# 六态判定顺序（先排除后分级，避免"衰减"吃掉"反向"）：
#   数据不足 → 反向漂移 → 失效 → 衰减 → 弱有效 → 有效
#
# 契约缺口（显式声明，不编造）：icir20 未产出 —— 本仓库 IC 序列为**月度**截面 RankIC，
#   无法估计 20 日（日内）ICIR；需日频 IC 引擎，属独立工程量。
# ══════════════════════════════════════════════════════════════════
HEALTH_OK = "有效"
HEALTH_WEAK = "弱有效"
HEALTH_DECAY = "衰减"
HEALTH_REVERSED = "反向漂移"
HEALTH_DEAD = "失效"
HEALTH_NODATA = "数据不足"
HEALTH_STATES = (HEALTH_OK, HEALTH_WEAK, HEALTH_DECAY, HEALTH_REVERSED, HEALTH_DEAD, HEALTH_NODATA)

OK_ICIR = 0.50          # 有效门槛（与 scan.py 动态 EXT 名单一致）
OK_T = 4.0              # 显著性门槛
REVERSED_ICIR = -0.20   # 方向修正后 ≤ 此值 → 反向漂移（注册方向与实测相反且量级显著）
DEAD_ICIR = 0.10        # |ICIR| < 此值 → 失效（预测力归零）
MIN_IC_PTS = 12         # 月度 IC 点数下限（样本不足 → 数据不足）
DECAY_DROP = 0.30       # ICIR120 相对自身近一年下滑 ≥ 此值 → 衰减
HEALTH_COLS = ["factor", "status", "icir60", "icir120", "ic60_short", "t120",
               "direction", "direction_src", "direction_ok", "n_months", "src",
               "alias_of", "test_date", "note"]

# ★2026-09-15 F1 固化表短名 ↔ 内部因子池长名（**实证同一因子**，用于补 60 日窗口真值）：
#   F1 表记 alpha003，注册表记 alpha191_003；两口径方向修正后同号且量级接近 ——
#   alpha003 1.165 vs 1.057 ｜ alpha006 1.068 vs 0.824 ｜ alpha015 1.079 vs 0.534
#   ｜ alpha050 0.983 vs 0.738（alpha044 同号但样本更弱）。故按别名取生命周期 60 日窗口，
#   仅用于**补窗口真值**；icir120 仍以 F1 固化表为准（不覆盖人工裁决值）。
_F1_ALIAS_RE = re.compile(r"^alpha(\d{3})$")


def _f1_alias(name: str):
    """F1 短名 → 注册表名（无对应返回 None）"""
    m = _F1_ALIAS_RE.match(str(name or ""))
    return f"alpha191_{m.group(1)}" if m else None


# ★2026-09-15 外部契约名 ↔ 内部**同定义**因子（定义完全相同才别名）：
#   mom120     = 120 日动量（factors/factor_engine.calc_momentum(120)）≡ 注册因子 mom_120
#   near_high  = close / 250 日最高（factor_engine）≡ 注册因子 near_high_250
#   rmax       = 20 日最大单日收益（学术 MAX 彩票因子标准定义）≡ F1 表 max_ret20「20日最大单日收益」
#   close_to_high = close / 250 日最高 ≡ near_high_250（同式）
#   drawdown_60d  = 60 日回撤 ≡ 本地同义实现 drawdown60（同义拼写）
#   ma_trend      = MA20/MA60-1 ≡ 经典指标族 ma_bull（同式）
# 用途：这些契约名此前"体检状态为空"（页面显示 —），现按同定义别名取内部实测，
#   manifest/health 行标 `alias_of` 可溯源。
# 纪律：① 只在**定义完全相同**时别名（同义拼写/同式实现），定义存疑的一律留「未体检」——
#         外部契约名的定义权威在供应商，自己造一个同名的近似实现会把口径错误伪装成实测。
#       ② `factors/signal_family.FACTOR_ALIAS` 里的"信号本质**代理**"映射（sq_nyoy→sue 等）
#         只用于加权兜底，**不**用于体检——代理不等于实测，不拿它填健康状态。
EXT_ALIAS = {"mom120": "mom_120", "near_high": "near_high_250", "rmax": "max_ret20",
             "close_to_high": "near_high_250", "drawdown_60d": "drawdown60",
             "ma_trend": "ma_bull",
             # 实测 sq_nyoy 与本地实现的 sue 数值恒等（同为 (本期单季−上年同期)/|上年同期|）→ 归并
             "sq_nyoy": "sue"}


def _ensure():
    SCORES.mkdir(parents=True, exist_ok=True)
    HEALTH.mkdir(parents=True, exist_ok=True)


# ★2026-11-27 R699：**逐日聚合**的分钟因子（当日 1m/5m 分钟数据 → 一个数，无跨日依赖）。
#   发布只取面板最后一天 ⇒ 只算最后 `--minute-days` 天即可，不必扫全历史 minute.db。
MINUTE_FACTORS = ("open_vol_share", "kline_hammer_cnt")


def _minute_db_hint() -> str:
    """minute.db 体积（只用于日志说明"这一段为什么慢"，取不到就给个中性词）"""
    try:
        from factors.ext_signal_fallback import MINUTE_DB
        return f"{MINUTE_DB.stat().st_size / 1073741824:.1f} GB"
    except Exception:
        return "分钟库"


_LC_SRC = {}          # 最近一次读到的生命周期快照信息（发布前新鲜度校验用）


def _r(x, nd=4):
    """安全四舍五入（None 原样透传 —— 缺测就是缺测，不拿 0 冒充）"""
    try:
        return round(float(x), nd)
    except (TypeError, ValueError):
        return None


def _lifecycle_metrics() -> dict:
    """最新 ui_data/factor_lifecycle_*.json → {factor: 多窗口 ICIR 真值}。

    来源 data/build_factor_lifecycle.py（月度 RankIC → 滚动 ICIR）。
    返回的是**原始 IC**（未乘安装方向），消费端按 direction 修正 —— 与
    data/factor_health_check.py 同源同口径。

    同时把快照信息写入模块级 _LC_SRC（供 publish 校验新鲜度：**计划任务顺序必须是
    FactorLifecycle → FactorPoolPublish**，否则发布读到上一轮窗口值）。
    """
    ui = OUT / "ui_data"
    try:
        fs = sorted(ui.glob("factor_lifecycle_*.json"), key=lambda p: p.stat().st_mtime)
        if not fs:
            return {}
        d = json.loads(fs[-1].read_text(encoding="utf-8"))
    except Exception:
        return {}
    _LC_SRC.update({"name": fs[-1].name, "ts": d.get("ts", ""),
                    "metric": d.get("metric", ""),
                    "ic_windows": d.get("ic_windows", {})})
    out = {}
    for name, v in (d.get("factors") or {}).items():
        if not isinstance(v, dict):
            continue
        series = v.get("series") or []
        hist = [x.get("icir120") for x in series if x.get("icir120") is not None][-12:]
        latest = v.get("icir120_latest")
        if latest is None:
            latest = v.get("latest")
        out[name] = {
            "icir120": latest,
            "icir60": v.get("icir60_latest"),
            "ic60_short": v.get("ic60_short"),
            "n_ic": v.get("n_ic") or len(series),
            "hist12": hist,
            "asof": (v.get("icir120_last_date")
                     or (series[-1].get("date") if series else "")),
            "family": v.get("family"), "kind": v.get("kind"),
        }
    return out


def _strong_metrics() -> dict:
    """F1 强因子固化表（27）→ 权威实测。

    该表是人工裁决的固化名单，icir120/t120 为**可用方向**下的实测值（例如 max_ret20
    注册方向 -1、表内 ICIR 记 +0.559），故消费端**不再乘方向**。
    """
    try:
        from factors.risk.strong_factor_table import STRONG_TABLE
    except Exception:
        return {}
    out = {}
    for name, v in STRONG_TABLE.items():
        out[name] = {"icir120": v.get("icir120"), "t120": v.get("t120"),
                     "n_ic": 12,            # 365 日窗口 ≈ 12 个月度 IC 点
                     "win_rate": v.get("win_rate"), "crowd": v.get("crowd_proxy"),
                     "f3_family": v.get("f3_family"),
                     "style_exposed": v.get("style_exposed")}
    return out


def _registry_metrics() -> dict:
    """factor_pool.db::last_eval_detail（兜底：既无生命周期也无固化表时用）"""
    import sqlite3 as _sq
    out = {}
    db = BASE / "data" / "cache" / "factor_pool.db"
    if not db.exists():
        return out
    try:
        con = _connect_ro(str(db), timeout=30)          # ★R47：只读（仅 SELECT factors）
        con.row_factory = _sq.Row
        for r in con.execute("select name, last_eval_detail from factors"):
            try:
                d = json.loads(r["last_eval_detail"] or "{}")
            except Exception:
                continue
            ic = d.get("ic") or {}
            icir = ic.get("icir")
            if icir is None:
                icir = d.get("icir120")
            if icir is None:
                continue
            try:
                icir = float(icir)
            except (TypeError, ValueError):
                continue
            out[r["name"]] = {"icir120": icir,
                              "n_ic": int(ic.get("n_months") or d.get("n_months") or 0)}
        con.close()
    except Exception:
        pass
    return out


def _classify(m: dict) -> tuple:
    """→ (六态状态, 判定说明)。阈值见文件头常量；判定顺序：数据不足→反向→失效→(方向未定)→衰减→弱→有效。

    ★方向未登记（注册 direction = 0/空，如 new_high_250「0=未定/剔除」）时**不做反向判定**，
      且不得评为「有效」（缺方向这一必要信息就无法用于选股），最高记「弱有效」并注明原因。
    """
    icir = m.get("icir_asused")
    if icir is None:
        return HEALTH_NODATA, "无 ICIR 实测（未入评估链 / 样本不足）"
    n = int(m.get("n_months") or m.get("n_ic") or 0)
    if n < MIN_IC_PTS:
        return HEALTH_NODATA, f"月度 IC 点数 {n} < {MIN_IC_PTS}（样本不足，不评级）"
    t = m.get("t120")
    if t is None:
        t = abs(icir) * (n ** 0.5)
        m["t120"] = _r(t, 2)
    dir_known = bool(m.get("direction_known"))
    if dir_known and icir <= REVERSED_ICIR:
        return HEALTH_REVERSED, (f"注册方向 × 实测 ICIR = {icir:+.2f} ≤ {REVERSED_ICIR}"
                                 f"（方向疑似用反，需核对）")
    if abs(icir) < DEAD_ICIR:
        return HEALTH_DEAD, f"|ICIR| {abs(icir):.3f} < {DEAD_ICIR}（预测力归零）"
    if not dir_known:
        return HEALTH_WEAK, (f"|ICIR| {abs(icir):.2f} 但方向未登记（0=未定/剔除）"
                             f"→ 不可直接选股，最高记弱有效")
    short = m.get("ic60_short")
    hist = [x for x in (m.get("hist12") or []) if x is not None]
    prev = hist[:-1]
    drop = (sum(prev) / len(prev) - icir) if prev else None
    if icir > 0 and short is not None and short < 0:
        return HEALTH_DECAY, f"近 3 月 IC 均值 {short:+.3f} 转负（中期 ICIR {icir:+.2f}，近端走弱）"
    if drop is not None and drop >= DECAY_DROP:
        return HEALTH_DECAY, f"ICIR120 较近一年均值下滑 {drop:.2f} ≥ {DECAY_DROP}"
    if abs(icir) < OK_ICIR or t < OK_T:
        return HEALTH_WEAK, f"ICIR {icir:+.2f} / t {t:.1f} 未达 有效门槛（{OK_ICIR}/{OK_T}）"
    return HEALTH_OK, f"ICIR {icir:+.2f} ≥ {OK_ICIR} 且 t {t:.1f} ≥ {OK_T}"


def build_health(test_date: str = "") -> list:
    """health_<date>.csv：全池六态体检（真值优先；缺测如实标「数据不足」，不臆造）。

    覆盖三源并集：
      1) F1 强因子固化表（27）  人工裁决，权威 —— icir120/t120 直接取表值（已是可用方向）
      2) 内部因子池全量         lifecycle 多窗口 ICIR 真值（原始 IC × 注册方向）
      3) 兜底                   注册表 last_eval_detail；三源皆无 → 数据不足

    ★2026-09-15：原实现只输出「有效 / 观察」两态 → 因子页风控层六态里五组恒为 0。
    """
    lc, st, rg = _lifecycle_metrics(), _strong_metrics(), _registry_metrics()
    reg = _registry_meta()
    names = list(st.keys())
    names += [n for n in reg if n not in st]
    names += [n for n in lc if n not in st and n not in reg]
    names += [n for n in rg if n not in st and n not in reg and n not in lc]

    rows = []
    for name in names:
        meta = reg.get(name) or {}
        direction = int(meta.get("direction") or 0)
        in_strong = name in st
        # 方向来源：注册表 > F1 固化表（其值即"可用方向"实测，记正向）> 未登记
        #   0 是有效值（factor_engine：new_high_250「0=剔除/未定」）→ 不得当成 +1 用
        if direction in (1, -1):
            dir_src = "registry"
        elif in_strong:
            direction, dir_src = 1, "strong_table"
        else:
            dir_src = "undetermined"
        sign = -1.0 if direction < 0 else 1.0
        rec = {"factor": name, "test_date": test_date,
               "direction": (direction if dir_src != "undetermined" else None),
               "direction_src": dir_src,
               "direction_known": (dir_src != "undetermined"),
               "icir60": None, "icir120": None, "ic60_short": None,
               "t120": None, "n_months": None, "hist12": []}

        if in_strong:                                   # ── 1) F1 固化表（权威）
            s = st[name]
            rec["src"] = "strong"
            rec["icir120"] = _r(s.get("icir120"))
            rec["t120"] = s.get("t120")
            rec["n_months"] = s.get("n_ic")
            rec["icir_asused"] = rec["icir120"]         # 表值即可用值
            _al = _f1_alias(name)
            l = lc.get(name) or lc.get(_al or "")
            # 别名取窗口真值时，方向必须用**别名对应注册因子**的方向（如 alpha003→alpha191_003 为 -1），
            #   不能用 F1 短名的默认 +1，否则两个口径人为反号、被一致性校验挡掉。
            _al_dir = int((reg.get(_al) or {}).get("direction") or 0) if (_al and name not in lc) else 0
            sign_lc = (-1.0 if _al_dir < 0 else 1.0) if _al_dir else sign
            if l and dir_src != "undetermined":
                _l120 = l.get("icir120")
                # ★口径一致性校验：生命周期（原始 IC×方向）与固化表（可用值）**符号一致**才补 60 日窗口，
                #   否则两个口径打架，宁可留 null 并显式标注，不硬拼一个自相矛盾的行。
                _agree = (_l120 is None or rec["icir120"] is None
                          or ((float(_l120) * sign_lc >= 0) == (float(rec["icir120"]) >= 0)))
                if _agree:
                    rec["icir60"] = (_r(float(l["icir60"]) * sign_lc)
                                     if l.get("icir60") is not None else None)
                    rec["ic60_short"] = (_r(float(l["ic60_short"]) * sign_lc)
                                         if l.get("ic60_short") is not None else None)
                    rec["hist12"] = [x * sign_lc for x in (l.get("hist12") or [])]
                    rec["src"] = ("strong+lifecycle" if name in lc
                                  else f"strong+lifecycle(alias {_f1_alias(name)})")
                else:
                    rec["src"] = "strong（与生命周期口径符号不一致，未并入 60 日窗口）"
            elif l:
                rec["src"] = "strong"
        elif name in lc:                                # ── 2) 生命周期真值（原始 IC → 方向修正）
            l = lc[name]
            rec["src"] = "lifecycle"
            rec["icir120"] = _r(float(l["icir120"]) * sign) if l.get("icir120") is not None else None
            rec["icir60"] = _r(float(l["icir60"]) * sign) if l.get("icir60") is not None else None
            rec["ic60_short"] = (_r(float(l["ic60_short"]) * sign)
                                 if l.get("ic60_short") is not None else None)
            rec["n_months"] = l.get("n_ic")
            rec["hist12"] = [x * sign for x in (l.get("hist12") or [])]
            rec["icir_asused"] = (rec["icir120"] if dir_src != "undetermined"
                                  else (l.get("icir120") and _r(abs(float(l["icir120"])))))
        elif name in rg:                                # ── 3) 注册表兜底
            g = rg[name]
            rec["src"] = "registry_eval"
            rec["icir120"] = _r(float(g["icir120"]) * sign) if g.get("icir120") is not None else None
            rec["n_months"] = g.get("n_ic")
            rec["icir_asused"] = rec["icir120"]
        else:                                           # ── 4) 无任何实测
            rec["src"] = "none"
            rec["icir_asused"] = None

        status, note = _classify(rec)
        # ★2026-09-15 溯源标注：外部契约名本地同义实现 → 判定依据后附口径声明（风控层行悬停可见）
        if "本地同义实现" in str(meta.get("note") or ""):
            note = note + "｜外部契约名本地同义实现（口径待供应商核对）"
            rec["src"] = str(rec.get("src") or "") + "+contract_local"
        rec["status"] = status
        rec["note"] = note
        ic = rec.get("icir_asused")
        rec["direction_ok"] = (None if dir_src == "undetermined" else
                               (False if status == HEALTH_REVERSED else
                                (True if (ic is None or ic >= 0) else None)))
        rows.append(rec)

    # ── 同定义别名补行：外部契约名（mom120/near_high）复制内部实测，消灭"体检状态空白" ──
    by_name = {r["factor"]: r for r in rows}
    for _ext, _src in EXT_ALIAS.items():
        _base = by_name.get(_src)
        if not _base or _ext in by_name:
            continue
        _row = dict(_base)
        _row["factor"] = _ext
        _row["src"] = f"alias({_src})"
        _row["alias_of"] = _src
        _row["note"] = f"经同定义别名 {_src} 取实测｜" + (_base.get("note") or "")
        rows.append(_row)
        by_name[_ext] = _row

    rows.sort(key=lambda r: -abs(r.get("icir120") or 0))
    return rows


def build_scores(n_codes=500, start=None, end=None, minute_days=5):
    """本地可算因子的逐股截面 rank CSV（0-1）

    ★2026-11-27 R699（业主：「与 HfqBackfill 相同的问题，输出的数据都为 0 行」）三处修复：
      ① **分钟因子只算最后 `minute_days` 个交易日**。`open_vol_share` / `kline_hammer_cnt` 是
         **逐日聚合**（当日 1m/5m 分钟量价 → 一个数），不含跨日依赖，而发布只取
         `panel["close"].index[-1]` 那一天 ⇒ 原实现让 `_minute_days()` 返回**全历史**的可用日
         （1m 自 2026-07-27、5m 自 2025-12-01，实测 ~350 天），逐日读 39.6 GB 的 `minute.db`。
         实测 2026-11-27：21:50 启动，25 分钟仍在读（进程 140 s CPU / 146 MB，几乎全在等 I/O），
         而 task_run 实时窗只能刷「已输出 0 行」。裁到尾段后同一次发布该阶段 ~20 s。
         值不变：逐日聚合的当日值与窗口无关（只影响返回的序列长度，发布只用末日）。
      ② **阶段化输出**（面板 / 日频因子逐个 / 分钟因子 / 落盘），每步带耗时 —— 旧版**全程静默**，
         只在最后 print 三行，所以「0 行」会一直持续到任务结束（11-26 是 1m22s，11-27 是 25min+）。
      ③ 面板与因子各打一行规模（日 × 票），便于判断慢在哪一段。
    """
    import time as _t
    from factors.alpha191.engine import build_panel
    from factors.ext_signal_fallback import compute_one, LOCALLY_COMPUTABLE

    t0 = _t.time()
    print(f"[publish] ① 构建面板：{n_codes} 只 × 全历史（bars.db 只读，上一轮实测 ~30s）…", flush=True)
    panel = build_panel(sample_n=n_codes, start=start, end=end)
    if not panel or not len(panel.get("close", [])):
        return None, None
    close = panel["close"]
    print(f"[publish] ① 面板就绪：{close.shape[0]} 日 × {close.shape[1]} 只 / {_t.time() - t0:.1f}s",
          flush=True)

    daily_names = [n for n in LOCALLY_COMPUTABLE if n not in MINUTE_FACTORS]
    min_names = [n for n in LOCALLY_COMPUTABLE if n in MINUTE_FACTORS]
    fam = {}
    t1 = _t.time()
    for n in daily_names:
        ta = _t.time()
        try:
            fam[n] = compute_one(n, panel)
        except Exception as e:                       # 单因子失败不拖垮整批（与 compute_family 同口径）
            print(f"[publish]   因子 {n} 失败：{type(e).__name__}: {e}", flush=True)
            continue
        print(f"[publish]   因子 {n} 完成 {_t.time() - ta:.1f}s", flush=True)
    if daily_names:
        print(f"[publish] ② 日频因子 {len(fam)}/{len(daily_names)} 个 / {_t.time() - t1:.1f}s",
              flush=True)

    if min_names and minute_days != 0:
        tail = {k: (v.iloc[-minute_days:] if hasattr(v, "iloc") else v) for k, v in panel.items()}
        n_days = len(tail["close"].index)
        print(f"[publish] ③ 分钟因子 {min_names}：只取最后 {n_days} 个交易日聚合"
              f"（minute.db {_minute_db_hint()}；逐日读，命中缓存则秒回，未命中会较慢）…", flush=True)
        t2 = _t.time()
        for n in min_names:
            ta = _t.time()
            try:
                fam[n] = compute_one(n, tail)
            except Exception as e:
                print(f"[publish]   分钟因子 {n} 失败：{type(e).__name__}: {e}", flush=True)
                continue
            print(f"[publish]   分钟因子 {n} 完成 {_t.time() - ta:.1f}s", flush=True)
        print(f"[publish] ③ 分钟因子阶段 {_t.time() - t2:.1f}s", flush=True)
    elif min_names:
        print(f"[publish] ③ 分钟因子 {min_names}：--minute-days 0 → 全历史（旧行为，逐日读 minute.db，很慢）…",
              flush=True)
        t2 = _t.time()
        for n in min_names:
            ta = _t.time()
            try:
                fam[n] = compute_one(n, panel)
            except Exception as e:
                print(f"[publish]   分钟因子 {n} 失败：{type(e).__name__}: {e}", flush=True)
                continue
            print(f"[publish]   分钟因子 {n} 完成 {_t.time() - ta:.1f}s", flush=True)
        print(f"[publish] ③ 分钟因子阶段 {_t.time() - t2:.1f}s", flush=True)

    if not fam:
        return None, None
    rank = {}
    for name, df in fam.items():
        v = df.astype(float)
        # 截面 rank（0-1），方向已在消费端按 manifest.direction 处理
        v = v.where(v.notna())
        rank[name + "_rank"] = v.rank(axis=1, pct=True)
    last_day = close.index[-1]
    out = pd.DataFrame({k: s.loc[last_day] for k, s in rank.items()})
    out.index.name = "code"
    print(f"[publish] ④ 截面 rank 完成：{out.shape[0]} 股 × {out.shape[1]} 列 / 总 {_t.time() - t0:.1f}s",
          flush=True)
    return out, str(last_day)[:10]


# 2026-09-15 体检补充：另类数据 / 引擎 / EPU 因子的中文名（Alpha191 走通用 #NNN 标签）
NAME_CN_EXTRA = {
    "gdhs_chg_pct_q": "股东户数环比降幅", "gdhs_concentration_2q": "股东户数两期集中度",
    "pv_divergence_20": "量价背离度(20日)", "updown_vol_ratio_20": "上涨/下跌日量能比(20日)",
    "lhb_net_buy_ratio_20": "龙虎榜净买强度(20日)", "lhb_net_buy_ratio_5": "龙虎榜净买强度(5日)",
    "sector_lag_ret_5": "行业滞后传导(5日)",
    "epu_level": "EPU 政策不确定性", "epu_chg_1m": "EPU 环比(1月)", "epu_chg_3m": "EPU 环比(3月)",
    "epu_z12": "EPU 12月标准化", "epu_hl_monetary": "政策不确定性(货币)", "epu_hl_fiscal": "政策不确定性(财政)",
    "lowvol_60": "60日低波动", "mom_20": "20日动量", "mom_120": "120日动量",
    "rps_120": "120日相对强度", "near_high_250": "接近52周高点", "new_high_250": "52周新高",
    "std20": "20日波动", "max_ret20": "20日最大单日收益", "skew20": "20日收益偏度",
    "reversal20": "20日反转", "turnover": "换手率", "turn_mid_prox": "换手中位接近度",
    "amihud": "Amihud非流动性", "sentiment": "量价情绪代理", "open_prem_20": "20日开盘溢价",
    "open_vol_share": "开盘量占比", "kline_hammer_cnt": "锤子线计数", "lowvol": "60日低波动",
}


def _signal_family(name: str) -> str:
    try:
        from factors.signal_family import signal_family_of
        return signal_family_of(name) or ""
    except Exception:
        return ""


def _registry_meta() -> dict:
    """factor_pool.db  {name: {family, status, direction, score, kind, note, evaluated}}"""
    import sqlite3
    out = {}
    db = BASE / "data" / "cache" / "factor_pool.db"
    if not db.exists():
        return out
    try:
        con = _connect_ro(db)
        con.row_factory = sqlite3.Row
        for r in con.execute("select * from factors").fetchall():
            d = dict(r)
            out[d["name"]] = {
                "family": d.get("family") or "",
                "status": d.get("status") or "",
                "direction": d.get("direction"),
                "score": d.get("score"),
                "kind": d.get("kind") or "cross_sectional",
                "note": d.get("note") or "",
                "evaluated": d.get("score") is not None,
            }
        con.close()
    except Exception:
        pass
    return out


def _status_cn(meta: dict) -> str:
    """注册表状态  前端 badge 可识别的中文状态。

    ★2026-10-05 补：原实现只认 active/candidate/retired，其余**原样回显英文**
      ⇒ 因子链准入（`validation/factor_chain/promote.py`）新写入的 `monitoring`
      会在「因子」页状态列显示成裸 `monitoring`。现补全 pool 的 5 个状态
      （candidate/evaluating/active/monitoring/retired）+ needs_extra。
      `monitoring` = **低权重参考、不产生买入指令**（因子链六门全过后的准入档，
      升 active 仍须人工裁决）—— 文案必须让这条纪律在页面上可见。
    """
    if not meta or not meta.get("evaluated"):
        return "待评估"
    st = str(meta.get("status") or "").lower()
    return {"active": "有效",
            "candidate": "候选",
            "evaluating": "评估中",
            "monitoring": "监控（低权重参考）",
            "needs_extra": "待补数据",
            "retired": "淘汰"}.get(st) or (st or "候选")


def _usage_cn(meta: dict, src: str) -> str:
    if src == "external":
        return "待供应商交付"
    if src == "local":
        return "本地可算（兜底）"
    if src == "strong":
        return "强因子直通"
    st = str((meta or {}).get("status") or "").lower()
    if st == "active":
        return "策略可用"
    if st == "monitoring":
        # ★2026-10-05：因子链准入档 —— 与 active 明确区分（不产生买入指令）
        return "准入监控（低权重参考，不产生指令）"
    if st == "retired":
        return "已淘汰"
    return "观察候选"


def usage_of(meta: dict, src: str, h: dict = None) -> str:
    """用途列：外部契约名的两种补值方式显式标注（本地同义实现 / 同定义别名）"""
    note = str((meta or {}).get("note") or "")
    if "本地同义实现" in note:
        return "契约名本地实现·待核对"
    if h and str(h.get("src") or "").startswith("alias("):
        return f"契约名同义（实测取 {h.get('alias_of')}）"
    return _usage_cn(meta, src)


def build_manifest(daily_scores: pd.DataFrame, date: str, directions: dict,
                   health: list = None) -> dict:
    """2026-09-15 丰富版：本地可算 + 内部因子池全量 + F1 强因子 + 外部待交付。

    ★2026-09-15 体检补齐（本次修复）：四个数据源并集，每条补齐
      category(信号族) / direction(+来源) / icir_60(真值，滚动 3 月 ICIR) /
      icir_120 / ic60_short / status(池状态) / health_status(风控六态) / usage / name_cn。

    关键修正：`icir_60` 此前**用 health 的 ICIR120 顶替**（列名与口径不符）；
      现在取 build_factor_lifecycle 的滚动 3 月（≈60 交易日）ICIR 真值，
      缺失就留 null（页面标「未评 / 分钟·滞后」），绝不用另一个窗口的数字冒充。
    """
    reg = _registry_meta()
    hm = {r["factor"]: r for r in (health if health is not None else build_health(date))}
    factors, have = [], set()

    def add(code, *, name=None, name_cn=None, category=None, direction=None,
            status=None, usage=None, src="internal", evaluated=None, family=None,
            dir_src=None):
        if not code or code in have:
            return
        have.add(code)
        m = reg.get(code, {})
        h = hm.get(code) or {}
        fam = category or _signal_family(code) or m.get("family") or "其他"
        # 方向：显式传入 > 注册表 > 同定义别名实测方向 > 未定（不猜）
        if direction is not None:
            _dir = int(direction)
        elif m.get("direction"):
            _dir = int(m["direction"])
        elif h.get("direction") is not None:
            _dir = int(h["direction"])
        else:
            _dir = None
        if dir_src:
            _dsrc = dir_src
        elif direction is not None:
            _dsrc = "explicit"
        elif m.get("direction"):
            _dsrc = "registry"
        elif h.get("alias_of"):
            _dsrc = f"alias({h['alias_of']})"
        elif h.get("direction") is not None:
            _dsrc = "health"
        else:
            _dsrc = "undetermined"
        factors.append({
            "code": code, "name": name or f"{code}_rank",
            "name_cn": (name_cn or NAME_CN_EXTRA.get(code) or LOCAL_CN.get(code)
                       or (("Alpha191 #" + code.split("_")[-1]) if code.startswith("alpha191_") else code)),
            "category": fam, "family": family or fam,
            "direction": _dir, "direction_source": _dsrc,
            # ★2026-09-15：同定义别名（mom120→mom_120）可溯源
            "alias_of": h.get("alias_of"),
            # ── ICIR 三口径（全部真值；缺测 null，不交叉顶替）──
            "icir_60": h.get("icir60"),
            "icir_120": h.get("icir120"),
            "ic60_short": h.get("ic60_short"),
            "icir_t": h.get("t120"),
            "n_months": h.get("n_months"),
            # 池状态（注册表生命周期，决策链消费端沿用）与风控六态体检
            "status": status or _status_cn(m),
            "health_status": h.get("status"),
            "health_note": h.get("note"),
            "health_src": h.get("src"),
            "usage": usage or usage_of(m, src, h),
            # ★2026-09-15：注册表 score 为空但**已有 ICIR 实测**（生命周期体检）→ 视作已评估，
            #   池状态显示「候选」而非「待评估」（避免"已体检却标未评估"的自相矛盾）。
            "evaluated": (bool(m.get("evaluated")) if evaluated is None
                          else bool(evaluated)) or (h.get("icir120") is not None),
            "source": src,
        })

    # 1) 本地可算（ref 交付通道有 rank 列）
    local_names = []
    for col in daily_scores.columns:
        code = col[:-5] if col.endswith("_rank") else col
        local_names.append(code)
        add(code, name=col, category=_signal_family(code) or "量价",
            direction=int(directions.get(code, (reg.get(code, {}) or {}).get("direction") or 1)),
            usage="本地可算（兜底）", src="local", dir_src="definition")
    # 2) 内部因子池全量（Alpha191/另类/经典指标/引擎/时序）
    for code in sorted(reg):
        add(code, src="internal")
    # 3) F1 强因子表（不在注册表的补进来）
    try:
        from factors.risk.strong_factor_table import STRONG_TABLE
        for code in STRONG_TABLE:
            if code in have:
                continue
            h = hm.get(code) or {}
            add(code, category="强因子", direction=1, dir_src="strong_table",
                status=("有效" if (h.get("status") == HEALTH_OK) else "观察"),
                usage="强因子直通", src="strong", evaluated=True, family="强因子")
    except Exception:
        pass
    # 4) 外部契约名（未内部化的仍显式待交付，不伪造数字；已同定义补值的标出来源）
    for code in sorted(_external_contract_names() - have):
        _h = hm.get(code) or {}
        if _h.get("alias_of"):
            add(code, name=code, category=_signal_family(code) or "外部",
                status="同义实测", src="external", evaluated=True)
        else:
            add(code, name=code, category=_signal_family(code) or "外部",
                direction=None, dir_src="undetermined", status="待交付", usage="待供应商交付",
                src="external", evaluated=False)
    hs = {}
    for f in factors:
        k = f.get("health_status")
        if k:
            hs[k] = hs.get(k, 0) + 1
    return {"ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "date": date, "health_date": date, "category": "factorpool_local", "pool": "staging",
            "source": "data/publish_factorpool.py（本地可算 + 内部因子池全量 + F1 强因子 + 外部待交付）",
            "health_states": hs,
            "icir_windows": {"icir_60": "滚动 3 月(≈60 交易日) ICIR（方向修正后）",
                             "icir_120": "滚动 6 月(≈120 交易日) ICIR（方向修正后）",
                             "ic60_short": "近 3 月 IC 均值（IC 水平）"},
            "panel": {"codes": int(daily_scores.shape[0]), "factors": len(daily_scores.columns)},
            "factors": factors}


def _external_contract_names() -> set:
    """scan.py 契约里声明的全部因子名（含外部交付）"""
    try:
        from factors.signal_family import SIGNAL_FAMILY
        return set(SIGNAL_FAMILY.keys())
    except Exception:
        return set()


def publish(n_codes=500, start=None, end=None, minute_days=5):
    import time as _t
    t_all = _t.time()
    _ensure()
    from factors.ext_signal_fallback import DIRECTIONS
    print(f"[publish] 开始：n_codes={n_codes} · 分钟因子窗口 {minute_days} 日 · 输出 {OUT}", flush=True)
    df, date = build_scores(n_codes, start, end, minute_days=minute_days)
    if df is None:
        print("[publish] 面板为空  未发布（检查 bars.db）")
        return 1
    date8 = date.replace("-", "")
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    sp = SCORES / f"daily_{date8}_{stamp}.csv"
    df.to_csv(sp, encoding="utf-8")
    print(f"[publish] ⑤ 落 daily_scores：{sp.name}（{df.shape[0]} 股 × {df.shape[1]} 列）"
          f" / 累计 {_t.time() - t_all:.1f}s", flush=True)
    t_h = _t.time()
    health = build_health(date)                       # 单次体检 → manifest 与 CSV 同源
    md = build_manifest(df, date, DIRECTIONS, health=health)
    print(f"[publish] ⑥ 体检+manifest 完成 {_t.time() - t_h:.1f}s（health {len(health)} 行 / "
          f"manifest {len(md.get('factors') or [])} 条）/ 累计 {_t.time() - t_all:.1f}s", flush=True)
    mp = OUT / f"factor_manifest_{date}.json"
    mp.write_text(json.dumps(md, ensure_ascii=False, indent=1), encoding="utf-8")
    hp = HEALTH / f"health_{date}.csv"
    with open(hp, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=HEALTH_COLS, extrasaction="ignore")
        w.writeheader()
        for r in health:
            r = dict(r)
            for k in ("direction", "direction_ok"):
                if r.get(k) is None:
                    r[k] = ""
            w.writerow(r)
    local_n = len(df.columns)
    src_cnt = {}
    for x in md["factors"]:
        k = x.get("source", "internal")
        src_cnt[k] = src_cnt.get(k, 0) + 1
    ext_n = src_cnt.get("external", 0)
    hstate = {}
    for r in health:
        hstate[r["status"]] = hstate.get(r["status"], 0) + 1
    n_dir = sum(1 for x in md["factors"] if x.get("direction") is not None)
    n_ic60 = sum(1 for x in md["factors"] if x.get("icir_60") is not None)
    (OUT / "OUTPUT_MANIFEST.json").write_text(json.dumps({
        "ts": md["ts"], "date": date, "daily_scores": sp.name, "manifest": mp.name,
        "health": hp.name, "n_factors": len(md["factors"]),
        "local_factors": local_n, "internal_factors": src_cnt.get("internal", 0),
        "strong_factors": src_cnt.get("strong", 0), "external_pending": ext_n,
        "health_states": hstate,
        "lifecycle_snapshot": {"name": _LC_SRC.get("name"), "ts": _LC_SRC.get("ts"),
                               "metric": _LC_SRC.get("metric"),
                               "ic_windows": _LC_SRC.get("ic_windows")},
        "coverage": {"direction": f"{n_dir}/{len(md['factors'])}",
                     "icir_60": f"{n_ic60}/{len(md['factors'])}"},
        "note": "本地可算因子已发布 rank 列；内部因子池全量 + F1 强因子带方向/ICIR60/ICIR120/六态状态；"
                "外部契约名仅声明（status=待交付，方向=待定 direction_source=undetermined），未伪造数字。"
                "health 六态：有效/弱有效/衰减/反向漂移/失效/数据不足（判定口径见脚本头注释）",
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[publish] {date}：local={local_n} internal={src_cnt.get('internal', 0)} "
          f"strong={src_cnt.get('strong', 0)} external_pending={ext_n} / {df.shape[0]} 股；"
          f"manifest 共 {len(md['factors'])} 条（方向 {n_dir} / ICIR60 {n_ic60}）")
    print(f"[publish] 风控六态：{hstate}（health 共 {len(health)} 行）")
    # ★2026-09-15 新鲜度校验：ICIR60/120/近3月IC 来自 FactorLifecycle 快照，
    #   计划任务顺序必须是 FactorLifecycle(19:30) → FactorPoolPublish(19:50)；
    #   若快照不是当日，明示告警（原顺序 publish 在 lifecycle 之前 → 永远用上一轮窗口值）。
    _lc_date = str(_LC_SRC.get("ts") or "")[:10]
    if _LC_SRC and _lc_date and _lc_date < date:      # 快照**早于**发布日才告警（当日晚跑跨零点不算旧）
        print(f"[publish] ⚠️ 生命周期快照 {_lc_date} 早于发布日 {date}（{_LC_SRC.get('name')}）"
              f"→ ICIR60/120 为上一轮窗口值；请先跑 data/build_factor_lifecycle.py")
    print(f"[publish] 窗口真值来源：{_LC_SRC.get('name') or '无生命周期快照（仅 F1 固化表）'}")
    print(f"           {sp.name} | {mp.name} | {hp.name}")
    return 0


def status():
    if not OUT.exists():
        print("交付目录不存在（先运行 python data/publish_factorpool.py）")
        return
    for sub, pat in (("daily_scores", "daily_*.csv"), ("health", "health_*.csv")):
        fs = sorted((OUT / sub).glob(pat))
        print(f"{sub}: {len(fs)} 个" + (f"，最新 {fs[-1].name}" if fs else ""))
    mf = sorted(OUT.glob("factor_manifest_*.json"))
    print(f"manifest: {len(mf)} 个" + (f"，最新 {mf[-1].name}" if mf else ""))
    om = OUT / "OUTPUT_MANIFEST.json"
    if om.exists():
        print(om.read_text(encoding="utf-8"))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--n-codes", type=int, default=500)
    ap.add_argument("--start", default=None)
    ap.add_argument("--end", default=None)
    ap.add_argument("--status", action="store_true")
    # ★2026-10-06：--skip-if-fresh —— 供 17:35 after_close_scan / 18:30 daily_pipeline 的
    #   「评分补跑」调用：产物数据日（daily_<date8>_*.csv 文件名里最大的 date8）已覆盖
    #   bars.db 最新交易日（qfq）则**秒级退出、不建面板**（单次发布 >12 分钟，见
    #   docs/改造完成记录_20261005.md:567-570），否则 17:35/18:30/19:50 会重复烧算力。
    #   不加该参数时行为与原来完全一致（总是发布）。
    ap.add_argument("--skip-if-fresh", action="store_true",
                    help="产物数据日已覆盖 bars.db 最新交易日则跳过（秒级）")
    # ★2026-11-27 R699：分钟因子（逐日聚合）只算最后 N 个交易日 —— 发布只取末日，
    #   全历史会让 _minute_days() 返回 ~350 天、逐日读 39.6 GB minute.db（实测 25min+ 0 输出）。
    #   0 = 退回旧行为（全历史，慢）。
    ap.add_argument("--minute-days", type=int, default=5,
                    help="分钟因子只算最后 N 个交易日（默认 5；0=全历史，慢）")
    a = ap.parse_args()
    if a.status:
        status()
    elif a.skip_if_fresh:
        try:
            from data.factorpool_refresh import is_fresh as _is_fresh
            _fresh, _pub, _bar = _is_fresh()
        except Exception as _e:      # 新鲜度判定不可用 → 宁可按原行为发布，不能假装已最新
            print(f"[skip-if-fresh] 新鲜度判定不可用（{str(_e)[:80]}）→ 照常发布")
            _fresh, _pub, _bar = False, None, None
        if _fresh:
            print(f"[skip] 产物已最新：daily_scores={_pub} >= bars.db 最新交易日={_bar}（--skip-if-fresh）")
            sys.exit(0)
        print(f"[run] 需要更新：daily_scores={_pub or '—'} / bars.db 最新交易日={_bar or '—'}")
        sys.exit(publish(a.n_codes, a.start, a.end, minute_days=a.minute_days))
    else:
        sys.exit(publish(a.n_codes, a.start, a.end, minute_days=a.minute_days))
