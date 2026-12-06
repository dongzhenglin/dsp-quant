# quant_data 迁移说明（2026-09-17）

> 本文记录一次外部数据集迁移的**口径结论**与**产物落点**，供后续开发与因子研究查阅。
> 迁移已执行完毕，源目录 `D:\DEEPSEEK\quant_data` 已清空（0 文件残留）。
> 可追溯证据：`data/migration/`（脚本 `m01`~`m11`、台账 `migration_manifest.json`、处置表 `disposition.json`、
> 单位审计 `unit_audit.json`、`evidence/` 下 36 份校验日志）。
> 完整报告：`report/data_migration_report_<ts>.md`。

---

## 一、单位口径（★最重要：源与本地口径不一致，直接入库会静默出错）

| 字段 | quant_data 单位 | 本地口径 | 换算 |
|---|---|---|---|
| `daily.volume` | 股 | 股 | ×1 |
| `daily.amount` | **万元** | 元 | **×10000** |
| `minute.amount` | **万元** | 元 | **×10000** |
| `minute.volume` | 股 | 股 | ×1 |
| `valuation.total_mv` / `float_mv` | **元** | — | ×1 |
| `valuation.total_capital` / `circulating_capital` | **股** | — | ×1 |
| `margin.*`（两融金额 7 列） | **万元** | `rzrq_full.db` 为元 | **×10000** |
| ↳ **★2026-10-02 更正**：真正需要 ×10000 的只有 **3 列金额**（`finance_balance`/`finance_buy`/`finance_net`）；`finance_repay`、`slo_repay`、`slo_net` 装的是**股数量**（东财 RQMCL/RQCHL/RQJMG），**不该乘**；且 `finance_repay` 与 `slo_sell_amount` 两列在迁移源里**命名互换**（`finance_repay` 实为 RZCHE 融资偿还额）。上述错误已就地修复并留备份表 `margin_stock_fix4_bak`，详见 docs/数据说明.md 的两融条目。 |
| `margin.slo_volume` | 股 | — | ×1 |
| `income.revenue` | 元，**单季** | `finance_ts.db` 为累计 | 需按年累加 |
| `income.revenue_q` | 万元，**单季** | — | ×1e4 → 元 |
| `income.net_profit_excl_min_int_inc` | 元，**单季** | — | ×1 |
| `tick.time` | **毫秒 epoch（UTC）** | — | **+8h → 北京时间** |
| `tick.volume` | **手**，且**当日累计** | — | **×100 → 股**；勿求和 |
| `tick.amount` | 元，且**当日累计** | — | ×1；勿求和 |

**锚点证据（实测，非推断）**

- `daily.amount`：600519.SH@2026-06-02 quant=476,996.31 万元 ↔ `bars.db`=4,769,963,104 元，比值 **0.00010000**
- 财务单季口径：Σ 四单季 `revenue_q`×1e4 == `finance_ts.db` 年末累计，比值 **1.000000**
  （600519.SH / 000001.SZ / 300750.SZ / 000002.SZ 多年份）
- `tick`：000001.SZ@2026-07-20 末快照 `volume` 1,567,304 手 ×100 = 156,730,400 股 vs 日线 156,730,393
  （比值 1.00000004）；`amount` 1,713,460,189 vs 1,713,460,190（比值 1.000000）
- 两融：2026-09-07 逐票合计 249,961,060 万元 = 2.4996e12 元 ≈ 市场级（SZSE+SSE+BJSE）2.5788e12 元

---

## 二、分钟线口径（易被误判为数据错误）

| 序列 | 合计 / 日线 | 原因 |
|---|---|---|
| **5 分钟** | **1.0000** | 首根 K 线（09:35）含 09:25 集合竞价 |
| **1 分钟** | **0.974 ~ 0.987** | 序列自 09:31 起，**不含集合竞价** |

→ 差额是口径差异而非缺陷；做分钟级量额归因（如 `open_vol_share`）时须注意。

---

## 三、迁移前的冗余（逐值验证后可推导，已删除释放 18.13 GB）

1. **`l1_l2_factors`（11.16 GB）= `l1_factors` ∪ `l2_factors`**
   证据：20 个交易日 × **33,051,904 单元格**逐列比对，**0 处不一致**；0 行无法由 l1∩l2 重建。

2. **9 个数据集的 `dt=YYYYMMDD/` 横截面分片（约 7 GB）** = per-symbol 文件的另一视图。
   证据：双向验证（dt→per-symbol 与 per-symbol→dt），值不一致 **0**。

   > ⚠ **唯一例外：`5_technical_derived/valuation` 的 `dt=` 是 per-symbol 的【超集】**
   > （如 2017-01-20 多 174 行）。全量验证：per-symbol 10,677,045 行
   > ⊂ lake 10,814,560 键，**0 缺失**。
   > → 该数据集必须**由 `dt=` 侧构建**，不可删 `dt=` 留 per-symbol。

---

## 四、源数据的真实缺陷（非迁移问题，下游需容错）

| 缺陷 | 说明 |
|---|---|
| `income` 列稀疏 | 43 列中多数股票仅约 15 列有效；`operating_revenue`/`tot_profit`/`cost_of_goods_sold` 约半数股票缺失 |
| 死因子 | `ind_netflow_rank_20`、`concept_flow_rank` 在所有日期恒为全 NaN |
| `l2_factors` 分段缺失 | 17 个 `micro_vpin_*` 因子在 2024-11 附近整段全 NaN |
| `l1_factors` 早期稀疏 | 2016-01-04 有 86/110 因子列全 NaN（与「turn 2019 前缺失」一致，非新问题）|
| dt 分片 schema 不一致 | `date` 精度 ns/us 混用；同列 int64/double 混用；少数分片多出 `release_id`/`published_at` → 迁移时统一为 `code`/`date`→string、数值列→double |
| `.tmp` 残留 | 2 个 0 字节文件（写入中断痕迹），随清理移除 |

---

## 五、覆盖边界（源侧限制，补不到不是 bug）

- **日线** 2016-01-04 起。本地既有 `bars.db(qfq)` 覆盖 **2000-01 起、更全**
  （400 只抽样：源侧独有仅 34 行 = 0.0045%，本地独有 402,182 行）
  → `daily_forward` **判定被既有 qfq 取代，未迁移**（不混源合并，避免价格基准断裂）
- **分钟线** 仅 2026-01-05 ~ 2026-07-31（139 个交易日）
- **逐笔** 仅 2026-07-20 单日
- **财务** 2016-03-31 起；**两融逐票** 2016-01 起 / 3,867 只
  → **★2026-10-02 已回补**：`data/backfill_margin_stock.py` 从东财逐票明细补 2010-03-31~2015-12-31
  （+647,578 行 / 1,380 个交易日 / 9 天上游系统性缺行如实留空）→ 现 **5,586,154 行 / 4,834 只 / 2010-03-31 起**；
  补的是 4 个已证一致列（`finance_balance/finance_buy/finance_net/slo_volume`），另 4 列在 2010-2015 **刻意留 NULL**
  （避免复制当时尚未修复的 4 列缺陷）。
- 本地既有 `data/minute/download/*_price_zip/2026.zip` 的 1m **仅 300 只**
  → quant_data 分钟（5,560 只）为**高价值增量**

---

## 六、迁移产物落点

| 目标 | 内容 |
|---|---|
| `data/cache/bars.db` | `adjust='none'` + `adjust='hfq'` 各 **10,675,854 行**（5,559 只，2016-01-04~2026-09-08）；既有 `qfq` 未被破坏 |
| `data/cache/finance_ext.db` | 8 表：income/balance/cashflow/capital/per_share/pershare_index/holder_num/dividend_factors（含 `period`/`ann_date` PIT 列 + `_units` 口径表）|
| `data/cache/rzrq_stock.db` | `margin_stock` **4,938,005 行**（逐票两融，金额已 ×10000 转元）|
| `data/cache/index_daily.db` | `index_daily` 113,843 行 / 46 个指数 |
| `data/cache/sector.db` | `sector_member` 79,228（583 板块）、`index_weight` 2,800（7 指数）、`trading_calendar` 2,596 |
| `data/cache/instrument.db` | `instrument` 5,567 行 × 152 列（标的详情）|
| `data/cache/bond_etf.db` | `convertible_bond` 316、`etf_pcf` 1,604、`etf_component` 190,366 |
| `data/cache/tick.db` | `tick` **22,363,621 行** / 5,529 只（北京时间；额外派生 `volume_delta`/`amount_delta` 增量列）|
| `data/lake/`（27.31 GB）| `factors/l1`（11 文件）、`factors/l2`（4 文件）、`features/daily`、`features/daily_prepared`、`derived/technical_indicators`、`derived/valuation`、`derived/market_sentiment` |
| `data/minute/backfill/1m/`, `5m/` | 各 **139 个新日期文件**（2026-01-05 ~ 2026-07-31）|

**列名归一**：`symbol` → `code`，`time` → `date`（lake 与 SQLite 新增表统一）。

---

## 七、复现方式

```bash
D:/DEEPSEEK/DSHQuant/.venv/Scripts/python.exe data/migration/m01_dedupe.py          # 去重（已验证）
D:/DEEPSEEK/DSHQuant/.venv/Scripts/python.exe data/migration/m02_daily_bars.py      # 日线 → bars.db
D:/DEEPSEEK/DSHQuant/.venv/Scripts/python.exe data/migration/m03_minute.py 1m 5m    # 分钟 → per-date parquet
D:/DEEPSEEK/DSHQuant/.venv/Scripts/python.exe data/migration/m04_finance.py         # 财务 8 表
D:/DEEPSEEK/DSHQuant/.venv/Scripts/python.exe data/migration/m05_lake.py            # 宽表 → lake
D:/DEEPSEEK/DSHQuant/.venv/Scripts/python.exe data/migration/m06_base.py            # 基础/板块/指数
D:/DEEPSEEK/DSHQuant/.venv/Scripts/python.exe data/migration/m06b_margin_units.py   # 两融单位修正
D:/DEEPSEEK/DSHQuant/.venv/Scripts/python.exe data/migration/m07_bond_tick.py       # 债券/ETF/逐笔
D:/DEEPSEEK/DSHQuant/.venv/Scripts/python.exe data/migration/m08_audit_report.py    # 资产盘点 + 核查
D:/DEEPSEEK/DSHQuant/.venv/Scripts/python.exe data/migration/m09b_valuation_cover.py # valuation 全量覆盖验证
D:/DEEPSEEK/DSHQuant/.venv/Scripts/python.exe data/migration/m09_cleanup.py         # 逐项验证后清理（破坏性）
D:/DEEPSEEK/DSHQuant/.venv/Scripts/python.exe data/migration/m10_report.py          # 生成报告
```

> 迁移后自动核查 **18/18 项通过**；`quant_data` 残留 0 文件。

*本文与 `docs/数据说明.md` 配套阅读——后者描述本地口径，本文描述外部源口径与换算。*
