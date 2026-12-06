# -*- coding: utf-8 -*-
"""validation/test_traffic_light_eq.py — 择时红绿灯「全池等权月收益」重建守卫（★2026-12-02 R736）

复跑：
    .venv\\Scripts\\python.exe -X utf8 validation\\test_traffic_light_eq.py
    # rc=0 全绿；任何一组红都会 sys.exit(1)

为什么有它（业主报障 → 实测根因）
--------------------------------
业主截图：`LWQuant-DailyPipeline` 连续 5 轮失败，唯一失败步骤 = `择时红绿灯（超时 >1200.0s）`
（12-01 20:05、22:35、12-02 01:35、03:35、04:30 五轮全红，`本夜已补跑 3 次` 后放弃）。
实测根因：`data/traffic_light.py::load_eq()` 的**全量重建 SQL**（`JOIN (GROUP BY code, substr(date,1,7))`）
在 45,769,655 行 / 12.0GB 的 bars.db 上被 SQLite 规划成「扫 b 1,757 万行 → 每行探 x」，
同库 `count(*)` 单次就要 **185s** ⇒ 重建 **>1200s** 被杀，缓存永远写不进去（失败自我维持）。
该缓存**只在跨月第一天**需要重建（同月内命中缓存），所以 11-30 那天正常、12-01 起每天红。

守护什么
--------
A **反证（合成临时库，不碰生产）**：`_month_end_closes()` 必须取「每只票每月最后一个有数据的交易日」
   （含月末停牌票），`_eq_from_long()` 必须等于手算等权月收益；切片重建（`date_from`）与全量重建在
   重叠月份上必须一致。⇒ 否则「快了但算错」没人发现。
B **静态（防回退到 >1200s 的形态）**：`load_eq()` 不得再出现单条大 SQL + `GROUP BY code, substr(date,1,7)`；
   必须走「按 code 流式」（`_codes_qfq` / `_month_end_closes`），且缓存命中分支仍在。
C **真库轻量（只读，毫秒级）**：用**少量样本**验证 `_month_end_closes(date_from=…)` 给出的月末收盘
   与「该月最后一条日线」逐只一致；并给切片重建一个**硬时间上限**（60s，实测 1~3s）。
"""
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

import pandas as pd

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def _mk_db(tmp: Path) -> Path:
    """合成 bars.db：3 只票 × 2026-09~2026-12 的日线（C 在 10 月末停牌，检验"最后有数据日"）。"""
    p = tmp / "bars.db"
    con = sqlite3.connect(str(p))
    con.execute("CREATE TABLE daily_bar (code TEXT, date TEXT, open REAL, high REAL, low REAL, "
                "close REAL, volume REAL, amount REAL, adjust TEXT)")
    con.execute("CREATE TABLE bar_meta (code TEXT, adjust TEXT, start_date TEXT, end_date TEXT)")
    rows = [
        # code, date, close
        ("A", "2026-09-29", 10.0), ("A", "2026-09-30", 12.0),
        ("A", "2026-10-30", 12.0), ("A", "2026-10-31", 15.0),
        ("A", "2026-11-28", 15.0), ("A", "2026-11-30", 20.0),
        ("A", "2026-12-01", 20.0),
        ("B", "2026-09-30", 100.0),
        ("B", "2026-10-31", 90.0),
        ("B", "2026-11-28", 90.0), ("B", "2026-11-30", 99.0),
        ("B", "2026-12-01", 99.0),
        # C：9 月末有数据，10 月起停牌（10 月内无数据 ⇒ 10 月不应产出行）
        ("C", "2026-09-29", 50.0), ("C", "2026-09-30", 60.0),
        ("C", "2026-11-28", 60.0), ("C", "2026-11-30", 66.0),
    ]
    for code, d, c in rows:
        con.execute("INSERT INTO daily_bar VALUES (?,?,?,?,?,?,?,?, 'qfq')",
                    (code, d, c, c, c, c, 1.0, 1.0))
        con.execute("INSERT INTO daily_bar VALUES (?,?,?,?,?,?,?,?, 'none')",
                    (code, d, c * 9, c * 9, c * 9, c * 9, 1.0, 1.0))
    con.execute("INSERT INTO bar_meta VALUES ('A','qfq','2026-09-29','2026-12-01')")
    con.execute("INSERT INTO bar_meta VALUES ('B','qfq','2026-09-30','2026-12-01')")
    con.execute("INSERT INTO bar_meta VALUES ('C','qfq','2026-09-29','2026-11-30')")
    con.commit()
    con.close()
    return p


def main():
    import data.traffic_light as tl

    print("== A 反证：月末取数 + 等权收益（合成库）==")
    tmp = Path(tempfile.mkdtemp(prefix="tl_eq_guard_"))
    db = _mk_db(tmp)
    con = sqlite3.connect(str(db))
    df = tl._month_end_closes(con)
    con.close()
    m = {(r.code, r.ym): r.close for r in df.itertuples()}
    check("A1 每只票每月取「最后一个有数据的交易日」（A 2026-10 = 15.0）",
          m.get(("A", "2026-10")) == 15.0, m.get(("A", "2026-10")))
    check("A2 月末停牌票取该月最后一个有数据日（C 2026-09 = 60.0）",
          m.get(("C", "2026-09")) == 60.0, m.get(("C", "2026-09")))
    check("A3 整月无数据的票不产行（C 2026-10 不存在）", ("C", "2026-10") not in m, sorted(m))
    check("A4 只认 qfq（none 的 9 倍价不得混入）", m.get(("A", "2026-11")) == 20.0, m.get(("A", "2026-11")))

    eq = tl._eq_from_long(df)
    # 2026-10：A 15/12-1=+25%，B 90/100-1=-10% ⇒ 均值 +7.5%（C 10 月无行 → 不参与）
    check("A5 等权月收益 = 各票收益的均值（2026-10 = +7.5%）",
          abs(float(eq["2026-10"]) - 0.075) < 1e-9, float(eq.get("2026-10", float("nan"))))
    # 2026-09 是切片首月，没有基期 ⇒ 必须被 dropna 丢掉（与旧实现一致）
    check("A6 首月无基期 ⇒ 不产出（NaN 被丢弃）", "2026-09" not in eq.index, list(eq.index))

    print("== A 反证：切片重建 == 全量重建（重叠月份）==")
    con = sqlite3.connect(str(db))
    df_slice = tl._month_end_closes(con, "2026-09-01")
    con.close()
    eq_slice = tl._eq_from_long(df_slice)
    common = [i for i in eq_slice.index if i in eq.index]
    diff = max([abs(float(eq_slice[i]) - float(eq[i])) for i in common] or [0.0])
    check("A7 切片（date_from=2026-09-01）与全量在重叠月份完全一致",
          bool(common) and diff < 1e-12, {"months": common, "max_diff": diff})

    print("== B 静态：不得回退到 >1200s 的实现 ==")
    src = (BASE / "data" / "traffic_light.py").read_text(encoding="utf-8-sig")
    check("B1 不再出现「单条大 SQL + GROUP BY code, substr(date,1,7)」形态",
          "GROUP BY code, substr(date, 1, 7)" not in src
          and "GROUP BY code, substr(date,1,7)" not in src)
    check("B2 走「按 code 流式」：_codes_qfq + _month_end_closes 且 load_eq 调它",
          ("_codes_qfq" in src) and ("_month_end_closes" in src)
          and ("df = _month_end_closes(con)" in src))
    check("B3 缓存命中分支仍在（同月内不重建）",
          "_eq_cache_fresh" in src and "EQ_PARQUET" in src)
    check("B4 代码路径优先 bar_meta 取代码（4,570 万行上 DISTINCT 太贵）",
          "FROM bar_meta" in src)

    print("== C 真库轻量（只读，样本 3 只 / 2 个月）==")
    bars = tl.BARS_DB
    try:
        con = tl.connect_ro(bars)
        codes = [r[0] for r in con.execute(
            "SELECT code FROM bar_meta WHERE adjust='qfq' ORDER BY code LIMIT 3")]
        t0 = time.time()
        df = tl._month_end_closes(con, "2026-11-01")
        dt = time.time() - t0
        got = {(r.code, r.ym): r.close for r in df.itertuples() if r.code in codes}
        want = {}
        for code in codes:
            for row in con.execute(
                    "SELECT substr(date,1,7) ym, close FROM daily_bar WHERE code=? AND adjust='qfq' "
                    "AND date>='2026-11-01' AND close>0 ORDER BY date", (code,)):
                want[(code, row[0])] = row[1]          # 覆盖式：最后一条即月末
        con.close()
        bad = [(k, got.get(k), want.get(k)) for k in want if abs(float(got.get(k, -1)) - float(want[k])) > 1e-6]
        check("C1 真库：样本票月末收盘 == 该月最后一条日线（覆盖 %d 个 (票,月)，票=%s）"
              % (len(want), ",".join(codes)),
              len(want) >= 4 and not bad, bad[:3])
        check("C2 切片重建耗时 < 60s（实测 1~3s；旧实现 >1200s）", dt < 60.0, "%.2fs" % dt)
    except Exception as e:
        check("C 组（真库只读）", False, "%s: %s" % (type(e).__name__, e))

    print()
    print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
    if FAILS:
        for f in FAILS:
            print("  FAIL:", f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
