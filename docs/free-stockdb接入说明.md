# free-stockdb 本地行情引擎接入说明

> 接入日期：2026-09-30 ｜ 实测环境：Windows / Python 3.13.15 / venv `DSHQuant/.venv`
> 上游：<https://github.com/hello245m/free-stockdb>（MIT，2723★）｜ 版本：repo commit `74a26af765`，
> 发行包 **v0.3.5 more-power**（Windows x64，SHA-256 已核对通过）
> 定位：**本工作区的第二个本地行情底座**，与既有 `data/cache/bars.db` 并列、互为校验；
> 覆盖 日/周/月/1·5·15·30 分钟 K 线 + tick，内置复权因子、39 指标、申万与概念板块映射。

---

## 一、装了什么、装在哪

| 项 | 位置 | 说明 |
|---|---|---|
| 发行包 | `vendor/free-stockdb/` | 解压自 `free-stockdb-windows-v0.3.5-more-power.zip`（4.1 MB），35 个文件 |
| 数据同步器 | `vendor/free-stockdb/数据更新.exe` | 按 `sync_url.txt` 的镜像拉数据，可反复运行直到完全同步 |
| 本地服务 | `vendor/free-stockdb/stockdb.exe` | 只读查询服务，`stockdb.conf` 配置，监听 `127.0.0.1:7899` |
| 行情数据 | `vendor/free-stockdb/data/` | LevelDB 时序库（Zstd 压缩），含 `CURRENT` / `MANIFEST-*` / `*.ldb` |
| Python SDK | `vendor/free-stockdb/pybao/` | `stockdb.pyd`（CPython 3.8+ 非自由线程）+ `stock_sdk.py`；实测在 3.13.15 可直接 import |
| DSHQuant 接入层 | `data/fetcher_free_stockdb.py` | 配置驱动：体量/服务状态/覆盖度核验 + 快照落盘 |
| 配置 | `config/params.yaml` → `data.free_stockdb` | 同步进 `config/params.yaml.example` 模板 |

**数据源不是内置的**：仓库自带的 `sync_url.txt` 只是模板（全是注释），真正的镜像地址在**发行包里**：

```
https://ah.123128.xyz
https://ad.123128.xyz always
```

镜像根目录需提供 UTF-8 的 `manifest.txt`（每行 `<sha256> <size> <relative-path>`）。
同步器先下到 `*.part`，**校验大小与 SHA-256 后**才替换目标文件；**已存在且校验一致的文件直接跳过**
——这正是「库中已有数据无须下载」的实现方式，重复运行不会重下已有数据，也支持断点续传。

---

## 二、数据同步（2000 年至今）

```bash
cd D:\DEEPSEEK\DSHQuant\vendor\free-stockdb
数据更新.exe                  # 双击或命令行运行；可反复运行直到完全同步
数据更新.exe -run 15:50:00     # 可选：每天 15:50 定时同步
stockdb.exe                   # 数据同步完成后启动查询服务
```

本机实测同步速率 **约 1.8~2.8 MB/s**、无失败重试、无停滞；同步是幂等的增量过程，
中断后再次运行会从已完成的文件继续。

---

## 三、与既有本地库的关系

| | 既有 `data/cache/bars.db` | free-stockdb `vendor/free-stockdb/data/` |
|---|---|---|
| 引擎 | SQLite | LevelDB（Zstd 压缩） |
| 频率 | **仅日线** | 日/周/月 + 1·5·15·30 分钟 + tick |
| 复权 | 分别存 `none` / `qfq` / `hfq` 三份 | 存不复权 + 复权因子，查询时按需折算 |
| 覆盖（实测 2026-09-30） | `none` 5,580 只 1990-12-19→2026-09-30；`qfq` 5,894 只 2000-01-04→2026-09-30；`hfq` 5,559 只 2016-01-04→2026-09-08；`daily_bar` 3,883 万行 | 见 §五 实测覆盖度 |
| 额外能力 | 因子/回测/风控等本项目自有表 | 39 技术指标、申万一二三级 + 1200 概念板块双向映射、HTTP/Excel/MCP 多入口 |

**结论**：日线这块 `bars.db` 已经覆盖到 2026-09-30，**不需要重复下载**；free-stockdb 的价值在
**分钟级与 tick 的完整历史 + 第二套独立口径**（可对拍日线、复权因子与停牌处理）。

---

## 四、怎么用

```bash
cd D:\DEEPSEEK\DSHQuant

# 体量 + 服务状态（不取数）
.venv\Scripts\python.exe data\fetcher_free_stockdb.py --status

# 逐标的/周期覆盖度（需服务在线）
.venv\Scripts\python.exe data\fetcher_free_stockdb.py --coverage
.venv\Scripts\python.exe data\fetcher_free_stockdb.py --snapshot
```

```python
# 直接用上游 SDK（先把 vendor/free-stockdb/pybao 加入 sys.path，或跑一次 pybao\安装.py）
import sys; sys.path.insert(0, r"D:\DEEPSEEK\DSHQuant\vendor\free-stockdb\pybao")
import stock_sdk
stock_sdk.init(host="127.0.0.1", port=7899, warm=False)

df = stock_sdk.rd.get_data(code="600519", start="20000101", end="20260930",
                           frequency="1d", fq="qfq", as_df=True)      # 批量传 list 即可
ind = stock_sdk.zb.get(name="ma,macd,kdj", codes=["600519"], start="20260101", end="20260930")
bk  = stock_sdk.bk.get(x="600519", category=1, fields="code,name,symbols")   # 申万一级
```

配置在 `config/params.yaml → data.free_stockdb`（`host` / `port` / `codes` / `frequencies` / `history_start`）。

---

## 五、实测覆盖度

同步完成后实测（`data/fetcher_free_stockdb.py --coverage`，2026-10-01）：

| 标的 | 日线 | 周线 | 月线 | 分钟线（1/5/15/30/60m） |
|---|---|---|---|---|
| 000001 平安银行 | 2000-01-04 → **2026-09-30**（6,321 行） | 2000-01-07 → 2026-09-30 | 2000-01-28 → 2026-09-30 | 2025-01-02 → **2026-09-30**（1m 约 10.2 万行） |
| 600519 贵州茅台 | 2001-08-27 → **2026-09-30**（6,015 行） | 同上 | 同上 | 同上 |
| 002594 比亚迪 | 2011-06-30 → **2026-09-30**（3,695 行） | 同上 | 同上 | 同上 |
| 510300 沪深300ETF | 2024-01-02 → **2026-09-30**（666 行） | 同上 | 同上 | 同上 |
| 000300 沪深300指数 | **空**（该数据集只含股票与 ETF，不含指数） | 空 | 空 | 空 |

**结论**：**2000 年至今的日/周/月线已补齐到 2026-09-30**；个股起点为其各自上市日（茅台 2001-08-27、
比亚迪 2011-06-30、中芯国际 2020-07-16、沪深300ETF 2024-01-02），属数据本身的边界，不是缺口。
分钟线覆盖 2025-01-02 → 2026-09-30。数据仓库最终 **729 个文件 / 22.76 GB / 0 个未完成分片**，
`CURRENT → MANIFEST-035608`。覆盖度快照落在 `data/cache/free_stockdb/coverage-<日期>.{json,md}`。

### ⚠️ 运维要点：`data/.node_id` 会阻断后续同步

更新程序二进制里的告示是字面意思——**「初始同步完成后会留下一个标记文件，删掉它才能让该目录重新同步」**，
而 `data/.node_id`（36 字节）就是这个标记。**它存在时 `数据更新.exe` 会立刻退出、什么都不做**（实测每次 0.0 秒返回）。

本次安装踩到并已解决的两个坑，都记录在此：

1. **首次同步被中断 → 快照头与数据不一致**。第一次运行被打断后，`CURRENT` 指向 `MANIFEST-035594`
   （旧快照），而磁盘上已经是新快照的 `.ldb`；旧头要求一个镜像已不再提供的 `032729.ldb`，
   于是服务报 `open leveldb failed: Corruption: N missing files` 且查询全空。
2. **标记文件让更新程序"装死"**。只删快照头没用——因为 `.node_id` 还在。删掉 `.node_id` 后
   更新程序立刻恢复工作：把 `CURRENT` 刷到新快照（最终 `MANIFEST-035608`）、补齐缺失分片，
   数据也从 2026-08-07 一路补到 **2026-09-30**。

**因此：需要补数据或修复时，先删 `vendor/free-stockdb/data/.node_id`，再运行 `数据更新.exe`**
（增量、按 SHA-256 跳过已有文件，不会重下 22.7 GB）。本次的 `.node_id` 备份在
`D:\DEEPSEEK\_fsdb\backup_node_id\`。

---

## 六、数据边界与合规

- 上游仓库 MIT；**行情数据版权与再分发条件由数据源及其权利人决定**，只进本地库、不再分发——与 `AGENTS.md` 数据边界一致。
- `manifest.txt` 的 SHA-256 只能验证传输完整性，**不等于对镜像发布者的信任背书**；镜像为第三方公共节点。
- 服务默认只监听 `127.0.0.1`，不对公网暴露。
- 本文与接入仅用于数据可用性验证，**不构成投资建议**。
