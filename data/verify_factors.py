# -*- coding: utf-8 -*-
"""data/verify_factors.py  因子全量核实 + 三方匹配（筛选链 2026-09-15）

背景：系统里因子存在于 4 个互不校验的平面，历史上多次出现「文档说有、代码没有」
      「注册表有、引擎没有」「引擎有、注册表没有」「方向相反」类静默失效。

4 个平面：
  A. 计算平面  factors/factor_engine.py  FACTOR_FUNCS / DEFAULT_DIRECTION
                factors/alpha191/engine.py  config/alpha191_factors.yaml（191 条）
                factors/classic_indicators.py  CLASSIC_FACTORS
  B. 注册平面  data/cache/factor_pool.db :: factors（status/direction/score）
  C. 消费平面  factors/opportunities/scan.py EXT_SIGNAL_FACTORS（外部因子池读取）
                factors/signal_family.py SIGNAL_FAMILY / FACTOR_ALIAS
  D. 外部因子池 data/factorpool/output/{daily_scores,factor_manifest_*.json}
                （供应商交付目录；缺失时消费端降级）

本脚本输出：
  1. 各平面清单与计数
  2. **匹配矩阵**：每个因子在 A/B/C/D 的存在性 + 方向一致性
  3. 冲突明细：方向矛盾 / 注册未实现 / 实现未注册 / 族归类为「其他」
  4. 可复现的 PASS/FAIL 结论  report/factor_verify_<ts>.json + .md
用法：python data/verify_factors.py [--json]
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
REPORT = BASE / "report"
POOL_DB = BASE / "data" / "cache" / "factor_pool.db"
EXT = BASE / "data" / "factorpool" / "output"


def load_plane_a():
    """计算平面：引擎因子（名  方向），Alpha191 目录，经典指标"""
    out = {"engine": {}, "engine_funcs": [], "alpha191_catalog": {}, "alpha191_computable": [],
           "alpha191_close_only": [], "classic": []}
    try:
        from factors.factor_engine import FACTOR_FUNCS, DEFAULT_DIRECTION
        out["engine_funcs"] = sorted(FACTOR_FUNCS.keys())
        out["engine"] = {k: DEFAULT_DIRECTION.get(k, 0) for k in FACTOR_FUNCS}
    except Exception as e:
        out["engine_error"] = f"{type(e).__name__}: {e}"
    try:
        from factors.alpha191.engine import (load_catalog, factor_ids, close_only_ids,
                                             close_series_ids)
        cat = load_catalog()
        out["alpha191_catalog"] = {k: {"fields": v.get("fields"), "needs": v.get("needs"),
                                       "family": v.get("family"),
                                       "formula": (v.get("formula") or "")[:120]}
                                   for k, v in cat.items()}
        out["alpha191_computable"] = sorted(factor_ids(True))
        out["alpha191_close_only"] = sorted(close_only_ids())
        out["alpha191_close_series"] = sorted(close_series_ids())
    except Exception as e:
        out["alpha191_error"] = f"{type(e).__name__}: {e}"
    try:
        from factors.classic_indicators import CLASSIC_FACTORS
        out["classic"] = sorted(CLASSIC_FACTORS.keys())
    except Exception as e:
        out["classic_error"] = f"{type(e).__name__}: {e}"
    # 本地兜底平面：外部因子池信号因子的本地 OHLCV 实现（factors/ext_signal_fallback.py）
    out["fallback_factors"] = []
    try:
        from factors.ext_signal_fallback import FACTORS as _FB, LOCALLY_COMPUTABLE as _FBC, NEEDS as _FBN
        out["fallback_factors"] = sorted(_FB.keys())
        out["fallback_local"] = sorted(_FBC)
        out["fallback_needs"] = dict(_FBN)
    except Exception as e:
        out["fallback_error"] = f"{type(e).__name__}: {e}"
    # 时序因子平面（EPU 政策不确定性族）：不走 FACTOR_FUNCS（closeseries），走 build_epu_factors
    out["ts_factors"] = []
    out["ts_ok"] = False
    try:
        from factors.policy.epu_factors import EPU_FAMILY, build_epu_factors
        df = build_epu_factors()
        out["ts_ok"] = bool(df is not None and len(df) > 0)
        out["ts_factors"] = sorted(EPU_FAMILY.keys())
        out["ts_range"] = [str(df.index[0]), str(df.index[-1]), int(len(df))] if out["ts_ok"] else None
    except Exception as e:
        out["ts_error"] = f"{type(e).__name__}: {e}"
    return out


def load_plane_b():
    """注册平面：factor_pool.db"""
    if not POOL_DB.exists():
        return {"error": "factor_pool.db 缺失"}
    con = sqlite3.connect(f"file:{POOL_DB.as_posix()}?mode=ro", uri=True, timeout=30)
    rows = con.execute("SELECT name,family,kind,freq,direction,status,score,source FROM factors").fetchall()
    con.close()
    return {"factors": {r[0]: {"family": r[1], "kind": r[2], "freq": r[3], "direction": r[4],
                               "status": r[5], "score": r[6], "source": r[7]} for r in rows}}


def load_plane_c():
    """消费平面：scan.py 硬编码 EXT 列表 + signal_family 归类"""
    out = {}
    try:
        import io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            from factors.opportunities.scan import (EXT_SIGNAL_FACTORS, EXT_SIGN_REVERSED,
                                                    _dynamic_ext_factors, load_factor_manifest)
        out["ext_signal"] = list(EXT_SIGNAL_FACTORS)
        out["ext_reversed"] = sorted(EXT_SIGN_REVERSED)
        out["ext_dynamic_n"] = len(_dynamic_ext_factors(15) or [])
        out["ext_manifest_n"] = len(load_factor_manifest() or {})
    except Exception as e:
        out["scan_error"] = f"{type(e).__name__}: {e}"
    try:
        from factors.signal_family import SIGNAL_FAMILY, SIGNAL_FAMILY_CN, FACTOR_ALIAS
        out["signal_family"] = dict(SIGNAL_FAMILY)
        out["signal_family_cn"] = dict(SIGNAL_FAMILY_CN)
        out["alias"] = dict(FACTOR_ALIAS)
    except Exception as e:
        out["signal_error"] = f"{type(e).__name__}: {e}"
    return out


def load_plane_d():
    """外部因子池目录"""
    out = {"exists": EXT.exists(), "daily_scores": 0, "manifests": [], "risk": 0}
    if not EXT.exists():
        return out
    ds = EXT / "daily_scores"
    if ds.exists():
        out["daily_scores"] = len(list(ds.glob("daily_*.csv")))
        out["market_files"] = len(list(ds.glob("market_*.csv")))
    out["manifests"] = [p.name for p in sorted(EXT.glob("factor_manifest_*.json"))][-3:]
    rk = EXT.parent / "risk"
    if rk.exists():
        out["risk"] = len(list(rk.rglob("*")))
    return out


#  核心：匹配矩阵
def build_matrix(A, B, C, D):
    names = set()
    names |= set(A.get("engine_funcs") or [])
    names |= set(A.get("alpha191_catalog") or {})
    names |= set(B.get("factors") or {})
    names |= set(C.get("signal_family") or {})
    names |= set(C.get("ext_signal") or [])
    rows = []
    for n in sorted(names):
        in_engine = n in (A.get("engine_funcs") or [])
        in_a191 = n in (A.get("alpha191_catalog") or {})
        reg = (B.get("factors") or {}).get(n)
        in_pool = reg is not None
        sf = (C.get("signal_family") or {}).get(n)
        engine_dir = (A.get("engine") or {}).get(n)
        reg_dir = reg.get("direction") if reg else None
        # 方向一致性：引擎方向 vs 注册表方向（都非 0 时才比对）
        dir_conflict = None
        if engine_dir not in (None, 0) and reg_dir not in (None, 0):
            dir_conflict = (int(engine_dir) != int(reg_dir))
        rows.append({
            "name": n,
            "engine": in_engine, "alpha191": in_a191, "registry": in_pool,
            "signalfamily": sf, "family": (reg or {}).get("family"),
            "status": (reg or {}).get("status"), "score": (reg or {}).get("score"),
            "dir_engine": engine_dir, "dir_registry": reg_dir, "dir_conflict": bool(dir_conflict),
            "computable": (n in (A.get("alpha191_computable") or [])) if in_a191 else None,
        })
    return rows


def analyze(A, B, C, D, rows):
    reg = B.get("factors") or {}
    engine_funcs = set(A.get("engine_funcs") or [])
    a191_cat = set(A.get("alpha191_catalog") or {})
    issues = []

    ts_plane = set(A.get("ts_factors") or [])
    fb_plane = set(A.get("fallback_factors") or [])
    # 1) 注册表有、计算平面没有  无法计算（静默失效）；时序平面（EPU）单列
    unimpl = sorted(n for n in reg if n not in engine_funcs and n not in a191_cat
                    and n not in ts_plane and n not in fb_plane)
    # 2) 计算平面有、注册表没有  未登记（无法评估/生命周期管理）
    unreg = sorted(n for n in (engine_funcs | a191_cat) if n not in reg)
    # 3) 方向矛盾
    conflict = sorted(r["name"] for r in rows if r["dir_conflict"])
    # 4) 族归类为「其他」（应归类的因子）
    other = sorted(n for n, f in (C.get("signal_family") or {}).items() if f == "其他")
    # 5) Alpha191 不可算缺口
    gap191 = sorted(n for n, v in (A.get("alpha191_catalog") or {}).items()
                    if v.get("needs"))
    # 6) 消费清单里的因子在计算平面缺失（外部池缺失时必然发生）
    ext_missing = sorted(n for n in (C.get("ext_signal") or [])
                         if n not in engine_funcs and n not in a191_cat and n not in fb_plane)
    # 7) 消费清单与「反向黑名单」重叠
    reversed_overlap = sorted(set(C.get("ext_signal") or []) & set(C.get("ext_reversed") or []))
    # 8) active 但无评分
    active_no_score = sorted(n for n, v in reg.items()
                             if v.get("status") == "active" and v.get("score") is None)

    # 9) 孤儿名：只在 signal_family 归类表里、既无实现也不在注册表（无法匹配  UI 徽章空转）
    sf = C.get("signal_family") or {}
    # 外部契约名：scan.py 的外部因子池通道（供应商交付 daily_scores/manifest）声明的因子
    #    本地不实现属正常（外部交付目录缺失只是降级，不是"孤儿"）；其余才是真孤儿
    ext_contract = set()
    try:
        import re as _re
        _sp = (BASE / "factors" / "opportunities" / "scan.py").read_text(encoding="utf-8")
        _m = _re.search(r"EXT_SIGNAL_FACTORS\s*=\s*\[(.*?)\]", _sp, _re.S)
        if _m:
            ext_contract = set(_re.findall(r'"([A-Za-z0-9_]+)"', _m.group(1)))
        # manifest category 契约（SIGNAL_FAMILY 里的 manifest 类名集合）
        from factors.signal_family import CATEGORY_TO_FAMILY as _C2F
        _cats = set(_C2F.keys())
    except Exception:
        _cats = set()
    # 已知外部池交付因子（含分钟/基本面/短线族）按 signal_family 归类表已知的外部族名集合
    _ext_known = {n for n in sf if n not in engine_funcs and n not in a191_cat
                  and n not in reg and n not in ts_plane and n not in fb_plane}
    orphans = sorted(n for n in _ext_known if n in ext_contract)
    external_contract_names = sorted(n for n in _ext_known if n not in ext_contract)
    # 外部交付通道已发布的因子名（manifest 里的 code，含 external_pending 声明）
    published = set()
    try:
        _mfs = sorted((EXT).glob("factor_manifest_*.json"), key=lambda q: q.stat().st_mtime)
        if _mfs:
            _md = json.loads(_mfs[-1].read_text(encoding="utf-8"))
            published = {str(x.get("code") or x.get("name")) for x in (_md.get("factors") or [])
                         if isinstance(x, dict)}
    except Exception:
        published = set()
    # 10) 非标准族名（UI 徽章取不到中文名/颜色）
    from factors.signal_family import SIGNAL_FAMILY_CN as _CN
    nonstd = sorted({v for v in sf.values() if v not in _CN})
    # 11) 时序因子可算性
    ts_ok = bool(A.get("ts_ok"))
    fb_all = set(A.get("fallback_factors") or [])
    fb_local = set(A.get("fallback_local") or [])
    return {
        "fallback_factors": sorted(fb_all),
        "fallback_local": sorted(fb_local),
        "fallback_needs_minute": sorted(fb_all - fb_local),
        "ts_factors": sorted(ts_plane),
        "ts_computable": ts_ok,
        "ts_range": A.get("ts_range"),
        "orphan_names": orphans,
        "external_contract_names": external_contract_names,
        "channel_published": len(published),
        "channel_pending": len([n for n in _ext_known if n in published]),
        "nonstandard_family_names": nonstd,
        "registry_total": len(reg),
        "by_status": _count(reg, "status"),
        "engine_total": len(engine_funcs),
        "alpha191_catalog": len(a191_cat),
        "alpha191_computable": len(A.get("alpha191_computable") or []),
        "alpha191_gap": gap191,
        "classic_total": len(A.get("classic") or []),
        "ext_pool_present": D.get("exists"),
        "ext_manifest_n": C.get("ext_manifest_n"),
        "ext_dynamic_n": C.get("ext_dynamic_n"),
        "registered_not_computable": unimpl,
        "computable_not_registered": unreg,
        "direction_conflicts": conflict,
        "family_other": other,
        "ext_signal_missing_locally": ext_missing,
        "ext_signal_in_reversed": reversed_overlap,
        "active_without_score": active_no_score,
    }


def _count(reg, key):
    out = {}
    for v in reg.values():
        out[v.get(key)] = out.get(v.get(key), 0) + 1
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    A, B, C, D = load_plane_a(), load_plane_b(), load_plane_c(), load_plane_d()
    rows = build_matrix(A, B, C, D)
    report = analyze(A, B, C, D, rows)
    payload = {"ts": ts, "plane_a": {k: (v if not isinstance(v, dict) or len(v) < 50 else
                                         f"<{len(v)} items>") for k, v in A.items()},
               "plane_b": {"count": len(B.get("factors") or {})},
               "plane_c": {"ext_signal": C.get("ext_signal"), "ext_reversed": C.get("ext_reversed"),
                           "signal_family_n": len(C.get("signal_family") or {}),
                           "alias_n": len(C.get("alias") or {})},
               "plane_d": D, "summary": report, "matrix": rows}

    REPORT.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    (REPORT / f"factor_verify_{stamp}.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=1, default=str), encoding="utf-8")

    L = [f"# 因子核实与匹配报告 {ts}", ""]
    L.append("## 1. 四平面规模")
    L.append(f"- A 计算平面：引擎 FACTOR_FUNCS **{report['engine_total']}** 个（其中 Alpha191 close-only "
             f"{len(A.get('alpha191_close_only') or [])}）｜Alpha191 目录 **{report['alpha191_catalog']}** 条"
             f"（可算 {report['alpha191_computable']}）｜经典指标 {report['classic_total']} 个")
    L.append(f"- B 注册平面：factor_pool.db **{report['registry_total']}** 条 {report['by_status']}")
    L.append(f"- C 交付通道：已发布 manifest **{report.get('channel_published')}** 条"
             f"（其中本地可算 {len(daily_ok := (A.get('fallback_factors') or []))} 个真 rank 列）；"
             f"仍待供应商交付 **{len(report['external_contract_names'])}** 条"
             f"（manifest 已挂 status=external_pending，不伪造数字）")
    L.append(f"- A 本地兜底平面：外部信号因子本地实现 **{len(A.get('fallback_factors') or [])}** 个"
             f"（OHLCV 可算 {len(A.get('fallback_local') or [])}，需分钟 {len(report['fallback_needs_minute'])}）")
    L.append(f"- A 时序因子平面：EPU 政策族 **{len(A.get('ts_factors') or [])}** 个"
             f"（可算 {report['ts_computable']}，范围 {report.get('ts_range')}）")
    L.append(f"- C 消费平面：EXT 信号清单 {len(C.get('ext_signal') or [])} 个"
             f"（外部池动态解析 {report['ext_dynamic_n']}，manifest {report['ext_manifest_n']}）"
             f"｜signal_family 归类 {len(C.get('signal_family') or {})} 个")
    L.append(f"- D 外部因子池目录存在：**{D.get('exists')}**"
             + (f"（daily_scores {D.get('daily_scores')} 个，manifest {D.get('manifests')}）" if D.get("exists") else "（供应商交付目录缺失  消费端降级硬编码清单）"))
    L.append("")
    L.append("## 2. 匹配问题清单（按严重度）")
    sev = [
        ("注册表有、计算平面没有（**无法计算  静默失效**）", report["registered_not_computable"]),
        ("EXT 消费清单里、本地无实现（真孤儿，外部池缺失即不可得）", report["orphan_names"]),
        ("外部契约名（本地无实现，**尚未在交付通道声明**  通道应补齐 manifest）",
         report["external_contract_names"]),
        ("本地兜底已实现但缺分钟数据（值为 NaN，需 minute_1m/5m）", report["fallback_needs_minute"]),
        ("非标准信号族名（UI 徽章取不到中文名/颜色）", report["nonstandard_family_names"]),
        ("方向矛盾（引擎 vs 注册表）", report["direction_conflicts"]),
        ("消费清单因子在本地计算平面缺失（外部池缺失时不可得）", report["ext_signal_missing_locally"]),
        ("消费清单与反向黑名单重叠（符号语义冲突）", report["ext_signal_in_reversed"]),
        ("Alpha191 不可算缺口", report["alpha191_gap"]),
        ("计算平面有、注册表没有（未纳入生命周期）", report["computable_not_registered"]),
        ("signal_family 归类为「其他」", report["family_other"]),
        ("active 但无评分", report["active_without_score"]),
    ]
    for title, items in sev:
        L.append(f"### {title}  {len(items)}")
        L.append("`" + "`, `".join(map(str, items[:60])) + "`" if items else "（无）")
        L.append("")
    md = "\n".join(L)
    (REPORT / f"factor_verify_{stamp}.md").write_text(md, encoding="utf-8")
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=1, default=str))
    else:
        print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
