# -*- coding: utf-8 -*-
"""factors/opportunities/pitch_replay.py — 历史 Pitch 回放回测（2026-08-10 用户需求）

★需求：在历史上找"符合 Pitch 条件的股票"，测它们到现在的远期收益——
  不是回测历史收益，而是验证"当时若进 Pitch，现在表现如何"。

★PIT 铁律（假装不知道未来）：
  1. 每个回放点只用 截至该日 的 bars + 已披露财报（finance_ts.ann_date 精确对齐）
  2. 估值 PB/PE **本地自算**（2026 审计修复口径）：
     · 市值 = hist_mv.db 月度 **流通市值** circ_mv（亿元），取回放日所在月**之前**的最近完整月
       （与 factors/opportunities/scan.load_valuation_local 同源同口径，避月内前视）
     · PB = 流通市值 / 归母净资产（finance_ts.total_hldr_eqy_exc_min_int，元）
     · PE = 流通市值 / **TTM 归母净利**（最近 4 个单季之和；finance_ts.n_income 是累计 YTD，
       必须先按报告期差分还原单季，否则 Q1 口径会把 PE 放大 ~4 倍）
     ★缺口披露：finance_ts.total_share **全表为 NULL** → 无法用"收盘×总股本"自算总市值，
       故市值口径为**流通市值**（frame 列 mv_basis='circ'）；缺 4 个连续单季时 pe 置 NaN（不冒充 0）。
  3. 股票池含历史退市股（防幸存者偏差）
  4. 远期收益从回放日之后计算（无前视）

★窗口（用户指示）：回放 2025-06 起（季度初 1/4/7/10 月），远期 T+1/3/6 月
  ——窗口短，因子不易失效，且与当前触发条件最接近

输出：logs/pitch_replay_{ts}.json（供远期池页"回放回测区"展示）
"""
import json
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent.parent   # factors/opportunities/ → DSHQuant
sys.path.insert(0, str(BASE))

# ★2026-10-04 D1/B1【BLOCKER】：只读连接统一走 data/ro_connect.py::connect_ro（唯一判据来源，
#   守卫 ro_connect.py:71 immutable_allowed）：`-wal`/`-journal` 非空或库文件头第 18/19 字节=2
#   ⇒ 拒绝 immutable、回落 mode=ro。理由：`immutable=1` **完全不读 `-wal`** ⇒ 写入方持有未
#   checkpoint 的 WAL 时**静默少读已提交行**（受控实验 1000+500 行只读到 1000 行且不报错；
#   证据 _verify/audit_reports/fixes_D.md §D1）。本文件原 4 处硬写 immutable（hist_mv.db /
#   finance_ts.db / bars.db）⇒ 全部改 connect_ro（失败如实抛错，PIT 缺口照旧写进 gap，不静默）。
from data.ro_connect import connect_ro

# ★2026 审计修复：数据路径统一走 data.cache 规范解析器
#   （LWQUANT_CACHE_DIR 环境变量 > config/params.yaml data.cache_dir > 仓库 data/cache），
#   原相对路径 r"data/cache/..." 在非仓库根 CWD 下会静默连空库。
from data.cache import CACHE_DIR

BARS_DB = CACHE_DIR / "bars.db"
FIN_TS_DB = CACHE_DIR / "finance_ts.db"
MV_DB = CACHE_DIR / "hist_mv.db"

# 回放点（季度初，近 5 个季度：2025-06 起）
REPLAY_DATES = ["2025-06-03", "2025-09-01", "2026-01-05", "2026-04-01", "2026-07-01"]
FWD_MONTHS = [1, 3, 6]  # 远期收益窗口（月）

_Q_END = {"03-31": 1, "06-30": 2, "09-30": 3, "12-31": 4}


def _qkey(end_date: str):
    """'2026-06-30' → (2026, 2)；非季末 → None（YTD 差分只对标准季末有效）"""
    s = str(end_date)[:10]
    q = _Q_END.get(s[5:10])
    return (int(s[:4]), q) if q else None


def _next_q(k):
    y, q = k
    return (y, q + 1) if q < 4 else (y + 1, 1)


def _latest_complete_month(asof: str):
    """asof 所在月**之前**的最近完整月（PIT：避月内前视；与 scan.load_valuation_local 同口径）"""
    m = str(asof)[:7]
    try:
        con = connect_ro(MV_DB, timeout=5)      # ★D1/B1：见文件头（hist_mv.db）
        try:
            row = con.execute("SELECT MAX(month) FROM hist_mv WHERE month < ?", (m,)).fetchone()
            if not row or not row[0]:
                row = con.execute("SELECT MAX(month) FROM hist_mv").fetchone()
            return row[0] if row else None
        finally:
            con.close()
    except Exception:
        return None


def load_pit_mv(asof: str, gap: dict) -> tuple:
    """PIT 流通市值 {code(全码): 亿元} → (mv_map, month)

    数据源 hist_mv.db::hist_mv（月末流通市值，与 scan.load_valuation_local 同源）。
    缺失 → ({}, None) 且 gap 显式声明（不静默返回空估值冒充"算出来了"）。
    """
    mm = _latest_complete_month(asof)
    if not mm:
        gap["hist_mv"] = (f"{MV_DB.name} 缺失/为空 → 无 PIT 市值，PB/PE 结构性不可算"
                          "（value/quality_gap 触发在本回放中失效）")
        return {}, None
    out = {}
    try:
        con = connect_ro(MV_DB, timeout=10)     # ★D1/B1：见文件头（hist_mv.db）
        try:
            for code, cmv in con.execute("SELECT code, circ_mv FROM hist_mv WHERE month=?", (mm,)):
                if cmv is not None and float(cmv) > 0:
                    out[str(code).upper()] = float(cmv)
        finally:
            con.close()
    except Exception as e:
        gap["hist_mv"] = f"{MV_DB.name} 读取失败（{type(e).__name__}）→ PB/PE 不可算"
        return {}, None
    if not out:
        gap["hist_mv"] = f"hist_mv 月 {mm} 无有效流通市值 → PB/PE 不可算"
    return out, mm


def _ttm_income_yi(cum_by_q: dict):
    """累计 YTD → TTM（最近 4 个**连续**单季之和，亿元）；不足 4 季 → None（不冒充 0）

    单季还原：Q1 = 累计；Qk = 本期累计 − 上一季累计。
    """
    qs = sorted(cum_by_q.keys())
    if len(qs) < 4:
        return None
    last4 = qs[-4:]
    if any(_next_q(last4[i]) != last4[i + 1] for i in range(3)):
        return None                                  # 报告期不连续（停牌/漏披露）→ 不给 TTM
    total = 0.0
    for y, q in last4:
        cur = cum_by_q.get((y, q))
        if cur is None:
            return None
        if q == 1:
            total += cur
        else:
            prev = cum_by_q.get((y, q - 1))
            if prev is None:
                return None
            total += cur - prev
    return total / 1e8                                # 元 → 亿元


def load_pit_valuation(asof: str, gap: dict = None) -> pd.DataFrame:
    """自算 PIT 估值：流通市值（hist_mv.db）+ 归母净资产 + **TTM 归母净利**（ann_date <= asof）

    返回 DataFrame（index=全码），列含：
      mv_yi（流通市值亿元）/ equity_yi（归母净资产亿元）/ ttm_income_yi（TTM 归母净利亿元）
      mv_basis（'circ'）/ ann_date / end_date / n_quarters
    缺口写进 gap（键 hist_mv / total_share / ttm），供调用方落盘披露。
    """
    gap = gap if gap is not None else {}
    try:
        con = connect_ro(FIN_TS_DB, timeout=30)     # ★D1/B1：见文件头（finance_ts.db）
        try:
            rows = con.execute("""
                SELECT code, end_date, ann_date, n_income, total_hldr_eqy_exc_min_int, total_share
                FROM financials_ts
                WHERE ann_date <= ?
            """, (asof + " 23:59:59",)).fetchall()
        finally:
            con.close()
    except Exception as e:
        gap["finance_ts"] = f"{FIN_TS_DB.name} 读取失败（{type(e).__name__}）→ 估值不可算"
        return pd.DataFrame()

    # (code, end_date) → 取 ann_date 最大（且 <= asof）的一条 = PIT 时点已知的最新披露值
    per: dict = {}
    n_share_nonnull = 0
    for code, ed, ad, ni, eq, tsh in rows:
        ed_s, ad_s = str(ed)[:10], str(ad or "")[:10]
        if tsh is not None:
            n_share_nonnull += 1
        d = per.setdefault(str(code).upper(), {})
        old = d.get(ed_s)
        if old is None or ad_s > old[0]:
            d[ed_s] = (ad_s, ni, eq)
    if not rows:
        gap["finance_ts"] = f"finance_ts 在 {asof} 前无已披露期报 → 估值不可算"
        return pd.DataFrame()
    if n_share_nonnull == 0:
        gap["total_share"] = ("financials_ts.total_share 全表 NULL → 无法用「收盘×总股本」自算"
                              "总市值；市值口径降级为 hist_mv 流通市值（mv_basis='circ'，口径已披露）")

    mv_map, mv_month = load_pit_mv(asof, gap)
    if mv_map:
        gap.setdefault("mv_month", mv_month)

    # bars 全码 ↔ 6 位码映射（历史 finance_ts 存在无后缀 6 位码的行）
    code6_map = {}
    try:
        con = connect_ro(BARS_DB, timeout=10)   # ★D1/B1：见文件头（bars.db WAL 库）
        try:
            for (c,) in con.execute("SELECT DISTINCT code FROM daily_bar"):
                c = str(c).upper()
                if "." in c:
                    code6_map[c.split(".")[0]] = c
        finally:
            con.close()
    except Exception:
        code6_map = {}

    out = {}
    n_no_mv = n_no_ttm = 0
    for c, d in per.items():
        full = c if "." in c else code6_map.get(c)
        if not full:
            continue
        mv_yi = mv_map.get(full)
        if mv_yi is None:
            n_no_mv += 1
            continue
        # 最新已披露期（按报告期倒序）
        eds = sorted(d.keys(), reverse=True)
        latest_ed = eds[0]
        eq_yi = None
        for ed in eds:
            eq = d[ed][2]
            if eq is not None and float(eq) > 0:
                eq_yi = float(eq) / 1e8
                latest_ed = ed
                break
        # TTM：仅用标准季末的累计净利
        cum_by_q = {}
        for ed in eds:
            k = _qkey(ed)
            ni = d[ed][1]
            if k and ni is not None:
                cum_by_q[k] = float(ni)
        ttm_yi = _ttm_income_yi(cum_by_q)
        if ttm_yi is None:
            n_no_ttm += 1
        out[full] = {
            "mv_yi": mv_yi, "mv_basis": "circ",
            "equity_yi": eq_yi, "ttm_income_yi": ttm_yi,
            "n_quarters": len(cum_by_q),
            "ann_date": d[latest_ed][0], "end_date": latest_ed,
            "pb": None, "pe": None,
        }
    if n_no_mv:
        gap["no_mv_codes"] = f"{n_no_mv} 只无 PIT 流通市值 → 估值置 NaN（不计入分位）"
    if n_no_ttm:
        gap["no_ttm_codes"] = (f"{n_no_ttm} 只不足 4 个连续单季 → PE 置 NaN（PB 仍算）；"
                              "TTM 需完整 YTD 差分，缺季不推测")
    return pd.DataFrame.from_dict(out, orient="index")


def compute_pb_pe(f: pd.DataFrame, close: pd.Series, val: pd.DataFrame,
                  gap: dict = None) -> pd.DataFrame:
    """按 PIT 估值填充 pb/pe/pb_pct/pe_pct（截面分位）

    val 需含 mv_yi（流通市值亿元）/ equity_yi / ttm_income_yi（均为亿元）。
    close 参数保留仅为兼容既有调用（市值已改由 hist_mv PIT 月度口径给出，不再用收盘价×股本）。
    """
    gap = gap if gap is not None else {}
    f["pb"] = np.nan
    f["pe"] = np.nan
    n_mv = n_pb = n_pe = 0
    for code in f.index:
        if code not in val.index:
            continue
        v = val.loc[code]
        mv_yi = v.get("mv_yi")
        if mv_yi is None or pd.isna(mv_yi) or float(mv_yi) <= 0:
            continue
        n_mv += 1
        eq_yi = v.get("equity_yi")
        if eq_yi is not None and not pd.isna(eq_yi) and float(eq_yi) > 0:
            f.at[code, "pb"] = float(mv_yi) / float(eq_yi)
            n_pb += 1
        ttm_yi = v.get("ttm_income_yi")
        if ttm_yi is not None and not pd.isna(ttm_yi) and float(ttm_yi) > 0:
            f.at[code, "pe"] = float(mv_yi) / float(ttm_yi)
            n_pe += 1
    gap["pb_pe_coverage"] = (f"PIT 自算估值覆盖：有市值 {n_mv} / 有 PB {n_pb} / 有 PE(TTM) {n_pe}"
                             f"（候选池 {len(f)} 只）")
    # 截面分位（仅盈利股 PE 分位）
    pb_valid = f["pb"].dropna()
    if len(pb_valid) > 50:
        f["pb_pct"] = f["pb"].rank(pct=True)
    else:
        f["pb_pct"] = np.nan
    pe_valid = f.loc[f["pe"] > 0, "pe"]
    if len(pe_valid) > 50:
        f["pe_pct"] = f["pe"].rank(pct=True)
    else:
        f["pe_pct"] = np.nan
    return f


def replay_quarter(asof: str) -> dict:
    """单季度回放：PIT 选股 → 远期收益"""
    from factors.opportunities import scan as S
    # 1) 行情面板（截至回放日）
    px, vx = S.load_panel(end=asof, days=320)
    if px is None or px.empty:
        return {"error": f"无 {asof} 行情"}
    # 2) PIT 估值（流通市值 hist_mv + TTM 归母净利；缺口写进 gaps，不静默）
    gaps: dict = {}
    val = load_pit_valuation(asof, gaps)
    # 3) 因子计算（用 scan 的 compute_factors，但估值自己填）
    #    先跑基础因子，再合并自算估值
    basic = S.load_basic()
    fin = S.load_fundamentals(asof)   # finance.db（ROE/增速，注意：这里用 period 近似）
    st = S.load_st_codes()
    f = S.compute_factors(px, vx, fin, basic, st)
    close = px.astype(float).iloc[-1]
    f = compute_pb_pe(f, close, val, gaps)
    if val.empty:
        gaps["valuation"] = ("PIT 估值帧为空 → pb/pe/pb_pct/pe_pct 全 NaN，"
                             "依赖估值分位的 value / quality_gap 在本回放点结构性失效（已披露，非静默）")
    # 4) 触发条件筛选（复用 scan.triggers）
    trigs = S.triggers()
    hits = {}
    for ot, fn in trigs.items():
        mask = f.apply(lambda r: fn(r), axis=1)
        hits[ot] = list(f[mask].index)
    # 5) 评分（简化：用类型权重近似——这里只报告触发，不重算完整 score）
    # 6) 远期收益：从回放日后 N 个交易日计算（★2026-08-10 修复：单连接复用防 database locked）
    con = sqlite3.connect(BARS_DB, timeout=30)
    try:
        all_dates = [r[0] for r in con.execute(
            "SELECT DISTINCT date FROM daily_bar WHERE date>? ORDER BY date", (asof,)).fetchall()]
        fwd = {}
        for ot, codes in hits.items():
            fwd[ot] = []
            for code in codes[:10]:   # 每类 Top10（防过重）
                rows = con.execute(
                    "SELECT date, close FROM daily_bar WHERE code=? AND date>? ORDER BY date",
                    (code, asof)).fetchall()
                if not rows:
                    continue
                entry = rows[0][1]
                rets = {}
                for m in FWD_MONTHS:
                    target = rows[min(m * 21 - 1, len(rows) - 1)][1]   # 月≈21 交易日
                    rets[f"t{m}m"] = round(target / entry - 1, 4) if entry else None
                fwd[ot].append({"code": code, "entry": entry, **rets})
    finally:
        con.close()
    return {"date": asof, "hits": {k: len(v) for k, v in hits.items()}, "fwd": fwd,
            "valuation": {
                "mv_basis": "circ（hist_mv 月度流通市值，PIT 上一完整月）",
                "pe_basis": "TTM（最近 4 个连续单季归母净利之和，YTD 差分还原）",
                "n_val": int(len(val)),
                "pb_nonnull": int(f["pb"].notna().sum()),
                "pe_nonnull": int(f["pe"].notna().sum()),
            },
            "data_gaps": gaps}


def run() -> Path:
    out = {"ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "window": "2025-06 ~ 2026-07（5 个季度）",
           "pit_note": ("PIT 回放：只用截至回放日的数据；估值本地自算（市值=hist_mv 月度流通市值 PIT；"
                        "PB=流通市值/归母净资产；PE=流通市值/TTM 归母净利（4 单季 YTD 差分还原），ann_date 对齐）；"
                        "含退市股。数据缺口见各季度 data_gaps（显式声明，不静默置 0）"),
           "quarters": []}
    for d in REPLAY_DATES:
        t0 = time.time()
        r = replay_quarter(d)
        r["elapsed_s"] = round(time.time() - t0, 1)
        out["quarters"].append(r)
        print(f"  {d}: {r.get('hits', {})} ({r.get('elapsed_s', 0)}s)")
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    p = BASE / "logs" / f"pitch_replay_{ts}.json"
    p.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return p


if __name__ == "__main__":
    p = run()
    print(f"Pitch 历史回放完成: {p.name}")
