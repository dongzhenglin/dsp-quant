# 借鉴 QuantMind（github.com/qusong0627/QuantMind）升级"量化大脑 + 因子自主进化"（R712）

> 参照仓库：<https://github.com/qusong0627/QuantMind>（"QuantMind 量化大脑开源版"：AI 原生多市场量化平台，
> 集成 Qlib / RD-Agent 因子演化 / QuantBot 工作台；2,039★，`master`，4,229 个文件，2026-11-28 更新）
>
> **一句话结论**：QuantMind 的"大脑"不是一个大模型，而是**四个工程层**——
> ① **研究方向**（direction：假设 + 配额 + 批次）② **经验记忆**（试过什么、成败如何，跨轮复用）
> ③ **反馈规划**（把当轮证据变成下一轮动作）④ **统一状态面**（议程/记忆/池/作业一屏可见）。
> 本仓前三层**完全没有**（`--theme` 只是个字符串，跑完就散），第四层是 6 个分散接口。
> 本轮按 ①→②→③→④ 补齐；**没有**照搬它的 Qlib / RD-Agent 代码生成 / 模型工场 / 多市场 / 通达信桥
> ——理由逐条写在 §六（同仓脚本 vs 多仓平台的边界不同）。

---

## 一、参照物核查（读了什么）

| 位置 | 体量 | 它解决什么 |
|---|---|---|
| `backend/services/engine/alpha_agent/` | **~90 个模块** | 因子研究平台：`factor_jobs*`（作业/预算/对账）、`factor_pool*`（多样性/正交/边/记忆/证据）、`direction_*`（**方向分解/采样/配额/批次**）、`experience_memory`、`trajectory_store`、`research_pipeline`、`statistical/*`（IC/稳定性/中性化/可交易性/去重/成本/复杂度） |
| `alphaagent/app/qlib_rd_loop/conf.py` | 5.3 KB | RD 循环的**角色装配**：`hypothesis_gen → hypothesis2experiment → coder → runner → summarizer`，`evolving_n` 轮 |
| `alphaagent/components/coder/CoSTEER/evolving_strategy.py` | 4.0 KB | **经验复用**：成功过的 task 直接取实现；失败过的 task 不再重试（`queried_knowledge`） |
| `skills/README.md` + `_shared/SKILL_TEMPLATE.md` | 9.3 KB + 1.8 KB | 技能契约（本仓 R711 已对齐同一套思路：声明 + 枚举 + 入口） |
| `prompts/rd-agent-factor-mining.md` | 1.0 KB | 一句话触发"方向 + 股票池 + 市场 → 管线"，**分段汇报** |
| `strategy_templates/` | 26 个 json+py 对 | 策略 = **参数化模板 + 代码**（可被 Agent 选择/填参） |

其 `evolving_strategy.evolve()` 的三段逻辑（本仓最该学的部分）：

```python
if task_desc in queried.success:  evo[i] = queried.success[task_desc]   # 做过 → 复用
elif task_desc not in queried.failed: to_be_done.append(i)              # 没失败过 → 才做
# 剩余名额受 select_threshold 限制（预算内选一部分做）
```

---

## 二、本仓改造前的真实状态

| 能力 | 之前 | 说明 |
|---|---|---|
| 研究方向是有对象的吗 | **否** | `--theme 量价结构` 只写进文件名；没有 id/假设/配额/状态，跑完不知道"哪个假设被证伪" |
| 预算按方向分吗 | **否** | 全凭 `population × generations`，方向之间没有权重 |
| 上一轮学到什么 | **否** | 淘汰原因写在归档里，下一轮生成器**从零采样**，不知道"这族查过了" |
| 下一轮该改什么 | **否** | 报告只描述当轮，不给动作 |
| 大脑状态一屏可见吗 | **否** | 议程/记忆/池/工厂分散在 6 个接口，Agent 要逐个问 |

---

## 三、按建议顺序落地的四项

| 序 | 事项 | 落地物 | 为什么排这里 |
|---|---|---|---|
| **P1** | **研究议程**（方向 = 假设 + 配额 + 状态） | `config/factor_agenda.yaml(+example)`、`factors/agenda.py`、`tools/factor_agenda.py` | 没有"方向"这个对象，后面三层都无处挂载 |
| **P2** | **经验记忆**（append-only，跨轮复用） | `factors/memory.py`（`output/factor_memory/experience.jsonl`） | 有了方向，才谈得上"这个方向试过什么" |
| **P3** | **反馈规划**（当轮证据 → 下一轮动作） | `factors/feedback.py`、`cli.py feedback` | 记忆 + 证据 → 动作，闭环的最后一环 |
| **P4** | **统一大脑状态**（只读聚合，逐块降级） | `deck/brain_live.py`、`/api/live/brain(_brief)`、`tools/brain.py` | 前三层产出需要一个"一屏看清楚"的入口 |

### 3.1 P1 研究议程：方向必须有**可证伪的假设**

```yaml
directions:
  - id: D01
    name: 缩量回调后反弹
    hypothesis: 换手率回落且价格处于近 20 日低位时，后续 20 日出现均值回复的概率更高
    quota: 0.22          # 相对权重，自动归一化
    status: active       # active | paused | blocked | done
    tags: [量价, 反转]
policy: {min_quota: 0.05, max_active: 6, require_hypothesis: true, auto_pause_after: 3}
```

校验（失败即不能用）：`id` 唯一、`quota>0` 且不低于 `min_quota`、`status` 枚举、
**`hypothesis` 必填**（"方向 ≠ 名字，要能证伪"）、active 数 ≤ `max_active`。

分配：`allocate(n)` 用**最大余数法**（确定性、合计恰为 n，不四舍五入超分）。
实测 `--n 60` → `{D01:13, D02:11, D03:11, D04:10, D05:8, D06:7}`。

### 3.2 P2 经验记忆：**append-only + 幂等 + dry 不判死**

一行一条 JSON：

```json
{"ts":"...","run_id":"factory_run_R712_D01_20261128_223345","run_mode":"full",
 "direction":"D01","stage":"stage_a","verdict":"reject","reason":"year_flip",
 "formula":["CORR60","DELTA5"],"readable":"CORR60(...)","canonical_id":"...",
 "icir":0.31,"t_hac":2.1,"max_abs_corr":0.62,"seed":20261128}
```

三条纪律（对应 `evolving_strategy` 的 `queried_knowledge`）：

1. **幂等**：同 `(run_id, stage, canonical_id)` 重复写入自动跳过（重跑不翻倍）；
2. **dry 不判死**：`known_bad()` 只采信 `run_mode == "full"`（对照/实验轮不该把家族判死）；
3. **可回灌**：`prompt_block()` 输出"已证伪/已验证"清单，直接拼进 LLM 提示词
   （等价于 RD-Agent 的 `failed_task_info_set`）。

### 3.3 P3 反馈规划：只给建议，**不自动改口径**

`plan()` 的三条规则（证据驱动，不拍脑袋）：

| 证据 | 动作 |
|---|---|
| 某淘汰原因占比 ≥35% | 对应该原因的动作（如 `year_flip` ⇒ 查 regime；`dedup` ⇒ 换赛道；`low_coverage` ⇒ 换叶子） |
| Stage A 有通过但组合层 0 | 收紧评分口径/换调仓/加行业中性 |
| 同一族被尝试 ≥3 次 | 给同族设配额（生成器在族内空转） |

★ **方向暂停判据只有一处**：`agenda.suggestions()`（跨 `auto_pause_after` 轮才建议 paused）。
`feedback` 引用它，不自建第二套 —— 避免本仓最常犯的"同一判据两份实现"。

### 3.4 P4 统一大脑状态：逐块降级

`GET /api/live/brain` 五块：`agenda`（方向/配额/产出/建议）、`memory`（条数/按方向/失败原因/Top 族）、
`factory`（最近一轮 evaluated/pass/stage_b）、`pool`（factor_pool.db 按状态计数）、`skills`（R711 注册表）。

**任一块失败只降级该块**（`ok=false` + `hint`），`health.blocks_ok/5` 如实可见 ——
"报表可以空，大脑必须知道自己哪块瞎了"。

---

## 四、实测（全部可复算）

```powershell
# 0) 议程
.venv\Scripts\python.exe -X utf8 tools\factor_agenda.py check
.venv\Scripts\python.exe -X utf8 tools\factor_agenda.py allocate --n 60
# 1) 真跑一轮（挂到 D01；写入经验记忆；不改历史口径）
.venv\Scripts\python.exe -X utf8 factors\factory\cli.py run --stocks 40 --population 16 `
  --generations 2 --topk 2 --no-extras --direction D01 --theme R712_D01
# 2) 产出统计 + 建议
.venv\Scripts\python.exe -X utf8 tools\factor_agenda.py progress
.venv\Scripts\python.exe -X utf8 tools\factor_agenda.py suggest
# 3) 下一轮计划
.venv\Scripts\python.exe -X utf8 factors\factory\cli.py feedback --stdout
# 4) 大脑一屏
.venv\Scripts\python.exe -X utf8 tools\brain.py
# 5) 守卫
.venv\Scripts\python.exe -B -X utf8 validation\test_quant_brain.py
```

实测（2026-11-28 22:3x，40 只 / 16×2 / `--no-extras`）：

- 议程：**6 方向 / active 6**，配额归一化合计 **1.0**，`--n 60` 分配 **13/11/11/10/8/7**；
- 真跑一轮 D01：评估 **28** / 合法 26 / Stage A 过 0 / Stage B 2（过 0）；
  **经验记忆写入 28 条**（幂等），归档新增 `direction/agenda/dry_run/memory` 字段；
- 淘汰直方图（**剔除 `ok`=求值成功**后）：`year_flip 15 / dedup 11` ⇒ 建议 **"查 regime"**；
- 方向建议：`D01 继续跑（仅 1 轮，需 ≥3 轮才判 paused）`、`D02~D06 补跑`；
- 大脑：**5/5 块可读**（agenda/memory/factory/pool/skills），brief **795 B**，
  pool 实测 **570 条**（active 64 / candidate 406 / retired 92 / monitoring 1 / needs_extra 7）；
- 守卫 `test_quant_brain.py` **23 项**（A1–A8 / B1–B5 / C1–C3 / D1–D3 / E1–E4），含反证：
  单轮全灭**不**建议暂停、`known_bad` **不**采信 dry、单块失败**只降级**。

---

## 五、与 QuantMind 的取舍（照搬了什么 / 没搬什么）

**照搬的机制（四个）**：方向+配额、经验记忆（成功复用/失败不再试）、反馈驱动下一轮、统一状态面。

**刻意不搬（附理由）**：

| QuantMind 有 | 为什么不搬 |
|---|---|
| **Qlib** 数据/回测/模型栈 | 本仓已有 `bars.db`+`hist_mv`+`bt_runner`+九步验证链，且数据边界/复权口径已定稿；引入 Qlib 会**分叉收益口径**（R391 刚修完 qfq 基准错位） |
| **RD-Agent 代码级**因子生成（LLM 写 python 并执行） | 本仓 LLM 引擎输出的是**公式 token**（`factors/factory/llm_loop.py` 已做校验-重试）；**代码执行需要沙箱**，本机无容器隔离 ⇒ 只做"公式级"进化，不做"代码级执行"（见 §六） |
| **模型工场（13 模型）+ 批量推理** | 本仓 `models/` 已有单模型打分策略与每日批量推理（R708）；扩到 13 模型属**独立项目**，不在"大脑/进化"这条线上 |
| **多市场（港美/期货/加密）** | 本仓数据只覆盖 A 股 + 目录 ETF；多市场要先解决数据源与交易日历，不是本轮能兑现的 |
| **通达信桥（TDXBridge.exe）** | 本仓 R705 已接 eltdx/本地 `vipdoc` 数据通道；再引入一个 exe 桥只增加部署面 |
| **文档摄取（MinerU）→ 因子** | 有价值但依赖 OCR/解析服务；本仓 `alpha-gpt` 侧已有"报告→假设"的提示框架，先做提示层，不做解析服务 |

---

## 六、边界与未做（与结论同页）

1. **议程配额是"建议性"的**：本仓不自动按配额调用 LLM（无无人值守 LLM 调度）。
   落地方式是 `tools/factor_agenda.py prompt --out-dir ...` 生成**每个方向一份提示词**，
   由 Agent/人执行；`allocate()` 保证总量与权重可对账。
2. **没有代码执行沙箱**：`llm_loop.classify` 只校验 RPN 语法/arity；**不执行** LLM 生成的 Python。
   要做 RD-Agent 式代码级进化，前提是先有沙箱（容器/子进程白名单+超时+无网）。
3. **记忆是文件而非库**：`experience.jsonl` append-only，单机几十万条没问题；跨机/并发写需要
   换 SQLite（与 `factor_pool.db` 同库同事务）——**未做**，因为当前是单机研究场景。
4. **暂停判据保守**：跨 `auto_pause_after`(3) 轮才建议 paused；单轮 0 产出只提示"继续跑"。
   避免"一次噪声运行把方向判死"（本仓 R709 的教训：1~2 seed 的效果不可靠）。
5. **大脑只读**：不触发任务、不改池、不写库；`health` 只统计块可读性，不代表策略好坏。
6. **未做前端卡片**：`/api/live/brain(_brief)` 已就绪，门户/控制页的"大脑"卡片是下一步。

---

## 七、对"整体量化大脑 + 因子自主进化"的直接回答

| 能力 | 之前 | 现在 |
|---|---|---|
| 知道**往哪挖** | 一个 theme 字符串 | 6 个方向（可证伪假设 + 配额 + 状态），预算可分配到名额 |
| 知道**挖过什么** | 归档里散着 | 经验记忆：28 条/轮，按方向/阶段/原因可查，幂等可重跑 |
| 知道**哪些别再试** | 不知道 | `known_bad`（仅采信 full 轮）+ `prompt_block` 回灌 LLM |
| 知道**下一轮改什么** | 报告只描述当轮 | `feedback`：淘汰直方图 → 动作建议（含证据），方向暂停只由 agenda 判定 |
| 一屏看**大脑状态** | 6 个接口逐个问 | `/api/live/brain` 五块 + `health` 逐块降级；`tools/brain.py` 一句话看全 |
| **可复现/可审计** | — | 分配确定性、记忆幂等、dry 不判死、守卫 23 项（含 6 条反证） |

---

## 八、改动文件清单

**新增**
`config/factor_agenda.yaml`(+`.example`)｜`factors/agenda.py`｜`factors/memory.py`｜`factors/feedback.py`｜
`deck/brain_live.py`｜`tools/factor_agenda.py`｜`tools/brain.py`｜`validation/test_quant_brain.py`｜
`output/factor_memory/experience.jsonl`（生成物）

**修改**
`factors/factory/pipeline.py`（`--direction` / 经验记忆写入 / 归档字段）｜
`factors/factory/cli.py`（`--direction` / `--no-memory` / `feedback` 子命令 / prompt 注入记忆）｜
`deck/deck_server.py`（`/api/live/brain(_brief)` 白名单 + 派发 + 导入）
