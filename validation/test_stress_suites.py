# -*- coding: utf-8 -*-
"""validation/test_stress_suites.py — ★2026-10-07 R38：把**既有的**两份 stress 套件接成**第八套件**。

背景（为什么有这个文件）：
  本链（R1→R38）追的最稳定的缺陷类是「**同一判据存在多份实现**」（R3/R11/R16/R17/R18/R19/R25/R30 共 8 次）。
  ★而 `validation/stress_same_source.py` **正是这个判据的漂移检测器** ——
  它拿「**UI 页面的 JS 聚合逻辑复刻**」与 `report/daily_signal._pitch_candidates` **逐字段对拍**
  （候选集合 / 审批状态 / buy_order 去重）。

  但它**不在**本链的七套件里：`_tmp/rollback/README.md` 的固定回归命令只跑那七套，
  ⇒ **两个漂移检测器会长期无人跑**。本文件把它接进来。

设计（为什么是「包装」而不是「重写」）：
  · 两份 stress 都是**生产级套件**（自带 `check(name, ok, detail)` 与 `PASS n / FAIL m` 风格汇总），
    ★**重写等于制造第 3 份实现** —— 正是本链一直在修的病。
  · 本文件只做**编排与判读**：逐个 `subprocess` 跑、按退出码判定、汇总成自己的 `PASS n / FAIL m`。
  · 退出码与 FAIL 数一致（R15 立下的纪律：否则脚本红了也「通过」）。

用法：.venv\\Scripts\\python.exe -B -X utf8 validation/test_stress_suites.py
"""
import os
import subprocess
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
PY = sys.executable
PASSES, FAILS = [], []


def check(name, ok, detail=""):
    (PASSES if ok else FAILS).append(name)
    print(("  OK  " if ok else "  XX  ") + name + (("  -- " + str(detail)) if detail else ""))


# ★这两份都是既有的、独立的套件；本文件只负责**跑并判读**，不复制它们的逻辑。
SUITES = [
    ("stress_same_source.py", "同源一致性对拍（UI JS 复刻 vs daily_signal._pitch_candidates）"),
    ("stress_pitch_aggregation.py", "Pitch 聚合边界与降级路径"),
    # ★R40：交易日历官方排定表专项（含两个 CLI 子进程断言 —— 它们曾因缺 PYTHONPATH 必红）
    ("test_trade_calendar_official.py", "交易日历 official 表 + 消费点 + CLI（R40 修 PYTHONPATH）"),
    ("test_trade_calendar_sync.py", "★R356 组：本地已收盘日历必须走到今天（A1-A6 `_run_bars` bars 派生/缺失日历日补 0/结构上不写未来日/管道接线与顺序 + soft + 反证「表不推进⇒as_of 不推进」；B1-B4 无未来日/近 30 天无缺日/`latest_closed_trade_date()`==官方最后一个已收盘交易日/登记）"),
    # ★R42：R1-08/R3-05 的永久断言（同响应舍入一致性）—— ★它跑第一次就抓到 2 处真缺陷
    ("test_js_round_consistency.py", "同响应舍入一致性（_js_round vs 浏览器 Math.round）"),
    # ★R45：陈旧绝对根（跨盘搬家）—— 主系统搬家后配置/代码仍指向**桩目录**（exists() 竟为真）
    ("test_stale_abs_root.py", "陈旧绝对根（标记文件判据 + 数据源软件配置 + 活跃代码字面量）"),
    # ★R46：immutable 判据唯一来源（防「自建三级回退链」复活）
    ("test_immutable_guard_c.py", "immutable 判据唯一来源（静态 + 语义 + 接线，含反证）"),
    # ★R47：连接模式台账（连接级「只读事实」站点必须接线或在例外表里写明理由）
    ("test_conn_mode_inventory.py", "连接模式台账（连接级读写事实 + 例外表 + 2 条反证）"),
    # ★R49：断言强度台账（弱断言必须升级或逐条写明理由 —— R48 的 Y8 教训）
    ("test_assertion_strength.py", "断言强度台账（子串型/恒真型普查 + 白名单 + 3 条反证）"),
    # ★2026-11-17：PowerShell 脚本编码/截断（`lan_sync.ps1:45` 越界 + 编辑器吃 BOM；同一处已犯 3 次）
    ("test_ps1_bom.py", "PS 脚本 UTF-8 BOM + 危险 Substring 写法（3 条反证 + 全仓普查）"),
    # ★2026-11-18：Tushare「未接入 ≠ 失败」三态判据（日志误导的回归守卫）
    ("test_tushare_skip_semantics.py", "Tushare 三态（未接入/失败/已入库）+ 两个调用点接线"),
    # ★2026-11-17：技能双副本漂移（assets/skills 维护源 vs harness/home/skills 运行时）
    ("test_skills_sync.py", "技能双副本逐字节一致（3 条反证 + 只报不在 assets 的副本）"),
    # ★2026-11-17：tick 历史合并脚本（云盘恢复后 attach 合并，幂等/拒绝路径 7 条 + 可导入）
    ("test_tick_merge.py", "tick 历史合并（只补缺失行/幂等/dry-run/结构不符与云占位拒绝）"),
    # ★R51：仓根引导顺序（包导入早于 sys.path 引导 ⇒ 脚本作为脚本完全不可用）
    ("test_script_bootstrap_order.py", "仓根引导顺序（325 脚本普查 + 3 条反证）"),
    # ★R58：两条平行链（18:30 计划任务 / 门户按钮）的步骤集差异必须显式登记
    ("test_chain_step_parity.py", "链步骤集对齐（7 条差异登记 + 3 条反证；2026-11-21 移除 4 条已齐步的旧登记 ⇒ 7/0）"),
    # ★2026-11-21：决策链面板窄屏断字 / 备注 34 字硬截 / 生成戳当数据日期（业主截图 3 处）
    ("test_chain_display.py", "决策链面板排版·备注全文·生成戳口径（12 项：A 反证 5 / B 静态 2 / C 活体 5）"),
    # ★R63：任务登记 ↔ 启动器 ↔ 实际脚本（三份清单一一对应 + 脚本一致）
    ("test_task_registry_parity.py", "任务登记一致性（29/29 + 脚本一致 + ★R346 catchup 契约与资金流 6/7 文案，PASS 12）"),
    # ★R387：qfq 基准一致性（除权日假跳空；B/A 双方案 + 全量普查 + A/B 不重复缩放）
    ("test_qfq_basis_consistency.py", "qfq 基准一致性（2020+ 除权日收益一致率 ≥99.9%、水平不变量、A/B 不重复缩放、重锚幂等）"),
    # ★R392：数据工程三条（导入契约 / 坏库三分法 / 分钟完整日契约+断点续传）
    ("test_import_contract.py", "导入结果契约 + 幂等反连接比对（改值/NULL/缺行 反证 + 真实库 diff=0）"),
    ("test_db_health.py", "写库失败三分法（锁退避 / 坏库 1 次即止 + 备份 / env 不碰文件）"),
    ("test_minute_contract.py", "分钟完整日契约（240/241·48/49·量互证·13:00）+ 断点续传 + 失败清单重试"),
    ("test_adjustment_factors.py", "C 方案数据契约：因子表语义 + raw×因子重现 qfq（2019+ ≤1e-6）+ PIT"),
    ("test_fee_schedule.py", "成本按成交日分段（印花税 2023-08-28 前后 / 过户费三时段 / cost_model 开关）"),
    ("test_tdx_avg_price.py", "通达信 880003 全A 平均股价（解析/口径/幂等/不回退本地/接口/接线）"),
    # ★R729：TdxQuant（官方 tqcenter·客户端模式）接入 —— 备用源契约 + 三处接线
    ("test_tdxquant_source.py", "TdxQuant 接入（配置/代码归一/单位契约/三处下载器接线/注册表；客户端不在自动降级）"),
    # ★R730：bars_incr → bars.db 合并（none 窗口覆盖 + DailyCache 可读 + 幂等 + 除权股反证）
    ("test_bars_incr_consolidated.py", "bars_incr 合并（窗口 none≥99%qfq / DailyCache 22 行 / 已合并待插入=0 / none≠qfq 反证）"),
    # ★R731：东方财富端点接入（强制 IPv4 / secid / JSONP / 契约 / 活体 / 接线）
    ("test_eastmoney_source.py", "东财端点（IPv4 强制 / secid 映射 / JSONP 解析 / 不抛契约 / kline+报表活体 / 两处接线）"),
    # ★R732：进程级「只走 IPv4」全局修复（安装/幂等/可逆/逃生阀/端到端/接线）
    ("test_net_ipv4.py", "IPv4 全局强制（import data 自动装 / AF_INET6 不拦 / restore 可逆 / DSQ_FORCE_IPV4=0 开关 / kline 200 端到端 / 5 脚本 bootstrap）"),
    # ★R733：东财掘金终端 GM3（代码映射/契约/活体/接线/侧车 venv）
    ("test_gm_source.py", "GM3 终端（to_gm/from_gm 映射 / 不抛契约 / 活体 history+instruments / 两处接线 / 侧车 import）"),
    # ★R734：数据审计 C4 清零（报告 C4 PASS + 54 行回查 + 登记表 + 接线）
    ("test_audit_c4.py", "审计 C4 清零（最新报告 C4 PASS/health≥99 / 54 行备份逐行回查 / 登记表格式 / 接线）"),
    # ★R735：qfq 早期异常（25 行 NULL 回查 + 8 条登记 + 因子契约库 58k 行/读路径）
    ("test_qfq_early.py", "qfq 2000-2001（25 行无定义 pct 已清 / 8 条登记 / adjustment_factors 58,209 行 / load_factors+derive_qfq 冒烟）"),
    # ★R738：分钟回填「0 行」（候选日并入 lt / 探针 <5s / universe 回退 / 端到端 dry-run）
    ("test_minute_backfill_progress.py", "分钟回填 0 行修复（candidate_days 并入 lt / _probe_db_days<5s / universe 回退 >1000 只 / dry-run 3 只 <60s）"),
    ("test_moneyflow_idempotent.py", "moneyflow 写入幂等（逐字段比对只写差异；全一致 ⇒ 0 写入）"),
    ("test_pbo.py", "PBO/CSCV 过拟合审计（噪声⇒0.5 / 真信号⇒<0.25 双向反证；接入 stage5/promote）"),
    ("test_tearsheet.py", "quantstats tearsheet 接线（非空 HTML/短样本报错/RangeIndex/bt_runner 开关）"),
    ("test_optimizer.py", "组合权重优化（风险平价/最小方差/max-Sharpe/CVaR + 闭式解与约束）"),
    ("test_metrics.py", "指标扩展（VaR/CVaR/Ulcer/Omega/偏度峰度/IR；手算逐值对拍）"),
    ("test_leak_audit.py", "运行时前视/泄漏审计（滞后重放/截断重算/IC；双向反证）"),
    ("test_stop_fee_floor.py", "移动止盈费后保本（往返成本+buffer；+0.2%不报/+1.6%必报；费率归一）"),
    ("test_sandbox.py", "不可信策略沙箱（越权写/联网/死循环/契约 4 反证；task_run --sandbox）"),
    ("test_agent_gateway.py", "Agent 网关最小权限（token/scope/paper_only/allowlist/审计 8 反证）"),
    ("test_strategy_manifest.py", "策略清单+就绪检查（快照池历史/逐票预热；bt_runner 接线）"),
    ("test_openapi_drift.py", "Deck OpenAPI 漂移（GET 全覆/无幽灵/确定性）"),
    ("test_order_ledger.py", "订单意图→成交→对账（partial/filled、position_missing/ghost、pending）"),
    ("test_oms.py", "OMS 订单状态机（部分/全成、活动委托、T+1 frozen/available、撤单拒单）"),
    ("test_order_rules.py", "订单级事前风控（validity/price/size/active/daily/duplicate + 接线）"),
    ("test_paper_gateway.py", "Gateway+PaperGateway（全成/部分/撤单/风控拒单/查询）"),
    ("test_cta_template.py", "CtaTemplate（参数/变量/target_pos/变量持久化）"),
    ("test_trade_pairing.py", "逐笔交易 FIFO 配对（pnl/hold_days/胜率/PF/期望）"),
    ("test_subaccounts.py", "策略子账户/每日盈亏（OMS strategy 分组；FIFO/现金流/日期）"),
    ("test_ml_dataset.py", "PIT/防泄漏 ML 数据集（forward_returns/特征不 shift/日期切分）"),
    ("test_model_registry.py", "模型注册表（版本/晋升/gate/指标落库）"),
    ("test_model_trainer.py", "防泄漏 Walk-Forward 训练器（IC/RMSE/命中率/落盘）"),
    ("test_atr_stops.py", "ATR 止损/止盈/移动保护（n×ATR/峰值回撤/单日跌幅）"),
    ("test_position_sizing.py", "ATR 风险预算仓位（ATR 翻倍减半/权重上限/波动率目标）"),
    ("test_grid_search.py", "通用网格搜索（并行/constraints/异常 -inf）"),
    ("test_model_strategy.py", "模型打分策略（topN/等权/差量下单/变量持久化）"),
    ("test_model_serve.py", "每日批量推理落盘（逐日 parquet/meta/读回）"),
    ("test_pit_export.py", "PIT 导出（Parquet/meta/sha256 篡改检测）"),
    ("test_model_pipeline.py", "模型闭环流水线（数据集→PIT→训练→注册→推理）"),
    ("test_model_predict_daily.py", "每日推理任务（无模型/特征 skip；有模型产 parquet；接收盘后链）"),
    ("test_rl_env.py", "最小交易环境（long/flat/成本/reset）"),
    ("test_qlib_alpha.py", "Alpha158 子集（公式/无未来）"),
    ("test_research_notes.py", "研报库/证据台账（E#/C#、无引用检出、未核实豁免、导出检索）"),
    ("test_deep_dive.py", "个股深挖六阶段（缺口不补零/PE 冲突/正文可回查）"),
    ("test_debate.py", "多空辩论（证据分级权重/bull-bear-contested-insufficient）"),
    ("test_daily_review.py", "结构化每日复盘（四块/缺口不补零/标签规则）"),
    ("test_event_study.py", "事件回看（多窗口超额/skipped）"),
    ("test_backfill_intraday_guard.py", "未收盘不写今日日线（_closed_end/force/活体）"),
    ("test_research_providers.py", "研究生产 adapter（daily 11-27/复盘 complete/event_study_db）"),
    ("test_import_docs.py", "研报导入（MD/TXT→note+evidence）"),
    ("test_nl_rules.py", "自然语言→回测规则（解析/追问/不支持）"),
    # ★R64：docs/ 索引覆盖（「禁止孤儿文档」的载体）
    ("test_docs_index.py", "文档索引覆盖（76 份 + 反证 + 指针新鲜度 + ★R666 当日快照 + ★R667 行动页核对 + ★R680 快照套件数；PASS 14）"),
    # ★R66：config 模板覆盖 + 防漂移（铁律 #3）
    ("test_config_template_coverage.py", "配置模板覆盖（22 个 + 防漂移 + 2 反证）"),
    # ★R67：数据边界 §0 自述计数 == 目录（历史漂过 35→41→52）
    ("test_boundary_toc_count.py", "边界目录自述计数（73==73 + 3 反证；★R340 后自述/TOC 均为 73）"),
    # ★R68：docs 引用不得悬空（缺失必须显式标注）
    ("test_doc_refs.py", "文档引用不悬空（26 引用 + 2 反证）"),
    # ★R71：磁盘水位（环境类 —— R69 的 C: 盘满教训）
    ("test_disk_headroom.py", "磁盘水位（C:≥2GB / D:≥5GB + 反证）"),
    # ★R76：主链运行记录契约（字段/新鲜度/failed 语义）
    ("test_pipeline_run_record.py", "主链运行记录契约（5 条含 2 反证）"),
    # ★R77：字段规范（单一事实来源）的可执行契约（快版；全量 143 秒走手工命令）
    ("test_schema_conformance.py", "字段规范契约（4 条含 2 反证）"),
    # ★R78：数据源注册表 ↔ 适配器 双向 + 函数级一致性（同级「数据源软件」）
    ("test_source_registry_parity.py", "数据源注册表一致性（3 反证 + 函数级 + ★R350 refill↔注册表对偶；PASS 19）"),
    # ★R84：.vbs 启动器非 ASCII 吞换行（用户报障 800A01A8「缺少对象: 'fso'」）
    ("test_launcher_vbs.py", "启动器 .vbs 纯 ASCII + 活体正/负路（2 反证 + 3 真跑）"),
    ("test_date_format_inventory.py", "日期列格式并存（可证伪登记 + 2 反证，R83 重做）"),
    ("test_calendar_flag_discipline.py", "交易日历标志纪律（3 反证 + 全仓）"),
    ("test_alias_binding_ast.py", "别名绑定（AST 版，4 反证 + 全仓）"),
    ("test_task_last_result.py", "任务结果码（类别 + 任务专属，4 反证）"),
    ("test_derived_freshness.py", "衍生层新鲜度（unified 链条断裂；3 反证）"),
    ("test_page_route_inventory.py", "页面路由单一真源 + K1/K2 风控读盘（3 A0 + 2 反证）"),
    ("test_config_inventory.py", "配置清单可发现性（21 份 yaml 均有 .example 或首行注释；3 A0 反证）"),
    ("test_scripts_index.py", "scripts 总表新鲜度（表 == 实际 *.py；3 A0 反证）"),
    ("test_registry_chain.py", "入口链完整性（三份总表 × 两跳；3 A0 反证）"),
    ("test_alias_binding.py", "别名绑定一致性（未绑定别名必须 ∈ 例外表；4 A 反证 + 3 例例外）"),
    ("test_official_calendar_basis.py", "官方交易日历权威依据（F 组 16 条：官方公告区间/242 交易日/sha256 挂钩）"),
    ("test_portfolio_attribution.py", "组合归因自检（13/13 通过 + CLI selftest 退出码 0）"),
    ("test_ui_menu_flat.py", "UI 菜单扁平化（全部通过 失败 0）"),
    ("test_stale_page_guard.py", "陈旧页面守卫（PASS 16 / FAIL 0）"),
    ("test_sched_truthfulness.py", "调度真实性（PASS 27 / FAIL 0）"),
    ("test_sched_canonical.py", "调度口径规范（PASS 36 / FAIL 0）"),
    ("test_portal_links.py", "门户链接完整性（PASS 92 / FAIL 0）"),
    ("test_pitch_track_entry_date.py", "pitch 跟踪建仓日（全部 PASS）"),
    ("test_payload_budget.py", "接口载荷预算（PASS 16 / FAIL 0）"),
    ("test_page_mapping_fixes.py", "页面映射修复（全部通过 失败 0 项）"),
    ("test_lake_overview_config.py", "数据湖总览配置（PASS 50 / FAIL 0；★R355 五增补：A20-A25 矩阵重建触发点/expectation 口径的真实源码篡改反证 + B21-B24 正证（补下载收尾自动重建、`_settle_row` 期望水位判据、季45-月20-日0 且季≥月≥日、两份 yaml 逐字对等）；★R347 增补：A4-A7 补下载 refill 反证 + B10-B13 refill 双向一致 / cmd 脚本真实存在 / .example 全等 / 路由-接口-前端三方对拍；★R348 再增补：A8-A12 一键补下载（真实源码篡改：批次端点/顺序等待/不折叠/RLock）+ B14-B16 三处接线/同尺/进度回传；★R349 三增补：A13-A15「每日更新数据」整合进「任务」页（真实源码篡改：daily_update 未挂进返回体 / 分类硬编码）+ B17-B18 分类接口下发·逐项手动触发·分类级批量 + 标题与两份真源都由接口自述；★R351 四增补：A16-A19 一键补下载终止状态**四档**（真实源码篡改：把「等待窗口内没结束」又塞回 failed ⇒ 必须红 / rc=6 不走 partial 分支 / 页面不渲染「仍在跑」）+ B19-B20 四档齐备 + 页面渲染「部分完成」与「仍在后台跑」）"),
    ("test_immutable_guard_a.py", "不可变护栏 A 组（只读入口 14 个改造点全通过）"),
    ("test_immutable_guard_b.py", "不可变护栏 B 组（通过 14 / 失败 0）"),
    ("test_downloader_fixes_A.py", "下载器修复 A 组回归（A1~A11 全部通过 0 失败；★R356 新增 A11：`ts_merge` 四表合并/字段名实测/DDL 主键/**PIT 反证（更晚公告日不覆盖、只记 restatement 台账）**/通道改指与 .example 全等/`fetch_gdhs(recent)` 重拉语义（含「旧的无条件 skip 必须已消失」反证）/真库水位（financials_ts≥2026-09-30、gdhs 最新期≥100 行不算僵尸）/矩阵 consensus_snap 水位==最近已收盘交易日且 fresh；★R355 新增 A10：`_month_end` 闰年 + `_expected_boundary` 季/月宽限 + `_settle_row` 三档（108⇒fresh / 238⇒lag / 239⇒stale）+ display/overrides 两级覆盖 + 矩阵 json 季月行 7/7 带 expect；★R353 新增 A8：日链↔独立任务去重契约（`rc=0` 且在 12h 窗口内 ⇒ 链内跳过并记 `dedup_steps`；`rc=6` 不算成功；双向 sentinel 反证）＋★R351 新增 A6：exit-6 设计内部分完成 + 抗争用超时倍率（真读 params.yaml 覆盖值 × 并发倍率）+ `data/fetch_quality.py` 季度窗口动态化/窗口指纹续传/退出码 0-6-7；探针把 LOG_DIR 临时改到 tempfile ⇒ 不覆盖真运行记录）"),
    ("test_breadth_sentiment_meter.py", "市场宽度/温度仪表（T1~T6 全绿：口径PIT/双通道/页面契约/渲染）"),
    ("test_factor_eval_incremental.py", "因子评估增量（PASS 42 / FAIL 0）"),
    ("test_etf_nt_api.py", "ETF 净值 API（ALL PASS）"),
    ("test_crowding_meter.py", "市场拥挤度仪表（口径 PIT / JSON 安全 / 双通道 / 页面契约）"),
    ("test_alpha191.py", "Alpha191 因子可算且非退化体检"),
    ("test_ext_gitcn_factors.py", "gitcn 扩展因子（通过 70 / 失败 0）"),
    ("test_downloader_fixes_B.py", "下载器修复 B 组回归（全部通过）"),
    ("test_db_framework_fixes.py", "DB 框架修复回归（全部通过）"),
    ("test_dev_auto_breaker.py", "开发自愈熔断（PASS 34 / FAIL 0；★R339：状态只认 Status/模式 字段、写后复核重试、熔断默认不禁用计划任务、超预算连续计数）"),
    ("test_frozen_page_inventory.py", "冻结页清单（PASS 45）"),
    ("test_skills_mirror_parity.py", "技能副本一致性（上游 17 vs 两份镜像；3 A0 反证）"),
    ("test_snapshot_gap_registry.py", "快照域缺口登记（3 反证 + 5 域实测，0.4 秒）"),
    ("test_as_of_semantics.py", "as_of 语义「多」检查（2 反证 + 全扫）"),
    ("test_contract_freshness.py", "契约表新鲜度（CURATED 28 条 MAX(日期列) 滞后闸门 + 4 条反证）"),
    ("test_coverage_registry.py", "契约库是否被数据源健康登记覆盖（PENDING 挂账 + 4 反证）"),
    ("test_repo_hygiene.py", "仓库卫生（_tmp 超龄库挂账 + 总量 + 移植遗留物，4 反证）"),
    ("test_task_launch_plans.py", "全量任务启动计划预演（35 个任务逐个 --print-plan，4 反证）"),
    ("test_factor_live_state.py", "因子实战加权不得静默退化（纯 DB：live_w/门槛/达标样本，3 反证）"),
    ("test_keep_awake.py", "防休眠机制（21 项，含反证）"),
    ("test_field_fill_rate.py", "字段填充率闸门（8 项）"),
    ("test_ledger_counts.py", "账本总数 vs COUNT(*)（2 反证 + 容差）"),
    ("test_daily_freshness.py", "新鲜度按交易日算（边界第 56 条 + 反证）"),
    # ★R84b：**仓库之外**的自启指针（HKCU\Run / 计划任务动作路径 / 启动文件夹）——
    #   ★文件扫描型守卫看不到注册表 ⇒「搬家后仍指旧根」只在**下次登录**发作（用户第二次报障）
    ("test_run_key_pointer.py", "仓库外自启指针（HKCU\\Run + 计划任务 + 5 反证）"),
    # ★Q1（2026-10-09 用户报障「表格内前缀+6位代码 sz920061 → 数据无法下载」）：
    #   代码写法归一（单一事实来源 data/code_norm.py + 配置驱动 + 存量归一 + 数据实测）
    ("test_code_normalization.py", "代码写法归一（报障 sz920061；28 检查含 2 反证）"),
    # ★2026-10-09 用户需求：数据页「数据湖概览」之后新增「任务」页（名称/启动时间/本日进度/手动触发）
    #   ⇒ 配置 + 接口 + 台账三层契约（A 反证 / B 静态 / C 真机 / D 台账 / E stdio / F 前端接线 / G 失败文案·写锁，68 项）
    #   ★2026-10-10（R337）：D12/D13 —— 跨零点后「最近一次」必须回落到**跨日台账**（否则回落成
    #   schtasks 的 1999 哨兵 ⇒ 昨晚刚跑成功的任务被写成「尚未运行」）。
    #   ★2026-10-10（R338）：业主报障 DailyPipeline 行把失败原因显示两遍 + 透出裸日志「原样输出：」
    #   +「本日错过 1 个时点」误导 ⇒ G9/G9b/G10/G11 + D14 端到端（结构化「运行记录」翻译、
    #   原因只渲染一次、「已错过」分「跑过但失败 / 到点没跑」两种口径）。
    ("test_task_console_config.py", "任务页配置+数据通道（PASS 110 / FAIL 0；含排期算法与 watcher 对拍、执行路径 stdio 契约、schtasks 中英双语标签、失败文案词典、写锁退避重试、跨日「最近一次」、结构化运行记录翻译、★R339 已禁用行逐行原因+恢复命令、★R340 D16 宽限期门控 / D17 回读三向 / D18 stale 与 missed 同尺、★R344 外部中断≠任务失败（H 组 12 条：中断码走配置、电源时间线取证「停摆 43 分钟」、取不到证据不编造、本日中断痕迹不因补跑成功而消失且与「已错过」同源去重、运行中不挂「⚠ 已超过刷新窗口」）、★R345 I 组 9 条：rc=0 但零产出的「成功（部分失败）」降档（degraded）、网络类瞬时失败配置驱动重试（retry.markers）、每条运行落盘输出日志（logs/task_<source>_<name>_<ts>.log + 台账 log 字段 + 原因回落时去日志找真正的错误行）、取数全失败 rc=4、日志归属判据是「谁在写」的显式声明（DSQ_TASK_LOG + DSQ_TASK_LOG_REDIRECTED=1，只声明不重定向则包装器代写）、★R360 live/live_text 两字段进行契约 + console 段被包装器消费）"),
    # ★R360（2026-10-23 业主报障「任务自动弹出cmd只显示任务框，但不显示对应的内容」）：
    #   流式输出 + 抬头/结尾横幅 + 窗口标题 + 运行中进度落盘（页面逐行 live_text）
    #   + 高频 minute 巡检默认隐藏窗口（内容仍进台账/日志/页面）。
    ("test_task_run_console.py", "★R360 任务窗口有内容/进度看得见（A 纯函数反证 6：console_plan 优先级·auto 按真实任务 kind·配置缺失兜底·步骤名解析·计步反证·★R679 步骤失败计数（子输出「失败」/exit=0 不得误伤）；B 端到端 6：首行在退出前到达（流式）· 横幅字段 · 运行中 live json · 运行中日志已有首行 · 结束态与台账 log · hidden 模式；C 接线 3；D 进度读取器 3：`_tk_live` 新鲜⇒返回 / 不在跑·已结束·陈旧⇒空 / 页面按 live_text 渲染）"),
    # ★R360b（2026-10-23 业主「另外，python也存在同样的问题」）：
    #   自动启动的 python 服务窗口也是全空的（WMI 起 cmd + `>>` 重定向）⇒ 必须 ShowWindow=0；
    #   同时钉住"31 个任务启动器全部走包装器"（否则那条路径又回到"只有任务框"）。
    ("test_console_windows.py", "★R360b 控制台窗口必须有内容或不可见（A1 判定器三条样本 / A2 反证裸 Create / A3 三个真实脚本无裸 Create / A5 反证删 ShowWindow=0 必红 / A4 31 个任务启动器全走 data/task_run.py / C1 登记）"),
    # ★R361（2026-11-18 业主「几秒内闪现又消失的任务不弹窗、后台跑；每一步在对话框可见」）：
    #   隐藏类任务的注册动作改 pythonw + data/task_launch.py（GUI 子系统 ⇒ 无控制台可闪）。
    ("test_task_launch.py", "★R361 秒级任务零窗口启动器（A1/A2 真实配置 hidden/visible / A3 反证 show|hide 翻转 / A4 命令形状 pythonw vs python / A5/A6 spawn 旗标与 cwd·stdin / A7 --print-plan 端到端 / B1/B2 活体隐藏真跑 + 临时台账 / ★R364 B3 静默脚本启动行+心跳 / C1/C2 步骤时间线正反证 / D1/D2 注册动作与 _action_target / E1 配置键 / ★E2 watcher 走 task_launch）"),
    # ★R362（2026-11-18 业主「数据源健康 … 1 项滞后：audit」）：
    #   卡片必须能解释"停了多久/谁在产出/怎么恢复"，且 dev_auto 熔断 >1 天要报红。
    ("test_data_health_card.py", "★R362 数据源健康卡片可诊断性（label/producer/age_txt/stale_txt / _fmt_age_h 三档 / stale⇔stale_txt / dev_auto_state 正反证 / 接线 / 线上 audit 不滞后 / ★运营闸门：熔断>1天报红）"),
    # ★R363（2026-11-18 业主「factor_backtest 当前为空表」）：
    #   表其实是"缺失"；真因是 daily_scores 无 date 列（数据日在文件名）。
    ("test_factor_backtest_chain.py", "★R363 因子全量回测链路（文件名数据日 / _norm_date / ★活体无 date 列仍可读 / 旧形态归一 / 线上表 8 列和 date_range / 页面 missing·hint 三态 / live_db_view n>0）"),
    # ★R365（2026-11-18 业主「日志里的跳过、未安装、未配置」）：
    #   可选数据源本地优先 + 未配置静默降级；TUSHARE_TOKEN 可启用。
    ("test_optional_sources.py", "★R365 可选数据源噪声治理（token 判定/反证 / 本地资金流 / get_top·cyq 静默 None / 估值本地降级 / _skip_missing 静默 / hist_mv 未启用 rc=0 / --status 能力行）"),
    # ★R367（2026-11-18 业主「加权结果…实战权重未生效（样本不足）」）：
    #   live_w=0 + db_view 不透传 live_state ⇒ 页面误报；本组钉住"真的融合"。
    ("test_live_weights.py", "★R367 因子实战权重（生产 live_w>0/默认值 / mode=on 且 composite≠bt_rank / live_db_view 透传 live_state / 页面 off·insufficient·on 三支 + 融合因子块 / 两条归因分支反证）"),
    # ★R369（2026-11-18 18:00 业主「Deck 守护失败: ensure_deck.py timed out after 60 seconds」）：
    #   ensure_harness 同步 60s + 重启 node 路径错 ⇒ 守护变慢/3080 起不来；本组钉住快路径与异步。
    ("test_ensure_deck_fast.py", "★R369 Deck 守护快路径（no_side 跳过全部侧任务/ no_etf 只跳 ETF/无参全调三条互证 / dev_auto --no-side+timeout180 / _ensure_harness 异步 / harness 重启 DETACHED / 活体 --no-side <30s）"),
    # ★R370（2026-11-18 业主「所有定时任务…多任务、多线程并行」）：
    #   硬件预算统一 + AstockSync 独立库并行；本组钉住"不是假装并行"。
    ("test_parallel_policy.py", "★R370 CPU/内存并行策略（14T/31.5G 预算 · task_run 继承 DSQ_*_WORKERS/OMP+窗口「并行策略」 · AstockSync --parallel-io 子进程/合并报告 · 配置接线 · 活体并行骨架）"),
    ("test_harness_kernel.py", "★R371 控制—Deepharness 统一内核 + 技能移植（桌面 app.asar 优先/随包回退 · 启动规格 · 桥接 0.2.2 liveRoots/startActivation/Agent Preset/异步 zstd · 13 个量化技能在 ~/.dsh/skills · 登记）"),
    # ★R374（2026-11-21 业主「数据—总览有黄色和红色的报错」）：
    #   「一键更新」被自己的 provisional 占位标记挡住（venv python.exe 是转发器 ⇒ Popen.pid ≠ 子进程 pid）
    #   ⇒ 数据停在 11-19；同轮把「跑早了」「缺凭据」从红色失败里分出来。
    ("test_update_lock.py", "★R374 一键更新占位标记（令牌握手 / 占位自愈 / [跳过源]≠失败 / 尚未收盘=中性待办 / futures_basis 链首 akshare / no_op 含 _produced / 上游受限 blocked 三态）"),
    # ★R344（2026-10-13 业主报障「『任务』页 LWQuant-DevDriver 显示 18:22:15 任务被终止
    #   （rc=1073807364）· ⚠ 已超过刷新窗口 · 日志末行：Deck 守护: 健康 · 本日跑过但没成功」）：
    #   机器睡眠/关机时系统以 0x40010004 收回进程 ⇒ 必须与"任务自身失败"分说，并用系统事件日志
    #   （Kernel-Power 42/107/187 + 电源疑难解答）取证「停摆 43 分钟」；本日中断痕迹不因补跑成功消失。
    # ★R340（2026-10-10 业主任务「检查『数据』各项功能，对存在的缺陷进行修复优化」）：
    #   一页五 Tab 的**跨端口径** —— ①「上游按规矩没数据」（explained）同一条判据必须出现在
    #   runState/issueOf/counts/healthOf/badArr **五个判定点**（修复前只有 3 个 ⇒ minute_bar
    #   一个域把 14 个数据源染成「有失败/空响应」，实测 20 红 → 6 红）；
    #   ②「任务」页三修：宽限期内不得写「本日到点没跑」、计划任务回读**失败**不得算已完成、
    #   stale 必须与 missed 同尺（实测 18/30 → 11/30 全程 missed>0）；
    #   ③「因子实战库」live_eff 全 0 也要提示未融合（600 行实测）；
    #   ④ ★本机无 node ⇒ 用真 V8（py-mini-racer）编译 ui_v2/pages/*.html 全部内联脚本做语法闸门。
    ("test_data_page_semantics.py", "数据页跨 Tab 口径（PASS 13 / FAIL 0；5 判定点同源 + 任务页三修 + 真 V8 内联 JS 语法闸门 + 5 反证）"),
    ("test_field_fill_rate.py", "★2026-11-08 字段填充率：amount/turn 不得整片为空（qfq≥95% / none≥60%，北交所不计分母，含反证）"),
    ("test_task_health.py", "★R660 任务健康（**合并判据**：台账 ∪ schtasks，见 data/task_verdict.py）——A1-A8 逐状态反证（台账 rc=0 压过被拒／台账失败压过 schtasks=0／refused／never／partial／interrupted／过期回落／在跑≠never）+ B1-B5（failed 零容忍·ALLOW 自缩·覆盖全登记·非 healthy 逐条出声）"),
    # ★R658（2026-11-26）：R657 把 LWQuant-GbbqRefresh 写进 config/tasks.yaml 却没装机
    #   （实测配置 36 / 机器 35），而三条既有任务守卫都抓不住：
    #   test_task_registry_parity 只比仓内三清单 / test_sched_canonical 只查分区等式（missing=1 照样成立）/
    #   test_task_health 只看已装机任务的 Last Result。本组补「配置 ⊆ 机器」这个交集。
    ("test_task_install_parity.py", "★R658 任务登记↔装机一致性（配置 36 == 机器 36；缺失/未登记/挂账自缩 5 反证 + 空清单防假绿）"),
    # ★R659（2026-11-26 业主「自主推进」第 2 轮）：R658 现场发现「跑一次 install_tasks --install
    #   会把 36 个任务的 Last Result 全重置为 267011」⇒ 两个任务守卫同时变绿而任务一次没跑。
    #   本组钉住"重装前必须备份 XML+运行史、必须留可被守卫消费的标记"。
    ("test_task_install_backup.py", "★R659 重装前备份运行史（XML+history+report 标记 / 顺序在重建前 / dry 不备份 / 只留 5 份 + 出声：全表 267011 有无标记）"),
    # ★R663（2026-11-26 第 6 轮）：AGENTS.md 是**整文件载入**且上限 65,536 B，超了**静默截断**
    #   （尾部「数据边界/工作方式」整段消失，本仓已踩过一次）。R662 压缩后实测 54,633 B ⇒ 离上限只剩 10.9 KB，
    #   而「最近一次改造记录」是累加式单行 ⇒ 必须把"撞线"变成守卫红，而不是等它悄悄发生。
    ("test_agents_budget.py", "★R663 AGENTS.md 体积与结构预算（<60,000 B / 指针单行 ≤3,500 字符 / 尾部两章节必须完整 + A1/A2 反证；HARNESS 上限 65,536 B 静默截断）"),
    # ★R664：`CHANGELOG.md` 是**用户可见**发布日志（`update.py`/`build_update.py` 的 KEEP_ONLY 里保留），
    #   实测停在 2026-11-21 而逐日记录已到 2026-11-26（5 天/近 300 轮无更新，含"回测数字会变"的 qfq 修复）。
    ("test_changelog_freshness.py", "★R664 CHANGELOG 不得落后逐日记录（最新条目 ≥ docs 最新 −3 天 + 首条必须最新 + A1/A2 反证）"),
    # ★R669（2026-11-27 第 12 轮）：`dev_auto` 每 4h 调的 `health_scan.py --quiet` **一直崩**
    #   （`_fz_txt` 未绑定 → UnboundLocalError），日志却写成「健康扫描: 无输出」看起来像正常；
    #   同段还有"摘要 print 被缩进进 if _mis_n:"的第二个 bug（无时点不一致时静默成功）。
    ("test_health_scan_cli.py", "★R669 health_scan CLI 契约（--quiet 不得抛异常 / stdout 必须空 / rc 只能 0|1 / ★AST：if _mis_n: 分支内不得 print）"),
    # ★R671：`finance_report` 的**量纲级脏值**（负营收 / 9.9e14 元）已登记成上界；任何增长立刻红。
    ("test_finance_report_quality.py", "★R671/R672/R675 finance_report 脏值登记闸门（revenue<0 或四列 |v|>1e5 亿；各期上界 0/0/0 + 负营收≤42 + 同比 ≤66/14 + B3 防幽灵期 + ★B6 两张 finance.db 表须有契约）"),
    # ★R672：金额单位归一的判据（`to_yi(*parse_amount())`）；旧规则把 [1e4,1e7) 的「元」当「亿」⇒ 1e8 倍错。
    ("test_finance_units.py", "★R672/R676 财务金额单位归一（parse_amount 是否带单位 + to_yi 带单位一律 ÷1e8；A2 反证旧规则在 [1e4,1e7) 错 1e8 倍 + B1 静态接线 + B2 活体样例 + ★B3/B4 risk.stock_risk.to_ratio 必须委托 as_ratio 且行为逐点等价）"),
    # ★R673：`finance_ext` 的"填充率"会骗人 —— 24 列真 NULL + 大量 0.0 充数。核心列有效性 + 死列不新增。
    ("test_finance_ext_fill.py", "★R673 finance_ext 列可用性（核心 8 列有效值率 ≥90% + 三表全空列 24/3/2 不得新增 + A1 三态反证；★0 与「未披露」不可区分）"),
    # ★R681：除权日 preclose 修复的验收（修复器曾不幂等 ⇒ 161 行积压；verify 判据曾用错连接键）。
    ("test_bars_preclose_exdate.py", "★R681/R682 除权日 preclose 修复验收（板块上限 10/20/30 + 硬违规≤6 + 备份 full_code 100% + 备份不缩水 + ★回滚演练 --rollback --db 副本 + --db 缺库必拒 + A1 反证）"),
    # ★R683：`put_daily_batch` 原来不维护 bar_meta ⇒ 5,109 条漂移（rows/起止日）；已修源头+存量。
    ("test_bar_meta_consistency.py", "★R683 bar_meta 与真实行数一致（漂移≤0 + 覆盖全部分组 + A1 四态反证；约 12 秒）"),
    # ★R695：`margin_stock` 四列缺陷（2026-10-02 修）不许复发 —— 恒等式 + NULL + 鲜度。
    ("test_margin_stock_contract.py", "★R695 margin_stock 四列口径（4 列无 NULL + 融资/融券恒等式违约=0 + MAX(date)≤10 天 + A1 列义互换反证）"),
    # ★R697（2026-11-27 业主「参照 khQuant 增加 SQL 查询界面，组合条件查看每个库/表」）：
    #   只读 SQL 控制台（数据页 Tab 9）—— 写语句/多语句/越权路径在语句层拒绝；数字绑定与
    #   前导零代码用临时库逐条对拍；★裸 COUNT(*) 走 OP_Count 不进 VM，超时只有 interrupt 拦得住。
    ("test_sql_console.py", "★R697 SQL 查询控制台（A 写语句/多语句/越权/上限夹紧 12 反证 + B 临时库语义 20 项（数字绑定/前导零/LIKE 转义/BETWEEN/分页/DESCRIBE/BLOB）+ C 契约接线 + D 超时 0.3s + E 活体）"),
    # ★R716（2026-11-29 业主「dsh quant 接口过于耗时，请修复优化」）：门户「API 接口状态」
    #   慢端点的**性能回归**守卫 —— 目录索引等价性、funnel 源头 COUNT、latest_trade_date 索引前缀、
    #   system_live 不再起 60 次子进程、慢端点热态预算。
    ("test_live_api_perf.py", "★R716 门户慢端点性能回归（_fast_glob 与 glob 等价 3 项 + 索引命中 3 项 + funnel 源头缓存=C* 直接 COUNT + latest_trade_date<2s + system_live collect 热态<400ms/36 条 next_schedule + 6 个慢端点预算）"),
    # ★R718（2026-11-29 业主「显示错误，请修复优化」）：中证指数估值取数卡死 28 分钟的根因
    #   （akshare 内部 pd.read_excel(url) 无 timeout）+ 404 误报为失败 + 日期写出 8 位混表。
    ("test_index_valuation_csi.py", "★R718 中证指数估值取数（日期归一 6 形态 / 合成 xls 解析与字段口径 / 404→CSINotFound 且不计 fail + 30 天缓存 / 超时不拖垮整轮 / 静态禁回无超时 read_excel / 实网软断言）"),
    # ★R719（2026-11-29 业主「run_update 的红色失败项」）：moneyflow 的 2.88GB 陈旧 WAL 让
    #   每个只读连接 open 回放 2.2~2.8s ⇒ /api/live/moneyflow 27s ⇒ 健康扫描探测超时假红；
    #   同时给「非 200 一律重试」与两个实测预算（ranking_v2 1800s / pitch_replay 2700s）上锁。
    ("test_moneyflow_wal.py", "★R719 WAL 截断纪律 + 探测预算（实测库 -wal<256MB 且 open<1s / 临时库 checkpoint(TRUNCATE) 归零反证 / build 两处收尾接线 / health_scan 非 200 一律重试 + _SLOW 分级 / dev_auto 两个超时预算）"),
    # ★R720（2026-11-29 业主截图「因子池评估满屏 跳过：无横截面计算入口」）：rs_*（散户情绪 20 个）
    #   与 fx_*（工厂公式 188 个）两族在 lifecycle 分发链里**漏接线** ⇒ 208 个因子永远拿不到 ICIR。
    ("test_factor_family_entries.py", "★R720 因子池两族接线（rs_/fx_ 静态分支 + 188 个 fx 名字全部对上工厂档案 tokens + 真面板求值非空 + 未知名字抛错反证 + 缺字段如实失败反证 + 断点丢弃『能力缺失』保留『样本不足』 + 扩展域预加载时序）"),
    # ★R721（2026-11-29 业主「读所有任务日志，对失败的项全面修复优化」）：48h 日志里 DatasourceUpdate
    #   连续三天的四个红点 —— fetch_quality 的 `_f` 局部遮蔽（每只票都判失败）、moneyflow 每天重写
    #   1,230 万行（超时 >1200s）、_bars_col 全表扫 4,562 万行（600s 超时）、技能包路径写死 Administrator。
    ("test_pipeline_failure_fixes.py", "★R721 日链红项根因（fetch_quality `_f` 遮蔽 AST 反证 + 空结果 nodata 通道 + plan_incremental 三态 + collect_amounts(only_dates) + _bars_col 下推反证 + 技能包路径环境推导）"),
    # ★R722/R723（2026-11-30 业主「修复 3 个 false」「核实修复含红色×和感叹号」）：数据审计 3 个 WARN
    #   的判据修正（A4 次新股 / C1 停牌填充 bar / C4 板块限价 + 只算原始价）+ preclose 脏值修复脚本 +
    #   管道健康「数据日 vs 最新交易日」口径（timing 只在交易日产出，周一早上必假红）。
    ("test_audit_false_alarm_fixes.py", "★R722/R723 审计假红与管道红叉（A4 上市满1年口径 / C1 volume>0 / C4 板块限价+adjust=none / preclose 修复只捞脏值且幂等 / _freshness 四态 + 96h 上限 / 数据日键识别）"),
    # ★R728（2026-12-01 业主「该任务运行时间，紧接上一任务完成时间，提升运行效率」）：排期只有墙钟 ⇒
    #   AstockSync 16:56:33 收尾、Moneyflow 死等 17:25:00（空转 28.5 分钟）⇒ 新增 chain 链式触发。
    ("test_task_chain.py", "★R728 任务链式触发（validate 六类坏声明反证 + 跨零点 window + should_skip 四态 + chain_after_run 五道闸门 + dryrun/关闭熔断 + 真配置接线 + 活体真跑 task_run 核『上游收尾打链式行』『下游本日已成功必须 SKIP』）"),
    # ★R736（2026-12-02 业主「DailyPipeline 失败 rc=1 请修复优化」）：择时红绿灯每轮 >1200s 超时，
    #   根因 = load_eq 全量重建的大 SQL 在 4,570 万行/12GB bars.db 上被规划成逐行探测。
    ("test_traffic_light_eq.py", "★R736 全池等权月收益重建（合成库反证月末取数/停牌票/等权均值/切片==全量 + 静态禁回『单条大 SQL + GROUP BY code,月』形态 + 真库样本月末一致 + 切片 <60s）"),
    # ★2026-12-06（业主「把 Vibe-Trading 的量化/回测/因子/策略优势功能移植到 dsh quant」）：
    #   quantlab 五套守卫 —— 数学原语 / 回测诊断 / 478 alpha+严格基准 / 策略衰减 / 真实数据端到端 / API。
    ("test_quantlab_core.py", "★2026-12-06 quantlab/core：19 个数学原语模块 + 34 条数值自检 + provenance 纪律 + 缺依赖只在调用期降级（反证：BS 判据区分力、DSR 单调、ADF 无 statsmodels）"),
    ("test_quantlab_analysis.py", "★2026-12-06 quantlab/analysis：指标/回撤区间/风险透视/验证/优化器（反证：period_returns 恒等式、回撤段数与核心层一致、风险贡献可加、自助法分开噪声与 edge、无网络依赖）"),
    ("test_quantlab_factors.py", "★2026-12-06 quantlab/factors：478 alpha 库存与各库计数 + 478 全量 compute 扫描 + provenance（反证：未知 alpha 报错、缺列 SkipAlpha、前瞻收益真前瞻、IC 区分力）"),
    ("test_quantlab_strategy.py", "★2026-12-06 quantlab/strategy：策略库 SQLite 往返/幂等 + 衰减判定（稳定 healthy vs 骤降 critical，horizon 改结论）+ 反过拟合守卫 + 证据门 fail-closed + 默认路径不落生产"),
    ("test_quantlab_adapters.py", "★2026-12-06 quantlab/adapters 真实数据端到端：bars.db 宽表收益口径恒等 + 基准到数据日 + PIT 池 + academic 基准随机对照 + 回测深度体检（回撤区间/DSR/JSON 安全）+ 篮子风险贡献可加 + regime 反证 + 只读"),
    ("test_quantlab_api.py", "★2026-12-06 quantlab deck API：11 端点齐备 + 严格 JSON 安全与体积预算 + 未知 zoo/坏 key/空 weights 全 ok:false 不抛 + 缓存 + CLI rc=0 + 只读不落文件"),
    ("test_quantlab_followups.py", "★2026-12-06 quantlab 三项后续：① `--zoo all` 存活表（同面板口径 / 计数自洽 / 归档读回 / 库级失败显式 / 同式去重）② 衰减日更（计数合计=在池数 / 稳定vs骤降反证 / **只提示：factor_pool.db 一字节不动** / 日链 soft=True / 子进程入口）③ 持仓风险（Σ贡献=年化波动 / 名称来自 stock_basic / 无行情必失败 / 页面+路由接线 / API 缓存）"),
    ("test_quantlab_fundamental.py", "★2026-12-06 quantlab 财务/估值宽表（PIT）：20 列覆盖率 / **2024 年报只在公告日 2025-04-03 可见（前一日仍是三季报 TTM）** / **累计→单季判定往返 + 单季不误判** / pb×权益≈close×股本跨源一致 / fundamental zoo **20/20 可测** / 空面板与指数代码反证 / 三库只读 / 存活表 5/5 库"),
    ("test_datafeed_probe.py", "★R797 数据下载层加固：920→BJ 代码映射与 code_norm 同口径 / 探针总预算（慢源标 timeout 不拖整批）/ 并发（3×1s<2.2s）/ TTL 缓存与 force 重探 / 单源失败隔离（统计两类都记）/ fetch 单源超时降级 / 子集探针不污染共享缓存"),
]

print("== R38 组：既有 stress 套件接入（防「漂移检测器无人跑」）==")

for fname, what in SUITES:
    p = BASE / "validation" / fname
    if not p.exists():
        check("存在 " + fname, False, "文件缺失")
        continue
    try:
        r = subprocess.run([PY, "-B", "-X", "utf8", str(p)], cwd=str(BASE),
                           capture_output=True, timeout=600)
        rc = r.returncode
        _out = (r.stdout or b"").decode("utf-8", "replace")
        _err = (r.stderr or b"").decode("utf-8", "replace")
        tail = _out.strip().splitlines()
        tail = " | ".join(tail[-1:])[:110]
        if rc != 0:
            # ★R387：失败即把完整输出落盘（此前只留 110 字尾部片段 ⇒ 事后无法定位）
            try:
                _fd = BASE / "_tmp" / "suite_fail"
                _fd.mkdir(parents=True, exist_ok=True)
                _fp = _fd / (fname.replace(".py", "") + ".log")
                _fp.write_text("rc=%s" % rc + "\n--- stdout ---\n" + _out + "\n--- stderr ---\n" + _err,
                               encoding="utf-8")
                tail = (tail + " ｜ 全文: " + str(_fp.relative_to(BASE)))[:200]
            except Exception:
                pass
    except subprocess.TimeoutExpired:
        rc, tail = 599, "超时 (>600s)"
    # ★退出码为准（两份套件都是 `sys.exit(1 if FAILS else 0)` 的约定）
    check("%s rc==0  (%s)" % (fname, what), rc == 0, "rc=%s  尾部=%s" % (rc, tail))

print()
print("=" * 64)
print("PASS %d / FAIL %d" % (len(PASSES), len(FAILS)))
if FAILS:
    for f in FAILS:
        print("   XX " + f)
sys.exit(1 if FAILS else 0)
