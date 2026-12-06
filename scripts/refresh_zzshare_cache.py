# -*- coding: utf-8 -*-
r"""scripts/refresh_zzshare_cache.py — 刷新数据页依赖的两份快照（探活 + 效率基准）。

■ 为什么需要
  数据页的「68 接口能力卡」读 `logs/cache/zzshare_stats.json`，
  「多源效率对比」读 `logs/cache/datasource_bench.json`。
  两者此前只在手工运行时更新 —— 2026-12-06 审计实测已过期 2.4~3.3 小时，
  页面会长期显示旧状态，容易被当成"今天的数据"。

■ 为什么是 Python 而不是 .cmd
  实测在 `.cmd` 里用 `chcp 65001` + cmd 级 `>>` 重定向，在本机会**挂起且不产出日志**；
  而同一批命令用 Python 直接跑只要 7~16 秒。所以日志与顺序都放在这里，
  `.cmd` 只做一行薄调用（供计划任务用）。

■ 用法
  python -X utf8 scripts/refresh_zzshare_cache.py            # 两步都跑
  python -X utf8 scripts/refresh_zzshare_cache.py --only probe
  python -X utf8 scripts/refresh_zzshare_cache.py --only bench
  python -X utf8 scripts/refresh_zzshare_cache.py --quiet     # 不打印，只写日志

■ 退出码
  0 两步都成功 / 1 有步骤失败（日志里记明是哪一步）
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))
LOG = BASE / "logs" / "zzshare_refresh.log"
STATS = BASE / "logs" / "cache" / "zzshare_stats.json"
BENCH = BASE / "logs" / "cache" / "datasource_bench.json"


def _log(msg: str) -> None:
    line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def _mtime(p: Path) -> str:
    try:
        return datetime.fromtimestamp(p.stat().st_mtime).strftime("%H:%M:%S")
    except Exception:
        return "缺"


def run_probe() -> bool:
    t0 = time.time()
    try:
        from data import zzshare_source as ZZ  # noqa: PLC0415
        out = ZZ.probe(save=True, use_cache=False)   # 探活绕缓存：量真实网络
        ok = sum(1 for r in out.get("results") or [] if r.get("ok"))
        n = len(out.get("results") or [])
        _log(f"probe  完成 {ok}/{n} 正常，{time.time()-t0:.1f}s，文件 {_mtime(STATS)}")
        return True
    except Exception as exc:                              # noqa: BLE001
        _log(f"probe  失败 {type(exc).__name__}: {str(exc)[:160]}")
        return False


def run_bench(timeout: float = 20.0) -> bool:
    t0 = time.time()
    try:
        from data import datasource_bench as B  # noqa: PLC0415
        out = B.run(timeout=timeout, repeat=2)   # ★两次取样取中位数，避免单次抖动定胜负
        caps = len(out.get("rows") or [])
        _log(f"bench  完成 {caps} 个能力，{time.time()-t0:.1f}s，文件 {_mtime(BENCH)}")
        return True
    except Exception as exc:                              # noqa: BLE001
        _log(f"bench  失败 {type(exc).__name__}: {str(exc)[:160]}")
        return False


# 财务基本面按季更新、接口很慢（finance_latest 实测 18.7s）。每天刷新时预热最常用的两张表，
# 让当天的首次查询直接命中缓存（TTL 12h），避免用户在页面上等 18 秒。
WARM_TABLES = ("valuation", "indicator")


def run_warm_finance() -> bool:
    t0 = time.time()
    ok = True
    try:
        from data import zzshare_source as ZZ  # noqa: PLC0415
        api = ZZ.api()
        for t in WARM_TABLES:
            try:
                df = api.frame("finance_latest", table=t)
                _log(f"warm   财务 {t} 预热完成 rows={len(df)}")
            except Exception as exc:                      # noqa: BLE001
                ok = False
                _log(f"warm   财务 {t} 预热失败 {type(exc).__name__}: {str(exc)[:100]}")
    except Exception as exc:                              # noqa: BLE001
        ok = False
        _log(f"warm   财务预热异常 {type(exc).__name__}: {str(exc)[:100]}")
    _log(f"warm   结束 ok={ok}，{time.time()-t0:.1f}s")
    return ok


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="刷新 zzshare 探活与多源效率基准")
    ap.add_argument("--only", choices=["probe", "bench", "warm"], default="")
    ap.add_argument("--timeout", type=float, default=20.0, help="bench 单候选超时秒")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args(argv)

    def say(s: str) -> None:
        if not a.quiet:
            print(s)

    # ★2026-12-06：配额前置。匿名档 80 次/小时，bench(~13)+probe(~17) 需 ~30 次；
    #   不足就**主动跳过**并保留旧快照，而不是跑出一堆失败再覆盖好数据。
    # bench(repeat=2) ≈26 + probe ≈15 + 财务预热 2 ≈ 43，留 20% 余量 ⇒ 60
    need = 60
    try:
        from data import zzshare_source as _ZZ  # noqa: PLC0415
        q = _ZZ.quota_status()
        if q.get("limited") and (q.get("remaining") or 0) < need:
            msg = (f"配额不足（剩余 {q.get('remaining')}/{q.get('limit')}，需要 ≥{need}，"
                   f"{q.get('reset_in_s')}s 后重置）→ 本轮跳过，保留上次快照")
            _log(msg)
            if not a.quiet:
                print("· " + msg)
            return 0
    except Exception as exc:                              # noqa: BLE001
        _log(f"配额检查失败（继续执行）：{type(exc).__name__}: {str(exc)[:100]}")

    _log("=== refresh 开始 ===")
    ok = True
    # ★顺序：先 bench 再 probe。两者都已绕 zzshare 缓存，但仍按"重活在前"排，
    #   避免任何形式的互相污染。
    if a.only in ("", "bench"):
        say("· 跑多源效率基准…")
        ok &= run_bench(a.timeout)
    if a.only in ("", "probe"):
        say("· 探活 68 接口…")
        ok &= run_probe()
    if a.only in ("", "warm"):
        say("· 预热财务基本面缓存…")
        ok &= run_warm_finance()
    _log(f"=== refresh 结束 ok={ok} ===")

    if not a.quiet:
        try:
            from data import zzshare_source as _ZZ
            q = _ZZ.quota_status()
            say(f"配额 {q.get('used')}/{q.get('limit') or '不限'}"
                + (f"（剩余 {q.get('remaining')}）" if q.get('limited') else ""))
        except Exception:
            pass
        say("日志: logs/zzshare_refresh.log")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
