# -*- coding: utf-8 -*-
r"""validation/test_index_valuation_csi.py — ★R718 组：中证指数估值取数的「不卡死 / 不误报 / 日期口径」

为什么有这一组（2026-11-29 业主报障）
------------------------------------
业主截图：任务页 `fetch_index_valuation.py --with-csi` 的控制台停在
`[csi] CSI716567 失败：HTTPError HTTP Error 404: Not Found`，之后**28 分钟没有任何新行**，
只剩每 5s 一条心跳把同一条「失败」反复刷屏；指令「显示错误，请修复优化」。

现场实测（`logs/task_scheduled_LWQuant-IndexValuation_20261129_194500.log`，1,700s）：
  · 两条 404 之后卡在**第 3 只指数**，子进程 **CPU=0、无 TCP 连接** ⇒ 阻塞在网络读上；
  · 根因：`ak.stock_zh_index_value_csindex()` 内部是 `pd.read_excel(url)` —— **没有 timeout**，
    连接半死时永久阻塞 ⇒ 整个定时任务永不结束。
  · 另：404 被当「失败」打印（其实官网就没这个指数）；`str(日期)[:10]` 在整数形态下写出
    `20261127`（8 位）与既有 `2026-11-27` 混表 ⇒ `WHERE date=?` 查不到（实测写坏 760 行，已清）。

断言（全部可复跑、离线为主）：
  A 日期归一：整数 / 浮点 / ISO / Timestamp / None / NaT 六种形态 → `YYYY-MM-DD`
  B 解析：合成官方同构 xls（**日期列故意用整数**）→ 字段与日期口径正确
  C 404：`fetch_csi_one` 抛 `CSINotFound`；`fetch_csi_all` 计 `not_found` 且 `fail==0`，并落 404 缓存
  D 超时：抛 `TimeoutError` 不拖垮整轮（统计 `timeout`，函数仍正常返回）
  E 静态：不再走 akshare 的无超时 `read_excel(url)`；超时/并发/预算三个旋钮在；404 缓存 30 天
  F 真实机器（网络）：能取就校验日期口径，取不到只出声不判红

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_index_valuation_csi.py
"""
import io
import sys
import tempfile
import urllib.error
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
for _p in (str(BASE),):
    if _p not in sys.path:
        sys.path.insert(0, _p)

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== R718 组：中证指数估值取数 ==")
import data.fetch_index_valuation as m                     # noqa: E402

print("-- A 日期归一 --")
_cases = [(20261127, "2026-11-27"), (20261127.0, "2026-11-27"), ("2026-11-27", "2026-11-27"),
          ("2026-11-27 00:00:00", "2026-11-27"), (None, ""), ("NaT", "")]
_bad = [(v, m._norm_csi_date(v), want) for v, want in _cases if m._norm_csi_date(v) != want]
check("A1 六种形态都归一到 YYYY-MM-DD（整数 20261127 是实测出问题的那种）", not _bad, _bad[:3])

print("-- B 解析（合成官方同构 xls，日期列用整数）--")
_COLS = ["日期Date", "指数代码Index Code", "指数中文全称Chinese Name(Full)",
         "指数中文简称Index Chinese Name", "指数英文全称English Name(Full)",
         "指数英文简称Index English Name", "市盈率1(总股本)P/E1", "市盈率2(调整股本)P/E2",
         "股息率1(总股本)D/P1", "股息率2(调整股本)D/P2"]


def _fake_xls():
    import pandas as pd
    df = pd.DataFrame([[20261127, 300, "沪深300指数", "沪深300", "CSI 300", "CSI 300", 13.83, 15.08, 3.03, 2.71],
                       [20261126, 300, "沪深300指数", "沪深300", "CSI 300", "CSI 300", 13.84, 15.11, 3.03, 2.71]],
                      columns=_COLS)
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        df.to_excel(w, index=False)
    return buf.getvalue()


_REAL_FETCH = m._csi_fetch_bytes
try:
    _blob = _fake_xls()
    m._csi_fetch_bytes = lambda code, timeout=12.0: _blob
    _rows = m.fetch_csi_one("SH000300", 5)
    check("B1 解析出 2 行且日期是 YYYY-MM-DD（不是 20261127）",
          len(_rows) == 2 and [r["date"] for r in _rows] == ["2026-11-27", "2026-11-26"],
          [(r["date"], r["index_code"]) for r in _rows])
    check("B2 字段口径：市盈率1→pe_lyr / 市盈率2→pe_ttm / 股息率→dividend_yield",
          _rows and _rows[0]["pe_lyr"] == 13.83 and _rows[0]["pe_ttm"] == 15.08
          and _rows[0]["dividend_yield_1"] == 3.03, _rows[0] if _rows else None)
    check("B3 非中证系代码不发请求、直接返回空", m.fetch_csi_one("NDX", 5) == [])

    print("-- C 404 = 官网无此指数（不是失败）--")
    _tmp = Path(tempfile.mkdtemp(prefix="csi404_"))
    _real_cache = m.CSI_404_CACHE
    m.CSI_404_CACHE = _tmp / "csi404.json"
    # ★先把 B 组的假取数函数**还原**，否则后面 patched 的 urlopen 根本不会被调用（实测踩过）。
    m._csi_fetch_bytes = _REAL_FETCH
    # ★必须打在 `urllib.request.urlopen` 这一层（不是替换 `_csi_fetch_bytes`）：
    #   「404 → CSINotFound」的转换就在 `_csi_fetch_bytes` 内部，替掉整个函数等于跳过被测代码。
    _real_urlopen = m.urllib.request.urlopen

    def _raise404(req, timeout=None):
        raise urllib.error.HTTPError("u", 404, "Not Found", None, None)

    m.urllib.request.urlopen = _raise404
    try:
        m.fetch_csi_one("SH000300", 2)
        _raised = False
    except m.CSINotFound:
        _raised = True
    check("C1 404 → CSINotFound（不是裸 HTTPError 冒到调用方）", _raised)

    _rows2, _st2 = m.fetch_csi_all(codes=["SH000300", "CSI716567"], workers=2, timeout=2,
                                   budget_s=30, progress=0)
    check("C2 fetch_csi_all：404 计 not_found、**不计 fail**、不产出伪行",
          _st2["not_found"] == 2 and _st2["fail"] == 0 and _rows2 == [], _st2)
    check("C3 404 已落缓存（下次不再请求）", m.CSI_404_CACHE.exists()
          and len(m._csi_404_load()) == 2, m._csi_404_load())
    check("C4 缓存期内被跳过（新调用不再发请求）",
          m._csi_404_fresh(m._csi_404_load(), "SH000300",
                           __import__("datetime").datetime.now().date()))

    print("-- D 超时不得拖垮整轮 --")
    def _raise_timeout(req, timeout=None):
        raise TimeoutError("timed out")

    m.urllib.request.urlopen = _raise_timeout
    _t0 = __import__("time").time()
    _rows3, _st3 = m.fetch_csi_all(codes=["SH000300", "SH000905", "SH000852"], workers=2,
                                   timeout=1, budget_s=20, progress=0)
    _dur = __import__("time").time() - _t0
    check("D1 超时被计入 timeout 且整轮正常返回（不再永久阻塞）",
          _st3["timeout"] >= 1 and isinstance(_rows3, list) and _dur < 30,
          "%s / %.1fs" % (_st3, _dur))
    m.urllib.request.urlopen = _real_urlopen
finally:
    try:
        m.urllib.request.urlopen = _real_urlopen
    except Exception:
        pass
    m._csi_fetch_bytes = _REAL_FETCH
    try:
        m.CSI_404_CACHE = _real_cache
    except Exception:
        pass

print("-- E 静态：不许回到「无超时的 read_excel(url)」 --")
_src = (BASE / "data" / "fetch_index_valuation.py").read_text(encoding="utf-8")
# ★token 级判定（剔除注释/docstring）：根因说明里**必须**能提到 akshare 那个函数名，
#   否则后来人看不懂为什么不用它 —— 用字符串包含判会把我自己的注释判红（实测）。
_check_src = (BASE / "data" / "fetch_index_valuation.py").read_text(encoding="utf-8")
try:
    import ast as _ast
    _calls = set()
    for _node in _ast.walk(_ast.parse(_check_src)):
        if isinstance(_node, _ast.Attribute):
            _calls.add(_node.attr)
        elif isinstance(_node, _ast.Name):
            _calls.add(_node.id)
except Exception:
    _calls = set()
check("E1 代码里不再调用 akshare 的无超时封装（注释/文档不算）",
      "stock_zh_index_value_csindex" not in _calls)
check("E2 URL 取数走 urllib 且带 timeout", "urlopen(req, timeout=" in _src)
check("E3 三个旋钮在（并发/超时/预算）",
      "--csi-workers" in _src and "--csi-timeout" in _src and "--csi-budget" in _src)
check("E4 404 缓存有 30 天有效期常量", "CSI_404_RECHECK_DAYS = 30" in _src)
check("E5 日期用 _norm_csi_date 归一（不是裸 str(...)[:10]）",
      "_norm_csi_date(r.get(\"日期\"))" in _src)

print("-- F 真实机器（网络，取不到只出声）--")
try:
    _live = m.fetch_csi_one("SH000300", 15)
    _ok_fmt = bool(_live) and all(len(r["date"]) == 10 and r["date"][4] == "-" for r in _live)
    check("F1 实网取到沪深300 且日期是 YYYY-MM-DD", _ok_fmt,
          "%d 行 / 首行 %s" % (len(_live), _live[0]["date"] if _live else "-"))
except Exception as e:                                        # noqa: BLE001
    print("  ⚠ F1 跳过：本次实网取数失败（%s: %s）——不判红，离线断言已覆盖"
          % (type(e).__name__, str(e)[:60]))

print("\n" + "=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    print("FAIL 项：")
    for _f in FAILS:
        print("  -", _f)
sys.exit(1 if FAILS else 0)
