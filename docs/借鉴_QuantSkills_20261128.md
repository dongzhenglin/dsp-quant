# 借鉴 QuantSkills（github.com/quantskills/quantskills）升级 DSHQuant 的技能 / Agent 生态（R711）

> 参照仓库：<https://github.com/quantskills/quantskills>（"QuantSkills 组织的全景导航：面向 AI Agent 的开源量化
> Skill & Agent 生态，从数据、因子研究、回测验证到风险监控与交易自动化"，2,990★，2026-11-28 更新）
>
> **一句话结论**：它真正值钱的不是"目录内容"，而是**目录的生成机制**——每个 Skill/Agent 在自己的根声明里
> 写事实，构建器**校验 + 规范化 + 生成带 `snapshot_id` 的快照**，展示物只消费同一份快照，且**失败不用半个快照
> 覆盖上一份**。本仓此前 17 个技能是"文件名 + 一段自由文本"，没有任何机器可读契约 ⇒ 本轮把这条链补齐，
> 并把**风险监控 / 交易自动化**两个空分类用 2 个新技能填上（业主口径的五段至此 7/7 分类、6/6 视图全覆盖）。

---

## 一、参照物核查（读了什么）

| 文件 | 体量 | 本轮的用处 |
|---|---|---|
| `docs/superpowers/specs/2026-08-10-quantskills-catalog-contracts-migration-design.md` | 26,285 B / 360 行 | **契约设计定稿**：01–10 分类、14 阶段、声明 schema、Envelope/Profile、故障安全与验收门禁 |
| `scripts/snapshot-contract.mjs` | 22,330 B | 快照校验器（闭集/枚举/版本/一致性） |
| `scripts/catalog-model.mjs` | 930 B | 只做三件事：加载快照 → 按分类组装 → 过滤 `deprecated` |
| `scripts/verify-build.mjs`、`tests/catalog-admission-security.test.mjs` | 8,938 B | 生成物校验与准入测试 |
| `site/catalog.json` | 557,697 B | 生成物本体（README/Pages 都从它渲染） |
| `README.md` / `README.en.md` | 85,728 / 93,523 B | 双语展示（**由 catalog 渲染**，不是手写） |

其设计稿的三条硬约束（本仓照搬）：

1. **一源一物**：事实在**每个仓库的根声明**（SKILL.md / AGENTS.md），`registry.json` 是**生成物，禁止人工修补**；
2. **闭集校验**：未知键报错（拼写错误不得被静默忽略）；
3. **故障安全**：扫描/解析/schema 任一失败，**不得用成功子集覆盖上一份完整快照**；README 与 Pages 必须
   记录同一 `snapshot_id`，不一致即构建失败。

---

## 二、本仓改造前的真实状态（不是"没做"，是"没契约"）

- 17 个技能（`assets/skills/*/SKILL.md`，与 `harness/home/skills` 逐字节镜像，守卫 `test_skills_sync`）；
- frontmatter 是**自由格式**：有 `name/description/whenToUse/metadata`，但 `metadata` 里各写各的
  （有的 `version`、有的 `source_repo`、有的 `license_note`）⇒ **无法回答**：
  "数据类技能有几个？""哪些技能能被 Agent 直接调用？""风险监控有技能吗？"
- 没有注册表、没有分类学、没有覆盖矩阵、没有机器可读入口；
- **风险监控 / 交易自动化 两个领域一个技能都没有**（`risk/`、`execution/` 有代码，但没有面向 Agent 的技能封装）。

> 这正是参照仓库设计稿 §1 点名的那类问题："名称看起来能衔接，却没有机器可验证契约"。

---

## 三、按建议顺序落地的四项

| 序 | 事项 | 落地物 | 为什么排这里 |
|---|---|---|---|
| **P1** | **声明契约**（闭集字段 + 枚举 + 语义一致） | 19 个技能 `metadata.dshQuant` + 1 个 Agent 预设 `dshQuant` | 没有声明就没有可校验的事实，后面全是空转 |
| **P2** | **分类学 + 生成器 + 快照**（单向链、决定性 id、原子写） | `config/skill_taxonomy.yaml(+.example)`、`data/skill_registry.py`、`scripts/build_skill_registry.py` | 分类学是"会变的东西"⇒ 进配置；生成器只做校验/分发 |
| **P3** | **可发现性**（API + 人读/机读三件产物） | `/api/live/skills`、`/skills_brief`、`/skills_detail?name=`；`registry.json/.md` + `agent_manifest.json` | Agent 与页面都需要一个**稳定入口**，而不是去扫文件系统 |
| **P4** | **补空分类**（业主口径的数据→…→交易） | 新增 `risk-monitor`（04）、`trade-automation`（05）两个技能 | 覆盖矩阵上空着的两格，靠目录是填不上的，得有真技能 |

### 3.1 声明块长什么样（技能）

```yaml
metadata:
  dshQuant:
    schema_version: "1.0.0"
    project_type: skill            # skill | agent
    category: "04"                 # 01 数据 / 02 因子 / 03 回测 / 04 风险 / 05 交易 / 06 研究 / 07 生态
    subcategory: 04.portfolio-risk # 必须属于该 category
    workflow:
      primary_stage: risk          # 唯一，且必须 ∈ workflow_stages
      workflow_stages: [risk, monitoring, reporting]
    interface:
      mode: hybrid                 # structured | hybrid | natural-language | not-applicable
      entrypoints:                 # ★路径必须真实存在（"声明了但不可调用"= 假接口）
        - {kind: module, path: risk/risk_agent.py}
    summary_zh: 一句话（≤200 字）     # 目录里展示的权威文案
    status: active                 # active | draft | deprecated
    license: Apache-2.0（本仓）
    risk_note: 研究/风控辅助用途，不构成投资建议；预警不等于交易指令。
```

**闭集**：出现未知键直接失败（`DECL_KEYS` 11 个）。**语义约束**：

- `category` ↔ `subcategory` 归属必须一致；`primary_stage ∈ workflow_stages ⊆ stages`；
- `interface.mode=not-applicable` 必须给合法 `reason`；`structured|hybrid` 必须至少 1 个 `entrypoints`；
- **04/05（风险/交易）必须写 `risk_note`**；`license` 必填；`summary_zh` ≤200 字；
- **禁用承诺词**（保证收益/稳赚/必赚/躺赚/无风险套利/包赚）出现在摘要/描述/风险声明里即失败。

### 3.2 生成链

```text
config/skill_taxonomy.yaml（分类学：7 类 / 16 阶段 / 6 视图 / 治理规则）
        +  19×SKILL.md（metadata.dshQuant）+ 1×preset.yml（dshQuant）
                    ↓ 扫描 → 校验（闭集）→ 规范化（去掉生成期字段）
        snapshot_id = sha256(规范化资产集)[:16]
                    ↓ 临时目录写入 → 回读校验（id/条数/md 同源）→ os.replace
   output/skill_registry/{registry.json, registry.md, agent_manifest.json}
                    ↓ 只读
        /api/live/skills      /api/live/skills_brief      /api/live/skills_detail?name=
```

**故障安全**：`write_snapshot()` 在有 `errors` 时**拒绝覆盖**（返回 `ok=false` + 原因），旧快照原样保留。
**决定性**：同一份声明两次构建必得同一 `snapshot_id`（`generated_at` 不参与 id）。

---

## 四、实测（可复算）

```powershell
# 1) 契约校验（零错误才允许写快照）
.venv\Scripts\python.exe -X utf8 scripts\build_skill_registry.py --check
# 2) 生成/刷新快照（原子替换）
.venv\Scripts\python.exe -X utf8 scripts\build_skill_registry.py --write
# 3) 守卫（21 项，含 13 条反证 / 故障安全 / 决定性）
.venv\Scripts\python.exe -B -X utf8 validation\test_skill_registry.py
# 4) 双副本一致（改 assets 必须同步 harness/home）
.venv\Scripts\python.exe -B -X utf8 validation\test_skills_sync.py
```

实测输出（2026-11-28 23:0x）：

```
资产 20（skill 19 / agent 1）｜分类 7/7
  视图「数据基础」：2 条   视图「因子研究」：4 条   视图「回测验证」：4 条
  视图「风险监控」：1 条   视图「交易自动化」：2 条  视图「研究与治理」：14 条
✓ 校验通过；快照 id = e4e9315f79e7b9b5
→ output/skill_registry/{registry.json, registry.md, agent_manifest.json}
```

| 指标 | 改造前 | 改造后 |
|---|---|---|
| 有机器可读声明的资产 | 0 / 17 | **20 / 20**（19 skill + 1 agent） |
| 覆盖的一级分类 | 无法统计 | **7 / 7**（含新增的 04 风险、05 交易） |
| 覆盖的五段视图 | 无法统计 | **6 / 6**（数据 2 / 因子 4 / 回测 4 / 风险 1 / 交易 2 / 研究与治理 14） |
| 声明闭集校验 | 无 | 11 字段闭集 + 6 类枚举 + 归属/阶段/入口存在性 |
| 失效保护 | 无 | 有错误**拒绝覆盖**旧快照（守卫 A12 反证） |
| 机器入口 | 无 | 3 条只读 API + 3 份产物（含 `agent_manifest.json`） |
| 守卫 | 0 项 | **21 项**（A1–A13 / B1–B5 / C1–C3） |

---

## 五、新增的两个技能（填掉 04/05 的空格）

### 5.1 `risk-monitor`（04 / 04.portfolio-risk）

- 装配本仓**已有**的风控能力：`risk/risk_agent.py`、`risk/position_monitor.py`、`execution/stop_policy.py`、
  `risk/order_rules.py` + `/api/live/alerts`、`/api/live/execution_alerts`；
- 输出规定为**三行**（结论三档 / 证据含缺口标注 / 下一步可复跑命令）；
- 硬约束：**缺数据报"不可判定"不填 0**；台账为空只能说"无持仓"不能说"无风险"；阈值必须在 `config/` 找到依据。

### 5.2 `trade-automation`（05 / 05.paper-live）

- 链路：信号 → 组合层验收 → 决策卡片 → **纸面网关** → OMS 状态机 + 事中风控 → 对账告警；
- 四条铁律：**默认纸面**、**双开关**（网关 `enabled=false` 默认 + `paper_only` token）、
  **唯一入口**（`risk/order_rules.py` + `execution/order_state.py`，绕过即违规）、**杀开关**（STOP 标记）；
- 明确区分"回测通过 ≠ 实盘能赚"，并要求成本/成交假设/样本外/失效条件。

> 两个技能都带 `risk_note`，都被校验器强制检查；它们**不带来任何收益承诺**，只把既有模块的
> 使用边界写清楚——这也是参照仓库 §8 的要求（涉及因子/策略/回测/交易的仓库必须声明风险边界）。

---

## 六、边界与未做（与结论同页）

1. **不做 Envelope v1 + 8 个数据 Profile**：本仓的数据契约已由
   [`数据边界全量明细.md`](数据边界全量明细.md)（80+ 条）、各 loader 与 `data/import_contract.py` 承担；
   再造一套会**分叉**（同一份数据两套契约比没有契约更糟）。参照仓库做 Envelope 是因为它要跨 158 个**独立仓库**组合，
   本仓是同仓脚本，边界不同。
2. **不做兼容性矩阵**（compatible/adapter-required/…）：本仓技能调用同仓模块，不存在跨仓版本组合；
   改为校验 `entrypoints` **真实存在**（更硬的判据）。
3. **不做 5 运行时**（cursor/claude-code/codex/hermes/openclaw）：本仓只有 DeepSeek Harness 一个运行时；
   声明块放在 `metadata.dshQuant` 里，**不动 DSH 技能 schema**（`name/description/whenToUse/metadata`），
   已验证 DSH 侧加载行为不变（`test_skills_sync` 5/0）。
4. **不做 README/Pages 渲染器**：人读版是 `registry.md`（同 `snapshot_id`），页面走 `/api/live/skills*`；
   不生成静态站点（本仓页面是 API 驱动的 v2 页）。
5. **不写 GitHub description/Topics**：参照仓库自己也把这条列为"另行授权"，本仓无此需求。
6. **04/05 仍然偏薄**（各 1 个技能）：这两个是"封装既有模块 + 写清边界"，不是"新建风控/交易系统"；
   下一步应补：预警阈值自动化（`04.alerts`）、券商适配器与对账（`05.orders-execution`）。
7. **页面区块未加**：本轮只做 API + 产物 + 守卫；`/control` 或门户加"技能生态"卡片是下一步（API 已就绪）。

---

## 七、对"提升 Skill & Agent 生态能力"的直接回答

| 能力 | 之前 | 现在 |
|---|---|---|
| Agent 能否**发现**技能 | 扫目录、读全文 | `agent_manifest.json` / `/api/live/skills_brief`（名字、触发词、阶段、入口） |
| 能否判断"这技能**能不能被调用**" | 靠人试 | `entrypoints` 路径存在性校验（缺失即校验失败） |
| 能否看出**覆盖缺口** | 说不清 | `coverage.by_domain/by_view` + `gaps`（本轮发现并补掉 04/05 空格） |
| 声明**写错**会怎样 | 静默生效/静默忽略 | 闭集 + 枚举 + 归属 + 阶段包含 + 入口存在性，**直接失败** |
| 生成物**过期/半截** | 无此概念 | 决定性 `snapshot_id` + 原子替换 + 有错误拒绝覆盖（守卫 A11/A12/A13） |
| 治理（收益承诺/风险声明） | 靠自觉 | 禁用承诺词 + 04/05 强制 `risk_note`（守卫 A7/A8） |

---

## 八、改动文件清单

**新增**：
`config/skill_taxonomy.yaml`(+`.example`)｜`data/skill_registry.py`｜`scripts/build_skill_registry.py`｜
`deck/skill_live.py`｜`validation/test_skill_registry.py`｜
`assets/skills/risk-monitor/SKILL.md`｜`assets/skills/trade-automation/SKILL.md`（+ `harness/home/skills` 镜像）｜
`output/skill_registry/{registry.json, registry.md, agent_manifest.json}`（生成物）

**修改**：
17 个 `assets/skills/*/SKILL.md` 的 frontmatter（只加 `metadata.dshQuant`，正文未动；+ 运行时镜像）｜
`harness/home/.agent-presets/quant-miner/preset.yml`（加 `dshQuant`）｜
`deck/deck_server.py`（3 条路由白名单 + 派发 + 导入）
