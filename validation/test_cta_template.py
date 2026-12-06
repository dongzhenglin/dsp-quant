# -*- coding: utf-8 -*-
r"""validation/test_cta_template.py — ★2026-11-28 P1-1：CtaTemplate（参数/变量持久化 + target_pos）

断言
----
  A1 `parameters`/`variables`：get_parameters 只含参数；variables 自动含 inited/trading/pos
  A2 target_pos：0→100 买 100；100→40 卖 60；40→0 卖 40（差分下单）
  A3 save_vars/load_vars：entry/peak 重启后恢复（临时路径）
  A4 on_start/on_stop 切换 trading；on_trade 更新 pos
  B1 接线：模板存在且能挂 engine（PaperGateway 的 send_order 契约）；本组已登记 README

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_cta_template.py
"""
import io
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== 2026-11-28 CtaTemplate 组 ==")
from strategy.template import CtaTemplate                       # noqa: E402


class Simple(CtaTemplate):
    parameters = ["fast"]
    variables = ["entry", "peak"]
    code = "600519.SH"


class Engine:
    def __init__(self, tpl):
        self.tpl = tpl
        self.reqs = []

    def send_order(self, req):
        self.reqs.append(dict(req))
        oid = "OD%d" % len(self.reqs)
        self.tpl.on_trade({"side": req["side"], "qty": req["qty"]})
        return oid


tpl = Simple()
eng = Engine(tpl)
tpl.engine = eng
tpl.fast = 10
tpl.entry = 9.9
tpl.peak = 10.5

check("A1 参数/变量分离且 variables 含 inited/trading/pos",
      tpl.get_parameters() == {"fast": 10}
      and all(k in tpl.get_variables() for k in ("inited", "trading", "pos", "entry", "peak")),
      tpl.get_variables())

r1 = tpl.target_pos(100, 10.0)
r2 = tpl.target_pos(40, 10.2)
r3 = tpl.target_pos(0, 10.1)
check("A2 target_pos 差分下单",
      [q["side"] for q in eng.reqs] == ["buy", "sell", "sell"]
      and [q["qty"] for q in eng.reqs] == [100.0, 60.0, 40.0]
      and abs(tpl.pos) < 1e-9,
      {"reqs": eng.reqs, "pos": tpl.pos})

tmp = Path(tempfile.mkdtemp(prefix="cta_")) / "vars.json"
tpl.save_vars(tmp)
tpl2 = Simple()
tpl2.load_vars(tmp)
check("A3 变量持久化 roundtrip",
      tpl2.entry == 9.9 and tpl2.peak == 10.5, tpl2.get_variables())

tpl.on_start(); tr = tpl.trading
tpl.on_stop(); tf = tpl.trading
check("A4 on_start/on_stop 切换 trading", tr is True and tf is False)

rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("B1 模板存在且已登记 README", "test_cta_template.py" in rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)
