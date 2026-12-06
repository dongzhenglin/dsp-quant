# execution — DSHQuant 执行层

> 把「已经决定好的下单意图」可靠地送到券商并跟踪到终态。
> 本层**不产生交易信号**，也不判断该不该买——那是 `strategy/` 与 `risk/` 的职责。

## 分层定位

```
选股 / 择时 (strategy/ranking, timing, pool_*)
        │  产出：一个 score 矩阵 / 候选池
        ▼
风控 (risk/stop_rules, risk_agent, base_pool)
        │  产出：能不能买 / 什么时候卖（规则判定）
        ▼
执行层 (execution/ ← 本包)          ← 此前是空白
        │  产出：订单生命周期、成交回报、失败重试与告警
        ▼
券商 (broker_base 适配器)
        └─ PaperBroker（已实现）│ TDX / QMT（待接，需券商端权限）
```

## 快速上手（模拟盘）

```python
from execution import (load_execution_config, load_risk_config, ExecutionStore,
                       PaperBroker, DispatchQueue, PlanExecutor, StopDaemon,
                       TradePlan, PlanOrder, PriceType)

cfg    = load_execution_config()                 # config/execution.yaml（缺失则全缺省）
store  = ExecutionStore()                        # data/cache/execution.db
dq     = DispatchQueue(cfg, order_handler=None)  # 先建队列
broker = PaperBroker(cfg, store=store)           # 默认读 bars.db 真实行情
ex     = PlanExecutor(cfg, store, broker, dispatch=dq)
dq.set_order_handler(ex.handle_order)            # 再回填 handler（解耦构造顺序）
dq.set_cancel_handler(ex.handle_cancel)
dq.start()

report = ex.execute_plan(TradePlan(plan_id="2026-09-16-A", source="turn_low", orders=[
    PlanOrder(code="600519.SH", side="buy", qty=200, price_type=PriceType.MARKET.value),
]))
print(report["status"], [(o["side"], o["status"]) for o in report["orders"]])

dq.stop()
```

跑自测：

```bash
.venv\Scripts\python.exe -m execution.selftest        # 端到端，30 项
.venv\Scripts\python.exe -m execution.codes           # 各模块也可单独跑
.venv\Scripts\python.exe -m execution.stop_daemon
```

## 模块清单

| 模块 | 职责 |
|---|---|
| `codes.py` | 代码口径收敛（分层声明，禁止手写切片） |
| `order_types.py` | 基础类型与状态枚举 |
| `order_state.py` | 订单状态机（含 `CANCEL_FAILED → CANCELLING` 撤单重试边） |
| `config.py` | 配置加载（`config/execution.yaml`，缺失不崩溃、负值夹紧） |
| `broker_base.py` | 券商适配器接口（place / cancel / query / last_price） |
| `paper_broker.py` | 模拟盘适配器 + `bars.db` 行情源（含陈旧度检测） |
| `features.py` | **行情特征**（ATR / 均线 / 斜率 / 极值 / 突破点支撑供给） |
| `stop_policy.py` | **止损策略翻译**（`risk/type_stop_rules` → `risk/stop_rules`） |
| `store.py` | SQLite 持久化（订单 / 计划幂等 / 事件 / 告警 / 止损状态） |
| `dispatch_queue.py` | **双通道派单**（下单串行节流、撤单独立通道） |
| `stop_daemon.py` | 止损执行守护（失败重试 + 告警，绝不静默失效） |
| `plan_executor.py` | 计划执行（持久化幂等、先卖后买、超时撤单、对账） |
| `selftest.py` | 端到端自测（55 项，可执行） |
| `live_api.py` | **数据通道**（供 `/api/live/execution*` 消费，只读） |
| `write_api.py` | **写操作**（`/api/execution/*`，fail-closed + 二次确认） |
| `logic_rules.py` | **可量化逻辑失效规则**（把文字描述变成机器规则） |

## 本包修正的 5 个静默失效缺陷

这些缺陷来自对 QuantMind 实盘桥的审计（机制重写，未复制其代码）。
共性是**不报错、不崩溃，只是让你以为的保护/幂等/限速实际不存在**。

| 编号 | 缺陷 | 本包的做法 |
|---|---|---|
| **A** | 派单节流只约束「出队」，任务却丢进线程池并发执行 → 柜台请求速率不受控 | 下单通道**单线程串行**，节流点落在券商调用之后，`1/submit_interval` 是真实上限 |
| **B** | 撤单只在队列层优先，出队后仍抢同一线程池 → 大单阻塞时撤单照样被饿死 | 撤单走**独立通道 + 独立线程**，与下单不共享执行资源 |
| **C3** | 止损卖出失败后异常被吞、监控被无条件关闭 → 标的**永久失去保护且不告警** | 失败后**保持监控**、退避重试、写告警；仅确认成功才解除；超限转 `needs_manual` 并抛**严重告警** |
| **C4** | `entry_price<=0` 时所有百分比规则静默不触发，无任何提示 | 注册时即校验，**拒绝注册并告警**（`require_entry_price`） |
| **C5** | 计划幂等仅存内存（注释称"可从日志恢复"实无恢复逻辑）→ 重启后重复下单 | 幂等键落 SQLite，**跨进程重启依然生效** |

另加一层同类防护：**行情陈旧或取不到价时不用旧价判定**（用过期价会让止损该触发却没触发），
改为跳过并告警。见 `stop_daemon.max_price_staleness_days`。

## 两个必须知道的设计取舍

1. **下单吞吐上限 = 1 / `dispatch.submit_interval_ms`**（默认 50ms → 20 笔/秒）。
   这是刻意取舍：保护柜台限流优先于榨吞吐。
   需要更高吞吐请**调小间隔，而不是加线程**——加线程会把缺陷 A 重新引入。
2. **卖出失败采用「有界重试 + 响亮升级」而非无限重试**：
   达到 `max_exit_attempts` 后停止自动重试，转为 `needs_manual` 状态并抛 critical 告警。
   停止重试是为了不抖动，抛告警是为了**不静默**。

## 代码口径（务必遵守）

`codes.normalize()` 是唯一入口，**禁止在 SQL / 比较里手工切片**。

实测于 `data/cache/bars.db`（2917 万行）：

| 类别 | 口径 | 示例 |
|---|---|---|
| 个股 | **后缀式** | `600519.SH`、`000001.SZ`、`830799.BJ`（实测 5891 个） |
| 指数 | **前缀式** | `SH.000001`、`SZ.399006`（实测 15 个，与 `config/params.yaml` 的 `index_codes` 一致） |

⚠️ **已知歧义**：`000001` 同时是深市平安银行（`000001.SZ`）与上证综指（`SH.000001`）。
裸 6 位一律按**个股**解析；要表达指数必须显式写前缀式。

判定规则是「**交易所 + 数字段**共同决定」而非书写形式——
只看数字段会把 `000001.SZ`（个股）误判成指数并产出 `SZ.000001`，直接**静默查空**。
本模块已就此写了回归断言。

## 类型化止损接线（ATR / 均线 / 突破点）

`risk/type_stop_rules.py` 里「止损 = 对应该类机会的逻辑失效点」——
不同机会类型用不同止损。此前这些规则需要的行情量**无人提供**，
导致 ATR / 均线 / 支撑三类规则在实盘上**永不触发**（静默失效）。
本次接线补齐了这条链路：

```
入场决策 (Pitch, 带 otype 与突破点 pivot_price)
      │  PlanOrder(..., pivot_price=) + TradePlan(otype=)
      ▼
PlanExecutor  买单成交 → 自动注册止损监控（带 otype / pivot_price）
      ▼
StopDaemon    按 otype 取差异化策略
      ├─ stop_policy.build_policy(otype)  → StopRules 配置 + 所需特征清单
      └─ features.PriceHistory            → ATR / MA(n) / 极值
      ▼
StopRules.check(entry, current, atr=, ma_50=, pivot_price=, peak_price=, hold_weeks=)
```

各类型实际生效的规则（实测）：

| 机会类型 | 可执行规则 | 需特征 |
|---|---|---|
| `breakout` | 硬止损 10% + **突破点下方 8%** + **MA10 移动** + 回撤 10% + 4 周时间 | pivot, MA10 |
| `reversal` | **ATR×3** 宽止损（替代固定%） + 3 周时间 | ATR(14) |
| `event` | 硬止损 6% + 回撤 10% + 4 周时间 | — |
| `value` / `quality_gap` / `pv_consensus` | **无硬止损**（实证删除） + 时间止损 + 回撤线 | 部分需 MA |
| `revalue` | 无硬止损 + **MA20** + 回撤 12% + 13 周时间 | MA20 |

### ⚠️ 接线时踩到并已修的一个陷阱

`type_stop_rules` 里四类的 `stop_loss_pct` 是 **`None`**（实证删除硬止损），
而 `StopRules.__init__` 是 `config.get("stop_loss_pct", 0.07)`——
**默认值只在键缺失时生效**。把 `None` 原样传进去，`check()` 里
`pnl <= -self.stop_loss_pct` 会变成 `-None` 抛 `TypeError`。

后果不止是这一个标的：该异常会冒出 `poll_once`，**中断整轮巡检**——
所有持仓的止损都不再被检查，只留一行日志。
因此 `stop_policy` 一律 **strip 掉值为 None 的键**，并附带 `validate_rule_config()` 校验；
`selftest` 里有专门的回归断言（含"真的透传进去确实会抛"的反向验证）。

### 另外两层防护

1. **逐标的异常隔离**：`poll_once` 对每个标的单独 try/except。
   单个标的的坏规则/坏数据只影响它自己，其余持仓照常判定，并写 `stop_check_error` 告警。
2. **缺数据必须可见**：ATR/均线取不到时该条规则跳过，但会写
   `last_skip_reason` + `stop_feature_missing` 告警；
   缺突破点则写 `stop_missing_pivot` 告警——**不静默少一条保护**。

### 边界：哪些规则本层不假装能判

这些会被登记为 `manual_review` / `inactive` 并显式返回，**不会静默丢弃**：

- `logic_fail_rules`（财务证伪 / 资金流逆转 / 量价背离…需财务与资金流数据）
- `fake_exit_levels` 的 2/3 级（需启动 K 线最低点，属入场上下文）
- `ma60_gate` —— 属**买入侧**闸门，应在选股环节拦，不在止损执行层
- `anti_hunt`（整数位避让/缓冲/收盘触发）—— 属**下单价位**细节

## 手工下单 / 撤单 / 止损接管（写操作）

`execution/write_api.py` 是执行层**唯一**能改变交易状态的入口，按 **fail-closed** 设计。

| 端点 | 作用 |
|---|---|
| `POST /api/execution/order` | 手工下单（可带 `otype` / `pivot_price`，成交后自动挂对应差异化止损） |
| `POST /api/execution/cancel` | 手工撤单（终态订单返回 409） |
| `POST /api/execution/stop_register` | 手工注册/更新止损监控 |
| `POST /api/execution/stop_disarm` | 手工解除止损（**降保护**，高亮告警） |
| `POST /api/execution/stop_enable` | 手工恢复止损监控 |

### 三道闸门（缺一不可）

1. **二次确认** —— 请求体必须带 `confirm`。配置了 `live_confirm_token` 时须完全匹配；
   未配置时须为字面量 `"confirm"`。
2. **执行层开关** —— 下单/撤单额外要求 `config/execution.yaml` 的 `enabled: true`。
   **默认为 false**，没显式打开之前一律拒绝。
3. **审计** —— 每次尝试（含被拒绝的）都写 `exec_events`，可回溯。

安全旁路：`dry_run: true` **任何情况下都允许**，只校验与回显，不碰券商、不下单。
页面「手工操作」Tab 的每个表单都有「预览（dry_run）」按钮。

**校验顺序刻意是「dry_run → 二次确认 → 存在性」**：授权必须先于存在性披露，
否则未授权请求可以用 403/404 的差异探测出某个标的是否挂了止损监控。

**已知取舍**：手工单不走派单队列（服务进程内直连券商），
因此队列的节流与撤单优先保护对手工单不生效。手工单是低频人工动作，可接受；
批量自动单必须走 `PlanExecutor` + `DispatchQueue`。

### 沙箱模拟盘

`config/execution.yaml` 的 `paper.db_path` 留空 = 生产 `data/cache/paper.db`；
指向别的文件即可开沙箱账户，试手工下单不影响真实模拟盘记录：

```yaml
paper:
  db_path: "data/cache/paper_sandbox.db"
```

### 测试守则（本包的血泪教训）

`execution/` 的自测必须遵守两条，否则"验证"本身会变成事故：

1. **绝不依赖磁盘配置**：断言"必须被拒绝"的用例，必须**显式注入**一个
   `enabled=False` 的配置对象，不能读 `config/execution.yaml`。
   本轮就踩到过：把真实配置改成 `enabled: true` 后，断言从
   「enabled=false 必须 403」变成了**真实发起下单**（幸好是市价单，
   被行情陈旧度守护拦下，`paper.db.orders` 为空、无成交）。
2. **状态库与账本一律指向临时文件**：所有 `ExecutionStore` / `PaperBroker`
   都要 monkeypatch 到系统临时目录。`PaperBroker` 的构造函数会经由
   `PaperAccount` 往账本**建表并插入账户行**——即使订单最终没成交，
   也会留下痕迹（本轮 `paper.db` 被建了 4 张表 + 一行 `default` 账户，已还原）。

`execution/selftest.py` 内置了**生产库防污染哨兵**：开跑前快照
`paper.db` / `execution.db` 的表结构与行数，跑完比对，任何改动都判为失败。

## 可量化的「逻辑失效」规则

`risk/type_stop_rules.py` 的 `logic_fail_rules` 原本是**文字描述**，只能登记为"待人工复核"。
其中三条本质是价量数据，已在 `execution/logic_rules.py` 变成机器规则：

| 规则 | 机会类型 | 判据 | 动作 |
|---|---|---|---|
| `momentum_negative` | reversal | N 日动量 < 阈值 | **触发卖出** |
| `new_low_break` | reversal | 跌破**入场前** N 日最低价 | **触发卖出** |
| `shrink_rally` | pv_consensus | 上涨但量能 < N 日均量的 ratio 倍 | **仅告警**（不清仓） |

规则由 `config/execution.yaml` 的 `logic_rules.rules[]` 声明（阈值外置），
新增/改参数不改代码；`/api/live/execution_enums` 动态下发规则目录。

三点设计取舍：
1. **动作分级**：`sell` 与 `warn` 分开。"量价背离"只该预警，不该清仓——
   一刀切卖出会毁掉 pv_consensus 这类策略。
2. **入场前低点必须取自入场当时可见的历史**：故 `exec_stops` 增加 `entry_date` 列，
   由成交/注册时写入，**不允许**用行情最新日凑（否则支撑位会随行情漂移）。
3. **已自动化的项从 `manual_review` 移入 `auto_rules`**：不再重复提示"要人工复核"，
   但**财务/资金流/公告类仍留在 manual_review**——本层不假装能判。

## 界面与 API 通道

按 `AGENTS.md`「先建数据通道再建 UI」落地：

```
ui_v2/pages/execution.html  （/execution 路由）
        │  LW.api.get（禁止前端直连数据库）
        ▼
deck/deck_server.py  →  execution/live_api.py  →  ExecutionStore(SQLite) + bars.db
```

**5 个端点**（全部只读，统一信封 `{ok, schema_version, ts, ...}`）：

| 端点 | 内容 |
|---|---|
| `/api/live/execution` | 总览：开关 / 券商 / 派单约定 / 生命周期 / 计数 / 安全项 / `write_ops` / **`data_freshness`** |
| `/api/live/execution_positions` | 持仓 + 每只持仓**实际生效的止损规则**（含"未生效规则"原因、孤儿监控） |
| `/api/live/execution_orders` | 委托流水（状态机状态、撤单尝试次数、最近错误） |
| `/api/live/execution_alerts` | 告警（未决优先，critical 高亮） |
| `/api/live/execution_enums` | **枚举动态下发**：机会类型 + 各类型止损方案 + 订单/止损状态 |

页面遵守 `deck/UI_STANDARD.md`：设计令牌来自 `ui_common.css`/`app.css`、动画只用
`anim_common.css` 现成类（不写 `@keyframes`）、字段全走 `R._f()` 兜底、
配色走 `R.color()`（**A股红涨绿跌**）、枚举走 `R.otypeCN()` 动态下发、空态用 `.lw-empty`。

### ⚠️ 本数据通道的两条只读铁律

1. **绝不实例化 `PaperBroker`**——它的构造函数会经由 `strategy.paper_account.PaperAccount`
   往生产 `data/cache/paper.db` **建表并插入账户行**。持仓一律以 `mode=ro` 读取，
   表不存在时返回空 + 显式说明。
2. **绝不把异常抛到 HTTP 层**——所有异常转成 `ok:false` + `error`，
   否则前端只能看到一个 500，没有任何可读信息。

**一处已知的写副作用（无害，但如实说明）**：首次调用本 API 会创建执行层自己的状态库
`data/cache/execution.db`（`CREATE TABLE IF NOT EXISTS`，全表 0 行）。
这是执行层的自有库，与你的既有数据无关；`paper.db` 不会被本层写入。
若希望连空库也不创建，可在 `live_api._store()` 里改为"库不存在则返回空结构"。

## 运维须知：行情新鲜度只影响市价单

`paper_broker` 有一条**陈旧度守护**：当需要**从行情取价**时，若行情日期超过
`stop_daemon.max_price_staleness_days`（默认 7 天）就**拒绝成交**——
拿过期价成交会让盈亏与止损判定全是错的。

**关键区分（2026-09-16 实测确认）**：

| 订单类型 | 是否取行情 | 是否受陈旧度限制 |
|---|---|---|
| **限价单**（`price_type=0` 且给了 `price`） | 不取价，直接用你给的价格 | **不受限制，可正常成交** |
| **市价单**（`price_type=1`） | 必须取最新价 | **受限制**，行情过期即拒绝 |

也就是说：**行情落后时你仍然可以用限价单交易**，只有市价单会被拦。
这一区分来自实测（沙箱里下了一笔限价单，200 股 @1300.0 正常成交；
同一天下市价单被拒：「行情已过期（最新 2026-09-08，距今超过 7 天）」）。

**2026-09-16 实测本机 `data/cache/bars.db`**：

| adjust | 最新交易日 |
|---|---|
| `none`（默认使用） | **2026-09-08**（落后 8 天） |
| `hfq` | 2026-09-08 |
| `qfq` | 2026-09-16（当天） |

要让**市价单**也能用，三种修法（按推荐度）：

1. **先跑行情日更脚本**，把 `none` 补到当天（最正确）；
2. 把 `config/execution.yaml` 的 `paper.price_adjust` 改成 `qfq`
   （bars.db 里 qfq 通常更新更及时；模拟盘自洽性不受影响，
   但 qfq 与"真实成交价"语义不同）；
3. 调大 `max_price_staleness_days` —— **会削弱保护，不推荐**。

这一信息已通过 `/api/live/execution` 的 `data_freshness` 下发，
页面落后时会显示醒目横幅，不必等下单被拒才发现。

### 改配置 vs 改代码，生效方式不同

| 改动 | 生效方式 |
|---|---|
| `config/execution.yaml`（含 `enabled`、`db_path`、规则阈值） | **立即生效**——`load_execution_config()` 每次请求现读文件，无需重启 |
| `execution/*.py` 或 `deck_server.py` | **必须重启 8787**——Python 模块在服务启动时已加载进内存，改文件不生效 |

### 读写必须用同一个账本

`paper.db_path` 决定读写**两侧**用哪个账本。
早期版本只有写入端跟随该配置、读取端硬编码生产 `paper.db`，
会出现「订单成交了、持仓页却是空的」——已修正（`live_api._paper_db_path()`），
并在持仓 Tab 上显式显示当前账本文件名。

## 路由改动后的必做动作

`deck_server.py` 有单实例守卫（探测 `/api/build_mode`）。**改了它必须重启 8787**，
否则旧进程内存里是旧路由，新端点会 404：

```bash
netstat -ano | findstr :8787          # 找到 PID
taskkill /PID <pid> /F                # 全杀
.venv\Scripts\python.exe deck\deck_server.py --port 8787
python data/health_scan.py            # 页面/API 应全绿（本次新增项均通过）
```

## 配置

所有阈值在 `config/execution.yaml`（模板见 `execution.yaml.example`），代码只读取分发——
遵守 `AGENTS.md` 架构铁律。缺文件/缺字段一律走内置缺省，不崩溃。

⚠️ **`enabled` 默认 `false`**：未显式开启前任何下单都不会发生。

## 尚未完成（明确的边界）

- **未接真实券商**：`TDX` / `QMT` 适配器待写（需券商端权限：通达信 TQ 的 `tqcenter` 插件，或券商 MiniQMT）。
  执行层内核与券商无关，接入时只需新增一个 `BrokerAdapter` 实现。
- **模拟盘不支持 T+1 全语义**：`PaperAccount` 无分笔买入日期，
  本层用 `exec_orders` 当日成交记录近似判定可卖量（`paper.enforce_t1`，默认开）。
- **`logic_fail_rules` 未自动判定**：需财务 / 资金流 / 形态 / 量能数据，目前只做登记与展示。
- **突破点不做推断**：`pivot_price` 必须由入场决策提供。
  从行情反推"突破点"是另一种语义，会静默改变止损位置，故本层拒绝推断。
- **无 UI**：本包只提供 Python 接口与 SQLite 状态，尚未接 `ui_v2` 与 HTTP API。
