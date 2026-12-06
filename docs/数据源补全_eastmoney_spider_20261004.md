# 数据源补全 · eastmoney_spider（东财定期报告族）· 2026-10-04

> 答复用户提问：**能否用 https://github.com/makcyun/eastmoney_spider 补全 DSHQuant 的数据 /
> 优化完善数据下载功能（如有类似功能作为备选源或域）？**
> 本文件＝DSHQuant 侧**落库记录**；源适配层记录见
> `D:\DEEPSEEK\数据源软件\docs\20_eastmoney_spider整合_20261004.md`。
> 实测时间 **2026-10-04**；全部数字为实测，复算命令见 §7。

---

## 1. 一句话结论

该仓库的**请求通道已下线**（`dcfm.eastmoney.com` 实测连接超时），但它定义的
**「7 张报表族 + 按报告期全市场分页 + A股过滤 + 最新版本语义」口径全部仍然成立**，
只是端点迁到了 `datacenter-web`。据此本次：

- **补全 3 块 DSHQuant 此前没有（或只有半条路）的数据**（§3）；
- **优化下载功能**：财务三表从**逐票 16,734 个请求**改为**按报告期 36 个/期、按公告日 3 个/次**（§4）；
- 顺带把这条通道**变成了"重述/更正"的可观测来源**，并把 `migrate_pit_financials_ts.py`
  （2026-10-03）留下的 `observed_at` / `revision_id` **NULL 缺口**填上（§5）。

---

## 2. 先纠正一个前提（避免下一个人白跑一趟）

仓库 `eastmoney_crawler2.py` 打的是
`http://dcfm.eastmoney.com/em_mutisvcexpandinterface/api/js/get`。
**本机实测该主机已退役**（`URLError: [WinError 10060]`）⇒ **照抄 URL 拿不到任何数据**。

能用的部分：仓库的 7 个 `type` → 现代 `reportName` 映射（↑ 数据源软件 doc §2 有完整对照表），
7/7 全部实测可取。本次移植的就是这套口径。

---

## 3. ★补全的 3 块数据（全部为 DSHQuant 侧新表）

### 3.1 `disclosure_schedule.db::disclosure_appointment` —— 财报预约披露时间表

**为什么是"补空白"**：2026-10-04 实测 grep 全库 `预约披露` / `APPOIN` **零命中** ——
DSHQuant 此前**完全没有**"哪天出财报"的数据。这张表是**前视的**，与全库其它"回看已发生"
的域语义相反，故单列一库一表。

| 项 | 值（实测） |
|---|---|
| 行数 | **5,564** |
| 报告期 | 2026-09-30 |
| 主键 | `(report_date, code)` |
| 变更过 | **21 只**（提前 15 / 延后 6） |
| 最早预约披露日 | 2026-10-10（1 只）；2026-10-20 有 54 只 |
| 已披露 | 0 只（报告期尚未到） |

列：`first_appoint_date`（首次）/ `appoint_publish_date`（当前生效）/ 三个变更日 /
`actual_publish_date`（实际）/ `residual_days`（距披露剩余天数）/
**`appoint_change`（中文 `延后`/`提前`）** / `appoint_change_days`；
派生列 `delay_days = appoint_publish_date − first_appoint_date`（带符号）、`change_count`。

★**列映射不是猜的**：用仓库自带的 2018 快照 CSV
（`eastmoney_spider/table2/预约披露时间表.csv`，表头 `reportdate,frdate,fcdate,scdate,tcdate,radate`）
**反查确认**了 `frdate→FIRST_APPOINT_DATE`、`radate→ACTUAL_PUBLISH_DATE` 等 5 个日期列。
（该 CSV 本身是 2018 快照、**无新增价值**——live API 可取任意历史报告期且列更全，故未导入。）

**服务什么**：① PEAD 事件窗口排期；② **披露推迟＝治理/风险信号**（`appoint_change='延后'`）；
③ "距财报披露天数"类事件驱因子的原料。

⚠️**边界（重要）**：`residual_days` 与「当前生效预约日」是**随抓取日刷新的状态量**
⇒ 本表构成的是**按报告期的横截面**，**不是**"某天看到的预约状态"的时间序列。
要后者必须**每日跑并自存 `as_of`**（本表默认按 `report_date` 覆盖，未做时间序列）。

### 3.2 `earnings_express.db::earnings_express` —— 业绩快报

**为什么是"补空白"**：DSHQuant 侧此前业绩快报**只有 Tushare 通道，而本机无 token** ⇒ 实际不可得。

| 项 | 值（实测） |
|---|---|
| 行数 | **63**（全市场） |
| 报告期 | 2026-06-30 |
| 公告日窗口 | 2026-07-08 ~ 2026-08-24 |
| 主键 | `(report_date, code)` |
| 营收非空 | 63 / 63 ｜ ROE 非空 **62** / 63 |

★★**家数天然少，不要当失败**：业绩快报是**自愿披露**（2026H1 全市场仅 63 家，
而同期业绩预告有 4,826 行）⇒ 写成"必须 ≥500 行才算成功"会把每个报告期都判成空。
（数据源软件侧对应地把 `em_express_min_rows` 默认设为 **1**。）

单位＝**元**；`revenue_sq` / `net_profit_sq` 是**单季度**口径，**与累计口径不可混用**；
`roe` 是**加权** ROE（与 baostock/东财其它 ROE 来源口径可能不同）。
⚠️上游字段码 `YSTZ/JLRTBZCL/DJDYSHZ/DJDJLHZ` **无官方说明**，按同比/环比语义命名；
严格口径请用 `revenue`/`net_profit` 原始列自算。

### 3.3 `earnings_forecast.db::earnings_forecast` —— 业绩预告（结构化）

**为什么新开一库**：DSHQuant 侧此前两条路都不好用 ——
`data/fetcher_akshare.py::fetch_yjyg`（接口可用但落上游原始列名、依赖 akshare），
「数据源软件」`event` 域的 earnings_forecast 分支**只取近 30 天**且把整行塞进
`detail` JSON 字符串（前 12 键截断）⇒ **金额上下限/同比幅度/预告类型全部结构化丢失**。

| 项 | 值（实测） |
|---|---|
| 行数 | **4,826** |
| 只数 | **1,877** |
| 口径数 | **7** |
| 主键 | **`(report_date, code, predict_finance)`** |

★★**主键纪律**：同一票同一报告期有**最多 7 行**，不是重复，是 7 个口径 ——

| `predict_finance` | 条数 |
|---|---|
| 归属于上市公司股东的净利润 | 1,869 |
| 扣除非经常性损益后的净利润 | 1,859 |
| 每股收益 | 824 |
| 营业收入 | 225 |
| 扣除后营业收入 | 27 |
| 净利润 | 21 |
| 主营业务收入 | 1 |

**按 code 去重会静默丢掉 6/7**，故 `predict_finance` 写进了 DDL 的 PRIMARY KEY。
（另有开关：`predict_finance` 为空的行**必须跳过**——NULL 在 SQLite PK 里**不去重**，
留着就是"看着有主键其实没有"的重复行；脚本会统计并报出跳过数。）

预告类型分布：预增 **1,372** / 首亏 645 / 增亏 606 / 减亏 549 / 预减 496 / 扭亏 480 /
略增 342 / 续亏 175 / 略减 103 / 续盈 16 / 不确定 7。

★`IS_LATEST` 上游**默认已全为 T**（实测 1,878/1,878 —— 当年仓库的 `IsLatest='T'` 去重语义
**上游已内建**）⇒ 不需要过滤，但落列供校验。
★`content` / `change_reason` 是**白话原文**（各截断 2000 字符），可做 LLM 事件面。

---

## 4. ★下载优化：`data/fetch_finance_bulk.py`

### 4.1 它替代了什么

`data/backfill_finance_ts_em.py` 是**逐票**打法（5,578 只 × 3 表 = **16,734 个请求**，
每请求 ≥1s 节流 ⇒ ≈4.6 小时）。新脚本走**批量**通道（取数在「数据源软件」，DSHQuant 只落库）：

| 打法 | 请求数 | 覆盖 |
|---|---|---|
| 逐票（旧） | **16,734** | 全历史（每票全部期次） |
| 批量 `period`（新） | **36 / 期** | 全市场单期横截面 |
| 批量 `incremental`（新） | **3** | 自 FROM 起公告日变动的记录 |

⇒ 全历史重建快 ~4.6 倍；**日常增量 ≈5,578 倍**（逐票必须重扫全市场才能知道谁新披露了）。

### 4.2 口径一致性（对拍，不是推理）

- 单票对拍：600519 / 2026-06-30，批量与逐票
  `TOTAL_OPERATE_INCOME` / `PARENT_NETPROFIT` / `NOTICE_DATE` / `REPORT_TYPE_CODE` **完全相同**。
- **全量对拍（更强）**：批量通道对 5,599 条观测做 PIT 判定，其中 **5,554 条"同公告日"全部命中
  幂等跳过、`value_fix` = 0** ⇒ **没有任何一行值与既有库不同**。

### 4.3 ★重述语义：`incremental` **不是**"只有新期次"

`NOTICE_DATE` 是该行记录的**最新公告日**。公司做**会计差错更正 / 追溯重述**时，
受影响的**全部历史期次**会被一并顶到新公告日。实测（`NOTICE_DATE>=2026-09-27`）：

| 代码 | 名称 | 本次公告日 | 一次性带回 |
|---|---|---|---|
| `000909` | \*ST数源 | 2026-09-28 | **2019-12-31 ~ 2026-06-30（9 期）** |
| `601718` | ST际华 | 2026-09-29 | **2017-12-31 ~ 2020-12-31（4 期）** |

⇒ 正确表述：**「自 FROM 起公告日发生变化的记录」= 新期次披露 + 旧期次更正/重述**。

### 4.4 ★PIT 保护规则（与逐票脚本的 `INSERT OR REPLACE` **刻意不同**）

| 情形 | 动作 | `revision_kind` |
|---|---|---|
| 库里没有 | `INSERT` | —（新期次） |
| 新公告日**早于**库里 `ann_date` | 覆盖（更早的权威版本＝更优 PIT） | `earlier_version` |
| 公告日相同、值相同 | 不动 | —（幂等重跑） |
| 公告日相同、值不同 | 覆盖值并记台账 | `value_fix` |
| 库里 `ann_date` 为空、本次有 | 补上公告日 | `ann_date_filled` |
| 新公告日**晚于**库里 `ann_date` | **不覆盖**，只记台账 | `restatement` |

**为什么"晚于"不覆盖**：`financials_ts` 的消费方按 `ann_date <= t` 做 PIT 过滤。
若用重述后的值覆盖，t0（重述日之前）就查不到该期 ⇒ 不是前视，而是**丢掉当时真实可得的值**；
而重述后的新值也不该在 t0 可见。**保住最早版本 + 台账留痕**同时满足
"无前视"与"重述可检测"。可用 `--overwrite-restatement` 切回覆盖语义。

### 4.5 ★另一处必须防的：`INSERT OR REPLACE` 会**静默毁列**

首版用 `INSERT OR REPLACE`（整行替换）⇒ 凡本通道**取不到的列**都会被写成 NULL。
实测本通道的 `total_share` **恒为 None**（上游 `RPT_DMSK_FN_BALANCE` 的 57 列里**没有
`SHARE_CAPITAL`**），而库内 600519 的 `total_share=1250081664.0` 来自 gpcw 口径
⇒ 一次 REPLACE 就会把**全市场 5,578 行的股本抹成 NULL**，且不报错。
现改为：新行 `INSERT`；已有行 `UPDATE ... SET 列=COALESCE(?,列)`（**新值为 NULL 时保留原值**）。
副作用：**无法用本脚本把财务列清成 NULL**（刻意 —— 上游给不出 ≠ 该清零）。

---

## 5. ★与 `data/migrate_pit_financials_ts.py`（2026-10-03）的衔接

那份迁移文档**已经查明**：`financials_ts` 的 PK 是 `(code, end_date)` ⇒ **一期只能留一行**，
更正/重述在物理上**不可共存**，库里留的是最新重述值且**不可检测**；并明确写下
"真正的严格 PIT 需要**从今天起按日累积**每次抓取的事实快照，那是**新建机制**"，
因此把 `observed_at` / `revision_id` **显式留 NULL**（不编造）。

**本批就是那个"新建机制"的第一块**（不推翻其任何结论，只填它留下的缺口）：

| 列 | 本批写入值 | 依据 |
|---|---|---|
| `ann_date_source` | `announcement_direct` | 东财 `NOTICE_DATE` 直采，**权威**（与该迁移的 METHOD_MAP 一致） |
| `available_at` / `source_published_at` | `= ann_date` | 有权威公告日才填，与迁移口径一致 |
| `observed_at` | 本次运行时刻 | **我们确实观察到了**，所以填（此前恒 NULL 是因为没有按日观察） |
| `revision_id` | `{ann_date}#{observed_date}` | 同一期同一公告日、同一天观察＝同一版本 |
| **新表** `financials_ts_revision` | append-only 修订台账 | "同一期看到了不同的公告日" |

**实测结果**：`ann_date_source='announcement_direct'` **36,976 → 36,999（+23）**；
`observed_at` 非空 **0 → 23**；`financials_ts_revision` **22 行 / 9 只，全部 `restatement`**，例如
`000909.SZ 2019-12-31`：原公告日 `2020-03-11` → 本次看到 `2026-09-28`，
`revenue_changed=1 / n_income_changed=1`（**原公告日与原始值都还在**）。

---

## 6. 实测数字与安全校验

### 6.1 三块新资产

| 资产 | 行数 | 报告期 | 主键 |
|---|---|---|---|
| `disclosure_schedule.db::disclosure_appointment` | **5,564** | 2026-09-30 | `(report_date, code)` |
| `earnings_express.db::earnings_express` | **63** | 2026-06-30 | `(report_date, code)` |
| `earnings_forecast.db::earnings_forecast` | **4,826** | 2026-06-30 | `(report_date, code, predict_finance)` |

三个写入器**均幂等**：重跑一次净新增 **0 行**（实测；净新增按"写入前后表行数差"测，
不用 `total_changes`——`INSERT OR REPLACE` 会把"覆盖"也算进去，看起来像翻倍）。

### 6.2 生产资产 `finance_ts.db` 的安全校验（对比写入前备份）

写入前已备份 `data/cache/finance_ts.db.bak-20261004-emspider`（129,134,592 B）。逐项对拍：

| 指标 | 写入前 | 写入后 | 差异 |
|---|---|---|---|
| 总行数 | 332,260 | 332,283 | **+23**（＝本次 insert 数，一一对应） |
| 主体数 | 5,580 | 5,598 | +18 |
| PK 重复 | 0 | **0** | — |
| **前 3,000 行逐行比对** | — | — | **相同 3,000 / 不同 0** ← 零附带修改 |
| `total_share` 非空 | 303,256 | 303,256 | **0**（首版 REPLACE 会抹掉 5,578 行） |
| `ann_date` NULL | 447 | 447 | 0 |

NULL 增加量**全部来自新增的 23 行**（`total_share` +23：新行本来就没有股本；
`total_revenue`/`n_income` 各 +3：那 3 行只有资产负债表数据），**没有任何既有行被改坏**。

新增的 23 行内容合理：**近期新上市**（`001235/001246/301569/301660/301686/301716/301718/601091/688837`）
与 **北交所 920xxx（10 只）**，以及 `001381 皇冠新材` 的 6 期（IPO 集中披露）。

### 6.3 ★顺带修掉的一个**错键风险**（`data/backfill_finance_ts_em.py`）

原 `universe()` 的后缀映射是：

```python
mkt = "SH" if c6[0] in "69" else ("BJ" if c6[0] in "48" else "SZ")
```

`920xxx`（**北交所新号段**）首字符是 `'9'` ⇒ 被判成 **`.SH`**。
实测 `data/cache/stock_basic.db` 里 **920xxx 有 343 只**，而 `financials_ts` 现有的 920xxx
**全部是 `.BJ`**（11,449 行 / 351 只，**无 `.SH` 重复**）⇒ **该风险当时尚未发生**，
但任何一次 `--force` 全量重跑都会插入 343 只 `920xxx.SH` 的**错键重复行**。
已抽出 `_mkt_suffix()` 显式按 `92` 前缀判 BJ 并加注释；
自测覆盖 `600519/000001/300750/688981/920025/830799/430047/871981/900901`。

---

## 7. 复算命令（可照抄）

```powershell
$py = "D:\DEEPSEEK\DSHQuant\.venv\Scripts\python.exe"
cd D:\DEEPSEEK\DSHQuant

# ① 先让「数据源软件」把 store 拉回来
& $py -X utf8 -m datasource fetch disclosure_schedule   # （在 D:\DEEPSEEK\数据源软件 下执行）
# 或在数据源软件根目录：数据源软件.cmd fetch disclosure_schedule / earnings_express /
#                       earnings_forecast / finance_bulk [--date 2026-06-30]

# ② 观看 store 体检（只读）
& $py -X utf8 data\eastmoney_reports_source.py

# ③ 落库三个新表（幂等）
& $py -X utf8 data\fetch_disclosure_schedule.py --stats
& $py -X utf8 data\fetch_earnings_express.py --stats
& $py -X utf8 data\fetch_earnings_forecast.py --stats

# ④ 财务三表批量（先 dry-run 看计划）
& $py -X utf8 data\fetch_finance_bulk.py --dry-run
& $py -X utf8 data\fetch_finance_bulk.py --stats

# ⑤ 本批自测（离线，47 断言）
& $py -X utf8 data\selftest_eastmoney_spider.py
```

**实测输出要点**（照抄时应看到同样的量级）：

```
[disclosure] store=5564 行 → 归一化 5564 行；报告期 ['2026-09-30']；其中变更过 21 只
[express]    store=63 行；报告期 ['2026-06-30']（★自愿披露，家数天然少）
[forecast]   store=4826 行；1,877 只 / 7 个口径
[bulk]       store=5602 行 → 5599 条观测；插入 23 / 更新 0 / 跳过 5576 / 记入修订台账 22
[selftest]   结果：47 PASS / 0 FAIL
```

### 7.1 本次验收的全部检查项（实测）

| 检查 | 命令 | 实测结果 |
|---|---|---|
| 数据源软件回归 | `pytest tests/test_core.py tests/smoke_eastmoney_reports.py -q` | **39 passed**（28 + 11） |
| 配置对等性 | `python tools\check_config_parity.py`（数据源软件） | **OK**（56 域/56 域、87 源/87 源、链、settings 键全一致），exit 0 |
| 落库侧自测 | `python -X utf8 data\selftest_eastmoney_spider.py` | **47 PASS / 0 FAIL** |
| Registry 加载 | `Registry().warnings` | **空**（56 域 / 87 源） |
| 三个新表幂等 | 重跑各写入器 | 净新增 **0 行** |
| 生产库安全 | `python -X utf8 data\verify_finance_ts_write.py --before <写入前备份> --after <现库>` | **通过（exit 0）**：总行 **+23**、前 **3,000 键逐行相同 3,000/不同 0**、所有 NULL 增量 ≤ 新增行数、`total_share` 非空 **303,256 未变** |
| 四个新域的 PK | `PRAGMA table_info` | `(report_date,code)` / `(report_date,code)` / **`(report_date,code,predict_finance)`** / `(code,end_date)` |

★**`data/verify_finance_ts_write.py` 是本批新增的可复用校验器**：任何一次对生产关键资产
`financials_ts` 的批量写入，都应当**先备份、再写入、再跑它**。它专门抓
"看起来成功但把既有行改坏"这类问题（判据：**NULL 增量不得超过新增行数** +
重叠键逐行取值必须相同），通过 exit 0 / 不通过 exit 1。

---

## 8. 改动文件清单

| 文件 | 类型 | 说明 |
|---|---|---|
| `data/eastmoney_reports_source.py` | **新增** | 只读取数层（读「数据源软件」store，缺文件明确报错） |
| `data/fetch_disclosure_schedule.py` | **新增** | 预约披露时间表 → `disclosure_schedule.db` |
| `data/fetch_earnings_express.py` | **新增** | 业绩快报 → `earnings_express.db` |
| `data/fetch_earnings_forecast.py` | **新增** | 业绩预告（结构化，三列 PK）→ `earnings_forecast.db` |
| `data/fetch_finance_bulk.py` | **新增** | 三表批量 + PIT 保护 + 修订台账 → `finance_ts.db` |
| `data/selftest_eastmoney_spider.py` | **新增** | **47 PASS / 0 FAIL**（离线自测） |
| `data/verify_finance_ts_write.py` | **新增** | `financials_ts` 写入前后对比校验器（可复用于任何未来批量写入） |
| `data/backfill_finance_ts_em.py` | 改 | ① 修 `920xxx→.SH` 错键风险（抽 `_mkt_suffix`）；② docstring 补"增量/批量改走 fetch_finance_bulk"与请求量对比；**行为未改** |
| `docs/数据源补全_eastmoney_spider_20261004.md` | **新增** | 本文件 |
| `AGENTS.md` | 改 | 第十批索引条目（含行数/边界/未做项） |
| `docs/改造完成记录_20261004.md` | 改 | 索引表 ⑨ + 「二·补」新增数据边界 7 条 + 错键风险 1 条 |
| `D:\DEEPSEEK\数据源软件\*` | 改 | 见该侧 `docs/20_eastmoney_spider整合_20261004.md` §9（适配器 + 两份配置 + 两份 `.example` + 11 条用例） |

**备份**：`data/cache/finance_ts.db.bak-20261004-emspider`（129 MB，写入前全库快照，可回滚）；
数据源软件侧四份配置备份见该侧文档 §9。

---

## 9. 明确**没有**做成的事（不要误以为已解决）

1. **股本 `total_share` 仍未由本通道提供**（上游 `RPT_DMSK_FN_BALANCE` 57 列里没有 `SHARE_CAPITAL`）。
   已验证替代报告 `RPT_F10_FINANCE_GBALANCE`（319 列，有 `SHARE_CAPITAL`，13 页可取），
   但它的 A股宇宙是 **6,380**（≠5,578）且**无 `REPORT_TYPE_CODE`** ⇒ 需先解决这两点再接。
   消费方现在请继续用 `finance_gpcw.db::gpcw.total_share`。
2. **预约披露表不是时间序列**（`residual_days`/当前生效日随抓取日刷新）。
   要"某天看到的预约状态"必须每日跑并自存 `as_of`，本次未建该机制。
3. **重述台账只从本通道启用起累积**（首跑 22 条）。历史上的重述**无法事后追认**
   —— 与 `migrate_pit_financials_ts.py` 的结论一致。
4. **`estimated` 类字段语义未验证**：`earnings_forecast.increase_jz/forecast_jz/hbmean`
   与 `earnings_express.revenue_yoy/net_profit_yoy/net_profit_qoq` 的上游字段码**无官方说明**，
   按语义命名并原样落列，**未逐项反算验证**（仅对 `revenue`/`net_profit` 做过对拍）。

---

*维护：数据源整合 · 2026-10-04 ｜ 配套：`D:\DEEPSEEK\数据源软件\docs\20_eastmoney_spider整合_20261004.md`*
