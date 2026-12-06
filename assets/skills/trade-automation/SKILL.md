---
name: trade-automation
description: 交易自动化（DSHQuant 定稿口径，**纸面默认**）。当用户要求"自动下单/跑策略/委托执行/模拟盘/盯单"时使用——把 execution/ 的 OMS 状态机、订单级事前风控、Gateway/PaperGateway、仓位与止损规则装配成可复跑链路；真实资金动作必须先过 Agent 网关 scope 与人工确认。
whenToUse: 用户提到下单、委托、执行、模拟盘、纸面交易、OMS、券商网关、自动交易、止损单、仓位调整。
metadata:
  version: v1.0
  created: 2026-11-28
  scope: DSHQuant（主系统）
  dshQuant:
    schema_version: "1.0.0"
    project_type: skill
    category: "05"
    subcategory: 05.paper-live
    workflow:
      primary_stage: execution
      workflow_stages: [execution, orchestration, reporting]
    interface:
      mode: hybrid
      entrypoints:
        - kind: module
          path: execution/paper_gateway.py
        - kind: module
          path: execution/gateway.py
        - kind: module
          path: execution/plan_executor.py
        - kind: module
          path: execution/selftest.py
    summary_zh: 交易自动化装配：OMS/事前风控/纸面网关/执行计划，纸面默认且受 Agent 网关 scope 约束。
    status: active
    license: Apache-2.0（本仓）
    risk_note: 仅研究/模拟用途；真实下单需人工确认与显式授权，不构成投资建议，不承诺收益。
---

# 交易自动化（v1.0，纸面默认）

## 铁律（先读这四条，任何一条不满足就别往下走）

1. **默认纸面**：所有链路默认 `PaperGateway`（`execution/paper_gateway.py`），不触达真实券商；
2. **双开关**：Agent 网关（`deck/agent_gateway.py`）默认 `enabled=false`；即使开启，`live` scope 还须
   `paper_only=false` 的 token —— **两个开关同时打开**才可能下单，且每次调用写 `logs/agent_audit.jsonl`；
3. **订单级事前风控**：`risk/order_rules.py` + `execution/order_state.py` 的状态机是**唯一**下单入口，
   绕过它直接调 broker 属于违规用法；
4. **杀开关**：仓库根出现 `STOP_SIGNAL`/停机标记时，执行层必须停止发单（见 `execution/stop_daemon.py`）。

## 链路（研究 → 决策 → 执行 → 对账）

```
因子/策略信号（factors/、strategy/）
      ↓ 组合层验收（backtest/bt_runner.py，T+1 口径）
决策卡片（report/、/pitch 页）
      ↓ 人工确认 / 网关 scope
执行计划（execution/plan_executor.py）
      ↓ OMS 状态机（execution/order_state.py）+ 事前风控（risk/order_rules.py）
纸面网关（execution/paper_gateway.py）→ 成交/持仓台账（execution/store.py）
      ↓
对账与告警（/api/live/execution_orders、/api/live/execution_alerts）
```

## 标准动作（可复跑）

```powershell
# 1) 执行层自检（不连真实账户）
.venv\Scripts\python.exe -B -X utf8 execution\selftest.py

# 2) Agent 网关与 scope 自检（默认关；见 config/agent_tokens.json）
.venv\Scripts\python.exe -B -X utf8 validation\test_agent_gateway.py

# 3) 纸面执行计划（示例：只打印不落单；参数以 execution/README.md 为准）
.venv\Scripts\python.exe -X utf8 -c "import execution.plan_executor as p; print(p.__doc__)"

# 4) 对账（只读）
curl.exe -s http://127.0.0.1:8787/api/live/execution_orders
```

## 与"回测能赚钱"的区分（必须说清）

- 回测通过（`backtest-acceptance`）**只**说明口径没作弊，不说明实盘能赚；
- 执行层要额外面对：滑点、冲击成本、涨跌停不可成交、T+1 约束、停牌、券商拒单；
- 任何"自动交易收益"结论必须给：成本模型、成交假设、样本外区间、失效条件。

## 已知限制

- 券商适配器（`execution/broker_base.py` 的实现）在本机默认只有纸面实现；真实券商需自行接入并自测；
- 执行台账与持仓是**本地文件/SQLite**，多进程并发写需走 `execution/dispatch_queue.py`；
- 无行情时不得用最后价凑单（`execution/order_state.py` 会拒）；缺数据要报"不可判定"。

## 边界

本技能为**研究与模拟**用途；真实资金动作需人工确认与显式授权。不构成投资建议，不承诺收益、不承诺"无风险"。
