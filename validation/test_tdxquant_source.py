# -*- coding: utf-8 -*-
r"""validation/test_tdxquant_source.py — ★2026-12-01：TdxQuant 接入守卫

为什么需要
----------
业主「把通达信 TdxQuant 接到各类数据下载功能，作为备用源」——这类"接备用源"最容易做成假绿：
  · 配置写了但代码没读（`priority` 文档化 ≠ 生效）；
  · 代码写了但**没接线**（函数存在、没人调用）；
  · 接了线但**单位错**（TQ Volume=股、Amount=万元；tdx-api 是手 ⇒ 差 100 倍/1e4 倍）；
  · 接了线但**一个坏 code 拖垮整批**（实测 `SH.000001` 混入会让 get_market_data 整批返回空）；
  · 备用源**不可用时抛异常**，把主源也带走。

断言清单
--------
A 配置与逃生阀
  A1 params.yaml 有 data.tdxquant 且 market="5"（不是 "AG"）
  A2 params.yaml.example 同样有（开源模板齐全，否则用户拿不到）
  A3 config() 默认值合理（probe_ttl≥60、dir 非空）
  A4 TDXQUANT_DISABLED=1 ⇒ enabled=False（有全局逃生阀）
B 代码归一 / 个股过滤（纯函数，离线）
  B1 normalize_code 四种写法归一
  B2 is_stock_code：个股真 / 指数假（SH.000001 / SZ.399001 / 880003.SH）
  B3 非法代码 → ""
C 契约（不抛异常；可用时才验真数据）
  C1 available() 返回 bool（客户端不在也不能抛）
  C2 不可用：daily_bars/stock_list/sectors 返回 None/[] 不抛
  C3 可用：daily_bars 列契约齐全、date=YYYY-MM-DD、close>0、volume>1000（是股不是手）
  C4 可用：amount/volume 均价与 close 同量级（0.3~3 倍）——单位错会立刻暴露
  C5 ★反证：坏代码（SH.000001）单独请求不抛、且不产生个股行
D 接线（源码里真有调用，不是死代码）
  D1 incremental_daily_astock：有 _tq_fill 调用 + --no-tq-fallback + source='tdxquant'
  D2 update_tdx_postclose：有 _tq_fallback_rows 调用 + 逐行 source
  D3 fetch_stock_basic：有 --source tdxquant 与 _from_tdxquant
  D4 tools/bench_tdxquant.py 存在（速度/齐全度可复跑）
E 注册表（仓外，存在则查）
  E1 sources.yaml 含 tdxquant
  E2 dshquant_map.yaml 含 tdxquant

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_tdxquant_source.py
"""
import json
import os
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def _read(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return ""


import yaml  # noqa: E402

from data import tdxquant_source as tq  # noqa: E402

print("== TdxQuant 接入守卫 ==")

print("-- A 配置与逃生阀 --")
_p = yaml.safe_load(_read(BASE / "config" / "params.yaml")) or {}
_blk = ((_p.get("data") or {}).get("tdxquant") or {})
check("A1 params.yaml 有 data.tdxquant 且 market=5",
      bool(_blk) and str(_blk.get("market")) == "5", _blk.get("market"))
_pe = yaml.safe_load(_read(BASE / "config" / "params.yaml.example")) or {}
_blke = ((_pe.get("data") or {}).get("tdxquant") or {})
check("A2 params.yaml.example 同样有 tdxquant 块（开源模板）", bool(_blke),
      sorted(_blke)[:5] if _blke else "缺失")
_cfg = tq.config()
check("A3 config() 默认合理（market=5 / ttl≥60 / dir 非空）",
      _cfg["market"] == "5" and _cfg["probe_ttl"] >= 60 and bool(_cfg["tqcenter_dir"]),
      {k: _cfg[k] for k in ("market", "probe_ttl", "tqcenter_dir")})
_old = os.environ.get("TDXQUANT_DISABLED")
os.environ["TDXQUANT_DISABLED"] = "1"
check("A4 TDXQUANT_DISABLED=1 ⇒ enabled=False（全局逃生阀）",
      tq.config()["enabled"] is False)
if _old is None:
    os.environ.pop("TDXQUANT_DISABLED", None)
else:
    os.environ["TDXQUANT_DISABLED"] = _old

print("-- B 代码归一 / 个股过滤 --")
_b1 = [tq.normalize_code(x) for x in ("600519", "600519.SH", "sh600519", "SH.000001")]
check("B1 normalize_code 四种写法", _b1 == ["600519.SH", "600519.SH", "600519.SH", "000001.SH"], _b1)
check("B2 is_stock_code：个股真 / 指数假",
      tq.is_stock_code("600519.SH") and tq.is_stock_code("920000.BJ")
      and not tq.is_stock_code("SH.000001") and not tq.is_stock_code("SZ.399001")
      and not tq.is_stock_code("880003.SH"))
check("B3 非法代码 → ''", tq.normalize_code("abc") == "" and tq.normalize_code("") == "")

print("-- C 契约（不抛异常优先） --")
_ok = False
try:
    _ok = bool(tq.available())
    _no_raise = True
except Exception as e:                                # noqa: BLE001
    _no_raise = False
    _ok = False
    print("      available 异常:", type(e).__name__, str(e)[:120])
check("C1 available() 返回 bool（客户端不在也不能抛）", _no_raise)
if not _ok:
    _df = tq.daily_bars(["600519.SH"], 1)
    _sl = tq.stock_list()
    _sec = tq.sectors()
    check("C2 不可用：daily_bars/stock_list/sectors 返回 None/[] 且不抛",
          _df is None and isinstance(_sl, list) and isinstance(_sec, list),
          (type(_df).__name__, len(_sl), len(_sec)))
else:
    _df = tq.daily_bars(["600519.SH", "000001.SZ"], 2)
    _cols_ok = (_df is not None and set(tq.DAILY_COLUMNS).issubset(_df.columns))
    check("C3 可用：daily_bars 列契约 + date 格式 + close>0 + volume>1000（股）",
          bool(_cols_ok) and bool(_df["date"].map(lambda x: bool(re.match(r"^\d{4}-\d{2}-\d{2}$", str(x)))).all())
          and bool((_df["close"] > 0).all()) and bool((_df["volume"] > 1000).all()),
          None if _df is None else _df.head(2).to_dict("records"))
    if _df is not None and len(_df):
        _r = _df.iloc[0]
        _ratio = float(_r["amount"]) / max(1.0, float(_r["volume"]) * float(_r["close"]))
        check("C4 amount/volume 均价与 close 同量级（单位错会暴露）", 0.3 < _ratio < 3.0, round(_ratio, 3))
    else:
        check("C4 amount/volume 均价与 close 同量级（单位错会暴露）", False, "无数据")
    _bad = tq.daily_bars(["SH.000001"], 1)
    check("C5 ★反证：坏代码单独请求不抛且不产个股行",
          _bad is None or (len(_bad) > 0 and set(_bad["code"]) <= {"000001.SH"}))

print("-- D 接线（防死代码） --")
_inc = _read(BASE / "data" / "incremental_daily_astock.py")
check("D1 incremental 接了备用源（_tq_fill + --no-tq-fallback + TQ_SOURCE）",
      "_tq_fill(" in _inc and "--no-tq-fallback" in _inc and 'TQ_SOURCE = "tdxquant"' in _inc)
_pc = _read(BASE / "data" / "update_tdx_postclose.py")
check("D2 postclose 接了备用源（_tq_fallback_rows + 逐行 source）",
      "_tq_fallback_rows(" in _pc and 'r.get("source") or SOURCE' in _pc)
_sb = _read(BASE / "data" / "fetch_stock_basic.py")
check("D3 fetch_stock_basic 接了 TQ（--source tdxquant + _from_tdxquant）",
      "--source" in _sb and "_from_tdxquant" in _sb and '"tdxquant"' in _sb)
check("D4 bench 工具存在（速度/齐全度可复跑）",
      (BASE / "tools" / "bench_tdxquant.py").exists())

print("-- E 注册表（仓外） --")
_reg_root = BASE.parent / "数据源软件" / "config"
_src = _read(_reg_root / "sources.yaml")
_map = _read(_reg_root / "dshquant_map.yaml")
check("E1 sources.yaml 含 tdxquant", "tdxquant" in _src.lower() if _src else False,
      "未找到注册表则跳过" if not _src else "")
check("E2 dshquant_map.yaml 含 tdxquant", "tdxquant" in _map.lower() if _map else False,
      "未找到注册表则跳过" if not _map else "")

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
for f in FAILS:
    print("   XX " + f)
sys.exit(1 if FAILS else 0)
