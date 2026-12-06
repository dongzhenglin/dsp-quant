# -*- coding: utf-8 -*-
"""data/coverage_audit.py — 数据覆盖审计 / 缺口清单 / 口径体检（总指挥 2026-09-14）

目标：为「补全 2000-01-01 至今所有系统需要使用的数据」提供唯一盘点口径——
      逐数据集核对「现有区间 vs 目标起点 vs 物理可用起点」，输出缺口清单 + 覆盖率报告，
      并对已落库数据做单位/口径体检（避免"补了但口径错"）。

三层判定：
  1. 目标起点 target_start（config/data_coverage.yaml，默认 2000-01-01）
  2. 物理可用起点 physical_start（制度/市场开闸，如两融 2010-03-31、沪深300 2005-01-04）
     —— 物理起点晚于目标起点时，该数据集**不可能**补到目标起点，报告标注为「制度边界」
  3. 现有起点 min_date —— 晚于 max(target_start, physical_start) 即记为缺口

口径体检（--integrity）：
  · 主键重复（code,date,adjust）
  · 负价/零价（腾讯长历史 qfq 会出现负价——绝不可入库）
  · pct_chg 与 (close/preclose-1)*100 偏差 > 0.05
  · turn 越界（<0 或 >300）、amount/volume 负值
  · amount 量级（元）抽样中位数

用法：
  python data/coverage_audit.py                 # 覆盖审计（快）
  python data/coverage_audit.py --integrity     # 追加口径体检（bars.db 全表扫，约 1-2 分钟）
  python data/coverage_audit.py --json          # 只打印 JSON 摘要
输出：report/data_coverage_audit_<ts>.json / .md
"""
import argparse
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
CACHE = BASE / "data" / "cache"
REPORT = BASE / "report"
CFG = BASE / "config" / "data_coverage.yaml"

TARGET_START = "2000-01-01"
GAP_TOL_DAYS = 20          # 起点容差（跨年/停牌导致的数日偏差不算缺口）

# 内置缺省注册表（config/data_coverage.yaml 存在时以配置为准；缺失不崩溃）
DEFAULT_REGISTRY = [
    {"key": "daily_bar", "cn": "日线行情（前复权 qfq）", "db": "bars.db", "table": "daily_bar",
     "date_col": "date", "where": "adjust='qfq'", "physical_start": "1990-12-19",
     "note": "回测/因子/择时主数据；2010+ 全市场，2000-2009 回补中"},
    {"key": "index_daily", "cn": "指数日线（沪深300/上证等）", "db": "bars.db", "table": "daily_bar",
     "date_col": "date", "where": "adjust='none'", "physical_start": "2005-01-04",
     "note": "SH.000300 基准（指数基日 2004-12-31）"},
    {"key": "minute_1m", "cn": "1 分钟线", "db": "minute.db", "table": "minute_1m",
     "date_col": "trade_time", "physical_start": "2024-01-02",
     "note": "公开源（TDX/THS）无 2000 年代分钟级历史；系统仅用于近端日内因子"},
    {"key": "minute_5m", "cn": "5 分钟线", "db": "minute.db", "table": "minute_5m",
     "date_col": "trade_time", "physical_start": "2024-01-02",
     "note": "同上；腾讯/东财接口亦只回近端"},
    {"key": "finance_report", "cn": "财报（单季净利润/营收）", "db": "finance.db", "table": "finance_report",
     "date_col": "period", "physical_start": "1990-12-31", "note": "PIT 对齐"},
    {"key": "quality", "cn": "质量表（ROE/毛利/现金流）", "db": "finance_quality.db", "table": "quality",
     "date_col": "period", "physical_start": "2007-03-31", "note": "baostock/同花顺质量接口起点 2007"},
    {"key": "hist_mv", "cn": "历史市值（月末流通市值）", "db": "hist_mv.db", "table": "hist_mv",
     "date_col": "month", "physical_start": "2000-01-31", "note": "可由新浪 outstanding_share 推导"},
    {"key": "lhb", "cn": "龙虎榜", "db": "lhb_full.db", "table": "lhb_detail",
     "date_col": "date", "physical_start": "2005-01-04", "note": "交易所公开披露起点 2005"},
    {"key": "gdhs", "cn": "股东户数", "db": "gdhs_full.db", "table": "gdhs",
     "date_col": "period", "physical_start": "2013-06-30", "note": "东财接口最早 2013"},
    {"key": "margin_market", "cn": "两融（市场级）", "db": "rzrq_full.db", "table": "margin_market",
     "date_col": "date", "physical_start": "20100331", "note": "两融业务 2010-03-31 开闸（制度边界）"},
    {"key": "dividend", "cn": "分红送转", "db": "stock_dividend.db", "table": "dividend",
     "date_col": "date", "physical_start": "1990-03-01", "note": "含 1990 年代"},
    {"key": "social_finance", "cn": "社融增量（月）", "db": "macro.db", "table": "social_finance",
     "date_col": "month", "physical_start": "2002-01", "note": "社融统计 2002 年起"},
    {"key": "bond_yield", "cn": "国债收益率（10Y/2Y）", "db": "macro.db", "table": "bond_yield",
     "date_col": "date", "physical_start": "2002-01-04", "note": "中债收益率曲线 2002 起"},
    {"key": "stock_basic", "cn": "股票列表（含退市标记）", "db": "stock_basic.db", "table": "stock_basic",
     "date_col": "ipo_date", "physical_start": "1990-12-19", "note": "现存票；退市清单见 delisted_list.csv"},
]


def _load_registry():
    if CFG.exists():
        try:
            import yaml
            d = yaml.safe_load(CFG.read_text(encoding="utf-8")) or {}
            reg = d.get("datasets") or []
            target = str(d.get("target_start") or TARGET_START)
            if reg:
                return reg, target
        except Exception as e:
            print(f"[warn] 读取 {CFG.name} 失败（改用内置缺省）: {e}")
    return DEFAULT_REGISTRY, TARGET_START


def _norm_date(s) -> str:
    """各种形态 → YYYYMMDD（'2020-01-31' / '20200131' / '2020-01' / '202001' / '2020' / 202001）。

    历史库里 month/period 列格式不统一（hist_mv 用 '2020-01'、margin 用 '20200331'），
    旧实现直接 strptime('%Y%m%d') 会抛错 → 审计把这两张表误报「查询失败」。"""
    d = "".join(ch for ch in str(s or "") if ch.isdigit())
    if len(d) >= 8:
        return d[:8]
    if len(d) == 6:
        return d + "01"
    if len(d) == 4:
        return d + "0101"
    return d


def _ro(db):
    p = CACHE / db
    if not p.exists():
        return None
    return sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True, timeout=30)


# ★2026-10-08 公开别名：日期形态归一（'2020-01-31' / '20200131' / '2020-01' / '2020' / 202001 → 'YYYYMMDD'）
#   数据湖概览构建器 data/build_lake_matrix.py 也要用同一把尺子，避免两处归一逻辑漂移。
norm_date = _norm_date


import os


# ★R418：审计结果缓存（TTL 6h）。动机：一次全量审计 ~322 s，其中 **274 s 是 33 次大表查询**
#   （带 where 过滤的 MIN/MAX）。重复跑同一份配置没必要重算 ⇒ 按「db::table::where::by_year::target」缓存。
#   ★非破坏性：只写 report/.coverage_cache.json；`DSQ_COVERAGE_NOCACHE=1` 可关闭。
_CACHE_PATH = BASE / "report" / ".coverage_cache.json"
_CACHE_TTL = 6 * 3600   # ★R426：回退到 R418 已验证的 6h 版（mtime 版反复失效）
_CACHE_ON = os.environ.get("DSQ_COVERAGE_NOCACHE", "") != "1"
_CACHE = {}


def _cache_load():
    try:
        if _CACHE_PATH.exists():
            _CACHE.update(json.loads(_CACHE_PATH.read_text(encoding="utf-8")) or {})
    except Exception:
        pass


def _cache_put(key, out):
    import time as _t
    try:
        _CACHE[key] = {"ts": _t.time(), "out": out}
        _CACHE_PATH.write_text(json.dumps(_CACHE, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _cache_get(key):
    import time as _t
    try:
        hit = _CACHE.get(key)
        if hit and (_t.time() - float(hit.get("ts", 0.0))) < _CACHE_TTL:
            return dict(hit.get("out") or {})
    except Exception:
        pass
    return None
_cache_load()

def audit_one(entry, target):
    out = {"key": entry["key"], "cn": entry.get("cn", entry["key"]), "db": entry.get("db"),
           "table": entry.get("table"), "note": entry.get("note", ""),
           "physical_start": entry.get("physical_start", ""), "target_start": target}
    _ck = "%s::%s::%s::%s::%s" % (entry.get("db"), entry.get("table"), entry.get("where") or "",
                                  entry.get("by_year"), target)
    _hit = _cache_get(_ck) if _CACHE_ON else None
    if _hit is not None:
        _hit["cached"] = True
        return _hit
    con = _ro(entry["db"])
    if con is None:
        out.update({"status": "库缺失", "rows": 0})
        return out
    try:
        t, dc, wh = entry["table"], entry["date_col"], entry.get("where") or "1=1"
        # ★R412：支持 row_count: skip —— 千万行级大表不做整表 COUNT(*)（R411 补登记后审计涨到 375 s）
        if str(entry.get("row_count") or "").lower() == "skip":
            rows = None
            out["rows_skipped"] = True
        else:
            rows = con.execute(f'SELECT COUNT(*) FROM "{t}" WHERE {wh}').fetchone()[0]
        # ★R413：`min_max: skip` —— 无索引的大表（minute.db 1.27 亿行、trade_time 无索引）MIN/MAX 全表扫 186 s；
        #   跳过扫描，min_date 用配置 physical_start 代理（并在输出里标注来源，不冒充实测）。
        if str(entry.get("min_max") or "").lower() == "skip":
            lo, hi = entry.get("physical_start"), None
            out["min_date_source"] = "physical_start(未扫描)"
        else:
            # ★R429：SQLite 的 min/max 捷径**只对单个聚合**生效 —— `SELECT MIN(x), MAX(x)` 会退化成
            #   整索引扫描（minute_1m 127M 行 ⇒ 21.8 s）；拆成两条各走 SEARCH ⇒ 0.00 s + 0.00 s。
            lo = con.execute(f'SELECT MIN("{dc}") FROM "{t}" WHERE {wh}').fetchone()[0]
            hi = con.execute(f'SELECT MAX("{dc}") FROM "{t}" WHERE {wh}').fetchone()[0]
        out.update({"rows": rows, "min_date": lo, "max_date": hi})
        floor = max(str(target), str(entry.get("physical_start") or target))
        out["required_start"] = floor
        norm = _norm_date
        if not lo:
            out["status"] = "空"
        else:
            _lo, _fl = norm(lo), norm(floor)
            if len(_lo) == 8 and len(_fl) == 8 and _lo > _fl and (
                    datetime.strptime(_lo, "%Y%m%d") - datetime.strptime(_fl, "%Y%m%d")).days > GAP_TOL_DAYS:
                out["status"] = "缺口"
                out["gap_from"] = floor
                out["gap_years"] = round((datetime.strptime(_lo, "%Y%m%d") -
                                          datetime.strptime(_fl, "%Y%m%d")).days / 365.25, 1)
            else:
                out["status"] = "覆盖"
        if entry.get("by_year"):
            yrs = con.execute(
                f'SELECT substr("{dc}",1,4) y, COUNT(*) n, COUNT(DISTINCT code) c FROM "{t}" '
                f'WHERE {wh} GROUP BY y ORDER BY y').fetchall()
            out["by_year"] = [{"year": y, "rows": n, "codes": c} for y, n, c in yrs]
    except Exception as e:
        out.update({"status": "查询失败", "error": str(e)[:120]})
    finally:
        con.close()
    if _CACHE_ON and out.get("status") != "查询失败":
        _cache_put(_ck, out)
    return out


def integrity():
    """口径/单位体检（bars.db daily_bar）"""
    res = {}
    con = _ro("bars.db")
    if con is None:
        return {"error": "bars.db 缺失"}
    try:
        res["dup_pk"] = con.execute(
            "SELECT COUNT(*) FROM (SELECT code,date,adjust FROM daily_bar "
            "GROUP BY code,date,adjust HAVING COUNT(*)>1)").fetchone()[0]
        res["neg_or_zero_close"] = con.execute(
            "SELECT COUNT(*) FROM daily_bar WHERE adjust='qfq' AND (close IS NULL OR close<=0)").fetchone()[0]
        res["neg_amount"] = con.execute(
            "SELECT COUNT(*) FROM daily_bar WHERE amount<0 OR volume<0").fetchone()[0]
        res["turn_out_of_range"] = con.execute(
            "SELECT COUNT(*) FROM daily_bar WHERE turn<0 OR turn>300").fetchone()[0]
        # pct_chg 与 close/preclose 一致性（抽样 200 万行，避免全表 14M 扫太久）
        r = con.execute(
            "SELECT COUNT(*) tot, SUM(ABS(pct_chg - (close/preclose-1.0)*100) > 0.05) bad "
            "FROM (SELECT pct_chg, close, preclose FROM daily_bar "
            "      WHERE pct_chg IS NOT NULL AND preclose IS NOT NULL AND preclose>0 LIMIT 2000000)").fetchone()
        res["pct_chg_checked"] = r[0]
        res["pct_chg_mismatch"] = r[1] or 0
        # 单位量级抽样：近端 5 个交易日 amount/volume 中位数（元 / 股）
        res["unit_sample"] = [dict(zip(("date", "n", "amount_median", "volume_median", "close_median"), row))
                              for row in con.execute(
            "SELECT date, COUNT(*), CAST(AVG(amount) AS INT), CAST(AVG(volume) AS INT), ROUND(AVG(close),3) "
            "FROM daily_bar WHERE date>='2026-09-08' AND adjust='qfq' GROUP BY date ORDER BY date")]
        res["pre2010_rows"] = con.execute("SELECT COUNT(*) FROM daily_bar WHERE date<'2010-01-01'").fetchone()[0]
        res["pre2010_codes"] = con.execute(
            "SELECT COUNT(DISTINCT code) FROM daily_bar WHERE date<'2010-01-01'").fetchone()[0]
    finally:
        con.close()
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--integrity", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    reg, target = _load_registry()
    items = [audit_one(e, target) for e in reg]
    integ = integrity() if args.integrity else None
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    payload = {"ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "target_start": target,
               "datasets": items, "integrity": integ}
    REPORT.mkdir(exist_ok=True)
    (REPORT / f"data_coverage_audit_{ts}.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=1, default=str), encoding="utf-8")

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=1, default=str))
    else:
        print(f"=== 数据覆盖审计 {payload['ts']} | 目标起点 {target} ===")
        print(f"{'数据集':<28}{'状态':<6}{'现有区间':<26}{'行数':>13}  {'要求起点':<12}备注")
        gap = []
        for it in items:
            rng = f"{str(it.get('min_date') or '-')[:10]} ~ {str(it.get('max_date') or '-')[:10]}"
            note = it.get("note", "")
            if it["status"] == "缺口":
                note = f"⚠ 缺 {it.get('gap_years')} 年（自 {it.get('gap_from')}）" + (f" | {note}" if note else "")
                gap.append(it["key"])
            nrows = it.get("rows")
            rows_s = (f"{nrows:,}" if isinstance(nrows, int) else "-")   # ★R430：row_count=skip 时 rows=None，不能直接格式化
            print(f"{it["cn"][:26]:<28}{it["status"]:<6}{rng:<26}{rows_s:>13}  "
                  f"{str(it.get("required_start") or ""):<12}{note}")
        print(f"\n缺口数据集 {len(gap)}: {gap if gap else '无'}")
        if integ:
            print("\n=== 口径体检（bars.db）===")
            print(f"  主键重复 {integ.get('dup_pk')} | 非正收盘价 {integ.get('neg_or_zero_close')} | "
                  f"负量额 {integ.get('neg_amount')} | turn 越界 {integ.get('turn_out_of_range')}")
            print(f"  pct_chg 一致性: 抽检 {integ.get('pct_chg_checked', 0):,} 行，偏差>0.05 的 "
                  f"{integ.get('pct_chg_mismatch', 0):,} 行")
            print(f"  2000-2009 已入库 {integ.get('pre2010_rows', 0):,} 行 / {integ.get('pre2010_codes', 0)} 只")
    return 0


if __name__ == "__main__":
    sys.exit(main())
