# -*- coding: utf-8 -*-
r"""data/price_basis.py — 价格「基准」的唯一实现（qfq 混存序列的重建 / 除权因子）

═══ 为什么需要这个模块（2026-11-21 实测，详见 docs/qfq基准错位修复_20261121.md）═══
`bars.db::daily_bar` 的 `adjust='qfq'` 是**厂商快照（锚定取数日）+ 日增量原始价**混存：
每次取数当日 qfq == 原始价，而除权发生后**历史行没有被重锚** ⇒ 除权日边界出现台阶。
实测（只读探针 `_tmp/khquant_review_20261121/qfq_basis_probe.py`）：
2026 年 4,454 个可核对除权事件里 **144 个（3.2%）** 的 `close_t/close_{t-1}-1`
与交易所 `pct_chg` 相差 >0.5pp，最大 **−33.02pp**（送转股）。
⇒ **日收益可信（`close/preclose-1` 与 `pct_chg` 一致），价格水平不可信**（跨除权日）。

═══ 本模块给两种口径 ═══
1. `consistent_frame(df)` / `basis_factor(close, preclose)`（**B 方案**）
   用「每行 close/preclose 的日收益」把序列**重建成基准一致**的，锚定**最后一行**
   （末行价格不变 ⇒ 与"当前价"一致；历史行按累计除权因子缩放）。
   只读派生，**不改库**；当日收盘后即可用。
2. `event_factor(prev_close, preclose)`（**A 方案**的因子，落库用）
   单个除权事件的缩放因子 k = preclose / 当日之前最近一根 close（当前存量值）。
   `data/reanchor_qfq_events.py` 用它按事件重锚存量库；两者口径一致：
   A 把 B 的因子固化到库里，之后 B 的因子自动退化为 1（幂等）。

═══ 口径纪律（不可违反）═══
* **收益类**一律 `close/preclose-1`（交易所口径，除权后前收盘）；**禁止**用 qfq close 比值。
* **价格类**（新高/分位/振幅/均线/ST 价格档）用 `basis="preclose"` 的面板（本模块产物）。
* 派生不写库：`consistent_frame` 返回副本，入参不改。
"""
from __future__ import annotations

import numpy as np
import pandas as pd

__all__ = ["OHLC_COLS", "basis_factor", "consistent_frame", "consistent_stats",
           "daily_ret", "event_factor", "panel_basis", "pit_frame", "selftest"]

#: 需要随基准一起缩放的列（volume/amount/turn/pct_chg 是**量/金额/比率**，不缩放）
OHLC_COLS = ("open", "high", "low", "close", "preclose")

_EPS = 1e-9          # |f-1| 超过它才算"被缩放"（浮点噪声 < 1e-12）

_BASIS_ALLOWED = ("raw", "preclose", "factors")
_BASIS_WARNED = []


def panel_basis() -> str:
    """回测/因子面板的**默认价格口径**（唯一真源：`config/params.yaml::data.price_basis`）。

    取值：raw（库内 qfq 原样）/ preclose（收益链重建，R391 B）/ factors（raw×因子，R393 C）。
    缺配置 → "factors"（C 方案默认）；非法值 → 回退 "factors" 并**只告警一次**。
    """
    try:
        import yaml
        cfg = yaml.safe_load((BASE / "config" / "params.yaml").read_text(encoding="utf-8")) or {}
        b = str(((cfg.get("data") or {}).get("price_basis") or "factors")).strip().lower()
    except Exception:
        b = "factors"
    if b not in _BASIS_ALLOWED:
        if b not in _BASIS_WARNED:
            _BASIS_WARNED.append(b)
            print("[price_basis][warn] 非法 price_basis=%r → 回退 factors（允许 %s）"
                  % (b, "/".join(_BASIS_ALLOWED)))
        b = "factors"
    return b


def daily_ret(close, preclose) -> pd.Series:
    """日收益（交易所口径）：close/preclose-1；preclose 缺失/非正 → 退化为 close.pct_change()。

    ★这是全仓**唯一**允许的"日收益"定义（收益类口径）。返回与 close 同索引的 Series。
    """
    c = pd.to_numeric(pd.Series(close), errors="coerce").astype(float)
    if preclose is None:
        return c.pct_change()
    p = pd.to_numeric(pd.Series(preclose), errors="coerce").astype(float)
    ok = p.notna() & (p > 0) & c.notna() & (c > 0)
    r = (c / p - 1.0).where(ok)
    return r.fillna(c.pct_change())


def basis_factor(close, preclose) -> pd.Series:
    """把「混存 qfq」重建成「基准一致」所需的逐行缩放因子 f（**锚定末行**：f[-1] == 1）。

    推导：要求 P'_i / P'_{i-1} == g_i（g_i = close_i/preclose_i），且 P'_T = P_T
         ⇒ P'_i = P_T / Π_{j=i+1..T} g_j  ⇒ f_i = P'_i / P_i。

    preclose 缺失处用 ``close_i/close_{i-1}`` 兜底（= 现状口径，不做修正，f 不变）。
    返回与 close 同索引的 Series；长度 <2 或价格缺失的行取 1.0。
    """
    c = pd.to_numeric(pd.Series(close), errors="coerce").astype(float)
    n = len(c)
    if n == 0:
        return pd.Series(dtype=float)
    if preclose is None:
        g = c / c.shift()
    else:
        p = pd.to_numeric(pd.Series(preclose), errors="coerce").astype(float)
        g = (c / p).where(p.notna() & (p > 0) & (c > 0))
        g = g.fillna(c / c.shift())
    # 非法 g（≤0 / NaN / inf）→ 1.0（该日不提供缩放信息，因子延续后一行）
    g = g.where(np.isfinite(g) & (g > 0), 1.0)
    # q_i = Π_{j=i+1..T} g_j（q_T = 1）：反序 cumprod 后错位
    cp = g.iloc[::-1].cumprod()
    q = pd.Series(1.0, index=c.index, dtype=float)
    if n > 1:
        q.iloc[:-1] = cp.iloc[:-1].values[::-1]
    f = c.iloc[-1] / (c * q)
    f = f.where(np.isfinite(f) & (f > 0), 1.0)
    f.iloc[-1] = 1.0
    return f


def consistent_frame(df: pd.DataFrame, cols=OHLC_COLS) -> pd.DataFrame:
    """返回**基准一致**的副本（按 ``basis_factor`` 缩放 OHLC+preclose；其余列原样）。

    入参不改（返回 copy）。缺 close/preclose 列 → 原样返回（不猜）。
    """
    if df is None or len(df) == 0 or "close" not in df.columns:
        return df
    pre = df["preclose"] if "preclose" in df.columns else None
    f = basis_factor(df["close"], pre)
    out = df.copy()
    for c in cols:
        if c in out.columns:
            out[c] = pd.to_numeric(out[c], errors="coerce").astype(float) * f.values
    return out


def consistent_stats(df: pd.DataFrame) -> dict:
    """派生口径的体检数字（日志/守卫用）：被缩放行数、最大偏离、最晚被缩放日。"""
    if df is None or len(df) == 0 or "close" not in df.columns:
        return {"rows": 0, "n_scaled": 0, "max_abs_pct": 0.0, "last_scaled_date": ""}
    pre = df["preclose"] if "preclose" in df.columns else None
    f = basis_factor(df["close"], pre)
    dev = (f - 1.0).abs()
    hit = dev > _EPS
    dates = df["date"].astype(str) if "date" in df.columns else pd.Series([""] * len(df))
    return {"rows": int(len(df)),
            "n_scaled": int(hit.sum()),
            "max_abs_pct": float(dev.max() * 100.0) if len(dev) else 0.0,
            "last_scaled_date": str(dates[hit].max()) if hit.any() else ""}


def pit_frame(df: pd.DataFrame, asof=None) -> pd.DataFrame:
    """**C 方案的可执行形态**：把序列截到 ``asof``（含）并按**当日基准**重锚。

    "当日基准前复权" = 以观察日 asof 的收盘价为锚，历史行按累计因子缩放
    ⇒ asof **之后**发生的除权不会回头改写 asof 及以前的价格（PIT 稳定）。
    实现上就是 `consistent_frame(df[date <= asof])`——**收益链 + 锚定末行**天然满足 PIT。

    真正的 C（存不复权 + 复权因子表）尚未落地：库内 `adjust='none'` 仅 2026-09-29 起
    有系统性覆盖，1990~2026 的不复权全历史需要一次数据工程，见
    docs/qfq基准错位修复_20261121.md §五。
    """
    if df is None or len(df) == 0:
        return df
    if asof is None:
        return consistent_frame(df)
    if "date" in df.columns:
        sub = df[df["date"].astype(str) <= str(asof)]
    else:
        sub = df.loc[:asof]
    return consistent_frame(sub)


def event_factor(prev_close: float, preclose: float) -> float:
    """单个除权事件的缩放因子 k（A 方案落库用）。

    k = preclose(除权日) / close(除权日前一交易日，当前存量值)。
    · k≈1（|k-1|≤5e-5，约 1 个价位的相对误差）⇒ 已经一致，返回 1.0（幂等）
    · 入参非法（≤0 / NaN）⇒ 返回 1.0（调用方负责计数并跳过，**不猜**）
    """
    try:
        p, pc = float(prev_close), float(preclose)
    except (TypeError, ValueError):
        return 1.0
    if not (np.isfinite(p) and np.isfinite(pc) and p > 0 and pc > 0):
        return 1.0
    k = pc / p
    if abs(k - 1.0) <= 5e-5:
        return 1.0
    return k


# ──────────────────────────────────────────────────────────────────────
# 自检（守卫与 CLI 共用；不读库）
# ──────────────────────────────────────────────────────────────────────
def selftest() -> list:
    """5 条口径自检 → [(名称, 是否通过, 详情)]"""
    out = []

    def chk(name, ok, detail=""):
        out.append((name, bool(ok), detail))

    # ① 无除权：preclose == 前收 ⇒ 因子全 1（派生是恒等变换）
    df = pd.DataFrame({"date": ["d1", "d2", "d3"], "close": [10.0, 10.5, 11.0],
                       "preclose": [np.nan, 10.0, 10.5],
                       "open": [9.9, 10.2, 10.6], "high": [10.1, 10.6, 11.1],
                       "low": [9.8, 10.1, 10.5]})
    f = basis_factor(df["close"], df["preclose"])
    chk("① 无除权 ⇒ 因子全 1", np.allclose(f.values, 1.0), f.round(8).tolist())

    # ② 现金分红台阶：末行 11.30、preclose 11.35，前一行错存为 11.60
    df2 = pd.DataFrame({"date": ["d1", "d2"], "close": [11.60, 11.30],
                        "preclose": [11.71, 11.35]})
    f2 = basis_factor(df2["close"], df2["preclose"])
    fix = consistent_frame(df2)
    chk("② 分红台阶被重锚（前一收 == 今 preclose）",
        abs(fix["close"].iloc[0] - 11.35) < 1e-6 and abs(fix["close"].iloc[1] - 11.30) < 1e-9,
        "f=%s fixed=%s" % (f2.round(6).tolist(), fix["close"].round(4).tolist()))

    # ③ 送转（10 送 10）：preclose = 前收/2 ⇒ 修正后日收益回到 -0.44%
    df3 = pd.DataFrame({"date": ["d1", "d2"], "close": [22.60, 11.30],
                        "preclose": [22.80, 11.25]})
    fix3 = consistent_frame(df3)
    r = fix3["close"].pct_change().iloc[-1]
    chk("③ 送转台阶被重锚（收益回到 close/preclose-1）",
        abs(r - (11.30 / 11.25 - 1)) < 1e-9, "r=%.6f%%" % (r * 100))

    # ④ preclose 缺失 ⇒ 退化为 close 比值，不制造修正
    df4 = pd.DataFrame({"date": ["d1", "d2"], "close": [10.0, 10.2], "preclose": [np.nan, np.nan]})
    f4 = basis_factor(df4["close"], df4["preclose"])
    chk("④ preclose 缺失 ⇒ 因子 1（不猜）", np.allclose(f4.values, 1.0), f4.tolist())

    # ⑤ event_factor：已一致 ⇒ 1；不一致 ⇒ 精确比值；非法 ⇒ 1
    # ⑥ PIT：asof=第 2 行时，第 3 行的送转不得改写 asof 及以前的价格
    df6 = pd.DataFrame({"date": ["d1", "d2", "d3"], "close": [10.0, 10.2, 5.1],
                        "preclose": [np.nan, 10.0, 5.1]})
    pit2 = pit_frame(df6, asof="d2")
    chk("⑥ PIT：asof 之后的除权不改写 asof 前价格",
        len(pit2) == 2 and abs(pit2["close"].iloc[-1] - 10.2) < 1e-9,
        "pit rows=%d last=%s" % (len(pit2), pit2["close"].iloc[-1] if len(pit2) else None))

    chk("⑤ event_factor 幂等/精确/兜底",
        event_factor(11.60, 11.35) == 11.35 / 11.60
        and event_factor(11.35, 11.35) == 1.0
        and event_factor(0, 11.35) == 1.0,
        "k=%.8f" % event_factor(11.60, 11.35))
    return out


def _main() -> int:
    bad = 0
    for name, ok, detail in selftest():
        print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))
        bad += 0 if ok else 1
    print("PASS %d / FAIL %d" % (len(selftest()) - bad, bad))
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(_main())
