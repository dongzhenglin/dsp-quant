# -*- coding: utf-8 -*-
r"""validation/test_zzshare_source.py — ★2026-12-06：自在量化 zzshare 移植层 + 多源效率调度守卫

为什么需要
----------
`data/zzshare_source.py` 是对外部 SDK（github.com/zzquant/zzshare，MIT，68 接口）的**手工移植**，
不是 `pip install` 来的依赖。手工移植最容易出三类事故：
  1) **契约漂移**：接口数变少、路径占位符与参数名对不上 → 调用时才 404/422；
  2) **口径漂移**：日线 11/18 字段投影、复权 candle_mode、volume/amount 单位错 →
     数据"看起来有"，落进 bars.db 就是脏的；
  3) **调度失联**：移植了但没进 datafeed/效率基准 → 永远排在候选末尾当摆设。

本套件就是这三类事故的探针。**离线为主**（monkeypatch 掉 HTTP），
只有 I 组需要联网，且联网失败按"跳过式失败"如实报出，不伪装成通过。

断言清单
--------
A 接口契约（离线）
  A1 SPEC 恰好 68 条
  A2 每个 path 的 {占位符} 都出现在 params 里（否则永远拼不出路径）
  A3 68 条全部映射到某个能力（CAP_OF 全覆盖）
  A4 CAPS 的并集 == SPEC 的键集（不漏、不多、不重）
  A5 后处理类型只出现已知枚举（kline/kline_day/plate_kline/finance/trend/None）
B 代码归一（纯函数）
  B1 to_ts_code：六位/带交易所/带 .SS/.XSHG/北交所
  B2 bare_code：带后缀 → 六位
  B3 to_backend_exchange：SSE→SS / GEM / STAR→KSH / 未知→None
C 日线投影（离线假 HTTP）
  C1 默认返回 11 字段（tushare 兼容口径）
  C2 fields='all' 返回 18 字段，且含 turnover_rate / quote_rate / is_st
  C3 adj='qfq' → 请求参数 candle_mode=1；hfq → 2；不复权 → 0
  C4 ts_code 与 trade_date 同时为空 → ZzParameterError（不是静默查全市场）
  C5 个股区间走 /v3/market/kline/day/{ts_code}；全市场走 /v3/market/kline/day
D bars.db 口径（离线）
  D1 daily_bar_rows 输出 14 列，volume=股 / amount=元 / turn=% / is_st=0-1
  D2 trade_date 20261204 → 2026-12-04；缺 is_st 时补 0
E frame() 归一（离线）
  E1 dict 含 items → 展开成多行（而不是 1 行包着 list）
F 限流账本分档（离线）
  F1 匿名 → zzshare_anon；有 token → zzshare（两本独立账，互不牵连）
G 效率基准（离线假候选）
  G1 load() 无文件 → ok=False 且不抛
  G2 run() 的 ok 口径 = 传输成功且行数>0；0 行记 empty 而非 ok
  G3 覆盖率差 ≥5 倍时给出 caveat（防止"200 行比 5582 行高效"的假结论）
  G4 best_source / order_for 能取到择优与排序
H 调度接入（离线）
  H1 datafeed.CAPS 里 zz 已进入 bars/quote/snapshot，且新增 calendar/minute/sentiment
  H2 _apply_bench_order 按基准顺序重排（基准里没有的源保持在后）
I 在线（需网络）
  I1 trade_days 返回非空列表
  I2 daily 600519 返回 ≥1 行且含 close

用法
  .venv\Scripts\python.exe -B -X utf8 validation\test_zzshare_source.py
"""
from __future__ import annotations

import contextlib
import json
import sys
import tempfile
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASS, FAIL, SKIP = [], [], []


class SkipTest(Exception):
    """环境阻止了验证（≠ 功能坏了）。例如：匿名档被限流冷却、客户端未启动。

    ★为什么要与 FAIL 分开：zzshare 匿名档有真实额度（实测约 100 次/小时量级），
      被限流后 `data/throttle.py` 会触发 300s 共享冷却 —— 这**正是限流层在正常工作**。
      把它记成 FAIL 会让"守卫套件红"失去诊断价值（看的人分不清是代码坏了还是环境吵）。
      SKIP 单独计数、退出码仍然为 0，但**打印出来**，绝不静默吞掉。
    """


def check(name: str, fn) -> None:
    try:
        fn()
        PASS.append(name)
        print(f"PASS  {name}")
    except SkipTest as e:
        SKIP.append((name, str(e)))
        print(f"SKIP  {name}: {e}")
    except Exception as e:  # noqa: BLE001
        FAIL.append((name, e))
        print(f"FAIL  {name}: {type(e).__name__}: {e}")


import data.zzshare_source as ZZ  # noqa: E402


# ---------------------------------------------------------------- A 契约
def a1():
    assert len(ZZ.SPEC) == 68, len(ZZ.SPEC)


def a2():
    bad = []
    for name, e in ZZ.SPEC.items():
        for part in str(e["path"]).split("/"):
            if part.startswith("{") and part.endswith("}"):
                key = part[1:-1]
                if key not in e["params"]:
                    bad.append((name, key))
    assert not bad, f"占位符不在参数表里: {bad}"


def a3():
    missing = [n for n in ZZ.SPEC if n not in ZZ.CAP_OF]
    assert not missing, f"未映射能力: {missing}"


def a4():
    union = {ep for eps in ZZ.CAPS.values() for ep in eps}
    assert union == set(ZZ.SPEC), (len(union), len(ZZ.SPEC),
                                  sorted(set(ZZ.SPEC) - union), sorted(union - set(ZZ.SPEC)))


def a5():
    known = {None, "kline", "kline_day", "plate_kline", "finance", "trend"}
    got = {e.get("post") for e in ZZ.SPEC.values()}
    assert got <= known, got - known


# ---------------------------------------------------------------- B 归一
def b1():
    cases = {"600519": "600519.SH", "000001": "000001.SZ", "600519.SS": "600519.SH",
             "000001.XSHE": "000001.SZ", "830799": "830799.BJ", "920001": "920001.BJ",
             "600519.SH": "600519.SH"}
    for raw, want in cases.items():
        assert ZZ.to_ts_code(raw) == want, (raw, ZZ.to_ts_code(raw), want)


def b2():
    assert ZZ.bare_code("600519.SH") == "600519"
    assert ZZ.bare_code(" 000001.sz ") == "000001"


def b3():
    assert ZZ.to_backend_exchange("SSE") == "SS"
    assert ZZ.to_backend_exchange("GEM") == "GEM"
    assert ZZ.to_backend_exchange("STAR") == "KSH"
    assert ZZ.to_backend_exchange("nope") is None
    assert ZZ.to_backend_exchange("") is None


# ---------------------------------------------------------------- C 投影
class _FakeApi(ZZ.ZzApi):
    """拦掉 HTTP，记录最后一次请求的 path/params，按需回放固定响应。"""

    def __init__(self, payload, **kw):
        super().__init__(token_="fake", **kw)
        self.payload = payload
        self.calls = []

    def _get(self, path, params=None):
        self.calls.append((path, dict(params or {})))
        return self.payload


def _kline_payload():
    return {"ts_code": "600519.SH", "candle_mode": 1, "count": 2, "list": [
        {"ts_code": "600519.SH", "trade_date": "20261204", "open": 1464.33,
         "high": 1486.43, "low": 1450.1, "close": 1481.06, "prev_close": 1465.5,
         "change": 15.56, "avg_price": 1472.99, "high_limit": 1612.05, "low_limit": 1318.95,
         "volume": 3856033.0, "turnover": 5679880937.06, "turnover_rate": 0.308456,
         "amp_rate": 2.479, "quote_rate": 1.0618, "is_paused": 0, "is_st": 0},
        {"ts_code": "600519.SH", "trade_date": "20261203", "open": 1477.02,
         "high": 1485.0, "low": 1466.0, "close": 1481.78, "prev_close": 1481.06,
         "change": 0.72, "avg_price": 1480.74, "high_limit": 1629.17, "low_limit": 1332.95,
         "volume": 2983443.0, "turnover": 4400000000.0, "turnover_rate": 0.25,
         "amp_rate": 1.5, "quote_rate": 0.0486, "is_paused": 0, "is_st": 0}]}


def c1():
    api = _FakeApi(_kline_payload())
    df = api.daily(ts_code="600519", start_date="20261201", end_date="20261205")
    want = ["ts_code", "trade_date", "open", "high", "low", "close",
            "pre_close", "change", "pct_chg", "vol", "amount"]
    assert list(df.columns) == want, list(df.columns)
    assert len(df) == 2


def c2():
    api = _FakeApi(_kline_payload())
    df = api.daily(ts_code="600519", start_date="20261201", end_date="20261205",
                   fields="all")
    for col in ("volume", "turnover", "turnover_rate", "quote_rate", "is_st",
                "avg_price", "high_limit", "low_limit", "prev_close", "amp_rate"):
        assert col in df.columns, f"缺列 {col}: {list(df.columns)}"
    assert len(df.columns) >= 17, len(df.columns)
    # ★刻意偏差（2026-12-06 实测）：官方 SDK 的 all 模式列清单里含 `factor`（复权因子），
    #   但后端 18 字段回包**根本不返回 factor** —— 官方实现用 reindex 把它补成一列全 NaN。
    #   全 NaN 列是陷阱（调用方会以为"拿到了复权因子"然后算出全空结果），
    #   因此本移植层**只在响应真的带 factor 时才出这一列**。
    assert "factor" not in df.columns, "后端不返回 factor 时不应生成全 NaN 列"


def c3():
    for adj, want in (("qfq", 1), ("hfq", 2), ("", 0)):
        api = _FakeApi(_kline_payload())
        api.daily(ts_code="600519", start_date="20261201", end_date="20261205", adj=adj)
        got = api.calls[-1][1].get("candle_mode")
        assert got == want, (adj, got, want)


def c4():
    api = _FakeApi(_kline_payload())
    try:
        api.daily()
    except ZZ.ZzParameterError:
        return
    raise AssertionError("ts_code 与 trade_date 均为空时必须抛 ZzParameterError")


def c5():
    api = _FakeApi(_kline_payload())
    api.daily(ts_code="600519", start_date="20261201", end_date="20261205")
    p_stock = api.calls[-1][0]
    assert p_stock == "v3/market/kline/day/600519.SH", p_stock
    api2 = _FakeApi(_kline_payload())
    api2.daily(trade_date="20261204", limit=50)
    p_mkt = api2.calls[-1][0]
    assert p_mkt == "v3/market/kline/day", p_mkt
    assert api2.calls[-1][1].get("trade_date") == "20261204"


# ---------------------------------------------------------------- D bars 口径
def d1():
    api = _FakeApi(_kline_payload())
    df = api.daily(ts_code="600519", start_date="20261201", end_date="20261205",
                   fields="all")
    rows = ZZ.daily_bar_rows(df, adjust="qfq")
    assert len(rows) == 2, len(rows)
    r = [x for x in rows if x["date"] == "2026-12-04"][0]
    assert set(r) == {"code", "date", "open", "high", "low", "close", "preclose",
                      "volume", "amount", "turn", "pct_chg", "is_st", "adjust", "source"}, set(r)
    assert r["code"] == "600519"
    assert abs(r["volume"] - 3856033.0) < 1e-6, r["volume"]      # 股，不做单位换算
    assert abs(r["amount"] - 5679880937.06) < 1e-3, r["amount"]   # 元
    assert abs(r["turn"] - 0.308456) < 1e-9, r["turn"]            # %
    assert abs(r["pct_chg"] - 1.0618) < 1e-9, r["pct_chg"]        # %
    assert r["is_st"] == 0 and r["adjust"] == "qfq" and r["source"] == "zzshare"


def d2():
    import pandas as pd  # noqa: PLC0415
    df = pd.DataFrame([{"ts_code": "000001.SZ", "trade_date": "20261204",
                        "open": 1, "high": 2, "low": 0.5, "close": 1.5,
                        "prev_close": 1.4, "volume": 100, "turnover": 200,
                        "turnover_rate": 3.0, "quote_rate": 7.1}])
    rows = ZZ.daily_bar_rows(df, adjust="none")
    assert rows[0]["date"] == "2026-12-04"
    assert rows[0]["is_st"] == 0, "缺 is_st 时必须补 0，而不是 None"


# ---------------------------------------------------------------- E frame
def e1():
    api = _FakeApi({"date": "2026-12-04", "items": [{"code": "881271"}, {"code": "881272"}],
                    "coverage": {"start": "2005-01-01"}})
    df = api.frame("ths_boards", kind="industry")
    assert len(df) == 2, len(df)
    assert "code" in df.columns


# ---------------------------------------------------------------- F 限流分档
def f1():
    old = ZZ.os.environ.get("ZZSHARE_TOKEN")
    try:
        ZZ.os.environ.pop("ZZSHARE_TOKEN", None)
        ZZ._TOKEN_CACHE.update({"at": 0.0, "value": ""})
        if ZZ.token() == "anonymous":
            assert ZZ._src() == "zzshare_anon", ZZ._src()
        ZZ.os.environ["ZZSHARE_TOKEN"] = "unit-test-token"
        assert ZZ._src() == "zzshare", ZZ._src()
    finally:
        ZZ.os.environ.pop("ZZSHARE_TOKEN", None)
        if old:
            ZZ.os.environ["ZZSHARE_TOKEN"] = old
        ZZ._TOKEN_CACHE.update({"at": 0.0, "value": ""})


# ---------------------------------------------------------------- G 效率基准
def _bench_mod():
    import data.datasource_bench as B  # noqa: PLC0415
    return B


def g1():
    B = _bench_mod()
    old = B.OUT
    try:
        B.OUT = Path(tempfile.mkdtemp()) / "none.json"
        d = B.load()
        assert d.get("ok") is False
        assert B.best_source("daily_bar") == ""
        assert B.order_for("daily_bar") == []
    finally:
        B.OUT = old


def _run_with_fake_catalog():
    B = _bench_mod()

    def fast(ctx):
        time.sleep(0.01)
        return 3

    def empty(ctx):
        return 0

    def boom(ctx):
        raise RuntimeError("假故障")

    fake = [
        {"source": "fast_src", "software": "假源A", "family": "测试", "cap": "daily_bar", "fn": fast},
        {"source": "empty_src", "software": "假源B", "family": "测试", "cap": "daily_bar", "fn": empty},
        {"source": "boom_src", "software": "假源C", "family": "测试", "cap": "daily_bar", "fn": boom},
    ]
    old_cat, old_out = B._catalog, B.OUT
    try:
        B._catalog = lambda: fake
        B.OUT = Path(tempfile.mkdtemp()) / "bench.json"
        return B, B.run(caps=["daily_bar"], timeout=5, repeat=1)
    finally:
        B._catalog = old_cat
        B.OUT = old_out


def g2():
    _, out = _run_with_fake_catalog()
    row = out["rows"][0]
    by = {c["source"]: c for c in row["candidates"]}
    assert by["fast_src"]["ok"] is True and by["fast_src"]["rows"] == 3
    assert by["empty_src"]["ok"] is False and by["empty_src"]["status"] == "empty", by["empty_src"]
    assert by["empty_src"]["transport_ok"] is True, "0 行是 empty，不是传输失败"
    assert by["boom_src"]["ok"] is False and by["boom_src"]["status"] == "fail"
    assert row["winner"] == "fast_src", row["winner"]


def g3():
    B = _bench_mod()

    def big(ctx):
        time.sleep(0.02)
        return 5000

    def small(ctx):
        time.sleep(0.005)
        return 200

    fake = [
        {"source": "small_src", "software": "小样本", "family": "测试", "cap": "daily_bar", "fn": small},
        {"source": "big_src", "software": "全市场", "family": "测试", "cap": "daily_bar", "fn": big},
    ]
    old_cat, old_out = B._catalog, B.OUT
    try:
        B._catalog = lambda: fake
        B.OUT = Path(tempfile.mkdtemp()) / "b.json"
        out = B.run(caps=["daily_bar"], timeout=5, repeat=1)
        row = out["rows"][0]
        assert row["winner"] == "small_src"
        assert row["caveat"], "行数差 25 倍时必须给覆盖率警告"
    finally:
        B._catalog = old_cat
        B.OUT = old_out


def g4():
    B = _bench_mod()
    d = Path(tempfile.mkdtemp()) / "b.json"
    d.write_text(json.dumps({"ok": True, "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
                             "rows": [{"cap": "daily_bar", "winner": "zzshare",
                                       "candidates": [{"source": "zzshare", "ok": True},
                                                      {"source": "tdx_local", "ok": True},
                                                      {"source": "dead", "ok": False}]}]},
                            ensure_ascii=False), encoding="utf-8")
    old = B.OUT
    try:
        B.OUT = d
        assert B.best_source("daily_bar") == "zzshare"
        assert B.order_for("daily_bar") == ["zzshare", "tdx_local"]
    finally:
        B.OUT = old


# ---------------------------------------------------------------- H 调度接入
def h1():
    from data import datafeed as DF  # noqa: PLC0415
    for cap, src in (("bars", "zz"), ("quote", "zz"), ("snapshot", "zz"),
                     ("calendar", "zz"), ("minute", "zz"), ("sentiment", "zz")):
        assert src in DF.CAPS.get(cap, []), f"{cap} 缺 zz: {DF.CAPS.get(cap)}"


def h2():
    import data.datasource_bench as B  # noqa: PLC0415
    from data import datafeed as DF  # noqa: PLC0415
    old = B.order_for
    try:
        B.order_for = lambda cap, max_age_min=720: ["zz", "ths_rest"]
        got = DF._apply_bench_order("bars", ["tdx_local", "zz", "ths_rest"])
        assert got[0] == "zz" and got[1] == "ths_rest", got
        assert got[2] == "tdx_local", got
    finally:
        B.order_for = old


# ---------------------------------------------------------------- J 限流锁（共享层回归）
# ★2026-12-06 由本轮实测的"363 秒/接口"事故驱动：锁文件被**本进程自己的 pid** 持有时，
#   `_pid_alive(自己)` 恒为真 ⇒ 不抢占也不释放 ⇒ 该源在本进程内永久失效，
#   再被 3 次重试放大。下面三条把"不泄漏 / 快失败 / 能抢占"钉死。
def _lock_path():
    from data import throttle as TH  # noqa: PLC0415
    return TH.STATE_DIR / "zzshare_anon.lock"


@contextlib.contextmanager
def _isolated_throttle_state():
    """把 throttle 的 STATE_DIR 换到临时目录再测锁。

    ★为什么必须隔离（2026-12-06 实测踩到）：这些测试直接操作
      `data/throttle/zzshare_anon.lock`，而**后台可能在跑真实任务**（基准/更新）
      正持有同一把锁 —— 结果是测试自己 PermissionError、且会把生产锁删掉。
      测试不该动生产状态文件。
    """
    from data import throttle as TH  # noqa: PLC0415
    old = TH.STATE_DIR
    tmp = Path(tempfile.mkdtemp(prefix="zz_lock_"))
    TH.STATE_DIR = tmp
    try:
        yield tmp
    finally:
        TH.STATE_DIR = old


def j1():
    from data import throttle as TH  # noqa: PLC0415
    with _isolated_throttle_state():
        p = _lock_path()
        for i in range(3):
            with TH.slot("zzshare_anon", wait_timeout=5):
                pass
            assert not p.exists(), f"第 {i + 1} 次释放后锁文件仍残留 → 会累积成永久自持锁"


def j2():
    """自持锁 + 新鲜 mtime：必须**快速失败**，不能空等 wait_timeout。"""
    import os  # noqa: PLC0415
    from data import throttle as TH  # noqa: PLC0415
    with _isolated_throttle_state():
        p = _lock_path()
        p.write_text(str(os.getpid()), encoding="utf-8")
        t0 = time.time()
        try:
            with TH.slot("zzshare_anon", wait_timeout=30):
                pass
            raise AssertionError("自持锁竟然被当成了可用名额（互斥被破坏）")
        except TimeoutError:
            pass
        el = time.time() - t0
        assert el < 3.0, f"自持锁空等了 {el:.2f}s（应 <3s 快速失败）"


def j3():
    """自持锁 + 过期 mtime（>180s）：必须被抢占，而不是永久卡死。"""
    import os  # noqa: PLC0415
    from data import throttle as TH  # noqa: PLC0415
    with _isolated_throttle_state():
        p = _lock_path()
        p.write_text(str(os.getpid()), encoding="utf-8")
        old = time.time() - 400
        os.utime(p, (old, old))
        with TH.slot("zzshare_anon", wait_timeout=5):
            pass


# ---------------------------------------------------------------- K 统一下载层
# data/unified_download.py 只做"能力名归一 + 参数翻译 + 按基准选层 + 失败降级"，
# 不实现取数；因此它的守卫全都能离线跑（打桩两层）。
def _uni():
    import data.unified_download as U  # noqa: PLC0415
    return U


def k1():
    """统一层必须覆盖 zzshare 的**每一个能力**，且不许指向不存在的能力名。

    ★注意两个命名空间不同：`ZZ.CAPS` 的键是**能力**（daily_bar/lhb/finance…），
      值是**接口名**（daily/lhb_list/finance_valuation…）。统一层 ROUTES 指向的是**能力**。
      早期这条断言拿"接口名集合"去比"能力值"，必然误报（也曾掩盖 market_scan 的真错）。
    """
    U = _uni()
    zz_cap_names = set(ZZ.CAPS)
    routed = {r["zzshare"] for r in U.ROUTES.values() if r.get("zzshare")}
    bad = {x for x in routed if x not in zz_cap_names}
    assert not bad, f"统一层指向了不存在的 zz 能力: {sorted(bad)}"
    missing = zz_cap_names - routed
    assert not missing, f"这些 zz 能力没有任何统一入口: {sorted(missing)}"


def k2():
    U = _uni()
    from data import datafeed as DF  # noqa: PLC0415
    for cap, route in U.ROUTES.items():
        if route.get("datafeed"):
            assert route["datafeed"] in DF.CAPS, \
                f"{cap} 指向了 datafeed 不存在的能力 {route['datafeed']}"


def k3():
    U = _uni()
    kw = U._kw_zz("daily_bar", {"code": "600519", "days": 30, "limit": 5})
    assert kw.get("ts_code") == "600519.SH", kw
    assert "start_date" in kw and "end_date" in kw, kw
    assert kw.get("limit") == 5, kw
    # 白名单裁剪：统一层的中性参数不该漏成上游 query
    assert "code" not in kw and "days" not in kw, kw


def k4():
    U = _uni()
    kw = U._kw_zz("minute_bar", {"code": "000001", "date": "2026-12-04", "freq": "5min"})
    assert kw.get("ts_code") == "000001.SZ", kw
    assert kw.get("trade_time") == "2026-12-04", kw
    assert kw.get("freq") == "5min", kw
    assert "date" not in kw, kw


def k5():
    U = _uni()
    r = U.download("no_such_cap", code="600519")
    assert r["ok"] is False and "未知能力" in r["error"], r


def _patch_layers(monkey_ds, monkey_zz, order):
    """把两层 fetch 与基准排序都打桩，返回 restore 函数。"""
    from data import datafeed as DF  # noqa: PLC0415
    from data import datasource_bench as B  # noqa: PLC0415
    old = (DF.fetch, ZZ.fetch, B.order_for)
    if monkey_ds is not None:
        DF.fetch = monkey_ds
    if monkey_zz is not None:
        ZZ.fetch = monkey_zz
    B.order_for = lambda cap, max_age_min=720: list(order)

    def restore():
        DF.fetch, ZZ.fetch, B.order_for = old
    return restore


def k6():
    U = _uni()
    calls = []

    def ds(cap, **kw):
        calls.append(("datafeed", cap))
        return {"ok": False, "source": "tdx_local", "rows": 0, "error": "打桩失败"}

    def zz(cap, **kw):
        calls.append(("zzshare", cap))
        return {"ok": False, "source": "zzshare", "rows": 0, "error": "打桩失败"}

    restore = _patch_layers(ds, zz, ["tdx_local", "zzshare"])
    try:
        r = U.download("daily_bar", code="600519", days=10)
    finally:
        restore()
    assert r["ok"] is False, r
    assert len(r["attempts"]) == 2, r["attempts"]
    assert [a["layer"] for a in r["attempts"]] == ["datafeed", "zzshare"], r["attempts"]
    assert r["empty"] is False, "有 error 时不能算 empty"


def k7():
    U = _uni()
    calls = []

    def ds(cap, **kw):
        calls.append(("datafeed", cap))
        return {"ok": True, "source": "tdx_local", "rows": 99}

    def zz(cap, **kw):
        calls.append(("zzshare", cap))
        return {"ok": True, "source": "zzshare", "rows": 7}

    # 基准说 zzshare 最快 → 必须先走 zzshare 层，不能固定走 datafeed
    restore = _patch_layers(ds, zz, ["zzshare", "tdx_local"])
    try:
        r = U.download("daily_bar", code="600519", days=10)
    finally:
        restore()
    assert r["ok"] is True, r
    assert r["layer"] == "zzshare", r
    assert calls and calls[0][0] == "zzshare", calls



# ---------------------------------------------------------------- L 缓存 / 配额 / 按接口封禁
# ★2026-12-06：这三样是"匿名档能不能生产用"的关键，全部离线可测。
def _tmp_path(name):
    import tempfile  # noqa: PLC0415
    return Path(tempfile.mkdtemp(prefix="zz_guard_")) / name


def l1():
    """TTL 规则：实时类不缓存 / rt_k 60s / 历史日期 12h / 当日 1h。"""
    assert ZZ._ttl_for("v3/market/trend/600519", {}) == 0.0
    assert ZZ._ttl_for("v3/market/kline/realtime", {"ts_code": "600519.SH"}) == ZZ.RTK_TTL
    assert ZZ._ttl_for("v3/market/kline/day/600519.SH",
                       {"start_date": "20200101", "end_date": "20200110"}) == 43200.0
    assert ZZ._ttl_for("v3/open/review/uplimit/hot", {"date1": "2000-01-01"}) == 43200.0
    # 财务基本面按季更新且接口慢（实测 finance_latest 18.7s）→ TTL 12h，重复调用不再等
    assert ZZ._ttl_for("v3/fundamentals/valuation/latest", {}) == 43200.0
    assert ZZ._ttl_for("v3/fundamentals/indicator/pit/2026-09-30", {}) == 43200.0
    # ★2026-12-07 分层 TTL（压住匿名 80 次/小时）：静态清单 24h、日内例行 6h；
    #   并且**历史日期优先**（历史数据不会变，不能被 6h 分层吃掉）。
    assert ZZ._ttl_for("v3/market/trade/days", {}) == 86400.0
    assert ZZ._ttl_for("v3/market/basic/list", {}) == 86400.0
    assert ZZ._ttl_for("v3/open/review/uplimit/hot", {}) == 21600.0
    assert ZZ._ttl_for("v3/market/hot/list", {}) == 21600.0
    assert ZZ._ttl_for("v3/open/review/uplimit/hot", {"date1": "2000-01-01"}) == 43200.0


def l2():
    """缓存存取 + 过期：同键命中、异键不命中、过期不命中。"""
    old = ZZ.CACHE_PATH
    ZZ.CACHE_PATH = _tmp_path("cache.db")
    try:
        assert ZZ.cache_get("k") is None
        ZZ.cache_put("k", "v3/x", {}, {"a": 1})
        assert ZZ.cache_get("k") == {"a": 1}
        assert ZZ.cache_get("other") is None
        # 过期：把 ttl 改成 0 后不应命中
        import sqlite3  # noqa: PLC0415
        con = ZZ._cache_conn()
        con.execute("UPDATE resp SET ttl=0 WHERE key='k'")
        con.commit()
        con.close()
        assert ZZ.cache_get("k") is None, "TTL=0 仍命中 → 缓存会返回过期数据"
    finally:
        ZZ.CACHE_PATH = old


def l3():
    """配额：匿名档到达上限后必须抛 ZzQuotaExceeded，且**不触网**。"""
    oldp, oldtok = ZZ.QUOTA_PATH, ZZ.os.environ.get("ZZSHARE_TOKEN")
    ZZ.QUOTA_PATH = _tmp_path("quota.json")
    try:
        ZZ.os.environ.pop("ZZSHARE_TOKEN", None)
        ZZ._TOKEN_CACHE.update({"at": 0.0, "value": ""})
        import time as _t  # noqa: PLC0415
        hour = int(_t.time() // 3600)
        ZZ.QUOTA_PATH.write_text('{"window": %d, "count": 999}' % hour, encoding="utf-8")
        try:
            ZZ._quota_take()
        except ZZ.ZzQuotaExceeded as exc:
            assert "配额" in str(exc)
            return
        raise AssertionError("配额用尽却未拦（会直接打到上游 429）")
    finally:
        ZZ.QUOTA_PATH = oldp
        if oldtok:
            ZZ.os.environ["ZZSHARE_TOKEN"] = oldtok
        ZZ._TOKEN_CACHE.update({"at": 0.0, "value": ""})


def l4():
    """按接口封禁：只封该路径，计数按**不同路径**，可清除。"""
    oldp = ZZ.BLOCK_PATH
    ZZ.BLOCK_PATH = _tmp_path("blocked.json")
    try:
        ZZ.blocks_clear()
        assert ZZ.blocked_until("p1") == 0.0
        assert ZZ._set_block("p1") == 1
        assert ZZ._set_block("p1") == 1, "同一接口重复封禁不应把计数刷成 2（否则误升级全局冷却）"
        assert ZZ._set_block("p2") == 2
        assert ZZ.blocked_until("p1") > 0 and ZZ.blocked_until("p2") > 0
        assert ZZ.blocked_until("p3") == 0.0
        ZZ.blocks_clear()
        assert ZZ.blocked_until("p1") == 0.0
    finally:
        ZZ.BLOCK_PATH = oldp


def l5():
    """429 只封接口、**不触发整源冷却**（这是本轮最关键的行为修正）。"""
    import contextlib  # noqa: PLC0415
    oldp, oldslot, oldnote = ZZ.BLOCK_PATH, ZZ._slot, ZZ._note_refusal
    oldtake = ZZ._quota_take
    ZZ.BLOCK_PATH = _tmp_path("blocked2.json")
    ZZ.blocks_clear()
    noted = []
    ZZ._note_refusal = lambda *a, **k: noted.append(a)
    ZZ._slot = contextlib.nullcontext
    # ★2026-12-06：本用例用**伪造的 429 响应**，不应受真实配额影响。
    #   配额耗尽时 _quota_take 会先抛 ZzQuotaExceeded，把"限流行为"测成"额度不足"。
    ZZ._quota_take = lambda *a, **k: None

    class _Resp:
        status_code = 429
        headers = {}
        def json(self):
            return {"detail": "Rate limit exceeded: 1 req/min"}
        def close(self):
            pass

    class _Sess:
        def get(self, *a, **k):
            return _Resp()
        def close(self):
            pass

    api = ZZ.ZzApi(token_="unit-token", max_retries=0, session=_Sess(), use_cache=False)
    try:
        try:
            api.call("trade_days", days=3)
        except ZZ.ZzRateLimitError:
            pass
        else:
            raise AssertionError("429 未抛 ZzRateLimitError")
        assert noted == [], "单接口 429 就触发了整源冷却（会冻死其它接口）"
        assert ZZ.blocked_until("v3/market/trade/days") > 0, "429 后未封禁该接口"
    finally:
        ZZ.BLOCK_PATH = oldp
        ZZ._slot = oldslot
        ZZ._quota_take = oldtake
        ZZ._note_refusal = oldnote


# ---------------------------------------------------------------- M 免费兜底与状态分类
def m1():
    """trend 能力必须有**零鉴权**首选源（否则匿名档整类不可用）。"""
    from data import datafeed as DF  # noqa: PLC0415
    cap = DF.CAPS.get("trend") or []
    assert cap, "datafeed 没有 trend 能力"
    assert cap[0] == "tx_trend", f"trend 首选应为腾讯（零鉴权），实际 {cap}"


def m2():
    import data.unified_download as U  # noqa: PLC0415
    assert U.ROUTES.get("trend", {}).get("datafeed") == "trend", U.ROUTES.get("trend")


def m3():
    """失败细分：限流/上游封禁/配置未启用/真异常 必须分开。"""
    import data.datasource_bench as B  # noqa: PLC0415
    assert B._status_of("Rate limit exceeded: 1 req/min") == "rate_limited"
    assert B._status_of("requests.exceptions.ConnectionError: RemoteDisconnected") == "blocked"
    assert B._status_of("RuntimeError: tdx-api 不可用") == "disabled"
    assert B._status_of("ValueError: boom") == "fail"


def m4():
    """东财 push2 的 WAF 断连要能被**短路记忆**，且原因可读。"""
    import data.eastmoney_source as E  # noqa: PLC0415
    assert isinstance(E.blocked_hosts(), dict)
    old = dict(E._HOST_DOWN)
    try:
        import time as _t  # noqa: PLC0415
        E._HOST_DOWN["push2his.eastmoney.com"] = _t.time() + 60
        bh = E.blocked_hosts()
        assert "push2his.eastmoney.com" in bh and bh["push2his.eastmoney.com"] > 0
        # 短路期内 _get 不应发起网络请求：返回 None 且 why 可读
        assert E._get("https://push2his.eastmoney.com/api/qt/stock/kline/get?secid=1.600519") is None
        why = (E._STATE.get("why") or {}).get("push2his.eastmoney.com", "")
        assert "WAF" in why or "短路" in why, why
    finally:
        E._HOST_DOWN.clear()
        E._HOST_DOWN.update(old)


# ---------------------------------------------------------------- N token-only 匿名
def n1():
    """★R798：只有「匿名必然被拒」的接口才算 token-only，日线/板块排行不得被误伤。"""
    assert ZZ.token_only("v3/market/kline/realtime")
    assert ZZ.token_only("/v3/market/trend/600519")
    assert ZZ.token_only("v3/market/trend/600519/date/2026-12-04")
    assert not ZZ.token_only("v3/market/kline/day/600519.SH")
    assert not ZZ.token_only("v3/market/plates/17/rank")


def n2():
    """★R798：匿名调 rt_k / trend_minute 必须**不发请求**就抛 ZzAuthError（不占配额、不制造 429）。"""
    class _Spy(ZZ.ZzApi):
        def __init__(self):
            super().__init__(token_="anonymous", use_cache=False)
            self.net = 0

        def _sess(self):
            self.net += 1
            raise AssertionError("匿名 token-only 接口不应触网")

    api = _Spy()
    for call in (lambda: api.rt_k("600519.SH"), lambda: api.trend_minute("600519")):
        try:
            call()
        except ZZ.ZzAuthError as exc:
            assert "ZZSHARE_TOKEN" in str(exc), str(exc)
        else:
            raise AssertionError("匿名调用 token-only 接口必须抛 ZzAuthError")
    assert api.net == 0, "匿名 token-only 接口触网了 %d 次" % api.net


# ---------------------------------------------------------------- I 在线
def i1():
    try:
        r = ZZ.api().call("trade_days", days=5)
    except Exception as exc:  # noqa: BLE001
        if ("CoolingDown" in type(exc).__name__ or "冷却" in str(exc)
                or "Quota" in type(exc).__name__ or "配额" in str(exc)):
            raise SkipTest(f"匿名档限流/配额用尽，环境阻止验证（非代码缺陷）：{str(exc)[:80]}") from exc
        raise
    lst = r if isinstance(r, list) else (r.get("list") if isinstance(r, dict) else None)
    assert lst, f"trade_days 返回空: {str(r)[:120]}"


def i2():
    try:
        df = ZZ.api().daily(ts_code="600519", start_date="20261101", end_date="20261205")
    except Exception as exc:  # noqa: BLE001
        if ("CoolingDown" in type(exc).__name__ or "冷却" in str(exc)
                or "Quota" in type(exc).__name__ or "配额" in str(exc)):
            raise SkipTest(f"匿名档限流/配额用尽，环境阻止验证（非代码缺陷）：{str(exc)[:80]}") from exc
        raise
    assert df is not None and len(df) >= 1, "daily 无数据"
    assert "close" in df.columns and float(df["close"].iloc[0]) > 0


def main() -> int:
    for name, fn in (
        ("A1 SPEC=68", a1), ("A2 占位符⊆参数", a2), ("A3 能力全覆盖", a3),
        ("A4 CAPS 并集一致", a4), ("A5 后处理枚举", a5),
        ("B1 to_ts_code", b1), ("B2 bare_code", b2), ("B3 交易所映射", b3),
        ("C1 日线11字段", c1), ("C2 全字段18列", c2), ("C3 复权 candle_mode", c3),
        ("C4 参数校验", c4), ("C5 路径分支", c5),
        ("D1 bars 口径", d1), ("D2 日期/is_st 补全", d2),
        ("E1 frame 展开 items", e1),
        ("F1 限流账本分档", f1),
        ("G1 无基准文件不抛", g1), ("G2 ok 口径", g2), ("G3 覆盖率警告", g3), ("G4 择优读取", g4),
        ("H1 datafeed CAPS", h1), ("H2 基准驱动排序", h2),
        ("J1 锁不泄漏", j1), ("J2 自持锁快失败", j2), ("J3 过期锁可抢占", j3),
        ("K1 统一层覆盖", k1), ("K2 datafeed 名合法", k2),
        ("K3 日线参数翻译", k3), ("K4 分钟参数翻译", k4),
        ("K5 未知能力不抛", k5), ("K6 全败降级留痕", k6), ("K7 基准选层", k7),
        ("L1 TTL 规则", l1), ("L2 缓存存取", l2), ("L3 配额护栏", l3),
        ("L4 按接口封禁", l4), ("L5 429 不冻整源", l5),
        ("M1 trend 零鉴权首选", m1), ("M2 unified trend 路由", m2),
        ("M3 失败细分", m3), ("M4 东财短路", m4),
        ("N1 token-only 判定", n1), ("N2 匿名不发请求", n2),
        ("I1 在线 trade_days", i1), ("I2 在线 daily", i2),
    ):
        check(name, fn)
    print(f"\n{len(PASS)} passed, {len(SKIP)} skipped, {len(FAIL)} failed")
    for n, why in SKIP:
        print(f"  ~ SKIP {n}: {why}")
    if FAIL:
        for n, e in FAIL:
            print(f"  - FAIL {n}: {type(e).__name__}: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
