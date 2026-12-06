# -*- coding: utf-8 -*-
"""monitor/ladder.py — 涨停梯队与打板情绪结构（★2026-10-03 新增）

对应 go-stock 的「涨停梯队」标签页（`market_news_api.go:GetUplimitHot`）。
★**上游不可移植**：go-stock 取的是私有服务 `api.zizizaizai.com/v3/open/review/uplimit/hot`
（无文档、无授权）。本模块改用**本仓既有的合法本地数据**重算同一件事：

    数据源：`data/cache/limit_pool.db::pool_rows`
            （东财 push2ex 四池，官方口径：连板数 `lbc` / 封板资金 `fund` / 炸板次数 `zbc` /
              所属行业 `hybk` / 首末封板时间 `first_seal`/`last_seal`）
            生产者：`data/sync_astock_data.py --steps pools`（任务 LWQuant-AstockSync）

因此**不需要新增任何采集通道**，只是把已有数据组织成梯队视图 + 晋级/炸板指标。
这与本仓"写死引擎 + 数据裁决"的定位一致：所有指标都是**确定性重算**，不是主观判断。

★**数据边界（必读）**：`pool_rows` 实测 **20260827 ~ 20260930 共 22 个交易日**
（2026-10-03 实测 3,287 行：zt 1,300 / yzt 1,284 / zb 465 / dt 238）。
它属于「漏一天即永久缺口」的累积型资产：`LWQuant-AstockSync` 目前只回补 `--pool-days 2`，
停机数天即丢数。**晋级率需要至少两个相邻交易日**，早于数据起点的日期返回 `insufficient`。

口径定义（本模块自己算的，写清楚以便复核）：
  · 梯队在板数 = 涨停池内的 `lbc`（首板为 1），按 lbc 从高到低分组。
  · **晋级率(N→N+1)** = 今日 `lbc = N+1` 的家数 ÷ 昨日 `lbc = N` 的家数。
    昨日用 `yzt`（昨日涨停池，是"昨日涨停今日表现"的官方口径），若该日 yzt 缺失则回退用
    该日 `zt` 的 lbc 分布，并在 `promotion_source` 里注明用了哪个。
  · **炸板率** = `zb` 家数 ÷ (`zt` + `zb` 家数)。
  · **封板时段**：按 `first_seal`（HHMMSS 整数，实测形如 `140849` = 14:08:49）分桶。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
CST = timezone(timedelta(hours=8))

#: 封板时段分桶（HHMM 边界；09:25 后才有连续竞价，13:00 下午开盘，14:30 视为尾盘）
SEAL_BUCKETS = [("早盘竞价/开盘", 0, 1000), ("上午盘", 1000, 1130),
                ("午后", 1300, 1430), ("尾盘", 1430, 2400)]


def db_path() -> Path:
    try:
        from data.cache import CACHE_DIR
        return Path(CACHE_DIR) / "limit_pool.db"
    except Exception:
        return BASE / "data" / "cache" / "limit_pool.db"


def _con():
    p = db_path()
    if not p.exists():
        raise FileNotFoundError(f"涨停池库不存在：{p}（先跑 data/sync_astock_data.py --steps pools）")
    return sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True, timeout=15)


def _dates(con) -> list:
    return [r[0] for r in con.execute("SELECT DISTINCT date FROM pool_rows ORDER BY date")]


def coverage() -> dict:
    """数据覆盖（供接口与文档用；不猜、不补零）。"""
    con = _con()
    try:
        d = _dates(con)
        kinds = dict(con.execute("SELECT kind, COUNT(*) FROM pool_rows GROUP BY kind").fetchall())
        return {"ok": True, "db": str(db_path()), "n_rows": sum(kinds.values()),
                "kinds": kinds, "n_days": len(d),
                "first_date": d[0] if d else "", "last_date": d[-1] if d else ""}
    finally:
        con.close()


def _rows(con, date: str, kind: str) -> list:
    cur = con.execute(
        "SELECT code,name,pct,price,amount,lbc,fund,zbc,hybk,first_seal,last_seal FROM pool_rows "
        "WHERE date=? AND kind=?", (date, kind))
    cols = ("code", "name", "pct", "price", "amount", "lbc", "fund", "zbc", "hybk",
            "first_seal", "last_seal")
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def _hhmm(v) -> int:
    """`140849` / `'140849'` → 1408（用于时段分桶）；非法返回 -1。"""
    try:
        n = int(str(v).strip())
    except (TypeError, ValueError):
        return -1
    return n // 100 if n >= 10000 else n


def _bucket(hm: int) -> str:
    if hm < 0:
        return "未知"
    for name, lo, hi in SEAL_BUCKETS:
        if lo <= hm < hi:
            return name
    return "未知"


def ladder(date: str = None, top_detail: int = 5) -> dict:
    """算一天的梯队结构。`date` 缺省 = 库内最新交易日。"""
    con = _con()
    try:
        dates = _dates(con)
        if not dates:
            return {"ok": False, "error": "涨停池为空"}
        d = str(date or dates[-1]).replace("-", "")[:8]
        if d not in dates:
            return {"ok": False, "error": f"该日无数据：{d}",
                    "available": {"first": dates[0], "last": dates[-1], "n_days": len(dates)}}
        prev = dates[dates.index(d) - 1] if dates.index(d) > 0 else ""
        zt = _rows(con, d, "zt")
        zb = _rows(con, d, "zb")
        dt = _rows(con, d, "dt")
        prev_zt = _rows(con, prev, "zt") if prev else []
        today_yzt = _rows(con, d, "yzt")
    finally:
        con.close()

    # ── 梯队分组 ────────────────────────────────────────────
    tiers = {}
    for r in zt:
        tiers.setdefault(int(r["lbc"] or 1), []).append(r)
    tier_list = []
    for lbc in sorted(tiers, reverse=True):
        members = sorted(tiers[lbc], key=lambda x: -(x["amount"] or 0))
        tier_list.append({
            "lbc": lbc, "label": f"{lbc}板" if lbc > 1 else "首板", "count": len(members),
            "amount_sum": round(sum((m["amount"] or 0) for m in members), 2),
            "fund_sum": round(sum((m["fund"] or 0) for m in members), 2),
            "members": [{"code": m["code"], "name": m["name"], "pct": round(m["pct"] or 0, 2),
                         "amount": m["amount"], "fund": m["fund"], "hybk": m["hybk"],
                         "first_seal": m["first_seal"], "zbc": m["zbc"]}
                        for m in members[:top_detail]],
            "members_total": len(members)})

    # ── 晋级率：昨日 N 板 → 今日 (N+1) 板 ─────────────────────
    # ★口径修正（2026-10-03 实测踩到并纠正）：
    #   `yzt`（昨日涨停池）**不带连板数** —— 实测 20260930 的 yzt 共 57 行、`lbc` 全部为 0。
    #   若拿它当"昨日 N 板"的分母，会得到 lbc=0 一组、晋级率恒为 0（错误结论）。
    #   正解：用**前一日的 `zt`**（同日期的涨停池才带 lbc）作分母，并用 yzt 做交叉核对：
    #   实测 yzt(20260930) 与 zt(20260929) 交集 56/57（1 只差异，上游两池本身不完全一致），
    #   差异如实报出 `yzt_crosscheck`，不掩盖。
    base = prev_zt
    source = "前一日 zt（唯一带 lbc 的口径；上游 yzt 池 lbc 恒为 0，不可用）" if prev_zt else "无前一日数据"
    prev_by_lbc = {}
    for r in base:
        prev_by_lbc.setdefault(int(r["lbc"] or 1), set()).add(r["code"])
    today_by_lbc = {k: {m["code"] for m in v} for k, v in tiers.items()}
    promo = []
    for n in sorted(prev_by_lbc, reverse=True):
        denom = len(prev_by_lbc[n])
        succ = len(prev_by_lbc[n] & today_by_lbc.get(n + 1, set()))
        promo.append({"from_lbc": n, "to_lbc": n + 1, "prev_count": denom, "success": succ,
                      "rate": round(succ / denom, 4) if denom else None})
    prev_codes = {r["code"] for r in base}
    today_codes = {m["code"] for m in zt}
    overall_succ = len(prev_codes & today_codes)
    yzt_codes = {r["code"] for r in today_yzt}
    promotion = {"prev_date": prev, "source": source, "items": promo,
                 "overall": {"prev_count": len(prev_codes), "still_limit_up": overall_succ,
                             "rate": round(overall_succ / len(prev_codes), 4) if prev_codes else None},
                 "yzt_crosscheck": {"yzt_today_count": len(yzt_codes), "prev_zt_count": len(prev_codes),
                                    "intersection": len(yzt_codes & prev_codes),
                                    "diff_only_yzt": sorted(yzt_codes - prev_codes)[:5],
                                    "diff_only_prev_zt": sorted(prev_codes - yzt_codes)[:5],
                                    "note": "上游『昨日涨停池』与前一日『涨停池』本就不完全一致，差异如实列出"}}

    # ── 炸板率 / 封板时段 / 行业 ──────────────────────────────
    n_zt, n_zb = len(zt), len(zb)
    break_rate = round(n_zb / (n_zt + n_zb), 4) if (n_zt + n_zb) else None
    buckets = {}
    for r in zt:
        buckets[_bucket(_hhmm(r["first_seal"]))] = buckets.get(_bucket(_hhmm(r["first_seal"])), 0) + 1
    ind = {}
    for r in zt:
        ind[r["hybk"] or "未知"] = ind.get(r["hybk"] or "未知", 0) + 1
    top_ind = sorted(ind.items(), key=lambda x: -x[1])[:8]

    max_lbc = max(tiers) if tiers else 0
    leaders = sorted(tiers.get(max_lbc, []), key=lambda x: -(x["amount"] or 0))[:5]

    return {
        "ok": True, "date": d, "prev_date": prev,
        "coverage": {"first_date": dates[0], "last_date": dates[-1], "n_days": len(dates)},
        "kpi": {"zt": n_zt, "zb": n_zb, "dt": len(dt), "break_rate": break_rate,
                "max_lbc": max_lbc, "n_tiers": len(tiers),
                "zt_amount": round(sum((r["amount"] or 0) for r in zt), 2),
                "avg_turn": None},
        "tiers": tier_list,
        "promotion": promotion,
        "today_yzt_count": len(today_yzt),
        "seal_buckets": [{"bucket": k, "count": v} for k, v in
                         sorted(buckets.items(), key=lambda x: -x[1])],
        "top_industry": [{"industry": k, "count": v} for k, v in top_ind],
        "leaders": [{"code": m["code"], "name": m["name"], "lbc": m["lbc"],
                     "hybk": m["hybk"], "amount": m["amount"]} for m in leaders],
        "notes": [
            "指标全部由本地 limit_pool.db（东财 push2ex 四池）确定性重算，非上游现成结论。",
            f"晋级率口径：今日 lbc=N+1 家数 ÷ 前一日（{source}）lbc=N 家数；"
            "★上游『昨日涨停池』(yzt) 不带 lbc，不能当分母（实测其 lbc 恒为 0），差异见 yzt_crosscheck。",
            "炸板率 = 炸板家数 ÷ (涨停家数 + 炸板家数)。",
        ],
    }


def main(argv: list = None) -> int:
    import argparse
    import sys
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="涨停梯队与打板情绪结构（本地重算）")
    ap.add_argument("--date", help="交易日 YYYYMMDD 或 YYYY-MM-DD（缺省=最新）")
    ap.add_argument("--coverage", action="store_true", help="只看数据覆盖")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    if a.coverage:
        print(json.dumps(coverage(), ensure_ascii=False, indent=1))
        return 0
    r = ladder(a.date)
    if a.json:
        print(json.dumps(r, ensure_ascii=False, indent=1))
        return 0 if r.get("ok") else 1
    if not r.get("ok"):
        print("失败:", r.get("error"), r.get("available") or "")
        return 1
    k, p = r["kpi"], r["promotion"]
    print(f"{r['date']}（上一交易日 {r['prev_date']}）｜数据覆盖 {r['coverage']['first_date']}"
          f"~{r['coverage']['last_date']} 共 {r['coverage']['n_days']} 日")
    print(f"涨停 {k['zt']} ｜ 炸板 {k['zb']}（炸板率 {k['break_rate']}）｜ 跌停 {k['dt']} "
          f"｜ 最高 {k['max_lbc']} 板 ｜ 梯队 {k['n_tiers']} 层")
    for t in r["tiers"]:
        head = "、".join(f"{m['name']}({m['code']})" for m in t["members"][:3])
        print(f"  {t['label']:<4} {t['count']:>3} 家  封板资金合计 {t['fund_sum'] / 1e8:>6.2f} 亿   {head}")
    print(f"晋级率（{p['source']}）：", end="")
    print("  ".join(f"{i['from_lbc']}→{i['to_lbc']}板 {i['success']}/{i['prev_count']}"
                    f"={i['rate']}" for i in p["items"]) or "无")
    print(f"全体昨涨停今日仍涨停：{p['overall']['still_limit_up']}/{p['overall']['prev_count']}"
          f" = {p['overall']['rate']}")
    print("封板时段:", "  ".join(f"{b['bucket']}={b['count']}" for b in r["seal_buckets"]))
    print("行业分布:", "  ".join(f"{i['industry']}={i['count']}" for i in r["top_industry"][:6]))
    print("龙头:", "  ".join(f"{l['name']}({l['lbc']}板)" for l in r["leaders"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
