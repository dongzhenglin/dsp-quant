# 借鉴 QuantDinger 对照评审（2026-11-27）

> 对象：[`OpenByteInc/QuantDinger`](https://github.com/OpenByteInc/QuantDinger) —— 自托管「Agentic Trading OS」
> （Apache-2.0；**14,019 star / 2,849 fork**；2,007 个文件；2026-11-27 仍在推送）。
> 目的：只找**能补 DSHQuant 真实缺口**的点，不做"清单式重构"。
> 方法：拉 README（中/英）+ 仓库树 + 关键模块源码（`strategy_v2/sandbox.py`、`protection.py`、`readiness.py`、
> `utils/risk_guard.py`、`mcp_server`、`docs/trading/LIVE_TRADING_SAFETY_CN.md`），
> 再对 DSHQuant 全仓 grep + 模块核对（833 py / 220,085 行 / 113 条守卫）。

---

## 0. 结论（5 行）

1. QuantDinger 是**分布式 SaaS 级**交易 OS（Postgres/Redis/Kafka/Celery/Prometheus/多租户/加密+IBKR），
   **整体架构不值得抄**（DSHQuant 是本地单用户 SQLite + 脚本链，迁移成本 ≫ 收益）。
2. 但有 **4 个"小而硬"的设计**值得借：**不可信策略沙箱**、**费用感知的移动止盈**、
   **Agent/MCP 最小权限网关**、**策略清单+就绪检查**。
3. DSHQuant **已经覆盖**了它最核心的风控哲学（确定性 RiskAgent 一票否决 + 审计 + 安全模式），
   ⇒ 不要再抄一套风控。
4. **最便宜的高价值**：`risk_guard.trailing_exit_locks_net_profit` 的"移动止盈必须覆盖双边费用"
   —— 本仓 `stop_rules.py` 的 8 条规则**完全没有费用项**（grep `fee` 在 risk/execution = 0）。
5. **最贵的真缺口**：DSHQuant **没有沙箱**——而 HARNESS/AI 可以生成并执行脚本（`data/task_run.py` 直接跑任意
   `--script`），一个坏策略能删库/外联。QuantDinger 的 `strategy_v2/sandbox.py` 是现成范式。

---

## 1. QuantDinger 的关键事实（实测）

| 维度 | 事实（源码/文档） |
|---|---|
| 架构 | Nginx + Flask/Gunicorn + **PostgreSQL** + Redis（缓存/队列）+ **Kafka**（事件骨干）+ Celery worker/beat + **Prometheus/Grafana/Alertmanager** |
| 策略契约 | **Strategy API V2**：`contract.py`（48KB）清单/校验、`runtime.py`（143KB）运行时、`deployment.py`、`protection.py`、`readiness.py` |
| **沙箱** | `strategy_v2/sandbox.py`（19.6KB）：**子进程 + 仅 JSON 传输 + 资源/字节上限 + 超时**（单次回调 20s、实盘请求 120s、回测 900s；请求 512MB/响应 256MB 上限）；**订单种类白名单**（quantity/value/target_*）；**不带券商凭据** |
| 风控 | `utils/risk_guard.py`：`coerce_fee_rate`（百分数误传自动 ÷100）+ **`trailing_exit_locks_net_profit`（移动止盈必须覆盖 `2×fee` 的往返成本）**；`live_trading/account_risk.py`；`protection.py` 的 `ProtectionSpec`（止损/止盈/移动止损/激活/分批/时限） |
| 交易前过滤 | 可选 **AI/JEV 过滤器只评估"新开仓"**；**平仓/止损/止盈/紧急操作绕过 AI**；确定性风控是最终权威；决策留审计 |
| Agent/MCP | `/api/agent/v1` + 独立 `mcp_server`（pip 包）：**租户级 token**；实盘需 **scope 含交易 + `paper_only=false` + 服务端 `AGENT_LIVE_TRADING_ENABLED=true` + 运营者 allowlist** 四件同时满足 |
| OpenAPI/CI | `app/openapi/` 自动生成 + `.spectral.yaml` 规则 + `openapi-ci.yml`；另有 security/scorecard/reuse/DCO CI |
| 策略库 | `library/indicators`（365 个）+ `library/strategies`（编号/命名/风险模板） |
| 容量/就绪 | `readiness.py`：**universe 历史可得性**（snapshot-only 数据不许回测到快照日之前）+ **warmup 缺口**逐标的报告；`strategy_capacity_probe.py` |

---

## 2. DSHQuant 现状（对照证据）

| QuantDinger 能力 | DSHQuant 现状 | 证据 |
|---|---|---|
| 确定性风控一票否决 | **已有且更贴 A 股**：RiskAgent 硬约束/审核顺序（熔断→回撤→单笔→集中度→行业→总仓位）/审计/安全模式 | `risk/risk_agent.py` 头注释 6 条原则 |
| 止损止盈规则 | **已有 8 类**（硬止损/时间/支撑/ATR/MA/回撤/分批止盈/Regime） | `risk/stop_rules.py` |
| **费用感知的移动止盈** | **缺**：8 条规则无任何费用项（`grep fee` 在 `risk/*`、`execution/*` = 0，只有归因文档提"未建模"） | `risk/stop_rules.py` L1-40；`risk/portfolio_attribution.py` L63 |
| **不可信策略沙箱** | **缺**：`data/task_run.py` 直接 `--script` 跑任意 Python；无进程/资源/网络隔离 | `data/task_run.py`；全仓 grep `sandbox` 仅无关命中 4 处 |
| **Agent/MCP 最小权限** | **缺**：Deck 是 `ThreadingHTTPServer`，42 个 `/api/live/*` 路由，**本地无 API token**；HARNESS token 只用于 GUI 登录 | `deck/deck_server.py` L43；`deck/live_api.py` 42 路由 |
| **MCP Server** | **缺**：全仓无 MCP 服务端（仅 HARNESS 自身可能有 MCP 客户端能力） | grep `mcp` = 0（2 处误命中） |
| **OpenAPI 规范** | **缺**：42 路由无 spec；无 Spectral/契约 CI | grep `openapi` = 0（2 处误命中） |
| **订单意图/成交/对账** | **部分**：`strategy/paper_account.py` 有持仓/成交；**无 intent id → fill → 对账** 链 | grep `order.?intent` = 0 |
| **策略清单/就绪检查** | **部分**：策略是 dict/脚本；回测内部有零散检查，无统一 manifest/readiness 门 | `backtest/bt_runner.py` 加载逻辑；无 `manifest.py` |

> 结论：QuantDinger 的「分层」和「最小权限」设计值得借；
> 它的「分布式基础设施」「多租户/SaaS」「加密/IBKR」**不借**。

---

## 3. P0：三个值得抄的点

### P0-1 不可信策略沙箱（借 `strategy_v2/sandbox.py`）

- **DSH 缺口**：HARNESS / AlphaGPT / 社区策略都能生成 Python，而 `data/task_run.py` 用当前用户权限直接执行
  ⇒ 一个坏脚本可删 `data/cache/*.db`、读 `.env`、外联。
- **可抄的具体设计**（都已在本仓有对应物）：
  1. **子进程 + 仅 JSON 传输**（stdin/stdout），父子进程只交换 `{intent, orders, error}`；
  2. **资源/时间硬顶**：单次回调 20s、回测 900s、请求 512MB / 响应 256MB；
  3. **能力白名单**：订单种类限定 `quantity/value/target_*`；**不注入任何凭据环境变量**；
  4. **清单发现**：`inspect_strategy_v2()` 先校验 manifest 再跑；
  5. **每次回测一个进程**（用完即回收），实盘部署才常驻。
- **DSH 落地**：`data/sandbox_run.py`（子进程 + JSON + `resource`/`job` 限额 + 临时工作目录只读挂载），
  `data/task_run.py` 加 `--sandbox`（**只给 AI 生成/第三方策略**，仓内既有脚本保持原路径）；
  守卫 `validation/test_sandbox.py`：① 越权写工作区外必须失败；② `socket` 外联必须失败；③ 死循环必须超时；
  ④ 正常策略结果逐字一致（反证）。
- **风险**：Windows 无 seccomp；用 **Job Object + 受限 token + 目录 ACL** 近似，别声称"内核级隔离"。

### P0-2 费用感知的移动止盈（借 `risk_guard.trailing_exit_locks_net_profit`）

- **DSH 缺口**：`stop_rules.py` 的「阶段高点回撤 8%」/「跌破 MA」只比价格，**不扣双边费用**
  ⇒ 小涨后回撤触发"止盈"，费后可能仍亏（尤其 R397 后费用按日分段）。
- **可抄公式**（QuantDinger 原文）：
  `min_move = 2×fee + buffer`；多头要求 `exit ≥ entry×(1+min_move)`；空头对称。
- **DSH 落地**：`risk/stop_rules.py` 的 `TRAILING_HIGH`/`TRAILING_MA` 增加"费后保本"判据，
  费率取 `data/fee_schedule.round_trip_cost(exit_date)`（R397 已有）；参数 `risk.trailing_fee_buffer` 进 `params.yaml`；
  守卫 `validation/test_stop_fee_floor.py`：合成"涨 0.3% 后回撤"⇒ 费后不盈，必须**不**报"止盈"；涨 3% 必须报。
- **收益**：改掉一个真实的口径漏洞；工作量 ~30 分钟。

### P0-3 Agent/MCP 最小权限网关（借 `/api/agent/v1` + `mcp_server`）

- **DSH 缺口**：42 个 `/api/live/*` 本地无 token；HARNESS agent 可调任何接口；没有"纸面/实盘"开关。
- **可抄的四件套**（QuantDinger 的硬规则）：
  1. **租户/客户端 token + scope**（read / backtest / paper / live）；
  2. **`paper_only` 标志**（token 级）；
  3. **服务端总开关**（`AGENT_LIVE_TRADING_ENABLED`，默认 false）；
  4. **allowlist**（可调路由/标的/金额上限）+ **每次调用审计**（谁/何时/参数/结果）。
- **DSH 落地**：`deck/agent_gateway.py` 中间件（默认关闭；`config/params.yaml::agent_gateway` 三段：
  `enabled/paper_only/allow_routes`）；`mcp/` 薄服务（只暴露 **只读 + 回测 + 纸面** 工具，不暴露写库/下单）；
  守卫 `validation/test_agent_gateway.py`：无 token 401、scope 不足 403、`paper_only` 下 live 路由 403、
  allowlist 外 403、审计落盘（含 4 反证）。
- **风险**：本地单用户，别做多租户；token 存 `config/`（gitignore）+ 启动打印一次。

---

## 4. P1：值得排队

| # | 借鉴点 | DSH 缺口 | 落地方案 |
|---|---|---|---|
| P1-1 | **策略清单 + 就绪检查**（`contract.py`/`readiness.py`） | 策略无 manifest；回测不做"universe 历史可得性/预热够不够"的统一门 | `strategy/manifest.py`（name/version/universe/warmup/lookback/params_schema）+ `strategy/readiness.py`（snapshot-only 不许回测到快照前；warmup 缺口逐票报告）；`bt_runner`/`paper_account` 共用 |
| P1-2 | **OpenAPI + Spectral/契约 CI** | 42 路由无 spec、无 drift 检查 | 从 `live_api` 路由表生成 `openapi.json`（含 schema），`.spectral.yaml` 最小规则（路径/响应/错误码），CI 校验 spec↔路由一致；守卫 `test_openapi_drift.py` |
| P1-3 | **订单意图 → 成交 → 对账** | paper 账户只有成交，无 intent/对账 | 最小三表 `order_intents(id,strategy,ts,side,qty,status)` / `fills` / `reconcile_report`；`strategy/paper_account.py` 先写 intent 再写 fill；守卫：intent 未成交不得出现在持仓、成交与持仓逐日对账 |
| P1-4 | **百分比/费率归一防御**（`coerce_fee_rate`） | R397 已按日分段，但调用方仍可能把 `0.1` 当 10% 或 0.1% | 在 `fee_schedule` 增加 `coerce_rate()`（>0.05 视为百分数÷100），所有入口走它；守卫反证 |

---

## 5. P2：看情况

- **容量探测**（`strategy_capacity_probe.py`）：DSH 九步链已有"容量"一项，可对照其**单票冲击成本**口径。
- **可观测性**（Prometheus/Grafana）：DSH 有 `health_*` JSON + 矩阵；可加 `/metrics`（RED 指标），但本地收益低。
- **社区库组织**（365 indicators / 编号 strategies）：可借"编号+版本+风险模板"的目录规范，不必抄内容。
- **多语言 README/CI**（DCO/scorecard/REUSE）：工程卫生，非功能。

---

## 6. 明确不抄

| 不抄 | 理由 |
|---|---|
| Postgres + Redis + Kafka + Celery + Nginx + K8s 分布式栈 | DSH 本地单用户、SQLite + 脚本链；引入后运维成本 ≫ 收益，且会推翻 113 条守卫 |
| 多租户 / SaaS / 支付 / 计费 | 与本地自用定位不符 |
| 加密交易所（Binance/OKX/Bybit…）/ IBKR / Alpaca | A 股日频/5m，无外盘需求 |
| 完整 `runtime.py`（143KB）Strategy API V2 | 体量过大；只借 **sandbox/contract/readiness** 三个切面 |
| AI 交易过滤器本身 | DSH 的 RiskAgent 已覆盖"确定性最终权威"；AI 只应做**开仓前**的可选否决，且默认关闭（可后续加） |

---

## 7. 建议执行顺序

1. **P0-2 费用感知移动止盈**（~30 min，改 1 个文件 + 1 守卫，立刻修口径漏洞）
2. **P0-1 沙箱**（~2h，`data/sandbox_run.py` + `task_run --sandbox` + 4 条反证守卫）
3. **P0-3 Agent 网关**（~2–3h，token/scope/paper_only/allowlist/审计 + 4 反证）
4. P1-1 清单/就绪 → P1-2 OpenAPI → P1-3 订单意图对账 → P1-4 费率归一

> 纪律同前：**先写守卫（含反证）→ 落地 → 登记 docs/README + 记录 → 跑全量套件**。

---

## 8. 附：本轮实测数据

```
QuantDinger: 14,019 star / 2,849 fork / 2,007 files / Apache-2.0 / pushed 2026-11-27
关键文件: strategy_v2/sandbox.py 19,625B · contract.py 47,936B · runtime.py 143,539B
          protection.py 20,688B · readiness.py 3,129B · risk_guard.py 1,789B
DSHQuant : 833 py / 220,085 lines / SUITES=113
grep=0  : sandbox / mcp / openapi / order_intent / (risk|execution 下的 fee)
已有    : RiskAgent（否决/审计/安全模式）、stop_rules 8 类、fee_schedule（R397 分段费率）
```
