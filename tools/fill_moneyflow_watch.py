# -*- coding: utf-8 -*-
"""tools/fill_moneyflow_watch.py — 守窗口：东财 push2 一恢复就自动补 moneyflow 缺日。

## 背景

`moneyflow_daily` 缺 2022-12-14 / 2024-07-16，而这两个日期：
- 新浪历史源自己就缺（上游缺口）；
- 通达信 `money_flow.daily()` 只有最近 5 天；
- 通达信逐笔重建与库内口径差 ~20%（不能写）；
- 只剩 **东财逐票全历史**（`ak.stock_individual_fund_flow`）这一条路，但 push2his 当前 IP 限流。

## 本脚本

循环探测东财：**通了就补、没通就等**（默认每 5 分钟探一次，最长 6 小时）。
补数走 `fill_moneyflow_day.fill_akshare()`，带代码游标——单次跑 15 分钟也能累计推进，中断不丢进度。

    <py> -B -X utf8 tools/fill_moneyflow_watch.py                    # 默认两个缺日、6 小时
    <py> -B -X utf8 tools/fill_moneyflow_watch.py --hours 12 --interval 180
    <py> -B -X utf8 tools/fill_moneyflow_watch.py --dry-run          # 只探测不写

日志：`logs/moneyflow_watch_<ts>.log`；退出码 0=两个日期都补齐，1=超时仍有缺口。
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from fill_moneyflow_day import fill_akshare, probe  # noqa: E402

DEFAULT_DATES = ["2022-12-14", "2024-07-16"]
LOG_DIR = ROOT / "logs"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=",".join(DEFAULT_DATES))
    ap.add_argument("--hours", type=float, default=6.0)
    ap.add_argument("--interval", type=int, default=300, help="探测间隔秒")
    ap.add_argument("--chunk", type=float, default=900.0, help="单次补数时长上限秒")
    ap.add_argument("--target-left", type=int, default=5, help="剩余缺行 <= 该值即算补齐")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    dates = [d.strip() for d in args.date.split(",") if d.strip()]
    pending = set(dates)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_path = LOG_DIR / f"moneyflow_watch_{time.strftime('%Y%m%d_%H%M%S')}.log"
    lf = log_path.open("a", encoding="utf-8")

    def log(msg: str) -> None:
        line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
        print(line, flush=True)
        lf.write(line + "\n")
        lf.flush()

    log(f"watch start dates={sorted(pending)} hours={args.hours} interval={args.interval}s")
    t0 = time.time()
    rounds = 0
    while pending and (time.time() - t0) < args.hours * 3600:
        rounds += 1
        for d in sorted(pending):
            info = probe(d)
            if not info["akshare"]:
                log(f"[{d}] 东财仍不可用：{info['reason']['akshare']}")
                continue
            log(f"[{d}] 东财可用，开始补数")
            if args.dry_run:
                log(f"[{d}] dry-run：跳过写入")
                pending.discard(d)
                continue
            r = fill_akshare(d, apply=True, max_seconds=args.chunk)
            log(f"[{d}] 本次补 {r['filled']} 行，游标 {r['next']}，剩余约 {r['remaining']}，耗时 {r['elapsed']}s")
            if r["remaining"] <= args.target_left:
                pending.discard(d)
                log(f"[{d}] ✅ 已补齐（剩余 {r['remaining']} <= {args.target_left}）")
        if pending and (time.time() - t0) < args.hours * 3600:
            time.sleep(args.interval)

    if pending:
        log(f"timeout：仍有缺口 {sorted(pending)}（已跑 {rounds} 轮）")
        lf.close()
        return 1
    log(f"全部补齐（{rounds} 轮，耗时 {time.time()-t0:.0f}s）")
    lf.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
