# -*- coding: utf-8 -*-
"""data/build_factor_lifecycle.py  内部因子池「滚动 ICIR 月度时序」接入（2026-09-15）

问题
----
因子页「生命周期」Tab 读 data/factorpool/output/ui_data/factor_lifecycle_*.json
（原设计是外包交付字段）。内部因子池已入池 215 个（横截面 209 / 时序 6），
但该文件从未产生  页面只显示「生命周期数据未接入：跑 lifecycle.py --evaluate ...」。

本脚本做什么
------------
复用评估链同一口径（bars.db qfq、月末截面、T+20 日收益标签），逐因子计算
**月末 RankIC 序列**，再算**滚动 6 个月（120 交易日）ICIR** 作为 icir120，
写成 UI 数据包  因子页自动出图。

口径（不夸大）
--------------
 横截面因子：monthly RankIC(因子值, 未来20日收益)  icir[t] = mean/std(窗口内 IC)
 时序因子（EPU 等）：月度因子值 vs 未来1月市场收益  滚动 Spearman IC（水平值，非 ICIR）

 ★2026-09-15 多窗口补齐（因子页「ICIR60」列此前只能用 ICIR120 顶替 → 口径错标）：
   icir60      = 滚动 3 月（≈60 交易日）IC 的 mean/std      ← 因子页/体检 ICIR60 列真值
   icir120     = 滚动 6 月（≈120 交易日）IC 的 mean/std     ← 原口径，保持领先不变
   ic60_short  = 近 3 月 IC 均值（IC 水平；<0 = 近端转负 → 衰减预警，接风控层六态）
 Windows 未满窗一律输出 null（不拿小样本冒充稳定度）；因子整体不足则不收录（记入 skipped）

用法
----
  python data/build_factor_lifecycle.py                 # 全量（默认 800 只，2019-01 起）
  python data/build_factor_lifecycle.py --n-codes 500 --start 2020-01-01
  python data/build_factor_lifecycle.py --ids alpha191_001,lowvol,epu_level
  python data/build_factor_lifecycle.py --list-skipped
"""
from __future__ import annotations

import argparse
import json
import hashlib
import sys
import threading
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

from data.cache import DailyCache                                    # noqa: E402
from factors.pool.registry import FactorRegistry                     # noqa: E402
from validation.m3_validate import build_forward_returns             # noqa: E402

OUT_DIR = BASE / "data" / "factorpool" / "output" / "ui_data"
HORIZON = 20          # 未来 20 日收益标签（与 factor_evaluator / evaluate_alpha191 同口径）
WINDOW = 6            # 滚动窗口（月） 120 交易日
MIN_PTS = 6           # 窗口内最少 IC 点（= 满窗，避免早期小样本 ICIR 失真）
MIN_XS = 30           # 单月截面最少股票数
# ★2026-09-15 多窗口（ICIR60 真值来源；月数 × 20 交易日 ≈ 窗口交易日）
IC_WINDOWS = (("icir60", 3), ("icir120", WINDOW))
SHORT_MONTHS = 3      # ic60_short：近 3 月（≈60 交易日）IC 水平
# ★R691：**全量口径的默认值**（`is_partial_run()` 的判据基准）—— 任何一项被改动都算"部分运行"，
#   必须写进 `ui_data/partial/`，否则会遮蔽 root 里的全量快照（实测 2026-11-27 05:06 踩过）。
FULL_N_CODES = 800
FULL_START = "2019-01-01"
# ★R720：工厂扩展域（两融/龙虎榜/估值/股东户数/席位）加载预算 —— 实测 22 项 ≈ 286s（200 只池）
EXTRAS_BUDGET = 900.0


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def _month_ends(index) -> list:
    ym = pd.Series(list(index)).astype(str).str[:7]
    return [str(x)[:10] for x in pd.Series(list(index)).groupby(ym).max().tolist()]


def monthly_ic(fmom: pd.DataFrame, labels: dict) -> list:
    """逐月截面 RankIC：fmom(index=月末, columns=code)"""
    ics = []
    for m in fmom.index:
        try:
            row = fmom.loc[m]
        except Exception:
            continue
        vals, rets = [], []
        for code, v in row.items():
            if v is None or (isinstance(v, float) and np.isnan(v)):
                continue
            lab = labels.get(code)
            if lab is None:
                continue
            try:
                r = lab.get(m)
            except Exception:
                r = None
            if r is None or (isinstance(r, float) and np.isnan(r)):
                continue
            vals.append(float(v))
            rets.append(float(r))
        if len(vals) < MIN_XS:
            continue
        f = pd.Series(vals).rank()
        r = pd.Series(rets).rank()
        ic = f.corr(r, method="spearman")
        if pd.notna(ic):
            ics.append((str(m), float(ic)))
    return ics


def rolling_icir(ics: list) -> list:
    """IC 序列 → [{date, ic, icir60, icir120, ic60_short}]（滚动 mean/std，多窗口）

    · icir60 / icir120：窗口内 IC 的 mean/std；**未满窗输出 None**（不夸大早期小样本）
    · ic60_short：近 3 月 IC 均值（IC 水平本身，风控层「衰减」判定依据：<0 = 近端转负）
    """
    vals = [v for _, v in ics]
    series = []
    for i, (d, _v) in enumerate(ics):
        row = {"date": str(d)[:7], "ic": round(vals[i], 4)}
        for key, w in IC_WINDOWS:
            win = vals[max(0, i - w + 1): i + 1]
            if len(win) < w:
                row[key] = None
                continue
            mu = float(np.mean(win))
            sd = float(np.std(win, ddof=1)) if len(win) > 1 else 0.0
            row[key] = round(mu / sd, 4) if sd > 1e-12 else 0.0
        _sh = vals[max(0, i - SHORT_MONTHS + 1): i + 1]
        row["ic60_short"] = round(float(np.mean(_sh)), 4) if len(_sh) >= 2 else None
        series.append(row)
    return series


def _factor_frame(name: str, panel: dict) -> pd.DataFrame:
    """按注册名计算横截面因子面板（DataFrame: index=date, columns=code）"""
    if name.startswith("alpha191_"):
        from factors.alpha191 import engine
        return engine.compute(name, panel)
    from factors.factor_engine import FACTOR_FUNCS
    if name in FACTOR_FUNCS:
        return FACTOR_FUNCS[name](panel["close"].astype(float))
    from factors.ext_signal_fallback import compute_one, LOCALLY_COMPUTABLE
    if name in LOCALLY_COMPUTABLE:
        return compute_one(name, panel)
    # 2026-09-15 另类数据因子（龙虎榜/股东户数/量价背离，factors/alt_data_factors.py）
    try:
        from factors.alt_data_factors import FACTORS as _ALT
        if name in _ALT:
            return _ALT[name]["fn"](panel)
    except Exception:
        pass
    # ★2026-09-15 体检补齐：经典技术指标池（factors/classic_indicators.CLASSIC_FACTORS）
    #   此前该族**只算不评**（compute_all 供策略参考），未入池 → 因子页无分类/方向/ICIR。
    try:
        from factors.classic_indicators import CLASSIC_FACTORS, kdj_j, wr, cci
        if name in CLASSIC_FACTORS:
            fn = CLASSIC_FACTORS[name][0]
            close = panel["close"].astype(float)
            if fn in (kdj_j, wr, cci):
                return fn(close, panel.get("high"), panel.get("low"))
            return fn(close)
    except Exception:
        pass
    # ★2026-09-15 体检补齐：外部契约名的本地同义实现（factors/ext_contract_factors.FACTORS）
    #   价量类契约名（mom60/amp20/turn60…）——定义明确者按标准式本地实现，使其可体检。
    try:
        from factors.ext_contract_factors import FACTORS as _ECF, compute as _ec_compute
        if name in _ECF:
            return _ec_compute(name, panel)
    except Exception:
        pass
    # ★2026-09-15 体检补齐：外部契约名的本地同义实现（基本面类，factors/ext_fundamental_factors）
    #   估值/质量/成长类契约名（bp/pe/roe/sue/f_score…）——PIT 口径见该模块头注释。
    try:
        from factors.ext_fundamental_factors import FACTORS as _EFF, compute as _ef_compute
        if name in _EFF:
            return _ef_compute(name, panel)
    except Exception:
        pass
    # ★2026-09-16 新数据源因子（未复权价/机构持仓/机构调研/真实资金流，data/sync_astock_data.py 维护）
    #   注意顺序：必须**先于** ext_event_factors——同名 ind_moneyflow 以真实资金流口径优先
    #   （该实现内部在资金流库缺失时才退化为成交额代理）。
    try:
        from factors.ext_market_data_factors import FACTORS as _EMD, compute as _emd_compute
        if name in _EMD:
            return _emd_compute(name, panel)
    except Exception:
        pass
    # ★2026-09-16 体检补齐：事件/行业类（涨停语义沿用 shortterm_hook；行业=申万二级剔除自身）
    try:
        from factors.ext_event_factors import FACTORS as _EEV, compute as _ee_compute
        if name in _EEV:
            return _ee_compute(name, panel)
    except Exception:
        pass
    # ★2026-09-17：lake 数据接入（factors/ext_lake_factors.py，清单在 config/lake_factors.yaml）
    #   放在最后：同名因子以更早的实现优先（lake 列名已确认与既有注册表 0 冲突，此处仅作兜底顺序）
    try:
        from factors.ext_lake_factors import FACTORS as _ELK, compute as _elk_compute
        if name in _ELK:
            return _elk_compute(name, panel)
    except Exception:
        pass
    # ★2026-10-02：gitcn.org 收录项目导入的因子（factors/ext_gitcn_factors.py，清单在
    #   config/ext_gitcn_factors.yaml）。此前该族**只登记、无求值入口**（独立复核 task-4 的 P2），
    #   导致 16 条在因子池/体检/生命周期里永远拿不到 ICIR。此处补上入口。
    #   ★只接 status!=needs_extra 的因子；needs_extra（实现/数据未收敛）显式拒绝，不产生 ICIR。
    #   放在 ext_lake 之后：同名因子以更早的实现优先。
    try:
        from factors.ext_gitcn_factors import (compute as _eg_compute, load_catalog as _eg_cat,
                                               MissingField as _EgMissingField)
    except ImportError:
        _eg_cat = None
    if _eg_cat is not None:
        _eg = _eg_cat()
        if name in _eg:
            if (_eg[name].get("status") or "") == "needs_extra":
                raise KeyError(f"{name} 状态为 needs_extra（实现/数据未收敛），拒绝参与生命周期评估")
            try:
                return _eg_compute(name, panel)
            except _EgMissingField as e:
                raise KeyError(f"{name} 所需面板字段缺失：{e}")
    # ★R720（2026-11-29 业主「因子池评估满屏『跳过：无横截面计算入口』请修复优化」）：
    #   散户情绪族 rs_*（20 个）—— `factors/retail_sentiment_factors.py::compute(name, panel, sig)`
    #   本来就是完整实现（九步链用它评出过 IC），只是**这里没接线** ⇒ 每轮 581 个因子跑到它
    #   们就整族跳过、永远拿不到 icir60/icir120。
    #   ★signals 只加载一次（`load_signals()` 实测 21 s：股东户数/户均持股/龙虎榜席位/中小单/两融五域）。
    if name.startswith("rs_"):
        from factors import retail_sentiment_factors as _RS
        return _RS.compute(name, panel, _retail_signals())
    #   因子工厂公式族 fx_*（188 个）—— AlphaGPT 蒸馏产物**没有函数**，只有 RPN 公式：
    #   入口 = 工厂运行档案里的 tokens（`fx_<sha1("|".join(tokens))[:8]>`，可由 `_slug` 反推）
    #   + 特征矩阵 `build_features(panel)` + `vm.execute(tokens, 词表, 特征矩阵)`。
    if name.startswith("fx_"):
        return _factory_formula_frame(name, panel)
    raise KeyError(f"无横截面计算入口: {name}")


# ── ★R720：工厂公式族 / 散户情绪族的入口支撑（各只加载一次，进程内缓存） ──────────
_FX_TOKENS = None          # fx_名字 → RPN tokens
_FX_FEAT = None            # 特征矩阵（含 extras 扩展域）
_FX_FAILED = None          # 建不出来的特征 → 原因（"缺面板字段"/"常量"/"全空"）
_FX_FEAT_KEY = None        # 特征矩阵对应的面板指纹（同一进程多次 build 时不串味）
_RS_SIG = None             # 散户情绪 signals


def _retail_signals():
    """散户情绪 signals（load_signals 实测 21 s）—— 一次加载，20 个 rs_* 复用。"""
    global _RS_SIG
    if _RS_SIG is None:
        from factors import retail_sentiment_factors as _RS
        t = time.time()
        _RS_SIG = _RS.load_signals()
        log(f"散户情绪 signals 已加载（{time.time() - t:.0f}s）：{list(_RS_SIG)}")
    return _RS_SIG


def _fx_token_index() -> dict:
    """`fx_<sha1(tokens)[:8]>` → RPN tokens。

    ★为什么从档案反查而不是解析 note 里的 readable：公式是**前缀式渲染**（`NEG(CORR20(...))`），
      回解析要自己写一个解析器（还要处理 infix 的 `a - b` 形态）；而工厂每次运行都把
      `tokens` 原样写进 `output/factor_factory/factory_run_*.json` ⇒ 直接**按名字对账**最稳，
      且 `_slug` 是确定性的（sha1("|".join(tokens)) 前 8 位）。
      实测：100 份档案 / 3,136 条公式 / 0.5 s，注册的 188 个 fx_* **全部**能对上（缺 0 个）。
    """
    global _FX_TOKENS
    if _FX_TOKENS is not None:
        return _FX_TOKENS
    from factors.factory.pipeline import _slug
    t = time.time()
    idx: dict = {}
    for p in sorted((BASE / "output" / "factor_factory").glob("factory_run_*.json")):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception:                                        # noqa: BLE001 —— 坏档案跳过
            continue
        stack = [d]
        while stack:
            o = stack.pop()
            if isinstance(o, dict):
                tk = o.get("tokens")
                if isinstance(tk, list) and tk:
                    idx["fx_" + _slug(tk)] = tk
                stack.extend(o.values())
            elif isinstance(o, list):
                stack.extend(o)
    _FX_TOKENS = idx
    log(f"工厂公式档案：{len(idx)} 条 tokens 已索引（{time.time() - t:.1f}s）")
    return idx


def _factory_feature_mats(panel) -> dict:
    """工厂特征矩阵（`build_features`）：进程内只建一次。

    ★缺字段的特征由 `build_features` **如实记入 failed 并跳过**（不填 0）——
      依赖它的公式随后会在 `vm.execute` 里被判「特征无矩阵」并**如实跳过**，不产生伪 ICIR。
    """
    global _FX_FEAT, _FX_FAILED, _FX_FEAT_KEY
    try:
        cl = panel["close"]
        key = (int(cl.shape[0]), int(cl.shape[1]), str(cl.index[0]), str(cl.index[-1]))
    except Exception:                                            # noqa: BLE001
        key = None
    if _FX_FEAT is not None and _FX_FEAT_KEY == key:
        return _FX_FEAT
    from factors.factory import features as _FF
    t = time.time()
    fmats, failed = _FF.build_features(panel)
    _FX_FEAT, _FX_FAILED, _FX_FEAT_KEY = fmats, failed, key
    log(f"工厂特征矩阵：可用 {len(fmats)} 个 / 缺字段 {len(failed)} 个"
        f"（{time.time() - t:.0f}s）" + (f"｜缺：{list(failed)[:4]}" if failed else ""))
    return fmats


def _factory_formula_frame(name: str, panel) -> pd.DataFrame:
    """fx_* 求值：tokens + 特征矩阵 → 面板因子矩阵（失败一律抛 KeyError，由上层如实记 skipped）。"""
    from factors.factory import vm
    toks = _fx_token_index().get(name)
    if not toks:
        raise KeyError(f"{name} 无公式档案（output/factor_factory 的 factory_run_*.json 里找不到 tokens）")
    feats = _factory_feature_mats(panel)
    # ★R720：把「栈不闭合或含未知 token」翻译成**能直接照办**的原因 ——
    #   公式里的叶子若只是"面板内无截面差异 / 缺字段"，用户要知道缺的是哪个字段，
    #   而不是看到一句语法错（实测 fx_1974189f 就栽在 `halt_cnt20`：抽样池内停牌标记无差异）。
    from factors.factory import features as _FF
    from factors.factory.ops import OP_REGISTRY as _OPS
    _missing = [t for t in toks if t not in feats and t not in _OPS]
    if _missing:
        _det = []
        for _t in _missing[:3]:
            _rec = _FF.FEATURE_REGISTRY.get(_t) or {}
            _why = ((_FX_FAILED or {}).get(_t)
                    or (f"需面板字段 {_rec.get('needs')}" if _rec else "该特征未注册"))
            _det.append(f"{_t}（{_why}）")
        raise KeyError(f"{name} 缺特征：{', '.join(_det)}")
    r = vm.execute(toks, set(feats), feats)
    if not r.get("ok"):
        raise KeyError(f"{name} 公式求值失败（{r.get('kind')}）：{r.get('error')}")
    return r["matrix"]


def _prepare_factory_extras(panel, fx_names: list) -> dict:
    """把 fx_* 公式**真正用到**的 extras 扩展域补进 panel（只补缺的、只补用到的）。

    ★为什么要补：188 个 fx 公式里 148 个的叶子依赖两融/龙虎榜/估值/股东户数/席位等字段
      （`config/factor_factory.yaml::extras.enabled` 里登记过，工厂侧本来就加载）。
      不补 ⇒ 只有 40/188 能算；补齐后实测 **178/188**（差的 10 个是「席位类在抽样池内无截面差异」）。
    ★只补**公式用到的**那一小撮：全集 24 项实测 289 s（80 只池），按需子集更省，且缺什么一目了然。
    """
    try:
        import yaml
        cfg = yaml.safe_load((BASE / "config" / "factor_factory.yaml").read_text(encoding="utf-8")) or {}
        enabled = [str(x) for x in ((cfg.get("extras") or {}).get("enabled") or [])]
    except Exception as e:                                       # noqa: BLE001
        log(f"工厂扩展域配置读取失败（{e}）⇒ 公式族按现有字段求值")
        return {}
    if not enabled or not fx_names:
        return {}
    from factors.factory import features as _FF
    from factors.factory.extras import build_extras
    idx = _fx_token_index()
    need = set()
    for nm in fx_names:
        for leaf in idx.get(nm) or []:
            for fld in ((_FF.FEATURE_REGISTRY.get(leaf) or {}).get("needs") or []):
                if fld in enabled and fld not in panel:
                    need.add(fld)
    if not need:
        return {}
    cal = [str(x) for x in panel["close"].index]
    codes = [str(x) for x in panel["close"].columns]
    t = time.time()
    ex, failed = build_extras(sorted(need), codes=codes, cal=cal)
    panel.update(ex)
    log(f"工厂扩展域：请求 {len(need)} 项 → 可用 {len(ex)} 项 / 失败 {len(failed)} 项"
        f"（{time.time() - t:.0f}s）" + (f"｜失败：{list(failed)[:3]}" if failed else ""))
    return ex


def build_cross_sectional(name, panel, labels, month_ends) -> list:
    f = _factor_frame(name, panel)
    if f is None or not isinstance(f, pd.DataFrame) or f.empty:
        return None
    f = f.astype(float).reindex(month_ends)
    ics = monthly_ic(f, labels)
    if len(ics) < MIN_PTS + 1:
        return None
    return rolling_icir(ics)


def build_time_series(name, window: int = 12) -> list:
    """时序因子：月度因子 vs 未来1月市场收益 → 滚动 Spearman IC（水平值）

    ★2026-09-15 多窗口：ic60_short=滚动3月 / icir60=滚动6月 / icir120=滚动12月。
      时序因子没有「IC 序列」，故其 icir60/icir120 是 **IC 水平**而非 mean/std 比值，
      与横截面 ICIR 口径不同 —— 已在 payload.metric 显式声明，不混口径。
    """
    from factors.policy.epu_factors import get_factor
    from factors.pool.eval_ts import market_monthly_returns
    try:
        s = get_factor(name, start="2015-01")
        mkt = market_monthly_returns(start="2015-01")
    except Exception:
        return None
    if s is None or mkt is None or len(s) < 12:
        return None
    s = pd.Series(s).astype(float)
    s.index = [str(x)[:7] for x in s.index]
    mkt = pd.Series(mkt).astype(float)
    mkt.index = [str(x)[:7] for x in mkt.index]
    df = pd.DataFrame({"f": s}).join(pd.DataFrame({"r": mkt}), how="left")
    df["r"] = df["r"].shift(-1)               # 未来 1 月收益
    df = df.dropna()
    if len(df) < 12:
        return None
    fv, rv, idx = df["f"].values, df["r"].values, list(df.index)
    out = []
    for i in range(len(idx)):
        row = {"date": str(idx[i])[:7]}
        for key, w in (("ic60_short", SHORT_MONTHS), ("icir60", 6), ("icir120", window)):
            lo = max(0, i - w + 1)
            if i - lo + 1 < (3 if w <= 3 else 6):
                row[key] = None
                continue
            f = pd.Series(fv[lo:i + 1]).rank()
            r = pd.Series(rv[lo:i + 1]).rank()
            ic = f.corr(r, method="spearman")
            row[key] = round(float(ic), 4) if pd.notna(ic) else None
        row["ic"] = row.get("ic60_short")
        if row.get("icir60") is not None or row.get("icir120") is not None:
            out.append(row)
    return out or None


def _call_with_timeout(fn, timeout: float):
    """在独立线程里跑 fn，超时抛 TimeoutError（Windows 没有 SIGALRM，只能用线程 + join）

    ★为什么允许"泄漏"这个线程：Python 无法安全中断正在跑的 pandas 运算；被放弃的线程是
      daemon，随进程退出而结束。为了不让泄漏叠加，调用方对**连续超时**做硬上限（见 build()）。
    """
    box: dict = {}

    def _run():
        try:
            box["v"] = fn()
        except BaseException as e:            # noqa: BLE001 —— 原样转交给调用方
            box["e"] = e

    th = threading.Thread(target=_run, daemon=True)
    th.start()
    th.join(timeout)
    if th.is_alive():
        raise TimeoutError(f">{timeout:.0f}s")
    if "e" in box:
        raise box["e"]
    return box.get("v")


_CKPT_LOCK = threading.Lock()

# ★R702：**分钟类因子**的首次计算要逐日读 37 GB 的 `minute.db`（1m 自 2026-07-27、5m 自 2025-12-01，
#   实测 `_minute_days()` 会返回 ~1,670 天；单日 500 只 0.4 s ⇒ 首次全量聚合 ~30 min），
#   之后走 `data/cache/minute_agg/*.parquet` 逐日缓存（命中即秒回）。所以给它们单独放宽单因子超时，
#   否则它们会被 180 s 一票否决、永远进不了生命周期（2026-11-27 23:29 实测：`open_vol_share`
#   就是那个把整轮 2h10m 卡死的因子 —— 与 R699 发布端同一个病根：全历史逐日读分钟库）。
SLOW_FACTOR_TIMEOUT = {"open_vol_share": 1800.0, "kline_hammer_cnt": 1800.0,
                       "div_yield": 1800.0, "ind_moneyflow": 1800.0, "inst_hold": 1800.0,
                       # 涨停/打板族：逐日读 limit_pool/lhb（实测 >180 s，2026-11-27 23:38~23:44 连续三只超时）
                       "limit_up_premium": 600.0, "limit_up_vol_ratio": 600.0,
                       "open_limit_up_fail": 600.0,
                       # ★R721（2026-11-29 实测）：`alpha191_143` 是**自引用递归因子**
                       #   （`CLOSE>DELAY(CLOSE,1)?(CLOSE-DELAY(CLOSE,1))/DELAY(CLOSE,1)*SELF:SELF`），
                       #   engine 的递归求值器逐日迭代 ⇒ 800 只 × 1,917 交易日实测 **160.7s**，
                       #   而全局单因子预算是 180s（21:09 那轮就是这样超时的）⇒ 单独给 900s。
                       "alpha191_143": 900.0}


def _ckpt_path(sig: str) -> Path:
    return BASE / "_tmp" / f"lifecycle_ckpt_{sig}.jsonl"


def _ckpt_load(sig: str) -> dict:
    """读断点：{name: payload}；sig 不匹配/文件不存在 ⇒ {}"""
    p = _ckpt_path(sig)
    if not p.exists():
        return {}
    out = {}
    try:
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            if rec.get("_sig") != sig:
                return {}
            sk = rec.get("skipped") or {}
            # ★R702：环境性失败不当作"已处理"，重试
            # ★R720：**能力缺失**（"无横截面计算入口"）同样不进断点 —— 它是"我们还没接线"，
            #   不是因子属性。一旦接线（本轮给 rs_/fx_ 补了入口），旧断点里的这条必须被重算，
            #   否则续算会把新入口直接屏蔽掉（这正是 R702 记下的那类"护栏变数据缺口"）。
            if str(sk.get("reason") or "").startswith(("单因子超时", "无横截面计算入口")):
                continue
            if rec.get("name"):
                out[rec["name"]] = rec
    except Exception:                          # 半截行/坏文件 ⇒ 当作没有断点（宁可重算）
        return {}
    return out


def _ckpt_append(sig: str, rec: dict) -> None:
    with _CKPT_LOCK:
        p = _ckpt_path(sig)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def build(n_codes: int = 800, start: str = "2019-01-01", window: int = WINDOW,
          ids: list | None = None, include_retired: bool = True,
          factor_timeout: float = 600.0, max_seconds: float = 7200.0,
          resume: bool = True) -> dict:
    reg = FactorRegistry()
    allf = reg.list_factors()
    if ids:
        want = {x.strip() for x in ids if x.strip()}
        allf = [f for f in allf if f["name"] in want]
    if not include_retired:
        allf = [f for f in allf if f.get("status") != "retired"]

    xs = [f for f in allf if f.get("kind") != "time_series"]
    ts = [f for f in allf if f.get("kind") == "time_series"]
    log(f"生命周期接入：{len(allf)} 个因子（横截面 {len(xs)} / 时序 {len(ts)}） 抽样 {n_codes} 只  {start} 起")

    panel = labels = month_ends = None
    codes = []
    if xs:
        from factors.alpha191 import engine
        t0 = time.time()
        panel = engine.build_panel(start=start, end=None, sample_n=n_codes, include_index=True)
        codes = list(panel["close"].columns)
        month_ends = _month_ends(panel["close"].index)
        log(f"面板：{panel['close'].shape[0]} 交易日  {len(codes)} 只  月末 {len(month_ends)} 个（{time.time()-t0:.0f}s）")
        labels = build_forward_returns(DailyCache(), codes, month_ends, horizon=HORIZON)
        log(f"未来 {HORIZON} 日收益标签：{len(labels)} 只（{time.time()-t0:.0f}s）")
        # ★R720：工厂公式族要用的扩展域（两融/龙虎榜/估值/股东户数/席位…）**先**补进面板，
        #   而不是等第一个 fx_* 因子去付这笔账（否则那个因子会被当成"慢因子"，日志也看不出在干什么）。
        #   ★预算护栏（R702 的教训：任何一步都不能吃掉整晚）：扩展域读的是六个外部库，
        #     万一某个库被锁住，就给 900s 硬上限；超时/异常只让"依赖它的公式如实跳过"，不拖垮整轮。
        _fx_names = [f["name"] for f in xs if f["name"].startswith("fx_")]
        if _fx_names:
            try:
                _call_with_timeout(lambda: _prepare_factory_extras(panel, _fx_names), EXTRAS_BUDGET)
            except TimeoutError:
                log(f"  ★工厂扩展域加载 >{EXTRAS_BUDGET:.0f}s ⇒ 本轮放弃（依赖它们的公式会如实跳过）")
            except Exception as _ee:                             # noqa: BLE001
                log(f"  工厂扩展域加载失败：{type(_ee).__name__}: {str(_ee)[:120]}")

    out = {"ok": True, "source": "inrepo_lifecycle",
           "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "metric": ("横截面=月度 RankIC 的滚动 ICIR（icir60=3月/60交易日、icir120=%d月/120交易日 mean-std 比；"
                      "ic60_short=近3月 IC 均值）；"
                      "时序=因子 vs 未来1月市场收益的滚动 Spearman IC（icir60=6月、icir120=12月，为 IC 水平非 ICIR）"
                      % window),
           "window_months": window, "ic_windows": {k: v for k, v in IC_WINDOWS},
           "short_months": SHORT_MONTHS,
           "start": start, "n_codes": len(codes),
           "factors": {}, "skipped": []}

    # ★★2026-11-27 R702（业主：「LWQuant-FactorLifecycle 也卡住了，按同样方法处理掉」）
    #   现场：21:05 启动、21:16:32 打出「已算 120 个（最新 alpha191_068）」之后 **2h10m 一行不动**
    #   （进程还活着、CPU 只有 3.4 s/分钟 ⇒ 卡在某个因子的计算里，不是断网/锁）；总因子 570 个、
    #   前 120 个 ≈4.8 s/个 ⇒ 正常一轮本该 ~50 min，21:50 的发布也就能拿到当日快照。
    #   现在给每个因子加上：**逐个计时日志 + 单因子超时 + 断点续算 + 全局预算**，任何单因子都不能再吃掉整晚。
    sig_src = f"{n_codes}|{start}|{window}|{len(allf)}|{len(codes)}|{out['start']}"
    sig = hashlib.sha1(sig_src.encode("utf-8")).hexdigest()[:12]
    ckpt = _ckpt_load(sig) if resume else {}
    if ckpt:
        out["factors"] = {k: v["payload"] for k, v in ckpt.items() if v.get("payload")}
        out["skipped"] = [v["skipped"] for k, v in ckpt.items() if v.get("skipped")]
        log(f"断点续算：已有 {len(ckpt)} 个因子的结果（sig={sig}），本次跳过它们")
    elif not resume:
        _ckpt_path(sig).unlink(missing_ok=True)
    done = len(out["factors"])
    t_run = time.time()
    omits = {"budget": 0, "timeout": 0}
    _timeout_streak = 0
    for i, f in enumerate(allf, 1):
        name, kind = f["name"], f.get("kind")
        if name in ckpt:
            continue
        if max_seconds and (time.time() - t_run) > max_seconds:
            omits["budget"] = len(allf) - i + 1
            log(f"  ★全局预算 {max_seconds:.0f}s 用尽 ⇒ 本轮停在 {i - 1}/{len(allf)}，剩余 "
                f"{omits['budget']} 个下次续算（断点已存 {_ckpt_path(sig).name}）")
            break
        tf = time.time()
        _tf_limit = max(factor_timeout, SLOW_FACTOR_TIMEOUT.get(name, 0.0))
        if _tf_limit > factor_timeout:
            log(f"  [{i}/{len(allf)}] {name} 属慢因子族（分钟/另类数据，逐日读大库；"
                f"首次慢、命中按日缓存后秒回）⇒ 单因子超时放宽到 {_tf_limit:.0f}s")
        try:
            if kind == "time_series":
                series = _call_with_timeout(lambda: build_time_series(name), _tf_limit)
            else:
                series = _call_with_timeout(
                    lambda: build_cross_sectional(name, panel, labels, month_ends), _tf_limit)
        except TimeoutError:
            omits["timeout"] += 1
            _timeout_streak += 1
            why = f"单因子超时 >{factor_timeout:.0f}s（已放弃，计入 skipped）"
            out["skipped"].append({"name": name, "reason": why})
            # ★R702：**超时不进断点** —— 它是环境性失败（机器忙/缓存冷），下一轮必须重试。
            #   实测 2026-11-28 00:08：把超时记进断点后，续算那轮直接复用了 7 个「跳过」，
            #   产出的快照比 11-26 少了 7 个因子（div_yield/inst_hold/open_vol_share/…）——不能让护栏变成数据缺口。
            log(f"  [{i}/{len(allf)}] {name} ✗ {why}（{time.time() - tf:.0f}s）")
            # ★R702：判据从「连续 3 次」改成「**累计** 6 次」—— 2026-11-27 23:38~23:44 实测，
            #   涨停/打板三个因子连着超时（limit_up_premium / limit_up_vol_ratio / open_limit_up_fail），
            #   用「连续」会把整轮提前掐死在 370/570；它们只是慢，不是机器病了。
            if omits["timeout"] >= 6:
                omits["budget"] = len(allf) - i
                log(f"  ★累计 {omits['timeout']} 个因子超时 ⇒ 判定本机资源不足，提前收工，"
                    f"剩余 {omits['budget']} 个下次续算")
                break
            continue
        except Exception as e:
            out["skipped"].append({"name": name, "reason": str(e)[:120]})
            _ckpt_append(sig, {"_sig": sig, "name": name,
                               "skipped": {"name": name, "reason": str(e)[:120]}})
            log(f"  [{i}/{len(allf)}] {name} 跳过：{str(e)[:80]}（{time.time() - tf:.1f}s）")
            continue
        _timeout_streak = 0
        if not series:
            out["skipped"].append({"name": name, "reason": "样本不足/不可算"})
            _ckpt_append(sig, {"_sig": sig, "name": name,
                               "skipped": {"name": name, "reason": "样本不足/不可算"}})
            log(f"  [{i}/{len(allf)}] {name} 跳过：样本不足/不可算（{time.time() - tf:.1f}s）")
            continue
        last = series[-1]

        def _last_nonnull(key):
            for row in reversed(series):
                if row.get(key) is not None:
                    return row[key]
            return None

        payload = {
            "kind": kind, "status": f.get("status"), "family": f.get("family"),
            # latest 保持 = 最近一个非空 icir120（领先消费端语义不变）
            "latest": _last_nonnull("icir120"),
            "icir120_latest": _last_nonnull("icir120"),
            "icir60_latest": _last_nonnull("icir60"),
            "ic60_short": _last_nonnull("ic60_short"),
            "icir120_last_date": (last.get("date") if last.get("icir120") is not None
                                  else next((r["date"] for r in reversed(series)
                                             if r.get("icir120") is not None), None)),
            "n": len(series),
            "n_ic": sum(1 for r in series if r.get("ic") is not None),
            "n_icir120": sum(1 for r in series if r.get("icir120") is not None),
            "n_icir60": sum(1 for r in series if r.get("icir60") is not None),
            "series": series,
        }
        out["factors"][name] = payload
        _ckpt_append(sig, {"_sig": sig, "name": name, "payload": payload})
        done += 1
        el = time.time() - tf
        if el >= 10 or i % 10 == 0:
            log(f"  [{i}/{len(allf)}] {name} {el:.1f}s（累计 {done} 个 / {time.time() - t_run:.0f}s）")
    out["incomplete"] = bool(omits["budget"] or omits["timeout"])
    out["omitted"] = omits
    if omits["timeout"]:
        log(f"  ★本轮 {omits['timeout']} 个因子因单因子超时被跳过（名单见 payload.skipped）")
    log(f"完成：收录 {done} 个 / 跳过 {len(out['skipped'])} 个"
        + ("（★未跑完，下一轮按断点续算）" if out["incomplete"] else ""))
    return out


def is_partial_run(n_codes, start, window, ids=None, no_retired=False):
    """★R691：这次是不是**部分运行**（不得写进 root，否则会遮蔽全量文件）。

    病史：`write(partial=bool(ids or no_retired))` 只把 `--ids` / `--no-retired` 当部分运行，
    于是 **`--n-codes 60`（或换 `--start`/`--window`）会被当成全量** ⇒ 直接写 `ui_data/` 根目录，
    把 3.13 MB 的全量快照遮成 1.18 MB 的 60 只切片（消费方 `live_api` 按 mtime 取最新）。
    实测 2026-11-27 05:06 我自己的冒烟就跑出了这个遮蔽（已把该文件移入 `_tmp/` 复原）。
    判据：**只要任一影响口径的参数不是默认值**，就是部分运行。
    """
    try:
        if int(n_codes) != FULL_N_CODES:
            return True
    except (TypeError, ValueError):
        return True
    try:
        if int(window) != WINDOW:
            return True
    except (TypeError, ValueError):
        return True
    if str(start) != FULL_START:
        return True
    return bool(ids or no_retired)


def write(payload: dict, partial: bool = False) -> Path:
    """写出生命周期快照。

    ★2026-09-17 修复「部分运行遮蔽全量」：消费方（factor_health_check / publish_factorpool /
      live_api）按 **mtime 取最新** `factor_lifecycle_*.json`。此前用 `--ids` 只算几个因子时，
      同样写 `factor_lifecycle_<stamp>.json`，于是**新写的部分文件把全量文件遮蔽了** ——
      因子页/健康层会突然只剩那几个因子（实测踩到：--ids 5 个因子写出 40KB 文件，
      遮蔽了 2.3MB 全量文件）。
      注意：**不能**用 `.partial.json` 后缀规避 —— `factor_lifecycle_*.json` 的 `*`
      会把 `.partial` 一起吞掉，仍然命中（已实测 fnmatch=True）。
      故部分运行写入 `ui_data/partial/` **子目录**：消费方用非递归 `UI_DIR.glob(...)`，
      子目录不会被命中，因此不会再遮蔽；全量运行仍写 ui_data 根目录。
    """
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    d = (OUT_DIR / "partial") if partial else OUT_DIR
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"factor_lifecycle_{stamp}.json"
    p.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return p


def main() -> int:
    ap = argparse.ArgumentParser(description="内部因子池生命周期（滚动 ICIR 月度时序）接入")
    ap.add_argument("--n-codes", type=int, default=800)
    ap.add_argument("--start", default="2019-01-01")
    ap.add_argument("--window", type=int, default=WINDOW)
    ap.add_argument("--ids", default=None)
    ap.add_argument("--no-retired", action="store_true", help="不收录 retired 因子")
    ap.add_argument("--list-skipped", action="store_true")
    # ★R702：单因子超时 / 全局预算 / 断点续算（默认按全量口径，不改变 partial 判据）
    ap.add_argument("--factor-timeout", type=float, default=180.0,
                    help="单个因子最长计算秒数（超时放弃并记 skipped，默认 600）")
    ap.add_argument("--max-seconds", type=float, default=7200.0,
                    help="本轮总预算（默认 7200；到点停并写断点，下一轮续算）")
    ap.add_argument("--no-resume", action="store_true", help="忽略断点，从头算")
    args = ap.parse_args()
    ids = [x.strip() for x in args.ids.split(",")] if args.ids else None
    t0 = time.time()
    payload = build(n_codes=args.n_codes, start=args.start, window=args.window,
                    ids=ids, include_retired=not args.no_retired,
                    factor_timeout=args.factor_timeout, max_seconds=args.max_seconds,
                    resume=not args.no_resume)
    # 部分运行不写标准名（避免按 mtime 取最新的消费方被遮蔽，见 write() 注释）
    partial = (is_partial_run(args.n_codes, args.start, args.window, ids=ids,
                              no_retired=args.no_retired)
               or bool(payload.get("incomplete")))
    p = write(payload, partial=partial)
    log(f"写入 {p}（{time.time()-t0:.0f}s）")
    if partial:
        log("（部分运行 → ui_data/partial/ 子目录，不参与消费方的『最新文件』选择）")
    if args.list_skipped:
        for s in payload["skipped"]:
            print("  SKIP", s["name"], "-", s["reason"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
