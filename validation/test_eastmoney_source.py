# -*- coding: utf-8 -*-
r"""validation/test_eastmoney_source.py — ★2026-12-01：东方财富端点接入守卫

为什么需要
----------
东财这批端点最容易的三个坑（本机都踩过）：
  · **必须强制 IPv4**：IPv6 边缘黑洞 → 所有请求 RemoteDisconnected，被误判成"IP 被封"；
  · **secid 拼接**：沪=1.、深/北=0.，写错会静默取到别的票或空；
  · **JSONP 解析**：`cb=` 回调包裹的响应不能直接 json.loads；
再加"接了线但没调用""不可用就抛异常"两类常见假绿。

断言
----
A 配置：params.yaml / .example 均有 data.eastmoney；config() 默认合理；EASTMONEY_DISABLED 生效
B secid：600519→1.600519 / 000001→0.000001 / 920000→0.000920000 / sh600519→1.600519
C IPv4：force_ipv4(True) 后 getaddrinfo 只回 AF_INET；force_ipv4(False) 可恢复
D JSONP：纯 JSON / `cb({...})` 都能解析；垃圾文本 → None
E 契约：quotes/kline/fflow/report 在端点不可用时返回 None/空且**不抛**
F 活体（仅当 kline 可用）：kline(600519, 60) 行数=60、dktotal>1000；report 解禁 >0 行
G 接线：incremental 有 _em_fill + --no-em-fallback + EM_SOURCE；backfill --from eastmoney；bench 存在

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_eastmoney_source.py
"""
import json
import os
import socket
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS, SKIPS = [], [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def skip(name, why):
    SKIPS.append(name)
    print("  --  " + name + "（SKIP: " + str(why) + "）")


def _read(p):
    try:
        return Path(p).read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return ""


import yaml  # noqa: E402

from data import eastmoney_source as em  # noqa: E402

print("== 东方财富端点接入守卫 ==")

print("-- A 配置 --")
_p = yaml.safe_load(_read(BASE / "config" / "params.yaml")) or {}
_blk = ((_p.get("data") or {}).get("eastmoney") or {})
_pe = yaml.safe_load(_read(BASE / "config" / "params.yaml.example")) or {}
_blke = ((_pe.get("data") or {}).get("eastmoney") or {})
check("A1 params.yaml/.example 均有 data.eastmoney", bool(_blk) and bool(_blke), _blk)
_cfg = em.config()
check("A2 config() 默认合理（batch≥100 / timeout≥3 / force_ipv4）",
      _cfg["batch"] >= 100 and _cfg["timeout"] >= 3 and _cfg["force_ipv4"] is True, _cfg)
_old = os.environ.get("EASTMONEY_DISABLED")
os.environ["EASTMONEY_DISABLED"] = "1"
check("A3 EASTMONEY_DISABLED=1 ⇒ enabled=False", em.config()["enabled"] is False)
if _old is None:
    os.environ.pop("EASTMONEY_DISABLED", None)
else:
    os.environ["EASTMONEY_DISABLED"] = _old

print("-- B secid --")
_r = [em.secid(x) for x in ("600519.SH", "000001.SZ", "920000.BJ", "sh600519", "430047.BJ")]
check("B1 secid 映射（沪 1. / 深北 0.）",
      _r == ["1.600519", "0.000001", "0.920000", "1.600519", "0.430047"], _r)
check("B2 is_stock_code 排除指数",
      em.is_stock_code("600519.SH") and not em.is_stock_code("SH.000001")
      and not em.is_stock_code("SZ.399001"))

print("-- C IPv4 强制 --")
from data import net_ipv4 as _n4  # noqa: E402
em.force_ipv4(True)
_infos = socket.getaddrinfo("push2his.eastmoney.com", 443)
check("C1 force_ipv4 后只回 IPv4（AF_INET）",
      bool(_infos) and all(i[0] == socket.AF_INET for i in _infos), len(_infos))
em.force_ipv4(False)
check("C2 force_ipv4(False) 可恢复（回到系统原始解析）",
      _n4.is_installed() is False and socket.getaddrinfo is _n4._RAW)
em.force_ipv4(True)                       # 保护现场
check("C3 守卫结束保持安装（不污染后续用例）", _n4.is_installed() is True)

print("-- D JSONP --")
check("D1 纯 JSON 解析", em._jsonp('{"a":1}') == {"a": 1})
check("D2 JSONP 解析", em._jsonp('cb({"a":2});') == {"a": 2})
check("D3 垃圾文本 → None", em._jsonp("<html>") is None)

print("-- E 契约（不抛异常） --")
_ok = True
try:
    em.quotes(["600519.SH"])
    em.kline("600519.SH", 1)
    em.fflow("600519.SH", 1)
    em.report("RPT_LIFT_STAGE", page_size=1, max_pages=1)
except Exception as e:                                # noqa: BLE001
    _ok = False
    print("      异常:", type(e).__name__, str(e)[:120])
check("E1 四个公开函数不抛异常", _ok)

print("-- F 活体（端点可用时才验；不可用记 SKIP 不判红） --")
k = em.kline("600519.SH", 60)
if k is None:
    k = em.kline("600519.SH", 60)          # 东财有突发限流，重试一次
if k is None:
    skip("F1 kline(600519,60)", "端点当前被限流（东财长冷却；不影响契约/接线断言）")
    skip("F2 kline 数值合法", "同上")
    rep = em.report("RPT_LIFT_STAGE", page_size=10, max_pages=1)
    check("F3 datacenter 解禁报表 >0 行",
          bool(rep and rep.get("rows")), None if not rep else len(rep["rows"]))
else:
    check("F1 kline(600519,60) 行数=60 且 dktotal>1000",
          len(k) == 60 and (k.attrs.get("dktotal") or 0) > 1000,
          (len(k), k.attrs.get("dktotal")))
    r = k.iloc[-1]
    check("F2 kline 数值合法（close>0 / high≥low / date 8 位）",
          float(r["close"]) > 0 and float(r["high"]) >= float(r["low"])
          and len(str(r["date"])) == 10, dict(r))
    rep = em.report("RPT_LIFT_STAGE", page_size=10, max_pages=1)
    check("F3 datacenter 解禁报表 >0 行", bool(rep and rep.get("rows")),
          None if not rep else len(rep["rows"]))

print("-- G 接线 --")
_inc = _read(BASE / "data" / "incremental_daily_astock.py")
check("G1 incremental 接了东财第三级兜底",
      "_em_fill(" in _inc and "--no-em-fallback" in _inc and 'EM_SOURCE = "eastmoney"' in _inc)
_bk = _read(BASE / "data" / "backfill_none_bars.py")
check("G2 backfill 支持 --from eastmoney（fetch_eastmoney + 写库）",
      "fetch_eastmoney(" in _bk and '"eastmoney"' in _bk and "东财写库" in _bk)
check("G3 bench 工具存在", (BASE / "tools" / "bench_eastmoney.py").exists())

print()
print("=" * 64)
print("PASS %d / FAIL %d / SKIP %d" % (len(PASSES), len(FAILS), len(SKIPS)))
for f in FAILS:
    print("   XX " + f)
sys.exit(1 if FAILS else 0)
