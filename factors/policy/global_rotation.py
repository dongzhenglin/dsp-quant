# -*- coding: utf-8 -*-
"""factors/policy/global_rotation.py — 跨资产轮动信号（2026-08-14 因子池 P0 落地）

★基于因子池研究（跨资产轮动规格 v1 + 切换优化 + N福研究）：
  级1 a_share_weak：四指数（沪深300/中小综指/创业板指/中证A500）MA10 3/4 投票判 A 股弱市
  级2 global_rotation：弱市时 9 只全球 ETF 代理池 25 日对数加权动量×R² 排名选最强
  定位 = 防守卡（A股弱市→提示加配黄金/债券/现金），非强制调仓。

数据源（因子池缓存，只读）：
  因子池/output/cache/wufu_idx.parquet（4 指数，1847 天）
  因子池/output/cache/wufu_etf.parquet（9 ETF 代理池，1847 天）

输出：output/global_rotation.json {date, a_share_weak, weak_vote, global_rotation, params}
接入：门户/择时页读本 JSON 显示「防守卡」；17:35 盘后扫描链可调。
"""
import json
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

# ★2026-09-14 修复：原为硬编码相对路径 → 依赖启动 cwd；改为锚定仓库根。
CACHE = BASE / "data" / "factorpool" / "output" / "cache"      # 供应商交付（优先级最高）
# ★2026-09-14 本地自建缓存（scripts/build_wufu_cache.py 产物）：供应商交付物缺失时兜底，
#   避免「五福轮动」摆件长期无数据；供应商文件存在时永远优先（不污染供应商目录）。
LOCAL_CACHE = BASE / "data" / "cache" / "wufu"
CACHE_DIRS = [CACHE, LOCAL_CACHE]
OUT = BASE / "output" / "global_rotation.json"

# 规范资产池：ETF_CN 的口径 + 对应场内代码（自建缓存与供应商缓存共用这一套标准）
ETF_CODE = {
    "黄金": "518880", "纳指": "513100", "标普500": "513500", "日经": "513520",
    "德国": "513030", "有色": "512400", "豆粕": "159985", "黄金2": "518800",
    "沪深300": "510300",
}


class ExtPoolMissing(RuntimeError):
    """外部因子池（data/factorpool/）未接入时抛出——调用方据此降级而非崩溃。"""


def _read_cache(name: str):
    """供应商缓存优先；缺失时读本地自建缓存 data/cache/wufu/。"""
    for d in CACHE_DIRS:
        f = d / name
        if f.exists():
            try:
                return pd.read_parquet(f)
            except Exception as e:
                raise ExtPoolMissing(f"五福轮动缓存损坏：{f}（{e}）")
    raise ExtPoolMissing(
        "五福轮动缓存缺失（供应商 %s 与本地自建 %s 都不存在）。"
        "供应商交付物放入 data/factorpool/output/cache/，或运行 scripts/build_wufu_cache.py 生成本地缓存。"
        % (CACHE / name, LOCAL_CACHE / name))


def _read_meta() -> dict:
    """读取缓存旁的 wufu_meta.json（覆盖率/来源），缺失返回 {}。"""
    for d in CACHE_DIRS:
        f = d / "wufu_meta.json"
        if f.exists():
            try:
                return json.loads(f.read_text(encoding="utf-8"))
            except Exception:
                pass
    return {}


def _cache_source() -> str:
    return "supplier" if (CACHE / "wufu_etf.parquet").exists() else "local"

# 级1：四指数（与因子池规格一致）
IDX_COLS = ["沪深300", "中小综指", "创业板指", "中证A500"]
# 级2：9 只全球 ETF 代理池（GLOBAL_ETF 中文名映射）
ETF_CN = {
    "黄金": "黄金ETF", "纳指": "纳指ETF", "标普500": "标普500ETF", "日经": "日经ETF",
    "德国": "德国ETF", "有色": "有色金属ETF", "豆粕": "豆粕ETF", "黄金2": "黄金ETF2",
    "沪深300": "沪深300ETF",
}
MIN_HOLD = 3          # 最小持有期（天）
CONFIRM = 1           # 换仓确认
R2_MIN = 0.4          # 动量×R² 过滤
MA10_WIN = 10


def _momentum_r2(series, window=25):
    """25 日对数加权线性回归：年化动量 × R²（权重 1→2 递增，与因子池 accept16 同口径）"""
    s = series.dropna().tail(window)
    if len(s) < window:
        return None
    y = np.log(s.values.astype(float))
    x = np.arange(len(y))
    w = np.linspace(1, 2, len(y))
    xm = np.average(x, weights=w)
    ym = np.average(y, weights=w)
    cov = np.average((x - xm) * (y - ym), weights=w)
    var = np.average((x - xm) ** 2, weights=w)
    if var < 1e-12:
        return None
    b = cov / var
    a = ym - b * xm
    yhat = a + b * x
    ss_res = np.sum(w * (y - yhat) ** 2)
    ss_tot = np.sum(w * (y - ym) ** 2)
    r2 = 1 - ss_res / ss_tot if ss_tot > 0 else 0.0
    return float(b * 252), float(r2)   # 年化动量（log 斜率×252）, R²


def compute() -> dict:
    idx = _read_cache("wufu_idx.parquet")
    etf = _read_cache("wufu_etf.parquet")
    # ★2026-09-14 覆盖度闸门：弱市投票口径是「4 指数中 ≥3 跌破 MA10」，
    #   指数不齐时该判定永远不可能成立（等于静默失效）→ 宁可不发布防守卡。
    _lack_idx = [c for c in IDX_COLS if c not in idx.columns]
    if _lack_idx:
        raise ExtPoolMissing(
            "指数覆盖不足：缺少 " + "、".join(_lack_idx) + "（弱市投票需 4 指数齐备）；"
            "补齐后自动出图（scripts/build_wufu_cache.py）")
    date = idx.index.max().strftime("%Y-%m-%d")

    # 级1：四指数 MA10 3/4 投票（滞回退出需 ≥3 站上）
    ma10 = idx.rolling(MA10_WIN).mean()
    below = (idx.iloc[-1] < ma10.iloc[-1])
    weak_vote = int(below.sum())
    a_share_weak = weak_vote >= 3

    # 级2：弱市时全球 ETF 动量×R² 排名
    global_rotation = None
    if a_share_weak:
        ma10e = etf.rolling(MA10_WIN).mean()
        cands = []
        for col in etf.columns:
            mom = _momentum_r2(etf[col])
            if not mom:
                continue
            m_ann, r2 = mom
            above_ma10 = etf[col].iloc[-1] > ma10e[col].iloc[-1]
            if r2 >= R2_MIN and above_ma10:
                cands.append((m_ann * r2, col, m_ann, r2))
        if cands:
            cands.sort(key=lambda x: -x[0])
            score, col, m_ann, r2 = cands[0]
            global_rotation = {
                "code": col, "name": ETF_CN.get(col, col),
                "score": round(score, 4), "momentum_ann": round(m_ann, 4),
                "r2": round(r2, 4), "note": "A股弱市 → 动量×R² 最强全球资产（防守建议）",
            }

    out = {
        "date": date,
        "a_share_weak": a_share_weak,
        "weak_vote": weak_vote,
        "global_rotation": global_rotation,
        "params": {"min_hold": MIN_HOLD, "confirm": CONFIRM, "r2_min": R2_MIN, "ma10": MA10_WIN},
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


def widget() -> dict:
    """★2026-08-16 五福轮动门户摆件数据：9 只全球 ETF 代理池常态动量面板（不依赖弱市）。
    供 /api/live/wufu_rotation（门户常显摆件；弱市防守建议仍读 global_rotation.json）。

    ★2026-09-14 两种缓存列名：
      · 本地自建缓存（scripts/build_wufu_cache.py）→ **规范列名**（见 ETF_CODE），按名取用；
      · 供应商缓存 → 列名在生成时损坏（GBK 乱码）→ 退回按净值轨迹推断的位置映射。
    缺失资产返回 mom_ann=None 的空行（门户渲染为「待补齐」），并在 coverage 里列明。
    """
    etf = _read_cache("wufu_etf.parquet")
    cols = [str(c) for c in etf.columns]
    canonical = bool(cols) and all(c in ETF_CODE for c in cols)

    if canonical:
        have = {c for c in cols}
        rows_spec = [(c, ETF_CN.get(c, c)) for c in ETF_CODE]           # 全 9 只（含缺失）
        fetched = etf[[c for c in ETF_CODE if c in have]]
    else:
        # 供应商乱码列名 → 位置映射（历史口径，保持兼容）
        legacy = ["沪深300ETF", "黄金ETF", "恒指ETF", "中证500ETF", "日经ETF",
                  "标普500ETF", "纳指ETF", "避险资产", "黄金ETF2"]
        rows_spec = [(c, legacy[i] if i < len(legacy) else "资产%d" % (i + 1))
                     for i, c in enumerate(cols)]
        have = {c for c in cols}
        fetched = etf

    ma10e = fetched.rolling(MA10_WIN).mean() if len(fetched.columns) else None
    assets = []
    for key, name in rows_spec:
        if key not in have or ma10e is None or key not in fetched.columns:
            assets.append({"name": name, "key": key, "ret20": None, "ret60": None,
                           "mom_ann": None, "r2": None, "above_ma10": False,
                           "available": False})
            continue
        s = fetched[key].dropna()
        if len(s) < 60:
            assets.append({"name": name, "key": key, "ret20": None, "ret60": None,
                           "mom_ann": None, "r2": None, "above_ma10": False,
                           "available": False})
            continue
        ret20 = float(s.iloc[-1] / s.iloc[-21] - 1) if len(s) > 21 else None
        ret60 = float(s.iloc[-1] / s.iloc[-61] - 1) if len(s) > 61 else None
        mom = _momentum_r2(s)
        m_ann, r2 = mom if mom else (None, None)
        last_ma = ma10e[key].iloc[-1]
        above = bool(s.iloc[-1] > last_ma) if not (last_ma is None or np.isnan(last_ma)) else False
        assets.append({"name": name, "key": key,
                       "ret20": round(ret20, 4) if ret20 is not None else None,
                       "ret60": round(ret60, 4) if ret60 is not None else None,
                       "mom_ann": round(m_ann, 4) if m_ann is not None else None,
                       "r2": round(r2, 4) if r2 is not None else None,
                       "above_ma10": above, "available": True})

    # 有数据按动量降序在前，缺失的排最后
    assets.sort(key=lambda a: (0 if a.get("available") else 1,
                               -(a["mom_ann"] if a["mom_ann"] is not None else -9)))
    missing = [name for key, name in rows_spec if key not in have]
    meta = _read_meta()
    # ★2026-09-15 新鲜度自述：面板原来只显示「数据日」，滞后要用户自己发现
    #   （用户报「数据仍为 9月14日」正是如此）→ 直接给出 最新交易日 / 滞后天数 / stale 标记。
    _last = etf.index.max().strftime("%Y-%m-%d")
    _latest_td, _lag = "", None
    try:
        from data.cache import DailyCache
        _latest_td = str(DailyCache().latest_trade_date() or "")
    except Exception:
        _latest_td = ""
    if _latest_td:
        try:
            _lag = len(pd.bdate_range(_last, _latest_td)) - 1
        except Exception:
            _lag = None
    return {
        "date": _last,
        "latest_trade_day": _latest_td,
        "lag_days": _lag,
        "stale": bool(_latest_td and _last < _latest_td),
        "assets": assets,
        "source": _cache_source(),
        "coverage": {"have": len(have), "total": len(rows_spec), "missing": missing},
        "pool_spec": {"etf": list(ETF_CODE.keys()), "codes": dict(ETF_CODE),
                      "meta": meta.get("etf") if isinstance(meta.get("etf"), dict) else None},
    }


if __name__ == "__main__":
    r = compute()
    print(f"日期 {r['date']} | a_share_weak={r['a_share_weak']}（投票 {r['weak_vote']}/4）")
    if r["global_rotation"]:
        g = r["global_rotation"]
        print(f"全球轮动建议: {g['name']} score={g['score']} mom={g['momentum_ann']:.1%} R²={g['r2']}")
    else:
        print("全球轮动: 无建议（A股非弱市 或 无 ETF 达标）")
    print(f"输出: {OUT}")
