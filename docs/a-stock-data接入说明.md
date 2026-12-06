# a-stock-data 接入说明（v3.10.0）

> 安装日期：2026-09-12 ｜ **升级日期：2026-09-30（v3.8.0 → v3.10.0）** ｜ 实测环境：Windows / Python 3.13.15 / venv `DSHQuant/.venv`
> 来源包：初装 `a-stock-data-3.8.0.zip`；2026-09-30 取 GitHub release tag **v3.10.0**
> （作者 Simon 林，Apache-2.0，GitHub `simonlin1212/a-stock-data`）
>
> 📄 **2026-09-30 升级到 v3.10.0 的完整扫描证据（哈希校验 / 168 条上游测试 / 97 项分层实测 / 失败项逐条归因）见
> [a-stock-data-v3.10.0-扫描报告.md](a-stock-data-v3.10.0-扫描报告.md)。**
> 定位：**补现有源拿不到的数据**——实时信号类（涨停池/龙虎榜/监控池）、官方指数层（成分/权重/日历）、
> 研报/舆情/宏观/期权。日线行情与财报仍走本工作区既有主源（baostock/Tushare/akshare；
> 2026-09-30 起另有同花顺官方 hithink-finance 作补充，见 [hithink-finance接入说明.md](hithink-finance接入说明.md)）。

---

## 一、安装了什么、装在哪

| 项 | 位置 | 说明 |
|---|---|---|
| skill 本体 | `harness/home/skills/a-stock-data/` | `DSH_HOME/skills/` 下，HARNESS 会话自动挂载（本会话已生效） |
| 开源包镜像 | `assets/skills/a-stock-data/` | 发布包同步用（与 `harness/home/skills` 一一对应） |
| 装载器 | `data/astock_skill.py` | 把 SKILL.md 内嵌代码变成可 import 的模块（**不复制 SKILL.md**，路径动态解析） |
| 取数器 | `data/fetch_astock_skill.py` | 市场快照落盘 `data/cache/astock/snapshot-<交易日>.{json,md}` |
| CA 补充脚本 | `scripts/build_astock_ca.py` | 修申万站点缺中间证书（见 §四.3） |
| 依赖 | `requirements.txt` 新增 `mootdx`、`stockstats` | 已装入 `.venv`（mootdx 0.11.7 / stockstats 0.6.8） |

**为什么需要装载器**：skill 是单个 425KB 的 `SKILL.md`（v3.8.0 时为 232KB），87 个能力端点写在
上百个 ```python 代码块里，每块自带 import，且部分块尾部带「示例调用」（直接执行会打网络）。
`data/astock_skill.py` 用 AST 只保留定义（import / def / class / try / 模块常量），丢掉示例语句，
因此 **`load()` 不产生任何 I/O**。v3.10.0 实测抽出 **181 个可调用函数**（v3.8.0 时 106 个），
路由表承诺的端点全部在位（缺一即报错）。

---

## 二、怎么用

```bash
# 1) 市场快照（最近交易日，自动查深交所官方日历）
python data/fetch_astock_skill.py
python data/fetch_astock_skill.py --date 20260911     # 指定交易日
python data/fetch_astock_skill.py --list              # 只列端点，不取数
```

```python
# 2) 当模块用：任何端点都是属性
import sys; sys.path.insert(0, r"D:\DEEPSEEK\DSHQuant")
from data import astock_skill as sk

sk.tencent_quote(["600519", "sh000001"])              # 实时价/PE/PB/市值/换手
sk.em_zt_pool("20260911")                             # 涨停池
sk.limit_up_sentiment("20260911")                     # 炸板率/连板高度
sk.trading_calendar(2026, 9)                          # 官方整月交易日历
sk.index_constituents("000300")                       # 沪深300 成分（中证官方）
sk.sw_industry_history()                              # 申万行业变迁史（消前视偏差）
```

配置在 `config/params.yaml → data.astock_skill`（代码只读取、不写死；缺失走缺省值不崩溃）：

```yaml
  astock_skill:
    enabled: true
    snapshot_dir: "data/cache/astock"
    indices: ["sh000001", "sz399001", "sz399006", "sh000300"]
    watch: ["600519", "000001"]
    news_pages: 20
```

> ⚠ **指数必须带显式前缀**：`000001` 纯 6 位会被判成深市平安银行；上证指数要写 `sh000001`。
> 同因，后缀式（`000001.SZ`）在这些「前缀+原串拼接」的端点会静默丢票，先过 `norm_ticker()`。

---

## 三、实测结果（2026-09-12，42 项逐端点真跑）

原始证据：`data/cache/astock_probe/probe-a-20260912-093420.json`（12 项）、
`probe-b-20260912-093554.json`（30 项）。下表为真实返回量，非「接口通了」的推断。

| 层 | 端点 | 实测返回 |
|---|---|---|
| 行情 | `tencent_quote` | 个股+指数+ETF 实时价/PE/PB/市值/换手/涨跌停 ✅ |
| 行情 | `baidu_kline_with_ma` | 600519 日K带 MA5/10/20 ✅ |
| 行情 | `sina_adjust_factor` | qfq 因子 33 条 ✅ |
| 行情 | `tdx_client` / mootdx | ❌ 见 §四.1 |
| 指数层 | `index_constituents` | 沪深300 **300 行 × 8 列**（中证官方）✅ |
| 指数层 | `index_weights` | 国证 399006 **100 行** ✅ |
| 指数层 | `index_valuation` | 中证 000300 **20 行**（PE+股息率）✅ |
| 指数层 | `trading_calendar` | 2026-09 **30 个自然日**，周末 False ✅ |
| 基础 | `baostock_valuation_history` | 600519 **30 行 × 10 列**（PE/PB/PS/换手/停牌/ST）✅ |
| 基础 | `baostock_stock_basic` | 上市日/状态 ✅ |
| 基础 | `sw_industry_history` | **12,909 行 / 5,918 只**（修 CA 后）✅ |
| 研报 | `eastmoney_reports` | 600519 **100 篇** ✅ |
| 研报 | `ths_eps_forecast` | 一致预期 **3 行 × 6 列** ✅ |
| 信号 | `ths_hot_reason` | 强势股 **40 行 × 13 列** ✅ |
| 信号 | `industry_comparison` / `board_fund_flow` | 行业涨跌排名 / 板块资金流 ✅ |
| 信号 | `dragon_tiger_board` / `daily_dragon_tiger` | 席位 TOP5 / 全市场净买额排名 ✅ |
| 信号 | `lockup_expiry` / `eastmoney_concept_blocks` | 解禁预警 / 板块归属 ✅ |
| 打板 | `em_zt_pool` | 涨停池 **40 只**（含连板/封单/行业）✅ |
| 打板 | `limit_up_sentiment` | 40 涨停 / 18 炸板 / 21 跌停 / 破板率 31% / 最高 4 板 ✅ |
| 打板 | `em_stock_monitor` | 重点监控池 **12 只** ✅ |
| 资金 | `margin_trading` / `block_trade` / `holder_num_change` / `dividend_history` | 30 / 20 / 1 / 20 行 ✅ |
| 资金 | `eastmoney_fund_flow_minute` / `stock_fund_flow_120d` | ⚠ 返回空（push2 家族被限流，见 §四.2） |
| 新闻 | `cls_telegraph` / `eastmoney_global_news` | 财联社 20 条 / 全球 20 条 ✅ |
| 新闻 | `eastmoney_stock_news` | ⚠ 返回空（东财搜索接口，两个代码均空） |
| 公告 | `cninfo_announcements` | 巨潮 **30 条** ✅ |
| 舆情 | `cninfo_irm` / `em_hot_rank` / `ths_hot_list` | 30 / 10 / 100 条 ✅ |
| 期权 | `sina_option_codes` → `_tquote` / `_greeks` | 50ETF购9月3000：delta 0.4466 / IV 0.1483 ✅ |
| 宏观 | `nbs_pmi` / `pboc_social_financing` | PMI / 社融 **7 行 × 12 列** ✅ |
| 备胎 | `margin_trading_backup` / `bse_quote_backup` | 沪市两融 / 北交所全板 **343 行 × 36 列** ✅ |
| 估值 | `full_valuation` | 前向PE/PEG/消化年限 ✅ |

**口径提醒**：验证日期 ≠ 数据日期。2026-09-12 是周六，快照取的是最近交易日 **2026-09-11**（深交所官方日历判定）。

### 当前可用性（2026-09-12 10:11 复跑，`scripts/check_astock_skill.py`）

**27 项抽查：OK 24 / EMPTY 1 / FAIL 2** —— 结论：**基本可用**，两处缺口都在东财 push2 家族。

| 层 | 状态 | 说明 |
|---|---|---|
| 行情（腾讯/百度/新浪复权） | ✅ | 实时价·日K带MA·复权因子 |
| 基础（baostock/申万） | ✅ | 估值历史 30×10、申万变迁史 12,909 行 |
| 研报（东财/同花顺） | ✅ | 研报 100 篇、一致预期 |
| 信号·打板·资金·公告·舆情·宏观·估值 | ✅ | 涨停池 40、情绪、监控池 12、两融 30、公告 30、互动易 30 |
| 指数层·官方 | ⚠ | 中证 OSS（`oss-ch.csindex.com.cn`）**偶发 ReadTimeout**，本次 17.2s 通过、上一次重试第二次才通过 → **超时就重试** |
| 东财 push2 家族 | ❌ 当前 | `board_fund_flow` / `industry_comparison` / 个股资金流 / 板块归属 / 人气榜 全系 `RemoteDisconnected`（IP 限流，10:11 仍未恢复；datacenter-web 端点不受影响） |
| 东财个股新闻 | ❌ | `search-api-web` 返回 HTTP 200 + `code=0`，但 `result` 只剩 `passportWeb`，**`cmsArticleWebOld` 已不在响应里** → 上游 schema 变更，需等 skill 更新 |
| 通达信 mootdx | ❌ | 见 §四.1（协议层，非网络） |

**降级路径已实测可用**（push2 不通时照跑）：

| 缺什么 | 备胎 | 实测 |
|---|---|---|
| 个股资金流（push2） | `fund_flow_backup`（新浪） | ✅ 60 行 |
| 龙虎榜（push2 席位） | `dragon_tiger_backup`（沪深交易所官方） | ✅ 深市 10 条 + 沪市 35KB |
| 公告 | `announcements_backup`（深交所官方/沪市东财） | ✅ 20 条 |
| K线（通达信） | `baidu_kline_with_ma`（百度）/ 腾讯 `ifzq` | ✅ |

> 板块级资金流/行业排名**没有**备胎（skill 未提供），要等 push2 解封；这几项目前请用本工作区既有源
> （akshare；2026-09-30 起另有**同花顺金融数据服务 hithink-finance** 可用，见
> [hithink-finance接入说明.md](hithink-finance接入说明.md)）。

---

## 四、三个环境级发现（都是实测，不是推测）

### 1. mootdx / 通达信 K线：TCP 通、协议数据不通（本机不可用）

排查链（逐级定位，非猜测）：

| 步骤 | 结果 |
|---|---|
| `Test-NetConnection 119.97.185.59:7709` | ✅ TCP 可达 |
| 原始 socket 发握手包 | ✅ 回 98 字节合法应答（含 zlib 流） |
| `get_security_count` / `get_security_list` | ✅ 27920 / 1000 行（上证指数 pre_close 3934.40） |
| `get_finance_info` / `get_minute_time_data` | ✅ 财务快照 / 240 行分时 |
| **`get_security_bars`（K线）** | ❌ 服务端只回 **2 字节** `0x0320`，解析器在 offset 2 越界 |
| 34 台候选服务器批量扫描 | **0 台**能出 K线（16 台 TCP 可达但同症状） |

结论：**不是网络封锁、不是依赖装错**，是 K线命令的请求/应答与服务端当前协议对不上
（`get_security_count`/`finance`/`minute` 同连接正常，唯独 bars 家族不行）。
skill 自身行为正确——`tdx_client()` 的 `_validate()` 真实取数验活失败后**抛错而非返回空表**，
不会污染下游。K线需求请走 skill 内的 HTTP 源（`baidu_kline_with_ma` 已实测可用）或本工作区既有主源。

### 2. 东财 push2 家族：连续探测后触发 IP 级限流

- 09:35 `industry_comparison`(1.29s)、`board_fund_flow`(1.19s)、`eastmoney_concept_blocks`(0.93s) **均正常返回**；
- 09:42 起 `push2.eastmoney.com` 全部 `RemoteDisconnected`，带浏览器 UA 重试同样失败；
- 同时 `push2his` / `datacenter-web` **HTTP 200 正常** —— 与 SKILL.md 记载的「东财分域不同 WAF」完全一致。

即：**接口本身没问题，是本次密集验证（三轮回测式探测）把这个 IP 的 push2 打限流了**，通常数小时自解。
受影响的端点：板块资金流 / 行业排名 / 个股资金流（分钟 + 120 日）/ 板块归属。
建议：日常按 skill 的 `em_get` 限流（1s+抖动、串行）跑；龙虎榜、两融、大宗等 datacenter-web 端点不受影响。

### 3. 申万站点缺中间证书 → 已用补充 CA 修好（未关闭校验）

`www.swsresearch.com` **只下发叶子证书**（实测链长 1），OpenSSL 报
`unable to get local issuer certificate`，§6.7 申万行业变迁史直接失败。
`scripts/build_astock_ca.py` 从叶子证书的 AIA 扩展取签发者地址下载后与 certifi 拼接成
`data/cache/astock_ca/ca-bundle.pem`（246KB）；`data/astock_skill.py` 在
`REQUESTS_CA_BUNDLE` 未被显式设置时自动指向它。**这是补一张 CA，不是 `verify=False`**——
证书校验依然开启（显式设置环境变量时以调用方为准）。

---

## 五、数据边界

- skill 为 Apache-2.0 开源，其数据来自第三方站点（腾讯/东财/同花顺/巨潮/交易所官方等）；
  **取回的数据只进本地库、禁止再分发**，与 `AGENTS.md` 数据边界一致。
- 快照目录 `data/cache/` 在 `.gitignore` 保护范围内，不进发布包。
- 本 skill 输出**不构成投资建议**。
- 端点可用性随上游变动：`eastmoney_stock_news` 本次返回空，`iwencai_*` 需自备 API Key（本次未测）。

---

## 六、复现命令

```bash
python data/fetch_astock_skill.py --list                  # 端点清单（181 个可调用函数 / 87 个能力端点）
python data/fetch_astock_skill.py                         # 拉快照
python scripts/check_astock_skill.py                      # 体检：现在哪几层能取数（推荐定期跑）
python scripts/check_astock_skill.py --quick              # 跳过慢端点
python scripts/build_astock_ca.py                         # 重建补充 CA（申万）

# 上游自带测试（离线 165 条，必须全绿；在 skill 根目录下跑）
python -m unittest discover -s tests -v
# 联网 3 条（可选，真打上游端点）
ASTOCK_LIVE_V39=2026-09-30 ASTOCK_LIVE_V310=1 ASTOCK_LIVE_TRADE_DATE=2026-09-30 \
  python -m unittest discover -s tests -v
```

