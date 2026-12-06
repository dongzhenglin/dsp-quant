# quant-dashboard（单文件量化面板）移植（R792 · 2026-12-06）

仓库：https://github.com/wubangxiong/quant-dashboard （纯前端、单文件 index.html、零依赖）

## 一、原版是什么

- 单个 `index.html`（94KB）：深色面板网格 —— 行情/K线、信号引擎、AI 策略生成（DeepSeek API）、终端日志、日K+回测叠加
- 数据：优先本地 `/api/stock/<symbol>`，否则腾讯 ifzq 前复权日线，再否则**模拟数据**（明确标注）
- AI：浏览器本地存 DeepSeek Key，调用 `api.deepseek.com` 生成策略（entryRules/exitRules/回测模拟）
- 回测：胜率/赔率/止损/目标 → 生成进出场信号 → 统计 totalReturn/winRate/maxDrawdown/profitFactor

## 二、DSH 移植：`tools/dashboard.py`（自包含离线仪表盘）

| 原版面板 | DSH 面板 | 数据来源 |
| --- | --- | --- |
| 行情/K线 | HS300 收盘+涨跌、涨跌家数、**强势板块 Top10**（5日/20日/排名） | vipdoc + snapshot + board_perf |
| 信号引擎 | **TSP 8 策略**命中数+样例；监控规则命中 | tsp_engine / monitor_rules |
| 策略池 | **多源精选** Top10（源数/得分/获利比例/L2b） | select_unified（26 源） |
| 回测叠层 | **TSP 策略回测表**（PF/胜率/累计/回撤） | tsp_engine.backtest |
| 净值曲线 | **纸面净值 SVG**（内联，无 CDN） | paper_track |
| AI 分析 | 研究简报文本（本地规则生成，非 AI） | research_brief |
| 终端日志 | **源归因表**（5日超额/胜率/期数） | ledger_ops.ranking / pipeline |

技术取舍：**不引外部 CDN**（原版用 Tailwind+ECharts+Google Fonts），改为内联 CSS + 原生 SVG——断网也能开。

## 三、实测（2026-12-06 16:43）

- 输出：`logs/dashboard.html`，7,865 字节、7 个面板
- 头部：HS300 **4005.79 −1.33%**；涨/跌 **460 / 5096**（5,582 只）
- 强势板块 Top3：软件开发 +6.80%、计算机设备 +6.66%、白酒Ⅱ +6.40%
- TSP：均线金叉 9、回踩 MA20 57；监控 MACD 多头 176、均线多头 60
- 精选：青农商行(7源)、厦门银行(6)、张家港行(6)…
- 回测：均线金叉 53 期 PF 1.79 / 胜率 34.6% / 累计 +68.5% / 回撤 −29.3%；回踩 MA20 59 期 PF 1.78
- 源归因：mf_quality +0.184% … multifactor −0.328%
- 全量生成 135 秒；`--quick` 13 秒（跳过简报/精选）

## 四、接入工作流

- 新增任务 `LWQuant-Dashboard`（15:30，生成 `logs/dashboard.html`，启动器已生成、需管理员注册）
- UI 命令组 `dashboard:`（全量 / --quick）
- 交付方式：`present` 或直接浏览器打开 `logs/dashboard.html`（单文件、离线）

## 五、验证

| 守卫 | 结果 |
| --- | --- |
| `test_dashboard.py` | 3/3（生成/面板齐全/结构） |

## 六、边界（如实说明）

1. **没有移植 AI 在线生成**：原版让浏览器调 DeepSeek API 生成策略；DSH 已有 `tools/strategy_builder.py`（prompt→JSON→校验→回测），不需要在 HTML 里再放一个 API Key 输入框
2. **不采用模拟数据降级**：原版在无 API 时用随机模拟 K 线；DSH 坚持真实数据，缺数据就明确显示「暂无」
3. **回测是信号级**：TSP 表里的累计收益是「信号日等权」结果，不是组合净值，不能当收益承诺
4. **面板是快照**：每次生成时抓取一次数据；要做实时刷新需要后端推送（DSH 用 15:10/15:20 定时替代）
