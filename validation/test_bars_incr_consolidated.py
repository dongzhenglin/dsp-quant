# -*- coding: utf-8 -*-
r"""validation/test_bars_incr_consolidated.py — ★2026-12-01 R730：bars_incr → bars.db 合并守卫

背景
----
R729 曾把「`bars.db` 的 `adjust='none'` 在 2026-10-08~2026-11-06 每天只有 15~16 行」记成数据缺口；
R730 复核发现那 122,161 行一直在 `bars_incr.db`（双库绕行），并已合并进主库。
本守卫把这次修复钉成**可复跑的事实**，防止哪天又被"单库直查"骗一次。

断言
----
A1 bars.db 存在且 daily_bar 可读（不存在 → 记 SKIP，不红）
A2 窗口内每个交易日 none ≥ 99% × qfq（且绝对数 ≥ 5,000）—— 覆盖补齐的判据
A3 窗口 none 总行 ≥ 120,000
B1 DailyCache.get_daily 对 600519/000001/920000/300750 的 2026-10-08~11-06 均返回 ≥20 行
B2 窗口内每只票的 none 行数中位数 ≥ 20（整段 22 天都在）
C1 增量库已归档为 bars_incr.db.bak-20261201（或若仍在，则"待插入=0"= 已完全合并）
C2 300121.SZ 2026-10-08 的 none close 与 qfq close 不同（除权股反证：补 none 不能用 qfq 冒充）

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_bars_incr_consolidated.py
"""
import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS, SKIPS = [], [], []
CACHE = BASE / "data" / "cache"
MAIN = CACHE / "bars.db"
START, END = "2026-10-08", "2026-11-06"


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def skip(name, why):
    SKIPS.append(name)
    print("  --  " + name + "（SKIP: " + str(why) + "）")


print("== bars_incr 合并守卫 ==")
if not MAIN.exists():
    skip("A1 bars.db 存在", "本机无 bars.db（开源包/纯代码环境）")
else:
    try:
        con = sqlite3.connect(f"file:{MAIN}?mode=ro", uri=True)
        n = con.execute("SELECT COUNT(*) FROM daily_bar").fetchone()[0]
        check("A1 bars.db 可读", n > 0, "rows=%d" % n)

        per = dict(con.execute(
            "SELECT date,COUNT(*) FROM daily_bar WHERE adjust='none' AND date BETWEEN ? AND ? "
            "GROUP BY date", (START, END)).fetchall())
        qfq = dict(con.execute(
            "SELECT date,COUNT(*) FROM daily_bar WHERE adjust='qfq' AND date BETWEEN ? AND ? "
            "GROUP BY date", (START, END)).fetchall())
        bad = [d for d, c in per.items() if qfq.get(d) and c < 0.99 * qfq[d]]
        absent = [d for d in qfq if d not in per]
        check("A2 窗口每日 none ≥ 99%×qfq 且 ≥5000",
              not bad and not absent and all(c >= 5000 for c in per.values()),
              "缺口日=%s 缺日=%s 覆盖=%s" % (bad, absent,
                                            {d: per.get(d) for d in sorted(qfq)[:3]}))
        total = sum(per.values())
        check("A3 窗口 none 总行 ≥120,000", total >= 120000, "total=%d" % total)

        # A4 辅列覆盖：amount 非空 ≥99%（合并后从同键 qfq 补齐；amount 是原始值，不受复权影响）
        na = con.execute("SELECT SUM(amount IS NOT NULL) FROM daily_bar WHERE adjust='none' "
                         "AND date BETWEEN ? AND ?", (START, END)).fetchone()[0] or 0
        check("A4 窗口 none 的 amount 非空 ≥99%", na >= 0.99 * total,
              "nonnull=%d/%d=%.4f" % (na, total, na / max(1, total)))

        # B1 DailyCache 读路径
        from data.cache import DailyCache
        c = DailyCache()
        got = {}
        for code in ("600519.SH", "000001.SZ", "920000.BJ", "300750.SZ"):
            df = c.get_daily(code, adjust="none", start=START, end=END)
            got[code] = 0 if df is None else len(df)
        check("B1 DailyCache 能读到窗口（4 只均 ≥20 行）",
              all(v >= 20 for v in got.values()), got)

        # B2 每只票的行数中位数
        counts = [r[0] for r in con.execute(
            "SELECT COUNT(*) FROM daily_bar WHERE adjust='none' AND date BETWEEN ? AND ? "
            "GROUP BY code", (START, END))]
        counts.sort()
        med = counts[len(counts) // 2] if counts else 0
        check("B2 个股 none 行数中位数 ≥20（整段 22 天）", med >= 20,
              "codes=%d median=%d" % (len(counts), med))

        # C2 除权股反证：none 与 qfq 在 300121.SZ 10-08 必须不同
        r = con.execute("SELECT close FROM daily_bar WHERE code='300121.SZ' AND date=? AND adjust='none'",
                        (START,)).fetchone()
        q = con.execute("SELECT close FROM daily_bar WHERE code='300121.SZ' AND date=? AND adjust='qfq'",
                        (START,)).fetchone()
        if r and q:
            check("C2 反证：300121.SZ 10-08 的 none ≠ qfq（补 none 不能拿 qfq 冒充）",
                  abs(float(r[0]) - float(q[0])) > 0.01, "none=%s qfq=%s" % (r[0], q[0]))
        else:
            skip("C2 除权股反证", "样本行不存在")
        con.close()
    except Exception as e:                                # noqa: BLE001
        check("A1 bars.db 可读", False, "%s: %s" % (type(e).__name__, str(e)[:120]))

# C1 增量库归档 / 已完全合并
inc = CACHE / "bars_incr.db"
bak = CACHE / "bars_incr.db.bak-20261201"
if not MAIN.exists():
    skip("C1 增量库归档", "本机无 bars.db")
elif not inc.exists():
    check("C1 增量库已归档（bars_incr.db.bak-20261201 存在）", bak.exists(),
          "bak=%s" % bak.exists())
else:
    try:
        con = sqlite3.connect(f"file:{MAIN}?mode=ro", uri=True)
        con.execute("ATTACH DATABASE ? AS i", (str(inc),))
        new = con.execute(
            "SELECT COUNT(*) FROM i.daily_bar d LEFT JOIN daily_bar m "
            "ON d.code=m.code AND d.date=m.date AND d.adjust=m.adjust WHERE m.code IS NULL"
        ).fetchone()[0]
        con.close()
        check("C1 增量库仍在 ⇒ 已完全合并（待插入=0）", new == 0, "new=%d" % new)
    except Exception as e:                                # noqa: BLE001
        check("C1 增量库合并状态", False, str(e)[:120])

print()
print("=" * 64)
print("PASS %d / FAIL %d / SKIP %d" % (len(PASSES), len(FAILS), len(SKIPS)))
for f in FAILS:
    print("   XX " + f)
sys.exit(1 if FAILS else 0)
