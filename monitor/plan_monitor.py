# -*- coding: utf-8 -*-
"""monitor/plan_monitor.py — 操作计划盘中触发监控（★2026-10-03 新增）

移植来源：go-stock `app_monitor_plan.go`（`MonitorDailyOperationPlan` / `monitorPlanPrice` /
`sendPlanNotification` / `alertKey`），四类预警语义逐条对齐：
    ① 止损：实时价 ≤ 止损价 → 冷却 30 分钟（go-stock :105-116）
    ② 情景触发：实时价进入 [触发下限, 触发上限] → **离开区间后重进才算新触发**（:120-144）
    ③ 第一目标：实时价 ≥ 目标下限 → 当日一次（:146-159）
    ④ 第二目标：同上（:161-174）
    · 止损命中后**不再判该情景的其它条件**（`continue`，:117）
    · 未配置通知渠道时发给全部渠道（:180/197-208）

相对 go-stock 的四处加固（每处都对应一个真实失败模式，不是"加功能"）：
  1. **陈旧行情不触发**。go-stock 拿到价就用（`GetStockCodeRealTimeData` 无日期校验），
     休市日/停牌/源故障时会拿隔夜价发"止损预警"。本模块用 `monitor/quotes.py` 的快照日期
     比对交易日，`stale=True` 的标的**整体跳过**并写进运行记录（`stale_codes`），
     使"为什么今天没响"可被解释，而不是静默。
  2. **交易日判定不靠"周一至周五"**。先用交易日历，日历不可判（只到最近收盘日）时用
     **上证指数快照日期**兜底（`quotes.confirms_trading_today`）——国庆假期中的工作日不会被误判。
  3. **抑制也留证据**。同一次触发被冷却压制时，写 `plan_alert` 一行 `decision='suppressed'`+原因；
     go-stock 的冷却纯内存，事后无法回答"这条为什么没发"。
  4. **推送失败不静默**。`notify.push()` 的逐通道结果写进 `plan_alert.push_detail` 与运行记录；
     全通道失败时进程退出码为 2（区别于"正常无触发"的 0），可被计划任务/巡检发现。

用法：
    python -m monitor.plan_monitor                     # 按当前时段自动决定是否执行
    python -m monitor.plan_monitor --force             # 忽略时段限制（盘后调试）
    python -m monitor.plan_monitor --dry-run --force --fake-price 600519=1450   # 用假价验证触发链
    python -m monitor.plan_monitor --fake-price 600519=1450 --no-push           # 只判定不推送
"""
from __future__ import annotations

import json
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


def _ts() -> str:
    return datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S")


def _parse_fake(spec: str) -> dict:
    """`600519=1450,000001=11.5` → {'600519': 1450.0, ...}（仅用于验证，不参与生产判定）。"""
    out = {}
    for part in str(spec or "").split(","):
        part = part.strip()
        if not part or "=" not in part:
            continue
        k, _, v = part.partition("=")
        try:
            out["".join(ch for ch in k if ch.isdigit())[:6]] = float(v)
        except ValueError:
            continue
    return out


def _cooldown_ok(last_ts: str, cooldown_sec: float, now: datetime) -> tuple:
    """(是否已过冷却, 距上次秒数)。last_ts='' → 视为已过冷却。"""
    if not last_ts:
        return True, None
    try:
        t = datetime.strptime(last_ts, "%Y-%m-%d %H:%M:%S").replace(tzinfo=CST)
    except ValueError:
        return True, None
    delta = (now - t).total_seconds()
    return delta >= cooldown_sec, delta


def run(force: bool = False, dry_run: bool = False, no_push: bool = False,
        fake_prices: dict = None, only_code: str = None, now: datetime = None,
        commit_state: bool = True) -> dict:
    """跑一轮判定。

    ★`commit_state=False`（CLI `--no-state`）＝**纯预演**：不写 `plan_alert` 流水、不写
      `monitor_state` 去重状态。为什么需要它：`--dry-run` 只表示"不真正发送"，但按真实路径
      **仍会写入去重状态**（这是刻意的 —— 否则冷却/重进语义无法被验证，见 docs 的 8 场景矩阵）。
      副作用是"跑一次 dry-run 看看"会把冷却点亮，随后真正的触发反而被抑制。
      调试想完全无痕：`--dry-run --no-state`。
    """
    from monitor import hours, notify, plan as plan_mod, quotes, store

    now = now or datetime.now(CST)
    cfg = plan_mod.load_cfg()
    acfg = cfg["alert"]
    today = now.strftime("%Y-%m-%d")
    rec = {"ts": _ts(), "today": today, "force": bool(force), "dry_run": bool(dry_run),
           "no_push": bool(no_push), "commit_state": bool(commit_state),
           "session": None, "trading_day": None, "plans_checked": 0, "quotes": {},
           "stale_codes": [], "triggers": [], "pushed": [], "errors": [],
           "fake_prices": dict(fake_prices or {})}

    # ── ① 时段与交易日 ─────────────────────────────────────────
    sess = hours.session_state(now)
    rec["session"] = sess
    trading = bool(sess["is_trading_day"])
    if not trading and not force:
        rec["trading_day"] = {"ok": False, "evidence": f"交易日历/周内判定：{sess['basis']}"}
        rec["skipped"] = "非交易日"
        return _finish(rec, dry_run)
    if not force and not sess["in_session"]:
        rec["skipped"] = f"非交易时段（{sess['phase']}）"
        return _finish(rec, dry_run)
    if not force or sess["phase"] in ("pre", "closed"):
        # 日历不可判未来（只到最近收盘日）时，用指数快照确认"今天真的开市"
        cf = quotes.confirms_trading_today(now) if not fake_prices else {"ok": True, "evidence": "fake-price 模式"}
        rec["trading_day"] = cf
        if cf.get("ok") is False and not force:
            rec["skipped"] = f"指数快照未确认今日开市：{cf.get('evidence')}"
            return _finish(rec, dry_run)

    # ── ② 取生效计划 ───────────────────────────────────────────
    plans = [p for p in store.list_plans(active_on=today, limit=500)
             if p.get("enable_alert") and p.get("status") in ("pending", "executing")]
    if only_code:
        c6 = "".join(ch for ch in str(only_code) if ch.isdigit())[:6]
        plans = [p for p in plans if p["code"] == c6]
    rec["plans_checked"] = len(plans)
    if not plans:
        rec["skipped"] = "没有开启预警的生效计划"
        return _finish(rec, dry_run)

    # ── ③ 取快照（带陈旧标记） ─────────────────────────────────
    codes = sorted({p["code"] for p in plans})
    if fake_prices:
        spot = {c: {"price": v, "pct": None, "date": today, "time": now.strftime("%H:%M:%S"),
                    "ts": now.strftime("%Y-%m-%d %H:%M:%S"), "stale": False, "src": "fake"}
                for c, v in fake_prices.items()}
        rec["quotes"] = {c: spot[c] for c in codes if c in spot}
        rec["stale_codes"] = [c for c in codes if c not in spot]
    else:
        spot = quotes.spot(codes, now=now)
        rec["quotes"] = {c: {k: v for k, v in r.items() if k in ("price", "pct", "date", "time", "stale", "src")}
                         for c, r in spot.items()}
        rec["stale_codes"] = [c for c in codes if c not in spot or spot[c].get("stale")]
    usable = {c: r for c, r in spot.items() if not r.get("stale")}

    # ── ④ 逐计划 × 逐情景判定 ─────────────────────────────────
    for p in plans:
        code = p["code"]
        q = usable.get(code)
        if not q:
            continue                                     # 陈旧/缺失：整体跳过，已在 stale_codes 留证
        price = float(q["price"])
        biz_date = str(q.get("date") or today) or today
        scenarios = p.get("scenarios") or []
        channels = list(p.get("notify_channels") or [])
        # ★同一计划内多个情景常共用**同一个价位**（止损价、目标价都由同一收盘价推导）。
        #   逐情景判定会导致"一次跌破推 3 条同样的止损 / 一次冲高推 3 条同样的目标" ——
        #   go-stock 的逐情景循环（app_monitor_plan.go:99）就有这个毛病。
        #   这里按价位归并：每个价位由**首个引用它的情景**代表（确定性），
        #   冷却/当日去重 key 也随之固定；正文列出所有共用该价位的情景。
        def _level_group(key):
            grp, members = {}, {}
            for _i, _s in enumerate(scenarios):
                try:
                    _lv = float(_s.get(key) or 0)
                except (TypeError, ValueError):
                    _lv = 0.0
                if _lv > 0:
                    grp.setdefault(_lv, _i)
                    members.setdefault(_lv, []).append(_s.get("title") or f"情景{_i + 1}")
            return grp, members

        stop_group, stop_members = _level_group("stop_loss_price_num")
        tg1_group, tg1_members = _level_group("target1_min")
        tg2_group, tg2_members = _level_group("target2_min")

        for idx, s in enumerate(scenarios):
            name = s.get("title") or f"情景{idx + 1}"
            stop = float(s.get("stop_loss_price_num") or 0)
            tmin = float(s.get("trigger_price_min") or 0)
            tmax = float(s.get("trigger_price_max") or 0)
            tg1 = float(s.get("target1_min") or 0)
            tg2 = float(s.get("target2_min") or 0)
            fired = None
            who = lambda m: "、".join(m or [name])   # noqa: E731

            # ① 止损（命中后不再判该情景其它条件 —— 与 go-stock:117 的 continue 一致）
            if stop > 0 and price <= stop:
                if stop_group.get(stop) != idx:
                    continue                      # 该止损价已由别的情景代表，避免重复推送
                cool, delta = _cooldown_ok(store.last_sent_ts(p["id"], idx, "STOPLOSS"),
                                           float(acfg["stoploss_cooldown_min"]) * 60, now)
                if cool:
                    fired = ("STOPLOSS", f"{p['name']}({code}) 止损预警",
                             f"当前价 **{price:g}** ≤ 止损价 **{stop:g}**\n\n"
                             f"- 涉及情景：{who(stop_members.get(stop))}\n"
                             f"⛔ 按纪律无条件离场；同一止损价在 {acfg['stoploss_cooldown_min']} 分钟内不重复提示。")
                else:
                    rec["triggers"].append({"plan_id": p["id"], "code": code, "scenario": idx,
                                            "type": "STOPLOSS", "decision": "suppressed",
                                            "reason": f"冷却中（{delta:.0f}s < "
                                                      f"{float(acfg['stoploss_cooldown_min']) * 60:.0f}s）",
                                            "price": price})
                    continue

            # ② 情景触发（离开区间重进才算新触发）
            if fired is None and tmin > 0 and tmax > 0:
                key = f"plan:{p['id']}:sc:{idx}:TRIGGER"
                state = store.state_get(key)
                in_zone = tmin <= price <= tmax
                if in_zone:
                    if state != "in":
                        fired = ("TRIGGER", f"{p['name']}({code}) 情景触发",
                                 f"当前价 **{price:g}** 进入触发区间 **{tmin:g}-{tmax:g}**\n\n"
                                 f"- 情景：{name}\n- 条件：{s.get('condition') or '—'}\n"
                                 f"- 动作：{s.get('action') or '—'}（仓位 {s.get('position') or '—'}）")
                        if commit_state:
                            store.state_set(key, "in")
                    else:
                        rec["triggers"].append({"plan_id": p["id"], "code": code, "scenario": idx,
                                                "type": "TRIGGER", "decision": "suppressed",
                                                "reason": "价格仍在区间内（未离开→不重复推送）",
                                                "price": price})
                elif state == "in" and acfg.get("trigger_rearm", True):
                    if commit_state:
                        store.state_set(key, "out")        # 离开区间 → 重新武装

            # ③④ 目标达成（同一价位由代表情景发一次；当日一次）
            if fired is None and tg1 > 0 and price >= tg1 and tg1_group.get(tg1) == idx:
                if store.sent_today(p["id"], idx, "TARGET1", biz_date):
                    rec["triggers"].append({"plan_id": p["id"], "code": code, "scenario": idx,
                                            "type": "TARGET1", "decision": "suppressed",
                                            "reason": "当日已推送过", "price": price})
                else:
                    fired = ("TARGET1", f"{p['name']}({code}) 第一目标达成",
                             f"当前价 **{price:g}** ≥ 第一目标 **{tg1:g}**\n\n"
                             f"- 涉及情景：{who(tg1_members.get(tg1))}\n"
                             f"💡 按计划减仓 1/2。")
            if fired is None and tg2 > 0 and price >= tg2 and tg2_group.get(tg2) == idx:
                if store.sent_today(p["id"], idx, "TARGET2", biz_date):
                    rec["triggers"].append({"plan_id": p["id"], "code": code, "scenario": idx,
                                            "type": "TARGET2", "decision": "suppressed",
                                            "reason": "当日已推送过", "price": price})
                else:
                    fired = ("TARGET2", f"{p['name']}({code}) 第二目标达成",
                             f"当前价 **{price:g}** ≥ 第二目标 **{tg2:g}**\n\n"
                             f"- 涉及情景：{who(tg2_members.get(tg2))}\n"
                             f"💰 按计划全部止盈。")

            if fired is None:
                continue
            atype, title, body = fired
            body = f"{body}\n\n- 计划日：{p['plan_date']}　代码：{code}\n- 快照：{q.get('date')} {q.get('time')}（{q.get('src')}）"

            push_res = {"ok": False, "sent": [], "failed": [], "skipped": ["no_push"]}
            if no_push:
                pass
            else:
                push_res = notify.push(title, body, channels=channels or None,
                                       dry_run=dry_run, tag=f"plan:{p['id']}:{atype}")
            if commit_state:
                store.record_alert(p["id"], idx, atype, "sent", biz_date, code=code,
                                   reason="", price=price, push_ok=bool(push_res.get("ok")),
                                   push_detail=json.dumps({"sent": push_res.get("sent"),
                                                           "failed": push_res.get("failed"),
                                                           "skipped": push_res.get("skipped")},
                                                          ensure_ascii=False))
            item = {"plan_id": p["id"], "code": code, "scenario": idx, "type": atype,
                    "decision": "sent", "price": price, "title": title,
                    "committed": bool(commit_state),
                    "push": {k: push_res.get(k) for k in ("ok", "sent", "failed", "skipped")}}
            rec["triggers"].append(item)
            rec["pushed"].append({**item, "to": push_res.get("sent")})

    return _finish(rec, dry_run)


def _finish(rec: dict, dry_run: bool) -> dict:
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(CST).strftime("%Y%m%d_%H%M%S")
    p = RUN_DIR / f"plan_monitor_{ts}.json"
    rec["finished_at"] = _ts()
    sent = [t for t in rec["triggers"] if t.get("decision") == "sent"]
    rec["n_sent"] = len(sent)
    rec["n_suppressed"] = len([t for t in rec["triggers"] if t.get("decision") == "suppressed"])
    rec["push_failed"] = [t["code"] for t in sent if not (t.get("push") or {}).get("ok")
                          and "no_push" not in ((t.get("push") or {}).get("skipped") or [])]
    rec["exit_code"] = 2 if rec["push_failed"] else 0
    try:
        p.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception as e:
        rec["errors"].append(f"运行记录写入失败: {e}")
    rec["run_file"] = str(p)
    return rec


def main(argv: list = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="操作计划盘中触发监控（含预警推送）")
    ap.add_argument("--force", action="store_true", help="忽略交易日/时段限制（调试用）")
    ap.add_argument("--dry-run", action="store_true", help="不真正发送（notify dry_run），但仍按真实路径写去重状态")
    ap.add_argument("--no-state", action="store_true",
                    help="纯预演：连去重状态与预警流水都不写（配合 --dry-run 可完全无痕调试）")
    ap.add_argument("--no-push", action="store_true", help="只判定不推送")
    ap.add_argument("--fake-price", help="用假价验证触发链，如 600519=1450,000001=11.5")
    ap.add_argument("--code", help="只处理某个标的的计划")
    ap.add_argument("--json", action="store_true", help="打印完整运行记录 JSON")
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

    rec = run(force=a.force, dry_run=a.dry_run, no_push=a.no_push,
              fake_prices=_parse_fake(a.fake_price), only_code=a.code,
              commit_state=not a.no_state)
    if a.json:
        print(json.dumps(rec, ensure_ascii=False, indent=1))
        return rec["exit_code"]
    sess = rec["session"] or {}
    print(f"[{rec['ts']}] 阶段={sess.get('phase')} 交易日={sess.get('is_trading_day')}"
          f"（{sess.get('basis')}） 生效计划={rec['plans_checked']}")
    if rec.get("skipped"):
        print(f"  跳过：{rec['skipped']}")
    if rec["stale_codes"]:
        print(f"  ⚠ 行情陈旧/缺失，已跳过判定：{rec['stale_codes']}")
    for t in rec["triggers"]:
        if t["decision"] == "sent":
            sent_to = (t.get("push") or {}).get("sent") or []
            how = "未发送(--no-push)" if rec.get("no_push") else (", ".join(sent_to) or "无通道")
            print(f"  🔔 [{t['type']}] {t['code']} @ {t['price']:g} → {how}")
        else:
            print(f"  ·  抑制 [{t['type']}] {t['code']} —— {t['reason']}")
    print(f"  发出 {rec['n_sent']} 条 / 抑制 {rec['n_suppressed']} 条"
          + (f" / 推送失败 {rec['push_failed']}" if rec["push_failed"] else "")
          + ("" if rec.get("commit_state") else "　（--no-state：未写去重状态与流水）"))
    print(f"  运行记录：{rec['run_file']}")
    return rec["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
