# -*- coding: utf-8 -*-
"""monitor/changes.py — 全市场盘中异动监控（★2026-10-03 新增）

移植来源：go-stock `backend/data/stock_changes_api.go`
（`GetStockChanges` / `changeTypeNames` / `parseItemData`），上游为东财公开接口
`https://push2ex.eastmoney.com/getAllStockChanges`（零鉴权；go-stock 用 `ut=7eea3edc…` 常量）。

相对 go-stock 的四处改造：
  1. **关注集过滤**。go-stock 把 22 类异动全量灌给 UI（`GetAllStockChangesWithPaging` 翻页拉全市场），
     本仓定位是决策系统，只关心与**已有仓位/候选/计划**相关的异动 ⇒ 默认只对
     `config/monitor.yaml::changes.focus` 指定的集合（持仓 / 最新 Pitch 候选 / 当日操作计划）推送。
     全市场快照仍入库，供页面查看与事后复盘。
  2. **交易日归属用行情快照日期**（`quotes.index_snapshot()['date']`），不用本机系统日期。
     休市日/夜间抓取时，异动数据属于**最近一个交易日**，用系统日期会写错分区、破坏幂等。
  3. **幂等落库**：主键 `(biz_date, tm, code, change_type)` + `INSERT OR REPLACE`；
     推送只针对**本次真正新增**的行（先查后插），重复跑不会重复推送。
  4. **推送失败不静默**：逐通道结果落运行记录；全通道失败退出码 2。

用法：
    python -m monitor.changes                       # 抓一轮 + 对关注集推送新增异动
    python -m monitor.changes --no-push             # 只抓取入库
    python -m monitor.changes --dry-run             # 不真正发送
    python -m monitor.changes --focus-only          # 入库前就只保留关注集（省空间）
    python -m monitor.changes --list-focus          # 看关注集当前包含哪些代码
    python -m monitor.changes --types 4,16,8193     # 覆盖类型（覆盖 config）
"""
from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
# ★2026-10-06（轮 5）：**脚本方式（绝对路径）直调也要能 import 本仓包**。
#   计划任务启动器就是 `python <绝对路径>\monitor\<本文件>` ⇒ sys.path[0] = monitor/ 而非仓根，
#   下面的 `from monitor import ...` 会 ModuleNotFoundError ⇒ 任务 rc=1（实测：本文件最后一次
#   成功运行记录停在 10-03，而 `python -m monitor.<模块>` 一直是好的 ⇒ 只在任务链里暴露）。
#   这里显式插入仓根：**两种调用方式都成立**（幂等，重复 import 无副作用）。
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))
CST = timezone(timedelta(hours=8))
RUN_DIR = BASE / "logs" / "monitor"

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

API = ("https://push2ex.eastmoney.com/getAllStockChanges"
       "?type={types}&ut=7eea3edcaed734bea9cbfc24409ed989"
       "&pageindex={page}&pagesize={size}&dpt=wzchanges&_={ms}")

#: 异动类型码 → 中文名（**上游协议常量**，与 go-stock stock_changes_api.go:59-82 逐条一致；
#:  可变的是"抓哪些类型"，那在 config/monitor.yaml::changes.poll_types 里）
CHANGE_TYPES = {
    8201: "火箭发射", 8202: "快速反弹", 8193: "大笔买入", 4: "封涨停板",
    32: "打开跌停板", 64: "有大买盘", 8207: "竞价上涨", 8209: "高开5日线",
    8211: "向上缺口", 8213: "60日新高", 8215: "60日大幅上涨",
    8204: "加速下跌", 8203: "高台跳水", 8194: "大笔卖出", 8: "封跌停板",
    16: "打开涨停板", 128: "有大卖盘", 8208: "竞价下跌", 8210: "低开5日线",
    8212: "向下缺口", 8214: "60日新低", 8216: "60日大幅下跌",
}
#: 方向性（用于页面/推送的语气提示；不构成买卖建议，只描述事实方向）
BULLISH = {8201, 8202, 8193, 4, 64, 8207, 8209, 8211, 8213, 8215}
BEARISH = {8204, 8203, 8194, 8, 16, 128, 8208, 8210, 8212, 8214, 8216}


def _opener():
    import urllib.request
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    op.addheaders = [("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"),
                     ("Referer", "https://quote.eastmoney.com/")]
    return op


def _fmt_time(tm) -> str:
    """8201 类返回 HHMMSS 整数 → 'HH:MM:SS'（go-stock formatTime 的等价实现）。"""
    try:
        v = int(tm)
    except (TypeError, ValueError):
        return ""
    return f"{v // 10000:02d}:{(v % 10000) // 100:02d}:{v % 100:02d}"


def parse_item(item_str: str, change_type: int) -> dict:
    """`i` 字段随 changeType 变义 —— 逐分支对照 go-stock parseItemData（:267-394）。"""
    parts = str(item_str or "").split(",")
    out = {"volume": None, "price": None, "change_rate": None, "amount": None}

    def f(i):
        try:
            return float(parts[i])
        except (IndexError, ValueError):
            return None

    def n(i):
        try:
            return int(float(parts[i]))
        except (IndexError, ValueError):
            return None
    if change_type in (8201, 8202, 8203, 8204, 8207, 8208, 8209, 8210):
        r = f(0)
        out["change_rate"] = r * 100 if r is not None else None
        out["price"] = f(1)
    elif change_type in (8193, 8194):
        out["volume"] = n(0)
        out["price"] = f(1)
        r = f(2)
        out["change_rate"] = r * 100 if r is not None else None
        out["amount"] = f(3)
    elif change_type in (4, 8):
        out["price"] = f(0)
        out["volume"] = n(1)
        r = f(3)
        out["change_rate"] = r * 100 if r is not None else None
    elif change_type in (16, 32):
        out["price"] = f(0)
        r = f(1)
        out["change_rate"] = r * 100 if r is not None else None
    elif change_type in (64, 128):
        out["volume"] = n(0)
        out["price"] = f(1)
        r = f(2)
        out["change_rate"] = r * 100 if r is not None else None
        out["amount"] = f(3)
    elif change_type in (8213, 8214):
        out["price"] = f(0)
        r = f(2)
        out["change_rate"] = r * 100 if r is not None else None
    elif change_type in (8215, 8216):
        r = f(0)
        out["change_rate"] = r * 100 if r is not None else None
        out["price"] = f(1)
    else:
        out["volume"] = n(0)
        out["price"] = f(1)
        r = f(2)
        out["change_rate"] = r * 100 if r is not None else None
        out["amount"] = f(3)
    return out


def fetch(types: list, page_size: int = 500, max_pages: int = 4, timeout: int = 12,
          biz_date: str = None) -> list:
    """抓一轮异动。返回规范化行（含 biz_date）。翻页直到不足一页或达 max_pages。"""
    import time as _t
    type_str = ",".join(str(int(t)) for t in types)
    op = _opener()
    rows, page = [], 0
    while page < max_pages:
        url = API.format(types=type_str, page=page, size=page_size, ms=int(_t.time() * 1000))
        try:
            with op.open(url, timeout=timeout) as r:
                txt = r.read().decode("utf-8", "ignore")
        except Exception:
            break                                    # 单页失败：用已拿到的部分，不整体抛
        # 上游可能返回 JSONP（`xxx({...})`）——go-stock 用 extractJSON 处理，这里同义
        m = re.match(r"^\s*\w+\((.*)\)\s*$", txt, re.S)
        if m:
            txt = m.group(1)
        try:
            data = json.loads(txt).get("data") or {}
        except Exception:
            break
        items = data.get("allstock") or []
        for it in items:
            ct = int(it.get("t") or 0)
            vals = parse_item(it.get("i"), ct)
            rows.append({"biz_date": biz_date, "tm": _fmt_time(it.get("tm")),
                         "code": str(it.get("c") or ""), "name": str(it.get("n") or ""),
                         "market": it.get("m"), "change_type": ct,
                         "type_name": CHANGE_TYPES.get(ct, f"类型{ct}"),
                         "price": vals["price"], "change_rate": vals["change_rate"],
                         "volume": vals["volume"], "amount": vals["amount"],
                         "industry": "", "concept": ""})
        if len(items) < page_size:
            break
        page += 1
    return rows


# ──────────────────────────────────────────────────────────────
# 关注集
# ──────────────────────────────────────────────────────────────
def focus_codes(sources: list = None, cfg: dict = None) -> dict:
    """关注集 = 持仓 + 最新 Pitch 候选 + 当日操作计划（按 config 的 focus 选项组合）。

    返回 {'codes': [...], 'detail': {来源: [代码…]}}；每个来源独立降级（任一读不到不影响其它）。
    """
    from monitor import plan as plan_mod
    cfg = cfg or plan_mod.load_cfg()
    want = sources if sources is not None else (cfg["changes"].get("focus") or [])
    detail, codes = {}, set()

    if "holdings" in want:
        got = []
        try:
            from strategy import portfolio as _pf
            d = _pf._load() or {}
            for h in (d.get("positions") or d.get("holding") or []):
                c = str((h or {}).get("code") or "")
                c6 = "".join(ch for ch in c if ch.isdigit())[:6]
                if len(c6) == 6:
                    got.append(c6)
        except Exception:
            got = []
        detail["holdings"] = sorted(set(got))
        codes |= set(got)

    if "candidates" in want:
        got = []
        try:
            f = plan_mod._latest_pitch_file()
            if f:
                for e in (json.loads(Path(f).read_text(encoding="utf-8")).get("pitch") or []):
                    c6 = "".join(ch for ch in str(e.get("code") or "") if ch.isdigit())[:6]
                    if len(c6) == 6:
                        got.append(c6)
        except Exception:
            got = []
        detail["candidates"] = sorted(set(got))
        codes |= set(got)

    if "plans" in want:
        got = []
        try:
            from monitor import store
            today = datetime.now(CST).strftime("%Y-%m-%d")
            got = [p["code"] for p in store.list_plans(active_on=today, limit=500)]
        except Exception:
            got = []
        detail["plans"] = sorted(set(got))
        codes |= set(got)

    return {"codes": sorted(codes), "detail": detail}


# ──────────────────────────────────────────────────────────────
# 主流程
# ──────────────────────────────────────────────────────────────
def _existing_keys(rows: list, con) -> set:
    """已入库的 (biz_date, tm, code, change_type) 集合（只查传进来的这些行，避免全表扫）。"""
    if not rows:
        return set()
    keys = set()
    for r in rows:
        q = con.execute(
            "SELECT 1 FROM stock_change WHERE biz_date=? AND tm=? AND code=? AND change_type=?",
            (r["biz_date"], r["tm"], r["code"], r["change_type"])).fetchone()
        if q:
            keys.add((r["biz_date"], r["tm"], r["code"], r["change_type"]))
    return keys


def run(types: list = None, dry_run: bool = False, no_push: bool = False,
        focus_only: bool = False, cfg: dict = None, now: datetime = None,
        save: bool = True) -> dict:
    """抓一轮异动。

    ★`save=False`（CLI `--no-save`）＝**不落库**，只抓取与判定。
      为什么需要：异动的"新"是**由主键是否存在**决定的 —— 随手跑一次（哪怕 `--dry-run`
      只是不推送）也会把行写进去，随后真正的轮询就再也看不到它们（判成"已存在"而不推送）。
      调试想完全无痕：`--dry-run --no-save`。
    """
    from monitor import notify, plan as plan_mod, quotes, store

    now = now or datetime.now(CST)
    cfg = cfg or plan_mod.load_cfg()
    ccfg = cfg["changes"]
    types = [int(t) for t in (types or ccfg.get("poll_types") or list(CHANGE_TYPES))]
    rec = {"ts": now.strftime("%Y-%m-%d %H:%M:%S"), "types": types, "dry_run": bool(dry_run),
           "no_push": bool(no_push), "focus_only": bool(focus_only), "save": bool(save),
           "errors": []}

    # ① 交易日归属：用行情快照日期（休市/夜间抓取时属于最近一个交易日）
    biz_date, src_ev = now.strftime("%Y-%m-%d"), "system_date"
    try:
        snap = quotes.index_snapshot()
        if snap.get("date"):
            biz_date, src_ev = snap["date"], f"index_snapshot({snap.get('src')} {snap.get('ts')})"
    except Exception as e:
        rec["errors"].append(f"指数快照失败，回退系统日期: {type(e).__name__}")
    rec["biz_date"] = biz_date
    rec["biz_date_source"] = src_ev

    # ② 抓取
    rows = fetch(types, biz_date=biz_date)
    rec["fetched"] = len(rows)
    if not rows:
        rec["skipped"] = "上游未返回任何异动（非交易时段正常现象）"
        return _finish(rec)

    # ③ 关注集
    foc = focus_codes(cfg=cfg)
    rec["focus"] = foc
    focus_set = set(foc["codes"])

    # ④ 挑出关注集的新增（先查后插 → 幂等且推送不重复）
    con = store.connect()
    try:
        cand = [r for r in rows if r["code"] in focus_set] if focus_set else []
        existed = _existing_keys(cand, con)
        new_focus = [r for r in cand if (r["biz_date"], r["tm"], r["code"], r["change_type"]) not in existed]
        to_save = cand if focus_only else rows
        saved = store.save_changes(to_save, con=con) if save else {"inserted": 0, "total": 0,
                                                                  "rows": 0, "skipped": "no_save"}
    finally:
        con.close()
    rec["saved"] = saved
    rec["focus_rows"] = len([r for r in rows if r["code"] in focus_set])
    rec["new_focus"] = len(new_focus)

    # ⑤ 推送（按金额/方向排序，取前 N 条）
    def _sev(r):
        return (-(abs(float(r.get("amount") or 0))))
    new_focus.sort(key=_sev)
    limit = int(ccfg.get("push_limit") or 20)
    pushed = []
    for r in new_focus[:limit]:
        arrow = "🟢" if r["change_type"] in BULLISH else ("🔴" if r["change_type"] in BEARISH else "⚪")
        lines = [f"- {arrow} **{r['type_name']}**　{r['code']} {r['name']}",
                 f"- 时间 {r['tm']}"
                 + (f"　价 {r['price']:g}" if r.get("price") else "")
                 + (f"　涨幅 {r['change_rate']:.2f}%" if r.get("change_rate") is not None else "")]
        if r.get("amount"):
            lines.append(f"- 金额 {float(r['amount']) / 1e4:.0f} 万")
        body = "\n".join(lines)
        title = f"异动提醒：{r['name']} {r['type_name']}"
        if no_push:
            pr = {"ok": False, "sent": [], "failed": [], "skipped": ["no_push"]}
        else:
            pr = notify.push(title, body, dry_run=dry_run, tag="changes")
        pushed.append({"code": r["code"], "tm": r["tm"], "type": r["type_name"],
                       "push_ok": bool(pr.get("ok")), "to": pr.get("sent")})
        rec.setdefault("push_results", []).append({"code": r["code"], "type": r["type_name"],
                                                   "ok": pr.get("ok"), "sent": pr.get("sent"),
                                                   "failed": pr.get("failed")})
    rec["pushed"] = pushed
    rec["n_pushed"] = len([p for p in pushed if p["push_ok"]])
    if len(new_focus) > limit:
        rec["push_truncated"] = len(new_focus) - limit
    return _finish(rec)


def _finish(rec: dict) -> dict:
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(CST).strftime("%Y%m%d_%H%M%S")
    p = RUN_DIR / f"changes_{ts}.json"
    failed = [x for x in (rec.get("push_results") or []) if x.get("ok") is False
              and "no_push" not in (x.get("failed") or []) and (x.get("failed") or x.get("sent"))]
    rec["push_failed"] = [x["code"] for x in failed if x.get("failed")]
    rec["exit_code"] = 2 if rec["push_failed"] else 0
    rec["finished_at"] = datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S")
    try:
        p.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception as e:
        rec["errors"].append(f"运行记录写入失败: {e}")
    rec["run_file"] = str(p)
    return rec


def main(argv: list = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="全市场盘中异动监控（东财 push2ex）")
    ap.add_argument("--types", help="逗号分隔的类型码，覆盖 config/monitor.yaml")
    ap.add_argument("--dry-run", action="store_true", help="不真正推送（仍会入库）")
    ap.add_argument("--no-save", action="store_true",
                    help="不落库（纯预演；避免把这次抓到的行记成"
                         "「已存在」而让真正的轮询不再推送）")
    ap.add_argument("--no-push", action="store_true")
    ap.add_argument("--focus-only", action="store_true", help="只入库关注集的异动")
    ap.add_argument("--list-focus", action="store_true", help="打印关注集")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--hide-console", action="store_true")
    a = ap.parse_args(argv)
    if a.hide_console:
        try:
            import ctypes
            h = ctypes.windll.kernel32.GetConsoleWindow()
            if h:
                ctypes.windll.user32.ShowWindow(h, 0)
        except Exception:
            pass
    if a.list_focus:
        f = focus_codes()
        print(f"关注集 {len(f['codes'])} 只：{f['codes']}")
        for k, v in f["detail"].items():
            print(f"  {k}: {len(v)} 只 {v[:10]}{'…' if len(v) > 10 else ''}")
        return 0
    types = [int(x) for x in a.types.split(",")] if a.types else None
    rec = run(types=types, dry_run=a.dry_run, no_push=a.no_push, focus_only=a.focus_only,
              save=not a.no_save)
    if a.json:
        print(json.dumps(rec, ensure_ascii=False, indent=1))
        return rec["exit_code"]
    print(f"[{rec['ts']}] 交易日归属={rec['biz_date']}（{rec['biz_date_source']}）"
          f" 类型={len(rec['types'])} 种")
    if rec.get("skipped"):
        print(f"  跳过：{rec['skipped']}")
        print(f"  运行记录：{rec['run_file']}")
        return rec["exit_code"]
    print(f"  抓取 {rec['fetched']} 条 ｜ 入库 {rec.get('saved')} ｜ 关注集 "
          f"{len(rec.get('focus', {}).get('codes') or [])} 只（命中 {rec.get('focus_rows')} 条）"
          f" ｜ 新增 {rec.get('new_focus')} ｜ 推送 {rec.get('n_pushed')}"
          + ("" if rec.get("save") else "　（--no-save：未落库）"))
    for p in rec.get("pushed", [])[:10]:
        how = "未发送(--no-push)" if rec.get("no_push") else (", ".join(p["to"]) if p["to"] else "无通道")
        print(f"    {p['code']} {p['tm']} {p['type']} → {how}")
    if rec.get("push_truncated"):
        print(f"    （另有 {rec['push_truncated']} 条未推送，受 push_limit 限制）")
    print(f"  运行记录：{rec['run_file']}")
    return rec["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
