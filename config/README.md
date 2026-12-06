# config/ 配置目录说明（★R260 建立）

> 本目录是**全部"会变的东西"的落点**（架构铁律 2）：策略注册表、候选池、阈值、资产清单等**不得写死在代码里**，一律放这里。
> ★**当前规模（2026-12-04 实测）**：**29** 份 `*.yaml` ＋ **33** 份 `*.example`（★模板覆盖良好，符合铁律 3）。

## 〇、说明表怎么生成与校验（★R266 登记）

★**生成**：`python scripts/gen_config_inventory.py`（默认 **dry-run**，加 `--apply` 写回第五节）；
★**校验**：`python -B -X utf8 validation/test_config_inventory.py`（★**B4** 要求第五节所列配置集合 == 实际 `config/*.yaml` 集合）；
★**工作流**：新增/删除配置后 ⇒ ★**B4 会红** ⇒ 跑生成器 `--apply` ⇒ 再跑守卫 ⇒ 绿 ✓。

## 一、新增配置的三条约定（来自 AGENTS.md 铁律）

1. ★**同时提供 `.example` 模板**（开源包要求）；缺省值合理兜底，**缺失不崩溃**；
2. ★**代码只做读取与分发**，不硬编码业务数据；
3. ★**前端只经 API 消费**（页面禁止直连配置或数据库）。

## 二、怎么查"这份配置被谁读"

```powershell
# 把 <名> 换成配置名（不含扩展名）
Select-String -Path (Get-ChildItem -Recurse -Include *.py,*.js,*.html -File).FullName -Pattern "<名>" | Select-Object -First 20
```

## 三、命名约定（经验性，★非强制）

| 模式 | 通常含义 |
|---|---|
| `*_coverage.yaml` | ★数据覆盖/新鲜度口径（★含 `display.<key>.carriers` 真实载体并集，R254 起） |
| `*_inventory.yaml` | ★清单类（页面、资产、路由） |
| `sources.yaml` | ★数据源适配器登记（含 `license`） |
| `*_budget*.yaml` / `*_limit*.yaml` | ★阈值类 |
| `*.example` | ★模板（可入库；真实配置可能不入库） |

## 四、★已知待办（诚实登记）

1. ★**无逐份说明表**：21 份配置**各控制什么**目前没有一处汇总 ⇒ 新读者只能逐个打开（★建议：写一个**自动生成**脚本，从每个 `.yaml` 的**首行注释**提取说明 ⇒ 见 `validation/README.md` 第 11 条"三层验证"口径）；
2. ★**`docs/README.md` 未收录本目录**（实测 0 处提及 config/）⇒ 建议在文档总索引里加一行指针。

---

★**建立原因（R260 实测）**：`config/README.md` **原本不存在**，而 `config/` 有 21 份 yaml ⇒ **"哪份配置控制什么"无处可查**（★发现性问题）⇒ 本文件先立**约定与查法**（★这些**不会随配置增减而过期**），逐份说明表留作待办。

## 五、配置逐份说明（★自动生成，勿手改；生成器 scripts/gen_config_inventory.py）

> ★**生成方式**：从每份 `.yaml` 前 3~4 行注释中**首个含文字的 `#` 行**提取说明（★跳过 `===` 分隔线）；模板列依次尝试 `<名>.example` 与 `<名>.yaml.example`。
> ★**新鲜度由守卫校验**：`validation/test_config_inventory.py` 的 **B4** 要求本表所列集合 == 实际 `config/*.yaml` 集合（★双向）。

| 配置文件 | 模板 | 说明（取自文件首注释） |
|---|---|---|
| `alpha191_factors.yaml` | alpha191_factors.yaml.example | Alpha191 因子目录（国泰君安 191 短周期价量因子） |
| `attribution.yaml` | attribution.yaml.example | 组合绩效归因（Brinson-Fachler + Carino）配置 · DeepSeek HARNESS Quant |
| `chain_pipeline.yaml` | chain_pipeline.yaml.example | 决策链环节 ← 「完整数据管道」重算步骤（★R158 2026-10-08） |
| `code_normalize_targets.yaml` | code_normalize_targets.yaml.example | config/code_normalize_targets.yaml |
| `data_coverage.yaml` | data_coverage.yaml.example | 数据覆盖审计注册表（data/coverage_audit.py 读取；缺失时脚本用内置缺省，不会崩） |
| `data_provenance.yaml` | data_provenance.yaml.example | 数据资产画像登记表（自动生成，请勿手改本文件；改 data/migration/gen_provenance.py 后重新生成） |
| `data_schema.yaml` | data_schema.yaml.example | data_schema.yaml —— 字段统一「单一事实来源」(Single Source of Truth) |
| `execution.yaml` | execution.yaml.example | 执行层配置（本机实际配置） |
| `ext_gitcn_factors.yaml` | ext_gitcn_factors.yaml.example | 外部策略/因子导入目录（来源：gitcn.org 收录项目 → 券商金工研报复现库） |
| `factor_agenda.yaml` | factor_agenda.yaml.example | 因子研究议程（directions / hypothesis / quota）★R712 |
| `factor_factory.yaml` | factor_factory.yaml.example | 因子工厂配置（AlphaGPT 蒸馏版）—— 词表 / 搜索 / 硬门槛 |
| `factor_rules.yaml` | **缺失** | 因子规则（data/factor_audit.py 自动生成） |
| `gap_audit.example.yaml` | **缺失** | 缺口清单的「补下载」通道（R707） |
| `gap_audit.yaml` | gap_audit.yaml.example | 缺口清单的「补下载」通道（R707） |
| `lake_factors.yaml` | lake_factors.yaml.example | lake 因子注册表（★2026-09-17 生成，请勿手改数值字段） |
| `monitor.yaml` | monitor.yaml.example | config/monitor.yaml — 盘中监控与预警参数（★2026-10-03 新增 monitor/ 层） |
| `negative_list.yaml` | negative_list.yaml.example | risk/negative_list.yaml — 「热度点名」负面清单配置 ★2026-10-04 第十二批 |
| `niu_personas.yaml` | niu_personas.yaml.example | 牛散 persona 注册表（唯一真源）— 控制页「牛散」与牛散决策入池共用 |
| `notify.yaml` | notify.yaml.example | 推送通道配置模板（★2026-10-03 新增 monitor/notify.py） |
| `page_inventory.yaml` | page_inventory.yaml.example | 页面清单（活页 / 冻结页）—— ★2026-10-07 R8 新增 |
| `panel_investors.yaml` | panel_investors.yaml.example | 大佬评审团（66 位投资人）· 页面与数据源配置 —— 唯一真源 |
| `params.yaml` | params.yaml.example | DSHQuant 参数文件 |
| `retail_sentiment.yaml` | retail_sentiment.yaml.example | config/retail_sentiment.yaml — 散户情绪因子族 · 动态配置 |
| `seat_tags.yaml` | seat_tags.yaml.example | 龙虎榜席位标签库（唯一真源；读：data/build_seat_flow.py） |
| `selection_protocol.yaml` | selection_protocol.yaml.example | 选股协议 2.0（DSH-Select 2.0）—— 通道预算 / Regime 政策 / 持有缓冲 / 硬排除 |
| `skill_taxonomy.yaml` | skill_taxonomy.yaml.example | 技能与 Agent 生态目录（taxonomy）—— ★R711 参照 github.com/quantskills/quantskil |
| `sql_console.yaml` | sql_console.yaml.example | 「数据」页 SQL 查询控制台（库/表范围与限额）—— ★R697 新增 2026-11-27 |
| `strategies_dsl.yaml` | strategies_dsl.yaml.example | （无内联说明） |
| `task_console.yaml` | task_console.yaml.example | config/task_console.yaml — 「任务」页（数据页 Tab，位于「数据湖概览」之后）的数据通道 |
| `tasks.yaml` | tasks.yaml.example | 日常任务清单（唯一真源 ★2026-09-13；★2026-09-17 补：A股数据补全任务） |
| `tasks_auto.yaml` | **缺失** | 自动生成（data/autofill.py gen_tasks）· 数据下载类任务 |
| `ui_menu.yaml` | ui_menu.yaml.example | 侧边栏菜单 · 唯一真源 |
| `ui_run_cmds.yaml` | ui_run_cmds.yaml.example | 前端「怎么跑一轮 / 怎么复算」命令矩阵（★2026-10-06 新增） |
