# -*- coding: utf-8 -*-
"""scripts/build_sentiment_cache.py — 生成「市场温度」**本地兜底**产物（修择时面板 温度 待生成）。

背景
----
`ui_v2/pages/pitch.html` 择时面板的「市场温度」KPI 与「温度构成」表、门户实时条
`deck/live_ticker.js` 的「温度」条目、以及 `deck/live_api.py::live_timing_dash()` 的
`temp_hist` / `temp_zone` / `temp_components`，全部由**外部因子池交付件**
`data/factorpool/output/market_emotion_temp*.json` 派生。该目录本机从未收到供应商的温度计产物
（实测 2026-10-04 只有本仓自产的 manifest / health / daily_scores / ui_data）
⇒ 三个字段恒空，接口把它们登记进 `missing_fields`，页面永久显示「待生成」。

本脚本按 `docs/数据说明.md` 所述「本机走本地兜底」，用**仓库自己的行情库**算出等价口径，
写到 **本地兜底目录** `data/cache/sentiment/`：

    market_emotion_temp_<YYYYMMDD>.json  逐日快照（契约字段 temp/zone/components/date +
                                         指标读数与口径/来源元数据）
    sentiment_meta.json                  覆盖度元数据（latest_trade_day / expected_trade_day /
                                         lag_days / stale / formula_version / n_days / warnings）

★**不写供应商目录**（与 `scripts/build_crowding_cache.py` / `build_breadth_cache.py` 同一条纪律）：
消费端先读供应商 `data/factorpool/output/market_emotion_temp*.json`，没有才读本目录。

口径（实现与说明见 `factors/policy/sentiment_local.py` 头注释，权威在那里）
----------------------------------------------------------------------
  temp = clip(Σ_k w_k·heat_k, 0, 100)     ★低 = 恐慌 = 买入区（与 H30/H31 实证同向）
  components[k] = w_k·(heat_k − 50)       ★有符号贡献点，Σ components = temp_raw − 50
  五指标 heat（高 = 亢奋）：宽度 width5×100 ｜ 行业轮动 ind_breadth_60×100 ｜
    涨停情绪 涨停家数占比经锚点 ｜ 动量 等权 20 日收益经锚点 ｜ 分化修正 50−min(1,|div|/0.15)×20
  zone：≤20 恐慌底部 / ≤40 偏冷 / ≤60 中性 / ≤80 偏热 / >80 过热
  ★宽度/行业轮动/分化修正三项**复用** `factors/policy/breadth_local.py`（同一次面板读取）。

用法
----
  .venv\\Scripts\\python.exe scripts/build_sentiment_cache.py                # 生成/刷新（默认 120 日序列）
  .venv\\Scripts\\python.exe scripts/build_sentiment_cache.py --days 250     # 写更多历史快照
  .venv\\Scripts\\python.exe scripts/build_sentiment_cache.py --skip-if-fresh # 已最新则秒退（日链用）
  .venv\\Scripts\\python.exe scripts/build_sentiment_cache.py --status      # 只读查看状态（不计算）
  .venv\\Scripts\\python.exe scripts/build_sentiment_cache.py --json out.json
★依赖宽度域的口径：本脚本会**顺带**确保 `data/cache/breadth/` 也被刷新（同一张面板、同一次读取），
  避免"温度有值而宽度还是旧值"的半刷新状态。
"""
import argparse
import json
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from factors.policy import breadth_local as B      # noqa: E402
from factors.policy import sentiment_local as S    # noqa: E402


def _log(msg: str):
    print(f"[sentiment] {msg}", flush=True)


def status() -> dict:
    """只读状态：本地兜底目录覆盖 + 供应商通道是否存在（不触发任何计算）。"""
    cfg = S.load_config()
    mp = S.meta_path(cfg)
    meta = {}
    if mp.exists():
        try:
            meta = json.loads(mp.read_text(encoding="utf-8"))
        except Exception as e:                                 # noqa: BLE001
            meta = {"error": str(e)[:120]}
    snaps = S.read_snapshots(cfg)
    _vd = S.vendor_dir(cfg)
    # ★只认 market_emotion_temp<8 位日期>.json（`*.json` 会把 sentiment_meta 之类的干扰件捞进来）
    vend = sorted(_vd.glob("market_emotion_temp*????????.json")) if _vd.is_dir() else []
    lctd = B.latest_closed_trade_date()
    latest = meta.get("latest_trade_day")
    return {
        "vendor_dir": str(_vd),
        "vendor_files": len(vend),
        "vendor_latest": (vend[-1].name if vend else None),
        "local_dir": str(S.out_dir(cfg)),
        "local_files": len(snaps),
        "local_latest": (snaps[-1]["data"].get("date") if snaps else None),
        "expected_trade_day": lctd or None,
        "lag_days": (None if not (latest and lctd) else meta.get("lag_days")),
        "stale": (None if not latest else bool(meta.get("stale"))),
        "formula_version": meta.get("formula_version"),
        "n_days": meta.get("n_days"),
        "latest_temp": meta.get("latest_temp"),
        "latest_zone": meta.get("latest_zone"),
        "latest_n_used": meta.get("latest_n_used"),
        "weights": meta.get("weights"),
        "breadth_formula_version": meta.get("breadth_formula_version"),
        "warnings": meta.get("warnings", []),
        "active_channel": ("vendor" if vend else ("local_fallback" if snaps else "none")),
    }


def print_status(st: dict):
    _log("供应商通道 %s：%d 个 market_emotion_temp*.json%s"
         % (st["vendor_dir"], st["vendor_files"],
            f"（最新 {st['vendor_latest']}）" if st["vendor_latest"] else "（空 → 走本地兜底）"))
    _log("本地兜底 %s：%d 个逐日快照%s"
         % (st["local_dir"], st["local_files"],
            f"，最新数据日 {st['local_latest']}" if st["local_latest"] else "（未生成）"))
    if st["local_latest"]:
        _log("期望交易日 %s ｜ 滞后 %s 天 ｜ %s"
             % (st["expected_trade_day"] or "?", st["lag_days"],
                "⚠ 滞后" if st["stale"] else "✓ 已最新"))
        _log("最新温度 %s/100（%s）｜ 参与指标 %s/5 ｜ 宽度域口径 %s"
             % (st["latest_temp"], st["latest_zone"], st["latest_n_used"],
                st["breadth_formula_version"]))
    _log("实际生效通道：%s" % st["active_channel"])
    for w in st["warnings"] or []:
        _log("⚠ %s" % w)


def main(argv=None):
    ap = argparse.ArgumentParser(description="生成市场温度本地兜底产物（data/cache/sentiment/）")
    ap.add_argument("--days", type=int, default=None,
                    help="写多少个逐日快照（默认取 config/params.yaml::sentiment.snapshot_days）")
    ap.add_argument("--end", default=None, help="截止交易日 YYYY-MM-DD（默认最新交易日）")
    ap.add_argument("--skip-if-fresh", action="store_true",
                    help="本地兜底已覆盖最新交易日则秒退（日链/多链调用零浪费）")
    ap.add_argument("--force", action="store_true", help="忽略 --skip-if-fresh，强制重算")
    ap.add_argument("--status", action="store_true", help="只读查看状态，不计算")
    ap.add_argument("--no-breadth", action="store_true",
                    help="只写温度，不刷新宽度域（缺省会一并刷新，保证两域同一次面板）")
    ap.add_argument("--json", default=None, help="把结果（状态或生成摘要）另存为 JSON")
    a = ap.parse_args(argv)

    if a.status:
        st = status()
        print_status(st)
        if a.json:
            Path(a.json).write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
        return 0

    cfg = S.load_config()
    if not cfg.get("enabled", True):
        _log("config::sentiment.enabled=false → 跳过")
        return 0
    bcfg = B.load_config()
    lctd = B.latest_closed_trade_date()

    def _fresh(mod, meta_path, fver) -> bool:
        mp = meta_path
        if not (lctd and mp.exists()):
            return False
        try:
            meta = json.loads(mp.read_text(encoding="utf-8"))
        except Exception:                                      # noqa: BLE001
            return False
        return bool(meta.get("latest_trade_day") and meta["latest_trade_day"] >= lctd
                    and meta.get("formula_version") == fver)

    days = a.days if a.days is not None else int(cfg["snapshot_days"])
    # ★两域共用同一张面板：先算一次宽度序列，再把它作为 _panel 传给温度，避免重复读 bars.db
    b_fresh = _fresh(B, B.meta_path(bcfg), B.FORMULA_VERSION)
    s_fresh = _fresh(S, S.meta_path(cfg), S.FORMULA_VERSION)
    if a.skip_if_fresh and not a.force and b_fresh and s_fresh:
        _log("宽度域与温度域均已最新（数据日 ≥ %s，口径 %s/%s）→ 跳过"
             % (lctd, B.FORMULA_VERSION, S.FORMULA_VERSION))
        return 0

    t0 = time.time()
    try:
        # 1) 读一次面板 → 宽度逐日序列（温度直接复用该 DataFrame，不二次读库）
        panel = None
        b_res = None
        if not (a.skip_if_fresh and not a.force and b_fresh) or a.force:
            end = a.end or (lctd or None)
            need = max(int(bcfg["mom_win"]), int(cfg["mom_sent_win"])) + int(bcfg["width_win"]) + days + 10
            cal = B.calendar_days(end=end)
            sos = [d for d in cal if d <= end] if cal else []
            start = sos[-need] if len(sos) > need else (sos[0] if sos else "2000-01-01")
            panel = B.panel(start, end, {**bcfg, "adjust": cfg.get("adjust", bcfg["adjust"]),
                                         "exclude_prefixes": list(cfg.get("exclude_prefixes")
                                                                  or bcfg["exclude_prefixes"])})
            bdf, bmeta = B.series(days=days, end=end, cfg=bcfg, _panel=panel)
            b_res = B.write_series(bdf, bmeta, bcfg)
            _log("宽度域：数据日 %s ｜ 写入 %d / 跳过 %d ｜ width5 %s ｜ ind_breadth_60 %s（%s/%s）"
                 " ｜ divergence_60 %s"
                 % (b_res["latest"]["latest_trade_day"], len(b_res["written"]), len(b_res["skipped"]),
                    b_res["latest"]["latest_width5"], b_res["latest"]["latest_ind_breadth_60"],
                    b_res["latest"]["latest_n_ind_up"], b_res["latest"]["latest_n_ind"],
                    b_res["latest"]["latest_divergence_60"]))
        # 2) 温度：复用同一次面板
        s_res = S.write_snapshots(days=days, end=a.end, cfg=cfg, _panel=panel)
    except Exception as e:                                     # noqa: BLE001
        _log("生成失败：%s: %s" % (type(e).__name__, str(e)[:300]))
        return 2

    lm = s_res["latest"]
    _log("数据日 %s（期望 %s）｜ 滞后 %s 天 ｜ %s"
         % (lm["latest_trade_day"], lm.get("expected_trade_day") or "?",
            lm.get("lag_days"), "⚠ 滞后" if lm.get("stale") else "✓ 已最新"))
    _log("写入 %d 个快照、跳过 %d 个（内容未变，保持 mtime）｜目录共 %d 个"
         % (len(s_res["written"]), len(s_res["skipped"]), s_res["n_files"]))
    _log("口径 %s ｜ 宇宙 %s 只（读 %s 行）｜ 权重 %s"
         % (lm["formula_version"], lm.get("n_codes"), lm.get("n_rows"), lm["weights"]))
    _log("最新：温度 %s/100（%s）｜ 参与指标 %s/5"
         % (lm["latest_temp"], lm["latest_zone"], lm["latest_n_used"]))
    for w in lm.get("warnings") or []:
        _log("⚠ %s" % w)
    _log("产出目录：%s" % lm["out_dir"])
    _log("完成后生效通道：%s" % ("vendor（供应商产物优先）"
                               if sorted(S.vendor_dir(cfg).glob("market_emotion_temp*????????.json"))
                               else "local_fallback（本地兜底）"))
    _log("用时 %.1fs" % (time.time() - t0))
    if a.json:
        Path(a.json).write_text(json.dumps({"breadth": b_res, "sentiment": s_res},
                                           ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
