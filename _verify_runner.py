# -*- coding: utf-8 -*-
"""Validate: YAML parses + position_mark assets actually resolve + runner regexes behave."""
import io, sys
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
sys.path.insert(0, r"D:\DEEPSEEK\数据源软件")

from datasource.core.registry import Registry
from datasource.core.runner import asset_mtime_max, _row_count_from, _ROW_SIGNAL, _NO_WORK_SIGNAL

reg = Registry()
dom = reg.domain("position_mark")
print("position_mark.assets =", dom.assets)
print("asset_mtime_max(position_mark) =", asset_mtime_max(reg, "position_mark"))
from pathlib import Path
for rel in dom.assets:
    p = Path(reg.dshquant_root) / rel
    print("   %-32s exists=%-6s mtime=%s" % (rel, p.exists(),
          __import__("datetime").datetime.fromtimestamp(p.stat().st_mtime) if p.exists() else "-"))
print()
print("=== row-count parsing (must NOT treat 写入 24 个月 as rows) ===")
cases = [
    ("板块指数K 22500 行（90 个板块段）", 22500),
    ("竞价强度 240 行 / 8 个交易日", 240),
    ("社融近端（人行通道）: 写入 24 个月", None),
    ("国债收益率缓存: 6182 个交易日（自 20020101）", None),
    ("宏观缓存：无新增（已是最新）", None),
    ("报告: position_risk_20261003_204856.json", None),
    ("[来源] [('danjuan:index_eva', 126), ('danjuan_csv_seed:index_valuation_repo', 378)]", None),
    ("东财财务 PIT 20 条（20/20 只）", 20),   # 单位锚点足够明确 → 2 位数字也认（旧口径要求 3 位起）
    ("入库 1234 行", 1234),
]
bad = 0
for txt, want in cases:
    got = _row_count_from(txt)
    ok = (got == want)
    bad += 0 if ok else 1
    print("  %-4s want=%-7s got=%-7s | %s" % ("OK" if ok else "FAIL", want, got, txt[:58]))
print("  signal(写入 24 个月) =", bool(_ROW_SIGNAL.search("社融近端（人行通道）: 写入 24 个月")),
      "(expect False)")
print("  explained(无新增)   =", bool(_NO_WORK_SIGNAL.search("宏观缓存：无新增（已是最新）")), "(expect True)")
print()
print("FAILURES:", bad)
