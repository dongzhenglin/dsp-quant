# -*- coding: utf-8 -*-
"""scripts/validate_bars_consistency.py  bars.db 历史全量一致性校验

检查项：
  1. 总量 / 代码数 / 日期范围 / 来源分布
  2. (code,date) 重复行
  3. OHLC 合理性：high>=max(o,c)、low<=min(o,c)、volume>=0、价格>0、关键字段无空
  4. 节假日/周末脏数据：落在周六周日的行（硬错误）
  5. 覆盖率：逐只 vs 全库交易日集合，列出缺口最大的 N 只
  6. 跨源日历抽查：用 a-stock-data skill 的官方交易日历（深交所）抽样月份，
     核对「非交易日是否有数据」「交易日是否全有」
输出：logs/bars_validate_<ts>.md（+ 控制台摘要）
"""
from __future__ import annotations
import os, sys, sqlite3, datetime as dt
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from data.ro_connect import connect_ro   # 只读连接统一入口（连接台账 C1）
CACHE = Path(os.environ.get("LWQUANT_CACHE_DIR") or (BASE / "data" / "cache"))
DB = CACHE / "bars.db"
LOGDIR = BASE / "logs"
LOGDIR.mkdir(parents=True, exist_ok=True)

out: list[str] = []
def p(s: str = ""):
    print(s)
    out.append(s)

def main() -> int:
    ts = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    p(f"# bars.db 一致性校验  {dt.datetime.now():%Y-%m-%d %H:%M:%S}")
    p(f"库文件：`{DB}`")
    if not DB.exists():
        p("\n**FAIL：bars.db 不存在**")
        return 2
    con = connect_ro(DB)
    c = con.cursor()

    # ---------- 1. 总量 ----------
    p("\n## 1. 总量与范围\n")
    rows = c.execute("select count(*) from daily_bar").fetchone()[0]
    codes = c.execute("select count(distinct code) from daily_bar").fetchone()[0]
    mn, mx = c.execute("select min(date), max(date) from daily_bar").fetchone()
    p("| 指标 | 值 |")
    p("|---|---|")
    p(f"| 总行数 | {rows:,} |")
    p(f"| 去重代码数 | {codes:,} |")
    p(f"| 日期范围 | {mn} ~ {mx} |")
    p(f"| adjust 分布 | {dict(c.execute('select adjust,count(*) from daily_bar group by adjust').fetchall())} |")
    p(f"| source 分布 | {dict(c.execute('select source,count(*) from daily_bar group by source').fetchall())} |")

    # ---------- 2. 重复 ----------
    p("\n## 2. 重复行 (code,date,adjust)\n")
    dup = c.execute("""select count(*) from (select code,date,adjust,count(*) n
                       from daily_bar group by code,date,adjust having n>1)""").fetchone()[0]
    p(f"- 重复键组数：**{dup}**" + ("  " if dup == 0 else "  "))

    # ---------- 3. OHLC 合理性 ----------
    p("\n## 3. OHLC / 字段合理性\n")
    checks = {
        "high < max(open,close)": "select count(*) from daily_bar where high is not null and high < max(open,close)",
        "low > min(open,close)": "select count(*) from daily_bar where low is not null and low > min(open,close)",
        "close <= 0": "select count(*) from daily_bar where close is not null and close <= 0",
        "volume < 0": "select count(*) from daily_bar where volume is not null and volume < 0",
        "close 为空": "select count(*) from daily_bar where close is null",
        "date 为空": "select count(*) from daily_bar where date is null or date=''",
    }
    bad_total = 0
    for name, sql in checks.items():
        try:
            n = c.execute(sql).fetchone()[0]
        except Exception as e:
            n = -1
            p(f"- {name}：*查询失败 {e}*")
            continue
        bad_total += max(n, 0)
        p(f"- {name}：**{n}**" + ("  " if n == 0 else "  "))
    p(f"- 汇总异常行：**{bad_total}**" + ("  " if bad_total == 0 else "  "))

    # ---------- 4. 周末脏数据 ----------
    p("\n## 4. 周末脏数据（硬错误）\n")
    wk = c.execute("""select count(*) from daily_bar
                      where cast(strftime('%w', date) as integer) in (0,6)""").fetchone()[0]
    p(f"- 落在周六/周日的行：**{wk}**" + ("  " if wk == 0 else "  （日历换算或复权源问题）"))

    # ---------- 5. 覆盖率 ----------
    p("\n## 5. 覆盖率（逐只 vs 全库交易日集合）\n")
    all_days = [r[0] for r in c.execute("select distinct date from daily_bar order by date").fetchall()]
    dayset = set(all_days)
    # ★R14：空库（或仅有表结构）时 all_days[0]/[-1] 会 IndexError → 明确报告"库是空的"而不是崩
    if not all_days:
        p("- 全库出现过的交易日数：**0**")
        p("\n!! 数据缺口：daily_bar 为空 → 第 5 节逐只覆盖率检查无输入，本轮不产出该节结论"
          "（5b/6 节继续，报告照常落盘）。")
    else:
        p(f"- 全库出现过的交易日数：**{len(all_days)}**（{all_days[0]} ~ {all_days[-1]}）")
    stat = c.execute("select code, count(*), min(date), max(date) from daily_bar group by code").fetchall()
    import bisect
    gaps = []
    for code, n, d0, d1 in stat:
        expect = bisect.bisect_right(all_days, d1) - bisect.bisect_left(all_days, d0)
        if expect > 0:
            gaps.append((expect - n, code, n, expect, d0, d1))
    gaps.sort(reverse=True)
    full = sum(1 for g in gaps if g[0] <= 0)
    if all_days:
        p(f"- 完全无缺口代码：**{full:,} / {len(gaps):,}**")
        p(f"- 有缺口代码：**{len(gaps)-full:,}**")
    if gaps and gaps[0][0] > 0:
        p("\n| 缺口行数 | 代码 | 实际 | 期望 | 区间 |")
        p("|---:|---|---:|---:|---|")
        for g in gaps[:20]:
            p(f"| {g[0]} | {g[1]} | {g[2]} | {g[3]} | {g[4]}~{g[5]} |")
    elif all_days:
        p("\n 无缺口（所有代码在其区间内行数与全库交易日数一致）")

    # ---------- 5b. 源纯度（一票一源）----------
    p("\n## 5b. 源纯度（一票一源  前复权基准不可混用）\n")
    mixed = c.execute("""select code, group_concat(distinct source) srcs, count(*) n
                         from daily_bar group by code having count(distinct source) > 1
                         order by n desc""").fetchall()
    if mixed:
        p(f"-  **发现 {len(mixed)} 只代码混用了多个数据源**（会产生虚假收益断层）：")
        p("\n| 代码 | 来源 | 行数 |")
        p("|---|---|---:|")
        for code, srcs, n in mixed[:20]:
            p(f"| {code} | {srcs} | {n} |")
    else:
        p("-  所有代码均为单一数据源（无混源）")

    # ---------- 6. 跨源日历抽查 ----------
    p("\n## 6. 跨源日历抽查（a-stock-data 官方交易日历）\n")
    try:
        from data import astock_skill as sk
        sk.load()
        months = [(2019,1),(2019,7),(2020,3),(2021,1),(2022,6),(2023,1),(2024,7),(2025,1),(2026,6)]
        misfit_open, miss_open = 0, 0
        sampled = 0
        for y, m in months:
            try:
                cal = sk.trading_calendar(y, m)
            except Exception as e:
                p(f"- {y}-{m:02d}: 取日历失败（{type(e).__name__}） 跳过")
                continue
            try:
                recs = cal.to_dict("records") if hasattr(cal, "to_dict") else list(cal)
            except Exception:
                recs = []
            open_days = [str(r.get("date")) for r in recs if r.get("is_open") in (True, "True", 1, "1")]
            if not open_days:
                continue
            sampled += 1
            cnt = c.execute("select count(*) from daily_bar where date like ?", (f"{y}-{m:02d}-%",)).fetchone()[0]
            bad = 0
            for r in recs:
                d = str(r.get("date"))
                isopen = r.get("is_open") in (True, "True", 1, "1")
                if (not isopen) and (d in dayset):
                    bad += 1
            miss = sum(1 for d in open_days if d not in dayset)
            misfit_open += bad
            miss_open += miss
            p(f"- {y}-{m:02d}: 官方开市 {len(open_days)} 天 | 本库当月行 {cnt:,} | 非交易日却有数据 {bad} | 开市日无数据 {miss}")
        if sampled:
            p(f"\n- 抽查 {sampled} 个月：**非交易日脏数据合计 {misfit_open}**、**开市日缺失合计 {miss_open}**"
              + ("  " if (misfit_open == 0 and miss_open == 0) else "  （缺市日多为停牌/退市/新股未上市，需结合个股区间看）"))
        else:
            p("-  未能取到任何月份的官方日历（skill 不可用） 跳过此项")
    except Exception as e:
        p(f"-  a-stock-data skill 不可用（{type(e).__name__}: {e}） 跳过跨源日历抽查")

    report = LOGDIR / f"bars_validate_{ts}.md"
    report.write_text("\n".join(out), encoding="utf-8")
    p(f"\n---\n报告已写入：`{report}`")
    return 0

if __name__ == "__main__":
    sys.exit(main())
