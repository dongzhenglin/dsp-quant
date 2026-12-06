# DSHQuant 工作区规则（AGENTS.md）

> 本文件由 DeepSeek HARNESS 的 agent-instructions 自动加载，所有会话必须遵守。
> 优先级：本文 > 具体任务指令 > 个人偏好。

## 架构铁律：全部模块动态化

**所有模块必须是动态的：用 API 接入通讯、动态数据驱动渲染，禁止把数据/列表/配置写死在代码里。**

具体约束：

1. **前端页面**：一律通过 `LW.api.get('/api/...')` 拉取数据渲染；禁止在 HTML/JS 里硬编码业务数据（股票列表、策略列表、候选池、评分、状态）。
2. **后端模块**：任何"会变的东西"（策略注册表、ETF 候选池、牛散 persona 元数据、菜单项、阈值、资产清单）必须放在**配置文件**（`config/*.yaml`）或**数据文件/数据库**中，代码只做读取与分发；提供对应 API 供前端消费。
3. **配置模板**：新增配置一律同时提供 `.example` 模板（开源包要求）；缺省值合理兜底，缺失不崩溃。
4. **通讯方式**：页面 ↔ 后端 = HTTP API；后端模块间 = 直接函数调用或服务接口；禁止前端直连数据库。
5. **例外**：性能缓存（如回测价格面板缓存）可用内存缓存；纯展示样式（CSS 颜色、动画）可写死。
6. **新增模块**：落地前先确认数据从哪来（API/配置/文件），先建数据通道再建 UI。

## 索引硬规则（新增资产/结论/边界必须登记，**强制**）

**为什么有这条**：本轮审计发现多个"代码里有、账上没有"和"文档写的数字已过期"的情况
（例：`trading_calendar` 实际 **13,070 行** / 19901219~20260930（★2026-10-04 实测；**15,666 行是
2026-10-03 18:57 去重前**的旧值，去重备份表 `trading_calendar_bak_dedup_20261003_185748` 里还留着那 15,666 行），
账上曾写 2,596 行 / 20160104 起；
三张按日快照表 `sector.db::sector_member_snapshot`(237,684) `index_weight_snapshot`(8,400)
`instrument.db::instrument_snapshot`(16,701) 已落库但账上无登记；★这三个数字是 2026-10-05 实测的**累积总量**（asof 2026-10-03~10-05 三天），按日累积 ⇒ 引用必须带 asof，勿当单日量）。
账本过期 = 下一个人（或下一个我）会照着错数字做判断，代价远高于登记成本。

**三条强制动作（做完才能算"完成"）**：

1. **新增/扩展数据资产** → 必须登记进 `D:\DEEPSEEK\数据源软件\config\dshquant_map.yaml`
   对应域的 `assets` / `writers`，并在该域 `notes` 写清：**行数、日期范围、口径、不可回补的边界**。
   源适配器另登 `config\sources.yaml`（含 `license` 说明）。**只加代码不登记 = 未完成。**
2. **新增/变更知识文档或边界** → 必须出现在 `docs/` 下的对应文档，并从本文件或
   `docs\改造完成记录_YYYYMMDD.md` 的索引表里能被找到（**禁止孤儿文档**）。
   ★**完整文档清单见 [`docs/README.md`](docs/README.md)**（每份 `docs/*.md` 都必须出现在那张表里，由 `validation/test_docs_index.py` 强制）。
   ★**三份总表**：[`scripts/README.md`](scripts/README.md) ｜ [`config/README.md`](config/README.md) ｜ [`validation/README.md`](validation/README.md)（脚本 / 配置 / 守卫的总览，由对应守卫校验新鲜度）。
   ★**「数据边界」的逐条明细在 [`docs/数据边界全量明细.md`](docs/数据边界全量明细.md)**（原 AGENTS.md 本段，2026-10-04 因载入预算迁出）⇒ 新增边界写进那里，并在其 §0 目录加一行；**不要再往 AGENTS.md 追加明细**（会把文件顶回超过 65,536 字节的截断状态）。
3. **每次改动收尾** → 在当次记录里给出：**改动文件路径 + 可复跑验证命令 + 实测输出数字**。
   只写结论不写复算命令的，视为未验证。

★**2026-12-06 能力包（Vibe-Trading 移植）**：[`docs/移植Vibe-Trading量化能力_20261206.md`](docs/移植Vibe-Trading量化能力_20261206.md)（新包 `quantlab/`：**478 alpha + 严格 IC 基准（随机对照/OOS 门）**、回测深度体检（回撤区间/风险贡献/自助法·滚动·蒙卡/DSR）、19 个数学原语、策略衰减闭环；`python -m quantlab status`；deck `/api/quantlab/*` 11 个只读端点；守卫 6 套 **53/0** + selftest **75/0**；**不改**既有引擎与决策链）。★**最近一次改造记录**：[`docs/改造完成记录_20261204.md`](docs/改造完成记录_20261204.md)（★R738（12-04）：**分钟回填「已输出 0 行」修复** —— 52GB `minute.db` 全历史 `DISTINCT` 150s（首行日志前）+ 源侧探测 90s + 候选日漏 `lt` + `universe()` 绑定参数 bug ⇒ 7 分钟 0 行后 `rows=0`；改主键探针+6h 缓存（0.07s）、首行日志前移、`candidate_days` 并入 lt、修 universe 回退；实跑 12-04 1m/5m 各 5,575 只、written=10,728；守卫 `test_minute_backfill_progress` 10/0，套件 163→164）；★R737（12-02）：**1996-2005 除权事件表重建** —— 5,830 条（送转/配股/分红 + 公式 k）入库 `exrights_events`；评审发现 **2002 年前 none 为稀疏序列**（相邻行推 k 会造 162 万假事件），改走分红公式；verified 仅 15%，8 行 qfq 差异仍登记（不臆造）；`test_qfq_early` 7/0，套件 163（本组 7/0））；★R736（12-02）：DailyPipeline rc=1 修复（择时红绿灯重建 29.4s）；★R735（12-02）：**qfq 2000-2001 遗留单独评审** —— 33 行 = 25 行无定义 pct（已清空）+ 8 行登记（真实除权/无 raw 对照，不臆造）；`adjustment_factors.db` 58,209 行确认为**独立契约库（设计如此）**并补读路径守卫；`test_qfq_early` 6/0，套件 161→162）；★R734（12-02）：**数据审计 97.1 → 100.0** —— 业主「数据审计 97.1%，请核实修复优化」；唯一 WARN C4（55 行涨跌幅超限）逐行定性 = preclose 脏值 40 / qfq 佐证除权 11 / hfq 佐证 3 / 真实事件 1；新增 `data/fix_preclose_c4.py` 实改 **54 行** + 登记 000564 + qfq 重锚 **5 只**；复验 **100.0（17/17 PASS）**；守卫 `test_audit_c4` 7/0，套件 160→161）；★R733（12-01 晚）：**东财掘金终端 GM3 接入** —— 业主「普查+接成备用源」；终端本地服务 127.0.0.1:7001~7004 + `gm` 3.0.193（215 函数），普查 42 项 = **20 可用 / 15 无权限 / 7 字段待核**；行情 300 只 2.2s（全市场≈15s）、与 bars.db 抽查 38/38 零偏差；`gm` 依赖 protobuf<4 ⇒ **侧车 venv**；新增 `data/gm_source.py` + `gm_worker.py`，接日线第四级兜底 + `backfill --from gm`；**日线=备用、历史缺口=优先备用、代码表/指数成分=主源候选**；守卫 `test_gm_source` 15/0，套件 160，边界第 90 条）；★R732（12-01 晚）：**「只走 IPv4」全局修复** —— 承接 R731，新增 `data/net_ipv4.py`，`data/__init__` 导入即安装（`DSQ_FORCE_IPV4=0` 可关），`eastmoney_source` 复用；5 个不 import `data.*` 的东财脚本补 bootstrap；实测同一 kline 请求：默认 **200** / 关掉 **RemoteDisconnected**；`clist/ulist` 仍有独立长冷却（best-effort）；守卫 `test_net_ipv4` 14/0，套件 159）；★R731（12-01 晚）：**东方财富免费端点接入** —— 业主「作为备用源，速度齐全可升主源」；关键发现：所谓「东财 IP 风控」实为 **IPv6 黑洞**，强制 IPv4 后 kline 0.15~0.3s/只、500 只批量 0.08s、报表 0.28s/页全部正常；新增 `data/eastmoney_source.py`，接日线第三级兜底 + `backfill_none_bars --from eastmoney`；**日线=备用源、datacenter 报表=主源候选、当日全市场批量接口不升主源**；守卫 `test_eastmoney_source` 17/0，边界第 89 条）；★R730（12-01 晚）：**bars_incr → bars.db 合并** —— 业主「请补全数据」；复核发现 R729 记的「none 22 日缺口」实为**双库绕行**（122,161 行一直在 `bars_incr.db`），新增 `data/consolidate_bars_incr.py` 合并 **124,519 行 / 58s**，主库总行 45,645,036 → **45,769,555**、窗口 5,565~5,570 行/日、`bars_incr.db` 归档为 `.bak-20261201`（回退点）；守卫 `test_bars_incr_consolidated` 8/0，套件 157；R729 的 25 天/13.8 万行记录已就地更正为 22 天/12.2 万行）；★R729（12-01）：**TdxQuant 接入** —— 新增 `data/tdxquant_source.py`（通达信官方 tqcenter **客户端模式**，免 token/免公网）+ 三处下载器备用源（`incremental_daily_astock` 腾讯漏票兜底 / `update_tdx_postclose` eltdx 漏票兜底 / `fetch_stock_basic` 名称兜底）；实测全市场日线 15s vs 腾讯 3.9s ⇒ **日线只做备用**，板块/基础信息/涨跌停价可作主源候选；守卫 `validation/test_tdxquant_source.py`；边界第 88 条。详见 [`docs/tdxquant接入_20261201.md`](docs/tdxquant接入_20261201.md)）；★R728（12-01）：**任务链式触发**（`chain.after` ⇒ 上一任务收尾即 `schtasks /Run` 拉起下游；本机 `LWQuant-Moneyflow ← LWQuant-AstockSync`，17:25 保留兜底；实测空转 28.5 分钟 → 0；守卫 `test_task_chain` 46/0）
★**上一批（11-30）**：[`docs/改造完成记录_20261130.md`](docs/改造完成记录_20261130.md)（★R727（11-30）：**大盘页 880003 一键更新**（通达信 7709：盘中实时/收盘最终；`POST /api/live/avg_price_refresh` + `data/update_tdx_avg_price.py`，失败回退终端 .day；按钮/幂等/19 项守卫）；★R727（11-30）：**通达信更新目录 + 数据/任务/控制三处入口**（`/api/live/tdx_catalog`、`/api/live/tdx_update` + `deck/tdx_update.py`；快：880003/gbbq/涨跌停池；慢：分钟/分红；不可用项如实置灰）；★R727（12-01）：**盘后补数据**（`data/update_tdx_postclose.py`：全市场日线 5,567 只/13s、指数 15 条、板块 427 个、gpcw 自动下载 20260930、北向 F10 季频；只写最近已收盘日，挡当日占位 bar；★R727.3 进度条 + 只补缺口/坏行 + 启动查日链/数据源软件活锁 + busy_timeout 300s；★R727.4 大盘页 880003 每 60 秒自动刷新，手动「更新 880003」保留；★R727.5 计划任务 36/36 统一 MultipleInstances=IgnoreNew（DevDriver 的 Queue 已修，install/apply-settings 强制）；★R727.6 十大流通股东 Q3 全市场补齐（784→5,650 只 / 98.8%，sync_holders 自动补期）；★R727.7 880003 停在 11-30 修复（交易日历滞后 + 收盘模式剪掉 12-01；两处 `_last_closed` 15:05 后取今天）；★R727.8 决策页股票可点开日K线 + 一键加入通达信自选股（zxg.blk 备份/去重）；★R727.9 全站股票名/代码自动可点（sidebar 注入 stock_link + `/api/stock_names` 唯一名称匹配））；★R723（11-30）：**管道红叉 timing** —— `timing_system` 只在交易日产出，周五写完 + 周末跳过 ⇒ 周一墙钟 58h 而数据日=最新交易日（假红）；`pipeline_health` 改「数据日 vs 最新交易日」+96h 上限口径，并避开 `DailyCache.latest_trade_date()` 返回 11-06 的偏差 ⇒ 4 项全绿。★R722（11-30）：**审计 3 WARN**（91.2→97.1）—— A4 次新股 / C1 停牌填充 bar / C4 扁平 21% 判所有板块（5,176 行里 5,044 是北交所）⇒ 板块限价+只算 adjust=none（5,176→52）；新增 `fix_preclose_outliers.py` 修 12,180 行 preclose 脏值；守卫 `test_audit_false_alarm_fixes` **9/0**，套件 **144→145**。★R721：**任务日志 4 类红项**（fetch_quality `_f` 遮蔽 / moneyflow 整表重写 / `_bars_col` 全表扫 / 技能包路径）。★R720：**因子池两族接线**（208 个因子无 ICIR）。★R719：**run_update 红项**（2.88GB 陈旧 WAL）。★R718：**因子池两族接线**（rs_ 20 / fx_ 188 漏分发 ⇒ 208 个因子无 ICIR）。★R719：**run_update 整轮红项**（moneyflow 2.88GB 陈旧 WAL + 三处超时预算）。★R718（11-29 晚）：**指数估值任务卡死 28 分钟 + 404 误报为失败** —— 根因 `ak.stock_zh_index_value_csindex()` 内部 `pd.read_excel(url)` **无 timeout**，第 3 只指数上永久阻塞（子进程 CPU=0/零 socket）；改为自建 urllib（12s 超时）+ 4 路并发 + 240s 预算 + 404 单独分类与 30 天缓存 + 日期归一，**28 分钟卡死 → 10~15 秒跑完、零失败**，顺带清掉写坏的 **760 行 8 位日期**（`20261127` 与 `2026-11-27` 混表）；新增 `validation/test_index_valuation_csi.py` **15/0**，套件 140→**141**。★R716（11-29）：**门户「API 接口状态」慢端点优化** —— 耗时主体不是业务计算，而是四类重复劳动（一次 `collect()` 60 次 schtasks 子进程 / 18.7M 行全表扫 / 7,331 文件的全目录 glob / 无索引 `MAX(date)`）；`system_live.collect` **11,542→11ms**、`live_funnel` **3,694→143ms**、`live_holdings` **2,131→71ms**（热）、`latest_trade_date` **16,557→274ms**，47 端点自探测 sum 65,062→19,652ms；改法=一次查询+数据版本缓存+目录索引（等价性边界写进代码：复杂 pattern 一律回退原生 glob）；新增 `validation/test_live_api_perf.py` **20/0**，套件 139→**140**；**未做** backtest_archive/avg_price_changes，且未降探测并发、未加响应壳缓存。★R715：门户「五福轮动」涨红跌绿 —— 涨幅列跟 ret20、动量条跟 mom_ann（原实现涨染绿且颜色取动量符号 ⇒ 9 只动量全负时 +1.8% 也红），并清掉 monitor/pitchtrack 同类反色，守卫 test_portal_links D6 **97/0**；★R708：Qbot P1 模型闭环 —— 模型策略/批量推理/PIT 导出；★R707：abu 三件 —— ATR 止损/ATR 仓位/网格搜索；★R706：Qbot 模型层 —— PIT 数据集/注册表/走查训练；★R705：vnpy 订单层六件；★R712：QuantMind 研究议程/经验记忆/反馈规划/大脑状态；★R713：模型闭环/每日推理/ATR 默认/RL+Alpha158 收口；★R714：散户情绪 R3 —— 中小盘换池 + 中小单资金流/两融两通道（小盘 900：1 条 🟡；大盘 300：0/19），新增数据边界 83/84；★R724：Vibe-Research P1 三件 —— 每日复盘/事件回看/来源冲突；套件 **148→150**；★R725：数据日滞后修复（未收盘写日线清理 4,832 行 + 并发管道 + 健康豁免收窄）；★R726：研究生产 adapter + P2（研报导入/自然语言规则）；套件 **151→154**。详见记录正文）
★更早（11-27）：[`docs/改造完成记录_20261127.md`](docs/改造完成记录_20261127.md)（★R709（11-29）：**触发对端云端下载 + 扫遍 D 盘 25 个隔离区/迁移 cache 比对** —— 启动华为客户端(MemoSpace pid 8996)并 `attrib +P` 钉住后，Copy/robocopy 仍报 `cloud operation unsuccessful`（云端对象失效）⇒ 主 cache 17 个库永久取不回；25 个隔离区/迁移副本逐表比对（行数/水位/日期三层）**无其它可迁数据**；唯一差额 = `unified.db` 的 `market_daily`/`timing_series`/`factor_health_snap` 缺 **2026-11-09 / 11-11**，已从隔离区 `unified-(3).db` 迁回 **1,204 行**（INSERT OR IGNORE，幂等复跑 0 插入）。★R708（11-29）：**打通同网对端 192.168.31.55 并全量比对** —— SMB 凭据失效改用既有 SSH；对端 `D:\华为家庭存储\DEEPSEEK\DSHQuant\data\cache`（54 库/60GB）与本机比对 ⇒ **本机是可读部分的超集**（0 缺表/0 行数落后/0 水位落后），17 个库是华为云「仅在线」占位符且唤起全部失败 ⇒ **无可迁移缺口**；新增 `tools/pull_from_peer.py`（只补不覆盖/按缺口区间/WAL 快照/沙箱 PASS）。★R707（11-28）：补掉 3 张集中空洞（futures positions +2,287 / pool_rows +3,324 / hot_rank 历史 +630），缺口清单进数据湖概览（`gap_audit.yaml` + 3 条路由 + 一键刷新/按表补下载 + 守卫 10/0）。★R706（11-28）：全库缺口体检器 `tools/audit_gaps.py`（56 库/177 表/94s，11 张有缺日）。★R705（11-28）：通达信终端接成备用源（eltdx 0.07s/只，补 69,393 行 amount；本地分钟 27 天可兜底）。★R704（11-28）：**备用源接成实测通道** —— 测速表（数据源软件腾讯 0.65s/只、整链 3s、东财 kline 3.0 只/s、中证官方 63 只 41.3s、乐咕月频不可按日补）；中证官方升为**主备双写**（`--with-csi` 接入 19:45 任务 + 新表 `index_valuation_csi`，760 行/38 只），并用它**真补回主表 2 天**（11-05/11-11，76 行）⇒ 缺口 171→169；顺带把 `backfill_amount.find_gaps` 全表扫描改成索引探测（>20min → 44.8s）。★R703（11-28）：覆盖热力图 171 个红格查清**不可回补**（danjuan 只给当日快照；归档重放 0 行、10-19 的归档 as_of 实为 10-16、11-05/11-11 未采到）⇒ 新增 `heat_mode: snapshot_by_date`，缺失日画「快照灰」+ note 说明，不再报红缺口（矩阵 缺口 171→0、error/stale=0）；顺带修 `test_lake_overview_config` B12 既有红（.example 的 dividend refill 参数漂移，16/1200 对齐）⇒ 50/0；★R700：QuantDinger 六件落地 —— 费后移动止盈/策略沙箱/Agent 网关/策略清单+就绪/OpenAPI/订单对账，套件 113→119；★R696：awesome-quant 五件 —— PBO/CSCV、quantstats tearsheet、权重优化、指标扩展、泄漏审计；★R695：finance_ext Q3 补全与坏列复核。；★R702：amihud_rank 全空补齐 + FactorLifecycle 卡死。详见记录正文）
（**2026-11-21 R371**：业主「控制—Deepharness 与本系统统一内核、随本系统更新同步，技能/能力互通」⇒
:3080 从随包 0.2.0-rc.2 切换到桌面版 `app.asar` 的 0.2.2-rc.5（新增 `scripts/harness_kernel.py`
只读 asar 头解析桌面版版本 + `DeepSeek Harness.exe`/`ELECTRON_RUN_AS_NODE=1` 启动同一 CLI；
`ensure_harness` 按 asar mtime/运行模式自动重启同步）；桥接插件迁移 0.2.2（`agents.roots()`→
`agents.list()+subagents.rootOf`、`startContinuable(persona)`→`startActivation+preset-niu-persona`、
`listDescendants`、异步 zstd 修复 :3080 卡死、root 会话按需恢复）；13 个量化/研究技能移植到
`~/.dsh/skills`；内核升级自动共享 office/schedule/plugin-market/goal/workflow/dsh-doc；
守卫 `validation/test_harness_kernel.py` **12/0**；GUI **78/78** 客户端插件包全 200。详见该页。）
★同日追加 **R391**（qfq 基准错位修复，业主「按建议顺序 先B→再A→长期C + 加守卫」）：`data/price_basis.py`（收益链重建，`basis="preclose"` 只读派生）+ `data/reanchor_qfq_events.py`（按除权事件重锚存量，`round=20261121T182338` **249 只/249 事件/41.5s**，台账可 1/k 回退、k≈1 幂等）；守卫 `test_qfq_basis_consistency` **9/0**：2020+ 除权日收益一致率 **99.46% → 100.00%**（26,551 笔 0 错位）、水平不变量 **249 → 0**；**回测/因子数字会变（是修复）**。详见 [`docs/qfq基准错位修复_20261121.md`](docs/qfq基准错位修复_20261121.md)。
★同日追加 **R392**（数据工程三条，业主「请执行建议的 3 条」）：① `data/import_contract.py` 七类结果契约 + SQLite 反连接幂等比对（`IS NOT` null-safe，重导一遍=0 写入）接 `incremental_daily_astock`（`--skip-identical`）/`minute_backfill_astock`；② `data/db_health.py` 写库失败三分法（锁→退避 / 坏库→**1 次即止**+`quick_check`+sidecar 备份 / env→不碰文件），`sync_astock_data.write_retry` 已委托；③ `data/minute_contract.py` 分钟完整日契约（240/241、48/49、合法短日量互证、13:00 旧标注）+ 分片断点续传/失败清单/`--retry-failed`。守卫 `test_import_contract` **9/0** / `test_db_health` **12/0** / `test_minute_contract` **15/0**。详见 [`docs/导入契约与坏库三分法_20261121.md`](docs/导入契约与坏库三分法_20261121.md)。
★同日追加 **R393**（业主「请执行建议的完整三条」）：① 新增 `data/adjustment_factors.py`（C 方案契约：`adjustment_factors` 表 PK 带 code、DO NOTHING/force、批次 checksum、`derive_qfq` 任意基准含 PIT）并灌入 **36,347 个因子 / 4,968 只 / 2016-01-25~2026-11-20**（来源=除权公式+不复权前收；对 R391 台账 249 真值复现 **246/249**）；`reanchor_qfq_events` 同批事件同步写因子表；② `minute_contract.normalize_legacy_1300` 把 `13:00` 旧标注按「可判定才改（≤2 条且目标时刻不存在）」归一为 13:01/13:05，接入 `canonicalize`；③ 守卫 `test_adjustment_factors` **8/0**（含 raw×因子 vs 库内 qfq 中位 2.31e-4）、`test_minute_contract` **17/0**、套件登记 88 条。详见 [`docs/C方案复权因子表与13点归一_20261121.md`](docs/C方案复权因子表与13点归一_20261121.md)。
★同日追加 **R396/R397**（业主「能否使用数据源软件补全所缺数据」+「继续自主推进」）：① 用数据源软件的 `eltdx`（通达信 7709，`bars.get(adjust='none', all_pages=True)`）补 2016 前不复权 OHLC：**2,873 只 / 6,187,860 行 / 560s**，`none` 行 10.85M→**17.07M**，2016 前 OHLC 代码 13→**2,557**，缺口代码 2,873→**329**；因子表 **58,121 / 5,375 只**（2016 前 **21,253/2,711**；事件覆盖 1990~2005 **84.8%**、2006~2015 **99.6%**）；② 数据边界**第 81 条**登记「价格口径唯一真源 `data.price_basis`（默认 factors）+ 收益类必须 close/preclose」；③ 新增 `data/fee_schedule.py`：交易成本按**成交日×市场**分段（印花税 2023-08-28 前 0.1%/后 0.05%、过户费三时段），`backtest.cost_model=by_date`，接 `bt_engine`（direction/classified）与 `bt_runner`，守卫 `test_fee_schedule` **7/0**。详见 [`docs/C方案复权因子表与13点归一_20261121.md`](docs/C方案复权因子表与13点归一_20261121.md) 与 [`docs/改造完成记录_20261124.md`](docs/改造完成记录_20261124.md)。
★同日追加 **R398/R399**（01:2x 自主推进）：① `sync_moneyflow` 写入幂等（`_mf_diff` 逐字段比对，只写差异；实测第一遍 written=750、第二遍 written=0/identical=750），守卫 `test_moneyflow_idempotent` **6/0**；② 日历守卫周日假红修复：B2 改为「官方交易日必齐 + 休市日仅在表上界内要求 0 行」（表上界只能到最后一个真实成交日），`test_trade_calendar_sync` **11/0**。
★上一批：[`docs/改造完成记录_20261118.md`](docs/改造完成记录_20261118.md)
（**2026-11-18**：业主「DSHQuant 程序运行过程中，电脑不息屏，确保程序一直在运行」⇒ 本机电源计划实测
`STANDBYIDLE` 交流 **300 s** / 电池 **180 s**、`VIDEOIDLE` **600 s** ⇒ **5 分钟不操作就睡**（已两次造成
任务被 `0x40010004` 收回、`LWQuant-DailyPipeline` `267011` 从未启动）⇒ 新增 `tools/keep_awake.py`：
**独立线程**持 `SetThreadExecutionState(ES_CONTINUOUS|ES_SYSTEM_REQUIRED|ES_DISPLAY_REQUIRED)`，
**只在本仓进程在跑时**持有、程序关掉即交还电源计划（**不改系统电源设置**、进程死请求自动消失、零残留）；
`scripts/pipeline_watcher.py` 启动 + 每 120 s 看护、`deck/ensure_deck.py`（`LWQuant-DeckGuard` 每 30 min）
兜底拉起；CLI `watch`/`status`/`probe`/`test`；守卫 `validation/test_keep_awake.py` **21/0**（含 3 条反证：
★`SetThreadExecutionState` 返回**有符号**位掩码 `-2147483648` ⇒ 判据只能 `rc != 0`、路径判据的兄弟前缀、
`probe` 不把自己算成 DSHQuant）。★边界：**合盖仍会睡**（挡的是空闲计时，挡不了合盖/电源键；改合盖动作
需管理员、本轮授权之外）；`powercfg /requests` 非管理员 **rc=1 无输出**，守卫不伪造该证据。
★同轮顺手修两条**假红**（都不是本轮接线引入）：`test_stale_abs_root::C1` 抓到我测试文件里写死的旧根
（改为拼装，13/0）；`test_run_key_pointer::B2` 把 `schtasks /V` 的**整条命令行**当路径（取最后一个真实存在的
启动器 token，**8/0** 原 7/1）。实测：接线 9 套件全 rc=0；全量 stress **54/16**（16 条均既有红/数据态，
且包装器自身有「rc==0 却计 FAIL」计数缺陷，本轮只登记不改）。）
★同日追加 **R361**（业主「几秒内闪现在屏幕又闪退屏幕的任务，不在前端显示，直接在后台执行即可，
减少对其他工作的打扰。其他正常任务含 python 正常在屏幕中出现，并在对话框中显示每一步的执行情况」）：
实测根因 = 隐藏类计划任务动作是 `.cmd`，控制台在 Python 启动前创建，且本机 Windows Terminal 为默认终端时
`SW_HIDE` 对标签页无效 ⇒ 5 个 minute 任务（DeckGuard/BreakoutMon/PlanMonitor/ChangesMon/DailyRetry）
注册动作改 `pythonw.exe data/task_launch.py --task <名>`（GUI 子系统 ⇒ **第一毫秒就没有窗口**），
`schtasks /Run` 前后前台窗口/WT 标题**零变化**；可见任务（含 python 数据任务）保持 `.cmd` 弹窗不变。
步骤可见性 = live JSON 增**步骤时间线** + 新 `GET /api/live/task_detail` + 「任务」行「详情」弹窗 +
控制页「运行过程」上方「任务运行（后台）」条；守卫 `test_task_launch` **14/0**、`test_task_console_config` **111/0**；
回退点 `_tmp/task_xml_backup_r361_20261118/`（33 份 XML）。详见同页 §5。
★同日追加 **R362**（业主「数据源健康 … 1 项滞后：audit」）：`audit` 最新报告停在 **11-10**（8 天），
根因 = `dev_auto` 于 **11-07 15:37** 超时熔断后未复位（此后每 4h 只写「熔断中，本轮跳过」）⇒
`dev_auto.py --reset` + `risk/data_audit.py --quick`（健康度 **85.3/100**、FAIL 0、闸门放行）⇒
`stale_count` **1 → 0**；门户卡片逐项补 `label/producer/age_txt/stale_txt` + `dev_auto_state()`
熔断横幅（原因/熔断天数/`python dev_auto.py --reset`），脚注区分「日线」与「审计/巡检报告」节奏；
守卫 `test_data_health_card` **9/0**（含 ★运营闸门：熔断 >1 天报红）。详见同页 §6。
★同日追加 **R363**（业主「因子全量回测…暂无回测数据（factor_backtest 当前为空表）」）：
表其实是**缺失**；真因 = 发布器 `daily_*.csv` 无 `date` 列（数据日在文件名），
`build_factor_backtest_db.py` 72 个文件全跳过 ⇒ 从未建表。修 `_norm_date/_date_from_name/_date_of`
（行内 date 优先、文件名兜底）后真跑入库 **12 因子 / 13795 行 × 27 天 / T+1 样本 149932**；
页面空态按 `missing/hint` 分「缺表 / 0 行 / 有行无样本」，db_view hint 改为
「dev_auto 每 4h 的 8.685 子步」（原写"日链已内置"是假的）；守卫 `test_factor_backtest_chain` **7/0**。详见同页 §7。
★同日追加 **R364**（业主「部分弹窗任务弹出后，弹窗不显示任何内容」）：UIA 实测窗口里只有横幅 ——
`StockBasic` **196s** / `MinuteBackfill` 41s / `Moneyflow` 13s / `SwIndustry` 33s 子脚本**整轮零输出**，
而心跳是 60s；`task_run.py` 改为子进程启动即打「子进程已启动 pid=… · 每 10s 一行心跳」+ 心跳同步落日志，
`heartbeat_sec` **60→10**；`pipeline_watcher._run` 改走 `task_launch`（不再从无控制台 watcher 直起
python 造**空白控制台**）；守卫 `test_task_launch` **16/0**（+B3 静默脚本 / +E2 watcher）。详见同页 §8。
★同日追加 **R365**（业主「请修复优化该日志中存在的诸如跳过、未安装、未配置等问题」）：
日志里的 `跳过（未含 dashboard*.py）/ Tushare 市值增量: 无输出 / 估值源未配置 / mf 接口失败（未配置 token）`
多数是**可选源未接入**而非故障。修：`token_configured()` 统一判定（`TUSHARE_TOKEN` 可启用，占位符视为未配置）；
资金验证改**本地 `moneyflow.db` 优先**（实测 600519 主力净流入 2.20 亿）；估值本地近似（3426 只）不再打提示；
`fetcher_hist_mv` 无 token ⇒ rc=0 + 一行「未启用」；`_skip_missing` 完全静默（诊断只在 `dev_auto --status`
的「Tushare 精确源: 🟢/⚪」）；守卫 `test_optional_sources` **8/0**。详见同页 §9。
★同日追加 **R366**（业主「另有两条与本轮无关的既有守卫红：B8 / B14 请继续优化处理」）：
仓外注册表 `数据源软件/config/dshquant_map.yaml` 两处漂移清零 —— B8 移除未落地的
`data/minute/index`（本机无同花顺 history、无消费方，不伪造空目录）；B14 补登
`data/fetch_finance_em.py`（finance）与 `data/build_dividend_mootdx.py`（dividend）；
守卫 `test_source_registry_parity` **17/2 → 19/0**（B8 105 条全存在 / B14 未登记=无）。详见同页 §10。
★同日追加 **R367**（业主「加权结果…实战权重未生效（样本不足）…600 行里没有一行 live_eff>0」）：
两个独立缺陷 —— `evidence_weights.live_w=0`（建表默认值）+ `live_db_view` **不透传 `live_state`**
⇒ 页面把「配置关闭」误报成「样本不足」。实测 `factor_agg` 经 alias 归并已有 **3 个因子有样本**
（55/30/15，门槛 20）⇒ 把 `live_w` **0→0.4**（生产 DB + `build_market_kb` 默认值同步），
页面按 mode 三支并列出融合因子：`drawdown60 #227→#160(30%) / bp #280→#171(40%) / f_score #322→#197(40%)`；
守卫 `test_live_weights` **5/0**。前 30 仍由回测主导（不把 15~55 条样本权重调到 0.9+）。详见同页 §11。
★同日追加 **R368**（业主「该任务能否提前执行，尽量减少占用 17:30 下班的时间」）：
`LWQuant-AstockSync` 实测 31.6/35.7min（moneyflow 16min + holders 15min，valuation 仅 3~4min）
⇒ **长步骤提前到 16:20**（`pools,moneyflow,holders,survey`），**valuation 拆成
`LWQuant-AstockValuation 18:30`**（baostock 当日数据通常 17:30 后才稳；单列避免"每天跑在更新前"）；
AstockSync 只改触发器保历史、新任务提权注册；守卫 20/0 / 4/0 / 7/0 / 111/0。详见同页 §12。
★同日追加 **R369**（业主「Deck 守护失败 … 该任务能否提前执行」）：`ensure()` 在健康检查前**同步**跑
`ensure_harness.py`（:3080 守护，实测单步 60s）⇒ dev_auto 60s 必超时；且 `restart_harness_3080.ps1`
默认 node 指向另一用户（Administrator）⇒ 3080 停后起不来。修：dev_auto 走 `ensure_deck.py --no-side`
（+timeout 180）、`_ensure_harness` 改**异步**（Popen+5min 锁）、重启加 `DETACHED_PROCESS`、
重启脚本解析 `runtime\node\node.exe`；:3080 已恢复（pid 14012/200）。DevDriver **02:00→03:00**
（15:00 起、约 16:14 结束，避开 17:30；原 18:00 那轮 74min）；守卫 `test_ensure_deck_fast` **6/0**。
详见同页 §13。
★同日追加 **R370**（业主「所有定时任务…充分利用 Ultra 5 + 32G…多线程并行」）：硬件 **12C/14T + 31.5G**，
重任务 CPU 仅 33% ⇒ I/O 受限；新增 `data/resource_policy.py`（cpu=12/io=14/proc=7/OMP=12）由
`task_run.child_env()` 对**所有**任务自动下发；AstockSync `--parallel-io`（moneyflow/holders/survey
独立库子进程，各 1 req/s）实测 **51.7s vs 串行 75.0s（-31%，20 只）**，满量约 16min（-48%）；
MinuteBackfill `--workers 14`。**不**把 800 东财请求开 14 线程（IP 风控）、**不**自动并行有依赖的
DailyPipeline。守卫 `test_parallel_policy` **6/0**。详见同页 §14。
上一批：[`docs/改造完成记录_20261117.md`](docs/改造完成记录_20261117.md)
（**2026-11-16**：业主「数据决策链部分数据不是最新 + 运行时仍提示存在错误」⇒ 四个真根因：①**离线权威日历文件丢失**（`data/cache/calendar/official_sse_2026.csv` 整个目录被清空）⇒ `trade_calendar` 配了文件即「离线锁定」⇒ **每一天都判 unknown** ⇒ 日线增量 `[拒绝落库]`，决策链停在 11-06（修：新增 `data/refresh_official_calendar.py` 从深交所排定表重建 365 行/242 交易日+sha256 meta；`_known()` 区分「文件缺失」与「文件坏」——缺失时告警并回落到 `sector.db::trading_calendar_official`，仍不联网）；②**华为云盘把 `finance.db / avg_price.db / unified.db / migration_manifest.json` 等变成 dehydrated 占位** ⇒ `disk I/O error / Errno 22`，`StockBasic`/`Moneyflow`/`BreakoutMon` 全 rc=1（修：能用本地副本的替换（`avg_price(1).db`、`_tmp/backup_r354/finance.db`、`unified(1).db`）、`_common.load_manifest` 读失败按空台账继续、`ro_connect.cloud_placeholder()` 把「云盘占位」写进报错、`env_doctor` 增数据缓存体检）；③**云盘客户端第二次删 `.venv` 文件**（`RemoveFile` 日志；matplotlib 归零/numba 缺 777/816）⇒ 停客户端 + 「先删目录再装」修 21 个包（`pip --ignore-installed` 覆盖 `.pyd` 在云盘上 `[WinError 5]`）；④数据源软件 `hithink_api.py` 硬编码迁移前旧仓根 ⇒ `auction` 每轮失败（修：动态解析，重跑 2 域 **2/2 成功**）；另修「竞价信号假断链」（生产者只写 `auction_signal_sina_*`、链条目刻意排除它 ⇒ 全量跑时多写一份规范名）＋ 日链新增 `DSQ_SKIP_STEPS` 运维逃逸阀 ⇒ 决策链 **12/13 到 2026-11-16**、数据湖 hero **运行正常**（fresh=8 lag=10 error=0 unknown=0）、日历守卫 **8/3 → 16/0**、日线增量 **rc=0 / 5,560 行 / 抽样 0 不一致**。）
上一批：[`docs/改造完成记录_20261115.md`](docs/改造完成记录_20261115.md)
（**2026-11-15**：业主报障「数据决策链 `ImportError: cannot import name gettz`」⇒ 根因 = `.venv\Lib\site-packages` 被批量删 `.py`（`dateutil` 只剩空目录，51 个顶层包目录 0 个 `.py`，部分 RECORD 也被清空，时间戳 11-13 22:34 / 11-14 03:21）⇒ ① 按当前版本补回 **47 个包**（关键：`--ignore-installed` 而非 `--force-reinstall`，后者会卡 `Cannot uninstall bs4: no RECORD`）② `marketdb` editable 重挂真实仓根 ③ 新增 `tools/env_doctor.py`（体检/`--repair` 自愈/`logs/env_doctor_latest.json`）+ `诊断修复_运行环境.cmd` + `config/requirements.lock.txt`（136 条）④ `launcher.py::_env_preflight` 启动前子进程试导入、坏了自动修 ⑤ `data/task_run.py::_env_hint` 把「环境坏」与「任务失败」分开说 ⇒ 实测 `env_doctor` 全绿、故意删 `dateutil/tz/tz.py` 后 `--repair` **pip rc=0 + 复检 rc=0**（反证）、`/api/live/chain` **200**、`LWQuant-ChangesMon` **rc=0**。★**同日追加**：`test_task_console_config.py::G8` 补回 —— `data/sync_astock_data.py` 丢了 10-09 三层写锁修复（`busy_timeout=180000` + **单票一提交** + `write_retry`）⇒ G8 **109/1 → 110/0**；并挖出**更严重**的第二个缺陷：该脚本被计划任务以文件方式跑 ⇒ `sys.path[0]='data\'`、绝对导入 `from data.code_norm import …` 抛 `ModuleNotFoundError: No module named 'data'` ⇒ **`LWQuant-AstockSync` 11-08~11-13 连续 6 轮 rc=1（每轮 9s 就死，pools 之后 5 步从未执行）**，修法 = 仓根入 `sys.path`（同 `task_run.py:78-80`）；真跑生产路径 **rc=0 / 1m07s** `{'pools':162,'moneyflow':5000,'holders':2400,'survey':1500,'valuation':80}`。★同日第三处（同一场 11-07 同步的回退）：`test_task_registry_parity` **17/3 → 20/0** —— 删 R352 遗留垃圾启动器 `__r352_nope__.cmd`；`config/tasks.yaml` 的 **21 条 daily 发车时刻按机器回写 17:30~20:10 → 19:05~22:05**（恢复 R357 的整体后移，否则重装会把任务拉回睡眠窗口、页面「到点没跑」口径也错）；`test_task_console_config` **110/0**、`test_config_inventory` **10/0**、`test_docs_index` **8/0**。）
上一批：[`docs/改造完成记录_20261107.md`](docs/改造完成记录_20261107.md)
（**2026-11-07**：重复副本 **1,228 个 / 31.21 GiB** 迁出仓外（仓体积 167.80 → 134.65 GiB，守卫新增失败 0）；**陈旧绝对根清零** —— 数据源软件两份 yaml 的 `dshquant_root` + `Registry` **自愈**（标记文件判据，非 `exists()`）+ 65 处代码级旧根 + 11 处启动器旧根 + `_common.DSHQ` ⇒ `test_stale_abs_root` **6/7 → 13/0**、`test_docs_index` **5/3 → 8/0**、`test_doc_refs` **3/1 → 4/0**。）
上一批：[`docs/改造完成记录_20261007.md`](docs/改造完成记录_20261007.md)（**十四轮 R1→R14**：**R1** = 熔断/计划任务链路「状态真实性」—— `schtasks` **读写权限不对称**（非提权进程
**能读状态、改不动状态**）⇒ 熔断**不能自我复位**（本机 `LWQuant-DevDriver` 实测 Disabled，其余 27 条 Ready）；
修掉 3 类假绿（`clear_breaker()` 谎报恢复 / `_task_enabled()` 把「查询被拒」当「启用中」/
门户把 Disabled 任务静默丢掉——注册 29·机器 28·只显示 22）；状态探测改**五态**，
门户改「**N 项待跑 · M 项不运行**」并列任务名；边界第 **44/45** 条。
**R2** = 同一主题下一层「**静默降级**」+ ★**真陷阱**：`schtasks /query /fo LIST /V` 块内除 `Status:`
还带 `Idle Time: Disabled` 等**别的 Disabled 字样** ⇒ 用「块内出现 Disabled 就算禁用」会把
**28/29 条 Ready 任务全判成禁用**（旧实现靠 400 字窗口侥幸躲过）⇒ 改判 `Status:` **字段**；
注册表导入失败不再静默退化成 5 条兜底（`SCHED_REGISTRY` + 门户提示）；`已禁用`/`缺失` 分开标注；
边界第 **46** 条。**R3** = 调度层「**单一真源**」+ 一致性判据的「**滞后第三态**」：
`check_consistency._row` 原来只有两态 ⇒ 把**快照滞后**（止盈产物 16:51 vs 组合 20:40，差 229 分钟）
错报成**硬失败** ⇒ 加 `lag` 状态（⏳、不计 fails，判据用实测 mtime）⇒ `health_scan` **一致性 ❌ → ✅**；
计划任务状态解析**两份实现**收敛到 `data/sched_tasks.py`（`parse_schtasks_verbose/probe_state/machine_names`）。
★并登记两处**自伤自纠**：R1 的门户 TDZ 坑（靠 headless `--dump-dom` 抓出）、
R3 的 `re.split` 带捕获组 → `parts[1:]` **错位一位**（把 TickCollect 与 DevDriver 的 Ready/Disabled 对调；
靠**与机器 CSV 对拍**抓出，已钉成反证断言）。
回归：**21 + 27 + 28 PASS**、门户 **94 PASS**；回退点 [`_tmp/rollback/`](_tmp/rollback/README.md)。
**R4** = 剩余两条一致性 `⚠️` 的定性：**「0」有三种含义** —— 「强因子直通 0 只」是**测不出来**
（强因子 28 条 vs daily CSV 只有 12 个 rank 列、交集 1 条 ⇒ 跨家族 ≥2 结构性不成立）⇒ 改为**披露覆盖率**；
「FRC 系数 0 因子」是**上游产物缺口**（`data/factorpool/risk/` 目录不存在，消费端读同一路径同样 0 ⇒ 两侧一致）。
★并确证**第四份 `schtasks` 判据** `data/health_check.py:100-103`（**只看 rc** ⇒ Disabled 判 ok）= **R5 起点**；
★消解一个待裁决项：ETF 映射兜底**已挂在 `LWQuant-DeckGuard`**（非提权注册不了任务）⇒ EtfMap **不用补装**。
**R5** = 收口**第四份 `schtasks` 判据**（`data/health_check.py::check_tasks`，起点由 R4 的 `grep` 确证）：
它**只看 `rc`** ⇒ `Disabled` 任务 rc 同为 0 ⇒ 实测 `ok=28/29`、**熔断禁用了 DevDriver 却报「就绪」**；
改消费唯一真源 `probe_state()`（**29 次子进程 → 1 次查询**），`ok` 只表示 ready、`disabled` 走 ⏳、`missing` 走 ❌
⇒ 修后 **`计划任务: 27/29 就绪 · 1 已禁用 · 1 未注册`**。★**任务状态判据子链已无非真源实现**（4 处全部收敛）。
★本链流程缺陷已列入下次开工第一件事：**15 个文件改动只有 R1 的 2 个存了回退点**（同一错犯**五**次）。
**R6** = 换链到 **API 体积预算**（入口 = 自检_决策页的未闭合项）：★`deck/nav_common.js`（**约 25 个** dashboard 页加载）
只为读**一个 `date`** 而 `fetch('/api/live/opp')` ⇒ **每开一页下 1,409,871 B**；改走 `opportunities_brief?limit=1`
⇒ **535 B（≈1/2635）**，渲染后 DOM 两页复验通过。`/api/live/opp` 另加 **opt-in** `?lite=1` 投影
（**1,409,871 → 705,966 B**，去掉只在展开时才渲染的 `factor_eff`/`evidence`；**默认不变**）。
★同型第 3 次「小消费方被大载荷绑架」⇒ 新增 `validation/test_payload_budget.py`（**12 条**）钉住。
**R7** = 换链到**冻结页可达性**（入口 = 页面级载荷普查）：★`/dashboard_pitchtrack.html` 服务的是**冻结 7 周**的
静态快照（页内「更新于 2026-08-13」「入池股票 68 只」，而真实池 **156 条**），且**全仓已无生成器**
（只有路由在读；`dev_auto` 的生成清单那条已被静默跳过）——而三个**在用** dashboard 页都链向它。
★修法**刻意选「弃用而非改数」**（无生成器 ⇒ 改数字只会造出「看起来新鲜」的假页）：入口改指 `/pitchtrack`
+ 全部 4 个变体加红色弃用横幅 + 路由注释禁止就地改数；新增 `validation/test_stale_page_guard.py`（**12 条**）。
★同类线索留待下轮：`health_scan.PAGES` / `check_ui_fields` 里这些冻结页**只测 200**（不测新鲜度）⇒「200 ≠ 可用」。
**R8** = 把该线索做实：**整条旧看板生成路径已死**（19 个 dashboard_* 路由的生成器**全不存在**；
`dev_auto` 仍列 15 个名字、被 `_skip_missing` 静默跳过）⇒ 旧口径 **`页面 37/37`（绿）** 里混着
**52~97 天前**的快照。★**页冻结是设计内**（那些生成器属主系统私有模块），**缺陷是报告把它们算成功能页**。
修法：新增 `config/page_inventory.yaml`(+`.example`) 登记 **16 条冻结页 + 15 个缺失生成器**、只读读取器
`data/page_inventory.py`、`health_scan` **活页/冻结页分开计**（冻结页报**停滞天数**与**替代页**）⇒
**`活页 21/21 · 冻结页 16 项`**（当时报 97 天，★R10 更正为 **59 天**）；`dev_auto` 15 行/轮噪声 → **1 行**；新增回归 **23 条**。
★两处自伤自纠：`_stale_days` **同名冲突**（局部遮蔽辅助函数 ⇒ 扫描崩）、**YAML 日期标量 → `datetime.date`**
⇒ 报告 `TypeError: not JSON serializable` 写不出去。★**R1/R4 两个待裁决项已由并发会话解决**（实测：
DevDriver Ready、EtfMap 已注册、`ready=29/disabled=0/missing=0`）；遗留 `STOP.md`/`breaker_state.json`
旧熔断残留（只登记不代执行）。
**R9** = **冻结判据证据化**（入口 = R8 候选 ①②）：① `check_ui_fields` 自带的冻结清单并到唯一真源，
标签由「旧页（**仍在服务**）」改为「★冻结快照（数据停在 …；不自更新；替代页 …）」（**可达 ≠ 新鲜**），
汇总拆成 v2 页 / 冻结快照 / 真旧页 三数；② ★★**修掉我（R8）的过度归类**：`stockcheck`/`ranks` 实际服务
`deck/stockcheck.html`（mtime 10-05、用 `LW.api`）与 `deck/ranks.html` ⇒ **是活页** —— 教训：
**「基名文件不存在」≠「页面冻结」**（路由可指向别的文件）；③ 发现冻结页分两种：**15 条里 8 条页内仍 fetch 实时 API**
⇒ 新增 `kind: frozen|mixed`（**mixed = 外壳快照 + 实时块**）并**用实测批量校正**（8 mixed / 7 frozen；
首版凭印象只标 4 个，被 E3 断言抓出另外 4 个）；④ 补漏 `system_overview.html`。回归 **28 PASS**；
★自伤：区块替换**切掉测试尾部 epilogue**、缺 `_re` 别名、**改清单后未重跑扫描**（C2 报 4 条假红）。
**R10** = **度量口径修正**（入口 = R9 候选 ①）：停滞天数原取「页内**第一个**日期」__ARROW__ 取到页头/CSS 注释/
区间起点，最严重的是**取到我自己加的弃用横幅** __ARROW__ `/dashboard_pitchtrack.html` 被算出**停滞 0 天**
（**横幅把陈旧页「变新鲜」了** —— 一台「把缺陷伪装成健康」的机器）。重写为**优先级取法 + 回传来源**：
`<title>` → 显式标记 → 兜底（**标注 `first-date(不可靠)`**）；抠不到回退 config 值；payload 增 `date_source`。
★**就地更正**：R8/R9 报的「最久停滞 97 天」是**误测值**，实测为 **59 天**；pitchtrack 停顿 **0 → 54 天**。
回归 **35 PASS**（+7 条 F 组）。
**R11** = **页面路由单一真源 + 漂移守卫**（入口 = R10 候选 ①）：此前「有哪些页」只在**两份代码常量**里
（`check_ui_fields.PAGE_ROUTES`、`health_scan.PAGES`），而 `deck_server.py` 实有 **42 条页面型路由**，
**加页/删页/改别名没有任何断言会报** __ARROW__ `config/page_inventory.yaml` 扩为五段（`live_pages` 18 v2 + **2 legacy-live**
/ `frozen_pages` 15 / `redirect_pages` 5 / `legacy_pages` 1），新增 `live_routes()`/`all_known_routes()`，
并新增 `validation/test_page_route_inventory.py`（**14 条**）与 `deck_server` 对账。★**守卫首次运行就抓出两个真缺口**：
`/dashboard_ranks.html`、`/dashboard_stockcheck.html` **从未登记**（R9 误标冻结后只移除、没补登记为活页 ⇒ **两头都不算**）
__ARROW__ 登记为 `legacy-live`（`live_pages` 18→20、C3 无分类 2→0）。
★**自伤**：守卫首版 3 FAIL **全是我的规则错** —— 路由提取漏 `path in (…)` 元组写法、C3 要求「dashboard_* 必须全在冻结清单」、
B1 对 legacy-live 要求 ui_v2 文件 __ARROW__ 教训同 R9：**断言规则本身也要被证据校正**。
**R12** = **「真源」最后一步：页面集改为清单派生**（入口 = R11 候选 ①）：实测 `PAGES`(33)+`PAGES_301_OK`(4)
= **37** 条手写路由 vs 清单派生 **42** 条 __ARROW__ **12 条从未被扫**，其中 **10 条是核心 v2 页**
（`/backtest /control /monitor /factory /panel /report /data /etf /subj_quant /pitchtrack`）+ 2 条 301。
★**`活页 22/22` 只说了页面面的约 55%，读起来却像「全部页面正常」** —— 与 R8「37/37 里混着冻结页」
**同一类**：**报告的分母必须来自清单，不能来自手写常量**。修法：新增 `_routes_from_inventory()`
（派生 `(route, expect, kind)`、301 带 `expect=301`、去重、只取主入口），主循环按派生集迭代，
手写常量降级为回退 __ARROW__ **`活页 22/22 __ARROW__ 27/27`**、`live 27 + frozen 15 = 42 = items`（不重不漏）、
该套件 **14 __ARROW__ 22 PASS**。★取舍已记录：只取主入口 ⇒ 7 条裸 `.html` 别名不再单独探测（其主入口仍在集内）。
**R13** = **热路径性能**（入口 = R12 自带的副作用）：★**先量化再改，我的假设被证否** —— 我原以为 52.7s 来自
「v2 活页也取正文」，分阶段计时后是**页面 0.3s / API 33.0s**（`/api/live/moneyflow` 11.7s + `/api/live/brief` 11.3s = 70%）。
真缺陷：`data/build_moneyflow.py::load_sectors_list()` **完全没有缓存**（cProfile **5.105s**，8 次 sqlite
`MAX()/GROUP BY` 全表聚合）且 `live_moneyflow` 内多次调用 ⇒ **每开一次资金流页就白付 5 秒**。
修法沿用仓内既有模式（**版本键缓存**：`BOARD_DB` mtime + level）__ARROW__ `live_moneyflow` 第2次 **5.31s __ARROW__ 0.01s**、
扫描 **52.7s __ARROW__ 18.1s**（**比 R12 前的 21.3s 还快且多覆盖 5 条路由**）。★**有意的「不动」**：`_trade_days()` 冷启动
12~19s（`daily_bar` 38,940,417 行、**无 date 前导索引**；`GROUP BY` 23.6s 更慢、`INDEXED BY` 仅 1.61×）⇒ 正解是建索引，已登记不做。
★自伤：F3 **全文 find 撞名**假红（第 3 次「断言作用域没对准」）、F7 期望写反。★**需重启 Deck 才吃到加速**（R13 未重启）。
**R14** = **★★「改完 ≠ 生效」**（入口 = R13 那条待办）：核查发现常驻 Deck 监听 PID 8432 启动于 **00:33:30**，
而本链有 **8 个模块**改在那之后 __ARROW__ ★**用户可见的实测后果**：`/api/live/moneyflow` 连续 3 次
**6113 / 5593 / 5594 ms**（第 2、3 次**毫无加速**）⇒ R13 的缓存修复**根本没在生效**。
★**这十轮我一直在「改代码 → 跑回归（独立进程拿新代码）」，而常驻服务一直跑旧代码 —— 回归全绿并不等于线上生效**
（本链第一个「验证对象错了」的缺陷）。修法用仓内既有纪律 `deck/stop_deck.ps1` + `start_deck_detached.ps1`；
★**刻意未**触发 `LWQuant-DeckGuard`（其 `ensure_deck.py` 会顺带守护 `:3080` = 本会话宿主，脚本注释明确禁止）。
__ARROW__ moneyflow 第2/3次 **5593/5594 __ARROW__ 324/334 ms（约 17×）**、`health_scan` 热 **11.1s**、13 条路由全 200、
`:3080` **401 未被触碰**。★顺带修掉隐患：重启前 `:8787` 由**本会话后台作业**托管（作业回收即 Deck 消失）__ARROW__
重启后由 WmiPrvSE 创建、**不在本会话作业对象内**。★**测量诚实性**：重启后首轮 **49.0s** 是**冷缓存**
（`_trade_days` 300s TTL）**不是回归**，两数并列。★把教训钉成断言 **G1**（进程启动时间 vs 12 个模块 mtime，
过期即判红并给出重启命令）；★**修订回退点纪律**：只对**生产代码**记，验证文件与运维动作不适用（**计数不等于严重性**）。
）
上一批：[`docs/改造完成记录_20261006.md`](docs/改造完成记录_20261006.md)
（门户页视觉清爽化（两栏底部差 **333px → 39px**）+ 揪出门户「下次计划运行」恒显示"暂无计划任务"的
真根因 = **`schtasks` 输出标签语言跟随系统 MUI、不跟随代码页**（本机 `chcp`=936 却输出
`Next Run Time:`）⇒ 解析必须双语正则）。
上一批：[`docs/改造完成记录_20261005.md`](docs/改造完成记录_20261005.md)
（§一~§五 = 因子链回测五阶段 × 因子工厂整合关联，数据边界见 `docs/数据边界全量明细.md` 第 27/28 条；
**§六 = 门户页 13 板块数据链路校验 + `daily_bar` 多 adjust 宽表导致的择时偏差修复 + 页面清爽化，
数据边界见第 29 条**）。
再上一批：[`docs/改造完成记录_20261004.md`](docs/改造完成记录_20261004.md)。


**R372** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R373** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R374** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R375** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R376** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R377** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R378** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R379** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R380** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R381** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R382** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R383** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R384** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R385** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R386** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R387** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R388** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R389** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R390** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R392** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R394** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R395** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R396** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R397** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R398** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R399** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R400** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R401** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R402** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R403** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R404** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R405** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R406** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R407** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R408** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R409** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R410** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R411** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R412** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R413** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R414** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R415** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R416** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R417** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R418** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R419** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R420** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R421** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R422** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R423** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R424** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R425** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R426** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R427** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R428** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R429** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R430** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R431** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R432** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R433** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R434** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R435** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R436** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R437** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R438** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R439** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R440** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R441** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R442** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R443** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R444** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R445** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R446** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R447** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R448** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R449** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R450** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R451** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R452** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R453** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R454** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R455** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R456** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R457** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R458** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R459** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R460** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R461** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R462** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R463** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R464** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R465** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R466** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R467** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R468** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R469** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R470** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R471** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R472** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R473** = 已迁出（正文见当日 `docs/改造完成记录_2026*.md`）（★R656）
**R475** = **★★实时盯今晚的 `DatasourceUpdate`（22:15 起）**：★22:30 时它已跑到 **`data/fetch_quality.py`**（`quality` 域）—— ★**正是 R441/R443 判定的"7 个 writers 只跑第 1 个"的那个域** ⇒ ★**现场复现了问题所在的位置**；★该脚本已连跑 ~8 分钟（属正常），★**"跑完后跳到下一个域还是继续同域第 2 个 writer"这个决定性观察**要等它结束（预计 23:50）✓✓।
① ★★★**现场数据（22:24 与 22:30 两次读日志）**：★`task_scheduled_LWQuant-DatasourceUpdate_20261122_221501.log` ★171 → **231 行**；★`[task_run] 运行中 14m32s · 已输出 44 行 · 最新：... 执行 DSHQuant 脚本: data/fetch_quality.py` ⇒ ★**最后一条有效输出停在 22:20:45**，之后只有心跳行 ⇒ ★**该脚本已连跑 ~8 分钟** ✓।

**★★★R656 = `p11` 进度复核（第三次采样）**：★20:42 时 ★**`moneyflow_daily` 11-26 = 1,358 行（24%）** ⇒ ★从 20:08:57 起 **34 分钟** ⇒ ★**0.67 只/秒** ⇒ ★**预计 21:19（4200 秒预算耗尽）到 ~48%**；★AGENTS 收敛 **86% → 79%** ✓✓✓。
① ★★★★**三次采样对照**：★**20:15:23 = 187 行** ⇒ ★**20:42:23 = 1,358 行** ⇒ ★**+1,171 / 27 分钟 = 0.72 只/秒** ⇒ ★与上次的 0.55 接近、比昨晚 1.0 慢 ✓✓。
② ★★★★**预计结束点**：★`p11` 预算 **4200 秒** = **70 分钟** ⇒ 从 **20:08:57** 起 ⇒ ★**21:19 结束** ⇒ ★按 0.67–0.72 只/秒 ⇒ **约 2,700–2,900 行（~50%）** ⇒ ★★**"部分完成 `exit=6`"，与昨晚的 91% 不同，但仍**设计内** ✓✓。
③ ★★★**为什么比昨晚差**：★昨晚（R621）是 **1.2 只/秒**、跑到 **5,061 行（91%）**；★今晚 **0.67 只/秒**、预计 **~50%** ⇒ ★**差一倍** ⇒ ★**纯上游响应差异**（同一脚本、同一参数）✓✓。
④ ★★★**管道日志的"巡检"行**：★`[20:22:52] [巡检] bars.db 重复=0 | 最新 2026-11-26（双库合并）| 残留baostock格式=0` ⇒ ★**日线数据健康** ✓✓。
⑤ ★★**本轮改动**：★**0 个文件**（观测轮）✓。
★**三条新纪律：①同一步骤要采**至少三次**再下结论（0.55 / 0.72 / 0.67）；②**"部分完成"的百分比每天不同**（91% vs 50%），别拿昨天的数当基准；③**巡检行是免费的健康信号**，顺手读一眼**。

**数字口径**：任何"行数/覆盖率/日期范围"结论必须带**实测时间**与**复算脚本路径**；
★**套件条数以 AST 为准（R399）**：`validation/test_stress_suites.py::SUITES` 的 **AST 实测长度**是唯一权威；`validation/README.md` 的「套件实际 N 条」由 `validation/test_registry_chain.py` **B6** 校验并与 AST 对齐。★轮次块/文档里若写了**过期的条数**（例如「88 条」），**以 AST 为准**，不必逐处改写他人文本。
引用他人数字须注明出处文件与行号。发现文档数字与实测不符时，**就地改文档**而不是留着。

## 数据边界（不可违反）★2026-10-04 结构变更

> **本段原是 70.1 KB 的逐条明细，已整体迁至 [`docs/数据边界全量明细.md`](docs/数据边界全量明细.md)**
> （**逐字保留** + 21 条目录 + 完整性 sha256；原因：`AGENTS.md` 达 73.8 KB **超过 HARNESS 工作区
> 指令载入预算 65,536 字节**，加载时**尾部被静默截断** ⇒ 后追加的边界"登记了却读不到"）。
> **效力完全不变**：下面 13 条是**最硬的**；其余明细**一律以该文件为准**。
> ★旧引用「`AGENTS.md` 数据边界」= 现在的 `docs/数据边界全量明细.md`（老文档不必逐个改）。
> ★**新增边界请写进该文件**（在它的 §0 目录里加一行），**不要再往本段追加**，否则立刻退回截断状态。

1. **禁止再分发**：行情/财务等第三方数据只进本地库；开源只含**代码 + 获取脚本 + 合成 demo**。
2. **分钟历史下限 2020-01-02**，且年度 zip 是**窄面板**（2020-01-02~2025-11-28 仅 **257~300 只/日**）；
   之后**分频扩宽**：5m 自 **2025-12-01**、1m 自 **2026-07-27** 才到 ~1,800~2,100 只/日
   ⇒ **不是"全市场分钟历史"**。
3. **turn（换手率）已全量**：旧结论「2019 前缺失」**已作废**（逐年 ≥97.7%，全库 99.57%）。
4. **代码格式陷阱**：`bars.db::daily_bar.code` 是 **`'000001.SZ'` 带后缀**（裸 6 位查询**不报错但 0 行**）；
   `rzrq_stock.db::margin_stock` **两种格式并存** ⇒ 跨库取数先用 `monitor/__init__.py::code_variants()`。
5. **禁止 `fillna(0)`**：NULL 表示"上游没给"（如北向 `disclosed=0`、涨跌停缺失），填 0 会造出假序列。
6. **北向资金窗口 = 2017-01-03~2024-08-16**（**2024-08-19 起监管取消净买入额披露**；库内此后为 NULL+`disclosed=0`）
   ⇒ 取用前先 `WHERE disclosed=1`；跨窗口的"北向择时"结论一律不成立。
7. **快照式域：漏一天即永久缺口、不可回补**（`index_valuation` / `hot_rank`(限售解禁·热榜) /
   `sector_board` / `shortline_pool` / 财联社与 adata 的当日榜）⇒ `as_of` 由**交易日历**派生，**不用系统日期**。
8. **巨潮/交易所新域（第十三批）**：`listing_lifecycle` 返回的是**每个日历日**（含周末）⇒ 要交易日横截面
   **必须自己按 `trading_calendar` 过滤**；**治理三表（质押/担保/诉讼）的 store 是整文件覆盖、
   只保留最近一次窗口 ⇒ 库才是事实来源**；`announcement_period` 是**查询窗口的回显**、计数金额是窗口内聚合
   ⇒ **跨窗口求和 = 重复计数**。
9. **PK 纪律**：**可空列不进 PK**；上游**无自然键**时用业务字段 sha1 `row_key`（先例 `lhb_dept_daily`）。
10. **`NOTICE_DATE` 是"该行记录的最新公告日"，不是"本期首次披露日"**（会计差错更正/追溯重述会把旧期次顶到新公告日）。
11. **PIT**：`avail_date > date` 必须为 0；严格回测用 **`avail_date < date`**（有 1.13% 行 `avail_date == date`）。
12. **单位先对拍再合并**：`amount` 千元/元、北向**百万元**、质押股数·高管持股**万股**、担保·诉讼**万元**、
    行业市值**亿元**——跨源合并前必须用恒等式或双源对拍确认。
    ★**`hist_mv.db` 是月度流通市值、2000-01 起**（828,501 行 / 5,823 只 / 321 个月零缺口，`code` 带后缀，单位**亿元**）⇒ **规模/市值类因子可回溯到 2000 年**（旧账「2020 起」已于 2026-10-04 更正）。
13. **回测口径**（T+1 开盘执行 / 一字板过滤 / 成本模型 / 结论分级）见 `.dsh/skills/backtest-acceptance`。

## 工作方式

- 低频主观量化定位；买入指令 = L2 决策卡片聚合（同源，无第二套推荐逻辑）。
- 主仓位 turn_low 分散，pitch 高分仅卫星仓；牛散人格输出不构成投资建议。
- 改动后必须回归验证（页面 200 / API 200 / 语法检查）。
- 盘中操作与预警在 `/monitor` 页 + `monitor/` 层；由 `LWQuant-PlanMonitor`（3 分钟）与
  `LWQuant-ChangesMon`（5 分钟）驱动，非交易日/非交易时段自动秒退（运行记录写清 `skipped`）。
