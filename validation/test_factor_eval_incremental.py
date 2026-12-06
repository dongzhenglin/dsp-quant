# -*- coding: utf-8 -*-
"""validation/test_factor_eval_incremental.py — 因子池评估「增量 + 批量」回归（2026-10-05 建）。

被修的问题（两个实测缺陷，都是"跑不完/写坏"级别）：
  A【单轮 ~20 小时跑不完】`factors/pool/lifecycle.py::evaluate_pool()` 原本对**全部**
    candidate/active/monitoring 因子**逐个** fork `validation/factor_evaluator.py` 子进程，
    而该子进程每次重建整套面板（实测常驻 777MB、单因子 ~240s）⇒ 301 因子 ≈ **20 小时**。
    而 dev_auto 是**每 4 小时**触发，且该步位于「全站健康扫描」**之前** ⇒ 健康扫描永远轮不到
    ⇒ 门户「系统健康」长期显示陈旧报告（2026-10-05 用户报障的最终根因）。
  B【逐因子调用把评估报告踩成空】`factor_evaluator` 的产物是**固定名**
    （output/因子评估报告.md + output/factor_evaluations.json），逐因子调用 ⇒ 每次整文件覆盖
    ⇒ 最终只剩"最后一个因子"，实测被压成 **2 字节 `{}`**。

修法（本文件钉住）：
  ① 增量：只评 `last_eval_at` 缺失 / 距今 ≥ `max_age_days` 的因子（locked 永不自动评）；
  ② 批量：cross_sectional **一次子进程评一批**（`--factors a,b,c`，面板只加载一次）
     ⇒ 实测 ~240s → ~95s/因子；并按**批**读回评分卡 ⇒ 不再逐因子互踩；
  ③ 单轮上限 `max_per_round` ⇒ **保证一轮必然跑完**（积压分多轮消化）。

本测试**不跑昂贵子进程**（全部用桩），因此毫秒级、可进 CI：
  · 用临时 sqlite 建一个真 registry（复用 FactorRegistry 真类，不 mock 数据库）；
  · 用真 `_read_eval_cards`/`_score_of` 解析**真实样例评分卡**；
  · 批量路径的 subprocess 用桩替换，只验证"分块数 / 回写分数 / status 映射 / 失败不臆造"。

运行：
    Set-Location D:\\DEEPSEEK\\DSHQuant
    & .\\.venv\\Scripts\\python.exe -X utf8 validation\\test_factor_eval_incremental.py
退出码：全绿 0，否则非 0。
"""
import json
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from factors.pool.registry import FactorRegistry   # noqa: E402
import factors.pool.lifecycle as lc                # noqa: E402

FAILS, PASSES = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name if ok else (name, detail))
    print(("  ✓ " if ok else "  ✗ ") + name + ("" if ok else "  " + str(detail)))


def _mkreg():
    """临时库里建一个真 registry（复用真类，不动生产 data/cache/factor_pool.db）。"""
    tmp = Path(tempfile.mkdtemp(prefix="fpeval_")) / "pool.db"
    return FactorRegistry(db_path=tmp)


def _mk(reg, name, status, age_days, kind="cross_sectional", locked=False):
    """按"距今 age_days 天前评估过"插入一个因子；age_days=None → 从未评估。"""
    reg.register(name, family="测试", kind=kind, source="test")
    if locked:
        reg.set_status(name, "candidate", locked=True)
    if age_days is not None:
        ts = (datetime.now() - timedelta(days=age_days)).strftime("%Y-%m-%d %H:%M:%S")
        with __import__("sqlite3").connect(str(reg.db_path)) as con:
            con.execute("UPDATE factors SET status=?, score=50, last_eval_at=? WHERE name=?",
                        (status, ts, name))
    else:
        with __import__("sqlite3").connect(str(reg.db_path)) as con:
            con.execute("UPDATE factors SET status=?, score=NULL, last_eval_at=NULL WHERE name=?",
                        (status, name))


# ══════════════════ 1. 增量挑选（age filter） ══════════════════
def t_incremental():
    print("\n1 · 增量挑选：只评「未评过 / 已过期」的因子")
    reg = _mkreg()
    _mk(reg, "fresh_1", "active", 1)          # 1 天前评过 → 跳过
    _mk(reg, "fresh_2", "candidate", 6)       # 6 天前 → 跳过（窗口 7 天）
    _mk(reg, "stale_1", "active", 30)         # 30 天前 → 该评
    _mk(reg, "never_1", "candidate", None)    # 从未评估 → 该评
    _mk(reg, "locked_1", "candidate", None, locked=True)   # 人工锁定 → 永不自动评
    _mk(reg, "retired_1", "retired", None)    # retired 不在池内 → 不评

    todo, fresh, locked = lc.pending_factors(reg, max_age_days=7)
    tn = sorted(f["name"] for f in todo)
    check("待评 = 从未评估 + 已过期（2 个）", tn == ["never_1", "stale_1"], tn)
    check("窗口内已评的被跳过（2 个）", sorted(fresh) == ["fresh_1", "fresh_2"], sorted(fresh))
    check("人工锁定被排除且单独报出", locked == ["locked_1"], locked)
    check("retired 不在评估池内", "retired_1" not in tn + sorted(fresh), tn)

    # 窗口边界：把窗口调到 5 天 → 6 天前的那个也该评
    todo5, fresh5, _ = lc.pending_factors(reg, max_age_days=5)
    check("窗口=5 天时 6 天前的进入待评", "fresh_2" in [f["name"] for f in todo5],
          [f["name"] for f in todo5])
    check("窗口收窄后跳过数减少", len(fresh5) < len(fresh), (len(fresh5), len(fresh)))

    # 从未评估（last_eval_at NULL）必须被视为待评，而不是"新鲜"
    check("NULL last_eval_at 视为待评（不是新鲜）", "never_1" in tn, tn)
    # 脏时间戳不该让因子永远豁免
    with __import__("sqlite3").connect(str(reg.db_path)) as con:
        con.execute("UPDATE factors SET last_eval_at='garbage' WHERE name='fresh_1'")
    t2, f2, _ = lc.pending_factors(reg, max_age_days=7)
    check("脏 last_eval_at 解析失败 → 仍进待评（不会被永久豁免）",
          "fresh_1" in [f["name"] for f in t2], sorted(f2))


# ══════════════════ 2. 单轮上限（保证一轮跑完） ══════════════════
def t_cap():
    print("\n2 · 单轮上限：积压时分多轮消化，任一轮都能收口")
    reg = _mkreg()
    for i in range(12):
        _mk(reg, "f%02d" % i, "candidate", None)
    todo, _, _ = lc.pending_factors(reg, max_age_days=7)
    check("12 个从未评估 ⇒ 全部待评", len(todo) == 12, len(todo))

    # 桩掉批量评估（不起子进程），只验证 evaluate_pool 的分派与上限。
    # ★桩必须像真实现一样**回写 last_eval_at**，否则第二轮会重复选中同一批，
    #   那是桩的语义错、不是被测代码的错（首版就踩了这个假失败）。
    calls = []
    real_batch = lc.evaluate_cross_sectional_batch

    def _stub_batch(reg_, names, batch_size=None):
        calls.append(list(names))
        for n in names:
            reg_.update_score(n, 70.0, status="active", detail={"stub": True})
        return [{"name": n, "score": 70.0, "status": "active", "ok": True} for n in names]

    lc.evaluate_cross_sectional_batch = _stub_batch
    try:
        r1 = lc.evaluate_pool(reg, max_per_round=5)
        check("上限 5 ⇒ 本轮只评 5 个", len(r1) == 5, len(r1))
        check("子进程调用只发生 1 次（批量为一批）", len(calls) == 1, calls)
        r2 = lc.evaluate_pool(reg, max_per_round=5)
        check("第二轮评的是**另外** 5 个（不重复、队列在推进）",
              len(r2) == 5 and not (set(x["name"] for x in r1) & set(x["name"] for x in r2)),
              ([x["name"] for x in r1], [x["name"] for x in r2]))
        r3 = lc.evaluate_pool(reg, max_per_round=5)
        check("第三轮评掉剩下 2 个", len(r3) == 2, len(r3))
        r4 = lc.evaluate_pool(reg, max_per_round=5)
        check("三轮后队列排空（已回写的被增量窗口挡住）", len(r4) == 0, len(r4))
        check("三轮共评 12 个、无重复",
              len({x["name"] for x in r1 + r2 + r3}) == 12,
              len({x["name"] for x in r1 + r2 + r3}))
    finally:
        lc.evaluate_cross_sectional_batch = real_batch


# ══════════════════ 2b. 评不出的因子必须退避、不得饿死队列 ══════════════════
def t_backoff():
    print("\n2b · 退避：取不到分的因子不再霸占队首（首版真缺陷，被测试抓出）")
    reg = _mkreg()
    for i in range(6):
        _mk(reg, "z%02d" % i, "candidate", None)
    real_batch, real_read = lc.evaluate_cross_sectional_batch, lc._read_eval_cards
    import subprocess as _sp
    real_run = _sp.run
    _sp.run = lambda *a, **k: type("R", (), {"stdout": "", "stderr": "", "returncode": 0})()
    # 让 z00/z01 两种都"取不到分"（模拟未注册因子）
    lc._read_eval_cards = lambda: {"z02": {"scorecard": {"score": 80.0}}}
    try:
        rows = lc.evaluate_cross_sectional_batch(reg, ["z00", "z01", "z02"], batch_size=3)
    finally:
        lc._read_eval_cards, _sp.run = real_read, real_run
    check("z00/z01 无分 → ok=False", [r["ok"] for r in rows[:2]] == [False, False], rows)
    check("无分因子的 last_eval_at 仍为空（不谎报已评估）",
          (reg.get("z00") or {}).get("last_eval_at") is None, (reg.get("z00") or {}).get("last_eval_at"))
    check("无分因子已记 last_attempt_at（退避留痕）",
          bool((reg.get("z00") or {}).get("last_attempt_at")), reg.get("z00"))
    check("有分因子正常落库", (reg.get("z02") or {}).get("score") == 80.0)

    # 关键断言：退避后，评不出的因子**不再入选** ⇒ 后面的因子能排到队首
    todo, fresh, _ = lc.pending_factors(reg, max_age_days=7)
    tn = [f["name"] for f in todo]
    check("评不出的 z00/z01 已退出本轮队列", "z00" not in tn and "z01" not in tn, tn)
    check("原先排在其后的因子得以进入队列", "z03" in tn and "z04" in tn, tn)
    check("退避不是永久丢弃：窗口过后会重试",
          "z00" in [f["name"] for f in lc.pending_factors(reg, max_age_days=0)[0]],
          lc.pending_factors(reg, max_age_days=0)[0][:3])


# ══════════════════ 3. 评分卡解析与回写（不臆造） ══════════════════
def t_scorecard():
    print("\n3 · 评分卡解析/回写：取不到分就不写分（不臆造、不误判 retired）")
    # 真实样例形状（factor_evaluator 写出的 scores 结构）
    cards = {
        "a_big": {"scorecard": {"score": 72.5, "verdict": "强有效"}},
        "b_mid": {"scorecard": {"score": 50.2, "verdict": "弱有效"}},
        "c_low": {"scorecard": {"score": 12.0, "verdict": "无效"}},
        "d_flat": {"score": 61.0},
        "e_none": {"scorecard": {"verdict": "无数据"}},
    }
    check("_score_of 取 scorecard.score", lc._score_of(cards["a_big"]) == 72.5)
    check("_score_of 兼容顶层 score", lc._score_of(cards["d_flat"]) == 61.0)
    check("_score_of 无分数 → None（不臆造 0）", lc._score_of(cards["e_none"]) is None,
          lc._score_of(cards["e_none"]))
    check("_score_of 非 dict → None", lc._score_of(None) is None)

    cfg = lc._eval_cfg()
    check("缺省阈值 active=65 / candidate=40", cfg["score_active"] == 65 and cfg["score_candidate"] == 40,
          (cfg["score_active"], cfg["score_candidate"]))

    # 回写路径（桩掉 subprocess + 桩掉读卡）
    reg = _mkreg()
    for n in ("a_big", "b_mid", "c_low", "e_none"):
        _mk(reg, n, "candidate", None)
    import subprocess as _sp
    real_run, real_read = _sp.run, lc._read_eval_cards
    lc._read_eval_cards = lambda: cards
    _sp.run = lambda *a, **k: type("R", (), {"stdout": "", "stderr": "", "returncode": 0})()
    try:
        rows = lc.evaluate_cross_sectional_batch(reg, ["a_big", "b_mid", "c_low", "e_none"], batch_size=4)
    finally:
        lc._read_eval_cards, _sp.run = real_read, real_run
    got = {r["name"]: (r["score"], r["status"], r["ok"]) for r in rows}
    check("a_big 72.5 → active", got["a_big"] == (72.5, "active", True), got.get("a_big"))
    check("b_mid 50.2 → candidate", got["b_mid"] == (50.2, "candidate", True), got.get("b_mid"))
    check("c_low 12 → retired", got["c_low"] == (12.0, "retired", True), got.get("c_low"))
    check("e_none 无分 ⇒ ok=False 且**不写分**", got["e_none"][2] is False and got["e_none"][0] is None,
          got.get("e_none"))
    check("无分因子的 registry 分数未被写成 0",
          (reg.get("e_none") or {}).get("score") is None, (reg.get("e_none") or {}).get("score"))
    check("有分因子已落库且带评分卡明细",
          (reg.get("a_big") or {}).get("score") == 72.5
          and bool((reg.get("a_big") or {}).get("last_eval_detail")), reg.get("a_big"))

    # 批次异常：整批跳过且不写分（不把异常当"失效"）
    reg2 = _mkreg()
    _mk(reg2, "x1", "candidate", None)
    real_run2 = _sp.run

    def _boom(*a, **k):
        raise RuntimeError("模拟子进程崩溃")

    _sp.run = _boom
    try:
        rows2 = lc.evaluate_cross_sectional_batch(reg2, ["x1"], batch_size=1)
    finally:
        _sp.run = real_run2
    check("批次异常 ⇒ ok=False 且不写分（不误判 retired）",
          rows2[0]["ok"] is False and (reg2.get("x1") or {}).get("score") is None, rows2)


# ══════════════════ 4. 配置来源与健壮性 ══════════════════
def t_cfg():
    print("\n4 · 配置：params.yaml::factor_pool 生效，坏文件回退不崩")
    cfg = lc._eval_cfg()
    check("生效配置含全部 6 个键",
          set(cfg) == {"max_age_days", "max_per_round", "batch_size", "sample_limit",
                       "score_active", "score_candidate"}, cfg)
    check("生产 params.yaml 已写入 factor_pool（非仅 .example）",
          (BASE / "config" / "params.yaml").read_text(encoding="utf-8").find("factor_pool:") >= 0)
    check(".example 同步提供（开源包要求）",
          (BASE / "config" / "params.yaml.example").read_text(encoding="utf-8").find("factor_pool:") >= 0)
    # max_per_round 必须是正整数，否则'上限'失效（会把整轮拖长）
    check("max_per_round 为正整数", isinstance(cfg["max_per_round"], int) and cfg["max_per_round"] > 0, cfg)
    check("max_age_days 为正整数", isinstance(cfg["max_age_days"], int) and cfg["max_age_days"] > 0, cfg)
    check("batch_size ≤ max_per_round（否则单批装不下上限）",
          cfg["batch_size"] <= cfg["max_per_round"], (cfg["batch_size"], cfg["max_per_round"]))
    # ★单轮必须能收口：实测「面板 ~4.7 分钟/批 + 可评估因子 ≥40 分钟/个」，
    #   而 dev_auto 是 4 小时触发（前面还有最长 ~65 分钟的数据审计）⇒ 因子评估预算应 ≲60 分钟。
    _worst_min = ((cfg["max_per_round"] + cfg["batch_size"] - 1) // cfg["batch_size"]) * 4.7 \
        + cfg["max_per_round"] * 40.0
    check("最坏单轮评估耗时 ≤ 60 分钟（保证 4h 触发的一轮能收口）",
          _worst_min <= 60.0, "预计 %.0f 分钟（max_per_round=%d）" % (_worst_min, cfg["max_per_round"]))
    check("sample_limit 缺省为 0（不改变既有评分口径）", cfg["sample_limit"] == 0, cfg["sample_limit"])


def main():
    print("因子池评估「增量 + 批量」回归")
    for fn in (t_incremental, t_cap, t_backoff, t_scorecard, t_cfg):
        fn()
    print("\n" + "═" * 62)
    print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
    for f in FAILS:
        print("  ✗ %s  %s" % f)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
