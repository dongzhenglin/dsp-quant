# validation/ 守卫总表（★R229 建立）

> 本目录是**守卫（自检脚本）**集合：每个 `test_*.py` 都能**单跑**，也可由 `test_stress_suites.py` 批量跑。
> ★**建立原因**：30 个守卫此前**没有总表**，新人（或下一个我）无法快速了解覆盖面。

## 一、怎么跑

```powershell
# 单跑一个守卫（返回码 0 = 通过）
.\.venv\Scripts\python.exe -B -X utf8 validation\test_derived_freshness.py

# 跑第九套件（全部守卫）
.\.venv\Scripts\python.exe -B -X utf8 validation\test_stress_suites.py
```

## 二、守卫摘录（★套件实际 173 条；本表为可解析条目摘录；★条数以 ast 读 SUITES 长度为准）

| 守卫文件 | 覆盖内容 |
|---|---|
| `test_quantlab_fundamental.py` | ★**quantlab 财务/估值宽表（PIT）**：20 个 `fund:*`/`val:*` 列覆盖率 ≥95%；**2024 年报（174.14B）只在公告日 2025-04-03 可见**（前一日仍是 168.37B 三季报 TTM）；**累计→单季判定往返恒等、单季不误判**；`pb×权益 ≈ close×股本`（1.11~1.12，口径差已登记）；**毛利口径三重校验**（茅台 0.45~0.60 / 银行 NaN / 与「毛利率×TTM营收」中位差 ≤5%）；fundamental zoo **20/20 可测、0 跳过**；空面板/指数代码反证；三个财务估值库只读；存活表 **5/5 库**。**约 35 秒** |
| `test_quantlab_followups.py` | ★**quantlab 三项后续**：① `bench --zoo all` 全库存活表（**同面板口径** / 计数自洽 / 归档读回 / 库级失败显式 / 同式去重）；② 因子衰减日更（计数合计==在池数、稳定 vs 骤降反证、**只提示：`factor_pool.db` mtime/size 一字节不动**、日链 `soft=True`、子进程入口 rc=0）；③ 持仓风险（Σ逐标的贡献==组合年化波动 1e-6、名称来自 `stock_basic`、无行情必失败、`pitch.html`+deck 端点接线、API 缓存）。**约 25 秒** |
| `test_quantlab_core.py` | ★**2026-12-06 quantlab 组**（Vibe-Trading 移植）：19 个数学原语模块可导入 + 34 条数值自检（BS/VaR/回撤区间/DSR/purged 折/事件研究/因子模型/中性化/Brinson/HRP/ADF）+ provenance 纪律 + 缺依赖只在调用期降级。**反证**：BS 判据区分力、DSR 随 n_trials 单调、ADF 无 statsmodels 可用 |
| `test_quantlab_analysis.py` | ★**quantlab 组**：指标/回撤区间/风险透视/自助法·滚动·蒙卡/优化器。**反证**：`period_returns` 恒等式（错 cash 必败）、回撤段数与核心层一致、风险贡献可加（Σ=年化波动）、自助法分开噪声与 edge、无网络/取数 import |
| `test_quantlab_factors.py` | ★**quantlab 组**：478 alpha 库存（101/191/154/12/20）+ 478 全量 compute 扫描 + provenance。**反证**：未知 alpha 报错、缺列抛 `SkipAlpha`、前瞻收益真前瞻（h=1 等于 shift(-1)、末 h 行 NaN）、IC 区分力（planted=1.0 / noise=−0.056） |
| `test_quantlab_strategy.py` | ★**quantlab 组**：策略库 SQLite 往返/幂等 + 衰减判定（稳定 `healthy` vs 骤降 `critical`，`horizon` 改结论）+ 反过拟合守卫（泄露列/不可能 Sharpe×换手）+ 证据门 fail-closed + 默认库路径在 `runtime/quantlab`。**约 3 秒** |
| `test_quantlab_adapters.py` | ★**quantlab 组（真实数据端到端）**：bars.db 宽表收益口径恒等（`max|Δ|=0`）+ 三基准到数据日 + PIT 池反证（不同 asof 仅 8/20 重合、无指数代码）+ academic 基准随机对照 + 回测深度体检（回撤区间/DSR/`allow_nan=False`）+ 篮子风险贡献可加 + regime 单指数反证 + 只读。**约 20 秒** |
| `test_quantlab_api.py` | ★**quantlab 组**：deck `/api/quantlab/*` 11 端点齐备 + 严格 JSON 安全与体积预算 + 未知 zoo / 坏 key / 空 weights 全 `ok:false` 不抛 500 + 缓存命中 + CLI `python -m quantlab zoos` rc=0 + 只读不落文件 |
| `test_traffic_light_eq.py` | ★**R736 组**：择时红绿灯「全池等权月收益」重建 —— A 反证 7 条（合成库：每月取最后一个有数据日 / 月末停牌 / 整月无数据不产行 / 只认 qfq / 等权均值 / 首月无基期丢弃 / 切片==全量）；B 静态 4 条（禁回「单条大 SQL + `GROUP BY code, 月份`」、必须按 code 流式、缓存命中分支、代码取自 `bar_meta`）；C 真库 2 条（样本票月末收盘一致 / 切片 <60s）。**单跑约 3 秒** |
| `test_minute_backfill_progress.py` | ★**R738 组**：分钟回填「0 行」—— A `candidate_days` 必含源侧最新日 / `_probe_db_days` <5s 且覆盖缓存已写 / 缓存复用 <1s / `universe` 不存在日回退 >1000 只；B 源码接线（reconfigure/探针/候选日/`--refresh-coverage`）+ `--dry-run --limit 3` <60s 正常收尾无 UnicodeEncodeError |
| `test_qfq_early.py` | ★**R735/R737 组**：qfq 2000-2001 与除权事件表 —— A 25 行清理备份逐行回查（pct/preclose 均 NULL）+ 登记表恰 8 条且理由 ≥8 字；B `adjustment_factors.db` 可读 ≥5 万行/全 qfq + `load_factors`/`derive_qfq` 冒烟 + **B3 除权事件表 ≥5000 行、覆盖 1996-2005、000058 事件在表**；C 清理/建表脚本 + 评审文档存在 |
| `test_audit_c4.py` | ★**R734 组**：审计 C4 清零 —— A 最新报告 C4 PASS（detail「0 行未登记异常」）+ health≥99；B 修复备份逐行回查（54 行 preclose/pct 仍等于修复值）+ 行数≥50；C 登记表格式合法且含 000776/000564；D 修复脚本存在 + 默认登记表未被 params 覆盖丢失 |
| `test_gm_source.py` | ★**R733 组**：东财掘金终端 GM3 —— A 配置/逃生阀；B `to_gm/from_gm` 五写法与往返、指数过滤；C 三函数不抛；D 活体（history 1 只 / instruments >5000 / 与 bars.db 零偏差；不可用 SKIP 不红）；E 两处下载器接线 + worker/bench；F 侧车 venv 能 `import gm.api`（不存在 SKIP） |
| `test_net_ipv4.py` | ★**R732 组**：进程级「只走 IPv4」全局修复 —— A `import data` 自动安装；B 东财域名只解析 A 记录、显式 `AF_INET6` 不拦；C `restore()/install()` 可逆且幂等；D 子进程验 `DSQ_FORCE_IPV4=0` 逃生阀（关掉不装 / 默认装）；E 真请求东财 kline 200（失败 SKIP 不红）；F 接线（`data/__init__` / `eastmoney_source` / `throttle` 备注 / 5 个无 `data.*` 导入的脚本 bootstrap） |
| `test_eastmoney_source.py` | ★**R731 组**：东财端点接入 —— A 配置/逃生阀；B `secid` 四种写法（`SH.000001` 必须按沪指处理，不能落成深市）；C **强制 IPv4** 的 getaddrinfo 断言（IPv6 黑洞是本机三大坑之首）；D JSONP 剥壳；E 四函数不抛；F 活体（kline 60 根 + `dktotal>1000` + datacenter 解禁）；G 两处下载器真接线；kline 不可用时 F 组跳过不红 |
| `test_bars_incr_consolidated.py` | ★**R730 组**：`bars_incr.db` → `bars.db` 合并 —— A 窗口每日 `none ≥ 99%×qfq` 且 ≥5,000 / 总量 ≥12 万；B `DailyCache.get_daily` 四只票各 22 行 + 个股行数中位数 ≥20；C 增量库已合并（待插入=0）或已归档 + ★反证 300121.SZ 10-08 `none≠qfq`（补 none 不能用 qfq 冒充）；无 bars.db 时记 SKIP 不红 |
| `test_tdxquant_source.py` | ★**R729 组**：TdxQuant（官方 tqcenter·客户端模式）接入 —— A 配置（params/`.example`/market=5/全局逃生阀）；B 代码归一与个股过滤（`SH.000001` 指数前缀式必须转 `000001.SH`，否则一批全空）；C 契约（不可用返回 None/[] 不抛；可用时列契约/单位/`amount÷volume≈close`）；D 三处下载器**真接线**（不是死代码）；E 仓外注册表登记。客户端不在时 C 组自动降级为「不可用契约」断言，**不红** |
| `test_task_chain.py` | ★**R728 组**：任务**链式触发**（`data/task_chain.py` + `data/task_run.py` 两处接线）——A 反证 30 条（validate 六类坏声明 / 跨零点 window / `should_skip` 四态 / `chain_after_run` 五道闸门 / dryrun 与全局关闭）；B 静态 13 条（真配置 `LWQuant-Moneyflow ← LWQuant-AstockSync`、无环、`.example` 同构、两处接线在）；C 活体 3 条（真跑 `task_run.py`：上游收尾必须打出链式行；下游本日已成功必须 `SKIP` 且不执行脚本）。**单跑约 10 秒**（临时台账/锁/进度目录，不碰生产） |
| `test_index_valuation_csi.py` | ★**R718 组**：中证指数估值取数（日期归一 6 形态 / 合成 xls 解析与字段口径 / 404→`CSINotFound` 且**不计 fail** + 30 天缓存 / 超时不拖垮整轮 / 静态禁回无超时 `read_excel(url)`）；**实网软断言 + 10~15 秒跑完**（改前 28 分钟卡死） |
| `test_keep_awake.py` | 值守进程（`tools/keep_awake.py`）契约：点位/心跳/锁/自愈判据；**单跑约 1 分钟**（含真实子进程开关窗） || `test_audit_false_alarm_fixes.py` | ★**R722/R723 组**：数据审计 3 个 WARN 的根因 + 管道红叉 —— A4 改「上市满 1 年仍短」口径、C1 的 OHLC 条款挂 `volume>0`（停牌填充 bar 豁免）、C4 按**板块限价**（主板 10%/创业·科创 20%/北交所 30% +11pp）且只看 `adjust='none'`、`fix_preclose_outliers` 只捞"preclose 脏而前收盘正常"的行（**真拆股不碰**，幂等反证）、`pipeline_health._freshness` 四态 + 只认数据日键 |
| `test_pipeline_failure_fixes.py` | ★**R721 组**：日链三个红项的根因守卫 —— `fetch_quality` 的 `_f` 局部变量遮蔽（AST **反证**，即 `NameError: cannot access local variable '_f'` 让每只票都判失败）+ 「空结果」单列 nodata 通道 + `plan_incremental` 三态（已最新/缺失+刷新/全量）+ `collect_amounts(only_dates)` + `_bars_col` 必须把 code/date **下推**（反证：不得再有 `where adjust=` 全表扫 4,562 万行）+ 技能包路径按环境推导 |
| `test_factor_family_entries.py` | ★**R720 组**：因子池两族接线 —— `rs_*`（散户情绪 20 个，`compute(name, panel, sig)`）与 `fx_*`（工厂公式 188 个，`tokens` 从 `output/factor_factory/*.json` 反查 + `build_features` + `vm.execute`）；断言 = 静态分支 / 188 名字全对上（索引 3,136 条）/ 真面板求值非空 / 未知名字抛错**反证** / 缺字段如实失败**反证** / 断点丢弃「无横截面计算入口」保留「样本不足」/ 扩展域预加载时序 |
| `test_moneyflow_wal.py` | ★**R719 组**：**WAL 截断纪律 + 探测预算**（实测库 `-wal`<256MB 且只读 open<1s；临时库写入后 wal>0 → `wal_checkpoint(TRUNCATE)` 归零的**机制反证**；`build_moneyflow` 的 `build()` 收尾与 `--snapshot` 两处接线；`health_scan` **非 200 一律重试**+`_SLOW` 分级预算；`dev_auto` 的 ranking_v2 / pool_layers 1800s、pitch_replay 2700s）—— 拦「12.3M 行写入后留下 2.88GB 陈旧 WAL ⇒ 每个只读连接回放 2.2~2.8s ⇒ `/api/live/moneyflow` 27s ⇒ 健康扫描 15s 超时假红 ⇒ 整轮 run_update rc=1」 |
| `stress_same_source.py` | 同源一致性对拍（UI JS 复刻 vs daily_signal._pitch_candidates） |
| `stress_pitch_aggregation.py` | Pitch 聚合边界与降级路径 |
| `test_trade_calendar_official.py` | 交易日历 official 表 + 消费点 + CLI（R40 修 PYTHONPATH） |
| `test_trade_calendar_sync.py` | ★**R356 组**：本地已收盘日历必须走到今天（A1-A6 `_run_bars` bars 派生/补 0/结构上不写未来日/管道接线与顺序 soft + 反证「表不推进⇒as_of 不推进」；B1-B4 无未来日/近 30 天无缺日/`latest_closed_trade_date()`==官方最后一个已收盘交易日/登记） |
| `test_js_round_consistency.py` | 同响应舍入一致性（_js_round vs 浏览器 Math.round） |
| `test_stale_abs_root.py` | 陈旧绝对根（标记文件判据 + 数据源软件配置 + 活跃代码字面量） |
| `test_immutable_guard_c.py` | immutable 判据唯一来源（静态 + 语义 + 接线，含反证） |
| `test_conn_mode_inventory.py` | 连接模式台账（连接级读写事实 + 例外表；★**R336 加 C4–C7**：**只读连接上执行写语句**（反方向）——C4 判据 + 3 条反证（合成只读连接 + DELETE / 同名变量两次绑定 / 登记表无过期条目）+ `_KNOWN_RO_WRITE` 假阳性登记 + 全仓披露 20 处同名重绑）」 |
| `test_assertion_strength.py` | 断言强度台账（子串型/恒真型普查 + 白名单 + 3 条反证） |
| `test_ps1_bom.py` | ★2026-11-17：PowerShell 脚本「UTF-8 BOM / 截断写法」回归守卫（A1-A3 反证：无 BOM+中文必须检出、带 BOM 判绿、同一行 `-replace`+`.Substring(` 必须检出；B1 全仓含非 ASCII 的 `.ps1` 必须带 BOM；B2 必须可 UTF-8 解码；C1 禁止同一行 `-replace` 与 `.Substring(` 的危险写法；D1 普查非空）—— 拦「`lan_sync.ps1:45` Substring 越界 + 编辑器吃 BOM」这类自伤（同一处已犯 3 次） |
| `test_tushare_skip_semantics.py` | ★2026-11-18：「未接入 ≠ 失败」——`data/tushare_status.py` 三态判据（ok / not-configured / failed）+ A1-A5 反证 + B1/B2 两个调用点（`daily_pipeline` / `manual_update_worker`）接线与文案检查；拦「缺 token 却打 ⚠ Tushare 日线增量失败」这类误导日志 |
| `test_skills_sync.py` | ★2026-11-17：技能**双副本**一致性（`assets/skills` 维护源 vs `harness/home/skills` 运行时实际加载）——A1-A3 反证 + B1/B2 逐字节一致（含「只在 assets」）+ B3 只在 home 只提示；拦「改了 assets 不生效」（`a-stock-data` 运行时读的是 10-05 旧副本） |
| `test_tick_merge.py` | ★2026-11-17：tick 历史合并脚本守卫（A1 只新增缺失行 / A2 幂等 / A3 dry-run 不写 / A4 表结构不同拒绝 / A5 历史库不存在拒绝 / A6 无 tick 表拒绝 / A7 云占位拒绝 + D1 可导入）；用临时合成库，不碰生产库 |
| `test_script_bootstrap_order.py` | 仓根引导顺序（325 脚本普查 + 3 条反证） |
| `test_chain_step_parity.py` | 链步骤集对齐（**7 条**差异登记 + 3 条反证；★**R336**：`strategy/sim_tracks.py` 由「登记为差异」改为两链**齐步**——`data/manual_update_worker.py` 补同一步 ⇒ 未登记差异 0 条、共有 27；★2026-11-21：B3 抓出 4 条旧登记已两链齐步 ⇒ 移除后 B3 转绿，7/0） |
| `test_chain_display.py` | ★2026-11-21 决策链面板「窄屏断字 / 备注 34 字硬截 / 生成戳当数据日期」回归（**12 项**：A 反证 5 —— 合成新排版判绿、旧 `clipTitle(c.note,34)`+单行 `.brief-item` 判红、旧生成戳 node 判红、data 节点带 `date_note` 判红；B 静态 2 —— 门户 `.chain-name/.chain-date` nowrap + `.chain-note` 独立行 + `date_kind==='generated'` + 「生成于」+ `_hasUpdating` 门控，以及旧链状态条 `chain_status.js` 同口径；C 活体 5 —— 13 环节 / `date_note` 契约 / 4 个生成戳 / 汇总计数自洽 / 汇总文本同源） |
| `test_task_registry_parity.py` | 任务登记一致性（29/29 + 脚本一致 + ★R346 catchup 契约与资金流 6/7 文案，PASS 12） |
| `test_task_install_parity.py` | ★R658：**登记 ⊆ 装机**（`config/tasks.yaml` 的每个任务必须真的在 `schtasks` 里）——A 组 5 反证（机器少一条/多一条/挂账命中/挂账自缩/两侧一致）、B1 配置 36 == 机器 36、B2 机器无未登记、B3 豁免须有理由、B4 自缩、B5 空清单防假绿、B6 探测不可用出声跳过；拦「R657 加了 `LWQuant-GbbqRefresh` 却从未装机」（既有三条任务守卫一个都抓不住：只比仓内清单 / 只查分区等式 / 只看已装机任务） |
| `test_qfq_basis_consistency.py` | ★2026-11-21 R387：**qfq 基准一致性**（除权日不得假跳空）——A 反证 2（合成错位必判红 / 修后必判绿）、B1 全量 2020+ 除权日收益一致率 ≥99.9%（复锚后实测 **100.00% / 26,551 笔 0 错位**，复锚前 99.46% / 144 错位）、B2 水平不变量 `preclose==前收`、B3 A 落库后派生层退化为恒等（不重复缩放）、B4 重锚幂等、B5 quick_check、B6 普查只读、C1 已登记本表 |
| `test_factor_evolution_upgrades.py` | ★2026-11-28 R709：**因子工厂四项升级守卫（21 项）** —— A 组单元+反证（stable rank 口径 / 信号相关 / token 多样性 / 坍塌判定与阈值反转 / 正交挑选 / 优势单调性 / 同族配额 / **多目标默认关 = reward 逐字不变** / 方向敏感性 / 硬门槛 / **classify 与 vm.validate 3007 条对拍 0 不一致** / 四类错因 / 重试提示词）、B 组端到端（evolve 开关注入、`elite_tokens` 留痕、三期限 `horizon_icir`）、C 组配置与登记 |
| `test_skill_registry.py` | ★2026-11-28 R711：**技能/Agent 注册表契约守卫（21 项）** —— A 组 13 条（闭集未知键 / 归属 / 阶段包含 / N-A reason / 入口存在性 / 禁用承诺词 / 风险分类缺 risk_note / 摘要超长 / 缺 license / **快照 id 决定性** / **有错误拒绝覆盖（故障安全）** / md+manifest 同源）、B 组真仓（零错误 / 7 类 + 6 视图全覆盖 / 磁盘快照不过期 / 每条有 summary+license+entrypoint / manifest 同源）、C 组接线（3 条路由 + handler 可调用 / 登记 / 分类学 .example 一致） |
| `test_quant_brain.py` | ★2026-11-28 R712：**量化大脑四件守卫（23 项）** —— A 议程（校验/归一化/**分配确定性**/重复 id/缺假设/超 max_active/跨轮 runs/**单轮不暂停、3 轮才 paused**）、B 经验记忆（**幂等**/dry 不判死/真实归档转换/summary 自洽/prompt_block）、C 反馈（直方图不含 ok/**方向暂停单一真源**/只读声明）、D 大脑（五块/health/brief 795B/**单块失败只降级**）、E 接线与登记 |
| `tools/factor_agenda.py` | ★R712：研究议程 CLI（`check` / `allocate --n` / `progress` / `suggest` / `prompt --out-dir` 每方向一份提示词）；分配用**最大余数法**且确定性 |
| `tools/brain.py` | ★R712：量化大脑状态 CLI（brief / `--full` / `--json`），与 `/api/live/brain` 同源 |
| `scripts/build_skill_registry.py` | ★R711：技能/Agent 注册表**生成器**（`--check` / `--write` / `--json` / `--md`）；只读根声明 → 校验 → 规范化 → 原子写 `output/skill_registry/`；有错误时拒绝覆盖旧快照 |
| `factory_evolution_ab.py` | ★R709：**因子工厂升级的同预算 A/B 研究脚本**（非断言）—— 四臂 × 多 seed（baseline / diversity_intervene / mt_measure_only「只测不奖」/ multitask_on），产物 `output/factor_factory/ab_evolution_<ts>/`；只回答「机制是否生效」，不构成盈利证据 |
| `test_import_contract.py` | ★2026-11-21 R392：**导入结果契约 + 幂等比对**（七类计数 + `compare_frame` 反连接；A 反证 3 —— 改值/NULL vs 0/缺行必被抓；B1 契约行可解析、B2 真实 bars.db 只读自比对 diff=0；C 三个消费点接线） |
| `test_db_health.py` | ★2026-11-21 R392：**写库失败三分法**（锁/坏库/环境/未识别 + 白名单；B1 锁退避 attempts=3、B2 坏库只试 1 次且抛 DbHealthError、B3 quick_check+sidecar 备份、B4 env 不碰文件；C1 `write_retry` 真的走 guard_write；D 好库/垃圾库体检） |
| `test_minute_contract.py` | ★2026-11-21 R392：**分钟完整日契约 + 断点续传**（240/241、48/49、合法短日量互证、13:00 旧标注、超上限；B 先落分片再 resume 只补缺失；C 失败≠空返回；D `--retry-failed` 只抓失败票并合并；E 同日重导 diff=0） |
| `test_adjustment_factors.py` | ★2026-11-21 R393：**C 方案数据契约（复权因子表）**——A 契约语义（DO NOTHING / force / checksum）；B 真实表；★C1 **raw×因子 == 库内 qfq**（2019+ 抽样，相对差 ≤1e-6）；C2 PIT 当日基准；D 不复权覆盖如实 |
| `test_fee_schedule.py` | ★2026-11-21 R397：**成本按成交日×市场分段**（印花税 2023-08-28 前后 0.1%/0.05%、过户费沪/深/北三时段；B 接线与 `cost_model` 开关；A 四条边界断言） |
| `test_tdx_avg_price.py` | ★R704/R727：**全A 平均股价＝通达信 880003**——A 解析器/校验器；B 真实终端文件 + `bars.db` 横截面；C 入库幂等；D1 `load_pack` 以 tdx 为源、D2 **不回退本地**；E 接口/区间涨跌幅/板块K线；F 前端接线 + 默认今年；**H1 盘中/收盘/周末判定、H2 一键写库幂等、H3 POST 路由+按钮**；G 登记；**H4 通达信更新目录 10 项（含盘后 5 项）、H5 数据/任务/控制三处入口**（**19/0**） |
| `test_moneyflow_idempotent.py` | ★2026-11-22 R398：**moneyflow 写入幂等**（按 code 逐字段比对只写差异；A 完全一致/改值/新增日期/source 变化 四条；B 接线与 `[结果]` 契约行） |
| `test_pbo.py` | ★2026-11-27 PBO/CSCV 过拟合审计：40 噪声 ⇒ PBO≈0.5、1 真信号 ⇒ PBO<0.25（双向反证）；接线 `stage5_oos`/`promote`；不替代 DSR/White's RC |
| `test_tearsheet.py` | ★2026-11-27 P1-1：quantstats tearsheet 接线（500 日 → 非空 HTML；短样本如实报错；RangeIndex 自动构造；bt_runner `tearsheet` 开关） |
| `test_optimizer.py` | ★2026-11-27 P0-2：组合权重优化（风险平价=1/σ、最小方差=1/σ²、max-Sharpe 切点闭式解、CVaR≥等权、w_max 约束、LW 协方差 PSD、前沿单调；离线建议定位） |
| `test_metrics.py` | ★2026-11-27 P1-3：指标扩展（VaR/CVaR/Ulcer/Omega/Gain-to-Pain/Tail/偏度峰度/IR/beta）；手工复算逐值对拍 + 既有键不回归 |
| `test_leak_audit.py` | ★2026-11-27 P0-3：运行时前视/泄漏审计（滞后重放 SUSPECT、IC_same LEAK、截断重算逐日对拍；合成泄漏/正确双向反证） |
| `test_stop_fee_floor.py` | ★2026-11-27 P0-2：移动止盈**费后保本**（`net_profit_floor`=往返成本+buffer；+0.2% 不报 pullback / +1.6% 必报；`coerce_rate` 百分数归一） |
| `test_sandbox.py` | ★2026-11-27 P0-1：不可信策略沙箱（子进程+审计钩子；越权写/联网/死循环/契约不符 4 反证；`task_run --sandbox`） |
| `test_agent_gateway.py` | ★2026-11-27 P0-3：Agent 网关最小权限（token/scope/paper_only/服务端开关/allowlist/审计；8 反证；deck_server 入口 enforce） |
| `test_strategy_manifest.py` | ★2026-11-27 P1-1：策略清单+就绪检查（快照池历史可得性、逐票预热缺口；bt_runner manifest 接线） |
| `test_openapi_drift.py` | ★2026-11-27 P1-2：Deck OpenAPI 漂移（`_ENDPOINTS` 全覆盖 / 无幽灵路由 / 生成确定；`data/build_openapi.py` 自动提取） |
| `test_order_ledger.py` | ★2026-11-27 P1-3：订单意图→成交→对账（partial/filled、账实缺/鬼、pending；`strategy/order_ledger.py`） |
| `test_oms.py` | ★2026-11-28 P0-1：OMS 订单状态机（NOTTRADED→PARTTRADED→ALLTRADED、活动委托、T+1 frozen/available、撤单/拒单/超量校验） |
| `test_order_rules.py` | ★2026-11-28 P0-2：订单级事前风控（validity/price/size/active/daily/duplicate 六条；PaperAccount(risk_cfg) 接线） |
| `test_paper_gateway.py` | ★2026-11-28 P0-3：Gateway 抽象 + PaperGateway（全成/部分成交/撤单/风控拒单/查询） |
| `test_cta_template.py` | ★2026-11-28 P1-1：CtaTemplate（参数/变量分离、target_pos 差分、变量 JSON 持久化、on_start/stop） |
| `test_trade_pairing.py` | ★2026-11-28 P1-3：逐笔交易 FIFO 配对（round-trip pnl/hold_days；超卖 issues 报出；胜率/盈亏比/期望） |
| `test_subaccounts.py` | ★2026-11-28 P1-2：策略子账户/每日盈亏（OMS strategy 分组；FIFO 已实现盈亏、现金流、日期过滤） |
| `test_ml_dataset.py` | ★2026-11-28 P0-1：PIT/防泄漏 ML 数据集（forward_returns 公式、特征不 shift、日期切分 purge/embargo、min_history；Qbot LSTM 随机切分反例） |
| `test_model_registry.py` | ★2026-11-28 P0-2：模型注册表（版本递增/最新/晋升 production/指标门槛 gate、params/metrics/artifact 落库） |
| `test_model_trainer.py` | ★2026-11-28 P0-3：防泄漏 Walk-Forward 训练器（按日期切分、折均 IC/RMSE/命中率、模型落盘；有信号/纯噪声双反证） |
| `test_atr_stops.py` | ★2026-11-28 P0-1：ATR 止损/止盈/移动保护（TR/ATR 公式、n×ATR 止损止盈、峰值回撤、单日跌幅；`check_position(use_atr=True)` 可选接线） |
| `test_position_sizing.py` | ★2026-11-28 P0-2：ATR 风险预算仓位（ATR 翻倍⇒数量减半、权重上限、手数、波动率目标） |
| `test_grid_search.py` | ★2026-11-28 P0-3：通用网格搜索（笛卡尔积、并行 best 一致、constraints、单组异常 -inf、空网格报错） |
| `test_model_strategy.py` | ★2026-11-28 P1-1：模型打分策略（topN/min_score/等权/差量下单；CtaTemplate 变量持久化） |
| `test_model_serve.py` | ★2026-11-28 P1-2：每日批量推理落盘（逐日 parquet + meta + 读回） |
| `test_pit_export.py` | ★2026-11-28 P1-3：PIT 导出（Parquet + meta + sha256；篡改检测） |
| `test_model_pipeline.py` | ★2026-11-28 P1：模型闭环流水线（数据集→PIT→走查训练→注册→批量推理；bt_runner model_scores 接线） |
| `test_model_predict_daily.py` | ★2026-11-28 P1-2：每日推理任务（无模型/特征 skip rc=0；有模型产逐日 parquet；接收盘后链） |
| `test_rl_env.py` | ★2026-11-28 P2：最小交易环境（long/flat、换手成本、reset 确定性） |
| `test_qlib_alpha.py` | ★2026-11-28 P2：Alpha158 子集（KMID/ROC/STD/MAX/MIN/RSV；只用 ≤t 数据） |
| `test_research_notes.py` | ★2026-11-30 P0-1：研报库/证据台账（E#/C# 编号、数字无引用检出、`〔未核实〕`豁免、导出/检索） |
| `test_deep_dive.py` | ★2026-11-30 P0-2：个股深挖六阶段（全量 ok / 缺数据记 gap 不补零 / PE 口径冲突 / 正文可回查） |
| `test_debate.py` | ★2026-11-30 P0-3：多空辩论（disclosed/inference/unverified/refuted 权重、bull/bear/contested/insufficient、unresolved） |
| `test_daily_review.py` | ★2026-11-30 P1-1：结构化每日复盘（四块数据日/缺口不补零/标签规则） |
| `test_event_study.py` | ★2026-11-30 P1-2：事件回看（前5/0-1/0-5/0-20 相对指数超额；缺事件日 skipped） |
| `test_backfill_intraday_guard.py` | ★2026-11-30：未收盘不得写今日日线（`_closed_end` 15:05 收紧 / `--force-intraday` 才放行；活体检查 bars.db 无今日行） |
| `test_research_providers.py` | ★2026-11-30：研究生产 adapter（daily_provider 11-27 全字段 / 复盘 complete / event_study_db 0~5） |
| `test_import_docs.py` | ★2026-11-30 P2-1：研报导入（MD/TXT→note+evidence；不支持/空文件报错） |
| `test_nl_rules.py` | ★2026-11-30 P2-2：自然语言→回测规则（均线/突破/RSI/止损/持有；缺阈值追问；MACD 不支持） |
| `test_pitch_stops.py` | ★Pitch 时间止损/逻辑止损（2026-12-04，**独立守卫**）：`stop_matrix_v2.json` 缺失时回退 `risk/type_stop_rules`（quality_gap 26 周/无硬止损、breakout 10%/4 周、reversal ATR3×）；未知类型 turn_low 不套 DEFAULT 7%；矩阵有值优先；`daily_signal` 买入卡审批前带 stop_plan；**PASS 9/0** |
| `test_forward_readiness.py` | ★前向数据就绪体检（2026-12-04，**独立守卫**）：tick_dist ≥60 日/每日 ≥100 只、etf_option_iv ≥60 日/4 标的；合成 60 日 → ready；真实仍 accumulating（1 日）；**PASS 7/0** |
| `test_social_attention.py` | ★社交热度/拥挤风险旗（2026-12-04，**独立守卫**）：20d 涨停池累计、热榜最低、电报次数、拥挤判定；limit_pool 过期 → None 不填 0；真实库 600127 拥挤；**PASS 7/0** |
| `gdhs_nine_step.py` | ★股东户数两因子九步（2026-12-04，**研究链**）：复用 `levistock_nine_step` 引擎/门槛；`gdhs_chg_pct_q` ICIR 0.345 但净超额 −0.002pp/期、夏普 0.195 ⇒ ❌；`gdhs_concentration_2q` 2025 ICIR 翻转 ⇒ ❌；归档 `output/factor_pool/gdhs_nine_step_*.json` |
| `test_ownership_confirm.py` | ★股东户数确认（2026-12-04，**独立守卫**）：PIT 最新公告日、单季/两期集中度、未来公告日不得取到、无数据不填 0；真实库 600519 可取；**PASS 8/0** |
| `test_event_seat_confirm.py` | ★正向事件 + 席位接力（2026-12-04，**独立守卫**）：预增/中标/回购/增持 + 游资/机构净买>0 → `event_seat_confirm`；无龙虎榜 `no_lhb`；只确认不硬过滤；**PASS 11/0** |
| `test_seat_flow.py` | ★龙虎榜席位行为分类（2026-12-04，**独立守卫**）：账户级分类的公开代理——机构/北向/游资（23 席位）/东财拉萨/其他；近窗~45 天、确认规则（中期机构/短线游资）、只标注不剔除；真实库 133k 行/2018~2026；**PASS 14/0** |
| `test_data_fill_20261204.py` | ★四类新 alpha 数据补全（2026-12-04，**独立守卫**）：社交情绪 71k 行/4.9k 只、单笔金额分布五档合计/amt_ratio、期权 IV 869k 行/中位 IV、账户级分类**无表不伪造**；**PASS 16/0** |
| `test_event_exclusion.py` | ★事件排雷（2026-12-04，**独立守卫**）：预亏/减持（公告 20 日窗口）+ 解禁（lifting 未来窗口）只否决；A 标题分类、B 原因优先级、C 剔除/保留、D 与 `apply_hard_exclusions` 集成、E 真实数据烟雾；**PASS 12/0** |
| `test_selection_protocol.py` | ★DSH-Select 2.0（2026-12-04，**独立守卫，未入 163 套件**）：**选择协议**（Regime 半仓照选 / 持有缓冲 TopN+Band / 通道预算 / 硬排除 ST+Beneish HIGH+假信号 BLOCK / P1 槽位 14-3-3 + 预算权重 + Top5 3-1-1）——A 配置兜底、B 四档现金、C 缓冲、D 预算、E 硬排除、F C0、H 槽位/权重/Top5、G 登记；**28/0** |
| `test_selection_shadow.py` | ★DSH-Select 2.0 影子盘（2026-12-04，**独立守卫**）：reference vs buy 每日快照 + T+1/5/20 前瞻收益 + summary；A 前瞻收益、B 差异、C 落盘/ledger、D 评估/无未来数据、E 状态、F 登记；**PASS 13/0** |
| `test_agents_budget.py` | ★R663：**`AGENTS.md` 体积与结构预算**（HARNESS **整文件载入上限 65,536 B、超了静默截断**，本仓已踩过一次）——A1/A2 反证（70,000 B 必判超限 / 单行 4,000 字符必判过长）、B1 体积 < 60,000 B、B2 指针单行 ≤ 3,500 字符、B3 尾部 `## 数据边界` + `## 工作方式` 必须完整、B4 出声当前字节/余量 |
| `test_changelog_freshness.py` | ★R664：**`CHANGELOG.md` 不得落后逐日记录**（它是用户可见的发布日志，`update.py`/`build_update.py` 的 KEEP_ONLY 保留）——实测停在 11-21 而记录已到 11-26（5 天/近 300 轮无更新，含"回测数字会变"的 qfq 修复）；B2 最新条目 ≥ docs 最新 −**3 天**、B3 首条必须最新（防追加到末尾）、A1/A2 反证 + 出声两侧日期 |
| `test_health_scan_cli.py` | ★R669：**`data/health_scan.py` 的 CLI 契约**——`--quiet` 必须真的安静且不崩。实测 `dev_auto` 每 4h 调的 `--quiet` **一直抛 `UnboundLocalError`**（`_fz_txt` 仅在非 quiet 分支赋值却无条件 `+=`），日志却写「健康扫描: 无输出」；同段还有「摘要 print 被缩进进 `if _mis_n:`」⇒ 无时点不一致时静默成功。B1/B2/B3 运行 `--quiet`（无 Traceback / stdout 空 / rc∈{0,1}）、**B4 AST**：`if _mis_n:` 分支内不得有 print、A1/A2 反证 |
| `test_finance_report_quality.py` | ★R671/R672：**`finance_report` 脏值登记闸门**——规则 `revenue` <0 或四列 `|v|` >**1e5 亿**（10 万亿元，物理不可能）；★**负的单季/净利合法**（601628 2026Q3 单季 −664.95 亿是真事），故不判脏。各期已登记上界 **03-31:0 / 06-30:0 / 09-30:0**（R672 修完存量后实测）+ 全历史负营收 ≤**42**（源侧零星值）；任何增长即红、低于上界出声可下调、B3 防幽灵期 |
| `test_finance_units.py` | ★R672：**财务金额单位归一**——`parse_amount()`（是否带单位后缀）+ `to_yi()`（★**带单位 ⇒ 一律 ÷1e8，不看量级**）。旧实现 `abs(v) > 1e7` 把 `[1e4,1e7)` 的「元」当成「亿」⇒ `"990.64万"` 入库成 9,906,400 **亿**（错 1e8 倍），造成 **122,986 行**脏值；A2 用旧规则做**反证**、B1 静态查接线（不得残留旧启发式）、B2 活体样例含 `1.5万亿` |
| `test_finance_ext_fill.py` | ★R673：**`finance_ext` 列可用性 / 0 充数闸门**——"填充率"会骗人：`income` 有 **24 列真 NULL**（`operating_revenue`/`cost_of_goods_sold`/`tot_profit`…）、`cashflow` 3、`balance` 2；而"100% 非空"里混着 **0.0 充数**（`oil_and_gas_assets` 99.68% 为 0、`productive_bio_assets` 96.94%）⇒ **0 与「未披露」不可区分**。B1 核心 8 列**有效值率 ≥90%**、B2 死列数不得新增（24/3/2）、**B3 三表都在 data_contract.CURATED 里登记且 note 写明 0/死列口径**、A1 三态反证 |
| `test_bars_preclose_exdate.py` | ★R681：**除权日 preclose 修复验收**——`bars.db::daily_bar(adjust='none')` 在除权日的 `preclose` 曾是「前一日原始收盘」（未按除权调整）⇒ `pct_chg` 假暴跌；修复器按 gbbq 公式重算并备份到 `daily_bar_preclose_bak`。★R681 修掉其**不幂等**（备份写死 7 值，而脚本自己 ALTER 出第 8 列 ⇒ 第二次 `--apply` 必崩、161 行积压）与 **verify 判据错**（连接键缺 date、实测命中 1.26 亿行组合）。B1 硬违规 ≤6（复牌首日类）、B2 备份 `full_code` 100%、B3 备份不缩水、A1 板块上限（10/20/30）反证 |
| `test_margin_stock_contract.py` | ★R695：**`margin_stock` 四列口径不许复发** —— 4 列（`finance_repay`/`slo_sell_amount`/`slo_repay`/`slo_net`）曾在 2016+ 被写错（列义互换 + ×10000），2026-10-02 已修；本组守：**两段 4 列 NULL = 0** ｜ **融资恒等式**（net=buy−repay）违约 **0** ｜ **融券恒等式**（net=sell−repay，精确）违约 **0** ｜ `MAX(date)` ≤10 天 ｜ A1 用「列义互换」的旧缺陷做反证 |
| `test_sql_console.py` | ★R697：**SQL 查询控制台**（数据页 Tab 9，参照 khQuant「数据管理 → SQL查询」）——A 组 12 条安全反证（写语句/多语句/越权路径/上限夹紧）；B 组用**临时合成库**逐条对拍 20 项（无声明类型列的数字绑定、前导零代码保持字符串、LIKE 通配符转义、BETWEEN/IS NULL/IN、排序分页、DESCRIBE、BLOB→0x…）；C 组契约（出错也回稳定字段集 + 路由/页面接线 + config 与 .example 逐字节一致）；**D 组裸 `COUNT(*)` 超时**（SQLite `OP_Count` 不进 VM ⇒ 只有 `interrupt()` 看门狗拦得住，0.3 s 实测中止）；E 组活体烟雾。**PASS 43 / FAIL 0** |
| `test_docs_index.py` | 文档索引覆盖（76 份 + 3 反证 + ★R350 指针新鲜度） |
| `test_config_template_coverage.py` | 配置模板覆盖（22 个 + 防漂移 + 2 反证） |
| `test_boundary_toc_count.py` | 边界目录自述计数（59==59 + 3 反证） |
| `test_doc_refs.py` | 文档引用不悬空（26 引用 + 2 反证） |
| `test_disk_headroom.py` | 磁盘水位（C:≥2GB / D:≥5GB + 反证） |
| `test_pipeline_run_record.py` | 主链运行记录契约（5 条含 2 反证） |
| `test_schema_conformance.py` | 字段规范契约（4 条含 2 反证） |
| `test_source_registry_parity.py` | 数据源注册表一致性（3 反证 + 函数级 + ★R350 refill↔注册表对偶） |
| `test_launcher_vbs.py` | 启动器 .vbs 纯 ASCII + 活体正/负路（2 反证 + 3 真跑） |
| `test_task_run_console.py` | ★R360 任务窗口"有内容/进度看得见"（流式上屏 + 抬头/结尾横幅 + `logs/task_live` + 窗口分档；17 项：A 反证 5 / B 端到端 6 / C 接线 3 / D 进度读取器 3） |
| `test_console_windows.py` | ★R360b 任何被拉起的控制台窗口都必须"有内容或不可见"（WMI `Create` 裸调用判定 + 删 `ShowWindow=0` 反证 + 31 个任务启动器全走包装器；6 项） |
| `test_task_launch.py` | ★R361 秒级任务「零窗口」启动器（**16 项**：A1/A2 真实配置 hidden/visible · A3 反证 show/hide 翻转 · A4 pythonw vs python 命令形状 · A5/A6 spawn 旗标/cwd/stdin · A7 `--print-plan` 端到端 · B1/B2 **活体**隐藏真跑 + 临时台账 · ★B3 静默脚本「启动行 + 心跳」不空白 · C1/C2 步骤时间线正反证 · D1/D2 注册动作与 `_action_target` · E1 配置键 · ★E2 watcher 也走 task_launch） |
| `test_data_health_card.py` | ★R362 门户「数据源健康」卡片可诊断性（9 项：label/producer/age_txt/stale_txt 齐备 · `_fmt_age_h` 分钟/小时/天三档 + 坏值不编造 · `stale⇔stale_txt` 一致性 · `dev_auto_state()` 熔断正/反证/STOP.md · portal+live_api 接线 · 线上 audit 不滞后 · ★D2 **运营闸门：dev_auto 熔断 >1 天即报红**） |
| `test_factor_backtest_chain.py` | ★R363 因子全量回测链路（7 项：文件名数据日解析 · `_norm_date` 三写法 · ★活体「无 date 列」`_read_daily` 仍读出 date/code/*_rank · 旧形态 date 归一 · 线上 `factor_backtest` 8 列齐备且 date_range 合法 · 页面 `missing/hint` 三态 + hint 点名 dev_auto · 线上 `live_db_view` n>0） |
| `test_optional_sources.py` | ★R365 可选数据源噪声治理（8 项：`token_configured()` 占位符/env + 反证 · 本地资金流 `moneyflow.db` 有数值 · 未配置时 `get_top/get_cyq` 静默 None · 估值本地降级且不打「未配置」 · `_skip_missing` 静默 · `fetcher_hist_mv --one` rc=0+「未启用」 · `--status` 能力行） |
| `test_live_weights.py` | ★R367 因子实战权重（5 项：生产 `live_w>0` + 新建默认值 · `live_factor_ranking` mode=on 且融合行 `composite≠bt_rank` · `live_db_view` 透传 `live_state`（原缺陷固化） · 页面三支接线（off/insufficient/on + 融合因子块） · 两条归因分支反证） |
| `test_ensure_deck_fast.py` | ★R369 Deck 守护快路径（4 项：`ensure(no_etf=True)` 不调 ETF 兜底/False 会调反证 · dev_auto 带 `--no-etf`+timeout≥180 · 活体 `--no-etf` rc=0/<60s · 登记） |
| `test_parallel_policy.py` | ★R370 CPU/内存并行策略（5 项：14T/31.5G 预算 · task_run 子进程继承 DSQ_*_WORKERS/OMP 且窗口打印「并行策略」 · AstockSync `--parallel-io` 子进程/合并报告 · 配置接线 `--parallel-io`+`--workers 14` · 活体小样本并行骨架） |
| `test_harness_kernel.py` | ★R371 控制—Deepharness 统一内核 + 技能移植（A 内核解析：桌面 app.asar 优先/随包回退/启动规格/强制回退反证/非 asar 反证 · B 桥接 0.2.2：liveRoots+agents.list+rootOf / startActivation+Agent Preset / listDescendants / 异步 zstd / preset 声明 · C 13 个量化技能在 `~/.dsh/skills` 且 frontmatter 可识别 · D 登记） |
| `test_date_format_inventory.py` | 日期列格式并存（可证伪登记 + 2 反证，R83 重做） |
| `test_update_lock.py` | ★R374 数据页「一键更新」占位标记（**14 项**：A 令牌认领+2 反证 · B 占位自愈 `_provisional_is_stale`/`replaced-stale` · C `[跳过源]`≠失败+反证 · D「尚未收盘」中性待办+反证 · E futures_basis 链首 akshare 免凭据 · F `no_op` 判据含 `_produced` · G 上游受限 `blocked` 三态归一 + 计入完成 + 落盘字段 + 页面四判定点） |
| `test_calendar_flag_discipline.py` | 交易日历标志纪律（3 反证 + 全仓） |
| `test_alias_binding_ast.py` | 别名绑定（AST 版，4 反证 + 全仓） |
| `test_task_last_result.py` | 任务结果码**分类学**（类别 + 任务专属，4 反证；★R660 定位：只判「码有没有解释」，不判任务死活，健康由下一行判） |
| `test_task_health.py` | ★R660 任务健康**合并判据**（`data/task_verdict.py`：台账管"跑没跑成"、schtasks 管"调度层有没有交出去"）——A1-A8 逐状态反证（台账 rc=0 压过被拒 / **台账失败压过 schtasks=0（原版看不见的一支）** / refused / never / partial / interrupted / 过期回落 / 在跑≠never）+ B1-B5（failed 零容忍·ALLOW 自缩·覆盖全登记·非 healthy 逐条出声） |
| `test_derived_freshness.py` | 衍生层新鲜度（unified 链条断裂；3 反证） |
| `test_snapshot_gap_registry.py` | 快照域缺口登记（3 反证 + 5 域实测，0.4 秒） |
| `test_as_of_semantics.py` | as_of 语义「多」检查（2 反证 + 全扫） |
| `test_contract_freshness.py` | ★R390：契约表新鲜度（`data_contract.CURATED` 24 条 MAX(日期列) 滞后闸门 + 4 反证 + `ALLOW`/`FUTURE_OK` 登记） |
| `test_task_launch_plans.py` | ★R391：全量任务启动计划预演（`tasks.yaml` 35 个任务逐个 `--print-plan`，4 反证；不产生副作用） |
| `test_factor_live_state.py` | ★R397：因子实战加权不得静默退化（纯 DB：`live_w`/`min_live_samples`/达标样本 `t5_avg`；3 反证；有样本却 `live_w=0` 即红） |
| `test_code_normalization.py` | 代码写法归一（报障 `sz920061`；28 检查 + 2 反证 + 数据实测） |
| `test_dev_auto_breaker.py` | 开发自愈熔断（**34 项**：A 状态字段解析（含中文「模式: 已禁用」与 `/V` 块内 `Disabled` 陷阱的反证）/ B 两态 API 与旧算法反证 / C 写后复核重试 / D 熔断语义 / E 预算·超时口径·复核重试；★**R339**：状态**只认 `Status|状态|模式` 字段值**、`BREAKER_DISABLE_TASK=False` 默认不禁用计划任务、`_confirm_task_state` 写后复核重试、`RUN_TIMEOUT_MIN=150` + 连续 2 轮超预算才熔断、整合库 `timeout=1200`） |
| `test_task_console_config.py` | 任务页配置 + 数据通道（**93 项**：A 反证 10 / B 静态 12 / C 真机 12 / D 台账 18 / E 执行路径 stdio 5 / F 前端接线 3 / G 失败文案·写锁 12 / H 外部中断 12 / I 零产出降档·网络重试·运行日志 9；★含 `data/task_schedule.py` 与 `pipeline_watcher._due_key` **逐任务全日对拍**、schtasks **中英双语标签**样本、★**R334 用户报障**「`rc=1 · manual`」的失败原因词典与写锁退避、★**R337** D12/D13 **跨零点「最近一次」**——`summary()` 只聚今日 ⇒ 必须回落到 `data/task_runs.py::last_ends()`（跨日台账末条），否则午夜后对昨晚刚跑成功的任务写「尚未运行」、★**R338** G9/G9b/G10/G11 + **D14 端到端**——「运行记录: status=failed … failed_steps=…」必须翻成「跑批有 N 个步骤失败：…（明细见 logs/daily_pipeline_<日期>.log）」，失败原因**只渲染一次**，「已错过」分「本日跑过但没成功 / 本日到点没跑」两种口径、★**R339** **D15 端到端**——「已禁用」行必须逐行说明**为什么被禁用**（熔断暂停 + 时间 + 原因）与**怎么恢复**（`schtasks /Change /TN "<名>" /Enable` + `--reset`），不再只有一条通用 hint、★**R340** **D16/D17/D18** 三条口径端到端——★D16 宽限期是「未到点 / 到点没跑」的**唯一分界**（等待期内 `missed`/`missed_text` 必须为空）、★D17 计划任务回读「**跑过但失败**」不算完成（三向 `result=1/0/267009`）、★D18 ⚠「已超过刷新窗口」必须与 `missed` **同尺**、★**R344** **H 组 12 条**——系统在睡眠/关机时以 `0x40010004` **收回进程**，必须与「任务自身失败」分说：`last_interrupt` 走琥珀色 + 同期电源时间线取证（「停摆 43 分钟」），**有中断代码但取不到证据时明说、绝不编造因果**；本日中断过的痕迹**不因随后补跑成功（进度 100%）而消失**（`interrupt_note`），且与「已错过」文案**同源去重**；运行中的行不再喊「⚠ 已超过刷新窗口」）、★**R345** **I 组 8 条**——① rc=0 的**第二档**语义（`degraded`：退出码 0 但输出里有 `[FAIL]` ⇒ 结果改「成功（部分失败）」并渲染原因，页面琥珀色；干净输出**不许**喊狼来了）；② 网络类瞬时失败**配置驱动**重试（`retry.markers` 命中才重试；`rc=0`、业务错、次数用尽一律不重试；`TimeoutExpired` 不重试）；③ **每条运行落一份输出日志** `logs/task_<source>_<name>_<ts>.log`（台账 end 带 `log` 字段；原因回落时先去日志里找**真正的错误行**，路径越界/文件缺失就回落旧文案**不编造**）；④ `result_labels["4"]`＝取数全部失败（TickCollect 全失败不再静默 rc=0）） |

## 三、约定（写新守卫时）

1. ★**结构**：`# -*- coding: utf-8 -*-` + 说明 docstring + `PASSES/FAILS` + `check(name, ok, detail)` + `sys.exit(main())`；
2. ★**要有反证**（A 类）：证明判据**有判别力**，而不是恰好通过；
3. ★**纯函数优先**：把判据写成纯函数（如 `verdict(gap)`）⇒ 反证可**离线**断言；
4. ★**要能自缩**：架构修好后仍应有效，**不要写死当前异常**（必要时用带移除条件的 `EXC`）；
5. ★**新守卫先算当前是否会红**：若会红，要么**调阈值**、要么**登记 EXC**，**不要默默把套件弄红**；
6. ★**挂进套件**：在 `test_stress_suites.py` 的 `SUITES` 追加一行。

## 四、已知红（★R389 复核：**0 条**）

★**2026-11-21 全量套件** `validation/test_stress_suites.py` = **PASS 81 / FAIL 0**（无并发负载，17:5x~18:1x；当时 **81 条** —— ★R390 新增 `test_contract_freshness.py` 后为 **82 条**）。
★下面 3 条是 2026-10-23 R360 登记过的已知红，**现已全部消解**；保留在表中仅作历史，不再计入"已知红"。

| 守卫 | 原红因 | 消解方式 | 轮次 |
|---|---|---|---|
| `test_page_route_inventory.py` **G1**（**环境类**） | Deck 进程（2026-10-23 09:01 启动）**在跑旧代码**，G1 判据＝进程启动时刻 vs 已加载模块 mtime | 重启 Deck 后按新代码加载（G1b 随后又暴露 `data/build_moneyflow.py` 未进加载集 ⇒ 已加暖导入） | R358/R360 |
| `test_downloader_fixes_A.py` **A9-16**（**数据类**） | `finance.db::finance_report` 里 `period='2026-06-30' AND source='eastmoney'` 仅 **4,420 行**（守卫要求 ≥5,000；R354 当时 5,384） | ★**R389 复核 rc=0**：现不再复现（**具体回补时点未逐项追查**，只确认判据已满足） | R389 |
| `test_snapshot_gap_registry.py` **B1**（**数据类**） | 实测缺口 > 登记值：`pool_rows_tdx` **111>102**、`index_valuation_daily` **173>168**、`north_flow_daily` **98>97** | ★**业主选方案 B**：R385 按**实测**登记（131 / 193 / 98）并写明"**7 张表全部不可回补**"的逐条依据；**新增缺口仍会因 `实测 > 登记` 报红**（不是静音） | ★R384 取证 / R385 登记 |

★另：`test_trade_calendar_sync.py` B2/B3 曾会在"当日日链（20:05）尚未入库"的时段红 —— ★**R375 已把 B2 的"今天"排除**（`_end8` 取昨日），★R389 全量套件**未复现**，故不再列为观察项。

★**观察项已更正（R400 实测，这是性能缺陷而非偶发）**：`test_portal_links.py` 的 D5（`#sys-box` 停在「加载中…」）**根因是接口慢**，不是守卫不稳 —— 实测 `/api/live/task_console` **10.74 s**、`/api/live/endpoints` **29.70 s**（`/api/live/chain_refresh` 1.90 s、`/api/datasource/status` 0.85 s 为正常量级）。★`#sys-box` 需要「下次计划运行」⇒ 依赖 `task_console` ⇒ **用户打开门户也要等 10 s+** 才看到系统状态；套件满载时更慢 ⇒ 守卫超时判红。★**处置**：★不改判据（去掉 D5 就丢了对"页面空白"的检测力）；★**待修**：给 `task_console`/`endpoints` 加缓存或缩短其内部扫描（需先 profile，勿盲改）。

★**本节维护口径**：只登记「**已确认、且暂时无法修**」的红。能修的**当场修**；修不了但可接受的按实登记并写明依据（如 `snapshot_gap_registry`）；**不要长期挂在这里**当"历史公告板"。
## 五、最近新增

| 轮次 | 守卫 | 说明 |
|---|---|---|
| ★R370（2026-11-18，业主「所有定时任务…充分利用本机 Ultra 5 + 32G…多任务、多线程并行」） | `data/resource_policy.py`（新：14T/31.5G 探测 → DSQ_CPU_WORKERS=12/IO=14/PROC=7/OMP=12）｜`data/task_run.py`（child_env 自动下发 + 窗口「并行策略」行）｜`data/sync_astock_data.py`（`--parallel-io`：moneyflow/holders/survey 独立库子进程，各自 1 req/s，合并报告）｜`config/tasks.yaml`(+`.example`)/`data/sched_tasks.py`（AstockSync `--parallel-io`；MinuteBackfill `--workers 14`）｜`validation/test_parallel_policy.py`（新，5 项） | ★硬件实测 **12C/14T + 31.5G**；策略：cpu=12/io=14/proc=7、OMP=12（防 numpy 14 线程超订）。AstockSync 独立库并行实测 **51.7s vs 串行 75.0s（-31%，20 只）**；满量正常日 moneyflow 16min + holders 15min ⇒ 并行约 16min（-48%）。**不做**"把 800 个东财请求开到 14 线程"（IP 风控）；并行只跨独立库/独立主机。 |
| ★R369（2026-11-18，业主截图「Deck 守护失败: ensure_deck.py timed out after 60 seconds」+「该任务提前执行」） | `dev_auto.py`（Deck 守护改 `--no-side` + timeout 180）｜`deck/ensure_deck.py`（`ensure(no_side)` + `_ensure_harness` 异步 + 5min 锁）｜`scripts/ensure_harness.py`（重启加 `DETACHED_PROCESS`）｜`scripts/restart_harness_3080.ps1`（node 路径解析）｜`config/tasks.yaml`(+`.example`)/`data/sched_tasks.py`（DevDriver 02:00→03:00）｜`validation/test_ensure_deck_fast.py`（新，6 项） | ★**根因**：`ensure()` 健康检查前**同步**跑 `ensure_harness.py`（:3080 守护，单步 **60s**）⇒ dev_auto 60s 超时；`restart_harness_3080.ps1` 默认 node 指向 **Administrator** 路径（本机不存在）⇒ 3080 "假重启"。修后：`--no-side` **0.2s**、全量 ensure **181.6s→0.8s**；重启 DETACHED；node 解析 `runtime\node\node.exe`；**3080 恢复 pid 14012/200**。DevDriver **02:00→03:00**（15:00 起约 16:14 结束；原 18:00 轮 74min）。守卫 **6/0**。 |
| ★R368（2026-11-18，业主「该任务能否提前执行，尽量减少占用 17:30 下班的时间」——AstockSync） | `config/tasks.yaml`(+`.example`)/`data/sched_tasks.py`（AstockSync 17:20→16:20、步骤去掉 valuation）｜新任务 `LWQuant-AstockValuation` 18:30（valuation）｜`scripts/install_tasks.py` 注册/改触发器｜`docs/因子数据需求清单.md` | ★**实测时长** 11-16 **31.6min** / 11-17 **35.7min**（moneyflow 16min + holders 15min，valuation 仅 3~4min）⇒ 17:20 起必跑到 17:52+。拆：长步骤 **16:20**（16:52 结束）、valuation **18:30**（baostock 当日数据 17:30 后才稳）。触发器实测 `16:20`/`18:30`；守卫 20/0 / 4/0 / 7/0 / 111/0。 |
| ★R367（2026-11-18，业主「加权结果…实战权重未生效（样本不足）…600 行里没有一行 live_eff>0」） | `deck/live_api.py`（`live_db_view` 透传 `live_state`/`weights_source`；`live_state.reason` 区分「配置关闭但样本已够」与「样本不足」）｜`data/build_market_kb.py`（`live_w` 默认 0→0.4）｜生产 `unified.db::evidence_weights.live_w`（UPDATE 0.4）｜`ui_v2/pages/data.html`（按 mode 三支 + 列出融合因子）｜`validation/test_live_weights.py`（新，5 项） | ★**两个独立缺陷**：① `live_w=0.0`（2026-10-04 默认值）；② `live_db_view` 不透传 `live_state` ⇒ 页面 `d.live_state` 恒 undefined，把「配置关闭」误报成「样本不足」。实测 `factor_agg` 按 alias 归并后 **3 个因子有样本**（`f_score` 55 / `bp` 30 / `drawdown60` 15，门槛 20）⇒ 样本够、是配置关了。修后 `mode=on`、`n_eff_pos=3`、融合：`drawdown60 #227→#160(30%)`、`bp #280→#171(40%)`、`f_score #322→#197(40%)`；页面生效时列出这三行并说明「前 30 仍可能由回测主导」。守卫 **5/0**。 |
| ★R366（2026-11-18，业主「另有两条与本轮无关的既有守卫红：B8…、B14…请继续优化处理」） | **仓外**注册表 `D:\华为家庭存储\DEEPSEEK\数据源软件\config\dshquant_map.yaml`（`minute_bar.assets` 移除未落地的 `data/minute/index`；`finance.writers` 补 `data/fetch_finance_em.py`；`dividend.writers` 补 `data/build_dividend_mootdx.py`） | ★**B8**：该资产目录本就不存在（本机无同花顺 history，`--index` 无法落地，且无消费方）⇒ 登记必须是 Test-Path 通过的真实路径，移除而非造假空目录。★**B14**：R350/R354/R356 新增的 2 个写入器漏登，`refill` 20 条通道里 4 条指向未登记脚本 ⇒ 按域补登。实测 `test_source_registry_parity` **17/2 → 19/0**（B8 路径型 105 条全存在、B14 未登记=无、B11 38 端点 404=无）。 |
| ★R365（2026-11-18，业主「请修复优化该日志中存在的诸如跳过、未安装、未配置等问题」） | `data/fetcher_tushare.py`（`token_configured()` + `TUSHARE_TOKEN`/`TUSHARE_API_URL` 环境变量）｜`data/fetcher_tushare_backup.py`（env 备用源）｜`data/moneyflow_verify.py`（本地 `moneyflow.db` 优先 + 未配置静默）｜`factors/opportunities/scan.py`（本地估值降级不再打「未配置」）｜`data/fetcher_hist_mv.py`（无 token 明确一行、rc=0）｜`dev_auto.py`（`_skip_missing` 静默、Tushare 步静默跳过、`--status` 能力行）｜`validation/test_optional_sources.py`（新，8 项） | ★**现场**：DevDriver 日志里出现 `跳过（本安装未含模块 dashboard.py…）`、`Tushare 市值增量: 无输出`、`[估值源] 未配置 … 降级`、`[资金验证] mf 接口失败…未配置 Tushare token`。根因 = 本安装 `params.yaml` 为最小配置（token 只有占位符 `<your-config>`），这些能力本就走本地降级，却被逐条打成"问题"。修法：① `token_configured()` 统一判定 + `TUSHARE_TOKEN` 环境变量可随时启用；② 资金验证**本地优先**（`moneyflow.db::moneyflow_daily` 14,950,286 行；实测 600519 主力净流入 **2.20 亿**）；③ 估值本地近似（3426 只）不再打「未配置」；④ `fetcher_hist_mv --one` 无 token ⇒ rc=0 + 一行「未启用」；⑤ 私有生成器缺失**完全静默**，诊断放 `dev_auto --status`（「Tushare 精确源: ⚪ 未接入（可选；本地替代）」）。守卫 **8/0**。 |
| ★R364（2026-11-18，业主「部分弹窗任务弹出后，弹窗不显示任何内容」） | `data/task_run.py`（启动行 + 心跳文本 + 心跳同步落日志；`heartbeat_sec` 60→10）｜`data/task_runs.py`（默认 10）｜`config/task_console.yaml`(+`.example`)（10s）｜`scripts/pipeline_watcher.py`（`_run` 改走 `task_launch.py`，不再从无控制台 watcher 直起 python 造空白窗口）｜`validation/test_task_launch.py`（+B3/E2） | ★**现场（UIA 实测）**：窗口一直只有横幅 —— `StockBasic` 196s / `MinuteBackfill` 41s / `Moneyflow` 13s / `SwIndustry` 33s 整轮**零行输出**；原心跳 60s，首行前窗口看起来"什么都没有"。修法：子进程启动即打一行「子进程已启动 pid=… · 脚本无输出时每 10s 一行心跳」，之后每 10s 一行「运行中 Ns（脚本暂未输出新行）」，并**同步写入运行日志**；`pipeline_watcher._run` 从「直起 script + capture_output」改为走 `task_launch`（隐藏类 pythonw 无窗口、可见类新控制台有内容）。实测 `SwIndustry` 窗口在 1s 即出现启动行+心跳；守卫 `test_task_launch` **16/0**、`test_task_console_config` 111/0、`test_task_run_console` 17/0。 |
| ★R363（2026-11-18，业主「"因子全量回测（factor_backtest · top20% → T+1 · 前 30）暂无回测数据（factor_backtest 当前为空表）" 请修复优化」） | `data/build_factor_backtest_db.py`（数据日「行内 date 优先、文件名兜底」+ `_norm_date/_date_from_name/_date_of`）｜`deck/live_api.py`（hint 改为 dev_auto 每 4h，不再谎称日链内置）｜`ui_v2/pages/data.html`（空态三态：缺表/0 行/有行无样本 + 标题显示因子数与更新时间）｜`validation/test_factor_backtest_chain.py`（新，7 项） | ★**现场**：`unified.db` 里**根本没有 `factor_backtest` 表**（不是空表）；产出者直接打印「无 daily_scores 数据」；真因 = 发布器 `daily_*.csv` 表头**没有 date 列**（数据日在文件名 `daily_<数据日8位>_<时间戳>.csv` 里），旧实现硬性要求 date 列 ⇒ 72 个文件全跳过。修复后：`daily_scores 13795 行 × 12 因子 × 27 天 / T+1 样本 149932` ⇒ **12 因子入库**（`lowvol/…/turn_mid_prox`，date_range `2026-09-14~2026-11-17`）；页面 `n=12`、`updated` 可见，缺表时显示可执行 hint 而不是「当前为空表」。守卫 **7/0**。 |
| ★R362（2026-11-18，业主「"数据源健康 … 1 项滞后：audit …" 请修复优化」） | `deck/system_live.py`（`_api_health` 补 label/producer/age_txt/stale_txt + `_fmt_age_h` + 新 `dev_auto_state()`）｜`deck/live_api.py`（portal_dash 下发 `dev_auto`）｜`ui_v2/pages/portal.html`（健康项带天数/产出者 + 熔断横幅 + 脚注分节奏）｜`validation/test_data_health_card.py`（新，9 项） | ★**现场**：`report/data_audit_report_*.json` 最新 = **2026-11-10 19:23**（8 天未更新）；`logs/breaker_state.json` `breaker=true @ 2026-11-07 15:37「本轮运行超时」`；DevDriver 每 4h 的日志**只有**「熔断中，本轮跳过」；卡片却只写「1 项滞后：audit」（无天数/产出者/恢复命令）。修法：① `dev_auto.py --reset`（12:23 复核 Ready）+ `risk/data_audit.py --quick`（健康度 **85.3**、FAIL 0、闸门放行）⇒ `stale_count` **1 → 0**；② 卡片逐项显示「审计报告（8.1 天未更新）· 产出：dev_auto 每 4h」，熔断时显示原因/天数/`--reset`；③ 守卫 **9/0**，含 ★D2 运营闸门（dev_auto 熔断 >1 天报红）。 |
| ★R361（2026-11-18，业主「DSHQuant 程序中几秒内闪现在屏幕又闪退屏幕的任务，不在前端显示，直接在后台执行即可，减少对其他工作的打扰。其他正常任务含 python 正常在屏幕中出现，并在对话框中显示每一步的执行情况。」） | `data/task_launch.py`（新：pythonw 零窗口启动器）｜`data/task_run.py`（步骤时间线 + 控制台 UTF-8 代码页）｜`scripts/install_tasks.py`（隐藏类动作 = pythonw；`--only` 支持逗号多任务）｜`config/task_console.yaml`(+`.example`)（`console.live_steps_max` + `detail` + `api.detail_path`）｜`deck/live_api.py`（`live_task_detail` / `_read_text_tail` / `detail_api`）｜`deck/deck_server.py`（新路由）｜`ui_v2/pages/data.html`（任务详情弹窗）｜`ui_v2/pages/control.html`（「任务运行（后台）」条）｜`validation/test_task_launch.py`（新，14 项）｜`test_task_console_config.py`（+C13 + 键消费） | ★**实测现场**：`LWQuant-PlanMonitor`（每 3 分钟）10:42:02 在桌面弹 Windows Terminal 标签、10:42:05 消失；根因 = 计划任务动作是 `.cmd` ⇒ 控制台在 Python 启动**之前**就已创建，而本机「Windows Terminal 为默认终端」下 `SW_HIDE` 对标签页**不生效**（隐藏类任务的标题一直在可见窗口列表里更新到退出）。修法：5 个隐藏类任务（DeckGuard/BreakoutMon/PlanMonitor/ChangesMon/DailyRetry）的计划任务动作改注册为 `pythonw.exe data/task_launch.py --task <名>`（GUI 子系统 ⇒ **第一毫秒就没有控制台**）；可见任务（含 python 数据任务）**保持 `.cmd`**（控制台横幅/标题/逐行输出与改造前一致）。实测（11:06）：`schtasks /Run PlanMonitor` 前后 **前台窗口与 WT 标题零变化**（用同一动作建的一次性测试任务同样零变化），`--status` 路径失效 **0**。步骤可见性：`task_run` 的 live JSON 增**步骤时间线**（`▶` 进入 / `✓`·`✗` 结束 + 时刻 + 耗时）；新增只读 `GET /api/live/task_detail`（步骤 + 最近一次 + 日志尾）；「数据→任务」每行加「详情」按钮 ⇒ 弹窗逐行显示**每一步** + 最近输出（3s 刷新）；「控制」页「运行过程」上方加「任务运行（后台）」条（5s 轮询，隐藏任务跑到第几步一屏可见）。守卫 `test_task_launch` **14/0**、`test_task_console_config` **111/0**、`test_task_registry_parity` 20/0、`test_console_windows` 6/0；回退点：33 份任务 XML 存 `_tmp/task_xml_backup_r361_20261118/`（`schtasks /Create /XML` 即可恢复）。 |
| ★R360b（2026-10-23，业主「另外，python也存在同样的问题」） | `CNEquity/serve_cne.ps1`（WMI `Create` 加 `Win32_ProcessStartup.ShowWindow=0`）｜ `CNEquity/build_lake.ps1`（两处 `cmd /c … >> log 2>&1` 同样处理）｜ `validation/test_console_windows.py`（新，6 项） | ★**同一类缺陷的第二种形态：自动启动的 python 服务窗口也是全空的**。现场：`HKCU\Run\CNEquity-Console` → `powershell -WindowStyle Hidden -File CNEquity\serve_cne.ps1 -Watch` → `([wmiclass]'Win32_Process').Create('cmd /c "python … >> logs_serve.txt 2>&1"')` ⇒ **WMI 给控制台程序新建可见窗口**、而输出已被 `>>` 重定向走 ⇒ 屏幕上只剩一个**全空黑框**，且 24h 常驻（实测 pid 12176/cmd + 492/python，标题 `C:\Windows\system32\cmd.exe`，内容空，08:30:34 起）。修法：`Win32_ProcessStartup.ShowWindow = 0`（本仓先例 `deck/start_deck_detached.ps1`，实测 `MainWindowHandle=0`）⇒ 不创建可见窗口；要了解它在干什么看 `CNEquity\logs_serve.txt` / `http://127.0.0.1:8790/`。**已就地重启验证**：新 PID 3348、`/api/health` **200**、枚举可见窗口 = **0 个 python/cmd/powershell**；旧空框（12176/492）已结束。守卫 `test_console_windows` **6/0**（A1 判定器三条样本 / A2 反证裸 Create / A3 三个真实脚本无裸 Create / **A5 反证：删掉 `$si.ShowWindow = 0` 必须报红** / A4 31 个任务启动器全走 `data/task_run.py`） |
| ★R360（2026-10-23，业主「任务自动弹出cmd只显示任务框，但不显示对应的内容，请修复优化，以便了解进行了什么任务，下载了什么数据，到什么进度了」） | `data/task_run.py`（流式输出 + 抬头/结尾横幅 + 窗口标题 + `logs/task_live/<名>.json` + `console_plan()`）｜ `data/task_runs.py`（`DEFAULT_CONFIG.console`）｜ `config/task_console.yaml`(+`.example`)（新 `console` 段）｜ `deck/live_api.py`（`_tk_live` + 逐行 `live`/`live_text`）｜ `ui_v2/pages/data.html`（`.tk-live` + `r.live_text`）｜ `validation/test_task_run_console.py`（新，17 项）｜ `validation/test_task_console_config.py`（+2 契约字段 + console 键消费） | ★**「弹窗只有框、没有内容」= 两条根因同时成立**：① 计划任务以 `InteractiveToken`/`Hidden=false` 拉起 `.cmd` ⇒ 每个任务都在桌面弹 cmd 窗口（`LWQuant-PlanMonitor` 每 3 分钟、`ChangesMon` 每 5 分钟）；② 包装器旧实现 `subprocess.run(capture_output=True)` 把子进程输出**全截在内存里**、退出才一次性转发 ⇒ 窗口整个运行期间**空白**（DailyPipeline 实测 48 分钟窗口就空白 48 分钟），退出瞬间吐完又关闭。修法五条：ⓐ **逐行流式**（读线程 + 队列，行一到就 `_forward` 上屏 + 逐行 `flush` 落盘；`-u`/`PYTHONUNBUFFERED=1` 防管道块缓冲）+ 混合编码仍逐行自解；ⓑ **抬头/结尾横幅**（任务名/来源/脚本/参数/开始时刻/pid/窗口显隐原因/日志路径/rc/用时/完成·失败步数）+ **窗口标题**实时「任务名 · 已用时 · 第几步」；ⓒ 运行中进度落盘 `logs/task_live/<任务名>.json`（step/text/last_line/elapsed）⇒「任务」页逐行 `▶ 运行中 3m12s · 第 7 步：资金流向看板（资金页）`（`_tk_live` 有新鲜度门控：超过 `10×live_sec` 未刷新 ⇒ 不给假的"进行中"）；ⓓ `console.mode=auto` 按 `schedule.kind` 给窗口分档 —— **`minute`（3/5/30 分钟一次的秒级巡检）默认隐藏**（只留台账+日志+页面），**`daily`/`hourly`（真在下载数据的）显示**；隐藏用 `ShowWindow(GetConsoleWindow(), SW_HIDE)`，不改已注册计划任务、不需管理员；ⓔ 超时改**杀进程树**（`taskkill /T`，venv 的 re-exec 不再留孤儿）且 timeout 尾巴不再丢掉被杀前的输出。实测：`test_task_run_console` **17/0**（首行 0.20s 到达 / 总时长 2.43s ⇒ 流式；运行中 live json phase=start、日志已有首行；hidden 模式 rc=0）；`test_task_console_config` **110/0** |
| ★R356（2026-10-17，业主「目前仍有数据集没有更新到最新，请核实并修复优化」） | `data/daily_pipeline.py`（新增「交易日历维护（bars 派生 → 今天）」，紧跟日线增量、soft）｜ `data/fetch_finance_em.py`（`--table ts`：东财三表+股本批量写 `financials_ts`，PIT 保护只记 `financials_ts_revision`）｜ `data/fetch_events_akshare.py`（`fetch_gdhs(since, recent=2)`：披露期内重拉，不再「有行就跳过」）｜ `config/data_coverage.yaml`(+`.example`)（`refill.finance_ts` 改指 `--table ts`）｜ `validation/test_trade_calendar_sync.py`（新）｜ `validation/test_downloader_fixes_A.py`（+A11） | ★**根因是「维护器存在但从未被调度」**：`trading_calendar` 只有 `data/migration/m06_base.py` 一次性写过，`data/backfill_trading_calendar.py` 早就存在却零调用 ⇒ 表冻在 2026-10-08 ⇒ `latest_closed_trade_date()` 恒返那天 ⇒ `consensus_snap` 永远「快照已存在 → 跳过」（补下载多少轮都不动）。修后 `consensus_snap` 到 **2026-10-16**、`financials_ts` 到 **2026-09-30**、`gdhs` Q3 由 2 行→**710 行**；矩阵 `fresh=18 lag=0`（两个 `na` 是 `heat_mode:none` 的设计）。守卫：A 组 **+A11（15 条）**、新增 R356 组 **10/0** |
| ★R355（2026-10-17，业主「经过多轮“一键补下载”但是状态没有任何变化」） | `data/build_lake_matrix.py`（`_expected_boundary`/`_expect_of`/`_settle_row`/`_report_lag_days` + `_envelope` 叠加 allowed）｜ `config/data_coverage.yaml`(+`.example`)（`expectation.report_lag_days` + `overrides`）｜ `deck/live_api.py`（`_matrix_rebuild_async`/`_matrix_build_state`/`_matrix_watch` + 批次与单项触发 + `refill_batch.matrix`）｜ `ui_v2/pages/data.html`（披露期内解释 + 矩阵三档文案 + `_mxRunning` 续轮询） | `test_lake_overview_config.py`（**+A20-A25 / +B21-B24**：矩阵重建触发点与两份 yaml expectation 的真实源码篡改反证 + 正证）**40→50**；`test_downloader_fixes_A.py`（**+A10**：闰年/期望水位/三档判定/两级覆盖/静态接线/矩阵 json 7/7 带 expect）⇒ A 组 0 失败 |
| ★R354（2026-10-17，业主「finance_report / quality 仍显示仍在后台跑（未算失败）」） | `data/fetch_finance_em.py`（**新**：东财 `RPT_F10_FINANCE_MAINFINADATA` 批量源）｜ `data/finance_calc.py`（`quarter_end_period` / `expected_period`）｜ `data/fetch_quality.py`（`incremental_jobs`）｜ `data/fetcher_finance.py`（`behind_codes`）｜ `config/data_coverage.yaml`(+`.example`)（两通道改指）｜ `data/migration/gen_provenance.py` ｜ `数据源软件/config/dshquant_map.yaml`（domain `finance` 补登） | `test_downloader_fixes_A.py`（**+A9**：期望期/增量选票纯函数、写入器静态契约与行映射、库内「带后缀 0 行」+ 窗口各期 ≥5,000 行、通道改指与 `.example` 逐字一致）⇒ A 组 0 失败；`test_source_registry_parity` 19/0 |
| ★R353（2026-10-17，业主「请修复优化遗留问题」：① 23:35 补跑器自然首班 ② 「本夜已补跑 N 次」角标 ③ 日链与独立任务去重） | `scripts/daily_retry.py`（每次运行都落 `outcome`）｜ `data/daily_pipeline.py`（`_dedup_task`/`_dedup_hit` + `dedup_steps`）｜ `config/params.yaml(+.example)`（`data.daily_pipeline.dedup` 九对）｜ `config/task_console.yaml(+.example)`（`retry_badge` 六套文案 × 四档配色）｜ `deck/live_api.py`（`_retry_badge` + 逐行 `retry_note`）｜ `ui_v2/pages/data.html`（`.tk-badge` + 逐行小字）｜ `test_downloader_fixes_A.py`（+A8）｜ `test_task_console_config.py`（+J1–J17）｜ `test_task_registry_parity.py`（+B15/B15b/B15c） | ① 23:35 首班实测 `rc=0`「无需补跑」（`Next 2026/10/17 0:35`）；② 角标真机实测（合成 `pending` n=2，查完复原真实 `done`）「本夜已补跑 2/3 次 · 仍未完整成功…」+ 两行 `retry_note`；③ 去重九对（**`rc=6` 不算成功**、窗口 12h 而非日历日），实测命中不起子进程 / 太旧真的跑；守卫：A 组 **0 失败**、`test_task_console_config` **110/0**、`test_task_registry_parity` **20/0**、页面内联 JS `node --check` rc=0 |
| ★R352（2026-10-16，业主「多日、多次显示错误，能否有优化方案，一次性修复优化，确保后续不出现相关问题」） | `scripts/daily_retry.py`（新）｜ `config/tasks.yaml` ｜ `config/params.yaml`(+`.example`) ｜ `config/task_console.yaml`(+`.example`) ｜ `data/daily_pipeline.py` ｜ `test_downloader_fixes_A.py`（+A7、★A1-c/A6 探针日志隔离）｜ `test_task_registry_parity.py`（+B11-B14b） | ★**「跑过但没成」必须自动补跑，且补跑决策不得读被探针污染的运行记录**：① 现场 = `LWQuant-DailyPipeline` 多日「本日跑过但没成功」，真身 = P11 `rc=6`「到达本轮预算（部分完成，下轮继续）」+ 两个派生步（看板/红绿灯）只在四个手动重任务抢同一块 NAS 时超时，而前一日同样三步只要 25s/45s/1s ⇒ **慢性失败 = 1 步重复 + 2 个派生步争用即死**（10-16 18:51→21:24:29 `rc=1` 9,197.7s；当晚 21:29→22:28 手动 `rc=0`）；② **新 `scripts/daily_retry.py`**：读 `logs/pipeline_run_latest.json` 判 `done/skip/wait/retry`（三类失败字段全空才 done；周末 skipped 退 0；链在跑 ⇒ 让位退 0），否则经 `data/task_run.py --source retry --timeout 9000` **重跑整链**，同夜上限 3 次（`_night_id` 跨零点归一夜，计数 `logs/daily_retry_state.json`），达上限退 1「等人工」；新任务 `LWQuant-DailyRetry`（`schedule.kind: minute` ⇒ `/SC DAILY /ST 22:35 /RI 60 /DU 08:00` + `catchup: true`，提权安装实测 `elevated_exit=0`）；③ **证据卫生**：`_incoherent()`（与自身时长自相矛盾 / `__` 前缀步骤名 / reason 含探针 ⇒ 不可信）+ `_pick_credible()`（回溯最近可信记录）—— 现场抓到守卫自身写生产证据（`test_downloader_fixes_A.py` A1-c 只换 `dp.BASE`、A6 换 `LOG_DIR`/`LOG_FILE` 漏 `_LOG_FP`，写出 `dur=12.9s` 却自称「超时 >14400s」的 34 步假失败）⇒ A1-c/A6 三件套隔离 + 新 `_t_a7_isolated` 包装器；④ **step_policy**（`config/params.yaml::data.daily_pipeline.step_policy`）：`tolerate_exit: [2]` ⇒ `⊘ 跳过（设计内）`/`SKIPPED_STEPS`（`日线增量` rc=2 未到收盘不再判红）；`soft: true` ⇒ 只告警 + `soft_failed_steps`、**不判整天失败**（判据 = 派生件且另有独立兜底任务；`资金流向看板（资金页）` 故意不进 soft）；⑤ 实测：A 组「全部通过（0 失败 / 16.9s）」、parity **12→17**（B11-B14b 含反证）、`test_task_console_config` 93/0、`test_config_template_coverage` 4/0、`test_lake_overview_config` 40/0；⑥ 收尾两件 = ⓐ 修掉一个**真副作用缺陷**：`scripts/install_tasks.py::_build_create` 原在 kind 校验（末尾 `else: raise`）**之前**就调 `_launcher(t)`，而 `_launcher` **会写盘** ⇒ B13 那条反证用例真地落盘 `config/task_launchers/__r352_nope__.cmd`（502 B）⇒ **下一轮** B1「tasks.yaml 名字集 == 启动器文件名集」报红（首轮 16/0 只因 B1 先于 B13 执行）⇒ 校验**上移到落盘之前** + 新增 **B13b**（反证后不得留下垃圾启动器）钉死；ⓑ 计划任务真链路实测 `schtasks /Run /TN LWQuant-DailyRetry` ⇒ `Last Result 0`、台账 `LWQuant-DailyRetry rc=0 source=scheduled`、`Next Run Time` 仍 `23:35`（窗口未扰动）、**未生成** `logs/daily_retry_state.json`（未补跑 ⇒ 不计次） |
| ★R351（2026-10-16，业主「三条都打；配 Tushare token，或把 data/fetch_quality.py 的季度改成动态皆可」） | `data/daily_pipeline.py` ｜ `config/params.yaml`(+`.example`) ｜ `data/fetch_quality.py` ｜ `config/data_coverage.yaml`(+`.example`) ｜ `deck/live_api.py` ｜ `ui_v2/pages/data.html` ｜ `test_downloader_fixes_A.py`（+A6）｜ `test_lake_overview_config.py`（+A16-A19 / B19-B20） | ★**计划管道「慢≠坏」与「部分完成≠失败」＋ quality 通道免 token 且窗口随日期滚动**：① 现场 = `LWQuant-DailyPipeline` 跑 **9,197.7s / rc=1**，三步判失败（`个股资金流日更` P11 `rc=6` 自报"到达本轮时限 --max-seconds=4200s（部分完成，下轮继续）" 4,295s、`资金流向看板（资金页）` >1800s、`择时红绿灯` >120s），而**前一日同样三步只要 25s/45s/1s** ⇒ 根因是 18:57 起 4 个手动重任务（AuctionSignal 2,347.5s / AstockSync 2,503.9s / FactorLifecycle 1,884.3s / MinuteBackfill 502.1s）与管道**抢同一块 NAS 盘面**；修法两条（都不改业务口径）= ① **抗争用**：`main()` 开头 `probe_contention()` 扫 `logs/task_runs/*.lock` 里 pid 仍存活的持有者 ⇒ 本轮所有步骤超时 `×data.daily_pipeline.contention_multiplier`（默认 2.0），并写进日志与运行记录（`contention{n,names,timeout_multiplier,probed}`）⇒ 事后能解释"今天为什么慢"；② **设计内部分完成**：`run_step(..., partial_exit=(6,))` ⇒ 记 `PARTIAL_STEPS`、`ok=True`、**不进** `FAILED_STEPS`（`rc=7 --fail-limit` 仍是真失败，刻意不列入）⇒ 单轮预算不再把整条日链判红；③ `data/fetch_quality.py` **窗口动态化**（`rolling_quarters()`：末季=上一完整季度，`data.quality.quarters_back=6`；原写死 `2025Q1~2026Q2` ⇒ 只能刷新、**无法推进水位**）＋ **续传/失败文件名带窗口指纹 `QSIG`**（旧固定名按"行=code"记完成，换窗口会把所有 code **静默跳过**）＋ 退出码 **0/6/7**（原恒 `return 0`）＋ refill 的 `quality` 通道由 `data/fetch_quality_tushare.py` 改指免 token 的 `data/fetch_quality.py`（baostock 三接口，不再需要 `data.tushare_token`）；实测 `--show-window` ⇒ `2025Q2…2026Q3（6 季）｜续传 quality_progress_a2a862bd.txt`、`--dry-run --limit 3` ⇒ 均 login success / `statDate=2026-06-30` / rc=0；④ 一键补下载队列**终止状态分四档**（`done` rc=0 / `partial` rc=6 下轮续传 / `still_running` 等待窗口内没结束或锁释放但台账无结束记录 / `failed` rc∉(0,6)）—— 修掉 R350 现场把「仍在后台跑」的 `finance_report`（`rc=None · wait_s=1801.9`）并进 `failed` 桶的语义缺陷，页面同步渲染 `◐ 部分完成` 与 `仍在后台跑`） |
| ★R350（2026-10-16，业主「请修复优化遗留项」：`dividend` 按设计显示「不可补」＋ `AGENTS.md` 指针停在 10-10） | `data/build_dividend_mootdx.py`（新）｜ `config/data_coverage.yaml`(+`.example`) ｜ `数据源软件/config/dshquant_map.yaml` ｜ `test_docs_index.py`（+A3/B4/B5）｜ `test_source_registry_parity.py`（+B14/B15）｜ `AGENTS.md` ｜ `docs/改造完成记录_20261016.md` | ★**「页面说不可补」⇒ 真能补 ＋ 「指针不漂移」上守卫**：① 遗留项定性 —— 既有两条说法都错（仓外工具 `_tools/mootdx_fill/build_dividend.py` 硬编码 `D:\DEEPSEEK\DSHQuant` 而该路径**不存在**；`data/fetch_events_akshare.py::fetch_dividend()`(L278) 写的是**另一张表 `dividend_cash`**(L294/L338)）⇒ `dividend` 表确实无仓内写入器，「不可补」曾是真实结论；② 新增 `data/build_dividend_mootdx.py`（通达信 `xdxr`；**只增不改** `ON CONFLICT(code,date,category) DO UPDATE SET col=COALESCE(excluded.col,旧值)`、**防前视**默认丢弃未来事件日、`dividend_cash` 不归它管、退出码 6/7）⇒ 全市场 **5,906 只 / 167.8 s** / 成功 5,559·空 347·失败 0 / 事件 187,398 行 ⇒ `dividend` **177,795 → 187,400 行**、只数 5,219 → 5,559、水位 **2026-09-21 → 2026-10-16**，同期 `dividend_cash` 56,547 行未变；③ 接线 = `refill.dividend` 改 **cmd 通道**（+`.example` 同步）⇒ 页面「补下载 / 手动触发」直接可点、**无需重启 Deck**（`_refill_map()` 按 mtime 缓存）；真机 POST `ok=true channel=cmd`、二次 POST 被单飞锁拒、台账 `refill:dividend rc=0 dur_s=86.7`、日志 1,740 B、幂等 +0；④ 注册表补登 2 处（`dividend.writers` + `finance.writers += data/fetch_quality_tushare.py` —— 实测它是 20 条通道/17 个脚本里**唯一未登记**的）；⑤ 遗留项② = 指针 `20261010 → 20261016` ＋ 两条守卫**先报红再转绿**（`test_docs_index` **5 → 8**：B4 指针必须指向 `docs/` 下日期最大的记录，实测报出`指针=…20261010；最新=…20261016`；`test_source_registry_parity` **17 → 19**：B14/B15 refill 通道脚本必须是已登记 writers）|
| ★R346（2026-10-15，业主报障「LWQuant-DailyPipeline…本日到点没跑（1 个时点）请修复优化，确保明天能正常运行」） | `test_task_registry_parity.py`（+B7/B8/B9/B10）｜ `config/tasks.yaml` ｜ `scripts/install_tasks.py` ｜ `data/migration/p11_moneyflow.py` ｜ `config/task_console.yaml`(+`.example`) | ★**计划任务「从未启动」+ 日链内 90 分钟静默超时**：① 现场 = 手动运行确实在跑（锁 `LWQuant-DailyPipeline.lock` pid 10776，08:37:39 起）而 schtasks `LastTaskResult=267011`（**从未启动**）、`SWA=False`、Next 18:30 ⇒ 根因 1 = 本机某**用户态程序**每天约 07:3x 与 18:2x 各让机器睡眠一次（`Kernel-Power Id=187`「用户模式进程调用 SetSuspendState」＋`Id=42`「睡眠原因: Application API」；10-12→10-15 实测 6 次）⇒ 18:30 触发长期落空，而 `StartWhenAvailable=False` ⇒ **当天整条日链没跑**。修法 = `config/tasks.yaml` 增 `catchup: true`（`LWQuant-DailyPipeline`；`LWQuant-AdataHotRank` 因 desc 自述「快照式漏一天即永久缺口」一并开）＋ `scripts/install_tasks.py` 增 `_wants_catchup(t)`（config 优先、回落 `CRITICAL_SNAPSHOT_TASKS` 白名单）与 `WakeToRun` 开关（**默认不开**：`powercfg /query SCHEME_CURRENT SUB_SLEEP RTCWAKE` 实测 = 交流「仅限重要的唤醒计时器」/直流禁用 ⇒ 普通任务的唤醒计时器会被吞掉，声称能唤醒是假的）；提权 `--apply-settings` 后回读 = **SWA=True 7 个**（新增 DailyPipeline/AdataHotRank）、`Wake_true=0`、30 任务电池策略违规 **0**。★只给日链与快照任务开 catchup，**不给** 17:20–20:10 那批独立兜底任务（与日链内嵌步骤重叠，唤醒后并发写同一批库）。② 根因 2 = 日链「个股资金流日更」步（`data/daily_pipeline.py:352`，`timeout=5400`）10-14 实测 20:07:08 起跑、**日志中间一行进度都没有**、21:37:08 被外层硬砍、全链 22:17:38 `rc=1`：待补 ~5,904 只（增量闸门放行）＋ 当晚新浪侧成片 `RemoteDisconnected` ⇒ 每票最坏 `3×15s`+退避 ≈ 50s，而进度行 200 只才一条 ⇒ 外观就是「静默 90 分钟」。修法 = `data/migration/p11_moneyflow.py` 增 `--max-seconds`（默认 **5100s** = 85 分钟，**小于**外层 5400s ⇒ 自己收尾、不再被硬砍）、`--fail-limit`（默认 60，连续失败即**早停熔断**）、`--progress-every`（默认 50）与**诚实退出码 6/7**（`result_labels["6"]`/`["7"]`；manifest `status` 同步 `partial`/`failed`）。实测：时限路径 `--codes 000001,600519 --max-seconds 1` ⇒ **rc=6**；熔断路径（`HTTPS_PROXY` 指死端口）`--fail-limit 2` ⇒ **rc=7**。守卫 = `test_task_registry_parity.py` **8 → 12/12**（B7 `catchup` 被安装器认账 / B8 反证未登记任务不误判 / B9 脚本旗标齐备 / B10 6/7 文案齐备）；`test_task_console_config.py` **93/93**、`test_task_last_result.py` 7/7、`test_data_page_semantics.py` 13/13、`test_registry_chain.py` 10/10、`test_boundary_toc_count.py` 4/4、`test_docs_index.py` 5/5、`py_compile` rc=0 |
| ★R345（2026-10-14，业主报障「请修复尚未修复的三项」） | `test_task_console_config.py`（I 组 9 条）｜ `data/astock_skill.py` ｜ `data/fetch_tick_astock.py` ｜ `data/task_run.py` ｜ `data/task_runs.py` ｜ `config/task_console.yaml`(+`.example`) ｜ `deck/live_api.py` ｜ `ui_v2/pages/data.html` ｜ `scripts/install_tasks.py` | ★**「rc=0 但什么也没做成」不该显示成功 + 计划任务运行没有输出文件**：三项 = ① `LWQuant-TickCollect` 十只全 `[FAIL] ModuleNotFoundError: No module named 'datasource_fallback'` 却 `rc=0`（页面只写「成功（rc=0）」，那一夜取数链坏了没人看得见）；根因 = `data/astock_skill.py::load()` exec 的提取码里保留着 SKILL.md 用法块的示例 import，而技能目录（`C:\Users\Administrator\.dsh\skills\a-stock-data`，DSH_HOME 优先）**不在 `sys.path`** ⇒ 新增 `_ensure_skill_importable()`（幂等 `sys.path.insert`）+ `_ensure_datasource_root()`（`DSHQ_DATASOURCE_ROOT` 兜底指向仓外同级「数据源软件」）；真跑 `tencent_ticks` 4762 行、TickCollect 10 只 / **45,691 行 / 339.6 s / rc=0**。② 结果码之外的**第二档**语义 `last_result.degraded`（`fail_marker` 计数 ≥ `min_fail` ⇒ 结果改「成功（部分失败）」+ 渲染原因 + 页面琥珀 `tk-warn`；干净输出不降档）+ `data/fetch_tick_astock.py` 全失败改 `return 4`（`result_labels["4"]`）。③ **计划任务/watcher 运行没有 stdout 落盘文件**（只有页面手动触发才有）⇒ `data/task_run.py` 每条运行落 `logs/task_<source>_<name>_<ts>.log`（`DSQ_TASK_LOG` **且** `DSQ_TASK_LOG_REDIRECTED=1` 才只记账；只声明路径而不重定向的调用方，包装器**代写** —— ★2026-10-14 实测缺陷：只声明不重定向曾让台账记下一个并不存在的路径，页面 `last_log` 指向空气）（I9 反证）、台账 end 增 `log` 字段、`_tk_fail_reason` 回落时按 `last_result.log_scan` 去日志里找**真正的错误行**（`../` 越界 ⇒ 拒绝）。④ 网络类瞬时失败（`URLError [WinError 10054]`）配置驱动重试（`retry{enabled,max,delay_sec,markers}`；`rc=0`/业务错/次数用尽/`TimeoutExpired` 一律不重试）+ `scripts/install_tasks.py` 电源策略（所有任务 `StopIfGoingOnBatteries`/`DisallowStartIfOnBatteries` ⇒ `$false`；`LWQuant-MinuteBackfill` 入 `CRITICAL_SNAPSHOT_TASKS`）+ 新增 `--apply-settings`（只改已注册任务的 `Settings`、**不重建** ⇒ 不重置 Last Run Time/Result）。守卫 **84 → 92 项 / FAIL 0**（I 组 8 条：配置齐备 / markers 清空反证 / 重试判据四向 / 端到端降档与不降档 / 日志取证与越界回落 / 包装器落盘 / 真跑两段 `===== attempt` / 页面接线）；`test_task_last_result.py` **6/1 红 → 7/0 绿**（本机四任务 schtasks 现为 267011）；`test_data_page_semantics.py` 13/0、`test_task_registry_parity.py` 8/0 |
| ★R344（2026-10-13，业主报障「『任务』页 LWQuant-DevDriver 显示：`2026-10-13 18:22:15 任务被终止（rc=1073807364）· 计划 · ⚠ 已超过刷新窗口 日志末行：Deck 守护: [18:00:03] Deck 守护: 健康 本日跑过但没成功（1 个时点）`」） | `test_task_console_config.py`（H 组 12 条）｜ `test_data_page_semantics.py`（+1 条内容指纹）｜ `deck/live_api.py` ｜ `data/task_runs.py` ｜ `config/task_console.yaml`(+`.example`) ｜ `ui_v2/pages/data.html` | ★**「外部中断」≠「任务失败」**：实测根因＝18:22:20 有程序请求睡眠（Kernel-Power 187）→ 18:22:21 进入睡眠（Id 42，睡眠原因 Application API）→ 唤醒事件 107 带着**被冻住的钟**（18:22:24）→ 19:05:31 与硬件钟校时（+43 分钟）→ 19:05:35 电源疑难解答报「已从低功耗状态恢复」；同一秒 `LWQuant-StockBasic`/`LWQuant-MinuteBackfill` 也以同一 rc 被杀 ⇒ 三个进程是**被系统收回**（`0x40010004` = `DBG_TERMINATE_PROCESS`），不是任务自身 bug。五层修法：① `config/task_console.yaml` 新增 `progress.missed_interrupted_text` + `last_result.interrupt{codes/reason_text/power_hint/power_pair/power_sleep_only/power_request/today_text}` + 新顶层 `power_events{enabled/refresh_sec/fail_refresh_sec/lookback_min/window_min/timeout_sec/query_ids/kinds/wake_providers}`（`.example` 逐键同构）；② `data/task_runs.py` 新增 `interrupt_codes()`/`is_interrupt(rc)`，`summary()` 增 `failed_ext` 计数；③ `deck/live_api.py` 新增只读探针 `_tk_power_events()`（`Get-WinEvent -LogName System`，只取「时间+ID+提供程序」全 ASCII ⇒ 免疫控制台编码；第二问按 `ProviderName=Microsoft-Windows-Power-Troubleshooter` 取**真正的唤醒时刻**，否则 Id=107 的冻钟会把停摆算成 0 分钟）+ 纯函数 `_tk_power_phrase()`（取窗口内**最后一次**唤醒；无同期睡眠事件 ⇒ 空串，**绝不硬凑因果**）；④ `last_reason` 对中断码走 interrupt 文案并拼电源时间线，**取不到证据也不回落「日志末行」**；`missed_text` 三选一（今日失败**全部**是中断 ⇒「本日 N 个时点被系统中断…不是任务失败」）；⑤ `stale` 门控加 `not running`（业主现场正是「运行中」与「⚠ 已超过刷新窗口」并存）；行新增 `last_interrupt`（页面琥珀色 `.tk-warn`，与红色 `tk-fail` 区分）与 `interrupt_note`（**本日中断过的痕迹不因随后补跑成功、进度 100% 而消失**）。守卫 **84 项 / FAIL 0**（H 组 12 条：配置驱动的中断码判定 + 反证（清空 `codes` ⇒ 判定失效）+ 纯函数三向 + 端到端（真接口 + 临时台账：rc=1073807364 与对照 rc=1 带**同一段零信息量 tail**，必须分出两种说法）+ ⚠ 与 running 互斥 + 留痕与「已错过」去重 + 页面接线），`test_data_page_semantics.py` **13 项 / FAIL 0**（新增第 7 条内容指纹 `last_interrupt = bool((not last_ok) and _tr.is_interrupt(last_rc))`，并同步 stale 指纹为含 `not running` 的新串）|
| ★R340（2026-10-10，业主任务「检查『数据』各项功能，对存在的缺陷进行修复优化」） | `test_data_page_semantics.py`（新增）｜ `test_task_console_config.py`（+`deck/live_api.py` / `ui_v2/pages/data.html` / `test_stress_suites.py`） | ★**一页五 Tab 的跨端口径**：① **「上游按规矩没数据」（`explained`）同一条判据必须落在 `runState`/`issueOf`/`counts`/`healthOf`/`badArr` 五个判定点**——修复前只有 3 个 ⇒ `minute_bar`（status=ok / empty / explained「无需回填」）**一个域把 14 个数据源染成「有失败/空响应」**（实测 20 红 → 6 红），质量页「失败/空响应」4 条 → 3 条；② **「任务」页三修（D16/D17/D18）**——★D16 宽限期是「未到点」与「到点没跑」的唯一分界（等待期内 `missed`/`missed_text` 必须为空，越期后必须转「已错过」，实测 `FactorPoolPublish` 19:50 / `FactorCorr` 19:55 在 20:01 两者同时成立）、★D17 计划任务回读**「跑过但失败」不算完成**（`AdataHotRank` rc=1 曾被判「已完成 100%」；三向 result=1/0/267009）、★D18 ⚠「已超过刷新窗口」**必须与 missed 同尺**（固定 2h 窗口对日更任务误报，实测 18/30 → 11/30 且残留全部 `missed>0`）；③ **因子实战库** `liveAllNull` 必须覆盖「`live_eff` 全为 0」（600 行实测：`live_metric` 仅 4 行非空、`live_eff>0` 0 行 ⇒ 修复前"尚未发生融合"的提示被吞）；④ ★**本机无 node ⇒ 用真 V8（`py-mini-racer`）编译 `ui_v2/pages/*.html` 全部内联脚本**做语法闸门（18 块）。新守卫 **13 项 / FAIL 0**（A 反证 5：篡改 `done_total`、篡改 stale 门控、抽掉 `live_eff` 条件、抽掉 `healthOf` 的 explained 优先判定、人为写坏的 JS 必须被 V8 报错）|
| ★Q1（2026-10-09 用户报障） | `test_code_normalization.py` | ★**代码写法归一**：报障「表格内前缀+6位代码 `sz920061` → 数据无法下载」。四组判据 = 纯函数判别力（含★反证：旧判据 `_old_prefix('920061')` 必须是错的）/ 配置驱动（`code_policy` + 存量归一清单）/ 代码挂钩（7 个修复点必须 import 单一事实来源）/ 数据实测（目标列前缀残留 0 行 + 6 张表 `s[hz]92xxxx` 零命中 + 北交所后缀式没被改坏）|
| ★R228 | `test_derived_freshness.py` | ★**衍生层新鲜度**（unified 链条断裂探测器）：衍生层与原始层日期差 ≤ 30 天 |
| ★R261 | `test_config_inventory.py` | ★**配置清单可发现性**：21 份 `*.yaml` 全部有 `.example` 或前 5 行 `#` 注释；`config/README.md` 存在；含 3 条 A0 反证 |
| ★R245 / R251 | `test_skills_mirror_parity.py` | ★**技能副本一致性**：上游（17 技能 / 191 文件）vs 两份镜像**整树 sha256**；含 3 条 A0 反证（★R251 由"只比 SKILL.md"扩展为整树 ⇒ 当场抓到 2 处代码漂移） |
| ★R339（2026-10-10，用户报障「DevDriver 已禁用」） | `test_dev_auto_breaker.py` ｜ `test_task_console_config.py`（+`../dev_auto.py` / `config/task_console.yaml` / `deck/live_api.py` / `ui_v2/pages/data.html`） | ★**熔断不该把计划任务「禁用」掉 + 「已禁用」行要说清原因**：报障「"LWQuant-DevDriver已禁用"请修复优化。」四条根因 = ① **`/Disable` 是单程票**（非提权 `/Enable` 必被拒 rc=1 `Access is denied`，`--reset` 也救不回调度）；② **写后读延迟把成功报成失败**（`C:\Windows\System32\Tasks\LWQuant-DevDriver` mtime = 熔断同一秒 = `/Disable` 真生效，但单次复核读回旧态 ⇒ 状态文件 `disable_ok:false`、日志「禁用失败…请手动确认」）；③ **60 分钟预算在轮末检查** ⇒ 误杀**已跑完**的轮次（实测轮次 29–70 分钟、最长 ~102 分钟）；④ 页面只有一条通用 `disabled_hint`，说不出「为什么被禁用」。修法五层：① `../dev_auto.py` 状态**只认 `Status\|状态\|模式` 字段值**（`_status_field`/`_state_is_disabled`，读不到就 `unknown` 并 log，不猜 enabled）+ `_set_task_rc` 落 `write_rc` + **`_confirm_task_state(target, budget=10.0)` 写后复核重试** + `_set_breaker` 重写（`BREAKER_DISABLE_TASK=False` **默认不禁用任务**）+ `RUN_TIMEOUT_MIN` 60→**150** 且改为**连续 `RUN_TIMEOUT_STRIKES=2` 轮**超预算才熔断 + 第 8.68 步整合库 `timeout=120→1200`（实测 484–769s，旧值让**每一轮**都记超时失败）；② `config/task_console.yaml` 新增 `display.breaker_state`/`breaker_task`/`disabled_reason_text`/`disabled_fix_text`（`.example` 逐键同构）；③ `deck/live_api.py::live_task_console()` 逐行下发 `disabled_reason`/`disabled_fix` + 顶层 `breaker{on,task,at,reason}`；④ `ui_v2/pages/data.html` 行内写出「为什么被禁用」+ `tkDisTip()`（★页面文本**禁带 `LWQuant-` 前缀**，否则 B9 报红）；⑤ 熔断残标已备份后清除（`logs/STOP.md.bak_20261010_121222`、`logs/breaker_state.json.bak_20261010_121222`）⇒ 业主以管理员跑「一键修复_计划任务与巡检.cmd」重新启用后循环即刻恢复，**无需再 `--reset`**。守卫：`test_dev_auto_breaker.py` **21 → 34 项 / FAIL 0**（A7 中文「模式: 已禁用」、A8 反证 `/V` 块内 `Idle Time: Disabled`、A9 读不到字段 ⇒ unknown、C4b/C7 写后复核、D1–D6 熔断语义、E1–E6 预算/超时口径/复核重试）；`test_task_console_config.py` **68 → 69 项 / FAIL 0**（新增 **D15** 端到端：`breaker_state` 指向临时熔断文件 + 打桩 `probe_state` ⇒ 被禁用行的 `disabled_reason` 含「熔断暂停」+时间+原因、`disabled_fix` 含 `/Enable`+`--reset`、顶层 `breaker.on=true`）；真机复核 `_tmp/probe_r339_live.py`（只读）⇒ DevDriver 行 `disabled_reason='熔断暂停（2026-10-10 11:09:18 触发：本轮运行超时（>60 分钟））—— 自动巡检已停，不会继续跑下一轮'` |
| ★R338（2026-10-10，用户报障 DailyPipeline 行） | `test_task_console_config.py`（+`data/task_run.py` / `deck/live_api.py` / `ui_v2/pages/data.html`） | ★**「最近一次」失败原因的人话化 + 「已错过」口径**：报障「失败（rc=1） · 手动：原样输出：[…] 运行记录: status=failed … f 本日错过 1 个时点」三处毛病 = ① 同一段原因被渲染**两遍**（接口把 `last_reason` 拼进 `last_text`，页面又单独渲染一次）；② 未命中词典时透出**裸日志**且被切半截；③ 明明**跑过但失败**，却被写成"本日错过 N 个时点"。修法四层：① `data/task_run.py` 尾巴改**从尾部整段保留**（末段自超 300 字时取该段头部 299 字 + 「…」，步骤名不再被切半）；② `deck/live_api.py::_tk_run_record()` 解析生产者的 `运行记录: status=failed  reason=N 个步骤失败  failed_steps=…` ⇒ 「跑批有 N 个步骤失败：A、B…（明细见 logs/daily_pipeline_<日期>.log）」（名字超 4 个折成「等 N 个」，status≠failed 或读不出名字则**不猜**）；③ `last_text` 只留「结果（rc=） · 来源」（消除重复渲染）；④ 接口下发 `missed_text`，配置 `progress.missed_failed_text`/`missed_no_run_text` 两模板按今日是否有 failed 记录选，页面零硬编码。守卫 **G9/G9b/G10/G11 + D14**（真接口端到端：临时台账写一条今日 rc=1 的 `运行记录` 行 ⇒ `last_text='失败（rc=1） · 手动'`、`last_reason` 含 4 个步骤名与日志名、`missed_text='本日跑过但没成功（1 个时点）'`）⇒ **PASS 68 / FAIL 0**（★R339 后升至 69 项） |
| ★R337（2026-10-10，承接 R334 报障的最后一环） | `test_task_console_config.py`（+`data/task_runs.py` / `deck/live_api.py`） | ★**跨零点「最近一次」**：`GET /api/live/task_console` 在午夜后把昨晚 23:29 刚跑成功的任务写成「**尚未运行**」（实测 29/30 行）。根因=`summary()` 的 `last` **只聚今日** ⇒ 当日台账为空 ⇒ 回落到 `schtasks` 的 `1999/11/30 0:00:00` + `267011`（`SCHED_S_TASK_HAS_NOT_RUN`）哨兵。修法三层：① `data/task_runs.py::last_ends()` **跨日台账末条**（不受日期限制）；② `deck/live_api.py` 回落链 **今日台账 → 跨日台账 → schtasks**；③ `stale` 门控加 `due > 0 and not disabled`（否则凌晨每行都挂「⚠ 已超过刷新窗口」）。守卫 **D12**（昨天两条 end ⇒ `last_ends` 取末条、`summary()` 里没有）+ **D13**（接线反证：源码必须含 `_tr.last_ends(`/`led_last.get(name)`）⇒ **PASS 63 / FAIL 0**（★R338 后 68 项、★R339 后 69 项）；真机重启 Deck（pid 10460→8644）后空行 **29 → 0** |
| ★R336（2026-10-10，承接 R334 交底遗留） | `test_trade_calendar_official.py` ｜ `test_chain_step_parity.py` ｜ `test_conn_mode_inventory.py` | ★**收口「所有未完成任务」**：① **日历守卫假红清除**——红因是**用例把"设计时快照"当不变量**（主表随 `backfill_trading_calendar.py::_run_bars()` 自然推进到 13,078 行/末行 20261008），修法=副本裁到 `LOCAL_SNAPSHOT_FLOOR` + `LWQUANT_CACHE_DIR` 钉住本地日历（**断言一条不放松**）+ E9 生产侧相对基线 ⇒ **PASS 72 / FAIL 0**；② **两链齐步**——`data/manual_update_worker.py` 补 `sim_tracks`（解除 R335.5①）⇒ parity **PASS 7 / FAIL 0**；③ **连接模式守卫补反方向**——C4 抓出真 bug `data/backfill_free_holders.py` 在 `connect_ro` 上 INSERT ⇒ 已改可写连接 ⇒ **PASS 14 / FAIL 0**；④ DailyPipeline 四个失败步骤逐个修复（主键去重 / 只读库写入 / 整表 1736 万行进 pandas → SQL 下推 / 事件库日期列自适应）+ 超时口径 600→1200s；⑤ **第九套件全量**（`validation/test_stress_suites.py`）**PASS 61 / FAIL 0**（复跑 rc=0 / 397s；★首跑 60/1 是 `test_alias_binding.py` B1 把 R336.2 新加注释里的 `` `_connect_ro(...)` `` 当**真实调用** ⇒ 改注释文本收口，**未放宽例外表**）|
| ★R332 / R334（2026-10-09 用户需求 + 用户报障） | `test_task_console_config.py` | ★**「任务」页（数据页 Tab 8，位于「数据湖概览」之后）配置 + 数据通道（共 72 项，★R337/R338/R339/R340 后）**：A 反证 10（缺/多表头、非法 metric/path/列/阈值）/ B 静态 12（`.example` 逐键同构、两个端点同时被后端+前端引用、触发端点 ∈ `_WRITE_URLS`、`result_labels` ⊇ `CLASS_OK`、配置键确实被消费、页面零硬编码任务名、★排期算法与 `pipeline_watcher._due_key` **逐任务全日对拍**、★**B11 schtasks 中英双语标签样本**——无控制台态输出 `任务名:`/`模式:`/`上次结果:`）/ C 真机 12（`live_task_console()` ok、行数=任务数、六状态桶和=总数、未知名触发被拒；★**R334**：真库并发 `p11_moneyflow --limit 60` ∥ `sync_moneyflow(60)` **双方 rc=0 / 0 条锁冲突**）/ D 台账 18（临时目录写读轮转、坏行容忍、僵尸锁自愈、聚合 done/failed；★**R340** D16/D17/D18 宽限期门控 / 回读失败不算完成 / ⚠ stale 与 missed 同尺；★**R334**：尾巴**按整行从尾部**保留 ⇒ 最后一行报错不被截掉；★**R337** D12/D13 跨日 `last_ends`；★**R338** D14 真接口端到端失败文案；★**R339** **D15** 已禁用行端到端「为什么+怎么恢复」）/ ★E 执行路径 stdio 5（**2026-10-09 真实事故回归**：`capture_output=True` 把子进程 stdout 变成 cp936 管道，脚本 `print("✓")` 抛 `UnicodeEncodeError` ⇒ 任务真失败；钉 `PYTHONIOENCODING=utf-8`、包装器自身 stdio 可重配、转发不崩、混合编码逐行解对）/ ★F 前端接线 3（`r.last_text`/`r.last_reason`/`tk-fail` 必须被页面消费；旧的「可视 tail 直铺」渲染必须已消失）/ ★G 失败文案·写锁 12（`_tk_fail_reason` 纯函数：词典命中 / 顺序不越位 / 未命中回落 / 配置齐备 / 页面与接口接线；台账 `" | "` 先还原成换行再匹配与回落；尾巴按整行保留；**写同一张 `moneyflow_daily` 的两个写者都必须有 `write_retry`+`rollback`**；★**R338** G9/G9b 结构化「运行记录」翻译、G10 原因不重复渲染、G11「已错过」两口径走配置） |
## 六、★口径澄清：套件条目 ≠ validation/ 下的脚本数（R230 实测）

| 口径 | 数量 | 说明 |
|---|---|---|
| `test_stress_suites.py` 的 **SUITES 条目** | ★**66** | 第九套件批量跑的守卫 |
| `validation/` 下含 `def check(` 的脚本 | ★**68** | ★含**未挂套件**的守卫、演示（`demo_fetcher_*`）、自测（`selftest*`）、联调（`verify_integration`）等 |
| 其中**含反证**的 | ★**34** | ★有判别力证明 |
| 其中**不含反证**的 | ★**30** | ★**改进候选**（见下） |

★**结论**：★引用「守卫数量」时**必须说明是哪一个口径**（套件条目 / 目录脚本数），否则数字对不上。

## 七、缺反证的脚本（★改进候选，R230 实测 30 个）

> ★**R248 统一结论（消歧义）**：★本清单是 **R230 快照（30 个）**；其后已移出 **3 个**（R231 `test_payload_budget` ｜ R232 `test_stale_page_guard` ｜ R234 `test_page_route_inventory`，**均已补反证并挂进套件**）⇒ ★**现余 27 个**。★下文各行的余数注记是当时值，以本行为准。

```
arch_check.py                         demo_fetcher_akshare.py               demo_fetcher_baostock.py
demo_m1_acceptance.py                 selftest.py                           selftest_hot_flag.py
selftest_levistock_factors.py         stress_decide_api.py                  stress_pitch_aggregation.py
test_breadth_sentiment_meter.py       test_crowding_meter.py                test_db_framework_fixes.py
test_downloader_fixes_A.py            test_downloader_fixes_B.py            test_ext_gitcn_factors.py
test_factor_eval_incremental.py       test_frozen_page_inventory.py         test_holder_num_fix.py
test_immutable_guard_a.py             test_immutable_guard_b.py             test_page_mapping_fixes.py
test_pitch_track_entry_date.py
★（test_page_route_inventory.py 已于 R234 补 A0 反证、改正 K1/K2 判据（PASS 114/0），**并挂进套件**，移出本清单 ⇒ 余 27 个）
★（test_payload_budget.py 已于 R231 补 3 条反证，移出本清单 ⇒ 余 29 个）
test_portal_links.py                  test_portfolio_attribution.py
★（test_stale_page_guard.py 已于 R232 补 3 条反证，移出本清单 ⇒ 余 28 个）
test_trade_calendar_official.py       test_ui_menu_flat.py                  verify_integration.py
```

★**使用注意（★避免误判）**：
1. ★这 30 个里**并非都是守卫** —— `demo_fetcher_*` / `selftest*` / `verify_integration` / `arch_check` 更偏**工具或自测**，
   ★是否按守卫标准要求反证**需逐个判断**；
2. ★**优先补反证的对象**：挂了套件、且判据涉及「数字 / 阈值 / 格式」的守卫（★这类最容易假绿）；
3. ★**补反证时**照第三节约定（**纯函数 + 离线断言**）。

## 八、★跳过即绿审计（R232 实测全仓）

★扫描 validation 目录下所有 sys.exit(0)（条件静默跳过的唯一形态）：

| 位置 | 判定 | 处置 |
|---|---|---|
| test_payload_budget.py:59 | ★条件跳过（Deck 未就绪） | ★R231 已加 A0 判据自检 |
| test_stale_page_guard.py:42 | ★条件跳过（同型） | ★R232 已加 A0 判据自检 |
| test_db_framework_fixes.py:471 | ★正常成功退出（前面有 if fails: sys.exit(1)） | 无需改动 |

★结论：★全仓只有这 3 处 sys.exit(0) ｜ ★条件跳过型 2 处已全部处理 ⇒ ★该隐患归零

★约定：★守卫不得在依赖未就绪时静默通过；★必须至少跑一组不依赖环境的判据自检（A0 组）。
| ★R234 | `test_page_route_inventory.py` | ★K1/K2 判据由逐字匹配改**正则**（容忍 `_connect_ro` 下划线前缀）；**已挂套件** |
## 九、★等值数字断言审计（R237 实测）

★动机：R233 发现 `P4 == 8736` 是**过期数字**（日历增长 ⇒ 等值断言必然假红）。⇒ ★**全目录扫 `== <3位以上数字>`**：★命中 **41 处 / 10 个文件**。

| 类别 | 例 | 判定 |
|---|---|---|
| ★**夹具/常量**（构造出的 1000/1500 行） | `test_db_framework_fixes.py` / `test_immutable_guard_*.py` | ★**稳定**，等值合理 |
| ★**HTTP 状态码** | `== 200` / `== 404` | ★**稳定** |
| ★**序数/编号**（排序号 1010） | `test_ui_menu_flat.py` | ★**稳定** |
| ★**会随时间增长的量** | ★`holder_num` 行数 `== 197017` ✅**已修** ｜ ★`trading_calendar` 行数 `== 13070` ×2 ⏳**已登记** ｜ ★`dup_cp == 4420` ✅**已修（R238 改上界 `dup_cp < 5558`，语义即已回填）** | ★**必须改下界** |

★**约定（新增）**：★**凡"会随时间增长的量"（行数、日历天数、文件数）一律用下界断言**（`>=`），不用等值。

★**已修**：★`test_holder_num_fix.py` 的 **F9-a**（`tot == 197017` ⇒ `tot >= 197017`，语义即"未删任何行 ⇒ 只增不减"），守卫 **rc=0 / 红 0** ✓。

★★**已修（R336，2026-10-10）**：★`test_trade_calendar_official.py:374/408` 的 `13070` **已不再是等值断言** —— E9 副本先裁到 `bf.HISTORY_CUTOFF_FLOOR` 并记 `n_cal0`，断言改 `n_main == n_cal0`；生产侧改**只读基线 + 相对断言**（`n_prod == n_prod0 and n_prod_fut == fut_prod0`，语义＝"**本测试零写入生产**"）⇒ 守卫 **PASS 72 / FAIL 0**。


### 九·续 ★日期等值断言审计（R239 实测）

★扫 validation 下日期等值（`== 20xxxxxx` / `== 20xx-xx-xx`）⇒ ★命中 **18 处** ⇒ 分类：

| 类别 | 例 | 判定 |
|---|---|---|
| ★**最新日期类**（会随日历推进） | `latest_day == 2026-09-30` ｜ `_load_latest_trade_date() == ...` ｜ `_df.date.iloc[-1] == ...` ｜ ★`r[end] == 2026-09-30` ✅**已修** | ★**炸弹 ⇒ 改下界** |
| ★**年度边界**（跨年过期） | `ks[0] == 20260101` / `top == 20261231` | ★**周期 1 年的炸弹** ⏳登记 |
| 固定历史记录字段 | `m_timetag=20160630` ⇒ `period == 20160630` | ★稳定（数据不变） |
| 冻结页起点 / 纯函数回显 | `data_from == 2026-08-12` | ★稳定 |

★**已修（R239）**：★`test_page_mapping_fixes.py` 的 **C5 两处**（`end`/`start`）⇒ ★改为**下界** ⇒ 守卫 **rc=0 / 红 0** ✓

★**R240 更正（重要）**：★下列 3 处**经核实是夹具值 ⇒ 非炸弹、不要改**（★改了会削弱判别力）：
  · `test_db_framework_fixes.py:354` ⇒ ★测试自己 INSERT 了 20 行 2026-09-30（构造数据）；
  · `test_immutable_guard_a.py:245 / 276` ⇒ ★测的是 build_wal_db(daily=True) 构造的临时库 ⇒ 末根恒为夹具值（★该断言判别力就在于此）。
★**已核查 + 已解除（R336，2026-10-10）**：★`:134 / :395`（原登记为"年度首末跨年慢炸弹"）——★实测这两处判据读的是**包内离线 CSV / 官方排定表**（确定性数据：`包内离线 CSV 覆盖 2026 全年`、`全年交易日 242 天`）与**已裁剪的 tempfile 副本**（`n_main == n_cal0`），**都不是活数据** ⇒ 不随日历推进漂移；本批同时把副本裁到 `bf.HISTORY_CUTOFF_FLOOR`、生产侧加只读基线 ⇒ 守卫 **PASS 72 / FAIL 0**（行号已因本轮新增 `_pin_local_calendar()` 整体下移）。

★★**纪律（R240 新增）**：★**判定等值断言会不会过期，必须先看值的来源**：★夹具或构造数据 ⇒ 等值稳定、不要动 ｜ ★活数据（库最新日 / API 响应）⇒ 会过期 ⇒ 改下界或上界。

> ★**R251 教训（方法论级，务必先读）**：★**「上游是唯一事实来源」必须先验证版本方向** —— ★实测 `a-stock-data/datasource_fallback.py` 与 `tests/test_datasource_fallback.py` 是**仓内镜像领先**（★含 R45 搬迁修复：删旧根、改相对推导），★而**上游仍是旧根** ⇒ ★**若直接跑 `scripts/sync_skills.py --apply`（上游→镜像）会把修复冲掉、把旧根写回**。★**正确顺序**：★①**先比对差异方向**（谁更新）；★②**把较新一方同步到另一侧**；★③**跑镜像守卫验收（191 个文件整树一致）**。

## 十、补充约定（R252 / R253）

7. ★**无判据不写 check**（★R252 教训）：★**禁止恒真断言**（如 `check(...)` 第二参数直接写 `True`）—— ★`validation/test_assertion_strength.py` 的 **C1 恒真型普查**会判它为 `vacuous` 并**让套件变红**；★**没有判据就打印信息、不要写 check**（★R252 实证：镜像守卫原本写 `check(镜像独有文件…, True, …)` ⇒ ★改为 `print` 后 C1 转绿）。
8. ★**注册脚本要幂等**（★R252 实证）：★往 `SUITES` 追加前**先判是否已含该文件**，★否则会重复注册（★本仓已有「已含则跳过」的写法可照抄）。
11. ★**验证要分三层**（★R258 实证）：★**①配置/代码落盘 ⇒ ②结果正确（构建成功、error=0）⇒ ③效果达成（业务指标变化）** —— ★只验第 ① 层会把"写了但没生效"当成已完成（★实例：`carriers:` 配置落盘 ≠ `stale=0` 达成）。
10. ★**归档前查 `_tmp/audit_rN` 是否已被占用**（★R255 实证：**并行会话**会占用同一轮号 ⇒ 盲目写入会**覆盖别人的归档**）⇒ ★**遇冲突顺延号**并在记录里注明。
9. ★**改镜像必同步上游 + 跑镜像守卫**（★R244/R245/R249/R251 实证）：★三份副本（`harness/home/skills`、`assets/skills`、用户级 `.dsh/skills`）必须一致；★**同步前先判版本方向**（★R251：仓内可能领先于上游）。


### 重型/长跑脚本清单（★R320 建：批跑前先看此表，避免误判为卡死）

| 脚本 | docstring 声明的耗时 | 说明 |
|---|---|---|
| `test_disk_headroom.py` | （见 docstring） | 设计上就长跑，**不是故障** |
| `test_factor_eval_incremental.py` | （见 docstring） | 设计上就长跑，**不是故障** |
| `test_pool_layers.py` | （见 docstring） | 设计上就长跑，**不是故障** |
| `test_schema_conformance.py` | （见 docstring） | 设计上就长跑，**不是故障** |

| `test_v3_vs_classic.py` | ★（R321 补注：逐交易日循环） | 全面板 4362 只 / 2020-2025 逐日选股 |
| `test_tushare_access.py` | ★（环境依赖，非耗时） | ★需 `tushare_token` 配置；未配置则 `KeyError` |
> ★**判据**：批跑前先读脚本 docstring 的「用法/耗时」；**超时 ≠ 故障**。


### 套件性能实测（★R323 建 / R324 登记）


| 时点 | 条数 | 总耗时 | 备注 |
|---|---|---|---|
| 收编前（R320 引注释） | ~34 | ★**~52 秒** | 文档记载值 |
| ★**R323 实测（秒表）** | ★**59** | ★**256.9 秒（≈4.3 分钟）** | ★**+25 条守卫 ⇒ 耗时 ×5** |


★**归因**：R282 起收编 **25 条孤儿守卫**（34 → 59）⇒ ★**覆盖率 +74%、耗时 ×5**（明确权衡）。
★**决策三案**：★**A 接受**（4.3 分钟对低频量化可接受 ⇒ **当前采用**）｜ B 分批（快/慢组）｜ C 标记可选（`--full`）。
★**复算命令**：`.venv\Scripts\python.exe -B -X utf8 validation\test_stress_suites.py`（秒表实测）。


### 自检三查（★R326 建工具 / R327 登记）


一键复验本文件自身的新鲜度与完整性（★**按需运行**，不入第九套件 —— 见命名 `_` 前缀）：


```
.venv\Scripts\python.exe -B -X utf8 validation\_selfcheck_readme.py
```


| 查项 | 内容 |
|---|---|
| ★S1 引用完整性 | 本文件点名的**任何** `.py`（含 `_selfcheck_readme.py` 自身）是否都真实存在 —— ★R328 扩展 |
| ★S2 覆盖完整性 | 含耗时声明的脚本是否都已登记进「重型/长跑脚本清单」 |
| ★S3 数字一致性 | 本文件声明的套件条数 == AST 实测 `SUITES` 长度 |


★**R326 实测**：PASS 3 / FAIL 0（rc=0）｜ ★**R327 实测**：PASS 3 / FAIL 0。

