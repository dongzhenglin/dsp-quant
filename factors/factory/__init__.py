# -*- coding: utf-8 -*-
r"""factors/factory — 因子工厂（AlphaGPT 蒸馏版）· 自动化因子公式挖掘

来源与方法论：https://github.com/imbue-bit/AlphaGPT
    AlphaGPT 的核心闭环 = **公式语言 → 解释执行 → 回测打分 → 奖励驱动迭代**，
    生成/验证/执行三层解耦。本包把那套闭环蒸馏进 DSHQuant，并**对接本仓验证链**
    （`validation/levistock_nine_step.py` 的九步 + `backtest/bt_runner.py` 的 T+1 引擎）。

模块地图
    vocab.py      词表装配（config/factor_factory.yaml → 特征/算子/参数/门槛）
    features.py   特征叶子库（30+ 个面板特征构造器，注册表驱动）
    ops.py        算子库（结构算子自研；时序/截面语义复用 factors/alpha191/ops.py）
    vm.py         公式语言运行时（符号化 RPN、**三态求值**、严格掩码采样、文法保持变异）
    panel.py      数据面板 / 锚点 / 截面统计工具（ICIR、去重相关、退化诊断）
    generator.py  生成器（evolution 奖励驱动进化 / random 基线 / llm 候选入池）
    reward.py     打分（Stage A 代理分 + Stage B 组合层 T+1 裁决）
    pipeline.py   主流程（生成→求值→打分→反馈→九步门槛→归档→池登记）
    cli.py        命令行入口
    selftest.py   离线自检（15 项）
    diversity.py  ★R709 多样性坍塌监控（stable rank / 两两截面相关 / 唯一规范型）+ 正交注入
    multitask.py  ★R709 多目标（多期限）联合打分（借 MTPHead 的多目标结构；默认关闭）
    llm_loop.py   ★R709 LLM 候选的校验→反馈→重试闭环（非法项逐条给错因）

一键用法
    .venv\Scripts\python.exe -X utf8 factors\factory\cli.py selftest
    .venv\Scripts\python.exe -X utf8 factors\factory\cli.py run --stocks 150 --population 60 --generations 2
    .venv\Scripts\python.exe -X utf8 factors\factory\cli.py llm-loop --candidates _factory_tmp\llm_r1.json --retry-prompt _factory_tmp\retry.txt

铁律（与工作区一致）
    * 池登记**一律 candidate**，不自动 active；
    * 截面 ICIR 只是门票，**组合层 T+1 才是裁决**（全灭是有效输出）；
    * 必须有对照组（turn_low）自证管线；退化（并列比 >3）的组合层数字不构成证据。

★ 与 AlphaGPT 原实现的差异（如实声明，勿写成"复刻"）
    * 原生成器是 Transformer + REINFORCE；本机 `.venv` **无 torch**，
      用**奖励驱动进化搜索**替代策略梯度（同一闭环，无梯度实现）；
    * reward 由 meme 场景净 PnL 换成本仓口径（ICIR 门票 + 组合层 T+1 净超额）；
    * 词表由 meme 特征换成 A 股量价/换手/流动性/风险/市值 30+ 特征。
"""
from factors.factory.vocab import load_vocab                     # noqa: F401
from factors.factory.vm import execute, to_prefix, validate        # noqa: F401

__all__ = ["load_vocab", "execute", "to_prefix", "validate"]
__version__ = "1.0.0"
