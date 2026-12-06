# -*- coding: utf-8 -*-
"""validation/test_pitch_track_entry_date.py  「远期池-入池日 0000-00-00」回归测试

覆盖三层防线：
  1. `_norm_entry_date()`   写入侧：占位串一律拒收（新数据不再污染）
  2. `_recover_entry_dates()`  读取侧：历史脏数据从旧池文件同 code 记录灌救
  3. `live_forward` 输出  显示侧：仍非法的一律置空（前端渲染占位「」）

用法：python validation/test_pitch_track_entry_date.py
退出码 0=PASS / 1=FAIL
"""
import json
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

import factors.opportunities.pitch_track as PT

FAILS = []


def check(name, cond, detail=""):
    print(f"  [{'PASS' if cond else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""))
    if not cond:
        FAILS.append(name)


def main():
    print("=== 1) 写入侧：_norm_entry_date 拒收占位 ===")
    fallback = "2026-09-11"
    for bad in ("0000-00-00", "", None, "0", "0000-00-00 00:00:00", "nan"):
        got = PT._norm_entry_date(bad, fallback)
        check(f"拒收 {bad!r}  fallback", got == fallback, f"got={got!r}")
    check("合法日期原样通过", PT._norm_entry_date("2026-09-14") == "2026-09-14")
    check("_entry_date_ok 判脏", not PT._entry_date_ok("0000-00-00") and PT._entry_date_ok("2026-09-11"))

    print("=== 2) 读取侧：_recover_entry_dates 从历史池文件灌救 ===")
    # 取真实池里当前合法的 code 作为"可灌救样本"（其合法日期在更早的池文件里存在）
    real = PT.load_latest()
    known = [e["code"] for e in real.get("entries", []) if PT._entry_date_ok(e.get("entry_date"))]
    check("真实池存在可灌救样本", len(known) >= 1, f"known={len(known)}")
    if known:
        entries = [{"code": c, "entry_date": "0000-00-00"} for c in known[:3]]
        entries.append({"code": "999999.SZ", "entry_date": "0000-00-00"})   # 不存在于任何池
        ents, n, src = PT._recover_entry_dates([dict(e) for e in entries])
        check("至少修复 1 条", n >= 1, f"n={n} src={src!r}")
        for e in ents:
            ok = PT._entry_date_ok(e.get("entry_date"))
            if e["code"] != "999999.SZ":
                check(f"{e['code']} 已修复为合法日期", ok, f"entry_date={e.get('entry_date')!r}")
            else:
                check("不存在的 code 不臆造（保持非法）", not ok, f"entry_date={e.get('entry_date')!r}")

    print("=== 3) 整池校验：真实池文件无非法 entry_date（读取侧修复后）===")
    pool = PT.load_latest()
    bad = [e for e in pool.get("entries", []) if not PT._entry_date_ok(e.get("entry_date"))]
    check("池内非法 entry_date 条数 = 0", not bad,
          f"n_entries={len(pool.get('entries', []))} bad={[b.get('code') for b in bad][:5]}")

    print("=== 4) 显示侧：live_forward 输出无 '0000-00-00' ===")
    try:
        import deck.live_api as L
        o = L.live_forward(force=True)
        n_bad = sum(1 for e in o.get("entries", [])
                    if str(e.get("entry_date") or "") == "0000-00-00")
        check("输出无 0000-00-00", n_bad == 0, f"n_bad={n_bad}")
    except Exception as e:
        check("live_forward 可调用", False, f"{type(e).__name__}: {e}")

    print()
    if FAILS:
        print(f" FAIL（{len(FAILS)} 项）: {FAILS}")
        return 1
    print(" 全部 PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
