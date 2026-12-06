# -*- coding: utf-8 -*-
r"""factors/factory/cli.py — 因子工厂命令行入口

## 用法

    # 1) 默认：奖励驱动进化搜索一轮（120×4 代，300 只，全词表）
    .venv\Scripts\python.exe -X utf8 factors\factory\cli.py run

    # 2) 快速冒烟（60×2 代 / 150 只 / 8 条进组合层）
    .venv\Scripts\python.exe -X utf8 factors\factory\cli.py run --stocks 150 --population 60 --generations 2 --topk 6

    # 3) 纯随机基线（验证"奖励反馈是否真的有用"的对照组）
    .venv\Scripts\python.exe -X utf8 factors\factory\cli.py run --engine random --stocks 150 --population 30 --generations 4

    # 4) LLM/智能体产出的候选公式入池（零基建的 LLM 引擎）
    .venv\Scripts\python.exe -X utf8 factors\factory\cli.py prompt --out _factory_tmp\llm_prompt.txt
    ...（把 prompt 交给 LLM，产出 JSON）...
    .venv\Scripts\python.exe -X utf8 factors\factory\cli.py run --engine mixed --candidates _factory_tmp\cands.json

    # 5) 只做公式语言自检（不起数据、不挖矿；语法/三态/文法保持变异）
    .venv\Scripts\python.exe -X utf8 factors\factory\cli.py selftest

    # 5b) 多轮同预算对照（进化 vs 随机；★必须换 seed 才能抽独立样本）
    .venv\Scripts\python.exe -X utf8 factors\factory\cli.py run --engine evolution --seed 101 --theme 对照_evolution_s101
    .venv\Scripts\python.exe -X utf8 factors\factory\cli.py run --engine random    --seed 101 --theme 对照_random_s101

    # 6) 打印当前词表（配置装配结果 + 未识别名字的 warning）
    .venv\Scripts\python.exe -X utf8 factors\factory\cli.py vocab

## 退出码
    0 = 跑通（**不代表挖到因子**）；2 = 环境/数据不可用；3 = 参数错误
    ★"0 通过"是合法结果（全灭=有效输出），退出码 0 只表示流程跑通。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(BASE))


def _cmd_run(args) -> int:
    from factors.factory.pipeline import run
    rep = run(stocks=args.stocks, population=args.population, generations=args.generations,
              engine=args.engine, candidates_file=args.candidates, theme=args.theme,
              topk=args.topk, end=args.end, dry_run=args.dry_run,
              icir_gate=(args.icir_gate or None), max_len=(args.max_len or None),
              seed=(args.seed or None), eval_start=(args.eval_start or ""),
              pool_mode=(args.pool_mode or ""),
              diversity=(args.diversity or ""), multitask=(args.multitask or ""),
              no_extras=bool(args.no_extras),
              direction=(args.direction or ""), no_memory=bool(args.no_memory))
    if not rep.get("ok"):
        print(f"[FAIL] {rep.get('error')}")
        return 2
    return 0


def _cmd_feedback(args) -> int:
    """从归档 + 经验记忆生成"下一轮研究计划"（★R712；只读建议，不改议程/门槛）"""
    from datetime import datetime
    from pathlib import Path as _P
    from factors import agenda as _ag
    from factors import feedback as _fb
    from factors import memory as _mem

    if args.archive:
        rep = _fb.load_archive(args.archive)
    else:
        files = sorted((_P(BASE) / "output" / "factor_factory").glob("factory_run_*.json"),
                       key=lambda q: q.stat().st_mtime)
        if not files:
            print("[FAIL] 没有工厂归档；先跑 cli.py run")
            return 2
        rep = _fb.load_archive(files[-1])
        print(f"[info] 使用最近归档：{files[-1].name}")
    pl = _fb.plan(rep, records=_mem.load(), agenda=_ag.load())
    md = _fb.render_md(pl)
    if args.stdout:
        print(md)
        return 0
    out = _P(BASE) / "output" / "factor_factory" / \
        f"研究_下一轮计划_{datetime.now().strftime('%Y%m%d_%H%M%S')}.md"
    out.write_text(md, encoding="utf-8", newline="\n")
    print(f"[ok] 计划已写入：{out}")
    for a in pl.get("actions") or []:
        print(f"  - P{a['priority']} {a['action']}")
    return 0


def _cmd_llm_loop(args) -> int:
    """LLM 候选校验-反馈-重试（★R709；包装 `llm_loop.main`，参数原样透传）"""
    from factors.factory.llm_loop import main as llm_main
    argv = ["--candidates", *args.candidates]
    for k in ("out", "feedback", "retry_prompt"):
        v = getattr(args, k, "")
        if v:
            argv += ["--" + k.replace("_", "-"), v]
    argv += ["--theme", args.theme, "--n", str(args.n)]
    if args.max_len:
        argv += ["--max-len", str(args.max_len)]
    return int(llm_main(argv))


def _cmd_prompt(args) -> int:
    from factors.factory.generator import build_llm_prompt
    from factors.factory.vocab import load_vocab
    v = load_vocab()
    txt = build_llm_prompt(v, n=args.n, theme=args.theme)
    # ★R712：把经验记忆里"已证伪/已验证"的家族写回提示词（跨轮学习，不重复劳动）
    try:
        from factors import memory as _mem
        _blk = _mem.prompt_block(direction=(getattr(args, "direction", "") or None))
        if _blk:
            txt = txt + "\n\n" + _blk
            print(f"[经验记忆] 已追加 {_blk.count(chr(10) + '- ')} 条历史条目", file=sys.stderr)
    except Exception as e:                                            # noqa: BLE001
        print(f"[warn] 经验记忆读取失败（提示词不含历史）：{type(e).__name__}", file=sys.stderr)
    if args.out:
        p = Path(args.out)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(txt, encoding="utf-8")
        print(f"提示词已写入：{p}（{len(txt)} 字符；词表 {len(v.features)} 特征 / {len(v.ops)} 算子）")
    else:
        print(txt)
    return 0


def _cmd_vocab(args) -> int:
    from factors.factory.vocab import load_vocab
    v = load_vocab(force=True)
    print(json.dumps(v.describe(), ensure_ascii=False, indent=1)[:6000])
    return 0


def _cmd_selftest(args) -> int:
    from factors.factory.selftest import main as st
    return st()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="factor-factory",
                                 description="DSHQuant 因子工厂（AlphaGPT 蒸馏：公式生成→求值→打分→反馈→验证链）")
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("run", help="跑一轮因子挖掘")
    p.add_argument("--stocks", type=int, default=300, help="主池股票数（默认 300）")
    p.add_argument("--population", type=int, default=0, help="每代候选数（0=用配置）")
    p.add_argument("--generations", type=int, default=0, help="迭代代数（0=用配置）")
    p.add_argument("--topk", type=int, default=0, help="进组合层 T+1 的候选数（0=用配置）")
    p.add_argument("--engine", default="", choices=["", "evolution", "random", "llm", "mixed"],
                   help="生成引擎（默认取配置 evolution）")
    p.add_argument("--candidates", default="", help="LLM 候选公式 JSON 路径（engine=llm/mixed 时用）")
    p.add_argument("--theme", default="量价结构", help="研究主题（写进报告文件名）")
    p.add_argument("--end", default="", help="面板截止日（YYYY-MM-DD；空=数据末日）")
    p.add_argument("--icir-gate", type=float, default=0.0,
                   help="临时覆盖 Stage A 的 |ICIR| 门槛（0=用配置；敏感性实验用，报告须写明用了哪套）")
    p.add_argument("--max-len", type=int, default=0, help="临时覆盖公式 token 上限（0=用配置）")
    p.add_argument("--seed", type=int, default=0,
                   help="临时覆盖随机种子（0=用配置）；★多轮同预算对照必须换种子才能抽独立样本")
    p.add_argument("--eval-start", default="",
                   help="★评估窗口起点（YYYY-MM-DD；空=用热身后的默认起点）。用于「窄窗口域」"
                        "（如 kph 自 2024-06 起）：把窗口挪到数据起点之后，它们才可能过分年覆盖率门槛。"
                        "★改窗口后的结论必须与全窗口分开报（写入归档 window.eval_start）")
    p.add_argument("--dry-run", action="store_true", help="只评估，不写回测归档/不登记池")
    p.add_argument("--pool-mode", default="",
                   help="★临时覆盖股票池模式（空=用配置 domain.pool_mode，默认 circ_mv = 历史口径）。"
                        "可选 circ_mv（2020-12 流通市值 top N）| lhb_event（龙虎榜揭视频率 top N）。"
                        "★换池结论只能同池比较；归档会写明实际用的池（panel.pool_mode/pool_stats）")
    p.add_argument("--diversity", default="", choices=["", "on", "off"],
                   help="★R709 临时开关多样性坍塌监控/正交注入（空=用配置 search.diversity.enabled）。"
                        "用于**同预算 A/B 对照**；关掉它 = 回退旧的纯奖励精英选择")
    p.add_argument("--multitask", default="", choices=["", "on", "off"],
                   help="★R709 临时开关多目标（多期限）联合打分（空=用配置 multitask.enabled，默认关）。"
                        "打开会改 reward 与判定口径 ⇒ 结论必须与历史轮次分开报")
    p.add_argument("--direction", default="",
                   help="★R712 研究方向 id（config/factor_agenda.yaml，如 D01）——写进归档与经验记忆，"
                        "用于按方向统计产出；空 = (未归属)")
    p.add_argument("--no-memory", action="store_true",
                   help="★R712 不写经验记忆（output/factor_memory/experience.jsonl）；默认写（幂等）")
    p.add_argument("--no-extras", action="store_true",
                   help="★R709 运维逃逸阀：不装载扩展数据域（两融/龙虎榜/估值/资金流…）——"
                        "并发数据任务时扩展域装载可能 >5 分钟不返回；关掉后词表收缩到 OHLCV+换手，"
                        "报告须写明本轮未覆盖扩展赛道")
    p.set_defaults(fn=_cmd_run)

    p = sub.add_parser("prompt", help="生成 LLM 提示词（按当前词表自动装配）")
    p.add_argument("--out", default="", help="写入文件路径（空=打印到 stdout）")
    p.add_argument("--n", type=int, default=20, help="要 LLM 生成多少条")
    p.add_argument("--theme", default="量价结构")
    p.add_argument("--direction", default="",
                   help="★R712 只注入该方向的经验记忆（空=全部方向）")
    p.set_defaults(fn=_cmd_prompt)

    p = sub.add_parser("vocab", help="打印当前词表与配置装配结果")
    p.set_defaults(fn=_cmd_vocab)

    p = sub.add_parser("selftest", help="公式语言自检（语法/三态/文法保持变异/ICIR）")
    p.set_defaults(fn=_cmd_selftest)

    p = sub.add_parser("feedback", help="★R712 下一轮研究计划（读归档+经验记忆，只给建议）")
    p.add_argument("--archive", default="", help="工厂归档 JSON（空=最近一份）")
    p.add_argument("--stdout", action="store_true", help="打印到屏幕，不写文件")
    p.set_defaults(fn=_cmd_feedback)

    p = sub.add_parser("llm-loop", help="LLM 候选校验-反馈-重试（★R709：非法项逐条给错因）")
    p.add_argument("--candidates", nargs="+", required=True, help="一轮或多轮候选 JSON 路径")
    p.add_argument("--out", default="", help="合并后的合法候选 JSON")
    p.add_argument("--feedback", default="", help="反馈报告（Markdown，逐条错因）")
    p.add_argument("--retry-prompt", default="", help="下一轮提示词（含逐条错因）")
    p.add_argument("--theme", default="量价结构")
    p.add_argument("--n", type=int, default=20)
    p.add_argument("--max-len", type=int, default=0, help="覆盖公式长度上限（0=用配置）")
    p.set_defaults(fn=_cmd_llm_loop)

    args = ap.parse_args(argv)
    if not getattr(args, "fn", None):
        ap.print_help()
        return 3
    return int(args.fn(args))


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                       # noqa: BLE001
        pass
    sys.exit(main())
