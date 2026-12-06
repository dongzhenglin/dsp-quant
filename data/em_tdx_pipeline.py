# -*- coding: utf-8 -*-
r"""data/em_tdx_pipeline.py — 盘后流水线：东财筛选 → 通达信板块 → 发预警

■ 这条流水线解决什么
  每天收盘后，用东方财富全市场截面按条件筛一批票，**直接落到通达信自定义板块**，
  同时把这批票的「上破/下破」价格做成通达信**条件预警**（PRICEWARN_）与 **TQ 策略信号**（send_warn），
  第二天开盘在通达信里就能看到「DSH 选出来的票 + 它们的预警」。

■ 步骤（每步独立 fail-soft，某步失败不影响其它步）
  0) 交易日闸门（**最先判**）：周末/非交易日直接返回 `ok=true + skipped=true`，进程 rc=0
     —— 「设计内跳过」不是失败，任务台账/页面显示「跳过」而不是红叉；`--force` 强跑，
     `--maintain` 只做数据维护（探源 + 补缺口）不选股。
  1) 数据维护：datafeed 探针（有并发上限/总预算/缓存，见 data/datafeed.py）→ autofill 补缺口
  2) 东财筛选：data/em_bridge.py 的 screen（全市场截面，估值表兜底）
  3) 写板块：data/tdx_bridge.py 的 block_write（replace；备份+原子写+回读校验）
  4) 发预警：exec_to_tdx("PRICEWARN_市场#代码,上破价,下破价") + send_warn(...) 推到 TQ 策略列表
  5) 写外部数据（可选）：signals/extern_user.txt，K 线上可见「DSH东财筛选」标记
  6) 落报告：logs/em_tdx_pipeline_<时间戳>.json（含每步 ok/错误/命中清单）

■ 用法
  python -X utf8 data/em_tdx_pipeline.py --dry-run --json
  python -X utf8 data/em_tdx_pipeline.py --json
  python -X utf8 data/em_tdx_pipeline.py --force --limit 5 --no-signals --json
  python -X utf8 data/em_tdx_pipeline.py --maintain --json     # 周末补数据，不选股
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

BASE = Path(__file__).resolve().parent.parent
TQ_DIR = Path(r"C:\new_tdx64\PYPlugins\sys")
sys.path.insert(0, str(BASE))

from data import board_perf as BP  # noqa: E402
from data import em_bridge as EM  # noqa: E402
from data import tdx_bridge as TDX  # noqa: E402


def _cfg() -> Dict[str, Any]:
    """读 config/params.yaml → data.em_tdx_pipeline（缺省用文件内默认值）。"""
    try:
        import yaml  # type: ignore
        p = BASE / "config" / "params.yaml"
        d = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        return (d.get("data") or {}).get("em_tdx_pipeline") or {}
    except Exception:
        return {}


def _json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str)


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def is_trading_day(force: bool = False) -> Dict[str, Any]:
    today = datetime.now()
    if force:
        return {"ok": True, "forced": True}
    if today.weekday() >= 5:
        return {"ok": False, "why": "周末"}
    try:
        t = TDX.tq()
        dates = t.get_trading_calendar("SH", today.strftime("%Y%m%d"), today.strftime("%Y%m%d"))
        if isinstance(dates, list) and not dates:
            return {"ok": False, "why": "TQ 日历显示今天非交易日"}
        return {"ok": True, "calendarChecked": True}
    except Exception as e:  # noqa: BLE001
        # 日历不可用时不阻塞（周末已挡掉大部分），但在报告里留痕
        return {"ok": True, "calendarChecked": False, "calendarError": str(e)[:120]}


def run(block: str = "DSH东财筛选", min_pct: float = 3.0, max_pct: Optional[float] = None,
        max_pe: Optional[float] = 80.0, min_mcap_yi: Optional[float] = 50.0,
        max_mcap_yi: Optional[float] = None, board: str = "", limit: int = 20, pages: int = 3,
        break_pct: float = 0.05, drop_pct: float = 0.05, max_alerts: int = 10,
        alerts: bool = True, signals: bool = True, signal_id: int = 1,
        dry_run: bool = False, allow_empty: bool = False, force: bool = False,
        blocks: Optional[List[str]] = None, days_n: int = 5,
        wins: Sequence[int] = (5, 20), top_boards: int = 10,
        strat: Optional[Dict[str, Any]] = None, min_vol_ratio: float = 0.0,
        probe: Optional[bool] = None, maintain: bool = False) -> Dict[str, Any]:
    started = _now_str()
    report: Dict[str, Any] = {"ok": True, "started": started, "block": block, "dryRun": dry_run, "steps": {}}

    gate = is_trading_day(force)
    report["steps"]["tradingDay"] = gate
    # ★R797：交易日闸门**前置**。旧顺序先跑 datafeed 探针 + autofill 再判闸门 ⇒
    #   2026-12-06 实测周末一次「跳过」要 78.6s，最坏 10m03s（zzshare 日历单条 363s）。
    #   现在非交易日直接返回；`--maintain` 才继续做数据维护（周末手动补数用）。
    if not gate.get("ok"):
        report["skipped"] = True
        report["skipReason"] = str(gate.get("why") or "非交易日")
        report["why"] = "非交易日跳过：%s" % (gate.get("why") or "")
        if not maintain:
            report["finished"] = _now_str()
            return report

    # 数据维护（探源 + 缺口补全）：只在交易日（或 --maintain）且非 dry-run 时做。
    if not dry_run and (gate.get("ok") or maintain):
        # ★R797：`probe_in_pipeline` 在 `data.datafeed` 下（旧实现从 `data.em_tdx_pipeline.datafeed`
        #   读，永远取不到 ⇒ 开关是死的）；这里按真实配置路径读，缺省仍为 True。
        _dfc = {}
        try:
            import yaml as _y4
            _c4 = _y4.safe_load((BASE / "config" / "params.yaml").read_text(encoding="utf-8")) or {}
            _dfc = ((_c4.get("data") or {}).get("datafeed") or {})
        except Exception:
            _dfc = {}
        want_probe = bool(_dfc.get("probe_in_pipeline", True)) if probe is None else bool(probe)
        if want_probe:
            try:
                from data import datafeed as _DF
                pr = _DF.probe()
                report["steps"]["datafeed"] = {"ok": True, "order": pr.get("order"),
                                               "cached": pr.get("cached"),
                                               "elapsedSec": pr.get("elapsedSec"),
                                               "results": [{"cap": r["cap"], "source": r["source"], "ok": r["ok"], "ms": r["ms"]}
                                                           for r in pr.get("results", [])]}
            except Exception as e:  # noqa: BLE001
                report["steps"]["datafeed"] = {"ok": False, "error": f"{type(e).__name__}: {str(e)[:100]}"}
        else:
            report["steps"]["datafeed"] = {"ok": True, "skipped": "--no-probe"}
        try:
            _af = {}
            try:
                import yaml as _y3
                _c3 = _y3.safe_load((BASE / "config" / "params.yaml").read_text(encoding="utf-8")) or {}
                _af = ((_c3.get("data") or {}).get("autofill") or {})
            except Exception:
                _af = {}
            if _af.get("enabled", False):
                from data import autofill as _AF
                _pl = _AF.plan(int(_af.get("plan_limit") or 800))
                _rn = _AF.run(int(_af.get("run_limit") or 200), int(_af.get("days") or 120))
                report["steps"]["autofill"] = {"ok": _rn.get("ok"), "plan": _pl, "run": {
                    k: _rn.get(k) for k in ("missing", "filled", "failed")}}
            else:
                report["steps"]["autofill"] = {"ok": True, "skipped": "disabled"}
        except Exception as e:  # noqa: BLE001
            report["steps"]["autofill"] = {"ok": False, "error": f"{type(e).__name__}: {str(e)[:100]}"}
    else:
        why = "dry-run" if dry_run else "non-trading"
        report["steps"]["datafeed"] = {"ok": True, "skipped": why}
        report["steps"]["autofill"] = {"ok": True, "skipped": why}

    if not gate.get("ok"):
        report["finished"] = _now_str()
        return report

    # 1) 东财筛选
    try:
        sc = EM.screen(min_pct=min_pct, max_pct=max_pct, max_pe=max_pe, min_mcap_yi=min_mcap_yi,
                       max_mcap_yi=max_mcap_yi, board=board, limit=limit, pages=pages)
        rows = sc["rows"]
        report["steps"]["screen"] = {"ok": True, "scanned": sc["scanned"], "hits": sc["hits"],
                                     "source": sc["meta"].get("source"), "tradeDate": sc["meta"].get("tradeDate")}
        report["picks"] = [{"code": r["code"], "name": r.get("name"), "price": r.get("price"),
                            "changePct": r.get("changePct"), "pe": r.get("pe"), "board": r.get("board")} for r in rows]
    except Exception as e:  # noqa: BLE001
        report["steps"]["screen"] = {"ok": False, "error": f"{type(e).__name__}: {e}"}
        report["ok"] = False
        return report

    # 板块近期涨幅（本地 .day 口径；样本需全市场，故单独取一次全量截面）
    if not rows or dry_run:
        report["boards"] = []
    else:
      try:
          bl = list(dict.fromkeys([r.get("board") for r in rows if r.get("board")]))
          full: List[Dict[str, Any]] = []
          for pg in range(1, max(1, int(pages or 3)) + 1):
              snap = EM.snapshot(page=pg, page_size=500, sort="totalMarketCap")
              full.extend(snap["rows"])
              if len(full) >= int(snap.get("total") or 0):
                  break
          report["boards"] = BP.boards_overview(full, bl, int(days_n or 5), list(wins))
          report["boardsSample"] = len(full)
      except Exception as e:  # noqa: BLE001
          report["boards"] = []
          report["boardsError"] = f"{type(e).__name__}: {e}"

    codes = [r["code"] for r in rows]
    if not codes and not allow_empty:
        report["steps"]["block"] = {"ok": False, "error": "筛选结果为空，未写板块（allow_empty=False）"}
        report["ok"] = False
        return report

    if dry_run:
        report["steps"]["block"] = {"ok": True, "skipped": "dry-run", "blocks": [{"block": b, "ok": True} for b in (blocks or [block]) if b]}
        report["steps"]["alerts"] = {"ok": True, "skipped": "dry-run", "planned": codes[:max_alerts]}
        report["steps"]["signals"] = {"ok": True, "skipped": "dry-run"}
        report["finished"] = _now_str()
        return report

    # 2) 写通达信板块（可写多个：东财筛选 + 通达信筛选，同一批票）
    names = [b for b in (blocks or [block]) if b]
    written: List[Dict[str, Any]] = []
    for nm in names:
        try:
            res = TDX.block_write(nm, "replace", codes, allow_empty=allow_empty)
            written.append({"block": nm, "ok": True, "after": res["after"], "backup": res["backup"],
                            "verified": res.get("verified"), "filename": res["block"]["filename"]})
        except Exception as e:  # noqa: BLE001
            written.append({"block": nm, "ok": False, "error": f"{type(e).__name__}: {e}"})
    report["steps"]["block"] = {"ok": all(w.get("ok") for w in written) and bool(written),
                                "blocks": written,
                                "after": (written[0].get("after") if written else 0)}
    if not report["steps"]["block"]["ok"] and not all(w.get("ok") for w in written):
        report["ok"] = False

    # 3) 发预警（PRICEWARN_ + send_warn）
    if alerts:
        detail: List[Dict[str, Any]] = []
        ok_n = 0
        # ★只给「强势板块」的票设预警：板块 5 日涨幅全市场排名前 N（0=不限）
        strong_boards: List[str] = []
        board_rank: Dict[str, int] = {}
        if top_boards and int(top_boards) > 0:
            for b in (report.get("boards") or []):
                rk = b.get("rank5")
                if rk is not None:
                    board_rank[str(b.get("board"))] = int(rk)
            strong_boards = [k for k, v in board_rank.items() if v <= int(top_boards)]
        target_rows = [r for r in rows if (not strong_boards) or (str(r.get("board")) in strong_boards)]
        # 量能过滤：只给放量的票设预警（min_volume_ratio<=0 关闭）
        vr_min = float(min_vol_ratio or 0)
        vol_skipped = []
        if vr_min > 0:
            from data import board_perf as _BP
            kept = []
            for r in target_rows:
                try:
                    days = _BP.read_days(r["code"], 40)
                    vols = [float(d.get("volume") or 0) for d in days]
                    vr = (sum(vols[-3:]) / 3) / (sum(vols[-20:]) / 20) if len(vols) >= 24 and sum(vols[-20:]) > 0 else 0
                except Exception:
                    vr = 0
                if vr >= vr_min:
                    kept.append(r)
                else:
                    vol_skipped.append({"code": r["code"], "vr": round(vr, 2)})
            target_rows = kept
            report["alertsVolumeFilter"] = {"minRatio": vr_min, "skipped": len(vol_skipped),
                                            "skippedDetail": vol_skipped[:20]}
        report["strongBoards"] = sorted(strong_boards, key=lambda k: board_rank.get(k, 999))
        try:
            t = TDX.tq()
            stamp = datetime.now().strftime("%Y%m%d%H%M%S")
            for r in target_rows[:max(1, max_alerts)]:
                code6 = r["code"]
                price = float(r.get("price") or 0)
                if price <= 0:
                    detail.append({"code": code6, "ok": False, "error": "无价格"})
                    continue
                upper = round(price * (1 + break_pct), 2)
                lower = round(price * (1 - drop_pct), 2)
                mk = 1 if code6.startswith(("6", "9", "5")) else (2 if code6.startswith(("8", "4", "92")) else 0)
                item: Dict[str, Any] = {"code": code6, "upper": upper, "lower": lower,
                                        "board": r.get("board"), "boardRank5": board_rank.get(str(r.get("board")))}
                try:
                    rr = t.exec_to_tdx(f"PRICEWARN_{mk}#{code6},{upper:.2f},{lower:.2f}")
                    item["priceWarn"] = (rr or {}).get("ErrorId") == "0"
                except Exception as e:  # noqa: BLE001
                    item["priceWarn"] = False
                    item["priceWarnError"] = str(e)[:100]
                try:
                    rw = t.send_warn(stock_list=[TDX.tq_code(code6)], time_list=[stamp],
                                     price_list=[f"{upper:.2f}"], close_list=[f"{price:.2f}"],
                                     volum_list=["0"], bs_flag_list=["1"], warn_type_list=["1"],
                                     reason_list=[f"DSH东财筛选 {float(r.get('changePct') or 0):+.1f}%"], count=1)
                    item["sendWarn"] = (rw or {}).get("ErrorId") == "0"
                except Exception as e:  # noqa: BLE001
                    item["sendWarn"] = False
                    item["sendWarnError"] = str(e)[:100]
                ok_n += 1 if (item.get("priceWarn") or item.get("sendWarn")) else 0
                detail.append(item)
            report["steps"]["alerts"] = {"ok": True, "sent": ok_n, "total": len(detail), "detail": detail}
        except Exception as e:  # noqa: BLE001
            report["steps"]["alerts"] = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    else:
        report["steps"]["alerts"] = {"ok": True, "skipped": "--no-alert"}

    # 3b) 掘金策略移植：多策略共识 → 独立板块
    if strat and strat.get("enabled"):
        try:
            from data import strategies as S
            names = list(strat.get("names") or S.STRATEGIES.keys())
            cons = S.consensus(names, top=int(strat.get("top") or 20), min_votes=int(strat.get("min_votes") or 2),
                                mode=str(strat.get("mode") or "equal"))
            sblock = str(strat.get("block") or "DSH策略选股")
            info: Dict[str, Any] = {"names": names, "consensus": cons, "block": sblock}
            if cons:
                r = TDX.block_write(sblock, "replace", [c["code"] for c in cons], allow_empty=True)
                info["after"] = r["after"]
                info["verified"] = r.get("verified")
            report["strategies"] = info
            report["steps"]["strategies"] = {"ok": True, "block": sblock, "n": len(cons)}
        except Exception as e:  # noqa: BLE001
            report["steps"]["strategies"] = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    else:
        report["steps"]["strategies"] = {"ok": True, "skipped": "disabled"}
    tq_cfg = _cfg().get("tq_strategies") or {}
    if dry_run:
        report["steps"]["tqStrategies"] = {"ok": True, "skipped": "dry-run"}
    elif tq_cfg.get("enabled", False):
        report["steps"]["tqStrategies"] = _run_tq_scripts(tq_cfg)
    else:
        report["steps"]["tqStrategies"] = {"ok": True, "skipped": "disabled"}
    uni = (_cfg().get("unified") or {})
    if dry_run:
        report["steps"]["unified"] = {"ok": True, "skipped": "dry-run"}
    elif uni.get("enabled", False):
        try:
            from data import select_unified as _SU
            ud = _SU.build(int(uni.get("top") or 20))
            codes_u = [p["code"] for p in ud["picks"]]
            if codes_u:
                from data import tdx_bridge as _TB2
                w = _TB2.block_write(str(uni.get("block") or "DSH精选"), "replace", codes_u)
                report["steps"]["unified"] = {"ok": bool(w.get("ok")), "picks": len(codes_u),
                                              "block": uni.get("block"), "sources": ud.get("sources")}
                report["unifiedPicks"] = ud["picks"][:10]
            else:
                report["steps"]["unified"] = {"ok": False, "error": "无≥2源候选"}
        except Exception as e:  # noqa: BLE001
            report["steps"]["unified"] = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    else:
        report["steps"]["unified"] = {"ok": True, "skipped": "disabled"}
    led = (_cfg().get("ledger") or {})
    if dry_run:
        report["steps"]["ledger"] = {"ok": True, "skipped": "dry-run"}
    elif led.get("enabled", False):
        try:
            from data import signal_ledger as _SL
            report["steps"]["ledger"] = _SL.record()
        except Exception as e:  # noqa: BLE001
            report["steps"]["ledger"] = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    else:
        report["steps"]["ledger"] = {"ok": True, "skipped": "disabled"}
    att = (_cfg().get("attribution") or {})
    if dry_run:
        report["steps"]["attribution"] = {"ok": True, "skipped": "dry-run"}
    elif att.get("enabled", False):
        try:
            from data import signal_ledger as _SL2
            ev = _SL2.evaluate(horizon=int(att.get("horizon") or 5))
            srcs = [s for s in (ev.get("sources") or []) if s.get("avgExcess") is not None]
            srcs.sort(key=lambda s: -(s.get("avgExcess") or 0))
            report["steps"]["attribution"] = {"ok": True, "sources": len(srcs),
                                              "top": srcs[:5], "bottom": srcs[-3:]}
        except Exception as e:  # noqa: BLE001
            report["steps"]["attribution"] = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    else:
        report["steps"]["attribution"] = {"ok": True, "skipped": "disabled"}
    if dry_run:
        report["steps"]["ops"] = {"ok": True, "skipped": "dry-run"}
    else:
        try:
            from data import ledger_ops as _LO
            ops = {}
            try:
                ops["ranking"] = _LO.ranking(int(att.get("horizon") or 5))
                ops["ranking"]["top"] = [{"source": x["source"], "excess": x.get("avgExcess")}
                                         for x in ops["ranking"].get("hist", [])[:5]]
                ops["ranking"].pop("hist", None)
            except Exception as e:  # noqa: BLE001
                ops["ranking"] = {"ok": False, "error": str(e)[:80]}
            try:
                ops["paper"] = _LO.paper_track(int(att.get("horizon") or 5))
            except Exception as e:  # noqa: BLE001
                ops["paper"] = {"ok": False, "error": str(e)[:80]}
            try:
                import json as _j2
                from pathlib import Path as _P2
                _wf = _P2(str(BASE / "logs" / "cache" / "source_weights.json"))
                stale = True
                if _wf.exists():
                    _d = _j2.loads(_wf.read_text(encoding="utf-8"))
                    from datetime import datetime as _dt2
                    stale = (_dt2.now() - _dt2.strptime(_d.get("updated", "")[:10], "%Y-%m-%d")).days > 30
                ops["weights"] = _LO.auto_weights(int(att.get("horizon") or 5)) if stale else {"ok": True, "skipped": "fresh"}
            except Exception as e:  # noqa: BLE001
                ops["weights"] = {"ok": False, "error": str(e)[:80]}
            report["steps"]["ops"] = {"ok": True, **ops}
        except Exception as e:  # noqa: BLE001
            report["steps"]["ops"] = {"ok": False, "error": f"{type(e).__name__}: {e}"}

    # 4) 外部数据（K 线可见）
    if signals:
        try:
            entries = [{"code": r["code"], "text": f"东财筛选{float(r.get('changePct') or 0):+.1f}%",
                        "value": float(r.get("changePct") or 0), "signalId": signal_id} for r in rows[:limit]]
            sig = TDX.signals("write", entries, mode="merge", allow_empty=False)
            report["steps"]["signals"] = {"ok": True, "after": sig["after"], "backup": sig["backup"]}
        except Exception as e:  # noqa: BLE001
            report["steps"]["signals"] = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    else:
        report["steps"]["signals"] = {"ok": True, "skipped": "--no-signals"}

    report["finished"] = _now_str()
    return report


def _run_tq_scripts(cfg_s: Dict[str, Any]) -> Dict[str, Any]:
    """按顺序跑 TQ 策略脚本（客户端内），每个约 40-120 秒。"""
    scripts = cfg_s.get("scripts") or []
    py = str(BASE / ".venv" / "Scripts" / "python.exe")
    results: List[Dict[str, Any]] = []
    for s in scripts:
        f = TQ_DIR / str(s.get("file") or "")
        name = s.get("name") or f.stem
        if not f.exists():
            results.append({"name": name, "ok": False, "error": "脚本不存在"})
            continue
        try:
            p = subprocess.run([py, "-X", "utf8", str(f)], cwd=str(TQ_DIR),
                               capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=int(cfg_s.get("timeout") or 900))
            tail = [x for x in (p.stdout or "").strip().splitlines() if x][-3:]
            ok = p.returncode == 0 and any("已写入板块" in x for x in tail)
            results.append({"name": name, "ok": ok, "rc": p.returncode, "tail": tail})
        except Exception as e:  # noqa: BLE001
            results.append({"name": name, "ok": False, "error": f"{type(e).__name__}: {str(e)[:100]}"})
    return {"ok": all(r.get("ok") for r in results) and bool(results), "results": results}


def _report_path() -> Path:
    d = BASE / "logs"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"em_tdx_pipeline_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="盘后流水线：东财筛选 → 通达信板块 → 预警")
    p.add_argument("--json", action="store_true")
    p.add_argument("--block", default=None)
    p.add_argument("--blocks", default="", help="逗号分隔的多个板块名（默认读配置 blocks）")
    p.add_argument("--min-pct", type=float, default=None)
    p.add_argument("--max-pct", type=float, default=None)
    p.add_argument("--max-pe", type=float, default=None)
    p.add_argument("--min-mcap-yi", type=float, default=None)
    p.add_argument("--max-mcap-yi", type=float, default=None)
    p.add_argument("--board", default="")
    p.add_argument("--limit", type=int, default=None)
    p.add_argument("--pages", type=int, default=None)
    p.add_argument("--break-pct", type=float, default=None)
    p.add_argument("--drop-pct", type=float, default=None)
    p.add_argument("--max-alerts", type=int, default=None)
    p.add_argument("--no-alert", action="store_true")
    p.add_argument("--no-signals", action="store_true")
    p.add_argument("--signal-id", type=int, default=None)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--allow-empty", action="store_true")
    p.add_argument("--force", action="store_true")
    # ★R797：非交易日默认直接跳过（rc=0）；--maintain 时仍做数据维护（补缺口/探源）
    p.add_argument("--maintain", action="store_true", help="非交易日也做数据维护（探源+补缺口），但不选股")
    p.add_argument("--no-probe", action="store_true", help="本轮不跑 datafeed 探针")
    p.add_argument("--days", type=int, default=None, help="板块近期涨幅窗口（交易日，默认 5）")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    a = build_parser().parse_args(argv)
    c = _cfg()
    f = c.get("filters") or {}
    al = c.get("alerts") or {}
    sg = c.get("signals") or {}
    try:
        rep = run(block=(a.block or c.get("block") or "DSH东财筛选"),
                  min_pct=(a.min_pct if a.min_pct is not None else float(f.get("min_pct", 3.0))),
                  max_pct=(a.max_pct if a.max_pct is not None else f.get("max_pct")),
                  max_pe=(a.max_pe if a.max_pe is not None else float(f.get("max_pe", 80.0))),
                  min_mcap_yi=(a.min_mcap_yi if a.min_mcap_yi is not None else float(f.get("min_mcap_yi", 50.0))),
                  max_mcap_yi=(a.max_mcap_yi if a.max_mcap_yi is not None else f.get("max_mcap_yi")),
                  board=(a.board if a.board else str(f.get("board") or "")),
                  limit=(a.limit if a.limit is not None else int(f.get("limit", 20))),
                  pages=(a.pages if a.pages is not None else int(f.get("pages", 3))),
                  break_pct=(a.break_pct if a.break_pct is not None else float(al.get("break_pct", 0.05))),
                  drop_pct=(a.drop_pct if a.drop_pct is not None else float(al.get("drop_pct", 0.05))),
                  max_alerts=(a.max_alerts if a.max_alerts is not None else int(al.get("max_alerts", 10))),
                  alerts=(not a.no_alert) and bool(al.get("enabled", True)),
                  signals=(not a.no_signals) and bool(sg.get("enabled", True)),
                  signal_id=(a.signal_id if a.signal_id is not None else int(sg.get("signal_id", 1))),
                  dry_run=a.dry_run, allow_empty=a.allow_empty, force=a.force,
                  days_n=(a.days if a.days is not None else int((c.get("boards_days") or 5))),
                  wins=tuple(c.get("boards_windows") or (5, 20)),
                  top_boards=int(al.get("top_boards") or 0),
                  strat=(c.get("strategies") or None),
                  min_vol_ratio=float(al.get("min_volume_ratio") or 0),
                  probe=(False if a.no_probe else None),
                  maintain=bool(a.maintain),
                  blocks=([x.strip() for x in a.blocks.split(",") if x.strip()] if a.blocks
                          else (c.get("blocks") or None)))
    except Exception as e:  # noqa: BLE001
        rep = {"ok": False, "error": f"{type(e).__name__}: {e}", "finished": _now_str()}
    path = _report_path()
    path.write_text(_json(rep), encoding="utf-8")
    rep["reportPath"] = str(path)
    if a.json:
        print(_json(rep))
    else:
        print(f"pipeline ok={rep.get('ok')} block={rep.get('block')} picks={len(rep.get('picks') or [])}")
        for k, v in (rep.get("steps") or {}).items():
            print(f"  {k}: {_json(v)[:300]}")
        print("report:", path)
    return 0 if rep.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
