# -*- coding: utf-8 -*-
"""data/backfill_valuation_history.py — 全市场**估值历史**回补（分片 + 可续跑 + 并行）。

为什么需要：`valuation.db::valuation_daily` 目前只有 800 只（tasks.yaml 里日更用 `--universe 800`），
而估值是因子/风控的基础输入。全市场回补 = 5909 只，若按单进程 baostock 串行约 10 小时。

做法（★口径一致）：**直接复用 `data/sync_astock_data.py::sync_valuation()`**（同一份 SQL、同一来源
baostock、同一 adjustflag=3 口径），只是把它按 shard 切开、多进程跑，并把已完成代码记进进度文件 → 断了能续。

用法：
    python data/backfill_valuation_history.py --dry-run                 # 只报计划与现状
    python data/backfill_valuation_history.py --workers 3               # 真跑（3 进程）
    python data/backfill_valuation_history.py --start 2006-01-01 --workers 4 --shard-size 150
    python data/backfill_valuation_history.py --status                  # 只看当前覆盖与进度
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.sync_astock_data import CACHE, _c6, sync_valuation, universe   # noqa: E402
from data.ro_connect import connect_ro  # noqa: E402  ★只读连接统一入口（含 -wal/文件头守卫）

VAL_DB = CACHE / "valuation.db"
PROGRESS = BASE / "logs" / "backfill_valuation_progress.json"


def coverage(db: Path = VAL_DB) -> dict:
    """当前覆盖：行数 / 主体数 / 日期跨度 / 每只票的平均行数。"""
    if not db.exists():
        return {"exists": False}
    con = connect_ro(db.as_posix(), timeout=30)
    try:
        rows = con.execute("SELECT COUNT(*) FROM valuation_daily").fetchone()[0]
        codes = con.execute("SELECT COUNT(DISTINCT code) FROM valuation_daily").fetchone()[0]
        mn, mx = con.execute("SELECT MIN(date), MAX(date) FROM valuation_daily").fetchone()
        full = con.execute("SELECT COUNT(*) FROM (SELECT code FROM valuation_daily "
                           "GROUP BY code HAVING COUNT(*) >= 2000)").fetchone()[0]
        return {"exists": True, "rows": rows, "codes": codes, "min": mn, "max": mx,
                "codes_with_2000plus_rows": full, "mb": round(db.stat().st_size / 1024 / 1024, 1)}
    finally:
        con.close()


def load_progress() -> dict:
    if PROGRESS.exists():
        try:
            return json.loads(PROGRESS.read_text(encoding="utf-8"))
        except Exception:                                              # noqa: BLE001
            pass
    return {"done": [], "rows": 0, "started": None, "shards_ok": 0}


def save_progress(p: dict) -> None:
    PROGRESS.parent.mkdir(parents=True, exist_ok=True)
    PROGRESS.write_text(json.dumps(p, ensure_ascii=False, indent=1), encoding="utf-8")


def snapshot(codes: list) -> dict:
    """取这些票的 (行数, MIN(date)) 快照 —— 用来判断某个 shard 是否**真的**新增/加深了数据。

    ★为什么不能只看"这票在库里有没有行"：对 `--refill-partial`（历史不完整）的票，
      它们本来就已经有行，只看存在性会把"一行都没新增"误判成命中（首版就是这么错的）。
    """
    out = {}
    con = sqlite3.connect("file:%s?mode=ro" % VAL_DB.as_posix(), uri=True, timeout=180)
    try:
        for i in range(0, len(codes), 200):
            chunk = codes[i:i + 200]
            q = ("SELECT code, COUNT(*), MIN(date) FROM valuation_daily WHERE code IN (%s) GROUP BY code"
                 % ",".join("?" * len(chunk)))
            for c, n, mn in con.execute(q, chunk):
                out[c] = (n, mn)
    finally:
        con.close()
    return out


def run_shard(codes: list, start: str, end: str) -> tuple:
    """子进程入口：一个 shard 跑完返回 (状态, 拿到数据的代码列表, 行数)。

    ★2026-10-02 二次修订（独立复核 V9 查出的真缺陷）：首版按"**分片级**"记 ok ——
    只要 shard 里写进任意行就整片算完成；于是同一 shard 内**一行都没拿到的票也被记成 done**，
    而 `todo` 又按 done 过滤 → 那些票**再也不会被重跑**（实测 601398 工商银行 / 600011 华能国际
    上游 baostock 明明有数据，本地却一行都没有，且它们都在 done 名单里）。
    现在改成**按票判定**：只有真的写进 ≥1 行的票才算完成，其余返回给上层重试。
    """
    try:
        con = connect_ro(VAL_DB, timeout=180)
        try:
            con.execute("PRAGMA busy_timeout=180000")
            n = sync_valuation(codes, con, start, end)
            con.commit()
        finally:
            con.close()
    except Exception as e:                                             # noqa: BLE001
        return ("err:%s: %s" % (type(e).__name__, str(e)[:120]), [], 0)
    # 逐票核对：这一片里哪些票真的落到了行
    try:
        con = sqlite3.connect("file:%s?mode=ro" % VAL_DB.as_posix(), uri=True, timeout=120)
        try:
            got = []
            for i in range(0, len(codes), 200):
                chunk = codes[i:i + 200]
                q = ("SELECT DISTINCT code FROM valuation_daily WHERE code IN (%s)"
                     % ",".join("?" * len(chunk)))
                got += [r[0] for r in con.execute(q, chunk)]
        finally:
            con.close()
    except Exception as e:                                             # noqa: BLE001
        return ("err:verify:%s" % str(e)[:100], [], n)
    return ("ok" if got else "empty", got, n)


def run_shard_with_retry(codes: list, start: str, end: str, tries: int = 2) -> tuple:
    """带重试的分片执行（baostock 偶发登录失败/锁等待很常见）。返回 (状态, 命中代码, 行数)。"""
    last = ("err:no-attempt", [], 0)
    for i in range(max(1, tries)):
        st, got, n_rows = run_shard(codes, start, end)
        if got:
            return st, got, n_rows
        last = (st, got, n_rows)
        if i < tries - 1:
            time.sleep(3.0 * (i + 1))
    return last


def baostock_alive() -> tuple:
    """探活：单次 login 判断账号是否可用（★用于黑名单熔断）。

    返回 (ok, msg)。baostock 被封时 `login()` 返回 `error_code=10001011 黑名单用户，请与管理员联系`；
    ★此时**必须立即停止整轮**：反复重试登录会延长封禁（见 AGENTS.md 的 baostock 风控条）。
    """
    try:
        import baostock as bs
    except Exception as e:                                             # noqa: BLE001
        return False, "baostock 不可用: %s" % str(e)[:80]
    lg = bs.login()
    ok = getattr(lg, "error_code", "?") == "0"
    msg = str(getattr(lg, "error_msg", ""))[:120]
    try:
        bs.logout()
    except Exception:                                                  # noqa: BLE001
        pass
    return ok, ("" if ok else "error_code=%s %s" % (getattr(lg, "error_code", "?"), msg))


def main() -> int:
    ap = argparse.ArgumentParser(description="全市场估值历史回补（分片/并行/可续跑）")
    ap.add_argument("--start", default="2006-01-01", help="回补起点（baostock 估值历史大体自 2006 起）")
    ap.add_argument("--end", default=datetime.now().strftime("%Y-%m-%d"))
    ap.add_argument("--universe", type=int, default=6000, help="取行数最多的前 N 只（默认 6000≈全市场）")
    ap.add_argument("--shard-size", type=int, default=120)
    ap.add_argument("--workers", type=int, default=3, help="并行进程数（baostock 每进程独立登录）")
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 只（冒烟）")
    ap.add_argument("--refill-partial", action="store_true",
                    help="★也重跑「有数据但历史不完整」的票（库内 MIN(date) 晚于 --start，通常是老票没抓到早期年份）")
    ap.add_argument("--include-bj", action="store_true",
                    help="也尝试北交所（bj.）——baostock 代码空间只有 sh./sz.，实测对 bj. 结构性不支持，默认跳过")
    ap.add_argument("--max-queries", type=int, default=1200,
                    help="★熔断：本次运行最多查询多少只（累计，达到即主动停止）。默认 1200 —— 2026-10-02 实测 "
                         "5,730 只连续高强度查询会触发账号黑名单；宁可分几轮跑，也不要一次打满")
    ap.add_argument("--sleep-shard", type=float, default=2.0,
                    help="每处理完一个分片后休眠秒数（默认 2.0，降低单位时间请求量）")
    ap.add_argument("--check-every", type=int, default=10,
                    help="每处理 N 个分片做一次 baostock 登录探活；发现黑名单立即熔断停止（默认 10）")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--reset-progress", action="store_true")
    args = ap.parse_args()

    cov0 = coverage()
    print("[现状] %s" % json.dumps(cov0, ensure_ascii=False))

    codes = universe(args.universe)
    if args.limit:
        codes = codes[: args.limit]

    # ★2026-10-02 二次修订：**以数据库为 done 的唯一真相**（不再信进度文件）。
    #   首版的坑：进度的 done 是"分片级"的，只要同一片里任意一行写成功，片内零行的票也被记 done
    #   → 那些票永不再跑（复核 V9 实测 601398/600011 上游有数据、本地零行，却在 done 里）。
    con = sqlite3.connect("file:%s?mode=ro" % VAL_DB.as_posix(), uri=True, timeout=180)
    try:
        have = {r[0]: (r[1], r[2]) for r in con.execute(
            "SELECT code, COUNT(*), MIN(date) FROM valuation_daily GROUP BY code")}
    finally:
        con.close()
    bj = [c for c in codes if c.startswith(("BJ.", "bj.", "8", "4", "92")) and c[:1].isdigit()]
    if not args.include_bj:
        codes = [c for c in codes if c not in set(bj)]
    no_data = [c for c in codes if c not in have]
    # ★"历史不完整"的判据必须与**该票自己的上市首日**比，而不是与全局 --start 比：
    #   2015 年才上市的票，MIN(date)=2015 是正常的；复合判据 = 估值起点明显晚于 bars.db 的首个交易日。
    partial = []
    if args.refill_partial:
        bcon = sqlite3.connect("file:%s?mode=ro" % (CACHE / "bars.db").as_posix(),
                               uri=True, timeout=120)
        try:
            bars_min = {r[0]: r[1] for r in bcon.execute(
                "SELECT code, MIN(date) FROM daily_bar WHERE adjust='qfq' GROUP BY code")}
        finally:
            bcon.close()
        for c in codes:
            if c not in have:
                continue
            vmin = have[c][1]
            bmin = bars_min.get(c)
            if bmin and vmin > bmin:                       # 估值起点晚于行情首日 → 早期历史缺
                partial.append(c)
        print("[判据] 历史不完整 = 估值起点晚于该票 bars.db 首个交易日（不是与全局起点比）")
    todo = no_data + partial
    prog = load_progress()
    print("[计划] 目标 %d 只（起点 %s）；库内已有 %d 只（其中历史不完整 %d 只%s）；"
          "**完全无数据 %d 只**；本次待跑 %d 只"
          % (len(codes), args.start, len(have), len(partial),
             "（--refill-partial）" if args.refill_partial else "（未开 --refill-partial）",
             len(no_data), len(todo)))
    if bj and not args.include_bj:
        print("[跳过] 北交所 %d 只：baostock 代码空间只有 sh./sz.，对 bj. 结构性不支持（如需请换源，见文档）" % len(bj))

    if args.status or args.dry_run:
        est = len(todo) * 6.5 / max(1, args.workers)
        print("[估算] 按实测 ~6.5s/只、%d 进程 ≈ %.1f 小时" % (args.workers, est / 3600))
        return 0

    if not todo:
        print("[完成] 目标集合已全部处理过（如需重跑加 --reset-progress）")
        return 0

    shards = [todo[i:i + args.shard_size] for i in range(0, len(todo), args.shard_size)]
    before = snapshot(todo)                                            # ★运行前快照（用于逐票判增量）
    print("[快照] 待跑 %d 只中，运行前库内已有 %d 只（其余为完全无数据）" % (len(todo), len(before)))

    # ★开跑前先探活：如果账号已被黑名单，直接不要进入循环（反复 login 会延长封禁）
    ok, why = baostock_alive()
    if not ok:
        print("[熔断] baostock 当前不可用：%s" % why)
        print("        已停止本次运行（未消耗任何批量查询）。请等待风控解除后再跑，勿反复重试登录。")
        return 2
    print("[探活] baostock 登录正常，开始回补（max-queries=%d, sleep-shard=%.1fs, check-every=%d 片）"
          % (args.max_queries, args.sleep_shard, args.check_every))
    prog["started"] = prog.get("started") or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    prog["done"] = sorted(set(prog.get("done") or []) | set(have))     # 进度文件仅作报告
    t0 = time.time()
    ok_codes = 0
    silent = []                                                        # ★拿到 0 行的票（真缺口）
    pending = list(shards)
    running: list = []
    from concurrent.futures import ProcessPoolExecutor
    queried = 0
    tripped = ""
    with ProcessPoolExecutor(max_workers=max(1, args.workers)) as ex:
        while pending or running:
            while pending and len(running) < max(1, args.workers):
                sh = pending.pop(0)
                running.append((sh, ex.submit(run_shard_with_retry, sh, args.start, args.end)))
            sh, fut = running.pop(0)
            queried += len(sh)
            st, got, n_rows = fut.result()
            # ★逐票记账（与运行前快照对比）：只有**新增行**或**MIN(date) 被推早**才算真的命中
            after = snapshot(sh)
            hit = [c for c in sh
                   if after.get(c) and (c not in before or after[c] != before.get(c))]
            missed = [c for c in sh if c not in set(hit)]
            if hit:
                ok_codes += len(hit)
                prog["rows"] = int(prog.get("rows") or 0) + int(n_rows or 0)
                prog["shards_ok"] = int(prog.get("shards_ok") or 0) + 1
            if missed:
                silent += missed
                prog["failed"] = (prog.get("failed") or []) + [
                    {"shard_head": sh[0], "n": len(sh), "no_data": len(missed),
                     "reason": st, "at": datetime.now().strftime("%H:%M:%S")}]
            save_progress(prog)
            el = time.time() - t0
            left = len(pending) + len(running)
            rate = el / max(1, prog["shards_ok"]) if prog["shards_ok"] else 0
            print("[shard] %s 命中 %d 只（其中 %d 只无进展）/ %d 行；累计命中 %d 只、无进展 %d 只；"
                  "剩余 %d shard，已用 %.1f 分钟%s"
                  % (st, len(hit), len(missed), n_rows, ok_codes, len(silent), left, el / 60,
                     ("，预计还需 %.1f 分钟" % (left * rate / 60)) if rate else ""), flush=True)
            # ★熔断 1：累计查询数达到上限 → 主动停（把"跑到第几只"变成可观测数据）
            if queried >= args.max_queries:
                tripped = "达到 --max-queries=%d（已查询 %d 只）" % (args.max_queries, queried)
                print("[熔断] %s，主动停止本次运行；下次运行会自动从数据库续跑。" % tripped)
                for _, f in running:
                    f.cancel()
                break
            # ★熔断 2：周期性探活，发现黑名单立即停（不继续无谓地 login）
            done_shards = prog["shards_ok"] + len(silent) // max(1, args.shard_size)
            if args.check_every and done_shards and done_shards % args.check_every == 0:
                ok2, why2 = baostock_alive()
                if not ok2:
                    tripped = "baostock 探活失败：%s（已查询 %d 只）" % (why2, queried)
                    print("[熔断] %s → 立即停止，避免延长封禁。" % tripped)
                    for _, f in running:
                        f.cancel()
                    break
            if args.sleep_shard:
                time.sleep(args.sleep_shard)

    cov1 = coverage()
    print("\n[补全前] %s" % json.dumps(cov0, ensure_ascii=False))
    print("[补全后] %s" % json.dumps(cov1, ensure_ascii=False))
    print("[增量] 主体 %+d 只、行数 %+d、日期 %s → %s"
          % (cov1.get("codes", 0) - cov0.get("codes", 0),
             cov1.get("rows", 0) - cov0.get("rows", 0), cov0.get("min"), cov1.get("min")))
    if silent:
        print("\n[无进展票 %d 只] 这些票本次没取到任何行（或历史没被推早）—— 必须逐只确认是「上游真没有」"
              "还是「没抓到」，不要假定：" % len(silent))
        print("   " + ",".join(sorted(set(silent))[:40]) + (" …" if len(set(silent)) > 40 else ""))
    if tripped:
        print("\n[本次被熔断] %s —— 这是**主动停止**，不是数据缺陷；下次运行会从数据库续跑。" % tripped)
    return 0


if __name__ == "__main__":
    sys.exit(main())
