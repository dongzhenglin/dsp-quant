---
name: risk-monitor
description: 风险监控与预警（DSHQuant 定稿口径）。当用户要求"看风险/盯持仓/查预警/组合压力/止损检查/风控体检"时使用——把 risk/ 与 monitor/ 层的既有能力（组合风险、个股风险、止损规则、异动预警、PBO/归因）装配成一次可复跑的风控巡检，并明确"哪些是数据缺口、哪些是真风险"。
whenToUse: 用户提到风险、风控、回撤、止损、仓位上限、预警、异动、压力测试、组合健康度，或要求"盯一下/体检一下"当前持仓与市场状态。
metadata:
  version: v1.0
  created: 2026-11-28
  scope: DSHQuant（主系统）
  dshQuant:
    schema_version: "1.0.0"
    project_type: skill
    category: "04"
    subcategory: 04.portfolio-risk
    workflow:
      primary_stage: risk
      workflow_stages: [risk, monitoring, reporting]
    interface:
      mode: hybrid
      entrypoints:
        - kind: module
          path: risk/risk_agent.py
        - kind: module
          path: risk/position_monitor.py
        - kind: module
          path: execution/stop_policy.py
        - kind: api
          path: deck/live_api.py
    summary_zh: 风险监控巡检：组合/个股风险、止损规则、异动与预警、归因与压力测试的可复跑装配。
    status: active
    license: Apache-2.0（本仓）
    risk_note: 研究/风控辅助用途，不构成投资建议；预警不等于交易指令，实盘前必须人工复核。
---

# 风险监控与预警（v1.0）

## 什么时候用

- 盘中/盘后问「现在风险大不大」「持仓有没有触发止损」「有没有异动预警」；
- 调仓或加仓前做一次**风控体检**（仓位上限、集中度、单票风险、行业暴露）；
- 归因：当天/本周的亏损来自市场（beta）还是个股（alpha）。

**不用**在需要真实下单时加载 —— 下单走 `trade-automation`（纸面默认），本技能只做**观测与判定**。

## 数据与判定来源（唯一真源，别另写一套）

| 用途 | 入口 | 说明 |
|---|---|---|
| 组合风险/仓位清单 | `risk/risk_agent.py` | 读执行层持仓与 `config/` 阈值，输出风险标签 |
| 个股风险/止损检查 | `risk/position_monitor.py`、`execution/stop_policy.py` | ATR 止损/移动保护规则（`risk/atr_stops.py`） |
| 下单前风控 | `risk/order_rules.py`、`execution/order_state.py` | 订单级事前风控（超限拒单） |
| 市场/异动预警 | `/api/live/alerts`、`/api/live/execution_alerts`、`monitor/` | Deck 只读 API；页面在 `/monitor`、`/execution` |
| 过拟合/衰减 | `risk/pbo.py`、`risk/factor_attribution.py` | 回测验收链的一部分，不是实时期望 |

## 标准巡检（3 步，逐条可复跑）

```powershell
# 1) 组合层：持仓 / 仓位 / 集中度 / 触发中的止损
.venv\Scripts\python.exe -X utf8 -c "from risk.risk_agent import *; print('load ok')"

# 2) 订单级风控自检（不连真实账户）
.venv\Scripts\python.exe -B -X utf8 validation\test_agent_gateway.py

# 3) 预警与执行告警（只读 API，需 Deck 在跑）
curl.exe -s http://127.0.0.1:8787/api/live/alerts
curl.exe -s http://127.0.0.1:8787/api/live/execution_alerts
```

> 端口以本机 `config/` 与 Deck 实际监听为准（默认 8787）；**不要**把 `:3080` 当数据接口（那是 HARNESS 宿主）。

## 输出格式（给人看的三行结论）

1. **结论**：正常 / 关注 / 需处置（只三档，不写"建议买入/卖出"）；
2. **证据**：哪条规则触发、阈值多少、实际值多少；数据缺口的**必须标注**（缺 ≠ 0，见数据边界第 5 条）；
3. **下一步**：要看哪个页面/跑哪条命令（可复跑），或"需人工决定"。

## 已知限制（必须一并说明）

- 预警基于**日频/分钟频本地数据**，停牌、涨跌停、快照域缺口会漏判；缺数据时报"不可判定"，**不填 0**。
- 组合风险依赖执行层持仓台账；台账为空时只能说"无持仓"，不能说"无风险"。
- 任何阈值改动都要能在 `config/` 找到依据；**不要把阈值写进提示词**（会与代码分叉）。

## 边界

本技能输出为**研究/风控辅助**，不构成投资建议，也不承诺任何收益或"无风险"。真实资金动作必须人工确认。
