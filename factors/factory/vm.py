# -*- coding: utf-8 -*-
r"""factors/factory/vm.py — 因子工厂公式语言运行时（符号化逆波兰式 + 三态求值）

## 一、公式语言（AlphaGPT 蒸馏）

一条公式 = **逆波兰式（RPN）token 序列**，token 只有两类：

* **叶子（特征）**：`features.py` 注册的面板特征名，如 `ret20` / `turn_ma20` / `illiq20`；
* **内部节点（算子）**：`ops.py` 注册的算子名，如 `SUB` / `MA20` / `RANK` / `GATE`。

求值：遇叶子压栈，遇算子弹 arity 个操作数、算完压回；**终态栈中恰有 1 个值 = 合法公式**。

    例：`["ret20", "lowvol20", "SUB", "MA20"]`  →  可读式 `MA20(ret20 − lowvol20)`

★ 为什么必须符号化 + 统一 RPN（两条历史实证，勿回退）：
  1. **数字索引脆弱**：用下标编码特征，词表一变全部错位（trial 中 5/19 条被误判）；
  2. **前缀/RPN 混用全废**：同一批候选里混两种写法，19 条全判非法。
     ⇒ 求值**只认 RPN**；可读前缀式（`to_prefix`）仅用于展示与提示词。

## 二、三态返回（本模块最重要的工程约定）

`execute()` **绝不**用 `except: return None` 静默吞异常 —— 那样"实现 bug"与"公式非法"
表象相同，任何环境升级（如 pandas 3.0 移除 `rolling(axis=)`)都会让全部候选"离奇非法"
且无法定位（trial 中 6 条公式被误杀的根因）。返回结构：

    {"ok": True,  "matrix": DataFrame}                      # 合法且非常量
    {"ok": False, "kind": "syntax",   "error": "..."}       # 栈不闭合 / 未知 token
    {"ok": False, "kind": "constant", "error": "..."}       # std < 1e-4（常量因子）
    {"ok": False, "kind": "impl",     "error": "类名: 消息"} # 实现/数据异常（带栈回溯摘要）

## 三、文法保持的变异/交叉（奖励驱动搜索的合法算子）

`sample()` 用**预算式递归建树**（等价于 AlphaGPT 的严格 action masking，且额外保证
"算子遇到时操作数已在栈上"，废品率 0）；`mutate()` / `crossover()` 只在**完整子树**上做替换，
因此**变异/交叉的产物天然合法**（不需要事后修复）。

用法：
    from factors.factory.vm import execute, to_prefix, sample, mutate, crossover
    r = execute(["ret20", "lowvol20", "SUB", "MA20"], feats, feat_mats)
    if r["ok"]: ...
"""
from __future__ import annotations

import random
import sys
import traceback
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(BASE))

from factors.factory.ops import OP_REGISTRY, median_row_std, op_arity, op_impl  # noqa: E402

__all__ = ["execute", "validate", "to_prefix", "spans", "sample", "mutate", "crossover",
           "token_stats", "CONST_STD",
           # ★P2（2026-10-06）：零重叶禁入双序列算子（规则装载 + 违规定位 + 修复）
           "set_dual_seq_ban", "dual_seq_ban", "banned_positions", "repair_dual_seq"]

CONST_STD = 1e-4          # 常量因子判据（AlphaGPT 原口径：std < 1e-4 判负分）


# ============================================================
# 1. 语法校验（栈模拟；不算数）
# ============================================================

def validate(tokens, features, ops=None) -> bool:
    """栈模拟校验：叶子 +1；算子 arity=a 需先有 a 个值，净效果 -a+1；终态必须恰为 1。"""
    ops = ops if ops is not None else OP_REGISTRY
    stack = 0
    for t in tokens:
        if t in features:
            stack += 1
        elif t in ops:
            a = int(ops[t]["arity"]) if isinstance(ops.get(t), dict) else int(ops[t])
            if stack < a:
                return False
            stack = stack - a + 1
        else:
            return False
    return stack == 1


def token_stats(tokens, features, ops=None) -> dict:
    """公式结构统计（长度/叶子数/算子数/算子直方图）—— 供多样性与新颖度判据使用。"""
    ops = ops if ops is not None else OP_REGISTRY
    leaves = [t for t in tokens if t in features]
    used = [t for t in tokens if t in ops]
    hist: dict[str, int] = {}
    for t in used:
        hist[t] = hist.get(t, 0) + 1
    return {"len": len(tokens), "n_leaf": len(leaves), "n_op": len(used),
            "ops_hist": hist, "op_tokens": frozenset(used)}


# ============================================================
# 2. 求值（三态）
# ============================================================

def execute(tokens, features, feat_mats: dict, ops=None, diag: bool = False,
            diag_index=None) -> dict:
    """RPN 序列 → 面板因子矩阵；**三态返回**（见模块头）。

    features : 叶子名集合（可 dict 或 set/list）
    feat_mats: {叶子名: DataFrame}（已按面板对齐并缓存）
    diag     : ★P2（2026-10-06）为 True 时，对每个**双序列算子节点**
               （注册表 `kind == "ts2"` 且带 `window`）附带窗口诊断：
               零方差窗口占比 / 配对不足占比 —— 让"为什么 CORR/REGBETA 覆盖率低"**可披露**
               （`factors/alpha191/ops.py::dual_window_diagnostics`）。
               ★**只诊断不改值**：返回矩阵与 `diag=False` 逐格一致（对拍见
                 `_tmp/p23/p23_02_noop_check.py`，7/7 最大相对误差 0）。
    diag_index: 诊断的**计数口径**（一般传评估窗口的交易日索引）。★诊断掩码在**全面板**上算、
               只在 `diag_index` 的行上计数 —— 先切片会丢掉热身期 ⇒ 统计失真。
    """
    ops = ops if ops is not None else OP_REGISTRY
    if not tokens:
        return {"ok": False, "kind": "syntax", "error": "空公式"}
    if not validate(tokens, features, ops):
        return {"ok": False, "kind": "syntax", "error": "栈不闭合或含未知 token"}

    dual: list[dict] = []
    stack: list[pd.DataFrame] = []
    try:
        for pos, t in enumerate(tokens):
            if t in features:
                m = feat_mats.get(t)
                if m is None:
                    return {"ok": False, "kind": "impl",
                            "error": f"特征 {t} 无矩阵（词表/面板不一致）"}
                stack.append(m)
                continue
            a = op_arity(t)
            if a is None:
                return {"ok": False, "kind": "syntax", "error": f"位置{pos} 未知算子 {t}"}
            if len(stack) < a:
                return {"ok": False, "kind": "syntax", "error": f"位置{pos} 算子 {t} 栈不足"}
            args = [stack.pop() for _ in range(a)][::-1]
            args = [pd.DataFrame(x) if not isinstance(x, pd.DataFrame) else x for x in args]
            out = op_impl(t)(*args)
            if not isinstance(out, pd.DataFrame):
                out = pd.DataFrame(out, index=args[0].index, columns=args[0].columns)
            out = out.replace([np.inf, -np.inf], np.nan)
            if diag and a == 2 and int((ops.get(t) or {}).get("window") or 0) > 0:
                try:
                    from factors.alpha191 import ops as _a191
                    d = _a191.dual_window_diagnostics(args[0], args[1],
                                                      int(ops[t]["window"]), index=diag_index)
                    dual.append({"op": t, "pos": pos, "window": int(ops[t]["window"]), **d})
                except Exception as e:                            # noqa: BLE001 —— 诊断失败不影响求值
                    dual.append({"op": t, "pos": pos, "error": f"{type(e).__name__}: {e}"})
            stack.append(out)
    except Exception as e:                                     # noqa: BLE001 —— 三态：这是"实现异常"
        tb = traceback.format_exc(limit=2).strip().splitlines()[-1]
        return {"ok": False, "kind": "impl", "error": f"{type(e).__name__}: {e} | {tb}"}

    out = stack[0].astype(float)
    if out.shape[0] == 0 or out.shape[1] == 0:
        return {"ok": False, "kind": "impl", "error": "空矩阵"}
    # 常量因子判据：逐日截面标准差的中位数 < 1e-4（逐列 std 会被停牌/NaN 干扰）
    s = median_row_std(out)
    if not np.isfinite(s) or s < CONST_STD:
        return {"ok": False, "kind": "constant", "error": f"常量因子（截面 std 中位={s:.2e}）",
                "dual_window": dual}
    return {"ok": True, "matrix": out, "dual_window": dual}


# ============================================================
# 3. RPN → 可读前缀式（栈式还原；仅展示）
# ============================================================

def to_prefix(tokens, ops=None) -> str:
    """RPN → 可读前缀式（栈式递归还原；不依赖外部 tokenizer）"""
    ops = ops if ops is not None else OP_REGISTRY
    stack: list[str] = []
    for t in tokens:
        a = op_arity(t) if t in ops else None
        if a is None:
            stack.append(str(t))
            continue
        if len(stack) < a:
            return " ".join(tokens)          # 非法公式：原样回显（由 validate 报错）
        args = [stack.pop() for _ in range(a)][::-1]
        stack.append(f"{t}({', '.join(args)})")
    return stack[0] if len(stack) == 1 else " ".join(tokens)


# ============================================================
# 4. 完整子树分解（文法保持的变异/交叉基础）
# ============================================================

def spans(tokens, features, ops=None) -> list[tuple[int, int]]:
    """返回所有**完整子树**的 [start, end) 区间（含单叶子）。

    判据：从 start 起以空栈做栈模拟，过程中栈不为负、到 end 时栈恰为 1。
    """
    ops = ops if ops is not None else OP_REGISTRY
    out = []
    n = len(tokens)
    for i in range(n):
        stack = 0
        ok = True
        for j in range(i, n):
            t = tokens[j]
            if t in features:
                stack += 1
            elif t in ops:
                a = int(ops[t]["arity"])
                if stack < a:
                    ok = False
                    break
                stack = stack - a + 1
            else:
                ok = False
                break
            if stack == 1:
                out.append((i, j + 1))
                break
        if not ok:
            continue
    return out


# ============================================================
# 4b. ★P2（2026-10-06）：零重叶**禁入**双序列算子（CORR20/CORR60/REGBETA20）
# ============================================================
# ★ 为什么需要：`ts_corr`/`regbeta` 在"窗口内一方无方差"时**数学上无定义 ⇒ NaN**
#   （`factors/alpha191/ops.py::_zero_var_mask`）。零重序列（非空中零值占比 ≥95% 的事件型/
#   0-1 型字段）当操作数时，绝大多数窗口都是零方差 ⇒ 覆盖率**结构性坍塌**，而 Stage A 覆盖率
#   门槛只在**结果**上判 ⇒ 公式必然 `low_coverage` 淘汰 = **白烧采样预算**。
#   实测（`_tmp/p23/p23_01_repro.py`）：`CORR20(halt_cnt20, hl_range)` 分年最低覆盖 **0.0072**
#   （`halt_cnt20` 单体覆盖 0.9967）、零方差窗口占 **98.74%**；非零重叶的同类式覆盖 1.0、零方差 0%。
#
# ★ 为什么是模块级开关而不是函数参数：生成路径的调用点在 `generator.py`
#   （`sample`/`mutate`/`crossover` 各一处），本轮改动白名单不含该文件；把它做成 vm 的
#   **装载接口**，调用方（`pipeline.run`）一处装载即可覆盖全部生成路径。
#   ★**默认关闭且叶子集为空 ⇒ 与历史行为逐位一致**（不消耗任何额外 RNG，见 `repair_dual_seq`）。
# ★ 叶子集合**由数据判定**（判据/阈值全在 `config/factor_factory.yaml::dual_seq_admission`），
#   本文件里**没有任何叶子名清单**（AGENTS.md 铁律 1）。
_DUAL_BAN: dict = {"enabled": False, "ops": frozenset(), "leaves": frozenset(),
                   "criterion": None, "action": "repair", "source": "默认关闭（未装载）"}


def set_dual_seq_ban(ops=(), leaves=(), enabled: bool = False, criterion=None,
                     action: str = "repair", source: str = "") -> dict:
    """装载"零重叶禁入双序列算子"规则 → 返回规则快照（供归档留痕）。

    `ops`：双序列算子名集合（如 `{CORR20, CORR60, REGBETA20}`）；
    `leaves`：**数据判定**出来的零重叶集合（判据见 `criterion`）；
    `enabled`：总开关（配置 `dual_seq_admission.enabled`）；
    `action`：`repair`（默认，把违规叶子换成随机允许叶子）| `reject`（整式返回 [] ⇒ 调用方重采）。
    """
    _DUAL_BAN.update({"enabled": bool(enabled), "ops": frozenset(ops or ()),
                      "leaves": frozenset(leaves or ()), "criterion": criterion,
                      "action": str(action or "repair"), "source": source or "pipeline 装载"})
    return dual_seq_ban()


def dual_seq_ban() -> dict:
    """当前生效的规则快照（叶子/算子**排序后**返回，便于归档比对）"""
    return {"enabled": bool(_DUAL_BAN["enabled"]),
            "ops": sorted(_DUAL_BAN["ops"]), "leaves": sorted(_DUAL_BAN["leaves"]),
            "n_leaves": len(_DUAL_BAN["leaves"]), "action": _DUAL_BAN["action"],
            "criterion": _DUAL_BAN["criterion"], "source": _DUAL_BAN["source"]}


def _tree_parents(tokens, features, ops):
    """RPN → (`节点id → 直接父算子位置`, `节点id → 子树起点`, `叶子位置 → 节点id`,
    `算子位置 → 节点id`)；栈不闭合/未知算子返回 None。

    ★为什么用**独立节点 id** 而不是"子树起点位置"当键：一元算子链上所有子树的**起点相同**
      （`["a","b","CORR20","MA20"]` 里 CORR20 子树与 MA20 子树都从 0 开始）⇒ 用起点当键会互相
      覆盖，向上走祖先时**死循环**（本次实测踩到：探针卡死 >10 分钟）。节点 id 单调递增
      （孩子先建、id 更小）⇒ 沿 `parent_of → op_node` 向上必严格增大 ⇒ 必然终止。
    """
    parent_of: dict[int, int] = {}      # 节点 id → 父算子位置
    op_node: dict[int, int] = {}        # 算子位置 → 该算子子树的节点 id
    leaf_node: dict[int, int] = {}      # 叶子位置 → 节点 id
    node_start: dict[int, int] = {}     # 节点 id → 子树起点位置
    stack: list[int] = []
    nid = 0
    for i, t in enumerate(tokens):
        if t in features:
            stack.append(nid)
            leaf_node[i] = nid
            node_start[nid] = i
            nid += 1
            continue
        rec = ops.get(t)
        a = (int(rec["arity"]) if isinstance(rec, dict) else
             (int(rec) if rec is not None else None))
        if a is None or len(stack) < a:
            return None
        kids = stack[-a:]
        del stack[-a:]
        for k in kids:
            parent_of[k] = i
        op_node[i] = nid
        node_start[nid] = node_start[kids[0]] if kids else i
        stack.append(nid)
        nid += 1
    if len(stack) != 1:
        return None
    return parent_of, node_start, leaf_node, op_node


def banned_positions(tokens, features, ops=None) -> list[int]:
    """★P2：被禁叶子中**处在双序列算子操作数子树内**的 token 位置（升序）。

    判据 = 从该叶子的父算子沿祖先链向上走，**任一祖先算子在禁入集合里**即违规
      ⇒ `CORR20(halt_cnt20, x)` 与其派生式 `MA20(CORR20(halt_cnt20, x))` 都会被拦
      （保守取向：零重性不会被外层算子"救回来"）。
    """
    rules = _DUAL_BAN
    ops = ops if ops is not None else OP_REGISTRY
    if not rules["enabled"] or not rules["leaves"] or not rules["ops"]:
        return []
    links = _tree_parents(tokens, features, ops)
    if links is None:
        return []
    parent_of, node_start, leaf_node, op_node = links
    out = []
    for i, t in enumerate(tokens):
        if t not in rules["leaves"]:
            continue
        cur, hit = leaf_node[i], False
        while cur in parent_of:
            p = parent_of[cur]
            if tokens[p] in rules["ops"]:
                hit = True
                break
            cur = op_node[p]
        if hit:
            out.append(i)
    return out


def repair_dual_seq(rng: random.Random, tokens, features, ops=None) -> list[str]:
    """把违规位置的零重叶**替换为随机"允许"叶子**（位置换位置，RPN 合法性不变）。

    ★无违规时**原样返回且不消耗 RNG** ⇒ 规则关闭或本数据无零重叶时，采样序列与历史**逐位一致**。
    ★允许集为空（全部叶子都是零重叶）时原样返回（宁可放行也不制造非法式）。
    ★`action == "reject"`：返回 `[]`（空式）⇒ `sample` 判非法重采 / `mutate` 调用方回退全新采样。
    """
    ops = ops if ops is not None else OP_REGISTRY
    bad = banned_positions(tokens, features, ops)
    if not bad:
        return list(tokens)
    if str(_DUAL_BAN.get("action") or "repair") == "reject":
        return []
    allowed = [f for f in sorted(features) if f not in _DUAL_BAN["leaves"]]
    if not allowed:
        return list(tokens)
    out = list(tokens)
    for i in bad:
        out[i] = rng.choice(allowed)
    return out


def _leaf_ops_split(features, ops) -> tuple[list[str], dict[int, list[str]]]:
    """算子按 arity 分组（替换算子必须同 arity 才能保持合法）"""
    by_arity: dict[int, list[str]] = {}
    for name, rec in ops.items():
        by_arity.setdefault(int(rec["arity"]), []).append(name)
    return list(features), by_arity


# ============================================================
# 5. 严格掩码采样（保证合法表达式树）
# ============================================================

def sample(rng: random.Random, features, ops=None, max_len: int = 11,
           leaf_bias: float = 0.55) -> list[str]:
    """采样一条**合法** RPN 公式（递归建树 + token 预算；等价于 AlphaGPT 的严格 action masking）。

    ## 为什么是"预算式递归建树"而不是"逐 token 掩码"
    逐 token 掩码只跟踪"整个序列的收支平衡"（还需要多少个操作数），**不足以**保证
    RPN 的可执行性 —— RPN 求值要求**遇到算子时它的操作数已经在栈上**（栈深 ≥ arity）。
    只查平衡会采出 `["ret20","turn1","lowvol20","GATE", ...]` 这类"平衡但栈深为负"的非法前缀
    （本仓实测：纯平衡式掩码 2000 次采样有 401 次产出非法式，即 ~20% 废品率）。
    ⇒ 改为**先抽 token 预算，再自顶向下建完整子树**：
       每个节点要么是叶子（1 token），要么是 arity=a 的算子（1 token + a 个完整子树），
       预算在子树间随机分配。**任何**由此产生的序列天然是合法表达式树（可归纳证明），
       且 token 数恰等于预算 —— 从源头消灭语法垃圾，废品率 0。

    `leaf_bias` 控制长度分布：越大越偏向短公式（短公式更稳、防过拟合）。
    """
    ops = ops if ops is not None else OP_REGISTRY
    # ★2026-10-05 复现性修复（**真缺陷**，勿改回 `list(features)`）：
    #   调用方传的 `features` 是 `vocab.feature_names`（**frozenset**）⇒ `list(set)` 的迭代顺序
    #   依赖字符串哈希，而 **PYTHONHASHSEED 默认每进程随机** ⇒ 同一个 RNG 种子会把
    #   "第 k 次抽叶子"映射到**不同叶子**。实测（seed 20261005，只换 PYTHONHASHSEED）：
    #     seed=1 → `beta60+TSRANK20+NEG`；seed=2 → `mgn_net_to_amt+TSRANK20+NEG`；seed=3 → `lhb_cnt20+…`
    #   （算子部分稳定、叶子全变）⇒ **工厂"同种子复跑"根本不可复现**（实测同 seed 两轮：
    #   去重候选 295 vs 294、Stage A 过闸 6 vs 1）。修法 = **入口排序固定顺序**。
    feats = sorted(features)
    if not feats:
        return []
    max_len = max(1, int(max_len))
    # 长度预算：leaf_bias 高 → 更多短公式
    if rng.random() < float(leaf_bias):
        budget = rng.randint(1, max(1, max_len // 2))
    else:
        budget = rng.randint(1, max_len)
    # 可用的 (arity, 算子名列表)
    by_arity: dict[int, list[str]] = {}
    for name, rec in ops.items():
        by_arity.setdefault(int(rec["arity"]), []).append(name)

    def build(n: int) -> list[str]:
        """消耗恰好 n 个 token 的完整子树（n ≥ 1）"""
        if n == 1:
            return [rng.choice(feats)]
        cand = [a for a in by_arity if a + 1 <= n]      # 留 a 个孩子 + 自己
        if not cand:
            return [rng.choice(feats)]
        a = rng.choice(cand)
        sizes = [1] * a
        for _ in range(n - 1 - a):                      # 剩余预算随机塞给孩子
            sizes[rng.randrange(a)] += 1
        out: list[str] = []
        for s in sizes:
            out.extend(build(s))
        out.append(rng.choice(by_arity[a]))
        return out

    tokens = build(budget)
    # ★P2：零重叶禁入双序列算子（规则关闭/无零重叶 ⇒ 本行不改动 tokens、不消耗 RNG）
    tokens = repair_dual_seq(rng, tokens, features, ops)
    if len(tokens) > max_len or not validate(tokens, features, ops):
        return []                                        # 理论不可达（防御式，不静默放行）
    return tokens


# ============================================================
# 6. 变异 / 交叉（只在完整子树上操作 ⇒ 产物天然合法）
# ============================================================

def _valid_subtrees(tokens, features, ops, min_len=1, max_len=None):
    sp = [s for s in spans(tokens, features, ops)
          if (s[1] - s[0]) >= min_len and (max_len is None or (s[1] - s[0]) <= max_len)]
    return [s for s in sp if not (s[0] == 0 and s[1] == len(tokens))] or sp


def mutate(rng: random.Random, tokens, features, ops=None, max_len: int = 11,
           p_subtree: float = 0.35) -> list[str]:
    """三种文法保持变异（逐条独立抽样）：
       1) **顶点替换**：叶子换叶子 / 同 arity 算子换同 arity 算子；
       2) **子树替换**：把某个完整子树换成一条新采样的完整子树（保持"净 +1 值"效果）；
       3) **子树缩减**：把长度 ≥3 的完整子树压成一个叶子。
    """
    ops = ops if ops is not None else OP_REGISTRY
    # ★同 `sample`：入口排序，否则 `list(features)`/集合推导的顺序随 PYTHONHASHSEED 变（复现性缺陷）
    feats = sorted(features)
    toks = list(tokens)
    if not toks:
        return toks
    # ★P2：每条返回路径都过一遍"零重叶禁入双序列算子"修复（关闭时零开销、不消耗 RNG）
    def _fin(out):
        return repair_dual_seq(rng, out, feats, ops)

    r = rng.random()
    if r < p_subtree:
        cand = _valid_subtrees(toks, feats, ops, max_len=max_len - 1)
        if cand:
            i, j = rng.choice(cand)
            budget = max_len - (len(toks) - (j - i))
            if budget >= 1:
                sub = sample(rng, feats, ops, max_len=max(1, budget))
                if sub and (len(toks) - (j - i) + len(sub)) <= max_len:
                    return _fin(toks[:i] + sub + toks[j:])
    if r < p_subtree + 0.30:
        cand = _valid_subtrees(toks, feats, ops, min_len=3)
        if cand:
            i, j = rng.choice(cand)
            return _fin(toks[:i] + [rng.choice(feats)] + toks[j:])
    # 顶点替换
    pos = rng.randrange(len(toks))
    t = toks[pos]
    if t in feats:
        toks[pos] = rng.choice([f for f in feats if f != t] or feats)
    elif t in ops:
        same = [o for o, rec in ops.items()
                if int(rec["arity"]) == int(ops[t]["arity"]) and o != t]
        if same:
            toks[pos] = rng.choice(same)
    return _fin(toks)


def crossover(rng: random.Random, a, b, features, ops=None, max_len: int = 11) -> list[str]:
    """子树交叉：把 A 的某个叶子换成 B 的某条完整子树（长度受限）。"""
    ops = ops if ops is not None else OP_REGISTRY
    a, b = list(a), list(b)
    leaves = [i for i, t in enumerate(a) if t in features]
    subs = spans(b, features, ops)
    if not leaves or not subs:
        return a
    for _ in range(12):
        i = rng.choice(leaves)
        j0, j1 = rng.choice(subs)
        sub = b[j0:j1]
        if len(a) - 1 + len(sub) <= max_len:
            # ★P2：交叉产物同样过"零重叶禁入双序列算子"修复（关闭时零开销、不消耗 RNG）
            return repair_dual_seq(rng, a[:i] + sub + a[i + 1:], features, ops)
    return a


# ============================================================
# 7. 规范型 canonical form（★2026-10-06 P1：跨"包装"去重 + GATE 退化折叠）
# ============================================================
# ★ 为什么需要：审计实测"候选去重只认完全相同的 token 串"⇒ **换包装 = 新 pass**。
#   实测反例（`_tmp/audit4/共线性专项审计_20261006.md` §4）：
#     · `illiq20 insti_cnt near_high250 MAX3 GATE mgn_rz_z20 insti_cnt bias20 CORR60 DELTA5 GATE`
#       （11 token / 5 叶 / 4 算子）与它折叠后的 `mgn_rz_z20`（1 token）**逐格完全相同**；
#     · 22/174 条候选是"单调包装"（值不同、截面秩相同）。
#
# ★ 折叠规则（**保守**：只做能实测证明等价的折叠；证明不了就不折）
#   ① 剥最外层单调一元算子 `MONO_UNARY`（根 = token 序列最后一个 token）：
#        · RANK   —— `ops.py:130-132` 截面百分位（截面内严格单调增；并列按平均秩，序不变）
#        · ZSCORE —— `ops.py:135-141` (x−均值)/std，std>0 时截面内单调增；std=0 ⇒ 整行 NaN
#                     ⇒ **非空掩码变了** ⇒ 判据必拒（不是靠"人相信它单调"，是靠实测）
#        · TANH   —— `ops.py:122-123` np.tanh，全域严格单调增
#        · LOG    —— `ops.py:111-119` **本仓定义是 `sign(x)·ln(1+|x|)`（不是裸 ln）**
#                     ⇒ 在全体实数上严格单调增、全域有定义（这正是本仓不用裸 ln 的理由）
#        · NEG    —— `ops.py:99-100` `−x`，严格单调**减** ⇒ 折叠时记 `sign=−1`
#                     （方向信息不丢：归档 `canonical_id` 含符号，`canonical_rank_id` 不含）
#   ② 折叠 GATE(cond,x,y)（`ops.py:184-191`：`cond>0` 取 x，否则取 y —— NaN 条件取 y）：
#        对每个 GATE 节点分别尝试替换为 x 分支 / y 分支（含**内部**节点）。
#
# ★ 判据 = **改写后整式的逐日截面秩等价**（比"条件恒真"更强，见 `rank_equivalent`）：
#     逐交易日 Spearman 必须 |ρ| ≥ 1−1e-6 且**方向一致**、**非空掩码逐格一致**；
#     因此对任意下游算子（含非单调/门控）都安全 —— 只要有一格秩变了就判否。
MONO_UNARY = ("RANK", "ZSCORE", "TANH", "LOG", "NEG")

__all__ += ["canonical_form", "rank_equivalent", "MONO_UNARY", "canonical_signature"]


def _tree_of(tokens, features, ops):
    """RPN → 嵌套树 `("leaf", name, ())` / `("op", name, kids)`（调用方须先 validate）"""
    stack: list[tuple] = []
    for t in tokens:
        if t in features:
            stack.append(("leaf", t, ()))
            continue
        a = int(ops[t]["arity"]) if isinstance(ops.get(t), dict) else int(ops[t])
        if len(stack) < a:
            return None
        kids = tuple(stack[len(stack) - a:])
        del stack[len(stack) - a:]
        stack.append(("op", t, kids))
    return stack[0] if len(stack) == 1 else None


def _render_tree(node) -> list[str]:
    if node[0] == "leaf":
        return [node[1]]
    out: list[str] = []
    for k in node[2]:
        out.extend(_render_tree(k))
    out.append(node[1])
    return out


def _tree_paths(node, path=()):
    """前序遍历 (path, node)；path 是子节点下标元组（根 = ()）"""
    yield path, node
    if node[0] == "op":
        for i, k in enumerate(node[2]):
            yield from _tree_paths(k, path + (i,))


def _tree_replace(node, path, new):
    if not path:
        return new
    i = path[0]
    kids = list(node[2])
    kids[i] = _tree_replace(kids[i], path[1:], new)
    return ("op", node[1], tuple(kids))


def _rank_frame(m) -> pd.DataFrame:
    """截面百分位秩（与 `panel.rank` 同口径：`rank(axis=1, pct=True)`，不填充 NaN）"""
    return pd.DataFrame(m).astype(float).rank(axis=1, pct=True)


def _row_pearson(a: pd.DataFrame, b: pd.DataFrame, min_n: int = 20) -> pd.Series:
    """逐行 Pearson（与 `panel._row_pearson` 同式；此处**不 import panel**：vm 是纯公式层，
    被 selftest 直接使用，引 panel 会拖进 backtest/data 依赖并可能成环）"""
    idx = a.index.intersection(b.index)
    A, B = a.reindex(idx).astype(float), b.reindex(idx).astype(float)
    ok = A.notna() & B.notna()
    n = ok.sum(axis=1)
    A, B = A.where(ok), B.where(ok)
    Am = A.sub(A.mean(axis=1), axis=0)
    Bm = B.sub(B.mean(axis=1), axis=0)
    den = np.sqrt((Am ** 2).sum(axis=1) * (Bm ** 2).sum(axis=1))
    return ((Am * Bm).sum(axis=1) / den.replace(0.0, np.nan)).where(n >= min_n)


def rank_equivalent(A, B, min_n: int = 20, tol: float = 1e-6,
                    rank_a: pd.DataFrame | None = None) -> tuple[bool, int, dict]:
    """两个因子矩阵是否**逐日截面秩等价**（含方向）。

    返回 `(等价?, 方向 +1/−1/0, 证据)`。判据三条，全部**实测**：
      1. 非空掩码逐格一致（NaN 的位置也必须一样 —— `LOG(负值)`/`ZSCORE(常数列)` 会破坏它）；
      2. 逐交易日 Spearman `|ρ| ≥ 1−tol`（有足够股票数 n≥min_n 的每一天都要满足）；
      3. 方向一致（所有日的 ρ 同号）⇒ 返回该符号；混号 ⇒ 判否。
    """
    ra = rank_a if rank_a is not None else _rank_frame(A)
    rb = _rank_frame(B)
    idx = ra.index.intersection(rb.index)
    cols = ra.columns.intersection(rb.columns)
    ra, rb = ra.reindex(index=idx, columns=cols), rb.reindex(index=idx, columns=cols)
    ma, mb = ra.notna().to_numpy(), rb.notna().to_numpy()
    if ma.shape != mb.shape or bool((ma != mb).any()):
        return False, 0, {"reason": "非空掩码不同（覆盖变了）",
                          "cells_only_a": int((ma & ~mb).sum()), "cells_only_b": int((~ma & mb).sum())}
    c = _row_pearson(ra, rb, min_n=min_n).dropna()
    if not len(c):
        return False, 0, {"reason": "无可比交易日（n≥min_n 的日数=0）"}
    mn = float(c.abs().min())
    ev = {"min_abs_rho": round(mn, 10), "n_days": int(len(c)),
          "mean_rho": round(float(c.mean()), 8), "min_n": int(min_n), "tol": tol}
    if mn < 1.0 - tol:
        ev["reason"] = "逐日秩相关未达 1"
        return False, 0, ev
    pos, neg = bool((c > 0).all()), bool((c < 0).all())
    if not (pos or neg):
        ev["reason"] = "方向不唯一（逐日 ρ 混号）"
        return False, 0, ev
    return True, (1 if pos else -1), ev


def canonical_signature(tokens, sign: int = 1) -> tuple[str, str]:
    """规范型 token 串 → `(canonical_id, canonical_rank_id)`（sha1 前 12 位）

    `canonical_id` 含方向（`#+1`/`#−1`）—— 它回答"这是不是同一个候选"；
    `canonical_rank_id` 不含方向 —— 它回答"这是不是同一个**秩等价类**"（含 NEG 镜像），
    用于统计"单调包装"到底重复了多少（审计口径）。
    """
    import hashlib
    key = "|".join(tokens)
    cid = hashlib.sha1(f"{key}#{'+1' if sign >= 0 else '-1'}".encode("utf-8")).hexdigest()[:12]
    rid = hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]
    return cid, rid


def canonical_form(tokens, features, feat_mats: dict, ops=None, ref_rank: pd.DataFrame | None = None,
                   ref: pd.DataFrame | None = None, max_rewrites: int = 6,
                   min_n: int = 20, tol: float = 1e-6) -> dict:
    """公式 → 规范型（见本段头：① 剥最外层单调算子 ② 折叠实测等价的 GATE）。

    参数：`ref_rank` = 原式在**评估窗口**上的 rank 矩阵（调用方已有则传入，省一次 rank）。
    返回：`{tokens, readable, folds, steps, changed, sign, n_tokens, canonical_id,
            canonical_rank_id, evidence}` —— **任何失败路径都返回原式**（安全兜底，绝不改语义）。
    """
    ops = ops if ops is not None else OP_REGISTRY
    orig = list(tokens)
    out = {"tokens": orig, "readable": to_prefix(orig, ops), "folds": [], "steps": [],
           "changed": False, "sign": 1, "n_tokens": len(orig), "n_tokens_before": len(orig),
           "evidence": {"method": ("逐日截面秩等价（rank(axis=1,pct=True) 后逐日 Spearman；"
                                   "要求 |ρ|≥1−tol 且方向一致、非空掩码逐格一致）"),
                        "monotone_unary": list(MONO_UNARY), "max_rewrites": int(max_rewrites),
                        "skipped": None}}
    cid, rid = canonical_signature(orig, 1)
    out["canonical_id"], out["canonical_rank_id"] = cid, rid
    if not orig or not validate(orig, features, ops):
        out["evidence"]["skipped"] = "非法公式（不折叠）"
        return out
    # 快路径：既无 GATE、根又不是单调一元算子 ⇒ 规范型 = 自身（不做任何 execute，零开销）
    if "GATE" not in orig and orig[-1] not in MONO_UNARY:
        out["evidence"]["skipped"] = "无 GATE 且根不是单调一元算子 ⇒ 规范型 = 自身"
        return out

    tree = _tree_of(orig, features, ops)
    if tree is None:
        out["evidence"]["skipped"] = "树解析失败（不折叠）"
        return out
    if ref_rank is None and ref is None:
        ex0 = execute(orig, features, feat_mats, ops)
        if not ex0["ok"]:
            out["evidence"]["skipped"] = f"原式求值失败（{ex0.get('kind')}）"
            return out
        ref = ex0["matrix"]
    sign, cur, n_att = 1, tree, 0
    for step in range(max_rewrites):
        props = []
        if cur[0] == "op" and cur[1] in MONO_UNARY and len(cur[2]) == 1:
            props.append((cur[2][0], f"剥最外层单调算子 {cur[1]}"))
        for path, node in _tree_paths(cur):
            if node[0] == "op" and node[1] == "GATE":
                props.append((_tree_replace(cur, path, node[2][1]), "GATE 折叠为 x 分支（条件实测恒真）"))
                props.append((_tree_replace(cur, path, node[2][2]), "GATE 折叠为 y 分支（条件实测恒假）"))
        accepted = False
        for newtree, label in props:
            n_att += 1
            newtoks = _render_tree(newtree)
            if newtoks == _render_tree(cur):
                continue
            ex = execute(newtoks, features, feat_mats, ops)
            if not ex["ok"]:
                out["steps"].append({"attempt": n_att, "rewrite": label, "verdict": "拒绝",
                                     "why": f"改写式不可求值（{ex.get('kind')}）"})
                continue
            ok, sgn, ev = rank_equivalent(ref, ex["matrix"], min_n=min_n, tol=tol,
                                          rank_a=ref_rank)
            if ok:
                # ★与原式比较（每步都对齐 ref，误差不累积）
                cur = newtree
                sign *= sgn
                out["folds"].append({"step": step + 1, "rewrite": label,
                                     "tokens": newtoks, "sign": sgn, "evidence": ev})
                out["steps"].append({"attempt": n_att, "rewrite": label, "verdict": "接受",
                                     "evidence": ev})
                accepted = True
                break
            out["steps"].append({"attempt": n_att, "rewrite": label, "verdict": "拒绝",
                                 "why": ev.get("reason", "秩不等价"), "evidence": ev})
        if not accepted:
            break
    toks = _render_tree(cur)
    cid, rid = canonical_signature(toks, sign)
    out.update(tokens=toks, readable=to_prefix(toks, ops), changed=bool(out["folds"]),
               sign=int(sign), n_tokens=len(toks), canonical_id=cid, canonical_rank_id=rid,
               evidence={**out["evidence"], "n_attempts": n_att,
                         "measured": {"changed": bool(out["folds"]),
                                      "n_folds": len(out["folds"]),
                                      "token_reduction": len(orig) - len(toks)}})
    return out
