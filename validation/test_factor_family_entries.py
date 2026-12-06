# -*- coding: utf-8 -*-
r"""validation/test_factor_family_entries.py — ★R720 组：因子池「无横截面计算入口」两族接线

为什么有这一组（2026-11-29 晚，业主截图「因子池评估满屏 跳过：无横截面计算入口」）
----------------------------------------------------------------------------
现场：`LWQuant-FactorLifecycle` 跑 581 个因子，从第 151 个开始**整片**打
`跳过：'无横截面计算入口: rs_xxx / fx_xxx'`（累计 420s 时才走到 130/581）。
根因不是数据坏，而是 `data/build_factor_lifecycle.py::_factor_frame` 的**分发链漏了两族**：
  · `rs_*`（散户情绪 20 个）：`factors/retail_sentiment_factors.py::compute(name, panel, sig)` 早已存在；
  · `fx_*`（因子工厂公式 188 个）：AlphaGPT 蒸馏产物**没有函数、只有 RPN 公式**，
    入口 = 工厂档案 `output/factor_factory/factory_run_*.json` 里的 `tokens`
    （名字就是 `fx_<sha1("|".join(tokens))[:8]>`，可由 `pipeline._slug` 反推）
    + `factory.features.build_features(panel)` + `vm.execute(tokens, 词表, 特征矩阵)`。
⇒ 两族合计 **208 个因子**永远拿不到 icir60/icir120（占池 36%）。

断言
----
  A1 静态接线：`_factor_frame` 里有 `rs_` / `fx_` 两个分支
  A2 公式对账：`_fx_token_index()` 能解析**全部**注册的 fx_* 名字（索引 ≥ 3000 条）
  A3 求值：小面板上对一个 fx_ 名字真的返回**非空矩阵**（不是"不报错就算过"）
  A4 反证：不存在的名字必须抛 KeyError（不许静默返回 None 冒充"算过"）
  A5 反证：不依赖 extras 的公式在缺字段词表下也必须**如实失败**（不是编造值）
  B1 断点纪律：`_ckpt_load` 必须丢弃 reason 以「无横截面计算入口」开头的 skipped
     （否则接线后旧断点会把新入口直接屏蔽 —— R702 记过的"护栏变数据缺口"同型）
  B2 静态：`build()` 在跑因子前就预加载工厂扩展域（不是等第一个 fx_ 因子付账）
  C1 本组已登记进 validation/README.md

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_factor_family_entries.py
"""
import io
import json
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== R720 组：因子池两族接线（rs_* / fx_*） ==")
import data.build_factor_lifecycle as L                                  # noqa: E402
from factors.pool.registry import FactorRegistry                        # noqa: E402

_src = io.open(BASE / "data" / "build_factor_lifecycle.py", encoding="utf-8").read()

# ── A1 静态接线 ────────────────────────────────────────────
_rs = 'name.startswith("rs_")' in _src and "_RS.compute(name, panel, _retail_signals())" in _src
_fx = 'name.startswith("fx_")' in _src and "_factory_formula_frame(name, panel)" in _src
check("A1 _factor_frame 有 rs_* 与 fx_* 两个分支", _rs and _fx, {"rs": _rs, "fx": _fx})

# ── A2 公式对账 ────────────────────────────────────────────
_idx = L._fx_token_index()
_fx_names = [f["name"] for f in FactorRegistry().list_factors() if f["name"].startswith("fx_")]
_miss = [n for n in _fx_names if n not in _idx]
check("A2 注册的 fx_* 全部能在工厂档案里对上 tokens",
      len(_idx) >= 3000 and bool(_fx_names) and not _miss,
      {"index": len(_idx), "registered": len(_fx_names), "missing": len(_miss),
       "miss_sample": _miss[:3]})

# ── A3 求值（小面板，真算） ─────────────────────────────────
from factors.alpha191 import engine                                      # noqa: E402
_panel = engine.build_panel(start="2024-01-01", end=None, sample_n=60)
_probe = None
for _n in _fx_names:
    if all(t not in ("mgn_rz_z20", "mgn_net_to_amt") for t in (_idx.get(_n) or [])):
        _probe = _n
        break
_frame = None
_err = None
try:
    _frame = L._factory_formula_frame(_probe, _panel)
except Exception as e:                                                   # noqa: BLE001
    _err = f"{type(e).__name__}: {e}"
check("A3 fx_ 公式在真面板上产出非空矩阵（%s）" % _probe,
      _frame is not None and getattr(_frame, "shape", (0, 0))[1] == _panel["close"].shape[1]
      and int(_frame.notna().to_numpy().sum()) > 0,
      {"shape": getattr(_frame, "shape", None), "err": _err})

# ── A4 反证：不存在的名字必须抛错 ───────────────────────────
try:
    L._factory_formula_frame("fx_00000000", _panel)
    _raised = False
except KeyError:
    _raised = True
except Exception:                                                        # noqa: BLE001
    _raised = False
check("A4 反证：未知 fx_ 名字抛 KeyError（不静默返回 None）", _raised)

# ── A5 反证：缺字段的公式必须如实失败 ───────────────────────
_mgn = next((n for n in _fx_names if "mgn_rz_z20" in (_idx.get(n) or [])), None)
_ok_fail = False
if _mgn:
    _p2 = {k: v for k, v in _panel.items() if k != "close"}
    _p2["close"] = _panel["close"]                       # 只保留价格，故意不补两融字段
    L._FX_FEAT = None
    try:
        L._factory_formula_frame(_mgn, _p2)
        _ok_fail = False                                 # 居然算出来了 ⇒ 判红（编造值）
    except KeyError:
        _ok_fail = True                                  # 如实失败
check("A5 反证：缺两融字段的公式如实失败（%s）" % _mgn, _ok_fail)
L._FX_FEAT = None

# ── B1 断点纪律 ────────────────────────────────────────────
_sig = "r720test0001"
_p = L._ckpt_path(_sig)
_p.parent.mkdir(parents=True, exist_ok=True)
_p.write_text("\n".join([
    json.dumps({"_sig": _sig, "name": "fx_deadbeef",
                "skipped": {"name": "fx_deadbeef", "reason": "无横截面计算入口: fx_deadbeef"}},
               ensure_ascii=False),
    json.dumps({"_sig": _sig, "name": "keep_me",
                "skipped": {"name": "keep_me", "reason": "样本不足/不可算"}},
               ensure_ascii=False),
]) + "\n", encoding="utf-8")
_got = L._ckpt_load(_sig)
_p.unlink(missing_ok=True)
check("B1 断点丢弃「能力缺失」但保留「样本不足」",
      list(_got) == ["keep_me"], {"kept": list(_got)})

# ── B2 预加载时序 ──────────────────────────────────────────
_pre = "工厂公式族要用的扩展域" in _src and "_prepare_factory_extras(panel, _fx_names)" in _src
check("B2 build() 在因子循环前预加载工厂扩展域", _pre)

# ── C1 登记 ────────────────────────────────────────────────
_rm = io.open(BASE / "validation" / "README.md", encoding="utf-8-sig").read()
check("C1 本组已登记进 validation/README.md", "test_factor_family_entries.py" in _rm)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    print("FAIL 项：")
    for _f in FAILS:
        print("  - " + _f)
sys.exit(0 if not FAILS else 1)
