# -*- coding: utf-8 -*-
r"""validation/test_event_seat_confirm.py — ★正向事件 + 席位接力确认守卫

断言
----
  A 标题分类：预增/中标/回购/增持；预减/预亏/不增持 不命中
  B 事件读取：临时库 30 日窗口、按 code 归并
  C 接力确认：有事件 + 游资/机构净买>0 → True；无龙虎榜 → note=no_lhb；无事件 → False
  D 本组已登记 validation/README.md

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_event_seat_confirm.py
"""
import io
import sqlite3
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== 正向事件 + 席位接力确认组 ==")
from strategy.event_seat_confirm import (classify_title, load_positive_events,   # noqa: E402
                                          annotate_events)

check("A1 预增", classify_title("2026年度业绩预增公告") == ["preincrease"])
check("A2 中标", classify_title("关于重大项目中标的公告") == ["win_bid"])
check("A3 回购", classify_title("关于回购公司股份的进展公告") == ["buyback"])
check("A4 增持", classify_title("董事增持公司股份") == ["increase"])
check("A5 预亏/预减/不增持 不命中",
      classify_title("业绩预亏公告") == [] and classify_title("业绩预减公告") == []
      and classify_title("承诺不增持") == [])

_tmp = Path(tempfile.mkdtemp(prefix="event_seat_test_"))
_db = _tmp / "ann.db"
con = sqlite3.connect(_db)
con.execute("CREATE TABLE announcement_index (code TEXT, available_at TEXT, title TEXT)")
con.executemany("INSERT INTO announcement_index VALUES (?,?,?)", [
    ("000001", "2026-12-03T10:00:00+00:00", "关于重大项目中标的公告"),
    ("000002", "2026-11-01T10:00:00+00:00", "关于回购公司股份的公告"),
    ("000003", "2026-12-03T10:00:00+00:00", "关于股东减持的公告"),
])
con.commit()
con.close()
ev = load_positive_events(["000001", "000002", "000003"], "2026-12-04", window=5, db_path=_db)
check("B1 近 5 日窗口：000001 命中、000002 超出、000003 非正向",
      "000001" in ev and "000002" not in ev and "000003" not in ev, ev)

items = [
    {"code": "000001.SZ", "seat_flow": {"hot_net": 100.0, "inst_net": 50.0}},
    {"code": "000002.SZ", "seat_flow": {"hot_net": 0.0, "inst_net": 10.0}},
    {"code": "000003.SZ", "seat_flow": {"hot_net": 10.0, "inst_net": 0.0}},
]
# 用临时库读事件；000002 的事件在窗口外，补一条当天事件用于“机构接力”验证
con = sqlite3.connect(_db)
con.execute("INSERT INTO announcement_index VALUES (?,?,?)",
            ("000002", "2026-12-03T10:00:00+00:00", "关于回购公司股份的进展公告"))
con.commit()
con.close()
items = annotate_events(items, "2026-12-04", window=5, db_path=_db)
check("C1 事件 + 游资净买 → confirm（follow=hot）",
      items[0].get("event_seat_confirm") is True and items[0].get("event_seat_follow") == "hot",
      items[0].get("event_types"))
check("C2 事件 + 机构净买 → confirm（follow=inst）",
      items[1].get("event_seat_confirm") is True and items[1].get("event_seat_follow") == "inst",
      items[1].get("event_types"))
check("C3 无事件 → confirm=False", items[2].get("event_seat_confirm") is False)
_no = annotate_events([{"code": "000001.SZ"}], "2026-12-04", window=5, db_path=_db)[0]
check("C4 有事件但无龙虎榜 → note=no_lhb",
      _no.get("event_seat_confirm") is False and _no.get("event_seat_note") == "no_lhb")

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("D1 本组已登记 validation/README.md", "test_event_seat_confirm.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)
