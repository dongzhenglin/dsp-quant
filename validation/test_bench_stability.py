# -*- coding: utf-8 -*-
"""守卫：稳定性判定的"绝对阈值"（亚秒级缓存抖动不算波动）。

背景（2026-12-07 03:21 基准）：`tdx_local` 读本地 bars.db 两次取样 0.004/0.010s，
按"倍数 >2"被判 unstable 并排除在择优之外 → `daily_bar` winner 错成 tx_bars。
真实抖动（1s↔3s）仍应被标出。本守卫把这根线钉住。
"""
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + ("" if detail == "" else " -- %s" % (detail,)))


def unstable_of(secs):
    """复算 run() 里的判定式（与实现保持一致）。"""
    import statistics
    mn, mx = min(secs), max(secs)
    med = statistics.median(secs)
    return bool(len(secs) >= 2 and mn > 0 and (mx / mn) > 2.0 and (mx - mn) > 0.05), med


def main() -> int:
    print("== 基准稳定性阈值 ==")
    u, med = unstable_of([0.004, 0.010])
    check("本地库亚秒抖动不算波动", u is False, f"0.004/0.010 → unstable={u} med={med}")

    u2, _ = unstable_of([0.100, 0.400])
    check("真实抖动（0.1→0.4s）仍判波动", u2 is True, f"unstable={u2}")

    u3, _ = unstable_of([1.0, 3.0])
    check("秒级抖动判波动", u3 is True, f"unstable={u3}")

    u4, _ = unstable_of([0.20])
    check("单次取样不判波动", u4 is False, f"unstable={u4}")

    print()
    print("=" * 56)
    print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
