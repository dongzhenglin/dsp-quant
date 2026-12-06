# -*- coding: utf-8 -*-
r"""validation/test_chain_step_parity.py — ★R58 组：两条平行链的**步骤集差异必须显式登记**

为什么有这一组（R58 实测）
--------------------------
同一个「每日数据管道」有**两份手写步骤清单**：
  · data/daily_pipeline.py         —— 18:30 计划任务 LWQuant-DailyPipeline
  · data/manual_update_worker.py   —— 门户「触发完整数据管道」按钮（manual_update.start()）
按**目标脚本**比较（名字不同、脚本相同不算漂移）：18:30 链 30 步 / 门户链 24 步 / 共有 22 个脚本，
★**18:30 链跑、门户链不跑的脚本 8 个**（build_etf_nt / position_stop_check / build_crowding_cache /
build_sentiment_cache / position_monitor / verify_day_pipeline / build_dim_snapshots / quality_gate），
★门户链独有 2 个（stop_monitor / logs_archive）。

★结论：**按钮上写着「完整数据管道」，但它的结果严格地更轻** —— 8 个步骤不会跑。
CHANGELOG 显示历史上靠人工同步（「加入 manual_update_worker」），这就是"两套手写清单"的必然代价。

本组不去重写两条链（那是重构，风险大），而是把**漂移变成可见**：
  A1 反证：合成「B 少一个脚本」必须判红；A2 反证：合成「名字不同脚本相同」必须判绿
  B1 两条链的脚本集差 == 下方显式登记表（多一个少一个都红）
  B2 共有脚本数 > 15（否则说明提取器坏了）

用法：.venv\Scripts\python.exe -B -X utf8 validation\test_chain_step_parity.py
"""
import io
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


def steps_of(src):
    """从链源码里抽 (步骤名, 目标脚本相对路径)；用 BASE / "a" / "b.py" 形态。"""
    out = []
    for m in re.finditer(r'run_step\(\s*[fr]?["\']([^"\']{2,40})["\'].*?BASE / "([^"]+)" / "([^"]+\.py)"', src, re.S):
        out.append((m.group(1), m.group(2) + "/" + m.group(3)))
    seen, uniq = set(), []
    for n, p in out:
        if p not in seen:
            seen.add(p); uniq.append((n, p))
    return uniq


# ★登记表：两条链的**已知且有意**的差异（每条必须带理由；新增差异必须在这里补一行 —— 否则 B1 报红）
# ★★R59：登记表条目**必须可证伪** —— 每条声明 类型 + 可验证物（R49 纪律：白名单要有判别力）
#   kind="gap"    ⇒ 门户链**确实不跑**它（已知缺口，已实测）        witness=None
#   kind="alt"    ⇒ 门户链用**另一个脚本**代替（witness=该脚本路径）  witness=路径
#   kind="policy" ⇒ 声明式意图（**非代码事实**，无法静态证伪）      witness=None
ALLOW_18_ONLY = {
    # ★R59 更正：原写「门户链有旁路」—— 实测**门户链里没有任何相近路径** ⇒ 理由不成立，改记为已知缺口
    "data/build_etf_nt.py": ("policy", None, "ETF 看板（国家队份额）—— 门户按钮不刷该页"),
    #   （＝三层池架构，产出 output/pool_layers.json），与 position_stop_check（实盘止损检查引擎）**同名不同物**。
    "data/verify_day_pipeline.py": ("policy", None, "管道落地验证 —— 校验对象是 18:30 全链"),
    # ★2026-11-27：新步骤（19:01 加入 18:30 链）—— 用本地数据补可推导空值（turn/is_st/pe_ttm），
    #   门户「触发完整数据管道」不重复跑（幂等但耗时；由 18:30 链负责）。
    "tools/fill_nulls.py": ("policy", None, "补可推导空值（turn/is_st/pe_ttm）—— 18:30 链负责"),
    "tools/fill_minute_amount.py": ("policy", None, "分钟成交额回填（本地推导）—— 18:30 链负责"),
    "data/build_dim_snapshots.py": ("policy", None, "成分/行业快照累积 —— 由 18:30 链负责"),
    "data/quality_gate.py": ("policy", None, "质量门禁（shadow）—— 门户触发不重复跑"),
    # ★2026-11-07（守卫 trade_calendar_sync A4/A4b 要求）：日历维护紧跟日线增量，门户链无对应物。
    "data/backfill_trading_calendar.py": ("policy", None, "交易日历维护（bars 派生 → 今天，soft）—— 门户链不跑"),
    # ★2026-11-21：原登记 4 条（position_monitor / position_stop_check / build_crowding_cache /
    #   build_sentiment_cache）已**两链齐步**（实测 in18=True / inportal=True）⇒ 按 B3 反证移除，
    #   避免登记表越用越宽（若将来门户链不再跑它们，B1 会重新报红）。
    # ★R694（2026-11-27，业主拍板「个股两融定源」）：日链新增「两融个股明细日更」soft 步
    #   （东财 RPTA_WEB_RZRQ_GGMX，滚动 10 天、幂等；补数 +161,331 行 / MAX 2026-09-30→2026-11-26）。
    #   门户链没有对应按钮/步骤（实测 grep 无）⇒ 按 policy 登记（声明式意图）。
    "data/backfill_margin_stock.py": ("policy", None, "两融个股明细日更（东财逐票，soft）—— 门户链不跑"),
    # ★2026-11-28：18:30 链的资金流历史缺日补全（东财窗口·幂等）—— 门户「触发完整数据管道」
    #   不重复跑（跨天游标推进、600s 一段；由日链每天试一次）。实测门户链无对应步骤 ⇒ policy。
    "tools/fill_moneyflow_day.py": ("policy", None, "资金流历史缺日补全（等东财窗口）—— 18:30 链负责"),
    # ★R649/R658（2026-11-26）：18:30 链新增的收尾步骤，门户链确实没有对应步骤（实测 grep 无）：
    "data/adjustment_factors.py": ("policy", None, "复权因子表（C 方案）维护 —— 全历史扫 53s，门户触发不重复跑"),
    "data/fetch_moneyflow_ds.py": ("policy", None, "资金流细分档补齐（数据源软件 eltdx 明细档）—— 门户链的「个股资金流日更」走 p11_moneyflow，两条源不同"),
    "data/reanchor_qfq_events.py": ("policy", None, "存量 qfq 除权重锚（A 方案）—— 与因子表同属 18:30 链收尾，失败仍由 qfq 守卫报红"),
    # ★2026-12-04：DSH-Select 2.0 影子盘（reference vs buy）—— 18:30 链记录，门户「完整数据管道」
    #   不重复跑（内部跑两次 generate，约 40~60s；只读、不下单）。
    "strategy/selection_shadow.py": ("policy", None, "选股影子盘（reference vs buy）—— 18:30 链记录，门户链不跑"),
    # ★2026-12-04：四类新 alpha 数据补全（全部 rows=N 契约；门户链不重复跑）。
    "data/build_social_sentiment.py": ("policy", None, "社交情绪归并 —— 18:30 链负责"),
    "data/build_seat_flow.py": ("policy", None, "龙虎榜席位行为分类 —— 18:30 链负责"),
    "data/collect_tick_dist.py": ("policy", None, "单笔金额分布前向采集 —— 18:30 链负责"),
    "data/build_option_iv.py": ("policy", None, "中金所股指期权 IV 增量 —— 18:30 链负责"),
    "data/collect_etf_option_iv.py": ("policy", None, "ETF 期权 IV 前向快照 —— 18:30 链负责"),
    "data/forward_data_readiness.py": ("policy", None, "前向数据就绪体检 —— 18:30 链负责"),
}
ALLOW_PORTAL_ONLY = {
    "risk/stop_monitor.py": ("policy", None, "门户链独有的止损条件检测步骤（★R61：与 18:30 链 position_monitor 并非替代关系）"),
    "data/logs_archive.py": ("policy", None, "门户链收尾做时间戳归档"),
}

print("== R58 组：两条平行链的步骤集差异 ==")
print("-- A 反证（判据有判别力）--")
_q = chr(34)   # ★用 chr(34) 拼样本，避免嵌套引号在生成时被吞（R58 首版 A 组就是因此失效）
_A = "run_step(" + _q + "甲甲" + _q + ", [PY, str(BASE / " + _q + "x" + _q + " / " + _q + "a.py" + _q + ")])"
_B = _A + chr(10) + "run_step(" + _q + "乙乙" + _q + ", [PY, str(BASE / " + _q + "x" + _q + " / " + _q + "b.py" + _q + ")])"
check("A1 合成「B 少一个脚本」必须被抽出来", len(steps_of(_B)) - len(steps_of(_A)) == 1)
_B2 = "run_step(\"换个名字\", [PY, str(BASE / \"x\" / \"a.py\")])"
check("A2 ★反证：名字不同、脚本相同 ⇒ 不算漂移", {p for _, p in steps_of(_A)} == {p for _, p in steps_of(_B2)})

print("-- B 实链比对 --")
_pa = BASE / "data" / "daily_pipeline.py"
_pb = BASE / "data" / "manual_update_worker.py"
_sa = steps_of(io.open(_pa, encoding="utf-8-sig", errors="ignore").read())
_sb = steps_of(io.open(_pb, encoding="utf-8-sig", errors="ignore").read())
_seta, _setb = {p for _, p in _sa}, {p for _, p in _sb}
_only_a = sorted(_seta - _setb)
_only_b = sorted(_setb - _seta)
_unreg = [p for p in _only_a if p not in ALLOW_18_ONLY] + [p for p in _only_b if p not in ALLOW_PORTAL_ONLY]
check("B1 两条链的脚本集差 == 显式登记表（多一个少一个都红）", not _unreg,
      "未登记差异：%s" % (_unreg if _unreg else "无"))
check("B2 ★反证：共有脚本数 > 15（否则提取器坏了）", len(_seta & _setb) > 15,
      "共有 %d 个（18:30 链 %d / 门户链 %d）" % (len(_seta & _setb), len(_sa), len(_sb)))
_stale = [p for p in list(ALLOW_18_ONLY) + list(ALLOW_PORTAL_ONLY)
          if p not in (_seta ^ _setb)]
check("B3 ★反证：登记表里没有「已经不需要」的条目（防表越用越宽）", not _stale,
      "已不再差异的条目：%s" % (_stale if _stale else "无"))
# ★★R59：每条登记必须**可证伪** —— alt 的 witness 必须真的在对侧链；条目必须真的还存在于本侧
_bad_wit = []
for _p, _v in ALLOW_18_ONLY.items():
    _k, _w, _ = _v
    if _k == "alt" and (_w is None or _w not in _setb):
        _bad_wit.append("%s: witness=%s 不在门户链" % (_p, _w))
    if _p not in _seta:
        _bad_wit.append("%s: 已不在 18:30 链" % _p)
for _p, _v in ALLOW_PORTAL_ONLY.items():
    if _p not in _setb:
        _bad_wit.append("%s: 已不在门户链" % _p)
check("B4 ★R59：每条登记都能被证伪（alt 的 witness 必须真的在对侧链；条目必须真的还存在）",
      not _bad_wit, "问题条目：%s" % (_bad_wit if _bad_wit else "无"))
_kinds = {}
for _v in list(ALLOW_18_ONLY.values()) + list(ALLOW_PORTAL_ONLY.values()):
    _kinds[_v[0]] = _kinds.get(_v[0], 0) + 1
check("B5 登记类型分布（gap/alt/policy 各自计数，合计 == 登记条目数）", sum(_kinds.values()) == (len(ALLOW_18_ONLY) + len(ALLOW_PORTAL_ONLY)), _kinds)

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)