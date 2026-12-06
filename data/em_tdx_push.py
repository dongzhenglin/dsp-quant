# -*- coding: utf-8 -*-
r"""data/em_tdx_push.py — 盘后 15:20 推送：命中清单 + 对应板块 + 板块近期涨幅 + 预警价

■ 消息内容
  - 只发前 N 只（默认 10，`data.em_tdx_push.max_items`）
  - 每只：代码 名称 现价 涨幅 PE ｜ 所属行业板块（今日 / N日 板块涨幅）｜ 上破/下破预警价
  - 汇总：落盘的板块名与只数、板块近期涨幅（N 日，样本数 n）、报告路径

■ 通道
  - dshim：DSH-IM 主动投递（可到私人微信）POST /api/dsh-im/delivery/messages
  - console / wecom / dingtalk / feishu / webhook：走 monitor/notify.py
  - 未配置时明确报错，同时把消息写 logs/notify/em_tdx_push_*.md

■ 用法
  python -X utf8 data/em_tdx_push.py --json
  python -X utf8 data/em_tdx_push.py --channels "dshim,console" --json
  python -X utf8 data/em_tdx_push.py --dry-run --json
  python -X utf8 data/em_tdx_push.py --report logs/em_tdx_pipeline_xxx.json
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))


def _json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str)


def _cfg() -> Dict[str, Any]:
    try:
        import yaml  # type: ignore
        d = yaml.safe_load((BASE / "config" / "params.yaml").read_text(encoding="utf-8")) or {}
        return (d.get("data") or {}).get("em_tdx_push") or {}
    except Exception:
        return {}


def _pipe_alerts() -> Dict[str, float]:
    try:
        import yaml  # type: ignore
        d = yaml.safe_load((BASE / "config" / "params.yaml").read_text(encoding="utf-8")) or {}
        a = ((d.get("data") or {}).get("em_tdx_pipeline") or {}).get("alerts") or {}
        return {"break": float(a.get("break_pct", 0.05)), "drop": float(a.get("drop_pct", 0.05))}
    except Exception:
        return {"break": 0.05, "drop": 0.05}


def latest_report(max_age_hours: float = 24.0, explicit: str = "") -> Optional[Path]:
    if explicit:
        p = Path(explicit)
        if not p.is_absolute():
            p = BASE / p
        return p if p.exists() else None
    logs = BASE / "logs"
    files = sorted(logs.glob("em_tdx_pipeline_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    cutoff = datetime.now() - timedelta(hours=max_age_hours)
    for p in files:
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if data.get("picks") or data.get("skipped"):
            return p if datetime.fromtimestamp(p.stat().st_mtime) >= cutoff else None
    return None


def _fmt_board_compact(bp: Dict[str, Any]) -> str:
    parts = []
    for w in (5, 20):
        v = bp.get(f"d{w}")
        if v is None:
            continue
        rk = bp.get(f"rank{w}")
        parts.append(f"{w}日{v:+.2f}%" + (f"({rk})" if rk else ""))
    return " ".join(parts)


def _fmt_board(bp: Dict[str, Any]) -> str:
    """板块一行：今/5日/20日 + 全市场行业排名。"""
    parts = []
    if bp.get("day1") is not None:
        parts.append(f"今{bp['day1']:+.2f}%")
    for w in (5, 20):
        v = bp.get(f"d{w}")
        if v is None:
            continue
        rk = bp.get(f"rank{w}")
        tot = bp.get("totalBoards")
        parts.append(f"{w}日{v:+.2f}%" + (f"（{rk}/{tot}）" if rk and tot else ""))
    if not parts:
        v = bp.get("dayN")
        if v is not None:
            parts.append(f"{bp.get('days', 5)}日{v:+.2f}%")
    return " ".join(parts)


def _vol3(code: str) -> Dict[str, Any]:
    """量能代理：近 3 日量均 / 20 日量均 + 3 日涨幅（.day 口径）。"""
    try:
        from data import board_perf as BP
        rows = BP.read_days(code, 40)
        if len(rows) < 24:
            return {}
        vols = [float(r.get("volume") or 0) for r in rows]
        cl = [float(r.get("close") or 0) for r in rows]
        v3 = sum(vols[-3:]) / 3
        v20 = sum(vols[-20:]) / 20
        ratio = v3 / v20 if v20 > 0 else None
        ret3 = (cl[-1] / cl[-4] - 1) * 100 if len(cl) >= 4 and cl[-4] > 0 else None
        return {"vr": round(ratio, 2) if ratio else None, "r3": round(ret3, 2) if ret3 is not None else None}
    except Exception:
        return {}


def _brief(limit: int = 8, ths_block: str = "") -> Optional[Dict[str, Any]]:
    """研究简报（tools/research_brief 同源）。"""
    try:
        import sys as _s
        _s.path.insert(0, str(BASE / "tools"))
        import research_brief as RB
        return RB.build(limit, ths_block)
    except Exception:
        return None


def build_message(rep: Dict[str, Any], max_items: int = 10) -> Dict[str, str]:
    picks = rep.get("picks") or []
    steps = rep.get("steps") or {}
    scr = steps.get("screen") or {}
    alerts = {d.get("code"): d for d in ((steps.get("alerts") or {}).get("detail") or [])}
    blk = steps.get("block") or {}
    names: List[str] = []
    for b in (blk.get("blocks") or []):
        if isinstance(b, str):
            names.append(b)
        elif isinstance(b, dict) and b.get("ok"):
            names.append(b.get("block"))
    boards = {b.get("board"): b for b in (rep.get("boards") or []) if isinstance(b, dict)}
    try:
        import yaml as _y
        _d = _y.safe_load((BASE / "config" / "params.yaml").read_text(encoding="utf-8")) or {}
        _top = int((((_d.get("data") or {}).get("em_tdx_pipeline") or {}).get("alerts") or {}).get("top_boards") or 0)
    except Exception:
        _top = 0
    strong = {b for b, v in boards.items() if _top and (v.get("rank5") or 999) <= _top}
    date = scr.get("tradeDate") or datetime.now().strftime("%Y-%m-%d")
    total = len(picks)
    # ★只展示强势板块：板块 5 日排名 ≤ top_boards 的命中股
    strong_picks = [p for p in picks if str(p.get("board") or "") in strong] if strong else []
    shown = strong_picks if strong_picks else picks
    show = shown[:max_items]
    head = (f"【DSH 盘后筛选】{date} · 强势板块 {len(shown)} 只（命中 {total}）"
            if strong_picks else f"【DSH 盘后筛选】{date} · 命中 {total} 只")
    if rep.get("skipped"):
        return {"title": f"【DSH 盘后筛选】{date} · 未执行", "content": f"{rep.get('why') or '非交易日跳过'}\n"}

    scope = (f"，只展示 5 日排名前 {_top} 板块中的 {len(strong_picks)} 只" if strong_picks
             else (f"，按市值推送前 {len(show)} 只" if total > len(show) else ""))
    lines = [f"扫 {scr.get('scanned', '?')} 只 / 命中 {total} 只（源 {scr.get('source', '?')}）" + scope, ""]
    al = _pipe_alerts()
    compact = total > 12
    for i, p in enumerate(show, 1):
        code = p.get("code")
        a = alerts.get(code) or {}
        pct = p.get("changePct")
        pct_s = f"{float(pct):+.2f}%" if isinstance(pct, (int, float)) else ""
        pe = p.get("pe")
        pe_s = "" if compact else (f" PE{float(pe):.1f}" if isinstance(pe, (int, float)) and pe and float(pe) > 0 else "")
        bd = p.get("board") or ""
        bp = boards.get(bd) or {}
        fb = _fmt_board_compact(bp) if compact else _fmt_board(bp)
        mark = "★" if bd in strong else ""
        b_s = (f"｜{mark}{bd} {fb}" if fb else (f"｜{mark}{bd}" if bd else ""))
        if a.get("upper") is not None:
            warn = f"｜上破 {a['upper']:.2f} / 下破 {a['lower']:.2f}"
        elif isinstance(p.get("price"), (int, float)) and p["price"] > 0:
            up = round(float(p["price"]) * (1 + al["break"]), 2)
            dn = round(float(p["price"]) * (1 - al["drop"]), 2)
            warn = f"｜预警价 上破 {up:.2f} / 下破 {dn:.2f}（±{al['break'] * 100:.0f}% 计划）"
        else:
            warn = ""
        vv = _vol3(code)
        vol_s = ""
        if vv.get("vr"):
            vol_s = f"｜量能×{vv['vr']} 3日{vv['r3']:+.1f}%"
        lines.append(f"{i}. {code} {p.get('name') or ''} {p.get('price')} {pct_s}{pe_s}{b_s}{warn}{vol_s}")
    if len(shown) > len(show):
        lines.append(f"… 其余 {len(shown) - len(show)} 只见报告")

    lines.append("")
    lines.append(f"板块落盘：{' / '.join(names) if names else '（未写）'}（各 {blk.get('after', 0)} 只，内容相同）")
    if boards:
        used = {str(p.get("board")) for p in show if p.get("board")}
        vals = [b for k, b in boards.items() if k in used] or list(boards.values())
        if compact:
            names_only = [str(b.get("board")) for b in vals]
            head_names = "、".join(names_only[:8]) + ("…" if len(names_only) > 8 else "")
            label = "强势板块" if strong_picks else "板块"
            lines.append(f"{label}覆盖 {len(names_only)} 个（{head_names}）；括号内为该板块全市场排名/128")
        else:
            bs = [f"{b.get('board')} {_fmt_board(b)}".strip() for b in vals]
            lines.append("板块涨幅（排名=全市场行业板块）：" + "｜".join(bs))
    st = rep.get("strategies") or {}
    cons = st.get("consensus") or []
    if cons:
        lines.append("")
        lines.append(f"策略共识（{len(cons)} 只，多策略同选，入板块「{st.get('block') or 'DSH策略选股'}」）：")
        for i, c in enumerate(cons[:10], 1):
            lines.append(f"{i}. {c.get('code')} {c.get('name')} ×{c.get('votes')}（{'/'.join(c.get('strategies') or [])}）")
        if len(cons) > 10:
            lines.append(f"… 其余 {len(cons) - 10} 只见报告")

    al_step = steps.get("alerts") or {}
    if al_step.get("sent") is not None:
        scope = "强势板块（5日排名前 10）" if _top else "全部命中"
        try:
            import yaml as _y2
            _d2 = _y2.safe_load((BASE / "config" / "params.yaml").read_text(encoding="utf-8")) or {}
            _vr = float((((_d2.get("data") or {}).get("em_tdx_pipeline") or {}).get("alerts") or {}).get("min_volume_ratio") or 0)
        except Exception:
            _vr = 0
        vol_note = f"，量能≥{_vr:g}" if _vr > 0 else ""
        lines.append(f"条件预警：{scope}中的 {al_step.get('sent', 0)} 只{vol_note}（上破/下破价格已写入通达信；★=强势板块）")
    brief = rep.get("brief")
    if brief:
        lines.append("")
        sb = brief.get("strongBoards") or []
        lines.append("【研究简报】强势板块：" + ("、".join(sb[:8]) if sb else "无"))
        for title, key, n in (("共识", "consensus", 5), ("质量价值", "valueQuality", 5),
                              ("强势板块超跌", "strongBoardDips", 5)):
            rows = brief.get(key) or []
            if not rows:
                continue
            lines.append(f"{title}：")
            for i, r in enumerate(rows[:n], 1):
                lines.append(f"{i}. {r['code']} {r['name']}｜{r['board']} {r['boardPerf']}｜PE {r['pe']} PB {r['pb']}")
    df = ((rep.get("steps") or {}).get("datafeed") or {})
    if df.get("ok") and df.get("results"):
        bad = sorted({r["source"] for r in df["results"] if not r.get("ok")})
        if bad:
            lines.append("")
            lines.append("⚠ 数据源告警：" + "、".join(bad) + " 本轮不可用（已自动切到备用源）")
    att = ((rep.get("steps") or {}).get("attribution") or {})
    if att.get("ok") and att.get("top"):
        lines.append("")
        lines.append("【源归因（5日超额，2016 起）】")
        for r in att["top"][:3]:
            lines.append(f"▲ {r['source'].replace('HIST:', '')}：超额 {r['avgExcess']:+.3f}% 胜率 {r['hitRate']}%（{r['periods']}期）")
        for r in (att.get("bottom") or []):
            if (r.get("avgExcess") or 0) < 0:
                lines.append(f"▼ {r['source'].replace('HIST:', '')}：超额 {r['avgExcess']:+.3f}% 胜率 {r['hitRate']}%")
    ops = ((rep.get("steps") or {}).get("ops") or {})
    pp = ops.get("paper") or {}
    if pp.get("ok") is not None:
        if (pp.get("periods") or 0) > 0:
            lines.append("")
            lines.append(f"【纸面跟踪 DSH精选】{pp['periods']} 期 ｜ 累计 {pp.get('cumRet'):+.2f}% ｜ 胜率 {pp.get('winRate')}% ｜ 净值 {pp.get('nav')}")
        else:
            lines.append("")
            lines.append("【纸面跟踪 DSH精选】暂无结算期（每日累积，T+5 结算）")
    uni = rep.get("unifiedPicks") or []
    if uni:
        lines.append("")
        lines.append("【多源精选（≥2 源投票）】")
        for i, r in enumerate(uni[:5], 1):
            lines.append(f"{i}. {r['code']} {r['name']}｜{r['votes']} 源｜PE {r['pe']} PB {r['pb']}｜"
                         f"{'L2b✓' if r.get('l2b') else 'L2b-'}")
    for pool in (rep.get("poolBriefs") or []):
        lines.append("")
        lines.append(f"【{pool.get('thsBlock')} 池内候选（{pool.get('thsMembers')} 只）】")
        any_row = False
        for title, key in (("共识", "consensus"), ("质量价值", "valueQuality")):
            rows = pool.get(key) or []
            if not rows:
                continue
            any_row = True
            lines.append(f"{title}：")
            for i, r in enumerate(rows[:4], 1):
                lines.append(f"{i}. {r['code']} {r['name']}｜{r['board']} {r['boardPerf']}｜PE {r['pe']} PB {r['pb']}")
        if not any_row:
            lines.append("（池内今日无候选）")
    if rep.get("reportPath"):
        lines.append(f"报告：{rep['reportPath']}")
    return {"title": head, "content": "\n".join(lines)}


# ------------------------------------------------------------------ DSH-IM 主动投递（微信）

def _dshim_cfg() -> Dict[str, Any]:
    return (_cfg().get("dshim") or {})


def _host_base(explicit: str = "") -> str:
    """找到 DSH Host 的 WebServer 地址（优先配置；否则探测 Host 进程监听端口）。"""
    if explicit:
        return explicit.rstrip("/")
    import subprocess
    ports: List[str] = []
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            "$ids=(Get-Process | Where-Object { $_.ProcessName -like '*Harness*' }).Id;"
                            "if(-not $ids){ exit 1 };"
                            "(Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | Where-Object { $ids -contains $_.OwningProcess } | Select-Object -ExpandProperty LocalPort -Unique) -join ','"],
                           capture_output=True, text=True, timeout=25)
        ports = [x.strip() for x in (r.stdout or "").strip().split(",") if x.strip().isdigit()]
    except Exception:
        ports = []
    for port in ports:
        base = "http://127.0.0.1:" + port
        try:
            req = urllib.request.Request(base + "/api/dsh-im/delivery/messages",
                                         data=b'{"botId":"__probe__","targetId":"__probe__","text":"probe"}',
                                         headers={"Content-Type": "application/json"}, method="POST")
            urllib.request.urlopen(req, timeout=5)
            return base
        except urllib.error.HTTPError as e:
            try:
                body = json.loads(e.read().decode("utf-8", "replace"))
                if (body.get("error") or {}).get("code") in ("unknown-bot", "unknown-target", "bad-request"):
                    return base
            except Exception:
                pass
        except Exception:
            pass
    return ""


def _dshim_send(title: str, content: str, dry_run: bool = False) -> Dict[str, Any]:
    """POST /api/dsh-im/delivery/messages（botId + targetId）。"""
    c = _dshim_cfg()
    bot = str(c.get("botId") or "").strip()
    target = str(c.get("targetId") or "").strip()
    out: Dict[str, Any] = {"channel": "dshim", "ok": False, "botId": bot, "targetId": target}
    if not bot or not target:
        out["msg"] = "未配置 dshim.botId / dshim.targetId（设置→IM机器人→齿轮→新建目标→复制调用参数）"
        return out
    base = _host_base(str(c.get("baseUrl") or ""))
    if not base:
        out["msg"] = "找不到 DSH Host 的 WebServer（确认 dsh 在运行）"
        return out
    out["baseUrl"] = base + "/api/dsh-im/delivery/messages"
    if dry_run:
        out.update({"ok": True, "msg": "dry-run"})
        return out
    text = (title + "\n\n" + content) if title else content
    attempts = max(1, int(c.get("retries") or 3))
    for i in range(attempts):
        if i:
            time.sleep(5)
        try:
            req = urllib.request.Request(base + "/api/dsh-im/delivery/messages",
                                         data=json.dumps({"botId": bot, "targetId": target, "text": text,
                                                          "format": "markdown"}).encode("utf-8"),
                                         headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=25) as resp:
                body = json.loads(resp.read().decode("utf-8", "replace") or "{}")
            out["ok"] = bool(body.get("sent"))
            out["msg"] = "sent" if out["ok"] else json.dumps(body, ensure_ascii=False)[:300]
            if out["ok"]:
                break
        except urllib.error.HTTPError as e:
            try:
                body = json.loads(e.read().decode("utf-8", "replace") or "{}")
            except Exception:
                body = {}
            out["msg"] = "HTTP " + str(e.code) + " " + json.dumps(body.get("error") or body, ensure_ascii=False)[:300]
            if e.code in (400, 404, 409, 422):
                break
        except Exception as e:  # noqa: BLE001
            out["msg"] = type(e).__name__ + ": " + str(e)
    out["attempts"] = attempts
    return out


# ------------------------------------------------------------------ 发送

def push(message: Dict[str, str], channels: Optional[List[str]] = None, dry_run: bool = False) -> Dict[str, Any]:
    out: Dict[str, Any] = {"ok": True, "title": message["title"], "channels": channels,
                           "delivered": 0, "results": [], "dryRun": dry_run}
    paths = BASE / "logs" / "notify"
    paths.mkdir(parents=True, exist_ok=True)
    md = paths / f"em_tdx_push_{datetime.now().strftime('%Y%m%d_%H%M%S')}.md"
    md.write_text(f"# {message['title']}\n\n{message['content']}\n", encoding="utf-8")
    out["messagePath"] = str(md)

    want = list(channels or [])
    if "dshim" in want or not want:
        want = [c for c in want if c != "dshim"]
        dm = _dshim_send(message["title"], message["content"], dry_run)
        out["results"].append(dm)
        if dm.get("ok"):
            out["delivered"] += 1

    try:
        from monitor import notify  # noqa: WPS433
        res = notify.push(message["title"], message["content"], channels=want, dry_run=dry_run)
        more = res.get("results") if isinstance(res, dict) else res
        out["results"] += list(more or [])
        out["delivered"] = sum(1 for r in out["results"] if r.get("ok"))
        if not out["delivered"]:
            out["reason"] = "没有生效通道（检查 dshim.targetId / wecom.webhook）"
    except Exception as e:  # noqa: BLE001
        out.update({"ok": False, "error": f"{type(e).__name__}: {e}"})
    return out


def run(report: str = "", channels: Optional[List[str]] = None, dry_run: bool = False,
        max_items: Optional[int] = None, max_age_hours: Optional[float] = None) -> Dict[str, Any]:
    cfg = _cfg()
    ch = channels or cfg.get("channels") or ["dshim", "console"]
    limit = max_items if max_items is not None else int(cfg.get("max_items") or 10)
    age = max_age_hours if max_age_hours is not None else float(cfg.get("max_age_hours") or 24.0)
    rp = latest_report(age, report)
    if not rp:
        return {"ok": False, "error": f"没有找到最近 {age:.0f} 小时内的流水线报告", "channels": ch}
    try:
        rep = json.loads(rp.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"报告解析失败：{e}", "report": str(rp)}
    rep.setdefault("reportPath", str(rp))
    if not rep.get("boards"):
        try:
            from data import board_perf as BP
            from data import em_bridge as EM
            rows = []
            for pg in range(1, 13):
                snap = EM.snapshot(page=pg, page_size=500, sort="totalMarketCap")
                rows.extend(snap["rows"])
                if len(rows) >= int(snap.get("total") or 0):
                    break
            boards = list(dict.fromkeys([p.get("board") for p in (rep.get("picks") or []) if p.get("board")]))
            rep["boards"] = BP.boards_overview(rows, boards, 5)
        except Exception as e:  # noqa: BLE001
            rep["boardsError"] = f"{type(e).__name__}: {e}"
    if cfg.get("add_brief", True):
        b = _brief(8)
        if b:
            rep["brief"] = b
        pools = cfg.get("ths_blocks") or []
        if isinstance(pools, str):
            pools = [pools]
        if not pools and cfg.get("ths_block"):
            pools = [cfg["ths_block"]]
        pool_briefs = []
        for pool in pools[:4]:
            pb = _brief(4, str(pool))
            if pb:
                pool_briefs.append(pb)
        if pool_briefs:
            rep["poolBriefs"] = pool_briefs
    msg = build_message(rep, limit)
    out = push(msg, ch, dry_run)
    out["report"] = str(rp)
    out["picks"] = len(rep.get("picks") or [])
    return out


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="盘后推送：命中清单 + 板块涨幅 + 预警价")
    p.add_argument("--json", action="store_true")
    p.add_argument("--report", default="")
    p.add_argument("--channels", default="")
    p.add_argument("--max-items", type=int, default=None)
    p.add_argument("--max-age-hours", type=float, default=None)
    p.add_argument("--dry-run", action="store_true")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    a = build_parser().parse_args(argv)
    ch = [x.strip() for x in a.channels.split(",") if x.strip()] if a.channels else None
    try:
        out = run(a.report, ch, a.dry_run, a.max_items, a.max_age_hours)
    except Exception as e:  # noqa: BLE001
        out = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    if a.json:
        print(_json(out))
    else:
        print(f"ok={out.get('ok')} delivered={out.get('delivered')} picks={out.get('picks')}")
        print("title:", out.get("title"))
        print("message:", out.get("messagePath"))
        if out.get("reason"):
            print("reason:", out["reason"])
        for r in out.get("results") or []:
            print("  ", r)
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
