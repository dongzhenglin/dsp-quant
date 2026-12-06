# -*- coding: utf-8 -*-
"""scripts/build_breadth_cache.py — 生成「市场宽度」**本地兜底**产物（修门户/择时面板 宽度 未显示值）。

背景
----
`ui_v2/pages/pitch.html` 的「行业宽度」KPI 与风格状态块、门户实时条 `deck/live_ticker.js` 的
「宽度」条目、以及 `deck/live_api.py::live_timing_dash()` 的 `width_hist`，全部由**外部因子池交付件**
`data/factorpool/output/market_snapshot_ext_*.json` 派生。该目录本机从未收到供应商的快照产物
（实测 2026-10-04 只有本仓自产的 manifest / health / daily_scores / ui_data）
⇒ `width_hist` 恒空、`width5`/`ind_breadth_60`/`divergence_60` 全 None，页面永久 `—`/`待生成`，
且 `live_alerts`/`live_brief` 的「大小盘分化」提示整条静默消失。

本脚本按 `docs/数据说明.md` 所述「本机走本地兜底」，用**仓库自己的行情库**算出等价口径，
写到 **本地兜底目录** `data/cache/breadth/`：

    market_snapshot_ext_<YYYYMMDD>.json   逐日快照（契约字段 width5/ind_breadth_60/divergence_60/
                                          mkt_mom60/date + 口径与来源元数据）
    breadth_meta.json                     覆盖度元数据（latest_trade_day / expected_trade_day /
                                          lag_days / stale / formula_version / n_days / warnings）

★**不写供应商目录**（与 `scripts/build_crowding_cache.py` / `build_wufu_cache.py` 同一条纪律）：
消费端先读供应商 `data/factorpool/output/market_snapshot_ext*.json`，没有才读本目录
⇒ 供应商产物永远优先，本仓产物既不覆盖也不冒充（`source="local_fallback"`，页面标注「本地兜底」）。

口径（实现与说明见 `factors/policy/breadth_local.py` 头注释，权威在那里）
----------------------------------------------------------------------
  width5           = 近 5 个交易日「上涨家数占比」的均值（个股宽度）
  ind_breadth_60   = 申万一级行业中「近 60 日动量>0」的行业占比（成分≥5 只才计入，行业归属 PIT）
  mkt_mom60        = 全市场等权 60 日收益
  divergence_60    = 流通市值前 50 只等权 60 日收益 − mkt_mom60（>0 = 大盘强）

用法
----
  .venv\\Scripts\\python.exe scripts/build_breadth_cache.py                # 生成/刷新（默认 120 日序列）
  .venv\\Scripts\\python.exe scripts/build_breadth_cache.py --days 250     # 写更多历史快照（width_hist 更长）
  .venv\\Scripts\\python.exe scripts/build_breadth_cache.py --skip-if-fresh # 已最新则秒退（日链用）
  .venv\\Scripts\\python.exe scripts/build_breadth_cache.py --status      # 只读查看状态（不计算）
  .venv\\Scripts\\python.exe scripts/build_breadth_cache.py --json out.json
"""
import argparse
import json
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from factors.policy import breadth_local as B   # noqa: E402


def _log(msg: str):
    print(f"[breadth] {msg}", flush=True)


def status() -> dict:
    """只读状态：本地兜底目录覆盖 + 供应商通道是否存在（不触发任何计算）。"""
    cfg = B.load_config()
    mp = B.meta_path(cfg)
    meta = {}
    if mp.exists():
        try:
            meta = json.loads(mp.read_text(encoding="utf-8"))
        except Exception as e:                                 # noqa: BLE001
            meta = {"error": str(e)[:120]}
    snaps = B.read_snapshots(cfg)
    _vd = B.vendor_dir(cfg)
    # ★只认 market_snapshot_ext_<8 位日期>.json（`market_snapshot_ext*.json` 会把 meta 之类的干扰件捞进来）
    vend = sorted(_vd.glob("market_snapshot_ext_????????.json")) if _vd.is_dir() else []
    lctd = B.latest_closed_trade_date()
    latest = meta.get("latest_trade_day")
    return {
        "vendor_dir": str(_vd),
        "vendor_files": len(vend),
        "vendor_latest": (vend[-1].name if vend else None),
        "local_dir": str(B.out_dir(cfg)),
        "local_files": len(snaps),
        "local_latest": (snaps[-1]["data"].get("date") if snaps else None),
        "expected_trade_day": lctd or None,
        "lag_days": (None if not (latest and lctd) else meta.get("lag_days")),
        "stale": (None if not latest else bool(meta.get("stale"))),
        "formula_version": meta.get("formula_version"),
        "n_days": meta.get("n_days"),
        "latest_width5": meta.get("latest_width5"),
        "latest_ind_breadth_60": meta.get("latest_ind_breadth_60"),
        "latest_divergence_60": meta.get("latest_divergence_60"),
        "warnings": meta.get("warnings", []),
        "active_channel": ("vendor" if vend else ("local_fallback" if snaps else "none")),
    }


def print_status(st: dict):
    _log("供应商通道 %s：%d 个 market_snapshot_ext_*.json%s"
         % (st["vendor_dir"], st["vendor_files"],
            f"（最新 {st['vendor_latest']}）" if st["vendor_latest"] else "（空 → 走本地兜底）"))
    _log("本地兜底 %s：%d 个逐日快照%s"
         % (st["local_dir"], st["local_files"],
            f"，最新数据日 {st['local_latest']}" if st["local_latest"] else "（未生成）"))
    if st["local_latest"]:
        _log("期望交易日 %s ｜ 滞后 %s 天 ｜ %s"
             % (st["expected_trade_day"] or "?", st["lag_days"],
                "⚠ 滞后" if st["stale"] else "✓ 已最新"))
        _log("最新 width5 %s ｜ ind_breadth_60 %s ｜ divergence_60 %s"
             % (st["latest_width5"], st["latest_ind_breadth_60"], st["latest_divergence_60"]))
    _log("实际生效通道：%s" % st["active_channel"])
    for w in st["warnings"] or []:
        _log("⚠ %s" % w)


def main(argv=None):
    ap = argparse.ArgumentParser(description="生成市场宽度本地兜底产物（data/cache/breadth/）")
    ap.add_argument("--days", type=int, default=None,
                    help="写多少个逐日快照（默认取 config/params.yaml::breadth.snapshot_days）")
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

    cfg = B.load_config()
    if not cfg.get("enabled", True):
        _log("config::breadth.enabled=false → 跳过")
        return 0
    lctd = B.latest_closed_trade_date()
    if a.skip_if_fresh and not a.force and lctd:
        meta = {}
        mp = B.meta_path(cfg)
        if mp.exists():
            try:
                meta = json.loads(mp.read_text(encoding="utf-8"))
            except Exception:                                  # noqa: BLE001
                meta = {}
        if meta.get("latest_trade_day") and meta["latest_trade_day"] >= lctd \
                and meta.get("formula_version") == B.FORMULA_VERSION:
            _log("本地兜底已最新（数据日 %s ≥ 最新交易日 %s，口径 %s）→ 跳过"
                 % (meta["latest_trade_day"], lctd, meta.get("formula_version")))
            return 0

    t0 = time.time()
    try:
        res = B.write_snapshots(days=a.days, end=a.end, cfg=cfg)
    except Exception as e:                                     # noqa: BLE001
        _log("生成失败：%s: %s" % (type(e).__name__, str(e)[:300]))
        return 2
    lm = res["latest"]
    _log("数据日 %s（期望 %s）｜ 滞后 %s 天 ｜ %s"
         % (lm["latest_trade_day"], lm.get("expected_trade_day") or "?",
            lm.get("lag_days"), "⚠ 滞后" if lm.get("stale") else "✓ 已最新"))
    _log("写入 %d 个快照、跳过 %d 个（内容未变，保持 mtime）｜目录共 %d 个"
         % (len(res["written"]), len(res["skipped"]), res["n_files"]))
    _log("口径 %s ｜ 宇宙 %s 只（读 %s 行）｜ 窗口 width%s/mom%s ｜ 行业口径 %s ｜ 市值口径 %s"
         % (lm["formula_version"], lm["n_codes"], lm.get("n_rows"),
            lm["width_win"], lm["mom_win"], lm["industry_used"], lm["mv_used"]))
    _log("最新：width5 %s ｜ ind_breadth_60 %s（%s/%s 行业）｜ divergence_60 %s ｜ mkt_mom60 %s"
         % (lm["latest_width5"], lm["latest_ind_breadth_60"],
            lm["latest_n_ind_up"], lm["latest_n_ind"], lm["latest_divergence_60"], lm["latest_mkt_mom60"]))
    for w in lm.get("warnings") or []:
        _log("⚠ %s" % w)
    _log("产出目录：%s" % lm["out_dir"])
    _log("完成后生效通道：%s" % ("vendor（供应商产物优先）"
                               if sorted(B.vendor_dir(cfg).glob("market_snapshot_ext_????????.json"))
                               else "local_fallback（本地兜底）"))
    _log("用时 %.1fs" % (time.time() - t0))
    if a.json:
        Path(a.json).write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
