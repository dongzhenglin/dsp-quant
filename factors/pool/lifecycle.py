# -*- coding: utf-8 -*-
"""factors/pool/lifecycle.py — 因子池生命周期驱动（挖→抓→测 闭环调度）

职责：把因子池变成"动态变化"的活系统：
  1. 挖（ingest）   ：注册新候选因子（研究巡航发现 / EPU 族批量注册）
  2. 抓（fetch）    ：刷新因子数据（EPU 数据源更新、未来扩展更多源）
  3. 测（evaluate） ：按 kind 分流评估：
                        cross_sectional → validation/factor_evaluator（8 维体检）
                        time_series     → factors/pool/eval_ts（时序评估器）
  4. 决（adjudicate）：评分 → active/candidate/retired 状态流转；active 因子进入 monitoring
                      定期重评，漂移/失效 → retired
  5. 报（report）   ：因子池状态报告（report/factor_pool_report.md + .json）

接入：dev_auto run_update 每轮调用 evaluate_pool()（新候选评估 + active 因子巡检）；
      params.yaml factor_pool 段控制阈值。

用法：
  python factors/pool/lifecycle.py --register-epu   # 注册 EPU 因子族（6 个）
  python factors/pool/lifecycle.py --evaluate        # 测评全部候选/active 因子
  python factors/pool/lifecycle.py --report          # 出因子池报告
  python factors/pool/lifecycle.py --status          # 查看池状态
"""
import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent.parent

# ★2026-09-13：子步骤解释器必须优先仓库自带 Python（系统 Python 常无 numpy/pandas
#   → 子步骤全崩、产物全空；见 data/py_runtime.py 记载的 2026-09-12 事故）。
try:
    from data.py_runtime import repo_python as _repo_python
    PY = _repo_python()
except Exception:
    PY = sys.executable
sys.path.insert(0, str(BASE))

from factors.pool.registry import FactorRegistry
from factors.pool.eval_ts import evaluate_time_series, market_monthly_returns, THRESHOLDS

OUT_DIR = BASE / "report"


# ---------- 挖：注册 ----------
def register_epu_family(reg: FactorRegistry):
    """批量注册 EPU 政策因子族（元数据来自 factors/policy/epu_factors.EPU_FAMILY）"""
    from factors.policy.epu_factors import EPU_FAMILY
    n_new = n_exist = 0
    for name, meta in EPU_FAMILY.items():
        created = reg.register(
            name=name, family="政策", kind=meta["kind"], source=meta["source"],
            freq=meta["freq"], direction=1, note=meta["desc"])
        n_new += created
        n_exist += not created
    print(f"EPU 因子族注册完成: 新建 {n_new} / 已存在 {n_exist}")


def register_alpha191_family(reg: FactorRegistry):
    """批量注册国泰君安 Alpha191 因子族（元数据来自 config/alpha191_factors.yaml）

    规则：只注册**本地可算**因子（缺口因子如 alpha030/alpha143 不注册，避免"池里有、算不出"）；
      一律以 candidate 状态入池  未过九步验证链，不得 active（AGENTS.md：入池需验证链）。
      direction 取自目录（None=未评估  记 0，表示"方向未定、不得直接接入策略"）。
    """
    from factors.alpha191 import engine as a191
    cat = a191.load_catalog()
    n_new = n_exist = n_skip = 0
    for fid, rec in sorted(cat.items()):
        if not rec["computable"]:
            n_skip += 1
            continue
        note = f"GTJA Alpha191 #{fid.split('_')[-1]} | {rec['formula'][:120]}"
        if rec.get("note"):
            note += f" | {rec['note'][:120]}"
        created = reg.register(
            name=fid, family=rec["family"], kind="cross_sectional", source=rec["source"],
            freq="daily", direction=int(rec["direction"] or 0), note=note)
        n_new += created
        n_exist += not created
    print(f"Alpha191 因子族注册完成: 新建 {n_new} / 已存在 {n_exist} / 跳过缺口 {n_skip}")


def register_classic_family(reg: FactorRegistry):
    """★2026-09-15 体检补齐：注册**经典技术指标池**（factors/classic_indicators.CLASSIC_FACTORS）。

    为什么补：该族（MACD/KDJ/RSI/布林/均线/ROC/W%R/CCI/MA200）此前**只算不评**——
    classic_indicators.compute_all 仅供策略参考，从未入池，因此因子页上它们既无分类、
    也无方向/ICIR/状态/用途（体检口径下的"缺失"）。纳入注册表后走同一条评估链
    （data/build_factor_lifecycle.py 已支持该族取数），补齐分类/方向/ICIR/状态/用途。

    方向来自 CLASSIC_FACTORS 的**明示方向**（+1 正用 / -1 反用，见该文件注释），
    属定义级事实而非拟合；状态一律 candidate —— 未过九步验证链不得 active。
    """
    from factors.classic_indicators import CLASSIC_FACTORS
    n_new = n_exist = 0
    for name, (fn, direction, desc) in CLASSIC_FACTORS.items():
        created = reg.register(
            name=name, family="经典指标", kind="cross_sectional",
            source="factors/classic_indicators.py", freq="daily",
            direction=int(direction), note=f"经典技术指标 | {desc}")
        n_new += created
        n_exist += not created
    print(f"经典指标族注册完成: 新建 {n_new} / 已存在 {n_exist}（共 {len(CLASSIC_FACTORS)} 个）")


def register_ext_contract_family(reg: FactorRegistry):
    """★2026-09-15：注册**外部契约名的本地同义实现**（factors/ext_contract_factors.FACTORS）。

    为什么补：因子页「当前因子」里有 78 个外部契约名（供应商交付名）本机无值 → 风控层体检状态
    空白。其中定义明确、本地 bars.db 可算的价量类，按公开标准定义实现一份并入池，使其走同一条
    评估链（build_factor_lifecycle → publish_factorpool）产出六态状态。

    纪律：① 只注册**定义明确**者（公式/参数写进 note）；定义存疑者不注册，保留「未体检」。
         ② 方向来自该模块披露的依据（引用本仓库 A 股实证），状态一律 candidate。
    """
    from factors.ext_contract_factors import FACTORS as EXT_FACTORS, note_of
    from factors.ext_fundamental_factors import FACTORS as EXT_FUND, note_of as fund_note_of
    from factors.ext_event_factors import FACTORS as EXT_EVENT, note_of as event_note_of
    from factors.ext_market_data_factors import FACTORS as EXT_MD, note_of as md_note_of
    # ★2026-09-17：lake 数据接入（config/lake_factors.yaml，方向为本机实测 RankIC 符号）
    try:
        from factors.ext_lake_factors import FACTORS as EXT_LAKE, note_of as lake_note_of
    except Exception:
        EXT_LAKE, lake_note_of = {}, (lambda n: "")       # lake 缺失不拖垮注册
    try:
        from factors.signal_family import signal_family_of
    except Exception:
        signal_family_of = lambda n: ""          # noqa: E731
    n_new = n_exist = 0
    _all = ([(k, v, note_of, "factors/ext_contract_factors.py（外部契约名本地同义实现）")
             for k, v in EXT_FACTORS.items()] +
            [(k, v, fund_note_of, "factors/ext_fundamental_factors.py（外部契约名本地同义实现）")
             for k, v in EXT_FUND.items()] +
            [(k, v, event_note_of, "factors/ext_event_factors.py（外部契约名本地同义实现）")
             for k, v in EXT_EVENT.items()] +
            [(k, v, md_note_of, "factors/ext_market_data_factors.py（新数据源本地实现）")
             for k, v in EXT_MD.items()] +
            [(k, v, lake_note_of, "factors/ext_lake_factors.py（lake 数据接入）")
             for k, v in EXT_LAKE.items()])
    for name, meta, note_fn, src in _all:
        # 族名：优先用因子自带维度（lake 因子在 YAML 声明 dim），否则回退到信号族归类/量价
        fam = meta.get("dim") or signal_family_of(name) or "量价"
        created = reg.register(
            name=name, family=fam, kind="cross_sectional",
            source=src, freq="daily", direction=int(meta.get("direction") or 0), note=note_fn(name))
        n_new += created
        n_exist += not created
    print(f"外部契约名本地实现注册完成: 新建 {n_new} / 已存在 {n_exist}"
          f"（价量 {len(EXT_FACTORS)} + 基本面 {len(EXT_FUND)} + 事件/行业 {len(EXT_EVENT)}"
          f" + 新数据源 {len(EXT_MD)} + lake {len(EXT_LAKE)}）")


def register_ext_gitcn_family(reg: FactorRegistry):
    """★2026-10-02：注册 **gitcn.org 收录项目导入的因子**（config/ext_gitcn_factors.yaml）。

    为什么补：这 16 条此前只做了 DB 登记、**没有任何注册/求值入口**（独立复核 task-4 的 P2），
    在因子池/体检/生命周期里永远拿不到 ICIR、状态不推进。此处并入与其它 ext_* 族同一条评估链。

    纪律：① 只注册 status!=needs_extra 者；needs_extra（实现/数据未收敛）**不注册**，
             避免用不可信方向参与体检；② 方向取 YAML 的**本机实测** direction（null→0 未定）。
    """
    from factors.ext_gitcn_factors import load_catalog
    cat = load_catalog(force=True)
    n_new = n_exist = n_skip = 0
    for name, meta in cat.items():
        if (meta.get("status") or "") == "needs_extra":
            n_skip += 1
            continue
        ev = (meta.get("evidence") or "").strip()
        note = (" | ".join(x for x in [
            "来源 gitcn.org 收录项目导入（config/ext_gitcn_factors.yaml）",
            "定义 %s" % (meta.get("cn") or ""),
            "出处 %s" % (meta.get("src") or ""),
            ev,
        ] if x))
        created = reg.register(
            name=name, family=meta.get("family") or "量价", kind="cross_sectional",
            source="factors/ext_gitcn_factors.py（gitcn.org 收录项目导入）",
            freq="daily", direction=int(meta.get("direction") or 0), note=note)
        n_new += created
        n_exist += not created
    print(f"gitcn.org 导入族注册完成: 新建 {n_new} / 已存在 {n_exist} / 跳过 needs_extra {n_skip}")


def register_alt_family(reg: FactorRegistry):
    """★2026-09-15 体检补齐：注册**另类数据族**（factors/alt_data_factors.FACTORS）全量。

    为什么补：该族 7 个里只有 4 个进了注册表——alt_data_factors.py --register 只写入
    「过了 IC/ICIR/LS 门槛」的因子，lhb_net_buy_ratio_20 / _5 / sector_lag_ret_5 因未过门槛
    **连元数据都没进池**，于是因子页上查无此因子（分类/方向/状态/用途全缺）。
    入池 ≠ 可用：这里只补元数据（family/direction/cn/logic），状态一律 candidate，
    强弱由风控层六态体检裁决（不达门槛就如实标 弱有效/失效/衰减）。
    """
    from factors.alt_data_factors import FACTORS
    n_new = n_exist = 0
    for name, meta in FACTORS.items():
        created = reg.register(
            name=name, family=meta.get("family") or "其他", kind="cross_sectional",
            source=f"factors/alt_data_factors.py（{meta.get('cn', '')}）", freq="daily",
            direction=int(meta.get("direction") or 0), note=meta.get("logic") or "")
        n_new += created
        n_exist += not created
    print(f"另类数据族注册完成: 新建 {n_new} / 已存在 {n_exist}（共 {len(FACTORS)} 个）")


# ---------- 抓：数据刷新 ----------
def fetch_policy_data():
    """刷新政策类因子数据（EPU FRED 全量重下，量小）"""
    from factors.policy.epu_fetcher import init_db, sync
    con = init_db()
    n = sync(con)
    con.close()
    print(f"EPU 数据刷新: {n} 条")
    return n


# ---------- 测：评估 ----------
def _eval_time_series_factor(name: str) -> dict:
    from factors.policy.epu_factors import get_factor
    series = get_factor(name, start="2015-01")
    mkt = market_monthly_returns()
    return evaluate_time_series(name, series, mkt)


def evaluate_factor(reg: FactorRegistry, f: dict) -> dict:
    """单因子评估 → 评分卡 → 状态流转"""
    kind = f["kind"]
    if kind == "time_series":
        res = _eval_time_series_factor(f["name"])
        status = res["status"]  # active/candidate/retired
        reg.update_score(f["name"], res["score"], status=status, detail=res)
        return res
    # cross_sectional：调 factor_evaluator（8 维体检）——通过子进程避免污染主进程
    import subprocess
    r = subprocess.run(
        [PY, "-X", "utf8", str(BASE / "validation" / "factor_evaluator.py"),
         "--factors", f["name"]],
        capture_output=True, text=True, timeout=1800, encoding="utf-8", errors="replace")
    out = (r.stdout or "")[-2000:]
    # 解析评分（factor_evaluator 打印 "  评分 72.5 ｜ 强有效 ｜ 主权重"；兼容 "score: 72.5"）
    score = None
    for line in out.splitlines():
        if "评分" in line or "score" in line.lower() or "总评" in line:
            seg = line
            for sep in ("评分", "总评", "score", "SCORE", "Score", ":"):
                if sep in seg:
                    seg = seg.split(sep, 1)[1]
                    break
            for _t in seg.strip().replace("｜", " ").split():
                try:
                    score = float(_t.split("/")[0].replace("分", ""))
                    break
                except ValueError:
                    continue
            if score is not None:
                break
    if score is None:
        # ★2026-09-14：解析不到评分（如因子不在 FACTOR_FUNCS → "未注册，跳过"）→ 只返回 detail，
        #   不再把状态打成 retired（避免把"未评估"误判为"失效"）。
        #   Alpha191 全字段因子请用 validation/evaluate_alpha191.py 批量评估。
        return {"stdout_tail": out, "score_parsed": None,
                "note": "未解析到评分（因子可能不在 FACTOR_FUNCS）"}
    status = "active" if score >= 65 else ("candidate" if score >= 40 else "retired")
    detail = {"stdout_tail": out, "score_parsed": score}
    reg.update_score(f["name"], score, status=status, detail=detail)
    return detail


# ★2026-10-05 增量 + 批量重写（修两个实测缺陷）
# ─────────────────────────────────────────────────────────────────────────────
# 缺陷 A【单轮 ~20 小时跑不完 ⇒ 调度器永远追不上】
#   原 evaluate_pool 对**全部** candidate/active/monitoring 因子**逐个** fork 一个
#   validation/factor_evaluator.py 子进程，而该子进程每次都要重建整套面板
#   （实测常驻 777 MB、单因子 ~240s）⇒ 实测 301 个因子 ≈ **20 小时**。
#   而 dev_auto 是**每 4 小时**触发（且该步在「全站健康扫描」**之前**）⇒ 健康扫描永远轮不到，
#   门户「系统健康」因此长期显示陈旧报告（2026-10-05 用户报障的最终根因）。
# 缺陷 B【逐因子调用把评估报告踩成空】
#   factor_evaluator 的产物是**固定名**（output/因子评估报告.md + output/factor_evaluations.json），
#   逐因子调用 ⇒ 每次 call 都整文件覆盖 ⇒ 最终只剩"最后一个因子"，实测被压成 **2 字节 `{}`**。
# 修法（两条互补，缺一不可）
#   ① **增量**：只评 `last_eval_at` 缺失、或距今 ≥ `max_age_days` 的因子（人工 locked 永不自动评）；
#   ② **批量**：cross_sectional 因子**一次子进程评一批**（`factor_evaluator.py --factors a,b,c`，
#      该 CLI 本就支持"逗号分隔"且**面板只加载一次**）⇒ 共享面板加载，实测 ~240s → **~95s/因子**；
#      并按**批**读回 factor_evaluations.json ⇒ 每批整文件写入，**不再逐因子互踩**。
#   ★另加 `max_per_round` 单轮上限：有 143 个因子 `last_eval_at IS NULL`（历史积压），
#     一次性评会再次拖长单轮 ⇒ 按上限分批消化，**保证任一轮都能跑完**（这是 4h 触发的前提）。
#   全部阈值走 `config/params.yaml::factor_pool`（AGENTS.md 铁律 2：会变的数字不写死），缺失回退缺省。
#
# ★缺省值怎么定的（2026-10-05 实测，别凭感觉改）：
#   · 面板加载：~4.7 分钟（**每个评估器子进程都要付一次**，这就是"逐因子 fork"最贵的地方）；
#   · 单个**可评估**因子：再花 **≥40 分钟**（800 只样本 × 1880 交易日 × IC/分层/衰减(4 个 horizon)/分池/时序）；
#   · 单个**不可评估**因子：加载后**秒级跳过**（但照样付了那次面板加载）。
#   ⇒ 单轮成本 ≈ 批次数 × 4.7 分钟 + 可评估个数 × 40 分钟。
#   为让"4 小时触发"的一轮**必然收口**，缺省取最保守的 `max_per_round=1`（≈45 分钟/轮）。
#   若要提高吞吐，先看清上面这条成本式，再配合 `sample_limit`（快速模式）一起调。
_EVAL_DEFAULTS = {"max_age_days": 7, "max_per_round": 1, "batch_size": 1,
                  "sample_limit": 0, "score_active": 65, "score_candidate": 40}


def _eval_cfg() -> dict:
    """读 config/params.yaml → factor_pool；缺失/坏文件一律回退缺省，绝不抛异常。"""
    cfg = dict(_EVAL_DEFAULTS)
    try:
        import yaml
        p = BASE / "config" / "params.yaml"
        if p.exists():
            d = (yaml.safe_load(p.read_text(encoding="utf-8")) or {}).get("factor_pool") or {}
            for k in list(cfg):
                if d.get(k) is not None:
                    cfg[k] = int(d[k])
    except Exception:
        pass
    return cfg


def _age_days(ts):
    """`last_eval_at`（'%Y-%m-%d %H:%M:%S'）→ 距今年数（天）；解析不了 → None（视为待评估）。"""
    if not ts:
        return None
    try:
        return (datetime.now() - datetime.strptime(str(ts)[:19], "%Y-%m-%d %H:%M:%S")).total_seconds() / 86400.0
    except Exception:
        return None


def pending_factors(reg: FactorRegistry, only_candidate=False, max_age_days=None) -> tuple:
    """挑出本轮该评的因子。返回 (todo, fresh_names, locked_names)。

    `todo`    = status ∈ (candidate, active, monitoring) 且**非 locked** 且
                年龄 ≥ max_age_days，其中**年龄 = `COALESCE(last_eval_at, last_attempt_at)`**
                （缺失 → 视为待评）
    `fresh`   = 在窗口内已评过/已尝试过、本轮跳过的（增量省下来的）
    `locked`  = 人工裁决锁定（永不自动评估）

    ★为什么用 COALESCE：评估器对"取不到分"的因子**有意不写分**（不误判 retired），
    若只看 `last_eval_at`，这些因子会**永远排在队首**并把 `max_per_round` 吃光，
    导致后面的因子**永远轮不到**（队列饥饿）。`last_attempt_at` 让失败也退避一个窗口。
    """
    cfg = _eval_cfg()
    if max_age_days is None:
        max_age_days = cfg["max_age_days"]
    pool = reg.list_factors(status="candidate") if only_candidate else \
        [f for f in reg.list_factors() if f["status"] in ("candidate", "active", "monitoring")]
    locked = [f["name"] for f in pool if f.get("locked")]
    todo, fresh = [], []
    for f in pool:
        if f.get("locked"):
            continue
        ts = f.get("last_eval_at") or f.get("last_attempt_at")
        ad = _age_days(ts)
        if ad is None or ad >= max_age_days:
            todo.append(f)
        else:
            fresh.append(f["name"])
    return todo, fresh, locked


def _read_eval_cards() -> dict:
    """读回 factor_evaluator 的评分卡产物（固定名，按批整文件写入）。"""
    try:
        p = BASE / "output" / "factor_evaluations.json"
        d = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _score_of(card):
    """从评分卡取分数（兼容 scorecard.score / score / scorecard.total）；取不到 → None（不臆造）。"""
    if not isinstance(card, dict):
        return None
    for path in (("scorecard", "score"), ("score",), ("scorecard", "total")):
        cur, ok = card, True
        for k in path:
            if isinstance(cur, dict) and k in cur:
                cur = cur[k]
            else:
                ok = False
                break
        if ok and isinstance(cur, (int, float)):
            return float(cur)
    return None


def evaluate_cross_sectional_batch(reg: FactorRegistry, names: list, batch_size=None) -> list:
    """★批量评估 cross_sectional 因子：每 `batch_size` 个因子起**一个**子进程（共享面板加载）。

    评分来源 = 子进程写出的 `output/factor_evaluations.json`（**按批整文件读取**，
    比刮 stdout 稳，且能把整张评分卡存进 `last_eval_detail`）。
    取不到分数的因子**如实记 ok=False、不写分**（不臆造、不误判成 retired）。
    """
    import subprocess
    cfg = _eval_cfg()
    bs = max(1, int(batch_size or cfg["batch_size"]))
    rows = []
    for i in range(0, len(names), bs):
        chunk = names[i:i + bs]
        print(f"\n── 批量评估 {i + 1}~{i + len(chunk)}/{len(names)}：{', '.join(chunk)}")
        cmd = [PY, "-X", "utf8", str(BASE / "validation" / "factor_evaluator.py"),
               "--factors", ",".join(chunk)]
        # ★可选快速模式（法：默认 0=不限制，保持与既有评分口径一致；
        #   调大吞吐前先确认"少样本评分"是否可接受——它会改变评分口径，属因子所有者决策）
        if int(cfg.get("sample_limit") or 0) > 0:
            cmd += ["--limit", str(int(cfg["sample_limit"]))]
        try:
            subprocess.run(cmd, capture_output=True, text=True, timeout=7200,
                           encoding="utf-8", errors="replace")
        except Exception as e:
            print(f"  批次异常（该批 {len(chunk)} 个跳过、不写分）：{e}")
            for nm in chunk:
                reg.mark_attempt(nm)      # ★退避：失败也留痕，避免永远霸占队首
                rows.append({"name": nm, "score": None, "status": None, "ok": False, "note": f"批次异常 {e}"})
            continue
        cards = _read_eval_cards()
        for nm in chunk:
            sc = _score_of(cards.get(nm))
            if sc is None:
                reg.mark_attempt(nm)      # ★退避：本轮评不出 ⇒ 一个窗口后再试（不静默丢弃）
                rows.append({"name": nm, "score": None, "status": None, "ok": False,
                             "note": "评分卡未含该因子（未注册 / 评估失败）"})
                continue
            status = ("active" if sc >= cfg["score_active"]
                      else ("candidate" if sc >= cfg["score_candidate"] else "retired"))
            reg.update_score(nm, sc, status=status, detail={"scorecard": cards.get(nm)})
            print(f"  {nm}: {sc} → {status}")
            rows.append({"name": nm, "score": sc, "status": status, "ok": True})
    return rows


def evaluate_pool(reg: FactorRegistry, only_candidate=False, max_age_days=None,
                  max_per_round=None, force=False) -> list:
    """★增量 + 批量评估（2026-10-05 重写，见本节顶部缺陷 A/B 说明）。

    增量：只评 `last_eval_at` 缺失/过期的因子（`max_age_days`）；
    批量：cross_sectional 一次子进程评一批（共享面板加载）；
    上限：`max_per_round` 限制单轮条数 ⇒ **保证一轮必然跑完**（历史积压分多轮消化）；
    锁定：`locked=True`（人工裁决）永不自动评估；
    `force=True`：忽略增量与上限做全量重评（★慎用：301 因子实测 ≈ 8 小时）。
    """
    cfg = _eval_cfg()
    if force:
        pool = reg.list_factors(status="candidate") if only_candidate else \
            [f for f in reg.list_factors() if f["status"] in ("candidate", "active", "monitoring")]
        locked = [f["name"] for f in pool if f.get("locked")]
        todo = [f for f in pool if not f.get("locked")]
        fresh = []
    else:
        todo, fresh, locked = pending_factors(reg, only_candidate, max_age_days)
    cap = max_per_round if max_per_round is not None else cfg["max_per_round"]
    deferred = 0
    if not force and cap and len(todo) > cap:
        deferred = len(todo) - cap
        todo = todo[:cap]
    ts_todo = [f for f in todo if f["kind"] == "time_series"]
    cs_todo = [f for f in todo if f["kind"] != "time_series"]
    print(f"待评估因子 {len(todo)} 个（time_series {len(ts_todo)} / cross_sectional {len(cs_todo)}）"
          + (f"；增量跳过 {len(fresh)} 个（{cfg['max_age_days']} 天内已评）" if fresh else "")
          + (f"；本轮上限 {cap}，顺延 {deferred} 个到下一轮" if deferred else "")
          + (f"；跳过人工锁定 {len(locked)} 个: {locked}" if locked else ""))
    if cs_todo:
        # ★成本预估（实测口径：面板 4.7 分钟/批 + 可评估因子 ≥40 分钟/个；仅提示，不阻塞）
        _nb = max(1, (len(cs_todo) + max(1, int(cfg["batch_size"])) - 1) // max(1, int(cfg["batch_size"])))
        print(f"  成本预估：{_nb} 批 × 4.7 分钟（面板）+ 可评估因子 × ~40 分钟"
              f"（不可评估的因子加载后秒级跳过，见 _EVAL_DEFAULTS 注释）")
    if not todo:
        print("本轮无需评估（全部在增量窗口内）")
        return []
    results = []
    for f in ts_todo:
        print(f"\n=== 评估 {f['name']} ({f['kind']}) ===")
        try:
            res = evaluate_factor(reg, f)
            print(f"  得分 {res['score']} → {res['status']} | IC_h1={res['ic_h1']} t={res['t_h1']} gap={res['gap_hl']}")
            results.append(res)
        except Exception as e:
            print(f"  评估失败: {e}")
    if cs_todo:
        results += evaluate_cross_sectional_batch(reg, [f["name"] for f in cs_todo])
    return results


# ---------- 报：报告 ----------
def write_report(reg: FactorRegistry, evaluate_results: list = None):
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    factors = reg.list_factors()
    stats = reg.stats()
    lines = [f"# 因子池报告 · {datetime.now():%Y-%m-%d %H:%M:%S}", "",
             f"**池规模**：{stats['total']} 个因子（{stats['by_kind']}）",
             f"**状态分布**：{stats['by_status']}", "",
             "## 活跃因子（active，可接入策略）", ""]
    for f in [x for x in factors if x["status"] == "active"]:
        lines.append(f"- **{f['name']}** [{f['kind']}] {f['source']} — score {f['score']}")
    lines += ["", "## 候选因子（candidate，观察中）", ""]
    for f in [x for x in factors if x["status"] == "candidate"]:
        lines.append(f"- {f['name']} [{f['kind']}] {f['source']} — score {f['score']}")
    lines += ["", "## 淘汰因子（retired）", ""]
    for f in [x for x in factors if x["status"] == "retired"]:
        lines.append(f"- {f['name']} — score {f['score']}（{f['note']}）")
    lines += ["", "---", "*因子池由 factors/pool/lifecycle.py 驱动（挖→抓→测→决→报），阈值见 params.yaml factor_pool 段*"]
    md_path = OUT_DIR / "factor_pool_report.md"
    md_path.write_text("\n".join(lines), encoding="utf-8")
    json_path = OUT_DIR / "factor_pool_report.json"
    json_path.write_text(json.dumps(
        {"ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "stats": stats,
         "factors": [{k: f[k] for k in ("name", "family", "kind", "status", "score", "source", "note")} for f in factors]},
        ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"报告: {md_path}\n      {json_path}")


def export_lifecycle() -> None:
    """2026-09-15：评估完成后自动接入「生命周期」数据（滚动 ICIR 月度时序）。

    因子页「生命周期」Tab 读 data/factorpool/output/ui_data/factor_lifecycle_*.json；
    内部因子池入池后该文件一直缺失  页面只显示「生命周期数据未接入」。
    这里调用 data/build_factor_lifecycle.py 生成，失败不影响评估主流程。
    """
    import subprocess
    print("\n[lifecycle] 生成滚动 ICIR 月度时序（因子页「生命周期」Tab）")
    try:
        r = subprocess.run([PY, "-X", "utf8", str(BASE / "data" / "build_factor_lifecycle.py")],
                           timeout=3600)
        if r.returncode != 0:
            print(f"[lifecycle] 导出返回码 {r.returncode}（可单独跑 data/build_factor_lifecycle.py 排查）")
    except Exception as e:
        print(f"[lifecycle] 导出失败（不影响评估）：{e}")


def export_corr() -> None:
    """2026-09-15：生成因子相关性矩阵（因子页「相关性」Tab 自动出热力图）。

    复用同一评估链（bars.db qfq、月末截面）逐月末算截面 Spearman 秩相关并取均值；
    默认只跑 active + 强因子（热力图 n DOM，全量 215 会卡浏览器）。"""
    import subprocess
    print("\n[corr] 生成因子相关性矩阵（因子页「相关性」Tab）")
    try:
        r = subprocess.run([PY, "-X", "utf8", str(BASE / "data" / "build_factor_corr.py")],
                           timeout=3600)
        if r.returncode != 0:
            print(f"[corr] 导出返回码 {r.returncode}（可单独跑 data/build_factor_corr.py 排查）")
    except Exception as e:
        print(f"[corr] 导出失败（不影响评估）：{e}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="因子池生命周期")
    ap.add_argument("--register-epu", action="store_true")
    ap.add_argument("--register-alpha191", action="store_true")
    ap.add_argument("--register-classic", action="store_true",
                    help="注册经典技术指标族（MACD/KDJ/RSI/布林/均线/ROC/W%%R/CCI/MA200）")
    ap.add_argument("--register-alt", action="store_true",
                    help="注册另类数据族全量元数据（龙虎榜/股东户数/量价背离/行业滞后）")
    ap.add_argument("--register-extcontract", action="store_true",
                    help="注册外部契约名的本地同义实现（价量类，定义明确者）")
    ap.add_argument("--register-gitcn", action="store_true",
                    help="注册 gitcn.org 收录项目导入的因子（config/ext_gitcn_factors.yaml；跳过 needs_extra）")
    ap.add_argument("--fetch", action="store_true")
    ap.add_argument("--evaluate", action="store_true",
                    help="增量测评（只评 last_eval_at 缺失/过期因子；批量调用评估器）")
    ap.add_argument("--force", action="store_true",
                    help="★配合 --evaluate：忽略增量窗口与单轮上限做全量重评（301 因子实测 ≈8 小时，慎用）")
    ap.add_argument("--max-age-days", type=int, default=None,
                    help="增量窗口（天）：last_eval_at 距今 ≥ 该值才重评；缺省取 config/params.yaml::factor_pool.max_age_days")
    ap.add_argument("--max-per-round", type=int, default=None,
                    help="单轮评估条数上限（保证一轮跑完，积压分多轮消化）；缺省取 params factor_pool.max_per_round")
    ap.add_argument("--lifecycle", action="store_true",
                    help="生成滚动 ICIR 月度时序（因子页「生命周期」Tab 自动出图）")
    ap.add_argument("--corr", action="store_true",
                    help="生成相关性矩阵（因子页「相关性」Tab 自动出热力图）")
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--status", action="store_true")
    args = ap.parse_args()

    reg = FactorRegistry()
    if args.register_epu:
        register_epu_family(reg)
    if args.register_alpha191:
        register_alpha191_family(reg)
    if args.register_classic:
        register_classic_family(reg)
    if args.register_alt:
        register_alt_family(reg)
    if args.register_extcontract:
        register_ext_contract_family(reg)
    if args.register_gitcn:
        register_ext_gitcn_family(reg)
    if args.fetch:
        fetch_policy_data()
    if args.evaluate:
        evaluate_pool(reg, max_age_days=args.max_age_days,
                      max_per_round=args.max_per_round, force=args.force)
        export_lifecycle()
        export_corr()
    if args.lifecycle:
        export_lifecycle()
    if args.corr:
        export_corr()
    if args.report:
        write_report(reg)
    if args.status:
        for f in reg.list_factors():
            print(f"  [{f['status']:9}] {f['name']:<18} {f['kind']:<16} score={f['score']}")
