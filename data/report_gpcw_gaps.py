# -*- coding: utf-8 -*-
"""补齐独立复核（V12）指出的两处：
  ① 把"gpcw 无该票财务"的跳过清单**落盘**（此前只打印在日志里，无法逐条核）；
  ② 统计并记录 `avail_date == date` 的**同日可用行数**（严格回测需按 avail_date < date 过滤）。
产出：logs/gpcw_no_finance.csv、logs/valuation_gpcw_pit_report.txt
"""
import csv
import sqlite3
import sys
from pathlib import Path

# ★R45：跟随仓根（原为硬编码，搬家后指向桩目录）
BASE = Path(__file__).resolve().parent.parent
GPCW = BASE / "data" / "cache" / "finance_gpcw.db"
BARS = BASE / "data" / "cache" / "bars.db"
VD = BASE / "data" / "cache" / "valuation_derived.db"
LOGS = BASE / "logs"
LOGS.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(BASE))


def ro(p):
    return sqlite3.connect("file:%s?mode=ro" % Path(p).as_posix(), uri=True, timeout=300)


# ① 跳过清单：universe − gpcw，并标注每只票在 bars 的最后交易日/是否退市
from data.sync_astock_data import universe  # noqa: E402

codes = list(universe(6000))
g = ro(GPCW)
have = {r[0] for r in g.execute("SELECT DISTINCT code FROM gpcw")}
g.close()
b = ro(BARS)
last = {}
for c, d in b.execute("SELECT code, MAX(date) FROM daily_bar GROUP BY code"):
    last[c.split(".")[0]] = d
b.close()
miss = [c for c in codes if c.split(".")[0] not in have]
out = LOGS / "gpcw_no_finance.csv"
with out.open("w", encoding="utf-8-sig", newline="") as f:
    w = csv.writer(f)
    w.writerow(["code", "last_bar_date", "is_delisted_guess", "note"])
    for c in sorted(miss):
        c6 = c.split(".")[0]
        l = last.get(c6, "")
        # 仍在市（bars 最后交易日在 2026 年内）视为"疑似在市"，其余按退市/长期停牌归类
        still = "1" if str(l) >= "2026-01-01" else "0"
        note = "疑似在市（需另源补）" if still == "1" else "退市/长期停牌"
        w.writerow([c, l, still, note])
still_n = sum(1 for c in miss if str(last.get(c.split(".")[0], "")) >= "2026-01-01")
print("[①] 跳过清单已落盘 %s：共 %d 只（疑似在市 %d / 退市停牌 %d）" % (out.name, len(miss), still_n, len(miss) - still_n))

# ② PIT 同日可用统计
v = ro(VD)
try:
    tot = v.execute("SELECT COUNT(*) FROM valuation_gpcw").fetchone()[0]
    same = v.execute("SELECT COUNT(*) FROM valuation_gpcw WHERE avail_date = date").fetchone()[0]
    bad = v.execute("SELECT COUNT(*) FROM valuation_gpcw WHERE avail_date > date").fetchone()[0]
    nnull = v.execute("SELECT COUNT(*) FROM valuation_gpcw WHERE avail_date IS NULL OR avail_date=''").fetchone()[0]
    rep = LOGS / "valuation_gpcw_pit_report.txt"
    rep.write_text(
        "valuation_gpcw PIT 报告（%s）\n"
        "  总行数                : %d\n"
        "  avail_date > date（前视）: %d   ← 必须为 0\n"
        "  avail_date = date（同日）: %d (%.2f%%)  ← 严格回测请用 avail_date < date 过滤\n"
        "  avail_date 为空        : %d\n"
        % (__import__("datetime").datetime.now().strftime("%Y-%m-%d %H:%M"), tot, bad, same,
           100.0 * same / max(tot, 1), nnull), encoding="utf-8")
    print("[②] PIT 报告已落盘 %s：总 %d；前视=%d；同日=%d(%.2f%%)；空=%d"
          % (rep.name, tot, bad, same, 100.0 * same / max(tot, 1), nnull))
finally:
    v.close()
