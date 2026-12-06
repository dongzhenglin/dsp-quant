# -*- coding: utf-8 -*-
"""data/factor_health_check.py — 全因子体检 + 优化建议（2026-09-15）

数据源（全部本机实测，不臆造）
  · data/cache/factor_pool.db::factors        注册表（status/score/direction/last_eval_detail）
  · data/factorpool/output/ui_data/factor_lifecycle_*.json  滚动 ICIR 月度时序（211 因子）
  · data/factorpool/output/ui_data/factor_corr_*.json       相关性矩阵（67 因子）
  · factors/risk/strong_factor_table.py        F1 强因子固化表（27）

体检口径
  · mean_full / mean_12m = 滚动 ICIR 序列的全期 / 近 12 月均值
  · slope3 = 最新 - 3 月前（趋势）
  · decay  = mean_12m - mean_full（近端相对全期衰减）
  · reversed = 安装方向 × mean_12m < 0（方向疑似失效）
  · 等级 A(|ICIR|≥0.4) / B(≥0.25) / C(≥0.1) / D(<0.1 或未评)

优化建议
  · 方向修正 / 退役 / 复评 / 去冗余 / 组合推荐集（A/B 且两两 |corr|<0.6）

用法
  python data/factor_health_check.py            # 体检 + 出报告
  python data/factor_health_check.py --print    # 只打印摘要
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

REG = BASE / "data" / "cache" / "factor_pool.db"
UI_DIR = BASE / "data" / "factorpool" / "output" / "ui_data"
OUT = BASE / "report"
ANCHORS = ("turnover", "turn_mid_prox", "lowvol", "std20", "amihud",
           "reversal20", "sentiment", "turn_std20")


def _latest(prefix):
    fs = sorted(UI_DIR.glob(prefix + "_*.json"), key=lambda p: p.stat().st_mtime)
    return fs[-1] if fs else None


def _load_registry():
    con = sqlite3.connect(str(REG))
    con.row_factory = sqlite3.Row
    rows = [dict(r) for r in con.execute("select * from factors").fetchall()]
    con.close()
    return rows


def _load_lifecycle():
    f = _latest("factor_lifecycle")
    if not f:
        return {}, None
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        return {}, None
    return (d.get("factors") or {}), f.name


def _load_corr():
    f = _latest("factor_corr")
    if not f:
        return None, None
    try:
        return json.loads(f.read_text(encoding="utf-8")), f.name
    except Exception:
        return None, None


def _series_metrics(v):
    s = v.get("series") or []
    vals = [x.get("icir120") for x in s if x.get("icir120") is not None]
    if not vals:
        return None
    vals = [float(x) for x in vals]
    out = {"n": len(vals), "latest": round(vals[-1], 4),
           "mean_full": round(float(np.mean(vals)), 4),
           "mean_12m": round(float(np.mean(vals[-12:])), 4)}
    out["slope3"] = round(vals[-1] - vals[-3], 4) if len(vals) >= 3 else None
    out["decay"] = round(out["mean_12m"] - out["mean_full"], 4)
    return out


def _detail_metrics(detail):
    if not detail:
        return None
    try:
        d = json.loads(detail) if isinstance(detail, str) else detail
    except Exception:
        return None
    ic = d.get("ic") or {}
    icir = d.get("icir120")
    if icir is None:
        icir = ic.get("icir")
    return {"icir_detail": (round(float(icir), 4) if icir is not None else None),
            "ic_mean": (round(float(ic.get("rank_ic_mean")), 4)
                        if ic.get("rank_ic_mean") is not None else d.get("rank_ic_mean")),
            "n_months": ic.get("n_months") or d.get("n_months")}


def _grade(x):
    a = abs(x)
    if a >= 0.4:
        return "A"
    if a >= 0.25:
        return "B"
    if a >= 0.1:
        return "C"
    return "D"


def build():
    rows = _load_registry()
    lc, lc_name = _load_lifecycle()
    corr, corr_name = _load_corr()

    out = []
    for f in rows:
        name = f["name"]
        direction = int(f.get("direction") or 0)
        v = lc.get(name)
        m = _series_metrics(v) if v else None
        dm = _detail_metrics(f.get("last_eval_detail"))
        if m:
            x = m["mean_12m"]
            base_icir = m["mean_12m"]
            grade = _grade(x)
        else:
            base_icir = (dm or {}).get("icir_detail") or 0.0
            grade = _grade(base_icir)
        flags = []
        if f.get("score") is None:
            flags.append("NEVER_EVAL")
        if not m:
            flags.append("NO_SERIES")
        if m:
            if m["slope3"] is not None and m["slope3"] < -0.05 and m["decay"] < -0.15:
                flags.append("DECAY")
            if direction and x * direction < 0 and abs(x) > 0.15:
                flags.append("REVERSED")
            if abs(x) < 0.2:
                flags.append("WEAK")
        if f.get("status") == "retired":
            flags.append("RETIRED")
        le = str(f.get("last_eval_at") or "")
        if (not le) or le[:10] < "2026-08-15":
            flags.append("STALE")
        out.append({
            "name": name, "kind": f.get("kind"), "family": f.get("family"),
            "status": f.get("status"), "direction": direction,
            "score": f.get("score"), "last_eval_at": le,
            "grade": grade, "icir_base": round(float(base_icir), 4),
            "mean_full": (m or {}).get("mean_full"), "mean_12m": (m or {}).get("mean_12m"),
            "latest": (m or {}).get("latest"), "slope3": (m or {}).get("slope3"),
            "decay": (m or {}).get("decay"), "n_points": (m or {}).get("n"),
            "ic_mean": (dm or {}).get("ic_mean"), "n_months": (dm or {}).get("n_months"),
            "flags": flags,
        })

    # 去冗余：基于相关性包（仅 67 个入选因子）
    redundant = {}
    if corr and corr.get("factors"):
        names = corr["factors"]; mat = corr["matrix"]
        by_name = {r["name"]: r for r in out}
        n = len(names)
        for i in range(n):
            for j in range(i + 1, n):
                c = mat[i][j] if mat[i] else None
                if c is None or abs(c) < 0.8:
                    continue
                a, b = names[i], names[j]
                ra, rb = by_name.get(a), by_name.get(b)
                if not ra or not rb:
                    continue
                worse = b if (ra["icir_base"] or 0) >= (rb["icir_base"] or 0) else a
                keep = a if worse == b else b
                redundant.setdefault(worse, []).append((keep, round(float(c), 3)))
        for r in out:
            if r["name"] in redundant:
                r["flags"].append("REDUNDANT")
                r["redundant_with"] = redundant[r["name"]]

    stats = {
        "n_total": len(out),
        "by_status": {},
        "by_grade": {},
        "flags": {},
        "pool_ready": 0,
    }
    for r in out:
        stats["by_status"][r["status"]] = stats["by_status"].get(r["status"], 0) + 1
        stats["by_grade"][r["grade"]] = stats["by_grade"].get(r["grade"], 0) + 1
        for fl in r["flags"]:
            stats["flags"][fl] = stats["flags"].get(fl, 0) + 1
        if r["status"] == "active" and r["grade"] in ("A", "B"):
            stats["pool_ready"] += 1
    return out, stats, {"lifecycle": lc_name, "corr": corr_name}


def recommendations(rows, corr):
    rec = {"flip": [], "retire": [], "reeval": [], "dedup": [], "compose": []}
    by_name = {r["name"]: r for r in rows}
    for r in rows:
        if r["status"] in ("active", "candidate"):
            if "REVERSED" in r["flags"]:
                rec["flip"].append({"name": r["name"], "dir": r["direction"],
                                    "mean_12m": r["mean_12m"], "grade": r["grade"]})
            if r["grade"] in ("C", "D") and ("DECAY" in r["flags"] or "WEAK" in r["flags"]):
                rec["retire"].append({"name": r["name"], "grade": r["grade"],
                                      "mean_12m": r["mean_12m"], "flags": r["flags"]})
        if "NEVER_EVAL" in r["flags"] or "STALE" in r["flags"]:
            rec["reeval"].append({"name": r["name"], "status": r["status"],
                                  "last_eval_at": r["last_eval_at"]})
        if "REDUNDANT" in r["flags"]:
            rec["dedup"].append({"name": r["name"], "keep": r["redundant_with"]})
    # 组合推荐集：grade A/B 且彼此 |corr|<0.6
    cand = [r for r in rows if r["grade"] in ("A", "B") and r["status"] in ("active", "candidate")]
    cand.sort(key=lambda r: -abs(r["icir_base"] or 0))
    cm = {}
    if corr and corr.get("factors"):
        names = corr["factors"]; mat = corr["matrix"]
        idx = {nm: i for i, nm in enumerate(names)}
        for i, a in enumerate(names):
            for j, b in enumerate(names):
                if i < j and mat[i]:
                    cm[(a, b)] = cm[(b, a)] = mat[i][j]
    # 2026-09-15 优化：加「信号族配额」（每族最多 2 个），避免 191 个 Alpha191 量价族霸榜；
    #   相关包只覆盖 67 个，未覆盖对的用「同族+近同 ICIR」近似去重。
    try:
        from factors.signal_family import signal_family_of as _sf
    except Exception:
        _sf = lambda n: None
    picked, fam_n = [], {}
    for r in cand:
        fam = _sf(r["name"]) or r["family"] or "其他"
        if fam_n.get(fam, 0) >= 2:
            continue
        ok = True
        for p in picked:
            c = cm.get((r["name"], p["name"]))
            if c is not None and abs(c) >= 0.6:
                ok = False
                break
            if c is None and r["family"] == p["family"]:
                a, b = r["mean_12m"], p["mean_12m"]
                if a is not None and b is not None and abs(a - b) < 0.05:
                    ok = False                      # 近似同质（如 mom_120 vs rps_120）
                    break
        if ok:
            picked.append(r)
            fam_n[fam] = fam_n.get(fam, 0) + 1
        if len(picked) >= 14:
            break
    rec["compose"] = [{"name": r["name"], "grade": r["grade"], "family": r["family"],
                       "icir": r["icir_base"], "dir": r["direction"]} for r in picked]
    return rec


def write_report(rows, stats, src, rec):
    OUT.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    jp = OUT / f"factor_health_{ts}.json"
    jp.write_text(json.dumps({"ts": ts, "source": src, "stats": stats,
                              "factors": rows, "recommendations": rec},
                             ensure_ascii=False, indent=1), encoding="utf-8")
    mp = OUT / f"因子体检_{datetime.now():%Y%m%d}.md"
    L = [f"# 因子全量体检报告 · {datetime.now():%Y-%m-%d %H:%M}", "",
         f"- 注册表：**{stats['n_total']}** 个因子",
         f"- 状态：{stats['by_status']}",
         f"- 等级：{stats['by_grade']}（A|ICIR|≥0.4 / B≥0.25 / C≥0.1 / D<0.1 或未评）",
         f"- 标记：{stats['flags']}",
         f"- 数据源：生命周期 `{src['lifecycle']}` · 相关性 `{src['corr']}`", "",
         "## 一、体检明细（按 |ICIR| 降序）", "",
         "| 因子 | 族 | 状态 | 方向 | 等级 | 近12月ICIR | 全期ICIR | 3月斜率 | 标记 |",
         "|---|---|---|---|---|---|---|---|---|"]
    for r in sorted(rows, key=lambda x: -abs(x["icir_base"] or 0)):
        L.append(f"| `{r['name']}` | {r['family']} | {r['status']} | {r['direction']:+d} | "
                 f"{r['grade']} | {r['mean_12m'] if r['mean_12m'] is not None else r['icir_base']} | "
                 f"{r['mean_full'] if r['mean_full'] is not None else '—'} | "
                 f"{r['slope3'] if r['slope3'] is not None else '—'} | "
                 f"{', '.join(r['flags']) or '—'} |")
    L += ["", "## 二、优化建议", "",
          f"### 2.1 方向修正（{len(rec['flip'])} 个）",
          "安装方向与近端 ICIR 符号相反，需复核后翻转或退役：", ""]
    for x in rec["flip"]:
        L.append(f"- `{x['name']}` 现方向 {x['dir']:+d}，近12月 ICIR {x['mean_12m']}（等级 {x['grade']}）")
    L += ["", f"### 2.2 建议退役（{len(rec['retire'])} 个）",
          "active/candidate 但近端弱化或衰减（C/D 级），继续留在池内会污染推荐：", ""]
    for x in rec["retire"][:40]:
        L.append(f"- `{x['name']}` 等级 {x['grade']}，近12月 ICIR {x['mean_12m']}，标记 {','.join(x['flags'])}")
    L += ["", f"### 2.3 待复评（{len(rec['reeval'])} 个）",
          "从未评估或评估早于 2026-08-15：建议 `lifecycle --evaluate` / `evaluate_alpha191.py` 复检：", ""]
    for x in rec["reeval"][:40]:
        L.append(f"- `{x['name']}`（{x['status']}，last_eval={x['last_eval_at'] or '无'}）")
    L += ["", f"### 2.4 去冗余（{len(rec['dedup'])} 个）",
          "与更高分因子 |corr|≥0.8，属同构冗余，建议只保留强者：", ""]
    for x in rec["dedup"][:40]:
        L.append(f"- `{x['name']}` ← 保留 {x['keep']}")
    L += ["", f"### 2.5 组合推荐集（{len(rec['compose'])} 个，两两 |corr|<0.6）",
          "按 |ICIR| 降序、族内去重后的建议复合池（等权或 ICIR 加权，权重上限 20%）：", ""]
    L.append("| 因子 | 族 | 等级 | 近12月ICIR | 方向 |")
    L.append("|---|---|---|---|---|")
    for x in rec["compose"]:
        L.append(f"| `{x['name']}` | {x['family']} | {x['grade']} | {x['icir']} | {x['dir']:+d} |")
    L += ["", "---", "*体检仅覆盖注册表内因子；外部/交付因子以 manifest 为准。仅供研究，不构成投资建议。*"]
    mp.write_text("\n".join(L), encoding="utf-8")
    return jp, mp


def backfill_scores(rows) -> int:
    """把「有生命周期序列但注册表 score 为空」的因子回填评分/状态（闭合 NEVER_EVAL 盲区）。

    评分口径：|近12月ICIR| 70% + 样本长度 30%，状态 active(0.5)/candidate(0.25)/retired。
    """
    from factors.pool.registry import FactorRegistry
    reg = FactorRegistry()
    n = 0
    for r in rows:
        if "NEVER_EVAL" not in r["flags"] or r["n_points"] is None:
            continue
        icir = float(r["mean_12m"] or 0.0)
        a = abs(icir)
        status = "active" if a >= 0.5 else ("candidate" if a >= 0.25 else "retired")
        score = round(min(100.0, a / 0.5 * 70 + min(int(r["n_points"]), 24) / 24 * 30), 1)
        detail = {"engine": "lifecycle_series", "icir120": icir,
                  "mean_full": r["mean_full"], "n_months": r["n_points"],
                  "source": "data/factor_health_check.py"}
        try:
            reg.update_score(r["name"], score, status=status, detail=detail)
            n += 1
        except Exception:
            pass
    return n


def _strong_set():
    """最新 factor_risk 产物的强因子名单（退役护栏：强因子不动）。"""
    fs = sorted((BASE / "output").glob("factor_risk_*.json"),
                key=lambda p: p.stat().st_mtime)
    if not fs:
        return set()
    try:
        d = json.loads(fs[-1].read_text(encoding="utf-8"))
        return {x.get("factor") for x in (d.get("strong") or []) if x.get("factor")}
    except Exception:
        return set()


def _curated_set():
    p = BASE / "config" / "factor_pool_curated.json"
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return {x["name"] for x in d.get("factors", [])}
    except Exception:
        return set()


def retire_plan(rows, rec):
    """算可退役名单（三重护栏：跳过 locked / 强因子 / 推荐集）。"""
    import sqlite3 as _sq
    strong, curated = _strong_set(), _curated_set()
    con = _sq.connect(str(REG)); con.row_factory = _sq.Row
    cur = {r["name"]: dict(r) for r in con.execute("select name, status, locked from factors").fetchall()}
    con.close()
    todo, skipped = [], []
    for x in rec.get("retire", []):
        n = x["name"]; r = cur.get(n)
        if not r:
            skipped.append((n, "不存在")); continue
        if r.get("locked"):
            skipped.append((n, "locked")); continue
        if n in strong:
            skipped.append((n, "强因子")); continue
        if n in curated:
            skipped.append((n, "在推荐集")); continue
        if r.get("status") not in ("active", "candidate"):
            skipped.append((n, "状态=%s" % r.get("status"))); continue
        todo.append(n)
    return todo, skipped


def apply_retire(names, reason="health_check"):
    import sqlite3 as _sq
    con = _sq.connect(str(REG)); con.row_factory = _sq.Row
    prev = {r["name"]: r["status"] for r in
            con.execute("select name, status from factors").fetchall() if r["name"] in names}
    con.executemany(
        "update factors set status='retired', note=coalesce(note,'')||? where name=?",
        [(" ｜ retired_by=%s" % reason, n) for n in names])
    con.commit(); con.close()
    roll = BASE / "config" / ("factor_retire_rollback_%s.json" % datetime.now().strftime("%Y%m%d_%H%M%S"))
    roll.write_text(json.dumps({"ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                                "reason": reason, "prev_status": prev},
                               ensure_ascii=False, indent=1), encoding="utf-8")
    return prev, roll


def rollback_retire(path):
    import sqlite3 as _sq
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    prev = d.get("prev_status") or {}
    con = _sq.connect(str(REG))
    con.executemany("update factors set status=? where name=?", [(v, k) for k, v in prev.items()])
    con.commit(); con.close()
    return len(prev)


def apply_curated(rows, rec) -> str:
    """把「组合推荐集」落盘为 config/factor_pool_curated.json（方向按近端 ICIR 符号校正）。

    这是给策略/共识层的建议清单：只含 A/B 级、两两 |corr|<0.6、方向与近 12 月 ICIR 同号。
    """
    out = {"ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "method": "grade A/B + 两两|corr|<0.6 + 方向按近12月ICIR符号校正",
           "note": "仅供研究；进复合前仍需 P6 组合层 T+1/成本/滑点验收",
           "factors": []}
    for x in rec.get("compose", []):
        row = next((r for r in rows if r["name"] == x["name"]), None)
        m12 = (row or {}).get("mean_12m")
        rec_dir = 1 if (m12 is None or m12 >= 0) else -1
        out["factors"].append({"name": x["name"], "family": x["family"], "grade": x["grade"],
                               "icir_12m": x["icir"], "installed_direction": x["dir"],
                               "recommended_direction": rec_dir,
                               "need_flip": bool(rec_dir != x["dir"])})
    p = BASE / "config" / "factor_pool_curated.json"
    p.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return str(p)


def main():
    ap = argparse.ArgumentParser(description="全因子体检 + 优化建议")
    ap.add_argument("--print", action="store_true")
    ap.add_argument("--apply", action="store_true", help="落盘 config/factor_pool_curated.json")
    ap.add_argument("--backfill", action="store_true", help="回填有生命周期序列但未评分的因子")
    ap.add_argument("--retire", action="store_true", help="按报告 2.2 批量退役（默认 dry-run）")
    ap.add_argument("--yes", action="store_true", help="配合 --retire 真正执行")
    ap.add_argument("--rollback", default=None, help="按回滚文件恢复状态")
    args = ap.parse_args()
    t0 = time.time()
    rows, stats, src = build()
    corr, _ = _load_corr()
    rec = recommendations(rows, corr)
    print(f"[health] {stats['n_total']} 因子 · 等级 {stats['by_grade']} · 标记 {stats['flags']} "
          f"· {time.time()-t0:.0f}s")
    if args.print:
        for r in sorted(rows, key=lambda x: -abs(x["icir_base"] or 0))[:30]:
            print(f"  {r['name']:26s} {r['status']:9s} {r['grade']} "
                  f"ICIR12={r['mean_12m']} flags={','.join(r['flags'])}")
        return 0
    jp, mp = write_report(rows, stats, src, rec)
    print(f"[health] JSON -> {jp}")
    print(f"[health] 报告 -> {mp}")
    if args.backfill:
        print(f"[health] 回填评分 {backfill_scores(rows)} 个")
    if args.apply:
        cp = apply_curated(rows, rec)
        print(f"[health] 推荐集 -> {cp}")
    if args.rollback:
        n = rollback_retire(args.rollback)
        print(f"[health] 回滚 {n} 个因子状态 <- {args.rollback}")
        return 0
    if args.retire:
        todo, skipped = retire_plan(rows, rec)
        print(f"[retire] 可退役 {len(todo)} 个；护栏跳过 {len(skipped)} 个")
        for n in todo:
            print("  RETIRE", n)
        for n, why in skipped:
            print("  SKIP  ", n, "->", why)
        if args.yes and todo:
            prev, roll = apply_retire(todo)
            print(f"[retire] 已退役 {len(prev)} 个；回滚文件 -> {roll}")
        elif todo:
            print("[retire] 当前为 dry-run；确认后加 --yes 执行")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
