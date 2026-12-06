# -*- coding: utf-8 -*-
"""validation/stress_pitch_aggregation.py — 新 Pitch 系统压力测试 A/B 组
A 组：_pitch_candidates 聚合边界（空/损坏/去重/字段缺失/审批状态流）
B 组：daily_signal.generate 降级路径（无 Pitch 候选 → 机器决策池 → 分层抽样）
全部在临时目录内构造数据，不碰生产文件。"""
import json
import os
import shutil
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent   # 项目根（不再依赖 CWD，BRIEF2 §4）
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import report.daily_signal as ds
from report.daily_signal import _pitch_candidates, _latest_decisions

PASS = []
FAIL = []


def check(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print(f"  ✅ {name} {detail}")
    else:
        FAIL.append(name)
        print(f"  ❌ {name} {detail}")


def mklogs(base: Path, pitch=None, tech=None, decisions=None):
    """按参数写入临时测试文件。

    ★D1：本调用**未提供**的源会先删除同名测试文件 —— 使每个用例的前提由自己显式决定，
    不再依赖"前面的用例恰好写过/没写过什么"（原实现只写不删 → 用例间隐式耦合：
    例如 B1/B2 标注"无 Pitch"，实际是靠 A10 遗留的 pitch 文件恰好被 drop 才成立）。
    `pitch=None` 语义由"不写"变为"确保不存在"；A5 等需要手工造坏文件的用例仍是先删后写。
    """
    logs = base / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    (base / "output").mkdir(parents=True, exist_ok=True)
    for fn, val, key in (("pitch_v2_TEST.json", pitch, "pitch"),
                         ("tech_pitch_TEST.json", tech, "entries"),
                         ("deck_decisions_TEST.json", decisions, None)):
        p = logs / fn
        if val is None:
            p.unlink(missing_ok=True)                      # 前提 = 该源无文件
        elif key is None:
            p.write_text(json.dumps(val, ensure_ascii=False), encoding="utf-8")
        else:
            p.write_text(json.dumps({key: val}, ensure_ascii=False), encoding="utf-8")


# ============================================================
# A 组：聚合边界
# ============================================================
print("\n=== A 组：_pitch_candidates 聚合边界 ===")
# ★D2：临时根目录支持环境变量覆盖（受限沙箱禁写系统 temp → 指向工作区即可跑完 A/B 全套）
#   缺省行为不变（仍走 tempfile.mkdtemp()）；只删除本脚本自己创建的临时子目录。
#   注：本机（Python 3.13 + 受限沙箱）下 tempfile.mkdtemp **建出的目录自身不可再写入**
#   （私有 ACL 与受限令牌冲突 → mkdir/write 均 PermissionError），故 DSH_STRESS_TMP 模式下
#   用普通 mkdir 自建唯一子目录（实测可写）。
_tmp_root = os.environ.get("DSH_STRESS_TMP")
if _tmp_root:
    _root = Path(_tmp_root)
    _root.mkdir(parents=True, exist_ok=True)
    base = _root / f"dsh_stress_{os.getpid()}_{time.time_ns()}"
    base.mkdir(parents=True, exist_ok=False)
    print(f"（临时目录根来自 DSH_STRESS_TMP={_tmp_root}）")
else:
    base = Path(tempfile.mkdtemp(prefix="dsh_stress_"))
orig_base = ds.BASE

# A1 正常路径（生产真实文件）
ds.BASE = ROOT   # ★项目根（原 Path(r".") 依赖 CWD）
cands = _pitch_candidates()
import glob as _g
_pv = sorted(_g.glob(str(ds.BASE / "logs" / "pitch_v2_*.json")), key=os.path.getmtime)
_tp = sorted(_g.glob(str(ds.BASE / "logs" / "tech_pitch_*.json")), key=os.path.getmtime)
if not _pv or not _tp:
    # ★R12：生产日志缺失时原写法 [-1] 直接 IndexError，A 组全部用例中断（同族 stress_decide_api 已有空判）
    check("A1 正常路径聚合", False,
          f"前置数据缺口：logs/ 下 pitch_v2_*.json {len(_pv)} 个 / tech_pitch_*.json {len(_tp)} 个"
          f"（至少一个为 0）→ 无法比对，跳过 A1 系列")
    _pv = _tp = None
else:
    pv, tp = _pv[-1], _tp[-1]
    pitch_codes = {str(p["code"]).upper() for p in json.load(open(pv, encoding="utf-8")).get("pitch", [])}
    tech_codes = {str(e["code"]).upper() for e in json.load(open(tp, encoding="utf-8")).get("entries", [])}
    cand_codes = {c["code"] for c in cands}
    check("A1 正常路径聚合", cand_codes == pitch_codes | tech_codes,
          f"n={len(cand_codes)} (pitch {len(pitch_codes)} + tech {len(tech_codes)}) "
          f"缺{(pitch_codes | tech_codes) - cand_codes} 多{cand_codes - (pitch_codes | tech_codes)}")
    check("A1b src 分布", Counter(c["src"] for c in cands) == Counter({"pitch_long": len(pitch_codes), "tech_short": len(tech_codes)}))
    # ★D1：A1c 原写法 `all(c["status"] == "待审批")` 把"当前生产 decisions 恰好不含任何候选"这个
    #   瞬时数据状态写死成期望值 → 只要历史上任何一只候选被审批过（现实必然发生）就**永远假失败**，
    #   从而掩盖真实回归。改为**数据无关**的两条断言：
    #     A1c 状态词表合法（必须 ∈ report/daily_signal._STATUS_LABEL.values()）
    #     A1d 状态与审批记录交叉一致（有记录 → 与 action 对应且非"待审批"；无记录 → "待审批"）
    _valid_status = set(ds._STATUS_LABEL.values())
    _bad_status = [(c["code"], c["status"]) for c in cands if c["status"] not in _valid_status]
    check("A1c 状态词表合法", not _bad_status,
          f"n={len(cands)} 合法词表={sorted(_valid_status)}"
          + (f" 越界={_bad_status[:5]}" if _bad_status else ""))
    _dec_map = ds._decision_map()
    _mism = []
    for c in cands:
        _want = ds._STATUS_LABEL.get(_dec_map.get(c["code"]), "待审批")
        if c["status"] != _want:
            _mism.append((c["code"], c["status"], _want))
    _n_dec = sum(1 for c in cands if c["code"] in _dec_map)
    check("A1d 状态与审批记录一致", not _mism,
          f"有审批记录 {_n_dec} / 无记录 {len(cands) - _n_dec} 只；按 action 应为 buy→已买入 / drop→已放弃"
          + (f"；不一致 {_mism[:5]}" if _mism else ""))

# A2 无任何文件 → []
ds.BASE = base
mklogs(base, pitch=None, tech=None, decisions=None)
check("A2 空目录", _pitch_candidates() == [])

# A3 仅 tech 有数据（★D1：显式传 decisions=[] 把"无审批记录"前提写进测试自身，不依赖文件残留/生产状态）
mklogs(base, pitch=None, tech=[{"code": "000001.SZ", "name": "平安", "otype": "tech_sentiment"}],
       decisions=[])
c3 = _pitch_candidates()
check("A3 仅 tech", len(c3) == 1 and c3[0]["src"] == "tech_short" and c3[0]["status"] == "待审批")

# A4 pitch 空数组 + tech 空数组 → []
mklogs(base, pitch=[], tech=[], decisions=None)
check("A4 双空", _pitch_candidates() == [])

# A5 损坏 JSON（pitch 坏、tech 好）→ tech 仍聚合，坏源跳过
mklogs(base, pitch=None, tech=None)
(base / "logs" / "pitch_v2_TEST.json").write_text("{broken json!!!", encoding="utf-8")
(base / "logs" / "tech_pitch_TEST.json").write_text(json.dumps({"entries": [{"code": "000002.SZ"}]}), encoding="utf-8")
c5 = _pitch_candidates()
check("A5 损坏 JSON 容错", len(c5) == 1 and c5[0]["code"] == "000002.SZ", f"n={len(c5)}")

# A6 审批状态流：buy/drop/undo(删除) 后覆盖
mklogs(base, pitch=[{"code": "600000.SH", "name": "浦发"}], tech=[],
       decisions=[{"code": "600000.SH", "action": "buy"}])
c6 = _pitch_candidates()
check("A6a buy → 已买入", c6[0]["status"] == "已买入")
mklogs(base, pitch=[{"code": "600000.SH", "name": "浦发"}], tech=[],
       decisions=[{"code": "600000.SH", "action": "buy"}, {"code": "600000.SH", "action": "drop"}])
c6b = _pitch_candidates()
check("A6b buy+drop → 最近 drop 生效（已放弃）", c6b[0]["status"] == "已放弃")
mklogs(base, pitch=[{"code": "600000.SH", "name": "浦发"}], tech=[],
       decisions=[{"code": "600000.SH", "action": "buy"}, {"code": "600000.SH", "action": "drop"},
                  {"code": "600000.SH", "action": "buy"}])
c6c = _pitch_candidates()
check("A6c 再 buy → 已买入（后写覆盖）", c6c[0]["status"] == "已买入")
mklogs(base, pitch=[{"code": "600000.SH", "name": "浦发"}], tech=[], decisions=[])
c6d = _pitch_candidates()
check("A6d 空 decisions → 待审批", c6d[0]["status"] == "待审批")

# A7 字段缺失容错（无 name/otype/score）
mklogs(base, pitch=[{"code": "600001.SH"}], tech=[{"code": "600002.SH"}], decisions=None)
c7 = _pitch_candidates()
check("A7a 缺 name → code 兜底", c7[0]["name"] == "600001.SH")
check("A7b 缺 otype → None 不崩", all(c["otype"] is None for c in c7))
check("A7c 缺 score → None 不崩", all(c["score"] is None for c in c7))

# A8 大小写归一化（deck 用小写 vs pitch 大写）
mklogs(base, pitch=[{"code": "600003.sh", "name": "x"}], tech=[],
       decisions=[{"code": "600003.SH", "action": "buy"}])
c8 = _pitch_candidates()
check("A8 大小写归一化 → 状态命中", c8[0]["status"] == "已买入")

# A9 同 code 长+短双线 → ★同源去重：长线优先保留（与 UI loadBuyOrder 一致），短线跳过
mklogs(base, pitch=[{"code": "600004.SH", "name": "双线"}],
       tech=[{"code": "600004.SH", "name": "双线", "otype": "tech_sentiment"}], decisions=None)
c9 = _pitch_candidates()
check("A9 长+短同 code → 长线优先去重",
      len(c9) == 1 and c9[0]["src"] == "pitch_long" and c9[0]["code"] == "600004.SH",
      f"n={len(c9)} src={[c['src'] for c in c9]}")

# A10 deck_decisions 为 JSON 数组格式兼容（生产格式）
mklogs(base, pitch=[{"code": "600005.SH"}], tech=[],
       decisions=[{"code": "600005.SH", "action": "drop"}])
c10 = _pitch_candidates()
check("A10 JSON 数组格式", c10[0]["status"] == "已放弃")

print(f"\nA 组小结: {len(PASS)} 过 / {len(FAIL)} 挂")

# ============================================================
# B 组：generate() 降级路径（mock v3_portfolio + 数据审计，避免 5 分钟全池）
# ============================================================
print("\n=== B 组：generate() 降级路径 ===")
# mock 数据审计（真实 gate 遍历 bars.db 太慢）
try:
    import risk.data_audit as _da
    class _FakeAuditor:
        def gate(self):
            return True, {"block_reason": ""}
    _da.DataAuditor = _FakeAuditor
    _da._load_config = lambda: {}
except Exception as _e:
    print("⚠ data_audit mock 失败:", _e)

REAL_CODES = ["600000.SH", "600001.SH", "600010.SH", "000001.SZ", "000002.SZ",
              "600036.SH", "600519.SH", "000333.SZ", "601318.SH", "600030.SH",
              "000858.SZ", "601988.SH", "600028.SH", "600050.SH", "601857.SH",
              "600887.SH", "000651.SZ", "601166.SH", "600016.SH", "000063.SZ"]
fake_portfolio = {
    "regime_cash_ratio": 0.0,
    "codes": REAL_CODES,
    "target_position_pct": 1.0,
}
ds.v3_portfolio = lambda date: fake_portfolio
ds.BASE = base
ds.OUT_DIR = base / "output"   # ★OUT_DIR 在 import 时绑定真实路径，必须一并覆盖
# ★DSH-Select 2.0（2026-12-04）：B 组用**临时选择协议配置**，关闭硬排除/默认不随机补抽，
#   让降级路径可复现、不依赖生产 Beneish/假信号映射（原实现直接读生产映射 → 结果随数据漂移）。
_sel_nofb = base / "selection_protocol_nofallback.yaml"
_sel_fb = base / "selection_protocol_fallback.yaml"
_common = """version: 1
enabled: true
mode: active
regime: {allow_selection_in_half: true, exit_at: 1.0, clear_decision_at_half: false}
hold_band: {enabled: true, top_n: 20, band: 35, min_hold_days: 0}
hard_exclusions: {st: false, delisted: false, beneish_high: false, fake_signal_block: false, event_preloss: false, event_reduction: false, event_lockup: false}
construction: {allow_stratified_fallback: %s}
"""
_sel_nofb.write_text(_common % "false", encoding="utf-8")
_sel_fb.write_text(_common % "true", encoding="utf-8")
os.environ["DSQ_SELECTION_CONFIG"] = str(_sel_nofb)
# ★D1：显式清空三个测试日志 —— 让 B1/B2 的"无 Pitch / 无 decisions"前提由本组自己构造
#   （原实现继承 A10 遗留的 pitch 文件，只是那份 decisions 恰好把它 drop 掉才"看起来无候选"）
mklogs(base, pitch=None, tech=None, decisions=None)

# B1 无 Pitch + 无 pool_layers + 默认不随机补抽 → 宁缺毋滥（0 只）
res1 = ds.generate(date="2026-08-14", capital=1_000_000)
check("B1 无通道 → 宁缺毋滥（0 只）",
      res1["pitch_degraded"] is True and res1["n_hold"] == 0
      and "无有效通道" in res1["sample_method"],
      f"n_hold={res1['n_hold']} method={res1['sample_method'][:40]}")
# B1b 显式打开 fallback → 分层抽样（配置开关的两侧都测）
os.environ["DSQ_SELECTION_CONFIG"] = str(_sel_fb)
res1b = ds.generate(date="2026-08-14", capital=1_000_000)
check("B1b 配置允许 → 分层抽样", res1b["n_hold"] > 0 and "分层抽样" in res1b["sample_method"],
      f"n_hold={res1b['n_hold']} method={res1b['sample_method'][:40]}")
os.environ["DSQ_SELECTION_CONFIG"] = str(_sel_nofb)

# B2 无 Pitch + 有 pool_layers → 机器决策池降级
pool = {"date": "2026-08-14", "watch": [{"code": "000001.SZ"}],
        "decision": [{"code": "600000.SH", "name": "浦发", "otype": "value"},
                     {"code": "600001.SH", "name": "x", "otype": "value"}]}
(base / "output" / "pool_layers_TEST.json").write_text(json.dumps(pool, ensure_ascii=False), encoding="utf-8")
res2 = ds.generate(date="2026-08-14", capital=1_000_000)
check("B2 机器决策池降级", res2["pitch_degraded"] is True
      and [c["code"] for c in res2["buy_order"]] == ["600000.SH", "600001.SH"]
      and res2["buy_order"][0]["src"] == "machine_pool",
      f"order={[c['code'] for c in res2['buy_order']]}")

# B3 有 Pitch 待审批 → 同源优先，且与机器池合并（DSH-Select 2.0 多通道合并）
mklogs(base, pitch=[{"code": "600010.SH", "name": "同源"}], tech=[], decisions=None)
res3 = ds.generate(date="2026-08-14", capital=1_000_000)
_orders3 = [c["code"] for c in res3["buy_order"]]
check("B3 Pitch 同源优先 + 机器池合并", res3["pitch_degraded"] is False
      and _orders3[:3] == ["600010.SH", "600000.SH", "600001.SH"]
      and res3["buy_order"][0]["src"] == "pitch_long",
      f"order={_orders3}")

# B4 全部已放弃 → pending 空 → 机器决策池降级
mklogs(base, pitch=[{"code": "600010.SH", "name": "同源"}], tech=[],
       decisions=[{"code": "600010.SH", "action": "drop"}])
res4 = ds.generate(date="2026-08-14", capital=1_000_000)
check("B4 全放弃 → 机器池降级", res4["pitch_degraded"] is True
      and [c["code"] for c in res4["buy_order"]] == ["600000.SH", "600001.SH"])

# B5 half 档（cash=0.5）→ ★DSH-Select 2.0：选股照跑、权重 ×50%（不再清空清单）
fake_portfolio["regime_cash_ratio"] = 0.5
res5 = ds.generate(date="2026-08-14", capital=1_000_000)
_half_w = sum(h["weight_pct"] for h in res5["hold_plan"])
check("B5 half 档照选、权重×50%",
      res5["regime_level"] == "half" and res5["n_hold"] > 0
      and abs(res5["selection_protocol"]["position_scale"] - 0.5) < 1e-9
      and abs(_half_w - 50.0) < 0.5,
      f"n_hold={res5['n_hold']} pos={res5['selection_protocol']['position_scale']} "
      f"sum_w={_half_w:.2f}%")
fake_portfolio["regime_cash_ratio"] = 0.0

# B6 exit 档（cash=1.0）→ 清仓语义
fake_portfolio["regime_cash_ratio"] = 1.0
res6 = ds.generate(date="2026-08-14", capital=1_000_000)
check("B6 exit 档", res6["regime_level"] == "exit" and res6["n_hold"] == 0)
fake_portfolio["regime_cash_ratio"] = 0.0

# B7 mode=disabled 回滚：half 档逐字回到旧行为（不生成清单）
_sel_off = base / "selection_protocol_off.yaml"
_sel_off.write_text(_common.replace("mode: active", "mode: disabled") % "false", encoding="utf-8")
os.environ["DSQ_SELECTION_CONFIG"] = str(_sel_off)
fake_portfolio["regime_cash_ratio"] = 0.5
res7 = ds.generate(date="2026-08-14", capital=1_000_000)
check("B7 mode=disabled 回滚（half 不生成清单）",
      res7["regime_level"] == "half" and res7["n_hold"] == 0,
      f"n_hold={res7['n_hold']} method={res7['sample_method'][:40]}")
fake_portfolio["regime_cash_ratio"] = 0.0

# B8 c0.mode=buy：槽位 14/3/3 + 预算权重 + Top5（合成 C0，避免依赖生产 daily_scores）
import strategy.selection_protocol as _sp                                    # noqa: E402
_orig_c0 = _sp.load_turn_low_candidates
_sp.load_turn_low_candidates = lambda top_n=20, date=None: [
    {"code": f"6001{i:02d}.SH", "score": 1.0 - i * 0.01, "src": "turn_low"}
    for i in range(min(int(top_n), 20))]
_sel_buy = base / "selection_protocol_buy.yaml"
_sel_buy.write_text(
    (_common % "false")
    + "channels:\n"
      "  c0_turn_low: {enabled: true, budget: 0.60, top_n: 20, mode: buy}\n"
      "  c1_orthogonal: {enabled: true, budget: 0.15, max_names: 15}\n"
      "  c3_pitch: {enabled: true, budget: 0.20, max_names: 3}\n",
    encoding="utf-8")
os.environ["DSQ_SELECTION_CONFIG"] = str(_sel_buy)
mklogs(base, pitch=[{"code": f"6002{i:02d}.SH", "name": f"P{i}", "score": 90 - i}
                    for i in range(4)], tech=[], decisions=[])
_pool3 = {"date": "2026-08-14", "watch": [],
          "decision": [{"code": f"6003{i:02d}.SH", "name": f"M{i}", "otype": "value"}
                       for i in range(3)]}
(base / "output" / "pool_layers_TEST.json").write_text(
    json.dumps(_pool3, ensure_ascii=False), encoding="utf-8")
fake_portfolio["regime_cash_ratio"] = 0.5
res8 = ds.generate(date="2026-08-14", capital=1_000_000)
_sp8 = res8["selection_protocol"]
_w8 = sum(h["weight_pct"] for h in res8["hold_plan"])
check("B8 c0.mode=buy：槽位/预算/Top5",
      _sp8["budget_enforced"] is True
      and _sp8["channel_slots"] == {"c0_turn_low": 14, "c1_orthogonal": 3, "c3_pitch": 3}
      and res8["n_hold"] == 20 and abs(_w8 - 50.0) < 1.0
      and len(_sp8.get("top5") or []) == 5,
      f"n={res8['n_hold']} slots={_sp8['channel_slots']} sum_w={_w8:.2f} "
      f"top5={len(_sp8.get('top5') or [])}")
fake_portfolio["regime_cash_ratio"] = 0.0
_sp.load_turn_low_candidates = _orig_c0
os.environ["DSQ_SELECTION_CONFIG"] = str(_sel_nofb)

n_b = len([p for p in PASS if p.startswith("B")])
print(f"\nB 组小结: {n_b} 过 / {len([p for p in FAIL if p.startswith('B')])} 挂")
print(f"\n=== 总计: {len(PASS)} 过 / {len(FAIL)} 挂 ===")
ds.BASE = orig_base
os.environ.pop("DSQ_SELECTION_CONFIG", None)
shutil.rmtree(base, ignore_errors=True)
sys.exit(1 if FAIL else 0)
