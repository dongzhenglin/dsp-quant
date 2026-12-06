# -*- coding: utf-8 -*-
r"""validation/ledger_range_audit.py — ★R101：权威注册表「表 起~止（N 行）」的**批量核对**工具

用法：.venv\Scripts\python.exe -B -X utf8 validation\ledger_range_audit.py
退出码：0 = 无不一致；1 = 有（列出）

★三条预处理（R99→R100 实测把假阳性从 26 清到 1，见边界第 63 条）：
  ① 按议题定列：优先 asof/period/trade_date/date/stat_date/end_date/report_date，避开 HqDate/updated_at/declare/notice；
  ② 粒度分类：行数与登记不同 ⇒ 视为**窗口登记**，跳过判定（别拿全表去比）；
  ③ 日期归一：去分隔符再比（20260930 == 2026-09-30）。
"""
import io
import re
import sqlite3
import sys
from pathlib import Path

DQ = Path(__file__).resolve().parent.parent
SR = DQ.parent / "数据源软件"
PAT = re.compile(r"([A-Za-z_]+)\.db::([A-Za-z_]+)\s+(\d{4}-\d{2}-\d{2})~(\d{4}-\d{2}-\d{2})（([0-9,]+)\s*行）")
PREF = ["as_of", "asof", "period", "trade_date", "date", "stat_date", "end_date", "report_date"]
AVOID = ["hqdate", "updated_at", "created_at", "declare", "notice"]


def pick(cols):
    low = {c.lower(): c for c in cols}
    for p in PREF:
        if p in low:
            return low[p]
    for c in cols:
        cl = c.lower()
        if any(a in cl for a in AVOID):
            continue
        if "date" in cl or "day" in cl or "as_of" in cl or "asof" in cl:
            return c
    return None


def norm(x):
    return re.sub(r"[^0-9]", "", str(x))[:8]


def main():
    txt = io.open(SR / "config/dshquant_map.yaml", encoding="utf-8-sig").read()
    seen, cands = set(), []
    for c in PAT.findall(txt):
        if c not in seen:
            seen.add(c)
            cands.append(c)
    ok = bad = win = skip = 0
    biglist = []
    winlist = []
    badlist = []
    for db, tb, d1, d2, rows in cands:
        n = int(rows.replace(",", ""))
        # R108: big tables are LISTED by default; --big really checks them
        if n > 2_000_000 and ("--big" not in sys.argv):
            biglist.append((db, tb, d1, d2, rows))
            continue
            skip += 1
            continue
        p = DQ / "data" / "cache" / (db + ".db")
        if not p.exists():
            skip += 1
            continue
        c = sqlite3.connect("file:" + p.as_posix() + "?mode=ro", uri=True)
        try:
            cols = [r[1] for r in c.execute("PRAGMA table_info(" + tb + ")").fetchall()]
            col = pick(cols)
            if not col:
                skip += 1
                continue
            cnt = c.execute("SELECT COUNT(*) FROM " + tb).fetchone()[0]
            if cnt != n:
                # ★R103：窗口登记不再「静默跳过」—— 列出登记量 vs 全表量（第 64 条：别把窗口当表规模）
                try:
                    _mn, _mx = c.execute("SELECT MIN(" + col + "), MAX(" + col + ") FROM " + tb).fetchone()
                    winlist.append("%s::%s 登记 %s~%s（%s 行）｜★全表 %s~%s（%s 行）列=%s" % (db, tb, d1, d2, format(n, chr(44)), norm(_mn), norm(_mx), format(cnt, chr(44)), col))
                except Exception:
                    winlist.append("%s::%s 登记 %s~%s（%s 行）｜★全表 %s 行" % (db, tb, d1, d2, format(n, chr(44)), format(cnt, chr(44))))

                win += 1
                continue
            mn, mx = c.execute("SELECT MIN(" + col + "), MAX(" + col + ") FROM " + tb).fetchone()
            if norm(mn) == norm(d1) and norm(mx) == norm(d2):
                ok += 1
            else:
                bad += 1
                badlist.append("%s::%s 登记 %s~%s 实测 %s~%s（列 %s）" % (db, tb, d1, d2, norm(mn), norm(mx), col))
        except Exception:
            skip += 1
        finally:
            c.close()
    print("== 账本范围批扫（%d 条去重登记）==" % len(cands))
    print("  一致 %d ｜ ★不一致 %d ｜ 窗口/行数不同（跳过判定） %d ｜ 其它跳过 %d" % (ok, bad, win, skip))
    if winlist:
        print("  -- 窗口登记（登记量 ≠ 全表量，见边界第 64 条）--")
        for w in winlist:
            print("   ▸ " + w)
    if biglist:
        print("  -- big tables (>2M rows, listed only; add --big to check) --")
        for _d, _t, _a, _b, _r in biglist:
            print("   _ %s::%s declared %s~%s (%s rows)" % (_d, _t, _a, _b, _r))
    for b in badlist:
        print("   ★" + b)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
