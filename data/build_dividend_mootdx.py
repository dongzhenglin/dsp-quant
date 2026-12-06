# -*- coding: utf-8 -*-
r"""data/build_dividend_mootdx.py — 分红送转事件表**补下载**（通达信除权除息，★R350 新增）

为什么有它（R350 遗留项①）
--------------------------
`config/data_coverage.yaml::display.dividend` 的**水位取自 `stock_dividend.db::dividend`**，
而这张表是 quant_data 迁移快照 —— 2026-10-08 之后**没有任何仓内脚本写它**：
  · `data/fetch_events_akshare.py --which dividend` 写的是**同库另一张表** `dividend_cash`；
  · 仓外工具 `_tools/mootdx_fill/build_dividend.py` 硬编码 `D:\DEEPSEEK\DSHQuant`
    （本机实测 `Test-Path D:\DEEPSEEK` = False）⇒ **已失效，跑不起来**。
⇒ 数据页「补下载」对 `dividend` 行只能显示「不可补」。本脚本把那条通道补上。

口径（与迁移快照**同表同键同列**）
----------------------------------
· 源：通达信除权除息 `mootdx Quotes.xdxr(symbol)`。★2026-10-16 本机实测**可用**：
  单票 0.1~0.2 s（`600519` 返回 45 行事件），与本机 K 线取数失效（#52）**无关** ——
  本脚本因此**不**用 `data/tdx_source.mootdx_alive()` 验活（它拿日 K 验，恒判 False）。
· 表：`data/cache/stock_dividend.db::dividend`，PK `(code, date, category)`；
  `date` = 事件日（除权除息日 / 股本变化日），`fenhong` 单位 = **元/10 股**（TDX 原始口径）。
· ★**只增不改**：`ON CONFLICT ... DO UPDATE SET col=COALESCE(excluded.col, 旧值)` ——
  已退市标的 TDX 取不到，若用 DELETE 重建会让既有行**回退**（铁律：绝不覆盖已有值、绝不写空）。
· ★**防前视**：默认丢弃事件日晚于**今天**的行（与 `dividend_cash` 既有做法一致）；`--include-future` 可放开。
· `dividend_cash`（现金分红派生表）**不归本脚本管**，其写入器仍是
  `data/fetch_events_akshare.py --which dividend`（本脚本刻意不 DROP 它，避免丢它的行）。

用法
----
  python data/build_dividend_mootdx.py                    # 全市场 upsert（默认 8 线程 / 上限 1500 s）
  python data/build_dividend_mootdx.py --codes 600519,000001
  python data/build_dividend_mootdx.py --verify           # 只体检，不写库
  python data/build_dividend_mootdx.py --dry-run --limit 50
退出码：0 正常 ｜ 6 触到 `--max-seconds`（已处理部分**已落盘**，重跑即续）｜ 7 失败票数 > `--fail-limit`
"""
import argparse
import io
import json
import logging
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date as _date
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
CACHE = BASE / "data" / "cache"
DB = CACHE / "stock_dividend.db"
BASIC = CACHE / "stock_basic.db"
LOG = BASE / "logs" / "build_dividend_mootdx.log"
# ★2026-11-28：断点游标。此前每次重跑都从 codes[0] 开始，1500s 时限只够跑 ~5,210/5,909 只，
#   后面的票**永远轮不到** ⇒ 日志连续 5 次「+0 行、watermark 不变、rc=6」，看着像卡死。
#   游标记录本轮结束位置，下次从那里续（同一天内有效；跑完一圈自动归零）。
CURSOR = CACHE / "_refill_dividend_cursor.json"

COLS = ["year", "month", "day", "category", "name", "fenhong", "peigujia", "songzhuangu",
        "peigu", "suogu", "panqianliutong", "panhouliutong", "qianzongguben", "houzongguben",
        "fenshu", "xingquanjia"]
TABLE_COLS = ["code", "date", "category", "name", "fenhong", "peigujia", "songzhuangu",
              "peigu", "suogu", "panqianliutong", "panhouliutong", "qianzongguben",
              "houzongguben", "fenshu", "xingquanjia"]
SERVERS = [("110.41.147.114", 7709), ("123.60.70.228", 7709), ("124.71.187.72", 7709),
           ("116.205.163.254", 7709), ("218.6.170.47", 7709)]

_PRINT_LOCK = threading.Lock()


def log(msg, quiet=False):
    line = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
    if not quiet:
        with _PRINT_LOCK:
            print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with io.open(LOG, "a", encoding="utf-8") as f:
        f.write("%s %s\n" % (time.strftime("%Y-%m-%d"), line))


def _quiet_tdxpy():
    for n in ("tdxpy", "tdxpy.hq", "tdxpy.base"):
        logging.getLogger(n).setLevel(logging.CRITICAL)


def _new_client(srv):
    from mootdx.quotes import Quotes
    return Quotes.factory(market="std", bestip=False, server=srv, timeout=10,
                          quiet=True, heartbeat=False)


def pick_server(quiet=False):
    """★用 xdxr 真实取数验活（不用日 K —— 本机日 K 恒空，会误判不可用）"""
    for srv in SERVERS:
        try:
            c = _new_client(srv)
            df = c.xdxr(symbol="600519")
            if df is not None and len(df) > 0:
                log("源可用 server=%s:%s（600519 除权除息 %d 行）" % (srv[0], srv[1], len(df)), quiet)
                return srv
        except Exception as e:
            log("  server %s 验活失败：%s" % (srv[0], str(e)[:70]), quiet)
    return None


def universe(limit=None, codes=None):
    if codes:
        out = [c.strip().split(".")[0] for c in codes if c.strip()]
    else:
        con = sqlite3.connect(str(BASIC))
        out = [str(r[0]).split(".")[0] for r in con.execute("SELECT code FROM stock_basic")]
        con.close()
    out = sorted({c for c in out if c})
    return out[:limit] if limit else out


def _num(v):
    """NaN / None 一律留空（★禁止 fillna(0)）"""
    try:
        if v is None:
            return None
        f = float(v)
        return None if f != f else v
    except Exception:
        return None


def rows_of(df, code, today8, include_future):
    out, skipped_future = [], 0
    for r in df.itertuples(index=False):
        try:
            d8 = "%04d-%02d-%02d" % (int(r.year), int(r.month), int(r.day))
        except Exception:
            continue
        if not include_future and d8 > today8:
            skipped_future += 1
            continue
        out.append((code, d8, int(r.category or 0), str(r.name or ""),
                    _num(r.fenhong), _num(r.peigujia), _num(r.songzhuangu), _num(r.peigu),
                    _num(r.suogu), _num(r.panqianliutong), _num(r.panhouliutong),
                    _num(r.qianzongguben), _num(r.houzongguben), _num(r.fenshu),
                    _num(r.xingquanjia)))
    return out, skipped_future


def fetch_all(codes, workers, srv, today8, include_future, max_seconds, fail_limit, quiet,
              start_offset=0, covered_base=0):
    t0 = time.time()
    lock = threading.Lock()
    state = {"rows": [], "ok": 0, "empty": 0, "fail": 0, "future": 0, "stop": False,
             "processed": 0}
    # ★从游标处起跑（环形）：保证"每次重跑都推进"，而不是永远啃前 5,210 只
    ordered = codes[start_offset:] + codes[:start_offset]

    def work(chunk, srv0):
        srv_local = srv0
        cli = None
        for _ in range(3):
            try:
                cli = _new_client(srv_local)
                break
            except Exception:
                srv_local = SERVERS[(SERVERS.index(srv_local) + 1) % len(SERVERS)]
        if cli is None:
            with lock:
                state["fail"] += len(chunk)
            return
        for c in chunk:
            if time.time() - t0 > max_seconds:
                with lock:
                    state["stop"] = True
                return
            with lock:
                state["processed"] += 1
                if covered_base + state["processed"] >= len(ordered):
                    state["stop"] = True          # 本圈已跑满，提前收工（不必把剩余重复再扫一遍）
                    return
            try:
                df = cli.xdxr(symbol=c)
            except Exception:
                with lock:
                    state["fail"] += 1
                continue
            if df is None or len(df) == 0:
                with lock:
                    state["empty"] += 1
                continue
            rr, fskip = rows_of(df, c, today8, include_future)
            with lock:
                state["rows"].extend(rr)
                state["ok"] += 1
                state["future"] += fskip
                n = state["ok"] + state["empty"] + state["fail"]
                if n % 500 == 0:
                    log("  … %d/%d 只（事件 %s 行，失败 %d）%.0fs"
                        % (n, len(codes), format(len(state["rows"]), ","), state["fail"],
                           time.time() - t0), quiet)
                if state["fail"] > fail_limit:
                    state["stop"] = True
                    return

    chunks = [ordered[i::workers] for i in range(workers)]
    with ThreadPoolExecutor(max_workers=workers) as ex:
        list(ex.map(lambda t: work(*t), zip(chunks, [SERVERS[i % len(SERVERS)] for i in range(workers)])))
    state["elapsed"] = time.time() - t0
    # 环形推进：round-robin 分片下，处理了 K 只 ≈ 覆盖 ordered 的前 K 个下标
    state["processed"] = min(state["processed"], len(ordered))
    state["covered"] = covered_base + state["processed"]      # 跨运行累计
    state["complete"] = state["covered"] >= len(ordered)
    state["next_offset"] = ((start_offset + state["processed"]) % len(ordered)) if ordered else 0
    state["capped"] = state["stop"] and state["fail"] <= fail_limit and not state["complete"]
    return state


SQL_UPSERT = """INSERT INTO dividend (%s) VALUES (%s)
ON CONFLICT(code, date, category) DO UPDATE SET %s""" % (
    ", ".join(TABLE_COLS), ", ".join("?" * len(TABLE_COLS)),
    ", ".join("%s=COALESCE(excluded.%s, dividend.%s)" % (c, c, c) for c in TABLE_COLS[3:]))


def stats(label=""):
    con = sqlite3.connect(str(DB))
    n = con.execute("SELECT COUNT(*) FROM dividend").fetchone()[0]
    rng = con.execute("SELECT MIN(date), MAX(date) FROM dividend").fetchone()
    codes = con.execute("SELECT COUNT(DISTINCT code) FROM dividend").fetchone()[0]
    tail = list(con.execute("SELECT date, COUNT(*) FROM dividend WHERE date >= ? "
                            "GROUP BY date ORDER BY date DESC LIMIT 5", (rng[1][:8] + "-01",)))
    con.close()
    print("  %s dividend：%s 行 / %s 只 / %s ~ %s ｜ 近期日：%s"
          % (label, format(n, ","), format(codes, ","), rng[0], rng[1], tail), flush=True)
    return {"rows": n, "first": rng[0], "last": rng[1], "codes": codes}


def _load_cursor(today8: str, total: int) -> tuple:
    """读断点游标：返回 (offset, covered)。

    ★covered = **本圈已累计处理**的只数（跨多次运行累加）。实测单次运行最多跑 ~4,900 只，
      而全市场 5,909 只 ⇒ 只靠 offset 永远凑不满一圈（`processed >= len` 恒为假），
      必须用"累计覆盖"判断完成。日期变了/游标损坏/已跑完一圈 → 一律归零。
    """
    try:
        d = json.loads(CURSOR.read_text(encoding="utf-8"))
        if str(d.get("date") or "") != today8 or d.get("done"):
            return 0, 0
        off = int(d.get("offset") or 0)
        cov = int(d.get("covered") or 0)
        if not (0 <= off < max(total, 1)) or cov < 0 or cov >= max(total, 1):
            return 0, 0
        return off, cov
    except Exception:                                             # noqa: BLE001
        return 0, 0


def _save_cursor(today8: str, offset: int, covered: int, done: bool) -> None:
    try:
        CURSOR.parent.mkdir(parents=True, exist_ok=True)
        CURSOR.write_text(json.dumps({"date": today8, "offset": int(offset),
                                      "covered": int(covered), "done": bool(done),
                                      "updated": time.strftime("%Y-%m-%d %H:%M:%S")},
                                     ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def main():
    ap = argparse.ArgumentParser(description="分红送转事件表补下载（通达信除权除息，只增不改）")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--codes", default=None, help="逗号分隔指定票（默认全市场 stock_basic）")
    ap.add_argument("--limit", type=int, default=None, help="只处理前 N 只（调试用）")
    ap.add_argument("--max-seconds", type=float, default=1500.0, help="硬时限，到点停并保留已取数据")
    ap.add_argument("--fail-limit", type=int, default=200, help="失败票数上限，超过即停")
    ap.add_argument("--include-future", action="store_true", help="连未来已公告的除权除息日一起写（默认丢弃，防前视）")
    ap.add_argument("--verify", action="store_true", help="只体检当前库，不发请求、不写库")
    ap.add_argument("--dry-run", action="store_true", help="取数但不写库")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args()

    _quiet_tdxpy()
    today8 = _date.today().isoformat()
    log("== build_dividend_mootdx 起 ==", a.quiet)
    before = stats("补前")

    if a.verify:
        print("  [verify] 只体检，未发请求、未写库", flush=True)
        return 0

    codes = universe(a.limit, a.codes)
    # ★只有"全市场跑"才用游标；--codes/--limit 是调试路径，永远从头跑、不落游标
    use_cursor = not (a.codes or a.limit)
    offset, covered = _load_cursor(today8, len(codes)) if use_cursor else (0, 0)
    log("universe 只数=%d ｜ 起点=%d ｜ 本圈已覆盖 %d 只 ｜ 线程=%d ｜ 上限=%.0fs ｜ 防前视=%s"
        % (len(codes), offset, covered, a.workers, a.max_seconds, not a.include_future), a.quiet)
    srv = pick_server(a.quiet)
    if srv is None:
        log("★全部 %d 台服务器 xdxr 取数均失败 ⇒ 本次未取到（不代表数据缺失）" % len(SERVERS), a.quiet)
        return 7

    st = fetch_all(codes, a.workers, srv, today8, a.include_future,
                   a.max_seconds, a.fail_limit, a.quiet, start_offset=offset,
                   covered_base=covered)
    rows = st["rows"]
    if use_cursor:
        _save_cursor(today8, st["next_offset"], 0 if st["complete"] else st["covered"],
                     st["complete"])
    log("取数完成：成功 %d / 空 %d / 失败 %d ｜ 本轮 %d 只（本圈累计 %d/%d，起点 %d → 下次 %d）｜ 事件 %s 行"
        "（防前视丢弃 %s 行）｜ %.1fs"
        % (st["ok"], st["empty"], st["fail"], st["processed"], st["covered"], len(codes), offset,
           st["next_offset"], format(len(rows), ","), format(st["future"], ","), st["elapsed"]),
        a.quiet)

    if a.dry_run:
        print("  [dry-run] 未写库；样例=%s" % (rows[:2],), flush=True)
        return 0
    if not rows:
        if st["complete"]:
            log("== 本轮无新增事件：全市场 %d 只已扫完一圈 ==" % len(codes), a.quiet)
            return 0
        log("★本轮未取到事件行，且未扫完（下次从 %d 续）" % st["next_offset"], a.quiet)
        return 6

    con = sqlite3.connect(str(DB), timeout=60)
    con.execute("CREATE INDEX IF NOT EXISTS ix_div_code ON dividend(code)")
    con.executemany(SQL_UPSERT, rows)
    con.commit()
    con.close()
    log("写入 %s 行（upsert 只增不改）" % format(len(rows), ","), a.quiet)

    after = stats("补后")
    if st["complete"]:
        tail_note = "本轮已扫完一圈（%d 只，游标归零）" % len(codes)
    else:
        tail_note = ("触到时限：本圈累计 %d/%d 只（本轮 %d），下次从 %d 续（剩余约 %d 只）"
                     % (st["covered"], len(codes), st["processed"], st["next_offset"],
                        max(0, len(codes) - st["covered"])))
    log("== 完成：%s 行 → %s 行（%+d）｜水位 %s → %s ｜%s =="
        % (format(before["rows"], ","), format(after["rows"], ","),
           after["rows"] - before["rows"], before["last"], after["last"], tail_note), a.quiet)
    if st["fail"] > a.fail_limit:
        return 7
    return 0 if st["complete"] else 6


if __name__ == "__main__":
    sys.exit(main())
