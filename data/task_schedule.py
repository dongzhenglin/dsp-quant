# -*- coding: utf-8 -*-
"""data/task_schedule.py — 任务排期（到点时刻）的**唯一算法来源**

为什么有这一层
--------------
`scripts/pipeline_watcher.py::_due_key()` 是「到点判据」的唯一实现，但它只在**运行时刻**做
`==` 比较；页面要回答「本日应发生几次 / 已到点几次 / 下一次几点」，必须有「把排期展开成
时刻列表」的算法。若页面或接口各自再展开一遍，就有**两套到点语义**（迟早给出不同答案 ——
这正是 `data/sched_tasks.py` 注释里记的那类分歧，R3 的教训同源）。

⇒ 本模块把 `_due_key` 的三种 kind **逐字复刻**为纯函数（含 hourly 跨零点取模这一真实行为，
   见下），供 `data/task_runs.py` / `deck/live_api.py` 与页面共用。
★**只做预测，不改执行**：watcher 仍用它自己那份判据决定是否启动。

三种排期（与 `config/tasks.yaml` 的 `schedule` 一一对应）
--------------------------------------------------------
    {kind: daily,  time: "HH:MM"}
    {kind: hourly, every_hours: N, start: "HH:MM"}
    {kind: minute, every_minutes: N, start: "HH:MM", duration: "HH:MM"}   # duration 可为 "24:00"

★hourly 的跨零点：watcher 的判据是 `now.minute == sm and (now.hour - sh) % every == 0`，
  Python 的 `%` 对负数返回非负（`(2-8) % 3 == 0`）⇒ `every=3, start=08:00` 在 **02:00/05:00 也会触发**。
  本模块**照实复刻**（预测必须与执行一致，不能"修"成只在 08:00 之后）。

用法
----
    from data import task_schedule as ts
    ts.slot_minutes({"kind": "minute", "every_minutes": 30, "start": "09:30", "duration": "06:00"})
    ts.due_so_far(schedule, datetime.now())      # 已到点次数
    ts.next_slot(schedule, datetime.now())       # {'date': '2026-10-09', 'time': '21:00', 'dt': ...}
    ts.schedule_text(schedule)                   # 页面显示用（如 "每 30 分钟（09:30–15:30）"）

★纯函数、无 IO、无副作用（守卫可直接反证）。
"""
from datetime import date, datetime, timedelta

__all__ = ["parse_hhmm", "slot_minutes", "slot_labels", "due_so_far", "missed_slots",
           "next_slot", "schedule_text"]

DAY_MIN = 24 * 60


def parse_hhmm(text, default=0) -> int:
    """"HH:MM" → 当日分钟数；解析失败返回 default（缺省不崩）。"""
    try:
        s = str(text or "").strip()
        if not s:
            return int(default)
        if ":" not in s:
            return int(float(s))
        h, m = s.split(":")[:2]
        return int(h) * 60 + int(m)
    except (TypeError, ValueError):
        return int(default)


def _fmt(minute: int) -> str:
    minute = int(minute) % DAY_MIN
    return "%02d:%02d" % (minute // 60, minute % 60)


def _duration_min(raw, default=0) -> int:
    """duration 允许 "HH:MM"（"24:00" = 1440）或纯分钟数（如 360）。"""
    s = str(raw or "").strip()
    if not s:
        return int(default)
    if ":" in s:
        return parse_hhmm(s, default)
    try:
        return int(float(s))
    except (TypeError, ValueError):
        return int(default)


def slot_minutes(schedule: dict) -> list:
    """当日排期时刻（分钟数，升序去重）。与 watcher `_due_key` 的 kind 语义逐字对应。

    ★缺省值与 `scripts/pipeline_watcher.py::_due_key` 完全一致（daily time=18:30、
      hourly every_hours=4/start=02:00、minute every_minutes=30/start=00:00/duration=24:00）
      —— 否则"字段缺失"的任务会出现预测与执行两套答案。
    """
    sc = schedule or {}
    kind = str(sc.get("kind") or "daily").strip().lower()
    if kind == "daily":
        return [parse_hhmm(sc.get("time"), 18 * 60 + 30) % DAY_MIN]
    if kind == "hourly":
        try:
            every = max(1, int(sc.get("every_hours") or 4))
        except (TypeError, ValueError):
            every = 4
        start = parse_hhmm(sc.get("start"), 2 * 60)
        sh, sm = start // 60, start % 60
        # ★跨零点取模，照实复刻 watcher（见模块 docstring）
        return sorted({h * 60 + sm for h in range(24) if (h - sh) % every == 0})
    if kind == "minute":
        try:
            every = max(1, int(sc.get("every_minutes") or 30))
        except (TypeError, ValueError):
            every = 30
        start = parse_hhmm(sc.get("start"), 0)
        end = start + max(1, _duration_min(sc.get("duration"), DAY_MIN - start))
        end = min(end, DAY_MIN)
        return [t for t in range(start, end, every) if t < DAY_MIN]
    return []


def slot_labels(schedule: dict) -> list:
    """当日排期时刻 → ["HH:MM", ...]。"""
    return [_fmt(m) for m in slot_minutes(schedule)]


def _now_minute(now: datetime) -> int:
    return int(now.hour) * 60 + int(now.minute)


def due_so_far(schedule: dict, now: datetime) -> int:
    """**已到点**的排期次数（分母口径：progress.metric = passed_slots）。"""
    cur = _now_minute(now)
    return len([m for m in slot_minutes(schedule) if m <= cur])


def missed_slots(schedule: dict, now: datetime, grace_sec: int = 900) -> int:
    """已到点但**已过宽限期**的排期次数（"错过"的候选；是否真错过还要看台账完成数）。"""
    cur = _now_minute(now)
    grace = max(0, int(grace_sec or 0)) // 60
    return len([m for m in slot_minutes(schedule) if m + grace <= cur])


def next_slot(schedule: dict, now: datetime) -> dict:
    """下一次排期（今天未过则今天，全过则明天）。无排期返回 None。"""
    cur = _now_minute(now)
    for m in slot_minutes(schedule):
        if m > cur:
            return {"date": now.date().isoformat(), "time": _fmt(m),
                    "dt": datetime(now.year, now.month, now.day) + timedelta(minutes=m)}
    mins = slot_minutes(schedule)
    if not mins:
        return None
    d = now.date() + timedelta(days=1)
    nxt = datetime(d.year, d.month, d.day) + timedelta(minutes=mins[0])
    return {"date": d.isoformat(), "time": _fmt(mins[0]), "dt": nxt}


def schedule_text(schedule: dict) -> str:
    """人类可读的排期描述（页面「定时启动时间」列）。"""
    sc = schedule or {}
    kind = str(sc.get("kind") or "daily").strip().lower()
    if kind == "daily":
        return "每日 %s" % _fmt(parse_hhmm(sc.get("time"), 18 * 60 + 30))
    if kind == "hourly":
        try:
            every = max(1, int(sc.get("every_hours") or 4))
        except (TypeError, ValueError):
            every = 4
        start = parse_hhmm(sc.get("start"), 2 * 60)
        sm = start % 60
        head = "每小时" if every == 1 else "每 %d 小时" % every
        if sm:
            head += " 第 %d 分" % sm
        return "%s（%s 起）" % (head, _fmt(start))
    if kind == "minute":
        try:
            every = max(1, int(sc.get("every_minutes") or 30))
        except (TypeError, ValueError):
            every = 30
        start = parse_hhmm(sc.get("start"), 0)
        dur = max(1, _duration_min(sc.get("duration"), DAY_MIN - start))
        end = min(start + dur, DAY_MIN)
        head = "每分钟" if every == 1 else "每 %d 分钟" % every
        if start == 0 and end >= DAY_MIN:
            return "%s（全天）" % head
        return "%s（%s–%s）" % (head, _fmt(start), _fmt(end))
    return str(sc or "") or "—"
