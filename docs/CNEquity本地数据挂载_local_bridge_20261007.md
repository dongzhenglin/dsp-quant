# CNEquity 本地数据零拷贝挂载（local_bridge）· 2026-10-07

> 入口：`D:\华为家庭存储\DEEPSEEK\CNEquity\local_bridge\`（工作区独立工具包，**不改 CNEquity 包、不改 DSHQuant 任何数据**）
> 本文是 [改造完成记录_20261007.md](改造完成记录_20261007.md) 索引表第 **17** 行指向的知识文档（**禁止孤儿文档**）。
> 关联边界：[数据边界全量明细.md](数据边界全量明细.md) 第 **48** 条。

## 0. 一句话

用户要求「CNEquity 增加本地数据导入功能，把本地数据和软件做一个关联」⇒ 落地为**零拷贝只读视图**：
在 CNEquity 的 DuckDB 湖库里为本地 SQLite 表 / Parquet 目录建视图，**原文件一个字节不动**，查询时才读。

## 1. 为什么是「视图」而不是「导入」

| 方案 | 代价 | 结论 |
| --- | --- | --- |
| 复制进 CNEquity 的 curated 层 | 本机 64.4 GB 的 .db + 32.9 GB parquet 要再占一份；D: 盘当时只剩 31.4 GB | ✗ 放不下 |
| 软链/挂载点 | DuckDB 不认目录软链，且 CNEquity 只认自己的 data_root | ✗ |
| **DuckDB 视图指向原文件** | 只写视图定义（KB 级）；原数据零改动；DSHQuant 侧照常写它的库 | ✓ 采用 |

副作用**如实登记**：视图不缓存，DSHQuant 侧改了库文件，CNEquity 侧读到的是最新内容（这正是想要的）。

## 2. 机制（实测有效）

1. **SQLite 源**：`INSTALL/LOAD sqlite`（扩展落 `C:\Users\Administrator\.duckdb`），视图体 = `sqlite_scan('<原库>','<原表>')`；
   跨进程**自动加载**（新进程不显式 LOAD 也能查）。
2. **Parquet 源**：视图体 = `read_parquet('<目录>/**/*.parquet', hive_partitioning=true, union_by_name=true)`（按目录聚合，≥8 MB 才挂）。
3. **必须写成** `CREATE OR REPLACE VIEW <ident> AS SELECT * FROM <表函数>`：**裸表函数会 ParserException**。
4. **注册表** `_local_bridge_registry`（建在湖库里）：view_name / source_id / kind / source_path / glob_pattern /
   table_name / size_bytes / file_count / columns_cnt / note / mounted_at / bridge_version ⇒ `unmount` 按表删，**不误伤 CNEquity 自己的视图**。
5. ★`glob` 是 DuckDB **保留字** ⇒ 注册表列名用 `glob_pattern`（踩过的坑）。
6. ★对**正在被 `cne serve` 打开的湖库**写视图**没有锁冲突**（实测，两进程并存）。
7. 官方代码路径（为什么外来视图能活）：`cnequity/cli/consume_cmds.py::ensure_duckdb_views()` → `duckdb.connect(db_path, read_only=True)`；
   `query/views.py` 只对**注册数据集**逐个 `CREATE OR REPLACE VIEW`，**从不 DROP DATABASE**。

## 3. 实测数字（2026-10-07，本机；复算见 §7）

| 指标 | 实测 |
| --- | --- |
| 扫描源 | **176 个**（sqlite 55 / parquet 121） |
| 挂载源 | **76 个**（sqlite 55 全部 + parquet 21 个 ≥8 MB 目录；仅登记 100） |
| 建成视图 | **193 张**（sqlite 表视图 172 + parquet 目录视图 21），**失败 0** |
| 验证 | **OK 191 · WARN 2 · 异常 0**（193 张） |
| 耗时 | sqlite 挂载 **4.4 s** / parquet 挂载 **54.5 s** / verify **24.9 s** / catalog **137.4 s** |
| 目录产物 | `catalog\catalog.json` 74,111 B / `catalog.md` 27,652 B / `index.html` 40,111 B |
| 跳过 | 非 sqlite/duckdb 的 `.db` **6 个**（`数据源软件\_testrun\14000\*.db` 占位文件，按文件头判定） |
| 端到端 | `python -m cnequity query --sql "select count(*) from local_dshq_cache_bars__daily_bar"` 走官方 CLI 查外来视图成功 |

已挂载的最大源：`dshq_cache_minute` **26.78 GB**、`dshq_pq_lake_factors_l1` 8.67 GB/11 文件、
`dshq_cache_bars` 8.5 GB、`dshq_pq_lake_factors_l2` 7.67 GB/4、`dshq_cache_tick` 3.98 GB。

## 4. ★可见性矩阵（重要：挂载 ≠ 到处可见）

| 通道 | 看得到挂载视图吗 | 原因（代码位置） |
| --- | --- | --- |
| `cne query --sql` | **能** | 同一个湖库，且 `ensure_duckdb_views` 不做 DROP |
| `lb.cmd query/show` | **能** | 本工具自己的连接 |
| `cne mcp`（run_sql） | **不能** | `cnequity/mcp_server/tools.py::_configure_sql_connection`：`allowed_directories=[curated,derived]` + `enable_external_access=false` + `autoload/autoinstall_known_extensions=false` + `lock_configuration=true` ⇒ `sqlite_scan` 与 root 外 parquet 全被拦 |
| `cne serve` 控制台（8790 实测） | **看不到** | 服务端**没有 ad-hoc SQL 端点**（只有 `/api/health|tiers|datasets|read/{d}|datasets/{d}/*|quality|runs|heatmap|ops/*`），「数据集」页只列 CNEquity **注册数据集** |

⇒ 要在控制台/ MCP 里看见，必须**按需落湖**（把选定表物化进 curated 层），那是另一件事，未做。

## 5. 已知限制（诚实清单）

### 5.1 两张 futures/option 视图不能 `SELECT *`（verify 记 WARN，不是 FAIL）

`local_dshq_cache_futures__futures_bars`（1,548,813 行）与 `…__option_bars`（11,722,524 行）：
`TypeMismatchException: Invalid type in column "exchange_code": expected float or integer, found "cu2601" of type "text"`。

根因：源库 `D:\华为家庭存储\DEEPSEEK\DSHQuant\data\cache\futures.db` 的这两张表**声明类型与实值不符** ——
`futures_bars.exchange_code/product/exchange/exchange_official`、
`option_bars.exchange_code/product/underlying_symbol/option_type/exchange/exchange_official` 在
`PRAGMA table_info` 里是 **REAL**，而 `typeof()` 全是 **text**（`cu2601`）。DuckDB 的 sqlite 扫描器**按声明类型**转换 ⇒ 报错。
（SQLite 动态类型 + python `sqlite3` 读不受影响 ⇒ DSHQuant 侧一直没暴露。）

**否定掉的 4 条修法（别再走）**：
① `SET sqlite_all_varchar=true` 只在**会话内**有效（`duckdb_settings()` 显示 scope=**LOCAL**；`SET GLOBAL` 后**新进程**再测 `typeof(close)` 仍是 DOUBLE）；
② `sqlite_scan` **不接受命名参数**（`Invalid named parameter "all_varchar"`）；
③ 兄弟库同法失败（已删）；
④ `ATTACH` **不持久**（重连后 `duckdb_databases()` 只剩 cnequity/system/temp）。

**两种可用写法**（都实测过）：
```powershell
.\lb.cmd query --sql "select symbol, trade_date, close from local_dshq_cache_futures__futures_bars limit 2"   # 显式列投影（下推跳过坏列）
.\lb.cmd query --all-varchar --sql "select symbol, exchange_code, exchange from local_dshq_cache_futures__option_bars limit 2"
```

### 5.2 其他

- 大 parquet 目录（5,560 / 5,874 文件）**首次查询**慢是正常（挂载本身只 54.5 s）。
- `union_by_name=true` ⇒ 同目录 schema 漂移按列名对齐，缺列为 NULL。
- 原文件被删/改名 ⇒ 视图查询报错（**这正是零拷贝的诚实代价**，不做静默兜底）。

## 6. 为什么**没有**登记进 `sources.yaml` / `dshquant_map.yaml` 的域

AGENTS.md 索引硬规则第 1 条针对「新增/扩展**数据资产**」。本工具**不落地任何 DSHQuant 资产、不取数、不写库**，
只建视图；把它登记成数据域会同时踩两个已存在的硬约定：

1. `dshquant_map.yaml` 的域会被 `Registry.load()` **并入** `self._domains`（`registry.py:190-196`），
   而 `tests/test_core.py::test_registry_loads_domains_and_sources`（第 70-73 行）要求
   **每个域至少有一条可走的链** —— 只有 map 没有 sources 的域 = **空链 ⇒ 测试红**。
2. 配上 `prefer: dshquant` 就必须给它一个 `writers`，而 writers 会被**一键更新**按 `dshquant_root` 解析并执行；
   本工具是**按需**的（`mount` 幂等但不应进日更链），登记进去等于让日更去跑一个「挂载器」——
   本仓对「把维护类脚本塞进取数链」有明确判例（`ensure_indexes.py` 抢占增量链、`minute_gap_fill.py` 演练饿死取数器）。

**因此**：登记落在本文件 + 改造完成记录索引表 + 数据边界第 48 条（规则 2 的通道），
并在两个配置文件的**注释区**留了可启用的说明块（注释不产生 Domain，零运行时影响）。
若将来确实要让它进一键更新，按下块启用即可（需同时给出真实相对路径与可跑的 writer）：

```yaml
# dshquant_map.yaml（示例，未启用）
#  - id: cnequity_local_bridge
#    name: CNEquity 本地数据零拷贝挂载（外部只读消费面）
#    cadence: on_demand
#    assets: [<相对 dshquant_root 的产物路径>]
#    writers: [<可被 runner 调用的相对脚本路径>]
#    notes: 见 DSHQuant/docs/CNEquity本地数据挂载_local_bridge_20261007.md
```

## 7. 复算命令（一次跑完，全部只读）

```powershell
cd D:\华为家庭存储\DEEPSEEK\CNEquity\local_bridge
.\lb.cmd init-manifest      # 176 源（sqlite 55 / parquet 121），跳过非库文件 6
.\lb.cmd mount --kind sqlite # 172 张视图 / 4.4 s
.\lb.cmd mount --kind parquet# 21 张视图 / 54.5 s
.\lb.cmd verify              # 视图 193 张：OK 191，WARN 2，异常 0
.\lb.cmd catalog             # catalog/ 三件产物
# 端到端（官方 CLI 可见性）
& "C:\Users\Administrator\AppData\Local\Programs\Python\Python313\python.exe" -B -X utf8 `
  -m cnequity query --config "D:\华为家庭存储\DEEPSEEK\CNEquity\demo-check\cnequity.demo.toml" `
  --sql "select count(*) from local_dshq_cache_bars__daily_bar"
```

## 8. 交付物清单

| 路径 | 说明 |
| --- | --- |
| `CNEquity\local_bridge\bridge.py` | 入口（sys.path 后调 `local_bridge.cli.main`） |
| `CNEquity\local_bridge\lb.cmd` | 便捷包装（写死全局 python 3.13） |
| `CNEquity\local_bridge\local_bridge\{manifest,scan,probe,lake,mount,report,cli}.py` | 扫描 / 探查 / 定位湖库 / 建删视图 / 目录 / CLI |
| `CNEquity\local_bridge\bridge.manifest.yaml` | 扫描产物（176 源 + target + skipped_non_db） |
| `CNEquity\local_bridge\catalog\{catalog.json,catalog.md,index.html}` | 视图目录（人读 + 机读） |
| `CNEquity\local_bridge\README.md` | 用法 + 实测数字 + 可见性矩阵 + 限制 |
| `CNEquity\local_bridge\logs_*.txt` | 每次运行的实测日志（含耗时） |

*记录：CNEquity 本地数据挂载作业 · 2026-10-07 ｜ 上游：rootSunc/CNEquity v0.14.1（Apache-2.0）*
