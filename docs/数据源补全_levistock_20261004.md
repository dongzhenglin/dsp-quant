# 数据源补全 · levistock（第十二批）｜ 2026-10-04

> 用户提问：**"能否通过 https://github.com/fleetinglife/levistock 所在项目功能补全 DSHQuant 对应的数据
> 或优化完善数据下载功能（如有类似功能作为备选源或域）？"**
> 本文是 **DSHQuant 侧**的作业记录；「数据源软件」侧见 `D:\DEEPSEEK\数据源软件\docs\22_levistock整合_20261004.md`。
> 口径纪律：取数一律在「数据源软件」，DSHQuant 只做**只读 store → 落库**（不重跑协议）。

---

## 0. 结论（先给能用的东西）

| 问题 | 回答 |
|---|---|
| 能不能补 DSHQuant 缺的数据？ | **能**。新增 **6 张"补空白"的表**（市场宽度/打板名单含风向标/涨停天梯/盘面事件流/涨停原因长文/板块排行与成分股）+ **9 张财联社表** |
| 有没有类似功能可以当备选源？ | **有且已接线**：`sentiment` 2→4 源、`sentiment_ladder` 1→3 源、`hot_rank` 2→3 源（其中 2 条如实声明为"同上游通道"） |
| 最大的实际收益是什么？ | **可回补**：一次灌 **2026-09-01~09-30 共 21 个交易日 / 14,340 行**；其中**东财 push2ex 只能回补 15 个交易日** ⇒ 开盘红补上了窗口外的 6 天 |
| 有新的"数据事实"吗？ | **有**：① **10 档涨跌分布**（全库此前没有 breadth 表）② **风向标名单**（三家都没有）③ **盘面事件流**（既不是行情也不是榜单）④ **涨停原因长文** ⑤ **板块热度/轮动序列** ⑥ **财联社情绪口径** |
| 有踩到坑吗？ | **有 6 处上游形状与 SDK 文档不符** + **1 个静默污染陷阱**（东财非交易日回落）+ **3 个自己写出的 bug**（全部已修且有断言，见 §5） |

**本批新增落库：`data/cache/sentiment_ext.db`（新库）＝ 15 张表 / 15,685 行**（实测 2026-10-04）。

---

## 1. 前提核查（先证伪，再动手）

* 上游仓库 <https://github.com/fleetinglife/levistock>：**MIT · 94★ · 最后提交 2026-10-04**，
  25 个纯 HTTP 封装模块（共 ~80 KB），**不需要 pip 安装**（本批用 `urllib` 复刻同批端点 ⇒ **零新依赖**，
  源的 `requires` 全空，`doctor` 不会多一条 ✗）。
* **逐端点实测全部可达**（4 个探针脚本，`_tmp/probe_levistock*.py`）；唯一的传输层坑：
  开盘红带 `Accept-Encoding: gzip` 时**真的会 gzip**，而 `urllib` 不自动解压 ⇒ 适配器**不发该头**。
* **前提纠正 1**：SDK 里的"开盘红 kaipanhong.com"与仓内已有的 `kaipanla`**不是一家**
  （后者是**开盘啦 longhuvip**，域名/协议/风控面都不同）⇒ 这是**真·新上游**，不是重复接入。
* **前提纠正 2**：本仓 `hot_rank` 域的 adata 热股**本就转发同花顺** ⇒ `levistock_ths_hot` 是
  **同上游的第二条通道**，不是独立数据事实（已在 sources/map 的 note 逐条写明）。
* **刻意不接**：问财（本仓 `wencai` 域已是更完整实现）、交易日历（第 5 条日历源 + 个人服务器）、
  东财 K线/指数/批量快照、财联社板块行业行情与 K线分时 —— 均为重复能力，理由逐条写在 22 号文档 §7。

---

## 2. 「DSHQuant 此前到底缺什么」——建表前先证明

| 候选 | 建表前核查 | 结论 |
|---|---|---|
| 涨跌停家数 / 连板梯队 | `limit_pool.db::{pool_rows, pool_rows_hithink, pool_rows_tdx, ladder_hithink}` 已有多源 | **不缺** ⇒ 本批只作备选源，不建表 |
| 涨停原因 | `pool_rows_hithink.limit_up_reason` 是**同花顺短标签**（几个字） | 缺的是**板块×个股×数百字长文** ⇒ 建 `limit_review_kph` |
| 市场涨跌分布（10 档） | `grep 涨跌分布 / rise_dist` → **零命中**；`limit_pool` 只有家数 | **真缺** ⇒ 建 `market_breadth_kph` |
| 风向标 | `grep 风向标` → 只有 `kaipanla` 适配器注释里的方法名，**无落库** | **真缺** ⇒ 并入 `pool_rows_kph`（`pool_type='wind'`） |
| 板块热度 / 轮动 | `grep 热度` → `hot_rank` 域是**个股**人气榜，不是板块 | **真缺** ⇒ 建 `sector_heat_cls` / `sector_rotation_cls` |
| 盘中事件流 | 全库无同类（`monitor/` 是异动+快照，不是复盘事件流） | **真缺** ⇒ 建 `market_flow_kph` |
| 财联社情绪口径 | `sentiment` 域是开盘啦口径 | **新口径** ⇒ 建 `emotion_cls` / `zt_pool_cls` |
| 财联社电报 | `data/fetch_astock_skill.py` 有"最近 N 页"滚动抓取 | 缺的是**按日回补** ⇒ 建 `telegraph_cls`（PK=上游 `id`） |

---

## 3. 落库清单（实测 2026-10-04）

**库**：`data/cache/sentiment_ext.db`（新库；与既有 `limit_pool.db` **分库分表**，口径不混）

| 表 | 行数 | 区间 | PK | 说明 |
|---|---|---|---|---|
| `market_breadth_kph` | 21 | 2026-09-01~09-30 | `(as_of)` | 涨跌停家数 + **10 档涨跌分布** + 两市成交额 |
| `pool_rows_kph` | **1,931** | 同上 | `(as_of, pool_type, code)` | zt 1,136 / dt 228 / **wind 567（独有）** |
| `ladder_kph` | 1,203 | 同上 | `(as_of, code)` | 涨停天梯（板块×连板×一字/人气） |
| `market_flow_kph` | 642 | 同上 | `(as_of, row_key)` | 板块事件流；★上游**无自然键**，用业务字段 sha1 |
| `limit_review_kph` | 1,236 | 同上 | `(as_of, plate_code, code)` | `reason_detail` 非空 **1,236** |
| `sector_rank_kph` | 8,613 | 同上 | `(as_of, zs_type, plate_id)` | 精选/行业/地区三类型 |
| `sector_member_kph` | 694 | 2026-09-30 | `(as_of, plate_id, code)` | 历史成分股（`settings.levistock_kph_members_top>0` 才抓） |
| `emotion_cls` | 1 | 2026-09-30 | `(as_of)` | market_degree / 封板率 / 高开率 / 获利率 / 连板梯队 JSON |
| `zt_pool_cls` | 56 | 2026-09-30 | `(as_of, secu_code)` | 含涨停原因长文 |
| `wind_cls` | 3 | 2026-09-30 | `(as_of, plate_code)` | 风口板块 + 催化剂原文 |
| `wind_stocks_cls` | 9 | 2026-09-30 | `(as_of, plate_code, secu_code)` | 风口龙头（★上游字段是 `limit_up_days`） |
| `mainline_cls` | 4 | 2026-09-30 | `(as_of, kind, id)` | 主线/风格/风口 + `faucets_json` |
| `sector_heat_cls` | 20 | 2026-09-30 | `(as_of, plate_code)` | 热度值/排名变化/是否新上榜 |
| `sector_rotation_cls` | 39 | 2026-09-30 | `(as_of, trade_date, plate_code)` | 每日 top10（4 或 30 日窗口） |
| `telegraph_cls` | **1,213** | 2026-09-01~09-30 | **`(id)`** | ★**可按日回补**、跨日不重复 |

**写入器**：`data/fetch_kph_review.py`（开盘红 7 表）· `data/fetch_cls_market.py`（财联社 8 表）。
两者都**只读**「数据源软件」的 `store/*/levistock_*.parquet`（不重跑协议、可离线重灌），
且**重跑幂等**（实测 `new=0`）。

---

## 4. 三条硬结论（含跨源互证）

### 4.1 可回补：开盘红 21 个交易日 vs 东财 15 个

同一区间 `2026-09-01~2026-09-30`：

* 开盘红：情绪 **21 日**、涨停天梯 **21 日**、事件流 **21 日**、涨停复盘 **21 日**、板块排行 **21 日**。
* 东财 push2ex（`getTopicZT/DTPool`、`getYesterdayZTPool`）：**只有 15 个交易日**
  （`levistock_em_zt` 起点 **20260909**、`_dt` 起点 **20260907**、`_yzt` 起点 **20260909**）。
* ⇒ **开盘红补上的正是东财窗口外的 6 个交易日：0901 / 0902 / 0903 / 0904 / 0907 / 0908**
  （如 09-01 开盘红 `ZT/SJZT = 86/83`，而东财该日取不到）。

### 4.2 跨源逐日对拍：`SJZT` == 东财 zt 家数 **15/15 全等**

| 日期 | `ZT`(含ST) | `SJZT`(实际=非ST) | 东财 push2ex zt | `SJZT==东财` | `ZT==东财` |
|---|---|---|---|---|---|
| 20260909 | 49 | 48 | 48 | ✓ | ✗ |
| 20260916 | 91 | **89** | **89** | ✓ | ✗ |
| 20260921 | 105 | **103** | **103** | ✓ | ✗ |
| 20260923 | 51 | 51 | 51 | ✓ | ✓（STZT=0） |
| 20260930 | 56 | **52** | **52** | ✓ | ✗ |

⇒ **东财 push2ex 的 zt 池是"非ST 实际涨停"口径**；`ZT` 才是"全部涨停"
（与财联社 `up_num` 一致：09-30 两者都是 **56**）。
⇒ **推论（重要）**：开盘红 `HisDaBanList` 的"打板名单"是**更小的子集**（09-30 **47** vs 52；
09-16 **87** vs 89；09-18 **75** vs 78）⇒ **不可当"涨停家数"用**，家数一律取 `market_breadth_kph`。

### 4.3 三源同交易日互证（2026-09-30）

| 指标 | 开盘红 | 财联社 | 东财 push2ex |
|---|---|---|---|
| 全部涨停 | `ZT` **56** | `up_num` **56** | — |
| 实际涨停（非ST） | `SJZT` **52** | — | zt 池 **52 行** |
| 跌停 | `DT` **12** | `down_num` **12** | dt 池 9 行 |
| 上涨家数 | `SZJS` **2567** | `rise_num` **2567** | — |
| 下跌家数 | `XDJS` **2823** | `fall_num` **2824** | — |

★**就地更正本批自己的一个未核实推论**：初版断言"财联社 `fall_num` 与开盘红 `XDJS` 逐位相同"，
那是从开盘红的值**反推**的（探针输出被截断、我没真看到那个字段），实测**差 1**
（2823 vs 2824，属"平盘/停牌归类"差异）。smoke 已改为**容差 ≤1 + 显式注释**。
**"应该相等"不等于"实测相等"。**

---

## 5. 上游形状与 SDK 文档不符的 6 处 + 自己写出的 3 个 bug

### 5.1 上游（适配器按**实测**落列，不照抄 SDK 字段表）

1. `limit_up_his_kph` 声明有 `change_pct` —— 实测**涨停/跌停行没有任何涨幅列**（`[4]` 恒 0，
   只有**风向标行**是涨跌幅）⇒ 落 `f4` 并注明。
2. 同一行的 `[29]` **实测恒等于** `[14] turnover_rate`（SDK 文档示例里 `change_pct` 与
   `turnover_rate` 都写 6.65 —— 这个"同值"正是它错认列的证据）⇒ 落 `f29`、**勿当涨幅**。
3. `sector_stocks_his_kph` 声明 `chg_1d/5d/20d = [62]/[63]/[64]`，而上游行**只有 63 列（0..62）**
   ⇒ `[63]/[64]` **永远越界、静默丢失** ⇒ 只保留 `f33/f40/f60/f61/f62`，不命名成语义列。
4. `sector_ranking_kph` 的 `[17]` **语义随 `ZSType` 变**（精选＝成分股数、行业/地区＝涨跌幅）⇒ 落 `f17`。
   `[3..11]` 则由**算术自证**（`buy_amount + sell_amount = net_inflow` 逐位吻合）。
5. `market_wind_stocks_cls` 取 `continuous`，实测上游是 **`limit_up_days`** ⇒ SDK 恒返回 `"-"`。
6. `market_emotion_kph` 文档把 `szln/qscln` 写成"元"，**实测单位＝万元**
   （`qscln=143,798,942` ×1e4 = **1.438 万亿**，与财联社 `"1.44万亿"` 互证）。
7. 上游硬约束：`HisDaBanList` 的 `st` **只接受 50**（传 200/1000 → **0 行且 `errcode=0`**）；
   财联社 `rotation` 的 `days` **只接受 4/30**。

### 5.2 ★★静默污染陷阱：东财 push2ex 非交易日**回落上一交易日**

实测 `date=20260930 / 20261001 / 20261002 / 20261004` 四天返回**逐行完全相同的** 52 行（zt）、
9 行（dt）、57 行（yzt）；`date=20260105`（窗口外）返回 0 行。
⇒ **按日历日盲写会把上一交易日的池子写进假期分区，且不报错**。
适配器已**强制交易日校验**（请求日必须在 `sector.db::trading_calendar` 的 `is_trading_day=1` 里），
否则**如实报空、不落盘**；日历读不到时**不猜**。smoke C 组两条断言守着（断言**零请求**）。

### 5.3 本批自己写出的 3 个 bug（全部已修 + 有断言防复发）

| bug | 表现 | 怎么发现的 | 修法 |
|---|---|---|---|
| `st=50` 且不翻页 | 每个 >50 家涨停的交易日被**静默截断成 50 行** | **与东财逐日对拍**（09-16：50 vs 89） | 按 `Index` 翻页取全（上限 12 页） |
| 文本列被 `_num()` | `code='600131.0'`、`industry_id='801346.0'`、`plate_id='801045.0'` | `smoke_levistock.py` D 组 | 加 `_KPH_*_TEXT` 白名单；顺带**一次性清理**畸形主键行（3,862→1,931 / 17,226→8,613 / 1,388→694） |
| `limit_time` 未转换 | 落成 10 位 unix 秒（`1790748529`） | 同上 | 新增 `_kph_ts()`：≥1e8 当 unix 秒（→ `14:08:49`），`0`＝未开板 → NULL |

---

### 5.4 ★★本批发现的一个**结构性缺陷**：消费型 writer 会把同位取数脚本"饿死"

**现象（实测，不是推理）**：`datasource update --only market_flow` 的计划是 2 步
（`data/fetch_kph_review.py` → `levistock_lib:kph_flow`），但**只跑了 1 步**：

```
[域] market_flow（盘面梳理（板块事件流））
  → 执行 DSHQuant 脚本: data/fetch_kph_review.py
  ✓ DSHQuant data/fetch_kph_review.py 成功 rows=14340 [结果] rows=14340 new=0 …
结果: ok=True 成功 1 / 降级 0 / 失败 0（1 步）
store mtime: 13:01:16 -> 13:01:16   ← store 未刷新
```

**根因**（读代码 + 实测一致）：
* `core/runner.py::build_plan` 的步序是**固定**的 —— `writers`（DSHQuant 脚本）**永远在** `adapter_chain`
  （数据源软件适配器）之前（`runner.py:259-270`）；`prefer` 只有 `auto`（先 writer）/`adapter`（只 adapter）
  两种取值，**没有 adapter → writer 的顺序**。
* `core/runner.py` 的运行逻辑是"**第一个成功的步骤就结束该域**"（`domain_ok = True; break`，`runner.py:585-586`）。
* ⇒ 本批的 writer 是**消费者**（读 store parquet 落库），它一旦成功，**真正取数的那一步永远不会执行**
  ⇒ 属本仓 `auction` 域踩过的同类缺陷（"writer 落 3 只测试票的假绿"）。
* **这不是本批引入的**：`sentiment_ladder`（writer `data/fetch_limit_pool_tdx.py` 读
  `store/sentiment_ladder/eltdx_ladder_*.parquet`）与 `sentiment`（writer `fetch_hithink_pools.py`）
  都是同一形状 ⇒ **既有域同样会饿死**，只是此前没有人把"计划 2 步 / 实际 1 步"抓出来。

**★根治（本轮已完成，不是补丁）**：新增域级键 **`writer_order: after_adapter`**（`sources.yaml`；
`registry.Domain.writer_order` 读取，非法值告警回退 `auto`）。`runner.build_plan` 据此把该域排成
**`adapter_chain → writers(post)`**，`run()` 对这类域改走**流水线语义**：

* **主路径（adapter）**：仍按主→备降级，**第一个成功的就结束主路径**（其余主步骤记「跳过」）；
* **后置步骤（post writer）**：**全部都要跑**（不再"第一个成功即 break"）；
* **末尾统一裁决**：取数 ok + 落库 ok → `ok`；**取数 ok / 落库失败 → `degraded`**；
  **取数全失败 / 落库成功（用 store 已有数据）→ `degraded`**；两边都失败 → `failed`；
  记录写 `[取数→落库] 取数 N 行 → 落库 M 行`，**不掩盖任何一边的失败**。

* 落地 **8 个域**：本例 6 个 + `sentiment` + `sentiment_ladder`（★后者是**既有域**，
  `data/fetch_limit_pool_tdx.py` 同样是 store 消费者，本轮一并修好）；其余域的 writer 自带取数
  （`fetch_*` / `build_*` / `monitor/*`）⇒ 本批不动其次序。
* 实测（2026-10-04 13:0x）：`update --only market_flow` 计划 **2 步**
  （`adapter levistock_lib:kph_flow` → `dshquant data/fetch_kph_review.py`），**两步都执行**、域记 `ok`，
  store mtime **真刷新**（12:55 → 13:02）；6 个新域 canonical 状态由 `never` → `ok`、`stale=False`。
* 回归：`tests/test_core.py` **32/32**，其中 4 条新用例专守本语义
  （计划次序 / 两步都跑且用**哨兵文件**证明后置写入器确实被执行 / 落库失败→degraded /
  取数失败仍落库→degraded 且不掩盖取数错误）。
* 两个写入器里临时的"自己调 CLI 单源探针取数"补丁**已删除** —— 取数归适配器、落库归写入器。

---

## 5.5 ★三族信号 → 因子 → 九步入池验证链（同批交付）

**用户要求**："把 `market_breadth_kph` 的 10 档分布 / 风向标 / 事件流做成因子，走 9 步入池流程"。
**交付**：`factors/ext_levistock_factors.py`（因子定义）+ `validation/levistock_nine_step.py`（九步链）。

### 5.5.1 先分清"能不能做成横截面因子"（这一步决定结论可不可信）

| 信号族 | 形态 | 横截面？ | 做法 |
|---|---|---|---|
| **风向标** `pool_rows_kph(pool_type='wind')` | 个股级（26~50 只/日） | ✅ | 入选 1 / 未入选 **0**（补 0 不补 NaN，否则截面只剩 26 只）；近 5 日入选次数 |
| **盘面事件流** `market_flow_kph` | 个股级（`stocks` 点名；`tag_attr` 2=正 / 0=负） | ✅ | 近 5 日正/负点名次数、净点名 |
| **10 档涨跌分布** `market_breadth_kph` | **市场级时间序列** | ❌ **无横截面** | ★只做**条件暴露**：`score = beta60_i,t × (上涨家数占比 − 其 20 日均值)`；宽度序列自身的择时价值**不在 ICIR 口径内**，报告单列并声明 |

⇒ 6 个候选：`kph_wind_flag` / `kph_wind_cnt_5` / `kph_evt_net_5` / `kph_evt_pos_5` / `kph_evt_neg_5` / `kph_breadth_beta`。

### 5.5.2 上游可回溯性 → 样本窗口（实测，不靠假设）

`_tmp/probe_kph_depth.py` 逐端点探底：**10 档分布 2024-06-04 起**（2024-01-05 及更早返回
`errcode=0` 但 `ZT=None/SJZT=0` —— **结构合法但全空**）、风向标 ≥2023-06-02、事件流 ≥2020-06-02
（2018-06-04 → `errcode=1130`）。⇒ 三族取交集回补 **2024-06-01~2026-09-30（≈560 交易日）**；
★**不覆盖 2021-2023 熊市**，写进报告首页，月频/季度结论**不可外推**。
（"结构合法但全空"那类占位结果正是被 `rows_effectively_empty()` 拦下、**未落盘**的——所以库里没有假 0 行。）

### 5.5.3 九步 + 门槛（每步落 JSON + Markdown，可复算）

| # | 步骤 | 实现 | 门槛 |
|---|---|---|---|
| 1 | 数据有效性审计 | 分年覆盖率 / 有效信号日 / 交易日对齐 | 覆盖率 ≥60%、≥60 交易日 |
| 2 | ICIR 初筛 | 日频截面 RankIC（20 日前瞻，向量化）+ t / 胜率 + **分年翻转** | `\|ICIR\|>0.3` 且不翻转 |
| 3 | 去重闸门 | vs 6 个池内锚点（turn_low20/60、reversal20、lowvol20、amihud20、turn_std20）逐日截面 Spearman | `\|corr\|>0.5` 淘汰 |
| 4 | **组合层 T+1（唯一裁决）** | 复用 `bt_runner._period_backtest`（T+1 开盘 + 一字板过滤 + 跌停封死不卖）+ 成本摊日 + 等权基准 | **每期净超额 > +0.3pp** |
| 5 | 分年度 + holdout | 逐年净超额；**holdout=2026**；★**最差年下限**（对照 = 与候选**同口径**的 turn_low，20 日调仓） | 保持率 ≥70% **且最差年 ≥ min(0, 同口径锚点最差年)**（★2026-10-05 回灌） |
| 6 | 全曲线 w 扫描 | `w·rank(因子)+(1−w)·rank(turn_low20)`，w=0..1 步进 0.1 | **w>0 过门槛点数 ≥3 且存在 w>0 优于纯锚点**（★2026-10-05 回灌，防"只稀释锚点"） |
| 7 | 正交性 | 与 **turn_low** 逐日截面相关 | <0.3 |
| 8 | 容量/可交易性 | 入选股一字板买不进占比 | ≤35% |
| 9 | 归档 | JSON+MD → `output/factor_pool/`；回测归档 `category=因子`；池登记**一律 `candidate`** | — |

★**纪律**：状态一律 `candidate`（`FactorRegistry.register` 默认即 candidate，**不自动 active**）；
**全灭也是有效输出**（记录已覆盖赛道）。

★**2026-10-05 门槛回灌（⑤/⑥ 两条判据，来源 = 因子工厂 `docs/因子工厂_AlphaGPT_20261004.md` §4.6）**：
工厂侧反向抓出的两处门槛缺口**继承自本链**，已回灌。逐条实测（同面板 1539 日 × 300 只 / 同窗口
2024-06-03~2026-09-30，与 2026-10-04 归档同参复跑）：

* **同口径锚点**（turn_low / 20 日调仓）：分年 2024 **−14.61** / 2025 **−14.39** / 2026 **+5.52** pp
  ⇒ 最差年 **−14.61pp** = 下限。★注意与 40 日调仓的 `ctl`（参考最差年 −11.13pp）**不是同一条**，勿混用。
* **⑤ 翻转 1 处**：`kph_breadth_beta` **True → False**（2025 年 **−16.57pp** < 下限 −14.61pp）。
* **⑥ 零影响**：6 条的 w 扫描平台全为空、`dilutes_anchor` 全 False ⇒ 该判据在本数据集上**未被实证有效**，
  只被实证"未误杀、未放宽"。
* **判定不变**：**0/6 ✅ → 0/6 ✅**（6 条仍全 ❌淘汰）；**隔离性成立**（`step1~4/7/8` 的 pass 逐条相同）。
* ★**已知局限（勿读成"洞已全堵"）**：下限取"对照锚定"⇒ 锚点自身最差年本就 −14.61pp，下限很松；
  「样本内均值 −8pp 而 holdout 仅 +0.9pp」那类**靠单年遮丑**的仍能过 ⑤
  （`kph_wind_cnt_5` −11.86 / `kph_evt_pos_5` −12.08 都没被拦）⇒ 已登记为待办，未在本轮加新判据。
* 复跑：`& $py -X utf8 validation\levistock_nine_step.py --dry-run`（不落库）
  + `& $py -X utf8 validation\ab_levistock_gates.py`（旧 vs 新逐 step 对拍 + 隔离性断言）。

### 5.5.4 ★实测结果（2026-10-04 13:42 全量跑，300 只 / 568 交易日 / 47s）

**结论：0/6 通过**（全部 ❌淘汰）。但**比"全灭"更有信息量的是三条**：

| 因子 | ICIR | t | 胜率 | 分年翻转 | 去重max | 正向组合并列比 | 净超额/期 | 年化 | 夏普 | 判定 |
|---|---:|---:|---:|:--:|---:|---:|---:|---:|---:|:--|
| `kph_wind_flag` | **-0.274** | -5.59 | 0.406 | 否 | 0.156 | 14.85（★退化） | -0.654pp | 7.6% | 0.47 | ❌ |
| `kph_wind_cnt_5` | **-0.283** | -6.26 | 0.416 | 否 | 0.200 | 14.71（★退化） | -0.547pp | 9.0% | 0.54 | ❌ |
| `kph_evt_net_5` | -0.156 | -3.46 | 0.451 | **是** | 0.131 | 14.67（★退化） | -0.744pp | 6.5% | 0.41 | ❌ |
| `kph_evt_pos_5` | -0.188 | -4.07 | 0.470 | **是** | 0.211 | 14.61（★退化） | -0.538pp | 9.1% | 0.54 | ❌ |
| `kph_evt_neg_5` | -0.163 | -3.19 | 0.473 | **是** | 0.157 | 14.86（★退化） | -0.635pp | 7.8% | 0.48 | ❌ |
| `kph_breadth_beta` | -0.039 | -0.92 | 0.474 | 否 | 0.019 | 1.00（不退化） | -0.928pp | 4.3% | 0.30 | ❌ |

**① 最有价值的正面发现（统计显著、跨年一致）**：风向标两因子 ICIR **-0.274 / -0.283（t = -5.6 / -6.3）**，
**连续三年同号不翻转**（2024 -0.223 / 2025 -0.184 / 2026 -0.39），胜率仅 0.41 ⇒
**"当天被开盘红点名为风向标 ⇒ 之后 20 个交易日跑输"**，这是稳定的**反向/关注度效应**。
⚠️但它的**做多方向退化**（并列比 ≈15×topn：反向打分下绝大多数股票同分 ⇒ `nlargest` 变成"按代码序取前 N"），
⇒ **不能当多头选股因子**，只能当**回避/减配信号**用。

**② "避雷"翻译也失败（如实报告）**：把负 IC 翻成可用问句 ——
"低换手锚点 TopN 里**剔除当日最热 10%（被点名）**" vs "不剔除"：
Δ = **+0.000 ~ +0.035pp/期**（六个因子全部 ≈0）⇒ **回避热门名单在本窗口没有增量价值**。
（这一步是附加证据，**不参与 8 个门槛**，避免"事后换问法"冒充过关。）

**③ 管线自证（★没有这条就不该相信"0/6"）**：同引擎、同窗口跑**池内已知有效**的 `turn_low`
（低换手防御，注册口径 40 日调仓 / Top20）：**年化 10.4% / 夏普 0.73**，
但**每期净超额 -1.576pp**（也过不了 0.3pp 门槛）⇒ 说明 **2024-06~2026-09 的等权基准极强**
（等权口径下小盘占优），**"净超额"在这个窗口不具判别力**。
⇒ 本表在 `gate_basis` 里**显式切换为绝对口径**（年化>0 且 夏普>0.5，验收标准 §4），
并**写明用了哪个口径**（不因口径切换而粉饰）；`kph_wind_cnt_5` / `kph_evt_pos_5` 在绝对口径下达标（年化 9%、夏普 0.54），
但 `step2`（ICIR 方向与预期相反且超额为负）不过 ⇒ 仍判 ❌（不是"改口径就能过"）。

**④ 两处方法学缺陷（本批自己发现并修掉，否则数字全是假的）**：
1. **回测窗口必须与信号窗口对齐**：面板 2020-06 起（滚动窗口要热身）、信号只有 2024-06 起 ⇒
   旧版把整个面板丢给组合层，**2024-06 之前每天打分全为 0/全并列** ⇒ 组合层在"按代码序取前 N"，
   报出 -0.66pp/期的**列序偏置**（不是信号）。现因子仍在全历史上求值，但**组合层/容量/并列诊断只跑信号窗口**
   （买入自 2024-08-28 起，热身段不计入超额）。
2. **打分退化诊断（`_tie_ratio`）**：并列比 >3×topn 即判"该方向不可评估"，**不拿该数字当证据**
   （否则稀疏因子取反后必然报出一个假超额）。
3. 附带修掉一个变量名撞车（`b` 同时是回测窗口 dict 与基准 Series）→ 已改名 `bw`/`bb`。

**产物**：`output/factor_pool/levistock_nine_step_20261004_134203.json`（23.5 KB，逐步明细）+
`研究_levistock三族因子九步验证_20261004_134203.md`（11.9 KB 人读报告）+
`output/backtest_archive/levistock_*_t20_20261004_134203.json`（6 份，`category=因子`，前端 /backtest 可见）；
`factor_pool.db` 登记 6 条，**状态全为 candidate**。

---

## 6. 登记（索引硬规则）

| 项 | 位置 |
|---|---|
| 数据资产 | `数据源软件/config/dshquant_map.yaml(+.example)`：6 个新域（`market_flow`/`limit_review`/`sector_rank`/`market_wind`/`sector_heat`/`news_flash`）登记 `assets=[data/cache/sentiment_ext.db]` + `writers` + 行数/区间/口径 notes；`sentiment`/`sentiment_ladder` 追加第二个库与写入器（★`sentiment` 的 writers 达 `max_writers=3` 上限） |
| 源 | `数据源软件/config/sources.yaml(+.example)`：+11 源 / +6 域 / 3 处链位 / +8 settings；`license` 逐条声明 |
| 文档 | 本文 + `数据源软件/docs/22_levistock整合_20261004.md`；`AGENTS.md` 数据边界新增本批条目 |
| 计划任务 | **未新增/未修改**（`config/tasks.yaml` 未动；靠一键更新按 `writers:` 驱动） |
| 其他未改 | 未改 `config/params.yaml`、未改任何既有 `.py`（本批只**新增** 2 个写入器 + 1 个适配器 + 1 个 smoke） |

---

## 7. 复算命令

```powershell
$py = "D:\DEEPSEEK\DSHQuant\.venv\Scripts\python.exe"

# ① 落库（只读 store parquet；幂等）
Set-Location D:\DEEPSEEK\DSHQuant
& $py -X utf8 data\fetch_kph_review.py --from-store     # 开盘红 7 表
& $py -X utf8 data\fetch_cls_market.py --from-store     # 财联社 8 表
& $py -X utf8 data\fetch_kph_review.py --stats
& $py -X utf8 data\fetch_cls_market.py --stats

# ② 取数（在数据源软件侧；区间回补要一次覆盖整个区间 —— store 文件是整文件覆盖）
Set-Location D:\DEEPSEEK\数据源软件
& $py -X utf8 -m datasource fetch sentiment --source levistock_kph_sentiment --date 2026-09-01 --date-end 2026-09-30
# …其余域见 docs/22 §10

# ③ 自测
& $py -X utf8 tests\smoke_levistock.py      # 56/56 PASS
& $py -X utf8 tests\test_core.py            # 28/28 PASS
& $py -X utf8 tools\check_config_parity.py  # 配置对等性：OK
```

**实测输出（2026-10-04）**：
`fetch_kph_review` → `[结果] rows=14340 new=0`（幂等）；`fetch_cls_market` → `[结果] rows=1345 new=0`；
`smoke_levistock` → **56/56**；`test_core` → **28/28**；`check_config_parity` → **OK**（域 65/65、源 104/104）。

---

## 8. 边界（必须与结论一起读）

* **快照类不可回补**：`emotion_cls` / `zt_pool_cls` / `wind_*` / `mainline_cls` / `sector_heat_cls` /
  `sector_rotation_cls` / 同花顺人气榜 —— 上游**无日期参数**，漏一天即永久缺口；
  `as_of` 由交易日历派生的"最近已收盘交易日"决定（**不用系统日期**：2026-10-04 是国庆休市，
  用系统日期会写错分区）。⇒ 库里 `as_of=2026-09-30` **不代表"那天抓的"**（长假里抓的也是它，同日覆盖属预期）。
* **可回补的只有**：开盘红全部历史端点 + 财联社电报（`telegraph_cls`，PK=上游 `id`）。
* **家数 vs 名单**：`market_breadth_kph` 是家数口径；`pool_rows_kph` 是**名单**（更小）—— 不可互换。
* **`f4`/`f29` 不是语义列**（见 §5.1 的 1/2 条）；**成交额单位万元**；财联社的百分比字段是**字符串**。
* **同上游声明**：`levistock_em_pools`（东财四池）与 `pool_rows` 同源、`levistock_ths_hot` 与
  `data/fetch_hot_rank.py` 的 adata 热股同源 ⇒ **不是抗封冗余**；本批**刻意不给它们建表**
  （没有新数据事实，避免制造"看起来是多源"的假冗余）。
* **`sector_rank_kph` 的 `f17`/`f60..f62` 未命名**（语义未独立验证）⇒ 消费方别按名字猜。
* **`market_flow_kph` 的 `row_key` 是本地 sha1**（上游无自然键）⇒ 跨版本重灌时 key 稳定，
  但**不要**用它做业务排序。

---

## 9. 未做（明确留给下一批）

1. **财联社板块行业行情**（`sector_industry_cls`）与**财联社 K线/分时**、**东财 K线/指数/批量快照**、
   **问财**、**交易日历** —— 均为重复能力（理由见 22 号文档 §7）。
2. **画像/因子接入**：本批只做到"落库 + 登记"，**未**把 `market_breadth_kph` 的 10 档分布 /
   `pool_rows_kph` 的风向标 / `market_flow_kph` 的事件流做成因子送进 9 步入池流程 —— 那是下一批的活
   （先按 `factor-mining-workflow` 定义口径，再走验收五步）。
3. **`market_breadth_kph` 的长历史**：本批只回补了 9 月（`settings.levistock_max_days=30`）。
   开盘红历史端点理论上可往前灌更多；要长期序列需分批回补（注意 store 整文件覆盖的约束）。

---

*维护：DSHQuant 数据源补全作业 · 2026-10-04 ｜ 上游：fleetinglife/levistock（MIT，94★）*
*姊妹文档：`D:\DEEPSEEK\数据源软件\docs\22_levistock整合_20261004.md`*
