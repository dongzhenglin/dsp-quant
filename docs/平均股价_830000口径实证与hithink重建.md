# A股平均股价（830000）：口径实证 + hithink-finance 重建
> ★**2026-11-28 起本口径已不是全A 主口径**：业主指令改用**通达信 880003**（`avg_price.db::tdx_avg_price`，见 [通达信880003平均股价接入_20261128.md](通达信880003平均股价接入_20261128.md)）。本文档保留为 **830000 兼容通道 / 历史实证**。

> 2026-09-30 新增。落地脚本 [`data/fetch_hithink_avg_price.py`](../data/fetch_hithink_avg_price.py)
> ｜姊妹文档 [`docs/平均股价（同花顺830000）.md`](平均股价（同花顺830000）.md)（客户端原始点位通道）
> ｜关联脚本 `data/ingest_ths_avg_price.py`、`data/build_avg_price.py`、`data/verify_ths_avg_price.py`

## 0. 一句话结论

1. **同花顺金融数据服务（hithink-finance / fuyao）不提供 830000** —— 逐项实测排除，见 §1。
   想要 830000 的**原始点位**，只能让同花顺 PC 客户端把历史落成本地文件（§2）。
2. **但 830000 的口径已被实证并可用官方数据重建**：830000 = **全部 A 股收盘价的等权算术平均**，
   同日（2026-09-30）实证偏差 **+0.12%**（重建 27.5317 vs 客户端 27.498），见 §3。
3. 因此本次交付：hithink-finance 全市场日K dump（未复权，10 年）+ 由其重建的
   **2016-09-30 ~ 2026-09-30、2428 个交易日**的「A股平均股价（等权口径）」序列，已入库（§4）。
4. ⚠️ **口径提醒**：本库原先展示的「全A 流通市值加权」= **13.1483**（2026-09-30），与 830000
   相差 **−52%**，**不是同一个指标**；把两者混用会得出完全不同的结论。

## 1. 为什么 hithink-finance 拿不到 830000（2026-09-30 实测，可复现）

| 探测项 | 结果 |
|---|---|
| `tickers_search("830000" / "平均股价" / "A股平均股价")`（remote） | 0 命中 |
| 标的全集 `tickers_list(asset_type="a-share-index", fetch_all=True)` | **1431 个指数**，无 830000 / 无「平均股价」 |
| 标的全集 `asset_type="a-share"`（5578 只） | 无含「平均」者 |
| 4 个同花顺指数目录 `catalog/ths-index-list?tag=cn_concept/region/tszs/industry` | 848 条，**0 命中** |
| `index_prices_snapshot`：`830000.URSI` / `.TI` / `.SH` / `.SZ` / `.BJ` / 裸码 | 全部 `code=1002 Unknown thscode`（对照 `883900.TI`、`000300.SH` 正常） |
| 远端契约全文 `https://fuyao.aicubes.cn/llms-full.txt`（301 KB） | **0 次**出现「830000」「平均股价」 |

→ 830000 是**同花顺客户端内部统计指数**（市场 `URS`/`URSI`，`StockType=URSI`），官方数据服务不发布。
（客户端侧 ID 实证：`system\同花顺方案\StockLink.ini [Stock_URSI_T_K] 830000=255:BF4F`；
`BlockUpdate\block_BF4D.ini BF4F=A股平均股价`；`realtime\market.txt [Market_URS] PathName=index\`。）

## 2. 客户端通道（原始点位）现状：已定位，但需人工/GUI

本次已把客户端路线走到「只差点一下鼠标」：

- 菜单路径（本机同花顺 9.60.71 实测抓取的真实 HMENU）：
  **工具 → 数据下载及管理 → 数据下载（id 30635）／ 数据导出（id 30708）**
- 「数据下载中心」对话框控件树已抓到：标签页 + 列表 + **补全数据面板**
  （`补全数据--补充半年的日线数据以及一年的财务数据`、时间选择「近 3 个月之内」、`下载` / `断开` / `主站测速` / `退出`）。
- 目标落地路径：`C:\同花顺软件\同花顺\同花顺\history\index\day\830000.day`
  （830000 已在客户端自选：`阿诺酷林\SelfStockInfo.json` 首条 `{"C":"830000","M":"URSI","P":"27.498000","T":"20260930"}`）。
- 障碍：该客户端的菜单栏是**自绘**的（`GetMenuItemRect` 返回失败、`WM_COMMAND` 派发无效），
  只能真实鼠标点击；而本机桌面当时正被其它会话/人工占用（客户端 20 分钟内被反复开关），
  自动化点击不可靠。**结论：这一步交给人工点一次最稳**（见姊妹文档 §3「方式 A」）。
- 落地后无需改代码：`data/ingest_ths_avg_price.py` 会把它写进 `ths_avg_price` 表（原始点位），
  与本文件的**重建序列表**（`ths_avg_price_rebuild`）互不覆盖。

## 3. 口径实证：830000 = 全部 A 股收盘价等权算术平均

三个独立来源在**同一天（2026-09-30）**的对照：

| 来源 | 口径 | 值 | 与 830000 之差 |
|---|---|---|---|
| 同花顺 PC 客户端（自选缓存） | **830000 原始点位** | **27.4980** | — |
| hithink-finance 全市场日K dump | 等权算术平均（5560 只，含北交所） | **27.5317** | **+0.0337（+0.12%）** |
| 本机 `bars.db` 不复权收盘（剔除指数行，5553 只） | 等权算术平均 | 27.4144 | −0.0836（−0.30%） |
| 本机 `avg_price.db`（原展示口径） | **流通市值加权** | 13.1483 | **−13.35（−52%）** |
| 本机 `avg_price.db`（对照口径） | 总股本加权 | 13.9792 | −13.52（−49%） |

- 剩余 0.12% 可解释为成分口径/价格源的细微差异（THS 自己的收盘价与成分快照 vs dump 的 5560 只）。
- 横向佐证：dump 逐日等权平均在 2018 年末 **11.77**（熊市底）、2021 年末 **29.14**（高位），
  与「平均股价指数」的市场直觉一致；而市值加权同期只有个位数~十几元。
- **重要**：`data/build_avg_price.py` 的展示口径（流通市值加权）在设计上对齐的是「加权平均价」，
  与 830000 无关。若页面要展示 830000 口径，**必须换序列**，不能沿用 `avg_price_daily`。

## 4. 交付产物（已落 DSHQuant）

```
data/cache/hithink/market-daily-k-20260930.parquet     181.3 MB  全 A 股 10 年未复权日K（10,319,089 行）
data/cache/hithink/market-daily-k-10d-20260930.parquet   1.1 MB  最近 10 交易日增量（当日补齐用）
data/cache/ths_avg_price_rebuild.csv                    0.36 MB  重建序列（date,avg_price,n_stocks,median,avg_shsz,avg_bj,src,built_at）
data/cache/avg_price.db
    ths_avg_price_rebuild(date, avg_price, n_stocks, median, avg_shsz, avg_bj, src, built_at)   -- 2428 行
    ths_avg_price_rebuild_meta(k, v)                                                            -- 口径/来源/校验锚点/区间
```

- 区间：**2016-09-30 ~ 2026-09-30，2428 个交易日**；纳入股票数 2629（2016 年末）→ **5560**（最新）。
- 单位：元/股；**未复权**原始收盘价（等权平均，不受复权影响）。
- 覆盖：沪深京全部 A 股（`thscode` 后缀 .SH/.SZ/.BJ）。
- 校验锚点已写进 `ths_avg_price_rebuild_meta`（`anchor_value=27.498`、`anchor_rebuild=27.5317`、`anchor_diff_pct=0.123`）。

### 用法

```bash
# 重建 + 入库（dump 24h 内复用本地文件；--refresh 强制重下；约 12 秒完成计算）
python data/fetch_hithink_avg_price.py
python data/fetch_hithink_avg_price.py --with-10d     # 额外拉最近 10 交易日增量
python data/fetch_hithink_avg_price.py --status       # 只看库内现状（同时报 ths_avg_price 行数）
python data/fetch_hithink_avg_price.py --dry-run      # 只算不落库
```

读侧直接 import（返回 `[{"d","v","n","median","src"}]`，形状对齐 `build_avg_price.load_ths_series`）：

```python
import sys; sys.path.insert(0, r"D:\DEEPSEEK\DSHQuant")
from data.fetch_hithink_avg_price import load_rebuild_series
series = load_rebuild_series()          # 库/表缺失 → []（调用方自行降级，不崩）
```

### 可选配置（`config/params.yaml`，整段可省略、缺失不崩溃）

```yaml
hithink_avg_price:
  enabled: true
  dump_dir: data/cache/hithink        # dump 落盘目录
  series_csv: data/cache/ths_avg_price_rebuild.csv
  db: data/cache/avg_price.db         # 表 ths_avg_price_rebuild / _meta
  keep_parquet: true                  # false → 算完删 dump（省 181 MB）
```

## 5. 接线建议（**本次未改**这些文件，避免与并行会话的写入冲突）

要在大盘页 `/market` 展示 830000 口径，改动很小、且**不要**动 `avg_price_daily`：

1. `data/build_avg_price.py`：新增一个 `load_rebuild_series()` 分支（或直接调上面的读侧函数），
   把等权序列作为**第三条序列**（`v_equal`）下发；或在确认要用它作展示口径后，
   让它顶替 `series[].v`（此时 `metric` 应显示「A股平均股价（等权口径·830000 重建）」，
   并把 `formula` 写成「Σ收盘价 ÷ 股票数」）。
2. `deck/live_api.py`：`/api/live/avg_price` 增加 `ths_rebuild` 段（`rows/range/anchor/diff`），
   与现有 `ths`（客户端原始点位）并列，二者都缺时回退现状。
3. `ui_v2/pages/market.html`：口径下拉/说明区加一行「等权口径（830000 重建）」；数字随接口渲染（不硬编码）。

> 边界：本序列是**按 830000 口径重建**，不是同花顺客户端 830000 的原始点位（实测差 +0.12%）。
> 两者都到位时，页面应能同时区分「原始点位（`ths_avg_price`）」「等权重建（`ths_avg_price_rebuild`）」
> 「本地流通市值加权（`avg_price_daily`）」三条线。

## 6. 复现与验证

```bash
# 口径对照（§3 的表）
python -c "import sys;sys.path.insert(0,r'D:\DEEPSEEK\DSHQuant')"
python data/fetch_hithink_avg_price.py --status
```

- dump 来源端点：`GET /api/dump/market-dumps/daily-k/download-url`（预签名 S3，URL 只走内存、不落盘；
  见 `vendor/hithink-finance/skills/hithink-finance/references/api/market-dumps.md`）。
- 时间字段陷阱：dump 的 `date_ms` 是 **Asia/Shanghai 零点**的 epoch 毫秒，直接按 UTC 取日期会**整体差一天**；
  脚本用 `date_ms + 8h` 处理（已验证与 `tz_convert('Asia/Shanghai')` 完全一致）。
- 数据边界（见根 `AGENTS.md`）：行情数据来自第三方（同花顺金融数据服务），**禁止再分发**；
  仓库只放获取脚本 + 合成演示数据。

## 7. 免责声明

本文档只描述数据口径与获取方法，不构成投资建议；指数/序列数值仅供研究使用。
