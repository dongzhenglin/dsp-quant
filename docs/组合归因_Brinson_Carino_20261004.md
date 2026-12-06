# 组合归因（Brinson-Fachler + Carino 多期链接）· 落地记录

> 2026-10-04 · 新增 `risk/portfolio_attribution.py` + `validation/test_portfolio_attribution.py`
> + `config/attribution.yaml(.example)` · 复跑命令见 §8 · 全部数字为**本机实测**（非示例）
>
> 上游方法论来源：**`quantskills/skill-portfolio-attribution`**（QuantSkills 组织，
> <https://github.com/quantskills/skill-portfolio-attribution>，**GPL-3.0-only**）的
> `references/methodology.md`。★本仓为 **MIT**，与 GPL 不兼容 ⇒ **本实现是独立复现**：
> 只采用其**公开方法论公式与边界约定**（数学公式不受版权保护），代码结构、命名、报告与自检
> 全部按本仓惯例重写，**未拷贝上游任何一行代码**。

---

## 0. 一句话

把「这段区间的主动收益，是**行业配置**赚的还是**行业内选股**赚的」变成一条可复跑的命令，
并且**算不平就不出报告**（恒等式内建断言），同时给出**实盘持仓**与**回测/工厂候选**两个入口。

```
配置 = (wp_行业 − wb_行业) × (rb_行业 − Rb)
选股 =  wb_行业 × (rp_行业 − rb_行业)
交互 = (wp_行业 − wb_行业) × (rp_行业 − rb_行业)
Σ_行业(配置+选股+交互) ≡ Rp − Rb      （单期恒等式）
Carino 缩放：effect_t × k_t / K  ⇒  Σ_t ≡ Rp_cum − Rb_cum  （区间几何主动收益）
```

## 1. 为什么做（缺口出处，不是凭空加功能）

* `validation/factory_robustness.py:404` 自述：「**未做：Brinson 归因（行业内选股 vs 行业配置拆分）**、
  容量冲击成本、行业中性后的分年/holdout 复验。」——本模块补上其中**第一项**。
* 上游 `skill-portfolio-attribution`（QuantSkills 组织，2371★ 导航仓 `quantskills/quantskills`
  收录）正好提供这套方法学：Brinson-Fachler 单期分解 + Carino 几何链接 + 恒等式运行时断言。
* 本仓此前只有 `risk/factor_attribution.py`（**因子**实战归因：哪个因子实盘最强），
  **没有**「组合 vs 基准按行业拆解」的业绩归因。

## 2. 方法与边界约定（与上游 methodology.md 逐条一致）

| 项 | 口径 | 说明 |
|---|---|---|
| 配置项 | `(wp−wb)(rb−Rb)` | **Brinson-Fachler (1985)**：减掉基准整体收益 `Rb`，使"超配一个整体跑赢基准的行业"记为正贡献（与经典 BHB 的差别正在此） |
| 选股项 | `wb(rp−rb)` | 行业内选股相对该行业基准的胜负 |
| 交互项 | `(wp−wb)(rp−rb)` | 二阶项（主动权重 × 主动选股）；显著大 = 押注集中 |
| 行业内收益 | `rp_ind = Σ_{i∈ind} wp_i·r_i / Σ_{i∈ind} wp_i` | 权重自归一后再算，故 `Σ_ind wp_ind ≡ 1` |
| 组合无该行业持仓 | `rp_ind := rb_ind` | 选股/交互自然为 0 |
| 基准无该行业权重 | `rb_ind := rp_ind` | 超额全部进配置项 |
| 两边皆 0 | 收益记 0 | 防 `0×NaN` 混进报告 |
| Carino 系数 | `k(a,b) = (ln(1+a)−ln(1+b))/(a−b)`；`a=b` 取极限 `1/(1+a)` | 区间系数 `K = k(Rp_cum, Rb_cum)`，逐期效应乘 `k_t/K` |
| 链接后恒等 | `Σ_t 缩放效应 ≡ Rp_cum − Rb_cum` | Carino (1999)；本实现实测残差 1e-14 量级 |

★**口径声明（上游生态里有两套互不兼容的写法，必须二选一）**：QuantSkills 组织内
`skill-portfolio-attribution` 把 `selection` 与 `interaction` **拆开并列**（即上表，本模块采用）；
而 `skill-performance-attribution` 按 Brinson-Fachler 惯例把**交互并入选择**
（`selection = Σ w_p,i(r_p,i − r_b,i)`）。两套各自都能对账，**混用必破坏恒等式**。
本模块**采用前者（三项分列）**并在报告里同时给出三项；若要与后者口径对齐，
合并口径 = `选股 + 交互`（本实现两项恒等相加即得，无需改代码）。

**输入护栏**（不满足直接报错，**不静默处理**）：每期 `Σwp=Σwb=1`（偏离 > `weight_sum_tol=1e-4` 报错）；
`(date,symbol)` 重复主键报错；`|单期收益| > 21%` 只**告警**（多为未复权/停牌复牌脏数据）。

## 3. 本仓实现（比上游强在哪）

| 维度 | 上游 `skill-portfolio-attribution` | 本实现（`risk/portfolio_attribution.py`） |
|---|---|---|
| 行业口径 | 静态行业分类（`symbol,sector` 一列到底） | **PIT 申万**（`sw_industry.db::sw_industry_history`，按**生效日**取当日行业；`--industry-by update` 可改用下发日）⇒ **无行业前视** |
| 收益/执行口径 | 用户提供的长表（框架中立，自行保证） | **与组合引擎逐日同源**：复用 `bt_runner._mark_holds/_limit_down_locked`，并内建 `verify_engine_same_source()`（实测 **max\|Δ\| = 0**，见 §4.3） |
| 数据来源 | 不含任何数据库适配器（刻意的安全边界） | 直接读本仓 `bars.db`/`sw_industry.db`/`logs/portfolio_*.json`（本地系统内部，无需导出） |
| 入口 | 仅"持仓文件" | **两个入口**：`--strategy/--tokens/--score-file`（回测与**因子工厂候选**）+ `--portfolio`（实盘持仓 json） |
| 基准 | 默认"持股等权"，可选沪深300（提示前视风险） | `universe`（当日有效池成员等权，**默认**）/ `held_union`（区间内曾持有过的股票等权，上游同款）；**明确不支持沪深300**（本机只有单时点成分权重，回套历史=成分前视） |
| 输出 | txt + json + 自包含 HTML | 终端文本 + `研究_*.md` + JSON 归档（HTML 未做，见 §7） |

代码结构（两层分离，便于单测）：

```
纯数学核心（无 IO）    kappa / carino_scales / brinson_single_period / brinson_multi_period
数据适配层            industry_matrix（PIT 申万，向量化）/ engine_hold_matrix / engine_daily_returns
                     portfolio_weights_from_json / benchmark_weights / build_long_panel
校验与审计            validate_panel（护栏）/ verify_engine_same_source（同源）/ audit_return_definitions（口径审计）
报告层                render_text / render_md / _industries_payload
```

★`industry_matrix` 是**向量化重写**（全表 12,925 行一次读入 + `searchsorted` 定位行业区间）：
逐日调 `data/industry_asof.industry_asof()` 会因 `lru_cache(maxsize=32)` 在 1,500 个交易日上
**全部未命中**（≈全表扫描 1,500 次）。向量化版与官方那一个**逐格相等**（由回归用例 B1/B3 钉死）。
★**列名 = 调用方传入的代码原样**（不外泄裸码）：面板列是 `600519.SH` 格式，若返回裸码，
`reindex(columns=...)` 会**静默全落空**——开发中实测踩到（整池被归入 `未分类`、配置/交互恒为 0），
已作为 B 组用例固化。

## 4. 验证（全部可复跑）

### 4.1 自检 13/13（数学恒等式 + 护栏）

```bash
.venv\Scripts\python.exe -X utf8 risk\portfolio_attribution.py --selftest
```

| # | 用例 | 实测 |
|---|---|---|
| 1 | 单期恒等式 Σ三项 == Rp−Rb | 残差 8.67e-19 |
| 2 | 零主动组合三项全 0 | < 1e-15 |
| 3 | 纯配置组合 选股+交互 ≈ 0 | 5.87e-19 / −3.23e-19 |
| 4 | 行业权重相同 → 配置/交互 ≈ 0 且**选股 ≠ 0** | alloc −1.56e-19 · sel 1.30e-4 |
| 5 | Carino 多期链接恒等式 | 残差 3.97e-16 |
| 6 | 链接后面板合计 == Σ行业合计 | 通过 |
| 7 | `kappa(a,a)` 极限 = 1/(1+a) | 通过 |
| 8 | 零权重行业不产生 NaN | 通过 |
| 9 | 权重加总守卫（应报错） | 通过 |
| 10 | 重复主键守卫（应报错） | 通过 |
| 11 | \|收益\|>21% 触发告警 | 通过 |
| 12 | 单行业极端配置恒等式 | 通过 |
| 13 | 行业缺失 → `未分类` 桶且权重守恒 | 通过 |

### 4.2 契约回归 16 项（`validation/test_portfolio_attribution.py`）

```bash
.venv\Scripts\python.exe -X utf8 validation\test_portfolio_attribution.py     # 结果：全部通过
```

A 组（数学，3 项）· B 组（**PIT 行业与 `data/industry_asof.py` 逐格一致**，4 项）·
C 组（实盘持仓适配：每日 Σwp=1 / 退出后不再持有 / 脏行如实记录 / **`over_limit` 不计入持仓**，5 项）·
D 组（配置与 CLI 入口，4 项）。

### 4.3 引擎同源校验：max|Δ| = 0

`verify_engine_same_source()` 每次运行都会执行：本模块复刻的持仓矩阵算出的日收益序列，
与 `backtest/bt_runner._period_backtest` 的输出**逐日比较**，不相等即拒绝出报告。

```
实测（300 只池 / 1539 个交易日 / turn_low20 / topn=20 / 20 日调仓）：max|Δ| = 0.000e+00
```

### 4.4 口径审计：同仓两版日收益定义差 12/1539 天

```bash
.venv\Scripts\python.exe -X utf8 risk\portfolio_attribution.py --audit-return-defs
```

```
n_days=1539  n_days_differ=12  max_abs_diff=0.001227  worst=2026-09-16
差异日：2020-09-23 · 2025-08-04/05/06/07/08/12/13/14/15 · 2026-09-16 · 2026-09-30
```

★**这是一个真实的仓库内口径分叉**：`backtest/bt_runner._holds_to_returns` 用
`close.pct_change()`，而 `factors/factory/panel.py` 的面板用 `ret = close/preclose − 1`；
组合层日收益最大差 1.23e-3。归因必须与**产出组合收益的那个引擎**同源，故本模块选
`pct_change()`（并由 §4.3 钉死）；两条定义的差异**如实记录、不判对错**——若某天要把工厂链
与回测链的数字对齐，应先裁定这两个定义谁为准（本模块不擅自裁定）。

## 5. 实测结论（四组，均为本机真实数据）

### 5.1 锚点组合 `turn_low20`（主仓锚点） vs 池内等权

```
区间 2020-08-27 ~ 2026-09-30（1478 期）· 300 只池 · topn=20 · 20 日调仓 · 基准 universe
组合 +109.831%   基准 +5.377%   主动 +104.454%
配置 +28.032%   选股 +20.487%   交互 +55.936%    恒等式残差 1.354e-14（容差 1.5e-05）
调仓 74 次 · 入选 1,333 只次 · 一字板不可买剔除 147 只次
```

行业贡献前 6（链接后，跨期可加）：

| 行业 | 名称 | 平均wp | 平均wb | 配置 | 选股 | 交互 | 合计 |
|---|---|---:|---:|---:|---:|---:|---:|
| 480000 | 银行 | 0.326 | 0.067 | +8.339% | +4.849% | +20.246% | **+33.434%** |
| 410000 | 公用事业 | 0.115 | 0.030 | +7.180% | +4.527% | +15.475% | **+27.182%** |
| 750000 | 石油石化 | 0.129 | 0.023 | +5.788% | +2.437% | +9.818% | **+18.043%** |
| 490000 | 非银金融 | 0.138 | 0.100 | +0.755% | +8.315% | +7.862% | **+16.932%** |
| 420000 | 交通运输 | 0.085 | 0.040 | +0.874% | +0.975% | +3.616% | +5.465% |
| 740000 | 煤炭 | 0.039 | 0.010 | +1.542% | +0.674% | +3.015% | +5.232% |

**怎么读**：`turn_low` 的超额**不是**靠行业内选股（选股项只占 19.6%），而是
**低换手股票天然集中在银行/公用事业/石油石化/非银金融**这批"低换手大块头"，
相对池内等权大幅超配（银行 32.6% vs 6.7%）——配置项 +28.0% 是"押对了行业"，
交互项 +55.9%（最大项）说明**押注集中**（20 只 vs 池内 300 只，行业权重偏离极大）。
★结论口径提醒：这里的"基准"是**池内等权**（300 只大市值），换基准数字会变（见 5.2）。

### 5.2 同一组合、换基准 `held_union`（上游默认口径）

```
基准 +26.877%   主动 +82.954%
配置 +21.831%   选股 +44.771%   交互 +16.353%    残差 9.326e-15
```

**同一组合、同一区间，只换基准**：选股项从 +20.5% 跳到 +44.8%（配置从 28.0% 降到 21.8%）。
`held_union` 回答的是"你的择时/主动权重 vs **一直等权持有你买过的这批股**"，
其中银行为 +24.96%、公用事业 +23.22%（选股 +15.5%）。
⇒ **基准选择会改变结论**，所以本模块**强制显式指定** `--benchmark`，不给默认歧义。

### 5.3 因子工厂候选 `SUB(ZSCORE(ret5), ZSCORE(ret60))`（工厂链产出的一条候选）

```
组合 +20.285%   基准 +2.214%   主动 +18.071%
配置 −3.978%   选股 +14.221%   交互 +7.828%    残差 −9.992e-16
```

**与 5.1 形成对照**：这条候选的超额**主要来自行业内选股（+14.2%）**，配置项甚至是**负的（−4.0%）**
——即"没押行业、靠行业内挑票"。这正是工厂链原来缺的那句诊断
（"该因子是否只是行业暴露"由 `factory_robustness` 的中性化矩阵回答；**超额来自哪一层**则由本模块回答）。

### 5.4 实盘持仓（`logs/portfolio_20261004_162922.json`）

```
区间 2026-09-14 ~ 2026-09-30（12 期）· 归因期内真持仓 5 只（1 只于 09-15 退出）· 基准 universe
组合 −2.549%   基准 −0.523%   主动 −2.026%
配置 −2.008%   选股 +0.604%   交互 −0.622%    残差 −2.602e-16（容差 1.2e-07）
```

**怎么读**：这段短期亏损**几乎全部来自配置项（−2.01%）**——持仓集中在医药生物（平均 20.0% vs 基准 10.9%，
该行业本身是正贡献 +1.46%），而**零配的行业恰好跑赢**（房地产 −0.50%、食品饮料 −0.02%、电力设备 −0.02%），
最大拖累是**通信 −2.77%**（铭普光磁 09-15 单只拖累，配置 −1.08% + 交互 −1.60%）；
**行业内选股仍是正贡献（+0.60%）**。
★样本仅 12 个归因期、区间 3 周，**不足以支撑任何统计结论**，只作为"口径跑通"的实盘样例。

## 6. 顺带查实的两件事（就地登记，避免下次重踩）

1. **同仓两版日收益定义确有分叉**（§4.4，12/1539 天，max 1.23e-3）。
2. **申万行业官方只发代码、不发中文名**（`sw_industry.db::_lineage` 早有此声明），
   故报告默认打印代码。本次**按成分股实测归纳**出 31 个 L1 代码的中文名并写进
   `config/attribution.yaml(.example)` 的 `industry_names`（例：`480000` 成分股为
   农业银行/工商银行/中国银行/招商银行 → **银行**；`750000` 为中国石油/中国石化/荣盛石化 → **石油石化**）。
   ★纪律：只登记**证据无歧义**的代码（复算脚本 `_qskills\probe_ind_names.py`：打印每个 l1_code 的
   市值前 8 成分股 + 成分股在 `sector.db` 的众数板块名）；**证据不足的 7 个代码故意留空**
   （210000/250000/260000/310000/320000/440000/470000，成分股多为已退市老票），
   **名称仅用于阅读，不参与任何计算**。
3. **实盘适配的 `over_limit` 陷阱（开发中真实踩到）**：`logs/portfolio.json` 里的
   `status='over_limit'` 是「超 5 只纪律拒绝、**保留记录但不入持仓**」（`strategy/portfolio.py:15` 状态机注释，
   页面持仓计数也只数 `holding`）。第一版适配器把「非 exit 即持有」当持仓 ⇒ 把**从没买过**的
   `600177 雅戈尔` 算进归因（占 1/6 权重，凭空多出一只票）。已修为**只算 `holding`/`exit`**，
   排除项写进 `meta["excluded"]`，并加回归用例 **C5** 固化（`over_limit 不计入持仓`）。

## 7. 边界与未做（必须与结论同页）

1. **期内交易、费用、冲击成本未建模**（与上游 v1 同）：按每期给定权重再平衡假设；
   成本在验证链里是"每期常数摊销"，属区间级常数、**不改变行业间相对贡献** ⇒
   本报告「区间主动收益」= **毛主动收益**，与净超额（`excess_per_period`）差一个常数成本项，**不可混引**。
2. **选池含事后信息**：`--stocks` 池 = `bt_runner._load_pool`（2020-12 单月流通市值 top N×3 且
   2025-12 前 ≥1000 根 K 线）⇒ 主系统既有口径（`factors/factory/panel.py:6` 已声明），归因结论适用范围同该池。
3. **实盘模式不含现金拖累**：`logs/portfolio.json` 不记总资产/现金 ⇒ 只归因已建仓的等权部分
   （上游建议记 `CASH` 行；本仓持仓表没有该字段，未擅自编造）。
4. **不支持「vs 沪深300」**：本机 `sector.db::index_weight_snapshot` 只有**单个时点**成分权重（非 PIT），
   回套历史 = 成分前视；指数成分收益重建另有停牌/分红噪声 ⇒ 宁可不做。
5. **未做因子面板归因**（上游的横截面回归那半）：需要因子暴露表，与本仓 `data/factorpool/` 的暴露口径
   尚未对齐；**不做半成品**。
6. **未做 HTML 自包含报告**（上游有）：本仓 Web 端已有 deck，本模块先交付归档 + API 友好的 JSON。
7. **未接入 deck 页面/API**：本仓曾因"无生产者/无消费者"移除死路由（`/api/pool_hist` 先例）⇒
   本模块**只交付引擎 + 归档**，不新增无消费方的接口；上页面应连同消费方一起做（见 §9 下一步）。
8. 行业标签为**单来源**（申万官方 xls 变迁史），未做双源对拍；无标签股票归入 `未分类`（报告给出占比，
   本次 300 只池实测占比 **0**）。

## 8. 复跑命令汇总

```bash
# ① 自检（13 项数学恒等式/护栏）
.venv\Scripts\python.exe -X utf8 risk\portfolio_attribution.py --selftest

# ② 契约回归（15 项，含 PIT 行业一致性 / 实盘适配 / 配置）
.venv\Scripts\python.exe -X utf8 validation\test_portfolio_attribution.py

# ③ 口径审计（两版日收益定义差异天数）
.venv\Scripts\python.exe -X utf8 risk\portfolio_attribution.py --audit-return-defs

# ④ 锚点组合归因（§5.1 / §5.2）
.venv\Scripts\python.exe -X utf8 risk\portfolio_attribution.py --strategy turn_low20 --stocks 300 --topn 20 --rebalance 20 --start 2020-07-01
.venv\Scripts\python.exe -X utf8 risk\portfolio_attribution.py --strategy turn_low20 --stocks 300 --topn 20 --rebalance 20 --start 2020-07-01 --benchmark held_union

# ⑤ 工厂候选归因（§5.3）
.venv\Scripts\python.exe -X utf8 risk\portfolio_attribution.py --tokens "[\"ret5\",\"ZSCORE\",\"ret60\",\"ZSCORE\",\"SUB\"]" --stocks 300 --topn 20 --rebalance 20 --start 2020-07-01

# ⑥ 实盘持仓归因（§5.4；持仓文件取最新时间戳）
.venv\Scripts\python.exe -X utf8 risk\portfolio_attribution.py --portfolio logs\portfolio_20261004_162922.json --start 2026-09-14
```

产物：`output/attribution/attribution_<ts>.json`（结构化，含逐期明细与校验位）+
`output/attribution/研究_组合归因_<ts>.md`（研究报告）。

## 9. 下一步（未做，已登记，不冒充完成）

1. **上 deck 页面**：`/attribution` 页 + `/api/attribution`（glob `output/attribution/attribution_*.json`），
   **必须连同消费方一起加**（菜单项 + `validation/test_ui_menu_flat.py` 的 FLAT_IDS 契约快照同步）。
2. **工厂链内联**：在 `factory_robustness` 的报告里直接引用本模块输出（当前只把自述"未做"项就地更正为指向本模块）。
3. **因子面板归因**（横截面 OLS 因子贡献 + 特质项）：等因子暴露口径与 `data/factorpool/` 对齐后再做。
4. **容量/冲击成本**（`factory_robustness` 另一条自述"未做"）：上游 `skill-strategy-capacity-tca`
   的 ADV 参与率 + 平方根冲击 + 容量曲线，另一批作业。

---

*维护：DSHQuant · 2026-10-04 · 上游方法学：QuantSkills `skill-portfolio-attribution`（GPL-3.0-only，仅借鉴公开公式）*
