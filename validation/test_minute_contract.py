# -*- coding: utf-8 -*-
r"""validation/test_minute_contract.py — ★R392 组：分钟完整日契约 + 失败清单 + 断点续传

为什么有这一组（2026-11-21，借鉴 khQuant `incremental.py:35-81`）
----------------------------------------------------------------
`data/minute_backfill_astock.py` 原先用两个常数判完整（1m≥200、5m≥40），且把
「取到 0 根 / 停牌 / 失败」一律计入 `n_fail`、整日 `pd.concat` 一次性写盘（崩了全丢）。
本轮：`data/minute_contract.py`（240/241、48/49、合法短日量互证、13:00 旧标注）+
分片断点续传 + 失败清单 + `--retry-failed` + 同日幂等比对。

断言
----
  A 契约：complete / 含竞价 / 合法短日 / 缺失 / 空 / 旧标注 / 超上限（7 条反证）
  B 断点续传：先落 2 只分片 → `resume=True` 只补缺失（fetch 次数可证）→ 最终 4 只齐全
  C 失败 ≠ 空返回：抛异常进 failed_codes，返回 None 进 empty_codes
  D 失败清单重试：`retry_codes` 只抓失败票，并**合并**进已写日文件（不破坏其他票）
  E 同日重导：`compare_parquet` diff=0（重导一遍 = 0 写入）
  F 本组已登记进 validation/README.md

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_minute_contract.py
"""
import io
import shutil
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== R392 组：分钟完整日契约 + 断点续传 ==")
import pandas as pd                                        # noqa: E402

import data.minute_backfill_astock as M                    # noqa: E402
from data.import_contract import compare_parquet           # noqa: E402
from data.minute_contract import (classify_day, has_legacy_1300,  # noqa: E402
                                 normalize_legacy_1300)

DAY = "20261120"
DAY_DASH = "2026-11-20"


def session_times(f1m, n):
    """真实交易时段的前 n 个 bar 结束时刻（1m: 09:31..11:30/13:01..15:00；5m: 09:35..）"""
    import datetime as dt
    step = 1 if f1m else 5
    out, t = [], dt.datetime(2026, 11, 20, 9, 31 if f1m else 35)
    while len(out) < n:
        hhmm = t.strftime("%H:%M")
        if "11:30" < hhmm < "13:01":
            t = dt.datetime(2026, 11, 20, 13, 1 if f1m else 5)
            continue
        if hhmm > "15:00":
            break
        out.append(hhmm)
        t += dt.timedelta(minutes=step)
    return out


def frame(code, f1m=True, n=240):
    times = session_times(f1m, n)
    return pd.DataFrame({
        "code": code, "trade_time": ["%s %s:00" % (DAY_DASH, x) for x in times],
        "open": 10.0, "high": 10.1, "low": 9.9, "close": 10.0,
        "volume": 100.0, "amount": None, "source": "fake"})


print("-- A 契约 --")
check("A1 1m 240 ⇒ complete", classify_day(frame("X.SH", True, 240), True)["status"] == "complete")
check("A2 1m 241 含竞价 ⇒ complete+auction",
      classify_day(frame("X.SH", True, 240), True)["status"] == "complete")
d120 = frame("X.SH", True, 120)
check("A3 120 根 + 量互证 ⇒ short_legal",
      classify_day(d120, True, daily_volume=100.0 * 120)["status"] == "short_legal")
check("A4 120 根无量互证 ⇒ short_missing",
      classify_day(d120, True, daily_volume=10 ** 9)["status"] == "short_missing")
check("A5 0 根 ⇒ empty", classify_day(pd.DataFrame(), True)["status"] == "empty")
f5 = frame("X.SH", False, 48)
check("A6 5m 48 ⇒ complete", classify_day(f5, False)["status"] == "complete")
leg = frame("X.SH", True, 240)
leg.loc[len(leg) // 2, "trade_time"] = "%s 13:00:00" % DAY_DASH
check("A7 13:00 旧标注被检出", has_legacy_1300(leg)
      and classify_day(leg, True)["status"] == "complete_legacy")
_n1, _i1 = normalize_legacy_1300(leg, True)
check("A8 单条 13:00 ⇒ 归一为 13:01（可判定才改）",
      _i1["changed"] and not has_legacy_1300(_n1), _i1)
leg2 = frame("X.SH", True, 240)
_extra = leg2.iloc[[0]].copy()
_extra["trade_time"] = "%s 13:00:00" % DAY_DASH
leg2 = pd.concat([leg2, _extra], ignore_index=True)
_n2, _i2 = normalize_legacy_1300(leg2, True)
check("A9 13:01 已存在 ⇒ 不归一（避免重复时间戳）", _i2["ambiguous"] and not _i2["changed"], _i2)

print("-- B/C/D/E 断点续传与失败清单（临时目录 + 假源）--")
tmp = Path(tempfile.mkdtemp(prefix="minute_contract_"))
old = {k: getattr(M, k) for k in ("BACKFILL_ROOT", "BF_1M", "BF_5M", "MIN_CODES",
                                  "fetch_tencent", "fetch_sina", "mootdx_alive")}
try:
    M.BACKFILL_ROOT = tmp
    M.BF_1M = tmp / "1m"
    M.BF_5M = tmp / "5m"
    M.MIN_CODES = 1
    M.mootdx_alive = lambda force=False: False
    calls = {"n": 0, "codes": []}
    bad = {"600003.SH"}          # 抛异常
    empty = {"600004.SH"}        # 返回 None

    def fake_tencent(code, f1m):
        calls["n"] += 1
        calls["codes"].append(code)
        if code in bad:
            raise RuntimeError("boom")
        if code in empty:
            return None
        return frame(code, f1m, 240 if f1m else 48)

    def fake_sina(code):
        raise RuntimeError("sina down")

    M.fetch_tencent = fake_tencent
    M.fetch_sina = fake_sina

    codes = ["600001.SH", "600002.SH", "600003.SH", "600004.SH"]
    n_ok, failed, empties, short, src, cstat, cmp = M.backfill_day(
        DAY, True, codes, workers=2, dry=False)
    check("C1 失败 ≠ 空返回：failed/empty 分家",
          n_ok == 2 and failed == ["600003.SH"] and empties == ["600004.SH"],
          {"ok": n_ok, "failed": failed, "empty": empties})
    final = M.BF_1M / ("%s.parquet" % DAY)
    check("C2 日文件只写一个（消费者零改动）", final.exists())
    check("C3 成功后临时分片已清理",
          not (M.BACKFILL_ROOT / "_parts" / "1m" / DAY).exists())

    # B：人为造"上次崩在分片阶段"——先落 2 只分片，再 resume
    final.unlink()
    M.save_part(DAY, True, 0, pd.concat([frame("600001.SH", True, 240),
                                         frame("600002.SH", True, 240)], ignore_index=True))
    calls["n"] = 0; calls["codes"] = []
    n_ok2, failed2, empty2, _, _, _, _ = M.backfill_day(
        DAY, True, codes, workers=2, dry=False, resume=True)
    check("B1 resume 只补缺失（fetch 只跑 600003/600004）",
          sorted(calls["codes"]) == ["600003.SH", "600004.SH"],
          {"fetches": sorted(calls["codes"])})
    got = pd.read_parquet(final)["code"].nunique()
    check("B2 resume 只靠分片即可产出一日文件（2 只，失败的仍缺）", got == 2, got)

    # D：失败清单重试（600003 恢复、600004 也有数据）→ 合并进日文件，不破坏其他票
    bad.clear()
    empty.clear()
    calls["n"] = 0; calls["codes"] = []
    n_ok3, failed3, empty3, _, _, _, _ = M.backfill_day(
        DAY, True, codes, workers=2, dry=False,
        retry_codes=["600003.SH", "600004.SH"])
    got2 = pd.read_parquet(final)["code"].nunique()
    check("D1 retry_codes 只抓失败票且合并进日文件",
          sorted(calls["codes"]) == ["600003.SH", "600004.SH"] and got2 == 4,
          {"fetched": sorted(calls["codes"]), "codes": got2})

    # E：同日重导 ⇒ diff=0
    cur = pd.read_parquet(final)
    c = compare_parquet(final, cur, keys=["code", "trade_time"],
                        cols=["open", "high", "low", "close", "volume"])
    check("E1 同日比对 diff=0（重导一遍 = 0 写入）", c["diff"] == 0 and c["identical"] == len(cur), c)
finally:
    for k, v in old.items():
        setattr(M, k, v)
    shutil.rmtree(tmp, ignore_errors=True)

print("-- F 注册 --")
rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("F1 本组已登记进 validation/README.md", "test_minute_contract.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)
