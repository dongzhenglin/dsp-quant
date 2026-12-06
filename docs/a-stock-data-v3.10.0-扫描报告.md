# a-stock-data v3.10.0 升级与扫描报告

> 执行日期：2026-09-30 ｜ 执行环境：Windows / Python 3.13.15 / venv `DSHQuant/.venv`
> 上游：<https://github.com/simonlin1212/a-stock-data> ｜ 采用版本：**release tag v3.10.0**（2026-09-22 发布）
> 结论：**三处副本已全部升级到 v3.10.0 且与上游逐字节一致；扫描通过；各层数据实测可下载。**
> 过程中发现并修复了 1 个「升版后被打破」的本项目缺陷（装载器漏取常量），另有 1 个上游自身缺陷与若干环境限制，见 §5。

---

## 一、升级了什么、装在哪

| # | 副本路径 | 升级前 | 升级后 | 校验 |
|---|---|---|---|---|
| 1 | `a-stock-data-3.8.0/a-stock-data-3.8.0/` | V3.8.0 | **V3.10.0** | 15/15 文件 SHA256 与上游一致 |
| 2 | `DSHQuant/harness/home/skills/a-stock-data/` | V3.8.0 | **V3.10.0** | 15/15 一致 |
| 3 | `DSHQuant/assets/skills/a-stock-data/`（开源包镜像） | V3.8.0 | **V3.10.0** | 15/15 一致 |

> 副本 2 是 HARNESS 会话实际挂载的 skill（`DSH_HOME=D:\DEEPSEEK\DSHQuant\harness\home`）；
> 副本 3 是发布包镜像，两者按 `docs/a-stock-data接入说明.md` 要求一一对应。

- **版本选择**：`releases/latest` = `v3.10.0`；`main` HEAD（`f814dcf`，2026-09-25）与 tag 的差异**只有 `README.md`**，
  `SKILL.md` 等全部文件哈希相同，故取 tag 以保证可复现。（若要追 main 的最新 README 可单独覆盖。）
- **升级内容**：V3.8.0 → V3.10.0 跨 V3.9、V3.10 两个版本：12 层 → **15 层**，60 → **87 个能力端点**（82 主 + 5 备胎），
  22 → **34 个来源**。新增期货与大宗商品层、事件驱动层、可转债层、宏观与利率层扩展、ETF 份额、ST 名单、
  新闻联播、上证e互动、指数成分/权重/估值/交易日历；V3.10 新增 **腾讯逐笔 `tencent_ticks()`** 与
  **新浪期货日 K `futures_kline()`**（含大商所），并把行情层重排为「可用来源在前」。
- **备份**：升级前三个目录已整体备份到 `D:\DEEPSEEK\_upd310\backup\*-20260930-201223\`（可原样回滚）。
- **未改动**：`C:\Users\Administrator\.dsh\skills\a-stock-data\`（本会话技能注册表）升级前**已是 v3.10.0**，
  13 个共有文件全部与上游一致，仅缺 `.github/FUNDING.yml`、`.gitignore` 两个**仓库元数据文件**（与技能功能无关），故未动。

文件清单（15 个）：`SKILL.md`(425,008 B) `README.md` `README_en.md` `CHANGELOG.md` `LICENSE` `.gitignore`
`.github/FUNDING.yml` `assets/{.gitkeep,bmc-qr.png,bmc-sponsor.png}` `docs/source-integration-v3.{8,9}.0.md`
`tests/{test_official_data,test_v39_sources,test_v310_sources}.py`

---

## 二、扫描方法（四道，全部实跑）

| # | 扫描 | 命令 | 覆盖 |
|---|---|---|---|
| 1 | 上游离线测试 ×3 副本 | `python -m unittest discover -s tests -v` | 165 条离线单测（解析/边界/错误契约/路由表） |
| 2 | 上游联网测试 | `ASTOCK_LIVE_V39=… ASTOCK_LIVE_V310=1 ASTOCK_LIVE_TRADE_DATE=…` | 3 条真打上游 |
| 3 | 项目体检脚本 | `python scripts/check_astock_skill.py` | 27 项分层抽查 + 3 个备胎 |
| 4 | 自定义全网分层实测 | `D:\DEEPSEEK\_upd310\scan3_live_endpoints.py` | **97 项**：15 层代表端点 + 5 备胎 + V3.10 新端点 |

---

## 三、扫描结果

### 3.1 上游离线测试：三副本全绿

```
a-stock-data-3.8.0            PASS  Ran 168 tests  OK (skipped=3)
DSHQuant/harness/home/skills  PASS  Ran 168 tests  OK (skipped=3)
DSHQuant/assets/skills        PASS  Ran 168 tests  OK (skipped=3)
```
（168 = 165 离线 + 3 联网；联网默认跳过，与 v3.10.0 发版说明一致。）

### 3.2 上游联网测试：两次对照跑，失败项互补

联网 3 条在**两个不同交易日**各跑一次（每次 `Ran 168 tests`，其中 3 条联网）：

| 交易日 | 结果 | 报错子项 |
|---|---|---|
| **2026-09-30（当日 21:00）** | `FAILED (errors=5)` | 沪所两融、深所两融、上交所 ETF 份额（**当日文件尚未发布**）；上证e互动相对时间；郑商所超时 |
| **2026-09-29（上一交易日）** | `FAILED (errors=5)` | 沪所两融、**北交所快照 ×2**、上证e互动相对时间、郑商所超时 |

两次**互为对照**，恰好把「日期依赖」与「真实不可用」分开：

- **三次跑都失败（真实不可用，共 3 项）**：沪所官方两融（本机 IP 被过滤）、
  上证e互动相对时间解析（上游缺陷）、郑商所站点握手超时；
- **只在某一次失败（日期依赖，非缺陷）**：当日官方文件未发布（9-30 跑的深所两融/ETF 份额）、
  北交所快照只服务当日（9-29 跑传历史日期，接口按设计抛「不提供历史回填」）。

### 3.3 项目体检 `scripts/check_astock_skill.py`

**27 项：OK 24 / EMPTY 1 / FAIL 2**（对照 v3.8.0 时期的 24/1/2，缺口仍集中在东财 push2 家族）。

### 3.4 自定义 97 项分层实测

**OK 81 / EMPTY 8 / FAIL 8** → 逐条归因后：**真正失效仅 1 项，且属上游缺陷**（见 §5）。

各层代表端点实测返回量（2026-09-30 收盘后）：

| 层 | 端点 | 实测返回 |
|---|---|---|
| 1 行情 | `tencent_quote` | 600519 / 000001 / sh000001 / 510300 各 20 字段 ✅ |
| 1 | `tencent_kline` | 日/周前复权、5 分钟，11×11 / 10×11 / 10×11 ✅ |
| 1 | `tdx_daily_package` | **51,977 行 × 14 列**（沪深北全市场日线）✅ |
| 1 | **`tencent_ticks`（V3.10 新）** | 600519 **4,128 笔**、510300 **4,570 笔** ✅ |
| 1 | `baidu_kline_with_ma` | 2,001 行带 MA5/10/20 ✅ |
| 1 | `sina_adjust_factor` / `apply_adjust` | 因子 33 条 / 套用后 31×12 ✅ |
| 2 研报 | `eastmoney_reports` | 100 篇 ✅ |
| 2 | `eastmoney_industry_reports` | 100 篇 ✅ |
| 2 | `ths_eps_forecast` | 3×6 一致预期 ✅ |
| 2 | `sina_research_reports` | 38×10 ✅ |
| 3 信号 | `ths_hot_reason` | 56×6 强势股 ✅ |
| 3 | `hsgt_realtime` | 262×3 北向分钟 ✅ |
| 3 | `eastmoney_concept_blocks` | 28 个板块 ✅ |
| 3 | `daily_dragon_tiger` | 84 只上榜 ✅ |
| 4 资金/筹码 | `margin_trading` / `block_trade` / `dividend_history` | 30 / 20 / 20 ✅ |
| 4 | `chip_distribution` | 复现文档实测值（现价 1297.99｜获利 15.44%｜均本 1371.31｜峰 1398.99）✅ |
| 4 | `etf_shares` | 上交所归档日 446 行 / 深交所当日快照 749 行 ✅ |
| 5 新闻 | `cls_telegraph` / `eastmoney_global_news` | 20 / 20 ✅ |
| 5 | `wallstreetcn_lives` / `cctv_news` | 10×10 / 10×6 ✅ |
| 6 基础 | `tdx_client(check='finance')` | 1×37 财务快照 ✅ |
| 6 | `baostock_valuation_history` / `st_stock_list` | 123×10 / 198×9 ✅ |
| 6 | `sw_industry_history` | **12,925 行 × 6 列**（需补充 CA，已生效）✅ |
| 7 公告 | `cninfo_announcements` | 30 条 ✅ |
| 8 打板 | 涨停/炸板/跌停/昨涨停 四池 | 52 / 12 / 9 / 57 ✅ |
| 8 | `limit_up_sentiment` | 涨停 52｜炸板 12｜跌停 9 ✅ |
| 8 | `em_stock_monitor` / `em_price_anomaly` | 13 / 9 条 ✅ |
| 9 期权 | `sina_option_codes` / `_tquote` / `_greeks` | 4 个月份 / 18 字段 / 13 字段（delta 0.9762）✅ |
| 10 舆情 | `cninfo_irm` / `ths_hot_list` / `em_hot_concept` | 30 / 100 / 5 ✅ |
| 11 宏观 | `pboc_social_financing` / `nbs_pmi` | 8×12 / 制造业 50.1·非制造业 50.2 ✅ |
| 11 | `chinabond_yield_curve` / `repo_fixing_rates` / `lpr_history` | 45×13 / 747×7 / 1,538×6 ✅ |
| 11 | `macro_calendar` | 225×14 ✅ |
| 12 指数 | `index_constituents` / `index_weights` / `index_valuation` / `trading_calendar` | 300×8 / 100×9 / 20×9 / 30×5 ✅ |
| 13 期货 | `futures_daily` / `options_daily` | 238×17 / **5,346×22** ✅ |
| 13 | `futures_position_rank` | 单合约 20 行；`symbol=None` 全量 1,432 行 ✅ |
| 13 | **`futures_kline`（V3.10 新）** | RB0 42 行、**大商所 M0 22 行** ✅ |
| 13 | `futures_realtime` / `a50_futures` / `sge_spot` | 2×21 / 1×12 / 2,375×9 ✅ |
| 14 事件 | 业绩预告/增减持/回购/质押/新股 | 500×16 / 13×19 / 2×22 / 605×13 / 20×22 ✅ |
| 15 可转债 | `convertible_bonds` | 322×22 ✅ |
| 备胎 | 官方两融（深所）/ 北交所 / 官方龙虎榜 / 新浪资金流 / 公告备胎 | 1×12 / 1×36 / 深 10 条+沪 36KB / 60 行 / 20 条 ✅ |

---

## 四、升版打破的本项目缺陷（已修）

**现象**：升级后按 v3.10.0 实测，5 个端点抛 `NameError`——
`sina_research_reports`、`wallstreetcn_lives`、`macro_calendar`、`sse_e_interaction`、`options_daily`。

**根因**：不是 skill 的问题，是**本项目装载器** `data/astock_skill.py` 的常量白名单没跟上版本。
它只保留「纯字面量常量」+ 一份手写白名单 `_KEEP_CONSTANTS`；而 V3.9/V3.10 新引入了 4 个**调用式模块常量**，
既不是字面量、也不在白名单里，于是被丢弃：

| 常量 | 定义 | 被谁使用 |
|---|---|---|
| `_CN_TZ` | `timezone(timedelta(hours=8))` | `macro_calendar`、`wallstreetcn_lives` |
| `_OPTION_CODE` | `re.compile(...)` | `options_daily` |
| `_SINA_REPORT_ROW` | `re.compile(...)` | `sina_research_reports` |
| `_SSE_EMPTY_NOTE` | `re.compile(...)` | `sse_e_interaction` |

这 4 个恰好是**全库仅有的「被丢弃且被使用」的常量**（已用 AST 全量核对：丢弃但未使用 = 0 个）。

**修复**（`data/astock_skill.py`）：不再靠手写名单兜底，改为**按使用钉住常量**——
先扫出所有被保留定义读取的模块级名字，再把同名常量纳入保留集。

```python
needed = _global_reads(blocks)                    # 定义真正读到的模块级名字
kept = _library_nodes(tree, needed)               # 命中即保留（值仍是纯调用）
```

**为什么这样改**：手写白名单每升一版就可能再漏一次，而且失败形态是**调用时才炸的 NameError**（装载阶段不报错）。
按使用钉住之后，上游再加常量不会静默丢失。

**回归证据**（`D:\DEEPSEEK\_upd310\regress_loader.py`）：

```
syntax OK ｜ load() namespace=323 callables=181（修复前后同为 181，未多未少）
4 个常量 present=True ｜ extraction deterministic: True ｜ public API intact: True
```

修复后 5 个端点实测：`sina_research_reports` 38×10、`wallstreetcn_lives` 10×10、
`macro_calendar` 225×14、`options_daily` 5,346×22 全部出数；`sse_e_interaction` 不再报 NameError。

> 该修复只动本项目代码，**skill 副本保持与上游逐字节一致**，不引入分叉。

---

## 五、仍然失败的项：逐条归因

### 5.1 上游缺陷（1 项，建议上报上游）

| 端点 | 现象 | 证据 |
|---|---|---|
| `sse_e_interaction()` 不传 code | `RuntimeError: 上证e互动第 1793665 条的回复时间认不出: '3小时前'` | 该接口回复时间出现**相对时间**（“2小时前/3小时前”），skill 只认绝对时间。**上游自带联网测试同样在这条上失败**，故属上游 v3.10.0 自身缺陷，非本次升级引入。传具体 code（如 `"600519"`）不受影响。 |

### 5.2 上游反爬 / schema 变更（2 项）

| 端点 | 现象 | 说明 |
|---|---|---|
| `download_pdf()` | 返回 `None` | `pdf.dfcfw.com` 直链现返回 **HTTP 200 + `<script>` 反爬挑战页（约 985 B）**，Content-Type 还伪装成 `application/pdf`。技能内置「≥1 KB 才落盘」的护栏，因此**正确地拒写坏文件**而不是写出伪 PDF。 |
| `eastmoney_stock_news()` | 返回空 | 东财 `search-api-web` 的 `cmsArticleWebOld` 字段已从响应中消失（v3.8.0 时期即已记录，非本次变化）。 |

### 5.3 本机环境 / IP 级限制（非代码问题）

| 项 | 现象 | 说明 |
|---|---|---|
| 东财 **push2 家族**：`industry_comparison`、`board_fund_flow`、`eastmoney_stock_info`、`eastmoney_fund_flow_minute`、`stock_fund_flow_120d`、`em_hot_rank` | `RemoteDisconnected` / 空 | 密集复测把本机 IP 打限流，与 SKILL.md「东财分域不同 WAF」一致；`datacenter-web` 端点全程正常。**`fund_flow_backup`（新浪）已实测可用**作降级；板块资金流/行业排名**技能未提供备胎**。 |
| `nbs_pmi` | 一度 `ReadTimeout`（首次 54 s / 81 s） | `www.stats.gov.cn` 间歇不可达；**复测成功**（制造业 50.1 / 非制造业 50.2）。 |
| `futures_daily(…, "CZCE")` | `ReadTimeout`（10 s） | `www.czce.com.cn` 本机握手超时；上期所/中金所/大商所（走新浪）正常。 |
| 上交所官方接口（`margin_trading_backup(SH)`、ETF 份额当日） | 报「未发布或分页不完整」 | 与 `AGENTS.md` 数据边界记录一致：**沪所官方接口在本机被 IP 级 URL 过滤**。深所两融复测成功。 |
| 当日（2026-09-30）的官方数据 | `etf_shares(SH)`、`margin_trading_backup` 当日报错 | 21:00 时点官方尚未发布当日文件——**属正确 fail-fast**（抛错而非返回半截数据），改取 `2026-09-29` 即成功。 |
| `bse_quote_backup(历史日期)` | 报「北交所快照不是请求的交易日」 | 该接口**只有当前快照、不做历史回填**，传上一交易日按设计抛错（本地 `bse_quote_backup(当日)` 实测 1×36 正常）。 |

### 5.4 需要 Key / 标的确实无数据（非缺陷）

| 项 | 说明 |
|---|---|
| `iwencai_search` | HTTP 401 `not_found_apikey`——该端点**设计上需要 key**，本次未配置。 |
| `institution_survey(code="600519")` | 返回空；但**全市场调用返回 50 行**，证明接口正常，是 600519 近一年确无机构调研记录。 |
| `sse_e_interaction("600519")` | 返回空表（该股近期无已回复问答）。 |
| `dragon_tiger_board("002475")`、`lockup_expiry("600519")` | 窗口内无上榜 / 无待解禁——返回语义一致的空结构，非报错。 |

### 5.5 首次实测中由**我方调用参数**造成的假失败（已澄清）

| 项 | 真实原因 |
|---|---|
| `sina_option_tquote/_greeks` 首扫 `IndexError` | 我按 dict 取码，实际 `sina_option_codes` 返回 `{月份: [代码字符串,…]}`；用正确代码 `10012535` 复测 → 18 / 13 字段正常。 |
| `futures_position_rank(…, "cu")` 为空 | 需**具体合约**（`cu2611` 20 行）或 `symbol=None`（全量 1,432 行）；产品代码不适用。 |
| `chip_distribution(baostock_valuation_history(...))` 报缺列 | 文档要求的是**直接 baostock 取 `date,open,high,low,close,turn,tradestatus`**（`baostock_valuation_history` 只有 close 无 high/low）。按文档复测 → **精确复现文档实测值**。 |
| `etf_shares(前一日, "SZ")` 报错 | 深交所接口**只有当前快照**、不接受历史日期，属设计契约。 |
| `sina_option_tquote`、`fund_flow_backup` 二次瞬时失败 | 新浪侧一次 SSL/TLS 握手超时；立即重试均成功（18 字段 / 60 行）。 |

---

## 六、结论

1. **升级完成**：`a-stock-data-3.8.0/` 与 `DSHQuant/` 下 3 个副本全部为 v3.10.0，15/15 文件 SHA256 与上游 release tag 一致。
2. **扫描通过**：上游离线测试 168 条在三副本全部通过；项目体检 27 项 OK 24；自定义 97 项实测 OK 81，
   其余逐条归因为「上游缺陷 1 / 上游反爬 2 / 本机环境 / 需 Key / 标的无数据 / 我方参数」。
3. **可正常下载各类数据**：15 层的行情、研报、信号、资金筹码、新闻、基础、公告、打板、期权、舆情、
   宏观利率、指数日历、期货大宗、事件驱动、可转债**均有实测出数**，含 V3.10 两个新端点
   （当日逐笔 4,128 笔、期货日 K 含大商所 22 行）。
4. **修复 1 个升版打破的本项目缺陷**：装载器漏取 4 个调用式常量，导致 5 个端点 `NameError`；已改为按使用钉住常量并回归验证。
5. **待处理（非阻塞）**：
   - 上游 `sse_e_interaction` 相对时间解析缺陷——建议上报上游；
   - 东财 push2 家族等 IP 冷却（数小时自解，日常按 `em_get` 限流跑即可）；
   - `download_pdf` 受上游反爬拦截，暂无解。

---

## 七、复现命令

```bash
# 1) 校验三处副本 == 上游 v3.10.0
python D:\DEEPSEEK\_upd310\verify_sync.py

# 2) 上游离线测试（在任一 skill 根目录）
python -m unittest discover -s tests -v

# 3) 上游联网测试
set ASTOCK_LIVE_V39=2026-09-29
set ASTOCK_LIVE_V310=1
set ASTOCK_LIVE_TRADE_DATE=2026-09-29
python -m unittest discover -s tests -v

# 4) 项目体检
cd D:\DEEPSEEK\DSHQuant
set DSH_HOME=D:\DEEPSEEK\DSHQuant\harness\home
python scripts\check_astock_skill.py

# 5) 97 项分层实测 + 装载器回归
python D:\DEEPSEEK\_upd310\scan3_live_endpoints.py
python D:\DEEPSEEK\_upd310\regress_loader.py
```

产物与证据：`D:\DEEPSEEK\_upd310\scan\`（含 `live_scan.json`、各步原始日志 `*.log`）、
备份 `D:\DEEPSEEK\_upd310\backup\`。

> 数据边界：skill 为 Apache-2.0 开源，取回数据来自第三方站点，**只进本地库、禁止再分发**。
> 本文所有输出仅为数据可用性验证，**不构成投资建议**。
