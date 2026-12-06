# -*- coding: utf-8 -*-
"""factors/opportunities/auction_strength.py — 竞价强度信号（T-3 · 外包 AI-2 · 2026-08-09）

★需求（00_总指导任务发布.md 三章 T-3）：分钟数据入库后构建集合竞价强度信号
  （开盘量能 vs 前日 → 盘前择时输入）+ 分钟级入场回测精化。
  数据源：data/minute/download/1m_price_zip/{year}.zip（parquet 按交易日，2010-2026 完整）
          ∪ data/minute/incr_parquet/{date8}.parquet（7z 增量，更新）
          ∪ data/minute/backfill/1m/{date8}.parquet（★2026-09-15 新增：供应商当日未交付时的
            独立源回填，见 data/minute_backfill_astock.py）。三者互斥（回填只在缺口日存在），
            优先级 zip 后即回填，保证「供应商缺席也不断更」。

信号定义（PIT：只用当日 9:35 前可得数据；1m 首根 09:30 = 集合竞价撮合 bar）：
  gap        = 9:30 open / pre_close - 1                    高开/低开幅度（方向）
  v30        = 9:30 bar vol（竞价+开盘撮合量）
  v30_ratio  = v30 / 前 20 日 v30 均值（rolling，PIT）      竞价量能倍数（核心）
  first5v    = 9:31-9:35 累计 vol                           开盘承接
  first5_ratio = first5v / 前 20 日同时段均值
  综合强度分 strength（0-10）= 量能(0-4) + 方向(0-3) + 承接(0-3)

输出：logs/auction_signal.json {date: {code: {gap, v30_ratio, first5_ratio, strength}}}

用法：
  python factors/opportunities/auction_strength.py --start 2019-01 --end 2019-01   # 信号计算
  python factors/opportunities/auction_strength.py --status                        # 输出概况
"""
import argparse
import glob
import io
import json
import sqlite3
import sys
import zipfile
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(BASE))

import numpy as np
import pandas as pd

# ★2026-09-13 路径动态解析（AGENTS.md：禁硬编码相对路径）+ 增量目录
try:
    from data.cache import CACHE_DIR as _CACHE_DIR
except Exception:
    _CACHE_DIR = BASE / "data" / "cache"
MINUTE_DIR = _CACHE_DIR.parent / "minute" / "download" / "1m_price_zip"
INCR_DIR = _CACHE_DIR.parent / "minute" / "incr_parquet"
BF_1M_DIR = _CACHE_DIR.parent / "minute" / "backfill" / "1m"     # ★2026-09-15 独立源回填库
BARS_DB = _CACHE_DIR / "bars.db"

# ★2026-10-04 D1/B1【BLOCKER】：只读连接统一走 data/ro_connect.py::connect_ro（唯一判据来源，
#   守卫 ro_connect.py:71）：`-wal`/`-journal` 非空或库文件头第 18/19 字节=2 ⇒ 拒绝 immutable、
#   回落 mode=ro。理由：`immutable=1` **完全不读 `-wal`** ⇒ 有未 checkpoint 的 WAL 时**静默少读
#   已提交行**（受控实验 1000+500 行只读到 1000 行且不报错；证据 fixes_D.md §D1）。本文件原 1 处
#   硬写 immutable（bars.db，竞价 gap 的 preclose 基准，读旧值＝系统性错 gap）⇒ 改 connect_ro。
from data.ro_connect import connect_ro
OUT = BASE / "logs" / "auction_signal.json"
ROLL_DAYS = 20          # 量能滚动窗口
SIGNAL_WINDOW = 5       # 开盘承接窗口（分钟数）


def list_days(year: int) -> list:
    """当年可用交易日：zip 内全部 ∪ incr_parquet（7z 增量）∪ backfill（★独立源回填）
    ★2026-08-10：7z 增量转的 incr_parquet 优先（zip 可能不含最新交易日）
    ★2026-09-15：加入回填库——供应商当日未交付时竞价信号仍能当日算出（不再断更）
    """
    days = set()
    incr_dir = INCR_DIR                         # ★2026 审计：原硬编码 r"data/minute/incr_parquet"（依赖 CWD）
    if incr_dir.exists():
        for p in incr_dir.glob("*.parquet"):
            if p.stem.startswith(str(year)):
                days.add(p.stem)
    if BF_1M_DIR.exists():                       # ★回填库（散 parquet，非 zip）
        for p in BF_1M_DIR.glob("*.parquet"):
            if p.stem.startswith(str(year)):
                days.add(p.stem)
    zp = MINUTE_DIR / f"{year}.zip"
    if zp.exists():                      # ★2026-09-13：某年无 zip 时原实现直接抛错
        with zipfile.ZipFile(zp) as z:
            days.update(n.replace(".parquet", "") for n in z.namelist() if n.endswith(".parquet"))
    return sorted(days)


def read_day(year: int, date8: str) -> pd.DataFrame:
    """读单日 1m parquet → DataFrame（code, trade_time, open, vol, pre_close）
    ★2026-08-10：incr_parquet（7z 增量最新）优先，zip fallback；
      ① trade_time datetime64 → 字符串（与 zip 口径一致）
      ② volume → vol（增量列名差异）
      ③ pre_close 缺失（增量无此列）→ 用当日 09:31 前收盘价近似前收（PIT：当日可得）
    """
    def _normalize(df: pd.DataFrame) -> pd.DataFrame:
        """★2026-09-13 统一列名：zip 内量列叫 volume、增量 parquet 叫 vol（原实现只在
        增量分支做了 volume→vol，zip 分支直接 KeyError: 'vol' —— 每日管道竞价信号步骤必失败的根因）。"""
        if "trade_time" in df.columns and df["trade_time"].dtype.kind == "M":
            df["trade_time"] = df["trade_time"].dt.strftime("%Y-%m-%d %H:%M:%S")
        if "vol" not in df.columns and "volume" in df.columns:
            df["vol"] = df["volume"]
        if "vol" not in df.columns:
            df["vol"] = 0.0
        return df

    incr = INCR_DIR / f"{date8}.parquet"
    if incr.exists():
        return _normalize(pd.read_parquet(incr))
    zp = MINUTE_DIR / f"{year}.zip"
    if zp.exists():
        with zipfile.ZipFile(zp) as z:
            if f"{date8}.parquet" in z.namelist():   # ★2026-09-15：先判存在再读（原实现直接索引 → 缺该日即 KeyError）
                return _normalize(pd.read_parquet(io.BytesIO(z.read(f"{date8}.parquet"))))
    # ★2026-09-15 独立源回填库（供应商当日未交付时的兜底，只在缺口日存在）
    bf = BF_1M_DIR / f"{date8}.parquet"
    if bf.exists():
        return _normalize(pd.read_parquet(bf))
    return pd.DataFrame(columns=["code", "trade_time", "open", "close", "vol"])


def load_preclose(date8: str) -> dict:
    """当日前收盘 {code: preclose}（bars.db，qfq）——竞价 gap 的正确基准。

    ★2026-09-13 新增：原实现用"当日首根 open"兜底 pre_close → gap 恒为 0，
    方向分（0-3）在所有信号上都是 0 分。改用行情库前收盘（PIT：开盘前已知），
    并将 gap 限幅 ±20%（除权除息日 qfq 与原始价口径差会产生伪 gap）。
    """
    out = {}
    d = f"{date8[:4]}-{date8[4:6]}-{date8[6:]}"
    try:
        import sqlite3
        con = connect_ro(BARS_DB, timeout=3)        # ★D1/B1：见文件头
        for code, pre in con.execute(
                "SELECT code, preclose FROM daily_bar WHERE date=? AND adjust='qfq'", (d,)):
            if pre is not None:
                out[str(code).upper()] = float(pre)
        con.close()
    except Exception:
        pass
    return out


def compute_signals(start: str, end: str, gaps: dict = None) -> dict:
    """逐日计算竞价强度信号（PIT rolling）→ {date8: {code: {...}}}

    ★2026 审计修复（预热窗口从未生效）：原实现只遍历区间内日期 target，注释声称的
    「含 start 前 ROLL_DAYS 个交易日用于 rolling 预热」并未读入任何预热日分钟数据 →
    `len(hist_v) >= ROLL_DAYS` 要到窗口第 20 个交易日后才成立 → 区间头 ROLL_DAYS 个交易日
    静默产出空信号（本机产物 auction_signal_20260924_175304.json 实测 20260601..20260629
    恰好 20 个交易日全为 0）。现把 start 之前最近 ROLL_DAYS 个交易日**纳入循环**（只更新滚动
    窗口、不产出信号），信号输出仍严格从 start 起。
    缺口：前一年分钟数据缺失 → 预热日不足 ROLL_DAYS（gaps['warmup'] 显式声明，不静默）。
    """
    ys, ms = int(start[:4]), int(start[5:7])
    ye, me = int(end[:4]), int(end[5:7])
    # 年份范围（★多取前一年：start 在年初时预热日落在上一年 12 月）
    years = list(range(ys - 1, ye + 1))
    all_days = []
    for y in years:
        all_days.extend((y, d) for d in list_days(y))
    all_days = sorted(set(all_days))
    # 计算日期范围过滤
    def within(y, d):
        return (y > ys or (y == ys and d[4:6] >= f"{ms:02d}")) and \
               (y < ye or (y == ye and d[4:6] <= f"{me:02d}"))
    target = [(y, d) for y, d in all_days if within(y, d)]
    if not target:
        return {"error": "日期范围内无交易日"}
    # ★预热日：start 之前最近 ROLL_DAYS 个可用交易日（只滚动、不输出）
    _warm = [x for x in all_days if x < target[0]][-ROLL_DAYS:]
    _target_set = set(target)
    loop_days = _warm + target
    if gaps is not None and len(_warm) < ROLL_DAYS:
        gaps["warmup"] = (f"start 前仅取到 {len(_warm)}/{ROLL_DAYS} 个预热交易日"
                          f"（{years[0]} 年前一年分钟数据缺失）→ 区间头部部分交易日量能比仍为 NaN")
    # rolling 缓存：code -> v30 序列 + first5 序列（仅保留 ROLL_DAYS 窗口）
    v30_hist, f5_hist = {}, {}
    out = {}
    print(f"计算 {len(target)} 个交易日（{start} ~ {end}），预热 {len(_warm)} 日...", flush=True)
    _nt = 0
    for i, (y, d) in enumerate(loop_days):
        _is_target = (y, d) in _target_set
        df = read_day(y, d)
        if df is None or df.empty or "trade_time" not in df.columns:
            if _is_target:
                out[d] = {}
            continue
        df["hhmm"] = df["trade_time"].astype(str).str[11:16]
        # ★2026-09-13 开盘根动态识别：
        #   本机 1m 源（mootdx fenshi）第一根是 09:31，不存在 09:30（集合竞价单笔）
        #   —— 原实现固定取 "09:30"，本机永远取不到根 → 信号恒空。
        #   改为"取当日最早一根作开盘量基准"（有 09:30 则行为与原口径一致）。
        _hh = sorted({h for h in df["hhmm"].dropna().unique() if h})
        if not _hh:
            if _is_target:
                out[d] = {}
            continue
        h0 = _hh[0]
        t0 = int(h0[:2]) * 60 + int(h0[3:5])
        _mins = (df["hhmm"].str[:2].astype(int) * 60 + df["hhmm"].str[3:5].astype(int))
        f30 = df[_mins == t0].set_index("code")
        f5 = df[(_mins > t0) & (_mins <= t0 + SIGNAL_WINDOW)].groupby("code")["vol"].sum()
        _pre_map = load_preclose(d)
        sig = {}
        for code in f30.index:
            v30 = f30.loc[code, "vol"]
            if v30 is None or v30 != v30:
                continue
            v30 = float(v30)
            hist_v = v30_hist.setdefault(code, [])
            hist_f = f5_hist.setdefault(code, [])
            # 量能比（PIT：仅历史窗口）
            base_v = float(np.mean(hist_v)) if len(hist_v) >= ROLL_DAYS else np.nan
            base_f = float(np.mean(hist_f)) if len(hist_f) >= ROLL_DAYS else np.nan
            open_px = float(f30.loc[code, "open"])
            # 前收盘：优先行情库 preclose（正确基准）→ 回退数据自带列
            pre = _pre_map.get(str(code).upper())
            if pre is None:
                _pv = f30.loc[code, "pre_close"] if "pre_close" in f30.columns else None
                pre = float(_pv) if _pv is not None and _pv == _pv else None
            if pre is not None and pre > 0:
                gap = open_px / pre - 1
                gap = max(-0.20, min(0.20, gap))          # 除权/口径噪声限幅
            else:
                gap = np.nan
            f5v = float(f5.get(code, np.nan)) if code in f5.index else np.nan
            if np.isfinite(gap) and np.isfinite(base_v) and base_v > 0:
                v30_ratio = v30 / base_v
                f5_ratio = f5v / base_f if np.isfinite(f5v) and base_f and base_f > 0 else np.nan
                # 综合强度分 0-10：量能(0-4) + 方向(0-3) + 承接(0-3)
                sc_vol = 0.0 if v30_ratio <= 0 else min(max(np.log2(v30_ratio) / 2 + 2, 0), 4)   # ratio=1→2分, 4→3分, 16→4分
                sc_dir = 0 if not np.isfinite(gap) else min(max(gap * 20 + 1.5, 0), 3)  # gap≥7.5%→3分
                sc_f5 = 0.0 if not np.isfinite(f5_ratio) or f5_ratio <= 0 else min(max(np.log2(f5_ratio) / 2 + 1.5, 0), 3)
                sig[code] = {
                    "gap": round(gap, 4),
                    "v30_ratio": round(v30_ratio, 3),
                    "first5_ratio": round(f5_ratio, 3) if np.isfinite(f5_ratio) else None,
                    "strength": round(min(sc_vol + sc_dir + sc_f5, 10), 2),
                }
            # 更新 rolling 窗口（该 code 当日有数据即记录，无信号也记录量能）
            hist_v.append(v30)
            if np.isfinite(f5v):
                hist_f.append(f5v)
            if len(hist_v) > ROLL_DAYS * 2:
                v30_hist[code] = hist_v[-ROLL_DAYS * 2:]
            if len(hist_f) > ROLL_DAYS * 2:
                f5_hist[code] = hist_f[-ROLL_DAYS * 2:]
        if _is_target:
            out[d] = sig
            _nt += 1
            if _nt % 20 == 0:
                print(f"  {_nt}/{len(target)} ({d}) 信号 {len(sig)} 只", flush=True)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2019-01", help="起始 YYYY-MM")
    ap.add_argument("--end", default="2019-01", help="结束 YYYY-MM")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--out", default=None, help="输出文件名（默认 logs/auction_signal.json，防覆盖可指定区间后缀）")
    args = ap.parse_args()
    if args.status:
        if OUT.exists():
            d = json.loads(OUT.read_text(encoding="utf-8"))
            days = list(d.keys())
            print(f"auction_signal.json: {len(days)} 个交易日 {days[0] if days else '-'} ~ {days[-1] if days else '-'}")
        else:
            print("auction_signal.json 不存在")
        return
    _gaps: dict = {}
    r = compute_signals(args.start, args.end, _gaps)
    if "error" in r:
        print(f"[错误] {r['error']}")
        return 1
    for _k, _v in (_gaps or {}).items():
        print(f"[数据缺口] {_k}: {_v}")
    # ★#413 幂等：数据源未更新（本次日期集合与已有同源文件相同）→ 跳过写文件，
    #   防每日管道每 4h 跑出相同 66 天、写 21MB 重复文件（供应商 1 分钟卡 08-07 时的膨胀根因）
    _existing = sorted(
        [p for p in glob.glob(str(BASE / "logs" / "auction_signal_*.json")) if "_sina_" not in p],
        key=lambda p: Path(p).stat().st_mtime)
    if _existing:
        try:
            _prev = json.loads(Path(_existing[-1]).read_text(encoding="utf-8"))
            if isinstance(_prev, dict) and isinstance(r, dict) and set(_prev.keys()) == set(r.keys()):
                _mx = max(r.keys()) if r else ""
                print(f"数据源未更新（日期集合与已有文件相同，最新 {_mx}），跳过写文件")
                return 0
        except Exception:
            pass
    # ★2026-08-10 输出时间戳文件名（防环境写保护+保留历史；读取方 glob 取最新）
    out_path = Path(args.out) if args.out else OUT
    if args.out is None:
        out_path = BASE / "logs" / f"auction_signal_{datetime.now():%Y%m%d_%H%M%S}.json"
    out_path.write_text(json.dumps(r, ensure_ascii=False), encoding="utf-8")
    print(f"\n已存 {out_path}（{len(r)} 个交易日）")
    # 概况：strength 分布
    ss = [v["strength"] for day in r.values() for v in day.values()]
    if ss:
        a = np.array(ss)
        print(f"strength 分布: n={len(a)} 均值={a.mean():.2f} 中位={np.median(a):.2f} "
              f"≥6 占比={(a>=6).mean():.1%} ≥8 占比={(a>=8).mean():.2%}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
