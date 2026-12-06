# -*- coding: utf-8 -*-
r"""factors/factory/llm_loop.py — LLM 候选公式的**校验 → 反馈 → 重试**闭环

## 为什么要这个模块（对标 AlphaGPT / HKUST Alpha-GPT 的"人机闭环"）

`generator.build_llm_prompt` 已经能按词表自动装配提示词，`load_llm_candidates` 能读回 JSON；
但**读回之后的失败是静默的**：`evolve()` 里 `[t for t in llm_candidates if validate(t, ...)]`
把非法项**直接丢掉**，LLM（或调用它的人）**收不到任何理由**。历史实证（`_trial_alphagpt` 与
HKUST 论文）：一轮 10 条里通常只有约 4 条合法，**丢掉 6 条而不告诉模型为什么**＝每轮白烧 60% 预算。

本模块把这一段补成闭环：

    候选 JSON ──► classify（逐条判非法类型 + 位置 + 修法提示）
                    │
                    ├─ 合法 ──► merged.json（并入下一轮 / 直接给 pipeline 用）
                    └─ 非法 ──► retry_prompt.txt（把**每条的错因**写回提示词）──► 下一轮 LLM

★ 与 `vm.validate` 的关系（避免"同一判据两份实现"，那是本仓最常犯的缺陷类）：
  `classify()` 是**诊断版**：判定结果（合法/非法）与 `vm.validate` **必须完全一致**，
  多出来的只是"错在哪一步、第几个 token、怎么改"。
  `validation/test_factor_evolution_upgrades.py` 用随机公式做**对拍**（两万条级）钉住这条一致性。

## 三类错误（判据来自 `vm` 的求值语义，不是另立标准）

| kind | 含义 | 典型修法 |
|---|---|---|
| `unknown_token` | token 不在词表（拼错/用了别名/用了中文） | 只用语表里列出的名字 |
| `arity_underflow` | 算子要 k 个操作数但栈里不够（叶子太少） | 叶子数 = Σ(arity−1)+1 |
| `arity_overflow` | 走完全部 token 栈里 >1 个值（叶子太多/缺外层算子） | 补算子或删叶子 |
| `length` | 超出 `max_len` | 拆短（短公式更稳，见 AlphaGPT MAX_FORMULA_LEN=8~12） |
| `not_list` / `empty` | 格式问题 | 按模板输出 token 数组 |

## CLI

    # 校验一轮（或多轮）候选，产出合并结果 + 反馈/重试提示词
    .venv\Scripts\python.exe -X utf8 factors\factory\llm_loop.py ^
        --candidates _factory_tmp\llm_r1.json _factory_tmp\llm_r2.json ^
        --out _factory_tmp\llm_merged.json ^
        --feedback _factory_tmp\llm_feedback.md ^
        --retry-prompt _factory_tmp\llm_retry.txt --theme 量价结构 --n 20

退出码：0 = 处理完成（**含"全部非法"**，那只是有效输出）；2 = 输入不可读/参数错。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(BASE))

__all__ = ["classify", "validate_round", "retry_prompt", "merge_rounds", "load_items"]

_HINT = {
    "unknown_token": "该 token 不在当前词表：只能用提示词里 features / operators 列出的名字（区分大小写）",
    "arity_underflow": "算子需要更多操作数：叶子数必须 = Σ(arity−1)+1（RPN 遇叶子压栈、遇算子弹栈）",
    "arity_overflow": "走完全部 token 后栈里还剩多个值：缺外层算子，或叶子太多",
    "length": "公式太长：拆短（越短越稳，过拟合风险越低）",
    "not_list": "格式错：tokens 必须是字符串数组，不是字符串/对象",
    "empty": "空公式：至少一个特征叶子",
}


def classify(tokens, features, ops=None, max_len: int | None = None) -> dict:
    """逐条诊断（★判定结果与 `vm.validate` 一致；额外给出错因/位置/修法）

    返回 `{ok, kind, step, token, message, hint}`；`ok=True` 时 `kind=None`。
    """
    if ops is None:
        from factors.factory.ops import OP_REGISTRY as ops            # noqa: N813
    feats = set(features)
    nm = lambda t: str(t)                                            # noqa: E731
    if not isinstance(tokens, (list, tuple)):
        return {"ok": False, "kind": "not_list", "step": None, "token": None,
                "message": f"tokens 类型为 {type(tokens).__name__}，应为数组", "hint": _HINT["not_list"]}
    if len(tokens) == 0:
        return {"ok": False, "kind": "empty", "step": None, "token": None,
                "message": "空 token 数组", "hint": _HINT["empty"]}
    if max_len and len(tokens) > int(max_len):
        return {"ok": False, "kind": "length", "step": None, "token": None,
                "message": f"长度 {len(tokens)} > 上限 {int(max_len)}", "hint": _HINT["length"]}

    depth = 0
    for i, t in enumerate(tokens):
        name = nm(t)
        if name in feats:
            depth += 1
            continue
        rec = ops.get(name) if hasattr(ops, "get") else None
        if not rec:
            return {"ok": False, "kind": "unknown_token", "step": i, "token": name,
                    "message": f"第 {i} 个 token `{name}` 不在词表（既不是特征也不是算子）",
                    "hint": _HINT["unknown_token"]}
        a = int(rec.get("arity", 0))
        if depth < a:
            return {"ok": False, "kind": "arity_underflow", "step": i, "token": name,
                    "message": f"第 {i} 个 token `{name}` 需要 {a} 个操作数，但栈里只有 {depth} 个",
                    "hint": _HINT["arity_underflow"]}
        depth -= a - 1
    if depth != 1:
        return {"ok": False, "kind": "arity_overflow", "step": len(tokens) - 1, "token": None,
                "message": f"走完全部 {len(tokens)} 个 token 后栈里剩 {depth} 个值（应恰为 1）",
                "hint": _HINT["arity_overflow"]}
    return {"ok": True, "kind": None, "step": None, "token": None, "message": "合法", "hint": None}


def load_items(path: str | Path) -> list[dict]:
    """读一轮候选（与 `generator.load_llm_candidates` 同格式；非法条目**保留**以便诊断）"""
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    items = doc.get("candidates") if isinstance(doc, dict) else doc
    out = []
    for it in items or []:
        if isinstance(it, dict) and "tokens" in it:
            out.append(it)
        elif isinstance(it, list):
            out.append({"tokens": it})
        else:
            out.append({"tokens": it})
    return out


def validate_round(items: list[dict], vocab, max_len: int | None = None) -> dict:
    """校验一轮候选 → `{n, valid, failures, by_kind, ok_ratio}`（合法项保持原顺序/原字段）"""
    ml = int(max_len if max_len is not None else vocab.search.get("max_len", 11))
    valid, failures, by_kind = [], [], {}
    for i, it in enumerate(items):
        v = classify(it.get("tokens"), vocab.feature_names, vocab.ops, ml)
        if v["ok"]:
            valid.append({**{k: it[k] for k in ("tokens", "mechanism", "theme") if k in it},
                          "tokens": list(it["tokens"])})
        else:
            by_kind[v["kind"]] = by_kind.get(v["kind"], 0) + 1
            failures.append({"i": i, "tokens": it.get("tokens"), "kind": v["kind"],
                             "step": v["step"], "message": v["message"], "hint": v["hint"],
                             "mechanism": it.get("mechanism")})
    n = len(items)
    return {"n": n, "n_valid": len(valid), "n_fail": len(failures),
            "ok_ratio": round(len(valid) / n, 4) if n else None,
            "max_len": ml, "valid": valid, "failures": failures, "by_kind": by_kind}


def retry_prompt(vocab, rep: dict, theme: str = "量价结构", n: int = 20,
                 max_fail_chars: int = 6000) -> str:
    """把**每条失败的具体错因**写回提示词（下一轮 LLM 直接可读）

    ★ 与 `generator.build_llm_prompt` 的分工：那边是**首轮提示词**（只有规则），这边是**第二轮**
      （规则 + 你上一轮具体错在哪）。两者拼起来才是闭环；不要在这里重复维护一份词表说明。
    """
    from factors.factory.generator import build_llm_prompt
    head = build_llm_prompt(vocab, n=n, theme=theme)
    if not rep.get("failures"):
        return head
    lines = ["", "## 上一轮你自己的错误（必须逐条修正后重发）", ""]
    for f in rep["failures"][:40]:
        lines.append(f"- 第{f['i'] + 1}条 `{f['tokens']}` → **{f['kind']}**：{f['message']}；"
                     f"修法：{f['hint']}")
    txt = "\n".join(lines)
    if len(txt) > max_fail_chars:
        txt = txt[:max_fail_chars] + "\n…（截断）"
    return head + "\n" + txt + "\n\n请重新输出**完整** JSON（合法项也要重发，便于本轮合并去重）。"


def merge_rounds(reports: list[dict]) -> dict:
    """多轮合并：**逐条按 RPN 串去重**（保序；首轮优先）→ 统计来源轮次"""
    seen, out = set(), []
    for ri, rep in enumerate(reports):
        for it in rep.get("valid", []):
            k = "|".join(str(t) for t in it["tokens"])
            if k in seen:
                continue
            seen.add(k)
            out.append({**it, "from_round": ri + 1})
    return {"n": len(out), "candidates": out,
            "note": "跨轮按 RPN token 串去重（不是 canonical 型；规范型去重在 Stage A 用 canonical_id 做）"}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="factor-llm-loop",
                                 description="LLM 候选公式的校验-反馈-重试闭环")
    ap.add_argument("--candidates", nargs="+", required=True, help="一轮或多轮候选 JSON")
    ap.add_argument("--out", default="", help="合并后的合法候选 JSON（空=只打印统计）")
    ap.add_argument("--feedback", default="", help="反馈报告（Markdown）")
    ap.add_argument("--retry-prompt", default="", help="下一轮提示词（含逐条错因）")
    ap.add_argument("--theme", default="量价结构")
    ap.add_argument("--n", type=int, default=20, help="下一轮要生成的条数")
    ap.add_argument("--max-len", type=int, default=0, help="覆盖公式长度上限（0=用配置）")
    args = ap.parse_args(argv)

    from factors.factory.vocab import load_vocab
    v = load_vocab()
    reports, items_all = [], []
    try:
        for p in args.candidates:
            items = load_items(p)
            items_all.extend(items)
            reports.append(validate_round(items, v, args.max_len or None))
    except Exception as e:                                            # noqa: BLE001
        print(f"[FAIL] 读入候选失败：{type(e).__name__}: {e}")
        return 2

    merged = merge_rounds(reports)
    tot, ok = sum(r["n"] for r in reports), sum(r["n_valid"] for r in reports)
    kinds: dict = {}
    for r in reports:
        for k, c in r["by_kind"].items():
            kinds[k] = kinds.get(k, 0) + c
    print(f"轮数 {len(reports)}｜候选 {tot} 条｜合法 {ok} 条"
          f"（{round(ok / tot, 3) if tot else 0}）｜合并去重后 {merged['n']} 条")
    if kinds:
        print(f"非法分类：{kinds}")
    for f in [x for r in reports for x in r["failures"]][:10]:
        print(f"  [{f['kind']}] {f['tokens']} → {f['message']}")

    if args.out:
        p = Path(args.out)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"candidates": merged["candidates"],
                                 "meta": {"rounds": len(reports), "n_in": tot,
                                          "n_valid": ok, "by_kind": kinds}},
                                ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"合并结果：{p}")
    if args.feedback:
        p = Path(args.feedback)
        p.parent.mkdir(parents=True, exist_ok=True)
        lines = ["# LLM 候选校验反馈", "",
                 f"- 轮数：{len(reports)}；候选 {tot} 条；合法 {ok} 条"
                 f"（{round(ok / tot, 3) if tot else 0}）；合并去重后 {merged['n']} 条",
                 f"- 非法分类：{kinds or '无'}", ""]
        for ri, r in enumerate(reports):
            lines += [f"## 第 {ri + 1} 轮（{r['n_valid']}/{r['n']} 合法）", ""]
            if not r["failures"]:
                lines.append("- 全部合法")
            for f in r["failures"]:
                lines.append(f"- `{f['tokens']}` → **{f['kind']}**：{f['message']}；"
                             f"修法：{f['hint']}")
            lines.append("")
        p.write_text("\n".join(lines), encoding="utf-8")
        print(f"反馈报告：{p}")
    if args.retry_prompt:
        p = Path(args.retry_prompt)
        p.parent.mkdir(parents=True, exist_ok=True)
        txt = retry_prompt(v, {"failures": [x for r in reports for x in r["failures"]]},
                           theme=args.theme, n=args.n)
        p.write_text(txt, encoding="utf-8")
        print(f"重试提示词：{p}（{len(txt)} 字符）")
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                                 # noqa: BLE001
        pass
    sys.exit(main())
