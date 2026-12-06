# 数据源补全 · capitalfarmer（老东财 API 库能力清单）· 2026-10-04

> 答复用户提问：**能否用 https://github.com/lemonche/capitalfarmer 补全 DSHQuant 的数据 /
> 优化完善数据下载功能（如有类似功能作为备选源或域）？**
> 本文件＝DSHQuant 侧**落库记录**；源适配层（现代端点重实现 + 登记）在配套兄弟仓
> `D:\DEEPSEEK\数据源软件\datasource\adapters\capitalfarmer.py` 与 `config/sources.yaml`，
> 其文档见该仓 `docs/`（本批 Lead 侧记录）。
> 端点活体证据：`D:\DEEPSEEK\_ext_repos\capitalfarmer_probe\PROBE_REPORT.md`（老库直探 35 端点）
> 与 `D:\DEEPSEEK\_ext_repos\capitalfarmer_probe2\MODERN_REPORT.md`（能力清单 → 现代报表实测）。
> 实测时间 **2026-10-04 12:1x~12:17**（store 快照 sha256 已钉在 §3）；全部数字为实测，复算命令见 §6。

---

## 0. 一句话结论

**老库的 URL 一个都不能用了，但它的能力口径全都能用。**

上游 `github.com/lemonche/capitalfarmer` 的 **35 个自有端点实测 32 个已死**
（302 → 东财首页 HTML / 6 字节 `120897` / `ConnectTimeout`；出处 `MODERN_REPORT.md:11`），
⇒ **照抄 URL 拿不到任何数据**。本批按本仓先例（`eastmoney_spider` → `eastmoney_reports.py`、
`adata` → `adata_source.py`）做的是**「移植能力清单到现代端点」**：把老库仍然成立的
6 张报表口径（机构买卖、营业部席位明细、营业部胜率排行、机构持仓、互联互通成交、北向个股持股）
改打今天的东财 `datacenter-web` / `dataapi/zlsj`，落在「数据源软件」`store/`，再由本仓落库。

DSHQuant 侧本批新增 **5 张表 / 3 个库**（**4 张是真新事实，1 张是既有表的同库补充**）：

| 落点 | 表 | 行数（实测，★扩窗后复测值） | 一句话价值 |
|---|---|---|---|
| `lhb_full.db` | `lhb_org_daily` | **848**（2026-09-01~09-30） | 龙虎榜**机构席位**买卖家数与净额（既有 `lhb_detail` 只有个股汇总） |
| `lhb_full.db` | `lhb_dept_daily` | **838**（单日 2026-09-30） | **营业部席位级**买卖明细（本仓此前**零**席位维度） |
| `lhb_full.db` | `lhb_dept_rank` | **737** | 营业部 **1/2/3/5/10 日窗口**胜率排行（窗口统计，不是某天快照） |
| `insti_hold.db` | `insti_hold` | **9,148**（2026-06-30 × 6 类机构） | 按 **机构类型 × 报告期**的持仓横截面（可随每期刷新） |
| `north_flow.db` | `hsgt_flow_daily` | **15,521**（2014-11-17~2026-09-30） | **南向**（港股通）资金流 —— 既有 `north_flow_daily` **零南向** |

### 0·补 ★扩窗后复测（2026-10-04 12:2x，**本节数字优先于下文 §3/§5 的早期快照**）

首次落库时「数据源软件」的 store 还处在**收窄的自测窗口**（`insti_hold` 只取社保一类、`hsgt_flow` 只取一天），
随后 Lead 把取数窗口扩到生产口径并重跑三个写入器（**幂等**，行数随 store 变，**未改一行代码**）：

| 资产 | 扩窗前（§3 快照） | **扩窗后（权威值）** | 区间 |
|---|---|---|---|
| `lhb_full.db::lhb_org_daily` | 40 | **848** | 2026-09-01 ~ 2026-09-30（30 天一次拉全，2 页） |
| `lhb_full.db::lhb_dept_daily` | 838 | **838** | 2026-09-30（单日；30 天区间另需 `--date/--date-end`） |
| `lhb_full.db::lhb_dept_rank` | 737 | **737** | 窗口统计（`statistics_cycle=01`） |
| `insti_hold.db::insti_hold` | 615（仅社保） | **9,148** | 报告期 2026-06-30 × 6 类机构 |
| `north_flow.db::hsgt_flow_daily` | 6（仅一天） | **15,521**（`net_disclosed` 0→**1,500** / 1→**14,021**） | 2014-11-17 ~ 2026-09-30 |
| （store，未落库）`northbound_hold` | 1,000 / 2 只 | **30,447 / 20 只** | 各票起点不同，20 只合计 **2017-03-16 ~ 2024-08-16**（1,723 个交易日） |

★★ **扩窗后最硬的一条结果：跨源逐日对账由「0 条可比」变成「1,771 条全部一致」**，
并**第三次独立证实了「本表金额＝百万元」**：

```
[对账] 北向：north_flow_daily.net_total（元） ↔ hsgt_flow_daily(005).net_deal_amt（百万元，比较前 ×1000000）
  可比日期（两边都披露）= 1771 条
  换算后一致（|差| ≤ 1.5 元）= 1771 条 ｜ 不一致 = 0 条 ｜ 最大 |差| = 1.000010 元
  ✓ 全部一致（同源同事实：两边都来自东财 RPT_MUTUAL_DEAL_HISTORY；差异只可能来自 adata 的 math.ceil 取整，≤1 元）
```

* 区间：`north_flow_daily` 已披露 2017-01-03~2024-08-16 ∩ `hsgt_flow_daily(005)` 已披露 2014-11-17~2024-08-16
  = **1,771 个交易日**（与 DSHQuant 旧账"有效 1,771 行"逐日吻合）。
* 换算前二者相差**恰好 1e6 倍**（例：2017-01-03 `net_total=-56,290,000` 元 vs `005 net_deal_amt=-56.29`）
  ⇒ 若不做单位换算，会得到"**1,771 条全不一致**"的**假结论**（脚本首版就是这样，已修）。
* 最大 |差| = **1.00001 元**，来自 adata 的 `math.ceil`（最多 +1 元）叠加 float 表示误差
  ⇒ 对账容差定为 **1.5 元**（不是"放宽到忽略量级"：单位错时差值是 1e6 倍量级）。
* ⇒ 这条对账**同时证明四件事**：① 单位＝百万元；② adata 与东财原始报表**同源一致**；
  ③ 披露断点 2024-08-16 正确；④ 本表落库**没有**做任何自创换算（原样存，比较时才 ×1e6）。

复算：`& $py -X utf8 data\fetch_hsgt_flow.py --stats`（对账段）、`data\capitalfarmer_source.py --probe`（store 现况）

★另有 1 个能力的**取数层已通、本批未落库**：北向个股持股明细（`capitalfarmer_source.northbound_hold()`）。
★★**它不是"最新持股"**：上游 `RPT_MUTUAL_HOLDSTOCKNDATE_STA` **停在 2024-08-16**（2025+ 报 `9201 空`；
出处 `MODERN_REPORT.md:350/660`），本次实测两个样本票 `MAX(trade_date)` 都是该日（§3.6）。

---

## 1. 为什么这是"真缺口"（旧账原文与实测核对）

用户提问里的**旧账/前提**逐条核对（★有两条**与实测不符**，已就地更正，见 §5）：

| 旧账原文（任务简报） | 实测 | 判定 |
|---|---|---|
| `grep capitalfarmer` 在 DSHQuant 下为空 | 实测为空 ✓ | 成立 |
| 老库 35 个端点 32 个已死 | `MODERN_REPORT.md:11`「自有端点 **32/35 已死**(302 跳东财首页 / ConnectTimeout)」 | 成立 |
| `lhb_org` 40 行 / 26 列 | 实测 **40 / 26** ✓（sha256 `c5bbb649…`） | 成立 |
| `lhb_org` `(trade_date,code)` 有 8 行重复 | 实测 dup = **8**；`(trade_date,code,explanation)` dup = **0** ✓ | 成立 |
| `lhb_dept` 838 行 / 22 列；重键 196→190→80→80 | 实测 **838 / 22**；dup = **196 / 190 / 80 / 80**（逐项一致）✓ | 成立 |
| `lhb_dept_rank` 737 行 / 20 列，无日期列 | 实测 **737 / 20**，无日期列，`statistics_cycle` 全是 `01` ✓ | 成立 |
| `insti_hold` **5,926 行 / 25 列**（type1 基金 + type3 社保） | ★**扩窗后复测（优先）**：store 现值 **9,148 行 / 27 列**（报告期 2026-06-30 × 6 类机构，见 §0·补）；首次落库时 store 处在自测窗口（615 行、仅社保） | **已在 §0·补 更正** |
| `hsgt_flow` **42 行 / 21 列**；上游最早 2014-11-17、全量 15,521 行 | ★**扩窗后复测（优先）**：store 现值 **15,521 行 / 2014-11-17~2026-09-30**（`--date 2014-11-17 --date-end 2026-09-30`），与上游全量 `count` **逐行吻合**（见 §0·补） | **已在 §0·补 更正** |
| `northbound_hold` 1,000 行 / 20 列，`MAX(trade_date)=2024-08-16` | 实测 **1,000 / 20**；`600519` 与 `000001` 各 500 行，`MAX` 都是 **2024-08-16** ✓ | 成立 |
| `buy_times/sell_times` 与 `buy_count/sell_count` 不恒等（例：002463 SELL_TIMES=3 / SELL_COUNT=0） | 不恒等**成立**；★但 `002463` **不在这 40 行样本里**（本次样本只有 2026-09-30 一天，32 只票）⇒ 该例只能引其出处，不能声称在本表复现 | 部分成立 |
| 北向 `net_deal_amt` 自 2024-08-19 起 NULL | 实测本次 6 行里 001/003/005 全 NULL、002/004/006 全有值 ✓（`MODERN_REPORT.md:448/639`） | 成立 |
| `finance_ext.db::holder_num` 197,017 行 / 46 列 / 2017-06-30~2026-09-06 | 实测 **197,017 行 / 46 列 / `endDate` 20170630~20260906** ✓ | 成立 |

**真实缺口（本仓此前确实没有的东西）**：
① **营业部席位维度**（`lhb_full.db::lhb_detail` 只有个股汇总，实测 **230,249 行 / 14 列**，PK `(date,code)`）；
② **机构席位买卖家数**（`BUY_TIMES/SELL_TIMES` 这一套在既有表里不存在）；
③ **营业部窗口胜率排行**（全库零命中）；
④ **南向（港股通）资金流**（`north_flow_daily` 只有北向）。

⚠️**唯一必须准确表述的一条**：机构持仓**不是**"全库空白" ——
`finance_ext.db::holder_num`（**197,017 行 / 46 列 / 2017-06-30 ~ 2026-09-06**，按股票汇总、
一次性静态迁移、不随期刷新）早已存在。本批的 `insti_hold` 与它是 **互补 / 可交叉校验**：
按 **`org_type`（基金/QFII/社保/券商/保险/信托）× 报告期**的横截面，带 `holdcha`（增/减/不变/新进）
与比例字段，**可随每期刷新**。⇒ 文档与登记一律写「互补」，**禁止**写「填补空白」。

---

## 2. 做了什么

### 2.1 取数层：`data/capitalfarmer_source.py`（新增，只读）

* `STORE_FILES`：**4 个域 / 6 个文件**（`lhb_seat` 一域三文件，故逻辑名与域**不是一一对应**）；
* `class CapitalfarmerUnavailable(RuntimeError)`：**缺文件明确报错，绝不返回空表冒充「没数据」**
  （沿用 `eastmoney_reports_source.py` / `offshore_reader.py` 纪律）；
* 6 个 loader（`lhb_org()` / `lhb_dept()` / `lhb_dept_rank()` / `insti_hold()` / `hsgt_flow()` /
  `northbound_hold()`）+ `LOADERS` 映射：**一律原样返回**（不改名、不去重、不 fillna、不换算单位）；
* `state()` / `--probe`：打印每个文件的 存在性 / 行数 / 列数 / **`MIN·MAX(日期列)`** / 唯一日期数；
  ★**`MAX(trade_date)` 是必打项** —— 北向个股持股停在 2024-08-16、hsgt_flow 是滚动窗口，
  不打印断点，下一个人就会把它当"最新数据"用；
* 落库路径走 `config/params.yaml → data.capitalfarmer.{lhb_db,insti_hold_db,hsgt_flow_db}`，
  缺段一律回退缺省（`lhb_full.db` / `insti_hold.db` / `north_flow.db`），**不崩溃**。

### 2.2 落库脚本（3 个新增）

| 脚本 | 目标 | 主键 | 关键设计 |
|---|---|---|---|
| `data/fetch_lhb_seat.py` | `data/cache/lhb_full.db` 三张新表 | 见下 | **行指纹 PK** + `is_real_dept` 标记 + 动态 schema |
| `data/fetch_insti_hold.py` | `data/cache/insti_hold.db::insti_hold` | `(report_date, org_type, code)` | **按报告期覆盖**（上游哪天少给一类机构，表里就少一类） |
| `data/fetch_hsgt_flow.py` | `data/cache/north_flow.db::hsgt_flow_daily`（同库新增表） | `(trade_date, mutual_type)` | **披露口径硬断言** + 北向对账 |

三张 lhb 表的 PK（**都不是"自然键"，是被数据逼出来的**）：

| 表 | PK | 为什么是它 |
|---|---|---|
| `lhb_org_daily` | `(trade_date, code, explanation)` | 实测 `(trade_date,code)` dup=8（同一票同日多条上榜原因）⇒ 只用前两列**静默丢 8 行**（40→32） |
| `lhb_dept_daily` | `row_key` = **全业务字段 sha1** | 上游**没有文档化的自然键**（见 §4.3） |
| `lhb_dept_rank` | `(statistics_cycle, dept_code)` | ★**无日期列**：过滤键是窗口码 `statistics_cycle`，实测 dup=0 |

通用纪律（三个脚本一致）：
* **动态 schema**：列由本次 DataFrame 决定，上游加字段自动 `ALTER TABLE ADD COLUMN`（不静默丢列）；
  尾部列 `source` / `updated_at` 由脚本补，且**在建表阶段**就保证存在；
* **PK 用 UNIQUE 索引表达**（`ux_<表>_pk`），冲突由 `INSERT OR REPLACE` 消费 ⇒ 重跑幂等；
* **PK 列不允许 NULL**：NULL 在 SQLite 唯一索引里**不去重**（假主键）⇒ 带 NULL 直接判失败；
* **失败三态**：`缺 store 文件` → `CapitalfarmerUnavailable`（exit 2）；
  `文件存在但 0 行` → 打印 `[空]` 正常退出；`写入失败/口径断言不过` → exit 1；
* CLI 统一：无参＝增量幂等；`--stats` / `--dry-run` / `--full`（**不得进计划任务**）/ `--start` / `--end`。

### 2.3 落盘与登记

* **落盘**：`lhb_full.db`（+3 表，既有 `lhb_detail` **未动**）、`insti_hold.db`（**新库**）、
  `north_flow.db`（+`hsgt_flow_daily`，既有 `north_flow_daily` **未动**）；
* **登记**：本批的 `dshquant_map.yaml`（域 `lhb_seat` / `insti_hold` / `hsgt_flow` 的
  `assets` + `writers` + `notes`）由 **Lead 在「数据源软件」侧做**，本仓**未动**该文件；
* **`config/tasks.yaml` 未改**：本批**不新增计划任务**，靠一键更新按 `writers:` 驱动；
* **本仓约定遵守**：取数在「数据源软件」、DSHQuant 只落库；未复制上游任何代码
  （`capitalfarmer` **无 LICENSE** ⇒ 只移植能力与字段口径，不搬运实现，也不复制其数据再分发）。

---

## 3. 实测数字（全部为 2026-10-04 本次实测）

> ★★**阅读提示**：本节是**首次落库时的快照**（当时 store 处在收窄的自测窗口）。
> Lead 随后把窗口扩到生产口径并重跑三个写入器 —— **行数与对账结论以 §0·补 为准**：
> `lhb_org_daily 848` / `insti_hold 9,148` / `hsgt_flow_daily 15,521`（对账 **1,771 条全部一致**）。
> 本节保留原始输出是为了留痕（哪一步观察到什么），**不要拿这里的 40 / 615 / 6 行当现值**。

**store 快照（落库时的输入，sha256 钉死）** —— ★store 文件在本批作业期间被上游重写过多次
（`insti_hold` 12:06:27 → 12:10:23 → 12:10:48；`hsgt_flow` 12:06:27 → 12:10:24 → 12:11:57），
下表是**落库时刻（12:12 之后未再变化）**的快照：

| 逻辑名 | 行数 | 列数 | 日期范围 | sha256（前 16 位） |
|---|---|---|---|---|
| `lhb_org` | 40 | 26 | 2026-09-30 ~ 2026-09-30 | `c5bbb6496eb19f30` |
| `lhb_dept` | 838 | 22 | 2026-09-30 ~ 2026-09-30 | `6a768bfc21c394d2` |
| `lhb_dept_rank` | 737 | 20 | **无日期列**（`statistics_cycle='01'`） | `b21f589798e2b341` |
| `insti_hold` | 615 | 26 | 2026-06-30（`report_date`） | `39ad32e1e5c729ae` |
| `hsgt_flow` | 6 | 21 | 2026-09-30 ~ 2026-09-30 | `4e91167c54788b18` |
| `northbound_hold` | 1,000 | 20 | 2022-04-27 ~ **2024-08-16** | `b380ef056831bf60` |

### 3.1 `--probe` 原始输出（逐字）

```
[store] 数据源软件 = D:\DEEPSEEK\数据源软件
逻辑名 | 域 | 存在 | 行数 | 列数 | MIN(日期) | MAX(日期) | 唯一日期数
lhb_org | lhb_seat | ✓ | 40 | 26 | 2026-09-30 | 2026-09-30 | 1
lhb_dept | lhb_seat | ✓ | 838 | 22 | 2026-09-30 | 2026-09-30 | 1
lhb_dept_rank | lhb_seat | ✓ | 737 | 20 | - | - | ★无日期列（窗口统计；过滤键 statistics_cycle）
insti_hold | insti_hold | ✓ | 615 | 26 | 2026-06-30 00:00:00 | 2026-06-30 00:00:00 | 1
hsgt_flow | hsgt_flow | ✓ | 6 | 21 | 2026-09-30 | 2026-09-30 | 1
northbound_hold | northbound_stock | ✓ | 1000 | 20 | 2022-04-27 | 2024-08-16 | 540
[结论] 6 / 6 个文件齐备
```

### 3.2 落库结果 + 幂等（第二次跑行数不变）

> 摘自脚本 stdout（`[结果]` 行的逐字格式见 §6 复算回贴）；★第二次重跑的数字与第一次**完全相同**。

```
[取数] lhb_org_daily ← store/lhb_org：40 行（PK=trade_date,code,explanation）
[入库] lhb_org_daily 2026-10-04 → 写入 40 行 / 表内合计 40 行 / PK 重复 0
[取数] lhb_dept_daily ← store/lhb_dept：838 行（PK=row_key）
[入库] lhb_dept_daily 2026-10-04 → 写入 838 行 / 表内合计 838 行 / PK 重复 0
[取数] lhb_dept_rank ← store/lhb_dept_rank：737 行（PK=statistics_cycle,dept_code）
[入库] lhb_dept_rank 2026-10-04 → 写入 737 行 / 表内合计 737 行 / PK 重复 0
[结果] lhb_org_daily=40 行(表内 40) ｜ lhb_dept_daily=838 行(表内 838) ｜ lhb_dept_rank=737 行(表内 737)
[覆盖] insti_hold 报告期 ['2026-06-30'] 旧行删除 615 行（再按 PK 写入本次内容）
[入库] insti_hold 2026-10-04 → 写入 615 行 / 表内合计 615 行 / PK 重复 0
[入库] hsgt_flow_daily 2026-10-04 → 写入 6 行 / 表内合计 6 行 / PK 重复 0
```

### 3.3 库内自查（sqlite 实测）

| 库 / 表 | 行数 | 列数 | 唯一索引（PK） |
|---|---|---|---|
| `lhb_full.db::lhb_detail`（既有，**未动**） | **230,249** | 14 | `(date, code)` |
| `lhb_full.db::lhb_org_daily`（新） | **40** | 27 | `ux_lhb_org_daily_pk (trade_date, code, explanation)` |
| `lhb_full.db::lhb_dept_daily`（新） | **838** | 25 | `ux_lhb_dept_daily_pk (row_key)` |
| `lhb_full.db::lhb_dept_rank`（新） | **737** | 21 | `ux_lhb_dept_rank_pk (statistics_cycle, dept_code)` |
| `insti_hold.db::insti_hold`（新库） | **615** | 27 | `ux_insti_hold_pk (report_date, org_type, code)` |
| `north_flow.db::north_flow_daily`（既有，**未动**） | **2,270** | 13 | `trade_date`（`disclosed={0:499, 1:1771}` 未变） |
| `north_flow.db::hsgt_flow_daily`（新） | **6** | 22 | `ux_hsgt_flow_daily_pk (trade_date, mutual_type)` |

关键分布（实测）：

* `lhb_org_daily`：`code` 32 只 / `explanation` 17 种；**若 PK 只用 `(trade_date,code)` 会塌成 32 行 ⇒ 静默丢 8 行**；
* `lhb_dept_daily`：`side` = buy **418** / sell **420**；`dept_code` 240 个；
  `is_real_dept` = 1 → **687 行（81.98%）** / = 0 → **151 行（18.02%）**；`row_key` 长度恒 40、非空 838、重复 0；
* `lhb_dept_rank`：`statistics_cycle` 只有 `01`（近一月）；`dept_code` 737 个全不重复；
* `insti_hold`：`org_type='3'`（社保）615 行 / 615 只（**每只一行**）；
  `holdcha` 分布 = 新进 **179** / 增仓 **176** / 减仓 **169** / 不变 **91**；
* `hsgt_flow_daily`：`net_disclosed` = {0: **3**, 1: **3**}；**北向 3 类 `net_deal_amt` 全 NULL（非空 0 行）**，
  南向 3 类有值（`002=5094.33` / `004=1769.28` / `006=6863.61`，单位见 §4.6）；
  金额列非空分布 = `net_deal_amt 3 / deal_amt 6 / buy_amt 3 / sell_amt 3 / accum_deal_amt 3 /
  fund_inflow 0 / quota_balance 0 / hold_market_cap 3`。

### 3.4 `buy_times/sell_times` vs `buy_count/sell_count` 的三种口径（★引用必须写明用哪种）

| 比较 | 两边都有值且不同 | 单边 NULL | 两边都 NULL | pandas `!=`（把"两边都 NULL"也算不同） |
|---|---|---|---|---|
| `buy_times` vs `buy_count` | **7** | 4 | 7 | **18** |
| `sell_times` vs `sell_count` | **11** | 6 | 10 | **27** |

⇒ 两个"不恒等行数"都对：pandas 的 `!=` 对 `NaN` 返回 True，SQLite 的 `IS NOT` 是 null-safe 比较。
**结论不变**：这套列**不可互换、不可互相填充**，全套原样落。

### 3.5 北向对账（★★原文结论「无法对账」已在扩窗后**就地更正为「1,771 条全部一致」**，见 §0·补）

```
[对账] 北向：north_flow_daily.net_total ↔ hsgt_flow_daily(mutual_type='005').net_deal_amt（两边都 disclosed=1）
  north_flow_daily 全区间 2017-01-03 ~ 2026-09-30 ｜ 已披露区间 2017-01-03 ~ 2024-08-16
  hsgt_flow_daily(005) 全区间 2026-09-30 ~ 2026-09-30 ｜ 已披露区间 None ~ None
  可比日期（两边都披露）= 0 条
  → 0 条 ⇒ **本次无法对账**：两个「已披露」区间不相交。这是事实证据，**不是**「一致」
```

**为什么是 0 条**：`north_flow_daily` 的 **已披露** 区间止于 **2024-08-16**（监管自 2024-08-19
停披露北向净买入额），而本次 store/hsgt_flow 只有 **2026-09-30 一天**，且该日北向 `net_deal_amt`
本就是 NULL ⇒ 两边**没有任何一天同时有值**。要让对账真正发生，须让 store/hsgt_flow 覆盖
**2017-01-03 ~ 2024-08-16**（数据源软件侧把取数锚点/窗口前移，本次实测该端点上支持任意日期区间）。

### 3.6 北向个股持股的硬边界（实测断点）

| 代码 | 行数 | 区间 | `MAX(trade_date)` |
|---|---|---|---|
| `600519` | 500 | 2022-04-27 ~ 2024-08-16 | **2024-08-16** |
| `000001` | 500 | 2022-07-04 ~ 2024-08-16 | **2024-08-16** |
| 合计 | 1,000 | 唯一日期 540 个 | **2024-08-16** |

⇒ **禁止**把这 1,000 行当"最新北向持股"；上游该报表 `RPT_MUTUAL_HOLDSTOCKNDATE_STA`
**2025+ 一律 `9201 空`**（`MODERN_REPORT.md:350/660`）。本批**只提供取数层，未落库**。

### 3.7 `is_real_dept` 的实测构成（151 行伪行，全部原样保留）

| `dept_code` | `dept_name` | 行数 |
|---|---|---|
| `0` | 机构专用 | **141** |
| `10000128629` | 中小投资者 / 其他自然人 / 自然人 | 2 / 2 / 2 |
| `99999` | 机构 / 沪股通 | 2 / 2 |

★另有 **`is_real_dept=1` 但并非营业部**的聚合行（有真实席位代码，本列**故意**保留为 1，
由 stats 单独列出供消费方再筛）：`10634757 深股通专用` 39 行、`10004865 国泰海通…总部` 36 行、
`10088113 中国国际金融…上海分公司` 22 行、`10434470 沪股通专用` 22 行、`10135341 中信证券…上海分公司` 21 行。

---

## 4. 口径与陷阱（逐条，读之前先读这一节）

### 4.1 `lhb_org`：PK 必须含 `explanation`，否则静默丢 8 行
实测 `(trade_date, code)` dup = **8**（同一票同日**多条上榜原因**，如 `000504` 南华生物
「日振幅值达15%的前5只证券」与「日涨幅偏离值达7%的前5只证券」两行）。
本表 PK = `(trade_date, code, explanation)`（dup=0）。**按前两列落库 = 40 → 32 行。**

### 4.2 `lhb_org`：`BUY_TIMES/SELL_TIMES` ≠ `BUY_COUNT/SELL_COUNT`，不可互换
见 §3.4。**全套原始列都落，不合并、不改名、不互相填充**。
（简报举的 `002463.SZ SELL_TIMES=3 / SELL_COUNT=0` **不在**本次 40 行样本里 —— 样本只有
2026-09-30 一天 / 32 只票；该例只能引其出处，勿声称在本表复现。）

### 4.3 ★★`lhb_dept`：**上游没有文档化的自然键**（本批最危险的一个坑）
实测重键计数（逐项复现）：

| 候选键 | 分组后行数 | 丢行 |
|---|---|---|
| `(trade_date, code, dept_code, side)` | 642 | **196** |
| 再加 `dept_name` | 648 | 190 |
| 再加 `trade_id` | 758 | **80** |
| 再加 `explanation` + `change_type` | 758 | **80** |

看重复行样例（`000002`/`000504` 机构专用）：**同 `trade_id` / 同 `code` / 同 `dept_name` /
同 `explanation`，只有 `buy`/`sell` 金额不同**
（如 `000002` buy 94,843,250.41 与 83,927,206.72 两行）⇒ **既不能按 `(trade_id, dept)` 去重**（会丢 80~196 行），
**也不能把两行求和**（语义未知，求和就是自创口径）。
⇒ 本仓落库用 **`row_key = sha1("|".join(除 source 外全部业务列))`**（实测 838 行 → 838 个唯一值，dup = **0**）。
为什么这么定：指纹**只依赖上游给的字节**，不引入任何"我认为什么是键"的假设；
哪天上游补出真键，指纹退化为"内容不变即幂等"仍然成立。

### 4.4 ★伪营业部行：**长度判据两次都被实测证伪**，最终按代码/名称枚举
`dept_code` 长度分布实测 = **1:141 / 5:4 / 8:573 / 11:120**（合计 838）：

* 简报写的「**6 位**数字营业部码」→ 实测 **0 / 838 行**是 6 位 ⇒ 照抄会把**全表**标成伪行；
* 本文件第一版改用的「**8 位**纯数字」→ **也错**：**11 位里有 114 行是真营业部**
  （28 个不同代码，如 `10000399618 高盛(中国)证券…营业部`、`10000125644 平安证券…营业部`）；
* **最终判据**（本批采用）：`dept_code ∈ {'0','99999','10000128629'}` **或** `dept_name` 命中类别名
  （`机构专用|机构|沪股通|深股通|自然人|中小投资者|其他自然人`）→ `is_real_dept=0`，其余 → 1。
  实测 **0 → 151 行（18.02%）** / **1 → 687 行**。
* ★**伪行原样保留、只标记**（删了就没法审计），`is_real_dept=1` 里的通道/总部聚合行也在 stats 里单列。

### 4.5 `lhb_dept_rank`：**没有日期列**，它是"窗口统计"不是"某天快照"
过滤键是 `statistics_cycle`（`01` 近一月 / `02` 近三月 / `03` 近六月 / `04` 近一年；
`MODERN_REPORT.md:669` 实证该报表 `TRADE_DATE` 列不存在、报 `9501`）。
本次 store 只取到 **`01`**（737 行）⇒ PK = `(statistics_cycle, dept_code)`（实测 dup=0）。
**不要**把它当"2026-09-30 的营业部排行"用 —— 它是滚动窗口的统计量。

### 4.6 ★★`hsgt_flow`：禁止 `fillna(0)`，且**金额列单位不是"元"**（两个坑）

**坑 A（NULL ≠ 0）**：北向（001/003/005）的 `net_deal_amt` 自 **2024-08-19** 官方停披露 ⇒ 上游 NULL。
本次实测 6 行里北向 3 行全 NULL、南向 3 行有真值。落库**保留 NULL + 上游 `net_disclosed`**；
写入器**主动断言**「`net_disclosed=0` 的行金额必须为 NULL」（实测非 NULL **0 行**，断言通过），
一旦某个环节偷填 0，脚本**判失败**而不是静默通过。消费前必须 `WHERE net_disclosed=1`。
★`fund_inflow` / `quota_balance` 六类**全为 NULL**（也停披露），原样落 NULL、不回填、
不拿 `quota_balance_text`（`额度充足`）反推数值。

**坑 B（单位，store manifest 写错了）**：manifest 写 `unit: 元`，但实测这些值是**上游原始值、
量级＝百万元**（×1e6 才是元）。两条独立证据：
1. **同报告同字段的对照**：adata 打的是**同一个** `RPT_MUTUAL_DEAL_HISTORY`，源码
   `adata/sentiment/north_flow.py:109-117` 用 `math.ceil(x * 1000000)` 得到**元**；
   其 2024-08-16 的 `001` 买入 = **22,080,140,000 元（220.8 亿元，量级合理）**，
   而本 store 同类字段是 1e4~1e5 量级（`001` 的 `deal_amt = 101,257.88`）⇒ **正好差 1e6**。
2. **内部自洽（6 类全部）**：`deal_amt × 1e6 / deal_num` = **18,951 ~ 42,208 元/笔**
   （沪股通/港股通单笔均额合理）；若把 store 值当"元"，则是 **0.019 元/笔**，**荒谬**。

⇒ 本脚本**原样落库、不乘系数**（自创换算比填错更危险），只在打印与本文档里钉死这个陷阱。
**消费方使用金额列前，必须先与 `north_flow_daily` 的已知元值对齐量级。**
（建议 Lead 在适配器/metadata 侧就地更正 `unit` 说明 —— 本仓改不了那份文件。）

### 4.7 `mutual_type` 是主键的一半，不可省
`(trade_date, mutual_type)` 实测 dup=0；只用 `trade_date` 会把 6 类塌成 1 类（静默丢 5/6）。
类型：`001` 北向·沪股通 / `003` 北向·深股通 / `005` 北向·合计 / `002` 南向·港股通(沪) /
`004` 南向·港股通(深) / `006` 南向·合计。

### 4.8 `insti_hold`：四条列级陷阱（以**文件**为准，不以简报的列名为准）

1. **PK = `(report_date, org_type, code)`**（实测 dup=0）。★只按 `code` 会重复
   （同一票在不同 `org_type` 各一行）；本样本只有一类机构，所以"看起来" `code` 也唯一 ——
   **样本巧合，口径仍必须写对**。
2. **上游列名是 `hould_num`（拼写错误），不是 `hold_num`**（实测 parquet 列为 `hould_num`，
   含义＝**持有家数**）。本表**原样保留 `hould_num`、不加别名** —— 改名会让"上游到底给了什么"再也查不出来。
3. **`holdcha` 是中文状态串**（实测 `减仓`/`增仓`/`不变`/`新进`），**不是数值**；
   数值变化量在 `holdcha_num`（股）/ `holdcha_value`（元）/ `holdcha_ratio`（百分数，本次 615 行里空 179 行）。
4. **`total_shares` / `free_shares` / `free_market_cap` 跨行语义不自洽**（上游如此，实测同一
   `org_type` 下这些列与 `hold_value` 不成比例）⇒ **原样落列，不改名为"持股总数/流通股本"**，
   消费方自己判。
5. **`report_date` 上游带时间分量**（实测 `2026-06-30 00:00:00`）⇒ 落库前**截断到 `YYYY-MM-DD`**
   （浅口径归一：只切字符串，不改语义）。
6. **`org_type` 的口径在本批作业期间被改过一次（跨版本 join 的坑）**：
   归档的 5,926 行版本里 `org_type` 是**上游原始 2 字符**（`01` 基金 5,311 行 + `03` 社保 615 行）；
   当前 store 版本已**归一为文档口径的 `1..6`**（现值 `org_type='3'`），并把原始值留在新列
   **`org_type_raw='03'`**。⇒ 用 `org_type` 做跨版本/跨源 join 前，先确认对方是 `'3'` 还是 `'03'`。
7. **写入语义 = 按报告期覆盖**（不是纯 append）：上游一次只给"某些 `org_type`"
   （本次只有 `03` 社保）⇒ 若只 append，上一轮灌进去的基金行会**永久残留**，
   表里就出现"上游已经不再提供"的数据。按报告期覆盖**既幂等又忠实反映当前 store 内容**。

### 4.9 机构持仓是**互补**，不是"填补空白"
见 §1 末尾。`finance_ext.db::holder_num` = **197,017 行 / 46 列 / endDate 2017-06-30 ~ 2026-09-06**
（本次实测复核）。两边**可交叉校验**：`holder_num.institution_count / fund_institution_count /
social_security_count …`（按股票、时间序列）↔ `insti_hold.hould_num`（按 `org_type` × 报告期横截面）。

### 4.10 单位（除 §4.6 的金额外，一律"上游无字段说明、按语义落列、未逐条反算"）
金额＝元（`lhb_*` / `insti_hold`）；比例/涨幅＝百分数；股数＝股；
`lhb_org.freecap` 疑为亿元（未复核 —— 上游无说明）；`lhb_org.d1~d10_close_adjchrate`
在本次样本里**全为 NULL**（实测 40/40 空，因为该批是"上榜当日"，未来涨跌幅还没发生）。

### 4.11 `lhb_dept` 的 `dept_code` 与 `dept_code_old` 不是同一编号体系
实测 `dept_code`（1/5/8/11 位）与 `dept_code_old` 并存；跨表 join（如 `lhb_dept_rank`）
一律用 `dept_code`，**不要**用它反推券商名称。

---

## 5. 就地更正的旧边界（本次实测与旧账不一致的地方）

| # | 旧账写法 | 实测 | 处置 |
|---|---|---|---|
| 1 | `insti_hold` **5,926 行 / 25 列**（type1 基金 + type3 社保） | store **现值 615 行 / 26 列**，只有 `org_type='3'`（社保）；归档版本（`store/_history/insti_hold/capitalfarmer_insti_hold.20261004_121023.parquet`，761,609 B）实测正是 **5,926 行 / 25 列 / `org_type={'01':5311,'03':615}` / dup=0** —— 即旧账描述的是**那一版**。列数 25→**26** 因上游新增 `org_type_raw`，且 `org_type` 归一为 `1..6` 口径 | **就地更正**：本仓落的是**当前 store 内容**（615 行）。★上游窗口一变大，重跑一次写入器即可，无需改代码 |
| 2 | `hsgt_flow` **42 行** | store 现值 **6 行（仅 2026-09-30）**；本批作业期间还出现过 42 行（12:06:27）与 384 行（12:10:24，2026-07-02~09-30）两个版本 | **就地更正**：本仓落的是当前 6 行。若要北向对账/更长序列，需 Lead 侧把窗口前移 |
| 3 | `insti_hold` 列 `hold_num` / `holdcha_num` 等 | 实际列名是 **`hould_num`**（上游拼写错误）；`holdcha` 是**中文串**不是数值 | **就地更正**：按文件原样落列，并在 §4.8 写明 |
| 4 | store manifest（`store/_manifest.json`）对 `hsgt_flow` 写 `unit: 元/百分数` | 实测金额列＝**上游原始值、量级百万元**（§4.6 两条证据） | **就地更正**（本仓侧）：写入器与本文档钉死；★适配器/manifest 侧的 `unit` 说明**需 Lead 就地更正**（本仓无权改那份文件） |
| 5 | 简报：「伪营业部按 **6 位数字**营业部码判定」 | 实测 **0/838 行**是 6 位；我第一版改用的「8 位」也错（11 位里 114 行是真营业部） | **就地更正**：改用代码/名称实测枚举（§4.4） |
| 6 | 简报举例「002463.SZ SELL_TIMES=3 而 SELL_COUNT=0」 | 不恒等**成立**，但该票**不在**本次 40 行样本里（样本 = 2026-09-30 / 32 只） | **就地更正**：只引出处，不声称在本表复现 |
| 7 | 「口径声明」若写成「DSHQuant 没有机构持仓 / 填补空白」 | `finance_ext.db::holder_num` **197,017 行 / 46 列 / 2017-06-30~2026-09-06** 早已存在 | **就地更正**：一律写 **互补/可交叉校验**（§1、§4.9） |

---

## 6. 复算命令（可照抄）

```powershell
$py = "D:\DEEPSEEK\DSHQuant\.venv\Scripts\python.exe"
$env:PYTHONIOENCODING="utf-8"; $env:PYTHONUTF8="1"
cd D:\DEEPSEEK\DSHQuant

# ① 先让「数据源软件」把 store 拉回来（在 D:\DEEPSEEK\数据源软件 下执行）
#    数据源软件.cmd fetch lhb_seat      --date 2026-09-30
#    数据源软件.cmd fetch insti_hold    --date 2026-06-30
#    数据源软件.cmd fetch hsgt_flow     --date 2026-09-30
#    数据源软件.cmd fetch northbound_stock

# ② store 只读体检（★必看 MAX(日期) 断点）
& $py -X utf8 data\capitalfarmer_source.py --probe

# ③ 落库（无参＝增量幂等；重复跑行数不变）
& $py -X utf8 data\fetch_lhb_seat.py
& $py -X utf8 data\fetch_lhb_seat.py --stats
& $py -X utf8 data\fetch_lhb_seat.py          # ★第二次：必须幂等
& $py -X utf8 data\fetch_lhb_seat.py --stats
& $py -X utf8 data\fetch_insti_hold.py        # 落库（按报告期覆盖）
& $py -X utf8 data\fetch_insti_hold.py --stats
& $py -X utf8 data\fetch_hsgt_flow.py         # 落库（含披露口径断言）
& $py -X utf8 data\fetch_hsgt_flow.py --stats # ★含北向对账

# ④ 语法检查
& $py -X utf8 -m py_compile data\capitalfarmer_source.py data\fetch_lhb_seat.py `
    data\fetch_insti_hold.py data\fetch_hsgt_flow.py

# ⑤ 库内自查（不依赖任何脚本）
& $py -X utf8 -c "import sqlite3;c=sqlite3.connect(r'data/cache/lhb_full.db');print([ (n,c.execute('SELECT COUNT(*) FROM \"%s\"'%n).fetchone()[0]) for (n,) in c.execute(\"SELECT name FROM sqlite_master WHERE type='table'\")])"
```

**预期输出要点**（★**2026-10-04 扩窗后复测值**；照抄应看到同样的数字 —— 首落时的旧值见 §3 的提示）：

```
[probe]  lhb_org 848/26（2026-09-01~09-30）· lhb_dept 838/22 · lhb_dept_rank 737/20（无日期列）
         insti_hold 9148/26（2026-06-30 × 6 类机构）· hsgt_flow 15521/21（2014-11-17~2026-09-30）
         northbound_hold 30447/20（20 只；MAX=2024-08-16）
[lhb]    lhb_org_daily=848 ｜ lhb_dept_daily=838 ｜ lhb_dept_rank=737（第二次重跑完全相同 = 幂等）
[lhb]    伪营业部：is_real_dept=1 → 687（81.98%）｜ =0 → 151（18.02%）
[insti]  insti_hold=9148 行 ｜ PK(report_date,org_type,code) 重复 0 ｜ 按报告期覆盖写入
[hsgt]   hsgt_flow_daily=15521 ｜ net_disclosed={0:1500, 1:14021} ｜ 北向 net_deal_amt 非 NULL = 0（断言通过）
[对账]   可比日期 = 1771 条 ｜ ×1e6 换算后一致 1771 / 不一致 0 ｜ 最大 |差| = 1.000010 元
[编译]   py_compile exit 0
```

（`northbound_hold` 只进 `store/`、**未落库**（上游该口径止于 2024-08-16）：`data/capitalfarmer_source.py --probe`
会把 `MAX(trade_date)` 打出来，就是为了让这个断点一眼可见。）

---

## 7. 回滚（本机**没有 git**，只能文件级）

| 落点 | 本批动作 | 回滚方式 | 安全性依据（实测） |
|---|---|---|---|
| `data/cache/lhb_full.db` | **只新增 3 张表** | `DROP TABLE lhb_org_daily; DROP TABLE lhb_dept_daily; DROP TABLE lhb_dept_rank;`（或直接删 3 行 `/data` 页登记） | 既有 `lhb_detail` **写入前后都是 230,249 行 / 14 列**，未被触碰 |
| `data/cache/insti_hold.db` | **新库（整库新建）** | 直接删文件 `data/cache/insti_hold.db` | 本批之前**该文件不存在**（实测 `Test-Path = False`） |
| `data/cache/north_flow.db` | **只新增 1 张表** | `DROP TABLE hsgt_flow_daily;` | 既有 `north_flow_daily` **写入前后都是 2,270 行 / 13 列**，`disclosed={0:499,1:1771}` 未变 |
| 代码 | 4 个新文件 | 直接删 `data/capitalfarmer_source.py`、`data/fetch_lhb_seat.py`、`data/fetch_insti_hold.py`、`data/fetch_hsgt_flow.py` | 无任何既有脚本 import 它们（本批未改任何既有 `.py`） |
| 文档 | `docs/数据源补全_capitalfarmer_20261004.md`（新）、`docs/改造完成记录_20261004.md`（+1 行）、`AGENTS.md`（+1 条） | 删新文档 / 删那一行 / 删那一条 | 三处都是**纯追加**，未改既有条目 |
| 「数据源软件」侧 | 本批**未动**（适配器/配置由 Lead 负责） | 由 Lead 侧回滚 | — |

★**建议的安全动作（若要更保守）**：在首次落库前先复制
`data\cache\lhb_full.db` 与 `data\cache\north_flow.db`（各 ~66 MB / ~0.4 MB）留一份 `.bak-20261004-capitalfarmer`。
本批**未做**该备份 —— 因为三张表都是**纯新增**，且既有表行数已逐项复核未变（上表最后一列）；
代价是"回滚只能靠 DROP TABLE，不能靠还原文件"。

---

## 8. 本次未落库的能力（**别当成已解决**）

1. **北向个股持股明细**（`RPT_MUTUAL_HOLDSTOCKNDATE_STA`）—— 取数层 `northbound_hold()` **已通**，
   **但没有写入器**（本批 6 个 store 文件里唯一没落库的一个）。
   ★且它的**硬边界**是上游 **止于 2024-08-16**（2025+ `9201 空`），落库也改变不了这个事实。
2. **南向个股持股排行**（`RPT_MUTUAL_STOCK_HOLDRANKS`，实测 `count = 663` / `pages = 2`，
   且 **仅南向**、北向用 `filter=(MUTUAL_TYPE="001")` 仍 `9201 空`）—— 探明可用，本批**未取未落**
   （出处 `MODERN_REPORT.md:369-372, 595`）。
3. **板块北向持股排行**（`RPT_MUTUAL_BOARD_HOLDRANK_WEB`）—— 实测该参数组合 **0 行**
   （`9201 返回数据为空`，`MODERN_REPORT.md:352`）⇒ 本次**没有可用数据**，不是漏做。
4. **周线 / 月线 / 15·30·60 分钟**（老库 `quota(quota_type="m5k"/"m15k"/"m30k")` 与周月线）——
   老端点在 `pdfm.eastmoney.com`，实测 **302 → 东财首页 HTML**（PROBE_REPORT 逐条），
   ⇒ **通道已死**；本仓这些数据另有来源（`bars.db` / `minute.db`），本批**不重复造**。
5. **十大股东逐名**（老库的股东名册类能力）—— 本批**未接**；本仓现有的是
   `holders.db::free_holders`（十大**流通**股东，**不是逐名十大股东**），两者不是一回事。
6. **每日活跃营业部**（`RPT_OPERATEDEPT_ACTIVE`，`MODERN_REPORT.md:130` 判为可用且是真正的
   "营业部活跃度"）—— 本次 **store 未产出该文件**，故**未落库**。
7. **机构持仓的其余 5 类机构**（`org_type` 2 QFII / 4 券商 / 5 保险 / 6 信托）——
   store 本次只给了 `03` 社保；本表结构支持任意 `org_type`，但**当前库内只有社保 615 行**。
8. **全量历史**（`hsgt_flow` 全量 15,521 行 / 2014-11-17 起；`lhb_org` 上游最早 2006-07-03）——
   本次只落了各一个横截面/单日。**可回补**（该端点支持任意日期区间，`MODERN_REPORT.md:658-659`），
   但需 Lead 侧扩大取数窗口；本批**未做**。

---

*维护：数据源整合 · 2026-10-04 ｜ 配套：`D:\DEEPSEEK\数据源软件\datasource\adapters\capitalfarmer.py`
+ `config/sources.yaml`（域 `lhb_seat` / `insti_hold` / `hsgt_flow` / `northbound_stock` 链位）
+ 证据 `D:\DEEPSEEK\_ext_repos\capitalfarmer_probe\PROBE_REPORT.md`、
`D:\DEEPSEEK\_ext_repos\capitalfarmer_probe2\MODERN_REPORT.md`*
