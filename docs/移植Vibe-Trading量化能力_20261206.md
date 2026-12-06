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

### 5.1 六套守卫（已挂进第九套件；本日后又加 1 条，套件 164 → 170 → 171，见 §九④）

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
.venv\Scripts\python.exe -B -X utf8 validation\test_stress_suites.py        # 第九套件 171 条（170 + 三项后续守卫）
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
| 六套守卫 → 七套守卫 | **68 / 0**（8+10+7+9+10+9 + 三项后续 15，见 §九④） |
| 第九套件 | 见 §5.4 实跑（164 → **170**）；三项后续后 **171**（§九④） |
| `/api/quantlab/*` | 11 个端点全部 200（起 8891 端口实例实测后关闭） |
| CLI | `status/zoos/alphas/bench/deepcheck/riskxray/regime/strategies/decay/selftest` 全部 rc=0 |
| 真实数据 | bars.db 数据日 **2026-12-04**；面板 950 日 × 40 只；基准 708 根 |
| 生产写入 | **0**（只读库；`output/quantlab/` 仅 `--write` 时落 JSON） |

### 7.1 第九套件全量实跑（170 条）与**非本轮**红项

```powershell
.venv\Scripts\python.exe -B -X utf8 validation\test_stress_suites.py
# -> PASS 155 / FAIL 15（耗时 ~35 分钟；本轮 6 条 quantlab 守卫全部 OK/rc=0）
```

**本轮 6 条全部通过**（套件内原文）：

```
OK  test_quantlab_core.py      rc==0  尾部=PASS 8  / FAIL 0
OK  test_quantlab_analysis.py  rc==0  尾部=PASS 10 / FAIL 0
OK  test_quantlab_factors.py   rc==0  尾部=PASS 7  / FAIL 0
OK  test_quantlab_strategy.py  rc==0  尾部=PASS 9  / FAIL 0
OK  test_quantlab_adapters.py  rc==0  尾部=PASS 10 / FAIL 0
OK  test_quantlab_api.py       rc==0  尾部=PASS 9  / FAIL 0
```

15 条红**全部来自并发会话/数据态**，逐条已核（本轮文件均不在清单里）。
**2026-12-06 晚续修后：5 条已转绿**（docs_index / page_route / config 模板 / config 清单 / ui_menu），
**剩 10 条**（AGENTS 体积 1、任务态 4、数据态 2、并发会话文件 2、R733 既存 1）：

| 守卫 | 红项（实测） | 归属 |
|---|---|---|
| `test_agents_budget.py` | AGENTS.md **66,260 B** > 60,000（本轮改动前已是 **66,356 B**） | 既存超限；本轮把新增段落压到最短（净 **−96 B**） |
| `test_docs_index.py` | ~~B1 孤儿文档~~ **已清零**（2026-12-06 晚：把并发会话的 **13 份**新文档补登进 `docs/README.md`；`test_docs_index` 现 **16/0**） | 已处置 |
| `test_page_route_inventory.py` | ~~C1 未登记页面路由~~ **已清零**：`/em`、`/tdx` 补登 `config/page_inventory.yaml`（守卫 **30/0**，G1 亦绿） | 已处置 |
| `test_config_template_coverage.py` / `test_config_inventory.py` | ~~3 份配置缺模板/未进表~~ **已清零**：新增 `strategies_dsl.yaml.example`；`factor_rules.yaml`/`tasks_auto.yaml` 按「脚本自动生成产物」登记为非配置；`config/README.md` 由 `gen_config_inventory.py --apply` 重生成（**4/0**、**10/0**） | 已处置 |
actor_rules.yaml/	asks_auto.yaml 按「脚本自动生成产物」登记为非配置；config/README.md 由 gen_config_inventory.py --apply 重生成（**4/0**、**10/0**） | 已处置 |
| `test_task_install_parity.py` | 配置 **46** vs 机器 **45**，缺装 `LWQuant-Dashboard` | 并发会话（新增 10 条任务未装机） |
| `test_task_health.py` | `LWQuant-EmTdxPipeline` failed、`LWQuant-DatasourceUpdate` 仍挂账 | 并发会话 |
| `test_contract_freshness.py` | B1 契约表滞后（`bar_meta`=2 等，允许 7） | 数据态 |
| `test_script_bootstrap_order.py` | `data/eastmoney_source.py` import@L67 早于引导 | 并发会话（17:54 改动该文件） |
| `test_assertion_strength.py` | `validation/test_gm_source.py:130[vacuous]` | 既存（R733） |
| `test_ui_menu_flat.py` | ~~兜底菜单断言写死 16 项~~ **已修**：并发会话把「通达信/东方财富」并入一级菜单（真源 **18 项**）⇒ 契约快照 `FLAT_IDS` 同步为 18（守卫 **18/18 全通过**），`config/ui_menu.yaml` 头注释同步 | 已处置 |
| `test_downloader_fixes_A.py` | 与并发新增下载器改动相关（**未处置**：属并发会话的下载器逻辑） | 并发会话 |
| 	est_downloader_fixes_A.py | 与并发新增下载器改动相关（**未处置**：属并发会话的下载器逻辑） | 并发会话 |

> 另注：套件包装器自身有「`rc==0` 却显示 `XX`」的既有计数缺陷（AGENTS.md R360 已登记），
> 上表是按**各测试自己的 PASS/FAIL 行**核对后的真实归属。

本轮**自己的**两份文档（`移植Vibe-Trading量化能力_20261206.md`、`今日状态快照_20261206.md`）
已登记进 `docs/README.md`；`/api/quantlab/*` 属 API 路由，未被页面路由守卫计入
（`test_openapi_drift.py` 实跑 `PASS 5 / FAIL 0`）。

---

## 八、后续可做（不在本轮）

> ★**2026-12-06 晚已执行 §九 三项**（① 全库存活表 ② 衰减进日链 ③ 持仓风险进决策页）；
> 下面保留原计划文本，已完成项在 §九 标注。

1. 把 `bench --zoo all` 的**全库 478 alpha 一次跑完**并归档（约 8~15 min/池），
   形成「A 股 alpha 存活表」；再把 confirmed_alive 送九步。—— **已完成，见 §九①**
2. 把 `decay` 接进每日链：对 `factor_pool` 里的在池因子每日写 `BenchResult`，
   由 `evaluate_strategy_decay` 出 `decayed/critical` 提示（**只提示不自动下线**）。—— **已完成，见 §九②**
3. 把 `risk_xray` 接进决策页持仓区（逐标的波动贡献 + 相关性），替代当前只显示权重。—— **已完成，见 §九③**
4. `fit_garch`/`fit_markov_regime` 若需要，再单独评估装 `arch`/`statsmodels`（本轮
   明确不装，避免动 venv）。
5. `fundamental` zoo（21 个 alpha）缺 `fund:*/val:*` 财务估值宽表：接成面板后
   存活表即可覆盖全部 5 个库（见 §九① 的实测缺口）。

---

## 九、三项后续落地（2026-12-06 晚）

### 九① `bench --zoo all`：全库 alpha 存活表并归档

> ★**后续已补齐**：`fundamental` 库当时因缺 `fund:*`/`val:*` 宽表未测（4/5 库、436 个）；
> 2026-12-06 晚接通财务估值宽表（见 **§十**）后重跑为 **5/5 库、474 个**。

```powershell
.venv\Scripts\python.exe -m quantlab bench --zoo all --n 100 --start 2023-01-01 `
    --end 2025-12-31 --horizon 5 --top 20          # 自动归档（--no-archive 可关）
.venv\Scripts\python.exe -m quantlab survival       # 读最近一次归档（不重算）
```

**一次取数、逐库跑完**（`run_all_zoos` 复用同一面板 ⇒ 五库 `alpha_t` 严格可比；
`elapsed_s=117.84`）。实测（100 只成交额 top / 727 根 / h=5 / 5 seeds）：

| 库 | 可测 | confirmed_alive | train_only | noise | reversed_strict | 存活率 |
|---|---|---|---|---|---|---|
| alpha101 | 82 | 4 | 6 | 68 | 4 | 4.9% |
| gtja191 | 188 | 5 | 8 | 142 | 33 | 2.7% |
| qlib158 | 154 | 1 | 10 | 132 | 11 | 0.7% |
| academic | 12 | 0 | 3 | 8 | 1 | 0.0% |
| fundamental | — | — | — | — | — | 需 `fund:*`/`val:*` 面板（未接入，非代码问题） |
| **合计** | **436** | **10** | 27 | 350 | 49 | **2.3%** |

* **10 条 confirmed_alive，但按公式/数指纹去重只有 8 个独立发现**：
  `gtja191_042 ≡ alpha101_040`、`gtja191_120 ≡ alpha101_042`（跨库同式重复，
  表里以 `dup_of` 标注）——不标就会把「1 个信号」读成「2 个」。
* 头部：`alpha101_040 alpha_t=5.824（OOS 3.551、IC 4.39% vs 随机 −0.02%）`、
  `alpha101_042 5.713`、`gtja191_172 5.619（OOS 4.008）`、`qlib158_rsqr20 5.561（OOS 4.245）`、
  `gtja191_186 5.138`。
* 归档产物（3 个）：`output/quantlab/alpha_survival_<stamp>.json`、
  `alpha_survival_latest.json`、`alpha_survival_latest.md`（含各库存活率 + 存活清单）。
* 与既有结论一致：**qlib158 存活率 0.7%、gtja191 2.7%** —— 本仓此前「全量入池不可行」
  的判断得到随机对照口径的复现；不同点是这次能说出「为什么」（142+132 条与随机不可区分、
  33+11 条显著反向）。
* **缺口如实**：`fundamental` 库 21 个 alpha 需要 17 个 `fund:*` + 4 个 `val:*` 列，
  本仓财务表尚未接成宽表 ⇒ 存活表覆盖 **4/5 库（436/478）**，不是「跑完了 478」。

### 九② 因子衰减体检进每日链（只提示，不自动下线）

新作业 `quantlab/jobs/decay_daily.py` + 日链步骤
`run_step("因子衰减体检（quantlab·只提示）", timeout=600, soft=True)`（插在「因子池报告」之后）。

* **观测来源**：`factor_pool.db::factors`（在池 = `active`/`monitoring`，实测 **65 个**）×
  `unified.db::factor_health_snap`（**2,538 条**逐日快照，2026-09-14~11-30）里的 `icir120`。
* **幂等**：按 (因子, 日期) 去重后写入 quantlab 策略库 ⇒ 首轮写入 **2,538** 条，
  第二轮 `n_observations_added=0`。
* **判定**（`evaluate_strategy_decay`，基线/近窗各 5 条）：实测
  **critical 5 / decayed 2 / warning 4 / healthy 54 / 数据不足 0**，产物
  `output/quantlab/decay_alerts_<日期>.json` + `decay_latest.md`。
* **只提示的铁证**：作业跑完整轮后 `factor_pool.db` 的 **mtime/size 一字节未变**
  （守卫 B3 断言）；作业内**不存在**任何 `update_status` 调用。
* `--strict` 在有 critical 时返回 1（给测试/巡检用）；日链里是 `soft=True`，
  告警作业失败**不会**把整条日链判失败。
* **退化离散度的如实处理**：近窗 IC 几乎无波动时 `IR = mean/std` 会爆到 `1e15` 量级
  （实测 `rolling_ir=7755784537672866.0`）。API 层按上游「离散度为 0 ⇒ 比率未定义」的
  同一约定，把 `|IR|>1e4` 置 `null` 并标 `metrics.degenerate_dispersion=["rolling_ir"]`，
  **不**让它冒充一个极端好的 IR。

### 九③ 持仓风险进决策页持仓区

服务端 `GET /api/quantlab/holdings_risk[?codes=A,B&days=250&weights=A:0.6,B:0.4]`
（`quantlab/adapters/holdings.py`）：持仓来自 `deck/live_api.live_holdings()`（单一真源），
价格用 `bars.db` qfq 收盘，风险用 `compute_risk_xray`，回撤**从最早建仓日起算**
（不拿建仓前的假设曲线算持仓回撤）。实测（当前 2 只持仓）：

```text
恒瑞医药 600276.SH + 富森美 002818.SZ（等权 0.5/0.5）
年化波动 22.83% · 本段回撤 −7.33%（2026-09-11 起 55 根）
波动贡献 59.83% / 40.17%（Σ = 22.8250% == 组合年化波动，1e-10）
相关性 max 0.22 · 分散比 1.27 · 响应 1,423 B
```

页面 `ui_v2/pages/pitch.html` 在「当前持仓」状态条下新增 `#holdings-risk-body`
（页面只 fetch `/api/quantlab/holdings_risk`，**不硬编码任何数字**；失败静默隐藏）。
Deck 已按仓内纪律重启（`stop_deck.ps1` + `start_deck_detached.ps1`，WMI 分离，PID 19480），
`GET /pitch` 200 且含该块，`GET /api/quantlab/holdings_risk` 200/1548 B；
`test_page_route_inventory` 的 G1「常驻 Deck 不旧于核心模块」由红转绿。

性能：进程内冷调 **1.71 s**（import 0.70 + 算 1.01），同一参数第二次命中缓存 **0 ms**
（API 层 TTL 120 s）。Deck 刚重启的首个请求曾见 8.7 s，是启动期后台任务争用，
不属于该端点本身；稳态 0.6~0.9 s。

### 九④ 三项的守卫（新增 1 条，套件 **170 → 171**）

`validation/test_quantlab_followups.py` **PASS 15 / FAIL 0**（约 25 s），关键反证：

| 反证 | 现象 |
|---|---|
| 库级失败 | `status=error` + `skipped_reason`（不静默 0） |
| 同式去重 | 归一化公式相同 / 数指纹相同 → 都标 `dup_of`，`unique_alive` 正确 |
| 衰减判据 | 稳定序列 `healthy`、骤降序列 `critical` |
| **只提示** | 跑一轮前后 `factor_pool.db` mtime/size **不变** |
| 日链安全 | 步骤字面名在、`soft=True` 在调用里 |
| 持仓反证 | 无行情代码 → `ok=false`（不编风险数字） |

复跑：

```powershell
.venv\Scripts\python.exe -B -X utf8 validation\test_quantlab_followups.py     # PASS 15 / FAIL 0
.venv\Scripts\python.exe -B -X utf8 validation\_selfcheck_readme.py           # S3: AST 171 == README 171
```

*记录：2026-12-06 · 上游 HKUDS/Vibe-Trading（MIT）· 移植契约见 `quantlab/PORTING.md`*

---

## 十、财务 / 估值宽表接通（2026-12-06 晚 · 补到 5/5 库）

问题：
undamental zoo 的 21 个 alpha 要的是**算好的列**（
und:roe/
und:accruals/
al:pb…），
而本仓的财务数据是**报表行**（累计、元、带公告日）⇒ 那一层「行 → 宽表」缺，--zoo all
只覆盖 4/5 库（436 个）。

新模块 quantlab/adapters/fundamental.py（PIT 宽表），并在
uild_factor_panel(with_fundamentals=True) 挂进因子面板：

| 来源 | 提供 | 口径 |
|---|---|---|
| 
inance_ts.db::financials_ts | revenue / net_income / 归母权益 / 总资产 / CFO / 总股本 | **YTD 累计**、元、nn_date 有审计（
inancials_ts_anndate_audit）+ vailable_at |
| 
inance_ext.db::income | operating_income（oper_profit） | 单季、元 |
| 
inance_ext.db::balance | cash / tot_liab | 时点、元 |
| 
inance_ext.db::cashflow | capex（cash_pay_acq_const_fiolta） | **YTD 累计**、元 |
| 
inance_ext.db::pershare_index | gross_margin（%） | 75,990/76,004 有值 |
| 
aluation.db::valuation_daily | pb_mrq / ps_ttm | 日频 |
| 
inance_ext.db::dividend_factors | dv_ttm | interest 是**每 10 股派息**，无公告日 ⇒ 用**除权日**（只会更晚） |
| stock_basic.db | sector（行业） | 静态分类 |

**三条口径（每条都踩过坑）**

1. **先判「累计 vs 单季」再求和**。cashflow 与 
inancials_ts 是 YTD 累计，
   income 是单季。判据：按会计年度分组，同一年内非递减的年份 ≥60% ⇒ 累计，按年差分回单季。
   首版把 4 个累计季相加 ⇒ 600519 的 CFO TTM 变 **226B**（真值 ~61B）、
   ccruals 由 **+0.076 变 −0.259**。
2. **PIT 用公告日，不用报告期**。TTM 的可用日 = 这 4 个单季里**最晚的公告日**。
   实测：600519 2024 年报（营收 **174.14B**，nn_date=2025-04-03）
   在 **2025-04-02 仍不可见**（当日值 = 三季报 TTM **168.37B**），**2025-04-03 当天**才变成 174.14B。
3. **单位统一为元/股**：close × shares_diluted 就是元市值，与 
evenue_ttm 同量纲。

**已知代理口径（如实标注，不假装是原式）**

* 
und:gross_profitability：FF 原式要「营收 − 营业成本」，但 income.cost_of_goods_sold
  在本仓只有 **528 / 81,733** 有值（EM 未提供），营业总成本 及费用拆项同样只有 0.6% 覆盖
  ⇒ 用**毛利率反推毛利**。★口径必须是「**累计毛利率 × 累计营收 = 毛利_cum**」，
  再按年差分回单季、TTM 求和（逐期自洽）；**不能**写成「累计毛利率 × TTM 营收」
  （首版就是这么写的：把累计比率乘在 TTM 金额上）。实测两法在 30 只样本上
  **中位差 1.05%、p90 16.5%、最大 33.9%**（季内毛利率波动大的票会被拉偏）。
  银行/券商毛利率为 0 或负 ⇒ 置 NaN（不填 0）。
* 
und:shares_diluted 用 
inancials_ts.total_share，缺时回落 capital.total_capital（月度时点）。
* 主源选 
inancials_ts 而非 
inance_ext：同一指标两库差 1~2%
  （600519 2024 营收 174.14B vs 四季加总 170.91B），本仓的契约/审计都建在 
inancials_ts 上。

**接线修正（否则 20 个只测 6 个）**：quantlab/factors/universes.py 的 csi300
原先只声明了 
al: 列源，split_supported_alphas 会把 14 个 
und:* alpha
**当成「该池装不出来」静默排除**（实测 fundamental zoo 只测了 6 个）。补上 
und: 列源后
**20/20 全测、0 跳过**。

**实测（重跑 ench --zoo all）**

| 库 | 可测 | confirmed_alive | train_only | noise | reversed_strict | 存活率 |
|---|---|---|---|---|---|---|
| alpha101 | 100 | 4 | 10 | 82 | 4 | 4.0% |
| gtja191 | 188 | 5 | 8 | 142 | 33 | 2.7% |
| qlib158 | 154 | 1 | 10 | 132 | 11 | 0.7% |
| academic | 12 | 0 | 3 | 8 | 1 | 0.0% |
| **fundamental** | **20** | **0** | 5 | 15 | 0 | 0.0% |
| **合计** | **474** | **10** | 36 | 379 | 49 | **2.1%** |

* 覆盖 **5/5 库、474/478** 个 alpha（4 个因预热不足/全 NaN 跳过）；elapsed_s=180.3。
* alpha101 从 82→**100**：sector（行业）随财务宽表一起挂上后，两个 `requires_sector` 类
  alpha 也进了基准。
* fundamental 库 20 个：**0 存活**、5 train_only、15 noise；头部
  
und_fcf_yield alpha_t=3.25（train_only）、
und_leverage 2.42（train_only，低杠杆更优）、
  
und_accruals 2.09（reversed_strict）、
und_roe −1.42（noise，偏反向）。
  —— 与本仓「基本面单因子在本土 3 年窗口里不稳」的既有印象一致，**不因此调整任何池**。
* 守卫：
alidation/test_quantlab_fundamental.py **PASS 9 / FAIL 0**（套件 **171 → 172**），
  含 PIT 可见性、累计/单季往返、跨源一致（pb×权益 / (close×股本) = 1.11~1.12，
  偏差来自 pb 用全部权益/股本口径）、空面板/指数代码反证、三库只读。
