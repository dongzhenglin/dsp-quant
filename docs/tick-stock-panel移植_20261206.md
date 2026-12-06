# tick-stock-panel（TSP）功能移植（R790 · 2026-12-06）

仓库：https://github.com/shy3130/tick-stock-panel （8,734 stars，Python+React，MIT）

## 一、需求逐项对照

| 用户要求 | TSP 原实现 | DSH 移植结果 |
| --- | --- | --- |
| 页面 | React + FastAPI 多页面 | ⚠️ 不移植（DSH 已有 Web GUI + 研究简报 + 推送；重复建设成本高） |
| **自建策略** | `strategy/seeds/*.py` 策略模板 + META | ✅ `data/tsp_engine.py` 移植 8 个模板（MACD金叉/均线金叉/多头排列/60日新高/回踩MA20/超跌反转/平台突破/涨停动量） |
| **监控** | `strategy/monitor_rules.py` 表达式规则 | ✅ `data/monitor_rules.py`：AST 白名单表达式 + 6 条默认规则 + 增删改 |
| **回测** | 矩阵化回测引擎 | ✅ TSP 矩阵回测（信号日等权、T+1 开盘买、持有到出场/20日、扣费） |
| **量化工作台引擎** | 矩阵特征/信号计算 | ✅ numpy 特征矩阵（ma/ema/macd/rsi/vol_ratio/new_high/limit_up/ma_align） |
| **LLM 驱使策略定制** | `strategy/prompts/*` + ai_generator | ✅ `tools/strategy_builder.py`：prompt 模板 → JSON spec → AST 校验 → YAML 落盘 → 回测 |
| 个股分析 | stock_analyzer.py | ⚠️ DSH 已有（research_brief + 因子 + 筹码 + 财务） |
| 复盘 | market_recap/复盘接口 | ⚠️ DSH 已有（板块复盘 + 研究简报） |
| 第三方数据源接入 | ext_data.py（73KB） | ⚠️ DSH 已有 `datafeed` 六端自动切源 |
| 插件化扩展 | ext_pages + 插件市场 | ⚠️ DSH 本身是插件体系（dsh-tdx 等），未搬 TSP 页面插件 |

## 二、核心移植内容

### 2.1 矩阵策略引擎（`data/tsp_engine.py`）

| 策略 | 逻辑 | 当前命中（前 300 只） |
| --- | --- | --- |
| 均线金叉 | MA5 上穿 MA20 | 9 |
| 回踩 MA20 | MA20>MA60 且价格贴 MA20 反弹 | 57 |
| 多头排列/60日新高/平台突破/涨停动量/超跌反转/MACD金叉 | 对应经典模板 | 0（当前市况无符合标的） |

### 2.2 监控规则引擎（`data/monitor_rules.py`）

- 规则 = `{id, expr, note}`，表达式走 **AST 白名单**（禁属性访问/调用/导入），只允许 abs/min/max/round
- 默认 6 条：放量大涨、60日新高放量、超跌反弹、MACD 多头、均线多头、涨停
- 实测（前 300 只）：MACD 多头 **176 只**、均线多头 **60 只**，其余 0

### 2.3 LLM 策略定制（`tools/strategy_builder.py`）

- `--prompt` 输出给 LLM 的规格说明（schema + 可用变量 + 允许/禁止 + 示例）
- `--spec` / `--spec-file` 接收 LLM 产出 JSON → AST 校验 → 写 `config/strategies_dsl.yaml`
- `--backtest <id>` 用同一表达式引擎回测（逐日求值）
- 实测：vol_breakout（放量突破）保存成功、列表可读、回测可执行

## 三、集成

- `select_unified` 新增 2 个 TSP 源：**TSP:均线金叉**（14 只，权重 0.5）、**TSP:回踩MA20**（62 只，权重 0.5）
- 源总数 24 → **26**；统一层耗时 20 秒
- 精选 Top 未被打乱（青农商行 7 源等），新源是补充确认

## 四、验证

| 守卫 | 结果 |
| --- | --- |
| `test_tsp_engine.py` | 3/3（策略库/扫描/回测） |
| `test_monitor_rules.py` | 2/2（白名单拦截/求值） |
| `test_strategy_builder.py` | 2/2（提示词/校验） |
| `select_unified` | 26 源 / 20 精选 / 20 秒 |

## 五、边界（如实说明）

1. **页面/插件市场未移植**：TSP 是完整的 React 前端 + 插件市场，DSH 已有 GUI；搬页面等于重写一个前端，投入远超收益
2. **回测口径更轻**：TSP 原版有完整的风控/仓位/滑点模型；本移植只做「信号→等权持有→扣费」的轻量验证
3. **表达式引擎逐日求值较慢**：用户 DSL 回测 120 只约 69 秒（向量化可优化，但收益有限）
4. **ext_data 未移植**：DSH 的 datafeed 已覆盖六端自动切源，再叠一层会重复
