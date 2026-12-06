# -*- coding: utf-8 -*-
r"""data/fix_preclose_c4.py — ★R734：修复审计 C4「涨跌幅超限」剩余的 preclose 口径脏行

## 现场（2026-12-02 审计 97.1：C4 仍 55 行 WARN）
`risk/data_audit.py` 的 C4 在「按板块限价 +11pp 容差、上市/复牌 5 日豁免、涨跌停制度 1996-12-16 起」之后
仍报 55 行超限，样本 `000691.SZ@1997-07-02:123%`、`600268.SH@2010-05-06:82%`、`688110.SH@2026-10-12:-37%`。

## 三分类（逐行核对后）
| 类 | 数量 | 判据 | 改法 |
|---|---|---|---|
| A `prev_ok` | 40 | `close/前一条真实收盘` 在板块限价内（±0.6pp）⇒ 当天没有真实暴涨，`preclose` 脏 | `preclose=prev_close`，`pct=(close/prev-1)*100` |
| B `qfq_ok` | 12 | 前一条也超限（真实除权），但 `qfq` 当日涨跌在限价内 | `preclose=close/(1+qfq_pct/100)`，`pct=qfq_pct` |
| C `hfq_ok` | 3 | 同上但 qfq 也没调整（2026-10 新除权事件），`hfq` 调整正确 | 用 `hfq_pct` 回推 `preclose` |
| D `manual` | 1 | `000564.SZ@2021-12-31`：重整缩股复牌（raw 4.28→1.71，qfq/hfq +27.6/27.8%） | **不改数**，登记为 `c4_registered_events` 真实事件 |

★为什么不沿用 `fix_preclose_outliers.py` 的 8% 阈值：那条是"无 qfq 时更保守"，把 1997 年
**正好跌停 −10%** 的合法行排除了（例 000007.SZ@1997-07-02：prev 26.50 → close 23.85 = −10.0%，
而 preclose 写成 11.01 ⇒ +116.6%）。涨跌停 1996-12-16 起实施，故 A 类按**板块限价 +0.6pp** 判定。

## 用法
    python data/fix_preclose_c4.py                 # dry-run（默认，只打印）
    python data/fix_preclose_c4.py --apply         # 真改（先备份 CSV）
    python data/fix_preclose_c4.py --apply --json
"""
from __future__ import annotations

import argparse
import csv
import json
import sqlite3
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
try:
    from data.cache import CACHE_DIR
except Exception:                                                # pragma: no cover
    CACHE_DIR = BASE / "data" / "cache"
BARS_DB = Path(CACHE_DIR) / "bars.db"
LOGS = BASE / "logs"
LIM_BASE = 21.0                    # 与 data_audit.price_limit_over 对齐
TOL = 0.6                          # 板块限价容差（pp）


def _lim(code: str, date: str) -> float:
    b = code.split(".")[0]
    if b.startswith(("920", "8", "4")):
        return 30.0
    if b.startswith(("300", "301")) and date >= "2020-08-24":
        return 20.0
    if b.startswith(("688", "689")) and date >= "2019-07-22":
        return 20.0
    return 10.0


def _registered() -> set:
    """已登记的真实事件（data_audit 默认 + params.yaml）：这些行**不改数**。"""
    keys = {"000776.SZ@2010-05-07"}
    try:
        import yaml
        cfg = yaml.safe_load((BASE / "config" / "params.yaml").read_text(encoding="utf-8")) or {}
        for it in ((cfg.get("data_audit") or {}).get("c4_registered_events") or []):
            k = str(it).partition(":")[0].strip()
            if k:
                keys.add(k)
    except Exception:
        pass
    return keys


def _candidates(cur) -> list:
    rows = cur.execute(
        "SELECT code,date,pct_chg,preclose,close,volume FROM daily_bar "
        "WHERE adjust='none' AND date>='1996-12-17' AND abs(pct_chg)>? AND preclose>=0.05 AND volume>0",
        (LIM_BASE,)).fetchall()
    out = []
    for c, d, p, pre, close, vol in rows:
        L = _lim(c, d)
        if abs(p) <= L + 11.0:
            continue
        d5 = (datetime.strptime(d, "%Y-%m-%d") - timedelta(days=5)).strftime("%Y-%m-%d")
        n, prev = cur.execute(
            "SELECT (SELECT COUNT(*) FROM daily_bar WHERE code=? AND adjust='none' AND date<? AND volume>0),"
            "       (SELECT MAX(date) FROM daily_bar WHERE code=? AND adjust='none' AND date<? AND volume>0)",
            (c, d, c, d)).fetchone()
        if not (int(n or 0) >= 10 and str(prev or "") >= d5):
            continue
        out.append((c, d, p, pre, close, prev, L))
    return out


def classify(cur, cands: list) -> list:
    plans = []
    registered = _registered()
    for c, d, p, pre, close, prev, L in cands:
        if f"{c}@{d}" in registered:
            plans.append({"code": c, "date": d, "kind": "registered", "new_pre": None,
                          "new_pct": None, "old_pct": p, "old_pre": pre})
            continue
        pc = cur.execute("SELECT close FROM daily_bar WHERE code=? AND date=? AND adjust='none' AND volume>0",
                         (c, prev)).fetchone()
        prev_ret = (close / float(pc[0]) - 1) * 100 if pc and pc[0] else None
        q = cur.execute("SELECT pct_chg FROM daily_bar WHERE code=? AND date=? AND adjust='qfq'",
                        (c, d)).fetchone()
        h = cur.execute("SELECT pct_chg FROM daily_bar WHERE code=? AND date=? AND adjust='hfq'",
                        (c, d)).fetchone()
        qp = float(q[0]) if q and q[0] is not None else None
        hp = float(h[0]) if h and h[0] is not None else None
        if prev_ret is not None and abs(prev_ret) <= L + TOL:
            plans.append({"code": c, "date": d, "kind": "prev_ok", "new_pre": float(pc[0]),
                          "new_pct": prev_ret, "old_pct": p, "old_pre": pre})
        elif qp is not None and abs(qp) <= L + TOL:
            plans.append({"code": c, "date": d, "kind": "qfq_ok",
                          "new_pre": close / (1 + qp / 100), "new_pct": qp,
                          "old_pct": p, "old_pre": pre})
        elif hp is not None and abs(hp) <= L + TOL:
            plans.append({"code": c, "date": d, "kind": "hfq_ok",
                          "new_pre": close / (1 + hp / 100), "new_pct": hp,
                          "old_pct": p, "old_pre": pre})
        else:
            plans.append({"code": c, "date": d, "kind": "manual", "new_pre": None,
                          "new_pct": None, "old_pct": p, "old_pre": pre})
    return plans


def _fix_qfq_from_none(cur, plans, logs: Path, since: str = "2025-01-01") -> int:
    """修 qfq 序列**未重锚**的除权事件：qfq 当日涨跌超限、而 hfq 当日涨跌正常。

    与 `reanchor_qfq_events.py` 同语义（k = 除权参考价 / 前收，把 `date < ex` 的 qfq OHLC ×k），
    区别：事件识别用 **hfq 口径**（该脚本只读 qfq，遇到 qfq preclose 也未调整时会 k=1 跳过）。
    """
    n = 0
    rows_log = []
    cands = cur.execute(
        "SELECT code,date,pct_chg,close FROM daily_bar WHERE adjust='qfq' AND date>=? "
        "AND abs(pct_chg)>? AND preclose>=0.05 AND volume>0", (since, LIM_BASE)).fetchall()
    for c, d, qp, qclose in cands:
        L = _lim(c, d)
        if abs(qp) <= L + 11.0:
            continue
        h = cur.execute("SELECT pct_chg FROM daily_bar WHERE code=? AND date=? AND adjust='hfq'",
                        (c, d)).fetchone()
        if not h or h[0] is None or abs(float(h[0])) > L + TOL:
            continue
        hp = float(h[0])
        prev = cur.execute("SELECT date,close FROM daily_bar WHERE code=? AND adjust='qfq' "
                           "AND date<? ORDER BY date DESC LIMIT 1", (c, d)).fetchone()
        if not prev or not prev[1] or float(prev[1]) <= 0:
            continue
        k = (float(qclose) / (1 + hp / 100)) / float(prev[1])
        if not (0.2 < k < 5.0):
            continue
        nrows = cur.execute("SELECT COUNT(*) FROM daily_bar WHERE code=? AND adjust='qfq' AND date<?",
                            (c, d)).fetchone()[0]
        cur.execute(
            "UPDATE daily_bar SET close=close*?, open=open*?, high=high*?, low=low*?, preclose=preclose*? "
            "WHERE code=? AND adjust='qfq' AND date<?", (k, k, k, k, k, c, d))
        cur.execute(
            "UPDATE daily_bar SET preclose=?, pct_chg=? WHERE code=? AND date=? AND adjust='qfq'",
            (round(float(qclose) / (1 + hp / 100), 6), round(hp, 6), c, d))
        rows_log.append([c, d, round(k, 6), prev[0], prev[1], nrows, qp, hp])
        n += 1
    if rows_log:
        logs.mkdir(parents=True, exist_ok=True)
        bak = logs / ("fix_c4_qfq_reanchor_%s.csv" % datetime.now().strftime("%Y%m%d_%H%M%S"))
        with open(bak, "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(["code", "ex_date", "k", "prev_date", "prev_none_close", "rows_rescaled",
                        "old_qfq_pct", "new_qfq_pct"])
            w.writerows(rows_log)
        print("qfq 重锚备份 →", bak)
    return n


def main() -> int:
    ap = argparse.ArgumentParser(description="修复审计 C4 的 preclose 脏行")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--fix-qfq", action="store_true",
                    help="顺带修 qfq 序列未重锚的除权事件（用 hfq 口径反推，先备份 CSV）")
    ap.add_argument("--qfq-since", default="2025-01-01",
                    help="--fix-qfq 的扫描起点（默认 2025-01-01；策略窗口 2019+ 可用 2019-01-01）")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    t0 = time.time()
    con = sqlite3.connect(str(BARS_DB), timeout=300)
    con.execute("PRAGMA busy_timeout=300000")
    cur = con.cursor()
    try:
        plans = classify(cur, _candidates(cur))
        _by = {}
        for p in plans:
            _by[p["kind"]] = _by.get(p["kind"], 0) + 1
        print("候选 %d：%s" % (len(plans), _by))
        for p in plans[:8]:
            print("  %-11s %-10s %-8s pct %8.1f -> %8.1f  pre %8.3f -> %s" % (
                p["code"], p["date"], p["kind"], p["old_pct"],
                p["new_pct"] if p["new_pct"] is not None else float("nan"),
                p["old_pre"], "%.4f" % p["new_pre"] if p["new_pre"] is not None else "-"))
        fixable = [p for p in plans if p["kind"] not in ("manual", "registered")]
        skipped = [p for p in plans if p["kind"] in ("manual", "registered")]
        if not a.apply:
            print("dry-run：未写库（--apply 才改；预计改 %d 行，跳过 manual/registered %d 行）"
                  % (len(fixable), len(skipped)))
            return 0
        if fixable:
            LOGS.mkdir(parents=True, exist_ok=True)
            bak = LOGS / ("fix_preclose_c4_%s.csv" % datetime.now().strftime("%Y%m%d_%H%M%S"))
            with open(bak, "w", encoding="utf-8", newline="") as f:
                w = csv.writer(f)
                w.writerow(["code", "date", "kind", "old_preclose", "new_preclose", "old_pct", "new_pct"])
                for p in fixable:
                    w.writerow([p["code"], p["date"], p["kind"], p["old_pre"], p["new_pre"],
                                p["old_pct"], p["new_pct"]])
            print("备份 →", bak)
            con.execute("BEGIN IMMEDIATE")
            n = 0
            for p in fixable:
                cur.execute(
                    "UPDATE daily_bar SET preclose=?, pct_chg=? WHERE code=? AND date=? AND adjust='none'",
                    (round(p["new_pre"], 6), round(p["new_pct"], 6), p["code"], p["date"]))
                n += cur.rowcount
            con.commit()
            print("已更新 %d 行" % n)
        # 复检
        plans2 = classify(cur, _candidates(cur))
        print("复检：剩余 %d（manual %d）" % (
            len(plans2), sum(1 for p in plans2 if p["kind"] == "manual")))

        # ── 可选：修 qfq 未重锚的除权事件（仅 hfq_ok 类；用 none 的 k 反推）──
        qfq_fixed = 0
        if a.fix_qfq:
            qfq_fixed = _fix_qfq_from_none(cur, plans, LOGS, since=a.qfq_since)
            con.commit()
            print("qfq 重锚：%d 只（详见日志）" % qfq_fixed)
        if a.json:
            print(json.dumps({"before": _by, "fixed": len(fixable),
                              "remaining": len(plans2), "elapsed": round(time.time() - t0, 1)},
                             ensure_ascii=False))
        return 0
    finally:
        con.close()


if __name__ == "__main__":
    sys.exit(main())
