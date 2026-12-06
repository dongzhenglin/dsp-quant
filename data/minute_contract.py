# -*- coding: utf-8 -*-
r"""data/minute_contract.py — 分钟线「完整日」的根数契约（多合法形态 + 量互证）

═══ 为什么（2026-11-21，借鉴 khQuant `duckdb_storage/incremental.py:35-81`）═══
现状 `data/minute_backfill_astock.py:355` 用**两个常数**判完整：
1m ≥200 根、5m ≥40 根。这有三个问题：
① 把「240 根（无竞价）/241 根（含 09:30）」之外的**合法形态**都当异常；
② 半日停牌（上午停牌 → 约 120 根）会被判"数据缺失"反复重下，或被 ≥200 的阈值偶然放行；
③ 旧标注（午后首根写成 `13:00` 而不是 `13:01`）完全看不出来。
khQuant 的判据是**一组**：1m 241/240、5m 48/49、09:30 竞价根、`13:00` 旧标注，
再加一条「分钟成交量之和 ≈ 日线成交量 ⇒ 合法短日（停牌半天）」。

本模块把这些判据集中到一处，返回结构化状态而不是布尔：
    complete / complete_legacy / short_legal / short_missing / empty
调用方按状态决定：写盘 / 告警 / 拒写（**不猜、不补造**）。
"""
from __future__ import annotations

__all__ = ["CONTRACT", "classify_day", "has_legacy_1300", "allowed_counts", "selftest"]

#: freq1m -> (无竞价根数, 含 09:30 竞价根数)
CONTRACT = {True: (240, 241), False: (48, 49)}

#: 合法短日的成交量互证容差（分钟量和 vs 日线量；停牌时段无成交 ⇒ 应≈1）
VOL_TOL = 0.05


def allowed_counts(freq1m: bool):
    return CONTRACT[bool(freq1m)]


def has_legacy_1300(df) -> bool:
    """旧标注检测：午后首根标成 `13:00`（新口径应为 13:01/13:05 这类"结束时刻"）"""
    if df is None or len(df) == 0:
        return False
    try:
        times = df["trade_time"].astype(str).str[11:16]
    except Exception:
        return False
    return bool((times == "13:00").any())


def normalize_legacy_1300(df, freq1m: bool):
    """把「午后首根标成 13:00」归一为**结束时刻**（1m→13:01，5m→13:05）。

    ★口径（2026-11-21 R393）：本仓全链路用的是 **bar 结束时刻**（1m 首根 09:31、
      5m 首根 09:35）。旧标注把午后第一根写成 `13:00`，若直接入库，
      rolling/竞价口径会在同一序列里混两种标签语义。

    ★只在**可判定**时改（改动即改数据，必须保守）：
      · 13:00 行 ≤2 条；
      · 目标时刻（13:01/13:05）在该日**不存在**（否则会造出重复时间戳）。
      其他情况（成片 13:00、目标已存在）→ **原样返回**并标 `ambiguous`。

    返回 ``(df, info)``；info = {changed, n, ambiguous, reason}。入参不被修改。
    """
    info = {"changed": False, "n": 0, "ambiguous": False, "reason": ""}
    if df is None or len(df) == 0 or "trade_time" not in getattr(df, "columns", []):
        return df, info
    times = df["trade_time"].astype(str)
    hhmm = times.str[11:16]
    hit = hhmm == "13:00"
    n = int(hit.sum())
    if n == 0:
        return df, info
    target = "13:01" if freq1m else "13:05"
    if n > 2:
        info.update(ambiguous=True, n=n, reason="13:00 行 %d 条（成片），疑似整段起点标注 ⇒ 不改" % n)
        return df, info
    if (hhmm == target).any():
        info.update(ambiguous=True, n=n, reason="目标时刻 %s 已存在，改了会造重复时间戳 ⇒ 不改" % target)
        return df, info
    out = df.copy()
    out.loc[hit, "trade_time"] = times[hit].str[:11] + target + times[hit].str[16:]
    info.update(changed=True, n=n, reason="13:00 → %s（%d 条）" % (target, n))
    return out, info


def classify_day(df, freq1m: bool, daily_volume=None, vol_tol: float = VOL_TOL) -> dict:
    """单日单周期分钟表的完整性判定。

    参数
    ----
    df            : 已裁成单日的分钟表（需 `trade_time`，可选 `volume`）
    freq1m        : True=1m / False=5m
    daily_volume  : 该股当日**日线成交量（股）**；给了才做"合法短日"的互证
    vol_tol       : 互证容差（0.05 = 5%）

    返回 ``{status, bars, expected, first, last, has_auction, legacy_1300, vol_ratio, reason}``
    status:
      · complete        根数落在契约内（240/241 或 48/49）
      · complete_legacy 根数合规，但检出 `13:00` 旧标注（需归一或告警）
      · short_legal     根数偏少，但分钟量和 ≈ 日线量 ⇒ 停牌半天等合法短日
      · short_missing   根数偏少且无互证 ⇒ 缺失（拒写/重下）
      · empty           0 根（空返回，不等于失败）
    """
    lo, hi = allowed_counts(freq1m)
    out = {"status": "empty", "bars": 0, "expected": lo, "first": "", "last": "",
           "has_auction": False, "legacy_1300": False, "vol_ratio": None, "reason": ""}
    if df is None or len(df) == 0:
        out["reason"] = "0 根（空返回）"
        return out
    bars = int(len(df))
    out["bars"] = bars
    try:
        t = df["trade_time"].astype(str)
        out["first"], out["last"] = str(t.min()), str(t.max())
        out["has_auction"] = bool((t.str[11:16] == "09:30").any())
        out["legacy_1300"] = has_legacy_1300(df)
    except Exception:
        pass

    # 量互证（只在"根数偏少"时才需要；完整日不检查，避免把正常日的口径差当缺口）
    if daily_volume and "volume" in getattr(df, "columns", []):
        try:
            s = float(df["volume"].fillna(0).astype(float).sum())
            d = float(daily_volume)
            if d > 0:
                out["vol_ratio"] = round(s / d, 4)
        except Exception:
            pass

    if bars in (lo, hi):
        out["status"] = "complete_legacy" if out["legacy_1300"] else "complete"
        out["reason"] = "根数合规%s" % ("（旧 13:00 标注）" if out["legacy_1300"] else "")
        return out
    if bars < lo:
        vr = out["vol_ratio"]
        if vr is not None and abs(vr - 1.0) <= vol_tol:
            out["status"] = "short_legal"
            out["reason"] = "根数偏少但分钟量/日线量=%.3f ⇒ 合法短日（停牌半天等）" % vr
        else:
            out["status"] = "short_missing"
            out["reason"] = ("根数 %d < %d 且无成交量互证（ratio=%s）⇒ 缺失"
                             % (bars, lo, "-" if vr is None else "%.3f" % vr))
        return out
    # bars > hi：多出来的根数（源给了更细/跨日数据）——不算完整，交调用方裁
    out["status"] = "short_missing"
    out["reason"] = "根数 %d > 契约上限 %d ⇒ 口径不符（需先裁剪）" % (bars, hi)
    return out


def selftest() -> list:
    import pandas as pd

    out = []

    def chk(name, ok, detail=""):
        out.append((name, bool(ok), detail))

    def mk(n, first="09:31", freq1m=True, vol=1000.0, auction=False, legacy=False):
        """生成**真实交易时段**的分钟时间轴（跳过 11:30~13:00 午休）"""
        import datetime as dt
        step = 1 if freq1m else 5
        times = []
        t = dt.datetime(2026, 9, 14, int(first[:2]), int(first[3:5]))
        while len(times) < n:
            hhmm = t.strftime("%H:%M")
            if "11:30" < hhmm < "13:01":          # 午休：跳到 13:01（1m）/13:05（5m）
                t = dt.datetime(2026, 9, 14, 13, 1 if freq1m else 5)
                continue
            if hhmm > "15:00":
                break
            times.append(hhmm)
            t += dt.timedelta(minutes=step)
        rows = [{"trade_time": "2026-09-14 " + h + ":00", "volume": vol} for h in times[:n]]
        if legacy and rows:
            rows[len(rows) // 2]["trade_time"] = "2026-09-14 13:00:00"
        if auction and rows:
            rows.insert(0, {"trade_time": "2026-09-14 09:30:00", "volume": 10.0})
            rows = rows[:-1]
        import pandas as pd
        return pd.DataFrame(rows)

    chk("① 1m 240 根 ⇒ complete", classify_day(mk(240), True)["status"] == "complete")
    chk("② 1m 241 根（含 09:30）⇒ complete + has_auction",
        classify_day(mk(240, auction=True), True)["status"] == "complete"
        and classify_day(mk(240, auction=True), True)["has_auction"])
    d = mk(120, vol=100.0)
    chk("③ 1m 120 根 + 量互证 ⇒ short_legal",
        classify_day(d, True, daily_volume=100.0 * 120 * 1.0)["status"] == "short_legal")
    chk("④ 1m 120 根 + 量不匹配 ⇒ short_missing",
        classify_day(mk(120, vol=100.0), True, daily_volume=999999.0)["status"] == "short_missing")
    chk("⑤ 0 根 ⇒ empty", classify_day(pd.DataFrame(), True)["status"] == "empty")
    chk("⑥ 5m 48 根 ⇒ complete", classify_day(mk(48, first="09:35", freq1m=False), False)["status"] == "complete")
    chk("⑦ 5m 49 根（含竞价）⇒ complete",
        classify_day(mk(48, first="09:35", freq1m=False, auction=True), False)["status"] == "complete")
    chk("⑧ 13:00 旧标注被检出", has_legacy_1300(mk(240, legacy=True))
        and classify_day(mk(240, legacy=True), True)["status"] == "complete_legacy")
    chk("⑨ 5m 24 根 + 量互证 ⇒ short_legal",
        classify_day(mk(24, first="09:35", freq1m=False, vol=100.0), False,
                     daily_volume=100.0 * 24)["status"] == "short_legal")
    import pandas as _pd
    over = _pd.DataFrame({"trade_time": ["2026-09-14 09:31:00"] * 250, "volume": 1.0})
    chk("⑩ 根数超上限 ⇒ 口径不符",
        classify_day(over, True)["status"] == "short_missing")

    # ⑪⑫ 13:00 归一（可判定才改）
    f = mk(240, legacy=True)
    f2, info = normalize_legacy_1300(f, True)
    has_1300 = (f2["trade_time"].astype(str).str[11:16] == "13:00").any()
    chk("⑪ 单条 13:00（1m）⇒ 归一为 13:01", info["changed"] and not has_1300
        and (f2["trade_time"].astype(str).str[11:16] == "13:01").any(), info)
    f3 = mk(48, first="09:35", freq1m=False)
    f3["trade_time"] = f3["trade_time"].astype(str).str.replace("13:05:00", "13:00:00", regex=False)
    f4, info4 = normalize_legacy_1300(f3, False)
    chk("⑫ 单条 13:00（5m）⇒ 归一为 13:05", info4["changed"]
        and (f4["trade_time"].astype(str).str[11:16] == "13:05").any(), info4)

    # ⑬ 目标时刻已存在 ⇒ 不改（避免重复时间戳）
    f5 = mk(240)
    extra = f5.iloc[[0]].copy()
    extra["trade_time"] = "2026-09-14 13:00:00"      # 追加一条 13:00，同时保留 13:01
    f5 = pd.concat([f5, extra], ignore_index=True)
    f6, info6 = normalize_legacy_1300(f5, True)
    chk("⑬ 13:01 已存在 ⇒ 不归一（ambiguous）", info6["ambiguous"] and not info6["changed"], info6)
    return out


def _main() -> int:
    tests = selftest()
    bad = 0
    for name, ok, detail in tests:
        print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))
        bad += 0 if ok else 1
    print("PASS %d / FAIL %d" % (len(tests) - bad, bad))
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(_main())
