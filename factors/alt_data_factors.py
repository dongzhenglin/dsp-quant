# -*- coding: utf-8 -*-
"""factors/alt_data_factors.py — 另类数据 Alpha 因子库（2026-09-15 建立）

用户点名方向 / 本库落地：
  1) 量价背离的微观结构        pv_divergence_20 / updown_vol_ratio_20
  2) 龙虎榜资金行为            lhb_net_buy_ratio_20 / lhb_net_buy_ratio_5
  4) 供应链传导代理（申万二级） sector_lag_ret_5
  5) 股东户数变化与筹码集中度  gdhs_chg_pct_q / gdhs_concentration_2q

数据边界（全部本机可得，不臆造；缺数据的方向只在报告里给设计，不在此硬算）：
  data/cache/bars.db::daily_bar(qfq)   OHLCV / amount / volume / turn
  data/cache/lhb_full.db::lhb_detail   龙虎榜买卖额（net_buy / lhb_amount）
  data/cache/gdhs_full.db::gdhs        股东户数（按 ann_date 做 PIT 对齐）
  data/cache/sector_pool.json          申万二级行业映射（stock -> SW L2）

设计约定：
  · 所有因子函数接收 engine.build_panel() 的 panel（dict: close/amount/volume...，
    index=交易日字符串，columns=6 位代码），返回 DataFrame(index=date, columns=code)。
  · 方向 direction 按「因子值越大 → 预期收益越高」记为 +1；评估后由 RankIC 符号回填。
  · 只做因子值计算 + 单因子体检，不改主系统决策链。

用法：
  python factors/alt_data_factors.py --list
  python factors/alt_data_factors.py --eval --n-codes 800
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
import warnings
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
warnings.filterwarnings("ignore")
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

CACHE = BASE / "data" / "cache"
BARS_DB = CACHE / "bars.db"
LHB_DB = CACHE / "lhb_full.db"
GDHS_DB = CACHE / "gdhs_full.db"
SECTOR_JSON = CACHE / "sector_pool.json"

FACTORS: dict = {}
_MEM: dict = {}


def factor(name, family, direction, cn, logic=""):
    def deco(fn):
        FACTORS[name] = {"fn": fn, "family": family, "direction": int(direction),
                         "cn": cn, "logic": logic}
        return fn
    return deco


# ---------------------------------------------------------------- helpers
def _roll_corr(a: pd.DataFrame, b: pd.DataFrame, w=20, mp=10) -> pd.DataFrame:
    """滚动窗口相关（向量化；不依赖 Rolling.corr(other) 的版本差异）。"""
    ma = a.rolling(w, min_periods=mp).mean()
    mb = b.rolling(w, min_periods=mp).mean()
    cov = (a * b).rolling(w, min_periods=mp).mean() - ma * mb
    sa = a.rolling(w, min_periods=mp).std()
    sb = b.rolling(w, min_periods=mp).std()
    return cov / (sa * sb).replace(0, np.nan)


def _dates_codes(panel):
    return list(panel["close"].index), list(panel["close"].columns)


def _panel_key(panel, tag):
    d, c = _dates_codes(panel)
    return (tag, str(d[0]), str(d[-1]), len(c))


def _num(s):
    return pd.to_numeric(s, errors="coerce")


def _codes6(codes):
    """面板代码（如 000001.SZ）→ 6 位代码（000001），用于对齐另类数据表。"""
    return [str(c).split(".")[0].zfill(6) for c in codes]


# ---------------------------------------------------------------- 1) 量价背离
@factor("pv_divergence_20", "量价", -1, "量价背离度(20日)",
        "20日『涨跌幅 vs 成交额变化』时序相关：上涨放量/下跌缩量=健康(高)，缩量上涨/放量下跌=背离(低)")
def f_pv_divergence_20(panel):
    close = panel["close"].astype(float)
    amt = panel["amount"].astype(float).replace(0, np.nan)
    ret = close.pct_change()
    dlamt = np.log(amt).diff()
    return _roll_corr(ret, dlamt, w=20, mp=10)


@factor("updown_vol_ratio_20", "量价", -1, "上涨/下跌日量能比(20日)",
        "上涨日均量 ÷ 下跌日均量：>1 = 买盘主导（资金在涨时更活跃），<1 = 卖压主导")
def f_updown_vol_ratio_20(panel):
    close = panel["close"].astype(float)
    vol = panel["volume"].astype(float)
    ret = close.pct_change()
    up = vol.where(ret > 0)
    dn = vol.where(ret < 0)
    u = up.rolling(20, min_periods=5).mean()
    d = dn.rolling(20, min_periods=5).mean()
    return u / d.replace(0, np.nan)


# ---------------------------------------------------------------- 2) 龙虎榜
def _lhb_grid(panel):
    key = _panel_key(panel, "lhb")
    if key in _MEM:
        return _MEM[key]
    dates, codes = _dates_codes(panel)
    c6 = _codes6(codes)
    con = sqlite3.connect(str(LHB_DB))
    df = pd.read_sql_query(
        "select date, code, net_buy, buy_amount, sell_amount, lhb_amount from lhb_detail", con)
    con.close()
    df["date"] = pd.to_datetime(df["date"], errors="coerce").dt.strftime("%Y-%m-%d")
    for c in ("net_buy", "buy_amount", "sell_amount", "lhb_amount"):
        df[c] = _num(df[c]).fillna(0.0)
    df["code"] = df["code"].astype(str).str.zfill(6)
    g = df.dropna(subset=["date"]).groupby(["date", "code"], as_index=False).agg(
        net_buy=("net_buy", "sum"), lhb_amt=("lhb_amount", "sum"))
    nb = (g.pivot(index="date", columns="code", values="net_buy")
          .reindex(index=dates, columns=c6).fillna(0.0))
    la = (g.pivot(index="date", columns="code", values="lhb_amt")
          .reindex(index=dates, columns=c6).fillna(0.0))
    nb.columns = codes
    la.columns = codes
    _MEM[key] = (nb, la)
    return nb, la


@factor("lhb_net_buy_ratio_20", "资金", -1, "龙虎榜净买强度(20日)",
        "近20日龙虎榜净买额 ÷ 席位买卖总额（(买-卖)/(买+卖)）：机构/游资主动净买入强度")
def f_lhb_net_buy_ratio_20(panel):
    nb, la = _lhb_grid(panel)
    num = nb.rolling(20, min_periods=1).sum()
    den = la.rolling(20, min_periods=1).sum().replace(0, np.nan)
    return (num / den).fillna(0.0)      # 无龙虎榜 = 0 净买强度（全截面可比）


@factor("lhb_net_buy_ratio_5", "资金", -1, "龙虎榜净买强度(5日)",
        "近5日龙虎榜净买强度：短期资金抢筹（与20日版互补，短周期信号）")
def f_lhb_net_buy_ratio_5(panel):
    nb, la = _lhb_grid(panel)
    num = nb.rolling(5, min_periods=1).sum()
    den = la.rolling(5, min_periods=1).sum().replace(0, np.nan)
    return (num / den).fillna(0.0)


# ---------------------------------------------------------------- 5) 股东户数
def _gdhs_pit(panel):
    key = _panel_key(panel, "gdhs")
    if key in _MEM:
        return _MEM[key]
    dates = list(panel["close"].index)
    codes = list(panel["close"].columns)
    c6 = _codes6(codes)
    con = sqlite3.connect(str(GDHS_DB))
    df = pd.read_sql_query(
        "select code, period, ann_date, holder_num, holder_num_prev, holder_chg_pct from gdhs", con)
    con.close()
    df["code"] = df["code"].astype(str).str.zfill(6)
    df["period"] = df["period"].astype(str)
    df["ann_date"] = pd.to_datetime(df["ann_date"], errors="coerce").dt.strftime("%Y-%m-%d")
    for c in ("holder_num", "holder_num_prev", "holder_chg_pct"):
        df[c] = _num(df[c])
    df = df.dropna(subset=["ann_date"]).sort_values(["code", "period", "ann_date"])
    df = df.drop_duplicates(["code", "period"], keep="last")
    df["holder_num_2"] = df.groupby("code")["holder_num"].shift(2)
    df["chg2"] = 1.0 - df["holder_num"] / df["holder_num_2"]     # >0 = 户数下降=筹码集中

    def pit(col):
        sub = df.dropna(subset=[col])
        piv = sub.pivot_table(index="ann_date", columns="code", values=col, aggfunc="last")
        piv = piv.reindex(columns=c6)
        idx = sorted(set(dates) | set(piv.index))
        out = piv.reindex(idx).sort_index().ffill().reindex(dates)
        out.columns = codes
        return out

    out = (pit("holder_chg_pct"), pit("chg2"))
    _MEM[key] = out
    return out


@factor("gdhs_chg_pct_q", "资金", 1, "股东户数环比降幅(单期)",
        "最新公告股东户数环比降幅取负：户数下降=筹码集中=主力吸筹（按 ann_date PIT 对齐，无未来函数）")
def f_gdhs_chg_pct_q(panel):
    chg, _ = _gdhs_pit(panel)
    return -chg.astype(float)


@factor("gdhs_concentration_2q", "资金", 1, "股东户数两期集中度",
        "1 - 本期户数/前两期户数：连续两期户数下降=持续集中（比单期更抗噪）")
def f_gdhs_concentration_2q(panel):
    _, chg2 = _gdhs_pit(panel)
    return chg2.astype(float)


# ---------------------------------------------------------------- 4) 供应链代理
def _sector_map():
    if "sector" in _MEM:
        return _MEM["sector"]
    try:
        d = json.loads(SECTOR_JSON.read_text(encoding="utf-8"))
        m = d.get("stocks") or {}
    except Exception:
        m = {}
    _MEM["sector"] = m
    return m


@factor("sector_lag_ret_5", "量价", -1, "行业滞后传导(申万二级, 5日)",
        "个股所属申万二级行业【剔除自身】过去5日收益（滞后1日）：行业信息扩散有延迟，"
        "有限注意力下 follower 滞后补涨（供应链传导的数据代理，非真实供应商图谱）")
def f_sector_lag_ret_5(panel):
    smap = _sector_map()
    close = panel["close"].astype(float)
    ret = close.pct_change()
    codes = list(close.columns)
    c6 = _codes6(codes)
    sec = pd.Series([smap.get(x) for x in c6], index=codes, dtype=object)
    out = pd.DataFrame(index=ret.index, columns=codes, dtype=float)
    for s, grp in sec.dropna().groupby(sec):
        members = [c for c in grp.index if c in ret.columns]
        if len(members) < 3:
            continue
        sub = ret[members]
        cnt = sub.notna().sum(axis=1).values
        tot = sub.sum(axis=1).values
        loo = (tot[:, None] - sub.values) / np.where(cnt[:, None] - 1 <= 0, np.nan, cnt[:, None] - 1)
        loo = pd.DataFrame(loo, index=sub.index, columns=members)
        out[members] = loo.rolling(5, min_periods=3).sum().shift(1)
    return out


# ---------------------------------------------------------------- 评估
def _month_ends(index):
    ym = pd.Series(list(index)).astype(str).str[:7]
    return [str(x)[:10] for x in pd.Series(list(index)).groupby(ym).max().tolist()]


def _st_mask(panel):
    """从 bars.db 读 is_st=1 的 (date, code) 映射到面板网格（无数据则全 False）。"""
    key = _panel_key(panel, "st")
    if key in _MEM:
        return _MEM[key]
    dates, codes = _dates_codes(panel)
    c6 = _codes6(codes)
    try:
        con = sqlite3.connect(str(BARS_DB))
        df = pd.read_sql_query(
            "select date, code from daily_bar where adjust='qfq' and is_st=1", con)
        con.close()
        df["date"] = pd.to_datetime(df["date"], errors="coerce").dt.strftime("%Y-%m-%d")
        df["code"] = df["code"].astype(str).str.split(".").str[0].str.zfill(6)
        df["v"] = 1
        piv = (df.dropna(subset=["date"]).pivot_table(index="date", columns="code",
                                                      values="v", aggfunc="max")
               .reindex(index=dates, columns=c6))
        piv.columns = codes
        mask = piv.fillna(0).astype(bool)
    except Exception:
        mask = pd.DataFrame(False, index=dates, columns=codes)
    _MEM[key] = mask
    return mask


def _universe_mask(panel, new_days=60):
    """用户口径：剔除 ST、次新（上市 < 60 交易日）、停牌（volume <= 0）。"""
    close = panel["close"]
    vol = panel["volume"].astype(float)
    mask = close.notna() & (vol > 0)
    age = close.notna().cumsum()
    mask = mask & (age >= new_days)
    mask = mask & (~_st_mask(panel))
    return mask


def evaluate(names=None, n_codes=800, start="2019-01-01", horizon=20):
    from factors.alpha191 import engine
    from data.cache import DailyCache
    from validation.m3_validate import build_forward_returns, ic_analysis
    from validation.factor_evaluator import layered_backtest

    t0 = time.time()
    panel = engine.build_panel(start=start, end=None, sample_n=n_codes, include_index=True)
    dates = panel["close"].index
    codes = list(panel["close"].columns)
    month_ends = _month_ends(dates)
    labels = build_forward_returns(DailyCache(), codes, month_ends, horizon=horizon)
    mask = _universe_mask(panel)
    print(f"[eval] panel {panel['close'].shape} · month_ends {len(month_ends)} · "
          f"universe {float(mask.values.mean()):.0%} · horizon T+{horizon} · {time.time()-t0:.0f}s",
          flush=True)

    res = {}
    for name in (names or list(FACTORS)):
        f0 = FACTORS[name]["fn"]
        try:
            f = f0(panel)
            if f is None or getattr(f, "empty", True):
                res[name] = {"error": "empty"}
                print(f"  {name:26s} EMPTY", flush=True)
                continue
            f = f.astype(float).where(mask)
            f_m = f.reindex(month_ends)
            panel_f = {c: pd.DataFrame({name: f_m[c]}) for c in f_m.columns}
            ic = ic_analysis(panel_f, labels, name)
            layer = layered_backtest(panel_f, name, f_m, labels)
            res[name] = {"ic": ic, "layer": layer}
        except Exception as e:
            res[name] = {"error": f"{type(e).__name__}: {e}"}
            print(f"  {name:26s} ERROR {type(e).__name__}: {e}", flush=True)
            continue
        if ic:
            print(f"  {name:26s} IC={ic['rank_ic_mean']:+.4f} ICIR={ic['icir']:+.3f} "
                  f"win={ic['ic_win_rate']:.2f} n={ic['n_months']} "
                  f"LS年化={(layer or {}).get('ls_annual')} t={(layer or {}).get('ls_t')}", flush=True)
        else:
            print(f"  {name:26s} IC样本不足", flush=True)
    return res


def _metrics(res, name):
    """从评估结果提 IC/ICIR/LS，并给出 status/score（对齐用户门槛）。"""
    r = (res or {}).get(name) or {}
    ic = r.get("ic") or {}
    ly = r.get("layer") or {}
    icv = abs(float(ic.get("rank_ic_mean") or 0.0))
    icir = abs(float(ic.get("icir") or 0.0))
    ls = abs(float(ly.get("ls_annual") or 0.0))
    t = float(ly.get("ls_t") or 0.0)
    # 用户门槛：|IC|>0.03 且 |ICIR|>0.5 且 |多空年化|>15%
    if icv >= 0.03 and icir >= 0.5 and ls >= 0.15:
        status = "active"
    elif icv >= 0.03 or icir >= 0.4:
        status = "candidate"
    else:
        status = "retired"
    score = round(min(100.0, icv / 0.05 * 40 + icir / 0.5 * 40 + min(ls, 0.30) / 0.30 * 20), 1)
    detail = {"ic": ic, "layer": ly, "ic_abs": icv, "icir_abs": icir,
              "ls_annual": ls, "ls_t": t, "engine": "alt_data_factors",
              "horizon": 20, "thresholds": {"ic": 0.03, "icir": 0.5, "ls": 0.15}}
    return status, score, detail


def register(names=None, res=None, force=False, min_status=("active", "candidate")):
    from factors.pool.registry import FactorRegistry
    reg = FactorRegistry()
    cur = {f["name"] for f in reg.list_factors()}
    n_new = 0
    for name, meta in FACTORS.items():
        if names and name not in names:
            continue
        status, score, detail = _metrics(res, name)
        if res and status not in min_status:
            print(f"  SKIP {name:26s} 未过门槛 IC={detail['ic_abs']:.4f} ICIR={detail['icir_abs']:.3f} "
                  f"LS={detail['ls_annual']:.2%}")
            continue
        if name in cur and not force:
            continue
        reg.register(name=name, family=meta["family"], kind="cross_sectional",
                     source=f"factors/alt_data_factors.py（{meta['cn']}）",
                     freq="daily", direction=meta["direction"], note=meta["logic"])
        if res:                                   # 有评估结果才回写 status/score（避免降级）
            reg.update_score(name, score, status=status, detail=detail)
        reg.set_direction(name, meta["direction"])
        n_new += 1
        print(f"  register {name:26s} family={meta['family']} dir={meta['direction']:+d} "
              f"-> {status} score={score} (IC={detail['ic_abs']:.4f} ICIR={detail['icir_abs']:.3f} "
              f"LS={detail['ls_annual']:.2%})")
    print(f"[register] 写入 {n_new} 个（未过门槛跳过；force={force}）")
    return n_new


def main():
    ap = argparse.ArgumentParser(description="另类数据 Alpha 因子库")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--eval", action="store_true")
    ap.add_argument("--register", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--names", default=None, help="逗号分隔因子子集")
    ap.add_argument("--n-codes", type=int, default=800)
    ap.add_argument("--start", default="2019-01-01")
    ap.add_argument("--horizon", type=int, default=20, help="持有期（交易日），目标区间 5-20")
    args = ap.parse_args()
    names = [x.strip() for x in args.names.split(",")] if args.names else None
    if args.list or not (args.eval or args.register):
        for k, v in FACTORS.items():
            print(f"  {k:26s} [{v['family']}] dir={v['direction']:+d}  {v['cn']}")
        return 0
    res = None
    if args.eval:
        res = evaluate(names=names, n_codes=args.n_codes, start=args.start, horizon=args.horizon)
    if args.register:
        register(names=names, res=res, force=args.force)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
