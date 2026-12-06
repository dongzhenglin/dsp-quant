# -*- coding: utf-8 -*-
r"""strategy/selection_shadow.py — DSH-Select 2.0 影子盘（reference vs buy）

目的：P1 的 `c0.mode=buy`（槽位 14/3/3 + 预算权重 + Top5）不能只靠单日 A/B 证明。
本模块每天记录**同一日期、同一候选源、同一硬排除**下的两套计划：

  · reference：P0 行为（C0 只参考；Pitch+机器池进清单）
  · buy      ：P1 行为（C0 进清单；按预算分槽位/权重；Top5 建议）

然后用真实行情计算 T+1 / T+5 / T+20 的前瞻收益（等权，不含成本），
为「4 周影子盘」提供可复算账本。

数据：
  output/selection_shadow/shadow_YYYYMMDD.json   每日快照（两套计划 + 差异）
  output/selection_shadow/ledger.jsonl           追加台账（一行/次记录）
  output/selection_shadow/evaluation.json        前瞻收益（T+1/5/20）

用法：
  python strategy/selection_shadow.py --record          # 记录今天（两套计划）
  python strategy/selection_shadow.py --eval            # 算已到期的前瞻收益
  python strategy/selection_shadow.py --status          # 看影子盘状态/汇总
  python strategy/selection_shadow.py --record --date 2026-12-03
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data.cache import CACHE_DIR as _CACHE_DIR          # noqa: E402
from data.ro_connect import connect_ro                 # noqa: E402

SHADOW_DIR = BASE / "output" / "selection_shadow"
LEDGER = SHADOW_DIR / "ledger.jsonl"
EVAL_JSON = SHADOW_DIR / "evaluation.json"
HORIZONS = (1, 5, 20)
BARS_DB = _CACHE_DIR / "bars.db"


# ============================================================
# 纯函数（可单测）
# ============================================================
def compute_forward(codes, start_prices: dict, end_prices: dict, min_cov: float = 0.5):
    """等权前瞻收益：只算两端都有价的代码；覆盖 < min_cov 返回 None。"""
    rets = []
    for c in codes or []:
        a = start_prices.get(c)
        b = end_prices.get(c)
        if a and b and a > 0:
            rets.append(b / a - 1.0)
    if not codes:
        return None
    if len(rets) < max(1, int(len(codes) * float(min_cov))):
        return None
    return sum(rets) / len(rets)


def _code_set(seq) -> set:
    out = set()
    for x in (seq or []):
        c = x.get("code") if isinstance(x, dict) else x
        if c:
            out.add(str(c))
    return out


def diff_plans(ref: dict, buy: dict) -> dict:
    """两套计划差异：清单重叠/独有 + Top5 重叠。"""
    a = _code_set(ref.get("codes"))
    b = _code_set(buy.get("codes"))
    t5a = _code_set(ref.get("top5"))
    t5b = _code_set(buy.get("top5"))
    return {
        "overlap": sorted(a & b),
        "only_reference": sorted(a - b),
        "only_buy": sorted(b - a),
        "top5_overlap": sorted(t5a & t5b),
        "top5_ref_only": sorted(t5a - t5b),
        "top5_buy_only": sorted(t5b - t5a),
    }


def summarize(rows: list) -> dict:
    """把 evaluation 行按 horizon 汇总（收益/超额/胜率）。"""
    out = {}
    for h in sorted({int(r.get("horizon")) for r in rows if r.get("horizon") is not None}):
        sub = [r for r in rows if int(r.get("horizon")) == h]
        def _mean(k):
            vs = [float(r[k]) for r in sub if r.get(k) is not None]
            return round(sum(vs) / len(vs), 4) if vs else None
        def _win(k):
            vs = [float(r[k]) for r in sub if r.get(k) is not None]
            return round(sum(1 for v in vs if v > 0) / len(vs), 3) if vs else None
        out[str(h)] = {
            "n": len(sub),
            "reference": _mean("reference_ret"),
            "buy": _mean("buy_ret"),
            "bench": _mean("bench_ret"),
            "reference_excess": _mean("reference_excess"),
            "buy_excess": _mean("buy_excess"),
            "buy_win": _win("buy_excess"),
        }
    return out


# ============================================================
# 行情
# ============================================================
_CAL = {"dates": None}


def _calendar() -> list:
    if _CAL["dates"] is None:
        con = connect_ro(BARS_DB, timeout=60)
        try:
            _CAL["dates"] = [r[0] for r in con.execute(
                "SELECT DISTINCT date FROM daily_bar WHERE adjust='qfq' ORDER BY date")]
        finally:
            con.close()
    return _CAL["dates"]


def _prices_at(codes: list, date: str) -> dict:
    """{code: close}（qfq；只取有价的）。"""
    cs = [str(c) for c in (codes or []) if c]
    if not cs or not date:
        return {}
    con = connect_ro(BARS_DB, timeout=60)
    try:
        ph = ",".join("?" * len(cs))
        rows = con.execute(
            f"SELECT code, close FROM daily_bar WHERE adjust='qfq' AND date=? "
            f"AND code IN ({ph})", (str(date), *cs)).fetchall()
    finally:
        con.close()
    return {r[0]: float(r[1]) for r in rows if r[1]}


def _bench_ret(start: str, end: str):
    con = connect_ro(BARS_DB, timeout=60)
    try:
        rows = dict(con.execute(
            "SELECT date, close FROM daily_bar WHERE code='SH.000300' AND adjust='none' "
            "AND date IN (?,?)", (str(start), str(end))).fetchall())
    finally:
        con.close()
    a, b = rows.get(str(start)), rows.get(str(end))
    return (b / a - 1.0) if (a and b and a > 0) else None


# ============================================================
# 两套计划
# ============================================================
_CFG_TPL = """version: 1
enabled: true
mode: active
channels:
  c0_turn_low: {{enabled: true, budget: 0.60, top_n: 20, mode: {c0mode}}}
  c1_orthogonal: {{enabled: true, budget: 0.15, max_names: 15}}
  c3_pitch: {{enabled: true, budget: 0.20, max_names: 3}}
hard_exclusions: {{st: true, delisted: true, beneish_high: true, fake_signal_block: true}}
construction: {{allow_stratified_fallback: false, max_candidates: 20}}
"""


def _run_plan(c0mode: str, date: str | None = None, capital: float = 200000) -> dict:
    cfg_dir = Path(tempfile.mkdtemp(prefix=f"sel_shadow_{c0mode}_"))
    cfgp = cfg_dir / "selection_protocol.yaml"
    cfgp.write_text(_CFG_TPL.format(c0mode=c0mode), encoding="utf-8")
    old = os.environ.get("DSQ_SELECTION_CONFIG")
    os.environ["DSQ_SELECTION_CONFIG"] = str(cfgp)
    try:
        from report.daily_signal import generate
        d = generate(date, float(capital))
    finally:
        if old is None:
            os.environ.pop("DSQ_SELECTION_CONFIG", None)
        else:
            os.environ["DSQ_SELECTION_CONFIG"] = old
        shutil.rmtree(cfg_dir, ignore_errors=True)
    sp = d.get("selection_protocol") or {}
    return {
        "plan": c0mode,
        "date": d.get("date"),
        "n_hold": d.get("n_hold"),
        "codes": [h.get("code") for h in (d.get("hold_plan") or [])],
        "channels": [h.get("channel") for h in (d.get("hold_plan") or [])],
        "weights": {h.get("code"): h.get("weight_pct") for h in (d.get("hold_plan") or [])},
        "top5": sp.get("top5") or [],
        "budget_enforced": bool(sp.get("budget_enforced")),
        "slots": sp.get("channel_slots") or {},
        "excluded_n": sp.get("excluded_n", 0),
        "advice": d.get("advice"),
    }


def record(date: str | None = None, capital: float = 200000) -> dict:
    """记录两套计划 → shadow_YYYYMMDD.json + ledger.jsonl（同日期覆盖快照）。"""
    ref = _run_plan("reference", date, capital)
    buy = _run_plan("buy", date, capital)
    d = ref.get("date") or buy.get("date") or datetime.now().strftime("%Y-%m-%d")
    snap = {
        "date": d,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "capital": float(capital),
        "reference": ref,
        "buy": buy,
        "diff": diff_plans(ref, buy),
    }
    SHADOW_DIR.mkdir(parents=True, exist_ok=True)
    p = SHADOW_DIR / f"shadow_{str(d).replace('-', '')}.json"
    p.write_text(json.dumps(snap, ensure_ascii=False, indent=1), encoding="utf-8")
    try:
        (SHADOW_DIR / "latest.json").write_text(
            json.dumps(snap, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        pass
    _append_ledger(snap)
    return snap


def _append_ledger(snap: dict):
    try:
        SHADOW_DIR.mkdir(parents=True, exist_ok=True)
        row = {"date": snap["date"], "generated_at": snap["generated_at"],
               "reference_n": snap["reference"].get("n_hold"),
               "buy_n": snap["buy"].get("n_hold"),
               "overlap": len(snap["diff"].get("overlap") or []),
               "top5_overlap": len(snap["diff"].get("top5_overlap") or [])}
        with LEDGER.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception:
        pass


# ============================================================
# 前瞻收益
# ============================================================
def evaluate() -> dict:
    """对已到期快照计算 T+1/5/20 等权前瞻收益（不含成本）。"""
    cal = _calendar()
    idx = {d: i for i, d in enumerate(cal)}
    rows, snaps = [], sorted(SHADOW_DIR.glob("shadow_*.json"))
    for p in snaps:
        try:
            snap = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        start = snap.get("date")
        if start not in idx:
            continue
        for h in HORIZONS:
            j = idx[start] + int(h)
            if j >= len(cal):
                continue
            end = cal[j]
            bench = _bench_ret(start, end)
            row = {"date": start, "horizon": int(h), "start": start, "end": end,
                   "bench_ret": round(bench, 6) if bench is not None else None}
            for plan in ("reference", "buy"):
                codes = (snap.get(plan) or {}).get("codes") or []
                sp = _prices_at(codes, start)
                ep = _prices_at(codes, end)
                r = compute_forward(codes, sp, ep)
                row[f"{plan}_ret"] = round(r, 6) if r is not None else None
                row[f"{plan}_excess"] = (round(r - bench, 6)
                                         if (r is not None and bench is not None) else None)
                t5 = (snap.get(plan) or {}).get("top5") or []
                t5c = [x.get("code") for x in t5 if x.get("code")]
                r5 = compute_forward(t5c, sp, ep) if t5c else None
                row[f"{plan}_top5_ret"] = round(r5, 6) if r5 is not None else None
            rows.append(row)
    out = {"generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "n_snapshots": len(snaps), "rows": rows, "summary": summarize(rows)}
    SHADOW_DIR.mkdir(parents=True, exist_ok=True)
    EVAL_JSON.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


def status() -> dict:
    snaps = sorted(SHADOW_DIR.glob("shadow_*.json"))
    last = {}
    if snaps:
        try:
            last = json.loads(snaps[-1].read_text(encoding="utf-8"))
        except Exception:
            last = {}
    ev = {}
    try:
        ev = json.loads(EVAL_JSON.read_text(encoding="utf-8"))
    except Exception:
        ev = {}
    return {"n_snapshots": len(snaps),
            "first": snaps[0].stem.replace("shadow_", "") if snaps else None,
            "last": snaps[-1].stem.replace("shadow_", "") if snaps else None,
            "last_reference_n": (last.get("reference") or {}).get("n_hold"),
            "last_buy_n": (last.get("buy") or {}).get("n_hold"),
            "last_overlap": len((last.get("diff") or {}).get("overlap") or []),
            "last_top5_overlap": len((last.get("diff") or {}).get("top5_overlap") or []),
            "evaluation": ev.get("summary") or {},
            "n_eval_rows": len(ev.get("rows") or [])}


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser(description="DSH-Select 2.0 影子盘")
    ap.add_argument("--record", action="store_true", help="记录今天两套计划")
    ap.add_argument("--eval", action="store_true", help="算已到期前瞻收益")
    ap.add_argument("--status", action="store_true", help="状态/汇总")
    ap.add_argument("--date", default=None, help="指定日期（默认最新交易日）")
    ap.add_argument("--capital", type=float, default=200000)
    args = ap.parse_args()
    if args.record:
        s = record(args.date, args.capital)
        print(f"已记录 {s['date']}：reference n={s['reference']['n_hold']} / "
              f"buy n={s['buy']['n_hold']} / overlap={len(s['diff']['overlap'])} / "
              f"top5_overlap={len(s['diff']['top5_overlap'])}")
        return 0
    if args.eval:
        ev = evaluate()
        print(f"evaluation: snapshots={ev['n_snapshots']} rows={len(ev['rows'])}")
        print(json.dumps(ev["summary"], ensure_ascii=False, indent=1))
        return 0
    st = status()
    print(json.dumps(st, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
