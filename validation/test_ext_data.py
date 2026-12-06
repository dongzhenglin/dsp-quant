# -*- coding: utf-8 -*-
r"""validation/test_ext_data.py — 外部备用数据源守卫（R791）"""
from __future__ import annotations
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
PASS, FAIL = [], []


def check(name, fn):
    try:
        fn(); PASS.append(name); print("PASS ", name)
    except Exception as e:  # noqa: BLE001
        FAIL.append((name, e)); print("FAIL ", name, type(e).__name__, e)


import data.ext_data as X  # noqa: E402
import data.datafeed as DF  # noqa: E402


def t1():
    r = X.quote_tx(["600519", "000001"])
    assert r["rows"] == 2, r["rows"]
    q = r["quotes"][0]
    assert q["code"] == "600519" and q["price"] > 0


def t2():
    r = X.quote_sina(["600519", "000001"])
    assert r["rows"] == 2, r["rows"]
    assert r["quotes"][0]["price"] > 0


def t3():
    r = X.bars_tx("600519", 20)
    assert r["rows"] >= 10
    assert len(r["dates"]) == len(r["close"]) == r["rows"]


def t4():
    r = DF.fetch("quote", codes=["600519"], only=["tx_quote"])
    assert r["ok"] and r["source"] == "tx_quote"
    r2 = DF.fetch("bars", code="600519", days=15, only=["tx_bars"])
    assert r2["ok"] and r2["source"] == "tx_bars"


def t5():
    """★R798：920xxx 北交所必须先判（旧实现 9→sh ⇒ 请求 sh920045，腾讯无此标的）。"""
    assert X._code_full("920045") == "bj920045"
    assert X._code_full("830799") == "bj830799"
    assert X._code_full("600519") == "sh600519"
    assert X._code_full("000001") == "sz000001"
    from data import code_norm as CN
    for c in ("920045", "600519", "000001"):
        assert X._code_full(c) == CN.exchange(c).lower() + c


def t6():
    """★R798：5xx（实测 tx_bars 偶发 501）必须退避重试一次，第二次成功即返回。"""
    import urllib.error as E
    import urllib.request as U
    calls = {"n": 0}
    payload = b'{"code":0,"data":{"sh600519":{"qfqday":[["2026-12-04","1","2","3","0.5","100"]]}}}'

    class _R:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return payload

    orig = U.urlopen

    def fake(req, timeout=10):
        calls["n"] += 1
        if calls["n"] == 1:
            raise E.HTTPError(req.full_url, 501, "Not Implemented", {}, None)
        return _R()

    U.urlopen = fake
    try:
        r = X.bars_tx("600519", 5)
    finally:
        U.urlopen = orig
    assert calls["n"] == 2, calls
    assert r["rows"] == 1 and r["close"] == [2.0], r


def t7():
    """★R798：4xx 不重试（请求/鉴权问题重试只会放大等待）。"""
    import urllib.error as E
    import urllib.request as U
    calls = {"n": 0}
    orig = U.urlopen

    def fake(req, timeout=10):
        calls["n"] += 1
        raise E.HTTPError(req.full_url, 404, "Not Found", {}, None)

    U.urlopen = fake
    try:
        try:
            X.bars_tx("600519", 5)
        except E.HTTPError:
            pass
        else:
            raise AssertionError("404 必须抛出")
    finally:
        U.urlopen = orig
    assert calls["n"] == 1, calls


def main() -> int:
    for n, fn in (("T1 腾讯快照", t1), ("T2 新浪快照", t2), ("T3 腾讯日线", t3),
                  ("T4 备用源接入", t4), ("T5 920→bj", t5),
                  ("T6 5xx 重试一次", t6), ("T7 4xx 不重试", t7)):
        check(n, fn)
    print(f"\\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
