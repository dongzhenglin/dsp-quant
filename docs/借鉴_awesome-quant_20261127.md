# 借鉴 awesome-quant 对照评审（2026-11-27）

> 对象：[`wilsonfreitas/awesome-quant`](https://github.com/wilsonfreitas/awesome-quant)（README 158,441 B / **775 条** / 19 个分节，Python 为主）。
> 目的：判断其中哪些条目能**补 DSHQuant 的真实缺口**，而不是把清单再抄一遍。
> 方法：① 用 GitHub contents API 拉 README（`raw.githubusercontent.com` 本机不通）→ 按 `##` 分节解析成
> `_tmp/awesome_quant_sections.json`；② 对 DSHQuant 做**全仓能力扫描**（833 个 `.py` / 220,085 行；
> 关键词 + 模块 import 实测），逐条核对「已有 / 部分 / 缺」；③ 只保留**缺 + 能落地 + 可验证**的条目。

---

## 0. 结论（先看这 6 行）

1. **大部分条目 DSHQuant 已经覆盖**（自研回测引擎 + T+1/费用/停牌、Walk-Forward+embargo+DSR+White's Reality Check、
   因子九步链、IC/分层/换手/正交/容量、幸存者检查、归因、107 条守卫）。
2. **真正的缺口集中在 3 类**：**多重检验下的"选择过程"过拟合（PBO）**、**组合权重优化**、**运行时前视/泄漏审计**。
3. **P0-1 PBO/CSCV**：最值得抄。本仓已有 DSR 与 White's RC（控制"单个策略"与"整族"），但没有
   "从 N 个候选里挑最好"的**选择偏差概率**；而 `strategy/portfolio_builder.py` 的穷举是 C(15,8)=6,435、
   C(20,10)=184,756 个组合 ⇒ 没有 PBO 等于只看"考了第一"不看"考了几次"。
4. **P0-2 权重优化**：本仓 `strategy/portfolio_builder.py` 只做**子集穷举 + 等权**；
   全仓 grep `efficient_frontier|max_sharpe|risk_parity|cvxpy|PyPortfolioOpt|skfolio` = **0 命中**。
5. **P0-3 前视/泄漏审计**：已有静态守卫与 `validation/regime_t1_recheck.py` 这种**手工**对拍，
   缺"把信号整体滞后/截断后重跑、差异必须≈0"的**通用运行时审计**。
6. **已装未用**：`vectorbt 1.1.0`、`quantstats 0.0.81`、`backtrader 1.9.78` 都在 `requirements.txt` 里，
   但全仓 `import` 命中 **0** ⇒ 抄它们的**具体能力**（参数扫描 / tearsheet / 事件引擎对照）成本最低。

---

## 1. DSHQuant 已覆盖的部分（不要重复造）

| awesome-quant 分节 | DSHQuant 现状 | 证据（文件/实测） |
|---|---|---|
| Trading & Backtesting | 自研引擎：T+1、涨跌停/停牌、费率（R397 按日分段）、月度/季度调仓、分类三池 | `backtest/bt_engine.py`、`bt_runner.py`、`bt_report.py` |
| 回测验证/过拟合 | Walk-Forward（252/63/21）+ Monte Carlo 1000 + 20 项 Quality Gate；`embargo=5`、`label_horizon=5`；**DSR** 与 **White's Reality Check** | `validation/walk_forward.py`（210 行）、`validation/factor_chain/stage5_oos.py`（555 行）、`promote.py` GATE_DSR |
| Factor Analysis | IC / 分层单调 / 换手 / 分年符号 / 正交 / 容量；因子九步链 | `validation/factor_chain/stage3_ic.py`、`stage4_backtest.py`、`promote.py` |
| 风险/归因 | 因子归因 + 组合归因、止损规则、假信号检测 | `risk/factor_attribution.py`、`risk/portfolio_attribution.py`、`risk/stop_rules.py` |
| 数据源 | 「数据源软件」105 个适配器 + 28 个数据湖数据集（含本次补的 gbbq/指数估值/资金流） | `data/`、`D:\DEEPSEEK\数据源软件`、`config/data_coverage.yaml` |
| 日历 | 官方排定表 + 本地派生 + 守卫（周末假红已修） | `data/trade_calendar.py`、`validation/test_trade_calendar_sync.py` |
| 指标 | total/annual/maxDD/vol/Sharpe/Sortino/Calmar/胜率/月度胜率 | `backtest/bt_report.py::compute_metrics` |
| 幸存者偏差 | 退市股清单 + 库内覆盖检查 | `validation/check_survivorship.py` |
| 数据质量 | 断点/幂等/导入契约/坏库三分法/字段填充率/快照缺口登记 | `validation/` 107 条套件 |

> 结论：awesome-quant 的 775 条里，**大多数属于"已有同类实现"或"与 A 股日频/5m 定位不符"**；
> 下面只列**实测缺**且**能直接落地**的。

---

## 2. P0：三个真缺口（建议优先执行）

### P0-1 多重检验：PBO / CSCV（借鉴 `factor-qc`、`Perception-XAlpha Lite`、`purgedcv`）

- **清单条目**：`factor-qc`（fail-closed quality gate，含 DSR/PBO/haircut/MinTRL）、
  `Perception-XAlpha Lite`（CSCV probability of backtest overfitting）、`purgedcv`（purged/CPCV）。
- **DSH 缺口（实测）**：全仓 grep `PBO|CSCV` = **0**；但 `stage5_oos.py` 已有 `deflated_sharpe()`、
  `whites_reality_check()` ⇒ **PBO 正好补"选择偏差"这一维**。
- **为什么必须有**：`strategy/portfolio_builder.py` 穷举 C(15,8)=**6,435**、C(20,10)=**184,756** 个组合；
  `factors/` 有 alpha191（189 条）+ 十几族外部因子。DSR 控制"单个策略的 Sharpe 是否显著"，
  White's RC 控制"整族最大 Sharpe 是否显著"，**都不回答"从 N 个里挑第一，这个第一有多少是运气"**——PBO 回答。
- **设计（`risk/pbo.py`，纯 numpy，无新依赖）**：
  1. 输入 T×N 收益矩阵（N 个候选策略/组合/因子），按时间切成 S=16 个连续块；
  2. 枚举 C(16,8)=12,870 种"半数块 IS / 半数块 OOS"；
  3. 每个组合：IS 上选 Sharpe 最大者 → 看它在 OOS 的排名 → `λ=logit(rank/(N+1-rank))`；
  4. `PBO = P(λ<0)`（IS 最优在 OOS 落到中位数以下的比例）；
  5. 输出 `pbo`、`n_combos`、λ 分位、IS/OOS Sharpe 相关；CLI 支持 `--from-parquet/--from-csv`。
- **验收**：
  - `validation/test_pbo.py`：① 50 条 iid 噪声 → PBO ≈ 0.5±0.1（反证：必须接近 0.5）；
    ② 1 条真信号 + 49 噪声 → PBO < 0.2；③ 全同策略 → PBO 边界（0 或 1 有定义，不崩）。
  - 真实数据：用 `portfolio_builder` 的组合收益矩阵跑一遍，登记 PBO；阈值建议 **PBO ≤ 0.5** 才可继续评估（不拍板选股）。
- **风险/边界**：CSCV 假设块可交换；A 股有风格切换 ⇒ 结论要标注"基于 CSCV 块交换假设"；不替代 DSR/White RC，三者并列。

### P0-2 组合权重优化（借鉴 `PyPortfolioOpt`、`skfolio`、`riskparity.py`、`fortitudo.tech`）

- **DSH 缺口（实测）**：grep `efficient_frontier|max_sharpe|min_variance|risk_parity|cvxpy|PyPortfolioOpt|skfolio|Riskfolio` = **0**；
  `strategy/portfolio_builder.py` 是**子集穷举 + 等权**；`strategy/pool_layers.py` 是规则权重。
- **可抄的能力**：
  - 协方差收缩（Ledoit-Wolf，`sklearn.covariance` 已装）；
  - 风险平价（等风险贡献，scipy 循环/最小化）；
  - 带约束的 max-Sharpe / min-variance（权重上下限、行业上限、单票上限）；
  - CVaR 最小化（Rockafellar 线性规划，scipy `linprog`）。
- **设计（`risk/optimizer.py`，scipy+sklearn 已有依赖）**：
  `cov_ledoit_wolf(returns)` / `risk_parity(cov)` / `max_sharpe(mu,cov,constraints)` /
  `min_cvar(returns, alpha=0.95)` / `frontier(...)`；CLI `--codes/--start/--method/--cap`；
  输出权重 + 与等权/当前规则的对比（年化/波动/Sharpe/MDD/换手）。
- **验收**：`validation/test_optimizer.py`：合成 3 资产（已知协方差）→ 风险平价等风险贡献（±1e-6）；
  最小方差与解析解一致；权重和=1、上下限满足；CVaR 解 ≤ 等权 CVaR；不改变现有生产策略（先做**建议权重**离线对照）。
- **落地顺序**：先离线工具 → 在 `backtest` 里加 `--weight-mode equal|optimized` 对照 → 再决定是否进 `pool_layers`。

### P0-3 运行时前视/泄漏审计（借鉴 `canli-backtest`、`lookahead-free`、`Lacuna`、`pit-release-gate`）

- **DSH 现状**：静态守卫很多（PIT、`as_of`、`bar_resample_pit` 等），也有 `validation/regime_t1_recheck.py`
  这种**一次性手工**对拍；但缺通用"重放对拍"。
- **可抄的做法**：
  1. **滞后重放**：把信号整体 `shift(1)`（或按标签期 `shift(h)`）再回测，收益不应显著变好；
  2. **截断重放**：只用前 t 日数据重算到 t，与全量数据算出的 t 日结果比，必须逐值一致；
  3. **未来收益相关**：信号与 `ret(t+1..t+h)` 的相关性 vs 与 `ret(t-h..t)`，异常高即报警；
  4. **生存者审计**：候选池含已退市代码时，收益应下降（`check_survivorship.py` 已有静态版）。
- **设计（`validation/leak_audit.py`）**：输入"回测函数 + 数据加载器"，跑上述 A/B/C；输出差异表；退出码 0/1。
- **验收**：`test_leak_audit.py`：合成"用当日收盘信号当日成交"的泄漏策略 → 必须判红；T+1 正确版 → 判绿。

---

## 3. P1：低成本、可快速见效

| # | 借鉴条目 | 缺口/现状 | 落地方案 | 验收 |
|---|---|---|---|---|
| P1-1 | `quantstats`（**已装未用**） | `import quantstats` 全仓 0；本仓 `render_html` 只画净值/回撤 | `bt_runner --tearsheet` 生成 quantstats HTML（月度热图/滚动 Sharpe/回撤表），存 `output/backtest_archive/` | 文件存在 + 关键区块/指标齐全 |
| P1-2 | `purgedcv`、`mlfinlab` | 只有 walk-forward 的 embargo，无 purged K-Fold/CPCV | `validation/purged_cv.py`：sklearn 风格 splitter（purge+embargo），给因子/模型评估用 | 合成标签重叠数据：普通 KFold 泄漏 → 分数虚高；purged 分数回落 |
| P1-3 | `fincore`、`empyrical` | `compute_metrics` 缺 VaR/CVaR/Ulcer/Omega/Gain-to-Pain/偏度/峰度/IR/TE/beta/alpha | 扩 `bt_report.compute_metrics`（纯 pandas），Deck 报告同步展示 | 与手算对拍（合成序列逐值） |
| P1-4 | `ARCH`、`hmmlearn` | 无 GARCH/HMM；regime 是规则式 | 先评估：EWMA/GARCH(1,1) 波动率目标；高斯 HMM 给 regime 概率（**需新增依赖**，装前先报备） | 合成 GARCH 过程参数回收 ±10%；HMM 状态数稳定 |
| P1-5 | `talipp`、`streaming_indicators` | 5m 实时指标可能全量重算 | 检查 `factors/classic_indicators.py` 的增量口；对 EMA/RSI/ATR 做 O(1) 更新 | 与全量重算逐值一致（含停牌/缺口） |

---

## 4. P2：看情况

| # | 条目 | 说明 |
|---|---|---|
| P2-1 | `vectorbt`（**已装未用**） | 参数扫描/消融从 Python 循环换成 numba 向量化；注意 freq/复权/费用口径与本仓引擎对齐，先做**对照**再替换 |
| P2-2 | `exchange_calendars` / `pandas_market_calendars` | 用独立库对 XSHG 日历做**交叉校验**（防"自证日历"）；需装依赖 |
| P2-3 | `qlib` | 算子集本仓已覆盖（`factors/alpha191/ops.py`：delay/delta/sum/mean/std/rank/corr/cov/decay/regbeta/regresi/sma_cn…）；只借"表达式缓存/因子库组织/Alpha158 对照" |
| P2-4 | `OpenBB`、`Arctic`/`kdb` | 数据终端/时序库替代；本仓已有 105 源 + sqlite/parquet，**优先级低** |

---

## 5. 明确不抄（避免"清单式重构"）

| 条目不抄 | 理由 |
|---|---|
| zipline / zipline-reloaded / Lean / nautilus_trader / vnpy / backtrader 重写 | 自研引擎已满足 A 股 T+1、涨跌停/停牌、费用分段；迁移成本 ≫ 收益，且会推翻 107 条守卫 |
| QuantLib / 期权定价 / 权证 | 与当前 A 股日频/5m 股票系统定位不符 |
| ccxt / 加密 / HFT / orderbook / matching engine | 定位不符（无加密、无 tick 级撮合需求） |
| Polygon / Databento / 商业数据 | 已有「数据源软件」105 源，且 A 股免费源足够 |
| `backtesting.py` / `bt` / `QSTrader` 等引擎 | 同类自研已更贴合本仓口径（PIT/复权/费用/停牌） |

---

## 6. 建议执行顺序（按性价比）

1. **P0-1 PBO/CSCV**（~1.5h，纯 numpy，无新依赖，直接补 9 步链）→ `risk/pbo.py` + `validation/test_pbo.py`
2. **P1-1 quantstats tearsheet**（~0.5h，已装）→ `bt_runner --tearsheet` + 守卫
3. **P0-2 权重优化**（~2h，scipy/sklearn 已装）→ `risk/optimizer.py` + `validation/test_optimizer.py`（先离线对照）
4. **P1-3 指标扩展**（~1h）→ `bt_report.compute_metrics` + 守卫
5. **P0-3 泄漏审计**（~2h）→ `validation/leak_audit.py` + 合成泄漏反证
6. P1-2 purged CV / P1-4 HMM/GARCH（需评估依赖）/ P2 视情况

> 每条都按本仓纪律：**先写守卫（含反证）→ 再落地 → 登记 docs/README + 记录 → 跑全量套件**。

---

## 7. 附：本轮实测数据（可复现）

```
README: 158,441 B / 775 entries / 19 sections
DSHQuant: 833 py / 220,085 lines / SUITES=107
imports: vectorbt 1.1.0=0, quantstats 0.0.81=0, backtrader 1.9.78=0, stockstats=0(未用)
installed: sklearn 1.9.1, scipy 1.18.1, numba 0.67.0, duckdb 1.5.6, polars 1.44.2, pyarrow
missing : alphalens, pyfolio, arch, hmmlearn, statsmodels, pandas_ta, talib, talipp, optuna, pypfopt, riskfolio, empyrical, ffn, exchange_calendars
grep=0  : PBO/CSCV、efficient_frontier/max_sharpe/risk_parity/cvxpy、GARCH/HMM
已有    : deflated_sharpe / whites_reality_check（stage5_oos）、walk_forward（embargo 5/label 5）、
          check_survivorship、factor_attribution/portfolio_attribution、compute_metrics(sortino/calmar)
```
