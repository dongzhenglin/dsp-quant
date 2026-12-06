# UZI 评审团 ↔ DSHQuant 资产映射与落地清单

> 本文件是"整合"的**接口层**：UZI-Skill 的概念如何落到 DSHQuant 已有的数据、因子池、人格档案与验证链上。
> 所有 DSHQuant 侧的资产名、表名、因子名均为**本机已存在**（核对日期 2026-10-03）；因子的 IC/超额数字一律标注出处，
> 未实测的一律写"未验证"。
>
> **路径约定**：`references/...` 相对**技能根目录**（`uzi-investor-panel/`）；跨技能引用写 `技能名/references/...`。

## 一、组件级映射

| UZI 组件 | DSHQuant 对应 | 落地方式 |
|---|---|---|
| `deep-analysis` 22 维采集（22 个 fetcher） | `a-stock-data` skill（十五层 87 端点）+ 本地库 | **不移植上游抓取脚本**；按 `dimensions_22.md` 的映射表取本机数据 |
| `investor-panel` 66 评委 role-play | 本 skill + `niu-san-*` 人格档案 | 66 人统一走本 skill 的 Signal 契约；6 位有独立深档的人物先读深档 |
| `investor_criteria.py` 规则引擎 | `references/rules_by_investor.yaml`（66 人 / 242 条） | 骨架分来源；**规则分 ≠ alpha**，只作评审输入 |
| `seat_db.py` 游资席位 | `references/seats_23.yaml` + `lhb_full.db` | 席位匹配 + 射程预过滤；无席位明细时用 `jg=0 + 净买额` 代理（ISSUE-28） |
| `trap-detector` 杀猪盘 8 信号 | `references/trap_signals_8.md` + 舆情/公告端点 | 安全维度，**不可跳过**；与 pitch 排雷闸互补 |
| `fin-methods` / `tier1` 机构方法 | `references/fin_methods.md` + `finance_gpcw.db` / `valuation_derived.db` | 人工研判输入（L2 决策卡片），**不自动入池** |
| `run.py` 报告引擎 / HTML 模板 | DSHQuant `ui_v2` / `deck` | **不移植**（DSHQuant 有自己的渲染层与"禁止硬编码、数据驱动渲染"铁律） |
| persona YAML（51 个） | `references/personas/*.yaml` | 语气 few-shot；判断仍以规则 + 数据为准 |

## 二、66 评委 ↔ DSHQuant 人格档案 / 因子族

### 2.1 已有独立深档的人物（先读深档，再用本 skill 的规则）

| UZI id | 姓名 | DSHQuant 深档 | 关系 |
|---|---|---|---|
| `linyuan`（上游暂无同名 persona） | 林园 | `niu-san-linyuan` | UZI 未收录，属 DSHQuant 自有增量；归入 E 组"中国价投派"视角表达 |
| `chen_xq` | 陈小群 | `niu-san-chenxiaoqun` | ✅ 同名档案；UZI 提供 F 组评分规则与语言样本 |
| `zhang_mz` | 章盟主 | `niu-san-zhangmengzhu` | ✅ 同名档案；规则见 `rules_by_investor.yaml::zhang_mz` |
| `zhao_lg` | 赵老哥 | `niu-san-zhaolaoge` | ✅ 同名档案；规则见 `rules_by_investor.yaml::zhao_lg` |
| `yangjia` | 炒股养家 | `niu-san-chaoguyangjia` | ✅ 同名档案；F 组情绪周期派 |
| `fengliu` | 冯柳 | `niu-san-fengliu` | ✅ 同名档案；E 组"弱者体系" |

> 其余 60 位在 DSHQuant 侧**没有独立档案**，由本 skill 统一承载（`investors_66.yaml` + `rules_by_investor.yaml` + `schools/`）。
> **不新建 60 个 skill**：独立深档只在"该人物有 DSHQuant 本地实证/批判调查"时才值得单开。

### 2.2 流派 ↔ 池内已有因子族（写作时的对照，非新增结论）

| 流派 | 行为特征 | 池内已有覆盖（本机核实） |
|---|---|---|
| F 游资（龙虎榜/连板） | 席位上榜、连板接力 | `lhb_jg_cnt_20`（龙虎榜机构席位计数）、`limup_ex_5` / `limup_ex_ret_20` / `limit_up_cnt_5d`（涨停反转族） |
| F/E 筹码与股东行为 | 股东户数下降=筹码集中 | `gdhs_chg_pct_q`、`gdhs_concentration_2q` |
| A 价值 / E 价投 | 质量与安全边际 | `f_score`（Piotroski 减配版，已实现 7/9 项）、pitch 的 `MIN_FSCORE = 5` 门槛 |
| G 量化 | 低换手/动量/波动 | `turn_low`（低换手溢价，40 日 top20 为项目最强防守实证）、动量与波动族 |
| 全流派共同 | —— | 组织层：pitch（机会池）、risk（因子风险）、strong_factor_table（强因子表） |

### 2.3 已实证结论（**必须先用它过滤评审结论**）

| 结论 | 数值 | 出处 |
|---|---|---|
| 游资大额净买 = 负超额 | 5 日 **-0.49pp**（胜率 41%）· 20 日 **-3.65pp**（胜率 32%） | `niu-san-chenxiaoqun` §八（lhb_full.db 2020-2026，披露日对齐） |
| 机构大额净买 = 正超额 | 5 日 **+1.47pp**（胜率 48%） | 同上 |
| 涨停反转族强但需纪律 | `limup_ex_5` 365 日胜率 0.904（**胜率 ≠ 可用**，组合层曾多次证伪） | `factors/risk/strong_factor_table.py` |
| 集中持仓回撤 | pitch 集中持仓最大回撤 **-60%** | `niu-san-distillation` §三 |

⇒ **评审团结论的用法**：游资派 bullish 只作"情绪信息"，机构派 bullish 才进"增量候选"；两者都要过验证链。

## 三、规则 → 因子假设（候选清单 · **全部未验证**）

> 纪律：任何一条要进池，必须（a）与池内锚点查相关性（`|corr|>0.5` 即同构，无增量）；
> （b）走 `factor-mining-workflow` 的 P4-P10；（c）按 `backtest-acceptance` 口径回测。**本表只是假设来源，不是结论。**

| # | 规则来源 | 可计算假设 | 池内可能同构者 | 状态 |
|---|---|---|---|---|
| H1 | `buffett.roe_5y_15` + `moat_clear` | 连续 5 年 ROE>15% 且护城河分位高的组合 | `f_score`、质量族 | 未验证（预期同构，需查相关） |
| H2 | `graham.pe_pb_22_5` | PE×PB 低分位 + 连续盈利 | 价值族、`alpha191_*` 估值类 | 未验证 |
| H3 | `templeton` 极度悲观测试 | 估值历史低分位 + 行业刚经历危机（困境反转） | reversal × quality 族 | 未验证 |
| H4 | `lynch._peg` | PEG<1 且营收增速加速 | 成长族 | 未验证 |
| H5 | `oneill` CANSLIM | 盈利加速 + 创新高 + 量能放大 | 动量族、`limup_ex_*` | 未验证（可能已被动量覆盖） |
| H6 | `fengliu` 弱者体系 | 低关注度（低覆盖/低讨论）+ 高赔率（估值分位低） | `gdhs_chg_pct_q`、舆情端点 | 未验证 |
| H7 | F 组席位射程 | 特定席位上榜 **且在射程内**（市值/趋势/换手条件） | `lhb_jg_cnt_20` | 未验证（注意 T+1 披露滞后，收益窗口须从披露日起算） |
| H8 | `youzi` 反向指标 | 佛山无影脚/拉萨天团上榜 → 次日负超额 | 无 | 未验证（可作排雷闸候选） |
| H9 | `serenity` AI 卡位 | 供应链瓶颈点打分（不可替代 + 供给集中 + 扩产慢 + 市值错配） | 无直接对应 | 未验证（**来源未审计**，谨慎） |
| H10 | 22 维加权总分 | 基本面综合分（`fundamental_score`）分层 | 多因子合成 | 未验证（先查与现有合成分的相关） |

## 四、22 维 ↔ DSHQuant 数据资产（取数对照）

| 维度 | 本机表 / 端点 | 备注 |
|---|---|---|
| 行情 / K 线 | `bars.db`（前复权口径依项目约定）、`minute.db`（**2020-01-02 起，且历史为窄面板**） | 分钟历史下限不可假装更早 |
| 财报 | `finance_gpcw.db::gpcw`（148 期 / 5,572 只 / 303,461 行，含 `total_share`） | `avail_date < date` 为最严 PIT |
| 估值 | `valuation_derived.db::valuation_gpcw`（2,079 只 / 963 万行 / 1991-04-03 起） | 有 1.13% 行 `avail_date == date`，严格回测需剔除 |
| 两融 | `rzrq_stock.db::margin_stock`（2010-03-31 起） | code 须 `substr(code,1,6)` 归一；四列语义已修正 |
| 股东 | `holders.db::free_holders`（5,450 只 / 2003-12-31 起）、`gdhs_full.db::gdhs` | 季频滞后 1-3 个月（前视风险） |
| 龙虎榜 | `lhb_full.db` | 无席位明细时用 `jg=0 + 净买额` 代理 |
| 指数估值 | `index_valuation.db::index_valuation_daily` | 只有当日快照、按日累积 |
| 交易日历 | `sector.db::trading_calendar`（1990-12-19 起，`YYYYMMDD`） | 对齐披露日用 |
| 其余（宏观/期货/研报/舆情/公告） | `a-stock-data` skill 对应端点 | 见该 skill 的「备用源速查」 |

## 五、落地清单（本次整合实际写入的内容）

| 动作 | 位置 | 状态 |
|---|---|---|
| 新建 66 人评审团 skill（方法论 + Signal 契约 + 安全维度） | `skills/uzi-investor-panel/SKILL.md` | ✅ 已写入 |
| 66 人元数据 / 242 规则 / 23 席位（机器可读） | `skills/uzi-investor-panel/references/*.yaml` | ✅ 已写入 |
| 22 维契约与打分细则（DSHQuant 取数版） | `references/dimensions_22.md` | ✅ 已写入 |
| 机构方法库（23 种 + A 股参数） | `references/fin_methods.md` | ✅ 已写入 |
| 9 派方法论 / 语料库 / personas / 杀猪盘 8 信号（上游原文移植） | `references/schools/`、`quotes-knowledge-base.md`、`personas/`、`trap_signals_8.md` | ✅ 已写入 |
| 牛散总览接入 66 人评审团 | `niu-san-distillation/SKILL.md` + `niu-san-distillation/references/UZI评审团66人接入_20261003.md` | ✅ 已写入 |
| 6 位人物深档补 UZI 视角 | `niu-san-*/references/UZI档案_*.md` | ✅ 已写入 |
| 资产地图登记新 skill | `alpha-gpt-researcher/SKILL.md` + `github-maintainer/SKILL.md` | ✅ 已写入 |
| **控制台页面 + API + 配置（第二轮）** | 见 §六 | ✅ 已写入并实测 |

## 六、控制台 / 页面接入（2026-10-03 第二轮 · 代码级配置化）

> 动态化铁律落地：**名单/分组/开关/顺序/菜单全在 `config/*.yaml`，前端只消费 API，代码零硬编码**。

| 层 | 产物 | 说明 |
|---|---|---|
| 页面 | `ui_v2/pages/panel.html`（路由 `/panel`） | KPI → 9 组卡片墙（字段白名单 chips）→ 点卡片按需拉规则表 → 底部 23 席位表；搜索客户端过滤；**页面内无任何投资人姓名/规则文本** |
| API | `/api/panel/investors` | 名单 + 分组 + 席位 + 统计（60s 缓存，改配置刷新即生效） |
| API | `/api/panel/rules?investor_id=xx[,…]` | 按需取规则；缺参只回索引；未知 id 回 `missing`（不 500） |
| API | `/api/panel/seats` | 23 席位（含射程条件与跟买溢价方向） |
| API | `/api/ui/menu` | 侧边栏菜单（含本页菜单项合并） |
| 配置 | `config/panel_investors.yaml`（+`.example`） | 标题/免责声明、分组显示名与配色、`show_fields`/`show_rule_count`/`show_seats`/`show_search`、成员覆盖（`enabled`/`order`/`tag`/`note`）、数据文件路径 |
| 配置 | `config/ui_menu.yaml`（+`.example`） | 菜单项（id/名称/图标/链接/`group`(main\|more)/`order`/`enabled`） |
| 前端组件 | `ui_v2/components/sidebar.js` | 菜单配置驱动：首帧内置兜底 → 按 `/api/ui/menu` 重绘；接口挂则保持兜底（不白屏） |
| 前端组件 | `ui_v2/components/icons.js` | 新增 `users`（评审团）图标 |

**数据读取顺序**：运行库 `DSH_HOME/skills/uzi-investor-panel/references/*.yaml` → 随包 `harness/home/skills/...`。
**降级链**：配置缺 → `.example` → 内置分组兜底；技能数据缺 → 接口 `{ok:false,error}` 且页面显示原因；菜单接口挂 → 前端内置菜单。

**实测**（2026-10-03）：临时实例 `:8799` 跑 `_panel_verify.py` **44 项全绿**（契约 / 计数 66·9·242·23 / 多人查询 / 未知 id 不 500 /
配置全缺降级 / 页面零硬编码 / 字段齐全）；`_sidebar_smoke.js`（Node + DOM 桩）**8 项全绿**，证明菜单确实由配置驱动
（改名/新增/删除/禁用即时反映），并据此修复一个真实 bug（菜单项二次归一化丢图标名）。

**生效方式**：`:8787` 现有实例为高完整性（提权）进程，普通会话无法结束（Access denied）→
需提权重启一次：`powershell -File D:\DEEPSEEK\restart_all.ps1`（或 `.venv\python.exe deck\deck_server.py`）。

## 七、明确不做的事（边界）

1. **不移植上游 Python 抓取/渲染代码**——DSHQuant 数据层与渲染层自成体系，重复实现会带来口径漂移。
2. **不把规则当因子入池**——规则是打分口径（242 条按 66 人展开 / 180 条不含游资），不是 alpha；入池必须走验证链。
3. **不新建 60 个 persona skill**——只有具备本地实证或批判调查的人物才单开深档。
4. **不引入未核实的战绩**——所有传说类表述保留"不可核实/未审计"标注。
5. **不复制上游任何行情数据**（本 skill 只含方法论与规则文本，无数据）。
