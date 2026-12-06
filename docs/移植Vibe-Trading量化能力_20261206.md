# Vibe-Trading 量化能力移植（quantlab）· 2026-12-06

> 业主指令：「把 https://github.com/HKUDS/Vibe-Trading 的优势功能移植到 dsh quant，
> 特别是量化、回测、因子、策略等功能，移植后请进行全方位验证。」
>
> 上游：`HKUDS/Vibe-Trading`（MIT）· `main` 快照 **2026-12-06** ·
> 逐文件抓取（jsDelivr 镜像 + GitHub blob API 补齐），本地工作副本 `_vibe_src/repo`。
> 落点：**D:\DEEPSEEK\DSHQuant\quantlab\**（新包，**不改**既有 `backtest/`、`factors/`、
> `risk/`、`strategy/` 任何文件；只向 `deck/deck_server.py` 追加只读路由）。

---

## 一、为什么是「诊断/验证/因子库/衰减」而不是「再写一个撮合引擎」

DSHQuant 已有生产级撮合（`backtest/bt_runner.py`：T+1 开盘成交、一字板过滤、
`data/fee_schedule` 按成交日×市场分段成本）与决策链。上游 Vibe-Trading 的撮合层
绑定了 26 个数据源、11 个市场引擎、broker 连接器，**整包移植等于再造一套引擎**——
那会直接违反本仓「回测主引擎唯一」与「T+1 无前视」铁律。

真正的**能力缺口**在这四处（勘察结论见 §2 表「DSHQuant 原状」列）：

1. **因子**：本仓有 ICIR/分层/衰减曲线，但**没有 478 个 alpha 的现成库**，也**
   没有随机对照**（把因子在截面内打乱后重算 IC 的零假设基线）⇒ 无法回答
   「这条 alpha 是真的，还是我搜出来的」。
2. **回测诊断**：本仓只有标量 `max_drawdown`/`ulcer`，**没有回撤区间**（peak/trough/
   recovery/duration）、**没有逐标的波动贡献**（component risk）、**没有 DSR/PBO
   与滚动窗口的现成入口**（DSR 散落在 `validation/factor_chain/stage5_oos.py`）。
3. **风险/优化**：有 `risk/optimizer.py`（RP/MinVar/MaxSharpe/MinCVaR/EF），但
   **没有 HRP、等波动、最大分散、换手感知**，也没有 VaR 回测（Kupiec/Christoffersen/
   Basel 三色灯）、EVT 尾部、purged/embargo 交叉验证、事件研究、横截面因子模型归因。
4. **策略层**：有因子池与 `risk/factor_attribution.py`（行业面板归因），但**没有
   「注册策略 → 逐次观测 → 与自身基线比 → 衰减/迁移建议」的闭环**，也没有把
   「不可能 Sharpe×换手 / 泄露列 / PBO」做成上线前守卫。

⇒ 移植范围定为 **四层能力包 + 一层适配**：`core`（数学原语）/`analysis`（回测诊断与
验证）/`factors`（478 alpha + 严格基准）/`strategy`（策略库·衰减·守卫）/
`adapters`（bars.db 与主引擎产出接入）。

---

## 二、包结构与上游对应

| quantlab 层 | 上游来源 | 文件 | 内容 |
|---|---|---|---|
| `core/` | `agent/src/quantlib/` | 21 | 风险（VaR/CVaR/回撤分布/EVT/MC）、VaR 回测、多重检验（DSR/PSR/BH-FDR/CSCV-PBO）、purged+embargo 交叉验证、事件研究（CAR/CAAR/Patell/BMP）、因子模型（横截面收益/暴露/风格漂移/风险分解）、中性化（OLS/WLS/PCA）、多因子组合（walk-forward IC/ICIR）、Brinson-Fachler+Carino、冲击成本、时序（ADF/EG 协整/Granger/OU/半衰期/White/Ljung-Box/VIF/bootstrap）、期权（BS/障碍/IV）、Heston+IV 曲面、固收（定价/YTM/久期/DV01/NS-Svensson）、信用（Altman/Merton/KMV/CDS）、微观结构（Roll/Amihud/Kyle/VPIN）、HRP |
| `analysis/` | `agent/backtest/`（诊断层） | 23 | 指标（omega/tail/skew/kurt/tracking_error/beta/换手）、**回撤区间**、**风险透视（逐标的贡献+相关性）**、自助法/滚动窗口/蒙卡、运行卡（reproducibility）、regime、相关性、约束、换手成本、信号时序（前视审计）、再平衡掩码/备注、5 个组合优化器（RP/等波/最大分散/均值方差/换手感知） |
| `factors/` | `agent/src/factors/` | 494 | 算子层（rank/zscore/ts_* /decay_linear/vwap/残差…）、alpha 注册表（pydantic v2，自动发现）、**478 个 alpha**（alpha101 **101** / gtja191 **191** / qlib158 **154** / academic **12** / fundamental **20**）、严格 IC 基准（**随机对照 + OOS 门 + Harvey-Liu-Zhu 阈值**）、前瞻收益、可用性契约 |
| `strategy/` | `agent/src/strategy_store/`、`strategy_discovery/` | 11 | 策略/因子制品注册（SQLite，schema v3）、逐次基准观测、**衰减判定**（基线 vs 近期，`critical/decayed/warning/healthy/insufficient_data`）、反过拟合守卫（泄露列/指标不一致/不可能 Sharpe×换手/PBO）、证据库 + 证据门 |
| `adapters/` | 新写 | 4 | `data`（bars.db 宽表/PIT 池/交易日历/指数基准）、`backtest`（归档/收益 → 深度体检）、`factor_bench`（真实 A 股面板 → 严格基准）、`__init__` |

顶层另有 `api.py`（deck HTTP 处理）、`cli.py` + `__main__.py`（`python -m quantlab`）、
`PORTING.md`（移植契约）、`README.md`（使用说明）。

---

## 三、关键口径（数据边界，不可违反）

1. **收益链只用同一复权口径的 close**：`quantlab.adapters.data.returns()` =
   `close(qfq).pct_change(fill_method=None)`。**明确不使用**
   `factors/factory/panel.py` 面板里现成的 `ret`——它是 `close/preclose-1`，而
   `preclose` 未复权，在 `price_basis=factors` 下与 qfq close 不同源
   （实测 600519 该口径会给 −12.09% 的假跳空）。适配层已改为从 close 现算。
2. **指数走 `adjust='none'`**：bars.db 里 `SH.000300/SH.000905/SH.000852/SZ.399001`
   只在 `none` 下有完整历史（实测 qfq/hfq 各只有 **4 行** 占位，2026-09-21~28），
   三只基准实测均到 **2026-12-04**（708 根/2024 起）。
3. **前瞻收益真前瞻**：`close.shift(-h)/close-1`，末 h 行必为 NaN；h>1 时上游按
   **非重叠采样**（实测 h=3 时 208/640 行有值，出现处严格等于 shift(-3)）。
4. **股票池 PIT**：`universe(n, asof)` = 截至 asof 的成交额均值前 n，只用
   `date<=asof` 的数据，剔除 `SH./SZ./BJ.` 前缀代码；实测 asof=2024-06-28 与
   2026-12-04 的 top20 只有 8 只重合（证明真的没看未来）。
5. **不碰决策链**：quantlab 只产研究/诊断/候选证据，**不产生买入指令**；alpha zoo
   是候选生成与基准工具，入池仍需 `validation/levistock_nine_step` 五步验收。
   已证伪结论（GTJA191 全量、Qlib alpha158 直接入池）**不因引入 zoo 而失效**。

---

## 四、能力入口

### 4.1 CLI（只读，重活结果落 `output/quantlab/`）

```powershell
.venv\Scripts\python.exe -m quantlab status                       # 能力/数据/产出总览
.venv\Scripts\python.exe -m quantlab zoos                         # 478 = 各库计数
.venv\Scripts\python.exe -m quantlab alphas --zoo alpha101 --limit 20
.venv\Scripts\python.exe -m quantlab bench --zoo academic --n 100 --start 2023-01-01 `
    --end 2025-06-30 --horizon 5 --top 20
.venv\Scripts\python.exe -m quantlab archives
.venv\Scripts\python.exe -m quantlab deepcheck --key <archive key> --n-trials 20 --write
.venv\Scripts\python.exe -m quantlab riskxray --weights 600519.SH:0.4,000001.SZ:0.3,601398.SH:0.3
.venv\Scripts\python.exe -m quantlab regime --names hs300,zz500 --start 2023-01-01
.venv\Scripts\python.exe -m quantlab strategies
.venv\Scripts\python.exe -m quantlab selftest                     # 四层 75 条数值自检
```

### 4.2 deck HTTP API（`deck/deck_server.py` 追加分支，11 个端点）

| 端点 | 作用 | 实测 |
|---|---|---|
| `GET /api/quantlab/status` | 版本/四层 import/数据日/alpha 计数/产出 | 200 · 1,338 B |
| `GET /api/quantlab/zoos` | 各 alpha 库计数 | 200 · 120 B |
| `GET /api/quantlab/alphas?zoo=&limit=` | alpha 元数据（公式/主题/最小预热） | 200 |
| `GET /api/quantlab/bench?zoo=&n=&start=&end=&horizon=&top=` | 严格 IC 基准（随机对照+OOS） | 200 · 4.4 s（n=60） |
| `GET /api/quantlab/archives` | 回测归档列表 | 200 · 11 KB |
| `GET /api/quantlab/deepcheck?key=&n_trials=` | 回测深度体检 | 200 · 1.6 s |
| `GET /api/quantlab/riskxray?weights=&start=` | 篮子风险透视 | 200 · 42 ms |
| `GET /api/quantlab/regime?names=&start=` | 指数相关性 regime（摘要） | 200 · 189 ms |
| `GET /api/quantlab/strategies` | 策略库 | 200 |
| `GET /api/quantlab/decay?strategy_id=&horizon=` | 策略衰减判定 | 200 / 缺记录时 `ok:false` |
| `GET /api/quantlab/selftest` | 四层 selftest 计数 | 200 |

体积预算：`status` < 12 KB、`zoos` < 2 KB、`alphas(limit=5)` < 4 KB（实测 1,338 / 120 / 1,916 B）；
长数组（自助法样本、窗口明细、regime 日期轴）在 API 层折叠成 `*_n` 计数。

---

## 五、验证（可复跑，数字为实测）

### 5.1 六套守卫（已挂进第九套件，套件 **164 → 170**）

```powershell
.venv\Scripts\python.exe -B -X utf8 validation\test_quantlab_core.py       # PASS 8 / FAIL 0
.venv\Scripts\python.exe -B -X utf8 validation\test_quantlab_analysis.py   # PASS 10 / FAIL 0
.venv\Scripts\python.exe -B -X utf8 validation\test_quantlab_factors.py    # PASS 7 / FAIL 0
.venv\Scripts\python.exe -B -X utf8 validation\test_quantlab_strategy.py   # PASS 9 / FAIL 0
.venv\Scripts\python.exe -B -X utf8 validation\test_quantlab_adapters.py   # PASS 10 / FAIL 0
.venv\Scripts\python.exe -B -X utf8 validation\test_quantlab_api.py        # PASS 9 / FAIL 0
```

合计 **53 条断言 / 0 失败**（`core` 8 + `analysis` 10 + `factors` 7 + `strategy` 9 +
`adapters` 10 + `api` 9）。每套都含**反证**（证明判据有区分力，不是恒真）：

| 反证 | 现象 |
|---|---|
| BS 价格判据 | 正确值 10.4506 通过、错值 11.4506 不通过 |
| DSR 单调 | `dsr(n_trials=1)=0.9992` → `dsr(100)=0.2015`，相等即判败 |
| period_returns 恒等式 | 正确 cash `|Δ|=0.00e+00`；错 cash `|Δ|=0.54` 必判败 |
| 自助法区分力 | 纯噪声 `prob_positive=0.305` vs 植入 edge `1.000` |
| 未知 alpha / 缺列 | `KeyError` / `SkipAlpha`（不是静默 0） |
| 空证据 | `recommendable=False`（fail-closed） |
| 单指数 regime | 显式 `available=False` + reason（横截面概念需 ≥2 标的） |
| 空收益序列 | `ok=False`（不安静返回 0） |
| 未知 zoo / 坏 key / 空 weights | 全部 `ok:false`，**不抛 500** |
| 只读 | `deep_check(write=False)`、API 调用前后 `output/quantlab/*.json` 数量不变 |

### 5.2 四层数值自检（`python -m quantlab selftest`）

```
core      ok= 34 fail=0   5.07s
analysis  ok= 25 fail=0   3.68s
factors   ok= 10 fail=0  10.23s
strategy  ok=  6 fail=0   0.20s
TOTAL ok=75 fail=0
```

其中几处硬对拍：BS=10.4506 / IV 往返；10 元素序列手算 VaR/CVaR；2 段回撤区间
(depths −10.00%/−4.55%)；purged 折无训练-测试标签重叠；植入 +2% CAR 得
`CAAR=0.0201, t=5.45`；中性化残差与暴露相关性 `−1.3e-16`；Brinson+Carino 恒等
`~1e-17`；HRP 4 资产等风险贡献 `0.25×4`；ADF 白噪声 `p=5.2e-5` / 随机游走 `p=0.123`。

### 5.3 真实 A 股端到端（`test_quantlab_adapters.py` 的实测输出）

```
A1  40 只 / 950 日，returns 恒等 close.pct_change(qfq)          max|Δ|=0.00e+00
A2  hs300 / zz500 / zz1000 均到 2026-12-04（各 708 根）          ok
A3  前瞻收益末 5 行全 NaN + 首行 = close[+5]/close-1             ok
A4  池随 asof 变化：2024-06-28 vs 2026-12-04 的 top20 仅 8 只重合、无指数代码
A5  academic 基准：12/12 全测，随机对照开，计数自洽
    confirmed_alive 0 / train_only 0 / noise 9 / reversed_strict 3
A6  deepcheck(script1_t5_s300_20210101_20251231)：回撤区间 13 段、
    DSR survives=False、metric_keys=24、json.dumps(allow_nan=False) 通过
A7  5 只篮子：Σ逐标的贡献 = 年化波动 = 0.6527703337        |Δ|<1e-6
A8  单指数 regime 不可用 / 双指数给出 1 段 episode + labels
A9  空收益 ok=False     A10 write=False 不落新文件
```

**alpha101 真实基准**（60 只成交额 top / 2023-01-03~2025-06-30 / h=5 / 3 个随机对照种子，
11 s）：82/101 个 alpha 可测（其余因最小预热>601 根或缺列被跳过），分类
**confirmed_alive 2 / train_only 5 / noise 70 / reversed_strict 5**，
头部 `alpha101_042 alpha_t=7.42（ic=5.76% vs 随机 0.17%）`、
`alpha101_018 alpha_t=3.33`。这是**首次**在本仓把「随机对照 + OOS 门」用在
真实 A 股池上（此前只有 ICIR 与分层，没有零假设基线）。

> 提醒：上表是**候选证据**，不是入池结论。样本仅 60 只、区间 2.5 年，
> 与 `docs/数据边界全量明细.md` 的「回测范围 ≠ 因子有效范围」一致；
> 要入池仍须走九步（覆盖率分年 → ICIR → 去重 → 组合层 T+1 → 分年度 holdout →
> 正交性 → 容量）。

**gtja191 全库真实基准**（100 只成交额 top / 2023-01-03~2025-12-31 / 727 根 / h=5 /
5 个随机对照种子 / **72.5 s**）：
**188/191 可测**（3 个因预热或缺列跳过），分类
**confirmed_alive 5 · train_only 8 · noise 142 · reversed_strict 33**（存活率 **2.7%**）。
头部：`gtja191_042 alpha_t=5.82（ic=4.39% vs 随机 −0.02%）`、`_120 5.71`、`_172 5.62`、
`_186 5.14`。这与本仓既有结论「GTJA191 全量不能直接入池」**方向一致**，区别是这次
有了随机对照与 OOS 门，能给出**为什么**（142 条与随机不可区分、33 条显著反向）。

### 5.4 与主引擎的口径交叉验证（同一收益序列）

同一归档 `tech3_t5_s300_20210101_20251231` 分别喂给主引擎
`backtest/bt_report.compute_metrics` 与 `quantlab.analysis.metrics.calc_metrics`：

| 指标 | 主引擎 | quantlab | 相对差 |
|---|---|---|---|
| total_return | −0.045946 | −0.045946 | **0** |
| max_drawdown | −0.259523 | −0.259523 | **0** |
| omega | 1.000957 | 1.000957 | 2.2e−16 |
| tail_ratio | 1.012037 | 1.012037 | 2.2e−15 |
| skew / kurtosis | −0.053232 / 9.000405 | 同 | 3.5e−14 / 1.2e−15 |
| annual_return | −0.009385 | −0.009732 | 3.7e−2（绝对 3.5e−4） |
| sharpe / sortino | 0.005141 / 0.007359 | 0.005236 / 0.007500 | 1.8e−2（绝对 9.5e−5） |
| information_ratio | −0.306190 | −0.311800 | 1.8e−2 |
| benchmark_beta | 0.436465 | 0.436500 | 8.0e−5 |
| var_95 / cvar_95 | 0.0131136 / 0.0202844 | 0.013118 / 0.020284 | 4.4e−6 / **0** |
| ulcer_index | 0.136606 | 0.136606 | 1e−6 级 |

结论：**水平类与分布类指标逐位一致**；年化类指标差在**绝对 1e−4 量级**，来源是两者
自己的年化因子/样本数取法（主引擎 `_annual_factor` 推断 vs quantlab 的
`bpy/len(equity)`），不是公式分歧。VaR 的 4e−6 差来自分位数插值口径。

### 5.5 既有套件回归

```powershell
.venv\Scripts\python.exe -B -X utf8 validation\test_stress_suites.py        # 第九套件 170 条
.venv\Scripts\python.exe -B -X utf8 validation\_selfcheck_readme.py        # README 计数 == SUITES 长度
.venv\Scripts\python.exe -B -X utf8 validation\test_docs_index.py          # 文档无孤儿
.venv\Scripts\python.exe -B -X utf8 validation\test_page_route_inventory.py
```

实测结果见 §7「落地实测」。

---

## 六、移植纪律与已知降级（诚实记录）

1. **降级（缺依赖，只在调用期抛，不在 import 期）**：
   `timeseries.fit_garch`（需 `arch`）、`fit_markov_regime`（需 `statsmodels`）。
   本机 **没有** statsmodels/arch/cvxpy/bottleneck。其余上游走 statsmodels 的 7 个
   函数（ADF/EG 协整/Granger/OU/White/Ljung-Box/VIF）已改为 **numpy/scipy OLS 实现**，
   统计定义与返回键不变，并新增自检（`p(−2.86154)=0.05`、`p(−3.43035)=0.01` 等查表自证）。
2. **修掉的上游缺陷（4 个）**：
   - `portfolio.quasi_diagonalize` 在非法 linkage 上 `while True` **死循环**（已加形状/
     子节点校验，合法输入输出逐字节不变）；
   - `factor_costs` 在 adv 缺失/为 0 时把成本算成 **NaN**（已 `fillna(0)`，并断言
     `nan_adv_total=0.0`）；
   - `factor_costs` 导入了 `linear_impact/sqrt_impact` 却**从未调用**（改为真正走
     `core.impact`，自检钉住等价）；
   - `drawdowns` 在 pandas 3.0 下把字符串基线标签**强制成 `NaT`**（已改为 object 索引构造）。
3. **未移植（及原因）**：
   - `quantlib/fundmath.py`、`performance.py`、`artifact.py`、`valuation/`：依赖
     `src.entities.cashflow/models`，属「基金/公司估值」域，与本轮量化/回测/因子/策略
     无关，且会拖入 3 个新模块域；
   - `backtest/runner.py`、`engines/`（11 个市场引擎）、`loaders/`（26 个数据源）：
     目的就是**不**再造一套撮合；DSHQuant 已有唯一 T+1 引擎；
   - `strategy_store/adaptation*.py`、`strategy_discovery/{evidence_harness,facade}.py`：
     绑定上游 backtest runner 的 run 目录布局与工具注册表，DSHQuant 侧没有同构物；
     其中**证据门**已保留为纯函数 `evidence.evidence_verdict`。
4. **文件体积**：`quantlab/` 共 **557 个 .py / 2.2 MB**（其中 zoo 494 个）。
5. **未改 CHANGELOG.md**：本轮有另一并发会话在写 CHANGELOG（17:55 仍在改），
   为避免互相覆盖，本轮不触碰该文件。

---

## 七、落地实测

见本文件同名段落（§5.1~§5.4）与下表。所有数字均为本机 `D:\DEEPSEEK\DSHQuant`
在 **2026-12-06 18:0x** 的实测输出，可逐条复跑。

| 项 | 实测 |
|---|---|
| 四层 selftest | **75 / 0** |
| 六套守卫 | **53 / 0**（8+10+7+9+10+9） |
| 第九套件 | 见 §5.4 实跑（164 → **170**） |
| `/api/quantlab/*` | 11 个端点全部 200（起 8891 端口实例实测后关闭） |
| CLI | `status/zoos/alphas/bench/deepcheck/riskxray/regime/strategies/decay/selftest` 全部 rc=0 |
| 真实数据 | bars.db 数据日 **2026-12-04**；面板 950 日 × 40 只；基准 708 根 |
| 生产写入 | **0**（只读库；`output/quantlab/` 仅 `--write` 时落 JSON） |

### 7.1 并发会话造成的**非本轮**红项（如实登记，不当成本轮成绩）

本轮作业期间，同一仓另有会话在移植 zzshare / qstock / myhhub / tick-stock-panel /
quant-dashboard / em·tdx 桥接（R788~R792），它们**尚未登记**自己新增的文档/页面/配置，
因此下列守卫在收尾时是红的——**与本轮改动无关**，本轮文件均不在其清单里：

| 守卫 | 红项 | 内容 |
|---|---|---|
| `test_docs_index.py` | B1 孤儿文档 | `zzshare移植与多源效率调度_20261206.md`、`专业财务数据评估_20261205.md`、`信号落盘与归因_20261206.md`、`功能新增表_20261205.md`、`同花顺三策略移植_20261206.md`、`同花顺移植_20261206.md`（数量随并发推进变化） |
| `test_page_route_inventory.py` | C1 未登记页面路由 | `/em`、`/em.html`、`/tdx`、`/tdx.html` |
| `test_config_template_coverage.py` | B1 缺 `.example` | `config/factor_rules.yaml`、`strategies_dsl.yaml`、`tasks_auto.yaml` |
| `test_config_inventory.py` | B4 逐份表落后 | 同上 3 份未进 `config/README.md` |

本轮**自己的**两份文档（`移植Vibe-Trading量化能力_20261206.md`、`今日状态快照_20261206.md`）
已登记进 `docs/README.md`；`/api/quantlab/*` 属 API 路由，未被页面路由守卫计入。

---

## 八、后续可做（不在本轮）

1. 把 `bench --zoo all` 的**全库 478 alpha 一次跑完**并归档（约 8~15 min/池），
   形成「A 股 alpha 存活表」；再把 confirmed_alive 送九步。
2. 把 `decay` 接进每日链：对 `factor_pool` 里的在池因子每日写 `BenchResult`，
   由 `evaluate_strategy_decay` 出 `decayed/critical` 提示（**只提示不自动下线**）。
3. 把 `risk_xray` 接进决策页持仓区（逐标的波动贡献 + 相关性），替代当前只显示权重。
4. `fit_garch`/`fit_markov_regime` 若需要，再单独评估装 `arch`/`statsmodels`（本轮
   明确不装，避免动 venv）。

*记录：2026-12-06 · 上游 HKUDS/Vibe-Trading（MIT）· 移植契约见 `quantlab/PORTING.md`*
