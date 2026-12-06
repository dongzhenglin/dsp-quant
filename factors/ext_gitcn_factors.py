# -*- coding: utf-8 -*-
"""factors/ext_gitcn_factors.py — 外部策略/因子导入引擎（来源：gitcn.org 收录项目）

定位：把从 gitcn.org（GitHub 项目导航站）收录项目里甄别出的、**日线数据可算且库中无同类**的
      策略/因子，以「配置驱动」方式接入 DSHQuant 因子框架。目录在
      `config/ext_gitcn_factors.yaml`（数据），本模块只负责读取目录 → 在 OHLCV 面板上求值。
      **新增/停用因子 = 改 YAML，不改本文件**（遵守 AGENTS.md「全部模块动态化」铁律）。

来源与溯源：
  - 站点      https://gitcn.org
  - 项目      hugo2046/QuantsPlaybook（券商金工研报复现）、sngyai/Sequoia-X（A股自动选股）
  - 抓取      2026-10-02，codeload.github.com 源码包（raw.githubusercontent.com 本机 DNS 不可达）
  - 逐因子公式出处与去重证据见 `config/ext_gitcn_factors.yaml` 的 src/note 字段，
    以及 `_pb_analysis/quantsplaybook_factor_candidates.md`（挖掘报告）、
    `_seq_analysis/sequoia_x_7strategy_factcheck.md`（事实核查报告）。

★ 学术诚实条款：
  1. YAML 中 `direction` 一律 null（未知）→ 未跑实测 IC 前不得当已定向因子消费。
  2. `status: candidate` 的因子**不得**进入决策链；须走 DSHQuant 九步入池流程
     （ICIR 初筛 → 去重 → 组合层 T+1 → 分年度 holdout → 全曲线 → 正交性 → 容量 → 归档）。
  3. 缺所需面板字段的因子返回全 NaN 并**显式记录**，绝不静默编造。

面板约定（与 factors/alpha191/engine.build_panel 一致，dict[str, DataFrame]）：
  open/high/low/close/preclose/volume/amount/turn/ret，index=日期，columns=代码

用法：
  from factors.ext_gitcn_factors import load_catalog, compute, compute_many, factor_ids
  cat = load_catalog()            # {name: {spec, params, cn, src, ...}}
  s   = compute("chip_arc_60", panel)   # → DataFrame(日期 × 代码)
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

__all__ = ["load_catalog", "compute", "compute_many", "factor_ids", "spec_of",
           "CATALOG_PATH", "SOURCE", "MissingField", "DIRECTIONS"]

CATALOG_PATH = BASE / "config" / "ext_gitcn_factors.yaml"
CATALOG_FALLBACK = BASE / "config" / "ext_gitcn_factors.yaml.example"

SOURCE = "gitcn.org 收录项目（QuantsPlaybook 券商金工研报复现 / Sequoia-X A股选股）"
CATEGORY = "ext_gitcn"
VERSION = 1

# 字段别名：YAML 里写小写面板键；兼容大写写法
_FIELD_ALIAS = {
    "CLOSE": "close", "OPEN": "open", "HIGH": "high", "LOW": "low",
    "VOLUME": "volume", "AMOUNT": "amount", "TURN": "turn",
    "PRECLOSE": "preclose", "RET": "ret",
}


class MissingField(KeyError):
    """因子所需面板字段不存在"""


def _read_yaml(path: Path):
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_catalog(force: bool = False) -> dict:
    """读取因子目录（带缓存）；缺主文件时回退 .example，二者皆缺则返回空字典（不崩）"""
    global _CACHE
    if _CACHE is not None and not force:
        return _CACHE
    path = CATALOG_PATH if CATALOG_PATH.exists() else CATALOG_FALLBACK
    if not path.exists():
        _CACHE = {}
        return _CACHE
    raw = _read_yaml(path) or {}
    out = {}
    for item in (raw.get("factors") or []):
        name = item.get("name")
        if not name:
            continue
        item = dict(item)
        item["params"] = item.get("params") or {}
        item["needs"] = [_FIELD_ALIAS.get(str(n).upper(), str(n)) for n in (item.get("needs") or [])]
        out[name] = item
    _CACHE = out
    return out


_CACHE = None


def factor_ids(include_not_ready: bool = False):
    """因子名列表；默认排除 status=needs_extra（数据不足）"""
    cat = load_catalog()
    if include_not_ready:
        return sorted(cat)
    return sorted(k for k, v in cat.items() if (v.get("status") or "candidate") != "needs_extra")


def spec_of(name: str) -> str:
    return (load_catalog().get(name) or {}).get("spec") or ""


def DIRECTIONS() -> dict:
    """因子名 → 方向（未实测的为 None，消费端必须自行判定，不得默认 +1）"""
    return {k: v.get("direction") for k, v in load_catalog().items()}


# ============================================================
# 基础工具
# ============================================================
def _f(panel, key):
    if key not in panel or panel[key] is None:
        raise MissingField(f"面板缺少字段 {key!r}（因子需要它，拒绝静默降级）")
    return panel[key].astype(float)


def _clean(df):
    return df.replace([np.inf, -np.inf], np.nan)


def _lag_weights(panel, window, mode="turn", halflife=None):
    """窗口内**滞后权重** w_k（k=0 为当前日），满足 Σ_{k<W} w_k = 1（逐 (日期, 股票)）。

    mode='turn'  : w_k = t_{t-k} · Π_{j=0..k-1}(1 - t_{t-j})  （研报原式的滞后展开；t=换手率∈[0,1]）
    mode='amount': w_k = 0.5^(k/hl) / Σ_j 0.5^(j/hl)           （指数核；成交额不是比率，故不用原式）

    返回：ndarray 形状 (window, T, N) —— 第 0 轴为滞后 k，后两轴与面板一致。

    ★调用纪律（历史 bug G1/G2/G3，勿重蹈）：
      用 w 做**一次**窗口加权和 `Σ_k w[k] * series[t-k]`；**绝不能再套 rolling**（会变成双重
      窗口 → 实测全 NaN）。实现里一律用 `np.asarray(...)` 走位置索引，**不依赖行/列标签对齐**
      （历史 bug：两边 columns 标签不同，`*`/`.add` 按标签联合 → 结果错或全 NaN）。
    """
    src = np.asarray(_f(panel, mode), dtype=float)          # (T, N)
    T = src.shape[0]
    out = np.full((window,) + src.shape, np.nan)
    if mode == "turn":
        one_minus = np.clip(1.0 - src, 0.0, 1.0)
        one_minus = np.where(np.isfinite(one_minus), one_minus, 1.0)
        for k in range(window):
            lag = np.full_like(src, np.nan)
            if k < T:
                lag[k:, :] = src[:T - k, :]
            # 遮蔽 k 步之前的数据（不足 k 步的日期无定义）
            if k > 0:
                lag[:k, :] = np.nan
            # g_k = Π_{j=0..k-1} one_minus.shift(j)
            g = np.ones_like(src)
            for j in range(k):
                sh = np.full_like(src, np.nan)
                if j < T:
                    sh[j:, :] = one_minus[:T - j, :]
                g = g * sh
            out[k] = lag * g
        # 归一：Σ_{k<W}（可在该日计算的）权重 → 1
        with np.errstate(invalid="ignore"):
            s = np.nansum(out, axis=0)
            out = out / np.where(s > 0, s, np.nan)
    else:
        hl = float(halflife) if halflife else max(1.0, window / 3.0)
        gk = np.power(0.5, np.arange(window) / hl)
        gk = gk / gk.sum()
        for k in range(window):
            if k < T:
                out[k, k:, :] = gk[k]
    return out


def _kernel_weighted(panel, window, series, mode="turn", halflife=None):
    """**单次**窗口加权和 `Σ_k w_k · series[t-k]`（w 由 _lag_weights 给出，Σw=1）。

    全程按位置（numpy）运算，避免标签对齐陷阱；窗口不足或含 NaN 的格子保持 NaN。
    ★形状鲁棒：series 允许是 1-D（单列，pandas 会降维成 Series）或 2-D，内部统一升维再还原。
    """
    W = _lag_weights(panel, window, mode=mode, halflife=halflife)   # (window, T, N)
    x = np.asarray(series, dtype=float)
    one_d = (x.ndim == 1)
    if one_d:
        x = x.reshape(-1, 1)
    if x.ndim != 2:
        raise ValueError("series 必须是 1-D 或 2-D，收到 %d 维" % x.ndim)
    T = x.shape[0]
    acc = np.zeros_like(x)
    for k in range(window):
        sh = np.full_like(x, np.nan)
        if k < T:
            sh[k:, :] = x[:T - k, :]
        acc += np.where(np.isfinite(sh), W[k] * sh, 0.0)
    if one_d:
        acc = acc.ravel()
    return _clean(pd.Series(acc, index=series.index) if one_d
                  else pd.DataFrame(acc, index=series.index, columns=series.columns))


def _rolling_weighted_sum(raw, window):
    """滚动窗口内的加权和 Σ_{i in win} raw_i"""
    return raw.rolling(window, min_periods=max(3, window // 3)).sum()


def _rolling_normalize(raw, window):
    """w_i = raw_i / Σ_{win} raw_i（逐日滚动归一）。注：权重归一现由 _turn_weight 直接完成，
    本函数保留给需要"先归一后加权"的自定义 spec 使用。"""
    denom = raw.rolling(window, min_periods=window).sum()
    return raw / denom.replace(0.0, np.nan)


def _rolling_weighted_moment(raw_w_norm, series, window, order, center=None):
    """滚动加权矩 Σ w_i * (x_i - center)^order；center 为 None 时用 Σ w_i x_i 作均值"""
    if center is None:
        center = (raw_w_norm * series).rolling(window, min_periods=max(3, window // 3)).sum()
    dev = series - center
    term = raw_w_norm * (dev ** order)
    return term.rolling(window, min_periods=max(3, window // 3)).sum()


# ============================================================
# spec 实现
# ============================================================
def _spec_ma_convergence(panel, params):
    """均线收敛发散族：stack([X, MA5, MA10, MA20, MA60, MA120]) 的纵向 std → -ln(1+std)

    出处：QuantsPlaybook `FactorArithmetic/convergence_factor.py`（开源证券 开源量化评论91）
    """
    x = _f(panel, params.get("x", "close"))
    periods = list(params.get("periods") or [5, 10, 20, 60, 120])
    arrs = [x] + [x.rolling(p, min_periods=max(2, p // 2)).mean() for p in periods]
    stack = np.stack([a.values for a in arrs], axis=0)          # (n_ma, T, N)
    std = np.nanstd(stack, axis=0, ddof=1)                       # 每日纵向离散度
    out = -np.log1p(std)
    return _clean(pd.DataFrame(out, index=x.index, columns=x.columns))


def _spec_cgo(panel, params):
    """CGO 处置效应：RP=Σ w_i·avg_i，CGO=close/RP-1
    w_i ∝ t_i·Π_{j>i}(1-t_j) 归一化；avg=amount/volume（缺 volume 时用 amount 代理）
    出处：QuantsPlaybook 处置效应因子（广发 20170707 资本利得突出量 CGO）
    """
    window = int(params.get("window", 20))
    mode = params.get("turnover_mode", "turn")
    close = _f(panel, "close")
    try:
        v = _f(panel, "volume")
        avg = _clean(_f(panel, "amount") / v.replace(0.0, np.nan))
        avg = avg.where(avg.notna(), close)
    except MissingField:
        avg = close
    # RP = Σ_k g_k · avg_{t-k}（单次窗口加权和；g 已在滞后维度归一 Σg=1）
    rp = _kernel_weighted(panel, window, avg, mode=mode)
    # 覆盖度闸门：不足整窗 → 不给值（避免拿残缺窗口冒充因子值）
    full = _f(panel, mode).rolling(window, min_periods=window).count() == window
    rp = rp.where(full)
    return _clean(close / rp.replace(0.0, np.nan) - 1.0)


def _spec_chip_moment(panel, params):
    """换手率衰减筹码矩 ARC/VRC/SRC/KRC（N=60）
    rc_i = 1 - close_i / close_N（close_N=窗口末收盘）
    出处：QuantsPlaybook 筹码因子（广发 多因子Alpha系列27 `scr_turnover_coefficient_ops.py`）
    """
    window = int(params.get("window", 60))
    order = int(params.get("moment", 1))
    mode = params.get("turnover_mode", "amount")
    close = _f(panel, "close")
    close_n = close.shift(window - 1)
    rc = 1.0 - close / close_n.replace(0.0, np.nan)

    def _kw(series):
        """单次窗口加权和 Σ_k g_k·series_{t-k}（g 已归一）"""
        return _kernel_weighted(panel, window, series, mode=mode)

    arc = _kw(rc)
    # 覆盖度闸门：不足整窗 → 不给值
    full = _f(panel, mode).rolling(window, min_periods=window).count() == window
    arc = arc.where(full)
    if order == 1:
        return _clean(arc)
    dev = rc - arc
    m = _kw(dev ** order)
    n = float(window)
    if order == 2:
        return _clean(n / (n - 1.0) * m)
    vrc = _kw(dev ** 2) * (n / (n - 1.0))
    if order == 3:
        return _clean((n / (n - 1.0) * m) / (vrc ** 1.5).replace(0.0, np.nan))
    if order == 4:
        return _clean((n / (n - 1.0) * m) / (vrc ** 2).replace(0.0, np.nan))
    raise ValueError(f"chip_moment 不支持 order={order}")


def _spec_salience(panel, params):
    """STR/STV 凸显性：σ=|r-r̄|/(|r|+|r̄|+θ) → 截面名次 k → ω=δ^k/mean(δ^k) → cov_20(ω, r)
    出处：QuantsPlaybook 凸显理论STR因子（招商 20221214 / 方正 20221213 / 广发 STV）
    """
    window = int(params.get("window", 20))
    delta = float(params.get("delta", 0.7))
    theta = float(params.get("theta", 0.1))
    mode = params.get("mode", "ret")
    ret = _f(panel, "ret") if mode == "ret" else _f(panel, mode)
    r_bar = ret.mean(axis=1)
    sigma = (ret.sub(r_bar, axis=0)).abs() / (ret.abs().add(r_bar.abs(), axis=0) + theta)
    # 截面降序名次（rank 1 = 最凸显）；用 rank(ascending=False) 得到 1..N
    k = sigma.rank(axis=1, ascending=False)
    omega = (delta ** k)
    omega = omega.div(omega.mean(axis=1), axis=0)
    # cov_20(ω, r)：逐 code 滚动协方差
    cov = omega.rolling(window, min_periods=max(5, window // 2)).cov(ret)
    return _clean(cov)


def _spec_coin_team(panel, params):
    """球队硬币族：隔夜/日间/日内三分收益
    overnight = open/preclose-1；interday = close/preclose-1
    component:
      overnight_distance = |overnight - 截面均值|
      interday_revise    = 0.5*(波动率条件符号翻转 + 换手条件符号翻转)
    出处：QuantsPlaybook FactorZoo/SportBetting.py（方正 20220611 球队硬币因子）
    """
    o, c, pc = _f(panel, "open"), _f(panel, "close"), _f(panel, "preclose")
    overnight = _clean(o / pc.replace(0.0, np.nan) - 1.0)
    interday = _clean(c / pc.replace(0.0, np.nan) - 1.0)
    comp = params.get("component", "overnight_distance")
    if comp == "overnight_distance":
        # ★对齐纪律：必须用 .sub(..., axis=0) 显式按行（日期）减，
        #   直接 `df - series` 会按**列**联合索引，把列数撑到全市场（冒烟测试曾得到 (T,2000)）。
        return _clean(overnight.sub(overnight.mean(axis=1), axis=0).abs())
    if comp == "interday_revise":
        window = int(params.get("window", 20))
        mean20 = interday.rolling(window, min_periods=max(5, window // 2)).mean()
        std20 = interday.rolling(window, min_periods=max(5, window // 2)).std()
        # 波动率条件符号翻转：std20 高于截面均值为 +
        cond = (std20.sub(std20.mean(axis=1), axis=0) > 0).astype(float).replace(0.0, -1.0)
        vol_rev = mean20 * cond
        try:
            turn = _f(panel, "turn")
        except MissingField:
            turn = _f(panel, "amount")
        d_turn = turn.diff()
        cond2 = (d_turn.sub(d_turn.mean(axis=1), axis=0) > 0).astype(float).replace(0.0, -1.0)
        turn_rev = (interday * cond2).rolling(window, min_periods=max(5, window // 2)).mean()
        return _clean(0.5 * (vol_rev + turn_rev))
    raise ValueError(f"coin_team 不支持 component={comp!r}")


def _spec_sqx_htf(panel, params):
    """Sequoia-X 高旗形整理 → 连续分（原为 4 条件 AND 布尔筛）
    条件：40日 high/low>1.6；10日 high/low<1.15；low10>=0.8*high40；vol<0.6*前20日均量
    连续化：每个条件取"越接近/越过阈值越好"的连续量，4 项等权合成分（0~4 区间，越高越像）
    出处：Sequoia-X `strategy/high_tight_flag.py:14-64`
    """
    h, l, c, v = _f(panel, "high"), _f(panel, "low"), _f(panel, "close"), _f(panel, "volume")
    mw = int(params.get("mom_win", 40)); mom_min = float(params.get("mom_min", 1.6))
    tw = int(params.get("tight_win", 10)); tight_max = float(params.get("tight_max", 1.15))
    level_min = float(params.get("level_min", 0.8))
    vw = int(params.get("vol_win", 20)); vol_max = float(params.get("vol_max", 0.6))
    hi_m, lo_m = h.rolling(mw, min_periods=int(mw * 0.8)).max(), l.rolling(mw, min_periods=int(mw * 0.8)).min()
    hi_t, lo_t = h.rolling(tw, min_periods=int(tw * 0.8)).max(), l.rolling(tw, min_periods=int(tw * 0.8)).min()
    c1 = (hi_m / lo_m.replace(0.0, np.nan)) / mom_min              # >=1 满足
    c2 = tight_max / (hi_t / lo_t.replace(0.0, np.nan))            # >=1 满足
    c3 = (lo_t / hi_m.replace(0.0, np.nan)) / level_min           # >=1 满足
    vma = v.shift(1).rolling(vw, min_periods=int(vw * 0.8)).mean()
    c4 = vol_max / (v / vma.replace(0.0, np.nan))                  # >=1 满足（缩量）
    score = sum(x.clip(upper=3.0).fillna(0.0) for x in (c1, c2, c3, c4))
    return _clean(score)


def _spec_sqx_shakeout(panel, params):
    """Sequoia-X 涨停洗盘 → 0/1 标记（布尔，无法算 IC；此处保留原语义供事件研究）
    ★硬缺陷（事实核查确认）：阈值写死 9.5%，ST 5% 板漏判、创业板/科创板 20% 误判。
    出处：Sequoia-X `strategy/limit_up_shakeout.py:12-58`
    """
    o, c, l, v = _f(panel, "open"), _f(panel, "close"), _f(panel, "low"), _f(panel, "volume")
    thr = float(params.get("limit_thr", 0.095)); mult = float(params.get("vol_mult", 2.0))
    prev_ret = c.shift(1) / c.shift(2) - 1.0
    limit_up = (prev_ret >= thr).astype(float)
    bearish = (c < o).astype(float)
    surge = (v > v.shift(1) * mult).astype(float)
    support = (l >= c.shift(1)).astype(float)
    return _clean(limit_up * bearish * surge * support)


def _spec_sqx_uptrend_ld(panel, params):
    """Sequoia-X 上升趋势跌停 → 0/1 标记（原语义）
    出处：Sequoia-X `strategy/uptrend_limit_down.py:11-59`
    """
    c, v = _f(panel, "close"), _f(panel, "volume")
    f, s = int(params.get("ma_fast", 20)), int(params.get("ma_slow", 60))
    thr = float(params.get("limit_thr", 0.095)); mult = float(params.get("vol_mult", 2.0))
    ma_f, ma_s = c.rolling(f).mean(), c.rolling(s).mean()
    up = (ma_f.shift(1) > ma_s.shift(1)).astype(float)
    ret = c / c.shift(1) - 1.0
    ld = (ret <= -thr).astype(float)
    vma = v.rolling(f, min_periods=int(f * 0.8)).mean()
    surge = (v > vma * mult).astype(float)
    return _clean(up * ld * surge)


SPEC = {
    "ma_convergence": _spec_ma_convergence,
    "cgo": _spec_cgo,
    "chip_moment": _spec_chip_moment,
    "salience": _spec_salience,
    "coin_team": _spec_coin_team,
    "sqx_htf": _spec_sqx_htf,
    "sqx_shakeout": _spec_sqx_shakeout,
    "sqx_uptrend_ld": _spec_sqx_uptrend_ld,
}


# ============================================================
# 对外计算入口
# ============================================================
def compute(name: str, panel: dict) -> pd.DataFrame:
    """按目录求值单个因子 → DataFrame(日期 × 代码)。未知 name / spec 抛 KeyError（不静默）"""
    cat = load_catalog()
    if name not in cat:
        raise KeyError(f"因子目录中无 {name!r}（检查 config/ext_gitcn_factors.yaml）")
    rec = cat[name]
    spec = rec.get("spec")
    if spec not in SPEC:
        raise KeyError(f"因子 {name!r} 的 spec={spec!r} 无实现（可选：{sorted(SPEC)}）")
    # 字段就绪检查：缺字段直接抛 MissingField（不静默返回 NaN）
    for fld in rec.get("needs") or []:
        if fld not in panel or panel[fld] is None:
            raise MissingField(f"因子 {name!r} 需要面板字段 {fld!r}，当前面板没有")
    out = SPEC[spec](panel, rec.get("params") or {})
    return _clean(out)


def compute_many(panel: dict, names=None, progress=None) -> dict:
    """批量求值；单个因子失败只记入 errors，不影响其余（返回 (results, errors)）"""
    names = list(names) if names else factor_ids()
    results, errors = {}, {}
    for i, n in enumerate(names, 1):
        try:
            results[n] = compute(n, panel)
        except Exception as e:
            errors[n] = f"{type(e).__name__}: {e}"
        if progress:
            progress(i, len(names), n)
    return results, errors


if __name__ == "__main__":
    import io
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    cat = load_catalog()
    print("目录路径:", CATALOG_PATH, "存在:", CATALOG_PATH.exists())
    print("因子数:", len(cat), "可算:", len(factor_ids()))
    for k, v in cat.items():
        print("  %-22s %-16s spec=%-16s status=%s" % (k, v.get("cn"), v.get("spec"), v.get("status")))
    print("spec 实现:", sorted(SPEC))
