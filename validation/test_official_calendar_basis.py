# -*- coding: utf-8 -*-
"""validation/test_official_calendar_basis.py — F 组：官方交易日历「权威依据」守卫 ★2026-10-11

为什么有这个守卫
----------------
`data/trade_calendar.py` 的官方通道此前只有：① adata 联网（深交所 monthList；2026 不在包内 CSV 的
years 列表里 ⇒ 实走 12 次 HTTP / ~2s）② 落库副本（库重建即丢）③ 测试内的锚点。**没有任何一处把
「官方公告的休市区间」钉成判据** ⇒ 有人改日历 / 跑错回填 / 换机器时，只能靠"碰巧联网成功"才发现。

权威依据（本守卫的唯一事实来源；**离线、不联网**）
----------------------------------------------
· 上证公告〔2025〕45号《2026年休市安排》
  https://www.sse.com.cn/disclosure/dealinstruc/closed/c/c_20251222_10802510.shtml
· 深证会〔2025〕481号（与上交所逐日一致，作交叉验证）
  https://www.szse.cn/disclosure/notice/t20251222_618087.html
· 证监会 证监办发〔2025〕130号《关于2026年部分节假日放假和休市安排的通知》
· 可选第二来源：Tushare `trade_cal`（`is_open=1` = 交易日）——**有 token 才比对，无则 SKIP**

用例
----
| 项 | 断言 |
|---|---|
| F1 | 反证：旧 weekday 口径确实把 2026-10-01/02 判成交易日 ⇒ 本守卫**有鉴别力** |
| F2 | 7 段官方休市区间内**每一天** → 非交易日（`is_trading_day` 非 unknown） |
| F3 | 区间外的周一~周五 → 交易日；**全年交易日 = 242** |
| F4 | 落库两表（`trading_calendar` / `trading_calendar_official`）与官方锚点**逐日一致** |
| F5 | 离线权威文件已配置、365 行、**sha256 与 meta 挂钩** |
| F6 | 未覆盖年份（2027-01-04）→ `(None, "unknown")` —— **绝不猜** |
| F7 | Tushare 交叉验证（有 token 才跑；无 token 打印 SKIP） |

运行（离线，无网络）：
    .venv\\Scripts\\python.exe -B -X utf8 validation\\test_official_calendar_basis.py
退出码 0 = 全绿。
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

PASSES: list = []
FAILS: list = []

HOLIDAYS = [
    ("元旦", "2026-01-01", "2026-01-03", "2026-01-05"),
    ("春节", "2026-02-15", "2026-02-23", "2026-02-24"),
    ("清明节", "2026-04-04", "2026-04-06", "2026-04-07"),
    ("劳动节", "2026-05-01", "2026-05-05", "2026-05-06"),
    ("端午节", "2026-06-19", "2026-06-21", "2026-06-22"),
    ("中秋节", "2026-09-25", "2026-09-27", "2026-09-28"),
    ("国庆节", "2026-10-01", "2026-10-07", "2026-10-08"),
]
YEAR = 2026
EXPECT_TRADING_DAYS = 242


def check(label, cond, detail=""):
    (PASSES if cond else FAILS).append(label + (("  | " + str(detail)) if detail else ""))
    print(("  [OK]   " if cond else "  [XX]   ") + label + (("  [" + str(detail) + "]") if detail else ""), flush=True)


def section(t):
    print("", flush=True)
    print("=" * 74, flush=True)
    print(t, flush=True)


def _d8(d: str) -> str:
    return d.replace("-", "")


def holiday_days() -> set:
    out = set()
    for _n, a, b, _r in HOLIDAYS:
        d, e = date.fromisoformat(a), date.fromisoformat(b)
        while d <= e:
            out.add(d.strftime("%Y%m%d")); d += timedelta(days=1)
    return out


def official_expected() -> dict:
    hs = holiday_days()
    exp, d = {}, date(YEAR, 1, 1)
    while d.year == YEAR:
        k = d.strftime("%Y%m%d")
        exp[k] = 1 if (d.weekday() < 5 and k not in hs) else 0
        d += timedelta(days=1)
    return exp


def main() -> int:
    from data import trade_calendar as tc

    exp = official_expected()

    section("F1 反证：旧 weekday 口径确实会把国庆判成交易日（证明本守卫有鉴别力）")
    old = {_d8("2026-10-01"): date(2026, 10, 1).weekday() < 5,
           _d8("2026-10-02"): date(2026, 10, 2).weekday() < 5}
    check("F1a 旧口径把 10-01/10-02 判成交易日（周四/周五）", old["20261001"] and old["20261002"],
          "old=" + str(old))
    now = {k: tc.is_trading_day(k)[0] for k in ("20261001", "20261002")}
    check("F1b 现行实现把它们判成非交易日（与旧口径相反）",
          now["20261001"] is False and now["20261002"] is False, "now=" + str(now))

    section("F2 官方休市区间内每一天 → 非交易日（依据非 unknown）")
    bad, unknown = [], []
    for _n, a, b, _r in HOLIDAYS:
        d, e = date.fromisoformat(a), date.fromisoformat(b)
        while d <= e:
            k = d.strftime("%Y%m%d")
            v, basis = tc.is_trading_day(k)
            if v is None:
                unknown.append(k)
            elif v:
                bad.append(k)
            d += timedelta(days=1)
    check("F2a 休市区间内无交易日（共 %d 天）" % len(holiday_days()), not bad,
          ("误判交易日 " + str(bad[:6])) if bad else "")
    check("F2b 休市区间内无 unknown（依据都已给定）", not unknown,
          ("unknown " + str(unknown[:6])) if unknown else "")

    section("F3 区间外周一~周五 → 交易日；全年 = %d 个" % EXPECT_TRADING_DAYS)
    n_tr, miss, wrong = 0, [], []
    for k, want in sorted(exp.items()):
        v, _basis = tc.is_trading_day(k)
        if want:
            n_tr += 1
            if v is None:
                miss.append(k)
            elif not v:
                wrong.append(k)
    check("F3a 官方规则算出 %d 个交易日" % n_tr, n_tr == EXPECT_TRADING_DAYS, "实际 %d" % n_tr)
    check("F3b 这些交易日全部被判为交易日（无 unknown）", not miss and not wrong,
          "unknown=" + str(miss[:4]) + " 误判=" + str(wrong[:4]))

    section("F4 落库两表与官方锚点逐日一致")
    db = BASE / "data" / "cache" / "sector.db"
    if not db.exists():
        check("F4a sector.db 存在", False, str(db))
    else:
        con = sqlite3.connect(str(db))
        pat = str(YEAR) + "%"
        for t in ("trading_calendar", "trading_calendar_official"):
            try:
                rows = {str(r[0]): int(r[1]) for r in con.execute(
                    "SELECT date, is_trading_day FROM " + t + " WHERE date LIKE ?", (pat,))}
                cmp_keys = [k for k in rows if k in exp]
                diffs = [(k, rows[k], exp[k]) for k in sorted(cmp_keys) if rows[k] != exp[k]]
                check("F4 " + t + "：可比 %d 天，与官方锚点一致" % len(cmp_keys), not diffs,
                      ("不一致 " + str(diffs[:4])) if diffs else "")
            except Exception as exc:                                     # noqa: BLE001
                check("F4 " + t + " 可读", False, str(exc)[:70])
        con.close()

    section("F5 离线权威文件已配置 + 365 行 + sha256 挂钩")
    fp = tc.official_file()
    check("F5a 已配置离线权威文件（official_file 非空）", bool(fp), str(fp))
    if fp:
        p = Path(fp)
        check("F5b 文件存在", p.exists(), str(p))
        if p.exists():
            txt = p.read_text(encoding="utf-8-sig")
            lines = [l for l in txt.splitlines() if l.strip()]
            check("F5c 行数 = 表头 1 + 数据 365（实际 %d）" % len(lines), len(lines) == 366)
            meta_p = p.with_suffix(".meta.json")
            if meta_p.exists():
                meta = json.loads(meta_p.read_text(encoding="utf-8"))
                sha = hashlib.sha256(txt.encode("utf-8")).hexdigest()
                check("F5d sha256 与 meta 挂钩（防篡改）", meta.get("sha256") == sha, "sha=" + sha[:16])
                check("F5e meta 记录交易日数 = %d" % EXPECT_TRADING_DAYS,
                      meta.get("trading_days") == EXPECT_TRADING_DAYS, str(meta.get("trading_days")))
                urls = json.dumps(meta.get("basis", {}), ensure_ascii=False)
                check("F5f meta 含官方出处（sse.com.cn 公告 URL）", "sse.com.cn" in urls)
            else:
                check("F5d meta 文件存在", False, str(meta_p))
            check("F5g 本进程离线锁定（不再联网取官方表）", tc.offline_locked() is True)

    section("F6 未覆盖年份 → unknown（绝不猜）")
    v27 = tc.is_trading_day("2027-01-04")
    check("F6a 2027-01-04 → (None, unknown)", v27[0] is None and v27[1] == "unknown", str(v27))

    section("F7 Tushare trade_cal 交叉验证（可选；无 token 则 SKIP）")
    tok = os.environ.get("TUSHARE_TOKEN") or ""
    if not tok:
        print("  [SKIP] 未配置 TUSHARE_TOKEN ⇒ 跳过（不联网、不计入 PASS/FAIL）", flush=True)
        print("         启用方式：set TUSHARE_TOKEN=<你的token> 后重跑本守卫", flush=True)
    else:
        try:
            import tushare as ts
            pro = ts.pro_api(tok)
            df = pro.trade_cal(exchange="SSE", start_date="20260101", end_date="20261231", is_open="1")
            got = {str(x).replace("-", "") for x in df["cal_date"].tolist()}
            want = {k for k, v in exp.items() if v}
            extra, missing = sorted(got - want), sorted(want - got)
            check("F7a Tushare 交易日数 = %d" % len(got), len(got) == EXPECT_TRADING_DAYS, "实际 %d" % len(got))
            check("F7b 与官方锚点逐日一致", not extra and not missing,
                  "多=" + str(extra[:4]) + " 少=" + str(missing[:4]))
        except Exception as exc:                                          # noqa: BLE001
            check("F7 Tushare 比对可执行", False, str(exc)[:90])

    print("", flush=True)
    print("=" * 74, flush=True)
    print("F 组：PASS %d / FAIL %d" % (len(PASSES), len(FAILS)), flush=True)
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())