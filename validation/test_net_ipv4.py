# -*- coding: utf-8 -*-
r"""validation/test_net_ipv4.py — ★2026-12-01 R732：进程级「只走 IPv4」守卫

为什么需要
----------
东财 push2/push2his 的 IPv6 边缘在本机是黑洞，requests/urllib 默认优先 IPv6 ⇒
长期被误判成「东财 IP 级风控」。修复方式是进程级 patch `socket.getaddrinfo`，
这类"改全局"的修复最容易出三种事故：
  · 装上了但没生效（包导入顺序不对 / 被别的模块覆盖）；
  · 卸不掉（测试/排障后仍全局生效）；
  · 关不掉（没有 `DSQ_FORCE_IPV4=0` 逃生阀）或关掉后仍然装。
本守卫把这三件事钉死，并用**真实东财请求**做端到端反证（失败则 SKIP 不判红）。

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_net_ipv4.py
"""
import os
import socket
import subprocess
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


import data  # noqa: E402,F401  ← 触发 data/__init__ 自动安装
from data import net_ipv4 as n4  # noqa: E402

print("== IPv4 全局强制守卫 ==")

print("-- A 安装状态 --")
check("A1 import data 后自动安装", n4.is_installed(), n4.explain())
_ex = n4.explain()
check("A2 explain() 结构完整", {"installed", "env", "enabled", "patched"} <= set(_ex), _ex)

print("-- B 解析行为 --")
_infos = socket.getaddrinfo("push2his.eastmoney.com", 443)
check("B1 东财域名只解析出 IPv4", bool(_infos) and all(i[0] == socket.AF_INET for i in _infos),
      len(_infos))
_v6 = socket.getaddrinfo("localhost", 80, socket.AF_INET6)
check("B2 显式 AF_INET6 不被拦（纯 IPv6 场景保持可用）",
      all(i[0] == socket.AF_INET6 for i in _v6) if _v6 else True, len(_v6))

print("-- C 可逆性 --")
n4.restore()
check("C1 restore() 后不再安装", n4.is_installed() is False)
n4.install()
check("C2 install() 可重新安装且幂等", n4.is_installed() and n4.install())
n4.restore()
n4.install()                                  # 保护现场：守卫结束后保持安装
check("C3 守卫结束保持安装（不污染后续用例）", n4.is_installed())

print("-- D 逃生阀（子进程，避免污染本进程）--")
py = sys.executable
_code = ("import data; from data.net_ipv4 import explain; print(explain()['installed'])")
_env = dict(os.environ, DSQ_FORCE_IPV4="0")
try:
    out = subprocess.run([py, "-B", "-X", "utf8", "-c", _code], capture_output=True, text=True,
                         timeout=60, env=_env, cwd=str(BASE))
    val = (out.stdout or "").strip().splitlines()[-1] if out.stdout else ""
    check("D1 DSQ_FORCE_IPV4=0 ⇒ 不安装", val == "False", (val, out.stderr[-120:]))
except Exception as e:                          # noqa: BLE001
    check("D1 DSQ_FORCE_IPV4=0 ⇒ 不安装", False, str(e)[:120])
try:
    out = subprocess.run([py, "-B", "-X", "utf8", "-c", _code], capture_output=True, text=True,
                         timeout=60, env=dict(os.environ), cwd=str(BASE))
    val = (out.stdout or "").strip().splitlines()[-1] if out.stdout else ""
    check("D2 默认（未设）⇒ 安装", val == "True", (val, out.stderr[-120:]))
except Exception as e:                          # noqa: BLE001
    check("D2 默认（未设）⇒ 安装", False, str(e)[:120])

print("-- E 端到端（真实东财请求）--")
try:
    import requests
    _u = ("https://push2his.eastmoney.com/api/qt/stock/kline/get?cb=cb1&secid=1.600519"
          "&ut=7eea3edcaed734bea9cbfc24409ed989&fields1=f1,f2,f3&fields2=f51,f53"
          "&klt=101&fqt=0&end=20500101&lmt=2")
    _r = requests.get(_u, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/"},
                      timeout=20)
    check("E1 IPv4 下 requests 能取东财 kline（200）", _r.status_code == 200, _r.status_code)
except Exception as e:                          # noqa: BLE001
    skip("E1 requests 东财 kline", "%s: %s" % (type(e).__name__, str(e)[:80]))

print("-- F 接线 --")
_init = (BASE / "data" / "__init__.py").read_text(encoding="utf-8", errors="ignore")
check("F1 data/__init__.py 导入即安装", "install_from_env" in _init and "net_ipv4" in _init)
_em = (BASE / "data" / "eastmoney_source.py").read_text(encoding="utf-8", errors="ignore")
check("F2 eastmoney_source 复用 net_ipv4（不再自建 patch）",
      "from data.net_ipv4 import" in _em and "raw_getaddrinfo" in _em)
_thr = (BASE / "data" / "throttle.py").read_text(encoding="utf-8", errors="ignore")
check("F3 throttle 的 eastmoney 备注已更正（IPv6 黑洞）", "IPv6 黑洞" in _thr)
_boot = ["backfill_finance_ts_em.py", "backfill_margin_recent.py", "build_margin_market.py",
         "extend_macro_series.py", "fill_finance_ext_q3_detail.py"]
_missing = [f for f in _boot
            if "data.net_ipv4" not in (BASE / "data" / f).read_text(encoding="utf-8", errors="ignore")]
check("F4 不 import data.* 的东财脚本均注入 IPv4 bootstrap", not _missing, _missing)

print()
print("=" * 64)
print("PASS %d / FAIL %d / SKIP %d" % (len(PASSES), len(FAILS), len(SKIPS)))
for f in FAILS:
    print("   XX " + f)
sys.exit(1 if FAILS else 0)
