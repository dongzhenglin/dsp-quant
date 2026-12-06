# -*- coding: utf-8 -*-
"""data/verify_ths_avg_price.py — 同花顺 830000「A股平均股价」与本系统自算口径的逐日校验

■ 校验什么
  同花顺 830000（客户端内部统计指数，元/股）  ⟷  本库自算的两条口径：
    · 流通市值加权（avg_price_daily.avg_price，主对照；= Σ流通市值 ÷ Σ流通股本）
    · 总股本加权  （avg_price_daily.avg_price_total，副对照）
  目的：① 确认 830000 到底对应哪种算法（流通股本加权 / 总股本加权 / 其它），
        ② 量化两源差异的量级与结构（整体偏差、逐年偏差、异常日），
        ③ 留一份可复现的验收报告（写进 output/，含口径与样本边界）。

■ 用法
    python data/verify_ths_avg_price.py                 # 打印摘要 + 写报告
    python data/verify_ths_avg_price.py --json          # 只打印 JSON（脚本消费）
    python data/verify_ths_avg_price.py --no-write      # 不写报告文件
    python data/verify_ths_avg_price.py --tail 30       # 逐日对照表行数（默认 20）
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.cache import CACHE_DIR  # noqa: E402

DB = CACHE_DIR / "avg_price.db"
OUT_DIR = BASE / "output"


# ★R46：immutable 候选必须过 data/ro_connect.py 守卫（唯一判据来源）；
#   import 失败（脚本目录不在 sys.path 等）时**不做 immutable 尝试**（保守）。
try:
    from data.ro_connect import ro_suffixes as _ro_suffixes
except Exception:                                            # pragma: no cover
    def _ro_suffixes(_db, **_kw):
        return ("?mode=ro", ""), "ro_connect 不可用 ⇒ 不做 immutable 尝试"


def _connect_read(db: Path) -> sqlite3.Connection:
    uri = Path(db).resolve().as_uri()
    last = None
    for suffix in _ro_suffixes(db)[0]:                     # ★R46：immutable 走守卫
        con = None
        try:
            con = sqlite3.connect(uri + suffix, uri=True, timeout=30) if suffix \
                else sqlite3.connect(str(db), timeout=30)
            con.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
            return con
        except Exception as e:  # noqa: BLE001
            last = e
            if con is not None:
                try:
                    con.close()
                except Exception:
                    pass
    raise last


def load_frames() -> tuple:
    """→ (ths_df, local_df, ths_meta)；两表都按日期升序、缺失表返回空 DataFrame

    local_df 含 4 条候选规则列（有则带出）：avg_price(流通加权) / avg_price_total /
    avg_price_simple(等权算术平均) / avg_price_median(中位数)。
    """
    con = _connect_read(DB)
    try:
        tabs = {r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        ths = pd.DataFrame(columns=["date", "close"])
        meta = {}
        if "ths_avg_price" in tabs:
            ths = pd.read_sql_query(
                "SELECT date, close FROM ths_avg_price ORDER BY date", con)
            if "ths_avg_price_meta" in tabs:
                meta = {str(k): str(v) for k, v in
                        con.execute("SELECT k, v FROM ths_avg_price_meta").fetchall()}
        local = pd.DataFrame(columns=["date", "avg_price", "n_stocks", "avg_price_total"])
        if "avg_price_daily" in tabs:
            cols = {r[1] for r in con.execute("PRAGMA table_info(avg_price_daily)").fetchall()}
            sel = "date, avg_price, n_stocks"
            for c, alias in (("avg_price_total", "avg_price_total"),
                             ("avg_price_simple", "avg_price_simple"),
                             ("avg_price_median", "avg_price_median")):
                sel += f", {c}" if c in cols else f", NULL AS {alias}"
            local = pd.read_sql_query(f"SELECT {sel} FROM avg_price_daily ORDER BY date", con)
    finally:
        con.close()
    for df in (ths, local):
        if not df.empty:
            df["date"] = df["date"].astype(str)
    return ths, local, meta


def _corr(a: np.ndarray, b: np.ndarray) -> float | None:
    if len(a) < 3 or np.std(a) == 0 or np.std(b) == 0:
        return None
    return float(np.corrcoef(a, b)[0, 1])


def _stats(diff: np.ndarray, base: np.ndarray) -> dict:
    if len(diff) == 0:
        return {}
    ad = np.abs(diff)
    pct = np.where(base != 0, diff / base * 100, np.nan)
    pct = pct[np.isfinite(pct)]
    return {
        "n": int(len(diff)),
        "diff_mean": float(np.mean(diff)),
        "diff_abs_mean": float(np.mean(ad)),
        "diff_abs_median": float(np.median(ad)),
        "diff_abs_max": float(np.max(ad)),
        "diff_abs_p95": float(np.percentile(ad, 95)),
        "pct_mean": float(np.mean(pct)) if len(pct) else None,
        "pct_abs_mean": float(np.mean(np.abs(pct))) if len(pct) else None,
        "pct_abs_max": float(np.max(np.abs(pct))) if len(pct) else None,
    }


def verify(tail: int = 20) -> dict:
    ths, local, tmeta = load_frames()
    out = {"ok": False, "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "db": str(DB)}
    if ths.empty:
        out.update({"error": "库内没有同花顺 830000 序列（ths_avg_price 表为空/不存在）",
                    "hint": "先运行 python data/ingest_ths_avg_price.py --file <同花顺客户端导出文件>"})
        return out
    if local.empty:
        out.update({"error": "库内没有本地口径序列（avg_price_daily 为空/不存在）",
                    "hint": "先运行 python data/build_avg_price.py --rebuild"})
        return out

    m = ths.merge(local, on="date", how="outer", indicator=True).sort_values("date")
    both = m[m["_merge"] == "both"].copy()
    out["ok"] = True
    out["ths"] = {"rows": int(len(ths)), "start": str(ths["date"].iloc[0]),
                  "end": str(ths["date"].iloc[-1]),
                  "meta": {k: tmeta.get(k) for k in
                           ("ths_source_file", "ths_source_mtime", "ths_parser",
                            "ths_built_at", "ths_code", "ths_name") if tmeta.get(k)}}
    out["local"] = {"rows": int(len(local)), "start": str(local["date"].iloc[0]),
                    "end": str(local["date"].iloc[-1])}
    out["align"] = {"both": int(len(both)),
                    "ths_only": int((m["_merge"] == "left_only").sum()),
                    "local_only": int((m["_merge"] == "right_only").sum()),
                    "ths_only_span": _span(m[m["_merge"] == "left_only"]["date"]),
                    "local_only_span": _span(m[m["_merge"] == "right_only"]["date"])}
    if both.empty:
        out["error"] = "两源没有共同交易日，无法校验"
        return out

    t = both["close"].to_numpy(float)
    # ★2026-09-30：4 条候选规则都对照（float=流通加权 / total=总股本加权 / simple=等权算术平均 /
    #   median=中位数）——同花顺 830000 的算法未公开，这张表就是用数据回答"它到底是哪条"。
    _RULE_COLS = (("float", "avg_price", "流通市值加权（Σ流通市值 ÷ Σ流通股本）"),
                  ("total", "avg_price_total", "总股本加权（Σ总市值 ÷ Σ总股本）"),
                  ("simple", "avg_price_simple", "等权算术平均（Σ收盘价 ÷ 只数）"),
                  ("median", "avg_price_median", "收盘价中位数"))
    out["by_rule"] = {}
    for key, col, label in _RULE_COLS:
        if col not in both.columns:
            out["by_rule"][key] = {}
            continue
        v = pd.to_numeric(both[col], errors="coerce").to_numpy(float)
        msk = np.isfinite(v)
        if msk.sum() < 3:
            out["by_rule"][key] = {}
            continue
        s = _stats(t[msk] - v[msk], v[msk])
        s.update({
            "label": label,
            "corr_level": _corr(t[msk], v[msk]),
            "corr_return": _corr(np.diff(t[msk]) / t[msk][:-1], np.diff(v[msk]) / v[msk][:-1]),
        })
        out["by_rule"][key] = s
    # 兼容旧键（页面/其它消费者只认 vs_float / vs_total）
    out["vs_float"] = dict(out["by_rule"].get("float") or {})
    out["vs_total"] = dict(out["by_rule"].get("total") or {})
    lf = both["avg_price"].to_numpy(float)

    # 逐年对照（以展示口径 float 为基准，另给出该年最接近的规则）
    both["year"] = both["date"].str[:4]
    years = []
    for y, g in both.groupby("year"):
        years.append({
            "year": str(y), "n": int(len(g)),
            "ths_first": round(float(g["close"].iloc[0]), 4),
            "ths_last": round(float(g["close"].iloc[-1]), 4),
            "ths_chg_pct": round(float(g["close"].iloc[-1] / g["close"].iloc[0] - 1) * 100, 2),
            "local_last": round(float(g["avg_price"].iloc[-1]), 4),
            "local_chg_pct": round(float(g["avg_price"].iloc[-1] / g["avg_price"].iloc[0] - 1) * 100, 2),
            "diff_pct_abs_mean": round(float(np.mean(np.abs(
                (g["close"] - g["avg_price"]) / g["avg_price"] * 100))), 4),
        })
    out["years"] = years

    # 偏差最大的日子（诊断用）
    both["diff"] = t - lf
    both["diff_pct"] = both["diff"] / lf * 100
    worst = both.reindex(both["diff_pct"].abs().sort_values(ascending=False).index).head(10)
    out["worst"] = [{"date": w["date"], "ths": round(float(w["close"]), 4),
                     "local": round(float(w["avg_price"]), 4),
                     "diff": round(float(w["diff"]), 4),
                     "diff_pct": round(float(w["diff_pct"]), 4)}
                    for w in worst.to_dict("records")]

    # 最近 tail 日逐日对照
    out["tail"] = []
    for w in both.tail(tail).to_dict("records"):
        def _num(x):
            return round(float(x), 4) if x is not None and pd.notna(x) else None
        out["tail"].append({
            "date": w["date"], "ths": round(float(w["close"]), 4),
            "local": round(float(w["avg_price"]), 4),
            "local_total": _num(w.get("avg_price_total")),
            "local_simple": _num(w.get("avg_price_simple")),
            "local_median": _num(w.get("avg_price_median")),
            "diff": round(float(w["diff"]), 4),
            "diff_pct": round(float(w["diff_pct"]), 4)})

    # 结论：830000 命中哪条候选规则（4 条里日均绝对偏差最小者）
    _names = {"float": "流通市值加权", "total": "总股本加权",
              "simple": "等权算术平均", "median": "中位数"}
    cand = [(k, v) for k, v in (out.get("by_rule") or {}).items()
            if v.get("diff_abs_mean") is not None]
    if cand:
        cand.sort(key=lambda kv: kv[1]["diff_abs_mean"])
        bk, bs = cand[0]
        out["best_rule"] = bk
        _cl = bs.get("corr_level")
        _cr = bs.get("corr_return")
        _pct = bs.get("pct_abs_mean") or 0.0
        _hit = (bs["diff_abs_mean"] < 0.05 and _pct < 0.5)
        out["verdict"] = (
            f"830000 与 **{_names.get(bk, bk)}** 最接近：日均绝对偏差 {bs['diff_abs_mean']:.4f} 元"
            f"（{_pct:.4f}%）｜最大 {bs['diff_abs_max']:.4f} 元"
            + (f"｜水平相关 {_cl:.6f}" if _cl is not None else "")
            + (f"｜日收益相关 {_cr:.6f}" if _cr is not None else "")
            + ("。偏差极小 → **830000 的算法就是它**；可用 "
               "`python data/match_avg_price_rule.py --from-db --pin` 锁定展示口径。"
               if _hit else
               "。偏差仍偏大 → 830000 的算法不在这 4 条里（或成分域/股本口径不同），"
               "请结合第 4 节异常日清单判断。"))
        if len(cand) > 1:
            out["verdict"] += (f"（次好：{_names.get(cand[1][0], cand[1][0])} "
                               f"{cand[1][1]['diff_abs_mean']:.4f} 元）")
    return out


def _span(dates) -> str:
    if len(dates) == 0:
        return ""
    return f"{dates.min()}~{dates.max()}" if len(dates) > 1 else str(dates.iloc[0])


# ══════════════════════════════════════════════════════════════════
# 报告
# ══════════════════════════════════════════════════════════════════
def render_md(r: dict) -> str:
    if not r.get("ok"):
        return f"# 830000 校验报告\n\n未通过：{r.get('error')}\n\n提示：{r.get('hint','')}\n"
    L = []
    A = L.append
    A(f"# 同花顺 830000「A股平均股价」校验报告（{r['ts']}）\n")
    A(f"> 数据源：`{r['db']}` ｜ 生成：`python data/verify_ths_avg_price.py`\n")
    A("## 1. 样本\n")
    A("| 序列 | 行数 | 区间 |")
    A("|---|---:|---|")
    A(f"| 同花顺 830000（原始序列） | {r['ths']['rows']} | {r['ths']['start']} ~ {r['ths']['end']} |")
    A(f"| 本地自算（4 条候选规则） | {r['local']['rows']} | {r['local']['start']} ~ {r['local']['end']} |")
    A("")
    tm = r["ths"].get("meta") or {}
    if tm:
        A("同花顺 830000 来源：" + "｜".join(f"{k}={v}" for k, v in tm.items()) + "\n")
    al = r["align"]
    A(f"对齐：共同交易日 **{al['both']}**；仅 830000 {al['ths_only']}"
      + (f"（{al['ths_only_span']}）" if al["ths_only_span"] else "")
      + f"；仅本地 {al['local_only']}"
      + (f"（{al['local_only_span']}）" if al["local_only_span"] else "") + "\n")
    A("## 2. 偏差与相关（830000 − 本库自算；4 条候选规则并列对照）\n")
    A("| 候选规则 | 共同日 | 平均偏差(元) | 日均绝对偏差(元) | 中位(元) | p95(元) | 最大(元) | 日均绝对偏差(%) | 最大(%) | 水平相关 | 日收益相关 |")
    A("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")

    def f4(x):
        return f"{x:.4f}" if x is not None else "—"

    def f6(x):
        return f"{x:.6f}" if x is not None else "—"

    _by = r.get("by_rule") or {}
    _order = [("float", "流通市值加权"), ("total", "总股本加权"),
              ("simple", "等权算术平均"), ("median", "中位数")]
    for key, name in _order:
        s = _by.get(key) or r.get("vs_" + key) or {}
        if not s:
            A(f"| {name} | — | — | — | — | — | — | — | — | — | — |")
            continue
        mark = " ★" if key == (r.get("best_rule") or "float") else ""
        A(f"| {name}{mark} | {s['n']} | {f4(s['diff_mean'])} | {f4(s['diff_abs_mean'])} | "
          f"{f4(s['diff_abs_median'])} | {f4(s['diff_abs_p95'])} | {f4(s['diff_abs_max'])} | "
          f"{f4(s.get('pct_abs_mean'))} | {f4(s.get('pct_abs_max'))} | "
          f"{f6(s.get('corr_level'))} | {f6(s.get('corr_return'))} |")
    A("")
    if r.get("verdict"):
        A(f"**结论**：{r['verdict']}\n")
    A("## 3. 逐年对照\n")
    A("| 年份 | 共同交易日 | 830000 年末 | 830000 年内涨跌% | 本地年末 | 本地年内涨跌% | 日均绝对偏差% |")
    A("|---|---:|---:|---:|---:|---:|---:|")
    for y in r.get("years", []):
        A(f"| {y['year']} | {y['n']} | {y['ths_last']:.4f} | {y['ths_chg_pct']:+.2f} | "
          f"{y['local_last']:.4f} | {y['local_chg_pct']:+.2f} | {y['diff_pct_abs_mean']:.4f} |")
    A("")
    A("## 4. 偏差最大的 10 个交易日（诊断用）\n")
    A("| 日期 | 830000 | 本地 | 差(元) | 差(%) |")
    A("|---|---:|---:|---:|---:|")
    for w in r.get("worst", []):
        A(f"| {w['date']} | {w['ths']:.4f} | {w['local']:.4f} | {w['diff']:+.4f} | {w['diff_pct']:+.4f} |")
    A("")
    A(f"## 5. 最近 {len(r.get('tail', []))} 个交易日逐日对照\n")
    A("| 日期 | 830000 | 流通市值加权 | 总股本加权 | 等权算术平均 | 中位数 | 差(元) | 差(%) |")
    A("|---|---:|---:|---:|---:|---:|---:|---:|")
    for t in r.get("tail", []):
        def _s(x):
            return f"{x:.4f}" if x is not None else "—"
        A(f"| {t['date']} | {t['ths']:.4f} | {t['local']:.4f} | {_s(t.get('local_total'))} | "
          f"{_s(t.get('local_simple'))} | {_s(t.get('local_median'))} | "
          f"{t['diff']:+.4f} | {t['diff_pct']:+.4f} |")
    A("")
    A("---")
    A("口径说明：830000 = 同花顺 PC 客户端「A股平均股价」（指数代码 830000 / 市场 URSI）；")
    A("本地自算 4 条候选规则同一成分域（当日有不复权收盘价且有已知流通股本的 A 股），")
    A("价格取 bars.db(adjust='none')、")
    A("股本取 finance_ext.db::capital.circulating_capital（as-of 前向填充）。两源独立，故偏差既含")
    A("成分域差异（北交所/停牌/新股/退市）也含股本口径差异。")
    return "\n".join(L) + "\n"


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="同花顺 830000 与本地口径逐日校验")
    ap.add_argument("--json", action="store_true", help="只输出 JSON")
    ap.add_argument("--no-write", action="store_true", help="不写报告文件")
    ap.add_argument("--tail", type=int, default=20, help="逐日对照行数（默认 20）")
    args = ap.parse_args()

    if not DB.exists():
        print(f"库不存在：{DB}（先 python data/build_avg_price.py）")
        return 1
    r = verify(tail=max(1, args.tail))
    if args.json:
        print(json.dumps(r, ensure_ascii=False, indent=1))
        return 0 if r.get("ok") else 1

    if not r.get("ok"):
        print(f"[verify] {r.get('error')}")
        print(f"[verify] {r.get('hint','')}")
        return 1

    md = render_md(r)
    path = None
    if not args.no_write:
        try:
            OUT_DIR.mkdir(parents=True, exist_ok=True)
            path = OUT_DIR / f"ths_avg_price_verify_{datetime.now().strftime('%Y%m%d')}.md"
            path.write_text(md, encoding="utf-8")
        except Exception as e:  # noqa: BLE001  写不进去不该让校验失败（沙箱/只读部署）
            path = None
            print(f"[verify] ⚠ 报告写入失败（{type(e).__name__}: {str(e)[:60]}）；"
                  f"用 --no-write 跳过，或用 --json 取结构化结果")

    def _s(x, nd=6):
        return f"{x:.{nd}f}" if x is not None else "—"

    print(f"[verify] 830000 {r['ths']['rows']} 行（{r['ths']['start']}~{r['ths']['end']}）"
          f" ⟷ 本地自算 {r['local']['rows']} 行；共同交易日 {r['align']['both']}")
    _names = {"float": "流通市值加权", "total": "总股本加权",
              "simple": "等权算术平均", "median": "中位数"}
    for k in ("float", "total", "simple", "median"):
        s = (r.get("by_rule") or {}).get(k) or {}
        if not s:
            continue
        star = " ★" if k == r.get("best_rule") else ""
        print(f"[verify] vs {_names[k]:<6}：日均绝对偏差 {_s(s['diff_abs_mean'], 4)} 元"
              f"（{_s(s.get('pct_abs_mean'), 4)}%）｜最大 {_s(s['diff_abs_max'], 4)} 元"
              f"｜水平相关 {_s(s.get('corr_level'))}{star}")
    if r.get("verdict"):
        print("[verify] 结论：" + r["verdict"])
    if r.get("best_rule"):
        print(f"[verify] 想按命中规则展示：python data/match_avg_price_rule.py --from-db --pin")
    if path:
        print(f"[verify] 报告已写入 {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
