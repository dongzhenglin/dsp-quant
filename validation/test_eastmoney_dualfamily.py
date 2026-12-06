# -*- coding: utf-8 -*-
r"""test_eastmoney_dualfamily.py — 守卫"东财双栈自动回退"（2026-12-06 新增）。

背景：本机实测 IPv4 被挡（A 记录直连非 200）、IPv6 通（AAAA 返回 200），
但代码历史注释写着"绕开东财 IPv6 黑洞"、硬编码只走 IPv4 —— 于是"东财不可用"。
真实原因是**协议族选错**，不是上游封禁。

本守卫不联网：把 `_V4HTTPSConnection` 打桩成"抛断连异常"、`_V6` 打桩成"返回合法 JSON"，
验证三件事：
  H1 IPv4 失败后自动切到 IPv6，且**不会**给该主机打 300s 短路标记；
  H2 切换后 `_FAMILY[host] == 6`，后续调用直接走 IPv6（不再先失败一次）；
  H3 两族都失败时才记短路（不会无限重试）。
"""
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from data import eastmoney_source as em  # noqa: E402

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    if ok:
        PASSES.append(name)
        print("  OK  %s %s" % (name, "" if detail == "" else " -- %s" % (detail,)))
    else:
        FAILS.append(name)
        print("  XX  %s %s" % (name, "" if detail == "" else " -- %s" % (detail,)))


HOST = "push2his.eastmoney.com"
PAYLOAD = '{"rc":0,"data":{"code":"600519","klines":["2026-12-04,1489.88,1513.0"]}}'


class _Resp:
    status = 200

    def read(self):
        return PAYLOAD.encode()

    def close(self):
        pass


class _OkConn:
    """模拟 IPv6 连接：请求成功。"""
    def __init__(self, *a, **k):
        self.host = a[0] if a else HOST

    def request(self, *a, **k):
        pass

    def getresponse(self):
        return _Resp()

    def close(self):
        pass


class _FailConn:
    """模拟 IPv4 连接：TLS 阶段断连（本机真实症状）。"""
    def __init__(self, *a, **k):
        raise ConnectionResetError("Remote end closed connection without response")

    def close(self):
        pass


def main() -> int:
    print("== 东财双栈回退 ==")
    old_v4, old_v6 = em._V4HTTPSConnection, em._V6HTTPSConnection
    old_family, old_down = dict(em._FAMILY), dict(em._HOST_DOWN)
    old_cfg_min = em.config().get("min_interval")
    try:
        em._V4HTTPSConnection = _FailConn
        em._V6HTTPSConnection = _OkConn
        em._FAMILY.clear()
        em._HOST_DOWN.clear()

        url = "https://" + HOST + "/api/qt/stock/kline/get?secid=1.600519&lmt=2"
        js = em._get(url, retries=2)

        check("H1 自动切族后取到数据", isinstance(js, dict) and "data" in js,
              type(js).__name__)
        check("H2 主机记忆为 IPv6", em._FAMILY.get(HOST) == 6, em._FAMILY.get(HOST))
        check("H3 切族时未打短路标记", HOST not in em.blocked_hosts(),
              em.blocked_hosts())

        # 两族都失败 → 才记短路
        em._FAMILY.clear()
        em._HOST_DOWN.clear()
        em._V6HTTPSConnection = _FailConn
        em._V4HTTPSConnection = _FailConn
        js2 = em._get(url, retries=2)
        check("H4 两族都断时返回 None 且记短路",
              js2 is None and HOST in em.blocked_hosts(), em.blocked_hosts())
    finally:
        em._V4HTTPSConnection, em._V6HTTPSConnection = old_v4, old_v6
        em._FAMILY.clear()
        em._FAMILY.update(old_family)
        em._HOST_DOWN.clear()
        em._HOST_DOWN.update(old_down)

    print()
    print("=" * 60)
    print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
    for f in FAILS:
        print("   XX " + f)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
