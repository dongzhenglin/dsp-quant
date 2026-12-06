# -*- coding: utf-8 -*-
r"""validation/test_model_strategy.py — ★2026-11-28 P1-1：模型打分策略（topN / 差量下单）

断言
----
  A1 `select`：按分数降序 + min_score 过滤 + topn 截断
  A2 `target_weights`：等权
  A3 `rebalance_orders`：未持有的目标买入 1 手，持有的非目标全部卖出；已持有的目标不动
  A4 继承 CtaTemplate：parameters/variables 可读，变量持久化 roundtrip
  B1 本组已登记 README

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_model_strategy.py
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


print("== 2026-11-28 模型策略组 ==")
from strategy.model_strategy import ModelStrategy                # noqa: E402

s = ModelStrategy(name="ms", topn=2, min_score=0.0)
pick = s.select({"A": 0.9, "B": 0.5, "C": 0.2, "D": -1.0})
check("A1 select 降序/过滤/截断", pick == ["A", "B"], pick)
check("A2 等权", s.target_weights({"A": 1, "B": 2}) == {"A": 0.5, "B": 0.5})

orders = s.rebalance_orders({"A": 0.9, "C": 0.4}, positions={"A": 100, "B": 300},
                            prices={"A": 10, "B": 20, "C": 30}, date="2026-11-28")
buys = [o for o in orders if o["side"] == "buy"]
sells = [o for o in orders if o["side"] == "sell"]
check("A3 差量下单：买 C / 卖 B / 不碰 A",
      len(buys) == 1 and buys[0]["code"] == "C" and buys[0]["qty"] == 100
      and len(sells) == 1 and sells[0]["code"] == "B" and sells[0]["qty"] == 300,
      orders)

tmp = Path(tempfile.mkdtemp(prefix="ms_")) / "v.json"
s.save_vars(tmp)
s2 = ModelStrategy(name="ms", topn=2, min_score=0.0)
s2.load_vars(tmp)
check("A4 CtaTemplate 参数/变量 + 持久化",
      s.get_parameters()["topn"] == 2 and s2.n_rebalance == 1 and s2.last_date == "2026-11-28",
      s2.get_variables())

bt = io.open(BASE / "backtest" / "bt_runner.py", encoding="utf-8").read()
rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("B1 已登记 + bt_runner 支持 model_scores 接线",
      "test_model_strategy.py" in rm and "model_scores=None" in bt and "_ms = pd.DataFrame(model_scores)" in bt)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
sys.exit(0 if not FAILS else 1)
