# -*- coding: utf-8 -*-
"""DSHQuant ``pattern/`` 包 —— **未落地模块占位：本包无任何实现代码**。

现状（2026-09-25 审计复核，均可复现）:
  · 全仓库 ``import pattern`` / ``from pattern`` **零引用**（含 harness/、ui_v2/、deck/、
    scripts/、validation/、data/ 与全部子包）；
  · 未列入 ``QuantDeck.spec`` 的 hiddenimports，打包产物 ``dist/`` 里也没有本包；
  · 无任何设计书 / README / CHANGELOG 记录过「形态识别」模块的规划。

为什么保留（而不是删除）:
  形态识别（K 线形态 / 技术形态）在本项目属**口径未定**项：
  ``docs/因子数据需求清单.md`` §C 明确把 ``vshape`` / ``obv_break`` 列为
  「形态/突破无标准式，窗口与阈值全靠人为选择 → 自造即口径造假」，故不实现；
  已落地的分钟级形态因子在 ``data/build_minute_factors.py``（5m 实体/上下影），
  与字符串形态无关。保留这个具名空包，只是为了不误删「将来若决定落地形态识别」
  的自然落点——本仓库无 git 历史（本机无 git），删掉即不可回溯。

预期放什么 / 谁负责:
  预期：K 线形态/技术形态的识别与特征抽取（纯计算；数据只从 ``data/cache`` 的
        bars / minute 走，遵循 AGENTS.md 数据边界，不外发）。
  负责人：**待指定**（仓库内未留下原设计者记录；本文件只陈述事实，不代替设计决策）。
  若确定永不实现：请连同本 docstring 一起删除本包，并在 CHANGELOG 注明。
"""
