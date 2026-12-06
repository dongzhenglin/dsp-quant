# -*- coding: utf-8 -*-
r"""validation/test_data_health_card.py — ★R362 组：门户「数据源健康」卡片的可诊断性

为什么有这一组（2026-11-18 业主报障）
-------------------------------------
业主原话：「"数据源健康 数据日 最新完整交易日 2026-11-17 · 今日数据 20:05 日链更新
1 项滞后：audit 日线每日收盘后由管道更新 · 盘中显示上一交易日为正常" 请修复优化」。

现场（2026-11-18 12:2x 实测）：
  · `report/data_audit_report_*.json` 最新一份 = **2026-11-10 19:23**（8 天前）；
  · 根因 = `logs/breaker_state.json` 里 `breaker=true`（2026-11-07 15:37「本轮运行超时」），
    `dev_auto --sched` 此后每 4h 只写一行「熔断中，本轮跳过」⇒ 审计/因子池报告静默停更；
  · 而卡片只写「1 项滞后：audit」——既不说停了多久，也不说谁在产出、怎么恢复
    （熔断停了 11 天才被发现，正是"报告的分母没有解释"的同一类缺陷）。

修法（两层）：
  ① `deck/system_live.py::_api_health()` 逐项补 `label / producer / age_txt / stale_txt`；
     新增 `dev_auto_state()`（读 STOP.md + logs/breaker_state.json，给出原因/天数/恢复命令）；
  ② 门户「数据源健康」逐项显示「审计报告（8.1 天未更新）· 产出：dev_auto 每 4h」，
     熔断中再显示「⚠ 自动推进已熔断 N 天：… · 恢复：python dev_auto.py --reset」。

断言：
  A1 `_api_health()` 每项都有 label/producer/age_txt/stale_txt；audit 的产出者点名 dev_auto
  A2 `_fmt_age_h` 三档（分钟/小时/天）+ 坏值不编造
  A3 一致性：`stale` 为真 ⇔ `stale_txt` 非空（新鲜时不得制造噪音）
  B1/B2/B3 `dev_auto_state()` 正/反证（临时 STOP.md / breaker_state.json，不碰生产）
  C1 接线：portal.html 读 `d.dev_auto` / `label` / `age_txt` / `stale_txt`；live_api 接 `dev_auto_state`
  D1 线上：audit 现在不滞后（修复后实测）；且熔断不得"静默超过 1 天"（运营闸门）

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_data_health_card.py
"""
import json
import sys
import tempfile
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))
if str(BASE / "deck") not in sys.path:
    sys.path.insert(0, str(BASE / "deck"))

PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


print("== R362 组：数据源健康卡片 ==")
import system_live as sl                                       # noqa: E402

print("-- A 健康项字段 --")
_h = sl._api_health()
_missing = [k for k, v in _h.items()
            if not all(x in v for x in ("label", "producer", "age_txt", "stale_txt"))]
_aud = _h.get("audit") or {}
check("A1 `_api_health()` 逐项带 label/producer/age_txt/stale_txt；audit 产出者点名 dev_auto",
      bool(_h) and not _missing and _aud.get("label") == "审计报告"
      and "dev_auto" in str(_aud.get("producer")),
      "items=%d missing=%s audit=%s" % (len(_h), _missing[:3], _aud))

_f = sl._fmt_age_h
check("A2 `_fmt_age_h`：0.5h→分钟、3.2h→小时、194h→天、None/坏值→空（不编造）",
      _f(0.5).endswith("分钟") and _f(3.2) == "3.2 小时" and _f(194) == "8.1 天"
      and _f(None) == "" and _f("x") == "", "%r / %r / %r / %r" % (_f(0.5), _f(3.2), _f(194), _f(None)))

_bad_consistency = [k for k, v in _h.items() if bool(v.get("stale")) != bool(v.get("stale_txt"))]
check("A3 一致性：stale ⇔ stale_txt 非空（新鲜时不制造噪音）", not _bad_consistency,
      "不一致=%s" % _bad_consistency[:3])

print("-- B dev_auto 熔断状态（临时文件正/反证） --")
_tmp = Path(tempfile.mkdtemp(prefix="health_card_guard_"))
try:
    _st = _tmp / "breaker_state.json"
    _st.write_text(json.dumps({"breaker": True, "reason": "本轮运行超时（>60 分钟）",
                               "at": time.strftime("%Y-%m-%d %H:%M:%S",
                                                   time.localtime(time.time() - 3 * 86400))},
                              ensure_ascii=False), encoding="utf-8")
    _d = sl.dev_auto_state(stop_path=_tmp / "STOP.md", state_path=_st)
    check("B1 熔断中：breaker=True + 原因/天数/恢复命令齐备（天数≈3）",
          _d.get("breaker") is True and "超时" in str(_d.get("reason"))
          and isinstance(_d.get("days"), (int, float)) and 2.9 <= float(_d["days"]) <= 3.1
          and "--reset" in str(_d.get("hint")),
          _d)
    _d2 = sl.dev_auto_state(stop_path=_tmp / "nope.md", state_path=_tmp / "nope.json")
    check("B2 反证：无 STOP.md/状态文件 ⇒ breaker=False、字段为空（不谎报熔断）",
          _d2.get("breaker") is False and not _d2.get("reason") and _d2.get("days") is None, _d2)
    (_tmp / "STOP.md").write_text("# 熔断标记\n", encoding="utf-8")
    _d3 = sl.dev_auto_state(stop_path=_tmp / "STOP.md", state_path=_tmp / "nope.json")
    check("B3 只有 STOP.md（手动熔断）⇒ breaker=True 且 source=STOP.md",
          _d3.get("breaker") is True and _d3.get("source") == "STOP.md", _d3)
finally:
    import shutil
    shutil.rmtree(_tmp, ignore_errors=True)

print("-- C 接线 --")
_pg = (BASE / "ui_v2" / "pages" / "portal.html").read_text(encoding="utf-8", errors="replace")
_la = (BASE / "deck" / "live_api.py").read_text(encoding="utf-8", errors="replace")
_ok_c = all(x in _pg for x in ("d.dev_auto", "age_txt", "stale_txt", "label"))
check("C1 portal.html 读 d.dev_auto + label/age_txt/stale_txt；live_api 接 dev_auto_state",
      _ok_c and "dev_auto_state" in _la,
      "portal=%s live=%s" % (_ok_c, "dev_auto_state" in _la))

print("-- D 线上 --")
_real = sl.dev_auto_state()
check("D1 健康项 audit 现在**不滞后**（修复后实测：报告 8 天未更新 → 已刷新）",
      (_h.get("audit") or {}).get("stale") is False,
      "audit=%s" % ((_h.get("audit") or {}),))
# ★运营闸门：熔断超过 1 天必须红（它就是这次「audit 停更 8 天没人发现」的根因）。
#   当前已 reset（2026-11-18 12:23）；若再次熔断，本组会带着恢复命令报红。
check("D2 ★运营闸门：dev_auto 不得熔断超过 1 天（否则 audit/因子池报告会静默停更）",
      (not _real.get("breaker")) or (isinstance(_real.get("days"), (int, float))
                                     and float(_real["days"]) <= 1.0),
      "breaker=%s days=%s reason=%s → %s" % (_real.get("breaker"), _real.get("days"),
                                             _real.get("reason"), _real.get("hint")))

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)
