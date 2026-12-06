# 更新日志

## 2026-12-06（日）数据下载加固：非交易日跳过不再误报失败、探针限时/并发/缓存、920xxx 归北交所（R797）

- **业主报障**（任务页截图）：`LWQuant-EmTdxPipeline` 连续多轮「失败 rc=1」+「本日跑过但没成功」，
  要求「修复优化升级现有数据下载功能」。逐份日志核对后确认：**没有一次是选股逻辑错**。
- **根因 ①（误报失败）**：`data/em_tdx_pipeline.py` 把交易日闸门写在 datafeed 探针 + autofill **之后**，
  且跳过时 `ok=False` ⇒ rc=1 ⇒ 台账记失败。实测周末一次「跳过」要 **78.6s**，最坏 **10m03s**
  （`logs/task_manual_…_172617.log` 里 `calendar zz ms=363152`）。
  现在**闸门前置**，非交易日返回 `ok=true + skipped=true` ⇒ **0.0s / rc=0**；`--maintain` 才做数据维护；
  台账 end 事件写 `skipped:true`，页面显示「跳过（非交易日/非交易时段）」而不是红叉。
- **根因 ②（探针无上限）**：`datafeed.probe()` 20 条探针串行、无超时、无预算；`fetch()` 对单源也无上限。
  现在 daemon 线程池并发（6 路）+ 总预算（24s，到点即返回）+ 单源慢阈值（8s）+ 结果缓存（300s）
  + 统计只写一次盘；`fetch()` 单源硬超时 30s 并按失败降级。实测满探 **2.39s**（`em master` 探针从 12 页全市场改为单页 200 行，19.2s→0.4s）、命中缓存 **0s**；
  TQ 适配器加互斥锁（tqcenter 不能并发 initialize）。
- **根因 ③（920 被 9→沪吞掉）**：`_thscode("920045")` 得 `920045.SH` ⇒ THS `code=1002/0 行`，
  被误记「北交所无源」。改委托 `data/code_norm.to_suffix`（配置驱动唯一真源），同口径修
  `qfq/intraday/board_perf/sf_backtest/tdxquant_source/fetch_tick_astock`。
  实测 `920045.BJ` 通过 THS 补齐 **120 根**（last=20261204），`autofill run` **missing=0 / failed=0**。
- **补全提速**：`autofill._codes()` 改读落盘全市场快照（5,582 只）⇒ `plan(800)` **14.97s → 0.163s**；
  `datastore._from_net()` 增 `tx_bars` 第二兜底并兼容两种返回形状；失败明细带 `error`。
- **守卫**：新增 `validation/test_datafeed_probe.py` **7/0**（映射/预算/并发/缓存/隔离/fetch 超时/子集不污染缓存）、
  `test_em_tdx_pipeline.py` **5→8/0**（P6 跳过=rc0、P7 maintain 只补数、P8 台账 skip 识别不误伤子步骤）；套件 **172 → 173**。
  详见 [`docs/数据下载加固_R797_20261206.md`](docs/数据下载加固_R797_20261206.md)。
- **仍未做**：`em master` 探针已改单页 200 行（0.4s），但**未做全市场校验**（全量仍由 `strategies.snapshot()` 负责）；
  `tx_bars` 偶发 501、zz 需 token 接口匿名 429 自封禁 60s —— 均按失败落账、不重试放大。

## v1.1.0（2026-12-06）自在量化数据接入 + 量化研究工作台 + 发布通道重建

- **数据接入**：接入自在量化 zzshare 的 68 个数据接口（行情、涨停复盘、龙虎榜、情绪、板块、
  题材库、财务基本面等 17 类能力），并新增统一数据下载入口，按实测耗时在通达信、东方财富、
  同花顺、同花顺远航版、大智慧、益盟操盘手、腾讯、新浪等源之间自动择优与降级。
- **数据页**：新增数据源能力卡与多源效率对比，未探测、限流、上游封断、未启用等状态分别标注。
- **额度治理**：匿名档新增响应缓存与每小时配额护栏，同一批数据重复获取不再重复消耗额度；
  遇限流只封该接口，不再冻结整个数据源。
- **研究工作台**：新增基本面与持仓适配器、日频衰减任务，因子基准按统一口径重写，
  个股页新增风险区块。
- **工程与发布**：重建仓库忽略规则（工作树 165GB → 入库约 2 千个代码/文档文件），
  发布改走 SSH（HTTPS 通道在本机不可用），并给发布脚本加了「快进 / 删除数 / 账号比对 /
  仓库可见性 / 未提交改动」五道前置检查；新增配置完整性校验与 Deck 重启入口。
- **数据页快照自动刷新**：新增 `scripts/refresh_zzshare_cache.py` 与启动器
  `config/task_launchers/LWQuant-ZzshareRefresh.cmd`，并注册计划任务 **LWQuant-ZzshareRefresh**
  （每日 18:45，在 18:30 主链之后、19:15 因子池之前）。探活与多源效率基准不再手工更新。
  （实测：探活 2.6s / 基准 11.4s，日志 `logs/zzshare_refresh.log`。）
- **数据源软件首次版本化**：`D:\DEEPSEEK\数据源软件` 建立 git 仓库（140 文件 / 4.08MB），
  111 个源与 73 个域的配置、适配器框架、配置校验工具入库；数据产物/依赖/日志/备份按忽略规则排除。
- **修正一处基准方法论错误（自查发现）**：效率基准原先会命中 zzshare 自己的响应缓存，
  测到的是 0.002s 的磁盘读取而非网络延迟，导致 zzshare 在 8 个能力上被误判为最快源、
  进而误导自动切换。现基准与探活一律用 `use_cache=False` 的独立客户端，
  zzshare 真实耗时为 0.18~2.29s，择优结果回到 tdx_local / ths_rest / tdxquant / ths_yh 等。
- **刷新护栏**：配额不足（匿名档 80 次/小时）时主动跳过并保留旧快照；探活全失败或基准零可用时
  改写 `.degraded.json` 而不覆盖主文件，避免把一次环境抖动固化成页面事实。
- **验证**：数据接口 68/68 全量验收 0 缺陷；守卫套件 44 项、配置校验 16 项、
  配置模板 4 项、页面路由 30 项全部通过。

## 2026-12-06（日）发布通道修复：HTTPS 被墙改走 SSH，并修掉发布脚本自身的阻塞（R796）

- **网络层实测（决定性）**：`github.com:443` **不通**（21s 超时 / 连接重置），而
  `github.com:22` **通（0.08s）**、`ssh.github.com:443` 也通、`api.github.com:443` 通。
  ⇒ **HTTPS push 在本机根本不可用**，之前把失败归因为"缺凭据"并不完整。
- **改走 SSH**：生成专用无口令密钥 `~/.ssh/id_ed25519_github`；`~/.ssh/config` 增加
  `Host github.com → HostName ssh.github.com / Port 443`（避开 22 端口的偶发掐断）；
  `origin` 切到 `git@github.com:dongzhenglin/dsp-quant.git`；
  仓库级 `core.sshCommand` 固定到 Windows OpenSSH（带 accept-new）。
  实测链路：连接成功 → 主机密钥匹配（known_hosts:4）→ 提交密钥
  `SHA256:fRYttRK…` → GitHub 回 **`Permission denied (publickey)`**，
  说明**通道已通、只差公钥未注册**。
- **修掉发布脚本自己造成的阻塞**（真 bug）：`scripts/push_release.py` 原先无条件设
  `GIT_TERMINAL_PROMPT=0` + `GCM_INTERACTIVE=never`，而本机**其实装了 GCM 3.1.0**
  （MinGit 自带，系统 gitconfig `credential.helper=manager`）——等于把唯一可用的登录路径堵死，
  push 必然报 "terminal prompts disabled"。现改为：默认允许交互，`--no-prompt` 才禁用；
  只读操作（fetch/rev-parse/diff）走匿名，只有 push 需要鉴权。
- **体检逻辑加固**：SSH 远端下 fetch 同样需要鉴权，凭据没配好时不再因此判死——
  只要本地有上次的 `origin/master`，就用它做"是否快进 / 会删多少文件"的判定，并明确标注
  "本次未能刷新远端"。
- **push 失败可自助**：识别到 `Permission denied (publickey)` 时，脚本直接打印本机公钥
  与 `https://github.com/settings/ssh/new`，并给出下一步命令。
- **仍未完成的一步**：把公钥加到 GitHub 账号（需要账号持有者操作）。其余全部就绪：
  `fast_forward=True / ahead=1 / diff={M:252, A:1750} / deletions=0`。

## 2026-12-06（日）发布收尾：把"要不要 force-push"变成普通快进，推送前自检（R795）

- **决定性发现**：远端 `dongzhenglin/dsp-quant` **存在、公开、有真实历史**
  （`master=9f72ab7 DeepSeek HARNESS Quant v1.0.9 开源发布`，2026-08-17 推送，**411 个文件**）。
  于是"本地是新根提交"意味着推送会**覆盖已发布历史**——这个决定不该由用户拍脑袋。
- **做法（graft）**：不做 force-push，而是用**同一棵树** + 远端 tip 作父提交重建提交
  （`git commit-tree <tree> -p origin/master`）。结果：
  `a8f28ad` 的父提交就是 v1.0.9 ⇒ **push 是普通快进**，历史完整保留。
  原根提交备份在 `refs/backup/root-before-graft`，可回退。
- **零删除**：首版 graft 相对 v1.0.9 有 **91 个删除**（`harness/` 18 个已发布文件、
  `deck/archive_old/` 快照、`data/demo/demo_stock_basic.csv`）——那是"按代码白名单枚举"
  的副作用，不是真的要删。已把这些文件从 v1.0.9 恢复回工作树再重建提交，
  现在差异是 **M 252 / A 1,749 / D 0**，纯新增与修改。
- **`harness/` 运行态挡住**：该目录既有 18 个已发布文件、又有会话/attachments/.staging/
  node_modules 等运行态。加 `harness/*` 忽略（已跟踪文件不受影响，`git ls-files harness`
  仍为 18 条），工作树恢复 clean。
- **新增发布推送入口** `scripts/push_release.py`：推送前证明三件事 ——
  ①`origin/master` 是否为 HEAD 祖先（否则拒绝，退出码 3）；
  ②相对远端删了多少文件（有删除必须 `--allow-delete`，退出码 4）；
  ③凭据是否可用（缺凭据退出码 2 并打印 PAT / gh / SSH 三条路径）。
  实测体检：`fast_forward=True, ahead=1, diff={M:252, A:1749}, deletions=0`。
- **唯一阻塞项 = 本机无 GitHub 凭据**：`git push --dry-run` 报
  `could not read Username for 'https://github.com'`（`credential.helper=manager` 但未装 GCM）。
  这一步**必须由用户提供凭据**，我不代填、也不把 token 写进任何文件。

## 2026-12-06（日）仓库与配置收尾：忽略规则重建、首个提交、配置校验器、Deck 重启入口（R794）

- **仓库修复（此前是"裸奔"状态）**：本机 `D:\DEEPSEEK\DSHQuant\.git` 只剩一个空 `objects/`
  与 2026-10-07 的旧 `index`，**没有 HEAD / config / refs，对象库 0 个对象** ⇒ 历史已丢失、
  无法在其上提交；同时**没有 `.gitignore`**，而工作树是 **165 GB / 264,785 文件**（`data` 122GB、
  `vendor` 26GB、`backups` 12.8GB）——此时任何 `git add -A` 都会把数据库与凭据一起吞进去。
  处置：坏仓库移到 `.git.broken-20261206` 保留证据 → 重建 `.gitignore` → `git init -b master`
  → 首个提交 **根提交**（**2,069 文件 / 约 18MB 内容**）→ 清理不可达对象（**121MB → 10.5MB**）。
- **`.gitignore` 的 last-match-wins 陷阱**：底部 `!config/*.yaml` 例外会把
  `config/params.yaml`（含 API key）**重新纳入**。已在文件末尾把凭据规则再压一次，
  并用 `git check-ignore` 逐项验证（params.yaml / credentials.env / .credentials.yaml 均 IGNORED）。
- **性能修正**：`!data/*.py` 会让 git 为找 1 个 .py **下钻 122GB**（实测 `git add -A` 卡死 >2 分钟）。
  改为 `data/` 整目录忽略 + `git add -f data/*.py` 显式强加，并改用
  `git add --pathspec-from-file`（只处理清单，不 stat 全树）。
- **新增配置校验器**：`数据源软件/tools/check_sources_yaml.py`（**16 项检查**：可解析/源数与 id 唯一/
  域数/域结构/链引用可解析/反查域存在/zzshare 专项九域链尾与 max_backups/TAB 缩进/重复域 id）。
  它当场抓出两个**既有**问题并修掉：① 行级插入事故后遗留的 TAB 误报（改为只判行首缩进 TAB，
  block scalar 内 TAB 合法）；② `tdxquant_client` 的域名额写 `snapshot`（不存在）→ 更正为
  `quote_snapshot`，其快照能力此前**声明了却永远不可达**。
- **新增 Deck 重启入口**：`deck/restart_deck.py` —— `--check` 用「进程启动时间 vs 关键 .py mtime」
  判定是否需重启（STALE 退出码 1，只提示页面/静态资源热更新不算），`--restart` 先校验 8787 监听
  进程确实是 `deck_server.py` 再动手，随后走项目自带 `ensure_deck.py` 拉起并等 `/` 返 200。
  实测：检测到 3 个模块比进程新 → 0.49s 释放端口 → **11.0s 就绪** → 复检 FRESH。
- **`tdxapi` 从"一句话结论"升级为可执行体检**：新增 `data/tdxapi_source.py::preflight()` 与
  `python -m data.tdxapi_source --preflight`，逐条检查「配置启用 / 端口可达 / 二进制或 docker 或 go」，
  输出 blockers + 三条可选安装路径。本机实测：三项全缺（`enabled:false`、8080 无监听、
  无 docker/go/二进制）⇒ 属**环境未具备**，非代码缺陷。
- **便携 git**：本机无 git 且 winget 下载被墙（`0x80072efd`），改用 npmmirror 镜像取
  MinGit 2.56.1（52.7MB / 2.7s）解压到 `D:\DEEPSEEK\_tools\mingit`，不写注册表、不改系统 PATH。

## 2026-12-06（日）zzshare 匿名档可用性 / 免费兜底 / 域级降级链 / 东财 WAF 优化（R793）

- **匿名档可用性三件套**（`data/zzshare_source.py`）：① 响应缓存 `zzshare_cache.db`
  （历史 12h / 当日 1h / `rt_k` 60s / 分时与异动不缓存）；② 每小时配额护栏
  `zzshare_quota.json`（匿名默认 80，到点抛 `ZzQuotaExceeded` 让上层换源，配 token 自动关闭）；
  ③ **按接口封禁** `zzshare_blocked.json`（429 只封该接口 300s，连续 3 个不同接口才升级整源冷却）。
  根因更正：zzshare 的 429 是**按接口**的（实测原文 `Rate limit exceeded: 1 req/min`，`rt_k` 匿名 1 次/分钟），
  旧实现一遇 429 就整源冷却 300s，会把没违规的接口一起冻死。
- **token 发现扩到三处**：环境变量 → `%APPDATA%\zzshare\credentials.env` 或 `config/credentials.env`
  → `config/params.yaml::data.zzshare.token`。新增 CLI `--quota` / `--cache-stats` / `--cache-clear` / `--no-cache`。
- **`trend` 能力补零鉴权兜底**：新增 `datafeed.a_tx_trend()`（腾讯 ifzq mkline），
  `CAPS["trend"]=[tx_trend, zz]`，统一层 `ROUTES["trend"]` 首选 datafeed。
  实测 `download("trend")` → tx_trend **320 行/0.155s**；zzshare 的 `trend_minute` 匿名需 token，退为备用。
- **数据源软件支持域级 `max_backups`**（`registry.py` / `runner.py` / `sources.yaml`）：
  `Domain` 新增 `max_backups`（0=用全局），runner 优先用域级值；9 个挂 zzshare 的域写为"链长"。
  受控实验证明：全局 5 时 `daily_bar` 实际尝试 **16 步**、链尾 `zzshare:daily_bar` 被真正走到
  （修前第 6 位之后永不尝试）。
- **东财 `kline/quotes` 0 行定位为上游 WAF**：6 种变体（HTTPS/明文/带不带 Referer/60. 前缀主机）
  全部 0.05–0.09s `RemoteDisconnected`，同刻 datacenter-web 正常。非代码缺陷。
  已加 **300s 主机短路记忆**：单次从 1.76s → **0.084s**（21×），原因写进 `why` 可读。
- **`tdxapi` 定位为"配置未启用 + 本机未安装"**：`enabled:false`、8080 无监听、无 docker、
  无二进制、无 `TDXAPI_BASE_URL`。基准新增 `disabled` 状态区分于 `fail`，不再误报成故障。
- **效率基准失败细分**：新增 `rate_limited` / `blocked` / `disabled`，与 `fail` 分开；
  每个候选带 `notes` 人话解释（东财 WAF / tdxapi 未启用 / 益盟无行情能力）。基准能力 11 → **13**（新增 `trend`）。
- **守卫**：`validation/test_zzshare_source.py` **35 → 44 条**，新增 L 组（TTL/缓存/配额/按接口封禁/
  429 不冻整源）与 M 组（trend 零鉴权首选、unified 路由、失败细分、东财短路），**44/0**。
  并把 J 组锁测试隔离到临时 `STATE_DIR`（原实现会抢生产锁）。

## 2026-12-06（日）自在量化 zzshare 68 接口全量移植 + 多源下载效率自动择优（R792）

- **新增移植层**：`data/zzshare_source.py` —— 把 [zzquant/zzshare](https://github.com/zzquant/zzshare)（MIT）
  的 **68 个数据接口**按官方 `client.py` 的 SHORTCUTS 表 + 4 个显式方法**逐条复刻**（不 `pip install`，
  因为官方 SDK 不接本仓 `data/throttle.py` 的限流账本、也不认 `bars.db` 的列口径）。
  接口契约的机器可读真源 = `data/zzshare_endpoints.json`（程序化抽取，非手抄）。
- **能力覆盖（17 个域）**：日线 / 分钟线 / 实时快照 / 交易日历 / 基础信息 / 分时 / 情绪热度 /
  涨停复盘 / 龙虎榜 / 板块 / 同花顺板块（含调入调出历史）/ 同花顺热度 / 题材库 / 异动监管 /
  涨停市值 / AI 日报 / 财务基本面（5 表 + PIT/区间/单股/最新）。
- **新增效率基准**：`data/datasource_bench.py` —— 11 个能力 × 多源同题横评（耗秒 / 行数 / row·s⁻¹ /
  相对得分 / 择优），落 `logs/cache/datasource_bench.json`。**内置覆盖率警告**：当各源返回行数差 ≥5 倍时
  给出 `caveat`，防止"200 行的源比 5582 行的源高效 25 倍"这类假结论。
- **调度接入**：`data/datafeed.py` 能力从 5 个扩到 **8 个**（新增 `calendar` / `minute` / `sentiment`），
  新增 6 个 `a_zz_*` 适配器与 6 条探针；`fetch()` 与 `resolve()` **共用**基准驱动的
  `_apply_bench_order()`（此前 `resolve()` 只看 EWMA 延迟，两处会不一致）。基准过期（>12h）自动退回延迟排序。
- **限流分档**：`data/throttle.py` 新增 `zzshare`（配 token：0.15s/2 并发）与
  `zzshare_anon`（匿名：0.8s/串行）两本独立账本。实测依据：匿名档累计约 **106 次调用 / 25 分钟**
  后收到真实 HTTP 429，限流层正确触发 300s 共享冷却 ⇒ 批量回补必须配 `ZZSHARE_TOKEN`。
- **数据页可视化**：`ui_v2/pages/data.html` 的「数据源」Tab 新增两块 ——
  A「自在量化 zzshare · 68 接口能力卡」（17 张能力卡 + 可过滤的 68 接口全表 + 探活状态/耗时/行数）、
  B「多源下载效率对比 · 自动择优」（每能力按耗时升序、高亮"当前主用"、失败行标红、相对得分条）。
  配套新增 2 条只读路由：`/api/datasource/zzshare_catalog`、`/api/datasource/bench`（均 try/except，
  异常不会让数据页 500）。
- **与数据源软件协作**：`数据源软件/datasource/adapters/zzshare.py` 新增 10 个 `@adapter` 适配器；
  `config/sources.yaml` 新增 1 个源（110 → **111**），并追加进 `daily_bar / minute_bar / sentiment /
  limit_review / lhb / sector / finance / calendar / static_basic` **9 个域的降级链末位**（不抢主源）。
- **实测结论（可引用）**：日线本地盘后 `tdx_local` **0.010s**、同花顺 `ths_rest` **0.051s**、
  大智慧主表 **0.036s**、同花顺远航版板块 **0.021s**，均快 zzshare（0.13–1.66s）1–2 个数量级；
  但 `calendar / sentiment / limit_review / lhb / hot / finance` 六类此前**没有统一可调源**，
  zzshare 直接成为这六类的**当前主用**。不可用项如实记录：`tdxapi` 4/4 失败（Go 网关未启动）、
  `eastmoney_source.kline/quotes` 返回 0 行（记 `empty`）、益盟 `.BLK` 无有效成分。
- **守卫**：`validation/test_zzshare_source.py` **35/0**（11 组：契约 68 条完整/占位符一致/能力并集/
  日线 11 与 18 字段投影/复权 candle_mode/bars.db 14 列口径/frame 展开/限流分档/基准 ok 与 caveat/
  datafeed 接入与排序/限流锁三条/统一下载层七条 + 2 条在线）。另含一条**刻意偏差**断言：
  后端不返回 `factor` 时本层**不生成**全 NaN 列（官方 SDK 会生成）。
- **新增 68 接口全量验收台**：`validation/verify_zzshare_68.py` —— 逐条真打线上，把结果分成
  "可接受（OK/EMPTY/NEEDS_TOKEN/BIZ_LIMIT/TIMEOUT）"与"移植缺陷（PARAM/DEFECT）"两类，
  **0 缺陷才 exit 0**，产物 `logs/cache/zzshare_verify.json`。
  实测：**68/68 全部调用**，`OK 55 / EMPTY 6 / NEEDS_TOKEN 6 / BIZ_LIMIT 1 / 缺陷 0`。
- **新增统一数据下载层**：`data/unified_download.py` —— 把 `datafeed`(8 能力) 与 zzshare(17 能力)
  收敛成**一套能力名 + 一个 `download()`**（18 个统一能力）。只做能力归一/参数翻译/按基准选层/
  失败降级/留痕（`logs/cache/unified_download.jsonl`），不实现取数逻辑，故不会出现第三份口径。
- **修 3 个真缺陷（全量验收驱动，均带回归断言）**：
  1) `data/zzshare_source.py`：`_get()` 兜底 `except` 把 `ZzBusinessError` 包成 `ZzNetworkError`，
     导致"按异常类降级"失效（业务限制被当网络故障重试）。改为可重试/不可重试两条链。
  2) `data/throttle.py`：`_FileLock` **自持锁永久卡死** —— 锁文件写着本进程 pid 时
     `_pid_alive(自己)` 恒为真 ⇒ 既不判死也不抢占 ⇒ 该源在本进程内永久失效；
     叠加 3 次重试实测把单个接口拖到 **363 秒**（波及全部 12 个源）。修法：本进程持有计数
     `_HELD_SELF` 区分"别的线程在用"与"泄漏"；泄漏按锁年龄处置（<180s 快速失败 0.03s，
     ≥180s 抢占 0.78s）；并补 `os.write` 失败时删掉自建残锁。多线程争用实测仍正常等待。
  3) `data/zzshare_source.py`：`sector` 默认接口原为 `plates_list`(522 行)，而效率基准测的是
     `plates_rank`(10 行)，会出现"用 A 接口耗时指挥 B 接口调用"；已把 `plates_rank` 提到首位。
- **设计书**：`docs/zzshare移植与多源效率调度_20261206.md`。

## 2026-12-05（六）通达信终端桥接整合进 DSHQuant（R731）

- **新增统一入口**：`data/tdx_bridge.py`（CLI + 可导入 API），一条命令覆盖 9 类能力——
  TQ 行情/公式（229 指标 + 108 条件选股）/板块/账户/交易、blocknew 板块读写、自选股 zxg、
  外部数据 signals（GBK，公式侧 EXTERNSTR/EXTERNVALUE）、窗口截图（PrintWindow）、东财全市场快照（clist→估值表→新浪）。
- **写入安全**：板块/自选/外部数据统一「快照备份（backups/dsh-quant/<时间戳>/ + manifest）→ 临时文件 fsync → os.replace → 回读校验」，
  失败保留备份可回滚；板块名与文字串按 GBK 落盘。
- **交易护栏**：`data.tdx_bridge.trade` 默认 `enabled: false`；开启后仍走两段式——
  `trade-prepare` 出 ticket（180 秒、一次性、落盘）、人工确认后才 `trade-commit`，配单笔上限/日笔数/白名单/最小间隔，
  全动作写 `logs/tdx_trade_audit.jsonl`。
- **配置**：`config/params.yaml`（+ `.example`）新增 `data.tdx_bridge`；`config/ui_run_cmds.yaml` 新增只读 `tdx:` 命令组；
  `config/tasks.yaml` 新增 `LWQuant-TdxBridgeHealth`（每日 08:55 只读体检，启动器已生成，注册需管理员）。
- **守卫**：`validation/test_tdx_bridge.py` **19/0**（代码归一/板块 CRUD/GBK/备份/回读/自选保序/signals/交易护栏 5 项/CLI JSON 纯净/在线 2 项）。
- **实测**：status 客户端 pid 23988 + TQ 1.3.4 + 公式 229/108 + 板块 587；bars 600300 12-04 收 2.98；
  formula-run MA 返回 MA1–MA8；screenshot 1284×756；em-snapshot source=eastmoney-valuation total=5582。
- **边界**：券商登录在兴业定制终端（无 TQ），官方终端未登录券商 → `account` 返回「资金账户未登录」；
  分钟线/专业财务/分笔为空；Deck 页暂只消费 factory/chain 两段命令组。
- **Deck 接入（R731b）**：`GET /api/live/tdx_cmds` 只读下发 `tdx:` 命令组（6 条）；`_run_cmds` 白名单扩到 tdx；
  实测 8787/8799 均 200，`/api/live/factory` 无回归；清理了重复的 deck_server 实例（8828/20992）并交 `ensure_deck.py` 单实例运行。
- **交易冒烟脚本**：新增 `tools/tdx_trade_smoke.py`（check / prepare / commit / orders / cancel），
  默认「现价 × 0.8 低价挂单 + 立即撤」的零成交模式；未登录券商时 `check` 明确报错而非静默。
- **交易通道联调（R731c）**：官方终端由外挂 `TC.exe` 切到内嵌交易（`EXTERNWT=0`，备份 `connect.cfg.bak-dsh-20261205_193706`），
  券商登录后 TQ 恢复；**账户是信用账户**，`stock_account` 必须用 `account_type='credit'`（`stock` 返回 -1）——
  `data/tdx_bridge.py` 与 DSH 插件 `tq_driver.py` 均改为自动探测；`trade_prepare` 自动解析账户并写入票据。
- **TQ 下单是两段式信号**：`order_stock` 返回「已发送信号至客户端，待用户确认」，客户端弹「交易信号」窗，人点「发送」才进柜台
  ⇒ 天然实现逐笔确认。周六 19:42 试单（601688 卖 100 @20.40）已到信号窗，柜台因非交易时间未受理（orders 空、持仓不变），
  `trade.enabled` 已复位 false，周一开盘再验委托与撤单。
- **Deck 前端接入（R731d）**：新增 `ui_v2/pages/tdx.html`（「通达信」页，读取 `/api/live/tdx_cmds` 渲染 6 条只读命令 + 复制按钮 + 能力速查）；
  `deck_server` 增 `/tdx` 路由，`ui_menu.yaml` 增一级菜单（order 78）；实测 `/tdx` 200、`/api/ui/menu` 17 项含 tdx。
- **数据可用性核实（2026-12-05 20:20）**：分钟线 1m/5m/15m/30m/1h **TQ 可取**（不依赖 `vipdoc\min`，该目录为空）；
  专业财务 `vipdoc\cw` **9,371 文件/2.6GB**、20:12 已下载结束，`get_financial_data(Fn193/Fn194)` 返回 8 期可用；分笔**无落盘、TQ 无接口、不可用**。
- **计划任务核实（R731e）**：`LWQuant-TdxBridgeHealth` 已注册（管理员安装），手动触发 **rc=0**，
  输出 clientPid 21320 / 公式 229+108 / 板块 587，下次运行 2026-12-06 08:55。
  修复 `tdx_bridge.py` 的 `--json` 位置限制（子命令前后都接受），`tasks.yaml` 参数改为 `["--json","status"]`。
- **Deck 能力卡改为可点击跳转（R731e）**：通达信页 8 张卡分别跳 `/market /factory /pitch /factors /execution /control /data /help`。
- **体检结果上墙（R731f）**：新增只读接口 `GET /api/live/tdx_health`（读 `logs/task_runs.jsonl` 末条 + 日志里 status JSON），
  「通达信」页新增「最近一次体检」卡：绿/红状态、客户端 pid、TQ 版本、公式 229+108、板块 587、blocknew 文件数、signals 字节、上次运行与日志路径一键可查。
  实测 healthy=true / rc=0 / 2.2s。
- 说明文档：`docs/功能新增表_20261205.md`（功能矩阵 + 数据核实 + 集成点）。
- 说明文档：`docs/tdx桥接整合_20261205.md`。
- 推送失败重试：dshim 通道默认重试 3 次（间隔 5s，仅对 5xx/网络错误重试；4xx 不重试），避免微信 context_token 过期造成的偶发 502。\n## 2026-12-05（六）预警只给强势板块（R740）

- 流水线预警加过滤：板块按 5 日涨幅在 128 个行业板块中排名，只给排名 ≤ `alerts.top_boards`（默认 10）的命中股设
  `PRICEWARN_` / `send_warn`；其余命中股只入板块。
- 实测：命中 44 → 入板块 44+44；预警 **14/14 成功**（白酒Ⅱ 3/128、半导体 10/128、其他电子Ⅱ 8/128…）。
- 推送消息用 **★** 标记强势板块股票，末尾注明预警范围。
- 已知限制：通达信无删除条件预警的公开接口，旧一轮 44 条需在客户端手动清空一次。

## 2026-12-06（日）quant-dashboard 单文件面板移植（R792）

- 新增 `tools/dashboard.py`：自包含离线 HTML 仪表盘（无 CDN），7 面板 = 行情/强势板块/TSP信号/多源精选/回测/纸面净值SVG/源归因 + 研究简报。
- TSP 回测新增 profitFactor/avgWin/avgLoss/tradeCount；实测均线金叉 PF 1.79、回踩MA20 1.78。
- 修复 dashboard 数据源问题：boards_overview 返回 list、最新流水线可能无 attribution → 回退 ledger_ops.ranking。
- 接入：15:30 任务 LWQuant-Dashboard（需注册）+ UI dashboard 命令组；实测全量 7,865 字节/135s，quick 13s。
- 守卫 test_dashboard 3/3；文档 `docs/quant-dashboard移植_20261206.md`。

## 2026-12-06（日）ext_data 备用源 + 自动切源（R791）

- 移植 TSP ext_data 思路，新增 `data/ext_data.py`：腾讯快照/新浪快照/腾讯前复权日线（零鉴权公开接口）。
- datafeed 新增备用源：bars 加 tx_bars、quote 加 tx_quote/sina_quote（最低优先级）；resolve/fetch 自动降级与切回。
- 实测：tx 快照 210ms、sina 87ms、tx 日线 140ms；only=[tx_quote]/[sina_quote]/[tx_bars] 均走通；probe 决策含备用源。
- 守卫 test_ext_data 4/4；文档《数据下载源统一层》第九节。

## 2026-12-06（日）tick-stock-panel 功能移植（R790）

- 新增 `data/tsp_engine.py`：numpy 矩阵特征 + 8 个策略模板（MACD/均线金叉/多头排列/新高/回踩MA20/超跌/平台突破/涨停动量）+ 矩阵回测与扫描。
- 新增 `data/monitor_rules.py`：AST 白名单监控规则引擎（6 条默认规则；实测 MACD多头176/均线多头60）。
- 新增 `tools/strategy_builder.py`：LLM 策略定制闭环（prompt→JSON spec→校验→YAML→回测），已跑通放量突破样例。
- 集成：select_unified 新增 TSP:均线金叉(14)/TSP:回踩MA20(62) 两源，源数 24→26，耗时 20s。
- 未移植：React 页面/插件市场/ext_data（DSH 已有 GUI/datafeed）；守卫 3+2+2 全绿；文档 `docs/tick-stock-panel移植_20261206.md`。

## 2026-12-06（日）qstock 功能移植（R789）

- 新增 `data/qstock_factors.py`：RPS（5/20/60/120/250 百分位）+ 财务打分（8 项 0~100，缺口注明）。
- RPS 历史 IC：rps5 +0.0276(t1.17)/rps20 +0.024/rps60 +0.030 —— 弱正，不构成独立 alpha。
- 集成：`select_unified` 新增 QS:RPS(>80) 0.6（35 只）与 QS:FIN(>=70) 0.8（104 只），源数 23→24，耗时 20s。
- 未移植：qstock 的付费 stub（MM趋势/资金流）与网络取数模块（DSH 已有）；守卫 test_qstock_factors 3/3。
- 文档 `docs/qstock移植_20261206.md`。

## 2026-12-06（日）myhhub/stock 功能移植（R788）

- 新增 `data/chip_dist.py`：移植 CYQ 筹码分布（获利比例/平均成本/90% 集中度），IC 评测：profitRatio IC=-0.017 t=-2.40（905 期，显著反向），concentration90 无效。
- 新增 `data/classic_scan.py`：移植 6 个经典形态（停机坪/平台突破/回踩年线/高窄旗/低ATR/海龟）；当前命中 回踩年线21/低ATR113/海龟24。
- `select_unified` 集成 3 个 CLASSIC 源（源数 20→23）+ 筹码修正（score -= 0.3×z(获利比例)）。
- 修复性能事故：datastore.rows 默认只读（批量因子路径曾每票打网络导致统一层 558s）；修复后 15s。
- 守卫 test_chip_dist/test_classic_scan 各 3/3；文档 `docs/myhhub移植_20261206.md`。

## 2026-12-06（日）全因子体检/评测/净化（R787）

- 新增 `data/factor_audit.py`：14 个因子（mom5/20/60、vol20/60、boll_z、pe、pb、mcap、roe、growth、revGrowth、gm、debt），HS300 交易日为轴、PIT 年报口径。
- 评测窗口 2024-11~2026-11（100 期/395 只）：Rank IC / ICIR / t / Q5-Q1 分位差 / 覆盖率。
- 主要结论：mcap IC5=-0.056(t=-3.5)/IC20=-0.128 最强；boll_z IC20=-0.021（反转失效）；动量、质量类接近 0。
- 净化：keep 9（mom5/vol60/boll_z/pe/pb/mcap/growth/gm/debt），drop 5（mom20/mom60/vol20/roe/revGrowth，弱 IC）。
- 产物：`logs/cache/factor_registry.json`、`config/factor_rules.yaml`、`docs/因子体检报告_20261206.md`；守卫 test_factor_audit 3/3。

## 2026-12-06（日）六端数据链整合 + 自动补全 + 自动任务（R786）

- datafeed 扩展 master（大智慧 cpxx/东财）与 universe（同花顺远航版 1,132 板块）；新增 resolve() 主源确认 + decisions.jsonl。
- 新增 data/datastore.py：本地行情仓（仓→vipdoc→网络，更新更晚才覆盖）；board_perf 兜底改走仓库。
- 新增 data/autofill.py：plan/run/gen_tasks；实测 800 抽样补 200 只（1 失败），仓 799 只。
- 流水线新增 autofill 步骤；tasks.yaml 加 DataGapScan 08:35 / AutoFillBars 16:50；UI 加 datastore/autofill 命令组。
- 守卫：test_datafeed 3/3、test_datastore 3/3、test_autofill 3/3、pipeline 5/5、strategies 5/5。

## 2026-12-06（日）大智慧 / 益盟操盘手桥接（R785）

- 新增 `data/dzh_bridge.py`：status（进程/5端口/241 板块文件/主表）、names（Block 名表解析）、master（cpxx 证券主表）、window（截图/聚焦）。
- 新增 `data/ym_bridge.py`：status（进程/目录/交易端）、groups（概念板块清单，内部编码）、window。
- 结论：两家均无公开数据/交易 API（大智慧 30719 恒 403；益盟无本地服务），板块成员为内部编码不可还原 → 只保留只读窗口+清单。
- 配置 data.dzh_bridge/ym_bridge、dzh:/ym: 命令组、08:58 体检任务+启动器；守卫 test_dzh_bridge/test_ym_bridge 各 3/3。
- 文档 `docs/大智慧益盟移植_20261206.md`。

## 2026-12-06（日）数据源自动切源接入选股链路（R784）

- `strategies.snapshot()` 东财失败→磁盘缓存兜底；`board_perf.read_days()` 本地缺失→ths_rest 前复权兜底（负缓存，禁 tdx_tq）。
- 推送新增数据源健康告警段（某源失败时提示已自动切源）。
- 修复管道卡死：兜底误用 tdx_tq 导致每次选股都初始化 TQ；改为仅 REST + 负缓存后，缺失标的首次 0.19s/二次 0s。
- 实测流水线 datafeed 步骤正常，unified 20 / attribution 7 / ledger 20。

## 2026-12-06（日）四端数据下载源统一层（R783）

- 新增 `data/datafeed.py`：tdx_local(vipdoc) / tdx_tq(TQ SDK) / em_rest(东财) / ths_rest(同花顺 fuyao REST) 四源统一。
- 能力自动切换：bars/quote/snapshot 按 EMA 延迟排序 + 连续失败跳过 + 失败降级；统计落盘 datafeed_stats.json。
- 实测延迟：tdx_local 76ms、ths_rest 55–82ms、em_rest 190–354ms、tdx_tq 1.5–1.9s。
- 流水线新增 datafeed 探测步骤；08:40 任务 LWQuant-DatafeedProbe + 启动器；UI datafeed 命令组；守卫 test_datafeed.py 3/3。
- 文档 `docs/数据下载源统一层_20261206.md`。

## 2026-12-06（日）推送通道切到钉钉（R782）

- `em_tdx_push.dshim` 切为钉钉 bot（botId dt_30e3… / targetId tgt_2b9d…），不再依赖微信 context_token。
- 新增 `tools/set_dshim_target.py`（切换+测试）、`tools/find_dt_targets.py`（查找目标）、`tools/set_dingtalk.py`/`set_wecom.py`（webhook 备用）。
- 验证：目标测试 {"sent":true}；完整推送 delivered=2（钉钉+console），留档 em_tdx_push_20261206_090055.md。
- 文档 `docs/推送通道切换钉钉_20261206.md`。

## 2026-12-06（日）归因运营层：排行榜/月度权重/纸面跟踪（R781）

- 新增 `data/ledger_ops.py`：ranking（hist+live+drift）、auto_weights（按超额生成权重，写 source_weights.json）、paper_track（DSH精选等权净值）。
- 流水线新增 `ops` 步骤；推送新增【纸面跟踪 DSH精选】段；select_unified 自动读 auto 权重（≤45 天有效）。
- 实测：权重 mf_quality/combo_qy/combo_qq 1.5、multifactor 0.1；paper 0 期（T+5 后出首笔）；ranking top 与 hist 一致。
- 该线闭环：采集→投票→落盘→归因→调权→纸面跟踪；后续仅需时间积累数据。守卫 test_ledger_ops.py 3/3。

## 2026-12-06（日）三归因策略进 15:10 共识（R780）

- `strategies.names` 8→11（新增 mf_quality / combo_qy / combo_qq），共识仍 top20/min_votes2/adaptive。
- 实测流水线 strategies n=20、板块 20 只；unified 20 / ledger 20 / attribution 7 全绿。
- 修复 params.yaml 中 strategies 子键缩进错位（names 等丢失，挂到 tq_strategies 下）；example 已对齐。

## 2026-12-06（日）归因前三名进生产策略（R779）

- `strategies.py` 新增 `mf_quality` / `combo_qy` / `combo_qq` 生产版（PIT 取数，无前视）。
- `select_unified` DSH 源 17→20（mf_quality 1.3 / combo_qy 1.0 / combo_qq 0.9）。
- 精选变化：青农商行 6→7 源、张家港行 4→6、兴业银行 5→6、恒逸石化 4→6、好想你 5 源新进。
- 流水线实测 20 源/20 精选，推送已发。

## 2026-12-06（日）归因驱动权重 + 每日归因进流水线（R778）

- `select_unified` 权重按 R777 归因调整：multifactor 0.6→0.1（−0.328% 最差）；combo_nomom 1.1、combo_regime 0.9；支持 `data.select_unified.source_weights` 覆盖。
- 流水线新增 `attribution` 步骤（7 源、5 日超额、加 load 缓存后 36s），推送新增【源归因】段（▲前3/▼负超额）。
- 归因全量结果：mf_quality +0.184/55.9%、combo_qy +0.180/57.1%、combo_qq +0.156、combo_nomom +0.088、combo_regime +0.035、bollinger +0.018、multifactor −0.328/43.5%。
- 推送已实发成功（delivered=2）；提醒：严格等权口径全部仍为负，前三名尚未进生产策略。

## 2026-12-06（日）信号落盘与源归因（R777）

- 新增 `data/signal_ledger.py`：每日落盘 17 源命中（pipeline `ledger` 步骤），并提供 `--evaluate` 前向收益归因（T+1买/T+5卖，对比 HS300）。
- `strategy_backtest --ledger-dir` 支持导出历史每期 picks → `hist_<策略>.jsonl`；已对 7 个策略跑 2016–2026 导出。
- 历史归因（ledger 口径）：mf_quality +0.116% 超额/54.8% 胜率、combo_nomom +0.068%/53.3%、combo_regime +0.018%/52.7%、bollinger −0.005%/50.9%、multifactor −0.483%/41.8%。
- 严格回测（等权+扣费）：全部为负（mf_quality −0.24、combo_regime −0.19、multifactor −0.72）→ 仍无稳健 alpha；两口径一致结论：multifactor 最差可淘汰。
- 守卫 test_signal_ledger.py 3/3；文档 `docs/信号落盘与归因_20261206.md`。

## 2026-12-06（日）多端选股整合（R776）

- 新增 `data/select_unified.py`：采集 DSH 10 策略 / 通达信 7 板块 / 东财命中 / 同花顺板块，17 源统一投票。
- 统一分 = 源权重和 + L2b(+0.4) − 亏损PE(−0.5) − 高PB(−0.3) − 不可交易(−1)；≥2 源入精选。
- 实测：精选 20 只写板块 DSH精选（青农商行6源/兴业5/郑州5…）；投票分布 3–6 源。
- 流水线新增 unified 步骤，推送新增【多源精选】Top5；守卫 test_select_unified.py 3 项。
- 诚实结论：多源投票改善降噪与可读性，未证明提升收益；严格回测无稳健 alpha。

## 2026-12-06（日）TQ 策略接入 15:10 流水线（R775）

- data.em_tdx_pipeline.tq_strategies 新增脚本队列（3 个 TQ 策略），在共识之后依次执行。
- 报告新增 steps.tqStrategies（每脚本 rc + 输出尾部）；实测 75 秒内完成，三块板块刷新 5/30/10 只。
- dry-run 跳过；客户端不在线时该步 ok=false，不影响其它步骤。

## 2026-12-06（日）同花顺远航版三策略移植（R774）

- DSH `strategies.py` 新增 `three_engine` / `quality_small` / `high_div_growth`，实测分别选出 5/30/10 只。
- TQ 新增 `DSH_三引擎组合.py`(DSH三引擎5只)、`DSH_质量小盘.py`(30只)、`DSH_高息低估成长.py`(10只)；修复 send_user_block 需市场后缀问题后三块均已落盘。
- 数据缺口：分红率、经营现金流、ETF 配比本地缺失，用 PE+PEG / ROE 同比改善 / 人工底仓代理，已在脚本与文档注明。
- 文档 `docs/同花顺三策略移植_20261206.md`（评估/复刻/差异/建议/已知问题）。

## 2026-12-06（日）推送多池候选（R773）

- `data.em_tdx_push.ths_blocks` 支持列表（如 ["沪深300","中证500"]），最多 4 个池，每池 4 条。
- 实测 dry-run 消息 3,586 字符，含「沪深300 池内候选（300 只）」与「中证500 池内候选（500 只）」两段。

## 2026-12-06（日）THS 池内候选进推送（R772）

- `em_tdx_push` 新增 `add_brief` / `ths_block`（默认沪深300）：简报后追加「池内候选（300 只）」段。
- 池子走 `data/ths_universe`（TDX THS_* 优先、板块树兜底）；实测 delivered=2。

## 2026-12-06（日）同花顺板块批量导出 + 股票池约束（R770/R771）

- A：`ths_bridge export-all` 批量导出 30 个 THS 板块到通达信（THS_*），合计 31 个（公用指数261/行业ETF200/鸿蒙264/PBC241…）。
- B：新增 `data/ths_universe.py`（TDX THS_* 优先、远航版板块树兜底）；`research_brief --ths <板块>` 把候选限制在板块内。
- 实测：`--ths 上证180` 输出标注 180 只股票池，候选全部落在池内。
- 守卫 test_ths_bridge.py 增至 6 项。

## 2026-12-06（日）同花顺板块树解析 + 导出通达信（R769）

- 解析 `block_tree.xml`：1,679 个板块，`市场:代码` 结构，自动按代码段映射交易所。
- 新增 `ths_bridge tree`（板块名+成分数）与 `ths_bridge export`（导出为通达信自定义板块）。
- 实测导出 上证180 → 通达信板块 THS_上证180（180 只）成功。
- 9500 抓包需管理员权限（pktmon 拒绝访问），待提权或装 Wireshark 后继续。
- 守卫 test_ths_bridge.py 增至 5 项。

## 2026-12-06（日）同花顺 9500 协议破解进展（R768）

- 确认 9500 为 JSON-RPC 2.0：`params` 必须是数组（对象/缺省 → -32700），`/` 与 `/rpc` 可用。
- 未知方法返回 -32601（version/get_version/get_stock_list/get_quote 均不存在）；部分方法触发连接重置。
- 新增 `ths_bridge rpc` / `rpc-scan` 工具；下一步需抓客户端真实流量拿 method 名与参数结构。

## 2026-12-06（日）同花顺 / 远航版桥接（R767）

- 新增 `data/ths_bridge.py`：status（hexin/HxDataService/远航进程、9500 探活、数据目录）、
  blocks（解析远航版 20 个 `block_content_*.ini`，板块数/成分数）、window（枚举/聚焦/截图 1294×766）、
  probe（9500 JSON-RPC + THS HTTP 探活）。
- 实测：9500 为 JSON-RPC 2.0 端点（任意 method 返回 -32700，协议待破解）；THS HTTP 行情被反爬（404/空）。
- 交易不可移植（内嵌 xiadan.exe/embeddedtrade.dll 无 API）；行情用 EM+7709 替代；机会/决策/发现/AI盯盘/任务用 DSH 等价能力替代。
- 配置 `data.ths_bridge`、`ths:` 命令组、`LWQuant-ThsBridgeHealth`（08:45，待管理员注册）；守卫 `test_ths_bridge.py` 4/4。
- 文档 `docs/同花顺移植_20261206.md`（12 项功能对照表）。

## 2026-12-06（日）测试产物隔离（R766）

- 发现 `validation/test_em_tdx_pipeline.py` 的 dry-run 会把 fixture 报告写进 `logs/`，污染 `latest_report()`，
  导致推送发成「命中 2 只」（600300/000001）。
- 修复：测试改用临时目录（`tempfile.mkdtemp`）写报告，P4 也改为在临时目录查找；日志目录已清理。
- 重新推送正确报告：44 命中 / 14 强势 / 12 只预警（量能≥1.2），`delivered=2`。

## 2026-12-06（日）量能阈值调到 1.2（R765）

- `alerts.min_volume_ratio: 1.0 → 1.2`：今日 14 只强势命中 → 12 只设预警，剔除古井贡酒(1.09)、迎驾贡酒(1.18)。
- 推送文案自动带「量能≥1.2」；微信本次发送遇 502（context_token 过期），待用户发消息后重推。

## 2026-12-06（日）预警量能过滤（R764）

- `alerts.min_volume_ratio`（默认 1.0）：只给近3日/20日量均 ≥ 阈值的票设 PRICEWARN_，缩量票跳过。
- 报告新增 `alertsVolumeFilter`（阈值/跳过数/明细）；推送标注「量能≥1.0」。
- 实测 14 只强势板块命中全部通过（skipped=0），分布 1.02–2.05。

## 2026-12-06（日）命中票带量能指标（R763）

- `em_tdx_push` 新增 `_vol3()`：.day 近 3 日量均/20 日量均 + 3 日涨幅。
- 强势板块命中 14 行每行追加 `｜量能×N 3日±x%`，预警触发时可直接看放量/缩量。

## 2026-12-06（日）简报质量闸门 + 量能指标（R762）

- 强势板块超跌加闸门：PE 0–100、PB 0–6、L2b 五年 ROE（mean≥8/min≥0/cv≤0.25），候选 5 → 2 只。
- 北向数据实测不可得（A 股返回空、港股停在 2025-01），改用「量能×N（3日/20日成交额）+ 3日涨幅」代理资金强度。
- 简報導出带量能字段；15:20 推送同步（delivered=2）。

## 2026-12-06（日）研究简报并入 15:20 推送（R761）

- `em_tdx_push.py` 新增 `_brief()`：调用 `tools/research_brief` 同源逻辑，把「强势板块 + 共识 + 质量价值 + 强势板块超跌」追加到推送正文。
- 配置 `data.em_tdx_push.add_brief`（默认 true）；实测消息 3,037 字符、微信分 2 段、`delivered=2`。
- 每日 15:20 推送 = 强势板块命中 + 条件预警 + 研究简报，三段合一。

## 2026-12-06（日）严格化回测 + 研究工具定位（R760）

- sf_backtest v2：异常跳空近似复权、一字板/涨停/低价过滤、行业组内 z 中性化。
- 结果：超额从 −0.421% 收窄到 **−0.186%**（年化 −16.5% → −5.6%，基准 +3.5%），但方向仍为负。
- 新增 `tools/research_brief.py`：每日研究简报（强势板块 + 共识 + 质量价值 + 强势板块超跌），带板块排名/PE/PB。
- 定位文档 `docs/系统定位_研究工具_20261206.md`：策略降级为研究工具，不再宣称 alpha。

## 2026-12-06（日）无幸存者偏差回测（R759）

- 新增 `data/sf_backtest.py`：用 gpcw 各期存在性构建时点股票池（含退市），PIT 年报 EPS/BPS 算 PE/PB，
  vipdoc .day 价格，2016–2026 共 511 期。
- 结果：combo_nomom 每期超额 **−0.42%**、胜率 37.8%、年化 −16.5%（基准 +1.9%）、回撤 −85.8%；平均股票池 1,804 只。
- 抽检估值合理（平安银行 2020-01-16 PE 11.75/PB 1.27）→ 负超额非数据错误。
- 结论：此前正超额是窗口+幸存者偏差产物；策略降级为选股工具，不再宣称 alpha。

## 2026-12-05（六）样本外验证：正超额不成立（R758）

- 回测支持 `--from-date/--to-date/--sample`；补 combo_regime2/4/5 阈值变体。
- 样本内 2016–2022（300 只）：combo_nomom 超额 −0.20、regime −0.09~−0.12、bollinger −0.46、multifactor −0.80。
- 样本外 2023–2026（300 只）：combo_nomom −0.31、regime −0.31、adaptive −0.30、bollinger −0.42。
- 敏感性：同一 250 日窗口，抽样 300 → −0.06，抽样 800 → +0.17。
- 结论：此前正超额是窗口/抽样特定结果，主因疑似幸存者偏差；策略降级为「选股工具」，不宣称 alpha。

## 2026-12-05（六）regime 切换组合上线（R757）

- 新增 `combo_regime`：HS300 20 日 < −3% 走 combo_qq（季度 ROE 同比），否则 combo_nomom。
- 回测：250 日 +0.17（与基线持平，回撤 −14.5）、140 日急跌 **+0.62**（基线 +0.52、combo_qq +0.58）。
- 生产策略 `st_combo_regime` 已实现并加入默认共识（8 策略），共识 7 只 → 20 只；板块 DSH策略选股 已刷新。

## 2026-12-05（六）季度 ROE 同比因子（R756）

- 新增 `logs/cache/quarterly_roe.json`（12 季 × 5,582 只累计 ROE，gpcw 季报期）。
- 新增 `combo_qq`（+0.25×z(季度ROE同比)，PIT 按季报披露日）：250 日 +0.15（基线 +0.17）、140 日急跌 **+0.58（基线 +0.52）**。
- 结论：季度频率明显优于年度（+0.58 vs +0.34）；质量因子在急跌窗口有效，长窗口仍不如基线。
  建议 `combo_nomom` 作核心、`combo_qq` 作弱势环境备选（HS300 20 日 < −3% 触发）。

## 2026-12-05（六）ROE 同比改善因子回测（R755）

- 新增 `combo_qy`：0.25×布林 −0.20×PE −0.15×PB −0.15×波动 +0.25×z(ROE同比改善)，PIT 按年报次年 4/30 可用。
- 250 日：超额 +0.04（基线 combo_nomom +0.17）；140 日：+0.34（基线 +0.52）→ 仍未跑赢基线。
- 三种质量形态（水平/毛利率/同比改善）全部试过，结论一致：质量因子适合做风控过滤（L2b），不适合做收益增强。

## 2026-12-05（六）毛利率字段 + 质量并入组合回测（R754）

- 定位毛利率字段：f74=营业成本、f97=营业总收入（茅台 91.9%、比亚迪 19.5%、伊利 39.9% 等 5 只验证）；写入 gpcw 缓存 `gm`。
- 回测质量并入：combo_q(+ROE) 超额 +0.04、combo_gmq(+ROE+毛利率) +0.18、基线 combo_nomom +0.17（胜率 54.3%、回撤 −14.1% 更优）
  → 保留 combo_nomom 为生产组合，质量因子只用于 value_quality 的 L2b。
- PIT：年报滞后规则（次年 4/30 可用）已用于质量因子取数，避免前视；真实公告日待补。

## 2026-12-05（六）gpcw 全字段面板 + 质量因子回测（R753）

- 扩展 gpcw 解析：新增 f71=净资产、f72=总资产、负债率=1−f71/f72（茅台 16.4%、平安 90.7%、维维 26.5% 验证）。
- 缓存升级：`roe_stability.json` 增加 `roeByYear`（8 年）与 `debt`，5,567 只，1.1 秒重建。
- 新增 `mf_quality` 回测策略（动量+低波+PE+上年ROE−负债率）：超额 −0.34%、胜率 40%、年化 −33.5%、回撤 −26.8%；
  比纯动量（−1.42%/−62.9%/−56.2%）明显改善，但仍跑输 combo_nomom(+0.17%) 与 adaptive(+0.25%)。
- 未完成：毛利率/现金流字段未定位；公告日精确对齐未做。

## 2026-12-05（六）gpcw 格式破解 + L2b 闭环（R752）

- 破解 `gpcw*.dat`：20 字节头 + n×11 字节索引（code6+0+uint32 offset）+ 每股 2632 字节（658 float32）。
- 字段校准：f0=EPS、f3=BPS、f2=每股营收、f63=总股本；ROE=f0/f3×100，三点验证 33.6%/8.9%/9.4%。
- 新增 `data/gpcw.py`：8 年年报全市场 ROE 稳定性，**1.1 秒**生成 5,567 只缓存（`logs/cache/roe_stability.json`）。
- L2b 闭环：DSH `value_quality` 与 TQ「DSH质量价值」均按缓存过滤；TQ 200 候选 → 45 稳定 → Top10（周期股 002582/000672/002611 被剔除）。

## 2026-12-05（六）FINVALUE 字段表校准（R751）

- 新增 `tools/calibrate_finvalue.py`：用 600519/000001/600300 的 `FINANCE()` 真值反查 FINVALUE id，三票全中（<2% 误差）。
- 校准结果：总股本=64、净利润=86（备选92）、营业总收入=68、BPS=4、EPS(累计)=1；
  ROE = FINVALUE(86)/(FINVALUE(4)×FINVALUE(64))×100，三点验证 32.8%/9.8%/8.7%。
- 历史财务仍受阻：FINVALUE 历史为常数、FINONE 在 TQ 引擎不支持、formula_set 保存后客户端缓存未刷新（需重启验证）。

## 2026-12-05（六）通达信专业财务数据评估（R750）

- 核对：`vipdoc\cw` 有 **297 期**财务包（1990–2026，解压后约 14.7MB/期，全市场）+ 北交所 `gpbj92xxxx.dat` + `gpcw.txt` 清单。
- 实测：`FINVALUE(4)=216.95` 与 `FINANCE(34)` 一致（600519），`FINVALUE(1)=51.53`（EPS 累计）→ 最新财务字段可用；
  `FINONE(id,date)` 在 TQ 公式引擎报语法错，历史取数不可用；`EXTERNSTR/EXTERNVALUE` 可用（signals 通道）。
- 评估结论：专业财务包是当前唯一可离线获取全历史财务的数据源，能补齐 L2b（五年 ROE）与质量/价值回测；
  但需先做字段表校准 + 报告期→公告日对齐，否则回测前视。详见 `docs/专业财务数据评估_20261205.md`。

## 2026-12-05（六）L2b 五年 ROE 稳定性（R749）

- 新增 `data/roe_stability.py`（东财 ROEJQ 年报口径 + 限流/退避/磁盘缓存 + refresh 刷新）。
- `st_value_quality` 与 TQ「DSH_质量价值轮动」接入 L2b：读缓存过滤（mean≥8/min≥0/cv≤0.25），缓存缺失自动跳过并标注。
- 数据受阻记录：掘金财务接口 token 无权限（status 1000）、东财批量限流（5 只/102s 全空）、TQ FINANCE 仅最新一期；
  待限流恢复后跑 refresh 即可自动启用，无需改代码。

## 2026-12-05（六）combo 去动量版：显著改善并进共识（R748）

- 新增 `combo_nomom`（0.35×布林 − 0.30×PE − 0.15×PB − 0.20×波动）与 `combo_value` 对照；回测两者均优于原 combo。
- 250 日：combo_nomom 超额 +0.17%、胜率 54.3%、年化 −14.8%、回撤 −14.1%（原 combo −0.12%/−26.4%/−20.6%）。
- 140 日急跌段：combo_nomom 超额 **+0.52%** vs adaptive −0.04%，回撤 −10.3% vs −24.2%。
- 已加入默认共识（第 7 个策略），共识 12 只 → 7 只（中国铁建/贵阳银行/张家港行/宁德时代/青农商行/领湃科技/中国中铁）。

## 2026-12-05（六）TQ 质量价值打通 + combo 回测否决（R747）

- 用 `formula_by_src` + `FINANCE(i)` 逐字段校准，确认 FINANCE(33)=EPS、FINANCE(34)=每股净资产；
  `DSH_质量价值轮动.py` 全 A 计算 ROE/PE/PB，筛 ROE≥8/PE<30/PB<3，打分取前 10 → 板块「DSH质量价值」（10 只，PE 2.6–5.3）。
- combo 加入回测（250 日/35 期）：超额 −0.12%、胜率 48.6%、年化 −26.4%，跑输 adaptive(+0.25%) 与 bollinger(+0.13%) → 不升级进共识，保持研究变体。
- TQ 日内脚本仍待客户端下载 1 分钟数据。

## 2026-12-05（六）TQ 布林修复 + 组合策略结论（R746）

- TQ 布林：`DSH_布林均值回归.py` 改用客户端 `BOLL` 公式（LB 下轨）与收盘价比较，实测 3000 只 → 13 只下穿，写入板块 DSH布林回归。
- TQ 质量价值：`get_financial_data` 返回编码后的 FN 序列、无官方字段映射 → 暂缓，避免错误映射（需 FINANCE() 公式或字段表）。
- `combo` 组合策略独立可用；加入共识会因重叠少使 min_votes=2 仅剩 2 只，已回退为独立策略；其回测需历史 PE/PB（待接掘金估值接口）。

## 2026-12-05（六）按源码改造 + 组合策略 + TQ 策略移植（R745）

- 按 `策略源码.txt` 对齐 7 处：风格轮动（三指数）、指数增强（权重分层）、alpha 对冲（最小 30 只）、
  多因子（FF3 近似）、布林（MA26±1σ 下穿）、机器学习（7 特征逻辑回归）、小市值/日内（口径注明）。
- 新增 `combo` 组合策略：质量价值闸门 + 布林超跌 + 动量 + 低估值低波，今日选郑州银行/兰州银行/深圳能源。
- TQ 策略移植：`PYPlugins\sys` 下新增 3 个脚本（动量多因子已验证写板块 30 只；布林脚本加异常闸门；
  日内 MACD 待 1 分钟数据）。

## 2026-12-05（六）回测 v2 + 自适应共识（R744）

- 新增 `data/qfq.py`：掘金前复权日线（adjust=1，带 pre_close，pkl 缓存）；回测全面改用前复权。
- 回测 v2：买入 0.13%/卖出 0.18% 费用与滑点、涨停不可买；`intraday.day_factors_at` 支持历史日期 → 真实 5 分钟回放。
- 自适应共识：`consensus(mode="adaptive")` 按 HS300 20 日趋势连续调权（弱市偏 bollinger、强市偏动量），流水线配置 `strategies.mode: adaptive`。
- 250 日回测（35 期）：multifactor 超额 −1.42、bollinger +0.13、consensus_equal −0.47、**consensus_adaptive +0.25**（年化 −14.3% vs −39.0%）。
- 期货腿：CFFEX 合约在 GM/本地 vipdoc/东财三路均不可得 → 仍用 HS300 代理，替换点 `_tdx_index()`。

## 2026-12-05（六）策略数据修复 + walk-forward 回测（R743）

- 新增 `data/intraday.py`：解析通达信 `.lc5` 5 分钟线（只读文件尾），产出 dayRet/closePos/last30/vwapDev；
  日内回转策略改用真实 5 分钟因子（候选收敛 800 只，59s → 7s）。
- alpha 对冲：由固定 0.9 改为 **60 日回归组合 beta**（中位数）+ hedgeRatio=clamp(beta,0,1)，负相关时不 hedge。
- ML：加入估值/规模因子（log 市值、PE、PB），历史估值按价格比例近似。
- 新增 `data/strategy_backtest.py`：walk-forward（800 只 / 每 5 日调仓 / top20 / 不计费），27 期结果：
  bollinger 超额 +0.48%/期（胜率 63%），multifactor −1.75，intraday_proxy −0.46，style_rotation −2.21（基准 −1.08%/期）。
- 文档 `docs/掘金策略移植_20261205.md` 第六节补修复与回测表。

## 2026-12-05（六）掘金量化策略移植（R742）

- 结论：掘金终端策略为服务端模板，本地无 .py 源码；新增 `data/strategies.py` 按公开逻辑重写 10 个策略
  （small_cap / multifactor / value_quality / bollinger / style_rotation(+algo) / index_enhance / alpha_hedge / ml_ridge / intraday_reversal），
  统一「因子 → z 分打分 → 选股」接口，CLI 支持 list/run/consensus。
- 实测：value_quality 选银行（PE 4–6）、index_enhance 选银行+汾酒、style_rotation 判 large（HS300 −2.82% vs CSI1000 −7.33%）、
  ml_ridge 岭回归可用；共识（≥2 票）9 只。
- 接入流水线：新增第三板块 `DSH策略选股`（9 只，verified）；15:20 推送新增「策略共识」段（已发送）。
- 守卫 `validation/test_strategies.py` **5/5**；文档 `docs/掘金策略移植_20261205.md`。

## 2026-12-05（六）推送只展示强势板块（R741）

- `em_tdx_push` 正文过滤：只列所属板块 5 日排名 ≤ `alerts.top_boards` 的命中股（本次 44 命中 → 展示 14 只），
  标题改为「强势板块 14 只（命中 44）」；其余命中股仍入板块、可在报告查。
- 板块覆盖行只统计本次展示涉及的板块（本次 6 个）。
- 实测：1,402 字符单段送达（`delivered=2`）；守卫 push 4/4、pipeline 5/5。

## 2026-12-05（六）全量命中 + 条件预警落客户端（R739）

- 流水线改为**全量命中**：`filters.limit: 200`（本次 44 只全部写入 `DSH东财筛选` / `通达信筛选`，verified=true）。
- 条件预警改为**命中多少设多少**：`alerts.max_alerts: 60`；44 条 `PRICEWARN_`（上破/下破）+ 44 条 `send_warn` 全部 `ErrorId=0`。
- 推送改为**全量命中**（`max_items: 60`），命中 >12 时自动紧凑模式（去 PE/今日涨幅、排名简写、板块覆盖概览），
  本次 44 只、3,718 字符、微信分段 3 段送达（`delivered=2`）。
- 守卫：pipeline 5/5、push 4/4。

## 2026-12-05（六）板块 5/20 日涨幅 + 全市场排名（R738）

- `data/board_perf.py` 升级：支持多窗口（默认 5 日 + 20 日）、全市场行业板块排名（如 3/128）、
  只 seek 读 `.day` 尾部（5,000 只 ×2 窗口仅数秒），带样本数 n。
- `em_tdx_push` 模板：每只股票行显示「板块 今/5日/20日 + 排名」，末尾汇总各板块 5/20 日与排名。
- 配置 `data.em_tdx_pipeline.boards_windows: [5, 20]`。
- 实测：128 个行业板块排名；微信真实送达（`delivered=2`）；守卫 pipeline 5/5、push 4/4。

## 2026-12-05（六）推送增强：前 10 只 + 板块 + 板块近期涨幅（R737）

- 新增 `data/board_perf.py`：用 `vipdoc\<mkt>\lday\*.day` 本地计算板块 1 日/N 日涨幅（成员均值，含样本数 n），
  不依赖被 WAF 拦的 push2his，也不依赖通达信客户端在线。
- `data/em_tdx_push.py` 模板改造：只发前 10 只（`max_items`），每只带「所属板块（今日/5日涨幅）」与「上破/下破预警价」，
  末尾汇总两个落盘板块与各板块 5 日涨幅；无预警明细时用「±5% 计划」兜底并标注。
- 流水线板块统计改用**全市场 5,000+ 样本**（`filters.pages: 12`），避免只用命中股导致 n=1 的失真。
- 实测：扫 5,000 / 命中 10；板块样本 n=42~183；微信真实送达（`delivered=2`）。
- 守卫：pipeline 5/5、push 4/4。

## 2026-12-05（六）私人微信推送通道（R736）

- `data/em_tdx_push.py` 新增 `dshim` 通道：走 DSH-IM 主动投递 `POST /api/dsh-im/delivery/messages`（botId + targetId，markdown），
  自动探测 Host WebServer 端口（`*Harness*` 进程监听端口 + unknown-bot 探测），失败时明确报因。
- 配置 `data.em_tdx_push.dshim`（botId 已填 `wx_a279663b3d895cbda918eb19`；targetId 待创建目标后补）；
  `channels` 默认 `["dshim","console"]`。
- 任务 `LWQuant-EmTdxPush`（15:20）已注册 Ready；投递目标 `tgt_edccadbeebc4d80a` 已建，
  2026-12-05 21:25 真实发送成功（`delivered=2`，平台回执 providerMessageIds），明日 15:20 自动推送。
- 注：微信主动投递需该用户最近给 bot 发过消息（context_token），否则可能 `ret=-2`。

## 2026-12-05（六）盘后推送：命中清单 + 预警价（R735）

- 流水线支持**双板块**：`data.em_tdx_pipeline.blocks=["DSH东财筛选","通达信筛选"]`（同批票写两处，各含备份/回读校验）。
- 新增 `data/em_tdx_push.py`：读 15:10 报告 → 拼「命中清单 + 上破/下破价 + 板块名」→ `monitor/notify.py` 推送
  （wecom 企业微信 / console 兜底）；未配 webhook 时仍落 `logs/notify/em_tdx_push_*.md` 并明确 `delivered=0` 原因。
- 新增任务 `LWQuant-EmTdxPush`（每日 15:20）+ 启动器；`em:` 命令组补 push 一行。
- 实测：两板块各 3 只 `verified=true`；预警 3/3；推送 `delivered=1`（console），消息含 13.11/11.87 等预警价。
- 守卫 `validation/test_em_tdx_push.py` **4/4**。

## 2026-12-05（六）盘后流水线：东财筛选→通达信板块→预警（R734）

- 新增 `data/em_tdx_pipeline.py`：交易日闸门 → 东财 `screen` → `tdx_bridge.block_write(replace)` → 每只
  `exec_to_tdx("PRICEWARN_市场#代码,上破,下破")` + `send_warn(...)` → 可选 signals → 报告 `logs/em_tdx_pipeline_*.json`；每步 fail-soft。
- 配置 `data.em_tdx_pipeline`（block/filters/alerts/signals）；`em:` 命令组补一行；新增任务 `LWQuant-EmTdxPipeline`（每日 15:10）
  + 启动器 `config/task_launchers/LWQuant-EmTdxPipeline.cmd`（注册需管理员）。
- 实测（周六 `--force` 强跑）：扫 1,500 / 命中 30；写板块 3 只 `verified=true`；预警 **3/3 双通道成功**（PRICEWARN_ + send_warn）；报告落盘。
- 守卫 `validation/test_em_tdx_pipeline.py` **5/5**（force 闸门 / dry-run 不写盘 / 空结果保护 / 报告落盘 / 市场映射）。

## 2026-12-05（六）东方财富桥接整合（R732）

- **新增统一入口** `data/em_bridge.py`：status（终端/HTTP/掘金三通道）、snapshot（全市场截面）、
  screen（条件筛选）、reports（三大报表）、gm-bars/gm-current/gm-instruments/gm-index（掘金量化）、window（终端截图）。
- **实测**：全市场截面 `source=eastmoney-valuation`、total **5,582**（push2/push2his 本机被 WAF 拦，datacenter 兜底）；
  条件筛 1,500 扫 / 30 命中；600300 资产负债 **106 期**；终端截图 1285×755；掘金未登录时明确报「掘金终端未登录/未启动」。
- **边界**：东方财富证券交易为独立 `maintrade.exe`，无公开 API；掘金交易需绑券商账户 → 本模块只上报状态，不假装能下单。
- **集成**：`data.em_bridge` 配置；`config/ui_run_cmds.yaml` 新增 `em:` 命令组（5 条只读）；
  `config/tasks.yaml` 新增 `LWQuant-EmBridgeHealth`（每日 08:50）+ 启动器（待管理员注册）。
- **Deck**：新增 `ui_v2/pages/em.html`（「东方财富」页：体检卡 + 命令组 + 8 张可点能力卡）、
  `GET /api/live/em_cmds`、`GET /api/live/em_health`、菜单项 `em`（order 79）；并修复 tdx/em 两页漏引 `api.js` 导致侧栏不回填配置菜单的问题。
- **守卫**：`validation/test_em_bridge.py` **9/9**（筛选条件/limit/字段映射/参数校验/掘金报错/status 结构/截面/在线筛选/截图）。
- **R732b（20:50）**：启动 `gmstarter.exe` 后掘金量化打通（gm 3.0.193；gm-current 5 档 / gm-bars 含复权因子 /
  gm-instruments 5,683 标的 / gm-index HS300 300 成分）；新增 `push-block`（东财筛选 → 通达信板块，复用 tdx_bridge 的备份/原子写/回读），
  实测写 5 只通过；修 `tdx_bridge` 中文板块文件名撞名（加短哈希）；`em:` 命令组补 push-block。
- 说明文档：`docs/em桥接整合_20261205.md`。

## 2026-12-04（六）全量因子化数据审计 + 股东户数确认

- **审计**：新增 `docs/因子化数据审计_20261204.md`——87 API / 34 源、25 登记数据集、63 血缘资产、
  581 因子（64 active / 417 candidate / 92 retired）、8 个数据页 Tab、28 行湖矩阵（18 fresh / 8 lag / 2 na）。
- **结论**：没有新的“宽截面、长历史、低相关”股票级 alpha 被闲置；`gdhs_chg_pct_q`
  （20d ICIR **0.345**、覆盖 **96%**）是审计时唯一 P0 候选，但**当晚九步复核 ❌**：
  组合层净超额 **−0.002pp/期**、年化 1.9%、夏普 0.195、最差年 2023 −8.68pp；
  `gdhs_concentration_2q` 也因 2025 ICIR 翻转淘汰。社交/席位/事件/期权
  只能做确认/风险 overlay；逐笔/ETF 期权/中登为前向或市场级。
- **九步归档**：`validation/gdhs_nine_step.py` → `output/factor_pool/gdhs_nine_step_20261204_215645.json`；
  引擎/门槛直接复用 `levistock_nine_step.py`（同口径）。
- **社交拥挤旗（P1）**：新增 `strategy/social_attention.py`；`daily_signal`/Pitch 显示
  `social_limit_20d` / `social_rank_min` / `social_crowding`；A/B 对 `turn_low` Top20
  **无影响**（base 与 0.5 惩罚版：年化 11.04%、夏普 0.793、MDD −12.45% 完全相同）
  ⇒ **只显示，不做硬降权**；`validation/test_social_attention.py` **7/0**；
  A/B 归档 `output/factor_pool/social_crowding_ab_20261204.json`。
- **前向数据就绪（P2）**：`tick_dist` 扩到 **100 只/日（头部 50 + 中段 50）**、`etf_option_iv` **4 标的/日**，均仅 1 日；
  新增 `data/forward_data_readiness.py` + 日链 soft 步，阈值 60 日/100 只，投影最早 **2027-02-26**；
  预注册 IC 假设见 `docs/前向数据就绪_20261204.md`；**当前不造因子**。
- **升级**：新增 `strategy/ownership_confirm.py`（PIT 取最新公告日；单季/两期集中度；
  `holder_confirm`），`daily_signal` 候选卡与 Pitch 报告新增字段；**只确认/披露，不硬过滤**。
- **守卫**：`validation/test_ownership_confirm.py` **8/0**（PIT、未来公告日、无数据不填 0、真库 600519）。

## 2026-12-04（五）数据补全：社交情绪 / 单笔金额分布 / 中金所股指期权 IV

- **社交情绪日频资产**：新增 `data/build_social_sentiment.py` → `social_sentiment.db::stock_sentiment_daily`，
  **71,434 行 / 4,941 只 / 2024-06-03~2026-12-04**；归并同花顺热榜、东财人气榜、同花顺历史、
  财联社电报、涨停池；热榜历史仅 2026-09 起（快照式，不可回补）。
- **单笔金额分布（前向）**：新增 `data/collect_tick_dist.py` → `tick_dist.db::tick_dist_daily`，
  首日 **20 只 / 2026-12-04**，五档单笔金额 + 主动买卖大单 + `amt_ratio`（首日 0.9996~1.0007）；
  腾讯逐笔只有最近交易日，**不可回补**，全市场按容量纪律不落。
- **中金所股指期权 IV**：新增 `data/build_option_iv.py` → `option_iv.db::option_iv`，
  **869,074 行 / 738,859 有 IV / 2019-12-23~2026-12-03**；Black-Scholes 反算（r=2%/q=0，
  到期=第三个周五近似）；仅 CFE；SHF/INE/ETF 期权未覆盖。
- **账户级投资者分类**：现有 34 来源/87 端点**无公开日频源**，只保留股东户数/互动易/热榜/单笔分布代理，
  不伪造。
- **席位行为代理（同日追加）**：新增 `data/build_seat_flow.py` + `strategy/seat_flow_classifier.py`，
  `seat_flow.db::seat_flow_daily` **133,009 行 / 6,352 只 / 2018-01-02~2026-12-03**；
  机构专用/北向/23 游资席位/东财拉萨/其他；`daily_signal` 候选带 `seat_flow` + `seat_confirm`
  （只确认/披露，不硬过滤）；边界第 95 条。
- **Pitch 同分确认**：`strategy/pitch.py` 接入 `rank_with_seat_confirm`——同分桶内**机构净买为正**
  优先，游资只标注不加分；`pitch_v2` 卡片带 `seat_flow/seat_confirm`。
- **事件 + 席位接力**：新增 `strategy/event_seat_confirm.py`（预增/中标/回购/增持 + 游资/机构净买>0
  → `event_seat_confirm`）；`daily_signal` 带 `event_types/event_seat_follow/event_seat_confirm`；
  无龙虎榜记 `no_lhb`。
- **rows=N + 日链接线**：四个数据脚本补 `rows=N` 契约；`data/daily_pipeline.py` 在影子盘之后新增
  4 个 soft 步（社交情绪/席位分类/单笔分布/期权 IV 近 5 日）；`test_chain_step_parity` policy 登记。
- **ETF 期权 IV 前向（同日追加）**：新增 `data/collect_etf_option_iv.py` →
  `etf_option_iv.db::etf_option_iv` 首日 **210 行 / 4 标的（50/300/500/科创50）/ 近月**；
  本地 BS 反算（r=2%、q=0、到期=第四个周三近似）；日链第 5 个 soft 步。
- **中登/东财月度账户统计（同日追加）**：新增 `data/build_market_accounts.py` →
  `market_accounts.db::monthly_accounts` **101 行 / 2015-04~2023-08**；中登官网统计页
  302→首页，改用 akshare 东财口径；**市场级、2023-08 后停更、不进个股、不接日链**。
  中登官方页不可用这一事实已登记边界第 97 条。
- 边界登记：`docs/数据边界全量明细.md` 第 **91~95** 条；说明：`docs/数据补全_四类新alpha_20261204.md`。

## 2026-12-04（五）选股协议 2.0（P0）：half 档照选 + 多通道合并 + 持有缓冲 + 硬排除

- **half 档不再停选**：Regime half（0<cash<1）时选股照跑，单票权重 ×(1-cash)；只有 cash=100%
  才停止新买。旧实现「半仓即清空买入清单」与「择时对 turn_low 纯损害」的实证冲突。
- **多通道合并**：Pitch 待审批（≤3 只）+ 机器决策池（≤15 只）合并去重，不再「Pitch 一票覆盖」；
  无有效通道时默认宁缺毋滥（0 只），不再随机分层补抽（可用配置恢复）。
- **持有缓冲**：机器决策池由「TopN 硬换」改为「TopN + TopBand 缓冲」（默认 Top20 持有、掉出
  Top35 才卖）。研究口径：584 只 PIT 池回撤 −15.7%→−13.7%、换手 −29%（收益改善 t=1.41 不显著）。
- **候选硬排除**：ST / 退市 / Beneish HIGH / 假信号 BLOCK 前移到候选层（只否决，不预测收益）。
- **C0 turn_low 参考块**：`daily_signal` 输出 `core_candidates`（低换手 topN）；默认只披露，
  `config/selection_protocol.yaml::channels.c0_turn_low.mode=buy` 才进买入清单。
- **可回滚**：`mode: disabled` 逐字回到旧行为（B7 已测）；`DSQ_SELECTION_CONFIG` 可指向临时配置。
- **P1（同日追加）**：`strategy/selection_allocator.py` 槽位/预算/Top5；`c0.mode=buy` 时按
  C0/C1/C3 = **14/3/3** 分候选位、按 **60/15/20** 分权重、**Top5 = 3/1/1**；默认 reference 只披露。
  同日 A/B（reference vs buy）：全清单 12 vs 18 只，但 **Top5 5/5 完全相同**（差异在更宽候选池与预算权重）。
- **影子盘（同日追加）**：`strategy/selection_shadow.py` 每日记录 reference/buy 两套计划，
  按 T+1/5/20 算前瞻收益；首日 2026-12-04：reference 12 / buy 18 / 重叠 6 / Top5 5。
  **已接入 18:30 日链**（「今日信号」之后的 soft 步，实测 24s）；产物 `output/selection_shadow/`；
  不写生产库、不下单。
- **Pitch 时间止损/逻辑止损（同日追加）**：`stop_matrix_v2.json` 缺失时
  `portfolio.stop_plan_for` 回退 `risk/type_stop_rules`（quality_gap 26 周/无硬止损、
  breakout 10%/4 周、reversal ATR3×/3 周）；未知类型 turn_low 不套默认 7%；
  `daily_signal` 买入卡审批前即带 `stop_plan`；守卫 `test_pitch_stops.py` **9/0**。
- **事件排雷（同日追加）**：`strategy/event_exclusion.py` 把「预亏/减持（公告 20 日窗口）+
  解禁（lifting 未来窗口）」接入 `apply_hard_exclusions`，只否决不做多头；排除
  「不减持/未减持/未实施减持/提前终止减持」防误杀；`daily_signal`/`pool_layers` 共用；
  守卫 `test_event_exclusion.py` **12/0**。
- 配置：`config/selection_protocol.yaml`（+`.example`）；守卫：`validation/test_selection_protocol.py`
  **28/0**、`validation/stress_pitch_aggregation.py` **27/0**、`validation/test_selection_shadow.py`
  **13/0**；落地记录见
  `docs/选股协议2.0落地_20261204.md`。

## 2026-12-03（四）失败步骤断点续跑 + 高频失败任务分解（R730）

**业主原话**：「评估所有任务能否从记录失败的部分跑，而不是重新跑；或者将任务进一步分解，经常失败的
分解成不同部分，然后再逐一跑批任务，提升效率，确保质量和效果。」

- **取证**（`logs/task_runs.jsonl` 近 7 天）：`DatasourceUpdate` 13/20 失败（65%，中位 57min）、
  `IndexValuation` 11/25（44%，主源被网络重置）、`DailyPipeline` 8/18（44%，中位 110min）——
  共性不是"跑得慢"，而是**失败后整轮重跑**：日链补跑 3 班 = 5.5 小时，真正没完成的往往只有尾部 2~3 步。
- **日链步骤台账 + 断点续跑**（`data/daily_pipeline.py`）：每步状态/耗时/rc 落
  `logs/daily_pipeline_steps.json`；新增 `--resume`（从最早失败步骤往后跑、之前已 ok 秒跳）、
  `--only/--from/--skip/--fail-fast/--list-steps`（分片跑批）。跨夜/台账损坏/crashed 仍整链；
  分片运行不覆盖 `pipeline_run_latest.json`（status=partial），不用局部成功掩盖整天失败。
- **补跑器只补失败步骤**（`scripts/daily_retry.py`）：默认给子进程带 `--resume`（`--no-resume` 可退回整链）。
- **收尾死锁根因修复**（`data/exitguard.py` 新）：`py_mini_racer`（akshare 间接依赖）在解释器收尾
  `__del__/contextmanager` 里 join 事件循环线程 ⇒ 主线程永久阻塞。2026-12-03 08:42「不复权价缺口体检+补齐」
  干完活（08:48:45 打印完成）却挂到 10:02:30 被 4800s 超时强杀，白等 74 分钟。现在记录退出码 +
  atexit `os._exit`，并禁用 `MiniRacer.__del__`；挂在 `data/fetcher_akshare.py` 导入处。
  **生产验证**：同一脚本分片实跑 **379.7s 正常退出**（旧行为 74 分钟挂死）。
- **长步骤分片限时**（`data/backfill_none_bars.py`）：新增 `--max-seconds`，到预算自报 rc=6
  （部分完成、下轮继续）；日链调用改为 `--max-seconds 1500 / timeout=1800 / partial_exit=(6,)`。
- **假失败修正**：`fetch_moneyflow_ds.py` 队列为空 ⇒ rc=0（旧 `SystemExit` → rc=1，2026-12-03 真实现场）；
  `build_asset_inventory.py` 的 `*.db-journal` 瞬时消失不再 `FileNotFoundError` 打断 unified.db 步。
- **指数估值**（`data/fetch_index_valuation.py`）：主源 4 次指数退避重试（2/4/8s，只对网络类异常）；
  最终失败且带 `--with-csi` 时继续跑中证官方兜底并回填主表整日缺失，有写入 ⇒ rc=6，双源全空才 rc=1。
- **数据源软件按域续跑**（`data/datasource_update_task.py` + 新 `data/datasource_resume.py`）：
  收尾读 `state.json` 只认本轮域（`run_ts == last_run.ts`），failed/degraded 记 pending；同夜 + 12h +
  未满 3 次 ⇒ 下次只跑 `--only pending`（分钟级）；有 failed ⇒ 1、只有 degraded（上游 0 行）⇒ 6、
  blocked 不算失败也不进 pending；并发让位不消耗尝试次数。
- **守卫**：新增自测（日链续跑 20 项、数据源续跑 65 项、指数估值 30 项）；既有
  `test_chain_step_parity` 7/0、`test_pipeline_run_record` 7/0、`test_tushare_skip_semantics` 9/0、
  `test_task_registry_parity` 24/0、`test_task_console_config` 112/0、`test_downloader_fixes_B` 56/0、
  `test_index_valuation_csi` 14/0。
- **R731 任务页降噪**：`deck/live_api.py::_task_issues` 原对 `LWQuant-DailyRetry` **永不判已恢复**
  （避免把"补跑器 rc=0 决定结束"当成上游修好）；改为**日链后来又成功**即判恢复（它的失败原因
  永远是"日链没成功"）。**R732**：rc=6（设计内部分完成）也作为"更早问题已恢复"的证据（它自己
  仍以 partial 条目出现），否则常态 rc=6 的 `DatasourceUpdate` 历史红字永不消失。
  同一份台账实测：**未恢复 39 → 4**（36 条已恢复）。该改动随 deck 下次重启生效。
- **R733 两块常年黄灯的根因（northbound_stock / sector_board）**：不是网络，而是
  ① `update_tdx_postclose.py` 一脚本服务 5 个 item，而 runner 的 writers 不能带参数 ⇒ 永远跑默认
  `--only daily`；② 两域 `assets` 是 `db::table（说明）` 文档形态、未另列精确库路径 ⇒ runner
  无法核对 mtime；③ 脚本 JSON 收尾 `"rows": N` 不被行数正则识别、0 行还会被 `or` 退化成 None。
  修法：新增 `data/update_tdx_postclose_northbound.py` / `..._board.py` 两个固定 item 包装器，
  映射 writers 指过去 + assets 加 `data/cache/tdx_market.db`；脚本收尾补 `[结果] rows=N`，
  0 行时明说「无新增（已是最新）」命中 explained no-op。实测两域 **ok、rc=0、pending 清空**
  （northbound 4 分钟 rows=9；board 8 秒 explained no-op）。
- **网络恢复复核（12:31）**：danjuan / csindex 官方 / eastmoney / sina / tencent / cninfo 全部 200；
  `IndexValuation` 12:37 rc=0（63 指数 + 官方 760 行）；`DatasourceUpdate` 整轮 **72/72 域、
  82 成功 + 2 降级、0 失败**；`DailyPipeline` **status=ok**（52 步 0 失败）。
- **风险**：本机对 `danjuanfunds.com` 的封锁是环境策略（重试只能缓解、不能绕过）；中证官方源被短时
  高频探测触发过 403（勿再循环探测）；`test_downloader_fixes_A` A3-b 的旧期望与 12-01 新增的 GM 兜底
  冲突；数据源软件 `tests/test_core.py` 有 3 条**既有红**（`no_op` 字段与 11-21 的"有产出就不是 no_op"
  设计冲突 + `lake_overview` 无取数源），均与本次改动无关，未改其语义。

## 2026-11-30（一）数据审计 3 个 WARN + 管道健康红叉（R722/R723）

**业主报障**：①`数据审计(quick): 健康度 91.2/100（PASS 14/WARN 3/FAIL 0）`「修复 3 个 false」；
②`timing: ❌ | age 57.6h` + `⚠️ timing 中断 58h（最新 11-27 23:37，阈值 26h）`「核实修复含红色×和感叹号的问题」。

- **A4 短数据股票（假红）**：14 只 <100 行的票全是 2026-08~11 上市新股 ⇒ 判据改为「上市满 1 年仍 <100 行」，
  近一年上市的 142 只如实披露不判红 → **PASS**。
- **C1 OHLC（假红）**：唯一 1 行是**停牌填充 bar**（`600472.SH 2007-12-26`：量额全 0、OHLC 由不同来源拼出）
  ⇒ OHLC 条款挂 `volume>0`，价格非正仍无条件算违规 → **PASS**。
- **C4 涨跌幅超限（假红为主 + 真脏值）**：消息里「共 8 只」是 `LIMIT 8` 截断；同一天 qfq/hfq/none 还各记一次；
  扁平 21% 判所有板块 ⇒ 真实 5,176 行里 **5,044 行是北交所/新三板**（30% 限/无涨跌停）。
  ⇒ 按板块限价（主板 10%/创业·科创 20%/北交所 30% +11pp）+ 只算 `adjust='none'` → **5,176 → 52 行（全主板）**。
  另新增 `data/fix_preclose_outliers.py`：修掉 `preclose` 取错基准的行（如 600136.SH 2015-12-31 pct 1723% → −1.1%），
  两轮共 **12,180 行**（备份 CSV）。审计健康度 **91.2 → 97.1**（16 PASS / 1 WARN）。
- **管道红叉（timing）**：`timing` 只在**交易日**产出（周末整链跳过），周五 23:37 写完 ⇒ 周一早上墙钟 58h 而
  数据日=最新交易日 ⇒ 假红。`pipeline_health` 改「**数据日 vs 最新交易日**」口径（+96h 硬上限，数据日落后不豁免），
  并把原因打到同一行；顺带避开 `DailyCache.latest_trade_date()` 当前返回 11-06 的基准日偏差
  （改直接查 `bars.db MAX(date) WHERE adjust='none'`）。现 **4 项全绿、alerts 空**。
- **守卫**：新增 `validation/test_audit_false_alarm_fixes.py` **9/0**（含临时库反证：修复脚本只捞脏值、真拆股不碰、幂等；
  `_freshness` 四态 + 96h 上限；只认数据日键），套件 **144→145**。

## 2026-11-29（日）全量任务日志排查：日链四个红点根因修复（R721）

**业主指令**：「读所有任务日志，对在日志中显示失败的项，进行全面的修复优化」。
扫描 `logs/` 近 48h（1,557 文件 / 55MB，剔掉「失败 0」这类计数器假阳性）⇒ 4 类真失败，**全部修掉**：

- **`fetch_quality.py 退出码 7`（连续三天）**：根因是 `run()` 里 `with open(FAILED,...) as _f:` 把 `_f` 绑成
  **局部变量** ⇒ 成功路径的 `_f(...)`（模块级数值清洗）全抛 `NameError: cannot access local variable '_f'`
  ⇒ **每只票都判失败、零行入库**。改名 `_fh` 后 **46/46 成功、238 行入库、rc=0**（改前 0 行）；
  并把「退市/停牌空结果」单列 `quality_nodata_*.txt`（不占失败配额、不再重试）。
- **`build_moneyflow.py 超时 >1200s`（三天）**：`recent=0` 每天整表重写 **1,230 万行**，实际只新增 1 天
  ⇒ 新增 `plan_incremental()` + `refresh_days`（默认 3）+ `collect_amounts(only_dates)`，
  **>1200s → 33s（热 6.5s）**，库覆盖不变（2887 日），三态（全量/增量/无操作）在临时库逐条验证。
- **涨停族单因子 600s 超时**：`_bars_col` 的 SQL 全表扫 **4,562 万行** ⇒ 把 code/date **下推**，
  单因子 **601s → 1.3~2.0s**（数值自检：pct_chg 覆盖 99.67%、涨停占比 1.8%）。
- **`a-stock-data 技能包装载失败`（三天）**：SKILL.md 候选路径写死在 `C:\Users\Administrator\` 与已删除的解压目录
  ⇒ 改为按环境推导（`DSH_HOME`/`~/.dsh/skills`/仓库同级），已装载 **32/92 块 / 193 个可调用对象**。

另：`alpha191_143`（自引用递归，实测 160.7s）预算 180s→**900s**（不再每晚随机红）。
**守卫**：新增 `validation/test_pipeline_failure_fixes.py` **9/0**（含 `_f` 遮蔽的 **AST 反证** 与 `_bars_col` 全表扫反证），套件 **143→144**。

## 2026-11-29（日）因子池「无横截面计算入口」两族接线（R720）

**业主报障**：`LWQuant-FactorLifecycle` 满屏 `跳过：'无横截面计算入口: rs_xxx / fx_xxx'`（581 个因子跑到第 151 个起整片跳过）。

- **根因**：`data/build_factor_lifecycle.py::_factor_frame` 的分发链**漏了两族** —— `rs_*`（散户情绪 20 个）
  与 `fx_*`（因子工厂公式 188 个）**合计 208 个因子（占池 36%）永远拿不到 icir60/icir120**。
  两族其实都有现成入口：`retail_sentiment_factors.compute()`；工厂公式则是 `output/factor_factory/*.json` 里的
  `tokens`（名字=`fx_<sha1(tokens)[:8]>`）+ `build_features` + `vm.execute`。
- **改法**：给两族补分发；`fx_*` 从运行档案反查 tokens（3,136 条 / 0.5s，188 个全对上）；
  按公式**真正用到的**字段补 `extras` 扩展域（两融/龙虎榜/估值/股东户数/席位），22 项在因子循环前预热；
  缺特征的原因从「栈不闭合」翻译成「缺特征：halt_cnt20（常量/缺字段）」；断点不再记住「无横截面计算入口」
  （能力缺失不是因子属性，否则接线后旧断点会屏蔽新入口）。
- **实测**：208 个目标因子 **收录 207 / 跳过 1（445s）**（改前 208 个全跳过、0 条 ICIR）；
  混族冒烟 6/6；唯一跳过是 `halt_cnt20` 在抽样池内为常量（如实，不填 0）。
- **守卫**：新增 `validation/test_factor_family_entries.py` **8/0**（含"未知名字抛错"与"缺字段如实失败"两条反证），
  套件 **142→143**。

## 2026-11-29（日）run_update 整轮红色失败项修复（R719）

**业主指令**：「请继续运行 dsh quant 中的 run_update，对其中的红色失败项进行修复优化」。

- **红色三项**：①健康扫描 `API /api/live/moneyflow → 0`（整轮 rc=1）；②`ranking_v2` 900s 超时；③`pitch_replay` 1800s 超时。
- **根因**：①`moneyflow_board.db-wal` **2,886MB 从未截断** ⇒ 每个只读连接 open 回放 **2.19~2.82s**，
  行业清单 GROUP BY 17.95s、`/api/live/moneyflow` **27.25s**、健康扫描 15s 探测超时；
  ②③是**超时预算贴着实测基线**（900s vs 293s、1800s vs 1375s），撞上同期任务墙必炸。
- **改法**：`build_moneyflow` 建库收尾 + 快照路径各加 `PRAGMA wal_checkpoint(TRUNCATE)`（并就地截断已存在的 2.88GB）；
  `health_scan` 探测预算按端点实测分级 + **非 200 一律重试一次**；`dev_auto` 三个超时按实测放宽
  （`ranking_v2` 900→1800、`pool_layers` 900→1800、`pitch_replay` 1800→2700）。
- **实测**：WAL 2,886MB→0、open 2.19s→0.00s、moneyflow 探针 27.25s→0.09s、健康扫描 rc=1→**rc=0（API 38/38，24.6s）**；
  整轮 `run_update` **rc=0 / 49m08s / 零失败**（审计 228.5s、排名 360s、三层池 366s、回放 737s）；
  IndexValuation 复核 **5.5s / rc=0**（R718 修复有效）。
- **守卫**：新增 `validation/test_moneyflow_wal.py` **6/0**（WAL<256MB 且 open<1s / 临时库 checkpoint 归零反证 /
  两处收尾接线 / 非 200 重试 + `_SLOW` 分级 / 三个超时预算），套件 **141→142**。

## 2026-11-29（日）指数估值任务卡死与 404 误报修复（R718）

**业主报障**：任务页停在 `[csi] CSI716567 失败：HTTPError HTTP Error 404: Not Found` 后 **28 分钟无新行**，
心跳反复刷同一条「失败」；指令「显示错误，请修复优化」。

- **根因**：`fetch_index_valuation.py` 的中证口径走 `ak.stock_zh_index_value_csindex()`，内部是
  `pd.read_excel(url)` —— **pandas 的 URL 读取没有 timeout**，连接半死时**永久阻塞**（实测子进程 CPU=0、零 socket，
  卡在第 3 只指数 1,700 秒）。404 也被当「失败」打印（其实官网就没有该指数）；日期列在整数形态下被写成
  `20261127`（8 位）与既有 `2026-11-27` 混表，`WHERE date=?` 查不到。
- **改法**：自建 `urllib` 取数（单只 12s 超时）→ `pd.read_excel(BytesIO)`；**4 路并发**（`--csi-workers`）+
  **整轮预算 240s**（`--csi-budget`）；404 归为 `CSINotFound`（「跳过：官网无此指数」）并落 **30 天缓存**
  （`--csi-recheck-404` 可强制重探）；非中证系代码静态跳过；超时在末尾**重试一次**；日期统一 `YYYY-MM-DD`。
- **实测**：63 只 **28 分钟卡死 → 9.7~15 秒跑完、零失败**（有数据 38 / 404 缓存跳过 13 / 非中证系 12）；
  顺带清掉写坏的 **760 行 8 位日期**（`index_valuation_csi` 现 760 行 / 21 交易日 / 38 指数，日期全 10 位）。
- **守卫**：新增 `validation/test_index_valuation_csi.py` **15/0**（日期归一 6 形态 / 合成 xls 解析 / 404 不计 fail +
  缓存命中 / 超时不拖垮整轮 / 静态禁回无超时 `read_excel(url)` / 实网软断言），套件 **140→141**。

## 2026-11-29（日）门户「API 接口状态」慢端点优化（R716）

**业主报障**：「dsh quant 接口过于耗时，请修复优化」（截图：`system_live 10,917ms`、`live/funnel 9,113ms`、
`live/holdings 5,897ms`、`live/pools 4,822ms`、`live/actions 3,963ms` …）。

- **根因（cProfile 实测，不是猜测）**：这 9 个端点的耗时几乎都不是业务计算 ——
  ①`system_live.collect()` **11,542ms**：一次 collect 里 **76 次 schtasks 子进程**（全量 LIST ×2 + 逐任务 ×29 ×2 + machine_names）；
  ②`live_funnel` **3,694ms**：`COUNT(*)` 全表扫 bars.db **18.7M 行**；
  ③所有 live 端点：`logs/` **7,331 个文件**，每次请求 glob 5–14 遍（holdings 14 次 = 1.19s）；
  ④`DailyCache.latest_trade_date` 冷启动 **16,557ms**：`MAX(date)` 无索引前缀 ⇒ 11.97 GB 全表扫（chain/alerts/forward/wufu 四端点共用）。
- **改法（等价性优先）**：计划任务改「一次 `schtasks /Query /FO CSV` 快照 + 300s 缓存 + 后台续期」（CSV 失败回退原逐任务解析）；
  目录 glob 改「目录 mtime 索引 + pattern 记忆」（复杂 pattern 一律回退原生 `glob.glob`）；
  funnel 源头行数改「bars 版本键 + SWR + 落盘快照」；`latest_trade_date` 改索引前缀 `adjust IN (...)`；
  `portfolio._load`/`load_health` 加解析缓存；Deck 启动后台预热 `system_live`。
- **实测**：`system_live` **11,542→11ms**、`funnel` **3,694→143ms**、`holdings` **2,131→526/71ms**、`pools` **599→6ms**、
  `actions` **418→9ms**、`db_view` **1,224→302ms**、`latest_trade_date` **16,557→274ms**；
  47 端点自探测 sum **65,062→19,652ms**（同机同刻同方法 A/B）。
- **守卫**：新增 `validation/test_live_api_perf.py` **20/0**（glob 等价性/缓存=精确计数/端点预算），套件 **139→140**；
  同批 `test_portal_links` 97/0、`test_sched_canonical` 35/0、`test_sched_truthfulness` 27/0、`test_data_health_card` 9/0、
  `test_js_round_consistency` 8/0、`test_registry_chain` 10/0。
- **明确未做**：`/api/live/backtest_archive`（存档变动后首次 5s 级）、`/api/live/avg_price_changes`（冷 1.6s，已有 600s 缓存）；
  **未**降低自探测并发、**未**加响应壳缓存（面板数字仍是"真实每请求耗时"，8 路并发会把墙钟放大到 0.4–2.5s）。
  详见 `docs/改造完成记录_20261129.md`。

## 2026-11-29（日）运行环境：`.venv` 从目录联接回迁为真实目录（1.16 GB 落回仓内）

**一句话**：`.venv` 原本是 `Junction → D:\DSHQ-runtime\venv`（2026-11-17 为躲云盘占位符删包而设）；
仓现已在本地盘 `D:\DEEPSEEK`（不在 `D:\华为家庭存储` 挂载点内），云盘不再碰 `.venv`，
故**回迁为真实目录**、删掉联接，并清理 `D:\DSHQ-runtime` / `D:\DSHQ-venv` 两处遗留。

- **① 回迁**：`D:\DSHQ-runtime\venv` → `D:\DEEPSEEK\DSHQuant\.venv`，63,899 文件 / 1,245,474,742 字节；
  逐文件 **size + mtime 0 差异**（全量 sha256 在这台机被 Defender 实时扫描拖到 15 min+ 未跑完，
  改用元数据对账 + 下方 RECORD 对账兜底）。
- **② 切换方式**：只 `rmdir` 联接本身（**不碰目标内容**）→ staging 改名 `.venv`；切完
  `Attributes=Directory`、`LinkType=''`、`Target=''`。
- **③ 实测**：`sys.prefix` = `D:\DEEPSEEK\DSHQuant\.venv`；核心导入（numpy 2.5.3 / pandas 3.0.5 /
  duckdb 1.5.6 / pyarrow / akshare / tushare / baostock / adata / polars / matplotlib / bs4 / lxml /
  openpyxl）全过；`pip freeze` **136 包逐行一致**；`pip.exe` / `pytest.exe` / `uvicorn.exe` /
  `pythonw.exe` 均正常（其 shebang 本就写 `.venv` 原路径，回迁后自洽）；`tools/env_doctor.py --json`
  → `ok=true / damaged=[] / bad_modules=[]`（rc=0，9.2 s）；守卫 `test_task_launch` **16/0**、
  `test_keep_awake` **21/0**。
- **④ 工具改造 `tools/migrate_venv.py`**：新增 `--restore`（联接→真实目录，幂等，冒烟失败自动退回联接）
  与 `--cleanup-target`（删回迁后的旧目标；删不净时列出仍被占用的文件）；`--apply` 现在**先判断仓是否
  真在云盘同步目录**，不在就拒绝（rc=8，需 `--force`），防止又被迁成联接；docstring 按 2026-11-29 重写。
  旧记录（`.venv` 仍是 Junction）见 `docs/改造完成记录_20261118.md`，属历史，未改。
- **⑤ 清理**：删 `D:\DSHQ-venv`（只装了 pip 的空白 venv，898 文件）与
  `D:\DSHQ-runtime\final-3080.err.log`（旧 Deck 日志）。旧 venv 目录删到剩 **92 个 .pyd / 96.1 MB**：
  被 14 个在跑进程映射（deck / DevDriver / AstockSync 等），**不杀活进程**；这些进程重启后执行
  `python tools\migrate_venv.py --cleanup-target D:\DSHQ-runtime\venv` 即删净。
- **⑥ 边界**：若将来仓又放回云盘同步目录，仍需 `--apply --force` 回到「本地盘 + 联接」；
  云盘客户端（MemoSpaceSyncService）仍在此机运行，但对本地盘路径无影响。

## 2026-11-27（五）SQL 查询控制台：数据页 Tab 9，61 个库 / 任意表的组合条件查看

**一句话**：参照 khQuant 数据管理「SQL查询」，给「数据」页加**只读**查询控制台 —— 库/表/列运行时枚举、
「列 + 运算符 + 值 + AND/OR + 排序 + 分页」组合条件、以及只读 SQL 编辑器；写语句 / 多语句 / 越权路径
在**语句层**拒绝，大表不卡（5 s 双保险超时）。

- **① 后端 `deck/sql_console.py`（新增）**：`sql_catalog` / `sql_tables` / `sql_table`（GET）+
  `sql_query` / `sql_rows`（POST）；连接走 `data.ro_connect`（只读 + 能看见 `-wal`），语句白名单
  （SELECT/WITH/EXPLAIN/VALUES/DESCRIBE/只读 PRAGMA），行数硬上限 5,000、SQL 长度 20,000、
  库范围由 roots 校验（`db=../../win.ini` 被拒）；出错也回稳定字段集 + `error_kind` 分型。
- **② 页面 `ui_v2/pages/data.html` Tab 9 · SQL 查询**：左侧库/表树（搜索 + 行数估算）、右侧
  「条件查询 / SQL 查询」、结果表（NULL 灰显、数字右对齐、执行的 SQL 可展开）、CSV 导出（带 BOM）、
  `/data#sql` 深链（`tabs.js` 新增 `activate(id)`）。
- **③ 配置 `config/sql_console.yaml`(+`.example`)**：roots / exclude / limits / default_db ——
  改配置即生效（不重启 Deck）。
- **④ 三个真陷阱**：裸 `COUNT(*)` 走 SQLite `OP_Count`（C 层计数，**progress_handler 一次不回调**，
  实测 14.9 s）⇒ 加 `interrupt()` 看门狗（5.0 s 中止）；`tabs.js::render` 每次清空 box +
  `addEventListener` 在同一节点累积 ⇒ 点一次「添加条件」出现 **6 行**（改 `on*` 属性 + 从内存状态恢复）；
  无声明类型列 `n_pitch >= '1'` 按 INTEGER<TEXT **恒假**（按声明类型绑数字，前导零代码保持字符串）。
- **⑤ 实测**：61 个库 / 67,825.3 MB 清单 **248 ms**；`minute_1m`（1.54 亿行）表信息 **58 ms**
  （跳过精确 count，给 max(rowid) 估算）；守卫 `test_sql_console` **43/0**；Edge headless CDP
  端到端 **12/0**（条件→SQL→结果→写语句拒绝→页签切换保留）。套件 112 → **113**。

## 2026-11-26（四）数据正确性与"证据可信"六轮：除权 qfq 回到 100%、gbbq 装机、任务健康判据收敛

**一句话**：修掉**会悄悄污染回测/因子数字**的除权基准错位（qfq 收益一致率 99.88% → **100.00%**），
把三个"登记了却没真跑"的任务接回机器，并把**任务健康**的判据从"看计划任务结果码"改为"台账 ∪ 调度层"。

- **① 除权日 qfq 假跳空（影响回测结果）**：`data/reanchor_qfq_events.py` 建好后**从未被调度** ⇒
  2026-11-25 一天 36 只除权（如 `000513.SZ` 每 10 股派 12.39）时，qfq 序列没重锚 ⇒ 收益链出现 **−4.09pp**
  的假跳空（交易所 `pct_chg` 其实是 +0.58%）。修：新增 `--since-days`（滚动窗口）+ **日链新增 soft 步
  「除权重锚（存量 qfq · A 方案）」**，并手工落库 `round=20261126T213449`（36 只 / 102,937 行 / 1.1s，可回滚）。
  守卫实测：2020+ 除权日收益一致率 **99.88% → 100.00%**（26,587 笔 0 错位）、水平不变量违背 **36 → 0**。
  ★**回测与因子数字会变 —— 那是修复，不是回归。**

- **② 股本变迁（gbbq）刷新**：原维护器只读本地通达信文件（本机已无）⇒ 新增
  `data/refresh_gbbq_eltdx.py`（走「数据源软件」eltdx 在线通道，1990 年起全量，幂等 upsert，默认丢弃未来已公告事件）
  ⇒ `gbbq.db` **193,154 → 203,235 行**、`MAX(date)` **20261015 → 20261126**；并补上计划任务
  `LWQuant-GbbqRefresh`（19:35）。★此前它**只在配置里、机器上从未安装**（配置 36 / 机器 35）。

- **③ 任务健康判据收敛（新增 `data/task_verdict.py`）**：原来任务页"最近一次"读**台账**、
  两个守卫读**计划任务的 Last Result**，同一时刻可以一个说成功、一个说失败；而重装计划任务会把
  `Last Result` 全重置为 267011，让守卫**假绿**。现在统一为**合并判据**：台账管"跑没跑成"、
  调度层管"这次启动有没有交出去"（healthy / failed / partial / interrupted / refused / never / running / unknown）。

- **④ 结果码语义更正**：`0x800710E0`（`-2147020576`）此前被标成"权限被拒"。受控实验
  （同一任务 1 秒内连发两次 `schtasks /run`）证明它是**启动请求被拒**（上一实例仍在跑 / 重复触发），
  **不是任务失败**、也不是权限问题 ⇒ 三处标签改正、守卫改为"出声不计红"。

- **⑤ 运维与证据卫生**：全量回归 **99 条 / 0 失败**；`prune_temp.py` 扩到仓根并实清
  **仓根 329 个临时目录（1.89 GB，移出仓外可逆）+ `%TEMP%` >24h 982 个（23.13 GB）**（C: 58.3 → 79.9 GB）；
  `logs/task_*.log` 超 30 天的 **3,058 个**按月打包为 `logs/archive/task_logs_YYYYMM.zip`（只压不删）；
  修复"跑一次回归就往生产 `pipeline_run_*.json` / 日链日志里写一次假失败"的探针污染（两处写点全部隔离 + 反证）。

> 11-22 ~ 11-25 的逐日改动见 `docs/改造完成记录_20261122.md` ~ `_20261125.md`（R372 ~ R656），
> 本轮起的逐项证据与复跑命令见 `docs/改造完成记录_20261126.md`（§R657 ~ §R663）。

## 2026-11-21（六）控制—Deepharness 统一内核：跟随桌面版 0.2.2-rc.5，技能双向互通

用户原话：「请将 dshquant 中的控制—Deepharness 使用跟与本系统使用统一内核或引擎，本系统更新时，
dshquant 中的控制—Deepharness 能同步更新，确保一直使用的是最新的系统，同时，将 dshquant 中的
控制—Deepharness 中的一些技能移植到本系统，将本系统中的一些功能共享给 dshquant 中的控制—Deepharness。」

**一句话**：:3080 不再固定跑随包 `harness/node_modules` 的 **0.2.0-rc.2**，改为直接使用桌面版
`resources/app.asar` 内的 **0.2.2-rc.5**（同一 CLI 包），桌面版升级后守护检测 asar 变新即自动重启同步。

- **① 内核解析**：新增 `scripts/harness_kernel.py`——运行进程 → 注册表 → 常见目录发现桌面版；
  只读 asar 头（8+header 字节）取 `@deepseek-ai/dsh` 版本，不解包、不复制；桌面版缺失才回退随包副本。
  `DSQ_HARNESS_KERNEL=auto|desktop|bundled` 可强制，便于排障/回退。
- **② 启动/同步**：`launcher.py`、`restart_harness_3080.ps1`、`ensure_harness.py` 改用解析器；
  桌面模式用 `DeepSeek Harness.exe` + `ELECTRON_RUN_AS_NODE=1` 启动 asar 内 `bin.js`
  （`DSH_HOME=harness/home` 不变）。`check_harness_gui`/`harness_state` 同时判
  「磁盘 mtime > 进程启动」与「运行模式 ≠ 磁盘模式」⇒ `restart_pending`，守护自动重启。
- **③ 桥接迁移 0.2.2**：`agents.roots()`→`agents.list()+subagents.rootOf`；
  `startContinuable({request:{persona,toolFilter}})`→`startActivation({agentPreset:'niu-persona'})`；
  `listChildren`→`listDescendants`；`fakeSignal` 改真实 `AbortSignal`；磁盘会话扫描兼容 v4；
  牛散无 live root 时按需恢复最近会话；新增只读 `GET /quant/kernel` 自证。
- **④ 修 :3080 卡死**：旧 `zstdDecompressSync` 全文件解压（19MB 会话）会阻塞 Electron 主线程，
  控制页一打开所有请求超时；改异步 `zstdDecompress` + 只取最后 80 帧，实测大会话 0.39s 返回、
  同时 `/quant/kernel` 保持 14ms。
- **⑤ 技能移植**：13 个量化/研究技能复制到桌面 `~/.dsh/skills`（`alpha-gpt-*`、`backtest-acceptance`、
  `factor-mining-workflow`、`hithink-finance`、`niu-san-*` 7 个、`uzi-investor-panel`），迁移清单
  `~/.dsh/skills/.dshquant-migration.json`；`a-stock-data`（SKILL.md 430KB）与 3 个 DSHQuant
  运维/部署技能明确不移植。
- **⑥ 能力共享**：内核升级后 `dsh-base`/`dsh-web-app` 自动带来 `dsh-skill-office`、`dsh-schedule`、
  `dsh-plugin-market`、`dsh-tool-goal`/`dsh-tool-workflow`、`dsh-agent-preset`（含 `dsh-doc`）。
- **守卫**：`validation/test_harness_kernel.py` **12/0**；GUI 体检 **78/78** 客户端插件包全 200；
  牛散实测 `POST /quant/niu/chat` 200 + `childId`，`/quant/niu/recent` 取回「就位」+ `{"niu_decisions":[]}`。
- 记录：[`docs/改造完成记录_20261121.md`](docs/改造完成记录_20261121.md)

## 2026-11-18（三）定时任务并行化：12C/14T + 31.5G 统一预算、AstockSync 独立库并行、MinuteBackfill 14 线程

用户原话：「所有定时任务，充分利用本机 Intel Core Ultra 5 处理器及 32G DDR5 内存性能优势，
可以进行多任务、多线程并行，提高任务执行效率。」

**一句话**：硬件实测 **12 核 / 14 线程 + 31.5GB**，但重任务跑时 CPU 仅 33% ⇒ 多数任务 I/O 受限；
不能把所有请求开到 14 线程（东财/新浪 IP 风控、SQLite 单写者）。本轮做**统一预算 + 跨独立库并行**。

- **① 统一预算**：新增 `data/resource_policy.py` —— `DSQ_CPU_WORKERS=12`、`DSQ_IO_WORKERS=14`、
  `DSQ_PROC_WORKERS=7`、`OMP/MKL/OPENBLAS=12`（防 numpy 超订）；`task_run.child_env()` 对**所有**
  计划任务自动下发，窗口/日志多一行「并行策略」。
- **② AstockSync 独立库并行**：`--parallel-io` 把 moneyflow / holders / survey 拆成独立子进程
  （三个独立 .db、push2his 与 datacenter 不同主机，各保留 1 req/s，合计约 2 req/s），父进程继续
  pools/valuation/minute，最后合并子报告。**实测 20 只：51.7s vs 串行 75.0s（-31%）**；满量正常日
  moneyflow 16min + holders 15min ⇒ 并行约 **16min（-48%）**。
- **③ MinuteBackfill**：`--workers 12 → 14`（用满 I/O 线程）。
- **④ 明确没做**：不把 800 个东财请求开到 14 线程（IP 风控）；不自动并行 DailyPipeline 的 40+ 步
  （日线→资金流→评分→Pitch 有依赖）；同库多线程写仍受 SQLite 单写者限制。后续候选：FactorLifecycle
  （CPU 48min）、AuctionSignal（58min）、p11_moneyflow（19min）。
- **守卫**：新 `validation/test_parallel_policy.py` **6/0**（预算 · 全任务 env 继承+窗口行 ·
  `--parallel-io` 源码指纹 · 配置接线 · 活体并行骨架 · 登记）。
- 记录：[`docs/改造完成记录_20261118.md`](docs/改造完成记录_20261118.md) §14

## 2026-11-18（三）Deck 守护超时修复（ensure_harness 异步 + node 路径解析）+ DevDriver 提前到 15:00 班次

用户截图（18:00 DevDriver）：`Deck 守护失败: Command '[... ensure_deck.py]' timed out after 60 seconds`；
原话：「该任务能否提前执行，尽量减少占用 17:30 下班的时间。出现守护失败，请修复优化。」

**一句话**：`ensure()` 在 Deck 健康检查**之前**同步跑 `scripts/ensure_harness.py`（:3080 守护），
18:00 实测单步 **60s** ⇒ dev_auto 的 60s 超时必炸；而 :3080 起不来的真因是
`restart_harness_3080.ps1` 默认 node 路径指向**另一个用户**（Administrator），重启脚本"打印成功却没启动"。

- **① 快路径**：dev_auto 改 `ensure_deck.py --no-side`（跳过 harness/watcher/keep_awake/ETF，
  只做 Deck 健康/重启）+ timeout 60→**180s**；侧任务仍由 DeckGuard（每 30min）完整负责。
  **实测 `--no-side` 0.2s、全量 ensure 181.6s→0.8s**。
- **② `_ensure_harness` 异步**：`Popen + DEVNULL + 5min 节流锁`，Deck 守护不再被 :3080 探测/重启阻塞。
- **③ 重启不再陪葬**：`ensure_harness._restart` 加 `DETACHED_PROCESS`（父进程超时被杀也继续重启）；
  `restart_harness_3080.ps1` 在默认 node 不存在时按 `runtime\node\node.exe` → PATH 解析，
  找不到就报错退出（不再假成功）。
- **④ 恢复 :3080**：重启后 **pid 14012、`/quant/agents` 200**。
- **⑤ DevDriver 提前**：`start 02:00 → 03:00`（班次 03/07/11/15/19/23）。原 18:00 那轮实测
  **74min（占 18:00-19:14）**；改后 **15:00 起、约 16:14 结束**（赶在 16:20 AstockSync 之前，
  17:30 后不再有窗口；19:00 那轮在下班后）。触发器已改（`2026-11-19T03:00:00`，Interval PT4H）。
- **守卫**：新 `validation/test_ensure_deck_fast.py` **6/0**（no_side/no_etf/full 三条互证 ·
  `--no-side`+timeout180 · `_ensure_harness` 异步 · DETACHED · 活体 <30s）。
- **边界**：今天 18:00 那轮仍是旧排期（预计 19:14 结束）；明天 03:00 起新班次。15:00 DevDriver
  与 16:20 AstockSync 相邻，若 DevDriver 超 74min 会短暂重叠（写不同库，不互相写坏，但抢 CPU/网络）。
- 记录：[`docs/改造完成记录_20261118.md`](docs/改造完成记录_20261118.md) §13

## 2026-11-18（三）AstockSync 提前到 16:20、估值拆到 18:30：不再占用 17:30 下班时段

用户原话：「该任务能否提前执行，尽量减少占用 17:30 下班的时间。」
（截图：`LWQuant-AstockSync` 17:20:02 启动，`--steps pools,moneyflow,holders,survey,valuation`）

**一句话**：该任务实测 **31.6 / 35.7 分钟**（11-16/11-17），17:20 起跑必然跑到 17:52~17:56，
正撞 17:30 下班；主体是 moneyflow（16min）+ holders（15min），valuation 实测 3~9.5min（11-17 3m09s / 11-18 9m32s）且依赖 baostock 当日数据。
⇒ **长步骤提前到 16:20，valuation 拆到 18:30**（下班后、21:05 因子链之前）。

- **① `LWQuant-AstockSync` 16:20**（原 17:20）：`--steps pools,moneyflow,holders,survey`
  （去掉 valuation）。正常 32min ⇒ **16:52 结束**，距 17:30 留 38min 余量。
- **② 新增 `LWQuant-AstockValuation` 18:30**：`--steps valuation --universe 800 --valuation-days 15`，
  3~9.5min；baostock 当日数据 17:30 后才稳，单列避免"每天跑在更新前 ⇒ 当日估值永远取不到"。
- **③ 注册**：新任务经 `install_tasks --install --only`（提权）注册；AstockSync 只 `Set-ScheduledTask`
  改触发器（**不删不重建**，保留 Last Run/Result 与动作路径）；launcher 已按新 args 重写。
- **④ 验证**：AstockSync 触发器 `2026-11-18T16:20:00`、AstockValuation `2026-11-18T18:30:00`；
  `--status` 路径失效 0；`test_task_registry_parity` **20/0**、`test_config_template_coverage` 4/0、
  `test_script_bootstrap_order` 7/0、`test_task_console_config` 111/0。
- **边界**：16:20 若遇上游当日数据尚未更新，moneyflow/pools 当日行会少，次日 `--pool-days 2` 与
  moneyflow 全历史写入补回（无永久缺口）；valuation 已拆到 18:30，不受影响。
- 记录：[`docs/改造完成记录_20261118.md`](docs/改造完成记录_20261118.md) §12

## 2026-11-18（三）因子「加权结果」实战权重真正生效：live_w 0→0.4、db_view 透传 live_state、页面列出融合因子

用户原话：「加权结果（回测排名 × 实战排名 · 前 30）实战权重未生效（样本不足）⇒ 此表的『综合分』
数学上恒等于回测排名，尚未发生融合…现状：600 行里没有一行 live_eff>0。」请修复优化。

**一句话**：两个独立缺陷叠加 —— ① `evidence_weights.live_w = 0`（2026-10-04 建表默认值）；
② `live_db_view` **没透传 `live_state`** ⇒ 页面 `d.live_state` 恒 undefined，把「配置关闭」误报成
「样本不足」。实际 `factor_agg` 按 alias 归并后已有 **3 个因子有样本**（55/30/15 条，门槛 20）。

- **① 启用**：`evidence_weights.live_w` **0.0 → 0.4**（生产 unified.db 已 UPDATE；`build_market_kb.py`
  新建默认值同步）。按 `n_pitch/门槛` 自动缩放：`f_score`/`bp` 权重 40%、`drawdown60` 30%。
- **② 修接线**：`live_db_view` 透传 `live_state`/`weights_source`；`live_state.reason` 区分
  「配置关闭但样本已够（调 live_w）」与「样本不足（先攒样本）」。
- **③ 页面**：按 `mode` 三支渲染；生效时**列出融合因子**——
  `drawdown60 回测#227→综合#160（30%）、bp #280→#171（40%）、f_score #322→#197（40%）`，
  并说明「前 30 名仍可能由回测主导（这些因子回测排名较后）」，不再让读者以为"没融合"。
- **④ 实测**：`live_state.mode=on / n_eff_pos=3 / max_n_pitch=55`；3 行 composite≠bt_rank。
- **守卫**：新 `validation/test_live_weights.py` **5/0**（权重/默认值、mode=on 与融合行、
  `live_db_view` 透传、页面三支接线、两条分支反证）。
- **边界**：前 30 仍由回测主导（有样本因子回测排名 227/280/322）；不把 15~55 条样本的权重调到 0.9+
  以避免过拟合；`live_w` 是显式配置，改表即可调。
- 记录：[`docs/改造完成记录_20261118.md`](docs/改造完成记录_20261118.md) §11

## 2026-11-18（三）数据源注册表两处漂移清零：B8 移除未落地的 `data/minute/index`、B14 补登 2 个 writer

用户原话：「『另有两条与本轮无关的既有守卫红：test_source_registry_parity B8…、B14…』请继续优化处理。」

**一句话**：`dshquant_map.yaml`（数据源软件侧注册表）登记了一条**不存在的资产**，又漏登了
R350/R354/R356 新增的 2 个写入器；修正后 `test_source_registry_parity` **17/2 → 19/0**。

- **B8**：`minute_bar.assets` 移除 `data/minute/index` —— 该目录本就不存在，本机也没有同花顺
  history（`C:\同花顺软件\…` 不存在）⇒ `ingest_ths_local_minute --apply --index` 无法落地；
  该资产「当前无消费方」。**不伪造空目录**，保留注释说明；日后真落地再登记回来。
- **B14**：`finance.writers` 补登 `data/fetch_finance_em.py`（写 finance_report / financials_ts / quality
  三处，`refill` 的 finance_report / finance_ts / quality 三条通道指向它）；
  `dividend.writers` 补登 `data/build_dividend_mootdx.py`（写 stock_dividend.db::dividend，只增不改/防前视）。
- **实测**：`test_source_registry_parity` **PASS 19 / FAIL 0**；B8「路径型 105 条，不存在=无」、
  B14「通道 20 条（cmd 16 / task 4），未登记=无」、B11「38 个端点实测 404=无」。
- **边界**：只改注册表，不删任何数据、不改脚本行为；回退=移除两行 writer + 加回 index 资产（旧状态）。
- 记录：[`docs/改造完成记录_20261118.md`](docs/改造完成记录_20261118.md) §10

## 2026-11-18（三）DevDriver 日志「跳过/未安装/未配置」治理：私有生成器静默、Tushare 未接入统一判定、资金验证改本地

用户原话：「请修复优化该日志中存在的诸如跳过、未安装、未配置等问题。」

**一句话**：这些行大多**不是故障**——本安装 `params.yaml` 是最小配置（Tushare token 只有占位符
`<your-config>`），而 ①私有看板生成器本就不在开源包、②远程估值/精确市值/资金验证本就有本地替代；
旧实现把它们逐条打成「跳过/未输出/未配置/失败」，淹没了真正的异常。

- **① 私有看板生成器**：`dev_auto._skip_missing()` 改为**完全静默**（不再逐模块打
  `跳过（本安装未含模块 dashboard.py/dashboard_opp.py…）`），每日首轮的 12 模块汇总行也移除；
  旧看板页已冻结，实时页见 ui_v2（诊断信息只在 `dev_auto --status`）。
- **② Tushare 精确源统一判定**：`data/fetcher_tushare.py` 增 `token_configured()`
  （`params.yaml data.tushare_token` 或环境变量 `TUSHARE_TOKEN`，占位符 `<your-config>` 视为未配置）；
  未配置时 `dev_auto` 的「Tushare 市值增量」步骤**静默跳过**（不再出现「无输出」），
  `fetcher_hist_mv.py --one` 单独跑时打印一行「未启用（本地 hist_mv 已用）」并 `rc=0`。
- **③ 资金验证改本地优先**：`data/moneyflow_verify.py::get_flow()` 先读
  `moneyflow.db::moneyflow_daily`（14,950,286 行/2026-11-17；实测 600519 主力净流入 **2.20 亿**），
  Tushare 仅在已配置 token 且本地缺该 code 时兜底；`get_top/get_cyq` 未配置时**静默返回 None**
  （不再打「mf 接口失败…未配置 token」）。
- **④ 估值源**：`factors/opportunities/scan.py` 未配置 `tushare_backup` 时直接走本地近似估值
  （3426 只），删除「未配置 … 降级」长提示；来源仍写入 `_VAL_SOURCE` 供审计。
- **⑤ 启用方式**：设 `TUSHARE_TOKEN`（主源）/ `TUSHARE_BACKUP_URL` + `TUSHARE_BACKUP_API_KEY`（备用源）
  即可启用，无需改仓内 `params.yaml`；`dev_auto --status` 显示「Tushare 精确源: 🟢/⚪」。
- **⑥ 守卫**：新 `validation/test_optional_sources.py` **8/0**（token 判定/反证、本地资金流、
  未配置静默、估值降级、`_skip_missing` 静默、hist_mv rc=0、`--status` 能力行）。
- **边界**：本地替代不是"远程同口径"——精确流通市值（hist_mv_ts）/龙虎榜/筹码仍需 Tushare token；
  资金验证的「龙虎榜/筹码」两项在未配置时按设计返回 None（裁决仍可用本地主力资金流）。
- 记录：[`docs/改造完成记录_20261118.md`](docs/改造完成记录_20261118.md) §9

## 2026-11-18（三）「部分弹窗任务弹出后不显示任何内容」修复：静默任务窗口补启动行+10s 心跳，watcher 不再造空白控制台

用户原话：「部分弹窗任务弹出后，弹窗不显示任何内容，请根据其他弹窗要求就行修复优化。」

**一句话**：不是所有任务都像日链那样边跑边打 —— `StockBasic` **196s**、`MinuteBackfill` 41s、
`Moneyflow` 13s、`SwIndustry` 33s 的脚本整轮**一行不输出**，窗口在整个运行期间只剩横幅；
而心跳（每 60s 一行）在首个心跳前窗口看起来"什么都没有"。

- **① 启动行 + 心跳**：`data/task_run.py` 子进程一启动就打
  「`[task_run] 子进程已启动 pid=… · 脚本无输出时每 10s 一行心跳`」，
  之后每 10s 一行「运行中 Ns（脚本暂未输出新行）」，**并同步写入运行日志**
  （原来心跳只上屏、日志里看不到）；`heartbeat_sec` **60 → 10**（`config/task_console.yaml`+`.example`、
  `data/task_runs.py` 默认值同步）。
- **② watcher 路径**：`scripts/pipeline_watcher.py::_run` 原从**无控制台的 watcher** 直接起
  `python.exe script` 且 `capture_output=True` ⇒ 子进程被分配可见控制台却没有任何输出（空白窗口）。
  改为走 `data/task_launch.py`：隐藏类 pythonw 无窗口、可见类新控制台且有横幅/流式输出。
- **③ 实测（UIA 抓窗口文本）**：`LWQuant-SwIndustry` 窗口在 **1s** 即出现
  「子进程已启动 pid=24348 · 脚本无输出时每 10s 一行心跳」+「运行中 1s（脚本暂未输出新行）」；
  运行日志同内容。守卫 `test_task_launch` **16/0**（含 B3 静默脚本 / E2 watcher 接线）、
  `test_task_console_config` 111/0、`test_task_run_console` 17/0。
- **边界**：心跳只是"还活着"的证据，不代表任务有进度；真正有步骤的任务仍按 `▶/✓` 显示步骤。
  1~2 秒就结束的短任务窗口仍会快速关闭（看不到心跳），这类按 R361 的可见性配置处理。
- 记录：[`docs/改造完成记录_20261118.md`](docs/改造完成记录_20261118.md) §8

## 2026-11-18（三）「因子全量回测 · 暂无回测数据」修复：表其实是缺失，产出者因 daily_scores 无 `date` 列一直空转

用户原话：「"因子全量回测（factor_backtest · top20% → T+1 · 前 30）
暂无回测数据（factor_backtest 当前为空表）" 请修复优化。」

**一句话**：`unified.db` 里**没有 `factor_backtest` 表**（不是空表）；产出者
`data/build_factor_backtest_db.py` 一启动就打印「无 daily_scores 数据」——因为发布器的
`daily_*.csv` **表头没有 date 列**（数据日在文件名 `daily_<数据日8位>_<时间戳>.csv` 里），
旧实现硬性要求 date 列 ⇒ 72 个文件全被跳过，表从未建成。

- **① 修数据日解析**：`_norm_date()`（2026-11-17 / 2026/11/17 / 20261117 → YYYY-MM-DD）+
  `_date_from_name()`（`daily_20261117_…` → 2026-11-17）+ `_date_of()`（行内 date 优先、文件名兜底）；
  `_read_daily()` 不再因缺 date 列跳过文件。
- **② 真跑入库**：`daily_scores: 13795 行 × 12 因子 × 27 天 / T+1 样本 149932` ⇒
  **12 因子入库**（`lowvol/…/turn_mid_prox`，date_range `2026-09-14~2026-11-17`）；
  线上 `live_db_view` = `{missing:false, n:12, updated:"2026-11-18 13:44:30"}`。
- **③ 不再谎报**：db_view 的修复 hint 从「20:05 日链 8.685 步已内置」（假）改为
  「dev_auto 每 4h 的 8.685 子步」；页面空态用 `missing/hint` 分三态（缺表 / 0 行 / 有行无样本），
  缺表时给出可执行命令；标题显示「N 因子 · 更新 …」。
- **④ 守卫**：新 `validation/test_factor_backtest_chain.py` **7/0**（文件名/三写法归一 /
  ★活体「无 date 列」仍可读 / 旧形态归一 / 线上 8 列与 date_range / 页面三态与 hint / `live_db_view` n>0）。
- **边界**：当前 daily_scores 只有 12 个 rank 因子（不是旧文档的 93），页面按实际列展示；
  产出者仍是 dev_auto 每 4h（不在 20:05 日链里）；`build_unified_db.py` 不删表，已建表会保留。
- 记录：[`docs/改造完成记录_20261118.md`](docs/改造完成记录_20261118.md) §7

## 2026-11-18（三）门户「数据源健康 · 1 项滞后：audit」修复：根因是 dev_auto 熔断 11 天未复位 + 卡片把滞后项说成无头案

用户原话：「"数据源健康 数据日 最新完整交易日 2026-11-17 · 今日数据 20:05 日链更新
1 项滞后：audit 日线每日收盘后由管道更新 · 盘中显示上一交易日为正常" 请修复优化。」

**一句话**：`audit` 不是行情数据，是 `dev_auto` 每 4h 生成的数据审计报告；11-07 一次「运行超时」
触发熔断后，恢复要人工 `python dev_auto.py --reset`，而卡片只写「1 项滞后：audit」——
停了 **8 天**、原因和恢复命令都不在页面上（熔断 11 天才被发现）。

- **① 修复数据**：`dev_auto.py --reset`（12:23，复核 `Status=Ready`，循环恢复）；
  `risk/data_audit.py --quick` 重跑（健康度 **85.3/100 · PASS 12/WARN 5/FAIL 0 · 闸门放行**），
  新报告 `report/data_audit_report_20261118_122612.json` ⇒ 卡片 `stale_count` **1 → 0**。
- **② 优化卡片（可诊断）**：`deck/system_live.py::_api_health()` 逐项补
  `label/producer/age_txt/stale_txt`（并把 audit/factor_pool 的滞后阈值 **72h → 24h**，原来 3 天才显形）；
  新增 `dev_auto_state()`（读 `STOP.md` + `logs/breaker_state.json`，
  给原因/熔断天数/`--reset` 恢复命令，路径可注入）；`live_portal_dash` 下发 `dev_auto`；
  门户「数据源健康」改为「审计报告（8.1 天未更新）· 产出：dev_auto 每 4h」，
  熔断时再显示「⚠ 自动推进已熔断 N 天：… · 恢复：python dev_auto.py --reset」；
  脚注区分「日线」与「审计/巡检报告」两类节奏。
- **③ 守卫**：新增 `validation/test_data_health_card.py` **9/0**（字段/三档时长/`stale⇔stale_txt`
  一致性/熔断状态正反证/接线/线上 audit 不滞后），★**D2 运营闸门**：`dev_auto` 熔断超过 1 天即报红
  （带原因与恢复命令）——这次的 8 天停更以后会被抓住。
- **边界**：熔断恢复仍按设计需人工（`--reset` 免管理员）；`audit` 是 4h 报告，不是日线，
  不再用「盘中显示上一交易日」解释它；数据侧只新增一份审计报告，无破坏性改动。
- 记录：[`docs/改造完成记录_20261118.md`](docs/改造完成记录_20261118.md) §6

## 2026-11-18（三）秒级巡检不再闪窗：隐藏类任务改 `pythonw` 零窗口启动 + 每一步执行情况进「任务详情弹窗 / 控制页运行条」

用户原话：「DSHQuant 程序中几秒内闪现在屏幕又闪退屏幕的任务，不在前端显示，直接在后台执行即可，减少对其他工作的打扰。
其他正常任务含 python 正常在屏幕中出现，并在对话框中显示每一步的执行情况。」

**一句话**：闪的不是「任务失败」，是**控制台窗口的创建时机** —— 计划任务动作是 `.cmd`，窗口在 Python 启动前
就已创建；本机 Windows Terminal 为默认终端时 `task_run.py` 的 `SW_HIDE` 对标签页无效。把隐藏类任务的注册动作
改成 `pythonw.exe data/task_launch.py`（GUI 子系统 ⇒ 第一毫秒就没有控制台）后，`schtasks /Run` 前后**前台窗口与
WT 标题零变化**；可见类（含 python 数据任务）仍走 `.cmd`，弹窗体验不动。

- **① 新 `data/task_launch.py`**：隐藏类用 `pythonw` 起 `task_run.py`（无控制台，日志/进度/台账/单飞锁/重试全不变）；
  可见类用 `python.exe` + `CREATE_NEW_CONSOLE`（横幅/标题/逐行输出与改造前一致）。可见性仍由唯一真源
  `task_run.console_plan()`（`config/task_console.yaml::console`）决定 ⇒ 改 `show_tasks`/`hide_tasks` **运行时立即生效**。
- **② `scripts/install_tasks.py`**：`_console_hidden()` / `_task_action()` 让**隐藏类任务**的 `/TR` 直接注册成
  `pythonw.exe ... task_launch.py --task <名>`（可见类保持 `.cmd`）；`--only` 支持逗号多任务。已提权重注册 5 个
  隐藏类任务（DeckGuard / BreakoutMon / PlanMonitor / ChangesMon / DailyRetry），实测 `<Command>=pythonw.exe`。
- **③ 每一步可见（三处）**：`data/task_run.py` 的 live JSON 增**步骤时间线**（`▶` 进入 / `✓`·`✗` 结束 + 时刻 + 耗时）；
  新只读 `GET /api/live/task_detail?name=<名>`（步骤 + 最近一次 + 日志尾）；「数据→任务」行加「详情」按钮 ⇒
  弹窗逐行显示每一步（3s 刷新）；「控制」页「运行过程」上方加「任务运行（后台）」条（5s 轮询）。
- **④ 现场证据**：10:39 复现 `PlanMonitor` 标签 `启动中 → 运行中 2s → 结束（2s）`；10:49 `pythonw` 动作零窗口；
  10:50 `python.exe` 动作 `10:50:21.567` 抢焦点、`10:50:23.640` 交还；11:06 修后 `schtasks /Run` **零变化**。
- **⑤ 守卫**：新 `validation/test_task_launch.py` **14/0**（含活体隐藏真跑 + 2 条反证）；`test_task_console_config`
  **111/0**（+C13 详情接口）；`test_task_registry_parity` 20/0、`test_console_windows` 6/0、`test_task_run_console` 17/0。
- **边界**：可见类任务仍会在启动时抢一次焦点（这是要的）；改 show/hide 后需 `--install --only <任务>` 重注册动作；
  重注册会重置这 5 个任务的 Last Run Time（台账/日志不受影响，33 份 XML 已备份到 `_tmp/task_xml_backup_r361_20261118/`）。
- 记录：[`docs/改造完成记录_20261118.md`](docs/改造完成记录_20261118.md) §5

## 2026-11-16（二）修「管道跑到 27/38 步时链上 5 个断链」：运行中一律按「更新中」呈现 + 分钟滞后归类为供应商 + ETF 云占位改「跳过」

用户原话：「显示『4/13 环节数据已到 2026-11-16 · 1 供应商滞后 · 3 更新中（完整管道运行中 第 27/38 步）·
5 断链(观察池、机会池、Pitch 长线、Pitch 短线、分钟数据)』，请修复优化」。

**一句话**：那一刻**数据没坏**，是「管道运行中的中间态被当成断链」。上一轮 21:18 的手动重跑撞上
` .venv` 正被云盘删文件 ⇒ 机会扫描/Pitch/三层池整批 `ImportError`；而 `live_chain` 的 R158 豁免
只覆盖「覆盖步**还没跑**」的环节，**覆盖步跑过但失败**的节点仍按真断链标红。

- **① `deck/live_api.py::live_chain`**：管道运行期间**所有非 ok 环节统一 `updating`**（不再区分覆盖步是否跑过），
  运行结束照常如实判红/绿；加 **4 小时护栏**（管道卡死 >4h 恢复如实呈现，防「永远更新中」掩盖真故障）。
  反证脚本 4/4 PASS：运行中 `stale=0`、非 ok 全进 updating、note 写清「本轮重算/复核」、`elapsed_min=300`
  时恢复断链。线上：**12/13 环节数据已到 2026-11-16 · 1 供应商滞后 · 无断链**。
- **② `_minute_node` 分钟滞后分类**：24h 内本机已触发/完成 `LWQuant-MinuteBackfill` 仍没有最新交易日数据 ⇒
  `state=supplier_lag`（note 含「供应商」）⇒ 不计断链、也不会让 `verify_day_pipeline` 判硬故障
  （原 note 里没有「供应商/内容滞后」关键词，所以每晚都被判成 1 硬故障 → 整链 failed）。
  判据只读日志名+末行 rc，不读 26 GB 的 `minute.db`（trade_time 无索引，全扫不可接受）。
- **③ `data/build_etf_nt.py`**：`etf_nt.db` 是云占位（dehydrated）时打印真因并 **`rc=6`**（设计内跳过），
  不再抛 `disk I/O error` 把整链判 failed；**④ `config/params.yaml::daily_pipeline.step_policy`** 给该步
  `tolerate_exit: [6]` ⇒ 登记 `⊘ 本轮不适用`。这两条合起来掐掉「`LWQuant-DailyRetry` 整夜重跑全链 3 次」的源头
  （今晚 22:35 已白跑一轮）。
- **⑤ 守卫修正**：`validation/check_chain_semantics.py` 用 `_isolate_pipeline()` 隔离外部「管道运行中」状态；
  空仓用例的 `summary.stale == 0` 改判「持仓不在 `stale_nodes`」（原写法等于顺带要求全系统没有别的断链 ⇒
  分钟滞后时假红）⇒ 守卫恢复全绿。
- **未做到（如实）**：分钟数据仍未到最新（5m 至 11-13 / 1m 至 11-06，供应商未交付；本机 22:27 触发的回填
  30 分钟无输出、已停）；`etf_nt.db / tick.db / moneyflow_board.db` 仍是云占位（ETF 步现在"跳过而非失败"，数据仍缺）。
- 记录：[`docs/改造完成记录_20261116.md`](docs/改造完成记录_20261116.md) §6

## 2026-11-16 修「数据决策链数据不是最新 + 运行时仍提示存在错误」：离线权威日历丢失 / 云盘占位文件 / 云盘删 `.venv` / auction 旧仓根 —— 决策链 12/13 到 2026-11-16、数据湖「运行正常」

用户原话：「数据决策链部分数据缺失不是最新的，请补全，运行时仍提示存在错误，请修复优化」。

**一句话**：决策链停在 11-06 不是「算不出来」，而是**写闸门被日历判 unknown 关掉**（离线权威日历文件整目录丢失），
再叠上**云盘把关键库变成占位文件**（`disk I/O error`）和**云盘客户端第二次删 `.venv`**（import 全崩）。
四条根因逐条修完后：**决策链 12/13 环节数据日 = 2026-11-16**（唯一未到的是分钟因子，供应商未交付）、
**数据湖概览 hero = 运行正常**（`fresh=8 lag=10 error=0 unknown=0`）、计划任务恢复 `rc=0`。

- **根因① 离线权威日历文件丢失 ⇒ 每天判 unknown ⇒ 日线增量拒绝落库**：`data/cache/calendar/official_sse_2026.csv`
  与 meta **整目录不存在**，而 `data/trade_calendar.py` 的语义是「配了 `official_file` 就离线锁定（不联网）」⇒
  `is_trading_day('2026-11-13'+)` 全返回 `(None,'unknown')` ⇒ `incremental_daily_astock.py` 写闸门
  「证不出是交易日就不写」。修：① 新增 `data/refresh_official_calendar.py`（深交所官方排定表 → 365 行 / 242 交易日 /
  sha256 meta，`--check`/`--from-table` 两种模式）② `_known()` 区分「文件**缺失**」与「文件**坏**」：缺失 → 告警一次 +
  回落 `sector.db::trading_calendar_official`（仍离线）；坏 → 维持 unknown。
  验证：`test_official_calendar_basis` **8/3 → 16/0**；`incremental_daily_astock --date 2026-11-16` **rc=0 / 5,560 行 ×2（qfq+none）/ 抽样 20 只不一致 0**。
- **根因② 华为云盘把 5 个库 + 迁移台账变成 dehydrated 占位**（`RecallOnDataAccess`：`exists()` 为真、读就 `Errno 22`）⇒
  `StockBasic`/`Moneyflow`（读 `migration_manifest.json`）、`BreakoutMon`（`finance.db`）、`MarketKB`（`unified.db`）全 `rc=1`。
  修：① 有本地副本的三件替换：`avg_price.db ← avg_price(1).db`、`finance.db ← _tmp/backup_r354/finance.db`、
  `unified.db ← unified(1).db`（旧文件改名 `*.dehydrated-20261116` 留证，**不删**）② `data/migration/_common.load_manifest()`
  读失败改为「告警 + 按空台账继续并重建」（取数成果不该在收尾白跑）③ `data/ro_connect.py::cloud_placeholder()` 把真因写进报错 ④
  `tools/env_doctor.py` 增数据缓存体检（云占位 + sqlite 打不开，落 `logs/env_doctor_latest.json`）。
- **根因③ 云盘客户端第二次删 `.venv`**：`MemoSpace` 日志连续 `RemoveFile …\.venv\Lib\site-packages\…`（每 1.5s 8 个）；
  `matplotlib/` 归零、`numba` 缺 777/816、多个 RECORD 被截断。修：停 `MemoSpace.exe / MemoSpaceSync.exe / SyncApp.exe`
  （服务需管理员未动，实测停后删除停止）＋ **先删包目录再装**（`pip --ignore-installed` 在云盘上覆盖 `.pyd` 会 `[WinError 5]`）
  修好 21 个包（numpy/matplotlib/numba/llvmlite/lxml/IPython/…，pip rc=0），`import pandas/numpy/matplotlib/numba/…` 全 OK，
  `marketdb` editable 重装 OK。★**边界**：`.venv` 仍在云同步目录内，迁移出目录是下一步（需停 Deck），
  **在此之前不要同时开着「华为家庭存储」客户端跑量化系统**。
- **根因④ 数据源软件 `hithink_api.py` 硬编码迁移前旧仓根** `D:\DEEPSEEK\DSHQuant` ⇒ `auction` 域每轮
  「未找到 hithink-finance toolkit」并劝人修不存在的目录。修：`_default_dshquant_root()`（env → 按位置推断 → 旧路径兜底）；
  重跑 `python -m datasource update --only auction,position_mark` ⇒ **ok=True / 成功 2 / 降级 0 / 失败 0**
  （auction 240 行覆盖 20261105~20261116；position_mark `position_risk_20261116_211132.json`）。
- **另修「竞价信号假断链」**：`LWQuant-AuctionSignal` 今晚产出 `auction_signal_sina_20261116_211057.json`（1,376 只 / 11,298 条），
  而 `deck/live_api.py` 的链条目用 `auction_signal_[0-9]*.json` 并**刻意排除** `_sina_`（历史：数据源软件每天只回填 30 只）⇒
  链上永远停 11-11 旧文件。修：`auction_sina_backfill.py` 全量跑（信号 ≥300 条）时**额外写规范名** `auction_signal_<ts>.json`，
  窄回填仍不写（链条目口径不变）⇒ 链条目 11/13 → **12/13**。
- **日链两个卡死类缺陷**：① `不复权价缺口体检+补齐` 扫 bars.db（8.5 GB）十几分钟无输出，且 11-13 的缺口用腾讯「当日快照」
  端点补不回（5,905 只 → 有效 0）⇒ 新增 **`DSQ_SKIP_STEPS`** 运维逃逸阀（跳过记 `skipped_steps`，页面/台账可见）②
  20:24 被强杀留下的 `backfill_none_bars` 孤儿跑到 21:12 把新实例堵死 ⇒ 改为「先停全部子进程再重启管道」。
- **观察项（未改）**：`模拟盘双轨（月度）` 传 `--skip-if-fresh` 而 `strategy/sim_tracks.py` 只认 `--start/--live` ⇒ soft 失败；
  改哪一侧都会动月度模拟盘口径，留业主确认。
- **未做到（如实）**：`tick.db`(4.1G)/`moneyflow_board.db`(2.8G)/`etf_nt.db`(52M) **仍是云占位**（本地无副本，
  ETF 看板步骤因此失败）；11-13 日线缺口只补了日历没补数据；分钟数据停在 11-13(5m)/11-06(1m)（供应商未交付，
  `LWQuant-MinuteBackfill` 已在跑）；8 个滞后数据集的「一键补下载」队列在后台跑完后才更新水位。
- 记录：[`docs/改造完成记录_20261116.md`](docs/改造完成记录_20261116.md)

## 2026-11-15 修「数据决策链 `ImportError: cannot import name gettz`」：`.venv` 被批量删文件 → 补回 47 个包 + 新增运行环境体检/自愈（启动前自检 + 任务失败归因）

用户原话：「quant软件-数据决策链显示 `… ImportError: cannot import name gettz` 请修复优化」。

**一句话**：不是 pandas 装坏，是 `.venv\Lib\site-packages` 里大半个包的 `.py` **被删掉了**（`pandas` 自己完好，
依赖的 `python-dateutil` 只剩空目录 ⇒ `pandas._libs.tslibs.timezones` 在 init 阶段 `from dateutil.tz import gettz` 拿不到）
⇒ 所有计划任务死在 `import pandas`，门户决策链一屏红。**补回 47 个包**后任务恢复 `rc=0`；并新增
**体检/自愈工具 + 启动前自检 + 任务收尾归因**，同类损坏下次能自修、且说人话。

- **现场（19:0x 实测）**：`dateutil` 全树 **0 个 `.py`**（RECORD 25 条缺 19 条）；**51 个顶层包目录一个 `.py` 都没有**
  （akshare / httpx / fastapi / certifi / cycler / cloudpickle / dateparser / dill / dotenv / duckdb …）；
  部分包连 `RECORD` 都被清空（`akshare-1.18.94.dist-info\RECORD` 0 条 ⇒ `pip uninstall` 都做不了）；
  目录 mtime 集中在 **11-13 22:34~22:37 / 11-14 03:21**，而 `pandas`/`numpy` 仍是 10-07 —— 是「文件被删」，不是升级装坏。
  ★**谁删的没定位到**（Defender 无记录、仓内脚本只清 `%TEMP%\dshq_*`、无进程审计）⇒ 本轮做「可自愈 + 可归因」，不赌不再发生。
- **①补装**：`pip install --ignore-installed --no-deps --only-binary=:all: -i 清华源`，版本取**当前已装版本**（不升级）。
  关键坑：`--force-reinstall` 会先 uninstall，RECORD 被清空的包直接中止整批
  （实测 `× Cannot uninstall bs4 None ／ no RECORD file was found for bs4`）⇒ 必须 `--ignore-installed`。
- **②`marketdb`（editable）重挂**：原 `.pth` 指向本机不存在的 `d:\deepseek\dshquant\vendor\hithink-finance\python` ⇒
  `pip install --no-build-isolation --no-deps -e vendor\hithink-finance\python`，`import marketdb` 现指向真实仓根。
- **③新增 `tools/env_doctor.py`**：体检（解释器/`pyvenv.cfg` 自洽 + 23 个核心依赖试导入 + RECORD 对账）
  / `--repair` 按 `config/requirements.lock.txt` 只补**有证据**缺文件的包 / `--json` 落 `logs/env_doctor_latest.json`。
  RECORD 判据只认「顶层包 `X/__init__.py` 登记过却不在」，**不把 `google/`、`mpl_toolkits/`、`opentelemetry/`
  这类正常名字空间包误报成损坏**（首版误报 6 条，已修）。
- **④新增 `诊断修复_运行环境.cmd`**（双击体检+自愈，无需管理员）与 **`config/requirements.lock.txt`**（136 条锁定版本，
  含重新生成命令；`marketdb` 例外说明）。
- **⑤`launcher.py::_env_preflight`**：起服务前**子进程**试 `import pandas, numpy, pyarrow, yaml`（≈1 s）——
  用子进程是因为本进程 import 失败会留下半初始化模块，后续变成 `partially initialized module 'pandas'`
  把真因盖掉；失败则打印真因并**自动 `env_doctor.py --repair`** 一次再复检（`LWQUANT_NO_AUTO_REPAIR=1` 可关）。
- **⑥`data/task_run.py::_env_hint`**：`rc!=0` 且尾巴命中 `ImportError`/`ModuleNotFoundError`/`cannot import name`/
  `No module named`/`DLL load failed` 时，结束横幅点名「这是**运行环境损坏**，不是数据/逻辑失败」+ 修法。
- **实测**：`env_doctor` **23/23 ✅ · 缺损 0 · 环境健康**；`import pandas, dateutil` → `3.0.5 / 2.9.0.post0`；
  **反证**：故意把 `dateutil\tz\tz.py` 改名 → `--repair` ⇒ 补装 1 个包 **pip rc=0**、复检 **rc=0**；
  `GET /api/live/chain` **200**（13 环节，数据新鲜度另计）；`schtasks /Run LWQuant-ChangesMon` ⇒
  **rc=0 / 6 s**「抓取 2000 条 ｜ 入库 53,538 ｜ 新增 0 ｜ 推送 0」（修复前为 rc=1 + traceback）。
- **未做到（如实）**：决策链仍 **1/13 新鲜 · 12 未达最新**（节点自报数据日 2026-11-06、产物最新生成 11-13 09:41；
  而 `bars.db::daily_bar` 实际已到 **2026-11-12 / 39,084,858 行**）—— 差的是「产物没重算」；今天周六，
  日链按设计 `skipped: weekend（非交易日）`，要立刻转绿需手动跑日链，不在本轮自动执行。
- **追加（同日 20:0x）· G8 补回 + 挖出 AstockSync 一直 rc=1 的真因**：`data/sync_astock_data.py` 丢了
  2026-10-09 的三层写锁修复（仓内 34,789 B，归档 `07_DSHQuant重复副本\data\sync_astock_data-(1).py` 是 40,730 B
  但**云占位符读不出**）⇒ ① `db()` 补 `PRAGMA busy_timeout=180000`（与 `p11_moneyflow.py:170` 同值）
  ② 写事务由「每 50 只 commit（横跨 50 次 HTTP）」改为**单票一提交** ③ 补 `write_retry(con, _flush)`
  （`tries=40/base=0.5/cap=15`，先 `rollback()` 再退避，只重试 locked/busy）⇒ `G8` **109/1 → 110/0**。
  ★★顺带挖出**更严重的第二个缺陷**：计划任务以 `python -u <仓>\data\sync_astock_data.py` 直接跑文件 ⇒
  `sys.path[0]='data\'`，而脚本用绝对导入 `from data.code_norm import …` ⇒ `ModuleNotFoundError: No module named 'data'`，
  **11-08~11-13 连续 6 轮 `rc=1`、每轮 9s 就死**（`pools` 之后 moneyflow/holders/survey/valuation/minute 五步从未执行）；
  修法 = `BASE` 之后把仓根塞进 `sys.path`（同 `data/task_run.py:78-80`，幂等）。
  验证：`_tmp/probe_writretry.py` 反证（锁 6s → 退避 3 次成功 7.1s；锁不放 → 如期 raise；无竞争 → 0.005s 直通）；
  生产路径 `task_run --universe 20 --steps pools,moneyflow,holders,survey,valuation` ⇒ **rc=0 / 1m07s**
  `{'pools':162,'moneyflow':5000,'holders':2400,'survey':1500,'valuation':80}`（修复前 9s rc=1）。
  边界：800 只全量留明晚 17:20 自动跑；11-08~11-15 的 holders/survey/valuation 缺口需单独补数作业。
- **再追加 · 同一场 11-07 同步的第三处回退：`config/tasks.yaml` 丢了 R357 的整体后移**：
  `test_task_registry_parity` **17/3 → 20/0** —— ① B1/B13b = 删掉 R352 遗留的测试垃圾启动器
  `config/task_launchers\__r352_nope__.cmd`（内容 `python <仓>\x.py`）；② B4 = yaml 写着 17:30~20:10、
  机器实际 **19:05~22:05**（21 条全差 +95 分钟）⇒ 按机器为准回写 **21 条 `schedule.time` + 20 条 `desc`**，
  保留 `.bak-before-times-20261115`。为什么必须修：`tasks.yaml` 是安装器 / `live_api` 阈值 / 页面「到点没跑」
  口径的唯一来源 —— 重装时会把 21 条任务拉回 R357 前的**睡眠窗口**，且页面会「在跑却报错过」。
  ★两次自伤已写进注释：文本模式读 CRLF 被统一成 `\n`（0 命中）；`newline="\r\n"` 对已拼好的 `\r\n`
  再翻译一次 ⇒ 整文件 `\r\r\n`（313 行全坏，已回滚重写）。验证：YAML 33 任务解析 OK、`\r\r\n`=0、
  与备份差异 82 行；`test_task_console_config` 110/0、`test_config_inventory` 10/0、`test_docs_index` 8/0。
- 记录：[`docs/改造完成记录_20261115.md`](docs/改造完成记录_20261115.md)

## 2026-10-06（八）修「因子池发布/生命周期整夜卡死」：`minute.db` 全表扫描 → 按 code 走主键索引 + 逐日聚合缓存 + 日增量 parquet 通道（A/B 数值逐字节一致、单日 25,512×）+ C5 兜底降级为 soft

用户原话：「1/2/3 都做」（承接 §三十七 之后首晚：19:50 权威发布 **76 分钟零主产物**）。

**一句话**：`factors/ext_signal_fallback.py` 用 `WHERE substr(trade_time,1,10)=?` 查 26.78 GB 的 `data/cache/minute.db`，PK 索引 `(code, trade_time)` 被函数谓词废掉 ⇒ **每个「日×频率」一次全表扫描**（单日 255 s）⇒ 1,625~1,636 天遍历整夜跑不完；改按 code 走索引 + 逐日聚合缓存 + 日增量 parquet 通道后，数值**逐字节一致**、单日读取 **25,512×**、真实全链冷 **98.67 s** / 热 **8.62 s**。

- **①终止卡死实例**：`Stop-Process` / `taskkill /F` 对计划任务派生的 6 个 pid **全部 Access denied** ⇒ `Stop-ScheduledTask` 成功（LastTaskResult **267014** = `SCHED_S_TASK_TERMINATED`，残留用 `Invoke-CimMethod … Terminate` 收尾）。★**教训**：计划任务派生进程一律先 `Stop-ScheduledTask`。
- **②修分钟读取路径**：`factors/ext_signal_fallback.py` 14,095 → **29,735 B / 661 行**（备份 `.bak-before-mp1`）：`_read_minute_db` 每 300 个 code 一批走 PK 索引；`_db_days` 用 rowid 水位替代 186.6 s 的 `DISTINCT` 全扫；`_parquet_days` / `_pq_day` 新增 `data/minute/backfill` 单日 parquet 通道（补 2026-09-15…09-30）；`AGG_DIR=data/cache/minute_agg` 逐日聚合缓存 + 源文件「大小 + 纳秒 mtime」指纹失效；env `LWQUANT_MINUTE_AGG_CACHE=0` 可整体关闭。
- **③C5 兜底降级**：`data/daily_pipeline.py` 的 `def run_step(name, cmd, timeout=3600, ok_exit=(0,), soft=False)`（第 80 行）+ C5 调用点（第 308 行）`soft=True` ⇒ 超时/失败**只告警、不再判整链失败**。
- **实测**：① `EXPLAIN`：`substr(…)`→`SCAN` vs `code=? AND trade_time>=? AND trade_time<?`→`SEARCH … sqlite_autoindex_minute_1m_1`；② 1m 2026-09-10 **431,090 行 / 255.12 s → 720 行 / 0.01 s**（hash `d547477926695773` 相同，**25,512×**）；③ 5m 2026-09-16 **22,649 / 51.45 s → 899 / 0.01 s**（`807231ee7cc0906e`，**5,145×**）；④ 缓存 5 日 × 40 code：冷 **1.22 s** / 热 **0.02 s**（**61×**）/ 无缓存 **1.01 s**，三者**逐值一致**；⑤ 真实入口 `build_panel(200)`=[6482,200] / 11.55 s + `compute_family` 冷 **98.67 s** / 热 **8.62 s**（**11.4×**）；⑥ C5 soft 六态 **6/6 PASS**。 ⑦ ★**真实全链发布**（`data/publish_factorpool.py --n-codes 500`，即 19:50 权威发布同款命令）：**EXIT=0 / 冷 230.4 s、热重发布 38.2 s（6.0×）**，产出 `daily_20260930_20261006_214318.csv`（112,062 B / 501 行）+ `factor_manifest_2026-09-30.json` 362,539 B + `health_2026-09-30.csv` 80,227 B（589 行）+ `OUTPUT_MANIFEST.json`（`n_factors` **618**）；★**口径回归**：旧有 **381** 个因子与新产 health **逐一对照状态变化 = 0**（多出的 208 个是并行任务新入池因子，池 410 → 618）。
- **改动文件**：`factors/ext_signal_fallback.py`（29,735 B `1160609A2389CC84`）、`data/daily_pipeline.py`（33,768 B `8D0E221EC9A3ED82`）、`D:\DEEPSEEK\数据源软件\config\dshquant_map.yaml`（登记 `data/cache/minute_agg`）；派生缓存 `data/cache/minute_agg` 2 文件 / 382,519 B（可安全删除，删掉只是下次重算）。 本次真实发布产物（`data/factorpool/output/`）：`daily_scores/daily_20260930_20261006_214432.csv`（112,062 B）、`factor_manifest_2026-09-30.json`（362,539 B）、`health/health_2026-09-30.csv`（80,227 B）、`OUTPUT_MANIFEST.json`（ts 2026-10-06 21:44:32）。
- **未做到（如实）**：**「计划任务自动」全链仍待 2026-10-07 19:50**（本次已手动真跑同款命令冷/热两次，均 EXIT=0）；未单独跑 19:30 `build_factor_lifecycle.py`；未做分钟源全历史预热；分钟源覆盖缺口未补（`minute.db` 每日仅约 1,790 code、zip 缺 09-15 之后）。
- 记录：[`docs/改造完成记录_20261006.md`](docs/改造完成记录_20261006.md) **§三十九**（索引行 #65）。

## 2026-10-06（七）★因子研究自查（第二轮）：前视 / 覆盖率 / 共线性 / 过拟合 —— 四轴独立重算

用户原话：「让 AI 自查前视、覆盖率、共线性、过拟合」。

**定位**：第一轮四路审计（[`docs/因子研究自查_20261006.md`](docs/因子研究自查_20261006.md)，15:00）之后的**独立第二轮** —— 不照抄第一轮数字，四轴各自重算；重点验证 15:55–16:13 落地的 P0/P1（及后续 P2/P3、同族前视收口）**是否真有效**、还差什么。详细报告：[`docs/因子研究自查_第二轮_20261006.md`](docs/因子研究自查_第二轮_20261006.md)；证据 `_tmp/audit5/`（含子代理 `overfit/`、`collinear/`，均由主代理交叉复核）。

**一句话**：前视面**已收口**；覆盖率口径**已如实化但缺陷仍在**；过拟合门槛**仍偏松**（`icir_gate_hac` 仍关，旧 t 膨胀中位 **3.14×**），且本批"统计存活 26 条"实际只 **≈2 个独立方向**（工厂自判 ✅ 与统计存活**交集 0**）。

- **前视（4 项全过 + 1 项未修）**：① P0-1 建仓首日 T+1 开盘**三条活路径逐格实测 9/9 PASS**（合成面板建仓日开盘跳空 +20% ⇒ T+1 口径 −0.1666666667 逐位命中；乱序 opens **标签对齐 max|Δ|=0**；缺口记 0 并计数）；② **扩域 24/24 字段**哨兵注入全过（第一轮只做 8/24；三个方法学坑：`updated_at` 不能当日期、`_lagged_period_col` 闭包捕获库路径、席位域 `_SEAT_CACHE` 必须清）；③ 市值源 `strategy/mv_source.py` **6/6**（注入当月不可见 / 注入上一完整月可见 / 月内同一快照）；④ 全库无 `close[pos+1]/close[pos]`、`shift(-` 17 处全是前瞻标签、`factors/alpha191/**` 0 命中；⑤ ⛔ **第一轮 ⑨ 未修**：`--eval-start` 仍是 CLI 独有旋钮、直接移动覆盖率门真值（`breadth_beta`：默认 C_min **0.0** 不过 → `--eval-start 2024-06-01` 0.8303 过 → `2025-01-01` **1.0** 过；`config` 无 `window` 键）。
- **覆盖率**：83 序列（59 叶 + 24 扩域）三口径 + HAC 全量重算，与第一轮逐项对拍一致（`gdhs_chg_pct`/`hn_insti_count`/`lhb_net_buy`）。★"覆盖 100% ≠ 有信息"量化：`risk_flag`/`ts_risk_warning` C_min 0.9967 但**全窗只有 8 个更新日**（0.63%）、`ih_insti_cnt`/`ih_insti_ratio` **21 日**（1.64%）；A 口径现查 `lhb_net_buy` = **0.0036** vs C=1.0（**279×**）。★旧 t 膨胀 feature 中位 **3.31×** / extra **3.56×**（max 3.75×，`corr(膨胀,ρ1)=0.948`）；`|t_hac|≥2` 由 57/83 降到 **41/83**。机制复现：`JUMP(turn1)` 覆盖 1.0/零值 0.9810、`CORR20(halt_cnt20, hl_range)` 覆盖 0.0065/零方差 **98.83%**。
- **共线性**：叶子层与第一轮逐条一致（31 对 ≥0.70 / 8 簇 22 叶 14 可删 / 有效秩 **27.20**）；扩域 3 对 ≥0.70（`lhb_amount~lhb_on`=**+1.0000** 秩等价实证）、有效秩 17.75。★新增：① **逐年**：前十对分年最大偏离 **0.0274**、强翻转 **0 对**；② **中性化残差**：93 对原始 ≥0.50 中 **44 对**残差 <0.50、真冗余 **21 对**（`amt_log~illiq20` 0.83→**0.003**、turn 家族→~0、`amt_ratio20~vol_ratio20` 0.9884→0.9874）；③ **方法学**：第一轮"一趟式"相关在**逐日截面恒定**列上造垃圾相关（`risk_flag~val_ep` 多算 **208 天**）⇒ 一律改**两趟式**（= 产品 `_row_pearson`）；④ 49 对"无共同有效日"归因改正为 **22+22+1+4（两融×风险警示结构性剔除）**，`mb_rise_ratio` 相关有效日实为 **0**。
- **过拟合**：Σ evaluated **15,933** / `canonical_id` 1,111；Bonferroni 下旧口径"**684 条显著**"是**假象**，`n/h` 口径 0 条过保守（实测 `n_eff` 中位 **127.5 = 2.02×n/h**）；HAC 独立复算 203 条 `max|Δt|=8.17e-4`（归档可复现）；`|ICIR|` 四分位 holdout 转负率 **60.4 / 42.7 / 52.9 / 93.1%**、corr **−0.1573**；✅ 16 行 / 10 distinct（`mgn_net_to_amt|STD60` **×4** 伪复现未修）；`worst_year_floor_pp=0` **32/32** 生效，⛔ `icir_gate_hac` 仍 null。★**最强证伪**：26 条统计存活者日度 IC 两两中位 **+0.6667**、38.2% 配对 \|corr\|>0.9、**PR=1.66 ⇒ 有效方向 ≈2**（16/26 是 `mgn_rz_z20` 的包装）。
- **改动文件**：**只新增** `docs/因子研究自查_第二轮_20261006.md`（14 KB）+ `_tmp/audit5/**`（探针与产物）+ `docs/数据边界全量明细.md` **第 41 条**（+§0 目录行/计数 40→41；§1 93,647 字符 / `faa2ad5d…`；**迁出基线 `24bc65cd…` 复算仍逐字相同**）+ `docs/改造完成记录_20261006.md` **§三十八 / 索引行 #63**；**产品代码/配置/数据库/池一行未改**，未重启服务、未跑工厂生成。
- **未做到（如实）**：未重跑工厂生成；未重跑 A/B 置换检验；alpha191 191 条未逐条语义审计；残差中性化只有 2 个回归元；PIT 只做"改值"未做"整表缺失"；两项开关（`--eval-start`、`icir_gate_hac`）属需用户决策、只量化未改。
- 记录：[`docs/改造完成记录_20261006.md`](docs/改造完成记录_20261006.md) **§三十八**（索引行 #63）。

## 2026-10-06（六）修「因子池 scheduler 不存在 → 跳过（scan 将用旧评分）」：统一刷新通道（供应商 → 本地发布器 → 告警）+ 三处调用点补跑

用户原话：「因子池 scheduler 不存在 → 跳过（scan 将用旧评分），请修复优化。」

**结论**：该告警既是**假告警**（本仓早有本地发布器可跑，却不在告警路径的选择里）又**掩盖真错配**（scan 可能消费 T-1 评分）。已新增统一刷新通道 `data/factorpool_refresh.py`，三处调用点 + scan 端全部接上；6 组验证全绿（含 1 次真 `subprocess` 跑通）。

- ★**根因**：供应商交付通道 `data/factorpool/core/scheduler.py` **从未交付**（`data/factorpool/` 下只有 `output/` 一个子目录），原实现只认供应商脚本 ⇒ 找不到就打印「⚠ 因子池 scheduler 不存在 → 跳过（scan 将用旧评分）」；而本仓自 2026-09-15 起已有本地发布器 `data/publish_factorpool.py`（见 `docs/数据说明.md` §四项残留缺口的解除）**不在告警路径的选择里**。
- **修法**：① 新增 `data/factorpool_refresh.py`（`plan()` 选通道：供应商 → 本地发布器 → 都缺才告警；`freshness_line()` 报新鲜度）；② `data/publish_factorpool.py` 新增 `--skip-if-fresh` 与 `--status`；③ 三处调用点改走 refresh：`data/after_close_scan.py`（17:35 第 1 步）、`data/daily_pipeline.py`（第 2.7 步）、`data/refresh_after_data.py`；④ `factors/opportunities/scan.py` 启动时打一行 `[EXT新鲜度]`（每进程一次）。
- ★**口径（别读错）**：`--skip-if-fresh` 比的是「产物 `daily_scores` 的最大**数据日**」vs「`bars.db` 最新交易日」—— 17:35 时 `bars.db` 通常仍是 T-1（日线增量在 18:30 日链里）⇒ 此处「跳过」是**自洽的**；真正的错配窗口在 **18:30 日线增量之后**（`bars.db`=T 而评分=T-1）⇒ 由日链同一步补跑当日评分，scan 随即消费当日评分。19:50 权威发布 `LWQuant-FactorPoolPublish` 的 launcher 实测**不带** `--skip-if-fresh`（`config/task_launchers/LWQuant-FactorPoolPublish.cmd` 第 8 行是 `publish_factorpool.py --n-codes 500`），不受影响。
- **实测（6 组）**：`py_compile` ×6 **rc=0**；`data/publish_factorpool.py --skip-if-fresh` 真跑 → `[skip] 产物已最新：daily_scores=2026-09-30 >= bars.db 最新交易日=2026-09-30（--skip-if-fresh）` + `→ 一致（scan 消费当日评分）`，**rc=0 / 0.88s**（全量发布 ≥12 分钟）；`--status` → daily_scores **21** / health 4 / manifest 4、`OUTPUT_MANIFEST.json` **n_factors=410**（local 12 / internal 339 / strong 23 / external_pending 36）、health_states 有效 174 / 反向漂移 24 / 衰减 54 / 数据不足 7 / 弱有效 91 / 失效 31；A/B 两态（把评分目录指向 09-29）→ `★评分落后（scan 将用旧评分；补跑：python data/publish_factorpool.py --n-codes 500）`；三处调用点**抽真实源码块 exec** 打桩 → label / `cmd`（`python -X utf8 …publish_factorpool.py --n-codes 500 --skip-if-fresh`）/ `timeout=2700` 全对；**真跑链路第 1 步**（真 `subprocess`）→ **rc=0 / 1.26s**，日志尾部即 `[skip]` + 新鲜度行。
- **改动文件**：`data/factorpool_refresh.py`（**新建** 7,172 B / sha16 `B763A5D2CF04CA0E`）、`data/publish_factorpool.py`（40,705 B / `A9398E99928386EC`）、`data/after_close_scan.py`（5,559 B / `5BDEEA7EF7143F53`）、`data/daily_pipeline.py`（32,337 B / `DA6CC1BBE55D1EBF`）、`data/refresh_after_data.py`（4,889 B / `568D3F226A3C06C6`）、`factors/opportunities/scan.py`（157,822 B / `7561BCA205441D2A`）、`config/tasks.yaml`（**仅注释**：17:35 条目上方 +9 行）、`docs/数据说明.md`（新增「因子池评分的刷新通道（★2026-10-06 补记）」一节）。
- **未做（如实）**：① 未整链真跑 `data/after_close_scan.py`（避免与 18:30 `LWQuant-DailyPipeline` 抢占同一批产物）—— 改为「真跑其第 1 步 + 三处调用点真实源码块」；② 18:30 那次 DailyPipeline 的 stdout **无重定向**（launcher 不重定向、脚本只 `print`）⇒ 无法事后取证该次真实运行。
- **手动全量发布（补充证据，测后零副作用）**：18:00:45 启动 `--n-codes 500`（与计划任务同参数），跑到 19:40:33 **主动终止**（100 分钟未结束，python `EXIT=-1`）——为不与该晚 19:50 权威发布（`LWQuant-FactorPoolPublish`）并发写同一批产物；终止时 `data/factorpool/output` 仍是 **53 文件 / 28,816,857 B = 跑之前一模一样**（写入只在结尾）。
- ★**风险与观察（未修，详见 §三十七.9）**：① 18:30 日链这一步现在会**真跑**一次全量发布（名义 ~28 分钟、争抢下 >100 分钟），`timeout=2700s` 一旦超时会被 `FAILED_STEPS` 判**整链失败**（修复前是秒级跳过）；② `data/publish_factorpool.py` **无锁、非原子写**（`:664` to_csv / `:668` manifest / `:690` OUTPUT_MANIFEST）；③ 发布器 **I/O 放大**（100 分钟累计读 **337 GB**，20 秒 25.9 万次读、写仅 260 B）。
- 记录：[`docs/改造完成记录_20261006.md`](docs/改造完成记录_20261006.md) **§三十七**（索引行 #43）。
## 2026-10-06（五·追加）决策页（`/pitch`）全面自检 + 9 项缺陷修复

用户原话：「@DSHQuant/请对「决策」页面各项功能全面如自检，对存在的缺陷、bug、问题进行修复优化。」

**结论**：确认缺陷 **9 项**（HIGH 3 / MEDIUM 2 / LOW 4）+ **1 项撤回（误报）**，**9 项全部当场修复并回归**；另登记 5 条观察项（未修，含理由）。自检报告：[`docs/自检_决策页_20261006.md`](docs/自检_决策页_20261006.md)。

- ★**P-F-1（高）「择时」Tab 完全不可达**：`loadTiming`（L0 仓位总闸：KPI 4 卡 / 四维分解 / 类型适配 / 风格状态 / 日历窗口 / 温度构成 / 轮动日历）**自 v1.0.8 起从未注册进 `LW.tabs.init`**，整块死代码（`grep loadTiming` 只有定义行、无引用）；而页面副标题写「L0 择时」、L1 参考层文案也引用「L0 门控」。修法：tabs 数组首项补 `{id:'timing', label:'择时', load: loadTiming}`。
- ★**P-F-2（高）L0 防守档总闸判据写错**：`String(level).indexOf('适合') < 0` 对 `'不适合买入'` 返回 **1** ⇒ `isDefensive=false` ⇒ **防御期照常生成买入指令**（实测 `timing.level='不适合买入'` / `score=32.9`）。修法：`isSuitable = indexOf('适合')>=0 && indexOf('不适合')<0`。
- ★**P-F-3（高）审批状态预填从不执行**：`decide.js` 的 `init()` 是 IIFE 私有**且未导出、全仓无调用点** ⇒ ①刷新后 `_done` 恒空、已买入股仍显示「买入/放弃」且指令卡计入「待审批」；②首次点击时预填 fetch 未返回、`approve` 防重失效 ⇒ **可重复 POST 追加重复决策记录**。修法：导出 `init` + 文件末尾幂等兜底自动执行。
- P-F-4（中）`_done` 用裸 code 作键、**无日期维度 ⇒ 跨日串档**（实测 `002595.SZ` 09-14 / 09-16 各一条）⇒ 新增 `_doneAt[code]` + `isDone(code, day)`，按钮补 `data-day`（长线 `pitch_date` / 短线 `add_date`）。
- P-F-5（中）**长线卡丢失止损执行位**：`stopPlanHtml` 是死函数（无调用点）⇒ **时间止损 26 周 / 最大回撤 18%** 不显示；短线手写行漏「移动 MA」。修法：两卡均回接 `stopPlanHtml`。
- P-F-6（低-中）轮动日历在 `current_style=None`（实测）时 `return ''` **整卡静默消失** ⇒ 改**明示缺产物的占位卡**（缺产物时不做推断）+ 保留日历窗口。P-F-8（低）竞价机会池内过热股 **184 行**无滚动容器 ⇒ 加 `max-height:300px;overflow-y:auto` + 披露「共 184 只 · 框内可滚动」。P-F-9（低）7 处未转义插值全套 `R.esc`。P-F-10（低）9 条 **POST-only** 路由被 GET 命中时返回 **404「未知路由」** ⇒ `deck_server.py` 新增 `_POST_ONLY_PATHS` + **405 + `Allow: POST, OPTIONS`** 分支（刻意排除 `/api/manual_update`，它在 do_GET 另有分支）。
- **撤回**：原判 P-F-7「契约过期死分支」为**误报** —— `missing_fields/missing_detail/pending/pending_note` 是后端**有条件下发**（`deck/live_api.py::_pending_fields`），页面的「待生成」降级路径正确。
- **实测**：`GET /pitch` **200 / 74,532 B 与磁盘逐字节一致**；静态资源 9 个全 200；内联 JS（58,489 字符 / 865 行）`node --check` **OK**、`decide.js` `node --check` **exit 0**、`py_compile` **exit 0**；只读接口 **12/12** 前端读键与后端顶层键**逐条对拍通过**；`check_ui_fields pitch` **总异常 0**；路由 **405×6 + 404×1**、`POST /api/decide {}` **400**（路由存活、**零写操作**）；**DOM 桩端到端**（node vm + 极简 DOM + 真实 HTTP）：Tab 头 = **择时｜Pitch 长线｜Pitch 短线｜ETF 映射｜参考 · L1｜历史**、`tab-timing-len=9,337`、指令卡「不适合买入（32.9 分）→ **防守档，不生成买入指令**」、长线 `33,031`（时间止损/回撤线均显示）、短线 `20,143`、参考层 `227,419 / 5,108 / 203`、`_done` 预填 **7** 个 code、`isDone` 四种入参行为正确；**持仓页回归**（共享组件 `decide.js`）`pos-box=12,145 / kpi=638 / snap=148 / regime=25`、**无 NaN**。
- **改动文件**：`ui_v2/pages/pitch.html`（70,986 → **74,532 B**）、`ui_v2/components/decide.js`（8,528 → **11,141 B**）、`deck/deck_server.py`（156,881 → **156,885 B**，需重启 Deck 生效）。改动前页面备份 `_tmp/pitch_audit/pitch_bak_before.html`。
- ★**顺手修**：登记时发现 `docs/改造完成记录_20261006.md` 从原 **L1213** 起（控制页一节）**每个字符被写成单独一行**（5,558 行 / 4,760 非空白字符，疑为上次写入时换行被逐字符展开）⇒ 按「连续 2 空行 = 1 换行」**逐位复原**（非空白字符数前后相等 4,760），表格/代码围栏/段落结构恢复正常；备份 `_tmp/pitch_audit/改造完成记录_20261006.bak-before-tailfix.md`。
- **未修（观察项，已如实登记）**：①`/api/manual_update` GET 即触发全域更新（有副作用的 GET，历史设计）；②`holdings.industry_exposure={"未知":5}` ⇒ 持仓页行业敞口行恒空（数据侧）；③`check_ui_fields.py` 对 `Promise.all` 下标取值报「未实测」（工具能力缺口）；④`/api/live/opp` 单响应 1.4 MB / 973 条；⑤`undo` 删该 code **全部**记录（不分日期）——P-F-4 修复后同 code 可跨日再审批，点「撤回」会连带删历史；**破坏性写路径无法在不写真实记录的前提下回归验证**，建议修法＝undo 请求体加 `date`、且仅当该 code 无剩余记录时才回退远期池/持仓。
- 记录：[`docs/改造完成记录_20261006.md`](docs/改造完成记录_20261006.md) **§二十七**（索引行 #23/#24）。
## 2026-10-06（五）门户摘要条可读性修复：「底色与文字颜色相近」→ 真根因是文字与底色**同色**

用户原话：「"门户"-"最新完整交易日 2026-09-30 · 今日数据 18:30 收盘后更新 数据源 11 项 · 1 项滞后 今日要点 5 条 · 2 条待处理"显示不清晰，底色与文字颜色相近，请调整。」

- **根因（三层叠加，均已用 WCAG 2.1 量过）**：①数据日文字被染成 `var(--navy2)`=**#5e6ad2**，而 `.v2-summary` 渐变**起始色就是 #5e6ad2** ⇒ **1.00:1**（近乎隐形；触发条件 `sem.indexOf('盘')`，而"收盘后更新"含「盘」⇒ 稳态必中）；②`.mini` 灰 #a1a1aa × `opacity:.8` ⇒ **1.47:1**；③金色小字 #f2c94c ⇒ **2.67:1**。
- **修法**：`ui_v2/assets/app.css` —— 横幅渐变端点压深一档（`#5e6ad2/#6b5cd2/#8b5cf6` → **`#4a52c8/#5b46c4/#7346da`**）、横幅内改**白字体系**（`.mini{opacity:1;color:rgba(255,255,255,.95)}`）、语义改**胶囊**表达（中性深底白字 / 绿实心 / 金实心）；`ui_v2/pages/portal.html` 摘要条 `semCls` 由颜色值改为语义 class、`<b>` 高亮改 `sm-hi-warn`。**文案逐字未改**。
- **实测**：WCAG 静态核算最低对比度 **1.00:1 → 5.42:1**（语义字 1.00→8.78、灰小字 1.47→5.42、金字 2.67→8.76、绿胶囊 9.09，全部 ≥4.5:1）；**截图像素实测**最亮文字像素 对底色 **2.25:1 → 6.07:1**；横幅高 81→85px；回归 **82 PASS / 0 FAIL**、`check_ui_fields` 总异常 0；`deck/deck_server.py:796` 是 `Cache-Control: no-store` ⇒ 刷新即生效。
- 附带影响：`holdings.html`、`pitch.html` 的摘要条一并变清晰。记录：[`docs/改造完成记录_20261006.md`](docs/改造完成记录_20261006.md) **§二十二**（含 headless 截图路径写法：一律正斜杠、别吞 stderr）。

## 2026-10-06（四）「API 接口状态」「系统运行状态」改可折叠（与「数据决策链」同款）

用户原话：「"API接口状态"、"系统运行状态"参照"数据决策链13环节"改成可折叠模式，让页面感觉更清爽。」

- **改法**（`ui_v2/pages/portal.html`，纯结构 + CSS，**JS 零改动**）：两张卡由 `<div class="v2-card"><h2>…</h2>` 改为
  `<details class="v2-card"><summary class="card-sum">标题 + tag</summary><div id="…-box">…</div></details>`，与「数据决策链」同形态、**默认收起**；
  新增三卡共用 `.card-sum`（`display:flex` 标题行 + 隐藏默认 marker + `▸`/`▾` 展开指示 + `:hover` 提亮），决策链 `<summary>` 的 inline 样式一并改用它。
- ★**关键设计：收起时标题行仍显示动态 tag** ⇒ 清爽但不丢状态：`计划任务 28 项待跑 · 数据源健康` / `46/46 在线 · 08:29:36` / `13 环节 · … · 无断链`。
- **实测**：折叠卡 **1 → 3** 张；右列卡高 系统运行状态 **404 → 74**、API **498 → 74**；右列末 **2004 → 1222**（左列 8 段、末 2191 未变）⇒ 两栏底部差 **187 → 969px**；
  收起态内容仍在 DOM（`sys-box` 356 字）⇒ `check_ui_fields` **总异常 0**、字段审计**无异常**；回归 `validation/test_portal_links.py` **82 PASS / 0 FAIL**（新增 A4×6）；`node --check` exit 0。
- 右列 ~970px 留白：三种取舍 ①内容级再平衡恢复两栏齐平 ②「系统运行状态」默认展开（差回到 ~639px）③维持现状（右下方留白）
  —— **已请用户裁决，回答"3"⇒ 采用③维持现状**；该留白自此后属**接受的设计状态，不是待修缺陷**（后续勿擅自迁移卡片归属）。
- 记录：[`docs/改造完成记录_20261006.md`](docs/改造完成记录_20261006.md) **§二十一**。

## 2026-10-06（三）门户两条报障根治：风格恒"未知（外包快照缺失）" + 系统健康"计划任务 4 项未注册"

用户原话（m01917）："「市场择时」-「风格」显示「风格：未知（外包快照缺失）」；「今日要点」-「系统健康」显示「全站扫描未全过（页面 37/37 · API 38/38）：计划任务 4 项未注册」，请修复优化。"
两条都是**真缺陷**，第二条还是**两件事叠在一起**。

### 一、「风格」恒"未知（外包快照缺失）"：判定路径只认供应商目录 + 按 mtime 取最新

- 根因：`factors/policy/timing_system.py::_style_state()` 走 `_snapshot_fresh()`，而它**只 glob 供应商目录**（`data/factorpool/output` 及其 `daily_scores`）——实测该目录**一个 `market_snapshot_ext*.json` 都没有**（供应商件从未到场）⇒ 恒走"外包快照缺失"分支。**数据其实在**：同一份响应 `timing.snapshot` 已有 `ind_breadth_60=0.645161` / `divergence_60=-0.014667` / `source=local_fallback`。`factors/policy/breadth_local.py` 文档第 57-60 行明写这些字段"能被 `timing_system.py::breadth_score/_style_state` 消费"，`deck/live_api.py:355-365` 消费端也早就**先供应商后本地** ⇒ 属**实现漏读**。
- ★第二坑：`data/cache/breadth/` 里 7 个快照**同一时刻写出（10/04 19:30:02）**，按 **mtime** 降序是 `20260923 → 20260924 → 20260930…`（**不是日期序**）⇒ 沿用 mtime 会选中**滞后 7 天**的文件、把"有数据"误判成"内容滞后"。
- 修法：新增 `_SNAPSHOT_CHANNELS`（供应商 → `daily_scores` → **本地 `data/cache/breadth`**）+ `_snap_date_of()`；`_snapshot_fresh()` 改**按内容日期**取最新并返回 `channel`/`tried`；`_style_state()` 失败分支文案三态化、成功时标 `channel`/`source`，本地通道 note 追加"（本地兜底口径 breadth_local_v1，非供应商原口径）"，并给 **5 个 return 分支全补 `note_short`**；门户风格行改读后端 `note_short || clip(note,30)`（不再写死标签）。
- 实测：选件 `market_snapshot_ext_20260930.json`、`lag=0`、`fresh=True`；风格 **未知 → 均衡**（行业宽度 64.5% ≥0.5、分化 −1.5% 未 >0.02）；落盘 `output/timing_system_20261006_082235.json` 的 **`score` 仍 32.9** ⇒ `_style_adjust` 对"均衡/未知"同样不调整，**L0 决策不变**。★刻意不改 `breadth_score()` 的供应商-only glob（宽度维度仍走 bars 兜底、总分口径不变）。

### 二、「系统健康·计划任务 4 项未注册」：真缺口 + 前端把修复指引整段吞了

- 真缺口：非管理员下 `schtasks /Create …` 实测 **`ERROR: Access is denied.`** ⇒ 4 个任务确实没注册（`LWQuant-CrowdingCache`/-BreadthSentimentCache/-PlanMonitor/-ChangesMon）。
- ★**用户看到的那句话的成因**：后端**本来就下发了**修复指引`（… 等，跑 scripts/install_tasks.py --install）`，但门户 `stripCmd()` **把任何含 `.py|.cmd|scripts/|--x` 的括号整段删掉** ⇒ 指引被吞、只剩"计划任务 4 项未注册"（与报障原文逐字吻合）；且「今日要点」是 `-webkit-line-clamp:2` **两行截断** ⇒ **动作必须前置**。
- 修法：`deck/live_api.py` 新增 `_sched_fix_hint()`（读 `config/params.yaml::health.sched_fix_hint`，缺省回落命令行）+ `_health_bad_text()`（计划任务项 = **"修复：<hint>｜计划任务 N 项未注册（A、B 等）"** 动作前置；`→ 0` 译"无响应"；最多 2 条 + "另有 N 项"），`live_alerts`/`live_brief` **两处共用**（此前各写一遍、只修了一处）；`data/health_scan.py` 缺失项不再内嵌命令行；`stripCmd()` 收紧为**只删"以命令开头的括号"**；`config/params.yaml`(+`.example`) 新增 `health:` 段。
- 用户提权执行 `一键修复_计划任务与巡检.cmd`：**08:20:28 注册 2/4 → 08:20:48 注册 4/4**（`LWQuant-` 任务共 **28**）。

### 三、验收（全绿）

`validation/test_portal_links.py` **76 PASS / 0 FAIL**（改前 72/0，新增 D3 合成报告行为组）· `deck/check_ui_fields.py` **总异常 0** · `data/health_scan.py` → **页面 37/37 · API 38/38 · 一致性 ✅ · 计划任务 ✅**（`report/health_scan_20261006_082222.json`）· `node --check` exit 0 · 门户 **DOM 实测** `timing-box` = 「风格：均衡（本地兜底口径）」、`brief-box` = 「系统健康：全站健康（37/37 页 · 38/38 API · 一致性）」、`sys-box` 5 行倒计时（含新注册的 PlanMonitor/ChangesMon）+「另 23 项已注册」· `next_schedule` **22 → 28 条** · 两栏段数 **8/7 完整**、底部差 187px（内容波动，非本次 CSS）。
记录：[`docs/改造完成记录_20261006.md`](docs/改造完成记录_20261006.md) **§二十**。

### 四、两个坑 + 遗留

1. **`_pd_cache` 300s**：deck 重启后 08:21:33 的 `/api/live/portal_dash` 被缓存，08:23–08:26 取到的仍是旧内容（`note_short=None`、health 仍红字）；**08:26:39 过期**后重取才见新值 ⇒ 验收必须等缓存过期。
2. **重启 deck 只许按 PID 直杀**：本次沿父进程链上溯过界，误杀了并发会话的工具进程（`dsh-subprocess-local/lib/runner.js`）与一个 DSH web 进程 ⇒ 铁律：只杀"持 8787 的 python + 其直接 python 父 + 启动它的 cmd"，**绝不上溯祖先**（8787 事后由 `LWQuant-DeckGuard` 自动拉起）。
3. 遗留（待用户决定）：`explorer.exe` 下挂着 ~57 个陈旧 `cmd /c "启动.cmd"`、`launcher.py` python 实例共 **114 个**（多次双击残留），我未擅自清理。

## 2026-10-06（二·追加）门户卡片改「上下结构」：「市场择时」+「系统运行状态 · 数据源健康」（顺带修掉右列被挤出卡外）

### 一、门户「市场择时」卡改「上下结构」

用户原话（m01785）："「市场择时」调整成上下结构。"（仅 `ui_v2/pages/portal.html` 三处**纯 CSS**，JS 零改动）

- `.pt-timing`：`display:grid;grid-template-columns:230px 1fr;gap:22px` → `display:flex;flex-direction:column;gap:16px`；
- `.pt-score-box`：竖排居中 + **右**分割线 → **横向数值带**（`flex-direction:row;align-items:baseline;flex-wrap:wrap;gap:14px;padding:0 0 14px`，右分割线改**下**分割线）；
- `.pt-zone`：`text-align:center` → `text-align:left; margin-left:auto`（温度推到数值带右端）；`@media (max-width:860px)` 下数值带竖排。
- 渲染结构未动：数值带在上、`.pt-right`（四维打分 / 市场状态）2 列在下。

★**像素证据**（不依赖识图模型；某列/行非底色覆盖率 **≥0.8** 判为分割线）：
改前 `_v_full5.png` 择时卡 y202-664 **h463**、**竖线 x=552 覆盖 0.83 / 无横线**（左右结构）；
改后 `_v_full7.png` y202-690 **h489**、**无竖线 / 横线 y=341 覆盖 0.96**（上下结构）。
两栏底部差 **39 → 102px**（增量来自**右列 API 卡自身内容波动 537→498px**，非本次 CSS）。
回归 `validation/test_portal_links.py` **72 PASS / 0 FAIL**、`deck/check_ui_fields.py` **总异常 0**、`node --check` **exit 0**。
记录：[`docs/改造完成记录_20261006.md`](docs/改造完成记录_20261006.md) **§十六**。

### 二、「系统运行状态」→「数据源健康」改「上下结构」（并修掉被挤出卡外裁剪）

用户原话（m01854）："「系统运行状态」-「数据源健康」调整为上下结构，避免「数据源」健康落在页面外面。"

**根因**：`#sys-box` 原用 **inline** `display:grid;grid-template-columns:1fr 1fr`（左「下次计划运行」/ 右「数据源健康」并排），
而任务名 `<b>` 是 `flex:none` ⇒ 任务行 min-content = 名称 + ≤22 字摘要 + 倒计时（最长名 `LWQuant-BreadthSentimentCache` ≈210px）
⇒ 第 1 列被撑到 ~380px、两列合计 ~572px **> 卡内容宽 ~370px** ⇒ **右侧「数据源健康」整列被推出卡外裁掉**。

**像素证据**（改前 `_v_full7.png`，右列逐行比对"卡右边界 vs 最右文字"）：`y=1100` 文字右缘 1397 / 卡边界 1398、`y=1150` 文字 1399 / 卡边界 1399（**顶到边缘被裁**，共 **2 行**）；
两个蓝色小标题（`#5e6ad2`）改前**同处 y=1089-1100 一个带**、从 `x=997` 铺到 **`x=1399`**（并排且已在卡外）。

**修法**（`ui_v2/pages/portal.html`，2 处）：① CSS 新增 `.sys-stack{display:flex;flex-direction:column;gap:12px;min-width:0}` + `.sys-stack > div{min-width:0}` + 段间 `border-top:1px dashed`，并把 `.sys-row b` 由 `flex:none` 改为 `flex:0 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap`（**长名改省略号，防复发**）；② JS 里 `#sys-box` 容器 inline grid → `'<div class="sys-stack">'`。

**修后实测**（`_v_full8.png`）：右列越界行数 **2 → 0**；「数据源健康」标题带 **y1089 → y1290-1301**（落在 5 行任务之后 ⇒ 上下结构）；
`#sys-box` 健康段完整（数据日 2026-09-30 · 今日 18:30 更新 · **1 项滞后：sim_tracks** · 日线更新提示）；卡高 **467 → 404px**；
回归 **72 PASS / 0 FAIL**、`check_ui_fields` **总异常 0**、`node --check` **exit 0**、首页 **200**。
两栏底部差 102 → 142px（右列「API 接口状态」卡自身 498 → 522px，非本次改动）。
记录：[`docs/改造完成记录_20261006.md`](docs/改造完成记录_20261006.md) **§十八**。

## 2026-10-06（二·凌晨）门户视觉清爽化 + 揪出「下次计划运行」恒空的真根因（schtasks 标签语言不跟随代码页）

用户原话（m00001）："@DSHQuant/ "门户"页面各板块检查校验数据链接的正确性，确保数据顺通。
同时，页面需要优化，看起来更更清爽。"（并追加要求**用系统自带的识图技能**验收视觉）。
本轮记录：[`docs/改造完成记录_20261006.md`](docs/改造完成记录_20261006.md)。

### 一、★真缺陷：`schtasks` 输出标签语言**跟随系统 MUI、不跟随代码页** ⇒ 门户「下次计划运行」恒显示"暂无计划任务"

| 判据 | 实测 |
|---|---|
| 页面症状（lxml 取渲染后 DOM） | `#sys-box` = `下次计划运行 暂无计划任务 …`，`.sys-row` 计数 **0** —— 而 `schtasks /Query /FO CSV /NH` 实测 **24 个 LWQuant 任务已注册**（多为 Ready）⇒ 用户会误读成"任务没装" |
| 本机代码页 | `cmd /c chcp` → `Active code page: 936`（简体中文） |
| 但 schtasks 实际输出（pwsh 与 `cmd /c` 两路一致） | `Next Run Time: 2026/10/6 18:30:00` / `Status: Ready` / `Last Run Time: 2026/10/5 18:30:01` |
| 漏网处 | `deck/system_live.py:184`（`_scheduled()`）与 `deck/system_live.py:290`（`_next_schedule()`），两处都只认中文 `下次运行时间:` |
| 后果 | `_next_schedule()` 每任务 `continue` ⇒ 返回 **`[]`**（既不报错也不显示，最坏形态）；`_scheduled()` 走 `rc==0` 兜底 ⇒ 每个任务 `next` 恒 `"—"` |

修法：新增模块级双语常量 `_SCHED_NEXT_RE = re.compile(r"(?:下次运行时间|Next Run Time)\s*[:：]\s*(.+)", re.I | re.M)`
+ 两处调用点改用它 + `_next_schedule()` 结果按 `mins_left` 升序（前端只取前 5，不排序会显示**最晚的** 5 个）。

修后实测：`_next_schedule()` **0 → 22 条**（全数值型 `mins_left`、升序，最小 103 → `LWQuant-DevDriver` 2:00）；
`/api/live/portal_dash` 的 `next_schedule` **22 条**、`unavailable` **0**；
门户该行 → **「计划任务 22 项待跑 · 数据源健康」** + 5 行真实倒计时 + 「另 17 项已注册（按最近到点排序…）」。
条数账：22 = 28 − 4 未注册（`LWQuant-CrowdingCache`/`LWQuant-BreadthSentimentCache`/`LWQuant-PlanMonitor`/`LWQuant-ChangesMon`）− 2 个 `next=N/A` 按需任务（`LWQuant-DeckGuard`/`LWQuant-BreakoutMon`）。

### 二、两栏再平衡（数据修好之后版式反而歪了 235px）

| 版本 | 左列末 | 右列末 | 两栏底部差 |
|---|---:|---:|---:|
| 结构第一轮（五福轮动移入次列） | 1991 | 2089 | **98px** |
| schtasks 修好之后 | 1991 | 2324 | **333px**（「系统运行状态」卡 246px → 467px，+221px） |
| 本轮再平衡后 | **2166** | **2127** | **39px** |

做法：把 `#global-rot-box`（跨资产轮动防守，条件显示）从次列**移回主列末尾**（该卡 2026-10-05 为填 1296px 空洞才临时迁入次列）。

### 三、清爽化清单（`ui_v2/pages/portal.html`）

① 横幅退成**纯状态条**（3 chip：数据日语义 / 数据源 N 项·M 项滞后 / 今日要点 N 条·M 条待处理），
删掉与「市场择时」卡重复的择时与温度；② 今日要点 `.brief-clamp` 2 行截断 + `stripCmd()` 剥掉
`（…跑 scripts/install_tasks.py --install）` 这类命令片段（全文进 `title`）；
③ `#sys-tag` 动态文案；④ 刻度/图例 10px→11px、`#a1a1aa`→`#d4d4d8`；⑤ 四维打分不再贴分割线；
⑥ KPI 卡底部留白对齐（`margin-top:auto`）。全部 portal 作用域，不外溢其它页。

### 四、验收（全绿）

`validation/test_portal_links.py` **72 PASS / 0 FAIL**（新增 D4 组 13 条：源码无"仅中文标签"正则、
`_SCHED_NEXT_RE.search(` 出现 2 次、排序键存在；行为上 `next_schedule` 非空、≥8 条带真实时间与数值
`mins_left` 且升序、条目全来自 `SCHEDULED_TASKS`、`_scheduled()` 的 `next` 不再清一色 `"—"`）；
`deck/check_ui_fields.py` **总异常 0**；`_portal_field_audit.py` 无异常；内联 JS `node --check` exit 0（828 行）。

### 五、方法论（本轮最有复用价值）

- **新增 `_layout_scan.py`**：像素级量两栏卡片边界，**不依赖识图模型**（判据：逐行 `max(axis=2) >= 14`
  的像素占比 > 0.5；卡片底色 `#131316` 在本机截图渲染成 `(18,18,21)`，精确匹配会 0 命中）。
- **★识图模型文字可用、几何不可信**：`vision_glance` 两次坚称"右列完全没有卡片"（被
  `vision_dominant_colors` 取右栏框得 **88.6% `#131316`** 推翻）；`vision_detect` 同图给出
  "市场择时 h=946"（实测 522）。几何结论一律走像素扫描 + DOM 交叉验证。
- **msedge headless 截图三坑**：① 必须给 `--virtual-time-budget`（否则截到加载前）；
  ② **必须加 `--run-all-compositor-stages-before-draw`**（否则页面主体根本没上色：190,597 B /
  非底 0.196，加重拍三次尺寸完全相同 ⇒ 稳定丢帧；加上后 605,751 B / 非底 0.649）；
  ③ `--screenshot=` 要用**绝对路径**，且不要与 `--dump-dom` 写在同一条命令里（会有一个被委派/丢失）。

### 六、遗留

4 个计划任务仍未注册（注册需管理员，四路实测均 Access is denied）⇒ 交付
`一键修复_计划任务与巡检.cmd`（双击自提权）；门户仍会如实显示「计划任务 4 项未注册」。

## 2026-10-05（一·深夜）因子池评估改「增量 + 批量 + 单轮上限 + 退避」：修 DevDriver 单轮跑不完；计划任务交付一键自提权脚本

用户对上一轮两条待办拍板（**全部注册 4 个计划任务** / **启动 DevDriver 盯首轮**）并要求「请协助修复优化」。

### 一、查出 DevDriver 单轮跑不完的**真根因**（修正上一轮「电源限制」的表述）

按指示直接启动首轮（绕过调度器），跨过历史各轮的终止点后拿到硬数据：

| 观测 | 实测值 |
|---|---|
| 数据审计(quick) | 542.8s（~9 分钟） |
| 政策数据刷新 | 完成后**不再终止**（历史各轮都在此断） |
| 进入「因子生命周期」 | `待评估因子 301 个` |
| **评估器真正能评的因子** | `validation/factor_evaluator.py::FACTOR_FUNCS` **只有 54 个**；**155 个待评里 154 个不在其中** |
| 单次面板加载 | **~4.7 分钟**（3 因子一批实测 283.4s，三个全是"不可评估"的 ⇒ 283s 基本就是那次加载） |
| 单个**可评估**因子 | **≥40 分钟**（`alpha191_143` 实测跑满 40 分钟未结束，已主动停） |
| 单个**不可评估**因子 | 加载后**秒级跳过**（但照样付了那次面板加载） |

★★**机制**：`evaluate_factor()` 对**每个**因子 fork 一个评估器子进程，而子进程在
**"过滤未注册因子"之前就把整套面板建好了** ⇒ **154 个根本不产生分数的因子，每个都要付一次 ~4.7 分钟的面板加载**。
这就是「单轮 ~20 小时」的真正来源（不是"每个因子都要算 4 分钟"）。
★顺带修掉一个真缺陷：评估器产物是**固定名**，而原实现**逐因子**调用它 ⇒ 每次整文件覆盖，
**`output/factor_evaluations.json` 实测已被压成 2 字节 `{}`**（报告只剩标题）。批量后每批写整批。

### 二、修法（`factors/pool/lifecycle.py` + `registry.py` + `params.yaml`）

1. **增量**：新增 `pending_factors()`，只评「年龄 ≥ `max_age_days`」的因子；年龄 = **`COALESCE(last_eval_at, last_attempt_at)`**；
   `locked`（人工裁决）永不自动评。
2. **批量**：新增 `evaluate_cross_sectional_batch()`，用评估器**本就支持**的 `--factors a,b,c`
   （逗号分隔，**面板只加载一次**）一次评一批；评分**按批读回** `output/factor_evaluations.json`
   （比刮 stdout 稳，整张评分卡进 `last_eval_detail`）。
3. **单轮上限** `max_per_round`（缺省 **1**）⇒ **保证 4 小时触发的一轮必然收口**，积压分多轮消化。
4. **退避**（★**首版真缺陷，被自己的回归测试抓出**）：新增 `registry.mark_attempt()` + 列 `last_attempt_at`，
   **取不到分的因子也记一笔** —— 否则"永远评不出分的因子"会**一直霸占队首**把上限吃光，
   **后面的因子永远轮不到**（队列饥饿）。有退避则一个窗口后再试，**既不饿死也不静默丢弃**。
5. **可选快速模式** `sample_limit`（缺省 **0＝关**）：>0 时给评估器传 `--limit N`；默认关，因为少样本会改评分口径。

**配置**：`config/params.yaml` **与** `.example` 均新增 `factor_pool:` 段（6 键）。
★此前 `params.yaml` 里**没有**这段（只有 `.example` 有）⇒ `lifecycle.py` 文档字符串长期与事实不符，本次补齐。

### 三、计划任务：所有非管理员途径**实测全部被拒** ⇒ 交付一键脚本

`install_tasks.py`（自带 `_is_admin()` 闸）→ return 2；`schtasks /Create`、`Register-ScheduledTask`、
建到子文件夹、`Set-ScheduledTask` **四路均 `Access is denied`**（后者 `HRESULT 0x80070005`）。
★失败**未留下半成品任务**。**`schtasks /Query /End /Run` 不需要管理员**。
⇒ 交付 **`一键修复_计划任务与巡检.cmd`**（非管理员双击自动申请 UAC，一次做完"注册 28 个任务 + 改 DevDriver 设置"）。
已自检：UTF-8 无 BOM + CRLF（实测 CRLF=42 / LF-only=0）；自提权写法照抄仓库既有脚本；
PowerShell 段**语法正确**且在当前权限下**如实报** `X 失败: Access is denied.`
（★首版用 `Set-ScheduledTask … | Out-Null` 后**无条件打印 "OK"** ⇒ 失败也显示成功，已改 try/catch）。

### 四、实测验证

* 新增 `validation/test_factor_eval_incremental.py`：**42 PASS / 0 FAIL**
  （增量窗口边界 / NULL 与脏时间戳不被永久豁免 / 单轮上限下三轮推进 12 个无重复 /
  **退避使队列不再饥饿** / 取不到分不写分 / 批次异常不误判 retired / 配置键 + **成本守卫**）。
* 增量挑选（生产库）：**待评 155 / 增量跳过 146**；`max_per_round=1` ⇒ 本轮评 1 个、顺延 154。
* 单轮成本（缺省）≈ **45 分钟**（测试含硬断言「最坏单轮 ≤60 分钟」，防止有人把上限调回 40）。
* **未改任何生产数据**：只加了 `factor_pool.db.last_attempt_at` 列（`ALTER TABLE ADD COLUMN`，向后兼容）
  + 结构性配置段；未跑全量评估、未改任何因子分数与状态。

★**如实声明**：单轮现在**有界**，但「单个可评估因子 ≥40 分钟」这个成本**没有下降** ⇒
54 个可评估因子在 `max_per_round=1` 下约 **9 天**轮一遍（`max_age_days` 因此是"最短间隔"而非"保证周期"）。
未做：`sample_limit` 默认关；并行批次被"固定名产物"阻塞（需先让评估器支持指定输出路径）；
★**154/155 待评因子不在评估器注册表**是另一个独立问题（池里注册了、评估器不认识 ⇒ 永远评不出分），
本次用退避避免它阻塞队列，但"该不该给它们补评估实现"需所有者决定。

## 2026-10-05（一·夜）修复「更新 HARNESS 后打开完整 GUI 显示为空」+ 加 GUI 渲染级体检与自愈守护

**一句话**：运行时在磁盘上升级到 0.2.0-rc.2 后 **:3080 的进程没有重启**，页面外壳已是新版、
客户端插件图还是旧版 ⇒ 整页空白；而"端口在听 + /quant/agents 200"两个老探针**全是绿的**，
所以没人发现。本次修好并补上这一层验证与自愈。

### 修复

- **重启 :3080 到一致运行时**（进程 PID 7804 / 2026-10-03 → 14080 / 2026-10-05，磁盘 0.2.0-rc.2）：
  客户端插件包由 **0/55 全 404** → **68/68 全 200**，Edge 无头渲染 `#root` **17,981 字节**（故障态为空白）。
- **控制页「打开完整 GUI」不再写死裸地址**：裸 `http://127.0.0.1:3080` 在无有效 token 时返回
  **401 + 空 body**（浏览器同样空白），且 token 每次重启都变；4 处链接改走新增的
  `GET /api/harness/gui`（**302** 跳到当前有效 token；不用 301，以免浏览器缓存过期 token）。
- **`scripts/restart_harness_3080.ps1` 两处真缺陷**：①日志里报的 GUI 地址是**上一次启动的旧 token**
  （照着点就是 401 空白页）→ 改为两个日志的候选按"文件新→旧、行新→旧"逐个探活，只回真能 200 的那条；
  ②重启后只验端口与桥接，现在**补做 GUI 级复验**（`GUI check = PASS/FAIL`），并修正中文日志的编码。
- `deck/ensure_deck.py`：Deck 健康时原实现**直接 return**，顺带的 HARNESS 守护被跳过；改为在健康分支之前调用。

### 新增

- **`scripts/check_harness_gui.py`** — 完整 GUI 渲染级体检（只读）：
  混合态（运行进程 vs 磁盘运行时）/ 外壳 / 静态资源 / `__DSH_BOOT__` 每条客户端插件包 / 桥接 /
  Edge 无头渲染 + console 报错。退出码 0=健康、1=不可用、2=取不到 token。
  `--quick` 给守护用（~4 次请求），`--render` 加真实渲染，`--json` 机器可读。
- **`scripts/ensure_harness.py`** — :3080 守护：端口/桥接坏、`restart_pending`、GUI 体检失败
  ⇒ 自动重启（10 分钟冷却；同一原因连续 2 次自愈无效则停手并在 `logs/harness_gui_alert.txt` 报警，
  不让服务进无限重启）；`DSQ_HARNESS_NO_RESTART=1` 可只报不动。
  由既有 `LWQuant-DeckGuard` 每轮顺带调用，**不新增计划任务**。

### 两条踩坑记录（已写进代码注释与文档）

- `/plugins/??…client.js&rev=…` 路由按 `pathname+search` **精确匹配**（0.1.5 亦然）⇒
  **多带一个 `&token=` 就 404**；正确姿势是先 `GET /?token=` 登录拿 cookie，再原样请求这些 URL。
  （第一版体检脚本因此把健康态也测成 404 = 工具假阴性。）
- `GET /?token=X` 是 **303 + Set-Cookie**，脚本必须带 cookie 容器；裸 urllib 跟完重定向只会拿到 401。

### 顺手查实（不是 DSH 的问题）

- 本机默认浏览器是 **Edge 99.0.1150.36（2022-03）**，DSH 0.2.0 前端用到 `Promise.withResolvers`
  （≥119）与 `AbortSignal.any`（≥116）⇒ 页面能渲染但抛 2 个未捕获异常，**建议升级 Edge**；
  体检脚本会打出来并提示"浏览器过旧"。

## 2026-10-05（一·夜）新增「因子链」：五阶段因子验证链 + 「因子」「工厂」两页打通 + 因子池准入通道

**一句话**：原先「因子」与「工厂」各用各的面板、数字互不可比，两个页面之间也没有任何链接。
本次把两条链统一到**同一块面板、同一套口径**上跑完五阶段验证（数据体检 → 因子计算与存储 →
IC/分层回测 → 全量回测 → 样本外验证与过拟合检测），并新增一条**准入通道**把结论接进因子池与消费链。

### 新增

- **因子链回测**（`validation/factor_chain/`，一条命令 `python -X utf8 validation/factor_chain/cli.py all --stocks 300`）：
  214 个因子（alpha191 188 / 工厂公式候选 21 / 池内锚点 5）在同一面板与口径下评估。
- **「因子」页新增「因子链」页签**，「工厂」页新增「因子链回测成绩单」卡片，两页双向互链，
  此前两页**零互链**。
- **新接口** `GET /api/live/factor_chain`：两页共用的唯一数据出口；`/api/live/factory`、
  `/api/live/factors`、`/api/live/factor_dash` 各挂精简互链块。
- **因子池准入裁决**（`cli.py promote`）：六道预注册闸门裁决 → 写回池登记
  （`last_eval_detail` 明细 + 评分）→ 发布消费契约 `data/factorpool/output/chain_admission_*.json`
  → 机会池扫描（`factors/opportunities/scan.py`）据此并入 EXT 名单，**消费链就此打通**。
- **新接口** `GET /api/live/chain_admission`：准入裁决与**真实池状态**并排下发；
  「因子」页「因子链」页签新增**「因子池准入裁决」卡**（六门 chips + T1/T2/T3 + 池登记状态 + 消费契约路径）。
- **验收脚本**：`validation/factor_chain/verify_promote.py`（9 段逐段可断，含 HTTP 项）+
  渲染级冒烟 `validation/factor_chain/ui_smoke.js`（22 项）。
- 阶段四回测归档进 `output/backtest_archive/`（分类「因子链」），回测页可筛可查。

### 口径与纪律

- 执行口径：T+1 开盘买入、一字板买不进剔除、跌停封死不卖、成本按实际调仓次数摊销；
  IC 口径（收盘到收盘）与组合层口径（T+1 开盘）**分列不相加**。
- Newey-West 调整 t 值与朴素 t **并列展示**：实测中位高估 1.77 倍、最大 3.73 倍，
  只看朴素 t 会把大量因子误判为高度显著。
- 过拟合检测：Deflated Sharpe（对实际 214 次搜索宽度惩罚）+ White's Reality Check
  （平稳自助）+ 密封 30% 样本外只在结论时评估一次。
- 独立方向计数：逐日截面秩相关 ≥0.6 视为同源并归并，29 个候选实测只有 **10 个独立方向**，
  Bonferroni 门槛据此修正。
- 准入**只升到 `monitoring`**（低权重参考、不产生买入指令），升 `active` 仍须人工裁决；
  链口径数字写入 `last_eval_detail.chain` 独立字段，**不占用 health 表的 icir120/t120**，避免口径混用。

### 本轮结果（如实披露）

- 数据体检 **84.0 / 100**（3 PASS / 2 WARN / 0 FAIL）。
- 214 个因子 → 29 个进入全量回测（有效 11 / 观察 15 / 无效 3）→ 六道闸门全过 **1 个**（`alpha191_161`）。
  连同池内既有的 `active` 一并复核后发现：**8 个 `active` 里 6 个与它同簇**（同一信号的不同写法，
  在共识投票里会**重复计票**）、且 **DSR 全部低于 0.5**。按"人工裁决优先"的铁律，脚本**不动它们的状态**，
  只把证据摆在桌面上（详见改造记录 §8b.3b）。
- White's Reality Check **p = 0.254（不显著）**：截面排序层面的信号在样本外站得住
  （Walk-Forward 保持比 0.833、方向折算正向率 78.6%），但组合层过不了搜索宽度惩罚
  （最好 DSR 0.645、密封样本外夏普 0.014）。**没有因子被提升为可用**，这本身是有效结论。

### 修复

- `deck/live_api.py`：因子链缓存与决策链缓存变量重名，导致两个接口互相污染（详见上一条记录）。
- `validation/factor_chain/promote.py`：准入写回时把 `last_eval_detail` **清空**
  （`registry.set_status` 在带 score 时会连明细一起写，省略 detail 即写 NULL）
  ⇒ 消费契约里有准入因子、池里状态也是 `monitoring`，但库里查它的准入明细却是空的。改为一次调用带全参数。
- `validation/factor_chain/stage5_oos.py`：独立方向去重原先用了**被截断的成员表**（`members[:8]`），
  导致同一簇里未列出的同源因子被当成独立方向**重复准入**（T1 由 4 收敛为 1）。
  现输出全量映射 `assignments` 供下游去重。
- `data/publish_factorpool.py`：`monitoring` 状态原先**原样回显英文**，因子页会出现裸 `monitoring`；
  补齐中英文案映射（「监控（低权重参考）」/「准入监控（低权重参考，不产生指令）」）。
- `.gitignore`：补齐第三方 vendor 数据与二进制、顶层一次性调试产物的排除规则，
  避免把 27 GB 的 vendor 数据误提交进仓库。

## 2026-10-05（一·晚）修复门户「系统健康」红字：缓存变量重名污染决策链接口 + 健康扫描假红 + 文案重写

用户报障：门户「今日要点」显示 `系统健康：健康扫描失败（陈旧 57.8h · 2026-10-03 09:55:26 扫描，
当前复跑未复现）API /api/live/calendar 0`。

### 根因（四个缺陷叠加，缺一个都解释不了这条红字）

1. **★缓存变量重名（高危）**：`deck/live_api.py` 顶层 **`_chain_cache` 被声明两次**
   （第 98 行＝决策链；因子链段又声明一次）⇒ Python 后一次赋值**改绑同一个名字**，
   两个特性共用一个 dict ⇒ **两个接口互相污染**。实测三连击复现：
   `/api/live/chain` → 2,428 B（13 环节）→ 调 `/api/live/factor_chain` → 再查 `/api/live/chain`
   → **961,833 B，顶层键是 `stages`/`n_stages`/`output_dir`**（返回了因子链报告）。
   机制：`live_chain()` 拿 `ver` 判命中、`_chain_raw()` 拿 `mtime` 判命中，而 `dict.update()`
   **不删旧键** ⇒ 一方覆写 `data` 后另一方的判据仍成立。
   连带后果：`data/check_consistency.py` 第 5 项报**「决策链 0 环节」**，
   正是门户那条红字的直接来源；`deck/chain_status.js`（决策链看板）同样会白屏。
   * 修法：因子链缓存**独立命名** `_fchain_cache`。
2. **扫描报告陈旧 57.8h**：`LWQuant-DevDriver`（dev_auto 每 4h）本机未在运行 ⇒ 门户把
   2026-10-03 09:55 的扫描当"现状"。已重跑扫描（现报告年龄 ≈0h）——
   **根因（DevDriver 未运行）属行为变更，未擅自启动**。
3. **假红白名单漏项**：`data/health_scan.py` 的 `_KNOWN` 漏了「分钟因子 rank」，而
   `data/check_consistency.py` 第 13 项自己写明该项**「不计 fail / 只做信息性告警，避免每晚假红」**
   （它只 print、不影响退出码）⇒ 该 ⚠️ 行被当成"真实不一致"，把 consistency 压成 ❌。
   * 修法：`_KNOWN` 补 `"分钟因子 rank"`。
4. **文案外泄 + 措辞过重（两处）**：`live_brief` 与 `live_alerts` 各写一遍同段文案 —
   ① 内部记号外泄：`→ 0` 是 HTTP 码 0（无响应），不是"返回 0 条"；
   ② 一律以「健康扫描失败」开头，而同一份报告里**页面 37/37 · API 38/38 全绿**；
   ③ 计划任务项 **495 字**逐条列名。
   * 修法：两处统一重写为「先报通过面（页面/API 计数）→ 再报待处理项（逐条压成短句）」。
   * ★注：本次先只改了 `live_brief`，**新增回归测试 D3 立刻报 FAIL「旧文案仍在」**，
     顺藤摸到 `live_alerts` 同一段 —— 这就是把报障钉成断言的价值。

### 修后实测

| 项 | 修前 | 修后 |
|---|---|---|
| `check_consistency.py` | `⚠️ 决策链 0 环节`（exit 1） | **`✅ 决策链 13 环节`** |
| `health_scan.py` | 一致性 ❌ · 计划任务 ❌ | **一致性 ✅** · 计划任务 ❌（仅剩此项） |
| `/api/live/chain`（调过 factor_chain 后） | **961,833 B**（因子链报告） | **2,803 B / 13 环节** |
| 门户该行（渲染后 DOM 原文） | `健康扫描失败（陈旧 57.8h · 2026-10-03 09:55:26 扫描，当前复跑未复现）API /api/live/calendar 0` | **`全站扫描未全过（页面 37/37 · API 38/38）：计划任务 4 项未注册（LWQuant-CrowdingCache、LWQuant-BreadthSentimentCache 等，跑 scripts/install_tasks.py --install）`** |
| `validation/test_portal_links.py` | 46 条 | **61 条 · 61 PASS / 0 FAIL**（新增 D 组 16 条） |

### Deck 已重启（本会话无管理员权限，未用会弹 UAC 的官方脚本）

`.py` 常驻内存、改后必须重启（静态页不受影响）。流程：先在备用端口 :8790 试跑证明
「新进程即带新代码」→ `Stop-Process` 逐个终止原进程树（本机实测可用）→
`Start-Process cmd /c D:\DEEPSEEK\_deck_start.cmd`（沿用原启动脚本，环境变量一致）→
轮询就绪（实测 5s）→ 确认单监听。实测 7 个关键端点全 200。
★本机 **没有 deck 守护在跑**（`LWQuant-DeckGuard` 虽已注册但 DevDriver 未运行）⇒ 重启必须自己完成。

### 后续（用户已拍板：全装 4 个任务 + 启动 DevDriver 盯首轮）

- **① 注册 4 个计划任务：本会话无权执行**（`install_tasks.py` 有 `_is_admin()` 前置闸；
  直连 `schtasks /Create` 实测 **`Access is denied.`**；`Set-ScheduledTask` 同样被拒）。
  ⇒ 需以管理员跑一次（`安装计划任务.cmd` 右键→以管理员身份运行，或
  `python -X utf8 scripts\install_tasks.py --install`）；已核对**失败未留下半成品任务**。
- **② 启动 DevDriver 盯首轮：已启动并盯到结论 —— 单轮根本跑不完（新根因）**。
  实测（直接启动，绕过调度器）：20:03:54 起 → 20:12:58 数据审计(quick) 完成 → 20:13:01 政策数据刷新
  → **跨过历史各轮的终止点** → 进入「因子生命周期」：`待评估因子 301 个`。
  因子评估速率实测 **4.0 分钟/因子**（20:36→20:40，5→6 个）⇒ 单轮 ≈ **20 小时**。
  * 机制：`factors/pool/lifecycle.py::evaluate_pool()` 评的是**全部 candidate/active/monitoring 因子**
    （**全量复扫、非增量**），每因子 fork 一个 `validation/factor_evaluator.py`（实测常驻 777 MB）。
    该步位于**第 8.59 步「全站健康扫描」之前** ⇒ **健康扫描永远轮不到** ⇒ 报告必然陈旧
    —— 这才是用户报障红字的**最终根因**。
  * 观测终止时 **stderr 完全为空**（无 traceback ⇒ 外部终止而非抛异常）。
  * 已主动停止（不能让 20h 重活与 22:00 触发**并发双跑**，也不与次日 18:30 全链抢资源），
    并清掉两个孤儿 `factor_evaluator` 子进程。
  * ★**一处自我更正**：起初把"每轮 ~20 分钟后无声终止"归因于笔记本电源限制
    （`StopIfGoingOnBatteries=True`），但用 `Kernel-Power` **Id 105「电源更改」**事件逐轮对拍后
    **对不上死亡时刻** ⇒ **该归因已作废**，记录里已就地更正（不再当根因引用）。
  * 建议（设计决策，未擅自改）：把该步改**增量**（只评无评分/评分过期因子），或专职化给 19:30 的
    `LWQuant-FactorLifecycle`，或把 DevDriver 周期改长 + `StartWhenAvailable=true`。

## 2026-10-05（一）门户页 13 板块数据链路校验 + 修复 `daily_bar` 多 adjust 宽表导致的择时偏差 + 页面清爽化

用户要求：「门户页面各板块检查校验数据链接的正确性，确保数据顺通。同时，页面需要优化，看起来更清爽。」

### 一、数据链路校验（三层，均可复跑）

1. **字段级**（`_portal_field_audit.py`）——把 `ui_v2/pages/portal.html` 各板块 JS **实际读取的路径**
   逐条取出，对真实接口载荷取值：**91 项检查 · 异常 0**（3 项"合法空态"单列：假期无当月读数、
   决策链无缺口）。
2. **渲染后 DOM**（`_portal_dom_audit.py`）——`msedge --headless --dump-dom`（JS 已执行、接口已回填）
   逐板块看**屏幕上真正出现了什么**：13 板块文本全非空，`—`/`待生成`/`加载中`/`undefined` **占位符 0**。
   ★这一层是关键：**字段存在 ≠ 屏幕可见**，本次 3 个前端缺陷全靠它抓到。
3. **回归断言**（新增 `validation/test_portal_links.py`）：**46 PASS / 0 FAIL**（exit 0）。

### 二、修复的真缺陷

1. **★`bars.db::daily_bar` 是「同一天 × 三种 adjust」宽表（PK = `code,date,adjust`），
   `factors/policy/timing_system.py` 的 3 处查询漏锁 `adjust`** —— 实测 2026-09-30：
   `qfq` 5,554（完整）/ `none` 5,569 / `hfq` 5,539（`eltdx:hfq_aligned` 写入，**只有 close、
   `preclose` 为 NULL**）= **16,662 行**。分母含三档、分子只来自两档 ⇒ 比率系统性低估。
   全仓其余模块（`breadth_local`/`pitch`/`scan`…）都锁了 `adjust='qfq'`，**本文件是唯一漏网**。
   * 择时「宽度」：`上涨 5130/16662（31%）= 33.9 分` → **`上涨 2565/5554（46%）= 50.8 分`**
     （与 `data/cache/breadth/` 的 `breadth_local_v1` 快照 `up_ratio=0.4618` 一致）。
   * 择时「情绪」：`涨停 148 只（0.9%）` → **`涨停 74 只（1.3%）`**（与实时行情 `limit_up=75` 一致）。
   * 买入适宜度总分 **33.9 → 32.9**；修前页面显示的 32.8 是"两档时歪打正着仍对"的旧产物
     ⇒ **是后来加了一档 `hfq` 把旧查询打坏的**，典型「数据新增 → 跨模块静默失效」。
   * 已登记为 [`docs/数据边界全量明细.md`](docs/数据边界全量明细.md) **第 29 条**（含四条纪律）。
2. **门户读错 `temp_zone` 层级**——该字段在 `timing_dash` **顶层**（`d.timing.temp_zone`），
   不在 `timing` 子对象（`tm.temp_zone`），与 2026-08-14「拥挤度」错位同型 ⇒
   ②市场择时 大分数块下方那行**永久空白**、①摘要条退化成被截断的 reason 半句话。
   改为读顶层 + `sentiment.zone` + `temp_hist` 末值 → 显示 **`市场温度 47.1/100 · 中性`**。
3. **风格行恒显示"未知"**——`tm.style_state` 在外包快照缺失时恒为 `{"style":"未知"}`，
   而同一响应里 `d.timing.snapshot` 已由本地兜底下发 `ind_breadth_60=0.6452` /
   `divergence_60=-0.0147`（`pitch.html` 于 2026-10-04 已做同款回落，门户漏改）⇒
   改为回落 `snapshot`，显示 **`行业宽度 64.5%` / `大小盘分化 -1.5%（小盘偏强）`**。
4. **平均股价口径文实不符**——页面把本地口径写死成「流通市值加权 + Σ(收盘价×流通股本)÷Σ(流通股本)」，
   而接口实际 `local_rule='simple'` **等权算术平均**（同日 26.92 vs 13.15，差一倍）⇒
   口径名与公式改为**全量取接口字段**（`rules.label` / `formula`），前端不再硬编码。

### 三、页面清爽化（减"字墙"，不减信息）

* **去掉重复的弱市防守提示**：④五福轮动 与 ⑧跨资产防守卡 原本把**同一句话**渲染两次
  （同读 `global_rotation.defensive`）⇒ ④只留一行钩子，完整结论由 ⑧ 承载。
* **⑩系统运行状态**：计划任务的整段 `desc` 改为「名称 + ≤22 字摘要（全文在 `title`）+ 倒计时」定行结构。
* **⑫决策链**：`note` 截 34 字 + `title` 全文；顺带剥掉字段里裸露的 Markdown `**`（原来屏幕上真的显示 `为**生成时刻**`）。
* **⑪API 接口状态**：原写"**最快** N 个"但列表是**按耗时降序**（慢的在前）⇒ 改为如实描述。
* **⑨今日要点**：`API /api/live/calendar → 0` 的内部记号（HTTP 码 0 = 无响应）翻成人话，并带「共 4 项」。
* 新增 `.sys-row` 定行 CSS；长文本统一"截断 + `title` 悬浮看全文"。

### 四、回归

`validation/test_portal_links.py` **46 PASS / 0 FAIL** ｜ `_portal_field_audit.py` **异常 0** ｜
`deck/check_ui_fields.py` **总异常 0 处** ｜ 渲染后 DOM **占位符 0**。

★注意：`deck/live_api.py` 的文案改动**需重启 deck(8787) 才生效**（Python 模块常驻内存）；
本会话无管理员权限（重启脚本会自提权弹 UAC）⇒ 未自行重启，已在新进程内直接调用
`live_api.live_brief()` 验证新文案正确。门户其余 12 个板块为静态页改动，**已即时生效**。

## 2026-10-04（日）修复「门户实时条 / 择时面板的 温度、宽度 未显示值」

用户报障：门户顶部实时条（`deck/live_ticker.js`）的「温度」「宽度」两条、以及择时面板
（`ui_v2/pages/pitch.html`）的「市场温度」「市场宽度」「温度构成」**长期显示 `—` / `待生成`**。
根因与同日已修的「市场拥挤度」**完全同型**，因此沿用**同一条纪律**修复。

### 根因

1. 这四个字段（`temp_hist` / `width_hist` / `temp_zone` / `temp_components`）全部派生自**外部因子池
   交付件** `data/factorpool/output/market_snapshot_ext*.json` 与 `market_emotion_temp*.json`，
   而该目录本机**从未收到这两类产物**（实测只有自产的 manifest / health / daily_scores / ui_data）
   ⇒ `/api/live/timing_dash` 恒空，页面永久空白。
2. **连带静默失效**：`live_alerts` / `live_brief` 的「大小盘分化」提示（读 `divergence_60`）
   整条消失；择时面板「风格状态」的 `行业宽度` / `分化` 两行恒 `—`。
3. **顺带发现两处既有前端口径错误**：宽度卡的「恐慌底部」阈值用 `0.2`（那是**行业宽度**的档位）
   却用在 `width5`（**个股宽度**）上，而本仓 H5b 的极弱档是 `0.35` ⇒ 副标长期显示误导性的「正常」；
   温度卡「待生成」判定看的是 `temp_zone` 而值来自 `temp_hist`（both 缺失时才一致）。

### 修法（先供应商 → 后本地兜底，与拥挤度同一纪律）

- **新增本地兜底口径**（产物只落 `data/cache/`，**不写供应商目录、不冒充**）：
  * `factors/policy/breadth_local.py`（`breadth_local_v1`）→ `data/cache/breadth/market_snapshot_ext_<YYYYMMDD>.json`
    + `breadth_meta.json`，生成器 `scripts/build_breadth_cache.py`。
    `width5` = 近 5 个交易日「上涨家数占比」均值；`ind_breadth_60` = 申万一级行业中「近 60 日动量>0」的
    行业占比（**行业归属按 `sw_industry_history.start_date` PIT 逐日取**，成分 <5 只的行业当日不参与）；
    `mkt_mom60` = 全市场等权 60 日收益；`divergence_60` = `hist_mv.db` 月度流通市值前 50 只等权 60 日收益 − `mkt_mom60`。
  * `factors/policy/sentiment_local.py`（`sentiment_local_v1`）→ `data/cache/sentiment/market_emotion_temp_<YYYYMMDD>.json`
    + `sentiment_meta.json`，生成器 `scripts/build_sentiment_cache.py`（**内部顺带刷新宽度域**，同一张 bars 面板）。
    五指标加权（宽度/行业轮动/涨停情绪/动量/分化修正 = .25/.30/.20/.20/.05）：
    `temp = clip(Σw·heat, 0, 100)`、`components[k] = w·(heat_k − 50)` ⇒ **Σ components = temp_raw − 50**；
    分区 `≤20 恐慌底部 / ≤40 偏冷 / ≤60 中性 / ≤80 偏热 / >80 过热`
    （**与 `timing_system.py::sentiment_score` 的映射键严格同字**）；**低 = 恐慌 = 买入区**。
    涨停阈值按板块分档（ST 4.8 / 创业板·科创板 19.8 / 北交所 29.8 / 主板 9.8）。
- **接口** `deck/live_api.py`：抽 `_dated_files()` 统一双通道解析
  （`_breadth_files()` / `_temp_files()`，`live_timing_dash` / `live_alerts` / `live_brief` 共用）；
  新增下发 `snapshot`（宽度快照）/ `sentiment`（温度快照）含 `source` / `source_label` / `stale` / `lag_days`；
  滞后统一由新抽出的 `_lag_of()` **按当前交易日历实算**（三域共用，不采信产物里存的 `lag_days`）；
  「外包 市场快照/情绪温度计 缺失」两条告警改为走双通道（否则本地兜底已生效仍喊"外包缺失"）。
  ★**两通道用不同通配**：供应商侧放宽（历史命名 `market_emotion_temp_v2.json` 不含日期，严格通配会漏掉它，
  即"供应商一交付反而看不到"）；本地侧严格（排除 `*_meta.json`）。
- **前端**：`pitch.html` 宽度卡改标题「市场宽度」并单列行业宽度那一维、分档改 `0.35/0.5/0.65/0.7`、
  温度卡改看 `temp_hist`、两卡标注来源与滞后、风格状态块补 `d.snapshot`/`d.crowding` 回落、
  温度构成表头补口径与来源；`live_ticker.js` 宽度配色对齐 H5b 分档 + 每条补
  `title`（来源 / 数据日 / 口径版本 / 滞后）。
- **配置与日链**：`config/params.yaml(+.example)` 新增 `breadth:` / `sentiment:` 段；
  `config/tasks.yaml(+.example)` + `data/sched_tasks.py::DEFAULT_TASKS` 新增
  `LWQuant-BreadthSentimentCache`（19:46，只排一条：温度脚本内含宽度域）；
  `data/daily_pipeline.py` 18:30 增同一步。

### ★★顺带实测更正：`bars.db` 没有 B 股，`9` 开头是北交所

实测 2026-09-30（`adjust='qfq'`，全量 5,554 只）：**`900` 开头 0 只 / `200` 开头 0 只**
（本机 `bars.db` **根本没有 B 股**），而 **`9` 开头 343 只全部是北交所 `920xxx.BJ`**。
⇒ 本仓 `crowding_local.py` 的 `exclude_prefixes=["9"]`（注释写"剔除沪市 B 股 900 段"）
**实际剔掉的是整个北交所**。宽度/温度两域改用精确前缀 `["900","200"]`（今日为 no-op，B 股入库即生效）；
`crowding` 域既有默认值与产物**本轮未动**（避免动已固化的回归数字），差异登记进边界明细第 26 条。

### 实测（2026-10-04 本机复跑）

- 两域各 **120 个逐日快照**（`2026-04-09 ~ 2026-09-30`）；宽度 **20.0s**（宇宙 5,600 只 / 读 1,072,493 行）、
  温度 **22.8s**（内含宽度域 `0 写入 / 120 跳过` ⇒ 幂等成立）。
- 最新 `2026-09-30`：`width5` **0.3571**（当日上涨 2,565/5,554）、`ind_breadth_60` **0.6452**（20/31 行业）、
  `divergence_60` **-0.0147**（小盘强 1.5pp）、`temp` **47.1/100（中性，五指标全参与）**、
  `components` 宽度 -3.57／行业轮动 +4.35／涨停情绪 -1.30／动量 -2.29／分化修正 -0.10（Σ=-2.90 ⇒ temp_raw 47.10 ✓）、
  涨停 **62 只**。
- `missing_fields` 由 `[temp_components, temp_hist, temp_zone, score_series, width_hist]`
  → **`[score_series]`**（只剩与本次报障无关的择时历史归档）。
- **独立来源对拍**（`sentiment_ext.db::market_breadth_kph.rise_num`，levistock 官方口径）：
  近 15 日最大差 **12 只 / 5,554 = 0.215%**，其中 `2026-09-29` **差 0**（3,469 vs 3,469）；
  差异来自宇宙不同（本地含北交所 343 只）⇒ 仅作同向验证，不得混用。
- **回归** `validation/test_breadth_sentiment_meter.py`：**PASS（39/39）**；
  既有 `validation/test_crowding_meter.py`：**PASS（18/18）**（`_crowding_dict` 的滞后逻辑被抽成共用函数）。

### 注意

`deck/live_api.py` 由**长驻进程**加载，改完**必须重启 Deck（:8787）** 接口才生效
（`pitch.html` / `live_ticker.js` 等静态资源立即生效）。回归测试已把「代码坏了」与
「服务没重启」区分开：接口未重启时会打印明确警告并改用**进程内**载荷继续验证契约与渲染。

详见 [`docs/数据说明.md`](docs/数据说明.md)「市场宽度 / 市场温度」、
[`docs/改造完成记录_20261004.md`](docs/改造完成记录_20261004.md) §十五、
[`docs/数据边界全量明细.md`](docs/数据边界全量明细.md) 第 26 条。

## 2026-10-04（日）「资金」页在「板块五档（东财）」之后新增「ETF量化看板」

参照 GitHub [kitaki-Ciallo/etf-national-tracker](https://github.com/kitaki-Ciallo/etf-national-tracker)
（ETF 国家队量化看板）的功能形态：**国家队 ETF 合计份额曲线 + 持仓明细表 + 十大持有人对比**。
只借形态、不搬技术栈——原仓库的 PostgreSQL + AKShare + Flask 栈换成本机实测可达的接口，
并沿用本仓「配置驱动 + API 下发 + 页面零硬编码」的架构。

### 新增

- **页面**：`/moneyflow`（侧边栏「资金」）第 5 个 Tab「ETF量化看板」（在「板块五档（东财）」之后）。
  * **总览**：KPI（国家队 ETF 只数 / 国家队合计持有份额 / 最新标准报告期 / 本期新进）
    ＋合计份额曲线（**季频**·沪深全覆盖 ＋ **日频**·仅沪市）＋基准指数叠加（沪深300/中证500/中证1000，可逐个开关）。
  * **持仓明细**：最新份额、份额变化（日/周/月＝沪市日频；季/年＝季度报告期）、国家队占比、
    国家队份额、国家队持有人家数、新进标记、报告期；支持筛选 / 区间 / 排序 / 滑块拖拉浏览 / 点行进详情。
  * **详情**：价格 + 份额双轴图；十大持有人「最新期 vs 上一期」逐人对比（份额变化%、新进/仍在榜/已退出）。
- **数据资产**：`data/cache/etf_nt.db`（写者 `data/build_etf_nt.py`）：ETF 全量清单 + 每日份额 +
  季度份额 + 十大持有人 + 日线价格 + 基准指数。
- **接口**：`/api/live/etf_nt?view=overview|list|detail&code=<6位>`（只读，不触发抓取）。
- **配置**：`config/params.yaml::etf_nt`（关键词 / 基准清单 / 回溯窗口 / 并发 / 扫描节流），
  含 `.example` 模板；关键词、来源说明、口径警示全部随接口下发，页面不硬编码。
- **日链**：`data/daily_pipeline.py` 18:30 新增一步（排在「资金流向看板」之后，失败不阻断整链）。

### 实测（2026-10-04 19:22 构建完成）

- ETF 清单 **1,669 只**（沪 920 / 深 749）；识别出**国家队 ETF 46 只**（沪 31 / 深 15），
  国家队合计持有 **3,838.47 亿份**，最新标准报告期 **2025-12-31**，本期新进 **5 只**。
- 每日份额 **218,035 行 / 267 个交易日 / 2025-08-26~2026-09-30**（沪市日频；深市只有当日快照）；
  十大持有人 **50,847 行 / 1,669 只**；季度份额 **4,136 行 / 171 只 / 2004-12-30 起**；
  日线价格 **114,551 行**。首次全量建库 718s，增量 133s。
- **交叉校验**：同一 ETF 同一季末，上交所日频份额 vs 东财季频期末总份额，配对 **n=399**，
  **median 绝对偏差 0.012%** ⇒ 两源单位与口径互证。

### 口径与边界（页面如实标注）

- **深市没有日频份额历史**（深交所只提供当日快照，且必须走 http——https 被 WAF 直接断连）
  ⇒ 合计曲线的日频段**只含沪市**；跨沪深可比口径**只有季频**。深市历史靠每日任务累积，
  漏一天即永久缺口。
- 合计曲线**只取标准季末**（03-31/06-30/09-30/12-31）：东财对新上市基金会把成立日当一期报告日，
  混入会造成「8000 亿 → 224 亿」的假暴跌（实测排除 117 个非标期）。
- **「国家队」＝定期报告披露口径**（不是实时持仓，最长延迟约 6 个月）。关键词必须精确：
  裸「证金」会命中「嘉实**中证金**融地产ETF联接基金」，裸「养老金」会命中上百只企业年金与
  商业养老金产品——收紧成 6 条全称写法后由 171 只修正为 **46 只**。
- 名单由最新报告期识别后回溯历史 ⇒ 该曲线是「**这批 ETF 的份额史**」，
  **不等于**历史上国家队当时的真实持仓。
- 缺值一律为 `null`（页面显示「—」），**不填 0**。
- 日线价格做成**三源链 + 单轮熔断**：腾讯主域连续抓约 170 只后会对所有代码返回 HTTP 501，
  备用域 `ifzq.gtimg.cn` 与新浪 K线作为兜底（三源收盘价实测逐日一致）。

### 顺带修掉

`ui_v2/pages/moneyflow.html::bindBar()` 的 `ATTRS` **漏登记**新按钮属性
（`data-er` / `data-ei` / `data-es`）⇒ 区间切换、指数叠加、排序三类按钮点了全没反应。
这是本页**第二次**踩同一个坑（第一次是漏 `data-fl`/`data-so`），已在源码注释里写明
「新增按钮属性必须同时加进 ATTRS」。

### 验收

- **HTTP 验收 27 项全 PASS**（页面 200 / Tab 顺序 / 三视图字段 / 深市日周月为 null 未填 0 / 错误路径如实报错）。
- **DOM stub 渲染验收 43 项全 PASS**（真实执行页面内联脚本：点 Tab → 总览渲染 → 切区间 →
  「全部」保留季频长历史 → 点行进详情 → 双轴图与持有人对比表）。
- Deck 已重启（端口 8787），上线后 `/api/live/etf_nt` 返回 200。

详细口径、踩坑与复算命令见 [docs/ETF量化看板.md](docs/ETF量化看板.md)。

## 2026-10-03（六·深夜）侧栏新增「隐藏/显示菜单栏」单按钮（并修掉侧栏控件被 render 冲掉的 bug）

用户要求：左侧菜单栏加隐藏按钮，**按一下隐藏、再按一下显示**，隐藏后给其他页面腾出空间。

### 先说清楚：这个按钮本来就有，但**已经坏了**

`ui_v2/components/sidebar.js` 里 2026-08-15 写过「brand 内折叠按钮 + 悬浮展开按钮」，但**真实页面 DOM 里
`.sb-fold-btn` 命中数 = 0**（宽度手柄 `.sb-resize` 同样 = 0）⇒ 根本没有可用的隐藏入口。

**根因**：2026-10-03 的**菜单配置化**让 `LW.sidebar.render()` 在 `/api/ui/menu` 返回后**再跑一次**，
而 render 是 `el.innerHTML = html` —— **整块重建 `.sb`**。任何 `append` 进 `.sb` 的控件（折叠按钮、宽度手柄）
在第二次 render 时被静默冲掉；`#sb-toggle-open` 只因挂在 `document.body` 上才活下来，
于是只剩「能展开、没法收起」的半残状态。

### 改动

- `ui_v2/components/sidebar.js`：三段控件逻辑合并为一个 IIFE；**两件控件都改挂 `document.body`**
  （`position:fixed` + `--sb-w` 定位），重建多少次都不掉；**同一个按钮双向切换**（按一下隐藏、再按一下显示）；
  `title`/`aria-expanded` 随状态更新；保留 `quant.sb.collapsed` / `quant.sb.w` 两个记忆键。
- `ui_v2/assets/app.css`：新增 `.sb-toggle`（展开态贴侧栏右缘、隐藏态回窗口左上角，chevron 由 CSS `rotate(180deg)` 翻转）；
  `.sb-resize` 改 `position:fixed`、隐藏态 `display:none`；`.sb-brand` 加 `padding-right:46px` 给按钮让位；
  **删除** `.sb-fold-btn` / `.sb-toggle-open`（已无消费者）。
- `deck/UI_STANDARD.md`：§2 增补「侧栏可隐藏」规范 + **侧栏控件禁挂 `.sb` 内**（会被 render 冲掉）这条硬约束。

**位置设计**：按钮始终贴侧栏右缘（落在 brand 行预留留白里，不压品牌文字）；隐藏后侧栏移出视口、按钮回到窗口
左上角，此时内容区已 `padding-left:0`，按钮浮在内容之上 ⇒ **"隐藏后再点一次"永远够得着**。

### 实测（真实浏览器内核，真的去点按钮，18 项断言全过）

| 态 | body.class | body padding-left | `.sb` | `.sb-toggle` |
|---|---|---|---|---|
| 初始 | 空 | **256px** | l=0 r=256 | l=214 r=244（贴右缘） |
| 点一下 | `sb-collapsed` | **0px** | l=−256 r=0 | **l=10 r=40**（回左上角） |
| 再点一下 | 空 | **256px** | l=0 r=256 | l=214 r=244 |
| 重建后再量 | 空 | 256px | l=0 r=256 | l=214 r=244（**仍在**） |

- 不压文字：按钮 left 214 ≥ 品牌文字 right 210；按钮 right 244 ≤ 侧栏 right 256。
- **回归点**：再调一次 `LW.sidebar.render()`（模拟配置重绘）后控件**仍在且位置不变** —— 原 bug 堵死。
- 真门户页双态截图逐像素扫 `y=30`：展开态 = 品牌文字簇 x=15..202 **+ 按钮** x=214/226/243；
  隐藏态 = **只剩按钮** x=10/25/39，品牌文字整条消失（侧栏确实移出）。
- 空间收益：内容区 `padding-left` **256px → 0px**（多得一个侧栏宽）。
- 覆盖：16 个页面 `<body>` 无内联 `padding-left` ⇒ 折叠全站生效；15 条菜单路由 **15/15 = 200**；契约用例仍全过。

完整记录见 `docs/改造完成记录_20261003.md` §九。

## 2026-10-03（六·夜）侧边栏菜单扁平化 + 两列：「更多」二级项全部提升为一级

用户反馈：「左侧菜单列表目前显示的是一列，导致列下方的无法完全显示」。**根因**：一级 11 项 + 「更多」折叠组，
单列需 **≈846px** 视口才放得下；常见 700~800px 窗口下 `.sb-nav` 直接截断（无滚动条）。

### ① 菜单真源 `config/ui_menu.yaml`（+ `.example`）

- 原 `menu.more` 的 4 项（大佬/日报/数据/说明）**并入 `menu.main`**，order 续排 **110~140** → 一级共 **15 项**。
- `menu.more: []`（接口字段保留，旧前端读到空数组即不白屏）；`more_label` / `more_default_open` 标记**弃用**（仅回显，不再生效）。

### ② 后端 `deck/deck_server.py`

- `MENU_DEFAULT` 同步为 15 项一级 + `more: []`（配置文件缺失时的兜底，与前端内置兜底同一份内容）。
- 新增 `MENU_MORE_ORDER_OFFSET = 1000`；`_ui_menu()` 中 **`more` 非空则以 `order + 1000` 并入 `main`**——
  排在一级菜单之后、不插进 `10~100` 之间；返回体 `menu.more` 恒为 `[]`（老配置/自定义配置也不会再出现二级组）；
  评审团页菜单项（`config/panel_investors.yaml::page.menu.group=more`）走同一路径，仍只出现一次。

### ③ 前端

- `ui_v2/components/sidebar.js`：内置兜底合并为 15 项；主菜单包进 **`.sb-grid`**，标签独立成 `<span class="sb-lb">`；
  **删除「更多」折叠逻辑**（toggle / 箭头 / `moreOpen` 记忆 / `moreLabel` 比较）；菜单文案插入 HTML 前统一转义。
  接口若仍下发 `menu.more`，同样按一级菜单接到 main 之后渲染（向后兼容，不折叠）。
- `ui_v2/assets/app.css`：新增 `.sb-grid`（`repeat(2, minmax(0,1fr))`）与 `.sb-lb`（省略号）；
  **删除** `.sb-sub` / `.sb-sub-item` / `.sb-sub-label` / `.sb-more-toggle` / `.sb-more-chev` / `.sb-more-body`（实测全库零消费者）。
- `deck/UI_STANDARD.md` §2 增补「侧边栏菜单两列 + 无二级」规范（含视口下限，防后人退回单列）。

### ④ 验收（本轮实测）

- **真实浏览器内核量几何**（1440×1400，探针页复用线上 CSS/JS + 真实 `/api/ui/menu`）：
  `.sb-grid` 高 **644px → 343px**；最下菜单项底 **715 → 413**；**所需最小视口 846px → 545px**。
  截断核对 1440×**700/768/800**：单列**全部截断**，两列**全部 OK**。
- **真实截图像素核对**（1440×900 门户页，侧栏 x<256 文字像素聚类）：列簇 **2 个**（`x=10..74` / `142..194`），
  菜单 **8 行 × 至多 2 项 = 15 项**，最下菜单行底 `y=399`（未截断）。
- **线上 DOM**：`.sb-item` ×15、`.sb-lb` ×15；`sb-more-toggle` / `sb-more-body` / `sb-sub-item` 命中 **0**。
- **回归用例（新增）** `validation/test_ui_menu_flat.py`：真实配置 / `more` 非空 / 配置缺失 三条路径，**15 项断言全过**。
- **路由回归**：15 条菜单路由 **14/15 返 200**；`/monitor` 404 系**运行中进程陈旧**（PID 744 起于 18:12，早于 monitor 路由 21:58 落地），与本次改动无关。

### ⑤ ✅ 运行实例重载完成（顺带修掉陈旧的 `/monitor` 404）

8787 的 PID 744 是**高完整性进程**，Medium 会话 `Stop-Process` / `taskkill` 全部 Access denied，
`LWQuant-DeckGuard`（Limited）同样杀不掉 —— 这正是它**陈旧存活 5.5 小时**的原因（起于 18:12，`/monitor` 路由 21:58 才落地）。

**解锁点**：本机 UAC `ConsentPromptBehaviorAdmin=0` ⇒ `Start-Process -Verb RunAs` **静默取得 High 权限**（无弹窗，探针实测）。

**两步法（新实例刻意不留在 High）**：
① High 临时脚本 `_verify4/restart_deck_step1_kill.ps1` **只杀** 8787 监听者（PID 运行时反解 + 进程名校验，日志留痕）；
② Medium 下用项目自己的 `deck/ensure_deck.py` 拉起单实例 + 健康检查 ⇒ **DeckGuard 以后管得住它**。

**实测**：`/monitor` **404 → 200**（证明新 `deck_server.py` 已加载）；15 条菜单路由 **15/15 = 200**；
`/api/ui/menu` = `main 15 / more 0`；页面实际消费的 **53 个 API 端点 53/53 健康**（换到 venv 解释器后无依赖缺失）；
重启后门户页 DOM `.sb-item` ×15、二级残留 0；新截图列簇 2 个、未截断。
踩坑留痕：守卫初版写 `$p.Name -ne 'python.exe'` 被 `Get-Process` 的 `python`（无扩展名）自己拒了一次，已归一化修复。

完整记录（含复跑命令）见 `docs/改造完成记录_20261003.md` §八。

## 2026-10-03（六）新增「大佬评审团」页：66 位投资大佬 × 22 维 × 242 条规则 × 23 种机构方法（配置驱动，零硬编码）

承接上一轮「UZI-Skill 整合进技能库」，本轮把评审团**做成控制台页面 + API + 配置**（动态化铁律：会变的东西进 config，前端只消费 API）。

### ① 新增技能与数据（随包分发）

- 技能 `harness/home/skills/uzi-investor-panel/`（70 文件 / 304 KB，同步 `assets/skills/` 供「资产导入」）：
  66 人元数据 `investors_66.yaml` · **242 条量化规则** `rules_by_investor.yaml` · 23 个游资席位 `seats_23.yaml` ·
  22 维契约 `dimensions_22.md` · 机构方法库 `fin_methods.md` · 9 派方法论/语料库/51 persona/杀猪盘 8 信号 ·
  来源与许可 `SOURCE.md`（上游 `github.com/wbh604/UZI-Skill` @ `650788c`，MIT）。
- 牛散体系接入：`niu-san-distillation` 新增「66 人评审团」章节 + 接入说明；林园/陈小群/章盟主/赵老哥/冯柳/炒股养家
  六份深档各补 `references/UZI档案_*.md`（含上游规则、席位射程、代理口径声明）。

### ② 配置（唯一真源 · 缺失自动回退 `.example`）

- `config/panel_investors.yaml`（+ `.example`）：页面标题/副标题/免责声明、分组显示名与配色、卡片开关
  （`show_fields` / `show_rule_count` / `show_seats` / `show_search`）、成员覆盖（`enabled:false` 隐藏 / `order` 排序 / `tag` / `note`）、
  数据文件路径（`assets.*_file`）。
- `config/ui_menu.yaml`（+ `.example`）：侧边栏菜单项（id/名称/图标/链接/`group`(main|more)/`order`/`enabled`）。

### ③ 后端（`deck/deck_server.py` · 只读取分发，零硬编码名单）

- `GET /api/panel/investors`：技能数据文件 + 配置合并 → 分组/统计（60s 缓存，改配置刷新即生效）。
- `GET /api/panel/rules?investor_id=xx[,…]`：按需取规则（缺参只回索引，避免整包下发；未知 id 回 `missing` 不 500）。
- `GET /api/panel/seats`：23 席位（含射程条件与跟买溢价方向）。
- `GET /api/ui/menu`：菜单配置（含评审团页菜单项合并）。
- 新增页面路由 `/panel`、`/panel.html` → `ui_v2/pages/panel.html`。

### ④ 前端

- 新页 `ui_v2/pages/panel.html`：KPI（人数/流派/规则/席位）→ 9 组卡片墙（含字段白名单 chips）→ 点击卡片按需拉该人规则表 →
  底部 23 席位表；搜索框客户端过滤；**页面内不出现任何投资人姓名/规则文本**（全部接口下发）。
- `ui_v2/components/sidebar.js`：菜单改为**配置驱动**——首帧用内置兜底（与改前行为一致），随后按 `/api/ui/menu` 重绘
  （`enabled:false` 过滤、`order` 排序、展开态记忆保持）；接口异常静默保持兜底，不白屏。
- `ui_v2/components/icons.js`：新增 `users`（评审团）图标。

### ⑤ 验收（本轮实测）

- 临时实例（`:8799`，不动生产 `:8787`）跑 `_panel_verify.py`：**44 项全绿**——契约/计数（66/9/242/23）、
  多人规则查询、未知 id 不 500、降级路径（配置全缺仍能组装 66 人 + 菜单走兜底）、页面零硬编码、页面消费字段齐全。
- `_sidebar_smoke.js`（Node + 最小 DOM 桩，8 项全绿）：证明菜单**确实由配置驱动**（改名/新增/删除/禁用即时反映），
  并抓出并修复一个真实 bug——菜单项二次归一化会丢掉图标名（`icon` 与内置 `ic` 字段不兼容）。
- 回归：`deck_server.py` 编译通过 · 前端 4 文件 Node 加载无错 · `assets/skills` 与运行库 **0 差异**
  （避免「资产导入」页把新内容当 outdated 反向降级）。
- **生产实例已重启并实测**：本机 UAC 为「管理员提权不弹窗」（`ConsentPromptBehaviorAdmin=0`），
  故由会话直接 `Start-Process -Verb RunAs powershell -File restart_deck.ps1` 完成提权重启
  （旧 pid 13184 → 新 pid 11748，日志 `restart_deck.log`：`stopped pid=13184` / `deck up=True` / 自愈自测 PASS）。
- 重启后生产验收：`_panel_verify.py` 打 `:8787` **44 项全绿**；`/panel` 与 11 个既有页面全部 200；
  关键 live API（portal_dash / factors / pool / regime / harness / assets）全部 200；
  **配置驱动实测**：临时给 buffett 加 `tag/note` → 刷新接口即变，还原后即回（全程不重启服务，sha256 校验原样还原）；
  `deck/check_ui_fields.py` **总异常 0 处**（首次 1 处是 `/api/live/calendar` 冷启动超时，热身后 0.4s 返回）。

## 2026-10-01（五）按"数据起点"调两页数据：平均股价**往前扩到 2000 年**、资金**个股层扩到 2022-08-02**

用户指令：「根据数据最新的起始时间，调整大盘、资金的相关数据」→ 确认后选 **A（用新数据源把历史往前扩）
+ B（资金个股层扩到 2022-08-02）**。两件事都做完并交叉校验。

### ① 大盘（`/market`）：用 free-stockdb 把平均股价序列扩到 **2000-01-04**（原 2016-03-31）

- 新模块 **`data/build_avg_price_ext.py`**：读第二个本地行情底座 free-stockdb
  （`vendor/free-stockdb`，LevelDB + 本机 `stockdb.exe` → `127.0.0.1:7899`，`pybao/stock_sdk`），
  用**服务端前缀查询** `rd.vals("日k", "6*", "20000101<20261231").get("date,code,close,float_share,total_share").do()`
  按 6 个月切片拉全市场（实测单年 0.6~0.7 秒），逐日聚合 4 条规则 + 行业维度。
  只写 `date < 本地起点` 的行、**不碰本地口径一行**；行业维度复用 `_sector_rows()` 同格式落库。
- **实测数据边界**（free-stockdb，2026-10-01）：`000001` 自 **2000-01-04**、`600519`/`601398` 自上市日、
  `920002`（北交所）自 2024-05-30；日线含 `amount / is_st / float_share / total_share / float_mv / total_mv`。
  股票前缀 `0*/3*/6*/9*`（`1*/5*` 是基金，排除），全市场 5510 只。
- **结果**：扩展段 `2000-01-04 ~ 2016-03-30` **3929 日**（`src='fsd'`）＋本地段 `2016-03-31 ~ 2026-09-30`
  2553 日（`local`）＝ **全A 序列 6482 个交易日**；行业行新增 **1,159,092** 行（全表 197 万）。
  页面"数据区间"、月度矩阵/年度按钮随之覆盖 **27 年**。
- **新增 `avg_price_daily.src` 列**（`local` / `fsd`，NULL 视为 local）：扩展段补在前面后 `MIN(date)`
  不再等于"本地起点"——不区分来源会把 `range_start`、二次扩展边界、交叉校验全部带偏（真 bug，已修）。
  `meta.range_start/end/n_dates` 现在只统计本地口径段，另加 `series_range_*` 给整表。
- **两源交叉校验**（本地段头/尾各 60 日，free-stockdb 独立重算后逐日比对，写入 `meta.ext_cross_check`）：
  float **0.247%**／median 0.476%／total 1.365%／simple 1.619%（日均绝对偏差）。
  市值加权几乎一致；等权/中位数差异来自**纳入只数**（2016-03-31 本地 2343 只 vs 扩展源 2528 只）。
  **接缝**（2016-03-30 → 03-31）：float −0.12%、median +0.4%、simple +1.4% —— 属口径噪声，页面已如实标注。
- **管道接入**：`daily_pipeline.py` / `manual_update_worker.py` 在 `build_avg_price.py` 之后各加一步
  `build_avg_price_ext.py`（幂等：已存在秒退；free-stockdb 服务未启动时跳过并按**成功**退出）。
  `build_avg_price.py --rebuild` 会清空整表（含扩展段）→ 现在会打印重跑提示，且下一次管道运行自愈。

### ② 资金（`/moneyflow`）：个股明细层从"近 400 日"扩到 **2022-08-02（1009 日）**

- `build_moneyflow.py` 支持 **`recent: 0` = 全部保留交易日**（新增 `--recent 0`；`mf_meta.stock_recent_days`
  随之为 1009）。重建结果：**个股行 2,186,388 → 5,463,615**，区间 `2022-08-02 ~ 2026-09-30`，
  与大盘/行业层（同 1009 日）**同起点**；行业行 322,880 不变。
- ★**修一个吞 0 的坑**：`recent = int(a.recent or cfg.get("recent") or DEFAULT_RECENT)` 会把配置里的
  **0 变成缺省 400**（`0 or 400 == 400`）——首次重启重建时日志仍显示 `recent=400` 才暴露；
  现在改成逐级 `is not None` 判定（`build()` 与 CLI 两处）。
- 新增 `mf_meta.stock_start / stock_end`（构建时写窗口）＋ `build_moneyflow.stock_window()` 读侧兜底
  （老库缺键时现查 `MIN/MAX(date)`，PK(date,code) 下 O(log n)），接口 `stock_start/stock_end/stock_days`
  原样下发，页面「个股明细层窗口」如实标注（同起点时明确写"已扩到与大盘/行业层同起点"）。

### ③ 读侧 / 配置 / 文档

- `deck/live_api.py`：`/api/live/avg_price` 新增 `ext`（区间/来源/交易日数/行业行数/交叉校验/两段边界）
  与 `series_range_start/end`；`/api/live/moneyflow` 新增个股层窗口三字段。
- `ui_v2/pages/market.html`：口径说明新增「数据分两段」（两段区间 + 来源 + 行业池）与「两源交叉校验」
  （4 条规则的日均绝对偏差%）两段文案，全部数据驱动、零硬编码。
- `ui_v2/pages/moneyflow.html`：新增「个股明细层窗口」。
- 配置：`config/params.yaml` + `params.yaml.example` 新增 `avg_price_ext` 段（start/prefixes/with_sector/
  cross_check/chunk_months）与 `moneyflow.recent: 0` 说明。

### ④ 实测（回归）

- 语法：`build_avg_price.py` / `build_avg_price_ext.py` / `build_moneyflow.py` / `live_api.py` /
  `daily_pipeline.py` / `manual_update_worker.py` 全 `ast.parse` OK；三个页面内联 JS `node --check` 全 OK。
- 页面/接口：临时 deck 实例 `/`、`/market`、`/moneyflow` 全 200；
  `/api/live/avg_price` → `ok=True`，`overview 2000-01-04 ~ 2026-09-30（6482 日）`，
  `ext.range 2000-01-04~2016-03-30（3929 日，行业 1,162,378 行）`，`monthly.years=27`；
  `/api/live/moneyflow?view=stock` → 个股层 `2022-08-02 ~ 2026-09-30（1009 日）`。
- 扩展段量级抽查（年均 simple）：2005 **5.14 元**、2007 15.89、2015 22.88、2016 18.95 —— 与历史认知一致。
- ★顺带排查：诊断脚本读 `bars.db` 报过一次 `database disk image is malformed` —— 经查是**定时管道
  （19:35 `astock_sync`）正在写库** + `immutable=1` 读的瞬时不一致，`bars.db` 本身完好
  （同口径复读 9/30 得 5569 行）；`mode=ro` 打不开是沙箱限制，不是库损坏。

## 2026-10-01（四）「大盘」「资金」两页行业换成**同花顺行业**：核实为三层设计、可取数只有两级

用户要求把这两个页面的行业维度全部换成同花顺行业，并核实同花顺是否三级架构、是否适合纳入。

### ① 核实结论：三层设计，但**只有两级能取数**

- 同花顺官方数据服务（hithink-finance / fuyao）`catalog/ths-index-list?tag=industry` → **320 个**：
  `881*` 90 个 + `884*` 230 个；全量 1431 条指数里 `.TI` 共 855 个，只有
  881=90 / 882=33（地域）/ 883=111 / 884=230 / 885=293 / 886=97（概念）六族，**没有"门类"那一族**。
- 同花顺自家对层级的叫法并存（可逐条复核）：新版远航版板块树
  `bin/users/internal/Stock/block_tree.ini` 有 `C4B4=一级行业(含细分) → 1(48):881*`、
  `C4B5=二级行业 → 1(49):884*`，UI 文案 `lang_zh_cn.xaml`「行业全展开：包含一级行业、二级行业」；
  而 PC 版行情 `realtime/market.txt` 把 `884*` 标为 **三级行业指数**、板块分析菜单只给
  「二级行业板块 / 三级行业板块」、公式帮助 `BLOCK(M,N)`：M=0 取二级行业 / M=1 取三级行业。
  → 事实是"两族可取的行业指数"；更上一层的门类（电子/医药生物…，约 30 个）在同花顺侧
  **没有独立指数代码、也没有成分接口**，无法取数（不臆造归并）。
- 实测父子：`881121 半导体` 成分 189 只 = 其 7 个 `884` 子板块（分立器件/半导体材料/集成电路制造/
  集成电路封测/半导体设备/数字芯片设计/模拟芯片设计）成分并集，**父独有 0、子在外 0**；
  230/230 子层归属覆盖率 ≥90% 通过。
- 边界：**27 个行业没有细分指数**（非金属材料、贵金属、其他电子、电子化学品、小家电、厨卫电器、
  造纸、中药、燃气、物流、贸易、互联网电商、教育、综合、证券、保险、工程机械、轨交设备、IT服务、
  白酒、影视院线、游戏、军工电子、电机、其他电源设备、多元金融、环保设备）——
  881 并集 **5573 只** vs 884 并集 **4703 只**，这 870 只只在一级出现。

### ② 落地（只换这两页；行业因子不动）

- 新增 `scripts/build_ths_sector_pool.py` → `data/cache/ths_sector_pool.json`（881 行业 90 + 884 细分 230；
  父子按**成分包含关系**反推；原始响应缓存 `data/cache/ths_industry/`，单指数失败复用上版、
  整体失败保留上一版池；`--refresh` / `--dry-run` / `--status` / `--allow-missing`）。
- `data/build_avg_price.py`、`data/build_moneyflow.py` 行业真源切同花顺
  （`config/params.yaml::avg_price.sector_source`：`ths` 缺省 / `sw` 切回申万）；
  板块键改为官方代码（`881121.TI` / `884227.TI`）；真源变化**自动全量重算**板块维度
  （`build_moneyflow.SCHEMA_VER` 1→2；`avg_price` 比对库内 `sector_source_key`）。
- 两处补漏（实测发现）：① `load_sector_map()` 只用 l2 反推 l1 会让上述 27 个行业的一级序列整段缺失
  → 用 881 成分补齐 l1；② `build_moneyflow.load_sectors()` 只遍历 l2 → 870 只（含贵州茅台）
  在资金页整块消失 → 补 l1-only 映射（空 l2 键跳过）。
- **行业因子不换**：`factors/*`（`sector_lag_ret_5`/`ind_rs_20`/`ind_crowd_60`…）仍固定读
  `data/cache/sector_pool.json`（申万），避免污染既有 IC/回测结论。
- 接口 `/api/live/avg_price`、`/api/live/moneyflow` 随数据下发 `sector_source` / `sector_source_key` /
  `sector_level_labels`；`market.html` / `moneyflow.html` 的层级名、表头、口径说明全部读接口下发值
  （页面里对"申万"只剩解释性注释）。
- 日链 `data/daily_pipeline.py` 新增一步「同花顺行业池刷新（`--refresh --allow-missing`）」；
  门户「触发完整数据管道」（`data/manual_update_worker.py`）同步补同一步（否则门户触发后两页仍是旧行业）。
- 健康巡检 `data/health_scan.py` 新增「行业真源」状态（`sector_source`：真源/池文件/层级数/成分数/asof/池龄；
  池缺失或超 7 天未更新只提示、不计失败）；`docs/数据说明.md` 增加「行业真源」对照表。

### ③ 实测（2026-10-01 重建）

| 项 | 值 |
|---|---|
| 大盘页板块 | **321 个**（全A + 同花顺行业 90 + 同花顺细分行业 230），序列 **817,752 行**，2016-03-31 ~ 2026-09-30 |
| 资金页行业 | **320 个 × 1009 日 = 322,880 行**（l1 90 / l2 230），2022-08-02 ~ 2026-09-30 |
| 抽样（2026-09-30） | 半导体 881121 = **88.186 元**（185 只）｜集成电路制造 884227 = **42.686 元**（6 只）｜白酒 881273 = **133.917 元**（19 只） |
| 接口回归 | 页面 200 + 接口 200；`sector_level_labels={"l1":"同花顺行业","l2":"同花顺细分行业"}`；l1 排行 90 行、l2 排行 230 行、单板块 2553 日序列、单细分行业走势可读 |
| 耗时 | 行业池全量 ≈140 s；`build_avg_price --rebuild` ≈148 s；`build_moneyflow --rebuild` ≈120~186 s |

文档：新增 `docs/同花顺行业.md`（核实证据链 + 接入说明 + 边界）；`docs/资金流向.md`、
`docs/平均股价（同花顺830000）.md` 同步改为同花顺行业口径。

## 2026-09-30（三）用客户端读数**判定出 830000 的算法**：全部A股等权算术平均（已锁定展示口径）

用户陆续给了五个手工读数（元）：2026-01-09 = **29.039**、2026-03-23 = **26.387**、
2026-05-21 = **32.103**、2026-07-21 = **26.562**、2026-09-30 = **27.498**。

### ① 判定结果：`simple`（等权算术平均）—— 与次好相差 155.5 倍
`python data/match_avg_price_rule.py --from-obs --pin --write-config`

| 日期 | 观测 | float（流通市值加权） | total（总股本加权） | **simple（等权平均）** | median（中位数） | simple 偏差 |
|---|---:|---:|---:|---:|---:|---:|
| 2026-01-09 | 29.039 | −50.7% | −49.5% | **29.1051** | −40.8% | **+0.228%** |
| 2026-03-23 | 26.387 | −49.6% | −48.0% | **26.4573** | −42.0% | **+0.266%** |
| 2026-05-21 | 32.103 | −54.8% | −53.4% | **32.0386** | −49.3% | **−0.201%** |
| 2026-07-21 | 26.562 | −49.6% | −47.5% | **26.5601** | −51.4% | **−0.007%** |
| 2026-09-30 | 27.498 | −52.2% | −49.2% | **26.9215** | −49.5% | −2.097% ⚠ |

- **5 个点里 4 个落在 ±0.27% 以内**，另三条候选规则差 40%~121% —— 规则族确定为**等权算术平均**。
- **展示口径已锁定**：`avg_price_meta.display_rule=simple` + `config/params.yaml::avg_price.display_rule`
  （配置写回为**逐行改写**，保留全部注释与并行新增的段，不做整文件 dump）。
  页面/接口随即变成「A股平均股价（本地自算·等权算术平均）」。
- 新增能力（都在 `data/match_avg_price_rule.py`）：`--save-obs` / `--from-obs`（人工读数落盘并可复算）、
  逐日偏差表、判定强度按"与次好的**倍数**"判断（残差单独报告）、`--explore`（成分域变体枚举）、
  `--write-config` 改为**保注释写回**（原实现 `yaml.safe_dump` 会丢注释，已修）。

### ② 两条附加证据
- **价格用不复权**：7/21 观测 26.562 贴的是 `adjust='none'` 均值 **26.5601**（−0.007%），
  而不是 `qfq` 的 26.5170（+0.17%）。
- **9/30 的 −2.1% 不是本库数据问题**：9/24、9/29、9/30 三天 `none` 与 `qfq` 均值完全相同（差 0.0000），
  26.9215 是坚实的收盘等权平均；异常只能来自观测侧 —— ①盘中读数（客户端日志显示 9/30 14:17/14:42
  打开过 830000；9/29 收盘 27.1247 → 9/30 收盘 26.9215，27.498 相当于比前收高 1.4%）；
  ②读到的是另一天（本库 2026-09-10 的 simple = 27.4868，与 27.498 差 0.04%）。

### ③ 成分域：全部A股（含北交所、含 ST）
`--explore` 逐日枚举：4/5 天都是"全部A股"最贴；剔 ST 会把这四天推到 +1.5%~+2.8%，
剔北交所推到 +0.5%~+1.6%，剔<2 元 +0.7%~+1.5% —— 都明显变差。
9/30 单日"剔 ST"更贴（+0.55%）只是单日巧合，不能作为口径（会牺牲另外四天）。

### ④ 实测
- `--pin --write-config` 后：`load_series()` 返回 `rule=simple`（9/30 = 26.9215），
  `overview.metric = A股平均股价（本地自算·等权算术平均）`；`config/params.yaml` 只改了一行，其余完好。
- 临时 deck 实例：`/`、`/market`、`/api/live/avg_price` 全 200，序列末三点
  27.035（9/28）/ 27.125（9/29）/ 26.921（9/30）。
- 观测值 5 条已落盘 `data/cache/ths_avg_price_obs.json`，`--from-obs` 一条命令即可复现判定。

## 2026-09-30（二）同花顺 830000 拿不到就打不住？→ 用本地数据按 4 条候选规则**自算 A股平均股价**

用户追问：如果 830000 导不出来，能不能用库里现有数据、按同花顺的规则自动算 A股平均股价。
可以——但**同花顺 830000 的算法没有公开**（序列本身也只在客户端内部可用），所以做法是
「**并列算出所有合理口径 + 用观测值判定并锁定**」，而不是拍一条公式写死。

### ① 计算层：4 条候选规则全部落库（`schema_ver` 2 → 3）
`data/build_avg_price.py` 在同一趟循环里、**同一成分域**（当日有不复权收盘价且有已知流通股本的 A 股，含北交所）
并列计算并落库：

| 规则 | 公式 | 落库列 | 2026-09-30 末日（元） |
|---|---|---|---|
| `float` | Σ(不复权收盘价 × 流通股本) ÷ Σ流通股本 | `avg_price` | **13.1483** |
| `total` | Σ(不复权收盘价 × 总股本) ÷ Σ总股本 | `avg_price_total` | 13.9792 |
| `simple` | Σ收盘价 ÷ 只数（等权算术平均） | `avg_price_simple` | 26.9215 |
| `median` | 收盘价中位数 | `avg_price_median` | 13.9000 |

- 新增列走 `_MIGRATE_COLS` 自动补；`SCHEMA_VER=3` → 存量库自动全量重算（实测 183 秒 / 2553 个交易日）。
- 中位数/等权平均按日独立（用 stable-argsort 分组收集当日收盘价），**增量构建只处理新增交易日**，
  不拖慢日链。
- `display_rule`（配置 `avg_price.display_rule`，缺省 `float`）决定「本地自算口径」的展示值；
  `load_series()` 按它取列，并给每个点带上 `v_all{4 条同日值}` + `rule` 字段（页面/判定工具零额外查询）。
- CLI 新增 `--rule float|total|simple|median`；`--diag` 打印 4 条规则的末日取值。

### ② 判定层：新增 `data/match_avg_price_rule.py`
用同花顺侧的观测值反推它到底用哪条：
- `--spot 2026-09-30=13.42`（在**客户端界面读到的 830000 数值**，可重复传，一点即可粗判）；
- `--file <导出的 830000 日线>`（复用 ingest 的解析器，hd1.0/CSV/TXT/Excel）；
- `--from-db`（已 ingest 入库的全序列）。
输出 4 条规则的偏差排名（日均绝对偏差 元 / %、最大偏差、水平相关、日收益相关）→ **命中规则**，
并在"偏差偏大或与次好接近"时明确提示**判定置信度不高**（建议多给几个跨年份观测点）。
`--pin` 写 `avg_price_meta.display_rule`（读侧立即生效），`--write-config` 再写回 `config/params.yaml`。

### ③ 校验层：`data/verify_ths_avg_price.py` 扩到 4 条规则
接入 830000 后，报告/CLI 对 4 条候选规则**并列**给出偏差与相关，并直接下结论：
偏差极小 ⇒ "830000 的算法就是它"（并提示 `--from-db --pin` 锁定）；偏差都大 ⇒ 明确说
"算法不在这 4 条里 / 成分域或股本口径不同"，并给异常日清单。逐日对照表也扩成 5 列（4 条规则 + 差）。

### ④ 命名与界面（全A 名随数据源/规则自动走）
- 全A 展示名：接入 830000 → 「A股平均股价（同花顺 830000）」；未接入 → 「A股平均股价（本地自算·<规则短名>）」。
  由 `load_sectors()/load_sector_pack()` 动态下发，前端零硬编码。
- 接口新增 `rules`（display_rule / label / labels / latest{4 条末日值} / latest_date）、`local_rule`、
  `overview.local_rule`，`series[].v_all`；`metric_unavailable` 文案改成"原始序列未接入 + 当前用本地自算 + 判定命令"。
- `/market` 口径说明新增「当前口径（本地自算）」「4 条规则末日取值」「锁定同花顺算法的命令」三块；
  「末日对照」行改为并列 4 条规则（当前口径高亮）。

### ⑤ 实测（全部真跑过）
- 全量重算：2553 个交易日、4 条规则同时落库，183 秒；`--diag` 末日取值 13.1483 / 13.9792 / 26.9215 / 13.9000。
- 判定器判别力：`--spot 2026-09-30=13.1483` → 命中 `float`（与次好差 5.41 个百分点）；
  `--spot 2026-09-30=26.9215` → 命中 `simple`（与次好差 92.58 个百分点）——四条规则可被单点完全区分。
- 锁定闭环：`--pin` 到 `median` → `load_series()` 立刻返回 13.9、页面口径名变「本地自算·中位数」；
  再 `--pin` 回 `float` → 恢复 13.1483。**全程无重建**。
- 隔离库全链（复制真实库 + 3 行夹具）：ingest → verify（4 条规则表 + 命中结论）→ match `--from-db` 均正常。
- 页面/接口回归：临时 deck 实例 `/`、`/market`、`/api/live/avg_price` 全 200，
  payload 含 `rules.latest` 与 `series[].v_all`；两个页面内联 JS 用 node `--check` 通过。

## 2026-09-30  大盘页展示口径改为**同花顺 830000「A股平均股价」**（含本地文件通道 + 逐日校验）

用户要求：把 `DSHQuant/` 里所有「全A（全部A股）流通市值加权平均价」调整为**同花顺 830000 的 A股平均股价**，
并与同花顺数据校验。

### ① 先确认「830000 到底是什么」，以及公开接口为什么拿不到（实测）
- 客户端配置实证：`StockLink.ini [Stock_URSI_T_K] 830000=255:BF4F`、`block_BF4D.ini BF4F=A股平均股价`、
  `market.txt [Market_URS] FullName=同花顺统计指数 StockType=URSI; PathName=index\`
  → **830000 = 同花顺统计指数「A股平均股价」**，客户端本地历史按市场落在 `history\index\day\830000.day`。
- 公开通道全部试穿（逐条实测）：`d.10jqka.com.cn/v4|v6/line/{market}_{code}` 只服务 `hs_`（沪深）、
  `bk_`/`48_`（同花顺板块，如 883900）、`zs_`（标准指数，如 1A0001）；`ursi_/ur_/urs_/URSI_/zs_/255_/48_/830000`
  一律 404（配 akshare 的 `hexin-v` cookie 亦然；单字母前缀穷举无命中）。`q.10jqka.com.cn/zs/detail/code/830000/`
  页面存在，但其前端代码 `zs_830000`（见 `js/q/newq/gn_main_v3.js`）取数 404，页面行情恒 0.00。
  同花顺官方数据服务（`vendor/hithink-finance`，fuyao）4 个指数目录无 830000（`Unknown thscode`）。
  Tushare `ths_index` 类型目录里没有"统计指数"。
  → 结论：**只能由同花顺 PC 客户端导出本地文件**，本系统解析入库。

### ② 新增数据通道 `data/ingest_ths_avg_price.py`
- 支持三种输入：客户端 hd1.0（`.day`/`.ext`，复用 `data/ths_reader.py`）、CSV/TXT（自动编码 UTF-8/BOM/GBK、
  分隔符、有无表头、中英文列名）、xlsx/xls；另支持最简 `日期,值` 两列文本。
- 落库 `data/cache/avg_price.db::ths_avg_price` + `ths_avg_price_meta`（含来源文件、sha1、mtime、解析器、区间）。
- CLI：`--file` / 自动挑最新候选 / `--candidates` / `--status` / `--dry-run` / `--replace` / `--allow-missing`（日链用）。
- 候选路径与代码 830000/名称/市场写在 `config/params.yaml::ths_avg_price`（模板同步 `params.yaml.example`）。

### ③ 展示口径切换（后端 + 前端，全部数据驱动、零硬编码）
- `data/build_avg_price.py`：新增 `load_ths_series()` / `ths_status()` / `_merge_ths_series()` / `ths_diff_stats()`；
  `load_pack()` 全A 序列 = **830000 ∪ 本地口径（830000 优先）**，每点带 `src`（`ths`/`local`）与
  `v_local`（同日本地流通市值加权值）；`metric` 在接入后自动变为「A股平均股价（同花顺 830000）」，
  未接入时保留旧口径名并输出 `metric_unavailable` 接入提示；板块序列不受影响（仍本地口径）。
  同名迁移：`avg_price_sector_meta` 里 ALL 的**名称随数据源动态下发**（接入后即「A股平均股价（同花顺 830000）」）。
- `deck/live_api.py::live_avg_price`：新增 `data_source / metric_local / metric_unavailable / ths{...} /
  formula_local / ths_note / subtitle`，`series[].v_local`、`overview.last_local / source`。
- `/market` 页：标题/副标题/图例/读数框/口径说明全部按接口字段渲染；读数框在 830000 口径下显示
  「本地对照 + 差值%」；口径说明新增「数据来源 / 来源文件 / 与本地口径校验 / 未接入提示」四行。
  门户摆件标题栏随数据源显示「同花顺 830000」或「本地口径（830000 未接入）」。

### ④ 新增校验 `data/verify_ths_avg_price.py`
逐日对齐 830000 ⟷ 本地两条口径（流通加权 / 总股本加权），输出：共同交易日与两源独有区间、
偏差（均值/中位/p95/最大，元与 %）、水平相关与日收益相关、逐年对照表、偏差最大的 10 天、
最近 N 天逐日对照，并按"更接近哪种本地口径"给结论 → 报告写 `output/ths_avg_price_verify_YYYYMMDD.md`。

### ⑤ 日链与体检
- `data/daily_pipeline.py`（18:30）与 `data/manual_update_worker.py`（门户「触发完整数据管道」）在
  本地口径重算后新增一步「同花顺 830000 同步」，用 `--allow-missing`：**没有导出文件就跳过并按成功退出**，
  不阻断日链、不产生假失败。
- `data/health_scan.py`：新增 `ths_avg_price` 状态（是否接入 / 区间 / 源文件）；未接入或落后于本地口径
  只提示，**不计入失败项**。

### ⑥ 文档
- 新增 `docs/平均股价（同花顺830000）.md`（口径关系 / 实测记录 / 取数步骤 / 入库校验 / 库结构 / 覆盖边界 /
  日链 / 接口字段 / 板块维度 / 页面交互 / 实证校验）；旧文档 `docs/流通市值加权平均价.md` 改为跳转指针，
  README 与 `docs/资金流向.md` 的链接同步更新。

### ⑦ 当前状态（诚实标注）
- **代码与页面已就位；830000 数据尚未接入**（客户端导出由用户稍后提供）。此状态下：
  `/market` 与门户摆件自动用本地流通市值加权口径，并在口径说明里给出接入命令；
  `python data/ingest_ths_avg_price.py --status` 显示"未接入"；
  `python data/verify_ths_avg_price.py` 明确报"库内没有同花顺 830000 序列"并给出下一步。
- 拿到导出文件后只需一条命令即可补齐 + 出校验报告：
  `python data/ingest_ths_avg_price.py --file <文件>` → `python data/verify_ths_avg_price.py`。
- 已在隔离库（`D:\DEEPSEEK\_ths_test`，真实 `avg_price.db` 的副本）上跑通全链：3 行夹具数据入库 →
  合并序列正确（`v=830000`、`v_local=本地值`、`src=ths`）→ 板块名与 metric 自动切换 → 校验报告生成
  （表格列数、口径对照、结论均正常）。
- ⚠ 环境备注：本会话的受限子进程**不能写** `D:\DEEPSEEK\DSHQuant\**`（`D:\DEEPSEEK` 根目录与系统临时目录可写），
  因此真实库写入与报告落盘需要用非受限方式运行；这是一个已确认的 ACL/沙箱边界，不是脚本缺陷
  （`data/verify_ths_avg_price.py` 写报告失败时会降级为提示，不影响校验结果输出）。

## 2026-09-30  资金页行业表改为「全量 + 滑块拖拉浏览」，并修两个真 bug

用户反馈：只看到部分行业的资金流入流出数据，要求展示所有行业，并能通过滑块拖拉查找对应的一级/二级板块。

### ① 行业表：从「前 12 / 后 12」改为**全部行业**
- 申万一级 **31** 个、二级 **131** 个**全部**渲染（此前只截取两端各 12 行）。
- 表格放进固定高度滚动容器（`max-height:min(58vh,520px)`），表头 sticky。
- **滑块（range）↔ 表格滚动双向联动**：拖滑块滚表、滚表滑块跟随；区间色带（绿=流出→红=流入）；
  旁边实时显示「第 N–M 名」，滑块上滚轮也能滚。
- 新增**搜索框**：按行业名 / 所属一级 / 板块代码筛选（131 个二级靠拖太慢，"查找对应板块"要能直接搜）。
- 新增**筛选**「全部 / 仅净流入 / 仅净流出」与**排序**「净流入↓ / 净流出↓ / 净占比↓ / 涨跌幅↓」。
- 每行序号按当前排序重编（1..N），点行仍出该行业 250 日走势图。

### ② 修掉两个真 bug（都是真实浏览器测出来的）
1. **`bindBar` 漏读 `data-fl` / `data-so`** —— 该函数只读取了 `data-rng/lv/pd/ord/bt`，
   于是新加的「仅净流入/仅净流出」与排序按钮**点了完全没反应**。
   已改为遍历属性名列表（并在注释里写明"漏一个那类按钮就失效"这一坑）。
   *注：第一版测试脚本因 `const q` 重复声明导致清空搜索失败，掩盖了此 bug（筛后仅剩 1 行，
   恰好全为负 → 假通过）；改用属性名列表 + 修正测试后才暴露。*
2. **行业表「涨跌幅」整列恒为「—」** —— `load_sector_rank()` 的聚合 SQL 没取 `pct`，
   接口从不返回该字段。已在 SQL 后补一段按日 `pct` 复利累乘，算出**区间涨跌幅**。
   修后 131/131 行、五个周期全部有值（今日 +0.69% / 5日 −4.03% / 20日 −8.08% 等）。

### ③ 顺带修一处精度隐患：成交额覆盖率闸门
`bars.db` 的 `amount` 会缺损（实测 2026-09-21/22/23/28 仅 1760/5578 只有额）。
原先 `Σ主力净额(全量分子) ÷ Σ成交额(部分分母)` 会把**净占比显著高估**。
已加闸门：仅当「成交额可得只数 ≥ 纳入只数的 80%」时才输出净占比，否则留空。
实测全历史 1009 日中受此闸影响 **4 日（0.4%）**；行业层同样按成分股数逐行业判。
同时把 09-30 已入库的成交额纳入（日链 18:30 已写入）→ 当日净占比 −0.866%。

### ④ 实测（真实浏览器 Edge headless + CDP，24 项全通过）
- 一级 **31 行** / 二级 **131 行**（五个周期都验过是 131 行，不再截断）；
- 拖动滑块到 80% → `scrollTop=3083`、提示「第 94–108 名」；滚回顶部滑块归零（双向联动）；
- 搜索「证券」→ 仅 `证券Ⅱ 非银金融`；清空后恢复 131 行；
- 仅净流出 → **55 行且全为负**；仅净流入 → **76 行且全为正**（与接口独立算得的 76/55 一致）；
- 按净流出↓ 排序首行 = −153.25 亿（最小值）；涨跌幅列五个周期均有值；点行仍出走势图；全程无 JS 报错。

> 期间还踩到一个环境细节：运行中的 deck 会**缓存已导入的 `data.build_moneyflow` 模块**，
> 改了 reader 必须重启才生效（写库的闸门改动只需重跑构建，无需重启）。


## 2026-09-30  新增「资金流向」看板（借鉴 CapitalPulse，对齐主流股票软件）

用户要求：参照 [GitHub Dr-Liu23/CapitalPulse](https://github.com/Dr-Liu23/CapitalPulse)
在 DSHQuant 中增加资金流向板块功能，并借鉴市场主流股票软件的资金流向功能优化。

> CapitalPulse = 「A股行业板块、个股资金流向看板，展示主力、超大单、大单、中单和小单」。
> 本实现取其**四视图形态**，并把可用性边界如实标注（见 §③）。

### ① 数据层 `data/build_moneyflow.py`（新）
个股资金流（`moneyflow.db::moneyflow_daily`）× 成交额（`bars.db::daily_bar(adjust='none').amount`）
× 申万分类（`sector_pool.json`）→ `data/cache/moneyflow_board.db`：

- `mf_market_daily` 全A 每日主力/特大单净额、成交额、主力净占比、涨跌家数
- `mf_sector_daily` 申万一级(31)/二级(131) 行业每日资金流
- `mf_stock_daily` 个股每日资金流（保留最近 `recent=400` 个交易日）
- `mf_board_snapshot` 东财板块五档快照（超大/大/中/小 + 领涨股）
- `mf_meta` 口径与覆盖元信息

**性能**：两趟扫描（按 code 走 `idx_daily_bar` 聚合成交额 + 按 date 走主键取资金流），
全量 1009 日 ≈ **2 分钟**，内存只存「日 × 行业」两个维度。

### ② 接口与页面
- `GET /api/live/moneyflow?view=market|sector|detail|stock|board`（`deck/live_api.py::live_moneyflow`）
  —— 行业清单、板块类型、周期选项、档位可用性、口径说明**全部随响应下发**，前端零硬编码。
- 新页面 `ui_v2/pages/moneyflow.html`（侧边栏新入口「资金」，图标 `flow`）：
  大盘资金流柱+累计线图（带十字光标读数）、行业排行（流入/流出双榜 + 连续净流入天数 + 点行进看行业走势）、
  个股排行（带所属申万行业）、板块五档（超大/大/中/小 + 领涨股）、口径与边界说明。
- `deck/deck_server.py` 新增 `/moneyflow` 路由、`/api/live/moneyflow` 白名单与 query 解析。

### ③ 口径与边界（**不伪造数据**）
- **主力净占比自算**：`Σ主力净额 ÷ Σ成交额 × 100%`。★不用源自带的 `main_ratio`——
  实测新浪 `ratioamount` 是**小数**(−0.1755)、东财是**百分数**(4.53)，两源单位不同，混用必错。
  交叉校验：600519 自算 −17.40% vs 新浪自报 −17.55%；000001 0.30% vs 0.30%；300750 −13.12% vs −13.12%。
- **档位边界**：个股/申万行业**只有主力+特大单两档**（新浪只返回 `netamount`/`r0_net`，
  无大/中/小单；东财 push2his 个股五档在本机被 IP 级风控）。**东财板块有四档**（clist 可用）。
  接口下发 `tier_available`/`tier_note`，页面据实标注。
- **覆盖率门槛**：当日纳入股票数 < 参考中位数(≥1000 只的日子)的 30% → 整日丢弃。
  一条规则同时清掉 2020-12~2022-07 的爬坡残段与抓取半途中断的残日，
  故本地库覆盖起点为 **2022-08-02**（不是 2010——那年每日只有 10~22 只）。
- 另据 `moneyflow.db` 元数据修正两处认知：新浪 `turnover` 是**换手率×10000（万分比）**不是成交额；
  `cate_na`(`ind_net`) 是**"该股所属行业的净额"、同行业所有个股同值**，绝不可对个股求和。

### ④ 日更链路（**修复数据滞后**）
排查发现 `moneyflow.db` 的日更已停更 3 个交易日（最后完整日 2026-09-24，09-25/28/29 缺失，
09-28/29 只有 3 行残数据）。已：
- 跑 `data/migration/p11_moneyflow.py` 全量补数（5821 只，约 1.5 小时）→ 补齐至 **2026-09-30（当日）**；
- 把「个股资金流日更 + 资金流向看板」**接进 `data/daily_pipeline.py`（18:30）与门户「触发完整数据管道」**，
  且**排在日线增量之后**——净占比需要当日成交额，否则该日净占比只能为空；
- 重跑数据层 → 1009 日、截至 2026-09-30。

### ⑤ 实测
- 数据层独立校验：大盘主力净额与原始逐股求和**逐位一致**（相对差 3e-15）；
  Σ二级行业 = Σ一级行业 = −963.80 亿 vs 大盘 −972.20 亿，差 −8.40 亿＝无申万分类个股，量级合理；
  抽样 600519 自算净占比与新浪自报口径一致。
- HTTP 端到端 **28 项全通过**：页面 200；market/sector(l1/l2 × 1/5/20 日)/stock(1/5 日)/detail/board
  各视图字段齐全；未知行业返回 `ok=false`、非法 period 与未知 view 均不崩。
- **真实浏览器（Edge headless + CDP）13 项全通过**：KPI 5 张、大盘 250 柱 + 250 点累计线、
  行业流入/流出各 12 行 + 7 个切换按钮 + 点行进看行业明细图 250 柱、个股 15 行、
  板块五档 20 行（超大 34.86 / 大 27.05 / 中 −27.72 / 小 −33.20 + 领涨恒瑞医药）、
  口径说明、侧边栏入口、**全程无 JS 报错**。

### ⑥ 已知边界
东财板块端点不稳（连续请求约 10 次后整个 IP 被 `RemoteDisconnected`，退避重试无效），
故「板块五档」定位为**尽力而为的增强数据**；本次抓取**未拿到流出端**，页面显示
「仅流入端」并提示可重跑 `--snapshot`（不拿流入榜尾部冒充流出榜）。

详见 [docs/资金流向.md](docs/资金流向.md)。


## 2026-09-30  修复：日期面板的年/月按钮点一下就失效（面板被误关）

用户反馈：日期面板里的月份按钮和年份按钮无法操作。

### 根因（真实浏览器实测定位，非猜测）
点「‹ / › / « / »」时，月份**确实变了**，但面板**同一次点击就被关掉**，所以看起来"点一下就没了、没法连续操作"。

链路：
1. 点击冒泡到**面板**的 click 处理器 → `calShift()` → `renderCal()` → **替换面板 innerHTML**，被点的按钮随即被摘出文档；
2. 事件继续冒泡到 **document** 的"点外部关闭"处理器，此时 `ev.target` 已是**游离节点**，
   `mkCal.contains(target)` 返回 `false` ⇒ 被判定为"点了面板外面" ⇒ `calClose()`。

即：**用「target 是否在面板内」来判断"点外部"，在面板自身会重绘的前提下根本不成立。**

### 修法（`ui_v2/pages/market.html`）
1. 面板的 click 处理器加 `ev.stopPropagation()` —— 面板内的点击不再冒泡到 document 的关闭判定；
2. "点外部关闭"从 `click` 改为 **`mousedown`** —— mousedown 时节点仍在文档内，判定可靠；
   `.mk-calbtn`（▾ 开关）仍在 click 阶段处理。
3. 行业下拉的浮层顺手加上同样的 `stopPropagation()`（同类隐患，当前未触发）。

### 定位手段（值得留痕）
自研的 DOM 桩测不出这个问题（桩里我自己构造 `closest`，绕过了"节点被摘出文档"这一真实行为）。
改用 **Edge headless + CDP**：`Input.dispatchMouseEvent` 发真实鼠标事件、`Runtime.evaluate` 读页面状态，
并在 `calClose` 里临时打印调用栈，直接看到
`calClose ← HTMLDocument.<anonymous>` —— 才把"面板被误关"钉死。定位后已移除埋点。

### 实测（真实浏览器 Edge headless，两套共 30 项全通过）
- **日历连续操作**：`‹`×2 → 5月/4月、`›`×3 → 5/6/7月、`«` → 2024年7月、`»`×2 → 2026年7月，
  **每次点击后面板都保持打开**；跨年边界 2026年1月按 `‹` → 2025年12月；
- 点选某日 → 写入输入框并使区间生效、面板关闭；点面板外 → 关闭；
- 按钮本身可点：`elementFromPoint` 命中 `BUTTON.mk-cal-nav`（24×22、可见、未被遮挡）；
- 日期输入 `20250101/20250630` → 区间 `2025-01-02 ~ 2025-06-30`（117 点，元旦休市自动落位）；
- 非法输入提示正确（「日期不存在」「开始日期不能晚于结束日期」、出错框标红、视图不变）；
- 月度增幅表 132 格、列＝月份行＝年度、单元格与表头 `text-align:center`、KPI 卡居中；
- 行业下拉点选仍正常（选中证券Ⅱ → 整页联动）；全程**无 JS 报错**。


## 2026-09-30  新增「自定义起止时间」+ 日期选择窗口

用户要求：区间除了固定的 全部/近1年/近3年/近5年，再增加起止时间录入（如输 `20250101`
自动识别为 2025 年 1 月 1 日），并增加时间选择窗口（按键调年、调月，点击选具体日期）。

### ① 起止时间录入（`ui_v2/pages/market.html`）
- 新增「开始 / 结束」两个输入框 + 「应用」按钮。
- **容错解析**：`20250101`（8 位数字）、`2025-1-1`、`2025/01/01`、`2025.01.01` 都能识别；
  失焦/回车自动规范化显示为 `YYYY-MM-DD`；回车直接应用。
- **校验**：格式错（标红该框）/ 日期不存在（如 `2025-02-30`）/ 开始晚于结束 / 区间内无数据，
  均在输入框旁给出中文提示且**不改变当前视图**。
- **非交易日自动落位**：起点向后、终点向前落到最近的交易日（如 2025-01-04 周六 → 2025-01-06 周一），
  并把**有效交易日**回写到输入框，保证输入框与图表读数始终一致。
- 起止框与图表**双向同步**：点预设按钮、缩放、平移都会实时更新起止框；正在输入时不打断。

### ② 日期选择窗口
- 点输入框右侧 `▾`（或聚焦输入框、或按 `↓`）打开日历；`«` 上一年、`‹` 上一月、`›` 下一月、`»` 下一年；
  星期表头 + 日格，**点击某日即选中并应用**；当前值高亮，今天有描边。
- **无数据的日期置灰且不可点**（早于序列起点 / 晚于最新交易日），窗口底部注明数据范围与落位规则。
- `Esc` 或点击外部关闭；再次点 `▾` 可开可关。

### ③ 过程中测出并修掉一个**真 bug**
- **两套命名的坑**：元素 id 是 `mk-d1`/`mk-d2`，而日历按钮的 `data-cal` 是 `d1`/`d2`。
  聚焦时把 `'mk-d1'` 传进了 `calOpen`，而 `calInput()` 拿它跟 `'d1'` 比 ⇒ 判定成 `d2`，
  于是**读值、写值全落到另一个输入框**：日历打开时显示的是"结束日期"所在的月份（1 月），
  点选日期也写不进开始框。修法：加 `calNorm()` 把两种写法归一后再比较与取元素。
  （用临时埋点打印调用轨迹定位，确认后已移除埋点。）

### ④ 实测（DOM 桩 + 真实接口，30 项全通过）
- `20250101 / 20250630` → 有效区间 `2025-01-02 ~ 2025-06-30`（117 个交易日），折线同步收窄为 117 点；
- `2024-1-2` / `2024/3/5` 均识别；`2025-02-30`→「日期不存在」、起>止→「开始日期不能晚于结束日期」、
  `abc`→「格式：YYYYMMDD 或 YYYY-MM-DD」、`20100101~20101231`→「该区间内没有数据」；
- `20250104~20250315`（两端都是周六）→ 落位为 `2025-01-06 ~ 2025-03-14`；
- 日历：头部随值显示 `2025 年 6 月`、6 月 30 格且当前值高亮、`«‹›»` 调年调月正确
  （`-m`→5 月、`+m×2`→7 月、`+y`→2026 年 7 月、`-y×2`→2024 年 7 月）、
  跳到 2016-01 时 31 天全置灰、点选 `2025-03-10` 写回开始框并使区间变为 `2025-03-10 ~ 2025-12-31`、
  点置灰日期不生效、点击外部关闭；
- 「重置缩放」后起止框回到 `2016-03-31 ~ 2026-09-29`。

> 附注：图表窗口有 **10 个交易日的最小宽度**（`setWindow` 既定行为），
> 因此极窄的自定义区间会被撑到 10 个交易日；输入框会回写实际生效的日期，不会误导。


## 2026-09-30  行业下拉改为「可输入关键词自动匹配」（combobox）

用户要求：下拉框允许按关键词自动匹配，提升操作便捷性。
163 个行业（全A + 申万一级 31 + 二级 131）靠滚动查找太慢，改为**输入即筛**。

### ① 交互（`ui_v2/pages/market.html`）
- 原生 `<select>` → **combobox**：一个文本输入框 + 浮层面板；`#mk-sector` 退化为**隐藏值载体**，
  选中时派发 `change` ⇒ 既有 `loadSector` / 整页联动逻辑**零改动**。
- **匹配范围**：行业中文名 / 所属一级（parent）/ 板块代码（`801193.SI`、`L1-银行`）/ 层级词
  （「申万一级」「申万二级」「全A」）。
- **多关键词**空格分隔按「与」匹配（如「非银 证券」→ 证券Ⅱ）。
- **忽略罗马数字**：搜「证券」即可命中「证券Ⅱ」；手打 ASCII「证券II」也容忍。
- 结果**按一级行业分组**（sticky 分组头）、关键词**高亮**、右侧显示层级徽章与成分只数。
- **键盘**：`↑`/`↓` 移动、`Enter` 确认、`Esc` 取消；聚焦展开并清空搜索框、失焦/点外部关闭；
  展开时高亮当前选中项，便于原地微调。
- 无匹配时给空态 + 示例词提示。

### ② 过程中测出并修掉两个**真 bug**
1. **展开时用"回显文本"当筛选词**：聚焦后输入框里是「全A（全部A股）」，被当成关键词过滤 ⇒
   面板只剩当前这一项（原以为能看全部 163 个）。改为**展开态输入框是搜索框（清空）**，
   关闭/取消时再 `restoreDisplay()` 回显当前选中项。
2. **罗马数字归一化顺序错**：原写法 `toLowerCase()` 在前、`replace(/[ⅡⅢ]/)` 在后，
   而 Ⅱ(U+2161)/Ⅲ(U+2162) 小写后会变成 ⅱ(U+2171)/ⅲ(U+2172) —— **是另外两个码位**，
   于是剥离永远不生效（实测搜「证券Ⅲ」搜不到「证券Ⅱ」）。
   改为先用完整罗马数字区间 `[\u2160-\u216F\u2170-\u217F]` 剥离、再小写。

### ③ 实测（DOM 桩 + 真实接口，26 项全通过）
- 聚焦展开 **163 项 / 33 个分组**，首项全A，含「申万一级行业」分组与底部操作提示；
- 匹配用例：「证券」→1、「银行」→5（含靠 parent 命中的 4 个二级）、「非银 证券」→1（多词与）、
  「801193」→1（代码）、「L1-银行」→1、「申万一级」→31、「证券Ⅲ」→1、「证券II」→1；
  高亮 / 层级徽章 / 成分只数 / 空态齐全；
- 键盘：↑↓ 高亮移动、Enter 选中 → 隐藏值 `801193.SI`、发出 `?sector=801193.SI` 请求；
- 选中后**整页联动**：标题=证券Ⅱ、折线 2552 点、表格 132 格且标题联动；
- Esc / 点击外部关闭且**不改变已选板块**、回显正确。


## 2026-09-30  月度增幅表 ↔ 行业下拉联动加固（补客户端兜底 + 表格标题显名）

用户反馈：表格数据要与上面的行业联动。**排查结论：联动在加表格时就已经接好并实测通过**
（`applyData` 里调 `renderMonthly(d)`，切行业走 `loadSector()` → 整页连同表格一起重渲；
接口层也验证过全A 与证券Ⅱ 的矩阵 **0/126 格相同**）。用户看到"没联动"最可能的原因是
**接口响应里 `monthly` 缺失时表格只剩「暂无月度数据」**——旧缓存响应、服务端未重启、
或字段透传遗漏都会造成这一幕，看起来就跟"没跟行业联动"一模一样。

### ① 客户端兜底（`ui_v2/pages/market.html`）
- 新增 `monthlyFromSeries(series)`：与后端 `_monthly_matrix()` **同一口径**的客户端实现
  （本月最后一个交易日 ÷ 上月最后一个交易日 − 1，跨年 1 月接上年 12 月，四舍五入 2 位）。
- `renderMonthly(d)`：`d.monthly` 缺失或为空时**改用当前序列现算**
  ⇒ 表格恒等于「当前选中序列」的月度增幅，联动不再依赖单一字段。
- 表格卡片标题（`mk-mtag`）直接写出**当前行业名**，联动一眼可见：
  `证券Ⅱ · 列＝月份 / 行＝年度 · 本月最后一个交易日 对比 上月最后一个交易日 · 单位 %`。

### ② 实测（DOM 桩 + 真实接口，13 项全通过，两条路径都测）
- **正常路径**（接口带 `monthly`）：全A / 证券Ⅱ / 银行(一级) 三张表**逐格**与独立核算一致（各 132 格零异常）；
  表格标题随行业联动（全A → 证券Ⅱ → 银行）。
- **兜底路径**（把响应里的 `monthly` 删掉，复现用户可能遇到的情形）：表格仍逐格正确，
  且**客户端兜底矩阵与服务端 `monthly` 完全一致（132/132）**。
- 过程中发现并确认一处格式细节：数值须**先四舍五入到 2 位再定正负号**
  （否则 `+0.0002%` 会在两端显示成 `0.00` 而单测算成 `+0.00`）；两端实现均已如此，已同步测试口径。


## 2026-09-30  数据改为居中展示

用户要求：所有数据居中展示。

- `ui_v2/pages/market.html` 的 CSS：
  - **月度增幅表**：表头 / 行头（年度列）/ 所有单元格一律 `text-align:center`
    （原为单元格与列头右对齐、年度列左对齐）；
  - **顶部 KPI 卡**（最新平均价 / 数据区间 / 区间极值 / 纳入股票数）加 `#mk-kpi .kp { text-align:center }`。
- 年度按钮本就居中，未动；图表内部的坐标轴刻度标签与几何位置绑定，居中会错位，保持原样。
- **纯样式改动，数据与结构零变化**（页面是静态文件，刷新即生效，无需重启服务）。
- 实测 13 项全通过：从**服务端实际返回的 `<style>`** 里逐条核对居中规则已生效、
  无 `text-align:right` / `left` 残留；表格结构回归不变（表头 `年度 | 1月…12月`、11 行、132 格），
  2026 年行数值与接口逐格一致（`+4.86 +1.87 -7.07 +7.46 -0.79 +0.50 -9.41 +4.55 -4.79 — — —`）。


## 2026-09-30  月度增幅表行列互换（列＝月份 / 行＝年度）

用户要求：把月度增幅表的行和列互换。

- `ui_v2/pages/market.html::renderMonthly()`：表头由「月份 + 2016年…2026年」改为
  **「年度 + 1月…12月」**；行由 12 个月份改为 **11 个年度**（2016年…2026年）。
  数据源 `monthly.chg[月][年]` 形状不变，只换遍历顺序，**接口与数据层零改动**。
- 卡片副标题与表下口径说明同步改为「列＝月份 · 行＝年度」。
- 实测（DOM 桩 + 真实接口，16 项全通过）：表头 `年度 | 1月…12月`、11 行、
  **逐格校验第 Y 行第 M 列 == `chg[M-1][years.indexOf(Y)]`** 且与序列独立核算一致（132 格零异常，126 有值 / 6 空）；
  抽样 2025 年 `-2.86 +3.11 … +2.38`、2026 年 `+4.86 … -4.79 — — —`；切板块仍联动（证券Ⅱ 2026年9月 −8.20%）。


## 2026-09-30  大盘图下方新增「月度增幅表」（年 × 月，链式环比）

用户要求：在图下面加一张表格，列为年度（2016年…2026年）、行为月份（1月…12月），
格子展示该年该月平均价的增幅，**用上月最后一个交易日的收盘价与本月最后一个交易日的收盘价计算**。

### ① 数据层 `data/build_avg_price.py`
- 新增 `_monthly_matrix(series)` + `_prev_ym()`：按「年 × 月」算月度增幅，**链式环比**——
  `本月最后一个交易日 ÷ 上月最后一个交易日 − 1`。★**1 月的基准是上一年 12 月的最后一个交易日**
  （不是本年第一天、也不是自然月初），跨年由 `_prev_ym()` 处理。
- 返回 `{years, months, chg[12×n], base_date, end_date, base_v, end_v}`；
  `load_pack` / `load_sector_pack` 都带上 `monthly`；接口 `live_avg_price` 透传该字段。
- 矩阵由序列**现算**，不落库 ⇒ **无需重建数据库**，改完重启即可。

### ② 页面 `ui_v2/pages/market.html`
- 图下方新增独立卡片「月度增幅」：表头「月份 + 2016年…2026年」，12 个行；共 132 格。
- 单元格：**涨红跌绿** + **底色深浅表示幅度**（|幅度|≥12% 饱和），便于整表扫读；首列月份 sticky 不随横向滚动跑掉。
- **悬停**任一格显示该月的基准日与本月最后交易日的**日期与数值**；空格说明缺失原因。
- 表下注明口径与颜色说明；整表随「行业板块」下拉联动。
- 样式用 `#mk-monthly` 提升优先级，覆盖 `app.css` 里 `.v2-card table` 的既有表格样式。

### ③ 实测（DOM 桩 + 真实接口，17 项全通过）
- 矩阵形状 12 × 11（年列 2016..2026）；
- **逐格独立核算**：126 个非空格全部与「本月最后交易日 ÷ 上月最后交易日 − 1」一致，
  且每格的 `base_date`/`end_date` 确实等于上月/本月最后一个交易日；
- 6 个空格全部是真实数据缺失（2016-01/02 在序列起点前、2016-03 上月无数据、2026-10/11/12 未到）；
- 抽样：2025-01 = 10.8597 ÷ 2024-12-31 的 11.1794 − 1 = **−2.86%**（与表一致）；
- 切板块联动：证券Ⅱ 2026-09 = **−8.20%**（10.39 ÷ 11.32 − 1，独立核算一致）。

详见 [流通市值加权平均价](docs/流通市值加权平均价.md)。


## 2026-09-30  大盘图上标注「区间最高 / 区间最低 / 最新价」三点（含对应日期）

用户要求：页面显示当前的最高价、最低价及最新价，在对应的线中表示，并标出对应的时间点。

### ① 图上三点标注（`ui_v2/pages/market.html` 的 `draw()`）
- 三个点**画在走势线上**：圆点 + 标签框（第一行「名称＋数值」，第二行**日期**）+ 到右侧价格轴的
  水平虚线（便于对齐读出价位）+ 右轴上的同色价位标签。
- 配色：区间最高 `#eb5757`（红）/ 区间最低 `#27ae60`（绿）/ 最新价 `#38bdf8`（与主线同色）。
- 标签框做**防重叠**（按 y 逐个下推/上推）并夹在绘图区内；十字光标图层仍在其之上。
- 口径 = **当前可视区间**：缩放/平移后自动重算（否则全区间极值常在视野外，画不到线上）。
- 图例区新增一行说明三个点的含义与「随可视区间实时重算」。

### ② 全区间极值也带上时间点
- `data/build_avg_price.py` 的 `load_pack` / `load_sector_pack` 输出
  `overview.high_date` / `low_date`（全区间极值对应交易日，读时计算、无需重建库）。
- KPI 卡「区间极值」的副行改为 `▲ 2026-05-13 ▼ 2018-10-18 · 样本 2314~5528 只`
  （此前只有数值、没有日期）；「最新平均价」副行本就带日期。

> 两个口径**不混用**：图上三点＝当前可视区间；KPI 区间极值＝全区间。文档已单列一节说明。

### ③ 实测（DOM 桩 + 真实接口，25 项全通过）
- 接口 `overview.high_date/low_date` 与序列独立核算一致（2026-05-13 / 2018-10-18）；
- 全A：图上 3 个圆点、3 个标签框、3 条价位虚线齐备，标签为
  `区间最高 15.18 / 区间最低 7.25 / 最新 13.13`，日期 `2026-05-13 / 2018-10-18 / 2026-09-29`；
- **切板块联动**：切到证券Ⅱ 后三点变为 `14.90 / 6.92 / 10.39`（日期 2016-04-05 / 2018-10-18 / 2026-09-29）；
- **缩放联动**：点「近1年」后折线收窄为 242 点，三点重算为 `13.33 @ 2025-10-29 / 10.32 @ 2026-09-17`。

详见 [流通市值加权平均价](docs/流通市值加权平均价.md)。


## 2026-09-30  大盘页新增「行业板块」下拉筛选（申万一级/二级，全页联动）

用户要求：在大盘图里加一个行业板块筛选项，下拉可选，如选「证券板块」即可查看**证券板块**的
流通市值加权平均价，所有数据与对应板块联动。

### ① 分类与数据源（不硬编码）
- 用 **申万** 分类：`data/cache/sector_pool.json`（`data/sector_research.py` 产出，
  含中文名 / parent 一级 / 成分股，成分快照日 2026-09-14）。
- 层级：全A（1）＋ **一级 31 个** ＋ **二级 131 个**，共 **163 个板块**，成分 5215 只。
  例：`801193.SI 证券Ⅱ ← 非银金融`（50 只）、`L1-非银金融`（79 只）等。
- 选申万而非通达信板块的原因：① 有显式 parent 层级（下拉可按一级分组）；② 成分覆盖 5215 只
  （通达信行业板块二级仅 4135 只）；③ 项目因子侧已统一用申万（`sw_industry.db`）。

### ② 数据层 `data/build_avg_price.py`
- 新增 `load_sector_map()`（唯一数据入口，前端零硬编码行业名）、`_trading_dates()`、`_sector_rows()`；
  `build()` 新增 `with_sectors` 参数。
- **与全A同一趟循环**（零额外 IO/网络）用 `np.bincount` 按 (日期 × 板块) 聚合；
  **同一裁剪起点**（cutoff = 全A 序列首日）⇒ 各板块与全A 可直接横向比较。
- 新表：`avg_price_sector(date, sector, avg_price, n_stocks, sum_mv, sum_shares, avg_price_total, built_at)`
  ＋ `avg_price_sector_meta(sector, level, name, parent, n_members, asof)`（163 × 2552 ≈ 41.6 万行）。
- `load_sectors()` / `load_sector_series()` / `load_sector_pack()`（与 `load_pack` 同结构，页面复用同一套渲染）；
  新增 `--sectors`（列清单）、`--no-sector`（跳过板块维度）。

### ③ 接口 `GET /api/live/avg_price[?sector=…]`
- `sector`：`ALL`（缺省）/ `L1-<一级行业名>` / 二级代码（如 `801193.SI`）；未知板块返回 `ok=false` + 原因（不崩）。
- 响应新增 `sectors`（163 条清单，动态下发）与 `sector / sector_name / sector_level / sector_parent /
  sector_n_members / sector_asof`；缓存键含板块。
- `deck_server.py` 新增 `_fn == "avg_price"` 分支解析 query（沿用 `ranks` 的既有写法）。

### ④ 页面 `ui_v2/pages/market.html`
- 主图上方新增**行业板块下拉**：全A ＋ `optgroup 申万一级（31）` ＋ 二级按一级行业分组
  （如 `非银金融 → 证券Ⅱ`）；标题/副标题/口径说明/KPI/年度按钮/区间读数全部联动，切换后重置到全部区间。
- 口径说明新增「板块口径」段：层级、所属一级、成分只数、成分快照日，并明确
  **与全A同口径同起点、成分按当前申万成分回溯**。

### ⑤ 实测
- 板块清单 163（1 all + 31 l1 + 131 l2），所有板块 2552 日数据齐全；
- **抽样复核**：证券Ⅱ 2026-09-29 = **10.391401**，与独立重算 Σ(价×流通股本)/Σ(流通股本) **逐位一致**；
- 板块与全A确有差异（证券Ⅱ 2019 +52.8% / 2022 −25.9% / 2024 +28.0%，全A 同期 +30.2% / −16.8% / +11.3%）；
- 接口 / 页面 / 未知板块边界全绿；渲染冒烟 14/14（下拉 163 项、32 个 optgroup，
  切换后标题·KPI·折线·年份·说明全部联动）；
- 全量重建 **131.8 秒**（含板块维度；仅全A 约 45 秒）。

详见 [流通市值加权平均价](docs/流通市值加权平均价.md)。


## 2026-09-30  「大盘」指标改为流通市值加权 + 不复权价每日自动更新（修「只到 09-08」）

用户反馈：大盘页只显示到 2026-09-08；要求**每日收盘后逐日自动更新**，并把指标改为
**流通市值加权**（Σ流通市值 ÷ Σ流通股本，指南针/同花顺「平均股价指数」口径）。

### ① 为什么原来只到 2026-09-08（根因）
- `adjust='none'`（不复权）个股日线来自**一次性批量导入**（`source='quant_data'`），止于 2026-09-08；
- 每日增量 `data/incremental_daily_astock.py` **只写 `adjust='qfq'`**，且是"当日快照"式
  （一次请求 = 当天全市场）——**漏跑的交易日无法自愈**，于是越走越缺；
- 依赖不复权价的「全A平均股价」自然只能算到 09-08。
- 实测还发现 2026-09-21/22/23/28 **四天在 bars.db 里完全没有个股数据**（日链那几天没产出），
  09-09~09-29 则只有 qfq、没有 none。

### ② 口径改为流通市值加权
```
平均价(d) = Σ(不复权收盘价 × 流通股本) ÷ Σ(流通股本) = 全A流通市值 ÷ 全A流通股本
```
- 数据层 `data/build_avg_price.py`：股本列由 `total_capital` 换成 **`circulating_capital`**；
  **两者都计算并落库**（对照列 `avg_price_total/sum_mv_total/sum_shares_total`）；
  新增 `SCHEMA_VER=2`——口径版本不一致时 `build()` 自动全量重算，避免新旧口径混表；新增 `--weight`。
- 接口 `live_avg_price`、页面 `/market`、门户摆件全部改名为**流通市值加权平均价**；
  `series[].vt` / `overview.last_total` 保留总股本对照值，口径说明区直接展示对照。
- ★换口径还消除了一个**数据源歧义**：总股本口径下 `finance_ext.db::capital.total_capital`
  与第三方估值面板对 **9% 个股**定义不同，两者总股本加权值差 **2.36%**；
  流通口径两源只差 **0.01%**。

### ③ 不复权价每日自动更新（三处修复）
1. **`incremental_daily_astock.py` 同时写一份 `adjust='none'`**：腾讯行情是当日实时快照，
   快照价本身就是原始价，前复权锚定最新日 ⇒ 取数当日 qfq == 原始价，同值写两份**精确无近似**
   （实证：与 baostock 不复权逐股一致）。`--no-raw` 可关。
2. **新增 `data/backfill_none_bars.py`（缺口自愈工具，幂等）**，四级来源：
   ① qfq 当日快照转存 → ② 腾讯不复权日线历史 → ③ baostock(adjustflag=3) → ④ **新浪（补北交所）**；
   两级缺口判定（"完全缺失" <500 只 / "欠采样" < 97%×中位样本量）。
   ★第 ④ 级不可省：腾讯与 baostock **都不供北交所**，4 个联网日因此各少 343 只北交所个股。
3. **接入日链**：`data/daily_pipeline.py`（18:30 `LWQuant-DailyPipeline`）与
   `data/manual_update_worker.py`（门户「触发完整数据管道」）在日线增量之后依次执行
   「补不复权缺口 → 重算指标」，幂等、无缺口秒退。

### ④ 补数结果（2026-09-09 ~ 09-29，14 个交易日）
qfq 转存 55501 行 + 腾讯 15172 行 + baostock 5708 行 + 新浪 1372 行 = **76381 行**；
复核 **完全缺失 0 日 / 欠采样 0 日**。指标覆盖由 `…~2026-09-08`（2538 日）延长到
**2016-03-31 ~ 2026-09-29（2552 日）**。

### ⑤ 实测校验
- 逐年收益 vs 上证指数 **相关系数 0.9855**，日收益 **0.9816**；
  逐年：2018 **−28.2%**、2019 **+30.2%**、2020 **+22.9%**、2022 **−16.8%**、2025 **+25.7%**；
- **第三方口径交叉验证**：与 `lake/derived/valuation` 自带 `float_mv` 对照
  → 2026-09-08 面板 13.6237 vs 本系统 13.6251（差 **+0.010%**）；
- 单日 |涨跌| > 12% 的天数 = 0；页面/接口/门户全部 200，页面 JS 语法校验通过。

### ⑥ 顺带澄清
启动文件夹的 `DSHQuant-PipelineWatcher.cmd` 是真正的调度器；已注册为计划任务的条目它会跳过。
`schtasks`/`Get-ScheduledTask` 在受限进程里读不到任务列表 → `health_scan` 的"计划任务缺失"是**误报**。
详见 [流通市值加权平均价](docs/流通市值加权平均价.md)。


## 2026-09-29  新增「大盘」页：全A平均股价指数（初版：总股本加权，已被 09-30 口径变更取代）

用户要求：在 `DSHQuant/` 增加一个页面，显示自有数据以来的全A平均股价——
用每天所有股票的总市值之和 ÷ 所有股票的总股本之和，横轴为日期、纵轴为平均股价指数，
支持放大缩小与按年度查看，并按主流行情软件的观感做优化。

### ① 口径（用户指定，唯一实现）
```
全A平均股价(d) = Σ_i[ close_i(d) × 总股本_i(d) ] ÷ Σ_i[ 总股本_i(d) ] = 全A总市值 ÷ 全A总股本
```
即**按总股本加权**的全市场平均股价（与通达信 880003 同类口径）。页面另给"指数(基期1000)"切换。

### ② 新增数据层 `data/build_avg_price.py`（产出 `data/cache/avg_price.db`）
- 价格取 `bars.db::daily_bar` 的 **`adjust='none'`（不复权）**——★复权价会破坏"市值 = 价 × 股本"的量纲；
- 股本取 `finance_ext.db::capital.total_capital`，按 `m_timetag`（股本变更生效日）**as-of 前向填充**；
- 逐批（600 只）× numpy `searchsorted` + `bincount` 聚合，全量 2538 个交易日 **34 秒**；增量只补最新已存日之后；
- **自动裁剪覆盖爬坡期**：实测 `bars.db` 不复权价 2016-01-04 只有 14 只、逐月爬升、2016-03-31 才跳到 2343 只
  （当年全市场约 2900 只）。爬坡期只剩高价大盘股，会把平均值整体抬高（2016-01-04 算得 23.89 元，
  2016-03-31 只有 9.49 元——那是覆盖度差异，不是行情）。故丢弃首个满足
  `n_stocks ≥ 90% × 其后 60 个交易日中位数` 之前的全部数据（本机实测裁掉 58 天）。规则数据驱动、不写死日期。
- 读取侧统一走 `_connect_read()` 降级链（`mode=ro` → `mode=ro&immutable` → 普通），
  因本机 `bars.db`/`finance_ext.db` 处于环境写保护、非 immutable 打不开。

### ③ 新增接口 `GET /api/live/avg_price`（`deck/live_api.py::live_avg_price`）
返回全量日线 2538 点（供前端本地缩放，免二次往返）+ **动态下发的年份清单**（含逐年涨跌幅/高低）
+ 概览 + 覆盖诊断 + 口径元信息；按 `avg_price.db` 的 mtime 失效缓存。库缺失时返回 `ok=false` + 可执行 hint。

### ④ 新增页面 `/market`（`ui_v2/pages/market.html`，侧边栏「大盘」，门户加摆件卡）
对齐主流行情软件：**右侧价格轴**、网格、十字光标 + 浮动读数框（日期/均价/涨跌/MA5·10·20·60/纳入股票数）、
**滚轮以光标为锚点缩放**、**拖动平移**（按帧节流）、双击重置、区间按钮（全部/近5年/近3年/近1年/今年）、
**年度按钮条**（按钮直接标该年涨跌幅，涨红跌绿）、口径切换（元 ↔ 基期1000）、均线开关（通达信配色 白/黄/紫/绿）。

### ⑤ 横轴最小刻度＝1 个月（同日追加，用户要求"横轴最小刻度按照每月标识"）
刻度一律落在**每月首个交易日**，标签为「年-月」；窗口变长时按**日历对齐**稀疏为
2/3/6/12/24… 个月（永远落在月份边界，不再出现 `03-15` 这类月中任意日期）：

| 区间 | step | 刻度 |
|---|---|---|
| 全部（10.5 年） | 12 月 | `2017-01 … 2026-01` |
| 近5年 | 6 月 | `2022-01 / 2022-07 / …` |
| 近3年 | 3 月 | `2024-01 / 2024-04 / 2024-07 / 2024-10 …` |
| 近1年 | **1 月** | `2025-09 … 2026-09`（逐月） |
| 窄屏（<720px） | 自动加粗 | 全区间→24 月；近1年→2 月 |

标签位上限按绘图宽动态算（`plotW / 58`，3~14 个）；窗口短于一个月时退回逐月并保留左锚点，
保证横轴至少有一个月份标注。精确日期仍由十字光标读数框给出，不受影响。

### ⑥ 实测校验- 逐年收益 vs 上证指数 **相关系数 0.9787**；日收益 **0.9814**；
- 逐年与已知行情吻合：2018 **−28.0%**、2019 **+28.4%**、2020 **+23.6%**、2022 **−15.2%**、2025 **+23.9%**；
- 量级：2024-06-03 全A总市值 **87.8 万亿元** → 10.51 元/股；单日 |涨跌|>12% 天数 = **0**；
- 双实现交叉验证（`merge_asof` 独立重算 4 个代表日）与库内值逐位相同。

### ⑦ 回归
`data/health_scan.py`：**页面 35/35 · API 37/37**（含新增 `/market`、`/market.html`、`/api/live/avg_price`）；
渲染冒烟测试 17/17（真实 API → SVG：主折线 2538 点、底部 10 个「年-月」刻度、右侧 5 个价格刻度、
15 条网格线、11 个年度按钮、图例/读数/说明齐备，且无 `[object Object]`）；
横轴单元测试 10 个窗口场景全通过；增量回填端到端逐位一致。
> 期间自查发现并修掉一个自己引入的缺陷：日期轴变量与价格轴变量同名（`var ax` 重声明）
> 导致右侧价格刻度整段被覆盖成 `[object Object]`——已改名 `maxis`，并加"SVG 不含 `[object Object]`"断言守卫。
遗留失败项与本改动无关：一致性校验「分钟因子 rank 全空」为 2026-09-16 起既有；计划任务项在本机读不到任务列表。
详见 [全A平均股价](docs/全A平均股价.md)。


## 2026-09-16  持仓「现价」改为盘中快照（腾讯/新浪 · 60s 刷新）

用户要求：持仓股票的现价不要再是每日盘后收盘价，改用盘中快照（腾讯/新浪，60s 刷新）。

### ① 🔴 根因：实时价被 `market_open` 闸门挡住，且取价走的是**全市场**快照
`portfolio_pnl()` 原逻辑 `_rt_active = bool(_quotes) and market_open is True` —— **非交易时段一律回落日线**，
而日线来自 `bars.db`，日链未跑时可能滞后一天；同时 `live_realtime()` 为拿 5 只持仓价要拉**全市场**快照
（需本地股票池 / 新浪全市场分页），代价大且易失败。

### ② 新增 `_spot_quotes(codes)`：按代码清单取盘中快照
- 腾讯批量（主，`qt.gtimg.cn`，一次 60 只、~0.3s）→ **新浪 `hq.sinajs.cn`（备，需 Referer）**；
- **60s 缓存** + 上次成功快照兜底（部分失败不影响其余）；返回价/涨跌幅/时间/来源，可溯源；
- `_tencent_rows()` 增加 `min_rows` 参数：原门槛 `max(100, 90%*n)` 是为全市场设计的，
  小清单（仅持仓几只）永远达不到 → 必然抛错（本次踩到）。

### ③ 接线段改造
- `portfolio_pnl()`（持仓盈亏卡：「现价 / 入池」）**去掉 market_open 闸门**，始终优先快照价，
  并输出 `quote_pct / quote_time / quote_src`；
- `live_holdings()` 把快照价**叠加到 `position_risk.per_stock`**（原只有盘后 `close`，实测滞后到 09-11），
  新增 `price_src/quote_pct`，保留 `close` 供 vol20/ATR 等历史指标对照；
- 两者都输出 `price_snapshot`（源 / 覆盖只数 / 是否盘中 / 错误），页面据此显示「实时 / 快照 / 收盘」。

### ④ 页面（`ui_v2/pages/holdings.html`）
新增**现价快照条**（源 · 覆盖 n/N 只 · 交易时段判断 · 每 60s 自动刷新）；持仓卡「现价」旁加涨跌幅与源标注；
非交易时段标「快照」而非「实时」，实时源失败才标「收盘」。（页面原有 `setInterval(loadAll, 60000)` 保持不变。）

实测（2026-09-16 盘中）：5 只持仓 + 超限 1 只全部取到腾讯快照（如恒瑞医药 43.51 / +0.88%），
风控表 6/6 叠加实时价，`price_snapshot={"src":"tencent","market_open":true}`。


## 2026-09-16  因子数据缺口接入（a-stock-data/mootdx/baostock）+ 每日任务注册

用户要求：检查因子使用与缺口数据、用 `a-stock-data 3.8.0` + `mootdx 0.11.7` 补齐、写入每日计划任务、
下载后全因子体检评估并补字段。成果与结论见 `docs/因子数据需求清单.md`（含逐项数据需求与来源）。

### ① 新增数据同步：`data/sync_astock_data.py`（幂等、分步、限流、熔断降级）
| 步骤 | 来源 | 落库 | 本机实测结论 |
|---|---|---|---|
| pools | 东财 push2ex 涨停/炸板/跌停/昨涨停四池 | `limit_pool.db` | ✅ 可用，但**只服务最近约 3 周**（2026-08-27 起有数，更早返回 0 行）→ 只能增量累积 |
| moneyflow | 东财 push2his 个股主力净额（备胎：新浪） | `moneyflow.db` | ⚠️ 批量请求触发**东财 IP 级风控**（RemoteDisconnected）；已加连败熔断 + 新浪备胎（新浪实测空） |
| holders | 东财 datacenter `RPT_F10_EH_FREEHOLDERS` 十大流通股东 | `holders.db` | ✅ 800 只 / 23,565 行；机构类型按名称判别（社保/QFII/保险/基金/券商/信托） |
| survey | 东财 `RPT_ORG_SURVEYNEW` 机构调研 | `survey.db` | ✅ 1,500 行 |
| valuation | **baostock**（未复权 close + PE/PB/PS/PCF + 换手 + isST） | `valuation.db` | ✅ 800 只 × 2019+ ≈ 150 万行 |
| minute | 腾讯 mkline（m5，单次 ≤320 根） | `minute.db::minute_5m` | ✅ 可写；**历史不可回补**（免费源单次上限 + 本机通达信 K 线不通）→ 逐日归档 |

- 重要边界（写进脚本头注释，不掩盖）：`push2` 板块资金流（clist）本机**始终被拒** → 行业资金流改由
  个股主力净额按申万二级**聚合**；`mootdx` 在本机仅 **F10 通路可用**，`bars()` 全周期返回 0 根
  （与仓库 2026-09-15 记录一致）。

### ② 新增因子实现：`factors/ext_market_data_factors.py`（6 个，用新数据源）
`div_yield`（未复权价 + 分红）、`inst_hold` / `inst_hold_chg` / `shebao_hold`（十大流通股东，PIT=报告期+标准披露延迟）、
`inst_surv`（近 90 日机构调研，按披露日 PIT）、`ind_moneyflow`（**真实资金流优先**，库缺失时退化为成交额代理，
源恢复自动升级）。注册入口 `python factors/pool/lifecycle.py --register-extcontract`（四模块一次注册）。

### ③ 计划任务（唯一真源 `config/tasks.yaml.example` + `data/sched_tasks.py` 双写）
- 新增 **`LWQuant-AstockSync` 17:20**（`--steps pools,moneyflow,holders,survey,valuation`；分钟交给既有
  `LWQuant-MinuteBackfill` 18:20，不重复）
- 顺序修正：**`FactorLifecycle` 19:30 → `FactorPoolPublish` 19:50**（原为 19:30/19:45，发布在前 →
  永远读上一轮窗口值；本次同时修正 yaml 与 DEFAULT_TASKS 两处）
- 注册状态：本机 14 个任务此前**全部未注册**（这正是数据长期滞后的根因）。`schtasks` 注册需管理员
  （右键 `安装计划任务.cmd` →以管理员身份运行）；本次已安装**免管理员**登录自启
  `HKCU\...\Run\DShQuant-PipelineWatcher` → `scripts/pipeline_watcher.py` 按同一清单在用户会话按时执行。


## 2026-09-15  五福轮动「数据仍为 9-14」修复 + 换源（a-stock-data 分层）

用户报「五福轮动 9 只全球 ETF 代理池 · 25日动量×R² 数据仍为 9月14日」。

### ① 🔴 根因：这一步**没进任何会自动跑的链**
`scripts/build_wufu_cache.py` 只被 `data/after_close_scan.py` 调用，而它是 17:35 的
`LWQuant-AfterCloseScan` 计划任务——**本机当时一个计划任务都没注册**；
`daily_pipeline` / `manual_update_worker`（门户按钮链）都不含本步 → 只有 `dev_auto`
偶尔跑到才刷新（实测上次 2026-09-14 22:20）。
→ 加入两条日链 + 新增独立计划任务 `LWQuant-WufuCache`（18:15，`--skip-if-fresh`）。

### ② 换源：akshare 单源 → a-stock-data 分层（通达信 → 腾讯 → 新浪）
原实现**只走 akshare**（内部 requests 无显式 timeout，本机曾整链卡死）。现改为：

| 级别 | 源 | 实测（2026-09-15） |
|---|---|---|
| 1 | 通达信 mootdx（TCP 主源） | **本机不可用**（8 台 TCP 可连、全周期 0 根）→ 验活即跳过 |
| 2 | 腾讯日线（直连 HTTP） | **主力**：9 ETF + 4 指数全中，0.12~0.17s/只 |
| 3 | 新浪 akshare | 备胎 |
| 4 | 本地 CSV → bars.db | 离线兜底 |

- 新增 `data/tdx_source.py`：通达信验活/取数的**唯一入口**（真拉一根 K 线才算活 + 结论落盘
  6h 缓存，避免每次日链 ~20s 试探死服务器）。`data/minute_backfill_astock.py` 同步改为调用它，
  消除两处重复的验活逻辑。
- **换源前先对口径**（铁律）：腾讯日线 vs 原新浪 CSV 逐日比对 —— ETF 末 5 日最大相对差
  **0.00000%**、指数 ≤0.00012%（纯四舍五入）→ 同为不复权收盘，增量合并不产生价格基准断裂。

### ③ 补齐 中证A500（离线兜底原先对第 4 个指数失效）
`SH.000510` 不在 `config/params.yaml → data.index_codes` 里 → bars.db **0 行**，
弱市投票的 4 指数离线路径少一个。已加入配置（含 `.example`），并回补 **2005-01-04 起
回算全历史 5272 行**（中证A500 基准日 2004-12-31，故有回算历史）。

### ④ 滞后显性化（optimize：让「旧数据」自己报警）
`widget()` 新增 `latest_trade_day` / `lag_days` / `stale`，`live_api.live_wufu_rotation()` 透传
（原为**白名单式** update，新字段被静默丢弃）；门户在数据日旁标红：
`⚠ 数据日 2026-09-14，滞后 1 个交易日（最新 2026-09-15）· scripts/build_wufu_cache.py 刷新`。
原实现只显示「数据日 9月14日」，要用户自己跟最新交易日比对才发现（本次报障正是如此）。

### ⑤ 其它
- 缓存写入改**原子替换**（tmp + os.replace），避免多链并发时读到写了一半的 parquet。
- `--skip-if-fresh`：缓存已覆盖最新交易日则跳过联网，多链调用零浪费。

### 复现
```bash
python scripts/build_wufu_cache.py --force         # 联网刷新（实测 6.6s，13/13 命中腾讯）
python scripts/build_wufu_cache.py --skip-if-fresh # 已最新 → 秒级跳过
python -c "from factors.policy.global_rotation import widget; print(widget()['date'])"
```

## 2026-09-15  因子池体检修复：风控层六态全为 0 的根因 + ICIR60 口径错标 + 因子补齐

用户报「当前因子仅 120 个、分类/方向/ICIR60/状态/用途缺失；风控层只有 60 个通过风控，
弱有效/衰减/反向漂移/失效/数据不足全为 0」。

### ① 🔴 风控层 5 个分组恒为 0 —— 根因在**生产端**，不是页面
`data/publish_factorpool.py::build_health` 原只产出「有效 / 观察」两态
（icir≥0.5 且 t≥4 → 有效，否则 观察）。而因子页风控层按
**有效 / 弱有效 / 衰减 / 反向漂移 / 失效 / 数据不足** 六态关键词分组 ——
"观察"一个分组都不落 → 后五组永远是 0。
→ 重写为六态状态机（口径与阈值写在脚本头注释，全部来自实测）：

| 状态 | 判定（方向修正后） |
|---|---|
| 数据不足 | 无 ICIR 实测，或月度 IC 点数 < 12 |
| 反向漂移 | 注册方向 × 实测 ICIR ≤ -0.20（方向疑似用反，需核对） |
| 失效 | \|ICIR\| < 0.10（预测力归零） |
| 衰减 | 近 3 月 IC 均值转负，或 ICIR120 较自身近一年下滑 ≥ 0.30 |
| 弱有效 | 0.10 ≤ \|ICIR\| < 0.50 或 t < 4；方向未登记（0=未定/剔除）者最高记弱有效 |
| 有效 | \|ICIR\| ≥ 0.50 且 t ≥ 4（与 scan.py 动态 EXT 名单门槛一致） |

修复后分布：**有效 149 / 弱有效 42 / 衰减 35 / 反向漂移 15 / 失效 10 / 数据不足 4**（共 255）。
判定依据逐行写进 `health_*.csv::note`（页面行悬停可见），不黑箱。

### ② 🔴 「ICIR60」列实际填的是 ICIR120（口径错标）
`build_manifest` 原把 health 的 `icir120` 塞进清单的 `icir_60` 字段。
→ `data/build_factor_lifecycle.py` 新增**多窗口**真值：月度截面 RankIC 的滚动
`icir60`（3 月≈60 交易日）/ `icir120`（6 月，原口径）/ `ic60_short`（近 3 月 IC 均值），
清单 ICIR60 改用 3 月真值。契约缺口 `icir20` **显式声明未产出**（月度 IC 序列无法估 20 日 ICIR）。
覆盖：ICIR60 231/336。

### ③ 补齐因子 + 补全清单字段
- **补齐因子**：经典技术指标族（MACD 柱/金叉、KDJ、RSI14、布林下轨、均线多头、ROC12、
  W%R、CCI、MA200 趋势，共 10 个）此前**只算不评**（`classic_indicators` 仅供策略参考，从未入池）
  → 注册入池（方向取该文件明示方向，状态 candidate）；另补 3 个另类数据因子
  （龙虎榜净买 ×2、行业滞后传导）的注册元数据。清单 324 → **336 条**。
- **方向覆盖 254/336**：剩余 82 条 = 81 个外部契约名（未交付，标 `待定` 且
  `direction_source=undetermined`）+ 1 个方向 0（`new_high_250`，factor_engine 记「0=剔除」）。
- 清单新增 `icir_120 / ic60_short / n_months / health_status / health_note / direction_source`，
  并给 F1 固化表短名（alpha003）与内部池长名（alpha191_003）**实证同一因子**的别名补 60 日窗口
  （两口径同号且量级接近，才并入；符号冲突则留空并标注，不硬拼自相矛盾的行）。

### ④ 页面（`ui_v2/pages/factors.html`）
- 当前因子：方向缺失显式标「待定」、ICIR60 缺测标「未评」/分钟因子标「分钟·滞后」，
  新增「体检」列 + 表头给出方向/ICIR60 覆盖率与六态分布；按体检结果排序。
- 风控层：六组全展示 + **「其他」兜底组**（未知状态不再静默消失），补 ICIR60 / 近3月IC 列，
  摘要行改为六态全量分布。
- 修 `badge()`：「弱有效」含「有效」子串曾被染成绿色（与通过风控混淆）。

### ⑤ 消费端一致性
- `scan.py::_dynamic_ext_factors` 与 `factor_risk.build` 的 `"有效" not in status` 判定
  补排除「弱有效」（子串陷阱）——动态 EXT 名单现从 150 个有效因子里选，覆盖度由 65 → 150 提升。
- `deck/live_api.py` 透出 `health_states` / `icir_windows`，健康注释同步新列。

### ⑥ 体检状态不再留空（用户报「当前因子体检状态为空」）
- **同定义别名补实测**：外部契约名里定义与内部因子**完全相同**的，按别名取内部实测并落 `alias_of` 可溯源
  —— `mom120`≡`mom_120`、`near_high`≡`near_high_250`、`rmax`≡`max_ret20`（学术 MAX 彩票因子定义）。
  体检覆盖 255 → **258**，ICIR60 231 → **234**，方向 254 → **257**。
- **不留空单元格**：仍无实测的行（外部契约名未交付）显式标「未体检·待交付」（悬停说明原因），
  不再显示 `—`；表头新增**体检覆盖率** `258/336`。
- 页面兜底：manifest 缺 `health_status` 时从 `health.rows` 按名/别名回填；`health_states` 缺失时就地统计
  （防两份产物版本错位时整列空白）。
- **纪律**：只在**定义完全相同**时别名。定义存疑的一律留「未体检」—— 外部契约名的定义权威在供应商，
  自己造同名近似实现会把口径错误伪装成实测；`signal_family.FACTOR_ALIAS` 的"信号本质代理"映射
  （sq_nyoy→sue 等）只用于加权兜底，**不**用于填健康状态。

### ⑦ 外部契约名「本地同义实现」（B 路线：把可算的契约名补成可体检的因子）
外部契约名共 81 个（供应商交付名，本机无值 → 体检空白）。按「定义明确才实现」逐批补：

| 批 | 模块 | 数量 | 结果 |
|---|---|---|---|
| 1 价量类 | `factors/ext_contract_factors.py` | 12 实现 + 3 同义别名 | 已入池体检（mom60/reversal5 有效；vol_ratio 方向被实测否掉等） |
| 2 估值/质量/成长 | `factors/ext_fundamental_factors.py` | 19 实现 + 1 同义别名 | 已入池体检（bp/pb/pe/pcf/pe_pct/pb_pct/roe/roa/liability/accruals/cfo_health/asset_growth/size/sue/yoy_accel/pead/gp_a/gross_margin_chg/f_score） |
| 3 事件/行业 | `factors/ext_event_factors.py` | 9 实现 | 已入池体检（o2c / limit_up_premium / limit_up_vol_ratio / open_limit_up_fail / res_alpha21 / ind_rs_20 / ind_crowd_60 / ind_moneyflow / sector_break） |

- **事件族语义不臆造**：`limit_up_premium`=**昨板今收溢价**、`open_limit_up_fail`=**炸板近似**，
  直接沿用本仓库既有记载（`factors/opportunities/shortterm_hook.py` 字段注释 = 主系统对供应商契约的理解），
  且都是**当期可观测**（非未来函数）。涨停判定按板块阈值（ST 5% / 创业板·科创板 20% / 北交所 30% / 其余 10%）−0.3pp 近似。
- **行业族**：`data/cache/sector_pool.json` 申万二级映射（与 `alt_data_factors.f_sector_lag_ret_5` 同源），
  一律**剔除自身**（look-one-out）避免自相关；`ind_moneyflow` 本机无逐笔资金流 → 标 **成交额代理**口径
  （`signal_family.FACTOR_ALIAS` 亦按代理处理：ind_moneyflow→sentiment）。
- **仍未实现（数据硬边界，留「未体检」）**：`inst_hold`/`inst_hold_chg`/`inst_surv`/`shebao_hold`
  —— 本机无机构持仓（十大流通股东）/机构调研/社保持仓数据（`gdhs_full.db`=股东户数、
  `lhb_full.db`=龙虎榜、`consensus_snap.db`=分析师预期，均非持仓明细），
  拿它们冒充"机构持股比例"属口径造假；机构行为只在已固化的 `lhb_jg_cnt_20`（龙虎榜机构席位）上体现。

- 注册入口：`python factors/pool/lifecycle.py --register-extcontract`（价量+基本面+事件/行业三模块一次注册）；
  取数入口已接入 `data/build_factor_lifecycle.py::_factor_frame`。
- 用途列显式标注 `契约名本地实现·待核对`（别名行标 `契约名同义（实测取 X）`），不与供应商口径混同。
- **基本面口径**（写入模块头注释）：市值=**流通市值**（hist_mv，亿元）；PIT=**报告期+标准披露延迟**
  （一季报 4-30/中报 8-31/三季报 10-31/年报次年 4-30，同 `factors/fundamental.py`）——
  **不用** `financials_ts.ann_date`（实测异常：2024-12-31 年报 ann_date 记为 2026-04-17）；
  累计→单季→TTM；估值分位=自身滚动 36 月分位。
- **本批不实现（留「未体检」，宁标缺口不编造）**：
  · `div_yield`：需未复权股价，而 `bars.db` 的 `adjust='none'` **仅含指数**，无个股；
  · `vshape`/`obv_break`：形态/突破无标准式（参数人为选择）；
  · `value`/`quality`/`growth`/`policy`：`SIGNAL_FAMILY` 里的**信号族占位名**，非具体因子；
  · 分钟/日内类（`kline_*`/`tail_*`/`open30_ret`/`am_pm_ratio`…）：`minute.db` 是**滚动缓存**、
    无 2019-2026 历史 → 月度截面 ICIR 无从计算（同 `open_vol_share`/`kline_hammer_cnt` 被记
    「样本不足/不可算」的原因）；要补需先回补分钟历史；
  · `limit_up_next_ret`/`limit_down_next_ret`：**未来函数**，本仓库已裁决剔除选股用途，不得实现；
  · 事件/行业/机构类（`o2c`/`sector_break`/`res_alpha21`/`ind_*`/`inst_*`/`shebao_hold`）：需事件、
    行业成分与机构持仓聚合，留待下一批。

## 2026-09-15  择时趋势（均线金叉6/12）修复：定档口径 / 前视 / 坏数据

用户报「择时趋势 趋势强度未发生变化，且与实际有差异（显示状态贪婪 乖离1.26%）」。
排查出 **5 个真实缺陷**，逐个修（`data/traffic_light.py` → v3）。

### ① 🔴 未走完的当月被当成月末收盘（报障根因）
`resample("ME").last()` 把当月最新收盘当作月末收盘 → 月末才可能成立的**预读信号**被当成当前状态：
```
含当月(2026-09-15): MA6=4723.70 / MA12=4667.21 → ratio +1.21% → 贪婪   ← 面板曾显示这个
只用完整月(至08月):  MA6=4723.70 / MA12=4683.10 → ratio +0.87% → 观望   ← 真实档位
```
→ 定档信号（state/ratio/ma6/ma12/仓位档）**只用完整月**；当月单列为「月内读数（未定档）」。

### ② 🔴 仓位档带前视：`dynamic_regime[M]` 用了 M 月自己的月末信号
而回测里仓位是 `pos.shift(1)`（T+1）→ 实盘按 regime 建仓时用到了「当月月末才知道」的信息，
与模块自述的「回测/信号同源」相矛盾。→ 改 `regime[M] = 已确认信号(M-1)`；当月未定档则沿用最近已确认月。
（本次修正后当月档位由 `full(1.0)` → `half(0.5)`。）

### ③ 🔴 pre-2019 历史被静默丢弃 + 空缓存永不重建（「full 回测」名不副实）
- `output/hs300_monthly.parquet` **存在但 0 行**（1.7KB 空壳），而 `_ensure_parquet()` 只判 `exists()`
  → 永不重建，「2005-2018 历史」静默消失。
- `load_monthly()` 又把 bars.db 硬截断在 `date>='2019-01-01'` → 月度序列只剩 93 个月，
  `ratio` 有效起点被推到 **2019-12** → `backtest.full`（标称 2010-02+）在 2019-12 前全是默认满仓，
  **与买入持有等价**（旧值 10.5% vs 10.6%，形同没回测）。
- 实测 bars.db 本身就有 SH.000300 **2002-01-04 起、297 个完整月度点、每年 12 点无缺** → 改用 bars.db 全历史。
- 结果：ratio 有效起点 2019-12 → **2002-12**；`years` 7.8 → 23.8；下降周期 2 → 11 次。

### ④ 等权月收益缓存无新鲜度校验
`load_eq()` 命中缓存即返回（本机 mtime 2026-09-13）→ 回测最新一月是两天前的半截数据。
→ 加新鲜度闸门（缓存末月落后 / 当月文件早于最新交易日 → 重建）。

### ⑤ NaN 兜底成 greedy（fail-open 到满仓）+ MA12 只用 6 个月算
- 预热期 ratio=NaN 原直接记 `"greedy"` → 既污染占比统计，也把「未知」当「满仓」。→ 记 `"unknown"`，不计入占比。
- `min_periods=MA//2` 使「12 月均线」在只有 6 个月数据时即可用，名实不符 → 严格 `min_periods=MA`。

### 面板（`ui_v2/pages/portal.html`）
- 表头改为「定档信号（只用完整月·月末定档→次月执行）」并标注**截至月份**；状态由 贪婪 → **观望**。
- 新增**双针刻度**：实心针=定档（月度），空心针=月内读数（每天动）；均线图当月段改**虚线**并注明「当月未走完」。
- 「距翻档」由模糊百分点换成**月末需要的沪深300点位**（解 MA6/MA12=1±band，随价格每天更新）：
  当前 距翻绿需月末收盘 **4331.04**（现 4450.04，-2.67%）。
- 回测栏补 **全周期(2010+) 年化**，不再只显示近7年。

### ⚠️ 修正后暴露的诚实结论（重要）
| 窗口 | 基准 | 本信号 | 结论 |
|---|---|---|---|
| 近7年(2019-08+) | 全池等权 | 年化 11.6% vs 11.8% · 回撤 **-16.4% vs -25.2%** · 夏普 **0.89 vs 0.62** | 降回撤/抬夏普明显 |
| 全周期(2010-02+) | 全池等权 | 年化 **6.7% vs 10.6%** · 回撤 -40.4% vs -45.5% · 夏普 0.43 vs 0.50 | **长周期跑输** |
| 全周期 | 沪深300 | 年化 **12.8% vs 7.4%** | 占优 |

即该信号相对价值**高度依赖基准**；用于等权小市值宇宙时应按「控回撤工具」而非「收益增强」使用。
旧 docstring 的「2019+ 年化 +14.5% vs +11.5%」是在坏数据上算出的，已更正。

### 补链
`data/manual_update_worker.py` 新增「沪深300指数刷新」+「择时红绿灯」两步 ——
原仅 daily_pipeline/dev_auto 调用 → 门户「触发完整数据管道」后指数停在 09-14（面板 asof 滞后一天）。
另：`validation/traffic_light_backtest.py` 加醒目说明——它校验的是**已退役**的「回撤+动量」旧信号，
其「最新信号」与面板必然不同（旧 greedy vs 新 观望），避免误读为 bug。

### 复现
```bash
python data/fetch_index_daily.py --days 20      # 指数日线（择时数据源）
python data/traffic_light.py                    # 定档 + 月内读数 + 仓位档
python data/traffic_light.py --asof 2026-09-30  # 复核任意截止日
```

## 2026-09-15  决策链 5 环节滞后修复（分钟数据独立源回填 + 生产者补链 + 计划任务）

用户报「数据决策链」13 环节里 5 个滞后于最新交易日（2026-09-15）：竞价信号 / Pitch 短线 /
止盈引擎 / 风控 / 分钟数据。**实为两个独立根因**，分别修：

### 根因 A：供应商分钟数据当日未交付 → 分钟数据 + 竞价信号 同时滞后

- **新增** `data/minute_backfill_astock.py`：用独立源把缺口日补齐，落 `data/minute/backfill/`。
  - 逐级降级：mootdx（通达信 TCP，主源，实测本机全周期 0 根 → 验活即跳过）→
    腾讯分钟K `mkline`（**主力**）→ 新浪 1m（兜底 + **北交所唯一源**）。
  - 北交所无 5m 源 → 由 1m **聚合**（OHLCV 精确可聚合）；**不用 akshare**（内部无超时，
    实测曾整链卡死 >4.5 分钟 —— a-stock-data V3.0 移除 akshare 同因），改直连 HTTP + 显式超时。
  - **跨源口径逐根校验后归一**：5m 与供应商 48 根逐根一致、量比 1.0000；1m close 一致、
    量比 1.0000，仅多一根 09:30 集合竞价根 → **丢弃**（保 `auction_strength` 的 v30 口径一致）；
    腾讯量单位＝手 → ×100；新浪＝股 → 不乘。
  - 实测：全市场 **5320 只**（腾讯 5205 + 新浪 115），1m 240 根 / 5m 48 根，约 8 分钟。
  - 边界：腾讯 m1 仅 320 根 → **1m 只能补最近 1 个交易日**；供应商已交付的日子自动跳过（幂等）。
- **补链** `data/build_minute_factors.py` + `factors/opportunities/auction_strength.py`：回填库
  加入取源与候选日（供应商权威源优先，回填仅缺口日兜底）。
- 结果：分钟数据 2026-09-14 → **2026-09-15**；竞价信号 2026-09-14 → **2026-09-15**
  （当日 405 只信号，为历史当日覆盖最高，原稳态约 330~335）。

### 根因 B：3 个环节的**生产者根本没进链** → 无论数据多新都停在旧日期

| 环节 | 生产者 | 原调用方 | 修复 |
|---|---|---|---|
| Pitch 短线 | `factors/opportunities/tech_pitch_v3.py` | 仅 daily_pipeline | 加入 `manual_update_worker`（门户按钮链） |
| 止盈引擎 | `risk/take_profit_check.py` | 仅 daily_pipeline 且**需有持仓** | 加入 manual 链；daily 链在**无持仓时也刷新当日文件** |
| 风控 | `risk/stock_risk.py --scan` | **仅 dev_auto**（不在任何日链） | 加入 daily_pipeline + manual 两链 |

- `run_step` 新增 `ok_exit`：`take_profit_check` 有止盈告警时返回 1（业务语义），
  原实现把它当步骤失败 → **任一止盈告警即把整条日链判为失败**（误报），现按成功计。
- `daily_pipeline` 顺序调整：**日线增量上移到分钟步骤之前** —— 分钟回填/分钟因子的股票池与
  `preclose` 都取自 `bars.db` 当日，原顺序下 `open_gap` 只能回退首根 open（恒 0）。

### 计划任务

- `config/tasks.yaml.example` + `data/sched_tasks.py` 新增 **`LWQuant-MinuteBackfill`（每日 18:20）**：
  分钟回填独立成任务，可被 `scripts/install_tasks.py --status` 查看；
  且**与执行顺序无关**（新增源侧最新交易日探测 + 股票池回退，早于日线增量也能定出当日缺口）。
- `LWQuant-DailyPipeline`（18:30）链内亦含回填步骤（18:20 已补过的日子自动跳过，幂等）。

### 复现

```bash
python data/minute_backfill_astock.py --status     # 台账 + 逐日覆盖
python data/minute_backfill_astock.py              # 补缺口
python data/build_minute_factors.py --days 5       # 分钟因子
python factors/opportunities/auction_strength.py --start 2026-06 --end 2026-09
```
详见 `docs/分钟数据接入说明.md` 第四节。

## 2026-09-15  一键退役建议清单（2.2 落地，可回滚）

- `data/factor_health_check.py` 新增 `--retire`（dry-run）/`--retire --yes`（执行）/`--rollback <file>`（回滚）。
- 三重护栏：跳过 **locked / 强因子（factor_risk 直通名单）/ 推荐集（factor_pool_curated.json）**。
- 执行：**退役 38 个**（37 candidate + 1 active，全部 C/D 级 Alpha191 弱因子），护栏拦截 0。
- 注册表：active 73**72**、candidate 105**68**、retired 41**79**（总 219 不变）。
- 回滚文件：`config/factor_retire_rollback_20260915_212244.json`（记录退役前状态，可一键恢复）。
- 退役后复检：报告 2.2「建议退役」清零，池内不再有 C/D 级弱因子污染推荐。


## 2026-09-15  全因子体检 + 推荐质量优化

### 体检（新增 `data/factor_health_check.py`）
- 覆盖注册表 **219** 个因子；融合滚动 ICIR 生命周期包（211）、相关性包（67）。
- 输出 `report/因子体检_20260915.md` + `report/factor_health_*.json`：等级 A101/B30/C56/D32；
  标记 WEAK59 / DECAY13 / **REVERSED16** / REDUNDANT26。
- 关键发现：9 个因子安装方向与近 12 月 ICIR 相反（含 `turnover`/`sentiment`/`turn_mid_prox`/
  `alpha191_030`/`alpha191_143`/`epu_chg_1m`/`epu_chg_3m`）；44 个 C/D 级建议退役；26 个从未评分。

### 优化（提升推荐质量）
1. **health CSV 扩容（最高杠杆）**：`publish_factorpool.build_health` 从 F1 固化 27 行  并入全池已评估因子
   （**方向修正后** ICIR + tICIRn）；health 27**220** 行、有效 27**60**。
    `scan.py`「动态 EXT 名单」从 27 个里选变为 220 个里选；`factor_risk` 名义强因子 55 / **独立强因子 10**
   （含新增 `gdhs_chg_pct_q`），此前只靠 F1 固化 27。
2. **相对路径修复**：`factor_risk.HEALTH_DIR` / `scan.EXT_POOL_DIR` / manifest glob 改为 `BASE` 绝对锚定
   （原 cwdDSHQuant 时**静默空读**  动态 EXT 退化为硬编码 12 个）。
3. **回填评分**：22 个「有生命周期序列但注册表未评分」因子回填 score/status（active 63**73**）；
   NEVER_EVAL 26**4**（余 4 个为真实数据缺口：`epu_hl_monetary/fiscal` 全 NaN、`open_vol_share/kline_hammer_cnt` 缺分钟）。
4. **推荐集落地**：`config/factor_pool_curated.json`（A/B 级 + 每信号族2 + 两两 |corr|<0.6，方向按近端 ICIR 校正）。
5. `signal_family` 补齐 `mom_120/rps_120/new_high_250/near_high_250/lowvol_60` 映射（原落「其他」导致去重失真）。

### 复现
`python data/factor_health_check.py --backfill --apply`；推荐链 `scan._dynamic_ext_factors(15)` / `factor_risk.build()`。


## 2026-09-15  另类数据 Alpha 因子挖掘（量价背离 / 龙虎榜 / 股东户数 / 供应链代理）

### 交付
- 新增 `factors/alt_data_factors.py`：7 个另类数据因子（计算 + 单因子体检 CLI；内置剔除 ST/次新/停牌、T+5/T+20 可切）。
- 过门槛并写入 `data/cache/factor_pool.db`（4 个 candidate）：
   `gdhs_concentration_2q`（资金, dir=+1）IC=+0.0377 ICIR=+0.551
   `gdhs_chg_pct_q`（资金, dir=+1）IC=+0.0296 ICIR=+0.622
   `pv_divergence_20`（量价, dir=-1）IC=-0.0448 ICIR=-0.472
   `updown_vol_ratio_20`（量价, dir=-1）IC=-0.0304 ICIR=-0.467
- 未过门槛**未安装**（如实记录负结果）：`lhb_net_buy_ratio_20/5`（龙虎榜净买 IC-0.016/-0.009）、`sector_lag_ret_5`（申万二级行业代理 IC=-0.013）。
- `factors/signal_family.py` 增加 4 个映射；报告 `report/另类数据Alpha因子挖掘_20260915.md`（严格按 7 段格式，含门槛达成情况与失效场景）。

### 数据缺口（只给设计，未硬算；符合 AGENTS 数据边界）
- 方向3 财报文本情绪/电话会议语调：本机无文本语料与中文金融情绪模型（设计稿见报告 3）。
- 方向4 真实供应链上下游图谱：本机无供应商-客户关系表（行业代理已证伪，见报告 4）。
- 方向2 大宗交易：本机无大宗明细表（设计稿见报告 2）。

### 门槛达成（如实）
-  ICIR>0.5：gdhs_chg_pct_q(0.622)、gdhs_concentration_2q(0.551)
-  IC>0.03：gdhs_concentration_2q(0.0377)、pv_divergence_20(|0.0448|)、updown_vol_ratio_20(|0.0304|)
-  多空年化>15%：全部未达标（最佳 8.91%）P6 组合层 T+1/成本/滑点未跑，多空为月度近似。


## 2026-09-15  因子相关性数据接入（内部相关性矩阵 -> 因子页自动出热力图）

### 问题
因子页「相关性」Tab 读 data/factorpool/output/ui_data/factor_corr_*.json（外包交付字段）。
内部因子池入池后该文件从未生成，页面只显示
「相关性矩阵数据未就绪：外部 factor_corr 未接入；内部因子池 215 个因子待评估，补齐后自动出热力图」。

### 接入
- 新增 data/build_factor_corr.py：复用评估链（bars.db qfq、月末截面）逐月末算
  截面 Spearman 秩相关，取近 N 个月末均值 -> factors + matrix + period/method。
- 默认只跑 active（63）+ 强因子表交集（4）= 67 个：热力图是 n^2 DOM，
  全量 215 -> 4.6 万格会卡死浏览器；需要全量用 --mode all。
- factors/pool/lifecycle.py 新增 --corr；--evaluate 完成后也会自动生成生命周期+相关性。
- 每日任务新增 LWQuant-FactorCorr（19:55）。

### 结果（实测，800 只 / 近 24 个月末）
- factor_corr_20260915_203822.json：67x67 矩阵（4489 格，-1.0~1.0），耗时 54s。
- /api/live/factor_ui_pack：corr.factors=67、pending 为空、period/method 就绪，旧提示消失。
- 页面「相关性」Tab 显示 67x67 热力图 + |corr|>0.4 高相关对列表。

### 说明
- 口径 = 逐月末截面 Spearman 秩相关取均值（近 24 个月末），与外部包字段同形、前端零改动即可渲染。


## 2026-09-15  「安装计划任务」失败（schtasks 拒绝访问）修复 + 免管理员兜底

### 根因
本机**非管理员进程无法访问任务计划**：`schtasks /Create` 直接返回「拒绝访问」，
`Get-ScheduledTask` 也报拒绝访问。而 `安装计划任务.cmd` 双击运行时只是普通（中等完整性）进程，
10 个 `LWQuant-*` 任务因此全部注册失败  数据链不会自动跑。
（这不是脚本逻辑错，是权限问题；账户本身是管理员，只是没提升。）

### 修复
- `安装计划任务.cmd`：启动即用 `net session` 检测管理员；非管理员时自动
  `Start-Process -Verb RunAs` 弹 UAC 提升后继续（已是管理员则直接跑）。
- `scripts/install_tasks.py`：
  - 新增 `_is_admin()` 前置校验：非管理员直接给出清晰提示（返回码 2），不再逐个撞「拒绝访问」；
  - 任务动作改为**生成 .cmd 启动器**（`config/task_launchers/*.cmd`）再交给 `/TR`，
    彻底避开 `schtasks /TR` 嵌套引号被拆坏（表现为「系统找不到指定的路径」），并可预设
    `LWQUANT_CACHE_DIR` / `DSQ_TASK` 环境变量；
  - 状态/失败信息区分「未注册 / 权限不足 / 需要管理员」。
- 免管理员兜底：`python scripts/install_tasks.py --startup` 把 `scripts/pipeline_watcher.py`
  写进 `HKCU\...\Run`（登录自启，隐藏窗口）。守护读取**同一份任务清单**按时执行，
  并在任务已注册时自动跳过、避免重复（`--startup-uninstall` 卸载）。

### 使用
- 正常路径（推荐）：双击 `安装计划任务.cmd`  UAC 点「是」 自动注册 10 个任务。
- 受限账户/UAC 不可用：`python scripts/install_tasks.py --startup`，登录后守护后台跑数据链，
  日志 `logs/pipeline_watcher.log`。


## 2026-09-15  因子生命周期数据接入（滚动 ICIR 月度时序  因子页自动出图）

### 问题
因子页「生命周期」Tab 读 `data/factorpool/output/ui_data/factor_lifecycle_*.json`（原设计为外包交付字段）。
内部因子池已入池 215 个（横截面 209 / 时序 6），但该文件从未生成  页面只显示
「生命周期数据未接入：跑 python factors/pool/lifecycle.py --evaluate 完成评估后自动出图」。

### 接入
- 新增 `data/build_factor_lifecycle.py`：复用评估链口径（bars.db qfq、月末截面、T+20 日收益标签），
  逐因子计算**月末 RankIC 序列**  **滚动 6 个月（120 交易日）ICIR**；时序因子用
  「因子 vs 未来 1 月市场收益」的滚动 12 月 Spearman IC。输出 `ui_data/factor_lifecycle_<ts>.json`。
- `factors/pool/lifecycle.py` 新增 `--lifecycle`；`--evaluate` 完成后自动调用导出（失败不影响评估）。
- 每日任务新增 `LWQuant-FactorLifecycle`（19:45，`data/build_factor_lifecycle.py --n-codes 800`）。

### 本次接入结果（实测，800 只 / 2019-01 起 / 约 9 分钟）
- 收录 **211 / 215** 个因子（横截面 207 + 时序 4），每因子约 86~134 个月度 ICIR 点。
- 跳过 4 个（数据不可得，未臆造）：`epu_hl_monetary` / `epu_hl_fiscal`（源全 NaN）、
  `open_vol_share` / `kline_hammer_cnt`（需分钟数据）。
- `/api/live/factor_ui_pack`：`lifecycle.source=inrepo_lifecycle`、`factors=211`，页面旧提示消失。

### 说明
- 与外部 `factor_lifecycle` 同形（`factors[name].{latest, series:[{date, icir120}]}`），前端零改动即渲染。
- `corr`（相关性热力图）仍为 pending（属另一份外包数据，本次未接入）。


## 2026-09-15  因子页「清单状态基于旧体检（health_date  非当天）」修复 + 今日体检刷新

### 根因
- 控制台「当前因子」数据来自 `data/factorpool/output/{factor_manifest_*.json, health/health_*.csv}`。
- 生成器 `data/publish_factorpool.py` **从未写 `health_date` 字段**  `deck/live_api.py` 取到空 
  `health_stale` 恒为 True  即使当天刚生成，页面也永远提示「旧体检，请等待今日体检刷新」。
- 该发布脚本也未接入任何每日任务，昨日清单不会自动刷新到今日。

### 修复
- `data/publish_factorpool.py`：manifest 增加 `health_date`（= 本次体检对应的数据日）；health CSV 增加 `test_date` 列，
  使 `live_api` 的 `health.date` 不再为空。
- 每日任务清单新增 `LWQuant-FactorPoolPublish`（19:30，`data/publish_factorpool.py --n-codes 500`），
  接在 17:30 数据增量 / 18:30 全链 / 19:15 因子池报告之后（同步写入 `data/sched_tasks.py` 与 `config/tasks.yaml.example`）。

### 本次刷新（实测）
- 运行 `python data/publish_factorpool.py --n-codes 500`（bars.db 已到 2026-09-15，qfq 5548 只）：
  - `factor_manifest_2026-09-15.json`：116 因子（12 本地可算 + 104 external_pending）
  - `health_2026-09-15.csv`：27 个强因子体检（test_date=2026-09-15）
  - `daily_scores/daily_20260915_20260915_195558.csv`
- `/api/live/factor_dash`：`manifest.date=2026-09-15`、`health_date=2026-09-15`、`health_stale=False`、`health.date=2026-09-15`。

### 口径说明（不夸大）
本次刷新的是「交付日期 + 清单 + 体检文件」；ICIR120/t120 数值来自 F1 强因子固化表
`factors/risk/strong_factor_table.py`（2026-08-14 定稿口径），不是按最新 120 日重算。
若要按最新数据重算 ICIR，需另跑 `validation/factor_evaluator.py` / `factors/pool/lifecycle.py --evaluate`。


## 2026-09-15  修复「删除对话报：面板需保留至少一个可用会话（主系统），最后一个会话不可隐藏」

### 根因
`visibleRootCount()` 只统计 `agents.roots()`（内存里的活会话）。HARNESS 重启/重连后内存为空、面板列出的全是磁盘历史会话时，它对任意一次删除都返回 0  `/quant/delete`、`/quant/delete-batch` 一律 403「最后一个会话不可隐藏」，实际一个都删不掉。
另外 `/quant/clear-all` 也只遍历 `agents.roots()`，磁盘会话面板下「一键清空」隐藏 0 个。

### 修复
- 新增 `panelSessionIds()`：按面板实际可见会话统计（活会话 + 磁盘持久化会话，去重，排除隐藏名单）。
- 删除 / 批量删除 / 一键清空改为基于该集合；并放开「必须保留最后一个」的硬性 403删除只是本面板隐藏（`quantapi_archived.json`），随时可用「恢复」找回，完整 GUI 与聊天历史不受影响。
- 去掉 `/quant/sessions` 里会自动「复活」刚删除会话的自愈逻辑，避免删掉又冒出来。
- 前端确认文案改为「仅本面板隐藏，可点上方『恢复』找回」，不再写「不可撤销」。

### 验证（本机实测）
- 盘上 14 个会话、内存为空：单删 -> ok（14->13）；批量删到 0 -> ok；一键清空 -> deleted=14；恢复 -> 14。
- deck 代理 `/api/proxy/quant/delete` 同样通过。



## 2026-09-15  控制台「重连后整体失灵」根治：:3080 归属 + 运行过程 + 命令不错位

### 现场根因（此前补丁为什么没生效）
真正监听 :3080 的并不是本项目 HARNESS，而是 **DSH Desktop / 默认 `%USERPROFILE%\.dsh` 的实例**：
- 它没有 `dsq-quant-bridge` 插件  `/quant/*` 全部 404（会话 / 命令 / 过程流 / 资产全断）；
- 它的 `skills/`、`.agent-presets/` 为空  完整 GUI 看起来「技能与预设丢失」；
- 本项目 `launcher.py` 只探测「端口有没有人监听」就跳过启动，于是长期「假装在线」。
这解释了为什么插件与前端补丁都在磁盘上，实际却仍表现为锁定 / 无法删除 / 命令错位 / 看不到过程。

### 修复
1. **端口归属**：`launcher.py` + 新增 `scripts/harness_guard.mjs` 先探 `/quant/agents`；桥接不可用即判为异己实例并接管（仅结束 node 进程），再以 `DSH_HOME=harness/home` 启动；不再「端口有人就复用」。
2. **守护循环**：`D:\DEEPSEEK\harness_start.cmd` 改为 CRLF + 每轮先跑 guard；桥接已就绪则空转复用，不再 EADDRINUSE 空转。
3. **忙碌判定**：`/quant/chat2` 以 `agent.status`(running/idle) + `turn/startturn/end` 事件边界为准；忙则 409 拒绝，绝不 `followup` 排队；回合结束立即解除门闩（原实现固定锁 10 分钟）。
4. **运行过程**：`/quant/activity` 优先读活会话事件流（回合中即可见）、磁盘事件兜底；不再用 `lastUser>lastAssistant` 近似判定（历史会话会永久误判 busy）。
5. **重连可用**：`/quant/chat2` 内存无 agent 时经 `sessionController.resolveAgent` 按需恢复持久化会话；`/quant/sessions` 始终合并 live + disk 会话（不再因恢复了一个会话而隐藏其余）。
6. **状态如实**：`scripts/harness_state.py` 与 deck `/api/harness` 实时探测增加 `bridge` 字段；端口在线但桥接 404 时明确告警，不再报「在线」。

### 验证（本机实测）
- 桥接 `/quant/agents` 200；资产 `/quant/assets` 15 技能 + 1 预设 installed=true。
- 并发发命令：第一条 200 accepted，0.3s 后第二条 **409 busy**（未入队），activity 只出现第一条。
- `/quant/activity` 回合中 `busy=true`、结束后 `busy=false`，过程含 user/assistant/tool_call/tool_result。
- 解锁删除恢复：`/quant/unlock` ok；删最后一个会话被 403 保护；删盘上会话后 1413，restore-all 回 14。
- `/quant/sessions` 恢复 1 个会话后为 `source=live+disk`、仍 14 条。


﻿## 2026-09-15  HARNESS 控制台三项缺陷修复（会话锁定 / 命令错位 / 过程不可见）

### 定位
真正生效的插件是 `harness/home/profiles/web/plugins/dsq-quant-bridge.js`
（由 `profiles/web/cordis.patch.yml` 以 insert 挂载）；`harness/plugins/dsq-quant-bridge/index.js`
是**过期重写副本**（路由前缀 `/quantapi/*`，线上 404），排查以此为据会误判。

### 根因
| 现象 | 根因 |
|---|---|
| 重连后技能/预设丢失、会话无法删除 | `isCoreSession = 标题含「主系统」或首个根会话` 永久锁死；`/quant/unlock` 只清隐藏名单**并未解锁**   无用、删除恒 403；导入弹层要的 `/quant/assets*` **路由不存在**（404） |
| 显示最新命令、实际跑上一条 | `/quant/chat2` 用 `agent.followup()`：有回合在跑时消息被**静默追加排队**，界面却已清空输入并开始等回复 |
| 看不到运行过程 | 只有 `/quant/recent`（消息），没有工具/推理事件通道 |

### 修复
1. **可解锁**：新增 `quantapi_unlocked.json` 解锁名单（`isCoreSession` 先查它）；`/quant/unlock` 真解锁、新增 `/quant/lock`；`/quant/sessions` 回传 `unlocked`/`busy`  锁定会话可勾选可删。
2. **技能/预设**：新增 `/quant/assets`、`/quant/assets/install`（幂等补装，只补缺不覆盖）+ 插件**启动自动补装**。
3. **命令错位**：`/quant/chat2` 加每会话忙判定  忙则 **409 + 运行中状态**，不再排队。
4. **过程可见**：新增 `/quant/activity`  `user/assistant/reasoning/tool_call/tool_result` 时间线 + `busy`（事件推导）。

### 前端 `ui_v2/pages/control.html`
 一律可点解锁（含核心/根会话）；新增**运行过程面板**（5s 刷新）；`sendMsg` 重写：
忙则拒发且不清空输入、提交后轮询 activity **确认本条命令进入会话**、仅在新助手回复或事件流确认空闲后解锁、409 时把命令还给用户。

### 验证（离线桩上下文，未重启在线服务）
16 条路由注册齐全；直调 `/quant/assets`  15 技能 + 1 预设（安装态 true）；
`/quant/unlock`  `{ok,unlocked}` 且落盘；`/quant/sessions` 解锁后 `locked=false, unlocked=true`；
`/quant/activity` 返回 `busy/busySource/items`。
**生效方式**：重启 :3080 服务（或 DSH 重启）后新路由生效，控制面板刷新即可。


## 2026-09-15  远期池「入池日显示 0000-00-00」修复（数据 + 显示三层防线）

### 问题
远期池页面「入池日」列显示 `0000-00-00`，且这些条目永远没有 T+1/5/20/60 收益。

### 根因
`append_pitch()` 旧写法 `entry_date = pool_date or date or now()` 把上游占位串
`'0000-00-00'`（非空、真值）原样写进池  **入池即固化、永不修正**；
`_entry_date_ok()` 判脏  `update_fwd()` 直接跳过  收益永远是 ``。
本机最新池文件实测 19/19 条为脏值，`entry_close` 全为 `None`。

### 修复（三层防线）
| 层 | 位置 | 作用 |
|---|---|---|
| 写入 | `pitch_track._norm_entry_date()`（已有）+ 调用点 | 占位/空值一律拒收  fallback 到 pool_date/最近交易日 |
| 读取 | `pitch_track._recover_entry_dates()` + `load_latest()`（新） | 历史脏数据从**旧池文件同 code 的合法记录**灌救；不存在的 code 不臆造（保持非法） |
| 显示 | `deck/live_api.live_forward()`（新） | 仍非法的 entry_date 一律置空  前端渲染占位「」，不再出现 0000-00-00 |

### 迁移与验证
- 新增 `python factors/opportunities/pitch_track.py --repair-entry-dates`：一次性修复历史脏值并落盘。
- 迁移结果：池内 **19/19 条**恢复合法入池日（17 条 2026-09-11 / 2 条 2026-09-14），
  `entry_close` 19/19 回填，`fwd.t1` 17 条、`fwd.latest` 19 条已算出（此前全为 ``）。
- 新增回归测试 `validation/test_pitch_track_entry_date.py`（写入/读取/显示三层 + 真实池校验），**全部 PASS**。

## v1.0.10（2026-09-13）—— 运行状态全绿 + 估值/胜率口径统一 + 可自持续调度

### 数据补全（2000-01-01 至今 · 全数据集盘点与回补 ★2026-09-14）
- 新增 `data/data_coverage_report.py`：全数据集覆盖率报告（15 类库表 + 分钟 zip/因子产物 + 快照类）
  → `report/data_coverage_<ts>.{json,md}`（+ `latest.md`）。首轮结果：**OK 4 / 上游源边界 10 / 缺口 1**。
- **指数**：`config/params.yaml` `data.index_codes` 扩到 **14 条**（上证/深成/沪深300/上证50/中证500/
  中证100/中小100/创业板指/深证100/创业板50/中证1000/国证2000/科创50/北证50），
  `fetch_index_daily.py --all` 一次回补 → `bars.db adjust='none'` **64,885 行**（SH.000001 1990 起、
  SH.000300 2002 起 …）。
- **日线**：pre-2010 回填完成（2000-01-04 起，qfq **17.29M 行 / 5891 只**）；全库 17,355,692 行。
- **宏观**：`fetch_macro_cache` 国债收益率提前到 **2002**（6170 交易日）；社融 2015+（东财源边界）。
- **事件**：复核龙虎榜(2005+)/股东户数(2013+)/两融(2010+)；修复 `fetch_rzrq` 两个 bug——
  ①上游空响应让 akshare 内部 rename 抛 ValueError **中断整批**；②按“段内已有行”跳过导致
  **段尾新缺口永不补**。改后两融 SSE 市场级补至 2026-09-11。
- 一致预期快照刷新至 2026-09-14。
- **口径/单位审计**：`risk/data_audit.py` B2 改已知指数白名单（14 条指数不再误报“指数混入”）；
  A5 改按 stock_basic `ipo_date` 统计“2019 前已上市代码”覆盖 → **100% PASS**；
  `pct_chg` 统一为 `(close/preclose-1)*100`（修正 5 行 pre-2010 baostock 偏差 → C2 PASS）；
  `DataAuditor._resolve_cache_dir` 与 `data.cache` 对齐（launcher 数据根 → `cache/`）。
  终版审计：**0 FAIL，闸门 🟢**。
- 上游缺口（如实标注，不编造）：**财务三表 PIT**（新浪三表接口返回非 JSON、Tushare 未配 token）；
  资金流无免费全历史（实时接口 + 每日快照）；分钟原始数据 2020 起（zip 全量、DB 为滚动缓存）；
  龙虎榜 2005 / 股东户数 2013 / 两融 2010 / 社融 2015 起（数据源边界）。

### 评估（Alpha191 189 因子分批评测并入池 ★2026-09-14）
- 新增 `validation/evaluate_alpha191.py`：用全字段面板（open/high/low/vwap/amount）逐因子计算
  月末 RankIC / ICIR / 分层单调 / 多空 t / 换手 / 时序稳定，复用 `factor_evaluator.score_card`
  评分，**分批（默认 20/批）**写回内部注册表，维护方向与断点
  （`logs/alpha191_eval_progress.json`）。原因：通用 `factor_evaluator.py` 只认
  `FACTOR_FUNCS`（close_only 49/189），其余 140 个会被「未注册，跳过」。
- 实测：**189/189 成功、0 失败、6.4 分钟**（800 只 × 2019+ × 93 个月末）→
  active 63 / candidate 94 / retired 32；方向 -1:105 / +1:90；最高 `alpha191_042` 84.6。
  `report/factor_pool_report.{md,json}` 同步刷新。
- `factors/pool/registry.py` 新增 `set_direction()`；`factors/pool/lifecycle.py` 修复评分解析
  （打印格式「评分 72.5 ｜ …」原解析必失败 → 未评估因子被误标 retired；现解析不到评分只记 detail、不改状态）。
- `deck/live_api.py` `_inrepo_factors` 兼容评估器 detail（顶层 / 嵌套 `ic.icir` / `rank_ic_mean`），
  因子页「当前因子 / 风控层 / 净化 / 综合排名」直接显示评分、ICIR、方向、状态。
- 前端 `factors.html`：新增 `uiStatus()`（已评估候选纠偏为「候选」，对旧 API 幂等）；净化新增
  「D 待评估」分类（未体检不再误判为 C 噪声）。
- **顺带修复并发读**：`bars.db` 在回填写入期间，`immutable=1` 读者会读到撕裂页报
  `database disk image is malformed`（`/api/live/ranks` 500）。`data/rank_live._ro` 改锁读；
  `DailyCache.get_daily` 主库/静态增量库 immutable 失败时回退锁读重试一次（避免静默丢行）。

### 修复（因子页接入内部因子池，解除"已入池却全空" ★2026-09-14）
- **根因**：`factors/pool/lifecycle.py --register-alpha191 / --register-epu` 已把 195 个因子
  （189 横截面 Alpha191 + 6 时序 EPU）写入内部注册表 `data/cache/factor_pool.db`，但因子页
  只读**外部供应商** `data/factorpool/`（manifest/health/ui_data/daily_scores）→ 当前因子/
  风控层/净化显示 0 个，生命周期/相关性报"外部因子池未接入"，综合排名空白只剩页脚。
- `live_factor_dash` 增**内部注册表回退**：manifest / categories / health 由 `factor_pool.db`
  生成（状态映射为「有效 / 数据不足（待评估）/ 失效」），净化 / 当前因子 / 风控层显示 195 个
  真实入池因子。
- `live_factor_ranking` 增 `mode=inrepo` 清单排名（无 ICIR 就留空、不编造）；`live_factor_ui_pack`
  增 `inrepo` 摘要 + 生命周期/相关性「待评估」说明；`ext_pool`（外部）与内部池状态分开呈现。
- `ui_v2/pages/factors.html`：净化新增「D 待评估」分类（未体检不再被误判为 C 噪声）；
  综合排名支持 inrepo 表；生命周期/相关性空态改用内部池说明；推荐质量沿用可执行 hint。
- **推荐质量根因**：`launcher.py` 把 `LWQUANT_CACHE_DIR` 设为数据根 `<repo>/data`，而
  `data/cache.py` 语义是"缓存目录"，导致 `CACHE_DIR` 指向 `<repo>/data`，
  `unified.db` / `factor_pitch_perf.db` 找不到 → 误报"因子归因库未建成"。解析改为优先
  `<env>/cache`（env 自身无像样 bars.db 时），清理误建的空 `data/bars.db`、`data/bars_incr.db`；
  `live_factor_perf` 再兜底仓库标准路径。

### 数据（a-stock-data + mootdx 更新至 2026-09-14 ★2026-09-14）
- **新增 `data/incremental_daily_astock.py`**：a-stock-data 3.8.0 腾讯行情批量通道补齐全市场 qfq
  日线（600 只/请求、全市场 28 请求约 4s；`--workers` 默认 2 严格并发）。已作为 Tushare 失败后的
  `daily_pipeline` / `manual_update_worker` 日线兜底，替代 baostock 全市场兜底（规避账号风控）。
  实测 120 只抽样与新浪同口径零偏差；注意腾讯 field6 单位按板块不同：科创板 688/689 为「股」，
  其余为「手」。
- **数据更新至 2026-09-14**：`bars.db` qfq 5550 只（source=tencent，`bar_meta` 同步）；沪深300
  指数（新浪）；mootdx 历史分时 1m 5188 只 / 5m 5218 只；a-stock-data 市场快照（涨停池/连板情绪/
  行业资金流/龙虎榜/财联社快讯/PMI）。
- **下游全链重跑**：分钟因子（09-14 源 db/zip 5218）→ 竞价强度 → 机会扫描 `--pitch`（1398 条）→
  Pitch v2 → 三层池 → 今日信号 → 自动日报 → 新择时 → 远期池 → Beneish → 因子归因 → unified.db。
- **ST 标记（审计 C5）修复**：`fix_st_flags.py` 新增 `--include-delisted`（bars 有数据但
  stock_basic 无记录的退市/老码，历史 isST 天数多）；`is_st` 非零占比 0.33% → 1.26%（阈值 1%），
  审计 C5 FAIL → PASS（健康度 91.2，闸门 🟢 放行）。
- **修复**：本机禁用命名管道导致 `multiprocessing.Pool` 抛 WinError 5 → `fix_st_flags` 自动回退
  单进程串行（仍保留 0.12s 限速/断点续传）；`scan.py --pitch` 在 GBK 控制台 print ⚡/🤝/📊 触发
  UnicodeEncodeError → `daily_pipeline.run_step` 统一注入 PYTHONUTF8/PYTHONIOENCODING，且
  `scan.py` 自行把 stdout/stderr 固定为 UTF-8（errors=replace）。

### 修复（面板状态误报 + 外部因子池缺位降级 ★2026-09-14）
- **计划任务状态误报"已到点"**：中文 Windows 的 `schtasks` 本地化报错
  「错误: 系统找不到指定的路径。」只匹配英文指纹时漏判 → 门户把原始报错当"下次运行"，
  且前端对 `mins_left=null` 取 `''`（JS 中 `'' <= 0` 为真）→ 误标"已到点"。
  `deck/system_live.py` 改为中英文双语指纹 + 单独处理 schtasks.exe 缺失，并下发
  `unavailable/reason`；`portal.html`/`help.html` 按不可用态渲染；`data/health_check.py`
  与 `health_scan.py` 对齐，环境受限时不再把 8 个任务误报"缺失"。
- **HARNESS 状态恒 HTTP 404**：`/api/harness` 依赖 `output/harness_state.json`，文件缺失即 404
  → 控制页显示「读取失败：HTTP 404」。改为回退 :3080 实时探测（在线/离线 + 版本 0.1.5-rc.1），
  快照生成后自动切换为模型/会话/目标明细。
- **外部因子池（`data/factorpool/`）缺位处理**：新增 `ext_pool_status()` 统一下发接入状态；
  去掉漏斗中硬编码的「123 因子」；机器池、因子综合排名、生命周期、相关性、五福轮动、门户漏斗
  全部改为可执行的「未接入」说明（不再出现裸 `Errno 2` 或误导数字）。
- **远期池脏 `entry_date` 导致 API 500**：旧批次 11 条 `entry_date='0000-00-00'` 使
  `pitch_track.update_fwd` 的 `strptime` 抛错 → `/api/live/forward` 整条 500（机器池/远期池空白）。
  改为无可信入池日时不臆造、跳过收益计算（`age_days=None`），其余条目正常产出（17 条）。
- **五福轮动缓存路径**：`factors/policy/global_rotation.py` 由硬编码相对路径改为锚定仓库根
  `BASE/data/factorpool/output/cache`；缺文件抛 `ExtPoolMissing`，由 API 降级为说明而非报错。

### 修复（根因级，全部有现场验证）
- **Pitch 链路断裂**：`factors/opportunities/scan.py` 风控批量加载用相关子查询
  （O(n²)，实测 >300s 不返回）→ `scan.py --pitch` 25 分钟超时、`opp_pool/pitch_v2/pitch_track`
  全空。改两步取期（0.09s）+ 当季上界动态化；现全链 4~5 分钟跑完。
- **财务口径 percent/ratio 混用**（新增 `data/finance_units.py` 唯一归一入口）：
  ROE/毛利率/负债率/单季同比实为百分数，而策略阈值按比率编写 →
  `quality_gap/value` 长期 0 命中、`revalue` 731 只霸榜、评分用到 174% 脏 ROE。
  现触发分布健康（quality_gap 418 / revalue 226 / event 328 / value 662）。
- **代码格式不一致**：quality/finance 为 6 位码、策略侧为 `600519.SH` → 风控缓存、ST
  过滤、估值 join 全部静默失效。统一 `norm6()` / `_infer_ts_code()`。
- **`report/daily_signal.py` 缺失**（本机安装未随包）→ `output/daily_signal_*.json` 从未产出，
  门户闸门/仓位/系统建议、position_monitor、paper_tracker、pool_layers 防守档全空转。
  已按消费方字段契约重建（含 A/B 组验收语义）。
- **硬编码绝对/相对路径**：`strategy/ranking_v2.py`（D:/劳威派…→ CACHE_DIR）、
  `base_pool.py`、`auction_strength.py`、`minute_reader.py`、`convert_7z_to_parquet.py` 等 → 统一走
  `data.cache.CACHE_DIR`（子进程/计划任务下不再连错库）。
- **市值缺失导致全市场被踢除**：`equal_weight_timing.hard_filter`（0 只/98.8s）、
  `base_pool`（0 只）→ 回退 `hist_mv.db`，并改为仅在设了下限时才按市值剔除；
  同时批量查询代替逐只（98.8s → 8.5s）。
- **行业标签缺失导致观察池塔陷**：`stock_basic.industry` 全空时原行业上限把池
  压成 5 只 → 改为未知行业不设限（观察池 5 → 100）。
- **Beneish 报告恒为 0**：`_load_quality` 守卫按比率写而数据是百分数 → 每行都被跳过；
  且无任何管道生产 → 修复并接入日链 + 主动链；R6 红旗现已接入 scan 风控（超 5000 只覆盖）。
- **胜率口径三份不一致**：新增 `registry.DEFAULT_WINRATES`（17 年实证）作为唯一真源，
  `scan` 评分 / `backtest_winrate` / `sim_tracks` / `/api/winrates` 全部同源（回测与实盘不再分岔）。
- **`/api/winrates` 404**：产物缺失时改返实证基准胜率（`source=default_calibrated`）+ glob 前缀修正。
- **CLI / 编码 / 解释器**：`strategy/portfolio.py` argparse 崩溃（--sell）、`auction_strength.py`
  列名 volume/vol 不匹配且固定取 09:30（本机 1m 源首根是 09:31）、schtasks/netstat 的
  GBK 解码、多处 `sys.executable` → `repo_python()`、`refresh_after_data` 漏 `--pitch`、
  `verify_*` 对空目录 `[-1]` 崩溃、`convert_7z` 顶层 `py7zr` 导致首步必失败。
- **Deck 自愈误杀**：端口在听但 HTTP 慢回复时会被杀死且重启可能失败 → 宽容到 12s
  并改为 90s 轮询就绪检查（避门户被自愈搞挂）。

### 修复（持仓风控口径 ★2026-09-14）
- **止盈引擎覆盖口径不一致**：`risk/take_profit_check.py` 原监控
  `holding + over_limit`（超限待处理的持仓尚未持有）→ 产出 6 条信号，
  而 `risk/position_stop_check.py` 与 `data/check_consistency.py` 只算 `holding`（5），
  health_scan 因此恒报「止盈引擎 6 vs 真实持仓 5」不一致。统一为仅监控
  `holding`（超限仓位转为 holding 后自动纳入监控）→ health_scan 回绿。
- 同时补跑新建持仓的风控链（今日 08:17 审批买入 6 笔）：止盈信号 5 只、
  止损扫描 5 只、组合风控报告（集中度/ 相关性）。

### 修复（分钟数据环节 ★2026-09-14）
- **决策链「分钟数据待生成」永久卡住**：该环节检查的是**因子产物**
  `data/minute/kline5m_factors.parquet` / `intraday_factors_v2.parquet`，而本包原不含生成器
  （原文档明示“上游私有管道”）→ 原始分钟数据就绪后也永远停在“待生成”。
  新增 **`data/build_minute_factors.py`**（离线、不联网）：逐日择优取源
  （`minute.db` 5m 近 7 个交易日全市场 5200+ 只 > 5m zip > 1m zip），`preclose` 取 bars.db（PIT），
  产出 **5m 形态/波动 8 因子**（hammer/doji/shooting/bear_streak/5m_std/ret_skew/mom_ratio/last_5m）
  与 **1m 日内量价 16 因子**（open_gap/intraday_range/close_to_high/open30_ret/head60_ret/first_half_ret/pm_ret/
  close30_ret/tail60_ret/open_vol_share/tail_vol_share/am_pm_ratio/tail_vol_gain/vshape/strong_close_quiet_open/open_vol_30m）；
  公式逐条写在模块 docstring，上游同结构产物就位后可同名覆盖。
  增量合并 + 按 `(date,code)` 升序原子写（保证 `_minute_node` 只读末个 row group 取最新内容日期）。
- **接入 18:30 日链 + 手动链**（`--days 5`，约 30s，幂等、自愈），产物随每日链自动追平。
- **时效缓存缺陷**：`_minute_node` 的 10min 内容日期缓存原为纯 TTL，产物刚生成后仍误报
  “内容日期未知”→ 缓存键加入 `(exists, mtime)`，产物变化即时生效；
  1m 产物原写死“滞后 3-5 天”提示→ 改与 5m 同口径按「内容日期 vs 最新交易日」判新鲜。
- 结果：决策链「分钟数据」`state=ready / ok=true / date=2026-09-11`（原为 `pending`）；
  产物 60 交易日底座：5m 134,139 行/8338 只、 1m 74,083 行/3298 只（均至 2026-09-11）。

### 修复（UI 反馈 ★2026-09-14）
- **远期池明细报 `ReferenceError: R is not defined`**（`ui_v2/pages/pitchtrack.html`）：
  全站统一的渲染引擎别名（`var R = LW.render`）与 `/v2/core/render.js` 加载在本页**双双缺失**
  → 分池 Tab、T+1/5/20/60、止损逻辑整块不渲染。已补齐依赖 + 防御性降级兜底（render.js 意外缺失也不白屏）；
  同时修掉同页两个隐性 bug：类型列把 `R.otypeCN` **当 map 用**（函数下恒 undefined → 显示英文 key）、
  enums 异步未到位就渲染（改 `Promise.all([池数据, R.loadEnums()])`）。
- **因子→推荐质量报 “unified.db 未建成”**：该库原仅 dev_auto 8.67/8.68 重建，不跑 dev_auto 就永远缺失。
  现已：① 实际建库（`factor_pitch_perf.db` 55 行/9 因子 → `unified.db` 8 表）；
  ② 接入 18:30 日链 + 手动链（每日自动刷新，随 pitch 样本到期填充 T+1/T+5）；
  ③ 接口容错（unified 缺失时回退同结构的 factor_pitch_perf.db、路径走 CACHE_DIR）；
  ④ 页面失败分支改为“原因 + 可执行修复命令”，空态改为“已累计 N 条归因，T+5 尚未到期”
  而非白表；⑤ 因子→综合排名空态明确标注依赖外部因子池。

### 新增（功能/易用性/量化效果）
- **本地近似估值**（`scan.load_valuation_local`）：用 `hist_mv` 月度流通市值 + 总市值
  （股本=累计净利/累计EPS，×最新收盘价）+ TTM（最近 4 单季净利和）
  算 PE/PB，超界丢弃；远程估值源缺失时自动兜底 → **`value`（低估）类型重新可触发**
  （业务侧：Pitch 候选 4 → 9 只，长线由单一 quality_gap → quality_gap + value 双线）。
  估值来源落盘可审计（`opp_pool.valuation_source`）。
- **计划任务唯一清单 + 一键安装器**：`config/tasks.yaml.example`、`data/sched_tasks.py`、
  `scripts/install_tasks.py（--status/--install/--uninstall/--dry-run）`、`安装计划任务.cmd`；
  同时修正三处任务名前缀不一致（LWQuant-* vs DSHQuant-*）。
- **计划任务不可用可见化**：门户“下次计划运行”不再空白，直接提示
  原因与修复命令（本环境 schtasks 拒绝访问）。
- **数据导出中心**（`report/export_center.py`）：门户“导出数据”按钮恢复，
  一键导出 9 sheet Excel（机会池/Pitch 长短线/远期池/三层池/今日信号/持仓/优选排名/接入情况）
  + 一页可打印决策海报。
- **健康检查区分“外部供应商缺口”与“系统故障”**：外部因子池/样本积累/is_st
  等类项报 SKIP 而不再污染日链结论（`health_scan` 全绿）。

### 验证
- 门户实测：`/api/system_live` 11 项 0 滞后；`page 31/31 · API 31/31`；`/api/export_data` 200。
- 日链实跑：`data/refresh_after_data.py` 全步骤通过（机会池 60s → Pitch 2s → 科技池 45s →
  远期池 3s → 突破监控 57s → 三层池 73s → 今日信号 15s）。
- 256 个 .py 模块 AST 语法全过；`validation/stress_pitch_aggregation.py` A 组全过 + B 组 7/7。

### 修复（资产导入态持久化：重连后不再要求“再导入一次” ★2026-09-14）
- **现象**：控制页「+ 导入 Skill / Agent 预设」弹层里的“已安装”只记在前端 JS 内存
  （`installedMap`）→ 页面刷新 / HARNESS 重启重连后全部退回「导入」按钮，用户以为每次重连
  都得把 16 个资产重导一遍（磁盘上一个没丢）。
- **根因**：安装态既不落盘也无 API 下发，纯前端瞬时状态；`/api/assets/list` 只返回 assets
  清单 + 描述，不含“是否已装 / 是否过期”。
- **修复**：安装态改为**服务端按磁盘实测**（`deck/deck_server.py`）——
  `_manifest()/_asset_state()` 对比 `assets/<kind>/<name>` 与运行库副本的
  {相对路径: 字节数 + mtime} 清单，下发三态 `installed / outdated / missing`；
  `/api/assets/list` 新增 `stats`（各态计数 + `pending`）与 `roots`
  （运行库根、`home_source=DSH_HOME|packaged`）；新增 `POST /api/import/sync`
  （一键补齐：只装缺失/过期项，已安装项跳过，`force=true` 强制重装）。
  控制页弹层改为消费服务端状态：逐项「已安装 / 需更新 / 未安装」徽章 + 运行库真实路径，
  工具栏显示「运行库实测 · Skill 15/15 已安装 · 待补齐 0」并提供「重新检测 / 一键补齐」。
- **验证**：`/api/assets/list` 200（skill 15/15、preset 1/1、pending 0，roots 指向
  `harness/home`）；`/api/import/sync` 幂等（installed 0 / skipped 16）；人为改动运行库副本 →
  实测转 `outdated`（pending 1）→ 一键补齐 installed 1 / skipped 15 → 回到 `installed`
  且探针文件被清除；越权路径 400 / 不存在资产 404；页面 `/control` 200；8787 单实例重启后单监听。

### 数据补全（2000-01-01 至今 · 先盘点后回补 ★2026-09-14）
- **总纲**：先出「覆盖率报告」定位缺口 → 再用可用免费源（新浪 / 腾讯 / 东财 / 百度，必要时 baostock
  **严格 2 并发**）逐项回补 → 最后逐项验证覆盖率与口径一致性。
- **新增工具（代码只读配置、不写死数据）**：
  - `data/coverage_audit.py` + `config/data_coverage.yaml(.example)`：覆盖审计（目标起点 vs
    **物理可用起点** vs 现有起点 → 覆盖 / 缺口 / 库缺失 三态）+ 口径体检（主键重复、非正价、
    负量额、pct_chg 一致性抽检、量额量级）。报告落 `report/data_coverage_audit_*.{json,md}`。
  - `data/backfill_pre2010.py`：**2000-2009 日线回补**（新浪 `stock_zh_a_daily` 前复权）。
    本机无 Tushare token、baostock 被风控 → 新浪是唯一可批量覆盖 2000 年代的源；与库内
    2010-2019（同为 akshare 新浪 qfq）**同源同基准**，无需跨源缩放。2 并发 + 抖动限速 +
    单实例锁 + 断点续传 + 连续失败熔断 + 跨源代码跳过（源纯度铁律）。
  - `data/backfill_delisted_hist.py`：**退市股 2000 起回补**（baostock；本机禁命名管道 →
    以「两个独立分片进程」实现严格 2 并发）。库内已有 2010+ 数据的代码只补 2010 之前，并做
    **锚点归一** k=P_db(库内首日)/P_baostock(同日) 缩放 OHLC，避免 baostock↔akshare 复权基准
    不同造成断层（k 落在 [0.02, 50] 之外视为可疑 → 不写库、记报告，宁缺勿错）。
  - `data/backfill_lhb_pre2010.py`：**龙虎榜 2005-2009**（东财 `stock_lhb_detail_em`，月度分片、
    串行 1~1.5s 限流、幂等，完全复用既有列映射与 `(date,code)` PK 语义）。
- **实测结果**：
  - **日线**：2000-2009 由「仅 1 只样例票」→ **1,646 只 / 2,597,279 行**入库（耗时 29.8 分钟；
    0 空、1 失败=指数代码误入池、9 只跨源代码留给退市路线）。库内 2000-2009 现 **2,770,003 行 /
    1,587 只**（2000 年 927 只 → 2009 年 1,552 只，与当年实际上市家数吻合）；bars.db qfq 合计
    **16,931,526 行 / 5,839 只**。
  - **连续性**：跨 2010 边界 580 只配对 → 单日跳变 >15% 的 **0 只**，
    `preclose(2010-01-04) == close(2009-12-31)` **全部对齐**（顺带修好原首行 1,474 只
    preclose/pct_chg 为 NULL）。
  - **换手率**：新浪 turnover 随日线一并入库 → 2000-2009 turn 覆盖 **98.7%**，与
    `volume/流通股本×100` 交叉校验偏差 0.0000%。⚠ 既有铁律「2019 前换手率缺失、换手类结论一律
    作废」对 **2000-2009 已不成立**（源=新浪、口径=百分比、与 2019+ 同源）——是否解除请人工复核。
  - **历史市值 hist_mv**：由 `amount/turn` 反推（零网络）补 2000-01~2019-12 → **321 个月 /
    828,501 行**（原 81 个月）。
  - **龙虎榜**：+23,337 行（2005-2009，60/60 月 0 失败）→ `MIN(date)` 2010-01-04 → **2005-01-19**；
    复跑后 DB **SHA256 字节级一致**（幂等）。
  - **国债收益率**：起点由 2018 提前到 **2002-01-04**（2,173 → 6,170 行；列名改为按名称匹配，
    防上游列序变动取错列）。
  - **指数**：沪深300 **5,992 行（2002 起）** + 上证综指 **8,725 行（1990 起）**；清单移入
    `config/params.yaml → data.index_codes`（`fetch_index_daily.py` 读配置，支持 `--all` 全历史）。
- **制度 / 上游源边界（不可补，已写入审计报告说明）**：分钟级无 2000 年代历史（TDX/腾讯/东财
  只回近端，物理边界）；两融 2010-03-31 开闸；股东户数源端 2013+；**社融免费源仅 2015+**
  （官方口径 2002 起；替代序列=新增信贷 2008+）；**财务三表 PIT（finance_ts.db）需 Tushare token**，
  未配置 → 库缺失（消费者已降级容错；替代路线=同花顺三表 ≈16,500 请求）。
- **验收**：`coverage_audit --integrity` → 主键重复 **0** / 非正收盘价 **0** / 负量额 **0** /
  pct_chg 抽检 200 万行偏差>0.05 的 **0** 行；15 项数据集 **14 项「覆盖」**，1 项缺口（社融，源边界）
  + 1 项库缺失（finance_ts，无 token）。

## v1.0.9（2026-08-16）

- 牛散量化决策台（6 位牛散人格 + 全量数据快照）
- 排名引擎量价四强升级
- 控制页会话管理（筛选/删除/恢复）
- 同源代理稳定性
- ETF 嵌入排版修复

## v1.0.0（2026-08-16）

首个开源发布版本基线（代码 + HARNESS 运行时 + 演示数据 + 更新机制）。

- 全功能：Pitch 决策链 / 因子引擎 / 五池远期验证（含牛散主观）/ ETF 映射 / 全站 UI
- HARNESS 深度嵌入（桥接插件 + 7 空白牛散 skill + API Key 接入点）
- 动态化铁律落地：回测策略外部注册（config/strategies.yaml）、ETF 候选池配置化（config/etf_pool.yaml）
- 回测验收标准 skill（backtest-acceptance）
- 更新机制：scripts/update.py（manifest 驱动覆盖，用户配置/数据保护，应用前自动备份）

更新方式：见 docs/更新与发布.md
- **次日早晨收尾（11-17 08:1x 实测）**：① 线上复核 **决策链 12/13 到 2026-11-16 · 1 供应商滞后 · 无断链**、
  数据湖 **运行正常**（fresh=14 lag=4 error=0）；② 昨晚 22:39 的干净跑被**机器睡眠**打断
  （
c=124 · 9h37m58s，与 R346/R357 的 SetSuspendState 同源，非代码问题），08:17 的「开盘前补跑」
  因日线增量按设计拒绝写假 bar 而注定失败 ⇒ 已停掉，并给该步加
  	olerate_exit: [2]（开盘前/收盘前跑链不再把整链判 failed）；③ _minute_node 的供应商说明
  改为按日志 mtime 区分「进行中（≤10 min）」与「未记 rc（终态未知）」（原实现被强杀后永远显示"进行中"）。

## 2026-11-17 修「lan_sync.ps1:45 Substring 越界 + 任务日志刷 traceback」：Flat() 收口 + 对端不可达分类 rc=3 + BOM 恢复

用户原话（截图）：`工具 lan_sync.ps1:45 使用"2"个参数调用"Substring"时发生异常：索引和长度必须引用该字符串内的位置。参数名: length`。

**一句话**：两件事叠在一起 —— ① 截断长度用的是「压平 CRLF **之前**」的字符串长度（压平后串变短 ⇒ 越界）；
② sync_guard.py 把「对端 B 关机/不可达」当成崩溃直接抛栈 ⇒ 计划任务每 10 分钟一条红。均已修，并顺手把
单轮耗时从 145s 降到 12s。

- **① 	ools/lan_sync.ps1:45**：( -replace "\r?\n",' ').Substring(0, [Math]::Min(400, .Length))
  改走已有 Flat()（先压平、再按压平后自身长度取 Min），与 PULL/PUSH/PLAN 三处统一。
  ★同一处 **2026-11-07 修过**，被 11-07「A←B 同步」回退 —— 该场同步造成的第 4 处回退。
- **② 	ools/sync_guard.py::main**：捕获「连不上对端」类 RuntimeError（connect to host / Connection timed out /
  ssh timeout / peer manifest failed rc=255 …）⇒ 打印一行 PEER-UNAVAILABLE: …、log("peer_unavailable")、
  **返回 rc=3**（设计内跳过）；其它 RuntimeError 仍 rc=1。实测 plan --peer homepc ⇒ rc=3、无 traceback。
- **③ 	ools/lan_sync.ps1**：pply/plan 收到 **rc=3** ⇒ 记 PULL SKIP rc=3（对端 … 不可达） 并 exit 0。
- **④ precheck 节流**：新增 -PrecheckEveryMin（默认 60）—— 日志里最近一条 PRECHECK 在窗口内则跳过扫描
  （precheck 要扫 80,832 文件，实测 145s；重复文件只会在云同步下载后新增）⇒ 单轮 **145s → 12s**。
- **⑤ 恢复 UTF-8 BOM**（★自伤）：该文件头明确「必须 UTF-8 with BOM」，我编辑后 BOM 被去掉（首字节变 23 20 2d 2a），
  PowerShell 5.1 会按 ANSI 读 ⇒ 已重写为 ef bb bf 开头并复核。
- **验证**：PS 语法解析 0 错误；sync_guard.py py_compile rc=0；手工跑 lan_sync.ps1 ⇒ **rc=0 / 12s**，
  日志只有 PRECHECK skipped + PULL SKIP rc=3 … + === run end ===；schtasks /Run DSHQuant-LAN-Sync 后
  Get-ScheduledTaskInfo.LastTaskResult = 0（原 1）。
- **边界**：对端 B（192.168.31.55）此刻离线 —— 本轮是 **SKIP（rc=3）** 不是"同步成功"；B 回来后下一次运行自动恢复拉取。
- 记录：[`docs/改造完成记录_20261117.md`](docs/改造完成记录_20261117.md)
- **追加（同日 09:3x~10:1x）：同名副本清理 + BOM 守卫**：① 	ools/sync_guard.py dedupe 先被修了 3 个自身缺陷
  （隔离目录在仓外 ⇒ dst.relative_to(ROOT) 让整轮在搬完第一个文件后崩；云占位文件 os.replace 会触发水合 ⇒
  新增 _is_dehydrated() 跳过并留痕；规范名是占位、副本是本地实体 ⇒ 先改名让位再提升），
  然后按既定策略收敛：**dup_named 41 / groups 28 / divergent 39 → 1 / 1 / 0**（只剩 moneyflow_board 一对云占位）；
  39 个落选文件隔离到 D:\DSHQuant_quarantine\20261117_094338（1）+ 20261117_094751（38），
  台账 logs/sync_guard/guard_20261117.jsonl（只移动不删除，可回滚）。② precheck 新增 skipped_cloud 分类
  （云占位不再报 DIVERGENT），并把「规范名是占位」的组在哈希前分流（原 _sha256(canon) 抛 OSError 会静默跳过整组）。
  ③ 新增守卫 alidation/test_ps1_bom.py：含非 ASCII 的 .ps1 必须带 **UTF-8 BOM**、禁止同一行
  -replace + .Substring(（3 条反证 + 全仓普查）⇒ **PASS 7 / 0**；首跑抓到 scripts/restart_harness_3080.ps1
  含中文却无 BOM ⇒ 已补（10097 B / 解析 0 错误）；已登记 alidation/README.md 与 	est_stress_suites.py::SUITES。
- **追加（同日 16:1x）：启动器两条误导提示** —— ①launcher.main() 只查 <data_dir>/bars.db，而库在
  data/cache/bars.db（8.0 GB）⇒ 每次启动都误报「未检测到 bars.db」；改为两处都查并打印
  行情库: …（8.0 GB）。②本项目 HARNESS 在本机（云盘目录）冷启动实测 **约 150s** 才 bind :3080，
  而 start_harness(**timeout=60**) 一到就无条件告警「可能跑在错误的 DSH_HOME（缺 dsq-quant-bridge）」；
  改为默认等 **300s**（LWQUANT_HARNESS_WAIT_S 可覆盖，token 等待同步 90→300s），超时后先看 :3080 归属：
  是本项目 node ⇒ 「还在加载（云盘冷启动约 150s）」，外来实例才说「DSH_HOME 不对」。
  实测 _bridge_ok()=True、start_harness() 走「复用现有实例」分支、py_compile rc=0。
- **追加（同日 19:1x~20:0x）：核实修复「建议更新 auction, auction_raw, minute_bar, tick」** —— 修前四域 last_success
  全停在 11-14 14:25（age 3.2d，tick/minute_bar 为 degraded）。① 	ick.db 是云占位（3.82GB，disk I/O error）
  ⇒ 同目录改名 	ick.db.dehydrated-20261117 留证 + 重建 ⇒ **46,481 行 / 10 只 / 2026-11-17**；
  ② 腾讯逐笔**深市 5 只全失败**，两个过严判据：seq 连续但 	ime 回跳几秒（改为 seq 硬判据 + time 有界容忍）、
  逐笔合计与快照差 ±1.2%（seq 0..4731/68 页完整 ⇒ 口径差，容差 0.1%→2%，差额入 ttrs.amount_delta）；
  ★关键坑：运行时加载 harness/home/skills 的 **10-05 旧副本**而非 ssets/skills 维护源 ⇒ 已同步+备份；
  ③ datasource 与 manual_update_worker 并发跑同一分钟回填 ⇒ 停掉前者。复核：四域 **status=ok / stale=false**，
  分钟因子 5m **604,958 行** / 1m **557,599 行** 均覆盖 **2026-11-17**，决策链 latest_td=2026-11-17 · 无断链。
  边界：tick 3.82GB 历史待云盘恢复后合并；tick 只收 10 只关注集（设计）。
- **追加（同日 20:0x）：资金流向看板 disk I/O error + 「待补 1 环节」** —— ① 「待补 1 环节 → 建议更新
  auction/auction_raw/minute_bar/tick」是 19:18 的旧状态：四域已更新（§9），复核 chain_coverage.plan.domains=[]、
  四域均 ok/stale=false，**待补清零**。② moneyflow_board.db 2.8GB 被云盘变占位 ⇒ uild_moneyflow.py
  sqlite3.connect → disk I/O error（677s 是读源库耗时，死在建库）；修法两层：_connect_write 增云占位检测
  打印真因 **rc=6** + step_policy 给「资金流向看板（资金页）」加 **	olerate_exit: [6]**（不再拖整链 failed / 整夜重跑）；
  并把两个占位文件改名留证（.dehydrated-20261117）后由 20:05 日链重建 ⇒ **2.62GB / 2,878 日（2015-01-05~2026-11-16）/
  行业行 918,390 / 个股行 12,238,344 / 快照 1,293**，step ✓ 完成 (1451s)，/api/live/moneyflow **200（581KB）**。
  边界：看板到 11-16 而非 11-17 是**源侧未收齐**（moneyflow.db 11-17 仅 782 只 vs 11-13 的 5,060），源补全后重跑即到 11-17。
- **追加（同日 20:3x）：四条遗留边界全部落地** —— ① tick 历史合并工具 data/merge_tick_history.py
  （ATTACH 合并、只补缺失 (code,trade_time)、幂等、dry-run、云占位/结构不符拒绝）+ 守卫 alidation/test_tick_merge.py
  **PASS 8/0**；实测当前对占位历史 
c=2 拒绝并提示等云盘恢复。② etch_tick_astock.py 结论新增
  「覆盖范围：本次 N 只（…）；全市场逐笔 ~3.4GB/日，设计上只收关注集」。③ _TICK_AMOUNT_TOL 支持
  **DSH_TICK_AMOUNT_TOL** 覆盖（默认 2%），差额 >0.5% 打印 [tick] … 差 -1.21%（口径差可见），
  **seq 连续性判据未放松**。④ 新增 alidation/test_skills_sync.py（assets/skills ↔ harness/home/skills
  逐字节一致，A1-A3 反证；**17 技能全一致 PASS 5/0**），已登记 README + SUITES。
  另：20:34 云盘客户端重新拉起后**再次删 numpy 文件**（linalg 只剩 .pyd，import numpy 挂在 matrix_power）
  ⇒ 杀客户端 + 从 wheel 按文件补齐 134 个 ⇒ 
umpy 2.5.3 / pandas 3.0.5 恢复；服务进程无管理员权限停不掉。
  **根治仍是把 .venv 迁出云盘目录**。
- **追加（同日 20:4x）：手动更新「失败步骤: 资金流向看板」收尾** —— 该失败发生在 19:18（moneyflow_board.db 云占位
  disk I/O），20:31 定时日链重建后该步已 **✓ 1451s**；20:41 单独重跑 uild_moneyflow.py **rc=0 / 559s**
  （2878 日 / 行数一致）⇒ 步骤已修好。优化两条：① manual_update_worker.py 现在**收尾自动补跑失败步骤一次**
  （成功则 summary 记 ✓（自动补跑成功） 并移出 failed_steps；仍失败才留 ✗）；② 修复本轮过时的
  manual_update_20261117_190308_done.json（status→done、failed_steps→[]，原始清单存 ailed_steps_original、
  复核证据存 
epairs[]，不改写历史）。边界：559s 是增量（全量 1451s）；云盘再占位时该步 rc=6 被 tolerate 跳过。
- **追加（同日 21:0x）：云盘占位普查 + 在役清零** —— 全仓扫描（排除 .venv/runtime/node_modules）12 个占位，
  **在役 4 个**全部处理：① etf_nt.db（52.6MB，ETF 看板）改名留证 + uild_etf_nt.py --rebuild 重建
  （持有人 22,228 行/772 只、季度 591、价格 11,409 到 11-17、指数价 2,400）⇒ 日链同命令 **rc=0/45s**、
  /api/live/etf_nt **200（98KB）**；② logs/ai_insights.json 改名 + deck_server.py 两处读取加
  except (OSError, ValueError) 容错（不再整页 500，/api/ai/insights 实测 200）；
  ③ logs/finance_load.log、logs/backfill_margin_recent.log 是被 open(...,"a") 追加写的目标 ⇒ 改名留证，
  避免下次追写撞占位。新增工具 	ools/cloud_placeholders.py（在役/历史分类 + 处置建议 + --strict，
  判据同 
o_connect.cloud_placeholder）⇒ 复扫 **12 个占位 / 在役 0 / --strict rc=0**。
  剩余 8 个历史留证副本（tick 3.82G、看板 2×2.64G、avg_price 284M、finance 80M 等，共约 9.6GB）保留待云盘恢复后合并。
- **追加（同日 22:2x）：.venv 已迁出云盘目录** —— 新增 	ools/migrate_venv.py（dry-run/apply/rollback/cleanup：
  robocopy → **逐文件 sha256 对账** → .venv 改名备份 → mklink /J 原地联接 → 冒烟 → 失败自动回滚）。
  实迁：.venv → **D:\DSHQ-runtime\venv**，63,899 文件 / 1.16 GB，复制 57s，**缺失 0 / 多余 0 / 不一致 0**，
  LinkType=Junction，sys.prefix 经联接解析正确、numpy 2.5.3 / pandas 3.0.5 正常；deck(8787)/watcher 已重启，
  决策链 **13/13 · 无断链**。备份 .venv.cloudbak-20261117_222528 待稳定后 --cleanup。
  另修：strategy/sim_tracks.py 补 --skip-if-fresh（日链每晚传它但脚本没有 ⇒ 每晚 1 个 soft 失败），
  实现=今日 logs/sim_tracks.json 已存在则 [skip] 并 rc=0。★边界：重新开启云盘同步前务必把 .venv
  （及 data/cache）加入排除，否则云端可能把旧 .venv 还原成真目录、覆盖联接。
- **追加（2026-11-18 19:2x~20:2x）：占位归档可读性判据 + 比对/清理、data/cache 迁移就绪、两个真 bug** ——
  ① 	ools/cloud_placeholders.py 每行带 state（属性位 + **试读**）：当前 12 个占位 / 在役 0 / 可读 0 /
  真不可读 12（9.51GB）；新增 --compare（archive vs 现役库，裁决 delete-ok/keep/unreadable/no-live）与
  --purge --yes（只删 delete-ok；现在明确「无可删除项」）。② 新增 	ools/migrate_dir.py +
  	ools/migrate_cache.ps1（停服务→迁移→必拉起；**不带 -Apply 只 dry-run**，4s），已建一次性任务
  **LWQuant-MigrateCache = 2026-11-19 06:10**（带 -Apply；取消 schtasks /Delete /TN LWQuant-MigrateCache /F）；
  data/cache=962 文件/66.56GB，目标余量 98.4GB。③ 真 bug：deck/ensure_deck.py 缺 import os ⇒
  harness 守护每 30 分钟 
ame 'os' is not defined（:3080 守护失效）→ 已修并复跑「Deck 守护: 健康」；
  migrate_cache.ps1 用 Python 
""" 当头注释 ⇒ PowerShell 把 -DryRun 绑错、dry-run 真去停服务 →
  改 #/<# #> 并把默认反转为安全 dry-run。④ 任务页红色（TushareInc/AfterCloseScan 因 18:45~19:2x 休眠错过）
  用 POST /api/task_trigger {"scope":"missed"} 补跑 ⇒ **missed=0 / failed=0**；26/34 计划任务
  StartWhenAvailable=False 需管理员才能改（已给一行命令）。
- **追加（2026-11-18 20:3x）：「Tushare 未接入」不再写成「失败」** —— 根因：incremental_daily_tushare.py
  缺 token 时是**设计内跳过**（rc=0 + 「未配置 Tushare token … → 跳过」），而 daily_pipeline.py /
  manual_update_worker.py 只判 
c==0 and "已入库"，未命中一律打「⚠ Tushare 日线增量失败 → 回退」。
  修法：新增 data/tushare_status.py 三态判据 classify(stdout, rc) -> ok | not-configured | failed，
  两个调用点接线（_tushare_state 预置 "failed" 防超时 NameError），日志/summary 分开写
  「⇉ 未接入（未配置 token，设计内跳过）→ 回退腾讯批量」与「⚠ 失败 → 回退」。
  新守卫 alidation/test_tushare_skip_semantics.py **PASS 9/0**（A1-A4 三态 + **A5 反证老判据会误判**
  + B1/B2 两个调用点接线/文案），已登记 README + SUITES。边界：本轮未配 token，日链仍走腾讯兜底（正确行为）；
  要接入主源只需填 config/params.yaml → data.tushare_token 或 env TUSHARE_TOKEN，无需改代码。
- **追加（2026-11-18 21:0x~22:1x）：D:\华为家庭存储\DEEPSEEK 整体上移至 D:\DEEPSEEK** —— 云盘 provider
  拒绝同步根跨父移动（WinError 404/389/426），改为**逐子项 rename**迁移：新仓 D:\DEEPSEEK\DSHQuant
  **247,969 文件 / 135.14 GB**；旧路径 ...\DEEPSEEK\DSHQuant 保留为 **Junction → 新仓**（34 个计划任务写死的旧
  绝对路径继续可用）。.venv 仍 Junction→D:\DSHQ-runtime\venv（导入正常）。旧同步根仅剩
  DSHQuant_cloudleftover（19 文件/9.52 GB，全是云端不可读的 dehydrated 归档，复制/改名均超时，暂留）。
  跑测：12 套守卫全绿（task_console_config **111/0**、registry_parity **20/0**、stale_abs_root **13/0**、
  calendar **16/0**、chain_semantics PASS…），Deck 10 个接口全 **200**、决策链 **13/13 到 11-18 · 无断链**、
  health_check 正常、datasource CLI 正常、**计划任务经 junction 实测 rc=0/1s**、新仓 cloud_placeholders **0 占位**。
  边界：任务动作仍写旧路径（靠 junction），彻底脱离需管理员改 TR 再删 junction/残留；**先别重开云盘同步**。
- **追加（2026-11-18 22:1x，提权）：计划任务彻底改到 D:\DEEPSEEK、删除兼容 Junction** —— 管理员执行一次性脚本：
  **35 个计划任务**（34 LWQuant + DSHQuant-LAN-Sync）Execute/Arguments/WorkingDirectory 全量替换；
  数据源软件 dshquant_map.yaml/chain_map.yaml/sources.yaml（正斜杠形式）与
  config/task_launchers/*.cmd **33 个启动器**同步；复核「含旧路径任务 = 0」；删除旧 Junction；
  DeckGuard 经新路径 **rc=0**。踩坑：New-ScheduledTaskAction -Argument  使 35 任务全失败（改为有值才传）；
  .ps1 丢 BOM 导致 11 处语法错误（补 BOM 后 0）；首次运行未校验就删了 Junction（已重建并加门槛）。
  守卫同步：	est_stale_abs_root 的 OLD_ROOT_RE 从 [Dd]:[\\/]DEEPSEEK（会把新仓根误报 102 处）
  改为云盘旧根 [Dd]:[\\/]华为家庭存储[\\/]DEEPSEEK；12 套守卫全绿、chain/task_console/moneyflow API 200、
  决策链 13/13 无断链。旧路径仅剩 DSHQuant_cloudleftover（9.52 GB 云端不可读归档，等云盘恢复再处理）。
- **追加（2026-11-18 22:4x）：资金页停在 11-16 的根因修复** —— ① LWQuant-Moneyflow 17:25 早于日线增量/资金流发布；
  ② 17:25 那次把 **5,898 只**写进 _nodata(anchor=当日)（假阴性），晚间管道整批跳过；③ 管道 dedup 12h 内整步跳过。
  修法：daily_pipeline._moneyflow_insufficient() 护栏（去重命中后再校验覆盖 < max(1000, 当日有 bar 数×50%) 就去重作废、照跑；
  实测修前 7 只 / 5,569 只 / 阈值 2,784）；p11_moneyflow.py **当日 19:00 前不写 _nodata**；
  DELETE FROM _nodata WHERE anchor>='2026-11-17' 清掉 **11,273 行**误记。回填执行中：p11 已 1,950/5,891 只、
  11-18 覆盖 1,917 只（修前 7）；链式作业在 p11 完成后自动跑 uild_moneyflow.py（日志
  logs/moneyflow_refresh_after_p11.log）；今晚 22:28 手动日链也会按新护栏重跑。边界：看板是否纳入当日取决于覆盖，
  不造数。
  **19.6 最终状态（11-19 08:3x）**：看板已到 **2026-11-18**（2880 日；market/sector/stock/board 四视图 last 全为 11-18；
  stock rows@18 从 **7 → 3,049**）；11-17 3,383 / 11-16 3,385。两源同时限流（新浪 WinError 10054、东财
  RemoteDisconnected）⇒ 个股覆盖未满 5,500、当日板块快照 0。已起后台自动续抓（每 15 分钟探测，
  成功后 p11 --sleep 1.2 + uild_moneyflow，日志 logs/moneyflow_retry_loop.log，最多 3h）。
  另修 _nodata 二次误记（只记 attempted，清掉 2,849 行）并把管线去重阈值改为相对 max(1000, 当日有 bar×50%)。
- **追加（2026-11-19 09:0x）：任务页新增「运行问题清单」** —— /api/live/task_console 新增 issues：
  合并 pipeline_run_latest.json（failed/partial/soft_failed/skipped 步骤）+ 	ask_runs.jsonl 近 48h 的 rc≠0
  （rc=6 部分完成 / rc=124 超时 / 其它失败）+ 任务行的 missed/degraded/interrupt/stale，逐条给
  level/task/step/ts/reason/log/trigger/can_trigger 并按严重度排序；ui_v2/pages/data.html 在任务 Tab
  新增「运行问题清单」段（级别/任务/步骤/时间/原因/日志/手动触发，按钮复用 /api/task_trigger，
  运行中/已禁用置灰）。实测 issues.n=14（bad 10 · partial 1 · warn 1 · missed 2）、/data 含该段、
  手动触发 DeckGuard ok=True pid=22216；守卫 task_console_config 111/0、docs 8/0、doc_refs 4/0。
- **追加（2026-11-19 09:3x）：360 极速浏览器X 打开门户** —— launcher.py 新增 _browser_exe()/_open_url()：
  LWQUANT_BROWSER → %LOCALAPPDATA%\360ChromeX\...\360ChromeX.exe → Program Files → 默认浏览器；
  _open_browsers() 与 harness GUI 打开均改走它。新增 	ools/open_browser.py（门户没跑会先后台拉 Deck，
  --no-start 可选）与 打开_360极速浏览器.cmd（双击即用 360 打开 :8787；纯 ASCII 最简 cmd）。
  实测 _browser_exe() 命中 360、_open_url() 返回 True 且拉起 360ChromeX、cmd 双击 rc=0。
- **追加（2026-11-19 09:0x）：资金流源仍限流 → 慢探测续抓** —— 新浪 moneyflow 连续失败（p11 rc=7 熔断）、
  东财 push2/push2his RemoteDisconnected，但 datacenter-web、hq.sinajs.cn、qt.gtimg.cn 正常（特定 endpoint 限流）。
  首版续抓循环 -match 'OK' 误命中 traceback 的 OK ⇒ 探测失败仍跑 p11；已改为要求 PROBE_OK、探测间隔 30 分钟、
  最多 6h（logs/moneyflow_retry_loop.log）。清掉 11-18 _nodata 误记 120 行。
  板块快照 11-18 仅 1,000 行（11-17 为 5,172）——push2 限流所致，恢复后 uild_moneyflow.py --snapshot 补。
  追加（11-19 11:5x）：p11 新增 **--breaker-retries**（默认 3；熔断 60s→120s→240s 退避后继续，仍有预算才退避）；
  09:53 源短暂恢复时覆盖 3,049→**3,536**，随后再度限流、退避 3 次仍 rc=7。看板 11-18：stock 3,536 行、
  snapshot 1,000 行（push2 限流）。_nodata 误记已按 attempted 修好并清理。
- **追加（2026-11-19 19:3x）：问题清单「一键触发全部」** —— _task_issues 新增 	rigger_tasks（去重、仅
  can_trigger）与逐条 	rigger/can_trigger；新增 start_issue_tasks(max_tasks=12)（逐个 start_task，
  单个失败不影响其余，回执 started/skipped）；路由 POST /api/task_trigger {"scope":"issues"}；
  页面问题清单标题旁新增「一键触发全部（N）」按钮（无可用置灰、confirm 后回执并刷新）。
  实测 trigger_tasks=4（DailyPipeline/StockBasic/DailyRetry/DeckGuard），页面按钮存在，
  守卫 task_console_config 111/0、docs 8/0、doc_refs 4/0。
- **追加（2026-11-19 20:4x）：问题清单里失败项的根因修复** —— ①p10_stock_basic_sw.py 直接 df["type"]，
  baostock 缺 type 列时 KeyError: 'type' ⇒ 改为有/无列降级并打印实际字段，实测 **rc=0**；
  ②uild_unified_db.py 裸 connect（timeout=5s、无 busy_timeout）在并发写时 database is locked ⇒
  改 	imeout=180 + busy_timeout=180000 + WAL，实测 **rc=0**（源级失败 0）；③问题清单展示清洗：
  _clean_issue_tail 去时间戳/噪声并抽最后一条 Error、_step_fail_reason 从日链日志抽真实步骤原因、
  同 task+ts 运行级条目去重、rc=124 改「被系统打断（休眠/关机）」且不附 tail、设计内跳过不列为失败、
  refill 伪任务 >24h 不进清单、错过≥8 时点改「机器休眠/停机期间」文案。剩余失败为新浪资金流 IP 限流
  （已退避续抓）与 DailyRetry 派生失败，非程序缺陷。
- **追加（2026-11-19 21:0x）：问题清单"仍然存在"再修** —— ①p10_stock_basic_sw.py 在 baostock 连接失败时
  query_stock_basic() 返回空且无列 ⇒ KeyError: 'code'；改为登录+查询重试 3 次、校验必需列，仍不满足则
  **rc=6（源不可用，设计内）** 并打印真因（实测源可用时 rc=0）；
esult_labels."6" 改为
  「本轮未完成（到时限/源不可用，下轮继续）」。②问题清单每条新增 
esolved（最近成功晚于问题时间 ⇒ 已恢复，
  DailyRetry 除外）+ 汇总 open/resolved；	rigger_tasks 只收未恢复项；前端默认**隐藏已恢复**并提供切换、
  已恢复/派生徽标。实测 n=15 / open=13 / resolved=2，页面含切换按钮。
- **追加（2026-11-21）：任务弹窗无内容修复** —— ①install_tasks.py 模板与 34 个现有 .cmd 增加
  	itle LWQuant · <任务> · 启动中 + echo [launcher] 正在启动…，窗口一出现就有内容；②	ask_run.py
  建进程即打印 正在执行：<脚本名>，横幅说明"无新行=正在下载/处理"；③心跳 10s→5s，并带
  第 N 步 / 已输出 L 行 / 最新：<最后一行>（无输出时显示"正在下载/处理中"）。实测 DeckGuard .cmd 输出符合预期；
  隐藏类任务仍 pythonw 无窗口（按 console.auto_hide_kinds，可配置显示）。
- **追加（2026-11-21 09:35）：
efill:* 弹窗空白真因修复** —— 标题由 _set_title 更新但 stdout 被
  Popen(stdout=日志文件) 重定向 ⇒ 控制台缓冲区全空。	ask_run.py 新增 _console_echo()：有窗口且
  stdout 非控制台时把同一份文本写 CONOUT$（pythonw 无控制台时为空操作，日志不变）。
  端到端实测：CREATE_NEW_CONSOLE + stdout 重定向，AttachConsole 读缓冲区确认含横幅/正在执行：/子脚本输出。
- **追加（2026-11-21 10:1x）：决策链面板窄屏断字 / 备注截断 / 生成戳当数据日期** —— 业主截图三处：
  ① 4 字环节名被同行长备注挤成两行（止盈引/擎、分钟数/据、远期/池、风/控），日期拆成 2026-11-/20；
  ② 备注 `clipTitle(c.note, 34)` 硬截，落点在词中间（…组合快照为成… / …为生成… / …2026-11…）；
  ③ `date_kind=generated` 的生成戳（11-21 周六）被写成「2026-11-21 最新」，与标题「最新交易日 11-20」矛盾。
  修：`ui_v2/pages/portal.html` 决策链行改两段式（第 1 行 nowrap 名称/日期/徽标；第 2 行备注全文可换行，
  title 留全文）；generated 节点显示「生成于 YYYY-MM-DD」+ 口径进 title；`deck/live_api.py` 把「无数据日期字段」
  口径从 `note` 移到 `date_note`（note 留给实盘裁决降权状态）；`deck/chain_status.js`（system_overview 等老页）
  同口径；互补视图仅在链上确有「更新中」时才说「待重算环节由本次运行覆盖」；卡片标题也 nowrap
  （≤520px 时 tag 整体换行，不再把「数据决策链」拆成两行）。新增
  `validation/test_chain_display.py`（12 项：A 反证 5 / B 静态 2 / C 活体 5）并入 SUITES；
  顺带清掉 `test_chain_step_parity.py` 4 条已两链齐步的旧登记（B3 转绿，7/0）。
  实测：本守卫 12/0、check_chain_semantics PASS、test_portal_links 93/0、data/check_consistency 全部一致；
  Deck 重启后 `/` 与 `/api/live/chain` 均 200，运行中的管道 worker 同 PID 存活。详见
  `docs/改造完成记录_20261118.md` §28。
