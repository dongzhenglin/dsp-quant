# -*- coding: utf-8 -*-
"""data/data_coverage_report.py — 全数据集覆盖率盘点报告（2000-01-01 至今）

盘点对象：日线 / 指数 / 分钟 / 财务（含 PIT 三表）/ 财务质量 / 龙虎榜 / 股东户数 /
          两融 / 分红 / 历史市值 / 宏观 / 一致预期 / 分钟因子产物 / 市场快照。
产出：report/data_coverage_<ts>.json + .md
      每项给出 rows / 起止 / 代码数 / 目标起点 / 上游源边界 / 状态（OK / PARTIAL / GAP / BOUNDARY）。

用法：python data/data_coverage_report.py [--json]
"""
from __future__ import annotations

import argparse
import glob
import io
import json
import os
import sqlite3
import sys
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
CACHE = BASE / "data" / "cache"
REPORT = BASE / "report"
TARGET = "2000-01-01"


def _target_tol() -> str:
    """目标起点容差：2000-01-01 为周六，首个交易日 2000-01-04；允许 +15 天。"""
    return (datetime.strptime(TARGET, "%Y-%m-%d") + timedelta(days=15)).strftime("%Y-%m-%d")

# (名称, 库文件, 表, 日期列, where, 上游源边界说明)
DATASETS = [
    ("日线行情 qfq", "bars.db", "daily_bar", "date", "adjust='qfq'", ""),
    ("指数日线 none", "bars.db", "daily_bar", "date", "adjust='none'",
     "各指数上市日不同（见 bars.db code 起止）"),
    ("分钟 1m（db）", "minute.db", "minute_1m", "trade_time", "", "原始分钟源 2020 起；DB 为滚动缓存"),
    ("分钟 5m（db）", "minute.db", "minute_5m", "trade_time", "", "原始分钟源 2020 起；DB 为滚动缓存"),
    ("财务（新浪/THS）", "finance.db", "finance_report", "period", "", ""),
    ("财务三表 PIT", "finance_ts.db", "financials_ts", "end_date", "",
     "新浪三表接口暂不可用（返回非 JSON，2026-09-14 实测）；Tushare 未配置 token → 待源恢复/配 token 后回补"),
    ("财务质量", "finance_quality.db", "quality", "period", "", "同花顺质量数据 2007 起"),
    ("龙虎榜", "lhb_full.db", "lhb_detail", "date", "", "东财源 2005 起"),
    ("股东户数", "gdhs_full.db", "gdhs", "ann_date", "", "东财源 2013 起"),
    ("两融（市场级）", "rzrq_full.db", "margin_market", "date", "", "两融业务 2010-03 起"),
    ("分红", "stock_dividend.db", "dividend", "date", "", ""),
    ("历史市值（月）", "hist_mv.db", "hist_mv", "month", "", ""),
    ("宏观-国债收益率", "macro.db", "bond_yield", "date", "", "中债曲线 2002 起"),
    ("宏观-社融", "macro.db", "social_finance", "month", "", "东财源 2015 起"),
    ("一致预期快照", "consensus_snap.db", "consensus_snap", "snap_date", "", "快照类（按需刷新）"),
]


def _ro(db: Path):
    return sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=60)


def profile(name, dbn, table, dcol, where, boundary):
    p = CACHE / dbn
    if not p.exists():
        return {"name": name, "db": dbn, "table": table, "status": "GAP", "note": "库文件缺失"}
    try:
        c = _ro(p)
        w = f" WHERE {where}" if where else ""
        rows = c.execute(f"SELECT COUNT(*) FROM {table}{w}").fetchone()[0]
        mn, mx = c.execute(f"SELECT MIN({dcol}), MAX({dcol}) FROM {table}{w}").fetchone()
        codes = None
        try:
            codes = c.execute(f"SELECT COUNT(DISTINCT code) FROM {table}{w}").fetchone()[0]
        except Exception:
            pass
        c.close()
    except Exception as e:
        return {"name": name, "db": dbn, "table": table, "status": "ERROR",
                "note": f"{type(e).__name__}: {str(e)[:80]}"}
    st = "OK"
    if not rows:
        st = "GAP"
    elif boundary:
        st = "BOUNDARY"
    elif mn and str(mn) > _target_tol():
        st = "PARTIAL"
    return {"name": name, "db": dbn, "table": table, "rows": rows, "min": str(mn), "max": str(mx),
            "codes": codes, "target": TARGET, "boundary": boundary, "status": st}


def bars_year_coverage():
    """bars qfq 分年：代码数/行数"""
    c = _ro(CACHE / "bars.db")
    out = []
    for y, nc, n in c.execute("SELECT substr(date,1,4) y, COUNT(DISTINCT code), COUNT(*) "
                              "FROM daily_bar WHERE adjust='qfq' GROUP BY y ORDER BY y"):
        out.append({"year": y, "codes": nc, "rows": n})
    c.close()
    return out


def index_list():
    c = _ro(CACHE / "bars.db")
    out = [{"code": r[0], "rows": r[1], "min": r[2], "max": r[3]}
           for r in c.execute("SELECT code,COUNT(*),MIN(date),MAX(date) FROM daily_bar "
                              "WHERE adjust='none' GROUP BY code ORDER BY code")]
    c.close()
    return out


def minute_zips():
    import pandas as pd
    out = []
    for freq in ("1m_price_zip", "5m_price_zip"):
        for z in sorted(glob.glob(str(BASE / "data" / "minute" / "download" / freq / "*.zip"))):
            try:
                with zipfile.ZipFile(z) as zf:
                    days = sorted(n[:-8] for n in zf.namelist() if n.endswith(".parquet"))
                out.append({"zip": os.path.basename(z), "freq": freq, "days": len(days),
                            "first": days[0] if days else None, "last": days[-1] if days else None})
            except Exception as e:
                out.append({"zip": os.path.basename(z), "freq": freq, "error": str(e)[:60]})
    return out


def parquet_assets():
    import pandas as pd
    out = []
    for p in ("data/minute/kline5m_factors.parquet", "data/minute/intraday_factors_v2.parquet"):
        fp = BASE / p
        if not fp.exists():
            out.append({"path": p, "status": "GAP"})
            continue
        try:
            df = pd.read_parquet(fp)
            dcol = next((x for x in ("date", "trade_date") if x in df.columns), None)
            out.append({"path": p, "rows": len(df),
                        "max": str(df[dcol].max()) if dcol else None,
                        "codes": int(df["code"].nunique()) if "code" in df.columns else None})
        except Exception as e:
            out.append({"path": p, "status": f"ERR {str(e)[:50]}"})
    return out


def snapshot_assets():
    """快照/实时类（不落历史库）：a-stock-data 市场快照 + 资金流实时验证接口。"""
    out = []
    snaps = sorted(glob.glob(str(CACHE / "astock" / "snapshot-*.json")))
    out.append({"name": "市场快照（a-stock-data）", "kind": "snapshot",
                "files": len(snaps), "latest": os.path.basename(snaps[-1]) if snaps else None,
                "content": "指数/涨停池/连板情绪/行业资金流/龙虎榜/重点监控/财联社快讯/PMI"})
    out.append({"name": "资金流（实时验证）", "kind": "live_api",
                "content": "moneyflow_verify 逐票主力净流入 + top_list 龙虎榜 + cyq_perf 筹码（5min 缓存，不落历史库；"
                           "行业资金流见市场快照）"})
    return out


def render_md(rep):
    L = [f"# DSHQuant 数据覆盖率报告 · {rep['ts']}", "",
         f"目标区间：**{TARGET} ~ 今** ｜ 口径：bars.db qfq 为主行情；事件/宏观按上游源边界标注", "",
         "## 1. 数据集覆盖", "",
         "| 数据集 | 库/表 | 行数 | 起始 | 最新 | 代码数 | 目标起点 | 上游边界 | 状态 |",
         "|---|---|---:|---|---|---:|---|---|---|"]
    for r in rep["datasets"]:
        L.append(f"| {r['name']} | {r.get('db','')}/{r.get('table','')} | "
                 f"{r.get('rows','-')} | {r.get('min','-')} | {r.get('max','-')} | "
                 f"{r.get('codes') if r.get('codes') is not None else '-'} | {TARGET} | "
                 f"{r.get('boundary') or '-'} | {r['status']} |")
    L += ["", "## 2. 日线 qfq 分年覆盖（代码数 / 行数）", "",
          "| 年份 | 代码数 | 行数 |", "|---|---:|---:|"]
    for r in rep["bars_years"]:
        L.append(f"| {r['year']} | {r['codes']} | {r['rows']:,} |")
    L += ["", "## 3. 指数日线（bars.db adjust=none）", "",
          "| 指数 | 行数 | 起始 | 最新 |", "|---|---:|---|---|"]
    for r in rep["indices"]:
        L.append(f"| {r['code']} | {r['rows']} | {r['min']} | {r['max']} |")
    L += ["", "## 4. 分钟原始数据（zip，逐日 parquet）", "",
          "| zip | 频率 | 交易日数 | 首日 | 末日 |", "|---|---|---:|---|---|"]
    for r in rep["minute_zips"]:
        L.append(f"| {r.get('zip')} | {r.get('freq')} | {r.get('days','-')} | {r.get('first','-')} | {r.get('last','-')} |")
    L += ["", "## 5. 分钟因子产物", ""]
    for r in rep["parquet"]:
        L.append(f"- `{r['path']}`: " + (f"rows={r.get('rows')} max={r.get('max')} codes={r.get('codes')}"
                                         if r.get("rows") is not None else str(r.get("status"))))
    L += ["", "## 6. 快照 / 实时类（不落历史库）", ""]
    for r in rep.get("snapshots", []):
        extra = (f" · 文件 {r.get('files')} 个，最新 {r.get('latest')}" if r.get("files") is not None else "")
        L.append(f"- **{r['name']}**（{r['kind']}）：{r.get('content','')}{extra}")
    L += ["", "## 7. 缺口与结论", ""]
    for r in rep["datasets"]:
        if r["status"] in ("GAP", "PARTIAL", "ERROR"):
            L.append(f"- **{r['name']}**：{r['status']}（{r.get('min','-')} ~ {r.get('max','-')}）"
                     + (f"；{r['boundary']}" if r.get("boundary") else ""))
        elif r["status"] == "BOUNDARY":
            L.append(f"- {r['name']}：源边界（{r['boundary']}），{r.get('min','-')} ~ {r.get('max','-')}")
    L += ["", "---", "*本报告由 data/data_coverage_report.py 生成（只读盘点，不修改任何库）*"]
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true", help="只打印 JSON")
    args = ap.parse_args()
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    rep = {"ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "target": TARGET,
           "datasets": [profile(*d) for d in DATASETS],
           "bars_years": bars_year_coverage(), "indices": index_list(),
           "minute_zips": minute_zips(), "parquet": parquet_assets(),
           "snapshots": snapshot_assets()}
    REPORT.mkdir(exist_ok=True)
    (REPORT / f"data_coverage_{ts}.json").write_text(
        json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    md = render_md(rep)
    (REPORT / f"data_coverage_{ts}.md").write_text(md, encoding="utf-8")
    (REPORT / "data_coverage_latest.md").write_text(md, encoding="utf-8")
    if args.json:
        print(json.dumps(rep, ensure_ascii=False, indent=1))
    else:
        n_ok = sum(1 for r in rep["datasets"] if r["status"] == "OK")
        n_bd = sum(1 for r in rep["datasets"] if r["status"] == "BOUNDARY")
        n_bad = sum(1 for r in rep["datasets"] if r["status"] in ("GAP", "PARTIAL", "ERROR"))
        print(f"数据覆盖率报告：OK {n_ok} / 源边界 {n_bd} / 缺口 {n_bad} → "
              f"report/data_coverage_{ts}.md（+ latest.md）")
        for r in rep["datasets"]:
            if r["status"] in ("GAP", "PARTIAL", "ERROR"):
                print(f"  [{r['status']}] {r['name']}: {r.get('min','-')} ~ {r.get('max','-')} "
                      f"rows={r.get('rows','-')} {r.get('note','')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
