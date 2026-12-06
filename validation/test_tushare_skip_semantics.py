# -*- coding: utf-8 -*-
r"""validation/test_tushare_skip_semantics.py — 「未接入 ≠ 失败」守卫（★2026-11-18）

业主报障（原话）：
    「日线增量(Tushare): [tushare] 未配置 Tushare token … → 跳过
     ⚠ Tushare 日线增量失败 → 回退 a-stock-data 腾讯批量增量（2 并发）」

缺 token 是**设计内跳过**（config 缺省 = 未接入该源），日志却写成「失败」，误导排查。
本守卫锁住三态判据与两个调用点的接线，防止"失败"文案复活。

断言
  A1 无 token 文案 + rc=0 ⇒ not-configured
  A2 「已入库」+ rc=0 ⇒ ok
  A3 rc≠0 ⇒ failed（即便输出里出现"已入库"也算失败）
  A4 空输出 + rc=0 ⇒ failed（不把"没干活"当成功）
  A5 反证：老的二态判据（rc==0 and 已入库）会把 A1 判成失败 ⇒ 与新判据结论不同
  B1 两个调用点都 import 了 data.tushare_status 且用了 classify()
  B2 两个调用点都不再有无条件「Tushare 日线增量失败」的打印/日志

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_tushare_skip_semantics.py
"""
from __future__ import annotations

import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from data.tushare_status import classify  # noqa: E402

NO_TOKEN = ("[tushare] 未配置 Tushare token（config/params.yaml → data.tushare_token，"
            "或环境变量 TUSHARE_TOKEN）：缺省表示未接入该源 → 跳过")
PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def old_logic(stdout: str, rc: int) -> str:
    """2026-11-18 之前的二态判据（保留作反证）。"""
    return "ok" if (rc == 0 and "已入库" in (stdout or "")) else "failed"


def main() -> int:
    check("A1 无 token + rc=0 ⇒ not-configured", classify(NO_TOKEN, 0) == "not-configured", classify(NO_TOKEN, 0))
    check("A2 已入库 + rc=0 ⇒ ok", classify("日线增量：已入库 5123 行", 0) == "ok")
    check("A3 rc≠0 ⇒ failed（即使文本含已入库）", classify("已入库 1 行", 1) == "failed")
    check("A4 空输出 + rc=0 ⇒ failed", classify("", 0) == "failed")
    check("A5 反证：老判据会把「未接入」判成失败", old_logic(NO_TOKEN, 0) == "failed" and classify(NO_TOKEN, 0) != "failed")

    runners = ["data/daily_pipeline.py", "data/manual_update_worker.py"]
    for rel in runners:
        src = (BASE / rel).read_text(encoding="utf-8", errors="replace")
        ok_import = "tushare_status" in src and ".classify(" in src
        check("B1 %s 接线 tushare_status.classify" % rel, ok_import)
        bad = "Tushare 日线增量失败" in src and "not-configured" not in src
        check("B2 %s 无「未接入被写成失败」" % rel, not bad,
              "仍有无条件失败文案" if bad else "")

    print()
    print("=" * 64)
    print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
    for f in FAILS:
        print("   XX " + f)
    return 1 if FAILS else 0


if __name__ == "__main__":
    raise SystemExit(main())
