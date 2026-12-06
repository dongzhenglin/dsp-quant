# 第三方来源与许可（quantlab）

本包是 **HKUDS/Vibe-Trading**（https://github.com/HKUDS/Vibe-Trading）的**衍生移植**，
上游以 **MIT License** 发布（仓库根 `LICENSE`，Copyright © HKUDS）。

```
上游快照：main @ 2026-12-06
上游路径 → 本包路径（每份移植文件头部都有一行 provenance 注释）
  agent/src/quantlib/*            → quantlab/core/*
  agent/backtest/*（诊断子集）     → quantlab/analysis/*
  agent/src/factors/*             → quantlab/factors/*
  agent/src/strategy_store/*      → quantlab/strategy/*
  agent/src/strategy_discovery/*  → quantlab/strategy/*
新写（非上游）：
  quantlab/adapters/*  quantlab/api.py  quantlab/cli.py  quantlab/__main__.py
  quantlab/*/selftest.py  quantlab/PORTING.md  quantlab/README.md
```

## alpha zoo 的再上游许可

`quantlab/factors/zoo/` 下每个库各自带 `LICENSE.md` / `NOTICE`，**逐字节保留**（未改写）：

| 库 | 上游 | 许可/出处 |
|---|---|---|
| `zoo/alpha101` | Kakushadze (2015) *101 Formulaic Alphas*，arXiv:1601.00991 | 见 `zoo/alpha101/LICENSE.md` |
| `zoo/gtja191` | 国泰君安 191 alpha 研报（2014） | 见 `zoo/gtja191/LICENSE.md` |
| `zoo/qlib158` | Microsoft Qlib `Alpha158` | 见 `zoo/qlib158/LICENSE.md` + `NOTICE` |
| `zoo/academic` | Fama-French / Carhart / Amihud / Frazzini-Pedersen 等公开文献 | 见 `zoo/academic/LICENSE.md` |
| `zoo/fundamental` | 公开财务报表口径（ROE/BP/PS/应计…） | 见 `zoo/fundamental/` |

## 使用边界

* 本包**只含代码与公式**，不含任何行情数据；数据由 DSHQuant 本地 `data/cache/*.db` 提供。
* 行情数据禁再分发（DSHQuant 既有边界）。
* 因子基准结论是**候选证据**，不构成投资建议，也不改变 DSHQuant 决策链。
