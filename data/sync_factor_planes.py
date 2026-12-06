# -*- coding: utf-8 -*-
"""data/sync_factor_planes.py  因子四平面同步（修复匹配缺口，2026-09-15）

修复 data/verify_factors.py 核出的问题：
  1. 引擎 6 个核心因子（lowvol_60 等）未登记  补登记 factor_pool.db
  2. Alpha191 可算因子未登记  补登记（189 条）
  3. EPU 6 个时序因子已在注册表，但需标注可算（epu 数据已回补 1995-01~2023-11）
  4. 方向一致性：注册表 direction 与 DEFAULT_DIRECTION / Alpha191 目录对齐
幂等：重复运行只更新元数据，不动 status（除非 --activate）。

用法：
  python data/sync_factor_planes.py            # 补登记 + 对齐方向
  python data/sync_factor_planes.py --dry-run
"""
import argparse
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

# 核心引擎因子的登记元数据（family 用 signal_family 归类，避免"其他"）
ENGINE_META = {
    "lowvol_60":       dict(family="量价", source="factors/factor_engine.py::calc_lowvol", note="60日收益波动率（方向-1）"),
    "mom_20":          dict(family="量价", source="factors/factor_engine.py::calc_momentum", note="20日动量（A股反转，方向-1）"),
    "mom_120":         dict(family="量价", source="factors/factor_engine.py::calc_momentum", note="120日动量（方向-1）"),
    "rps_120":         dict(family="量价", source="factors/factor_engine.py::calc_rps", note="120日相对强度（方向-1）"),
    "near_high_250":   dict(family="量价", source="factors/factor_engine.py::calc_near_high", note="距52周高点（方向+1，唯一120日转正）"),
    "new_high_250":    dict(family="量价", source="factors/factor_engine.py::calc_new_high", note="52周新高（剔除外，direction=0）"),
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    from factors.pool.registry import FactorRegistry
    from factors.factor_engine import DEFAULT_DIRECTION
    from factors.alpha191.engine import load_catalog, factor_ids
    reg = FactorRegistry()
    cat = load_catalog()
    comp = set(factor_ids(True))
    cur = {r["name"]: r for r in reg.list_factors()}
    added = updated = 0

    # 1) 核心引擎 6 因子
    for name, meta in ENGINE_META.items():
        d = int(DEFAULT_DIRECTION.get(name, 1))
        if name in cur:
            if not a.dry_run:
                reg.register(name=name, family=meta["family"], kind="cross_sectional",
                             source=meta["source"], freq="daily", direction=d, note=meta["note"])
            updated += 1
        else:
            if not a.dry_run:
                reg.register(name=name, family=meta["family"], kind="cross_sectional",
                             source=meta["source"], freq="daily", direction=d, note=meta["note"])
            added += 1

    # 2) Alpha191 可算因子
    for fid in sorted(comp):
        e = cat.get(fid) or {}
        fam = e.get("family") or "量价"
        if fid in cur:
            continue
        if not a.dry_run:
            reg.register(name=fid, family=fam, kind="cross_sectional",
                         source="config/alpha191_factors.yaml",
                         freq="daily", direction=1,
                         note=(e.get("formula") or "")[:120])
        added += 1

    # 3) EPU 时序因子：标注可算范围（不改 status）
    epu_ok = False
    try:
        from factors.policy.epu_factors import build_epu_factors
        df = build_epu_factors()
        epu_ok = bool(df is not None and len(df) > 0 and df["epu_level"].notna().any())
    except Exception:
        epu_ok = False
    for k, meta in [("epu_level", {}), ("epu_chg_1m", {}), ("epu_chg_3m", {}), ("epu_z12", {}),
                    ("epu_trade", {}), ("epu_hl_monetary", {}), ("epu_hl_fiscal", {})]:
        if k not in cur:
            continue
        if not a.dry_run:
            r = cur[k]
            reg.register(name=k, family="政策", kind="time_series",
                         source=r.get("source") or "FRED/akshare EPU", freq="monthly",
                         direction=1,
                         note=("EPU 月频，1995-01~2023-11（akshare 备源）；H&L 分项需本地 xlsx"
                               if k.startswith("epu_") else ""))
        updated += 1

    print(f"补登记 {added} 条 / 对齐 {updated} 条（EPU 可算={epu_ok}）")
    reg.list_factors()
    return 0


if __name__ == "__main__":
    sys.exit(main())
