# -*- coding: utf-8 -*-
"""monitor/api.py — 盘中监控 HTTP 接口（★2026-10-03 新增）

接线方式**照抄执行层的既有约定**（`execution/write_api.py::ROUTES`）：
  `deck/deck_server.py` 只需两处最小改动 —— GET 前缀 `/api/monitor/` 查 `GET_ROUTES`、
  POST 查 `POST_ROUTES`，路由表本身在**本模块**里维护（页面/接口零硬编码，AGENTS.md 铁律 1/2）。

前端消费：`ui_v2/pages/monitor.html`（全部数据来自这些接口，不含任何硬编码列表）。

设计要点：
  · GET 一律只读、无副作用（可被页面与巡检随意调用）。
  · POST 才写库，且返回结构统一 `{"ok": bool, ...}`，异常由路由层转 500。
  · `session` 接口会打一次外部行情（判定今日是否开市），结果**缓存 60s**，
    避免页面轮询把外部源打爆（与 deck/live_api 的 60s 快照缓存同思路）。
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
CST = timezone(timedelta(hours=8))

_SESSION_CACHE = {"ts": 0.0, "data": None}


# ──────────────────────────────────────────────────────────────
# GET
# ──────────────────────────────────────────────────────────────
def monitor_plans(q: dict = None) -> dict:
    """计划列表。q: {id?, date?, status?, active_on?, limit?}"""
    from monitor import plan as plan_mod, store
    q = q or {}
    if q.get("id"):
        p = plan_mod.get(int(q["id"]))
        if not p:
            return {"ok": False, "error": f"计划不存在: {q['id']}"}
        return {"ok": True, "plan": p}
    plans = plan_mod.list_(active_on=(q.get("active_on") or None), date=(q.get("date") or None),
                           status=(q.get("status") or None), limit=int(q.get("limit") or 200))
    return {"ok": True, "n": len(plans), "plans": plans,
            "stats": store.stats(),
            "today": datetime.now(CST).strftime("%Y-%m-%d"),
            "action_types": list(plan_mod.ACTION_TYPES),
            "statuses": list(plan_mod.PLAN_STATUS),
            # 新建表单的骨架随接口下发（前端零硬编码模板）
            "template": plan_mod.TEMPLATE,
            "scenario_keys": list(plan_mod.SCENARIO_KEYS)}


def monitor_changes(q: dict = None) -> dict:
    """异动事件。q: {date?, codes?, types?, limit?}；date 缺省=库内最新交易日。"""
    from monitor import changes as ch, store
    q = q or {}
    con = store.connect()
    try:
        date = q.get("date") or store.latest_change_date(con)
    finally:
        con.close()
    codes = [c for c in str(q.get("codes") or "").split(",") if c.strip()]
    types = [int(t) for t in str(q.get("types") or "").split(",") if t.strip().isdigit()]
    rows = store.list_changes(biz_date=date or None, codes=codes or None,
                              change_types=types or None, limit=int(q.get("limit") or 300))
    # 类型字典随响应下发（前端零硬编码）
    type_dict = [{"code": k, "name": v,
                  "dir": "up" if k in ch.BULLISH else ("down" if k in ch.BEARISH else "flat")}
                 for k, v in sorted(ch.CHANGE_TYPES.items(), key=lambda x: -x[0])]
    return {"ok": True, "date": date, "n": len(rows), "rows": rows,
            "types": type_dict, "focus": (ch.focus_codes() if not codes else {}),
            "dir_map": {"up": sorted(ch.BULLISH), "down": sorted(ch.BEARISH)}}


def monitor_alerts(q: dict = None) -> dict:
    """预警流水（默认只给真正发出的）。q: {date?, limit?, decision?}"""
    from monitor import store
    q = q or {}
    rows = store.recent_alerts(limit=int(q.get("limit") or 100),
                              biz_date=(q.get("date") or None),
                              decision=(q.get("decision") or "sent") if q.get("decision") != "all" else None)
    return {"ok": True, "n": len(rows), "alerts": rows}


def monitor_session(q: dict = None) -> dict:
    """当前交易时段 + 今日是否开市（带证据）。60s 缓存，避免打爆外部源。"""
    from monitor import hours, quotes
    now = time.time()
    if _SESSION_CACHE["data"] and now - _SESSION_CACHE["ts"] < 60:
        return _SESSION_CACHE["data"]
    st = hours.session_state()
    cf = quotes.confirms_trading_today()
    data = {"ok": True, "session": st, "quote_confirm": cf,
            "effective_trading": bool(cf.get("ok")) if cf.get("ok") is not None else bool(st["is_trading_day"]),
            "note": ("日历只到最近一个已收盘交易日 → 未来日期的节假日由指数快照日期判定"
                     "（quotes.confirms_trading_today）")}
    _SESSION_CACHE.update({"ts": now, "data": data})
    return data


def monitor_ladder(q: dict = None) -> dict:
    """涨停梯队与打板情绪结构（本地 limit_pool.db 确定性重算）。q: {date?}"""
    from monitor import ladder as ld
    q = q or {}
    try:
        return ld.ladder(q.get("date") or None)
    except FileNotFoundError as e:
        return {"ok": False, "error": str(e)}


def monitor_notify(q: dict = None) -> dict:
    """推送通道状态（调用前不会发任何消息）。"""
    from monitor import notify
    cfg = notify.load_config(reload=True)
    return {"ok": True, "source": cfg.get("_source"), "path": cfg.get("_path"),
            "enabled": bool(cfg.get("enabled", True)),
            "default_channels": cfg.get("default_channels") or [],
            "load_error": cfg.get("_load_error"),
            "channels": notify.channel_status(cfg)}


def monitor_overview(q: dict = None) -> dict:
    """监控总览（页面首屏：一条接口拿全）——全部字段动态下发。"""
    from monitor import changes as ch, notify, plan as plan_mod, store
    cfg = plan_mod.load_cfg()
    focus = ch.focus_codes(cfg=cfg)
    return {"ok": True,
            "stats": store.stats(),
            "config": {"path": cfg.get("_path"), "load_error": cfg.get("_load_error"),
                       "plan": cfg.get("plan"), "alert": cfg.get("alert"),
                       "changes": cfg.get("changes")},
            "focus": focus,
            "notify": {"channels": notify.channel_status(notify.load_config()),
                       "default_channels": (notify.load_config().get("default_channels") or [])},
            "change_types": [{"code": k, "name": v,
                              "dir": "up" if k in ch.BULLISH else ("down" if k in ch.BEARISH else "flat")}
                             for k, v in sorted(ch.CHANGE_TYPES.items(), key=lambda x: -x[0])]}


GET_ROUTES = {
    "/api/monitor/overview": monitor_overview,
    "/api/monitor/plans": monitor_plans,
    "/api/monitor/changes": monitor_changes,
    "/api/monitor/alerts": monitor_alerts,
    "/api/monitor/session": monitor_session,
    "/api/monitor/notify": monitor_notify,
    "/api/monitor/ladder": monitor_ladder,
}


# ──────────────────────────────────────────────────────────────
# POST（写库）
# 契约与 execution/write_api.py 一致：callable(body) -> (payload, http_code)
# ──────────────────────────────────────────────────────────────
def _plan_save(body: dict) -> tuple:
    from monitor import plan as plan_mod
    p = body.get("plan") if isinstance(body.get("plan"), dict) else body
    if not isinstance(p, dict):
        return {"ok": False, "error": "需要 plan 对象"}, 400
    res = plan_mod.update(p) if p.get("id") else plan_mod.create(p)
    return {"ok": True, **res, "plan": plan_mod.get(res["id"])}, 200


def _plan_delete(body: dict) -> tuple:
    from monitor import plan as plan_mod
    pid = body.get("id")
    if not pid:
        return {"ok": False, "error": "需要 id"}, 400
    return {"ok": bool(plan_mod.remove(int(pid))), "id": int(pid)}, 200


def _plan_status(body: dict) -> tuple:
    from monitor import plan as plan_mod
    pid, st = body.get("id"), str(body.get("status") or "")
    if not pid or not st:
        return {"ok": False, "error": "需要 id 与 status"}, 400
    try:
        return {"ok": True, "plan": plan_mod.set_status(int(pid), st)}, 200
    except ValueError as e:
        return {"ok": False, "error": str(e)}, 400


def _plan_alert_toggle(body: dict) -> tuple:
    from monitor import plan as plan_mod
    pid = body.get("id")
    if not pid:
        return {"ok": False, "error": "需要 id"}, 400
    return {"ok": True, "plan": plan_mod.set_alert(int(pid), bool(body.get("enable")))}, 200


def _plan_from_decisions(body: dict) -> tuple:
    """用最新 Pitch 卡片生成 T+1 多情景预案。

    body: {limit?:int, write?:bool, enable_alert?:bool}
    ★默认 write=false（**只预览不落库**）——防止误点一次就往库里灌 5 份计划。
    """
    from monitor import plan as plan_mod
    limit = int(body.get("limit") or 0) or None
    try:
        r = plan_mod.plans_from_decisions(limit)
    except FileNotFoundError as e:
        return {"ok": False, "error": str(e)}, 404
    written = []
    if body.get("write"):
        for p in r["plans"]:
            if p.get("skipped"):
                continue
            pl = dict(p)
            pl["enable_alert"] = bool(body.get("enable_alert"))
            res = plan_mod.create(pl)
            written.append({"id": res["id"], "code": pl["code"], "name": pl["name"]})
    return {"ok": True, "pitch_file": r["pitch_file"], "pitch_date": r["pitch_date"],
            "plans": r["plans"], "written": written,
            "note": "write=false 时仅预览，不落库"}, 200


def _notify_test(body: dict) -> tuple:
    """发一条测试消息（默认 dry_run，防误触把测试消息发进工作群）。"""
    from monitor import notify
    ch = body.get("channel")
    chs = [ch] if ch else None
    r = notify.push(str(body.get("title") or "DSHQuant 监控自检"),
                    str(body.get("content") or "这是一条来自 /api/monitor/notify_test 的测试消息。"),
                    channels=chs, dry_run=bool(body.get("dry_run", True)), tag="api-selftest")
    return {"ok": bool(r.get("ok")) or bool(body.get("dry_run", True)), **r}, 200


def _changes_refresh(body: dict) -> tuple:
    """手动抓一轮异动。

    body: {dry_run?(默认 true), no_push?, no_save?}
    ★默认**会入库**（这就是"手动抓一轮"的意义：补上这个时段的窗口）；
      想纯预演不入库传 no_save=true。
    """
    from monitor import changes as ch
    r = ch.run(types=None, dry_run=bool(body.get("dry_run", True)),
               no_push=bool(body.get("no_push", False)),
               save=not bool(body.get("no_save", False)))
    return {"ok": True, "fetched": r.get("fetched"), "saved": r.get("saved"),
            "biz_date": r.get("biz_date"), "new_focus": r.get("new_focus"),
            "n_pushed": r.get("n_pushed"), "run_file": r.get("run_file"),
            "focus_rows": r.get("focus_rows"), "save": r.get("save")}, 200


def _plan_monitor_run(body: dict) -> tuple:
    """手动跑一轮计划监控（默认 dry_run；盘后需 force）。

    body: {force?, dry_run?, no_push?, no_state?}
    ★默认 dry_run=true 且 **no_state=true**（纯预演）——手动点一次不该点亮冷却、
      也不该让真正的触发在随后被抑制。要按真实路径记账，显式传 no_state=false。
    """
    from monitor import plan_monitor as pm
    r = pm.run(force=bool(body.get("force", True)), dry_run=bool(body.get("dry_run", True)),
               no_push=bool(body.get("no_push", False)),
               commit_state=not bool(body.get("no_state", True)))
    return {"ok": True, "n_sent": r.get("n_sent"), "n_suppressed": r.get("n_suppressed"),
            "stale_codes": r.get("stale_codes"), "skipped": r.get("skipped"),
            "commit_state": r.get("commit_state"),
            "run_file": r.get("run_file"), "triggers": r.get("triggers")}, 200


POST_ROUTES = {
    "/api/monitor/plan_save": _plan_save,
    "/api/monitor/plan_delete": _plan_delete,
    "/api/monitor/plan_status": _plan_status,
    "/api/monitor/plan_alert": _plan_alert_toggle,
    "/api/monitor/plan_from_decisions": _plan_from_decisions,
    "/api/monitor/notify_test": _notify_test,
    "/api/monitor/changes_refresh": _changes_refresh,
    "/api/monitor/plan_monitor_run": _plan_monitor_run,
}


if __name__ == "__main__":
    import sys
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    print("GET 路由:")
    for k in GET_ROUTES:
        print("  ", k)
    print("POST 路由:")
    for k in POST_ROUTES:
        print("  ", k)
    print("\n自检 overview:")
    print(json.dumps(monitor_overview(), ensure_ascii=False, indent=1)[:1500])
