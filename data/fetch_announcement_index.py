# -*- coding: utf-8 -*-
r"""data/fetch_announcement_index.py — 巨潮公告索引落库（补 DSHQuant 缺口，★2026-10-04 新增）

背景（为什么这是个**真**缺口，而且旧边界写错了）
----------------------------------------------
`D:\DEEPSEEK\数据源软件\config\dshquant_map.yaml` 的 announcement 域原文：

    ★缺口 domain（本机零本地资产、零写入脚本、零后端路由）… 只有**实时通道** …
    ★上游不提供整体历史回补（data_coverage.yaml::live_api 已声明边界），故本地无法自建。

★2026-10-04 实测**证伪「无法自建」**：巨潮 `hisAnnouncement/query` 支持**按日期区间分页回查**，
经 cnequity 的 `adapters.cninfo.announcements.fetch_announcement_index_range` 实测：

    2024-01-02 ~ 2024-01-03 → **2,942 行**（12.6s）
    2018-05-02 ~ 2018-05-03 → **2,314 行**（8.6s）
    2012-03-01 ~ 2012-03-02 → **1,141 行**（6.1s）

⇒ 公告索引**可回补历史**（回补不是"能不能"的问题，只是"要跑多久"的问题）。
本脚本即该能力的落库端，补齐了 DSHQuant 此前**完全没有**的公告长历史资产。

口径与陷阱（都在 cnequity 侧处理好了，这里只记录，别自己再实现一遍）
------------------------------------------------------------------
· **strict PIT**：本表是 cnequity 52 个数据集里唯一 `pit_quality="strict"` 的表，
  带 `source_published_at` / `available_at`（UTC）⇒ 事件研究可直接用「当时可观测」口径，
  不必自己猜披露时点。
· 上游单次最多 **100 页（3000 行）**，第 101 页会**静默重放第 1 页**而 totalpages 仍报真实值
  （cnequity 已按市场板块 + 子板块分桶并对账 bucket identities）⇒ 必须**按天切片**调用，
  不要图省事一次拉一个月（那会踩到分页上限）。
· `column` 参数**不是分区**（szse/sse/bj 返回同样的全市场结果）。
· 公告日 ≠ 交易日：周末/节假日也有披露（cnequity 该数据集 `session_scope="calendar"`）
  ⇒ 切片按**日历日**走，不按交易日。

产出
----
`data/cache/announcement.db::announcement_index`
    PK `announcement_id`（巨潮公告 ID，天然唯一 ⇒ 幂等靠 INSERT OR REPLACE）
    列：announcement_id, code, symbol, ann_date, title, category, url, pdf_url,
        source_published_at, available_at, source, updated_at
    `code` = 6 位代码（由 symbol 去后缀），与 DSHQuant 其余表 join 时**仍需**注意
    `bars.db` 用带后缀写法（见 AGENTS.md「代码写法」条），跨库取数请先做 code_variants。

用法
----
    python data/fetch_announcement_index.py                 # 增量（默认）：补库内最新日之后的日历日，
                                                            #           自动窗口最多 10 天（--max-days 可调）
    python data/fetch_announcement_index.py --full          # 历史回补（缺省 2012-01-01 起；★耗时长，请后台跑）
    python data/fetch_announcement_index.py --start 2026-01-01 --end 2026-09-30
                                                            # 显式区间：**不受 --max-days 截断**
    python data/fetch_announcement_index.py --stats         # 按年行数 / 区间 / PIT 覆盖（写文档用）
    python data/fetch_announcement_index.py --dry-run       # 只取不落库

★为什么有 --max-days 这道保险丝：「数据源软件」的一键更新会把本脚本当 writer 调（**不带参数**，
  且该框架单脚本超时 `writer_timeout_seconds=900s`）。若空表时默认走 2012 起全历史，
  一次一键更新会被本脚本卡死并超时 ⇒ 自动窗口一律收口到 10 天，长回补必须显式要。
"""
from __future__ import annotations

import argparse
import datetime as dt
import sqlite3
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from data import cnequity_source as CS                                       # noqa: E402

DB_DEFAULT = "data/cache/announcement.db"
FULL_START_DEFAULT = "2012-01-01"

_DDL = """
CREATE TABLE IF NOT EXISTS announcement_index (
    announcement_id      TEXT PRIMARY KEY,   -- 巨潮公告 ID（幂等键）
    code                 TEXT,               -- 6 位股票代码
    symbol               TEXT,               -- 带交易所后缀，如 600519.SH
    ann_date             TEXT,               -- YYYY-MM-DD（公告日，可非交易日）
    title                TEXT,
    category             TEXT,               -- 巨潮分类码（'||' 分隔多个）
    url                  TEXT,               -- 巨潮相对路径
    pdf_url              TEXT,               -- 绝对 PDF 地址（static.cninfo.com.cn）
    source_published_at  TEXT,               -- UTC，严格 PIT 用
    available_at         TEXT,               -- UTC，严格 PIT 用
    source               TEXT,
    updated_at           TEXT
);
CREATE INDEX IF NOT EXISTS idx_ann_date ON announcement_index (ann_date);
CREATE INDEX IF NOT EXISTS idx_ann_code ON announcement_index (code, ann_date);
"""

_COLS = ["announcement_id", "code", "symbol", "ann_date", "title", "category", "url",
         "pdf_url", "source_published_at", "available_at", "source", "updated_at"]


def _db_path() -> Path:
    p = Path(DB_DEFAULT)
    return p if p.is_absolute() else BASE / p


def _conn() -> sqlite3.Connection:
    p = _db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(p))
    con.executescript(_DDL)
    return con


def _db_range(con: sqlite3.Connection):
    try:
        return con.execute("SELECT MIN(ann_date), MAX(ann_date), COUNT(*) "
                           "FROM announcement_index").fetchone()
    except sqlite3.OperationalError:
        return (None, None, 0)


def _iso(v) -> str | None:
    """时间戳 → ISO 字符串（保留时刻，PIT 用）。"""
    if v is None:
        return None
    try:
        import pandas as pd
        if pd.isna(v):
            return None
    except Exception:                                          # noqa: BLE001
        pass
    if isinstance(v, (dt.datetime, dt.date)):
        return v.isoformat()
    s = str(v).strip()
    return s or None


def _iso_date(v) -> str | None:
    """日期 → **YYYY-MM-DD**（★只取前 10 位）。

    踩坑（2026-10-04 实测）：pandas 的 `Timestamp` 是 `datetime` 的子类，
    所以 `_iso()` 对读回来的日期列会给出 `'2026-01-01T00:00:00'` ——
    `ann_date` 是**日期轴**（下游 join / 分组 / 范围查询都用它），
    混进时刻会让 `substr(ann_date,1,4)` 之类写法仍然能跑但比较语义变味
    （`'2026-01-01T00:00:00' > '2026-01-01'` 为真）。故日期列一律走本函数。
    """
    s = _iso(v)
    return s[:10] if s else None


def _write(con: sqlite3.Connection, df, source: str) -> int:
    now = dt.datetime.now().isoformat(timespec="seconds")
    payload = []
    for rec in df.to_dict("records"):
        sym = str(rec.get("symbol") or "")
        code = sym.split(".")[0] if sym else None
        rel = str(rec.get("url") or "")
        pdf = rel if rel.lower().startswith("http") else (
            "https://static.cninfo.com.cn/" + rel.lstrip("/") if rel else None)
        payload.append((
            str(rec.get("announcement_id") or ""),
            code, sym,
            _iso_date(rec.get("announce_date")),
            str(rec.get("title") or ""),
            str(rec.get("category") or ""),
            rel or None, pdf,
            _iso(rec.get("source_published_at")),
            _iso(rec.get("available_at")),
            source, now))
    payload = [p for p in payload if p[0]]
    if not payload:
        return 0
    con.executemany("INSERT OR REPLACE INTO announcement_index (%s) VALUES (%s)"
                    % (",".join(_COLS), ",".join("?" * len(_COLS))), payload)
    con.commit()
    return len(payload)


def _days(start: dt.date, end: dt.date):
    d = start
    while d <= end:
        yield d
        d += dt.timedelta(days=1)


def stats(con: sqlite3.Connection) -> None:
    mn, mx, tot = _db_range(con)
    print("[统计] 实测时间 %s" % dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    if not tot:
        print("[统计] 表为空（尚未回补）")
        return
    print("年份 | 行数 | 公告日数 | 标的数")
    for y, n, d, s in con.execute(
            "SELECT substr(ann_date,1,4) y, COUNT(*), COUNT(DISTINCT ann_date), "
            "COUNT(DISTINCT code) FROM announcement_index GROUP BY y ORDER BY y"):
        print("%s | %d | %d | %d" % (y, n, d, s))
    pit = con.execute("SELECT SUM(source_published_at IS NOT NULL), "
                      "SUM(available_at IS NOT NULL) FROM announcement_index").fetchone()
    print("[统计] 合计 行=%d 区间=%s~%s" % (tot, mn, mx))
    print("[统计] PIT 非空：source_published_at=%s / available_at=%s（strict PIT 可直接用）"
          % (pit[0] or 0, pit[1] or 0))


def main() -> int:
    ap = argparse.ArgumentParser(description="巨潮公告索引落库（cnequity → announcement.db）")
    ap.add_argument("--full", action="store_true", help="历史回补（缺省自 2012-01-01；耗时长，建议后台跑）")
    ap.add_argument("--start", default="", help="起始日历日 YYYY-MM-DD")
    ap.add_argument("--end", default="", help="截止日历日 YYYY-MM-DD（缺省今天）")
    ap.add_argument("--max-days", type=int, default=10,
                    help="单次运行最多覆盖多少个日历日（默认 10；--full 时不限。"
                         "★这是给『数据源软件一键更新』的保险丝：空表时默认回补也有上限，"
                         "避免 writer 被 900s 超时掐死）")
    ap.add_argument("--sleep", type=float, default=0.3, help="每天之间的礼貌间隔（秒）")
    ap.add_argument("--stats", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    con = _conn()
    try:
        if args.stats:
            stats(con)
            return 0

        today = dt.date.today()
        end = dt.date.fromisoformat(args.end) if args.end else today
        mn, mx, tot = _db_range(con)
        if args.start:
            start = dt.date.fromisoformat(args.start)
        elif args.full:
            start = dt.date.fromisoformat(FULL_START_DEFAULT)
        elif tot:
            # ★增量含最后一天：上游会对最近日补数/改数，从"次日"开始会永久漏掉那次修订
            start = dt.date.fromisoformat(str(mx))
        else:
            start = end - dt.timedelta(days=9)          # 空表：只回补最近 10 个日历日

        # ★保险丝：只在**自动算窗口**时收口（防止一键更新里跑几小时被 900s 超时掐掉）。
        #   显式传 --start / --full ＝ 调用方明确要长窗口，不截断。
        capped = False
        if (not args.start) and (not args.full) and args.max_days and args.max_days > 0:
            span = (end - start).days + 1
            if span > args.max_days:
                start = end - dt.timedelta(days=args.max_days - 1)
                capped = True

        if start > end:
            print("[跳过] 起始 %s 晚于截止 %s" % (start, end))
            return 0
        print("[计划] 逐日历日切片 %s → %s（%d 天，间隔 %.2fs）%s"
              % (start, end, (end - start).days + 1, args.sleep,
                 "★已按 --max-days 截断（要回补更长区间请显式传 --start/--end 或 --full）" if capped else ""))
        print("[取数] cnequity=%s 状态=%s" % (CS.cnequity_version(), CS.state()))

        total, fail_days, empty_days, t0 = 0, [], [], time.time()
        for i, day in enumerate(_days(start, end), 1):
            df = CS.announcement_index(day, day)
            if df is None:
                # 取数层只在**抛异常**时返回 None ⇒ 这才是真失败
                fail_days.append(day.isoformat())
                print("  [%d] %s → 失败（%s）" % (i, day, CS._LAST_ERR.get("announcement_index", "未知")))
            elif len(df) == 0:
                # ★「确实没有数据」≠「接口坏了」：周日/长假可以真的没有公告。
                #   实测 2026-09-06 / 09-13（两个周日）为 0 行而接口正常。
                empty_days.append(day.isoformat())
                print("  [%d] %s → 0 行（该日无公告，接口正常）" % (i, day))
            else:
                n = 0 if args.dry_run else _write(con, df, source="cnequity:cninfo:hisAnnouncement")
                total += (len(df) if args.dry_run else n)
                print("  [%d] %s → %d 行（累计 %d）" % (i, day, len(df), total))
            if args.sleep:
                time.sleep(args.sleep)

        print("[耗时] %.1fs" % (time.time() - t0))
        if empty_days:
            print("[说明] %d 个日历日**接口正常但确实无公告**（周日/长假，不算失败）：%s%s"
                  % (len(empty_days), ", ".join(empty_days[:12]), " …" if len(empty_days) > 12 else ""))
        if fail_days:
            print("[警告] %d 个日历日**取数失败**（接口/网络）：%s%s"
                  % (len(fail_days), ", ".join(fail_days[:12]), " …" if len(fail_days) > 12 else ""))
        mn2, mx2, tot2 = _db_range(con)
        print("[结果] 本次写入=%d rows=%d total=%d first=%s last=%s"
              % (total, total, tot2, mn2, mx2))
        return 0
    finally:
        con.close()


if __name__ == "__main__":
    sys.exit(main())
