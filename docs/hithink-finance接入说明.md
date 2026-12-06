# 同花顺金融数据服务（hithink-finance）接入说明

> 接入日期：2026-09-30 ｜ 实测环境：Windows / Python 3.13.15 / venv `DSHQuant/.venv`
> 上游：<https://github.com/HiThink-Tech/Financial-API> ｜ 版本：commit `3bca7805a412`（2026-09-22）｜ 许可：MIT
> 定位：**补充现有数据源的缺口**——集合竞价、同花顺官方估值快照、特色数据（涨停/炸板/连板/异动/热榜/龙虎榜）、
> 指数与概念板块目录、**公募基金全套**、期货基差与仓单、公开期权，外加一个本地 DuckDB（marketdb）。
> 结论：**已装好、凭据已配、32 项能力体检全绿、22 项快照任务全绿、上游离线测试 274 条全过。**

---

## 一、装了什么、装在哪

| 项 | 位置 | 说明 |
|---|---|---|
| 上游源码副本 | `vendor/hithink-finance/` | 原始快照（642 文件）+ `VENDORED.txt` 记录 commit，便于日后比对升级 |
| Python 包 | `.venv` 里的 `marketdb 0.1.0` | `pip install --no-deps -e vendor/hithink-finance/python`（editable，指向 vendor） |
| 远端 toolkit | `vendor/hithink-finance/python/toolkit/fuyao/scripts/fuyao_client.py` | 121 个远端取数函数 |
| 本地库 CLI | `.venv\Scripts\marketdb.exe` | 本地 DuckDB：init / auto-sync / update-daily / query / export / validate |
| DSHQuant 取数器 | `data/fetcher_hithink.py` | 本项目适配层：配置驱动 + 快照落盘 + 能力体检 |
| Agent Skill | `harness/home/skills/hithink-finance/`、`assets/skills/hithink-finance/` | 各 72 文件（含 references 契约镜像） |
| 配置 | `config/params.yaml` → `data.hithink_finance` | 同步进 `config/params.yaml.example` 模板 |
| 凭据（不在仓库） | `%APPDATA%\hithink-finance\credentials.env` + 用户级环境变量 | 见 §二 |

**装依赖时的一个关键取舍**：上游 `python/pyproject.toml` 声明 `pyarrow>=16,<25`，而本机 venv 是 **pyarrow 25.0.1**。
若直接 `pip install -e ./python`，pip 会把 pyarrow 降到 24.x，可能打断本工作区的 parquet 引擎。
因此改为 `--no-deps` 装包 + 按上游版本区间单独补装缺失运行时依赖，并**实测确认 pyarrow/pandas 未被改动**：

```
[2b] pyarrow/pandas now: 25.0.1 3.0.5 (expected 25.0.1 3.0.5)
```

补装的依赖：`duckdb 1.5.6 / typer 0.27.2 / rich 13.9.4 / python-dotenv 1.2.3 / markdown-it-py / mdurl / shellingham`
（另加 `pytest` 用于跑上游测试）。

---

## 二、凭据

远端取数**全部**需要一个统一 API Key（在 <https://fuyao.aicubes.cn/admin/> 创建）。
本项目按上游契约的顺序解析，代码见 `marketdb.credentials.resolve_api_key()`：

1. 环境变量 `HITHINK_FINANCE_API_KEY`
2. 用户级凭据文件 `%APPDATA%\hithink-finance\credentials.env`（内容 `HITHINK_FINANCE_API_KEY=xxx`，**不能加引号**）
3. 兼容旧变量 `FUYAO_TOKEN` / `API_KEY`

本次已配置第 1、2 两项（凭据文件已 ACL 限制为仅当前用户可读写）。
**Key 不写入 `params.yaml`、不写入代码、不写入日志与产物、不进 Git**；`data/fetcher_hithink.py` 只报告
「有/无 + 来源」，不打印 Key 值。用户提供的两个 Key 都实测有效（4/5 端点返回 `code=0`，
唯一“失败”项是我漏传 `period` 参数，上游返回 `1001 缺少必填参数`，与鉴权无关）。

---

## 三、验证结果（全部实跑）

| # | 验证 | 结果 |
|---|---|---|
| 1 | 上游自带 pytest 套件 | **274 passed / 1 skipped / 0 failed** |
| 2 | 远端分层实测（自定义 73 项，覆盖 8 个业务域） | **OK 69 / FAIL 4** → 归因后 3 项是我的参数写错、改正即通；1 项为上游按标的无数据 |
| 3 | 契约文档复核（按 `docs/api/` 示例改正参数） | `fund_stock_history`、`fund_indicators_line`、`futures_basis_history` 全部转 OK |
| 4 | 本项目适配器 `--probe`（32 项能力） | **OK 32 / EMPTY 0 / FAIL 0** |
| 5 | 本项目适配器快照 `data/fetcher_hithink.py`（22 项任务） | **22/22 OK**，json + md 双落盘成功 |
| 6 | 本地 DuckDB `marketdb` | `version` → marketdb 0.1.0 / schema 1.0.0；`init` 建库；`describe` 输出 schema |

> 注：在 DSH 沙箱内直接跑 pytest 会有 64 条 `tmp_path` 因临时目录 Windows 权限项报 `PermissionError`
> （沙箱以低完整性运行）；把仓库复制到可写目录并放开该限制后是 **274 passed**，即这 64 条是环境问题，不是测试失败。

关键实测返回量（2026-09-30 收盘后，凭真实 Key）：

| 业务域 | 端点 | 实测 |
|---|---|---|
| 标的 | `tickers_search` | 贵州茅台 → 1 条唯一 `thscode` |
| 行情 | `prices_snapshot` | 2 只（含全市场分页） |
| 行情 | `prices_historical` | 600519.SH **200 根**（前复权/不复权均通） |
| 财务 | 三表 + `financials_indicators` | 各 2 期 / 指标 dict |
| 估值 | `a_share_valuations_snapshot` | 2 只批量 |
| 竞价 | `auction_snapshot` + `short_term_benchmark` | 终态快照 + 短期基准 |
| 日历 | `calendar_trading_days` | **242 个交易日** |
| 指数 | `index_catalog`（概念/行业） | **390 个概念板块 / 320 个行业板块** |
| 指数 | `index_constituents`（沪深300） | **300 只成分** |
| 特色 | 涨停池 / 跌停池 / 炸板池 / 连板梯队 / 异动 / 热榜 / 龙虎榜 | 全部出数 |
| 基金 | 资料 / 净值 / 业绩 / 回撤 / 持仓 / 持有人 / 财务 / 资讯 / 回测指标 | 全部出数 |
| 期货 | `futures_daily`（IF2612.CFE 等） | **113~137 根日 K** |
| 期货 | `futures_basis_history`（IC2612.CFE） | **1 212 行基差** |
| 期权 | 品种 / 合约 / 日 K / 分时 / 时段 | 全部出数 |

唯一未调通的能力：`fund_indicators_table`（上游返回 `5003 Data source unavailable`，
离线契约里参数结构未给全，未继续试错）。其余失败项均已定位为参数或标的个体问题。

---

## 四、能补充哪些数据（对照现有源）★

现有栈：**baostock**（行情主源）、**Tushare**（财报 PIT）、**akshare**（覆盖源）、
**a-stock-data skill**（实时信号/打板/龙虎榜/指数官方/研报/宏观/ETF期权）。

| 数据类别 | 现有源现状 | hithink-finance 补充点 | 实测 |
|---|---|---|---|
| **集合竞价** | 无 | 竞价实时/终态快照（价、量、未匹配量）+ 竞价短期强弱基准 | ✅ |
| **估值快照（官方口径）** | akshare 有零散接口 | 同花顺官方 PE/PB/PS/PCF **批量快照**，保留 null 与负值 | ✅ |
| **特色数据** | a-stock-data 东财/同花顺口径 | 涨停池/跌停池/炸板池/**连板梯队**/日内异动/人气热榜/飙升榜/热榜历史与排名趋势、龙虎榜（机构+游资分流）——**可作第二口径交叉验证** | ✅ |
| **指数与板块** | a-stock-data 仅中证/国证成分权重 | **390 概念板块 + 320 行业板块目录**、`.TI` 板块、成分股、指数快照与历史（1d/1w/1mo） | ✅ |
| **公募基金（整块新增）** | 基本没有 | 资料/公司/经理（详情·经历·风格·业绩）/持仓（股票·债券·行业·资产配置·历史）/持有人/财务三表与指标/净值/收益/回撤/画线指标/资讯/发行状态/QDII 额度/基金回测 | ✅ |
| **期货** | a-stock-data 有 5 家交易所日行情、无基差仓单 | **基差（最新 + 历史）**、**仓单历史**、会员品种/合约持仓排名、主力连续/次主力/商品指数、分时、日 K | ✅ |
| **期权** | a-stock-data 只有 ETF 期权（新浪） | **商品期权与股指期权**的品种/合约/日 K/分时/时段 | ✅ |
| **财务三表/指标** | Tushare 主源（含公告日 → PIT） | 同花顺官方口径三表 + 财务指标（报告期），可做**独立第二源校验** | ✅ |
| **交易日历** | 深交所官方（a-stock-data） | 同花顺口径交易日历，交叉校验用 | ✅ |
| **本地库 / 批量落盘** | 项目自建 bars.db / minute.db | **marketdb（DuckDB）**：`auto-sync` 自动选全量/增量 dump、复权因子、质量校验、SQL 查询与导出 | ✅ |

一句话：**行情K线/财报这些“已有主源”的，它做交叉校验；真正补的是「集合竞价 + 概念板块目录 + 公募基金全套 + 期货基差仓单 + 商品/股指期权 + 本地 DuckDB 工具链」这几块现有栈没有或很薄的地方。**

---

## 五、能力边界（它**不**提供什么）

上游公开能力明确不含：**分钟 K、tick、Level-2、港股/美股、宏观数据、新闻与公告原文、研报原文、
基金申赎与交易、投资推荐**。另有“端内专用”能力（资金流向、高频动向、期货期权专业数据）
只在同花顺 AI 客户端提供，API Key 不赋予该权限。
→ 即：**分钟数据继续走本工作区 `minute.db` / `data/fetch_minute_*`，宏观走 `macro.db`，公告走巨潮，
研报走 a-stock-data**，互不重复。

---

## 六、怎么用

```bash
cd D:\DEEPSEEK\DSHQuant

# 凭据状态 + 能力清单（不取数、不花配额）
.venv\Scripts\python.exe data\fetcher_hithink.py --list

# 32 项能力连通性体检（只报行数）
.venv\Scripts\python.exe data\fetcher_hithink.py --probe

# 拉一份快照（落 data/cache/hithink/snapshot-<YYYYMMDD>.{json,md}）
.venv\Scripts\python.exe data\fetcher_hithink.py
.venv\Scripts\python.exe data\fetcher_hithink.py --date 20260930 --out D:\tmp\hithink

# 直接用远端 toolkit（Python）
import sys; sys.path.insert(0, r"D:\DEEPSEEK\DSHQuant\vendor\hithink-finance\python\toolkit\fuyao\scripts")
import fuyao_client as fc
fc.prices_historical("600519.SH", 1780000000000, 1788000000000, adjust="forward")

# 本地 DuckDB
.venv\Scripts\marketdb.exe init --db data\market.duckdb
.venv\Scripts\marketdb.exe auto-sync --db data\market.duckdb
.venv\Scripts\marketdb.exe query --db data\market.duckdb --sql "SELECT * FROM v_daily_qfq LIMIT 5"
```

配置在 `config/params.yaml → data.hithink_finance`（代码只读取、不写死；缺失走缺省值不崩溃）：
关注标的 `watch`、指数 `indices`、基金 `funds`、期货 `futures`、期权 `options`、落盘 `snapshot_dir`。

---

## 七、数据边界与合规

- 上游仓库 MIT；**数据来自同花顺官方服务，属第三方数据，只进本地库、禁止再分发**——与 `AGENTS.md` 数据边界一致。
- `data/cache/` 在 `.gitignore` 内，快照不进发布包；`vendor/` 为纯源码副本。
- API Key 只存在于用户级凭据来源，**不入代码、日志、公开配置与 Git**。
- 本接入与本文所有输出仅为**数据可用性验证，不构成投资建议**。
