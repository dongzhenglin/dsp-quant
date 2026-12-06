# -*- coding: utf-8 -*-
r"""validation/test_tdx_avg_price.py — ★R704 组：全A 平均股价改用通达信 880003

为什么有这一组（2026-11-28 业主指令）
-------------------------------------
「通过通达信金融终端下载 880003 平均股价数据到 dsh quant，替换掉原来的 A股平均股价
（本地自算·等权算术平均），不需要本地自己计算。」
⇒ 新增 `data/ingest_tdx_avg_price.py`（终端 vipdoc day 解析入库）与
`data/build_avg_price.py::load_pack` 的 tdx 优先/无本地兜底行为。本组钉住口径与「不回退」。

断言
----
  A1 解析器：合成 .day 逐字段正确（u32 价格×100 / 日期 ISO / 尾部残字节）
  A2 校验器：非空、升序、末日不晚于今天、价格量级
  B1 真实文件：C:\new_tdx64（或候选）解析成功，>3000 行、起点 2011-10-19
  B2 口径：880003 末日 ≈ bars.db 同日全部 6 位 A 股不复权收盘均值（容差 0.05 元）
  C1 入库幂等：连续两次 ingest → 行数/末日/收盘不变（临时库，不碰生产库）
  D1 load_pack：source=tdx、series 起点=tdx 起点、末值=880003、v_local 存在
  D2 无兜底：tdx 与 ths 都为空时 load_pack 返回 ok=false 且 error 指向 880003
  E1 live_api：data_source=tdx、tdx.active=True、formula 含 880003、range 与序列一致
  E2 区间涨跌幅：ALL 行 src=tdx 且 chg 非全空
  E3 板块 K线：avg_open/high/low 有值且 low<=close<=high
  E4 板块概览极值=OHLC 高/低（扩展段无 OHLC 用收盘）
  F1 前端/日链接线：market/portal 含「通达信 880003」，日链含 ingest_tdx_avg_price
  F2 默认今年 + 板块日K线（markRange('ytd') / hasOHLC）
  G1 本组登记进 validation/README.md

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_tdx_avg_price.py
"""
import io
import sqlite3
import struct
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== R704 组：通达信 880003 全A 平均股价 ==")
import data.ingest_tdx_avg_price as T                           # noqa: E402
import data.build_avg_price as B                                # noqa: E402

# ── A1/A2 解析器与校验器（合成样本）────────────────────────────────
with tempfile.TemporaryDirectory() as td:
    p = Path(td) / "sh880003.day"
    recs = [(20240102, 1000, 1100, 900, 1050, 123456.0, 888, 0),
            (20240103, 1060, 1200, 1000, 1150, 234567.0, 999, 0)]
    p.write_bytes(b"".join(struct.pack("<IIIIIfII", *r) for r in recs) + b"xyz")
    parsed = T.parse_day_file(p)
    r0, r1 = parsed["rows"]
    check("A1 合成 .day 逐字段（日期/OHLC=×100/成交量/尾部残字节）",
          len(parsed["rows"]) == 2 and r0["date"] == "2024-01-02"
          and abs(r0["open"] - 10.00) < 1e-9 and abs(r0["low"] - 9.00) < 1e-9
          and abs(r1["close"] - 11.50) < 1e-9 and r1["volume"] == 999
          and parsed["tail_bytes"] == 3,
          {"first": r0, "tail": parsed["tail_bytes"]})
    chk = T.validate(parsed)
    check("A2 校验器：非空/升序/末日不晚于今天/价格量级",
          chk.get("ok") and chk["rows"] == 2 and chk["range_start"] == "2024-01-02"
          and chk["range_end"] == "2024-01-03" and abs(chk["close_last"] - 11.5) < 1e-9,
          chk)

# ── B1/B2 真实终端文件与口径 ───────────────────────────────────────
real = None
for cand, _mt, _sz in T.candidates():
    real = Path(cand)
    break
if real is None:
    check("B1 真实终端 880003 文件存在并可解析", False, "候选为空")
else:
    parsed = T.parse_day_file(real)
    chk = T.validate(parsed)
    check("B1 真实终端 880003：>3000 行、起点 2011-10-19、末日<=今天",
          chk.get("ok") and chk["rows"] > 3000 and chk["range_start"] == "2011-10-19"
          and chk["range_end"] <= T.datetime.now().strftime("%Y-%m-%d"),
          {"file": str(real), "rows": chk.get("rows"), "range": (chk.get("range_start"),
                                                                 chk.get("range_end"))})

st = T.load_status()
if st.get("available") and (BASE / "data" / "cache" / "bars.db").exists():
    con = sqlite3.connect("file:%s?mode=ro" % (BASE / "data" / "cache" / "bars.db").as_posix(),
                          uri=True, timeout=30)
    try:
        con2 = sqlite3.connect("file:%s?mode=ro" % (BASE / "data" / "cache" / "avg_price.db").as_posix(),
                               uri=True, timeout=30)
        try:
            from data.trade_calendar import latest_closed_trade_date  # noqa: PLC0415
            _cut = latest_closed_trade_date() or T.datetime.now().strftime("%Y-%m-%d")
            d, c = con2.execute(
                "SELECT date, close FROM tdx_avg_price WHERE date<=? "
                "ORDER BY date DESC LIMIT 1", (_cut,)).fetchone()
        finally:
            con2.close()
        rows = con.execute("SELECT code, close FROM daily_bar WHERE date=? AND adjust='none'",
                           (d,)).fetchall()
    finally:
        con.close()
    import re
    rx = re.compile(r"^\d{6}\.(SH|SZ|BJ)$")
    vals = [float(v) for code, v in rows if rx.match(str(code)) and v]
    mean = sum(vals) / len(vals) if vals else None
    check("B2 880003 末日 ≈ bars.db 同日全A 不复权收盘均值（容差 0.05 元）",
          mean is not None and abs(float(c) - mean) <= 0.05,
          {"date": d, "tdx": c, "bars_mean": round(mean, 4) if mean else None,
           "diff": round(float(c) - mean, 4) if mean else None})
else:
    check("B2 880003 末日 ≈ bars.db 横截面均值", False, "tdx 未入库或 bars.db 缺失")

# ── C1 入库幂等（临时库，不碰生产库）──────────────────────────────
with tempfile.TemporaryDirectory() as td:
    tmp = Path(td) / "avg_price.db"
    old = T.OUT_DB
    T.OUT_DB = tmp
    try:
        day = Path(td) / "x.day"
        day.write_bytes(b"".join(struct.pack("<IIIIIfII", *x) for x in
                                 [(20240102, 1000, 1100, 900, 1050, 1.0, 10, 0),
                                  (20240103, 1000, 1100, 900, 1060, 1.0, 11, 0)]))
        T.ingest(day)
        con = sqlite3.connect(str(tmp))
        a = con.execute("SELECT COUNT(*), MAX(date), (SELECT close FROM tdx_avg_price "
                        "ORDER BY date DESC LIMIT 1) FROM tdx_avg_price").fetchone()
        con.close()
        T.ingest(day)
        con = sqlite3.connect(str(tmp))
        b = con.execute("SELECT COUNT(*), MAX(date), (SELECT close FROM tdx_avg_price "
                        "ORDER BY date DESC LIMIT 1) FROM tdx_avg_price").fetchone()
        con.close()
        check("C1 入库幂等：连续两次 ingest 行数/末日/收盘不变",
              a == b and a[0] == 2 and abs(a[2] - 10.60) < 1e-9, {"first": a, "second": b})
    finally:
        T.OUT_DB = old

# ── D1/D2 load_pack 口径与「无本地兜底」────────────────────────────
pack = B.load_pack()
check("D1 load_pack：source=tdx、起点=tdx 起点、末值=880003、v_local 存在",
      pack.get("ok") and pack["overview"]["source"] == "tdx"
      and pack["series"][0]["src"] == "tdx"
      and pack["series"][0]["d"] == B.tdx_status().get("range_start")
      and abs(pack["series"][-1]["v"] - pack["overview"]["last"]) < 1e-9
      # 盘中今日 v_local 可能尚未生成；只要历史有对照即可
      and any(x.get("v_local") is not None for x in pack["series"])
      # ★K线口径：区间极值＝最高/最低（不是收盘），与页面日K线标注一致
      and abs(pack["overview"]["high"] - max(x["h"] for x in pack["series"])) < 1e-9
      and abs(pack["overview"]["low"] - min(x["l"] for x in pack["series"])) < 1e-9,
      {"source": pack.get("overview", {}).get("source"),
       "start": pack["series"][0]["d"] if pack.get("series") else None})

from unittest import mock                                        # noqa: E402
with mock.patch.object(B, "load_tdx_series", return_value=[]), \
     mock.patch.object(B, "load_ths_series", return_value=[]):
    empty = B.load_pack()
check("D2 tdx/ths 都为空 → ok=false 且不回退本地（error 指向 880003）",
      empty.get("ok") is False and "880003" in str(empty.get("error"))
      and not empty.get("series"),
      {"ok": empty.get("ok"), "error": empty.get("error")})

# ── E1/E2 接口层 ───────────────────────────────────────────────────
from deck import live_api                                       # noqa: E402
d = live_api.live_avg_price()
check("E1 live_api：data_source=tdx、tdx.active、formula/range 一致",
      d.get("ok") and d.get("data_source") == "tdx" and d["tdx"].get("active")
      and "880003" in str(d.get("formula"))
      and d.get("range_start") == d["series"][0]["d"]
      and d.get("range_end") == d["series"][-1]["d"],
      {"data_source": d.get("data_source"), "range": (d.get("range_start"), d.get("range_end"))})
ch = live_api.live_avg_price_changes()
allrow = next((r for r in ch.get("rows") or [] if r.get("sector") == "ALL"), None)
check("E2 区间涨跌幅 ALL 行：src=tdx 且 chg 非全空",
      ch.get("ok") and allrow is not None and allrow.get("src") == "tdx"
      and any(v is not None for v in (allrow.get("chg") or [])),
      {"src": (allrow or {}).get("src")})

# E3/E4 ★2026-11-28 板块日K线：板块序列也带加权开/高/低（2016-03-31 起）
sp = B.load_sector_pack("881121.TI")
spser = sp.get("series") or []
last_s = spser[-1] if spser else {}
check("E3 板块 K线：avg_open/high/low 有值且 low<=close<=high",
      bool(spser) and last_s.get("o") is not None and last_s.get("h") is not None
      and last_s.get("l") is not None
      and last_s["l"] <= last_s["v"] <= last_s["h"],
      last_s)
_hs = [x["h"] for x in spser if x.get("h") is not None]
_ls = [(x["l"] if x.get("l") is not None else x["v"]) for x in spser]
check("E4 板块概览极值＝OHLC 高/低（扩展段无 OHLC 用收盘）",
      bool(_hs) and abs(sp["overview"]["high"] - max(_hs)) < 1e-3
      and abs(sp["overview"]["low"] - min(_ls)) < 1e-3,
      {"high": sp["overview"]["high"], "low": sp["overview"]["low"]})

# ── F1 接线 ────────────────────────────────────────────────────────
mk = io.open(BASE / "ui_v2" / "pages" / "market.html", encoding="utf-8").read()
pt = io.open(BASE / "ui_v2" / "pages" / "portal.html", encoding="utf-8").read()
dp = io.open(BASE / "data" / "daily_pipeline.py", encoding="utf-8").read()
mw = io.open(BASE / "data" / "manual_update_worker.py", encoding="utf-8").read()
check("F1 前端/日链接线：market+portal 有通达信 880003、日链有 ingest_tdx_avg_price",
      "通达信 880003" in mk and "通达信 880003" in pt
      and "ingest_tdx_avg_price.py" in dp and "ingest_tdx_avg_price.py" in mw)
# F2 ★2026-11-28：打开即「今年」；板块也走日K线（hasOHLC 分支 + 混合折线）
check("F2 默认今年 + 板块日K线接线（markRange('ytd') / hasOHLC）",
      "markRange('ytd')" in mk and "_lastY" in mk and "hasOHLC(ci)" in mk)

# ── H 组：一键更新（7709 实时/收盘）──────────────────────────────
import data.update_tdx_avg_price as U                          # noqa: E402
from datetime import datetime as _dt                            # noqa: E402

from unittest import mock as _mock                          # noqa: E402
with _mock.patch("data.trade_calendar.latest_closed_trade_date", return_value="2026-11-30"):
    _stale_last = U._last_closed(_dt(2026, 12, 1, 19, 41))
check("H1 盘中/收盘判定 + 本地日历滞后时 15:05 后取今天",
      U.mode_for(_dt(2026, 11, 30, 10, 0), "2026-11-30") == "realtime"
      and U.mode_for(_dt(2026, 11, 30, 16, 0), "2026-11-30") == "close"
      and U.mode_for(_dt(2026, 11, 28, 10, 0), "2026-11-28") == "close"
      and U.mode_for(_dt(2026, 11, 27, 10, 0), "2026-11-27") == "realtime"
      and _stale_last == "2026-12-01",
      {"monday_10": U.mode_for(_dt(2026, 11, 30, 10, 0), "2026-11-30"),
       "monday_16": U.mode_for(_dt(2026, 11, 30, 16, 0), "2026-11-30"),
       "stale_calendar_last": _stale_last})

with tempfile.TemporaryDirectory() as td:
    tmp = Path(td) / "avg_price.db"
    old = T.OUT_DB
    T.OUT_DB = tmp
    try:
        rows = [{"date": "2026-11-27", "open": 20.21, "high": 22.13, "low": 20.18,
                 "close": 22.13, "volume": 1.0, "amount": 2.0},
                {"date": "2026-11-30", "open": 22.27, "high": 23.39, "low": 22.05,
                 "close": 23.33, "volume": 3.0, "amount": 4.0}]
        a = U._upsert(rows, {"tdx_last_mode": "close", "tdx_last_date": "2026-11-30"})
        b = U._upsert(rows, {"tdx_last_mode": "close", "tdx_last_date": "2026-11-30"})
        con = sqlite3.connect(str(tmp))
        n, d, c = con.execute(
            "SELECT COUNT(*), MAX(date), (SELECT close FROM tdx_avg_price ORDER BY date DESC LIMIT 1) "
            "FROM tdx_avg_price").fetchone()
        con.close()
        check("H2 一键写库幂等：行数/末日/收盘稳定，重复点击不增行",
              n == 2 and d == "2026-11-30" and abs(c - 23.33) < 1e-9
              and a["rows_added"] == 2 and b["rows_added"] == 0,
              {"rows": n, "last": d, "close": c, "added1": a["rows_added"],
               "added2": b["rows_added"]})
    finally:
        T.OUT_DB = old

_deck = io.open(BASE / "deck" / "deck_server.py", encoding="utf-8").read()
mk2 = io.open(BASE / "ui_v2" / "pages" / "market.html", encoding="utf-8").read()
check("H3 一键更新接线：POST 路由 + 页面按钮/函数",
      '"/api/live/avg_price_refresh"' in _deck
      and 'id="mk-refresh"' in mk2 and "refresh880003" in mk2
      and "更新 880003" in mk2,
      {"route": "/api/live/avg_price_refresh" in _deck, "btn": 'id="mk-refresh"' in mk2})

# ── H4/H5：通达信更新目录（数据/任务/控制三处入口）──────────────
import deck.tdx_update as TU                                    # noqa: E402

_cat = {x["key"]: x for x in TU.catalog()}
check("H4 通达信更新目录：10 项，快/慢/盘后与可用性如实",
      set(_cat) == {"avg_price", "gbbq", "limit_pool", "minute", "dividend",
                    "daily_all", "index", "board", "gpcw", "northbound"}
      and _cat["avg_price"]["quick"] and _cat["gbbq"]["quick"] and _cat["limit_pool"]["quick"]
      and not _cat["minute"]["quick"] and not _cat["dividend"]["quick"]
      and all(_cat[k].get("postclose") for k in ("daily_all", "index", "board", "gpcw", "northbound"))
      and _cat["avg_price"]["available"] and _cat["gbbq"]["available"],
      {k: (v["quick"], v.get("postclose"), v["available"], v["est"]) for k, v in _cat.items()})

_dh = io.open(BASE / "ui_v2" / "pages" / "data.html", encoding="utf-8").read()
_ch = io.open(BASE / "ui_v2" / "pages" / "control.html", encoding="utf-8").read()
_cmp = (BASE / "ui_v2" / "components" / "tdx_update.js")
_tpc = (BASE / "data" / "update_tdx_postclose.py").read_text(encoding="utf-8")
_cmps = _cmp.read_text(encoding="utf-8")
_tdu = (BASE / "deck" / "tdx_update.py").read_text(encoding="utf-8")
_mk = (BASE / "ui_v2" / "pages" / "market.html").read_text(encoding="utf-8")
check("H5 数据/任务/控制三处入口 + 公共弹层 + 后端路由/进度/协同/60s自动接线",
      "data-tdx-open=" in _dh and "data-tdx-open=" in _ch
      and "tdx_update.js" in _dh and "tdx_update.js" in _ch
      and _cmp.is_file()
      and "/api/live/tdx_catalog" in _deck
      and "/api/live/tdx_update" in _deck
      and "/api/live/tdx_update_status" in _deck
      and "tdx-prog" in _cmps and "renderProgress" in _cmps
      and "@@PROGRESS" in _tdu and "_busy_other" in _tdu
      and "gaps_missing" in _tpc and "_bad_row" in _tpc and "_bad_new" in _tpc
      and "AUTO_MS = 60000" in _mk and "refresh880003(true)" in _mk
      and "setInterval(autoTick" in _mk and "更新 880003" in _mk,
      {"data": "data-tdx-open=" in _dh, "control": "data-tdx-open=" in _ch,
       "cmp": _cmp.is_file(), "progress": "tdx-prog" in _cmps,
       "coord": "_busy_other" in _tdu, "gap": "gaps_missing" in _tpc,
       "auto60": "AUTO_MS = 60000" in _mk})

# ── G1 登记 ────────────────────────────────────────────────────────
rd = io.open(BASE / "validation" / "README.md", encoding="utf-8").read()
check("G1 本组登记进 validation/README.md", "test_tdx_avg_price" in rd)

print("\n== 汇总 ==")
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    print("FAIL:", FAILS)
sys.exit(0 if not FAILS else 1)
