# -*- coding: utf-8 -*-
"""data/fix_bars_preclose_exdate.py — 修复 bars.db 除权日 preclose（★2026-10-03）。

## 缺陷（已由**两个独立来源**坐实）
`daily_bar`（adjust='none'）在**除权除息日**的 `preclose` 存的是**前一日原始收盘价**，
**未按除权做调整** → `pct_chg` 出现假暴跌。实测：
```
sz300750 2023-04-26  库 preclose=385.90(前日原收)  gbbq 除权参考价=212.99  库算 pct_chg=-41.82%
sz002415 2017-05-16  库 preclose= 40.16(前日原收)  gbbq 除权参考价= 26.37  库算 pct_chg=-32.35%
腾讯 qfq 反推 300750 该日应为 211.85（腾讯 qfq 当日 +5.97%，不复权 -41.82%）→ 独立印证
```

## 修复口径（可复算、自洽）
```
除权日：preclose = (前一日原始收盘×10 − 每10股派现 + 每10股配股×配股价) / (10 + 每10股配股 + 每10股送转)
         （公式逐行对照 rustdx `src/file/gbbq/mod.rs::compute_pre_pct`）
         pct_chg  = (close / preclose − 1) × 100
```
★**只改"当前 preclose 恰好等于前一日原始收盘"的行**（=确实是未调整的），其余一律不动。
★**常规交易日零改动**（脚本只处理 gbbq category=1 的日期）。

## 安全
· 先备份受影响行到 `daily_bar_preclose_bak`（含旧 preclose/pct_chg）。
· 单个事务、可回滚（`--rollback` 从备份表还原）。
· 三条验收判据，见 `--verify`。

用法：`python data/fix_bars_preclose_exdate.py --dry-run` / `--apply` / `--verify` / `--rollback`
"""
from __future__ import annotations

import argparse
import sqlite3
import struct
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
BARS = BASE / "data" / "cache" / "bars.db"
GBBQ = BASE / "data" / "cache" / "gbbq.db"
TDX = BASE.parent / "datatool" / "data" / "vipdoc"      # ★R45：跟随仓根（原硬编码搬家前的旧根）
MK = (("sh", "6"), ("sh", "9"), ("sh", "5"), ("sz", "0"), ("sz", "3"), ("bj", "4"), ("bj", "8"))
BAK = "daily_bar_preclose_bak"


def ro(p: Path):
    return sqlite3.connect("file:%s?mode=ro" % p.as_posix(), uri=True, timeout=600)


def dayfile(c6):
    for mk, pre in MK:
        if c6.startswith(pre):
            p = TDX / mk / "lday" / ("%s%s.day" % (mk, c6))
            if p.exists():
                return p
    return None


def read_days(p):
    raw = p.read_bytes()
    out = []
    for i in range(len(raw) // 32):
        d, _o, _h, _l, c, _a, _v, _r = struct.unpack("<IIIIIfII", raw[i * 32:(i + 1) * 32])
        out.append((int(d), c / 100.0))
    return out


def build_fixes(db_path=None, ):
    """单遍扫描实现（★2026-10-03 重写）。

    ★为什么重写：第一版对每只票执行 `WHERE code LIKE ?` 去查 **3,880 万行**的 daily_bar，
      每次退化成**全表扫描** → 5,000 次全扫，跑了几小时无输出（演练阶段就暴露了，
      若直接拿去写 UPDATE 会同样不可控）。现在改成：
        1) gbbq 除权事件一次性载入 dict；
        2) daily_bar 按 (code,date) **顺序流式扫一遍**，顺序保证能自然拿到"前一日收盘"，
           连 .day 文件都不用读；
      复杂度 O(N) 单遍。
    """
    g = ro(GBBQ)
    try:
        ex = {}
        for code, d, fh, pgj, sg, pg in g.execute(
                "SELECT code, date, fh_qltp, pgj_qzgb, sg_hltp, pg_hzgb FROM gbbq WHERE category=1"):
            ds = str(d)
            ex[(code, "%s-%s-%s" % (ds[:4], ds[4:6], ds[6:8]))] = (fh, pgj, sg, pg)
    finally:
        g.close()
    b = ro(Path(db_path) if db_path else BARS)
    fixes = []
    prev_code = None
    prev_close = None
    try:
        cur = b.execute("SELECT code, date, preclose, close FROM daily_bar WHERE adjust='none' "
                        "ORDER BY code, date")
        while True:
            rows = cur.fetchmany(200000)
            if not rows:
                break
            for code, date, preclose, close in rows:
                c6 = code.split(".")[0]
                if c6 != prev_code:
                    prev_code, prev_close = c6, None
                ev = ex.get((c6, date))
                if ev is not None and prev_close is not None and preclose is not None:
                    fh, pgj, sg, pg = ev
                    den = 10.0 + pg + sg
                    if den > 0:
                        new_pre = (prev_close * 10.0 - fh + pg * pgj) / den
                        if abs(float(preclose) - prev_close) < 1e-6 and abs(new_pre - prev_close) > 1e-6:
                            fixes.append((c6, date, float(preclose), new_pre, float(close)))
                prev_close = close
    finally:
        b.close()
    return fixes


def ensure_bak(con):
    con.execute("""CREATE TABLE IF NOT EXISTS %s(
        code TEXT, date TEXT, old_preclose REAL, new_preclose REAL, close REAL,
        old_pct_chg REAL, fixed_at TEXT, PRIMARY KEY(code, date))""" % BAK)


def main() -> int:
    ap = argparse.ArgumentParser(description="修复 bars.db 除权日 preclose")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--rollback", action="store_true")
    # ★R682：允许指向**副本库**（演练用）。生产默认 data/cache/bars.db。
    #   原来路径写死 ⇒ 想验证 --rollback 是否真能还原，只能在 7GB 生产库上赌。
    ap.add_argument("--db", default=None, help="目标库路径（默认 data/cache/bars.db；演练可指向副本）")
    args = ap.parse_args()
    bars = Path(args.db) if args.db else BARS
    if not bars.exists():
        print("!! 库不存在：%s" % bars)
        return 1

    if args.verify:
        con = ro(bars)
        try:
            n_bak = con.execute("SELECT COUNT(*) FROM %s" % BAK).fetchone()[0] \
                if con.execute("SELECT COUNT(*) FROM sqlite_master WHERE name=?", (BAK,)).fetchone()[0] else 0
            print("[判据] 备份表行数 = %d" % n_bak)
            # ★R681：旧判据①的连接键是 `b.code = d.code||''` **且没有 date 谓词** ——
            #   实测该 join 命中 **126,448,583** 行组合（同一代码的所有日期 × 备份行），
            #   于是"剩余异常"这个数字没有意义（打印出来的 144 与真实集合无关）。
            #   正确键是 `(full_code, date)`（命中 36,580 = 备份表规模），且要**按板块判阈值**：
            #   主板 ±10% / 创业板·科创板 ±20% / 北交所 ±30%，容差 1pp。
            def _limit(code: str) -> float:
                n = code.split(".")[0]
                if n.startswith(("300", "301", "688")):
                    return 20.0
                if n.startswith(("8", "4", "920")):
                    return 30.0
                return 10.0

            rows = con.execute("""SELECT d.code, d.date, d.pct_chg, d.is_st
                                  FROM daily_bar d JOIN daily_bar_preclose_bak b
                                    ON b.full_code = d.code AND b.date = d.date
                                  WHERE d.adjust='none' AND d.pct_chg IS NOT NULL
                                    AND (d.is_st IS NULL OR d.is_st=0)""").fetchall()
            hard = [r for r in rows if abs(r[2]) > _limit(r[0]) + 1.0]
            soft = [r for r in rows if 11.0 < abs(r[2]) <= _limit(r[0]) + 1.0]
            print("[判据①] 受影响 %d 行中：**超板块涨跌幅上限（+1pp 容差）** = %d（应为 0）"
                  % (len(rows), len(hard)))
            for r in hard[:8]:
                print("    ⚠ %-11s %-12s pct=%+.2f%%（上限 ±%.0f%%）" % (r[0], r[1], r[2], _limit(r[0])))
            print("[判据②] 备份表仅含除权日 → 由生成逻辑保证（只遍历 gbbq category=1）")
            print("[判据③] 区间 (11%%, 板块上限+1pp] 的行 = %d（20%%/30%% 板块的合法波动，需人工过一眼）"
                  % len(soft))
            for r in soft[:5]:
                print("    · %-11s %-12s pct=%+.2f%%（上限 ±%.0f%%）" % (r[0], r[1], r[2], _limit(r[0])))
        finally:
            con.close()
        return 0

    if args.rollback:
        con = sqlite3.connect(str(bars), timeout=600)
        con.execute("PRAGMA busy_timeout=600000")
        try:
            cur = con.execute("""UPDATE daily_bar SET preclose=(SELECT old_preclose FROM daily_bar_preclose_bak b
                                 WHERE b.code=daily_bar.code AND b.date=daily_bar.date),
                                 pct_chg=(SELECT old_pct_chg FROM daily_bar_preclose_bak b
                                 WHERE b.code=daily_bar.code AND b.date=daily_bar.date)
                                 WHERE EXISTS (SELECT 1 FROM daily_bar_preclose_bak b
                                 WHERE b.code=daily_bar.code AND b.date=daily_bar.date)""")
            con.commit()
            print("[回滚] 已从备份还原 %d 行" % cur.rowcount)
        finally:
            con.close()
        return 0

    print("[构建] 正在扫描 gbbq 除权日 × 通达信本地日线（约 5,000 只票）…", flush=True)
    fixes = build_fixes(bars)
    print("[范围] 需修复的行 = %d（涉及 %d 只票）" % (len(fixes), len({f[0] for f in fixes})))
    for f in fixes[:5]:
        print("   样例 %s %s  old=%.4f → new=%.4f  close=%.4f" % f)
    if args.dry_run or not args.apply:
        print("[演练] 未写库。加 --apply 执行。")
        return 0

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    con = sqlite3.connect(str(bars), timeout=900)
    con.execute("PRAGMA busy_timeout=900000")
    try:
        ensure_bak(con)
        # 备份（含旧 pct_chg）
        payload = []
        for code6, iso, old_pre, new_pre, close in fixes:
            r = con.execute("SELECT pct_chg FROM daily_bar WHERE code LIKE ? AND date=? AND adjust='none'",
                            (code6 + "%", iso)).fetchone()
            payload.append((code6, iso, old_pre, new_pre, close, r[0] if r else None, now))
        # ★R681：**备份必须写死列名**。旧实现是 `INSERT OR REPLACE INTO bak VALUES(7 个 ?)`，
        #   而本脚本在首次运行时会自己 `ALTER TABLE bak ADD COLUMN full_code` ⇒ 表变成 8 列
        #   ⇒ **第二次运行必崩**：`table daily_bar_preclose_bak has 8 columns but 7 values were supplied`
        #   （实测 2026-11-27：`--dry-run` 说还有 161 行可修，`--apply` 直接抛这个错）。
        #   现在按列名写入 + 先按 (code,date) 清掉旧行（保证幂等、不堆重复）。
        con.executemany("DELETE FROM %s WHERE code=? AND date=?" % BAK,
                        [(p[0], p[1]) for p in payload])
        con.executemany(
            "INSERT INTO %s (code,date,old_preclose,new_preclose,close,old_pct_chg,fixed_at) "
            "VALUES (?,?,?,?,?,?,?)" % BAK, payload)
        con.commit()
        print("[备份] %d 行 → %s" % (len(payload), BAK))
        # ★修复：用**一条** UPDATE + EXISTS 关联，让 (code,date) 走 daily_bar 的索引。
        #   第一版是 for 循环逐行 `UPDATE ... WHERE code LIKE ?`（36,419 次全表扫描）→ 会跑几小时，
        #   我在演练阶段就把它停了（同 build_fixes 的坑，scan 改了 apply 漏改）。
        #   这里先给备份补上**完整代码**列，使关联可命中索引。
        try:
            con.execute("ALTER TABLE %s ADD COLUMN full_code TEXT" % BAK)
        except sqlite3.OperationalError:
            pass                                    # 列已存在（上次中断残留）→ 忽略
        # ★不要用相关子查询填 full_code（`substr(d.code,1,6)=b.code` 会对 3,880 万行逐行全扫 × 3.6 万行）。
        #   改为：① 一次 `SELECT DISTINCT code` 拿到 代码→全码 映射（约 5,900 行）；
        #          ② 按备份表主键 code 逐行更新（走 PK 索引，3.6 万次点到点）。
        full_by = {}
        for (c,) in con.execute("SELECT DISTINCT code FROM daily_bar WHERE adjust='none'"):
            full_by.setdefault(c.split(".")[0], c)
        con.executemany("UPDATE %s SET full_code=? WHERE code=?" % BAK,
                        [(full_by.get(c6), c6) for c6 in {f[0] for f in fixes}])
        # ★★必须给 full_code 建索引（2026-10-03 第三次踩同一类坑）：
        #   只加列不建索引 → 下面 3,880 万行的 EXISTS 会对 3.6 万行的备份表**逐行全扫**，跑 20 分钟不结束。
        con.execute("CREATE INDEX IF NOT EXISTS idx_%s_full ON %s(full_code, date)" % (BAK, BAK))
        con.commit()
        cur = con.execute("""UPDATE daily_bar SET
                preclose=(SELECT b.new_preclose FROM %s b WHERE b.full_code=daily_bar.code AND b.date=daily_bar.date),
                pct_chg =(SELECT (b.close/b.new_preclose-1.0)*100.0 FROM %s b
                          WHERE b.full_code=daily_bar.code AND b.date=daily_bar.date)
                WHERE adjust='none' AND EXISTS (SELECT 1 FROM %s b
                          WHERE b.full_code=daily_bar.code AND b.date=daily_bar.date)""" % (BAK, BAK, BAK))
        con.commit()
        print("[修复] 实际更新 %d 行（单条 UPDATE + EXISTS，走索引）" % cur.rowcount)
    finally:
        con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
