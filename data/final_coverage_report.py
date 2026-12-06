# -*- coding: utf-8 -*-
"""data/final_coverage_report.py  数据覆盖完整度总报告（2000-01-01 至今）

把「盘点  回补  验证」三个阶段汇成一份可交付报告：
   每个数据集：行数 / 起止 / 股票数 / 目标起点 / 物理可行起点 / 状态 / 分年明细
   单位与口径：amount/volume 单位归一证据、财务元 vs 亿元、两融元、市值亿元、社融亿元
   边界声明：制度边界（两融 2010、龙虎榜 2005、股东户数 2013、分钟 2024、社融免费源 2015）
   回补动作记录：本次实际新增/重建了哪些库（来自 report/ 下各回补报告）
产出：report/data_coverage_final_<ts>.md + .json
用法：python data/final_coverage_report.py
"""
from __future__ import annotations

import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
CACHE = BASE / "data" / "cache"
REPORT = BASE / "report"
TARGET = "2000-01-01"

# (key, cn, db, table, date_col, where, physical_start, unit, note)
DS = [
    ("daily_bar", "日线行情 qfq", "bars.db", "daily_bar", "date", "adjust='qfq'", "1990-12-19",
     "价格元/amount元/volume股/turn%", "回测因子择时主数据；2000-2009 新浪同源回补", "daily"),
    ("index_daily", "指数日线 none", "bars.db", "daily_bar", "date", "adjust='none'", "2002-01-04",
     "点位", "14 条基准指数（沪深300 2002 起、上证综指 1990 起）"),
    ("minute_1m", "分钟 1m", "minute.db", "minute_1m", "trade_time", "", "2024-01-02",
     "价格元/volume股", "技术边界：公开源无 2000 年代分钟历史；滚动缓存（滚动 7 日，非全历史）", "minute"),
    ("minute_5m", "分钟 5m", "minute.db", "minute_5m", "trade_time", "", "2024-01-02",
     "价格元/volume股", "同上；近端全市场 5200+ 只双源", "minute"),
    ("finance_report", "财报（单季）", "finance.db", "finance_report", "period", "", "1990-12-31",
     "亿元", "上游 baostock/同花顺"),
    ("finance_ts", "财务三表 PIT", "finance_ts.db", "financials_ts", "end_date", "", "1998-12-31",
     "元", "东财回补；含公告日 ann_date（PIT 防前视）"),
    ("quality", "质量表", "finance_quality.db", "quality", "period", "", "2007-03-31",
     "比率/亿元", "上游最早 2007"),
    ("hist_mv", "历史市值（月末）", "hist_mv.db", "hist_mv", "month", "", "2000-01-31",
     "亿元", "amount/turn 反推，零网络"),
    ("lhb", "龙虎榜", "lhb_full.db", "lhb_detail", "date", "", "2005-01-04",
     "元", "制度边界：交易所 2005 起披露；2005-2009 已回补"),
    ("gdhs", "股东户数", "gdhs_full.db", "gdhs", "period", "", "2013-06-30",
     "户/元", "上游边界：东财 2013 起"),
    ("margin_market", "两融（市场级）", "rzrq_full.db", "margin_market", "date", "", "2010-03-31",
     "元", "制度边界：两融 2010-03-31 开闸；东财逐票聚合补齐 2016-2017"),
    ("dividend", "分红送转", "stock_dividend.db", "dividend", "date", "", "1990-03-01",
     "每股/元", "含 1990 年代；另有 dividend_cash 现金分红"),
    ("social_finance", "社融增量（月）", "macro.db", "social_finance", "month", "", "2015-01",
     "亿元", "上游边界：免费源仅 2015+（官方口径 2002 起）；替代见 macro_series.new_credit（2008+）", "month"),
    ("macro_series", "宏观扩展序列", "macro.db", "macro_series", "period", "", "2008-01",
     "亿元", "新增信贷/人民币贷款/社融（2008+，上游边界）", "month"),
    ("bond_yield", "国债收益率", "macro.db", "bond_yield", "date", "", "2002-01-04",
     "%", "中债曲线 2002 起（上游边界）", "daily"),
    ("stock_basic", "股票列表", "stock_basic.db", "stock_basic", "ipo_date", "", "1990-12-19",
     "-", "现存票 + delisted_list.csv 退市清单"),
    ("consensus_snap", "一致预期快照", "consensus_snap.db", "consensus_snap", "snap_date", "", "2026-09-01",
     "元", "快照类（按日刷新）"),
]


def _d8(v) -> str:
    """任意日期形态  YYYYMMDD（空值返回 ''）"""
    d = "".join(ch for ch in str(v or "") if ch.isdigit())
    if len(d) >= 8:
        return d[:8]
    if len(d) == 6:
        return d + "01"
    if len(d) == 4:
        return d + "0101"
    return ""


def ro(db):
    p = CACHE / db
    if not p.exists():
        return None
    return sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True, timeout=60)


def year_rows(con, table, dcol, where, unit_mode):
    """分年覆盖：year  rows / codes（date 或 month/period 前缀）"""
    w = f" WHERE {where}" if where else ""
    out = []
    try:
        key = f"substr({dcol},1,4)"
        cols = [r[1] for r in con.execute(f'PRAGMA table_info("{table}")')]
        has_code = "code" in cols
        if has_code:
            cur = con.execute(f"SELECT {key} y, COUNT(*), COUNT(DISTINCT code) FROM {table}{w} "
                              f"GROUP BY y ORDER BY y")
        else:
            cur = con.execute(f"SELECT {key} y, COUNT(*), NULL FROM {table}{w} GROUP BY y ORDER BY y")
        for y, n, c in cur:
            out.append({"year": str(y), "rows": n, "codes": c})
    except Exception:
        pass
    return out


def profile(d):
    key, cn, dbn, table, dcol, where, phys, unit, note = d[:9]
    gran = d[9] if len(d) > 9 else "year"
    r = {"key": key, "cn": cn, "db": dbn, "table": table, "physical_start": phys,
         "unit": unit, "note": note, "target_start": TARGET}
    con = ro(dbn)
    if con is None:
        r.update({"status": "库缺失", "rows": 0, "min": None, "max": None})
        return r
    try:
        w = f" WHERE {where}" if where else ""
        rows = con.execute(f'SELECT COUNT(*) FROM "{table}"{w}').fetchone()[0]
        mn, mx = con.execute(f'SELECT MIN("{dcol}"), MAX("{dcol}") FROM "{table}"{w}').fetchone()
        try:
            codes = con.execute(f'SELECT COUNT(DISTINCT code) FROM "{table}"{w}').fetchone()[0]
        except Exception:
            codes = None
        r.update({"rows": rows, "min": str(mn), "max": str(mx), "codes": codes})
        yrs = year_rows(con, table, dcol, where, unit)
        r["by_year"] = yrs
        r["year_count"] = len(yrs)
        ys = [y["year"] for y in yrs]
        required = max(TARGET, phys)
        r["required_start"] = required
        r["granularity"] = gran
        yr_last = int(str(mx)[:4]) if mx else int(datetime.now().year)
        # 只在「要求起点之后」检查断档；按粒度设每年最少观测数
        #  数据截止年（yr_last）为进行中的年份  不按满年要求，改按上年 80% 判断
        nominal = [str(y) for y in range(int(required[:4]), yr_last + 1)]
        min_per_year = {"daily": 200, "month": 6, "minute": 2, "year": 1}.get(gran, 1)
        ycount = {y["year"]: (y["codes"] if y["codes"] is not None else y["rows"]) for y in yrs}
        prev_cnt = None
        lasty = str(yr_last)
        if lasty in ycount:
            py = str(yr_last - 1)
            prev_cnt = ycount.get(py)
        missing = []
        for y in nominal:
            n = ycount.get(y, 0)
            if y == lasty:
                # 进行中的年份：有数据即算覆盖中（不按满年/满月要求）
                if n == 0:
                    missing.append(y)
            elif n < min_per_year:
                missing.append(y)
        # 首发年（数据起点所在年）按剩余月/日折算，不按满年要求
        if missing and str(mn)[:4] == missing[0]:
            missing = missing[1:]
        # 首发年内再有空档：用 20 天容差判断（起点晚于要求起点 20 天以上才算缺口）
        start_gap_days = 0
        mn8, req8 = _d8(mn), _d8(required)
        if mn8 and req8 and mn8 > req8:
            start_gap_days = (datetime.strptime(mn8, "%Y%m%d")
                              - datetime.strptime(req8, "%Y%m%d")).days
        r["missing_years_vs_required"] = missing[:20]
        r["start_gap_days"] = start_gap_days
        if rows == 0:
            r["status"] = "空（GAP）"
        elif gran == "minute":
            # 滚动缓存：只看是否新鲜（最新交易日距今 <=10 天），不要求按年齐备
            fresh_days = None
            if mx:
                mx8 = _d8(mx)
                if mx8:
                    fresh_days = (datetime.now() - datetime.strptime(mx8, "%Y%m%d")).days
            r["fresh_days"] = fresh_days
            r["status"] = ("已覆盖（滚动缓存）" if (fresh_days is not None and fresh_days <= 10)
                           else "缓存过期（STALE）")
        elif start_gap_days > 20 or missing:
            r["status"] = "缺口（PARTIAL）"
        elif phys > TARGET:
            r["status"] = "已覆盖（制度/上游边界）"
        else:
            r["status"] = "已覆盖"
    except Exception as e:
        r.update({"status": f"查询失败 {type(e).__name__}", "error": str(e)[:120]})
    finally:
        con.close()
    return r


def load_backfill_reports():
    out = []
    for fn in ("build_margin_market.json", "extend_macro_series.json",
               "backfill_finance_ts_em.json", "backfill_delisted_hist_report.json"):
        p = REPORT / fn
        if p.exists():
            try:
                out.append({"source": fn, "content": json.loads(p.read_text(encoding="utf-8"))})
            except Exception as e:
                out.append({"source": fn, "error": str(e)[:100]})
    return out


def latest_verification():
    import glob
    fs = sorted(glob.glob(str(REPORT / "coverage_verify_*.json")))
    if not fs:
        return None
    try:
        return json.loads(Path(fs[-1]).read_text(encoding="utf-8"))
    except Exception:
        return None


def md_report(payload):
    L = []
    L.append(f"# DSHQuant 数据覆盖完整度报告（目标起点 {TARGET}）")
    L.append(f"\n> 生成时间 {payload['ts']} ｜ 数据根 `data/cache` ｜ 本报告由 `data/final_coverage_report.py` 生成\n")
    ver = payload.get("verification") or {}
    s = (ver.get("summary") or {})
    L.append("## 0. 结论摘要\n")
    L.append(f"- 登记数据集 **{len(payload['datasets'])}** 个，其中「已覆盖」"
             f"**{sum(1 for d in payload['datasets'] if d['status'].startswith('已覆盖'))}** 个、"
             f"「空/缺口」**{sum(1 for d in payload['datasets'] if not d['status'].startswith('已覆盖'))}** 个")
    if s:
        L.append(f"- 自动验证：**通过 {s.get('passed')}/{s.get('total')}**"
                 + (f"；未通过 {s.get('failed_keys')}" if s.get("failed") else ""))
    L.append("- 边界（补不到不是 bug）：分钟级无 2000 年代历史；两融 2010-03-31 开闸；"
             "龙虎榜 2005 起披露；股东户数源端 2013+；社融免费源仅 2015+（替代：新增信贷/人民币贷款 2008+）\n")
    L.append("## 1. 覆盖矩阵\n")
    L.append("| 数据集 | 状态 | 区间 | 行数 | 股票数 | 要求起点 | 单位/口径 |")
    L.append("|---|---|---|---:|---:|---|---|")
    for d in payload["datasets"]:
        rng = f"{str(d.get('min') or '-')[:10]} ~ {str(d.get('max') or '-')[:10]}"
        L.append(f"| {d['cn']} | {d['status']} | {rng} | {d.get('rows', 0):,} | "
                 f"{d.get('codes') if d.get('codes') is not None else '-'} | {d.get('required_start','')} | {d['unit']} |")
    L.append("\n### 1.1 分年覆盖（行数 / 股票数）\n")
    for d in payload["datasets"]:
        ys = d.get("by_year") or []
        if not ys:
            continue
        L.append(f"**{d['cn']}**")
        txt = " ｜ ".join(f"{y['year']}:{y['codes'] if y['codes'] is not None else y['rows']}" for y in ys)
        L.append(f"\n- 年:股票数  {txt}\n")
        if d.get("missing_years_vs_required") and d.get("granularity") != "minute":
            L.append(f"-  要求起点之后缺年: {d['missing_years_vs_required']}\n")
    L.append("## 2. 单位与口径一致性\n")
    L.append("| 数据集 | 单位/口径 | 证据 |")
    L.append("|---|---|---|")
    for d in payload["datasets"]:
        L.append(f"| {d['cn']} | {d['unit']} | {d['note']} |")
    L.append("")
    if ver.get("items"):
        L.append("## 3. 自动验证明细（data/verify_coverage.py）\n")
        L.append("| 数据集 | 结果 | 说明 |")
        L.append("|---|---|---|")
        for it in ver["items"]:
            L.append(f"| {it['key']} | {'PASS' if it['ok'] else 'FAIL'} | {str(it.get('note'))[:90]} |")
        L.append("")
    back = payload.get("backfill_actions") or []
    if back:
        L.append("## 4. 本次回补动作\n")
        for b in back:
            c = b.get("content") or {}
            L.append(f"- **{b['source']}**：{json.dumps(c, ensure_ascii=False, default=str)[:400]}")
        L.append("")
    L.append("## 5. 复现命令\n")
    L.append("```bash\n"
             "python data/coverage_audit.py --integrity      # 起点/终点对账 + 口径体检\n"
             "python data/verify_coverage.py                 # 逐数据集覆盖/单位/口径验证\n"
             "python data/final_coverage_report.py           # 本报告\n"
             "python data/build_margin_market.py             # 两融市场级重建（东财聚合）\n"
             "python data/extend_macro_series.py             # 宏观信用序列补齐\n"
             "python data/backfill_finance_ts_em.py          # 财务三表 PIT 回补\n"
             "python data/backfill_delisted_hist.py --workers 2   # 退市股历史（baostock 严格 2 并发）\n"
             "```\n")
    L.append("\n*本报告仅用于研究，不构成投资建议。*\n")
    return "\n".join(L)


def main():
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    items = [profile(d) for d in DS]
    payload = {"ts": ts, "target_start": TARGET, "datasets": items,
               "verification": latest_verification(),
               "backfill_actions": load_backfill_reports()}
    REPORT.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    (REPORT / f"data_coverage_final_{stamp}.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    md = md_report(payload)
    (REPORT / f"data_coverage_final_{stamp}.md").write_text(md, encoding="utf-8")
    print(md[:3000])
    return 0


if __name__ == "__main__":
    sys.exit(main())
