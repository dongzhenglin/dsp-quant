# -*- coding: utf-8 -*-
"""Verification: freshness() after the holiday-aware fix."""
import io, sys
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
sys.path.insert(0, r"D:\DEEPSEEK\数据源软件")

from datasource.core.registry import Registry
from datasource.core.state import freshness, latest_closed_trade_date

reg = Registry()
print("dshquant_root:", reg.dshquant_root)
print("latest_closed_trade_date:", latest_closed_trade_date(reg.dshquant_root))
print()
fr = freshness(reg)
stale = [f for f in fr if f["stale"]]
print("total=%d stale=%d" % (len(fr), len(stale)))
print()
print("%-22s %-6s %-8s %-12s %s" % ("domain", "stale", "age", "newTD", "last_success"))
for f in fr:
    if f["stale"] or f["new_trading_day_since"]:
        print("%-22s %-6s %-8s %-12s %s" % (f["domain"], f["stale"], f["age_days"],
                                            f["new_trading_day_since"], f["last_success"]))
print()
print("=== stale list ===", [f["domain"] for f in stale])
