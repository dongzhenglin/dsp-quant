# -*- coding: utf-8 -*-
r"""validation/test_qfq_basis_consistency.py — ★R387 组：qfq 基准一致性（除权日不得有假跳空）

为什么有这一组（2026-11-21 实测，详见 docs/qfq基准错位修复_20261121.md）
--------------------------------------------------------------------
`bars.db::daily_bar(adjust='qfq')` 是「厂商快照（锚定取数日）+ 日增量原始价」混存：
除权发生后**历史行没有被重锚** ⇒ 除权日边界出现台阶。
实测（本组 B1 在修复前会判红）：2026 年 4,454 个可核对事件里 **144 个（3.2%）** 的
`close_t/close_{t-1}-1` 与交易所 `pct_chg` 差 >0.5pp，最大 **−33.02pp**（送转股）。
⇒ 收益类必须 `close/preclose`；价格类必须用 `basis="preclose"` 面板；存量库由
`data/reanchor_qfq_events.py` 按事件重锚（A 方案）。

断言
----
  A1 反证：合成「除权不重锚」序列必须被检出（raw 序列最大偏离 > 0.5pp）
  A2 反证：合成「一致」序列必须判绿（同一序列经 `consistent_frame` 后偏离 = 0）
  B1 全量（2020-01-01 起）：可核对除权事件的**一致率 ≥ 99.9%**（容差 0.5pp）
  B2 水平不变量：除权日 `close`（前一交易日）== `preclose`（除权日），相对误差 ≤ 1e-4
  B3 派生层：`basis='preclose'` 抽样 20 只后，一致率 = 100%（对比 raw 口径）
  B4 A 方案幂等：把 k 乘到前缀后再算 k == 1（`plan_for_code` 返回空）
  B5 只读：普查前后 `bars.db` 的 mtime/size 不变
  C1 本组已登记进 `validation/README.md`

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_qfq_basis_consistency.py
"""
import bisect
import io
import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


CACHE = BASE / "data" / "cache"
BARS = CACHE / "bars.db"
DIV = CACHE / "stock_dividend.db"
CAL = CACHE / "sector.db"
SINCE = "2020-01-01"
TOL_PP = 0.5          # 收益一致性容差（pp）
TOL_REL = 1e-4        # 水平不变量容差（相对）
MIN_RATE = 0.999      # 一致率下限


def _ro(path):
    con = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
    return con


def _calendar():
    """交易日（'YYYY-MM-DD'，升序）——取 sector.db 官方日历，退化为 bars 派生"""
    try:
        con = _ro(CAL)
        rows = [r[0] for r in con.execute(
            "SELECT date FROM trading_calendar WHERE is_trading_day=1 ORDER BY date")]
        con.close()
        out = []
        for d in rows:
            d = str(d)
            out.append(d if "-" in d else "%s-%s-%s" % (d[:4], d[4:6], d[6:8]))
        if out:
            return out
    except Exception:
        pass
    return []


def _prev_td(cal, d):
    i = bisect.bisect_left(cal, d)
    return cal[i - 1] if i > 0 else None


def _events(con, since=SINCE):
    rows = con.execute("SELECT code, date FROM dividend WHERE category=1 AND date>=? "
                       "ORDER BY date", (since,)).fetchall()
    return [(str(c), str(d)[:10]) for c, d in rows]


def _resolve(bar, raws):
    """dividend.code → bars 真实 code（带后缀）"""
    out = {}
    for rc in sorted(set(raws)):
        if "." in rc:
            out[rc] = rc
            continue
        key = rc.zfill(6)
        cands = [key + ".SZ", key + ".SH", key + ".BJ"]
        hit = bar.execute("SELECT code FROM daily_bar WHERE code IN (%s) AND adjust='qfq' "
                          "LIMIT 1" % ",".join("?" * len(cands)), cands).fetchone()
        out[rc] = hit[0] if hit else None
    return out


def scan(bar, cal, events, cmap):
    """→ (checked, bad_rets, bad_levels, worst) ；逐只 code 用 IN 查，避免全表扫"""
    by_code = {}
    for raw, d in events:
        code = cmap.get(raw)
        if code:
            by_code.setdefault(code, []).append(d)
    checked = bad_r = bad_l = 0
    worst = (0.0, "", "", 0.0)
    for code, dates in by_code.items():
        dates = sorted(set(dates))
        prevs = [p for p in (_prev_td(cal, d) for d in dates) if p]
        need = sorted(set(dates) | set(prevs))
        if not need:
            continue
        ph = ",".join("?" * len(need))
        rows = bar.execute(
            "SELECT date, close, preclose, pct_chg FROM daily_bar "
            "WHERE code=? AND adjust='qfq' AND date IN (%s)" % ph,
            [code] + need).fetchall()
        m = {str(r[0]): r for r in rows}
        for d in dates:
            p = _prev_td(cal, d)
            a, b = m.get(p), m.get(d)
            if not a or not b or b[1] is None or a[1] in (None, 0):
                continue
            pc = b[3]
            if pc is None:
                continue
            checked += 1
            r = (b[1] / a[1] - 1.0) * 100.0
            dev = r - float(pc)
            if abs(dev) > TOL_PP:
                bad_r += 1
                if abs(dev) > abs(worst[3]):
                    worst = (code, d, round(r, 2), round(dev, 2))
            # 水平不变量：前收应等于今 preclose
            if b[2] not in (None, 0):
                rel = abs(a[1] - b[2]) / b[2]
                if rel > TOL_REL:
                    bad_l += 1
    return checked, bad_r, bad_l, worst


def main():
    print("== R387 组：qfq 基准一致性（除权日不得假跳空）==")
    print("-- A 反证 --")
    from data.price_basis import consistent_frame   # noqa: E402
    import pandas as pd                             # noqa: E402

    # A1：合成「除权不重锚」——末行原始价、前行未调整
    df_bad = pd.DataFrame({"date": ["d1", "d2"], "close": [11.60, 11.30],
                           "preclose": [11.71, 11.35], "pct_chg": [-0.94, -0.44]})
    dev_raw = abs((df_bad["close"].iloc[-1] / df_bad["close"].iloc[-2] - 1) * 100
                  - df_bad["pct_chg"].iloc[-1])
    check("A1 合成「除权不重锚」必须被检出（偏离 > %.1fpp）" % TOL_PP, dev_raw > TOL_PP,
          "raw 偏离 %.2fpp" % dev_raw)
    # A2：同一序列经 consistent_frame 后偏离 = 0
    ok_df = consistent_frame(df_bad)
    dev_fix = abs((ok_df["close"].iloc[-1] / ok_df["close"].iloc[-2] - 1) * 100
                  - df_bad["pct_chg"].iloc[-1])
    check("A2 经 consistent_frame 后必须判绿（偏离 ≈ 0）", dev_fix < 1e-3,
          "fixed 偏离 %.3epp" % dev_fix)

    if not BARS.exists() or not DIV.exists():
        check("B0 依赖库存在", False, "缺 %s / %s" % (BARS.name, DIV.name))
    else:
        st0 = BARS.stat()
        cal = _calendar()
        bar = _ro(BARS)
        div = _ro(DIV)
        events = _events(div)
        cmap = _resolve(bar, [e[0] for e in events])
        checked, bad_r, bad_l, worst = scan(bar, cal, events, cmap)
        rate = (checked - bad_r) / checked if checked else 0.0
        print("-- B 全量（since %s）--" % SINCE)
        check("B1 除权日收益一致率 ≥ %.1f%%（qfq 收益 vs 交易所 pct_chg，容差 %.1fpp）"
              % (MIN_RATE * 100, TOL_PP), checked > 1000 and rate >= MIN_RATE,
              "可核对=%d 错位=%d 一致率=%.2f%% 最大差=%s(%s %spp)"
              % (checked, bad_r, rate * 100, worst[0] or "-", worst[1] or "-", worst[3]))
        check("B2 水平不变量：除权日 preclose == 前一交易日 close（相对误差 ≤ %.0e）" % TOL_REL,
              checked > 1000 and bad_l == 0, "违背=%d / 可核对=%d" % (bad_l, checked))

        # B3 派生层（B）与存量（A）不打架：抽样 20 只，A 落库后 B 的因子应退化为 1（逐字同价）
        #    —— 若两者同时生效，价格会被缩放两次（最难发现的"修好之后更错"）
        from data.cache import DailyCache       # noqa: E402
        sample = [c for c in sorted(set(cmap.values())) if c][:20]
        cache = DailyCache()
        raw = cache.get_daily_batch(sample, start="2026-01-01", adjust="qfq")
        adj = cache.get_daily_batch(sample, start="2026-01-01", adjust="qfq", basis="preclose")
        n = 0
        max_rel = 0.0
        for c in sample:
            a, b = raw.get(c), adj.get(c)
            if a is None or b is None:
                continue
            x = a["close"].astype(float).values
            y = b["close"].astype(float).values
            if len(x) != len(y):
                continue
            n += len(x)
            m = (x > 0) & (y > 0)
            if m.any():
                max_rel = max(max_rel, float((abs(y[m] - x[m]) / x[m]).max()))
        check("B3 A 落库后派生层退化为恒等（B 与 A 不重复缩放）", n > 1000 and max_rel <= 1e-6,
              "样本行=%d raw↔adj 最大相对差=%.2e" % (n, max_rel))

        # B4 A 方案幂等：合成一只票，乘 k 后再算 k == 1
        from data.reanchor_qfq_events import plan_for_code     # noqa: E402
        dates = ["2020-01-02", "2020-01-03", "2020-06-11", "2020-06-12", "2020-06-15"]
        close = [10.0, 10.2, 12.0, 11.4, 11.6]
        preclose = [None, 10.0, 10.2, 11.4, 11.4]      # 06-12 除权：前收 11.4（=12.0×0.95）
        ev = [{"date": "2020-06-12"}]
        items, _ = plan_for_code(dates, close, preclose, ev)
        ok_plan = len(items) == 1 and abs(items[0]["k"] - 11.4 / 12.0) < 1e-9
        k = items[0]["k"] if items else 1.0
        close2 = [c * k if d < "2020-06-12" else c for c, d in zip(close, dates)]
        items2, _ = plan_for_code(dates, close2, preclose, ev)
        check("B4 重锚幂等：缩放后 k == 1（计划为空）", ok_plan and items2 == [],
              "k=%.6f 二次计划=%d" % (k, len(items2)))

        _qc = bar.execute("PRAGMA quick_check").fetchone()[0]
        check("B5 bars.db quick_check == ok", _qc == "ok", "quick_check=%r" % (_qc,))
        st1 = BARS.stat()
        # ★2026-11-27：旧判据「mtime/size 前后不变」在**并发写者**（DailyPipeline / HfqBackfill /
        #   别的守卫写 bars.db）下必假红 —— 本轮实测 QfqBackfill 跑着时 mtime 被推走、数据却完全一致。
        #   改成**机制证明**：本守卫用 `mode=ro` URI 打开，写操作必须抛 readonly；外部写者不算它的错。
        _ro_ok = False
        try:
            bad_rw = bar.execute("DELETE FROM daily_bar WHERE 0").rowcount
            _ro_ok = False                      # 没抛错 ⇒ 不是只读（不可接受）
        except sqlite3.OperationalError as _e:
            _ro_ok = ("readonly" in str(_e).lower()) or ("read-only" in str(_e).lower())
        check("B6 普查只读：连接为 mode=ro（写操作必须抛 readonly；外部并发写者不判红）",
              _ro_ok,
              "mtime=%s→%s size=%s→%s" % (st0.st_mtime_ns, st1.st_mtime_ns, st0.st_size, st1.st_size))
        bar.close()
        div.close()

    print("-- C 注册 --")
    rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
    check("C1 本组已登记进 validation/README.md",
          "test_qfq_basis_consistency.py" in rm)

    print()
    print("=" * 64)
    print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
    return 0 if not FAILS else 1


if __name__ == "__main__":
    raise SystemExit(main())
