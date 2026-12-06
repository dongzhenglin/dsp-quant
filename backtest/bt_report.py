# -*- coding: utf-8 -*-
"""回测可视化 + 存档（2026-08-14 用户需求）

用法：
  from backtest.bt_report import archive, list_archives, load_archive
  archive(returns, params={"name":"Top5三因子", "topn":5}, metrics=None,
          benchmark=bench_returns, name="top5_3factor")

产出（output/backtest_archive/，时间戳命名，防覆盖）：
  bt_{name}_{YYYYMMDD_HHMMSS}.json  → 指标 + 参数 + 日收益序列（可复算/对比）
  bt_{name}_{YYYYMMDD_HHMMSS}.html  → 自包含交互图表（净值/回撤/指标卡，plotly 内联）

  list_archives()  → 列出所有存档；load_archive(path) → 读回 JSON。
"""
import json
import time
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent
ARCHIVE_DIR = BASE / "output" / "backtest_archive"

#: 回测口径披露清单（backtest-acceptance SKILL §1/§5）——随每次归档写入 payload["caveats"]，
#: 与 backtest/bt_runner.py 的实现一一对应（改实现必须同步改这里，防"披露与代码不一致"）。
#: 惯例同 strategy/sim_tracks.py:282（caveats 随结果一起透出，前端/JSON 都能看到）。
CAVEATS = [
    "T+1：信号日 t 收盘选股 → t+1 开盘价买入（禁止当日收盘成交）",
    "不可成交过滤（买入侧）：一字板涨停 open≈high 剔除（判据 open < high - 1e-9）",
    "不可成交过滤（卖出侧）：跌停封死 open≈low 卖不出（判据 open > low + 1e-9 才可卖），"
    "出场顺延到首个可卖日；与买入侧同一常量，与 execution/paper_broker.py 同判据",
    "停牌收益按 NaN（不 ffill 硬凑）；成本＝佣金万2.6双边+印花税0.05%卖出+滑点0.1%，按换手摊入",
    "数据边界：bars.db qfq（2019 起完整，2019 前换手类结论一律作废）；"
    "市值 hist_mv.db（2020-06 起）；财报 finance_ts.db（PIT：ann_date 对齐）",
    "价格口径（2026-11-21 R391）：qfq 已按除权事件重锚（2018+，249 只/249 事件），"
    "面板走 `basis=\"preclose\"`（收益链重建，锚定区间末行）；"
    "**重锚前后回测数字不可直接比较**——旧归档是含除权假跳空的数",
    "成本口径（2026-11-21 R397）：按成交日分段（印花税 2023-08-28 前 0.1%/后 0.05%，过户费按沪/深/北时段；data/fee_schedule.py），`backtest.cost_model=by_date`；幸存者偏差残留约 7%",
]


def _annual_factor(index):
    """按 index 频率推断年化因子：日线 252，周 52，月 12，否则 252"""
    if len(index) < 2:
        return 252
    dt = pd.Series(index)
    if not pd.api.types.is_datetime64_any_dtype(dt):
        dt = pd.to_datetime(dt)
    delta_days = (dt.iloc[-1] - dt.iloc[0]).days
    if delta_days <= 0:
        return 252
    per_year = len(dt) / (delta_days / 365.25)
    return max(per_year, 1.0)


def compute_metrics(returns: pd.Series, benchmark: pd.Series = None) -> dict:
    """标准回测指标（日/月收益序列通用）"""
    r = pd.Series(returns).astype(float).dropna()
    if len(r) == 0:
        return {}
    af = _annual_factor(r.index)
    eq = (1 + r).cumprod()
    total = float(eq.iloc[-1] - 1)
    annual = float((1 + total) ** (af / max(len(r), 1)) - 1)
    dd = (eq / eq.cummax() - 1)
    max_dd = float(dd.min())
    vol = float(r.std() * np.sqrt(af))
    sharpe = float(r.mean() / r.std() * np.sqrt(af)) if r.std() > 0 else 0.0
    downside = r[r < 0].std()
    sortino = float(r.mean() / downside * np.sqrt(af)) if downside and downside > 0 else 0.0
    calmar = float(annual / abs(max_dd)) if max_dd < 0 else 0.0
    win_rate = float((r > 0).mean())
    # ★2026-11-27 P1-3（awesome-quant 评审）：补 empyrical/fincore 风格的尾部与路径指标。
    #   口径：VaR/CVaR 以「正数=损失」报告（取分位数的相反数）；Omega/Gain-to-Pain 阈值=0。
    q05, q95 = float(r.quantile(0.05)), float(r.quantile(0.95))
    var_95 = float(-q05)
    tail = r[r <= q05]
    cvar_95 = float(-tail.mean()) if len(tail) else 0.0
    dd_series = (eq / eq.cummax() - 1.0)
    ulcer = float(np.sqrt(np.mean(dd_series ** 2)))
    pos_sum = float(r[r > 0].sum())
    neg_sum = float(r[r < 0].sum())
    omega = float(pos_sum / abs(neg_sum)) if neg_sum < 0 else (float("inf") if pos_sum > 0 else 1.0)
    gain_to_pain = omega
    tail_ratio = float(abs(q95) / abs(q05)) if abs(q05) > 0 else 0.0
    skew = float(r.skew())
    kurt = float(r.kurtosis())
    bench_stats = {}
    if benchmark is not None:
        b = pd.Series(benchmark).astype(float).dropna()
        b = b.reindex(r.index).dropna()
        rr = r.reindex(b.index)
        if len(b) >= 20 and b.std() > 0:
            beta = float(np.cov(rr, b)[0, 1] / np.var(b, ddof=1))
            alpha_d = float(rr.mean() - beta * b.mean())
            te = float((rr - b).std() * np.sqrt(af))
            ir = float((rr - b).mean() / (rr - b).std() * np.sqrt(af)) if (rr - b).std() > 0 else 0.0
            bench_stats = {"beta": beta, "alpha_annual": float(alpha_d * af),
                           "tracking_error": te, "information_ratio": ir}
    # 月收益聚合（用于月胜率/月度热图）
    try:
        mr = r.resample("ME").apply(lambda x: (1 + x).prod() - 1) if af > 100 else r
    except Exception:
        mr = r
    return {
        "total_return": total, "annual_return": annual, "max_drawdown": max_dd,
        "volatility": vol, "sharpe": sharpe, "sortino": sortino, "calmar": calmar,
        "win_rate": win_rate, "n_days": int(len(r)),
        "best_day": float(r.max()), "worst_day": float(r.min()),
        "final_nav": float(eq.iloc[-1]),
        "monthly_win_rate": float((mr > 0).mean()) if len(mr) else 0.0,
        # 尾部/路径/分布（新增，不覆盖既有键）
        "var_95": var_95, "cvar_95": cvar_95, "ulcer_index": ulcer,
        "omega": omega, "gain_to_pain": gain_to_pain, "tail_ratio": tail_ratio,
        "skew": skew, "kurtosis": kurt, **bench_stats,
    }


def tearsheet(returns: pd.Series, benchmark: pd.Series = None, out_path=None,
              title: str = "回测报告") -> Path:
    """用 quantstats 生成独立自包含 HTML tearsheet（月度热图 / 滚动 Sharpe / 回撤表）。

    ★2026-11-27 P1-1（awesome-quant 评审）：`quantstats 0.0.81` 早已在 requirements 里，
    但全仓 `import quantstats` 命中 0 —— 本函数把它接上；与 `render_html()`（自带 plotly）并存。

    ★**必须走子进程**（不是洁癖）：本机实测 quantstats 0.0.81 + pandas 2.x 有一个**进程内状态**
    缺陷 —— 先跑一次「不带 benchmark」的 html，再跑「带 benchmark」的会抛
    `ValueError: The truth value of a Series is ambiguous`（`reports.metrics()` 的 `replace` 在
    含 Series 单元格的空白行上炸）。子进程每次都是干净解释器 ⇒ 顺序无关、结果稳定。
    """
    import subprocess
    import sys
    import uuid

    r = pd.Series(returns).astype(float).dropna()
    if len(r) < 30:
        raise ValueError("tearsheet 至少需要 30 个收益点（当前 %d）" % len(r))
    if not isinstance(r.index, pd.DatetimeIndex):
        r.index = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=len(r))
    out = Path(out_path) if out_path else (
        ARCHIVE_DIR / "tearsheets" / ("tearsheet_%s.html" % pd.Timestamp.now().strftime("%Y%m%d_%H%M%S")))
    out.parent.mkdir(parents=True, exist_ok=True)
    tag = uuid.uuid4().hex[:8]
    tmp_r = out.parent / ("._ts_r_%s.csv" % tag)
    tmp_b = out.parent / ("._ts_b_%s.csv" % tag)
    try:
        r.rename("ret").to_csv(tmp_r, index_label="date")
        bench = None
        if benchmark is not None:
            b = pd.Series(benchmark).astype(float).dropna()
            if len(b) >= 30:
                if not isinstance(b.index, pd.DatetimeIndex):
                    b.index = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=len(b))
                b = b.reindex(r.index).fillna(0.0)
                b.rename("bench").to_csv(tmp_b, index_label="date")
                bench = tmp_b
        cmd = [sys.executable, "-m", "backtest._tearsheet_cli",
               "--returns", str(tmp_r), "--out", str(out), "--title", str(title)]
        if bench is not None:
            cmd += ["--benchmark", str(bench)]
        p = subprocess.run(cmd, cwd=str(BASE), capture_output=True, text=True, timeout=180)
        if p.returncode != 0:
            tail = (p.stderr or p.stdout or "").strip()[-400:]
            raise RuntimeError("quantstats 子进程失败 rc=%s：%s" % (p.returncode, tail))
    finally:
        for f in (tmp_r, tmp_b):
            try:
                f.unlink()
            except Exception:                                    # noqa: BLE001
                pass
    if not out.exists() or out.stat().st_size < 1024:
        raise RuntimeError("quantstats 未产出有效 HTML：%s" % out)
    return out


def _series_to_records(returns: pd.Series) -> list:
    r = pd.Series(returns).astype(float).dropna()
    return [{"date": str(i)[:10], "ret": float(v)} for i, v in r.items()]


def render_html(returns: pd.Series, benchmark: pd.Series = None, metrics: dict = None,
                params: dict = None, title: str = "回测报告") -> str:
    """自包含交互 HTML（plotly 内联）：净值曲线 + 回撤 + 指标卡"""
    import plotly.graph_objects as go
    from plotly.subplots import make_subplots
    r = pd.Series(returns).astype(float).dropna()
    metrics = metrics or compute_metrics(r)
    eq = (1 + r).cumprod()
    dd = (eq / eq.cummax() - 1) * 100

    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.7, 0.3],
                        vertical_spacing=0.06, subplot_titles=("净值曲线", "回撤 %"))
    fig.add_trace(go.Scatter(x=eq.index, y=eq.values, name="策略净值",
                             line=dict(color="#D4A843", width=2)), row=1, col=1)
    if benchmark is not None:
        beq = (1 + pd.Series(benchmark).astype(float).reindex(r.index).dropna()).cumprod()
        fig.add_trace(go.Scatter(x=beq.index, y=beq.values, name="基准净值",
                                 line=dict(color="#6C8EBF", width=1.5, dash="dot")),
                      row=1, col=1)
    fig.add_trace(go.Scatter(x=dd.index, y=dd.values, name="回撤",
                             fill="tozeroy", line=dict(color="#C0392B", width=1)),
                  row=2, col=1)
    fig.update_layout(template="plotly_dark", height=680, title=title,
                      hovermode="x unified", showlegend=True)
    fig.update_yaxes(title_text="净值", row=1, col=1)
    fig.update_yaxes(title_text="回撤 %", row=2, col=1)

    cards = "".join(
        f'<div style="flex:1;min-width:120px;background:#16213a;border-radius:10px;'
        f'padding:12px 14px;margin:4px"><div style="color:#8a94a6;font-size:12px">{k}</div>'
        f'<div style="font-size:20px;font-weight:700;color:{c}">{v}</div></div>'
        for k, v, c in [
            ("年化收益", f"{metrics.get('annual_return', 0)*100:.1f}%", "#2ECC71"),
            ("最大回撤", f"{metrics.get('max_drawdown', 0)*100:.1f}%", "#E74C3C"),
            ("夏普", f"{metrics.get('sharpe', 0):.2f}", "#D4A843"),
            ("索提诺", f"{metrics.get('sortino', 0):.2f}", "#D4A843"),
            ("卡玛", f"{metrics.get('calmar', 0):.2f}", "#D4A843"),
            ("日胜率", f"{metrics.get('win_rate', 0)*100:.1f}%", "#8a94a6"),
            ("月胜率", f"{metrics.get('monthly_win_rate', 0)*100:.1f}%", "#8a94a6"),
            ("期末净值", f"{metrics.get('final_nav', 0):.2f}", "#2ECC71"),
        ])
    params_html = ""
    if params:
        items = "".join(f'<span style="margin-right:14px;color:#8a94a6">{k}: <b>{v}</b></span>'
                        for k, v in params.items())
        params_html = f'<div style="color:#8a94a6;font-size:12px;margin-top:6px">{items}</div>'

    html = f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<title>{title}</title><style>body{{background:#0A1428;color:#e8ecf1;font-family:system-ui,sans-serif;
margin:0;padding:20px}}.wrap{{max-width:1100px;margin:0 auto}}</style></head><body>
<div class="wrap"><h2 style="margin:0 0 4px">{title}</h2>{params_html}
<div style="display:flex;flex-wrap:wrap;margin:12px 0">{cards}</div>
{fig.to_html(full_html=False, include_plotlyjs='inline')}
<div style="color:#6b7280;font-size:12px;margin-top:10px">回测含成本、非实盘；仅供研究，不构成投资建议。
不可成交过滤：买入侧一字板涨停（open≈high）已剔除 ｜ 卖出侧跌停封死（open≈low）不可卖、出场顺延到首个可卖日。
样本 {metrics.get('n_days', 0)} 日 · 生成 {time.strftime('%Y-%m-%d %H:%M:%S')}</div></div></body></html>"""
    return html


def grade_verdict(metrics: dict) -> str:
    """结论分级（backtest-acceptance 定稿口径 §4，全项目统一入口）：
      ✅ 有效 = 年化 > 0 **且** 夏普 > 0.5
      🟡 观察 = 年化 > 0 但夏普 ≤ 0.5（或指标缺失/样本不足）
      ❌ 无效 = 年化 ≤ 0（存在前视/口径违规时由调用方显式传入"无效"）
    旧口径 `年化 >= 0 → 有效` 会让年化=0 的样本被判有效，已废弃。"""
    m = metrics or {}
    ann = m.get("annual_return")
    sh = m.get("sharpe")
    if ann is None:
        return "观察"
    if ann > 0 and (sh is not None and sh > 0.5):
        return "有效"
    if ann > 0:
        return "观察"
    return "无效"


def archive(returns: pd.Series, params: dict = None, metrics: dict = None,
            benchmark: pd.Series = None, name: str = "backtest",
            category: str = "策略", factors: list = None,
            verdict: str = None, save_html: bool = True, out_dir: Path = None) -> dict:
    """存档回测结果：写时间戳 JSON + 自包含 HTML，返回 {json_path, html_path, metrics}

    ★命名规则（与因子池「类型_主题_日期」一致，便于检索）：
      {name}_{YYYYMMDD_HHMM}.{json,html}
      name = 主题 slug（如 growth_cap_beta / tech3_3factor / amihud）
      category = 类型（复刻/策略/因子/探索/验收），factors = 因子列表（筛选用）
      verdict = 有效/观察/无效（默认按 grade_verdict 自动判：年化>0 且夏普>0.5 才是有效）
    """
    out_dir = Path(out_dir) if out_dir else ARCHIVE_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    r = pd.Series(returns).astype(float).dropna()
    metrics = metrics or compute_metrics(r)
    ts = time.strftime("%Y%m%d_%H%M%S")
    stem = f"{name}_{ts}"
    title = params.get("name", name) if params else name
    verdict = verdict or grade_verdict(metrics)

    payload = {
        "name": name, "title": title, "category": category, "verdict": verdict,
        "factors": factors or [], "strategy": (params or {}).get("strategy", ""),
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "params": params or {}, "metrics": metrics,
        "caveats": list(CAVEATS),          # ★口径披露清单（含买入侧一字板 + 卖出侧跌停封死）
        "returns": _series_to_records(r),
        "benchmark": _series_to_records(pd.Series(benchmark)) if benchmark is not None else [],
    }
    json_path = out_dir / f"{stem}.json"
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")

    html_path = out_dir / f"{stem}.html"
    if save_html:
        html_path.write_text(render_html(r, benchmark=benchmark, metrics=metrics,
                                         params=params, title=title), encoding="utf-8")
    return {"json_path": str(json_path), "html_path": str(html_path) if save_html else "",
            "metrics": metrics}


def save_latest(key: str, returns: pd.Series, params: dict = None, metrics: dict = None,
                benchmark: pd.Series = None, category: str = "策略", factors: list = None,
                verdict: str = None, out_dir: Path = None) -> dict:
    """写/覆盖「当前最新」存档（固定名 latest_{key}，同参数重跑覆盖旧值）。
    配合 archive()（历史时间戳）实现「新的覆盖旧的 + 旧的进历史」。"""
    out_dir = Path(out_dir) if out_dir else ARCHIVE_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    r = pd.Series(returns).astype(float).dropna()
    metrics = metrics or compute_metrics(r)
    title = params.get("name", key) if params else key
    verdict = verdict or grade_verdict(metrics)
    payload = {
        "name": key, "title": title, "category": category, "verdict": verdict,
        "factors": factors or [], "strategy": (params or {}).get("strategy", ""),
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "params": params or {}, "metrics": metrics,
        "caveats": list(CAVEATS),          # ★口径披露清单（含买入侧一字板 + 卖出侧跌停封死）
        "returns": _series_to_records(r),
        "benchmark": _series_to_records(pd.Series(benchmark)) if benchmark is not None else [],
        "is_latest": True, "key": key,
    }
    json_path = out_dir / f"latest_{key}.json"
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    html_path = out_dir / f"latest_{key}.html"
    html_path.write_text(render_html(r, benchmark=benchmark, metrics=metrics,
                                     params=params, title=title), encoding="utf-8")
    return {"json_path": str(json_path), "html_path": str(html_path), "metrics": metrics}


def list_archives(out_dir: Path = None) -> dict:
    """列出回测存档 → {"latest": [...], "history": [...]}
    latest = 当前最新（latest_{key} 固定名，同参数覆盖）；history = 全部历史（时间戳）。"""
    out_dir = Path(out_dir) if out_dir else ARCHIVE_DIR
    if not out_dir.exists():
        return {"latest": [], "history": []}
    latest, history = [], []
    for j in sorted(out_dir.glob("*.json"), reverse=True):
        try:
            d = json.loads(j.read_text(encoding="utf-8"))
            if "metrics" not in d:
                continue
            name = d.get("name", "")
            category = d.get("category") or (
                "因子" if name.startswith("strong_") else
                "复刻" if name.startswith("script1") else "策略")
            ann = d.get("metrics", {}).get("annual_return")
            verdict = d.get("verdict") or grade_verdict(d.get("metrics") or {})
            item = {
                "name": name, "title": d.get("title"), "category": category,
                "verdict": verdict, "factors": d.get("factors") or [],
                "strategy": d.get("strategy", ""),
                "generated_at": d.get("generated_at"),
                "annual_return": ann,
                "max_drawdown": d.get("metrics", {}).get("max_drawdown"),
                "sharpe": d.get("metrics", {}).get("sharpe"),
                "json": str(j), "html": str(j.with_suffix(".html")),
                "has_html": j.with_suffix(".html").exists(),
                "is_latest": j.name.startswith("latest_"),
                "key": d.get("key", ""),
            }
            (latest if item["is_latest"] else history).append(item)
        except Exception:
            continue
    return {"latest": latest, "history": history}


def load_archive(path) -> dict:
    """读回 JSON 存档（returns 还原为 pd.Series）"""
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    if d.get("returns"):
        idx = pd.to_datetime([x["date"] for x in d["returns"]])
        d["returns_series"] = pd.Series([x["ret"] for x in d["returns"]], index=idx)
    return d


if __name__ == "__main__":
    # 自测：随机收益序列 → 存档 + 列表
    np.random.seed(1)
    idx = pd.date_range("2020-01-01", periods=1000, freq="B")
    rets = pd.Series(np.random.randn(1000) * 0.01 + 0.0004, index=idx)
    bench = pd.Series(np.random.randn(1000) * 0.008 + 0.0002, index=idx)
    res = archive(rets, params={"name": "自测策略", "topn": 5}, benchmark=bench, name="selftest")
    print("存档 JSON:", res["json_path"])
    print("存档 HTML:", res["html_path"])
    print("指标:", {k: round(v, 4) if isinstance(v, float) else v
                    for k, v in res["metrics"].items()})
    print("存档列表:", [(x["name"], x["generated_at"]) for x in list_archives()[:3]])
