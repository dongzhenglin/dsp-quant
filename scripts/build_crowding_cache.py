# -*- coding: utf-8 -*-
"""scripts/build_crowding_cache.py — 生成「市场拥挤度」**本地兜底**产物（修仪表「待生成」）。

背景
----
`ui_v2/pages/factors.html` 的拥挤度仪表、`ui_v2/pages/pitch.html` 的择时 KPI、门户实时条
与 `/api/live/timing_dash` 的 `crowding` / `crowd_hist` 字段，全部由**外部因子池交付件**
`data/factorpool/output/crowding_*.json` 派生（`deck/live_api.py`）。该目录本机从未收到
供应商的 crowding 产物 ⇒ 仪表长期显示「市场拥挤度 待生成 · 未接入」。

本脚本按 `docs/数据说明.md` 所述「本机走本地兜底」，用**仓库自己的行情库**算出等价口径，
写到 **本地兜底目录** `data/cache/crowding/`：

    crowding_<YYYYMMDD>.json   逐日快照（契约字段 crowding_mkt / crowding_pctile_252 /
                               zone / n_crowded_stocks / date + 口径与回填元数据）
    crowding_meta.json         覆盖度元数据（latest_trade_day / expected_trade_day / lag_days /
                               stale / formula_version / n_days / warnings）

★**不写供应商目录**（与 `scripts/build_wufu_cache.py` 同一条纪律）：消费端先读供应商
`data/factorpool/output/crowding_*.json`，没有才读本目录 ⇒ 供应商产物永远优先，本仓产物
既不覆盖也不冒充（`source="local_fallback"`，页面标注「本地兜底」）。

口径（实现与说明见 `factors/policy/crowding_local.py` 头注释，权威在那里）
--------------------------------
  crowding_mkt          = 等权平均「个股换手率在其自身过去 252 日的分位」
  crowding_pctile_252   = crowding_mkt 在其自身过去 252 日的分位 → 仪表显示值（>0.8 过热）
  n_crowded_stocks      = 自身分位 ≥ 0.90 的只数（与 breakout_confirm.CROWDED_TURN_PCT 同口径）
  turn 回填              = bars.db 个别交易日源缺 turn（有 volume）时按 turn=volume/流通股本×100
                          回填，流通股本取**过去 60 个有效日**的隐含值中位数（shift(1)，无前视）；
                          回填占比逐日写进 `n_imputed` / `imputed_ratio` / `backfill_note`。

用法
----
  .venv\\Scripts\\python.exe scripts/build_crowding_cache.py                # 生成/刷新（默认 120 日序列）
  .venv\\Scripts\\python.exe scripts/build_crowding_cache.py --days 250     # 写更多历史快照（crowd_hist 更长）
  .venv\\Scripts\\python.exe scripts/build_crowding_cache.py --skip-if-fresh # 已最新则秒退（日链用）
  .venv\\Scripts\\python.exe scripts/build_crowding_cache.py --status      # 只读查看状态（不计算）
  .venv\\Scripts\\python.exe scripts/build_crowding_cache.py --json out.json
"""
import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from factors.policy import crowding_local as C   # noqa: E402


def _log(msg: str):
    print(f"[crowding] {msg}", flush=True)


def status() -> dict:
    """只读状态：本地兜底目录覆盖 + 供应商通道是否存在（不触发任何计算）。"""
    cfg = C.load_config()
    mp = C.meta_path(cfg)
    meta = {}
    if mp.exists():
        try:
            meta = json.loads(mp.read_text(encoding="utf-8"))
        except Exception as e:                                 # noqa: BLE001
            meta = {"error": str(e)[:120]}
    snaps = C.read_snapshots(cfg)
    _vd = C.vendor_dir(cfg)
    # ★只认 crowding_<8 位日期>.json（`crowding_*.json` 会捞到 crowding_meta.json）
    vend = sorted(_vd.glob("crowding_????????.json")) if _vd.is_dir() else []
    lctd = C.latest_closed_trade_date()
    latest = meta.get("latest_trade_day")
    out = {
        "vendor_dir": str(C.vendor_dir(cfg)),
        "vendor_files": len(vend),
        "vendor_latest": (vend[-1].name if vend else None),
        "local_dir": str(C.out_dir(cfg)),
        "local_files": len(snaps),
        "local_latest": (snaps[-1]["data"].get("date") if snaps else None),
        "expected_trade_day": lctd or None,
        "lag_days": (None if not (latest and lctd) else meta.get("lag_days")),
        "stale": (None if not latest else bool(meta.get("stale"))),
        "formula_version": meta.get("formula_version"),
        "n_days": meta.get("n_days"),
        "backfilled_days": meta.get("backfill_days"),
        "warnings": meta.get("warnings", []),
        "active_channel": ("vendor" if vend else ("local_fallback" if snaps else "none")),
    }
    return out


def print_status(st: dict):
    _log("供应商通道 %s：%d 个 crowding_*.json%s"
         % (st["vendor_dir"], st["vendor_files"],
            f"（最新 {st['vendor_latest']}）" if st["vendor_latest"] else "（空 → 走本地兜底）"))
    _log("本地兜底 %s：%d 个逐日快照%s"
         % (st["local_dir"], st["local_files"],
            f"，最新数据日 {st['local_latest']}" if st["local_latest"] else "（未生成）"))
    if st["local_latest"]:
        _log("期望交易日 %s ｜ 滞后 %s 天 ｜ %s"
             % (st["expected_trade_day"] or "?", st["lag_days"],
                "⚠ 滞后" if st["stale"] else "✓ 已最新"))
    _log("实际生效通道：%s" % st["active_channel"])
    for w in st["warnings"] or []:
        _log("⚠ %s" % w)


def main(argv=None):
    ap = argparse.ArgumentParser(description="生成市场拥挤度本地兜底产物（data/cache/crowding/）")
    ap.add_argument("--days", type=int, default=None,
                    help="写多少个逐日快照（默认取 config/params.yaml::crowding.snapshot_days）")
    ap.add_argument("--end", default=None, help="截止交易日 YYYY-MM-DD（默认最新交易日）")
    ap.add_argument("--skip-if-fresh", action="store_true",
                    help="本地兜底已覆盖最新交易日则秒退（日链/多链调用零浪费）")
    ap.add_argument("--force", action="store_true", help="忽略 --skip-if-fresh，强制重算")
    ap.add_argument("--status", action="store_true", help="只读查看状态，不计算")
    ap.add_argument("--json", default=None, help="把结果（状态或生成摘要）另存为 JSON")
    a = ap.parse_args(argv)

    if a.status:
        st = status()
        print_status(st)
        if a.json:
            Path(a.json).write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
        return 0

    cfg = C.load_config()
    if not cfg.get("enabled", True):
        _log("config::crowding.enabled=false → 跳过")
        return 0
    lctd = C.latest_closed_trade_date()
    if a.skip_if_fresh and not a.force and lctd:
        meta = {}
        mp = C.meta_path(cfg)
        if mp.exists():
            try:
                meta = json.loads(mp.read_text(encoding="utf-8"))
            except Exception:                                  # noqa: BLE001
                meta = {}
        if meta.get("latest_trade_day") and meta["latest_trade_day"] >= lctd \
                and meta.get("formula_version") == C.FORMULA_VERSION:
            _log("本地兜底已最新（数据日 %s ≥ 最新交易日 %s，口径 %s）→ 跳过"
                 % (meta["latest_trade_day"], lctd, meta.get("formula_version")))
            return 0

    t0 = time.time()
    try:
        res = C.write_snapshots(days=a.days, end=a.end, cfg=cfg)
    except Exception as e:                                     # noqa: BLE001
        _log("生成失败：%s: %s" % (type(e).__name__, str(e)[:300]))
        return 2
    lm = res["latest"]
    _log("数据日 %s（期望 %s）｜ 滞后 %s 天 ｜ %s"
         % (lm["latest_trade_day"], lm.get("expected_trade_day") or "?",
            lm.get("lag_days"), "⚠ 滞后" if lm.get("stale") else "✓ 已最新"))
    _log("写入 %d 个快照、跳过 %d 个（内容未变，保持 mtime）｜目录共 %d 个"
         % (len(res["written"]), len(res["skipped"]), res["n_files"]))
    _log("口径 %s ｜ 窗口 %s 日 ｜ 宇宙 %s 只 ｜ 回填日 %s 个"
         % (lm["formula_version"], lm["window"], lm["n_codes"], lm.get("backfill_days")))
    for w in lm.get("warnings") or []:
        _log("⚠ %s" % w)
    _log("产出目录：%s" % lm["out_dir"])
    _log("完成后生效通道：%s" % ("vendor（供应商产物优先）"
                               if sorted(C.vendor_dir(cfg).glob("crowding_????????.json"))
                               else "local_fallback（本地兜底）"))
    _log("用时 %.1fs" % (time.time() - t0))
    if a.json:
        Path(a.json).write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
