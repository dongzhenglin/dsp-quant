# scripts/ 脚本总表（★自动生成，勿手改；生成器 scripts/gen_scripts_index.py）

★**用途**取自每个脚本的首行 docstring。
★**被文档引用**= 该文件名出现在**非流水的 `docs/*.md`** 或 `AGENTS.md` 里（★`docs/改造完成记录_*.md` 属流水，**不计** —— R271 修的自身污染）。
★**注意**：未被引用 **不等于** 无法发现 —— 本表已由 `AGENTS.md` 的「脚本总索引」指向，任何会话都能从这里看到全部脚本；被引用只表示某份说明/指引文档主动提到过它（更强的可发现性信号）。

**统计（生成时）**：脚本 44 个 ｜ 被文档引用 22 ｜ ★**未被引用 22**

| 脚本 | 体积 | 被文档引用 | 用途（首行 docstring） |
|---|---|---|---|
| `_bs_alive.py` | 1 KB | ★**否** | baostock 数据源存活探针（R270 补说明）。 |
| `add_bars_date_index.py` | 12 KB | ★**否** | 给 bars.db 的 daily_bar 补「date 首列」索引（可选永久修复） |
| `audit_preflight.py` | 12 KB | ★**否** | 发布前体检（把「手工发布清单」变成可执行脚本）。 |
| `bench_lp.py` | 2 KB | ★**否** | load_panel 批量读取基准测试（总指导 2026-08-10） |
| `build_astock_ca.py` | 3 KB | 是 | 为 a-stock-data skill 生成补充 CA 包（申万站点） |
| `build_breadth_cache.py` | 10 KB | 是 | 生成「市场宽度」**本地兜底**产物（修门户/择时面板 宽度 未显示值）。 |
| `build_crowding_cache.py` | 9 KB | 是 | 生成「市场拥挤度」**本地兜底**产物（修仪表「待生成」）。 |
| `build_daily_close.py` | 5 KB | ★**否** | 生成 output/daily_close.parquet（宽表：date × code 收盘）。 |
| `build_exe.py` | 6 KB | 是 | 打包 QuantDeck.exe（PyInstaller 单文件）。 |
| `build_full.py` | 4 KB | ★**否** | Windows 全环境发布包生成器（代码 + HARNESS 运行时 + 便携 Python + 便携 Node，解压即用）。 |
| `build_release.py` | 4 KB | ★**否** | 发布包生成器（Release zip：全量含 HARNESS 运行时，解压即用）。 |
| `build_sector_pool.py` | 7 KB | ★**否** | 生成「板块研究台」板块池（data/cache/sector_pool.json）。 |
| `build_sentiment_cache.py` | 12 KB | 是 | 生成「市场温度」**本地兜底**产物（修择时面板 温度 待生成）。 |
| `build_ths_sector_pool.py` | 17 KB | 是 | r"""scripts/build_ths_sector_pool.py — 生成「同花顺行业池」（data/cache/ths_sector_pool.j |
| `build_update.py` | 9 KB | 是 | 从主系统生成开源项目更新包（增量覆盖 zip，manifest 驱动）。 |
| `build_wufu_cache.py` | 19 KB | 是 | 生成「五福轮动」本地缓存（wufu_idx / wufu_etf parquet）。 |
| `check_astock_skill.py` | 6 KB | 是 | a-stock-data skill 体检（随时可跑） |
| `check_harness_gui.py` | 20 KB | ★**否** | HARNESS「完整 GUI」渲染级体检（:3080）。 |
| `cleanup_nontrading_snapshots.py` | 23 KB | 是 | 一次性清理「落在非交易日的快照分区」★2026-10-04 |
| `cleanup_wprobe_tables.py` | 7 KB | ★**否** | 清理 `DailyCache._writable()` 在生产库里留下的探针表 |
| `daily_retry.py` | 20 KB | 是 | LWQuant-DailyRetry —— 日链「没跑完」时的**自动下一轮**（★R352，2026-10-16）。 |
| `ensure_harness.py` | 9 KB | 是 | HARNESS :3080 守护：**内核版本一致性 + 完整 GUI 可用性**（桌面 app.asar 优先/随包回退）。 |
| `finding_precheck.py` | 3 KB | ★**否** | r"""scripts/finding_precheck.py — ★R130：「动手前先检索」（R129 纪律的落地工具） |
| `fix_holder_num_period.py` | 28 KB | ★**否** | 回填/修复 finance_ext.db::holder_num 的存量 `period`（F 组 · D8） |
| `gen_config_inventory.py` | 4 KB | 是 | r"""scripts/gen_config_inventory.py — 生成 config/README.md 的「配置逐份说明」表（R265 固化）。 |
| `gen_scripts_index.py` | 4 KB | 是 | r"""scripts/gen_scripts_index.py — 生成 scripts/README.md（脚本总表，R267 建；R271 排污染；R |
| `harness_kernel.py` | 16 KB | 是 | ★R371：DSH 内核解析——桌面版 `app.asar` 优先（只读 asar 头取版本，不解包）、随包 `harness/node_modules` 回退；`--json/--check/--write-state`，`DSQ_HARNESS_KERNEL=auto|desktop|bundled` 可强制。 |
| `harness_state.py` | 14 KB | 是 | 生成/刷新 output/harness_state.json（控制页「状态快照」数据源；含内核 mode/version/running_mode）。 |
| `install_tasks.py` | 47 KB | 是 | scripts/install_tasks.py \u2014\u2014 Windows \u8ba1\u5212\u4efb\u52a1\u6ce8\u |
| `normalize_code_tables.py` | 8 KB | 是 | r"""scripts/normalize_code_tables.py — 存量代码列格式归一（★2026-10-09 用户报障修复）。 |
| `periodic_checks.py` | 4 KB | ★**否** | r"""scripts/periodic_checks.py — ★R105：定期动作的**可执行入口**（把「靠人记」变成「有地方跑」） |
| `pipeline_watcher.py` | 15 KB | 是 | scripts/pipeline_watcher.py  免管理员的数据链守护（2026-09-15） |
| `provenance_check.py` | 3 KB | ★**否** | r"""scripts/provenance_check.py — ★R132：轮次「出处核查」（另起文件，避免改现有脚本的风险） |
| `prune_temp.py` | 8 KB | 是 | r"""scripts/prune_temp.py — 清理本仓工具链产生的临时目录（★R124 建；★R659 扩到「仓根」：`--root` 可重复 + `--prefix` 逗号列表 + `--move-to` 移出仓外可逆 + `_manifest.csv`） |
| `probe_finance_q3.py` | 6 KB | 是 | ★R668/R670：`finance_ext` Q3 缺口**只读勘察**（① `finance_report` Q3 覆盖 ② `sq_*` 单季口径与 `finance_ext` **全量**逐只对拍 + 不一致三分类 ③ 明细宽度）。★默认全量（`--sample 0`）：**5,534 可比 / 5,473 一致（98.90%）/ 61 不一致（A 脏值 15 ｜ B 量级差 6 ｜ C 口径差 40）** ⇒ 补 Q3 前**必须有质量闸门**（R668 的 400 抽样只看到 5 只、把「脏值」漏成了「口径小差异」） |
| `fix_finance_report_units.py` | 4 KB | 是 | ★R672：修 `finance_report` 的历史**量纲级脏值**（旧 `abs(v)>1e7` 启发式把 `[1e4,1e7)` 的「元」当「亿」⇒ 错 1e8 倍）。判据：四列中 `1e4<=|v|<1e7` 的行只可能是"元被当成亿"，÷1e8 即恢复（**实测修 122,986 行**）；默认预演、`--apply` 落库前 dump 到 `_tmp/finance_unit_fix_<ts>.json`（可乘回） |
| `probe_finance_ext_fill.py` | 5 KB | 是 | ★R673：`finance_ext` **列可用性 / 0 充数**普查（只读）。三表逐列给出**全空列**（income 24 / cashflow 3 / balance 2）、**0 充数列**（≥95% 恰好为 0，如 `oil_and_gas_assets` 99.7%）与**有效值率**（非空且≠0）——★`COUNT(col)` 的"100% 填充"是假象 |
| `fix_bar_meta_rows.py` | 5 KB | 是 | ★R683：把 `bars.db::bar_meta` 的 rows/起止日**按真实行数重算**（`put_daily_batch` 原来不维护 meta ⇒ 实测 5,109 条漂移：rows 不符 2,533 + 起止日 2,576；样例 002717.SZ none meta 2,512/实际 2,908、起止日还晚了两年）。默认预演，`--apply` 先 dump 到 `_tmp/bar_meta_fix_<ts>.json`（可还原）；`--db` 可指向副本 |
| `register_alpha191.py` | 7 KB | 是 | 把 Alpha191 因子族纳入因子库 + 产出接入用「三件套」暂存件 |
| `resource_to_akshare.py` | 4 KB | ★**否** | scripts/resource_to_akshare.py  把 source='baostock' 的代码整只改源到 AkShare |
| `retire_floor0_failures.py` | 22 KB | 是 | 因子池「门槛口径变更导致历史 ✅ 失效」的批量退役/回滚维护脚本 |
| `round_closeout_check.py` | 3 KB | ★**否** | r"""scripts/round_closeout_check.py — ★R119：轮次收尾自检（防 R116/R117 那类「改了没归档 / 报告引用 |
| `round_slot.py` | 3 KB | ★**否** | r"""scripts/round_slot.py — ★R162：轮次编号「占用检查」（并行会话共用编号时防撞车） |
| `snapshot_sweep.py` | 5 KB | ★**否** | r"""scripts/snapshot_sweep.py — ★R165 建、★R170 增「同域第二源交叉」 |
| `sync_skills.py` | 5 KB | ★**否** | 技能副本同步器：**用户级 `.dsh/skills` 为上游**，仓内两份为镜像。 |
| `update.py` | 7 KB | 是 | 开源项目更新应用器（manifest 驱动覆盖更新）。 |
| `validate_bars_consistency.py` | 9 KB | ★**否** | scripts/validate_bars_consistency.py  bars.db 历史全量一致性校验 |
| `build_skill_registry.py` | 4 KB | ★**否** | ★R711 技能/Agent 注册表快照生成（根声明→校验→规范化→快照；--check） |
| `model_predict_daily.py` | 3 KB | ★**否** | ★R713 模型每日推理（production 模型 + 特征 → output/model_pred；无模型/特征 skip rc=0） |
| `接入API.py` | 3 KB | ★**否** | DeepSeek API 一键接入向导：填写 Key → 写入配置 → 完成。 |
| `控制台.py` | 4 KB | ★**否** | （无 docstring） |

★**未被非流水文档引用的脚本**（★仍可通过本表发现；建议补 docstring 或加使用指引）：`_bs_alive.py`, `add_bars_date_index.py`, `audit_preflight.py`, `bench_lp.py`, `build_daily_close.py`, `build_full.py`, `build_release.py`, `build_sector_pool.py`, `check_harness_gui.py`, `cleanup_wprobe_tables.py`, `finding_precheck.py`, `fix_holder_num_period.py`, `periodic_checks.py`, `provenance_check.py`, `resource_to_akshare.py`, `round_closeout_check.py`, `round_slot.py`, `snapshot_sweep.py`, `sync_skills.py`, `validate_bars_consistency.py`, `接入API.py`, `控制台.py`
