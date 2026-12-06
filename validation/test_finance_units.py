# -*- coding: utf-8 -*-
r"""validation/test_finance_units.py — ★R672：财务金额**单位归一**的判据（`finance_calc.to_yi`）

为什么有这一组（R671/R672 实测，2026-11-27）
------------------------------------------
`finance_report` 的金额列单位是**亿元**，而 `parse_num` 会把 `"3.17亿"` / `"990.64万"`
这类**带后缀的字符串**统一换成**元**。旧实现在 `fetcher_finance.parse_finance` 里用
`v/1e8 if abs(v) > 1e7 else v` 判「是不是元」—— 这把 `[1e4, 1e7)` 的**元**当成了"亿"：

  原始值 `"990.64万"` ⇒ 9,906,400 元 ⇒ 未除 1e8 ⇒ **入库成 9,906,400 亿**（错 1e8 倍）

实测后果：`finance_report` 有 **122,986 行**量纲级脏值（含 `net_profit` 50,041 行），
`002776` 2026-06-30 营收、`000587` 净利、`688670` 累计营收（910,900 亿）全是这个 bug。
已修：`parse_amount()`（返回是否带单位）+ `to_yi()`（**带单位 ⇒ 一律 ÷1e8**，不看量级）。
存量用 `scripts/fix_finance_report_units.py --apply` 修（122,986 行）+ 单季列按定义重算（31,898 行）。

判据（★纯函数，与库状态无关）：
  A1 `to_yi` 对**带单位**的三种写法（亿/万/零）都必须 ÷1e8
  A2 ★反证：旧规则（`>1e7` 才除）在 `[1e4,1e7)` 区间会**错 1e8 倍**，新规则不会
  A3 裸数字：`< 1e4` 视为亿（保留）、`>= 1e4` 视为元（÷1e8）
  B1 `data/fetcher_finance.py` 已改用 `to_yi(*parse_amount(...))`（静态：不得再有 `abs(...) > 1e7` 归一）
  B2 活体：用真实字符串样例跑一遍 `parse_amount → to_yi`，结果必须是亿元量级

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_finance_units.py
"""
import io
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from data.finance_calc import parse_amount, to_yi, parse_num    # noqa: E402

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def old_rule(v):
    """旧实现：`v/1e8 if abs(v) > 1e7 else v`（保留在测试里做**反证**，不进生产路径）。"""
    return v / 1e8 if abs(v) > 1e7 else v


print("== R672 组：财务金额单位归一 ==")
print("-- A 纯函数（含反证）--")
check("A1 带单位的三种写法都必须 ÷1e8（亿 / 万 / 零）",
      abs(to_yi(*parse_amount("3.17亿")) - 3.17) < 1e-9
      and abs(to_yi(*parse_amount("990.64万")) - 0.099064) < 1e-9
      and abs(to_yi(*parse_amount("0万")) - 0.0) < 1e-9,
      "3.17亿→%.4f ｜ 990.64万→%.6f" % (to_yi(*parse_amount("3.17亿")), to_yi(*parse_amount("990.64万"))))
check("A2 ★反证：旧规则在 [1e4,1e7) 的「元」上会错 1e8 倍，新规则不会",
      abs(old_rule(9906400.0) - 0.099064) > 1e5            # 旧：9,906,400（错 1e8 倍）
      and abs(to_yi(9906400.0, True) - 0.099064) < 1e-9,   # 新：0.099064
      "旧=%g 新=%g" % (old_rule(9906400.0), to_yi(9906400.0, True)))
check("A3 裸数字：<1e4 视为亿（保留），>=1e4 视为元（÷1e8）",
      abs(to_yi(0.191884, False) - 0.191884) < 1e-9
      and abs(to_yi(9906400.0, False) - 0.099064) < 1e-9)

print("-- B 接线 + 活体 --")
_src = io.open(BASE / "data" / "fetcher_finance.py", encoding="utf-8-sig").read()
check("B1 fetcher 已改用 to_yi(*parse_amount())，且不再有 `abs(...) > 1e7` 的归一",
      "to_yi(*parse_amount(" in _src and "> 1e7 else" not in _src and "abs(net) > 1e7" not in _src,
      "接线=%s ｜ 旧启发式残留=%s"
      % ("to_yi(*parse_amount(" in _src, ("abs(net) > 1e7" in _src)))
_live = [("3.17亿", 3.17), ("990.64万", 0.099064), ("-2310.9万", -0.23109), ("1.5万亿", 15000.0)]
_bad = [(raw, to_yi(*parse_amount(raw)), exp) for raw, exp in _live
        if abs(to_yi(*parse_amount(raw)) - exp) > 1e-6]
check("B2 活体：真实字符串样例 → 亿元量级正确", not _bad, "%d/%d 通过｜不符=%s"
      % (len(_live) - len(_bad), len(_live), _bad if _bad else "无"))

# ★R676：**同一判据只能一份实现** —— `risk/stock_risk.to_ratio` 曾自带"|v|>1.5 就 /100"的分支，
#   与 `finance_units.as_ratio` 是两份代码（阈值各硬编码）⇒ 已改为委托；这里同时查**静态**与**行为**。
_sr = io.open(BASE / "risk" / "stock_risk.py", encoding="utf-8-sig").read()
_i = _sr.find("def to_ratio(")
_body = _sr[_i:_sr.find("\n\n\n", _i)] if _i >= 0 else ""
check("B3 ★判据唯一：risk/stock_risk.to_ratio 委托 finance_units.as_ratio（不得自带 /100 分支）",
      "return as_ratio(" in _body and "/ 100.0" not in _body and "/100.0" not in _body,
      "找到 def=%s ｜ 委托 as_ratio=%s ｜ 残留 /100.0=%s"
      % (_i >= 0, "return as_ratio(" in _body, ("/ 100.0" in _body or "/100.0" in _body)))
try:
    from risk.stock_risk import to_ratio as _sr_ratio          # noqa: PLC0415
    from data.finance_units import as_ratio as _fu_ratio       # noqa: PLC0415
    _grid = [None, 0, 0.4299, 1.4, 1.5, 1.5000001, 27.96, 42.99, 95.0, 1e9]
    _diff = [v for v in _grid if _sr_ratio(v) != _fu_ratio(v, sanity=None)]
    check("B4 行为等价：to_ratio(v) == as_ratio(v, sanity=None) 全网格", not _diff, "不一致：%s" % (_diff or "无"))
except Exception as e:                                          # noqa: BLE001
    check("B4 行为等价：to_ratio(v) == as_ratio(v, sanity=None) 全网格", False, "导入失败：%s" % type(e).__name__)

# ★R678：**读 `sq_net_yoy` 的消费者必须归一**（该列曾有 1e7 级脏值；阈值型消费者会把极值当"高增长"）。
#   白名单 = 写入方/工具/测试（它们不需要归一：写入方只做搬运，工具与测试就是判据本身）。
_WRITERS = ("data/fetcher_finance.py", "data/fetch_finance_em.py", "data/fetch_quality.py",
            "data/fetch_quality_backup.py", "data/fetch_quality_tushare.py", "data/finance_units.py",
            "data/finance_calc.py", "data/data_contract.py", "data/load_tdx_gpcw.py",
            "data/backfill_finance_ts_em.py", "data/backfill_finance_ts_sina.py")
_NORM = ("as_yoy_ratio", "normalize_finance_frame", "normalize_frame", "as_ratio")
_unorm = []
for _p in sorted((BASE / "factors").glob("*.py")) + sorted((BASE / "data").glob("*.py")) \
        + sorted((BASE / "strategy").glob("*.py")) + sorted((BASE / "risk").glob("*.py")):
    _rel = _p.relative_to(BASE).as_posix()
    if _rel in _WRITERS or _rel.startswith(("validation/", "scripts/", "data/migration/")):
        continue
    _t = io.open(_p, encoding="utf-8-sig", errors="ignore").read()
    if "sq_net_yoy" in _t and not any(k in _t for k in _NORM):
        _unorm.append(_rel)
check("B5 ★读 sq_net_yoy 的消费者必须归一（as_yoy_ratio / normalize_frame）", not _unorm,
      "未归一：%s" % (_unorm if _unorm else "无"))

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
for f in FAILS:
    print("   XX " + f)
sys.exit(1 if FAILS else 0)
