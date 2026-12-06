# -*- coding: utf-8 -*-
r"""factors/factory/selftest.py — 因子工厂离线自检（不依赖行情库，可随时重跑）

覆盖 15 项（每项一条断言，全部为**实测式**自检，不是"看起来对"）：

| # | 检查 | 判据 |
|---|---|---|
| 1 | 词表装配 | 特征 ≥20、算子 ≥20（配置驱动装配成功） |
| 2 | 语法校验 | 合法式 True；栈不闭合/未知 token False |
| 3 | **三态返回** | 合法→ok；非法→syntax；特征缺矩阵→impl；常量→constant（四态可区分） |
| 4 | 可读式还原 | `to_prefix` 栈式还原与手工前缀式一致 |
| 5 | 严格掩码采样 | 500 条采样**全部合法**且长度 ≤ max_len |
| 6 | 文法保持变异 | 300 次变异 + 300 次交叉**产物全部合法**且不超长 |
| 7 | 叶子数恒等式 | 每条合法式：叶子数 = Σ(arity−1) + 1 |
| 8 | ICIR 向量化 | 因子=前瞻收益时 |RankIC| ≥ 0.99（口径正确性） |
| 9 | 去重闸门 | 候选=锚点自身时 |Spearman| ≥ 0.99 |
| 10 | 门槛键完整 | 8 个门槛键齐备（含 `worst_year_floor_pp`） |
| 11 | ★扩展域接线 | `extras` 启用项都在注册表且都声明 `source`+`unit`；未知名不崩 |
| 12 | ★叶子↔字段一致 | 启用叶子依赖的扩展字段必须在 `extras.enabled` 内（防"词表里写着、实际被静默跳过"） |
| 13 | ★同种子可复现 | 同 seed 的 30 条公式，在 **frozenset / 逆序 list / tuple** 三种输入下必须完全一致（防 `list(set)` 顺序随 PYTHONHASHSEED 漂移） |
| 14 | ★无死叶子 | "可用"叶子必须真有非空值，且不许有叶子以「全空」失败（防 `_safe_div` 的 Series 对齐坑） |
| 15 | ★needs ⊆ 面板字段 | 叶子的 `needs` 里不许出现**另一个叶子名**（如 `beta60`）——会被判"缺面板字段"静默跳过 |

用法：
    .venv\Scripts\python.exe -X utf8 factors\factory\selftest.py
退出码：0 = 全过；1 = 有失败项
"""
from __future__ import annotations

import random
import sys
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(BASE))

from factors.factory.features import build_features                          # noqa: E402
from factors.factory.ops import OP_REGISTRY                                  # noqa: E402
from factors.factory.panel import daily_rank_ic, rank, xs_corr               # noqa: E402
from factors.factory.vm import (crossover, execute, mutate, sample, spans,   # noqa: E402
                                to_prefix, validate)
from factors.factory.vocab import load_vocab                                 # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = ""):
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))


def synth_panel(n_days=320, n_stocks=12, seed=7) -> dict:
    """合成面板（含真实结构：个别股票有趋势/波动差异，保证截面上有信号）"""
    rng = np.random.default_rng(seed)
    dates = pd.date_range("2022-01-03", periods=n_days, freq="B")
    cols = [f"{i:06d}.SZ" for i in range(1, n_stocks + 1)]
    drift = np.linspace(-0.0006, 0.0009, n_stocks)
    vol = np.linspace(0.010, 0.028, n_stocks)
    rets = rng.normal(drift, vol, size=(n_days, n_stocks))
    close = 10 * np.cumprod(1 + rets, axis=0)
    panel = {}
    panel["close"] = pd.DataFrame(close, index=dates, columns=cols)
    panel["preclose"] = panel["close"].shift(1).fillna(panel["close"].iloc[0])
    panel["open"] = panel["preclose"] * (1 + rng.normal(0, 0.004, (n_days, n_stocks)))
    panel["high"] = np.maximum(panel["open"], panel["close"]) * (1 + abs(rng.normal(0, 0.005, (n_days, n_stocks))))
    panel["low"] = np.minimum(panel["open"], panel["close"]) * (1 - abs(rng.normal(0, 0.005, (n_days, n_stocks))))
    panel["volume"] = pd.DataFrame(rng.lognormal(13, 0.4, (n_days, n_stocks)), index=dates, columns=cols)
    panel["amount"] = panel["volume"] * panel["close"]
    panel["turn"] = pd.DataFrame(rng.lognormal(-1.2, 0.4, (n_days, n_stocks)), index=dates, columns=cols)
    panel["ret"] = panel["close"] / panel["preclose"] - 1
    panel["vwap"] = panel["amount"] / panel["volume"]
    return panel


def main() -> int:
    print("== 因子工厂自检 ==")
    v = load_vocab()
    check("1 词表装配", len(v.features) >= 20 and len(v.ops) >= 20,
          f"{len(v.features)} 特征 / {len(v.ops)} 算子；warnings={len(v.warnings)}")

    feats = set(v.features)
    ops = v.ops
    ok_f = ["ret20", "lowvol20", "SUB", "MA20"]
    bad_f = ["ret20", "lowvol20", "SUB", "MA20", "ADD"]        # 终态栈 = 2 ≠ 1
    unk_f = ["ret20", "NO_SUCH_OP", "ADD"]
    legal = validate(ok_f, feats, ops)
    illegal = validate(bad_f, feats, ops)
    unknown = validate(unk_f, feats, ops)
    check("2 语法校验", legal and not illegal and not unknown,
          f"合法={legal} 栈不闭合={illegal} 未知token={unknown}")

    panel = synth_panel()
    mats, failed = build_features(panel, sorted(feats))
    if len(mats) < 3:
        check("2b 合成面板特征", False, f"可用特征过少：{failed}")
        return 1
    v.features = {k: v.features[k] for k in mats if k in v.features}
    v.feature_names = frozenset(v.features)

    r_ok = execute(ok_f, v.feature_names, mats, ops)
    r_bad = execute(bad_f, v.feature_names, mats, ops)
    r_unk = execute(unk_f, v.feature_names, mats, ops)
    missing = dict(mats)
    gone = sorted(v.feature_names)[0]
    missing.pop(gone, None)
    r_impl = execute([gone], v.feature_names, missing, ops)
    const_panel = {"ret1": pd.DataFrame(1.0, index=panel["close"].index, columns=panel["close"].columns)}
    r_const = execute(["ret1"], {"ret1"}, const_panel, {})
    three = (r_ok["ok"] and r_bad.get("kind") == "syntax" and r_unk.get("kind") == "syntax"
             and r_impl.get("kind") == "impl" and r_const.get("kind") == "constant")
    check("3 三态返回（+常量/缺矩阵可区分）", three,
          f"ok={r_ok['ok']} syntax={r_bad.get('kind')}/{r_unk.get('kind')} "
          f"impl={r_impl.get('kind')} constant={r_const.get('kind')}")

    pre = to_prefix(ok_f, ops)
    check("4 可读式还原", pre == "MA20(SUB(ret20, lowvol20))", f"得到 {pre}")

    rng = random.Random(20261005)
    samples = []
    for _ in range(500):
        t = sample(rng, v.feature_names, ops, max_len=int(v.search["max_len"]),
                   leaf_bias=float(v.search.get("leaf_bias", 0.55)))
        if t:
            samples.append(t)
    all_valid = all(validate(t, v.feature_names, ops) for t in samples)
    len_ok = all(len(t) <= int(v.search["max_len"]) for t in samples)
    check("5 严格掩码采样全合法", len(samples) >= 480 and all_valid and len_ok,
          f"采样 {len(samples)}/500 条，全合法={all_valid}，不超长={len_ok}")

    mut_ok = cx_ok = True
    for _ in range(300):
        t = samples[rng.randrange(len(samples))]
        m = mutate(rng, t, v.feature_names, ops, max_len=int(v.search["max_len"]))
        if not (validate(m, v.feature_names, ops) and len(m) <= int(v.search["max_len"])):
            mut_ok = False
            break
    for _ in range(300):
        a = samples[rng.randrange(len(samples))]
        b = samples[rng.randrange(len(samples))]
        c = crossover(rng, a, b, v.feature_names, ops, max_len=int(v.search["max_len"]))
        if not (validate(c, v.feature_names, ops) and len(c) <= int(v.search["max_len"])):
            cx_ok = False
            break
    check("6 文法保持变异/交叉", mut_ok and cx_ok, f"变异={mut_ok} 交叉={cx_ok}")

    ident_ok = True
    for t in samples[:60]:
        nl = sum(1 for x in t if x in v.feature_names)
        expect = 1 + sum(int(ops[x]["arity"]) - 1 for x in t if x in ops)
        if nl != expect:
            ident_ok = False
            break
    check("7 叶子数恒等式", ident_ok, "叶子数 = Σ(arity−1)+1")

    close = panel["close"]
    fwd = close.shift(-5) / close - 1.0
    ic = daily_rank_ic(fwd, fwd, min_n=3)
    check("8 ICIR 向量化口径", len(ic) > 100 and abs(float(ic.mean())) >= 0.99,
          f"因子=前瞻收益时 RankIC 均值 {float(ic.mean()):.4f}（n={len(ic)}）")

    anchor = rank(-panel["turn"].rolling(20, min_periods=5).mean())
    fr = rank(-panel["turn"].rolling(20, min_periods=5).mean())
    from factors.factory.reward import _corr_from_ranks
    c_self = _corr_from_ranks(fr, anchor, min_n=3)
    c_x = xs_corr(-panel["turn"].rolling(20, min_periods=5).mean(),
                  -panel["turn"].rolling(20, min_periods=5).mean(), min_n=3)
    check("9 去重闸门自相关", abs(c_self) >= 0.99 and abs(c_x) >= 0.99,
          f"rank 快通道 {c_self:.4f} / xs_corr {c_x:.4f}")

    # 10) 门槛完整性（★2026-10-04 补强：防止"加了补强门槛但配置里没有"的静默回退）
    need = {"min_coverage", "icir_gate", "dedup_gate", "ortho_gate", "excess_gate",
            "keep_gate", "excess_gate_pp", "worst_year_floor_pp"}
    miss = sorted(need - set(v.gates))
    check("10 门槛键完整（含 worst_year_floor_pp）", not miss,
          f"缺 {miss}" if miss else f"{len(need)} 个门槛键齐备；worst_year_floor_pp={v.gates.get('worst_year_floor_pp')}")

    # 11) ★2026-10-05 扩展数据域接线（**不连库**，只查配置↔注册表↔口径声明的一致性）
    #     为什么必须有：扩域字段读外部库，配置写错名字时**不会报错**，只会静默少一个赛道，
    #     而研究结论会因此不同却没人察觉（"配置写了但没生效"是本研究系统最贵的一类错）。
    from factors.factory.extras import EXTRA_REGISTRY, build_extras
    ex_all = set(EXTRA_REGISTRY)
    ex_on = set(v.extras)
    no_src = sorted(k for k in ex_on if not (EXTRA_REGISTRY.get(k, {}).get("source")
                                             and EXTRA_REGISTRY.get(k, {}).get("unit")))
    ex_failed, ex_err = {}, None
    try:
        _, ex_failed = build_extras(["__not_registered__"], codes=["000001.SZ"], cal=["2026-09-30"])
    except Exception as e:                                            # noqa: BLE001
        ex_err = f"{type(e).__name__}: {e}"
    check("11 扩展域接线（注册/口径声明/未知名不崩）",
          not no_src and ex_err is None and ex_failed.get("__not_registered__") == "未注册",
          f"启用 {len(ex_on)}/{len(ex_all)}；缺 source/unit={no_src or '无'}；"
          f"未知名→{ex_failed.get('__not_registered__') or ex_err}")

    # 12) / 15) 都要**配置里的原始叶子表**：合成面板会先把"缺面板字段"的叶子丢掉 ⇒
    #     拿收缩后的 v.features 去查，孤儿叶子/错误 needs 永远查不出来（那正是要防的坑）。
    cfg_features = dict(load_vocab(force=True).features)

    # 12) ★2026-10-05 叶子↔字段一致性：启用叶子依赖的**扩展字段**必须也在 extras.enabled 里，
    #     否则该叶子会以「缺面板字段」被静默跳过（词表里写着、实际没参与搜索 —— 必须拦下）
    orphan = sorted(k for k, r in cfg_features.items()
                    if any(f in ex_all and f not in ex_on for f in r.get("needs", [])))
    check("12 叶子↔扩展字段一致（无孤儿子叶）", not orphan,
          f"孤儿叶子 {orphan}" if orphan else
          f"配置 {len(cfg_features)} 个启用叶子的扩展依赖都在 extras.enabled 内")

    # 13) ★2026-10-05 复现性（**真缺陷回归**）：同种子必须给**同一串公式**，且与输入容器顺序/类型无关。
    #     根因（已修）：`vm.sample/mutate` 曾用 `list(features)` 而 features 是 **frozenset**
    #     ⇒ 迭代顺序随 PYTHONHASHSEED 变（默认每进程随机）⇒ 同 seed 复跑挖出不同候选
    #     （实测：同 seed 两轮 295 vs 294 条候选、Stage A 过闸 6 vs 1）。
    #     ★故意用三种**不同顺序/类型**的容器 —— 同进程内 set 顺序固定，只断言"跑两次一样"测不出该缺陷。
    import random as _rnd
    from factors.factory.vm import sample as _sample
    _seqs = []
    for _cont in (v.feature_names, sorted(v.features, reverse=True), tuple(sorted(v.features))):
        _r = _rnd.Random(int(v.search["seed"]))
        _seqs.append(["+".join(_sample(_r, _cont, v.ops, max_len=int(v.search["max_len"])))
                      for _ in range(30)])
    _same = _seqs[0] == _seqs[1] == _seqs[2]
    check("13 同种子可复现（与容器顺序/类型无关）", _same,
          "三种容器（frozenset / 逆序 list / tuple）各 30 条公式完全一致" if _same
          else f"★不一致：{_seqs[0][:2]} vs {_seqs[1][:2]} vs {_seqs[2][:2]}")

    # 14) ★2026-10-05 无死叶子：**"可用"叶子必须真有值**，且**不许有叶子以「全空」失败**。
    #     根因（已修）：`_safe_div(a, Series_b)` 曾是 `a / b` ⇒ DataFrame 除 Series **按列对齐** ⇒ 全 NaN；
    #     而 `median_row_std(m) < 1e-12` 对全 NaN 返回 False ⇒ 死叶子被当成"可用"反复采样
    #     （实测 `beta60` 在 1279×300 = 383,700 格里非空 **0** 格）。
    #     ★为什么还要查 failed 的「全空」：全空守卫会把坏叶子挪进 failed，只查 mats 查不出实现缺陷。
    _dead = sorted(k for k, m in mats.items() if int(m.notna().to_numpy().sum()) == 0)
    _blank = sorted(k for k, why in failed.items() if str(why).startswith("全空"))
    check("14 无死叶子（可用叶子非空 + 无「全空」实现缺陷）", not _dead and not _blank,
          (f"可用但全 NaN {_dead}；以「全空」失败 {_blank}" if (_dead or _blank) else
           f"{len(mats)} 个可用叶子全有非空值；{len(failed)} 个 failed 中「全空」0 个"))

    # 15) ★2026-10-06 **叶子的 `needs` 只能是面板字段**（静态检查，不连库）。
    #     为什么：`needs` 写成**另一个叶子名**（如把 `beta60` 写进 needs）时，`build_features`
    #     会判「缺面板字段 [beta60]」并**静默跳过该叶子** —— 实测踩过（`breadth_beta` 造出来后
    #     一直不可用，翻归档 `failed_features` 才发现）。
    from factors.factory.panel import FIELDS as _PF
    panel_fields = set(_PF) | {"vwap", "ret"} | set(ex_on)
    bad_needs = {k: [f for f in r.get("needs", []) if f not in panel_fields]
                 for k, r in cfg_features.items()
                 if any(f not in panel_fields for f in r.get("needs", []))}
    check("15 叶子 needs ⊆ 面板字段（防把叶子名写进 needs）", not bad_needs,
          f"★可疑 needs：{bad_needs}" if bad_needs else
          f"{len(cfg_features)} 个启用叶子的 needs 都在面板字段全集内（{len(panel_fields)} 个）")

    n_fail = sum(1 for _, ok, _ in RESULTS if not ok)
    print(f"\n== {len(RESULTS) - n_fail}/{len(RESULTS)} PASS ==")
    return 1 if n_fail else 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                        # noqa: BLE001
        pass
    sys.exit(main())
