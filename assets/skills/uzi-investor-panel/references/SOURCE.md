# 来源、许可与移植清单（SOURCE）

## 一、上游

| 项 | 值 |
|---|---|
| 仓库 | https://github.com/wbh604/UZI-Skill |
| 分支 / 提交 | `main` @ `650788c54a9b2e042bf7f983f16dbf8d727fce1d`（提交时间 2026-09-05T07:28:53Z） |
| 快照获取 | 2026-10-03，`codeload.github.com/wbh604/UZI-Skill/tar.gz/refs/heads/main`（源码包，未使用 git/API 配额） |
| 上游版本号 | `SKILL.md` 声明 `version: 3.9.4` |
| 许可 | **MIT License · Copyright (c) 2026 Float Future** |
| 作者 | FloatFu-true（`SKILL.md` author 字段） |

MIT 许可允许使用、复制、修改、合并、发布、分发与再许可，条件是保留版权声明与许可声明。
本 skill 在**每个移植文件头部加注来源行**，并在本文件登记完整清单。

## 二、数字口径核对表（营销口径 vs 代码实测）

| 说法 | 营销/标题口径 | 代码实测（本次核对） | 结论 |
|---|---|---|---|
| 评委人数 | 66 位 | `investor_db.INVESTORS` = **66** 条 | ✅ 一致 |
| 流派数 | 9 大流派 | A/B/C/D/E/F/G/H/I 共 **9** 组（6/9/7/4/7/24/4/4/1 人） | ✅ 一致 |
| 数据维度 | 22 维 | 19 采集维（`0_basic`→`19_contests`）+ 3 机构建模维（`20/21/22`）= **22** | ✅ 一致（`task2` 文内仍写"19 维打分"，指采集维） |
| 量化规则 | 180 条 | 43 个 `*_RULES` 列表 = **180** 条（不含游资）；`INVESTOR_RULES` 按评委展开 = **242** 条（含 23 位游资射程规则 62 条）；`coverage_stats()` 报 242 | ⚠️ 两个数字都真实，本 skill 采用权威口径 **242**，`rules_by_investor.yaml` 内含 `meta.reconciliation` |
| 机构分析方法 | 17 种 | `fin-methods` 列 18 核心 + 5 Tier-1 = **23** 种；上游 `fin-methods/README.md` 首段自称"22 种"；上游 `task1.5` 文内写"17 种" | ⚠️ 上游自身口径不一，**以 `fin_methods.md` 清单为准** |
| 游资席位 | —— | `seat_db.SEATS` = **23** 条（F 组评委 24 人，`股海贼王` 无固定席位） | ⚠️ 人数与席位数不同 |
| persona YAML | 66 | `personas/*.yaml` = **51** 个（12 个手写旗舰 + 39 个 `auto_generated_stub`） | ⚠️ 51 ≠ 66，缺口由 `investor_db` + `rules_by_investor.yaml` 补齐 |

## 三、移植清单（本 skill 内文件 → 上游路径）

> **路径约定**：本表"本 skill 路径"列相对技能根目录 `uzi-investor-panel/`；"上游路径"列相对上游仓库根目录。

| 本 skill 路径 | 上游路径 | 处理 |
|---|---|---|
| `references/investors_66.yaml` | `skills/deep-analysis/scripts/lib/investor_db.py` | 运行上游模块导出为 YAML（66 条） |
| `references/rules_by_investor.yaml` | `skills/deep-analysis/scripts/lib/investor_criteria.py::INVESTOR_RULES` | 运行上游模块导出为 YAML（**66 人 / 242 条**，权威口径） |
| `references/seats_23.yaml` | `skills/deep-analysis/scripts/lib/seat_db.py` | 运行上游模块导出为 YAML（23 条） |
| `references/schools/group-a-classic-value.md` | `skills/investor-panel/references/group-a-classic-value.md` | 原样 + 来源行 |
| `references/schools/group-b-growth.md` | 同名上游文件 | 原样 + 来源行 |
| `references/schools/group-c-macro-hedge.md` | 同名上游文件 | 原样 + 来源行 |
| `references/schools/group-d-technical.md` | 同名上游文件 | 原样 + 来源行 |
| `references/schools/group-e-china-value.md` | 同名上游文件 | 原样 + 来源行 |
| `references/schools/group-f-china-youzi.md` | 同名上游文件 | 原样 + 来源行 |
| `references/schools/group-g-quant.md` | 同名上游文件 | 原样 + 来源行 |
| `references/schools/group-i-serenity.md` | 同名上游文件 | 原样 + 来源行 |
| `references/quotes-knowledge-base.md` | `skills/investor-panel/references/quotes-knowledge-base.md` | 原样 + 来源行 |
| `references/serenity-voice.md` | `skills/investor-panel/references/serenity-voice.md` | 原样 + 来源行 |
| `references/trap_signals_8.md` | `skills/trap-detector/references/eight-signals.md` | 原样 + 来源行 |
| `references/personas/*.yaml` | `skills/deep-analysis/personas/*.yaml` | 51 个原样 + 来源行 |
| `references/dimensions_22.md` | `references/task1-data-collection.md`、`task2-dimension-scoring.md`、`assets/data-contracts.md` | **改写**（保维度语义 + 换 DSHQuant 取数通道） |
| `references/fin_methods.md` | `references/fin-methods/README.md`、`references/task1.5-institutional-modeling.md` | **改写**（保方法/参数 + 补口径澄清） |
| `SKILL.md`、`references/dshquant_mapping.md` | —— | **DSHQuant 原创适配层**（非上游内容） |

**未移植（有意）**：上游 22 个 `fetch_*.py` 抓取脚本、`lib/*` 计算与渲染代码、`report-template.html`、
`run.py` / `assemble_report.py`、测试套件、头像 SVG、`commands/` 命令定义、`hooks/`。
理由见 `dshquant_mapping.md` §六：DSHQuant 自有数据层与"数据驱动渲染"铁律，重复实现会造成口径漂移。

## 四、未验证 / 需谨慎引用项

1. **上游战绩类表述**（"八年一万倍""7 万炒到 14 亿""2025 全年成交 320 亿+"等）来源于媒体/社区，**不可独立核实**。
2. **Serenity（I 组）**：上游明确标注身份与战绩**未审计**；引用时必须保留该标注。
3. **席位溢价方向**（`seats_23.yaml` 的 `premium` 字段）：上游标注（如赵老哥"正面"、佛山无影脚"反向"），
   DSHQuant 本机**未独立复现**该统计；本机实证只有"游资大额净买整体负超额"（见 `niu-san-chenxiaoqun` §八）。
4. **180 条规则的权重与阈值**：为上游设计值，**未经 DSHQuant 回测校准**；不得据此声称任何胜率。
5. **口径不一致项**（规则 180/242、机构方法 17/22/23、persona 51/66）已在 §二 披露，引用须带口径。

## 五、合规声明

- 本 skill 及其参考文件**不构成投资建议**，不代客交易，不承诺收益。
- 角色扮演输出的 `comment` 字段是**语言风格模仿**，不代表当事人真实观点。
- 本 skill **不含任何行情/财务数据**，只有方法论、规则与公开语录；数据一律由 DSHQuant 本机数据层提供。
- 上游代码与文档的知识产权归原作者（MIT）；本适配层新增内容同样以 MIT 方式提供。
