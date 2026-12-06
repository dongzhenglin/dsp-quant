# -*- coding: utf-8 -*-
r"""validation/test_tdx_bridge.py — ★2026-12-05 R731：DSH × 通达信桥接守卫

为什么需要
----------
桥接模块 data/tdx_bridge.py 会**写用户的真实文件**（板块、自选股、外部数据）并**能下真单**。
这类模块最容易出三类事故：
  1) 写坏文件（GBK 编码错、CRLF 错、把 cfg 截断）→ 通达信里板块全没了；
  2) 写入没备份/没回读校验 → 出了事无法回滚、也无法证明写成功；
  3) 交易护栏形同虚设（开关没读、ticket 能复用、金额不校验）→ 直接下错单。

断言清单
--------
A 代码归一（纯函数，离线）
  A1 norm_code 四种写法归一到 6 位
  A2 market_of：6/9→沪(1)、8/4/92→京(2)、0/3→深(0)
  A3 tq_code 生成 600300.SH / 000001.SZ / 830799.BJ
B 板块文件（临时目录，不碰真实安装）
  B1 create + add + remove + delete 全链路 ok、after 计数正确
  B2 中文板块名按 GBK 写入、回读一致（真实通达信要求 GBK）
  B3 每次写入都产生备份目录且含 _manifest.json
  B4 回读校验字段 verified=True
C 自选股（临时目录）
  C1 add 后 count+1、remove 后复原
  C2 原顺序保持不变（只追加/删除，不重排）
D 外部数据 signals（临时目录）
  D1 写入格式严格为 市场|代码|数据号|文字|数值，GBK 落盘
  D2 merge 按 (市场,代码,数据号) 去重；clear 后为空
E 交易护栏（临时 state/audit）
  E1 enabled=False → prepare 直接拒绝
  E2 超单笔上限 → 拒绝
  E3 ticket 合法 → 落盘；重复 commit 被拒（一次性）
  E4 过期 ticket → 拒绝
  E5 audit 里能查到 prepare/commit 记录
F CLI JSON 纯净（子进程）
  F1 `--json block-list` 的 stdout 能被 json.loads 解析（横幅必须走 stderr）
G 在线（客户端在跑才查）
  G1 status.ok 为 True
  G2 formula-list 数量 > 0

用法
  .venv\Scripts\python.exe -B -X utf8 validation\test_tdx_bridge.py
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
PY = str(BASE / ".venv" / "Scripts" / "python.exe")

PASS, FAIL = [], []


def check(name: str, fn) -> None:
    try:
        fn()
        PASS.append(name)
        print(f"PASS  {name}")
    except Exception as e:  # noqa: BLE001
        FAIL.append((name, e))
        print(f"FAIL  {name}: {type(e).__name__}: {e}")


import data.tdx_bridge as B  # noqa: E402


def _sandbox() -> Path:
    d = Path(tempfile.mkdtemp(prefix="dsh_tdx_bridge_"))
    (d / "T0002" / "blocknew").mkdir(parents=True, exist_ok=True)
    (d / "T0002" / "signals").mkdir(parents=True, exist_ok=True)
    B.BLOCKNEW = d / "T0002" / "blocknew"
    B.SIGNALS = d / "T0002" / "signals" / "extern_user.txt"
    B.BACKUP_ROOT = d / "T0002" / "blocknew" / "backups" / "dsh-quant"
    B.TRADE_STATE = d / "tickets.json"
    B.TRADE_AUDIT = d / "audit.jsonl"
    B.CFG = {"trade": {"enabled": True, "max_amount": 20000, "max_orders_per_day": 5,
                       "whitelist": [], "min_interval_sec": 0}}
    return d


def a1():
    for raw, want in (("600300", "600300"), ("sh600300", "600300"), ("000001.SZ", "000001"), (" 830799 ", "830799")):
        assert B.norm_code(raw) == want, (raw, B.norm_code(raw))
    try:
        B.norm_code("abc")
        raise AssertionError("非法代码应当抛错")
    except ValueError:
        pass


def a2():
    assert B.market_of("600300") == 1
    assert B.market_of("900901") == 1
    assert B.market_of("000001") == 0
    assert B.market_of("300750") == 0
    assert B.market_of("830799") == 2
    assert B.market_of("430047") == 2
    assert B.market_of("920002") == 2


def a3():
    assert B.tq_code("600300") == "600300.SH"
    assert B.tq_code("000001") == "000001.SZ"
    assert B.tq_code("830799") == "830799.BJ"


def b1():
    _sandbox()
    B.block_write("桥接测试", "create", ["600300", "000001"])
    lst = B.block_list()
    blk = next(b for b in lst["blocks"] if b["name"] == "桥接测试")
    assert blk["count"] == 2, blk
    r = B.block_write("桥接测试", "add", ["000612"])
    assert r["after"] == 3, r
    r = B.block_write("桥接测试", "remove", ["600300"])
    assert r["after"] == 2, r
    r = B.block_write("桥接测试", "delete", [])
    assert r["ok"] and r["removed"]["name"] == "桥接测试"
    assert not any(b["name"] == "桥接测试" for b in B.block_list()["blocks"])


def b2():
    _sandbox()
    B.block_write("中文板块名", "create", ["600300"])
    cfg = (B.BLOCKNEW / "blocknew.cfg").read_bytes()
    raw = cfg[:50].split(b"\x00")[0].decode("gbk")
    assert raw == "中文板块名", raw
    names = [b["name"] for b in B.block_list()["blocks"]]
    assert "中文板块名" in names, names


def b3():
    d = _sandbox()
    r = B.block_write("备份测试", "create", ["600300"])
    bdir = Path(r["backup"])
    assert bdir.is_dir() and (bdir / "_manifest.json").exists(), r["backup"]
    assert (B.BLOCKNEW / "blocknew.cfg").exists()


def b4():
    _sandbox()
    r = B.block_write("校验测试", "create", ["600300", "000001"])
    assert r["verified"] is True and r["ok"] is True
    blk = B.BLOCKNEW / f"{r['block']['filename']}.blk"
    assert blk.read_bytes().decode("ascii").startswith("1600300"), blk.read_bytes()


def c1():
    _sandbox()
    (B.BLOCKNEW / "zxg.blk").write_bytes(b"1999999\r\n")
    B.watchlist("add", ["600300"])
    assert B.watchlist("list")["count"] == 2
    B.watchlist("remove", ["600300"])
    assert B.watchlist("list")["count"] == 1


def c2():
    _sandbox()
    (B.BLOCKNEW / "zxg.blk").write_bytes(b"1999999\r\n0000001\r\n")
    B.watchlist("add", ["600519"])
    codes = [x["code"] for x in B.watchlist("list")["codes"]]
    assert codes == ["999999", "000001", "600519"], codes


def d1():
    _sandbox()
    r = B.signals("write", [{"code": "600300", "text": "事件", "value": 0.87}], mode="replace")
    raw = B.SIGNALS.read_bytes()
    assert raw.decode("gbk").strip() == "1|600300|1|事件|0.87", raw.decode("gbk")
    assert r["verified"] is True


def d2():
    _sandbox()
    B.signals("write", [{"code": "600300", "text": "A", "value": 1.0}])
    B.signals("write", [{"code": "600300", "text": "B", "value": 2.0}])
    rows = B.signals("list")["rows"]
    assert len(rows) == 1 and rows[0]["text"] == "B", rows
    B.signals("clear", allow_empty=True)
    assert B.signals("list")["count"] == 0


def e1():
    _sandbox()
    B.CFG = {"trade": {"enabled": False}}
    try:
        B.trade_prepare("600300", "buy", 100, 2.5)
        raise AssertionError("开关关闭时应拒绝")
    except ValueError as e:
        assert "开关未开" in str(e), e


def e2():
    _sandbox()
    try:
        B.trade_prepare("600300", "buy", 100000, 2.5)
        raise AssertionError("超限应拒绝")
    except ValueError as e:
        assert "超过上限" in str(e), e


def e3():
    _sandbox()
    r = B.trade_prepare("600300", "buy", 100, 2.5)
    assert r["ok"] and r["ticket"] and r["expiresInSec"] == 180
    state = json.loads(B.TRADE_STATE.read_text(encoding="utf-8"))
    assert r["ticket"] in state
    # 伪造 commit 的前半段：把票据标成已用过，模拟重复提交
    ent = state[r["ticket"]]
    ent["used"] = True
    B.TRADE_STATE.write_text(json.dumps(state), encoding="utf-8")
    try:
        B.trade_commit(r["ticket"])
        raise AssertionError("重复 commit 应拒绝")
    except ValueError as e:
        assert "已使用" in str(e), e


def e4():
    _sandbox()
    r = B.trade_prepare("600300", "buy", 100, 2.5)
    state = json.loads(B.TRADE_STATE.read_text(encoding="utf-8"))
    state[r["ticket"]]["expiresAt"] = time.time() - 1
    B.TRADE_STATE.write_text(json.dumps(state), encoding="utf-8")
    try:
        B.trade_commit(r["ticket"])
        raise AssertionError("过期 ticket 应拒绝")
    except ValueError as e:
        assert "过期" in str(e), e


def e5():
    _sandbox()
    B.trade_prepare("600300", "buy", 100, 2.5)
    lines = B.TRADE_AUDIT.read_text(encoding="utf-8").strip().splitlines()
    assert lines and json.loads(lines[-1])["action"] == "prepare"


def f1():
    _sandbox()
    p = subprocess.run([PY, "-X", "utf8", str(BASE / "data" / "tdx_bridge.py"), "--json", "block-list"],
                       cwd=str(BASE), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    obj = json.loads((p.stdout or "").strip())
    assert obj.get("ok") is True and "blocks" in obj, obj


def g1():
    st = B.tq_status()
    if not st.get("ok"):
        raise RuntimeError(f"客户端/TQ 不可用（跳过式失败）：{st.get('tq')}")
    assert st["formulas"]["indicator"] > 100, st


def g2():
    items = B.tq_formula_list(1)["items"]
    assert len(items) > 10, len(items)


def main() -> int:
    for name, fn in (("A1 norm_code", a1), ("A2 market_of", a2), ("A3 tq_code", a3),
                     ("B1 板块 CRUD", b1), ("B2 GBK 板块名", b2), ("B3 备份", b3), ("B4 回读校验", b4),
                     ("C1 自选股增删", c1), ("C2 自选股保序", c2),
                     ("D1 signals 格式", d1), ("D2 signals 合并/清空", d2),
                     ("E1 交易开关", e1), ("E2 单笔上限", e2), ("E3 ticket 一次性", e3),
                     ("E4 ticket 过期", e4), ("E5 审计", e5),
                     ("F1 CLI JSON 纯净", f1),
                     ("G1 TQ 在线", g1), ("G2 公式清单", g2)):
        check(name, fn)
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    if FAIL:
        for n, e in FAIL:
            print(f"  - {n}: {type(e).__name__}: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
