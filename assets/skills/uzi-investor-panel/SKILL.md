---
name: uzi-investor-panel
description: 66 位投资大佬评审团 · 22 维数据 × 242 条量化规则 × 23 种机构分析方法（整合自 github.com/wbh604/UZI-Skill，MIT）。9 大流派（经典价值/成长/宏观对冲/技术趋势/中国价投/A股游资/量化系统/科技领袖/AI卡位）逐人按自己的方法论打分，输出可审计的 Signal + verdict；含 23 个游资席位射程预过滤、杀猪盘 8 信号、机构级建模（DCF/Comps/LBO/IC memo/Porter）。当用户要求"大佬怎么看这只票 / 评审团投票 / 66 位投资人视角 / 某人是买还是卖 / 按流派看盘 / 用机构方法估值"时使用。
whenToUse: 用户提到 66 位大佬评审团、投资大佬帮你看盘、按某流派/某人物视角评审个股、22 维打分、量化规则引擎、机构分析方法（DCF/Comps/LBO/IC memo/Porter/DD）、游资席位/杀猪盘安全审查。
metadata:
  version: v1.0
  created: 2026-10-03
  upstream: github.com/wbh604/UZI-Skill v3.9.4（MIT · Copyright (c) 2026 Float Future）
  license_note: 上游 MIT 许可内容原样移植并加注来源；本 skill 只做研究方法论，不构成投资建议
  compliance: 不造神、不荐股、不代客交易；与 DSHQuant 铁律一致——任何由此产生的信号须过验证链才入池
  dshQuant:
    schema_version: 1.0.0
    project_type: skill
    category: '06'
    subcategory: 06.investor-panel
    workflow:
      primary_stage: research
      workflow_stages:
      - research
      - evaluation
    interface:
      mode: hybrid
      entrypoints:
      - kind: data
        path: assets/skills/uzi-investor-panel
      - kind: doc
        path: assets/skills/uzi-investor-panel/SKILL.md
    summary_zh: 66 位投资人评审团：22 维数据 × 242 条量化规则 × 23 种机构方法，输出可审计打分。
    status: active
    license: MIT（整合自 wbh604/UZI-Skill）
---

# 66 位投资大佬评审团（UZI-Skill 整合版 v1.0）

> **一句话**：把一只票的 22 维数据摊开，让 66 位投资人**各自按自己的方法论**打分并给出可审计理由，
> 再按流派聚合成"谁买、谁不买、分歧在哪"。
>
> **⚠️ 三条必须先读的边界**
> 1. **不构成投资建议**：本 skill 输出的是"某方法论视角下的评分"，不是买卖指令；DSHQuant 的买入指令只来自 L2 决策卡片聚合。
> 2. **不造神**：评审团成员的口头传说（"八年一万倍""7 万到 14 亿"）**不可核实**，一律标注为媒体/社区说法；席位与语录是可核实的一手证据，传说不是。
> 3. **规则分 ≠ alpha**：242 条规则（另一种"180 条"口径见 §一）是**打分口径**，不是因子。任何要进因子池的假设必须走 `factor-mining-workflow` 的验证链（截面 ICIR → 去重 → 组合层 T+1 → 分年度/holdout → 正交/容量）。

---

## 一、上游来源与整合说明（必读）

| 项 | 内容 |
|---|---|
| 上游仓库 | [`github.com/wbh604/UZI-Skill`](https://github.com/wbh604/UZI-Skill) v3.9.4 |
| 许可 | MIT（Copyright (c) 2026 Float Future）—— 允许使用/修改/再分发，需保留版权声明 |
| 上游规模 | 66 评委 · 9 大流派 · 22 维数据 · **242 条规则**（按 66 人展开，含 23 位游资射程规则；另有"180 条"= 不含游资的独立命名规则口径）· 机构方法 18 核心 + 5 Tier-1 |
| 本 skill 定位 | **只移植"评审方法论与规则数据"，不移植上游的数据抓取脚本与 HTML 报告引擎**——数据侧一律走 DSHQuant 自己的数据层（见 §六） |
| 移植方式 | 参考数据与上游文档**原样落盘**到 `references/`（加来源行）；`SKILL.md` 为 DSHQuant 适配层 |

> 上游营销口径写的是"22 维数据 × 180 条量化规则 × 17 种机构分析方法"，与代码实测一致关系见 `references/SOURCE.md`（含逐项核对）。

---

## 二、9 大流派 × 66 人（总表）

| 组 | 流派 | 人数 | 代表 | 主要看什么 |
|---|---|---|---|---|
| A | 经典价值派 | 6 | 巴菲特 / 格雷厄姆 / 费雪 / 芒格 / 邓普顿 / 卡拉曼 | ROE、护城河、FCF、安全边际 |
| B | 成长投资派 | 9 | 林奇 / 欧奈尔 / 蒂尔 / 木头姐 / a16z / Naval … | PEG、营收增速、颠覆性、卡位 |
| C | 宏观对冲派 | 7 | 索罗斯 / 达里奥 / 马克斯 / 德鲁肯米勒 / 罗伯逊 … | 周期、反身性、市场温度、不对称下注 |
| D | 技术趋势派 | 4 | 利弗莫尔 / 米内尔维尼 / 达瓦斯 / 江恩 | Stage 2、量价、均线、箱体 |
| E | 中国价投派 | 7 | 段永平 / 张坤 / 朱少醒 / 谢治宇 / 冯柳 / 邓晓峰 … | 好生意 + 好价格、管理层、产业周期 |
| F | A 股游资派 | 24 | 章盟主 / 赵老哥 / 炒股养家 / 陈小群 / 方新侠 … | 龙虎榜、涨停、板块龙头、T+1 情绪 |
| G | 量化系统派 | 4 | 西蒙斯 / 索普 / 大卫·肖 / Asness | 多因子、动量/价值/质量/波动 |
| H | 科技领袖派 | 4 | 黄仁勋 / 马斯克 / Altman / Saylor 等 | 技术平台、生态、算力/能源约束 |
| I | AI 卡位/瓶颈猎手 | 1 | Serenity（@aleabitoreddit，**未审计**） | AI 产业链"卡脖子/瓶颈点"、战略卡位 vs 市值错配 |

- 完整 66 人元数据（含每人**字段白名单** = 只看哪几维数据）：`references/investors_66.yaml`
- ⚠️ **24 人 ≠ 23 席位**：F 组 24 位评委中 `股海贼王` 无固定席位（`references/seats_23.yaml` 只有 23 条），射程判定时对其退化为"风格匹配"判断
- 各流派方法论 + 硬性指标 + 评分公式 + 语言风格 few-shot：`references/schools/group-*.md`
- 语料库（真实公开语录，生成 `comment` 前必读）：`references/quotes-knowledge-base.md`

---

## 三、评审执行流程（5 步）

### Step 0 · 确定标的与市场
A 股 / 港股 / 美股。**F 组 24 位游资只做 A 股**——非 A 股标的全部返回 `signal="skip"`（不是中性）。

### Step 1 · 备齐 22 维数据
按 `references/dimensions_22.md` 的口径准备（19 个采集维 + 3 个纯计算机构建模维）。
数据侧**优先用 DSHQuant 自己的数据通道**（§六），缺哪维就标 `"—"`，**绝不允许编造数字**。

### Step 2 · 逐人三层评估（顺序不可颠倒）

```
第一层 · 真实持仓（最强证据）
    已知该投资人持有本票或高度相似标的 → 直接覆盖规则分（buffett 规则 60 分但实持 → 85+）
第二层 · 行业亲和度
    木头姐看白酒 / 格雷厄姆看创新药 / 游资看美股 → 方法论不适用 → signal="skip"，写明原因
第三层 · 量化规则引擎（骨架分，可被上两层覆盖）
    读 rules_by_investor.yaml 中该人的规则 → 逐条判 pass/fail → 加权得分
```

**规则打分口径**（上游 `investor_criteria.py` 语义）：
```python
score = Σ(命中规则 weight) / Σ(全部规则 weight) × 100     # 每条规则 weight 1-5
# 命中 → pass_msg（必须带具体数字，如 "ROE 18.7% 连续 5 年 > 15%"）
# 未命中 → fail_msg（如 "ROE 仅 11.8%，不达连续 15% 标准"）
```
规则数据：`references/rules_by_investor.yaml`（**66 人 / 242 条** · 含 rule_id / 中文名 / weight / pass_msg / fail_msg）。
> 上游另有一个"180 条"口径 = 不含游资的独立命名规则表（43 组）；两者关系见该文件 `meta.reconciliation`。**引用规则条数时必须说明口径。**

### Step 3 · 游资射程预过滤（F 组专属）

对 24 位游资先用席位 `fit_rules` 判断"这只票在不在他的射程里"（`references/seats_23.yaml`）：
```
在射程内   → 正常按 §Step 2 打分
不在射程   → signal="neutral", verdict="不适合", confidence=90,
             comment="{nick}的射程是{style}，这只票不在风格里。"
```
**反向指标**：佛山无影脚 / 拉萨天团买入是**减分项**（次日大概率砸盘），必须显式写出。

### Step 4 · 输出 Signal（严格 JSON，逐人一条）

```json
{
  "investor_id": "buffett",
  "name": "巴菲特",
  "group": "A",
  "signal": "bullish | neutral | bearish | skip",
  "confidence": 87,
  "score": 82,
  "verdict": "强烈买入 | 买入 | 关注 | 观望 | 等待 | 回避 | 不达标 | 不适合 | 跳过",
  "reasoning": "1-3 句具体逻辑（引用命中的规则与数字）",
  "comment": "用该投资人语言风格说的 1-2 句（读 quotes-knowledge-base.md）",
  "pass": ["ROE 连续 5 年 > 15%", "自由现金流 3 年为正"],
  "fail": ["PB 6.2 高于我 1.5 的上限"],
  "ideal_price": 16.20,
  "period": "3-5 年"
}
```

**confidence 校准（不可自创）**：

| 区间 | 含义 |
|---|---|
| 85-100 | 核心方法论硬指标全部命中 / 全部不命中（黑白分明） |
| 60-84 | 多数命中 |
| 30-59 | 部分命中、需等待信号 |
| 0-29 | 方法论不适用此标的 / 信息不足 |

### Step 5 · 聚合口径

```python
panel_consensus     = bullish_count / (参与人数 - skip 人数) × 100
vote_distribution   = Counter(verdict)          # 强烈买入/买入/关注/观望/回避/不适合…
signal_distribution = Counter(signal)           # bullish/neutral/bearish/skip
```
- `neutral` **半权**计入 consensus（修正"中性 = 零贡献"的老口径）
- **风格加权**：先识别标的风格（白马 / 高成长 / 周期 / 小盘投机 / 分红防御 / 困境反转 / 量化因子 / 中性兜底），
  按风格调整各组权重（例：红利股里 I 组 0.2 倍、科技成长 1.5 倍），报告须显示加权前后分数对比。
- **必须报告分歧**：Top 5 看多 vs Top 5 看空 + 分歧根源（哪一层评估导致分裂），而不是只给一个总分。

---

## 四、机构分析方法（22 维里的 dim 20/21/22）

| 维度 | 内容 | 代表方法 |
|---|---|---|
| `20_valuation_models` | 估值建模 | DCF（含 5×5 敏感性自检）· Comps · 三表预测 · LBO 快测 · 并购增厚/摊薄 |
| `21_research_workflow` | 研究工作流 | 首次覆盖 · 财报解读 · 催化剂日历 · 逻辑追踪 · 晨报 · 量化选股 · 行业综述 |
| `22_deep_methods` | 深度决策 | IC Memo（三情景 Bull/Base/Bear）· 单位经济 · 价值创造计划 · DD 清单（21 项）· Porter 5 Forces + BCG · 组合再平衡 |

**A 股落地默认参数（可覆盖，必须在报告里披露分歧）**：
`rf=2.5%`（10Y 国债）· `ERP=6.0%` · `税额 25%`（高新 15%）· `终值 g=2.5%` · `Beta=1.0` · `目标负债率 30%` · `税前债务成本 4.5%`。

- 完整方法清单 + 假设审查表 + 敏感性表读法：`references/fin_methods.md`
- **交叉校验纪律**：DCF 与 LBO 结论背离时**两个都写出来**并解释分歧点；Comps 缺同行数据时明确标注"缺失"，不硬凑。

---

## 五、安全维度：杀猪盘 8 信号（必查，反向计分）

| 命中数 | trap_score | 等级 |
|---|---|---|
| 0-1 | 9-10 | 🟢 安全 |
| 2-3 | 6-8 | 🟡 注意 |
| 4-5 | 3-5 | 🟠 警惕 |
| 6+ | 1-2 | 🔴 高度可疑 |

8 个信号（低质账号集中推荐 / 话术模板化 / 付费社群引流 / 基本面与热度脱节 / K 线异常配合 / "老师股神"人设 / 跨平台联动 / 虚假研报传闻）
与用户输入关键词加权（"朋友推荐""群里""内幕"…）见 `references/trap_signals_8.md`。

> 这一维度**不可跳过**：任何标的的评审报告都必须带杀猪盘等级。

---

## 六、接到 DSHQuant 已有资产（整合要点）

| UZI 维度/能力 | DSHQuant 对应资产（**优先用这个**） |
|---|---|
| 行情 / K 线 / 资金面 / 龙虎榜 | `a-stock-data` skill（腾讯/东财/交易所源，十五层 87 端点）+ 本地 `bars.db`、`lhb_full.db` |
| 财报 / 估值 / 财务三表 PIT | `finance_gpcw.db`（gpcw）、`valuation_derived.db`、`data/cache/finance_ts.db` |
| 前十大流通股东 / 股东户数 | `holders.db::free_holders`（5,450 只）、`gdhs_full.db::gdhs` |
| 席位（游资）识别与射程 | `references/seats_23.yaml` + 本地 `lhb_full.db` 席位明细（注意：lhb 无席位明细时用 `jg=0 + 净买额` 代理，见 ISSUE-28） |
| 规则 → 因子假设 | `factor-mining-workflow`（P0-P10 全链）+ `references/rules_by_investor.yaml` |
| 回测验收口径 | `backtest-acceptance`（T+1 开盘、一字板过滤、成本模型、结论分级） |
| 牛散人物深档 | `niu-san-distillation` + `niu-san-{linyuan,chenxiaoqun,zhangmengzhu,zhaolaoge,fengliu,chaoguyangjia}` |
| 因子池落地 | `alpha-gpt-researcher`（三件套接入 + 池内正交检查） |

**规则 → 因子假设 → 验证链**（唯一允许的用法）：
```
UZI 规则（打分口径） → 翻译成可计算假设（如"低关注度 + 高赔率" → gdhs_chg_pct_q × 估值分位）
→ 查与池内锚点相关性（|corr|>0.5 即同构，无增量）
→ 截面 ICIR（门票，8% 转化率）→ 去重闸门 → 组合层 T+1 → 分年度 + holdout → 正交 + 容量
→ 结论分级（✅可入池 / 🟡观察 / ❌证伪 / ⚠️造神预警）
```

**已实证的池内结论（与本 skill 直接相关，务必先查）**：
- 游资大额净买 = **负超额**（5 日 -0.49pp / 20 日 -3.65pp）→ 游资信号的正确用法是**排雷**，不是追高
- 机构大额净买 = **正超额**（5 日 +1.47pp）→ 才值得走验证链
- 涨停/连板接力类（limup 族）组合层多次证伪；pitch 集中持仓最大回撤 -60%

---

## 七、使用约束（不可协商）

1. **证据分级**：一手（交易所/公告/官方访谈/龙虎榜席位）> 媒体 > 社区。传说不采信、必须标注"未核实"。
2. **媒体热度 ≠ alpha**：造神链条（交易软件推送 → 短视频发酵 → 跟风买入）是**负向**信息，只进"排雷"逻辑。
3. **角色扮演不等于背书**：`comment` 字段是**模仿语言风格**的文本，不是本人真实观点，报告须带免责声明。
4. **Serenity 组特殊标注**：其身份与战绩**未经审计**，上游已明确标注；引用时必须保留该标注。
5. **人数与版本会变**：上游从 51→65→66 人演化，规则 180→236→242 条。引用数字时以 `references/SOURCE.md` 的核对表为准，不要沿用营销口径。
6. **数据边界**：行情数据来自第三方，**禁止再分发**；本 skill 只携带方法论与规则数据，不携带任何行情数据。

---

## 八、参考文件索引

| 文件 | 内容 |
|---|---|
| `references/investors_66.yaml` | 66 人元数据：id / 中英文名 / 流派 / 字段白名单 / 依据来源 |
| `references/rules_by_investor.yaml` | 242 条规则（按 66 人分组）：rule_id / 中文名 / weight / pass_msg / fail_msg |
| `references/seats_23.yaml` | 23 个游资席位：真实姓名 / 等级 / 风格 / 溢价方向 / 席位全称 / 射程条件 |
| `references/dimensions_22.md` | 22 维数据契约 + 逐维打分细则 + 加权公式 |
| `references/fin_methods.md` | 机构分析方法库（18 核心 + 5 Tier-1）+ A 股参数 + 假设审查 |
| `references/trap_signals_8.md` | 杀猪盘 8 信号判定标准 + 关键词加权 + 评级映射 |
| `references/schools/group-*.md` | 9 大流派方法论（缺失的 H 组见 `references/investors_66.yaml` + `references/personas/`） |
| `references/quotes-knowledge-base.md` | 语料库（真实公开语录，生成 `comment` 前必读） |
| `references/serenity-voice.md` | Serenity 语言样本（I 组） |
| `references/personas/*.yaml` | 51 个 persona（12 个手写旗舰 + 39 个自动 stub；stub 仅作语气提示，判断以规则为准） |
| `references/dshquant_mapping.md` | UZI 概念 ↔ DSHQuant 资产/因子池的逐项映射与落地清单 |
| `references/SOURCE.md` | 来源、许可、版本核对表、移植清单、未验证项 |

## 九、完成检查

- [ ] 66 人全部有 Signal（或明确 `skip` + 理由），无遗漏
- [ ] 每人 `reasoning` 引用了**具体数字或规则名**（禁止"看起来不错"）
- [ ] 游资 24 人在非 A 股标的上全部 `skip`；不在射程的写明"不适合"
- [ ] 杀猪盘等级已给出
- [ ] `panel_consensus` / `vote_distribution` / `signal_distribution` 三个汇总字段已算
- [ ] 报告含 Top 5 看多 / Top 5 看空 + 分歧根源 + 免责声明
- [ ] 任何因子化提议都标注了"须过验证链"，且已查与池内锚点的相关性
