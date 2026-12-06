# -*- coding: utf-8 -*-
"""data/fetch_events_akshare.py  事件类数据库批量补齐（AkShare 免费批量接口  2026-09-12 新增）

背景：审计清单（data/audit_data_assets.py PRIMARY_DBS）里的 lhb_full / rzrq_full / gdhs_full
      在本机全缺，且仓库原本没有这三类的取数脚本（事件数据原路线依赖 baostock，已被风控拉黑）。
      akshare 有**批量**接口  无需 token、按区间/按报告期一次拿全市场。

覆盖与落库（表结构对齐既有消费方）：
  龙虎榜   lhb_full.db  表 lhb_detail      stock_lhb_detail_em(start_date, end_date)   按区间批量
           （消费方 data/build_unified_db.py 只要求有 date 列）
  股东户数 gdhs_full.db 表 gdhs            stock_zh_a_gdhs(symbol=报告期 YYYYMMDD)      按报告期批量
           （消费方 data/sector_research.py 读 code / chg_pct / ann_date）
  两融     rzrq_full.db 表 margin_market   stock_margin_sse(start_date, end_date)       按区间批量（市场级）
            逐票两融明细需按交易日逐日拉（stock_margin_detail_sse(date)，4055 个交易日） 另行安排

幂等：三表均带主键，重复运行按主键覆盖；失败重试 3 次。
用法：
  python data/fetch_events_akshare.py --which lhb  --since 2010-01-01
  python data/fetch_events_akshare.py --which gdhs --since 2019-06-30
  python data/fetch_events_akshare.py --which rzrq --since 2010-01-01
  python data/fetch_events_akshare.py --all
"""
import argparse, os, sqlite3, sys, time, warnings
from datetime import datetime, timedelta
from pathlib import Path

warnings.filterwarnings("ignore")
for k in ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"]:
    os.environ.pop(k, None)
BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
CACHE = BASE / "data" / "cache"

import requests
from contextlib import contextmanager


@contextmanager
def _no_proxy():
    saved = {k: os.environ.get(k) for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")}
    for k in saved:
        os.environ.pop(k, None)
    try:
        yield
    finally:
        for k, v in saved.items():
            if v is not None:
                os.environ[k] = v


def _retry(fn, n=3, wait=3.0):
    last = None
    for i in range(n):
        try:
            with _no_proxy():
                return fn()
        except Exception as e:
            last = e
            time.sleep(wait * (i + 1))
    raise last


def _cols(df):
    return {str(c): c for c in df.columns}


def _pick(cols, *keys, default=None):
    for k in keys:
        for name, real in cols.items():
            if k in name:
                return real
    return default


# ---------------- 龙虎榜 ----------------
LHB_DDL = """CREATE TABLE IF NOT EXISTS lhb_detail (
    date TEXT NOT NULL, code TEXT NOT NULL, name TEXT,
    close REAL, pct_chg REAL, turnover_ratio REAL, lhb_amount REAL,
    buy_amount REAL, sell_amount REAL, net_buy REAL, reason TEXT, interp TEXT,
    source TEXT, updated_at TEXT, PRIMARY KEY (date, code))"""


def fetch_lhb(since: str, chunk_days: int = 120):
    import akshare as ak
    con = sqlite3.connect(str(CACHE / "lhb_full.db"), timeout=60)
    con.execute(LHB_DDL); con.commit()
    end_all = datetime.now().strftime("%Y-%m-%d")
    cur = datetime.strptime(since, "%Y-%m-%d")
    total = 0
    while cur <= datetime.strptime(end_all, "%Y-%m-%d"):
        nxt = min(cur + timedelta(days=chunk_days), datetime.strptime(end_all, "%Y-%m-%d"))
        s, e = cur.strftime("%Y%m%d"), nxt.strftime("%Y%m%d")
        had = con.execute("SELECT COUNT(*) FROM lhb_detail WHERE date BETWEEN ? AND ?",
                          (cur.strftime("%Y-%m-%d"), nxt.strftime("%Y-%m-%d"))).fetchone()[0]
        # ★2026-10-01 修复：原按「段内是否已有行」跳过 → **段尾新缺口永远补不上**
        #   （实测：--since 2026-09-01 时段内已有 535 行被判定"已覆盖"，于是 09-12~09-30 从未拉取，
        #    lhb_full.db 的最大日一直停在 2026-09-11）。与 fetch_rzrq 的 2026-09-14 修复保持同一口径：
        #   段内最新日 ≥ 段尾-10 天才算完成；末段（进行中）恒刷新至今。INSERT OR REPLACE 幂等。
        last = con.execute("SELECT MAX(date) FROM lhb_detail WHERE date BETWEEN ? AND ?",
                           (cur.strftime("%Y-%m-%d"), nxt.strftime("%Y-%m-%d"))).fetchone()[0]
        fresh_cut = (nxt - timedelta(days=10)).strftime("%Y-%m-%d")
        if last and nxt < datetime.strptime(end_all, "%Y-%m-%d") and last >= fresh_cut:
            print("  [skip] %s~%s 已到 %s（存量 %d 行）" % (s, e, last, had), flush=True)
        else:
            df = _retry(lambda: ak.stock_lhb_detail_em(start_date=s, end_date=e))
            if df is not None and not df.empty:
                c = _cols(df)
                rows = []
                now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                for _, r in df.iterrows():
                    day = str(r[_pick(c, "上榜日", default=list(c)[0])])[:10]
                    code = str(r[_pick(c, "代码")]).split(".")[0].zfill(6)
                    rows.append((
                        day, code, str(r[_pick(c, "名称")]),
                        _f(r.get(_pick(c, "收盘价"))), _f(r.get(_pick(c, "涨跌幅"))),
                        _f(r.get(_pick(c, "换手率"))), _f(r.get(_pick(c, "龙虎榜成交额"))),
                        _f(r.get(_pick(c, "龙虎榜买入额"))), _f(r.get(_pick(c, "龙虎榜卖出额"))),
                        _f(r.get(_pick(c, "龙虎榜净买额"))),
                        str(r.get(_pick(c, "上榜原因"), ""))[:200], str(r.get(_pick(c, "解读"), ""))[:200],
                        "akshare", now))
                con.executemany("INSERT OR REPLACE INTO lhb_detail VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
                con.commit(); total += len(rows)
                print("  [ok]   %s~%s -> %d 行（累计 %d）" % (s, e, len(rows), total), flush=True)
            else:
                print("  [empty] %s~%s" % (s, e), flush=True)
        cur = nxt + timedelta(days=1)
    n = con.execute("SELECT COUNT(*) FROM lhb_detail").fetchone()[0]
    rng = con.execute("SELECT MIN(date), MAX(date) FROM lhb_detail").fetchone()
    con.close()
    print("龙虎榜 lhb_full.db: %d 行 %s ~ %s" % (n, rng[0], rng[1]))


def _f(x):
    try:
        v = float(x)
        return v if v == v else None
    except Exception:
        return None


# ---------------- 股东户数 ----------------
GDHS_DDL = """CREATE TABLE IF NOT EXISTS gdhs (
    code TEXT NOT NULL, period TEXT NOT NULL, name TEXT, ann_date TEXT,
    holder_num REAL, holder_num_prev REAL, holder_chg REAL, holder_chg_pct REAL,
    chg_pct REAL, avg_hold_mv REAL, avg_hold_num REAL, total_mv REAL,
    source TEXT, updated_at TEXT, PRIMARY KEY (code, period))"""


def fetch_gdhs(since: str, recent: int = 2):
    """股东户数按期批量入库。

    ★R356 修掉「部分期次永远补不齐」：原实现 `if had: skip` —— 只要该期有**任何**行就永久跳过。
      2026-09-30 期库里只有 **2 行**（9 月底零星披露），于是每天跑都 skip；而上游实测
      `ak.stock_zh_a_gdhs(symbol="20260930")` 已有 **710 行** ⇒ 数据永远停在 2 行。
      现改为：**最近 `recent` 个报告期每次都重拉**（INSERT OR REPLACE 幂等，季报披露期内
      行数会逐日增长）；更早的期次才按「已有就跳过」。`recent=0` = 全历史都重拉。
    """
    import akshare as ak
    con = sqlite3.connect(str(CACHE / "gdhs_full.db"), timeout=60)
    con.execute(GDHS_DDL); con.commit()
    # 报告期 = 标准季度末（0331/0630/0930/1231）。实测 akshare 股东户数可回溯至 2013-06-30，
    # 更早报告期返回空  记录为 [empty] 跳过（不写假数据）。
    today = datetime.now()
    quarters = []
    for y in range(int(since[:4]), today.year + 1):
        for md in ("0331", "0630", "0930", "1231"):
            ym = "%d%s" % (y, md)
            iso = "%s-%s-%s" % (ym[:4], ym[4:6], ym[6:])
            if since <= iso <= today.strftime("%Y-%m-%d"):
                quarters.append(ym)
    quarters.sort()
    recent_set = set(quarters[-recent:]) if recent and recent > 0 else set(quarters)
    total = 0
    for ym in quarters:
        had = con.execute("SELECT COUNT(*) FROM gdhs WHERE period=?", (ym,)).fetchone()[0]
        if had and ym not in recent_set:
            print("  [skip] %s 已有 %d 行" % (ym, had), flush=True)
            continue
        if had:
            print("  [refresh] %s 已有 %d 行，仍在披露期 ⇒ 重拉增量" % (ym, had), flush=True)
        try:
            df = _retry(lambda: ak.stock_zh_a_gdhs(symbol=ym), n=2, wait=2.0)
        except Exception as ex:
            print("  [fail] %s %s" % (ym, str(ex)[:60]), flush=True)
            df = None
        if df is not None and not df.empty:
            c = _cols(df)
            rows = []
            now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            for _, r in df.iterrows():
                code = str(r[_pick(c, "代码")]).split(".")[0].zfill(6)
                ad = r.get(_pick(c, "公告日", "本次公告日"))
                rows.append((code, ym, str(r.get(_pick(c, "名称"), "")),
                             str(ad)[:10] if ad is not None else "",
                             _f(r.get(_pick(c, "股东户数-本次"))), _f(r.get(_pick(c, "股东户数-上次"))),
                             _f(r.get(_pick(c, "股东户数-增减"))), _f(r.get(_pick(c, "股东户数-增减比例"))),
                             _f(r.get(_pick(c, "涨跌幅"))), _f(r.get(_pick(c, "户均持股市值"))),
                             _f(r.get(_pick(c, "户均持股数量"))), _f(r.get(_pick(c, "总市值"))),
                             "akshare", now))
            con.executemany("INSERT OR REPLACE INTO gdhs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
            con.commit(); total += len(rows)
            print("  [ok]   %s -> %d 行" % (ym, len(rows)), flush=True)
        elif df is not None:
            print("  [empty] %s" % ym, flush=True)
    n = con.execute("SELECT COUNT(*) FROM gdhs").fetchone()[0]
    rng = con.execute("SELECT MIN(period), MAX(period) FROM gdhs").fetchone()
    con.close()
    print("股东户数 gdhs_full.db: %d 行 %s ~ %s" % (n, rng[0], rng[1]))


# ---------------- 两融（市场级） ----------------
RZRQ_DDL = """CREATE TABLE IF NOT EXISTS margin_market (
    date TEXT NOT NULL, market TEXT NOT NULL, fin_balance REAL, fin_buy REAL,
    short_volume REAL, short_amount REAL, short_sell_volume REAL,
    total_balance REAL, source TEXT, updated_at TEXT, PRIMARY KEY (date, market))"""


def fetch_rzrq(since: str):
    import akshare as ak
    con = sqlite3.connect(str(CACHE / "rzrq_full.db"), timeout=60)
    con.execute(RZRQ_DDL); con.commit()
    # 单次最多回 2000 行（约 8 年） 按 3 年分段，避免静默截断
    end_all = datetime.now()
    cur = datetime.strptime(since, "%Y-%m-%d")
    while cur <= end_all:
        nxt = min(cur + timedelta(days=365 * 3), end_all)
        s, e = cur.strftime("%Y%m%d"), nxt.strftime("%Y%m%d")
        seg_lo, seg_hi = cur.strftime("%Y-%m-%d"), nxt.strftime("%Y-%m-%d")
        # ★2026-09-14 修复：原按“段内是否已有行”跳过 → 段尾新缺口永远补不上；
        #   改为“段内最新日 ≤10 天前”判未完成并重取（INSERT OR REPLACE 幂等）。
        last = con.execute("SELECT MAX(date) FROM margin_market WHERE market='SSE' AND date BETWEEN ? AND ?",
                           (seg_lo, seg_hi)).fetchone()[0]
        fresh_cut = (nxt - timedelta(days=10)).strftime("%Y-%m-%d")
        if last and nxt < end_all and last >= fresh_cut:   # 末段（进行中）恒刷新至今
            print("  [skip] %s~%s 已到 %s" % (s, e, last), flush=True)
        else:
            # ★2026-09-14：上游空响应会让 akshare 内部 rename 抛 ValueError（原实现直接中断整批）
            #   → 单段失败只告警跳过，不中断其余段。
            try:
                df = _retry(lambda: ak.stock_margin_sse(start_date=s, end_date=e))
            except Exception as ex:                            # noqa: BLE001
                print("  [warn] SSE %s~%s 取数失败：%s" % (s, e, str(ex)[:70]), flush=True)
                cur = nxt + timedelta(days=1)
                continue
            now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            if df is not None and not df.empty:
                try:
                    c = _cols(df)
                    rows = []
                    for _, r in df.iterrows():
                        rows.append((str(r[_pick(c, "信用交易日期", default=list(c)[0])])[:10], "SSE",
                                     _f(r.get(_pick(c, "融资余额"))), _f(r.get(_pick(c, "融资买入额"))),
                                     _f(r.get(_pick(c, "融券余量"))), _f(r.get(_pick(c, "融券余量金额"))),
                                     _f(r.get(_pick(c, "融券卖出量"))), _f(r.get(_pick(c, "融资融券余额"))),
                                     "akshare", now))
                    con.executemany("INSERT OR REPLACE INTO margin_market VALUES (?,?,?,?,?,?,?,?,?,?)", rows)
                    con.commit()
                    print("  [ok] SSE %s~%s -> %d 行" % (s, e, len(rows)), flush=True)
                except Exception as ex:                        # noqa: BLE001
                    print("  [warn] SSE %s~%s 解析失败：%s" % (s, e, str(ex)[:70]), flush=True)
        cur = nxt + timedelta(days=1)
    n = con.execute("SELECT COUNT(*) FROM margin_market").fetchone()[0]
    rng = con.execute("SELECT MIN(date), MAX(date) FROM margin_market").fetchone()
    con.close()
    print("两融(市场级) rzrq_full.db: %d 行 %s ~ %s" % (n, rng[0], rng[1]))

def _recent_periods(n: int = 4):
    """最近 n 个**已结束**的报告期（YYYYMMDD，季度末），从上一季度末往回推。

    今日 2026-10-01 → ['20260930', '20260630', '20260331', '20251231']
    """
    today = datetime.now()
    out = []
    y, q = today.year, (today.month - 1) // 3 + 1        # 当前季度（1-4）
    for _ in range(n + 4):
        q -= 1
        if q <= 0:
            q = 4
            y -= 1
        month = q * 3
        last_day = (datetime(y, month, 1) + timedelta(days=32)).replace(day=1) - timedelta(days=1)
        if last_day >= today:
            continue
        out.append(last_day.strftime("%Y%m%d"))
        if len(out) >= n:
            break
    return out


def fetch_dividend(periods: int = 4):
    """★2026-10-01 新增（B 修复）：分红送转日更。

    背景：`stock_dividend.db` 是 quant_data 迁移快照，**项目里从来没有写它的脚本**
    （provenance 原先声称由本文件维护，是错的），所以它一直停在 2026-09-21。

    口径与安全边界：
      · 源：akshare `stock_fhps_em(date=报告期)`（东财分红送配），含「除权除息日」。
      · 映射：date=除权除息日；cash_per_share=现金分红比例/10（每10股→每股）；
              bonus_share=送转总比例/10；rights_share/rights_price 写 NULL（该源不含配股，
              写 0 会假装"没有配股"，故留空）。
      · **只增不改**：已存在 (code, date) 的行一律跳过，绝不覆盖迁移快照里的 TDX 行——
        div_yield 因子直接吃这张表，宁可少补也不能把已有口径改坏。
    """
    import akshare as ak
    con = sqlite3.connect(str(CACHE / "stock_dividend.db"), timeout=60)
    con.execute("""CREATE TABLE IF NOT EXISTS dividend_cash(
        code TEXT, date TEXT, cash_per_share REAL, bonus_share REAL,
        rights_share REAL, rights_price REAL)""")
    con.commit()
    today_str = datetime.now().strftime("%Y-%m-%d")
    # 只保留「已实施」：除权除息日在**未来**的行是公告预告，留着会让「近 12 个月分红」这类
    # 因子在 as-of 日期上产生前视（2026-10-01 实测首次运行落入 75 行未来日）→ 每次运行先清掉。
    purged = con.execute("DELETE FROM dividend_cash WHERE date > ?", (today_str,)).rowcount
    con.commit()
    if purged:
        print("  [purge] 清除未来除权除息日 %d 行（本表口径＝已实施记录，防前视）" % purged, flush=True)
    added = skipped = 0
    for period in _recent_periods(periods):
        try:
            df = _retry(lambda: ak.stock_fhps_em(date=period))
        except Exception as ex:                              # noqa: BLE001
            print("  [warn] 分红 %s 取数失败：%s" % (period, str(ex)[:70]), flush=True)
            continue
        if df is None or df.empty:
            print("  [empty] 分红 %s" % period, flush=True)
            continue
        c = _cols(df)
        c_code = _pick(c, "代码")
        c_ex = _pick(c, "除权除息日")
        c_cash = _pick(c, "现金分红-现金分红比例", "现金分红比例")
        c_bonus = _pick(c, "送转股份-送转总比例", "送转总比例")
        if not (c_code and c_ex):
            print("  [warn] 分红 %s 列名不匹配：%s" % (period, list(c)[:8]), flush=True)
            continue
        for _, r in df.iterrows():
            ex = str(r.get(c_ex) or "")[:10]
            if len(ex) != 10 or ex.startswith("NaT") or ex.startswith("nan"):
                continue                                     # 未实施/未定除权除息日
            if ex > today_str:
                continue                                     # 公告预告，未到除权除息日（防前视）
            cash = _f(r.get(c_cash)) if c_cash else None
            bonus = _f(r.get(c_bonus)) if c_bonus else None
            if not cash and not bonus:
                continue
            code = str(r.get(c_code)).split(".")[0].zfill(6)
            if con.execute("SELECT 1 FROM dividend_cash WHERE code=? AND date=?",
                           (code, ex)).fetchone():
                skipped += 1
                continue
            con.execute("INSERT INTO dividend_cash (code,date,cash_per_share,bonus_share,"
                        "rights_share,rights_price) VALUES (?,?,?,?,?,?)",
                        (code, ex, (cash or 0) / 10.0, (bonus or 0) / 10.0, None, None))
            added += 1
        con.commit()
        print("  [ok]   分红报告期 %s -> 新增 %d（累计新增 %d）" % (period, added, added), flush=True)
    n = con.execute("SELECT COUNT(*) FROM dividend_cash").fetchone()[0]
    rng = con.execute("SELECT MIN(date), MAX(date) FROM dividend_cash").fetchone()
    con.close()
    print("分红送转 stock_dividend.db::dividend_cash: %d 行 %s ~ %s（本次新增 %d，已存在跳过 %d）"
          % (n, rng[0], rng[1], added, skipped))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--which", choices=("lhb", "gdhs", "rzrq", "dividend", "all"), default="all")
    ap.add_argument("--since", default="2010-01-01")
    ap.add_argument("--gdhs-since", default="2019-06-30")
    args = ap.parse_args()
    if args.which in ("lhb", "all"):
        print("== 龙虎榜 ==", flush=True); fetch_lhb(args.since)
    if args.which in ("gdhs", "all"):
        print("== 股东户数 ==", flush=True); fetch_gdhs(args.gdhs_since)
    if args.which in ("rzrq", "all"):
        print("== 两融(市场级) ==", flush=True); fetch_rzrq(args.since)
    if args.which in ("dividend", "all"):
        print("== 分红送转 ==", flush=True); fetch_dividend()
    return 0


if __name__ == "__main__":
    sys.exit(main())
