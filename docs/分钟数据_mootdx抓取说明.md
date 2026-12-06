# mootdx（通达信）分钟数据抓取说明

> 环境：`mootdx 0.11.7` + `tdxpy 0.2.7`（已装在 `DSHQuant\.venv`）
> 脚本：`data/fetch_minute_mootdx.py`　产物：`data/minute/download/{1m,5m}_price_zip/`
> 实测时间：2026-09-13　服务器：`218.6.170.47:7709`（46ms）

## 一、mootdx 能用/不能用（实测，非文档）

### ✅ 可用

| 接口 | 实测 |
|---|---|
| `Quotes.stocks(market)` 股票列表 | 沪 27920 只，含 code/name/pre_close |
| **`Quotes.minutes(symbol, date)` 历史分时** | **240 点/日**，**2020-01-02 起各年抽查均 240 行**；沪深个股+指数可查 |
| `Quotes.transactions(symbol, date, …)` 历史分笔 | 逐笔成交，同期可查 |
| `Quotes.finance(symbol)` 财务快照 | 37 字段 |
| `Quotes.xdxr(symbol)` 除权除息 | 全历史 |
| `Quotes.F10C/F10` 公司资料 | 真实文本 |
| `Affair.files()` 财务数据包 | 147 个季度包（1988Q4~2026Q3）；`fetch/parse` 可下载（本机通道偶发卡顿） |
| `Reader.factory(tdxdir=…)` 离线读取 | 可用，但需本地 `vipdoc` 有数据（本机为空） |

### ❌ 不可用

| 接口 | 实测 |
|---|---|
| **`bars()/k()/ohlc()/index()` K线** | 所有可达主站一律 `TdxFunctionCallError: calling function error`；freq 0~11（1m/5m/15m/30m/60m/日/周/月/季/年）**全部拿不到** |
| `quotes()` 实时行情 | 空 |
| `transaction()` 当日分笔 | 空 |
| 扩展行情（期货/期权） | 文档标注已失效；7720 端口拒连 |
| 北交所 920xxx | `NotImplementedError` |

> K线失败是**服务端返回的错误**，13 个可达主站结果一致。可能是 `tdxpy 0.2.7` 协议版本偏旧，
> 但本机 shell 无外网、无法升级验证——此处未下定论。

## 二、分时数据的语义（重要）

`minutes()` 返回 240 点 = **09:31..11:30(120) + 13:01..15:00(120)**，
每点只有 **该分钟末价格 + 该分钟成交量（单位：手）**。

- **没有分钟内的 开/高/低**——它不是 K 线。
- 单位校验：`Σ积分时vol × 100 == 日成交量`（对 600036/000001/300059 等多组**精确相等**），
  说明 vol 单位是「手」，且 240 点正好覆盖全天。
- 收盘价校验：分时末值 == `bars.db` 日线 close（不复权口径）。例：600036 2026-09-11
  分时末值 41.35 = 日线 close 41.35；成交量 73,798,300 ≈ 73,798,295。
- 分时的 max/min **不等于**日线 high/low（09:30 集合竞价的极值不在分时序列里），属预期。

## 三、脚本用法

```bash
# 单只/少量，指定区间
python data/fetch_minute_mootdx.py --symbols "600036,000001,300059" --start 2026-09-08 --end 2026-09-11

# 指定股票池 + 并行 + 顺带写库
python data/fetch_minute_mootdx.py --universe stock --start 2026-01-01 --end 2026-09-11 \
    --freq 1m --workers 4 --db

# 由 1m 聚合出 5m
python data/fetch_minute_mootdx.py --symbols "600036" --start 2026-09-08 --end 2026-09-11 --freq 5m

# 测速
python data/fetch_minute_mootdx.py --list-server
```

参数要点：

| 参数 | 说明 |
|---|---|
| `--symbols` | 逗号/空格分隔 6 位代码（**PowerShell 里必须加引号**，否则 `000001` 会被逗号运算变成 `1`） |
| `--universe` | `stock`(默认,沪深A股) / `index` / `all` |
| `--freq` | `1m`(默认) / `5m`(由 1m 聚合) |
| `--ohlc` | `prev`(默认) 用上一分钟价近似本分钟开盘；`flat` 开高低收全等于分时价 |
| `--workers` | 并行线程数（每线程一个连接；实测 4 线程约 79 req/s） |
| `--db` | 同时写入 `data/cache/minute.db` 的 `minute_1m`/`minute_5m` |
| `--symbols-file` | 代码文件（换行/逗号/空格分隔），适合几百只的股票池 |
| `--agg-5m` | **不发请求**，把已落盘 1m 本地聚合成 5m（只处理 `source=mootdx*` 的行） |
| `--limit-symbols/--sleep/--out` | 取样、限速、改输出目录 |

**断点续跑**：按日写入前会读该日已有 parquet，已在其中的标的自动跳过。
**健壮性**：连接失败自动换主站重试；每天先用 1 个请求探路，非交易日直接跳过；
单日异常只跳过该日不中断整体。

### 沪深300 成分股从哪来（无需外网）

通达信服务器直接提供板块文件，脚本外一行代码即可取到**当前真实成分**：

```python
from tdxpy.hq import TdxHq_API
from tdxpy.reader.block_reader import BlockReader, BlockReader_TYPE_GROUP
api = TdxHq_API(heartbeat=False, auto_retry=False, raise_exception=False)
api.connect("218.6.170.47", 7709, time_out=10)
size = api.get_block_info_meta("block_zs.dat")["size"]
buf = bytearray()
for off in range(0, size, 0x7530):
    buf.extend(api.get_block_info("block_zs.dat", off, size))
    if len(buf) >= size: break
groups = BlockReader.get_data(buf, BlockReader_TYPE_GROUP)   # 117 个板块
hs300 = [c for c in next(g for g in groups if g["blockname"] == "沪深300")["code_list"].split(",") if c]
# → 300 只（189 沪 + 111 深），已存 data/hs300_codes.txt
```

> ⚠️ 这是 TDX 的**当前**成分快照，不含历史调仓；做长周期回测需另做成分时点处理。

## 四、OHLC 是怎么来的（务必看清）

分时没有开/高/低，脚本提供两种：

- `--ohlc prev`（默认）：
  `close=分时价`，`open=上一分钟分时价`，`high=max(open,close)`，`low=min(open,close)`
  → 近似 1 分钟 K，`source='mootdx_fenshi_prev'`。当日首点用自身价（可能与前收有跳空）。
- `--ohlc flat`：`open=high=low=close=分时价`，`source='mootdx_fenshi_flat'`（振幅恒为 0）。

5 分钟是**由 1 分钟按 5 点聚合**：`open=首点open, high=max, low=min, close=末点close, volume=求和`，
`source='mootdx_fenshi_prev_agg5m'`。已校验与 1m 一致（5m 首根 close==1m 第 5 根 close、volume 相等）。

> ⚠️ 若因子依赖真实分钟振幅/上下影，`prev` 只是近似；要真实 OHLC 只能
> 用 `transactions()` 逐笔重建，或换数据源。

## 五、规模与耗时（实测推算）

- 单次请求 ≈ **50ms**；并行 4 线程 ≈ **79 req/s**。
- 全市场 5223 只 × 243 日 × 6.7 年 ≈ **850 万次请求**：
  - 单线程 ≈ 5 天；4 线程 ≈ 1.2 天；8 线程更快但实测易卡。
  - 落盘 ≈ **20 亿行**（对应仓库文档所说的 ~170GB 量级）。
- 划算的做法：
  - 只取指数成分股 / 自选池（如 800 只 × 1 年 ≈ 2.5 小时单线程）；
  - 或只取需要的区间（如最近 1~2 年）；
  - 日线/5m 已由其它源覆盖时，1m 只补关键标的。

## 六、与 DSHQuant 的衔接

产物与 `data/minute_reader.py` 期望的布局完全一致，可直接：

```python
from data.minute_reader import read_day, read_stock
read_day('20200102', freq='1m')          # 全市场当日
read_stock('600519.SH', '20200102', '1m')
```

也可跑 `python data/ingest_minute.py --status` 查看 `minute.db` 入库情况。

## 七、已知坑

1. `PowerShell` 逗号运算符会把 `000001` 变成整数 `1` → **`--symbols` 一定要加引号**。
2. `000001` 在多源里语义不同：mootdx 按「深市 000001=平安银行」解析（已核对 close=11.74 与日线一致）。
3. `minutes()` 对北交所 920xxx 会抛 `NotImplementedError`（脚本已静默该日志并跳过）。
4. 本机到通达信服务器 **TCP 7709 通、HTTP/HTTPS 不通**，别用 pip 在线升级依赖。
