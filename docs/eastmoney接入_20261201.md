# 东方财富免费端点接入 · 2026-12-01（R731）

> 业主原话：「请将东方财富数据接到 dsp quant 的各类数据下载功能中，作为备用源，
> 如果下载速度及数据齐全，可以升为主要的数据下载源」。
>
> 结论先说：**已接入**。但本机最重要的发现不是"慢"，而是——
> **所谓「东财 IP 级风控」其实是 IPv6 黑洞**：东财 `push2/push2his` 有 AAAA 记录，
> Windows/Python 默认优先 IPv6，而本机到东财 IPv6 边缘是**黑洞**（服务端直接断连）。
> **强制 IPv4 后，kline 0.15~0.3s/只、500 只批量 0.08s、报表 0.2~0.3s/页全部正常。**
>
> 主备结论：**历史日线 = 备用源（0.2s/只，全市场 ~19min，比腾讯慢但比腾讯稳/口径全）；
> datacenter 报表 = 可升主源（0.2~0.3s/页，比现有逐票接口快一个量级）；
> 实时列表 clist/ulist = 只做 best-effort（连续请求后会被间歇拒绝）。**

## 一、端点能力矩阵（2026-12-01 本机实测）

| 端点 | 用途 | 实测 | 定位 |
|---|---|---|---|
| `push2his/api/qt/stock/kline/get` | 历史 K 线（fqt=0/1/2） | **0.15s**(1根) / 0.23s(60根) / 0.30s(300根)；`dktotal=6054`（2001 年起） | **备用源**（逐票） |
| `push2his/api/qt/stock/fflow/daykline/get` | 资金流日线（主力/超大/大/中/小） | 0.21s / 5 天 | 备用源 |
| `datacenter-web/api/data/v1/get` | 龙虎榜/两融/十大股东/解禁 | 龙虎榜单日 **104 行 0.28s**；解禁 100 行 0.28s；两融/股东大表 5~9s/页 | **主源候选** |
| `push2/api/qt/stock/get` | 单票快照（OHLC/量额/前收） | 0.29~0.48s，5/5 稳定 | 备用（逐票） |
| `push2/api/qt/ulist.np/get` | 批量快照 | IPv4 下 500 只 **0.08s**；但连续请求后**间歇 0 行** | best-effort |
| `push2/api/qt/clist/get` | 全市场列表 | IPv4 下 100 条/页 **0.07s**（60 页 ≈4s）；同样间歇被拒 | best-effort |
| `reportapi` / `search-api` | 研报 / 搜索 | 参数敏感 / 403（需浏览器 cookie） | 未接 |

**准确性**：kline 最新一根与 `bars.db::daily_bar(adjust='none')` 抽查 5 只，`close/volume/amount` **零不一致**。

## 二、改造内容

### 2.1 新增适配层 `data/eastmoney_source.py`

- **强制 IPv4 的 HTTPS 连接**（`_V4HTTPSConnection` 只解析 A 记录）；另提供 `force_ipv4()` 给同进程其它
  东财 fetcher 兜底（它们用 requests/urllib，默认会走 IPv6 → 看起来"被封"）。
- **JSONP 优先**（带 `cb=` 回调名，服务端不再当爬虫）；响应自动剥壳。
- 统一 **secid**（沪 `1.`、深/北 `0.`；支持 `600519` / `600519.SH` / `sh600519` / `SH.000001` 四种写法）。
- 端点级探活 `probe()`：`quote / kline / report` 三块分开，不搞"一个布尔代表全部"；
  结论 6h 缓存（`data/cache/_eastmoney_probe.json`）。
- 进程内限速（默认 0.25s），批量接口按批等一次；**绝不抛异常**（取不到 → None/空）。
- API：`quotes / kline / fflow / report / probe / available / is_stock_code / secid / force_ipv4`。

### 2.2 接入下载器

| 入口 | 改动 |
|---|---|
| `data/incremental_daily_astock.py` | 腾讯 → TdxQuant → **东财**三级兜底：前两级仍缺时逐票 `kline(count=2, fqt=0)` 补，写 `source='eastmoney'`；默认 ≤300 只、**总预算 60s**、连续失败即停；只在 `stock_basic.status='1'` 的上市清单里找（退市码不白等）；开关 `--em-fallback/--no-em-fallback` |
| `data/backfill_none_bars.py` | 新增 `--from eastmoney`：逐票 kline(fqt=0) 取**真·不复权**，volume 手→股、amount 元、turn 原样；用于历史缺口回补 |
| `tools/bench_eastmoney.py` | 端点级测速/齐全度/准确性（可复跑） |

### 2.3 配置 `config/params.yaml::data.eastmoney`（+ `.example`）

```yaml
  eastmoney:
    enabled: true
    min_interval: 1.0
    batch: 500
    timeout: 15
    probe_ttl: 21600
    force_ipv4: true      # ★关掉就退回"IPv6 黑洞"（看起来像 IP 被封）
```

## 三、主备结论（回答"能否升主源"）

| 数据域 | 结论 | 依据 |
|---|---|---|
| 历史日线 | **备用源** | 0.2s/只 × 5,600 ≈ **19min**；腾讯 3.9s（当日）+ TQ 15s（当日）更快。但东财 `dktotal=6054`（2001 起）可做**历史回补**，且带 amount/turn |
| 当日全市场 | **不升主源** | 批量端点 `ulist/clist` 连续请求后被间歇拒绝（实测 4.2s 后 0 行）⇒ 不可依赖 |
| 龙虎榜/两融/股东/解禁（datacenter） | **主源候选** | 0.28s/页，远快于逐票接口；仓内这些域本来就走东财适配器 |
| 资金流 fflow | 备用源 | 0.21s/只，5 档齐全 |

## 四、已知边界（写进 `docs/数据边界全量明细.md` 第 89 条）

1. **必须强制 IPv4**：IPv6 边缘黑洞，表现为 `RemoteDisconnected`/`server closed abruptly`；
   不强制 IPv4 会误判成"IP 被封"。`force_ipv4()` 是进程级 patch（影响同进程所有解析，但 IPv4 通用，安全）。
2. **列表端点有间歇限速**：`clist/ulist` 在连续请求后返回空/断连，冷却时间不确定（实测 ≥2 分钟）；
   只做 best-effort，**不得作为主源的唯一通道**。
3. **口径**：kline `volume=手`（×100 成股）、`amount=元`、`turn=%`；secid 沪=1.、深/北=0.；
   `fqt=0/1/2` = 不复权/前复权/后复权。
4. **`search-api` 403**（需浏览器 cookie），`reportapi` 参数敏感 ⇒ 本轮未接。
5. 行情数据仍遵守「禁再分发」边界：只开源代码 + 获取脚本，不打包数据。

## 五、复跑

```powershell
.venv\Scripts\python.exe -B -X utf8 data\eastmoney_source.py --force --json
.venv\Scripts\python.exe -B -X utf8 tools\bench_eastmoney.py --json
.venv\Scripts\python.exe -B -X utf8 data\incremental_daily_astock.py --dry-run --limit 40
.venv\Scripts\python.exe -B -X utf8 validation\test_eastmoney_source.py
```

回退：`--no-em-fallback` / `data.eastmoney.enabled: false` / `EASTMONEY_DISABLED=1`。

## 六、R732 追加：把「只走 IPv4」做成全局修复

§2.1 的 IPv4 只作用于本适配层；仓内还有 **20+ 个东财 fetcher** 用 `requests/urllib`，默认仍走 IPv6。
R732 已做成进程级修复：

| 文件 | 内容 |
|---|---|
| `data/net_ipv4.py`（新增） | 进程级 `getaddrinfo` 只解析 A 记录；`install/restore/ensure_ipv4/explain`；显式 `AF_INET6` 不拦；幂等可逆 |
| `data/__init__.py` | 包导入即安装（**默认开**；`DSQ_FORCE_IPV4=0` 关）⇒ 所有 `from data…` 的脚本/任务/Deck 进程自动生效 |
| `data/eastmoney_source.py` | 删掉自建 patch、复用 `net_ipv4`（`force_ipv4()` 保留兼容） |
| 5 个不 import `data.*` 的脚本 | 注入 bootstrap：`backfill_finance_ts_em / backfill_margin_recent / build_margin_market / extend_macro_series / fill_finance_ext_q3_detail` |
| `data/throttle.py` / `data/fetch_hot_rank.py` | 更正「IP 风控」旧文案 |

**同一请求、只差开关**：

```text
默认（装）: kline -> 200 208B 0.09s
=0（关）  : kline -> ERR RemoteDisconnected
```

⚠ 但 **`clist/ulist` 列表端点还有独立长冷却**（IPv4 下连续请求后 ≥10min 被拒，同期 kline 正常）
⇒ 这两类仍只做 best-effort。排障第一招改为看 `data/net_ipv4.explain()`，而不是换 IP/加并发。

## 七、本轮证据文件

- `output/eastmoney_bench_20261201_213624.json`
- 探活缓存：`data/cache/_eastmoney_probe.json`
