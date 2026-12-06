# 国泰君安 Alpha191 因子库

> 来源：国泰君安证券 2017-06 研报《基于短周期价量特征的多因子选股体系——数量化专题之九十三》
> 定位：**短周期价量因子**，191 条全量纳入 DSHQuant 因子库
> 状态：**已纳入因子池（candidate，191 条本地可算）**；方向未评估 → 不得直接接入策略
> 仅供研究学习，不构成投资建议。

---

## 1. 交付物清单

| 文件 | 职责 |
|---|---|
| `config/alpha191_factors.yaml` | **因子目录（唯一真源）**：191 条 id/formula/fields/ops/vars/note |
| `config/alpha191_factors.yaml.example` | schema 模板（主目录缺失时兜底，缺省不崩溃） |
| `factors/alpha191/parser.py` | GTJA 公式语言 → 表达式树（词法/语法，非法公式直接报错） |
| `factors/alpha191/ops.py` | 时序/截面/逐元素算子（pandas 向量化）+ **消歧记录** |
| `factors/alpha191/engine.py` | 目录加载 + 面板构建（bars.db）+ 求值 + 单序列契约 |
| `scripts/register_alpha191.py` | 注册进因子池 + 产出「三件套」暂存件 |
| `validation/test_alpha191.py` | 回归验证（可解析 / 可计算 / 非退化 / 抽样 RankIC） |
| `factors/pool/lifecycle.py` | `--register-alpha191` 批量注册（candidate） |
| `factors/signal_family.py` | 信号族自动归类（`alpha191_*` → 量价） |
| `factors/factor_engine.py` | 47 条单序列可用因子接入 `FACTOR_FUNCS` |

**命名规范**：`alpha191_NNN`（NNN = 研报因子序号）。
加前缀是为了避免与本工作区已有的 WorldQuant Alpha101 因子（`alpha001`~`alpha101`）
**重名冲突** —— 两套因子集在 001~101 号上编号完全重叠。

---

## 2. 来源与合规边界

- **公式文字**：研报原文 191 条（GTJA 原始表达式），逐条转录为目录 `formula` 字段。
- **消歧参照**（仅用来判定研报漏参/歧义，**不复制其代码**）：
  - DolphinDB `gtja191Alpha` 模块（`docs.dolphindb.cn`）——可执行实现，用于逐因子核对算子语义与漏参
  - JoinQuant `jqlib.alpha191` 公式字典——第二条独立转录，用于校对公式文字
- 未采用任何"无 license"仓库的代码（`popbo/alphas` 等仅出现在检索结果中，未并入）。
- 行情数据来自 bars.db（本地私有缓存，不分发）；本文件与代码不含任何行情数据切片。

---

## 3. 用法

```python
from factors.alpha191 import load_catalog, compute, build_panel, factor_ids

cat = load_catalog()                       # {id: {formula, fields, ops, family, needs, ...}}
panel = build_panel(start="2024-01-01", sample_n=300)   # 300 只 × OHLCV 面板
s = compute("alpha191_001", panel)         # → DataFrame(日期 × 股票)
df = compute("191_1", panel, check=False)  # id 归一：alpha191_1 / 191 / alpha1 均可
```

```bash
# 1) 注册进因子池（candidate）
.venv\Scripts\python.exe scripts/register_alpha191.py --summary --register

# 2) 回归验证（可解析/可计算/非退化 + 抽样 RankIC）
.venv\Scripts\python.exe validation/test_alpha191.py --n-codes 300 --ic 12

# 3) 产出「三件套」暂存件（daily_scores rank + factor_manifest）
.venv\Scripts\python.exe scripts/register_alpha191.py --emit-scores --n-codes 300
```

面板字段：`open/high/low/close/preclose/volume/amount/turn/vwap/ret/index_open/index_close`
（`vwap = amount/volume` 推导；指数用 bars.db 的 `SH.000300` 沪深300 日线）

---

## 4. 口径与消歧（逐条理由见 `factors/alpha191/ops.py` 消歧记录）

| 项 | 本库口径 | 理由 |
|---|---|---|
| `RANK(X)` | **截面**百分位（同日跨股票） | 研报 RANK 为截面算子，`TSRANK` 才是时序 |
| `DELAY/SUM/MEAN/STD/TSMAX/...` | 窗口未满 → NaN | 不提前出值，避免前视 |
| `STD(X,N)` | 样本标准差（ddof=1） | pandas / DolphinDB `mstd` 默认 |
| `TSRANK(X,N)` | 窗口内当前值百分位 ∈ (0,1] | DolphinDB `mrank(percent=true)` |
| `SMA(X,N,M)` | 中国式 EWM(alpha=M/N) | 研报通式 `Y=(M·X+(N-M)·Y')/N` |
| `DECAYLINEAR/WMA(X,N)` | 线性衰减加权（最近权重 N） | 研报"线性衰减加权平均" |
| `SUMAC(X,N)` | 加权和（最近权重 N，不归一） | 与 DECAYLINEAR 同权 |
| `HIGHDAY/LOWDAY(X,N)` | 极值位置 1-based ∈[1,N] | 由 a103 公式反推，等价"距极值天数" |
| `MIN/MAX(X,k)` | k 为 ≥2 整数常量 → **时序窗口**；k=0/1 → 逐元素 | 研报两种写法混用（`MAX(X,3)` vs `MAX(X,0)`） |
| `MAX(X)` / `MIN(X)` 单参 | **截面**最大/最小（同 DolphinDB `rowMax/rowMin`） | a165/a183 未给窗口 |
| `DELAY(X)` 单参 | 等价 `DELAY(X,1)` | GTJA 简写（a190 等） |
| `CORR/COVARIANCE/REGBETA/REGRESI` 最小样本 | 窗口 N 为回看跨度，有效配对 ≥ `min(N, max(3, ⌈0.2N⌉))` | 被 `FILTER` 抽稀后若要求满窗口则恒为 NaN（a149 实测覆盖率 0） |
| `SELF`（自引用） | **不支持** → 列为缺口 | a143 为递归因子，需专用递归求值 |

**失效口径提醒**：2019 年前 `turn` 类结论作废（AGENTS.md）；Alpha191 不依赖 turn，
但依赖 `volume/amount`，早期数据缺失处自动为 NaN。截面类因子（含 `RANK`）在
**单只股票序列上恒为常数**，必须走面板 `compute(fid, panel)` 口径。

---

## 5. 转录修订台账（研报原文有误处，逐条有依据）

> 原则：**只订正"研报漏参/转录错位"，不改因子经济含义**；每条修订都写进目录 `note` 字段。

| 因子 | 问题 | 订正依据 |
|---|---|---|
| a010 | `MAX(...)^2),5` 括号错位（窗口逗号在 MAX 外） | DolphinDB `gtjaAlpha10`（`mmax(X,5)`） |
| a023 | 首个三目缺 `:`（写作 `,0)`） | `gtjaAlpha23` 可执行实现 + 同式另两处 `:0)` |
| a052 | 引用未定义中间数 `L` | `gtjaAlpha52`（`L` = LOW） |
| a054 | `STD(ABS(CLOSE-OPEN))` 漏写窗口 | `gtjaAlpha54`（10）+ 同式 `CORR(...,10)` |
| a069 | 引用未定义 DTM/DBM | `gtjaAlpha69` → 写入 `vars` |
| a116 | `SEQUENCE` 缺窗口 | `gtjaAlpha116`（`linearTimeTrend(close,20)` 斜率） |
| a127 | 外层 `MEAN` 漏写窗口 | `gtjaAlpha127`（12） |
| a146 | 括号错位、分母错位 | `gtjaAlpha146`（A=日收益, B=SMA(A,61,2), 返回 `MEAN(A-B,20)*(A-B)/MEAN(B²,60)`）→ `vars` |
| a159 | 原转录 `HGIH` | 拼写订正为 HIGH |
| a164/a190 | 原转录折行断字（`D ELAY`/`C LOSE`） | 去空白后自然订正 |
| a165/a183 | `SUMAC(X)` 漏写窗口 | 同式 MEAN/STD 均 48（a183 为 24），DolphinDB 用 `msum(...,N)` |
| a166 | 尾部缺乘号 + SUM 内层错位 | `gtjaAlpha166` 可执行实现 |
| a172/a186 | 引用未定义 HD/LD/TR | `gtjaAlpha172/186` → 写入 `vars` |
| a180 | 三目真值分支少一个右括号，且尾部多一个 | 括号配平 + `gtjaAlpha180` 可执行实现 |
| a181 | 分母 `SUM` 漏写窗口 | `gtjaAlpha181`（20） |
| a083/a099 | 原转录 `COVIANCE` | 拼写订正为 COVARIANCE |
| a131 | 原转录 `DELAT` | 拼写订正为 DELTA |

---

## 6. 缺口台账（显式声明，不编造）

| 因子 | 缺口 | 处置 |
|---|---|---|
| `alpha191_030` | 需 Fama-French 三因子收益（MKT/SMB/HML），本地无 HML 构造数据 | `needs: ff3`，不注册进池 |
| `alpha191_143` | 自引用递归因子（`SELF` 依赖自身前期值） | `needs: recursive`，不注册进池（待专用递归求值器） |

---

## 7. 验证结果（`validation/test_alpha191.py`，300 只 × 726 交易日）

| 项 | 结果 |
|---|---|
| 公式解析 | **191 / 191 通过** |
| 本地可算 | **189 / 189 计算成功**（0 失败） |
| 退化体检 | **1 条**：`alpha191_138`（60 日均量的 17 日时序排名在 5 日窗口内 34% 无变异 → 相关系数无定义）→ 属**公式固有退化**，入池前需换口径或淘汰 |
| 抽样 RankIC（12 条） | 例：`alpha191_005` IC=+0.033 / ICIR=+0.29；`alpha191_003` IC=-0.032；`alpha191_001` IC=+0.022（ICIR=IC均值/IC标准差，日频不年化） |

> ⚠️ 上述 IC 仅 300 只抽样的**方向参考**，不是入池结论。按 AGENTS.md，入池必须走
> **九步验证链**（分年度 / 双中性 / 与 `turn_low` 正交 / 容量 / 组合层 T+1）。

---

## 8. 入池状态与后续动作

- **当前状态**：`data/cache/factor_pool.db` 中 189 条 `alpha191_*`，状态一律 `candidate`，
  `direction=0`（方向未评估）→ 不进策略、不进组合。
- **三件套暂存件**：`output/alpha191/`（`daily_scores_*.csv` + `factor_manifest_*.json`，
  `category=alpha191` → 主系统消费端自动归"量价"族）。
  ⚠️ **不写入外部因子池目录** —— 外部因子池是独立生产方，未经九步验证直接落盘 = 绕过入池闸门。
- **后续动作（按优先级）**：
  1. **方向评估**：对 189 条跑 T 日因子 × T+1 日收益的全量 RankIC + 分年度，定 `direction`
  2. **去重闸门**：与锚点（`reversal20 / sentiment / turnover / lowvol / amihud / limup_ex_5 /
     turn_std20`）算 Spearman，|corr|>0.8 必弃、>0.5 二选一
  3. **组合层实测**：Top10% 市值中性、季度调仓、净超额 >+0.3pp
  4. **淘汰 `alpha191_138`** 或换窗口口径重做
  5. 通过者按契约并入外部因子池（三件套），并回写因子池 `active`
